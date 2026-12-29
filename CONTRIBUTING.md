# 参与开发指南（CONTRIBUTING）

欢迎字幕组员与开发者一起改进 AutoSubtitle v2！在提 PR 前请先花两分钟看下这几条约定。

## 1. 本地开发环境

```bash
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python tools/fetch_models.py --preset hq
.venv\Scripts\python -m unittest discover -s tests/v2 -p "test_*.py" -v
```

> 所有单元测试都使用合成测试帧和 Mock 接口，**无需下载大模型或真实 API Key 也能完整跑通**（CI 上同样会跑）。

## 2. 四条硬性铁律（单测会自动守卫）

1. **打轴阶段零大模型**：`autosub/timing/` 与 `autosub/core/` 绝不能引入任何 LLM / API 翻译依赖。
2. **核心逻辑零系列硬编码**：特定动画的角色名、口癖、专有词和颜色规则只能放在 `autosub/config/profiles/*.json`，禁止写死在 `autosub/**/*.py` 里。
3. **零密钥与个人路径入库**：
   - `.env` / `.env.local` 绝对不要提交，也不要打包进公开 Release。
   - 代码和脚本里不要写死本机盘符、用户名、显卡型号或 API Key 尾号。
4. **兼容 Windows 中文路径**：OpenCV 的 `cv2.imread` / `cv2.imwrite` 在含中文的路径上会静默失败，读写图片请统一用内存 `cv2.imencode` / `cv2.imdecode` 或 `np.fromfile`。

## 3. 常用改动入口

| 想改什么 | 去哪里改 |
| :--- | :--- |
| 字幕漏检、碎轴、抖动、多行合并 | `autosub/timing/det_track.py` |
| 对话 / 标题 / 卡片 / 注释 / 装饰误判 | `autosub/timing/track_classifier.py` |
| 字幕颜色提取偏色、聚类 | `autosub/core/color.py` |
| 中文字幕摆放位置、防撞字、横竖屏排版 | `autosub/core/layout.py` 与 `autosub/core/ass_io.py` |
| 免费 Gemini 降级策略 / 提示词 | `autosub/translate/api_translator.py` 与 `prompt_pack.py` |
| 网页界面、拖拽、字号预览、弹窗 | `autosub/ui/index.html` 与 `autosub/ui_server.py` |
| 新增动画系列 | `autosub/config/profiles/<series>.json`（或在界面点「编辑 / 新建」） |

## 4. 提交 PR 前自检

1. 跑通全量测试：`python -m unittest discover -s tests/v2 -p "test_*.py" -v`
2. 确认没有把 `.env`、`models/`、`dist_v2/`、`dropped_videos/` 加入提交：`git status`
3. 如果是行为或阈值改动，请在 PR 描述里简要说明测试视频的表现变化（如漏检/误检/耗时）。
