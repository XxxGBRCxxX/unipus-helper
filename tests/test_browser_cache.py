"""driver 缓存挑选/清理的单测（修「缓存锁在程序目录后 Edge 起不来」）。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from unipus_helper.browser import (  # noqa: E402
    browser_major,
    browser_version_from_install,
    driver_binary_name,
    find_cached_driver,
    prune_stale_drivers,
)


def make_driver(cache: Path, version: str, name: str = "msedgedriver") -> Path:
    target = cache / name / "win64" / version
    target.mkdir(parents=True, exist_ok=True)
    exe = target / f"{name}.exe"
    exe.write_bytes(b"MZ")
    return exe


class BrowserMajorTests(unittest.TestCase):
    def test_major_from_plain_version(self):
        self.assertEqual(browser_major("159.0.4402.55"), "159")

    def test_major_from_banner(self):
        self.assertEqual(browser_major("Microsoft Edge WebDriver 158.0.1 (x)"), "158")

    def test_junk_gives_empty(self):
        self.assertEqual(browser_major(""), "")
        self.assertEqual(browser_major("no digits here"), "")


class CachedDriverTests(unittest.TestCase):
    def test_find_exact_major_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            make_driver(cache, "158.0.4370.61")
            make_driver(cache, "159.0.4402.55")
            found = find_cached_driver(cache, "msedgedriver", "159")
            self.assertIsNotNone(found)
            self.assertIn("159.0.4402.55", found)

    def test_mismatch_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            make_driver(cache, "158.0.4370.61")
            self.assertIsNone(find_cached_driver(cache, "msedgedriver", "159"))

    def test_missing_args_return_none(self):
        self.assertIsNone(find_cached_driver("", "msedgedriver", "159"))
        self.assertIsNone(find_cached_driver("x", "", "159"))
        self.assertIsNone(find_cached_driver("x", "msedgedriver", ""))


class PruneTests(unittest.TestCase):
    def test_prune_removes_other_majors(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            make_driver(cache, "158.0.4370.61")
            make_driver(cache, "159.0.4402.55")
            removed = prune_stale_drivers(cache, "msedgedriver", "159")
            self.assertEqual(len(removed), 1)
            self.assertIn("158.0.4370.61", removed[0])
            self.assertTrue((cache / "msedgedriver" / "win64" / "159.0.4402.55").is_dir())
            self.assertFalse((cache / "msedgedriver" / "win64" / "158.0.4370.61").exists())

    def test_prune_keeps_everything_when_major_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            make_driver(cache, "158.0.4370.61")
            self.assertEqual(prune_stale_drivers(cache, "msedgedriver", ""), [])
            self.assertTrue((cache / "msedgedriver" / "win64" / "158.0.4370.61").is_dir())


class VersionFromInstallTests(unittest.TestCase):
    def test_version_dir_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp) / "Application"
            (app_dir / "159.0.4402.55").mkdir(parents=True)
            exe = app_dir / "msedge.exe"
            exe.write_bytes(b"MZ")
            self.assertEqual(browser_version_from_install(exe), "159.0.4402.55")

    def test_sibling_version_dir_is_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp) / "Application"
            (app_dir / "158.0.1.2").mkdir(parents=True)
            (app_dir / "159.0.4402.55").mkdir(parents=True)
            exe = app_dir / "msedge.exe"
            exe.write_bytes(b"MZ")
            self.assertEqual(browser_version_from_install(exe), "159.0.4402.55")

    def test_unknown_layout_gives_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "msedge.exe"
            exe.write_bytes(b"MZ")
            self.assertEqual(browser_version_from_install(exe), "")
            self.assertEqual(browser_version_from_install(None), "")

    def test_driver_binary_names(self):
        self.assertEqual(driver_binary_name("edge"), "msedgedriver")
        self.assertEqual(driver_binary_name("chrome"), "chromedriver")
        self.assertEqual(driver_binary_name("firefox"), "")


if __name__ == "__main__":
    unittest.main()
