# U 校园刷课算法层（unipus-algorithm）

本目录是**算法层参考实现**：把本机 U 校园刷课应用（`D:\DeepSeek Works\10-unipus-helper\UnipusAI-Helper.exe`，
上游 <https://github.com/YSJohnson/UnipusAI-Helper> @ 58c48a2，AGPL-3.0）里散落在 1.8 万行主程序中的
"取答案 / 对答案 / 排顺序 / 算时长 / 控正确率"逻辑，收敛成一套**纯函数 + 单测 + 端到端自检**的包；
再结合 9 个开源实现（见 `docs/reference/9仓库算法对照.md`）补齐它们各自缺的那一环。

一句话定位：**它不联网、不点浏览器、不写死答案**；输入是"页面上的题 + 已经拿到的原始素材"，
输出是"每道题该填什么、为什么这么填、这个结论有多可信"。真正点页面的是上游 `UnipusAI_Helper.py`。

## 目录

```
algorithm/
├─ unipus_algorithm/            16 个模块，约 7,300 行
│  ├─ model.py                  题型/题目/答案组/节点/决策 的数据结构（唯一真相源）
│  ├─ text.py                   归一化、切词、相似度、编号切分（所有比较的地基）
│  ├─ aes_ecb.py                AES-128-ECB（官方答案密文的解密原语，零依赖实现）
│  ├─ answer_parsing.py         25 种"答案文本 → 结构化答案"的解析器族
│  ├─ official.py               官方答案接口：自签 JWT + 解密 + 双因子对齐 + 缓存
│  ├─ submit_oracle.py          提交-回读 oracle：用提交接口当判题器
│  ├─ bank.py                   本地题库：OCR 清洗、参考文本解析、三因子检索
│  ├─ listening.py              听力转写：归一化、锚定（两档证据）、按转写排序、词形还原
│  ├─ schedule.py               课时分配：下限优先 + 最大余数 + 抖动守恒
│  ├─ accuracy.py               目标正确率：抽哪几题错 + 怎么错得像人
│  ├─ pipeline.py               决策编排：官方接口 → 题库 → oracle → 大模型 → 兜底
│  ├─ protocol.py               U 校园协议客户端：现签 token、内容解密、答案/提交/进度三个端点
│  ├─ submit_ack.py             提交回包判定：成功/限流/未登录/其它错误，带冷却时长
│  ├─ submit_pacer.py           提交节流：题型底盘间隔、600001/600002 冷却、每分钟硬上限、连续限流熔断
│  ├─ videotag.py              视频打点：整段 playPoint 出帧 + Socket.IO 包 + 区间覆盖率自检
│  └─ adapter.py                上游 Question/答案 与 本层数据结构 的翻译（鸭子类型）
├─ tests/                       410 条单测（14 个文件，标准库 unittest）
├─ run_tests.py                 跑测试（不需要 pytest）
├─ selftest.py                  端到端自检：7 段，全链路一遍跑通
└─ docs/                        算法说明、九仓库对照、上游接线指南
```

## 跑法（本机实测：Python 3.12.10，无第三方依赖）

```bash
cd "D:\DeepSeek Works\10-unipus-helper\algorithm"

# 1) 单测（410 条，约 0.15 秒）
PYTHONIOENCODING=utf-8 python run_tests.py

# 2) 端到端自检（7 段：密码学 → 取答案 → 对齐 → 决策 → 回读 → 正确率 → 调度）
PYTHONIOENCODING=utf-8 python selftest.py
```

Windows 控制台默认 GBK，**必须带 `PYTHONIOENCODING=utf-8`**，否则中文断言输出会
`UnicodeEncodeError`（不是代码错，是终端编码错）。

## 设计原则（改之前先读）

1. **证据说话，不猜**。取不到就说取不到：`answers_for` 未命中回 `[]`、`align` 低于阈值标
   `accepted=False`、听力锚定没命中就 `hit=False`。日志里的"失败原因"和"成功结果"一样重要。
2. **阈值都带出处**。0.72 / 0.82 / 0.55 这些数字在代码注释里写清"为什么是这个数、被什么实验顶出来的"，
   不允许出现"调一调就能用"的魔法值。
3. **纯函数优先**。除了 `AnswerCache` 落一个 JSON、`_default_transport` 发一次 HTTP，其余全是纯函数：
   同样的输入永远同样的输出，可以脱网复现、可以写测试。
4. **不做"看起来对了"的兜底**。宁可少填一道题，也不拿猜出来的切分去填整页。

## 文档

| 文件 | 讲什么 |
| --- | --- |
| `docs/算法完善说明.md` | 各条算法的「原状 → 问题 → 做法 → 判据与阈值出处 → 验证」，末尾有阈值总表与「没验到的」 |
| `docs/reference/9仓库算法对照.md` | 九个开源实现各自怎么取答案，我们采纳了什么、否决了什么、为什么 |
| `docs/接线指南.md` | **已接线实况**（桥 `unipus_helper/algo_bridge.py`、8 个点、语义陷阱、4 条验收命令）+ 计划接线的代码片段与回退方案 |

## 验证状态（本机实测，2026-12-08）

| 门禁 | 命令 | 结果 |
| --- | --- | --- |
| 单测 | `python run_tests.py` | **410 条 / 14 文件 / 0 失败 0 错误 0 跳过**，0.15 秒 |
| 协议与节流 | `python -m unittest tests.test_protocol tests.test_submit_ack tests.test_submit_pacer` | **62 条 OK**（密文回环、回包三态、间隔与熔断） |
| 视频打点 | `python -m unittest tests.test_videotag` | **35 条 OK**（覆盖全片、点距 1–3、越界/乱序/空帧一律拒） |
| 端到端自检 | `python selftest.py` | **7 段全绿**，exit 0 |
| AES 实现 | `aes_ecb.self_check()` | FIPS-197 向量 `69c4e0d8…` 与全零向量 `66e94bd4…` 均通过 |
| 上游 pytest | `pytest tests`（`_refs/YSJohnson-UnipusAI-Helper`） | **未跑**：本机没装 pytest；改用 `python -m unittest` 跑点名文件 |
| 接线验收 | `python -m unittest tests.test_algo_bridge_wiring`（`_refs/YSJohnson-UnipusAI-Helper`） | **21 条全绿**（假 selenium 起主程序，8 个替换点桥开 / 桥关各钉一遍） |
| answer_api 既有测试 | `python -m unittest tests.test_answer_api_ci`（同上目录） | **8 条 OK**（装了 pycryptodome 后不再 skip；没装时 skip=4） |
| 上游全部测试模块 | 逐个 `python -m unittest tests.test_xxx`（17 个模块，同上目录） | **353 条 OK**（320 条上游既有 + 21 条接线 + 12 条视频速通） |
| 打包自检（源码） | `python UnipusAI_Helper.py --selftest`（同上目录） | **7/7 通过**；`--selftest --no-algo` 也是 **7/7**（降级路径） |
| 打包自检（冻结包） | `scripts\build_exe.ps1`（收尾自动跑 `dist\UnipusAI-Helper\UnipusAI-Helper.exe --selftest`） | **7/7 通过**，状态行 `算法层已接入（打包内置，v1.0.0）`；`--selftest --no-algo` 也 **7/7**；exe **15,808,608 字节**、目录 **228.9 MB** |

## 与上游的关系

| 上游里的一坨 | 这里对应的入口 |
| --- | --- |
| `unipus_helper/answer_api.py`（1086 行：JWT/解密/游标） | `official.py` |
| `UnipusAI_Helper.py:13192 _answer_api_align`（按游标+小题数猜） | `official.align_page`（双因子打分 + 形状否决） |
| `UnipusAI_Helper.py:12908 _reorder_sorting_by_transcript` | `listening.order_by_transcript` |
| `UnipusAI_Helper.py:12934 _keyword_positions` | `listening.anchor` |
| `unipus_helper/accuracy_control.py`（848 行：随机抽错 + 扰动） | `accuracy.plan_wrong` + `accuracy.mutate` |
| `_answer_chunked_fill` + `_parse_numbered_map` | `answer_parsing.parse_numbered_letters` |
| 各题型 `_parse_*`（散在 Executor 里，无单测） | `answer_parsing.*` 一整族 |

逐条替换方式、以及"本机跑的是 PyInstaller 打包版、改了源码要重打包"的说明见
`docs/接线指南.md`。

## 许可与用途

上游是 AGPL-3.0，本目录是其派生整理（沿用 AGPL-3.0）。算法只处理"自己账号下的作业数据"，
不绕过任何鉴权、不伪造身份、不破解付费内容：`official.py` 的 JWT 只是把**本人浏览器里已有的
`jwt` cookie** 换成同格式的短票据，用来读自己本来就能在网页上看到的答案记录。
