# -*- coding: utf-8 -*-
"""Single-pass video decoder with rolling ring buffer, flash detection, and BT.601->BT.709 calibration."""
from __future__ import annotations

import json
import subprocess
from collections import deque
from pathlib import Path
from typing import Iterator, Literal

import cv2
import numpy as np

from autosub.core.models import VideoMeta
from autosub.runtime_paths import resolve_binary

# Standard display-domain RGB conversion correction matrix (BT.601 limited -> BT.709 display approximation)
# Applied strictly when source stream metadata reports bt601/smpte170m/bt470bg.
_M_601_TO_709 = np.array([
    [1.0440, -0.0440, 0.0000],
    [-0.0720, 1.0720, 0.0000],
    [0.0110, -0.0110, 1.0000],
], dtype=np.float32)


def _parse_fps(rate_str: str | None) -> float:
    if not rate_str:
        return 24.0
    if "/" in rate_str:
        num, den = rate_str.split("/", 1)
        try:
            d = float(den)
            return float(num) / d if d > 0 else 24.0
        except ValueError:
            return 24.0
    try:
        return float(rate_str)
    except ValueError:
        return 24.0


def probe_video(path: str | Path) -> VideoMeta:
    p = Path(path)
    color_matrix: Literal["bt601", "bt709", "unknown"] = "unknown"
    width = height = total_frames = duration_ms = 0
    fps = 24.0
    try:
        r = subprocess.run(
            [
                resolve_binary("ffprobe"), "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height,r_frame_rate,nb_frames,duration,color_space",
                "-of", "json", str(p),
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
        if r.returncode == 0:
            st = json.loads(r.stdout).get("streams", [{}])[0]
            width = int(st.get("width") or 0)
            height = int(st.get("height") or 0)
            fps = _parse_fps(st.get("r_frame_rate"))
            total_frames = int(st.get("nb_frames") or 0)
            if st.get("duration"):
                duration_ms = int(round(float(st["duration"]) * 1000.0))
            cs = str(st.get("color_space") or "").lower()
            if "709" in cs:
                color_matrix = "bt709"
            elif any(k in cs for k in ("601", "170m", "470bg")):
                color_matrix = "bt601"
    except Exception:
        pass

    if width == 0 or height == 0 or duration_ms == 0:
        cap = cv2.VideoCapture(str(p))
        if cap.isOpened():
            width = width or int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            height = height or int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            fps = fps if fps > 0 else float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
            total_frames = total_frames or int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            if duration_ms == 0 and fps > 0 and total_frames > 0:
                duration_ms = int(round(total_frames * 1000.0 / fps))
            cap.release()
    if total_frames == 0 and duration_ms > 0 and fps > 0:
        total_frames = int(round(duration_ms * fps / 1000.0))

    return VideoMeta(
        path=str(p),
        width=width,
        height=height,
        fps=round(fps, 4),
        total_frames=total_frames,
        duration_ms=duration_ms,
        color_matrix=color_matrix,
    )


def is_flash_frame(
    bgr: np.ndarray,
    white_mean: float = 246.0,
    black_mean: float = 10.0,
    max_std: float = 6.0,
) -> Literal["none", "white", "black"]:
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
    mean = float(gray.mean())
    std = float(gray.std())
    if std < max_std:
        if mean > white_mean:
            return "white"
        if mean < black_mean:
            return "black"
    return "none"


def calibrate_bt601_to_bt709(bgr: np.ndarray, matrix: str) -> np.ndarray:
    if matrix != "bt601":
        return bgr
    rgb = bgr[:, :, ::-1].astype(np.float32)
    corrected = np.tensordot(rgb, _M_601_TO_709.T, axes=([2], [0]))
    return np.clip(corrected[:, :, ::-1], 0, 255).astype(np.uint8)


class FrameRingBuffer:
    """Bounded rolling cache avoiding 2nd-pass video seeks."""

    def __init__(self, capacity: int = 32):
        self.capacity = max(4, int(capacity))
        self._store: dict[int, np.ndarray] = {}
        self._order: deque[int] = deque()

    def put(self, frame_idx: int, frame: np.ndarray) -> None:
        if frame_idx in self._store:
            return
        self._store[frame_idx] = frame
        self._order.append(frame_idx)
        while len(self._order) > self.capacity:
            old = self._order.popleft()
            self._store.pop(old, None)

    def get(self, frame_idx: int) -> np.ndarray | None:
        return self._store.get(frame_idx)

    def clear(self) -> None:
        self._store.clear()
        self._order.clear()


class RawFrameWindow:
    """Rolling window storing lightweight grayscale copies of EVERY decoded frame (zero 2nd-pass seek)
    for exact 1-frame subtitle start/end boundary refinement."""

    def __init__(self, capacity: int = 24, thumb_w: int = 360, thumb_h: int = 640):
        self.capacity = max(8, int(capacity))
        self.thumb_w = thumb_w
        self.thumb_h = thumb_h
        self._store: dict[int, np.ndarray] = {}
        self._order: deque[int] = deque()

    def put_bgr(self, frame_idx: int, bgr: np.ndarray) -> None:
        if frame_idx in self._store:
            return
        h, w = bgr.shape[:2]
        tw, th = (self.thumb_w, self.thumb_h) if h >= w else (self.thumb_h, self.thumb_w)
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        small = cv2.resize(gray, (tw, th), interpolation=cv2.INTER_AREA)
        self._store[frame_idx] = small
        self._order.append(frame_idx)
        while len(self._order) > self.capacity:
            old = self._order.popleft()
            self._store.pop(old, None)

    def get(self, frame_idx: int) -> np.ndarray | None:
        return self._store.get(frame_idx)

    def crop_norm(self, frame_idx: int, norm_box: tuple[float, float, float, float]) -> np.ndarray | None:
        img = self._store.get(frame_idx)
        if img is None:
            return None
        ih, iw = img.shape[:2]
        x1 = max(0, int(round(norm_box[0] * iw)))
        y1 = max(0, int(round(norm_box[1] * ih)))
        x2 = min(iw, max(x1 + 4, int(round(norm_box[2] * iw))))
        y2 = min(ih, max(y1 + 4, int(round(norm_box[3] * ih))))
        return img[y1:y2, x1:x2]


def iter_video_frames(
    path: str | Path,
    target_fps: float = 5.0,
    ring_buffer: FrameRingBuffer | None = None,
    raw_window: RawFrameWindow | None = None,
    color_matrix: str = "unknown",
    white_mean: float = 246.0,
    black_mean: float = 10.0,
    max_std: float = 6.0,
) -> Iterator[tuple[int, int, np.ndarray, Literal["none", "white", "black"]]]:
    """Single-pass frame iterator yielding (frame_idx, ts_ms, bgr_display, flash_kind)."""
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise IOError(f"Cannot open video: {path}")
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
        if fps <= 0:
            fps = 24.0
        step = max(1, int(round(fps / max(0.25, target_fps))))
        fidx = 0
        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            if raw_window is not None:
                raw_window.put_bgr(fidx, frame)
            if fidx % step == 0:
                if color_matrix == "bt601":
                    frame = calibrate_bt601_to_bt709(frame, color_matrix)
                if ring_buffer is not None:
                    ring_buffer.put(fidx, frame)
                flash = is_flash_frame(frame, white_mean, black_mean, max_std)
                ts_ms = int(round(fidx * 1000.0 / fps))
                yield fidx, ts_ms, frame, flash
            fidx += 1
    finally:
        cap.release()
