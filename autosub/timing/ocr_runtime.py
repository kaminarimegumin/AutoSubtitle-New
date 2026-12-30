# -*- coding: utf-8 -*-
"""Local offline ONNX Det/Rec runtime with CUDA DLL preload, width bucketing, CPU thread cap, and 2-level cache."""
from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import time
from pathlib import Path

import cv2
import numpy as np

from autosub.core.models import DetBox
from autosub.runtime_paths import default_det_model, default_rec_model

WIDTH_BUCKETS = (160, 320, 480, 640, 960)
_CUDA_PRELOADED = False


def preload_cuda_dlls() -> bool:
    """Preload PyTorch bundled CUDA/cuDNN DLLs BEFORE importing onnxruntime (avoids error 126 on Windows)."""
    global _CUDA_PRELOADED
    if _CUDA_PRELOADED:
        return True
    try:
        import torch  # noqa: F401
        torch_lib = os.path.join(os.path.dirname(torch.__file__), "lib")
        if os.path.isdir(torch_lib):
            if hasattr(os, "add_dll_directory"):
                os.add_dll_directory(torch_lib)
            cur_path = os.environ.get("PATH", "")
            if torch_lib not in cur_path:
                os.environ["PATH"] = torch_lib + ";" + cur_path
            _CUDA_PRELOADED = True
            return True
    except Exception:
        pass
    return False


def resolve_cpu_threads(requested: int = 0) -> int:
    if requested > 0:
        return requested
    cores = os.cpu_count() or 4
    return min(8, max(2, cores // 2))


def pick_width_bucket(raw_width: int) -> int:
    for b in WIDTH_BUCKETS:
        if raw_width <= b:
            return b
    return WIDTH_BUCKETS[-1]


def _order_points(pts: np.ndarray) -> np.ndarray:
    pts = pts.astype(np.float32)
    idx_x = np.argsort(pts[:, 0])
    left = pts[idx_x[:2]]
    right = pts[idx_x[2:]]
    left = left[np.argsort(left[:, 1])]
    right = right[np.argsort(right[:, 1])]
    return np.array([left[0], right[0], right[1], left[1]], dtype=np.float32)


def _unclip_box(box: np.ndarray, unclip_ratio: float = 1.6) -> np.ndarray:
    try:
        import pyclipper  # type: ignore
        area = cv2.contourArea(box)
        length = cv2.arcLength(box, True)
        if length >= 1e-6 and area >= 1e-6:
            dist = area * unclip_ratio / length
            pco = pyclipper.PyclipperOffset()
            pco.AddPath(box.astype(np.int32).tolist(), pyclipper.JT_ROUND, pyclipper.ET_CLOSEDPOLYGON)
            expanded = pco.Execute(dist)
            if expanded:
                rect = cv2.minAreaRect(np.array(expanded[0], dtype=np.float32))
                return cv2.boxPoints(rect).astype(np.float32)
    except Exception:
        pass
    rect = cv2.minAreaRect(box)
    (cx, cy), (rw, rh), angle = rect
    peri = 2.0 * (rw + rh)
    if peri < 1e-6:
        return box
    d = (rw * rh) * unclip_ratio / peri
    return cv2.boxPoints(((cx, cy), (rw + 2.0 * d, rh + 2.0 * d), angle)).astype(np.float32)


def _box_score_fast(prob_map: np.ndarray, box: np.ndarray) -> float:
    h, w = prob_map.shape[:2]
    xmin = int(np.clip(np.floor(box[:, 0].min()), 0, w - 1))
    xmax = int(np.clip(np.ceil(box[:, 0].max()), 0, w - 1))
    ymin = int(np.clip(np.floor(box[:, 1].min()), 0, h - 1))
    ymax = int(np.clip(np.ceil(box[:, 1].max()), 0, h - 1))
    if xmax <= xmin or ymax <= ymin:
        return 0.0
    mask = np.zeros((ymax - ymin + 1, xmax - xmin + 1), dtype=np.uint8)
    shifted = box.copy()
    shifted[:, 0] -= xmin
    shifted[:, 1] -= ymin
    cv2.fillPoly(mask, [np.round(shifted).astype(np.int32)], 1)
    return float(cv2.mean(prob_map[ymin:ymax + 1, xmin:xmax + 1], mask)[0])


def _make_ort_session(model_path: str, device: str = "auto", cpu_threads: int = 0):
    if device in ("auto", "gpu", "cuda"):
        preload_cuda_dlls()
    import onnxruntime as ort
    avail = ort.get_available_providers()
    so = ort.SessionOptions()
    so.log_severity_level = 3
    if device in ("auto", "gpu", "cuda") and "CUDAExecutionProvider" in avail:
        providers = [
            ("CUDAExecutionProvider", {"cudnn_conv_algo_search": "HEURISTIC"}),
            "CPUExecutionProvider",
        ]
    elif device in ("auto", "gpu", "dml") and "DmlExecutionProvider" in avail:
        # Required by ONNX Runtime DirectML backend for stable allocation across AMD/Intel/NVIDIA GPUs
        so.enable_mem_pattern = False
        so.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        providers = ["DmlExecutionProvider", "CPUExecutionProvider"]
    else:
        so.intra_op_num_threads = resolve_cpu_threads(cpu_threads)
        so.inter_op_num_threads = 1
        providers = ["CPUExecutionProvider"]
    sess = ort.InferenceSession(model_path, sess_options=so, providers=providers)
    return sess, sess.get_providers()[0]


def probe_gpu_acceleration(det_model_path: str | None = None, cpu_threads: int = 0) -> dict:
    """Silent dry-run GPU probe (CUDA -> DirectML -> CPU). Never raises on driver/DLL errors."""
    t0 = time.perf_counter()
    preload_cuda_dlls()
    try:
        import onnxruntime as ort
        avail = list(ort.get_available_providers())
    except Exception as exc:
        return {
            "gpu_available": False,
            "backend": "cpu",
            "provider": "CPUExecutionProvider",
            "available_providers": [],
            "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)),
            "message": f"ONNX Runtime 检测异常，已切换纯 CPU 模式 ({type(exc).__name__})",
        }

    candidates: list[tuple[str, str]] = []
    if "CUDAExecutionProvider" in avail:
        candidates.append(("CUDAExecutionProvider", "cuda"))
    if "DmlExecutionProvider" in avail:
        candidates.append(("DmlExecutionProvider", "dml"))

    if not candidates:
        return {
            "gpu_available": False,
            "backend": "cpu",
            "provider": "CPUExecutionProvider",
            "available_providers": avail,
            "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)),
            "message": "未检测到可用 GPU 加速，已自动切换为纯 CPU 模式",
        }

    model_p = det_model_path or default_det_model()
    if not Path(model_p).exists():
        # No model on disk yet — report provider presence only
        prov, backend = candidates[0]
        return {
            "gpu_available": True,
            "backend": backend,
            "provider": prov,
            "available_providers": avail,
            "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)),
            "message": f"检测到 {prov}（未找到模型文件跳过试跑）",
        }

    last_err = ""
    for prov, backend in candidates:
        try:
            sess, active_prov = _make_ort_session(model_p, device=backend, cpu_threads=cpu_threads)
            if active_prov != prov:
                last_err = f"{prov} fell back to {active_prov}"
                continue
            inp = sess.get_inputs()[0].name
            dummy = np.zeros((1, 3, 128, 128), dtype=np.float32)
            sess.run(None, {inp: dummy})
            del sess
            return {
                "gpu_available": True,
                "backend": backend,
                "provider": prov,
                "available_providers": avail,
                "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)),
                "message": f"已启用 GPU 加速（{prov}）",
            }
        except Exception as exc:
            last_err = f"{prov}: {type(exc).__name__}: {str(exc)[:120]}"
            continue

    return {
        "gpu_available": False,
        "backend": "cpu",
        "provider": "CPUExecutionProvider",
        "available_providers": avail,
        "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)),
        "message": f"未检测到可用 GPU 加速，已自动切换为纯 CPU 模式（{last_err}）",
    }


def apply_hardware_preset(
    cfg,
    *,
    use_gpu: bool | None = None,
    cpu_high_accuracy: bool = False,
    probe_result: dict | None = None,
):
    """Apply linked hardware preset without mutating caller's config.

    Modes:
    - GPU 加速 (CUDA / DirectML, auto-selected when probe passes)
    - 纯 CPU 模式 (fast portable default: 640px / 4fps / rec_small / no v5)
    - CPU 高精度（较慢） (768px / 4fps / rec_medium / recheck 0.85 / v5 0.82)
    """
    import copy
    new_cfg = copy.deepcopy(cfg)
    fallback_to_cpu = False
    probe = probe_result

    if use_gpu is None or use_gpu is True:
        if probe is None:
            probe = probe_gpu_acceleration(new_cfg.timing.det_model, cpu_threads=new_cfg.timing.cpu_threads)
        if probe.get("gpu_available"):
            backend = probe["backend"]
            new_cfg.timing.device = backend
            new_cfg.timing.det_limit_side_len = 960
            new_cfg.timing.sample_fps = 5.0
            new_cfg.timing.enable_keyframe_skip = False
            new_cfg.timing.rec_model = default_rec_model(prefer_small=False)
            new_cfg.timing.rec_recheck_conf = 0.92
            new_cfg.timing.secondary_rec_conf = 0.84
            return new_cfg, {
                "mode_label": "GPU 加速",
                "device": backend,
                "provider": probe.get("provider", ""),
                "gpu_available": True,
                "fallback_to_cpu": False,
                "probe_ms": probe.get("elapsed_ms", 0),
                "message": probe.get("message", f"已启用 GPU 加速（{probe.get('provider', backend)}）"),
                "det_limit_side_len": new_cfg.timing.det_limit_side_len,
                "sample_fps": new_cfg.timing.sample_fps,
                "rec_model": Path(new_cfg.timing.rec_model).name,
            }
        fallback_to_cpu = True

    new_cfg.timing.device = "cpu"
    new_cfg.timing.enable_keyframe_skip = True
    new_cfg.timing.keyframe_heartbeat = min(max(1, int(new_cfg.timing.keyframe_heartbeat)), 1)
    if cpu_high_accuracy:
        new_cfg.timing.det_limit_side_len = 768
        new_cfg.timing.sample_fps = 4.0
        new_cfg.timing.rec_model = default_rec_model(prefer_small=False)
        new_cfg.timing.rec_recheck_conf = 0.85
        new_cfg.timing.secondary_rec_conf = 0.82
        mode_label = "CPU 高精度（较慢）"
    else:
        new_cfg.timing.det_limit_side_len = 640
        new_cfg.timing.sample_fps = 4.0
        new_cfg.timing.rec_model = default_rec_model(prefer_small=True)
        new_cfg.timing.rec_recheck_conf = 0.88
        new_cfg.timing.secondary_rec_conf = 0.0
        mode_label = "纯 CPU 模式"

    msg = (
        f"未检测到可用 GPU 加速，已自动切换为{mode_label}"
        if fallback_to_cpu
        else f"已按用户选择运行：{mode_label}"
    )
    return new_cfg, {
        "mode_label": mode_label,
        "device": "cpu",
        "provider": "CPUExecutionProvider",
        "gpu_available": bool(probe and probe.get("gpu_available")),
        "fallback_to_cpu": fallback_to_cpu,
        "probe_ms": probe.get("elapsed_ms", 0) if probe else 0,
        "message": msg,
        "det_limit_side_len": new_cfg.timing.det_limit_side_len,
        "sample_fps": new_cfg.timing.sample_fps,
        "rec_model": Path(new_cfg.timing.rec_model).name,
    }


class OnnxDetector:
    """PP-OCRv6_det_small (or compatible DBNet) ONNX detector."""

    def __init__(
        self,
        model_path: str,
        device: str = "auto",
        limit_side_len: int = 960,
        det_thresh: float = 0.22,
        box_thresh: float = 0.32,
        unclip_ratio: float = 1.6,
        min_side: int = 10,
        cpu_threads: int = 0,
    ):
        self.model_path = model_path
        self.limit_side_len = limit_side_len
        self.det_thresh = det_thresh
        self.box_thresh = box_thresh
        self.unclip_ratio = unclip_ratio
        self.min_side = min_side
        self.mean = np.array([0.5, 0.5, 0.5], dtype=np.float32).reshape(1, 1, 3)
        self.std = np.array([0.5, 0.5, 0.5], dtype=np.float32).reshape(1, 1, 3)
        self.sess, self.provider = _make_ort_session(model_path, device=device, cpu_threads=cpu_threads)
        self.input_name = self.sess.get_inputs()[0].name
        self._dilate_kernel = np.array([[1, 1], [1, 1]], dtype=np.uint8)

    def warmup(self, h: int = 864, w: int = 480) -> None:
        self.sess.run(None, {self.input_name: np.zeros((1, 3, h, w), dtype=np.float32)})

    def detect(self, bgr: np.ndarray) -> list[DetBox]:
        h, w = bgr.shape[:2]
        max_side = max(h, w)
        ratio = float(self.limit_side_len) / float(max_side) if max_side > self.limit_side_len else 1.0
        rh = max(32, int(round(h * ratio / 32.0)) * 32)
        rw = max(32, int(round(w * ratio / 32.0)) * 32)
        resized = cv2.resize(bgr, (rw, rh))
        x = ((resized.astype(np.float32) / 255.0) - self.mean) / self.std
        x = np.ascontiguousarray(x.transpose(2, 0, 1)[None, ...])
        prob_map = self.sess.run(None, {self.input_name: x})[0][0, 0]
        sx, sy = w / float(rw), h / float(rh)

        seg = (prob_map > self.det_thresh).astype(np.uint8)
        seg = cv2.dilate(seg, self._dilate_kernel)
        contours, _ = cv2.findContours(seg, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        boxes: list[DetBox] = []
        for cnt in contours[:400]:
            if len(cnt) < 3:
                continue
            rect = cv2.minAreaRect(cnt)
            if min(rect[1]) < 3:
                continue
            pts = cv2.boxPoints(rect).astype(np.float32)
            score = _box_score_fast(prob_map, pts)
            if score < self.box_thresh:
                continue
            expanded = _unclip_box(pts, self.unclip_ratio)
            er = cv2.minAreaRect(expanded)
            if min(er[1]) < 5:
                continue
            quad = _order_points(cv2.boxPoints(er))
            quad[:, 0] = np.clip(quad[:, 0] * sx, 0, w)
            quad[:, 1] = np.clip(quad[:, 1] * sy, 0, h)
            x1, y1 = float(quad[:, 0].min()), float(quad[:, 1].min())
            x2, y2 = float(quad[:, 0].max()), float(quad[:, 1].max())
            if (x2 - x1) < self.min_side or (y2 - y1) < self.min_side:
                continue
            dx = float(quad[1, 0] - quad[0, 0])
            dy = float(quad[1, 1] - quad[0, 1])
            angle_deg = math.degrees(math.atan2(dy, dx))
            boxes.append(DetBox(
                x1=round(x1, 1), y1=round(y1, 1), x2=round(x2, 1), y2=round(y2, 1),
                quad=quad.tolist(), angle_deg=round(angle_deg, 2), score=round(score, 4),
            ))
        boxes.sort(key=lambda b: (b.y1, b.x1))
        return boxes


class OnnxRecognizer:
    """PP-OCRv5 CJK (or v6) ONNX recognizer with width bucketing & CTC greedy decode."""

    def __init__(
        self,
        model_path: str,
        dict_path: str,
        device: str = "auto",
        batch_size: int = 16,
        cpu_threads: int = 0,
    ):
        self.model_path = model_path
        self.batch_size = max(1, batch_size)
        self.sess, self.provider = _make_ort_session(model_path, device=device, cpu_threads=cpu_threads)
        self.input_name = self.sess.get_inputs()[0].name
        with open(dict_path, "rb") as f:
            chars = [line.decode("utf-8").strip("\r\n") for line in f.readlines()]
        self.chars = ["blank"] + chars + [" "]
        self.img_h = 48

    def _prep_crop(self, crop: np.ndarray, target_w: int) -> np.ndarray:
        h, w = crop.shape[:2]
        ratio = w / float(max(1, h))
        rw = max(1, min(target_w, int(math.ceil(self.img_h * ratio))))
        resized = cv2.resize(crop, (rw, self.img_h))
        norm = (resized.astype(np.float32) / 255.0 - 0.5) / 0.5
        padded = np.zeros((self.img_h, target_w, 3), dtype=np.float32)
        padded[:, :rw, :] = norm
        return padded.transpose(2, 0, 1)

    def _decode_row(self, probs: np.ndarray) -> tuple[str, float]:
        idxs = probs.argmax(axis=1)
        scores = probs.max(axis=1)
        out_chars: list[str] = []
        out_scores: list[float] = []
        prev = 0
        for i, sc in zip(idxs, scores):
            ii = int(i)
            if ii != 0 and ii != prev:
                if ii < len(self.chars):
                    out_chars.append(self.chars[ii])
                    out_scores.append(float(sc))
            prev = ii
        if not out_chars:
            return "", 0.0
        return "".join(out_chars).strip(), round(sum(out_scores) / len(out_scores), 4)

    def recognize_batch(self, crops: list[np.ndarray]) -> list[tuple[str, float]]:
        if not crops:
            return []
        results: list[tuple[str, float]] = [("", 0.0)] * len(crops)
        buckets: dict[int, list[int]] = {}
        for idx, c in enumerate(crops):
            if c is None or c.size == 0 or c.shape[0] < 4 or c.shape[1] < 4:
                continue
            est_w = int(math.ceil(self.img_h * (c.shape[1] / float(c.shape[0]))))
            b = pick_width_bucket(est_w)
            buckets.setdefault(b, []).append(idx)

        for bucket_w, idxs in buckets.items():
            for start in range(0, len(idxs), self.batch_size):
                chunk_idxs = idxs[start:start + self.batch_size]
                batch = np.stack([self._prep_crop(crops[i], bucket_w) for i in chunk_idxs], axis=0)
                preds = self.sess.run(None, {self.input_name: np.ascontiguousarray(batch)})[0]
                for i, row in zip(chunk_idxs, preds):
                    results[i] = self._decode_row(row)
        return results


class OcrCache:
    """Two-level memory + SQLite cache keyed by (video_key, model_hash, item_key)."""

    def __init__(self, db_path: str | Path | None = None):
        self._mem: dict[tuple[str, str, str], tuple[str, float]] = {}
        self._conn: sqlite3.Connection | None = None
        if db_path is not None:
            p = Path(db_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(p))
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS rec_cache "
                "(video_key TEXT, model_hash TEXT, item_key TEXT, text TEXT, conf REAL, "
                "PRIMARY KEY (video_key, model_hash, item_key))"
            )
            self._conn.commit()

    def get(self, video_key: str, model_hash: str, item_key: str) -> tuple[str, float] | None:
        k = (video_key, model_hash, item_key)
        if k in self._mem:
            return self._mem[k]
        if self._conn is not None:
            row = self._conn.execute(
                "SELECT text, conf FROM rec_cache WHERE video_key=? AND model_hash=? AND item_key=?",
                k,
            ).fetchone()
            if row is not None:
                val = (str(row[0]), float(row[1]))
                self._mem[k] = val
                return val
        return None

    def put(self, video_key: str, model_hash: str, item_key: str, text: str, conf: float) -> None:
        k = (video_key, model_hash, item_key)
        self._mem[k] = (text, conf)
        if self._conn is not None:
            self._conn.execute(
                "INSERT OR REPLACE INTO rec_cache (video_key, model_hash, item_key, text, conf) "
                "VALUES (?, ?, ?, ?, ?)",
                (video_key, model_hash, item_key, text, conf),
            )
            self._conn.commit()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None


def hash_bytes(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()[:16]


def model_fingerprint(path: str | Path) -> str:
    p = Path(path)
    if not p.exists():
        return "missing"
    st = p.stat()
    raw = f"{p.name}:{st.st_size}:{int(st.st_mtime)}".encode("utf-8")
    return hash_bytes(raw)
