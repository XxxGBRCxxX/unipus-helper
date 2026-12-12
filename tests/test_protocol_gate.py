"""协议层闸门的单元测试（stdlib unittest，不碰 selenium）。"""

import unittest

from unipus_helper import protocol_gate as gate


class ClassifyStatusTest(unittest.TestCase):
    def test_placeholder_words_are_not_locks(self):
        for text in ("已锁定", " 已锁定 ", "加载中…", "loading", "locked", "加载中..."):
            self.assertEqual(gate.classify_status(text), "placeholder", text)

    def test_done_words(self):
        for text in ("已完成", "已通过", "完成 100%", "Done", "passed"):
            self.assertEqual(gate.classify_status(text), "done", text)

    def test_todo_and_doing(self):
        self.assertEqual(gate.classify_status("未开始"), "todo")
        self.assertEqual(gate.classify_status("进行中 40%"), "doing")
        self.assertEqual(gate.classify_status("学习中"), "doing")

    def test_empty_is_placeholder(self):
        self.assertEqual(gate.classify_status(""), "placeholder")
        self.assertEqual(gate.classify_status(None), "placeholder")


class ProgressTest(unittest.TestCase):
    def test_progress_of_various_keys(self):
        self.assertEqual(gate.progress_of({"finishProgress": 100}), 100)
        self.assertEqual(gate.progress_of({"finishProgress": 37.6}), 38)
        self.assertEqual(gate.progress_of({"progress": 0}), 0)
        self.assertEqual(gate.progress_of({"finishProgress": 150}), 100)
        self.assertEqual(gate.progress_of({"finishProgress": -5}), 0)
        self.assertIsNone(gate.progress_of({"finishProgress": True}))
        self.assertIsNone(gate.progress_of({}))
        self.assertIsNone(gate.progress_of(None))

    def test_leaf_progress(self):
        self.assertEqual(gate.leaf_progress([{"finishProgress": 100}, {"finishProgress": 100}]), 100)
        self.assertEqual(gate.leaf_progress([{"finishProgress": 100}, {"finishProgress": 0}]), 50)
        self.assertIsNone(gate.leaf_progress([]))
        self.assertIsNone(gate.leaf_progress([{}, None]))


class DecideTest(unittest.TestCase):
    def test_done_by_progress(self):
        d = gate.decide("u/s/n", progress=100, row_status="已锁定")
        self.assertEqual(d.action, "done")
        self.assertTrue(d.skipped)

    def test_partial_progress_keeps_working(self):
        d = gate.decide("u/s/n", progress=40, row_status="已完成")
        self.assertEqual(d.action, "process")

    def test_zero_progress(self):
        self.assertEqual(gate.decide("k", progress=0).action, "process")

    def test_locked_text_alone_never_blocks(self):
        # 这是用户那条「任务仍未解锁」的根因：光看四个字就放弃
        d = gate.decide("k", progress=None, row_status="已锁定")
        self.assertEqual(d.action, "process")
        self.assertIn("占位符", d.reason)

    def test_row_done_fallback_only_when_no_progress(self):
        self.assertEqual(gate.decide("k", progress=None, row_status="已完成").action, "done")
        self.assertEqual(gate.decide("k", progress=0, row_status="已完成").action, "process")

    def test_unknown_status_process(self):
        self.assertEqual(gate.decide("k", progress=None, row_status="怪状态").action, "process")


class ResolveLockTest(unittest.TestCase):
    def test_first_failure_never_locks(self):
        self.assertEqual(gate.resolve_lock(1, "已锁定", 0), "retry")
        self.assertEqual(gate.resolve_lock(1, "已锁定", None), "retry")

    def test_second_failure_locks(self):
        self.assertEqual(gate.resolve_lock(2, "已锁定", 0), "locked")
        self.assertEqual(gate.resolve_lock(2, "未开始", None), "locked")

    def test_third_failure_gives_up(self):
        self.assertEqual(gate.resolve_lock(3, "已锁定", 0), "give_up")

    def test_done_progress_never_locks(self):
        self.assertEqual(gate.resolve_lock(2, "已锁定", 100), "give_up")
        self.assertEqual(gate.resolve_lock(1, "已锁定", 100), "give_up")


class BlockerTest(unittest.TestCase):
    def test_find_first_unfinished(self):
        rows = [
            {"unit_id": "u1", "section": "Unit 3", "name": "A", "status": "已完成"},
            {"unit_id": "u1", "section": "Unit 3", "name": "B", "status": "未开始"},
            {"unit_id": "u1", "section": "Unit 3", "name": "C", "status": "已锁定"},
        ]
        blocker = gate.blocker_of(rows, unit_id="u1", section="Unit 3")
        self.assertEqual(blocker["name"], "B")

    def test_placeholder_row_is_considered_unfinished(self):
        rows = [{"name": "B", "status": "已锁定"}]
        self.assertEqual(gate.blocker_of(rows)["name"], "B")

    def test_all_done_returns_none(self):
        rows = [{"name": "A", "status": "已完成"}, {"name": "B", "finishProgress": 100}]
        self.assertIsNone(gate.blocker_of(rows))

    def test_describe(self):
        text = gate.describe_blocker({"name": "B", "section": "Unit 3"})
        self.assertIn("Unit 3 / B", text)
        self.assertIn("前置", text)
        self.assertIn("延迟", gate.describe_blocker(None))


class PlanTest(unittest.TestCase):
    def test_plan_marks_tabs(self):
        tabs = [
            {"_gate_key": "k1", "display": "一"},
            {"_gate_key": "k2", "display": "二"},
            {"_gate_key": "k3", "display": "三"},
        ]
        decisions = gate.plan(tabs, {"k1": 100, "k2": 30}, {"k3": "已完成"})
        self.assertEqual([d.action for d in decisions], ["done", "process", "done"])
        self.assertTrue(tabs[0]["_gate_done"])
        self.assertEqual(tabs[0]["_gate_action"], "done")

    def test_plan_skips_tabs_without_key(self):
        tabs = [{"display": "无键"}, {"_gate_key": "k"}]
        self.assertEqual(len(gate.plan(tabs, {"k": 0})), 1)

    def test_report_summary(self):
        decisions = [
            gate.GateDecision("a", "done"),
            gate.GateDecision("b", "process"),
            gate.GateDecision("c", "defer"),
        ]
        report = gate.build_report(decisions)
        self.assertEqual(report.done, 1)
        self.assertEqual(len(report.process), 1)
        self.assertEqual(len(report.deferred), 1)
        text = report.summary()
        self.assertIn("平台已完成 1 项", text)
        self.assertIn("暂缓 1 项", text)


if __name__ == "__main__":
    unittest.main()
