# -*- coding: utf-8 -*-
"""GUI worker / CLI 回调 / 取消边界的离屏测试，不打开可见窗口、不跑真实视频。"""
import argparse
import os
import tempfile
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import cli
import gui_app
from dynamic_roi import estimate_offsets
from engine import CancelledError


def _args():
    return argparse.Namespace(
        profile='flag', profile_file=None, output='out.ass', batch=None, op=None,
        method=None, roi_mode=None, ocr=False, review=False, extra_events=False,
        ocr_zoom=False, ocr_frames=None, asr=False, pts=False, debug_text=False,
        dry_run=False, features=None, features_dir=None, quiet=True)


def run(check):
    print('[20] GUI / CLI 收尾：工作线程、回调、取消与批量输出')
    app = gui_app.QtWidgets.QApplication.instance() or gui_app.QtWidgets.QApplication([])
    window = gui_app.MainWindow()
    keys = [window.profile_combo.itemData(i) for i in range(window.profile_combo.count())]
    check(len(keys) == 7 and 'parako_vertical' in keys and
          window.profile_combo.currentData() == 'parako_vertical',
          'GUI 枚举七种 profile 并默认选择竖屏超能力高校')
    window.dynamic_check.setChecked(True)
    window.ocr_check.setChecked(True)
    window.review_check.setChecked(True)
    window.extra_check.setChecked(True)
    window.zoom_check.setChecked(True)
    window.asr_check.setChecked(True)
    window.pts_check.setChecked(True)
    window.debug_check.setChecked(True)
    args = window.build_args()
    check(args.profile == 'parako_vertical' and args.roi_mode == 'dynamic' and
          args.ocr and args.review and args.extra_events and args.ocr_zoom and
          args.asr and args.pts and args.debug_text and args.quiet,
          'GUI 选项完整映射到既有 CLI 参数且默认不打断输出')
    window.ocr_check.setChecked(False)
    check(not window.review_check.isChecked() and not window.extra_check.isChecked() and
          not window.zoom_check.isChecked() and not window.review_check.isEnabled(),
          '关闭 OCR 会清理并禁用其从属开关')
    window.close()

    progress, succeeded, cancelled, failed, done = [], [], [], [], []
    worker = gui_app.EngineWorker('video.mp4', _args(), __import__('threading').Event())
    worker.progress.connect(lambda value, text: progress.append((value, text)))
    worker.succeeded.connect(succeeded.append)
    worker.cancelled.connect(lambda: cancelled.append(True))
    worker.failed.connect(failed.append)
    worker.done.connect(lambda: done.append(True))

    def fake_success(_video, _args, *, progress_callback, cancel_callback):
        progress_callback(0.5, 'half')
        assert not cancel_callback()
        return {'segments': 2, 'events': 2, 'output': 'out.ass'}

    with mock.patch.object(gui_app, 'run_one', fake_success):
        worker.run()
    check(progress == [(0.5, 'half')] and succeeded[0]['events'] == 2 and
          done == [True] and not failed and not cancelled,
          'GUI worker 成功路径回传进度/结果并始终发出完成信号')

    worker = gui_app.EngineWorker('video.mp4', _args(), __import__('threading').Event())
    worker.cancelled.connect(lambda: cancelled.append(True))
    worker.failed.connect(failed.append)
    with mock.patch.object(gui_app, 'run_one', side_effect=CancelledError('用户取消')):
        worker.run()
    check(cancelled == [True] and not failed,
          'GUI worker 将协作取消与真正错误分开处理')

    worker = gui_app.EngineWorker('video.mp4', _args(), __import__('threading').Event())
    worker.failed.connect(failed.append)
    with mock.patch.object(gui_app, 'run_one', side_effect=RuntimeError('可读错误')):
        worker.run()
    check(failed == ['可读错误'], 'GUI worker 把异常映射为可读错误而非静默退出')

    callback_progress = []
    fake_result = {'events': 1}

    def fake_autosub(_video, _output, _profile, **kwargs):
        kwargs['progress'](0.75, 'gui')
        assert kwargs['cancel']()
        return fake_result

    with mock.patch.object(cli, 'resolve', return_value=('out.ass', {}, None, None)), \
            mock.patch.object(cli, 'autosub', fake_autosub):
        result = cli.run_one('video.mp4', _args(),
                             progress_callback=lambda v, t: callback_progress.append((v, t)),
                             cancel_callback=lambda: True)
    check(result is fake_result and callback_progress == [(0.75, 'gui')],
          'CLI run_one 复用侧车逻辑并接受 GUI 进度/取消回调')

    with tempfile.TemporaryDirectory() as td:
        for name in ('a.mp4', 'b.mp4'):
            open(os.path.join(td, name), 'wb').close()
        seen = []

        def fake_batch(video, batch_args):
            seen.append((video, batch_args.output))
            return {}

        with mock.patch.object(cli, 'run_one', fake_batch), \
                mock.patch.object(cli, 'report', lambda *_args: None):
            code = cli.main(['--batch', td, '-o', 'must-not-reuse.ass', '--quiet'])
        check(code == 0 and len(seen) == 2 and all(output is None for _, output in seen),
              '批量模式真正忽略 -o，不再把多个视频写到同一路径')

    cap = mock.Mock()
    cap.isOpened.return_value = True
    try:
        with mock.patch('cv2.VideoCapture', return_value=cap):
            estimate_offsets('dummy.mp4', (100, 100, 3), 1, 30.0,
                             fixed_box=(0, 50, 100, 80), mask_fn=lambda frame: frame,
                             cancel=lambda: True)
        raise AssertionError('动态 ROI 取消应抛 CancelledError')
    except CancelledError:
        check(cap.release.called, '动态 ROI 取消立即终止并释放视频而不是继续写出')
