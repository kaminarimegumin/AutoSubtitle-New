# AutoSubtitle GUI 功能规格（v1）

> 读者：接手写界面的开发者。你不需要懂打轴算法，只要按第 3 节的功能项、第 6 节的接口契约、第 7 节的交互约束接线。
> 本文所有默认值都是从当前源码读出来的，不是估计值。源码目录：`C:\Users\神成惠\WorkBuddy\2026-11-06-05-25-48\_autosubtitle_src`。
> 交付目标：一个能替代命令行的 Windows 桌面程序，覆盖「打轴 → 文字层 → 翻译 → 样式 → 出片」全链路，并且每一步都能单独重跑。

---

## 0. 三十秒理解这个程序

AutoSubtitle 处理的是「**画面里已经烧录了日文字幕**」的短视频：

1. 它不解码语音，而是逐帧看画面，找出字幕出现/消失的切点 → 生成时间轴。
2. 它顺手抄下原字幕的**颜色**（彩色字心 + 黑内边 + 白外边三层）。
3. 二期加了四层能力：OCR 读出日语原文、whisper 做声音校验、DeepSeek 日译中、按原片字体做样式匹配。

一次完整处理会产出 5 个文件，命名链固定（详见第 5 节）：

```
视频.mp4
  └─ 视频.master.ass                                打轴母版，一行一句，带原文与颜色
      └─ 视频.zh-CN.draft.master.ass                中文草稿母版（API 翻译）
          └─ 视频.zh-CN.draft.master.m5.styled.master.ass    字体/字号已匹配
              └─ 视频.zh-CN.draft.master.m5.styled.ass       成品（边框层已展开）
                  └─ 预览.mp4                                烧录结果，用来验收
```

**界面要解决的核心问题不是"点一下出片"，而是把这条链变成可分段重跑、可在中途人工复核的流水线。** 翻译那一步必须人工看一遍，所以界面不能是"一键跑完就结束"。

### 0.1 已确认的产品决策（2026-11-07，转交开发前定稿）

> **本节的效力高于后文各功能项**：若 3～9 节与本节冲突，一律以本节为准。

| # | 决策 | 结论 | 对实现的要求 |
|---|---|---|---|
| 1 | 是否做批量队列 | **第一批不做完整队列，但架构必须预留** | 内部状态一律走「项目列表」模型（长度恒为 1 的单元素列表），不要把当前视频、输出路径、`args`、产物状态写成模块级全局单例；第三批展开 A2 队列时只扩 UI，不重写数据模型、状态机、命名链与进度回调。详见 3.2 A2、4.2 |
| 2 | 翻译标题/标签默认 | **默认开，并与 C5「独立非对白事件」联动** | E6 默认勾选；C5 关闭时 E6 自动禁用并置为关，避免翻出没有对应 ASS 事件的译文；`--ocr-zoom` 开启时（独立事件 11 → 2 行）要提示。详见 3.6 E6 |
| 3 | 旧前端三件套 | **只恢复样式表编辑器**；颜色配置 / 选图取色不恢复 | H5 范围缩为一项；必须带显眼警告 + 改动前备份 `config/parako_vertical.txt`。详见 3.9 H5 |

**口径校准（避免开发者数参数时对不上）**：`cli.py` 是 **21 个** `add_argument`；「翻译 / 样式匹配 / 后嵌入」三段工具链另有 10 + 7 + 4 = **21 个**，合计 42 个。本文出现「CLI 参数」一律指前 21 个；不要再写成 26 个。

**默认值差异是有意的**：CLI 的 `--profile` 默认 `flag`，GUI 定的是默认 `parako_vertical`（当前用户主用）。**不要与 CLI 默认值对齐**，也不要把 GUI 的默认值当成笔误「修正」。

**后端排期**：第 8 节的 5 个待补接口里，`<output>.ocr.json` 侧车（阻塞 F 组）与 `burner.py`（阻塞 G2）是硬阻塞，先补；`env_check.py` / `options.py` / 打包路径解析可与第一批界面并行。

---

## 1. 现有前端盘点

### 1.1 旧 exe 前端（`GUI.py` 478 行 + `GUI_style.ui` 413 行）

这是第一期交付的界面，形态是「一个表单 + 一对编辑面板」，点「开始打轴」后**关闭窗口**，由调用方继续跑：

| 区域 | 控件 | 作用 | 今天还成立吗 |
|---|---|---|---|
| 路径 | `VideoPathEdit` + 浏览 | 选视频，校验扩展名（webm/mp4/mov/flv/mkv/m4v） | 保留 |
| 路径 | `SubtitleSavePathEdit` + 浏览 | 输出 ass，覆盖前确认 | 保留 |
| 主参数 | `videoTypeList`（6 项） | 视频类型 → 直接对应第一期的 6 套 INI 流程 | 已被 `profiles/*.json` 取代 |
| 主参数 | `FlagOPcomboBox`（4 项） | OP 类型，仅 Flag 酱启用 | 保留（仅 flag profile 有意义） |
| 样式 | `styleTypeList` + `styleSheetEdit` | 读 `config/*.txt` 的 `[V4+ Styles]` 段，可改、可存、可重置 | **已失效**：二期样式由 `#1/#2` 分层 + 后嵌入生成，手改会破坏层数 |
| 配置 | `configTypeList` + `configSheetEdit` | 编辑 `config/*_config.ini`（HSV 阈值） | 仅调色时有用，属专家功能 |
| 工具 | `ColorPathEdit` + `getcsv()` | 选图取色，输出 CSV | 属专家功能 |
| 默认值 | `defaultVideoTypeGroup` / `debug_subtitle` | 写 `config.ini` | 被 profile 默认值取代 |

**结论**：这套界面是「单文件打轴 + 手改 ini」时代的产物，只覆盖链路 1/5 步，且用「关窗传返回值」的方式交付结果，无法显示进度、无法取消、无法重跑。**不要在此基础上改，重写。**

### 1.2 新 exe 前端（`gui_app.py` 269 行，当前 `AutoSubtitle_新版` 里的就是这个）

| 控件 | 类型 | 行为 |
|---|---|---|
| 输入视频 | 单行文本 + 浏览 | 只过滤 7 种扩展名 |
| 输出 ASS | 单行文本 + 浏览 | 输入变化时自动填同目录同名 `.ass` |
| 视频类型 | 下拉，7 项 | 显示 `key — display_name`，默认 `parako_vertical` |
| OP 类型 | 下拉，5 项 | 「自动识别」+ 4 种；仅 profile == `flag` 时可用 |
| 动态字幕带 ROI | 复选框 | 勾选 → `roi_mode='dynamic'` |
| OCR 日语文字层 | 复选框 | 主开关 |
| OCR 复核清单 | 复选框 | 依赖 OCR，未勾时禁用并强制取消勾选 |
| 独立标题/标签事件 | 复选框 | 同上 |
| OCR 字幕带 2× 放大 | 复选框 | 同上 |
| whisper.cpp 声音校验 | 复选框 | 独立 |
| 使用 PTS（VFR） | 复选框 | 独立 |
| 写入示范性字幕占位文本 | 复选框 | 独立 |
| 进度条 + 状态标签 | — | `progress(frac, msg)` 直接映射 |
| 开始打轴 / 取消 | 按钮 | `QThread` + `EngineWorker`，取消用 `threading.Event` |

**实际覆盖率**：`cli.py` 共 21 个参数，这个界面只接了 11 个（`profile / output / op / roi_mode / ocr / review / extra_events / ocr_zoom / asr / pts / debug_text`）。**翻译、样式匹配、后嵌入、烧录、批量、报告查看、环境自检、参数保存全部没有**，跑完只在状态栏显示「20 段 → 32 行」，用户还得自己开命令行做剩下四步。

**参数口径**：这里的 21 个只指 `cli.py`；三段工具链另有 21 个（10 / 7 / 4），合计 42 个。全称见 0.1。

### 1.3 差距表

| 能力 | CLI 有 | 新 GUI 有 | 本规格 |
|---|---|---|---|
| 打轴（7 种 profile） | 有 | 有 | 保留 |
| 动态字幕带 / PTS / 占位文本 / 缓存 | 有 | 4/5 | 补齐 5/5 |
| 只报切点不写文件（`--dry-run`） | 有 | 无 | B8 |
| OCR + 复核清单 + 独立事件 + 放大 + 帧数 | 有 | 4/5（缺帧数） | 补齐 |
| ASR 声音校验 + 报告 | 有 | 只有开关，不展示报告 | D2/D3 |
| DeepSeek 日译中（模型/档位/术语/行宽） | 有 | 无 | E 组 |
| 逐句译文复核 | 无（只有 JSON） | 无 | E10（只读表格） |
| 字体/字号匹配 | 有 | 无 | F 组 |
| 后嵌入（母版→成品） | 有 | 无 | G1 |
| 烧录预览 mp4 | 只有手敲 ffmpeg | 无 | G2/G3 |
| 批处理 | `--batch`（只打轴） | 无 | A2（全链路队列） |
| 环境自检 / 缺模型引导 | 无 | 无 | H1/H2 |
| 参数保存与预设 | 无 | 无 | A4 |

---

## 2. 设计原则（写界面时按这个判断取舍）

1. **一条主流水线，六个步骤**：选片 → 打轴 → 文字层 → 翻译 → 样式 → 出片。左侧导航就是这六步。
2. **每步都能单独重跑**，且重跑不破坏上游文件。用户 90% 的时间花在「翻译不满意，改一版再出片」，不是从零开始。
3. **默认值 = 已经过实片验证的组合**，不要自创。专家参数折叠进「高级」面板，默认不展开。
4. **不隐藏三件事**：这一步会联网（翻译）、会覆盖哪个文件、会花 API 费用。
5. **长任务绝不阻塞 UI**；取消必须真的停，且不留半成品文件。
6. **不做 Aegisub 替代品**：母版编辑只提供「用 Aegisub 打开」「打开所在目录」两个出口。
7. **产物只增不删**：每一步写新文件，不覆盖上一阶段（翻译例外，它有缓存复用规则，见 E7）。

---

## 3. 功能清单

优先级：**P0** = 不做就无法替代命令行；**P1** = 明显提升效率；**P2** = 锦上添花或旧前端遗产。

### 3.1 总表

| ID | 功能 | 优先级 | 后端入口 |
|---|---|---|---|
| A1 | 选择视频（含拖放） | P0 | `cli.run_one(video, args)` |
| A2 | 批量队列（全链路） | P1 | 循环 `run_one`，串行 |
| A3 | 输出目录与命名策略 | P0 | `args.output` |
| A4 | 参数预设保存/加载 | P1 | 自建 JSON |
| B1 | 视频类型（7 种 profile） | P0 | `args.profile` |
| B2 | OP 类型 | P0 | `args.op` |
| B3 | 字幕带定位 fixed/dynamic | P0 | `args.roi_mode` |
| B4 | 检测方法覆盖 | P2 | `args.method` |
| B5 | PTS / VFR | P1 | `args.pts` |
| B6 | 特征缓存 | P1 | `args.features_dir` |
| B7 | 占位文本（调试） | P1 | `args.debug_text` |
| B8 | 只报切点（试跑） | P1 | `args.dry_run` |
| B9 | 打轴结果摘要 | P0 | `run_one` 返回 dict |
| C1 | OCR 总开关 | P0 | `args.ocr` |
| C2 | 每段代表帧数 | P1 | `args.ocr_frames` |
| C3 | 字幕带 2× 放大 | P1 | `args.ocr_zoom` |
| C4 | 人工复核清单 | P0 | `args.review` |
| C5 | 独立非对白事件 | P0 | `args.extra_events` |
| C6 | 低置信清单查看 | P1 | `result['ocr']['low_conf_segments']` |
| C7 | OCR 文本归一化开关 | P2 | profile `ocr.normalize_text` |
| C8 | 原文/校正对照 | P2 | `result['ocr']['normalizations']` |
| D1 | ASR 声音校验开关 | P1 | `args.asr` |
| D2 | ASR 摘要卡片 | P1 | `result['asr']` |
| D3 | ASR 报告打开 | P2 | `result['asr_report']` |
| E1 | 触发翻译 | P0 | `MasterTranslator.run()` |
| E2 | 模型选择 | P0 | `--model` / `DEEPSEEK_MODEL` |
| E3 | 思考档位 | P1 | `--effort` |
| E4 | 术语表 | P1 | `--glossary` |
| E5 | 中文行宽 | P1 | `--max-chars` |
| E6 | 是否翻独立事件 | P0 | `--include-extras` |
| E7 | 缓存复用提示 | P0 | `run()` 内部逻辑 |
| E8 | API Key 配置 | P0 | `.env` / 环境变量 |
| E9 | 隐私告知 | P0 | 首次翻译必须弹 |
| E10 | 逐句复核表（只读） | P1 | 报告 `rows` |
| E11 | 翻译报告入口 | P1 | `.zh-CN.draft.json` |
| F1 | 字体/字号匹配 | P1 | `StyleMatcher.match()` |
| F2 | 应用匹配结果 | P1 | `matcher.apply()` |
| F3 | 候选字体评分展示 | P2 | `overall.candidate_average_scores` |
| F4 | 字体许可展示 | P1 | `config/font_library.json` |
| F5 | 手动覆盖字体/字号 | P2 | `apply_style_updates()` |
| G1 | 后嵌入（母版→成品） | P0 | `embed_outline()` |
| G2 | 烧录预览 mp4 | P0 | 新增 `burner.py` |
| G3 | 只烧片段（前 N 秒） | P1 | 同上，`-t` |
| G4 | 打开产物 / 所在目录 | P0 | `os.startfile` |
| G5 | 一键全流程 | P1 | 串行编排 |
| G6 | 产物清单面板 | P1 | 扫描命名链 |
| H1 | 环境自检状态灯 | P0 | 新增 `env_check.py` |
| H2 | 模型下载引导 | P1 | `tools/fetch_*.py` |
| H3 | 运行日志 | P1 | 自建 |
| H4 | 关于 / 开源许可 | P2 | 静态 |
| H5 | 样式表编辑器（旧功能，仅此一项） | P2 | `GUI.py` 里的实现可复用 |

### 3.2 A 组：项目与输入

**A1 选择视频（P0）**
- 控件：路径输入框 + 「浏览…」按钮 + 整窗拖放。
- 过滤：`.mp4 .mkv .webm .mov .flv .m4v .avi`（`cli.VIDEO_EXT`）。
- 选中后立刻做三件事：① 填默认输出路径；② 读视频元信息（帧数/fps/分辨率，用 `cv2.VideoCapture`，只读不解码）；③ 跑一次环境自检（H1）。
- 失败：路径不存在 → 行内红字，不弹窗；扩展名不在白名单 → 黄字提示「疑似非视频，仍可继续」。

**A2 批量队列（P1，第一批不做，架构必须预留）**
- **已定决策（0.1）**：第一批只做单文档界面，但内部一律用「项目列表」模型（长度恒为 1 的单元素列表）承载当前视频、输出路径、参数与产物状态；**禁止写成模块级全局单例**。第三批加队列时只扩 UI，不重写数据模型、状态机与进度汇总。
- 控件（第三批启用）：「添加文件 / 添加文件夹」→ 列表（文件名 / 时长 / 状态 / 当前步骤）。
- 必须**串行**执行，不要并行：OCR 会加载 ONNX 模型（内存 1G+），并发会 OOM；翻译 API 也会限流。
- 每部视频独立构造 `args`，**`args.output` 必须逐部重设**（见 7.2 的坑）。
- 队列支持「跳过已完成」「失败继续下一部」「全部暂停」。
- 单部失败不中断队列，最后给一张汇总表。

**A3 输出目录与命名（P0）**
- 默认：视频同目录、同名 `.ass`。
- 可选「统一输出到指定目录」，此时保留原文件名。
- 不要在界面上让用户手改中间文件名——命名链是程序约定的（第 5 节），改一个就断链。
- 若目标 `.ass` 已存在：弹一次覆盖确认，并提供「换名（加 `_2`）」选项。

**A4 参数预设（P1）**
- 保存当前全部勾选/下拉/数值为命名预设，存 `%APPDATA%\AutoSubtitle\presets.json`。
- 内置两个只读预设：
  - **「竖屏短片（已验证）」**：`parako_vertical` + OCR + 复核清单 + 独立事件 + 帧数 2 + 不放大 + 翻译 pro/low + 翻独立事件 + 后嵌入 + 烧录。
  - **「纯打轴（最快）」**：`parako_vertical`，其余全关。

### 3.3 B 组：打轴

**B1 视频类型（P0）**
- 数据源：`list_profiles()`（7 个：flag / hn_color / hn_game / hn_white / parako / parako_vertical / wsw）。
- 显示 `display_name`，悬停显示 key 与 `style_file`。
- 默认 `parako_vertical`（当前用户主用）。**注意：CLI 的 `--profile` 默认 `flag`，此处是有意不一致，不要「修正」成与 CLI 对齐**（见 0.1）。
- 切换 profile 时重置依赖项：OP 下拉仅在 `flag` 可用；`dynamic` 勾选状态按新 profile 的 `roi.mode` 初始化。

**B2 OP 类型（P0）**
- 5 项：自动识别（`None`）+ 远古 OP / 旧 OP / 新 OP-长 / 新 OP-短（0–3）。
- 仅 `flag` 可用；其他 profile 灰掉并清空为 `None`。
- 注意：当前竖屏样片没有 OP 配置，标题卡不是 OP。UI 上不要把「识别到 OP」写成常态。

**B3 字幕带定位（P0）**
- 两态单选：固定（默认）/ 动态跟随。
- 文案必须提醒：动态只平移 y、保持框高；只在字幕上下移动的片源上开。
- 说明：固定模式没有 OCR 快速路径，速度更快。

**B4 检测方法覆盖（P2）**
- 三选一：跟随 profile（默认）/ hybrid / presence / phash。
- 仅用于 A/B 对比调参，普通用户不要碰。放在「高级」里，标注「会覆盖 profile 配置」。

**B5 PTS（P1）**
- 复选框「使用视频 PTS 时间戳（VFR 片源）」。
- 默认关。开启后时间轴改用容器时间戳而非帧号/fps。

**B6 特征缓存（P1）**
- 复选框 + 目录选择，默认 `<输出目录>\.autosub_cache`。
- 行为：首次跑生成 `<视频名>.npz`；再次跑自动读缓存跳过解码。
- 必须提示：**取色配置变了缓存会被自动忽略并重新解码**（`cli.resolve` 里有校验），这不是 bug。

**B7 占位文本（P1）**
- 复选框「写入『示范性字幕N』占位文本」。
- 用途：做基线回归/版式对照。默认关。
- 开着且同时开 OCR 时，OCR 文本会覆盖占位文本，UI 上要提示二者关系。

**B8 只报切点试跑（P1）**
- 按钮「试跑（不写文件）」→ `dry_run=True`。
- 输出：切点表格（起止时间码 / 角色或颜色覆盖码 / 样式名），显示在可复制的文本框里。
- 用途：片子长、只想确认切点是否合理时，省掉写盘和后续步骤。

**B9 打轴结果摘要（P0）**
`run_one` 返回的 dict 至少展示这些字段：

| 字段 | 含义 | 展示形式 |
|---|---|---|
| `frames` / `fps` / `resolution` | 帧数、帧率、分辨率 | 一行灰字 |
| `segments` → `events` | 段数 → 事件数 | 「20 段 → 20 行」 |
| `ass_lines` | 边框展开后的物理行数 | 与 events 不同时才显示「（成品 32 行）」 |
| `opening` | 识别到的 OP | 有才显示 |
| `colored` / `segments` | 逐段取色成功数 | 「20/20 段取色」 |
| `roles` | 角色分布 | 折叠小标签 |
| `master` | 母版路径 | 可点击打开 |
| `output` | 成品路径 | 可点击打开 |
| `elapsed` | 耗时 | 「42.3s」 |

### 3.4 C 组：文字层（OCR）

**C1 OCR 总开关（P0）**
- 勾上后 C2–C5 才可用（级联禁用，未勾时强制取消勾选，与现有 `gui_app` 行为一致）。
- 提示耗时：本片（732 帧 / 30.5s）约 **192 秒**，随片长线性增长。必须给「预计耗时」文案，否则用户以为卡死。

**C2 每段代表帧数（P1）**
- 数字输入，范围 1–7，默认 2。
- 文案提示（实测结论，别自己改）：3 帧略优于 2 帧，**7 帧没有额外收益**；真正有效的是 C3 放大，不是堆帧数。

**C3 字幕带 2× 放大（P1）**
- 复选框，默认关。
- 文案：本片 CER 5.41% → 3.78%（放大后新引入 2 处误识，属预期权衡）。
- **与 C5 冲突**：勾 C3 时若 C5 也勾着，弹提示「放大只裁字幕带，画面上方的标题/标签会被裁掉，独立事件会从 11 行掉到 2 行；两者不建议同时使用」，并让用户选择「仍然继续 / 取消 C5」。不要静默允许。

**C4 人工复核清单（P0）**
- 复选框，默认开（属于交付流程的一部分）。
- 产物 `<输出名>.review.txt`，纯文本，逐段列时间/原文/置信度/角色。
- UI 提供「打开清单」按钮。

**C5 独立非对白事件（P0）**
- 复选框，默认开。
- 产物：把标题、标签、效果字做成独立 ASS 事件，Name 列带 `[独立标题]` 等标记。
- 说明：这些事件**不新增样式表行**（复用段原有 style），所以不会破坏样式表。
- 本片开此项目标是 11 条独立事件。

**C6 低置信清单（P1）**
- 来源 `result['ocr']['low_conf_segments']`：`segment / time / raw / text / score / actor`。
- 展示为表格，按 score 升序；双击跳到该段时间点（有内置播放器时）或复制时间码。
- 这是人工复核的入口，比 `review.txt` 更快定位。

**C7 OCR 归一化开关（P2）**
- 对应 `profile['ocr']['normalize_text']`，默认 true。
- 关掉后输出未校正原文（`OCR_TEXT_FIXES` 不生效）。用于排查「到底是模型错还是后处理错」。
- 实现方式：不要改 profile 文件，复制一份 profile dict 后覆盖这一项再传给 `autosub`（`run_one` 只接受 args，所以这个开关需要走 `--profile-file` 或改 `run_one`）。

**C8 原文/校正对照（P2）**
- 来源 `result['ocr']['normalizations']`（`segment / raw / text`）。
- 表格展示，用于抽检。默认折叠。

### 3.5 D 组：声音校验（ASR）

**D1 开关（P1）**
- 默认关。提示：需要额外 475MB 模型（`models/whispercpp/`），exe 不自带。
- **不改变时间轴、不改变文本、不改变 ASS**，只写一份 `<输出名>.asr.json`。UI 上必须写清楚，否则用户以为它修了轴。

**D2 摘要卡片（P1）**
- 字段：`matched / segments`（本片 19/20）、`possible_missing_visual`（疑似漏画面字幕）、`offset_flagged`（起止偏差超阈段数）。
- 有 `text_matched` 时显示 `ASR/OCR 文本 CER`（本片 15.06%，注意这与 OCR 的 5.41% 不是同一指标，不要并排比较）。

**D3 报告打开（P2）**
- 按钮打开 `.asr.json`（用系统默认程序）。

### 3.6 E 组：翻译（DeepSeek）

**E1 触发翻译（P0）**
- 位置：第 4 步。前置条件：上游母版 `xxx.master.ass` 存在。
- 按钮文案：「翻译母版（调用 DeepSeek）」——把「联网」写进按钮里。
- 输出：`xxx.zh-CN.draft.master.ass` + `xxx.zh-CN.draft.json`。

**E2 模型（P0）**
- 下拉：`deepseek-v4-pro`（默认）/ `deepseek-v4-flash`。
- 默认值受 `DEEPSEEK_MODEL` 环境变量影响，**环境变量优先级高于代码默认**。UI 要显示「当前生效值」而不是只显示下拉值。
- 说明（实片结论）：唯一系统性差异是标题「紙を最後に」：flash 四档全译错，pro 四档全对（4:0）。其余是措辞差异，pro 更稳但个别句子不如 flash（例：#16）。

**E3 思考档位（P1）**
- 四选一：none / low（默认）/ high / max。
- 实测（31 行同输入）：none 2.1s / low 20.0s / high 19.8s / max 53.2s。
- 文案：`none` 关闭思考（更快更省，此时 temperature 才生效）；质量**不随档位单调变好**，不要引导用户「越高越好」。

**E4 术语表（P1）**
- 默认使用内置术语表（`translation_layer.DEFAULT_GLOSSARY`）。
- 可选 JSON 文件，格式 `{"日语原文": "中文定译"}`，**提供后完全替换内置表**（不是合并，UI 要写明）。
- 校验：必须是字符串到字符串的 JSON 对象，否则报错。

**E5 中文行宽（P1）**
- 数字，默认 24（软上限）。超过自动折成 `\N` 两行。
- 竖屏短片建议 10–14（本片原文两行，中文一行放不下）。

**E6 是否翻译独立事件（P0）**
- 复选框，默认**开**（已确认的产品决策，见 0.1；用户当前交付的 31 行成品包含 11 条独立事件译文）。
- 关掉时只翻对白（20 行），标题/标签保持日文；UI 要同时显示预计行数变化（31 ↔ 20）。
- **与 C5 联动**：C5「独立非对白事件」关闭时，本项自动禁用并置为关；C5 重新开启时恢复默认开。否则会翻出没有对应 ASS 事件的译文。
- 与 `--ocr-zoom` 同开时提示：放大只裁字幕带，独立事件会从 11 行掉到 2 行（见第 11 节已知限制第 7 条）。
- `include_extras` 参与 E7 的幂等哈希，改这个开关后必须走「强制重翻」，不能复用旧译文。

**E7 缓存复用（P0）**
- `MasterTranslator.run()` 内部有幂等规则：输出母版 + 报告都存在、且源文件哈希、输出哈希、模型、api_base、档位、术语表哈希、行宽、`include_extras` 全部一致 → **直接返回已有产物，不调用 API**。
- UI 必须在按钮上体现：检测到可复用产物时，按钮变「复用已有译文（不调用 API）」，旁边给「强制重翻」次级按钮。
- 这条不是优化，是保护：外部 API 非确定性，重跑会冲掉人工复核过的译文。

**E8 API Key（P0）**
- 优先级：进程环境变量 `DEEPSEEK_API_KEY` > exe 同目录 `.env`。
- 设置面板提供输入框（密码模式），保存到 `%APPDATA%\AutoSubtitle\.env`，**值必须加双引号**：`DEEPSEEK_API_KEY="sk-..."`。不加引号会导致连 `/models` 都 401，极易误判成 Key 无效（已踩过）。
- 另需 `DEEPSEEK_BASE_URL`（可选）、`DEEPSEEK_MODEL`、`DEEPSEEK_EFFORT` 三个可选键。
- 保存后提供「测试连接」按钮：调 `GET {base_url}/models`，把 401/403 翻译成中文可操作提示。

**E9 隐私告知（P0）**
- 首次点翻译必须弹一次确认框，文案要点：**只有日语台词正文会发送到 DeepSeek**；视频、帧图像、时间轴、颜色、API Key 都不会发送；译文是自动草稿，发布前必须逐句人工复核。
- 同意后写 `%APPDATA%\AutoSubtitle\consent.json`，之后不再弹（设置里可撤销）。

**E10 逐句复核表（P1）**
- 数据源：报告 `rows`：`line / name / source / target / status`。
- 表格列：行号 / 角色名（含 `[独立标题]`）/ 日语原文 / 中文译文 / 状态（translated / skipped）。
- 筛选：全部 / 已翻译 / 已跳过 / 独立事件。
- 双击行 → 「用 Aegisub 打开母版」（不做内嵌编辑器，P2 再考虑回写）。
- 底部显示统计：`translated` / `skipped` / `glossary_hits` / `wrapped`。

**E11 报告入口（P1）**
- 打开 `.zh-CN.draft.json`，或在界面里展示 `quality_notice`（「自动翻译草稿…必须逐句人工复核」）。

### 3.7 F 组：样式匹配

**F1 匹配（P1）**
- 前置：中文草稿母版 + OCR boxes JSON + 字体目录 + 字体清单。
- **注意：boxes JSON 目前不是引擎产物**，需要后端补一个侧车（见 8.1）。补上之前，这一组只能对已有 `m2_ocr_boxes.json` 的片子用，UI 上要显示「缺少 OCR 框数据，无法匹配」并把按钮禁用。
- 调用：`StyleMatcher(font_dir, manifest, height_ratio=1.5).match(master_text, boxes, video_path)`。
- 产物：`xxx.m5.style.json`（报告）+ `xxx.m5.styled.master.ass`。

**F2 应用（P1）**
- `matcher.apply()` 只改样式表里的 `Fontname` 和 `Fontsize`，**不动事件行、不动位置、不动颜色**。UI 要写明，否则用户担心位置被改。
- 报告 `overall.winner.font_name` + `overall.median_proposed_font_size`（本片最佳 Source Han Sans CN Heavy，0.324493，字号中位 60）。

**F3 候选评分（P2）**
- 横向条形图展示 `overall.candidate_average_scores`（4 个字体各一个平均分）。
- 必须同时展示每个候选的 `license` 与 `official_source`。

**F4 字体许可（P1）**
- 4 个白名单字体全部 OFL-1.1（Resource Han Rounded CN / Source Han Sans CN Heavy / Source Han Sans CN / Source Han Serif CN Heavy）。
- 分发 exe 时必须保留许可信息，UI 提供「字体许可」页。

**F5 手动覆盖（P2）**
- 允许从 4 个字体里手选 + 手填字号，调用 `apply_style_updates(master_text, font_name, font_size)`。
- 用于「自动匹配结果不喜欢」的场景，不写进 `m5.style.json`（避免伪造报告）。

### 3.8 G 组：出片

**G1 后嵌入（P0）**
- 输入：**单层**母版（必须是 `.master.ass`，否则会重复叠加或无效）。
- 调用：`engine.embed_outline(text)`，幂等，重复跑不会叠加。
- 输出：去掉 `.master` 后缀的 `.ass`。
- UI 展示：`before 行 → after 行（新增 N 条边框层）`。若 `after == before`，提示「样式名不符合 `<样式名>#<组>#<层数>` 规范，或该文件已经是成品」。
- 校验：输入文件名不含 `.master` 时禁用按钮并提示。

**G2 烧录预览（P0）**
- 新增 `burner.py`（见 8.2）。输入成品 ASS + 原视频，输出 `<输出名>.preview.mp4`。
- 依赖 ffmpeg（PATH 或本地路径）。缺失时禁用按钮并给下载指引。
- 必须处理 Windows 中文路径：把 ASS 临时复制成 ASCII 名再烧（见 8.2 的实现说明）。

**G3 只烧片段（P1）**
- 「只烧前 N 秒」（默认 15）→ 快速检查标题、底部对白、标签三处位置。
- 用途：全片烧录 30s 视频约 31s，长片会很久；检查版式不需要全片。

**G4 打开产物（P0）**
- 每行产物（母版/草稿/样式母版/成品/预览 mp4/各报告）右侧都有「打开」和「打开所在目录」。
- 用 `os.startfile(path)`；目录用 `explorer /select,`。

**G5 一键全流程（P1）**
- 按当前勾选的步骤串行执行（不是无脑全跑），任一步失败即停并高亮该步。
- 执行前给一张「将执行 N 步、预计 X 分钟、会调用 DeepSeek（约 Y 行）」的确认框。
- 步骤间允许插入「暂停等待人工复核」：翻译后默认暂停，用户点「继续」才走后嵌入 + 烧录。

**G6 产物清单（P1）**
- 扫描当前视频对应的命名链，显示每个文件是否存在、大小、修改时间。
- 已存在的可点击打开；缺失的显示为灰。

### 3.9 H 组：设置与诊断

**H1 环境自检（P0）**
五项状态灯，绿/黄/红，点击跳到对应设置：

| 项 | 判定 | 缺失时文案 |
|---|---|---|
| OCR 模型 | `models/ppocrv5/rec_cjk_v5.onnx` + `dict_cjk_v5.txt` 存在，且 `OCRBackend().available()` | 「OCR 模型缺失（约 165MB），点击下载」 |
| ASR 模型 | `models/whispercpp/Release/whisper-cli.exe` + `ggml-small.bin` | 「声音校验模型缺失（约 475MB），可选」 |
| ffmpeg | `shutil.which('ffmpeg')` 或本地路径 | 「未找到 ffmpeg，无法烧录预览」 |
| DeepSeek Key | 环境变量或 `.env` 可读 | 「未配置 API Key，无法翻译」 |
| 字体 | `fonts/` 下 4 个白名单文件存在 | 「字体库不完整，样式匹配不可用」 |

注意：**新版 exe 不打包 `models/`（1.8G）**，所以默认启动时 OCR/ASR 都是红灯，这不是 bug。UI 要明确写「默认路径（纯打轴）不需要模型」。

**H2 模型下载（P1）**
- 两个按钮，调用 `tools/fetch_ocr_models.py --files rec,dict` 和 `tools/fetch_asr_models.py --files binary,model`。
- 进度不好解析就显示不确定进度条 + 说明「约 165MB / 475MB，请勿关闭窗口」。
- 下载到 exe 同级 `models/`（打包后是 `_internal/models/`，见 8.5）。

**H3 日志（P1）**
- 主窗口底部常驻日志面板（可折叠），显示 `progress` 消息 + 每步开始/结束/耗时。
- 同时写 `%APPDATA%\AutoSubtitle\logs\gui_YYYYMMDD.log`，保留 7 天。
- 错误日志要含 traceback（界面只显示一句话，日志里留全量）。

**H4 关于 / 许可（P2）**
- 版本、构建时间、Python/PyQt 版本、开源组件清单（PyQt6 GPL 例外说明、rapidocr、onnxruntime、whisper.cpp、Source Han 字体 OFL）。

**H5 旧前端功能（P2，范围已收窄）**
- **已定决策（0.1）**：只恢复**样式表编辑器**；颜色配置编辑器、选图取色（`getcsv`）**不恢复**，从本项范围移除。
- 理由：二期后样式由分层 + 后嵌入生成，手改 `config/parako_vertical.txt` 仍然是改 `bord` 的唯一途径（改 profile 不生效），所以样式表编辑器有真实价值；另两项只服务 HSV 阈值调参，当前成品已验收满意，不做。
- 实现要求：打开时先备份 `config/parako_vertical.txt`（带时间戳副本），界面顶部常驻显眼警告「改动会影响所有后续产物，且与默认路径逐字节基线不一致」；保存后提示需重跑「后嵌入」才生效。

---

## 4. 界面结构

### 4.1 主窗口线框

```
┌──────────────────────────────────────────────────────────────────────────────┐
│  AutoSubtitle   [项目: 紙を最後に破った人が負け #パラ高.mp4        ] [一键全流程] │
│  环境: ● OCR  ● 声音 ○ ffmpeg  ● API Key  ● 字体          [设置] [日志]        │
├──────────────┬───────────────────────────────────────────────────────────────┤
│ 1 选片    ✓  │  步骤 4 · 翻译                                                 │
│ 2 打轴    ✓  │  ┌───────────────────────────────────────────────────────────┐ │
│ 3 文字层  ✓  │  │ 模型   [deepseek-v4-pro ▾]   档位 [low ▾]                  │ │
│ 4 翻译    ●  │  │ 行宽   [12]                  术语表 [内置 ▾] [选择…]      │ │
│ 5 样式        │  │ ☑ 同时翻译标题/标签（独立事件）                            │ │
│ 6 出片        │  │ 预计发送 31 行台词到 DeepSeek，约 30 秒                    │ │
│              │  │                                                            │ │
│ ───────────  │  │ [ 翻译母版 ]  或  [ 复用已有译文（不调用 API） ]           │ │
│ 产物          │  └───────────────────────────────────────────────────────────┘ │
│ · 母版     ✓ │  逐句复核（31 行）  [全部▾]  搜索[          ]                  │
│ · 中文草稿 ● │  ┌────┬────────────┬──────────────────┬────────────────┬──────┐ │
│ · 样式母版   │  │ 行 │ 角色       │ 日语原文         │ 中文译文       │ 状态 │ │
│ · 成品       │  ├────┼────────────┼──────────────────┼────────────────┼──────┤ │
│ · 预览 mp4   │  │ 12 │ [独立标题] │ 紙を最後に       │ 把纸留到最后   │ 已译 │ │
│              │  │ 13 │            │ 破った人が負け   │ 谁撕破谁输     │ 已译 │ │
│              │  │ 16 │            │ 燃やされた事実…  │ 我拒绝被烧了…  │ 已译 │ │
│              │  └────┴────────────┴──────────────────┴────────────────┴──────┘ │
├──────────────┴───────────────────────────────────────────────────────────────┤
│ [██████████████░░░░░░░░]  62%   OCR 文本 13/20                [取消]         │
│ 12:04:31  打轴完成 20 段 → 20 行（32.4s）                                     │
│ 12:06:43  OCR 完成，低置信 3 段                                               │
└──────────────────────────────────────────────────────────────────────────────┘
```

### 4.2 六步内容分配

| 步骤 | 主区域控件 | 主按钮 | 完成后 |
|---|---|---|---|
| 1 选片 | 路径 + 拖放区 + 最近项目 | — | 自动填输出、跑自检 |
| 2 打轴 | profile / OP / ROI / PTS / 缓存 / 占位 / 试跑 | 开始打轴 | 显示 B9 摘要，产物点亮 |
| 3 文字层 | OCR 开关 / 帧数 / 放大 / 复核清单 / 独立事件 | 运行 OCR | 显示低置信表（C6） |
| 4 翻译 | 模型 / 档位 / 行宽 / 术语 / 独立事件 | 翻译母版 | 显示逐句表（E10） |
| 5 样式 | 匹配按钮 + 候选评分 + 许可 | 匹配字体 | 显示「字体 X，字号 60」 |
| 6 出片 | 后嵌入 / 烧录 / 只烧片段 / 产物清单 | 生成成品 | 打开预览 mp4 |

**架构预留（对应 0.1 决策 1）**：第一批虽然只显示单个项目，「当前项目」也必须是一个 `Project` 对象、放进长度恒为 1 的 `ProjectList`；所有步骤只读写 `current_project`，进度与产物状态挂在对象上。这样第三批把列表展开成队列时，六步页面、状态机、命名链和进度回调都不用改。

### 4.3 必须有的对话框

1. **覆盖确认**：目标 `.ass` 已存在。给「覆盖 / 换名 / 取消」。
2. **放大 + 独立事件冲突**（C3 × C5）：解释 11→2 行的实测结果。
3. **隐私告知**（E9）：首次翻译。
4. **缺模型**：带下载按钮，不要只说「失败」。
5. **Key 无效**：401 时明确「`.env` 里的值需要加双引号」。
6. **关闭窗口时任务在跑**：取消并等待，或留在后台。
7. **字体许可**：以 OFL-1.1 原文链接呈现，不要求用户同意。

### 4.4 不需要做的界面

- 内嵌视频播放器（P2 再考虑；先用系统播放器打开预览 mp4）。
- 字幕可视化编辑器。
- 时间轴波形图。

---

## 5. 状态机与文件命名链

### 5.1 命名链（严格按此实现，不要自创）

| 阶段 | 输入 | 输出 | 附加产物 |
|---|---|---|---|
| 打轴 | `X.mp4` | `X.master.ass` | `X.review.txt`（`--review`）、`X.asr.json`（`--asr`） |
| 翻译 | `X.master.ass` | `X.zh-CN.draft.master.ass` | `X.zh-CN.draft.json` |
| 样式 | `X.zh-CN.draft.master.ass` | `X.zh-CN.draft.master.m5.styled.master.ass` | `X.zh-CN.draft.master.m5.style.json` |
| 后嵌入 | `…m5.styled.master.ass` | `…m5.styled.ass`（去掉 `.master`） | — |
| 烧录 | `…m5.styled.ass` + `X.mp4` | `…m5.styled.preview.mp4` | — |

注意：`X.master.ass` 只有当 profile 的 `speaker.outline_layers.mode == 'post'` 时才生成（`parako_vertical` 是 post，✅）。其他 profile 没有母版，第 4 步翻译不可用，UI 要禁用整条下游链并说明原因。

同目录下 `X.ass`（成品）与 `X.master.ass`（母版）**是两个不同文件**，不要互相覆盖。

### 5.2 阶段完成判定

不要只判断文件存在（可能残留半成品）。用「文件存在 + 对应报告可解析」：

| 阶段 | 判定 |
|---|---|
| 打轴 | `X.master.ass` 存在且含 `[Events]`，行数 > 0 |
| 翻译 | `X.zh-CN.draft.master.ass` + `X.zh-CN.draft.json` 都存在，且 JSON 的 `output_sha256` == 实际文件哈希 |
| 样式 | `.m5.styled.master.ass` + `.m5.style.json` 都存在 |
| 后嵌入 | `.m5.styled.ass` 存在且 Dialogue 行数 > 上游母版行数 |
| 烧录 | `.preview.mp4` 存在且大小 > 0 |

### 5.3 状态机

```
空闲 ──选片──> 已就绪 ──打轴──> 已打轴 ──OCR──> 已识别
                  │                  │              │
                  │                  └──翻译─────────┴──> 已翻译
                  │                                      │
                  └──────────(无母版 profile)────────────┴──> 不可翻译
                                                          │
                                        样式匹配 <─────────┘
                                            │
                                        后嵌入 ──> 已成品 ──> 已烧录
```

规则：
- 任一步「重跑」→ 该步及其下游全部标记为「过期」（不删文件，只变灰）。
- 「从本步继续」= 从当前步跑到最后，中间不暂停。
- 翻译后默认暂停（G5），等人工复核。

---

## 6. 开发接口契约

### 6.1 构造 `args`（最容易出错的地方）

`cli.run_one()` 内部读固定的 19 个属性。**必须用 `argparse.Namespace` 且字段齐全**，缺一个就 `AttributeError`：

```python
import argparse, os

def build_args(opts) -> argparse.Namespace:
    return argparse.Namespace(
        profile=opts.profile,              # str，如 'parako_vertical'
        profile_file=None,                 # str|None，自定义 profile JSON
        output=opts.output,                # str，目标 .ass；批量时必须逐部重设
        batch=None,                        # None（run_one 不用它，cli.main 才用）
        op=opts.op,                        # int|None，仅 flag 有意义
        method=None,                       # 'hybrid'|'presence'|'phash'|None
        roi_mode='dynamic' if opts.dynamic_roi else None,
        ocr=opts.ocr,                      # bool
        review=opts.review,                # bool，依赖 ocr
        extra_events=opts.extra_events,    # bool，依赖 ocr
        ocr_zoom=opts.ocr_zoom,            # bool，依赖 ocr
        ocr_frames=opts.ocr_frames,        # int|None；None = 跟随 profile（2）
        asr=opts.asr,                      # bool
        pts=opts.pts,                      # bool
        debug_text=opts.debug_text,        # bool
        dry_run=opts.dry_run,              # bool
        features=None,                     # str|None，显式 .npz
        features_dir=opts.features_dir,    # str|None，缓存目录
        quiet=True,                        # GUI 恒 True（进度走回调）
    )
```

三个坑：

1. **`args.output` 会被优先使用**（`run_one` 里 `if args.output: output = args.output`）。批量时若不逐部重设，所有视频会写进同一个文件。批量必须每部构造新 Namespace，`output` 设为该部的目标路径。
2. `args.ocr_frames = None` 与 `= 2` 不等价：`None` 让 profile 决定，写死 2 会覆盖用户在 profile 里的配置。UI 的「跟随 profile」选项要传 `None`。
3. `args.quiet` 必须 `True`，否则 `run_one` 会往 stderr 画 ASCII 进度条（GUI 里看不到，还可能污染日志）。

### 6.2 打轴（含 OCR / ASR）

```python
from cli import run_one
from engine import CancelledError

result = run_one(
    video, args,
    progress_callback=lambda frac, msg: on_progress(frac, msg),
    cancel_callback=cancel_event.is_set,
)
```

- 返回 `dict`，字段见 B9 与 6.3。
- 取消：`cancel_callback` 返回 True 时引擎抛 `CancelledError`。**必须捕获并当作正常结束处理**，不能吞掉继续写文件（`engine.write_atomic` 保证不留半成品）。
- 不要传 `output=` 位置参数，直接依赖 `args.output`（见 6.1 坑 1）。

### 6.3 OCR 报告字段（用于 C6/C8）

`result['ocr']`：

```python
{
  'segments': 20, 'recognized': 20, 'kinds': {'subtitle': 19, 'title': 1},
  'low_conf': 3,
  'low_conf_segments': [
      {'segment': 7, 'time': '12.35s-14.10s', 'raw': '...', 'text': '...',
       'score': 0.51, 'actor': '[低置信]'},
  ],
  'normalizations': [{'segment': 3, 'raw': '...', 'text': '...'}],
  'normalized_segments': 2,
  'extra_events': 11,
  'non_dialog': [{'text': '紙を最後に', 'kind': 'title'}],
}
```

### 6.4 翻译

```python
import sys, os
from dotenv import load_dotenv
load_dotenv(os.path.join(ROOT, '.env'))   # ROOT = exe 所在目录 / 源码根

from translation_layer import (DEFAULT_API_BASE, DEFAULT_GLOSSARY, DEFAULT_MODEL,
                               DeepSeekBackend, MasterTranslator)

backend = DeepSeekBackend(
    base_url=os.environ.get('DEEPSEEK_BASE_URL', DEFAULT_API_BASE),
    model=os.environ.get('DEEPSEEK_MODEL', DEFAULT_MODEL),
    timeout=120,
    effort=opts.effort,            # 'none'|'low'|'high'|'max'|None
)
layer = MasterTranslator(backend, glossary=glossary or dict(DEFAULT_GLOSSARY),
                         max_chars=opts.max_chars,
                         include_extras=opts.include_extras)
out_path, report_path, report = layer.run(master_path, output_path=None, report_path=None)
```

- `report` 里的 `rows` 就是 E10 的数据源。
- 复用判定在 `run()` 内部，UI 不需要自己算；但要在调用前**预测**是否会复用（比对同样的条件），用来改按钮文案。
- 异常：`RuntimeError`（网络/鉴权，消息已脱敏）、`ValueError`（返回空译文/数量不符/非前导覆盖码）。界面直接显示 `str(exc)`，它已经是中文可操作提示。

### 6.5 样式匹配

```python
from style_match import StyleMatcher
from pathlib import Path

matcher = StyleMatcher(ROOT/'fonts',                       # 位置参数
                       ROOT/'config/font_library.json',    # 位置参数：manifest_path
                       height_ratio=1.5)
report = matcher.match(master_text, boxes, video_path=video)
styled = matcher.apply(master_text, report)
```

- `boxes` 结构：`[{'n': 1, 'frame': 12, 'boxes': [{'text': '...', 'score': 0.9, 'box': [x1,y1,x2,y2], 'cx': .., 'cy': ..}]}, ...]`，**顺序必须与母版主事件一一对应**（`[独立` 开头的事件会被过滤掉不参与配对）。
- 数量不匹配会抛 `ValueError: Main dialogue/OCR row count mismatch`，UI 要提示「OCR 框数据与母版不是同一次运行产生的」。
- `report['limitations']` 必须原样展示至少一条：「评分是近似，不证明原字体」。

### 6.6 后嵌入

```python
from engine import embed_outline, write_atomic
text = open(master_path, encoding='utf-8-sig').read().replace('\r\n', '\n')
out = embed_outline(text)           # ValueError: 样式命名不合规
write_atomic(final_path, out)
```

`final_path` = `master_path` 去掉 `.master` 后缀（`.master.ass` → `.ass`）。

### 6.7 烧录（需新增，见 8.2）

```python
from burner import burn_preview
burn_preview(video=video, ass=final_ass, out=preview_mp4,
             fonts_dir=ROOT/'fonts', duration=15,  # None = 全片
             progress=lambda frac, msg: on_progress(frac, msg),
             cancel=cancel_event.is_set)
```

### 6.8 进度与取消

- `progress(frac: float, msg: str)`，`frac` 在 0–1，`msg` 是中文短句（如「OCR 文本 13/20」）。
- 现有实现在不同阶段的 frac 区间不连续（特征提取 → 0.9 左右，OCR → 0.92–0.98，结束 1.0）。**不要假设单调细粒度**，直接映射进度条即可。
- 取消用一个 `threading.Event`，透传到 `cancel_callback`。取消按钮点下后立即禁用，状态栏显示「正在取消，请稍候…」，直到线程真正结束。
- 线程模型沿用现有 `QThread + QObject.moveToThread`（已验证）。**不要用 `QThreadPool` + 阻塞调用**，取消语义会丢。

### 6.9 异常 → 用户话术

| 异常 | 界面文案 |
|---|---|
| `CancelledError` | 「已取消，未写入任何半成品文件」 |
| `RuntimeError`（401/403） | 原文 + 「请检查 `.env` 里的 Key 是否加了双引号」 |
| `RuntimeError`（URLError/超时） | 「网络请求失败，检查代理/网络后重试」 |
| `ValueError`（翻译数量不符/空译文） | 「模型返回异常，已中止且未写文件；可直接重试」 |
| `ValueError`（样式行数不匹配） | 「OCR 框数据与母版不是同一次运行，请重跑 OCR」 |
| `FileNotFoundError`（模型/字体/ffmpeg） | 跳到 H1 自检，标红对应项 |
| 其他 | 「处理失败：{msg}」，并在日志里留 traceback |

---

## 7. 交互硬约束

1. **长任务不阻塞 UI**：任何超过 300ms 的工作都不能在主线程做（含读视频元信息、解析大 JSON）。
2. **取消必须真停**：不能只是隐藏进度条。取消后要校验目标文件未被创建/未被截断。
3. **不静默覆盖**：所有写盘前检查目标存在性（翻译的缓存复用是唯一例外，且要显式提示）。
4. **不静默降级**：C3 × C5 冲突、缓存被忽略、ASR 未匹配到段，都要说出来。
5. **不假装成功**：后嵌入 `after == before` 时不能说「完成」，要说「未新增边框行」。
6. **Key 不进日志、不进产物、不进错误消息**（后端已脱敏，UI 不要再拼进任何字符串）。
7. **联网前必须有一次明确告知**（E9），且告知里写清「只发台词正文」。
8. **模型缺失要说清「可选」**：纯打轴路径不需要任何模型，不要一启动就红色警告吓人。
9. **批量串行**，不要并行；界面要能看到队列进度（第 i / N）。
10. **产物路径只读展示**，不要让用户手改中间文件名（会断命名链）。
11. **重跑要提示下游过期**：改了翻译再点后嵌入前，提醒「成品将基于新译文重建」。
12. **窗口尺寸记忆**、上次目录记忆、上次 profile 记忆（写 `%APPDATA%`，不要写注册表）。

---

## 8. 需要后端补的 5 个接口

这五项当前不存在，写界面前先让后端补，否则功能做不出来。

### 8.1 OCR 阶段落盘 boxes（阻塞 F 组）

现状：`tests/real/m2_ocr_boxes.py` 是个诊断脚本，依赖 `m2_text_layer.json`，不能在生产链路里用。
需要：`apply_text_layer()` 结束时写 `<output>.ocr.json`：

```python
{
  "schema": "autosubtitle.m2.ocr-boxes.v1",
  "video": "X.mp4",
  "rows": [
    {"n": 1, "frame": 12, "text": "…", "kind": "subtitle",
     "main_box": [x1, y1, x2, y2],
     "boxes": [{"text": "…", "score": 0.93, "box": [x1, y1, x2, y2],
                "cx": 540, "cy": 1265}]}
  ]
}
```

要点：`rows` 顺序与 `engine.segments` 一致；`boxes` 是该代表帧**全部**检测框（不只是台词簇），因为样式匹配要按最大的那个框算字号。
开关：`profile['ocr']['boxes_file']`，默认 `false`，只在 `--ocr` 时写，默认路径零影响。

### 8.2 `burner.py`（阻塞 G2）

```python
def burn_preview(video, ass, out, fonts_dir=None, duration=None,
                 crf=18, preset='medium', progress=None, cancel=None) -> dict
```

实现要点（都是踩过的坑）：

- 中文路径：先把 ASS 复制到临时目录并改成 ASCII 名（如 `_burn.ass`），ASS 内部若引用字体走 `fontsdir`。
- ffmpeg 参数：`-y -i video -vf "ass=_burn.ass:fontsdir=<fonts>" -c:v libx264 -crf 18 -preset medium -c:a copy out.mp4`；`duration` 非空时加 `-t N`。
- **工作目录切到临时目录**，滤镜里只写文件名，避免 Windows 盘符冒号 `C\:` 转义问题。
- 进度：`-progress pipe:1 -nostats`，读 `out_time_ms=` / `progress=end`，用 `duration` 或 `ffprobe` 的总时长换算 frac。
- 取消：`Popen` + `terminate()`，删除半成品 mp4。
- 返回：`{'out': path, 'seconds': 全片时长, 'elapsed': 耗时, 'size': 字节}`。

### 8.3 `env_check.py`（阻塞 H1）

```python
def check_environment(root) -> dict:
    """{'ocr': {'ok': bool, 'detail': str, 'hint': str}, ...}"""
```

五项：ocr / asr / ffmpeg / api_key / fonts。**只读，不联网，不加载模型权重**（`OCRBackend().available()` 只查文件存在性即可，不要真的 `_load()`，否则启动要 3 秒）。

### 8.4 `options.py`（建议）

把 6.1 的 19 个字段封装成 `RunOptions` dataclass + `to_namespace()`，避免每个开发者各写一份、各漏一个字段。

### 8.5 打包路径解析

打包后资源在 `_internal/`（onedir）或 `sys._MEIPASS`（onefile）。需要统一：

```python
def app_root():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)      # exe 所在目录
    return os.path.dirname(os.path.abspath(__file__))

def resource_root():                                 # profiles/config/fonts/static
    if getattr(sys, 'frozen', False):
        return os.path.join(app_root(), '_internal')
    return os.path.dirname(os.path.abspath(__file__))
```

模型放 `app_root()/models`（用户可替换），资源从 `resource_root()` 读。**新版 exe 不含 models（1.8G）**，OCR/ASR 需要用户自己放。

---

## 9. 分期建议

### P0（能替代命令行，约 1 个完整界面）
A1 A3 B1 B2 B3 B9 C1 C4 C5 E1 E2 E6 E7 E8 E9 G1 G2 G4 H1

最小可用路径：选片 → 打轴 → OCR → 翻译 → 后嵌入 → 烧录，全程有进度、能取消、缺依赖有提示。

### P1（效率与质量控制）
A2 A4 B5 B6 B7 B8 C2 C3 C6 D1 D2 E3 E4 E5 E10 E11 F1 F2 F4 G3 G5 G6 H2 H3

其中**优先级最高的三个**：A2 批量、E10 逐句复核表、G5 一键全流程。这三个决定它是不是比命令行好用。
> A2 已确认推到第三批（0.1 决策 1），但**第一批就要把「项目列表」数据模型留好**，否则第三批等于重写。

### P2（锦上添花）
B4 C7 C8 D3 F3 F5 H4 H5
> H5 范围已收窄为「仅样式表编辑器」，颜色配置 / 选图取色不做（0.1 决策 3）。

---

## 10. 验收清单

写完逐条打勾，每条都能在界面上验证：

**输入与状态**
- [ ] 拖入 mp4，1 秒内显示文件名、分辨率、时长、帧率
- [ ] 切换 profile 到非 flag 时，OP 下拉变灰且值被清空
- [ ] 输入路径不存在时行内报错，不弹窗
- [ ] 关闭窗口再打开，记住上次目录、profile、窗口尺寸

**打轴**
- [ ] 勾选「动态 ROI」后跑出的段数与不勾不同（说明参数真的传下去了）
- [ ] 「试跑」不产生任何文件，只显示切点表
- [ ] 取消后目标目录没有新增 `.ass`
- [ ] 摘要显示「20 段 → 20 行」且 `ass_lines` 不同时额外标出成品行数

**文字层**
- [ ] 未勾 OCR 时，复核清单/独立事件/放大三项禁用
- [ ] 勾「放大」再勾「独立事件」时弹冲突提示，可选「仍然继续」
- [ ] 跑完能打开 `.review.txt`，能列出低置信段并显示分数
- [ ] OCR 中途取消，不产生 `.review.txt`

**翻译**
- [ ] 未配置 Key 时按钮禁用，点击引导到设置
- [ ] 401 时提示文案包含「双引号」
- [ ] 已有完整产物时按钮变「复用已有译文」，点击不产生网络请求（可断网验证）
- [ ] 逐句表能显示 31 行，含 11 行 `[独立标题]` 等标记
- [ ] 关掉「翻译独立事件」后重跑（需强制重翻），只翻 20 行
- [ ] 关掉 C5「独立事件」时，E6 复选框自动禁用并置为关（0.1 决策 2）
- [ ] 打开样式表编辑器前生成带时间戳备份，界面常驻影响警告（0.1 决策 3）

**样式**
- [ ] 缺 boxes 时按钮禁用并说明原因
- [ ] 匹配后显示字体名、字号中位值、4 个候选分数
- [ ] 显示 `limitations` 至少一条

**出片**
- [ ] 选非 `.master.ass` 时后嵌入按钮禁用
- [ ] 后嵌入显示「31 行 → 62 行（新增 31 层）」
- [ ] 对已是成品的文件再跑后嵌入，提示「未新增边框行」而不是「完成」
- [ ] 烧录 15 秒片段能在 60 秒内出片，视频里有中文字幕
- [ ] 全片烧录有进度百分比，取消后不留半成品 mp4

**全局**
- [ ] 任何一个长任务运行时，窗口可拖动、可切换步骤
- [ ] 每步失败后高亮该步，日志里有 traceback
- [ ] 日志文件按天分文件，不含 API Key

---

## 11. 已知限制（写进「关于」页，别让用户猜）

1. **不是 OCR 译制**：只处理画面里已经烧录的字幕；没有字幕的画面什么都出不来。
2. **翻译是草稿**：口语、省略、专名都可能错，发布前必须逐句复核。已知个例：#16「我拒绝被烧了这个事实」语法别扭，flash 版本反而更通顺。
3. **字体匹配是近似**：基于字形掩膜评分，不证明原字体；只改 `Fontname` / `Fontsize`，不改位置和颜色。
4. **独立事件的位置是推算的**：按 OCR bbox 反算，标题接在橙框下方、标签放在原文上方；多行标题的间距（`cn_line_h=78`）偏紧，可能需要手调。
5. **大字标签字号偏小**：原文 119px 的标签中文仍按 60 号排，需要按框算字号（未实现）。
6. **白字标题多一圈白边**：描边仍是「深内边 + 白外边」两层，白字时外层白边会显出来。
7. **放大与独立事件不可兼得**：`--ocr-zoom` 只裁字幕带，画面上方标题/标签会被裁掉（本片 11 条 → 2 条）。
8. **ASR 不改轴**：只出校验报告，不修切点、不改文本。
9. **exe 不含模型**：OCR 165MB + ASR 475MB，需要单独下载。
10. **批量是串行的**：并行会 OOM 或触发 API 限流。

---

## 附：本文涉及的关键文件

| 用途 | 路径（相对源码根） |
|---|---|
| CLI 入口与 21 个参数（工具链另有 21 个） | `cli.py` |
| 打轴引擎 | `engine.py` |
| OCR 文字层 | `text_layer.py` + `ocr_backend.py` |
| ASR 校验 | `asr_layer.py` |
| 翻译 | `translation_layer.py` + `tools/translate_master.py` |
| 样式匹配 | `style_match.py` + `tools/match_style.py` |
| 后嵌入 | `engine.embed_outline` + `tools/embed_outline.py` |
| 当前 GUI | `gui_app.py` |
| 旧 GUI（第一期） | `GUI.py` + `GUI_style.ui` |
| 视频类型 | `profiles/*.json`（7 个） |
| 字体白名单 | `config/font_library.json`（4 个，全 OFL-1.1） |
| 打包配置 | `AutoSubtitle.spec` |
| 自测 | `tests/selftest.py`（246 项） |
