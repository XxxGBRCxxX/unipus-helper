"""课时时长分配（schedule）——把"总刷课时长"摊到每个课时节点上。

上游 UnipusAIAutoPlayer 的做法是 `perStepTime = 总分钟 * 60 / jobs.length`：
按目录条数平均分，每条停同样久。它有三个硬伤：

1. 视频时长已知的节点要真播完，平均分常常不够 → 视频没播完就跳走，学时白刷；
2. 阅读类节点被拖到和视频一样久 → 白等；
3. 总时长比"所有节点下限之和"还短时，算法照样平均分，谁也看不出无解。

本模块换一套分法：**先满足每个节点的下限（min_seconds），余量再按 kind_weight * weight
用最大余数法整秒摊掉**，并把"够不够""缺口多少""为什么这么分"写进 notes / describe。

几个约定，看代码前先知道：

* 这里的"媒体类"指 kind 为 video / audio 的课时节点（它们的下限就是视频的真实时长）；
  与 model.MEDIA_KINDS（口语 / 录音**题型**）不是一回事，别混。
* `SchedulePlan.total_seconds` 一律等于**各槽位之和**（self-consistent 的单一真相），
  可行时它就等于你给的总时长；不可行时它等于 Σ下限。请求值可由 `total_seconds - deficit` 复原。
* 全模块纯函数：不改传进来的 nodes，不做 I/O，随机只用传入的 rng（同种子可复现）。
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

try:  # 正常情况：作为 unipus_algorithm 包的一部分被导入
    from .model import NodeTask
except ImportError:  # pragma: no cover - 兜底：包内相对导入失败时按顶层包名再试一次
    from unipus_algorithm.model import NodeTask  # type: ignore[no-redef]

__all__ = [
    "KIND_LABELS",
    "KIND_WEIGHTS",
    "SchedulePlan",
    "Slot",
    "allocate",
    "describe",
    "humanize",
    "kind_weight",
    "plan_order",
]


# ---------------------------------------------------------------- 题型与权重
KIND_VIDEO = "video"
KIND_AUDIO = "audio"
KIND_READING = "reading"
KIND_QUIZ = "quiz"
KIND_DISCUSSION = "discussion"
KIND_UNKNOWN = "unknown"

KIND_LABELS: Dict[str, str] = {
    KIND_VIDEO: "视频",
    KIND_AUDIO: "音频",
    KIND_READING: "阅读",
    KIND_QUIZ: "测验",
    KIND_DISCUSSION: "讨论",
    KIND_UNKNOWN: "未知",
}

# 权重 = "在这个节点上多停 1 秒值多少"，视频作基准 1.0。
#   视频 1.0    基准。它的下限已经是硬时长（要真播完），余量再给它最划算——学时按观看时长算。
#   音频 1.1    比视频更费神：音频页常要求保持前台，切走容易被暂停或不计时，所以略高于视频。
#   阅读 0.55   以浏览为主，多停的收益最低；但不给 0，否则界面上的节奏会突兀得可疑。
#   测验 0.9    要逐题作答，停留有实际价值，略低于视频（不用等播放完）。
#   讨论 0.5    发一条回复就够，多停几乎无收益。
#   未知 0.8    认不出的题型按略低于视频算：宁可多留一点，也别让平台判定"没学"。
KIND_WEIGHTS: Dict[str, float] = {
    KIND_VIDEO: 1.0,
    KIND_AUDIO: 1.1,
    KIND_READING: 0.55,
    KIND_QUIZ: 0.9,
    KIND_DISCUSSION: 0.5,
    KIND_UNKNOWN: 0.8,
}

# 汇报时的固定顺序：媒体在前（它们的下限是硬约束），其余按"越轻越靠后"。
_KIND_ORDER: Tuple[str, ...] = (
    KIND_VIDEO,
    KIND_AUDIO,
    KIND_READING,
    KIND_QUIZ,
    KIND_DISCUSSION,
    KIND_UNKNOWN,
)

_EPS = 1e-9          # 浮点容差：秒级分配最多到微秒，1e-9 足够区分"差一点点"与"相等"
_GAP_TOL = 1e-7      # min_gap 迭代的收敛门槛：比 _EPS 宽一点，免得无限逼近
_GAP_ROUNDS = 1000   # 压差迭代上限：每次把差值减半，20 轮就到 1e-6，1000 轮纯属保险


# ---------------------------------------------------------------- 数据结构
@dataclass
class Slot:
    """一个节点最终要停留多久，以及"凭什么"这么定（给日志看）。"""

    node: str
    seconds: float
    reason: str


@dataclass
class SchedulePlan:
    """整份时长计划。`order` 是建议执行顺序，元素是 `slots` 的下标。"""

    slots: List[Slot] = field(default_factory=list)
    total_seconds: float = 0.0
    feasible: bool = True
    deficit: float = 0.0
    order: List[int] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)


@dataclass
class _Item:
    """内部用：把 NodeTask 抽成"只管分配"的几个字段，顺便挡住脏数据。

    share 已经是最终参与分配的权重（= kind_weight * node.weight，或者外部显式给的
    weights），这样 collect 之后不用再判断"这次该不该乘 kind_weight"。
    """

    node: str
    kind: str
    min_seconds: float
    share: float
    order: int
    locked: bool
    first: int          # 在原输入里的位置，用于稳定排序与 weights 映射


# ---------------------------------------------------------------- 小工具
def _field(obj: Any, name: str, default: Any = None) -> Any:
    """同时支持 dataclass（NodeTask）与 dict 的取值；缺字段回 default，绝不抛 KeyError。"""
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _kind_of(obj: Any) -> str:
    raw = _field(obj, "kind", "") or ""
    return str(raw).strip().lower() or KIND_UNKNOWN


def _order_of(obj: Any) -> int:
    raw = _field(obj, "order", 0)
    try:
        return int(raw or 0)
    except (TypeError, ValueError):
        return 0


def _num(value: float, digits: int = 1) -> str:
    """给人看的秒数：整数就不带小数点（3600 而不是 3600.0），其余留一位小数。"""
    number = float(value)
    if abs(number - round(number)) < 1e-9:
        return str(int(round(number)))
    text = f"{number:.{digits}f}".rstrip("0").rstrip(".")
    return text or "0"


def _clock(seconds: float) -> str:
    """秒 -> "6:12"（分:秒）。用于 reason 里的媒体下限，比裸秒数好读。"""
    total = int(round(max(0.0, float(seconds))))
    return f"{total // 60}:{total % 60:02d}"


def _pct(ratio: float) -> str:
    """0.12 -> "12%"。"""
    return f"{ratio * 100:g}%"


def _generator(rng: Any) -> Any:
    """把 rng 归一成"能调 uniform 的东西"：None 用全局 random，int 当种子，其余原样用。"""
    if rng is None:
        return random
    if isinstance(rng, int) and not isinstance(rng, bool):
        return random.Random(rng)
    return rng


def _check_total(value: Any) -> float:
    try:
        total = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"总时长必须是数值：{value!r}")
    if not math.isfinite(total):
        raise ValueError("总时长必须是有限的数值")
    if total < 0.0:
        raise ValueError(f"总时长不能是负数：{total!r}")
    return total


def _check_jitter(value: Any) -> float:
    try:
        ratio = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"抖动比例必须是数值：{value!r}")
    if not math.isfinite(ratio) or ratio < 0.0 or ratio > 1.0:
        raise ValueError("抖动比例必须落在 0 到 1 之间（0 表示不抖动；±100% 已经是上限）")
    return ratio


def _check_gap(value: Any) -> float:
    try:
        gap = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"min_gap 必须是数值：{value!r}")
    if not math.isfinite(gap) or gap < 0.0:
        raise ValueError("min_gap 不能是负数")
    return gap


def _min_seconds(obj: Any) -> float:
    """节点的时间下限：优先用 model.NodeTask.min_seconds，没有就 max(duration, required)。

    负数一律 ValueError（宁可当场炸，也别把负数摊进计划里）。
    """
    node_id = str(_field(obj, "node", "") or "")
    for name in ("duration", "required"):
        raw = _field(obj, name, None)
        if raw is None:
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            raise ValueError(f"节点「{node_id}」的 {name} 必须是数值：{raw!r}")
        if not math.isfinite(value) or value < 0.0:
            raise ValueError(f"节点「{node_id}」的 {name} 不能是负数：{raw!r}")

    prop = _field(obj, "min_seconds", None)
    if prop is not None:
        try:
            value = float(prop)
        except (TypeError, ValueError):
            value = None
        if value is not None and math.isfinite(value) and value >= 0.0:
            return value
    duration = float(_field(obj, "duration", 0) or 0.0)
    required = float(_field(obj, "required", 0.0) or 0.0)
    return max(duration, required)


def _weight_of(obj: Any) -> float:
    raw = _field(obj, "weight", 1.0)
    if raw is None:
        return 1.0
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"节点权重必须是数值：{raw!r}")
    if not math.isfinite(value) or value < 0.0:
        raise ValueError("节点权重不能是负数")
    return value


def _slot_reason(item: _Item, added: float, *, frac_slot: bool = False) -> str:
    """一句话说清这个槽位的时间是怎么来的：下限多少 + 余量加了多少。"""
    if item.min_seconds > 0.0:
        text = f"下限({KIND_LABELS.get(item.kind, item.kind)} {_clock(item.min_seconds)})"
        if added > _EPS:
            text = f"{text}，另按权重加 {_num(added)} 秒"
    elif added > _EPS:
        text = f"按权重分配 {_num(added)} 秒"
    else:
        text = "无下限，也没有余量可分"
    if frac_slot:
        text = f"{text}（零头补齐余量）"
    return text


def _kind_stats(items: Sequence[_Item]) -> Tuple[Dict[str, int], Dict[str, float]]:
    counts: Dict[str, int] = {}
    min_by_kind: Dict[str, float] = {}
    for item in items:
        kind = item.kind or KIND_UNKNOWN
        counts[kind] = counts.get(kind, 0) + 1
        min_by_kind[kind] = min_by_kind.get(kind, 0.0) + item.min_seconds
    return counts, min_by_kind


def _kind_line(counts: Dict[str, int], min_by_kind: Dict[str, float]) -> str:
    """例如 "视频 2 个（下限 720 秒）、阅读 6 个"。媒体类带上硬下限，其余只报个数。"""
    parts: List[str] = []
    for kind in _KIND_ORDER:
        count = counts.get(kind, 0)
        if not count:
            continue
        label = KIND_LABELS.get(kind, kind)
        if kind in (KIND_VIDEO, KIND_AUDIO):
            parts.append(f"{label} {count} 个（下限 {_num(min_by_kind.get(kind, 0.0))} 秒）")
        else:
            parts.append(f"{label} {count} 个")
    for kind in counts:
        if kind in _KIND_ORDER:
            continue
        parts.append(f"{KIND_LABELS.get(kind, kind)} {counts[kind]} 个")
    return "、".join(parts) if parts else "没有节点"


def _floor_line(min_by_kind: Dict[str, float], min_total: float) -> str:
    """不可行时那句"X 下限就要 N 秒"，describe 会挑出来放进括号里。"""
    video = min_by_kind.get(KIND_VIDEO, 0.0)
    audio = min_by_kind.get(KIND_AUDIO, 0.0)
    if video > 0.0 and audio > 0.0:
        return f"视频和音频下限就要 {_num(video + audio)} 秒"
    if video > 0.0:
        return f"视频下限就要 {_num(video)} 秒"
    if audio > 0.0:
        return f"音频下限就要 {_num(audio)} 秒"
    return f"全部节点下限就要 {_num(min_total)} 秒"


# ---------------------------------------------------------------- 采集与去重
def _collect(nodes: Any, weights: Optional[Sequence[float]]) -> Tuple[List[_Item], List[str]]:
    """把输入整理成 _Item 列表：校验数值、合并重复 node id、算出参与分配的 share。"""
    notes: List[str] = []
    seq = list(nodes or [])
    explicit: Optional[List[float]] = None
    if weights is not None:
        explicit = []
        for raw in weights:
            try:
                value = float(raw)
            except (TypeError, ValueError):
                raise ValueError(f"weights 里有权重不是数值：{raw!r}")
            if not math.isfinite(value) or value < 0.0:
                raise ValueError("weights 里不能有权重是负数")
            explicit.append(value)
        if len(explicit) != len(seq):
            raise ValueError(f"weights 的长度（{len(explicit)}）要和节点数（{len(seq)}）一致")

    buckets: Dict[str, Dict[str, Any]] = {}
    for pos, raw in enumerate(seq):
        node_id = str(_field(raw, "node", "") or "")
        if not node_id:
            raise ValueError("节点 id 不能是空串：计划要靠它对应到目录里的那一条")
        kind = _kind_of(raw)
        floor = _min_seconds(raw)
        weight = _weight_of(raw)
        share = explicit[pos] if explicit is not None else kind_weight(kind) * weight
        bucket = buckets.get(node_id)
        if bucket is None:
            buckets[node_id] = {
                "node": node_id,
                "kind": kind,
                "min_seconds": floor,
                "share": share,
                "order": _order_of(raw),
                "locked": bool(_field(raw, "locked", False)),
                "first": pos,
                "count": 1,
            }
            continue
        # 同一个 node id 出现多次：当作"同一个页面被目录列了两遍"，只刷一次即可。
        # 下限取最大值（不是求和，否则同一条视频会被要求播两遍），权重取最大值最保守。
        bucket["count"] += 1
        bucket["min_seconds"] = max(bucket["min_seconds"], floor)
        bucket["share"] = max(bucket["share"], share)
        bucket["order"] = min(bucket["order"], _order_of(raw))
        bucket["locked"] = bool(bucket["locked"] or _field(raw, "locked", False))
        if bucket["kind"] == KIND_UNKNOWN and kind != KIND_UNKNOWN:
            bucket["kind"] = kind

    items: List[_Item] = []
    for node_id, bucket in sorted(buckets.items(), key=lambda kv: kv[1]["first"]):
        if bucket["count"] > 1:
            notes.append(
                f"重复节点「{node_id}」出现 {bucket['count']} 次，已合并为 1 个"
                f"（下限取最大值 {_num(bucket['min_seconds'])} 秒）"
            )
        items.append(
            _Item(
                node=bucket["node"],
                kind=bucket["kind"],
                min_seconds=float(bucket["min_seconds"]),
                share=float(bucket["share"]),
                order=int(bucket["order"]),
                locked=bool(bucket["locked"]),
                first=int(bucket["first"]),
            )
        )
    return items, notes


# ---------------------------------------------------------------- 分配核心
def _distribute(
    floors: Sequence[float], shares: Sequence[float], surplus: float
) -> Tuple[List[float], int, float]:
    """下限 + 按权重摊余量，最大余数法（largest remainder），整秒 1 秒都不丢。

    余量里不足整秒的部分（总时长可能是 100.5 这种）单独记下来，最后整块并进最大槽位，
    这样 Σ槽位 与总时长的误差只剩浮点噪声，不会出现"加起来差 3 秒"。
    """
    count = len(floors)
    whole = math.floor(surplus + _EPS)          # 能整秒摊的那部分
    frac = surplus - whole                      # 剩下的零头（< 1 秒）
    if frac < _EPS:
        frac = 0.0
    total_share = sum(shares)
    exact = [whole * share / total_share for share in shares]
    # +1e-9 再取整：防止 1000.0000000000001 / 999.9999999999999 这类误差把整秒算丢
    base = [math.floor(value + _EPS) for value in exact]
    remainders = [exact[i] - base[i] for i in range(count)]

    left = whole - sum(base)
    if left > 0:
        # 余数大的先拿；余数相同按权重大、下标小优先（保证可复现）
        order = sorted(range(count), key=lambda i: (-remainders[i], -shares[i], i))
        step = 0
        while left > 0:
            base[order[step % count]] += 1
            left -= 1
            step += 1
    elif left < 0:
        # 浮点误差导致的"多发"（极少见）：从余数最小的、还发得起的槽位里扣回来
        order = sorted(range(count), key=lambda i: (remainders[i], shares[i], i))
        step = 0
        guard = 0
        while left < 0 and guard < count * 4:
            index = order[step % count]
            if base[index] > 0:
                base[index] -= 1
                left += 1
            step += 1
            guard += 1

    seconds = [floors[i] + base[i] for i in range(count)]
    owner = max(range(count), key=lambda i: (base[i], shares[i], -i))
    if frac > 0.0:
        seconds[owner] += frac
    return seconds, owner, frac


def _jitter_apply(values: List[float], floors: Sequence[float], amount: float, generator: Any) -> int:
    """就地乘 1±amount 的随机倍数；低于下限的一律抬回下限。返回发生变化的槽位数。"""
    moved = 0
    for index in range(len(values)):
        factor = 1.0 + generator.uniform(-amount, amount)
        candidate = values[index] * factor
        if candidate < floors[index]:
            candidate = floors[index]
        if abs(candidate - values[index]) > _EPS:
            moved += 1
        values[index] = candidate
    return moved


def _restore_sum(values: List[float], floors: Sequence[float], target: float) -> float:
    """把抖动后的差值补回去：涨了就从最大的槽位扣，跌了就加到最大的槽位。

    target >= Σfloors 时一定找得到地方扣（可用余量 Σ(values - floors) 恰好 >= 需扣量），
    所以不需要为了守恒去破下限——这也是"抖完仍然每段都播得完"的保证。
    """
    diff = target - sum(values)
    if abs(diff) <= 1e-12:
        return 0.0
    order = sorted(range(len(values)), key=lambda i: (-values[i], i))
    if diff > 0.0:
        values[order[0]] += diff
        return diff
    need = -diff
    done = 0.0
    for index in order:
        room = values[index] - floors[index]
        if room <= _EPS:
            continue
        take = room if room < need else need
        values[index] -= take
        need -= take
        done += take
        if need <= 1e-12:
            break
    if need > 1e-9:  # pragma: no cover - 理论上到不了，留个兜底
        worst = order[0]
        values[worst] = max(floors[worst], values[worst] - need)
        done += need
    return done


def _level_gap(values: List[float], floors: Sequence[float], gap: float, notes: List[str]) -> None:
    """压差：反复"从最大槽位匀一点给最小槽位"，直到最大最小差 <= gap。

    匀的量取 (差值 - gap) / 2（一次就把差值砍半，收敛快），但每个槽位最多让到自己的下限：
    下限是"视频必须播完""平台要求的最短停留"，为了整齐去破下限等于白刷。让不动了就如实说明。
    """
    count = len(values)
    before = max(values) - min(values)
    if count < 2:
        return
    if before <= gap + _EPS:
        notes.append(f"最小差值要求 {_num(gap)} 秒：本来最大最小差 {_num(before)} 秒，不用调整")
        return

    moved = 0.0
    for _ in range(_GAP_ROUNDS):
        high = max(range(count), key=lambda i: values[i])
        low = min(range(count), key=lambda i: values[i])
        spread = values[high] - values[low]
        if spread <= gap + _GAP_TOL:
            break
        room = values[high] - floors[high]
        if room <= _EPS:
            break  # 最大槽位已经压在自己的下限上，再匀就播不完了
        delta = (spread - gap) / 2.0
        if delta > room:
            delta = room
        values[high] -= delta
        values[low] += delta
        moved += delta

    after = max(values) - min(values)
    if after <= gap + 1e-6:
        notes.append(
            f"最小差值要求 {_num(gap)} 秒生效：从最大槽位匀出 {_num(moved)} 秒给最小槽位，"
            f"最终最大最小差 {_num(after)} 秒"
        )
    else:
        notes.append(
            f"最小差值要求 {_num(gap)} 秒只做到 {_num(after)} 秒：最大槽位已压到自己的下限，"
            "再匀就播不完 / 达不到平台要求的最短停留"
        )


# ---------------------------------------------------------------- 公开接口
def kind_weight(kind: str) -> float:
    """题型权重。认不出的（含空串）一律当 unknown=0.8——宁可多留，别让平台判"没学"。"""
    key = str(kind or "").strip().lower()
    return KIND_WEIGHTS.get(key, KIND_WEIGHTS[KIND_UNKNOWN])


def plan_order(nodes: Sequence[NodeTask], *, seconds_of: Optional[Callable[[Any], float]] = None) -> List[int]:
    """建议执行顺序（返回值是 `nodes` 的下标列表，稳定、不抛异常）。

    规则只有三条，都是能离线算的：

    1. `locked` 的全部排最后（这里没有依赖图，"排在能解锁它的前置之后"退化成"先做没锁的"）；
    2. 其余按 `order` 稳定排序（同 order 保持输入顺序）；
    3. `quiz` 跟着它所属单元的 `reading` 走：用 order 就近推断——取"order 不大于自己的
       最近一个 reading"的 order 当锚点，同锚点时 reading 在前、quiz 在后。
       一个 reading 都没有就退回自己的 order（绝不因此抛异常或把题拖到最后）。

    `seconds_of` 可选：给了就在前几条都相同时，把时长更长的排前面（先啃硬骨头，
    这样"卡在哪一条"能早点看出来）。
    """
    seq = list(nodes or [])
    count = len(seq)
    if count <= 1:
        return list(range(count))

    kinds = [_kind_of(item) for item in seq]
    orders = [_order_of(item) for item in seq]
    locked = [bool(_field(item, "locked", False)) for item in seq]
    readings = [index for index in range(count) if kinds[index] == KIND_READING]

    def anchor(index: int) -> float:
        if kinds[index] != KIND_QUIZ or not readings:
            return float(orders[index])
        before = [orders[other] for other in readings if orders[other] <= orders[index]]
        if not before:
            return float(orders[index])
        return float(max(before))

    def rank(index: int) -> int:
        # 同锚点时：reading 先、普通节点中、quiz 后
        if kinds[index] == KIND_READING:
            return 0
        if kinds[index] == KIND_QUIZ:
            return 2
        return 1

    def longest_first(index: int) -> float:
        if seconds_of is None:
            return 0.0
        try:
            value = seconds_of(seq[index])
        except Exception:  # 回调写坏了也不许把整份计划带崩
            return 0.0
        try:
            return -float(value or 0.0)
        except (TypeError, ValueError):
            return 0.0

    return sorted(
        range(count),
        key=lambda i: (1 if locked[i] else 0, anchor(i), rank(i), orders[i], longest_first(i), i),
    )


def allocate(
    nodes: Sequence[NodeTask],
    total_seconds: float,
    *,
    weights: Optional[Sequence[float]] = None,
    jitter: float = 0.0,
    rng: Any = None,
    min_gap: float = 0.0,
) -> SchedulePlan:
    """把 `total_seconds` 摊给 `nodes`，返回可解释的计划。

    顺序是固定的一条流水线，每一步都只改"余量"，不动下限：

    1. **下限**：每个节点至少 `min_seconds`。总时长不够时 `feasible=False`，
       `deficit` 是准确缺口，槽位就按下限原样给（绝不为凑数截断视频）。
    2. **余量按权重**：`(总时长 - Σ下限)` 按 `kind_weight(kind) * weight` 的比例分，
       最大余数法整秒摊，Σ槽位 == 总时长（误差 < 1e-6）。
    3. **抖动**：`jitter=0.12` 就是每段 ±12% 随机，抖完再做一次守恒修正（差值从最大
       槽位加减回去），下限照样不被破。
    4. **压差**：`min_gap=60` 就是任意两段最多差 60 秒，靠"从最大匀给最小"迭代实现；
       最大槽位到下限就让不动了，过程写进 notes。

    注意 3 与 4 的先后：先抖再压。压差会把抖动的幅度吃掉一部分，想保留抖动就别同时开
    min_gap（或者把 min_gap 放得比抖动幅度大）。

    `weights` 显式给出时**完全替代** kind_weight（长度必须等于节点数，重复 id 取最大）；
    `rng` 传 `random.Random(seed)` 或直接传 int 种子都可复现。
    """
    total = _check_total(total_seconds)
    shake = _check_jitter(jitter)
    gap = _check_gap(min_gap)
    items, extra = _collect(nodes, weights)

    if not items:
        return SchedulePlan(
            slots=[],
            total_seconds=0.0,
            feasible=True,
            deficit=0.0,
            order=[],
            notes=["课程目录是空的，没有需要排时长的节点"],
        )

    floors = [item.min_seconds for item in items]
    min_total = sum(floors)
    counts, min_by_kind = _kind_stats(items)
    kind_line = _kind_line(counts, min_by_kind)
    order = plan_order(items)

    # 1) 不可行：老实报缺口，槽位按下限原样给
    if min_total > total + _EPS:
        deficit = min_total - total
        slots = [Slot(item.node, item.min_seconds, _slot_reason(item, 0.0)) for item in items]
        notes = [
            kind_line,
            f"合计下限 {_num(min_total)} 秒，比给的总时长 {_num(total)} 秒多 {_num(deficit)} 秒",
            _floor_line(min_by_kind, min_total),
        ]
        notes.extend(extra)
        return SchedulePlan(
            slots=slots,
            total_seconds=sum(slot.seconds for slot in slots),
            feasible=False,
            deficit=deficit,
            order=order,
            notes=notes,
        )

    # 2) 下限 + 余量（最大余数法）
    surplus = total - min_total
    if surplus < 0.0:
        surplus = 0.0
    shares = [item.share for item in items]
    if sum(shares) <= 0.0:
        shares = [1.0] * len(items)
        extra.append("所有节点的权重都是 0，余量按均分处理")
    seconds, owner, frac = _distribute(floors, shares, surplus)

    notes = [kind_line]
    if surplus <= _EPS:
        notes.append("没有余量，所有节点都只按下限分配")
    else:
        notes.append(f"余量 {_num(surplus)} 秒按权重分配（最大余数法整秒摊，1 秒都不丢）")
    if frac > 0.0:
        extra.append(f"余量里有 {_num(frac)} 秒不足整秒，并入最大槽位")
    notes.extend(extra)

    # 3) 抖动 + 守恒修正
    baseline = sum(seconds)
    if shake > 0.0:
        moved = _jitter_apply(seconds, floors, shake, _generator(rng))
        _restore_sum(seconds, floors, baseline)
        notes.append(
            f"加了 ±{_pct(shake)} 抖动（{moved} 个槽位有变化），总和保持 {_num(baseline)} 秒不变"
        )

    # 4) 压差
    if gap > 0.0:
        _level_gap(seconds, floors, gap, notes)

    slots = [
        Slot(
            item.node,
            seconds[index],
            _slot_reason(
                item,
                seconds[index] - floors[index],
                frac_slot=(index == owner and frac > 0.0),
            ),
        )
        for index, item in enumerate(items)
    ]
    return SchedulePlan(
        slots=slots,
        total_seconds=sum(slot.seconds for slot in slots),
        feasible=True,
        deficit=0.0,
        order=order,
        notes=notes,
    )


def humanize(plan: SchedulePlan, *, jitter: float = 0.12, rng: Any = None) -> SchedulePlan:
    """给已有计划加一点自然抖动（默认 ±12%），总和严格守恒，原计划不被改动。

    为什么不复用 allocate 的抖动：这里拿不到各节点的下限（Slot 只存了 node/seconds/reason），
    所以**只保证总和不变、每段不为负**；要"抖完仍然每段都够下限"，请用
    `allocate(..., jitter=0.12, rng=...)`。不可行的计划直接原样返回（下限已经压满，再抖就废了）。
    `order` / `feasible` / `deficit` 原样带过去，`notes` 追加一行说明。
    """
    shake = _check_jitter(jitter)
    slots = list(plan.slots or [])
    notes = list(plan.notes or [])

    if not slots or shake <= 0.0 or not plan.feasible:
        if slots and shake > 0.0 and not plan.feasible:
            notes.append("计划本身不可行（下限已经压满），这次不做抖动")
        return SchedulePlan(
            slots=[Slot(slot.node, float(slot.seconds), slot.reason) for slot in slots],
            total_seconds=sum(float(slot.seconds) for slot in slots),
            feasible=plan.feasible,
            deficit=plan.deficit,
            order=list(plan.order or []),
            notes=notes,
        )

    seconds = [max(0.0, float(slot.seconds)) for slot in slots]
    baseline = sum(seconds)
    floors = [0.0] * len(seconds)
    moved = _jitter_apply(seconds, floors, shake, _generator(rng))
    _restore_sum(seconds, floors, baseline)
    notes.append(
        f"已加 ±{_pct(shake)} 抖动（{moved} 个槽位有变化），总和保持 {_num(baseline)} 秒不变；"
        "humanize 看不到各节点下限，只保证不为负"
    )
    return SchedulePlan(
        slots=[Slot(slots[i].node, seconds[i], slots[i].reason) for i in range(len(slots))],
        total_seconds=sum(seconds),
        feasible=plan.feasible,
        deficit=plan.deficit,
        order=list(plan.order or []),
        notes=notes,
    )


def describe(plan: SchedulePlan) -> str:
    """人话摘要，直接进日志。可行时形如：

    共 12 个节点 3600 秒；视频 2 个（下限 720 秒）、阅读 6 个；余量 480 秒按权重分配；可行

    不可行时形如：

    共 1 个节点 900 秒；视频 1 个（下限 900 秒）；合计下限 900 秒，比给的总时长 600 秒多 300 秒；
    不够：缺 300 秒（视频下限就要 900 秒，你只给了 600 秒）
    """
    notes = [note for note in (plan.notes or []) if note]
    floor_line = ""
    if not plan.feasible:
        for index, note in enumerate(notes):
            if "下限就要" in note:
                floor_line = notes.pop(index)
                break

    if plan.slots:
        head = f"共 {len(plan.slots)} 个节点 {_num(plan.total_seconds)} 秒"
    else:
        head = "共 0 个节点 0 秒"

    if plan.feasible:
        tail = "可行"
    else:
        given = plan.total_seconds - plan.deficit
        if given < 0.0:
            given = 0.0
        if floor_line:
            tail = f"不够：缺 {_num(plan.deficit)} 秒（{floor_line}，你只给了 {_num(given)} 秒）"
        else:
            tail = f"不够：缺 {_num(plan.deficit)} 秒（你只给了 {_num(given)} 秒）"

    body = "；".join(notes)
    if body:
        return f"{head}；{body}；{tail}"
    return f"{head}；{tail}"
