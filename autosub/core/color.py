# -*- coding: utf-8 -*-
"""Dual-mode subtitle color extractor (core-fill vs white-core-color-ring) with
closed-halo hole isolation, multi-frame crop pooling, CIE Lab ΔE matching, and
per-video speaker consistency stabilization.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

import cv2
import numpy as np

from autosub.config.schema import HueRescueRule, PaletteEntry
from autosub.core.models import ColorMode, DetBox, Track


@dataclass
class ColorResult:
    hex_rgb: str
    rgb: tuple[int, int, int]
    mode: ColorMode
    matched_style: str
    delta_e: float
    hue_deg: float
    confidence: float
    outline_hex: str = ""
    halo_hex: str = ""


@dataclass
class _LayerExtraction:
    bgr_px: np.ndarray
    hsv_px: np.ndarray
    mode: ColorMode
    is_dark_core: bool
    outline_bgr: np.ndarray | None = None
    halo_hex: str = ""


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    """WCAG 2.1 relative luminance in [0.0, 1.0]."""
    def _lin(c: int) -> float:
        s = max(0.0, min(1.0, c / 255.0))
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(rgb[0]) + 0.7152 * _lin(rgb[1]) + 0.0722 * _lin(rgb[2])


def contrast_ratio(rgb1: tuple[int, int, int], rgb2: tuple[int, int, int]) -> float:
    """WCAG 2.1 contrast ratio in [1.0, 21.0]."""
    l1 = relative_luminance(rgb1)
    l2 = relative_luminance(rgb2)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def ensure_readable_outline(fill_hex: str, outline_hex: str) -> str:
    """Guard against dark-on-dark or bright-on-bright unreadable subtitle outlines."""
    f_rgb = hex_to_rgb(fill_hex)
    o_hex = (outline_hex or "").strip() or "#1A1A1A"
    o_rgb = hex_to_rgb(o_hex)
    fl = relative_luminance(f_rgb)
    ol = relative_luminance(o_rgb)
    cr = contrast_ratio(f_rgb, o_rgb)
    if fl < 0.08 and ol < 0.08 and cr < 2.2:
        return "#E8F2FF"
    if fl > 0.78 and ol > 0.78 and cr < 2.2:
        return "#1A1A1A"
    return o_hex.upper()


def _median_bgr_to_hex(bgr_px: np.ndarray | None) -> str:
    if bgr_px is None or len(bgr_px) < 5:
        return ""
    mb, mg, mr = [int(round(float(x))) for x in np.median(bgr_px, axis=0)]
    return rgb_to_hex((mr, mg, mb))


def _extract_enclosed_by_wall(
    wall: np.ndarray,
    ch: int,
    cw: int,
    min_bdr_touch: float = 0.58,
) -> tuple[np.ndarray, np.ndarray]:
    """Return (enclosed_core_mask, immediate_wall_ring_mask) strictly inside a closed wall."""
    k3 = np.ones((3, 3), dtype=np.uint8)
    w_cl = cv2.morphologyEx(wall.astype(np.uint8) * 255, cv2.MORPH_CLOSE, k3) > 0
    num, lab, st, _ = cv2.connectedComponentsWithStats((~w_cl).astype(np.uint8), connectivity=4)
    bdr = set(np.unique(np.concatenate([lab[0, :], lab[-1, :], lab[:, 0], lab[:, -1]])))
    bdr.discard(0)
    core = np.zeros((ch, cw), dtype=np.uint8)
    max_area = ch * cw * 0.55
    for cid in range(1, num):
        if cid in bdr:
            continue
        area = int(st[cid, cv2.CC_STAT_AREA])
        if area < 4 or area > max_area:
            continue
        lx = int(st[cid, cv2.CC_STAT_LEFT])
        ly = int(st[cid, cv2.CC_STAT_TOP])
        lw = int(st[cid, cv2.CC_STAT_WIDTH])
        lh = int(st[cid, cv2.CC_STAT_HEIGHT])
        x0, y0 = max(0, lx - 1), max(0, ly - 1)
        x1c, y1c = min(cw, lx + lw + 1), min(ch, ly + lh + 1)
        cm = lab[y0:y1c, x0:x1c] == cid
        bn = (cv2.dilate(cm.astype(np.uint8), k3) > 0) & (~cm)
        if bn.any() and float(w_cl[y0:y1c, x0:x1c][bn].mean()) >= min_bdr_touch:
            core[y0:y1c, x0:x1c][cm] = 1
    ring = (cv2.dilate(core, np.ones((5, 5), dtype=np.uint8)) > 0) & (core == 0) & wall
    return core > 0, ring


def hex_to_rgb(h: str) -> tuple[int, int, int]:
    s = h.strip().lstrip("#")
    if len(s) != 6:
        return (255, 255, 255)
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    r, g, b = [max(0, min(255, int(round(c)))) for c in rgb]
    return f"#{r:02X}{g:02X}{b:02X}"


def rgb_to_ass_bgr(hex_rgb: str) -> str:
    r, g, b = hex_to_rgb(hex_rgb)
    return f"&H00{b:02X}{g:02X}{r:02X}"


def _rgb_to_lab(rgb: tuple[int, int, int]) -> tuple[float, float, float]:
    arr = np.array([[[rgb[2], rgb[1], rgb[0]]]], dtype=np.uint8)
    lab = cv2.cvtColor(arr, cv2.COLOR_BGR2LAB)[0, 0].astype(np.float32)
    return (float(lab[0]) * 100.0 / 255.0, float(lab[1]) - 128.0, float(lab[2]) - 128.0)


def _rgb_to_hsv_deg(rgb: tuple[int, int, int]) -> tuple[float, float, float]:
    arr = np.array([[[rgb[2], rgb[1], rgb[0]]]], dtype=np.uint8)
    h, s, v = cv2.cvtColor(arr, cv2.COLOR_BGR2HSV)[0, 0]
    return (float(h) * 2.0, float(s), float(v))


def cie_delta_e(rgb1: tuple[int, int, int], rgb2: tuple[int, int, int]) -> float:
    l1, a1, b1 = _rgb_to_lab(rgb1)
    l2, a2, b2 = _rgb_to_lab(rgb2)
    return math.sqrt((l1 - l2) ** 2 + (a1 - a2) ** 2 + (b1 - b2) ** 2)


def hue_diff_deg(h1: float, h2: float) -> float:
    d = abs(h1 - h2) % 360.0
    return min(d, 360.0 - d)


def _hue_in_range(h_deg: float, h_min: float, h_max: float) -> bool:
    if h_min <= h_max:
        return h_min <= h_deg <= h_max
    return h_deg >= h_min or h_deg <= h_max


def _match_palette(
    rgb: tuple[int, int, int],
    palette: list[PaletteEntry],
    max_delta_e: float = 34.0,
    hue_rescues: list[HueRescueRule] | None = None,
) -> tuple[str, float]:
    if not palette:
        return "原文同色#正文#1", 999.0
    palette_map = {e.style_name: e for e in palette}
    best_name = "原文同色#正文#1"
    best_de = 999.0
    for entry in palette:
        de = cie_delta_e(rgb, hex_to_rgb(entry.hex_rgb))
        if de < best_de:
            best_de = de
            best_name = entry.style_name
    h_deg, sat, val = _rgb_to_hsv_deg(rgb)
    rules = hue_rescues or []
    if best_de <= max_delta_e:
        for r in rules:
            if (
                r.override_from
                and best_name.startswith(r.override_from)
                and r.style_name in palette_map
                and sat >= r.min_sat
                and val >= r.min_val
                and _hue_in_range(h_deg, r.h_min, r.h_max)
            ):
                target_de = cie_delta_e(rgb, hex_to_rgb(palette_map[r.style_name].hex_rgb))
                return r.style_name, round(target_de, 2)
        return best_name, round(best_de, 2)

    for r in rules:
        if (
            r.style_name in palette_map
            and sat >= r.min_sat
            and val >= r.min_val
            and _hue_in_range(h_deg, r.h_min, r.h_max)
        ):
            return r.style_name, round(best_de, 2)

    return "原文同色#正文#1", round(best_de, 2)


def _compute_bt709_luma(bgr: np.ndarray) -> np.ndarray:
    return (
        0.0722 * bgr[:, :, 0].astype(np.float32)
        + 0.7152 * bgr[:, :, 1].astype(np.float32)
        + 0.2126 * bgr[:, :, 2].astype(np.float32)
    )


def _compute_dark_outline_mask(
    bgr: np.ndarray,
    hsv: np.ndarray,
    luma: np.ndarray | None = None,
) -> np.ndarray:
    """Detect neutral black/charcoal AND chromatic dark outlines (low Y, moderate V)."""
    if luma is None:
        luma = _compute_bt709_luma(bgr)
    v = hsv[:, :, 2]
    s = hsv[:, :, 1]
    return (v < 76) | ((v < 92) & (s < 110)) | ((luma < 68.0) & (v < 125))


def _peak_median_rgb(
    bgr_pixels: np.ndarray,
    hsv_pixels: np.ndarray,
    skip_sat_boost: bool = False,
) -> tuple[tuple[int, int, int], float, float] | None:
    if len(bgr_pixels) < 12:
        return None
    if not skip_sat_boost:
        # Use RGB chroma (max - min) with a brightness guard so high-HSV-S dark
        # outlines never discard bright pastel glyph fills.
        chroma = bgr_pixels.max(axis=1).astype(np.int16) - bgr_pixels.min(axis=1).astype(np.int16)
        strong = (chroma >= 90) & (hsv_pixels[:, 2] >= 135)
        if int(strong.sum()) >= max(16, int(len(bgr_pixels) * 0.14)):
            bgr_pixels = bgr_pixels[strong]
            hsv_pixels = hsv_pixels[strong]

    hues = hsv_pixels[:, 0].astype(np.float32)  # 0..179
    hist, _ = np.histogram(hues, bins=36, range=(0, 180))
    peak_bin = int(np.argmax(hist))
    peak_h = peak_bin * 5.0 + 2.5
    dh = np.abs(hues - peak_h)
    dh = np.minimum(dh, 180.0 - dh)
    in_peak = dh <= (12.0 if skip_sat_boost else 10.0)
    count = int(in_peak.sum())
    if count < 10:
        return None
    purity = count / float(len(bgr_pixels))
    if purity < 0.34:
        return None
    sel_bgr = bgr_pixels[in_peak]
    sel_hsv = hsv_pixels[in_peak]
    mb, mg, mr = [int(round(float(x))) for x in np.median(sel_bgr, axis=0)]
    med_h = float(np.median(sel_hsv[:, 0])) * 2.0
    sat_denom = 90.0 if skip_sat_boost else 180.0
    sat_factor = min(1.0, float(np.median(sel_hsv[:, 1])) / sat_denom)
    return (mr, mg, mb), med_h, purity * (0.6 + 0.4 * sat_factor)


def _bgr_median_lab_chroma(bgr_px: np.ndarray) -> float:
    if bgr_px is None or len(bgr_px) == 0:
        return 0.0
    mb, mg, mr = [int(round(float(x))) for x in np.median(bgr_px, axis=0)]
    lab = cv2.cvtColor(np.uint8([[[mb, mg, mr]]]), cv2.COLOR_BGR2LAB)[0, 0]
    da = float(int(lab[1]) - 128)
    db = float(int(lab[2]) - 128)
    return float((da * da + db * db) ** 0.5)


def _extract_dark_core_pixels(
    crop: np.ndarray,
    hsv: np.ndarray,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Isolate glyph-fill pixels strictly enclosed inside a closed dark inner outline.

    Eliminates background wall bleed completely and preserves low-saturation pastel fills
    (e.g., S=20..55 mint/cream/lavender) that older white-halo subtraction swallowed.
    """
    ch, cw = crop.shape[:2]
    luma = _compute_bt709_luma(crop)
    white_strict = (
        ((hsv[:, :, 1] < 22) & (hsv[:, :, 2] > 215))
        | ((hsv[:, :, 1] < 30) & (hsv[:, :, 2] > 235))
    )
    achromatic_bright = (
        ((hsv[:, :, 1] < 16) & (hsv[:, :, 2] >= 175))
        | ((hsv[:, :, 1] < 18) & (hsv[:, :, 2] >= 235))
    )
    dark_raw = _compute_dark_outline_mask(crop, hsv, luma)
    k3 = np.ones((3, 3), dtype=np.uint8)
    dark_closed = cv2.morphologyEx(dark_raw.astype(np.uint8) * 255, cv2.MORPH_CLOSE, k3) > 0
    not_dark = (~dark_closed).astype(np.uint8)
    num_l, labels, stats, _ = cv2.connectedComponentsWithStats(not_dark, connectivity=4)
    border_labels = set(
        np.unique(np.concatenate([labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1]]))
    )
    border_labels.discard(0)

    core_mask = np.zeros((ch, cw), dtype=np.uint8)
    white_core_mask = np.zeros((ch, cw), dtype=np.uint8)
    max_area = ch * cw * 0.65
    for lid in range(1, num_l):
        if lid in border_labels:
            continue
        area = int(stats[lid, cv2.CC_STAT_AREA])
        if area < 4 or area > max_area:
            continue
        lx = int(stats[lid, cv2.CC_STAT_LEFT])
        ly = int(stats[lid, cv2.CC_STAT_TOP])
        lw = int(stats[lid, cv2.CC_STAT_WIDTH])
        lh = int(stats[lid, cv2.CC_STAT_HEIGHT])
        x0, y0 = max(0, lx - 1), max(0, ly - 1)
        x1, y1 = min(cw, lx + lw + 1), min(ch, ly + lh + 1)
        comp = labels[y0:y1, x0:x1] == lid
        ws_sub = white_strict[y0:y1, x0:x1]
        ab_sub = achromatic_bright[y0:y1, x0:x1]
        if area > ch * cw * 0.35 and float(ws_sub[comp].mean()) > 0.05:
            continue
        bndry = (cv2.dilate(comp.astype(np.uint8), k3) > 0) & (~comp)
        if not bndry.any():
            continue
        dc_sub = dark_closed[y0:y1, x0:x1]
        if float(dc_sub[bndry].mean()) >= 0.60 and float(ws_sub[bndry].mean()) <= 0.15:
            # Skip bimodal white-core + vivid-colored-ring glyphs enclosed by dark backgrounds
            # so the fallback branch can classify them as white_core_ring.
            sub_hsv = hsv[y0:y1, x0:x1][comp]
            near_white_r = float(((sub_hsv[:, 1] < 38) & (sub_hsv[:, 2] >= 225)).mean())
            vivid_ring_r = float(((sub_hsv[:, 1] >= 110) & (sub_hsv[:, 2] >= 135)).mean())
            if near_white_r >= 0.22 and vivid_ring_r >= 0.18:
                continue
            # Classify component by its bright centerline (top-50% luma) to stay immune
            # to anti-aliased colored-outline fringes on thin white strokes.
            comp_y = luma[y0:y1, x0:x1][comp]
            hi_mask = comp_y >= float(np.percentile(comp_y, 50))
            center_white_r = float(ab_sub[comp][hi_mask].mean()) if hi_mask.any() else 0.0
            if center_white_r >= 0.60:
                white_core_mask[y0:y1, x0:x1][comp] = 1
            else:
                core_mask[y0:y1, x0:x1][comp] = 1

    pastel_core = (
        (core_mask > 0)
        & (~achromatic_bright)
        & (~dark_raw)
        & (hsv[:, :, 1] >= 15)
        & (hsv[:, :, 2] >= 78)
    )
    white_core = (white_core_mask > 0) & achromatic_bright
    raw_white_r = float(achromatic_bright.mean())
    bdr_white_r = float(np.concatenate([
        achromatic_bright[0, :], achromatic_bright[-1, :],
        achromatic_bright[:, 0], achromatic_bright[:, -1],
    ]).mean())
    pastel_n = int(pastel_core.sum())
    white_n = int(white_core.sum())
    white_valid = (
        white_n >= max(100, int(ch * cw * 0.03))
        and raw_white_r <= 0.72
        and bdr_white_r <= 0.72
    )
    # Prefer enclosed white glyphs when they clearly dominate over small colored specks.
    if white_valid and white_n >= max(pastel_n * 1.5, 100):
        return crop[white_core], hsv[white_core]

    if pastel_n >= max(32, int(ch * cw * 0.02)):
        er = cv2.erode(pastel_core.astype(np.uint8), np.ones((2, 2), dtype=np.uint8))
        use = (er > 0) if int(er.sum()) >= 20 else pastel_core
        bgr_px = crop[use]
        hsv_px = hsv[use]
        if len(bgr_px) >= 24:
            keep = hsv_px[:, 2] >= float(np.percentile(hsv_px[:, 2], 30))
            if int(keep.sum()) >= 16:
                bgr_px = bgr_px[keep]
                hsv_px = hsv_px[keep]
        return bgr_px, hsv_px

    # Experiment-A proven guard: pure/dimmed-white fill strictly enclosed by closed dark outline.
    if white_valid:
        return crop[white_core], hsv[white_core]
    return None


def _extract_color_layers(crop: np.ndarray) -> _LayerExtraction | None:
    """Extract concentric glyph fill + outline + optional outer halo + polarity mode."""
    if crop is None or crop.size == 0 or crop.shape[0] < 6 or crop.shape[1] < 8:
        return None
    ch, cw = crop.shape[:2]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    luma = _compute_bt709_luma(crop)
    sat_ch, val_ch = hsv[:, :, 1], hsv[:, :, 2]
    k3 = np.ones((3, 3), dtype=np.uint8)

    white_wall = (sat_ch < 52) & (val_ch > 198)
    dark_wall = _compute_dark_outline_mask(crop, hsv, luma)
    bdr_white_frac = float(
        np.concatenate([white_wall[0, :], white_wall[-1, :], white_wall[:, 0], white_wall[:, -1]]).mean()
    )
    bdr_dark_frac = float(
        np.concatenate([dark_wall[0, :], dark_wall[-1, :], dark_wall[:, 0], dark_wall[:, -1]]).mean()
    )

    dc = _extract_dark_core_pixels(crop, hsv)
    dc_area = len(dc[0]) if dc is not None else 0

    # Priority 1: light_outline (chromatic/dark glyph fill enclosed by bright/white outline).
    # Require white-enclosed area to dominate dark-enclosed area, zero enclosed white glyph core
    # (which belongs to `white_core_ring`), and real fill-vs-outline contrast >= 2.2 so pale
    # pastel fills with white halos stay `core_fill`.
    if bdr_white_frac < 0.70:
        w_core, _w_ring = _extract_enclosed_by_wall(white_wall, ch, cw, min_bdr_touch=0.58)
        wc_col = w_core & (sat_ch >= 42) & (val_ch >= 42) & (~white_wall)
        wc_area = int(wc_col.sum())
        if wc_area >= max(24, int(ch * cw * 0.015)) and (dc_area == 0 or wc_area >= int(dc_area * 1.05)):
            imm = (cv2.dilate(wc_col.astype(np.uint8), k3) > 0) & (~wc_col)
            imm_w = float(white_wall[imm].mean()) if imm.any() else 0.0
            imm_d = float(dark_wall[imm].mean()) if imm.any() else 0.0
            if imm_w >= 0.40 and imm_w > imm_d * 1.8:
                out_mask = imm & white_wall
                out_bgr = crop[out_mask] if int(out_mask.sum()) >= 5 else None
                # Reject if colored stroke itself encloses thicker/dominant bright white glyph strokes (white_core_ring!)
                wc_u8 = wc_col.astype(np.uint8)
                nw, wl, ws, _ = cv2.connectedComponentsWithStats(white_wall.astype(np.uint8), connectivity=4)
                wb = set(np.unique(np.concatenate([wl[0, :], wl[-1, :], wl[:, 0], wl[:, -1]])))
                wb.discard(0)
                enc_mask = np.zeros((ch, cw), dtype=np.uint8)
                enc_w_in_c = 0
                for wid in range(1, nw):
                    if wid in wb:
                        continue
                    wa = int(ws[wid, cv2.CC_STAT_AREA])
                    if wa < 4:
                        continue
                    lx, ly, lw, lh = int(ws[wid, 0]), int(ws[wid, 1]), int(ws[wid, 2]), int(ws[wid, 3])
                    x0, y0 = max(0, lx - 1), max(0, ly - 1)
                    x1, y1 = min(cw, lx + lw + 1), min(ch, ly + lh + 1)
                    comp = wl[y0:y1, x0:x1] == wid
                    bn = (cv2.dilate(comp.astype(np.uint8), k3) > 0) & (~comp)
                    if bn.any() and float((wc_u8[y0:y1, x0:x1][bn] > 0).mean()) >= 0.50:
                        enc_mask[y0:y1, x0:x1][comp] = 1
                        enc_w_in_c += wa
                is_actually_wcr = False
                if enc_w_in_c >= max(16, int(ch * cw * 0.015)):
                    if (enc_w_in_c / float(max(1, wc_area))) >= 0.72:
                        is_actually_wcr = True
                    else:
                        dt_w = cv2.distanceTransform(enc_mask, cv2.DIST_L2, 3)
                        dt_c = cv2.distanceTransform(wc_u8, cv2.DIST_L2, 3)
                        w_p90 = float(np.percentile(dt_w[enc_mask > 0], 90))
                        c_p90 = float(np.percentile(dt_c[wc_u8 > 0], 90))
                        if w_p90 > c_p90:
                            is_actually_wcr = True
                f_med_hex = _median_bgr_to_hex(crop[wc_col])
                o_med_hex = _median_bgr_to_hex(out_bgr) or "#FFFFFF"
                has_real_contrast = bool(f_med_hex and contrast_ratio(hex_to_rgb(f_med_hex), hex_to_rgb(o_med_hex)) >= 2.2)
                if (not is_actually_wcr) and has_real_contrast:
                    return _LayerExtraction(crop[wc_col], hsv[wc_col], "light_outline", True, out_bgr, "")

    # Priority 2: dark-outline enclosed core (core_fill or uncolored white fill + sampled dark outline)
    if dc is not None:
        d_core, d_ring = _extract_enclosed_by_wall(dark_wall, ch, cw, min_bdr_touch=0.60)
        out_bgr = crop[d_ring] if int(d_ring.sum()) >= 8 else None
        halo_hex = ""
        if bdr_white_frac < 0.65 and d_core.any():
            d5 = cv2.dilate(d_core.astype(np.uint8), np.ones((5, 5), dtype=np.uint8)) > 0
            d13 = cv2.dilate(d_core.astype(np.uint8), np.ones((13, 13), dtype=np.uint8)) > 0
            r2 = d13 & (~d5)
            if r2.any() and float(white_wall[r2].mean()) >= 0.50:
                halo_hex = "#FFFFFF"
        med_s = float(np.median(dc[1][:, 1]))
        med_v = float(np.median(dc[1][:, 2]))
        lab_c = _bgr_median_lab_chroma(dc[0])
        is_white_fill = (med_v >= 175.0) and (
            med_s < 15.0 or (med_s < 26.0 and lab_c < 8.5)
        )
        mode_dc: ColorMode = "uncolored" if is_white_fill else "core_fill"
        return _LayerExtraction(dc[0], dc[1], mode_dc, True, out_bgr, halo_hex)

    # Priority 3: chroma-ring fallback (white_core_ring, black_core_ring, or open-halo core_fill)
    white_mask = (sat_ch < 52) & (val_ch > 208)
    dark_mask = dark_wall
    dark_neutral = val_ch < 76
    chroma_mask = (sat_ch >= 62) & (val_ch >= 78) & (~dark_mask)

    w_u8 = white_mask.astype(np.uint8) * 255
    w_closed = cv2.morphologyEx(w_u8, cv2.MORPH_CLOSE, k3)
    contours_w, _ = cv2.findContours(w_closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    halo_interior = np.zeros((ch, cw), dtype=np.uint8)
    if contours_w:
        cv2.drawContours(halo_interior, contours_w, -1, 1, thickness=-1)

    halo_union = (white_mask | dark_mask).astype(np.uint8)
    near_halo = (cv2.dilate(halo_union, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))) > 0)

    interior_chroma = chroma_mask & (halo_interior > 0)
    if int(interior_chroma.sum()) < 20:
        interior_chroma = chroma_mask & near_halo
    if int(interior_chroma.sum()) < 16:
        pastel_fb = (sat_ch >= 30) & (val_ch >= 150) & (~white_mask) & (~dark_mask)
        cand_pastel = pastel_fb & ((halo_interior > 0) | near_halo)
        if int(cand_pastel.sum()) >= 20:
            interior_chroma = cand_pastel
        else:
            interior_chroma = chroma_mask.copy()

    border_chroma = np.concatenate([chroma_mask[0, :], chroma_mask[-1, :], chroma_mask[:, 0], chroma_mask[:, -1]])
    if float(border_chroma.mean()) > 0.65 and int((chroma_mask & (halo_interior > 0)).sum()) < 20:
        ey = max(2, int(ch * 0.16))
        ex = max(2, int(cw * 0.08))
        if ch - 2 * ey >= 4 and cw - 2 * ex >= 6:
            cropped_c = np.zeros_like(chroma_mask)
            cropped_c[ey:ch - ey, ex:cw - ex] = interior_chroma[ey:ch - ey, ex:cw - ex]
            if int(cropped_c.sum()) >= 14:
                interior_chroma = cropped_c

    if int(interior_chroma.sum()) < 12:
        return None

    chroma_u8 = interior_chroma.astype(np.uint8)
    dil_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    chroma_ring = cv2.dilate(chroma_u8, dil_k) & (~chroma_u8)
    ring_white = float(white_mask[chroma_ring > 0].mean()) if (chroma_ring > 0).any() else 0.0
    white_touch_chroma = ((cv2.dilate(chroma_u8, dil_k) > 0) & white_mask)
    dark_touch_chroma = ((cv2.dilate(chroma_u8, dil_k) > 0) & dark_neutral)

    # Topological enclosed-white check (white_core_ring)
    num_w, w_labels, w_stats, _ = cv2.connectedComponentsWithStats(white_mask.astype(np.uint8), connectivity=4)
    w_border = set(np.unique(np.concatenate([w_labels[0, :], w_labels[-1, :], w_labels[:, 0], w_labels[:, -1]])))
    w_border.discard(0)
    enclosed_white_n = 0
    for wid in range(1, num_w):
        if wid in w_border:
            continue
        area = int(w_stats[wid, cv2.CC_STAT_AREA])
        if area < 4:
            continue
        lx = int(w_stats[wid, cv2.CC_STAT_LEFT])
        ly = int(w_stats[wid, cv2.CC_STAT_TOP])
        lw = int(w_stats[wid, cv2.CC_STAT_WIDTH])
        lh = int(w_stats[wid, cv2.CC_STAT_HEIGHT])
        x0, y0 = max(0, lx - 1), max(0, ly - 1)
        x1, y1 = min(cw, lx + lw + 1), min(ch, ly + lh + 1)
        comp = w_labels[y0:y1, x0:x1] == wid
        bndry = (cv2.dilate(comp.astype(np.uint8), k3) > 0) & (~comp)
        if not bndry.any():
            continue
        if float((chroma_u8[y0:y1, x0:x1][bndry] > 0).mean()) >= 0.50:
            enclosed_white_n += area

    is_white_card_bg = bdr_white_frac >= 0.70
    is_white_core = (
        not is_white_card_bg
        and enclosed_white_n >= max(16, int(ch * cw * 0.015))
        and ring_white >= 0.28
        and int(white_touch_chroma.sum()) > max(10, int(dark_touch_chroma.sum()) * 3)
    )

    # Topological enclosed-black check (black_core_ring: dark core inside vivid colored ring)
    is_black_core = False
    if (not is_white_core) and bdr_dark_frac < 0.65:
        dn_strict = (val_ch < 60) & (sat_ch < 60)
        num_d, d_labels, d_stats, _ = cv2.connectedComponentsWithStats(dn_strict.astype(np.uint8), connectivity=4)
        d_border = set(np.unique(np.concatenate([d_labels[0, :], d_labels[-1, :], d_labels[:, 0], d_labels[:, -1]])))
        d_border.discard(0)
        enclosed_dark_n = 0
        for did in range(1, num_d):
            if did in d_border:
                continue
            area = int(d_stats[did, cv2.CC_STAT_AREA])
            if area < 4:
                continue
            lx = int(d_stats[did, cv2.CC_STAT_LEFT])
            ly = int(d_stats[did, cv2.CC_STAT_TOP])
            lw = int(d_stats[did, cv2.CC_STAT_WIDTH])
            lh = int(d_stats[did, cv2.CC_STAT_HEIGHT])
            x0, y0 = max(0, lx - 1), max(0, ly - 1)
            x1, y1 = min(cw, lx + lw + 1), min(ch, ly + lh + 1)
            comp = d_labels[y0:y1, x0:x1] == did
            bndry = (cv2.dilate(comp.astype(np.uint8), k3) > 0) & (~comp)
            if not bndry.any():
                continue
            if float((chroma_u8[y0:y1, x0:x1][bndry] > 0).mean()) >= 0.55:
                enclosed_dark_n += area
        if enclosed_dark_n >= max(24, int(ch * cw * 0.02)) and int(dark_touch_chroma.sum()) > max(12, int(white_touch_chroma.sum()) * 2):
            is_black_core = True

    eroded = cv2.erode(chroma_u8, np.ones((2, 2), dtype=np.uint8))
    use_mask = (eroded > 0) if int(eroded.sum()) >= 18 else (chroma_u8 > 0)
    if is_white_core:
        mode_fb: ColorMode = "white_core_ring"
    elif is_black_core:
        mode_fb = "black_core_ring"
    else:
        mode_fb = "core_fill"
    return _LayerExtraction(crop[use_mask], hsv[use_mask], mode_fb, False, None, "")


def _extract_interior_pixels(crop: np.ndarray) -> tuple[np.ndarray, np.ndarray, bool, bool] | None:
    """Return (bgr_pixels, hsv_pixels, is_white_core, is_dark_core) from glyph interior."""
    ext = _extract_color_layers(crop)
    if ext is None:
        return None
    return ext.bgr_px, ext.hsv_px, (ext.mode == "white_core_ring"), ext.is_dark_core


def extract_subtitle_color(
    bgr: np.ndarray,
    box: DetBox,
    palette: list[PaletteEntry],
    prev_hex: str | None = None,
    max_delta_e: float = 34.0,
    hue_rescues: list[HueRescueRule] | None = None,
) -> ColorResult:
    """Extract speaker fill or ring color inside box, ignoring dark inner & white outer halos."""
    h, w = bgr.shape[:2]
    bw, bh = box.bw, box.bh
    if bw < 14 or bh < 8:
        return ColorResult("#FFFFFF", (255, 255, 255), "uncolored", "原文同色#正文#1", 999.0, 0.0, 0.0)
    pad = 2
    x1 = max(0, int(round(box.x1)) - pad)
    x2 = min(w, int(round(box.x2)) + pad)
    y1 = max(0, int(round(box.y1)) - pad)
    y2 = min(h, int(round(box.y2)) + pad)
    if x2 - x1 < 8 or y2 - y1 < 5:
        return ColorResult("#FFFFFF", (255, 255, 255), "uncolored", "原文同色#正文#1", 999.0, 0.0, 0.0)

    ext = _extract_color_layers(bgr[y1:y2, x1:x2])
    if ext is None:
        return ColorResult("#FFFFFF", (255, 255, 255), "uncolored", "原文同色#正文#1", 999.0, 0.0, 0.0)
    bgr_px, hsv_px, is_dark_core = ext.bgr_px, ext.hsv_px, ext.is_dark_core
    outline_hex = _median_bgr_to_hex(ext.outline_bgr)
    if ext.mode == "uncolored":
        return ColorResult("#FFFFFF", (255, 255, 255), "uncolored", "原文同色#正文#1", 0.0, 0.0, 0.95, outline_hex=outline_hex, halo_hex=ext.halo_hex)
    picked = _peak_median_rgb(bgr_px, hsv_px, skip_sat_boost=is_dark_core)
    if picked is None:
        return ColorResult("#FFFFFF", (255, 255, 255), "uncolored", "原文同色#正文#1", 999.0, 0.0, 0.0)
    rgb, med_h, purity = picked
    if prev_hex:
        prgb = hex_to_rgb(prev_hex)
        if cie_delta_e(rgb, prgb) < 8.0:
            rgb = tuple(int(round(0.65 * rgb[i] + 0.35 * prgb[i])) for i in range(3))  # type: ignore[assignment]
    hex_c = rgb_to_hex(rgb)
    style_name, de = _match_palette(rgb, palette, max_delta_e=max_delta_e, hue_rescues=hue_rescues)
    mode: ColorMode = ext.mode
    if mode == "white_core_ring" and cie_delta_e(rgb, (255, 255, 255)) < 42.0:
        mode = "core_fill"
    elif mode == "black_core_ring" and cie_delta_e(rgb, (0, 0, 0)) < 42.0:
        mode = "core_fill"
    return ColorResult(hex_c, rgb, mode, style_name, de, round(med_h, 1), round(purity, 3), outline_hex=outline_hex, halo_hex=ext.halo_hex)


def extract_track_color_multiframe(
    crops: list[np.ndarray],
    palette: list[PaletteEntry],
    max_delta_e: float = 34.0,
    hue_rescues: list[HueRescueRule] | None = None,
) -> ColorResult | None:
    """Pool clean closed-halo interior & outline pixels across up to 5 sharp crops from the same track.

    Immune to single-frame motion blur or transient colored background bleed!
    """
    lo_bgr_parts: list[np.ndarray] = []
    lo_hsv_parts: list[np.ndarray] = []
    lo_out_parts: list[np.ndarray] = []
    dark_bgr_parts: list[np.ndarray] = []
    dark_hsv_parts: list[np.ndarray] = []
    dark_out_parts: list[np.ndarray] = []
    bgr_parts: list[np.ndarray] = []
    hsv_parts: list[np.ndarray] = []
    halo_votes = 0
    lo_votes = 0
    white_core_votes = 0
    black_core_votes = 0
    valid_n = 0
    dark_white_votes = 0
    dark_color_votes = 0
    dark_white_out_parts: list[np.ndarray] = []

    for c in crops:
        ext = _extract_color_layers(c)
        if ext is None:
            continue
        bp, hp = ext.bgr_px, ext.hsv_px
        if len(bp) > 1200:
            step = max(1, len(bp) // 1200)
            bp = bp[::step]
            hp = hp[::step]
        out_p = ext.outline_bgr
        if out_p is not None and len(out_p) > 800:
            out_p = out_p[::max(1, len(out_p) // 800)]
        if ext.halo_hex:
            halo_votes += 1

        if ext.mode == "light_outline":
            lo_votes += 1
            lo_bgr_parts.append(bp)
            lo_hsv_parts.append(hp)
            if out_p is not None:
                lo_out_parts.append(out_p)
        elif ext.is_dark_core:
            if ext.mode == "uncolored":
                dark_white_votes += 1
                if out_p is not None:
                    dark_white_out_parts.append(out_p)
            else:
                dark_color_votes += 1
                dark_bgr_parts.append(bp)
                dark_hsv_parts.append(hp)
                if out_p is not None:
                    dark_out_parts.append(out_p)
        else:
            bgr_parts.append(bp)
            hsv_parts.append(hp)
            if ext.mode == "white_core_ring":
                white_core_votes += 1
            elif ext.mode == "black_core_ring":
                black_core_votes += 1
            valid_n += 1

    # Majority light_outline beats dark_core / fallback cleanly
    total_all = lo_votes + dark_color_votes + dark_white_votes + valid_n
    if total_all == 0:
        return None
    if lo_votes > 0 and lo_votes >= max(dark_color_votes, dark_white_votes, valid_n) and lo_bgr_parts:
        all_bgr = np.concatenate(lo_bgr_parts, axis=0)
        all_hsv = np.concatenate(lo_hsv_parts, axis=0)
        picked = _peak_median_rgb(all_bgr, all_hsv, skip_sat_boost=True)
        if picked is not None:
            rgb, med_h, purity = picked
            hex_c = rgb_to_hex(rgb)
            style_name, de = _match_palette(rgb, palette, max_delta_e=max_delta_e, hue_rescues=hue_rescues)
            out_hex = _median_bgr_to_hex(np.concatenate(lo_out_parts, axis=0)) if lo_out_parts else "#FFFFFF"
            return ColorResult(hex_c, rgb, "light_outline", style_name, de, round(med_h, 1), round(purity, 3), outline_hex=out_hex)

    white_ring_majority = (
        white_core_votes >= 2
        and white_core_votes > dark_color_votes + dark_white_votes
    )
    if (
        (not white_ring_majority)
        and dark_white_votes > 0
        and dark_white_votes >= dark_color_votes
        and dark_white_votes >= white_core_votes
    ):
        out_hex = _median_bgr_to_hex(np.concatenate(dark_white_out_parts, axis=0)) if dark_white_out_parts else ""
        return ColorResult("#FFFFFF", (255, 255, 255), "uncolored", "原文同色#正文#1", 0.0, 0.0, 0.95, outline_hex=out_hex)
    if (not white_ring_majority) and dark_bgr_parts:
        all_bgr = np.concatenate(dark_bgr_parts, axis=0)
        all_hsv = np.concatenate(dark_hsv_parts, axis=0)
        picked = _peak_median_rgb(all_bgr, all_hsv, skip_sat_boost=True)
        if picked is not None:
            rgb, med_h, purity = picked
            hex_c = rgb_to_hex(rgb)
            style_name, de = _match_palette(rgb, palette, max_delta_e=max_delta_e, hue_rescues=hue_rescues)
            out_hex = _median_bgr_to_hex(np.concatenate(dark_out_parts, axis=0)) if dark_out_parts else ""
            halo_h = "#FFFFFF" if halo_votes * 2 >= max(1, dark_color_votes) else ""
            return ColorResult(hex_c, rgb, "core_fill", style_name, de, round(med_h, 1), round(purity, 3), outline_hex=out_hex, halo_hex=halo_h)
    if not bgr_parts:
        return None
    all_bgr = np.concatenate(bgr_parts, axis=0)
    all_hsv = np.concatenate(hsv_parts, axis=0)
    picked = _peak_median_rgb(all_bgr, all_hsv, skip_sat_boost=False)
    if picked is None:
        return None
    rgb, med_h, purity = picked
    hex_c = rgb_to_hex(rgb)
    style_name, de = _match_palette(rgb, palette, max_delta_e=max_delta_e, hue_rescues=hue_rescues)
    if (white_core_votes * 2 > valid_n) and cie_delta_e(rgb, (255, 255, 255)) >= 42.0:
        mode_out: ColorMode = "white_core_ring"
    elif (black_core_votes * 2 > valid_n) and cie_delta_e(rgb, (0, 0, 0)) >= 42.0:
        mode_out = "black_core_ring"
    else:
        mode_out = "core_fill"
    return ColorResult(hex_c, rgb, mode_out, style_name, de, round(med_h, 1), round(purity, 3))


def _stabilize_cluster_appearance(
    tracks: list[Track],
    clusters: list[dict],
    cluster_delta_e: float,
) -> None:
    """Shared polarity/outline stabilization across both direct_sample and auto_cluster modes."""
    for cl in clusters:
        cl_tracks: list[Track] = cl["tracks"]
        n = max(1, len(cl_tracks))
        med_rgb = cl["median"]
        med_luma = 0.2126 * med_rgb[0] + 0.7152 * med_rgb[1] + 0.0722 * med_rgb[2]

        lo_n = sum(1 for t in cl_tracks if t.color_mode == "light_outline")
        wcr_n = sum(1 for t in cl_tracks if t.color_mode == "white_core_ring")
        bcr_n = sum(1 for t in cl_tracks if t.color_mode == "black_core_ring")

        promote_mode: ColorMode | None = None
        if lo_n >= 2 or (lo_n / n >= 0.25) or (med_luma < 55.0 and lo_n >= 1 and lo_n / n >= 0.15):
            promote_mode = "light_outline"
        elif (med_luma < 55.0) and (wcr_n >= 2 or wcr_n / n >= 0.15):
            promote_mode = "white_core_ring"
        elif bcr_n >= 2 or (bcr_n / n >= 0.25):
            promote_mode = "black_core_ring"

        # Compute median outline_hex from tracks matching promoted mode (or all tracks with outline_hex)
        if promote_mode is not None:
            out_src = [hex_to_rgb(t.outline_hex) for t in cl_tracks if t.color_mode == promote_mode and t.outline_hex]
        else:
            out_src = []
        if not out_src:
            cand_all = [hex_to_rgb(t.outline_hex) for t in cl_tracks if t.outline_hex]
            if cand_all and len(cand_all) / n >= 0.30:
                out_src = cand_all
        med_out_hex = ""
        if out_src:
            arr_o = np.array(out_src, dtype=np.float32)
            med_o = tuple(int(round(float(x))) for x in np.median(arr_o, axis=0))
            med_out_hex = rgb_to_hex(med_o)
        elif promote_mode == "light_outline":
            med_out_hex = "#FFFFFF"

        cl["promoted_mode"] = promote_mode
        cl["outline_hex"] = med_out_hex

        for t in cl_tracks:
            if promote_mode is not None:
                t.color_mode = promote_mode
            if med_out_hex:
                t.outline_hex = med_out_hex

    # Stabilize colored `note` tracks against matching speaker clusters without changing `kind`
    for t in tracks:
        if t.kind != "note" or t.color_mode == "uncolored" or t.color_hex.upper() == "#FFFFFF":
            continue
        trgb = hex_to_rgb(t.color_hex)
        best_cl = None
        best_de = 999.0
        for cl in clusters:
            de = cie_delta_e(trgb, cl["median"])
            if de < best_de:
                best_de = de
                best_cl = cl
        if best_cl is not None and best_de <= cluster_delta_e:
            t.color_hex = rgb_to_hex(best_cl["median"])
            if best_cl["promoted_mode"] is not None:
                t.color_mode = best_cl["promoted_mode"]
            if best_cl["outline_hex"]:
                t.outline_hex = best_cl["outline_hex"]


def assign_direct_sample_colors(
    tracks: list[Track],
    cluster_delta_e: float = 10.0,
    palette: list[PaletteEntry] | None = None,
    label_delta_e: float = 18.0,
    label_hue_deg: float = 18.0,
    prefix: str = "角色",
) -> list[Track]:
    """Direct raw-subtitle color copy-paste with tight per-video clustering (zero color shift).

    Groups colored dialogue/card tracks within `cluster_delta_e` to absorb ±1-3 RGB compression
    jitter for the same speaker, then assigns each cluster its EXACT median raw RGB hex.
    Optionally borrows friendly style names from `palette` ONLY for naming without ever altering
    the sampled color value.
    """
    clusters: list[dict] = []
    for t in tracks:
        if t.kind not in ("dialogue", "card") or t.color_mode == "uncolored":
            continue
        rgb = hex_to_rgb(t.color_hex)
        best_c = None
        best_de = 999.0
        for cl in clusters:
            de = cie_delta_e(rgb, cl["median"])
            if de < best_de:
                best_de = de
                best_c = cl
        if best_c is not None and best_de <= cluster_delta_e:
            best_c["rgbs"].append(rgb)
            arr = np.array(best_c["rgbs"], dtype=np.float32)
            best_c["median"] = tuple(int(round(float(x))) for x in np.median(arr, axis=0))
            best_c["tracks"].append(t)
        else:
            clusters.append({"rgbs": [rgb], "median": rgb, "tracks": [t]})

    clusters.sort(key=lambda c: len(c["tracks"]), reverse=True)
    _stabilize_cluster_appearance(tracks, clusters, cluster_delta_e)
    used_names: set[str] = set()
    auto_idx = 1
    pal = palette or []
    for cl in clusters:
        med_rgb = cl["median"]
        hex_exact = rgb_to_hex(med_rgb)
        style: str | None = None
        if pal:
            ch_deg, _, _ = _rgb_to_hsv_deg(med_rgb)
            best_name = None
            best_de = 999.0
            for entry in pal:
                if entry.style_name in used_names:
                    continue
                e_rgb = hex_to_rgb(entry.hex_rgb)
                e_deg, _, _ = _rgb_to_hsv_deg(e_rgb)
                de = cie_delta_e(med_rgb, e_rgb)
                if de <= label_delta_e and hue_diff_deg(ch_deg, e_deg) <= label_hue_deg and de < best_de:
                    best_de = de
                    best_name = entry.style_name
            if best_name is not None:
                style = best_name
                used_names.add(best_name)
        if style is None:
            while f"{prefix}{auto_idx}#正文#1" in used_names:
                auto_idx += 1
            style = f"{prefix}{auto_idx}#正文#1"
            used_names.add(style)
            auto_idx += 1
        for t in cl["tracks"]:
            t.speaker_style = style
            t.color_hex = hex_exact

    for t in tracks:
        if t.kind in ("dialogue", "card") and t.color_mode == "uncolored":
            t.speaker_style = "原文同色#正文#1"
            t.color_hex = "#FFFFFF"
    return tracks


def cluster_speaker_colors(
    tracks: list[Track],
    delta_e_thresh: float = 12.0,
    prefix: str = "角色",
) -> list[Track]:
    """Palette-free automatic speaker color clustering for ANY multi-color show/series.

    Groups colored dialogue/card tracks by CIE Lab ΔE, sorts clusters by frequency descending
    (so main protagonist becomes `角色1#正文#1`, co-lead `角色2#正文#1`, ...), and assigns
    each cluster its median hex RGB for rock-solid consistency across the whole video.
    """
    clusters: list[dict] = []  # {"rgbs": [...], "median": (r,g,b), "tracks": [...]}
    for t in tracks:
        if t.kind not in ("dialogue", "card") or t.color_mode == "uncolored":
            continue
        rgb = hex_to_rgb(t.color_hex)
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
            best_c["tracks"].append(t)
        else:
            clusters.append({"rgbs": [rgb], "median": rgb, "tracks": [t]})

    clusters.sort(key=lambda c: len(c["tracks"]), reverse=True)
    _stabilize_cluster_appearance(tracks, clusters, delta_e_thresh)
    for idx, cl in enumerate(clusters, 1):
        style = f"{prefix}{idx}#正文#1"
        hx = rgb_to_hex(cl["median"])
        for t in cl["tracks"]:
            t.speaker_style = style
            t.color_hex = hx

    for t in tracks:
        if t.kind in ("dialogue", "card") and t.color_mode == "uncolored":
            t.speaker_style = "原文同色#正文#1"
    return tracks


def stabilize_video_speaker_colors(
    tracks: list[Track],
    palette: list[PaletteEntry],
    snap_delta_e: float = 14.0,
) -> list[Track]:
    """Within one video, stabilize borderline tracks falling within ΔE < snap_delta_e
    of an established high-frequency speaker cluster (prevents single-frame flicker).
    """
    counts: dict[str, list[tuple[int, int, int]]] = {}
    for t in tracks:
        if t.kind in ("dialogue", "card") and t.speaker_style != "原文同色#正文#1" and t.obs_count >= 3:
            counts.setdefault(t.speaker_style, []).append(hex_to_rgb(t.color_hex))
    anchors: dict[str, tuple[int, int, int]] = {}
    for style, rgbs in counts.items():
        if len(rgbs) >= 2:
            arr = np.array(rgbs, dtype=np.float32)
            anchors[style] = tuple(int(round(float(x))) for x in np.median(arr, axis=0))  # type: ignore[assignment]
    if not anchors:
        return tracks

    for t in tracks:
        if t.kind not in ("dialogue", "card") or t.color_mode == "uncolored":
            continue
        if t.speaker_style != "原文同色#正文#1" and t.obs_count >= 3:
            continue
        trgb = hex_to_rgb(t.color_hex)
        best_s, best_de = None, 999.0
        for style, argb in anchors.items():
            de = cie_delta_e(trgb, argb)
            if de < best_de:
                best_de = de
                best_s = style
        if best_s is not None and best_de <= snap_delta_e:
            t.speaker_style = best_s
            t.color_hex = rgb_to_hex(anchors[best_s])
    return tracks
