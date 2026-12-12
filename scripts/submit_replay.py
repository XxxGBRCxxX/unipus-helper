"""协议层提交重放：拿抓到的一次 ``/course/api/v3/submit`` 报文，换上新 cookie 与节点重放。

为什么做成「重放」而不是「从零构造」：判分题的 body 里有页面算出来的
``specific_scores``、``recordDetail.asrDetail``、``record.url``，脱离页面只能拿到
空壳；而**文本 / 阅读类任务**的 body 极简（``submitType: 2`` + ``quesDatas: []``），
这才是协议层能真正替掉浏览器的那一类。

用法：

    :: 1) 有窗口模式跑着时先导一份 cookie
    python scripts\\export_cookies.py -o D:\\cookies.json

    :: 2) 文本/阅读题：只换课程与节点，body 用极简模板
    python scripts\\submit_replay.py --cookies D:\\cookies.json ^
        --course "course-v1:Unipus+LS123e5e00591f4" --node "course-v1:Unipus+LS123e5e00591f4+type@vertical+block@..." ^
        --empty --dry-run

    :: 3) 判分题：把抓到的 body.json 喂进来，只换 id
    python scripts\\submit_replay.py --cookies D:\\cookies.json --body body.json --course ... --node ...

    :: 4) 去掉 --dry-run 才真的发；回执按 unipus_algorithm.protocol.submit_ack 分类打印

安全默认：**不加 ``--send`` 就只打印不发**（避免手滑把别人的课程提交掉）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
for candidate in (REPO_ROOT, REPO_ROOT / "algorithm"):
    text = str(candidate)
    if text not in sys.path:
        sys.path.insert(0, text)

from unipus_helper import cookie_guard  # noqa: E402

DEFAULT_HOST = "https://ucontent.unipus.cn"
DEFAULT_PATH = "/course/api/v3/submit"
DEFAULT_REFERER = "https://ucontent.unipus.cn/"


def apply_overrides(body: Dict[str, Any], course: str = "", node: str = "",
                    open_id: str = "") -> Dict[str, Any]:
    """把 body 里的课程 / 节点 / openId 换掉，其余字段原样保留。

    逐层只改**存在**的键：抓到的报文里可能没有 ``open_id``，那就不要凭空加一个
    空串进去（服务端会把「空串」当成一个 id 去查）。
    """
    out = json.loads(json.dumps(body or {}))
    if course:
        out["course"] = course
        for key in ("courseInstanceId", "course_id"):
            if key in out:
                out[key] = course
    if node:
        out["node"] = node
        for key in ("nodeId", "node_id"):
            if key in out:
                out[key] = node
    if open_id:
        for key in ("openId", "open_id"):
            if key in out:
                out[key] = open_id
        out["__open_id"] = open_id
    return out


def empty_body(course: str, node: str, open_id: str = "") -> Dict[str, Any]:
    """文本 / 阅读类任务的最小 body（实测：一次空提交就把 state 推到已学完）。

    ``dur`` 给 0 是有意的 —— 平台按自己的计时算时长，我们不自称学了多久。
    """
    body: Dict[str, Any] = {
        "course": course,
        "node": node,
        "submitType": 2,
        "quesDatas": [],
        "dur": 0,
    }
    if open_id:
        body["openId"] = open_id
    return body


def headers_for(cookies: Dict[str, str], open_id: str = "",
                referer: str = DEFAULT_REFERER) -> Dict[str, str]:
    header = {
        "Content-Type": "application/json;charset=UTF-8",
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json, text/plain, */*",
        "Origin": DEFAULT_HOST,
        "Referer": referer,
    }
    if open_id:
        header["X-Annotator-Auth-Token"] = cookies.get("X-Annotator-Auth-Token", "")
    return {k: v for k, v in header.items() if v}


def describe_ack(payload: Any, status: int = 200) -> str:
    """把回包翻成一句人话（走算法包的 ``submit_ack``，口径与主程序一致）。"""
    try:
        from unipus_algorithm.submit_ack import classify, progress

        ack = classify(payload, status)
        got = progress(payload)
    except Exception as exc:  # 算法包不在时也要能用
        return "回包无法归类（%s），原文：%s" % (type(exc).__name__, str(payload)[:200])
    verdict = getattr(ack, "state", "")
    code = getattr(ack, "code", None)
    message = getattr(ack, "message", "") or ""
    if verdict == "ok":
        tail = ""
        if got is not None and getattr(got, "graded", False) and getattr(got, "score_pct", None) is not None:
            tail = "，得分 %s%%" % got.score_pct
        return "提交成功（code=%s%s）" % (code, tail)
    if verdict == "rate_limited":
        wait = getattr(ack, "retry_after", None)
        return "被限流（code=%s）：%s%s" % (code, message, "，建议等 %s 秒" % wait if wait else "")
    return "提交失败（%s, code=%s）：%s" % (verdict, code, message)


def load_json(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description="重放一次 U校园 v3/submit（默认只看不发）")
    ap.add_argument("--cookies", default=os.environ.get("UNIPUS_COOKIES_FILE", ""),
                    help="export_cookies.py 导出的 cookies.json")
    ap.add_argument("--body", default="", help="抓到的提交 body.json")
    ap.add_argument("--empty", action="store_true", help="用文本/阅读题的最小 body")
    ap.add_argument("--course", default="", help="课程实例 id（course-v1:...）")
    ap.add_argument("--node", default="", help="节点 id")
    ap.add_argument("--open-id", default="", help="X-Annotator-Auth-Token 里的 openId")
    ap.add_argument("--url", default=DEFAULT_HOST + DEFAULT_PATH)
    ap.add_argument("--send", action="store_true", help="真的发出去（默认只打印）")
    args = ap.parse_args(argv)

    if not args.cookies:
        print("缺少 --cookies（或 UNIPUS_COOKIES_FILE）")
        return 2
    rows = load_json(args.cookies)
    state = cookie_guard.expiry_of(rows)
    print("cookie 状态：" + cookie_guard.describe(state))
    if state.get("level") == cookie_guard.LEVEL_EXPIRED:
        print("登录态已过期，先重跑 scripts/export_cookies.py")
        return 3
    cookies = cookie_guard.as_map(rows)

    if args.empty:
        body = empty_body(args.course, args.node, args.open_id)
    elif args.body:
        body = apply_overrides(load_json(args.body), args.course, args.node, args.open_id)
    else:
        print("要么给 --body，要么给 --empty（+ --course/--node）")
        return 2

    header = headers_for(cookies, args.open_id)
    print("POST " + args.url)
    print("body: " + json.dumps(body, ensure_ascii=False)[:600])
    if not args.send:
        print("（没加 --send，只打印不发）")
        return 0

    import requests

    resp = requests.post(args.url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                         headers=header, cookies=cookies, timeout=30)
    try:
        payload = resp.json()
    except Exception:
        payload = resp.text[:400]
    print("HTTP %s" % resp.status_code)
    print(describe_ack(payload, resp.status_code))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
