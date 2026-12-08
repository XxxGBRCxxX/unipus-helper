"""目标正确率控制（工程化版）：选题 → 扰动 → 估分。

上游 unipus_helper/accuracy_control.py 的做法是"随机挑几道题 + 随机扰动"，
它有三处结构性缺陷：

1. 不看题型。判断题与连线题被同等对待，可是"判断题错一道"和"连线错一处"
   在老师眼里完全是两回事（前者是"连二选一都选反了"，后者是肉眼几乎看不出的
   相邻两项颠倒）；
2. 不看答案可解析性。扰动结果可能仍然等价（T 与 True、A 与选项原文、1 与 1.0），
   等于没出错，真实正确率会高于目标；
3. 不做连错控制、也不估真实得分。连续错五道是"人"不会做的事；而目标正确率
   到底达成了没有，上游只能事后看平台分数。

本模块把这件事拆成三个可单测的纯函数：

    plan_wrong（要错哪几道） → mutate（每道怎么错） → estimate_accuracy（错完多少分）

全部纯函数、不联网、不读文件、不用第三方库；随机性只从传入的 rng 来，
同一个 seed 得到同一个计划，便于复现与回归。

口径约定（与 model.parse_target_accuracy 一致）：目标正确率区间 (low, high) 是
"允许落进去的百分比"，应错题数 = 总题数 * (100 - 正确率) / 100。
"""

from __future__ import annotations

import math
import random
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .model import (
    CHOICE_KINDS,
    FRAGILE_KINDS,
    KIND_BANKED,
    KIND_DROPDOWN,
    KIND_FILL,
    KIND_MULTI,
    KIND_PAIRS,
    KIND_RECORD,
    KIND_SHORT,
    KIND_SINGLE,
    KIND_SORTING,
    KIND_SPEAKING,
    KIND_TF,
    KIND_UNKNOWN,
    OBJECTIVE_KINDS,
    Question,
    parse_target_accuracy,
)
from .text import clean_option_text, normalize_text, option_letter

# ---------------------------------------------------------------- 常量与理由

# "必错不心疼"的题型（model.FRAGILE_KINDS）的难度下限。
# 理由：难度表是手写的，将来有人调权重时很容易顺手把填空题压到选择题下面，
# 那等于把"最像人犯的错"让位给"最刺眼的错"。这里用 FRAGILE_KINDS 兜一道底，
# 保证脆弱题型永远排在选择题前面（当前权重表本来就 >= 0.80，兜底不改变现状）。
_FRAGILE_FLOOR = 0.80

# 采样权重下限：难度为 0 的题（主观题）根本不进候选池，这里只防 0 权重的题
# 把加权抽样的分母打成 0。
_MIN_WEIGHT = 0.02

# 目标正确率是区间时（"80-90"），多少概率从"下限"往区间里走一点。
# 取小值 0.35 的理由：多错一道就多牺牲一道题的正确率，能不越界就不越界。
_WIDEN_CHANCE = 0.35

# 连错/题型分散的修复轮数上限。每轮都是严格改进（评分元组必须变小），
# 理论上必然收敛；给个上限只是防止将来改坏评分函数时死循环。
_MAX_REPAIR_ROUNDS = 8

# 题型基础难度：数值越大 = 故意做错越不显眼。取值与理由：
#   pairs     0.90  结果是"左 N 右 M"的配对，错一对与全对在页面上几乎一样；
#                   部分分机制下错一对只扣很小一块，最像真的手滑。
#   sorting   0.85  排序题错相邻两项是最高频的真实错误（读材料时看漏一句）。
#   fill      0.80  填空错一个词形（时态、单复数）是人类第一高频错误，
#                   且判分是字符串比对，错法与真错无法区分。
#   banked    0.80  同上，只是多了词库约束（词库里的词长度相近，改一个很像误选）。
#   dropdown  0.45  与单选同构，选项常常更多一点，所以略微更不显眼。
#   single    0.40  四选一，错一道等于 25% 的随机误差，属于"正常区间"。
#   multi     0.35  多选错一个字母很常见（漏选/多选），但多选常常按比例给分，
#                   分数曲线比单选更容易看出人为痕迹，所以压到单选之下。
#   tf        0.15  只有两个选项：蒙对概率 50%，一旦真错就等于"二选一都选反了"，
#                   是全卷最刺眼的一种错。判断题给最低权重（但不给 0，
#                   否则整卷只有判断题时无法安排任何错题）。
# 必须满足：difficulty(tf) < difficulty(single) < difficulty(fill)。
_KIND_DIFFICULTY: Dict[str, float] = {
    KIND_PAIRS: 0.90,
    KIND_SORTING: 0.85,
    KIND_FILL: 0.80,
    KIND_BANKED: 0.80,
    KIND_DROPDOWN: 0.45,
    KIND_SINGLE: 0.40,
    KIND_MULTI: 0.35,
    KIND_TF: 0.15,
}

# 主观题：一律不参与定向出错（页面上按"提交即得分"，改它既无意义又惹眼）。
_SUBJECTIVE_KINDS = frozenset({KIND_SHORT, KIND_SPEAKING, KIND_RECORD})

# 与"选字母"同构的题型（mutate 里共用一套逻辑）。CHOICE_KINDS 只含
# single/multi/tf，下拉框技术上是 select，处理方式一样，这里并进来。
_CHOICE_LIKE = frozenset(CHOICE_KINDS | {KIND_DROPDOWN})

# 填空题换词用的小词库：20 个常见学术词。换词时优先取"与原词同长度"的，
# 长度一致最不显眼；词库不分词性，所以"同词性替换"实际退化为"同长度替换"。
_ACADEMIC_WORDS: Tuple[str, ...] = (
    "analysis", "approach", "concept", "context", "data",
    "derive", "evidence", "factor", "framework", "hypothesis",
    "method", "model", "notion", "outcome", "problem",
    "process", "research", "sample", "study", "theory",
)

# 判断题的"真/假"词表。刻意不收 "1"/"0"：那样会把填空题里的 1 和 1.0
# 判成同一个答案，等于把"数字题"整片判错。
_TRUTHY_WORDS = frozenset({"t", "true", "yes", "y", "\u5bf9", "\u6b63\u786e", "\u662f", "\u221a"})
_FALSY_WORDS = frozenset({"f", "false", "no", "n", "\u9519", "\u9519\u8bef", "\u5426", "\u00d7"})


# ---------------------------------------------------------------- 数据结构
@dataclass
class WrongPlan:
    """这一页「要故意做错哪几道题」的计划。

    indices:           计划抽错的题（Question.index），已排序
    expected_accuracy: 0–100，按"这些题确实错了、其余全对"估
    by_kind:           各题型各错几道（键是 model 里的 KIND_*）
    notes:             给人看的判断说明（主观题排除、连错退化、题型分散不足…）
    keep_indices:      附加字段（有默认值，不影响四个必需字段的构造顺序）：
                       允许"就此错着、不做人为扰动"的题，从 indices 里挑
                       难度最低的若干道。apply 不会给它们产出去答案。
    """

    indices: List[int]
    expected_accuracy: float
    by_kind: Dict[str, int]
    notes: List[str]
    keep_indices: List[int] = field(default_factory=list)


# ---------------------------------------------------------------- 小工具
def _rnd(value: float) -> int:
    """四舍五入到整数，半数向上。

    不用内建 round()：它是银行家舍入（round(0.5) == 0、round(2.5) == 2），
    在"该错几道题"这种小整数上会产出反直觉的抖动 —— 一道题、目标 50%
    应该错 1 道（0.5 道），而不是 0 道。
    """
    return int(math.floor(value + 0.5))


def _truth_of(value: str) -> Optional[bool]:
    """把判断题答案认成 True/False；认不出回 None（绝不瞎猜）。"""
    raw = (value or "").strip()
    if not raw:
        return None
    key = normalize_text(raw, keep_punct=False).strip() or raw.lower()
    if key in _TRUTHY_WORDS:
        return True
    if key in _FALSY_WORDS:
        return False
    return None


def _blank(values: Optional[Sequence[str]]) -> bool:
    """答案是否为空（None / 空表 / 全空白都算空）。"""
    if not values:
        return True
    for value in values:
        if (value or "").strip():
            return False
    return True


def _letters_of(question: Question, values: Sequence[str]) -> List[str]:
    """把一组答案值映射成选项字母（保序去重）。

    注意：这里必须基于传入的 values，不能直接用 question.answer_letters() ——
    那个读的是 question.answers，而 mutate 的入参可能是上层临时改过的答案。
    """
    out: List[str] = []
    for value in values:
        letter = question.letter_of(value)
        if letter and letter not in out:
            out.append(letter)
    return out


def _same_sequence(left: Sequence[str], right: Sequence[str]) -> bool:
    """按顺序逐位比较：排序题/连线题的"等价"必须看位置，不能当集合比。

    `_same_answers` 是给多选/选词用的（忽略顺序）；一旦拿来判排序题，
    `["1","2","3"]` 与 `["1","3","2"]` 会被判成"没改动"，扰动直接白做，
    结果就是"该错的题没错"、目标正确率永远达不到。
    """
    if len(left) != len(right):
        return False
    return all(same_as(a, b) for a, b in zip(left, right))


def _same_answers(left: Sequence[str], right: Sequence[str]) -> bool:
    """整组答案是否等价：逐项配对（忽略顺序），要求项数相同。

    单选/判断/填空只有一项，等价于 same_as；多选/排序把整组当答案，
    所以"删掉一个字母"必须判成不等价（项数不同）。
    """
    if len(left) != len(right):
        return False
    rest = [str(x) for x in left]
    for value in right:
        for pos, other in enumerate(rest):
            if same_as(value, other):
                rest.pop(pos)
                break
        else:
            return False
    return not rest


def same_as(answer_a: str, answer_b: str) -> bool:
    """两个答案是否"其实还是同一个答案"（等价 = 扰动白做了）。

    判定只做三件确定性的事，绝不做模糊相似度兜底：
    1. 归一化后字符串相等（大小写、空白、全半角、标点差异都算等价）；
    2. 两个都是"单个选项字母"且字母相同（A 与 a 等价）；
    3. 两个都是判断题用词且真假一致（True / T / 对 / 正确 等价）。

    为什么不用 similarity 兜底："apple" 与 "apples" 的相似度高达 0.9，
    但它们在填空题里是两个不同答案；一旦在这里判等价，mutate 就会把
    "其实错了" 当成 "没改成功"，白白牺牲一道题的正确率。
    反过来，"选项原文 ↔ 选项字母"的等价需要题型上下文（要知道 A 是哪个选项），
    单靠两个字符串判不了，因此留给调用方用 Question.letter_of 处理。
    """
    a_letter = option_letter(answer_a or "")
    b_letter = option_letter(answer_b or "")
    if a_letter and b_letter and a_letter == b_letter:
        return True
    a_norm = normalize_text(answer_a or "", keep_punct=False).strip()
    b_norm = normalize_text(answer_b or "", keep_punct=False).strip()
    if a_norm and a_norm == b_norm:
        return True
    a_truth = _truth_of(answer_a or "")
    b_truth = _truth_of(answer_b or "")
    if a_truth is not None and b_truth is not None and a_truth == b_truth:
        return True
    return False


# ---------------------------------------------------------------- 难度模型
def difficulty(question: Question) -> float:
    """这道题"故意做错且不显眼"的难度，0–1，越大越好抽。

    模型 = 题型基础权重 + 选项数/空数修正，两条修正的理由：

    选项数（只对单选/判断/下拉这类"挑字母"的题生效，多选靠的是字母增减）：
      - 2 个选项 -0.10：二选一错一道最刺眼，权重必须再压低；
      - 3 个选项 -0.03：仍然是"少数派"错法，稍微压一点；
      - 5 个及以上 +0.05：选项越多，"随手挑一个"越像正常失误。

    空数（填空/选词）：
      - 3 空及以上 +0.05：多空题整体错一个空，看起来像"漏看了一处"，
        比单空题错得更自然（单空题错 = 这道题整个不会）。

    排序/连线另有一条：选项/项数 >= 6 时 +0.05（长序列里错一位最像人），
    项数 <= 2 时 -0.20（只有两项还对调，等于 50% 都不肯给）。

    主观题（简答/口语/录音）与认不出的题型一律回 0.0：它们不参与定向出错，
    权重为 0 也顺带保证加权抽样不会抽到。

    必须满足的单调性：difficulty(tf) < difficulty(single) < difficulty(fill)。
    """
    kind = getattr(question, "kind", KIND_UNKNOWN) or KIND_UNKNOWN
    if kind not in OBJECTIVE_KINDS:
        return 0.0
    base = _KIND_DIFFICULTY.get(kind, 0.50)
    if kind in FRAGILE_KINDS:
        base = max(base, _FRAGILE_FLOOR)
    options = list(getattr(question, "options", []) or [])
    n_options = len(options)
    blanks = max(1, int(getattr(question, "blanks", 1) or 1))
    if kind in _CHOICE_LIKE:
        if n_options <= 2:
            base -= 0.10
        elif n_options == 3:
            base -= 0.03
        elif n_options >= 5:
            base += 0.05
    if kind in (KIND_FILL, KIND_BANKED):
        if blanks >= 3:
            base += 0.05
    elif kind in (KIND_SORTING, KIND_PAIRS):
        if n_options >= 6:
            base += 0.05
        elif 0 < n_options <= 2:
            base -= 0.20
    return max(0.0, min(1.0, base))


# ---------------------------------------------------------------- 抽样工具
def _weighted_sample(pool: Sequence[Question], count: int, rnd: random.Random) -> List[Question]:
    """按 difficulty 加权、无放回地抽 count 道题。

    手写而不是用 random.choices 的理由：choices 是有放回抽样，同一道题会被
    抽到两次；这里每一步都把已抽中的题从池子里摘掉（无放回）。
    """
    rest = list(pool)
    picked: List[Question] = []
    while rest and len(picked) < count:
        weights = [max(_MIN_WEIGHT, difficulty(q)) for q in rest]
        total = sum(weights)
        marker = rnd.random() * total
        acc = 0.0
        index = len(rest) - 1
        for pos, weight in enumerate(weights):
            acc += weight
            if marker <= acc:
                index = pos
                break
        picked.append(rest.pop(index))
    return picked


def _runs(indices: Sequence[int]) -> int:
    """最长连续下标段长度（入参必须已排序）。"""
    best = 0
    cur = 0
    prev: Optional[int] = None
    for idx in indices:
        if prev is not None and idx == prev + 1:
            cur += 1
        else:
            cur = 1
        if cur > best:
            best = cur
        prev = idx
    return best


def _score(
    indices: Sequence[int],
    kinds_of: Dict[int, str],
    limit: int,
    spread: int,
) -> Tuple[int, int]:
    """修复用的评分（越小越好）：先补题型分散的缺口，再压连错超出量。

    把"题型分散"放在元组第一位，是因为分散不够时用户会直接看到"整卷只有
    单选题错"；连错只是观感问题，可以退一步。
    """
    ordered = sorted(indices)
    kinds = {kinds_of.get(idx, "") for idx in ordered}
    deficit = max(0, spread - len(kinds))
    excess = max(0, _runs(ordered) - limit)
    return (deficit, excess)


def _improve(
    chosen: Sequence[int],
    spare: Sequence[int],
    kinds_of: Dict[int, str],
    limit: int,
    spread: int,
) -> Tuple[List[int], List[int]]:
    """用 spare 里的题换掉 chosen 里的题，直到连错/题型分散再也压不下去。

    贪心最陡下降：每一轮把"换一道题能让评分元组严格变小"的所有组合都试一遍，
    取最好的一个。评分元组只有两维且严格变小，状态有限，必然收敛（另有轮数上限）。
    """
    picked = sorted(chosen)
    others = sorted(spare)
    for _ in range(_MAX_REPAIR_ROUNDS):
        base = _score(picked, kinds_of, limit, spread)
        best: Optional[Tuple[Tuple[int, int], List[int], List[int]]] = None
        for victim_pos in range(len(picked)):
            victim = picked[victim_pos]
            rest = picked[:victim_pos] + picked[victim_pos + 1:]
            for cand_pos in range(len(others)):
                cand = others[cand_pos]
                trial = sorted(rest + [cand])
                key = _score(trial, kinds_of, limit, spread)
                if key >= base:
                    continue
                if best is not None and key >= best[0]:
                    continue
                next_spare = sorted(others[:cand_pos] + others[cand_pos + 1:] + [victim])
                best = (key, trial, next_spare)
        if best is None:
            break
        picked = best[1]
        others = best[2]
    return picked, others


def _accuracy_from(total: int, wrong: int) -> float:
    """(总题数 - 实际错题数) / 总题数 * 100；0 题按 100.0。"""
    if total <= 0:
        return 100.0
    wrong = max(0, min(int(wrong), total))
    return (total - wrong) / total * 100.0


# ---------------------------------------------------------------- 选题
def plan_wrong(
    questions: Sequence[Question],
    target_accuracy,
    *,
    rng: Optional[random.Random] = None,
    max_consecutive: int = 2,
    min_spread: int = 0,
    allow_guess_allowed_keep: int = 0,
) -> WrongPlan:
    """按目标正确率决定"这一页要故意做错哪几道"。

    步骤与理由：
    1. 解析目标区间：'85' / '80-90' / '85%' 都走 model.parse_target_accuracy，
       非法值（'abc'、'101'、None、空串）直接抛 ValueError —— 这里绝不做默认值兜底，
       因为"猜一个正确率"比"报错"危险得多；
    2. 应错题数区间：round(总题数 * (100-high)/100) 到 round(总题数 * (100-low)/100)，
       区间内优先取"刚好够"的下限（能少牺牲一道是一道），rng 只是一定概率往上走一点；
    3. 加权无放回抽样：难度越高越容易被抽中（连线/排序/填空先上，判断题最后）；
    4. 连错控制与题型分散：用"换题"的方式把最长连续段压到 max_consecutive 以内、
       把错误覆盖的题型补到 min_spread 种；压不下去就如实写进 notes，
       不假装做到了（现场的真实情况比漂亮报表重要）；
    5. 主观题（简答/口语/录音）与认不出的题型不参与：前者判分口径是"提交即得分"，
       后者根本不知道页面吃什么格式。

    参数：
      max_consecutive: 允许的最长连续错题数，默认 2（连错三道就有点扎眼了）；
      min_spread:      错误至少要覆盖几种题型，0 = 不要求；
      allow_guess_allowed_keep: 允许"就此错着、不做人为扰动"的题数上限
                       （题库里答案本来就是猜的那些题，改它反而更假）。
                       这些题仍计入 indices 与 expected_accuracy，
                       另记在 keep_indices 里，apply 不给它们产出去答案。

    本函数只读 questions，不修改任何字段。
    """
    rnd = rng if rng is not None else random.Random()
    low, high = parse_target_accuracy(target_accuracy)
    items = list(questions)
    total = len(items)
    notes: List[str] = []
    if total == 0:
        return WrongPlan([], 100.0, {}, ["没有题目：正确率按 100.0 计"])

    limit = max(0, int(max_consecutive))
    spread = max(0, int(min_spread))
    keep_budget = max(0, int(allow_guess_allowed_keep))

    candidates = [q for q in items if q.kind in OBJECTIVE_KINDS and difficulty(q) > 0.0]
    skipped_subjective = [q for q in items if q.kind in _SUBJECTIVE_KINDS]
    # 用 index 判"是否在候选池里"，不用对象比较：dataclass 的 __eq__ 按字段值比，
    # 两道字段完全相同的题会被误判成同一道。
    candidate_ids = {q.index for q in candidates}
    skipped_other = [
        q for q in items
        if q.kind not in _SUBJECTIVE_KINDS and q.index not in candidate_ids
    ]
    if skipped_subjective:
        notes.append(f"主观题不做定向出错（{len(skipped_subjective)} 道已排除）")
    if skipped_other:
        notes.append(f"题型无法安全扰动（{len(skipped_other)} 道已排除）")

    # 应错题数区间：按"总题数"算（主观题也占分数），再受"可动刀的题"数量限制
    want_lo = _rnd(total * (100.0 - high) / 100.0)
    want_hi = _rnd(total * (100.0 - low) / 100.0)
    if want_lo > want_hi:
        want_lo, want_hi = want_hi, want_lo
    lo_n = max(0, min(want_lo, len(candidates)))
    hi_n = max(0, min(want_hi, len(candidates)))
    if hi_n > lo_n and rnd.random() < _WIDEN_CHANCE:
        n_wrong = rnd.randint(lo_n, hi_n)
    else:
        n_wrong = lo_n
    n_wrong = max(0, min(n_wrong, len(candidates)))

    kinds_of: Dict[int, str] = {q.index: q.kind for q in candidates}
    by_index: Dict[int, Question] = {q.index: q for q in candidates}
    chosen: List[int] = []
    spare: List[int] = []
    if n_wrong > 0:
        picked = _weighted_sample(candidates, n_wrong, rnd)
        chosen = [q.index for q in picked]
        taken = set(chosen)
        spare = [q.index for q in candidates if q.index not in taken]
        chosen, spare = _improve(chosen, spare, kinds_of, limit, spread)
    else:
        notes.append("目标正确率允许全对，未安排错题")

    if n_wrong < want_lo:
        notes.append(
            f"可动刀的客观题只有 {len(candidates)} 道，比目标区间要求的 {want_lo} 道少，"
            f"只安排了 {n_wrong} 道"
        )

    run = _runs(sorted(chosen))
    if chosen and run > limit:
        notes.append(
            f"连错控制只能压到 {run} 连（要求不超过 {limit} 连），"
            f"已退化为允许更长的连错"
        )
    kinds_hit = {kinds_of.get(idx, "") for idx in chosen}
    if spread and len(kinds_hit) < spread:
        notes.append(f"题型分散只做到 {len(kinds_hit)} 种（要求 {spread} 种）")

    by_kind: Dict[str, int] = {}
    for idx in sorted(chosen):
        kind = kinds_of.get(idx, KIND_UNKNOWN)
        by_kind[kind] = by_kind.get(kind, 0) + 1
    by_kind = dict(sorted(by_kind.items()))

    keep: List[int] = []
    if keep_budget > 0 and chosen:
        ranked = sorted(chosen, key=lambda idx: (difficulty(by_index[idx]), idx))
        keep = sorted(ranked[:keep_budget])
        notes.append(f"{len(keep)} 道最刺眼的题留给「本来就会猜错」的自然错，不做人为扰动")

    return WrongPlan(
        indices=sorted(chosen),
        expected_accuracy=_accuracy_from(total, len(chosen)),
        by_kind=by_kind,
        notes=notes,
        keep_indices=keep,
    )


# ---------------------------------------------------------------- 扰动
def _length_ok(original: str, candidate: str) -> bool:
    """换词后长度差不超过 3（差太多就成"另一个词"了，反而不像笔误）。"""
    return abs(len(candidate) - len(original)) <= 3


def _dedupe(values: Sequence[str], skip: str) -> List[str]:
    """去重并剔除与原答案相同的候选（保序）。"""
    out: List[str] = []
    for value in values:
        if not value or value == skip:
            continue
        if value in out:
            continue
        out.append(value)
    return out


def _word_candidates(text: str, rnd: Optional[random.Random] = None) -> List[str]:
    """给一个填空/选词答案生成"看起来像笔误"的候选（按自然程度排序）。

    顺序 = 数字 → 词形变化 → 词库换词 → 首字母笔误 → 中文换位。
    理由：数字改一位、时态改一半、单复数改错是人类填空题的前三大错误，
    换词次之，拼写错误再次之；中文没有词形，只能靠相邻字颠倒制造"手滑"。
    """
    raw = (text or "").strip()
    if not raw:
        return []
    out: List[str] = []
    if re.fullmatch(r"[+-]?\d+", raw):
        value = int(raw)
        out.extend([str(value + 1), str(value - 1)])
        return [c for c in _dedupe(out, raw) if _length_ok(raw, c)]
    low = raw.lower()
    if low.endswith("ing") and len(raw) >= 6:
        stem = raw[:-3]
        out.extend([stem + "ed", stem + "s"])
    elif low.endswith("ed") and len(raw) >= 5:
        stem = raw[:-2]
        out.extend([stem + "ing", stem + "s"])
    elif low.endswith("est") and len(raw) >= 6:
        out.append(raw[:-3] + "er")
    elif low.endswith("er") and len(raw) >= 5:
        out.append(raw[:-2] + "est")
    elif low.endswith("ies") and len(raw) >= 5:
        out.append(raw[:-3] + "y")
    elif low.endswith("y") and len(raw) >= 3:
        out.append(raw[:-1] + "ies")
    elif low.endswith("s") and len(raw) >= 3:
        out.append(raw[:-1])
    same_length = ""
    for word in _ACADEMIC_WORDS:
        if len(word) == len(raw) and word.lower() != low:
            same_length = word
            break
    if same_length:
        out.append(same_length)
    else:
        for word in _ACADEMIC_WORDS:
            if 0 < abs(len(word) - len(raw)) <= 3 and word.lower() != low:
                out.append(word)
                break
    if len(raw) >= 2:
        head = raw[0].lower()
        for letter in "bcdfghjklmnpqrstvwz":
            if letter != head:
                out.append(letter + raw[1:])
                break
    if not re.search("[A-Za-z]", raw) and re.search("[\u4e00-\u9fff]", raw):
        if len(raw) >= 2 and raw[-1] != raw[-2]:
            out.append(raw[:-2] + raw[-1] + raw[-2])
    return [c for c in _dedupe(out, raw) if _length_ok(raw, c)]


def _emit_choice(question: Question, letters: Sequence[str], original: Sequence[str]) -> List[str]:
    """把字母序列还原成"原答案的书写风格"：原来是字母就回字母，原来是原文就回原文。"""
    kept = [value for value in original if (value or "").strip()]
    if kept and all(option_letter(value) for value in kept):
        return list(letters)
    options = list(question.options or [])
    out: List[str] = []
    for letter in letters:
        pos = ord(letter) - 65
        if 0 <= pos < len(options):
            out.append(options[pos])
        else:
            out.append(letter)
    return out


def _mutate_choice(question: Question, answers: Sequence[str], rnd: random.Random) -> List[str]:
    """单选/下拉/判断：换一个别的选项。"""
    options = list(question.options or [])
    letters = question.option_letters
    if len(options) <= 1 or not letters:
        return list(answers)
    original = answers[0] if answers else ""
    if question.kind == KIND_TF:
        truth = _truth_of(original)
        if truth is not None:
            return ["F" if truth else "T"]
    origin_letter = question.letter_of(original) if original else None
    pool = [letter for letter in letters if letter != origin_letter]
    if not pool:
        return list(answers)
    pick = pool[rnd.randrange(len(pool))]
    if not original:
        return [pick]
    if option_letter(original):
        return [pick]
    pos = ord(pick) - 65
    if 0 <= pos < len(options):
        return [options[pos]]
    return [pick]


def _mutate_multi(question: Question, answers: Sequence[str], rnd: random.Random) -> List[str]:
    """多选：优先删一个字母（漏选比多选更像人），只剩一个时改为加一个字母。"""
    options = list(question.options or [])
    letters = _letters_of(question, answers)
    if not options:
        return list(answers)
    if letters:
        if len(letters) >= 2:
            for pos in range(len(letters) - 1, -1, -1):
                trial = [letter for k, letter in enumerate(letters) if k != pos]
                if trial:
                    return _emit_choice(question, trial, answers)
        for letter in question.option_letters:
            if letter not in letters:
                return _emit_choice(question, list(letters) + [letter], answers)
        for pos in range(len(letters)):
            trial = [letter for k, letter in enumerate(letters) if k != pos]
            if trial:
                return _emit_choice(question, trial, answers)
    for option in options:
        if not any(same_as(option, value) for value in answers):
            return [option]
    return list(answers)


def _mutate_fill(question: Question, answers: Sequence[str], rnd: random.Random) -> List[str]:
    """填空/选词：只改动一个空，优先改最后能改得动的那个空。"""
    out = list(answers)
    if not out:
        return out
    for pos, item in enumerate(out):
        for cand in _word_candidates(item, rnd):
            if same_as(cand, item):
                continue
            trial = list(out)
            trial[pos] = cand
            if not _same_answers(trial, out):
                return trial
    return out


def _mutate_order(question: Question, answers: Sequence[str], rnd: random.Random) -> List[str]:
    """排序/连线：交换一对相邻项（从末尾往前找，末尾错位最像人）。"""
    out = list(answers)
    if len(out) < 2:
        return out
    for pos in range(len(out) - 2, -1, -1):
        if same_as(out[pos], out[pos + 1]):
            continue
        trial = list(out)
        trial[pos], trial[pos + 1] = trial[pos + 1], trial[pos]
        if not _same_sequence(trial, out):
            return trial
    return out


def mutate(question: Question, answers: Sequence[str], *, rng: Optional[random.Random] = None) -> List[str]:
    """把一组正确答案改成一个"确实错了、但错得不显眼"的答案。

    逐题型策略：
      单选/下拉/判断：换成另一个选项（判断题 T↔F 字面量；原来写字母就还写字母，
                     原来写选项原文就还写原文，保持页面输入格式一致）；
      多选：          删掉一个字母（漏选最自然），只剩一个字母时加一个不在答案里的；
      填空/选词：     只改一个空，顺序是 数字±1 → 词形(ing/ed/er/est/单复数) →
                     词库同长度换词 → 首字母笔误 → 中文相邻字颠倒；
      排序/连线：     交换相邻两项；
      主观题/认不出： 原样返回（它们本来就不该被 plan_wrong 抽到）。

    返回值的性质：要么与入参"不等价"（用 same_as / 整组配对校验），
    要么原样返回 —— 后者只发生在"候选耗尽"（只有一个选项、所有字母都已选、
    两个相邻项本身等价…）时，由调用方决定要不要接受这道题。
    本函数不修改 question，也不修改传入的 answers 列表。
    """
    rnd = rng if rng is not None else random.Random()
    original = [str(value) for value in (answers or [])]
    kind = getattr(question, "kind", KIND_UNKNOWN) or KIND_UNKNOWN
    if kind in (KIND_SINGLE, KIND_TF, KIND_DROPDOWN):
        out = _mutate_choice(question, original, rnd)
    elif kind == KIND_MULTI:
        out = _mutate_multi(question, original, rnd)
    elif kind in (KIND_FILL, KIND_BANKED):
        out = _mutate_fill(question, original, rnd)
    elif kind in (KIND_SORTING, KIND_PAIRS):
        out = _mutate_order(question, original, rnd)
    else:
        out = list(original)
    ordered = kind in (KIND_SORTING, KIND_PAIRS)
    unchanged = _same_sequence(original, out) if ordered else _same_answers(original, out)
    if unchanged:
        return list(original)
    return out


# ---------------------------------------------------------------- 估分
def _pick_answers(decided, question: Question, position: int) -> Optional[Sequence[str]]:
    """从 decided 里取这道题的答案：先按 Question.index 找，再按位置找。"""
    if decided is None:
        return None
    getter = getattr(decided, "get", None)
    if callable(getter):
        value = getter(question.index)
        if value is None:
            value = getter(position)
        return value
    try:
        return decided[position]
    except (IndexError, KeyError, TypeError):
        return None


def estimate_accuracy(questions: Sequence[Question], decided, wrong_indices) -> float:
    """估这一页的真实正确率（0–100），口径写死如下（不做隐藏的宽容）：

    1. 分母 = 题目总数，主观题（简答/口语/录音）也算进去；
    2. 主观题按"已决定即算对"处理：页面上这类题提交就有分，没有对错可判，
       所以它们既不加分也不扣分（只稀释分母）；
    3. 客观题：wrong_indices 点名的算错；
    4. 客观题的空答案算错（没作答就是没分，这一点上游经常漏算，
       导致"估出来 92%、平台给 71%"，本函数把它算进来）；
    5. decided 里找不到答案、或答案全是空白，同样按空答案处理；
    6. 0 道题回 100.0（没有可错的题）。

    decided 支持两种形状：{Question.index: [答案, ...]} 的 dict，
    或按题目顺序排列的等长列表。
    """
    items = list(questions)
    total = len(items)
    if total == 0:
        return 100.0
    wrong_set = set()
    for value in wrong_indices or []:
        try:
            wrong_set.add(int(value))
        except (TypeError, ValueError):
            continue
    wrong = 0
    for position, question in enumerate(items):
        if question.index in wrong_set:
            wrong += 1
            continue
        if question.kind not in OBJECTIVE_KINDS:
            continue
        if _blank(_pick_answers(decided, question, position)):
            wrong += 1
    return _accuracy_from(total, wrong)


# ---------------------------------------------------------------- 落地
def apply(
    questions: Sequence[Question],
    target_accuracy,
    *,
    rng: Optional[random.Random] = None,
) -> Dict[int, List[str]]:
    """按目标正确率给出"要覆盖上去的答案"，键是 Question.index。

    只包含真正需要改的题：
      - 计划里没点名的题不在表里（调用方保留原答案）；
      - 扰动候选耗尽、结果与原答案等价（same_as 判等价）的题也不在表里 ——
        这种情况宁可少错一道，也不要写一个"看起来改了其实没错"的答案进去；
      - plan_wrong 的 keep_indices 不启用（apply 不带该参数：预算只影响计划，
        需要"自然错"的场景由调用方拿着 WrongPlan.keep_indices 自己跳过）。

    返回的字典按 Question.index 升序插入，本函数不修改 questions。
    """
    rnd = rng if rng is not None else random.Random()
    plan = plan_wrong(questions, target_accuracy, rng=rnd)
    by_index = {q.index: q for q in questions}
    out: Dict[int, List[str]] = {}
    for idx in sorted(plan.indices):
        question = by_index.get(idx)
        if question is None:
            continue
        original = [str(value) for value in (question.answers or [])]
        mutated = mutate(question, original, rng=rnd)
        if _same_answers(original, mutated):
            continue
        out[idx] = mutated
    return out
