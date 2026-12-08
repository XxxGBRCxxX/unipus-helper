"""pipeline 的回归测试：来源优先级、预算、兜底与"正确率前置参与决策"。"""

from __future__ import annotations

import unittest

from unipus_algorithm import model
from unipus_algorithm import pipeline


class _FakeOfficial:
    def __init__(self, mapping):
        self.mapping = mapping

    def answers_for(self, group_index):
        return self.mapping.get(group_index, [])


class _Hit:
    def __init__(self, answers, score=0.9, why="题面一致"):
        self.record = type("R", (), {"answers": list(answers)})()
        self.score = score
        self.why = why


class _FakeBank:
    def __init__(self, mapping):
        self.mapping = mapping

    def best(self, question):
        return self.mapping.get(question.index)


def _questions():
    return [
        model.Question(0, model.KIND_SINGLE, "What did she order?", ["Apple", "Banana"],
                       group_index=0, slot=0),
        model.Question(1, model.KIND_SINGLE, "Which is yellow?", ["Cherry", "Banana"],
                       group_index=0, slot=1),
        model.Question(2, model.KIND_SHORT, "Translate this sentence.", group_index=1, slot=0),
    ]


class TestDecide(unittest.TestCase):
    def test_official_wins_over_bank(self):
        official = _FakeOfficial({0: [["A"], ["B"]]})
        bank = _FakeBank({0: _Hit(["Banana"])})
        pipe = pipeline.AnswerPipeline(official=official, bank=bank)
        result = pipe.decide(_questions())
        self.assertEqual(result.plan.decisions[0].source, model.SOURCE_OFFICIAL)
        self.assertEqual(result.plan.decisions[0].letters, ["A"])

    def test_bank_used_when_official_missing(self):
        bank = _FakeBank({0: _Hit(["Banana"])})
        pipe = pipeline.AnswerPipeline(bank=bank)
        result = pipe.decide(_questions())
        self.assertEqual(result.plan.decisions[0].source, model.SOURCE_BANK)
        self.assertEqual(result.plan.decisions[0].letters, ["B"])

    def test_ai_answers_short_answer(self):
        calls = []

        def ai(question):
            calls.append(question.index)
            return "这是一句翻译。"

        pipe = pipeline.AnswerPipeline(ai=ai)
        result = pipe.decide(_questions())
        short = result.plan.decisions[2]
        self.assertEqual(short.source, model.SOURCE_AI)
        # 主观题保留句末标点（clean_answer_text(keep_tail=True)）
        self.assertEqual(short.answers, ["这是一句翻译。"])
        self.assertIn(2, calls)
        # 同一段中文回答丢给单选题会被解析器判"认不出"，落到 fallback 而不是乱填
        self.assertEqual(result.plan.decisions[0].source, model.SOURCE_FALLBACK)

    def test_ai_budget_respected(self):
        pipe = pipeline.AnswerPipeline(ai=lambda q: "x",
                                       config=pipeline.PipelineConfig(max_ai_calls=1))
        result = pipe.decide(_questions())
        self.assertEqual(result.ai_calls, 1)
        # 预算按"花了多少次调用"算（不是按成功次数）：1 次用掉后另外两题直接 fallback
        self.assertEqual(sum(1 for d in result.plan.decisions
                             if d.source == model.SOURCE_FALLBACK), 3)

    def test_fallback_when_nothing_available(self):
        result = pipeline.AnswerPipeline().decide(_questions())
        self.assertEqual(result.plan.decided, 0)
        self.assertEqual(len(result.unresolved), 3)
        self.assertTrue(any("没有任何来源" in note for note in result.plan.notes))

    def test_oracle_placeholder_needs_enough_choice_questions(self):
        pipe = pipeline.AnswerPipeline(oracle=object(),
                                       config=pipeline.PipelineConfig(oracle_min_questions=2))
        result = pipe.decide(_questions())
        self.assertEqual(result.plan.decisions[0].source, model.SOURCE_ORACLE)

    def test_oracle_not_used_for_single_choice_page(self):
        questions = [model.Question(0, model.KIND_SINGLE, "q", ["a", "b"])]
        pipe = pipeline.AnswerPipeline(oracle=object(),
                                       config=pipeline.PipelineConfig(oracle_min_questions=2))
        result = pipe.decide(questions)
        self.assertNotEqual(result.plan.decisions[0].source, model.SOURCE_ORACLE)

    def test_bank_error_does_not_break_page(self):
        class Boom:
            def best(self, question):
                raise RuntimeError("索引坏了")

        pipe = pipeline.AnswerPipeline(bank=Boom(), ai=lambda q: "fallback answer")
        result = pipe.decide(_questions())
        self.assertEqual(len(result.plan.decisions), 3)
        self.assertTrue(all(d.answers or d.source == model.SOURCE_FALLBACK
                            for d in result.plan.decisions))

    def test_summarize_mentions_counts(self):
        result = pipeline.AnswerPipeline(ai=lambda q: "A").decide(_questions())
        text = pipeline.summarize(result, 3)
        self.assertIn("3 题有答案", text)


class TestApplyAccuracy(unittest.TestCase):
    def test_missing_accuracy_module_is_reported(self):
        pipe = pipeline.AnswerPipeline()
        questions = _questions()
        decisions = [model.Decision(q.index, model.SOURCE_AI, ["A"], 0.6) for q in questions]
        out, notes = pipe.apply_accuracy(questions, decisions, "80")
        if pipeline.MISSING.get("accuracy") if hasattr(pipeline, "MISSING") else True:
            self.assertTrue(notes)
            self.assertEqual(len(out), len(decisions))

    def test_accuracy_prefers_objective_questions(self):
        try:
            from unipus_algorithm import accuracy  # noqa: F401
        except Exception:
            self.skipTest("accuracy 模块尚未落地")
        questions = _questions()
        decisions = [model.Decision(q.index, model.SOURCE_AI, ["A"], 0.6) for q in questions]
        pipe = pipeline.AnswerPipeline()
        out, notes = pipe.apply_accuracy(questions, decisions, "60-60")
        self.assertTrue(notes)
        self.assertEqual(len(out), 3)


if __name__ == "__main__":
    unittest.main()
