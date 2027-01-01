# -*- coding: utf-8 -*-
"""Mode 2 timing engine: Single-pass Det-Track + 1-frame boundary refinement + flash bridging
+ same-text stitch + zero-gap hard-cut snap + same-speaker multi-line merge + lazy batched Rec.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import difflib
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from autosub.config.schema import ProjectConfig
from autosub.core.color import (
    ColorResult,
    assign_direct_sample_colors,
    cie_delta_e,
    cluster_speaker_colors,
    extract_subtitle_color,
    extract_track_color_multiframe,
    hex_to_rgb,
    hue_diff_deg,
    stabilize_video_speaker_colors,
)
from autosub.core.models import DetBox, Track, TrackKind
from autosub.core.video_io import (
    FrameRingBuffer,
    RawFrameWindow,
    decode_frame_ffmpeg_exact,
    iter_video_frames,
    probe_video,
)
from autosub.timing.ocr_runtime import (
    OcrCache,
    OnnxDetector,
    OnnxRecognizer,
    hash_bytes,
    model_fingerprint,
)
from autosub.timing.track_classifier import (
    classify_box_kind,
    compute_halo_score,
    filter_tracks_by_fingerprint,
)
from autosub.timing.transition_detector import (
    TransitionTracker,
    extract_transition_tracks,
)

_PURE_NUM_RE = re.compile(r"^[\d,\.\s\-\+:：/%]+$")
_PURE_DEBRIS_PUNCT_RE = re.compile(r"^(?:[\.,\-_'\"`~^:;•●・·#]|[,\-_'\"`~^:;•●・·#]+|\.{1,2})$")
_RHYTHM_SYM_RE = re.compile(r"^[0-9Oo〇○●•・·×✕△▽□■!！+＋\-−－=＝÷*/／<>＜＞]+$")
_SINGLE_ASCII_LETTER_RE = re.compile(r"^[A-Za-z]$")
_SHORT_ASCII_ALPHA_RE = re.compile(r"^[A-Za-z]{2,4}$")
_LANDOLT_RING_RE = re.compile(r"^[COo0c〇○●◎]+$")
_PURE_LATIN_GIB_RE = re.compile(r"^[A-Za-z0-9\s\.\-_,:;!?'\"`~]+$")
_SUSPECT_ELLIPSIS_MISREAD_RE = re.compile(r"^[08oO°。〇○●・･\.]{2,4}$")
_TINY_ZERO_PROP_RE = re.compile(r"^[08oO°。〇○●\.]{2,5}$")


def _is_landolt_ring_prop(txt: str) -> bool:
    """Reject eye-chart Landolt ring sequences (e.g., 'COOC', 'OCCO') containing both C and O/0 glyphs."""
    s = txt.strip()
    if len(s) < 3 or not _LANDOLT_RING_RE.match(s):
        return False
    has_c = ("C" in s) or ("c" in s)
    has_o = any(ch in s for ch in "Oo0〇○●◎")
    return has_c and has_o


def _is_tiny_concurrent_digit_glitch(tr: Track, peers: list[Track]) -> bool:
    """Drop fleeting tiny 1-digit false positives hugging a wider concurrent dialogue (e.g., hair/accessory '1'/'0')."""
    if tr.kind != "dialogue":
        return False
    txt = tr.jp_text.strip()
    if len(txt) != 1 or not txt.isdigit():
        return False
    dur_ms = tr.end_ms - tr.start_ms
    wn = tr.bbox[2] - tr.bbox[0]
    hn = tr.bbox[3] - tr.bbox[1]
    if dur_ms > 280 or wn > 0.12 or hn > 0.06:
        return False
    return any(
        o is not tr
        and o.kind == "dialogue"
        and len(o.jp_text.strip()) >= 2
        and (o.bbox[2] - o.bbox[0]) >= 0.25
        and o.start_ms < tr.end_ms - 40
        and tr.start_ms < o.end_ms - 40
        for o in peers
    )


def _is_tiny_concurrent_zero_prop(tr: Track, peers: list[Track]) -> bool:
    """Drop tiny round/dot-digit prop hallucinations ('000'/'00'/'.88.'/'..8.') concurrent with wide JP dialogue."""
    if tr.kind != "dialogue":
        return False
    s = tr.jp_text.strip()
    if not _TINY_ZERO_PROP_RE.match(s) or not any(ch in "08oO〇○●" for ch in s):
        return False
    wn = tr.bbox[2] - tr.bbox[0]
    hn = tr.bbox[3] - tr.bbox[1]
    is_dot_digit = ("." in s) or ("8" in s)
    max_w = 0.16 if is_dot_digit else 0.10
    max_h = 0.048 if is_dot_digit else 0.055
    if wn > max_w or hn > max_h:
        return False
    dur_ms = max(1, tr.end_ms - tr.start_ms)
    return any(
        o is not tr
        and o.kind == "dialogue"
        and _has_cjk_or_kana(o.jp_text)
        and (o.bbox[2] - o.bbox[0]) >= 0.25
        and (min(tr.end_ms, o.end_ms) - max(tr.start_ms, o.start_ms)) >= dur_ms * 0.50
        for o in peers
    )


def _resolve_secondary_rec_paths(cfg: ProjectConfig) -> tuple[str, str] | None:
    """Return (model_path, dict_path) for optional secondary CJK recognizer if available on disk."""
    from autosub.runtime_paths import default_secondary_rec_paths
    m = (cfg.timing.secondary_rec_model or "").strip()
    d = (cfg.timing.secondary_rec_dict or "").strip()
    if m and d and Path(m).exists() and Path(d).exists():
        return (m, d)
    return default_secondary_rec_paths()


_COMMON_EN_WORDS = frozenset({
    "OK", "NG", "VS", "TV", "CM", "BGM", "SNS", "FPS", "END", "NEW", "OLD", "YES", "NO", "OFF",
    "GO", "HP", "MP", "AI", "PC", "CD",
    "MAX", "MIN", "TOP", "PRO", "VIP", "MVP", "DNA", "NPC", "WIN", "LOSE", "GOOD", "BAD", "LOVE",
    "FLAG", "GAME", "OVER", "STOP", "START", "FREE", "NEXT", "OPEN", "CLOSE", "HIGH", "LOW",
    "TIME", "PLAY", "SAVE", "LOAD", "EXIT", "BACK", "MENU", "INFO", "HELP", "LIVE", "TEST",
    "QUIZ", "GOAL", "RANK", "SCORE", "LEVEL", "STAGE", "CLEAR", "BONUS", "MAGIC", "POWER",
    "SUPER", "HYPER", "ULTRA", "FINAL", "WORLD", "JAPAN", "TOKYO", "CHECK", "ERROR", "READY",
    "FIGHT", "SPEED", "CLICK", "PRESS", "ENTER", "SPACE", "SHIFT", "HEART", "DREAM", "HAPPY",
    "SMILE", "LUCKY", "SORRY", "THANK", "HELLO", "PEACE", "DEATH", "PARTY", "CLASS", "STORY",
    "EVENT", "TITLE", "SCENE", "MUSIC", "VIDEO", "AUDIO", "IMAGE", "PHOTO", "COLOR", "WHITE",
    "BLACK", "GREEN", "WATER", "LIGHT", "NIGHT", "FIRST", "AGAIN", "NEVER", "THINK", "RIGHT",
    "WRONG", "GREAT", "SHORT", "LONG", "SMALL", "LARGE", "POINT", "VALUE", "TOTAL", "COUNT",
    "ROUND", "MATCH", "BREAK", "GUARD", "SKILL", "ITEMS", "EQUIP", "QUEST", "TRUTH", "FALSE",
    "EMPTY", "DUMMY",
})


def _has_cjk_or_kana(s: str) -> bool:
    return any("\u3040" <= ch <= "\u9fff" for ch in s)


def _is_suspect_latin_ocr(txt: str) -> bool:
    """True for zero-CJK OCR outputs with >=3 uppercase ASCII letters not all in common English words
    (e.g., art-katakana misreads like 'TEUPT', 'TOUPT', '『TUJ', '『NTUJ').
    """
    s = (txt or "").strip()
    if not s or _has_cjk_or_kana(s):
        return False
    if sum(1 for c in s if "A" <= c <= "Z") < 3:
        return False
    tokens = [tok.upper() for tok in re.findall(r"[A-Za-z]+", s) if tok]
    if not tokens:
        return False
    return not all(tok in _COMMON_EN_WORDS for tok in tokens)


def _pad_crop_replicate(crop: np.ndarray) -> np.ndarray:
    if crop is None or crop.size == 0 or crop.ndim < 2 or crop.shape[0] < 8 or crop.shape[1] < 8:
        return crop
    return cv2.copyMakeBorder(crop, 8, 8, 12, 12, cv2.BORDER_REPLICATE)


def _normalize_ocr_trailing_infinity(txt: str) -> str:
    """Normalize stylized trailing ellipsis misread as '∞' after CJK/kana text (e.g., これで今回も∞ -> …)."""
    s = (txt or "").strip()
    if len(s) >= 2 and s.endswith("∞") and _has_cjk_or_kana(s[:-1]):
        return s[:-1] + "…"
    return txt


def _is_three_dot_ellipsis_crop(crop: np.ndarray) -> bool:
    """Detect stylized 3-dot ellipsis ('•••') misread as hollow digits/symbols (e.g. '88').

    Requires exactly 3 interior, border-detached, collinear, evenly spaced, near-circular,
    solid (zero significant holes) blobs in chroma, white, or dark HSV masks.
    """
    if crop is None or crop.ndim != 3 or crop.shape[0] < 12 or crop.shape[1] < 24:
        return False
    ch, cw = crop.shape[:2]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    s_ch = hsv[:, :, 1]
    v_ch = hsv[:, :, 2]
    masks = (
        ((s_ch >= 45) & (v_ch >= 55)).astype(np.uint8) * 255,
        ((v_ch >= 185) & (s_ch <= 50)).astype(np.uint8) * 255,
        (v_ch <= 75).astype(np.uint8) * 255,
    )
    min_speck = max(12.0, cw * ch * 0.002)
    for mask_u8 in masks:
        contours, hierarchy = cv2.findContours(mask_u8, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
        if hierarchy is None or not contours:
            continue
        hier = hierarchy[0]
        interior_blobs: list[tuple[int, int, int, int, float, int]] = []
        for i, cnt in enumerate(contours):
            if hier[i][3] != -1:
                continue
            x, y, w, h = cv2.boundingRect(cnt)
            if not (x >= 1 and y >= 1 and x + w <= cw - 1 and y + h <= ch - 1):
                continue
            area = float(cv2.contourArea(cnt))
            if area < min_speck:
                continue
            # Use rasterized mask pixel count inside the bounding box so small circles
            # aren't underestimated by contourArea()'s half-pixel center polygon shrink.
            interior_blobs.append((x, y, w, h, area, i))
        if len(interior_blobs) != 3:
            continue
        valid = True
        dots: list[tuple[float, float, int, int, float]] = []
        for x, y, w, h, outer_area, idx in interior_blobs:
            hole_area = 0.0
            for c_idx, c_cnt in enumerate(contours):
                if hier[c_idx][3] == idx:
                    hole_area += float(cv2.contourArea(c_cnt))
            if hole_area >= 0.05 * outer_area:
                valid = False
                break
            if not (max(4.0, cw * 0.06) <= w <= cw * 0.32 and max(4.0, ch * 0.12) <= h <= ch * 0.55):
                valid = False
                break
            aspect = w / float(h)
            px_area = float(cv2.countNonZero(mask_u8[y : y + h, x : x + w]))
            fill = px_area / float(max(1, w * h))
            if not (0.75 <= aspect <= 1.35 and fill >= 0.65):
                valid = False
                break
            dots.append((x + 0.5 * w, y + 0.5 * h, w, h, px_area))
        if not valid:
            continue
        dots.sort(key=lambda d: d[0])
        cxs = [d[0] for d in dots]
        ycs = [d[1] for d in dots]
        ws = [d[2] for d in dots]
        hs = [d[3] for d in dots]
        areas = [d[4] for d in dots]
        if (min(ws) / float(max(ws))) < 0.72:
            continue
        if (min(hs) / float(max(hs))) < 0.72:
            continue
        if (min(areas) / max(areas)) < 0.62:
            continue
        med_w = float(np.median(ws))
        med_h = float(np.median(hs))
        if (max(ycs) - min(ycs)) > 0.35 * med_h:
            continue
        dx1 = cxs[1] - cxs[0]
        dx2 = cxs[2] - cxs[1]
        if dx1 < med_w * 1.15 or dx2 < med_w * 1.15:
            continue
        if (min(dx1, dx2) / max(dx1, dx2)) < 0.72:
            continue
        x0_left = dots[0][0] - 0.5 * dots[0][2]
        x2_right = dots[2][0] + 0.5 * dots[2][2]
        if (x2_right - x0_left) < cw * 0.42:
            continue
        return True
    return False


def _cjk_char_ratio(txt: str) -> tuple[int, float]:
    s = (txt or "").strip()
    if not s:
        return 0, 0.0
    n = sum(1 for ch in s if "\u3040" <= ch <= "\u9fff")
    return n, n / float(len(s))


def _has_latin_diacritic_or_backtick(s: str) -> bool:
    return any((0x00C0 <= ord(ch) <= 0x024F) or ch == "`" for ch in s)


def _should_accept_secondary_ocr(orig_txt: str, orig_conf: float, sec_txt: str, sec_conf: float) -> bool:
    """Adopt secondary recognizer result only on clear confidence/script improvement with length-drop guard."""
    st = (sec_txt or "").strip()
    ot = (orig_txt or "").strip()
    if not st:
        return False
    if st == ot:
        return sec_conf > orig_conf + 0.04
    # Reject European diacritic/backtick junk (e.g. '`ö', '`ü') when secondary has zero CJK/kana.
    if (not _has_cjk_or_kana(st)) and _has_latin_diacritic_or_backtick(st):
        return False
    # Never upgrade a low-conf 1-char non-CJK glitch ('I', 'O') to a 1-char token unless ultra-confident.
    if (not _has_cjk_or_kana(ot)) and orig_conf < 0.45 and len(ot) == 1 and len(st) <= 1 and sec_conf < 0.90:
        return False
    suspect_lat = _is_suspect_latin_ocr(ot)
    # Guard against symbol-dropping models (e.g., '○○と○○が' -> 'とが' at conf=1.00)
    if (not suspect_lat) and len(ot) >= 4 and len(st) < len(ot) * 0.65:
        return False
    if not ot:
        return sec_conf >= 0.55
    cjk_n, cjk_ratio = _cjk_char_ratio(st)
    if suspect_lat or _PURE_LATIN_GIB_RE.match(ot):
        if cjk_n >= 2 and cjk_ratio >= 0.55 and sec_conf >= 0.58:
            return True
        if cjk_n >= 1 and sec_conf >= max(0.65, orig_conf - 0.05):
            return True
    if _has_cjk_or_kana(ot):
        return sec_conf >= orig_conf + 0.08
    return sec_conf >= orig_conf + 0.04


def _is_stray_single_ascii_ghost(tr: Track, peers: list[Track]) -> bool:
    """Drop bare single Latin letters ('N', 'm', 'J', 'T') from art/hair/stripe false positives
    when overlapping a real multi-char dialogue or short/lower-confidence.
    Preserves digits ('1', '666'), multi-char ASCII ('OK', 'NG'), and all CJK/kana lines.
    """
    if tr.kind != "dialogue":
        return False
    txt = tr.jp_text.strip()
    if not _SINGLE_ASCII_LETTER_RE.match(txt):
        return False
    dur_ms = tr.end_ms - tr.start_ms
    if dur_ms < 550 or tr.ocr_conf < 0.85:
        return True
    return any(
        o is not tr
        and o.kind == "dialogue"
        and len(o.jp_text.strip()) >= 2
        and o.start_ms < tr.end_ms - 60
        and tr.start_ms < o.end_ms - 60
        for o in peers
    )


def _is_low_conf_latin_debris(tr: Track, peers: list[Track]) -> bool:
    """Drop low-confidence short ASCII-only hallucinations/prop fragments (e.g. 'AN' c=0.54, 'ugy' c=0.66).

    Preserves common English words ('OK', 'NG'), high-confidence acronyms (>= 0.72), and all CJK/kana lines.
    """
    if tr.kind not in ("dialogue", "title", "note") or tr.ocr_conf >= 0.72:
        return False
    txt = tr.jp_text.strip()
    if not _SHORT_ASCII_ALPHA_RE.match(txt) or txt.upper() in _COMMON_EN_WORDS:
        return False
    dur_ms = tr.end_ms - tr.start_ms
    if dur_ms < 700:
        return True
    return any(
        o is not tr
        and o.kind == "dialogue"
        and _has_cjk_or_kana(o.jp_text)
        and o.start_ms < tr.end_ms - 60
        and tr.start_ms < o.end_ms - 60
        for o in peers
    )


_LEGAL_CORP_RE = re.compile(r"(Inc\.?|LLC|Corp\.?|Ltd\.?|Plott|商標|登録|All\s*Rights\s*Reserved)", re.IGNORECASE)
_LEGAL_BRAND_RE = re.compile(r"(Apple|Google|App\s*Store|Play)", re.IGNORECASE)
_STORE_BADGE_RE = re.compile(r"^(AppStore|GooglePlay|DownloadontheAppStore|GETITONGooglePlay)$", re.IGNORECASE)
_SHORT_LATIN_PROP_RE = re.compile(r"^[A-Za-z]{1,2}$")
_LEADING_ASCII_PRINT_LINE_RE = re.compile(r"^[a-z]{3,6}\\N(.+)$", re.DOTALL)


def _is_legal_or_store_boilerplate(tr: Track) -> bool:
    """Reject mobile-game promo trademark disclaimers and standalone app-store badges."""
    if tr.kind not in ("dialogue", "note", "title"):
        return False
    txt = (tr.jp_text or "").strip()
    if not txt:
        return False
    if re.search(r"(©|\(C\)|®|™)", txt) and _LEGAL_CORP_RE.search(txt):
        return True
    if ("商標です" in txt or "の商標" in txt) and _LEGAL_BRAND_RE.search(txt):
        return True
    compact = re.sub(r"[\s\\N\.,!?:;()（）\[\]・\-_]+", "", txt)
    if tr.kind in ("dialogue", "note") and _STORE_BADGE_RE.match(compact):
        hn = tr.bbox[3] - tr.bbox[1]
        xc = 0.5 * (tr.bbox[0] + tr.bbox[2])
        if tr.color_mode == "uncolored" or hn < 0.06 or abs(xc - 0.5) > 0.14:
            return True
    return False


def _is_giant_short_prop(tr: Track, cfg: ProjectConfig) -> bool:
    """Reject oversized <=2-char horizontal props (e.g., shirt `死`, prop `TE`)."""
    if cfg.is_vertical or tr.kind != "dialogue":
        return False
    txt = (tr.jp_text or "").strip()
    if not txt or "\\N" in txt or len(txt) > 2:
        return False
    return (tr.bbox[3] - tr.bbox[1]) > 0.275


def _is_concurrent_short_latin_prop(tr: Track, peers: list[Track]) -> bool:
    """Reject 1-2 char non-word Latin props (e.g., `TE`) overlapping real CJK dialogue."""
    if tr.kind != "dialogue":
        return False
    txt = (tr.jp_text or "").strip()
    if not _SHORT_LATIN_PROP_RE.match(txt) or txt.upper() in _COMMON_EN_WORDS:
        return False
    hn = tr.bbox[3] - tr.bbox[1]
    xc = 0.5 * (tr.bbox[0] + tr.bbox[2])
    if not (tr.ocr_conf < 0.92 or hn > 0.24 or abs(xc - 0.5) > 0.14 or tr.color_mode == "uncolored"):
        return False
    dur_ms = max(1, tr.end_ms - tr.start_ms)
    need_ov = max(120, int(0.50 * dur_ms))
    return any(
        o is not tr
        and o.kind == "dialogue"
        and _has_cjk_or_kana(o.jp_text)
        and len((o.jp_text or "").strip()) >= 2
        and (min(tr.end_ms, o.end_ms) - max(tr.start_ms, o.start_ms)) >= need_ov
        for o in peers
    )


def _is_prop_line_pair(g_a: Track, g_b: Track) -> bool:
    """True when an upper tiny shirt-print token (`happy` / uncolored `死`) would fuse onto CJK dialogue below."""
    if g_a.kind != "dialogue" or g_b.kind != "dialogue":
        return False
    upper, lower = (g_a, g_b) if g_a.bbox[1] <= g_b.bbox[1] else (g_b, g_a)
    ut = (upper.jp_text or "").strip()
    lt = (lower.jp_text or "").strip()
    if len(lt) >= 4 and _has_cjk_or_kana(lt):
        if re.fullmatch(r"[a-z]{1,6}", ut):
            return True
        if len(ut) <= 1 and (upper.color_mode != lower.color_mode or upper.color_mode == "uncolored"):
            return True
    return False


def _is_overhead_numeric_prop(tr: Track, cfg: ProjectConfig) -> bool:
    """Drop pure-numeric props floating above the main dialogue band (e.g., forehead counters/scores/timers)."""
    if not cfg.is_vertical or tr.kind != "dialogue":
        return False
    yc = 0.5 * (tr.bbox[1] + tr.bbox[3])
    if yc >= cfg.dialogue_y_range[0]:
        return False
    txt = tr.jp_text.strip().replace("\\N", " ")
    return bool(txt and _PURE_NUM_RE.match(txt))


def _bbox_iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    aa = max(1e-6, (a[2] - a[0]) * (a[3] - a[1]))
    ab = max(1e-6, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / (aa + ab - inter)


def _crop_thumb_halo(bgr: np.ndarray, box: DetBox) -> np.ndarray:
    """Extract binary white-halo/stroke silhouette thumb (48x16) invariant to moving backgrounds."""
    h, w = bgr.shape[:2]
    x1 = max(0, int(round(box.x1)))
    y1 = max(0, int(round(box.y1)))
    x2 = min(w, int(round(box.x2)))
    y2 = min(h, int(round(box.y2)))
    if x2 - x1 < 4 or y2 - y1 < 4:
        return np.zeros((16, 48), dtype=np.uint8)
    crop = bgr[y1:y2, x1:x2]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    # Bright white outer halo + dark inner stroke silhouette
    white = ((hsv[:, :, 1] < 55) & (hsv[:, :, 2] > 205)).astype(np.uint8) * 255
    return cv2.resize(white, (48, 16), interpolation=cv2.INTER_AREA)


def _crop_thumb_gray(bgr: np.ndarray, box: DetBox) -> np.ndarray:
    h, w = bgr.shape[:2]
    x1 = max(0, int(round(box.x1)))
    y1 = max(0, int(round(box.y1)))
    x2 = min(w, int(round(box.x2)))
    y2 = min(h, int(round(box.y2)))
    if x2 - x1 < 4 or y2 - y1 < 4:
        return np.zeros((16, 48), dtype=np.uint8)
    gray = cv2.cvtColor(bgr[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
    return cv2.resize(gray, (48, 16), interpolation=cv2.INTER_AREA)


def _crop_sharpness(bgr: np.ndarray, box: DetBox) -> float:
    h, w = bgr.shape[:2]
    x1 = max(0, int(round(box.x1)))
    y1 = max(0, int(round(box.y1)))
    x2 = min(w, int(round(box.x2)))
    y2 = min(h, int(round(box.y2)))
    if x2 - x1 < 6 or y2 - y1 < 6:
        return 0.0
    gray = cv2.cvtColor(bgr[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def _crop_box(bgr: np.ndarray, box: DetBox, pad: int = 3) -> np.ndarray:
    h, w = bgr.shape[:2]
    x1 = max(0, int(round(box.x1)) - pad)
    y1 = max(0, int(round(box.y1)) - pad)
    x2 = min(w, int(round(box.x2)) + pad)
    y2 = min(h, int(round(box.y2)) + pad)
    return bgr[y1:y2, x1:x2].copy()


def _dedup_overlapping_same_row(boxes: list[DetBox]) -> list[DetBox]:
    if len(boxes) <= 1:
        return boxes
    kept: list[DetBox] = []
    for b in sorted(boxes, key=lambda x: x.score, reverse=True):
        bt = (b.x1, b.y1, b.x2, b.y2)
        area_b = max(1e-6, b.bw * b.bh)
        drop = False
        replace_idx: int | None = None
        for idx, k in enumerate(kept):
            kt = (k.x1, k.y1, k.x2, k.y2)
            if _bbox_iou(bt, kt) > 0.65:
                drop = True
                break
            ix1, iy1 = max(b.x1, k.x1), max(b.y1, k.y1)
            ix2, iy2 = min(b.x2, k.x2), min(b.y2, k.y2)
            iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
            inter = iw * ih
            if inter <= 0.0:
                continue
            y_ov = ih / max(1e-6, min(b.bh, k.bh))
            if y_ov < 0.60:
                continue
            area_k = max(1e-6, k.bw * k.bh)
            # Never let a tiny high-score 1-char sub-box kill a full-line box on the same row
            if b.bw > k.bw * 1.8 and (inter / area_k) >= 0.65:
                replace_idx = idx
                break
            if (inter / min(area_b, area_k)) >= 0.65:
                drop = True
                break
            if (inter / area_b) >= 0.42 and b.bw < k.bw * 0.55:
                drop = True
                break
        if replace_idx is not None:
            kept[replace_idx] = b
        elif not drop:
            kept.append(b)
    kept.sort(key=lambda b: (b.y1, b.x1))
    return kept


def dedup_contained_tracks(tracks: list[Track]) -> list[Track]:
    """Drop smaller sub-boxes / overlapping edge fragments contained inside a concurrent full-line track."""
    if len(tracks) <= 1:
        return tracks

    def _area(t: Track) -> float:
        return max(0.0, t.bbox[2] - t.bbox[0]) * max(0.0, t.bbox[3] - t.bbox[1])

    kept: list[Track] = []
    for tr in sorted(tracks, key=lambda t: (_area(t), t.ocr_conf), reverse=True):
        if tr.kind not in ("dialogue", "title", "card"):
            kept.append(tr)
            continue
        tr_w = max(1e-6, tr.bbox[2] - tr.bbox[0])
        tr_h = max(1e-6, tr.bbox[3] - tr.bbox[1])
        area_tr = tr_w * tr_h
        drop = False
        for k in kept:
            if k.kind != tr.kind and {k.kind, tr.kind} != {"dialogue", "card"}:
                continue
            t_ov = min(tr.end_ms, k.end_ms) - max(tr.start_ms, k.start_ms)
            min_dur = max(1, min(tr.end_ms - tr.start_ms, k.end_ms - k.start_ms))
            if (t_ov / float(min_dur)) < 0.60:
                continue
            # Require temporal containment inside k so sequential overlapping lines are never deleted
            if not (tr.start_ms >= k.start_ms - 180 and tr.end_ms <= k.end_ms + 180):
                continue
            ix1, iy1 = max(tr.bbox[0], k.bbox[0]), max(tr.bbox[1], k.bbox[1])
            ix2, iy2 = min(tr.bbox[2], k.bbox[2]), min(tr.bbox[3], k.bbox[3])
            iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
            inter = iw * ih
            if inter <= 0.0:
                continue
            k_w = max(1e-6, k.bbox[2] - k.bbox[0])
            k_h = max(1e-6, k.bbox[3] - k.bbox[1])
            y_ov = ih / max(1e-6, min(tr_h, k_h))
            if k.kind != tr.kind:
                if _text_similar(k.jp_text, tr.jp_text) and _bbox_iou(k.bbox, tr.bbox) >= 0.35:
                    drop = True
                    break
                continue
            if (inter / area_tr) >= 0.65:
                drop = True
                break
            if y_ov >= 0.65 and (inter / area_tr) >= 0.42 and tr_w < k_w * 0.55:
                drop = True
                break
        if not drop:
            kept.append(tr)
    return kept


def dedup_scrolling_feed_tracks(tracks: list[Track], max_gap_ms: int = 5500) -> list[Track]:
    """Deduplicate upward-scrolling narrow chat/feed bubbles while preserving the first appearance."""
    if len(tracks) <= 1:
        return tracks
    ordered = sorted(tracks, key=lambda t: (t.start_ms, -t.bbox[1], t.bbox[0]))
    hosts: list[dict] = []  # {"track": Track, "last_end_ms": int, "last_y1": float, "norm": str}
    dropped: set[int] = set()
    for idx, tr in enumerate(ordered):
        if tr.kind not in ("dialogue", "note", "card"):
            continue
        wn = tr.bbox[2] - tr.bbox[0]
        hn = tr.bbox[3] - tr.bbox[1]
        if hn > 0.068 or wn > 0.50:
            continue
        ntr = _norm_text(tr.jp_text)
        if len(ntr) < 3:
            continue
        matched_h: dict | None = None
        for h in reversed(hosts):
            ht: Track = h["track"]
            if tr.start_ms > h["last_end_ms"] + max_gap_ms:
                continue
            # Require strict upward scroll drift from last seen position
            if tr.bbox[1] >= h["last_y1"] - 0.015:
                continue
            hw = max(1e-4, ht.bbox[2] - ht.bbox[0])
            x_ov = min(tr.bbox[2], ht.bbox[2]) - max(tr.bbox[0], ht.bbox[0])
            if x_ov < 0.55 * min(wn, hw):
                continue
            hn_txt = h["norm"]
            sim_ok = (ntr == hn_txt) or (
                min(len(ntr), len(hn_txt)) >= 4
                and difflib.SequenceMatcher(None, ntr, hn_txt).ratio() >= 0.80
            )
            if sim_ok:
                matched_h = h
                break
        if matched_h is not None:
            matched_h["last_end_ms"] = max(matched_h["last_end_ms"], tr.end_ms)
            matched_h["last_y1"] = min(matched_h["last_y1"], tr.bbox[1])
            ht = matched_h["track"]
            if tr.ocr_conf > ht.ocr_conf + 0.05 and len(tr.jp_text.strip()) >= len(ht.jp_text.strip()):
                ht.jp_text = tr.jp_text
                ht.ocr_conf = tr.ocr_conf
            # Prefer dialogue over note for first-appearance chat bubble if it ever stayed on screen
            if ht.kind == "note" and tr.kind == "dialogue":
                ht.kind = "dialogue"
            dropped.add(idx)
        else:
            hosts.append({"track": tr, "last_end_ms": tr.end_ms, "last_y1": tr.bbox[1], "norm": ntr})

    kept = [t for i, t in enumerate(ordered) if i not in dropped]
    # Also cap lingering scroll hosts (> 4500ms) when newer bubbles appear in the same horizontal column
    for tr in kept:
        if tr.kind not in ("dialogue", "note") or (tr.end_ms - tr.start_ms) <= 4500:
            continue
        wn = tr.bbox[2] - tr.bbox[0]
        hn = tr.bbox[3] - tr.bbox[1]
        if hn > 0.068 or wn > 0.50:
            continue
        for o in kept:
            if o is tr or o.kind not in ("dialogue", "note") or o.start_ms <= tr.start_ms + 1800 or o.start_ms >= tr.end_ms:
                continue
            ow = max(1e-4, o.bbox[2] - o.bbox[0])
            oh = o.bbox[3] - o.bbox[1]
            if oh > 0.068 or ow > 0.50:
                continue
            if (min(tr.bbox[2], o.bbox[2]) - max(tr.bbox[0], o.bbox[0])) >= 0.55 * min(wn, ow):
                if abs(o.bbox[1] - tr.bbox[1]) <= 0.08:
                    tr.end_ms = min(tr.end_ms, o.start_ms + 80)
                    break
    return kept


def absorb_occluded_board_fragments(tracks: list[Track]) -> list[Track]:
    """Drop short partial-text remnants emitted when an upper static board gets occluded by concurrent bubbles."""
    if len(tracks) <= 1:
        return tracks
    dropped: set[int] = set()
    for i, b in enumerate(tracks):
        if b.kind not in ("dialogue", "note", "card"):
            continue
        nb = _norm_text(b.jp_text)
        if not nb or len(nb) > 4:
            continue
        bh = max(1e-4, b.bbox[3] - b.bbox[1])
        is_remnant = False
        for j, a in enumerate(tracks):
            if j == i or a.kind not in ("dialogue", "note", "card"):
                continue
            na = _norm_text(a.jp_text)
            if len(na) < len(nb) + 1 or nb == na or nb not in na:
                continue
            if (a.end_ms - a.start_ms) < 500:
                continue
            if not (-220 <= (b.start_ms - a.end_ms) <= 260):
                continue
            ah = max(1e-4, a.bbox[3] - a.bbox[1])
            iy = max(0.0, min(b.bbox[3], a.bbox[3]) - max(b.bbox[1], a.bbox[1]))
            uy = max(1e-4, max(b.bbox[3], a.bbox[3]) - min(b.bbox[1], a.bbox[1]))
            ix = max(0.0, min(b.bbox[2], a.bbox[2]) - max(b.bbox[0], a.bbox[0]))
            if (iy / uy) >= 0.45 and ix > 0.0:
                is_remnant = True
                break
        if not is_remnant:
            continue
        has_concurrent = any(
            k is not b and k.kind in ("dialogue", "note", "card")
            and k.start_ms < b.end_ms - 80 and b.start_ms < k.end_ms - 80
            and abs(0.5 * (k.bbox[1] + k.bbox[3]) - 0.5 * (b.bbox[1] + b.bbox[3])) > 0.08
            for k in tracks
        )
        if has_concurrent:
            dropped.add(i)
    return [t for i, t in enumerate(tracks) if i not in dropped]


def promote_horizontal_static_top_banners(tracks: list[Track], is_vertical: bool) -> list[Track]:
    """Reclassify long static top-band horizontal overlays overlapping >=2 lower dialogues as `note`."""
    if is_vertical:
        return tracks
    lower_dlgs = [t for t in tracks if t.kind == "dialogue" and 0.5 * (t.bbox[1] + t.bbox[3]) >= 0.55]
    for tr in tracks:
        if tr.kind != "dialogue":
            continue
        yc = 0.5 * (tr.bbox[1] + tr.bbox[3])
        if yc >= 0.22 or (tr.end_ms - tr.start_ms) < 4500:
            continue
        ov_cnt = sum(
            1 for d in lower_dlgs
            if d is not tr and (min(tr.end_ms, d.end_ms) - max(tr.start_ms, d.start_ms)) >= 200
        )
        if ov_cnt >= 2:
            tr.kind = "note"
    return tracks


def absorb_fade_tail_ghosts(tracks: list[Track]) -> list[Track]:
    """Absorb short duplicate or garbled fade-out tail tracks into their preceding card/title host."""
    if len(tracks) <= 1:
        return tracks
    ordered = sorted(tracks, key=lambda t: (t.start_ms, -(t.end_ms - t.start_ms), -t.ocr_conf))
    absorbed: set[int] = set()
    for i, tail in enumerate(ordered):
        if i in absorbed or tail.kind not in ("card", "title", "dialogue"):
            continue
        dur_b = tail.end_ms - tail.start_ms
        if dur_b > 600:
            continue
        nb = _norm_text(tail.jp_text)
        best_host: int | None = None
        for j, host in enumerate(ordered):
            if j == i or j in absorbed or host.kind not in ("card", "title"):
                continue
            dur_a = host.end_ms - host.start_ms
            if dur_a < max(600, int(dur_b * 1.8)):
                continue
            if _bbox_iou(host.bbox, tail.bbox) < 0.75:
                continue
            if tail.start_ms < host.start_ms + 150 or tail.start_ms > host.end_ms + 220:
                continue
            if tail.end_ms < host.end_ms - 150:
                continue
            if _text_similar(host.jp_text, tail.jp_text):
                best_host = j
                break
            na = _norm_text(host.jp_text)
            same_digits = [ch for ch in na if ch.isdigit()] == [ch for ch in nb if ch.isdigit()]
            if (
                len(na) >= 2
                and tail.start_ms <= host.end_ms + 100
                and tail.ocr_conf < 0.88
                and tail.ocr_conf < host.ocr_conf - 0.08
                and abs(len(na) - len(nb)) <= 1
                and same_digits
                and difflib.SequenceMatcher(None, na, nb).ratio() >= 0.40
            ):
                best_host = j
                break
        if best_host is not None:
            host = ordered[best_host]
            host.end_ms = max(host.end_ms, tail.end_ms)
            host.obs_count += tail.obs_count
            absorbed.add(i)
    return [t for idx, t in enumerate(ordered) if idx not in absorbed]


def _norm_text(s: str) -> str:
    return "".join(ch for ch in s if ch.isalnum())


def _text_similar(a: str, b: str) -> bool:
    na, nb = _norm_text(a), _norm_text(b)
    if not na or not nb:
        return a.strip() == b.strip() and bool(a.strip())
    if na == nb:
        return True
    if abs(len(na) - len(nb)) > 2:
        return False
    sh, lg = (na, nb) if len(na) <= len(nb) else (nb, na)
    hits = sum(1 for ch in sh if ch in lg)
    return (hits / float(len(lg))) >= 0.80


def _halo_sim_score(a: np.ndarray, b: np.ndarray) -> float:
    ba = (a > 64).astype(np.uint8)
    bb = (b > 64).astype(np.uint8)
    inter = int((ba & bb).sum())
    union = int((ba | bb).sum())
    return inter / float(max(1, union)) if union > 0 else 1.0


def _halo_shift_sim(a: np.ndarray, b: np.ndarray, max_shift: int = 4) -> float:
    """Shift-tolerant zero-mean NCC on 48x16 binary white-halo thumbs. Returns 0.0 for flat templates."""
    af = (a > 64).astype(np.float32)
    bf = (b > 64).astype(np.float32)
    if af.size == 0 or bf.size == 0 or af.shape != bf.shape:
        return 0.0
    if float(af.std()) < 1e-4 or float(bf.std()) < 1e-4:
        return 0.0
    pad = cv2.copyMakeBorder(bf, max_shift, max_shift, max_shift, max_shift, cv2.BORDER_CONSTANT, value=0.0)
    res = cv2.matchTemplate(pad, af, cv2.TM_CCOEFF_NORMED)
    val = float(np.max(res))
    return val if np.isfinite(val) else 0.0


def _gray_shift_ncc(a: np.ndarray, b: np.ndarray, max_shift: int = 3) -> float:
    """Shift-tolerant zero-mean NCC on grayscale thumbs (linearly invariant to alpha fade-out)."""
    if a is None or b is None or a.size == 0 or b.size == 0 or a.shape != b.shape:
        return 0.0
    af = a.astype(np.float32)
    bf = b.astype(np.float32)
    if float(af.std()) < 1e-3 or float(bf.std()) < 1e-3:
        return 0.0
    pad = cv2.copyMakeBorder(bf, max_shift, max_shift, max_shift, max_shift, cv2.BORDER_REPLICATE)
    res = cv2.matchTemplate(pad, af, cv2.TM_CCOEFF_NORMED)
    val = float(np.max(res))
    return val if np.isfinite(val) else 0.0


def _aligned_glyph_edge_similarity(
    crop_a: np.ndarray,
    crop_b: np.ndarray,
    max_shift: int = 4,
) -> tuple[float, float, float]:
    """Shift-aligned (g_ncc, sobel_grad_ncc, min_slice_grad_ncc) for flat/zero-halo subtitles.

    Uses un-dilated Sobel gradient correlation + grayscale NCC + 4-slice minimum correlation
    so moving backgrounds keep matching while dense Japanese text swaps and 1-char edits split cleanly.
    """
    if crop_a is None or crop_b is None or crop_a.size == 0 or crop_b.size == 0:
        return 0.0, 0.0, 0.0
    ha, wa = crop_a.shape[:2]
    hb, wb = crop_b.shape[:2]
    if ha < 8 or wa < 8 or hb < 8 or wb < 8:
        return 0.0, 0.0, 0.0
    th = min(48, max(24, min(ha, hb)))
    tw = min(220, max(24, int(round(min(wa / max(1, ha), wb / max(1, hb)) * th))))
    a = cv2.resize(crop_a, (tw, th), interpolation=cv2.INTER_AREA)
    b = cv2.resize(crop_b, (tw, th), interpolation=cv2.INTER_AREA)
    ga = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gb = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY).astype(np.float32)
    if float(ga.std()) < 1e-3 or float(gb.std()) < 1e-3:
        return 0.0, 0.0, 0.0
    pad_gb = cv2.copyMakeBorder(gb, max_shift, max_shift, max_shift, max_shift, cv2.BORDER_REPLICATE)
    _, g_ncc, _, loc = cv2.minMaxLoc(cv2.matchTemplate(pad_gb, ga, cv2.TM_CCOEFF_NORMED))
    dx = loc[0] - max_shift
    dy = loc[1] - max_shift
    sobel_a = np.hypot(cv2.Sobel(ga, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(ga, cv2.CV_32F, 0, 1, ksize=3))
    sobel_b = np.hypot(cv2.Sobel(gb, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(gb, cv2.CV_32F, 0, 1, ksize=3))
    if float(sobel_a.std()) < 1e-3 or float(sobel_b.std()) < 1e-3:
        return float(g_ncc) if np.isfinite(g_ncc) else 0.0, 0.0, 0.0
    pad_sb = cv2.copyMakeBorder(sobel_b, max_shift, max_shift, max_shift, max_shift, cv2.BORDER_CONSTANT, value=0.0)
    _, grad_ncc, _, _ = cv2.minMaxLoc(cv2.matchTemplate(pad_sb, sobel_a, cv2.TM_CCOEFF_NORMED))
    ax1, ay1 = max(0, -dx), max(0, -dy)
    ax2, ay2 = min(tw, tw - dx), min(th, th - dy)
    bx1, by1 = max(0, dx), max(0, dy)
    bx2, by2 = min(tw, tw + dx), min(th, th + dy)
    if ax2 - ax1 < 12 or ay2 - ay1 < 10:
        return 0.0, 0.0, 0.0
    sa_ov = sobel_a[ay1:ay2, ax1:ax2]
    sb_ov = sobel_b[by1:by2, bx1:bx2]
    ov_w = ax2 - ax1
    n_slices = 4 if ov_w >= 48 else (2 if ov_w >= 24 else 1)
    min_gsl = 1.0
    for s_i in range(n_slices):
        sx1 = int(s_i * ov_w / n_slices)
        sx2 = int((s_i + 1) * ov_w / n_slices)
        p1, p2 = sa_ov[:, sx1:sx2], sb_ov[:, sx1:sx2]
        s1_std = float(p1.std())
        s2_std = float(p2.std())
        if s1_std > 5.0 and s2_std > 5.0:
            v = float(np.corrcoef(p1.ravel(), p2.ravel())[0, 1])
            if np.isfinite(v):
                min_gsl = min(min_gsl, v)
        elif (s1_std > 5.0) != (s2_std > 5.0):
            # One slice has clear glyph edges while the other is blank -> force split!
            min_gsl = 0.0
    g_out = float(g_ncc) if np.isfinite(g_ncc) else 0.0
    s_out = float(grad_ncc) if np.isfinite(grad_ncc) else 0.0
    return g_out, s_out, min_gsl


def _same_track_match(
    active: "_ActiveTrack",
    norm_box: tuple[float, float, float, float],
    kind: TrackKind,
    thumb_gray: np.ndarray,
    thumb_halo: np.ndarray,
    color: ColorResult,
    cfg: ProjectConfig,
    shake_ncc_thresh: float = 0.64,
    crop_bgr: np.ndarray | None = None,
) -> bool:
    iou = _bbox_iou(active.last_norm_box, norm_box)
    axc = 0.5 * (active.last_norm_box[0] + active.last_norm_box[2])
    nxc = 0.5 * (norm_box[0] + norm_box[2])
    ayc = 0.5 * (active.last_norm_box[1] + active.last_norm_box[3])
    nyc = 0.5 * (norm_box[1] + norm_box[3])
    ah = max(0.01, active.last_norm_box[3] - active.last_norm_box[1])
    nh = max(0.01, norm_box[3] - norm_box[1])
    y_close = abs(ayc - nyc) <= max(0.025, 0.55 * max(ah, nh))
    x_overlap = min(active.last_norm_box[2], norm_box[2]) - max(active.last_norm_box[0], norm_box[0])
    aw = max(1e-4, active.last_norm_box[2] - active.last_norm_box[0])
    nw = max(1e-4, norm_box[2] - norm_box[0])
    w_ratio = min(aw, nw) / max(aw, nw)
    h_ratio = min(ah, nh) / max(ah, nh)

    if active.kind != kind:
        # Allow fade-out continuity AND dialogue<->card kind flicker on the same box.
        if (
            {active.kind, kind} == {"dialogue", "card"}
            and iou >= 0.55
            and w_ratio >= 0.80
            and h_ratio >= 0.72
        ):
            if active.color.mode != "uncolored" and color.mode != "uncolored":
                if hue_diff_deg(active.color.hue_deg, color.hue_deg) > cfg.timing.color_split_hue_deg:
                    return False
            return _gray_shift_ncc(active.last_thumb, thumb_gray, max_shift=3) >= 0.68
        if (
            active.kind in ("card", "title")
            and kind == "dialogue"
            and iou >= 0.75
            and w_ratio >= 0.90
            and h_ratio >= 0.90
        ):
            if active.color.mode != "uncolored" and color.mode != "uncolored":
                if hue_diff_deg(active.color.hue_deg, color.hue_deg) > cfg.timing.color_split_hue_deg:
                    return False
            return _gray_shift_ncc(active.last_thumb, thumb_gray, max_shift=3) >= 0.72
        return False

    shake_geom_ok = (
        w_ratio >= 0.70
        and h_ratio >= 0.70
        and abs(ayc - nyc) <= 0.48 * max(ah, nh)
        and abs(axc - nxc) <= 0.14
    )
    spatial_ok = iou >= 0.30 or (y_close and x_overlap > 0 and w_ratio >= 0.48)
    if not (spatial_ok or shake_geom_ok):
        return False

    # Forced split on speaker COLOR HUE shift (catches 0.42s micro-flashes!)
    if active.color.mode != "uncolored" and color.mode != "uncolored":
        dh = hue_diff_deg(active.color.hue_deg, color.hue_deg)
        if dh > cfg.timing.color_split_hue_deg:
            return False

    # Same-bbox card/title alpha fade-out continuity via fade-invariant grayscale NCC.
    if (
        active.kind in ("card", "title")
        and iou >= 0.80
        and w_ratio >= 0.92
        and h_ratio >= 0.92
        and _gray_shift_ncc(active.last_thumb, thumb_gray, max_shift=3) >= 0.78
    ):
        return True

    # Background-invariant silhouette IoU check FIRST — guarded by zero-mean NCC so solid white
    # quiz/info cards with changing text (hiou=0.876, ncc=0.045..0.074) NEVER bleed across lines!
    h_iou = _halo_sim_score(active.last_halo, thumb_halo)
    ncc_sim = -1.0
    if spatial_ok and h_iou >= 0.78 and w_ratio >= 0.85:
        a_flat = float((active.last_halo > 64).astype(np.float32).std()) < 1e-4
        b_flat = float((thumb_halo > 64).astype(np.float32).std()) < 1e-4
        if not (a_flat or b_flat):
            ncc_sim = _halo_shift_sim(active.last_halo, thumb_halo, max_shift=4)
            if ncc_sim >= 0.50:
                if cfg.classifier.require_white_halo:
                    return True
                # Guard non-white-halo profiles against static bright white walls fooling halo IoU/NCC.
                if active.last_crop is not None and crop_bgr is not None:
                    g_ncc, grad_ncc, min_gsl = _aligned_glyph_edge_similarity(active.last_crop, crop_bgr, max_shift=4)
                    if g_ncc >= 0.65 and grad_ncc >= 0.55 and min_gsl >= 0.42:
                        return True
                    return False
                if _gray_shift_ncc(active.last_thumb, thumb_gray, max_shift=4) >= 0.68:
                    return True
                return False
            # Card/white-halo text clearly changed despite high white-area IoU -> force split!
            return False
        # Flat zero-halo thumbs (no white outline) must pass stricter grayscale similarity
        # checks so same-row swaps on dark/colored outlines never bleed together.
        # Under moving backgrounds, allow continuation ONLY when shift-aligned glyph edges
        # and every horizontal slice match tightly (rejects global swaps and local 1-char edits).
        g_diff = float(np.mean(cv2.absdiff(active.last_thumb, thumb_gray)))
        if g_diff > cfg.timing.pixel_split_diff * 0.55:
            if (
                w_ratio >= 0.90
                and h_ratio >= 0.85
                and active.last_crop is not None
                and crop_bgr is not None
            ):
                g_ncc, grad_ncc, min_gsl = _aligned_glyph_edge_similarity(active.last_crop, crop_bgr, max_shift=4)
                if g_ncc >= 0.65 and grad_ncc >= 0.55 and min_gsl >= 0.42:
                    return True
            return False
        af = active.last_thumb.astype(np.float32)
        bf = thumb_gray.astype(np.float32)
        if float(af.std()) > 1e-3 and float(bf.std()) > 1e-3:
            g_pad = cv2.copyMakeBorder(bf, 4, 4, 4, 4, cv2.BORDER_REPLICATE)
            g_ncc = float(np.max(cv2.matchTemplate(g_pad, af, cv2.TM_CCOEFF_NORMED)))
            if np.isfinite(g_ncc) and g_ncc < 0.65:
                return False
        return True

    # Anti-shake match (Experiment 1: POS 0.674..0.891 vs NEG 28/28 max=0.618 -> thresh=0.64)
    # Guard non-white-halo profiles against static bright white backgrounds fooling _halo_shift_sim.
    if shake_geom_ok:
        if ncc_sim < 0.0:
            ncc_sim = _halo_shift_sim(active.last_halo, thumb_halo, max_shift=4)
        if ncc_sim >= shake_ncc_thresh:
            if cfg.classifier.require_white_halo:
                return True
            if active.last_crop is not None and crop_bgr is not None:
                g_ncc, grad_ncc, min_gsl = _aligned_glyph_edge_similarity(active.last_crop, crop_bgr, max_shift=4)
                if g_ncc >= 0.65 and grad_ncc >= 0.55 and min_gsl >= 0.42:
                    return True
            elif _gray_shift_ncc(active.last_thumb, thumb_gray, max_shift=4) >= 0.68:
                return True

    # Zoom-in onset match (uncolored white card/title popping from smaller to full size, e.g. ギリシャ 66.54->66.75)
    if (
        active.obs_count <= 2
        and active.color.mode == "uncolored"
        and color.mode == "uncolored"
        and abs(axc - nxc) <= 0.05
        and abs(ayc - nyc) <= 0.04
        and 0.55 <= w_ratio <= 0.95
    ):
        if ncc_sim < 0.0:
            ncc_sim = _halo_shift_sim(active.last_halo, thumb_halo, max_shift=4)
        if ncc_sim >= max(0.55, shake_ncc_thresh - 0.12):
            return True

    if not spatial_ok:
        return False

    diff = float(np.mean(cv2.absdiff(active.last_thumb, thumb_gray)))
    if diff > cfg.timing.pixel_split_diff * 0.90 and w_ratio < 0.88:
        return False
    if diff > cfg.timing.pixel_split_diff * 1.25:
        return False
    return True


def _frame_crop_is_same(raw_win: RawFrameWindow, fidx: int, ref_crop: np.ndarray, norm_box: tuple[float, float, float, float]) -> bool:
    cand = raw_win.crop_norm(fidx, norm_box)
    if cand is None or cand.shape != ref_crop.shape:
        return False
    # 1px-shift-tolerant dilated symmetric edge F1 (5x5 accounts for RawFrameWindow upscaling)
    # rejects hard-cut swaps (~0.47) while tolerating 1px jitter (~1.00) on crisp white-halo lines.
    ref_e = (cv2.Canny(ref_crop, 80, 180) > 0).astype(np.uint8)
    cand_e = (cv2.Canny(cand, 80, 180) > 0).astype(np.uint8)
    n_ref, n_cand = int(ref_e.sum()), int(cand_e.sum())
    if n_ref >= 20 and n_cand >= 20:
        k5 = np.ones((5, 5), dtype=np.uint8)
        ref_d = cv2.dilate(ref_e, k5)
        cand_d = cv2.dilate(cand_e, k5)
        sym_f1 = (int((ref_e & cand_d).sum()) + int((cand_e & ref_d).sum())) / float(n_ref + n_cand)
        if sym_f1 < 0.62:
            return False
    # Use bright-pixel (white halo) IoU + soft L1 so background motion doesn't confuse start/end!
    ref_b = (ref_crop > 195).astype(np.uint8)
    cand_b = (cand > 195).astype(np.uint8)
    union = int((ref_b | cand_b).sum())
    if union >= 15:
        iou = int((ref_b & cand_b).sum()) / float(union)
        if iou >= 0.56:
            return True
    diff = float(np.mean(cv2.absdiff(cand, ref_crop)))
    return diff < 22.0


def _refine_start_frame(raw_win: RawFrameWindow, start_fidx: int, step: int, norm_box: tuple[float, float, float, float]) -> int:
    ref_crop = raw_win.crop_norm(start_fidx, norm_box)
    if ref_crop is None:
        return start_fidx
    best = start_fidx
    for back in range(1, max(1, step)):
        cf = start_fidx - back
        if cf < 0 or raw_win.get(cf) is None:
            break
        if _frame_crop_is_same(raw_win, cf, ref_crop, norm_box):
            best = cf
        else:
            break
    return best


def _refine_end_frame(raw_win: RawFrameWindow, last_fidx: int, step: int, norm_box: tuple[float, float, float, float]) -> int:
    ref_crop = raw_win.crop_norm(last_fidx, norm_box)
    if ref_crop is None:
        return last_fidx
    best = last_fidx
    for fwd in range(1, max(1, step)):
        cf = last_fidx + fwd
        if raw_win.get(cf) is None:
            break
        if _frame_crop_is_same(raw_win, cf, ref_crop, norm_box):
            best = cf
        else:
            break
    return best


@dataclass
class _ActiveTrack:
    track_id: str
    kind: TrackKind
    start_ms: int
    last_ms: int
    start_fidx: int
    last_fidx: int
    last_norm_box: tuple[float, float, float, float]
    last_thumb: np.ndarray
    last_halo: np.ndarray
    color: ColorResult
    color_votes: list[ColorResult] = field(default_factory=list)
    obs_count: int = 1
    best_sharpness: float = -1.0
    best_frame_idx: int = 0
    best_crop: np.ndarray = field(default_factory=lambda: np.zeros((8, 8, 3), dtype=np.uint8))
    top_crops: list[tuple[float, np.ndarray]] = field(default_factory=list)
    diverse_crops: list[np.ndarray] = field(default_factory=list)
    obs_crops: list[tuple[int, float, float, np.ndarray]] = field(default_factory=list)
    last_flash_gap: int = 0
    boxes_accum: list[tuple[float, float, float, float]] = field(default_factory=list)
    refined_start_fidx: int | None = None
    refined_end_fidx: int | None = None
    last_crop: np.ndarray | None = None

    def add_sharp_crop(self, sharp: float, crop: np.ndarray, max_keep: int = 5) -> None:
        self.top_crops.append((sharp, crop))
        if len(self.top_crops) > max_keep:
            self.top_crops.sort(key=lambda x: x[0], reverse=True)
            del self.top_crops[max_keep:]

    def add_diverse_crop(self, crop: np.ndarray, obs_count: int, max_keep: int = 4) -> None:
        """Keep temporally spaced crops across the track's lifetime (never just 1 noisy peak)."""
        if len(self.diverse_crops) < max_keep:
            if obs_count == 1 or obs_count % 2 == 0 or len(self.diverse_crops) < 2:
                self.diverse_crops.append(crop)
        elif obs_count % 3 == 0:
            # Replace oldest middle slot while preserving first observation
            self.diverse_crops.pop(1)
            self.diverse_crops.append(crop)

    def add_obs_crop(self, fidx: int, sharp: float, area: float, crop: np.ndarray, max_keep: int = 12) -> None:
        """Keep up to `max_keep` temporally spread (fidx, sharp, area, crop) entries spanning start..end."""
        self.obs_crops.append((fidx, sharp, float(area), crop))
        if len(self.obs_crops) > max_keep:
            # Always keep first & last observations and evenly thin interior slots
            first = self.obs_crops[0]
            last = self.obs_crops[-1]
            mid = self.obs_crops[1:-1]
            # Drop the interior item closest in index spacing to its neighbor
            del_idx = len(mid) // 2
            best_span = float("inf")
            for k in range(len(mid)):
                prev_f = first[0] if k == 0 else mid[k - 1][0]
                next_f = last[0] if k == len(mid) - 1 else mid[k + 1][0]
                span = next_f - prev_f
                if span < best_span:
                    best_span = span
                    del_idx = k
            del mid[del_idx]
            self.obs_crops = [first] + mid + [last]


def _select_steady_best_crop(at: _ActiveTrack) -> None:
    """Prefer steady mid-life frames (skipping partial fade-in/out edges) weighted by sharpness & area ratio."""
    if len(at.obs_crops) < 4:
        return
    mids = at.obs_crops[1:-1]
    areas = sorted(item[2] for item in mids)
    med_area = max(1.0, areas[len(areas) // 2])
    best_item = max(
        mids,
        key=lambda item: item[1] * min(1.0, item[2] / med_area),
    )
    at.best_frame_idx = best_item[0]
    at.best_sharpness = best_item[1]
    at.best_crop = best_item[3]


def _crop_luma_contrast(crop: np.ndarray) -> float:
    """Return robust grayscale contrast (P95 - P5). Blank/smooth frames fall well below 18."""
    if crop is None or crop.size == 0 or crop.shape[0] < 4 or crop.shape[1] < 4:
        return 0.0
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
    return float(np.percentile(gray, 95) - np.percentile(gray, 5))


def _tight_trim_crop(crop: np.ndarray, px: int = 3) -> np.ndarray | None:
    if crop is None or crop.size == 0 or crop.shape[0] < 22 or crop.shape[1] < 28:
        return None
    # Trim vertically only so narrow leftmost/rightmost glyphs (e.g. '0' in '0点！') are never clipped!
    return crop[px:-px, :]


def _vote_ocr_candidates(preds: list[tuple[str, float]]) -> tuple[str, float]:
    """Vote across primary + alternate crops: score = max_conf + 0.06 * (votes - 1)."""
    stats: dict[str, list[float]] = {}  # text -> [votes, max_conf]
    for txt, conf in preds:
        s = (txt or "").strip()
        if not s:
            continue
        c = float(conf)
        if s not in stats:
            stats[s] = [1.0, c]
        else:
            stats[s][0] += 1.0
            if c > stats[s][1]:
                stats[s][1] = c
    if not stats:
        return "", 0.0
    best_txt, (_, best_conf) = max(
        stats.items(),
        key=lambda kv: (kv[1][1] + 0.06 * (kv[1][0] - 1.0), kv[1][1]),
    )
    return best_txt, round(best_conf, 4)


def _finalize_track(at: _ActiveTrack, fps: float, step_ms: int) -> Track:
    colored = [c for c in at.color_votes if c.mode != "uncolored"]
    if colored:
        style_counts: dict[str, int] = {}
        for c in colored:
            style_counts[c.matched_style] = style_counts.get(c.matched_style, 0) + 1
        top_style = max(style_counts.items(), key=lambda kv: kv[1])[0]
        matched_votes = [c for c in colored if c.matched_style == top_style]
        best_c = sorted(matched_votes, key=lambda c: c.confidence, reverse=True)[0]
    else:
        best_c = at.color

    arr = np.array(at.boxes_accum, dtype=np.float32) if at.boxes_accum else np.array([at.last_norm_box])
    med = np.median(arr, axis=0)
    bbox = (round(float(med[0]), 4), round(float(med[1]), 4), round(float(med[2]), 4), round(float(med[3]), 4))

    if at.refined_start_fidx is not None and fps > 0:
        s_ms = int(round(at.refined_start_fidx * 1000.0 / fps))
    else:
        s_ms = int(at.start_ms)

    if at.refined_end_fidx is not None and fps > 0:
        e_ms = int(round((at.refined_end_fidx + 1) * 1000.0 / fps))
    else:
        e_ms = int(at.last_ms + step_ms)

    if e_ms <= s_ms:
        e_ms = s_ms + max(42, step_ms)

    return Track(
        id=at.track_id,
        kind=at.kind,
        start_ms=s_ms,
        end_ms=e_ms,
        bbox=bbox,
        speaker_style=best_c.matched_style,
        color_hex=best_c.hex_rgb,
        color_mode=best_c.mode,
        outline_hex=best_c.outline_hex,
        halo_hex=best_c.halo_hex,
        color_conf=round(float(best_c.confidence), 3),
        rep_frame_idx=at.best_frame_idx,
        obs_count=at.obs_count,
        is_static_card=(at.kind == "card" and at.obs_count >= 3),
    )


def merge_split_same_text_tracks(
    tracks: list[Track],
    max_gap_ms: int = 300,
    card_keywords: list[str] | tuple[str, ...] = (),
) -> list[Track]:
    """Stitch fragmented consecutive tracks on the same row with identical normalized OCR text."""
    if len(tracks) <= 1:
        return tracks
    tracks_s = sorted(tracks, key=lambda t: (t.start_ms, t.bbox[1], t.kind))
    merged: list[Track] = []
    for tr in tracks_s:
        hit: Track | None = None
        hit_contained = False
        for prev in reversed(merged):
            same_kind = prev.kind == tr.kind
            dc_pair = {prev.kind, tr.kind} == {"dialogue", "card"}
            if not (same_kind or dc_pair):
                continue
            gap = tr.start_ms - prev.end_ms
            if gap > max_gap_ms:
                continue
            # Must overlap vertically
            py = 0.5 * (prev.bbox[1] + prev.bbox[3])
            ty = 0.5 * (tr.bbox[1] + tr.bbox[3])
            ph = max(0.01, prev.bbox[3] - prev.bbox[1])
            if abs(py - ty) > 0.65 * ph:
                continue
            if _text_similar(prev.jp_text, tr.jp_text):
                if dc_pair:
                    ix = max(0.0, min(prev.bbox[2], tr.bbox[2]) - max(prev.bbox[0], tr.bbox[0]))
                    if ix <= 0.0:
                        continue
                is_contained_same_box = (
                    tr.start_ms >= prev.start_ms - 120
                    and tr.end_ms <= prev.end_ms + 120
                    and _bbox_iou(prev.bbox, tr.bbox) >= 0.60
                )
                # Do not merge obviously different speakers (except contained same-text color-jitter duplicates
                # and titles/cards that can fade/shift color at their tail).
                if (
                    not is_contained_same_box
                    and not dc_pair
                    and prev.kind not in ("title", "card")
                    and prev.color_mode != "uncolored"
                    and tr.color_mode != "uncolored"
                ):
                    if cie_delta_e(hex_to_rgb(prev.color_hex), hex_to_rgb(tr.color_hex)) > 26.0:
                        continue
                hit = prev
                hit_contained = is_contained_same_box
                break
        if hit is not None:
            prev_obs = hit.obs_count
            hit.start_ms = min(hit.start_ms, tr.start_ms)
            hit.end_ms = max(hit.end_ms, tr.end_ms)
            hit.obs_count += tr.obs_count
            if {hit.kind, tr.kind} == {"dialogue", "card"}:
                has_kw = any(kw in hit.jp_text or kw in tr.jp_text for kw in card_keywords)
                hit.kind = "card" if has_kw else "dialogue"
            should_replace = (
                (not hit_contained and tr.ocr_conf > hit.ocr_conf)
                or (hit_contained and tr.obs_count > prev_obs and tr.ocr_conf > hit.ocr_conf)
            )
            if should_replace:
                hit.jp_text = tr.jp_text
                hit.ocr_conf = tr.ocr_conf
                hit.speaker_style = tr.speaker_style
                hit.color_hex = tr.color_hex
                hit.color_mode = tr.color_mode
            hit.bbox = (
                min(hit.bbox[0], tr.bbox[0]),
                min(hit.bbox[1], tr.bbox[1]),
                max(hit.bbox[2], tr.bbox[2]),
                max(hit.bbox[3], tr.bbox[3]),
            )
        else:
            merged.append(tr)
    return merged


def _same_speaker_for_shake_absorb(a: Track, b: Track) -> bool:
    if (
        a.color_hex.upper() == "#FFFFFF"
        and b.color_hex.upper() == "#FFFFFF"
        and a.color_mode == "uncolored"
        and b.color_mode == "uncolored"
    ):
        return True
    return cie_delta_e(hex_to_rgb(a.color_hex), hex_to_rgb(b.color_hex)) <= 16.0


def consolidate_shaking_fragments(
    tracks: list[Track],
    max_frag_ms: int = 240,
    max_frag_conf: float = 0.85,
    min_host_ms: int = 350,
) -> tuple[list[Track], int]:
    """Absorb ultra-short, lower-confidence shaking glitches into an adjacent longer same-row same-color host.

    Strictly preserves short high-confidence lines and different-speaker interjections (e.g. おい!/あっ!).
    """
    if len(tracks) <= 1:
        return tracks, 0
    ordered = sorted(tracks, key=lambda t: (t.start_ms, t.bbox[1]))
    absorbed: set[int] = set()
    for i, frag in enumerate(ordered):
        if i in absorbed or frag.kind != "dialogue":
            continue
        f_dur = frag.end_ms - frag.start_ms
        if f_dur > max_frag_ms or frag.ocr_conf >= max_frag_conf:
            continue
        f_yc = 0.5 * (frag.bbox[1] + frag.bbox[3])
        f_h = max(0.01, frag.bbox[3] - frag.bbox[1])
        best_j: int | None = None
        best_score = -1.0
        for j, host in enumerate(ordered):
            if j == i or j in absorbed or host.kind != "dialogue":
                continue
            h_dur = host.end_ms - host.start_ms
            if h_dur < min_host_ms:
                continue
            if not (host.ocr_conf > frag.ocr_conf or h_dur >= max(min_host_ms, f_dur * 2)):
                continue
            if not _same_speaker_for_shake_absorb(frag, host):
                continue
            h_yc = 0.5 * (host.bbox[1] + host.bbox[3])
            h_h = max(0.01, host.bbox[3] - host.bbox[1])
            if abs(f_yc - h_yc) > 0.50 * max(f_h, h_h):
                continue
            # Adjacent (-120..85ms gap) or overlapping >= 60ms
            ov = min(frag.end_ms, host.end_ms) - max(frag.start_ms, host.start_ms)
            gap = max(frag.start_ms - host.end_ms, host.start_ms - frag.end_ms)
            if not (ov >= 60 or (-120 <= gap <= 85)):
                continue
            sc = host.ocr_conf * 1000.0 + float(h_dur)
            if sc > best_score:
                best_score = sc
                best_j = j
        if best_j is not None:
            host = ordered[best_j]
            host.start_ms = min(host.start_ms, frag.start_ms)
            host.end_ms = max(host.end_ms, frag.end_ms)
            host.obs_count += frag.obs_count
            absorbed.add(i)
    kept = [t for idx, t in enumerate(ordered) if idx not in absorbed]
    return kept, len(absorbed)


def snap_hard_cut_boundaries(tracks: list[Track], snap_tol_ms: int = 85) -> list[Track]:
    """On consecutive same-row hard cuts, snap A.end_ms = B.start_ms (zero blink gap / zero overlap)."""
    dlg = sorted([t for t in tracks if t.kind == "dialogue"], key=lambda t: (t.start_ms, t.bbox[1]))
    for i in range(len(dlg) - 1):
        a = dlg[i]
        for j in range(i + 1, min(len(dlg), i + 4)):
            b = dlg[j]
            if b.start_ms <= a.start_ms + 60:
                # Concurrent multi-speaker lines! Do not snap.
                continue
            gap = b.start_ms - a.end_ms
            ay = 0.5 * (a.bbox[1] + a.bbox[3])
            by = 0.5 * (b.bbox[1] + b.bbox[3])
            ah = max(0.01, a.bbox[3] - a.bbox[1])
            if abs(ay - by) > 0.75 * ah:
                continue
            if 0 <= gap <= snap_tol_ms:
                a.end_ms = b.start_ms
                break
            v_inter = max(0.0, min(a.bbox[3], b.bbox[3]) - max(a.bbox[1], b.bbox[1]))
            min_h = max(1e-6, min(a.bbox[3] - a.bbox[1], b.bbox[3] - b.bbox[1]))
            v_ov = v_inter / min_h
            if (
                -300 <= gap < 0
                and v_ov >= 0.55
                and b.start_ms >= a.start_ms + 80
                and b.end_ms >= a.end_ms + 40
            ):
                # Clear sequential same-row replacement: clip overlap so layout never stacks them
                a.end_ms = b.start_ms
                break
            elif (
                -600 <= gap < -300
                and v_ov >= 0.60
                and _bbox_iou(a.bbox, b.bbox) >= 0.45
                and b.start_ms >= a.start_ms + 250
                and b.end_ms >= a.end_ms + 250
            ):
                # Deep same-region sequential overlap (e.g. b latched early onto background clutter).
                if (b.end_ms - a.end_ms) >= 300:
                    b.start_ms = a.end_ms
                    dlg[i + 1 :] = sorted(dlg[i + 1 :], key=lambda t: (t.start_ms, t.bbox[1]))
                else:
                    a.end_ms = b.start_ms
                break
    return tracks


def _monochrome_color(cfg: ProjectConfig) -> ColorResult:
    hx = cfg.style_main.primary_color
    return ColorResult(
        hex_rgb=hx,
        rgb=hex_to_rgb(hx),
        mode="uncolored",
        matched_style=cfg.style_main.name,
        delta_e=0.0,
        hue_deg=0.0,
        confidence=1.0,
    )


def _is_same_multiline_color(a: Track, b: Track, allow_monochrome: bool) -> bool:
    # Pure-white dark-outlined cards (#FFFFFF, uncolored) always belong together
    if (
        a.color_hex.upper() == "#FFFFFF"
        and b.color_hex.upper() == "#FFFFFF"
        and a.color_mode == "uncolored"
        and b.color_mode == "uncolored"
    ):
        return True
    de = cie_delta_e(hex_to_rgb(a.color_hex), hex_to_rgb(b.color_hex))
    same_style = (
        a.speaker_style == b.speaker_style
        and (allow_monochrome or a.speaker_style != "原文同色#正文#1")
    )
    return bool(same_style or de <= 20.0)


def _pair_match_score(
    active: "_ActiveTrack",
    norm_box: tuple[float, float, float, float],
    thumb_halo: np.ndarray,
) -> float:
    """Deterministic similarity score for bipartite active-track association (prevents adjacent-row stealing)."""
    iou = _bbox_iou(active.last_norm_box, norm_box)
    axc = 0.5 * (active.last_norm_box[0] + active.last_norm_box[2])
    nxc = 0.5 * (norm_box[0] + norm_box[2])
    ayc = 0.5 * (active.last_norm_box[1] + active.last_norm_box[3])
    nyc = 0.5 * (norm_box[1] + norm_box[3])
    h_iou = _halo_sim_score(active.last_halo, thumb_halo)
    ncc_sim = _halo_shift_sim(active.last_halo, thumb_halo, max_shift=4)
    return max(h_iou, ncc_sim) - 1.5 * abs(ayc - nyc) - 0.5 * abs(axc - nxc) + 0.25 * iou


def merge_horizontal_split_tracks(
    tracks: list[Track],
    time_tol_ms: int = 160,
    allow_monochrome: bool = False,
) -> list[Track]:
    """Stitch same-row, same-time, same-color fragments split horizontally by detector/wipe gaps."""
    if len(tracks) <= 1:
        return tracks
    ordered = sorted(tracks, key=lambda t: (t.kind, t.start_ms, t.bbox[0], t.bbox[1]))
    used: set[int] = set()
    out: list[Track] = []
    for i, a in enumerate(ordered):
        if i in used:
            continue
        if a.kind not in ("dialogue", "title", "card"):
            out.append(a)
            continue
        group = [a]
        used.add(i)
        changed = True
        while changed:
            changed = False
            g_left = min(group, key=lambda g: g.bbox[0])
            g_right = max(group, key=lambda g: g.bbox[2])
            for j, b in enumerate(ordered):
                if j in used or b.kind != a.kind:
                    continue
                if abs(b.start_ms - a.start_ms) > time_tol_ms or abs(b.end_ms - a.end_ms) > time_tol_ms:
                    continue
                if not _is_same_multiline_color(a, b, allow_monochrome):
                    continue
                def _same_row_geom(anchor: Track, cand: Track) -> bool:
                    ha_ = max(0.01, anchor.bbox[3] - anchor.bbox[1])
                    hb_ = max(0.01, cand.bbox[3] - cand.bbox[1])
                    vi = max(0.0, min(anchor.bbox[3], cand.bbox[3]) - max(anchor.bbox[1], cand.bbox[1]))
                    vov = vi / max(1e-6, min(ha_, hb_))
                    hr = min(ha_, hb_) / max(ha_, hb_)
                    ayc_ = 0.5 * (anchor.bbox[1] + anchor.bbox[3])
                    byc_ = 0.5 * (cand.bbox[1] + cand.bbox[3])
                    return vov >= 0.65 and hr >= 0.65 and abs(ayc_ - byc_) <= 0.30 * max(ha_, hb_)

                max_gap_r = (
                    max(0.04, 0.80 * max(g_right.bbox[3] - g_right.bbox[1], b.bbox[3] - b.bbox[1]))
                    if a.kind == "card"
                    else max(0.06, 1.2 * max(g_right.bbox[3] - g_right.bbox[1], b.bbox[3] - b.bbox[1]))
                )
                max_gap_l = (
                    max(0.04, 0.80 * max(g_left.bbox[3] - g_left.bbox[1], b.bbox[3] - b.bbox[1]))
                    if a.kind == "card"
                    else max(0.06, 1.2 * max(g_left.bbox[3] - g_left.bbox[1], b.bbox[3] - b.bbox[1]))
                )
                gap_right = b.bbox[0] - g_right.bbox[2]
                gap_left = g_left.bbox[0] - b.bbox[2]
                ok_right = _same_row_geom(g_right, b) and (
                    (0.0 <= gap_right <= max_gap_r)
                    or (
                        -0.085 <= gap_right < 0.0
                        and abs(gap_right) <= 0.45 * min(g_right.bbox[2] - g_right.bbox[0], b.bbox[2] - b.bbox[0])
                        and b.bbox[0] > g_right.bbox[0] + 0.04
                        and b.bbox[2] > g_right.bbox[2] + 0.04
                    )
                )
                ok_left = _same_row_geom(g_left, b) and (
                    (0.0 <= gap_left <= max_gap_l)
                    or (
                        -0.085 <= gap_left < 0.0
                        and abs(gap_left) <= 0.45 * min(g_left.bbox[2] - g_left.bbox[0], b.bbox[2] - b.bbox[0])
                        and g_left.bbox[0] > b.bbox[0] + 0.04
                        and g_left.bbox[2] > b.bbox[2] + 0.04
                    )
                )
                if not (ok_right or ok_left):
                    continue
                group.append(b)
                used.add(j)
                changed = True
                break
        if len(group) == 1:
            out.append(a)
        else:
            group.sort(key=lambda g: g.bbox[0])
            parts: list[str] = []
            prev_track: Track | None = None
            for g in group:
                t_s = g.jp_text.strip()
                if not t_s:
                    continue
                # Deduplicate overlapping seam character(s) against full accumulated text so 3+ fragments stitch cleanly.
                if prev_track is not None and g.bbox[0] < prev_track.bbox[2] - 0.008:
                    accum = "".join(parts)
                    for k in range(min(3, len(accum), len(t_s)), 0, -1):
                        if accum.endswith(t_s[:k]):
                            t_s = t_s[k:]
                            break
                if not t_s:
                    prev_track = g
                    continue
                if parts and parts[-1][-1].isascii() and parts[-1][-1].isalnum() and t_s[0].isascii() and t_s[0].isalnum():
                    parts.append(" " + t_s)
                else:
                    parts.append(t_s)
                prev_track = g
            out.append(Track(
                id=a.id,
                kind=a.kind,
                start_ms=min(g.start_ms for g in group),
                end_ms=max(g.end_ms for g in group),
                bbox=(
                    round(min(g.bbox[0] for g in group), 4),
                    round(min(g.bbox[1] for g in group), 4),
                    round(max(g.bbox[2] for g in group), 4),
                    round(max(g.bbox[3] for g in group), 4),
                ),
                placement=a.placement,
                speaker_style=a.speaker_style,
                color_hex=a.color_hex,
                color_mode=a.color_mode,
                jp_text="".join(parts),
                cn_text="",
                ocr_conf=round(sum(g.ocr_conf for g in group) / len(group), 4),
                rep_frame_idx=a.rep_frame_idx,
                obs_count=sum(g.obs_count for g in group),
                is_static_card=any(g.is_static_card for g in group),
            ))
    return sorted(out, key=lambda t: (t.start_ms, t.bbox[1], t.bbox[0]))


def merge_multiline_tracks(
    tracks: list[Track],
    time_tol_ms: int = 160,
    allow_monochrome: bool = False,
    neg_overlap_ratio: float = 0.49,
    min_center_dy_ratio: float = 0.48,
    white_card_time_tol_ms: int = 320,
) -> list[Track]:
    """Merge vertically adjacent concurrent tracks from the SAME speaker into 1 multi-line track.

    Uses contiguous Y-ordered adjacency so Line 1 + Line 3 can NEVER skip an intervening Line 2.
    Experiment-B proven defaults capture Flag-chan double-outlined negative gaps (-0.378 * mh)
    while rejecting shaking duplicates (cdy_r <= 0.44) and different-speaker stacks.
    """
    if len(tracks) <= 1:
        return tracks
    # Sort strictly by (kind, Y-top, start_ms) so contiguous neighbors sit side-by-side!
    ordered = sorted(tracks, key=lambda t: (t.kind, t.bbox[1], t.start_ms))
    used: set[int] = set()
    out: list[Track] = []
    for i, a in enumerate(ordered):
        if i in used:
            continue
        if a.kind not in ("dialogue", "title", "card"):
            out.append(a)
            continue
        is_white_a = a.color_hex.upper() == "#FFFFFF" and a.color_mode == "uncolored"
        eff_tol = max(time_tol_ms, white_card_time_tol_ms if is_white_a else (260 if a.kind in ("card", "title") else time_tol_ms))
        group = [a]
        used.add(i)
        changed = True
        while changed:
            changed = False
            g_top = min(group, key=lambda g: g.bbox[1])
            g_bot = max(group, key=lambda g: g.bbox[3])
            # Consider only candidates vertically adjacent to top or bottom frontier in Y order
            for j, b in enumerate(ordered):
                if j in used or b.kind != a.kind:
                    continue
                if abs(b.start_ms - a.start_ms) > eff_tol or abs(b.end_ms - a.end_ms) > eff_tol:
                    continue
                if not _is_same_multiline_color(a, b, allow_monochrome):
                    continue
                if _is_prop_line_pair(g_top if b.bbox[1] < g_top.bbox[1] else g_bot, b):
                    continue
                # Try attaching immediately below g_bot or immediately above g_top
                cand_below = b.bbox[1] - g_bot.bbox[3]
                cand_above = g_top.bbox[1] - b.bbox[3]
                mh_bot = max(0.02, max(g_bot.bbox[3] - g_bot.bbox[1], b.bbox[3] - b.bbox[1]))
                mh_top = max(0.02, max(g_top.bbox[3] - g_top.bbox[1], b.bbox[3] - b.bbox[1]))
                yc_b = 0.5 * (b.bbox[1] + b.bbox[3])
                cdy_bot = (yc_b - 0.5 * (g_bot.bbox[1] + g_bot.bbox[3])) / mh_bot
                cdy_top = (0.5 * (g_top.bbox[1] + g_top.bbox[3]) - yc_b) / mh_top
                ok_below = (-neg_overlap_ratio * mh_bot <= cand_below <= 0.65 * mh_bot) and cdy_bot >= min_center_dy_ratio
                ok_above = (-neg_overlap_ratio * mh_top <= cand_above <= 0.65 * mh_top) and cdy_top >= min_center_dy_ratio
                if not (ok_below or ok_above):
                    continue
                # Guard against skipping an intervening same-time track between group and b
                lo_y = min(g_top.bbox[1], b.bbox[1])
                hi_y = max(g_bot.bbox[3], b.bbox[3])
                has_intervening = False
                for k_i, mid in enumerate(ordered):
                    if k_i == j or k_i in used or mid.kind != a.kind:
                        continue
                    if abs(mid.start_ms - a.start_ms) > eff_tol or abs(mid.end_ms - a.end_ms) > eff_tol:
                        continue
                    mid_yc = 0.5 * (mid.bbox[1] + mid.bbox[3])
                    if (g_bot.bbox[3] < mid_yc < b.bbox[1]) or (b.bbox[3] < mid_yc < g_top.bbox[1]):
                        if not _is_same_multiline_color(a, mid, allow_monochrome):
                            has_intervening = True
                            break
                if has_intervening:
                    continue
                group.append(b)
                used.add(j)
                changed = True
                break
        if len(group) == 1:
            out.append(a)
        else:
            group.sort(key=lambda g: g.bbox[1])
            joined = "\\N".join(g.jp_text.strip() for g in group if g.jp_text.strip())
            out.append(Track(
                id=a.id,
                kind=a.kind,
                start_ms=min(g.start_ms for g in group),
                end_ms=max(g.end_ms for g in group),
                bbox=(
                    round(min(g.bbox[0] for g in group), 4),
                    round(min(g.bbox[1] for g in group), 4),
                    round(max(g.bbox[2] for g in group), 4),
                    round(max(g.bbox[3] for g in group), 4),
                ),
                placement=a.placement,
                speaker_style=a.speaker_style,
                color_hex=a.color_hex,
                color_mode=a.color_mode,
                jp_text=joined,
                cn_text="",
                ocr_conf=round(sum(g.ocr_conf for g in group) / len(group), 4),
                rep_frame_idx=a.rep_frame_idx,
                obs_count=sum(g.obs_count for g in group),
                is_static_card=any(g.is_static_card for g in group),
            ))
    return sorted(out, key=lambda t: (t.start_ms, t.bbox[1]))


def _zone_halo_mask(bgr: np.ndarray, y_lo: float, y_hi: float) -> np.ndarray:
    """Fast (<0.4ms) binary white-halo mask over dialogue band for safe keyframe skip gating."""
    h, w = bgr.shape[:2]
    ry1 = max(0, int(h * y_lo))
    ry2 = min(h, int(h * y_hi))
    if ry2 - ry1 < 8:
        return np.zeros((32, 64), dtype=np.uint8)
    roi = bgr[ry1:ry2, int(w * 0.03):int(w * 0.97)]
    small = cv2.resize(roi, (240, 120), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    return ((hsv[:, :, 1] < 55) & (hsv[:, :, 2] > 205)).astype(np.uint8)


def _zone_gray_thumb(bgr: np.ndarray, y_lo: float, y_hi: float) -> np.ndarray:
    """Fast grayscale thumb over dialogue band (dual-channel skip guard for non-white-halo subtitles)."""
    h, w = bgr.shape[:2]
    ry1 = max(0, int(h * y_lo))
    ry2 = min(h, int(h * y_hi))
    if ry2 - ry1 < 8:
        return np.zeros((32, 64), dtype=np.uint8)
    roi = bgr[ry1:ry2, int(w * 0.03):int(w * 0.97)]
    small = cv2.resize(roi, (240, 120), interpolation=cv2.INTER_AREA)
    return cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)


def _stitch_adjacent_dialogue_shards(
    tracks: list[Track],
    at_by_id: dict[str, _ActiveTrack],
    max_gap_ms: int = 200,
    min_iou: float = 0.75,
) -> list[Track]:
    """Narrow pre-fingerprint stitcher for strictly adjacent identical-text dialogue shards.

    Prevents obs=1 jitter fragments from being prematurely dropped by fingerprint duration scoring
    while refusing cross-kind merges, A->B->A skips, 1-char edits, or spatially shifted repeats.
    """
    if len(tracks) <= 1:
        return tracks
    ordered = sorted(tracks, key=lambda t: (t.start_ms, t.bbox[1], t.bbox[0]))
    merged: list[Track] = []
    for cur in ordered:
        norm_cur = _norm_text(cur.jp_text)
        if cur.kind != "dialogue" or not norm_cur:
            merged.append(cur)
            continue
        hit: Track | None = None
        for prev in reversed(merged):
            if prev.kind != "dialogue":
                continue
            gap = cur.start_ms - prev.end_ms
            if gap > max_gap_ms:
                break
            norm_prev = _norm_text(prev.jp_text)
            if norm_prev != norm_cur:
                # Check intervening different-text dialogue blocker BEFORE skipping negative gaps!
                # Forbids A=[0,1000] -> B=[1000,1220] -> A=[1200,2000] overlap bypass.
                if prev.start_ms < cur.end_ms and (prev.end_ms >= cur.start_ms - max_gap_ms):
                    if _bbox_iou(prev.bbox, cur.bbox) >= 0.35 or (prev.end_ms - 40 <= cur.start_ms <= prev.end_ms + max_gap_ms):
                        break
                continue
            if gap < 0:
                continue
            if _bbox_iou(prev.bbox, cur.bbox) < min_iou:
                continue
            if prev.color_mode != "uncolored" and cur.color_mode != "uncolored":
                if cie_delta_e(hex_to_rgb(prev.color_hex), hex_to_rgb(cur.color_hex)) > 22.0:
                    continue
            hit = prev
            break
        if hit is not None:
            prev_at = at_by_id.get(hit.id)
            cur_at = at_by_id.get(cur.id)
            prev_sharp = prev_at.best_sharpness if prev_at is not None else -1.0
            cur_sharp = cur_at.best_sharpness if cur_at is not None else -1.0
            hit.start_ms = min(hit.start_ms, cur.start_ms)
            hit.end_ms = max(hit.end_ms, cur.end_ms)
            hit.obs_count += cur.obs_count
            if (cur.ocr_conf, cur_sharp) > (hit.ocr_conf, prev_sharp):
                hit.jp_text = cur.jp_text
                hit.ocr_conf = cur.ocr_conf
                hit.rep_frame_idx = cur.rep_frame_idx
                hit.bbox = cur.bbox
                hit.color_hex = cur.color_hex
                hit.color_mode = cur.color_mode
                hit.outline_hex = cur.outline_hex
                hit.halo_hex = cur.halo_hex
                hit.color_conf = cur.color_conf
                hit.speaker_style = cur.speaker_style
                if cur_at is not None:
                    at_by_id[hit.id] = cur_at
        else:
            merged.append(cur)
    return merged


def _refine_cluster_colors_ffmpeg(
    tracks: list[Track],
    video_path: Path,
    meta,
    cfg: ProjectConfig,
    at_by_id: dict[str, _ActiveTrack],
) -> tuple[int, float]:
    """Refine final speaker cluster colors using exact ffmpeg BT.709 decoded representative frames.

    Eliminates residual OpenCV 255-clipping on ultra-bright neon greens/cyans while guarding
    against ±1-frame cut-boundary seek drift.
    """
    t0 = time.perf_counter()
    if (
        meta.color_matrix != "bt709"
        or cfg.color_policy == "monochrome"
        or not video_path.exists()
        or meta.width <= 0
        or meta.height <= 0
        or meta.fps <= 0
    ):
        return 0, 0.0

    by_style: dict[str, list[Track]] = {}
    for tr in tracks:
        if (
            tr.kind in ("dialogue", "card")
            and tr.color_mode != "uncolored"
            and tr.speaker_style
            and tr.speaker_style != "原文同色#正文#1"
        ):
            by_style.setdefault(tr.speaker_style, []).append(tr)
    if not by_style:
        return 0, round(time.perf_counter() - t0, 3)

    cluster_reps: dict[str, list[Track]] = {}
    needed_fidxs: set[int] = set()
    for style, grp in by_style.items():
        cands = [t for t in grp if t.rep_frame_idx >= 0]
        if not cands:
            continue
        cands.sort(key=lambda t: (t.color_conf, t.obs_count), reverse=True)
        chosen = cands[:3]
        cluster_reps[style] = chosen
        for t in chosen:
            needed_fidxs.add(int(t.rep_frame_idx))

    if not needed_fidxs:
        return 0, round(time.perf_counter() - t0, 3)

    def _decode(fi: int) -> tuple[int, np.ndarray | None]:
        return fi, decode_frame_ffmpeg_exact(
            video_path, fi, meta.width, meta.height, meta.fps, timeout=15
        )

    decoded: dict[int, np.ndarray] = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        for fi, frame in ex.map(_decode, sorted(needed_fidxs)):
            if frame is not None and frame.shape[:2] == (meta.height, meta.width):
                decoded[fi] = frame

    if not decoded:
        return 0, round(time.perf_counter() - t0, 3)

    refined_count = 0
    pal = cfg.palette if cfg.color_policy == "palette" else []
    rescues = cfg.hue_rescues if cfg.color_policy == "palette" else []
    color_remaps: dict[str, tuple[str, str, str]] = {}  # old_hex -> (new_hex, new_outline, new_mode)

    for style, reps in cluster_reps.items():
        ff_crops: list[np.ndarray] = []
        for tr in reps:
            frame = decoded.get(int(tr.rep_frame_idx))
            if frame is None:
                continue
            bx = DetBox(
                x1=tr.bbox[0] * meta.width,
                y1=tr.bbox[1] * meta.height,
                x2=tr.bbox[2] * meta.width,
                y2=tr.bbox[3] * meta.height,
            )
            ff_crop = _crop_box(frame, bx, pad=3)
            if ff_crop is None or ff_crop.size == 0 or ff_crop.shape[0] < 8 or ff_crop.shape[1] < 8:
                continue
            at = at_by_id.get(tr.id)
            if at is not None and at.best_crop is not None and at.best_crop.size > 0:
                cv_h, cv_w = at.best_crop.shape[:2]
                ff_h, ff_w = ff_crop.shape[:2]
                if abs(ff_h - cv_h) > 6 or abs(ff_w - cv_w) > 6:
                    continue
                mean_cv = float(cv2.cvtColor(at.best_crop, cv2.COLOR_BGR2GRAY).mean())
                mean_ff = float(cv2.cvtColor(ff_crop, cv2.COLOR_BGR2GRAY).mean())
                if abs(mean_ff - mean_cv) > 30.0:
                    continue
            ff_crops.append(ff_crop)
        if not ff_crops:
            continue
        ff_res = extract_track_color_multiframe(
            ff_crops, pal, max_delta_e=cfg.max_color_delta_e, hue_rescues=rescues
        )
        if ff_res is None or ff_res.confidence < 0.40 or ff_res.mode == "uncolored":
            continue
        grp = by_style[style]
        old_hex = grp[0].color_hex.upper()
        if cie_delta_e(hex_to_rgb(ff_res.hex_rgb), hex_to_rgb(old_hex)) > 28.0:
            continue
        changed = False
        if ff_res.hex_rgb.upper() != old_hex:
            changed = True
        for t in grp:
            t.color_hex = ff_res.hex_rgb
            if ff_res.outline_hex and ff_res.mode == t.color_mode:
                if ff_res.outline_hex.upper() != (t.outline_hex or "").upper():
                    changed = True
                t.outline_hex = ff_res.outline_hex
        color_remaps[old_hex] = (ff_res.hex_rgb, ff_res.outline_hex or "", ff_res.mode)
        if changed:
            refined_count += 1

    # Keep colored note tracks synchronized with their matched speaker cluster hex
    if color_remaps:
        for tr in tracks:
            if tr.kind == "note" and tr.color_mode != "uncolored":
                rem = color_remaps.get(tr.color_hex.upper())
                if rem is not None:
                    tr.color_hex = rem[0]
                    if rem[1] and rem[2] == tr.color_mode:
                        tr.outline_hex = rem[1]

    return refined_count, round(time.perf_counter() - t0, 3)


def _in_skip_interval(ts_ms: int, skip_intervals_ms: list[tuple[int, int]] | None) -> tuple[int, int] | None:
    if not skip_intervals_ms:
        return None
    for s_ms, e_ms in skip_intervals_ms:
        if s_ms <= ts_ms < e_ms:
            return (s_ms, e_ms)
    return None


def _clip_tracks_outside_intervals(
    tracks: list[Track],
    skip_intervals_ms: list[tuple[int, int]] | None,
) -> list[Track]:
    if not skip_intervals_ms:
        return tracks
    out: list[Track] = []
    for tr in tracks:
        drop = False
        s, e = tr.start_ms, tr.end_ms
        mid = 0.5 * (s + e)
        for is_ms, ie_ms in skip_intervals_ms:
            if is_ms <= mid < ie_ms or (s >= is_ms and e <= ie_ms):
                drop = True
                break
            if s < is_ms < e:
                e = is_ms
            elif s < ie_ms < e:
                s = ie_ms
        if not drop and (e - s) >= 120:
            tr.start_ms = int(s)
            tr.end_ms = int(e)
            out.append(tr)
    return out


def run_det_track(
    video_path: str | Path,
    cfg: ProjectConfig,
    detector: OnnxDetector | None = None,
    recognizer: OnnxRecognizer | None = None,
    cache: OcrCache | None = None,
    include_decor: bool = False,
    on_progress: Callable[[float, str], None] | None = None,
    skip_intervals_ms: list[tuple[int, int]] | None = None,
) -> tuple[list[Track], dict]:
    """Single-pass streaming Det-Track + 1-frame refinement + lazy batched Rec pipeline."""
    t0 = time.perf_counter()
    vpath = Path(video_path)
    meta = probe_video(vpath)
    fps = meta.fps if meta.fps > 0 else 24.0
    if detector is None:
        detector = OnnxDetector(
            cfg.timing.det_model,
            device=cfg.timing.device,
            limit_side_len=cfg.timing.det_limit_side_len,
            det_thresh=cfg.timing.det_thresh,
            box_thresh=cfg.timing.box_thresh,
            unclip_ratio=cfg.timing.unclip_ratio,
            cpu_threads=cfg.timing.cpu_threads,
        )
        detector.warmup(
            h=960 if meta.height >= meta.width else 544,
            w=544 if meta.height >= meta.width else 960,
        )
    if (not cfg.timing.skip_rec) and recognizer is None:
        recognizer = OnnxRecognizer(
            cfg.timing.rec_model,
            cfg.timing.rec_dict,
            device=cfg.timing.device,
            cpu_threads=cfg.timing.cpu_threads,
        )

    video_key = hash_bytes(f"{vpath.name}:{vpath.stat().st_size}".encode("utf-8"))
    rec_hash = model_fingerprint(cfg.timing.rec_model) if not cfg.timing.skip_rec else "skip_rec"
    step = max(1, int(round(fps / max(0.25, cfg.timing.sample_fps))))
    step_ms = int(round(step * 1000.0 / fps))
    ring = FrameRingBuffer(capacity=cfg.timing.ring_capacity)
    # RawFrameWindow holds every frame in the last ~2.5*step+10 frames for zero-seek exact end/start refinement
    raw_win = RawFrameWindow(capacity=max(24, step * 4 + 12))

    active: list[_ActiveTrack] = []
    finished: list[_ActiveTrack] = []
    decor_box_count = 0
    flash_frames_skipped = 0
    op_skipped_frames = 0
    sampled_frames = 0
    det_frames_run = 0
    det_frames_skipped = 0
    prev_det_zone_halo: np.ndarray | None = None
    prev_det_zone_gray: np.ndarray | None = None
    frames_since_det = 0
    last_det_fidx = -1
    y_lo_z, y_hi_z = cfg.dialogue_y_range
    next_id = 1
    det_time = 0.0
    trans_tracker = (
        TransitionTracker(cfg.transition, fps=fps, raw_win=raw_win, sample_fps=cfg.timing.sample_fps)
        if (cfg.transition is not None and cfg.transition.enabled)
        else None
    )

    for fidx, ts_ms, frame, flash in iter_video_frames(
        vpath,
        target_fps=cfg.timing.sample_fps,
        ring_buffer=ring,
        raw_window=raw_win,
        color_matrix=meta.color_matrix,
        white_mean=cfg.timing.flash_white_mean,
        black_mean=cfg.timing.flash_black_mean,
        max_std=cfg.timing.flash_max_std,
    ):
        sampled_frames += 1
        sec = ts_ms / 1000.0
        skip_iv = _in_skip_interval(ts_ms, skip_intervals_ms)
        if skip_iv is not None:
            op_skipped_frames += 1
            if trans_tracker is not None:
                trans_tracker.flush_at(skip_iv[0])
            if active:
                s_iv_ms = skip_iv[0]
                for at in active:
                    if at.last_ms > s_iv_ms:
                        at.last_ms = s_iv_ms
                    at.refined_end_fidx = at.last_fidx
                    finished.append(at)
                active = []
            prev_det_zone_halo = None
            prev_det_zone_gray = None
            frames_since_det = 0
            continue
        if flash != "none":
            flash_frames_skipped += 1
            for at in active:
                at.last_flash_gap += 1
                if at.last_flash_gap <= 3:
                    at.last_ms = ts_ms
                    at.last_fidx = fidx
            continue
        if trans_tracker is not None and trans_tracker.observe(fidx, ts_ms, frame):
            if active:
                for at in active:
                    if at.last_ms > ts_ms:
                        at.last_ms = ts_ms
                    at.refined_end_fidx = at.last_fidx
                    finished.append(at)
                active = []
            prev_det_zone_halo = None
            prev_det_zone_gray = None
            frames_since_det = 0
            continue

        # --- Dual-Channel Keyframe Skip Gating (CPU only; GPU runs full sampled Det) ---
        cur_zone_halo: np.ndarray | None = None
        cur_zone_gray: np.ndarray | None = None
        if cfg.timing.enable_keyframe_skip:
            cur_zone_halo = _zone_halo_mask(frame, y_lo_z, y_hi_z)
            cur_zone_gray = _zone_gray_thumb(frame, y_lo_z, y_hi_z)
            can_skip_det = False
            has_probation_track = any(at.last_fidx < last_det_fidx for at in active)
            if (
                prev_det_zone_halo is not None
                and prev_det_zone_gray is not None
                and sec > 3.5
                and not has_probation_track
                and frames_since_det < max(1, cfg.timing.keyframe_heartbeat)
            ):
                zone_diff = float(np.mean(cv2.absdiff(cur_zone_halo, prev_det_zone_halo) > 0))
                gray_diff_ratio = float(np.mean(cv2.absdiff(cur_zone_gray, prev_det_zone_gray) >= 18))
                cur_white_px = int(cur_zone_halo.sum())
                prev_white_px = int(prev_det_zone_halo.sum())
                if not active:
                    if zone_diff < 0.0025 and cur_white_px < prev_white_px + 12 and gray_diff_ratio < 0.008:
                        can_skip_det = True
                else:
                    if zone_diff < 0.008 and gray_diff_ratio < 0.015:
                        fh_cur, fw_cur = frame.shape[:2]
                        all_ok = True
                        for at in active:
                            bx = DetBox(
                                x1=at.last_norm_box[0] * fw_cur,
                                y1=at.last_norm_box[1] * fh_cur,
                                x2=at.last_norm_box[2] * fw_cur,
                                y2=at.last_norm_box[3] * fh_cur,
                            )
                            chalo = _crop_thumb_halo(frame, bx)
                            if _halo_sim_score(at.last_halo, chalo) < 0.86:
                                all_ok = False
                                break
                            # Guard against flat/no-white-halo subtitles where halo IoU stays 1.0 across swaps.
                            cgray = _crop_thumb_gray(frame, bx)
                            gdiff = float(np.mean(cv2.absdiff(at.last_thumb, cgray)))
                            halo_sparse = int((at.last_halo > 64).sum()) < 10 and int((chalo > 64).sum()) < 10
                            if (halo_sparse and gdiff >= 4.5) or gdiff > 10.0:
                                all_ok = False
                                break
                            if cfg.color_policy != "monochrome" and at.color.mode != "uncolored":
                                ccol = extract_subtitle_color(
                                    frame, bx, cfg.palette,
                                    max_delta_e=cfg.max_color_delta_e,
                                    hue_rescues=cfg.hue_rescues,
                                )
                                if ccol.mode != "uncolored" and hue_diff_deg(at.color.hue_deg, ccol.hue_deg) > 16.0:
                                    all_ok = False
                                    break
                        can_skip_det = all_ok
            if can_skip_det:
                det_frames_skipped += 1
                frames_since_det += 1
                fh_cur, fw_cur = frame.shape[:2]
                for at in active:
                    at.last_ms = ts_ms
                    at.last_fidx = fidx
                    # Do NOT inflate obs_count on skipped Det frames; DO refresh mid-life crop candidates.
                    bx = DetBox(
                        x1=at.last_norm_box[0] * fw_cur,
                        y1=at.last_norm_box[1] * fh_cur,
                        x2=at.last_norm_box[2] * fw_cur,
                        y2=at.last_norm_box[3] * fh_cur,
                    )
                    crop_s = _crop_box(frame, bx)
                    if crop_s is not None and crop_s.size > 0:
                        sharp_s = _crop_sharpness(frame, bx)
                        at.add_obs_crop(fidx, sharp_s, float(bx.bw * bx.bh), crop_s)
                        at.add_diverse_crop(crop_s, len(at.obs_crops))
                if on_progress and meta.duration_ms > 0 and sampled_frames % 12 == 0:
                    on_progress(min(0.85, ts_ms / float(meta.duration_ms) * 0.85), f"Det-Track {sec:.1f}s")
                continue

        td0 = time.perf_counter()
        raw_boxes = _dedup_overlapping_same_row(detector.detect(frame))
        det_time += time.perf_counter() - td0
        det_frames_run += 1
        last_det_fidx = fidx
        prev_det_zone_halo = cur_zone_halo
        prev_det_zone_gray = cur_zone_gray
        frames_since_det = 0

        classified: list[tuple[DetBox, TrackKind]] = []
        for b in raw_boxes:
            kind = classify_box_kind(b, frame, cfg, raw_boxes, sec)
            if kind == "decor":
                decor_box_count += 1
                if not include_decor:
                    continue
            classified.append((b, kind))

        # Precompute features for best-score bipartite active-track association
        # (prevents tightly stacked double lines from greedily stealing each other's track).
        det_items: list[tuple[DetBox, TrackKind, tuple[float, float, float, float], np.ndarray, np.ndarray, ColorResult, float, np.ndarray]] = []
        for b, kind in classified:
            nbox = b.normalized(frame.shape[1], frame.shape[0])
            tgray = _crop_thumb_gray(frame, b)
            thalo = _crop_thumb_halo(frame, b)
            if cfg.color_policy == "monochrome":
                color = _monochrome_color(cfg)
            else:
                color = extract_subtitle_color(
                    frame,
                    b,
                    cfg.palette if cfg.color_policy == "palette" else [],
                    max_delta_e=cfg.max_color_delta_e,
                    hue_rescues=cfg.hue_rescues if cfg.color_policy == "palette" else [],
                )
            sharp = _crop_sharpness(frame, b)
            crop = _crop_box(frame, b)
            det_items.append((b, kind, nbox, tgray, thalo, color, sharp, crop))

        cand_pairs: list[tuple[float, int, int]] = []
        for di, (b, kind, nbox, tgray, thalo, color, sharp, crop) in enumerate(det_items):
            for ai, at in enumerate(active):
                if _same_track_match(at, nbox, kind, tgray, thalo, color, cfg, crop_bgr=crop):
                    sc = _pair_match_score(at, nbox, thalo)
                    cand_pairs.append((sc, di, ai))
        cand_pairs.sort(key=lambda x: x[0], reverse=True)

        det_to_active: dict[int, _ActiveTrack] = {}
        matched_active_ids: set[str] = set()
        for _, di, ai in cand_pairs:
            at = active[ai]
            if di in det_to_active or at.track_id in matched_active_ids:
                continue
            det_to_active[di] = at
            matched_active_ids.add(at.track_id)

        for di, (b, kind, nbox, tgray, thalo, color, sharp, crop) in enumerate(det_items):
            match_at = det_to_active.get(di)
            if match_at is not None:
                match_at.last_ms = ts_ms
                match_at.last_fidx = fidx
                match_at.last_norm_box = nbox
                match_at.last_thumb = tgray
                match_at.last_halo = thalo
                match_at.last_crop = crop
                match_at.obs_count += 1
                match_at.last_flash_gap = 0
                match_at.color_votes.append(color)
                match_at.boxes_accum.append(nbox)
                match_at.add_sharp_crop(sharp, crop)
                match_at.add_diverse_crop(crop, match_at.obs_count)
                match_at.add_obs_crop(fidx, sharp, b.bw * b.bh, crop)
                if sharp > match_at.best_sharpness:
                    match_at.best_sharpness = sharp
                    match_at.best_frame_idx = fidx
                    match_at.best_crop = crop
            else:
                tid = f"t_{next_id:04d}"
                next_id += 1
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
                    diverse_crops=[crop],
                    obs_crops=[(fidx, sharp, float(b.bw * b.bh), crop)],
                    boxes_accum=[nbox],
                    last_crop=crop,
                )
                # Refine exact 1-frame START boundary right now while prev frames are in RawFrameWindow!
                new_at.refined_start_fidx = _refine_start_frame(raw_win, fidx, step, nbox)
                active.append(new_at)
                matched_active_ids.add(tid)

        # Retire absent tracks & refine exact 1-frame END boundary while trailing frames are in RawFrameWindow!
        still_active: list[_ActiveTrack] = []
        for at in active:
            if at.track_id in matched_active_ids or (ts_ms - at.last_ms) <= cfg.timing.gap_bridge_ms:
                still_active.append(at)
            else:
                at.refined_end_fidx = _refine_end_frame(raw_win, at.last_fidx, step, at.last_norm_box)
                finished.append(at)
        active = still_active

        if on_progress and meta.duration_ms > 0 and sampled_frames % 12 == 0:
            on_progress(min(0.85, ts_ms / float(meta.duration_ms) * 0.85), f"Det-Track {sec:.1f}s")

    for at in active:
        at.refined_end_fidx = _refine_end_frame(raw_win, at.last_fidx, step, at.last_norm_box)
        finished.append(at)

    # Filter ultra-short glitches, prefer steady mid-life crops & upgrade color via multi-frame pooling!
    kept_ats: list[tuple[Track, _ActiveTrack]] = []
    for at in finished:
        _select_steady_best_crop(at)
        tr = _finalize_track(at, fps=fps, step_ms=step_ms)
        dur_ms = tr.end_ms - tr.start_ms
        if dur_ms < cfg.timing.min_track_ms and tr.kind == "dialogue":
            continue
        if dur_ms < 250 and tr.kind in ("title", "card", "note"):
            continue
        # Pool clean interior pixels across up to 5 sharp representative crops (zero extra seeks!)
        if cfg.color_policy == "monochrome":
            tr.speaker_style = cfg.style_main.name
            tr.color_hex = cfg.style_main.primary_color
            tr.color_mode = "uncolored"
        elif at.top_crops:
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
                tr.outline_hex = mf_res.outline_hex
                tr.halo_hex = mf_res.halo_hex
                tr.color_conf = round(float(mf_res.confidence), 3)
        kept_ats.append((tr, at))

    # Lazy batched Rec (with cache lookup) + low-confidence multi-crop recheck voting
    tr0 = time.perf_counter()
    rec_recheck_count = 0
    rec_recheck_improved = 0
    if (not cfg.timing.skip_rec) and recognizer is not None:
        uncached_indices: list[int] = []
        uncached_crops: list[np.ndarray] = []
        uncached_keys: list[str] = []
        for idx, (tr, at) in enumerate(kept_ats):
            crop = at.best_crop
            item_key = f"{tr.rep_frame_idx}:{hash_bytes(crop.tobytes())}"
            if cache is not None:
                hit = cache.get(video_key, rec_hash, item_key)
                if hit is not None:
                    tr.jp_text, tr.ocr_conf = hit
                    continue
            uncached_indices.append(idx)
            uncached_crops.append(crop)
            uncached_keys.append(item_key)

        if uncached_crops:
            preds = recognizer.recognize_batch(uncached_crops)
            for idx, item_key, (txt, conf) in zip(uncached_indices, uncached_keys, preds):
                kept_ats[idx][0].jp_text = txt
                kept_ats[idx][0].ocr_conf = conf
                if cache is not None:
                    cache.put(video_key, rec_hash, item_key, txt, conf)

        # Low-confidence (< rec_recheck_conf) batched multi-crop recheck voting
        recheck_thresh = float(cfg.timing.rec_recheck_conf)
        if recheck_thresh > 0.0:
            alt_crops: list[np.ndarray] = []
            alt_slices: list[tuple[int, int, int]] = []  # (kept_idx, start, end)
            for idx, (tr, at) in enumerate(kept_ats):
                if tr.jp_text.strip() and tr.ocr_conf >= recheck_thresh:
                    continue
                seen_h = {hash_bytes(at.best_crop.tobytes())}
                cands: list[np.ndarray] = []
                tight = _tight_trim_crop(at.best_crop, px=3)
                if tight is not None:
                    th = hash_bytes(tight.tobytes())
                    if th not in seen_h:
                        seen_h.add(th)
                        cands.append(tight)
                pool = list(at.diverse_crops) + [c for _, c in at.top_crops]
                for c in pool:
                    if len(cands) >= 3:
                        break
                    if c is None or c.size == 0:
                        continue
                    ch = hash_bytes(c.tobytes())
                    if ch in seen_h:
                        continue
                    seen_h.add(ch)
                    cands.append(c)
                if cands:
                    s_i = len(alt_crops)
                    alt_crops.extend(cands)
                    alt_slices.append((idx, s_i, len(alt_crops)))

            if alt_crops:
                rec_recheck_count = len(alt_slices)
                alt_preds = recognizer.recognize_batch(alt_crops)
                for idx, s_i, e_i in alt_slices:
                    tr, at = kept_ats[idx]
                    orig_txt, orig_conf = tr.jp_text, tr.ocr_conf
                    voted_txt, voted_conf = _vote_ocr_candidates([(orig_txt, orig_conf)] + alt_preds[s_i:e_i])
                    if voted_txt and (voted_txt != orig_txt or voted_conf > orig_conf):
                        if voted_txt != orig_txt:
                            rec_recheck_improved += 1
                        elif voted_conf > orig_conf + 0.05:
                            rec_recheck_improved += 1
                        tr.jp_text = voted_txt
                        tr.ocr_conf = voted_conf

        # Optional lazy secondary CJK recognizer fallback (Experiment 2A + P3 padded art-katakana rescue)
        sec_conf_thresh = float(cfg.timing.secondary_rec_conf)
        sec_paths = _resolve_secondary_rec_paths(cfg) if sec_conf_thresh > 0.0 else None
        sec_rec_inst: OnnxRecognizer | None = None
        secondary_rec_used = 0
        secondary_rec_improved = 0
        if sec_paths is not None:
            sec_idxs = [
                idx for idx, (tr, _) in enumerate(kept_ats)
                if tr.kind != "decor" and (
                    (not tr.jp_text.strip())
                    or tr.ocr_conf < sec_conf_thresh
                    or _is_suspect_latin_ocr(tr.jp_text)
                )
            ]
            if sec_idxs:
                sec_rec_inst = OnnxRecognizer(
                    sec_paths[0], sec_paths[1],
                    device=cfg.timing.device, cpu_threads=cfg.timing.cpu_threads,
                )
                sec_rec = sec_rec_inst
                sec_crops: list[np.ndarray] = []
                for idx in sec_idxs:
                    bc = kept_ats[idx][1].best_crop
                    sec_crops.append(bc)
                    sec_crops.append(_pad_crop_replicate(bc))
                sec_preds = sec_rec.recognize_batch(sec_crops)
                secondary_rec_used = len(sec_idxs)
                for k, idx in enumerate(sec_idxs):
                    tr = kept_ats[idx][0]
                    cands = [
                        (stxt.strip(), sconf)
                        for stxt, sconf in (sec_preds[2 * k], sec_preds[2 * k + 1])
                        if _should_accept_secondary_ocr(tr.jp_text, tr.ocr_conf, stxt, sconf)
                    ]
                    if cands:
                        best_txt, best_conf = max(
                            cands,
                            key=lambda kv: (_cjk_char_ratio(kv[0])[1] >= 0.55, kv[1]),
                        )
                        tr.jp_text = best_txt
                        tr.ocr_conf = best_conf
                        secondary_rec_improved += 1

        # Normalize stylized trailing '∞' ellipsis misreads and 3-dot solid ellipsis crops ('88' -> '…')
        all_kept_tracks = [tr for tr, _ in kept_ats]
        for tr, at in kept_ats:
            if tr.kind != "decor" and tr.jp_text:
                tr.jp_text = _normalize_ocr_trailing_infinity(tr.jp_text)
                if (
                    _SUSPECT_ELLIPSIS_MISREAD_RE.match(tr.jp_text.strip())
                    and not _is_tiny_concurrent_zero_prop(tr, all_kept_tracks)
                    and _is_three_dot_ellipsis_crop(at.best_crop)
                ):
                    tr.jp_text = "…"
                    tr.ocr_conf = max(tr.ocr_conf, 0.85)
    else:
        sec_rec_inst = None
        secondary_rec_used = 0
        secondary_rec_improved = 0
    rec_time = time.perf_counter() - tr0

    # Post-OCR cleanup: drop empty tracks, blank-frame low-contrast/low-conf gibberish, and pure numeric prop boards
    prelim: list[Track] = []
    empty_dropped = 0
    gibberish_dropped = 0
    if cfg.timing.skip_rec:
        prelim = [tr for tr, _ in kept_ats]
    else:
        for tr, at in kept_ats:
            txt = tr.jp_text.strip()
            if not txt and tr.kind != "decor":
                empty_dropped += 1
                continue
            # Gate 1: blank/smooth low-contrast crop hallucination
            contrast = _crop_luma_contrast(at.best_crop)
            if tr.kind != "decor" and contrast < cfg.timing.min_crop_contrast:
                gibberish_dropped += 1
                continue
            # Gate 2: evidence-aware low-confidence gibberish (runs AFTER multi-crop recheck!)
            # Persistent, high-contrast, colored halo subtitles stay kept even on stylized short lines (e.g. くそ……)
            dur_ms = tr.end_ms - tr.start_ms
            strong_visual_sub = (
                tr.kind == "dialogue"
                and _has_cjk_or_kana(txt)
                and tr.obs_count >= 3
                and dur_ms >= 350
                and contrast >= 120.0
                and (cfg.color_policy == "monochrome" or tr.color_mode != "uncolored")
            )
            effective_min_conf = min(cfg.timing.min_ocr_conf, 0.48) if strong_visual_sub else cfg.timing.min_ocr_conf
            if tr.kind != "decor" and tr.ocr_conf < effective_min_conf:
                gibberish_dropped += 1
                continue
            # Gate 3: fleeting 1-2 frame short-token garbage (e.g., transient 'A'/'DO' popups)
            if (
                tr.kind == "dialogue"
                and len(txt) <= 2
                and tr.obs_count <= 2
                and tr.ocr_conf < cfg.timing.min_short_ocr_conf
            ):
                gibberish_dropped += 1
                continue
            if tr.kind in ("note", "title") and _PURE_NUM_RE.match(txt):
                decor_box_count += 1
                continue
            if _is_overhead_numeric_prop(tr, cfg):
                decor_box_count += 1
                continue
            if tr.kind == "note" and len(txt) <= 1 and (txt in "•●・·-—_.,!?" or txt.isascii()):
                decor_box_count += 1
                continue
            if tr.kind == "note" and len(txt) <= 1 and ((0.5 * (tr.bbox[0] + tr.bbox[2])) >= 0.48 or (tr.end_ms - tr.start_ms) < 450):
                decor_box_count += 1
                continue
            if tr.kind == "note" and len(txt) <= 2 and tr.obs_count <= 2 and tr.ocr_conf < 0.85:
                decor_box_count += 1
                continue
            # Giant low-confidence single-character background blob (e.g., そ at hn=0.184, conf=0.094)
            if tr.kind == "dialogue" and (tr.bbox[3] - tr.bbox[1]) > 0.14 and len(txt) <= 1 and tr.ocr_conf < 0.35:
                decor_box_count += 1
                continue
            prelim.append(tr)

    # Drop lone rhythm/operator/Landolt symbols & single uncolored ASCII UI letters (e.g., +, X, W, COOC)
    _ascii_noise_re = re.compile(r"^[A-Za-z0-9〇○×✕△▽□■!！+＋=＝÷]{1,2}$")
    _pure_ui_op_re = re.compile(r"^[+＋=＝÷×✕〇○●]+$")
    filtered: list[Track] = []
    for tr in prelim:
        txt = tr.jp_text.strip()
        if tr.kind in ("dialogue", "title", "note") and (_PURE_DEBRIS_PUNCT_RE.match(txt) or _is_landolt_ring_prop(txt)):
            decor_box_count += 1
            continue
        if tr.kind == "dialogue" and _pure_ui_op_re.match(txt) and (tr.color_mode == "uncolored" or len(txt) == 1):
            decor_box_count += 1
            continue
        if _is_tiny_concurrent_digit_glitch(tr, prelim) or _is_tiny_concurrent_zero_prop(tr, prelim):
            decor_box_count += 1
            continue
        if tr.kind == "dialogue" and len(txt) == 1 and _RHYTHM_SYM_RE.match(txt):
            has_real_peer = any(
                o is not tr and o.kind == "dialogue"
                and o.start_ms < tr.end_ms - 60 and tr.start_ms < o.end_ms - 60
                and not (len(o.jp_text.strip()) == 1 and _RHYTHM_SYM_RE.match(o.jp_text.strip()))
                for o in prelim
            )
            if not has_real_peer:
                decor_box_count += 1
                continue
        if (
            cfg.color_policy != "monochrome"
            and tr.kind == "dialogue"
            and tr.color_mode == "uncolored"
            and _ascii_noise_re.match(txt)
        ):
            decor_box_count += 1
            continue
        if _is_stray_single_ascii_ghost(tr, prelim) or _is_low_conf_latin_debris(tr, prelim):
            decor_box_count += 1
            continue
        if _is_legal_or_store_boilerplate(tr) or _is_giant_short_prop(tr, cfg) or _is_concurrent_short_latin_prop(tr, prelim):
            decor_box_count += 1
            continue
        if tr.kind == "dialogue":
            m_lead = _LEADING_ASCII_PRINT_LINE_RE.match(tr.jp_text or "")
            if m_lead:
                tail = m_lead.group(1).strip()
                if len(re.findall(r"[\u3040-\u30ff\u4e00-\u9fff]", tail)) >= 4:
                    tr.jp_text = tail
        filtered.append(tr)

    # P1: Whole-video style fingerprint + 8-feature soft-scorer debris removal (before card promotion / merge)
    # Run narrow same-text dialogue shard stitch FIRST so obs=1 jitter fragments aren't dropped prematurely.
    at_by_id = {tr.id: at for tr, at in kept_ats}
    orig_dlg_count = sum(1 for t in filtered if t.kind == "dialogue")
    if not cfg.timing.skip_rec:
        filtered = _stitch_adjacent_dialogue_shards(filtered, at_by_id, max_gap_ms=200, min_iou=0.75)
    halo_scores: dict[str, float] = {}
    for tr in filtered:
        at = at_by_id.get(tr.id)
        if at is not None and at.best_crop is not None and at.best_crop.size > 0:
            halo_scores[tr.id] = compute_halo_score(
                at.best_crop,
                None,
                require_white_halo=cfg.classifier.require_white_halo,
                require_dark_outline=cfg.classifier.require_dark_outline,
            )
    filtered, fp_dropped = filter_tracks_by_fingerprint(
        filtered,
        cfg,
        halo_scores=halo_scores,
        min_track_score=0.72,
        skip_rec=cfg.timing.skip_rec,
        min_dialogue_count=orig_dlg_count,
    )
    decor_box_count += fp_dropped

    # Promote paired lines directly BELOW or ABOVE a static `card` (keywords come strictly from cfg.classifier.card_keywords)
    card_kws = cfg.classifier.card_keywords
    cards_ref = [t for t in filtered if t.kind == "card"]
    for t in filtered:
        if t.kind == "dialogue" and (any(kw in t.jp_text for kw in card_kws) or any(
            abs(t.start_ms - c.start_ms) <= 250 and abs(t.end_ms - c.end_ms) <= 300
            and (
                (-0.005 <= (t.bbox[1] - c.bbox[3]) <= 0.045)
                or (-0.012 <= (c.bbox[1] - t.bbox[3]) <= 0.045)
            )
            and (
                (t.speaker_style == c.speaker_style and t.speaker_style != "原文同色#正文#1")
                or cie_delta_e(hex_to_rgb(t.color_hex), hex_to_rgb(c.color_hex)) <= 24.0
            )
            for c in cards_ref
        )):
            t.kind = "card"
    # Second pass: catch keyword-promoted cards pulling their paired header line above
    cards_ref2 = [t for t in filtered if t.kind == "card"]
    for t in filtered:
        if t.kind == "dialogue" and any(
            abs(t.start_ms - c.start_ms) <= 250 and abs(t.end_ms - c.end_ms) <= 300
            and (-0.012 <= (c.bbox[1] - t.bbox[3]) <= 0.045)
            and (
                (t.speaker_style == c.speaker_style and t.speaker_style != "原文同色#正文#1")
                or cie_delta_e(hex_to_rgb(t.color_hex), hex_to_rgb(c.color_hex)) <= 24.0
            )
            for c in cards_ref2
        ):
            t.kind = "card"

    # Timing polish pipeline + series-configurable color consistency / exact direct sampling
    polished = filtered if cfg.timing.skip_rec else merge_split_same_text_tracks(filtered, max_gap_ms=300, card_keywords=card_kws)
    polished = dedup_contained_tracks(polished)
    polished = absorb_fade_tail_ghosts(polished)
    polished = absorb_occluded_board_fragments(polished)
    polished = dedup_scrolling_feed_tracks(polished)
    polished = promote_horizontal_static_top_banners(polished, is_vertical=cfg.is_vertical)
    shake_absorbed = 0
    if not cfg.timing.skip_rec:
        polished, shake_absorbed = consolidate_shaking_fragments(polished)
    polished = merge_horizontal_split_tracks(
        polished,
        time_tol_ms=160,
        allow_monochrome=(cfg.color_policy == "monochrome"),
    )
    polished = merge_multiline_tracks(
        polished,
        time_tol_ms=160,
        allow_monochrome=(cfg.color_policy == "monochrome"),
    )
    polished = snap_hard_cut_boundaries(polished, snap_tol_ms=85)
    polished = _clip_tracks_outside_intervals(polished, skip_intervals_ms)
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

    # Zero-clipping representative-frame exact BT.709 color refinement via ffmpeg (before ID renumbering).
    ff_color_refined, ff_color_sec = _refine_cluster_colors_ffmpeg(polished, vpath, meta, cfg, at_by_id)

    # Flush & OCR detected mid-episode transition cards strictly inside `ocr_roi`
    if trans_tracker is not None:
        trans_tracker.flush_at(None)
        if trans_tracker.segments and cfg.transition is not None:
            trans_tracks = extract_transition_tracks(
                trans_tracker.segments,
                cfg.transition,
                cfg,
                detector,
                recognizer,
                secondary_recognizer=sec_rec_inst,
            )
            trans_tracks = _clip_tracks_outside_intervals(trans_tracks, skip_intervals_ms)
            polished.extend(trans_tracks)

    polished.sort(key=lambda t: (t.start_ms, t.bbox[1], t.bbox[0]))
    for i, tr in enumerate(polished, 1):
        tr.id = f"t_{i:04d}"

    total_s = time.perf_counter() - t0
    telemetry = {
        "video": str(vpath),
        "duration_ms": meta.duration_ms,
        "resolution": [meta.width, meta.height],
        "sampled_frames": sampled_frames,
        "det_frames_run": det_frames_run,
        "det_frames_skipped": det_frames_skipped,
        "flash_frames_skipped": flash_frames_skipped,
        "op_skipped_frames": op_skipped_frames,
        "decor_boxes_filtered": decor_box_count,
        "empty_dropped": empty_dropped,
        "gibberish_dropped": gibberish_dropped,
        "fingerprint_dropped": fp_dropped,
        "shake_fragments_absorbed": shake_absorbed,
        "ffmpeg_color_clusters_refined": ff_color_refined,
        "ffmpeg_color_sec": ff_color_sec,
        "det_provider": getattr(detector, "provider", "custom"),
        "rec_provider": getattr(recognizer, "provider", "none" if cfg.timing.skip_rec else "custom"),
        "det_sec": round(det_time, 2),
        "rec_sec": round(rec_time, 2),
        "rec_recheck_count": rec_recheck_count,
        "rec_recheck_improved": rec_recheck_improved,
        "secondary_rec_used": secondary_rec_used,
        "secondary_rec_improved": secondary_rec_improved,
        "total_sec": round(total_s, 2),
        "speed_x": round((meta.duration_ms / 1000.0) / max(0.01, total_s), 2),
        "counts_by_kind": {
            k: sum(1 for t in polished if t.kind == k)
            for k in ("dialogue", "title", "card", "note", "transition", "op", "decor")
        },
    }
    if on_progress:
        on_progress(1.0, f"Done {len(polished)} tracks in {total_s:.1f}s")
    return polished, telemetry
