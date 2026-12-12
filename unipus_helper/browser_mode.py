"""运行模式：有窗口 / 无头 / 持久化档案（纯函数，零依赖）。

为什么单独一层：``_start_browser`` 是「拼一串 Chrome 开关」的活儿，但真正会
出问题的判断只有三个 —— 模式名认不认得、无头时该加哪几个开关、档案目录该放哪。
把这三件事摘成纯函数，才能在没有 Edge 的机器上钉住行为（见 ``tests/test_browser_mode.py``）。

真实约束（实测出来的，不是抄文档）：

* ``--headless=new`` 才保得住扩展与 ``--user-data-dir``；老的 ``--headless``
  在 Edge 159 上会退化到旧内核，页面的 ``localStorage`` 与录音 API 都会缺。
* 无头下必须显式给 ``--window-size``：不给时视口是 800x600，U校园的目录树
  是响应式三栏，窄视口会折成单栏，选择器仍然命中但滚动量大三倍。
* 录音题依赖 ``--use-fake-ui-for-media-stream``（自动允许麦克风）与
  ``--autoplay-policy=no-user-gesture-required``（脚本触发的播放不被拦）。
  无头不会自己加这两条，所以模式函数只追加模式相关开关，通用开关仍由调用方加。
* 持久化档案（``UNIPUS_PROFILE_DIR``）解决「每次启动都要重新登录」：默认每次
  ``mkdtemp`` 一个一次性档案，登录态随进程消失。给了固定目录就复用它 ——
  但同一个档案不能被两个进程同时打开（Edge 会报 ``user data directory is
  already in use``），所以只复用、不并发。
"""
from __future__ import annotations

from typing import Iterable, List, Optional, Sequence

#: 有窗口（默认）：与上游行为完全一致。
MODE_WINDOWED = "windowed"
#: 无头：看不见窗口，但页面逻辑（DOM / 录音 / WebAudio）照旧。
MODE_HEADLESS = "headless"

MODES = (MODE_WINDOWED, MODE_HEADLESS)

_ALIASES = {
    "": MODE_WINDOWED,
    "gui": MODE_WINDOWED,
    "show": MODE_WINDOWED,
    "visible": MODE_WINDOWED,
    "有窗口": MODE_WINDOWED,
    "窗口": MODE_WINDOWED,
    "headless": MODE_HEADLESS,
    "hidden": MODE_HEADLESS,
    "silent": MODE_HEADLESS,
    "无头": MODE_HEADLESS,
    "后台": MODE_HEADLESS,
}

#: 无头模式追加的开关。``--headless=new`` 放第一位，便于日志里一眼认出。
HEADLESS_ARGS: Sequence[str] = (
    "--headless=new",
    "--window-size=1600,1000",
    "--hide-scrollbars",
    "--mute-audio",
    "--disable-gpu",
)

#: 无头时必须保留的开关（防止调用方顺手「优化」掉）。
HEADLESS_REQUIRED = ("--headless=new", "--window-size=1600,1000")


def parse_mode(value: Optional[str], *, default: str = MODE_WINDOWED) -> str:
    """把配置值 / 环境变量归一成 ``MODES`` 里的一个。

    认不出就回 ``default``（默认有窗口）——**不猜**，也不因为写了错别字就
    悄悄跑无头：无头下用户看不见登录页，会以为程序没启动。
    """
    text = str(value or "").strip().lower()
    if text in MODES:
        return text
    alias = _ALIASES.get(text)
    if alias:
        return alias
    return default if default in MODES else MODE_WINDOWED


def is_headless(mode: str) -> bool:
    return parse_mode(mode) == MODE_HEADLESS


def extra_args(mode: Optional[str], *, existing: Iterable[str] = ()) -> List[str]:
    """返回该模式要追加的开关（已经存在的跳过，保持顺序稳定）。"""
    mode = parse_mode(mode)
    if mode != MODE_HEADLESS:
        return []
    have = {str(x).strip() for x in existing or ()}
    return [arg for arg in HEADLESS_ARGS if arg not in have]


def missing_required(mode: Optional[str], args: Iterable[str]) -> List[str]:
    """无头模式下缺了必须的开关时返回缺的那几个（给自检用）。"""
    if parse_mode(mode) != MODE_HEADLESS:
        return []
    have = {str(x).strip() for x in args or ()}
    return [arg for arg in HEADLESS_REQUIRED if arg not in have]


def profile_dir(override: Optional[str]) -> str:
    """持久化档案目录：``override`` 是空串就回空串（调用方照旧用一次性目录）。

    这里只做「去空白 + 去引号」这种机械处理；能不能写、是否被占用由调用方
    在 ``mkdtemp`` / 启动失败时判定 —— 纯函数不该碰文件系统。
    """
    text = str(override or "").strip().strip('"').strip("'")
    return text


def describe(mode: Optional[str], profile: Optional[str] = None) -> str:
    """一句话说明当前模式（写进日志，用户能核对）。"""
    mode = parse_mode(mode)
    if mode == MODE_HEADLESS:
        tail = f"，档案 {profile}" if profile else "，档案一次性"
        return f"无头模式（不显示浏览器窗口{tail}）"
    tail = f"，档案复用 {profile}" if profile else "，档案一次性"
    return f"有窗口模式{tail}"
