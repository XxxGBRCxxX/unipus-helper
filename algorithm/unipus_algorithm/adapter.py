"""上游（`UnipusAI_Helper.py`）对象与本算法层之间的适配层。

为什么要有这一层
----------------
上游的 `Question`（`UnipusAI_Helper.py:362`）是"页面元素 + 业务字段"的混合体：
`number / text / q_type / element / options / inputs / banked_blanks / blank_count / group ...`，
其中 `element`、`inputs` 是活的 Selenium 对象，`q_type` 是 `QuestionType` 枚举。
本算法层只认 `model.Question`（纯数据），所以需要在边界上做一次**单向翻译**，
并把"枚举名 → 题型"的映射集中在一处 —— 分散在各处写 `if q_type == QuestionType.X`
正是上游 25 个策略类难以测试的原因。

设计约束
--------
- **鸭子类型**：不 import 上游任何东西（不依赖 Selenium、不依赖 18k 行的主程序），
  只读属性；上游对象缺字段就用默认值，绝不 AttributeError。
- **单向**：只做"上游 → 算法层"；答案回填仍然由上游的 `AnswerExecutor` 负责（它握着 DOM 元素）。
  唯一例外是 `align_to_upstream`，它把对齐结果摊平成上游 `_answer_api_align` 期望的
  `(大题下标, 扁平答案列表)` 形态。
- **不猜题型**：认不出的 `q_type` 一律 `KIND_UNKNOWN`（不参与自动作答），
  因为"猜错题型"的代价是把答案填进错误的控件。
"""

from __future__ import annotations

from typing import Any, Iterable, List, Optional, Sequence, Tuple

from . import model
from .official import expand_slots

# 题型枚举名 -> 本层题型。
# 键一律用**大写枚举名**，不认中文/中文别名 —— 上游只在枚举上加值，不会改名。
QUESTION_TYPE_KINDS = {
    "SINGLE_CHOICE": model.KIND_SINGLE,
    "LISTENING_CHOICE": model.KIND_SINGLE,
    "VIDEO_CHOICE": model.KIND_SINGLE,
    "MULTIPLE_CHOICE": model.KIND_MULTI,
    "TRUE_FALSE": model.KIND_TF,
    "FILL_IN": model.KIND_FILL,
    "LISTENING_FILL_IN": model.KIND_FILL,
    "BANKED_CLOZE": model.KIND_BANKED,
    "DROPDOWN_SELECT": model.KIND_DROPDOWN,
    "SORTING": model.KIND_SORTING,
    "MATCHING": model.KIND_PAIRS,
    "PARAGRAPH_MATCHING": model.KIND_PAIRS,
    "LINK_MATCH": model.KIND_PAIRS,
    "TEXT": model.KIND_SHORT,
    "DISCUSSION_BOARD": model.KIND_SHORT,
    "MY_VOICE_TEXT": model.KIND_SHORT,
    "RECORD": model.KIND_RECORD,
    "ORAL_ALOUD": model.KIND_SPEAKING,
    "VIDEO_DUB": model.KIND_SPEAKING,
    # 纯交互/媒体节点：没有"答案"这回事，交给上游自己播完
    "VIDEO": model.KIND_UNKNOWN,
    "AUDIO": model.KIND_UNKNOWN,
    "VOCABULARY_FLASHCARD": model.KIND_UNKNOWN,
    "SELF_CHECK": model.KIND_UNKNOWN,
    "CHECKLIST": model.KIND_UNKNOWN,
    "GENERIC_REPLY": model.KIND_UNKNOWN,
}

# 这些题型"一道题吃几个子项"由空数决定（其余题型一道题恒定一个子项）
_BLANK_KINDS = frozenset({model.KIND_FILL, model.KIND_BANKED})


def _enum_name(value: Any) -> str:
    """把 `QuestionType.SINGLE_CHOICE` 或字符串转成大写名字；认不出回空串。"""
    if value is None:
        return ""
    name = getattr(value, "name", None)
    if isinstance(name, str) and name:
        return name.upper()
    text = str(value).strip()
    if not text:
        return ""
    # 形如 "QuestionType.SINGLE_CHOICE" 的 str(Enum) 兜底
    if "." in text:
        text = text.rsplit(".", 1)[-1]
    return text.upper()


def kind_of_question_type(value: Any) -> str:
    """上游 `q_type` -> 本层题型。认不出回 `KIND_UNKNOWN`（绝不猜）。"""
    return QUESTION_TYPE_KINDS.get(_enum_name(value), model.KIND_UNKNOWN)


def _option_texts(options: Any) -> List[str]:
    """选项统一成文本列表：`Option(text=...)` / 裸字符串都认。"""
    texts: List[str] = []
    for option in options or []:
        if isinstance(option, str):
            texts.append(option)
        else:
            text = getattr(option, "text", None)
            texts.append("" if text is None else str(text))
    return texts


def _blank_count(upstream: Any) -> int:
    for attr in ("blank_count", "answer_count"):
        value = getattr(upstream, attr, None)
        if isinstance(value, int) and value > 0:
            return value
    inputs = getattr(upstream, "inputs", None) or []
    try:
        return len(inputs)
    except TypeError:
        return 0


def to_question(upstream: Any, index: Optional[int] = None) -> model.Question:
    """把上游 `Question` 翻成 `model.Question`（纯数据，不带 DOM 元素）。

    `index` 不给就用上游的 `number`（上游从 1 开始，本层内部只当标签用，不参与运算）。
    """
    kind = kind_of_question_type(getattr(upstream, "q_type", None))
    number = getattr(upstream, "number", None)
    if index is None:
        index = number if isinstance(number, int) else 0
    options = _option_texts(getattr(upstream, "options", None))
    blanks = _blank_count(upstream) if kind in _BLANK_KINDS else 0
    data_type = _enum_name(getattr(upstream, "q_type", None)).lower()
    material = getattr(upstream, "directions", "") or ""
    return model.Question(
        index=int(index),
        kind=kind,
        prompt=str(getattr(upstream, "text", "") or ""),
        options=options,
        blanks=blanks,
        data_type=data_type,
        material=str(material),
    )


def to_questions(upstreams: Iterable[Any], *, start: int = 0) -> List[model.Question]:
    """批量翻译；序号按**本组内顺序**重排（上游 `number` 可能跨页连续，不能直接当组内下标）。"""
    return [to_question(item, index=start + offset)
            for offset, item in enumerate(upstreams or [])]


def to_group(upstreams: Sequence[Any], index: int = 0, *, node: str = "",
             group_id: str = "") -> model.AnswerGroup:
    """把"页面上的一个大题（一组小问）"翻成 `model.AnswerGroup`。

    注意：上游的"一道题"有时是"一个小问"，有时是"一整组"（发布模式的 group）；
    传进来的必须已经是**同一组**。混组会让子项数算错，进而对齐全错。
    """
    questions = to_questions(upstreams)
    return model.AnswerGroup(index=index, questions=questions, node=node, group_id=group_id)


def to_groups(pages: Sequence[Sequence[Any]], *, node: str = "") -> List[model.AnswerGroup]:
    """页面上的所有大题（`pages` 里每一项是一组）。"""
    return [to_group(items, index=i, node=node) for i, items in enumerate(pages or [])]


def align_to_upstream(results: Sequence[Any],
                      groups: Sequence[model.AnswerGroup]) -> List[Tuple[int, List[str]]]:
    """把对齐结果摊平成上游 `_answer_api_align` 想要的 `(大题下标, 扁平答案列表)`。

    上游的扁平列表是"按小问顺序把每个小问的答案铺开"（多空填空铺 2 个、单选铺 1 个），
    所以这里必须用 `expand_slots` 的同一口径铺 —— 两边各铺一遍，
    就是"数量对得上、位置错一位"的经典来源。

    - 只回 `accepted=True` 的项，按 `group_index` 升序（上游按顺序消费）；
    - 找不到原组的项直接跳过（宁可少交一题，也不交位置不明的答案）；
    - 子项不够时补空串（上游按 `""` 当"这空没答案"处理，不会乱填）。
    """
    by_index = {group.index: group for group in groups or []}
    accepted = [item for item in (results or []) if getattr(item, "accepted", False)]
    accepted.sort(key=lambda item: item.group_index)
    flat: List[Tuple[int, List[str]]] = []
    for item in accepted:
        group = by_index.get(item.group_index)
        if group is None:
            continue
        values: List[str] = []
        for offset, slot_count in enumerate(expand_slots(group)):
            chunk = list(item.values[offset]) if offset < len(getattr(item, "values", [])) else []
            if len(chunk) < slot_count:
                chunk = chunk + [""] * (slot_count - len(chunk))
            values.extend(chunk[:slot_count])
        flat.append((item.group_index, values))
    return flat
