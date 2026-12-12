"""TEMP 路径归一化的单测（修 Edge 「cannot create default profile directory」）。"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from unipus_helper.paths import is_native_windows_path, msys_to_windows  # noqa: E402


class NativePathTests(unittest.TestCase):
    def test_posix_temp_is_not_native_on_windows(self):
        with mock.patch.object(os, "name", "nt"):
            self.assertFalse(is_native_windows_path("/tmp"))
            self.assertFalse(is_native_windows_path("/var/tmp"))

    def test_drive_and_unc_are_native(self):
        with mock.patch.object(os, "name", "nt"):
            self.assertTrue(is_native_windows_path(r"C:\Users\x\AppData\Local\Temp"))
            self.assertTrue(is_native_windows_path("D:/DeepSeek Works/tmp"))
            self.assertTrue(is_native_windows_path(r"\\srv\share\tmp"))

    def test_empty_and_junk_rejected(self):
        with mock.patch.object(os, "name", "nt"):
            for value in ("", "   ", None, "tmp", "1:/x", r"\Windows\temp"):
                self.assertFalse(is_native_windows_path(value), value)

    def test_platform_does_not_change_the_verdict(self):
        # 这条原来断言「POSIX 平台一律放行」，CI（ubuntu + Python 3.13）就红在这里：
        # 判定只看字符串，不看 os.name。
        for name in ("nt", "posix"):
            with mock.patch.object(os, "name", name):
                self.assertTrue(is_native_windows_path("C:/Temp"), name)
                self.assertFalse(is_native_windows_path("/tmp"), name)
                self.assertFalse(is_native_windows_path("/c/Temp"), name)

    def test_msys_drive_form_converts(self):
        self.assertEqual(msys_to_windows("/c/Users/x"), "C:/Users/x")
        self.assertEqual(msys_to_windows("/d/DeepSeek Works/tmp"), "D:/DeepSeek Works/tmp")

    def test_unc_and_plain_posix_do_not_convert(self):
        self.assertEqual(msys_to_windows("//srv/share"), "")
        self.assertEqual(msys_to_windows("/tmp"), "")
        self.assertEqual(msys_to_windows("C:/x"), "")


class TempEnvResolutionTests(unittest.TestCase):
    def test_env_value_prefers_native_then_msys(self):
        import UnipusAI_Helper as main

        with mock.patch.dict(os.environ, {"TEMP": r"C:\Temp"}, clear=False):
            self.assertEqual(main._native_temp_value("TEMP"), r"C:\Temp")
        with mock.patch.dict(os.environ, {"TEMP": "/c/Temp"}, clear=False):
            self.assertEqual(main._native_temp_value("TEMP"), "C:/Temp")
        with mock.patch.dict(os.environ, {"TEMP": "/tmp"}, clear=False):
            self.assertEqual(main._native_temp_value("TEMP"), "")

    def test_missing_env_is_empty(self):
        import UnipusAI_Helper as main

        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(main._native_temp_value("TMP"), "")


if __name__ == "__main__":
    unittest.main()
