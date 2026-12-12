"""cookie 健康检查：把「登录态还能撑多久」变成可判断的三档（纯函数，零依赖）。

为什么需要这一层：无头模式下浏览器**不渲染登录框**，cookie 一失效，页面会一直
转圈重试，日志停在「正在打开 U校园 主页」——用户看到的现象是「软件卡死」，
而真正的原因是「令牌过期了，去导一份新的就好」。把判断摘出来，才能在启动前
就把这句话说出来。

判定只读 JWT 的 ``exp`` 字段，**不验签**（我们不持有密钥，也不该假装能验）。
读不出来就老实回 ``unknown``，不猜。
"""
from __future__ import annotations

import base64
import json
import time
from typing import Dict, Iterable, List, Mapping, Optional, Tuple

#: 三档状态。``unknown`` 不是错误，是「这条 cookie 不是 JWT / 读不出来」。
LEVEL_OK = "ok"
LEVEL_EXPIRING = "expiring"
LEVEL_EXPIRED = "expired"
LEVEL_UNKNOWN = "unknown"

#: 剩余多少分钟算「快过期」。U校园一节课 45 分钟，留 30 分钟够跑完一条任务。
EXPIRING_MINUTES = 30

#: 优先看这几条 cookie（实测：U校园的登录态主要挂在这三个名字上）。
PREFERRED_NAMES = (
    "X-Annotator-Auth-Token",
    "token",
    "jwt",
    "Authorization",
)


def _b64pad(text: str) -> str:
    pad = -len(text) % 4
    return text + ("=" * pad)


def decode_jwt_payload(token: Optional[str]) -> Optional[dict]:
    """读 JWT 的 payload（不验签）。读不出来回 ``None``。

    只接受「三段、第二段是 base64url JSON」的形态；``None``/空串/乱码一律回
    ``None`` —— 调用方据此走 ``unknown``，不要把它当成过期。
    """
    text = str(token or "").strip()
    if text.lower().startswith("bearer "):
        text = text[7:].strip()
    parts = text.split(".")
    if len(parts) != 3:
        return None
    try:
        raw = base64.urlsafe_b64decode(_b64pad(parts[1]).encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def as_map(cookies) -> Dict[str, str]:
    """把 ``list[dict]`` / ``dict`` / JSON 文本统一成 ``name -> value``。

    ``scripts/export_cookies.py`` 落的是 ``[{"name": ..., "value": ...}, ...]``，
    而 requests 的 ``cookies`` 参数要的是字典 —— 两种都认，认不出的条目直接跳过。
    """
    out: Dict[str, str] = {}
    if cookies is None:
        return out
    if isinstance(cookies, str):
        try:
            cookies = json.loads(cookies)
        except Exception:
            return out
    if isinstance(cookies, Mapping):
        for key, value in cookies.items():
            if key:
                out[str(key)] = "" if value is None else str(value)
        return out
    if isinstance(cookies, Iterable):
        for item in cookies:
            if not isinstance(item, Mapping):
                continue
            name = item.get("name")
            if not name:
                continue
            out[str(name)] = "" if item.get("value") is None else str(item.get("value"))
    return out


def _pick(cookies: Dict[str, str]) -> Optional[Tuple[str, str]]:
    for name in PREFERRED_NAMES:
        if name in cookies and cookies[name]:
            return name, cookies[name]
    for name, value in cookies.items():
        if value and value.count(".") == 2:
            return name, value
    return None


def expiry_of(cookies, now: Optional[float] = None) -> dict:
    """算登录态状态。

    返回 ``{"level", "name", "exp", "minutes_left", "source"}``：

    * ``level`` —— ``ok`` / ``expiring`` / ``expired`` / ``unknown``
    * ``minutes_left`` —— 还剩多少分钟（``unknown`` 时为 ``None``，**不用 0 冒充**）
    * ``source`` —— 读的是哪条 cookie 的 exp

    一条 cookie 都没有也算 ``unknown``：没注入不等于过期，可能是另一套登录方式。
    """
    cookies = as_map(cookies)
    picked = _pick(cookies)
    if not picked:
        return {"level": LEVEL_UNKNOWN, "name": "", "exp": None, "minutes_left": None, "source": ""}
    name, token = picked
    payload = decode_jwt_payload(token)
    if not payload:
        return {"level": LEVEL_UNKNOWN, "name": name, "exp": None, "minutes_left": None, "source": name}
    exp = payload.get("exp")
    try:
        exp_value = float(exp)
    except (TypeError, ValueError):
        return {"level": LEVEL_UNKNOWN, "name": name, "exp": None, "minutes_left": None, "source": name}
    current = time.time() if now is None else float(now)
    left = (exp_value - current) / 60.0
    if left <= 0:
        level = LEVEL_EXPIRED
    elif left <= EXPIRING_MINUTES:
        level = LEVEL_EXPIRING
    else:
        level = LEVEL_OK
    return {"level": level, "name": name, "exp": exp_value, "minutes_left": round(left, 1), "source": name}


def needs_attention(state: Mapping) -> bool:
    return str((state or {}).get("level") or "") in (LEVEL_EXPIRED, LEVEL_EXPIRING)


def describe(state: Mapping) -> str:
    """一句话说明（写进日志 / 抛异常都用它，保证两处口径一致）。"""
    state = dict(state or {})
    level = str(state.get("level") or LEVEL_UNKNOWN)
    minutes = state.get("minutes_left")
    if level == LEVEL_EXPIRED:
        return "登录态已过期（cookie 里的 exp 已过），请重新导出一份 cookie 或用档案复用登录"
    if level == LEVEL_EXPIRING:
        tail = "，剩 %s 分钟" % minutes if minutes is not None else ""
        return "登录态快过期了%s，跑长任务前建议重新导出一份 cookie" % tail
    if level == LEVEL_OK:
        tail = "，还剩 %s 分钟" % minutes if minutes is not None else ""
        return "登录态正常%s" % tail
    return "登录态无法判断（cookie 里没有可读的 exp），先按正常流程试"
