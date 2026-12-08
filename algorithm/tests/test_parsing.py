"""answer_parsing 的回归测试：把"AI 说什么我们就填什么"拦在解析层。

每条用例都取自上游真实踩过的格式（含上游 Uer 脚本里那支走不到的分支、NealJun 的
`replace(" ","")`、Infinite 的 `replace(/(CC)/g,'C')` 修正）。
"""

from __future__ import annotations

import unittest

from unipus_algorithm import answer_parsing as parsing
from unipus_algorithm import model


def _q(kind, options=(), blanks=0, prompt="prompt"):
    return model.Question(0, kind, prompt, list(options), blanks=blanks)


class TestChoiceLetters(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(parsing.parse_choice_letters("A", 4).values, ["A"])

    def test_with_prefix_and_noise(self):
        self.assertEqual(parsing.parse_choice_letters("单选题：A。", 4).values, ["A"])
        self.assertEqual(parsing.parse_choice_letters("答案是 B", 4).values, ["B"])

    def test_multi_letters(self):
        self.assertEqual(parsing.parse_choice_letters("ACD", 4, multi=True).values, ["A", "C", "D"])
        self.assertEqual(parsing.parse_choice_letters("A, C", 4, multi=True).values, ["A", "C"])
        self.assertEqual(parsing.parse_choice_letters("A、C、D", 4, multi=True).values, ["A", "C", "D"])

    def test_multi_single_letter_polished_to_multi(self):
        got = parsing.parse_choice_letters("B", 4, multi=True)
        self.assertEqual(got.values, ["B"])

    def test_out_of_range_dropped(self):
        self.assertEqual(parsing.parse_choice_letters("E", 4).values, [])

    def test_dedup_and_sorted(self):
        self.assertEqual(parsing.parse_choice_letters("C,A,C", 4, multi=True).values, ["A", "C"])

    def test_garbage_returns_empty(self):
        self.assertEqual(parsing.parse_choice_letters("不知道", 4).values, [])
        self.assertFalse(parsing.parse_choice_letters("", 4))

    def test_letters_from_text_picks_leading_capital(self):
        # 上游 NealJun 的 `answers[0].replace(" ","")` 就是把 "A B" 压成 "AB"
        self.assertEqual(parsing.letters_from_text("A B", 4, multi=True), ["A", "B"])

    def test_confidence_high_for_clean(self):
        self.assertGreaterEqual(parsing.parse_choice_letters("A", 4).confidence, 0.95)
        self.assertLess(parsing.parse_choice_letters("嗯可能是 A 吧", 4).confidence, 0.9)


class TestTrueFalse(unittest.TestCase):
    def test_exact_english(self):
        self.assertEqual(parsing.parse_true_false("TRUE").values, ["T"])
        self.assertEqual(parsing.parse_true_false("false").values, ["F"])
        self.assertEqual(parsing.parse_true_false("T").values, ["T"])
        self.assertEqual(parsing.parse_true_false("F").values, ["F"])

    def test_chinese(self):
        self.assertEqual(parsing.parse_true_false("正确").values, ["T"])
        self.assertEqual(parsing.parse_true_false("错误").values, ["F"])
        self.assertEqual(parsing.parse_true_false("对").values, ["T"])
        self.assertEqual(parsing.parse_true_false("错").values, ["F"])

    def test_ambiguous_string_prefers_first_word(self):
        got = parsing.parse_true_false("T of F")
        self.assertEqual(got.values, ["T"])
        self.assertLess(got.confidence, 0.85)

    def test_garbage(self):
        self.assertEqual(parsing.parse_true_false("不知道").values, [])


class TestNumberedAndSorting(unittest.TestCase):
    def test_numbered_letters(self):
        self.assertEqual(parsing.parse_numbered_letters("1. A\n2. B", 3, 4), {0: "A", 1: "B"})

    def test_numbered_inline(self):
        self.assertEqual(parsing.parse_numbered_letters("1.B 2.C 3.D", 3, 4),
                         {0: "B", 1: "C", 2: "D"})

    def test_numbered_out_of_range_letter_skipped(self):
        self.assertEqual(parsing.parse_numbered_letters("1.A 2.E", 2, 4), {0: "A"})

    def test_sorting_letters(self):
        got = parsing.parse_sorting("BAC", 3)
        self.assertEqual(got.values, [1, 0, 2])
        self.assertEqual(got.kind, model.KIND_SORTING)

    def test_sorting_numbered(self):
        self.assertEqual(parsing.parse_sorting("1. C\n2. A\n3. B", 3).values, [2, 0, 1])

    def test_sorting_incomplete(self):
        got = parsing.parse_sorting("AC", 3)
        # 能确定的那两个位置照给（0 → A，2 → C），可信度降下来让调用方自己决定；
        # 原来一律回 [] 会让"三空只答出两个"整题作废。
        self.assertEqual(got.values, [0, 2])
        self.assertLess(got.confidence, 0.9)


class TestPairs(unittest.TestCase):
    def test_pairs_complete(self):
        got = parsing.parse_pairs("1-B\n2-A", 2, 2)
        self.assertEqual(got.values, [1, 0])

    def test_pairs_incomplete_marked(self):
        got = parsing.parse_pairs("1-B", 2, 2)
        self.assertEqual(got.values, [1, -1])
        self.assertIn("配对不全", got.note)
        self.assertLess(got.confidence, 0.6)

    def test_pairs_zero_based_input(self):
        self.assertEqual(parsing.parse_pairs("0->B\n1->A", 2, 2).values, [1, 0])


class TestBankedAndFill(unittest.TestCase):
    def test_banked_numbered(self):
        got = parsing.parse_banked("1. apple 2. pie", 2, ["apple", "pie", "cake"])
        self.assertEqual(got.values, ["apple", "pie"])

    def test_banked_newline(self):
        self.assertEqual(parsing.parse_banked("apple\npie", 2).values, ["apple", "pie"])

    def test_banked_pool_snaps_variant(self):
        got = parsing.parse_banked("apples\npies", 2, ["apple", "pie"])
        self.assertEqual(got.values, ["apple", "pie"])

    def test_banked_short(self):
        got = parsing.parse_banked("apple", 2)
        self.assertLess(len(got.values), 2)
        self.assertLess(got.confidence, 0.9)

    def test_fill_keeps_text(self):
        got = parsing.parse_fill_answers("apple pie", 1)
        self.assertEqual(got.values, ["apple pie"])

    def test_fill_splits_lines(self):
        self.assertEqual(parsing.parse_fill_answers("apple\npie", 2).values, ["apple", "pie"])

    def test_fill_strips_numbering(self):
        self.assertEqual(parsing.parse_fill_answers("1) apple\n2) pie", 2).values, ["apple", "pie"])


class TestReference(unittest.TestCase):
    def test_reference_block(self):
        text = ("参考文本\n1. The answer is A\n2. B\n3. C")
        self.assertEqual(parsing.parse_reference(text), ["A", "B", "C"])

    def test_reference_merged_lines(self):
        # Infinite 的 handleData 会把"续行"并到上一条；这里同一句被拆成两行
        text = "1. He is a\n2. doctor"
        self.assertEqual(parsing.parse_reference(text), ["He is a", "doctor"])

    def test_reference_double_c_fix(self):
        self.assertEqual(parsing.parse_reference("1. CC"), ["C"])

    def test_reference_empty(self):
        self.assertEqual(parsing.parse_reference(""), [])


class TestParseAnyDispatch(unittest.TestCase):
    def test_single_choice_prefers_option_text_match(self):
        q = _q(model.KIND_SINGLE, ["Apple pie", "Banana", "Cherry"])
        got = parsing.parse_any(q, "Banana")
        self.assertEqual(parsing.to_letters(q, got.values), ["B"])

    def test_single_choice_with_letter(self):
        q = _q(model.KIND_SINGLE, ["Apple", "Banana"])
        self.assertEqual(parsing.parse_any(q, "C").values, [])

    def test_multi(self):
        q = _q(model.KIND_MULTI, ["a", "b", "c", "d"])
        self.assertEqual(parsing.parse_any(q, "A、D").values, ["A", "D"])

    def test_true_false(self):
        q = _q(model.KIND_TF, ["True", "False"])
        self.assertEqual(parsing.parse_any(q, "错误").values, ["F"])

    def test_banked_uses_options_pool(self):
        q = _q(model.KIND_BANKED, ["apple", "pie", "cake"], blanks=2)
        self.assertEqual(parsing.parse_any(q, "1.apple 2.pie", q.options).values,
                         ["apple", "pie"])

    def test_sorting(self):
        q = _q(model.KIND_SORTING, ["first", "second", "third"])
        self.assertEqual(parsing.parse_any(q, "CAB").values, [2, 0, 1])

    def test_pairs(self):
        q = _q(model.KIND_PAIRS, ["x", "y"], blanks=2)
        self.assertEqual(parsing.parse_any(q, "1-A 2-B").values, [0, 1])

    def test_short_answer_passthrough(self):
        q = _q(model.KIND_SHORT)
        got = parsing.parse_any(q, "  Hello there.  ")
        # 主观题只做首尾空白裁剪；句末标点属于答案正文，不丢
        self.assertEqual(got.values, ["Hello there."])

    def test_describe_mentions_kind(self):
        q = _q(model.KIND_SINGLE, ["a", "b"])
        self.assertIn("single", parsing.describe(parsing.parse_any(q, "A")))

    def test_to_letters_for_sorting_returns_flags(self):
        q = _q(model.KIND_SORTING, ["a", "b", "c"])
        self.assertEqual(parsing.to_letters(q, ["2", "0", "1"]), [])


if __name__ == "__main__":
    unittest.main()
