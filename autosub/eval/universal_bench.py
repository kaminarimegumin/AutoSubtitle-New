# -*- coding: utf-8 -*-
"""Multi-genre zero-LLM universal benchmark harness for feeding & tuning `_universal_base`."""
from __future__ import annotations

import json
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from autosub.config.auto_profile import auto_generate_profile
from autosub.config.profiles import load_profile
from autosub.core.color import contrast_ratio, ensure_readable_outline, hex_to_rgb, relative_luminance
from autosub.core.layout import layout_tracks
from autosub.core.profiler import ResourceMonitor
from autosub.core.video_io import probe_video
from autosub.timing.det_track import run_det_track
from autosub.timing.ocr_runtime import OnnxDetector, OnnxRecognizer


@dataclass
class VideoBenchResult:
    video_name: str
    genre: str
    profile_used: str
    duration_sec: float
    total_sec: float
    speed_x: float
    peak_ram_mb: float
    peak_vram_mb: float
    dialogue_count: int
    title_count: int
    card_count: int
    note_count: int
    speaker_clusters: int
    speaker_hexes: list[str]
    low_conf_count: int
    auto_profile_sec: float
    color_mode_counts: dict[str, int] = field(default_factory=dict)
    raw_low_contrast_count: int = 0
    low_contrast_count: int = 0
    render_collision_count: int = 0
    colored_note_count: int = 0


def compute_contrast_counts(tracks: list, default_outline_hex: str) -> tuple[int, int]:
    """Return (raw_low_contrast_before_guard, low_contrast_after_guard)."""
    raw_bad = 0
    after_bad = 0
    for t in tracks:
        if t.kind not in ("dialogue", "card") or t.color_mode in ("white_core_ring", "black_core_ring"):
            continue
        raw_out = t.outline_hex or default_outline_hex
        f_rgb = hex_to_rgb(t.color_hex)
        fl = relative_luminance(f_rgb)
        r_rgb = hex_to_rgb(raw_out)
        rl = relative_luminance(r_rgb)
        rcr = contrast_ratio(f_rgb, r_rgb)
        if ((fl < 0.08 and rl < 0.08) or (fl > 0.78 and rl > 0.78)) and rcr < 2.2:
            raw_bad += 1
        safe_out = ensure_readable_outline(t.color_hex, raw_out)
        s_rgb = hex_to_rgb(safe_out)
        sl = relative_luminance(s_rgb)
        scr = contrast_ratio(f_rgb, s_rgb)
        if ((fl < 0.08 and sl < 0.08) or (fl > 0.78 and sl > 0.78)) and scr < 2.2:
            after_bad += 1
    return raw_bad, after_bad


def benchmark_video_corpus(
    items: list[dict[str, Any]],
    *,
    device: str = "auto",
    out_json: str | Path | None = None,
) -> dict[str, Any]:
    """Run a multi-video benchmark corpus reusing a single GPU/CPU Det+Rec pair (0 LLM calls).

    Each item must contain:
      - `path`: video file path
      - `genre`: short category label (e.g. "manga_vertical", "horiz_variety", "white_anime")
      - `profile`: "auto" (runs `auto_generate_profile`) OR a profile key / `.json` path
    """
    t0 = time.perf_counter()
    base_cfg = load_profile("_universal_base")
    det = OnnxDetector(
        base_cfg.timing.det_model,
        device=device,
        limit_side_len=base_cfg.timing.det_limit_side_len,
        det_thresh=base_cfg.timing.det_thresh,
        box_thresh=base_cfg.timing.box_thresh,
        unclip_ratio=base_cfg.timing.unclip_ratio,
        cpu_threads=base_cfg.timing.cpu_threads,
    )
    det.warmup(h=960, w=544)
    rec = OnnxRecognizer(
        base_cfg.timing.rec_model,
        base_cfg.timing.rec_dict,
        device=device,
        cpu_threads=base_cfg.timing.cpu_threads,
    )

    results: list[VideoBenchResult] = []
    skipped: list[str] = []
    for item in items:
        vp = Path(item["path"])
        genre = str(item.get("genre", "unknown"))
        prof_spec = str(item.get("profile", "auto"))
        if not vp.exists():
            skipped.append(str(vp))
            continue

        auto_sec = 0.0
        if prof_spec == "auto":
            cfg, rep = auto_generate_profile(
                vp,
                profile_key=f"auto_{vp.stem}",
                display_name=f"Auto · {vp.stem}",
                detector=det,
                device=device,
            )
            auto_sec = rep.elapsed_sec
            profile_used = f"auto({rep.outline_preset}/{rep.color_policy})"
        else:
            cfg = load_profile(prof_spec)
            profile_used = cfg.profile_key

        meta = probe_video(vp)
        with ResourceMonitor(track_gpu=(device != "cpu"), sample_interval_sec=0.1) as mon:
            tracks, tel = run_det_track(vp, cfg, detector=det, recognizer=rec)
            layout_tracks(tracks, meta, cfg)
        res_s = mon.summary()

        ck = tel["counts_by_kind"]
        sp_cnt = Counter(
            (t.speaker_style, t.color_hex) for t in tracks if t.kind in ("dialogue", "card")
        )
        low_conf = sum(1 for t in tracks if t.kind == "dialogue" and t.ocr_conf < 0.80)
        mode_cnt = dict(Counter(t.color_mode for t in tracks if t.kind in ("dialogue", "card", "note")))
        colored_notes = sum(
            1 for t in tracks
            if t.kind == "note"
            and t.color_mode != "uncolored"
            and t.color_hex.upper() != "#FFFFFF"
            and (t.asr_status == "match" or t.color_conf >= 0.45)
        )
        raw_low_contrast, low_contrast = compute_contrast_counts(tracks, cfg.style_main.inner_color)
        render_cols = 0
        pos_tracks = [t for t in tracks if t.kind != "decor" and t.pos_x is not None and t.pos_y is not None]
        pw, _ph = cfg.reference_resolution
        x_lim = int(round(0.42 * pw))
        y_lim = max(24, int(round(cfg.style_main.font_size * 0.72)))
        for idx_a in range(len(pos_tracks)):
            ta = pos_tracks[idx_a]
            for idx_b in range(idx_a + 1, len(pos_tracks)):
                tb = pos_tracks[idx_b]
                if min(ta.end_ms, tb.end_ms) - max(ta.start_ms, tb.start_ms) < 120:
                    continue
                if abs(int(ta.pos_x) - int(tb.pos_x)) < x_lim and abs(int(ta.pos_y) - int(tb.pos_y)) < y_lim:
                    render_cols += 1
        results.append(
            VideoBenchResult(
                video_name=vp.name,
                genre=genre,
                profile_used=profile_used,
                duration_sec=round(meta.duration_ms / 1000.0, 2),
                total_sec=round(float(tel["total_sec"]), 2),
                speed_x=round(float(tel["speed_x"]), 2),
                peak_ram_mb=round(float(res_s.get("peak_rss_mb", 0.0)), 1),
                peak_vram_mb=round(float(res_s.get("peak_vram_mb", 0.0)), 1),
                dialogue_count=int(ck.get("dialogue", 0)),
                title_count=int(ck.get("title", 0)),
                card_count=int(ck.get("card", 0)),
                note_count=int(ck.get("note", 0)),
                speaker_clusters=len(sp_cnt),
                speaker_hexes=[hx for (_, hx), _ in sp_cnt.most_common()],
                low_conf_count=low_conf,
                auto_profile_sec=round(auto_sec, 2),
                color_mode_counts=mode_cnt,
                raw_low_contrast_count=raw_low_contrast,
                low_contrast_count=low_contrast,
                render_collision_count=render_cols,
                colored_note_count=colored_notes,
            )
        )

    by_genre: dict[str, dict[str, Any]] = {}
    for r in results:
        g = by_genre.setdefault(
            r.genre,
            {
                "videos": 0,
                "duration_sec": 0.0,
                "total_sec": 0.0,
                "dialogues": 0,
                "notes": 0,
                "low_conf": 0,
            },
        )
        g["videos"] += 1
        g["duration_sec"] = round(g["duration_sec"] + r.duration_sec, 2)
        g["total_sec"] = round(g["total_sec"] + r.total_sec, 2)
        g["dialogues"] += r.dialogue_count
        g["notes"] += r.note_count
        g["low_conf"] += r.low_conf_count

    for g in by_genre.values():
        g["speed_x"] = round(g["duration_sec"] / max(0.01, g["total_sec"]), 2)

    payload: dict[str, Any] = {
        "schema": "autosub.universal_bench.v1",
        "det_provider": getattr(det, "provider", "unknown"),
        "rec_provider": getattr(rec, "provider", "unknown"),
        "videos_run": len(results),
        "skipped": skipped,
        "elapsed_sec": round(time.perf_counter() - t0, 2),
        "by_genre": by_genre,
        "results": [asdict(r) for r in results],
    }
    if out_json is not None:
        out_p = Path(out_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload
