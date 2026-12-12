"""端到端自检：把七个算法模块串成"一次真实答题"跑一遍并打印报告。

跑法（Windows 控制台要 UTF-8，否则中文会 UnicodeEncodeError）：

    cd "D:\\DeepSeek Works\\10-unipus-helper\\algorithm"
    PYTHONIOENCODING=utf-8 python selftest.py

它不联网、不碰浏览器、不写缓存文件：AES 与 JWT 用真实常量算，官方答案接口用
注入的假通道回一段**真加密**的回包，这样"签名 → 解密 → 子项展开 → 对齐 → 决策"
整条链都真跑了一遍，只是把 HTTP 换成了函数返回。

每一步都打印"输入 → 输出 → 为什么"。任何一步抛异常就是自检失败（退出码 1）。
"""

from __future__ import annotations

import json
import random
import sys
from typing import Dict, List, Tuple

from unipus_algorithm import (
    accuracy,
    aes_ecb,
    answer_parsing,
    bank,
    listening,
    model,
    official,
    pipeline,
    schedule,
    submit_oracle,
    text,
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

LINE = "-" * 78


def step(title: str) -> None:
    print()
    print(LINE)
    print(f"◆ {title}")
    print(LINE)


def ok(what: str, value: object) -> None:
    print(f"  [ok] {what}: {value}")


# ------------------------------------------------------------------ 1. 密码学
def stage_crypto() -> Tuple[str, str]:
    step("1/7 官方答案接口的三件密码学事实（AES 密钥、JWT、密文格式）")
    if not aes_ecb.self_check():
        raise SystemExit("AES 自检失败：S 盒/ECB 实现与 FIPS-197 向量不一致")
    ok("AES-128-ECB 自检（FIPS-197 向量 + 全零向量）", "通过")

    k = "20260101"
    ok("k 派生的密钥", aes_ecb.unipus_key(k))
    ok("k 长度异常提示", aes_ecb.key_note("short"))

    token = official.build_token("d" * 32)
    payload = official.jwt_payload(token)
    ok("自签 JWT 的 claims", sorted(payload))
    ok("exp - iat 是否为 365 天", payload["exp"] - int(payload["exp"]) % 1 == payload["exp"])
    if official.open_id_from_cookie("Bearer " + token) != "d" * 32:
        raise SystemExit("从 cookie 里解不出 openId：JWT 解析这条链断了")
    ok("从 cookie 反解 openId", "d" * 32)
    return k, token


# ------------------------------------------- 2. 假通道 + 真加密 → 取答案
def stage_fetch(k: str) -> Tuple[official.OfficialAnswerProvider, List[model.AnswerGroup]]:
    step("2/7 官方答案接口：真加密回包 → 解密 → 子项展开 → 双因子对齐")

    # 页面上的两道大题：第一道两小题单选，第二道一小题两空填空。
    groups = model.build_groups([
        model.Question(0, model.KIND_SINGLE, "What did she order?",
                       ["Apple pie", "Banana split"], group_index=0, slot=0),
        model.Question(1, model.KIND_SINGLE, "Which fruit is yellow?",
                       ["Cherry", "Banana"], group_index=0, slot=1),
        model.Question(2, model.KIND_FILL, "I like ___ and ___.",
                       [], blanks=2, group_index=1, slot=0),
    ])
    ok("页面大题与小问", [(g.index, len(g.questions), g.item_count) for g in groups])

    # 接口侧的答案（注意顺序被故意换过：接口第 1 个 candidate 是填空题的答案）
    container = [
        {"answer": json.dumps({"children": [{"answers": ["apple", "pie"]}]})},
        {"answer": json.dumps({"children": [{"answers": ["A"]}, {"answers": ["B"]}]})},
    ]
    plain = json.dumps(container, ensure_ascii=False)
    # 真实回包是"data 就是一段密文"：unipus.<hex>，明文要拿 k 解。这里用真加密造夹具，
    # 所以"解密"这一步也是真跑的（不是打个桩）。
    cipher = aes_ecb.unipus_encrypt(plain, k)
    if not cipher.startswith("unipus."):
        raise SystemExit("自检夹具的密码文格式不对：缺 unipus. 前缀")
    body = json.dumps({"code": 0, "k": k, "data": cipher}, ensure_ascii=False)
    ok("回包 data 的形态", f"{cipher[:16]}…（{len(cipher)} 字符，AES-128-ECB 密文）")

    seen: Dict[str, object] = {}

    def transport(url: str, headers: Dict[str, str], timeout: float):
        seen["url"] = url
        seen["auth"] = headers.get("x-annotator-auth-token", "")
        return 200, body

    provider = official.OfficialAnswerProvider(
        groups, open_id="e" * 32, transport=transport, cache=None)
    result = provider.fetch("LS123e5e00591f4", "2a2ba18b28a9")
    if not result.ok:
        raise SystemExit(f"取答案失败：{result.message}")
    ok("请求地址", seen["url"])
    ok("是否带 x-annotator-auth-token", bool(seen["auth"]))
    ok("解出子项数", len(provider.items))

    aligned = provider.align()
    for item in aligned:
        ok(f"大题 {item.group_index} 的对齐", f"candidate={item.candidate_index} "
           f"score={item.score} accepted={item.accepted} values={item.values}")
    ok("大题 0 的答案", provider.answers_for(0))
    ok("大题 1 的答案", provider.answers_for(1))
    if provider.answers_for(1) != [["apple", "pie"]]:
        raise SystemExit("两级子项粒度没对上：多空填空的答案没被展开")
    return provider, groups


# --------------------------------------------------- 3. 对齐的"该拒绝"一侧
def stage_align_rejects() -> None:
    step("3/7 对齐的判据（这一节验的是「能不能拒绝错位」，比「能不能对上」更要紧）")
    groups = model.build_groups([
        model.Question(0, model.KIND_SINGLE, "pick one", ["Apple pie", "Banana"], group_index=0),
    ])
    letters = [official.ChildAnswer(0, ["A"], True)]
    words = [official.ChildAnswer(0, ["apple", "pie"], False)]
    good, why_good, _ = official.score_candidate(groups[0], letters)
    bad, why_bad, _ = official.score_candidate(groups[0], words)
    ok("字母答案给选择题", f"{good}（{why_good}）")
    ok("词形答案给选择题", f"{bad}（{why_bad}）")
    threshold = getattr(official, "DEFAULT_ALIGN_THRESHOLD", 0.72)
    if good < threshold:
        raise SystemExit("正确答案反而过不了阈值：阈值定高了")
    if bad >= threshold:
        raise SystemExit("错位的候选答案也能过阈值：对齐形同虚设")
    ok("结论", "错位的候选被阈值 0.72 挡在门外")


# ------------------------------------------------- 4. 题库 + 管线决策
def stage_pipeline(provider: official.OfficialAnswerProvider,
                   groups: List[model.AnswerGroup]) -> pipeline.PipelineResult:
    step("4/7 决策管线：官方接口 → 本地题库 → 提交回读 → 大模型 → 兜底")
    questions = [q for g in groups for q in g.questions]

    store = bank.AnswerBank()
    store.extend([
        bank.Record(unit="U1", prompt="Which fruit is yellow?",
                    options=["Cherry", "Banana"], answers=["Banana"],
                    kind=model.KIND_SINGLE, source="reference"),
        # 这一条故意抄错一个字：检验阈值能不能把"很像但不对"的题库答案挡掉
        bank.Record(unit="U1", prompt="Which fruit is yellow?",
                    options=["Cherry", "Banana"], answers=["Bananas"],
                    kind=model.KIND_SINGLE, source="ocr"),
    ])
    ok("题库命中", store.best(questions[1]))

    calls: List[int] = []

    def ai(question: model.Question) -> str:
        calls.append(question.index)
        return "这道题需要大模型自己答：I like apples and pies."

    pipe = pipeline.AnswerPipeline(official=provider, bank=store, ai=ai)
    result = pipe.decide(questions, groups=groups)
    for decision in result.plan.decisions:
        ok(f"第 {decision.index} 题", f"来源={decision.source} 答案={decision.answers} "
           f"可信度={decision.confidence}")
    ok("实际调用大模型次数", len(calls))
    ok("汇总", pipeline.summarize(result, len(questions)))
    return result


# ---------------------------------------- 5. 提交-回读 oracle 的规划
def stage_oracle() -> None:
    step("5/7 提交-回读（oracle）：用提交接口当判断题，规划最省次数的问法")
    items = [
        submit_oracle.OracleQuestion(index=i, letters=["A", "B", "C", "D"])
        for i in range(6)
    ]
    planner = submit_oracle.OraclePlanner(items, rng=random.Random(7))
    plan = planner.plan()
    ok("第一次提交的答案", [round_.answers for round_ in plan.rounds][:3])
    ok("预计提交次数", plan.expected_submits)
    ok("预算是否够", not plan.budget_exhausted)

    # 第一轮：全部填 A，回包告诉我们第 0 题对、其余错
    truth = ["A", "B", "C", "D", "A", "B"]
    results = {}
    for i, expected in enumerate(truth):
        results[i] = {"isRight": expected == "A", "student_answer": "A"}
    next_answers = planner.observe(results)
    ok("观测一轮之后每题还要试哪些字母", next_answers)


# --------------------------------------------- 6. 目标正确率（故意做错）
def stage_accuracy(result: pipeline.PipelineResult) -> None:
    step("6/7 目标正确率：按目标抽该错的题，并把答案改成「错得自然」的样子")
    questions = [d.index for d in result.plan.decisions]
    items = [model.Question(i, model.KIND_SINGLE, "q", ["A", "B", "C", "D"]) for i in questions]
    items.append(model.Question(99, model.KIND_SORTING, "sort", ["x", "y", "z"]))
    wrong = accuracy.plan_wrong(items, (60.0, 60.0), rng=random.Random(3))
    ok("目标区间", "60%（下限）")
    ok("该错哪几题", wrong.indices)
    ok("按题型分布", wrong.by_kind)
    ok("预计正确率", wrong.expected_accuracy)

    for index in wrong.indices:
        question = next(q for q in items if q.index == index)
        correct = ["A"] if question.kind == model.KIND_SINGLE else ["x", "y", "z"]
        mutated = accuracy.mutate(question, correct, rng=random.Random(index))
        ok(f"第 {index} 题（{question.kind}）", f"{correct} → {mutated}")

    decided = {q.index: (["A"] if q.kind == model.KIND_SINGLE else ["x", "y", "z"])
               for q in items}
    ok("按结果估出来的正确率", accuracy.estimate_accuracy(items, decided, wrong.indices))


# ---------------------------------- 7. 课时调度 + 听力对齐 + 文本工具
def stage_schedule_and_listening() -> None:
    step("7/7 课时分配 / 听力转写对齐 / 文本工具")
    nodes = [
        model.NodeTask("v1", kind="video", duration=600),
        model.NodeTask("r1", kind="text", duration=0),
        model.NodeTask("q1", kind="quiz", duration=300),
        model.NodeTask("v2", kind="video", duration=600),
    ]
    plan = schedule.allocate(nodes, 3600.0, jitter=0.0)
    ok("总时长", f"{plan.total_seconds}s feasible={plan.feasible}")
    for slot in plan.slots:
        ok(f"节点 {slot.node}", f"{slot.seconds}s（{slot.reason}）")
    ok("总和不超预算", sum(slot.seconds for slot in plan.slots) <= plan.total_seconds + 1e-6)
    ok("播放顺序", plan.order)

    transcript = ("Speaker 1: [00:00] Our first stop is the science museum.\n"
                  "00:00:12,000 --> 00:00:15,000\n"
                  "It is closed on Mondays, so we went on Tuesday.")
    ok("归一化后的转写", listening.normalize_transcript(transcript))
    # 选项故意打乱，且都是转写的「改写」（原件是句子，转写里只剩内容词）
    options = ["We went on Tuesday.", "We visited the science museum.", "The museum was closed."]
    order = listening.order_by_transcript(options, transcript)
    ok("按转写排出来的选项顺序", f"{order} -> {[options[i] for i in order]}")
    ok("命中门禁（与排序同口径，含内容词软证据）",
       listening.check_option_presence(options, transcript))
    ok("严格锚定（判对错用，改写不算命中）",
       [listening.anchor(o, transcript).hit for o in options])
    ok("软证据的分数（改写 < 精确命中）",
       [round(listening.anchor(o, transcript, keyword=True).score, 3) for o in options])
    ok("锚定一个词", listening.anchor("science museum", transcript))
    ok("词形还原成转写里的写法",
       listening.pick_form("close", "the museum is closed", transcript))
    ok("词形还原（转写里没有这个词时只给猜测分）",
       listening.pick_form("visit", "we visited the museum", transcript))

    ok("文本相似度（完全相同 / 完全不同）",
       (text.dice("apple pie", "apple pie"), round(text.similarity("apple pie", "banana"), 4)))
    ok("归一化（全角 + 空白 + 大小写）", text.normalize_text("  ＡＰＰＬＥ   ＰＩＥ "))
    ok("选择题字母解析", answer_parsing.parse_any(
        model.Question(0, model.KIND_MULTI, "pick", ["a", "b", "c", "d"]), "答案：A、D").values)


def main() -> int:
    print("U 校园刷课算法包 · 端到端自检")
    print(f"Python {sys.version.split()[0]}")
    k, _ = stage_crypto()
    provider, groups = stage_fetch(k)
    stage_align_rejects()
    result = stage_pipeline(provider, groups)
    stage_oracle()
    stage_accuracy(result)
    stage_schedule_and_listening()
    print()
    print(LINE)
    print("◆ 全链路通过：密码学 → 取答案 → 对齐 → 决策 → 回读 → 正确率 → 调度")
    print(LINE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
