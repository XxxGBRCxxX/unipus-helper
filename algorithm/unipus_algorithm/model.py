"""共享数据模型：题目、大题、课时节点、决策结果。

纯数据 + 极少量派生属性，不依赖任何第三方库、不碰网络与 Selenium。
所有算法模块只在这里定义的结构上工作，避免各模块各造一套 dict。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------- 题型常量
# 取值刻意与上游 unipus_helper 的题型命名保持同一口径（见 docs/reference/9仓库算法对照.md）
KIND_SINGLE = "single"          # 单选
KIND_MULTI = "multi"            # 多选
KIND_TF = "tf"                  # 判断（T/F，页面上常以 single 呈现）
KIND_FILL = "fill"              # 填空
KIND_BANKED = "banked"          # 选词填空（给词库，按空填）
KIND_SORTING = "sorting"        # 排序 / 段落排序
KIND_PAIRS = "pairs"            # 连线 / 匹配（左 N 右 M）
KIND_DROPDOWN = "dropdown"      # 下拉选择
KIND_SHORT = "short"            # 简答、翻译、写作（主观）
KIND_SPEAKING = "speaking"      # 口语 / 朗读 / 录音
KIND_RECORD = "record"          # 录音型（跟读、影音复述）
KIND_UNKNOWN = "unknown"

# 能吃"客观题答案"的题型（官方答案接口 / 题库 / oracle 只对这些有意义）
OBJECTIVE_KINDS = frozenset(
    {KIND_SINGLE, KIND_MULTI, KIND_TF, KIND_FILL, KIND_BANKED, KIND_SORTING, KIND_PAIRS, KIND_DROPDOWN}
)
# 只能从中挑字母的题型
CHOICE_KINDS = frozenset({KIND_SINGLE, KIND_MULTI, KIND_TF})
# 必错不心疼的题型（做"目标正确率"时优先牺牲这些）
FRAGILE_KINDS = frozenset({KIND_FILL, KIND_BANKED, KIND_PAIRS, KIND_SORTING})
# 一题需要"说/录"的题型，时长分配要单独加权
MEDIA_KINDS = frozenset({KIND_SPEAKING, KIND_RECORD})

# 页面 data 属性 -> 内部题型（上游 BaseType 的 17 个值 + 常见别写）
DATA_TYPE_MAP: Dict[str, str] = {
    "single-choice": KIND_SINGLE,
    "multichoice": KIND_MULTI,
    "multiple-choice": KIND_MULTI,
    "multiple_choice": KIND_MULTI,
    "judge": KIND_TF,
    "true-false": KIND_TF,
    "true_false": KIND_TF,
    "input": KIND_FILL,
    "fill": KIND_FILL,
    "fill-blank": KIND_FILL,
    "banked-cloze": KIND_BANKED,
    "material-banked-cloze": KIND_BANKED,
    "basic-scoop-content": KIND_BANKED,
    "sequence": KIND_SORTING,
    "sorting": KIND_SORTING,
    "text-order": KIND_SORTING,
    "textmatch": KIND_PAIRS,
    "match": KIND_PAIRS,
    "matching": KIND_PAIRS,
    "dropdown": KIND_DROPDOWN,
    "select": KIND_DROPDOWN,
    "short_answer": KIND_SHORT,
    "shortanswer": KIND_SHORT,
    "writing": KIND_SHORT,
    "translation": KIND_SHORT,
    "discussion": KIND_SHORT,
    "text-learn": KIND_SHORT,
    "rich-text-read": KIND_SHORT,
    # 视频里的"跟读点"：答案是一段要念出来的话，按录音/口语处理（不是书面简答）
    "video-point-read": KIND_RECORD,
    "exit-ticket": KIND_SHORT,
    "video-popup": KIND_SHORT,
    "video-dub": KIND_RECORD,
    "sentencesforrecord": KIND_RECORD,
    "sentences-to-read": KIND_SPEAKING,
    "speaking": KIND_SPEAKING,
    "oral": KIND_SPEAKING,
    "vocabulary": KIND_SPEAKING,
    "multi-file-upload": KIND_SHORT,
    "multifileupload": KIND_SHORT,
}


# 上游四家的写法互不相同：NealJun/Uer 用 `bankedcloze`/`scoopselection`，
# Duster-Cule 用 `material-banked-cloze`/`short_answer`，dummerchen 用 `itest-section`。
# 别名不补齐的后果是"同一个题型在不同页面被判成 unknown"，然后把整组题的答案错位地
# 塞给下一组 —— 对齐打分只能救回一部分，最省事的做法是这里一次列全。
DATA_TYPE_MAP.update({
    "bankedcloze": KIND_BANKED,
    "banked-cloze": KIND_BANKED,
    "cloze": KIND_BANKED,
    "scoopcloze": KIND_BANKED,
    "scoopselection": KIND_SINGLE,
    "singlechoice": KIND_SINGLE,
    "multi-choice": KIND_MULTI,
    "checkbox": KIND_MULTI,
    "tf": KIND_TF,
    "true-false": KIND_TF,
    "judge": KIND_TF,
    "textmatch": KIND_PAIRS,
    "match": KIND_PAIRS,
    "matching": KIND_PAIRS,
    "paragraphmatch": KIND_PAIRS,
    "shortanswer": KIND_SHORT,
    "short-answer": KIND_SHORT,
    "scoopquestions": KIND_SHORT,
    "sentencesforrecord": KIND_SPEAKING,
    "sentenceforrecord": KIND_SPEAKING,
    "speaking": KIND_SPEAKING,
    "record": KIND_RECORD,
    "dropdown": KIND_DROPDOWN,
    "select": KIND_DROPDOWN,
})


def kind_of_data_type(data_type: str, fallback: str = KIND_UNKNOWN) -> str:
    """把页面上的 data 属性翻译成内部题型；认不出回 fallback（绝不瞎猜成客观题）。"""
    key = (data_type or "").strip().lower()
    if not key:
        return fallback
    if key in DATA_TYPE_MAP:
        return DATA_TYPE_MAP[key]
    # 去掉命名空间前缀后再试一次，例如 "unipus:single-choice"
    tail = key.split(":")[-1]
    return DATA_TYPE_MAP.get(tail, fallback)


# ---------------------------------------------------------------- 题目
@dataclass
class Question:
    """一道"小题"。大题（AnswerGroup）里可能含多道它。"""

    index: int                                  # 全局顺序号，从 0 开始
    kind: str = KIND_UNKNOWN
    prompt: str = ""                            # 题干（阅读/听力材料不算进来）
    options: List[str] = field(default_factory=list)   # 选项原文，顺序 = 页面顺序
    blanks: int = 1                             # 填空数量：判断该题要吃几个答案
    group_index: int = 0                        # 所属大题序号
    slot: int = 0                               # 大题内第几个小题
    data_type: str = ""                          # 页面 data 属性原值，排障用
    material: str = ""                          # 所属阅读/听力材料（可空）
    answers: Optional[List[str]] = None         # 已定的答案（小写后的原串）

    # --- 派生 ---
    @property
    def is_objective(self) -> bool:
        return self.kind in OBJECTIVE_KINDS

    @property
    def option_letters(self) -> List[str]:
        """A、B、C…（最多 26 个，超出不再生成字母）。"""
        return [chr(65 + i) for i in range(min(len(self.options), 26))]

    def letter_of(self, value: str, fuzzy: bool = True) -> Optional[str]:
        """把一个选项值（原文/字母/带标点）映射成字母。找不到回 None。"""
        from .text import clean_option_text, similarity, strip_all
        raw = (value or "").strip()
        if not raw:
            return None
        up = strip_all(raw).upper()
        if len(up) == 1 and "A" <= up <= "Z" and up in self.option_letters:
            return up
        target = clean_option_text(raw)
        best: Optional[Tuple[float, str]] = None
        for i, opt in enumerate(self.options):
            if i >= 26:
                break
            letter = chr(65 + i)
            candidate = clean_option_text(opt)
            score = similarity(target, candidate)
            # 包含关系单独给分：模型答 "Banana"、选项写 "Banana split" 时，字面相似度
            # 只有 0.6 上下，会掉到 fuzzy 阈值以下；而人一眼就知道它指的是 B。
            if target and candidate and (target in candidate or candidate in target):
                overlap = min(len(target), len(candidate)) / max(len(target), len(candidate))
                score = max(score, 0.75 + 0.2 * overlap)
            if score >= 1.0:
                return letter
            if best is None or score > best[0]:
                best = (score, letter)
        if fuzzy and best is not None and best[0] >= 0.72:
            return best[1]
        return None

    def answer_letters(self) -> List[str]:
        """当前答案映射成字母序列（多选保序去重）；无法映射的一律丢弃。"""
        out: List[str] = []
        for value in self.answers or []:
            letter = self.letter_of(value)
            if letter and letter not in out:
                out.append(letter)
        return out

    def text_signature(self) -> str:
        """题干 + 选项的归一化签名，用于题库去重与"同一题"判定。"""
        from .text import signature
        return signature(self.prompt, self.options)

    def __repr__(self) -> str:  # 便于 selftest 打印
        return f"Question(#{self.index} {self.kind} blanks={self.blanks} opts={len(self.options)})"


# ---------------------------------------------------------------- 大题
@dataclass
class AnswerGroup:
    """页面上的一"大题"（官方答案接口返回的 items[i] 与它一一对应）。"""

    index: int
    questions: List[Question] = field(default_factory=list)
    node: str = ""
    group_id: str = ""

    @property
    def item_count(self) -> int:
        """官方答案里这道大题应有几个子项（= 各小题 blanks 之和）。"""
        total = 0
        for q in self.questions:
            total += max(1, q.blanks) if q.kind in (KIND_FILL, KIND_BANKED) else 1
        return total

    @property
    def prompt_text(self) -> str:
        return " ".join(q.prompt for q in self.questions if q.prompt)


def build_groups(questions: Sequence[Question]) -> List[AnswerGroup]:
    """按 group_index 把散题聚成大题，保持原顺序。"""
    buckets: Dict[int, AnswerGroup] = {}
    for q in questions:
        group = buckets.get(q.group_index)
        if group is None:
            group = AnswerGroup(index=q.group_index, node="")
            buckets[q.group_index] = group
        group.questions.append(q)
    for group in buckets.values():
        group.questions.sort(key=lambda q: (q.slot, q.index))
    return [buckets[k] for k in sorted(buckets)]


# ---------------------------------------------------------------- 课时节点
@dataclass
class NodeTask:
    """课程目录里的一个节点（一次"要刷什么"）。"""

    node: str                                   # 节点 id（地址里那一段）
    title: str = ""
    kind: str = ""                              # video / audio / reading / quiz / discussion / unknown
    duration: int = 0                           # 已知媒体时长（秒）；0 = 不知道
    weight: float = 1.0                         # 静态权重（阅读类常比视频轻）
    required: float = 0.0                       # 平台要求的最短停留（秒，0=无要求）
    order: int = 0
    locked: bool = False                        # 依赖未满足时不能先刷

    @property
    def min_seconds(self) -> float:
        """这个节点无论如何要花掉的时间下限。

        口径就是"节点自己声明的时长与必填时间取大"：**这里不加任何拍脑袋的全局下限**。
        `duration` 缺失（0）就老实回 0，由调度器（schedule.plan）按 `floor_seconds`
        统一补 —— 下限写在节点里会让"总时长为 0 就按权重平分"这条调度契约永远触发不了。
        """
        return max(self.required, float(self.duration or 0.0))


# ---------------------------------------------------------------- 决策
SOURCE_CACHE = "cache"          # 本机答案缓存（k 当天有效）
SOURCE_OFFICIAL = "official"    # 官方答案接口
SOURCE_BANK = "bank"            # 本地题库/OCR 文本
SOURCE_ORACLE = "oracle"        # 提交-回读
SOURCE_AI = "ai"                # 大模型生成
SOURCE_FALLBACK = "fallback"    # 兜底（跳过/留空/占位）
SOURCE_PRIORITY: Tuple[str, ...] = (
    SOURCE_CACHE,
    SOURCE_OFFICIAL,
    SOURCE_BANK,
    SOURCE_ORACLE,
    SOURCE_AI,
    SOURCE_FALLBACK,
)


@dataclass
class Decision:
    """一道题最终用哪个来源的答案，以及凭据（置信度、备注）。"""

    index: int
    source: str
    answers: List[str] = field(default_factory=list)
    confidence: float = 0.0
    note: str = ""
    letters: List[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not self.answers and not self.letters


@dataclass
class NodePlan:
    """整页的执行计划（时长 + 每题的决策）。"""

    node: str = ""
    seconds: float = 0.0
    decisions: List[Decision] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    @property
    def decided(self) -> int:
        return sum(1 for d in self.decisions if not d.empty)

    def by_source(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for d in self.decisions:
            out[d.source] = out.get(d.source, 0) + 1
        return out


def parse_target_accuracy(raw: Any) -> Tuple[float, float]:
    """目标正确率：'85' / '80-90' / '85%' -> (下限, 上限)。

    与上游 accuracy_control.parse_target_accuracy 同语义，但额外容忍全角波浪线与空格。
    """
    import re

    if raw is None:
        raise ValueError("目标正确率不能为空")
    if isinstance(raw, (tuple, list)):
        # 上层已经解析成 (下限, 上限) 再传下来是常见形态，这里直接接受，
        # 免得调用方为了"再进一层"而把元组拼成字符串又解析一遍。
        if len(raw) != 2:
            raise ValueError("目标正确率区间要恰好两个数（下限、上限）")
        raw = f"{raw[0]}-{raw[1]}"
    text = str(raw).strip()
    if not text:
        raise ValueError("目标正确率不能为空")
    match = re.match(
        r"^\s*(\d+(?:\.\d+)?)\s*%?\s*(?:[-~–—－～]\s*(\d+(?:\.\d+)?)\s*%?)?\s*$", text
    )
    if not match:
        raise ValueError(f"目标正确率必须是 0–100 之间的数值：{raw!r}")
    low = float(match.group(1))
    high = float(match.group(2)) if match.group(2) is not None else low
    if not (0.0 <= low <= 100.0 and 0.0 <= high <= 100.0):
        raise ValueError("目标正确率必须是 0–100 之间的数值")
    if low > high:
        raise ValueError("目标正确率区间需满足 0 ≤ 下限 ≤ 上限 ≤ 100")
    return low, high
