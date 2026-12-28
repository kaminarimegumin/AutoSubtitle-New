# -*- coding: utf-8 -*-
"""5-track classifier (dialogue / title / card / note / decor) and 6-trap clutter rejection."""
from __future__ import annotations

import cv2
import numpy as np

from autosub.config.schema import ProjectConfig
from autosub.core.models import DetBox, TrackKind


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
    h, w = bgr.shape[:2]
    x1 = max(0, int(box.x1))
    y1 = max(0, int(box.y1))
    x2 = min(w, int(box.x2))
    y2 = min(h, int(box.y2))
    if x2 - x1 < 10 or y2 - y1 < 8:
        return False
    crop = bgr[y1:y2, x1:x2]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    white_strict = float(((hsv[:, :, 1] < 36) & (hsv[:, :, 2] > 208)).mean())
    white_ratio = float(((hsv[:, :, 1] < 52) & (hsv[:, :, 2] > 205)).mean())
    dark_ratio = float((hsv[:, :, 2] < 85).mean())
    black_ratio = float((hsv[:, :, 2] < 48).mean())
    chroma_ratio = float(((hsv[:, :, 1] >= 65) & (hsv[:, :, 2] >= 80)).mean())
    if require_dark_outline:
        return (
            (black_ratio >= 0.095 and white_strict >= 0.075)
            or (black_ratio >= 0.22 and white_ratio >= 0.055)
        ) and white_strict <= 0.72
    double_halo = (white_ratio >= 0.08 and chroma_ratio >= 0.05) or (dark_ratio >= 0.10 and white_ratio >= 0.15)
    if require_white_halo or double_halo:
        return double_halo
    bright_ratio = float((hsv[:, :, 2] > 185).mean())
    return (white_ratio >= 0.05 and dark_ratio >= 0.08) or (bright_ratio >= 0.08 and dark_ratio >= 0.08)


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

    # --- Giant art/prop/manga-panel boxes (no single-line vertical subtitle exceeds 15.5% of frame height) ---
    if cfg.is_vertical and hn > 0.155:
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
    if (not cfg.is_vertical) and yc < 0.18 and halo and wn >= 0.10:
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
