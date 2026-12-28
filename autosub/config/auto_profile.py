# -*- coding: utf-8 -*-
"""Zero-LLM automatic series profile generator (samples ~24 frames in ~2s GPU / ~6s CPU).

Detects video orientation, subtitle halo/outline topology (3-layer white+dark, double-halo,
white-core ring, or classic white-on-black), subtitle vertical band (`dialogue_y_range`), and
whether captions use multi-speaker colors (`direct_sample`) or monochrome white (`monochrome`).
Optionally persists the result as a reusable JSON profile via `save_profile_json`.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from autosub.config.profiles import OUTLINE_PRESETS, load_profile
from autosub.config.schema import ProjectConfig
from autosub.core.color import cie_delta_e, extract_subtitle_color, hex_to_rgb, rgb_to_hex
from autosub.core.video_io import calibrate_bt601_to_bt709, is_flash_frame, probe_video
from autosub.timing.ocr_runtime import OnnxDetector
from autosub.timing.track_classifier import has_subtitle_halo


@dataclass
class AutoProfileReport:
    profile_key: str
    width: int
    height: int
    is_vertical: bool
    frames_sampled: int
    candidate_boxes: int
    white_halo_ratio: float
    dark_outline_ratio: float
    colored_ratio: float
    dialogue_y_range: tuple[float, float]
    outline_preset: str
    color_policy: str
    detected_speaker_hexes: list[str]
    elapsed_sec: float


def _cluster_hexes(rgbs: list[tuple[int, int, int]], delta_e_thresh: float = 12.0) -> list[str]:
    clusters: list[dict] = []
    for rgb in rgbs:
        best_c = None
        best_de = 999.0
        for cl in clusters:
            de = cie_delta_e(rgb, cl["median"])
            if de < best_de:
                best_de = de
                best_c = cl
        if best_c is not None and best_de <= delta_e_thresh:
            best_c["rgbs"].append(rgb)
            arr = np.array(best_c["rgbs"], dtype=np.float32)
            best_c["median"] = tuple(int(round(float(x))) for x in np.median(arr, axis=0))
        else:
            clusters.append({"rgbs": [rgb], "median": rgb})
    clusters.sort(key=lambda c: len(c["rgbs"]), reverse=True)
    return [rgb_to_hex(cl["median"]) for cl in clusters]


def auto_generate_profile(
    video_path: str | Path,
    *,
    profile_key: str = "auto_generated",
    display_name: str = "自动识别配置",
    detector: OnnxDetector | None = None,
    sample_count: int = 24,
    device: str = "auto",
) -> tuple[ProjectConfig, AutoProfileReport]:
    """Inspect a video with zero LLM calls and return a tuned ProjectConfig + AutoProfileReport."""
    t0 = time.perf_counter()
    vpath = Path(video_path)
    meta = probe_video(vpath)
    is_vertical = meta.height > meta.width
    base_key = "generic_vertical_auto" if is_vertical else "generic_horizontal_auto"
    cfg = load_profile(base_key)

    if detector is None:
        detector = OnnxDetector(
            cfg.timing.det_model,
            device=device,
            limit_side_len=cfg.timing.det_limit_side_len,
            det_thresh=cfg.timing.det_thresh,
            box_thresh=cfg.timing.box_thresh,
            unclip_ratio=cfg.timing.unclip_ratio,
            cpu_threads=cfg.timing.cpu_threads,
        )
        detector.warmup(
            h=960 if is_vertical else 544,
            w=544 if is_vertical else 960,
        )

    cap = cv2.VideoCapture(str(vpath))
    if not cap.isOpened():
        raise RuntimeError(f"Failed to open video for auto_profile: {vpath}")

    try:
        total_frames = int(meta.total_frames or cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total_frames >= 120:
            start_fi = max(0, int(total_frames * 0.02))
            end_fi = max(start_fi + 1, int(total_frames * 0.98) - 1)
        elif total_frames > 0:
            start_fi, end_fi = 0, total_frames - 1
        else:
            start_fi, end_fi = 0, max(1, int(sample_count) - 1)

        n_samples = max(1, min(int(sample_count), end_fi - start_fi + 1))
        frame_indices = np.linspace(start_fi, end_fi, n_samples, dtype=int)

        frames_sampled = 0
        cand_y1s: list[float] = []
        cand_y2s: list[float] = []
        halo_y1s: list[float] = []
        halo_y2s: list[float] = []
        wh_hits = 0
        dw_hits = 0
        wc_hits = 0
        colored_rgbs: list[tuple[int, int, int]] = []

        for fi in frame_indices:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(fi))
            ok, frame = cap.read()
            if not ok or frame is None or frame.size == 0:
                continue
            frame = calibrate_bt601_to_bt709(frame, meta.color_matrix)
            if is_flash_frame(frame) != "none":
                continue
            frames_sampled += 1
            fh, fw = frame.shape[:2]
            for b in detector.detect(frame):
                if abs(b.angle_deg) > 12.0:
                    continue
                xc = b.xc / max(1.0, fw)
                yc = b.yc / max(1.0, fh)
                wn = b.bw / max(1.0, fw)
                hn = b.bh / max(1.0, fh)
                if is_vertical:
                    if not (0.25 <= yc <= 0.90 and wn >= 0.14 and 0.025 <= hn <= 0.15 and abs(xc - 0.5) <= 0.18):
                        continue
                    if b.bh > 1.2 * b.bw:
                        continue
                else:
                    if not (0.62 <= yc <= 0.98 and wn >= 0.10 and 0.030 <= hn <= 0.18 and abs(xc - 0.5) <= 0.25):
                        continue

                has_wh = has_subtitle_halo(frame, b, require_white_halo=True, require_dark_outline=False)
                has_dw = has_subtitle_halo(frame, b, require_white_halo=True, require_dark_outline=True)
                col = extract_subtitle_color(frame, b, [])

                ny1 = max(0.0, b.y1 / max(1.0, fh))
                ny2 = min(1.0, b.y2 / max(1.0, fh))
                cand_y1s.append(ny1)
                cand_y2s.append(ny2)
                if has_wh:
                    wh_hits += 1
                if has_dw:
                    dw_hits += 1
                if has_wh or has_dw:
                    halo_y1s.append(ny1)
                    halo_y2s.append(ny2)
                if col.mode != "uncolored":
                    colored_rgbs.append(hex_to_rgb(col.hex_rgb))
                    if col.mode == "white_core_ring":
                        wc_hits += 1
    finally:
        cap.release()

    cand_n = len(cand_y1s)
    wh_ratio = (wh_hits / float(cand_n)) if cand_n else 0.0
    dw_ratio = (dw_hits / float(cand_n)) if cand_n else 0.0
    colored_ratio = (len(colored_rgbs) / float(cand_n)) if cand_n else 0.0
    speaker_hexes: list[str] = []

    if cand_n >= 3:
        if dw_ratio >= 0.60:
            cfg.classifier.require_white_halo = True
            cfg.classifier.require_dark_outline = True
            outline_preset = "jackblock_default" if is_vertical else "lowe_thin_black"
        elif wh_ratio >= 0.60:
            cfg.classifier.require_white_halo = True
            cfg.classifier.require_dark_outline = False
            if colored_rgbs and (wc_hits * 2 > len(colored_rgbs)):
                outline_preset = "painhee_white_core"
            else:
                outline_preset = "jackblock_default" if is_vertical else "lowe_thin_black"
        else:
            cfg.classifier.require_white_halo = False
            cfg.classifier.require_dark_outline = False
            outline_preset = "classic_white_shadow"

        if colored_ratio >= 0.35:
            cfg.color_policy = "direct_sample"
            cfg.color_cluster_delta_e = 10.0
            speaker_hexes = _cluster_hexes(colored_rgbs, delta_e_thresh=12.0)
        else:
            cfg.color_policy = "monochrome"
            if not cfg.classifier.require_white_halo:
                outline_preset = "classic_white_shadow"
                cfg.style_main.name = "正文#1"
                cfg.style_main.outer_bord = 0.0
                cfg.style_main.shadow = 2.0

        use_y1 = halo_y1s if len(halo_y1s) >= 3 else cand_y1s
        use_y2 = halo_y2s if len(halo_y2s) >= 3 else cand_y2s
        p05_y1 = float(np.percentile(use_y1, 5))
        p95_y2 = float(np.percentile(use_y2, 95))
        if is_vertical:
            y_lo = max(0.38, min(0.45, round(p05_y1 - 0.06, 2)))
            y_hi = min(0.86, max(0.76, round(p95_y2 + 0.05, 2)))
        else:
            y_lo = max(0.62, min(0.75, round(p05_y1 - 0.05, 2)))
            y_hi = min(0.99, max(0.94, round(p95_y2 + 0.03, 2)))
        cfg.dialogue_y_range = (y_lo, y_hi)

        cfg.outline_preset = outline_preset
        if outline_preset in OUTLINE_PRESETS:
            orient = "vertical" if is_vertical else "horizontal"
            for fk, fv in OUTLINE_PRESETS[outline_preset][orient].items():
                setattr(cfg.style_main, fk, fv)

    cfg.profile_key = profile_key
    cfg.display_name = display_name
    cfg.is_vertical = is_vertical
    cfg.face_flip_y_thresh = 0.38 if is_vertical else 0.50
    if min(meta.width, meta.height) >= 720:
        cfg.reference_resolution = (meta.width, meta.height)

    elapsed = round(time.perf_counter() - t0, 2)
    report = AutoProfileReport(
        profile_key=profile_key,
        width=meta.width,
        height=meta.height,
        is_vertical=is_vertical,
        frames_sampled=frames_sampled,
        candidate_boxes=cand_n,
        white_halo_ratio=round(wh_ratio, 3),
        dark_outline_ratio=round(dw_ratio, 3),
        colored_ratio=round(colored_ratio, 3),
        dialogue_y_range=cfg.dialogue_y_range,
        outline_preset=cfg.outline_preset,
        color_policy=cfg.color_policy,
        detected_speaker_hexes=speaker_hexes,
        elapsed_sec=elapsed,
    )
    return cfg, report
