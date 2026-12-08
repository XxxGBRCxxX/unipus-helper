"""听力题：以"音频转写"为唯一证据的锚定、排序与词形对齐。

为什么单独一层
--------------
主程序里 `_reorder_sorting_by_transcript` / `_keyword_positions` /
`_listening_left_expects_ing` / `_to_present_participle_phrase` /
`_normalize_listening_blank_answer` 散落在 1.8 万行里，没有单测、阈值靠猜，
同一段转写在"排序 / 填空 / 选项可信度"三处各算一遍，结论还互相矛盾。
这里把它们收敛成一套纯函数：归一化转写 -> 倒排索引 -> 锚定证据 -> 排序 / 词形。

三条铁律（改之前先读）
----------------------
1. 证据只能由文本给：转写里没出现的选项，`hit` 必须是 False，
   绝不能被"看起来像"顶到前面 —— 排序题排错比不排更伤正确率。
2. "在转写里精确出现过"是硬证据（排序可用、填空改词形可用）；
   模糊命中只是软证据（排序可用，改词形要谨慎，置信度必须降一档）。
3. 纯函数：不联网、不读写文件、不修改调用方传进来的 list / str。

复杂度（超长转写怎么剪枝）
--------------------------
设 n = 归一化后转写字符数，m = 选项数，L = 选项的 unit 数（上限 MAX_WINDOW）。
- `normalize_transcript`：O(n)，全部正则在 C 层跑。
- `_TranscriptIndex` 构造：一次 O(n)，同时建两张倒排表
  （精确 unit -> unit 位置表、unit 前 3 字符 -> unit 位置表），
  每个 key 最多留 MAX_OCCURRENCES 处（n > LONG_TRANSCRIPT 时降到 LONG_OCCURRENCES）。
- 锚定一个选项：只在"锚 unit 真正出现过的位置"上开窗，
  候选数 <= MAX_STARTS x 3(向前回退) x 2(两种窗长)，
  每次开窗的相似度是 O(L^2)（内部有编辑距离），故单个选项 O(MAX_STARTS * L^2)。
- 整题：O(n + m * MAX_STARTS * L^2)。与 n 无关的项被剪掉了，
  绝不做 O(n * m) 的全量滑窗扫描；`order_by_transcript` / `check_option_presence` /
  `align_score` 都只归一化一次，然后把同一个索引传给每个选项。

关于 text.py 里两个不能直接用的函数（踩过的坑）
---------------------------------------------
- `clean_option_text` 的 `_OPTION_PREFIX` 会把"以单个字母开头的普通单词"的首字母当选项前缀吃掉：
  `clean_option_text("apple pie")` 得到 "pple pie"（"a" 后面不是分隔符，照样被 sub 删掉）。
  本模块因此自带 `_option_query`，只在"字母/数字后面真的跟着分隔符"时才去前缀。
- `tokens` 会按 STOPWORDS 丢停用词，而 `is/are/was/were/be/have/has/had/to`
  恰好都是停用词 —— 它们正是判断词形的线索词，所以上下文分析用 `_words`（保停用词）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from .text import (
    STOPWORDS,
    bigrams,
    coverage,
    keyword_set,
    normalize_text,
    similarity,
    strip_html,
)

# ---------------------------------------------------------------- 阈值与权重
# 模糊锚定阈值。text.similarity 是 0.6*Dice + 0.4*编辑比；上游多处用 0.72 判"同一句"，
# 但听力转写的错词往往整词坏掉，0.72 会把 "environment"/"enviroment" 这类判成不同，
# 所以抬到 0.82：只认"整句看着就是那一句、错了一个词"的情况，宁可少认不可错认。
ANCHOR_FUZZY = 0.82
# 对齐闸门：题干与选项都几乎对不上时，判定"这段转写不是这道题的音频"。
ALIGN_MIN = 0.35
# 题干 0.4 / 选项 0.6 的理由：选项是判分的直接对象（命中率与答案强相关），
# 题干常被 ASR 读坏（疑问词、连读），可信度天然低一些。
PROMPT_WEIGHT = 0.4
OPTION_WEIGHT = 0.6

# 关键词级锚定（第二档证据）
# 为什么需要第二档：听力排序题的选项几乎都是转写的"改写"——
# "We visited the science museum." 在转写里是 "Our first stop is the science museum."，
# 整句相似度只有 0.4 上下，过不了 0.82，于是三个选项全都 hit=False，
# 排序直接退回原顺序（等于没做）。而"内容词覆盖"能在改写下活下来：
# science、museum 都在，visited 不在 —— 2/3 覆盖，够排顺序，不够判对错。
KEYWORD_COVERAGE = 0.5        # 内容词覆盖率闸门：低于一半不算"讲的是同一件事"
KEYWORD_MIN_HITS = 2          # 至少两个内容词（单词选项除外）：一个词太容易撞
KEYWORD_SCORE_BASE = 0.55     # 覆盖率刚好过闸时的分数
KEYWORD_SCORE_SPAN = 0.30     # 覆盖率拉满 -> 0.85，恒低于精确命中 1.0

# pick_form 的置信度台阶（差距要足够大，调用方才能据此决定"要不要动 AI 的答案"）
ORIGINAL_CONFIDENCE = 0.95   # 原形就在转写里出现：几乎不用改
EVIDENCE_CONFIDENCE = 0.9    # 换形后在转写里精确出现：硬证据，可以改
GUESS_CONFIDENCE = 0.5       # 没有任何证据，只是按上下文猜：只作提示
NO_EVIDENCE_CONFIDENCE = 0.0  # 没有转写：一个字都别改

# 超长转写的分界线（字符数）。再长就少留候选位置，避免开窗数随重复词膨胀。
LONG_TRANSCRIPT = 200_000
MAX_OCCURRENCES = 8          # 每个 unit 最多留几处出现位置
LONG_OCCURRENCES = 3         # 超长转写时的上限
MAX_STARTS = 120             # 一次锚定最多考察多少个候选窗口起点
MAX_WINDOW = 64              # 窗口最长多少个 unit（超过就是"整段材料"了，不算选项）
BACK_OFF = 2                 # 从锚点向前回退多少个 unit 开窗（选项开头的停用词被过滤掉了）
PREFIX_LEN = 3               # 前缀倒排取几个字符
PREFIX_MIN_WORD = 4          # 太短的词不建前缀（"the" 这种前缀桶会爆）


# ---------------------------------------------------------------- 返回值结构
@dataclass
class Anchored:
    """一条"选项/题干在转写里的落点"。

    index    调用方给的序号（单选 anchor 时为 -1，order_by_transcript 会填真下标）
    text     归一化后的查询文本（便于排障，不是原始入参）
    position 首次出现的字符位置（归一化后的转写下标）；-1 = 没出现
    score    该匹配的相似度（精确命中恒为 1.0；未命中时留最佳候选的分数，供排障）
    hit      是否达到阈值 —— 只有它为 True 才算"转写里出现过"
    """

    index: int = -1
    text: str = ""
    position: int = -1
    score: float = 0.0
    hit: bool = False


# ---------------------------------------------------------------- 转写归一化
# 连字符软换行："envi-\nronment" -> "environment"。
# 只认 ASCII 连字符与两种 unicode 连字符；破折号("—")是真实停顿，不合并。
_SOFT_HYPHEN = re.compile(r"(\w)[-\u2010\u2011]\s*\n\s*(\w)")
# SRT/字幕时间轴整行："00:00:15,000 --> 00:00:18,000 或 [xx]"
_TIMING_LINE = re.compile(
    r"(?m)^[ \t]*\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?[ \t]*-->[ \t]*"
    r"\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?[^\n]*$"
)
# 方括号/圆括号里的时间戳："[00:12]" "(00:12:03)" "【01:02】"
_BRACKET_TIME = re.compile(
    r"[\[(【][ \t]*\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?[ \t]*[\])】]"
)
# 行首裸时间戳："00:12:34 他说..."
_LINE_TIME = re.compile(r"(?m)^[ \t]*\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?[ \t]+")
# 行首说话人标记："Speaker 1:" / "Woman:" / "Student A:" / "M:"。
# 只吃"行首 + 名字 + 冒号"，不动句中出现的同形词。
_SPEAKER = re.compile(
    r"(?im)^[ \t]*(?:speaker|spk|narrator|host|interviewer|anchor|announcer|"
    r"man|woman|male|female|voice|person|teacher|student|waiter|m|f|w|s)"
    r"[ \t]*[A-Za-z]?\d{0,2}[ \t]*[:：][ \t]*"
)
# 行内说话人标记："... Speaker 2: ..."
_SPEAKER_INLINE = re.compile(r"(?i)\b(?:speaker|spk)[ \t]*\d{1,2}[ \t]*[:：][ \t]*")


def normalize_transcript(text: Optional[str]) -> str:
    """归一化听力转写：连字符软换行合并、去时间戳、去说话人标记、折叠空白、小写。

    顺序有讲究：
    1. 先 `strip_html`（字幕导出常带 <i>/<br>），再合并软换行 —— 若先折叠空白，
       换行已经变成空格，"envi- ronment" 就再也没法判断是不是断词。
    2. 时间轴整行必须在"行首裸时间戳"之前删，否则 "00:00:15,000 --> ..." 会被
       拆成两段残留。
    3. 最后才交给 `normalize_text`（NFKC + 全角转半角 + 折叠空白 + 小写），
       保证与 text.py 的其余比较口径完全一致。
    """
    raw = strip_html(str(text or ""))
    if not raw.strip():
        return ""
    out = _SOFT_HYPHEN.sub(lambda m: m.group(1) + m.group(2), raw)
    out = _TIMING_LINE.sub(" ", out)
    out = _LINE_TIME.sub(" ", out)
    out = _BRACKET_TIME.sub(" ", out)
    out = _SPEAKER.sub(" ", out)
    out = _SPEAKER_INLINE.sub(" ", out)
    return normalize_text(out)


# ---------------------------------------------------------------- 基础工具
_UNIT = re.compile(r"[0-9a-z]+|[\u4e00-\u9fff]")
_GAP = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")
_OPTION_PREFIX = re.compile(
    r"^\s*(?:\([A-Za-z]\)|\[[A-Za-z]\]|[A-Za-z][.)):：,，、]|\(\d{1,2}\)|\d{1,2}[.)、:：])\s*"
)
_VOWELS = "aeiou"


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _is_unit_char(ch: str) -> bool:
    return ("0" <= ch <= "9") or ("a" <= ch <= "z") or ("\u4e00" <= ch <= "\u9fff")


def _words(text: str) -> List[str]:
    """小写词表，**保留停用词** —— 词形线索词（is/are/was/have/to）全在停用词表里。"""
    return normalize_text(str(text or ""), keep_punct=False).split()


def _unit_list(text: str) -> List[Tuple[str, int, int]]:
    """切成 (unit, 起, 止)。英文按连续字母数字、中文按单字 —— 与 text.tokens 同一口径。"""
    return [(m.group(), m.start(), m.end()) for m in _UNIT.finditer(text)]


def _option_query(text: Optional[str]) -> str:
    """把选项原文变成"可以拿去转写里找的串"：归一化 + 只去真正的字母/数字前缀。

    刻意不用 text.clean_option_text：它会把 "apple" 的首字母当选项前缀删掉
    （"apple pie" -> "pple pie"），这样精确锚定永远打不中。
    """
    raw = normalize_text(str(text or ""))
    if not raw:
        return ""
    stripped = _OPTION_PREFIX.sub("", raw, count=1).strip()
    return stripped or raw


def _flatten(text: str) -> Tuple[str, List[int]]:
    """去标点版本（与 normalize_text(keep_punct=False) 同形）+ 到原文下标的映射。

    映射的存在意义：去标点串里的命中要换算回"归一化转写的字符位置"，
    否则同一题里"精确命中"和"模糊命中"的位置不在同一个坐标系，排序会乱。
    """
    if not text:
        return "", []
    parts: List[str] = []
    index_map: List[int] = []
    last = 0
    for match in _GAP.finditer(text):
        for i in range(last, match.start()):
            parts.append(text[i])
            index_map.append(i)
        parts.append(" ")
        index_map.append(match.start())
        last = match.end()
    for i in range(last, len(text)):
        parts.append(text[i])
        index_map.append(i)
    body = "".join(parts)
    lead = len(body) - len(body.lstrip())
    flat = body.strip()
    return flat, index_map[lead:lead + len(flat)]


class _TranscriptIndex:
    """一段转写的只读索引：归一化文本、去标点文本、unit 表、两张倒排表。

    一次构造 O(n)，之后每个选项的锚定只查表，不再扫全文。
    """

    __slots__ = ("norm", "flat", "flat_map", "units", "positions", "prefixes")

    def __init__(self, norm: str) -> None:
        self.norm = norm
        self.flat, self.flat_map = _flatten(norm)
        self.units = _unit_list(norm)
        cap = LONG_OCCURRENCES if len(norm) > LONG_TRANSCRIPT else MAX_OCCURRENCES
        positions: Dict[str, List[int]] = {}
        prefixes: Dict[str, List[int]] = {}
        for i, (unit, _start, _end) in enumerate(self.units):
            bucket = positions.get(unit)
            if bucket is None:
                positions[unit] = [i]
            elif len(bucket) < cap:
                bucket.append(i)
            if len(unit) >= PREFIX_MIN_WORD:
                head = unit[:PREFIX_LEN]
                p_bucket = prefixes.get(head)
                if p_bucket is None:
                    prefixes[head] = [i]
                elif len(p_bucket) < cap:
                    p_bucket.append(i)
        self.positions = positions
        self.prefixes = prefixes


def _index_of(transcript: Optional[str]) -> _TranscriptIndex:
    return _TranscriptIndex(normalize_transcript(transcript))


def _query_units(query: str) -> List[str]:
    """查询的 unit 表；中文/极短串走字级（与转写侧 unit 口径一致）。"""
    units = [unit for unit, _s, _e in _unit_list(query)]
    if units:
        return units
    return [ch for ch in normalize_text(query, keep_punct=False).replace(" ", "")]


def _anchors_of(units: Sequence[str]) -> List[str]:
    """锚点 = 去掉停用词与单字符的 unit（tokens 的过滤口径）；全被过滤就退回全部。

    中文全是单字，过滤后会空，所以必须有退路，否则中文选项永远锚不上。
    """
    picked = [u for u in units if u not in STOPWORDS and (len(u) > 1 or u.isdigit())]
    return picked or list(units)


def _is_boundary(text: str, start: int, end: int) -> bool:
    before = text[start - 1] if start > 0 else " "
    after = text[end] if end < len(text) else " "
    return not (_is_unit_char(before) or _is_unit_char(after))


def _exact_in_norm(query: str, norm: str) -> int:
    """精确子串的首现位置，优先"词边界对齐"的那次。

    为什么要挑边界：选项 "art" 会在 "start" 里命中，位置一错，排序全错。
    中文没有词边界可言（每个汉字都是 unit 边界），所以中文走纯子串。
    """
    if not query or not norm:
        return -1
    strict = not _has_cjk(query)
    start = 0
    while True:
        pos = norm.find(query, start)
        if pos < 0:
            return -1
        if not strict or _is_boundary(norm, pos, pos + len(query)):
            return pos
        start = pos + 1


def _fuzzy_window(query: str, index: _TranscriptIndex, fuzzy: float) -> Tuple[float, float, int]:
    """滑窗模糊匹配，返回 (覆盖率, 相似度, 命中位置或 -1)。

    窗口起点不直接用锚点，而是"锚点及其向前 BACK_OFF 个 unit"：
    选项开头的 the/we/must 会被停用词过滤掉，若只从锚点开窗，
    窗口会从句子中间开始，整句相似度永远到不了阈值。

    精确 unit 查不到时再查 3 字符前缀表：ASR 错词常常前半截是对的
    （"enviroment" / "environment" 共享 "env"），这是唯一不靠全量扫描的兜底。
    """
    units = index.units
    if not units:
        return 0.0, 0.0, -1
    q_units = _query_units(query)
    if not q_units:
        return 0.0, 0.0, -1
    q_set = set(q_units)
    anchors = _anchors_of(q_units)
    length = min(len(q_units), MAX_WINDOW)
    lengths = [length]
    if length + 2 <= MAX_WINDOW:
        lengths.append(length + 2)

    starts: set = set()
    for unit in anchors:
        for pos in index.positions.get(unit, ()):
            starts.add(pos)
        if len(unit) >= PREFIX_MIN_WORD:
            for pos in index.prefixes.get(unit[:PREFIX_LEN], ()):
                starts.add(pos)
    if not starts:
        return 0.0, 0.0, -1

    candidates: List[Tuple[float, float, int]] = []
    seen: set = set()
    for pos in sorted(starts)[:MAX_STARTS]:
        for back in range(BACK_OFF + 1):
            start = pos - back
            if start < 0 or start >= len(units):
                continue
            for win_len in lengths:
                key = (start, win_len)
                if key in seen:
                    continue
                seen.add(key)
                window = units[start:start + win_len]
                if not window:
                    continue
                w_set = {unit for unit, _s, _e in window}
                ratio = len(q_set & w_set) / len(q_set)
                if ratio <= 0.0:
                    continue
                text = index.norm[window[0][1]:window[-1][2]]
                candidates.append((ratio, similarity(text, query), window[0][1]))
    if not candidates:
        return 0.0, 0.0, -1

    passing = [c for c in candidates if c[1] >= fuzzy]
    if passing:
        # 达标者里取"覆盖最高、其次相似度最高、再次位置最靠前"（=首现）
        best = max(passing, key=lambda c: (c[0], c[1], -c[2]))
        return best[0], best[1], best[2]
    best = max(candidates, key=lambda c: (c[0], c[1], -c[2]))
    return best[0], best[1], -1


def _content_units(text: str) -> List[str]:
    """内容词（去停用词、保序去重、丢弃 3 字符以下的碎片）。"""
    units: List[str] = []
    for word in _words(text):
        if len(word) < 3 or word in STOPWORDS:
            continue
        if word not in units:
            units.append(word)
    return units


def _keyword_anchor(query: str, index: _TranscriptIndex) -> Tuple[int, float, bool]:
    """第二档证据：选项的内容词在转写里出现了几个（改写也能活下来）。

    返回 (首个内容词的位置, 分数, 是否命中)。位置是**近似值**：改写后的选项
    词序可能与转写不同，所以这里只保证"这些词大约出现在这一带"，不保证逐词对齐。
    命中要求同时满足"覆盖率达到 KEYWORD_COVERAGE"与"至少两个内容词"
    （单词选项允许 1 个，但要求长度 >= 5，避免 Tuesday/on 这种误撞）。
    """
    if not query or not index.norm:
        return -1, 0.0, False
    units = _content_units(query)
    if not units:
        return -1, 0.0, False
    found: List[Tuple[int, str]] = []
    for word in units:
        match = re.search(r"(?<![a-z])" + re.escape(word) + r"(?![a-z])", index.norm)
        if match:
            found.append((match.start(), word))
    ratio = len(found) / len(units)
    weak_score = round(KEYWORD_SCORE_BASE * ratio, 4)
    if len(units) == 1:
        required = 1 if len(units[0]) >= 5 else 2
    else:
        required = KEYWORD_MIN_HITS
    if len(found) < required or ratio < KEYWORD_COVERAGE:
        return -1, weak_score, False
    found.sort()
    return found[0][0], round(KEYWORD_SCORE_BASE + KEYWORD_SCORE_SPAN * ratio, 4), True


def _anchor_indexed(query: str, index: _TranscriptIndex, fuzzy: float,
                    keyword: bool = False) -> Tuple[int, float, bool]:
    """在已建好的索引上锚定，返回 (位置, 相似度, 是否命中)。

    keyword=True 时，精确与模糊都没命中会再试一次"内容词覆盖"这一档。
    """
    if not query or not index.norm:
        return -1, 0.0, False
    pos = _exact_in_norm(query, index.norm)
    if pos < 0:
        q_flat = normalize_text(query, keep_punct=False)
        if q_flat:
            flat_pos = index.flat.find(q_flat)
            if flat_pos >= 0:
                pos = index.flat_map[flat_pos]
    if pos >= 0:
        return pos, 1.0, True
    ratio, score, hit_pos = _fuzzy_window(query, index, fuzzy)
    if hit_pos >= 0 and score >= fuzzy:
        return hit_pos, score, True
    if keyword:
        kw_pos, kw_score, kw_hit = _keyword_anchor(query, index)
        if kw_hit:
            return kw_pos, max(kw_score, score), True
        score = max(score, kw_score)
    return -1, score, False


def _anchored(idx: int, text: str, index: _TranscriptIndex) -> Anchored:
    query = _option_query(text)
    pos, score, hit = _anchor_indexed(query, index, ANCHOR_FUZZY, keyword=True)
    return Anchored(index=idx, text=query, position=pos, score=score, hit=hit)


# ---------------------------------------------------------------- 公共 API
def anchor(text: str, transcript: Optional[str], *, fuzzy: float = ANCHOR_FUZZY,
           keyword: bool = False) -> Anchored:
    """把一个选项/题干锚到转写上：先精确子串，再滑窗模糊。

    参数
        text       选项或题干原文（可以带 "A." / "(B)" 前缀）
        transcript 音频转写（未归一化也可以，这里会归一化）
        fuzzy      模糊闸门，默认 0.82；调用方想更保守就抬到 0.9

    返回
        Anchored；没出现时 position=-1、hit=False、score 留最佳候选的相似度（排障用）。

    复杂度：精确匹配 O(n)；模糊匹配 O(MAX_STARTS * L^2)，索引构造 O(n) 只做一次
    （超长转写的剪枝见模块 docstring）。

    铁律：hit 只由证据给。模糊匹配也要求"整句拼回来足够像"，
    绝不因为"某个词出现过"就把整条选项判成命中。
    keyword=True 才打开第二档"内容词覆盖"（排序题用；判对错仍应用 False）。
    """
    query = _option_query(text)
    index = _index_of(transcript)
    pos, score, hit = _anchor_indexed(query, index, fuzzy, keyword=keyword)
    return Anchored(text=query, position=pos, score=score, hit=hit)


def order_by_transcript(options: Sequence[str], transcript: Optional[str]) -> List[int]:
    """按"应该在音频里出现的顺序"排序，返回选项下标的排列。

    规则
        1. 命中项按 position 升序在前（position 取首现，重复出现不改变顺序）；
        2. 未命中项保持原相对顺序附在最后；
        3. 命中项 < 2 时直接返回原顺序 —— 只有一条证据时没有任何"顺序"可言，
           硬排只会把页面顺序搞乱。调用方若想判断"要不要采用"，看
           `check_option_presence` 的 True 计数是否 >= 2。

    纯函数：不修改 options。
    """
    opts = [str(item or "") for item in (options or [])]
    if len(opts) < 2:
        return list(range(len(opts)))
    index = _index_of(transcript)
    anchors = [_anchored(i, opts[i], index) for i in range(len(opts))]
    hits = sorted((a.position, a.index) for a in anchors if a.hit)
    if len(hits) < 2:
        return list(range(len(opts)))
    head = [idx for _pos, idx in hits]
    hit_set = set(head)
    tail = [idx for idx in range(len(opts)) if idx not in hit_set]
    return head + tail


def reorder(options: Sequence[str], transcript: Optional[str]) -> List[str]:
    """同 `order_by_transcript`，但返回重排后的文本（原始字符串，不做归一化）。"""
    opts = list(options or [])
    return [opts[idx] for idx in order_by_transcript(opts, transcript)]


def check_option_presence(options: Sequence[str], transcript: Optional[str]) -> List[bool]:
    """每个选项"是否在转写里出现过"。调用方据此决定要不要信排序结果。

    与 `order_by_transcript` 同一口径（含关键词级软证据），否则"排序用了 N 条证据、
    门禁只认 1 条"就会自相矛盾。
    """
    opts = [str(item or "") for item in (options or [])]
    if not opts:
        return []
    index = _index_of(transcript)
    return [_anchored(i, opts[i], index).hit for i in range(len(opts))]


def _is_cvc(word: str) -> bool:
    """词尾是否"辅-元-辅"（stop / hop）。末字母为 w/x/y 的不算（play/grow/fix 不双写）。"""
    if len(word) < 3:
        return False
    last, mid, first = word[-1], word[-2], word[-3]
    return last not in _VOWELS + "wxy" and mid in _VOWELS and first not in _VOWELS


def _past_forms(word: str) -> List[str]:
    """过去式候选：+ed / +d / 去 y+ied / 双写辅音+ed。正确拼法排第一。"""
    out: List[str] = []
    if word.endswith("e"):
        out.append(word + "d")
    elif word.endswith("y") and len(word) > 1 and word[-2] not in _VOWELS:
        out.append(word[:-1] + "ied")
    elif _is_cvc(word) and len(word) <= 4:
        # 单音节 CVC（stop/hop）几乎必然双写，排第一
        out.append(word + word[-1] + "ed")
    else:
        out.append(word + "ed")
    if _is_cvc(word):
        for alt in (word + word[-1] + "ed", word + "ed"):
            if alt not in out:
                out.append(alt)
    return out


def _ing_forms(word: str) -> List[str]:
    """现在分词候选：+ing / 去 e+ing / 双写辅音+ing / ie -> ying。正确拼法排第一。"""
    out: List[str] = []
    if word.endswith("ie"):
        out.append(word[:-2] + "ying")
    elif word.endswith("e") and len(word) > 1 and not word.endswith(("ee", "ye", "oe")):
        out.append(word[:-1] + "ing")
    elif _is_cvc(word) and len(word) <= 4:
        out.append(word + word[-1] + "ing")
    else:
        out.append(word + "ing")
    if _is_cvc(word):
        for alt in (word + word[-1] + "ing", word + "ing"):
            if alt not in out:
                out.append(alt)
    return out


def _plural_forms(word: str) -> List[str]:
    """名词复数候选：+s / +es / 去 y+ies。正确拼法排第一，其余是次要拼法。"""
    out: List[str] = []
    if word.endswith("y") and len(word) > 1 and word[-2] not in _VOWELS:
        out.append(word[:-1] + "ies")
    elif word.endswith(("s", "x", "z", "ch", "sh", "o")):
        out.append(word + "es")
    else:
        out.append(word + "s")
    for alt in (word + "s", word + "es"):
        if alt not in out:
            out.append(alt)
    return out


def _comparative_forms(word: str) -> List[str]:
    """比较级/最高级候选：er/est；去 y 换 ier/iest；CVC 双写。

    按契约：长度 <= 4 的词**不**做辅音双写（big 只出 biger/bigest）。
    这条约定牺牲了 big->bigger 这类三字母词，换来的是候选表不会被
    "任何短词都翻倍一次"撑长；真实语料里 er/est 的三字母词本来就少，
    而且 pick_form 最后靠 transcript 证据定夺，候选多了不致命。
    """
    if word.endswith("y") and len(word) > 1 and word[-2] not in _VOWELS:
        out = [word[:-1] + "ier", word[:-1] + "iest"]
    elif _is_cvc(word) and len(word) > 4:
        out = [word + word[-1] + "er", word + word[-1] + "est"]
    else:
        out = [word + "er", word + "est"]
    for alt in (word + "er", word + "est"):
        if alt not in out:
            out.append(alt)
    return out


_BE_PRESENT = frozenset({"is", "are", "am", "be", "been", "being"})
_BE_PAST = frozenset({"was", "were"})
_PERFECT = frozenset({"have", "has", "had"})


def _group_order(context: str) -> List[str]:
    """按上下文线索决定候选组的先后。

    优先级（后判定的覆盖先判定的，所以 "to be studied" 这种会在 to 上定案）：
        默认     base > past > ing > plural > comp
        有 be 现在时(is/are/am/be/been)  ing 提到最前（进行时/被动的主语补足）
        有 be 过去时(was/were)          past 提到最前
        有 have/has/had                 past 提到最前（完成时）
        有 to                           base 提到最前（不定式，动词必须原形）

    为什么完美时优先 past 而不是 ing：契约要求 have/has/had -> -ed 提前；
    "has been studying" 这种双重线索极少见，且此时 past 也不会把答案改成错太多，
    真正命中与否还要靠 pick_form 的转写证据。
    """
    words = set(_words(context))
    order = ["base", "past", "ing", "plural", "comp"]
    if words & _BE_PRESENT:
        order = ["ing", "past", "base", "plural", "comp"]
    if words & _BE_PAST:
        order = ["past", "ing", "base", "plural", "comp"]
    if words & _PERFECT:
        order = ["past", "ing", "base", "plural", "comp"]
    if "to" in words:
        order = ["base", "past", "ing", "plural", "comp"]
    return order


def _match_case(raw: str, form: str) -> str:
    """保留原答案的首字母大小写（"Study" -> "Studied"）。"""
    if raw[:1].isupper() and (len(raw) == 1 or raw[1:].islower()):
        return form[:1].upper() + form[1:]
    return form


def fill_form_variants(answer: str, context: str = "") -> List[str]:
    """生成"这个答案可能的词形"，有序、去重、最可能在前。

    覆盖：+s/+es/去 y+ies、+ed/+d/去 y+ied/双写辅音+ed、+ing/去 e+ing/双写+ing、
    比较级 er/est（长度 <= 4 不双写）。排序由 context 里的线索词决定（见 `_group_order`）。

    只处理单个英文单词：多词短语（"give up"）与非纯字母答案（"3"、"A"）
    原样返回一条 —— 给短语造形态只会得到 "give uped" 这类噪声。

    纯函数：每次返回新 list，不改入参。
    """
    raw = str(answer or "").strip()
    if not raw:
        return []
    norm = normalize_text(raw)
    words = norm.split()
    if len(words) != 1 or not re.fullmatch(r"[a-z]+", words[0]):
        return [raw]
    word = words[0]
    forms = {
        "base": [word],
        "past": _past_forms(word),
        "ing": _ing_forms(word),
        "plural": _plural_forms(word),
        "comp": _comparative_forms(word),
    }
    out: List[str] = []
    seen: set = set()
    for group in _group_order(context):
        for form in forms[group]:
            key = form.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(_match_case(raw, form))
    return out


def _contains(flat: str, phrase: str) -> bool:
    """去标点转写里是否"整词"出现该短语。

    英文必须词边界："study" 不能命中 "studying"（否则永远回原形、置信度还最高）。
    中文没有词边界，直接子串。
    """
    target = normalize_text(str(phrase or ""), keep_punct=False).strip()
    if not target or not flat:
        return False
    if _has_cjk(target):
        return target in flat
    pattern = r"(?<![0-9a-z])" + re.escape(target) + r"(?![0-9a-z])"
    return re.search(pattern, flat) is not None


def pick_form(answer: str, context: str, transcript: Optional[str]) -> Tuple[str, float]:
    """在转写证据下选出答案该写成什么形态，返回 (写法, 置信度)。

    判定顺序（先硬证据、后猜测）：
        1. 原形本身就在转写里 -> (原形, 0.95)；
        2. 某个变形在转写里精确出现 -> (该变形, 0.9)；
        3. 一个都没出现 -> 按 `fill_form_variants` 的顺序取第一个，置信度 0.5
           （只是"按语法猜"，调用方可以据此只做提示、不改 AI 的答案）；
        4. 转写为空 -> (原形, 0.0)：没有任何视听材料，一个字都别改。
    """
    raw = str(answer or "").strip()
    if not raw:
        return "", NO_EVIDENCE_CONFIDENCE
    index = _index_of(transcript)
    if not index.flat:
        return raw, NO_EVIDENCE_CONFIDENCE
    if _contains(index.flat, raw):
        return raw, ORIGINAL_CONFIDENCE
    variants = fill_form_variants(raw, context)
    for candidate in variants:
        if candidate != raw and _contains(index.flat, candidate):
            return candidate, EVIDENCE_CONFIDENCE
    if variants:
        return variants[0], GUESS_CONFIDENCE
    return raw, GUESS_CONFIDENCE


def _prompt_coverage(prompt: str, norm: str) -> float:
    """题干在转写里的覆盖率；英文走 keyword 覆盖率，中文/短句退回二元组覆盖率。

    为什么要有退路：`text.coverage` 依赖 `keyword_set`，而它基于 `tokens`，
    中文会被切成单字后按"长度 > 1"全部丢掉 -> 中文题干覆盖率恒为 0。
    """
    text = str(prompt or "").strip()
    if not text or not norm:
        return 0.0
    if keyword_set(text):
        return coverage(text, norm)
    grams = bigrams(text)
    if not grams:
        return 0.0
    flat = normalize_text(norm, keep_punct=False)
    unique = set(grams)
    hit = sum(1 for gram in unique if gram in flat)
    return hit / len(unique)


def align_score(question, transcript: Optional[str]) -> float:
    """0–1：这道题的题干/选项跟这段转写的吻合度。

    权重：题干 0.4 / 选项 0.6（选项是判分对象，命中率与答案强相关；题干常被读坏）。
    没有选项时全给题干，没有题干时全给选项 —— 只有一边可用还按 0.4/0.6 加权，
    得出来的分数永远过不了 0.35 的闸门，等于把能用的材料误判成"对不上"。

    question 可以是 model.Question，也可以是任何有 prompt/options 属性的对象；
    传 str 则当作题干。
    """
    index = _index_of(transcript)
    if not index.norm:
        return 0.0
    if isinstance(question, str):
        prompt, raw_options = question, []
    else:
        prompt = str(getattr(question, "prompt", "") or "")
        raw_options = getattr(question, "options", None) or []
    options = [str(item or "") for item in raw_options if str(item or "").strip()]
    prompt_part = _prompt_coverage(prompt, index.norm)
    if not options:
        return 0.0 if not prompt.strip() else _clamp(prompt_part)
    hits = 0
    for text in options:
        _pos, _score, hit = _anchor_indexed(_option_query(text), index, ANCHOR_FUZZY)
        if hit:
            hits += 1
    option_part = hits / len(options)
    if not prompt.strip():
        return _clamp(option_part)
    return _clamp(PROMPT_WEIGHT * prompt_part + OPTION_WEIGHT * option_part)


__all__ = [
    "ALIGN_MIN",
    "ANCHOR_FUZZY",
    "Anchored",
    "align_score",
    "anchor",
    "check_option_presence",
    "fill_form_variants",
    "normalize_transcript",
    "order_by_transcript",
    "pick_form",
    "reorder",
]
