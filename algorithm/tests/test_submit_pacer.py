"""``submit_pacer`` 的契约测试（stdlib unittest，不依赖 selenium / 网络）。"""

import random
import unittest

from unipus_algorithm.submit_pacer import (
    DEFAULT_INTERVAL,
    KIND_INTERVALS,
    DRY_RUN_ENV,
    RATE_COOLDOWNS,
    Pace,
    SubmitPacer,
)


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def tick(self, seconds: float) -> None:
        self.now += float(seconds)


def make_pacer(**kwargs):
    clock = kwargs.pop("clock", None) or FakeClock()
    pacer = SubmitPacer(clock=clock, rng=random.Random(7), **kwargs)
    return pacer, clock


class TestBaseInterval(unittest.TestCase):
    def test_unknown_kind_falls_back_to_default(self):
        pacer, _ = make_pacer()
        self.assertEqual(pacer.base_interval(None), DEFAULT_INTERVAL)
        self.assertEqual(pacer.base_interval("no-such-kind"), DEFAULT_INTERVAL)

    def test_kind_interval_is_case_insensitive(self):
        pacer, _ = make_pacer()
        self.assertEqual(pacer.base_interval("Discussion"), KIND_INTERVALS["discussion"])

    def test_discussion_slower_than_choice(self):
        pacer, _ = make_pacer()
        self.assertGreater(pacer.base_interval("discussion"), pacer.base_interval("choice"))


class TestFirstSubmit(unittest.TestCase):
    def test_first_submit_needs_no_wait(self):
        pacer, _ = make_pacer()
        pace = pacer.next_wait("choice")
        self.assertEqual(pace.wait, 0.0)
        self.assertFalse(pace.blocked)
        self.assertIn("可以提交", pace.reason)


class TestIntervalAfterSend(unittest.TestCase):
    def test_second_submit_waits_about_one_interval(self):
        pacer, clock = make_pacer(jitter=0.0)
        pacer.note_sent()
        clock.tick(1.0)
        pace = pacer.next_wait("choice")
        self.assertGreater(pace.wait, 15.0)
        self.assertLess(pace.wait, 21.0)
        self.assertIn("choice", pace.reason)

    def test_jitter_only_extends_never_shortens(self):
        for seed in range(20):
            pacer = SubmitPacer(clock=FakeClock(), rng=random.Random(seed), jitter=0.5)
            pacer.note_sent()
            pace = pacer.next_wait("choice")
            self.assertGreaterEqual(pace.wait, KIND_INTERVALS["choice"] - 1e-6)

    def test_long_gap_needs_no_wait(self):
        pacer, clock = make_pacer()
        pacer.note_sent()
        clock.tick(300.0)
        self.assertEqual(pacer.next_wait("discussion").wait, 0.0)


class TestPerMinuteCap(unittest.TestCase):
    def test_third_submit_in_a_minute_is_capped(self):
        pacer, clock = make_pacer(per_minute=2, jitter=0.0)
        pacer.note_sent()
        clock.tick(25.0)
        pacer.note_sent()
        clock.tick(25.0)
        pace = pacer.next_wait("choice")
        self.assertGreater(pace.wait, 5.0)
        self.assertIn("每分钟最多 2 次", pace.reason)

    def test_cap_reason_wins_when_longer_than_interval(self):
        pacer, clock = make_pacer(per_minute=1, jitter=0.0)
        pacer.note_sent()
        clock.tick(2.0)
        pace = pacer.next_wait("choice")
        self.assertGreater(pace.wait, 55.0)
        self.assertIn("每分钟最多 1 次", pace.reason)


class TestRateLimit(unittest.TestCase):
    def test_600001_cools_down_90_seconds(self):
        pacer, clock = make_pacer()
        pacer.note_sent()
        self.assertEqual(pacer.note_ack(600001), 600001)
        clock.tick(5.0)
        pace = pacer.next_wait("choice")
        self.assertGreater(pace.wait, 80.0)
        self.assertIn("600001", pace.reason)
        self.assertEqual(RATE_COOLDOWNS[600001], 90.0)

    def test_600002_cools_down_longer_than_600001(self):
        pacer_a, clock_a = make_pacer()
        pacer_a.note_sent()
        pacer_a.note_ack(600002)
        wait_a = pacer_a.next_wait("choice").wait

        pacer_b, clock_b = make_pacer()
        pacer_b.note_sent()
        pacer_b.note_ack(600001)
        wait_b = pacer_b.next_wait("choice").wait

        self.assertGreater(wait_a, wait_b)

    def test_rate_limited_string_form_is_understood(self):
        pacer, _ = make_pacer()
        pacer.note_sent()
        self.assertEqual(pacer.note_ack("rate_limited:600002"), 600002)

    def test_two_consecutive_rate_limits_block(self):
        pacer, clock = make_pacer()
        pacer.note_sent()
        pacer.note_ack(600001)
        clock.tick(200.0)
        pacer.note_sent()
        pacer.note_ack(600001)
        pace = pacer.next_wait("choice")
        self.assertTrue(pace.blocked)
        self.assertIn("这轮到此为止", pace.reason)

    def test_ok_resets_consecutive_counter(self):
        pacer, clock = make_pacer()
        pacer.note_sent()
        pacer.note_ack(600001)
        clock.tick(200.0)
        pacer.note_sent()
        pacer.note_ack("ok")
        self.assertEqual(pacer.consecutive_rate_limits, 0)
        self.assertFalse(pacer.next_wait("choice").blocked)

    def test_non_rate_limit_code_does_not_block(self):
        pacer, _ = make_pacer()
        pacer.note_sent()
        self.assertIsNone(pacer.note_ack(500))
        self.assertEqual(pacer.consecutive_rate_limits, 0)
        self.assertFalse(pacer.next_wait("choice").blocked)

    def test_unknown_ack_is_not_treated_as_ok(self):
        pacer, _ = make_pacer()
        pacer.note_sent()
        pacer.note_ack("??")
        self.assertEqual(pacer.total_rate_limits, 0)
        self.assertEqual(pacer.consecutive_rate_limits, 0)


    def test_dry_run_never_waits(self):
        """dry-run（单测/离线自检用）下 every kind 都回 0，且不影响真实实例。"""
        dry = SubmitPacer(dry_run=True)
        for kind in ("choice", "discussion", "unknown"):
            self.assertEqual(dry.next_wait(kind).wait, 0.0)
        dry.note_sent()
        self.assertEqual(dry.next_wait("discussion").wait, 0.0)
        self.assertFalse(dry.next_wait("discussion").blocked)

    def test_dry_run_env_name_is_stable(self):
        """环境变量名被桥读走，改名等于静默失效，钉住它。"""
        self.assertEqual(DRY_RUN_ENV, "UNIPUS_PACER_DRY")

class TestBookkeeping(unittest.TestCase):
    def test_stats_counts_sends_and_limits(self):
        pacer, clock = make_pacer()
        pacer.note_sent()
        pacer.note_ack(600002)
        clock.tick(200.0)
        pacer.note_sent()
        pacer.note_ack("ok")
        stats = pacer.stats()
        self.assertEqual(stats["sends"], 2)
        self.assertEqual(stats["rate_limits"], 1)
        self.assertEqual(stats["consecutive"], 0)

    def test_sends_list_is_pruned(self):
        pacer, clock = make_pacer(per_minute=99)
        for _ in range(5):
            pacer.note_sent()
            clock.tick(400.0)
        self.assertLessEqual(len(pacer.sends), 3)

    def test_reset_clears_state(self):
        pacer, _ = make_pacer()
        pacer.note_sent()
        pacer.note_ack(600001)
        pacer.reset()
        self.assertEqual(pacer.stats()["sends"], 0)
        self.assertFalse(pacer.next_wait("choice").blocked)

    def test_ace_style_dict(self):
        pace = Pace(12.34, "冷却中")
        self.assertEqual(pace.as_dict(), {"wait": 12.3, "reason": "冷却中", "blocked": False})


class AdaptiveTests(unittest.TestCase):
    """平台一路 ok 的时候别再按 30 秒硬等；被限流立刻回到原样。"""

    def _pacer(self, **kw):
        clock = {"t": 0.0}
        args = dict(intervals={"choice": 30.0}, default_interval=30.0)
        args.update(kw)
        p = SubmitPacer(jitter=0.0, per_minute=100, clock=lambda: clock["t"],
                        rng=random.Random(1), **args)
        return p, clock

    def test_no_tightening_before_threshold(self):
        p, clock = self._pacer()
        for _ in range(4):
            p.note_sent()
            p.note_ack("ok")
            clock["t"] += 31.0
        pace = p.next_wait("choice")
        self.assertAlmostEqual(pace.wait, 0.0, places=3)  # 已经等够 30 秒了

    def test_tightened_interval_after_threshold(self):
        p, clock = self._pacer()
        for _ in range(5):
            p.note_sent()
            p.note_ack("ok")
            clock["t"] += 1.0
        self.assertEqual(p.success_streak, 5)
        pace = p.next_wait("choice")
        # 30 * 0.8 = 24，已过 1 秒 ⇒ 还要 23 秒
        self.assertAlmostEqual(pace.wait, 23.0, places=3)
        self.assertIn("收窄", pace.reason)

    def test_floor_never_slows_things_down(self):
        p, clock = self._pacer(intervals={"choice": 10.0}, default_interval=10.0,
                               efficiency_floor=12.0)
        for _ in range(5):
            p.note_sent()
            p.note_ack("ok")
            clock["t"] += 0.5
        pace = p.next_wait("choice")
        # 收窄结果 8s 被 floor 抬到 12s 会变慢 ⇒ 取原值 10s
        self.assertAlmostEqual(pace.wait, 9.5, places=3)

    def test_rate_limit_resets_streak(self):
        p, clock = self._pacer()
        for _ in range(6):
            p.note_sent()
            p.note_ack("ok")
            clock["t"] += 1.0
        self.assertEqual(p.success_streak, 6)
        p.note_sent()
        p.note_ack(600001)
        self.assertEqual(p.success_streak, 0)
        self.assertEqual(p.stats()["success_streak"], 0)


if __name__ == "__main__":
    unittest.main()
