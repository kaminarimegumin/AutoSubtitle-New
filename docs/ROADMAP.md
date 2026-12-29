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

## 分阶段演进计划

| 版本 | 核心目标 | 改动规模 | 预期收益 |
| :--- | :--- | :---: | :--- |
| **v2.1** | ① 切镜吸附（直方图 / `TransNetV2`）<br>② Web UI 轻量 OCR 校对表（打轴→校对→翻译压制）<br>③ 多视频拖拽批量队列 | 小–中 | 消除切镜残影、减少 Aegisub 改字返工、提升批量处理效率 |
| **v2.2** | ① 接入 `MeikiOCR` / `Baberu-OCR` 低置信度花字兜底<br>② 接入 `Silero VAD` 辅助抑制道具字与漏轴告警 | 中 | 改善动漫变形片假名与背景看板字误检，维持纯本地零 LLM |
| **v2.3** | ① 时间方差 Glyph Mask 抠芯 + 渐变色处理<br>② 轻量声纹（`CAM++`）× 字幕色联合说话人聚类 | 中–大 | 解决无黑边渗色与渐变跳色，显著提高多角色称呼翻译一致性 |
| **v3.0** | 可选无硬字幕纯生肉流水线（`anime-whisper` + `TEN VAD` + 强制对齐） | 大 | 适用范围从有硬字幕切片扩展至无硬字幕生肉 |
