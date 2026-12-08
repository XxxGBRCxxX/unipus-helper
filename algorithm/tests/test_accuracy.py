"""accuracy 模块的单元测试（仅用标准库 unittest，不需要任何第三方包）。

用法：
    cd algorithm && python -m unittest tests.test_accuracy -v

覆盖面对照 accuracy.py 的算法要求逐条钉住：
  1. difficulty 的题型权重与"选项数 / 空数"修正，含 tf < single < fill 单调性；
  2. 抽错数量落在目标区间内，目标 100 时一道都不错；
  3. 连错控制的正常分支与"压不下去"的退化分支（notes 必须如实写）；
  4. 题型分散的可达成分支与"题不够"的如实记 notes 分支；
  5. mutate 逐题型扰动，且结果必须与正确答案不等价（same_as 判否）；
  6. estimate_accuracy 对空答案、主观题、漏给决定的口径；
  7. plan_wrong 不改入参、固定 seed 可复现、非法 target 抛 ValueError。

设计原则：所有断言都算得出来，不做"看起来差不多"的模糊断言 ——
区间内的值用区间断言，含随机性的地方先固定 seed 再断言具体数值。
"""

import copy
import random
import unittest

from unipus_algorithm.accuracy import (
    WrongPlan,
    apply,
    difficulty,
    estimate_accuracy,
    mutate,
    plan_wrong,
    same_as,
)
from unipus_algorithm.model import (
    KIND_DROPDOWN,
    KIND_FILL,
    KIND_MULTI,
    KIND_PAIRS,
    KIND_RECORD,
    KIND_SHORT,
    KIND_SINGLE,
    KIND_SORTING,
    KIND_SPEAKING,
    KIND_TF,
    KIND_UNKNOWN,
    Question,
)

# 目标正确率的"合法"区间下界/上界，供多处断言复用。
LOW, HIGH = 80, 90


# ---------------------------------------------------------------- 构造小工具
def _letters(count):
    """生成 count 个选项字母：A、B、C…（最多 26 个）。"""
    return [chr(ord("A") + i) for i in range(count)]


def _single(index, answer="A", options=None, kind=KIND_SINGLE):
    """一道"挑字母"的题：默认 4 个选项、答案是字母。"""
    if options is None:
        options = _letters(4)
    return Question(index=index, kind=kind, prompt=f"第 {index + 1} 题", options=list(options), answers=[answer])


def _tf(index, answer="T"):
    """一道判断题：选项就是 T / F。"""
    return Question(index=index, kind=KIND_TF, prompt=f"第 {index + 1} 题", options=["T", "F"], answers=[answer])


def _multi(index, answers, options=None):
    """一道多选题：answers 是字母表。"""
    if options is None:
        options = _letters(4)
    return Question(index=index, kind=KIND_MULTI, prompt=f"第 {index + 1} 题", options=list(options), answers=list(answers))


def _fill(index, answer, blanks=1):
    """一道填空题：默认单空。"""
    return Question(index=index, kind=KIND_FILL, prompt=f"第 {index + 1} 题", blanks=blanks, answers=[answer])


def _sorting(index, answers):
    """一道排序题：答案顺序就是正确顺序。"""
    return Question(index=index, kind=KIND_SORTING, prompt=f"第 {index + 1} 题", options=list(answers), answers=list(answers))


def _short(index, kind=KIND_SHORT):
    """一道主观题（简答 / 口语 / 录音）。"""
    return Question(index=index, kind=kind, prompt=f"第 {index + 1} 题")


def _max_run(indices):
    """最长连续下标段长度（测试侧的独立实现，不复用被测代码）。"""
    best = 0
    cur = 0
    prev = None
    for idx in sorted(indices):
        if prev is not None and idx == prev + 1:
            cur += 1
        else:
            cur = 1
        best = max(best, cur)
        prev = idx
    return best


def _mixed(count_note=None):
    """20 道题的混合页：8 单选 + 3 多选 + 3 判断 + 3 填空 + 2 排序 + 1 简答。

    count_note 只为了在断言失败时能看出是哪种混合页，不参与逻辑。
    """
    items = []
    for i in range(8):
        items.append(_single(i, "A"))
    for i in range(8, 11):
        items.append(_multi(i, ["A", "B"]))
    for i in range(11, 14):
        items.append(_tf(i, "T"))
    for i in range(14, 17):
        items.append(_fill(i, "data"))
    for i in range(17, 19):
        items.append(_sorting(i, ["1", "2", "3"]))
    items.append(_short(19))
    return items


# ---------------------------------------------------------------- 1. 难度模型
class DifficultyTest(unittest.TestCase):
    """difficulty 的题型权重与修正项。"""

    def test_kind_order_is_tf_single_fill(self):
        """判断题最刺眼、填空最自然：必须严格递增。"""
        tf_score = difficulty(_tf(0, "T"))
        single_score = difficulty(_single(1, "A"))
        fill_score = difficulty(_fill(2, "data"))
        self.assertLess(tf_score, single_score)
        self.assertLess(single_score, fill_score)

    def test_option_count_lowers_single_difficulty(self):
        """选项越少，"挑一个错"越扎眼：2 项 < 4 项 < 5 项。"""
        two = difficulty(_single(0, "A", options=_letters(2)))
        four = difficulty(_single(1, "A", options=_letters(4)))
        five = difficulty(_single(2, "A", options=_letters(5)))
        self.assertLess(two, four)
        self.assertLess(four, five)

    def test_multi_blank_fill_is_harder(self):
        """三空题错一个空更像"漏看了一处"，比单空题好抽。"""
        one = difficulty(_fill(0, "data", blanks=1))
        three = difficulty(_fill(1, "data", blanks=3))
        self.assertLess(one, three)

    def test_subjective_and_unknown_are_zero(self):
        """主观题与认不出的题型权重为 0：plan_wrong 里天然抽不到。"""
        for kind in (KIND_SHORT, KIND_SPEAKING, KIND_RECORD, KIND_UNKNOWN):
            with self.subTest(kind=kind):
                self.assertEqual(difficulty(Question(index=0, kind=kind, options=_letters(4))), 0.0)

    def test_weights_stay_in_range(self):
        """所有题型的权重都必须落在 0–1 的闭区间里。"""
        samples = [
            _single(0, "A"),
            _single(1, "A", options=_letters(2)),
            _multi(2, ["A", "B"]),
            _tf(3, "T"),
            _fill(4, "data"),
            _fill(5, "data", blanks=4),
            Question(index=6, kind=KIND_BANKED_KIND, options=_letters(3), blanks=2),
            _sorting(7, ["1", "2"]),
            Question(index=8, kind=KIND_PAIRS, options=_letters(7)),
            _single(9, "A", kind=KIND_DROPDOWN),
        ]
        for question in samples:
            with self.subTest(kind=question.kind, index=question.index):
                score = difficulty(question)
                self.assertGreaterEqual(score, 0.0)
                self.assertLessEqual(score, 1.0)


# KIND_BANKED 在 model 里叫 "banked"，这里给它一个易读别名，避免在断言里写魔法字符串。
KIND_BANKED_KIND = "banked"


# ---------------------------------------------------------------- 2–4. 选题
class PlanWrongTest(unittest.TestCase):
    """plan_wrong 的数量、连错、分散、复现与边界。"""

    def test_counts_fall_inside_target_band(self):
        """20 道题、目标 80-90：应错 2–4 道（含端点），任何 seed 都不得越界。"""
        items = _mixed()
        for seed in range(10):
            with self.subTest(seed=seed):
                plan = plan_wrong(items, "80-90", rng=random.Random(seed))
                self.assertGreaterEqual(len(plan.indices), 2)
                self.assertLessEqual(len(plan.indices), 4)
                # 估计值必须与"这几道错、其余全对"的口径一致。
                expected = (len(items) - len(plan.indices)) / len(items) * 100.0
                self.assertAlmostEqual(plan.expected_accuracy, expected, places=9)

    def test_target_100_plans_nothing(self):
        """目标 100 分：一道都不许错。"""
        plan = plan_wrong(_mixed(), 100, rng=random.Random(3))
        self.assertEqual(plan.indices, [])
        self.assertEqual(plan.by_kind, {})
        self.assertEqual(plan.expected_accuracy, 100.0)

    def test_target_0_marks_everything_wrong(self):
        """目标 0 分：所有客观题都要安排错，且按题型计数。"""
        items = [_single(i, "A") for i in range(5)]
        plan = plan_wrong(items, 0, rng=random.Random(1))
        self.assertEqual(plan.indices, [0, 1, 2, 3, 4])
        self.assertEqual(plan.by_kind, {KIND_SINGLE: 5})
        self.assertEqual(plan.expected_accuracy, 0.0)

    def test_subjective_questions_are_excluded(self):
        """主观题不做定向出错：4 道题里只有那道单选能动刀。"""
        items = [_single(0, "A"), _short(1), _short(2, KIND_SPEAKING), _short(3, KIND_RECORD)]
        plan = plan_wrong(items, 75, rng=random.Random(0))
        self.assertEqual(plan.indices, [0])
        self.assertEqual(plan.expected_accuracy, 75.0)
        self.assertTrue(any("主观" in note for note in plan.notes), plan.notes)

    def test_subjective_only_page_stays_perfect(self):
        """整页都是主观题：没有可动刀的题，只能回全对并留下说明。"""
        items = [_short(0), _short(1, KIND_SPEAKING)]
        plan = plan_wrong(items, 80, rng=random.Random(0))
        self.assertEqual(plan.indices, [])
        self.assertEqual(plan.by_kind, {})
        self.assertEqual(plan.expected_accuracy, 100.0)
        self.assertTrue(any("主观" in note for note in plan.notes), plan.notes)

    def test_max_consecutive_is_respected(self):
        """12 道单选、max_consecutive=1：一批错题里不许出现相邻下标。"""
        items = [_single(i, "A") for i in range(12)]
        plan = plan_wrong(items, "75-100" and 75, rng=random.Random(7), max_consecutive=1)
        self.assertGreaterEqual(len(plan.indices), 3)
        self.assertLessEqual(len(plan.indices), 6)
        self.assertLessEqual(_max_run(plan.indices), 1)
        self.assertFalse(any("退化" in note for note in plan.notes), plan.notes)

    def test_concentration_degrades_with_note(self):
        """全卷都得错时连错压不下去：必须在 notes 里如实写退化，不许假装做到了。"""
        items = [_single(i, "A") for i in range(6)]
        plan = plan_wrong(items, 0, rng=random.Random(2), max_consecutive=2)
        self.assertEqual(len(plan.indices), 6)
        self.assertEqual(_max_run(plan.indices), 6)
        self.assertTrue(any("连错" in note for note in plan.notes), plan.notes)
        self.assertTrue(any("退化" in note for note in plan.notes), plan.notes)

    def test_min_spread_is_met(self):
        """4 单选 + 4 填空、要求至少 2 种题型：换题之后必须做到。"""
        items = [_single(i, "A") for i in range(4)]
        items += [_fill(i, "data") for i in range(4, 8)]
        plan = plan_wrong(items, 50, rng=random.Random(4), min_spread=2)
        self.assertEqual(len(plan.indices), 4)
        self.assertGreaterEqual(len(plan.by_kind), 2)
        self.assertEqual(sum(plan.by_kind.values()), len(plan.indices))

    def test_spread_note_when_impossible(self):
        """整页只有单选题却要求 3 种题型：只能做到 1 种，并如实写进 notes。"""
        items = [_single(i, "A") for i in range(5)]
        plan = plan_wrong(items, 50, rng=random.Random(5), min_spread=3)
        self.assertEqual(len(plan.by_kind), 1)
        self.assertTrue(any("题型分散" in note for note in plan.notes), plan.notes)

    def test_plan_does_not_touch_questions(self):
        """plan_wrong 只读不写：选项与答案必须一个字节都没变。"""
        items = _mixed()
        before = copy.deepcopy(items)
        plan_wrong(items, "80-90", rng=random.Random(6), max_consecutive=2, min_spread=2)
        self.assertEqual(items, before)

    def test_seed_reproduces_plan(self):
        """同一个 seed 必须给出完全相同的计划（可复现）。"""
        items = _mixed()
        first = plan_wrong(items, "80-90", rng=random.Random(11))
        second = plan_wrong(items, "80-90", rng=random.Random(11))
        self.assertEqual(first.indices, second.indices)
        self.assertEqual(first.by_kind, second.by_kind)
        self.assertEqual(first.expected_accuracy, second.expected_accuracy)

    def test_invalid_target_raises(self):
        """非法目标正确率一律抛 ValueError，绝不静默兜底成一个默认值。"""
        items = [_single(0, "A")]
        for bad in ("abc", "101", "-5", "", None, "80-60"):
            with self.subTest(target=bad):
                with self.assertRaises(ValueError):
                    plan_wrong(items, bad)

    def test_empty_questions_returns_empty_plan(self):
        """空列表：回一个空计划，正确率按 100.0 计，不抛错。"""
        plan = plan_wrong([], 85)
        self.assertIsInstance(plan, WrongPlan)
        self.assertEqual(plan.indices, [])
        self.assertEqual(plan.by_kind, {})
        self.assertEqual(plan.expected_accuracy, 100.0)
        self.assertTrue(plan.notes)

    def test_single_question_half_up(self):
        """一道题、目标 50%：应该错 1 道（0.5 向上取整），不是 0 道。"""
        plan = plan_wrong([_single(0, "A")], 50, rng=random.Random(0))
        self.assertEqual(plan.indices, [0])
        self.assertEqual(plan.expected_accuracy, 0.0)

    def test_indices_sorted_and_unique(self):
        """indices 必须升序且不重复（下游是按顺序逐题冲答案的）。"""
        plan = plan_wrong(_mixed(), "70-95", rng=random.Random(8), min_spread=2)
        self.assertEqual(plan.indices, sorted(set(plan.indices)))

    def test_guess_keep_budget(self):
        """allow_guess_allowed_keep：挑最刺眼的几道留作"自然错"，且不许超出预算。"""
        plan = plan_wrong(_mixed(), "80-90", rng=random.Random(9), allow_guess_allowed_keep=2)
        self.assertLessEqual(len(plan.keep_indices), 2)
        for idx in plan.keep_indices:
            with self.subTest(index=idx):
                self.assertIn(idx, plan.indices)


# ---------------------------------------------------------------- 5. 扰动
class MutateTest(unittest.TestCase):
    """mutate 的逐题型策略。"""

    def test_single_changes_letter(self):
        """单选：换成另一个字母，且不能与原答案等价。"""
        question = _single(0, "A")
        out = mutate(question, ["A"], rng=random.Random(0))
        self.assertEqual(len(out), 1)
        self.assertIn(out[0], ["B", "C", "D"])
        self.assertFalse(same_as(out[0], "A"))

    def test_single_text_answer_stays_text(self):
        """原来写的是选项原文，扰动后也必须写原文（页面输入格式要一致）。"""
        question = _single(0, "乙", options=["甲", "乙", "丙", "丁"])
        out = mutate(question, ["乙"], rng=random.Random(0))
        self.assertEqual(len(out), 1)
        self.assertIn(out[0], ["甲", "丙", "丁"])
        self.assertFalse(same_as(out[0], "乙"))

    def test_tf_flips_to_f(self):
        """判断题 T → F。"""
        out = mutate(_tf(0, "T"), ["T"], rng=random.Random(0))
        self.assertEqual(out, ["F"])

    def test_tf_word_answer_flips(self):
        """判断题写的是 True 时，回 F（同一套真假判定）。"""
        out = mutate(_tf(0, "True"), ["True"], rng=random.Random(0))
        self.assertEqual(out, ["F"])

    def test_multi_drops_a_letter(self):
        """多选：优先删掉一个字母（漏选比多选更像人）。"""
        out = mutate(_multi(0, ["A", "C"]), ["A", "C"], rng=random.Random(0))
        self.assertEqual(len(out), 1)
        self.assertIn(out[0], ["A", "C"])
        self.assertFalse(same_as(out[0], "A") and same_as(out[0], "C"))

    def test_multi_adds_when_single_letter(self):
        """多选只剩一个字母时改为加一个不在答案里的字母。"""
        out = mutate(_multi(0, ["B"]), ["B"], rng=random.Random(0))
        self.assertEqual(len(out), 2)
        self.assertIn("B", out)
        self.assertEqual(sorted(out), ["A", "B"])

    def test_fill_changes_word(self):
        """填空换词：既换了、又不像换了另一个完全无关的词（长度差 ≤ 3）。"""
        out = mutate(_fill(0, "big"), ["big"], rng=random.Random(0))
        self.assertEqual(len(out), 1)
        self.assertNotEqual(out[0], "big")
        self.assertFalse(same_as(out[0], "big"))
        self.assertLessEqual(abs(len(out[0]) - len("big")), 3)

    def test_fill_number_plus_one(self):
        """数字型填空：±1 是最自然的笔误。"""
        out = mutate(_fill(0, "2019"), ["2019"], rng=random.Random(0))
        self.assertEqual(out, ["2020"])

    def test_fill_verb_tense(self):
        """动词时态互换（ing → ed）比乱拼更像手滑。"""
        out = mutate(_fill(0, "running"), ["running"], rng=random.Random(0))
        self.assertEqual(out, ["runned"])

    def test_sorting_swaps_neighbors(self):
        """排序：从末尾往前交换一对相邻项。"""
        out = mutate(_sorting(0, ["1", "2", "3"]), ["1", "2", "3"], rng=random.Random(0))
        self.assertEqual(out, ["1", "3", "2"])

    def test_exhausted_candidates_return_original(self):
        """候选耗尽时原样返回（只有一个选项、主观题），不硬造一个假答案。"""
        single = _single(0, "A", options=["A"])
        self.assertEqual(mutate(single, ["A"], rng=random.Random(0)), ["A"])
        short = _short(1)
        self.assertEqual(mutate(short, ["随便写的"], rng=random.Random(0)), ["随便写的"])

    def test_mutate_does_not_touch_input(self):
        """mutate 不改传入的答案列表，也不改 question。"""
        question = _single(0, "A")
        answers = ["A"]
        mutate(question, answers, rng=random.Random(0))
        self.assertEqual(answers, ["A"])
        self.assertEqual(question.answers, ["A"])


# ---------------------------------------------------------------- 等价判定
class SameAsTest(unittest.TestCase):
    """same_as 必须只认确定性等价，不做模糊兜底。"""

    def test_letter_case_insensitive(self):
        self.assertTrue(same_as("A", "a"))

    def test_whitespace_normalized(self):
        self.assertTrue(same_as("the answer", "the  answer"))

    def test_different_letters(self):
        self.assertFalse(same_as("A", "B"))

    def test_plural_is_different(self):
        """apple 与 apples 相似度很高，但填空里是两个答案 —— 判不等价。"""
        self.assertFalse(same_as("apple", "apples"))

    def test_truth_words_are_equivalent(self):
        self.assertTrue(same_as("True", "TRUE"))
        self.assertTrue(same_as("True", "T"))
        self.assertFalse(same_as("True", "False"))


# ---------------------------------------------------------------- 6. 估分
class EstimateTest(unittest.TestCase):
    """estimate_accuracy 的口径。"""

    def test_blank_answer_counts_wrong(self):
        """空答案算错：4 道题里第 4 道没作答 → 75%。"""
        items = [_single(i, "A") for i in range(4)]
        decided = [["A"], ["A"], ["A"], []]
        self.assertEqual(estimate_accuracy(items, decided, []), 75.0)

    def test_missing_answer_counts_wrong(self):
        """decided 里根本没这道题，同样按空答案算错。"""
        items = [_single(i, "A") for i in range(4)]
        decided = {0: ["A"], 1: ["B"]}
        self.assertEqual(estimate_accuracy(items, decided, []), 50.0)

    def test_wrong_indices_mark_failures(self):
        """wrong_indices 点名的题必须算错（哪怕 decided 里有答案）。"""
        items = [_single(i, "A") for i in range(4)]
        decided = {i: ["A"] for i in range(4)}
        self.assertEqual(estimate_accuracy(items, decided, [2]), 75.0)

    def test_subjective_counts_in_denominator(self):
        """主观题计入分母、按"已决定即算对"：错 1 道客观题 → 75%，不是 66.7%。"""
        items = [_single(0, "A"), _single(1, "A"), _short(2), _short(3, KIND_SPEAKING)]
        decided = {0: ["A"], 1: ["A"]}
        self.assertEqual(estimate_accuracy(items, decided, [1]), 75.0)

    def test_empty_page_is_perfect(self):
        self.assertEqual(estimate_accuracy([], {}, []), 100.0)

    def test_matches_plan_expected(self):
        """按计划全错、其余全对时，实估值必须等于计划里的预计值。"""
        items = _mixed()
        plan = plan_wrong(items, "80-90", rng=random.Random(13))
        decided = {question.index: list(question.answers or []) for question in items}
        self.assertEqual(estimate_accuracy(items, decided, plan.indices), plan.expected_accuracy)


# ---------------------------------------------------------------- 7. 落地
class ApplyTest(unittest.TestCase):
    """apply 只回"真的需要覆盖"的答案。"""

    def test_apply_returns_only_changed(self):
        """目标 0 分：6 道单选全部要覆盖，且每一道都不与正确答案等价。"""
        items = [_single(i, "A") for i in range(6)]
        out = apply(items, 0, rng=random.Random(0))
        self.assertEqual(sorted(out.keys()), [0, 1, 2, 3, 4, 5])
        for index, answers in out.items():
            with self.subTest(index=index):
                self.assertFalse(same_as(answers[0], "A"))

    def test_apply_keeps_questions_intact(self):
        """apply 不许改 questions 的选项与答案。"""
        items = _mixed()
        before = copy.deepcopy(items)
        apply(items, "80-90", rng=random.Random(12))
        self.assertEqual(items, before)

    def test_apply_at_full_accuracy_is_empty(self):
        """目标 100 分：一张空表，调用方一格都不该覆盖。"""
        self.assertEqual(apply(_mixed(), 100, rng=random.Random(0)), {})


if __name__ == "__main__":
    unittest.main()
