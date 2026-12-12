"""U校园刷课算法的"纯逻辑内核"（零第三方依赖，可离线单测）。

拆分理由（对照上游那个 17989 行的单文件主程序）：凡是"给定输入就能算出答案/顺序/
得分"的部分全部搬到这里，主程序只保留浏览器操作。这样三类事情第一次变得可验证：
1. 解密与 JWT 签名 —— 花几十毫秒跑一遍 FIPS-197 向量就知道对不对，不必等真请求；
2. 答案解析 —— 一份字符串进、一组答案出，拿几十条真实脏数据当回归；
3. 决策与节奏 —— 谁答、错几题、每课时长怎么分，全是纯函数，能算期望值。

模块清单：
    model            题型/题目/答案组/节点/决策 的数据结构与常量
    text             归一化与相似度（选项贴合、题库检索、转写对齐共用）
    aes_ecb          AES-128-ECB（自包含实现）+ "1a2b3c4d"+k 密钥派生
    answer_parsing   答案解析器族（字母/真假/编号/排序/配对/选词/填空/参考文本）
    official         官方答案接口（HS256 自签 JWT + 密文解密 + 双因子对齐 + 缓存）
    submit_oracle    提交-回读 oracle（把提交接口当判断题，用最少轮次求全对）
    bank             题库（OCR 文本 → 归一化 → 相似度检索 → 复用答案）
    accuracy         目标正确率规划与"看起来像真的"错答生成
    schedule         课时调度（下限优先 + 最大余数法 + 抖动守恒）
    listening        听力转写对齐（锚定、排序重排、词形候选）
    pipeline         决策编排（来源优先级 + 预算 + 正确率前置参与）
    adapter          上游 UnipusAI_Helper 对象 <-> 本层数据结构 的翻译（鸭子类型）
    submit_ack       提交回执判定（ok / 限流 600001·600002 / 致命 / 未知）
    submit_pacer     提交节流（按题型间隔 + 每分钟上限 + 限流冷却 + 连续限流熔断）
    protocol         U 校园协议客户端（内容解密 / 答案 / 进度 / 提交，注入式传输层）
    videotag         视频打点协议直报（playPoint 出帧 + payload + Socket.IO 包）
    completion       完成度与耗时推断（逐项结果 → 完成度 / 剩余时间 / 卡住提示）

约定：本包**不 import selenium / requests / PySide6**，唯一外部依赖是可选的
`cryptography`（有则加速 AES，没有就走自带的纯 Python 实现）。
"""

from __future__ import annotations

__version__ = "1.0.0"

MISSING: dict = {}

_CORE = (
    "adapter",
    "aes_ecb",
    "answer_parsing",
    "bank",
    "completion",
    "model",
    "official",
    "pipeline",
    "protocol",
    "submit_ack",
    "submit_oracle",
    "submit_pacer",
    "text",
    "videotag",
)
_OPTIONAL = ("accuracy", "listening", "schedule")

for _name in _CORE + _OPTIONAL:
    try:                       # 可选模块缺席不该让整包 import 失败（写代码期间很常见）
        globals()[_name] = __import__(f"{__name__}.{_name}", fromlist=[_name])
    except Exception as _exc:  # pragma: no cover - 只在缺模块时走到
        globals()[_name] = None
        MISSING[_name] = f"{type(_exc).__name__}: {_exc}"

# ``progress`` 不是模块，是 ``submit_ack`` 里的纯函数；这里转出来省得调用方记路径
progress = getattr(submit_ack, "progress", None)

__all__ = ["__version__", "MISSING", "progress", *_CORE, *_OPTIONAL]
