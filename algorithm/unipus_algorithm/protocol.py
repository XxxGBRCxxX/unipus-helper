"""U 校园协议客户端（只依赖标准库）：读内容、读答案、读进度、发提交。

为什么要有这一层：
上游应用（``YSJohnson/UnipusAI-Helper``）所有读写都走 selenium 点页面，
慢、脆、且看不出平台到底收没收。协议层能直接回答三个问题 ——
「这题的母体是什么」「平台给的答案是什么」「平台记了几次提交」——
并且把 ``600001/600002`` 这类限流码原样交回来，不再靠按钮消失猜成功。

本模块**不认识 selenium、不读浏览器 cookie 文件**，调用方把 cookie 与
``open_id`` 递进来即可（浏览器登录一次后 ``driver.get_cookies()`` 就有）。

已验证的部分与「只从源码读到」的部分严格分开：

* **[实测]** ``content()`` 的双 token 鉴权、``k`` 为当天日期串、``unipus.`` 密文
  用 ``AES-128-ECB`` + ``"1a2b3c4d" + k`` 解密；
* **[实测]** 提交端点存在、``600001/600002`` 限流、缺 ``X-Requested-With`` 回 400；
* **[源码级]** 提交体字段（``quesDatas/children/thirdPartyJudges``）；
* 成功回包的结构**没验到**，所以 ``submit()`` 把原始回包整块交回，不假装知道
  成功长什么样。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote

from .aes_ecb import unipus_decrypt

#: 现签 token 的三要素（与 Duster-Cule/UnipusHelperPro 的 WebUtils 逐字一致）。
ANNOTATOR_SECRET = "a824b379f126b8b7aa5e33dee83fb0a05aa7462c"
ANNOTATOR_ISS = "c4f772063dcfa98e9c50"
ANNOTATOR_AUD = "edx.unipus.cn"

CONTENT_HOST = "https://ucontent.unipus.cn"

#: 限流码（实测）。``submit_pacer`` 用同一组数字。
RATE_LIMIT_CODES = (600001, 600002)


class UnipusError(RuntimeError):
    """协议层失败。``code`` 为平台回包的 ``code``（拿不到时为 None）。"""

    def __init__(self, message: str, *, code: Optional[int] = None, status: int = 0,
                 raw: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.raw = raw


# ---------------------------------------------------------------- token
def _b64url(data: bytes) -> str:
    import base64

    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def build_annotator_token(open_id: str, *, now_ms: Optional[int] = None,
                          secret: str = ANNOTATOR_SECRET) -> str:
    """签一个 ``x-annotator-auth-token``（HS256）。

    平台只校验签名 + ``iss`` + ``open_id`` 是 32 位 hex，``exp`` 给未来值即可。
    """
    oid = str(open_id or "").strip()
    if len(oid) != 32 or any(c not in "0123456789abcdefABCDEF" for c in oid):
        raise UnipusError("open_id 必须是 32 位 hex，拿到的不是（先登录一次再取）")
    exp = int(now_ms if now_ms is not None else (time.time() + 3600) * 1000)
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {"iss": ANNOTATOR_ISS, "aud": ANNOTATOR_AUD, "open_id": oid, "exp": exp}
    signing_input = ".".join([
        _b64url(json.dumps(header, separators=(",", ":"), sort_keys=True).encode()),
        _b64url(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()),
    ])
    sig = hmac.new(secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
    return signing_input + "." + _b64url(sig)


# ---------------------------------------------------------------- transport
class Transport:
    """``request(method, url, headers, body) -> (status, text)``。"""

    def request(self, method: str, url: str, headers: Dict[str, str],
                body: Optional[bytes] = None) -> Tuple[int, str]:  # pragma: no cover - 接口
        raise NotImplementedError


class UrllibTransport(Transport):
    """标准库传输层：默认**不读环境代理**（国内直连 ucontent 更快也更少出事）。"""

    def __init__(self, *, timeout: float = 15.0, proxy: Optional[str] = None) -> None:
        self.timeout = float(timeout)
        self.proxy = proxy

    def request(self, method: str, url: str, headers: Dict[str, str],
                body: Optional[bytes] = None) -> Tuple[int, str]:
        handlers: List[Any] = []
        if self.proxy:
            handlers.append(urllib.request.ProxyHandler({"http": self.proxy, "https": self.proxy}))
        else:
            handlers.append(urllib.request.ProxyHandler({}))
        opener = urllib.request.build_opener(*handlers)
        req = urllib.request.Request(url, data=body, headers=dict(headers), method=method.upper())
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                return int(resp.status), resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:      # 4xx/5xx 也是"回包"，要原样交回
            try:
                text = exc.read().decode("utf-8", "replace")
            except Exception:
                text = ""
            return int(exc.code), text


# ---------------------------------------------------------------- 客户端
class UnipusProtocol:
    """一处进出的 U 校园协议客户端。"""

    def __init__(
        self,
        cookies: Dict[str, str],
        open_id: str,
        *,
        host: str = CONTENT_HOST,
        transport: Optional[Transport] = None,
        clock=None,
        submit_kind_hint: str = "default",
    ) -> None:
        self.cookies = {str(k): str(v) for k, v in (cookies or {}).items()}
        self.open_id = str(open_id or "").strip()
        self.host = (host or CONTENT_HOST).rstrip("/")
        self.transport = transport or UrllibTransport()
        self._clock = clock or time.time
        self.submit_kind_hint = submit_kind_hint
        self.last_response: Optional[Dict[str, Any]] = None

    # ------------------------------------------------------------ 基础
    def k(self) -> str:
        """内容接口的 ``k``：当天日期串（本地时区）。"""
        return time.strftime("%Y%m%d", time.localtime(self._clock()))

    def _cookie_header(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self.cookies.items() if k and v)

    def headers(self, *, annotator: bool = True, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        head: Dict[str, str] = {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json;charset=UTF-8",
            "X-Requested-With": "XMLHttpRequest",
            "Origin": self.host,
            "Referer": self.host + "/",
        }
        cookie = self._cookie_header()
        if cookie:
            head["Cookie"] = cookie
        jwt = self.cookies.get("jwt")
        if jwt:
            head["Authorization"] = jwt
        if annotator:
            head["x-annotator-auth-token"] = build_annotator_token(self.open_id)
        if extra:
            head.update({str(k): str(v) for k, v in extra.items()})
        return head

    def _get_json(self, path: str, *, annotator: bool = True,
                  extra: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        status, text = self.transport.request(
            "GET", self.host + path, self.headers(annotator=annotator, extra=extra), None)
        return self._parse(status, text, path)

    def _post_json(self, path: str, payload: Any, *,
                   extra: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        status, text = self.transport.request(
            "POST", self.host + path, self.headers(extra=extra), body)
        return self._parse(status, text, path)

    def _parse(self, status: int, text: str, path: str) -> Dict[str, Any]:
        try:
            data = json.loads(text) if text else {}
        except json.JSONDecodeError:
            raise UnipusError(f"{path} 回的不是 JSON（HTTP {status}）", status=status, raw=text[:500])
        if not isinstance(data, dict):
            raise UnipusError(f"{path} 回的不是对象（HTTP {status}）", status=status, raw=text[:500])
        self.last_response = {"path": path, "status": status, "body": data}
        if status >= 400:
            raise UnipusError(f"{path} 回 HTTP {status}：{data.get('msg') or text[:120]}",
                              code=_int_code(data), status=status, raw=text[:500])
        return data

    @staticmethod
    def _code(data: Dict[str, Any]) -> Optional[int]:
        return _int_code(data)

    # ------------------------------------------------------------ 读
    def content(self, course: str, node: str, *, k: Optional[str] = None) -> Dict[str, Any]:
        """读任务母体（题目、选项、平台答案、解析）。解不开就明确说解不开。"""
        kk = str(k or self.k())
        path = (f"/course/api/v3/content/{quote(str(course), safe=':+-')}/"
                f"{quote(str(node), safe='')}/default?k={kk}")
        data = self._get_json(path)
        code = _int_code(data)
        raw = data.get("content")
        if code not in (0, None):
            raise UnipusError(f"内容接口回 code={code}（没有现签 token 时就是这个表现）",
                              code=code, raw=json.dumps(data, ensure_ascii=False)[:500])
        if not raw:
            raise UnipusError("内容接口回了空 content（先确认 x-annotator-auth-token 带上了）",
                              code=code)
        text = str(raw)
        if not text.startswith("unipus."):
            return _load_json(text, "内容明文")
        plain = unipus_decrypt(text, kk)
        return _load_json(plain, "内容密文")

    def answers(self, course: str, node: str) -> Dict[str, List[str]]:
        """题库接口：``{quesId: [答案…]}``。空表就是没答案，不编。"""
        path = (f"/course/api/v3/answer/{quote(str(course), safe=':+-')}/"
                f"{quote(str(node), safe='')}/default")
        data = self._get_json(path)
        return parse_answers(data)

    def progress(self, course: str, node: str) -> Dict[str, Any]:
        """单节点进度：判「平台到底记没记」用它，别用页面按钮状态。"""
        path = (f"/course/api/v2/course_progress/{quote(str(course), safe=':+-')}/"
                f"{quote(str(node), safe='')}/{self.open_id}/default/")
        return self._get_json(path)

    # ------------------------------------------------------------ 写
    def submit_legacy(self, course: str, node: str, body: Dict[str, Any]) -> Dict[str, Any]:
        """``POST /course/api/v3/submit/{course}/{node}``（老端点，实测存在）。

        回包原样交回：``code`` 是 0 还是 1、有没有 ``data``，本机**没验到成功路径**，
        所以这里不替调用方判断成功。
        """
        path = (f"/course/api/v3/submit/{quote(str(course), safe=':+-')}/"
                f"{quote(str(node), safe='')}")
        return self._post_json(path, body)

    def submit_ack(self, body: Any, status: int = 200) -> Dict[str, Any]:
        """把提交回包归类成 ``ok / rate_limited / fatal / unknown``（见 submit_ack）。"""
        from .submit_ack import classify, progress

        ack = classify(body, status)
        got = progress(body)
        return {
            "verdict": ack.state,
            "code": ack.code,
            "message": ack.message,
            "retry_after": ack.retry_after,
            "state": got.state if got else None,
            "graded": bool(got.graded) if got else False,
            "score_pct": got.score_pct if got else None,
        }


# ---------------------------------------------------------------- 工具
def _int_code(data: Dict[str, Any]) -> Optional[int]:
    for key in ("code", "status", "errCode", "errcode"):
        if key in data:
            try:
                return int(data[key])
            except (TypeError, ValueError):
                continue
    return None


def _load_json(text: str, what: str) -> Dict[str, Any]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise UnipusError(f"{what}不是 JSON：{exc}") from exc
    if not isinstance(data, dict):
        return {"items": data}
    return data


def parse_answers(data: Any) -> Dict[str, List[str]]:
    """把答案接口的各种回包形态归一成 ``{quesId: [答案…]}``。

    认得的形态：``{"answers": {...}}``、``{"data": {"answer": "{json 串}"}}``、
    ``{"data": {...}}``、``{"answer": {...}}``。认不出回空表 —— 不猜。
    """
    if not isinstance(data, dict):
        return {}
    for holder in (data.get("answers"), data.get("answer")):
        got = _answer_map(holder)
        if got:
            return got
    inner = data.get("data")
    if isinstance(inner, dict):
        for key in ("answers", "answer", "data"):
            got = _answer_map(inner.get(key))
            if got:
                return got
        got = _answer_map(inner)
        if got:
            return got
    return {}


def _answer_map(holder: Any) -> Dict[str, List[str]]:
    if isinstance(holder, str):
        text = holder.strip()
        if not text:
            return {}
        try:
            holder = json.loads(text)
        except json.JSONDecodeError:
            return {}
    if not isinstance(holder, dict):
        return {}
    out: Dict[str, List[str]] = {}
    for key, value in holder.items():
        vals = _as_list(value)
        if vals:
            out[str(key)] = vals
    return out


def _as_list(value: Any) -> List[str]:
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        # "A" / "A,C" / "A C" 都当答案串拆
        if "," in text:
            return [p.strip() for p in text.split(",") if p.strip()]
        return [text]
    return []


def build_legacy_submit(ques_answers: Sequence[Tuple[str, Sequence[str]]], *,
                        comment: str = "") -> Dict[str, Any]:
    """拼老端点的提交体（**[源码级]**，字段顺序不重要，字段名与嵌套要对）。"""
    ques_datas: List[Dict[str, Any]] = []
    judges: List[Dict[str, Any]] = []
    for ques_id, answers in ques_answers:
        values = [str(a) for a in answers if str(a) != ""]
        ques_datas.append({
            "quesId": str(ques_id),
            "answerType": "text",
            "content": {"children": [{"value": v, "isDone": True} for v in values]},
            "isDone": True,
        })
        judges.append({"quesId": str(ques_id), "score": 100, "comment": comment})
    return {"quesDatas": ques_datas, "isDone": True, "thirdPartyJudges": judges}


__all__ = [
    "ANNOTATOR_SECRET",
    "ANNOTATOR_ISS",
    "ANNOTATOR_AUD",
    "CONTENT_HOST",
    "RATE_LIMIT_CODES",
    "UnipusError",
    "Transport",
    "UrllibTransport",
    "UnipusProtocol",
    "build_annotator_token",
    "build_legacy_submit",
    "parse_answers",
]
