# U校园助手

> 把刷课算法拆成能测的纯函数包

![platform](https://img.shields.io/badge/platform-Web-2563eb) ![platform](https://img.shields.io/badge/platform-Windows-0ea5e9) ![stack](https://img.shields.io/badge/stack-Python-94a3b8) ![stack](https://img.shields.io/badge/stack-PySide6-94a3b8) ![stack](https://img.shields.io/badge/stack-Selenium-94a3b8) ![stack](https://img.shields.io/badge/stack-PyInstaller-94a3b8)

![U校园助手](docs/screenshots/01.png)

## 简介

U 校园助手在上游 UnipusAI-Helper 的基础上重写算法层：把散在主程序里的取答案、对答案、排顺序、算时长、控正确率收敛成十二个纯函数模块，补上官方答案接口、提交回读、题库检索、听力排序与课时调度，再接回原程序。成品是免安装的 exe，登录后扫描单元、勾选任务就能跑，算法层缺席时自动退回上游逻辑并如实显示状态。

**要点**

- 窗口先出、浏览器后台连：连不上也不影响界面（实测 1.6–2.1 秒出窗）
- 协议层闸门：占位符不再当锁，先把平台进度读上来再开工（修 0/169）
- 算法层 18 模块约 7700 行、410 条单测全绿，另含协议客户端、提交节流与视频打点；缺席即退回上游逻辑
- 内置 Python 运行时，Windows x64 解压即用，不用另装环境
- AI 接口留空也能跑：客观题走官方答案，主观题跳过不硬凑
- AES-128-ECB 用纯标准库实现，FIPS-197 向量对照通过

## 功能（共 24 项）

### 安装与启动（3）

- **免安装启动** — 双击 exe 就能用，旁边的依赖目录必须一起保留；首次启动会拉起 Edge 打开登录页，随后进主界面。
- **运行库与 FFmpeg 提示** — 缺 VC++ 运行库会提示装 2015 至 2022 的 x64 版；听力转写需要 FFmpeg，没装会问要不要自动下载。
- **命令行自检** — 带自检参数会跑密码学、取答案、对齐、决策、回读、正确率与调度七段；加降级参数可验证退回上游那条路。

### 登录与配置（3）

- **账号登录** — 配置页可以填账号密码，也可以在 Edge 里手动登录后由程序接管会话，两种方式都不需要装额外浏览器插件。
- **模型配置可留空** — 接口地址、密钥与模型名三项都能留空：留空时只走官方答案接口做客观题，主观题直接跳过，不会空转报错。
- **扫描与任务勾选** — 可以扫描全部单元或只扫当前单元，列出可执行任务，勾选后点开始处理；也能只处理指定第几页。

- **视频速通（可选）** — 打开配置项后不再实时播放，而是把播放器的 `currentTime` 按 1 秒一节顶到片尾，让平台自己的打点照常上报；任何异常自动回退实时播放。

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
https://github.com/XxxGBRCxxX/unipus-helper/raw/main/dist/UnipusAI-Helper-3.9.18-algo-win64.zip
```

[点此直接下载](https://github.com/XxxGBRCxxX/unipus-helper/raw/main/dist/UnipusAI-Helper-3.9.18-algo-win64.zip)（103,300,326 字节 / 98.5 MB）—— 也可以到仓库 dist/ 目录自己取。

```
SHA256  ba557726fde714ce748f8b4196b177c2f7c2d981f8f45a058aafa3a9c9583246
```

更新于 2026-12-12（文件在仓库里最后一次变化的时间）。

打不开 GitHub 时把下载地址套一层镜像：`https://gh-proxy.com/` + 原地址（服务器直出）。

解压后双击 UnipusAI-Helper.exe；算法层与界面同包，首次运行按提示填模型 Key。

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

算法层与打包可用：378 条单测、7 段端到端自检与冻结包自检全绿；协议层（内容解密/答案接口/提交端点与限流码）已整理成 `docs/协议文档/13-U校园.md`。启动顺序已改成「先出界面、后连浏览器」——以前是先把 Edge 连好才建窗口，Edge 报 tab crashed 要重试、或 Selenium 要联网下 driver 时窗口就永远不出现（这就是「配置填完了主界面不出来」的真因）；现在实测窗口 1.6–2.1 秒出现，浏览器在后台连，连不上只在状态栏写「需要检查」+ 原因，点「重启浏览器」重试即可。不足是主观题仍靠跳过、听力依赖 FFmpeg；真账号跑完一个单元已经验过（Unit 6，49 个任务）：`newExploration/submit` 9 次提交里 7 次 `code:0` 真入库、2 次被 `600002` 限流；实测答案提交间隔 17~23 秒、读接口 16 次/50 秒就开始 600001。2026-12-12 新抓到的**成功回包**已经冻进 `submit_ack.progress()` 与 13 条真回包单测，协议层现在靠 `code==0` 判成功，不再靠「按钮消失」。

## 交流

QQ 群：**1131347924**

<img src="assets/qq-group.png" width="240" alt="QQ 群二维码">

## 声明

- 本项目为个人学习与自用工具，代码仅供交流参考，请自行评估在你所在环境中的合规性。
- 仓库内不含任何真实账号、密钥、题库或他人隐私数据；示例配置中的凭据均为占位符。
- 与项目无关的第三方平台、商标、接口归各自所有者。
