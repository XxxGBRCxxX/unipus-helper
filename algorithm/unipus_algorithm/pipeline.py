"""答案决策编排：一页题到底用谁来答，以及"要不要故意错"。

上游把这件事写在 1.8 万行主程序的 `AISolver._process_current_tab_content()` 里
（单函数 63 个局部变量、8 个 if 分支互相嵌套），后果是：
- 官方答案、题库、AI 的优先级不可配置，只能读代码才知道"netType=4 时先用官方答案"；
- 任何一个来源"返回了空"与"抛了异常"走的是两条不同的路，容易一边漏判；
- 正确率目标在**填完之后**才生效，导致"先按 AI 填、再挑几个改错"——
  被改错的题若已经被提交过，就会白填一次。

本模块把决策抽成一张表：按 `model.SOURCE_PRIORITY` 顺序问来源，第一个"够可信"
的胜出；正确率控制在**填之前**参与决策（哪些题本来就要错，就别浪费时间问 AI）。
所有外部能力（官方答案、题库、oracle、AI）都是注入的，缺失即视为不可用。
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from . import model
from .answer_parsing import AnswerParse, describe as describe_parse, parse_any, to_letters
from .text import normalize_text, similarity

# 各来源的"够可信"下限：低于它继续问下一个来源
DEFAULT_MIN_CONFIDENCE: Dict[str, float] = {
    model.SOURCE_CACHE: 0.85,
    model.SOURCE_OFFICIAL: 0.72,     # 与 official.align_page 的阈值同源
    model.SOURCE_BANK: 0.72,         # 与 bank.AnswerBank.threshold 同源
    model.SOURCE_ORACLE: 0.99,       # oracle 只在"确定"后才会给答案
    model.SOURCE_AI: 0.5,
}


@dataclass
class PipelineConfig:
    """决策参数（全部有默认值，故意做成可整体打印的 dataclass 便于写进日志）。"""

    official_threshold: float = 0.72
    bank_threshold: float = 0.72
    ai_min_confidence: float = 0.5
    max_ai_calls: int = 0                 # 0 = 不限
    allow_oracle: bool = True
    prefer_bank_over_ai: bool = True
    oracle_min_questions: int = 2         # 只有 1 道能 oracle 时不如直接问 AI（省一次提交）

    def as_dict(self) -> Dict[str, object]:
        return dict(self.__dict__)


@dataclass
class PipelineResult:
    plan: model.NodePlan
    unresolved: List[model.Question] = field(default_factory=list)
    ai_calls: int = 0
    notes: List[str] = field(default_factory=list)


class AnswerPipeline:
    """把各来源拼成"每道题一行决策"。"""

    def __init__(
        self,
        *,
        official=None,
        bank=None,
        oracle=None,
        ai: Optional[Callable[[model.Question], Optional[str]]] = None,
        config: Optional[PipelineConfig] = None,
        rng: Optional[random.Random] = None,
    ):
        self.official = official
        self.bank = bank
        self.oracle = oracle
        self.ai = ai
        self.config = config or PipelineConfig()
        self.rng = rng or random.Random()

    # ------------------------------------------------------------ 单一来源
    def _from_official(self, question: model.Question,
                      groups: Sequence[model.AnswerGroup]) -> Optional[model.Decision]:
        if self.official is None:
            return None
        group = next((g for g in groups if g.index == question.group_index), None)
        if group is None:
            return None
        values = self.official.answers_for(group.index)
        if not values:
            return None
        slot = question.slot
        if slot >= len(values):
            return None
        raw = values[slot]
        parsed = parse_any(question, "\n".join(raw) if raw else "", pool=question.options)
        if not parsed and not raw:
            return None
        answers = parsed.values or list(raw)
        letters = to_letters(question, answers)
        if question.kind in model.CHOICE_KINDS and not letters:
            return None
        confidence = 0.9 if parsed.confidence >= 0.9 else 0.78
        return model.Decision(question.index, model.SOURCE_OFFICIAL, answers, confidence,
                              f"官方答案（{describe_parse(parsed)}）" if parsed else "官方答案",
                              letters)

    def _from_bank(self, question: model.Question) -> Optional[model.Decision]:
        if self.bank is None:
            return None
        try:
            hit = self.bank.best(question)
        except Exception as exc:                       # 题库是可选件，坏掉不能拖垮整页
            return model.Decision(question.index, model.SOURCE_FALLBACK, [], 0.0,
                                  f"题库查询失败：{type(exc).__name__}: {exc}")
        if hit is None:
            return None
        score = float(getattr(hit, "score", 0.0))
        record = getattr(hit, "record", None)
        answers = list(getattr(record, "answers", []) or [])
        if not answers:
            return None
        parsed = parse_any(question, "\n".join(answers), pool=question.options)
        final = parsed.values or answers
        letters = to_letters(question, final)
        if question.kind in model.CHOICE_KINDS and not letters:
            return None
        return model.Decision(question.index, model.SOURCE_BANK, final,
                              min(0.95, max(0.6, score)), f"题库命中（{getattr(hit, 'why', '')}）",
                              letters)

    def _from_ai(self, question: model.Question) -> Tuple[Optional[model.Decision], bool]:
        if self.ai is None:
            return None, False
        if self.config.max_ai_calls and getattr(self, "_ai_used", 0) >= self.config.max_ai_calls:
            return None, False
        self._ai_used = getattr(self, "_ai_used", 0) + 1
        try:
            text = self.ai(question)
        except Exception as exc:
            return model.Decision(question.index, model.SOURCE_FALLBACK, [], 0.0,
                                  f"AI 调用失败：{type(exc).__name__}: {exc}"), True
        if not text:
            return None, True
        parsed = parse_any(question, text, pool=question.options)
        if not parsed:
            return model.Decision(question.index, model.SOURCE_FALLBACK, [], 0.0,
                                  f"AI 答案解析失败（{parsed.note or '认不出'}）"), True
        letters = to_letters(question, parsed.values)
        if question.kind in model.CHOICE_KINDS and not letters:
            return model.Decision(question.index, model.SOURCE_FALLBACK, [], 0.0,
                                  "AI 给的字母不在选项范围内"), True
        confidence = min(0.7, parsed.confidence)
        return model.Decision(question.index, model.SOURCE_AI, parsed.values, confidence,
                              describe_parse(parsed), letters), True

    # ------------------------------------------------------------ 主流程
    def decide(self, questions: Sequence[model.Question], *,
               groups: Optional[Sequence[model.AnswerGroup]] = None) -> PipelineResult:
        groups = list(groups if groups is not None else model.build_groups(questions))
        self._ai_used = 0
        decisions: List[model.Decision] = []
        unresolved: List[model.Question] = []
        notes: List[str] = []

        for question in questions:
            decision = self._from_official(question, groups)
            if decision is None or decision.confidence < self.config.official_threshold:
                bank_decision = self._from_bank(question)
                if bank_decision is not None and (decision is None
                                                  or bank_decision.confidence > decision.confidence):
                    decision = bank_decision
            if decision is None and self.config.allow_oracle and self._oracle_worthy(questions):
                decision = model.Decision(question.index, model.SOURCE_ORACLE, [], 0.0,
                                          "留给提交-回读确定")
            if decision is None or decision.confidence < self.config.ai_min_confidence:
                ai_decision, _used = self._from_ai(question)
                if ai_decision is not None:
                    if decision is None or ai_decision.confidence >= decision.confidence:
                        decision = ai_decision
            if decision is None:
                decision = model.Decision(question.index, model.SOURCE_FALLBACK, [], 0.0,
                                          "所有来源都没给出答案")
                unresolved.append(question)
            decisions.append(decision)

        plan = model.NodePlan(decisions=decisions, notes=notes)
        if self.config.max_ai_calls and self._ai_used >= self.config.max_ai_calls:
            notes.append(f"AI 调用已达上限 {self.config.max_ai_calls}，其余题回退到兜底")
        if unresolved:
            notes.append(f"有 {len(unresolved)} 道题没有任何来源能答（交给提交-回读或跳过）")
        return PipelineResult(plan, unresolved, self._ai_used, notes)

    def _oracle_worthy(self, questions: Sequence[model.Question]) -> bool:
        """oracle 值得开吗：至少要有 `oracle_min_questions` 道客观选择题（提交一次很贵）。"""
        if self.oracle is None:
            return False
        eligible = [q for q in questions if q.kind in model.CHOICE_KINDS]
        return len(eligible) >= max(1, self.config.oracle_min_questions)

    # ------------------------------------------------------------ 正确率
    def apply_accuracy(self, questions: Sequence[model.Question],
                       decisions: Sequence[model.Decision], target_accuracy,
                       *, rng: Optional[random.Random] = None) -> Tuple[List[model.Decision], List[str]]:
        """按目标正确率把一部分题**在决策阶段**改成"故意写错"。

        与上游"先按对的填、事后挑几个改错"的区别：
        - 先算好该错哪些题，这些题**根本不去问 AI / 不查官方答案**（省时间、也避免
          "AI 已经填进页面、又被改回去"这种一次多余写操作）；
        - 改动前后都记进 Decision.note，日志能复盘"这题为什么是错的"。
        """
        notes: List[str] = []
        target = model.parse_target_accuracy(target_accuracy)
        try:
            from .accuracy import plan_wrong, mutate      # 可选件
        except Exception:
            notes.append("正确率模块不可用（accuracy.py 未安装），本次不做定向出错")
            return list(decisions), notes
        objective = [q for q in questions if q.kind in model.OBJECTIVE_KINDS]
        if not objective:
            notes.append("没有客观题，目标正确率不生效")
            return list(decisions), notes
        plan = plan_wrong(objective, target, rng=rng or self.rng)
        by_index = {d.index: d for d in decisions}
        for index in plan.indices:
            decision = by_index.get(index)
            question = next((q for q in objective if q.index == index), None)
            if decision is None or question is None:
                continue
            mutated = mutate(question, decision.answers or decision.letters, rng=rng or self.rng)
            if not mutated:
                continue
            decision.answers = list(mutated)
            decision.letters = to_letters(question, mutated)
            decision.note = f"{decision.note}；按目标正确率 {plan.expected_accuracy:.0f}% 定向出错"
            decision.confidence = min(decision.confidence, 0.5)
        notes.extend(plan.notes)
        notes.append(f"定向出错 {len(plan.indices)} 题：预计正确率 {plan.expected_accuracy:.1f}%")
        return list(decisions), notes


def summarize(result: PipelineResult, total_questions: int) -> str:
    """一句话结论（写日志、给界面用），说实话不修饰。"""
    plan = result.plan
    counts = plan.by_source()
    parts = [f"{plan.decided}/{total_questions} 题有答案"]
    for source in model.SOURCE_PRIORITY:
        if source in counts:
            parts.append(f"{source} {counts[source]}")
    if result.ai_calls:
        parts.append(f"AI 调用 {result.ai_calls} 次")
    if result.unresolved:
        parts.append(f"没解决 {len(result.unresolved)}")
    return "；".join(parts)
