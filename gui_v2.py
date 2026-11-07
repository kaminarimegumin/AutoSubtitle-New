# -*- coding: utf-8 -*-
"""AutoSubtitle GUI v2 —— 按 docs/GUI_功能规格.md 实现的六步流水线界面。

独立入口，不覆盖 gui_app.py / main.py / 已打包的 exe：

    .venv\\Scripts\\python.exe gui_v2.py                 # 正常启动
    .venv\\Scripts\\python.exe gui_v2.py --demo          # 载入样片数据，便于预览
    .venv\\Scripts\\python.exe gui_v2.py --demo --shots-dir <目录>   # 离屏导出界面截图

设计约束（规格 0.1 已确认决策）：
  1. 批量队列暂不做，但项目状态一律走 ProjectList（长度恒为 1），不写全局单例。
  2. 翻译独立事件默认开，并与 C5 联动。
  3. 旧前端只恢复样式表编辑器（带备份 + 警告）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable

from PyQt6 import QtCore, QtGui, QtWidgets

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from env_check import (app_root, check_environment, font_manifest,
                       resource_root, user_root)
from options import RunOptions

# 修复已知问题：GUI 启动时不加载 .env，导致自检灯是绿的、翻译却报缺 Key。
try:
    from dotenv import load_dotenv
    for _env_path in (os.path.join(app_root(), '.env'),
                      os.path.join(resource_root(), '.env'),
                      os.path.join(user_root(), '.env')):
        if os.path.isfile(_env_path):
            load_dotenv(_env_path, override=False)
except ImportError:  # 无 python-dotenv 时环境变量仍可直接生效
    pass

try:
    from cli import VIDEO_EXT, run_one
    from engine import (CancelledError, embed_outline, list_profiles,
                        load_profile, write_atomic)
    BACKEND_OK = True
    BACKEND_ERROR = ''
except Exception as exc:                      # 界面仍可起来做预览/截图
    BACKEND_OK = False
    BACKEND_ERROR = str(exc)
    VIDEO_EXT = {'.mp4', '.mkv', '.webm', '.mov', '.flv', '.m4v', '.avi'}
    CancelledError = Exception

STEPS = ['选片', '打轴', '文字层', '翻译', '样式', '出片']
STEP_HINT = {
    '选片': '选择视频、确认输出命名与环境',
    '打轴': '逐帧找切点、抄录原字幕颜色，产出母版',
    '文字层': 'OCR 读出日语原文、标注标题与低置信段',
    '翻译': '默认免费服务日译中，逐句复核后再继续',
    '样式': '按原片字形匹配字体与字号',
    '出片': '后嵌入边框层、烧录预览、打开产物',
}

QSS = """
QWidget { font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif;
          font-size: 12px; color: #c9cede; background: #1b1d24; }
QMainWindow, QDialog { background: #1b1d24; }
QFrame#Header { background: #22252e; border-bottom: 1px solid #343846; }
QFrame#Nav { background: #20232b; border-right: 1px solid #343846; }
QFrame#Footer { background: #22252e; border-top: 1px solid #343846; }
QLabel { background: transparent; }
QLabel#Title { font-size: 16px; font-weight: 600; color: #e6e9f4; }
QLabel#SubTitle { font-size: 11px; color: #8b91a5; }
QLabel#Heading { font-size: 15px; font-weight: 600; color: #e6e9f4; }
QLabel#Hint { color: #8b91a5; }
QLabel#Value { color: #a9c7ff; font-weight: 600; }
QGroupBox { border: 1px solid #363b4a; border-radius: 8px; margin-top: 14px;
            padding: 10px 12px 12px 12px; background: #242731; }
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 6px;
                   color: #9db4e8; font-weight: 600; }
QLineEdit, QSpinBox, QComboBox, QPlainTextEdit, QTextEdit {
    background: #1a1c23; border: 1px solid #3a4050; border-radius: 6px;
    padding: 6px 9px; selection-background-color: #3b5b9a; color: #d5d9e6; }
QLineEdit:focus, QSpinBox:focus, QComboBox:focus { border-color: #7aa2f7; }
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled { color: #666c7d; }
QComboBox::drop-down { border: 0; width: 20px; }
QCheckBox { spacing: 8px; padding: 3px 0; }
QCheckBox::indicator { width: 16px; height: 16px; border-radius: 4px;
                       border: 1px solid #4a5060; background: #1a1c23; }
QCheckBox::indicator:checked { background: #7aa2f7; border-color: #7aa2f7; }
QCheckBox::indicator:disabled { border-color: #343846; }
QRadioButton { spacing: 8px; }
QPushButton { background: #2c3040; border: 1px solid #41485a; border-radius: 6px;
              padding: 7px 14px; color: #d5d9e6; }
QPushButton:hover { background: #363c50; border-color: #5b6480; }
QPushButton:pressed { background: #262a38; }
QPushButton:disabled { color: #626879; background: #24262e; border-color: #303441; }
QPushButton#Primary { background: #4d7bd9; border-color: #6d97ea; color: #ffffff;
                      font-weight: 600; padding: 8px 18px; }
QPushButton#Primary:hover { background: #5b8ae8; }
QPushButton#Primary:disabled { background: #333c52; border-color: #3c4560; color: #7d859a; }
QPushButton#Danger { background: #49303a; border-color: #6b4250; color: #f0b8c4; }
QPushButton#Danger:disabled { color: #6b7182; background: #24262e; border-color: #303441; }
QPushButton#NavBtn { text-align: left; padding: 10px 14px; border: 0; border-radius: 6px;
                     background: transparent; color: #9aa1b5; font-size: 13px; }
QPushButton#NavBtn:hover { background: #2b2f3b; color: #d5d9e6; }
QPushButton#NavBtn:checked { background: #2f3d5c; color: #cfe0ff; font-weight: 600;
                             border-left: 3px solid #7aa2f7; }
QProgressBar { background: #191b21; border: 1px solid #343846; border-radius: 5px;
               height: 12px; text-align: center; color: #c9cede; }
QProgressBar::chunk { background: qlineargradient(x1:0,y1:0,x2:1,y2:0,
                      stop:0 #4d7bd9, stop:1 #7aa2f7); border-radius: 4px; }
QTableWidget { background: #1e2028; border: 1px solid #343846; border-radius: 6px;
               gridline-color: #2c303b; selection-background-color: #2f3d5c;
               color: #c9cede; }
QHeaderView::section { background: #292d38; color: #9aa1b5; border: 0;
                       border-bottom: 1px solid #3a4050; padding: 7px 6px; font-weight: 600; }
QListWidget { background: #1e2028; border: 1px solid #343846; border-radius: 6px;
              padding: 4px; color: #c9cede; }
QListWidget::item { padding: 5px 6px; border-radius: 4px; }
QListWidget::item:selected { background: #2f3d5c; color: #cfe0ff; }
QTabWidget::pane { border: 1px solid #343846; border-radius: 6px; }
QScrollArea { border: 0; background: transparent; }
QScrollBar:vertical { background: #1b1d24; width: 9px; margin: 0; }
QScrollBar::handle:vertical { background: #3b4152; border-radius: 4px; min-height: 24px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
"""


def fmt_size(n: int) -> str:
    return f'{n / 1024:.0f} KB' if n < 1024 * 1024 else f'{n / 1024 / 1024:.1f} MB'


def sha256_file(path: str) -> str:
    try:
        with open(path, 'rb') as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except OSError:
        return ''


def friendly_error(exc: Exception) -> str:
    """规格 6.9：异常 → 用户可操作话术。Key 不拼进任何字符串。"""
    msg = str(exc) or exc.__class__.__name__
    if isinstance(exc, RuntimeError) and ('401' in msg or '403' in msg):
        return msg + '\n请检查 .env 里的 Key 是否加了双引号。'
    if isinstance(exc, RuntimeError) and any(k in msg for k in ('timeout', 'URLError', '网络', '连接')):
        return '网络请求失败，检查代理/网络后重试。\n' + msg
    if isinstance(exc, ValueError) and ('行数' in msg or 'mismatch' in msg):
        return 'OCR 框数据与母版不是同一次运行产生的，请重跑 OCR。\n' + msg
    if isinstance(exc, ValueError):
        return '模型返回异常，已中止且未写文件；可直接重试。\n' + msg
    if isinstance(exc, FileNotFoundError):
        return msg + '\n请到「设置 → 环境自检」查看缺失项。'
    return '处理失败：' + msg


def label(text: str, name: str = '') -> QtWidgets.QLabel:
    widget = QtWidgets.QLabel(text)
    if name:
        widget.setObjectName(name)
    widget.setWordWrap(True)
    return widget


def hrow(*widgets: QtWidgets.QWidget, stretch: int | None = None) -> QtWidgets.QWidget:
    box = QtWidgets.QWidget()
    layout = QtWidgets.QHBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    for widget in widgets:
        if widget is None:
            layout.addStretch(1)
        else:
            layout.addWidget(widget)
    if stretch is not None:
        layout.addStretch(stretch)
    return box


def group(title: str) -> QtWidgets.QGroupBox:
    box = QtWidgets.QGroupBox(title)
    box.setLayout(QtWidgets.QVBoxLayout())
    box.layout().setSpacing(7)
    return box


def form_rows(*pairs: tuple[str, QtWidgets.QWidget]) -> QtWidgets.QWidget:
    box = QtWidgets.QWidget()
    layout = QtWidgets.QFormLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(9)
    layout.setLabelAlignment(QtCore.Qt.AlignmentFlag.AlignRight)
    for text, widget in pairs:
        layout.addRow(text, widget)
    return box


@dataclass
class Project:
    """一个视频项目。批量队列展开时 ProjectList 只需变成多元素列表。"""
    video: str = ''
    output: str = ''                 # 打轴成品 .ass（视频同目录同名）
    profile: str = 'parako_vertical'
    meta: dict = field(default_factory=dict)
    stage: dict = field(default_factory=lambda: {s: 'pending' for s in STEPS})
    last_result: dict = field(default_factory=dict)
    translation_rows: list = field(default_factory=list)
    low_conf: list = field(default_factory=list)
    style_report: dict = field(default_factory=dict)
    boxes_path: str = ''

    @property
    def stem(self) -> str:
        return os.path.splitext(self.video)[0] if self.video else ''

    @property
    def master(self) -> str:
        return self.stem + '.master.ass'

    @property
    def draft(self) -> str:
        return self.master.replace('.master.ass', '.zh-CN.draft.master.ass')

    @property
    def draft_report(self) -> str:
        return self.master.replace('.master.ass', '.zh-CN.draft.json')

    @property
    def styled(self) -> str:
        return self.draft.replace('.master.ass', '.m5.styled.master.ass')

    @property
    def style_report_path(self) -> str:
        return self.draft.replace('.master.ass', '.m5.style.json')

    @property
    def final_ass(self) -> str:
        return self.styled.replace('.master.ass', '.ass')

    @property
    def preview(self) -> str:
        return self.final_ass.replace('.ass', '.preview.mp4')

    def artifact_paths(self) -> list[tuple[str, str]]:
        return [
            ('打轴母版', self.master),
            ('打轴成品', self.output),
            ('复核清单', self.stem + '.review.txt'),
            ('ASR 报告', self.stem + '.asr.json'),
            ('中文草稿母版', self.draft),
            ('翻译报告', self.draft_report),
            ('样式母版', self.styled),
            ('样式报告', self.style_report_path),
            ('最终成品', self.final_ass),
            ('预览 mp4', self.preview),
        ]


class ProjectList:
    """规格 0.1 决策 1：第一批长度为 1，但所有读写都经过这里。"""

    def __init__(self) -> None:
        self._items: list[Project] = [Project()]

    @property
    def current(self) -> Project:
        return self._items[0]

    def __len__(self) -> int:
        return len(self._items)

    def append(self, project: Project) -> None:
        self._items.append(project)


class StepWorker(QtCore.QObject):
    """所有长任务统一走 QThread + moveToThread，取消用 threading.Event 穿透。"""
    progress = QtCore.pyqtSignal(float, str)
    succeeded = QtCore.pyqtSignal(object)
    cancelled = QtCore.pyqtSignal()
    failed = QtCore.pyqtSignal(str, str)
    done = QtCore.pyqtSignal()

    def __init__(self, job: Callable[[Callable, Callable], Any],
                 cancel_event: threading.Event):
        super().__init__()
        self.job = job
        self.cancel_event = cancel_event

    @QtCore.pyqtSlot()
    def run(self) -> None:
        try:
            result = self.job(
                lambda frac, msg: self.progress.emit(frac, msg),
                self.cancel_event.is_set)
            self.succeeded.emit(result)
        except Exception as exc:
            if exc.__class__.__name__ in ('CancelledError', 'BurnCancelled'):
                self.cancelled.emit()
            else:
                self.failed.emit(friendly_error(exc), traceback.format_exc())
        finally:
            self.done.emit()


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, demo: bool = False):
        super().__init__()
        self.setWindowTitle('AutoSubtitle · 自动打轴机  v2')
        self.resize(1420, 900)
        self.setMinimumSize(1120, 720)
        self.setAcceptDrops(True)

        self.projects = ProjectList()
        self.env: dict = {}
        self.thread: QtCore.QThread | None = None
        self.worker: StepWorker | None = None
        self.cancel_event = threading.Event()
        self._close_after_done = False
        self._run_buttons: list[QtWidgets.QPushButton] = []
        self._pipeline: list[tuple[str, Callable]] = []
        self._pipeline_active = False
        self._last_step = ''
        self._last_ok = False
        self._pause_after_translate = True
        self.demo = demo
        self.state_path = os.path.join(user_root(), 'gui_state.json')
        self.preset_path = os.path.join(user_root(), 'presets.json')
        self.consent_path = os.path.join(user_root(), 'consent.json')

        self._build_ui()
        self._load_state()
        self.refresh_env()
        self._apply_demo() if demo else None
        self.refresh_artifacts()
        self._log('界面就绪。' + ('' if BACKEND_OK else ' 后端未完整加载：' + BACKEND_ERROR))

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        outer = QtWidgets.QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        outer.addWidget(self._build_header())
        body = QtWidgets.QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self._build_nav(), 0)
        body.addWidget(self._build_stack(), 1)
        outer.addLayout(body, 1)
        outer.addWidget(self._build_footer())

    def _build_header(self) -> QtWidgets.QFrame:
        frame = QtWidgets.QFrame()
        frame.setObjectName('Header')
        frame.setFixedHeight(74)
        layout = QtWidgets.QHBoxLayout(frame)
        layout.setContentsMargins(18, 8, 18, 8)
        layout.setSpacing(14)

        titles = QtWidgets.QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(label('AutoSubtitle', 'Title'))
        titles.addWidget(label('日文字幕 → 时间轴 / 原文 / 中文 / 出片', 'SubTitle'))
        layout.addLayout(titles)
        layout.addSpacing(6)

        self.project_title = label('未选择视频', 'Value')
        self.project_title.setMinimumWidth(240)
        layout.addWidget(self.project_title)
        layout.addStretch(1)

        self.env_lamps: dict[str, QtWidgets.QPushButton] = {}
        for key, text in (('ocr', 'OCR'), ('asr', '声音'), ('ffmpeg', 'ffmpeg'),
                          ('api_key', '翻译服务'), ('fonts', '字体')):
            button = QtWidgets.QPushButton('●  ' + text)
            button.setFlat(True)
            button.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
            button.clicked.connect(lambda _, k=key: self._on_lamp(k))
            self.env_lamps[key] = button
            layout.addWidget(button)

        settings = QtWidgets.QPushButton('设置')
        settings.clicked.connect(self.open_settings)
        layout.addWidget(settings)
        self.log_toggle = QtWidgets.QPushButton('日志')
        self.log_toggle.setCheckable(True)
        self.log_toggle.clicked.connect(self._toggle_log)
        layout.addWidget(self.log_toggle)
        return frame

    def _build_nav(self) -> QtWidgets.QFrame:
        frame = QtWidgets.QFrame()
        frame.setObjectName('Nav')
        frame.setFixedWidth(218)
        layout = QtWidgets.QVBoxLayout(frame)
        layout.setContentsMargins(12, 16, 12, 14)
        layout.setSpacing(4)

        layout.addWidget(label('流水线', 'Hint'))
        self.nav_buttons: list[QtWidgets.QPushButton] = []
        self.nav_group = QtWidgets.QButtonGroup(self)
        self.nav_group.setExclusive(True)
        for index, name in enumerate(STEPS):
            button = QtWidgets.QPushButton(f'   {index + 1}   {name}')
            button.setObjectName('NavBtn')
            button.setCheckable(True)
            button.setCursor(QtGui.QCursor(QtCore.Qt.CursorShape.PointingHandCursor))
            self.nav_group.addButton(button, index)
            button.clicked.connect(lambda _, i=index: self.stack.setCurrentIndex(i))
            layout.addWidget(button)
            self.nav_buttons.append(button)
        self.nav_buttons[0].setChecked(True)

        layout.addSpacing(16)
        layout.addWidget(label('产物', 'Hint'))
        self.artifact_list = QtWidgets.QListWidget()
        self.artifact_list.itemDoubleClicked.connect(self._open_artifact)
        layout.addWidget(self.artifact_list, 1)

        self.pipeline_button = QtWidgets.QPushButton('一键全流程')
        self.pipeline_button.setObjectName('Primary')
        self.pipeline_button.clicked.connect(self.start_pipeline)
        layout.addWidget(self.pipeline_button)
        self.continue_button = QtWidgets.QPushButton('继续（已人工复核）')
        self.continue_button.setObjectName('Primary')
        self.continue_button.setVisible(False)
        self.continue_button.clicked.connect(self._continue_pipeline)
        layout.addWidget(self.continue_button)
        return frame

    def _build_stack(self) -> QtWidgets.QStackedWidget:
        self.stack = QtWidgets.QStackedWidget()
        self.stack.setContentsMargins(0, 0, 0, 0)
        for builder in (self._page_select, self._page_axis, self._page_ocr,
                        self._page_translate, self._page_style, self._page_export):
            page = QtWidgets.QWidget()
            layout = QtWidgets.QVBoxLayout(page)
            layout.setContentsMargins(22, 18, 22, 18)
            layout.setSpacing(12)
            head = QtWidgets.QVBoxLayout()
            head.setSpacing(2)
            head.addWidget(label('', 'Heading'))
            head.addWidget(label('', 'Hint'))
            layout.addLayout(head)
            builder(layout)
            layout.addStretch(1)
            scroll = QtWidgets.QScrollArea()
            scroll.setWidgetResizable(True)
            holder = QtWidgets.QWidget()
            holder_layout = QtWidgets.QVBoxLayout(holder)
            holder_layout.setContentsMargins(22, 18, 22, 18)
            holder_layout.setSpacing(12)
            # 把上面构造的 layout 内容迁进可滚动容器
            while layout.count():
                item = layout.takeAt(0)
                if item.layout():
                    holder_layout.addLayout(item.layout())
                elif item.widget():
                    holder_layout.addWidget(item.widget())
            holder_layout.addStretch(1)
            scroll.setWidget(holder)
            wrap = QtWidgets.QWidget()
            wrap_layout = QtWidgets.QVBoxLayout(wrap)
            wrap_layout.setContentsMargins(0, 0, 0, 0)
            wrap_layout.addWidget(scroll)
            self.stack.addWidget(wrap)
        return self.stack

    def _page_head(self, layout: QtWidgets.QVBoxLayout, index: int) -> None:
        item = layout.itemAt(0)
        if item and item.layout():
            head = item.layout()
            head.itemAt(0).widget().setText(f'{index + 1} · {STEPS[index]}')
            head.itemAt(1).widget().setText(STEP_HINT[STEPS[index]])

    # ---- 1 选片 ---------------------------------------------------------
    def _page_select(self, layout: QtWidgets.QVBoxLayout) -> None:
        self._page_head(layout, 0)
        box = group('视频文件（可直接把文件拖进窗口）')
        self.video_edit = QtWidgets.QLineEdit()
        self.video_edit.setPlaceholderText('选择或拖入 .mp4 / .mkv / .webm / .mov / .flv / .m4v / .avi')
        browse = QtWidgets.QPushButton('浏览…')
        browse.clicked.connect(self.browse_video)
        box.layout().addWidget(hrow(self.video_edit, browse))
        self.video_error = label('', 'Hint')
        box.layout().addWidget(self.video_error)
        self.meta_label = label('分辨率 / 帧率 / 帧数 / 时长：—', 'Hint')
        box.layout().addWidget(self.meta_label)
        layout.addWidget(box)

        naming = group('输出命名（程序约定，中间文件名不可手改）')
        self.output_label = label('—', 'Value')
        naming.layout().addWidget(form_rows(('打轴成品', self.output_label)))
        naming.layout().addWidget(label(
            '母版 / 中文草稿 / 样式母版 / 最终成品 / 预览 mp4 都由这个路径按固定命名链派生，'
            '改一个就会断链。', 'Hint'))
        layout.addWidget(naming)

        env_box = group('环境自检')
        self.env_detail = QtWidgets.QPlainTextEdit()
        self.env_detail.setReadOnly(True)
        self.env_detail.setFixedHeight(108)
        env_box.layout().addWidget(self.env_detail)
        refresh = QtWidgets.QPushButton('重新自检')
        refresh.clicked.connect(self.refresh_env)
        env_box.layout().addWidget(hrow(refresh, None))
        env_box.layout().addWidget(label('纯打轴路径不需要任何模型；OCR / 声音校验模型是可选的。', 'Hint'))
        layout.addWidget(env_box)

        next_button = QtWidgets.QPushButton('下一步 · 打轴  →')
        next_button.setObjectName('Primary')
        next_button.clicked.connect(lambda: self.goto_step(1))
        layout.addWidget(hrow(next_button, None))

    # ---- 2 打轴 ---------------------------------------------------------
    def _page_axis(self, layout: QtWidgets.QVBoxLayout) -> None:
        self._page_head(layout, 1)
        basic = group('基本参数')
        self.profile_combo = QtWidgets.QComboBox()
        if BACKEND_OK:
            for key in list_profiles():
                try:
                    display = load_profile(key).get('display_name', key)
                except Exception:
                    display = key
                self.profile_combo.addItem(f'{display}  ·  {key}', key)
        else:
            self.profile_combo.addItem('竖屏短片  ·  parako_vertical', 'parako_vertical')
        idx = self.profile_combo.findData('parako_vertical')
        self.profile_combo.setCurrentIndex(max(0, idx))
        self.profile_combo.currentIndexChanged.connect(self._on_profile_changed)

        self.op_combo = QtWidgets.QComboBox()
        self.op_combo.addItem('自动识别', None)
        for i, name in enumerate(['远古 OP', '旧 OP', '新 OP-长', '新 OP-短']):
            self.op_combo.addItem(name, i)

        self.roi_group = QtWidgets.QButtonGroup(self)
        roi_widget = QtWidgets.QWidget()
        roi_layout = QtWidgets.QHBoxLayout(roi_widget)
        roi_layout.setContentsMargins(0, 0, 0, 0)
        for i, (text, value) in enumerate((('固定（默认，更快）', None), ('动态跟随', 'dynamic'))):
            radio = QtWidgets.QRadioButton(text)
            radio.setProperty('roi', value)
            self.roi_group.addButton(radio, i)
            roi_layout.addWidget(radio)
        roi_layout.addStretch(1)
        self.roi_group.button(0).setChecked(True)
        basic.layout().addWidget(form_rows(
            ('视频类型', self.profile_combo), ('OP 类型', self.op_combo),
            ('字幕带定位', roi_widget)))
        basic.layout().addWidget(label(
            '动态只平移 y、保持框高，仅用于字幕上下移动的片源；固定模式没有 OCR 快速路径。', 'Hint'))
        layout.addWidget(basic)

        checks = group('可选项')
        self.pts_check = QtWidgets.QCheckBox('使用 PTS 时间戳（VFR 片源）')
        self.debug_check = QtWidgets.QCheckBox('写入「示范性字幕N」占位文本（基线回归用）')
        self.cache_check = QtWidgets.QCheckBox('保存特征缓存到指定目录（便于反复调参）')
        self.cache_dir = QtWidgets.QLineEdit()
        self.cache_dir.setPlaceholderText('留空则不缓存；填写目录路径')
        self.cache_dir.setEnabled(False)
        self.cache_check.toggled.connect(self.cache_dir.setEnabled)
        self.dry_check = QtWidgets.QCheckBox('试跑：只报切点，不写任何文件')
        grid = QtWidgets.QGridLayout()
        for i, widget in enumerate((self.pts_check, self.debug_check,
                                    self.cache_check, self.dry_check)):
            grid.addWidget(widget, i // 2, i % 2)
        checks.layout().addLayout(grid)
        checks.layout().addWidget(self.cache_dir)

        self.method_combo = QtWidgets.QComboBox()
        self.method_combo.addItem('跟随 profile', None)
        for value in ('hybrid', 'presence', 'phash'):
            self.method_combo.addItem(value, value)
        self.features_edit = QtWidgets.QLineEdit()
        self.features_edit.setPlaceholderText('可选：已有 .npz 特征缓存（跳过解码）')
        checks.layout().addWidget(form_rows(
            ('检测方法（高级）', self.method_combo), ('特征缓存文件', self.features_edit)))
        layout.addWidget(checks)

        self.axis_start = QtWidgets.QPushButton('开始打轴')
        self.axis_start.setObjectName('Primary')
        self.axis_start.clicked.connect(self.start_axis)
        self._run_buttons.append(self.axis_start)
        layout.addWidget(hrow(self.axis_start, None))

        result_box = group('结果摘要')
        self.axis_result = QtWidgets.QPlainTextEdit()
        self.axis_result.setReadOnly(True)
        self.axis_result.setFixedHeight(150)
        self.axis_result.setPlaceholderText('跑完这里显示：帧数 / fps / 分辨率、20 段 → 20 行、取色成功数、耗时…')
        result_box.layout().addWidget(self.axis_result)
        layout.addWidget(result_box)

    # ---- 3 文字层 -------------------------------------------------------
    def _page_ocr(self, layout: QtWidgets.QVBoxLayout) -> None:
        self._page_head(layout, 2)
        box = group('OCR 日语文字层')
        self.ocr_check = QtWidgets.QCheckBox('启用 OCR（重跑打轴并在同一次运行里识别原文）')
        self.review_check = QtWidgets.QCheckBox('输出人工复核清单 .review.txt')
        self.extra_check = QtWidgets.QCheckBox('独立标题 / 标签 / 效果字事件（本片 11 条）')
        self.zoom_check = QtWidgets.QCheckBox('字幕带 2× 放大（CER 5.41% → 3.78%，但会裁掉标题）')
        self.asr_check = QtWidgets.QCheckBox('whisper.cpp 声音校验（只写 .asr.json，不改时间轴）')
        self.review_check.setChecked(True)
        self.extra_check.setChecked(True)
        for widget in (self.review_check, self.extra_check, self.zoom_check):
            widget.setEnabled(False)
        self.ocr_frames = QtWidgets.QSpinBox()
        self.ocr_frames.setRange(1, 7)
        self.ocr_frames.setValue(2)
        self.ocr_frames.setEnabled(False)
        self.ocr_frames.setSpecialValueText('跟随 profile')
        for widget in (self.ocr_check, self.review_check, self.extra_check,
                       self.zoom_check, self.asr_check):
            box.layout().addWidget(widget)
        box.layout().addWidget(form_rows(('每段代表帧数', self.ocr_frames)))
        box.layout().addWidget(label(
            '实测：3 帧略优于 2 帧，7 帧没有额外收益；真正有效的是放大，不是堆帧数。'
            '本片 732 帧 / 30.5s 约需 192 秒，请勿以为卡死。', 'Hint'))
        self.ocr_check.toggled.connect(self._on_ocr_toggled)
        self.zoom_check.toggled.connect(self._on_zoom_toggled)
        layout.addWidget(box)

        self.ocr_start = QtWidgets.QPushButton('运行（打轴 + OCR）')
        self.ocr_start.setObjectName('Primary')
        self.ocr_start.clicked.connect(self.start_axis)
        self._run_buttons.append(self.ocr_start)
        open_review = QtWidgets.QPushButton('打开复核清单')
        open_review.clicked.connect(lambda: self._open_path(self.projects.current.stem + '.review.txt'))
        layout.addWidget(hrow(self.ocr_start, open_review, None))

        low_box = group('低置信段（需人工复核）')
        self.low_table = QtWidgets.QTableWidget(0, 5)
        self.low_table.setHorizontalHeaderLabels(['段', '时间', '识别原文', '置信度', '角色'])
        self.low_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.low_table.horizontalHeader().setSectionResizeMode(
            QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.low_table.horizontalHeader().setStretchLastSection(True)
        self.low_table.setFixedHeight(160)
        low_box.layout().addWidget(self.low_table)
        layout.addWidget(low_box)

    # ---- 4 翻译 ---------------------------------------------------------
    def _page_translate(self, layout: QtWidgets.QVBoxLayout) -> None:
        self._page_head(layout, 3)
        box = group('翻译服务（默认免费）')
        self.provider_combo = QtWidgets.QComboBox()
        for text, value in (
                ('auto · 优先智谱免费，缺 Key 自动零 Key 谷歌（默认）', 'auto'),
                ('智谱 GLM-4-Flash · 永久免费 · 需免费 Key', 'zhipu'),
                ('谷歌翻译 · 零 Key 机器直译（应急档）', 'google'),
                ('DeepSeek · 付费高质量档', 'deepseek')):
            self.provider_combo.addItem(text, value)
        current = os.environ.get('TRANSLATION_PROVIDER', 'auto').strip().lower()
        self.provider_combo.setCurrentIndex(max(0, self.provider_combo.findData(current)))
        self.model_combo = QtWidgets.QComboBox()
        self.model_combo.addItem('deepseek-v4-pro（默认）', 'deepseek-v4-pro')
        self.model_combo.addItem('deepseek-v4-flash', 'deepseek-v4-flash')
        self.effort_combo = QtWidgets.QComboBox()
        for value in ('low', 'none', 'high', 'max'):
            self.effort_combo.addItem(value + ('（默认）' if value == 'low' else ''), value)
        self.max_chars = QtWidgets.QSpinBox()
        self.max_chars.setRange(8, 48)
        self.max_chars.setValue(12)
        self.glossary_combo = QtWidgets.QComboBox()
        self.glossary_combo.addItem('内置术语表', '')
        custom = QtWidgets.QPushButton('选择 JSON…')
        custom.clicked.connect(self._choose_glossary)
        self.glossary_path = ''
        self.translate_extras = QtWidgets.QCheckBox('同时翻译标题 / 标签等独立事件（默认开）')
        self.translate_extras.setChecked(True)
        box.layout().addWidget(form_rows(
            ('翻译服务', self.provider_combo),
            ('模型', self.model_combo), ('思考档位', self.effort_combo),
            ('中文行宽', self.max_chars)))
        box.layout().addWidget(hrow(QtWidgets.QLabel('术语表'), self.glossary_combo, custom, None))
        box.layout().addWidget(self.translate_extras)
        self.extra_check.toggled.connect(self._on_c5_toggled)
        box.layout().addWidget(label(
            '「模型 / 思考档位」只对 DeepSeek 付费档有效，免费档由预设决定。'
            '智谱 GLM-4-Flash 永久免费但需注册领 Key；零 Key 谷歌档是机器直译，'
            '整句连贯性明显较弱，建议优先配智谱 Key。'
            'pro 对标题「紙を最後に」四档全对，flash 四档全错。', 'Hint'))
        layout.addWidget(box)

        notice = group('会联网 · 默认免费')
        notice.layout().addWidget(label(
            '只有日语台词正文会发送到所选翻译服务；视频、帧图像、时间轴、颜色、API Key 都不会发送。'
            '默认走免费服务，只有显式选 DeepSeek 才会产生费用。'
            '译文是自动草稿，发布前必须逐句人工复核。', 'Hint'))
        self.privacy_button = QtWidgets.QPushButton('查看 / 撤销隐私同意')
        self.privacy_button.clicked.connect(self._privacy_dialog)
        notice.layout().addWidget(hrow(self.privacy_button, None))
        layout.addWidget(notice)

        self.translate_start = QtWidgets.QPushButton('翻译母版')
        self.translate_start.setObjectName('Primary')
        self.translate_start.clicked.connect(self.start_translate)
        self._run_buttons.append(self.translate_start)
        self.force_translate = QtWidgets.QPushButton('强制重翻')
        self.force_translate.clicked.connect(lambda: self.start_translate(force=True))
        self._run_buttons.append(self.force_translate)
        self.reuse_hint = label('', 'Hint')
        layout.addWidget(hrow(self.translate_start, self.force_translate, None))
        layout.addWidget(self.reuse_hint)

        review = group('逐句复核')
        toolbar = QtWidgets.QHBoxLayout()
        self.row_filter = QtWidgets.QComboBox()
        for text in ('全部', '已翻译', '已跳过', '独立事件'):
            self.row_filter.addItem(text)
        self.row_filter.currentIndexChanged.connect(self._fill_review_table)
        self.row_search = QtWidgets.QLineEdit()
        self.row_search.setPlaceholderText('搜索日语原文 / 中文译文…')
        self.row_search.textChanged.connect(self._fill_review_table)
        toolbar.addWidget(QtWidgets.QLabel('筛选'))
        toolbar.addWidget(self.row_filter)
        toolbar.addWidget(self.row_search, 1)
        review.layout().addLayout(toolbar)
        self.review_table = QtWidgets.QTableWidget(0, 5)
        self.review_table.setHorizontalHeaderLabels(['行', '角色', '日语原文', '中文译文', '状态'])
        self.review_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.review_table.horizontalHeader().setSectionResizeMode(
            QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.review_table.horizontalHeader().setSectionResizeMode(
            3, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.review_table.setMinimumHeight(230)
        self.review_table.doubleClicked.connect(self._open_master_in_aegisub)
        review.layout().addWidget(self.review_table)
        self.review_stats = label('—', 'Hint')
        review.layout().addWidget(self.review_stats)
        open_report = QtWidgets.QPushButton('打开翻译报告 JSON')
        open_report.clicked.connect(lambda: self._open_path(self.projects.current.draft_report))
        review.layout().addWidget(hrow(open_report, None))
        layout.addWidget(review)

    # ---- 5 样式 ---------------------------------------------------------
    def _page_style(self, layout: QtWidgets.QVBoxLayout) -> None:
        self._page_head(layout, 4)
        box = group('字体 / 字号匹配')
        self.boxes_label = label('尚未找到 OCR 框数据（boxes JSON）。', 'Hint')
        choose = QtWidgets.QPushButton('选择 boxes JSON…')
        choose.clicked.connect(self._choose_boxes)
        box.layout().addWidget(self.boxes_label)
        box.layout().addWidget(hrow(choose, None))
        box.layout().addWidget(label(
            '样式匹配只改样式表里的 Fontname / Fontsize，不动事件行、不动位置、不动颜色。'
            '生产链路的 boxes 侧车尚未落地（规格 8.1）；可先用已有诊断脚本产物。', 'Hint'))
        self.style_start = QtWidgets.QPushButton('匹配字体')
        self.style_start.setObjectName('Primary')
        self.style_start.setEnabled(False)
        self.style_start.clicked.connect(self.start_style)
        self._run_buttons.append(self.style_start)
        box.layout().addWidget(hrow(self.style_start, None))
        layout.addWidget(box)

        result = group('匹配结果')
        self.style_result = QtWidgets.QPlainTextEdit()
        self.style_result.setReadOnly(True)
        self.style_result.setFixedHeight(130)
        self.style_result.setPlaceholderText('最佳字体、字号中位值、4 个候选评分与 limitations…')
        result.layout().addWidget(self.style_result)
        license_button = QtWidgets.QPushButton('字体许可（OFL-1.1）')
        license_button.clicked.connect(self._font_license_dialog)
        result.layout().addWidget(hrow(license_button, None))
        layout.addWidget(result)

    # ---- 6 出片 ---------------------------------------------------------
    def _page_export(self, layout: QtWidgets.QVBoxLayout) -> None:
        self._page_head(layout, 5)
        embed = group('后嵌入边框层（母版 → 成品）')
        self.embed_source = label('—', 'Hint')
        embed.layout().addWidget(self.embed_source)
        self.embed_start = QtWidgets.QPushButton('生成成品')
        self.embed_start.setObjectName('Primary')
        self.embed_start.clicked.connect(self.start_embed)
        self._run_buttons.append(self.embed_start)
        self.embed_result = label('', 'Hint')
        embed.layout().addWidget(hrow(self.embed_start, None))
        embed.layout().addWidget(self.embed_result)
        embed.layout().addWidget(label('幂等：对已是成品的文件再跑会提示「未新增边框行」，不会叠加。', 'Hint'))
        layout.addWidget(embed)

        burn = group('烧录预览 mp4')
        self.burn_seconds = QtWidgets.QSpinBox()
        self.burn_seconds.setRange(0, 600)
        self.burn_seconds.setValue(15)
        self.burn_seconds.setSpecialValueText('全片')
        self.burn_check = QtWidgets.QCheckBox('只烧前 15 秒（快速检查标题 / 对白 / 标签三处位置）')
        self.burn_check.setChecked(True)
        burn.layout().addWidget(form_rows(('片段秒数', self.burn_seconds)))
        burn.layout().addWidget(self.burn_check)
        self.burn_start = QtWidgets.QPushButton('烧录预览')
        self.burn_start.setObjectName('Primary')
        self.burn_start.clicked.connect(self.start_burn)
        self._run_buttons.append(self.burn_start)
        open_video = QtWidgets.QPushButton('打开预览')
        open_video.clicked.connect(lambda: self._open_path(self.projects.current.preview))
        burn.layout().addWidget(hrow(self.burn_start, open_video, None))
        self.burn_hint = label('', 'Hint')
        burn.layout().addWidget(self.burn_hint)
        layout.addWidget(burn)

        artifacts = group('产物清单')
        self.artifact_table = QtWidgets.QTableWidget(0, 4)
        self.artifact_table.setHorizontalHeaderLabels(['产物', '状态', '大小', '路径'])
        self.artifact_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.artifact_table.horizontalHeader().setSectionResizeMode(
            QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.artifact_table.horizontalHeader().setSectionResizeMode(
            3, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.artifact_table.setMinimumHeight(220)
        self.artifact_table.doubleClicked.connect(self._open_artifact_row)
        artifacts.layout().addWidget(self.artifact_table)
        refresh = QtWidgets.QPushButton('刷新')
        refresh.clicked.connect(self.refresh_artifacts)
        open_dir = QtWidgets.QPushButton('打开所在目录')
        open_dir.clicked.connect(self._open_project_dir)
        artifacts.layout().addWidget(hrow(refresh, open_dir, None))
        layout.addWidget(artifacts)

    def _build_footer(self) -> QtWidgets.QFrame:
        frame = QtWidgets.QFrame()
        frame.setObjectName('Footer')
        layout = QtWidgets.QVBoxLayout(frame)
        layout.setContentsMargins(16, 9, 16, 9)
        layout.setSpacing(6)
        row = QtWidgets.QHBoxLayout()
        self.progress_bar = QtWidgets.QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.status_label = label('就绪', 'Hint')
        self.cancel_button = QtWidgets.QPushButton('取消')
        self.cancel_button.setObjectName('Danger')
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel)
        row.addWidget(self.progress_bar, 1)
        row.addWidget(self.status_label, 2)
        row.addWidget(self.cancel_button)
        layout.addLayout(row)
        self.log_view = QtWidgets.QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFixedHeight(110)
        self.log_view.setVisible(False)
        layout.addWidget(self.log_view)
        return frame

    # ------------------------------------------------------------- helpers
    def _log(self, text: str) -> None:
        stamp = time.strftime('%H:%M:%S')
        line = f'[{stamp}]  {text}'
        self.log_view.appendPlainText(line)
        try:
            logs = os.path.join(user_root(), 'logs')
            os.makedirs(logs, exist_ok=True)
            with open(os.path.join(logs, f'gui_{time.strftime("%Y%m%d")}.log'),
                      'a', encoding='utf-8') as handle:
                handle.write(line + '\n')
        except OSError:
            pass

    def _toggle_log(self) -> None:
        visible = self.log_toggle.isChecked()
        self.log_view.setVisible(visible)
        if visible:
            self.resize(self.width(), max(self.height(), 900))

    def _open_path(self, path: str) -> None:
        if not path or not os.path.isfile(path):
            QtWidgets.QMessageBox.information(self, '文件不存在', path or '尚未选择文件')
            return
        try:
            os.startfile(path)                       # noqa: S606 - Windows only
        except (AttributeError, OSError):
            QtWidgets.QMessageBox.information(self, '路径', path)

    def _open_project_dir(self) -> None:
        video = self.projects.current.video
        if not video:
            return
        try:
            subprocess.Popen(['explorer', '/select,', os.path.abspath(video)])
        except OSError:
            self._open_path(os.path.dirname(video))

    def _open_artifact(self, item: QtWidgets.QListWidgetItem) -> None:
        path = item.data(QtCore.Qt.ItemDataRole.UserRole)
        self._open_path(path)

    def _open_artifact_row(self, index: QtCore.QModelIndex) -> None:
        item = self.artifact_table.item(index.row(), 3)
        if item:
            self._open_path(item.text())

    def _open_master_in_aegisub(self, _index: QtCore.QModelIndex) -> None:
        self._open_path(self.projects.current.draft or self.projects.current.master)

    def goto_step(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self.nav_buttons[index].setChecked(True)

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QtGui.QDropEvent) -> None:
        urls = event.mimeData().urls()
        if not urls:
            return
        path = urls[0].toLocalFile()
        if os.path.splitext(path)[1].lower() in VIDEO_EXT:
            self.set_video(path)
        else:
            self.video_error.setText('这似乎不是视频文件；仍可在路径框里手动输入。')
            self.video_error.setStyleSheet('color:#e0af68;')

    def browse_video(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, '选择视频', self._last_dir or '',
            '视频文件 (*.mp4 *.mkv *.webm *.mov *.flv *.m4v *.avi)')
        if path:
            self.set_video(path)

    def set_video(self, path: str) -> None:
        project = self.projects.current
        project.video = path
        project.output = os.path.splitext(path)[0] + '.ass'
        self.video_edit.setText(path)
        self.project_title.setText('项目：' + os.path.basename(path))
        self.output_label.setText(project.output)
        self.video_error.setText('')
        self._last_dir = os.path.dirname(path)
        self._save_state()
        self.refresh_artifacts()
        self._read_meta(path)

    def _read_meta(self, path: str) -> None:
        # cv2.VideoCapture 只读元信息，仍放进工作线程避免大文件阻塞 UI。
        def job(_progress, _cancel):
            try:
                import cv2
                cap = cv2.VideoCapture(path)
                frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                fps = float(cap.get(cv2.CAP_PROP_FPS) or 0)
                width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
                height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
                cap.release()
                return frames, fps, width, height
            except Exception:
                return 0, 0.0, 0, 0
        self.run_step('读取视频信息', job, on_success=self._show_meta, quiet=True)

    def _show_meta(self, data: tuple) -> None:
        frames, fps, width, height = data
        seconds = frames / fps if fps else 0
        text = (f'{width}×{height}   ·   {fps:.3f} fps   ·   {frames} 帧   ·   '
                f'{seconds:.1f} 秒')
        self.meta_label.setText(text)
        self.projects.current.meta = dict(frames=frames, fps=fps,
                                          width=width, height=height,
                                          seconds=seconds)

    # ------------------------------------------------------------- env
    def refresh_env(self) -> None:
        self.env = check_environment()
        lines = []
        for key, lamp in self.env_lamps.items():
            info = self.env.get(key, {})
            ok = info.get('ok')
            optional = info.get('optional')
            color = '#9ece6a' if ok else ('#e0af68' if optional else '#f7768e')
            lamp.setStyleSheet(f'color: {color}; border: 0; padding: 4px 6px;')
            lamp.setToolTip(info.get('hint') or info.get('detail', ''))
            lines.append(f'{"✓" if ok else ("○" if optional else "✗")}  '
                         f'{key:8s}  {info.get("detail", "")}')
        self.env_detail.setPlainText('\n'.join(lines))
        if 'ffmpeg' in self.env:
            self.burn_start.setEnabled(bool(self.env['ffmpeg']['ok']))
            self.burn_hint.setText('' if self.env['ffmpeg']['ok'] else
                                   '未找到 ffmpeg，烧录已禁用；安装后点「重新自检」。')
        self._update_translate_button()

    def _on_lamp(self, key: str) -> None:
        info = self.env.get(key, {})
        QtWidgets.QMessageBox.information(
            self, '环境自检 · ' + key,
            info.get('detail', '') + ('\n\n' + info['hint'] if info.get('hint') else ''))

    # ---------------------------------------------------------- artifacts
    def refresh_artifacts(self) -> None:
        project = self.projects.current
        self.artifact_list.clear()
        self.artifact_table.setRowCount(0)
        for name, path in project.artifact_paths():
            exists = bool(path) and os.path.isfile(path)
            item = QtWidgets.QListWidgetItem(('●  ' if exists else '○  ') + name)
            item.setData(QtCore.Qt.ItemDataRole.UserRole, path)
            item.setForeground(QtGui.QColor('#c9cede' if exists else '#6b7182'))
            self.artifact_list.addItem(item)
            row = self.artifact_table.rowCount()
            self.artifact_table.insertRow(row)
            size = fmt_size(os.path.getsize(path)) if exists else '—'
            for col, value in enumerate((name, '已生成' if exists else '未生成', size, path)):
                cell = QtWidgets.QTableWidgetItem(value)
                if not exists:
                    cell.setForeground(QtGui.QColor('#6b7182'))
                self.artifact_table.setItem(row, col, cell)
        self.embed_source.setText('后嵌入输入：' + (project.styled if os.path.isfile(project.styled)
                                                else project.draft if os.path.isfile(project.draft)
                                                else project.master))
        self._detect_boxes()
        self._update_translate_button()
        self._fill_review_table()

    def _detect_boxes(self) -> None:
        project = self.projects.current
        candidates = [
            project.boxes_path,
            os.path.splitext(project.output)[0] + '.ocr.json',
            project.stem + '.ocr.json',
            project.stem + '.m2_ocr_boxes.json',
            os.path.join(ROOT, 'tests', 'real', 'm2_ocr_boxes.json'),
        ]
        found = next((p for p in candidates if p and os.path.isfile(p)), '')
        project.boxes_path = found
        self.style_start.setEnabled(bool(found) and os.path.isfile(
            project.draft or project.master))
        if found:
            self.boxes_label.setText('OCR 框数据：' + found)
            self.boxes_label.setStyleSheet('color:#9ece6a;')
        else:
            self.boxes_label.setText(
                '缺少 OCR 框数据，样式匹配已禁用。生产链路的 boxes 侧车（规格 8.1）尚未落地；'
                '可点下方按钮选择已有诊断产物。')
            self.boxes_label.setStyleSheet('color:#e0af68;')

    def _choose_boxes(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, '选择 OCR boxes JSON', '', 'JSON (*.json)')
        if path:
            self.projects.current.boxes_path = path
            self.refresh_artifacts()

    # ------------------------------------------------------------- worker
    def run_step(self, title: str,
                 job: Callable[[Callable, Callable], Any],
                 on_success: Callable[[Any], None] | None = None,
                 guard: str | None = None, quiet: bool = False) -> None:
        if self.thread is not None:
            QtWidgets.QMessageBox.information(self, '正在运行', '请等待当前任务结束或先取消。')
            return
        self.cancel_event = threading.Event()
        self._close_after_done = False
        self._last_step = title
        self._last_ok = False
        self.progress_bar.setValue(0)
        if not quiet:
            self.status_label.setText(title + ' · 正在启动…')
            self._log('开始：' + title)
        for button in self._run_buttons:
            button.setEnabled(False)
        self.cancel_button.setEnabled(not quiet)
        before = self._snapshot(guard) if guard else None

        self.thread = QtCore.QThread(self)
        self.worker = StepWorker(job, self.cancel_event)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.progress.connect(self._on_progress)
        self.worker.succeeded.connect(
            lambda result: self._on_step_ok(title, result, on_success, guard, before, quiet))
        self.worker.failed.connect(lambda msg, tb: self._on_step_fail(title, msg, tb))
        self.worker.cancelled.connect(lambda: self._on_step_cancel(title, guard, before))
        self.worker.done.connect(self.thread.quit)
        self.thread.finished.connect(self._on_thread_finished)
        self.thread.start()

    @staticmethod
    def _snapshot(path: str) -> tuple[bool, int, float]:
        if os.path.isfile(path):
            stat = os.stat(path)
            return True, stat.st_size, stat.st_mtime
        return False, 0, 0.0

    def _on_progress(self, frac: float, msg: str) -> None:
        self.progress_bar.setValue(max(0, min(100, int(round(frac * 100)))))
        self.status_label.setText(msg)

    def _on_step_ok(self, title, result, on_success, guard, before, quiet) -> None:
        self._last_ok = True
        self.progress_bar.setValue(100)
        self.status_label.setText(title + ' · 完成')
        if on_success:
            try:
                on_success(result)
            except Exception as exc:
                self._log(title + ' 结果处理异常：' + str(exc))
        if not quiet:
            self._log('完成：' + title)
        self.refresh_artifacts()

    def _on_step_fail(self, title: str, msg: str, tb: str) -> None:
        self._last_ok = False
        self.status_label.setText(title + ' · 失败')
        self._log('失败：' + title + ' → ' + msg.replace('\n', ' '))
        self._log(tb.strip())
        QtWidgets.QMessageBox.critical(self, title + '失败', msg)

    def _on_step_cancel(self, title: str, guard: str | None, before) -> None:
        self._last_ok = False
        self.status_label.setText('已取消，未写入任何半成品文件')
        self._log('取消：' + title)
        if guard and before and self._snapshot(guard) != before:
            self._log('警告：取消后目标文件发生变化，请检查 ' + guard)

    def _on_thread_finished(self) -> None:
        if self.worker:
            self.worker.deleteLater()
        if self.thread:
            self.thread.deleteLater()
        self.worker = None
        self.thread = None
        self.cancel_button.setEnabled(False)
        for button in self._run_buttons:
            button.setEnabled(True)
        # 环境检查可能禁用个别按钮
        if 'ffmpeg' in self.env and not self.env['ffmpeg']['ok']:
            self.burn_start.setEnabled(False)
        if self._close_after_done:
            self.close()
            return
        if self._pipeline_active:
            if not self._last_ok:
                self._pipeline_active = False
                self._pipeline.clear()
                self.continue_button.setVisible(False)
                self._log('流水线已中止（有步骤失败）。')
            elif self._last_step == '翻译' and self._pause_after_translate:
                self.continue_button.setVisible(True)
                self._log('翻译完成，已暂停等待人工复核；点「继续」跑后嵌入 + 烧录。')
            else:
                self._advance_pipeline()

    def cancel(self) -> None:
        if self.thread is not None:
            self.cancel_event.set()
            self.cancel_button.setEnabled(False)
            self.status_label.setText('正在取消，请稍候…')

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self._save_state()
        if self.thread is not None:
            answer = QtWidgets.QMessageBox.question(
                self, '任务仍在运行', '是否取消当前任务，完成后关闭窗口？')
            if answer == QtWidgets.QMessageBox.StandardButton.Yes:
                self._close_after_done = True
                self.cancel()
            event.ignore()
            return
        event.accept()

    # --------------------------------------------------------------- axis
    def _build_options(self) -> RunOptions:
        roi = self.roi_group.checkedButton()
        roi_mode = roi.property('roi') if roi else None
        frames = self.ocr_frames.value() if self.ocr_check.isChecked() else None
        return RunOptions(
            profile=self.profile_combo.currentData() or 'parako_vertical',
            output=self.projects.current.output,
            op=(self.op_combo.currentData() if self.profile_combo.currentData() == 'flag' else None),
            method=self.method_combo.currentData(),
            roi_mode=roi_mode,
            ocr=self.ocr_check.isChecked(),
            review=self.review_check.isChecked() and self.ocr_check.isChecked(),
            extra_events=self.extra_check.isChecked() and self.ocr_check.isChecked(),
            ocr_zoom=self.zoom_check.isChecked() and self.ocr_check.isChecked(),
            ocr_frames=frames,
            asr=self.asr_check.isChecked(),
            pts=self.pts_check.isChecked(),
            debug_text=self.debug_check.isChecked(),
            dry_run=self.dry_check.isChecked(),
            features=self.features_edit.text().strip() or None,
            features_dir=(self.cache_dir.text().strip() or None) if self.cache_check.isChecked() else None,
            quiet=True,
        )

    def start_axis(self) -> None:
        project = self.projects.current
        if not project.video or not os.path.isfile(project.video):
            QtWidgets.QMessageBox.warning(self, '输入无效', '请先在「选片」里选择存在的视频文件。')
            self.goto_step(0)
            return
        if not BACKEND_OK:
            QtWidgets.QMessageBox.critical(self, '后端不可用', BACKEND_ERROR)
            return
        options = self._build_options()
        if options.ocr_zoom and options.extra_events:
            box = QtWidgets.QMessageBox(self)
            box.setWindowTitle('参数冲突')
            box.setText('放大只裁字幕带，画面上方的标题 / 标签会被裁掉，独立事件会从 '
                        '11 行掉到 2 行；两者不建议同时使用。')
            still = box.addButton('仍然继续', QtWidgets.QMessageBox.ButtonRole.AcceptRole)
            drop = box.addButton('取消「独立事件」', QtWidgets.QMessageBox.ButtonRole.ActionRole)
            box.addButton('放弃运行', QtWidgets.QMessageBox.ButtonRole.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if clicked is drop:
                self.extra_check.setChecked(False)
                options = self._build_options()
            elif clicked is not still:
                return
        if not options.dry_run and os.path.isfile(project.output):
            answer = QtWidgets.QMessageBox.question(
                self, '确认覆盖', f'输出已存在，是否覆盖？\n{project.output}')
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                return

        def job(progress, cancel):
            return run_one(project.video, options.to_namespace(),
                           progress_callback=progress, cancel_callback=cancel)
        self.run_step('打轴', job, on_success=self._show_axis_result,
                      guard=None if options.dry_run else project.output)

    def _show_axis_result(self, result: dict) -> None:
        project = self.projects.current
        project.last_result = result
        lines = []
        frames = result.get('frames', 0)
        fps = result.get('fps', 0)
        resolution = result.get('resolution', (0, 0))
        lines.append(f'{frames} 帧 @ {fps:.3f} fps  ·  {resolution[0]}×{resolution[1]}  ·  '
                     f'{result.get("elapsed", 0):.1f}s')
        events = result.get('events', 0)
        ass_lines = result.get('ass_lines', events)
        extra = f'（成品 {ass_lines} 行）' if ass_lines != events else ''
        lines.append(f'{result.get("segments", 0)} 段 → {events} 行{extra}')
        if result.get('colored'):
            lines.append(f'逐段取色成功 {result["colored"]}/{result.get("segments", 0)} 段')
        if result.get('opening'):
            lines.append('识别到 OP：' + str(result['opening'].get('name', '')))
        if result.get('master'):
            lines.append('母版：' + result['master'])
        if result.get('output'):
            lines.append('成品：' + result['output'])
        ocr = result.get('ocr') or {}
        if ocr:
            lines.append(f'OCR：{ocr.get("recognized", 0)}/{ocr.get("segments", 0)} 段识别，'
                         f'低置信 {ocr.get("low_conf", 0)} 段，独立事件 {ocr.get("extra_events", 0)} 行')
            project.low_conf = ocr.get('low_conf_segments', [])
        if result.get('review'):
            lines.append('复核清单：' + result['review'])
        if result.get('asr_report'):
            lines.append('ASR 报告：' + result['asr_report'] + '（未改时间轴）')
        self.axis_result.setPlainText('\n'.join(lines))
        self._fill_low_table()
        for step in ('选片', '打轴'):
            project.stage[step] = 'done'
        self._update_nav_badges()

    def _fill_low_table(self) -> None:
        rows = self.projects.current.low_conf
        self.low_table.setRowCount(len(rows))
        for i, item in enumerate(rows):
            values = (str(item.get('segment', '')), item.get('time', ''),
                      item.get('text', item.get('raw', '')),
                      f'{item.get("score", 0):.2f}', item.get('actor', ''))
            for col, value in enumerate(values):
                self.low_table.setItem(i, col, QtWidgets.QTableWidgetItem(value))

    # ---------------------------------------------------------- translate
    def _translation_reusable(self) -> bool:
        project = self.projects.current
        if not (os.path.isfile(project.draft) and os.path.isfile(project.draft_report)):
            return False
        try:
            with open(project.draft_report, 'r', encoding='utf-8') as handle:
                report = json.load(handle)
            return (report.get('source_sha256') == sha256_file(project.master) and
                    report.get('output_sha256') == sha256_file(project.draft) and
                    report.get('include_extras') == self.translate_extras.isChecked() and
                    report.get('max_chars_per_line') == self.max_chars.value() and
                    report.get('model') == self.model_combo.currentData())
        except (OSError, ValueError):
            return False

    def _update_translate_button(self) -> None:
        if not hasattr(self, 'translate_start'):
            return
        reusable = self._translation_reusable()
        env_api = self.env.get('api_key', {})
        ready = bool(env_api.get('ok'))
        provider = env_api.get('provider', 'google')
        self.translate_start.setText('复用已有译文（不调用 API）' if reusable else
                                     f'翻译母版（{provider}）')
        self.reuse_hint.setText(
            '检测到同配置完整产物，点击不会发起网络请求；要重新生成请点「强制重翻」。'
            if reusable else
            (f'未检测到可复用产物，本次会调用 {provider} 翻译服务。' if ready
             else '所选翻译服务缺少 API Key，请到「设置 → 翻译」填写，'
                  '或改用 auto / google 零 Key 免费档。'))
        self.translate_start.setEnabled(ready)

    def _privacy_dialog(self) -> None:
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle('隐私告知 / 同意状态')
        box.setText('只有日语台词正文会发送到所选翻译服务；视频、帧图像、时间轴、颜色、'
                    'API Key 都不会发送。默认使用免费服务，只有显式选 DeepSeek 才会产生费用。'
                    '译文是自动草稿，发布前必须逐句人工复核。')
        agreed = os.path.isfile(self.consent_path)
        box.setInformativeText('当前状态：' + ('已同意' if agreed else '尚未同意'))
        revoke = box.addButton('撤销同意', QtWidgets.QMessageBox.ButtonRole.ActionRole)
        box.addButton('知道了', QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        box.exec()
        if box.clickedButton() is revoke and os.path.isfile(self.consent_path):
            os.remove(self.consent_path)
            self._log('已撤销隐私同意。')

    def _ensure_consent(self) -> bool:
        if os.path.isfile(self.consent_path):
            return True
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle('首次翻译 · 隐私告知')
        box.setText('只有日语台词正文会发送到所选翻译服务；视频、帧图像、时间轴、颜色、'
                    'API Key 都不会发送。默认使用免费服务，只有显式选 DeepSeek 才会产生费用。'
                    '译文是自动草稿，发布前必须逐句人工复核。')
        agree = box.addButton('同意并继续', QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        box.addButton('取消', QtWidgets.QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not agree:
            return False
        with open(self.consent_path, 'w', encoding='utf-8') as handle:
            json.dump({'agreed_at': time.strftime('%Y-%m-%d %H:%M:%S')}, handle)
        return True

    def _choose_glossary(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, '选择术语表 JSON', '', 'JSON (*.json)')
        if path:
            self.glossary_path = path
            self.glossary_combo.setItemText(0, '自定义：' + os.path.basename(path))

    def start_translate(self, force: bool = False) -> None:
        project = self.projects.current
        master = project.master
        if not os.path.isfile(master):
            QtWidgets.QMessageBox.warning(self, '缺少母版',
                                         '没有找到打轴母版 .master.ass。请先完成打轴；'
                                         '若 profile 不是 post 模式则不会生成母版。')
            self.goto_step(1)
            return
        if not self._ensure_consent():
            return
        from translation_layer import api_key_for, resolve_provider
        provider = self.provider_combo.currentData()
        resolved, note = resolve_provider(provider)
        if resolved in ('zhipu', 'deepseek') and not api_key_for(resolved):
            QtWidgets.QMessageBox.warning(
                self, '缺少 API Key',
                f'{resolved} 档需要 API Key。请到「设置 → 翻译」填写，'
                '或把翻译服务改回 auto（自动使用零 Key 免费档）。')
            return
        self._log(f'翻译服务：{resolved} — {note}')
        if force and os.path.isfile(project.draft):
            answer = QtWidgets.QMessageBox.question(
                self, '确认强制重翻', '这会覆盖已有中文草稿，可能冲掉人工复核过的译文。继续？')
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                return

        glossary_path = self.glossary_path
        model = self.model_combo.currentData()
        effort = self.effort_combo.currentData()
        max_chars = self.max_chars.value()
        include_extras = self.translate_extras.isChecked()

        def job(_progress, cancel):
            if cancel():
                raise CancelledError()
            from translation_layer import (DEFAULT_GLOSSARY, MasterTranslator,
                                           build_backend)
            overrides = {}
            if provider == 'deepseek':
                overrides = {'model': os.environ.get('DEEPSEEK_MODEL', model),
                            'effort': effort}
            backend, _info = build_backend(provider, timeout=120, **overrides)
            glossary = None
            if glossary_path:
                with open(glossary_path, 'r', encoding='utf-8') as handle:
                    glossary = json.load(handle)
                if not all(isinstance(k, str) and isinstance(v, str)
                           for k, v in glossary.items()):
                    raise ValueError('术语表必须是字符串到字符串的 JSON 对象')
            layer = MasterTranslator(backend, glossary=glossary or dict(DEFAULT_GLOSSARY),
                                     max_chars=max_chars, include_extras=include_extras)
            out_path, report_path, report = layer.run(master)
            return out_path, report_path, report

        self.run_step('翻译', job, on_success=self._show_translation,
                      guard=project.draft)

    def _show_translation(self, payload) -> None:
        out_path, report_path, report = payload
        project = self.projects.current
        project.translation_rows = report.get('rows', [])
        self._fill_review_table()
        self._log(f'翻译：{report.get("translated", 0)} 条已译 / '
                  f'{report.get("skipped", 0)} 条跳过；报告 {os.path.basename(report_path)}')
        project.stage['翻译'] = 'done'

    def _fill_review_table(self) -> None:
        if not hasattr(self, 'review_table'):
            return
        rows = self.projects.current.translation_rows
        mode = self.row_filter.currentIndex() if hasattr(self, 'row_filter') else 0
        needle = self.row_search.text().strip() if hasattr(self, 'row_search') else ''
        shown = []
        for item in rows:
            status = item.get('status', '')
            name = item.get('name', '')
            if mode == 1 and status != 'translated':
                continue
            if mode == 2 and status == 'translated':
                continue
            if mode == 3 and '独立' not in name and '标题' not in name:
                continue
            if needle and needle not in (item.get('source', '') + item.get('target', '')):
                continue
            shown.append(item)
        self.review_table.setRowCount(len(shown))
        for i, item in enumerate(shown):
            status = '已译' if item.get('status') == 'translated' else '跳过'
            values = (str(item.get('line', '')), item.get('name', ''),
                      item.get('source', ''), item.get('target', ''), status)
            for col, value in enumerate(values):
                cell = QtWidgets.QTableWidgetItem(value)
                if col == 4 and status == '跳过':
                    cell.setForeground(QtGui.QColor('#e0af68'))
                self.review_table.setItem(i, col, cell)
        translated = sum(1 for r in rows if r.get('status') == 'translated')
        self.review_stats.setText(
            f'共 {len(rows)} 行 · 已译 {translated} · 跳过 {len(rows) - translated}'
            f' · 当前显示 {len(shown)} 行')

    # -------------------------------------------------------------- style
    def start_style(self) -> None:
        project = self.projects.current
        source = project.draft if os.path.isfile(project.draft) else project.master
        if not project.boxes_path or not os.path.isfile(source):
            QtWidgets.QMessageBox.warning(self, '缺少输入', '需要中文草稿母版 + OCR boxes JSON。')
            return

        def job(progress, cancel):
            if cancel():
                raise CancelledError()
            from style_match import StyleMatcher
            with open(project.boxes_path, 'r', encoding='utf-8') as handle:
                boxes = json.load(handle)
            with open(source, 'r', encoding='utf-8-sig') as handle:
                master_text = handle.read().replace('\r\n', '\n')
            matcher = StyleMatcher(os.path.join(resource_root(), 'fonts'),
                                   os.path.join(resource_root(), 'config', 'font_library.json'),
                                   height_ratio=1.5)
            progress(0.2, '正在比对字形掩膜…')
            report = matcher.match(master_text, boxes, video_path=project.video)
            styled = matcher.apply(master_text, report)
            write_atomic(project.styled, styled)
            write_atomic(project.style_report_path,
                         json.dumps(report, ensure_ascii=False, indent=2))
            return report

        self.run_step('样式匹配', job, on_success=self._show_style, guard=project.styled)

    def _show_style(self, report: dict) -> None:
        self.projects.current.style_report = report
        overall = report.get('overall', {})
        winner = overall.get('winner', {})
        lines = [f'最佳字体：{winner.get("font_name", "—")}',
                 f'最佳评分：{winner.get("score", "—")}',
                 f'字号中位：{overall.get("median_proposed_font_size", "—")}']
        for name, score in (overall.get('candidate_average_scores') or {}).items():
            lines.append(f'候选 {name}: {score}')
        for item in (report.get('limitations') or [])[:3]:
            lines.append('限制：' + str(item))
        self.style_result.setPlainText('\n'.join(lines))

    # ------------------------------------------------------------- export
    def _embed_source_path(self) -> str:
        project = self.projects.current
        for path in (project.styled, project.draft, project.master):
            if path and os.path.isfile(path) and '.master.ass' in path:
                return path
        return ''

    def start_embed(self) -> None:
        source = self._embed_source_path()
        if not source or '.master' not in source:
            QtWidgets.QMessageBox.warning(
                self, '输入无效', '后嵌入只接受 .master.ass 单层母版；成品文件再跑会重复叠加。')
            return
        target = source.replace('.master.ass', '.ass')

        def job(_progress, cancel):
            if cancel():
                raise CancelledError()
            with open(source, 'r', encoding='utf-8-sig') as handle:
                text = handle.read().replace('\r\n', '\n')
            before = sum(1 for line in text.splitlines() if line.startswith('Dialogue:'))
            out = embed_outline(text)
            after = sum(1 for line in out.splitlines() if line.startswith('Dialogue:'))
            if after == before:
                return before, after, False
            write_atomic(target, out)
            return before, after, True

        self.run_step('后嵌入', job, on_success=self._show_embed, guard=target)

    def _show_embed(self, payload) -> None:
        before, after, written = payload
        if written:
            self.embed_result.setText(f'{before} 行 → {after} 行（新增 {after - before} 层边框）；成品已写出。')
            self.embed_result.setStyleSheet('color:#9ece6a;')
        else:
            self.embed_result.setText('未新增边框行：样式名不符合 <样式名>#<组>#<层数> 规范，或该文件已是成品。')
            self.embed_result.setStyleSheet('color:#e0af68;')

    def start_burn(self) -> None:
        project = self.projects.current
        final_ass = project.final_ass if os.path.isfile(project.final_ass) else ''
        if not final_ass:
            final_ass = project.output if os.path.isfile(project.output) else ''
        if not final_ass:
            QtWidgets.QMessageBox.warning(self, '缺少成品', '请先完成后嵌入生成成品 ASS。')
            return
        if not os.path.isfile(project.video):
            QtWidgets.QMessageBox.warning(self, '缺少视频', '请先选择视频。')
            return
        duration = self.burn_seconds.value() if self.burn_check.isChecked() else None
        out = project.preview

        def job(progress, cancel):
            from burner import burn_preview
            return burn_preview(video=project.video, ass=final_ass, out=out,
                                fonts_dir=os.path.join(resource_root(), 'fonts'),
                                duration=duration, progress=progress, cancel=cancel)

        self.run_step('烧录预览', job, on_success=self._show_burn, guard=out)

    def _show_burn(self, payload: dict) -> None:
        self.burn_hint.setText(
            f'完成：{fmt_size(payload["size"])} · {payload["elapsed"]}s · {payload["out"]}')

    # ----------------------------------------------------------- pipeline
    def start_pipeline(self) -> None:
        if not os.path.isfile(self.projects.current.video):
            QtWidgets.QMessageBox.warning(self, '未选片', '请先在「选片」里选择视频。')
            self.goto_step(0)
            return
        answer = QtWidgets.QMessageBox.question(
            self, '一键全流程',
            '将串行执行：打轴 → 翻译 → （暂停等待人工复核）→ 后嵌入 → 烧录。\n'
            '翻译默认使用免费服务；只有显式选择 DeepSeek 才会产生费用。继续？')
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        self._pipeline = [
            ('打轴', self._pipeline_axis),
            ('翻译', self._pipeline_translate),
            ('后嵌入', self._pipeline_embed),
            ('烧录预览', self._pipeline_burn),
        ]
        self._pipeline_active = True
        self._pause_after_translate = True
        self.continue_button.setVisible(False)
        self._advance_pipeline()

    def _pipeline_axis(self, progress, cancel):
        options = self._build_options()
        project = self.projects.current
        result = run_one(project.video, options.to_namespace(),
                         progress_callback=progress, cancel_callback=cancel)
        self._show_axis_result(result)
        return result

    def _pipeline_translate(self, progress, cancel):
        return self._translate_job(progress, cancel)

    def _pipeline_embed(self, progress, cancel):
        source = self._embed_source_path()
        with open(source, 'r', encoding='utf-8-sig') as handle:
            text = handle.read().replace('\r\n', '\n')
        out = embed_outline(text)
        write_atomic(source.replace('.master.ass', '.ass'), out)
        return out

    def _pipeline_burn(self, progress, cancel):
        from burner import burn_preview
        project = self.projects.current
        final_ass = project.final_ass if os.path.isfile(project.final_ass) else project.output
        return burn_preview(video=project.video, ass=final_ass, out=project.preview,
                            fonts_dir=os.path.join(resource_root(), 'fonts'),
                            duration=15, progress=progress, cancel=cancel)

    def _translate_job(self, progress, cancel):
        # start_translate 里的闭包逻辑复用：这里直接构造同样的 job
        project = self.projects.current
        from translation_layer import (DEFAULT_GLOSSARY, MasterTranslator,
                                       build_backend)
        provider = self.provider_combo.currentData()
        overrides = {}
        if provider == 'deepseek':
            overrides = {
                'model': os.environ.get('DEEPSEEK_MODEL', self.model_combo.currentData()),
                'effort': self.effort_combo.currentData()}
        backend, _info = build_backend(provider, timeout=120, **overrides)
        layer = MasterTranslator(backend, glossary=dict(DEFAULT_GLOSSARY),
                                 max_chars=self.max_chars.value(),
                                 include_extras=self.translate_extras.isChecked())
        out_path, report_path, report = layer.run(project.master)
        self._show_translation((out_path, report_path, report))
        return report

    def _advance_pipeline(self) -> None:
        if not self._pipeline:
            self._pipeline_active = False
            self.continue_button.setVisible(False)
            self._log('流水线全部完成。')
            return
        name, job = self._pipeline.pop(0)
        self._log('流水线下一步：' + name)
        self.run_step(name, job)

    def _continue_pipeline(self) -> None:
        self.continue_button.setVisible(False)
        self._advance_pipeline()

    # ------------------------------------------------------------ settings
    def open_settings(self) -> None:
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle('设置')
        dialog.resize(560, 480)
        layout = QtWidgets.QVBoxLayout(dialog)

        tabs = QtWidgets.QTabWidget()
        # 翻译：默认免费链，Key 按服务隔离，互不串用
        page = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(page)
        settings_provider = QtWidgets.QComboBox()
        for text, value in (
                ('auto · 优先智谱免费，缺 Key 自动零 Key 谷歌（默认）', 'auto'),
                ('智谱 GLM-4-Flash · 永久免费 · 需免费 Key', 'zhipu'),
                ('谷歌翻译 · 零 Key 机器直译（应急档）', 'google'),
                ('DeepSeek · 付费高质量档', 'deepseek')):
            settings_provider.addItem(text, value)
        settings_provider.setCurrentIndex(max(0, settings_provider.findData(
            os.environ.get('TRANSLATION_PROVIDER', 'auto').strip().lower())))
        zhipu_key = QtWidgets.QLineEdit()
        zhipu_key.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        zhipu_key.setPlaceholderText('open.bigmodel.cn 免费领取；保存时自动加双引号')
        deepseek_key = QtWidgets.QLineEdit()
        deepseek_key.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        deepseek_key.setPlaceholderText('付费档专用；保存时自动加双引号')
        base_edit = QtWidgets.QLineEdit(os.environ.get('TRANSLATION_BASE_URL', ''))
        base_edit.setPlaceholderText('留空用预设；谷歌档可填自建兼容端点')
        model_edit = QtWidgets.QLineEdit(os.environ.get('TRANSLATION_MODEL', ''))
        model_edit.setPlaceholderText('留空用预设；DeepSeek 档另读 DEEPSEEK_MODEL')
        effort_edit = QtWidgets.QLineEdit(os.environ.get('TRANSLATION_EFFORT', ''))
        effort_edit.setPlaceholderText('none / low / high / max，留空用默认 low')
        form.addRow('翻译服务', settings_provider)
        form.addRow('智谱免费 Key', zhipu_key)
        form.addRow('DeepSeek Key', deepseek_key)
        form.addRow('Base URL（可选）', base_edit)
        form.addRow('模型（可选）', model_edit)
        form.addRow('思考档位（仅 DeepSeek）', effort_edit)
        form.addRow(label('Key 只写入 %APPDATA%\\AutoSubtitle\\.env，不进日志、不进产物、'
                         '不进错误消息；保存会保留文件里其它配置行。'
                         '零 Key 谷歌档无需任何 Key。', 'Hint'))
        tabs.addTab(page, '翻译')

        # 预设
        preset_page = QtWidgets.QWidget()
        preset_layout = QtWidgets.QVBoxLayout(preset_page)
        preset_list = QtWidgets.QListWidget()
        preset_list.addItems(['竖屏短片（已验证）  [内置只读]', '纯打轴（最快）  [内置只读]'])
        for name in self._load_presets().keys():
            preset_list.addItem(name)
        preset_layout.addWidget(preset_list)
        preset_buttons = QtWidgets.QHBoxLayout()
        save_btn = QtWidgets.QPushButton('保存当前参数为预设')
        load_btn = QtWidgets.QPushButton('载入选中预设')
        preset_buttons.addWidget(save_btn)
        preset_buttons.addWidget(load_btn)
        preset_layout.addLayout(preset_buttons)
        tabs.addTab(preset_page, '参数预设')

        # 样式表编辑器（决策 3：只恢复这一项）
        style_page = QtWidgets.QWidget()
        style_layout = QtWidgets.QVBoxLayout(style_page)
        warning = label('⚠ 改动会影响所有后续产物，且与默认路径逐字节基线不一致。'
                        '保存前会自动生成带时间戳的备份。', 'Hint')
        warning.setStyleSheet('color:#e0af68;')
        style_layout.addWidget(warning)
        style_editor = QtWidgets.QPlainTextEdit()
        style_path = os.path.join(resource_root(), 'config', 'parako_vertical.txt')
        if os.path.isfile(style_path):
            with open(style_path, 'r', encoding='utf-8-sig') as handle:
                style_editor.setPlainText(handle.read())
        style_layout.addWidget(style_editor, 1)
        save_style = QtWidgets.QPushButton('保存（先备份）')
        style_layout.addWidget(hrow(save_style, None))
        tabs.addTab(style_page, '样式表')

        # 环境
        env_page = QtWidgets.QWidget()
        env_layout = QtWidgets.QVBoxLayout(env_page)
        env_text = QtWidgets.QPlainTextEdit()
        env_text.setReadOnly(True)
        env_text.setPlainText('\n'.join(
            f'{k}: {v["detail"]}' + (f'  → {v["hint"]}' if v.get('hint') else '')
            for k, v in self.env.items()))
        env_layout.addWidget(env_text)
        tabs.addTab(env_page, '环境自检')

        layout.addWidget(tabs)
        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok |
            QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        def save_env():
            # 只重写本对话框管理的键，保留用户手写的其它行（含 DEEPSEEK_* 高级配置）。
            env_path = os.path.join(user_root(), '.env')
            managed = {'TRANSLATION_PROVIDER', 'ZHIPU_API_KEY', 'DEEPSEEK_API_KEY',
                       'TRANSLATION_BASE_URL', 'TRANSLATION_MODEL', 'TRANSLATION_EFFORT'}
            kept = []
            if os.path.isfile(env_path):
                with open(env_path, 'r', encoding='utf-8-sig') as handle:
                    for line in handle:
                        raw = line.rstrip('\r\n')
                        if (not raw.strip() or raw.lstrip().startswith('#') or
                                '=' not in raw or
                                raw.split('=', 1)[0].strip() not in managed):
                            kept.append(raw)
            values = {'TRANSLATION_PROVIDER': settings_provider.currentData()}
            if zhipu_key.text().strip():
                values['ZHIPU_API_KEY'] = zhipu_key.text().strip()
            if deepseek_key.text().strip():
                values['DEEPSEEK_API_KEY'] = deepseek_key.text().strip()
            for name, widget in (('TRANSLATION_BASE_URL', base_edit),
                                 ('TRANSLATION_MODEL', model_edit),
                                 ('TRANSLATION_EFFORT', effort_edit)):
                if widget.text().strip():
                    values[name] = widget.text().strip()
            lines = kept + [
                f'{name}="{value}"' if name.endswith('_API_KEY') else f'{name}={value}'
                for name, value in values.items()]
            with open(env_path, 'w', encoding='utf-8') as handle:
                handle.write('\n'.join(lines) + '\n')
            for name in managed:
                os.environ.pop(name, None)
            for name, value in values.items():
                os.environ[name] = value
            self.provider_combo.setCurrentIndex(max(
                0, self.provider_combo.findData(values['TRANSLATION_PROVIDER'])))
            self.refresh_env()
            self._log('已保存翻译设置（Key 值不记入日志）。')

        def save_style_file():
            if not os.path.isfile(style_path):
                return
            backup = style_path + '.' + time.strftime('%Y%m%d_%H%M%S') + '.bak'
            shutil.copy2(style_path, backup)
            with open(style_path, 'w', encoding='utf-8') as handle:
                handle.write(style_editor.toPlainText())
            self._log('样式表已保存，备份：' + os.path.basename(backup) +
                      '；需重跑「后嵌入」才生效。')
            QtWidgets.QMessageBox.information(dialog, '已保存',
                                              '备份：' + os.path.basename(backup) +
                                              '\n改动需重跑后嵌入才会生效。')

        def save_preset():
            name, ok = QtWidgets.QInputDialog.getText(dialog, '预设名称', '给这套参数起个名字：')
            if not ok or not name.strip():
                return
            presets = self._load_presets()
            presets[name.strip()] = self._build_options().__dict__
            with open(self.preset_path, 'w', encoding='utf-8') as handle:
                json.dump(presets, handle, ensure_ascii=False, indent=2)
            preset_list.addItem(name.strip())

        def load_preset():
            item = preset_list.currentItem()
            if not item:
                return
            name = item.text().split('  [')[0].strip()
            presets = self._load_presets()
            if name == '竖屏短片（已验证）':
                options = self._build_options()
                options.ocr = options.review = options.extra_events = True
                options.ocr_zoom = False
                options.ocr_frames = None
                self._apply_options(options)
            elif name == '纯打轴（最快）':
                self._apply_options(RunOptions())
            elif name in presets:
                self._apply_options(RunOptions.from_dict(presets[name]))
            self._log('已载入预设：' + name)

        save_btn.clicked.connect(save_preset)
        load_btn.clicked.connect(load_preset)
        save_style.clicked.connect(save_style_file)
        save_env  # 绑定在 accept 时统一处理
        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            try:
                save_env()
            except OSError as exc:
                self._log('设置保存失败：' + str(exc))

    def _load_presets(self) -> dict:
        try:
            with open(self.preset_path, 'r', encoding='utf-8') as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return {}

    def _apply_options(self, options: RunOptions) -> None:
        idx = self.profile_combo.findData(options.profile)
        if idx >= 0:
            self.profile_combo.setCurrentIndex(idx)
        roi_index = 1 if options.roi_mode == 'dynamic' else 0
        self.roi_group.button(roi_index).setChecked(True)
        self.pts_check.setChecked(options.pts)
        self.debug_check.setChecked(options.debug_text)
        self.ocr_check.setChecked(options.ocr)
        self.review_check.setChecked(options.review)
        self.extra_check.setChecked(options.extra_events)
        self.zoom_check.setChecked(options.ocr_zoom)
        self.asr_check.setChecked(options.asr)
        if options.ocr_frames:
            self.ocr_frames.setValue(options.ocr_frames)

    def _font_license_dialog(self) -> None:
        lines = [f'{e.get("font_name", e.get("file"))}  ·  {e.get("license", "")}\n'
                 f'  许可：{e.get("license_url", "")}\n'
                 f'  来源：{e.get("official_source", "")}'
                 for e in font_manifest()]
        QtWidgets.QMessageBox.information(self, '字体许可（OFL-1.1）',
                                          '\n\n'.join(lines) or '字体清单不可读')

    # --------------------------------------------------------------- state
    def _on_profile_changed(self) -> None:
        is_flag = self.profile_combo.currentData() == 'flag'
        self.op_combo.setEnabled(is_flag)
        if not is_flag:
            self.op_combo.setCurrentIndex(0)
        self.projects.current.profile = self.profile_combo.currentData() or ''
        self._save_state()

    def _on_ocr_toggled(self, enabled: bool) -> None:
        for widget in (self.review_check, self.extra_check, self.zoom_check, self.ocr_frames):
            widget.setEnabled(enabled)
            if not enabled and isinstance(widget, QtWidgets.QCheckBox):
                widget.setChecked(False)
        if enabled:
            self.review_check.setChecked(True)
            self.extra_check.setChecked(True)
        self._on_c5_toggled(self.extra_check.isChecked() and enabled)

    def _on_zoom_toggled(self, enabled: bool) -> None:
        if enabled and self.extra_check.isChecked():
            QtWidgets.QMessageBox.information(
                self, '参数冲突提醒（运行时仍会再确认一次）',
                '放大只裁字幕带，标题 / 标签会被裁掉，独立事件本片实测 11 → 2 行。')

    def _on_c5_toggled(self, enabled: bool) -> None:
        """规格 0.1 决策 2：E6 默认开，C5 关闭时自动禁用并置关。"""
        active = enabled and self.ocr_check.isChecked()
        self.translate_extras.setEnabled(active)
        if not active:
            self.translate_extras.setChecked(False)
        else:
            self.translate_extras.setChecked(True)
        self._update_translate_button()

    def _update_nav_badges(self) -> None:
        project = self.projects.current
        for i, name in enumerate(STEPS):
            state = project.stage.get(name, 'pending')
            mark = '✓  ' if state == 'done' else ('●  ' if state == 'stale' else '   ')
            self.nav_buttons[i].setText(f'{mark}{i + 1}   {name}')

    def _load_state(self) -> None:
        self._last_dir = ''
        try:
            with open(self.state_path, 'r', encoding='utf-8') as handle:
                state = json.load(handle)
            self._last_dir = state.get('last_dir', '')
            width, height = state.get('size', [1420, 900])
            self.resize(width, height)
            profile = state.get('profile')
            if profile:
                idx = self.profile_combo.findData(profile)
                if idx >= 0:
                    self.profile_combo.setCurrentIndex(idx)
        except (OSError, ValueError):
            pass
        self._on_profile_changed()

    def _save_state(self) -> None:
        try:
            with open(self.state_path, 'w', encoding='utf-8') as handle:
                json.dump({'last_dir': getattr(self, '_last_dir', ''),
                           'profile': self.profile_combo.currentData(),
                           'size': [self.width(), self.height()]},
                          handle, ensure_ascii=False, indent=2)
        except OSError:
            pass

    # ---------------------------------------------------------------- demo
    def _apply_demo(self) -> None:
        """只读载入样片数据，方便预览界面；不写任何工程产物。"""
        workspace = os.path.join(os.path.expanduser('~'), 'Desktop', 'AutoSubtitle')
        demo_video = os.path.join(workspace, '紙を最後に破った人が負け #パラ高.mp4')
        if not os.path.isfile(demo_video):
            candidates = [p for p in (os.path.join(workspace, f) for f in os.listdir(workspace))
                          if os.path.splitext(p)[1].lower() in VIDEO_EXT] if os.path.isdir(workspace) else []
            demo_video = candidates[0] if candidates else ''
        project = self.projects.current
        project.video = demo_video
        project.output = os.path.splitext(demo_video)[0] + '.ass' if demo_video else ''
        self.video_edit.setText(demo_video)
        self.project_title.setText('项目：' + (os.path.basename(demo_video) if demo_video else '样片预览'))
        self.output_label.setText(project.output or '（未选择视频）')
        if demo_video:
            frames, fps, w, h = 732, 24.0, 1080, 1920
            self.meta_label.setText(f'{w}×{h}   ·   {fps:.3f} fps   ·   {frames} 帧   ·   30.5 秒')

        report_path = os.path.join(workspace, 'M4_翻译复核报告.json')
        if os.path.isfile(report_path):
            try:
                with open(report_path, 'r', encoding='utf-8') as handle:
                    report = json.load(handle)
                project.translation_rows = report.get('rows', [])
            except (OSError, ValueError):
                pass
        self.axis_result.setPlainText(
            '732 帧 @ 24.000 fps  ·  1080×1920  ·  42.3s\n'
            '20 段 → 31 行（成品 62 行）\n逐段取色成功 20/20 段\n'
            'OCR：20/20 段识别，低置信 3 段，独立事件 11 行\n'
            '复核清单：…review.txt')
        self.embed_result.setText('31 行 → 62 行（新增 31 层边框）；成品已写出。')
        self.embed_result.setStyleSheet('color:#9ece6a;')
        self.style_result.setPlainText(
            '最佳字体：Source Han Sans CN Heavy\n最佳评分：0.324493\n字号中位：60\n'
            '候选 Resource Han Rounded CN: 0.41\n候选 Source Han Sans CN: 0.38\n'
            '限制：评分是近似，不证明原字体')
        self.reuse_hint.setText('检测到同配置完整产物，点击不会发起网络请求；要重新生成请点「强制重翻」。')
        self._fill_review_table()
        self.goto_step(3)


def load_cjk_font(app: QtWidgets.QApplication) -> str:
    """offscreen 平台不加载系统字体，中文会变成方块；挂一份项目自带字体。"""
    for name in ('SourceHanSansCN.otf', 'ResourceHanRoundedCN.ttf',
                 'SourceHanSansCN-Heavy.otf'):
        path = os.path.join(resource_root(), 'fonts', name)
        if not os.path.isfile(path):
            continue
        font_id = QtGui.QFontDatabase.addApplicationFont(path)
        if font_id < 0:
            continue
        families = QtGui.QFontDatabase.applicationFontFamilies(font_id)
        if families:
            family = families[0]
            app.setFont(QtGui.QFont(family, 10))
            return family
    return ''


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='AutoSubtitle GUI v2')
    parser.add_argument('--demo', action='store_true', help='只读载入样片数据，便于预览界面')
    parser.add_argument('--screenshot', help='离屏把主窗口保存为 PNG 后退出')
    parser.add_argument('--shots-dir', help='离屏导出六步界面截图到该目录后退出')
    args = parser.parse_args(argv)

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    app.setStyle('Fusion')
    stylesheet = QSS
    if os.environ.get('QT_QPA_PLATFORM') == 'offscreen' or args.screenshot or args.shots_dir:
        family = load_cjk_font(app)
        if family:
            stylesheet = stylesheet.replace(
                '"Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif',
                f'"{family}", "Microsoft YaHei UI", sans-serif')
    app.setStyleSheet(stylesheet)
    window = MainWindow(demo=args.demo)
    window.show()
    app.processEvents()

    if args.shots_dir:
        os.makedirs(args.shots_dir, exist_ok=True)
        for index, name in enumerate(STEPS):
            window.goto_step(index)
            app.processEvents()
            path = os.path.join(args.shots_dir, f'GUI_{index + 1}_{name}.png')
            window.grab().save(path)
            print(path)
        return 0
    if args.screenshot:
        os.makedirs(os.path.dirname(os.path.abspath(args.screenshot)), exist_ok=True)
        window.grab().save(args.screenshot)
        print(args.screenshot)
        return 0
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
