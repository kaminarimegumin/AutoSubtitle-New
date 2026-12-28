# -*- coding: utf-8 -*-
"""Mode 1 timing engine: upgraded zero-model pure-OpenCV timing + clutter filtering + 1-frame refinement + multiframe color.

Zero AI models (0.0 MB disk, 0.0 MB VRAM). Uses morphological subtitle-halo connected components,
horizontal projection splitting for simultaneous multi-speaker stacks, 6-trap clutter rejection,
1-frame zero-seek boundary refinement, and multiframe speaker color pooling.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from autosub.config.schema import ProjectConfig
from autosub.core.color import (
    assign_direct_sample_colors,
    cluster_speaker_colors,
    extract_subtitle_color,
    extract_track_color_multiframe,
    stabilize_video_speaker_colors,
)
from autosub.core.models import DetBox, Track, TrackKind
from autosub.core.video_io import FrameRingBuffer, RawFrameWindow, iter_video_frames, probe_video
from autosub.timing.det_track import (
    _ActiveTrack,
    _crop_box,
    _crop_sharpness,
    _crop_thumb_gray,
    _crop_thumb_halo,
    _dedup_overlapping_same_row,
    _finalize_track,
    _refine_end_frame,
    _refine_start_frame,
    _same_track_match,
    merge_multiline_tracks,
    snap_hard_cut_boundaries,
)
from autosub.timing.track_classifier import classify_box_kind


def _split_tall_box_by_projection(
    halo_edge_roi: np.ndarray,
    x: int,
    y: int,
    bw: int,
    bh: int,
    frame_h: int,
    y_off: int,
    x_off: int,
) -> list[tuple[int, int, int, int]]:
    """If a connected component spans 2+ vertically stacked subtitle lines, split at low-density row valleys."""
    if bh <= int(frame_h * 0.088):
        return [(x + x_off, y + y_off, x + x_off + bw, y + y_off + bh)]
    sub = halo_edge_roi[y:y + bh, x:x + bw]
    row_sum = sub.mean(axis=1)
    peak = float(row_sum.max()) if row_sum.size else 0.0
    if peak <= 0.02:
        return [(x + x_off, y + y_off, x + x_off + bw, y + y_off + bh)]
    thresh = max(0.015, peak * 0.14)
    in_seg = row_sum >= thresh
    segs: list[tuple[int, int]] = []
    start = -1
    for r, v in enumerate(in_seg):
        if v and start < 0:
            start = r
        elif (not v) and start >= 0:
            if r - start >= max(10, int(frame_h * 0.016)):
                segs.append((start, r))
            start = -1
    if start >= 0 and bh - start >= max(10, int(frame_h * 0.016)):
        segs.append((start, bh))
    if len(segs) <= 1:
        return [(x + x_off, y + y_off, x + x_off + bw, y + y_off + bh)]
    out: list[tuple[int, int, int, int]] = []
    for s0, s1 in segs:
        out.append((x + x_off, y + y_off + s0, x + x_off + bw, y + y_off + s1))
    return out


def _propose_subtitle_boxes(bgr: np.ndarray, cfg: ProjectConfig) -> list[DetBox]:
    """Zero-model morphological white-halo connected-component subtitle box proposal."""
    h, w = bgr.shape[:2]
    bands: list[tuple[float, float]] = [cfg.dialogue_y_range]
    if not cfg.is_vertical:
        bands.append((0.02, 0.18))  # Horizontal top-avoid dialogue band
    x_lo = int(w * 0.03)
    x_hi = int(w * 0.97)
    k_w = max(18, int(w * 0.032))
    dil_k = np.ones((5, 5), dtype=np.uint8)
    close_h_k = cv2.getStructuringElement(cv2.MORPH_RECT, (k_w, 3))
    close_v_k = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))

    boxes: list[DetBox] = []
    for y_lo_f, y_hi_f in bands:
        y_lo = max(0, int(h * y_lo_f))
        y_hi = min(h, int(h * y_hi_f))
        if y_hi - y_lo < 16 or x_hi - x_lo < 24:
            continue
        roi = bgr[y_lo:y_hi, x_lo:x_hi]
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        white = ((hsv[:, :, 1] < 55) & (hsv[:, :, 2] > 205)).astype(np.uint8)
        dark = (hsv[:, :, 2] < 75).astype(np.uint8)
        chroma = ((hsv[:, :, 1] >= 65) & (hsv[:, :, 2] >= 80)).astype(np.uint8)
        halo_edge = cv2.dilate(white, dil_k) & (dark | chroma)

        bridged = cv2.morphologyEx(halo_edge * 255, cv2.MORPH_CLOSE, close_h_k)
        bridged = cv2.morphologyEx(bridged, cv2.MORPH_CLOSE, close_v_k)
        cnts, _ = cv2.findContours(bridged, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for cnt in cnts:
            x, y, bw, bh = cv2.boundingRect(cnt)
            if bw < int(w * 0.035) or bh < int(h * 0.018) or bh > int(h * 0.16):
                continue
            sub_rects = (
                _split_tall_box_by_projection(halo_edge, x, y, bw, bh, h, y_lo, x_lo)
                if cfg.is_vertical
                else [(x + x_lo, y + y_lo, x + x_lo + bw, y + y_lo + bh)]
            )
            for rx1, ry1, rx2, ry2 in sub_rects:
                rbw = rx2 - rx1
                rbh = ry2 - ry1
                if rbw < int(w * 0.035) or rbh < int(h * 0.018) or rbh > int(h * 0.14):
                    continue
                edge_crop = halo_edge[max(0, ry1 - y_lo):max(0, ry2 - y_lo), max(0, rx1 - x_lo):max(0, rx2 - x_lo)]
                white_crop = white[max(0, ry1 - y_lo):max(0, ry2 - y_lo), max(0, rx1 - x_lo):max(0, rx2 - x_lo)]
                if edge_crop.size == 0:
                    continue
                edge_d = float(edge_crop.mean())
                white_r = float(white_crop.mean())
                if edge_d < 0.06 or white_r < 0.08:
                    continue
                boxes.append(DetBox(
                    x1=float(rx1), y1=float(ry1), x2=float(rx2), y2=float(ry2),
                    score=round(min(1.0, edge_d * 4.0), 4),
                ))
    boxes = _dedup_overlapping_same_row(boxes)
    boxes.sort(key=lambda b: (b.y1, b.x1))
    return boxes


def run_legacy_visual_with_telemetry(
    video_path: str | Path,
    cfg: ProjectConfig,
    on_progress: Callable[[float, str], None] | None = None,
) -> tuple[list[Track], dict]:
    """Upgraded zero-model timing engine returning (tracks, telemetry)."""
    t0 = time.perf_counter()
    vpath = Path(video_path)
    meta = probe_video(vpath)
    fps = meta.fps if meta.fps > 0 else 24.0
    sample_fps = max(3.0, cfg.timing.sample_fps)
    step = max(1, int(round(fps / max(0.25, sample_fps))))
    step_ms = int(round(step * 1000.0 / fps))
    ring = FrameRingBuffer(capacity=cfg.timing.ring_capacity)
    raw_win = RawFrameWindow(capacity=max(24, step * 4 + 12))

    active: list[_ActiveTrack] = []
    finished: list[_ActiveTrack] = []
    decor_box_count = 0
    flash_frames_skipped = 0
    sampled_frames = 0
    next_id = 1

    for fidx, ts_ms, frame, flash in iter_video_frames(
        vpath,
        target_fps=sample_fps,
        ring_buffer=ring,
        raw_window=raw_win,
        color_matrix=meta.color_matrix,
        white_mean=cfg.timing.flash_white_mean,
        black_mean=cfg.timing.flash_black_mean,
        max_std=cfg.timing.flash_max_std,
    ):
        sampled_frames += 1
        sec = ts_ms / 1000.0
        if flash != "none":
            flash_frames_skipped += 1
            for at in active:
                at.last_flash_gap += 1
                if at.last_flash_gap <= 3:
                    at.last_ms = ts_ms
                    at.last_fidx = fidx
            continue

        raw_boxes = _propose_subtitle_boxes(frame, cfg)
        classified: list[tuple[DetBox, TrackKind]] = []
        for b in raw_boxes:
            kind = classify_box_kind(b, frame, cfg, raw_boxes, sec)
            if kind == "decor":
                decor_box_count += 1
                continue
            classified.append((b, kind))

        matched_active_ids: set[str] = set()
        for b, kind in classified:
            nbox = b.normalized(frame.shape[1], frame.shape[0])
            tgray = _crop_thumb_gray(frame, b)
            thalo = _crop_thumb_halo(frame, b)
            color = extract_subtitle_color(frame, b, cfg.palette, max_delta_e=cfg.max_color_delta_e)
            sharp = _crop_sharpness(frame, b)

            match_at: _ActiveTrack | None = None
            for at in active:
                if at.track_id in matched_active_ids:
                    continue
                if _same_track_match(at, nbox, kind, tgray, thalo, color, cfg):
                    match_at = at
                    break

            if match_at is not None:
                matched_active_ids.add(match_at.track_id)
                match_at.last_ms = ts_ms
                match_at.last_fidx = fidx
                match_at.last_norm_box = nbox
                match_at.last_thumb = tgray
                match_at.last_halo = thalo
                match_at.obs_count += 1
                match_at.last_flash_gap = 0
                match_at.color_votes.append(color)
                match_at.boxes_accum.append(nbox)
                crop = _crop_box(frame, b)
                match_at.add_sharp_crop(sharp, crop)
                if sharp > match_at.best_sharpness:
                    match_at.best_sharpness = sharp
                    match_at.best_frame_idx = fidx
                    match_at.best_crop = crop
            else:
                tid = f"t_{next_id:04d}"
                next_id += 1
                crop = _crop_box(frame, b)
                new_at = _ActiveTrack(
                    track_id=tid,
                    kind=kind,
                    start_ms=ts_ms,
                    last_ms=ts_ms,
                    start_fidx=fidx,
                    last_fidx=fidx,
                    last_norm_box=nbox,
                    last_thumb=tgray,
                    last_halo=thalo,
                    color=color,
                    color_votes=[color],
                    obs_count=1,
                    best_sharpness=sharp,
                    best_frame_idx=fidx,
                    best_crop=crop,
                    top_crops=[(sharp, crop)],
                    boxes_accum=[nbox],
                )
                new_at.refined_start_fidx = _refine_start_frame(raw_win, fidx, step, nbox)
                active.append(new_at)
                matched_active_ids.add(tid)

        still_active: list[_ActiveTrack] = []
        for at in active:
            if at.track_id in matched_active_ids or (ts_ms - at.last_ms) <= cfg.timing.gap_bridge_ms:
                still_active.append(at)
            else:
                at.refined_end_fidx = _refine_end_frame(raw_win, at.last_fidx, step, at.last_norm_box)
                finished.append(at)
        active = still_active

        if on_progress and meta.duration_ms > 0 and sampled_frames % 12 == 0:
            on_progress(min(0.95, ts_ms / float(meta.duration_ms) * 0.95), f"Zero-model {sec:.1f}s")

    for at in active:
        at.refined_end_fidx = _refine_end_frame(raw_win, at.last_fidx, step, at.last_norm_box)
        finished.append(at)

    polished: list[Track] = []
    for at in finished:
        tr = _finalize_track(at, fps=fps, step_ms=step_ms)
        dur_ms = tr.end_ms - tr.start_ms
        if dur_ms < cfg.timing.min_track_ms and tr.kind == "dialogue":
            continue
        if dur_ms < 250 and tr.kind in ("title", "card", "note"):
            continue
        if at.top_crops:
            mf_res = extract_track_color_multiframe(
                [c for _, c in at.top_crops],
                cfg.palette if cfg.color_policy == "palette" else [],
                max_delta_e=cfg.max_color_delta_e,
                hue_rescues=cfg.hue_rescues if cfg.color_policy == "palette" else [],
            )
            if mf_res is not None and mf_res.confidence >= 0.36:
                tr.speaker_style = mf_res.matched_style
                tr.color_hex = mf_res.hex_rgb
                tr.color_mode = mf_res.mode
        # In pure zero-model mode, reject uncolored wide noise blobs that lack real subtitle tint
        if tr.kind == "dialogue" and tr.color_mode == "uncolored" and dur_ms < 450:
            decor_box_count += 1
            continue
        polished.append(tr)

    polished = merge_multiline_tracks(polished, time_tol_ms=160)
    polished = snap_hard_cut_boundaries(polished, snap_tol_ms=85)
    if cfg.color_policy == "direct_sample":
        polished = assign_direct_sample_colors(
            polished,
            cluster_delta_e=cfg.color_cluster_delta_e,
            palette=cfg.palette,
        )
    elif cfg.color_policy == "palette":
        polished = stabilize_video_speaker_colors(polished, cfg.palette, snap_delta_e=14.0)
    elif cfg.color_policy == "auto_cluster":
        polished = cluster_speaker_colors(polished, delta_e_thresh=cfg.color_cluster_delta_e)
    polished.sort(key=lambda t: (t.start_ms, t.bbox[1], t.bbox[0]))
    for i, tr in enumerate(polished, 1):
        tr.id = f"t_{i:04d}"

    total_s = time.perf_counter() - t0
    telemetry = {
        "video": str(vpath),
        "duration_ms": meta.duration_ms,
        "resolution": [meta.width, meta.height],
        "sampled_frames": sampled_frames,
        "flash_frames_skipped": flash_frames_skipped,
        "decor_boxes_filtered": decor_box_count,
        "det_frames_run": 0,
        "det_frames_skipped": 0,
        "det_provider": "opencv_zero_model",
        "rec_provider": "none",
        "det_sec": 0.0,
        "rec_sec": 0.0,
        "total_sec": round(total_s, 2),
        "speed_x": round((meta.duration_ms / 1000.0) / max(0.01, total_s), 2),
        "counts_by_kind": {
            k: sum(1 for t in polished if t.kind == k)
            for k in ("dialogue", "title", "card", "note", "decor")
        },
    }
    if on_progress:
        on_progress(1.0, f"Done {len(polished)} tracks in {total_s:.1f}s")
    return polished, telemetry


def run_legacy_visual(
    video_path: str | Path,
    cfg: ProjectConfig,
    on_progress: Callable[[float, str], None] | None = None,
) -> list[Track]:
    """Backwards-compatible wrapper returning list[Track] only."""
    tracks, _ = run_legacy_visual_with_telemetry(video_path, cfg, on_progress=on_progress)
    return tracks
