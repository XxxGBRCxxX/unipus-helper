"""submit_oracle 的单元测试：九条契约 + 边界（max_rounds / 单选项 / 预算=1 / 空表 / 空字母表）。

只依赖 stdlib unittest（本仓库的算法包不引第三方测试框架），随机源固定成
``random.Random(7)``，所以排序抖动可复现。

跑法（在 algorithm 目录下）::

    python -m unittest tests.test_submit_oracle -v
"""

import copy
import os
import random
import sys
import unittest

# 允许直接 `python tests/test_submit_oracle.py` 跑：把 algorithm 目录塞进 sys.path，
# 这样 `unipus_algorithm` 这个包（无 __init__.py，依赖命名空间包）能按普通包导入。
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from unipus_algorithm.model import KIND_FILL, KIND_MULTI  # noqa: E402
from unipus_algorithm.submit_oracle import (  # noqa: E402
    OraclePlanner,
    OracleQuestion,
)

SEED = 7


def q(index, letters="ABCD", prior=None, kind="single", max_picks=1):
    """构造一道 OracleQuestion 的小工具：letters/prior 传字符串更省事。"""
    return OracleQuestion(
        index=index,
        letters=list(letters),
        kind=kind,
        max_picks=max_picks,
        prior=list(prior or []),
    )


class SubmitOracleTest(unittest.TestCase):
    """共 25 个用例，逐个钉住 submit_oracle 的行为（九条契约 + 边界）。"""

    # ------------------------------------------------------------ 1. 先验前置
    def test_first_round_uses_prior_then_first_letter(self):
        """有先验的题首轮提交 prior[0]；没先验的题首轮用字母表第一个。"""
        plan = OraclePlanner(
            [q(0, "ABCD", ["C", "A"]), q(1, "ABCD")], rng=random.Random(SEED)
        ).plan()
        self.assertEqual(plan.rounds[0].answers[0], ["C"])
        self.assertEqual(plan.rounds[0].answers[1], ["A"])
        # 第二轮进入先验的第二项（先验被前置成一整个排列，不是只用第一项）
        self.assertEqual(plan.rounds[1].answers[0], ["A"])
        self.assertEqual(plan.rounds[1].answers[1], ["B"])
        self.assertEqual(len(plan.rounds), 4)

    # ------------------------------------------------------------ 2. 并行消解
    def test_rounds_scale_with_option_count_not_question_count(self):
        """6 题 × 4 选项 -> 4 轮（不是 24 轮）；expected_submits 与精度都按最坏情况记。"""
        plan = OraclePlanner([q(i, "ABCD") for i in range(6)], rng=random.Random(SEED)).plan()
        self.assertEqual(len(plan.rounds), 4)
        self.assertEqual(plan.expected_submits, len(plan.rounds))
        self.assertEqual(plan.target_questions, [0, 1, 2, 3, 4, 5])
        self.assertEqual(sorted(plan.rounds[0].probing), [0, 1, 2, 3, 4, 5])
        self.assertLess(len(plan.rounds), 6 * 4)
        self.assertEqual(plan.expected_accuracy, 100.0)
        self.assertTrue(0.0 <= plan.expected_accuracy <= 100.0)
        self.assertTrue(any("最坏" in note for note in plan.notes), plan.notes)

    def test_uneven_option_counts_and_resolved_after(self):
        """轮数 = 最大候选数；候选少的题探完后退出 probing，resolved_after 给出估计。"""
        plan = OraclePlanner([q(0, "AB"), q(1, "ABCDE")], rng=random.Random(SEED)).plan()
        self.assertEqual(len(plan.rounds), 5)
        # 第 2 轮结束时 q0 的最后一个候选已经试完，预期可以确定
        self.assertIn(0, plan.rounds[1].resolved_after)
        self.assertNotIn(1, plan.rounds[1].resolved_after)
        # 第 3 轮起 q0 不再探测，answers 里留最后一次的值占位
        self.assertEqual(plan.rounds[2].probing, [1])
        self.assertEqual(plan.rounds[2].answers[0], ["B"])

    # ------------------------------------------------------------ 3. 不重测
    def test_probing_letters_never_repeat_in_plan(self):
        """探测轮里同一题的字母严格按排列前进，绝不回头重测。"""
        plan = OraclePlanner([q(0, "ABCDE", ["D"])], rng=random.Random(SEED)).plan()
        seen = []
        for rnd in plan.rounds:
            if 0 in rnd.probing:
                seen.append(rnd.answers[0][0])
        self.assertEqual(seen, ["D", "A", "B", "C", "E"])
        self.assertEqual(len(seen), len(set(seen)))

    def test_observe_does_not_retest_rejected_letter(self):
        """observe 收到的错字母进 reject 集合，游标只前进；重复汇报不跳格。"""
        planner = OraclePlanner([q(0, "ABCD")], rng=random.Random(SEED))
        self.assertEqual(planner.observe({0: {"isRight": False, "student_answer": ["A"]}}), {})
        self.assertEqual(planner.answer(0), ["B"])
        self.assertEqual(planner.rejected(0), ["A"])
        # 重复汇报 A（重试/乱序）：答案仍是 B，不能因为再记一次 reject 就跳到 C
        self.assertEqual(planner.observe({0: {"isRight": False, "student_answer": "A"}}), {})
        self.assertEqual(planner.answer(0), ["B"])
        self.assertEqual(planner.observe({0: {"isRight": True, "student_answer": ["B"]}}), {0: ["B"]})
        self.assertEqual(planner.answer(0), ["B"])

    # ------------------------------------------------------------ 4. 预算
    def test_budget_stops_and_reports_remaining(self):
        """max_submits=1：只排 1 轮，预算标记 + notes 说清还剩几题没测。"""
        plan = OraclePlanner(
            [q(i, "ABCD") for i in range(4)], max_submits=1, rng=random.Random(SEED)
        ).plan()
        self.assertTrue(plan.budget_exhausted)
        self.assertEqual(len(plan.rounds), 1)
        self.assertEqual(plan.expected_submits, 1)
        self.assertEqual(plan.expected_accuracy, 25.0)
        self.assertTrue(any("还剩 4 题没测" in note for note in plan.notes), plan.notes)

    def test_budget_one_single_question(self):
        """预算=1 且只有一题：一轮、一个探测点，并如实报「还剩 1 题没测」。"""
        plan = OraclePlanner(
            [q(0, "ABC")], max_submits=1, rng=random.Random(SEED)
        ).plan()
        self.assertTrue(plan.budget_exhausted)
        self.assertEqual(len(plan.rounds), 1)
        self.assertEqual(plan.rounds[0].probing, [0])
        self.assertEqual(plan.rounds[0].answers[0], ["A"])
        self.assertTrue(any("还剩 1 题没测" in note for note in plan.notes), plan.notes)

    def test_budget_is_not_flagged_when_enough(self):
        """预算够用时不许乱报 budget_exhausted。"""
        plan = OraclePlanner(
            [q(0, "ABC")], max_submits=10, rng=random.Random(SEED)
        ).plan()
        self.assertFalse(plan.budget_exhausted)
        self.assertEqual(len(plan.rounds), 3)

    # ------------------------------------------------------------ 5. 目标正确率
    def test_target_accuracy_sacrifices_least_stable(self):
        """80% 目标、10 题 -> 主动放弃 2 题，且挑的是「没先验 + 易错题型」。"""
        questions = [q(i, "ABCD") for i in range(5)]
        questions += [q(i, "ABCD", kind=KIND_FILL) for i in range(5, 8)]   # 3 道易错
        questions += [q(i, "ABCD", ["A"]) for i in range(8, 10)]           # 2 道有先验
        plan = OraclePlanner(
            questions, target_accuracy=(80, 90), rng=random.Random(SEED)
        ).plan()
        self.assertEqual(len(plan.kept_wrong), 2)
        self.assertTrue(set(plan.kept_wrong).issubset({5, 6, 7}), plan.kept_wrong)
        self.assertEqual(len(plan.target_questions), 8)
        self.assertEqual(plan.expected_accuracy, 80.0)
        # 被牺牲的题按先验首选提交（这三道都没有先验 -> 字母表第一个）
        for value in plan.kept_wrong.values():
            self.assertEqual(value, ["A"])
        self.assertTrue(any("允许错 2 题" in note for note in plan.notes), plan.notes)

    def test_kept_wrong_disjoint_from_rounds(self):
        """kept_wrong 与 rounds 的键集合绝不重叠（两组互斥）。"""
        plan = OraclePlanner(
            [q(i, "ABCD") for i in range(5)],
            target_accuracy=60,
            rng=random.Random(SEED),
        ).plan()
        self.assertTrue(plan.kept_wrong)
        self.assertEqual(len(plan.kept_wrong), 2)
        kept = set(plan.kept_wrong)
        for rnd in plan.rounds:
            self.assertEqual(set(rnd.answers) & kept, set())
            self.assertEqual(set(rnd.probing) & kept, set())
        self.assertEqual(set(plan.target_questions) & kept, set())

    def test_target_accuracy_rejects_bad_input(self):
        """区间反了或越界，一律 ValueError（不静默夹取）。"""
        with self.assertRaises(ValueError):
            OraclePlanner([], target_accuracy=(90, 80))
        with self.assertRaises(ValueError):
            OraclePlanner([], target_accuracy=120)

    def test_target_accuracy_accepts_string(self):
        """'80' 这类字符串走 model.parse_target_accuracy，效果与 (80, 80) 一致。"""
        questions = [q(i, "ABCD") for i in range(5)]
        from_str = OraclePlanner(
            questions, target_accuracy="80", rng=random.Random(SEED)
        ).plan()
        from_tuple = OraclePlanner(
            questions, target_accuracy=(80, 80), rng=random.Random(SEED)
        ).plan()
        self.assertEqual(from_str.kept_wrong, from_tuple.kept_wrong)
        self.assertEqual(len(from_str.kept_wrong), 1)

    # ------------------------------------------------------------ 6. 多选
    def test_multi_probes_letters_then_verifies(self):
        """多选：逐字母成员探测（4 轮）+ 共享 1 轮组合验证，答案按 max_picks 截断。"""
        planner = OraclePlanner(
            [q(0, "ABCD", kind=KIND_MULTI, max_picks=2)], rng=random.Random(SEED)
        )
        plan = planner.plan()
        self.assertEqual(len(plan.rounds), 5)
        self.assertEqual(plan.rounds[0].answers[0], ["A"])
        self.assertEqual(plan.rounds[4].probing, [0])
        self.assertEqual(plan.rounds[4].answers[0], ["A", "B"])
        # 成员探测：A 不属于答案集，B、D 属于
        self.assertEqual(planner.observe({0: {"isRight": False, "student_answer": ["A"]}}), {})
        self.assertEqual(planner.observe({0: {"isRight": True, "student_answer": ["B"]}}), {})
        self.assertEqual(planner.observe({0: {"isRight": False, "student_answer": ["C"]}}), {})
        self.assertEqual(planner.observe({0: {"isRight": True, "student_answer": ["D"]}}), {})
        self.assertEqual(planner.answer(0), ["B", "D"])
        self.assertEqual(
            planner.observe({0: {"isRight": True, "student_answer": ["B", "D"]}}),
            {0: ["B", "D"]},
        )

    def test_multi_option_budget_caps_probes(self):
        """multi_option_budget=2 只探前 2 个字母，再 +1 轮验证。"""
        plan = OraclePlanner(
            [q(0, "ABCD", kind=KIND_MULTI, max_picks=2)],
            multi_option_budget=2,
            rng=random.Random(SEED),
        ).plan()
        self.assertEqual(len(plan.rounds), 3)
        self.assertEqual(plan.rounds[0].answers[0], ["A"])
        self.assertEqual(plan.rounds[1].answers[0], ["B"])
        self.assertEqual(plan.rounds[2].probing, [0])
        self.assertEqual(plan.rounds[2].answers[0], ["A", "B"])

    def test_multi_empty_membership_falls_back_to_prior(self):
        """成员集为空时回退先验首选；验证失败只记一次，不再判成对。"""
        planner = OraclePlanner(
            [q(0, "ABCD", ["C"], kind=KIND_MULTI, max_picks=2)], rng=random.Random(SEED)
        )
        for _ in range(4):                       # 四个字母全判不属于答案集
            current = planner.answer(0)[0]
            self.assertEqual(planner.observe({0: {"isRight": False, "student_answer": [current]}}), {})
        self.assertEqual(planner.answer(0), ["C"])   # 空集 -> 先验首选
        # 组合验证失败：未确定，不出现在返回里；answer 仍给先验首选占位
        self.assertEqual(planner.observe({0: {"isRight": False, "student_answer": ["C"]}}), {})
        self.assertEqual(planner.answer(0), ["C"])

    # ------------------------------------------------------------ 7. 确定性
    def test_rng_seed_is_reproducible(self):
        """同一个 seed 的两次规划完全一致（不稳定性抖动可复现）。"""
        def build():
            questions = [
                q(0, "ABCD", ["B"]),
                q(1, "ABCD"),
                q(2, "ABCDE"),
                q(3, "ABC", kind=KIND_FILL),
            ]
            planner = OraclePlanner(
                questions, target_accuracy=(50, 60), rng=random.Random(SEED)
            )
            return planner.plan()

        first, second = build(), build()
        self.assertEqual(first.kept_wrong, second.kept_wrong)
        self.assertEqual([rnd.answers for rnd in first.rounds], [rnd.answers for rnd in second.rounds])
        self.assertEqual(first.expected_accuracy, second.expected_accuracy)

    # ------------------------------------------------------------ 8. 纯函数
    def test_plan_twice_is_stable_and_inputs_untouched(self):
        """plan() 不改调用方对象，也不改自身状态：连续两次结果一致。"""
        questions = [q(0, "ABCD", ["D"]), q(1, "ABC")]
        snapshot = copy.deepcopy(questions)
        planner = OraclePlanner(questions, rng=random.Random(SEED))
        first = planner.plan()
        second = planner.plan()
        self.assertEqual(questions, snapshot)
        self.assertEqual(first.rounds, second.rounds)
        self.assertEqual(first.kept_wrong, second.kept_wrong)
        self.assertEqual(planner.answer(0), ["D"])

    # ------------------------------------------------------------ 9. observe 容错
    def test_observe_tolerates_answer_shapes(self):
        """student_answer 是 str 当单字母、是 list 全取、大小写不敏感。"""
        planner = OraclePlanner([q(0, "ABCD"), q(1, "ABCD")], rng=random.Random(SEED))
        self.assertEqual(planner.observe({0: {"isRight": True, "student_answer": "A"}}), {0: ["A"]})
        self.assertEqual(
            planner.observe({1: {"isRight": True, "student_answer": ["b"]}}), {1: ["B"]}
        )
        # 单选的 student_answer 粘成 "AC" 时只认第一个字母
        other = OraclePlanner([q(0, "ABCD")], rng=random.Random(SEED))
        self.assertEqual(other.observe({0: {"isRight": True, "student_answer": "AC"}}), {0: ["A"]})

    def test_observe_missing_is_right_is_not_determined(self):
        """缺 isRight（或为 None）按未确定处理：不判对、不推进。"""
        planner = OraclePlanner([q(0, "ABCD")], rng=random.Random(SEED))
        self.assertEqual(planner.observe({0: {"student_answer": ["B"]}}), {})
        self.assertEqual(planner.answer(0), ["A"])
        self.assertEqual(planner.observe({0: {"isRight": None, "student_answer": ["B"]}}), {})
        self.assertEqual(planner.answer(0), ["A"])
        self.assertEqual(planner.observe({}), {})

    def test_observe_returns_only_newly_resolved(self):
        """已确定的题不再重复出现在返回里；题号可以传数字字符串。"""
        planner = OraclePlanner([q(0, "ABCD"), q(1, "ABCD")], rng=random.Random(SEED))
        done = planner.observe(
            {
                0: {"isRight": True, "student_answer": ["A"]},
                1: {"isRight": False, "student_answer": ["A"]},
            }
        )
        self.assertEqual(done, {0: ["A"]})
        self.assertEqual(planner.observe({0: {"isRight": True, "student_answer": ["A"]}}), {})
        self.assertEqual(planner.observe({"1": {"isRight": True, "student_answer": "B"}}), {1: ["B"]})
        # 未知题号、非 dict 负载一律忽略
        self.assertEqual(planner.observe({99: {"isRight": True, "student_answer": "A"}}), {})
        self.assertEqual(planner.observe({0: "not-a-dict"}), {})

    def test_observe_exhausted_single_ignores_late_reports(self):
        """单选候选用尽：answer 回落先验首选，后续再报对也不接受（真答案不在 letters 里）。"""
        planner = OraclePlanner([q(0, "AB")], rng=random.Random(SEED))
        self.assertEqual(planner.observe({0: {"isRight": False, "student_answer": ["A"]}}), {})
        self.assertEqual(planner.observe({0: {"isRight": False, "student_answer": ["B"]}}), {})
        self.assertEqual(planner.rejected(0), ["A", "B"])
        self.assertEqual(planner.answer(0), ["A"])
        self.assertEqual(planner.observe({0: {"isRight": True, "student_answer": ["A"]}}), {})

    # ------------------------------------------------------------ 边界
    def test_single_candidate_needs_no_oracle(self):
        """只有一个候选字母：用不上 oracle，不占提交预算，直接按那个字母提交。"""
        plan = OraclePlanner([q(0, "A")], rng=random.Random(SEED)).plan()
        self.assertEqual(plan.target_questions, [])
        self.assertEqual(plan.rounds, [])
        self.assertEqual(plan.kept_wrong, {0: ["A"]})
        self.assertEqual(plan.expected_submits, 0)
        self.assertEqual(plan.expected_accuracy, 100.0)
        self.assertTrue(plan.notes)

    def test_no_letters_question_kept_with_empty_value(self):
        """一个候选字母都没有：留在 kept_wrong 里给空表，绝不猜成 A。"""
        plan = OraclePlanner([q(0, "")], rng=random.Random(SEED)).plan()
        self.assertEqual(plan.target_questions, [])
        self.assertEqual(plan.kept_wrong, {0: []})
        self.assertEqual(plan.expected_accuracy, 0.0)
        self.assertTrue(any("没有任何候选字母" in note for note in plan.notes), plan.notes)

    def test_max_rounds_truncates_without_budget_flag(self):
        """max_rounds 单独截断：不算预算耗尽，但 notes 必须说清被截断。"""
        plan = OraclePlanner([q(0, "ABCD")], max_rounds=2, rng=random.Random(SEED)).plan()
        self.assertEqual(len(plan.rounds), 2)
        self.assertFalse(plan.budget_exhausted)
        self.assertEqual(plan.expected_accuracy, 50.0)
        self.assertTrue(any("max_rounds" in note for note in plan.notes), plan.notes)

    def test_empty_question_list(self):
        """空题目列表：什么都不产生，不崩、不除零。"""
        plan = OraclePlanner([], rng=random.Random(SEED)).plan()
        self.assertEqual(plan.rounds, [])
        self.assertEqual(plan.target_questions, [])
        self.assertEqual(plan.kept_wrong, {})
        self.assertEqual(plan.expected_submits, 0)
        self.assertEqual(plan.expected_accuracy, 0.0)
        self.assertFalse(plan.budget_exhausted)
        self.assertTrue(plan.notes)


if __name__ == "__main__":
    unittest.main(verbosity=2)
