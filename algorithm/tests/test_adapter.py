"""上游适配层（`unipus_algorithm/adapter.py`）的测试。

这些用例全部用"假上游对象"驱动 —— 不 import Selenium、不需要浏览器：
适配层本来就是靠鸭子类型工作的，能用假对象测，就说明它没有被上游的具体实现绑住。
"""

from __future__ import annotations

import unittest

from unipus_algorithm import adapter, model, official


class FakeOption:
    def __init__(self, letter: str, text: str) -> None:
        self.letter = letter
        self.text = text


class FakeQuestion:
    def __init__(self, number=1, text="q", q_type="SINGLE_CHOICE", options=(),
                 inputs=(), blank_count=0, directions=""):
        self.number = number
        self.text = text
        self.q_type = q_type
        self.options = [FakeOption(letter, text_) for letter, text_ in options]
        self.inputs = list(inputs)
        self.blank_count = blank_count
        self.directions = directions


class FakeEnum:
    """模拟 `QuestionType.SINGLE_CHOICE`：有 `.name`，`str()` 是 `QuestionType.SINGLE_CHOICE`。"""

    def __init__(self, name: str) -> None:
        self.name = name

    def __str__(self) -> str:
        return f"QuestionType.{self.name}"


class FakeResult:
    def __init__(self, group_index, values, accepted=True):
        self.group_index = group_index
        self.values = values
        self.accepted = accepted


class KindMappingTest(unittest.TestCase):
    def test_choice_family(self):
        self.assertEqual(adapter.kind_of_question_type("SINGLE_CHOICE"), model.KIND_SINGLE)
        self.assertEqual(adapter.kind_of_question_type("MULTIPLE_CHOICE"), model.KIND_MULTI)
        self.assertEqual(adapter.kind_of_question_type("LISTENING_CHOICE"), model.KIND_SINGLE)
        self.assertEqual(adapter.kind_of_question_type("VIDEO_CHOICE"), model.KIND_SINGLE)

    def test_enum_object_and_dotted_string(self):
        self.assertEqual(adapter.kind_of_question_type(FakeEnum("TRUE_FALSE")), model.KIND_TF)
        self.assertEqual(adapter.kind_of_question_type("QuestionType.SORTING"), model.KIND_SORTING)

    def test_lowercase_is_tolerated(self):
        self.assertEqual(adapter.kind_of_question_type("banked_cloze"), model.KIND_BANKED)

    def test_pairs_family(self):
        for name in ("MATCHING", "PARAGRAPH_MATCHING", "LINK_MATCH"):
            self.assertEqual(adapter.kind_of_question_type(name), model.KIND_PAIRS, name)

    def test_media_nodes_are_unknown(self):
        """纯媒体/交互节点没有答案，必须落 UNKNOWN，不能当成单选去填。"""
        for name in ("VIDEO", "AUDIO", "VOCABULARY_FLASHCARD", "SELF_CHECK"):
            self.assertEqual(adapter.kind_of_question_type(name), model.KIND_UNKNOWN, name)

    def test_unknown_never_guesses(self):
        self.assertEqual(adapter.kind_of_question_type("SOME_FUTURE_TYPE"), model.KIND_UNKNOWN)
        self.assertEqual(adapter.kind_of_question_type(None), model.KIND_UNKNOWN)
        self.assertEqual(adapter.kind_of_question_type(""), model.KIND_UNKNOWN)


class ToQuestionTest(unittest.TestCase):
    def test_basic_fields(self):
        upstream = FakeQuestion(3, "Which fruit?", "SINGLE_CHOICE",
                                options=[("A", "Apple"), ("B", "Banana")])
        question = adapter.to_question(upstream)
        self.assertEqual(question.kind, model.KIND_SINGLE)
        self.assertEqual(question.prompt, "Which fruit?")
        self.assertEqual(question.options, ["Apple", "Banana"])
        self.assertEqual(question.index, 3)
        self.assertEqual(question.data_type, "single_choice")

    def test_options_accept_plain_strings(self):
        upstream = FakeQuestion()
        upstream.options = ["apple", "banana"]
        self.assertEqual(adapter.to_question(upstream).options, ["apple", "banana"])

    def test_blank_count_prefers_field_then_inputs(self):
        with_field = FakeQuestion(q_type="FILL_IN", inputs=[1, 1, 1], blank_count=2)
        self.assertEqual(adapter.to_question(with_field).blanks, 2)
        only_inputs = FakeQuestion(q_type="LISTENING_FILL_IN", inputs=[1, 1])
        self.assertEqual(adapter.to_question(only_inputs).blanks, 2)

    def test_blanks_only_for_blank_kinds(self):
        """选择题就算带了空的 inputs 也不该记空数 —— 空数会影响子项数，进而影响对齐。"""
        upstream = FakeQuestion(q_type="MULTIPLE_CHOICE", inputs=[1, 1, 1])
        self.assertEqual(adapter.to_question(upstream).blanks, 0)

    def test_index_can_be_overridden(self):
        upstream = FakeQuestion(number=99)
        self.assertEqual(adapter.to_question(upstream, index=0).index, 0)

    def test_missing_attributes_do_not_raise(self):
        class Bare:
            pass
        question = adapter.to_question(Bare())
        self.assertEqual(question.kind, model.KIND_UNKNOWN)
        self.assertEqual(question.prompt, "")
        self.assertEqual(question.options, [])

    def test_directions_become_material(self):
        upstream = FakeQuestion(directions="Listen and choose.")
        self.assertEqual(adapter.to_question(upstream).material, "Listen and choose.")


class ToGroupTest(unittest.TestCase):
    def test_questions_are_reindexed_inside_group(self):
        group = adapter.to_group([FakeQuestion(number=7), FakeQuestion(number=8)], index=2)
        self.assertEqual([q.index for q in group.questions], [0, 1])
        self.assertEqual(group.index, 2)
        self.assertEqual(group.item_count, 2)

    def test_slots_follow_blank_count(self):
        group = adapter.to_group(
            [FakeQuestion(q_type="FILL_IN", inputs=[1, 1]), FakeQuestion(q_type="SINGLE_CHOICE",
                                                                         options=[("A", "a")])]
        )
        self.assertEqual(official.expand_slots(group), [2, 1])

    def test_to_groups_numbers_pages(self):
        groups = adapter.to_groups([[FakeQuestion()], [FakeQuestion(), FakeQuestion()]])
        self.assertEqual([g.index for g in groups], [0, 1])
        self.assertEqual([g.item_count for g in groups], [1, 2])


class AlignToUpstreamTest(unittest.TestCase):
    def _groups(self):
        return [
            adapter.to_group([FakeQuestion(q_type="SINGLE_CHOICE", options=[("A", "a"), ("B", "b")])],
                             index=0),
            adapter.to_group([FakeQuestion(q_type="FILL_IN", inputs=[1, 1])], index=1),
        ]

    def test_sorted_and_flattened(self):
        flat = adapter.align_to_upstream([FakeResult(1, [["x", "y"]]), FakeResult(0, [["A"]])],
                                        self._groups())
        self.assertEqual(flat, [(0, ["A"]), (1, ["x", "y"])])

    def test_rejected_is_skipped(self):
        flat = adapter.align_to_upstream([FakeResult(0, [["A"]], accepted=False)], self._groups())
        self.assertEqual(flat, [])

    def test_missing_group_is_skipped(self):
        """对上了但没有原组：宁可少交一题，也不交位置不明的答案。"""
        flat = adapter.align_to_upstream([FakeResult(9, [["A"]])], self._groups())
        self.assertEqual(flat, [])

    def test_short_values_are_padded_not_dropped(self):
        flat = adapter.align_to_upstream([FakeResult(1, [["x"]])], self._groups())
        self.assertEqual(flat, [(1, ["x", ""])])

    def test_extra_values_are_truncated_to_slots(self):
        flat = adapter.align_to_upstream([FakeResult(1, [["x", "y", "z"]])], self._groups())
        self.assertEqual(flat, [(1, ["x", "y"])])


if __name__ == "__main__":
    unittest.main()
