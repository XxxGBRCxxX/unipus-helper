"""text 模块的回归测试：归一化、相似度、切词与签名。

这些函数被三个下游同时依赖（选项贴合、题库检索、听力转写对齐），任何一处行为漂移都会
静默降低命中率 —— 所以宁可断言得细一点。
"""

from __future__ import annotations

import unittest

from unipus_algorithm import text


class TestNormalize(unittest.TestCase):
    def test_halfwidth(self):
        self.assertEqual(text.to_halfwidth("ＡＢＣ１２３"), "ABC123")
        self.assertEqual(text.to_halfwidth("（Ａ）"), "(A)")
        # 中文标点不动：换了反而会让"看起来一样"的题目算成不同题
        # to_halfwidth 就是 NFKC：全角逗号/感叹号/问号转半角，"。"（句号）不是兼容字符，原样保留
        self.assertEqual(text.to_halfwidth("，。！？"), ",。!?")

    def test_strip_html(self):
        self.assertEqual(text.strip_html("<p>Hello&nbsp;<b>World</b></p>"), "Hello World")
        self.assertEqual(text.strip_html("a &amp; b &lt;c&gt;"), "a & b <c>")
        self.assertEqual(text.strip_html(None), "")

    def test_normalize_collapses_and_lowers(self):
        self.assertEqual(text.normalize_text("  Apple   Pie !!! "), "apple pie !!!")
        self.assertEqual(text.normalize_text("Apple Pie", keep_punct=False), "apple pie")

    def test_normalize_keeps_chinese(self):
        self.assertEqual(text.normalize_text("无无距离，呵呵"), "无无距离,呵呵")

    def test_normalize_idempotent(self):
        once = text.normalize_text("Unit 1  Lesson  2：Hello!")
        self.assertEqual(text.normalize_text(once), once)

    def test_strip_all_drops_spaces_and_punct(self):
        # strip_all 是"只留字母数字"，字母大小写原样保留（选项指纹要用大小写区分）
        self.assertEqual(text.strip_all(" A. B "), "AB")


class TestSimilarity(unittest.TestCase):
    def test_identical_is_one(self):
        self.assertEqual(text.similarity("Apple pie", "apple pie"), 1.0)
        self.assertEqual(text.similarity("", ""), 1.0)

    def test_unrelated_is_low(self):
        self.assertLess(text.similarity("apple pie", "banana split"), 0.35)

    def test_partial_overlap_is_between(self):
        score = text.similarity("apple pie is tasty", "apple pie")
        self.assertGreater(score, 0.5)
        self.assertLess(score, 1.0)

    def test_levenshtein_and_ratio(self):
        self.assertEqual(text.levenshtein("kitten", "sitting"), 3)
        self.assertAlmostEqual(text.edit_ratio("abc", "abc"), 1.0)
        self.assertLess(text.edit_ratio("abc", "abd"), 1.0)

    def test_dice_symmetric(self):
        self.assertAlmostEqual(text.dice("hello world", "hello there"),
                               text.dice("hello there", "hello world"))
        self.assertEqual(text.dice("", "abc"), 0.0)

    def test_dice_identical_bigrams(self):
        self.assertEqual(text.dice("apple", "apple"), 1.0)

    def test_jaccard_ignores_order(self):
        self.assertEqual(text.jaccard("apple pie", "pie apple"), 1.0)

    def test_coverage(self):
        self.assertEqual(text.coverage("apple pie", "we like the apple pie here"), 1.0)
        self.assertEqual(text.coverage("apple pie", "banana split"), 0.0)
        self.assertEqual(text.coverage("", "anything"), 0.0)

    def test_similarity_matrix_shape(self):
        matrix = text.similarity_matrix(["a b", "c d"], ["a b"])
        self.assertEqual([row[0] for row in matrix][0], 1.0)
        self.assertEqual(len(matrix), 2)


class TestHelpers(unittest.TestCase):
    def test_tokens_drop_stopwords_and_single_letters(self):
        got = text.tokens("The apple is in a pie")
        self.assertIn("apple", got)
        self.assertIn("pie", got)
        self.assertNotIn("the", got)
        self.assertNotIn("is", got)

    def test_tokens_chinese_split_by_char(self):
        got = text.tokens("苹果派", drop_stopwords=False)
        self.assertEqual(got, ["苹", "果", "派"])

    def test_keyword_set(self):
        self.assertEqual(text.keyword_set("apple apple pie"), {"apple", "pie"})

    def test_signature_is_stable_and_short(self):
        first = text.signature("Unit 1", "Hello")
        self.assertEqual(first, text.signature("Unit 1", "Hello"))
        self.assertNotEqual(first, text.signature("Unit 1", "Goodbye"))
        self.assertEqual(len(first), 12)

    def test_dedupe_keep_order_case_insensitive(self):
        self.assertEqual(text.dedupe_keep_order(["a", "A", "b", " b "]), ["a", "b"])

    def test_split_numbered(self):
        self.assertEqual(text.split_numbered("1. A\n2) B\n3、C"), [(1, "A"), (2, "B"), (3, "C")])
        self.assertEqual(text.split_numbered("没有编号"), [])

    def test_option_letter_only_when_whole_string(self):
        self.assertEqual(text.option_letter("C"), "C")
        self.assertEqual(text.option_letter("(c)"), "C")
        self.assertEqual(text.option_letter("C."), "C")
        # 带了内容就不算"选项字母"，避免把 "C. Cherry" 误当字母丢掉正文
        self.assertEqual(text.option_letter("C. Cherry"), "")

    def test_clean_option_text(self):
        self.assertEqual(text.clean_option_text("D.  Durian "), "durian")
        self.assertEqual(text.clean_option_text(""), "")


class TestBigrams(unittest.TestCase):
    def test_bigrams_of_short_string(self):
        # bigrams 回 list（保序去重），不是 set —— 调用方要按位置取用
        self.assertEqual(text.bigrams("a"), ["a"])
        self.assertEqual(text.bigrams("ab"), ["ab"])

    def test_bigrams_count(self):
        self.assertEqual(text.bigrams("abc"), ["ab", "bc"])


if __name__ == "__main__":
    unittest.main()
