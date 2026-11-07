# AutoSubtitle · 新打轴机

给画面中已经烧录的日文字幕自动打时间轴、抄录原字幕颜色，并生成 ASS 母版。可选本地 OCR、Whisper 校验、翻译与后嵌入工具均保留；默认打轴路径不依赖 OCR、ASR 或在线翻译。

本仓库是当前认可成果的独立源码快照。私有远端：https://github.com/kaminarimegumin/AutoSubtitle-New 。GUI 适配、显示策略改造和 OCR 通用改进暂不在本基线中继续展开。

## 固定基线

用户认可的翻译成品为 `baselines/accepted_translation/翻译修复验证版.master.ass`，不是单请求实验版。

- 66 个 Dialogue 事件，57 条翻译，9 条 `PA/K` 等代号跳过。
- DeepSeek `deepseek-v4-pro`，`reasoning_effort=low`。
- 整片原文上下文，5 个请求块，启用独立事件翻译。
- 成品 SHA-256：`ec1870847d52670b31c44ea3b8e23736beba95a90c4a104055a40ec873299255`。
- 输入母版、翻译报告和机器可读哈希清单位于同一目录及 `baselines/manifest.json`。

外部翻译服务具有非确定性，且源码包含成品生成之后的提示词收紧；重新调用 API 不承诺逐字节复现。认可成品以仓库内的不可变文件和哈希为准，重跑不得覆盖它。

## 环境

当前验证环境为 Windows、Python 3.13.12。安装依赖：

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
```

视觉依赖使用 `opencv-python-headless`。不要再安装 `opencv-python` 覆盖它。OCR 需要另行获取本地模型：

```bash
.venv/Scripts/python tools/fetch_ocr_models.py --files rec,dict
```

ASR 模型与 whisper.cpp 后端可用 `tools/fetch_asr_models.py` 获取。模型、缓存、构建产物和 `.env` 均不入库。

## 使用

默认打轴：

```bash
.venv/Scripts/python cli.py -p parako_vertical -i input.mp4 -o output.ass
```

启用 OCR 与独立画面文字：

```bash
.venv/Scripts/python cli.py -p parako_vertical -i input.mp4 --ocr --extra-events -o output.ass
```

按本次认可配置翻译已有母版：

```bash
.venv/Scripts/python tools/translate_master.py input.master.ass --provider deepseek --model deepseek-v4-pro --effort low --story-mode full --include-extras --timeout 180 -o output.zh-CN.master.ass --report output.zh-CN.json
```

DeepSeek 密钥只通过 `DEEPSEEK_API_KEY` 环境变量或本地 `.env` 提供，不要写入源码或提交到仓库。翻译会把台词正文发送至第三方，详见报告中的隐私说明。

后嵌入：

```bash
.venv/Scripts/python tools/embed_outline.py output.zh-CN.master.ass
```

## 验证

```bash
.venv/Scripts/python tests/selftest.py
```

当前为 533 项断言。默认路径基线使用 `tests/real/feat_final.npz`，认可母版/成品哈希见 `baselines/manifest.json`。结构自测不等同于翻译语义验收。

## 程序与源码边界

工作区保留的 `AutoSubtitle_新版` 是已打包的可用程序，但它没有重打包第三十一轮以后的全部源码改动。当前 Git 仓库才是后续开发的权威源码；GUI 适配以后另行处理。

## 来源与许可证

原始项目：[Echoosx/AutoSubtitle](https://github.com/Echoosx/AutoSubtitle)，上游提交 `0207993`。本仓库保留上游 AGPL-3.0 `LICENSE`，没有重新许可上游代码。各模型、字体和第三方依赖仍遵循各自许可证。
