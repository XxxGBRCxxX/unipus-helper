"""提交-回读（oracle）规划器：把整页提交当探针，用并行消解把提交次数压到选项数量级。

算法来源
--------
U校园的 ``POST /course/api/v3/submit{course}{chapter}`` 在回包里给
``data.user_answers[str(i)]``，每条带 ``isRight`` 与 ``student_answer``，
所以「提交一次」本身就是一次对错查询：没有答案库、官方接口失效时，也能靠反复提交
把答案反推出来。这条路在本仓库里对应 ``model.SOURCE_ORACLE``。

开源实现 CXRunfree/AutoUnipus 用的是最朴素的串行消解：整页先全填 A，然后对每道
``isRight=False`` 的题把字母往后推一位、整页重提，直到全对。思路没错，错在把
「一次整页提交」当成了「一道题」的代价：

- 第 k 个候选字母要重提一次 ⇒ 单题最坏 O(选项数) 次；
- 逐题推进 ⇒ 整页最坏 O(题数 × 选项数) 次提交。

本模块的改进（每条都对应下面的一个属性/参数）
------------------------------------------------
1. **并行消解**：所有未确定的题在同一轮里一起换下一个候选字母，提交轮数只等于
   「最大选项数」，与题数无关。页面上每道题的答案互不影响，所以一次整页提交可以
   同时给全部题各带回一条 ``isRight``，这是免费信息，串行方案把它浪费掉了。
   复杂度从 O(题数 × 选项数) 降到 O(选项数)，代价是「提前确定」的题要多陪着提几轮
   （次数不增加，只是信息冗余）。
2. **先验前置**：AI/题库给出的首选（``prior``）排在探测序列最前面，首轮就提交它。
   首轮命中即省掉整整一轮，而「全填 A」在多数题型上命中率明显低于先验。
3. **不重测**：``isRight=False`` 过的字母进 reject 集合，后续轮次绝不再出现；
   探测序列是 letters 的一个排列，逐轮只前进。
4. **预算控制**：``max_submits`` 是整页提交次数上限，到顶就停，剩下的题用当前
   最佳猜测提交，并在 ``notes`` 里如实说「还剩 N 题没测」。
5. **目标正确率**：``target_accuracy`` 低于 100% 时按「允许多错几题」反算 sacrifice
   数量，从最不稳的题（先验为空 + 选项多 + 易错题型）里主动挑出来，不让它们进探测
   轮次 —— 每牺牲一题就省下「选项数 - 1」次提交，正确率只掉 1/题数。
6. **多选**：``max_picks>1`` 用「逐字母成员探测 + 一轮组合验证」。多选回包在一次
   提交里只给一个 isRight，没有成员级信息，所以把「单独提交某个字母」当作成员查询
   （``isRight=True`` 即该字母属于答案集），探完再整集提交验证一次。这一轮是共享的，
   多选题再多也只多 1 次提交。

不做什么
--------
- 不碰网络、不碰 Selenium、不解析页面：本模块只产出「第几轮提交哪些字母」，
  真正发请求是调用方的事。
- 不猜题型语义：``kind`` 只用来（a）判断是否多选题、（b）算不稳定性。
- ``plan()`` 是纯规划：不读 ``observe`` 的实时状态，重复调用结果一致（见
  ``OraclePlanner.plan`` 的说明）。执行器按 ``rounds`` 顺序走、用已确定值覆盖，
  ``probing`` 全空即可提前结束。
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple, Union

from .model import FRAGILE_KINDS, KIND_MULTI, parse_target_accuracy

__all__ = ["OracleQuestion", "OracleRound", "OraclePlan", "OraclePlanner"]

# target_accuracy 的入参形态：'85' / '80-90' / 85.0 / (80, 90) / [80, 90] / None
AccuracyInput = Union[str, int, float, Tuple[float, float], List[float], None]

# ---------------------------------------------------------------- 权重与系数
# 不稳定性三因子的权重。取值理由见 _instability 的 docstring：
# 先验为空是最重要的信号（0.5），选项数其次（最多 0.3），易错题型最后（0.2）。
_W_NO_PRIOR = 0.5
_W_MANY_OPTIONS = 0.3
_W_FRAGILE = 0.2
# 同分抖动的量级：必须远小于任何真实因子的差（最小差 0.2），只用来打破并列。
_W_TIEBREAK = 0.01

# 期望正确率（expected_accuracy）用的经验系数，都是估计值而非保证：
# - 多选探完 + 组合验证通过：0.9（验证轮自己也会错，且 max_picks 截断可能丢成员）
# - 多选探完但没有验证轮（被预算/轮数砍掉）：0.75
# - 多选只探了一部分字母：0.6 × 覆盖比例（成员集不全，必然漏）
_P_MULTI_VERIFIED = 0.9
_P_MULTI_UNVERIFIED = 0.75
_P_MULTI_PARTIAL = 0.6


# ---------------------------------------------------------------- 数据模型
@dataclass
class OracleQuestion:
    """一道可以拿去「提交-回读」探测的题。

    index: 与页面/回包 ``user_answers`` 的键一致（回包键是 ``str(i)``，这边用 int，
        调用方负责对齐）。重复 index 只保留第一条（plan 的 notes 会提一句）。
    letters: 可选字母，按页面顺序。多于一个字符的项（如 ``"AC"``）会被拆成单字母；
        空表表示这道题没有可点选项（不做探测，最终提交值为 ``[]``）。
    kind: ``model.KIND_*``。只有 ``KIND_MULTI`` 与 ``max_picks>1`` 会走多选分支，
        其余一律按单选处理 —— 判断「能不能多选」以 ``max_picks`` 为准，``kind``
        只作补充（``kind=multi`` 但 ``max_picks=1`` 时仍按 1 个字母截断）。
    max_picks: 多选最多选几个。<=1 且不是 multi 时就是单选。
    prior: 先验排序（AI/题库给的首选在前）。不在 ``letters`` 里的先验会被丢掉，
        保序去重后拼在探测序列最前面。
    """

    index: int
    letters: List[str] = field(default_factory=list)
    kind: str = "single"
    max_picks: int = 1
    prior: List[str] = field(default_factory=list)


@dataclass
class OracleRound:
    """一轮整页提交。

    answers: 题 index -> 本轮要提交的字母。键集合 = 参与探测的全部题
        （``OraclePlan.target_questions``），所以可以直接当表单值用：
        - 单选题在探测轮里就是「这一轮该点的那个字母」；
        - 多选题在探测轮里是「本轮要做成员查询的那个字母」，在验证轮里是预计成员集；
        - 已经探完（或候选用尽）的题给最后一次的值，仅作占位。
    probing: 本轮真正在探测的题（``answers`` 的子集）。空集表示这一轮没有新信息，
        执行器应该在这里停下 —— 也就是「提前结束」的判据。
    resolved_after: 本轮结束后**预期**能确定的题。规划期只能给估计
        （某题的最后一个候选在本轮出现 ⇒ 本轮之后它要么确定、要么彻底用尽），
        真实结果以 ``observe`` 的返回为准。
    """

    answers: Dict[int, List[str]]
    probing: List[int]
    resolved_after: List[int]


@dataclass
class OraclePlan:
    """一次规划的全部产出。字段语义见各条注释，执行器只需要 rounds + kept_wrong。

    rounds: 按顺序执行的整页提交；``len(rounds)`` 就是 expected_submits。
    target_questions: 参与探测的题（升序）。不含 kept_wrong 里的题 —— 两组不重叠。
    kept_wrong: 不参与探测、由调用方按固定值提交的题 -> 最终提交值。两类来源：
        (a) 目标正确率牺牲的题（确实会判错）；
        (b) 候选字母 <= 1 的退化题（oracle 无从比较，值就是那个字母，对错未知）。
        字段名沿用上游语义；两类都用「不探测、直接提交这个值」的方式处理，所以能共用。
    expected_submits: 预期整页提交次数（最坏情况；提前确定可更少）。
    expected_accuracy: 0–100 的估计值（经验模型，不是保证，见模块头的系数说明）。
    budget_exhausted: ``max_submits`` 不够走完全部探测轮时为 True。
    notes: 人话说明，固定顺序，供日志/UI 直接展示。
    """

    rounds: List[OracleRound] = field(default_factory=list)
    target_questions: List[int] = field(default_factory=list)
    kept_wrong: Dict[int, List[str]] = field(default_factory=dict)
    expected_submits: int = 0
    expected_accuracy: float = 0.0
    budget_exhausted: bool = False
    notes: List[str] = field(default_factory=list)


# ---------------------------------------------------------------- 内部结构
@dataclass(frozen=True)
class _Item:
    """一道题归一化之后的只读视图（plan 期间绝不修改，保证可重复规划）。"""

    index: int
    order: Tuple[str, ...]      # 探测序列 = 先验前置 + 其余字母按页面顺序
    kind: str
    limit: int                  # 多选上限（max_picks，至少 1）
    multi: bool
    probe_len: int              # 实际要探几个字母（多选受 multi_option_budget 限制）
    instability: float          # 越大越先被牺牲


@dataclass
class _Live:
    """observe 累积的实时状态（plan 不读它，见 OraclePlanner.plan 的说明）。"""

    cursor: int = 0                       # 下一个要探测的候选下标
    rejected: List[str] = field(default_factory=list)   # 已否掉的字母（保序，便于排障）
    picked: List[str] = field(default_factory=list)     # 多选里确认属于答案集的字母
    resolved: Optional[List[str]] = None   # 已确定的答案
    verify_failed: bool = False            # 多选组合验证失败过（不再重试）


# ---------------------------------------------------------------- 小工具
def _norm_letters(values: Optional[Iterable[str]]) -> List[str]:
    """把任意字母序列归一成「大写、去重、保序」的单字母表；非字母字符直接丢。

    为什么拆到单字符：回包里的 ``student_answer`` 既可能是 ``"A"``，也可能是
    ``"AC"`` 这种粘在一起的串（多选常见），拆开才能按单个字母做成员判断。
    空串、None、非字母串一律回空表 —— 绝不把「没读到答案」猜成 A。
    """
    out: List[str] = []
    seen = set()
    if values is None:
        return out
    for value in values:
        if value is None:
            continue
        text = str(value).strip().upper()
        for ch in text:
            if "A" <= ch <= "Z" and ch not in seen:
                seen.add(ch)
                out.append(ch)
    return out


def _answer_letters(value) -> List[str]:
    """解析回包里的 ``student_answer``：str 当一个单字母串，list/tuple/set 全取。"""
    if value is None:
        return []
    if isinstance(value, str):
        return _norm_letters([value])
    if isinstance(value, (list, tuple, set, frozenset)):
        return _norm_letters([str(item) for item in value])
    return _norm_letters([str(value)])


def _parse_accuracy(raw: AccuracyInput) -> Tuple[float, float]:
    """把 target_accuracy 的多种写法统一成 (下限, 上限)，越界直接 ValueError。

    复用 ``model.parse_target_accuracy`` 的字符串语义（'85' / '80-90' / '85%'），
    额外接受数值与二元序列；None 当 100–100（不牺牲任何题）。
    """
    if raw is None:
        return 100.0, 100.0
    if isinstance(raw, bool):   # bool 是 int 的子类，先挡掉，避免 True 被当成 1
        raise ValueError("目标正确率必须是 0–100 之间的数值")
    if isinstance(raw, (int, float)):
        return _check_accuracy(float(raw), float(raw))
    if isinstance(raw, str):
        return parse_target_accuracy(raw)
    try:
        items = list(raw)
    except TypeError:
        raise ValueError("目标正确率必须是数值、'80-90' 这类字符串或二元序列")
    if not items:
        raise ValueError("目标正确率不能为空")
    if len(items) == 1:
        return _check_accuracy(float(items[0]), float(items[0]))
    return _check_accuracy(float(items[0]), float(items[1]))


def _check_accuracy(low: float, high: float) -> Tuple[float, float]:
    """区间校验：必须落在 0–100 且 0 ≤ 下限 ≤ 上限。"""
    if not (0.0 <= low <= 100.0 and 0.0 <= high <= 100.0):
        raise ValueError("目标正确率必须是 0–100 之间的数值")
    if low > high:
        raise ValueError("目标正确率区间需满足 0 ≤ 下限 ≤ 上限 ≤ 100")
    return low, high


def _instability(
    prior: Sequence[str], letters: Sequence[str], kind: str, rng: random.Random
) -> float:
    """一道题的「不稳程度」打分，越高越先被牺牲。

    三个因子与理由：
    - 先验为空 +0.5：没有先验的题首轮就大概率错，牺牲它时整体正确率的边际损失最小
      （它本来就要靠探测，探测又是可省的）。
    - 候选字母多 +0.3 × min(1, (n-1)/3)：n=2 得 0.1、n=3 得 0.2、n≥4 封顶 0.3。
      用 (n-1)/3 是因为四选项是最常见形态，让它拿满权重；十选项题不该因为
      「多几个字母」就被无上限地优先牺牲。
    - 题型属于 ``FRAGILE_KINDS`` +0.2：填空/选词/连线/排序的答案本来就难猜，
      探测也更容易因为页面数据不一致而失败，牺牲它们最不容易被察觉。
    - 末尾加 rng 抖动 0–0.01：只用来打破同分，量级比最小真实因子差（0.2）小两个
      数量级，所以在固定 seed 下排序稳定、可复现。
    """
    score = 0.0
    if not prior:
        score += _W_NO_PRIOR
    count = len(letters)
    score += _W_MANY_OPTIONS * min(1.0, max(0, count - 1) / 3.0)
    if kind in FRAGILE_KINDS:
        score += _W_FRAGILE
    score += rng.random() * _W_TIEBREAK
    return score


def _composed(item: _Item, state: _Live) -> List[str]:
    """多选当前的组合答案：命中的字母按探测顺序取前 limit 个；空集回落先验首选。

    为什么按探测顺序截断而不是按字母序：探测顺序已经先验前置，前几个字母就是
    「更可信」的那些，截断时先丢最不可能的，比按字母表丢更合理。
    """
    picked = list(state.picked[: item.limit])
    if picked:
        return picked
    return [item.order[0]] if item.order else []


# ---------------------------------------------------------------- 规划器
class OraclePlanner:
    """把「整页提交 + 读回 isRight」规划成最少的并行探测轮次。

    典型用法::

        planner = OraclePlanner([OracleQuestion(0, ["A", "B", "C", "D"]), ...])
        plan = planner.plan()
        for rnd in plan.rounds:                    # 按顺序整页提交
            values = dict(rnd.answers)
            values.update({i: v for i, v in planner.answer_all().items()})  # 可选
            results = submit_and_read(values)       # 调用方的事
            done = planner.observe(results)         # 已确定的题
            if all(i not in rnd.probing for i in ...): break

    也就是说：``plan`` 给最坏情况的轮次表，``observe`` 每轮收一次回包，``probing``
    变空或者 ``observe`` 把所有题都报回来时就可以停 —— 提前结束不会让计划失效，
    只会少提交几次。

    构造参数：
    - max_submits: 整页提交次数上限（None = 不限）。0 表示一次都不提交。
    - target_accuracy: 目标正确率，'85' / '80-90' / 85.0 / (80, 90) 都吃。
      牺牲数量按**下限**算（要在最坏情况下也保住下限），所以报 '80-90' 时只牺牲
      能保住 80% 的那么多题。
    - max_rounds: 轮次上限（None = 不限）。max_submits 与它取较小者。
    - rng: 只用在不稳定性同分抖动上。传 ``random.Random(seed)`` 时结果完全可复现；
      不传就用进程级随机源（plan 内部只会取一次随机数，所以重复调用仍然一致）。
    - multi_option_budget: 多选题最多探几个字母（None = 全探，<=0 视为 1）。
      每题至少探 1 个字母，否则多选完全无信息。
    """

    def __init__(
        self,
        questions: Sequence[OracleQuestion],
        *,
        max_submits: Optional[int] = None,
        target_accuracy: AccuracyInput = (100.0, 100.0),
        max_rounds: Optional[int] = None,
        rng: Optional[random.Random] = None,
        multi_option_budget: Optional[int] = None,
    ) -> None:
        self._rng = rng if rng is not None else random.Random()
        self._max_submits = None if max_submits is None else max(0, int(max_submits))
        self._max_rounds = None if max_rounds is None else max(0, int(max_rounds))
        self._target_low, self._target_high = _parse_accuracy(target_accuracy)
        self._multi_budget = (
            None if multi_option_budget is None else max(1, int(multi_option_budget))
        )

        items: List[_Item] = []
        by_index: Dict[int, _Item] = {}
        self._duplicates: List[int] = []
        for question in questions or []:
            index = int(getattr(question, "index", 0))
            if index in by_index:
                self._duplicates.append(index)
                continue
            letters = _norm_letters(getattr(question, "letters", None))
            letter_set = set(letters)
            prior = [ch for ch in _norm_letters(getattr(question, "prior", None)) if ch in letter_set]
            order = prior + [ch for ch in letters if ch not in set(prior)]
            kind = str(getattr(question, "kind", "single") or "single").strip().lower()
            max_picks = int(getattr(question, "max_picks", 1) or 1)
            multi = max_picks > 1 or kind == KIND_MULTI
            limit = max(1, max_picks)
            if multi:
                probe_len = min(len(order), self._multi_budget or len(order))
            else:
                probe_len = len(order)
            item = _Item(
                index=index,
                order=tuple(order),
                kind=kind,
                limit=limit,
                multi=multi,
                probe_len=probe_len,
                instability=_instability(prior, letters, kind, self._rng),
            )
            items.append(item)
            by_index[index] = item
        items.sort(key=lambda it: it.index)
        self._items: Tuple[_Item, ...] = tuple(items)
        self._by_index: Dict[int, _Item] = by_index
        self._live: Dict[int, _Live] = {}

    # ------------------------------------------------------------ 规划
    def plan(self) -> OraclePlan:
        """产出最坏情况的整页提交轮次表。

        纯函数：不读 ``observe`` 的实时状态、不改本对象、更不改调用方传进来的
        ``OracleQuestion``（构造时已复制成只读元组），所以重复调用结果完全一致。
        执行器应按 rounds 顺序走，用已确定值覆盖 answers，``probing`` 为空即提前结束。

        边界：题目为空 -> rounds 空、expected_accuracy 0.0；某题候选 <= 1 个字时
        不进探测（用不上 oracle），直接进 ``kept_wrong``。
        """
        notes: List[str] = []
        items = list(self._items)
        total = len(items)
        if total == 0:
            return OraclePlan(
                rounds=[],
                target_questions=[],
                kept_wrong={},
                expected_submits=0,
                expected_accuracy=0.0,
                budget_exhausted=False,
                notes=["没有题目：oracle 无可探测，也不产生任何提交。"],
            )
        if self._duplicates:
            dup = ", ".join(str(i) for i in sorted(set(self._duplicates)))
            notes.append(f"有重复的题号（{dup}），只保留第一条，其余忽略。")

        # 1) 拆成「能比较」与「不值得探测」两组
        probe_able = [it for it in items if len(it.order) >= 2]
        degenerate = [it for it in items if len(it.order) < 2]

        kept_wrong: Dict[int, List[str]] = {}
        deliberate = set()
        one_letter = 0
        no_letter = 0
        for it in degenerate:
            if it.order:
                kept_wrong[it.index] = [it.order[0]]
                one_letter += 1
            else:
                kept_wrong[it.index] = []
                no_letter += 1

        # 2) 目标正确率 < 100 时，从最不稳的题里主动放弃若干道。
        # 用下限算：'80-90' 要求在**最坏**情况下仍 ≥ 80%，所以只能放弃能保住 80% 的量。
        allowed_wrong = int(math.floor(total * (100.0 - self._target_low) / 100.0 + 1e-9))
        allowed_wrong = max(0, min(allowed_wrong, len(probe_able)))
        sacrificed: List[_Item] = []
        if allowed_wrong > 0:
            ranked = sorted(probe_able, key=lambda it: (-it.instability, it.index))
            sacrificed = ranked[:allowed_wrong]
            for it in sacrificed:
                kept_wrong[it.index] = [it.order[0]]
                deliberate.add(it.index)
        dropped = {it.index for it in sacrificed}
        target = [it for it in probe_able if it.index not in dropped]

        # 3) 探测轮：第 depth 轮里所有未探完的题一起换成 order[depth]
        probe_rounds: List[OracleRound] = []
        depth_count = max((it.probe_len for it in target), default=0)
        for depth in range(depth_count):
            answers: Dict[int, List[str]] = {}
            probing: List[int] = []
            resolved_after: List[int] = []
            for it in target:
                if depth < it.probe_len:
                    answers[it.index] = [it.order[depth]]
                    probing.append(it.index)
                    if depth + 1 >= it.probe_len:
                        resolved_after.append(it.index)
                else:
                    # 候选已用尽：保留最后一次的值占位，不再算进 probing
                    answers[it.index] = [it.order[-1]]
            probe_rounds.append(
                OracleRound(answers=answers, probing=probing, resolved_after=resolved_after)
            )

        # 4) 多选：探完成员后再共享 1 轮组合验证（多选再多也只多 1 次）
        multi_target = [it for it in target if it.multi]
        verify_round: Optional[OracleRound] = None
        if multi_target and depth_count > 0:
            answers = {}
            for it in target:
                if it.multi:
                    answers[it.index] = list(it.order[: min(it.limit, it.probe_len)])
                else:
                    answers[it.index] = [it.order[-1]]
            verify_round = OracleRound(
                answers=answers,
                probing=[it.index for it in multi_target],
                resolved_after=[it.index for it in multi_target],
            )

        rounds = list(probe_rounds)
        if verify_round is not None:
            rounds.append(verify_round)
        needed = len(rounds)

        # 5) 两个上限取较小者；rounds 是前缀截断，所以 probe 覆盖数就是截断长度
        cap = needed
        if self._max_rounds is not None:
            cap = min(cap, self._max_rounds)
        if self._max_submits is not None:
            cap = min(cap, self._max_submits)
        rounds = rounds[:cap]
        probe_kept = min(len(rounds), len(probe_rounds))
        verify_kept = verify_round is not None and len(rounds) > len(probe_rounds)
        unfinished = [it for it in target if probe_kept < it.probe_len]
        budget_exhausted = self._max_submits is not None and self._max_submits < needed

        # 6) 期望正确率：逐题给概率再平均（0–100）
        prob_sum = 0.0
        for it in items:
            if it.index in deliberate:
                p = 0.0
            elif it.index in kept_wrong:
                # 退化题：唯一字母（n=1）按「选项表完整则必对」记 1.0；没字母记 0
                p = 1.0 / len(it.order) if it.order else 0.0
            else:
                covered = min(probe_kept, it.probe_len)
                if it.multi:
                    if covered < it.probe_len:
                        p = _P_MULTI_PARTIAL * (covered / float(it.probe_len))
                    elif verify_kept:
                        p = _P_MULTI_VERIFIED
                    else:
                        p = _P_MULTI_UNVERIFIED
                else:
                    p = 1.0 if covered >= it.probe_len else covered / float(it.probe_len)
            prob_sum += p
        expected_accuracy = round(100.0 * prob_sum / total, 2)

        # 7) notes：顺序固定，方便日志对比与断言
        if target:
            serial = sum(len(it.order) for it in target)
            notes.append(
                f"并行消解：{len(target)} 题同时推进，最坏情况每题试完全部候选，"
                f"整页重提 {needed} 次（次数只由最大候选数决定，与题数无关）；"
                f"同样这批题串行推进要 {serial} 次。"
            )
            notes.append(
                f"预期提交次数 expected_submits={len(rounds)} 按最坏情况记；"
                f"某题首轮就命中、observe 把题都报回来之后就能提前结束，最少 1 次。"
            )
            notes.append(
                "不重测：每题的探测序列是它的字母表的一个排列（先验前置），逐轮只前进，"
                "isRight=False 过的字母不会再出现在后续轮次。"
            )
        else:
            notes.append("没有可探测的题（候选字母都不足 2 个）：expected_submits=0。")

        if sacrificed:
            joined = ", ".join(str(it.index) for it in sorted(sacrificed, key=lambda x: x.index))
            notes.append(
                f"目标正确率下限 {self._target_low:g}%：允许错 {allowed_wrong} 题，"
                f"已主动放弃 {len(sacrificed)} 题（题号 {joined}），它们不进探测轮次、"
                f"最终按先验首选提交，预计判错。"
            )
        if one_letter:
            notes.append(
                f"{one_letter} 题只有一个候选字母，oracle 无从比较（不占提交预算），"
                f"直接按该字母提交，对错未知。"
            )
        if no_letter:
            notes.append(
                f"{no_letter} 题没有任何候选字母，最终提交值留空（[]），需调用方另行处理。"
            )
        if multi_target:
            budget_text = "全部" if self._multi_budget is None else str(self._multi_budget)
            notes.append(
                f"{len(multi_target)} 题多选：逐字母单独探测成员关系（每题最多探 {budget_text} 个字母），"
                f"探完再共享 1 轮组合验证，按 max_picks 截断；成员集为空时回落先验首选。"
            )
        if budget_exhausted:
            notes.append(
                f"提交预算 max_submits={self._max_submits} 只够 {len(rounds)} 轮，"
                f"还剩 {len(unfinished)} 题没测（用当前最佳猜测提交）。"
            )
        if self._max_rounds is not None and self._max_rounds < needed:
            notes.append(
                f"max_rounds={self._max_rounds} 截断到 {len(rounds)} 轮（最坏需要 {needed} 轮），"
                f"剩下的题按当前最佳猜测提交。"
            )
        if target and not budget_exhausted and len(rounds) < needed:
            notes.append(
                f"被轮次上限截断：{len(unfinished)} 题没探完，最终提交用其最后一个候选。"
            )
        if target:
            notes.append(
                "若某题的全部候选都被否掉（说明真答案不在 letters 里），该题按先验首选占位、"
                "不再重测，调用方应把它记为确定失败。"
            )

        return OraclePlan(
            rounds=rounds,
            target_questions=[it.index for it in target],
            kept_wrong={k: kept_wrong[k] for k in sorted(kept_wrong)},
            expected_submits=len(rounds),
            expected_accuracy=expected_accuracy,
            budget_exhausted=budget_exhausted,
            notes=notes,
        )

    # ------------------------------------------------------------ 回读
    def observe(self, results: Dict[int, dict]) -> Dict[int, List[str]]:
        """吃一轮提交的回包，返回**本轮刚确定**的题 -> 正确字母（未确定的不出现）。

        ``results`` 是 ``{题号: {"isRight": bool, "student_answer": ["A", ...]}}``，
        键可以是 int 也可以是数字字符串（回包本来就是 ``str(i)``）。

        容错约定（都是「不知道就说不知道」，绝不猜成对）：
        - ``student_answer`` 是 str 就当单字母串（``"AC"`` 拆成 A、C），是 list/tuple
          就全取，缺失或认不出字符时回落到「本轮本该提交的那个候选」；
        - ``isRight`` 缺失或为 None -> 本题按未确定处理：既不推进游标也不判对；
        - 重复汇报同一个错字母不会让游标跳格（游标只在「报的就是当前候选」时前进一格），
          这样调用方重试、重复上报都不会漏掉一个候选；
        - 未知题号、非 dict 负载、已经确定的题一律忽略；
        - 单选把候选用尽仍没对（真答案不在 letters 里）时不再接受汇报，
          ``answer()`` 回落先验首选，这一题注定判错。

        多选语义：探测轮里 ``isRight=True`` 表示「刚提交的这个字母属于答案集」，
        探完进入组合验证轮；验证轮 ``isRight=True`` 才算确定（用回包里的
        ``student_answer`` 当答案，缺失时用累积的成员集）。
        """
        resolved_now: Dict[int, List[str]] = {}
        if not results:
            return resolved_now
        for raw_index, payload in results.items():
            try:
                index = int(raw_index)
            except (TypeError, ValueError):
                continue
            item = self._by_index.get(index)
            if item is None or not isinstance(payload, dict):
                continue
            state = self._live.get(index)
            if state is None:
                state = _Live()
                self._live[index] = state
            if state.resolved is not None or state.verify_failed:
                continue
            if "isRight" not in payload or payload.get("isRight") is None:
                continue
            is_right = bool(payload.get("isRight"))
            submitted = _answer_letters(payload.get("student_answer"))
            current = item.order[state.cursor] if state.cursor < item.probe_len else ""
            letter = submitted[0] if submitted else current

            if state.cursor >= item.probe_len:
                if not item.multi:
                    continue        # 单选候选已用尽，真答案不在候选里，不再判
                # 组合验证轮
                if is_right:
                    answer = submitted if submitted else _composed(item, state)
                    state.resolved = list(answer)
                    resolved_now[index] = list(answer)
                else:
                    state.verify_failed = True
                continue

            # 探测轮
            if is_right:
                if item.multi:
                    if letter and letter not in state.picked:
                        state.picked.append(letter)
                    if item.order[state.cursor] == letter:
                        state.cursor += 1
                else:
                    answer = [letter] if letter else _composed(item, state)
                    state.resolved = list(answer)
                    resolved_now[index] = list(answer)
                continue

            # 判错：记落选集合，只在「报的就是当前候选」时前进一格
            if letter and letter not in state.rejected:
                state.rejected.append(letter)
            if item.order[state.cursor] == letter:
                state.cursor += 1
        return resolved_now

    # ------------------------------------------------------------ 查询
    def answer(self, index: int) -> List[str]:
        """当前这一题该提交的字母（把 observe 累积的状态折成一个可提交值）。

        - 已确定 -> 正确字母；
        - 单选还在探测 -> 下一个候选；
        - 多选还在探测 -> 下一个要做成员查询的字母（一次一个，和 plan 的探测轮一致）；
        - 多选探完 -> 目前命中的成员集（截断到 max_picks），空集回落先验首选；
        - 候选用尽 -> 回落先验首选（占位，这题注定错）。
        未知题号或没有候选字母 -> []。
        """
        try:
            key = int(index)
        except (TypeError, ValueError):
            return []
        item = self._by_index.get(key)
        if item is None:
            return []
        state = self._live.get(key)
        if state is not None and state.resolved:
            return list(state.resolved)
        if item.multi:
            # 探测轮里一次只提交一个字母（成员查询），探完/截断后才给组合集；
            # 没有状态时同样返回第一个候选，与 plan 的探测轮一致。
            if state is not None and state.cursor < item.probe_len:
                return [item.order[state.cursor]]
            return _composed(item, state) if state is not None else (
                [item.order[0]] if item.order else []
            )
        if state is not None and state.cursor < item.probe_len:
            return [item.order[state.cursor]]
        return [item.order[0]] if item.order else []

    def rejected(self, index: int) -> List[str]:
        """某一题已经被否掉的字母（保序）；未知题号回空表。排障与日志用。"""
        try:
            key = int(index)
        except (TypeError, ValueError):
            return []
        state = self._live.get(key)
        return list(state.rejected) if state is not None else []

    def __repr__(self) -> str:      # 便于 selftest / 日志打印
        return f"OraclePlanner(questions={len(self._items)}, multi={self._multi_budget})"
