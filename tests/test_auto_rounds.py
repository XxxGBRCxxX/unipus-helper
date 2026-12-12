"""``auto_rounds`` 的单元测试：轮数解析与续跑判断。"""

import unittest

from unipus_helper.auto_rounds import (DEFAULT_ROUNDS, MAX_ROUNDS_LIMIT, next_round,
                                       parse_rounds)


class ParseRoundsTests(unittest.TestCase):
    def test_default_when_missing(self):
        self.assertEqual(parse_rounds(None), DEFAULT_ROUNDS)

    def test_plain_number(self):
        self.assertEqual(parse_rounds("3"), 3)

    def test_zero_falls_back_to_one(self):
        self.assertEqual(parse_rounds(0), 1)
        self.assertEqual(parse_rounds("-5"), 1)

    def test_above_limit_is_clamped(self):
        self.assertEqual(parse_rounds(999), MAX_ROUNDS_LIMIT)

    def test_garbage_falls_back(self):
        for value in ("abc", "", True, [], {}):
            self.assertEqual(parse_rounds(value), DEFAULT_ROUNDS)


class NextRoundTests(unittest.TestCase):
    def test_continue_when_progress_and_pending(self):
        keep, reason = next_round(rounds_done=1, max_rounds=3, completed_delta=12, pending=40)
        self.assertTrue(keep)
        self.assertEqual(reason, "")

    def test_stop_when_nothing_pending(self):
        keep, reason = next_round(rounds_done=1, max_rounds=3, completed_delta=12, pending=0)
        self.assertFalse(keep)
        self.assertIn("没有待处理", reason)

    def test_stop_when_no_progress(self):
        keep, reason = next_round(rounds_done=1, max_rounds=3, completed_delta=0, pending=40)
        self.assertFalse(keep)
        self.assertIn("空转", reason)

    def test_stop_when_negative_delta(self):
        # 界面可能因为重新扫描把计数重置，负数同样不该继续。
        keep, _ = next_round(rounds_done=1, max_rounds=3, completed_delta=-2, pending=40)
        self.assertFalse(keep)

    def test_stop_at_round_limit(self):
        keep, reason = next_round(rounds_done=3, max_rounds=3, completed_delta=5, pending=9)
        self.assertFalse(keep)
        self.assertIn("轮数上限", reason)
        self.assertIn("9", reason)

    def test_single_round_never_continues(self):
        keep, _ = next_round(rounds_done=1, max_rounds=1, completed_delta=5, pending=9)
        self.assertFalse(keep)

    def test_bad_numbers_stop_instead_of_crash(self):
        keep, reason = next_round(rounds_done="x", max_rounds=3, completed_delta=1, pending=1)
        self.assertFalse(keep)
        self.assertTrue(reason)

    def test_zero_max_rounds_is_treated_as_one(self):
        keep, _ = next_round(rounds_done=1, max_rounds=0, completed_delta=1, pending=1)
        self.assertFalse(keep)


if __name__ == "__main__":
    unittest.main(verbosity=2)
