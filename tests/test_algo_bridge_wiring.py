"""算法层接线验收：把 ``algorithm/`` 的桥上到主程序之后，四个替换点真的生效了吗。

为什么要这个文件：主程序 ``UnipusAI_Helper.py`` 顶部就 ``from selenium...``，本机（以及
``pyinstaller`` 之外的大多数环境）没有 selenium 就跑不动 import，接线改动只能靠"看代码"验证。
这里用两个假模块（selenium / openai）把 import 骗过去，于是**四个替换点的真实方法**都能
被调用到 —— 断言的是行为，不是"代码里出现了某个函数名"。

跑法（仓库根目录）::

    python -m unittest tests.test_algo_bridge_wiring -v

每条用例都同时钉住"桥开 / 桥关"两条路：桥关掉时必须与接线前的行为逐字一致，
这也是"保持 HAS_ALGO 降级可回退"的机器可验证形式。
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import types
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock


def _fake_module(name: str, **attrs) -> types.ModuleType:
    """造一个"什么属性都有"的假模块（只为了骗过 import 期）。"""
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    module.__getattr__ = lambda attr: MagicMock(name=f"{name}.{attr}")  # type: ignore[attr-defined]
    sys.modules[name] = module
    return module


def _install_fake_selenium() -> None:
    """把 selenium / openai 顶掉，让主程序能被 import。

    只在**真依赖缺席**时才造假模块：这个文件会被 ``python -m unittest`` 的批量收集
    第一个导入，如果无条件覆盖 ``sys.modules['selenium']``，同一次运行里后面那些
    真的要用 selenium 的测试模块（test_task_safety / test_issue82 / test_pr84）
    就会拿到假模块而集体红 —— 本机实测就是 5 条"只在合并跑时失败、单独跑却过"。
    """
    if "UnipusAI_Helper" in sys.modules:
        return
    force = os.environ.get("UNIPUS_FORCE_FAKE_SELENIUM") == "1"
    if not force and importlib.util.find_spec("selenium") and importlib.util.find_spec("openai"):
        return
    for name in (
        "selenium",
        "selenium.common",
        "selenium.webdriver",
        "selenium.webdriver.common",
        "selenium.webdriver.support",
        "selenium.webdriver.common.action_chains",
        "selenium.webdriver.common.keys",
        "selenium.webdriver.support.expected_conditions",
    ):
        _fake_module(name)

    class _FakeWebDriverError(Exception):
        pass

    exceptions = _fake_module(
        "selenium.common.exceptions",
        InvalidSessionIdException=_FakeWebDriverError,
        NoSuchDriverException=_FakeWebDriverError,
        NoSuchElementException=_FakeWebDriverError,
        NoSuchWindowException=_FakeWebDriverError,
        TimeoutException=_FakeWebDriverError,
        StaleElementReferenceException=_FakeWebDriverError,
        WebDriverException=_FakeWebDriverError,
        ElementClickInterceptedException=_FakeWebDriverError,
        ElementNotInteractableException=_FakeWebDriverError,
        JavascriptException=_FakeWebDriverError,
        UnexpectedAlertPresentException=_FakeWebDriverError,
        NoAlertPresentException=_FakeWebDriverError,
        SessionNotCreatedException=_FakeWebDriverError,
    )
    sys.modules["selenium"].common = sys.modules["selenium.common"]
    sys.modules["selenium"].webdriver = sys.modules["selenium.webdriver"]
    sys.modules["selenium.common"].exceptions = exceptions
    _fake_module("selenium.webdriver.common.by", By=MagicMock())
    _fake_module("selenium.webdriver.common.action_chains", ActionChains=MagicMock())
    _fake_module("selenium.webdriver.common.keys", Keys=MagicMock())
    _fake_module("selenium.webdriver.support", expected_conditions=MagicMock())
    _fake_module("selenium.webdriver.support.ui", WebDriverWait=MagicMock())
    _fake_module("openai", OpenAI=MagicMock())

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.insert(0, root)


_install_fake_selenium()

import UnipusAI_Helper as H  # noqa: E402  （必须在上面的假模块之后导入）
from unipus_helper import accuracy_control  # noqa: E402
from unipus_helper import algo_bridge  # noqa: E402


class BridgeSwitch:
    """上下文管理器：临时把算法层关掉，验证"降级即回退"。"""

    def __enter__(self):
        self._saved = algo_bridge.HAS_ALGO
        algo_bridge.HAS_ALGO = False
        return self

    def __exit__(self, *exc_info):
        algo_bridge.HAS_ALGO = self._saved
        return False


class BridgeAvailabilityTests(unittest.TestCase):
    def test_bridge_reports_available(self):
        """接线后 HAS_ALGO 必须是 True，状态行也必须说"已接入"。"""
        self.assertTrue(algo_bridge.HAS_ALGO, "算法层没接上，先看 algo_bridge.describe()")
        line = H._bridge_status_line()
        self.assertIn("算法层", line)
        self.assertIn("接入", line)

    def test_bridge_is_optional(self):
        """桥关掉时不要抛异常 —— 所有调用点都必须能安静地回落。"""
        with BridgeSwitch():
            self.assertIsNone(H._bridge_call("overlap", {"a"}, "a"))
        self.assertIsNone(H._bridge_call("no_such_function_name", 1))


class TextOverlapTests(unittest.TestCase):
    """``_text_overlap``：英文一个字不改，中文从"恒为 0"变成"能算"。"""

    @staticmethod
    def _local(reference, text):
        """接线前的实现（逐字抄自 git 历史），用来钉"英文不变"。"""
        import re
        tokens = {w for w in re.findall(r"[A-Za-z]{5,}", (text or "").lower())}
        if not reference or not tokens:
            return 0.0
        return len(reference & tokens) / max(1, len(reference))

    def test_english_unchanged(self):
        reference = {"museum", "closed", "yesterday"}
        text = "The museum was closed yesterday, so we went home."
        self.assertEqual(H.AISolver._text_overlap(reference, text),
                         self._local(reference, text))

    def test_chinese_no_longer_zero(self):
        reference = {"博物", "馆"}
        text = "我们去了科学博物馆"
        self.assertGreater(H.AISolver._text_overlap(reference, text), 0.0)

    def test_chinese_zero_when_bridge_off(self):
        with BridgeSwitch():
            self.assertEqual(H.AISolver._text_overlap({"博物", "馆"}, "我们去了科学博物馆"), 0.0)

    def test_empty_reference_stays_zero(self):
        self.assertEqual(H.AISolver._text_overlap(set(), "anything"), 0.0)


class MatchOptionTests(unittest.TestCase):
    """``_match_to_option``：老分支行为不变，只在本地认不出时兜一次。"""

    def setUp(self):
        self.executor = H.AnswerExecutor.__new__(H.AnswerExecutor)

    def test_exact_and_prefix_paths_unchanged(self):
        # 逐字命中：回选项原文（is_phrase_mode=False + allow_rewrite=True 的默认口径）
        self.assertEqual(self.executor._match_to_option("Banana", ["Apple", "Banana"], False), "Banana")
        # 复数变形分支本来回的就是"答案原文"而不是选项原文 —— 这是接线前的既有语义，
        # 接线后必须一模一样（桥在这里给的是同一个串，所以两种实现看不出差别）
        self.assertEqual(self.executor._match_to_option("bananas", ["Apple", "Banana"], False), "bananas")
        self.assertIsNone(self.executor._match_to_option("zzz", ["Apple", "Banana"], False))

    def test_last_chance_after_local_failure(self):
        """空格外加冠词差异：本地前缀比对必然失手，算法层的归一化能认出来。"""
        options = ["The old man", "A young girl"]
        self.assertIsNone(self._local_call("the   old   man", options, allow_rewrite=False),
                          "本地实现本该认不出，这说明测试用例失去了意义")
        matched = self.executor._match_to_option("the   old   man", options, False)
        self.assertIn(matched, options)

    def test_last_chance_off_when_bridge_disabled(self):
        options = ["The old man", "A young girl"]
        with BridgeSwitch():
            self.assertIsNone(self.executor._match_to_option("the   old   man", options, False))

    def _local_call(self, answer, options, allow_rewrite=True):
        """临时关桥模拟"接线前"，拿到旧行为做对照。"""
        with BridgeSwitch():
            return self.executor._match_to_option(answer, options, False,
                                                 allow_rewrite=allow_rewrite)


class ReorderTests(unittest.TestCase):
    """``_reorder_sorting_by_transcript``：按字幕时间轴重排，认不出就原样返回。"""

    TRANSCRIPT = (
        "1\n00:00:00,000 --> 00:00:02,000\nWe went on Tuesday.\n\n"
        "2\n00:00:02,000 --> 00:00:04,000\nWe visited the science museum.\n\n"
        "3\n00:00:04,000 --> 00:00:06,000\nThe museum was closed."
    )

    def setUp(self):
        self.solver = H.AISolver.__new__(H.AISolver)
        self.solver._material_corpus = lambda: self.TRANSCRIPT
        self.question = H.Question(
            number=1, text="Put the sentences in order", q_type=H.QuestionType.SORTING,
            element=None,
            options=[H.Option(letter, text, None) for letter, text in (
                ("A", "The museum was closed."),
                ("B", "We went on Tuesday."),
                ("C", "We visited the science museum."),
            )],
        )

    def test_reorder_follows_transcript(self):
        self.assertEqual(self.solver._reorder_sorting_by_transcript(self.question, ["A", "B", "C"]),
                         ["B", "C", "A"])

    def test_already_correct_order_is_untouched(self):
        self.assertEqual(self.solver._reorder_sorting_by_transcript(self.question, ["B", "C", "A"]),
                         ["B", "C", "A"])

    def test_local_path_still_reorders(self):
        """桥关掉时本地那套"在语料里 find 位置"照样能排 —— 桥是"先来"，不是"唯一"。

        这条用例的价值是钉住"降级后不会更差"：同一份语料两种实现给出同一个顺序。
        """
        with BridgeSwitch():
            self.assertEqual(self.solver._reorder_sorting_by_transcript(self.question, ["A", "B", "C"]),
                             ["B", "C", "A"])

    def test_returns_input_when_transcript_missing(self):
        self.solver._material_corpus = lambda: ""
        self.assertEqual(self.solver._reorder_sorting_by_transcript(self.question, ["A", "B", "C"]),
                         ["A", "B", "C"])


class AnswerApiAlignTests(unittest.TestCase):
    """``_answer_api_align``：内容打分对齐优先，桥不可用时回到"数个数"。"""

    ITEMS = [
        {"answer": json.dumps({"children": [{"answers": ["C"]}]})},
        {"answer": json.dumps({"children": [{"answers": ["A"]}]})},
    ]

    def setUp(self):
        self.solver = H.AISolver.__new__(H.AISolver)
        self.question = H.Question(
            number=1, text="Which fruit is yellow?", q_type=H.QuestionType.SINGLE_CHOICE,
            element=None,
            options=[H.Option("A", "Banana", None), H.Option("B", "Cherry", None),
                     H.Option("C", "Grape", None)],
        )

    def test_bridge_aligns_by_content(self):
        provider = SimpleNamespace(items=self.ITEMS)
        aligned = self.solver._answer_api_align(provider, [self.question])
        self.assertIsNotNone(aligned)
        index, converted = aligned
        self.assertEqual(index, 0)
        self.assertEqual(len(converted), 1)

    def test_group_index_skips_bridge(self):
        """调用方指定了大题下标时不许让桥改判 —— 这条是上游既有契约（group_index=1）。"""
        provider = SimpleNamespace(
            items=self.ITEMS,
            answers_for=lambda idx, count: (idx, [["B"]]),
        )
        aligned = self.solver._answer_api_align(provider, [self.question], group_index=1)
        self.assertIsNotNone(aligned)
        index, converted = aligned
        self.assertEqual(index, 1, "桥抢了 group_index 的活，老契约被改掉了")
        self.assertEqual(len(converted), 1)

    def test_bridge_ignored_without_items(self):
        provider = SimpleNamespace()
        self.assertIsNone(self.solver._bridge_align_page(provider, [self.question], None))

    def test_fallback_to_count_when_bridge_disabled(self):
        provider = SimpleNamespace(
            items=self.ITEMS,
            peek_aligned=lambda count, lookahead=2: (1, [["A"]]),
        )
        with BridgeSwitch():
            aligned = self.solver._answer_api_align(provider, [self.question])
        self.assertIsNotNone(aligned)
        index, converted = aligned
        self.assertEqual(index, 1)
        self.assertEqual(len(converted), 1)


class AccuracyKindsTests(unittest.TestCase):
    """``plan_wrong_indices(kinds=...)``：按题型挑错，数量仍由 target 决定。"""

    KINDS = ["single_choice"] * 5 + ["text_blanks"] * 3 + ["sorting"] * 2

    def test_kind_aware_pick_keeps_count(self):
        import random
        controller = accuracy_control.AccuracyController(80.0, 80.0, rng=random.Random(7))
        wrong, rate = controller.plan_wrong_indices(10, kinds=self.KINDS)
        self.assertEqual(len(wrong), 2)
        self.assertAlmostEqual(rate, 0.8)

    def test_without_kinds_is_plain_sampling(self):
        import random
        controller = accuracy_control.AccuracyController(80.0, 80.0, rng=random.Random(7))
        wrong, _ = controller.plan_wrong_indices(10)
        self.assertEqual(len(wrong), 2)

    def test_bridge_disabled_same_count(self):
        import random
        controller = accuracy_control.AccuracyController(80.0, 80.0, rng=random.Random(7))
        with BridgeSwitch():
            wrong, _ = controller.plan_wrong_indices(10, kinds=self.KINDS)
        self.assertEqual(len(wrong), 2)

    def test_letter_blank_heuristic(self):
        self.assertTrue(accuracy_control._looks_like_letter_blank("A"))
        self.assertTrue(accuracy_control._looks_like_letter_blank("Banana"))
        self.assertFalse(accuracy_control._looks_like_letter_blank("the old man"))


if __name__ == "__main__":
    unittest.main()
