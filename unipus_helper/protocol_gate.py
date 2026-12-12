"""协议层任务闸门：先问平台「这一行到底完成没有、是不是真锁着」，再决定要不要开页面。

为什么需要这一层
----------------
界面上的行状态文本有三个坑：

1. `已锁定 / 加载中… / loading / locked` 既是「真的被前置任务锁住」，也是**占位符** ——
   任务树还没加载完时平台就先把这几个字画上去（`course_catalog.VISIBLE_STATUS_PENDING_JS`
   里 `isPlaceholderStatus` 认的就是这几个）。把它们当成真锁，会把整门课判成"全部未解锁"。
2. 行文本是给人看的（`未开始 / 进行中 / 已完成 / 已通过`），各版本还会换词。
3. 刷新有延迟：刚做完的任务，行文本可能仍写「进行中」，但 `unitTaskSituation` 的
   `finishProgress` 已经是 100。

所以口径分两层：
- **权威层** = `unitTaskSituation` 的任务树（`finishProgress` / `score` / `scoreTaskFlag`），协议直读；
- **界面层** = 行文本，只用来给人看与兜底，**不作为判锁依据**。

本模块只做纯逻辑：不碰 selenium，不读网络，输入是已经取回来的树/行，输出是每个任务该
「跳过（平台已完成）」「去做」还是「暂缓（等前置）」以及给用户看的一句话。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence

# 平台会把这些文本当"还没加载好"的占位符（与 course_catalog.VISIBLE_STATUS_PENDING_JS 同源）
PLACEHOLDER_STATUSES = ("已锁定", "锁定", "加载中", "loading", "locked", "…", "...")
DONE_WORDS = ("已完成", "已通过", "完成", "通过", "done", "finished", "completed", "passed")
DOING_WORDS = ("进行中", "学习中", "doing", "in progress", "inprogress", "learning")
TODO_WORDS = ("未开始", "未完成", "待学习", "todo", "not started", "unstarted")
# 「已锁定」单独一支：它是占位符，也可能是真锁；本模块一律不据此判锁。
LOCKED_WORDS = ("已锁定", "locked")


def _norm(text: object) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def classify_status(text: object) -> str:
    """把行状态/叶子状态文本归类。

    返回值：`done` / `doing` / `todo` / `placeholder` / `unknown`。

    **`已锁定` 一律归 `placeholder`**，不归 `locked` —— 判锁必须走协议层或点开验证。
    """
    raw = _norm(text)
    if not raw:
        return "placeholder"
    for word in PLACEHOLDER_STATUSES:
        if raw == word.casefold() or raw.startswith(word.casefold()):
            return "placeholder"
    for word in DONE_WORDS:
        if word.casefold() in raw:
            return "done"
    for word in DOING_WORDS:
        if word.casefold() in raw:
            return "doing"
    for word in TODO_WORDS:
        if word.casefold() in raw:
            return "todo"
    return "unknown"


def progress_of(node: object) -> Optional[int]:
    """从叶子/聚合节点取 finishProgress（0~100 的整数），取不到回 None。"""
    if not isinstance(node, dict):
        return None
    for key in ("finishProgress", "progress", "percent", "rate"):
        value = node.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            return max(0, min(100, int(round(value))))
    return None


def leaf_progress(leaves: Iterable[object]) -> Optional[int]:
    """一组叶子的整体进度：全部 100 才算 100；有一个能读到数就取平均；全读不到回 None。"""
    values: List[int] = []
    for leaf in leaves or ():
        value = progress_of(leaf)
        if value is not None:
            values.append(value)
    if not values:
        return None
    if all(v >= 100 for v in values):
        return 100
    return max(0, min(99, int(round(sum(values) / len(values)))))


@dataclass
class GateDecision:
    """一个任务该怎么做。"""

    key: str
    action: str                      # done / process / defer / unknown
    reason: str = ""                 # 给用户看的一句话
    progress: Optional[int] = None   # 协议层读到的进度
    status: str = ""                 # 界面行状态归类

    @property
    def skipped(self) -> bool:
        return self.action in ("done", "defer")


def decide(key: str, *, progress: Optional[int], row_status: object = "",
           strict_done: bool = True) -> GateDecision:
    """单个任务的判定。

    优先级：协议层进度 → 界面行状态 → 未知。

    - 进度 100 → `done`（平台已经记完成，开页面纯属浪费）。
    - 进度 0 < p < 100 → `process`（还有没做完的叶子，继续做）。
    - 进度 0 → `process`（没做过）。
    - 进度读不到、行状态说完成 → `done`（无叶子映射的行，靠行状态兜底）。
    - 进度读不到、行状态是占位符/未知 → `process`（**不许**因为「已锁定」就不做）。
    """
    status = classify_status(row_status)
    if progress is not None:
        if progress >= 100:
            return GateDecision(key, "done", "平台进度 100%，跳过", progress, status)
        if progress > 0:
            return GateDecision(key, "process", f"平台进度 {progress}%，继续补齐", progress, status)
        return GateDecision(key, "process", "平台进度 0%，开始学习", progress, status)
    if strict_done and status == "done":
        return GateDecision(key, "done", "平台行状态已完成，跳过", None, status)
    if status == "placeholder":
        return GateDecision(key, "process", "行状态是占位符（可能是「已锁定」假象），照常尝试", None, status)
    return GateDecision(key, "process", "平台未给进度，照常处理", None, status)


def resolve_lock(attempts: int, last_status: object, progress: Optional[int]) -> str:
    """点开失败之后才判锁：返回 `locked` / `retry` / `give_up`。

    规则：先点一次不算锁（占位符居多）；第二次仍失败、且行状态确实是锁定/未知、
    且协议进度不是 100，才判 `locked`。连续三次失败直接 `give_up`，别把整门课拖死。
    """
    if progress is not None and progress >= 100:
        return "give_up"
    status = classify_status(last_status)
    if attempts <= 1:
        return "retry"
    if attempts == 2 and status in ("placeholder", "unknown", "todo"):
        return "locked"
    if attempts >= 3:
        return "give_up"
    return "retry"


def blocker_of(rows: Sequence[Dict], *, unit_id: str = "", section: str = "") -> Optional[Dict]:
    """在一串按顺序排好的行里找「第一个没完成」的那行 —— 它就是后面被锁的元凶。"""
    for row in rows or ():
        if unit_id and str(row.get("unit_id") or "") != str(unit_id):
            continue
        if section and str(row.get("section") or "") != str(section):
            continue
        status = classify_status(row.get("status"))
        progress = progress_of(row)
        if status == "done" or (progress is not None and progress >= 100):
            continue
        if status in ("placeholder", "unknown", "todo", "doing") or progress is not None:
            return row
    return None


def describe_blocker(blocker: Optional[Dict]) -> str:
    """把阻塞行说成人话；没有阻塞行时给一句「前置都做完了，可能是平台延迟」。"""
    if not blocker:
        return "同分节的前置任务都已完成，仍被锁多半是平台状态延迟，稍后重试或手动刷新目录"
    name = str(blocker.get("name") or blocker.get("title") or "（未命名任务）")
    section = str(blocker.get("section") or "")
    where = f"{section} / " if section else ""
    return f"先完成前置任务：{where}{name}"


@dataclass
class PlanReport:
    """一次预检的结果汇总，给界面/控制台一句话。"""

    total: int = 0
    done: int = 0
    process: List[str] = field(default_factory=list)
    deferred: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = [f"预检 {self.total} 项：平台已完成 {self.done} 项（跳过）、待处理 {len(self.process)} 项"]
        if self.deferred:
            parts.append(f"暂缓 {len(self.deferred)} 项（前置未完成）")
        return "；".join(parts)


def plan(tabs: Sequence[Dict], progress_by_key: Dict[object, Optional[int]],
         row_status_by_key: Optional[Dict[object, object]] = None) -> List[GateDecision]:
    """批量预检：每个 tab 给一条判定。

    `tabs` 的 key 口径与上游一致：`tab['_gate_key']`（调用方用 `task_key(unit, section, name)` 生成）。
    """
    statuses = row_status_by_key or {}
    out: List[GateDecision] = []
    for tab in tabs or ():
        key = tab.get("_gate_key")
        if key is None or key == "":
            continue
        decision = decide(key, progress=progress_by_key.get(key),
                          row_status=statuses.get(key, ""))
        tab["_gate_action"] = decision.action
        tab["_gate_reason"] = decision.reason
        if decision.action == "done":
            tab["_gate_done"] = True
        out.append(decision)
    return out


def build_report(decisions: Sequence[GateDecision]) -> PlanReport:
    report = PlanReport(total=len(decisions))
    for item in decisions:
        if item.action == "done":
            report.done += 1
        elif item.action == "defer":
            report.deferred.append(item.key)
        elif item.action == "process":
            report.process.append(item.key)
    return report
