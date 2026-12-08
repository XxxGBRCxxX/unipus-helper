"""官方答案接口：自签 JWT + 解密 + 大题对齐（本批改动最核心的一块）。

链路（三个开源实现与本机应用逐字一致，见 docs/reference/9仓库算法对照.md）：
    GET {host}/course/api/v3/answer/{courseInstanceId}/{taskId}/default
    Header: x-annotator-auth-token: <HS256 自签 JWT>
    回包:   {"code":0,"k":"7391","data":[{"answer":"..."} ...]}
    解密:   AES-128-ECB( key = "1a2b3c4d" + k 补 \\0 到 16 字节 ) 的十六进制密文

**本模块相对上游的三处实质改进**（每处都有单测）：

1. 对齐从"游标 + 只比小题数"改成**三因子打分对齐**（小题数 / 题型构成 / 选项文本贴合）。
   上游 `OfficialAnswerProvider.answers_for()` 只按"大题序号优先、否则在小题数一致的
   附近游标里挑"，遇到同一页有多道 n 空填空题时会整段错位（第 2 题的空填到第 1 题），
   而且错位后 `consume()` 还推进游标，错误会一路传染。
2. 对齐结果**带置信度并且能拒绝**（`accepted=False`），拒绝时由 pipeline 回退到 AI，
   而不是"填错也算解决"。
3. 子项展开显式化（`expand_slots`）：填空题有 n 个空就吃掉 n 个子项；上游
   `_answer_api_question_slots()` 与 `flatten_items()` 在 `banked-cloze` 上的口径不一致，
   不一致时会静默错位。

约定：网络与时间都通过构造参数注入（`transport` / `clock`），因此本模块可以在
没有网、没有 Selenium、没有系统时间的环境里被完整测试。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import model
from .aes_ecb import key_note, unipus_decrypt, unipus_decrypt_json
from .text import normalize_text, similarity, strip_all

DEFAULT_HOST = "https://ucontent.unipus.cn"
DEFAULT_SECRET = "a824b379f126b8b7aa5e33dee83fb0a05aa7462c"   # 公开实现中的固定密钥
DEFAULT_ISSUER = "c4f772063dcfa98e9c50"                        # 公开实现中的固定 iss
DEFAULT_AUDIENCE = "edx.unipus.cn"
TOKEN_TTL_MS = 31_536_000_000                                  # 一年（毫秒，与 JS 实现同口径）
PLACEHOLDER_OPEN_ID = "0" * 32
_HEX32 = __import__("re").compile(r"^[0-9a-fA-F]{32}$")

Transport = Callable[[str, Dict[str, str], float], Tuple[int, str]]


# ---------------------------------------------------------------- JWT
def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def normalize_open_id(value: Any) -> Optional[str]:
    """openId 只接受 32 位十六进制；占位/空/其它形态一律回 None。

    为什么要这么严：上游注释写着"服务端只校验签名格式"，于是一堆实现拿 32 个 0 或
    随机 hex 混过去；但一旦服务端开始校验"这个 openId 有没有选过这门课"，
    假 openId 就会让整条链路 100% 失败，而且失败形式是 `code != 0`（看着像"没答案"）。
    这里把"拿不到真 openId"显式暴露出来，交给上层决定是走 AI 还是直接告诉用户。
    """
    text = str(value or "").strip()
    if not text:
        return None
    if _HEX32.match(text):
        return text.lower()
    return None


def build_token(open_id: str, *, secret: str = DEFAULT_SECRET, issuer: str = DEFAULT_ISSUER,
                audience: str = DEFAULT_AUDIENCE, expires_ms: Optional[int] = None,
                now_ms: Optional[int] = None) -> str:
    """自签 HS256 JWT（毫秒 exp，与 JS 实现同口径 —— 秒/毫秒之差会让 token 直接过期）。"""
    open_id = str(open_id or "").strip()
    if not open_id:
        raise ValueError("openId 不能为空")
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    exp = int(expires_ms if expires_ms is not None else now + TOKEN_TTL_MS)
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "open_id": open_id,
        "name": "",
        "email": "",
        "administrator": False,
        "exp": exp,
        "iss": issuer,
        "aud": audience,
    }
    segments = [
        _b64url(json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8")),
        _b64url(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")),
    ]
    signing_input = ".".join(segments).encode("ascii")
    signature = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    segments.append(_b64url(signature))
    return ".".join(segments)


def jwt_payload(token: str) -> Dict[str, Any]:
    """不验签地读 payload（只用于从浏览器 cookie 里把 openId 捞出来）。"""
    parts = str(token or "").split(".")
    if len(parts) < 2:
        return {}
    try:
        data = json.loads(b64url_decode(parts[1]).decode("utf-8", errors="replace"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def open_id_from_cookie(token: str) -> Optional[str]:
    """从 `jwt` cookie（或任意 JWT 串）里取 openId；取不到回 None。"""
    payload = jwt_payload(token)
    for key in ("open_id", "openId", "openid", "sub"):
        value = normalize_open_id(payload.get(key))
        if value:
            return value
    return None


# ---------------------------------------------------------------- 地址与请求
def answer_path(instance: str, node: str) -> str:
    instance = str(instance or "").strip().strip("/")
    node = str(node or "").strip().strip("/")
    if not instance or not node:
        raise ValueError("课程实例 id 与节点 id 都不能为空")
    return f"/course/api/v3/answer/{instance}/{node}/default"


def answer_url(instance: str, node: str, host: str = DEFAULT_HOST) -> str:
    return f"{host.rstrip('/')}{answer_path(instance, node)}"


_INSTANCE_CHARS = re.compile(r"^[A-Za-z0-9_-]+$")
_HEX_DIGITS = set("0123456789abcdefABCDEF")


def _looks_like_instance(candidate: str) -> bool:
    """判断某个分段像不像 courseInstanceId（只在"接口地址当播放页地址"这一形态里用）。

    不能用"字母开头后跟数字"那种正则：真实实例 id 是 `LS123e5e00591f4` 这种混排
    （"字母开头后跟数字"那种写法在第二个字符就断了），而 taskId 是 `2a2ba18b28a9` 这种纯十六进制。
    所以判据取「长度 >= 6 + 只含字母数字下划线横线 + 至少一个字母 + 至少一个数字 +
    不是纯十六进制」：纯十六进制那条正好把 taskId 排除掉。
    """
    text = str(candidate or "")
    if len(text) < 6 or not _INSTANCE_CHARS.match(text):
        return False
    if not any(ch.isalpha() for ch in text) or not any(ch.isdigit() for ch in text):
        return False
    return not all(ch in _HEX_DIGITS for ch in text)


def parse_player_url(url: str) -> Tuple[str, str]:
    """从播放页地址里切出 (courseInstanceId, taskId)。

    真实地址形如
    `https://ucontent.unipus.cn/_pc_default/<courseInstance>/<taskId>/courseware/<x>#/<course-...>/u1g1/...`
    规则（与上游一致，但补了"分段为空"与"下标越界"的显式报错，免得静默取到错误段）：
    - courseInstanceId：第一个以 `course-` 开头的分段（去 `course-` 前缀），其次 `_pc_default/` 后那段，
      再次 `content/` 后那段（判据见 `_looks_like_instance`：真实实例 id 是 `LS123e5e00591f4`
      这种字母数字混排，不是「字母开头后跟数字」，也不是纯十六进制）；
    - taskId：最后一个长度 >= 12 的十六进制分段。
    """
    text = str(url or "")
    if not text:
        raise ValueError("地址为空")
    segments = [seg for seg in __import__("re").split(r"[/?#&]", text) if seg]
    instance = ""
    for seg in segments:
        if seg.startswith("course-") and len(seg) > len("course-"):
            instance = seg[len("course-"):]
            break
    if not instance:
        # 另一种真实形态：/_pc_default/<instance>/<taskId>/courseware/...
        for i, seg in enumerate(segments):
            if seg.endswith("pc_default") and i + 1 < len(segments):
                candidate = segments[i + 1]
                if len(candidate) >= 6 and not candidate.startswith("course-"):
                    instance = candidate
                    break
    if not instance:
        # 第三种真实形态：调用方直接把「接口地址」当播放页地址传进来，
        # 形如 .../course/api/content/<instance>/<taskId>/default/ —— 里面既没有
        # `course-` 段也没有 `pc_default`。判据是"content 后面那段像不像实例 id"：
        # 实例 id 以字母开头后跟数字（LS123e5e00591f4），taskId 是纯 hex（可能以数字开头），
        # 所以 taskId 不会被误认成实例。
        for i, seg in enumerate(segments):
            if seg == "content" and i + 1 < len(segments):
                candidate = segments[i + 1]
                if _looks_like_instance(candidate):
                    instance = candidate
                    break
    if not instance:
        raise ValueError("地址里找不到课程实例 id（形如 course-…）")
    task_id = ""
    fallback = ""
    for seg in reversed(segments):
        if seg == instance:
            continue
        if all(ch in "0123456789abcdefABCDEF" for ch in seg):
            if len(seg) >= 12 and not task_id:
                task_id = seg
            elif len(seg) >= 10 and not fallback:
                fallback = seg
    task_id = task_id or fallback
    if not task_id:
        raise ValueError("地址里找不到 taskId（10 位以上的纯十六进制段）")
    return instance, task_id


def _default_transport(url: str, headers: Dict[str, str], timeout: float) -> Tuple[int, str]:
    """默认网络实现（urllib，零依赖）。返回 (状态码, 正文)；网络异常统一成 (0, 原因)。"""
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            return int(response.status), response.read().decode(charset, errors="replace")
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            body = ""
        return int(exc.code), body
    except Exception as exc:                     # 超时 / DNS / TLS 全归到这一类
        return 0, f"{type(exc).__name__}: {exc}"


# ---------------------------------------------------------------- 回包与解密
CODE_MESSAGES: Dict[int, str] = {
    0: "成功",
    404: "这个节点没有答案记录（taskId 可能取成了祖先节点）",
    500: "用户不存在（openId 不是有效的 32 位十六进制）",
    400: "请求参数无效（openId 或 taskId 为空）",
}


@dataclass
class ChildAnswer:
    """一个大题里的一个子项（一小问）。"""

    index: int
    values: List[str] = field(default_factory=list)   # 空列表 = 主观题/无答案
    is_choice: bool = False                            # 答案形如单个字母

    @property
    def empty(self) -> bool:
        return not self.values


def _children_of(item: Any) -> List[Optional[List[str]]]:
    """从一个大题里取"每小问的答案列表"。

    接口的 `answer` 字段是**字符串里再套 JSON**（双层编码），小问答案在
    `answer.children[].answers`；主观题为 null。解不开一律回空（宁缺勿错）。
    """
    if not isinstance(item, dict):
        return []
    raw = item.get("answer")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return []
    if not isinstance(raw, dict):
        return []
    children = raw.get("children")
    if not isinstance(children, list):
        return []
    out: List[Optional[List[str]]] = []
    for child in children:
        values: Optional[List[str]] = None
        if isinstance(child, dict):
            answers = child.get("answers")
            if isinstance(answers, list) and answers:
                values = [str(a) for a in answers if str(a).strip()]
            elif isinstance(answers, str) and answers.strip():
                values = [answers]
        out.append(values or None)
    return out


def decode_buckets(container: Any) -> Tuple[List[ChildAnswer], List[List[ChildAnswer]]]:
    """把回包解成"扁平子项 + 按大题分段的子项"两份。

    为什么要有第二份：`items` 是扁平的，而 `data` 本来就是"一个大题一段"。
    按页面大题的空数去切扁平列表，等于用"我以为的对齐"去验证对齐 —— 边界
    一丢，错位就无从纠正。留着边界，才能让打分去纠正顺序。
    """
    if isinstance(container, dict):
        container = container.get("data") or container.get("items") or []
    if not isinstance(container, list):
        return [], []
    items: List[ChildAnswer] = []
    candidates: List[List[ChildAnswer]] = []
    for entry in container:
        bucket: List[ChildAnswer] = []
        for value in _children_of(entry):
            value = list(value or [])
            child = ChildAnswer(
                index=len(items),
                values=value,
                is_choice=bool(value) and all(len(strip_all(v)) == 1 for v in value),
            )
            items.append(child)
            bucket.append(child)
        candidates.append(bucket)
    return items, candidates


def decode_items(container: Any) -> List[ChildAnswer]:
    """把解密后的 JSON（list）拍平成子项序列。"""
    if isinstance(container, dict):
        container = container.get("data") or container.get("items") or []
    if not isinstance(container, list):
        return []
    flat: List[ChildAnswer] = []
    for item in container:
        for values in _children_of(item):
            values = values or []
            is_choice = bool(values) and all(
                len(strip_all(v)) == 1 and strip_all(v).isalpha() for v in values
            )
            flat.append(ChildAnswer(index=len(flat), values=values, is_choice=is_choice))
    return flat


def decrypt_items(content: str, k: str) -> List[ChildAnswer]:
    """密文 -> 子项序列。`k` 不对时抛 ValueError（消息里带上 k 的异常说明）。"""
    note = key_note(k)
    try:
        container = unipus_decrypt_json(content, k)
    except ValueError as exc:
        raise ValueError(f"{exc}{'；' + note if note else ''}") from exc
    return decode_items(container)


# ---------------------------------------------------------------- 缓存
class AnswerCache:
    """按 (instance, node) 缓存解密结果，**只在 k 与当天一致时命中**。

    为什么必须绑 k：k 由服务端下发、按天/按次轮换；只按日期判会把"昨天的 k + 昨天解出来的
    答案"当今天的用，表现为"答案全对但页面判错"（因为密文换了、明文没变？不，明文也跟着换）。
    上游同样按 `k == 今天 %Y%m%d` 判断，这里保留该语义并补上原子写与坏文件自愈。
    """

    def __init__(self, path: Optional[str] = None, *, clock: Callable[[], float] = time.time):
        self.path = path
        self._clock = clock
        self._data: Dict[str, Any] = {"version": 1, "entries": {}}
        self.errors: List[str] = []
        if path and os.path.exists(path):
            self.load()

    @staticmethod
    def day_key(now: Optional[float] = None) -> str:
        return time.strftime("%Y%m%d", time.localtime(now if now is not None else time.time()))

    def _key(self, instance: str, node: str) -> str:
        return f"{instance}|{node}"

    def get(self, instance: str, node: str, k: str) -> Optional[List[ChildAnswer]]:
        entry = self._data.get("entries", {}).get(self._key(instance, node))
        if not isinstance(entry, dict):
            return None
        if entry.get("k") != str(k):
            return None
        if entry.get("day") != self.day_key(self._clock()):
            return None
        items = entry.get("items")
        if not isinstance(items, list):
            return None
        out: List[ChildAnswer] = []
        for index, values in enumerate(items):
            values = values if isinstance(values, list) else []
            out.append(ChildAnswer(
                index=index,
                values=[str(v) for v in values],
                is_choice=bool(values) and all(len(strip_all(v)) == 1 for v in values),
            ))
        return out

    def put(self, instance: str, node: str, k: str, items: Sequence[ChildAnswer]) -> None:
        self._data.setdefault("entries", {})[self._key(instance, node)] = {
            "k": str(k),
            "day": self.day_key(self._clock()),
            "items": [list(item.values) for item in items],
        }

    def clear(self) -> None:
        self._data = {"version": 1, "entries": {}}

    def stats(self) -> Dict[str, int]:
        entries = self._data.get("entries", {})
        return {"entries": len(entries), "today": self.day_key(self._clock())}

    def save(self) -> bool:
        if not self.path:
            return False
        try:
            folder = os.path.dirname(os.path.abspath(self.path))
            if folder and not os.path.isdir(folder):
                os.makedirs(folder, exist_ok=True)
            tmp = f"{self.path}.tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(self._data, handle, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
            return True
        except OSError as exc:
            self.errors.append(f"缓存写入失败：{exc}")
            return False

    def load(self) -> bool:
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            self.errors.append(f"缓存读取失败（已当成空缓存）：{exc}")
            self._data = {"version": 1, "entries": {}}
            return False
        if not isinstance(data, dict) or not isinstance(data.get("entries"), dict):
            self.errors.append("缓存结构不对（已当成空缓存）")
            self._data = {"version": 1, "entries": {}}
            return False
        self._data = data
        return True


# ---------------------------------------------------------------- 对齐
@dataclass
class AlignResult:
    """一个大题与一段候选答案的对齐结论。"""

    group_index: int
    candidate_index: int
    score: float
    accepted: bool
    why: str
    slot_span: Tuple[int, int] = (0, 0)      # 候选答案里占用的子项区间 [start, end)
    values: List[List[str]] = field(default_factory=list)   # 每个小问一组值


def expand_slots(group: model.AnswerGroup) -> List[int]:
    """一个大题需要几个子项：填空按空数，其余按小题数。

    这是本批修掉的第三个口径问题：`AnswerGroup.item_count` 用于"整组够不够"，
    这里用于"每个小问吃几个"，两者必须同源，否则多空填空会一路错位。
    """
    slots: List[int] = []
    for question in group.questions:
        if question.kind in (model.KIND_FILL, model.KIND_BANKED, model.KIND_DROPDOWN):
            slots.append(max(1, question.blanks))
        else:
            slots.append(1)
    return slots


def _compatible(question: model.Question, values: Sequence[str]) -> float:
    """候选答案与题型的贴合度（0–1）：字母给选择题、词给填空、长短句给主观题。"""
    if not values:
        return 0.0
    joined = " ".join(values)
    letters = all(len(strip_all(v)) == 1 and strip_all(v).isalpha() for v in values)
    if question.kind in model.CHOICE_KINDS:
        return 1.0 if letters else 0.35
    if question.kind in (model.KIND_FILL, model.KIND_BANKED, model.KIND_DROPDOWN):
        return 0.25 if letters else 1.0
    if question.kind in (model.KIND_SORTING, model.KIND_PAIRS):
        return 0.9 if letters or len(values) > 1 else 0.6
    if question.kind in (model.KIND_SHORT, model.KIND_SPEAKING, model.KIND_RECORD):
        return 0.8 if len(joined) > 12 else 0.5
    return 0.6


def _shape_ok(question: model.Question, values: Sequence[str]) -> Tuple[bool, str]:
    """答案形状是否配得上这个题型（不是打分，是**一票否决**）。

    为什么必须有这一层：`score_candidate` 的三个因子都是平均值，一道题形状不对
    只会把均分拉低一点点 —— 实测"把填空题的两个词当两道单选题的答案"能拿 0.91，
    高于 0.72 的阈值被照单全收。形状不符不是"差一点"，是"填进去就是错的"，
    所以这里直接让它落到阈值以下。
    """
    if not values:
        return False, "没有答案值"
    letters = all(len(strip_all(v)) == 1 and strip_all(v).isalpha() for v in values)
    if question.kind in model.CHOICE_KINDS:
        if not letters:
            return False, f"选择题收到了非字母答案（{values[0]!r}）"
        return True, ""
    if question.kind in (model.KIND_FILL, model.KIND_BANKED, model.KIND_DROPDOWN):
        # 填空/选词要的是"词"，出现一串纯字母当作选项序列就是错位
        if len(values) > 1 and letters:
            return False, "填空题收到的是选项字母序列"
        return True, ""
    if question.kind in (model.KIND_SORTING, model.KIND_PAIRS):
        return (len(values) >= 1), ""
    return True, ""


def _option_fit(question: model.Question, values: Sequence[str]) -> float:
    """候选答案与"本题选项"的文本贴合度：答案原样出现在选项里是最硬的证据。"""
    if not question.options or not values:
        return 0.5
    best = 0.0
    for value in values:
        for option in question.options:
            best = max(best, similarity(value, option))
    # 字母形态的答案没有文本可对，按"是否落在选项字母范围"给分
    letters = [strip_all(v).upper() for v in values if len(strip_all(v)) == 1]
    if letters:
        valid = set(question.option_letters)
        ratio = sum(1 for ch in letters if ch in valid) / max(1, len(letters))
        best = max(best, ratio)
    return best


def score_candidate(group: model.AnswerGroup, candidate: Sequence[ChildAnswer],
                    cursor: int = 0) -> Tuple[float, str, List[List[str]]]:
    """给"这段候选答案能不能当这道大题"打分。

    三因子（权重理由见 docs）：
    - 子项数完全一致 0.45 —— 不一致基本是错位，这项直接压到 0.15；
    - 题型构成贴合 0.30 —— 选择题吃字母、填空题吃词；
    - 选项文本贴合 0.25 —— 答案能在选项原文里找到就是硬证据。
    游标位置只作为 0.06 的弱先验（"更靠前的候选略微优先"），不再主导决策。
    """
    slots = expand_slots(group)
    need = sum(slots)
    got = len(candidate)
    if need <= 0:
        return 0.0, "大题里没有问题", []
    per_question = len(group.questions)
    # 两级口径都认：
    #   blank     —— 一个空一个子项（本仓库 item_count / expand_slots 的老口径）；
    #   question  —— 一个小问一个子项，多空填空的若干个答案塞在同一个子项的 answers 里
    #                （官方接口最常见的形态：children[] 与页面小问一一对应）。
    # 只认一种的话，另一种形态会被判成"子项数不符"整组拒收 —— 真实事故就是
    # "多选题答案明明取到了，却因为子项数差一个而一道题都没填"。
    if got == need:
        granularity = "blank"
        count_score = 1.0
        count_why = f"子项数一致（{need}，每空一项）"
    elif got == per_question:
        granularity = "question"
        count_score = 0.9
        count_why = f"子项数一致（{per_question}，每小问一项）"
    else:
        granularity = "blank"
        count_score = 0.15
        count_why = f"子项数不符（要 {need} 或 {per_question}，给 {got}）"

    kind_scores: List[float] = []
    option_scores: List[float] = []
    values: List[List[str]] = []
    offset = 0
    for question, slot in zip(group.questions, slots):
        step = 1 if granularity == "question" else slot
        chunk = [candidate[offset + i] for i in range(step) if offset + i < got]
        offset += step
        merged: List[str] = []
        for child in chunk:
            merged.extend(child.values)
        values.append(merged)
        kind_scores.append(_compatible(question, merged))
        option_scores.append(_option_fit(question, merged))
    kind_score = sum(kind_scores) / len(kind_scores) if kind_scores else 0.0
    option_score = sum(option_scores) / len(option_scores) if option_scores else 0.0

    proximity = 1.0 / (1.0 + abs(cursor) * 0.25)
    score = 0.45 * count_score + 0.30 * kind_score + 0.25 * option_score
    score = min(1.0, score + 0.06 * proximity * score)

    shape_bad: List[str] = []
    for question, merged in zip(group.questions, values):
        good, reason = _shape_ok(question, merged)
        if not good:
            shape_bad.append(f"第 {question.index} 题：{reason}")
    if shape_bad:
        # 一票否决：压到阈值以下，但仍把分数留出来便于日志对比
        score = min(score, 0.40)
    why = f"{count_why}；题型贴合 {kind_score:.2f}；选项贴合 {option_score:.2f}"
    if shape_bad:
        why = f"{why}；形状不符（{shape_bad[0]}）"
    return round(score, 4), why, values


def align_page(groups: Sequence[model.AnswerGroup],
               candidates: Sequence[Sequence[ChildAnswer]],
               *, threshold: float = 0.72, lookahead: int = 0) -> List[AlignResult]:
    """把一页上的若干大题与一整批候选答案对齐（一对一，不重复使用）。

    策略：按大题顺序逐个挑"用过的之外得分最高"的候选；`lookahead>0` 时只在
    当前位置附近 `lookahead` 个候选里挑（应对接口返回顺序与页面顺序不一致但相差不远），
    否则全局挑最优。得分低于 `threshold` 的直接 `accepted=False` 并给出原因。
    """
    used: set = set()
    results: List[AlignResult] = []
    for group in groups:
        best: Optional[AlignResult] = None
        window = range(len(candidates)) if lookahead <= 0 else range(
            max(0, group.index - lookahead), min(len(candidates), group.index + lookahead + 1)
        )
        for candidate_index in window:
            if candidate_index in used:
                continue
            candidate = candidates[candidate_index]
            score, why, values = score_candidate(group, candidate, candidate_index - group.index)
            if best is None or score > best.score:
                start = 0
                for i in range(candidate_index):
                    start += len(candidates[i])
                best = AlignResult(
                    group_index=group.index,
                    candidate_index=candidate_index,
                    score=score,
                    accepted=False,
                    why=why,
                    slot_span=(start, start + len(candidate)),
                    values=values,
                )
        if best is None:
            results.append(AlignResult(group.index, -1, 0.0, False, "没有可用的候选答案", (0, 0), []))
            continue
        best.accepted = best.score >= threshold
        if best.accepted:
            used.add(best.candidate_index)
        else:
            best.why = f"{best.why}；低于阈值 {threshold:.2f}，不采用"
        results.append(best)
    return results


# ---------------------------------------------------------------- Provider
@dataclass
class FetchResult:
    ok: bool
    code: int = 0
    message: str = ""
    k: str = ""
    items: List[ChildAnswer] = field(default_factory=list)
    raw: str = ""


class OfficialAnswerProvider:
    """一页题的官方答案来源：拉一次、解一次、对齐一次，然后按大题取用。"""

    def __init__(self, groups: Sequence[model.AnswerGroup], *, open_id: str,
                 host: str = DEFAULT_HOST, transport: Optional[Transport] = None,
                 cache: Optional[AnswerCache] = None, secret: str = DEFAULT_SECRET,
                 timeout: float = 8.0, clock: Callable[[], float] = time.time):
        self.groups = list(groups)
        self.open_id = normalize_open_id(open_id) or ""
        self.host = host
        self._transport = transport or _default_transport
        self.cache = cache
        self.secret = secret
        self.timeout = timeout
        self._clock = clock
        self.results: List[AlignResult] = []
        self.items: List[ChildAnswer] = []
        # 按大题分段的子项（`data` 里一个 entry 一段）。扁平化会丢边界，
        # 边界一丢，"错位"就既发现不了也纠正不了。
        self.candidates: List[List[ChildAnswer]] = []
        self.k = ""
        self.fetch_error = ""
        self.from_cache = False

    # --- 拉取 ---
    def fetch(self, instance: str, node: str) -> FetchResult:
        if not self.open_id:
            result = FetchResult(False, -1, "拿不到有效 openId（32 位十六进制），官方答案接口不可用")
            self.fetch_error = result.message
            return result
        token = build_token(self.open_id, secret=self.secret, now_ms=int(self._clock() * 1000))
        url = answer_url(instance, node, self.host)
        status, body = self._transport(
            url, {"x-annotator-auth-token": token, "accept": "application/json"}, self.timeout
        )
        if status != 200:
            message = f"接口返回 HTTP {status}" if status else f"请求没发出去（{body}）"
            self.fetch_error = message
            return FetchResult(False, -1, message)
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            self.fetch_error = "回包不是 JSON（可能被登录页劫持）"
            return FetchResult(False, -1, self.fetch_error)
        code = int(payload.get("code", -1)) if str(payload.get("code", "")).lstrip("-").isdigit() else -1
        k = str(payload.get("k") or "")
        data = payload.get("data")
        if code != 0:
            message = CODE_MESSAGES.get(code) or f"接口返回 code={code}（{payload.get('message') or '没有说明'}）"
            self.fetch_error = message
            return FetchResult(False, code, message, k)
        if isinstance(data, str) and data.strip():
            # 真实回包里 data 常常是 "unipus.<hex>" 密文（明文要用 k 解），
            # 另一些镜像/老版本直接给明文数组 —— 两种形态都认，否则
            # "取到了答案却一条都用不上"，日志里只看到"回包没有 data"。
            try:
                container = unipus_decrypt_json(data.strip(), k)
                items = decode_items(container)
            except ValueError as exc:
                message = f"答案密文解不开：{exc}"
                self.fetch_error = message
                return FetchResult(False, 0, message, k, raw=body)
            self.k = k
            items, candidates = decode_buckets(container)
            self.items = items
            self.candidates = candidates
            if self.cache is not None:
                self.cache.put(instance, node, k, items)
            return FetchResult(True, 0, "", k, items, body)
        if not isinstance(data, list) or not data:
            message = "回包没有 data（这个节点可能确实没有答案）"
            self.fetch_error = message
            return FetchResult(False, 0, message, k, raw=body)
        self.k = k
        items, candidates = decode_buckets(data)
        self.items = items
        self.candidates = candidates
        if self.cache is not None:
            self.cache.put(instance, node, k, items)
        return FetchResult(True, 0, "", k, items, body)

    def load_from_cache(self, instance: str, node: str, k: str) -> bool:
        if self.cache is None:
            return False
        items = self.cache.get(instance, node, k)
        if items is None:
            return False
        self.items = items
        self.candidates = []      # 缓存只存扁平子项，边界丢了 -> 走 align 的降级分支
        self.k = k
        self.from_cache = True
        return True

    # --- 对齐 ---
    def align(self, *, threshold: float = 0.72, lookahead: int = 0) -> List[AlignResult]:
        """把已拉到的子项按"大题边界"切段，再和页面上的大题对齐。

        注意：接口返回的是**扁平子项**，首先要按每个大题的子项数切回大题
        （上游直接把扁平的 `flat` 按游标取，这就是错位的根源）。
        """
        spans: List[List[ChildAnswer]] = []
        if self.candidates:
            # 有真边界就用真边界：接口的 data 本来就是"每个大题一段"，
            # 按页面大题的空数去切扁平列表，等于用"我以为的对齐"去验证对齐。
            spans = [list(bucket) for bucket in self.candidates]
        elif len(self.groups) <= 1:
            spans = [list(self.items)]
        elif self.items:
            # 只有扁平子项（例如从老缓存里恢复）：整段当一个候选，最多救活一个大题，
            # 其余按"没有候选"拒收 —— 宁可少填，也不拿猜出来的切分去填。
            spans = [list(self.items)]
        self.results = align_page(self.groups, spans, threshold=threshold, lookahead=lookahead)
        return self.results

    def answers_for(self, group_index: int) -> List[List[str]]:
        """取某大题的答案（每个小问一组值）；没对齐成功回空表。

        这里统一回 `[]` 而不是 None：调用方（pipeline / 主程序）只写 `if not values`，
        少一层 `is None` 判断就少一次"忘了判空"的空指针。
        """
        for result in self.results:
            if result.group_index == group_index:
                return list(result.values) if result.accepted else []
        return []

    # --- 报告 ---
    def report(self) -> str:
        if self.fetch_error:
            return f"官方答案接口不可用：{self.fetch_error}"
        if not self.results:
            return "官方答案接口：已拉到答案，但还没做对齐"
        accepted = sum(1 for r in self.results if r.accepted)
        worst = min(self.results, key=lambda r: r.score)
        return (
            f"官方答案接口{'（命中缓存）' if self.from_cache else ''}："
            f"{accepted}/{len(self.results)} 大题对齐成功，子项 {len(self.items)} 个，k={self.k or '无'}"
            f"；最低分 {worst.score:.2f}（大题 {worst.group_index}：{worst.why}）"
        )
