"""题库层：入库（文本 -> Record）、检索（Question -> Hit）、闸门（threshold）。

为什么要有这一层：
- 三个参考项目各带半套题库：Infinite-Unexpired-Love 用 pytesseract（--psm 4、二值化阈值 180）
  把答案册扫描件 OCR 成文本，再用正则剔掉噪声行；页面脚本 handleData() 把 "Reference:" 段落
  解析成答案数组；官方答案接口直接给 items。三种"入库格式"互不兼容。
- 本机应用侧没有题库层，只有一份按课时、当天有效的"答案缓存"。
- 所以缺的正是两头：把各种来源的文本收敛成同一种记录（入库），以及给一道题找回答案并给出
  "敢不敢用"的分数（检索 + 闸门）。

依赖：只用 model.py 的题型常量与 text.py 的归一化/相似度函数，零第三方库、不联网、不碰 Selenium。
这样"题库判定"与"目标正确率的扰动判定"共用同一套分数标尺，不会出现两处结论打架。

阈值 0.72 的来历（text.similarity = 0.6 * Dice 二元组 + 0.4 * 归一化编辑比）：
- 同一道题的两份录入（一次 OCR、一次手工，或两个单元的重复题），差异只有题号、标点、
  一两个错字时，通常落在 0.85 以上；实测同文只是"空题号"差异时是 0.95 以上。
- 相似度对"长度"很敏感：题干越短、换掉的词越关键，分数掉得越快。同一模板换掉关键名词的
  短题干（"The capital of ___ is Paris." 换国家）会掉到 0.6 附近；而长句模板（整段听写）
  即使换了两三个空，也仍有 0.8 左右 —— 这是本层最容易被骗的位置，见模块末尾的提醒。
- 因此 0.72 取在"同题下沿"与"异题上沿"之间，并且与文本层既有口径（model.Question.letter_of
  的 0.72）一致。它只是默认值，AnswerBank.threshold 可以按 OCR 质量上下调。

已知会被骗的情况（写在这里，免得下次当成 bug 查）：同一大题的相邻小题，题干只差一个空位号
或只差一个疑问词，选项又都是通用四项（A/B/C/D 的文字完全一样）时，prompt 与 options 两项都
很高，总分能过 0.72 —— 但答案不同。所以 answer 之外一定要保留 Record.prompt 原文，让上层
（写题面的模块）自己再核一遍题号。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .model import KIND_SINGLE, KIND_TF, KIND_UNKNOWN, Question
from .text import (
    bigrams,
    clean_option_text,
    keyword_set,
    option_letter,
    signature,
    similarity,
    split_numbered,
    strip_all,
    to_halfwidth,
)

__all__ = [
    "AnswerBank",
    "Hit",
    "Record",
    "build_records",
    "clean_ocr_text",
    "option_set_similarity",
    "parse_numbered_answers",
    "parse_reference_block",
    "score_record",
    "DEFAULT_THRESHOLD",
]

# ---------------------------------------------------------------- 打分权重
DEFAULT_THRESHOLD = 0.72      # 过闸门才敢用；理由见模块 docstring
W_PROMPT = 0.55               # 题干相似度
W_OPTIONS = 0.35              # 选项集合相似度
W_KIND = 0.10                 # 题型一致加成
KIND_MISMATCH_FACTOR = 0.6    # 题型冲突时总分乘它（不是把该项清零，题面信息仍然作数）
COMPONENT_HIT = 0.72          # 单项算"命中"的下沿，只用来写 why

SOURCE_REFERENCE = "reference"   # 入库来源：参考文本（"Reference:" 段落）
FORMAT_TAG = "unipus-answer-bank"
FORMAT_VERSION = 1

# 检索剪枝参数：候选太少时补同 kind 桶 / 全表，候选太多时按共享关键词数截断
POOL_MIN = 8
POOL_MAX = 400

# ---------------------------------------------------------------- OCR 噪声判据
# 纯数字（页码）
_RE_ONLY_NUMBER = re.compile(r"^\d{1,4}$")
# "题号 + 页码"，例如 "1. 12" / "3) 45"：整行没有任何字母才判为噪声
_RE_NUMBER_AND_PAGE = re.compile(r"^\d{1,2}\s*[.、)）:：]?\s*\d{1,4}$")
# "Page 12" / "p.7" / "pp. 8-9"
_RE_PAGE_MARK = re.compile(r"^(?:pages?|p|pp)\.?\s*\d{1,4}(?:\s*[-~]\s*\d{1,4})?$", re.IGNORECASE)
# 版权行：© / (c) / Copyright 开头
_RE_COPYRIGHT = re.compile(r"^(?:©|\(c\)|（c）|copyright\b)", re.IGNORECASE)
# 行末连字符 + 下一行小写字母 = 断词
_RE_SOFT_HYPHEN = re.compile(r"[-\u2010\u2011]\s*\r?\n\s*(?=[a-z0-9])")
_RE_SPACE_RUN = re.compile(r"[ \t\u00a0\u2000-\u200a]+")
_RE_HAN = re.compile(r"[\u4e00-\u9fff]")

# ---------------------------------------------------------------- 结构判据
_RE_REFERENCE_PREFIX = re.compile(r"^\s*reference[s]?\s*[:：]\s*", re.IGNORECASE)
_RE_BLOCK_START = re.compile(r"^\s*\(?(\d{1,2})\)?\s*[.、)）:：]\s*(.*)$")
_RE_ANSWER_MARK = re.compile(
    r"^\s*(?:answers?|answer\s*key|key|correct\s*answers?|参考答案|正确答案|答案|答)\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)
_RE_ANSWER_ARROW = re.compile(r"^\s*(?:>>|=>|->)\s*(.+)$")
_RE_LETTER_CELL = re.compile(r"[A-Z]{1,6}")
_RE_UPPER_ONLY = re.compile(r"[A-Z]{1,26}")


# ================================================================ 数据模型
@dataclass
class Record:
    """题库里的一条记录：一道题的题面 + 答案 + 出处。

    sig 永远由"题干 + 选项"派生（__post_init__ 里重算，不信任外部传进来的值）：
    去重、直查命中都靠它，手写错的签名会让同一条题进两次。
    """

    unit: str = ""
    prompt: str = ""
    options: List[str] = field(default_factory=list)
    answers: List[str] = field(default_factory=list)
    kind: str = KIND_UNKNOWN
    source: str = ""
    sig: str = ""

    def __post_init__(self) -> None:
        self.unit = (self.unit or "").strip()
        self.prompt = (self.prompt or "").strip()
        raw_options = self.options
        if isinstance(raw_options, str):
            raw_options = [raw_options]
        self.options = [str(o).strip() for o in (raw_options or []) if str(o).strip()]
        raw_answers = self.answers
        if isinstance(raw_answers, str):
            raw_answers = [raw_answers]
        self.answers = [str(a).strip() for a in (raw_answers or []) if str(a).strip()]
        self.kind = (self.kind or KIND_UNKNOWN).strip() or KIND_UNKNOWN
        self.source = (self.source or "").strip()
        self.sig = signature(self.prompt, self.options)

    # --- 序列化 ---
    def to_dict(self) -> Dict[str, Any]:
        return {
            "unit": self.unit,
            "prompt": self.prompt,
            "options": list(self.options),
            "answers": list(self.answers),
            "kind": self.kind,
            "source": self.source,
            "sig": self.sig,
        }

    @classmethod
    def from_dict(cls, row: Any) -> "Record":
        """严格读一条记录：类型不对就 raise ValueError，由调用方决定跳过还是中止。"""
        if isinstance(row, Record):
            return row
        if not isinstance(row, dict):
            raise ValueError("记录必须是对象")
        prompt = row.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt 缺失或不是字符串")
        answers = row.get("answers")
        if not isinstance(answers, list) or not answers:
            raise ValueError("answers 缺失或不是非空数组")
        for item in answers:
            if not isinstance(item, str):
                raise ValueError("answers 里混了非字符串")
        options = row.get("options")
        if options is None:
            options = []
        if not isinstance(options, list):
            raise ValueError("options 不是数组")
        for item in options:
            if not isinstance(item, str):
                raise ValueError("options 里混了非字符串")
        unit = row.get("unit", "")
        kind = row.get("kind", KIND_UNKNOWN)
        source = row.get("source", "")
        for value, name in ((unit, "unit"), (kind, "kind"), (source, "source")):
            if not isinstance(value, str):
                raise ValueError("%s 不是字符串" % name)
        return cls(
            unit=unit,
            prompt=prompt,
            options=options,
            answers=answers,
            kind=kind or KIND_UNKNOWN,
            source=source,
        )


@dataclass
class Hit:
    """一次命中的结果：哪条记录、多少分、靠什么命中。"""

    record: Record
    score: float
    why: str = ""


# ================================================================ 打分
def _question_fields(question: Any) -> Tuple[str, List[str], str]:
    """从 Question（或同形对象）里取题干、选项、题型；缺字段一律按"空"处理。"""
    if question is None:
        return "", [], KIND_UNKNOWN
    prompt = getattr(question, "prompt", "") or ""
    options = getattr(question, "options", None) or []
    kind = getattr(question, "kind", None) or KIND_UNKNOWN
    return str(prompt), [str(o) for o in options], str(kind)


def option_set_similarity(left: Sequence[str], right: Sequence[str]) -> Optional[float]:
    """选项集合相似度：双向最优匹配的平均值。

    为什么不按位置逐个比：选项顺序在页面与答案册之间经常不一致（尤其"选词填空"的词库），
    按位置比会把"同一组选项只是换了顺序"判成完全不同。做法是
      forward  = left 里每个选项对 right 的最佳匹配的平均
      backward = right 里每个选项对 left 的最佳匹配的平均
    取两者平均 —— 双向都算，才能既罚"少一个选项"也罚"多一个选项"。

    任何一侧没有可比内容（空表，或清洗后全是空串）时回 None：
    调用方据此把选项权重让给题干，而不是拿"缺失"当 0 分把整题判死。
    """
    left_clean = [clean_option_text(o) for o in (left or [])]
    right_clean = [clean_option_text(o) for o in (right or [])]
    left_clean = [o for o in left_clean if o]
    right_clean = [o for o in right_clean if o]
    if not left_clean or not right_clean:
        return None
    forward = sum(max(similarity(a, b) for b in right_clean) for a in left_clean) / len(left_clean)
    backward = sum(max(similarity(a, b) for a in left_clean) for b in right_clean) / len(right_clean)
    return 0.5 * (forward + backward)


def _kind_term(kind_a: str, kind_b: str) -> float:
    """题型一致加成：1 = 同一个题型，0.5 = 有一侧未知（不奖不罚），0 = 明确不同。"""
    if kind_a == kind_b and kind_a != KIND_UNKNOWN:
        return 1.0
    if kind_a == KIND_UNKNOWN or kind_b == KIND_UNKNOWN:
        return 0.5
    return 0.0


def _kind_conflict(kind_a: str, kind_b: str) -> bool:
    """是否算"题型冲突"（要乘 0.6）。

    判断题与单选在页面上常常同形（judge 也渲染成两个选项的单选），算兼容；
    有一侧未知不算冲突 —— 页面上没写题型不是这条题目的错。
    """
    if kind_a == kind_b:
        return False
    if kind_a == KIND_UNKNOWN or kind_b == KIND_UNKNOWN:
        return False
    if {kind_a, kind_b} == {KIND_SINGLE, KIND_TF}:
        return False
    return True


def _why(prompt_sim: float, options_sim: Optional[float]) -> str:
    """如实说命中的是哪一块：prompt / options / both / none。"""
    prompt_hit = prompt_sim >= COMPONENT_HIT
    options_hit = options_sim is not None and options_sim >= COMPONENT_HIT
    if prompt_hit and options_hit:
        return "both"
    if prompt_hit:
        return "prompt"
    if options_hit:
        return "options"
    return "none"


def score_record(
    question: Any,
    record: Record,
    *,
    allow_kind_mismatch: bool = False,
) -> Tuple[float, str]:
    """给"一道待答的题"和"题库里的一条记录"打分（0–1）并说明命中依据。

    总分 = 0.55 * 题干相似度 + 0.35 * 选项集合相似度 + 0.10 * 题型一致加成；
    题目或记录缺选项时，把 0.35 按比例并给题干（算 0.90 / 0.10），
    这样"只有题干可比的题型（简答、听写）"不会因为缺一项就永远过不了闸门。
    题型冲突（两边都已知且不同）时总分再乘 0.6 —— 保留题面信息，但把信任度压到闸下。
    """
    prompt, options, kind = _question_fields(question)
    prompt_sim = similarity(prompt, record.prompt)
    options_sim = option_set_similarity(options, record.options)
    if options_sim is None:
        w_prompt = W_PROMPT + W_OPTIONS
        w_options = 0.0
    else:
        w_prompt = W_PROMPT
        w_options = W_OPTIONS
    total = w_prompt * prompt_sim + w_options * (options_sim or 0.0) + W_KIND * _kind_term(
        kind, record.kind
    )
    if not allow_kind_mismatch and _kind_conflict(kind, record.kind):
        total *= KIND_MISMATCH_FACTOR
    total = max(0.0, min(1.0, total))
    return total, _why(prompt_sim, options_sim)


# ================================================================ OCR 清洗
def _is_noise_line(line: str) -> bool:
    """这一行是不是"对判断是不是同一题毫无信息"的噪声。

    只看整行形态，不做包含匹配：题干里出现页码也是题面的一部分（例如"参见第 12 页"），
    所以判据全部是"整行就是页码 / 整行就是题号加页码 / 整行以版权符号开头"。
    """
    if not line:
        return True
    if _RE_ONLY_NUMBER.match(line):
        return True
    if _RE_NUMBER_AND_PAGE.match(line):
        return True
    if _RE_PAGE_MARK.match(line):
        return True
    if _RE_COPYRIGHT.match(line):
        return True
    # 整行没有任何字母数字、也没有汉字 = 装饰行（分隔线、孤立符号）
    if not strip_all(line) and not _RE_HAN.search(line):
        return True
    return False


def clean_ocr_text(text: str) -> str:
    """把 OCR 文本里的噪声行剔掉、软换行合起来、全角归一、空格折叠。逐条判据与理由：

    1. 先 to_halfwidth：全角数字/标点会让后面所有判据失配（"１." 不等于 "1."）。
    2. 行末连字符 + 下一行小写字母/数字 = 断词，直接拼掉连字符与换行
       （inter- 换行 national -> international）；下一行是大写就不拼，保留连字符
       —— "well-" 换行 "Known" 是复合词边界，拼掉会造出词典里不存在的词。
    3. 噪声行三类，全部按"整行形态"判，不做包含匹配（理由见 _is_noise_line）：
       - 纯页码（1–4 位数字）、"题号 + 页码"（"1. 12"）、"Page 12"；
       - 版权行（© / (c) / Copyright 开头）；
       - 整行没有字母数字也没有汉字的装饰行。
    4. 不丢 "Unit 3" 这类单元标题：它可能是 unit 字段的来源，也可能本来就出现在题干里，
       这一层不猜；要归类请用 parse_reference_block(unit=...) 显式给。
    5. 行内连续空格折叠成一个、去行首行尾空白、丢空行；行结构保留
       （parse_reference_block 要靠"行"来分题干与选项）。
    """
    raw = to_halfwidth(text or "")
    if not raw.strip():
        return ""
    raw = _RE_SOFT_HYPHEN.sub("", raw)
    out: List[str] = []
    for line in raw.splitlines():
        line = line.replace("\u00ad", "")
        line = _RE_SPACE_RUN.sub(" ", line).strip()
        if not line:
            continue
        if _is_noise_line(line):
            continue
        out.append(line)
    return "\n".join(out)


# ================================================================ 答案解析
def _clean_answer_body(body: str) -> str:
    """一格答案的收尾：去首尾标点，单字母统一大写。

    词答案的大小写原样保留：答案可能就是这个大小写（专有名词、"T"/"F" 之外的词）。
    """
    text = (body or "").strip().strip(" \t;；,，。.")
    if not text:
        return ""
    letter = option_letter(text)
    if letter:
        return letter
    return text


def _answers_from_loose_text(raw: str) -> List[str]:
    """没有编号时的兜底：先看是不是"逐字符的字母串"，再看是不是"逐格的字母表"，最后当词。"""
    text = (raw or "").strip()
    if not text:
        return []
    cells = [
        part.strip(" \t.,;:、。()（）")
        for part in re.split(r"[\s,，、;；/|]+", text)
        if part.strip(" \t.,;:、。()（）")
    ]
    if len(cells) > 1 and all(_RE_LETTER_CELL.fullmatch(cell) for cell in cells):
        return cells
    body = re.sub(r"\s+", " ", text).strip().strip(" \t.,;:、。")
    if not body:
        return []
    if _RE_UPPER_ONLY.fullmatch(body):
        # "ABACD"：题数未知，按字符逐个取（上游 handleData() 也是这么做的）
        return list(body)
    if re.fullmatch(r"[A-Za-z]", body):
        return [body.upper()]
    # 剩下的当"词答案"整串收下。"apple" 不能按字符拆成 A/P/P/L/E，
    # 所以小写多字母串一律走这里（宁缺勿错：拆错的代价比"没拆"大）。
    return [body]


def parse_numbered_answers(text: str) -> List[str]:
    """把"答案区"文本拆成答案列表；返回长度 == 找到的答案个数。

    支持：1. A / 2)B / 3、C / (4) D / 1. apple pie；编号不连续（1、5、9）按出现顺序取，
    不补空、不按编号回填位置 —— 位置由调用方按"第几个出现"自己对应。
    也支持"只有字母串"（ABACD）与"空格/逗号分隔的字母表"（A B C）：前者按字符逐个取
    （题数未知，只能这样），后者每格一个字母。
    """
    raw = to_halfwidth(text or "").strip()
    if not raw:
        return []
    # "(4) D" -> "4) D"：split_numbered 只认"数字紧跟分隔符"，前面是左括号会漏
    prepared = re.sub(r"\(\s*(\d{1,2})\s*\)", r"\1)", raw)
    pairs = split_numbered(prepared)
    if pairs:
        out = [_clean_answer_body(body) for _, body in pairs]
        return [item for item in out if item]
    return _answers_from_loose_text(raw)


# ================================================================ 参考文本入库
def _strip_reference_prefix(text: str) -> str:
    """去掉 "Reference:" 这类段落头。

    只去 reference 头，不去 "答案："/"Answer:"：后者是块内的答案行标记，去了等于把答案删掉
    （"答案：apple pie" 会退化成一个没人认得的普通行）。整行只有头就整行丢掉。
    """
    out: List[str] = []
    for line in text.splitlines():
        match = _RE_REFERENCE_PREFIX.match(line)
        if match:
            rest = line[match.end():].strip()
            if rest:
                out.append(rest)
            continue
        out.append(line)
    return "\n".join(out)


def _block_head(line: str) -> Optional[str]:
    """这一行若是"编号 + 题干"，回题干（编号已剥掉）；否则回 None。

    "1.5 million" 这类小数不能当新题：真正的题号后面极少紧跟数字，所以题干以数字开头就放过。
    """
    match = _RE_BLOCK_START.match(line)
    if not match:
        return None
    body = match.group(2).strip()
    if body and body[0].isdigit():
        return None
    return body


def _split_blocks(lines: Sequence[str]) -> List[List[str]]:
    """按行首编号把一段文本切成若干块（一块 = 一道题的题干 + 选项）。"""
    blocks: List[List[str]] = []
    current: List[str] = []
    for line in lines:
        body = _block_head(line)
        if body is None:
            if current:
                current.append(line)
            else:
                current = [line]
            continue
        if current:
            blocks.append(current)
        current = [body] if body else []
    if current:
        blocks.append(current)
    return blocks


def _answer_line_body(line: str) -> Optional[str]:
    """这一行若是答案行，回答案正文；否则 None。

    三种形态：显式标记（Answer: / 答案：/ Key:）、箭头（>> / => / ->）、
    以及整行就是一个选项字母（"B"）。最后一种正是上游"只有选项字母时按字母取"的形态。
    """
    match = _RE_ANSWER_MARK.match(line)
    if match:
        return match.group(1).strip()
    match = _RE_ANSWER_ARROW.match(line)
    if match:
        return match.group(1).strip()
    letter = option_letter(line)
    if letter:
        return letter
    return None


def _split_answer_text(body: str, kind: str = KIND_UNKNOWN) -> List[str]:
    """一块答案文本 -> 答案列表。多选的一格答案（"AB"）原样保留，由上层按字母拆。"""
    return parse_numbered_answers(body)


def _record_from_block(
    lines: Sequence[str],
    *,
    kind: str,
    unit: str,
    options: Optional[Sequence[str]],
) -> Optional[Record]:
    """一块文本 -> 一条 Record；解析不出答案就回 None（宁缺勿错）。"""
    if not lines:
        return None
    answers: List[str] = []
    answer_index = -1
    for idx in range(len(lines) - 1, 0, -1):
        body = _answer_line_body(lines[idx])
        if body is None:
            continue
        answers = _split_answer_text(body, kind)
        if answers:
            answer_index = idx
        break
    if not answers:
        return None
    head = list(lines[:answer_index]) if answer_index > 0 else list(lines)
    if not head:
        return None
    prompt = head[0].strip()
    if not prompt:
        return None
    if options is not None:
        use_options = [str(o).strip() for o in options]
    else:
        use_options = [line.strip() for line in head[1:]]
    return Record(
        unit=unit,
        prompt=prompt,
        options=use_options,
        answers=answers,
        kind=kind,
        source=SOURCE_REFERENCE,
    )


def parse_reference_block(
    text: str,
    *,
    kind: str = KIND_UNKNOWN,
    unit: str = "",
    options: Optional[Sequence[str]] = None,
) -> List[Record]:
    """把一段参考文本（"Reference:" 段落或答案册 OCR 文本）解析成若干条 Record。

    步骤：清噪声 -> 去 Reference 头 -> 按行首编号切块 -> 每块里从下往上找答案行 ->
    第一行当题干、其余行当选项 -> 没答案的块直接丢弃。
    options 显式给了就以它为准（按顺序对齐），因为 OCR 常常把选项整段认错，
    而题目页面上能拿到准确的选项原文。
    """
    cleaned = clean_ocr_text(text or "")
    if not cleaned:
        return []
    cleaned = _strip_reference_prefix(cleaned)
    lines = [line for line in cleaned.splitlines() if line.strip()]
    if not lines:
        return []
    out: List[Record] = []
    for block in _split_blocks(lines):
        record = _record_from_block(block, kind=kind, unit=unit, options=options)
        if record is not None:
            out.append(record)
    return out


def _record_from_row(row: Any) -> Optional[Record]:
    """build_records 的一行 -> Record：dict / Record / 位置参数元组三种都收。"""
    try:
        if isinstance(row, Record):
            return row
        if isinstance(row, dict):
            return Record.from_dict(row)
        if isinstance(row, (tuple, list)):
            if len(row) < 2:
                return None
            prompt = row[0]
            answers = row[1]
            options = row[2] if len(row) > 2 else []
            kind = row[3] if len(row) > 3 else KIND_UNKNOWN
            unit = row[4] if len(row) > 4 else ""
            return Record(
                unit=unit or "",
                prompt=prompt or "",
                options=options or [],
                answers=answers or [],
                kind=kind or KIND_UNKNOWN,
                source=SOURCE_REFERENCE,
            )
    except (TypeError, ValueError):
        return None
    return None


def build_records(rows: Iterable[Any]) -> List[Record]:
    """批量入库并去重：rows 每行是 (prompt, answers[, options[, kind[, unit]]])、dict 或 Record。

    按签名去重，保留"先入库的那条"：同一题的重复多半来自第二次 OCR 或另一个单元的复现，
    后者往往更脏。题干为空、答案为空的行直接丢（宁缺勿错）。
    """
    out: List[Record] = []
    seen = set()
    for row in rows or []:
        record = _record_from_row(row)
        if record is None:
            continue
        if not record.prompt or not record.answers:
            continue
        if record.sig in seen:
            continue
        seen.add(record.sig)
        out.append(record)
    return out


# ================================================================ 索引键
def _index_keys(text: str) -> List[str]:
    """倒排索引用的键：英文词（text.keyword_set）+ 中文二元组。

    中文为什么不走 keyword_set：text.tokens() 把中文按字切，再按"长度 > 1"过滤，
    单字全被丢掉，中问题干会一个键都没有（等于关掉索引）。所以中文另用 bigrams，
    与 text.dice 用的是同一套二元组，召回一致。
    """
    keys = set(keyword_set(text or ""))
    for gram in bigrams(text or ""):
        if len(gram) == 2 and _RE_HAN.search(gram):
            keys.add(gram)
    return sorted(keys)


# ================================================================ 题库
class AnswerBank:
    """题库容器 + 检索。

    索引策略（为什么不全表扫）：
    1. 签名桶 _by_sig：题干+选项的 12 位 sha1 完全相同 -> O(1) 直命中，score 1.0；
    2. 题型桶 _by_kind：候选池里同 kind 的排在前面（只作排序次序与并列时的次序，不改分数）；
    3. 关键词倒排 _post：题干键（英文词 + 中文二元组）-> 记录下标，查询时只给
       "至少共享一个键"的记录打分，候选按共享键个数排序后截断。

    最坏复杂度仍是 O(n * m)：一个键都不共享时会退回全表（靠 POOL_MIN 召回兜底），
    选项匹配本身是 n_选项 * n_选项 的相似度矩阵。但实测几千条题库时候选只有几十条，
    因为题库里"同单元、同话题"的题天然共享大量键。真要更快，就把 pairs/排序这类
    选项特别多的题型单独开桶，别让它们进主池。
    """

    def __init__(
        self,
        records: Optional[Iterable[Any]] = None,
        *,
        threshold: float = DEFAULT_THRESHOLD,
        allow_kind_mismatch: bool = False,
    ) -> None:
        self.threshold = float(threshold)
        self.allow_kind_mismatch = bool(allow_kind_mismatch)
        self.records: List[Record] = []
        self.errors: List[str] = []
        self.skipped = 0
        self._by_sig: Dict[str, Record] = {}
        self._by_kind: Dict[str, List[int]] = {}
        self._post: Dict[str, List[int]] = {}
        if records:
            self.extend(records)

    # ------------------------------------------------------------ 入库
    def add(self, record: Any) -> bool:
        """入库一条；签名重复（同一题第二次进来）回 False。"""
        try:
            rec = record if isinstance(record, Record) else Record.from_dict(record)
        except (TypeError, ValueError) as exc:
            self.errors.append("add: %s" % exc)
            return False
        if not rec.prompt:
            self.errors.append("add: 题干为空，跳过")
            return False
        if not rec.answers:
            self.errors.append("add: 答案为空，跳过")
            return False
        if rec.sig in self._by_sig:
            return False
        index = len(self.records)
        self.records.append(rec)
        self._by_sig[rec.sig] = rec
        self._by_kind.setdefault(rec.kind, []).append(index)
        for key in _index_keys(rec.prompt):
            self._post.setdefault(key, []).append(index)
        return True

    def extend(self, records: Iterable[Any]) -> int:
        """批量入库，回真正新增的条数（重复与坏记录都不算）。"""
        added = 0
        for record in records or []:
            if self.add(record):
                added += 1
        return added

    # ------------------------------------------------------------ 检索
    def _candidate_indexes(self, prompt: str, kind: str) -> List[int]:
        """候选池：共享关键词的记录 -> 同 kind 桶 -> 兜底全表，按 POOL_MAX 截断。"""
        counts: Dict[int, int] = {}
        for key in _index_keys(prompt):
            for index in self._post.get(key, ()):
                counts[index] = counts.get(index, 0) + 1
        ranked = sorted(counts, key=lambda i: (-counts[i], i))
        pool: List[int] = []
        seen = set()
        for index in ranked:
            if len(pool) >= POOL_MAX:
                break
            pool.append(index)
            seen.add(index)
        if kind != KIND_UNKNOWN:
            for index in self._by_kind.get(kind, ()):
                if len(pool) >= POOL_MAX:
                    break
                if index in seen:
                    continue
                pool.append(index)
                seen.add(index)
        if len(pool) < POOL_MIN:
            for index in range(len(self.records)):
                if len(pool) >= POOL_MAX:
                    break
                if index in seen:
                    continue
                pool.append(index)
                seen.add(index)
        return pool

    def search(self, question: Any, top_k: int = 3) -> List[Hit]:
        """给一道题找候选答案，按分数降序回前 top_k 条（不过闸门也回，闸门看 best）。

        空题库、空题干、top_k <= 0 一律回空列表，不抛。
        """
        if top_k <= 0 or not self.records:
            return []
        prompt, options, kind = _question_fields(question)
        if not prompt.strip():
            return []
        exact = self._by_sig.get(signature(prompt, options))
        if exact is not None:
            why = "both" if (options and exact.options) else "prompt"
            return [Hit(exact, 1.0, why)]
        hits: List[Hit] = []
        for index in self._candidate_indexes(prompt, kind):
            record = self.records[index]
            score, why = score_record(
                question, record, allow_kind_mismatch=self.allow_kind_mismatch
            )
            if score <= 0.0:
                continue
            hits.append(Hit(record, score, why))
        hits.sort(key=lambda hit: (-hit.score, 0 if hit.record.kind == kind else 1, hit.record.sig))
        return hits[:top_k]

    def best(self, question: Any) -> Optional[Hit]:
        """最高分的那条，且必须过 threshold；否则 None（闸门就是这里）。"""
        hits = self.search(question, top_k=1)
        if not hits:
            return None
        top = hits[0]
        return top if top.score >= self.threshold else None

    # ------------------------------------------------------------ 统计与持久化
    def stats(self) -> Dict[str, Any]:
        kinds: Dict[str, int] = {}
        for record in self.records:
            kinds[record.kind] = kinds.get(record.kind, 0) + 1
        units = {record.unit for record in self.records if record.unit}
        return {"records": len(self.records), "kinds": kinds, "units": len(units)}

    def save_json(self, path: str) -> int:
        """写题库，回写入的条数。ensure_ascii=False：中文题干要能直接读、直接 diff。"""
        payload = {
            "format": FORMAT_TAG,
            "version": FORMAT_VERSION,
            "threshold": self.threshold,
            "records": [record.to_dict() for record in self.records],
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text + "\n")
        return len(self.records)

    @classmethod
    def load_json(
        cls,
        path: str,
        *,
        threshold: Optional[float] = None,
        allow_kind_mismatch: bool = False,
    ) -> "AnswerBank":
        """读题库：坏数据跳过不抛。

        三种坏法都只记进 .errors / .skipped、回一个能用的空/部分题库：
        - 文件读不到（OSError）；
        - 整份 JSON 语法坏（ValueError）；
        - 单条记录类型不对（ValueError），只丢那一条。
        坏一条就抛会让 3000 条题库因为一行 OCR 脏文本整份不可用，代价不对称。
        """
        bank = cls(
            threshold=DEFAULT_THRESHOLD if threshold is None else threshold,
            allow_kind_mismatch=allow_kind_mismatch,
        )
        try:
            with open(path, "r", encoding="utf-8") as handle:
                raw = handle.read()
        except OSError as exc:
            bank.errors.append("read: %s" % exc)
            return bank
        try:
            data = json.loads(raw)
        except (ValueError, TypeError) as exc:
            bank.errors.append("json: %s" % exc)
            return bank
        if isinstance(data, dict):
            stored = data.get("threshold")
            if threshold is None and isinstance(stored, (int, float)):
                bank.threshold = float(stored)
            rows = data.get("records")
        else:
            rows = data
        if not isinstance(rows, list):
            bank.errors.append("records: 不是数组")
            return bank
        for position, row in enumerate(rows):
            try:
                record = Record.from_dict(row)
            except (TypeError, ValueError) as exc:
                bank.skipped += 1
                bank.errors.append("records[%d]: %s" % (position, exc))
                continue
            if not record.prompt or not record.answers:
                bank.skipped += 1
                bank.errors.append("records[%d]: 缺题干或答案" % position)
                continue
            if not bank.add(record):
                bank.skipped += 1
                bank.errors.append("records[%d]: 签名重复 %s" % (position, record.sig))
        return bank
