# U校园助手

> 把刷课算法拆成能测的纯函数包

![platform](https://img.shields.io/badge/platform-Web-2563eb) ![platform](https://img.shields.io/badge/platform-Windows-0ea5e9) ![stack](https://img.shields.io/badge/stack-Python-94a3b8) ![stack](https://img.shields.io/badge/stack-PySide6-94a3b8) ![stack](https://img.shields.io/badge/stack-Selenium-94a3b8) ![stack](https://img.shields.io/badge/stack-PyInstaller-94a3b8)

![U校园助手](docs/screenshots/01.png)

## 简介

U 校园助手在上游 UnipusAI-Helper 的基础上重写算法层：把散在主程序里的取答案、对答案、排顺序、算时长、控正确率收敛成十二个纯函数模块，补上官方答案接口、提交回读、题库检索、听力排序与课时调度，再接回原程序。成品是免安装的 exe，登录后扫描单元、勾选任务就能跑，算法层缺席时自动退回上游逻辑并如实显示状态。 出包后每项都报完成度与剩余时间，提交间隔会随平台反应自动收窄或回退。

**要点**

- 协议层登录：SSO 直连拿 Cookie 灌进浏览器，遇验证码自动回退表单，未登录中途不弹窗
- 限流指数退避、可自愈：连续两次限流不再永久停手（修「会跳过题」）
- 窗口先出、浏览器后台连：连不上也不影响界面（实测 1.6–2.1 秒出窗）
- 无头模式：不用打开浏览器窗口也能跑（冻结包实测），档案与 cookie 可跨次复用
- 界面改版：左侧边栏三页 + 关于页项目地址卡（复制地址 / 在浏览器打开）
- 两条环境坑已修：驱动缓存锁进程序目录会让 Edge 起不来；Git-Bash 的 /tmp 不再当 profile 目录
- 协议层闸门：占位符不再当锁，先把平台进度读上来再开工（修 0/169）
- 内置 Python 运行时，Windows x64 解压即用，不用另装环境
- AI 接口留空也能跑：客观题走官方答案，主观题跳过不硬凑
- AES-128-ECB 用纯标准库实现，FIPS-197 向量对照通过
- 算法层 18 模块、436 条单测全绿，另含协议客户端、提交节流、完成度估算、视频打点与录音链；缺席即退回上游逻辑

## 功能（共 40 项）

### 安装与启动（3）

- **免安装启动** — 双击 exe 就能用，旁边的依赖目录必须一起保留；首次启动会拉起 Edge 打开登录页，随后进主界面。
- **运行库与 FFmpeg 提示** — 缺 VC++ 运行库会提示装 2015 至 2022 的 x64 版；听力转写需要 FFmpeg，没装会问要不要自动下载。
- **命令行自检** — 带自检参数会跑密码学、取答案、对齐、决策、回读、正确率与调度七段；加降级参数可验证退回上游那条路。

### 运行模式（1）

- **无头运行模式** — 设置 automation_mode 或环境变量 UNIPUS_HEADLESS=1 就不开浏览器窗口跑（冻结包实测认这个开关）；UNIPUS_PROFILE_DIR 复用固定档案保留登录态；scripts/export_cookies.py 从运行中的 Edge 走 CDP 导 cookie，启动时 Network.setCookie 注入；登录失败不再静默——无表单、主页 25 秒未就绪、被弹回 SSO 各有提示。

### 登录与配置（7）

- **账号登录** — 配置页可以填账号密码，也可以在 Edge 里手动登录后由程序接管会话，两种方式都不需要装额外浏览器插件。
- **模型配置可留空** — 接口地址、密钥与模型名三项都能留空：留空时只走官方答案接口做客观题，主观题直接跳过，不会空转报错。
- **扫描与任务勾选** — 可以扫描全部单元或只扫当前单元，列出可执行任务，勾选后点开始处理；也能只处理指定第几页。
- **界面改版与项目地址** — 主界面改成左侧边栏三页（课程任务 / 运行日志 / 关于），Ctrl+1..4 切页；关于页新增项目地址卡，能一键复制或在浏览器打开本仓库。
- **协议层登录（3.9.24）** — 先直连 sso.unipus.cn 协议拿 Cookie 再灌进浏览器，遇验证码/风控自动回退表单登录；login_mode 可选 auto / protocol / browser；未登录中途走协议回灌，不弹可见窗口。
- **课程目录协议化（3.9.26）** — 课程目录改协议层读取：账号信息 → 课程列表 → 学习策略 → 课程结构 → 各单元学习记录，纯协议拼出与浏览器扫描同构的任务树（已完成/进行中/未开始、必修、计分、分数、分节路径），不用先打开目录页逐单元点；任一接口失败 / 未登录 / 多门课认不出当前课程 / 没有 requests，自动回退浏览器扫描，老路径不变
- **登录态自动恢复（3.9.27）** — 任务开始前与任务失败后检查登录态（401/403、被跳回 sso.unipus.cn、登录失效文案）；失效时用账号密码走协议层重登并回灌浏览器 Cookie，一轮最多重登 3 次、指数退避 2s→30s；auto_relogin 可关，遇验证码退回手动登录。

### 自动化（7）

- **失败重试、多章节并行与多账号（3.9.27）** — auto_retry（0~3，默认 1）让失败任务自动重试；协议目录按 parallel_units（1~8，默认 4）分组并发拉取各单元学习记录，结果保序、单章失败不影响整棵树；accounts 列表 + active_account / --account / UNIPUS_ACCOUNT 可切多个账号。
- **重试/跳过策略重构（3.9.28）** — 手机端任务自动跳过（正文命中手机端提示即记为「手机端任务」，不计入未完成、不重试）；限流重试次数与总等待预算可配（rate_limit_retries 默认 5、rate_limit_budget 默认 1800s），冷却结束自动重提；主循环后按 sweep_rounds（默认 1）再跑一轮收尾重试，把剩下的失败/待确认任务补完。
- **多账号管理 · 章节并行 · 配置即时生效（3.9.29）** — 主窗口「账号」栏一键切换账号（自动重新登录并重扫目录），多账号时多一颗「逐个账号处理」按钮；章节并行 1–4 道（parallel_lanes），每道各自一个浏览器只处理分到自己章节的任务并各自显示进度；配置保存即时生效无需重启；配置窗口补上并行 / 重试相关字段；打包版隐藏命令行黑框。
- **河工大AI 通道：学校统一账号登录（3.9.30）** — AI 通道新增「河工大AI（学号 + 密码）」，走 CAS 协议登录 auth.haut.edu.cn，无需 API Key；自动拿 console / web 双票并支持过期续票，OpenAI 兼容层直接复用全部现有问答链路；配置窗口加入通道下拉与学号 / 密码 / 应用编号字段，保存按通道分开校验。
- **识图兜底与下拉选项修复（3.9.31）** — AI 无答案的题先重问再自动截图交识图模型兜底（vision_fallback 可关）；下拉选项改为轮询读取可见候选、空则 ESC 后重试一次，序号越界给明确日志。
- **无头运行与登录态复用** — UNIPUS_HEADLESS=1（或配置 automation_mode=headless）就不开浏览器窗口跑；UNIPUS_PROFILE_DIR 复用档案保留登录态，scripts/export_cookies.py 走 CDP 从运行中的 Edge 导 cookie，启动时注入。登录失败不再静默：没有登录表单、主页超时、被弹回 SSO 三种情况各自给一句能照做的提示。
- **无人值守多轮续跑** — --auto=all --auto-rounds=N：扫到未完成任务就开跑，跑完一轮重新扫描接力。本轮 0 新增、没有待处理或到轮数上限就停，原因原话进日志。实测一门课 122 项：第 1 轮 35 分钟完成 33 项（27%），续跑只选剩下 89 项，视频转写缓存命中不重复识别。

### 官方答案接口（3）

- **自签令牌取答案** — 自己签令牌调官方答案接口，用对称解密还原返回的密文，再按题号与题型双因子对齐到每一道题上。
- **按页对齐** — 答案按页返回，可以只取某一页；页码错位时不会把第二页的答案贴到第一页，缺的页如实留空。
- **答案缓存** — 取到的答案按课程与章节缓存成本地文件，重跑时优先读缓存，接口失败也不会把已有答案覆盖掉。

### 题库与检索（3）

- **本地题库检索** — 把识别出来的题干清洗成参考文本，用三因子检索匹配历史题目，同一道题可以在别的单元里复用答案。
- **文本归一化** — 统一全半角、去掉多余空白，再做切词与相似度计算，把选项符号这类排版差异抹平之后再比对。
- **多种答案解析器** — 覆盖选择、多选、填空、排序、匹配、听力等二十多种答案文本格式，解析不出来就回空，绝不猜一个。

### 提交回读（2）

- **提交即判分** — 把答案提交上去再读回判题结果，用对错标记反推哪些题对、哪些错，一次提交能解出多道题的答案。
- **按内容匹配选项** — 乱序题按选项内容而不是字母定位，先用内容找到正确项，再回填到当前顺序里对应的字母上。

### 视频与录音（1）

- **视频速通（默认关）** — config.json 里 video_seek_mode 打开后，软件在播放器里按 1 秒/120ms 顶着 currentTime 走，182 秒的视频约 22 秒过完；打点帧由播放器自己发出（实测 11 帧盖满 182 秒），软件不伪造、也不直连 socket（会被拒），任何异常立刻回落实时播放。

### 效率与节流（3）

- **完成度与剩余时间** — 每处理完一项就报一行「完成度 37/169（21.9%），失败/中断 2 项，按最近每项 24 秒估，还需约 52 分 48 秒」。平台已完成算完成、出错不算；剩余时间只取最近十项的耗时，一项没跑完或全都不到 1 秒就只说完成度、不给剩余时间。
- **自适应节流** — 连续 5 次提交被平台正常接收后，底座间隔自动收窄 20%（30 秒 → 24 秒，下限 12 秒）；任何一次 600001/600002 限流立刻清零并回到原间隔。收窄绝不比原间隔更慢，日志里写明「已收窄」。
- **提交节流线性退避、跨重启续接（3.9.25）** — 600001 从 95s 起、600002 从 230s 起，连续限流线性加档（+30s/次，封顶 600s）；冷却状态落盘跨重启续接；提交回执 code:0 无论按钮是否消失都立即报 ok 清零计数；冷却期内不再判失败/跳过题，到点自动重提。

### 正确率与调度（3）

- **目标正确率** — 默认八成，按题型挑哪几题故意错、怎么错得像人；多选题不会被挑成半对，避免出现异常答卷。
- **课时分配** — 把总时长按小节分配到各段，先保底再按最大余数补齐，抖动总量保持不变，不让进度条出现怪数。
- **五级决策编排** — 官方接口、题库、提交回读、模型、兜底五级依次尝试，前一级没结果才走下一级，每级都留下判据。

### 听力与阅读（2）

- **听力转写排序** — 把音频转写后按字幕时间轴重排选项，用两档证据锚定，没命中就标记未命中，而不是硬排一个顺序。
- **阅读填空选词** — 在候选词里按中文按字二元重合度挑最贴的一个，配合词形还原处理时态与单复数，选不出就留空。

### 桥接与降级（3）

- **上游桥接** — 用鸭子类型的适配层把上游的题目结构翻译成本层结构，上游十多个模块不用改一行就能调用算法层。
- **缺席自动降级** — 算法层不在或加载失败时自动退回上游逻辑，状态栏会写明算法层已接入还是未接入，不假装跑通了。
- **接线验收** — 四条验收命令覆盖桥接、答案接口、上游回归与打包自检，接线改坏了会先在测试里红，不会等到线上。

### 交付与合规（2）

- **源码与打包** — 仓库里有算法层源码、测试与两份打包脚本，能重出程序包与源码包；文档写清替换点与回退方法。
- **开源合规** — 上游与参考实现多是 AGPL 一类的开源项目，二次分发要保留来源与许可说明，方便别人接着改。

## 截图

<details>
<summary>展开全部 4 张</summary>

![截图 2](docs/screenshots/02.png)

![截图 3](docs/screenshots/03.png)

![截图 4](docs/screenshots/04.png)

</details>

## 技术栈

`Python` `PySide6` `Selenium` `PyInstaller`

## 直接下载

本仓库自带可运行成品：

```
https://github.com/XxxGBRCxxX/unipus-helper/raw/main/versions/UnipusAI-Helper-3.9.31-algo-win64.zip
```

[点此直接下载](https://github.com/XxxGBRCxxX/unipus-helper/raw/main/versions/UnipusAI-Helper-3.9.31-algo-win64.zip)（104,588,349 字节 / 99.7 MB）—— 也可以到仓库 dist/ 目录自己取。

```
SHA256  f14a7271bdf979e10dcde3aac60429276fe6768bcdc5e898fed5715a782e3fed
```

更新于 2026-12-28（文件在仓库里最后一次变化的时间）。

打不开 GitHub 时把下载地址套一层镜像：`https://gh-proxy.com/` + 原地址（服务器直出）。

解压后运行 UnipusAI-Helper.exe；保持上游开源项目许可证约定（AGPL-3.0）。

## 更新日志

### 3.9.31（2026-12-28）

- 识图截图兜底（vision_fallback，默认开）：先让 AI 重问一遍仍无答案的题，把题目区域截图交给识图模型看题补答，识别出的答案按题号 + 题型对齐回填；配置窗口「识图模式」下新增「截图兜底」开关
- 新增 AISolver 的 _question_screenshot / _extract_answer_for_question / _repair_questions / _vision_fallback_questions：二次修正后仍有失败题才滑到兜底，避免每题都截图烧额度
- 下拉选择修复：点击触发器失败时回退 JS click 并在 finally 里 ESC 清场；打开后 2.5 秒内轮询可见候选项（过滤隐藏与占位符），为空则 ESC 后重点一次；按序号选项时用可见选项下标，越界日志写清菜单实际项数
- 解析/作答时遇到缺选项的题，先探测下拉前 3 个可见候选项回填 banked_options，再交给 AI 判定
- 新增 tests/test_vision_fallback_3931.py 14 条；主程序 501 条 + 算法层 454 条测试通过；冻结包自检 9/9 双向（修好 scripts/build_exe.ps1 算法目录优先级与自检正则）

### 3.9.30（2026-12-28）

- 新增河工大AI 通道（ai_vendor = "haut"）：用学校统一身份（学号 + 密码）走 CAS 协议登录 auth.haut.edu.cn，自动拿 console / web 双票，不需要填 API Key；对话接口走 chat.haut.edu.cn 的 SSE，OpenAI 兼容层自动把 messages 拼成单段 query、把回答折回 choices[0].message.content
- 客户端类 unipus_helper/haut_ai.py（纯标准库、不引第三方包）：cas_login / refresh_with_console / refresh_with_cookie / build_query / parse_sse / HautAIClient（chat、401 自动续票一次） / HautOpenAIAdapter（refresh_credentials、chat.completions.create）；真账号实测登录 0.8 秒、对话 4 秒出答案
- Config 新增 ai_vendor / haut_username / haut_password / haut_app_code；ai_configured、_make_ai_client、OpenAICompatibleClient、VideoHandler、AISolver.apply_config 全部按通道分流；从旧配置读入时缺 ai_vendor 一律按 openai
- 配置窗口新增「AI 通道」下拉（openai / haut）与河工大AI 学号 / 密码 / 应用编号三个字段（密码掩码输入）；保存校验按通道分开：haut 只查学号 + 密码，openai 仍是 api_key / base_url / model 三缺一
- 新增 tests/test_haut_ai.py 16 条（密码编码、回调地址、CAS 登录成功 / 密码错 / 验证码 / 票据落点、SSE 解析、对话、401 续票、适配器、Config 接线）；主程序 487 条 + 算法层 454 条测试通过；冻结包自检 9/9

### 3.9.29（2026-12-28）

- 多账号管理：工作台新增 switch_account(key)——写回 config.json 的 active_account → 用该账号走协议层重新登录 → 用它自己的浏览器目录起浏览器 → 重扫目录；主窗口「账号」栏显示全部账号与当前账号，点「切换」即可换人并自动重登重扫
- 「逐个账号处理」：账号多于 1 个时主窗口任务栏多一颗按钮——按顺序切账号 → 重新登录 → 重扫 → 自动勾选必修未完成 → 按并行道数跑完 → 全部结束后切回原账号
- 章节并行（新增 unipus_helper/lanes.py）：parallel_lanes（1–4，默认 1）大于 1 且选中任务跨多个章节时，按章节把任务分到各道（LPT 均衡），每条道独立浏览器 + 独立求解器、只处理分到的章节；主窗口「章节并行」面板逐道显示章节 / 状态 / 完成数
- 配置保存即时生效：配置窗口保存后调 WorkbenchController.apply_config() 重读 config.json，同步模型客户端、视频 / 答案接口、重试与并行设置，不用重启；配置窗口补上 parallel_lanes / parallel_units / auto_retry / rate_limit_retries / sweep_rounds 字段
- 主窗口隐藏命令行黑框：PyInstaller spec 改为 console=False；无控制台时 sys.stdout/stderr 自动接到 logs/console.log（--selftest 的输出也写在那里）
- 新增 tests/test_lanes.py 17 条（分道 / 选任务 / 登录工具 / 并行与顺序分流 / 快照字段）；主程序 471 条 + 算法层 454 条测试通过；冻结包自检 9/9 双向

### 3.9.28（2026-12-28）

- 重试/跳过策略重构（算法层新增 retry_policy.py，纯逻辑零依赖）：手机端任务自动跳过、限流自动重试可配置、收尾重试轮
- 手机端任务自动跳过：任务页正文命中「需在手机端完成」提示就记为「手机端任务」，不计入未完成、不重试、收尾轮也不再碰
- 限流自动重试：600001/600002 重提次数从写死 2 次改成 rate_limit_retries（0~20，默认 5），总等待预算 rate_limit_budget（默认 1800s，上限 7200s）；冷却结束自动点「返回修改」重提、预算用尽才留下未完成
- 收尾重试轮 sweep_rounds（0~3，默认 1）：主循环跑完再补跑一轮「失败 / 跳过无答案 / 待确认」任务，排除手机端、待上传、被前置锁住、未配 AI 的任务
- algo_bridge 新增六个桥接入口（detect_mobile_only / is_mobile_tab / collect_sweep_targets / make_rate_limit_budget / extend_wait_cap / summarize_retry_plan），算法层缺失时逐项安全回退
- 新增 algorithm/tests/test_retry_policy.py 与收尾轮用例；算法层 454 条 + 主程序 454 条测试通过；冻结包自检 9/9 双向

### 3.9.27（2026-12-26）

- 登录态自动检查与自动重登：任务开始前、任务失败后判定登录是否失效（401/403、被跳回 sso.unipus.cn、登录失效文案），用配置的账号密码走协议层重登并把 Cookie 灌回浏览器；一轮最多 3 次、指数退避 2s→30s，成功完成一项后清零
- 任务失败自动重试：auto_retry（0~3，默认 1）控制错误任务自动重试次数，重试前同样复查登录态，不把「登录掉了」当成题目失败
- 多章节并行读取：协议目录按 parallel_units（1~8，默认 4）分组并发拉取各单元学习记录，结果按原顺序归位、单章失败不影响整棵树
- 多账号：config.json 的 accounts 列表 + active_account、命令行 --account <key>、环境变量 UNIPUS_ACCOUNT 切换账号；老单账号配置自动兼容
- 新增 tests/test_accounts_session_parallel.py 30 条；全套 445 条测试通过；冻结包自检 7/7 双向

### 3.9.26（2026-12-25）

- 课程目录改协议层读取：账号信息 → 课程列表 → 学习策略 → 课程结构 → 各单元学习记录，纯协议拼出与浏览器扫描同构的任务树（已完成/进行中/未开始、必修、计分、分数、分节路径），不用先打开目录页逐单元点
- 目录行名字两端和中间多余空白压成单空格，与页面侧 clean() 同口径，按名字定位任务行不会找不到
- 任一接口失败 / 未登录 / 多门课认不出当前课程 / 没有 requests，自动回退浏览器扫描，老路径不变
- 新增 tests/test_protocol_catalog.py 34 条（不联网）；全套 417 条测试通过；冻结包自检 7/7 双向

### 3.9.25（2026-12-25）

- 修限流干等 454s：提交回执 code:0 不再要求「提交按钮已消失」才认成功，按钮还在时也立即给节流器报 ok，连续限流计数不再虚高
- 退避从指数翻倍改为线性加档：基线 600001→95s、600002→230s，+30s/次，封顶 600s（原 1800s）
- 重提点击后不再被旧的 rateLimited=true 再等一轮冷却/连点第二次；点击没触发请求时自动清掉冷却立即重试
- 节流状态落盘 %LOCALAPPDATA%\UnipusAI-Helper\pacer_state.json（UNIPUS_PACER_STATE 可改），重启后认得上次冷却；dry-run 不落盘
- pytest 821 passed / 267 subtests；冻结包自检 7/7 双向

### 3.9.24（2026-12-19）

- 登录改协议层：SSO 直连接口换 .unipus.cn Cookie 后灌进浏览器，login_mode=auto/protocol/browser，遇图形验证码自动回退浏览器表单
- 修复会跳过题：提交节流器不再把连续两次限流永久判死，改为可自愈指数退避（600001→95s、600002→230s，封顶 1800s）
- 限流冷却期内等待上限顺延并在到点后自动点「返回修改」再重提（最多 2 次），不再超时判未完成；提交按钮延迟渲染重试 3 次
- 配置界面新增「登录方式」；pytest 875 passed、274 subtests；冻结包自检 7/7 双向

## 快速开始

**这是什么**

本仓库是 **算法层 + 接线补丁 + 逆向分析笔记**，不是完整客户端；可执行主体是在上游 `UnipusAI-Helper` 基础上接入本算法层后打包的 exe。

**跑算法层自测**

```
cd algorithm
python run_tests.py
```

**接线**

把 `algorithm/` 接入上游的方法见 `algorithm/docs/接线指南.md`；`_analysis/mod/` 是对上游模块的逐文件剖析。

**说明**

上游源码不在本仓库（尊重原作者），请先取得上游 3.9.18 版本再按指南接线。

## 参考项目

本项目在设计与实现过程中参考了以下开源项目与技术资料：

- [UnipusAI-Helper](https://github.com/YSJohnson/UnipusAI-Helper) — 上游项目，基于提交 58c48a2
- [优学院内容与答案接口](https://ucontent.unipus.cn)
- [优学院统一登录](https://sso.unipus.cn)
- [优学院测验页接口](https://uexercise.unipus.cn)
- [SSmJaE/UnipusHelper](https://github.com/SSmJaE/UnipusHelper) — U 校园课程与作业列表实现参考

感谢原作者的公开工作。

## 引用的资源与接口

- [NealJun/unipus：解密管道与题型键映射的原始出处](https://github.com/NealJun/unipus)
- [startwish/Uer：被动拦截与表单赋值思路](https://github.com/startwish/Uer)
- [DMCSWCG/UnipusGetAnswer：自签令牌可行性旁证](https://github.com/DMCSWCG/UnipusGetAnswer)
- [Duster-Cule/UnipusHelperPro：提交体与题型基类形态](https://github.com/Duster-Cule/UnipusHelperPro)
- [Infinite-Unexpired-Love/Uschool-Brush-up-on-classes：参考文本与识别规则](https://github.com/Infinite-Unexpired-Love/Uschool-Brush-up-on-classes)
- [CXRunfree/AutoUnipus：提交回读当判题器的思想](https://github.com/CXRunfree/AutoUnipus)
- [z5882852/unipus-tool：解密实现旁证与登录接口形态](https://github.com/z5882852/unipus-tool)
- [uxudjs/UnipusAIAutoPlayer：按总时长摊的想法（否决平均分）](https://github.com/uxudjs/UnipusAIAutoPlayer)
- [dummerchen/Ucampus：考试页与练习页两类数据源](https://github.com/dummerchen/Ucampus)

## 关于 Vibe Coding

算法层几乎全由 Vibe Coding 推出来：先让模型读九个参考仓库的答案解密与提交逻辑，再逐条落成纯函数加单测，每条阈值都标出处。

> 本项目的开发方式属于 Vibe Coding：由人确定方向、结构与验收标准，AI 承担大量具体编码与排查，人负责逐项核对、跑通、改口径。代码按"能跑通、说得清"的标准交付，不假装是流水线工程。

## 现状与已知不足

v3.9.31：AI 无答案题先重问再截图交识图模型兜底（vision_fallback），下拉选项轮询读取与越界修复；单测 454 passed（算法层）/ 501 passed（主程序）；冻结包自检 9/9 双向。

## 交流

QQ 群：**1131347924**

<img src="assets/qq-group.png" width="240" alt="QQ 群二维码">

## 声明

- 本项目为个人学习与自用工具，代码仅供交流参考，请自行评估在你所在环境中的合规性。
- 仓库内不含任何真实账号、密钥、题库或他人隐私数据；示例配置中的凭据均为占位符。
- 与项目无关的第三方平台、商标、接口归各自所有者。


<!-- kit:limits:begin -->

## 已知限制

- 本仓库只有算法层与接线补丁，不含上游客户端，需要先取得上游对应版本。
- 上游升级后接口可能变化，需要按 `_analysis/` 重新对接。
- 答案以平台回包为准，算法层只负责选出最优项，不保证 100% 正确。

<!-- kit:limits:end -->

<!-- kit:footer -->

---

## 许可证

本仓库以 **MIT** 许可发布，见 [LICENSE](LICENSE)。转载、二次开发请保留版权声明。

## 反馈

- 问题与建议：本仓库 Issues
- 交流群：QQ 群 **1131347924**（[一键加群](https://qm.qq.com/q/6AIIn87Luo)）