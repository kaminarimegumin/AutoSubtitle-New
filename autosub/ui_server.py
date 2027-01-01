# -*- coding: utf-8 -*-
"""Zero-dependency local desktop UI server for AutoSubtitle v2 (stdlib ThreadingHTTPServer).

Works identically across NVIDIA CUDA, DirectML, CPU, and the Python 3.12 Embeddable
portable green package. Opens in the system default browser by default (with optional `--app` desktop window).
"""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from autosub.bridge.player_api import export_tracks_json
from autosub.cli import _burn_preview, _gather_probe_info
from autosub.config.profiles import (
    delete_custom_profile,
    list_profile_summaries,
    list_profiles,
    load_profile,
    save_profile_editable,
)
from autosub.core.ass_io import embed_multiborder, write_master_ass
from autosub.core.audio_verify import verify_tracks_with_whisper, write_audio_verify_report
from autosub.core.color import extract_subtitle_color
from autosub.core.layout import _anchored_x, layout_tracks
from autosub.core.models import DetBox
from autosub.core.video_io import calibrate_bt601_to_bt709, is_flash_frame, probe_video
from autosub.runtime_paths import default_det_model, get_app_root
from autosub.timing.det_track import run_det_track
from autosub.timing.ocr_runtime import OnnxDetector, OnnxRecognizer, apply_hardware_preset
from autosub.timing.op_matcher import (
    build_op_tracks,
    burn_with_op_replacement,
    detect_op_in_video,
    detect_phash_op_in_video,
)
from autosub.translate.api_translator import evaluate_translation_gate, translate_tracks
from autosub.translate.prompt_pack import export_web_prompt_pack
from autosub.translate.vision_rescue import run_vision_rescue

_UI_HTML_PATH = Path(__file__).resolve().parent / "ui" / "index.html"


def _build_audio_verify_ui_payload(tracks: list[Any], audio_rep: Any) -> dict[str, Any]:
    """Attach compact mismatch rows to the Whisper summary dict for interactive UI timestamp seeking."""
    data = dict(audio_rep.to_dict())
    flagged: list[dict[str, Any]] = []
    for t in tracks:
        if getattr(t, "kind", "") == "decor" or getattr(t, "asr_status", "") != "mismatch":
            continue
        flagged.append({
            "id": str(t.id),
            "kind": str(t.kind),
            "start_ms": int(t.start_ms),
            "end_ms": int(t.end_ms),
            "jp_text": str(t.jp_text or ""),
            "asr_text": str(t.asr_text or ""),
            "ocr_conf": round(float(t.ocr_conf or 0.0), 3),
            "asr_sim": round(float(t.asr_sim or 0.0), 3),
            "note": str(t.note or ""),
        })
        if len(flagged) >= 60:
            break
    data["flagged_tracks"] = flagged
    return data
_MEDIA_EXTS = {".mp4", ".mkv", ".mov", ".webm", ".avi"}
_MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024
_INVALID_FNAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _sanitize_upload_filename(raw_name: str) -> tuple[str, str]:
    base = Path(str(raw_name or "").replace("\\", "/")).name
    clean = _INVALID_FNAME_RE.sub("_", base).strip(" .")
    suffix = Path(clean).suffix.lower()
    return clean, suffix


_AI_STUDIO_KEY_URL = "https://aistudio.google.com/apikey"


def _read_env_file_key(env_file: Path, key_name: str = "GEMINI_API_KEY") -> str:
    if not env_file.is_file():
        return ""
    try:
        raw = env_file.read_text(encoding="utf-8-sig", errors="ignore")
    except Exception:
        return ""
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        if k.strip() == key_name:
            return v.strip().strip('"').strip("'")
    return ""


def _mask_api_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) >= 10:
        return f"{k[:4]}…{k[-4:]}"
    if len(k) >= 4:
        return f"…{k[-4:]}"
    return "***"


def _get_gemini_key_status() -> dict[str, Any]:
    app_root = get_app_root()
    default_key = _read_env_file_key(app_root / ".env") or os.environ.get("GEMINI_API_KEY", "").strip()
    custom_key = _read_env_file_key(app_root / ".env.local")
    active_source = "custom" if custom_key else ("default" if default_key else "none")
    return {
        "has_default": bool(default_key),
        "default_masked": _mask_api_key(default_key),
        "has_custom": bool(custom_key),
        "custom_masked": _mask_api_key(custom_key),
        "active_source": active_source,
        "studio_url": _AI_STUDIO_KEY_URL,
    }


def _save_custom_gemini_key(raw_key: str) -> dict[str, Any]:
    k = str(raw_key or "").strip().strip('"').strip("'")
    if "\n" in k or "\r" in k:
        raise ValueError("API Key 不能包含换行符")
    local_env = get_app_root() / ".env.local"
    if not k:
        local_env.unlink(missing_ok=True)
    else:
        local_env.write_text(
            f"# 用户自定义 Gemini API Key（优先于 .env 默认 Key）\nGEMINI_API_KEY={k}\n",
            encoding="utf-8",
        )
    return _get_gemini_key_status()
_JOBS: dict[str, dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()
_PREVIEW_RATIOS = (0.14, 0.24, 0.34, 0.44, 0.54, 0.64, 0.74, 0.82, 0.19, 0.39, 0.59, 0.78)
_MIN_FONT_SIZE = 24
_MAX_FONT_SIZE = 160
_DEFAULT_SAMPLE_TEXT = "这就是中文字幕字号预览"


def _resolve_preview_font_path() -> Path | None:
    app_root = get_app_root()
    for cand in (
        app_root / "fonts" / "ResourceHanRoundedCN.ttf",
        Path(__file__).resolve().parent.parent / "fonts" / "ResourceHanRoundedCN.ttf",
    ):
        if cand.is_file():
            return cand
    return None


def _apply_font_size_override(cfg: Any, raw_font_size: Any) -> int | None:
    if raw_font_size is None or raw_font_size == "":
        return None
    try:
        fs = int(round(float(raw_font_size)))
    except (TypeError, ValueError):
        return None
    fs = max(_MIN_FONT_SIZE, min(_MAX_FONT_SIZE, fs))
    cfg.style_main.font_size = fs
    return fs


def _filter_dialogue_boxes(boxes: list[DetBox], w: int, h: int, is_vertical: bool) -> list[DetBox]:
    if w <= 0 or h <= 0:
        return []
    y_lo, y_hi = (0.38, 0.90) if is_vertical else (0.60, 0.98)
    h_lo, h_hi = (0.022, 0.16) if is_vertical else (0.022, 0.18)
    out: list[DetBox] = []
    for b in boxes:
        yc_n = b.yc / float(h)
        bw_n = b.bw / float(w)
        bh_n = b.bh / float(h)
        if not (y_lo <= yc_n <= y_hi):
            continue
        if abs(b.angle_deg) > 12.0:
            continue
        if bw_n < 0.14 or not (h_lo <= bh_n <= h_hi):
            continue
        out.append(b)
    return out


def _score_dialogue_box(b: DetBox, w: int, h: int, is_vertical: bool) -> float:
    xc_n = b.xc / float(w)
    bw_n = b.bw / float(w)
    yc_n = b.yc / float(h)
    center_bonus = max(0.0, 1.0 - abs(xc_n - 0.5) * 2.2)
    width_bonus = min(1.0, bw_n / 0.55)
    target_y = 0.68 if is_vertical else 0.86
    band_bonus = max(0.0, 1.0 - abs(yc_n - target_y) * 2.0)
    return float(b.score) * 1.4 + center_bonus * 0.55 + width_bonus * 0.45 + band_bonus * 0.25


def _merge_subtitle_group(main_box: DetBox, candidates: list[DetBox], w: int, h: int) -> DetBox:
    group = [main_box]
    changed = True
    while changed:
        changed = False
        gx1 = min(b.x1 for b in group)
        gy1 = min(b.y1 for b in group)
        gx2 = max(b.x2 for b in group)
        gy2 = max(b.y2 for b in group)
        for cand in candidates:
            if cand in group:
                continue
            ov_x = min(gx2, cand.x2) - max(gx1, cand.x1)
            min_bw = max(1.0, min(gx2 - gx1, cand.bw))
            if ov_x <= 0 or (ov_x / min_bw) < 0.25:
                continue
            vgap = max(gy1 - cand.y2, cand.y1 - gy2)
            if vgap <= 0.10 * h:
                group.append(cand)
                changed = True
    return DetBox(
        x1=min(b.x1 for b in group),
        y1=min(b.y1 for b in group),
        x2=max(b.x2 for b in group),
        y2=max(b.y2 for b in group),
        score=main_box.score,
    )


def _capture_subtitle_preview_frame(
    video_path: str,
    profile_key: str,
    detector: OnnxDetector | None,
    seed: int = 0,
    exclude_sec: float | None = None,
) -> dict[str, Any]:
    raw_vp = str(video_path or "").strip().strip('"')
    if not raw_vp:
        raise ValueError("请先选择一个本地视频文件")
    vp = Path(raw_vp)
    if not vp.is_file() or vp.suffix.lower() not in _MEDIA_EXTS:
        raise ValueError(f"找不到有效视频文件：{vp}")

    meta = probe_video(vp)
    orient = "vertical" if meta.height >= meta.width else "horizontal"
    is_vertical = orient == "vertical"
    cfg = load_profile(profile_key or "flag_chan", orientation=orient)
    pw, ph = cfg.reference_resolution
    duration_sec = max(0.0, float(meta.duration_ms) / 1000.0)
    fps = float(meta.fps) if meta.fps > 0 else 24.0
    total_frames = int(meta.total_frames or 0)

    n = len(_PREVIEW_RATIOS)
    start_idx = int(seed or 0) % n
    ordered_ratios = _PREVIEW_RATIOS[start_idx:] + _PREVIEW_RATIOS[:start_idx]
    if duration_sec > 3.0 and exclude_sec is not None:
        filtered = [r for r in ordered_ratios if abs(r * duration_sec - float(exclude_sec)) >= 1.5]
        if filtered:
            ordered_ratios = filtered

    def _read_at(cap: cv2.VideoCapture, ratio: float) -> tuple[np.ndarray | None, float]:
        ts_sec = ratio * duration_sec if duration_sec > 0 else 0.0
        target_frame = -1
        if total_frames > 1:
            target_frame = max(0, min(total_frames - 1, int(round(ratio * (total_frames - 1)))))
            cap.set(cv2.CAP_PROP_POS_FRAMES, target_frame)
        elif duration_sec > 0:
            cap.set(cv2.CAP_PROP_POS_MSEC, ts_sec * 1000.0)
        ok, frame = cap.read()
        if not ok or frame is None:
            if duration_sec > 0:
                cap.set(cv2.CAP_PROP_POS_MSEC, ts_sec * 1000.0)
                ok, frame = cap.read()
            if not ok or frame is None:
                return None, ts_sec
        if total_frames > 1 and target_frame >= 0 and duration_sec <= 0:
            ts_sec = target_frame / fps
        return calibrate_bt601_to_bt709(frame, meta.color_matrix), ts_sec

    cap = cv2.VideoCapture(str(vp))
    if not cap.isOpened():
        raise ValueError(f"无法打开视频文件：{vp.name}")

    best_hit: dict[str, Any] | None = None
    fallback: tuple[np.ndarray, float] | None = None
    sub_hits = 0
    valid_checked = 0
    max_checks = 6 if int(seed or 0) == 0 else n
    try:
        if total_frames <= 0:
            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if duration_sec <= 0 and total_frames > 0 and fps > 0:
            duration_sec = total_frames / fps
        for ratio in ordered_ratios:
            frame, ts_sec = _read_at(cap, ratio)
            if frame is None:
                continue
            if is_flash_frame(frame) != "none":
                continue
            if fallback is None:
                fallback = (frame, ts_sec)
            valid_checked += 1
            if detector is None:
                break
            fh, fw = frame.shape[:2]
            raw_boxes = detector.detect(frame)
            dlg_boxes = _filter_dialogue_boxes(raw_boxes, fw, fh, is_vertical)
            if dlg_boxes:
                ranked = sorted(dlg_boxes, key=lambda b: _score_dialogue_box(b, fw, fh, is_vertical), reverse=True)
                main_box = ranked[0]
                score = _score_dialogue_box(main_box, fw, fh, is_vertical)
                merged_box = _merge_subtitle_group(main_box, dlg_boxes, fw, fh)
                sub_hits += 1
                if best_hit is None or score > best_hit["score"]:
                    best_hit = {
                        "frame": frame,
                        "ts_sec": ts_sec,
                        "score": score,
                        "main_box": main_box,
                        "merged_box": merged_box,
                    }
                if int(seed or 0) > 0:
                    break
                if sub_hits >= 2 or (main_box.score >= 0.65 and (main_box.bw / float(fw)) >= 0.22):
                    break
            if valid_checked >= max_checks and int(seed or 0) == 0:
                break
        if fallback is None:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame0 = cap.read()
            if ok and frame0 is not None:
                fallback = (calibrate_bt601_to_bt709(frame0, meta.color_matrix), 0.0)
    finally:
        cap.release()

    if best_hit is None and fallback is None:
        raise ValueError("未能从视频中解码出有效画面")

    if best_hit is not None:
        chosen_frame = best_hit["frame"]
        ts_sec = float(best_hit["ts_sec"])
        fh, fw = chosen_frame.shape[:2]
        m_box = best_hit["merged_box"]
        bbox = [round(v, 4) for v in m_box.normalized(fw, fh)]
        color_res = extract_subtitle_color(
            chosen_frame,
            best_hit["main_box"],
            cfg.palette,
            hue_rescues=cfg.hue_rescues,
        )
        color_hex = color_res.hex_rgb if color_res.confidence >= 0.15 else "#FFFFFF"
        preview_inner_color = str(cfg.style_main.inner_color)
        if color_res.matched_style:
            for pe in cfg.palette:
                if pe.style_name == color_res.matched_style and pe.outline_hex:
                    preview_inner_color = pe.outline_hex
                    break
        has_subtitle = True
    else:
        chosen_frame, ts_sec = fallback  # type: ignore[misc]
        fh, fw = chosen_frame.shape[:2]
        bbox = [0.18, 0.65, 0.82, 0.72] if is_vertical else [0.20, 0.84, 0.80, 0.93]
        color_hex = "#FFFFFF"
        preview_inner_color = str(cfg.style_main.inner_color)
        has_subtitle = False

    if is_vertical:
        placement = "below_jp" if bbox[1] < cfg.face_flip_y_thresh else "above_jp"
        anchor_x = _anchored_x(bbox[0], bbox[2], pw, pw // 2)
    else:
        placement = "bilingual_bottom"
        anchor_x = pw // 2

    max_side = max(fw, fh)
    if max_side > 960:
        scale = 960.0 / float(max_side)
        disp = cv2.resize(
            chosen_frame,
            (max(2, int(round(fw * scale))), max(2, int(round(fh * scale)))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        disp = chosen_frame
    ok_enc, buf = cv2.imencode(".jpg", disp, [int(cv2.IMWRITE_JPEG_QUALITY), 84])
    if not ok_enc:
        raise ValueError("截图编码失败")
    img_url = "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")

    return {
        "image_data_url": img_url,
        "timestamp_sec": round(ts_sec, 2),
        "width": int(fw),
        "height": int(fh),
        "is_vertical": is_vertical,
        "play_res_x": int(pw),
        "play_res_y": int(ph),
        "default_font_size": int(cfg.style_main.font_size),
        "font_name": str(cfg.style_main.font_name),
        "inner_bord": float(cfg.style_main.inner_bord),
        "outer_bord": float(cfg.style_main.outer_bord),
        "shadow": float(cfg.style_main.shadow),
        "outer_shadow": float(cfg.style_main.outer_shadow),
        "inner_color": preview_inner_color,
        "outer_color": str(cfg.style_main.outer_color),
        "spacing": float(cfg.style_main.spacing),
        "color_hex": str(color_hex),
        "has_subtitle": has_subtitle,
        "bbox": bbox,
        "placement": placement,
        "anchor_x": int(anchor_x),
        "face_flip_y_thresh": float(cfg.face_flip_y_thresh),
        "sample_text": _DEFAULT_SAMPLE_TEXT,
    }


def _find_sample_preview() -> str:
    app_root = get_app_root()
    for cand in (
        app_root.parent / "test_val_videos" / "user_live" / "pd5id7ZwvjE_cn_preview.mp4",
        app_root.parent / "test_val_videos" / "blind_round2" / "pa8PJMVV2JE_cn_preview.mp4",
        app_root.parent / "test_val_videos" / "blind_round2" / "uCJKeirxUho_cn_preview.mp4",
    ):
        if cand.is_file():
            return str(cand)
    return ""


def _pick_local_video() -> str:
    # 1) Try native tkinter file dialog
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        selected = filedialog.askopenfilename(
            title="选择视频文件",
            filetypes=[("视频文件", "*.mp4 *.mkv *.mov *.webm *.avi"), ("所有文件", "*.*")],
        )
        root.destroy()
        return str(selected or "")
    except Exception:
        pass
    # 2) Fallback: PowerShell Windows Forms OpenFileDialog (works in Python Embeddable!)
    if os.name == "nt":
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$d = New-Object System.Windows.Forms.OpenFileDialog; "
            "$d.Filter = '视频文件|*.mp4;*.mkv;*.mov;*.webm;*.avi|所有文件|*.*'; "
            "$d.Title = '选择视频文件'; "
            "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.FileName }"
        )
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-STA", "-Command", ps],
                capture_output=True, text=True, timeout=120,
            )
            if r.returncode == 0:
                return r.stdout.strip()
        except Exception:
            pass
    return ""


def _update_job(job_id: str, **updates: Any) -> None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            return
        log_msg = updates.pop("log", None)
        if log_msg:
            job["logs"].append(str(log_msg))
            if len(job["logs"]) > 200:
                job["logs"] = job["logs"][-200:]
        job.update(updates)


def _parse_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in ("1", "true", "yes", "on"):
            return True
        if norm in ("0", "false", "no", "off", ""):
            return False
    return default


def _run_job(job_id: str, payload: dict[str, Any], cached_probe: dict[str, Any]) -> None:
    try:
        vp = Path(str(payload.get("video_path", "")).strip().strip('"'))
        if not vp.is_file():
            _update_job(job_id, done=True, error=f"找不到视频文件：{vp}")
            return

        profile_key = str(payload.get("profile") or "flag_chan")
        use_gpu = _parse_bool(payload.get("use_gpu"), True)
        cpu_hq = _parse_bool(payload.get("cpu_high_accuracy"), False)
        tr_mode = str(payload.get("translate") or "gemini_free")
        do_burn = _parse_bool(payload.get("burn"), False)
        use_whisper = _parse_bool(payload.get("whisper_verify"), False)
        whisper_model = str(payload.get("whisper_model") or "auto")
        use_vision_rescue = _parse_bool(payload.get("vision_rescue"), True)

        meta = probe_video(vp)
        orient = "vertical" if meta.height >= meta.width else "horizontal"
        base_cfg = load_profile(profile_key, orientation=orient)
        cfg, hw = apply_hardware_preset(
            base_cfg,
            use_gpu=use_gpu,
            cpu_high_accuracy=bool(cpu_hq),
            probe_result=cached_probe if use_gpu else None,
        )
        applied_fs = _apply_font_size_override(cfg, payload.get("font_size"))
        fs_label = f"{cfg.style_main.font_size}（自定义）" if applied_fs is not None else f"{cfg.style_main.font_size}"
        orient_zh = "竖屏" if orient == "vertical" else "横屏"
        _update_job(
            job_id,
            progress=0.05,
            stage=f"已就绪：{hw['mode_label']}（自动适配{orient_zh}）",
            log=f"[硬件] {hw['message']} ({hw['det_limit_side_len']}px / {hw['sample_fps']}fps / {hw['rec_model']}) | 画幅={meta.width}x{meta.height} ({orient_zh}) | 正文字号={fs_label}",
        )
        det = OnnxDetector(
            cfg.timing.det_model,
            device=cfg.timing.device,
            limit_side_len=cfg.timing.det_limit_side_len,
            det_thresh=cfg.timing.det_thresh,
            box_thresh=cfg.timing.box_thresh,
            unclip_ratio=cfg.timing.unclip_ratio,
            cpu_threads=cfg.timing.cpu_threads,
        )
        rec = OnnxRecognizer(
            cfg.timing.rec_model,
            cfg.timing.rec_dict,
            device=cfg.timing.device,
            cpu_threads=cfg.timing.cpu_threads,
        )

        def _on_prog(frac: float, msg: str) -> None:
            mapped = 0.08 + 0.62 * max(0.0, min(1.0, float(frac)))
            _update_job(job_id, progress=round(mapped, 3), stage=f"正在打轴识别：{msg}")

        op_match = None
        op_phash_match = None
        skip_intervals_ms: list[tuple[int, int]] | None = None
        if cfg.op_templates:
            _update_job(job_id, progress=0.07, stage="正在检测片头 OP…")
            op_match = detect_op_in_video(vp, cfg.op_templates)
            if op_match is not None:
                skip_intervals_ms = [(op_match.start_ms, op_match.end_ms)]
                _update_job(
                    job_id,
                    log=(
                        f"[OP] 命中「{op_match.name}」({op_match.start_ms/1000.0:.2f}s->{op_match.end_ms/1000.0:.2f}s，"
                        f"匹配率 {op_match.match_ratio:.0%})，已跳过该段 OCR 与翻译"
                    ),
                )
        if op_match is None and cfg.op_phash_templates:
            _update_job(job_id, progress=0.07, stage="正在匹配内置片头 OP 指纹…")
            op_phash_match = detect_phash_op_in_video(vp, cfg.op_phash_templates)
            if op_phash_match is not None:
                skip_intervals_ms = [(op_phash_match.start_ms, op_phash_match.end_ms)]
                _update_job(
                    job_id,
                    log=(
                        f"[OP] 命中内置指纹「{op_phash_match.name}」({op_phash_match.start_ms/1000.0:.2f}s->{op_phash_match.end_ms/1000.0:.2f}s，"
                        f"距离={op_phash_match.hamming_dist}，共 {len(op_phash_match.script)} 句歌词轴)"
                    ),
                )

        t0 = time.perf_counter()
        tracks, tel = run_det_track(
            vp,
            cfg,
            detector=det,
            recognizer=rec,
            on_progress=_on_prog,
            skip_intervals_ms=skip_intervals_ms,
        )
        if op_phash_match is not None:
            tracks.extend(build_op_tracks(op_phash_match, meta.duration_ms))
            tracks.sort(key=lambda t: (t.start_ms, t.bbox[1], t.bbox[0]))
        layout_tracks(tracks, meta, cfg)
        dt = time.perf_counter() - t0
        active = [t for t in tracks if t.kind != "decor"]
        trans_cnt = sum(1 for t in active if t.kind == "transition")
        op_cnt = sum(1 for t in active if t.kind == "op")
        extra_tag = f" | OP={op_cnt} | 转场={trans_cnt}" if (op_cnt or trans_cnt) else ""
        _update_job(
            job_id,
            progress=0.74,
            stage=f"打轴完成（{len(active)} 条，{tel['speed_x']:.2f}×）",
            log=f"[打轴] 耗时 {dt:.2f}s ({tel['speed_x']:.2f}x) | 轨数={len(active)}{extra_tag} | 后端={tel['det_provider']}/{tel['rec_provider']}",
        )

        out_dir = vp.parent
        stem = vp.stem
        outputs: list[str] = []

        audio_rep: Any = None
        audio_rep_dict: dict[str, Any] | None = None
        if use_whisper:
            _update_job(job_id, progress=0.75, stage="正在运行 Whisper 语音校验…")
            tracks, audio_rep = verify_tracks_with_whisper(
                vp,
                tracks,
                model_size=whisper_model,
                device=("cpu" if not use_gpu else "auto"),
                skip_intervals_ms=skip_intervals_ms,
                on_progress=lambda frac, msg: _update_job(
                    job_id,
                    progress=round(0.74 + 0.04 * max(0.0, min(1.0, float(frac))), 3),
                    stage=msg,
                ),
            )
            audio_rep_dict = _build_audio_verify_ui_payload(tracks, audio_rep)
            av_txt = out_dir / f"{stem}_audio_verify.txt"
            write_audio_verify_report(tracks, audio_rep, av_txt)
            outputs.append(str(av_txt))
            if audio_rep.enabled:
                _update_job(
                    job_id,
                    log=(
                        f"[语音] Whisper ({audio_rep.model}/{audio_rep.device}) {audio_rep.elapsed_sec:.2f}s "
                        f"| 匹配={audio_rep.matched} | 分歧={audio_rep.mismatched} "
                        f"| 无声={audio_rep.silent} | 疑似漏轴={len(audio_rep.missed_segments)} -> {av_txt.name}"
                    ),
                )
            else:
                _update_job(job_id, log=f"[语音] 跳过：{audio_rep.error}")

        def _fmt_asr_tag(t: Any) -> str:
            if t.asr_status == "match":
                return " [ASR✓]"
            if t.asr_status == "mismatch":
                return f" [ASR? {t.asr_text}]"
            if t.asr_status == "silent":
                return " [无声]"
            return ""

        jp_master = out_dir / f"{stem}.jp.master.ass"
        jp_final = out_dir / f"{stem}.jp.final.ass"
        ocr_txt = out_dir / f"{stem}_ocr.txt"
        write_master_ass(tracks, meta, cfg, jp_master)
        embed_multiborder(jp_master, cfg, jp_final)
        ocr_txt.write_text(
            "\n".join(
                f"[{t.start_ms/1000.0:6.2f}s->{t.end_ms/1000.0:6.2f}s] ({t.kind} | {t.speaker_style} {t.color_hex} conf={t.ocr_conf:.2f}){_fmt_asr_tag(t)} {t.jp_text or t.cn_text}"
                for t in active
            ) + "\n",
            encoding="utf-8",
        )
        outputs.extend([str(jp_final), str(ocr_txt)])

        burn_ass = jp_final
        burn_out = out_dir / f"{stem}_ocr_preview.mp4"
        translation_gate: dict[str, Any] | None = None
        if tr_mode == "web_prompt":
            prompt_txt = out_dir / f"{stem}_prompt_pack.txt"
            export_web_prompt_pack(tracks, cfg, out_path=prompt_txt)
            outputs.append(str(prompt_txt))
            _update_job(job_id, progress=0.84, stage="已导出免 Key 网页翻译包", log=f"[翻译] 已导出 {prompt_txt.name}")
        elif tr_mode == "gemini_free":
            app_root = get_app_root()
            env_path = app_root / ".env"
            inline_key = str(payload.get("gemini_api_key") or "").strip()
            if inline_key:
                _save_custom_gemini_key(inline_key)
                effective_key: str | None = inline_key
                key_label = "自定义 Key"
            else:
                saved_custom = _read_env_file_key(app_root / ".env.local")
                effective_key = saved_custom if saved_custom else None
                key_label = "自定义 Key" if saved_custom else "默认 Key"
            _update_job(
                job_id,
                progress=0.78,
                stage="正在调用免费 Gemini 翻译…",
                log=f"[翻译] 开始调用免费 Gemini 链（使用{key_label}）…",
            )
            _, tr_tel = translate_tracks(tracks, cfg, provider="gemini_free", env_path=env_path, api_key=effective_key)
            for _ in range(2):
                missing = [t for t in tracks if t.kind not in ("decor", "op") and (t.jp_text or "").strip() and not t.cn_text.strip()]
                if not missing:
                    break
                time.sleep(2.0)
                translate_tracks(missing, cfg, provider="gemini_free", env_path=env_path, api_key=effective_key)
            vr_rep_dict: dict[str, Any] | None = None
            if use_vision_rescue:
                _update_job(job_id, progress=0.83, stage="正在进行多模态可疑帧视觉复核…")
                gate_pre = evaluate_translation_gate(tracks)
                tracks, vr_rep = run_vision_rescue(
                    vp,
                    tracks,
                    meta,
                    cfg,
                    audio_rep=audio_rep,
                    suspect_ids=tr_tel.get("suspect_ids"),
                    gate_defect_ids=gate_pre["defect_ids"],
                    env_path=env_path,
                    api_key=effective_key,
                )
                vr_rep_dict = vr_rep.to_dict()
                if vr_rep.frames_sent > 0:
                    _update_job(
                        job_id,
                        log=(
                            f"[视觉复核] ({vr_rep.model or '降级'}) {vr_rep.frames_sent}帧/{vr_rep.batches}批 {vr_rep.elapsed_sec:.2f}s "
                            f"| 改={vr_rep.tracks_fixed} | 删={vr_rep.tracks_dropped} "
                            f"| 补捞={vr_rep.missed_rescued} | 消警={vr_rep.missed_dismissed} | 校色={vr_rep.colors_reassigned}"
                            + (f" | 错误={vr_rep.error}" if vr_rep.error else "")
                        ),
                    )
                if (vr_rep.tracks_fixed + vr_rep.tracks_dropped + vr_rep.missed_rescued + vr_rep.colors_reassigned + vr_rep.missed_dismissed) > 0:
                    active = [t for t in tracks if t.kind != "decor"]
                    layout_tracks(tracks, meta, cfg)
                    write_master_ass(tracks, meta, cfg, jp_master)
                    embed_multiborder(jp_master, cfg, jp_final)
                    ocr_txt.write_text(
                        "\n".join(
                            f"[{t.start_ms/1000.0:6.2f}s->{t.end_ms/1000.0:6.2f}s] ({t.kind} | {t.speaker_style} {t.color_hex} conf={t.ocr_conf:.2f}){_fmt_asr_tag(t)} {t.jp_text}"
                            for t in active
                        ) + "\n",
                        encoding="utf-8",
                    )
                    if audio_rep is not None:
                        audio_rep_dict = _build_audio_verify_ui_payload(tracks, audio_rep)
                        write_audio_verify_report(tracks, audio_rep, av_txt)
            layout_tracks(tracks, meta, cfg)
            translation_gate = evaluate_translation_gate(tracks)
            is_draft = not translation_gate["passed"]
            if is_draft:
                cn_master = out_dir / f"{stem}.cn.draft.master.ass"
                cn_final = out_dir / f"{stem}.cn.draft.ass"
                burn_out = out_dir / f"{stem}_cn_draft_preview.mp4"
            else:
                cn_master = out_dir / f"{stem}.cn.master.ass"
                cn_final = out_dir / f"{stem}.cn.final.ass"
                burn_out = out_dir / f"{stem}_cn_preview.mp4"
            tr_txt = out_dir / f"{stem}_translated.txt"
            write_master_ass(tracks, meta, cfg, cn_master)
            embed_multiborder(cn_master, cfg, cn_final)
            tr_header = (
                f"# [DRAFT] 缺译 {translation_gate['missing_count']} 条：{', '.join(translation_gate['missing_ids'][:15])} | "
                f"缺陷 {len(translation_gate['defect_ids'])} 条：{', '.join(translation_gate['defect_ids'][:15])}\n"
                if is_draft
                else ""
            )
            tr_txt.write_text(
                tr_header
                + "\n".join(
                    f"[{t.start_ms/1000.0:6.2f}s->{t.end_ms/1000.0:6.2f}s] ({t.kind} | {t.speaker_style} {t.color_hex}) {t.jp_text or '[OP模板]'}  =>  {t.cn_text}"
                    for t in active
                ) + "\n",
                encoding="utf-8",
            )
            matched = sum(1 for t in active if t.cn_text.strip())
            outputs.extend([str(cn_final), str(tr_txt)])
            burn_ass = cn_final
            if is_draft:
                _update_job(
                    job_id,
                    progress=0.86,
                    stage=f"翻译草稿（缺译 {translation_gate['missing_count']} / 缺陷 {len(translation_gate['defect_ids'])}）",
                    log=f"[翻译警告] 草稿模式：缺译 {translation_gate['missing_count']} / 缺陷 {len(translation_gate['defect_ids'])}，已输出 {cn_final.name}（未覆盖 .cn.final.ass）",
                )
            else:
                _update_job(
                    job_id,
                    progress=0.86,
                    stage=f"翻译完成（{matched}/{len(active)}）",
                    log=f"[翻译] 免费 Gemini 完成：{matched}/{len(active)} ({tr_tel['elapsed_sec']}s)",
                )

        tracks_json = out_dir / f"{stem}.tracks.json"
        compact_av = (
            {k: v for k, v in audio_rep_dict.items() if k != "flagged_tracks"}
            if audio_rep_dict is not None
            else None
        )
        export_tracks_json(tracks, meta, cfg, tracks_json, audio_verify=compact_av)
        outputs.append(str(tracks_json))

        preview_mp4 = ""
        if do_burn:
            if op_match is not None and op_match.finished_video and Path(op_match.finished_video).is_file():
                _update_job(
                    job_id,
                    progress=0.90,
                    stage=f"正在压制并用成品 OP 替换（{op_match.start_ms/1000.0:.1f}s–{op_match.end_ms/1000.0:.1f}s）…",
                    log=f"[压制] ffmpeg 无缝替换 OP「{op_match.name}」-> {burn_out.name}",
                )
                burn_with_op_replacement(vp, burn_ass, burn_out, op_match)
            else:
                _update_job(job_id, progress=0.90, stage=f"正在压制预览成片 {burn_out.name} …", log=f"[压制] ffmpeg -> {burn_out.name}")
                _burn_preview(vp, burn_ass, burn_out)
            outputs.append(str(burn_out))
            preview_mp4 = str(burn_out)
            _update_job(job_id, log=f"[完成] 已生成预览：{burn_out.name}")

        summary: dict[str, Any] = {"tracks": len(active), "speed_x": tel["speed_x"], "elapsed_sec": round(dt, 2)}
        if translation_gate is not None:
            summary["translation_gate"] = translation_gate
        if audio_rep_dict is not None:
            summary["audio_verify"] = audio_rep_dict
        if tr_mode == "gemini_free" and vr_rep_dict is not None:
            summary["vision_rescue"] = vr_rep_dict
        if op_match is not None:
            summary["op_hit"] = {
                "name": op_match.name,
                "start_ms": op_match.start_ms,
                "end_ms": op_match.end_ms,
                "replaced": bool(op_match.finished_video and Path(op_match.finished_video).is_file() and do_burn),
            }
        elif op_phash_match is not None:
            summary["op_hit"] = {
                "name": op_phash_match.name,
                "start_ms": op_phash_match.start_ms,
                "end_ms": op_phash_match.end_ms,
                "replaced": False,
                "builtin_script_lines": len(op_phash_match.script),
            }
        _update_job(
            job_id,
            progress=1.0,
            stage=f"全部完成（共 {len(active)} 条字幕，{dt:.1f}s）",
            done=True,
            outputs=outputs,
            preview_mp4=preview_mp4,
            summary=summary,
        )
    except Exception as exc:
        _update_job(job_id, done=True, error=str(exc), log=f"[错误] {type(exc).__name__}: {exc}")


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that avoids silent Windows double-bind and silences client aborts."""

    allow_reuse_address = os.name != "nt"

    def handle_error(self, request: Any, client_address: Any) -> None:
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)


def create_ui_server(host: str = "127.0.0.1", port: int = 18765) -> ThreadingHTTPServer:
    probe_cache = _gather_probe_info()
    probe_cache["sample_preview"] = _find_sample_preview()
    _preview_det_lock = threading.Lock()
    _preview_det_holder: dict[str, Any] = {"det": None, "failed": False}

    def _get_preview_detector() -> OnnxDetector | None:
        if _preview_det_holder["det"] is not None:
            return _preview_det_holder["det"]
        if _preview_det_holder["failed"]:
            return None
        det_path = default_det_model()
        if not det_path or not Path(det_path).is_file():
            _preview_det_holder["failed"] = True
            return None
        device = str(probe_cache.get("backend") or "cpu") if probe_cache.get("gpu_available") else "cpu"
        try:
            det = OnnxDetector(
                det_path,
                device=device,
                limit_side_len=640,
                det_thresh=0.20,
                box_thresh=0.28,
            )
            _preview_det_holder["det"] = det
            return det
        except Exception:
            _preview_det_holder["failed"] = True
            return None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, obj: Any, status: int = 200) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path in ("/", "/index.html"):
                raw = _UI_HTML_PATH.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)
                return

            if parsed.path == "/api/probe":
                self._send_json(
                    dict(
                        probe_cache,
                        profiles=list_profiles(),
                        profile_items=list_profile_summaries(),
                        gemini_key=_get_gemini_key_status(),
                    )
                )
                return

            if parsed.path == "/api/profiles":
                self._send_json({"profiles": list_profile_summaries()})
                return

            if parsed.path == "/api/font":
                font_path = _resolve_preview_font_path()
                if font_path is None:
                    self.send_error(HTTPStatus.NOT_FOUND, "font not found")
                    return
                raw = font_path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "font/ttf")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
                return

            if parsed.path == "/api/status":
                qs = urllib.parse.parse_qs(parsed.query)
                jid = (qs.get("job_id") or [""])[0]
                with _JOBS_LOCK:
                    job = _JOBS.get(jid)
                    if not job:
                        self._send_json({"error": "job not found"}, status=404)
                        return
                    self._send_json(dict(job))
                return

            if parsed.path == "/api/media":
                qs = urllib.parse.parse_qs(parsed.query)
                raw_path = (qs.get("path") or [""])[0]
                p = Path(raw_path)
                if not p.is_file() or p.suffix.lower() not in _MEDIA_EXTS:
                    self.send_error(HTTPStatus.NOT_FOUND, "media not found")
                    return
                size = p.stat().st_size
                ctype = mimetypes.guess_type(str(p))[0] or "video/mp4"
                range_hdr = self.headers.get("Range")
                start, end = 0, size - 1
                status = 200
                if range_hdr and range_hdr.startswith("bytes="):
                    rng = range_hdr.replace("bytes=", "").split(",")[0].strip()
                    s_part, e_part = rng.split("-", 1)
                    if s_part:
                        start = int(s_part)
                    if e_part:
                        end = min(size - 1, int(e_part))
                    if start >= size or start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.end_headers()
                        return
                    status = 206
                length = end - start + 1
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(length))
                if status == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                with open(p, "rb") as f:
                    f.seek(start)
                    rem = length
                    while rem > 0:
                        chunk = f.read(min(65536, rem))
                        if not chunk:
                            break
                        try:
                            self.wfile.write(chunk)
                        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                            break
                        rem -= len(chunk)
                return

            self.send_error(HTTPStatus.NOT_FOUND, "not found")

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/api/profiles":
                body = self._read_json()
                try:
                    saved = save_profile_editable(body)
                except (ValueError, FileNotFoundError) as exc:
                    self._send_json({"error": str(exc)}, status=400)
                    return
                self._send_json({"ok": True, "profile": saved, "profiles": list_profile_summaries()})
                return

            if parsed.path == "/api/profiles/delete":
                body = self._read_json()
                try:
                    delete_custom_profile(str(body.get("key") or ""))
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, status=400)
                    return
                self._send_json({"ok": True, "profiles": list_profile_summaries()})
                return

            if parsed.path == "/api/gemini-key":
                body = self._read_json()
                try:
                    status = _save_custom_gemini_key(body.get("api_key", ""))
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, status=400)
                    return
                self._send_json({"ok": True, "gemini_key": status})
                return

            if parsed.path == "/api/pick-file":
                self._send_json({"path": _pick_local_video()})
                return

            if parsed.path == "/api/preview-frame":
                body = self._read_json()
                try:
                    seed = int(body.get("seed") or 0)
                except (TypeError, ValueError):
                    seed = 0
                raw_exc = body.get("exclude_sec")
                exclude_sec: float | None = None
                if raw_exc is not None and raw_exc != "":
                    try:
                        exclude_sec = float(raw_exc)
                    except (TypeError, ValueError):
                        exclude_sec = None
                try:
                    with _preview_det_lock:
                        det = _get_preview_detector()
                        payload = _capture_subtitle_preview_frame(
                            str(body.get("video_path") or ""),
                            str(body.get("profile") or "flag_chan"),
                            det,
                            seed=seed,
                            exclude_sec=exclude_sec,
                        )
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, status=400)
                    return
                except Exception as exc:
                    self._send_json({"error": f"截取预览帧失败：{exc}"}, status=500)
                    return
                self._send_json(payload)
                return

            if parsed.path == "/api/upload":
                qs = urllib.parse.parse_qs(parsed.query)
                raw_name = (qs.get("filename") or [""])[0] or urllib.parse.unquote(self.headers.get("X-Filename") or "")
                clean_name, suffix = _sanitize_upload_filename(raw_name)
                if not clean_name or suffix not in _MEDIA_EXTS:
                    self._send_json({"error": "仅支持 mp4 / mkv / mov / webm / avi 视频文件"}, status=400)
                    return
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    length = 0
                if length <= 0:
                    self._send_json({"error": "上传文件为空"}, status=400)
                    return
                if length > _MAX_UPLOAD_BYTES:
                    self._send_json({"error": "视频文件超过 2GB 限制，请直接点浏览文件选择本地路径"}, status=413)
                    return
                drop_dir = get_app_root() / "dropped_videos"
                drop_dir.mkdir(parents=True, exist_ok=True)
                tmp_path = drop_dir / f".{uuid.uuid4().hex}.part"
                written = 0
                try:
                    with open(tmp_path, "wb") as f:
                        rem = length
                        while rem > 0:
                            chunk = self.rfile.read(min(65536, rem))
                            if not chunk:
                                break
                            f.write(chunk)
                            rem -= len(chunk)
                            written += len(chunk)
                    if written <= 0:
                        tmp_path.unlink(missing_ok=True)
                        self._send_json({"error": "上传文件为空"}, status=400)
                        return
                    dst = drop_dir / clean_name
                    try:
                        os.replace(tmp_path, dst)
                    except PermissionError:
                        dst = drop_dir / f"{Path(clean_name).stem}_{uuid.uuid4().hex[:6]}{suffix}"
                        os.replace(tmp_path, dst)
                except Exception as exc:
                    tmp_path.unlink(missing_ok=True)
                    self._send_json({"error": f"导入失败：{exc}"}, status=500)
                    return
                self._send_json({"path": str(dst.resolve()), "filename": dst.name, "size": written})
                return

            if parsed.path == "/api/open-folder":
                body = self._read_json()
                p = Path(str(body.get("path", "")))
                if os.name == "nt" and p.exists():
                    if p.is_file():
                        subprocess.Popen(["explorer", f"/select,{p}"])
                    else:
                        subprocess.Popen(["explorer", str(p)])
                self._send_json({"ok": True})
                return

            if parsed.path == "/api/run":
                body = self._read_json()
                jid = uuid.uuid4().hex[:10]
                with _JOBS_LOCK:
                    _JOBS[jid] = {
                        "job_id": jid,
                        "progress": 0.02,
                        "stage": "正在排队…",
                        "logs": [],
                        "done": False,
                        "error": "",
                        "outputs": [],
                        "preview_mp4": "",
                        "summary": {},
                    }
                th = threading.Thread(target=_run_job, args=(jid, body, probe_cache), daemon=True)
                th.start()
                self._send_json({"job_id": jid})
                return

            self.send_error(HTTPStatus.NOT_FOUND, "not found")

    try:
        return _QuietThreadingHTTPServer((host, port), Handler)
    except OSError:
        return _QuietThreadingHTTPServer((host, 0), Handler)


def _is_existing_ui_server(host: str, port: int, timeout: float = 0.6) -> bool:
    if port <= 0:
        return False
    url = f"http://{host}:{port}/api/probe"
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return False
            data = json.loads(resp.read().decode("utf-8"))
        return isinstance(data, dict) and "gpu_available" in data and "profiles" in data
    except Exception:
        return False


def _open_app_window(url: str) -> None:
    if os.name == "nt":
        for browser in (
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        ):
            if Path(browser).is_file():
                try:
                    subprocess.Popen(
                        [browser, f"--app={url}", "--window-size=1140,780", "--disable-extensions"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    return
                except Exception:
                    pass
    webbrowser.open_new_tab(url)


def _open_in_browser(url: str, app_window: bool = False) -> None:
    if app_window:
        _open_app_window(url)
        return
    try:
        if webbrowser.open_new_tab(url):
            return
    except Exception:
        pass
    if os.name == "nt":
        try:
            os.startfile(url)  # type: ignore[attr-defined]
            return
        except Exception:
            pass
    webbrowser.open(url)


def launch_ui(
    host: str = "127.0.0.1",
    port: int = 18765,
    open_window: bool = True,
    app_window: bool = False,
) -> int:
    if port > 0 and _is_existing_ui_server(host, port):
        url = f"http://{host}:{port}"
        print(f"AutoSubtitle v2 已在运行，直接打开：{url}", flush=True)
        if open_window:
            _open_in_browser(url, app_window=app_window)
        return 0

    srv = create_ui_server(host, port)
    actual_port = srv.server_address[1]
    url = f"http://{host}:{actual_port}"
    print(f"AutoSubtitle v2 界面已启动：{url}", flush=True)
    print("提示：请保持此黑框窗口开启，关闭本窗口将停止本地打轴服务。", flush=True)
    if open_window:
        threading.Timer(0.25, _open_in_browser, args=(url, app_window)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0
