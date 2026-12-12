# -*- coding: utf-8 -*-
"""视频速通：不按实时播放，而是把 `currentTime` 按时间轴推着走一遍。

为什么可行（实测依据 `protocol/刷课软件实测流量-20261212.md` §3.2）：
平台播放器每隔一段就把**它自己算出来的** `playPoint` 整数数组走
`/ucourse_videotag` 报给服务端，服务端只回 `send kafka success!`、不做实时校验。
所以只要让播放器的 `currentTime` 沿时间轴推进（并保持 `playing`），
打点就会照常出，而实际耗时从「片长 / 倍速」降到「帧数 × 间隔」。

安全阀：
- 默认**关**（`config.json` 的 `video_seek_mode`），关着就完全走原来的实时播放；
- 一次推进不超过 `step` 秒、间隔不小于 `delay_ms`，避免一口气跳到底被播放器判成 seek；
- 结束时把 `currentTime` 落到 `duration - 0.3` 再等 `ended`，让页面自己走完收尾与提交；
- 任何异常都返回 `ok=False`，由调用方回退到实时播放。
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional

STEP = 1.0
DELAY_MS = 120

# 推进脚本：把 currentTime 一节一节顶上去，并保持播放状态。
_DRIVE_JS = r"""
const v = arguments[0];
const dur = Number(arguments[1]) || 0;
const step = Number(arguments[2]) || 1.0;
const delay = Number(arguments[3]) || 120;
const done = arguments[arguments.length - 1];
if (!v || !isFinite(dur) || dur <= 0) { done({ok: false, why: "no-video-or-duration"}); return; }
try { v.muted = true; } catch (e) {}
let t = 0;
let ticks = 0;
const advance = () => {
  try {
    if (!v.paused && Math.abs(v.currentTime - t) > step * 2.5) t = v.currentTime;
    t = Math.min(dur - 0.3, t + step);
    v.currentTime = t;
    if (v.paused) { try { v.play(); } catch (e) {} }
    ticks += 1;
    if (t >= dur - 0.35 || ticks > 100000) {
      done({ok: true, reached: Number(v.currentTime), ticks: ticks, duration: dur});
      return;
    }
    setTimeout(advance, delay);
  } catch (err) {
    done({ok: false, why: String(err)});
  }
};
advance();
"""


def steps_for(duration: float, step: float = STEP) -> int:
    """按步长算要推进多少步（纯逻辑，给单测与估算用）。"""
    if not duration or duration <= 0:
        return 0
    return max(1, int(math.ceil(float(duration) / float(step or STEP))))


def estimate_seconds(duration: float, step: float = STEP, delay_ms: int = DELAY_MS) -> float:
    """估算速通耗时（秒）：步数 × 间隔。"""
    return round(steps_for(duration, step) * (delay_ms / 1000.0), 2)


def plan(duration: float, *, step: float = STEP, delay_ms: int = DELAY_MS) -> Dict:
    """给界面/日志用的一份计划。"""
    return {
        "duration": float(duration or 0),
        "step": float(step),
        "delay_ms": int(delay_ms),
        "steps": steps_for(duration, step),
        "seconds": estimate_seconds(duration, step, delay_ms),
    }


def drive(driver, video, duration: float, *, step: float = STEP,
          delay_ms: int = DELAY_MS, timeout: Optional[float] = None) -> Dict:
    """在页面上推进 `currentTime`；返回 `{"ok": bool, ...}`，不抛异常。"""
    if driver is None or video is None:
        return {"ok": False, "why": "no-driver-or-video"}
    if not duration or duration <= 0:
        return {"ok": False, "why": "no-duration"}
    plan_ = plan(duration, step=step, delay_ms=delay_ms)
    budget = timeout if timeout is not None else plan_["seconds"] * 3 + 60
    old = None
    try:                       # 记下原来的脚本超时（`driver.timeouts` 是对象，不是秒数）
        old = float(driver.timeouts.script)
    except Exception:
        old = None
    try:
        if old is not None:
            driver.set_script_timeout(budget)
        res = driver.execute_async_script(_DRIVE_JS, video, float(duration),
                                          float(step), int(delay_ms))
        if not isinstance(res, dict):
            return {"ok": False, "why": "bad-result", "raw": str(res)[:200]}
        res.setdefault("plan", plan_)
        return res
    except Exception as exc:  # noqa: BLE001 - 调用方据此回退
        return {"ok": False, "why": "%s: %s" % (type(exc).__name__, str(exc)[:120])}
    finally:
        if old is not None:
            try:
                driver.set_script_timeout(old)
            except Exception:
                pass


def describe(result: Dict) -> str:
    """一句人话（日志用）。"""
    if result.get("ok"):
        return "速通推进到 %.1f 秒（%s 步）" % (float(result.get("reached") or 0),
                                              result.get("ticks") or 0)
    return "速通不可用（%s），回退实时播放" % (result.get("why") or "unknown")
