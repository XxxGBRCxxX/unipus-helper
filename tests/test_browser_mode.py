"""browser_mode 的行为契约（无 Edge 也能跑）。"""
import unittest

from unipus_helper import browser_mode as bm


class ParseModeTests(unittest.TestCase):
    def test_default_is_windowed(self):
        for value in (None, "", "   ", "windowed"):
            self.assertEqual(bm.parse_mode(value), bm.MODE_WINDOWED)

    def test_headless_aliases(self):
        for value in ("headless", "HEADLESS", " 无头 ", "hidden", "silent", "后台"):
            self.assertEqual(bm.parse_mode(value), bm.MODE_HEADLESS, value)

    def test_windowed_aliases(self):
        for value in ("gui", "visible", "有窗口", "窗口"):
            self.assertEqual(bm.parse_mode(value), bm.MODE_WINDOWED, value)

    def test_typo_falls_back_to_windowed_not_headless(self):
        # 写错模式名时绝不能悄悄跑无头：用户会以为程序没启动
        self.assertEqual(bm.parse_mode("headles"), bm.MODE_WINDOWED)
        self.assertEqual(bm.parse_mode("hidde"), bm.MODE_WINDOWED)

    def test_unknown_with_headless_default(self):
        self.assertEqual(bm.parse_mode("??", default=bm.MODE_HEADLESS), bm.MODE_HEADLESS)
        self.assertEqual(bm.parse_mode("??", default="bogus"), bm.MODE_WINDOWED)


class ExtraArgsTests(unittest.TestCase):
    def test_windowed_adds_nothing(self):
        self.assertEqual(bm.extra_args(bm.MODE_WINDOWED), [])
        self.assertEqual(bm.extra_args(None), [])

    def test_headless_adds_new_kernel_and_viewport(self):
        args = bm.extra_args(bm.MODE_HEADLESS)
        self.assertIn("--headless=new", args)
        self.assertIn("--window-size=1600,1000", args)
        self.assertNotIn("--headless", args)  # 老内核不上

    def test_duplicates_skipped(self):
        args = bm.extra_args(bm.MODE_HEADLESS, existing=["--headless=new", "--disable-gpu"])
        self.assertNotIn("--headless=new", args)
        self.assertNotIn("--disable-gpu", args)
        self.assertIn("--hide-scrollbars", args)

    def test_missing_required(self):
        self.assertEqual(bm.missing_required(bm.MODE_HEADLESS, bm.HEADLESS_ARGS), [])
        missing = bm.missing_required(bm.MODE_HEADLESS, ["--hide-scrollbars"])
        self.assertIn("--headless=new", missing)
        self.assertIn("--window-size=1600,1000", missing)
        self.assertEqual(bm.missing_required(bm.MODE_WINDOWED, []), [])


class ProfileTests(unittest.TestCase):
    def test_empty_stays_empty(self):
        for value in (None, "", "  ", '"'):
            self.assertEqual(bm.profile_dir(value), "")

    def test_quotes_stripped(self):
        self.assertEqual(bm.profile_dir(' "D:/tmp/p" '), "D:/tmp/p")
        self.assertEqual(bm.profile_dir("'D:/tmp/p'"), "D:/tmp/p")

    def test_describe_mentions_mode(self):
        self.assertIn("无头", bm.describe(bm.MODE_HEADLESS))
        self.assertIn("有窗口", bm.describe(None))
        self.assertIn("D:/p", bm.describe(bm.MODE_HEADLESS, "D:/p"))


if __name__ == "__main__":
    unittest.main()
