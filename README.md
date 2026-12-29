# AutoSubtitle v2 · 灰风字幕组自动打轴机

面向漫剧 / 动画切片字幕组的**本地零大模型打轴 + 实时字号预览 + 免费翻译工作台**。

- **打轴全程本地纯视觉运行**（不上传视频、不调用任何付费大模型）
- **原片字幕直取色**（复制粘贴原文字幕核心颜色，避免色差）
- **导入自动截取字幕帧 + 实时字号滑块预览**（所见即所得，使用内置圆体 `ResourceHanRoundedCN.ttf`）
- **横竖屏自动适配**（同一套系列配置自动匹配 `1080×1920` 竖屏 / `1920×1080` 横屏）
- **内置网页配置编辑器**（点「编辑 / 新建」即可改语气、专词表和常用说话人）
- **双轨免费翻译**（免费 Gemini 多模型自动防 429 降级 / 免 Key 网页提示词包 / 仅打轴）
- **全显卡通用 + 自动回退纯 CPU**（NVIDIA CUDA、AMD/Intel DirectML、纯 CPU 轻快档 & CPU 高精度档）

> 旧版 v1（基于 PyQt6 的单脚本工程）已完整归档在 `legacy/v1` 分支，本 `main` 分支为干净的 v2.0.0 开源代码。

---

## 快速开始

### 方式一：普通组员（绿色便携包，零环境配置）

1. 前往本仓库 **Releases** 下载 `AutoSubtitle_v2_Portable_DirectML.zip`（Windows 10/11 64 位）。
2. 如需最高日文识别精度（`PP-OCRv6_rec_medium` + `rec_cjk_v5`），再下载 `AutoSubtitle_v2_HQ_Models_Addon.zip` 解压覆盖到同目录。
3. 解压后双击 **`启动打轴机.bat`**，系统默认浏览器会自动打开 `http://127.0.0.1:18765`。
4. **拖入视频** → 自动截取字幕帧，拖动滑块调整中文字号 → 选系列与翻译方式 → 点 **「开始打轴」**。

> **关于 Gemini API Key**：公开仓库和公开 Release 包**不包含任何内置密钥**。想用自动翻译，点击界面右上角的 `Google AI Studio ↗` 免费领取 API Key，粘到输入框点「保存」即可（只保存在你本机的 `.env.local` 中）；也可以直接选 **「免 Key 网页包」** 把导出的 `*_prompt_pack.txt` 贴到任意免费网页 AI 翻译。

### 方式二：组员开发者（克隆源码本地运行）

```bash
git clone https://github.com/kaminarimegumin/AutoSubtitle-New.git
cd AutoSubtitle-New

# 1. 安装依赖（Python 3.11+；Windows 默认安装 DirectML，跨显卡通用）
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt

# 可选：NVIDIA 独显开发机可替换为 CUDA 加速版
# .venv\Scripts\python -m pip uninstall -y onnxruntime-directml
# .venv\Scripts\python -m pip install onnxruntime-gpu

# 2. 拉取本地 OCR ONNX 模型（base 约 30 MB / hq 约 184 MB，支持 ModelScope / HF 自动切换）
.venv\Scripts\python tools/fetch_models.py --preset hq

# 3. 确保系统 PATH 中有 ffmpeg 与 ffprobe（或放到项目 bin/ 目录下）
.venv\Scripts\python -m autosub probe

# 4. 启动本地网页工作台
.venv\Scripts\python -m autosub ui
```

---

## 命令行用法

```bash
# 环境与 GPU 加速检测
python -m autosub probe --json

# 启动本地网页工作台（默认自动打开系统默认浏览器标签页）
python -m autosub ui
python -m autosub ui --app          # 使用独立无地址栏窗口打开
python -m autosub ui --no-browser   # 仅启动服务

# 批处理/命令行直接打轴
python -m autosub run video.mp4 --profile flag_chan --gpu --translate web_prompt --burn
python -m autosub run video.mp4 --profile hunxue_wanshiwu --no-gpu --font-size 68 --translate gemini_free
```

默认输出产物位于原视频同目录：
- `*.jp.final.ass` / `*.cn.final.ass`（已内嵌双层描边的可编辑 ASS 字幕）
- `*_ocr.txt` / `*_translated.txt`（纯文本对照稿）
- `*.tracks.json`（完整轨道与位置元数据）
- `*_ocr_preview.mp4` / `*_cn_preview.mp4`（勾选压制预览时生成）

---

## 架构总览

```mermaid
flowchart LR
    A["video_io.py\n解码/校色/闪帧检测"] --> B["det_track.py\nDBNet 检测 + 轨迹跟踪\n多帧稳态选帧 & 复核投票"]
    B --> C["track_classifier.py\n热区指纹 + 8特征软打分"]
    C --> D["color.py\n双模内芯抠色 + 直取聚类"]
    D --> E["translate/\n免费 Gemini 链 / 网页包"]
    E --> F["layout.py\n行锚防抖 + 团簇避让排版"]
    F --> G["ass_io.py\nmaster.ass & 多描边 final.ass"]
```

### 目录结构

```text
autosub/
  cli.py                    # 统一命令行入口 (probe / run / ui)
  ui_server.py              # 零依赖本地 HTTP 服务 (上传/Range播放/截帧预览/配置管理)
  ui/index.html             # 单页工作台前端 (拖拽导入/实时字号预览/系列弹窗)
  runtime_paths.py          # 便携相对路径解析 (models / bin / fonts)
  config/
    schema.py               # 强类型配置数据类
    profiles.py             # 横竖屏统一系列配置读写与继承
    auto_profile.py         # 零 LLM 自动配置生成
    profiles/*.json         # _universal_base 与各系列默认配置
  core/
    video_io.py             # 视频元信息、BT.601->BT.709 校色、环形缓存
    models.py               # DetBox / Track / VideoMeta 数据模型
    color.py                # 闭环描边抠色、多帧池化、CIE Lab 聚类
    layout.py               # 横竖屏排版、行锚量化、防撞字避让
    ass_io.py               # .master.ass 生成与幂等多描边后嵌入
    profiler.py             # 耗时倍率与内存占用统计
  timing/
    ocr_runtime.py          # ONNX Runtime GPU/DirectML/CPU 自动探测与推理
    det_track.py            # 核心纯视觉打轴与轨迹合并引擎
    track_classifier.py     # 对话/标题/卡片/注释/装饰软分类
    legacy_visual.py        # 历史纯视觉回退引擎
  translate/
    api_translator.py       # 免费 Gemini / Gemma 4 白名单与 429 自动降级
    prompt_pack.py          # 免 Key 网页翻译包导出与严格 1-to-1 解析
  bridge/player_api.py      # tracks.json 导出桥接
  eval/universal_bench.py   # 通用基准评测框架
  packaging/build_portable.py  # Windows 绿色便携包打包器（公开版零密钥隔离）
tools/
  fetch_models.py           # PP-OCRv6 / v5 模型一键下载（含 SHA-256 校验）
fonts/                      # 打包字体（Resource Han Rounded / Source Han 等）
tests/v2/                   # 自动化单元测试（98 项用例，含隐私与无硬编码守卫）
```

---

## 系列配置与自定义

在网页界面选择系列旁点 **「编辑 / 新建」**，即可直接维护：
- **翻译语气与注意事项**（直接注入翻译提示词）
- **专有名词 / 人名映射**（`原文 = 译文`，不含 OCR 纠偏词）
- **常用说话人**（选填角色名、字幕色、简短设定）

默认内置系列位于 `autosub/config/profiles/`：`flag_chan.json`（全力回避 Flag 酱）、`parako.json`（超能力高校）、`hunxue_wanshiwu.json`（混血万事屋）、`universal.json`（通用）。所有系列共用 `_universal_base.json` 并在运行时自动适配横竖屏。

---

## 构建分发便携包（维护者）

```bash
# 生成干净开源版 AutoSubtitle_v2_Portable_DirectML.zip 与 HQ 扩展包（严禁含 .env）
python -m autosub.packaging.build_portable

# 如需额外在本地生成一份仅供组内私发的带 .env 包（文件名带 DO_NOT_UPLOAD）：
python -m autosub.packaging.build_portable --with-group-internal-zip
```

---

## 开发与验证

协作规范、代码铁律与 PR 流程请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)；生态调研与后续演进计划见 [docs/ROADMAP.md](docs/ROADMAP.md)。

```bash
python -m unittest discover -s tests/v2 -p "test_*.py" -v
```

---

## 来源、协议与致谢

- 本项目保留上游 [Echoosx/AutoSubtitle](https://github.com/Echoosx/AutoSubtitle) 的 **AGPL-3.0** 协议（见 [LICENSE](LICENSE)）。
- OCR 权重来源：[RapidAI/RapidOCR](https://github.com/RapidAI/RapidOCR) 与 [PaddlePaddle/PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR)（Apache-2.0）。
- 仓库内附带的字体遵循各自开源许可证。
