# -*- coding: utf-8 -*-
"""新版 Qt GUI：在 QThread 工作线程中运行 cli.run_one，控件只由主线程更新。"""
from __future__ import annotations

import argparse
import os
import sys
import threading

from PyQt6 import QtCore, QtWidgets

from cli import run_one
from engine import CancelledError, list_profiles, load_profile


class EngineWorker(QtCore.QObject):
    progress = QtCore.pyqtSignal(float, str)
    succeeded = QtCore.pyqtSignal(dict)
    cancelled = QtCore.pyqtSignal()
    failed = QtCore.pyqtSignal(str)
    done = QtCore.pyqtSignal()

    def __init__(self, video, args, cancel_event):
        super().__init__()
        self.video = video
        self.args = args
        self.cancel_event = cancel_event

    @QtCore.pyqtSlot()
    def run(self):
        try:
            result = run_one(
                self.video, self.args,
                progress_callback=lambda value, text: self.progress.emit(value, text),
                cancel_callback=self.cancel_event.is_set)
            self.succeeded.emit(result)
        except CancelledError:
            self.cancelled.emit()
        except Exception as exc:
            # GUI 只显示可操作错误；详细 traceback 仍可由开发环境 stderr 诊断。
            self.failed.emit(str(exc) or exc.__class__.__name__)
        finally:
            self.done.emit()


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('AutoSubtitle 自动打轴机')
        self.resize(720, 560)
        self.thread = None
        self.worker = None
        self.cancel_event = threading.Event()
        self._close_after_done = False

        central = QtWidgets.QWidget(self)
        self.setCentralWidget(central)
        layout = QtWidgets.QVBoxLayout(central)
        form = QtWidgets.QFormLayout()
        layout.addLayout(form)

        self.input_edit = QtWidgets.QLineEdit()
        self.output_edit = QtWidgets.QLineEdit()
        form.addRow('输入视频', self._path_row(self.input_edit, self._browse_input))
        form.addRow('输出 ASS', self._path_row(self.output_edit, self._browse_output))

        self.profile_combo = QtWidgets.QComboBox()
        for key in list_profiles():
            self.profile_combo.addItem(
                f'{key} — {load_profile(key).get("display_name", key)}', key)
        self.profile_combo.setCurrentIndex(max(0, self.profile_combo.findData('parako_vertical')))
        form.addRow('视频类型', self.profile_combo)

        self.op_combo = QtWidgets.QComboBox()
        self.op_combo.addItem('自动识别（仅含 OP 配置的类型）', None)
        for index, name in enumerate(['远古 OP', '旧 OP', '新 OP-长', '新 OP-短']):
            self.op_combo.addItem(name, index)
        form.addRow('OP 类型', self.op_combo)
        self.profile_combo.currentIndexChanged.connect(self._update_op_state)
        self._update_op_state()

        advanced = QtWidgets.QGroupBox('可选功能（默认均不改变既有打轴口径）')
        grid = QtWidgets.QGridLayout(advanced)
        self.dynamic_check = QtWidgets.QCheckBox('动态字幕带 ROI')
        self.ocr_check = QtWidgets.QCheckBox('OCR 日语文字层')
        self.review_check = QtWidgets.QCheckBox('OCR 复核清单')
        self.extra_check = QtWidgets.QCheckBox('独立标题/标签事件')
        self.zoom_check = QtWidgets.QCheckBox('OCR 字幕带 2× 放大')
        self.asr_check = QtWidgets.QCheckBox('whisper.cpp 声音校验')
        self.pts_check = QtWidgets.QCheckBox('使用 PTS（VFR）')
        self.debug_check = QtWidgets.QCheckBox('写入示范性字幕占位文本')
        for index, widget in enumerate([
                self.dynamic_check, self.ocr_check, self.review_check,
                self.extra_check, self.zoom_check, self.asr_check,
                self.pts_check, self.debug_check]):
            grid.addWidget(widget, index // 2, index % 2)
        layout.addWidget(advanced)
        self.review_check.setEnabled(False)
        self.extra_check.setEnabled(False)
        self.zoom_check.setEnabled(False)
        self.ocr_check.toggled.connect(self._update_ocr_state)

        self.progress_bar = QtWidgets.QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        layout.addWidget(self.progress_bar)
        self.status_label = QtWidgets.QLabel('请选择视频；默认输出到视频同目录。')
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch(1)
        self.start_button = QtWidgets.QPushButton('开始打轴')
        self.cancel_button = QtWidgets.QPushButton('取消')
        self.cancel_button.setEnabled(False)
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)
        self.start_button.clicked.connect(self.start)
        self.cancel_button.clicked.connect(self.cancel)
        self.input_edit.editingFinished.connect(self._fill_default_output)

    @staticmethod
    def _path_row(edit, callback):
        box = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        button = QtWidgets.QPushButton('浏览…')
        button.clicked.connect(callback)
        row.addWidget(edit, 1)
        row.addWidget(button)
        return box

    def _browse_input(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, '选择视频', '', '视频文件 (*.mp4 *.mkv *.webm *.mov *.flv *.m4v *.avi)')
        if path:
            self.input_edit.setText(path)
            self._fill_default_output()

    def _browse_output(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, '输出 ASS', self.output_edit.text(), 'ASS 字幕 (*.ass)')
        if path:
            self.output_edit.setText(path if path.lower().endswith('.ass') else path + '.ass')

    def _fill_default_output(self):
        if self.input_edit.text().strip() and not self.output_edit.text().strip():
            self.output_edit.setText(os.path.splitext(self.input_edit.text().strip())[0] + '.ass')

    def _update_op_state(self):
        self.op_combo.setEnabled(self.profile_combo.currentData() == 'flag')

    def _update_ocr_state(self, enabled):
        for widget in (self.review_check, self.extra_check, self.zoom_check):
            widget.setEnabled(enabled)
            if not enabled:
                widget.setChecked(False)

    def build_args(self):
        return argparse.Namespace(
            profile=self.profile_combo.currentData(), profile_file=None,
            output=self.output_edit.text().strip(), batch=None,
            op=(self.op_combo.currentData()
                if self.profile_combo.currentData() == 'flag' else None),
            method=None, roi_mode='dynamic' if self.dynamic_check.isChecked() else None,
            ocr=self.ocr_check.isChecked(), review=self.review_check.isChecked(),
            extra_events=self.extra_check.isChecked(), ocr_zoom=self.zoom_check.isChecked(),
            ocr_frames=None, asr=self.asr_check.isChecked(), pts=self.pts_check.isChecked(),
            debug_text=self.debug_check.isChecked(), dry_run=False,
            features=None, features_dir=None, quiet=True)

    def _set_running(self, running):
        self.start_button.setEnabled(not running)
        self.cancel_button.setEnabled(running)
        self.centralWidget().setEnabled(True)
        for widget in (self.input_edit, self.output_edit, self.profile_combo,
                       self.op_combo, self.dynamic_check, self.ocr_check,
                       self.asr_check, self.pts_check, self.debug_check):
            widget.setEnabled(not running)
        if not running:
            self._update_op_state()
            self._update_ocr_state(self.ocr_check.isChecked())

    def start(self):
        if self.thread is not None:
            return
        video = self.input_edit.text().strip()
        output = self.output_edit.text().strip()
        if not os.path.isfile(video):
            QtWidgets.QMessageBox.warning(self, '输入无效', '请选择存在的视频文件。')
            return
        if not output:
            output = os.path.splitext(video)[0] + '.ass'
            self.output_edit.setText(output)
        if not output.lower().endswith('.ass'):
            QtWidgets.QMessageBox.warning(self, '输出无效', '输出文件必须使用 .ass 扩展名。')
            return
        if os.path.exists(output) and QtWidgets.QMessageBox.question(
                self, '确认覆盖', f'输出已存在，是否覆盖？\n{output}') != QtWidgets.QMessageBox.StandardButton.Yes:
            return

        self.cancel_event = threading.Event()
        self._close_after_done = False
        self.progress_bar.setValue(0)
        self.status_label.setText('正在启动…')
        self._set_running(True)
        self.thread = QtCore.QThread(self)
        self.worker = EngineWorker(video, self.build_args(), self.cancel_event)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.progress.connect(self._on_progress)
        self.worker.succeeded.connect(self._on_success)
        self.worker.cancelled.connect(self._on_cancelled)
        self.worker.failed.connect(self._on_failed)
        self.worker.done.connect(self.thread.quit)
        self.thread.finished.connect(self._on_thread_finished)
        self.thread.start()

    def cancel(self):
        if self.thread is not None:
            self.cancel_event.set()
            self.cancel_button.setEnabled(False)
            self.status_label.setText('正在取消，请稍候…')

    def _on_progress(self, value, text):
        self.progress_bar.setValue(max(0, min(100, int(round(value * 100)))))
        self.status_label.setText(text)

    def _on_success(self, result):
        self.progress_bar.setValue(100)
        self.status_label.setText(
            f'完成：{result["segments"]} 段 → {result["events"]} 行；输出 {result["output"]}')

    def _on_cancelled(self):
        self.status_label.setText('已取消；未提交新的半成品 ASS。')

    def _on_failed(self, message):
        self.status_label.setText('处理失败：' + message)
        QtWidgets.QMessageBox.critical(self, '处理失败', message)

    def _on_thread_finished(self):
        if self.worker is not None:
            self.worker.deleteLater()
        if self.thread is not None:
            self.thread.deleteLater()
        self.worker = None
        self.thread = None
        self._set_running(False)
        if self._close_after_done:
            self.close()

    def closeEvent(self, event):
        if self.thread is not None:
            answer = QtWidgets.QMessageBox.question(
                self, '任务仍在运行', '是否取消当前任务，完成后关闭窗口？')
            if answer == QtWidgets.QMessageBox.StandardButton.Yes:
                self._close_after_done = True
                self.cancel()
            event.ignore()
            return
        event.accept()


def run_gui():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    window = MainWindow()
    window.show()
    return app.exec()
