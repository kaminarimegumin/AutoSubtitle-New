# 技术调研与演进路线（ROADMAP）

> 调研日期：2026-12-29 · 适用基线：`v2.0.0`

## 现状定位

对比 GitHub 常见开源硬字幕提取项目（如 [`YaoFANGUK/video-subtitle-extractor`](https://github.com/YaoFANGUK/video-subtitle-extractor)、[`timminator/VideOCR`](https://github.com/timminator/VideOCR)、VideoSubFinder + RapidVideOCR），多数通用工具仍停留在「固定底部 ROI + 文本相似度去重 + 纯 `.srt` 输出」。

AutoSubtitle v2 在「竖屏/多说话人漫剧硬字幕 + 原片字幕直取色 + 防撞字 ASS 排版」上已覆盖上述空白。当前主力 OCR `PP-OCRv6` 在轻量 ONNX 推理速度与常规横排日文精度上仍处第一梯队，下一步重点不在于整体替换主引擎，而在于**花字低置信度兜底、时间轴边界精修、无黑边/渐变取色、轻量音频辅助与校对闭环**。

---

## GitHub 生态调研摘要

### 1. OCR 识别进阶

| 路线 | 代表项目 / 模型 | 技术特征 | 适配建议 |
| :--- | :--- | :--- | :--- |
| 动漫 / 游戏花字专精 ONNX | [`rtr46/meikiocr`](https://github.com/rtr46/meikiocr)、[`genshiai-daichi/baberu-ocr`](https://huggingface.co/genshiai-daichi/baberu-ocr)、[`muscgab/manga-ocr-charspot`](https://github.com/muscgab/manga-ocr-charspot) v2 / `manga-ocr-torchless` | 针对粗描边花字、变形片假名、竖排及拟声词训练；支持本地 ONNX（DirectML / CUDA / CPU） | **优先评估**：主流程维持 `PP-OCRv6`，仅对低置信度（`< 0.85`）或异形花字触发复核，替代或增强 `rec_cjk_v5` |
| 超轻量 VLM OCR | `PaddleOCR-VL`（0.9B，Apache-2.0）、`DeepSeek-OCR 2`（3B）、`LightOnOCR-3` | 具备上下文语义纠错能力，生僻汉字与花字识别率高，但需 2–6 GB 显存 | 仅作为未来独显可选扩展插件，按需复核少数疑难句；不进入默认便携包 |
| 系统内置 OCR | [`deltqz/oneocr-cli`](https://github.com/deltqz/oneocr-cli)（Windows 11 OneOCR） | 零模型体积，横排常规字体表现稳定 | 受系统 DLL 授权限制，不作为开源默认依赖 |

### 2. 时间轴与检测机制

- **切镜帧吸附（Shot-Change Snapping）**：参考 `TransNetV2`（轻量 ONNX）及 Aegisub TPP / `snap_scenechanges.py`，将距离镜头硬切点 `≤ 120 ms` 的起止边界自动吸附到切镜帧，消除跨镜头残影。
- **超轻量 VAD 辅助分类与漏轴提示**：引入 `Silero VAD` / `TEN VAD` / `FireRedVAD`（约 2 MB ONNX）作为软打分特征——有字但全程无人声时降权为道具/注释，人声密集但视觉无轴时在报告中标出疑似漏轴时间段。
- **热区帧间差分 / 时间中值预过滤**：借鉴 VideoSubFinder 思路，在字幕热区像素未发生实质变化时跳过重检，降低背景运动引发的碎轴并提升纯 CPU 吞吐。
- **无硬字幕纯生肉扩展路线**：后续若需支持无硬字幕视频，可结合 [`litagin/anime-whisper`](https://github.com/litagin/anime-whisper) + `TEN VAD` 分段 + `yohane`（MMS-300M 强制对齐）或 [`kaegi/alass`](https://github.com/kaegi/alass) / [`smacke/ffsubsync`](https://github.com/smacke/ffsubsync)。

### 3. 色彩提取与说话人绑定

- **时间方差字形掩码（Temporal Variance Glyph Mask）**：对同一轨迹的多帧对齐采样计算像素时间方差，低方差静止区域即为纯净字芯掩码；可解决无封闭黑边导致的背景渗色，并反哺 OCR 去噪。
- **上下三段渐变检测**：在纯净字芯掩码上按 Y 轴分上/中/下三段采样，当上下 `ΔE > 25` 时判定为渐变字并锁定主段色，避免帧间取色跳变。
- **轻量声纹 × 字幕色联合聚类**：结合 20–30 MB ONNX 声纹模型（`CAM++` / `WeSpeaker`）与视觉颜色联合聚类，在背景闪光污染颜色时稳定回拉角色归属，并向翻译层输出稳定的说话人标签以保障称呼一致。

### 4. 交互与工程闭环

- 参考 [`Agions/vidglyph`](https://github.com/Agions/vidglyph)、[`Dim145/SubtitleExtractor`](https://github.com/Dim145/SubtitleExtractor)，在 Web UI 中增加「两步确认模式」：打轴完成后先在列表内快速修正 OCR 错字或删除误检条目（附对应截帧缩略图），确认后再执行翻译与压制，减少后续进入 Aegisub 的返工量；并支持多视频拖拽批量队列。

---

## 分阶段演进计划（2026-12-30 按 Blind-30 与 GPT-6.3 Astra 审查重排）

> **验收核心四指标**：真实对白召回率、颜色极性/描边正确率、成片可读性对比度、每分钟人工返工时间。

### P0｜立即做（成片可读性、漏轴召回、交付门禁与真实评测）

| 状态 | 方向 | 关键落点 | 核心目标 |
| :---: | :--- | :--- | :--- |
| ✅ | **双层/三层极性建模 + 描边还原** | `autosub/core/color.py`, `models.py`, `player_api.py`, `det_track.py` | 分离填充色、主描边色、外光晕与极性（`core_fill` / `light_outline` / `white_core_ring` / `black_core_ring` / `uncolored`），消除深蓝描边反转与白芯误判 |
| ✅ | **可读性护栏 + 分类外观解耦** | `autosub/core/ass_io.py`, `color.py` | WCAG 相对亮度对比度兜底防暗底暗字/白底白字；双层白外边配置保留深内边；`note` 分类不覆写高置信说话人颜色 |
| ✅ | **Whisper 漏轴并集修复** | `autosub/core/audio_verify.py` | 按已匹配/对白轨时间并集计算未覆盖语音（取消任意 120ms `card`/`note` 压掉提示）；推广词按置信度与片尾区间上下文过滤 |
| ✅ | **翻译交付门禁** | `autosub/translate/api_translator.py`, `cli.py`, `ui_server.py` | 支持短批（3–5 行）错位检测；清洗后为空不再计入匹配；缺译自动输出 `.cn.draft.ass` 草稿而非静默冒充 `.cn.final.ass` |
| ✅ | **回归评测指标扩展** | `autosub/eval/universal_bench.py` | 增加 `color_mode_counts`、`low_contrast_count`、`render_collision_count`、`colored_note_count`；后续补齐人工真值留出集 |

### P1｜中期突破（效率提升与可维护性）

- **密集抢话气泡与极端花字兜底**：`det_track.py`、`track_classifier.py` 针对多人同屏场景做局部高分辨率复检 + 全局一对一匹配；对异常数字串/闪歌词触发多帧异模型（`MeikiOCR` / `Baberu-OCR`）复核。
- **架构拆分与截帧精校工作台**：拆分 `det_track.py` 与 `layout.py` 横竖屏重复碰撞解算；基于 `.tracks.json` 提供「截帧改字 → 改色 → 试听补轴 → 局部重译」两步确认界面与批量拖拽队列。
- **OP 模板校验强化**：`op_matcher.py`、`ui_server.py` 明确区分仅跳过与成品替换，校验成品文件存在、时长差与审校时间轴映射。
- **真实切镜检测吸附**：现有同排时间吸附已完成，真实镜头硬切检测（直方图 / `TransNetV2`）降级排在 P1 末段。

### P2｜长期探索

- **轻量声纹 × 字幕色联合说话人绑定**：融合高置信颜色、干净声纹（`CAM++` / `WeSpeaker`）与称呼方向生成稳定角色 ID，冲突交人工确认。
- **无硬字幕纯生肉流水线（可选）**：`anime-whisper` + `TEN VAD` + 强制对齐，作为独立模式，不污染有硬字幕主链路。

### 明确避坑清单（反模式）

1. **禁止盲目用全量重型 VLM 替换本地 OCR**：破坏便携包体积、零成本与推理速度优势。
2. **禁止继续堆叠单集正则、角色专色硬编码与固定阈值**：跨系列回归不可控。
3. **禁止将 Whisper `missed_segments` 直接自动写入正式轨**：会放大歌曲、幻听与重复对白污染。
4. **禁止用「全译率 / 零碰撞 / 零 D 级」替代真实成片验收**：会掩盖误删、漏轴与颜色极性反转。
