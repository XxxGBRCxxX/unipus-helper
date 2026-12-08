"""文本归一化与相似度：所有"看起来一样"的判断都走这里。

为什么单独一层：
- 上游（本机应用 + 九个参考项目）各自散落着 `_normalize_for_match`、`replaceHtmlEncode`、
  `/[a-zA-Z].*/` 之类的一次性字符串处理，同一个"两张表是否同一题"的判断在不同分支里结论不同；
- 目标正确率控制的"扰动"也依赖"是否与原答案等价"的判断，判宽了会误判成错、判严了会把错当对。

约定：本模块全部是纯函数，输入 str / list[str]，输出 str / float，不抛异常（除显式校验函数）。
"""

from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from typing import Iterable, List, Sequence, Tuple

# 全角/半角、各种破折号、引号统一表（NFKC 处理不了的那部分）
_CHAR_MAP = {
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'",
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u201f": '"',
    "\u2013": "-", "\u2014": "-", "\u2015": "-", "\u2212": "-", "\uff0d": "-",
    "\uff5e": "~", "\u301c": "~",
    "\u00a0": " ", "\u3000": " ", "\u2002": " ", "\u2003": " ", "\u200b": "",
    "\uff0e": ".", "\uff0c": ",", "\uff1b": ";", "\uff1a": ":", "\uff1f": "?",
    "\uff01": "!", "\uff08": "(", "\uff09": ")", "\uff3b": "[", "\uff3d": "]",
    "\uff5b": "{", "\uff5d": "}",
}

# 题干里纯装饰、对"是不是同一题"无信息的词（小写比较）
_PROMPT_NOISE = re.compile(
    r"\b(directions?|please|choose|select|the|best|answer|fill|in|the|blank|"
    r"questions?|following|according|to|write|complete|read|listen|and)\b",
    re.IGNORECASE,
)

# 常见英文停用词（做关键词位置与重叠率时用）
STOPWORDS = frozenset(
    """a an the and or but if while of to in on at by for with from as is are was were be been
    being do does did done have has had it its this that these those there here he she they we you
    i me my your his her their our not no so than then too very can could will would shall should
    may might must about into over under again more most some such only own same just also""".split()
)

_HSPACE = re.compile(r"[ \t]{2,}")
_HTML_TAG = re.compile(r"<[^>]+>")
_MULTI_SPACE = re.compile(r"\s+")
_OPTION_PREFIX = re.compile(
    r"^\s*(?:\(?[A-Za-z]\)?|\(?[A-Za-z]\.|\(?\d{1,2}\)?[.、)）])\s*[.、:：)）]?\s*"
)
_OPTION_LETTER_ONLY = re.compile(r"^\s*\(?([A-Za-z])\)?\s*[.、:：)）]?\s*$")


def to_halfwidth(text: str) -> str:
    """全角转半角 + 统一标点（NFKC 之后再套一张手工表）。"""
    if not text:
        return ""
    out = unicodedata.normalize("NFKC", text)
    for src, dst in _CHAR_MAP.items():
        out = out.replace(src, dst)
    return out


def strip_html(text: str) -> str:
    """去标签 + 反转义 + 把块级标签变成空格（`<div>` 直接删会粘词）。"""
    if not text:
        return ""
    out = re.sub(r"(?i)</?(?:div|p|br|li|tr|td|h[1-6]|section|article)\b[^>]*>", " ", text)
    out = _HTML_TAG.sub("", out)
    out = html.unescape(out)
    # &nbsp; 解出来是 U+00A0，它既不是空格也不被折叠，会让"Apple pie"与"Apple  pie"
    # 永远比不相等；这里统一成普通空格并折叠连续空白。
    out = out.replace("\xa0", " ").replace("\u3000", " ")
    # 只折叠水平空白（空格/制表），**保留换行** —— SRT 时间轴与说话人标记都是整行语法，
    # 一折叠就再也认不出行，listening.normalize_transcript 会把整段当时间轴删掉。
    return _HSPACE.sub(" ", out).strip(" \t\n\r\f\v")


def normalize_text(text: str, keep_punct: bool = True) -> str:
    """归一化：半角化 → 去标签/实体 → 折叠空白 → 小写。

    keep_punct=False 时只留字母数字与中文（"是不是同一题"比较时更稳）。
    """
    out = to_halfwidth(strip_html(text or ""))
    if not keep_punct:
        out = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", out.lower())
    else:
        out = out.replace("\n", " ").replace("\t", " ")
    return _MULTI_SPACE.sub(" ", out).strip().lower()


def strip_all(text: str) -> str:
    """只留字母数字（字母大写保留），用于选项指纹与字母判定。"""
    out = re.sub(r"[^0-9A-Za-z]+", "", to_halfwidth(strip_html(text or "")))
    return out


def clean_option_text(text: str) -> str:
    """去选项前缀： 'A. apple' / '(A) apple' / 'A、apple' / '1) apple' -> 'apple'。"""
    raw = normalize_text(strip_html(text or ""))
    if not raw:
        return ""
    out = _OPTION_PREFIX.sub("", raw, count=1)
    out = _OPTION_LETTER_ONLY.sub(lambda m: m.group(1).lower(), out)
    return out.strip()


def option_letter(text: str) -> str:
    """若整串就是一个选项字母（A / (B) / C.）则回大写字母，否则空串。"""
    match = _OPTION_LETTER_ONLY.match(to_halfwidth(strip_html(text or "")))
    return match.group(1).upper() if match else ""


def tokens(text: str, drop_stopwords: bool = True) -> List[str]:
    """切词：英文按非字母数字切（保数字与连字符词），中文按字（不引入分词依赖）。"""
    norm = normalize_text(text, keep_punct=False)
    out: List[str] = []
    for part in norm.split(" "):
        if not part:
            continue
        if re.search(r"[\u4e00-\u9fff]", part):
            # 中文按字切，长串里的数字/字母段整体保留
            out.extend(ch for ch in part if "\u4e00" <= ch <= "\u9fff" or ch.isdigit() or ch.isalpha())
        else:
            out.append(part)
    if drop_stopwords:
        out = [t for t in out if t not in STOPWORDS and len(t) > 1 or (t.isdigit() and t)]
    return out


def keyword_set(text: str) -> set:
    return {t for t in tokens(text) if len(t) >= 3 or re.search(r"[\u4e00-\u9fff]", t)}


def bigrams(text: str) -> List[str]:
    """字符二元组（去空格），用于中文/短选项的相似度。"""
    norm = normalize_text(text, keep_punct=False).replace(" ", "")
    if len(norm) < 2:
        return [norm] if norm else []
    return [norm[i:i + 2] for i in range(len(norm) - 1)]


def dice(a: str, b: str) -> float:
    """Dice 系数（二元组），对中文与短英文串都稳。"""
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    na, nb = normalize_text(a, keep_punct=False), normalize_text(b, keep_punct=False)
    if na == nb:
        return 1.0
    ga, gb = bigrams(na), bigrams(nb)
    if not ga or not gb:
        return 0.0
    from collections import Counter

    ca, cb = Counter(ga), Counter(gb)
    inter = sum((ca & cb).values())
    return 2.0 * inter / (len(ga) + len(gb))


def jaccard(a: str, b: str, drop_stopwords: bool = True) -> float:
    sa, sb = set(tokens(a, drop_stopwords)), set(tokens(b, drop_stopwords))
    if not sa and not sb:
        return 1.0
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def levenshtein(a: str, b: str) -> int:
    """编辑距离（两行滚动数组，长度差过大时先剪枝）。"""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def edit_ratio(a: str, b: str) -> float:
    """1 - 归一化编辑距离；空串对空串算 1。"""
    na, nb = normalize_text(a, keep_punct=False), normalize_text(b, keep_punct=False)
    if na == nb:
        return 1.0
    longest = max(len(na), len(nb))
    if longest == 0:
        return 1.0
    return max(0.0, 1.0 - levenshtein(na, nb) / longest)


def similarity(a: str, b: str) -> float:
    """综合相似度：Dice 与编辑比的加权（0–1，1 = 完全一致）。

    权重取 0.6/0.4 的理由：Dice 抓"词序打乱但内容相同"，编辑比抓"OCR 少一两个字符"，
    两者互补。上游多处阈值 0.72 的经验也按这套分数标定（见 docs）。
    """
    na, nb = normalize_text(a, keep_punct=False), normalize_text(b, keep_punct=False)
    if na == nb:
        return 1.0
    if not na or not nb:
        return 0.0
    d = dice(na, nb)
    e = edit_ratio(na, nb)
    return max(0.0, min(1.0, 0.6 * d + 0.4 * e))


def coverage(prompt: str, material: str, limit: int = 0) -> float:
    """题干关键词在材料里的覆盖率：判断"这段材料是不是这道题的出处"。"""
    keys = keyword_set(prompt)
    if not keys:
        return 0.0
    hay = " " + normalize_text(material, keep_punct=False) + " "
    hits = 0
    for word in keys:
        if word in hay:
            hits += 1
            if limit and hits >= limit:
                break
    return hits / len(keys)


def signature(*parts: Iterable[str] | str) -> str:
    """稳定的短签名（12 位 sha1）：题干 + 选项一起喂进来。"""
    buf: List[str] = []
    for part in parts:
        if isinstance(part, str):
            buf.append(normalize_text(part, keep_punct=False))
        else:
            buf.append("|".join(normalize_text(p, keep_punct=False) for p in part))
    digest = hashlib.sha1("\u0001".join(buf).encode("utf-8")).hexdigest()
    return digest[:12]


def dedupe_keep_order(items: Sequence[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for item in items:
        key = strip_all(item).upper() or item.strip()
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def split_numbered(text: str) -> List[Tuple[int, str]]:
    """把 "1. xxx 2. yyy" 拆成 [(1,'xxx'), (2,'yyy')]；认编号前缀失败回空表。

    兼容：'1.' '2)' '3、' '4:' '(5)' 以及行首换行分隔。
    """
    raw = to_halfwidth(strip_html(text or ""))
    if not raw.strip():
        return []
    pattern = re.compile(r"(?:^|[\s\n])(\d{1,2})\s*[.、:：)）]\s*")
    marks = list(pattern.finditer(raw))
    if not marks:
        return []
    out: List[Tuple[int, str]] = []
    for i, mark in enumerate(marks):
        start = mark.end()
        end = marks[i + 1].start() if i + 1 < len(marks) else len(raw)
        body = raw[start:end].strip(" \t\n;；,，")
        out.append((int(mark.group(1)), body))
    return out


def similarity_matrix(left: Sequence[str], right: Sequence[str]) -> List[List[float]]:
    return [[similarity(a, b) for b in right] for a in left]
