"""提交回执：把平台那几种「看着像成功、其实没进去」的回包分清楚。

为什么单独一个模块：U 校园的提交接口有三种结局，表现完全一样 ——
HTTP 200、页面上没报错、按钮消失。

    1. 真成功            ``{"code":0,...}``
    2. 太频繁被限流      ``{"code":600001|600002,"msg":"您的操作过于频繁…"}``  ← 本题没进、也没扣分
    3. 参数/身份不对     400、或者 ``code`` 是别的值

第 2 种（实测连打三次就中）以前被当成「已提交」，日志写「提交完成」、单元里却还是待办。
所以判据不能看「请求发出去了没有」，必须看回包里的 ``code``。

``classify(body, status)`` 只做一件事：给一段回包文本，返回 :class:`Ack`。
它不碰网络、不碰浏览器，单测可以直接喂字符串。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional

#: 平台限流码 → 建议等待秒数（平台文案只说「休息几分钟」，这里取保守值）
RATE_LIMIT_CODES = {600001: 90, 600002: 180}

#: 这些码出现时，重试再快也没用，得先修配置或重新登录
FATAL_CODES = {401: "登录过期，重新登录", 403: "没有这门课的权限"}

_CODE_RE = re.compile(r'"code"\s*:\s*(-?\d+)')
_MSG_RE = re.compile(r'"msg"\s*:\s*"((?:[^"\\]|\\.)*)"')


@dataclass(frozen=True)
class Ack:
    """一次提交回执的判定结果。

    ``state`` 只有四个值：``ok`` / ``rate_limited`` / ``fatal`` / ``unknown``。
    ``retry_after`` 只在 ``rate_limited`` 时有意义（秒）。
    """

    state: str
    code: Optional[int] = None
    message: str = ""
    retry_after: float = 0.0
    raw: str = ""

    @property
    def ok(self) -> bool:
        return self.state == "ok"

    @property
    def retryable(self) -> bool:
        return self.state == "rate_limited"

    def describe(self) -> str:
        """给日志用的一句话，说清是哪一种结局。"""
        if self.state == "ok":
            return "提交成功（code=0）"
        if self.state == "rate_limited":
            return f"平台限流（code={self.code}），本题没进去，等 {int(self.retry_after)}s 再试"
        if self.state == "fatal":
            return f"提交被拒绝（code={self.code}）：{self.message or '需要重新登录或没有权限'}"
        if self.code is None:
            return "回包里没有 code，判断不了成没成功"
        return f"提交回包 code={self.code}，不是已知的成功码"


def _json_payload(body: Any) -> Optional[Mapping[str, Any]]:
    if isinstance(body, Mapping):
        return body
    if isinstance(body, (bytes, bytearray)):
        try:
            body = body.decode("utf-8", "replace")
        except Exception:
            return None
    if not isinstance(body, str):
        return None
    text = body.strip()
    if not text or text[0] not in "{[":
        return None
    try:
        data = json.loads(text)
    except Exception:
        return None
    return data if isinstance(data, Mapping) else None


def classify(body: Any, status: Optional[int] = None) -> Ack:
    """判定一次提交回执。

    ``body`` 可以是回包文本、字节、或者已经解析好的 dict；``status`` 是 HTTP 状态码（可省）。
    真实站点用的是 HTTP 200 + 信封里的 ``code``，所以状态码只作为兜底。
    """

    if isinstance(body, (bytes, bytearray)):
        text = body.decode("utf-8", "replace")
    elif isinstance(body, str):
        text = body
    elif isinstance(body, Mapping):
        text = json.dumps(body, ensure_ascii=False)
    else:
        text = ""

    # 1. 先看 HTTP 状态码：4xx 是明确拒绝，不必再猜
    if status is not None and int(status) >= 400:
        note = FATAL_CODES.get(int(status), f"HTTP {int(status)}")
        return Ack("fatal", int(status), note, 0.0, text[:400])

    # 2. 信封里的 code 才是真相
    code: Optional[int] = None
    payload = _json_payload(body)
    if payload is None and text.lstrip().startswith("["):
        # 顶层是数组：提交回执从来不是数组，别拿里面某个元素的 code 当结论
        return Ack("unknown", None, "", 0.0, text[:400])
    if payload is not None:
        raw_code = payload.get("code")
        if isinstance(raw_code, bool):
            raw_code = None
        if isinstance(raw_code, (int, float)):
            code = int(raw_code)
        elif isinstance(raw_code, str) and raw_code.strip().lstrip("-").isdigit():
            code = int(raw_code.strip())
    if code is None and text:
        hit = _CODE_RE.search(text)
        if hit:
            code = int(hit.group(1))

    message = ""
    if payload is not None:
        note = payload.get("msg") or payload.get("message") or payload.get("info")
        if isinstance(note, str):
            message = note.strip()
    if not message and text:
        hit = _MSG_RE.search(text)
        if hit:
            message = hit.group(1).replace('\\"', '"').strip()

    if code is None:
        return Ack("unknown", None, message, 0.0, text[:400])
    if code == 0:
        return Ack("ok", 0, message, 0.0, text[:400])
    if code in RATE_LIMIT_CODES:
        return Ack("rate_limited", code, message or "操作过于频繁", float(RATE_LIMIT_CODES[code]), text[:400])
    if code in FATAL_CODES:
        return Ack("fatal", code, message or FATAL_CODES[code], 0.0, text[:400])
    return Ack("unknown", code, message, 0.0, text[:400])


@dataclass(frozen=True)
class Progress:
    """成功回包里「平台到底记了什么」—— 2026-12-12 真回包结构。

    真回包（fill 型，HTTP 200）::

        {"code":0,"message":"成功","data":{
            "analysis":"unipus.…",              # 非空 = 这一份已经机评过
            "state":{"state":1,"expired":false,"lastSubmit":1797019631,
                     "score":[1,1,1,1,1,1,1],"score_avg":100,"score_pct":1,
                     "real_score_pct":1,"not_start":false,"score_avg":0,"score_pct":0},
            "strategy":{"startTime":…,"endTime":…,"required":true,"task_mini_score_pct":0},
            "version":"1797048454"}}

    ``score_pct`` 在实测里出现过两种量纲（``1`` 与 ``0``），所以这里**原样保留**，
    不替调用方换算百分比 —— 认不准的数字不猜。
    """

    state: Optional[int] = None
    expired: Optional[bool] = None
    graded: bool = False
    score_pct: Optional[float] = None
    real_score_pct: Optional[float] = None
    required: Optional[bool] = None
    version: Optional[str] = None
    last_submit: Optional[int] = None

    def describe(self) -> str:
        bits = []
        if self.state is not None:
            bits.append(f"平台状态 {self.state}")
        bits.append("已机评" if self.graded else "待机评")
        if self.score_pct is not None:
            bits.append(f"score_pct={self.score_pct:g}")
        if self.required is not None:
            bits.append("必修" if self.required else "选修")
        return "，".join(bits)


def _num(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def progress(body: Any) -> Optional[Progress]:
    """从成功回包里取出平台记账信息；不是成功回包就没有这东西（回 ``None``）。"""

    payload = _json_payload(body)
    if payload is None:
        return None
    if payload.get("code") not in (0, "0"):
        return None
    data = payload.get("data")
    if not isinstance(data, Mapping):
        return None
    state = data.get("state")
    state = state if isinstance(state, Mapping) else {}
    strategy = data.get("strategy")
    strategy = strategy if isinstance(strategy, Mapping) else {}
    analysis = data.get("analysis")
    state_int = state.get("state")
    if isinstance(state_int, bool) or not isinstance(state_int, (int, float)):
        state_int = None
    else:
        state_int = int(state_int)
    return Progress(
        state=state_int,
        expired=state.get("expired") if isinstance(state.get("expired"), bool) else None,
        graded=bool(isinstance(analysis, str) and analysis.strip()),
        score_pct=_num(state.get("score_pct")),
        real_score_pct=_num(state.get("real_score_pct")),
        required=strategy.get("required") if isinstance(strategy.get("required"), bool) else None,
        version=str(data.get("version")) if data.get("version") is not None else None,
        last_submit=int(state["lastSubmit"]) if isinstance(state.get("lastSubmit"), int) else None,
    )


def decide(ack: Ack, attempts: int, max_attempts: int = 2) -> str:
    """下一步该干什么：``done`` / ``retry`` / ``give_up``。

    ``attempts`` 是**已经试过**的次数（含这一次）。
    """

    if ack.state == "ok":
        return "done"
    if not ack.retryable:
        return "give_up"
    return "retry" if attempts < max_attempts else "give_up"


def wait_of(ack: Ack, cap: float = 300.0) -> float:
    """限流要等多少秒（夹在 0..cap）。未知状态回 0，绝不「睡一会儿碰运气」。"""

    if ack.state != "rate_limited":
        return 0.0
    return max(0.0, min(float(cap), float(ack.retry_after)))
