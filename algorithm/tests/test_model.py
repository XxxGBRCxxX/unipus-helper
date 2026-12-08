"""model 模块的回归测试：题型映射、选项字母、答案组、目标正确率解析。"""

from __future__ import annotations

import unittest

from unipus_algorithm import model


class TestKindMapping(unittest.TestCase):
    def test_known_data_types(self):
        cases = {
            "single-choice": model.KIND_SINGLE,
            "multichoice": model.KIND_MULTI,
            "sequence": model.KIND_SORTING,
            "bankedcloze": model.KIND_BANKED,
            "material-banked-cloze": model.KIND_BANKED,
            "short_answer": model.KIND_SHORT,
            "writing": model.KIND_SHORT,
            "translation": model.KIND_SHORT,
            "discussion": model.KIND_SHORT,
            # Duster-Cule 的注：input 多见于 role=link 的输入框，按"填空"判最稳；
            # 当成 short（长文本主观题）会让回填走 textarea 那条路。
            "input": model.KIND_FILL,
            "video-point-read": model.KIND_RECORD,
            "sentencesforrecord": model.KIND_SPEAKING,
        }
        for raw, expect in cases.items():
            self.assertEqual(model.kind_of_data_type(raw), expect, raw)

    def test_unknown_data_type_falls_back(self):
        self.assertEqual(model.kind_of_data_type("???"), model.KIND_UNKNOWN)
        self.assertEqual(model.kind_of_data_type("", fallback=model.KIND_SHORT), model.KIND_SHORT)

    def test_objective_sets(self):
        # is_objective / option_letters 是 property（不是方法），写成 xxx() 会 TypeError
        self.assertTrue(model.Question(0, model.KIND_SINGLE, "q").is_objective)
        self.assertFalse(model.Question(0, model.KIND_SHORT, "q").is_objective)
        self.assertIn(model.KIND_TF, model.CHOICE_KINDS)
        # FRAGILE_KINDS = "看起来填对了、其实很容易错"的题型（多空填空、选词、排序、连线）。
        # 主观题不在这里：它没有对错可判，也不该被目标正确率抽去故意做错。
        self.assertIn(model.KIND_BANKED, model.FRAGILE_KINDS)
        self.assertIn(model.KIND_SORTING, model.FRAGILE_KINDS)
        self.assertNotIn(model.KIND_SHORT, model.FRAGILE_KINDS)
        self.assertNotIn(model.KIND_SINGLE, model.FRAGILE_KINDS)


class TestQuestionLetters(unittest.TestCase):
    def test_option_letters(self):
        question = model.Question(0, model.KIND_SINGLE, "q", ["a", "b", "c"])
        self.assertEqual(question.option_letters, ["A", "B", "C"])

    def test_letter_of_exact_and_fuzzy(self):
        question = model.Question(0, model.KIND_SINGLE, "q", ["Apple pie", "Banana split"])
        self.assertEqual(question.letter_of("Banana split"), "B")
        self.assertEqual(question.letter_of("banana"), "B")
        self.assertEqual(question.letter_of("coconut"), None)  # 认不出就是 None

    def test_letter_of_no_fuzzy(self):
        question = model.Question(0, model.KIND_SINGLE, "q", ["Apple pie", "Banana split"])
        self.assertEqual(question.letter_of("apple", fuzzy=False), None)

    def test_letter_of_letter_itself(self):
        question = model.Question(0, model.KIND_SINGLE, "q", ["a", "b"])
        self.assertEqual(question.letter_of("B"), "B")

    def test_answer_letters_from_answers(self):
        question = model.Question(0, model.KIND_MULTI, "q", ["a", "b", "c"],
                                  answers=["a", "c"])
        self.assertEqual(question.answer_letters(), ["A", "C"])

    def test_text_signature_stable(self):
        one = model.Question(0, model.KIND_SINGLE, "What is it?", ["a", "b"])
        two = model.Question(5, model.KIND_MULTI, "What is it?", ["a", "b"])
        self.assertEqual(one.text_signature(), two.text_signature())


class TestGroups(unittest.TestCase):
    def test_build_groups_splits_by_index(self):
        questions = [
            model.Question(0, model.KIND_SINGLE, "q0", group_index=0),
            model.Question(1, model.KIND_SINGLE, "q1", group_index=0),
            model.Question(2, model.KIND_FILL, "q2", group_index=1),
        ]
        groups = model.build_groups(questions)
        self.assertEqual([g.index for g in groups], [0, 1])
        self.assertEqual(groups[0].item_count, 2)
        self.assertEqual(groups[1].item_count, 1)

    def test_build_groups_without_hint_keeps_one_group(self):
        questions = [model.Question(i, model.KIND_SINGLE, f"q{i}") for i in range(3)]
        self.assertEqual(len(model.build_groups(questions)), 1)

    def test_item_count_counts_blanks(self):
        question = model.Question(0, model.KIND_FILL, "q", blanks=3)
        group = model.AnswerGroup(0, [question])
        self.assertEqual(group.item_count, 3)


class TestNodeTask(unittest.TestCase):
    def test_min_seconds_uses_duration(self):
        task = model.NodeTask("n1", duration=600)
        self.assertGreaterEqual(task.min_seconds, 600)

    def test_min_seconds_has_floor_for_unknown(self):
        task = model.NodeTask("n2", duration=0)
        # 节点自己没声明时长就是 0：全局下限归调度器（schedule.plan 的 floor_seconds），
        # 不写进节点，否则"总时为 0 就按权重平分"的调度契约永远走不到。
        self.assertEqual(task.min_seconds, 0.0)


class TestTargetAccuracy(unittest.TestCase):
    def test_single_number(self):
        self.assertEqual(model.parse_target_accuracy("85"), (85.0, 85.0))
        self.assertEqual(model.parse_target_accuracy(85), (85.0, 85.0))
        self.assertEqual(model.parse_target_accuracy("85%"), (85.0, 85.0))

    def test_range(self):
        self.assertEqual(model.parse_target_accuracy("80-90"), (80.0, 90.0))
        self.assertEqual(model.parse_target_accuracy("80 ~ 90"), (80.0, 90.0))

    def test_swapped_range_normalized(self):
        # 倒序区间不静默交换：配置写反了要当场报错，别让"目标 80–90"
        # 悄悄变成"80–90 但按 90 下限算"。
        with self.assertRaises(ValueError):
            model.parse_target_accuracy("90-80")

    def test_out_of_range_raises(self):
        with self.assertRaises(ValueError):
            model.parse_target_accuracy("120")
        with self.assertRaises(ValueError):
            model.parse_target_accuracy("abc")


class TestDecisionAndPlan(unittest.TestCase):
    def test_plan_counts(self):
        plan = model.NodePlan(decisions=[
            model.Decision(0, model.SOURCE_OFFICIAL, ["A"], 0.9),
            model.Decision(1, model.SOURCE_AI, ["B"], 0.6),
            model.Decision(2, model.SOURCE_FALLBACK, [], 0.0),
        ])
        self.assertEqual(plan.decided, 2)
        self.assertEqual(plan.by_source()[model.SOURCE_AI], 1)

    def test_empty_decision(self):
        # Decision.empty 是 property：任何 Decision 都能问"我是不是没答案"
        decision = model.Decision(3, model.SOURCE_FALLBACK, [], 0.0)
        self.assertTrue(decision.empty)
        self.assertEqual(decision.index, 3)
        self.assertEqual(decision.answers, [])


if __name__ == "__main__":
    unittest.main()
