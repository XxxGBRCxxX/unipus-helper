"""完成度与耗时推断。

刷课最容易被问到的两个问题是「还剩多少」和「还要多久」。两者都能从
「已经处理到第几项、这一项结果如何、每项花了多久」推出来，不必去猜平台的
进度条。本模块只做这件事：把逐项结果喂进来，回一行能直接念给用户的话。

设计上的三条取舍：

* 失败项不算完成（``error``/``stopped`` 留在未完成里），否则进度会虚高；
* 预计剩余时间只用最近若干项的真实耗时，不拿全程平均——开头几项通常含
  登录、首屏加载，会把后面的估计拉长；
* 说「算不出来」就说算不出来，一项都还没跑完时宁可只报完成度，也不编一个
  剩余时间。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Sequence

__all__ = [
    "STATUS_DONE", "STATUS_ERROR", "STATUS_SKIPPED", "STATUS_STOPPED",
    "TERMINAL", "Sample", "Progress", "format_seconds", "percent_text",
]

STATUS_DONE = "done"
STATUS_ERROR = "error"
STATUS_SKIPPED = "skipped"
STATUS_STOPPED = "stopped"

#: 视为「这一项不用再管」的状态。跳过是平台已完成，算完成；出错和中断不算。
TERMINAL = (STATUS_DONE, STATUS_SKIPPED)

#: 估计剩余时间时只看最近这么多项的耗时。
RECENT_WINDOW = 10

#: 单项耗时低于这个秒数不采信（页面还没加载完就记一笔，会把估计压得太乐观）。
MIN_SAMPLE_SECONDS = 1.0

#: 单项耗时高于这个秒数单独标记：多半是卡住或人工介入过，不该代表平均速度。
OUTLIER_SECONDS = 900.0


def format_seconds(seconds: float) -> str:
    """把秒数说成人话：90 -> 「1 分 30 秒」，4000 -> 「1 小时 6 分」。"""
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return "算不出来"
    if value != value or value < 0:  # NaN / 负数
        return "算不出来"
    total = int(round(value))
    if total < 60:
        return f"{total} 秒"
    minutes, sec = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} 分 {sec} 秒" if sec else f"{minutes} 分"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes} 分" if minutes else f"{hours} 小时"


def percent_text(done: int, total: int) -> str:
    """完成百分比，保留一位小数；分母为 0 时返回「—」。"""
    if total <= 0:
        return "—"
    pct = max(0.0, min(100.0, done * 100.0 / total))
    text = f"{pct:.1f}"
    if text.endswith(".0"):
        text = text[:-2]
    return text + "%"


@dataclass
class Sample:
    """一项任务的耗时样本。"""

    index: int
    status: str
    seconds: float

    @property
    def usable(self) -> bool:
        return (
            self.status in TERMINAL
            and MIN_SAMPLE_SECONDS <= self.seconds < OUTLIER_SECONDS
        )


@dataclass
class Progress:
    """逐项喂结果，随时能问「完成度多少、还要多久」。"""

    total: int
    samples: List[Sample] = field(default_factory=list)
    started_at: Optional[float] = None
    last_at: Optional[float] = None

    def __post_init__(self) -> None:
        self.total = max(0, int(self.total or 0))

    # -- 记录 ---------------------------------------------------------

    def observe(self, index: int, status: str, at: Optional[float] = None) -> Sample:
        """记一项结果。``index`` 从 1 开始；同一项重复记以最后一次为准。"""
        now = time.monotonic() if at is None else float(at)
        if self.started_at is None:
            self.started_at = now
        previous = self.last_at if self.last_at is not None else self.started_at
        seconds = max(0.0, now - previous)
        self.last_at = now
        sample = Sample(index=int(index), status=str(status or ""), seconds=seconds)
        for i, old in enumerate(self.samples):
            if old.index == sample.index:
                self.samples[i] = sample
                break
        else:
            self.samples.append(sample)
        self.samples.sort(key=lambda s: s.index)
        return sample

    def extend(self, items: Iterable[Sequence]) -> None:
        """批量喂 ``(index, status[, at])``。"""
        for item in items:
            index, status = item[0], item[1]
            at = item[2] if len(item) > 2 else None
            self.observe(index, status, at)

    # -- 统计 ---------------------------------------------------------

    @property
    def finished(self) -> int:
        return sum(1 for s in self.samples if s.status in TERMINAL)

    @property
    def failed(self) -> int:
        return sum(1 for s in self.samples if s.status in (STATUS_ERROR, STATUS_STOPPED))

    @property
    def remaining(self) -> int:
        return max(0, self.total - self.finished)

    def recent_seconds(self, window: int = RECENT_WINDOW) -> Optional[float]:
        """最近若干可采信样本的平均耗时；没有样本时回 None。"""
        usable = [s.seconds for s in self.samples if s.usable][-max(1, int(window)):]
        if not usable:
            return None
        return sum(usable) / len(usable)

    def eta(self, window: int = RECENT_WINDOW) -> Optional[float]:
        """预计剩余秒数；一项样本都没有（或剩余为 0）时回 None。"""
        if self.remaining <= 0:
            return 0.0
        average = self.recent_seconds(window)
        if average is None:
            return None
        return average * self.remaining

    def elapsed(self) -> Optional[float]:
        if self.started_at is None or self.last_at is None:
            return None
        return max(0.0, self.last_at - self.started_at)

    # -- 输出 ---------------------------------------------------------

    def line(self, label: str = "完成度") -> str:
        """一行给日志/状态栏用的话。"""
        head = f"{label} {self.finished}/{self.total}（{percent_text(self.finished, self.total)}）"
        parts = [head]
        if self.failed:
            parts.append(f"失败/中断 {self.failed} 项")
        eta = self.eta()
        if eta is None:
            if self.remaining:
                if self.finished:
                    parts.append("剩余时间暂不给（最近几项都不到 1 秒，估出来也是假的）")
                else:
                    parts.append("剩余时间还估不出来（这一轮还没跑完第一项）")
        elif eta <= 0:
            parts.append("这一批处理完了")
        else:
            average = self.recent_seconds() or 0.0
            parts.append(f"按最近每项 {format_seconds(average)} 估，还需约 {format_seconds(eta)}")
        return "，".join(parts)

    def summary(self) -> dict:
        return {
            "total": self.total,
            "finished": self.finished,
            "failed": self.failed,
            "remaining": self.remaining,
            "percent": None if self.total <= 0 else round(self.finished * 100.0 / self.total, 1),
            "eta_seconds": self.eta(),
            "average_seconds": self.recent_seconds(),
            "elapsed_seconds": self.elapsed(),
        }
