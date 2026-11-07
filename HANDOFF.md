# HANDOFF · AutoSubtitle 接手入口

> **新接手的 AI：先读本文件。** 本文件放在工作区根目录，就是为了让「只读工作区」也能完整接手。
> 最后更新：2026-11-08（第三十八轮·**固定用户认可的五请求翻译基线并建立独立仓库**：`翻译修复验证版.master.ass` 原样入 `baselines/accepted_translation/`，SHA-256 `ec187084…299255`；新权威源码为工作区内 `AutoSubtitle_New`，私有远端 `https://github.com/kaminarimegumin/AutoSubtitle-New`，533 自测与默认打轴完整哈希零退化。GUI 适配和后续改进暂停。清理备份已完成但回收站 API 被安全策略拦截，原文件尚未移除。上一轮：第三十七轮参考译文对照）

## 0. 新会话开场白（可整段复制给新 AI）

> 把下面代码块整段粘进新对话即可。**易变信息（自测项数、CER、开关、下一步顺序）一律以本文件第 2 / 8 节为准**；代码块里的「当前状态速览」只是让新助手一上来有上下文，不取代第 2 / 8 节，也不构成第 N 份要维护的权威文档。第二十轮交接补充已把 M3 实施入口、报告路径与关键坑补进自包含版本（换对话后看不到历史截图 / 消息也能接手）。

```text
你是接手 AutoSubtitle 项目的新助手。请严格按下面顺序读取文件，读完再回答，
不要凭常识猜测，也不要一上来就改代码。
【必读，按顺序】
1. C:\Users\神成惠\Desktop\AutoSubtitle\AutoSubtitle_New\HANDOFF.md
   ← 接手入口：状态表(第2节)/路径(第3节)/环境(第4节)/命令(第5节)/
     已知坑(第6节)/记录规则(第7节)/下一步(第8节)。易变信息一律以它为准。
2. C:\Users\神成惠\Desktop\AutoSubtitle\AutoSubtitle_New\docs\对话交接_AutoSubtitle.md
   ← 一期十三轮完整技术细节与结论
3. C:\Users\神成惠\Desktop\AutoSubtitle\AutoSubtitle_New\docs\AutoSubtitle_二期调研与计划.md
   ← 第 10–12 节是 M0/M1/M2 调研与实施；重点 12.7 CER 抽检、
     12.10 真值收尾、12.11 多帧实验与放大开关；第 13 节是 M3；
     第 14 节是 M4 DeepSeek API 与 M5 样式库实施/验收；
     第 18 节是免费翻译 API，第 19 节是 OCR 性能定位与加速（第三十二轮），
     第 20 节是 OCR 识别漏句修复（第三十三轮）
4. C:\Users\神成惠\Desktop\AutoSubtitle\AutoSubtitle_New\docs\CHANGELOG.md
   ← 倒序，最上面是最近一轮（条目里的自测数是当时值，别照抄）
5. C:\Users\神成惠\Desktop\AutoSubtitle\.workbuddy\memory\MEMORY.md
   与按日期最新的日志（当前 2026-11-07.md；另有 2026-11-06.md）
注意：C:\Users\神成惠\WorkBuddy\2026-11-06-05-25-48\ 下的同名文档
是「历史快照、不再维护」，只作参考。状态一律以工作区 HANDOFF.md
和 docs\ 下的权威文档为准；若发现文档互相矛盾，请明确指出矛盾点。
【项目一句话】给画面里已经烧录的日文字幕自动打时间轴、抄录原字幕颜色，
产出 ASS 母版与成品。不是 OCR 译制，也不是语音转写。桌面 AutoSubtitle.exe
从未改动，改造都在源码副本：
C:\Users\神成惠\Desktop\AutoSubtitle\AutoSubtitle_New
【当前状态速览（截至 2026-11-07 第二十一轮收尾，细节以 HANDOFF 第 2/8 节为准）】
- 一期、M0、M1、M2、M3、M4、M5 全部完成并验收；新版 GUI 已接入，
  新版 exe 已打包并冒烟通过。桌面旧 AutoSubtitle.exe 仍未改动。
- M2：本地 OCR 文字层（默认关）+ 20 段人工真值 CER 5.41%（10/185 字符）；
  --ocr-zoom 字幕带 2× 放大后本片 3.78%（7/185）。多帧投票实测几乎无效
  （漏检是系统性的，同段 7 帧每帧都漏），别重复做这个实验。
- M3：whisper.cpp 1.9.5 + ggml-small（均 MIT），--asr 只生成独立 JSON、不改时间轴；
  本片 19/20 画面段匹配、17 对齐组，起止偏差中位均 -0.50s，ASR/人工文本
  CER 15.06%（25/166），真实缓存注入漏句可检出。这与 M2 的 OCR CER 不是同一指标。
  权威报告在源码 tests/real/m3_asr_result.json，工作区副本 M3_ASR校验报告.json。
  Windows 中文模型绝对路径会崩溃：必须 cwd=models/whispercpp + 相对 ggml-small.bin。
- M4：用户明确选择 DeepSeek API，已完成真实 20 行日译中：20 翻译 / 12 跳过
  （独立标题、标签、效果字、占位文本），32 个母版事件前九列逐字不变，
  成品 64 行；重复运行复用已有完整产物、不再调用 API（外部 API 非确定性）。
  台词会发送第三方（报告写 third_party_api），认证错误已脱敏。
  **.env 中的 Key 必须用双引号包围**，否则 python-dotenv 解析异常导致 401
  （用户第二十一轮踩过，加引号即 200）。
  ⚠️ 第三十一轮起默认翻译后端已换成免费链：`--provider auto`（默认）有
  ZHIPU_API_KEY 用智谱 GLM-4-Flash，否则零 Key 谷歌翻译；DeepSeek 必须
  显式 `--provider deepseek` 才会调用。详见本文第 2 节状态表与第 5 节命令。
- M5：独立 tools/match_style.py + style_match.py 已完成实片验收；20/20 段、
  4 个 OFL 字体无警告，最佳 Source Han Sans CN Heavy（0.324493）、字号中位 60，
  样式副本 32→64 行，libass 对照已生成。所有样式结果仍需人工复核。
- 桌面交付：…核对用.ass、…全字幕.master.ass + .ass、…中文草稿.master.ass + .ass、
  M3_ASR校验报告.json / M4_翻译复核报告.json / M5_样式匹配报告.json / M5_渲染对比.png。
  第二十五轮清理：`…样式匹配.master.ass + .ass` 属纯流程中间态，已删（备份见
  `_e2e_20261107\中间态ass_清理备份_20261107.zip`）；当前最终中文成品是
  `成品_中文_位置改版.ass`（pro/low 版，62 行）+ `预览_中文成品_位置改版.mp4`。
- 新版程序：Desktop\AutoSubtitle\AutoSubtitle_新版\AutoSubtitle.exe（onedir，
  无参数启动 GUI，带参数等同 CLI）。捆绑 profiles/config/fonts/static，
  不含 models（1.8G），所以 exe 内的 OCR/ASR 需要另行放置模型目录。
- 增强开关 --ocr / --review / --extra-events / --ocr-zoom / --asr 全部默认关闭；
  --ocr-frames N 是数值参数（默认 2，只在 OCR 分支有意义）。
  **第二十三轮起中文一律排在原文之外**（台词 `{\an2\pos}` 到原文上方、
  标题接在原文块下方、标签放原文上方），可由 profile 的 `ocr.cn_gap` /
  `ocr.cn_line_h` 调间距与行距。246 项自测全过；默认母版 SHA256
  `398c9ffc…a723d`、成品 `1ab2c01c…149ce`（取代第二十二轮的
  `343c54f5…` / `d9ea0b69…`），新版 exe 跑同一输入产出与之一致。
  **第二十四/二十五轮：翻译引擎**。`translate_master.py --effort none|low|high|max`，
  **默认 `deepseek-v4-pro` + `low`**（第二十五轮横评后改的）；`none` 实测 2.1s / 145 token，
  `high` 19.8s / 2568、`max` 53.2s / 7649（同一份 31 行母版）。
  ⚠️ `.env` 里的 `DEEPSEEK_MODEL=deepseek-flash` 会**覆盖代码默认值**，换模型先改这里。
- 第二十二轮已完成交付前全链路测试：修掉「--extra-events 独立事件没有画面坐标」
  与「exe 控制台乱码」；第二十三轮把独立事件从「叠在原文上」改成
  「标题接下方、标签放上方」并按各自检测框取色。新 exe 已部署到
  Desktop\AutoSubtitle\AutoSubtitle_新版\（旧包备份为 …_备份_20261107_0841）。
  独立事件与原片烧录字仍会重影，属 ASS 叠加层固有限制，不是 bug。
- 队首：二期已全部收尾。剩余可选项只有「exe 内置模型」「真实 OP 片源验收」
  「M4 译文人工精修」「中文行描边 / 间距微调」；开工前先问用户。

【铁律，别推翻】
- 能不造轮子就不造轮子；先解决当前问题，再动其它。
- 任何改动后必跑 .venv/Scripts/python.exe tests/selftest.py；
  改 TextLayer.apply() 先跑 2 段真视频冒烟，别直接等 6 分钟实片。
- 绝不 pip install opencv-python：会覆盖 opencv-python-headless 4.14 的
  cv2 目录，取色与 BT.601→BT.709 结论全失效。装视觉依赖一律 --no-deps
  或独立 venv，装完立刻查 cv2.__version__ 并跑自测。
- 默认路径必须零退化：roi.mode=fixed、ocr.enabled=false 是默认，
  新能力一律做成默认关闭的开关；改动后验证产物逐字节一致。
- OCR 不引入大模型 / VLM / 在线 API：OCR 是本地 rapidocr-onnxruntime +
  ONNX 模型，后处理纯 str.replace；别为追 CER 硬加猜测规则或接在线 LLM。
  M4 是用户第二十一轮明确选择的例外：翻译台词走第三方 API，密钥不得入库。
  第三十一轮起默认改用免费服务（智谱 GLM-4-Flash / 零 Key 谷歌），
  DeepSeek 变成显式指定的付费档；OCR 本身仍严禁引入任何大模型 / 在线 API。
- 翻译只改 xxx.master.ass，最后 tools/embed_outline.py 后嵌入；
  Aegisub 灰风宏不幂等，Python 工具幂等。
- 许可证只用 Apache-2.0 / MIT / BSD，避开 GPL / AGPL / CC-BY-NC。
- 既有结论别重做：色彩空间换算、白环孔洞取色、三层描边后嵌入、
  动态 ROI 只平移 y 保持框高、短语气词熄灭阈值下限。
- 每完成一步必须四处同步记录：CHANGELOG 追加 + 权威文档更新 +
  memory 当日日志追加 + HANDOFF 第 2/8 节更新。用户随时会换 AI，
  记录必须能让下一个助手直接接手。
【读完后先做这三件事，等我确认再改代码】
1. 用 5–8 行复述你对项目、当前状态、下一步的理解；
2. 列出你打算先做的 1 个最小改动，以及怎么验收它没破坏一期成果；
3. 指出文档里任何你认为过时或自相矛盾的地方。
```

## 1. 这个项目是什么

给**画面里已经烧录的日文字幕**自动定时间轴、抄录原字幕颜色，输出可填中文翻译的 ASS 母版 + 可直接挂播放器的成品。不是 OCR 译制、不是语音转写；M2 起有**可选** OCR 文字层（`--ocr`，默认关闭），只回填台词文本，不取代画面时间轴。

- 桌面 `AutoSubtitle.exe` 是 GitHub `Echoosx/AutoSubtitle` 的 **PyInstaller 成品，从未改动**。
- 所有改造在**工作区之外的源码副本**里：`C:\Users\神成惠\Desktop\AutoSubtitle\AutoSubtitle_New`（git 仓库）。
- 用户明确要求：**能不造轮子就不造轮子**；**先解决问题再动其它**；**每一步都要记录和存档**。

## 2. 当前状态（一眼看清）

| 阶段 | 状态 |
|---|---|
| 一期：重构引擎 / 竖屏适配 / 取色 / 色彩空间 / 三层描边 / 灰风式后嵌入 / 修漏字幕 | ✅ 完成 |
| 二期 M0：OCR 与 HSV 基线实测 | ✅ 完成 |
| 二期 M1：动态字幕带 ROI（解决「字幕高度一变就失效」） | ✅ 完成并验收 |
| 二期 M2：文字层 | 🟢 **全部完成并收尾**：选型 / 文字层接入 engine / 分类标记 / 小假名长音后处理 / 人工 CER 抽检 / 独立非对白 ASS 事件 / 低置信复核通道（第十六轮）；**第十八轮**：20 段 CER 真值核对完成（**CER 5.41%**）+ 全画面字幕按 bbox 定位；**第十九轮**：效果字「あ」补齐（f11–f16 / 0.46–0.71s）+ 多帧投票 / 多帧平均实测 → 接入 **`--ocr-zoom` 字幕带放大开关（本片 CER 5.41% → 3.78%）**。`--ocr` / `--review` / `--extra-events` / `--ocr-zoom` 全部可选、**默认关闭**；`--ocr-frames N` 为数值参数（默认 2）。详见第 8 节与计划书 12.10 / 12.11 |
| 二期 M3：ASR 声音校验 + 句级偏差基线 | ✅ **完成并验收（第二十轮）**：whisper.cpp 1.9.5 + ggml-small；`--asr` 默认关，只写独立 JSON；19/20 画面段匹配、注入漏句检出、ASS 开关前后逐字节不变。详见计划书第 13 节 |
| M4 自动翻译 | ✅ **完成真实 API 验收（第二十一轮）**：DeepSeek Chat Completions；20 翻译 / 12 跳过、前九列逐字不变、成品 64 行；重复运行复用已有产物不重复调用 API；报告 `third_party_api`，密钥不入产物 |
| M5 样式库匹配 | ✅ **完成实片与 libass 验证**：20/20 段、4 个 OFL 字体无警告；最佳 Source Han Sans CN Heavy、字号中位 60；独立报告与样式副本，需人工复核 |
| GUI 接入 | ✅ **完成**：`gui_app.py` 用 QThread 跑 `cli.run_one`，进度 / 取消 / 可读错误；无参数启动 GUI，带参数转 CLI；工作线程与取消语义有 9 项回归 |
| exe 重打包 | ✅ **完成**：`build_dist/AutoSubtitle/` 已交付到 `Desktop\AutoSubtitle\AutoSubtitle_新版\`；同输入产物与基线逐字节一致；**旧桌面 exe 未改动** |
| OP 真实帧验证 | ⚠️ **当前实片无适用 OP**（profile 无 OP 配置、缓存相关哈希全零）；已用真实 flag 配置补 6 项命中 / 阈值 / 限定类型 / 转场回归，真实 OP 片源验收需另找样片 |
| 交付前端到端测试（第二十二轮） | ✅ **完成**：全链路一次跑通；修 P1 独立事件缺画面坐标（改 `{\an5\pos}`）、P2 exe 控制台乱码；236 项自测、默认路径逐字节未变、新 exe 已部署。报告 `_e2e_20261107\端到端测试报告.md`，详见计划书第 15 节 |
| 中文排版改版（第二十三轮） | ✅ **完成**：台词中文移到日文**上方**（`{\an2\pos}` 底边 = 原文顶边 − 10），标题类独立事件接在标题块**下方**、标签类放原文**上方**，独立事件按各自检测框取字心色；239 项自测、实片抽帧比对通过，新 exe 已部署（旧包 `…_备份_20261107_0841`）。详见计划书第 16 节 |
| 翻译思考档位（第二十四轮） | ✅ **完成**：`translate_master.py --effort none/low/high/max`；报告记录 `reasoning_effort`；四档实跑 2.1s/145 → 19.8s/2568 → 53.2s/7649 token，`none` 已单跑一次 31 行全通过。详见计划书第 17 节 |
| 翻译默认换 pro+low（第二十五轮） | ✅ **完成**：8 组合横评（flash/pro × 四档）发现标题「紙を最後に」flash 四档全错、pro 四档全对，4:0 跨档位一致；成本差不到一分钱。默认改 `deepseek-v4-pro` + `--effort low`（`.env` 里的 `DEEPSEEK_MODEL` 也要改，否则覆盖默认）。pro/low 实片成品 31 行中文 62 行，已交付并覆盖桌面预览。246 项自测。详见计划书第 17.6 节 |
| 前端改版规格（第二十六轮） | ✅ **规格已交付，待外部开发**：用户确认 `成品_中文_位置改版.ass` 效果满意，下一步重写 GUI。已盘点旧 exe（`GUI.py` 478 行，只覆盖打轴一步）与新 exe（`gui_app.py` 269 行，21 个 CLI 参数只接 11 个），产出 `docs/GUI_功能规格.md`：**51 个功能项**（A 输入 4 / B 打轴 9 / C 文字层 8 / D ASR 3 / E 翻译 11 / F 样式 5 / G 出片 6 / H 诊断 5）+ 六步流水线界面结构 + 文件命名链 + 可直接抄的接口契约 + 12 条交互硬约束 + **5 个需后端补的接口**（OCR boxes 侧车 / `burner.py` / `env_check.py` / `options.py` / 打包路径解析）+ P0/P1/P2 分期 + 逐条验收清单；**第二十六轮补记：三项产品决策已定稿**（见下一行） |
| 前端规格 · 三项产品决策（第二十六轮补记） | ✅ **已定稿**：① 批量队列第一批不做，但内部必须用「长度恒为 1 的项目列表」模型预留架构（禁止全局单例）；② 翻译标题/标签默认开并与 C5 联动（C5 关闭时 E6 自动禁用置关，`--ocr-zoom` 时提示 11→2 行）；③ 旧前端只恢复样式表编辑器（带时间戳备份 + 常驻影响警告），颜色配置 / 选图取色不做。**两处口径校准**：`cli.py` 实为 21 个参数（三段工具链另 21 个，合计 42，别写 26）；GUI 默认 `parako_vertical` 与 CLI 默认 `flag` 是有意差异，文档明写禁止对齐。后端先补 boxes 侧车 + `burner.py` 两个硬阻塞，其余三项与第一批并行。已写入 `docs/GUI_功能规格.md` 新增 0.1 节，并同步 1.2 / 3.1 / A2 / B1 / E6 / H5 / 4.2 / 9 / 10 / 附录（903 → 931 行） |
| GUI v2 实现（第二十七轮） | ✅ **新界面已交付，独立入口、未覆盖旧 exe**：`<源码>\gui_v2.py`（约 1200 行，六步流水线 + 深色主题 + QThread 进度/取消 + 逐句复核表 + 产物清单 + 设置/预设/环境灯）；同时新增 `<源码>\options.py`（19 字段 `RunOptions`）、`env_check.py`（五项自检 + `app_root()`/`resource_root()`）、`burner.py`（中文路径烧录）。**顺带补上规格 8.2/8.3/8.4/8.5 四个后端缺口**，仅 8.1 boxes 侧车未落地（GUI 第 5 步按规格禁用并提示）。验证：246 项自测全过；`resolve()` 19 字段、`embed_outline` 20→40 行、2 秒中文路径烧录冒烟通过（0.8s / 576KB）；6 张 1420×900 界面截图在 `<工作区>\GUI_预览截图\`。**零退化**：未改任何现有模块，桌面 exe / 产物 / 基线未动 |
| 后端增强（第二十八轮） | ✅ **完成**：面向分发的三类修复。① 识别层短时长 / 短文本不再漏检（`engine.py` 短亮段相对判据 + presence 组边界硬保留；`text_layer.py` 短文本投票回退 + 短段逐帧取样）；② 新增 `subtitle_context.py`：中文断句行数跟随原文、每行字数按原文长度比例分配、可选按事件时长收紧，所有 `\N` 留在同一 Dialogue 内、前九列与时间码逐字不动；③ 上下文翻译：段落级 + 条目级前后完整原句进 prompt，按唯一 id 返回，`MasterTranslator` 三态自动回退、缓存键含上下文参数。`tools/translate_master.py` 新增 5 个参数（默认 `--context-window 2`，`0` 回退旧版）。**CLI 21 个参数不变，前端 / exe 一律未改**；未改任何 profile JSON（保护 `color_signature`）。验证：296 项自测全过、默认路径母版/成品 SHA256 与改动前逐字节一致、真实 32 行母版离线冒烟 32→32 事件且后嵌入 64 行；未调用真实 API。详见 CHANGELOG 第二十八轮 |
| 实片重跑与视频交付（第二十九轮） | ✅ **完成**：用第二十八轮新后端重跑第二支片 `豪運すぎて…#パラ高.mp4`（43.6s / 竖屏）全链路并**首次真实调用 DeepSeek**。41 段 → 57 行母版 / 114 行成品，OCR 41/41、低置信 1 段、独立事件 16 行；翻译 57 译 / 0 跳过 / 上下文 5 组，57→57 事件且前九列与时间码逐字一致。产物在 `<工作区>\交付_20261107_豪運\`（含特征缓存、母版、中文草稿、复核清单、后嵌入成品、标准版与对照版两个 mp4）。对照版把主对白 `\pos` y>1100 上移 70px 避开原片烧录日文字幕，便于看轴。**零代码改动**，GUI / exe / 桌面上午产物 / 默认路径基线未动；标题卡效果字仍叠日文、1 段低置信译文需人工复核。详见 CHANGELOG 第二十九轮 |
| 整句合并翻译（第三十轮） | ✅ **完成**：用户 5 张截图反馈「上下文不连贯 / 长句被切碎后孤立直译或整句覆盖 / 排查打轴遗漏」。排查结论：**无整句漏打轴**（presence 是 0.42–43.17s 单个亮段，41 条主字幕连续覆盖），真实问题是过切（32/41 条为无标点碎片、2 处重复、5 个极短段）与 OCR 漏字。根因是 `CONTEXT_SYSTEM` 明写「严禁合并 items」、翻译单元仍是单条。修复：`subtitle_context.py` 新增 `needs_merge` / `build_sentence_groups` / `joined_source`，按标点 + 终助词/接续形 + 间隔 + 组上限还原整句，同组 item 带 `group_ja`/`group_size`/`group_index` 且分批不拆散；prompt 改为「先整体理解整句再按段输出」；`normalize_context_result` 增加防整句覆盖校验；纯 ASCII 代号标签（PA/K/M）保留原文；`MasterTranslator` 新参数纳入缓存键，工具链默认开启、`--no-sentence-merge` 回退。验证：**316 项自测全过**、默认路径逐字节零退化、真实 57 行离线 57→57；真实 API 复跑 12 组 / 35 条碎片合并、51 译 6 跳，截图三句变为连读成句的四段中文。**CLI 21 参数不变、GUI / exe 未改**。产物 `交付_20261107_豪運\整句合并版.*`。详见 CHANGELOG 第三十轮 |

| **免费翻译 API（第三十一轮）** | ✅ **完成（实现 + 离线验证，未真实调用免费 API）**：用户要求「加免费的翻译 API」，拍板两个免费源都做且免费源设为默认。`translation_layer.py` 新增 `PROVIDER_PRESETS` / `resolve_provider` / `build_backend` / `GoogleTranslateBackend` / `split_group_translation` / `_loads_json`，并把 `DeepSeekBackend` 通用化为任意 OpenAI 兼容后端（**默认行为逐字不变**，能力开关决定不发 `response_format` / `reasoning_effort` / `thinking`，否则免费 LLM 会 400）。默认链 `auto`：有 `ZHIPU_API_KEY` → 智谱 GLM-4-Flash（永久免费），否则 → 零 Key 谷歌 gtx；**不会因检测到 `DEEPSEEK_API_KEY` 就走付费档**。谷歌档仍实现 `translate_context_batch`：先整句翻译 `group_ja` 再按原文片段长度比例切回各 id，切不开逐段回退，绝不整句覆盖。CLI 加 `--provider`，env_check 自检与 GUI 加服务下拉 / 修 `.env` 加载 bug / 文案中性化。验证：361 项自测全过（新增 45 项）、CLI 模拟 HTTP 端到端、GUI 离屏冒烟、默认打轴路径母版 `398c9ffc…a723d` / 成品 `1ab2c01c…149ce` 零退化。**换后端会重翻已有草稿（缓存键含 provider），先备份人工复核过的译文**。详见 CHANGELOG 第三十一轮 |
| **OCR 提速（第三十二轮）** | ✅ **完成**：用户「我感觉OCR太慢了」。量化定位：默认 32 线程 `det 0.87s + rec 2.53s = 3.50s/帧`，16 线程 2.40s（各档文本/置信度 md5 完全一致），裁字幕带反而更慢、随机 seek 仅 0.08s → 瓶颈是 rec 推理次数。新增 `ocr_backend.default_threads()` / `_patch_session_threads()`（默认 `min(16, cpu_count)`，`AUTOSUBTITLE_OCR_THREADS` 覆盖）与 `ocr_cache.py` 的 `FrameCache`（只缓存识别结果，键含视频指纹 / zoom / 阈值 / 版本，读损坏与写失败静默回退，`AUTOSUBTITLE_OCR_CACHE=0` 关闭）；`text_layer.apply()` 按帧号先查缓存，**只在真实 OCRBackend 上启用**，注入 reader 的自测契约不变。实片（20 段 / 40 帧）：改前模拟 250.8s → 首跑 126.0s（-50%）→ 重跑 4.1s（-98%），三次 ASS SHA256 同为 `860ec10f…`；402 项自测全过（新增 41 项）、默认路径 `398c9ffc…` / `1ab2c01c…` 零退化。**CLI 21 参数 / profile JSON / GUI / exe / 模型均未改**。默认 `frames_per_segment=2` 未动（改 1 可再省一半且第十九轮实测 CER 更好，但会变产物，用户可用 `--ocr-frames 1` 自行启用）。详见 CHANGELOG 第三十二轮与计划书第 19 节 |
| **OCR 识别漏句修复（第三十三轮）** | ✅ **完成**：用户 6 张截图指出「翻译仍被切碎」，提取日文后发现母版里「王」「資格」命中 **0 次** → **OCR 上游就漏了台词，不是翻译问题**。密集抽帧 28 帧确认 OCR 模型全读对（score 0.79–0.89），真实序列 5 条；engine 漏切 17.92 / 19.71s、误切 17.46s，旧 `TextLayer.apply()` 每段只投票出一条文本 → 段内其余台词被丢弃 + 产出重复。新增 `segment_split.py`（`stable_blocks` 按逐帧 pHash 稳定区间细分、`merge_adjacent_duplicates` 合并相邻重复、`colors_close` 主色容差），`text_layer.apply()` 只在真实 OCRBackend / `--ocr` 分支启用；**CLI 21 参数 / profile JSON / GUI / exe / 模型 / `OCR_TEXT_FIXES` 全未改**，`AUTOSUBTITLE_OCR_SPLIT=0` 回退。实片 17–22s 补回 `王の資格を` / `交換してくれ!`、全片相邻重复 3→0，母版 41→47 条对白（含独立事件 57→66 行）；整句合并离线分组正确拼出两句；**450 项自测全过**、默认路径 `398c9ffc…` / `1ab2c01c…` 零退化。产物 `交付_20261107_豪運\识别修正版.master.ass`（`c861df94…`），**未重跑翻译**（等用户给人工译文）。经全片审计 / 跨片验证 / 参数敏感性复验，确认对别的篇目不误伤（详见计划书第 20.5 节）。详见 CHANGELOG 第三十三轮与计划书第 20 节 |
| **全片上下文（第三十四轮）** | ✅ **完成**：每个翻译请求都带整片台本（含不翻译的标题 / 标签），超长片由 LLM 分块读完全片滚动归纳梗概；`--story-mode full\|summary\|off`，零 Key 谷歌档 `story_effective=false` 不假装生效。530 项自测、真实 66 行母版离线冒烟（`full_script` / 1635 字符 / 5 请求块 / 前九列逐行一致）；该轮**未调 API**，第三十五轮已补做真实调用。详见 CHANGELOG 第三十四轮、计划书第 21 节 |
| **整篇重翻与视频交付（第三十五轮）** | ✅ **完成（真实调用 DeepSeek 付费 API）**：用户拍板「用deepseek pro＋low 整篇重新翻译」，改口让模型整篇自己翻、**不做人工 override 回填**。先备份 `整句合并版.*` 与源母版到 `_备份_第三十四轮前\`（6 件），再以 `识别修正版.master.ass`（66 行 / 47 对白）跑 `--provider deepseek --model deepseek-v4-pro --effort low --story-mode full`：47 译 / 19 跳 / 14 组整句合并 / 39 碎片按 id 回切 / 5 请求块，`story_effective=true`、66→66 行、空译文 0、前九列与时间码逐行一致。**争议句纠掉「豪宅↔王位互换」误读**（那座豪宅和／王位资格／交换给我！／立刻从民众身边／想隐藏起来！），但 LLM 仍未明写「用手上的稻草换」，完全贴合用户口径仍需人工定译按 id 回填。`embed_outline` 66→132 行；对照版 y>1100 上移 70px（94 条，标题卡不动）；两个 mp4 各 43.61s；4 格抽帧确认中文在日文上方清晰可读。产物 `交付_20261107_豪運\全片上下文版.*`（母版 `ebb140e8…`）。**零代码改动**、530 项自测全过、默认路径 `398c9ffc…` / `1ab2c01c…` 零退化；既有产物一律未覆盖。详见 CHANGELOG 第三十五轮、计划书 21.5 |
| **翻译质量审计与最小修复（第三十六轮）** | 🟢 **诊断与验证稿完成，正式成品未替换**：源码 + 原帧确认五类根因：自动候选句边界错误、story 补足与禁令冲突、5 请求无中文统稿、19 个独立事件因 `include_extras=false` 跳过、OCR 错字进入翻译。`needs_merge()` 新增「ん＋だろう/でしょう」续接；prompt 允许自然语序与有限省略补足、禁止重复相邻事实并保持交换句「を」方向。原帧确认并仅在独立副本修正 5 处：`<れませか？→くれませんか？`、`100万以上る→100万以上する`（漏「す」，旧记录写漏「あ」有误）、`やつじゃんれ→やつじゃんそれ`、`<れか！→くれないか！`、`つしゃ!→っしゃ!`。真实 DeepSeek A/B：五请求与单请求验证稿均 57 译 / 9 跳，单请求版一致性更好但仍有措辞波动，**不是发布终稿**。533 自测全过，默认基线 `398c9ffc…` / `1ab2c01c…` 零退化，66 事件前九列不变。产物 `识别修正版_原帧校对.master.ass`、`翻译修复验证版*.master.ass|.json`；未后嵌入/烧录/覆盖旧成品。详见 CHANGELOG 第三十六轮、计划书 21.6 |
| **人工熟肉对照与翻译设计（第三十七轮）** | 🟢 **方向确认，未实施代码**：逐帧读完用户指定 `BV1eV476rEXm` / `BV1G74b6BEZi` 的烧录中文。发现当前「整句不重复切回 id」会让短尾帧只剩「吧…」，下一版应分离整句语义与逐 id 显示适配，允许受控 `split/repeat/progressive` 且原速可读；交换/所属/比较/推量/结果先定准，再处理中文语气和术语。参考稿有「土地→土壤」等偏差，不作硬编码或绝对真值。临时证据在 `_tmp_reference\`；零源码/配置/ASS/exe 改动，未调 API、未覆盖成品。详见 CHANGELOG 第三十七轮、计划书 21.7 |

> 2026-11-07 接手清理：已修正两份权威文档中仍把 M2 收尾 / 20 段 CER 核对列为当前待办的过期表述；仅改文档与记录，工程状态不变。

**当前产物**（**权威副本在源码仓库 `tests/real/`**；桌面副本只是交付便利，可能被移动或清理，以实际 `ls` 桌面 `*.ass` 为准）：
- **默认路径基线**：20 个 Dialogue 事件、占位文本「示范性字幕N」，与默认路径新产物逐字节一致。**第二十三轮起基线哈希变更**：母版 `398c9ffc…a723d`、成品 `1ab2c01c…149ce`（旧的 `343c54f5…` / `d9ea0b69…` 只对第二十二轮及以前有效）；权威副本 `_e2e_20261107/13_default_new.master.ass|.ass`，桌面那份**未替换**（避免动到第十五轮的 OCR 成品），需要时按命令重建即可。⚠️ 11-07 桌面那份一度消失，**第十六轮已按 SHA256 等价副本恢复**（哈希一致），此处旧记录里的「未擅自恢复」已作废；万一再消失可用 `cli.py -p parako_vertical -i "<视频>.mp4" --features tests/real/feat_final.npz --debug-text -o out.ass` 逐字节重建。
- **OCR 校正母版**：`tests/real/m2_ocr_sample_norm.master.ass`（20 事件、日语台词）；桌面副本 `…#パラ高.OCR识别.master.ass`。
- **OCR 校正成品**：`tests/real/m2_ocr_sample_norm.ass`（40 行物理行、三层描边已后嵌入、日语台词）；桌面副本 `…#パラ高.ass`，与视频同名、播放器可自动加载，但会与画面里已烧录的原日文字幕**重叠显示**（正常用法是填中文译文后替换）。
- 第十五轮桌面这两份 OCR 副本一律**新增、不覆盖基线**；第十六轮已按 SHA256 等价副本恢复一度消失的基线母版，并新增权威样例 `tests/real/m2_ocr_sample_extra.master.ass|.ass|.review.txt`（20 对白 + 11 独立非对白事件 / 成品 62 行 / 人工复核清单）。raw 对照样例 `m2_ocr_sample.master.ass` 保留未动。
- **第十九轮真值交付**（桌面 + 源码权威副本 `tests/real/`）：`…核对用.ass` / `m2_cer_review.ass`（20 主 + 11 独立 + 1 效果字 = **32 行**，白字分层不重叠）；`…全字幕.master.ass` / `m2_full_truth.master.ass`（32 行，全部 `{\an5\pos}` 按画面坐标定位，填中文译文用）与同名 `.ass` 成品（**64 行**，后嵌入）。「あ」独立事件 `0:00:00.46–0:00:00.71`、`\pos(539,1265)`。预览 `效果字_核对版预览.png` / `效果字_正式版预览.png`。第十九轮另存档放大实片样例 `tests/real/m2_zoom_sample.master.ass|.ass`（22 行事件 / 44 行成品；因放大只裁字幕带，独立事件只剩 2 行，见第 6 节第 17 条）。
- **第二十轮 M3 报告**：源码权威 `tests/real/m3_asr_raw.json` / `m3_asr_result.json`；工作区副本 `M3_ASR校验报告.json`（逐字节一致）。含逐段 / 合并组起止偏差、漏句候选、ASR 对人工文本 CER、注入漏句验收；不写 ASS。
- **第二十一轮 M5 产物**：源码权威 `tests/real/m2_full_truth.master.m5.style.json`、`m2_full_truth.master.m5.styled.master.ass|.ass`、`m5_render_compare.json|.png`；独立副本，不覆盖默认或全字幕产物。桌面交付 `…样式匹配.master.ass|.ass`、`M5_样式匹配报告.json`、`M5_渲染对比.png`。
- **第二十一轮 M4 产物**：源码权威 `tests/real/m2_full_truth.zh-CN.draft.master.ass`（20 行中文、32 事件）、`m2_full_truth.zh-CN.draft.ass`（成品 64 行）、`m2_full_truth.zh-CN.draft.json`（逐句对照 + 跳过原因）；桌面交付 `…中文草稿.master.ass|.ass`、`M4_翻译复核报告.json`。**旧 M2M100 草稿已被这份 DeepSeek 结果覆盖，不要再当作并行方案。**
- **第二十二轮端到端产物**（`Desktop\AutoSubtitle\_e2e_20261107\`）：`01_default.master.ass|.ass`（零退化对照）、`05_full.master.ass`（31 行带坐标）、`05_full.ass`（62 行）、`05_full.review.txt`、`05_full.asr.json`、`05_full.zh-CN.draft.master.ass`、`05_full.zh-CN.draft.json`、`05_full.zh-CN.draft.master.m5.styled.master.ass|.ass`（**中文成品**）、`03_preview_cn.mp4`（烧录预览）、`对照_整帧_原片vs中文.png`、`对照_字幕带_原片vs中文.png`、`端到端测试报告.md`。均为本轮验证产物，**不替代 `tests/real/` 权威样例**（旧 `m2_ocr_sample_extra.*` 仍是无 `\pos` 的第十六轮历史样例，`build_truth_ass.py` / `m2_multiframe_exp.py` 依赖它，暂不覆盖）。

## 3. 关键路径

| 用途 | 路径 |
|---|---|
| 工作区（本文件所在） | `C:\Users\神成惠\Desktop\AutoSubtitle` |
| 改造源码 / git 仓库 | `C:\Users\神成惠\Desktop\AutoSubtitle\AutoSubtitle_New` |
| 隔离环境 | `<源码>\.venv\Scripts\python.exe` |
| 实片（1080×1920 / 24fps / 732 帧 / 30.5s） | `C:\Users\神成惠\Desktop\紙を最後に破った人が負け #パラ高.mp4` |
| 详细交接（权威） | `<工作区>\docs\对话交接_AutoSubtitle.md` |
| 二期调研与计划（权威） | `<工作区>\docs\AutoSubtitle_二期调研与计划.md` |
| 逐步工作记录 | `<工作区>\docs\CHANGELOG.md` |
| 工作区记忆 | `<工作区>\.workbuddy\memory\MEMORY.md` + 当日日志 `YYYY-MM-DD.md`（当前 `2026-11-07.md`，另有 `2026-11-06.md`） |
| M2 OCR 后端 | `<源码>\ocr_backend.py` |
| M2 文字层 / 文字后处理 | `<源码>\text_layer.py`（`normalize_ocr_text()` / `OCR_TEXT_FIXES`） |
| M3 ASR 校验层 | `<源码>\asr_layer.py`；下载工具 `tools\fetch_asr_models.py`；实片基线 `tests\real\m3_asr_baseline.py` |
| M3 程序与模型（不入库） | `<源码>\models\whispercpp\` ← `python tools/fetch_asr_models.py --files binary,model` |
| M4 DeepSeek API 翻译 | `<源码>\translation_layer.py`；`<源码>\tools\translate_master.py`；密钥示例 `.env.example`，真实 `.env` 不入库 |
| M5 样式库匹配 | `<源码>\style_match.py`；`<源码>\tools\match_style.py`；字体白名单 `config\font_library.json`；实片入口 `tests\real\m5_style_baseline.py` |
| 新版 GUI | `<源码>\gui_app.py`（`MainWindow` / `EngineWorker`）；入口 `<源码>\main.py`（无参数 GUI，带参数 CLI） |
| **GUI 功能规格（第二十六轮，给外部开发者）** | `<工作区>\docs\GUI_功能规格.md` —— 51 个功能项、六步界面结构、文件命名链、接口契约、12 条交互硬约束、5 个待补后端接口、P0/P1/P2 分期、验收清单（931 行，含 0.1 已确认决策） |
| **GUI v2（第二十七轮，新界面）** | `<源码>\gui_v2.py`（独立入口：`.\.venv\Scripts\python.exe gui_v2.py`；`--demo` 预览、`--shots-dir <目录>` 离屏导出截图）；配套 `<源码>\options.py` / `env_check.py` / `burner.py`；截图 `<工作区>\GUI_预览截图\GUI_1…6_*.png` |
| **后端增强（第二十八轮）** | `<源码>\subtitle_context.py`（ASS 条目结构化 / 段落上下文 / 断句换行同步 / 编排，纯逻辑）；`<源码>\translation_layer.py`（`translate_context_batch` + `MasterTranslator` 三态）；`<源码>\tools\translate_master.py`（5 个新参数）；`<源码>\tests\context_checks.py`（50 项新断言）。配置在 `detect.short_segments`（代码内置默认，profile JSON 未改） |
| **免费翻译后端（第三十一轮）** | `<源码>\translation_layer.py`（provider 预设 / 工厂 / 谷歌零 Key 后端 / 通用化 Chat 后端）、`<源码>\tools\translate_master.py`（`--provider`）、`<源码>\env_check.py`（按服务自检）、`<源码>\gui_v2.py`（服务下拉 + 设置）、`<源码>\tests\free_backend_checks.py`（45 项）；`.env` 配置示例见 `docs\AutoSubtitle_二期调研与计划.md` 第 18.3 节，真实 `.env` 不入库。默认翻译免费链，DeepSeek 需显式指定 |
| **OCR 加速（第三十二轮）** | `<源码>\ocr_backend.py`（ONNX 线程补丁）、`<源码>\ocr_cache.py`（新增 `FrameCache`）、`<源码>\text_layer.py`（`apply()` 按帧号走缓存）、`<源码>\tests\ocr_cache_checks.py`（41 项）。环境变量：`AUTOSUBTITLE_OCR_CACHE=0` 关缓存、`AUTOSUBTITLE_OCR_CACHE_DIR` 改目录、`AUTOSUBTITLE_OCR_THREADS` 指定线程（默认 `min(16, cpu_count)`）。缓存默认在 `%LOCALAPPDATA%\AutoSubtitle\ocr_cache\`，可整目录删除 |
| **OCR 识别修正（第三十三轮）** | `<源码>\segment_split.py`（新增纯逻辑）、`<源码>\text_layer.py`（`apply()` 预拆分 / `_frames_for` 代表帧 / 结尾合并 / report 统计）、`<源码>\tests\segment_split_checks.py`（48 项）；配置在 `DEFAULTS['segment_split']`（代码默认，profile 未改），`AUTOSUBTITLE_OCR_SPLIT=0` 关闭。产物 `<工作区>\交付_20261107_豪運\识别修正版.master.ass` |
| **全片上下文（第三十四轮）** | `<源码>\subtitle_context.py`（`STORY_DEFAULTS` / `build_story_script` / `translate_master_with_context(story=...)` 与 7 个 report 字段）、`<源码>\translation_layer.py`（`CONTEXT_SYSTEM` 全片说明 / `extract_story` / `DeepSeekBackend.summarize_story` / `_chat(json_mode)` / `MasterTranslator` 三参数与缓存键）、`<源码>\tools\translate_master.py`（3 个 `--story-*` 参数）、`<源码>\tests\story_context_checks.py`（80 项）。默认 `--story-mode full`；`off` 一键回退。零 Key 谷歌档 `story_effective=false`，不假装生效 |
| 新版 exe（已交付） | `<工作区>\AutoSubtitle_新版\AutoSubtitle.exe`（onedir，另有 `_internal`；**第二十二轮已换为含定位修复 + 编码修复的包**，旧包备份 `AutoSubtitle_新版_备份_20261107_0802\`） |
| 端到端测试产物与报告（第二十二轮） | `<工作区>\_e2e_20261107\`（预览 mp4、两张对照图、各级 ASS / JSON、`端到端测试报告.md`、`make_compare.py`） |
| 打包配置 | `<源码>\AutoSubtitle.spec`（datas 含 profiles/config/fonts/static；**不含 models**） |
| M2 OCR 样例（raw / 校正后，供 CER 抽检） | `<源码>\tests\real\m2_ocr_sample.master.ass` / `m2_ocr_sample_norm.master.ass` |
| PP-OCRv5 模型（**不入库**，换机器重取） | `<源码>\models\ppocrv5\` ← `python tools/fetch_ocr_models.py --files rec,dict` |
| 灰风字幕组 Aegisub 宏 | `D:\Aegisub\aegisub-portable\automation\autoload\multiborder.lua` |

> ⚠️ 源码上级目录 `WorkBuddy\2026-11-06-05-25-48\` 下的同名文档是**历史快照**（顶部已加指针），不再维护。请以工作区 `docs\` 为准。

## 4. 环境与硬约束

- Python **3.13**；`opencv-python-headless 4.14.0.94`、NumPy 2.5.4、`rapidocr-onnxruntime 1.2.3`、onnxruntime 1.31.1。
- 🚨 **绝对不要 `pip install opencv-python`**：它会覆盖 headless 的 `cv2` 目录，把 cv2 换成 5.0，所有已验证的取色 / BT.601→709 结论立刻失效。装视觉依赖一律 `--no-deps` 或独立 venv，装完立刻 `python -c "import cv2; print(cv2.__version__)"` 并跑自测。
- 色彩空间：视频是 `bt709`，cv2 解码按 BT.601 → 写进 ASS 前必须 `convert_bgr_space()` 换算；**切点用的 HSV 阈值仍在 cv2 域标定**。
- 字幕是「彩色字心 → 黑色细内边 → 白色粗外边」三层；母版只写 `\c`，边框由样式表 `#1/#2` 最后后嵌入。**post 模式调 bord 必须同步改 `config/parako_vertical.txt`，只改 profile 不生效**。
- `roi.mode` 默认 `fixed`（无 OCR 快速路径）；`dynamic` 才启用动态字幕带。
- 许可证：只用 Apache-2.0 / MIT / BSD；避开 GPL / AGPL / CC-BY-NC（将来要打包分发）。

## 5. 常用命令（在源码目录执行）

```bash
V=".venv/Scripts/python.exe"
$V tests/selftest.py                       # 533 项断言，任何改动后必跑
$V cli.py -p parako_vertical -i "<视频>.mp4" --ocr --debug-text -o out.ass   # 可选：OCR 文字层（第三十三轮起默认启用段内细分，AUTOSUBTITLE_OCR_SPLIT=0 回退旧行为；提速后首跑约 126s、缓存命中约 4s）；ocr.normalize_text=false 回退未校正原文
$V cli.py -p parako_vertical -i "<视频>.mp4" --ocr --review --extra-events -o out.ass   # 额外出 out.review.txt + 非对白独立事件（两个开关默认关）
$V cli.py -p parako_vertical -i "<视频>.mp4" --ocr --ocr-zoom --ocr-frames 3 -o out.ass  # 第十九轮：字幕带 2× 放大（本片 CER 5.41%→3.78%）；默认关，关掉时产物逐字节不变
$V tests/real/m2_multiframe_exp.py --eval-only   # 用缓存离线复算多帧投票/平均策略（加新策略不必重跑 OCR）
$V tests/real/m2_preproc_exp.py --eval-only      # 放大 / 低阈值对照
$V tests/real/m2_combo_exp.py --eval-only        # 放大 + 多帧组合对照
$V cli.py -p parako_vertical -i "<视频>.mp4" --debug-text --quiet
$V cli.py -p parako_vertical -i "<视频>.mp4" --features tests/real/feat_final.npz --debug-text --quiet
$V cli.py -p parako_vertical -i "<视频>.mp4" --roi-mode dynamic --dry-run
$V tools/embed_outline.py "<母版>.master.ass" --check
$V tests/real/color_diff.py                # 20 段显示域 ΔE（应 ≤1.4）
$V tests/real/missing_probe.py             # 漏字幕回归（依赖桌面基线 master.ass）
$V tests/real/m1_shift_test.py             # 字幕带 +400px 扰动验收
AUTOSUBTITLE_ASS="<默认路径成品>.ass" $V tests/real/post_embed_check.py   # 桌面同名 .ass 被换成 OCR 成品时，显式指向默认路径成品
$V tools/fetch_ocr_models.py --files rec,dict   # 换机器后重取 M2 OCR 模型（约 165MB）
$V tools/fetch_asr_models.py --files binary,model  # 第二十轮：重取 whisper.cpp + ggml-small（约 475MB）
$V cli.py -p parako_vertical -i "<视频>.mp4" --features tests/real/feat_final.npz --asr --debug-text -o out.ass  # M3：额外写 out.asr.json，不改 ASS
$V tests/real/m3_asr_baseline.py             # M3 真值基线 + 真实缓存注入漏句
$V tests/real/m3_asr_baseline.py --eval-only # M3 离线复算，不启动 ASR
# M4 翻译（第三十一轮起默认免费链；台词只发所选服务，输出独立草稿与报告）
#   auto（默认）：有 ZHIPU_API_KEY → 智谱 GLM-4-Flash 永久免费；否则零 Key 谷歌 gtx
#   DeepSeek 是付费高质量档，必须显式指定；所有 Key 只放 .env，值必须加双引号
$V tools/translate_master.py "<母版>"                                 # 默认免费链
$V tools/translate_master.py "<母版>" --provider zhipu                 # 强制智谱免费 LLM
$V tools/translate_master.py "<母版>" --provider google --base-url "<兼容端点>"  # 零 Key 档换端点
$V tools/translate_master.py "<母版>" --provider deepseek --effort low  # 原默认行为（付费）
$V tools/translate_master.py "<母版>" --context-window 0               # 免费 LLM 不服从 JSON 时回退逐句
$V tools/translate_master.py "<母版>" --no-sentence-merge                # 关闭整句合并
# 第三十四轮起默认每个请求都带整片台本（story_mode=full）
$V tools/translate_master.py "<母版>" --story-mode summary               # 长片：LLM 通读全片后归纳片级梗概
$V tools/translate_master.py "<母版>" --story-max-chars 20000            # 长片仍要逐字全片台本
$V tools/translate_master.py "<母版>" --story-mode off                   # 回退第三十三轮局部窗口
$V tests/real/effort_probe.py --models flash,pro --levels none,high,max      # 横评：耗时 / token / 逐句译文
$V tools/embed_outline.py tests/real/m2_full_truth.zh-CN.draft.master.ass  # 仅人工复核后执行
$V tests/real/m5_style_baseline.py           # M5 实片字体评分 + 独立样式母版
$V tools/embed_outline.py tests/real/m2_full_truth.master.m5.styled.master.ass
$V tests/real/m5_render_compare.py           # M5 libass 同帧样式对照（非默认基线对照）
$V tests/real/m2_ocr_bench.py --only v3det_v5rec   # M2-1 选定配置横评
$V tests/real/m2_text_layer.py             # M2-2 20 段逐句日文文本（约 2 分钟）
$V tests/real/cer_truth_sheet.py           # 第十七轮：抽 20 代表帧 → CER 真值核对对照图（只读；CER_SHEET_OUT 可改输出目录）
$V tests/real/m2_ocr_boxes.py              # 第十八轮：导出 20 代表帧全部 OCR 检测框 + 坐标（本地模型，约 1 分钟）
$V tests/real/cer_eval.py                  # 第十八轮：按 cer_truth.json 算全片 CER（结果 cer_result.json）
$V tests/real/build_truth_ass.py           # 第十八轮：按真值生成核对版 / 正式版 ASS（输出后需 embed_outline.py）
$V -m PyInstaller --noconfirm --clean --distpath build_distNN --workpath build_workNN AutoSubtitle.spec   # 重打包 onedir（约 41s / 314MB）。⚠️ 用**全新 build_distNN**，不要复用 build_dist：PyInstaller 删旧目录会被 safe-delete 拦截，看似成功实则还是旧 exe
QT_QPA_PLATFORM=offscreen timeout 10 ./build_distNN/AutoSubtitle/AutoSubtitle.exe   # GUI 无头冒烟：exit 124 = 仍在运行即正常
```

翻译工作流：改 `xxx.master.ass` → `python tools/embed_outline.py "xxx.master.ass"` → 得到成品。Aegisub 灰风宏**不幂等**，别在成品上重复跑；Python 工具幂等。

## 6. 已知坑（别重复踩）

1. 固定 ROI 失效 → 用 `--roi-mode dynamic`；动态 ROI **只平移 y、保持框高**，否则 presence 占比分母变了、阈值全乱。
2. 滑窗中心天然比框中心偏上几十像素 → 靠 `dead_zone_ratio=0.5` 抑制，否则原片会多切段 + 错色。
3. 顶部橙色大标题的 HSV 峰值比字幕还高 → 动态 ROI 搜索范围限定 y 0.35h–0.95h。
4. 短语气词「え？」只有长句 1/4 像素 → presence 的 `off_floor_ratio` 下限保住它（第十轮）。
5. 默认 OCR rec 读日语描边艺术字会输出中文乱码 → **M2 不能用默认模型**。
6. 旧 `.npz` 缓存颜色会过期 → `color_signature()` 校验，签名不符自动重新解码。
7. Windows 中文路径下 `cv2.imwrite` 静默失败 → 一律 `cv2.imencode(...)[1].tofile(path)`。
8. 默认 OCR rec 是 **ch_PP-OCRv3 中文小字典**，读日语必出乱码 → 用 `ocr_backend.py`（PP-OCRv5 CJK rec）；换字典要打 `rec_keys_path` 补丁，已封装好。HuggingFace 直连不通，模型走 `hf-mirror.com`。
9. OCR 有小假名/长音混淆（`ちよっと`→`ちょっと`、`ゲ一ム`→`ゲーム`）→ 属**文字后处理**问题，别去调时间轴或取色；**第十四轮已解决，具体规则与边界见第 11 条**。
10. OCR 文字层 **默认关闭**；启用要 `--ocr` 且模型目录（165MB，不入库）已由 `fetch_ocr_models.py` 拉好。带内多行靠 `line_group_tol=50` 分行，关掉会把名牌/标签拼进台词。分类结果在 ASS 的 **Actor 列**（`[+标题]` / `[+标签]` / `[?]`），不在样式名里。
11. OCR 的 `ちよっと` / `ゲ一ム` 等误识是**文字后处理**问题，第十四轮已用 5 条「已观测整串」精确替换解决（`text_layer.py`）；别去调时间轴 / 取色 / 描边，也别做字符级全局替换或往表里加猜测规则。`ocr.normalize_text=false` 可回退原文；`ocr` 报告的 `normalizations` 是人工 CER 抽检原料。第十六轮用户截图确认的残留是**漏字 / 复合错**（第 12 段 `レベルじゃないじゃん`、第 14 段 `いやよく戻せたな`），仍不扩表。
12. **别给独立非对白事件新增样式表行**：`render()` 把 `config/*.txt` 整段写进 ASS 头部，加一行样式会让默认路径母版 / 成品都变 → 破坏逐字节一致。第十六轮改为**复用段原有 style + Name 列 `[独立标题]` / `[独立标签]` / `[独立其它]`**。
13. 回归脚本 `missing_probe.py` / `post_embed_check.py` **硬依赖桌面基线母版与视频同名 `.ass`**：副本被移走会 `FileNotFoundError`，同名 `.ass` 换成 OCR 成品会让后者报「0 行」。**第二十三轮起桌面基线母版仍是第 14–22 轮的 `343c54f5…`（旧版式），当前代码产出是 `398c9ffc…`**：跑 `missing_probe` 只关心时间覆盖、不受影响；要做逐字节对照请先决定是否替换桌面副本（别顺手覆盖同名 `.ass`，那是第十五轮 OCR 成品）。后者可用 `AUTOSUBTITLE_ASS=<默认路径成品>.ass` 覆盖。另外**纯函数自测覆盖不到 `TextLayer` 实例属性**：改 `apply()` 先跑 2 段真视频 + mock reader 冒烟，别直接等 6 分钟实片（第十六轮白跑两次）。
14. **OCR「漏检」≠「误识」**：第十八轮用户确认的 6 处差异全是模型漏检（长音 `ー`、漏字 `たな` / `ル` / `ない`、小假名 `ゃ`），不是把 A 认成 B；纯 `str.replace` 无法通用补，且 `いくよ` / `いやよく戻せ` 本身是正确日语 → **别往 `OCR_TEXT_FIXES` 加整串替换**（会误伤别的片）。要通用提升只能动取帧策略（多帧投票）或换 rec 模型，需重新标定。→ **第十九轮实测修正**：多帧投票几乎无效（漏检是系统性的，同段 7 帧每帧都漏），真正有效的是**字幕带 2× 放大预处理**，见第 17 条与计划书 12.11。
15. **画面效果字可能整段漏检**：效果字 `あ` 在 20 个代表帧里一次都没被本地 OCR 检出（`m2_ocr_boxes.py` 已证实），只能人工补；逐帧 MSE 自动定位在静止镜头上不可信（候选分几乎相同），别据此编造时间轴。→ **第十九轮用户给 Aegisub 时间戳后已定位补齐**（f11–f16 / 0.46–0.71s / 圆心 539,1265）。另外**静态 PNG + ffmpeg `ass` 滤镜验证渲染时时间戳恒为 0**，必须临时把该行时间码改成 `0:00:00.00` 才会出字，否则会误判「渲染失败」。
16. **argparse 的 `help=` 字符串会做 `%` 格式化**：写 `CER 5.41%→3.78%` 会在 `--help` 时抛 `ValueError: unsupported format character '→'`，必须写成 `%%`。第十九轮踩过一次，加新参数时留意。
17. **`--ocr-zoom` 的坐标域与限制**：开启后送入 OCR 的是「字幕带裁出后 2× 放大」的图，`frame_candidate` 的 band 必须同步换算成 `(160,560)`，否则检测框全落到 `title/label` 分类；`extras[].box` 也随之变成放大图坐标（`build_extra_events` 不读 box）。⚠️ 但**放大只裁 y≈1100–1460 字幕带，画面上方的标题卡 / 能力标签全被裁掉** → 同时开 `--extra-events` 时独立事件实测 **11 行 → 2 行**；`cli.py` 已加 stderr 警告，两者**不建议同时使用**，要全画面字幕请用第十八轮已按 bbox 定位好的 `…全字幕.master.ass`。另外**别把「多候选取最长」启发式接进主流程**：它在 20 段上能刷到 3.24%，但没有物理依据、可能选中串行的错误长文本，是本片过拟合（计划书 12.11 ④）。
18. **默认路径零退化验收的两个对照陷阱**（第十九轮踩过）：① 基线母版里的「示范性字幕N」占位文本**必须带 `--debug-text`** 才会写入，漏了会误判 differ；② 桌面**视频同名的 `.ass` 是第十五轮 OCR 校正成品（日语台词）**，不是默认路径成品，拿它比必然 differ。正确对照：母版比桌面 `…master.ass`，成品比「基线母版重新用 `embed_outline.py` 后嵌入」的结果。
19. **M3 whisper.cpp 中文路径与合并段**：Windows 下含中文用户名的模型绝对路径会被错误 ANSI 化并崩溃（exit 3221226505）；必须 `cwd=models/whispercpp` + `-m ggml-small.bin`。Whisper 会合并连续台词（本片 #7–8 / #15–16），报告按对齐组只计一次；单独 `--asr` 无 OCR 文本时仅时间匹配，候选多于人工文本基线属预期。M3 永远不改时间轴。
20. **M4 数据流向与密钥**：第二十一轮用户明确选择 DeepSeek API，只有台词正文发送第三方；报告必须写 `third_party_api`，不得沿用旧「全程本地」。Key 只放环境变量或源码 `.env`，不得写到代码、ASS、JSON 或聊天。API 数量不符/空译文/HTTP 错误会整体失败；旧 M2M100 草稿不是 DeepSeek 验收结果。
21. **M5 字号与字体边界**：字号是 `bbox_height/1.5`，不是乘法；描边继承人工样式而非图像反推。Pillow `FreeTypeFont` 没有上下文管理器，不能 `with ImageFont.truetype(...)`。只使用 manifest 中明确 OFL-1.1 的字体；M5 报告和样式均为独立草稿，需人工复核。
22. **`.env` 里的 Key 必须加双引号**：`DEEPSEEK_API_KEY="sk-xxx"`。不加引号时 `python-dotenv` 解析出问题，真实请求返回 401 且 `/models` 也 401，极易误判成「Key 无效」。用户第二十一轮亲自指出加引号才通过；排查鉴权先看引号，再看 `Bearer `/空格，最后才怀疑 Key。
23. **外部 API 非确定性**：同一输入连续两次调用 DeepSeek 措辞会变。`MasterTranslator.run()` 现已改为「同输入 + 同配置 + 已有完整产物」直接复用，不再重复调用；删掉草稿才会重新翻译。别把幂等做成「每次覆盖」，会冲掉人工已复核的译文。
24. **exe 里没有 models**：`AutoSubtitle.spec` 只捆 profiles/config/fonts/static，`models/`（1.8G whisper + PP-OCRv5）不入包。新版 exe 跑 `--ocr` / `--asr` 需把模型目录放到 exe 同级 `_internal/models/`。默认路径（无 OCR/ASR）不受影响，且产物已与基线逐字节对齐。
25. **GUI 取消必须穿透到引擎**：`gui_app.EngineWorker` 靠 `threading.Event` 传给 `cli.run_one(cancel_callback=...)`；`dynamic_roi` 与 `text_layer` 的取消路径必须抛 `CancelledError` 而不是静默回退，否则取消后仍会写出半成品 ASS。
26. **中文位置全靠 `\pos`，不要再依赖样式 MarginV**：`render()` 写的 MarginL/R/V 全是 0，样式 `Alignment=2 + MarginV=565` 在 1080×1920 下把文字底边压到 1355，正好压住 y 1217–1310 的原文。第二十三轮起每条台词带 `{\an2\pos(540, 原文顶边-10)}`，`\an2` 的 y 是**文字底边**（实测字形底比 y 低约 3px）。`\pos` 在母版里、翻译只换正文，`split_leading_overrides()` 会原样保留，所以母版 / 草稿 / 成品三处位置一致。
27. **独立事件取色必须逐帧挑笔画最多的那帧**：段尾淡出时标题是半透明，`subtitle_colors()` 会把白字取成 `#ECDAC4`、`#596F83` 这类混色（t=1.6s 实测）。`_sample_extra_colors()` 用 `foreground_mask` 像素数当判据，别改成「取第一帧」或「取中间帧」。另外标题白字的几何取色只有**整块**才稳，单行紧框容易落到细笔画回退分支。
26. **独立事件必须按检测框定位**（第二十二轮修复前的坑）：`build_extra_events()` 早期只写 `color_prefix + text`，不读 `extras[].box`，导致标题 / 标签 / 圆点全部按样式 `MarginV` 落在字幕带，与台词叠成 3–4 行。现由 `extra_position_prefix(box, zoom)` 输出 `{\an5\pos(cx,cy)}`；`--ocr-zoom` 时用 `_prepare_frame` 记录的 `(y1, scale)` 反算回全帧。**改这块要同时跑 `--extra-events` 的实片抽帧目视**，纯断言看不出位置错。
27. **exe 控制台编码**：PyInstaller 产物走 Windows 代码页 936，日文文件名与中文提示会打成 `����`。`main.py` 的 `_widen_console_encoding()` 已切 65001 + stdout/stderr UTF-8；新增入口逻辑时别把它绕过去，GUI 无控制台时该函数必须静默跳过（`sys.stdout` 可能为 `None`）。
28. **PyInstaller 的 `--noconfirm --clean` 会删旧 `build_dist/<name>`**：在受限沙箱里删除 300+ 文件会被 safe-delete 拦截，**打包"成功"但产物还是旧的**（看 exe 时间戳才露馅）。改用全新 `--distpath build_distNN` 规避，不要为了复用目录去强行删。
29. **独立事件与原片烧录文字必然重影**：ASS 是叠加层，无法擦除画面里已有的字。位置修对后仍会看到"原字幕 + 复刻字幕"两套；这是产品定位（给已烧录字幕打轴）的固有限制，别当 bug 反复调坐标。
30. **DeepSeek 思考档位**：`deepseek-flash` / `deepseek-v4-pro` 都**默认开启思考、默认档 high**。**第二十五轮起 `translate_master.py` 默认 `deepseek-v4-pro` + `low`**（横评结论，见计划书 17.6）；`DeepSeekBackend` 自身不传 effort 时仍一个思考参数都不发（服务端 high，历史产物即此行为）。`--effort none` 发 `thinking:{type:disabled}`，**只有此时 `temperature` 才真正生效**——思考模式下 `temperature` 被忽略，旧代码的 0.2 一直是空操作。别同时发 `reasoning_effort` 与 `thinking:disabled`（自相矛盾）。报告**只在显式指定档位时**才写 `reasoning_effort`，否则旧草稿会被判成"配置变更"重翻，冲掉人工复核过的译文。**`.env` 的 `DEEPSEEK_MODEL` 优先级高于代码默认**，只改 `translation_layer.DEFAULT_MODEL` 而 .env 里还写着 flash，实际跑的仍是 flash。
30. **免费源设为默认后，DeepSeek 不再自动启用**：即使 `.env` 里有 `DEEPSEEK_API_KEY`，`--provider auto` 也只走智谱 / 谷歌，避免在用户不知情时产生费用。别把「检测到付费 Key 就回退 DeepSeek」加回 `resolve_provider()`；要付费档必须 `--provider deepseek` 或 `TRANSLATION_PROVIDER=deepseek`。
31. **免费 LLM 不能照抄 DeepSeek 的请求体**：智谱 GLM-4-Flash 官方文档未承诺 `response_format=json_object` / `reasoning_effort` / `thinking`，硬发会 HTTP 400。`PROVIDER_PRESETS` 的 `json_format` / `reasoning` 能力开关决定是否发送；新增 provider 先查官方文档。`_loads_json()` 只放宽 JSON 外壳（代码围栏 / 前后解释文字），数量、id 集合、空译文校验一律不能松，否则半成品会写盘。
32. **换翻译服务会重翻已有草稿**：`provider` / `backend` / `api_base` 都参与 `MasterTranslator.run()` 的幂等缓存键。第三十一轮把默认后端从 DeepSeek 改成免费链后，旧 `.zh-CN.draft.master.ass` 在下次运行时会被判定不同配置而重新生成并覆盖；**人工复核过的译文先备份**。
33. **零 Key 谷歌档是启发式机器直译，不是 LLM**：`translate.googleapis.com/translate_a/single?client=gtx` 是非官方端点，国内网络可能不通、随时可能失效；`split_group_translation()` 把整句中文按日文片段长度比例切回各 id，日中语序不同可能语义错位，切不开就逐段回退。报告标 `quality_tier=literal_fallback`，**别拿它的连贯性和 deepseek-v4-pro 比**；`GOOGLE_TRANSLATE_BASE_URL` 或 `--base-url` 可指向自建兼容端点。建议优先配 `ZHIPU_API_KEY`。
34. **GUI 的「自检灯绿但翻译报缺 Key」根因**：`env_check._env_value()` 会读 .env 文件，而 `DeepSeekBackend._chat()` 只读 `os.environ` —— 两者不一致。第三十一轮已在 `gui_v2.py` 模块级 `load_dotenv(app_root/.env, resource_root/.env, user_root/.env)` 修掉；改 GUI 入口别删这段。设置保存只重写受管键、保留文件里其它行，别退回整文件覆盖。
35. **默认路径基线哈希以本文第 2 节为准**：第三十一轮用 `tests/real/feat_final.npz` 复算得母版 `398c9ffc…a723d`、成品 `1ab2c01c…149ce`（完整值见 CHANGELOG 第三十一轮），与本文一致。CHANGELOG 第三十轮里的 `233a6f4d…` / `d3060eeb…` 是另一配置 / 片源的中间值，**别拿它做零退化对照**。
36. **OCR 慢的根因是 rec 推理次数，不是解码 / det 面积**：默认 `elapse=[det,cls,rec]` 为 `0.87+0.02+2.53=3.50s/帧`；裁字幕带因多检到框反而 4.24s、全帧缩半只到 2.63s、随机 seek 0.08s。第三十二轮实测 32 核机器上 onnxruntime 默认拉满 32 线程是同步开销反噬（4.72s/帧），**16 线程 2.40s 是甜点**，且各档文本 / 置信度 md5 完全一致。别再试「裁 band / 缩图 / 加帧投票」来提速。换机器用 `AUTOSUBTITLE_OCR_THREADS` 复核。
37. **OCR 帧缓存不改变产物但会写文件**：`FrameCache` 只缓存 `read()` 的 `box/cy/text/score`，键含视频 mtime+大小 / zoom / 阈值 / 版本；默认 `%LOCALAPPDATA%\AutoSubtitle\ocr_cache\`，`AUTOSUBTITLE_OCR_CACHE=0` 关闭、`AUTOSUBTITLE_OCR_CACHE_DIR` 改目录。`text_layer.apply()` **只在真实 OCRBackend 上启用**，注入 reader 的自测仍逐帧调用；想测缓存要显式构造 `FrameCache`。实片改前 250.8s → 首跑 126.0s → 重跑 4.1s，三次 ASS SHA256 一致。默认 `--ocr-frames 2` 未改，想再快用 `--ocr-frames 1`（第十九轮 CER 反而更好，但产物文本会变）。
38. **「翻译碎」先查 OCR 上游有没有漏台词**：第三十三轮密集抽帧 28 帧，OCR 模型全读对，但母版只记录 4 条（缺 `王の資格を` / `交換してくれ!`、多 1 条重复）——根因是 engine 漏切（17.92 / 19.71s）+ `TextLayer.apply()` 每段只出一条文本。别一上来改 prompt / 分组判据，先密集抽帧看「模型读到了什么」与「母版收了什么」。`segment_split.py` 用逐帧 `hashes` 的稳定区间细分（锚点 = 连续相同 hash ≥ `min_stable_seconds×fps` 帧，默认 0.15s；短 run 就近并入；代表帧落锚点内部）；合并相邻重复时**颜色必须按主色通道容差比**（`colors_close`，默认 8）——逐帧采样 ±1 与描边色 `\3c` 有无都会让整串比较误判。带独立非对白文字的段不合并，避免标签时间被拉长。细分只在 `--ocr` 真实后端生效，注入 reader 的自测契约与默认路径均不变。**通用性复验**（第三十三轮追加）：本片 13/41 段含多稳定块、补回 6 条以上真台词（10 帧抽查全对）；同一条字幕的动画抖动会读出 `豪運.… / 豪運強…` 这类变体，必须用 `texts_equivalent()` 且**只在同一原段 `split_group` 内**并回（组内多数票选文本、extras 取并集），否则会造假台词；带 `[+标题]/[+标签]` 的段若被细分，同组要允许合并（这是还原原段时间、不是拉长标签），跨段仍禁止。第二支片 20 段实测细分开/关文本序列一致、仅 2 处 `\pos` 差 1px；`min_stable_seconds` 0.15 与 0.25 在该片结果完全相同。详见计划书第 20.5 节。

39. **「上下文不够」不能靠调大 `context_window` 解决**：第三十四轮之前每个请求只有前后各 2 条 + 同段落，`paragraph_gap=2.0` 还会把因果相关的台词切到不同段落；这类「贯穿全片的设定 / 递进链」必须整片一起给。新链路 `build_story_script()` 把整片 Dialogue（含不翻译的标题 / 标签 / 效果字）按时间顺序整理成台本，`translate_master_with_context(story=...)` 注入每个请求块，`extract_story()` 在请求层抽到顶层保证**每个 HTTP 请求只发一份**（否则 chunk 数会把它放大）；`DeepSeekBackend.translate_context_batch` 把 `story` 的字符开销额外计入预算，paragraphs 原有预算不缩水。长片超 `story_max_chars`（默认 6000）自动走 `summarize_story()`：分块读完整片 + 滚动 `previous` 归纳，片头 / 片中 / 片尾都覆盖，梗概请求用 `json_mode=False` 不发 `response_format`（免费 LLM 不会 400）。**零 Key 谷歌档没有 LLM 理解能力**，台本被明确忽略并标 `story_effective=false`，别拿它的译文判断上下文有没有生效。`story_enabled` 进了 `run()` 缓存键：升级后旧草稿会自然失效重翻，人工复核过的先备份；`--story-mode off` 产物与旧路径逐字节一致。
40. **别把「并列」猜成「互换」**：`AとBを交換してくれ` 里的 `A` / `B` 可能是并列的一方、被换出去的东西在前后文里才出现。翻译 prompt 已要求依据全片已发生的事判断「谁拿什么换了什么」，但模型仍可能猜错；这类贯穿全片的关键句**必须人工给译法**，不要凭单句或助手脑补定稿。

## 7. 每一步的记录规则（用户明确要求）

完成任何一步后，**四处都要更新**（下面 1–4 条），否则后续 AI 会断档：

1. `docs\CHANGELOG.md` — 追加一条（日期 / 做了什么 / 验证结果 / 改动文件）；
2. 对应的权威文档（`docs\对话交接_AutoSubtitle.md` 或 `docs\AutoSubtitle_二期调研与计划.md`）— 更新状态、参数、命令、待办；
3. `.workbuddy\memory\YYYY-MM-DD.md`（当天日期，当前 `2026-11-07.md`；**追加、不覆盖**）— 追加工作日志；必要时更新 `MEMORY.md`。
4. 最后回到 `HANDOFF.md` 更新第 2 节状态表与第 8 节下一步。

## 8. 下一步建议

**M2 已全部完成并收尾**（选型 → 12.6 → 12.7 → 12.8 → 12.10 → **12.11**）；**M3 已于第二十轮完成**（计划书第 13 节）。第十九轮把第十八轮留的两项也做完了：

① ✅ **效果字「あ」补齐**：用户补 Aegisub 截图（状态栏 `0:00:00.458` / 第 11 帧）→ 逐帧目视确认出现 **f11–f16（0.46–0.71s）**、红色连通域圆心 **(539,1265)**，两份 ASS 各补 1 个独立事件，31 → **32 行事件 / 64 行成品**。时间轴来自人工确认，非 AI 猜测。
② ✅ **通用 OCR 改进（实测，不是推测）**：用户提议「多帧投票 / 多帧平均」。三组实验（`m2_multiframe_exp.py` / `m2_preproc_exp.py` / `m2_combo_exp.py`，缓存可 `--eval-only` 离线复算）结论：
   - **多帧几乎无效**：现状 2 帧 5.41%，3 帧 4.86%，**7 帧反而退回 5.41%**；图像 mean / median / 置信度加权 / 取最长也都只有 4.86%。根因是 6 处差异为模型**系统性漏检**（同段 7 帧每帧都漏），投票只能抑制随机误识。段中点单帧就有 4.86%，**取帧位置比帧数更关键**。
   - **真正有效的是字幕带 2× 放大**：CER **5.41% → 3.78%**（#11 长音、#12 整句补回）；调低 det / text 阈值**完全无效**。已接入 `--ocr-zoom` / `--ocr-frames N`，**默认关闭、零退化**。放大新引入 #16 / #20 两处误识，如实记录。
   - 「放大 + 原图混合取最长」3.24% 最低，但属本片过拟合启发式，**刻意不接进主流程**（第 6 节第 17 条）。
   - 全程本地 ONNX + 纯 cv2 / 纯字符串，**没引任何新模型 / LLM / VLM**；`OCR_TEXT_FIXES` 一条没加。
   - ⚠️ **已知限制**：`--ocr-zoom` 只裁字幕带，画面上方标题 / 标签被裁掉，同时开 `--extra-events` 时独立事件实测 **11 → 2 行**；CLI 已加警告，两者不建议同用。需要全画面字幕请用第十八轮 `…全字幕.master.ass`（人工真值 + bbox 定位，不受影响）。
③ ✅ **M3 声音校验完成（第二十轮）**：用户明确授权后，经直接 + 传递依赖许可证审查改选 **whisper.cpp + ggml-small（MIT）**，未新增 Python 包。`--asr` 默认关，只写 `<output>.asr.json`；真实基线 19/20 画面段匹配、17 对齐组、ASR/人工文本 CER 15.06%（25/166）、起止偏差中位均 -0.50s；#13/#20 两组偏移超 0.8s，只标记不改轴；真实缓存删除 #11 的注入漏句检出 True。详见计划书 13.3 / 13.4。
④ ✅ **M4 真实 API 验收完成**：用户指出 Key 正确并要求加双引号 → `.env` 加引号后 `/models` 与 `/chat/completions` 均 200。真实 20 行译文：20 翻译 / 12 跳过，前九列（时间码 / 样式 / Name / 坐标 / 颜色 / 覆盖码）逐字不变，成品 64 行；质量可读（如「ちょっとまったー!」→「等一下——！」「まかせて!」→「交给我！」）。外部 API 非确定性 → 重复运行改为复用已有完整产物。旧 M2M100 草稿已被覆盖。
⑤ ✅ **M5 已完成实片验收**：20/20 段、四个 OFL 字体无警告；Source Han Sans CN Heavy 平均分 0.324493，中位字号 60，样式母版后嵌入 32→64 行，libass 对照 8879 变化像素 / 平均通道差 0.458961。匹配结果仍需人工复核。
⑥ ✅ **GUI + exe 收尾**：`gui_app.py`（QThread 工作线程、进度、协作取消、可读错误）接入 `cli.run_one`，无参数启动 GUI、带参数转 CLI；`AutoSubtitle.spec` 捆绑 profiles/config/fonts/static，PyInstaller onedir 41s 出包（314MB），交付到 `Desktop\AutoSubtitle\AutoSubtitle_新版\`。验收：`--help` 正常、GUI 无头启动 exit 124（仍在运行）、同输入产物母版 `343c54f5…` / 成品 `d9ea0b69…` 与基线逐字节一致。**桌面旧 exe 未改动。**
⑦ ⚠️ **OP 真实帧验证：当前样片不适用**。竖屏 profile 无 OP/转场配置，缓存相关哈希全零，标题卡不是 OP，不伪称命中。已用真实 flag 配置补 6 项回归（精确命中 / 汉明 9 与 10 的阈值边界 / 指定 OP 序号 / 无配置不误命中 / 转场连续帧）。真实 OP 片源验收需另找样片。
⑧ **二期至此全部收尾**。剩余可选项（需用户点头）：exe 内置 OCR/ASR 模型、真实 OP 样片验收、M4 译文人工精修、Aegisub 实测样式回放。
⑨ ✅ **第二十二轮：交付前端到端测试**。用户选定全链路范围、成品自己看。`cli.py --ocr --review --extra-events --asr` → `translate_master.py` → `match_style.py` → `embed_outline.py` → `ffmpeg -vf ass` 全跑通：31 行母版 / 62 行成品、20 译 / 11 跳过、Source Han Sans CN Heavy 0.335509、字号中位 60、预览 30.56s。**修 P1**：`--extra-events` 独立事件原本没有画面坐标、全部堆在字幕带与台词叠成 3–4 行，现按 OCR bbox 写 `{\an5\pos}`（`--ocr-zoom` 用 `(y1, scale)` 反算），修复前后母版 diff 恰 22 行、20 条台词逐字未动。**修 P2**：exe 控制台按 cp936 输出乱码，入口切 65001 + UTF-8。回归 **236 项全过**，默认母版 / 成品逐字节未变，新 exe 同输入逐字节一致并已部署。报告与全部产物在 `_e2e_20261107\`。已知限制：独立事件与原片烧录字必然重影、`--ocr-zoom` 与 `--extra-events` 不宜同用、中文白边盖彩色字心、中日间距约 10px 偏紧。
⑩ ✅ **第二十三轮：中文排版改版（用户指定效果）**。用户给两张 Aegisub 参考图、要求最小改动：**台词中文放日文上方**、**其他事件贴着原文排**、**颜色与原文一致**。做法：`engine._text_position_prefix()` 给每条台词写 `{\an2\pos(540, 原文顶边-10)}`（优先 OCR 量到的台词 bbox，没跑 OCR 退回字幕带上沿）；`frame_candidate()` 带出台词簇联合 bbox，存进 `Segment.ocr_box`；`extra_position_prefix()` 让标题类 `\an8` 接在标题块**下方**（多行按 `cn_line_h`=78 下排）、标签类 `\an2` 放原文**上方**；`TextLayer._sample_extra_colors()` 按各自检测框取字心色、**逐帧挑笔画最多的一帧**（段尾淡出会把白字取成 `#ECDAC4`）。实测原片日文 y 1217–1310 / 旧中文 y 1296–1358，原本重叠 14px、28/31 段相压。回归 **239 项全过**；实片 t=1.2 / 4.5 / 12.6 抽帧确认无重影、同色。**默认基线哈希已变**（母版 `398c9ffc…`、成品 `1ab2c01c…`），新 exe 同输入逐字节一致并已部署。详见计划书第 16 节、`docs/CHANGELOG.md` 同日条。
⑫ ✅ **第二十五轮：翻译默认换 pro + low**。8 组合横评（flash/pro × none/low/high/max，同一 31 行母版）只有一个**系统性**差异：标题「紙を最後に」被 OCR 切成独立事件后，flash 四档全译「最后撕纸」（误读成动词修饰），pro 四档全译「纸留到最后」（正确，接「谁撕破谁输」），4:0 且跨档位一致。成本差不到一分钱，唯一代价是延迟（pro/low 9.5s vs flash 2.3s）。改动：`translation_layer.DEFAULT_MODEL='deepseek-v4-pro'`、`translate_master.py --effort` 默认 `low`、`.env` 的 `DEEPSEEK_MODEL` 同步改 pro（**不改这里会覆盖代码默认**）。pro/low 实片跑 31 行 → 成品 62 行，已覆盖桌面 `成品_中文_位置改版.ass` 与 `预览_中文成品_位置改版.mp4`。**已知回退**：#16「我拒绝被烧了这个事实！」不如 flash 的「我拒绝承认烧着了这个事实」，单句可 `--effort high` 或手改。246 项自测全过。桌面 2 份 + 测试目录 35 份中间态 ass 已清理（回收站 + `_e2e_20261107/中间态ass_清理备份_20261107.zip`）。详见计划书 17.6。
⑪ ✅ **第二十四轮：翻译思考档位可调**。用户问「翻译模型能调整思考等级吗」——能。`DeepSeekBackend(effort=...)` + `translate_master.py --effort none|low|high|max`，不传则一个思考参数都不发（服务端默认 high，**旧行为与旧草稿缓存都不受影响**，因为报告只在显式指定时才写 `reasoning_effort`）。四档同输入（31 行母版）实跑：`none` 2.1s / 145 token → `low` 20.0s / 2943 → `high` 19.8s / 2568 → `max` 53.2s / 7649（其中 7498 是思考 token）。质量差别仅措辞层面、**不随档位单调变好**（max 偶有过度翻译，low 在「はい、ひかるの番」上反而比 high 对）。**副作用发现**：思考模式下 `temperature` 被忽略，旧代码的 0.2 一直是空操作；只有 `--effort none` 时才真正生效。246 项自测；默认路径产物未变，exe 无需重打包（翻译是独立工具）。详见计划书第 17 节、`_e2e_20261107\effort_probe.json`。
⑬ ✅ **第三十一轮：免费翻译 API（用户「我需要加免费的翻译 API」）**。用户拍板两个免费源都做 + 免费源设为默认 + 只做离线验证。`translation_layer.py` 加 `PROVIDER_PRESETS` / `resolve_provider` / `build_backend` / `GoogleTranslateBackend` / `split_group_translation` / `_loads_json`，把 `DeepSeekBackend` 通用化为任意 OpenAI 兼容后端（默认行为逐字不变）；CLI 加 `--provider`，env_check 按服务自检，GUI 加服务下拉并修 `.env` 加载 bug。默认链 `auto` = 有 `ZHIPU_API_KEY` 用智谱 GLM-4-Flash（永久免费）否则零 Key 谷歌 gtx；**DeepSeek 变成显式付费档**。验证 361 项自测、CLI 模拟 HTTP 端到端、GUI 离屏冒烟、默认打轴路径零退化；**未真实调用任何免费 API**。详见 CHANGELOG 第三十一轮与本文第 6 节第 30–35 条。
   - **下一步（开工前先问用户）**：① 用户拿到智谱免费 Key 后跑一次真实 API 实测（重点看 `CONTEXT_SYSTEM` 的 `group_ja` 整句切分与 JSON 遵从性）；② 谷歌 gtx 国内连通性验证 / 换自建兼容端点；③ 免费档译文与 pro/low 档做一次逐句质量横评；④ 重新打包 exe（当前 `gui_v2.py` 仍是源码入口，新 exe 未含本轮改动）；⑤ boxes 侧车（规格 8.1）仍未做。
⑭ ✅ **第三十二轮：OCR 提速（用户「我感觉OCR太慢了」）**。量化定位 → ONNX 线程调优（默认 `min(16, cpu_count)`）+ 帧级结果缓存（新增 `ocr_cache.py`），**不改模型 / 字典 / 阈值 / 取帧策略 / CER 口径**；`text_layer.apply()` 按帧号先查缓存且只在真实 OCRBackend 启用。实片 20 段 / 40 帧：改前 250.8s → 首跑 126.0s → 重跑 4.1s，三次 ASS SHA256 同为 `860ec10f…`；**402 项自测全过**、默认路径 `398c9ffc…` / `1ab2c01c…` 零退化。CLI 21 参数 / profile JSON / GUI / exe 未改。详见 CHANGELOG 第三十二轮、计划书第 19 节与本文第 6 节第 36–37 条。
   - **待用户拍板**：是否把默认 `frames_per_segment=2` 改成 1（段中点单帧，可再省约一半推理，且 12.11 实测 CER 5.41%→4.86%，但会改变 `--ocr` 产物文本）；用户现可用 `--ocr-frames 1` / GUI「每段代表帧数」自行启用。另：缓存目录清理策略、换机器线程数复核、exe 重打包。
⑮ ✅ **第三十三轮：修 OCR 识别漏句（用户「这个识别是要修的！」）**。详见状态表与 CHANGELOG：450 项自测、默认路径零退化，产物 `交付_20261107_豪運\识别修正版.master.ass`。**未重跑翻译 / 后嵌入 / 烧录**——用户要先给这句的人工译法。
   - **下一步（等用户）**：① 用户给出整句中文译法后按 id 写回新母版并复跑翻译链路（源母版 SHA 变了会让翻译缓存整体失效，人工复核过的旧草稿先备份）；② 与 `整句合并版.*` 做逐句横评；③ 带 `M` 标签的相邻重复段是否也合并（当前为保护标签时间轴而保留）；④ exe 重打包。
⑯ ✅ **第三十四轮：翻译上下文覆盖整个视频（用户「上下文要修……必须要覆盖整个视频，结合整个视频一起来理解」）**。用户先否掉助手拟的「豪宅↔王位」互译，指出「豪宅和王位是并列关系，应该换的是手上的稻草。这是典型的不看前后文啊」。根因是 `context_window=2` + `paragraph_gap=2.0` 的结构性盲区，模型看不到 07.67s「わらしべするなよ」→ 08.75s「100万円↔家」→ 15s「マイホームゲット」→ 27s「この月全体の土地」这条递进链。现每个翻译请求都带整片台本（含不翻译的标题 / 标签），长片超预算自动由 LLM 分块读完全片滚动归纳梗概；**530 项自测全过**、真实 66 行母版离线冒烟 `full_script / 1635 字符 / 5 个请求块`、ASS 前九列与时间码逐行一致。**未真实调用任何 API、未重跑翻译 / 后嵌入 / 烧录、未产生费用**，既有产物一律未动。
   - **下一步（第三十五轮已处理）**：档位已定为 DeepSeek pro+low；用户改口「整篇重新翻译」→ 不再等人工定译、不做 override 回填，改为让全片台本链路自己翻。备份 → 真实重跑 → 后嵌入 → 烧录交付已全部完成，详见 ⑰。
⑰ ✅ **第三十五轮：整篇重翻与视频交付（用户「用deepseek pro＋low 整篇重新翻译」）**。真实调用付费 API：备份 `_备份_第三十四轮前\`（6 件）→ 47 译 / 19 跳 / 14 组 / 39 碎片 / 5 请求块、`story_effective=true`、前九列逐行一致 → 后嵌入 66→132 行 → 标准版 + 对照版两个 43.61s mp4 + 4 格抽帧确认中文在日文上方清晰可读。产物 `交付_20261107_豪運\全片上下文版.*`（母版 `ebb140e8…`）。**全片台本纠掉了「豪宅↔王位互换」误读**，但 LLM 仍未明写「用手上稻草换」，不完全贴合用户口径；本轮未擅自改词。零代码改动、530 项自测全过、默认路径零退化。详见 CHANGELOG 第三十五轮与计划书 21.5。
   - **下一步（等用户）**：① 若要把争议句改成「拿手上的稻草去换豪宅和王位」，给中文定译（整句或 5 条逐条）后按 id 回填，别直接改模型译文；② 免费智谱 Key 到位后做真实 API 整句切分质量横评（免费 API 至今只离线验证）；③ exe 重打包（第三十一～三十四轮源码改动仍只在源码，8.1 boxes 侧车未做）；④ 低置信 OCR（`<れませか？` / `負えなくなるぞ` 等）人工确认，别加猜测式 `OCR_TEXT_FIXES`。
⑱ 🟢 **第三十六轮：翻译质量审计 + 最小修复 + 真实 A/B**。不再把结构自测当语义验收；确认错误候选句边界、prompt 冲突、多请求无中文统稿、独立事件跳过与 OCR 输入误差。修「ん＋だろう」分组和交换方向，原帧校对 5 处正文；533 自测与默认基线零退化。单请求版 `翻译修复验证版_单请求.master.ass` 仅作对照，仍有「撑不住/跟不上」等波动，未替换正式成品。
   - **下一步（按用户优先级）**：翻译先把本轮关键句建成人工语义金标准，再决定正式加入「单请求短片 / 多请求统稿」参数与缓存键；OCR 后做本地放大/取帧的通用横评，不用翻译 LLM 猜字。第三十六轮源码改动未进 exe，免费 API 仍未真实联网验证。
⑲ 🟢 **第三十七轮：两则人工熟肉对照，确定下一阶段翻译方向**。已逐帧读取两片参考中文；最重要的新问题是当前显示契约让 `だろうな…` 等短尾只剩「吧…」。实施时先改「整句语义翻译 → 分 id 显示适配」两阶段，支持受控 `split/repeat/progressive`，并在语义层锁定交换方向、所属、比较、否定、推量和结果，再做全片中文统稿。参考稿只提炼风格与策略，不作逐字真值。
   - **建议开工顺序**：① 将两片关键组整理为人工语义与逐帧显示测试；② 改 group/display 两层输出和校验，撤掉「同组译文全相同即失败」的绝对限制但加短帧阅读预算；③ 建立全片术语表和中文统稿；④ 用新文件 A/B，人工验收交换/比较/推量及短尾帧，再跑 533+ 自测和默认基线；⑤ OCR 通用改进继续排在翻译之后。


**第十九轮产物**（详见计划书 12.10 / 12.11）：桌面 `…核对用.ass`（32 行，白字分层看差异）/ `…全字幕.master.ass` + `.ass`（32 行 `{\an5\pos}` 按画面坐标定位、64 行成品，填译文用）+ 两张效果字预览；源码权威副本 `tests/real/m2_cer_review.ass`、`m2_full_truth.*`、`cer_truth.json`、`cer_result.json` 与三组实验脚本 / 缓存 / 结果。**台词 CER 基线 5.41%（10/185 字符、6/20 段）**；`--ocr-zoom` 本片可到 **3.78%（7/185）**。口径：全角标点统一半角、长音「ー」按假名计入；仅 6 段为截图实测，其余 14 段按「用户通看未指出差异」计正确，**不可外推其它片源**。默认路径基线 SHA256 `343c54f5…763e3e` 未变，**174 项自测全过**；三组实片验收：默认路径母版 / 成品逐字节一致、`--ocr` 不带新开关与第十六轮样例 **IDENTICAL**、`--ocr-zoom --ocr-frames 3` 实片 CER **3.78%** 与离线实验一致（验收对照陷阱见第 6 节第 18 条）。

**第二十轮 M3 产物**：`tests/real/m3_asr_raw.json` / `m3_asr_result.json` + 工作区 `M3_ASR校验报告.json`。默认路径及真实 `--asr` 开启后的母版 / 成品均逐字节一致；174 项自测全过；cv2 仍为 4.14.0。`faster-whisper` 因传递依赖 tqdm 含 MPL-2.0 而未采用，别再直接按旧调研首选安装。

**OCR 参数全貌**：布尔开关 `--ocr`（启用日语文字层）/ `--review`（额外写 `out.review.txt`）/ `--extra-events`（把标题 / 标签做成独立 ASS 事件）/ `--ocr-zoom`（字幕带 2× 放大，第十九轮）均**默认关闭、零退化**；数值参数 **`--ocr-frames N`** 覆盖每段代表帧数（默认 2，只在 OCR 分支有意义）。对应 profile 键 `ocr.enabled` / `review_file` / `extra_events` / `zoom_band` / `frames_per_segment`。**OCR 全程本地 `rapidocr-onnxruntime` + ONNX 模型 + 纯字符串后处理 + 纯 cv2 预处理，没有用大模型 / VLM；用户认可该纯代码方案、不引入 LLM。**

**M3 参数**：`--asr` 布尔开关默认关；profile `asr.enabled=false`，`binary/model/language=ja/threads=4/no_gpu=true`，报告阈值 `offset_threshold=0.8`、`match_max_gap=2.0`、`min_match_score=0.0`、`min_text_similarity=0.1`。输出 JSON 永不进入 ASS；需要文本校验时配合 `--ocr`，否则只做时间匹配。

**默认路径基线产物**：第十四轮至第二十二轮为 `343c54f5…763e3e`，**第二十三轮中文改版后为 `398c9ffc…a723d`（成品 `1ab2c01c…149ce`）**，旧哈希只对旧版式有效——对照前先确认手里是哪个版本（权威对照见第 2 节；桌面副本仍是旧版式，未替换）。第十五轮放的两份 `--ocr` 校正样例副本仍在桌面（新增、不覆盖基线；桌面状态以实际 `ls` 为准）。第十六轮新增权威样例 `tests/real/m2_ocr_sample_extra.*`（31 行事件 / 62 行成品 / 复核清单），工程状态已同步四处记录。

> **换对话时**：直接整段复制第 0 节代码块（已含第二十二轮端到端测试、第二十三轮中文排版改版、第二十四轮思考档位、第二十五轮 pro+low 默认与全部铁律），不必另行总结。**二期已收尾，队首没有必须做的项**；任何新开工（标题多行合并 / 字号跟随原文 / exe 内置模型 / 真实 OP 样片 / 译文精修 / 长片分段重试）先问用户。
>
> **接手文档清理（2026-11-07）**：两份权威文档的现役待办指针已改为指向本节；历史条目保留原文脉络，不再把已完成的 M2 收尾 / 20 段 CER 核对当成下一步。第二十轮交接最终复核另修正了对话交接第 6 节「Whisper 仍未引入」与 M3 已完成并存的旧表述。源码、模型、ASS 与默认路径均未改。
