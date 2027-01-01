# -*- coding: utf-8 -*-
"""Raw-OP multi-frame visual fingerprint matcher & seamless finished-OP ffmpeg splicer.

Workflow:
1. User registers a raw OP clip (`raw_video`, used strictly for matching) and an optional
   finished OP clip (`finished_video`, used to replace the matched segment during burn).
2. Both clips are matched via 2 fps 64-bit dHash + normalized luma vector diagonal voting
   (cross-resolution, cross-FPS, flash/flat-frame resistant, zero LLM / zero ONNX).
3. Start boundary is refined within ±600ms against 3 non-flat anchors.
4. During video burn, `[0, op_start]` and `[op_end, end]` have the main `.ass` applied on
   the original timeline, then `finished_video` is spliced in seamlessly via `filter_complex`.
"""
from __future__ import annotations

import json
import subprocess
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from autosub.config.schema import OpPhashTemplate, OpScriptLine, OpTemplate
from autosub.core.models import Track
from autosub.runtime_paths import get_app_root, resolve_binary

_SIG_CACHE_VERSION = 1
_SIG_SAMPLE_FPS = 2.0
_VOTE_BIN_MS = 500
_HAMMING_HIT_THRESH = 10
_COS_HIT_THRESH = 0.72
_MIN_MATCH_RATIO = 0.65
_MAX_MEAN_HAMMING = 9.0
_FLAT_LUMA_STD = 12.0


@dataclass
class OpMatch:
    name: str
    raw_video: str
    finished_video: str
    start_ms: int
    end_ms: int
    raw_duration_ms: int
    finished_duration_ms: int
    match_ratio: float
    mean_hamming: float


@dataclass
class OpPhashMatch:
    name: str
    start_ms: int
    end_ms: int
    start_frame: int
    hamming_dist: int
    skip_sec: float
    script: list[OpScriptLine]


def phash_u64(bgr: np.ndarray) -> int:
    """Exact legacy/v1 8x8 DCT perceptual hash (INTER_CUBIC, mean includes DC)."""
    small = cv2.resize(bgr, (8, 8), interpolation=cv2.INTER_CUBIC)
    if small.ndim == 3:
        small = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    dct = cv2.dct(small.astype(np.float32))[:8, :8]
    avg = float(dct.mean())
    bits = 0
    for v in dct.flatten():
        bits = (bits << 1) | (1 if float(v) > avg else 0)
    return bits


def phash_from_bits(bits: str) -> int:
    clean = "".join(str(bits or "").split())
    if len(clean) != 64 or any(ch not in ("0", "1") for ch in clean):
        raise ValueError(f"Invalid 64-bit pHash string (len={len(clean)})")
    return int(clean, 2)


def detect_phash_op_in_video(
    video_path: str | Path,
    templates: list[OpPhashTemplate] | None,
) -> OpPhashMatch | None:
    """Detect built-in legacy-compatible single-frame pHash OP templates (FPS-independent skip_sec)."""
    if not templates:
        return None
    valid: list[tuple[OpPhashTemplate, int]] = []
    for tpl in templates:
        clean = "".join(str(tpl.phash_bits or "").split())
        if len(clean) != 64 or any(ch not in ("0", "1") for ch in clean):
            continue
        valid.append((tpl, int(clean, 2)))
    if not valid:
        return None

    target_p = Path(video_path)
    cap = cv2.VideoCapture(str(target_p))
    if not cap.isOpened():
        return None
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
        if fps <= 0:
            fps = 24.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        duration_ms = int(round(total_frames * 1000.0 / fps)) if total_frames > 0 else 0
        max_scan_sec = max(float(tpl.scan_max_sec or 180.0) for tpl, _ in valid)
        max_frame = int(round(max_scan_sec * fps))
        if total_frames > 0:
            max_frame = min(max_frame, total_frames - 1)
        step = max(1, int(round(fps / 12.0)))
        grace_frames = int(round(fps * 1.5))

        tpl_limits = [(tpl, target, int(round(float(tpl.scan_max_sec or 180.0) * fps))) for tpl, target in valid]
        first_hits: dict[int, tuple[int, int]] = {}  # tpl_idx -> (fidx, dist)
        earliest_hit_frame: int | None = None

        fidx = 0
        while fidx <= max_frame:
            if earliest_hit_frame is not None and fidx > earliest_hit_frame + grace_frames:
                break
            if fidx % step != 0:
                if not cap.grab():
                    break
                fidx += 1
                continue
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            h = phash_u64(frame)
            for ti, (tpl, target, lim_f) in enumerate(tpl_limits):
                if ti in first_hits or fidx > lim_f:
                    continue
                dist = (h ^ target).bit_count()
                if dist <= int(tpl.match_threshold):
                    first_hits[ti] = (fidx, dist)
                    if earliest_hit_frame is None or fidx < earliest_hit_frame:
                        earliest_hit_frame = fidx
            fidx += 1

        if not first_hits or earliest_hit_frame is None:
            return None

        # Earliest match wins outside the 1.5s grace window (e.g., 新OP-长 header beats 新OP-短 ~24s later).
        # Within the 1.5s window, prefer longer OP templates first (e.g. 新OP-长 over 新OP-短), then lowest dist, earliest frame, template order.
        near_cands = [
            (-float(tpl_limits[ti][0].skip_sec), dist, hf, ti)
            for ti, (hf, dist) in first_hits.items()
            if hf <= earliest_hit_frame + grace_frames
        ]
        near_cands.sort()
        _, win_dist, win_coarse_f, win_ti = near_cands[0]
        win_tpl, win_target, _ = tpl_limits[win_ti]

        # Exact 1-frame rewind refinement to find the first matching frame
        seek_start = max(0, win_coarse_f - int(round(fps * 0.8)))
        seek_end = win_coarse_f + int(round(fps * 0.3))
        if total_frames > 0:
            seek_end = min(seek_end, total_frames - 1)
        cap.set(cv2.CAP_PROP_POS_FRAMES, seek_start)
        start_frame = win_coarse_f
        best_dist = win_dist
        cur_f = seek_start
        while cur_f <= seek_end:
            ok, fr = cap.read()
            if not ok or fr is None:
                break
            d = (phash_u64(fr) ^ win_target).bit_count()
            if d <= int(win_tpl.match_threshold):
                start_frame = cur_f
                best_dist = d
                break
            cur_f += 1
    finally:
        cap.release()

    start_ms = int(round(start_frame * 1000.0 / fps))
    eff_skip_sec = max(
        float(win_tpl.skip_sec),
        max((float(ln.end_sec) for ln in win_tpl.script), default=0.0),
    )
    end_ms = start_ms + int(round(eff_skip_sec * 1000.0))
    if duration_ms > 0:
        end_ms = min(duration_ms, end_ms)
    return OpPhashMatch(
        name=win_tpl.name,
        start_ms=start_ms,
        end_ms=end_ms,
        start_frame=start_frame,
        hamming_dist=best_dist,
        skip_sec=eff_skip_sec,
        script=list(win_tpl.script),
    )


def build_op_tracks(match: OpPhashMatch, duration_ms: int = 0) -> list[Track]:
    """Build native `kind='op'` tracks from a matched built-in pHash OP template."""
    out: list[Track] = []
    for idx, ln in enumerate(match.script, 1):
        s_ms = match.start_ms + int(round(float(ln.start_sec) * 1000.0))
        e_ms = match.start_ms + int(round(float(ln.end_sec) * 1000.0))
        if duration_ms > 0:
            e_ms = min(int(duration_ms), e_ms)
        if e_ms <= s_ms:
            continue
        out.append(
            Track(
                id=f"op_{idx:02d}",
                kind="op",
                start_ms=s_ms,
                end_ms=e_ms,
                bbox=(0.15, 0.85, 0.85, 0.95),
                placement="in_place",
                speaker_style=ln.style or "开场白",
                color_hex="#FFFFFF",
                color_mode="uncolored",
                jp_text="",
                cn_text=ln.text,
                ocr_conf=1.0,
                rep_frame_idx=match.start_frame,
                translation_source=f"op_template:{match.name}",
                note=f"[OP:{match.name}]",
                pos_x=None,
                pos_y=None,
                alignment=None,
            )
        )
    return out


def _resolve_clip_path(raw: str) -> Path | None:
    s = str(raw or "").strip().strip('"')
    if not s:
        return None
    p = Path(s)
    if p.is_file():
        return p.resolve()
    rel = get_app_root() / s
    if rel.is_file():
        return rel.resolve()
    return None


def _frame_dhash64(bgr: np.ndarray) -> int:
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
    small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    diff = small[:, 1:] > small[:, :-1]
    bits = diff.flatten()
    val = 0
    for b in bits:
        val = (val << 1) | int(bool(b))
    return val


def _frame_luma_vec(bgr: np.ndarray) -> tuple[np.ndarray, bool]:
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
    small = cv2.resize(gray, (16, 9), interpolation=cv2.INTER_AREA).astype(np.float32)
    std = float(small.std())
    if std < _FLAT_LUMA_STD:
        return np.zeros(144, dtype=np.float32), True
    vec = (small - float(small.mean())).reshape(-1)
    norm = float(np.linalg.norm(vec))
    if norm < 1e-6:
        return np.zeros(144, dtype=np.float32), True
    return vec / norm, False


def _probe_stream_info(video_path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {
        "width": 0,
        "height": 0,
        "fps": 24.0,
        "duration_ms": 0,
        "has_audio": False,
    }
    try:
        r = subprocess.run(
            [
                resolve_binary("ffprobe"), "-v", "error",
                "-show_entries", "stream=codec_type,width,height,r_frame_rate,duration:format=duration",
                "-of", "json", str(video_path),
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        )
        if r.returncode == 0:
            data = json.loads(r.stdout)
            for st in data.get("streams", []):
                ctype = st.get("codec_type")
                if ctype == "video" and info["width"] == 0:
                    info["width"] = int(st.get("width") or 0)
                    info["height"] = int(st.get("height") or 0)
                    rate = str(st.get("r_frame_rate") or "24/1")
                    if "/" in rate:
                        n, d = rate.split("/", 1)
                        try:
                            info["fps"] = float(n) / max(1e-6, float(d))
                        except ValueError:
                            pass
                    else:
                        try:
                            info["fps"] = float(rate)
                        except ValueError:
                            pass
                    if st.get("duration"):
                        info["duration_ms"] = max(info["duration_ms"], int(round(float(st["duration"]) * 1000.0)))
                elif ctype == "audio":
                    info["has_audio"] = True
            fmt_dur = (data.get("format") or {}).get("duration")
            if fmt_dur and info["duration_ms"] <= 0:
                info["duration_ms"] = int(round(float(fmt_dur) * 1000.0))
    except Exception:
        pass

    if info["width"] <= 0 or info["height"] <= 0 or info["duration_ms"] <= 0:
        cap = cv2.VideoCapture(str(video_path))
        if cap.isOpened():
            info["width"] = info["width"] or int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            info["height"] = info["height"] or int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
            if fps > 0:
                info["fps"] = fps
            n_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            if info["duration_ms"] <= 0 and info["fps"] > 0 and n_frames > 0:
                info["duration_ms"] = int(round(n_frames * 1000.0 / info["fps"]))
            cap.release()
    return info


def _extract_clip_signature(
    video_path: Path,
    sample_fps: float = _SIG_SAMPLE_FPS,
    max_sec: float | None = None,
    use_cache: bool = False,
) -> dict[str, Any]:
    cache_path = video_path.with_name(video_path.name + ".opsig.json")
    st = video_path.stat()
    if use_cache and cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if (
                cached.get("version") == _SIG_CACHE_VERSION
                and cached.get("size") == st.st_size
                and cached.get("mtime_ns") == st.st_mtime_ns
                and cached.get("sample_fps") == sample_fps
            ):
                return {
                    "duration_ms": int(cached["duration_ms"]),
                    "times_ms": [int(x) for x in cached["times_ms"]],
                    "dhashes": [int(x, 16) for x in cached["dhashes"]],
                    "vecs": [np.asarray(v, dtype=np.float32) for v in cached["vecs"]],
                    "is_flat": [bool(x) for x in cached["is_flat"]],
                }
        except Exception:
            pass

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise ValueError(f"无法打开视频：{video_path}")

    times_ms: list[int] = []
    dhashes: list[int] = []
    vecs: list[np.ndarray] = []
    is_flat: list[bool] = []
    duration_ms = 0
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
        if fps <= 0:
            fps = 24.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total_frames > 0:
            duration_ms = int(round(total_frames * 1000.0 / fps))
        step = max(1, int(round(fps / max(0.5, sample_fps))))
        max_fidx = int(round(max_sec * fps)) if max_sec is not None else 0
        fidx = 0
        while True:
            if max_fidx > 0 and fidx > max_fidx:
                break
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            if fidx % step == 0:
                ts_ms = int(round(fidx * 1000.0 / fps))
                times_ms.append(ts_ms)
                dhashes.append(_frame_dhash64(frame))
                vec, flat = _frame_luma_vec(frame)
                vecs.append(vec)
                is_flat.append(flat)
            fidx += 1
        if duration_ms <= 0 and fidx > 0:
            duration_ms = int(round(fidx * 1000.0 / fps))
    finally:
        cap.release()

    if use_cache:
        try:
            cache_payload = {
                "version": _SIG_CACHE_VERSION,
                "size": st.st_size,
                "mtime_ns": st.st_mtime_ns,
                "sample_fps": sample_fps,
                "duration_ms": duration_ms,
                "times_ms": times_ms,
                "dhashes": [f"{h:016x}" for h in dhashes],
                "vecs": [[round(float(x), 4) for x in v.tolist()] for v in vecs],
                "is_flat": is_flat,
            }
            cache_path.write_text(json.dumps(cache_payload, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    return {
        "duration_ms": duration_ms,
        "times_ms": times_ms,
        "dhashes": dhashes,
        "vecs": vecs,
        "is_flat": is_flat,
    }


def _refine_start_ms(
    video_path: Path,
    raw_op_path: Path,
    raw_sig: dict[str, Any],
    coarse_start_ms: int,
    target_duration_ms: int,
) -> int:
    non_flat = [i for i, fl in enumerate(raw_sig["is_flat"]) if not fl]
    if len(non_flat) < 2:
        return max(0, coarse_start_ms)

    picks = sorted({
        non_flat[min(len(non_flat) - 1, max(0, len(non_flat) // 5))],
        non_flat[len(non_flat) // 2],
        non_flat[min(len(non_flat) - 1, (len(non_flat) * 4) // 5)],
    })

    op_cap = cv2.VideoCapture(str(raw_op_path))
    anchors: list[tuple[int, int, np.ndarray]] = []
    try:
        for idx in picks:
            t_op = raw_sig["times_ms"][idx]
            op_cap.set(cv2.CAP_PROP_POS_MSEC, float(t_op))
            ok, fr = op_cap.read()
            if not ok or fr is None:
                continue
            gray = cv2.resize(cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY), (64, 36), interpolation=cv2.INTER_AREA).astype(np.float32)
            anchors.append((t_op, _frame_dhash64(fr), gray))
    finally:
        op_cap.release()

    if not anchors:
        return max(0, coarse_start_ms)

    vid_cap = cv2.VideoCapture(str(video_path))
    try:
        fps = float(vid_cap.get(cv2.CAP_PROP_FPS) or 24.0)
        if fps <= 0:
            fps = 24.0
        frame_ms = 1000.0 / fps
        window_frames: dict[int, list[tuple[int, int, np.ndarray]]] = {}
        for a_idx, (t_op, _, _) in enumerate(anchors):
            est_ms = coarse_start_ms + t_op
            s_ms = max(0, est_ms - 600)
            e_ms = min(target_duration_ms if target_duration_ms > 0 else est_ms + 600, est_ms + 600)
            vid_cap.set(cv2.CAP_PROP_POS_MSEC, float(s_ms))
            samples: list[tuple[int, int, np.ndarray]] = []
            while True:
                cur_ms = float(vid_cap.get(cv2.CAP_PROP_POS_MSEC) or 0.0)
                ok, fr = vid_cap.read()
                if not ok or fr is None:
                    break
                if cur_ms > e_ms + frame_ms:
                    break
                gray = cv2.resize(cv2.cvtColor(fr, cv2.COLOR_BGR2GRAY), (64, 36), interpolation=cv2.INTER_AREA).astype(np.float32)
                samples.append((int(round(cur_ms)) - t_op, _frame_dhash64(fr), gray))
                if len(samples) > 120:
                    break
            window_frames[a_idx] = samples
    finally:
        vid_cap.release()

    anchor0_offsets = [off for off, _, _ in window_frames.get(0, [])]
    if not anchor0_offsets:
        return max(0, coarse_start_ms)

    best_off = coarse_start_ms
    best_cost = float("inf")
    for cand_off in anchor0_offsets:
        costs: list[float] = []
        for a_idx, (_, ah, agray) in enumerate(anchors):
            slist = window_frames.get(a_idx) or []
            if not slist:
                continue
            nearest = min(slist, key=lambda item: abs(item[0] - cand_off))
            if abs(nearest[0] - cand_off) > 85:
                continue
            hd = (nearest[1] ^ ah).bit_count()
            l1 = float(np.mean(np.abs(nearest[2] - agray))) / 255.0
            costs.append(hd + l1 * 18.0)
        if costs:
            mean_cost = sum(costs) / float(len(costs))
            if mean_cost < best_cost:
                best_cost = mean_cost
                best_off = cand_off
    return max(0, int(round(best_off)))


def _score_offset(
    op_sig: dict[str, Any],
    vid_sig: dict[str, Any],
    offset_ms: int,
) -> tuple[int, int, float, float]:
    op_indices = [i for i, fl in enumerate(op_sig["is_flat"]) if not fl]
    total = len(op_indices)
    if total == 0:
        return 0, 0, 0.0, 64.0
    vid_times = vid_sig["times_ms"]
    if not vid_times:
        return 0, total, 0.0, 64.0
    hits = 0
    ham_sum = 0.0
    diffs: list[int] = []
    for oi in op_indices:
        expected_t = op_sig["times_ms"][oi] + offset_ms
        # Find nearest video sample within 350ms
        best_vi = min(range(len(vid_times)), key=lambda vi: abs(vid_times[vi] - expected_t))
        if abs(vid_times[best_vi] - expected_t) > 350:
            continue
        if vid_sig["is_flat"][best_vi]:
            continue
        hd = (op_sig["dhashes"][oi] ^ vid_sig["dhashes"][best_vi]).bit_count()
        cos = float(np.dot(op_sig["vecs"][oi], vid_sig["vecs"][best_vi]))
        if hd <= _HAMMING_HIT_THRESH and cos >= _COS_HIT_THRESH:
            hits += 1
            ham_sum += hd
            diffs.append(vid_times[best_vi] - op_sig["times_ms"][oi])
    ratio = hits / float(total)
    mean_hd = (ham_sum / float(hits)) if hits > 0 else 64.0
    refined_coarse = int(round(float(np.median(diffs)))) if diffs else offset_ms
    return hits, total, ratio, mean_hd if hits > 0 else 64.0


def _median_offset_for_hits(op_sig: dict[str, Any], vid_sig: dict[str, Any], offset_ms: int) -> int:
    vid_times = vid_sig["times_ms"]
    diffs: list[int] = []
    for oi, fl in enumerate(op_sig["is_flat"]):
        if fl:
            continue
        expected_t = op_sig["times_ms"][oi] + offset_ms
        best_vi = min(range(len(vid_times)), key=lambda vi: abs(vid_times[vi] - expected_t))
        if abs(vid_times[best_vi] - expected_t) > 350 or vid_sig["is_flat"][best_vi]:
            continue
        hd = (op_sig["dhashes"][oi] ^ vid_sig["dhashes"][best_vi]).bit_count()
        cos = float(np.dot(op_sig["vecs"][oi], vid_sig["vecs"][best_vi]))
        if hd <= _HAMMING_HIT_THRESH and cos >= _COS_HIT_THRESH:
            diffs.append(vid_times[best_vi] - op_sig["times_ms"][oi])
    return int(round(float(np.median(diffs)))) if diffs else offset_ms


def detect_op_in_video(
    video_path: str | Path,
    op_templates: list[OpTemplate] | None,
) -> OpMatch | None:
    """Detect the best matching raw OP template inside `video_path`."""
    if not op_templates:
        return None
    valid_templates: list[tuple[OpTemplate, Path, Path | None]] = []
    for tpl in op_templates:
        raw_p = _resolve_clip_path(tpl.raw_video)
        if raw_p is None:
            continue
        fin_p = _resolve_clip_path(tpl.finished_video) if tpl.finished_video else None
        valid_templates.append((tpl, raw_p, fin_p))
    if not valid_templates:
        return None

    target_p = Path(video_path)
    max_scan_sec = max(float(tpl.scan_max_sec or 210.0) for tpl, _, _ in valid_templates)
    vid_sig = _extract_clip_signature(target_p, sample_fps=_SIG_SAMPLE_FPS, max_sec=max_scan_sec, use_cache=False)
    vid_non_flat = [i for i, fl in enumerate(vid_sig["is_flat"]) if not fl]
    if not vid_non_flat:
        return None

    best_match: OpMatch | None = None
    best_rank = (-1.0, 999.0)
    for tpl, raw_p, fin_p in valid_templates:
        raw_sig = _extract_clip_signature(raw_p, sample_fps=_SIG_SAMPLE_FPS, max_sec=None, use_cache=True)
        op_non_flat = [i for i, fl in enumerate(raw_sig["is_flat"]) if not fl]
        if len(op_non_flat) < 2:
            continue

        votes: Counter[int] = Counter()
        for oi in op_non_flat:
            oh = raw_sig["dhashes"][oi]
            ov = raw_sig["vecs"][oi]
            ot = raw_sig["times_ms"][oi]
            for vi in vid_non_flat:
                if (oh ^ vid_sig["dhashes"][vi]).bit_count() > _HAMMING_HIT_THRESH:
                    continue
                if float(np.dot(ov, vid_sig["vecs"][vi])) < _COS_HIT_THRESH:
                    continue
                delta = vid_sig["times_ms"][vi] - ot
                if delta < -400:
                    continue
                votes[int(round(delta / float(_VOTE_BIN_MS)))] += 1

        if not votes:
            continue
        top_bin, _ = votes.most_common(1)[0]
        cand_bins = [top_bin - 1, top_bin, top_bin + 1]
        best_cand: tuple[int, float, float, int] | None = None  # (hits, ratio, mean_hd, offset_ms)
        min_hits = min(5, max(3, int(len(op_non_flat) * _MIN_MATCH_RATIO)))
        for b in cand_bins:
            off_ms = max(0, b * _VOTE_BIN_MS)
            hits, total, ratio, mean_hd = _score_offset(raw_sig, vid_sig, off_ms)
            if hits >= min_hits and ratio >= _MIN_MATCH_RATIO and mean_hd <= _MAX_MEAN_HAMMING:
                med_off = max(0, _median_offset_for_hits(raw_sig, vid_sig, off_ms))
                if best_cand is None or (ratio, -mean_hd) > (best_cand[1], -best_cand[2]):
                    best_cand = (hits, ratio, mean_hd, med_off)

        if best_cand is None:
            continue
        _, ratio, mean_hd, coarse_start_ms = best_cand
        refined_start_ms = _refine_start_ms(
            target_p, raw_p, raw_sig, coarse_start_ms, int(vid_sig["duration_ms"])
        )
        raw_dur_ms = int(raw_sig["duration_ms"])
        end_ms = refined_start_ms + raw_dur_ms
        if vid_sig["duration_ms"] > 0:
            end_ms = min(int(vid_sig["duration_ms"]), end_ms)

        fin_dur_ms = 0
        fin_str = ""
        if fin_p is not None:
            fin_str = str(fin_p)
            fin_dur_ms = int(_probe_stream_info(fin_p).get("duration_ms") or 0)

        rank = (round(ratio, 4), -round(mean_hd, 3))
        if rank > best_rank:
            best_rank = rank
            best_match = OpMatch(
                name=tpl.name or raw_p.stem,
                raw_video=str(raw_p),
                finished_video=fin_str,
                start_ms=int(refined_start_ms),
                end_ms=int(end_ms),
                raw_duration_ms=raw_dur_ms,
                finished_duration_ms=fin_dur_ms,
                match_ratio=round(ratio, 4),
                mean_hamming=round(mean_hd, 3),
            )
    return best_match


def build_op_splice_filter(
    *,
    width: int,
    height: int,
    fps: float,
    src_duration_sec: float,
    op_start_sec: float,
    op_end_sec: float,
    op_duration_sec: float,
    ass_escaped: str,
    src_has_audio: bool,
    op_has_audio: bool,
    fontsdir_escaped: str = "",
) -> tuple[str, str, str | None]:
    """Build ffmpeg `filter_complex` string returning `(filter_complex, out_v_label, out_a_label)`."""
    w = max(2, int(width) - (int(width) % 2))
    h = max(2, int(height) - (int(height) % 2))
    fps_val = f"{max(1.0, float(fps)):.4f}".rstrip("0").rstrip(".")

    parts: list[str] = []
    v_labels: list[str] = []
    a_labels: list[str] = []
    has_pre = op_start_sec > 0.08
    has_post = (src_duration_sec - op_end_sec) > 0.08

    # Burn main ASS strictly onto source video timeline before slicing so OP duration deltas never drift post-OP subs!
    ass_opts = f"ass='{ass_escaped}':fontsdir='{fontsdir_escaped}'" if fontsdir_escaped else f"ass='{ass_escaped}'"
    parts.append(f"[0:v]{ass_opts}[vsrc_all]")
    if has_pre and has_post:
        parts.append("[vsrc_all]split=2[vsrc_a][vsrc_b]")
        parts.append(f"[vsrc_a]trim=start=0:end={op_start_sec:.3f},setpts=PTS-STARTPTS,format=yuv420p,setsar=1[vpre]")
        parts.append(f"[vsrc_b]trim=start={op_end_sec:.3f},setpts=PTS-STARTPTS,format=yuv420p,setsar=1[vpost]")
    elif has_pre:
        parts.append(f"[vsrc_all]trim=start=0:end={op_start_sec:.3f},setpts=PTS-STARTPTS,format=yuv420p,setsar=1[vpre]")
    elif has_post:
        parts.append(f"[vsrc_all]trim=start={op_end_sec:.3f},setpts=PTS-STARTPTS,format=yuv420p,setsar=1[vpost]")

    parts.append(
        f"[1:v]scale={w}:{h}:force_original_aspect_ratio=decrease,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,fps={fps_val},format=yuv420p,setsar=1,setpts=PTS-STARTPTS[vop]"
    )

    if has_pre:
        v_labels.append("[vpre]")
    v_labels.append("[vop]")
    if has_post:
        v_labels.append("[vpost]")

    out_a_label: str | None = None
    if src_has_audio:
        out_a_label = "[aout]"
        a_norm = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
        if has_pre and has_post:
            parts.append("[0:a]asplit=2[asrc_a][asrc_b]")
            parts.append(f"[asrc_a]atrim=start=0:end={op_start_sec:.3f},asetpts=PTS-STARTPTS,{a_norm}[apre]")
            parts.append(f"[asrc_b]atrim=start={op_end_sec:.3f},asetpts=PTS-STARTPTS,{a_norm}[apost]")
        elif has_pre:
            parts.append(f"[0:a]atrim=start=0:end={op_start_sec:.3f},asetpts=PTS-STARTPTS,{a_norm}[apre]")
        elif has_post:
            parts.append(f"[0:a]atrim=start={op_end_sec:.3f},asetpts=PTS-STARTPTS,{a_norm}[apost]")

        if op_has_audio:
            parts.append(f"[1:a]{a_norm},asetpts=PTS-STARTPTS[aop]")
        else:
            sil_dur = max(0.1, float(op_duration_sec))
            parts.append(f"anullsrc=channel_layout=stereo:sample_rate=48000,atrim=duration={sil_dur:.3f},asetpts=PTS-STARTPTS[aop]")

        if has_pre:
            a_labels.append("[apre]")
        a_labels.append("[aop]")
        if has_post:
            a_labels.append("[apost]")

    n_segs = len(v_labels)
    if out_a_label is not None:
        interleaved = "".join(v + a for v, a in zip(v_labels, a_labels))
        parts.append(f"{interleaved}concat=n={n_segs}:v=1:a=1[vout][aout]")
    else:
        parts.append(f"{''.join(v_labels)}concat=n={n_segs}:v=1:a=0[vout]")

    return ";".join(parts), "[vout]", out_a_label


def burn_with_op_replacement(
    video_path: Path,
    ass_path: Path,
    out_mp4: Path,
    op_match: OpMatch,
) -> None:
    """Burn `ass_path` onto `video_path` while seamlessly replacing `[start_ms, end_ms]` with `finished_video`."""
    fin_p = Path(op_match.finished_video)
    if not fin_p.is_file():
        raise FileNotFoundError(f"找不到成品 OP 视频：{fin_p}")

    src_info = _probe_stream_info(video_path)
    op_info = _probe_stream_info(fin_p)
    esc_ass = str(ass_path.resolve()).replace("\\", "/").replace(":", "\\:")
    fonts_dir = get_app_root() / "fonts"
    esc_fonts = str(fonts_dir.resolve()).replace("\\", "/").replace(":", "\\:") if fonts_dir.is_dir() else ""

    src_dur_sec = float(src_info["duration_ms"]) / 1000.0
    op_start_sec = max(0.0, float(op_match.start_ms) / 1000.0)
    op_end_sec = min(src_dur_sec if src_dur_sec > 0 else float(op_match.end_ms) / 1000.0, float(op_match.end_ms) / 1000.0)
    op_dur_sec = float(op_info["duration_ms"]) / 1000.0 if op_info["duration_ms"] > 0 else max(0.1, op_end_sec - op_start_sec)

    fc, v_out, a_out = build_op_splice_filter(
        width=int(src_info["width"] or op_info["width"] or 1280),
        height=int(src_info["height"] or op_info["height"] or 720),
        fps=float(src_info["fps"] or 24.0),
        src_duration_sec=src_dur_sec,
        op_start_sec=op_start_sec,
        op_end_sec=op_end_sec,
        op_duration_sec=op_dur_sec,
        ass_escaped=esc_ass,
        src_has_audio=bool(src_info["has_audio"]),
        op_has_audio=bool(op_info["has_audio"]),
        fontsdir_escaped=esc_fonts,
    )

    cmd = [
        resolve_binary("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(video_path),
        "-i", str(fin_p),
        "-filter_complex", fc,
        "-map", v_out,
    ]
    if a_out is not None:
        cmd.extend(["-map", a_out, "-c:a", "aac", "-b:a", "192k"])
    else:
        cmd.append("-an")
    cmd.extend(["-c:v", "libx264", "-preset", "fast", "-crf", "20", "-movflags", "+faststart", str(out_mp4)])
    subprocess.run(cmd, check=True)
