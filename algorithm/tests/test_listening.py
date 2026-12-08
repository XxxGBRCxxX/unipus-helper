"""listening.py 的单元测试：锚定 / 排序 / 词形 / 对齐闸门 / 边界。

跑法（在 algorithm 目录下）：
    python -m unittest tests.test_listening -v

设计原则：每个用例钉住一条"不许退让"的语义，而不是钉住某个实现细节。
尤其是"没出现的选项不许被排到前面"这条 —— 它是排序题正确率的地板。
"""

import unittest

from unipus_algorithm.listening import (
    ALIGN_MIN,
    Anchored,
    align_score,
    anchor,
    check_option_presence,
    fill_form_variants,
    normalize_transcript,
    order_by_transcript,
    pick_form,
    reorder,
)
from unipus_algorithm.model import KIND_SINGLE, Question


class NormalizeTranscriptTest(unittest.TestCase):
    """转写归一化：软换行、说话人、时间戳、空白、大小写。"""

    def test_soft_hyphen_and_speaker(self):
        """连字符软换行要合回一个词；行首说话人标记要去掉。"""
        raw = "Speaker 1: [00:12] Our topic is the envi-\nronment, right?"
        self.assertEqual(normalize_transcript(raw), "our topic is the environment, right?")

    def test_timestamps_removed(self):
        """SRT 时间轴整行、方括号时间戳、行首裸时间戳都要清掉。"""
        raw = (
            "00:00:01,000 --> 00:00:04,000\n"
            "Good morning, everyone.\n"
            "[00:05] Let's begin.\n"
            "00:00:07,000 --> 00:00:09,000\n"
        )
        self.assertEqual(normalize_transcript(raw), "good morning, everyone. let's begin.")

    def test_empty_and_plain(self):
        """None / 纯空白回空串（不能抛）；普通文本只做折叠与降小写。"""
        self.assertEqual(normalize_transcript(None), "")
        self.assertEqual(normalize_transcript("   \n\t "), "")
        self.assertEqual(normalize_transcript("  Hello   WORLD  "), "hello world")


class AnchorTest(unittest.TestCase):
    """锚定：精确优先、重复取首现、错词走模糊、没出现就老实说没出现。"""

    def test_exact_takes_first_occurrence(self):
        """同一个词出现两次，位置必须取第一次（不是最近一次）。"""
        transcript = "the bank is closed. the bank opens at nine."
        norm = normalize_transcript(transcript)
        result = anchor("bank", transcript)
        self.assertTrue(result.hit)
        self.assertEqual(result.position, norm.find("bank"))
        self.assertLess(result.position, norm.find("bank", result.position + 1))

    def test_option_letter_prefix_stripped(self):
        """'B. xxx' 要能命中 xxx；前缀字母不能被当成正文。"""
        transcript = "the meeting started at nine and then he left."
        result = anchor("B. the meeting started at nine", transcript)
        self.assertTrue(result.hit)
        self.assertEqual(result.position, 0)

    def test_word_starting_with_letter_is_not_eaten(self):
        """回归：以单个字母开头的普通单词不能被当成选项前缀吃掉。

        text.clean_option_text("apple pie") 会得到 "pple pie"（本模块刻意不用它），
        若这里失败，说明有人把 _option_query 换回了 clean_option_text。
        """
        transcript = "today we ate an apple pie for lunch."
        result = anchor("apple pie", transcript)
        self.assertTrue(result.hit, "apple pie 的 a 被当成选项前缀吃掉了")
        self.assertGreaterEqual(result.position, 0)

    def test_fuzzy_misspelled_word(self):
        """转写把一个词听错时，整句仍然要认出来（位置 = 窗口起点）。"""
        transcript = "we must protect the enviroment for our children"
        result = anchor("we must protect the environment", transcript)
        self.assertTrue(result.hit, f"错词整句没认出来，score={result.score:.3f}")
        self.assertEqual(result.position, 0)

    def test_fuzzy_threshold_is_respected(self):
        """fuzzy 是闸门：抬到 0.99 就该判未命中，放松到 0.5 又该命中。"""
        transcript = "we must protect the enviroment for our children"
        strict = anchor("we must protect the environment", transcript, fuzzy=0.99)
        loose = anchor("we must protect the environment", transcript, fuzzy=0.5)
        self.assertFalse(strict.hit)
        self.assertTrue(loose.hit)

    def test_missing_option_is_not_a_hit(self):
        """转写里完全没有的选项：position=-1、hit=False，分数再低也不能算命中。"""
        result = anchor("zebra crossing rules", "the bank is closed. the bank opens at nine.")
        self.assertFalse(result.hit)
        self.assertEqual(result.position, -1)
        self.assertLess(result.score, 0.82)

    def test_chinese_option_anchors(self):
        """中文选项也要能锚定（tokens 对中文按单字切，走子串这条路）。"""
        transcript = "主持人：他每天早上骑自行车去学校，然后开始学习。"
        norm = normalize_transcript(transcript)
        result = anchor("骑自行车去学校", transcript)
        self.assertTrue(result.hit)
        self.assertEqual(result.position, norm.find("骑自行车去学校"))

    def test_chinese_missing_option(self):
        """中文里没有的短语不能因为"有几个字出现过"就算命中。"""
        transcript = "他每天早上骑自行车去学校。"
        result = anchor("骑马上学", transcript)
        self.assertFalse(result.hit)
        self.assertEqual(result.position, -1)

    def test_empty_query_and_transcript(self):
        """空查询、空转写都回未命中，不抛异常。"""
        self.assertFalse(anchor("", "any transcript here").hit)
        empty = anchor("apple", "")
        self.assertFalse(empty.hit)
        self.assertEqual(empty.position, -1)
        self.assertIsInstance(empty, Anchored)


class OrderTest(unittest.TestCase):
    """排序：命中按首现升序在前，未命中保序垫后，证据不足就原样返回。"""

    OPTIONS = [
        "and then he left",
        "the meeting started at nine",
        "a completely unrelated sentence",
        "finally everybody agreed",
    ]
    TRANSCRIPT = "the meeting started at nine. and then he left. finally everybody agreed."

    def test_order_follows_transcript(self):
        """三条都出现：顺序按转写首现位置。[未命中] 必须在最后。"""
        order = order_by_transcript(self.OPTIONS, self.TRANSCRIPT)
        self.assertEqual(order, [1, 0, 3, 2])
        self.assertNotIn(2, order[:3], "没出现的选项被排到前面了")

    def test_missing_option_stays_last(self):
        """单独再钉一次：没出现的那条就是最后一个，且前面三条一个不少。"""
        order = order_by_transcript(self.OPTIONS, self.TRANSCRIPT)
        self.assertEqual(order[-1], 2)
        self.assertEqual(sorted(order), [0, 1, 2, 3])

    def test_fewer_than_two_hits_keeps_original(self):
        """只有一条证据时不排序：顺序信息不足，硬排只会把页面顺序搞乱。"""
        options = ["the meeting started at nine", "zzz qqq rrr"]
        self.assertEqual(order_by_transcript(options, "the meeting started at nine."), [0, 1])
        flipped = ["zzz qqq rrr", "the meeting started at nine"]
        self.assertEqual(order_by_transcript(flipped, "the meeting started at nine."), [0, 1])

    def test_empty_and_single_option(self):
        """空选项表回空表；单个选项原样回 [0]（不炸）。"""
        self.assertEqual(order_by_transcript([], "anything"), [])
        self.assertEqual(order_by_transcript(["only one"], "only one is here"), [0])

    def test_reorder_returns_texts(self):
        """reorder 返回重排后的原文；不归一化、不改入参。"""
        options = ["second sentence here", "first sentence here"]
        snapshot = list(options)
        transcript = "first sentence here. second sentence here."
        self.assertEqual(reorder(options, transcript), ["first sentence here", "second sentence here"])
        self.assertEqual(options, snapshot)

    def test_check_option_presence(self):
        """存在性检查只回布尔，供调用方给用户"这几条没在音频里"的提示。"""
        flags = check_option_presence(
            ["the bank is closed", "zebra crossing rules"], "the bank is closed today"
        )
        self.assertEqual(flags, [True, False])
        self.assertEqual(check_option_presence([], "anything"), [])


class FormVariantsTest(unittest.TestCase):
    """词形候选：拼法覆盖 + 上下文排序 + 去重 + 不改入参。"""

    def test_study_forms(self):
        """契约用例：study 必须给出 studies / studied / studying，原形排第一。"""
        variants = fill_form_variants("study")
        for expected in ("studies", "studied", "studying"):
            self.assertIn(expected, variants)
        self.assertEqual(variants[0], "study")
        self.assertEqual(len(variants), len(set(variants)), "候选表里有重复")

    def test_doubling_forms(self):
        """CVC 结尾要出双写（stopped / stopping），且正确拼法排在错误拼法前面。"""
        variants = fill_form_variants("stop")
        self.assertIn("stopped", variants)
        self.assertIn("stopping", variants)
        self.assertLess(variants.index("stopped"), variants.index("stoped"))

    def test_context_be_present_promotes_ing(self):
        """上下文有 is/are/was/be 时，-ing/-ed 提到前面（is -> 进行时优先）。"""
        self.assertEqual(fill_form_variants("study", "she is ___ now")[0], "studying")
        self.assertEqual(fill_form_variants("study", "they were ___ hard")[0], "studied")

    def test_context_perfect_and_infinitive(self):
        """have/has/had -> -ed 提前；to -> 原形提前。"""
        self.assertEqual(fill_form_variants("study", "she has ___ hard")[0], "studied")
        self.assertEqual(fill_form_variants("study", "she wants to ___")[0], "study")

    def test_phrase_and_non_alpha_pass_through(self):
        """多词短语与非纯字母答案不给造形态（否则会出 give uped 这种噪声）。"""
        self.assertEqual(fill_form_variants("give up"), ["give up"])
        self.assertEqual(fill_form_variants("3"), ["3"])
        self.assertEqual(fill_form_variants(""), [])

    def test_case_preserved(self):
        """首字母大写的答案，变形的首字母也要大写。"""
        self.assertEqual(fill_form_variants("Study", "")[0], "Study")
        self.assertIn("Studied", fill_form_variants("Study", ""))


class PickFormTest(unittest.TestCase):
    """词形定夺：转写里的精确出现是硬证据，没有证据就别装。"""

    def test_prefers_form_seen_in_transcript(self):
        """转写里是 studying，就选 studying（并且不能误判成"原形已出现"）。"""
        word, confidence = pick_form("study", "she is ___ now", "she is studying english")
        self.assertEqual(word, "studying")
        self.assertAlmostEqual(confidence, 0.9)

    def test_original_present(self):
        """原形本身就在转写里出现 -> 回原形，置信度 0.95（最高）。"""
        word, confidence = pick_form("study", "we ___ english", "we study english every day")
        self.assertEqual(word, "study")
        self.assertAlmostEqual(confidence, 0.95)

    def test_no_evidence_falls_back_to_guess(self):
        """一个候选都没出现 -> 按顺序取第一个，置信度 0.5（只作提示）。"""
        word, confidence = pick_form("study", "", "quantum physics is hard")
        self.assertEqual(word, "study")
        self.assertAlmostEqual(confidence, 0.5)

    def test_empty_transcript_keeps_original(self):
        """没有转写就一个字都不改，置信度 0。"""
        self.assertEqual(pick_form("study", "she is ___ now", ""), ("study", 0.0))
        self.assertEqual(pick_form("study", "", None), ("study", 0.0))

    def test_empty_answer(self):
        """空答案回空串 + 0 置信度。"""
        self.assertEqual(pick_form("", "", "anything"), ("", 0.0))


class AlignScoreTest(unittest.TestCase):
    """对齐闸门：这段转写到底是不是这道题的音频。"""

    def test_matching_question_passes_gate(self):
        """题干 + 三条选项都能对上 -> 分数过闸门。"""
        question = Question(
            index=0,
            kind=KIND_SINGLE,
            prompt="What did the man buy?",
            options=["a book", "a pen", "a desk", "a bike"],
        )
        score = align_score(question, "the man bought a book, a pen and a desk yesterday")
        self.assertGreaterEqual(score, ALIGN_MIN, f"对上了却没过闸门，score={score:.3f}")
        self.assertLessEqual(score, 1.0)

    def test_unrelated_transcript_fails_gate(self):
        """完全不相干的转写 -> 低于 0.35，调用方据此判定"不是这道题"。"""
        question = Question(
            index=0,
            kind=KIND_SINGLE,
            prompt="What did the man buy?",
            options=["a book", "a pen", "a desk", "a bike"],
        )
        score = align_score(question, "heavy rain is expected in the north tomorrow")
        self.assertLess(score, ALIGN_MIN, f"不相干却过了闸门，score={score:.3f}")

    def test_single_sided_weights(self):
        """没有选项时全给题干；没有题干时全给选项（否则永远过不了闸门）。"""
        prompt_only = Question(index=1, prompt="What did the man buy?")
        self.assertAlmostEqual(align_score(prompt_only, "the man bought a book"), 1.0 / 3.0, places=6)
        options_only = Question(index=2, options=["a book"])
        self.assertAlmostEqual(align_score(options_only, "a book"), 1.0)

    def test_empty_transcript(self):
        """空转写的吻合度恒为 0（而不是 0.5 这种"看起来还行"）。"""
        question = Question(index=0, prompt="What did the man buy?", options=["a book"])
        self.assertEqual(align_score(question, ""), 0.0)


class EmptyTranscriptTest(unittest.TestCase):
    """空转写：所有出口都要老实说"没证据"。"""

    def test_all_outputs_degrade_safely(self):
        options = ["a book", "a pen"]
        self.assertEqual(order_by_transcript(options, ""), [0, 1])
        self.assertEqual(reorder(options, ""), options)
        self.assertEqual(check_option_presence(options, ""), [False, False])
        for item in options:
            self.assertFalse(anchor(item, "").hit)
            self.assertEqual(anchor(item, "").position, -1)


class LongTranscriptTest(unittest.TestCase):
    """超长转写（>20 万字符）：剪枝之后仍然要准。

    这里只断言正确性，不写时间断言 —— 计时阈值在慢机器上会假红，
    剪枝本身由实现保证（见模块 docstring 的复杂度段落）。
    """

    def test_finds_tail_phrase_in_huge_transcript(self):
        filler = "lorem ipsum dolor sit amet consectetur adipiscing elit "
        body = filler * 4000                      # 220,000 字符
        tail = "the unique landmark phrase appears here. "
        transcript = body + tail + body[:1000]
        result = anchor("the unique landmark phrase", transcript)
        self.assertTrue(result.hit)
        self.assertGreater(result.position, 199_999)
        self.assertEqual(result.position, len(body))

    def test_missing_phrase_in_huge_transcript(self):
        """超长转写里找不到的选项也要干脆回 -1（不做全量滑窗）。"""
        filler = "lorem ipsum dolor sit amet consectetur adipiscing elit "
        transcript = filler * 4000 + "the unique landmark phrase appears here."
        result = anchor("no such phrase anywhere at all", transcript)
        self.assertFalse(result.hit)
        self.assertEqual(result.position, -1)


class PurityTest(unittest.TestCase):
    """纯函数：不修改入参、可重复调用。"""

    def test_inputs_are_not_mutated(self):
        options = ["a book", "a pen"]
        snapshot = list(options)
        order_by_transcript(options, "a book and a pen")
        check_option_presence(options, "a book and a pen")
        reorder(options, "a book and a pen")
        self.assertEqual(options, snapshot)

    def test_repeat_calls_are_stable(self):
        self.assertEqual(fill_form_variants("study", "is"), fill_form_variants("study", "is"))
        first = order_by_transcript(["a book", "a pen"], "a book and a pen")
        second = order_by_transcript(["a book", "a pen"], "a book and a pen")
        self.assertEqual(first, second)


class KeywordTierTest(unittest.TestCase):
    """第二档证据（内容词覆盖）：选项是转写的改写时还能不能排顺序。

    这一档存在的唯一理由：听力排序题的选项基本都是改写，整句相似度过不了 0.82，
    没有这一档就等于"排序题永远退回页面原顺序"，做了等于没做。
    但要守住两条：改写命中只给软证据（score < 1.0），判对错仍然走严格模式。
    """

    TRANSCRIPT = (
        "Speaker 1: [00:00] Our first stop is the science museum.\n"
        "00:00:12,000 --> 00:00:15,000\n"
        "It is closed on Mondays, so we went on Tuesday."
    )

    def test_paraphrased_options_are_ordered_by_first_keyword(self):
        options = [
            "We went on Tuesday.",
            "We visited the science museum.",
            "The museum was closed.",
        ]
        # 转写顺序：science museum(22) -> closed(30 一带) -> Tuesday(66)
        self.assertEqual(order_by_transcript(options, self.TRANSCRIPT), [1, 2, 0])

    def test_paraphrase_scores_below_exact_hit(self):
        exact = anchor("We went on Tuesday.", self.TRANSCRIPT, keyword=True)
        rewrite = anchor("We visited the science museum.", self.TRANSCRIPT, keyword=True)
        self.assertTrue(exact.hit)
        self.assertEqual(exact.score, 1.0)
        self.assertTrue(rewrite.hit)
        self.assertLess(rewrite.score, 1.0)
        self.assertGreaterEqual(rewrite.score, 0.55)

    def test_strict_mode_still_refuses_paraphrase(self):
        """改写的选项在严格模式下不得命中 —— 判对错/改填空词形不能被它顶动。"""
        self.assertFalse(anchor("We visited the science museum.", self.TRANSCRIPT).hit)
        self.assertEqual(check_option_presence(["We went on Tuesday."], self.TRANSCRIPT), [True])

    def test_single_keyword_is_not_enough(self):
        """只撞上一个内容词不算命中（防止 "Tuesday" 这种词把无关选项顶上去）。"""
        self.assertFalse(anchor("Tuesday is a day", self.TRANSCRIPT, keyword=True).hit)

    def test_coverage_gate_rejects_unrelated_sentence(self):
        """覆盖率不到一半：讲的根本不是同一件事。"""
        self.assertFalse(
            anchor("The science teacher graded the papers.", self.TRANSCRIPT, keyword=True).hit
        )

    def test_keyword_hit_keeps_every_option_visible(self):
        """命中之后不能把未命中的选项丢掉：排序必须是一个完整排列。"""
        options = ["We went on Tuesday.", "We visited the science museum.",
                   "The museum was closed.", "Completely unrelated remark."]
        order = order_by_transcript(options, self.TRANSCRIPT)
        self.assertEqual(sorted(order), [0, 1, 2, 3])


if __name__ == "__main__":
    unittest.main()
