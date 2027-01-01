# -*- coding: utf-8 -*-
"""Data-driven mid-episode transition card detector (flag-card HSV+pHash + legacy switch_roi fallback).

Runs inside `run_det_track`'s existing single-pass frame loop with zero extra video decoding.
Refines exact 1-frame start/end boundaries via `RawFrameWindow` and runs OCR strictly inside
`tcfg.ocr_roi` so bottom chibi clothing prints (e.g. `死` T-shirt) never pollute chapter titles.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

import cv2
import numpy as np

from autosub.config.schema import ProjectConfig, TransitionDetectorConfig
from autosub.core.models import Track
from autosub.core.video_io import RawFrameWindow
from autosub.timing.op_matcher import phash_u64

_BORDER_MASK_160X90 = np.zeros((90, 160), dtype=bool)
_BORDER_MASK_160X90[:11, :] = True
_BORDER_MASK_160X90[-11:, :] = True
_BORDER_MASK_160X90[:, :19] = True
_BORDER_MASK_160X90[:, -19:] = True

_CJK_KANA_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")


def _parse_optional_hash(bits: str) -> int | None:
    clean = "".join(str(bits or "").split())
    if len(clean) == 64 and all(ch in ("0", "1") for ch in clean):
        return int(clean, 2)
    return None


def _crop_norm_box(frame: np.ndarray, roi: tuple[float, float, float, float]) -> np.ndarray:
    h, w = frame.shape[:2]
    x1 = max(0, min(w - 1, int(round(roi[0] * w))))
    y1 = max(0, min(h - 1, int(round(roi[1] * h))))
    x2 = max(x1 + 1, min(w, int(round(roi[2] * w))))
    y2 = max(y1 + 1, min(h, int(round(roi[3] * h))))
    return frame[y1:y2, x1:x2]


def is_transition_card_frame(
    frame: np.ndarray,
    tcfg: TransitionDetectorConfig,
) -> tuple[bool, str, float]:
    """Return `(matched, match_kind, score)` for a single BGR frame."""
    if not tcfg.enabled or frame is None or frame.size == 0:
        return False, "", 0.0

    # Branch 1: Modern colored-border + white-center + invariant edge-pHash card
    if tcfg.mode in ("flag_card", "hybrid"):
        small = cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA)
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        bh = hsv[_BORDER_MASK_160X90]
        h_lo, s_lo, v_lo = tcfg.border_hsv_min
        h_hi, s_hi, v_hi = tcfg.border_hsv_max
        b_mask = (
            (bh[:, 0] >= h_lo) & (bh[:, 0] <= h_hi)
            & (bh[:, 1] >= s_lo) & (bh[:, 1] <= s_hi)
            & (bh[:, 2] >= v_lo) & (bh[:, 2] <= v_hi)
        )
        b_ratio = float(b_mask.mean())
        if b_ratio >= float(tcfg.border_min_ratio):
            cx1, cy1, cx2, cy2 = tcfg.center_roi
            cen = hsv[
                max(0, int(round(cy1 * 90))):min(90, max(1, int(round(cy2 * 90)))),
                max(0, int(round(cx1 * 160))):min(160, max(1, int(round(cx2 * 160)))),
            ]
            if cen.size > 0:
                cw = float(((cen[:, :, 1] < 35) & (cen[:, :, 2] > 215)).mean())
                if cw >= float(tcfg.center_white_min_ratio):
                    anchor_u64 = _parse_optional_hash(tcfg.anchor_phash_bits)
                    if anchor_u64 is None:
                        return True, "flag_card", b_ratio
                    anc_crop = _crop_norm_box(frame, tcfg.anchor_roi)
                    if anc_crop.size > 0:
                        dist = (phash_u64(anc_crop) ^ anchor_u64).bit_count()
                        if dist <= int(tcfg.anchor_max_dist):
                            return True, "flag_card", b_ratio

    # Branch 2: Legacy switch_roi pHash fallback
    if tcfg.mode in ("phash_only", "hybrid") and tcfg.legacy_hashes:
        legacy_u64s = [h for raw in tcfg.legacy_hashes if (h := _parse_optional_hash(raw)) is not None]
        if legacy_u64s:
            sw = _crop_norm_box(frame, tcfg.legacy_roi)
            if sw.size > 0:
                sh = phash_u64(sw)
                min_d = min((sh ^ lh).bit_count() for lh in legacy_u64s)
                if min_d <= int(tcfg.legacy_threshold):
                    return True, "legacy_phash", 1.0 - (min_d / 64.0)

    return False, "", 0.0


@dataclass
class _OpenTransition:
    first_fidx: int
    last_fidx: int
    first_ms: int
    last_ms: int
    hits: int
    match_kind: str
    samples: list[tuple[int, int, np.ndarray]] = field(default_factory=list)


@dataclass
class TransitionSegment:
    start_ms: int
    end_ms: int
    start_fidx: int
    end_fidx: int
    rep_fidx: int
    rep_frame: np.ndarray
    match_kind: str


class TransitionTracker:
    """Streaming single-pass transition card segmenter with 1-frame RawFrameWindow refinement."""

    def __init__(
        self,
        tcfg: TransitionDetectorConfig,
        fps: float,
        raw_win: RawFrameWindow | None = None,
        sample_fps: float | None = None,
    ) -> None:
        self.tcfg = tcfg
        self.fps = max(1.0, float(fps or 24.0))
        self.raw_win = raw_win
        self._step_ms = int(round(1000.0 / max(0.5, float(sample_fps)))) if sample_fps else 0
        self._eff_merge_gap_ms = max(int(tcfg.merge_gap_ms), int(round(self._step_ms * 1.5)) + 50)
        self._open: _OpenTransition | None = None
        self._segments: list[TransitionSegment] = []

    @property
    def segments(self) -> list[TransitionSegment]:
        return list(self._segments)

    def _keep_sample(self, op: _OpenTransition, fidx: int, ts_ms: int, frame: np.ndarray) -> None:
        snap = frame.copy()
        if len(op.samples) < 5:
            op.samples.append((fidx, ts_ms, snap))
        else:
            # Replace the sample nearest to the latest edge so index 2 stays near the steady middle
            op.samples[-1] = (fidx, ts_ms, snap)

    def _refine_bounds_raw_win(
        self,
        first_fidx: int,
        last_fidx: int,
        rep_fidx: int,
    ) -> tuple[int, int]:
        if self.raw_win is None:
            return first_fidx, last_fidx
        rep_thumb = self.raw_win.get(rep_fidx)
        if rep_thumb is None:
            return first_fidx, last_fidx
        rep_f = rep_thumb.astype(np.float32)
        max_step = max(1, int(round(self.fps * 0.6)))
        s_fidx = first_fidx
        for fi in range(first_fidx - 1, max(-1, first_fidx - max_step - 1), -1):
            th = self.raw_win.get(fi)
            if th is None or th.shape != rep_thumb.shape:
                break
            if float(np.mean(np.abs(th.astype(np.float32) - rep_f))) < 18.0:
                s_fidx = fi
            else:
                break
        e_fidx = last_fidx
        for fi in range(last_fidx + 1, last_fidx + max_step + 1):
            th = self.raw_win.get(fi)
            if th is None or th.shape != rep_thumb.shape:
                break
            if float(np.mean(np.abs(th.astype(np.float32) - rep_f))) < 18.0:
                e_fidx = fi
            else:
                break
        return s_fidx, e_fidx

    def _finalize_open(self, cutoff_ms: int | None = None) -> None:
        op = self._open
        self._open = None
        if op is None or not op.samples:
            return
        if op.match_kind == "legacy_phash" and op.hits < int(self.tcfg.legacy_min_hits):
            return
        mid_idx = len(op.samples) // 2
        rep_fidx, _rep_ms, rep_frame = op.samples[mid_idx]
        s_fidx, e_fidx = self._refine_bounds_raw_win(op.first_fidx, op.last_fidx, rep_fidx)
        start_ms = int(round(s_fidx * 1000.0 / self.fps)) if s_fidx != op.first_fidx else op.first_ms
        # End timestamp covers through the end of the last matching frame (+1 frame or sample step when raw_win is absent)
        frame_ms = int(round(1000.0 / self.fps))
        tail_ms = max(frame_ms, self._step_ms) if self.raw_win is None else frame_ms
        end_ms = (int(round(e_fidx * 1000.0 / self.fps)) + frame_ms) if e_fidx != op.last_fidx else (op.last_ms + tail_ms)
        if cutoff_ms is not None:
            end_ms = min(end_ms, int(cutoff_ms))
        dur_ms = end_ms - start_ms
        if dur_ms < int(self.tcfg.min_duration_ms) or dur_ms > int(self.tcfg.max_duration_ms):
            return
        self._segments.append(
            TransitionSegment(
                start_ms=start_ms,
                end_ms=end_ms,
                start_fidx=s_fidx,
                end_fidx=e_fidx,
                rep_fidx=rep_fidx,
                rep_frame=rep_frame,
                match_kind=op.match_kind,
            )
        )

    def observe(self, fidx: int, ts_ms: int, frame: np.ndarray) -> bool:
        matched, kind, _score = is_transition_card_frame(frame, self.tcfg)
        if matched:
            if self._open is not None and (ts_ms - self._open.last_ms) <= self._eff_merge_gap_ms:
                self._open.last_fidx = fidx
                self._open.last_ms = ts_ms
                self._open.hits += 1
                if kind == "flag_card":
                    self._open.match_kind = "flag_card"
                self._keep_sample(self._open, fidx, ts_ms, frame)
            else:
                if self._open is not None:
                    self._finalize_open(cutoff_ms=ts_ms)
                op = _OpenTransition(
                    first_fidx=fidx,
                    last_fidx=fidx,
                    first_ms=ts_ms,
                    last_ms=ts_ms,
                    hits=1,
                    match_kind=kind,
                )
                self._keep_sample(op, fidx, ts_ms, frame)
                self._open = op
            return True
        if self._open is not None and (ts_ms - self._open.last_ms) > self._eff_merge_gap_ms:
            self._finalize_open(cutoff_ms=None)
        return False

    def flush_at(self, cutoff_ms: int | None = None) -> None:
        self._finalize_open(cutoff_ms=cutoff_ms)


def _has_cjk_kana(text: str) -> bool:
    return bool(_CJK_KANA_RE.search(text or ""))


def extract_transition_tracks(
    segments: list[TransitionSegment],
    tcfg: TransitionDetectorConfig,
    cfg: ProjectConfig,
    detector: Any | None,
    recognizer: Any | None,
    secondary_recognizer: Any | None = None,
) -> list[Track]:
    """Run flag-interior OCR (`tcfg.ocr_roi`) on finalized transition segments and build `kind='transition'` tracks."""
    out: list[Track] = []
    rx1, ry1, rx2, ry2 = tcfg.ocr_roi
    for seg in segments:
        frame = seg.rep_frame
        fh, fw = frame.shape[:2]
        roi_x1 = max(0, int(round(rx1 * fw)))
        roi_y1 = max(0, int(round(ry1 * fh)))
        roi_x2 = min(fw, int(round(rx2 * fw)))
        roi_y2 = min(fh, int(round(ry2 * fh)))
        kept_boxes: list[tuple[int, int, int, int]] = []
        if detector is not None and roi_x2 > roi_x1 and roi_y2 > roi_y1:
            raw_boxes = detector.detect(frame) or []
            for b in raw_boxes:
                bw_raw = max(1.0, float(b.x2) - float(b.x1))
                bh_raw = max(1.0, float(b.y2) - float(b.y1))
                xc = (0.5 * (float(b.x1) + float(b.x2))) / max(1.0, float(fw))
                yc = (0.5 * (float(b.y1) + float(b.y2))) / max(1.0, float(fh))
                ix1 = max(roi_x1, int(round(float(b.x1))))
                iy1 = max(roi_y1, int(round(float(b.y1))))
                ix2 = min(roi_x2, int(round(float(b.x2))))
                iy2 = min(roi_y2, int(round(float(b.y2))))
                if ix2 <= ix1 or iy2 <= iy1:
                    continue
                clipped_h = float(iy2 - iy1)
                bh_n = clipped_h / max(1.0, float(fh))
                v_inside_ratio = clipped_h / bh_raw
                if rx1 <= xc <= rx2 and ry1 <= yc <= ry2 and bh_n >= 0.04 and v_inside_ratio >= 0.65:
                    kept_boxes.append((ix1, iy1, ix2, iy2))
            kept_boxes.sort(key=lambda b: (round(((0.5 * (b[1] + b[3])) / max(1.0, float(fh))) * 10.0), b[0]))

        jp_text = ""
        ocr_conf = 0.0
        union_bbox = (0.20, 0.34, 0.80, 0.60)
        if kept_boxes:
            union_bbox = (
                round(max(0.0, min(b[0] for b in kept_boxes) / max(1.0, float(fw))), 4),
                round(max(0.0, min(b[1] for b in kept_boxes) / max(1.0, float(fh))), 4),
                round(min(1.0, max(b[2] for b in kept_boxes) / max(1.0, float(fw))), 4),
                round(min(1.0, max(b[3] for b in kept_boxes) / max(1.0, float(fh))), 4),
            )
            if (not cfg.timing.skip_rec) and recognizer is not None:
                crops: list[np.ndarray] = []
                for bx1, by1, bx2, by2 in kept_boxes:
                    x1 = max(roi_x1, bx1 - 4)
                    y1 = max(roi_y1, by1 - 4)
                    x2 = min(roi_x2, bx2 + 4)
                    y2 = min(roi_y2, by2 + 4)
                    if x2 > x1 and y2 > y1:
                        crops.append(frame[y1:y2, x1:x2])
                if crops:
                    preds = recognizer.recognize_batch(crops)
                    final_preds: list[tuple[str, float]] = list(preds)
                    if secondary_recognizer is not None:
                        sec_idxs = [
                            i for i, (tx, cf) in enumerate(final_preds)
                            if (not str(tx or "").strip()) or float(cf) < float(cfg.timing.secondary_rec_conf)
                        ]
                        if sec_idxs:
                            sec_preds = secondary_recognizer.recognize_batch([crops[i] for i in sec_idxs])
                            for i, (stx, scf) in zip(sec_idxs, sec_preds):
                                otx, ocf = final_preds[i]
                                stx_s = str(stx or "").strip()
                                if stx_s and _has_cjk_kana(stx_s) and (not str(otx or "").strip() or float(scf) > float(ocf)):
                                    final_preds[i] = (stx_s, float(scf))
                    texts = [str(tx or "").strip() for tx, _ in final_preds if str(tx or "").strip()]
                    confs = [float(cf) for tx, cf in final_preds if str(tx or "").strip()]
                    jp_text = "\\N".join(texts)
                    ocr_conf = (sum(confs) / float(len(confs))) if confs else 0.0

        out.append(
            Track(
                id="tr_tmp",
                kind="transition",
                start_ms=int(seg.start_ms),
                end_ms=int(seg.end_ms),
                bbox=union_bbox,
                placement="in_place",
                speaker_style=tcfg.style or "转场#1",
                color_hex="#FFFFFF",
                color_mode="uncolored",
                jp_text=jp_text,
                cn_text="",
                ocr_conf=round(ocr_conf, 3),
                rep_frame_idx=int(seg.rep_fidx),
                note=f"[转场:{seg.match_kind}]",
                pos_x=None,
                pos_y=None,
                alignment=None,
                is_static_card=True,
            )
        )
    return out
