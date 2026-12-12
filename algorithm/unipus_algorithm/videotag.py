# -*- coding: utf-8 -*-
"""视频打点：把「看完一个视频」做成**协议帧**，而不是真的播。

事实来源（2026-12-12 实测，刷课软件自己的流量，见
`protocol/刷课软件实测流量-20261212.md` §3.2）：

    → 40/ucourse_videotag,
    ← 40/ucourse_videotag,{"sid":"1:<openId>:<md5>"}
    → 42/ucourse_videotag,0["msg_ucourse_videotag",{"appId":"1","msgType":"videotag",
          "eventList":[{"data":{"playPoint":[0,1,3,5,…],"openId":"<openId>",
                    "props":{"courseId":"<course>","taskId":"<node>"},
                    "src":"<cdn mp4>#duration=136.8&size=609985904&name=…"}}]}]
    ← 43/ucourse_videotag,0[{"code":0,"msg":"send kafka success!"}]

关键点：
- `playPoint` 是**客户端自己算的整数秒**，服务端当场只落 kafka、不校验；
- 总时长写在 `src` 的 `#duration=` 里（小数秒），所以要先把 duration 拼进 src；
- 官方客户端每帧 10 个点、点距 1–3 秒，覆盖率到整段 —— 本模块就按这个形状生成。

本模块**只做纯逻辑**（不联网、不起线程）：给 `duration` 出帧、拼 payload、拼 packet、
算覆盖率。发帧由调用方用页面的 WebSocket 干（见 `docs/` 里的接线说明）。
"""

from __future__ import annotations

import math
import random
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

NAMESPACE = "/ucourse_videotag"
EVENT_NAME = "msg_ucourse_videotag"
PER_FRAME = 10          # 实测：官方每帧 10 个点
POINT_GAP = (1, 3)      # 实测：点距 1–3 秒
MIN_COVERAGE = 0.95     # 低于这个覆盖率就别报「看完了」


# ---------------------------------------------------------------- 时长与 src

def duration_of(src: str) -> float:
    """从 `...#duration=136.800000&size=...&name=...` 里读时长；读不出回 0.0。

    也接受已经是纯数字的时长（调用方自己解析过的情况）。
    """
    if not src:
        return 0.0
    prefix = src.split("#", 1)
    if len(prefix) == 2:
        for part in prefix[1].replace("&", "&").split("&"):
            if part.startswith("duration="):
                try:
                    return max(0.0, float(part.split("=", 1)[1]))
                except ValueError:
                    return 0.0
    return 0.0


def source_field(url: str, duration: float, size: int = 0, name: str = "") -> str:
    """把时长、大小、文件名拼回 src 的 `#` 段（平台按它认时长）。"""
    base = url.split("#", 1)[0]
    if not duration or duration <= 0:
        return base
    frag = "duration=%f" % float(duration)
    if size:
        frag += "&size=%d" % int(size)
    if name:
        frag += "&name=" + name
    return base + "#" + frag


# ---------------------------------------------------------------- 出帧

def plan_points(duration: float, *, rng: Optional[random.Random] = None,
                per_frame: int = PER_FRAME, gap: Tuple[int, int] = POINT_GAP,
                start: float = 0.0) -> List[List[int]]:
    """把 `[start, duration)` 切成若干帧的整数秒点，点距在 `gap` 内随机。

    返回 `[[0,1,3,…],[21,24,…],…]`；最后一帧可能不足 `per_frame` 个点，
    但一定包含 `ceil(duration)-1`（覆盖到片尾，否则覆盖率对不上）。
    """
    total = int(math.ceil(float(duration or 0)))
    if total <= 0:
        return []
    start_i = max(0, min(int(start), total - 1))
    rnd = rng or random.Random()
    points: List[int] = []
    t = start_i
    while t < total:
        points.append(t)
        t += rnd.randint(gap[0], gap[1])
    if points[-1] != total - 1:
        points.append(total - 1)
    frames: List[List[int]] = []
    step = max(1, int(per_frame))
    for i in range(0, len(points), step):
        frames.append(points[i:i + step])
    return frames


def frames_for(duration: float, *, rng: Optional[random.Random] = None,
               per_frame: int = PER_FRAME, gap: Tuple[int, int] = POINT_GAP,
               start: float = 0.0) -> List[List[int]]:
    """`plan_points` 的别名（名字更直白，给调用方用）。"""
    return plan_points(duration, rng=rng, per_frame=per_frame, gap=gap, start=start)


# ---------------------------------------------------------------- payload / packet

def event(open_id: str, course_id: str, task_id: str, src: str,
          points: Sequence[int], *, app_id: str = "1") -> Dict:
    """一帧的 payload（与实测键序一致）。"""
    return {
        "appId": app_id,
        "msgType": "videotag",
        "eventList": [{
            "data": {
                "playPoint": [int(p) for p in points],
                "openId": open_id,
                "props": {"courseId": course_id, "taskId": task_id},
                "src": src,
            }
        }],
    }


def packet(index: int, payload: Dict) -> str:
    """Socket.IO v4 事件包：`42<ns>,<ackId>[<event>,<payload>]`。"""
    import json
    return "42%s,%d%s" % (NAMESPACE, int(index), json.dumps([EVENT_NAME, payload],
                                                           ensure_ascii=False,
                                                           separators=(",", ":")))


def handshake() -> str:
    """namespace 握手帧（实测连上后先发这一条）。"""
    return "40%s," % NAMESPACE


def parse_sid(frame: str) -> str:
    """从 `40/ucourse_videotag,{"sid":"1:…:…"}` 里取 sid；取不到回空串。"""
    import json
    if not frame or not frame.startswith("40"):
        return ""
    payload = frame.split(",", 1)[1] if "," in frame else ""
    try:
        obj = json.loads(payload)
    except ValueError:
        return ""
    if isinstance(obj, dict):
        return str(obj.get("sid") or "")
    return ""


def ack_ok(frame: str) -> bool:
    """`43/ucourse_videotag,<id>[{"code":0,"msg":"send kafka success!"}]` ⇒ True。"""
    import json
    if not frame or not frame.startswith(("43", "44")):
        return False
    try:
        body = frame.split(",", 1)[1]
        body = body[body.index("["):]
        arr = json.loads(body)
    except (ValueError, IndexError):
        return False
    return bool(arr) and isinstance(arr[0], dict) and arr[0].get("code") == 0


# ---------------------------------------------------------------- 覆盖率与自检

def coverage(points: Iterable[int], duration: float, *, gap: int = POINT_GAP[1]) -> float:
    """点集的**区间覆盖率**：[p, p+gap) 取并集 ÷ 时长。

    为什么不是「每秒一个点」：实测官方 182 秒只报 11 帧、点距 1–3 秒，
    服务端认的是「从 0 到片尾都在推进」，不是逐秒稠密。所以这里按
    「每个点覆盖自身往后 `gap` 秒」算，点数够、点距不超 `gap` 就是 1.0。
    """
    total = int(math.ceil(float(duration or 0)))
    if total <= 0:
        return 0.0
    step = max(1, int(gap))
    marks = sorted({int(p) for p in points if 0 <= int(p) < total})
    if not marks:
        return 0.0
    covered = 0
    for i, p in enumerate(marks):
        end = min(total, p + step)
        start = max(p, marks[i - 1] + step if i else 0)
        if end > start:
            covered += end - start
    return round(min(1.0, covered / float(total)), 4)


def verify(frames: Sequence[Sequence[int]], duration: float,
           *, min_coverage: float = MIN_COVERAGE,
           max_point: Optional[int] = None) -> Tuple[bool, str]:
    """自检：覆盖率够、点不越界、单调不减、每帧非空。"""
    if not frames:
        return False, "没有任何帧"
    flat = [int(p) for f in frames for p in f]
    if any(int(p) < 0 for p in flat):
        return False, "有点是负数"
    limit = int(max_point) if max_point is not None else int(math.ceil(duration or 0)) - 1
    if any(int(p) > limit for p in flat):
        return False, "有点超过片尾（%d）" % limit
    for f in frames:
        if not f:
            return False, "有空帧"
    if any(b < a for a, b in zip(flat, flat[1:])):
        return False, "点不是单调不减（服务端批处理可能判成回放）"
    cov = coverage(flat, duration)
    if cov < min_coverage:
        return False, "覆盖率只有 %.2f（要求 %.2f）" % (cov, min_coverage)
    return True, "覆盖率 %.2f" % cov


def plan(duration: float, *, rng: Optional[random.Random] = None,
         per_frame: int = PER_FRAME) -> Dict:
    """一站式：出帧 + 自检，返回 `{"frames":…, "coverage":…, "ok":…, "note":…}`。"""
    frames = frames_for(duration, rng=rng, per_frame=per_frame)
    ok, note = verify(frames, duration)
    flat = [p for f in frames for p in f]
    return {"frames": frames, "coverage": coverage(flat, duration), "ok": ok, "note": note}


def pacing_seconds(frames: Sequence[Sequence[int]], per_point: float = 1.0) -> float:
    """按「一个点算 per_point 秒」估要花多久把帧发完（用于节流估算）。"""
    n = sum(len(f) for f in frames)
    return round(n * float(per_point), 1)
