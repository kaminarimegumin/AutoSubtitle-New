# AutoSubtitle 自动打轴机 · 对话交接

> 生成时间：2026-11-06，最近更新：**2026-11-07 第二十一轮（收尾完成）**（M4 DeepSeek 真实 20 行译文验收、M5 样式库实片验收、新版 GUI 接入与 exe 重打包）。用途：一期十三轮完整技术细节 + 后续实施摘要；新会话请**先读工作区根目录 `HANDOFF.md`**，再按其中的必读顺序读本文件。

## 0. 一句话现状

分析并改造了 GitHub `Echoosx/AutoSubtitle`（桌面 `C:\Users\神成惠\Desktop\AutoSubtitle` 是它的 PyInstaller 成品）。**桌面原 exe 完全未改动**；所有改造在工作区源码副本里，以新增文件为主。已用一段竖屏实片验证到 F1=1.00，并实现「不按人物、直接抄原字幕颜色」输出 ASS；第四轮修正字心/描边判反与背景混入，**第六轮修正 cv2 BT.601 解码域与播放器 BT.709 显示域的错位**，第七轮三条独立判据证明取色值已准（ΔE ≤1.4）；**第八轮定位并修复最后一处人眼可见色差的真正成因：原片是「彩色字心 + 黑色细内边 + 白色粗外边」三层结构**，用两条 Dialogue 叠加复现双层描边；**第九轮按用户提示找到本机已装的「灰风字幕组/多边框 v2.0」Aegisub 宏，把边框改成「最后一步后嵌入」**；**第十轮按用户截图定位并修复「え？」这类短语气词被整句丢掉的漏检**（熄灭阈值只按峰值比例，短句像素少被误判成空白），segment 19→20。CLI 现在同时产出 **20 行单层母版（翻译只改这一行）** 与 **40 行成品（可直接挂播放器）**。**原有 19 段取色值一字未改、18 个切点一个没动；新增第 18 句 ΔE=1.0；新旧描边写法经 libass 实渲染差分 0 像素。** **未接 GUI、未重新打包 exe。** 二期已完成 **M0 基线 + M1 动态字幕带 ROI + M2 日语 OCR 文字层 + M3 whisper.cpp 声音校验**：默认仍是 fixed 快速路径且 OCR / ASR 关闭，`--roi-mode dynamic` / `--ocr` / `--review` / `--extra-events` / `--asr` 可分别启用；**232 项自测全过**（第二十一轮含 M4/M5、模拟 DeepSeek HTTP、GUI 工作线程与取消语义；历史数字见 CHANGELOG），原片默认及 ASR 开启后的 ASS 均逐字节一致。M3 只写独立 JSON，19/20 画面段匹配、注入漏句可检出、起止偏差中位均 -0.50s；详细见 `docs\AutoSubtitle_二期调研与计划.md` 第 10–13 节。**OCR 全程本地 `rapidocr-onnxruntime` + ONNX 模型 + 纯字符串后处理，没有用大模型 / VLM，用户认可该纯代码方案。**

> ⚠️ 重要更正一：这片子的字幕是 **彩色字心 + 白色描边**。早期把它记成「白字心 + 青/粉描边」，导致 ASS 主色/描边整体写反；相关旧结论已作废。
>
> ⚠️ 重要更正二：**第五轮「没有色差、ΔE=0.0」的结论是错的**，因为真值脚本和取色算法都用 `cv2.VideoCapture` 解码，只验证了自洽、没验证播放器实际显示。第六轮已修正，详见下文。
>
> ⚠️ 重要更正三：**原片字幕是三层结构**（彩色字心 → 黑色细内边 → 白色粗外边），此前文档只写「彩色字心 + 白色描边」是不完整的。第八轮已按用户截图复现双层描边，详见下文。

## 1. 原程序原理（已确认）

- 不是语音识别，也不做 OCR。它给**视频里已烧录的日文字幕**自动定时间轴，输出空白 ASS 行让译者填翻译。
- 链路：逐帧解码 → 裁固定字幕 ROI → 8×8 DCT 感知哈希 → 相邻帧汉明距离 > 阈值（flag/parako 13，其余 16）判「换句」 → 最小间隔去抖 → 帧号÷帧率生成 ASS 时间码。
- 说话人：区间中位采样帧转 HSV，按 `config/*_config.ini` 的角色配色表 `inRange` 取占比最大者，映射到 ASS 样式名。
- OP / 转场：另取 ROI 算 pHash，与硬编码 64 位指纹比对，命中后插入预写 OP 台词并跳帧。
- 依赖只有 OpenCV + NumPy + PyQt6；**无任何 OCR / Whisper / 深度学习模型**（已解析 exe 的 PYZ 模块列表核对，与源码同源，Python 3.10）。
- 固有缺陷：强假设 1920×1080 + 固定字幕坐标 + 每个频道的配色表；6 个 `autosub` 模块约 90% 重复；模块级全局状态；主线程顺序解码、界面冻结；时间码是帧号÷帧率非帧对齐。

用户当初选定的改进范围：**准确率与鲁棒性 + 泛用性/profile 化 + 工程与易用性**；明确**不要** OCR、音频对齐、校对界面等新依赖。

## 2. 关键路径

| 用途 | 路径 |
|---|---|
| 改造工作区（全部代码在此） | `C:\Users\神成惠\WorkBuddy\2026-11-06-05-25-48\_autosubtitle_src` |
| 交接文档（本文件，**权威副本**） | `<工作区>\docs\对话交接_AutoSubtitle.md` |
| **二期调研与实施结果**（权威副本；第 10–12 节是 M0/M1/M2 实施结果） | `<工作区>\docs\AutoSubtitle_二期调研与计划.md` |
| 隔离虚拟环境（numpy + opencv-python-headless） | `_autosubtitle_src\.venv\Scripts\python.exe` |
| 实片 | `C:\Users\神成惠\Desktop\紙を最後に破った人が負け #パラ高.mp4` |
| 最终成品（20 句 / 40 行 Dialogue，边框已嵌入，可直接挂播放器） | `C:\Users\神成惠\Desktop\紙を最後に破った人が負け #パラ高.ass` |
| 单层母版（20 行，一句一行，**翻译改这份**） | `C:\Users\神成惠\Desktop\紙を最後に破った人が負け #パラ高.master.ass` |
| 灰风字幕组 Aegisub 宏（本机已装，可直接对母版运行） | `D:\Aegisub\aegisub-portable\automation\autoload\multiborder.lua` |
| 项目日志 / 长期笔记 | `<工作区>\.workbuddy\memory\2026-11-06.md` / `MEMORY.md` |

> ⚠️ 源码上级目录 `C:\Users\神成惠\WorkBuddy\2026-11-06-05-25-48\` 下的**同名文档是历史快照，不再维护**（顶部已加指针）。上面两处权威文档与日志一律以 `<工作区>` 为准；改造源码仍在该目录的 `_autosubtitle_src`（git 仓库），别把「文档权威路径」和「代码路径」搞混。

新增/修改文件（git 中均为 untracked，旧模块一律保留未改）：
`engine.py`、`cli.py`、`dynamic_roi.py`、`profiles/*.json`（6 套 + `parako_vertical.json`）、`tools/build_profiles.py`、`tools/embed_outline.py`、`tests/selftest.py`、`tests/real/*.py`（analyze / bench / short_lines / short_inject / color_card / diag_color / diag_gt / color_diff / display_check / direct_truth / render_check / post_embed_check / missing_probe / missing_fixed / gap_frames / m0_baseline / m0_hsv_probe / m1_shift_test）、`config/parako_vertical.txt`、`.gitignore`（已改，见第 6 节第 2 条）。

二期 M1/M2 追加（第十二、十三轮）：`dynamic_roi.py`、`ocr_backend.py`、`text_layer.py`、`tools/fetch_ocr_models.py`、`tests/real/m2_ocr_bench.py|json`、`m2_text_layer.py|json`、`m2_ocr_sample.master.ass|.ass`；`.gitignore` 追加忽略 `models/`（约 165MB 模型，不入库）与 `_shift400.mp4`。

## 3. 十三轮工作

### 第一轮：重构引擎
- `tools/build_profiles.py` 从 6 份旧代码自动抽取 ROI（改相对坐标）、阈值、颜色表、样式、4 套 OP 台词与指纹 → `profiles/*.json`。仓库原本没有运行时 `config/`，是从桌面 exe 目录复制过来的。
- `engine.py`：可重入 `TimelineEngine`（无全局状态）；三路切分（前景存在性 + pHash 稳定跳变 + 主色稳定变化）；区间多帧颜色投票带置信度；帧精确时间码 / 可选 PTS；临时文件原子写出；特征可缓存为 `.npz`。保留 `hybrid|presence|phash` 三法供 A/B。
- `cli.py`：6 模式、批量、进度、Ctrl+C 取消、dry-run、`--features` 缓存、`--profile-file` 自定义频道。
- `tests/selftest.py`：合成视频断言（pHash 位串与旧版逐位一致、ROI 缩放、时间码进位、可重入、缓存复现、dry-run 不写文件、取消无残留）。
- 合成视频：真实 3 句 → hybrid 3 段全对；旧 phash 逻辑 5 段（4 段是无字幕误报）。

### 第二轮：竖屏实片验证
- 片源是 **1080×1920 竖屏 / 24fps / 732 帧 / 30.5s**；旧横屏硬编码 ROI 在竖屏下缩成中间 56px 一条，必然失效。实测字幕带 **y≈1220–1345**（相对 0.615–0.719）、x 横贯 20–1060，**彩色字心 + 白色描边**。
- 独立真值（不依赖引擎算法）：`tests/real/analyze.py` 用「白色描边像素 + 紧邻白环的彩色字心」掩码判有无、相邻帧掩膜 IoU 判换句 → 当时判 **19 句**（⚠️ 第十轮更正：漏了 26.46–27.21s 的「え？」，实际 **20 句**），已用 `truth_lines.png` 逐句人工核对。（早期文档把这两层的语义写反了，掩码本身没问题。）
- 实片逼出的改进（全部配置驱动，默认行为不变）：
  - `foreground_mask()` / `color_foreground_score()`：`presence.mode=color` 按 HSV 只数字幕像素；灰度 tophat 在全宽 ROI + 复杂背景下几乎恒定，纯 presence 一开始只切出 1 段。
  - `threshold_mode` 三种：`adaptive`（旧）/ `ratio`（峰值固定比例，**实片最稳**）/ `otsu`（句子长短造成多峰分布，Otsu 会把短句整段当空白，F1 掉到 0.56）。
  - `speaker.mask_mode=foreground`：颜色统计只在字幕笔画内且分母也用前景像素，否则命中的是红衣服/绿纸/蓝制服。
- 结果：hybrid **19 段 / F1=1.00 / 18 切点全中 / 最大偏差 3 帧**，26.46–27.21s 被当作空白剔除（⚠️ **第十轮更正：那段其实有短语气词「え？」，是当时的真值掩膜阈值把它漏了**，见第 3 节第十轮）；旧 phash 20 段 F1=0.86（多标题卡和空白行、漏 2 切点）。
- 顺手修了 Windows 中文路径下 `cv2.imwrite` 静默失败，改用 `cv2.imencode(...)[1].tofile(path)`。

### 第三轮：短句分隔 + 原字幕同色（初版，取色结论已被第四轮推翻）
- **① 分隔尺度调小**（`parako_vertical.json`）：`min_gap` 7→3 帧（24fps 下 0.29s→0.125s）、`stable_hold_frames` 3→2、`min_hold_frames` 3→2、`merge_gap_frames` 2→1、`color_change_hold` 2→1、`sample_stride` 2→1。实片 F1 仍 1.00，18 切点偏移全部归零（仅首句 3 帧），段数不变、无误切。
  - `tests/real/short_inject.py` 注入对照：往 f455–459 塞 4 帧假短句 → 旧参数并入前段 `(436,459)`，新参数单独切出 `(455,459)`。
  - ⚠️ **第十轮更正此结论**：当时只核了 7.17/7.67s（名牌淡出）与 20.96/21.29s（纸张高光），**漏看了 26.46–27.21s 的「え？」** —— 那里确实有一条被整句吞掉的短语气词，只是根因不在 `min_gap` 而在 presence 熄灭阈值。真值应为 20 句，见第 3 节第十轮。这项放宽仍属有用的前置改造。
- **② 同色模式骨架**（`speaker.mode=sample_color`，不再按人物划分）：`FrameFeatures` 新增 `core_bgr`/`accent_bgr`；`_sample_colors()` 段内多帧投票取中位、跳过首尾 `color_margin_frames=2` 淡入淡出帧；ASS 行内覆盖码 `{\c&HBBGGRR&\3c&HBBGGRR&}`；统一样式 `原文同色#正文#1`、Actor 留空；`_color_cuts` 保留青/粉 colors 表**仅作换句信号**。
  - ⚠️ 初版 `subtitle_colors()` 假设「低饱和=字心、高饱和=描边」，对本片**整体判反**；只靠 `invert_accent` BGR 特判捞回第 5、6 句，其余 17 句全错。且用全局中位数，紧邻字幕的背景色会被混进来。这一版已废弃，勿再引用其「白字青描边 11 句 / 白字红描边 6 句 / 粉字白边 2 句」的结论。
- 新增 `config/parako_vertical.txt`：竖屏中性样式（字号 62 / MarginV 565 / Outline 3 / Alignment 2）。

### 第四轮：修正取色（用户反馈「边框和内部颜色反了」）
- **诊断**：放大原帧逐句核对，确认 19 句**全部**是彩色字心 + 白色描边。旧逻辑把白色判成字心，只有第 5、6 句被 `invert_accent` 碰巧对调成功 —— 这正是「一部分颜色准、一部分不准」的来源。`tests/real/diag_color.py` 量化了描边候选像素的亮度分位与颜色直方图；`tests/real/diag_gt.py` 用「白色描边闭合成环后的内部孔洞」独立量出真值字心色，确认第 3/11/13/17 句旧值被红衣服、肤色、绿背景污染（例：第 13 句原片是深绿字 `597D3F`，旧值却是红纸色 `2F26B1`）。
- **修复**（`engine.subtitle_colors()` 重写）：
  1. **几何定方向**：优先找白色描边闭合成的环（`findContours RETR_CCOMP` 取子轮廓填孔洞），环内孔洞 = 字心、环本身 = 描边；找不到环就回退到形态学 tophat 只留细笔画 + 距离变换（内层=字心、外缘=描边）。**白字彩边 / 彩字白边都自动适配，不再需要色相特判**，`invert_accent` 已从 profile 删除。旧逻辑保留为 `color_extract.mode: sat` 供 A/B。
  2. **众数取色**：新增 `dominant_bgr()`，量化 BGR 直方图取最大色块再在块内取中位，替代全局中位数。背景色与笔画色各占一半时不会混出原片不存在的中间色；`snap_white` 把近白描边吸回纯白。
  3. **背景隔离**：字心像素被白环物理隔开，紧贴字幕的青制服 / 红衣服 / 绿背景进不了样本。
  4. **性能**：轮廓检测较贵，新增 `speaker.color_stride=2`（只稀疏取色，切点用的 `rates` 仍按 `sample_stride=1` 逐帧采）。完整解码约 12s，缓存命中 0.0s。
- **缓存防坑**：`FrameFeatures` 新增 `color_sig`（取色配置指纹，含 `color_extract`/`color_stride`），`cli.py` 载入 `--features` 时若签名不符会**警告并忽略缓存重新解码**，避免旧 `.npz` 里的错色静默写进 ASS。`tests/real/feat_final.npz` 已按新算法重生成；其余 `feat_*.npz` 是旧实验产物、未被脚本引用。
- **验收**：19/19 段着色，全部 `\3c&HFFFFFF&` 白描边；字心色收敛成 7 种稳定值（青 `C6DB14` ×10、暗青 `998C36` ×1、鲑红 `5772ED` ×3、亮红 `3E11DE` ×1、粉 `D56AEA`/`D46AE9` ×2、暗棕 `565888` ×1、深绿 `597D3F` ×1），`color_card.png` 逐行与原片一致。**F1=1.00 / 18 切点全中、34 项自测、注入实验、CLI 端到端与过期缓存检测全过**。桌面同名 `.ass` 已重新打好。
  - ⚠️ 上面这组色值是 **cv2 BT.601 解码域**的写入值，播放器里并不长这样；第六轮已全部换算为显示域新值，见本末节。

### 第五轮：色差核查（结论已被第六轮推翻，仅保留方法与正确观察）
- 用户反馈「有的地方颜色浅、有的深」。`tests/real/color_diff.py` 用白描边环内孔洞逐段取 7 帧量字心色，与 ASS 写入值算 CIE76 ΔE，并统计段内 ΔE、亮度 V 分位、白边混入比例。
- ~~「19/19 段 ΔE=0.0，没有色差」~~ **此结论错误**：真值脚本和取色算法都用 `cv2.VideoCapture` 解码，**共享同一个错误色彩空间**，只验证了算法自洽，完全没验证播放器里实际显示的颜色。用户随后给出的同框截图直接证伪（见第六轮）。
- **仍然成立的部分**：① 深浅差异主要是**原片真实配色设计**，字心亮度 V 从 123（第 13 句深绿）到 238（第 3/17/18 句鲑红），差近 2 倍，第 2 句暗青 153、第 11 句暗棕 136 在原始视频里就是暗色，**不要「统一提亮」**；② 段内颜色稳定、无渐变/淡入淡出污染，白描边混入仅 0.01–0.13。
- 诊断口径坑：早期一版 `fill` 少了 `v>120` 条件，把汉字内部镂空的暗背景算进字心，第 13 句假性出现 ΔE=8.6；换成与 `engine.high` 一致后归零。以后写独立校验脚本必须对齐口径 —— **但更要对齐色彩空间**。

### 第六轮：色彩空间修正（当前最终状态，用户反馈「这两个颜色真的一样吗」）
- **证据**：用户给出同一帧的播放器截图，上方原片日文大字 + 下方 ASS「示范性字幕7」同框。直接量截图像素（不经任何掩码/算法）：原片大字字心 **RGB `#00C8C8`**（BGR 200,200,0），ASS 小字 **RGB `#14D8C4`**（BGR 198,216,20），后者明显偏绿偏亮；ASS 值与文件里 `\c&HC6DB14&` 逐字节一致，说明**字幕被原样渲染、视频画面被转换了**。
- **根因**：`ffprobe` 显示视频为 `yuv420p / color_range=tv / color_space=bt709 / primaries=bt709`。`cv2.VideoCapture` 经 FFmpeg swscale 解码 YUV→BGR 时**默认按 BT.601**，播放器按标记的 BT.709 显示，而 ASS 由 libass 直接在 RGB 空间渲染、不再过 YUV 转换。把 cv2 的值原样写进 ASS，字幕就会系统性偏色。
- **数学验证**：`T = M709 @ inv(M601)`（M 为 limited-range YUV→RGB 系数矩阵，range 因子自动抵消）。cv2 字心 `#14D8C4` → 反推 YUV → 按 BT.709 正推 = `(3, 196, 198)` ≈ 截图中的 `#00C8C8`，完全吻合。T 每行和为 1，**黑/白/中性灰不变**，所以白描边不会染色。
- **修复**（`engine.py`）：
  1. `detect_color_space(videopath, setting)`：`auto` 优先用 ffprobe 读 `color_space`，无 ffprobe/无标记时按分辨率推断；profile 顶层 `color_space` 可设 `auto / bt709 / bt601 / none` 强制指定或关闭。
  2. `convert_bgr_space()` / `convert_image_space()`：把取色结果（及色卡用的整幅原帧）线性换算到播放器显示域。**只校正写进 ASS 的颜色**，切点检测用的 HSV 前景阈值仍在 cv2 域标定，不受影响。
  3. `color_signature()` 纳入色彩空间；`cli.py` 校验时同样探测，旧 `.npz`（无空间标记）会被判定过期并重新解码。`tests/real/feat_final.npz` 已重生成。
  4. `color_diff.py` / `color_card.py` 的真值与原帧贴图同步换算到显示域，色卡才自洽。
- **新增回归基准** `tests/real/display_check.py`：内置截图实测真值 `#00C8C8`（完全独立于解码链路），断言 ASS 第 7 句 ΔE<2 且修复前的值确实明显偏色，防止以后再退回「算法自洽但显示不对」。
- **验收**：截图域 ΔE **16.6 → 1.0**；显示域 19/19 段 ΔE **0.0–1.4**（<2，人眼不可辨）、段内 ΔE 全 0.0；**F1=1.00 / 18 切点全中、50 项自测（新增 16 项色彩空间断言）、CLI 缓存命中 0.0s + 过期缓存检测全过**。桌面同名 `.ass` 已重新打好。
- **当前生效的显示域字心色**（与旧值一一对应）：青 `C8C703` ×10、暗青 `9B852E` ×1、鲑红 `547CF8` ×2 / `557CF8` ×1、亮红 `3D27EF` ×1、粉 `D87DF4`/`D77CF2` ×2、暗棕 `555C8C` ×1、深绿 `58753A` ×1；描边全部 `\3c&HFFFFFF&`。

### 第七轮：按用户建议「先识别字幕、再直接取色」的核查与加固（当前最终状态）
- 用户反馈「大部分 ok，小部分还是会有色差」，建议把字幕部分识别出来直接取色。
- **三条独立诊断，结论一致：取色值本身没问题**
  1. 用「时间稳定性 + 颜色簇」完全绕开几何判据 → 主簇几乎全是静止背景（黄绿裤子、红纸），判据失败，反证**必须先把笔画物理分割出来**；
  2. 用「白描边邻域膨胀 + 连通域面积」→ 同样被大面积背景淹没，说明现有白环孔洞的隔离不可替代（两条失败脚本已清理，勿重复造轮子）；
  3. 查 `feat_final.npz` 的逐帧 `core_bgr` → 19 段全部走白环分支，孔洞内颜色簇全是同色系抗锯齿、没有第二种颜色，逐帧无离群（中位 == 众数），**背景没有被混进来**。
- **新增独立基准** `tests/real/direct_truth.py`：每段取 7 帧、逐帧分割字心笔画后把像素**汇集到一个池子一次取色**（几万～十几万像素），完全绕开引擎的「每帧取色 → 帧级聚合」路径。结果 **19/19 段 ΔE 0.0–1.4**，色值与 ASS 逐字节对齐；输出 `direct_truth.png` 对照图。
- **按建议落地的改动**（`engine.py`）：
  1. `dominant_bgr(px, step, refine)` 新增「以众数为种子、在原始笔画像素里直接取稳健中心」的能力（profile `color_extract.refine_radius`）。**但实测默认必须关**：`refine=24` 会把白边抗锯齿的过渡像素一起纳入，把纯字心色往白色方向带，第 7 句与播放器截图真值的 ΔE 从 **1.0 退化到 2.2**。因此本片设 `refine_radius: 0`，能力保留供色散严重的其他片源调参。
  2. `_sample_colors()` 段内聚合从 `np.median` 换成**精确值众数** `dominant_bgr(cores, 1)`：万一某帧分割失效取到杂色，不会把整段拖成原片不存在的折中色；并先 `np.rint` 取整，消除 `int32` 截断相对 `ass_color(round)` 的系统性 −1 偏差。
  3. 自测 50 → **54 项**（新增 refine 边界、背景排除、帧级抗离群等断言）。
- **验收**：截图域 ΔE **1.0**；显示域 `color_diff` 19 段最大 **1.4**；跨帧笔画池 `direct_truth` 最大 **1.4**；F1=1.00 / 18 切点 / 54 项自测 / CLI 缓存命中 0.0s 全过。桌面 `.ass` 已重打，色值回到 `C8C703` 等最优值。
- **诚实结论**：这一轮**没有找到任何取色值错误**。用户看到的「小部分色差」更可能来自**渲染层**：原片字幕是「彩色字心 + 深色细描边 + 白色粗描边」的双层结构、字号大笔画粗，ASS 中文是单层白边 + 细笔画，白边占比不同会造成视觉稀释，暗色句（第 2 `9B852E`、第 11 `555C8C`、第 13 `58753A`）最敏感。**下一步需要用户指认具体是哪几句，或给一张修复后的同框截图**再针对性处理，切勿盲目改默认取色（会把已经准的 19 句带偏）。

### 第八轮：双层描边复现（用户截图指认「底色 → 黑边框 → 白边框」）
- **用户给出的同框截图终于把「小部分色差」定位到渲染层**：原片日文大字是**三层结构**，而 ASS 中文只有单层细白边。直接量截图像素：
  - 日文横截面扫描线反复出现 `青字心 5–25px → 深色 2–3px → 白色 4–10px`；白边中位 `BGR(254,254,254)`、字心众数 `RGB #00C8C8`（与 ASS `\c&HC8C703&` 一致）；
  - ASS 中文横截面只有 `青字心 3–5px → 白色 2px`，**几乎没有深色像素**。差分统计：旧单层黑边仅 11 px，双层后 4909 px。
  - 所以色值从头到尾都是准的，观感偏浅来自「缺黑边隔离 + 笔画细 + 白边紧贴」的视觉稀释，不是取色错误。
- **修复**（`engine.py`）：新增 `layered_outline(text, layers)`，把一个事件拆成两条 Dialogue 叠加模拟双层描边（ASS 单行只能有一层 `\3c`）：
  - `Layer 0`（下）=`\bord11 \3c&H00FFFFFF&` 粗白边 + 同样的 `\c` 字心；
  - `Layer 1`（上）=`\bord4 \3c&H00202020&` 细黑边 + 同样的 `\c` 字心，盖住白边内侧 4px，露出外圈 7px 白边；
  - 无 `\c` 覆盖码的行（如 OP 固定文本）自动退回单层；`font_size` 可选行内 `\fs` 覆盖，本片设 0 = 沿用样式表 62，**刻意不改字号**以免压到上方日文字幕。
  - profile 新增 `speaker.outline_layers`（`enabled / inner_color / inner_bord / outer_color / outer_bord / font_size`），`enabled: false` 一键退回单层。
- **参数选择靠实渲染，不靠猜**：`tests/real/render_check.py` 用 ffmpeg + libass 把 5 组参数烧到原帧（先 `convert_image_space` 到 BT.709 显示域），再用「渲染帧 − 原帧」差分精确隔离 ASS 中文像素。对比试了 fs62/76/86/96 与 i4o11/i5o13/i6o15，最终选 **fs62 i4 o11**：三层清晰、字号不变、排版零风险。产物 `render_check.png`（5 组同框）与 `outline_before_after.png`（修复前后放大对照）。
- **兼容性处理**：ASS 物理行数 19→38，所有解析 ASS 的验证脚本（`color_diff` / `display_check` / `direct_truth` / `diag_color`）统一跳过 `Dialogue: 0,`（外白边副本），`color_card.py` 仍走引擎 `events` 不受影响；`autosub()` 返回新增 `ass_lines`，CLI 干跑显示「19 段 -> 19 行，ASS 物理 38 行（双层描边 ×2）」。
- **验收**：字心色值**一个字节都没改** —— 截图域 ΔE 1.0、显示域 19 段最大 1.4、跨帧笔画池最大 1.4；**F1=1.00 / 18 切点全中、64 项自测（新增 10 项双层描边断言）、CLI 缓存命中 0.0s** 全过。桌面同名 `.ass` 已重打。
- ⚠️ ~~**双行方案的代价**：翻译必须同步改两行~~ **第九轮已解决**：改为「母版单行 + 边框后嵌入」，见下。

### 第九轮：找到灰风字幕组脚本，改为「边框后嵌入」（用户提示「不用一次改两行」）
- **找到的脚本**：`D:\Aegisub\aegisub-portable\automation\autoload\multiborder.lua`，头部 `script_name = "灰风字幕组/多边框 v2.0"`、`script_author = "NoiR"`。同目录还有 `cocktail.lua`（颜色分层 v1.1）与 `format.lua`（格式化 v1.1），也是灰风字幕组的。
- **重大发现**：上游自带 `config/flag.txt` / `parako.txt` 的样式名 `...#正文#1`、`白边框#正文#2`、`黑边框#正文黑#2` **本来就是按这个宏的命名规范写的** —— 原作者的工作流就是「生成单层 #1 字幕 → 翻译 → 最后跑一次宏批量嵌入边框」。前八轮在引擎里直接生成双行，其实是绕开了原设计。
- **宏的规则**（已逐行核对并复刻）：样式名 `<样式名>#<组>#<层数>` 或 `<样式名>#<层数>`；`#1` = 顶层字幕，`#2/#3…` = 由内到外的边框；同组才叠加；组内必须有 `#1` 根样式；同层重复会中止。运行时对每个 `#1` Dialogue 行做深拷贝、依次套用 `#2/#3…`，顶层 Layer 抬高、边框层由内到外 Layer 递减，插在原行后面，行内 override（含 `\c`）原样保留。
- **落地**（`engine.py` / `cli.py` / `tools/embed_outline.py`）：
  - `config/parako_vertical.txt` 补 `白边框#正文#2`（bord11 / 白边），两个 `#1` 样式 Outline 3→4（黑细边）；描边色与宽度**全部移到样式表**，母版行内只留 `\c` 字心色（`master_text()` 剥掉 `\3c`/`\bord`，否则会把黑边覆盖成白色）。
  - `speaker.outline_layers.mode: "post"`（缺省 `embedded` = 第八轮的生成期双行，其他 profile 不受影响）。`render(master=True)` 出 19 行母版，`render()` 由 `embed_outline()` 后嵌入出 38 行成品；`autosub()` 一次写出两份，CLI 报告分别列出。
  - `embed_outline()` 是 Lua 宏的 Python 等价实现，额外加了**幂等保护**（已嵌入的句子不再叠加）；离线工具 `tools/embed_outline.py` 支持 `-o / --inplace / --check`，输出与 CLI 成品**逐字节一致**。
- **验收**：`tests/real/post_embed_check.py` 用 ffmpeg/libass 把「旧版行内 `\bord`/`\3c` 双行」与「新版样式表 #1/#2」烧到同一显示域原帧，**差异像素 0 / 最大通道差 0**；截图域 ΔE 1.0、显示域 19 段最大 1.4、跨帧真值一致、**F1=1.00 / 18 切点全中 / 80 项自测（新增 16 项后嵌入断言）/ CLI 缓存 0.0s** 全过。
- **编辑工作流**（第十轮后行数 19/38 → **20/40**）：① 打开 `xxx.master.ass`（20 行，一句一行）填翻译；② 跑 `python tools/embed_outline.py "xxx.master.ass"`，或在 Aegisub 里对母版运行宏「灰风字幕组/多边框 v2.0」→ 选「全部」→ Run；③ 得到 40 行成品。⚠️ Aegisub 宏**不幂等**，别在成品上重复跑；Python 工具重复运行安全。

### 第十轮：短语气词整句漏检（用户截图「这里掉了个字幕」）
- **用户证据**：一张竖屏截图，画面里只有原片日文「え？」（青色字心 + 黑细边 + 白粗边），我们生成的中文一行都没有。
- **定位**：用一次性 SIFT 特征对齐（脚本用完已删）把截图匹配到 **f638 / 26.58s**；`tests/real/gap_frames.py` 逐帧量字幕带像素，确认 **f635–652（26.46–27.21s）** 只有两个字的「え？」（主字幕带 5093–5445 像素），而 `xxx.master.ass` 恰好在这 0.75s 是空档（第 17 句 25.50–26.46、旧第 18 句 27.21–28.33）。另一处空档 3.12–3.79s 主字幕带只有 3–4 像素，是真空白，无需补。
- **根因**：`TimelineEngine._presence_segments()` 在 `threshold_mode: ratio` 下把熄灭阈值定成 `p99 × peak_ratio × off_ratio = 0.2119 × 0.22 × 0.6 = 0.0280`。长句前景占比 0.087、空白 0.000019，而「え？」只有 **0.0247–0.0266**，刚好卡在阈值下面 → 迟滞判定「字幕熄灭」，整段被 presence 丢弃，hybrid 再也没有机会切它。**这是存在性判定问题，不是取色 / 描边 / 切分参数问题**，所以前九轮那些颜色结论全部不受影响。
- **修复**（`engine.py`）：ratio 模式新增「熄灭阈值下限」——取 p2 干净空白基线，`off_thr = min(原 off_thr, lo + (hi-lo) × off_floor_ratio)`，默认 `off_floor_ratio=0.08` → 本片 0.0170，短句 0.0247 稳稳保住，空白 0.000019 仍判 off。用 `min` 保证只会更不容易熄灭，**不会抬高阈值、不会新增误检**；参数可由 profile 的 `presence.off_floor_ratio` 覆盖，其余 profile 走 adaptive 模式不受影响。
- **验收**：
  - 段数 **19 → 20**，新段 `(635,653) = 26.46–27.21s`，其余 **18 个切点一个没动**、覆盖率 0.930→0.955；新段字心色 `&HC8C803&`（青，与「え？」一致）。
  - `tests/selftest.py` 新增 `[11] 短语气词` 4 项断言（新逻辑保住短句 / 旧逻辑确实丢 / 空白不误判 / 参数可调），**84 项全过**。
  - `tests/real/color_diff.py` 20 段显示域 ΔE 最大仍 **1.4**，新段 **1.0**，段内 ΔE 全 0.0；`direct_truth` 口径未变。
  - `tests/real/missing_fixed.py` 用 ffmpeg/libass 把 f638 原帧 + 第 18 句实渲染，差异像素 16073，`missing_fixed.png` 前后对照确认中文已出现在「え？」下方（三层描边不变）。
  - `tools/embed_outline.py --check` 幂等通过；母版重嵌与 CLI 成品**逐字节一致**；`py_compile` 全过。
  - `tests/real/missing_probe.py` 加「短句低门槛」扫描（不再只靠迟滞阈值），复跑只剩首句 1 帧边界误差，**26.46–27.21s 不再报缺口**。
- **交付**：桌面 `xxx.master.ass` **20 行**（新增第 18 句 26.46–27.21s，对应「え？」），`xxx.ass` **40 行**。⚠️ 母版第 18–20 句编号顺延，翻译以新母版为准；旧 19 行母版已被覆盖（之前是「示范性字幕N」占位文本，无真实翻译损失）。
- ⚠️ 这一轮**没有动任何取色 / 描边 / 色彩空间代码**，第九轮的双层描边参数与 `config/parako_vertical.txt` 样式表完全沿用。

### 第十一轮：二期开工，M0 基线 + M1 动态字幕带 ROI（用户「自己设定目标，按既定计划开工」）
- **完整调研与计划见** `AutoSubtitle_二期调研与计划.md` 第 10 节。四个决策由 agent 自定：本期只做 M0+M1、按可打包分发选型（只用 Apache-2.0/MIT）、翻译默认纯本地、**保留无 OCR 快速路径为默认**。
- **M0 实测推翻了一个计划假设**：`rapidocr-onnxruntime 1.2.3` 的 det 全片 y 主峰很准（1200–1280 / 中位 1263），但逐帧覆盖率仅 **0.431**，默认 rec 对日语描边艺术字大量输出中文乱码 → **M2 不能沿用默认 rec 模型**。反而工程自有的 HSV 前景掩码全画面滑窗更快更准（原片 26/31 命中、下移 400px 后 6/8 命中），且零新依赖。故 M1 改为 **HSV 滑窗为主、OCR det 可选交叉验证**。
- **新增 `dynamic_roi.py`**（不 import engine，避免循环依赖）：`band_center_from_mask()` 纯函数滑窗定中心；`estimate_offsets()` 稀疏采样 → 限制搜索 y 0.35h–0.95h（挡住顶部橙色标题）→ 时间块中位 + 块间中值滤波 → 逐帧 y 偏移；`shift_box()` **只平移 y、保持框高不变**（presence 是「字幕像素 / ROI 面积」，框高一变迟滞阈值全失准）。
- **死区 `dead_zone_ratio=0.5` 是必须的**：第一版照单全收滑窗中心，在原片把 ROI 上移 63px，裁切内容一变就 20 段→22 段、还冒出错色 `798DD6`。加死区后偏离不超过半个框高就完全不动。
- **接线**：`engine.py` 按帧平移 detect / speaker 框，`color_signature()` 仅在 dynamic 模式纳入 ROI 配置（**fixed 签名不变，旧缓存继续可用**）；profile 加 `roi.mode: "fixed"` + `roi.dynamic` 配置块；CLI 加 `--roi-mode fixed|dynamic`。
- **验收**：**99 项自测**（新增 15 项动态 ROI 断言）；fixed 母版/成品与改动前**逐字节一致**；原片 dynamic 偏移 `[0,0]`、母版同样逐字节一致；色差 / 漏字幕 / 后嵌入 / 幂等全过；**扰动片（字幕带 +400px）presence 峰值 0.034→0.215（×6.3），19 个真值切点 ±3 帧命中 8→19**。扰动片切出 24 段（比原片多 4–5 刀）是重编码噪声过切、非漏切，留待 M2 文本层去重。
- ⚠️ **环境坑**：装 `rapidocr-onnxruntime` 会顺带拉 `opencv-python 5.0` 覆盖掉 `opencv-python-headless 4.14` 的 cv2 目录。已卸载两者并用 `--no-deps` 重装 4.14.0.94 复核。以后加视觉依赖一律 `--no-deps` 或独立 venv，装完立刻查 `cv2.__version__` 并跑自测。
- **未完成**：M0 的 ASR 句级偏差基线（M3 才用得到，避免提前引入 CC-BY-NC 依赖）、M2 日语 rec 模型横评、M3–M5。启用动态 ROI：`$V cli.py -p parako_vertical -i 视频.mp4 --roi-mode dynamic`。

### 第十二轮：二期 M2-1 / M2-2 第一步（日语 OCR 选型 + 逐句文本层）
- 用户要求「每一步做好记录、存档，换 AI 也能接手」→ 已把权威文档迁到工作区 `docs\`、新增 `HANDOFF.md` / `CHANGELOG.md` / `MEMORY.md`，源码上级目录旧文件标为历史快照。**完整结论见 `docs\AutoSubtitle_二期调研与计划.md` 第 11 节**。
- **根因**：`rapidocr-onnxruntime 1.2.3` 自带 `ch_PP-OCRv3`（中文小字典，det 2.3MB + rec 10.2MB）。HuggingFace 直连超时，`hf-mirror.com` 可用；`tools/fetch_ocr_models.py` 下载 PP-OCRv5 det(84MB) / CJK rec(80.6MB) / 字典到 `models/ppocrv5/`（已忽略，换机器需重取）。
- **M2-1 横评**（`tests/real/m2_ocr_bench.py`，同一批 20 帧）：`baseline_v3` 覆盖率 0.526 / 假名占比 0.031；`v3_lowthr` 0.842 / 0.028；`v5det_v3rec` 0.737 / 0.069（84MB det 更慢更差，弃用）；**`v3det_v5rec` 1.000 / 0.677 / 置信 0.74** ← 选定。**瓶颈在识别字典不在检测模型**：保留 2.3MB v3 det + 低阈值，只换 80MB PP-OCRv5 CJK rec。
- **接口坑**：1.2.3 的 `rec_keys_path` 没映射到 `config['Rec']['keys_path']`，换字典报 `character_dict_path should not be None`；`ocr_backend.py` 内做进程内补丁，不改包文件。
- **M2-2 第一步**（`tests/real/m2_text_layer.py`）：复用已验证时间轴，20 段各取 2 帧 OCR，按 bbox y 分「字幕带 / 其它区域」→ **20/20 段读出日语文本**，平均假名占比 **0.813**（默认模型 0.031），置信 0.62–0.92；第 18 段 `え?` 正是第十轮补回的短句；**8/20 段**检出顶部标题「紙を最後に」与能力标签「修复系/拒絶系」→ ③ 分类原料成立。
- ⚠️ 已知识别误差：小假名/长音混淆（`ちよっと`、`破つた`、`ゲ一ム`、`レべじやいじん`），属文字后处理，别去调时间轴或取色。
- **本轮 OCR 未接入 engine 主链路**，桌面两份 ASS 产物未变（20 行 / 40 行），一期成果零影响。新增 `ocr_backend.py`、`tools/fetch_ocr_models.py`、`tests/real/m2_ocr_bench.py|json`、`m2_text_layer.py|json`；`.gitignore` 忽略 `models/`。

### 第十三轮：M2-2 / M2-3 文字层接入 engine + 分类标记
- **完整结论见 `docs\AutoSubtitle_二期调研与计划.md` 第 12 节**。新增 `text_layer.py`（不 import engine）：复用已验证时间轴，每段取 2 帧 OCR → 段内多数投票 → 置信度门槛 → 回填 `Segment.text`；按 bbox y/高度分 `subtitle / title / label / other`，非对白文字存 `Segment.ocr_extras`，类别并集写进 ASS **Actor 列**（`[+标题]` `[+标签]` `[+其它]` `[?]`），`style_map` 留作可选样式映射。
- `engine.py`：`Segment` 加 5 个 OCR 字段；`build()` 抽出 `_compose_events()` + `refresh_events()`；`autosub()` 在 build 后按需 `apply_text_layer()`；返回值加 `ocr` 报告。`cli.py --ocr`；profile `ocr.enabled: false` **默认关闭**，`color_signature()` 不含 ocr，旧缓存继续可用。
- 修两个实测缺陷：① 分类原本只在 `extras`、ASS 看不见 → 增加 `other_kinds` 并集与 `[+标题]` 标记；② 第 6 段「不知火蛍」+「能力：炎」被拼成一句 → 带内按 y 距带中心取最近一簇（`line_group_tol=50`），其余归入 extras。
- **验收**：**121 项自测全过**（+22）；`--ocr` 实片 **20/20 段识别**、低置信 1 段、**9 种非对白文字**、母版 20 行 / 成品 40 行；第 6 段修回「不知火蛍」、第 18 段「え?」带 `[?]`；**默认模式母版/成品逐字节一致**；色差 ≤1.4、漏字幕仅 1 帧边界、`--check` 幂等、OCR 样例母版重嵌 == 成品、cv2 4.14.0。
- **样例存档** `tests/real/m2_ocr_sample.master.ass` / `.ass`（不覆盖桌面占位版）。`--ocr` 全片约 163 s，属可选增强。
- 未做（当时）：独立标题事件与样式表扩展、低置信复核通道、M3/M4（小假名校正已于第十四轮完成，人工 CER 抽检仍待做）—— 前三项已于第十六轮完成，见第 3 节第十六轮。

### 第十四轮：小假名/长音文字后处理 + 权威文档矛盾修订 + 固定开场白

- 用户给出「先读哪些 / 谁是权威 / 哪些别碰 / 读完先别动手」的开场白，让新 AI 先对齐；本轮按确认执行：**先修文档、再落代码**。
- **文档**：`HANDOFF.md` 第 0 节收录开场白（易变状态委托第 2/8 节，**不新增第四份文档**）；修掉本文件第 2/7 节误把历史快照当权威的路径、第 6 节「19 行」与「未引入 OCR」、GUI 优先级，以及计划书头部「未改代码」、风险清单「84 项自测」、det-only 动态 ROI 方案未回写、第 8 节决策点仍是问句、10.6/11.5 旧待办等过时 / 矛盾点。
- **代码**（`text_layer.py`）：新增 `OCR_TEXT_FIXES` 与纯字符串函数 `normalize_ocr_text()`，只精确替换 5 条**已观测**误识；profile `ocr.normalize_text` 开关只在 `--ocr` 分支生效，每帧候选保留 `raw_text`，`apply()` 报告加 `normalizations` 供 CER 抽检。**不动时间轴 / 取色 / 描边 / `color_signature`**。刻意不做字符级全局替换，漏字复合错留给人工 CER。
- **验收**：**132 项自测**（+11）；默认路径 A/B（有 / 无 `normalize_text`）母版与成品**逐字节一致**，且与桌面现有 20/40 行产物逐字节一致；`color_signature` 不变、旧缓存可用；色差 ≤1.4、漏字幕仅首句 1 帧边界、后嵌入幂等 / 重嵌 == 成品、libass 差分 0 像素、M1 扰动片 19/19 切点、cv2 4.14.0；`--ocr` 实片 20/20 段（192s），新旧样例 diff **仅 3 行台词**（`ちよっと→ちょっと`、`レべじや→レべじゃ`、`ゲ一ムになつてる→ゲームになってる`），时间码 / 字心色 / Actor 标记一字未动。
- **存档**：新增 `tests/real/m2_ocr_sample_norm.master.ass|.ass`（校正后），旧 `m2_ocr_sample.*` 保留作 raw 对照；桌面两份 ASS 未改。完整结论见 `docs\AutoSubtitle_二期调研与计划.md` 第 12.6 节。
- **未做（当时）**：人工 CER 抽检、独立标题事件 / 样式表扩展、低置信复核通道、M3/M4 —— 前三项已于第十六轮完成，见下。

### 第十五轮：把 OCR 校正后的 ASS 放到桌面（仅交付）

- 应用户要求，把 `tests/real/m2_ocr_sample_norm.*` 的逐字节副本放到桌面：`…#パラ高.ass`（成品，与视频同名可自动加载）与 `…#パラ高.OCR识别.master.ass`（母版）；基线 `…#パラ高.master.ass` 刻意不覆盖。复核时桌面基线一度消失，第十六轮已按 SHA256 等价副本恢复。详见 `CHANGELOG` 第十五轮。

### 第十六轮：人工 CER 抽检结论 + 独立标题事件 + 低置信复核通道

- **用户确认**：看过 3 张画面对照截图后评价「纯代码识别效果已经非常好、虽有小瑕疵」，并询问是否用了大模型 → **没有**。`ocr_backend.py` 是本地 `rapidocr-onnxruntime` + PP-OCRv5 CJK ONNX 模型（`models/ppocrv5/` 共 165MB、不入库）+ 纯 `str.replace` 后处理，全仓无 LLM / VLM / 在线 API 调用。**用户偏好「纯 OCR、不引入大模型」已写入长期笔记**，详见计划书 12.7。
- **① 人工 CER 抽检**：用户提供 3 段真值 —— 第 06 段标题卡 `不知火蛍 / 能力：炎`、第 12 段 `もう破れたとかのレベルじゃないじゃん`、第 14 段 `いやよく戻せたな`；**不扩 `OCR_TEXT_FIXES`**（都是漏字 / 复合错，硬规则会误伤），并更正此前猜的 `レベルじゃないん`。全片 20 段真值仍待逐段核对，3 段样本不能外推全片 CER。
- **② 独立 ASS 事件**：`build_extra_events()` 纯函数 + `ocr.extra_events`（默认 false）/ CLI `--extra-events`，把 `Segment.ocr_extras` 做成独立 Dialogue，**复用段原有 style、只在 Name 列标 `[独立标题]` / `[独立标签]` / `[独立其它]`**；刻意不碰 `config/parako_vertical.txt`（加一行样式会让默认 ASS 头部变化、破坏逐字节一致）。实片 20 段 → **31 行事件**（20 对白 + 11 独立）/ 成品 62 行，「能力：炎」独立成行。
- **③ 低置信复核通道**：report 新增 `low_conf_segments`；`render_review_text()` 纯函数 + `ocr.review_file` / CLI `--review` 额外写 `out.review.txt`（低置信段 raw→校正文本 + 置信度 + Actor、非对白文字、校正命中）。**不进 ASS、不自动改文本**。
- **验收**：**149 项自测**（+17）；默认路径 C/D（有 / 无三个新键）逐字节一致、`color_signature` 不变；`--ocr` 但新开关全关（F）与第十四轮 `m2_ocr_sample_norm.*` **逐字节一致**；开开关（E）去掉 `[独立…]` 行后 == F；后嵌入幂等 / 重嵌 == 成品 / libass 差分 0 像素 / ΔE≤1.4 / 漏字幕仅首句 1 帧 / M1 19/19 / cv2 4.14.0；桌面基线 SHA256 `343c54f5…` 未变。
- **踩坑（重要）**：首跑两次 OCR 实片都挂在 `'TextLayer' object has no attribute 'features'` —— 新代码在 `apply()` 里取 `self.features.pts`，而 `__init__` 只存了 fps / count；纯函数断言抓不到，且要跑到第 18 段低置信才触发。已补实例属性 + 实例级断言 + **2 段真视频 mock-reader 冒烟**（先冒烟再跑长实片）。`post_embed_check.py` 加可选 `AUTOSUBTITLE_ASS` 环境变量，因为桌面同名 `.ass` 已是 OCR 成品、不再含「示范性字幕4」。
- **存档**：`tests/real/m2_ocr_sample_extra.master.ass|.ass|.review.txt`。完整结论见计划书 12.8。
- **未做**：20 段完整 CER 真值人工核对、M3（ASR 校验 + M0 欠的句级偏差基线）/ M4 翻译、GUI 接入 / exe 重打包 / OP 真实帧验证。

## 4. 当前生效的关键参数（`profiles/parako_vertical.json`）

```
style_file              config/parako_vertical.txt
color_space             auto      # ffprobe 探测 bt709；可设 bt709/bt601/none
detect.method           hybrid
detect.min_gap          {fps_ratio: 0.125, offset_frames: 0}   # 24fps -> 3 帧
presence.mode           color
presence.threshold_mode ratio      (peak_ratio 0.22, off_ratio 0.6, hysteresis 0.15)
presence.off_floor_ratio 0.08    # engine 默认值：熄灭阈值下限 = 空白基线 + 8% 量程，保住短语气词
presence.min_hold_frames 2 / merge_gap_frames 1 / peak_cap 0.35
presence.color          white HSV [0,0,225]-[179,55,255]; accent 青 [76,95,150]-[105,255,255] / 粉 [148,70,150]-[179,255,255]; outline_dilate 11
                        # 注：字段名是历史遗留，white 实际是白色描边、accent 实际是彩色字心
speaker.mode            sample_color
speaker.fixed_style     原文同色#正文#1
speaker.sample_stride   1        # rates / 换句信号，逐帧
speaker.color_stride    2        # 取色轮廓检测的稀疏步长
speaker.color_margin_frames 2
color_extract.mode      geometry  # sat = 旧版中位数逻辑（A/B 用）
color_extract           white_sat_max 70 / white_val_min 205 / color_sat_min 55 / color_val_min 120
                        min_pixels 120 / hole_min_area 8 / hole_max_area 8000 / ring_dilate 9
                        tophat_kernel 25 / quant_step 12 / refine_radius 0 / snap_white true
                        # refine_radius>0 = 以众数为种子纳入邻近笔画像素取平均色；本片实测会引入白边抗锯齿，保持 0
outline_layers.enabled  true     # 关掉即退回单层白边（20 行 ASS）
outline_layers.mode     post     # embedded = 生成期展开双行；post = 母版单行 + 最后后嵌入
outline_layers          inner_color &H00202020& / inner_bord 4（黑色细内边）
                        outer_color &H00FFFFFF& / outer_bord 11（白色粗外边，露出 7px）
                        font_size 0 = 沿用样式表字号 62；>0 则行内 \fs 覆盖
                        # ⚠️ post 模式下这两组值由样式表承担，profile 里的仅 embedded 模式生效
样式表 parako_vertical.txt
                        原文同色#正文#1 / 未定义#正文#1 = 顶层（bord4 / &H00202020& 黑边）
                        白边框#正文#2 = 边框层（bord11 / &H00FFFFFF& 白边）
                        # 命名遵循灰风 multiborder.lua：<样式名>#<组>#<层数>
输出两份               xxx.master.ass（20 行，翻译改这份） + xxx.ass（40 行，挂播放器）
roi.mode              fixed     # 默认固定字幕带；dynamic 自动跟随上下移动，--roi-mode 可覆盖
roi.dynamic           source hsv（OCR det 可选交叉验证）/ sample_every 12 / block_seconds 4
                      min_peak 3000 / search_y 0.35–0.95 / max_shift_ratio 0.35
                      dead_zone_ratio 0.5  # 偏离不超过半个框高就不动，防止切点/取色漂移
                      # ⚠️ 只平移 y、保持框高；框高一变 presence 占比分母就变、阈值全失准
ocr.enabled           false     # 默认关闭；--ocr 或改 true 才启用 OCR 文字层
ocr.normalize_text    true      # 只在 --ocr 分支生效；精确替换已观测的小假名/长音误识，false 回退原文
ocr.extra_events      false     # 默认关；--extra-events 把非对白文字做成独立 ASS 事件（复用段样式、Name 列标类别）
ocr.max_extras_per_segment 4   # 每段独立事件上限，同段同文本去重
ocr.review_file       false     # 默认关；--review 额外写 <output>.review.txt，不进 ASS、不自动改文本
ocr                   frames_per_segment 2 / min_confidence 0.6 / band_margin 60
                      title_min_height 40 / line_group_tol 50
                      mark_kind / mark_low_conf / mark_extra_kinds true
                      style_map {}  # 可选：按 kind 映射不同 #1 样式（需自行扩展样式表）
roi.detect / roi.speaker  基于 1080×1920 的相对坐标，字幕带 y≈1180–1380 / x≈20–1060
```

## 5. 常用命令

```bash
cd "C:/Users/神成惠/WorkBuddy/2026-11-06-05-25-48/_autosubtitle_src"
V=".venv/Scripts/python.exe"

# 端到端打轴（同色模式）
$V cli.py -p parako_vertical -i "视频.mp4" -o "输出.ass" --debug-text --quiet

# 调参：先存特征缓存，之后反复试阈值不必重解码
$V cli.py -p parako_vertical -i "视频.mp4" --features tests/real/feat_final.npz --dry-run
$V cli.py -p parako_vertical -i "视频.mp4" --method phash --dry-run     # 新旧对比
$V cli.py -p parako_vertical -i "视频.mp4" --ocr --review --extra-events -o "输出.ass"  # 可选：日语台词 + 独立非对白事件 + 输出.review.txt
AUTOSUBTITLE_ASS="<默认路径成品>.ass" $V tests/real/post_embed_check.py  # 桌面同名 .ass 已是 OCR 成品时

$V cli.py --list-profiles
$V tools/embed_outline.py "xxx.master.ass"          # 母版 -> 成品（等价 Aegisub 灰风宏）
$V tools/embed_outline.py "xxx.master.ass" --check  # 只报告新增行数，不写文件
$V cli.py -p parako_vertical -i "视频.mp4" --roi-mode dynamic --dry-run   # 动态字幕带定位
$V tests/selftest.py                    # 174 项自测（含 M3 21 项；历史分解见 CHANGELOG）
$V cli.py -p parako_vertical -i "视频.mp4" --ocr --debug-text -o out.ass  # 可选 OCR 文字层
$V tests/real/m0_baseline.py            # M0：OCR det 定位 / 日语文本可用性基线
$V tests/real/m0_hsv_probe.py           # M0：HSV 全画面滑窗可行性
$V tests/real/m1_shift_test.py          # M1：字幕带 +400px 扰动片验收
$V tools/fetch_ocr_models.py --files rec,dict   # M2：换机器后重取 OCR 模型
$V tests/real/m2_ocr_bench.py --only v3det_v5rec   # M2-1 选定配置横评
$V tests/real/m2_text_layer.py          # M2-2 20 段逐句日文文本
$V tests/real/bench.py                  # 真值基准 + 时间轴对比图
$V tests/real/short_inject.py           # 短语气词注入对照
$V tests/real/color_card.py             # 重新出片 + 显示域颜色对照色卡
$V tests/real/diag_color.py             # 逐段像素颜色分布诊断
$V tests/real/diag_gt.py                # 独立真值：白环孔洞量字心色（cv2 域）
$V tests/real/color_diff.py             # 色差核查：显示域 ASS 值 vs 原片真值 + 色卡
$V tests/real/display_check.py          # 截图域回归：ASS 第7句 vs 播放器实测 #00C8C8
$V tests/real/direct_truth.py           # 独立真值：7 帧笔画像素汇集后一次取色 vs ASS
$V tests/real/render_check.py           # ffmpeg/libass 实渲染 5 组描边参数 + 前后放大对照
$V tests/real/post_embed_check.py       # libass 差分：后嵌入成品 vs 旧双行，差异须为 0 像素
$V tests/real/missing_probe.py          # 漏字幕回归：找「画面有字幕但 ASS 没覆盖」的帧段（含短句低门槛）
$V tests/real/gap_frames.py             # 逐帧量两处空档的主字幕带像素，定位短句
$V tests/real/missing_fixed.py          # libass 实渲染 f638，输出修复前后对照图
```

> 换取色参数后要重生成缓存：`$V -c "from engine import *; p=load_profile('parako_vertical'); f=extract_features('视频.mp4',p); f.save('tests/real/feat_final.npz')"`。签名不符时 CLI 会自行忽略旧缓存。

## 6. 遗留待办与风险（新对话优先看这里）

1. ~~GUI 未接新引擎、exe 未重新打包~~ **第二十一轮已收尾**：`gui_app.py` 用 QThread 跑 `cli.run_one`（进度 / 协作取消 / 可读错误），`main.py` 无参数进 GUI、带参数转 CLI；`AutoSubtitle.spec` 重写并打包 onedir，交付到 `Desktop\AutoSubtitle\AutoSubtitle_新版\`，**桌面旧 exe 未改动**。exe 跑同输入产出与默认基线逐字节一致。exe **不含 `models/`**，要用 OCR / ASR 需另放 `_internal/models/`。M4 已完成真实 DeepSeek 20 行译文验收（`.env` 的 Key 必须加双引号），M5 已完成实片与 libass 验证。二期全部收尾；剩余可选项（exe 内置模型 / 真实 OP 样片 / 译文精修）开工前先问用户。
2. ~~`config/` 被 `.gitignore` 忽略~~ **已修复**：`.gitignore` 末行由 `config` 改为 `config/*` + `!config/parako_vertical.txt`，`git status` 已能看到 `?? config/`，不再需要 `git add -f`。
3. **OP / 转场后处理已在引擎实现**：第二十一轮确认当前竖屏样片**没有 OP / 转场配置**（缓存相关哈希全零，画面里的标题卡不是 OP），因此不伪称做过真实 OP 片源验收；已用真实 `flag` 配置补 6 项回归（精确命中、汉明 9/10 阈值边界、指定序号、无配置不误命中、转场连续帧）。真实 OP 片源验收需另找样片。
4. **同色模式的几何判据按「亮白环 + 高饱和字心」标定**：本片 20 句全部走白环分支；`tophat + 距离变换` 回退路径只在合成图上验过（自测第 7 组），**未用真实「白字 + 彩色描边」片源复验**。其他频道启用前需各自标定 `presence.color` 的 HSV 范围与 `color_extract` 阈值。
5. ~~**短语气词的放宽参数尚待真实短句片源复验**~~ **第十轮已完成复验**：真实短句「え？」暴露的是 presence 熄灭阈值问题（不是 `min_gap`），已修并补进 ASS，见第 3 节第十轮。若还想更激进可把 `min_gap` 降到 2 帧，但本片 18 个切点已全中，无必要。
6. 青/粉曾只是描边色、不等于角色身份 —— 现已按用户要求**取消角色划分**，此项作废。
7. 可拖拽校对界面 / SRT·VTT 导出**仍未引入**；⚠️ **OCR 文字层已在第十三轮接入**（`ocr.enabled=false` 默认关闭、`--ocr` 启用，见第 3 节第十三轮），属可选增强、默认产物逐字节不变。**M3 的 ASR 校验已于第二十轮完成**（whisper.cpp，默认 `--asr` 关闭，只读报告，见计划书第 13 节），不要再按早期清单把 Whisper 写成「未引入」。
8. `tests/real/` 下除 `feat_final.npz` 外的 `feat_*.npz` 都是第三轮实验产物，**颜色数据已过期**；脚本只引用 `feat_final.npz`，但别拿旧缓存当颜色真值。
9. **深浅不一是原片设计，不是 bug**（7 种色明度差近 2 倍），但「整体偏绿偏亮」曾是**真 bug** —— 第五轮的 ΔE=0.0 是同源解码造成的假象，第六轮已修。若日后用户希望视觉统一，应做成**配置驱动的可选「统一色板」模式**（按色相分组取代表色或统一明度），默认仍照抄原片；切勿直接改默认取色。
10. **换频道/换片源必须先确认色彩空间**：`engine.detect_color_space()` 有 ffprobe 时读标记，无 ffprobe 时按分辨率推断（HD→bt709）。BT.601 的 SD 源、或标记缺失但实际是 BT.601 的老片，需要在 profile 里显式设 `color_space: bt601`；若字幕是纯白/灰等中性色则矩阵不影响结果。其他频道的 `presence.color` HSV 阈值也都要在各自 cv2 解码域里重新标定。
11. 按用户要求**先解决颜色识别，再解决其他问题**：第六/七/八/九轮只动颜色与输出链路；颜色收尾后**第十轮开始处理其他问题**（短语气词漏检已修复并复验）。GUI 接入、exe 重打包、OP 真实帧验证**仍刻意未动**，保持待办状态。
12. ~~「小部分还有色差」尚未定位~~ **第八轮已解决**：用户截图指认原片是「字心 → 黑细边 → 白粗边」三层结构，已用两条 Dialogue 叠加复现（见第 3 节第八轮）。**取色值一个字节都没改**。日后再有色差反馈，先确认是不是别的片源用了不同描边配色/宽度，用 `speaker.outline_layers` 调参或 `render_check.py` 实渲染挑参数，别改取色默认值。
13. ~~**双行 ASS 的编辑代价**：翻译必须同步改两行~~ **第九轮已解决**：改用 `xxx.master.ass` 单行母版，翻译只改 **20 行**（第十轮补回「え？」后由 19→20 行，成品 38→40 行），最后用 `tools/embed_outline.py` 或 Aegisub 灰风宏后嵌入边框。**两个易踩的坑**：① 换片源要调 `inner_bord / outer_bord` 时，post 模式**必须同步改 `config/parako_vertical.txt` 的 #1/#2 样式**，只改 profile 不生效（profile 里那两组值在 post 模式仅作记录）；② Aegisub 灰风宏不幂等，别在成品 `.ass` 上重复跑；Python 工具重复运行安全。本组参数按 1080×1920 竖屏、字号 62 标定。

14. **二期 M0+M1 完成**（第十一轮，计划书第 10 节）；**M2 已全部完成并收尾**：文字层接入与分类（第十二、十三轮）、小假名/长音后处理（第十四轮，12.6）、独立非对白事件与低置信复核（第十六轮，12.7 / 12.8）、20 段 CER 真值核对与全画面字幕定位（第十八轮，12.10）、效果字「あ」补齐与 `--ocr-zoom` 实测接入（第十九轮，12.11）。**当前队首是方向决策，不是继续补 M2 / M3**：M3 已于第二十轮完成；M4（翻译）需用户明确授权，换 rec 模型也需重新标定。具体顺序以 `HANDOFF.md` 第 8 节为准。**OCR 文字层默认关闭**，启用用 `--ocr`（单路实片约 192s，两路并行各约 404s）；增强开关 `--review` / `--extra-events` / `--ocr-zoom` 均默认关，`--ocr-frames N` 是默认值为 2 的数值参数。⚠️ **没有用大模型 / VLM**：本地 `rapidocr-onnxruntime` + ONNX 模型 + 纯字符串后处理，用户认可这个纯代码方案、不引入 LLM。第十五轮把 `--ocr` 校正后母版与成品复制到桌面（新增、不覆盖基线），第十六轮按 SHA256 等价副本恢复了消失的基线母版，详见 `HANDOFF.md` 第 2 节「当前产物」。默认仍走无 OCR 的 fixed 快速路径，动态 ROI 需 `--roi-mode dynamic`。⚠️ 加视觉依赖务必用 `--no-deps` 并复核 `cv2.__version__ == 4.14.0`；M2 模型不入库，换机器先跑 `tools/fetch_ocr_models.py --files rec,dict`。

15. **回归脚本依赖桌面文件**（第十六轮实测）：`tests/real/missing_probe.py` 读桌面基线 `master.ass`，`tests/real/post_embed_check.py` 读视频同名 `.ass` 并硬找「示范性字幕4」。桌面基线被移走会 `FileNotFoundError`；同名 `.ass` 换成 OCR 成品后会报「成品第 4 句应有 2 行，实际 0 行」。已给后者加可选环境变量 `AUTOSUBTITLE_ASS`（默认行为不变），跑回归前先确认桌面基线母版在位（SHA256 `343c54f5…763e3e`）。**权威副本一律在源码仓库 `tests/real/`，桌面副本以实际 `ls` 为准。**

16. **纯函数自测覆盖不到实例属性**（第十六轮白等 6 分钟的教训）：新增代码若在 `TextLayer.apply()` 里用 `self.features.pts`，必须确认 `__init__` 存了 `features`；首跑两次 OCR 实片都因此 `AttributeError`，且要跑到第 18 段低置信才触发。已补实例级断言 + **2 段真视频 mock-reader 冒烟**，以后先冒烟、再跑长实片。

## 7. 给新对话的建议开场

> 开场白模板已收进 **`HANDOFF.md` 第 0 节**（整段可复制，含必读顺序、权威路径、铁律、以及「先对齐再动手」的三条）。本文件不再单独维护一份，避免又多出一份会过时的文档；早期这里让人 @ 历史快照路径、并把「日语 rec 模型横评」列为待办，均已作废。
>
> **第十九轮补充**：第 0 节已升级为**自包含版本** —— 除上述内容外还带「当前状态速览」（M2 收尾、CER 5.41%→3.78%、OCR / ASR 增强开关默认关闭、174 项自测、队首待决策）与两条硬偏好（不引入大模型 / VLM；许可证只用 Apache-2.0 / MIT / BSD）。换对话后新 AI 看不到历史截图也能接手；易变数字仍以 `HANDOFF.md` 第 2 / 8 节为准。
>
> **第二十轮交接补充**：第 0 节已同步 M3 完成状态，并补入计划书第 13 节、`M3_ASR校验报告.json`、174 项自测与 whisper.cpp 中文模型路径规避法。当前一期 / M0 / M1 / M2 / M3 均完成；下一决策点是 M4，未获明确授权不得开工。
>
> **第二十一轮收尾完成**：M4 已完成真实 DeepSeek 20 行译文验收（20 翻译 / 12 跳过、前九列逐字不变、成品 64 行、重复运行复用不重复调用 API）。首轮 401 的根因是 `.env` 里 Key 没加双引号，**加引号后 `/models` 与 `/chat/completions` 双 200**。M5 授权字体匹配、样式副本与 libass 对照已完成。GUI 已接入并打包 onedir，交付 `Desktop\AutoSubtitle\AutoSubtitle_新版\`，旧桌面 exe 未动，exe 产物与默认基线逐字节一致。当前自测 **232 项**。二期全部收尾，详见计划书第 14 节与 `HANDOFF.md` 第 2 / 8 节。
>
> 用法：复制 `HANDOFF.md` 第 0 节 → 粘进新对话 → 等新 AI 复述理解、提出 1 个最小改动与验收方案、指出文档矛盾 → **确认后再让它动手**。当前该做什么看 `HANDOFF.md` 第 8 节。

补充片源时最好同时说明：频道/视频类型、是否含 OP、是否竖屏、**字幕是彩色字心白描边还是白字彩描边**。
