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

# Exact linear correction matrix (BGR channel order):
# OpenCV's VideoCapture decodes BT.709 YCbCr streams using BT.601 equations.
# M_fix = M_yuv2rgb(BT.709) @ M_rgb2yuv(BT.601), converted to BGR order for cv2.transform.
_M_601_DECODED_TO_709_BGR = np.array([
    [1.041800, -0.027694, -0.014106],
    [0.058402, 0.845052, 0.096546],
    [-0.014051, -0.072349, 1.086400],
], dtype=np.float32)

# Process-level auto-probe cache: True when OpenCV decodes BT.709 streams with BT.601 equations.
_OPENCV_BT709_MISMATCH_CACHE: bool | None = None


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

    if color_matrix == "bt709" and width > 0 and height > 0 and _OPENCV_BT709_MISMATCH_CACHE is None:
        detect_opencv_bt709_mismatch(p, width, height, fps, color_matrix, total_frames=total_frames)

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


def decode_frame_ffmpeg_exact(
    path: str | Path,
    frame_idx: int,
    width: int,
    height: int,
    fps: float,
    timeout: int = 15,
) -> np.ndarray | None:
    """Decode one exact frame to uint8 BGR24 via ffmpeg (correct BT.709 colors, zero clipping)."""
    if width <= 0 or height <= 0 or fps <= 0 or frame_idx < 0:
        return None
    sec = max(0.0, float(frame_idx) / float(fps))
    pre = max(0.0, sec - 2.0)
    post = sec - pre
    cmd = [
        resolve_binary("ffmpeg"), "-v", "error",
        "-ss", f"{pre:.3f}",
        "-i", str(path),
        "-ss", f"{post:.4f}",
        "-frames:v", "1",
        "-f", "rawvideo",
        "-pix_fmt", "bgr24",
        "-",
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
        if r.returncode != 0:
            return None
        need = int(width) * int(height) * 3
        if len(r.stdout) < need:
            return None
        return np.frombuffer(r.stdout[:need], dtype=np.uint8).reshape((height, width, 3)).copy()
    except Exception:
        return None


def detect_opencv_bt709_mismatch(
    path: str | Path,
    width: int,
    height: int,
    fps: float,
    color_matrix: str,
    total_frames: int = 0,
) -> bool:
    """Probe once per process whether OpenCV decodes BT.709 streams with BT.601 equations."""
    global _OPENCV_BT709_MISMATCH_CACHE
    if color_matrix != "bt709":
        return False
    if _OPENCV_BT709_MISMATCH_CACHE is not None:
        return _OPENCV_BT709_MISMATCH_CACHE
    if width <= 0 or height <= 0 or fps <= 0:
        return True
    p = Path(path)
    if not p.exists():
        return True

    cap = cv2.VideoCapture(str(p))
    if not cap.isOpened():
        return True
    try:
        tf = total_frames or int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        cand_idxs: list[int] = []
        if tf > 4:
            cand_idxs.append(min(int(round(fps * 10.0)), max(1, tf // 4)))
            cand_idxs.append(max(1, tf // 2))
        else:
            cand_idxs.append(0)
        seen: set[int] = set()
        for fidx in cand_idxs:
            if fidx in seen or fidx < 0:
                continue
            seen.add(fidx)
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(fidx))
            ok, f_cv = cap.read()
            if not ok or f_cv is None or f_cv.shape[:2] != (height, width):
                continue
            f_ff = decode_frame_ffmpeg_exact(p, int(fidx), width, height, fps, timeout=10)
            if f_ff is None or f_ff.shape[:2] != (height, width):
                return True
            hsv_ff = cv2.cvtColor(f_ff, cv2.COLOR_BGR2HSV)
            sat = (hsv_ff[:, :, 1] > 100) & (hsv_ff[:, :, 2] > 100)
            sat_cnt = int(sat.sum())
            f_fix = cv2.transform(f_cv, _M_601_DECODED_TO_709_BGR)
            if sat_cnt >= 500:
                mae_raw = float(np.mean(np.abs(f_cv[sat].astype(np.float32) - f_ff[sat].astype(np.float32))))
                mae_fix = float(np.mean(np.abs(f_fix[sat].astype(np.float32) - f_ff[sat].astype(np.float32))))
                if mae_fix < mae_raw * 0.65 and mae_raw >= 1.0:
                    _OPENCV_BT709_MISMATCH_CACHE = True
                    return True
                if mae_raw <= 1.0:
                    _OPENCV_BT709_MISMATCH_CACHE = False
                    return False
            else:
                mae_raw = float(np.mean(np.abs(f_cv.astype(np.float32) - f_ff.astype(np.float32))))
                mae_fix = float(np.mean(np.abs(f_fix.astype(np.float32) - f_ff.astype(np.float32))))
                if mae_fix < mae_raw * 0.65 and mae_raw >= 1.0:
                    _OPENCV_BT709_MISMATCH_CACHE = True
                    return True
    except Exception:
        return True
    finally:
        cap.release()
    return True


def calibrate_bt601_to_bt709(
    bgr: np.ndarray,
    matrix: str,
    *,
    force: bool | None = None,
) -> np.ndarray:
    """Correct OpenCV's BT.601-decoded frames back to true BT.709 RGB when matrix=='bt709'."""
    if matrix != "bt709":
        return bgr
    should_fix = (
        force
        if force is not None
        else (_OPENCV_BT709_MISMATCH_CACHE if _OPENCV_BT709_MISMATCH_CACHE is not None else True)
    )
    if not should_fix:
        return bgr
    return cv2.transform(bgr, _M_601_DECODED_TO_709_BGR)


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
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        needs_bt709_fix = (
            color_matrix == "bt709"
            and detect_opencv_bt709_mismatch(path, width, height, fps, color_matrix, total_frames=total_frames)
        )
        step = max(1, int(round(fps / max(0.25, target_fps))))
        fidx = 0
        while True:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            if raw_window is not None:
                raw_window.put_bgr(fidx, frame)
            if fidx % step == 0:
                if needs_bt709_fix:
                    frame = calibrate_bt601_to_bt709(frame, "bt709", force=True)
                if ring_buffer is not None:
                    ring_buffer.put(fidx, frame)
                flash = is_flash_frame(frame, white_mean, black_mean, max_std)
                ts_ms = int(round(fidx * 1000.0 / fps))
                yield fidx, ts_ms, frame, flash
            fidx += 1
    finally:
        cap.release()
