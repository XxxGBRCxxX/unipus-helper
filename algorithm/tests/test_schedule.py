"""schedule 模块的单元测试（stdlib unittest，零第三方依赖）。

跑法（在 algorithm 目录下）：

    python -m unittest tests.test_schedule -v

覆盖 allocation 的八条要求：下限、最大余数法、抖动守恒、min_gap、plan_order、
describe 文案、边界（空表 / 单节点 / 0 时长 / 0 下限 / 重复 id / 负数）、纯函数与可复现。
"""

import os
import random
import sys
import unittest
from copy import deepcopy

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:  # 不管从哪个目录跑，都能 import 到 unipus_algorithm
    sys.path.insert(0, _ROOT)

from unipus_algorithm.model import NodeTask
from unipus_algorithm.schedule import (
    KIND_LABELS,
    SchedulePlan,
    Slot,
    allocate,
    describe,
    humanize,
    kind_weight,
    plan_order,
)


# ---------------------------------------------------------------- 测试小工具
def _vid(node_id, duration, **extra):
    """一个视频节点（下限 = 视频真实时长）。"""
    return NodeTask(node=node_id, title=node_id, kind="video", duration=duration, **extra)


def _read(node_id, **extra):
    """一个阅读节点（默认没有下限）。"""
    return NodeTask(node=node_id, title=node_id, kind="reading", **extra)


def _total(plan):
    return sum(slot.seconds for slot in plan.slots)


def _by_node(plan):
    return {slot.node: slot.seconds for slot in plan.slots}


def _rounded(plan, digits=9):
    return [round(slot.seconds, digits) for slot in plan.slots]


class KindWeightTest(unittest.TestCase):
    """require 2：权重表本身。"""

    def test_kind_weight_table(self):
        self.assertEqual(kind_weight("video"), 1.0)
        self.assertEqual(kind_weight("audio"), 1.1)
        self.assertEqual(kind_weight("reading"), 0.55)
        self.assertEqual(kind_weight("quiz"), 0.9)
        self.assertEqual(kind_weight("discussion"), 0.5)
        self.assertEqual(kind_weight("unknown"), 0.8)

    def test_kind_weight_is_forgiving(self):
        self.assertEqual(kind_weight("Video"), 1.0)      # 大小写不敏感
        self.assertEqual(kind_weight("  READING "), 0.55)  # 前后空格
        self.assertEqual(kind_weight(""), 0.8)           # 空串按 unknown
        self.assertEqual(kind_weight("no-such-kind"), 0.8)  # 认不出按 unknown


class FloorTest(unittest.TestCase):
    """require 1：先满足下限，再看余量。"""

    def test_floors_are_respected(self):
        nodes = [_vid("v1", 300), _read("r1", required=60), NodeTask(node="q1", kind="quiz")]
        plan = allocate(nodes, 900)
        self.assertTrue(plan.feasible)
        self.assertEqual(plan.deficit, 0.0)
        self.assertAlmostEqual(_total(plan), 900.0, places=6)
        values = _by_node(plan)
        self.assertGreaterEqual(values["v1"], 300.0 - 1e-9)
        self.assertGreaterEqual(values["r1"], 60.0 - 1e-9)
        for slot in plan.slots:
            self.assertGreaterEqual(slot.seconds, 0.0)

    def test_zero_surplus_stays_on_floors(self):
        nodes = [_vid("v", 120), _read("r", required=60)]
        plan = allocate(nodes, 180)
        values = _by_node(plan)
        self.assertAlmostEqual(values["v"], 120.0, places=9)
        self.assertAlmostEqual(values["r"], 60.0, places=9)
        self.assertTrue(any("没有余量" in note for note in plan.notes))

    def test_media_reason_shows_clock(self):
        plan = allocate([_vid("v", 372)], 400)   # 372 秒 = 6:12
        slot = plan.slots[0]
        self.assertIn("下限(视频 6:12)", slot.reason)
        self.assertIn("另按权重加 28 秒", slot.reason)


class InfeasibleTest(unittest.TestCase):
    """require 1 的另一半：不够就报缺口，绝不截断视频。"""

    def test_deficit_is_exact(self):
        plan = allocate([_vid("v1", 900)], 600)
        self.assertFalse(plan.feasible)
        self.assertAlmostEqual(plan.deficit, 300.0, places=9)
        self.assertAlmostEqual(plan.slots[0].seconds, 900.0, places=9)  # 不按 600 截断
        self.assertAlmostEqual(_total(plan), 900.0, places=9)
        self.assertAlmostEqual(plan.total_seconds, 900.0, places=9)

    def test_deficit_over_mixed_kinds(self):
        nodes = [_vid("v1", 600), _read("r1", required=120), _read("r2", required=60)]
        plan = allocate(nodes, 700)
        self.assertFalse(plan.feasible)
        self.assertAlmostEqual(plan.deficit, 80.0, places=9)   # 780 - 700
        values = _by_node(plan)
        self.assertAlmostEqual(values["v1"], 600.0, places=9)
        self.assertAlmostEqual(values["r1"], 120.0, places=9)
        self.assertAlmostEqual(values["r2"], 60.0, places=9)

    def test_describe_says_how_much_is_missing(self):
        text = describe(allocate([_vid("v1", 900)], 600))
        self.assertIn("不够", text)
        self.assertIn("缺 300 秒", text)
        self.assertIn("下限就要 900 秒", text)
        self.assertIn("你只给了 600 秒", text)
        self.assertTrue(text.startswith("共 1 个节点"))

    def test_zero_total_with_floor_is_infeasible(self):
        plan = allocate([_vid("v", 120)], 0)
        self.assertFalse(plan.feasible)
        self.assertAlmostEqual(plan.deficit, 120.0, places=9)


class LargestRemainderTest(unittest.TestCase):
    """require 2：最大余数法，1 秒都不许丢。"""

    def test_three_equal_nodes_split_100(self):
        nodes = [NodeTask(node=f"n{i}", kind="reading") for i in range(3)]
        plan = allocate(nodes, 100)
        values = sorted(round(slot.seconds) for slot in plan.slots)
        self.assertEqual(values, [33, 33, 34])          # 不是 33/33/33 也不是 34/34/32
        self.assertAlmostEqual(_total(plan), 100.0, places=9)
        self.assertEqual(plan.total_seconds, _total(plan))  # 单一真相：总量就是槽位之和

    def test_weight_ratio_is_proportional(self):
        nodes = [NodeTask(node="v", kind="video"), NodeTask(node="r", kind="reading")]
        plan = allocate(nodes, 1550)   # 1.0 : 0.55 -> 1000 : 550
        values = _by_node(plan)
        self.assertAlmostEqual(values["v"], 1000.0, places=6)
        self.assertAlmostEqual(values["r"], 550.0, places=6)

    def test_explicit_weights_override_kind_weight(self):
        nodes = [NodeTask(node="v", kind="video"), NodeTask(node="r", kind="reading")]
        plan = allocate(nodes, 300, weights=[1.0, 3.0])
        values = _by_node(plan)
        self.assertAlmostEqual(values["v"], 75.0, places=6)
        self.assertAlmostEqual(values["r"], 225.0, places=6)

    def test_all_zero_weights_split_evenly(self):
        nodes = [
            NodeTask(node="a", kind="reading", weight=0.0),
            NodeTask(node="b", kind="reading", weight=0.0),
        ]
        plan = allocate(nodes, 100)
        self.assertEqual(sorted(slot.seconds for slot in plan.slots), [50.0, 50.0])
        self.assertTrue(any("权重都是 0" in note for note in plan.notes))

    def test_fractional_total_is_kept(self):
        nodes = [NodeTask(node="a", kind="reading"), NodeTask(node="b", kind="reading")]
        plan = allocate(nodes, 100.5)
        self.assertAlmostEqual(_total(plan), 100.5, places=6)
        self.assertAlmostEqual(plan.total_seconds, 100.5, places=6)
        values = sorted(slot.seconds for slot in plan.slots)
        self.assertAlmostEqual(values[0], 50.0, places=6)
        self.assertAlmostEqual(values[1], 50.5, places=6)
        self.assertTrue(any("整秒" in note for note in plan.notes))


class JitterTest(unittest.TestCase):
    """require 3：抖动后总时长守恒，同种子可复现。"""

    def _nodes(self):
        return [_vid("v", 300), _read("r", required=60)] + [
            NodeTask(node=f"x{i}", kind="reading") for i in range(4)
        ]

    def test_jitter_conserves_total(self):
        plan = allocate(self._nodes(), 1200, jitter=0.2, rng=random.Random(2024))
        self.assertAlmostEqual(_total(plan), 1200.0, places=6)
        self.assertAlmostEqual(plan.total_seconds, 1200.0, places=6)
        values = _by_node(plan)
        self.assertGreaterEqual(values["v"], 300.0 - 1e-6)   # 抖动不许把视频抖到播不完
        self.assertGreaterEqual(values["r"], 60.0 - 1e-6)
        for slot in plan.slots:
            self.assertGreaterEqual(slot.seconds, 0.0)

    def test_jitter_is_reproducible(self):
        first = allocate(self._nodes(), 1200, jitter=0.2, rng=random.Random(7))
        second = allocate(self._nodes(), 1200, jitter=0.2, rng=random.Random(7))
        self.assertEqual(_rounded(first), _rounded(second))
        third = allocate(self._nodes(), 1200, jitter=0.2, rng=random.Random(8))
        self.assertNotEqual(_rounded(first), _rounded(third))

    def test_jitter_actually_changes_slots(self):
        nodes = [NodeTask(node=f"n{i}", kind="reading") for i in range(5)]
        plain = allocate(nodes, 1000)
        shaken = allocate(nodes, 1000, jitter=0.3, rng=random.Random(11))
        self.assertNotEqual(_rounded(plain), _rounded(shaken))
        self.assertAlmostEqual(_total(shaken), 1000.0, places=6)
        self.assertTrue(any("抖动" in note for note in shaken.notes))

    def test_seed_int_is_accepted(self):
        by_seed = allocate(self._nodes(), 1200, jitter=0.1, rng=99)
        by_random = allocate(self._nodes(), 1200, jitter=0.1, rng=random.Random(99))
        self.assertEqual(_rounded(by_seed), _rounded(by_random))


class MinGapTest(unittest.TestCase):
    """require 4：任意两槽位之差 <= min_gap，除非被下限顶住。"""

    def test_min_gap_levels_extremes(self):
        nodes = [
            NodeTask(node="heavy", kind="video", weight=10.0),
            NodeTask(node="a", kind="reading"),
            NodeTask(node="b", kind="reading"),
        ]
        plan = allocate(nodes, 3000, min_gap=100)
        values = [slot.seconds for slot in plan.slots]
        self.assertLessEqual(max(values) - min(values), 100.0 + 1e-6)
        self.assertAlmostEqual(sum(values), 3000.0, places=6)
        self.assertTrue(any("最小差值要求" in note for note in plan.notes))

    def test_min_gap_cannot_break_floor(self):
        nodes = [_vid("v", 900), NodeTask(node="r", kind="reading")]
        plan = allocate(nodes, 1000, min_gap=10)
        values = _by_node(plan)
        self.assertAlmostEqual(values["v"], 900.0, places=9)   # 视频至少 900
        self.assertAlmostEqual(values["r"], 100.0, places=9)
        self.assertGreater(max(values.values()) - min(values.values()), 10.0)
        self.assertTrue(any("只做到" in note for note in plan.notes))
        self.assertAlmostEqual(_total(plan), 1000.0, places=6)

    def test_min_gap_noop_is_reported(self):
        nodes = [NodeTask(node="a", kind="reading"), NodeTask(node="b", kind="reading")]
        plan = allocate(nodes, 200, min_gap=1000.0)   # 差 0 秒，本来就不用调
        self.assertTrue(any("不用调整" in note for note in plan.notes))
        self.assertAlmostEqual(_total(plan), 200.0, places=6)


class OrderTest(unittest.TestCase):
    """require 5：执行顺序（locked 最后、quiz 跟在 reading 后）。"""

    def test_locked_goes_last(self):
        nodes = [
            NodeTask(node="a", kind="video", order=1),
            NodeTask(node="b", kind="reading", order=2),
            NodeTask(node="z", kind="video", order=0, locked=True),
            NodeTask(node="c", kind="quiz", order=3),
        ]
        order = plan_order(nodes)
        self.assertEqual(sorted(order), [0, 1, 2, 3])   # 是个排列，不丢节点
        self.assertEqual(order[-1], 2)                  # locked 排最后
        self.assertEqual(order[:2], [0, 1])             # 其余仍按 order 稳定排序

    def test_quiz_follows_its_reading(self):
        nodes = [
            NodeTask(node="q", kind="quiz", order=2),
            NodeTask(node="r", kind="reading", order=2),
            NodeTask(node="v", kind="video", order=3),
        ]
        order = plan_order(nodes)
        self.assertEqual(sorted(order), [0, 1, 2])
        self.assertLess(order.index(1), order.index(0))   # reading 在 quiz 前面

    def test_quiz_without_reading_never_raises(self):
        nodes = [NodeTask(node=f"q{i}", kind="quiz", order=i) for i in range(3)]
        self.assertEqual(plan_order(nodes), [0, 1, 2])
        self.assertEqual(plan_order([]), [])

    def test_seconds_of_breaks_ties(self):
        nodes = [
            NodeTask(node="short", kind="video", order=1, duration=60),
            NodeTask(node="long", kind="video", order=1, duration=600),
        ]
        self.assertEqual(plan_order(nodes), [0, 1])                       # 稳定：按输入顺序
        self.assertEqual(plan_order(nodes, seconds_of=lambda n: n.duration), [1, 0])

    def test_allocate_order_maps_to_slots(self):
        nodes = [_vid("v", 200), _read("r", required=30), NodeTask(node="q", kind="quiz", order=2)]
        plan = allocate(nodes, 1000)
        self.assertEqual(len(plan.order), len(plan.slots))
        self.assertEqual(sorted(plan.order), list(range(len(plan.slots))))


class BoundaryTest(unittest.TestCase):
    """require 7：边界与脏数据。"""

    def test_empty_nodes(self):
        plan = allocate([], 600)
        self.assertTrue(plan.feasible)
        self.assertEqual(plan.slots, [])
        self.assertEqual(plan.total_seconds, 0.0)
        self.assertEqual(plan.deficit, 0.0)
        self.assertEqual(plan.order, [])
        self.assertTrue(plan.notes)
        text = describe(plan)
        self.assertIn("0 个节点", text)
        self.assertIn("可行", text)
        self.assertEqual(allocate(None, 600).slots, [])

    def test_single_node_takes_everything(self):
        plan = allocate([NodeTask(node="only", kind="quiz")], 450)
        self.assertEqual(len(plan.slots), 1)
        self.assertAlmostEqual(plan.slots[0].seconds, 450.0, places=6)
        self.assertTrue(plan.slots[0].reason)
        self.assertEqual(plan.order, [0])

    def test_zero_total_all_zero_floors(self):
        nodes = [NodeTask(node="a", kind="reading"), NodeTask(node="b", kind="quiz")]
        plan = allocate(nodes, 0)
        self.assertTrue(plan.feasible)
        self.assertEqual([slot.seconds for slot in plan.slots], [0.0, 0.0])
        self.assertEqual(plan.deficit, 0.0)
        self.assertTrue(all(slot.reason for slot in plan.slots))

    def test_duplicate_node_ids_merged(self):
        nodes = [
            NodeTask(node="dup", kind="video", duration=100),
            NodeTask(node="dup", kind="video", duration=240),
            NodeTask(node="other", kind="reading", required=60),
        ]
        plan = allocate(nodes, 1000)
        self.assertEqual(len(plan.slots), 2)
        self.assertEqual([slot.node for slot in plan.slots], ["dup", "other"])   # 保持首次出现顺序
        self.assertTrue(any("重复" in note for note in plan.notes))
        values = _by_node(plan)
        self.assertGreaterEqual(values["dup"], 240.0 - 1e-9)   # 下限取最大值
        self.assertAlmostEqual(_total(plan), 1000.0, places=6)

    def test_negative_inputs_raise(self):
        with self.assertRaises(ValueError):
            allocate([_vid("v", 10)], -1)
        with self.assertRaises(ValueError):
            allocate([NodeTask(node="v", kind="video", duration=-5)], 100)
        with self.assertRaises(ValueError):
            allocate([NodeTask(node="v", kind="video", required=-1)], 100)
        with self.assertRaises(ValueError):
            allocate([_vid("v", 10)], 100, jitter=1.5)
        with self.assertRaises(ValueError):
            allocate([_vid("v", 10)], 100, min_gap=-1)
        with self.assertRaises(ValueError):
            allocate([_vid("v", 10)], 100, weights=[1.0, 2.0])
        with self.assertRaises(ValueError):
            allocate([NodeTask(node=""), ], 100)


class DescribeTest(unittest.TestCase):
    """require 6：人话摘要的形状与用词。"""

    def test_feasible_shape(self):
        nodes = [_vid("v1", 300), _vid("v2", 420), _read("r1"), _read("r2"), _read("r3")]
        plan = allocate(nodes, 3600)
        text = describe(plan)
        self.assertTrue(text.startswith("共 5 个节点"))
        self.assertIn("视频 2 个（下限 720 秒）", text)
        self.assertIn("阅读 3 个", text)
        self.assertIn("按权重分配", text)
        self.assertTrue(text.endswith("可行"))

    def test_no_marketing_words(self):
        nodes = [_vid("v1", 300), _read("r1", required=60)]
        plan = allocate(nodes, 1200, jitter=0.1, rng=random.Random(3), min_gap=60)
        haystack = " ".join([describe(plan), " ".join(plan.notes), " ".join(slot.reason for slot in plan.slots)])
        for word in ("打卡", "秒过"):
            self.assertNotIn(word, haystack)

    def test_describe_uses_slot_count(self):
        plan = allocate([_vid("v", 60)], 60)
        self.assertIn("共 1 个节点 60 秒", describe(plan))
        self.assertIn(KIND_LABELS["video"], describe(plan))


class PurityTest(unittest.TestCase):
    """require 8：纯函数、不改入参、可复现。"""

    def test_inputs_are_not_mutated(self):
        nodes = [_vid("v", 300), _read("r", required=60)]
        snapshot = deepcopy(nodes)
        allocate(nodes, 1200, jitter=0.1, rng=random.Random(5), min_gap=30)
        self.assertEqual(nodes, snapshot)

    def test_same_input_same_plan(self):
        nodes = [_vid("v", 300), _read("r", required=60), NodeTask(node="q", kind="quiz")]
        first = allocate(nodes, 1200)
        second = allocate(nodes, 1200)
        self.assertEqual([(s.node, s.seconds, s.reason) for s in first.slots],
                         [(s.node, s.seconds, s.reason) for s in second.slots])
        self.assertEqual(first.order, second.order)
        self.assertEqual(first.notes, second.notes)

    def test_humanize_conserves_and_keeps_original(self):
        base = allocate([NodeTask(node=f"n{i}", kind="reading") for i in range(4)], 800)
        shaken = humanize(base, jitter=0.15, rng=random.Random(3))
        self.assertAlmostEqual(_total(shaken), 800.0, places=6)
        self.assertAlmostEqual(shaken.total_seconds, 800.0, places=6)
        self.assertEqual([slot.node for slot in shaken.slots], [slot.node for slot in base.slots])
        self.assertEqual(shaken.order, base.order)
        self.assertTrue(all(slot.seconds >= 0.0 for slot in shaken.slots))
        self.assertEqual(base.slots[0].seconds, 200.0)   # 原计划一点没动

    def test_humanize_skips_infeasible(self):
        plan = allocate([_vid("v", 900)], 600)
        out = humanize(plan, jitter=0.2, rng=random.Random(1))
        self.assertFalse(out.feasible)
        self.assertAlmostEqual(out.slots[0].seconds, 900.0, places=9)
        self.assertAlmostEqual(out.deficit, 300.0, places=9)


if __name__ == "__main__":
    unittest.main(verbosity=2)
