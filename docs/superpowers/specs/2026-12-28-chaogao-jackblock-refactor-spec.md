# AutoSubtitle v2 重构设计规格书（JackBlock《超能力高校》优先版）

- **日期**：2026-12-28
- **状态**：待审阅确认（零现有业务代码改动）
- **唯一默认基准**：`JackBlock`《超能力高校》（实测 60 片中占 53 片 = 88.3%，直接对齐 `config/parako_vertical.txt`、`config/parako.txt`、`config/font_library.json`）
- **配套实施计划**：`docs/superpowers/plans/2026-12-28-chaogao-jackblock-refactor-plan.md`

---

## 一、人话总览（给打轴师看的目标与成果）

老版本 `AutoSubtitle_New` 经过 70 多轮补丁后，存在 4 套叠床架屋的定位层、31 个散落的业务环境变量、2 处死代码和 3 套并存界面；在 60 条真实《超能力高校》视频实测下，旧固定框 `[0.615, 0.719]` **漏掉或切歪了 `70.5%` 的竖屏字幕**，且旧 CPU 管线把 46 秒短片跑成 74 分钟。

重构后的 **AutoSubtitle v2** 达成 5 个目标：
1. **默认出片就是 JackBlock 超高味道**：字体、双层/三层描边比例、9+2 角色配色、竖屏中在日上/撞脸下翻、横屏自制双语/底名牌弹顶、左上角可选发布日期水印全固化为默认配置。
2. **双打轴模式，打轴全程不联网、不调付费 AI**：
   - **模式 1（纯传统零模型）**：极速出空轴 + 说话人原色，适合固定模板或纯手翻用户。
   - **模式 2（本地离线 OCR 多轨 Det-Track，默认）**：本地 30–90MB 离线模型，一次单遍解码同时解决多行共存、上下飘移、0.42 秒瞬闪换人、纯白/纯黑闪帧不断轴和 6 类误检爆框陷阱。
3. **翻译全免费优先、抗 429**：默认 `gemini-3.5-flash-lite` 整片打包翻译 + 5 层免费兜底链；**DeepSeek 低成本付费仅限用户手动勾选**，绝不静默扣费。
4. **一套代码，两种打包**：
   - 对外分发版 **`AutoSubtitle_CPU_Portable`**：轻巧免安装、限线程不卡死，发给普通电脑直接跑。
   - 本机顶配版 **`AutoSubtitle_Local_RTX`**：吃满 RTX 5070 Ti，46 秒短片约 **13–15 秒**完成（比老 R70 快约 **300×**）。
5. **无缝衔接另一边的浏览器视频播放器**：统一输出标准 `.tracks.json` (v1) + `.master.ass` + `.final.ass` + `+faststart` 预览视频。

---

## 二、系统架构与 6 阶段单遍流式管线

```mermaid
flowchart TD
    IN["输入视频 MP4 / MKV"] --> S1["阶段 1: 单遍流式解码 + 环形帧缓存 + BT.601→BT.709 校色"]
    S1 --> S2["阶段 2: 闪帧过滤(纯白/纯黑) + 4–6 FPS Det-Track 多轨跟踪"]
    S2 --> S3["阶段 3: 6 类陷阱过滤 + 5 轨分诊 (dialogue / title / card / note / decor)"]
    S3 --> S4["阶段 4: 双模字芯/彩环取色 (9+2色+兜底) + 懒批离线 OCR (v5_cjk_rec)"]
    S4 --> S5["阶段 5: 免费防 429 翻译链 (Gemini 3.5 Flash Lite 整片打包)"]
    S5 --> S6["阶段 6: JackBlock 2D 避让排版 + .master.ass → 幂等三层描边 .final.ass"]
    S6 --> OUT1[".tracks.json v1 (供浏览器播放器)"]
    S6 --> OUT2["preview.mp4 (-movflags +faststart)"]
    CFG["统一 JSON 配置 + Profiles (零业务环境变量)"] -.-> S2
    CFG -.-> S4
    CFG -.-> S5
    CFG -.-> S6
```

**关键提速点**：
- **消除二次回溯 seek**：Spike 实测 46s 视频 A 总耗时 23.90s 中有 10.59s（44%）花在第二遍回溯抽帧；改为单遍环形帧缓存后预计压至 **~13–15s**。
- **懒批 OCR（Lazy Batched Rec）**：同一静态字轨只对代表清晰帧做一次批识别，按宽度分桶 `(160, 320, 480, 640, 960)` 喂入 GPU。
- **双模式共享下游**：模式 1（`legacy_visual`）与模式 2（`det_track`）输出同一套 `Track` 对象，共用取色、翻译、排版、描边与导出层。

---

## 三、JackBlock《超能力高校》默认标准规格

### 3.1 两套内置默认 Profile
| 字段 | `parako_vertical_jackblock`（默认主打） | `parako_horizontal_jackblock` |
| :--- | :--- | :--- |
| 参考分辨率 | `1080 × 1920` | `1920 × 1080` |
| 原片硬字幕 | 有（绝不遮盖，中文紧贴排在旁边） | 无（自制居中底部双语：中文在上、日文在下） |
| 正文字体 / 大小 / 字距 | `Resource Han Rounded CN` / `62` / `2` | `Resource Han Rounded CN` / `90` / `2` |
| 默认描边（幂等双层） | 内 `&H00202020` `Outline=4` + 外 `&H00FFFFFF` `Outline=11` | 内 `&H00202020` `Outline=3` + 外 `&H00FFFFFF` `Outline=10` |
| 译注 / 水印字体 | `Source Han Sans CN`（`Alignment=7` 左上角） | `Source Han Sans CN` `Fontsize=80, Outline=5, Shadow=2, MarginL=50, MarginV=50` |
| 标题样式 | 白字粗黑边，紧贴橙框下沿（兼容无标题/药丸/中下方橙框） | `Fontsize=120, Outline=7, MarginV=160` |
| 底边距 / 中日间距 | 跟随原日文，中外白边 `1–4 px` | 底边距约 `30 px`（`MarginV=140` 基准按字高换算），净空 `22–28 px` |
| 撞脸 / 冲突避让 | 原日文高撞脸 → 翻到 **中在日下**；多人同帧 → **CN 成组上 / JP 成组下** | 底部出现原生能力名牌 → 口播弹顶 **`Alignment=8`** |
| 开场日期水印 | 可选：`原视频发布于YYYY年M月D日` | 可选：支持第二行括号节目说明 |
| 采样频率 | **5 FPS 默认（4–6 FPS 可调，变化处加密）** | **3 FPS 默认（2–4 FPS 可调）** |
| 扫字区域 | **全帧检字**（重点对话热区 `y=0.45–0.85`） | **全帧检字**（重点底缘 `y=0.72–0.99`） |

### 3.2 可选副预设（`outline_preset`）
- `jackblock_default`（默认）：竖屏 `4+11` / 横屏 `3+10`，`#202020` 内边 + `#FFFFFF` 外白环。
- `lowe_thin_black`：彩芯 → 细黑内边（2–3 px） → 粗纯白外边（5–7 px）。
- `painhee_white_core`：白芯 `#FFFFFF` → 粗彩内边（默认 `#6044EF`） → 细白外环（无黑边；同用于小注音标/拟声词/名牌副样式）。
- `noir_thick_black`：彩芯 → 粗黑内边（6–8 px） → 细白外边（3–4 px）。
- 功能样式固定保留：`title_white_black`（标题牌白字粗黑边）、`ui_flat_black`（课表/SNS 原位无描边黑体）。

### 3.3 角色配色表（官方 9 色 + 60 片实测补齐 2 色 + 动态兜底）
| 样式名 | `#RRGGBB` | ASS `&H00BBGGRR` | 来源 |
| :--- | :---: | :---: | :--- |
| `多多光#正文#1` | `#05C8C7` | `&H00C7C805` | `parako.txt` |
| `黑井正义#正文#1` | `#F97F58` | `&H00587FF9` | `parako.txt` |
| `粉色#正文#1` | `#FB7EDD` | `&H00DD7EFB` | `parako.txt` |
| `紫色#正文#1` | `#CA54F9` | `&H00F954CA` | `parako.txt` |
| `红色#正文#1` | `#F62738` | `&H003827F6` | `parako.txt` |
| `蓝色#正文#1` | `#2A9DF7` | `&H00F79D2A` | `parako.txt` |
| `深蓝#正文#1` | `#5653FA` | `&H00FA5356` | `parako.txt` |
| `绿色#正文#1` | `#3FFC6E` | `&H006EFC3F` | `parako.txt` |
| `黄绿#正文#1` | `#B2FF54` | `&H0054FFB2` | `parako.txt` |
| `暖黄#正文#1` | `#FFFF70` | `&H0070FFFF` | **60 片实测补齐**（`BV1w4iXBGEof`） |
| `洋红#正文#1` | `#F427B8` | `&H00B827F4` | **60 片实测补齐**（横屏 1080P） |
| `原文同色#正文#1` | 动态采样 | 动态生成 | 新客串角色零误归 |

**双模取色算法**：
1. 检测框腐蚀 `14%` 纵边距 / `6%` 横边距，先判断是否「白芯-彩边-白边」（高亮度低饱和中心占比 > 45% 且外圈有高饱和彩环）→ 若是，采内彩环色；否则剔除白环（`S<50, V>195`）与黑边（`V<75`），取色相直方图主峰 ±10° 中位 RGB。
2. 对 4 组高危相近色对（`亮紫/粉洋红 22.4°`、`珊瑚橙/深红 21.2°`、`青绿/天蓝 38.3°`、`靛紫/亮紫 36.1°`）启用**相邻帧色相平滑 + CIE Lab ΔE 匹配**，未达到置信阈值直接回退 `原文同色#正文#1` 绝不乱猜。

### 3.4 五轨分诊与 6 类误检过滤规则
所有检测框归入 5 条独立轨道：
- **`dialogue`**：带双层描边外环、水平成行、非孤立数字（`y=0.45–0.85` 竖 / `0.72–0.99` 横，避让时允许弹顶 `y<0.18`）。
- **`title`**：开场橙色圆角框标题、无框白字渐隐标题、药丸橙框、中下方橙框（不再写死在顶部）。
- **`card`**：居中人物能力名牌、半透明浅白条、全宽半透明深灰说明条（独立成轨，上方对话换人时不截断）。
- **`note`**：左上/顶部无框白字黑边译注、谐音小注音标、原视频日期水印。
- **`decor`**（默认隔离、不混入主对话轨、不在默认 ASS 输出）：
  1. 重复无描边小涂鸦/波点（如 `BV1tZZFBdEgc`）；
  2. 规则 7 列日历/表格内 1–2 位孤立数字（如 `BV1DmrPBwEj6`）；
  3. 倾斜/全屏单色竖排印刷考卷与涂卡圈（如 `BV1kkBDBgEs5`）；
  4. 圆形转盘放射状旋转单数字（如 `BV1p16dBhECk`）；
  5. 薄单色竖排古籍/书法柱（如 `BV1V9ipBGEn1`）；
  6. 封闭卡片/签条/宣传板内的小号无描边黑字（如勒索信贴纸海、十连抽竖签、`#パラ高プロフ`）。

---

## 四、技术栈与双端打包

- **Python**：`3.12`
- **视觉铁律**：**`opencv-python-headless==4.14.0.94`**（严禁安装 `opencv-python`，防 PyQt6 Qt 插件冲突）
- **界面**：`PyQt6`（拆解重组 `gui_v2.py`）
- **配置**：纯标准库 `dataclasses` + `json`（**彻底废除全部 31 个 `AUTOSUBTITLE_*` 业务环境变量**）
- **本地离线 OCR 模型**：
  - 检测：`PP-OCRv6_det_small.onnx`（9.9 MB，18/18 难例召回 100%）
  - 识别：`PP-OCRv5_rec_cjk.onnx`（84.5 MB，默认日汉低 CER） / 可选 `PP-OCRv6_rec_small.onnx`（21 MB，CPU 极速草稿档）
- **媒体输出**：FFmpeg（预览视频强制 `-movflags +faststart`）

| 打包目标 | 脚本 | 推理引擎与优化 | 适用人群 |
| :--- | :--- | :--- | :--- |
| **`AutoSubtitle_CPU_Portable`** | `packaging/build_cpu_dist.py` | `onnxruntime` CPU，限线程 `min(8, max(2, cores//2))` 根治 64 线程打架，自带 OFL 字体，零 CUDA 体积 | 发给群友/普通电脑解压即用 |
| **`AutoSubtitle_Local_RTX`** | `packaging/build_local_gpu.py` | `onnxruntime-gpu` + 预加载 `torch/lib` DLL + `cudnn_conv_algo_search='HEURISTIC'` + 宽度分桶 `(160,320,480,640,960)` | 你自己的 RTX 5070 Ti 满血工作机 |

---

## 五、免费防 429 翻译架构

- **核心策略**：**整片打包单请求**（短剧 1 次请求翻完 20–50 句；长剧按 60 句/块切片，极大规避 RPM 限流）。
- **固定免费优先 fallback 链**（Google AI Studio OpenAI 兼容端点 `https://generativelanguage.googleapis.com/v1beta/openai/`）：
  1. `gemini-3.5-flash-lite`（默认主力，需免费档 API Key）
  2. `gemini-3.1-flash-lite`
  3. `gemini-3.8-flash`
  4. `gemini-3.6-flash`
  5. `gemma-3-27b-it`（14,400 RPD 高额日免费）
  6. 智谱 `glm-4-flash`（国内直连免费备选，有 Key 时启用）
  7. 零 Key Google `gtx` 紧急兜底（逐句回退并在 `.tracks.json` 标记 `source="gtx_fallback"` 与 `[机翻兜底]`）
- **低成本付费选项**：**DeepSeek (`deepseek-v4-pro`, `effort="low"`)** — 默认**禁用**，仅当用户显式勾选 `allow_paid_deepseek=True` 且填入 Key 时启用；**绝不静默调用付费接口**。
- **结构化 JSON 协议**：输入 `[{"id": track_id, "kind": kind, "speaker": style_name, "jp": text}]`，强制返回同长度 JSON 数组 `[{"id": track_id, "cn": text, "note": optional_pun_hint}]`，按 `id` 严格 1-to-1 回填，缺句自动重试单块或回退下一模型。
- **JackBlock 翻译 Prompt 要点**：自然二次元口语短剧腔；句尾去句号 `。`；竖屏每行 `4–9` 字自然断行（`\\N`）；不用空格代标点；遇谐音双关在 `note` 给出简洁译注候选。

---

## 六、目标目录树与 `.tracks.json` v1 契约

```text
AutoSubtitle_New/
├── autosub/
│   ├── config/
│   │   ├── schema.py              # dataclass 配置模型（零业务环境变量）
│   │   ├── profiles.py            # Profile 加载/校验/合并
│   │   └── profiles/
│   │       ├── parako_vertical_jackblock.json
│   │       └── parako_horizontal_jackblock.json
│   ├── core/
│   │   ├── models.py              # Track, FrameObs, ColorSample, ProjectResult
│   │   ├── video_io.py            # 单遍流式解码 + 环形帧缓存 + BT.601→BT.709 + 闪帧检测
│   │   ├── color.py               # 双模取色(字芯/白芯彩环) + 9+2色表 + 相近色平滑
│   │   ├── layout.py              # JackBlock 2D 避让排版(中在日上/下翻/弹顶/成组堆叠)
│   │   └── ass_io.py              # .master.ass 读写 + 幂等三层描边后嵌(.final.ass)
│   ├── timing/
│   │   ├── ocr_runtime.py         # ONNX GPU/CPU 引擎 + 宽度分桶 + 两级缓存
│   │   ├── track_classifier.py    # 5 轨分诊 + 6 类爆框误检过滤
│   │   ├── legacy_visual.py       # 模式 1：纯传统零模型打轴
│   │   └── det_track.py           # 模式 2：单遍 Det-Track + 懒批 Rec
│   ├── translate/
│   │   ├── prompts.py             # JackBlock 超高翻译规范 Prompt
│   │   ├── providers.py           # Gemini/Gemma/GLM/DeepSeek/gtx 适配器
│   │   └── router.py              # 整片打包 + 防 429 自动降级路由
│   ├── bridge/
│   │   └── player_api.py          # .tracks.json v1 导出/导入（对接浏览器播放器）
│   ├── export/
│   │   └── burner.py              # FFmpeg 预览烧录 (-movflags +faststart)
│   ├── ui/                        # 由 gui_v2.py 拆分的 PyQt6 模块
│   └── cli.py                     # 统一命令行入口
├── packaging/
│   ├── build_cpu_dist.py
│   └── build_local_gpu.py
├── archive_legacy/                # 归档 13 个上游 Echoosx 死文件与旧 GUI
└── tests/
```

### `.tracks.json` v1（浏览器视频播放器数据契约）
```json
{
  "schema": "autosub.tracks.v1",
  "profile": "parako_vertical_jackblock",
  "outline_preset": "jackblock_default",
  "video": { "path": "demo.mp4", "width": 1080, "height": 1920, "fps": 23.976, "duration_ms": 38916 },
  "tracks": [
    {
      "id": "t_0001",
      "kind": "dialogue",
      "start_ms": 500,
      "end_ms": 1660,
      "bbox": [0.18, 0.58, 0.82, 0.65],
      "placement": "above_jp",
      "speaker_style": "多多光#正文#1",
      "color_hex": "#05C8C7",
      "color_mode": "core_fill",
      "jp_text": "今何聴いてるの？",
      "cn_text": "你在听什么呢？",
      "ocr_conf": 0.96,
      "translation_source": "gemini-3.5-flash-lite",
      "note": ""
    }
  ]
}
```

---

## 七、验收量化指标

| 指标 | 目标值 | 验证方式 |
| :--- | :--- | :--- |
| 18 个历史难例 + C 片 5 窗口召回 | **100%**（含平行标题+蓝字、8 连句切分） | 真实素材回归测试 |
| 0.42s（10 帧）瞬闪换人短句 | **零漏切、独立成轨** | 合成 + 实测帧序列单测 |
| 纯白/纯黑闪帧不断轴 | **前后同句保持连续** | 合成视频单测 |
| 6 类爆框误检污染主对话轨 | **0 条混入 `dialogue`** | 构造 6 类几何特征样本单测 |
| 46s 视频吞吐耗时 | GPU **`< 20s`** / CPU(极速档) **`< 75s`** | 本地基准测试 |
| `.master.ass` 幂等重跑 | 重跑 2 次输出 **字节级完全一致** | `ass_io` 单测 |
| 零业务环境变量 | 全 `autosub/` 搜索 `AUTOSUBTITLE_` **0 命中** | 静态扫描 |
| 付费 API 安全 | 未勾选 `allow_paid_deepseek` 时 **0 次付费调用** | Mock 路由单测 |
