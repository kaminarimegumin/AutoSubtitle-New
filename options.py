# -*- coding: utf-8 -*-
"""统一构造 cli.run_one 所需的 args（规格书 6.1 / 后端缺口 8.4）。

`run_one()` 直接读固定的 19 个属性，缺一个就 AttributeError。所有前端
（GUI、批处理脚本）都应通过 RunOptions.to_namespace() 构造，别各写一份。
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass


REQUIRED_FIELDS = (
    'profile', 'profile_file', 'output', 'batch', 'op', 'method', 'roi_mode',
    'ocr', 'review', 'extra_events', 'ocr_zoom', 'ocr_frames', 'asr', 'pts',
    'debug_text', 'dry_run', 'features', 'features_dir', 'quiet',
)


@dataclass
class RunOptions:
    # GUI 默认 parako_vertical 是有意与 CLI 默认 flag 不同（规格 0.1）。
    profile: str = 'parako_vertical'
    profile_file: str | None = None
    output: str = ''
    batch: str | None = None
    op: int | None = None
    method: str | None = None
    roi_mode: str | None = None          # None = 跟随 profile（默认 fixed）
    ocr: bool = False
    review: bool = False
    extra_events: bool = False
    ocr_zoom: bool = False
    ocr_frames: int | None = None        # None = 跟随 profile 的 2，不等于写死 2
    asr: bool = False
    pts: bool = False
    debug_text: bool = False
    dry_run: bool = False
    features: str | None = None
    features_dir: str | None = None
    quiet: bool = True                  # GUI 恒 True，进度走回调

    def validate(self) -> None:
        if self.ocr_zoom and self.extra_events:
            # 只警告，不静默改参数；UI 负责弹冲突对话框。
            pass
        if self.ocr_frames is not None and not 1 <= self.ocr_frames <= 7:
            raise ValueError('每段代表帧数必须在 1–7 之间')
        if self.method not in (None, 'hybrid', 'presence', 'phash'):
            raise ValueError('method 必须是 hybrid / presence / phash')
        if self.roi_mode not in (None, 'fixed', 'dynamic'):
            raise ValueError('roi_mode 必须是 fixed / dynamic')
        if self.ocr and not self.profile:
            raise ValueError('未选择视频类型')

    def to_namespace(self) -> argparse.Namespace:
        self.validate()
        data = asdict(self)
        missing = [k for k in REQUIRED_FIELDS if k not in data]
        if missing:
            raise AssertionError(f'RunOptions 缺字段: {missing}')
        return argparse.Namespace(**data)

    @classmethod
    def from_dict(cls, data: dict) -> 'RunOptions':
        valid = {k: v for k, v in data.items() if k in REQUIRED_FIELDS}
        return cls(**valid)
