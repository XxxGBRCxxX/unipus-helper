"""从正在运行的 Edge 里导出 cookie，供无头模式复用登录态。

用法（有窗口模式正在跑、任务进行中都可以）：

    python scripts/export_cookies.py                     # 自动找最近的 ucampus_* 档案
    python scripts/export_cookies.py --port 55123        # 指定 DevTools 端口
    python scripts/export_cookies.py --dir logs/tmp/ucampus_xxxxx
    python scripts/export_cookies.py -o D:/cookies.json

然后在无头模式下：

    set UNIPUS_COOKIES_FILE=D:/cookies.json
    set UNIPUS_HEADLESS=1
    UnipusAI-Helper.exe

为什么走 CDP 而不是 selenium：导出的那一刻程序往往正跑着任务，再起一个
selenium 会抢同一个 ``--user-data-dir``（Edge 直接报 «already in use»）。
CDP 只是「读」，不动页面，也不会把正在跑的那次会话踢掉。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import List, Optional

UA = "UnipusCookieExport/1.0"


def find_ports(root: Path) -> List[Path]:
    """所有带 ``DevToolsActivePort`` 的档案目录（新→旧）。"""
    found = []
    if not root.exists():
        return found
    for child in root.rglob("DevToolsActivePort"):
        try:
            if child.is_file():
                found.append(child)
        except OSError:
            continue
    found.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return found


def read_port(target: Path) -> Optional[tuple]:
    """``DevToolsActivePort`` 第一行是端口，第二行是 ws 路径。"""
    try:
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if not lines:
        return None
    try:
        port = int(lines[0].strip())
    except ValueError:
        return None
    ws_path = lines[1].strip() if len(lines) > 1 else ""
    return port, ws_path


def list_targets(port: int, timeout: float = 5.0) -> list:
    url = f"http://127.0.0.1:{port}/json/list"
    request = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8", "replace"))


def get_all_cookies(ws_url: str, timeout: float = 10.0) -> list:
    """用 CDP 的 ``Network.getAllCookies`` 取全量 cookie（含 httpOnly）。"""
    try:
        from websocket import create_connection  # websocket-client
    except Exception as exc:  # pragma: no cover - 依赖缺失时给人话
        raise SystemExit(f"需要 websocket-client（pip install websocket-client）：{exc}")
    conn = create_connection(ws_url, timeout=timeout)
    try:
        conn.send(json.dumps({"id": 1, "method": "Network.getAllCookies"}))
        while True:
            message = json.loads(conn.recv())
            if message.get("id") == 1:
                if "error" in message:
                    raise SystemExit(f"CDP 报错：{message['error']}")
                return message.get("result", {}).get("cookies", []) or []
    finally:
        try:
            conn.close()
        except Exception:
            pass


def filter_unipus(cookies: list) -> list:
    """只留 U校园相关域，并裁成 selenium ``add_cookie`` 认的字段。"""
    keep = []
    for item in cookies or []:
        domain = str(item.get("domain") or "")
        if "unipus" not in domain and "unipus" not in str(item.get("name") or ""):
            continue
        row = {
            "name": item.get("name"),
            "value": item.get("value"),
            "domain": domain,
            "path": item.get("path") or "/",
        }
        if item.get("secure"):
            row["secure"] = True
        if item.get("httpOnly"):
            row["httpOnly"] = True
        keep.append(row)
    return keep


def pick_page_ws(targets: list) -> Optional[str]:
    """优先挑 ucloud 页面的 target（它的 ws 才能拿到该浏览上下文的 cookie）。"""
    pages = [t for t in targets or [] if t.get("type") == "page"]
    for page in pages:
        if "unipus" in str(page.get("url") or ""):
            return page.get("webSocketDebuggerUrl")
    return pages[0].get("webSocketDebuggerUrl") if pages else None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="导出 U校园 cookie（给无头模式用）")
    parser.add_argument("--port", type=int, default=0, help="DevTools 端口；不给就自动找")
    parser.add_argument("--dir", default="", help="程序目录（默认当前目录）")
    parser.add_argument("-o", "--out", default="cookies.json", help="输出文件")
    args = parser.parse_args(argv)

    root = Path(args.dir or os.getcwd())
    if not args.port:
        candidates = find_ports(root / "logs" / "tmp")
        if not candidates:
            print(f"在 {root / 'logs' / 'tmp'} 下找不到 DevToolsActivePort：程序没在跑？或者用了 --headless")
            return 2
        info = read_port(candidates[0])
        if not info:
            print(f"读不出端口：{candidates[0]}")
            return 2
        port = info[0]
        print(f"自动选中 {candidates[0].parent.name}（端口 {port}）")
    else:
        port = args.port

    try:
        targets = list_targets(port)
    except Exception as exc:
        print(f"连不上 127.0.0.1:{port} 的 DevTools（{type(exc).__name__}: {exc}）")
        return 2

    ws_url = pick_page_ws(targets)
    if not ws_url:
        print("没有可用的页面 target：浏览器可能只剩后台进程")
        return 2
    cookies = filter_unipus(get_all_cookies(ws_url))
    if not cookies:
        print("没有抓到时 U校园的 cookie：先在有窗口模式里登录一次")
        return 3

    out = Path(args.out)
    out.write_text(json.dumps(cookies, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    names = ", ".join(sorted({str(c.get("name")) for c in cookies})[:8])
    print(f"已导出 {len(cookies)} 条到 {out}（{names}…）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
