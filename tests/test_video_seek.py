# -*- coding: utf-8 -*-
"""`unipus_helper.video_seek` 的单测：纯逻辑 + 用假 driver 走一遍驱动路径。"""

import unittest

from unipus_helper import video_seek as vs


class PureTests(unittest.TestCase):

    def test_steps_for(self):
        self.assertEqual(vs.steps_for(182), 182)
        self.assertEqual(vs.steps_for(10, step=5), 2)
        self.assertEqual(vs.steps_for(0), 0)
        self.assertEqual(vs.steps_for(-3), 0)

    def test_estimate_seconds(self):
        # 60 步 × 120ms = 7.2s
        self.assertEqual(vs.estimate_seconds(60), 7.2)
        self.assertEqual(vs.estimate_seconds(0), 0.0)

    def test_plan_shape(self):
        plan = vs.plan(120, step=2, delay_ms=200)
        self.assertEqual(plan["steps"], 60)
        self.assertEqual(plan["seconds"], 12.0)
        self.assertEqual(plan["duration"], 120.0)

    def test_describe_ok(self):
        text = vs.describe({"ok": True, "reached": 181.7, "ticks": 182})
        self.assertIn("速通", text)
        self.assertIn("181.7", text)

    def test_describe_fail(self):
        text = vs.describe({"ok": False, "why": "no-duration"})
        self.assertIn("回退", text)
        self.assertIn("no-duration", text)


class _Timeouts(object):
    script = 30


class FakeDriver(object):
    def __init__(self, result=None, raise_exc=None):
        self.result = result if result is not None else {"ok": True, "reached": 9.7, "ticks": 10}
        self.raise_exc = raise_exc
        self.calls = []
        self.script_timeout = 30
        self.timeouts = _Timeouts()

    def set_script_timeout(self, value):
        self.calls.append(("timeout", value))
        self.script_timeout = value

    def execute_async_script(self, script, *args):
        self.calls.append(("script", script[:20], args))
        if self.raise_exc is not None:
            raise self.raise_exc
        return self.result


class DriveTests(unittest.TestCase):

    def test_drive_ok_passes_duration_and_step(self):
        drv = FakeDriver()
        res = vs.drive(drv, object(), 10.0, step=1.0, delay_ms=50)
        self.assertTrue(res["ok"])
        self.assertEqual(res["plan"]["steps"], 10)
        script_call = [c for c in drv.calls if c[0] == "script"][0]
        self.assertEqual(script_call[2][1], 10.0)
        self.assertEqual(script_call[2][2], 1.0)
        self.assertEqual(script_call[2][3], 50)

    def test_drive_restores_script_timeout(self):
        drv = FakeDriver()
        vs.drive(drv, object(), 10.0, delay_ms=50)
        timeouts = [c[1] for c in drv.calls if c[0] == "timeout"]
        self.assertEqual(timeouts[-1], 30)

    def test_drive_without_duration(self):
        res = vs.drive(FakeDriver(), object(), 0)
        self.assertFalse(res["ok"])
        self.assertEqual(res["why"], "no-duration")

    def test_drive_without_video(self):
        res = vs.drive(FakeDriver(), None, 10)
        self.assertFalse(res["ok"])

    def test_drive_swallows_exception(self):
        res = vs.drive(FakeDriver(raise_exc=RuntimeError("boom")), object(), 10)
        self.assertFalse(res["ok"])
        self.assertIn("boom", res["why"])

    def test_drive_rejects_non_dict_result(self):
        res = vs.drive(FakeDriver(result="oops"), object(), 10)
        self.assertFalse(res["ok"])
        self.assertEqual(res["why"], "bad-result")


class FlagTests(unittest.TestCase):
    """`_video_seek_enabled` 的取值口径（不依赖 AISolver，直接照着实现验）。"""

    @staticmethod
    def _enabled(value):
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "on", "yes", "开")
        return bool(value)

    def test_flag_values(self):
        self.assertFalse(self._enabled(False))
        self.assertFalse(self._enabled("off"))
        self.assertTrue(self._enabled(True))
        self.assertTrue(self._enabled("on"))
        self.assertTrue(self._enabled("开"))
        self.assertTrue(self._enabled(1))


if __name__ == "__main__":
    unittest.main(verbosity=2)
