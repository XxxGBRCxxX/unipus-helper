"""答案解析器族：把"一段人/AI 写的答案文本"变成**可以往页面里填的值**。

为什么需要一个族而不是一个函数：
- 同一个字符串 `"1. A 2. B"` 在单选（每题一个字母）、排序（要的是 0 基下标）、
  连线（要的是左右配对）、选词填空（要的是词本身）里含义完全不同；
- 九个参考实现各自只覆盖了自己遇到的那一两种形态，并且大量靠"取第一个字母"糊过去
  （`NealJun` 缺标答直接填 "A"，`Uer` 用 `charCodeAt()-65` 硬算下标）——
  这些在选项乱序或题型判断错误时会静默填错。

本模块的规矩：
1. **认不出就返回空**，绝不猜（空答案会被上层判成"这题没解决"，比填错好）；
2. 每个解析器都带 `confidence`，因为上层（accuracy / pipeline）要按可信度决定
   "敢不敢用它来抽错、要不要回退到 AI"；
3. 解析器全部纯函数，输入限 str / list，输出限 list / dict / 数据类。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from . import model
from .text import (
    clean_option_text,
    normalize_text,
    option_letter,
    similarity,
    split_numbered,
    strip_all,
    to_halfwidth,
)

# 答案文本里常见的"标签前缀"，剥掉它们再解析
_LABEL_PREFIX = re.compile(
    r"^\s*(?:answer|answers|答案|正确答案|参考答案|标准答案|解析)\s*[:：]?\s*",
    re.IGNORECASE,
)
# 单选题/多选题之类的题型标注（AI 爱加，解析时要无视）
_KIND_LABEL = re.compile(
    r"^\s*(?:单选题?|多选题?|判断题?|填空题?|排序题?|连线题?|匹配题?)\s*[:：]\s*", re.IGNORECASE
)
# 只有字母的串（允许分隔符）：用于单选/多选
_LETTER_RUN = re.compile(r"^[A-Za-z](?:[\s,，、/;&+和]*[A-Za-z])*$")
# 编号 + 字母：`1. A`、`(2)B`、`3、c`
_NUMBERED_LETTER = re.compile(r"(\d{1,2})\s*[.、:：)）]\s*\(?([A-Za-z])\)?")
# 句子/词里的"看起来像答案"的候选（填空兜底用）
_BOILERPLATE = re.compile(
    r"(?:^|\s)(?:the answer is|it is|答案(?:应|是|为)|填入|应填)\s*[:：]?\s*", re.IGNORECASE
)

# 判断题的"整串就等于"集合：只有整串落在这里才算 0.98 的可信
_TF_EXACT_TRUE = frozenset({"T", "TRUE", "Y", "YES", "CORRECT", "对的", "正确的"})
_TF_EXACT_FALSE = frozenset({"F", "FALSE", "N", "NO", "INCORRECT", "WRONG", "错的", "错误的"})


@dataclass
class AnswerParse:
    """一次解析的结果。"""

    values: List[str] = field(default_factory=list)
    confidence: float = 0.0
    kind: str = model.KIND_UNKNOWN
    note: str = ""

    def __bool__(self) -> bool:
        return bool(self.values)


# ---------------------------------------------------------------- 通用清洗
def clean_answer_text(text: str, keep_tail: bool = False) -> str:
    """去标签前缀、题型标注、"the answer is" 这类套话，统一全角与空白。

    keep_tail=True 时**不动句末标点** —— 翻译/简答里那个句号是答案的一部分，
    选择题与填空才需要把 "。" "," 这类尾巴当噪声去掉（否则"A。"对不上选项 A）。
    """
    out = to_halfwidth(text or "")
    prev = None
    while prev != out:                      # 前缀可能叠好几层（"答案：单选：A"）
        prev = out
        out = _LABEL_PREFIX.sub("", out, count=1)
        out = _KIND_LABEL.sub("", out, count=1)
    out = _BOILERPLATE.sub(" ", out)
    out = out.strip()
    return out if keep_tail else out.strip("。.;；,，")


def letters_from_text(text: str, option_count: int, multi: bool = False) -> List[str]:
    """从任意文本里抽选项字母（按出现顺序，去重，越界丢弃）。

    判据刻意保守：单个字母只有在"整段就是字母串"或"跟在编号/逗号后面"时才算，
    否则 `"a apple"` 里的 a 会被误当选项。`i` 单字母是罗马数字常客，单独出现且
    选项数 >= 9 时才认。
    """
    if option_count <= 0:
        return []
    valid = {chr(65 + i) for i in range(min(option_count, 26))}
    body = clean_answer_text(text)
    if not body:
        return []
    letters: List[str] = []
    if _LETTER_RUN.match(body):
        for ch in strip_all(body).upper():
            if ch in valid and ch not in letters:
                letters.append(ch)
    else:
        for match in re.finditer(r"(?<![A-Za-z])([A-Za-z])(?![A-Za-z])", body):
            ch = match.group(1).upper()
            if ch in valid and ch not in letters:
                letters.append(ch)
    # 选项里有大写字母 i 的干扰：'I' 与 'l' 在 OCR 里几乎同形，认了一个就够了
    if len(letters) == 1 and letters[0] == "I" and "I" not in valid:
        return []
    if not multi:
        return letters[:1]
    letters.sort(key=lambda c: ord(c))
    return letters


def parse_choice_letters(text: str, option_count: int, multi: bool = False) -> AnswerParse:
    """单选/多选：返回字母列表。多选题若只回了一个字母，照样接受（可能是单答案多选）。"""
    letters = letters_from_text(text, option_count, multi)
    if not letters:
        return AnswerParse([], 0.0, model.KIND_MULTI if multi else model.KIND_SINGLE,
                           "认不出选项字母")
    kind = model.KIND_MULTI if multi else model.KIND_SINGLE
    confidence = 0.98 if _LETTER_RUN.match(clean_answer_text(text)) else 0.82
    if multi and len(letters) < 2:
        confidence -= 0.1
    return AnswerParse(letters, confidence, kind, "")


def parse_true_false(text: str) -> AnswerParse:
    """判断题：T/F。识别 True/False/T/F/正确/错误/对/错/√/×/YES/NO。

    `AccuracyController._normalize_tf` 的老正则 `(?<![A-Z])(TRUE|FALSE|T|F)(?![A-Z])`
    会把 `"FALSE"` 里的 `"F"` 先命中（因为 `FALSE` 里的 F 后面是 A，被否，还好），
    但会把 `"T of F"` 这种真英语句子里的 T 认成答案。这里改成"先长词后短词 + 整串优先"。
    """
    body = clean_answer_text(text).strip()
    if not body:
        return AnswerParse([], 0.0, model.KIND_TF, "空答案")
    compact = strip_all(body).upper()
    if compact in _TF_EXACT_TRUE:
        return AnswerParse(["T"], 0.98, model.KIND_TF, "")
    if compact in _TF_EXACT_FALSE:
        return AnswerParse(["F"], 0.98, model.KIND_TF, "")
    # 中文/符号（"正确"、"对"、"√" / "错误"、"×"）：两边同时出现视为矛盾，不猜
    has_true = any(key in body for key in ("正确", "对", "√", "是")) or re.search(r"(?i)\btrue\b", body)
    has_false = any(key in body for key in ("错误", "错", "×")) or re.search(r"(?i)\bfalse\b", body)
    if has_true and not has_false:
        return AnswerParse(["T"], 0.85, model.KIND_TF, "")
    if has_false and not has_true:
        return AnswerParse(["F"], 0.85, model.KIND_TF, "")
    # 句首就断言（"False, because …"）—— 只要不是两边都提
    head = re.match(r"(?i)^\s*(TRUE|FALSE|T|F|YES|NO|CORRECT|INCORRECT)\b", body)
    if head:
        word = head.group(1).upper()
        value = "F" if word in {"FALSE", "F", "NO", "INCORRECT"} else "T"
        return AnswerParse([value], 0.8, model.KIND_TF, "按句首判断")
    return AnswerParse([], 0.0, model.KIND_TF, "既不像正确也不像错误")


def parse_numbered_letters(text: str, total: int, option_count: int) -> Dict[int, str]:
    """`1. A 2. C 3. B` -> {0: 'A', 1: 'C', 2: 'B'}（题号转 0 基）。

    题号可能从 0 或 1 开始、可能跳号：先看最小号，`0` 存在就按 0 基，否则按 1 基。
    找不到编号时退化成"按出现顺序"（要调用方自己判断可不可信）。
    """
    body = clean_answer_text(text)
    pairs = _NUMBERED_LETTER.findall(body)
    if not pairs:
        letters = letters_from_text(body, option_count, multi=True)
        if not letters:
            return {}
        return {i: letters[i] for i in range(min(total, len(letters)))}
    numbers = [int(n) for n, _ in pairs]
    base = 1 if min(numbers) >= 1 else 0
    out: Dict[int, str] = {}
    for number, letter in zip(numbers, [letter for _, letter in pairs]):
        index = number - base
        option_index = ord(letter.upper()) - 65
        if 0 <= index < total and 0 <= option_index < max(option_count, 1):
            out[index] = letter.upper()
    return out


def parse_sorting(text: str, item_count: int) -> AnswerParse:
    """排序题：返回 0 基下标顺序。

    三种写法都认：
    - `3,1,2` / `3 1 2`      → 数字是"第几位"，转 0 基
    - `C A B` / `CAB`        → 字母是"第几个选项"，转下标
    - `1=C 2=A 3=B`          → 左序号右字母，取字母序
    """
    body = clean_answer_text(text)
    if item_count <= 0:
        return AnswerParse([], 0.0, model.KIND_SORTING, "没有可排序项")
    pair_form = re.findall(r"(\d{1,2})\s*[=:：]\s*\(?([A-Za-z])\)?", body)
    if len(pair_form) >= 2:
        order = [ord(letter.upper()) - 65 for _, letter in pair_form]
    else:
        numbers = [int(n) for n in re.findall(r"\d{1,2}", body)]
        letters = [ch for ch in strip_all(body).upper() if "A" <= ch <= "Z"]
        # 形如 `1. C\n2. A\n3. B`：数字是从 1 开始的连续项号，字母才是真正的顺序。
        # 旧逻辑把数字当顺序、把字母当噪声，结果把"按 C→A→B 排"读成"按原顺序排"。
        labelled = (numbers == list(range(1, item_count + 1)) and len(letters) == item_count)
        if not labelled and len(numbers) >= min(2, item_count) and (
                not letters or len(numbers) >= len(letters)):
            base = 0 if 0 in numbers else 1
            order = [n - base for n in numbers]
        elif letters:
            order = [ord(ch) - 65 for ch in letters]
        else:
            return AnswerParse([], 0.0, model.KIND_SORTING, "认不出顺序")
    order = [i for i in order if 0 <= i < item_count]
    # 去重（重复下标意味着解析错了，保留首次出现）
    seen: List[int] = []
    for index in order:
        if index not in seen:
            seen.append(index)
    if len(seen) != item_count:
        note = f"顺序不全（{len(seen)}/{item_count} 项）"
        return AnswerParse(seen, 0.55, model.KIND_SORTING, note)
    return AnswerParse(seen, 0.92, model.KIND_SORTING, "")


def parse_pairs(text: str, left_count: int, right_count: int) -> AnswerParse:
    """连线/匹配：返回 `[右下标, 右下标, ...]`，下标 i 对应左项 i。

    `1-A 2-C 3-B`、`1.A、2.B.C`、`A-2 B-1`（左右反过来写）都要能认。
    """
    body = clean_answer_text(text)
    if left_count <= 0 or right_count <= 0:
        return AnswerParse([], 0.0, model.KIND_PAIRS, "左右项数不清")
    pairs: List[Tuple[int, int]] = []
    for left, right in re.findall(r"(\d{1,2})\s*[-–—=:：>→)）]*\s*([A-Za-z])", body):
        pairs.append((int(left), ord(right.upper()) - 65))
    if not pairs:
        for left, right in re.findall(r"([A-Za-z])\s*[-–—=:：>→)）]*\s*(\d{1,2})", body):
            pairs.append((int(right), ord(left.upper()) - 65))
    if not pairs:
        # 退化成"左侧按顺序配右侧字母串"
        letters = [ch for ch in strip_all(body).upper() if "A" <= ch <= "Z"]
        if len(letters) >= left_count:
            return AnswerParse(
                [min(ord(ch) - 65, right_count - 1) for ch in letters[:left_count]],
                0.6, model.KIND_PAIRS, "只有右侧字母串，按顺序硬配",
            )
        return AnswerParse([], 0.0, model.KIND_PAIRS, "认不出配对")
    numbers = [left for left, _ in pairs]
    base = 0 if min(numbers) == 0 else 1
    mapping: Dict[int, int] = {}
    for left, right in pairs:
        index = left - base
        if 0 <= index < left_count and 0 <= right < right_count:
            mapping[index] = right
    if len(mapping) != left_count:
        # 配对不全：只回"每条左项配到了什么"，缺的回 -1，并降可信度（让上层决定要不要用）
        partial = [mapping.get(i, -1) for i in range(left_count)]
        return AnswerParse(partial, 0.55 if mapping else 0.0, model.KIND_PAIRS,
                           f"配对不全（{len(mapping)}/{left_count}）")
    return AnswerParse([mapping[i] for i in range(left_count)], 0.92, model.KIND_PAIRS, "")


def parse_banked(text: str, expected: int, pool: Optional[Sequence[str]] = None) -> AnswerParse:
    """选词填空：返回每个空的词。

    优先级：
    1. `1. word\n2. word`（编号）→ 按编号顺序取；
    2. 用 `|` / `；` / 换行分隔；
    3. 空格分隔（数量必须正好等于 expected，否则不认 —— 这句是在踩 `Uer`
       用 `answerss.indexOf(",")` 取逗号前半段导致"多词答案被截断"的坑）。
    给了词库 `pool` 时，把每个值与词库做相似度对齐，用词库里的**原拼写**（页面下拉框
    只认词库里的字符串，大小写/连字符必须一致）。
    """
    body = clean_answer_text(text)
    if expected <= 0:
        return AnswerParse([], 0.0, model.KIND_BANKED, "没有空")
    values: List[str] = []
    numbered = split_numbered(body)
    if len(numbered) >= expected:
        ordered = [v for _, v in numbered]
        values = ordered[:expected]
    if not values:
        for sep in ("|", ";", "；", "\n"):
            if sep in body:
                values = [part.strip() for part in body.split(sep) if part.strip()]
                break
    if not values:
        parts = [part for part in body.split(" ") if part.strip()]
        if len(parts) == expected:
            values = parts
    if not values:
        return AnswerParse([], 0.0, model.KIND_BANKED, "认不出每个空的词")
    values = [_strip_word_noise(v) for v in values[:expected]]
    confidence = 0.9
    if pool:
        aligned: List[str] = []
        for value in values:
            best = max(pool, key=lambda word: similarity(value, word))
            if similarity(value, best) >= 0.7:
                aligned.append(best)
            else:
                aligned.append(value)
                confidence -= 0.15
        values = aligned
    if len(values) < expected:
        confidence -= 0.2
    return AnswerParse(values, max(0.2, confidence), model.KIND_BANKED, "")


def _strip_word_noise(value: str) -> str:
    """去掉词前后的编号、括号、引号、句号（`1. "apple".` -> `apple`）。"""
    out = clean_answer_text(value)
    out = re.sub(r"^\s*\d{1,2}\s*[.、:：)）]\s*", "", out)
    out = out.strip().strip("\"'“”‘’`").strip(" .,;:。，；：")
    return out


def parse_fill_answers(text: str, blanks: int, options: Sequence[str] = ()) -> AnswerParse:
    """一般填空：优先按编号/分隔符拆，其次整段当答案；给了 options 就走选项匹配。

    与 `NealJun` 的 `answers[0].replace(" ","")` 的区别：这里是**先判断有几个空**，
    多空不会把整句塞进第一个空（那正是"填对了却判错"的常见成因）。
    """
    if blanks <= 0:
        return AnswerParse([], 0.0, model.KIND_FILL, "没有空")
    body = clean_answer_text(text)
    if not body:
        return AnswerParse([], 0.0, model.KIND_FILL, "空答案")
    if options:
        letters = letters_from_text(body, len(options), multi=False)
        if letters:
            index = ord(letters[0]) - 65
            return AnswerParse([options[index]], 0.8, model.KIND_FILL, "按选项字母取原文")
        best = max(options, key=lambda opt: similarity(body, opt))
        score = similarity(body, best)
        if score >= 0.72:
            return AnswerParse([best], 0.85, model.KIND_FILL, "按相似度对齐到选项")
    numbered = split_numbered(body)
    if len(numbered) >= blanks and blanks > 1:
        return AnswerParse([_strip_word_noise(v) for _, v in numbered[:blanks]], 0.9,
                           model.KIND_FILL, "")
    for sep in ("|", ";", "；", "\n"):
        if sep in body:
            parts = [_strip_word_noise(part) for part in body.split(sep) if part.strip()]
            if len(parts) >= blanks:
                return AnswerParse(parts[:blanks], 0.85, model.KIND_FILL, "")
    if blanks == 1:
        return AnswerParse([_strip_word_noise(body)], 0.9, model.KIND_FILL, "")
    words = [_strip_word_noise(part) for part in body.split(" ") if part.strip()]
    if len(words) == blanks:
        return AnswerParse(words, 0.7, model.KIND_FILL, "按空格均分")
    return AnswerParse([], 0.0, model.KIND_FILL, f"有 {blanks} 个空但只解析出 {len(words)} 段")


def parse_reference(text: str) -> List[str]:
    """答案册参考文本 -> 答案数组（移植 `Infinite-Unexpired-Love/script.js` 的 `handleData`）。

    那个实现的三条经验值得保留：
    - 以 `Reference:` 开头的段落要整段跳过（它是题源不是答案）；
    - 编号列表的**续行要接到上一条**（换行不等于新答案）；
    - 只有选项字母时按字符逐个取，并把 OCR 的 `CC` 纠成 `C`（`C` 与 `c` 在灰度
      二值化后几乎同形，OCR 常连写两个）。
    但那个实现有个真 bug：`e.match(/[a-zA-Z].*/)` 对无字母行会抛 TypeError（被外层
    `try/except` 吞掉变成"整页没答案"）。这里改成逐行判断、失败行跳过。
    """
    raw = to_halfwidth(text or "")
    lines = [line.strip() for line in raw.splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        return []
    if lines[0].lower().startswith("reference"):
        return []
    # 情况 A：每行一条，行首是编号 —— 续行（不以编号开头）接到上一条
    numbered = [line for line in lines if re.match(r"^\d{1,2}\s*[.、)）]", line)]
    if numbered:
        out: List[str] = []
        for line in lines:
            match = re.match(r"^\d{1,2}\s*[.、)）]\s*(.*)$", line)
            if match:
                body = _strip_word_noise(match.group(1))
                if body and len(body) <= 3 and body.isalpha():
                    body = _fix_double_c(body)
                out.append(body)
            elif out:
                out[-1] = f"{out[-1]} {_strip_word_noise(line)}".strip()
        return [item for item in out if item]
    # 情况 B：整段就是一行/一句
    merged = " ".join(lines)
    letters = [ch for ch in merged.upper() if "A" <= ch <= "Z"]
    if len(letters) >= 2 and len(strip_all(merged)) == len(letters):
        return [_fix_double_c(merged)]
    return [merged]


def _fix_double_c(text: str) -> str:
    """把 OCR 连写的 `CC` 纠成 `C`（只处理纯字母串）。"""
    compact = strip_all(text).upper()
    return re.sub(r"([A-Z])\1+", r"\1", compact) if compact else compact


def parse_any(question: "model.Question", text: str,
              pool: Sequence[str] = ()) -> AnswerParse:
    """按题型分派到上面的解析器（上层只调这一个）。"""
    kind = question.kind
    if kind in (model.KIND_SINGLE, model.KIND_MULTI):
        return parse_choice_letters(text, len(question.options), multi=(kind == model.KIND_MULTI))
    if kind == model.KIND_TF:
        tf = parse_true_false(text)
        if tf:
            return tf
        # 判断题也常以 A/B 选项呈现（A. True / B. False），退化成选项匹配
        letters = letters_from_text(text, len(question.options))
        if letters and question.options:
            index = ord(letters[0]) - 65
            value = "T" if "true" in question.options[index].lower() or question.options[index].strip().startswith("正确") else "F"
            return AnswerParse([value], 0.75, model.KIND_TF, "按 A/B 选项反推 T/F")
        return AnswerParse([], 0.0, model.KIND_TF, "认不出正确/错误")
    if kind == model.KIND_SORTING:
        return parse_sorting(text, max(len(question.options), question.blanks))
    if kind == model.KIND_PAIRS:
        right = question.blanks or len(question.options)
        return parse_pairs(text, max(len(question.options), 1) if question.options else right, right)
    if kind == model.KIND_BANKED:
        return parse_banked(text, max(1, question.blanks), pool)
    if kind == model.KIND_DROPDOWN:
        return parse_fill_answers(text, max(1, question.blanks), question.options)
    if kind == model.KIND_FILL:
        return parse_fill_answers(text, max(1, question.blanks), question.options)
    # 主观题：原样保留文本（不裁剪、不归一化，翻译/写作的换行有意义）
    body = clean_answer_text(text, keep_tail=True)
    if not body:
        return AnswerParse([], 0.0, kind, "空答案")
    return AnswerParse([body], 0.6, kind, "主观题原样返回")


def to_letters(question: "model.Question", values: Sequence[str]) -> List[str]:
    """把任意答案值映射成字母（多选题保序、去重）。用于"答案到底是哪几个选项"。"""
    out: List[str] = []
    for value in values:
        letter = question.letter_of(value)
        if letter and letter not in out:
            out.append(letter)
    if question.kind == model.KIND_MULTI:
        out.sort()
    return out


def describe(parse: AnswerParse) -> str:
    """日志用一句话（不出现半角引号里的中文标点，避免日志解析麻烦）。"""
    if not parse.values:
        return f"{parse.kind}：没解析出来（{parse.note or '原因不明'}）"
    body = " / ".join(str(v) for v in parse.values[:6])
    tail = "" if len(parse.values) <= 6 else f" …共 {len(parse.values)} 个"
    return f"{parse.kind}：{body}{tail}（可信度 {parse.confidence:.2f}）"
