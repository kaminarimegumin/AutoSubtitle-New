# -*- coding: utf-8 -*-
"""5-track classifier (dialogue / title / card / note / decor) and 6-trap clutter rejection."""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from autosub.config.schema import ProjectConfig
from autosub.core.models import DetBox, Track, TrackKind


@dataclass
class BoxFeatures:
    """8-dimension normalized subtitle confidence features (each in [0.0, 1.0])."""
    f_halo: float = 0.0
    f_y_band: float = 0.5
    f_x_align: float = 0.5
    f_height: float = 0.5
    f_stability: float = 0.5
    f_relay: float = 0.5
    f_edge_clear: float = 1.0
    f_ocr_quality: float = 0.85


@dataclass
class VideoStyleFingerprint:
    """Data-driven per-video layout signature extracted from detected dialogue tracks."""
    y_peaks: list[float]
    median_hn: float
    center_x_mean: float
    center_x_std: float
    is_centered_style: bool
    total_dialogue: int


DEFAULT_SOFT_WEIGHTS: dict[str, float] = {
    "halo": 0.22,
    "y_band": 0.14,
    "x_align": 0.22,
    "height": 0.10,
    "stability": 0.10,
    "relay": 0.08,
    "edge_clear": 0.05,
    "ocr_quality": 0.09,
}


def has_orange_banner_around(bgr: np.ndarray, box: DetBox, min_v: int = 185) -> bool:
    """True if box sits inside or immediately on a bright flat rounded title banner."""
    h, w = bgr.shape[:2]
    pad_y = max(4, int(box.bh * 0.45))
    pad_x = max(6, int(box.bw * 0.15))
    x1 = max(0, int(box.x1) - pad_x)
    x2 = min(w, int(box.x2) + pad_x)
    y1 = max(0, int(box.y1) - pad_y)
    y2 = min(h, int(box.y2) + pad_y)
    if x2 - x1 < 12 or y2 - y1 < 10:
        return False
    roi = bgr[y1:y2, x1:x2]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    orange = (hsv[:, :, 0] >= 8) & (hsv[:, :, 0] <= 26) & (hsv[:, :, 1] >= 120) & (hsv[:, :, 2] >= min_v)
    orange_ratio = float(orange.mean())
    if orange_ratio <= 0.36:
        return False
    # Real flat bright rounded title cards produce uniformly colored top/bottom bands;
    # warm clothing or dim brown walls behind dialogue do not.
    row_means = orange.mean(axis=1)
    uniform_rows = int((row_means >= 0.52).sum())
    return uniform_rows >= max(2, int(roi.shape[0] * 0.14))


def has_translucent_card_behind(bgr: np.ndarray, box: DetBox) -> bool:
    """Detect wide semi-transparent pale-white or dark-gray narration/ability card behind box."""
    h, w = bgr.shape[:2]
    y1 = max(0, int(box.y1) - 4)
    y2 = min(h, int(box.y2) + 4)
    if y2 - y1 < 8:
        return False
    band = bgr[y1:y2, :]
    hsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
    # Pale/cream translucent bar (handles dark vest under semi-transparent white bar as in 02_guess_color@32s!)
    pale_mask = (hsv[:, :, 1] < 65) & (hsv[:, :, 2] > 145)
    pale_ratio = float(pale_mask.mean())
    row_pale_uniform = float((pale_mask.mean(axis=1) > 0.58).mean())
    # Also check raised luminance jump vs pixels just above/below the card band
    above_y1 = max(0, y1 - 28)
    above_luma = float(cv2.cvtColor(bgr[above_y1:y1, :], cv2.COLOR_BGR2HSV)[:, :, 2].mean()) if y1 > above_y1 + 6 else 128.0
    band_luma = float(hsv[:, :, 2].mean())
    luma_jump_card = (band_luma - above_luma) >= 22.0 and pale_ratio >= 0.48
    # Dark-gray translucent bar (e.g., BV1nfRTBtEvR / BV1nn2yB6E4q) — require luma drop vs area above
    # so a solid uniform dark room/background is never misclassified as a narration card!
    dark_mask = (hsv[:, :, 1] < 48) & (hsv[:, :, 2] >= 32) & (hsv[:, :, 2] <= 118)
    dark_ratio = float(dark_mask.mean())
    row_dark_uniform = float((dark_mask.mean(axis=1) > 0.72).mean())
    dark_card = (dark_ratio > 0.72 and row_dark_uniform > 0.50 and (above_luma - band_luma) >= 20.0)
    pale_card = (pale_ratio > 0.62 and row_pale_uniform > 0.50 and (band_luma - above_luma) >= 18.0)
    if not (pale_card or luma_jump_card or dark_card):
        return False
    # Require a crisp horizontal edge step (rectangular semi-transparent card) so smooth outdoor snow/sky never triggers!
    win_y1 = max(0, y1 - 35)
    win_y2 = min(h, y2 + 35)
    if win_y2 - win_y1 >= 10:
        g_rows = cv2.cvtColor(bgr[win_y1:win_y2, :], cv2.COLOR_BGR2GRAY).mean(axis=1)
        max_row_step = float(np.max(np.abs(np.diff(g_rows)))) if len(g_rows) > 2 else 0.0
        if max_row_step < 22.0:
            return False
    return True


def _crop_halo_metrics(
    bgr: np.ndarray,
    box: DetBox | None = None,
) -> tuple[float, float, float, float, float, float]:
    """Return (white_strict, white_ratio, dark_ratio, black_ratio, chroma_ratio, bright_v_ratio)."""
    if bgr is None or bgr.size == 0:
        return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    if box is not None:
        h, w = bgr.shape[:2]
        x1 = max(0, int(box.x1))
        y1 = max(0, int(box.y1))
        x2 = min(w, int(box.x2))
        y2 = min(h, int(box.y2))
        if x2 - x1 < 10 or y2 - y1 < 8:
            return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        crop = bgr[y1:y2, x1:x2]
    else:
        if bgr.shape[1] < 10 or bgr.shape[0] < 8:
            return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        crop = bgr
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    white_strict = float(((hsv[:, :, 1] < 36) & (hsv[:, :, 2] > 208)).mean())
    white_ratio = float(((hsv[:, :, 1] < 52) & (hsv[:, :, 2] > 205)).mean())
    dark_ratio = float((hsv[:, :, 2] < 85).mean())
    black_ratio = float((hsv[:, :, 2] < 48).mean())
    chroma_ratio = float(((hsv[:, :, 1] >= 65) & (hsv[:, :, 2] >= 80)).mean())
    bright_v_ratio = float((hsv[:, :, 2] > 185).mean())
    return (white_strict, white_ratio, dark_ratio, black_ratio, chroma_ratio, bright_v_ratio)


def compute_halo_score(
    bgr: np.ndarray,
    box: DetBox | None = None,
    require_white_halo: bool = True,
    require_dark_outline: bool = False,
) -> float:
    """Smooth [0.0, 1.0] subtitle outline/halo confidence score."""
    white_strict, white_ratio, dark_ratio, black_ratio, chroma_ratio, bright_v_ratio = _crop_halo_metrics(bgr, box)
    if require_dark_outline:
        if white_strict > 0.72:
            return 0.0
        primary_ok = black_ratio >= 0.095 and white_strict >= 0.075
        alt_ok = black_ratio >= 0.22 and white_ratio >= 0.055
        if not (primary_ok or alt_ok):
            return 0.0
        raw = 0.5 * min(1.0, black_ratio / 0.14) + 0.5 * min(1.0, max(white_strict, white_ratio * 0.8) / 0.12)
        return round(max(0.55, min(1.0, raw)), 4)
    double_halo = (white_ratio >= 0.08 and chroma_ratio >= 0.05) or (dark_ratio >= 0.10 and white_ratio >= 0.15)
    if require_white_halo or double_halo:
        if not double_halo:
            return 0.0
        s_chroma = 0.5 * min(1.0, white_ratio / 0.14) + 0.5 * min(1.0, chroma_ratio / 0.10)
        s_dark = 0.5 * min(1.0, white_ratio / 0.22) + 0.5 * min(1.0, dark_ratio / 0.18)
        return round(max(0.55, min(1.0, max(s_chroma, s_dark))), 4)
    ok = (white_ratio >= 0.05 and dark_ratio >= 0.08) or (bright_v_ratio >= 0.08 and dark_ratio >= 0.08)
    if not ok:
        return 0.0
    b_eff = max(white_ratio, bright_v_ratio)
    return round(max(0.55, min(1.0, 0.5 * min(1.0, b_eff / 0.14) + 0.5 * min(1.0, dark_ratio / 0.14))), 4)


def score_box_subtitle(feat: BoxFeatures, weights: dict[str, float] | None = None) -> float:
    """Compute weighted soft confidence score in [0.0, 1.0] from 8 normalized BoxFeatures."""
    w = weights or DEFAULT_SOFT_WEIGHTS
    total = (
        w["halo"] * max(0.0, min(1.0, feat.f_halo))
        + w["y_band"] * max(0.0, min(1.0, feat.f_y_band))
        + w["x_align"] * max(0.0, min(1.0, feat.f_x_align))
        + w["height"] * max(0.0, min(1.0, feat.f_height))
        + w["stability"] * max(0.0, min(1.0, feat.f_stability))
        + w["relay"] * max(0.0, min(1.0, feat.f_relay))
        + w["edge_clear"] * max(0.0, min(1.0, feat.f_edge_clear))
        + w["ocr_quality"] * max(0.0, min(1.0, feat.f_ocr_quality))
    )
    wsum = sum(w.values())
    return round(total / max(1e-6, wsum), 4)


def has_subtitle_halo(
    bgr: np.ndarray,
    box: DetBox,
    require_white_halo: bool = True,
    require_dark_outline: bool = False,
) -> bool:
    """Check whether box exhibits outlined/contrasted subtitle glyph characteristics.

    When `require_dark_outline=True`, demands a 3-layer stack (outer white halo + inner dark stroke).
    When `require_white_halo=True`, targets double-outlined variety/short-drama captions
    (white outer ring + dark or chromatic inner stroke). When `False`, also accepts classic
    white-text-with-thin-black-outline/shadow captions used in anime, movies, and tutorials.
    """
    return compute_halo_score(
        bgr,
        box,
        require_white_halo=require_white_halo,
        require_dark_outline=require_dark_outline,
    ) > 0.0


def is_tiny_repeating_clutter(box: DetBox, siblings: list[DetBox], frame_w: int, frame_h: int) -> bool:
    """Trap 1 (polka dots/scribbles): many nearly identical tiny boxes without subtitle dimensions."""
    if len(siblings) < 10:
        return False
    wn = box.bw / max(1.0, frame_w)
    hn = box.bh / max(1.0, frame_h)
    if wn > 0.12 or hn > 0.06:
        return False
    similar = 0
    for s in siblings:
        swn = s.bw / max(1.0, frame_w)
        shn = s.bh / max(1.0, frame_h)
        if abs(swn - wn) < 0.025 and abs(shn - hn) < 0.02:
            similar += 1
    return similar >= 8


def is_calendar_or_grid_cell(box: DetBox, siblings: list[DetBox], frame_w: int, frame_h: int) -> bool:
    """Trap 2 (7-col calendar/table digits) & Trap 6 (dense promo/card micro-text)."""
    if len(siblings) < 14:
        return False
    wn = box.bw / max(1.0, frame_w)
    hn = box.bh / max(1.0, frame_h)
    if wn < 0.14 and hn < 0.045:
        # Count siblings aligned in same column or row
        same_col = sum(1 for s in siblings if abs(s.xc - box.xc) < frame_w * 0.04)
        same_row = sum(1 for s in siblings if abs(s.yc - box.yc) < frame_h * 0.025)
        if same_col >= 4 or same_row >= 5:
            return True
    return False


def is_radial_rotated_digit(box: DetBox, siblings: list[DetBox], frame_w: int, frame_h: int) -> bool:
    """Trap 4 (roulette wheel radial digits): steep/varying angle & square-ish small box."""
    if abs(box.angle_deg) > 12.0:
        aspect = box.bw / max(1.0, box.bh)
        wn = box.bw / max(1.0, frame_w)
        if 0.45 <= aspect <= 2.2 and wn < 0.22:
            return True
        angled_sibs = sum(1 for s in siblings if abs(s.angle_deg) > 12.0)
        if angled_sibs >= 3:
            return True
    return False


def classify_box_kind(
    box: DetBox,
    bgr: np.ndarray,
    cfg: ProjectConfig,
    siblings: list[DetBox],
    sec: float,
) -> TrackKind:
    """Classify a single detected text box into dialogue / title / card / note / decor."""
    h, w = bgr.shape[:2]
    yc = box.yc / max(1.0, h)
    xc = box.xc / max(1.0, w)
    wn = box.bw / max(1.0, w)
    hn = box.bh / max(1.0, h)

    # --- Trap 3 & 5: Vertical orientation (exam prose / manuscript / omikuji slips / kanji props) ---
    if (box.bh > 1.75 * box.bw and hn > 0.06) or (box.bh > 1.25 * box.bw and hn >= 0.095):
        return "decor"

    # --- Trap 4: Steeply angled / radial rotated wheel digits or tilted SFX ---
    if is_radial_rotated_digit(box, siblings, w, h) or abs(box.angle_deg) > 14.0:
        return "decor"

    # --- Trap 1: Repeating polka-dot / scribble explosion (e.g., BV1tZZFBdEgc 111 boxes) ---
    if is_tiny_repeating_clutter(box, siblings, w, h):
        return "decor"

    # --- Trap 2: 7-column calendar / dense UI table cells (e.g., BV1DmrPBwEj6 121 boxes) ---
    if is_calendar_or_grid_cell(box, siblings, w, h):
        return "decor"

    # --- Optional bright flat rounded title banner (series-configurable via cfg.classifier) ---
    if (
        cfg.classifier.enable_orange_title_banner
        and sec <= cfg.classifier.opening_title_sec
        and has_orange_banner_around(bgr, box, min_v=cfg.classifier.orange_banner_min_v)
    ):
        return "title"

    # --- Giant art/prop/manga-panel boxes (no single-line subtitle exceeds 15.5% V / 30% H height) ---
    if cfg.is_vertical and hn > 0.155:
        return "decor"
    if (not cfg.is_vertical) and hn > 0.30:
        return "decor"

    # --- Dense frame guard: during >10-box clutter scenes, strictly demand subtitle halo ---
    halo = has_subtitle_halo(
        bgr,
        box,
        require_white_halo=cfg.classifier.require_white_halo,
        require_dark_outline=cfg.classifier.require_dark_outline,
    )
    if len(siblings) >= 10 and not halo:
        return "decor"

    # --- Centered upper-zone vertical dialogue (some series place speech at top yc=0.10..0.26) ---
    y1_norm = box.y1 / max(1.0, h)
    is_centered_upper_dlg = (
        cfg.is_vertical
        and 0.10 <= yc < cfg.dialogue_y_range[0]
        and y1_norm >= 0.04
        and abs(xc - 0.5) <= 0.12
        and halo
        and wn >= 0.14
        and hn >= 0.052
    )

    # --- Top-left / top-edge unboxed notes & date watermark ---
    if yc < 0.14 and (xc < 0.45 or wn < 0.35) and not is_centered_upper_dlg:
        if not cfg.classifier.enable_top_notes:
            return "decor"
        if y1_norm < 0.015 or hn > 0.095:
            return "decor"
        if wn < 0.055 and hn < 0.025:
            return "decor"
        if cfg.classifier.require_white_halo and not halo:
            return "decor"
        if (not halo) and xc >= 0.45:
            return "decor"
        return "note"

    # --- Semi-transparent wide card / nameplate ---
    if cfg.classifier.enable_translucent_card and cfg.is_vertical and 0.56 <= yc <= 0.88 and has_translucent_card_behind(bgr, box):
        return "card"

    # Optional centered tall category badge rule (enabled only in series profiles that use it)
    if cfg.classifier.enable_category_pill_rule and cfg.is_vertical and 0.64 <= yc <= 0.78 and hn >= 0.078 and 0.20 <= wn <= 0.68 and abs(xc - 0.5) < 0.08:
        return "card"

    # --- Dialogue zone check ---
    y_lo, y_hi = cfg.dialogue_y_range
    if y_lo <= yc <= y_hi:
        # Ultra-micro specks (e.g., stray dots) -> decor unconditionally
        if wn < 0.045 and hn < 0.022:
            return "decor"
        # Very narrow tiny isolated blobs (e.g., stray 1-digit UI counters) without halo -> decor
        if wn < 0.06 and hn < 0.028 and not halo:
            return "decor"
        if cfg.classifier.require_dark_outline and not halo:
            return "decor"
        if not halo and (hn > 0.11 or (cfg.classifier.require_white_halo and wn > 0.18 and hn > 0.095)):
            return "decor"
        if not halo and len(siblings) >= 6:
            return "decor"
        return "dialogue"

    # --- Top-zone opening unboxed title or top-avoid dialogue ---
    unboxed_title_sec = min(2.8, cfg.classifier.opening_title_sec)
    if unboxed_title_sec > 0.0 and yc < 0.25 and sec <= unboxed_title_sec and hn >= 0.03:
        return "title"

    # --- Horizontal top-avoid dialogue (e.g., BV1BUcPzFEr8@94s when bottom nameplate appears) ---
    if (not cfg.is_vertical) and yc < 0.18 and abs(xc - 0.5) <= 0.16 and halo and wn >= 0.10:
        return "dialogue"

    # --- Centered upper-zone / upper-middle vertical dialogue rescue ---
    if is_centered_upper_dlg or (
        cfg.is_vertical and 0.26 <= yc < y_lo and abs(xc - 0.5) <= 0.12 and halo and wn >= 0.18 and hn >= 0.048
    ):
        return "dialogue"

    # --- Everything else outside dialogue/title/card safe bands defaults to decor ---
    y1_norm = box.y1 / max(1.0, h)
    if (
        cfg.classifier.enable_top_notes
        and y1_norm >= 0.02
        and yc < 0.45
        and halo
        and wn >= 0.18
        and 0.032 <= hn <= 0.095
        and not (yc < 0.16 and xc >= 0.50)
    ):
        return "note"
    return "decor"


def build_video_style_fingerprint(tracks: list[Track]) -> VideoStyleFingerprint:
    """Extract multi-peak Y bands, line height, and horizontal alignment signature from a video's dialogues."""
    dlg = [t for t in tracks if t.kind == "dialogue"]
    if not dlg:
        return VideoStyleFingerprint(
            y_peaks=[0.70],
            median_hn=0.085,
            center_x_mean=0.5,
            center_x_std=0.05,
            is_centered_style=True,
            total_dialogue=0,
        )
    cjk_dlg = [
        t for t in dlg
        if any("\u3040" <= ch <= "\u9fff" for ch in (t.jp_text or ""))
        and (t.bbox[2] - t.bbox[0]) >= 0.14
        and (t.bbox[3] - t.bbox[1]) >= 0.035
    ]
    y_source = cjk_dlg if len(cjk_dlg) >= 3 else dlg
    ycs = sorted(0.5 * (t.bbox[1] + t.bbox[3]) for t in y_source)
    clusters: list[list[float]] = []
    for y in ycs:
        hit = next((c for c in clusters if abs(y - float(np.median(c))) <= 0.06), None)
        if hit is not None:
            hit.append(y)
        else:
            clusters.append([y])
    min_cnt = max(2, int(len(ycs) * 0.05))
    peaks = [
        round(float(np.median(c)), 4)
        for c in sorted(clusters, key=lambda c: len(c), reverse=True)
        if len(c) >= min_cnt
    ]
    if not peaks:
        peaks = [round(float(np.median(ycs)), 4)]

    single_hns = [
        t.bbox[3] - t.bbox[1]
        for t in dlg
        if "\\N" not in (t.jp_text or "") and 0.02 <= (t.bbox[3] - t.bbox[1]) <= 0.16
    ]
    if not single_hns:
        single_hns = [max(0.02, (t.bbox[3] - t.bbox[1]) / max(1, (t.jp_text or "").count("\\N") + 1)) for t in dlg]
    median_hn = float(np.median(single_hns))

    xcs = [0.5 * (t.bbox[0] + t.bbox[2]) for t in dlg]
    xc_mean = float(np.mean(xcs))
    xc_std = float(np.std(xcs))
    is_centered = (xc_std <= 0.12) and (abs(xc_mean - 0.5) <= 0.08)
    return VideoStyleFingerprint(
        y_peaks=peaks,
        median_hn=round(median_hn, 4),
        center_x_mean=round(xc_mean, 4),
        center_x_std=round(xc_std, 4),
        is_centered_style=is_centered,
        total_dialogue=len(dlg),
    )


def filter_tracks_by_fingerprint(
    tracks: list[Track],
    cfg: ProjectConfig,
    halo_scores: dict[str, float] | None = None,
    min_track_score: float = 0.72,
    skip_rec: bool = False,
    min_dialogue_count: int | None = None,
) -> tuple[list[Track], int]:
    """Filter off-center occluded debris / low-evidence clutter using whole-video fingerprint + 8-feature soft score.

    Safely skips when fewer than 6 dialogue tracks exist so short clips are never over-pruned.
    """
    dlg = [t for t in tracks if t.kind == "dialogue"]
    eff_dlg_cnt = len(dlg) if min_dialogue_count is None else max(len(dlg), int(min_dialogue_count))
    if eff_dlg_cnt < 6:
        return tracks, 0

    fp = build_video_style_fingerprint(tracks)
    h_map = halo_scores or {}
    kept: list[Track] = []
    dropped = 0
    for tr in tracks:
        if tr.kind != "dialogue":
            kept.append(tr)
            continue
        x1, y1, x2, y2 = tr.bbox
        xc = 0.5 * (x1 + x2)
        yc = 0.5 * (y1 + y2)
        hn = max(0.005, y2 - y1)
        dur_ms = max(0, tr.end_ms - tr.start_ms)

        f_halo = float(h_map.get(tr.id, 0.90))
        dist_y = min(abs(yc - p) for p in fp.y_peaks)
        f_y = max(0.0, 1.0 - max(0.0, dist_y - 0.05) / 0.25)

        dx_c = abs(xc - fp.center_x_mean)
        raw_fx = max(0.0, 1.0 - max(0.0, dx_c - 0.08) / 0.24)
        f_x = raw_fx if fp.is_centered_style else max(0.75, raw_fx)

        n_lines = max(1, (tr.jp_text or "").count("\\N") + 1)
        per_line_hn = hn / float(n_lines)
        h_ratio = per_line_hn / max(0.02, fp.median_hn)
        if 0.65 <= h_ratio <= 1.65:
            f_h = 1.0
        else:
            f_h = max(0.15, 1.0 - abs(h_ratio - 1.0) * 0.5)

        f_stab = min(1.0, dur_ms / 500.0)
        has_relay = any(
            o is not tr
            and (abs(o.start_ms - tr.end_ms) <= 220 or abs(tr.start_ms - o.end_ms) <= 220)
            and abs(0.5 * (o.bbox[0] + o.bbox[2]) - fp.center_x_mean) <= 0.16
            for o in dlg
        )
        f_relay = 1.0 if has_relay else 0.20

        primary_peak = fp.y_peaks[0] if fp.y_peaks else 0.70
        is_primary_bottom_bar = (
            primary_peak >= 0.80
            and abs(yc - primary_peak) <= 0.04
            and 0.75 <= h_ratio <= 1.35
        )
        edge_d = min(x1, 1.0 - x2, y1) if is_primary_bottom_bar else min(x1, 1.0 - x2, y1, 1.0 - y2)
        f_edge = max(0.0, min(1.0, edge_d / 0.05))
        f_ocr = 0.85 if skip_rec else max(0.0, min(1.0, float(tr.ocr_conf)))

        # Universal prop guards: drop tiny/narrow/off-band non-dialogue props overlapping real CJK dialogue.
        if not skip_rec:
            txt_s = (tr.jp_text or "").strip()
            has_cjk = any("\u3040" <= ch <= "\u9fff" for ch in txt_s)
            wn = max(0.005, x2 - x1)
            need_ov = max(120, int(0.50 * max(1, dur_ms)))

            def _union_ov_ms(peers: list[Track]) -> int:
                ivs = sorted(
                    (max(tr.start_ms, o.start_ms), min(tr.end_ms, o.end_ms))
                    for o in peers
                    if min(tr.end_ms, o.end_ms) > max(tr.start_ms, o.start_ms)
                )
                if not ivs:
                    return 0
                cur_s, cur_e = ivs[0]
                tot = 0
                for s, e in ivs[1:]:
                    if s <= cur_e:
                        cur_e = max(cur_e, e)
                    else:
                        tot += cur_e - cur_s
                        cur_s, cur_e = s, e
                return tot + (cur_e - cur_s)

            wide_peers = [
                o for o in dlg
                if o is not tr
                and any("\u3040" <= ch <= "\u9fff" for ch in (o.jp_text or ""))
                and (o.bbox[2] - o.bbox[0]) >= 0.22
                and ((o.bbox[3] - o.bbox[1]) / max(1, (o.jp_text or "").count("\\N") + 1)) >= 0.70 * fp.median_hn
            ]
            peak_peers = [
                o for o in dlg
                if o is not tr
                and any("\u3040" <= ch <= "\u9fff" for ch in (o.jp_text or ""))
                and min(abs(0.5 * (o.bbox[1] + o.bbox[3]) - p) for p in fp.y_peaks) <= 0.06
            ]
            ov_wide_cjk = _union_ov_ms(wide_peers) >= need_ov
            ov_peak_cjk = _union_ov_ms(peak_peers) >= need_ov
            if per_line_hn < 0.50 * fp.median_hn and hn < 0.044 and ov_wide_cjk:
                dropped += 1
                continue
            if wn < 0.055 and abs(xc - fp.center_x_mean) > 0.14 and (dur_ms >= 1200 or ov_wide_cjk):
                dropped += 1
                continue
            if (
                dist_y > 0.08
                and (per_line_hn < 0.72 * fp.median_hn or (not has_cjk and len(txt_s) <= 3 and abs(xc - fp.center_x_mean) > 0.14))
                and ov_peak_cjk
                and (not has_cjk or (len(txt_s) <= 4 and any(ch.isdigit() or ch.isascii() for ch in txt_s)))
            ):
                dropped += 1
                continue
            # Off-band pure lowercase 1-3 char ASCII prop fragment (e.g. T-shirt fragment 'ma')
            # overlapping a real CJK dialogue track on the primary subtitle peak.
            if (
                dist_y > 0.08
                and ov_peak_cjk
                and txt_s.isascii()
                and txt_s.islower()
                and 1 <= len(txt_s) <= 3
            ):
                dropped += 1
                continue
            # Low-confidence single-character artifact (e.g. stray prop/linework misread `秋` conf=0.56)
            # overlapping a real high-confidence multi-char CJK dialogue peer.
            if (
                len(txt_s) == 1
                and float(tr.ocr_conf) < 0.72
                and (
                    tr.color_mode == "uncolored"
                    or per_line_hn > 1.35 * fp.median_hn
                    or per_line_hn < 0.65 * fp.median_hn
                )
            ):
                high_conf_cjk_peers = [
                    o for o in dlg
                    if o is not tr
                    and float(o.ocr_conf) >= 0.85
                    and len((o.jp_text or "").strip()) >= 2
                    and any("\u3040" <= ch <= "\u9fff" for ch in (o.jp_text or ""))
                ]
                if _union_ov_ms(high_conf_cjk_peers) >= need_ov:
                    dropped += 1
                    continue

        score = score_box_subtitle(
            BoxFeatures(
                f_halo=f_halo,
                f_y_band=f_y,
                f_x_align=f_x,
                f_height=f_h,
                f_stability=f_stab,
                f_relay=f_relay,
                f_edge_clear=f_edge,
                f_ocr_quality=f_ocr,
            )
        )
        if score < min_track_score:
            dropped += 1
            continue
        kept.append(tr)
    return kept, dropped
