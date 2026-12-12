"""提交节流器：把「平台限流窗口」建模成可测的纯逻辑。

U 校园的提交端点（``POST /course/api/v3/submit/{courseId}/{nodeId}``）在窗口
计数超限时回 ``600001``（短窗）或 ``600002``（更严），并且**这个判定与「间隔够不够长」
无关**：一分钟内连打三次就中。开源实现的常见做法是「每题之间随机睡 N 秒」
（``startwish/Uer`` 的 ``328 + index * timeout`` 毫秒、``dummerchen/Ucampus`` 的
``wtmin ~ wtmax`` 随机），能压低命中率，但压不住窗口计数。

本模块只做一件事：根据「上一次提交何时、结果如何」算出这一次该等多久，
以及「是不是该整轮停手了」。它不 sleep、不点按钮、不认识 selenium：

    pacer = SubmitPacer()
    pace = pacer.next_wait(kind="discussion")
    if pace.blocked:
        raise SystemExit(pace.reason)          # 连续限流两次 ⇒ 今天先到这
    time.sleep(pace.wait)
    ok = click_submit()
    verdict = read_platform_ack()              # "ok" / 600001 / 600002 / ...
    pacer.note_ack(verdict)

设计取舍（都有理由，改之前先读一遍）：

* **按题型给不同底盘间隔**：讨论板/写作/翻译要先渲染富文本、AIA 评分也慢，
  给 30s；纯选择/排序 20s；认不出的题型落到 22s（宁可慢一点）。
* **抖动只加不减**：真实等待 = 底盘 × (1 + uniform(0, jitter))，只在正方向抖。
  向下抖会把「刚好卡在窗口边界」的那一次推到窗口内，得不偿失。
* **限流冷却覆盖底盘**：命中 600001/600002 之后，下一次等待取 ``max(底盘, 冷却)``，
  而不是在底盘上叠加 —— 平台给的是「几分钟后再来」，不是「再多等几秒」。
* **每分钟硬上限**：``per_minute ``（默认 2）次。窗外最老的那一次决定还要等多久，
  这条优先级最高：它挡住的是「冷却结束之后连发三枪」这种最常见的作死方式。
* **连续限流上限**：``max_consecutive_rate_limits``（默认 2）。连续两次被限流说明
  这台机器/这个账号已被重点照顾，继续重试只会把账号送进更长的黑屋；返回
  ``blocked=True`` 让调用方整轮收工，并**如实说清原因**，不伪装成「网络问题」。
* **成功即清零**：``note_ack("ok")`` 把连续限流计数与冷却状态一起清掉。
* 时间一律来自注入的 ``clock``（默认 ``time.monotonic``），单测里换成假时钟。

文案约定：``reason`` 里的中文不是装饰，调用方会原样打印给用户看，所以每一句
都要说清「为什么等」与「等多久」。改文案会连带改掉测试断言 —— 这是有意的。
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass
from typing import Dict, Optional

#: 题型 → 底盘间隔（秒）。**2026-12-12 真账号实测回填**（Unit 6，真提交 9 次）：
#:
#: * 相邻两次「答案提交」间隔 **22.7s / 22.6s**（两次都是 fill 型，中间没有视频）；
#: * 空提交（``submitType=2`` 心跳）间隔 12.5 / 13.2 / 15.5 / 11.7s —— 它不落答案，
#:   不该拿它当题型底盘；116.9s 那次中间夹了一整条视频任务，也不代表题型间隔；
#: * 平台限流实测：92 秒内 7 连击**没触发**；随后约 50 秒打 16 次 → 先 ``600001``、
#:   继续打就升成 ``600002``（回包里 ``msg`` 是「您的操作过于频繁…」）。
#:
#: 取法 = 实测间隔 × 1.05（只往安全侧收一点，不用「看起来好看」的整数），
#: 没测到的题型沿用「宁慢勿快」的 22s / 30s。键优先用 ``model.KIND_*``；
#: 上游那套旧名字（discussion/choice/cloze…）留成别名，查表时两条都认。
KIND_INTERVALS: Dict[str, float] = {
    # model.KIND_*
    "single": 20.0,
    "multi": 20.0,
    "tf": 20.0,
    "dropdown": 20.0,
    "fill": 24.0,        # 实测 22.6s → 24
    "banked": 24.0,      # 同一类填空题，跟着 fill
    "sorting": 22.0,
    "pairs": 22.0,
    "short": 30.0,
    "speaking": 30.0,
    "record": 30.0,
    "unknown": 22.0,
    # 上游旧名别名
    "choice": 20.0,
    "multichoice": 20.0,
    "matching": 22.0,
    "cloze": 24.0,
    "discussion": 30.0,
    "writing": 30.0,
    "translation": 30.0,
    "oral": 30.0,
}

#: 默认底盘（题型认不出时用）。
DEFAULT_INTERVAL = 22.0

#: 平台限流码 → 建议冷却（秒）。
RATE_COOLDOWNS: Dict[int, float] = {600001: 90.0, 600002: 180.0}

#: 环境变量：置 1 时桥里的节流器进 dry-run（单测/离线自检用，绝不静默生效）。
DRY_RUN_ENV = "UNIPUS_PACER_DRY"

#: ``note_ack`` 认得的「成功」标记。
OK_MARKS = frozenset({"ok", "0", 0, "success", "done"})


@dataclass(frozen=True)
class Pace:
    """一次「现在能不能提交」的结论。

    ``wait`` 为 0 表示可以立刻提交；``blocked`` 为真时 ``wait`` 无意义
    （调用方应整轮停手），``reason`` 说明为什么。
    """

    wait: float
    reason: str
    blocked: bool = False

    def as_dict(self) -> Dict[str, object]:
        return {"wait": round(self.wait, 1), "reason": self.reason, "blocked": self.blocked}


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _code_of(ack: object) -> Optional[int]:
    """把各种回包形态归一成限流码（认不出回 None）。"""
    if ack is None:
        return None
    if isinstance(ack, bool):
        return None
    if isinstance(ack, int):
        return ack
    text = str(ack).strip()
    if not text:
        return None
    if text.isdigit():
        try:
            return int(text)
        except ValueError:
            return None
    # "rate_limited:600002" 这类带前缀的形态
    for part in text.replace(":", " ").replace("=", " ").split():
        if part.isdigit():
            return int(part)
    return None


class SubmitPacer:
    """按「上一次提交的时间与结果」决定下一次等多久。"""

    def __init__(
        self,
        *,
        intervals: Optional[Dict[str, float]] = None,
        default_interval: float = DEFAULT_INTERVAL,
        jitter: float = 0.25,
        per_minute: int = 2,
        cooldowns: Optional[Dict[int, float]] = None,
        max_consecutive_rate_limits: int = 2,
        rng: Optional[random.Random] = None,
        clock=None,
        dry_run: bool = False,
        tighten_after: int = 5,
        tighten_factor: float = 0.8,
        efficiency_floor: float = 12.0,
    ) -> None:
        self.intervals = dict(KIND_INTERVALS if intervals is None else intervals)
        self.default_interval = float(default_interval)
        self.jitter = _clamp(float(jitter), 0.0, 1.0)
        self.per_minute = max(1, int(per_minute))
        self.cooldowns = dict(RATE_COOLDOWNS if cooldowns is None else cooldowns)
        self.max_consecutive_rate_limits = max(1, int(max_consecutive_rate_limits))
        self._rng = rng or random.Random()
        self._clock = clock or time.monotonic
        #: dry_run=True 时一律不等（单测与离线自检用；由环境变量 UNIPUS_PACER_DRY=1 打开）。
        self.dry_run = bool(dry_run)
        if self.dry_run:
            self.intervals = {}
            self.default_interval = 0.0
            self.jitter = 0.0
            self.per_minute = 10 ** 6
        self.sends: list = []           # 最近若干次提交时刻（monotonic 秒）
        self.last_code: Optional[int] = None
        self.consecutive_rate_limits = 0
        self.total_sends = 0
        self.total_rate_limits = 0
        #: 连续 ``ok`` 到这个数以后开始收窄间隔（平台没意见就别每次干等 30 秒）。
        self.tighten_after = max(1, int(tighten_after))
        self.tighten_factor = _clamp(float(tighten_factor), 0.5, 1.0)
        self.efficiency_floor = max(0.0, float(efficiency_floor))
        self.success_streak = 0

    # ------------------------------------------------------------------ 查询
    def base_interval(self, kind: Optional[str] = None) -> float:
        if not kind:
            return self.default_interval
        return float(self.intervals.get(str(kind).strip().lower(), self.default_interval))

    def next_wait(self, kind: Optional[str] = None) -> Pace:
        """返回这一次提交前应该等多久（不 sleep）。"""
        if self.dry_run:
            return Pace(0.0, "dry-run：不节流")
        if self.consecutive_rate_limits >= self.max_consecutive_rate_limits:
            code = self.last_code if self.last_code is not None else 600002
            return Pace(
                0.0,
                f"连续 {self.consecutive_rate_limits} 次被平台限流（最近一次 code={code}），"
                f"这轮到此为止：再试只会让账号被关更久",
                blocked=True,
            )

        now = float(self._clock())
        base = self.base_interval(kind)
        if self.success_streak >= self.tighten_after:
            # 收窄但绝不比原来更慢：floor 只用来挡住「收得过头」
            base = min(base, max(self.efficiency_floor, base * self.tighten_factor))
        jittered = base * (1.0 + self._rng.uniform(0.0, self.jitter))

        wait = 0.0
        reasons = []

        # 1) 上一次被限流 ⇒ 冷却覆盖底盘
        if self.consecutive_rate_limits > 0 and self.last_code is not None:
            cooldown = float(self.cooldowns.get(self.last_code, 120.0))
            since = now - self.sends[-1] if self.sends else cooldown
            wait = max(wait, cooldown - since)
            reasons.append(f"上一次被限流（code={self.last_code}），冷却 {cooldown:.0f}s")

        # 2) 距离上一次提交的底盘间隔
        if self.sends:
            since_last = now - self.sends[-1]
            wait = max(wait, jittered - since_last)
            if wait > 0.05:
                tightened = self.success_streak >= self.tighten_after
                reasons.append(
                    f"{'题型 ' + str(kind) + ' 的' if kind else '默认'}间隔 {jittered:.1f}s"
                    + (f"（连续 {self.success_streak} 次通过，已收窄）" if tightened else ""))

        # 3) 每分钟硬上限（最老的那一次决定）
        window = [t for t in self.sends if now - t < 60.0]
        if len(window) >= self.per_minute:
            oldest = window[-self.per_minute]
            wait = max(wait, 60.0 - (now - oldest) + 0.5)
            reasons.append(f"每分钟最多 {self.per_minute} 次，窗口里已经 {len(window)} 次")

        wait = max(0.0, wait)
        if not reasons:
            return Pace(0.0, "可以提交")
        return Pace(wait, "；".join(reasons) + f" ⇒ 再等 {wait:.0f}s")

    # ------------------------------------------------------------------ 记录
    def note_sent(self) -> None:
        """记一次真的发了提交（调用方在点按钮之后、拿回包之前调用）。"""
        now = float(self._clock())
        self.sends.append(now)
        self.total_sends += 1
        # 只留最近 10 分钟，避免长跑时列表无限长
        cutoff = now - 600.0
        while self.sends and self.sends[0] < cutoff:
            self.sends.pop(0)

    def note_ack(self, ack: object) -> Optional[int]:
        """记平台回包。``ok`` 清零；限流码累加；其余按「未知」处理。

        返回归一出来的限流码（不是限流时回 None）。
        """
        text = str(ack).strip().lower() if ack is not None else ""
        if text in {str(m).lower() for m in OK_MARKS}:
            self.consecutive_rate_limits = 0
            self.last_code = None
            self.success_streak += 1
            return None
        code = _code_of(ack)
        if code in self.cooldowns:
            self.success_streak = 0
            self.consecutive_rate_limits += 1
            self.last_code = code
            self.total_rate_limits += 1
            return code
        # 其他非 0 码：不是限流，但也不算成功 —— 不清零连续计数，也不加一
        if code is not None:
            self.last_code = code
        return None

    # ------------------------------------------------------------------ 观察
    def stats(self) -> Dict[str, object]:
        return {
            "sends": self.total_sends,
            "rate_limits": self.total_rate_limits,
            "consecutive": self.consecutive_rate_limits,
            "success_streak": self.success_streak,
            "last_code": self.last_code,
        }

    def reset(self) -> None:
        self.sends.clear()
        self.last_code = None
        self.consecutive_rate_limits = 0
        self.total_sends = 0
        self.total_rate_limits = 0


__all__ = [
    "KIND_INTERVALS",
    "DEFAULT_INTERVAL",
    "RATE_COOLDOWNS",
    "OK_MARKS",
    "Pace",
    "SubmitPacer",
    "DRY_RUN_ENV",
]
