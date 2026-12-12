from pathlib import Path
import os
import sys

PACKAGE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = (Path(sys.executable).resolve().parent
                if getattr(sys, "frozen", False) else PACKAGE_ROOT.parent)
QML_DIR = PACKAGE_ROOT / "qml"


def is_native_windows_path(value: str) -> bool:
    """判断一个路径字符串能不能直接交给 Windows 原生程序用。

    Git-Bash / MSYS 会把 TEMP 设成 ``/tmp`` 这类 POSIX 写法：Python 的 open()
    能落到 ``C:\\tmp``，但 chromedriver 把它原样传给 msedge 的
    ``--user-data-dir``，Edge 建不出 profile 目录（session not created）。
    """
    text = str(value or "").strip()
    if not text:
        return False
    if os.name != "nt":
        return True
    if text.startswith("\\\\"):
        return True
    if len(text) > 1 and text[1] == ":":
        return text[0].isalpha()
    if text.startswith("\\"):
        return False
    return False


def msys_to_windows(value: str) -> str:
    """把 ``/c/Users/x`` 这类 MSYS 路径翻成 ``C:/Users/x``；翻不动就回空串。"""
    text = str(value or "").strip()
    if not text.startswith("/") or text.startswith("//"):
        return ""
    body = text[1:]
    if len(body) >= 2 and body[1] == "/" and body[0].isalpha():
        return body[0].upper() + ":" + body[1:]
    return ""
