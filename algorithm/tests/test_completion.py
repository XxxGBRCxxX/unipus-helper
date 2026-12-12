import unittest

from unipus_algorithm.completion import (
    OUTLIER_SECONDS,
    Progress,
    STATUS_DONE,
    STATUS_ERROR,
    STATUS_SKIPPED,
    STATUS_STOPPED,
    Sample,
    format_seconds,
    percent_text,
)


class FormatSecondsTests(unittest.TestCase):
    def test_seconds_only(self):
        self.assertEqual(format_seconds(0), "0 秒")
        self.assertEqual(format_seconds(45), "45 秒")

    def test_minutes(self):
        self.assertEqual(format_seconds(90), "1 分 30 秒")
        self.assertEqual(format_seconds(120), "2 分")

    def test_hours(self):
        self.assertEqual(format_seconds(3900), "1 小时 5 分")
        self.assertEqual(format_seconds(3600), "1 小时")

    def test_garbage_is_refused(self):
        self.assertEqual(format_seconds(None), "算不出来")
        self.assertEqual(format_seconds(-5), "算不出来")
        self.assertEqual(format_seconds("abc"), "算不出来")


class PercentTextTests(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(percent_text(1, 3), "33.3%")
        self.assertEqual(percent_text(1, 4), "25%")
        self.assertEqual(percent_text(0, 10), "0%")

    def test_finished_but_too_fast_says_so(self):
        p = Progress(5)
        p.observe(1, STATUS_DONE, at=0.0)
        p.observe(2, STATUS_DONE, at=0.2)
        self.assertIsNone(p.eta())
        self.assertIn("不到 1 秒", p.line())

    def test_zero_total(self):
        self.assertEqual(percent_text(0, 0), "—")

    def test_clamped(self):
        self.assertEqual(percent_text(20, 10), "100%")
        self.assertEqual(percent_text(-3, 10), "0%")


class SampleTests(unittest.TestCase):
    def test_usable_requires_terminal_and_window(self):
        self.assertTrue(Sample(1, STATUS_DONE, 20.0).usable)
        self.assertFalse(Sample(1, STATUS_ERROR, 20.0).usable)
        self.assertFalse(Sample(1, STATUS_DONE, 0.2).usable)
        self.assertFalse(Sample(1, STATUS_DONE, OUTLIER_SECONDS + 1).usable)


class ProgressTests(unittest.TestCase):
    def test_empty_progress_says_unknown(self):
        p = Progress(5)
        self.assertEqual(p.finished, 0)
        self.assertIsNone(p.eta())
        self.assertIn("估不出来", p.line())

    def test_counts_and_percent(self):
        p = Progress(4)
        p.observe(1, STATUS_DONE, at=0.0)
        p.observe(2, STATUS_SKIPPED, at=10.0)
        self.assertEqual(p.finished, 2)
        self.assertEqual(p.remaining, 2)
        self.assertIn("2/4（50%）", p.line())

    def test_errors_do_not_count_as_finished(self):
        p = Progress(3)
        p.observe(1, STATUS_DONE, at=0.0)
        p.observe(2, STATUS_ERROR, at=5.0)
        p.observe(3, STATUS_STOPPED, at=9.0)
        self.assertEqual(p.finished, 1)
        self.assertEqual(p.failed, 2)
        self.assertIn("失败/中断 2 项", p.line())

    def test_duplicate_index_is_replaced(self):
        p = Progress(2)
        p.observe(1, STATUS_ERROR, at=0.0)
        p.observe(1, STATUS_DONE, at=30.0)
        self.assertEqual(len(p.samples), 1)
        self.assertEqual(p.finished, 1)

    def test_samples_sorted_by_index(self):
        p = Progress(3)
        p.observe(3, STATUS_DONE, at=0.0)
        p.observe(1, STATUS_DONE, at=5.0)
        self.assertEqual([s.index for s in p.samples], [1, 3])

    def test_eta_uses_recent_window(self):
        p = Progress(20)
        for i in range(1, 13):
            p.observe(i, STATUS_DONE, at=float(i * 10))
        # 最近 10 项全是 10 秒
        self.assertAlmostEqual(p.recent_seconds(), 10.0, places=3)
        self.assertAlmostEqual(p.eta(), 10.0 * 8, places=3)

    def test_outlier_is_skipped(self):
        p = Progress(5)
        p.observe(1, STATUS_DONE, at=0.0)
        p.observe(2, STATUS_DONE, at=1000.0)  # 15 分钟以上，不采信
        p.observe(3, STATUS_DONE, at=1020.0)
        self.assertAlmostEqual(p.recent_seconds(), 20.0, places=3)

    def test_error_sample_not_used_for_eta(self):
        p = Progress(3)
        p.observe(1, STATUS_DONE, at=0.0)
        p.observe(2, STATUS_ERROR, at=100.0)
        # 唯一一项是失败项：没有可采信样本，就不许拿它估时间
        self.assertIsNone(p.recent_seconds())
        self.assertIsNone(p.eta())

    def test_eta_zero_when_all_done(self):
        p = Progress(2)
        p.observe(1, STATUS_DONE, at=0.0)
        p.observe(2, STATUS_DONE, at=12.0)
        self.assertEqual(p.eta(), 0.0)
        self.assertIn("处理完了", p.line())

    def test_extend_accepts_tuples(self):
        p = Progress(3)
        p.extend([(1, STATUS_DONE, 0.0), (2, STATUS_DONE, 8.0)])
        self.assertEqual(p.finished, 2)

    def test_elapsed(self):
        p = Progress(3)
        p.observe(1, STATUS_DONE, at=100.0)
        p.observe(2, STATUS_DONE, at=130.0)
        self.assertAlmostEqual(p.elapsed(), 30.0, places=3)

    def test_summary_keys(self):
        p = Progress(4)
        p.observe(1, STATUS_DONE, at=0.0)
        data = p.summary()
        for key in ("total", "finished", "failed", "remaining", "percent",
                    "eta_seconds", "average_seconds", "elapsed_seconds"):
            self.assertIn(key, data)
        self.assertEqual(data["percent"], 25.0)

    def test_zero_total(self):
        p = Progress(0)
        self.assertEqual(p.remaining, 0)
        self.assertEqual(p.summary()["percent"], None)
        self.assertIn("0/0", p.line())


if __name__ == "__main__":
    unittest.main()
