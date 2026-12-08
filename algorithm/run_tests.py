"""一家一家跑测试，最后给一张总表。

为什么不用 pytest：这台机器上没装（`pip install pytest` 会连不上网），而上游仓库自带的
测试全是 pytest 风格、在这一侧一行都跑不起来。用标准库 unittest 一个依赖都不用加。

用法：
    python run_tests.py               # 跑全部
    python run_tests.py text official # 只跑名字里含这些词的测试模块
"""

from __future__ import annotations

import importlib
import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.abspath(__file__))
TESTS_DIR = os.path.join(ROOT, "tests")


def _module_names() -> list:
    names = []
    for entry in sorted(os.listdir(TESTS_DIR)):
        if entry.startswith("test_") and entry.endswith(".py"):
            names.append(entry[:-3])
    return names


def main(argv: list) -> int:
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    wanted = [arg for arg in argv[1:] if not arg.startswith("-")]
    names = [n for n in _module_names() if not wanted or any(w in n for w in wanted)]
    if not names:
        print("没有匹配的测试模块：", wanted)
        return 2

    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for name in names:
        module = importlib.import_module("tests.%s" % name)
        suite.addTests(loader.loadTestsFromModule(module))

    started = time.time()
    result = unittest.TextTestRunner(verbosity=1, buffer=False).run(suite)
    elapsed = time.time() - started

    total = result.testsRun
    failed = len(result.failures) + len(result.errors)
    skipped = len(result.skipped)
    print("-" * 66)
    print("模块 %d 个 / 用例 %d 条 / 失败 %d / 错误 %d / 跳过 %d / 用时 %.2fs"
          % (len(names), total, len(result.failures), len(result.errors), skipped, elapsed))
    if result.failures or result.errors:
        print("红了先看上面的完整 traceback；改测试前先判断是实现错还是断言错。")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
