# -*- coding: utf-8 -*-
"""Focused unit tests for AutoSubtitle v2 core engine (Tasks 0-6 + Review Focus #1-#4)."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

# Ensure AutoSubtitle_New is on sys.path
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import autosub
from autosub.bridge.player_api import export_tracks_json, load_tracks_json
from autosub.config.profiles import list_profiles, load_profile
from autosub.core.ass_io import embed_multiborder, write_master_ass
from autosub.core.color import (
    extract_subtitle_color,
    extract_track_color_multiframe,
    hex_to_rgb,
    rgb_to_ass_bgr,
    stabilize_video_speaker_colors,
)
from autosub.core.layout import layout_tracks
from autosub.core.models import DetBox, Track, VideoMeta
from autosub.core.video_io import FrameRingBuffer, calibrate_bt601_to_bt709, is_flash_frame
from autosub.timing.det_track import (
    _same_track_match,
    _ActiveTrack,
    _crop_thumb_gray,
    merge_multiline_tracks,
    merge_split_same_text_tracks,
    run_det_track,
    snap_hard_cut_boundaries,
)
from autosub.timing.legacy_visual import run_legacy_visual
from autosub.timing.ocr_runtime import OcrCache, pick_width_bucket, resolve_cpu_threads
from autosub.timing.track_classifier import classify_box_kind


def _make_outlined_glyph_crop(fill_rgb, inner_rgb, outer_rgb, bg_rgb=(180, 40, 40), size=(64, 180)):
    """Render a synthetic outlined bar simulating a subtitle crop."""
    h, w = size
    img = np.full((h, w, 3), (bg_rgb[2], bg_rgb[1], bg_rgb[0]), dtype=np.uint8)
    # Outer ring
    cv2.rectangle(img, (18, 12), (w - 18, h - 12), (outer_rgb[2], outer_rgb[1], outer_rgb[0]), -1)
    # Inner ring (or colored stroke ring)
    cv2.rectangle(img, (26, 20), (w - 26, h - 20), (inner_rgb[2], inner_rgb[1], inner_rgb[0]), -1)
    # Core fill strokes (multiple thick horizontal/vertical bars)
    for x in range(34, w - 38, 18):
        cv2.rectangle(img, (x, 26), (x + 11, h - 26), (fill_rgb[2], fill_rgb[1], fill_rgb[0]), -1)
    return img


class TestConfigAndProfiles(unittest.TestCase):
    def test_version_and_no_business_env_vars(self):
        self.assertEqual(autosub.__version__, "2.1.0")
        autosub_dir = REPO_ROOT / "autosub"
        hits = []
        for p in autosub_dir.rglob("*.py"):
            txt = p.read_text(encoding="utf-8")
            if "AUTOSUBTITLE_" in txt:
                hits.append(str(p))
        self.assertEqual(hits, [], f"Found forbidden business env var refs: {hits}")

    def test_jackblock_vertical_defaults(self):
        profs = list_profiles()
        self.assertEqual(profs[:4], ["flag_chan", "parako", "hunxue_wanshiwu", "universal"])
        cfg = load_profile("parako_vertical_jackblock")
        self.assertEqual(cfg.style_main.font_name, "Resource Han Rounded CN")
        self.assertEqual(cfg.style_main.font_size, 62)
        self.assertEqual(cfg.style_main.inner_bord, 4.0)
        self.assertEqual(cfg.style_main.outer_bord, 11.0)
        self.assertEqual(cfg.style_main.margin_v, 565)
        self.assertEqual(cfg.timing.sample_fps, 6.0)
        self.assertFalse(cfg.translation.allow_paid_deepseek)
        self.assertEqual(len(cfg.palette), 11)

    def test_jackblock_horizontal_and_secondary_presets(self):
        cfg = load_profile("parako_horizontal_jackblock")
        self.assertEqual(cfg.style_main.font_size, 90)
        self.assertEqual(cfg.style_main.inner_bord, 3.0)
        self.assertEqual(cfg.style_main.outer_bord, 10.0)
        self.assertEqual(cfg.style_note.font_name, "Source Han Sans CN")
        self.assertEqual(cfg.default_placement, "above_jp")
        cfg_bi = load_profile("parako_horizontal_jackblock", {"default_placement": "bilingual_bottom"})
        self.assertEqual(cfg_bi.default_placement, "bilingual_bottom")

        ph = load_profile("parako_vertical_jackblock", {"outline_preset": "painhee_white_core"})
        self.assertTrue(ph.style_main.white_core_mode)
        self.assertEqual(ph.style_main.inner_color, "#6044EF")


class TestVideoIO(unittest.TestCase):
    def test_flash_detection(self):
        white = np.full((60, 60, 3), 255, dtype=np.uint8)
        black = np.full((60, 60, 3), 0, dtype=np.uint8)
        tex = np.random.RandomState(0).randint(0, 255, (60, 60, 3), dtype=np.uint8)
        self.assertEqual(is_flash_frame(white), "white")
        self.assertEqual(is_flash_frame(black), "black")
        self.assertEqual(is_flash_frame(tex), "none")

    def test_ring_buffer_eviction(self):
        rb = FrameRingBuffer(capacity=4)
        for i in range(6):
            rb.put(i, np.zeros((4, 4, 3), dtype=np.uint8))
        self.assertIsNone(rb.get(0))
        self.assertIsNone(rb.get(1))
        self.assertIsNotNone(rb.get(5))

    def test_bt709_noop(self):
        # bt601, unknown, and force=False bt709 must stay untouched
        img = np.full((10, 10, 3), (40, 120, 200), dtype=np.uint8)
        self.assertIs(calibrate_bt601_to_bt709(img, "bt601"), img)
        self.assertIs(calibrate_bt601_to_bt709(img, "unknown"), img)
        self.assertIs(calibrate_bt601_to_bt709(img, "bt709", force=False), img)

        # OpenCV-mangled BT.709 red (#EA1E3A -> BGR 58, 30, 234) restores to vivid #FC3136/#FD3237
        mangled = np.full((4, 4, 3), (58, 30, 234), dtype=np.uint8)
        fixed = calibrate_bt601_to_bt709(mangled, "bt709", force=True)
        b, g, r = [int(x) for x in fixed[0, 0]]
        self.assertTrue(250 <= r <= 255, f"expected R in [250,255], got {r}")
        self.assertTrue(47 <= g <= 54, f"expected G in [47,54], got {g}")
        self.assertTrue(52 <= b <= 59, f"expected B in [52,59], got {b}")


class TestColorExtractor(unittest.TestCase):
    def setUp(self):
        self.cfg = load_profile("parako_vertical_jackblock")

    def test_rgb_to_ass_bgr(self):
        self.assertEqual(rgb_to_ass_bgr("#05C8C7"), "&H00C7C805")
        self.assertEqual(rgb_to_ass_bgr("#FFFF70"), "&H0070FFFF")

    def test_core_fill_ignores_dark_and_white_rings(self):
        crop = _make_outlined_glyph_crop(
            fill_rgb=hex_to_rgb("#05C8C7"),
            inner_rgb=(32, 32, 32),
            outer_rgb=(255, 255, 255),
            bg_rgb=(190, 30, 30),
        )
        res = extract_subtitle_color(crop, DetBox(0, 0, 180, 64), self.cfg.palette)
        self.assertEqual(res.matched_style, "多多光#正文#1")
        self.assertEqual(res.mode, "core_fill")

    def test_white_core_color_ring_detection(self):
        crop = _make_outlined_glyph_crop(
            fill_rgb=(255, 255, 255),
            inner_rgb=hex_to_rgb("#6044EF"),
            outer_rgb=(255, 255, 255),
            bg_rgb=(40, 40, 50),
        )
        res = extract_subtitle_color(crop, DetBox(0, 0, 180, 64), self.cfg.palette)
        self.assertEqual(res.mode, "white_core_ring")
        self.assertNotEqual(res.hex_rgb, "#FFFFFF")

    def test_confusable_and_new_palette_colors(self):
        for hx, expected in [
            ("#A83AC1", "紫色#正文#1"),
            ("#BD5BB2", "暗川理子#正文#1"),
            ("#0BC6BD", "多多光#正文#1"),
            ("#359BED", "蓝色#正文#1"),
            ("#FFFF70", "暖黄#正文#1"),
            ("#F427B8", "洋红#正文#1"),
        ]:
            crop = _make_outlined_glyph_crop(hex_to_rgb(hx), (20, 20, 20), (255, 255, 255))
            res = extract_subtitle_color(crop, DetBox(0, 0, 180, 64), self.cfg.palette)
            self.assertEqual(res.matched_style, expected, f"Failed for {hx}: got {res}")

    def test_unknown_guest_color_fallback(self):
        crop = _make_outlined_glyph_crop((150, 111, 72), (20, 20, 20), (255, 255, 255))
        res = extract_subtitle_color(crop, DetBox(0, 0, 180, 64), self.cfg.palette)
        self.assertEqual(res.matched_style, "原文同色#正文#1")

    def test_multiframe_color_rescues_noisy_frame(self):
        clean = _make_outlined_glyph_crop(hex_to_rgb("#05C8C7"), (20, 20, 20), (255, 255, 255))
        noisy = _make_outlined_glyph_crop((150, 160, 110), (20, 20, 20), (255, 255, 255))
        res = extract_track_color_multiframe([clean, clean, clean, noisy], self.cfg.palette)
        self.assertIsNotNone(res)
        self.assertEqual(res.matched_style, "多多光#正文#1")

    def test_per_video_color_stabilizer_keeps_distinct_speakers(self):
        t_teal = [
            Track(f"a{i}", "dialogue", i * 1000, i * 1000 + 800, (0.2, 0.6, 0.8, 0.66),
                  speaker_style="多多光#正文#1", color_hex="#0BC6BD", obs_count=5)
            for i in range(3)
        ]
        t_blue = Track("b1", "dialogue", 4000, 4400, (0.2, 0.6, 0.8, 0.66),
                       speaker_style="蓝色#正文#1", color_hex="#2A9DF7", obs_count=2)
        t_edge = Track("e1", "dialogue", 5000, 5200, (0.2, 0.6, 0.8, 0.66),
                       speaker_style="原文同色#正文#1", color_hex="#14B8B0", obs_count=1)
        stabilize_video_speaker_colors(t_teal + [t_blue, t_edge], self.cfg.palette)
        self.assertEqual(t_blue.speaker_style, "蓝色#正文#1")
        self.assertEqual(t_edge.speaker_style, "多多光#正文#1")

    def test_dark_crimson_teacher_hue_rescue(self):
        crop = _make_outlined_glyph_crop((159, 107, 115), (20, 20, 20), (255, 255, 255))
        res = extract_subtitle_color(
            crop, DetBox(0, 0, 180, 64), self.cfg.palette, hue_rescues=self.cfg.hue_rescues
        )
        self.assertEqual(res.matched_style, "红色#正文#1")

    def test_colored_dark_outlines_extract_bright_pastel_fills(self):
        from autosub.core.color import cie_delta_e
        cases = [
            ("#A0FFFC", "#192C6A", "#EEDAD3", 4.0),
            ("#EE7BFB", "#4E2A0D", "#363B41", 4.0),
            ("#F38994", "#563620", "#DABD54", 5.0),
        ]
        for fill_hex, outline_hex, bg_hex, max_de in cases:
            fill_rgb = hex_to_rgb(fill_hex)
            crop = _make_outlined_glyph_crop(
                fill_rgb=fill_rgb,
                inner_rgb=hex_to_rgb(outline_hex),
                outer_rgb=hex_to_rgb(bg_hex),
                bg_rgb=hex_to_rgb(bg_hex),
                size=(96, 260),
            )
            res = extract_subtitle_color(crop, DetBox(0, 0, 260, 96), [])
            self.assertEqual(res.mode, "core_fill", f"Unexpected mode for {fill_hex}/{outline_hex}: {res}")
            de = cie_delta_e(res.rgb, fill_rgb)
            self.assertLessEqual(
                de, max_de,
                f"Expected {fill_hex} inside {outline_hex}, got {res.hex_rgb} (ΔE={de:.2f})",
            )

    def test_unclosed_colored_dark_outline_fallback_does_not_invert_to_outline(self):
        from autosub.core.color import cie_delta_e
        fill_rgb = hex_to_rgb("#A0FFFC")
        outline_rgb = hex_to_rgb("#192C6A")
        bg_rgb = hex_to_rgb("#EEDAD3")
        h, w = 96, 260
        crop = np.full((h, w, 3), bg_rgb[::-1], dtype=np.uint8)
        # Draw dark navy outline open at top & bottom borders so dark_core cannot close
        cv2.rectangle(crop, (20, 0), (w - 20, h - 1), outline_rgb[::-1], -1)
        cv2.rectangle(crop, (60, 0), (88, h - 1), bg_rgb[::-1], -1)
        cv2.rectangle(crop, (165, 0), (195, h - 1), bg_rgb[::-1], -1)
        # Bright pastel cyan strokes (lower HSV saturation than dark navy outline)
        for x in (34, 98, 130, 206):
            cv2.rectangle(crop, (x, 22), (x + 18, h - 22), fill_rgb[::-1], -1)
        res = extract_subtitle_color(crop, DetBox(0, 0, w, h), [])
        self.assertEqual(res.mode, "core_fill")
        de = cie_delta_e(res.rgb, fill_rgb)
        self.assertLessEqual(de, 6.0, f"Fallback inverted to outline: got {res.hex_rgb} (ΔE={de:.2f})")

    def test_dimmed_white_and_thin_white_with_colored_dark_outline_and_aa_fringe(self):
        # Case A: dimmed white fill (#D5D4D3, V=213) + dark brown outline + AA fringe + tiny red speck
        h, w = 100, 320
        crop_a = np.full((h, w, 3), hex_to_rgb("#2B2320")[::-1], dtype=np.uint8)
        cv2.rectangle(crop_a, (16, 12), (w - 16, h - 12), hex_to_rgb("#42320F")[::-1], -1)
        for x in (30, 82, 134, 186, 238):
            cv2.rectangle(crop_a, (x, 24), (x + 34, h - 24), hex_to_rgb("#754320")[::-1], -1)
            cv2.rectangle(crop_a, (x + 2, 26), (x + 32, h - 26), hex_to_rgb("#D5D4D3")[::-1], -1)
        # Add one small enclosed red accent square (~4% of glyph interior)
        cv2.rectangle(crop_a, (280, 38), (294, 52), hex_to_rgb("#DC3654")[::-1], -1)
        res_a = extract_subtitle_color(crop_a, DetBox(0, 0, w, h), [])
        self.assertEqual(res_a.hex_rgb, "#FFFFFF", f"Dimmed white failed: {res_a}")
        self.assertEqual(res_a.mode, "uncolored", f"Dimmed white mode failed: {res_a}")

        # Case B: thin white strokes (#FFF3FD) + dark purple outline + 2px purple AA fringe
        crop_b = np.full((h, w, 3), hex_to_rgb("#0F0713")[::-1], dtype=np.uint8)
        cv2.rectangle(crop_b, (16, 14), (w - 16, h - 14), hex_to_rgb("#1B0415")[::-1], -1)
        for x in (32, 86, 140, 194, 248):
            cv2.rectangle(crop_b, (x, 26), (x + 24, h - 26), hex_to_rgb("#723758")[::-1], -1)
            cv2.rectangle(crop_b, (x + 2, 28), (x + 22, h - 28), hex_to_rgb("#FFF3FD")[::-1], -1)
        res_b = extract_subtitle_color(crop_b, DetBox(0, 0, w, h), [])
        self.assertEqual(res_b.hex_rgb, "#FFFFFF", f"Thin white with AA fringe failed: {res_b}")
        self.assertEqual(res_b.mode, "uncolored", f"Thin white mode failed: {res_b}")

    def test_pale_pastel_lilac_dark_outline_preserved_while_true_white_stays_uncolored(self):
        from autosub.core.color import cie_delta_e
        h, w = 100, 320
        # Pale lavender #E1D1E3 (RGB=225,209,227, S=20, V=227, LabC=11.4) with dark outline + white outer halo
        crop_lilac = _make_outlined_glyph_crop(
            fill_rgb=(225, 209, 227),
            inner_rgb=(16, 16, 16),
            outer_rgb=(245, 245, 245),
            bg_rgb=(120, 60, 70),
            size=(h, w),
        )
        res_l = extract_subtitle_color(crop_lilac, DetBox(0, 0, w, h), [])
        self.assertEqual(res_l.mode, "core_fill", f"Pale lilac swallowed as uncolored: {res_l}")
        self.assertLessEqual(
            cie_delta_e(res_l.rgb, (225, 209, 227)), 3.0,
            f"Expected #E1D1E3, got {res_l.hex_rgb}",
        )

        # Warm off-white #F4E5E1 (RGB=244,229,225, S=20, LabC=5.7) MUST stay uncolored #FFFFFF
        crop_warm_w = _make_outlined_glyph_crop(
            fill_rgb=(244, 229, 225),
            inner_rgb=(20, 20, 20),
            outer_rgb=(245, 245, 245),
            bg_rgb=(90, 90, 110),
            size=(h, w),
        )
        res_w = extract_subtitle_color(crop_warm_w, DetBox(0, 0, w, h), [])
        self.assertEqual(res_w.mode, "uncolored", f"Warm off-white misclassified as colored: {res_w}")
        self.assertEqual(res_w.hex_rgb, "#FFFFFF")

    def test_white_core_vivid_blue_ring_on_dark_background_stays_white_core_ring(self):
        from autosub.core.color import cie_delta_e
        h, w = 110, 320
        bg_rgb = hex_to_rgb("#262626")
        edge_rgb = hex_to_rgb("#132075")
        ring_rgb = hex_to_rgb("#0619B9")
        core_rgb = hex_to_rgb("#E4EEFE")
        crop = np.full((h, w, 3), bg_rgb[::-1], dtype=np.uint8)
        for x in (26, 98, 170, 242):
            cv2.rectangle(crop, (x, 18), (x + 54, h - 18), edge_rgb[::-1], -1)
            cv2.rectangle(crop, (x + 2, 20), (x + 52, h - 20), ring_rgb[::-1], -1)
            cv2.rectangle(crop, (x + 8, 26), (x + 46, h - 26), core_rgb[::-1], -1)
        res = extract_subtitle_color(crop, DetBox(0, 0, w, h), [])
        self.assertEqual(res.mode, "white_core_ring", f"Lost white_core_ring mode: {res}")
        self.assertLessEqual(
            cie_delta_e(res.rgb, ring_rgb), 8.0,
            f"Expected vivid blue ring #0619B9, got {res.hex_rgb}",
        )

    def test_multiframe_white_core_ring_consensus_not_overridden_by_single_stray_frame(self):
        from autosub.core.color import cie_delta_e
        h, w = 110, 320
        bg_rgb = hex_to_rgb("#262626")
        edge_rgb = hex_to_rgb("#132075")
        ring_rgb = hex_to_rgb("#0619B9")
        core_rgb = hex_to_rgb("#E4EEFE")
        wc_crop = np.full((h, w, 3), bg_rgb[::-1], dtype=np.uint8)
        for x in (26, 98, 170, 242):
            cv2.rectangle(wc_crop, (x, 18), (x + 54, h - 18), edge_rgb[::-1], -1)
            cv2.rectangle(wc_crop, (x + 2, 20), (x + 52, h - 20), ring_rgb[::-1], -1)
            cv2.rectangle(wc_crop, (x + 8, 26), (x + 46, h - 26), core_rgb[::-1], -1)
        stray_white = _make_outlined_glyph_crop(
            fill_rgb=(250, 250, 250),
            inner_rgb=(20, 20, 20),
            outer_rgb=(20, 20, 20),
            bg_rgb=bg_rgb,
            size=(h, w),
        )
        res = extract_track_color_multiframe([wc_crop, wc_crop, wc_crop, wc_crop, stray_white], [])
        self.assertIsNotNone(res)
        self.assertEqual(res.mode, "white_core_ring", f"Consensus overridden by stray frame: {res}")
        self.assertLessEqual(
            cie_delta_e(res.rgb, ring_rgb), 8.0,
            f"Expected #0619B9 ring consensus, got {res.hex_rgb}",
        )


class TestOcrRuntimeHelpers(unittest.TestCase):
    def test_cpu_thread_cap_and_buckets(self):
        t = resolve_cpu_threads(0)
        self.assertGreaterEqual(t, 2)
        self.assertLessEqual(t, 8)
        self.assertEqual(pick_width_bucket(120), 160)
        self.assertEqual(pick_width_bucket(290), 320)
        self.assertEqual(pick_width_bucket(450), 480)
        self.assertEqual(pick_width_bucket(600), 640)
        self.assertEqual(pick_width_bucket(1100), 960)

    def test_cache_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            c = OcrCache(Path(td) / "ocr.db")
            self.assertIsNone(c.get("v1", "m1", "k1"))
            c.put("v1", "m1", "k1", "テスト", 0.98)
            self.assertEqual(c.get("v1", "m1", "k1"), ("テスト", 0.98))
            self.assertIsNone(c.get("v1", "m2", "k1"))
            c.close()


class TestTrackClassifierAndEngines(unittest.TestCase):
    def setUp(self):
        self.cfg = load_profile("parako_vertical_jackblock")
        self.bg = np.full((640, 360, 3), (80, 70, 90), dtype=np.uint8)

    def test_rejects_polka_dot_explosion(self):
        sibs = [DetBox(x * 30, y * 40, x * 30 + 18, y * 40 + 16) for x in range(6) for y in range(6)]
        self.assertEqual(classify_box_kind(sibs[15], self.bg, self.cfg, sibs, 5.0), "decor")

    def test_rejects_7col_calendar_digits(self):
        sibs = [DetBox(20 + c * 46, 200 + r * 26, 42 + c * 46, 218 + r * 26) for r in range(5) for c in range(7)]
        self.assertEqual(classify_box_kind(sibs[12], self.bg, self.cfg, sibs, 5.0), "decor")

    def test_rejects_vertical_and_radial_digits(self):
        vb = DetBox(100, 120, 140, 420)
        self.assertEqual(classify_box_kind(vb, self.bg, self.cfg, [vb], 5.0), "decor")
        rb = DetBox(120, 260, 155, 295, angle_deg=35.0)
        self.assertEqual(classify_box_kind(rb, self.bg, self.cfg, [rb], 5.0), "decor")

    def test_orange_banner_lower_middle_detected_as_title(self):
        fr = self.bg.copy()
        cv2.rectangle(fr, (30, 350), (330, 440), (0, 140, 255), -1)  # BGR orange
        box = DetBox(55, 370, 305, 420)
        self.assertEqual(classify_box_kind(box, fr, self.cfg, [box], 1.5), "title")

    def test_micro_flash_042s_and_white_flash_bridge(self):
        """Synthesize 24fps video: Teal (0-1.0s) -> SkyBlue (1.0-1.42s) -> Teal across 2 white flashes."""
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "synth.mp4"
            w, h, fps = 360, 640, 24.0
            vw = cv2.VideoWriter(str(mp4), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
            teal_crop = _make_outlined_glyph_crop(hex_to_rgb("#05C8C7"), (20, 20, 20), (255, 255, 255), (60, 60, 60), (48, 220))
            blue_crop = _make_outlined_glyph_crop(hex_to_rgb("#2A9DF7"), (20, 20, 20), (255, 255, 255), (60, 60, 60), (48, 120))

            for fi in range(72):  # 3.0s
                fr = np.full((h, w, 3), (60, 60, 60), dtype=np.uint8)
                if fi in (51, 52):
                    fr[:] = 255  # 2 pure white flash frames (hits sampled frame 52 at 6fps!)
                elif fi < 24:
                    fr[380:428, 70:290] = teal_crop
                elif fi < 34:  # 10 frames = 0.417s micro-flash!
                    fr[380:428, 120:240] = blue_crop
                else:
                    fr[380:428, 70:290] = teal_crop
                vw.write(fr)
            vw.release()

            class FakeDet:
                provider = "fake"
                def detect(self, bgr):
                    # Locate bright white halo rect
                    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
                    wm = ((hsv[:, :, 1] < 40) & (hsv[:, :, 2] > 230)).astype(np.uint8)
                    ys, xs = np.where(wm > 0)
                    if len(xs) < 200:
                        return []
                    return [DetBox(float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()), score=0.95)]

            class FakeRec:
                provider = "fake"
                def recognize_batch(self, crops):
                    return [("テスト", 0.99) for _ in crops]

            tracks, tel = run_det_track(mp4, self.cfg, detector=FakeDet(), recognizer=FakeRec())
            dlg = [t for t in tracks if t.kind == "dialogue"]
            self.assertEqual(len(dlg), 3, f"Expected 3 split tracks (incl 0.42s), got {dlg}")
            self.assertEqual([t.speaker_style for t in dlg], ["多多光#正文#1", "蓝色#正文#1", "多多光#正文#1"])
            self.assertGreaterEqual(tel["flash_frames_skipped"], 1)

            # Mode 1 zero-model legacy engine also returns valid blank tracks
            leg = run_legacy_visual(mp4, self.cfg)
            self.assertGreaterEqual(len(leg), 1)
            self.assertTrue(all(t.jp_text == "" for t in leg))

    def test_1frame_boundary_refinement_precision(self):
        """Synthetic 24fps clip: subtitle appears at EXACT frame 7 (292ms) and disappears after frame 22 (end 958ms)."""
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "exact.mp4"
            w, h, fps = 360, 640, 24.0
            vw = cv2.VideoWriter(str(mp4), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
            crop = _make_outlined_glyph_crop(hex_to_rgb("#05C8C7"), (20, 20, 20), (255, 255, 255), (60, 60, 60), (48, 220))
            for fi in range(40):
                fr = np.full((h, w, 3), (60, 60, 60), dtype=np.uint8)
                if 7 <= fi <= 22:
                    fr[380:428, 70:290] = crop
                vw.write(fr)
            vw.release()

            class FakeDet:
                provider = "fake"
                def detect(self, bgr):
                    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
                    wm = ((hsv[:, :, 1] < 40) & (hsv[:, :, 2] > 230)).astype(np.uint8)
                    ys, xs = np.where(wm > 0)
                    if len(xs) < 200:
                        return []
                    return [DetBox(float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()), score=0.95)]

            class FakeRec:
                provider = "fake"
                def recognize_batch(self, crops):
                    return [("テスト", 0.99) for _ in crops]

            tracks, _ = run_det_track(mp4, self.cfg, detector=FakeDet(), recognizer=FakeRec())
            dlg = [t for t in tracks if t.kind == "dialogue"]
            self.assertEqual(len(dlg), 1)
            self.assertLessEqual(abs(dlg[0].start_ms - round(7 * 1000 / fps)), 45)
            self.assertLessEqual(abs(dlg[0].end_ms - round(23 * 1000 / fps)), 45)

    def test_zero_gap_hard_cut_snap_and_multiline_merge(self):
        # Zero-gap snap on hard cut
        t1 = Track("t1", "dialogue", 0, 960, (0.2, 0.62, 0.8, 0.68), speaker_style="多多光#正文#1", color_hex="#05C8C7", jp_text="A")
        t2 = Track("t2", "dialogue", 1000, 2000, (0.2, 0.62, 0.8, 0.68), speaker_style="黑井正义#正文#1", color_hex="#F97F58", jp_text="B")
        snap_hard_cut_boundaries([t1, t2], snap_tol_ms=85)
        self.assertEqual(t1.end_ms, t2.start_ms)

        # Same-speaker 2-line merges, different-speaker 3-line stays split!
        m1 = Track("m1", "dialogue", 300, 2300, (0.2, 0.62, 0.8, 0.68), speaker_style="紫色#正文#1", color_hex="#CA54F9", jp_text="この数字見た時の")
        m2 = Track("m2", "dialogue", 300, 2300, (0.3, 0.685, 0.7, 0.745), speaker_style="紫色#正文#1", color_hex="#CA54F9", jp_text="バイブスは?")
        s1 = Track("s1", "dialogue", 32900, 35300, (0.45, 0.62, 0.55, 0.66), speaker_style="粉色#正文#1", color_hex="#FB7EDD", jp_text="1")
        s2 = Track("s2", "dialogue", 32900, 35300, (0.39, 0.66, 0.61, 0.70), speaker_style="紫色#正文#1", color_hex="#CA54F9", jp_text="666")
        s3 = Track("s3", "dialogue", 32900, 35300, (0.29, 0.70, 0.71, 0.75), speaker_style="多多光#正文#1", color_hex="#05C8C7", jp_text="1億")
        res = merge_multiline_tracks([m1, m2, s1, s2, s3])
        self.assertEqual(len(res), 4)
        merged_m = [t for t in res if "バイブス" in t.jp_text][0]
        self.assertIn("\\N", merged_m.jp_text)

        # Fragmented same-text stitch
        f1 = Track("f1", "dialogue", 1000, 1200, (0.2, 0.62, 0.8, 0.68), speaker_style="多多光#正文#1", color_hex="#05C8C7", jp_text="好み知らないから", ocr_conf=0.9)
        f2 = Track("f2", "dialogue", 1320, 2400, (0.2, 0.62, 0.8, 0.68), speaker_style="多多光#正文#1", color_hex="#05C8C7", jp_text="好み知らないから", ocr_conf=0.95)
        stitched = merge_split_same_text_tracks([f1, f2], max_gap_ms=300)
        self.assertEqual(len(stitched), 1)
        self.assertEqual((stitched[0].start_ms, stitched[0].end_ms), (1000, 2400))


class TestLayoutAssAndBridge(unittest.TestCase):
    def test_vertical_flip_and_multi_speaker_stack(self):
        cfg = load_profile("parako_vertical_jackblock")
        meta = VideoMeta("x.mp4", 1080, 1920, 24.0, 1000, 40000)
        high_t = Track("t1", "dialogue", 0, 1000, (0.2, 0.42, 0.8, 0.49), jp_text="高い")
        s1 = Track("t2", "dialogue", 3000, 4000, (0.3, 0.60, 0.7, 0.64), speaker_style="粉色#正文#1", jp_text="1")
        s2 = Track("t3", "dialogue", 3000, 4000, (0.3, 0.65, 0.7, 0.69), speaker_style="紫色#正文#1", jp_text="666")
        s3 = Track("t4", "dialogue", 3000, 4000, (0.2, 0.70, 0.8, 0.74), speaker_style="蓝色#正文#1", jp_text="1億")
        layout_tracks([high_t, s1, s2, s3], meta, cfg)
        self.assertEqual(high_t.placement, "below_jp")
        self.assertTrue(all(s.placement == "above_jp" for s in (s1, s2, s3)))
        self.assertLess(s1.pos_y, s2.pos_y)
        self.assertLess(s2.pos_y, s3.pos_y)

    def test_horizontal_top_avoid_and_idempotent_multiborder_and_bridge(self):
        cfg = load_profile("parako_horizontal_jackblock", {"date_watermark": "2026年12月28日"})
        meta = VideoMeta("h.mp4", 1920, 1080, 24.0, 500, 20000)
        card = Track("c1", "card", 1000, 3000, (0.2, 0.70, 0.8, 0.90), jp_text="火葺武烈栖")
        dlg = Track("d1", "dialogue", 1200, 2800, (0.2, 0.80, 0.8, 0.90), jp_text="テスト", cn_text="测试")
        layout_tracks([card, dlg], meta, cfg)
        self.assertEqual(dlg.placement, "top_avoid")
        self.assertEqual(dlg.alignment, 8)

        with tempfile.TemporaryDirectory() as td:
            m = write_master_ass([card, dlg], meta, cfg, Path(td) / "out.master.ass")
            f1 = embed_multiborder(m, cfg, Path(td) / "out1.final.ass")
            f2 = embed_multiborder(f1, cfg, Path(td) / "out2.final.ass")
            self.assertEqual(f1.read_bytes(), f2.read_bytes())
            self.assertIn("原视频发布于2026年12月28日", m.read_text(encoding="utf-8-sig"))

            jp = export_tracks_json([card, dlg], meta, cfg, Path(td) / "out.tracks.json")
            m2, info, ts2 = load_tracks_json(jp)
            self.assertEqual(m2.width, 1920)
            self.assertEqual(info["profile"], "parako_horizontal_jackblock")
            self.assertEqual(len(ts2), 2)
            self.assertEqual(ts2[1].placement, "top_avoid")


class TestUniversalAndTranslate(unittest.TestCase):
    def test_resource_monitor_records_metrics(self):
        from autosub.core.profiler import ResourceMonitor, measure_model_disk_mb
        with ResourceMonitor(track_gpu=False, sample_interval_sec=0.02) as mon:
            buf = bytearray(2 * 1024 * 1024)
            _ = sum(buf[:1024])
        s = mon.summary()
        self.assertGreaterEqual(s["wall_sec"], 0.0)
        self.assertGreater(s["peak_rss_mb"], 0.0)
        self.assertEqual(s["peak_vram_mb"], 0.0)
        self.assertEqual(measure_model_disk_mb([Path(__file__)]) >= 0.0, True)

    def test_legacy_visual_zero_model_timing_and_color(self):
        from autosub.timing.legacy_visual import run_legacy_visual_with_telemetry
        cfg = load_profile("parako_vertical_jackblock")
        cfg.timing.sample_fps = 6.0
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "zero_model.mp4"
            w, h, fps = 360, 640, 24.0
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            vw = cv2.VideoWriter(str(mp4), fourcc, fps, (w, h))
            for i in range(60):  # 2.5s
                f = np.full((h, w, 3), (45, 40, 35), dtype=np.uint8)
                # Teal 0..1.0s (0..23), SkyBlue 1.0..1.42s (24..33), Teal 1.42..2.5s (34..59)
                col = (247, 157, 42) if 24 <= i < 34 else (199, 200, 5)
                cv2.rectangle(f, (80, 400), (280, 444), (255, 255, 255), -1)
                cv2.rectangle(f, (86, 406), (274, 438), (20, 20, 20), -1)
                cv2.rectangle(f, (92, 412), (268, 432), col, -1)
                vw.write(f)
            vw.release()
            tracks, tel = run_legacy_visual_with_telemetry(mp4, cfg)
            dlgs = [t for t in tracks if t.kind == "dialogue"]
            self.assertEqual(tel["det_provider"], "opencv_zero_model")
            self.assertEqual(tel["rec_provider"], "none")
            self.assertGreaterEqual(len(dlgs), 3)
            self.assertTrue(any(t.speaker_style == "蓝色#正文#1" for t in dlgs))
            self.assertTrue(any(t.speaker_style == "多多光#正文#1" for t in dlgs))

    def test_det_track_keyframe_skip_and_skip_rec(self):
        cfg = load_profile("parako_vertical_jackblock")
        cfg.timing.sample_fps = 6.0
        cfg.timing.enable_keyframe_skip = True
        cfg.timing.keyframe_heartbeat = 4
        cfg.timing.skip_rec = True
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "skip_test.mp4"
            w, h, fps = 360, 640, 24.0
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            vw = cv2.VideoWriter(str(mp4), fourcc, fps, (w, h))
            for i in range(132):  # 5.5s (goes past sec>3.5 skip activation!)
                f = np.full((h, w, 3), (40, 40, 40), dtype=np.uint8)
                # Static teal 0..4.5s (0..107), short blue flash 4.5..4.92s (108..117), teal 4.92..5.5s
                col = (247, 157, 42) if 108 <= i < 118 else (199, 200, 5)
                cv2.rectangle(f, (80, 400), (280, 444), (255, 255, 255), -1)
                cv2.rectangle(f, (86, 406), (274, 438), (20, 20, 20), -1)
                cv2.rectangle(f, (92, 412), (268, 432), col, -1)
                vw.write(f)
            vw.release()

            class FakeDet:
                provider = "fake"
                def detect(self, bgr):
                    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
                    wm = ((hsv[:, :, 1] < 40) & (hsv[:, :, 2] > 230)).astype(np.uint8)
                    ys, xs = np.where(wm > 0)
                    if len(xs) < 200:
                        return []
                    return [DetBox(float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()), score=0.95)]

            tracks, tel = run_det_track(mp4, cfg, detector=FakeDet(), recognizer=None)
            self.assertGreater(tel["det_frames_skipped"], 0)
            self.assertEqual(tel["rec_provider"], "none")
            dlgs = [t for t in tracks if t.kind == "dialogue"]
            self.assertTrue(any(t.speaker_style == "蓝色#正文#1" for t in dlgs))
            self.assertTrue(all(t.jp_text == "" for t in dlgs))

    def test_web_prompt_pack_export_and_parse_roundtrip(self):
        from autosub.translate.prompt_pack import (
            apply_web_translations,
            export_web_prompt_pack,
            parse_web_translation_reply,
        )
        cfg = load_profile("parako_vertical_jackblock")
        tracks = [
            Track("t_0001", "dialogue", 0, 1000, (0.2, 0.62, 0.8, 0.68), speaker_style="多多光#正文#1", jp_text="俺の色は"),
            Track("t_0002", "dialogue", 1000, 2000, (0.2, 0.62, 0.8, 0.68), speaker_style="黑井正义#正文#1", jp_text="カレーの色だと"),
            Track("t_0003", "dialogue", 2000, 3000, (0.2, 0.62, 0.8, 0.68), speaker_style="蓝色#正文#1", jp_text="ごめん"),
        ]
        prompt = export_web_prompt_pack(tracks, cfg)
        self.assertIn("t_0001", prompt)
        self.assertIn("カレーの色だと", prompt)

        # Fenced JSON with 1 missing ID -> strict 1-to-1, never shifts!
        reply_json = '好的：\n```json\n[{"id":"t_0001","cn":"我的颜色是","note":""},{"id":"t_0003","cn":"抱歉","note":"双关"}]\n```'
        mapping, missing = parse_web_translation_reply(reply_json, tracks)
        self.assertEqual(missing, ["t_0002"])
        self.assertEqual(mapping["t_0001"][0], "我的颜色是")
        self.assertEqual(mapping["t_0003"], ("抱歉", "双关"))

        # Numbered-line fallback
        reply_lines = "t_0001: 我的颜色是\n[t_0002] 是咖喱色吧\n- t_0003: 抱歉"
        tracks2, stats = apply_web_translations(tracks, reply_lines)
        self.assertEqual(stats["matched"], 3)
        self.assertEqual(stats["missing_ids"], [])
        self.assertEqual(tracks2[1].cn_text, "是咖喱色吧")
        self.assertEqual(tracks2[1].translation_source, "web_prompt_pack")

    def test_compressed_indigo_and_green_hue_rescue(self):
        from autosub.core.color import _match_palette
        cfg = load_profile("parako_vertical_jackblock")
        s_blue, _ = _match_palette((0x54, 0x5F, 0xB0), cfg.palette, max_delta_e=cfg.max_color_delta_e, hue_rescues=cfg.hue_rescues)
        s_green, _ = _match_palette((0x67, 0xBC, 0x63), cfg.palette, max_delta_e=cfg.max_color_delta_e, hue_rescues=cfg.hue_rescues)
        self.assertEqual(s_blue, "深蓝#正文#1")
        self.assertEqual(s_green, "绿色#正文#1")
        # Without profile hue_rescues, core must NOT hardcode series-specific rescues!
        s_green_raw, _ = _match_palette((0x67, 0xBC, 0x63), cfg.palette, max_delta_e=cfg.max_color_delta_e, hue_rescues=[])
        self.assertEqual(s_green_raw, "原文同色#正文#1")

    def test_patchy_orange_background_not_title(self):
        # Dialogue sitting over partial warm orange patch (<36% uniform) must stay dialogue, not title
        bgr = np.full((1920, 1080, 3), (60, 70, 80), dtype=np.uint8)
        # Small orange sleeve blob on right side only
        cv2.rectangle(bgr, (560, 1200), (760, 1380), (40, 140, 240), -1)
        # Add white-halo text box spanning center
        cv2.rectangle(bgr, (280, 1240), (800, 1340), (255, 255, 255), -1)
        cv2.rectangle(bgr, (290, 1250), (790, 1330), (20, 20, 20), -1)
        cv2.rectangle(bgr, (300, 1260), (780, 1320), (5, 200, 199), -1)
        box = DetBox(280, 1240, 800, 1340, score=0.95)
        cfg = load_profile("parako_vertical_jackblock")
        self.assertEqual(classify_box_kind(box, bgr, cfg, [box], sec=1.5), "dialogue")

    def test_timing_pipeline_has_zero_llm_imports(self):
        import ast
        forbidden = {"openai", "google", "anthropic", "requests", "httpx", "aiohttp", "urllib", "litellm"}
        root = Path(r"d:\AutoSubtitle\AutoSubtitle_New\autosub")
        for sub in ("timing", "core", "config", "eval"):
            for pyf in (root / sub).rglob("*.py"):
                tree = ast.parse(pyf.read_text(encoding="utf-8"), filename=str(pyf))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            top = alias.name.split(".")[0]
                            self.assertNotIn(top, forbidden, f"Forbidden import {alias.name} in {pyf}")
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        top = node.module.split(".")[0]
                        self.assertNotIn(top, forbidden, f"Forbidden import {node.module} in {pyf}")

    def test_core_has_zero_series_hardcoding(self):
        forbidden_tokens = ["能力：", "能力:", "超能力高校", "富樫", "富極", "深蓝#", "绿色#", "红色#"]
        root = Path(r"d:\AutoSubtitle\AutoSubtitle_New\autosub")
        for sub in ("core", "timing", "translate", "config", "eval"):
            for pyf in (root / sub).rglob("*.py"):
                txt = pyf.read_text(encoding="utf-8")
                for tok in forbidden_tokens:
                    self.assertNotIn(tok, txt, f"Hardcoded series token {tok!r} found in {pyf}")

    def test_generic_profiles_load_cleanly(self):
        from autosub.config.profiles import list_profiles
        keys = set(list_profiles())
        for need in ("flag_chan", "parako", "hunxue_wanshiwu", "universal"):
            self.assertIn(need, keys)
        # Legacy aliases stay backward-compatible
        gw = load_profile("generic_horizontal_white")
        self.assertEqual(gw.color_policy, "monochrome")
        self.assertFalse(gw.classifier.require_white_halo)
        self.assertFalse(gw.classifier.enable_orange_title_banner)
        self.assertEqual(gw.style_main.outer_bord, 0.0)
        ga = load_profile("universal")
        self.assertEqual(ga.color_policy, "direct_sample")
        self.assertEqual(ga.palette, [])

    def test_monochrome_white_subtitle_mode(self):
        cfg = load_profile("generic_horizontal_white")
        cfg.timing.sample_fps = 6.0
        cfg.timing.skip_rec = True
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "mono_h.mp4"
            w, h, fps = 640, 360, 24.0
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            vw = cv2.VideoWriter(str(mp4), fourcc, fps, (w, h))
            for i in range(48):  # 2.0s: 2 white-on-black-outline subtitles
                f = np.full((h, w, 3), (35, 35, 35), dtype=np.uint8)
                txt = "HELLO" if i < 24 else "WORLD"
                cv2.putText(f, txt, (210, 315), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (0, 0, 0), 6, cv2.LINE_AA)
                cv2.putText(f, txt, (210, 315), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (255, 255, 255), 2, cv2.LINE_AA)
                vw.write(f)
            vw.release()

            class FakeDet:
                provider = "fake"
                def detect(self, bgr):
                    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
                    ys, xs = np.where(gray > 200)
                    if len(xs) < 40:
                        return []
                    return [DetBox(float(xs.min()) - 4, float(ys.min()) - 4, float(xs.max()) + 4, float(ys.max()) + 4, score=0.95)]

            tracks, _ = run_det_track(mp4, cfg, detector=FakeDet(), recognizer=None)
            dlgs = [t for t in tracks if t.kind == "dialogue"]
            self.assertGreaterEqual(len(dlgs), 1)
            self.assertTrue(all(t.speaker_style == "正文#1" for t in dlgs))
            meta = VideoMeta(str(mp4), w, h, fps, 48, 2000)
            layout_tracks(dlgs, meta, cfg)
            m = write_master_ass(dlgs, meta, cfg, Path(td) / "mono.master.ass")
            fin = embed_multiborder(m, cfg, Path(td) / "mono.final.ass")
            fin_txt = fin.read_text(encoding="utf-8-sig")
            self.assertNotIn("白边框#正文#2", fin_txt)

    def test_auto_cluster_speaker_colors_without_palette(self):
        cfg = load_profile("generic_vertical_auto")
        cfg.timing.sample_fps = 6.0
        cfg.timing.skip_rec = True
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "auto_col.mp4"
            w, h, fps = 360, 640, 24.0
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            vw = cv2.VideoWriter(str(mp4), fourcc, fps, (w, h))
            for i in range(60):  # 2.5s: gold (#E8B020 -> BGR 32,176,232) and mint (#20D890 -> BGR 144,216,32)
                f = np.full((h, w, 3), (40, 40, 40), dtype=np.uint8)
                col = (32, 176, 232) if i < 36 else (144, 216, 32)
                cv2.rectangle(f, (80, 400), (280, 444), (255, 255, 255), -1)
                cv2.rectangle(f, (86, 406), (274, 438), (20, 20, 20), -1)
                cv2.rectangle(f, (92, 412), (268, 432), col, -1)
                vw.write(f)
            vw.release()

            class FakeDet:
                provider = "fake"
                def detect(self, bgr):
                    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
                    wm = ((hsv[:, :, 1] < 40) & (hsv[:, :, 2] > 230)).astype(np.uint8)
                    ys, xs = np.where(wm > 0)
                    if len(xs) < 200:
                        return []
                    return [DetBox(float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()), score=0.95)]

            tracks, _ = run_det_track(mp4, cfg, detector=FakeDet(), recognizer=None)
            dlgs = [t for t in tracks if t.kind == "dialogue"]
            styles = {t.speaker_style for t in dlgs}
            self.assertIn("角色1#正文#1", styles)
            self.assertIn("角色2#正文#1", styles)
            meta = VideoMeta(str(mp4), w, h, fps, 60, 2500)
            m = write_master_ass(dlgs, meta, cfg, Path(td) / "auto.master.ass")
            m_txt = m.read_text(encoding="utf-8-sig")
            self.assertIn("Style: 角色1#正文#1,", m_txt)
            self.assertIn("Style: 角色2#正文#1,", m_txt)

    def test_prompt_pack_uses_profile_series_config(self):
        from autosub.translate.prompt_pack import export_web_prompt_pack
        tracks = [Track("t_0001", "dialogue", 0, 1000, (0.2, 0.7, 0.8, 0.8), jp_text="こんにちは")]
        gen_prompt = export_web_prompt_pack(tracks, load_profile("generic_horizontal_white"))
        self.assertNotIn("超能力高校", gen_prompt)
        self.assertNotIn("富樫", gen_prompt)
        pk_cfg = load_profile("parako")
        pk_prompt = export_web_prompt_pack(tracks, pk_cfg)
        self.assertIn("超能力高校", pk_prompt)
        self.assertIn("黑井正义", pk_prompt)
        self.assertIn("暗川理子", pk_prompt)
        self.assertNotIn("常用说话人设定", pk_prompt)
        self.assertNotIn("OCR 修正", pk_prompt)
        self.assertNotIn("富極", pk_prompt)
        # Optional persona is injected only when explicitly filled in
        from autosub.config.schema import PaletteEntry
        pk_cfg.palette = [PaletteEntry("测试角色#正文#1", "#F8FF4D", "&H004DFFF8", persona="吐槽役")]
        self.assertIn("常用说话人设定", export_web_prompt_pack(tracks, pk_cfg))

    def test_low_conf_multicrop_recheck_fixes_single_frame_misread(self):
        cfg = load_profile("parako_vertical_jackblock")
        cfg.timing.sample_fps = 6.0
        cfg.timing.enable_keyframe_skip = False
        cfg.timing.rec_recheck_conf = 0.92
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "recheck.mp4"
            w, h, fps = 360, 640, 24.0
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            vw = cv2.VideoWriter(str(mp4), fourcc, fps, (w, h))
            for i in range(48):  # 2.0s static subtitle, frame ~24 has noisy background border
                bg_val = 95 if 20 <= i <= 26 else 40
                f = np.full((h, w, 3), (bg_val, bg_val, bg_val), dtype=np.uint8)
                cv2.rectangle(f, (80, 400), (280, 444), (255, 255, 255), -1)
                cv2.rectangle(f, (86, 406), (274, 438), (20, 20, 20), -1)
                cv2.rectangle(f, (92, 412), (268, 432), (199, 200, 5), -1)
                if 20 <= i <= 26:
                    # High-frequency speckles along edge raise Laplacian sharpness score
                    f[398:401, 80:280:4] = (255, 255, 255)
                vw.write(f)
            vw.release()

            class FakeDet:
                provider = "fake"
                def detect(self, bgr):
                    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
                    wm = ((hsv[:, :, 1] < 40) & (hsv[:, :, 2] > 230)).astype(np.uint8)
                    ys, xs = np.where(wm > 0)
                    if len(xs) < 200:
                        return []
                    return [DetBox(float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()), score=0.95)]

            class FakeRec:
                provider = "fake"
                def __init__(self):
                    self.calls = 0
                def recognize_batch(self, crops):
                    self.calls += 1
                    out = []
                    for c in crops:
                        # Primary noisy crop (bright bg border) misreads; trimmed/other crops read RIGHT
                        border_luma = float(c[0, :, 0].mean()) if c.shape[0] >= 4 else 40.0
                        if self.calls == 1 or border_luma > 70.0:
                            out.append(("WRONG", 0.45))
                        else:
                            out.append(("RIGHT", 0.96))
                    return out

            rec = FakeRec()
            tracks, tel = run_det_track(mp4, cfg, detector=FakeDet(), recognizer=rec)
            dlgs = [t for t in tracks if t.kind == "dialogue"]
            self.assertEqual(len(dlgs), 1)
            self.assertGreaterEqual(tel["rec_recheck_count"], 1)
            self.assertGreaterEqual(tel["rec_recheck_improved"], 1)
            self.assertEqual(dlgs[0].jp_text, "RIGHT")
            self.assertGreaterEqual(dlgs[0].ocr_conf, 0.95)

    def test_blank_frame_gibberish_strictly_blocked(self):
        cfg = load_profile("parako_vertical_jackblock")
        cfg.timing.sample_fps = 6.0
        cfg.timing.enable_keyframe_skip = False
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "blank_gib.mp4"
            w, h, fps = 360, 640, 24.0
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            vw = cv2.VideoWriter(str(mp4), fourcc, fps, (w, h))
            for i in range(72):  # 3.0s: 0..1s blank, 1..2s real sub, 2..3s blank
                f = np.full((h, w, 3), (45, 45, 45), dtype=np.uint8)
                if 24 <= i < 48:
                    cv2.rectangle(f, (90, 410), (270, 450), (255, 255, 255), -1)
                    cv2.rectangle(f, (96, 416), (264, 444), (20, 20, 20), -1)
                    cv2.rectangle(f, (102, 422), (258, 438), (199, 200, 5), -1)
                vw.write(f)
            vw.release()

            class FakeDet:
                provider = "fake"
                def __init__(self):
                    self.n = 0
                def detect(self, bgr):
                    self.n += 1
                    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
                    wm = ((hsv[:, :, 1] < 40) & (hsv[:, :, 2] > 230)).astype(np.uint8)
                    ys, xs = np.where(wm > 0)
                    if len(xs) >= 200:
                        return [DetBox(float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()), score=0.95)]
                    # Erroneously fire on smooth blank frame!
                    return [DetBox(100, 410, 220, 448, score=0.30)]

            class FakeRec:
                provider = "fake"
                def recognize_batch(self, crops):
                    out = []
                    for c in crops:
                        gray = cv2.cvtColor(c, cv2.COLOR_BGR2GRAY)
                        if float(gray.max() - gray.min()) > 100:
                            out.append(("はい", 0.92))
                        else:
                            out.append(("DO", 0.35))
                    return out

            tracks, tel = run_det_track(mp4, cfg, detector=FakeDet(), recognizer=FakeRec())
            dlgs = [t for t in tracks if t.kind == "dialogue"]
            self.assertEqual(len(dlgs), 1)
            self.assertEqual(dlgs[0].jp_text, "はい")
            self.assertGreaterEqual(tel["gibberish_dropped"], 1)

    def test_snow_background_not_misclassified_as_card(self):
        cfg = load_profile("parako_vertical_jackblock")
        # Smooth bright outdoor snow gradient (max_row_step << 22)
        snow = np.zeros((1920, 1080, 3), dtype=np.uint8)
        for y in range(1920):
            v = int(min(245, 165 + (y / 1920.0) * 75))
            snow[y, :, :] = (v, v, v)
        cv2.rectangle(snow, (260, 1290), (820, 1380), (255, 255, 255), -1)
        cv2.rectangle(snow, (270, 1300), (810, 1370), (20, 20, 20), -1)
        cv2.rectangle(snow, (280, 1310), (800, 1360), (199, 200, 5), -1)
        b_snow = DetBox(260, 1290, 820, 1380, score=0.95)
        self.assertEqual(classify_box_kind(b_snow, snow, cfg, [b_snow], sec=12.5), "dialogue")

        # Crisp rectangular semi-transparent pale white ability card (max_row_step >> 22)
        card_img = np.full((1920, 1080, 3), (60, 60, 70), dtype=np.uint8)
        cv2.rectangle(card_img, (0, 1332), (1080, 1520), (215, 215, 210), -1)
        cv2.rectangle(card_img, (320, 1340), (760, 1440), (255, 255, 255), -1)
        cv2.rectangle(card_img, (330, 1350), (750, 1430), (20, 20, 20), -1)
        cv2.rectangle(card_img, (340, 1360), (740, 1420), (247, 157, 42), -1)
        b_card = DetBox(320, 1340, 760, 1440, score=0.95)
        self.assertEqual(classify_box_kind(b_card, card_img, cfg, [b_card], sec=32.0), "card")

    def test_recall_first_keeps_real_short_167ms_flash(self):
        cfg = load_profile("parako_vertical_jackblock")
        cfg.timing.sample_fps = 6.0
        cfg.timing.enable_keyframe_skip = False
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "short167.mp4"
            w, h, fps = 360, 640, 24.0
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            vw = cv2.VideoWriter(str(mp4), fourcc, fps, (w, h))
            for i in range(48):
                f = np.full((h, w, 3), (40, 40, 40), dtype=np.uint8)
                if 16 <= i < 20:  # exact 4 frames = 167ms
                    cv2.rectangle(f, (100, 400), (260, 444), (255, 255, 255), -1)
                    cv2.rectangle(f, (106, 406), (254, 438), (20, 20, 20), -1)
                    cv2.rectangle(f, (112, 412), (248, 432), (199, 200, 5), -1)
                vw.write(f)
            vw.release()

            class FakeDet:
                provider = "fake"
                def detect(self, bgr):
                    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
                    wm = ((hsv[:, :, 1] < 40) & (hsv[:, :, 2] > 230)).astype(np.uint8)
                    ys, xs = np.where(wm > 0)
                    if len(xs) < 200:
                        return []
                    return [DetBox(float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()), score=0.90)]

            class FakeRec:
                provider = "fake"
                def recognize_batch(self, crops):
                    return [("はい", 0.90) for _ in crops]

            tracks, _ = run_det_track(mp4, cfg, detector=FakeDet(), recognizer=FakeRec())
            dlgs = [t for t in tracks if t.kind == "dialogue"]
            self.assertEqual(len(dlgs), 1)
            self.assertEqual(dlgs[0].jp_text, "はい")

    def test_direct_sample_exact_color_zero_shift(self):
        from autosub.core.color import assign_direct_sample_colors
        cfg = load_profile("parako_vertical_jackblock")
        self.assertEqual(cfg.color_policy, "direct_sample")
        t_p = Track("t1", "dialogue", 0, 1000, (0.2, 0.68, 0.8, 0.74), color_hex="#7A2DDE", color_mode="core_fill", jp_text="ひかるが黒で")
        t_gb = Track("t2", "dialogue", 1000, 2000, (0.2, 0.68, 0.8, 0.74), color_hex="#8BBFCE", color_mode="core_fill", jp_text="平均化したら")
        t_c1 = Track("t3", "dialogue", 2000, 3000, (0.2, 0.68, 0.8, 0.74), color_hex="#16DBC6", color_mode="core_fill", jp_text="1")
        t_c2 = Track("t4", "dialogue", 3000, 4000, (0.2, 0.68, 0.8, 0.74), color_hex="#15DAC5", color_mode="core_fill", jp_text="ん?")
        t_m = Track("t5", "dialogue", 4000, 5000, (0.2, 0.68, 0.8, 0.74), color_hex="#C100A6", color_mode="core_fill", jp_text="さあ")
        assign_direct_sample_colors([t_p, t_gb, t_c1, t_c2, t_m], cluster_delta_e=cfg.color_cluster_delta_e, palette=cfg.palette)
        self.assertEqual(t_c1.speaker_style, t_c2.speaker_style)
        self.assertNotEqual(t_c1.color_hex, "#05C8C7")
        self.assertNotEqual(t_gb.speaker_style, t_c1.speaker_style)
        self.assertEqual(t_gb.color_hex, "#8BBFCE")
        self.assertEqual(t_p.color_hex, "#7A2DDE")
        self.assertEqual(t_m.color_hex, "#C100A6")
        meta = VideoMeta("ds.mp4", 1080, 1920, 24.0, 120, 5000)
        with tempfile.TemporaryDirectory() as td:
            m = write_master_ass([t_p, t_gb, t_c1, t_c2, t_m], meta, cfg, Path(td) / "ds.master.ass")
            f = embed_multiborder(m, cfg, Path(td) / "ds.final.ass")
            m_txt = m.read_text(encoding="utf-8-sig")
            f_txt = f.read_text(encoding="utf-8-sig")
            self.assertIn("&H00CEBF8B", m_txt)
            self.assertIn("&H00DE2D7A", m_txt)
            self.assertIn("&H00A600C1", m_txt)
            self.assertIn("&H00CEBF8B", f_txt)
            self.assertIn("&H00DE2D7A", f_txt)
            self.assertNotIn("&H00C7C805", m_txt)
            self.assertNotIn("&H00FA5356", m_txt)

    def test_nested_subbox_and_edge_fragment_suppressed(self):
        from autosub.timing.det_track import _dedup_overlapping_same_row, dedup_contained_tracks
        main_b = DetBox(0.305 * 1080, 0.687 * 1920, 0.687 * 1080, 0.747 * 1920, score=0.47)
        edge_b = DetBox(0.257 * 1080, 0.692 * 1920, 0.351 * 1080, 0.738 * 1920, score=0.30)
        kept_b = _dedup_overlapping_same_row([edge_b, main_b])
        self.assertEqual(len(kept_b), 1)
        self.assertGreater(kept_b[0].bw, 300.0)
        # Even if tiny 1-char sub-box has higher score, full-line box wins
        tiny_hi = DetBox(0.340 * 1080, 0.692 * 1920, 0.420 * 1080, 0.738 * 1920, score=0.92)
        kept_hi = _dedup_overlapping_same_row([tiny_hi, main_b])
        self.assertEqual(len(kept_hi), 1)
        self.assertGreater(kept_hi[0].bw, 300.0)

        t_main = Track("u1", "dialogue", 12080, 13210, (0.244, 0.684, 0.689, 0.750), jp_text="うわー……", ocr_conf=0.89)
        t_ghost = Track("u2", "dialogue", 12080, 13210, (0.257, 0.692, 0.351, 0.738), jp_text="T", ocr_conf=0.78)
        s1 = Track("s1", "dialogue", 32900, 35300, (0.45, 0.62, 0.55, 0.66), jp_text="1")
        s2 = Track("s2", "dialogue", 32900, 35300, (0.39, 0.66, 0.61, 0.70), jp_text="666")
        s3 = Track("s3", "dialogue", 32900, 35300, (0.29, 0.70, 0.71, 0.75), jp_text="1億")
        res = dedup_contained_tracks([t_main, t_ghost, s1, s2, s3])
        self.assertEqual(len(res), 4)
        self.assertNotIn("T", [t.jp_text for t in res])

    def test_persistent_colored_stylized_subtitle_not_dropped(self):
        cfg = load_profile("parako_vertical_jackblock")
        cfg.timing.sample_fps = 6.0
        cfg.timing.enable_keyframe_skip = False
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "stylized.mp4"
            w, h, fps = 360, 640, 24.0
            vw = cv2.VideoWriter(str(mp4), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
            for i in range(72):  # 3.0s: 0.25..1.25s real colored sub, 2.0..2.2s fleeting glitch
                f = np.full((h, w, 3), (45, 45, 45), dtype=np.uint8)
                if 6 <= i < 30:
                    cv2.rectangle(f, (110, 410), (250, 452), (255, 255, 255), -1)
                    cv2.rectangle(f, (116, 416), (244, 446), (20, 20, 20), -1)
                    cv2.rectangle(f, (122, 422), (238, 440), (199, 200, 5), -1)
                vw.write(f)
            vw.release()

            class FakeDet:
                provider = "fake"
                def __init__(self):
                    self.f = 0
                def detect(self, bgr):
                    self.f += 1
                    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
                    wm = ((hsv[:, :, 1] < 40) & (hsv[:, :, 2] > 230)).astype(np.uint8)
                    ys, xs = np.where(wm > 0)
                    if len(xs) >= 200:
                        return [DetBox(float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()), score=0.70)]
                    if self.f in (12, 13):
                        return [DetBox(100, 410, 210, 448, score=0.30)]
                    return []

            class FakeRec:
                provider = "fake"
                def recognize_batch(self, crops):
                    out = []
                    for c in crops:
                        gray = cv2.cvtColor(c, cv2.COLOR_BGR2GRAY)
                        if float(gray.max() - gray.min()) > 100:
                            out.append(("《そ…", 0.50))
                        else:
                            out.append(("DO", 0.50))
                    return out

            tracks, _ = run_det_track(mp4, cfg, detector=FakeDet(), recognizer=FakeRec())
            dlgs = [t for t in tracks if t.kind == "dialogue"]
            self.assertEqual(len(dlgs), 1)
            self.assertEqual(dlgs[0].jp_text, "《そ…")

    def test_title_fade_same_text_stitches_across_color_shift(self):
        t1 = Track("t1", "title", 0, 2500, (0.262, 0.166, 0.735, 0.232), speaker_style="角色1#正文#1", color_hex="#E9840D", color_mode="core_fill", jp_text="わかるのは", ocr_conf=0.999)
        t2 = Track("t2", "title", 2380, 2667, (0.260, 0.166, 0.735, 0.232), speaker_style="角色2#正文#1", color_hex="#7A6853", color_mode="core_fill", jp_text="わかるのは", ocr_conf=0.995)
        stitched = merge_split_same_text_tracks([t1, t2], max_gap_ms=300)
        self.assertEqual(len(stitched), 1)
        self.assertEqual((stitched[0].start_ms, stitched[0].end_ms), (0, 2667))

    def test_direct_sample_keeps_colored_single_digit_dialogue(self):
        cfg = load_profile("parako_vertical_jackblock")
        cfg.timing.sample_fps = 6.0
        cfg.timing.enable_keyframe_skip = False
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "digit.mp4"
            w, h, fps = 360, 640, 24.0
            vw = cv2.VideoWriter(str(mp4), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
            for i in range(48):
                f = np.full((h, w, 3), (40, 40, 40), dtype=np.uint8)
                if 10 <= i < 24:
                    cv2.rectangle(f, (140, 400), (220, 444), (255, 255, 255), -1)
                    cv2.rectangle(f, (146, 406), (214, 438), (20, 20, 20), -1)
                    cv2.rectangle(f, (152, 412), (208, 432), (221, 126, 251), -1)
                vw.write(f)
            vw.release()

            class FakeDet:
                provider = "fake"
                def detect(self, bgr):
                    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
                    wm = ((hsv[:, :, 1] < 40) & (hsv[:, :, 2] > 230)).astype(np.uint8)
                    ys, xs = np.where(wm > 0)
                    if len(xs) < 150:
                        return []
                    return [DetBox(float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()), score=0.92)]

            class FakeRec:
                provider = "fake"
                def recognize_batch(self, crops):
                    return [("666", 0.96) for _ in crops]

            tracks, _ = run_det_track(mp4, cfg, detector=FakeDet(), recognizer=FakeRec())
            dlgs = [t for t in tracks if t.kind == "dialogue"]
            self.assertEqual(len(dlgs), 1)
            self.assertEqual(dlgs[0].jp_text, "666")

    def test_vertical_prop_slip_and_giant_non_halo_rejected(self):
        cfg = load_profile("parako_vertical_jackblock")
        bg = np.full((1920, 1080, 3), (70, 60, 55), dtype=np.uint8)
        # Tall vertical prop slip (ar=0.61, hn=0.115)
        slip = DetBox(820, 1080, 955, 1300, score=0.72)
        self.assertEqual(classify_box_kind(slip, bg, cfg, [slip], sec=12.0), "decor")
        # Giant non-halo background blob (wn=0.68, hn=0.21, halo=False)
        giant = DetBox(150, 900, 885, 1303, score=0.71)
        self.assertEqual(classify_box_kind(giant, bg, cfg, [giant], sec=8.0), "decor")

    def test_gemini_free_allowlist_blocks_paid_and_zero_quota_models(self):
        from autosub.translate.api_translator import is_allowed_free_gemini_model
        for ok_m in (
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite-preview",
            "gemini-3.8-flash",
            "gemini-3.6-flash",
            "gemma-4-31b-it",
            "gemma-4-26b-a4b-it",
        ):
            self.assertTrue(is_allowed_free_gemini_model(ok_m), f"Should allow free model {ok_m}")
        for bad_m in (
            "gemini-4-neon",
            "gemini-4-carbon",
            "gemini-3.1-pro",
            "gemini-2-flash",
            "gemini-2.0-flash",
            "deepseek-chat",
            "gemini-3.1-flash-image",
            "gemini-3.8-flash-tts",
        ):
            self.assertFalse(is_allowed_free_gemini_model(bad_m), f"Should block non-free model {bad_m}")

    def test_gemini_translator_key_suffix_guard_blocks_wrong_key(self):
        import httpx
        from autosub.translate.api_translator import translate_tracks
        called = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            called["n"] += 1
            return httpx.Response(200, json={})

        cfg = load_profile("parako_vertical_jackblock")
        tracks = [Track("t_0001", "dialogue", 0, 1000, (0.2, 0.7, 0.8, 0.76), jp_text="おはよう")]
        with httpx.Client(transport=httpx.MockTransport(handler)) as cli:
            with self.assertRaises(PermissionError):
                translate_tracks(
                    tracks, cfg, provider="gemini_free",
                    api_key="AIzaFakePaidVX2w", required_key_suffix="8LVA", http_client=cli,
                )
        self.assertEqual(called["n"], 0)

    def test_gemini_translator_429_rollover_and_strict_id_injection(self):
        import json, httpx
        from autosub.translate.api_translator import translate_tracks

        seen_paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_paths.append(request.url.path)
            if request.url.path == "/v1beta/models":
                return httpx.Response(200, json={"models": [
                    {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/gemini-3.1-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/gemma-4-31b-it", "supportedGenerationMethods": ["generateContent"]},
                ]})
            if "gemini-3.5-flash-lite:generateContent" in request.url.path:
                return httpx.Response(429, json={"error": {"message": "Quota exceeded"}})
            if "gemini-3.1-flash-lite:generateContent" in request.url.path:
                reply = (
                    "```json\n"
                    + json.dumps([
                        {"id": "t_0001", "cn": "早上好。", "note": ""},
                        {"id": "t_0002", "cn": "第一行\n第二行。", "note": "梗"},
                        {"id": "t_0003", "cn": "标题测试", "note": ""},
                    ], ensure_ascii=False)
                    + "\n```"
                )
                return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": reply}]}}]})
            return httpx.Response(404, json={})

        cfg = load_profile("parako_vertical_jackblock")
        tracks = [
            Track("t_0001", "dialogue", 100, 900, (0.2, 0.7, 0.8, 0.75), speaker_style="多多光#正文#1", color_hex="#16DBC6", jp_text="おはよう"),
            Track("t_0002", "dialogue", 900, 2100, (0.2, 0.7, 0.8, 0.78), speaker_style="洋红#正文#1", color_hex="#C100A6", jp_text="テストだよ"),
            Track("t_0003", "title", 0, 2500, (0.1, 0.1, 0.9, 0.2), jp_text="タイトル"),
        ]
        with httpx.Client(transport=httpx.MockTransport(handler)) as cli:
            out, tel = translate_tracks(
                tracks, cfg, provider="gemini_free",
                api_key="AIzaMockFree8LVA", required_key_suffix="8LVA", http_client=cli,
            )
        self.assertEqual(tel["models_used"], ["gemini-3.1-flash-lite"])
        self.assertEqual(tel["matched"], 3)
        self.assertEqual(tel["missing_ids"], [])
        self.assertEqual(out[0].cn_text, "早上好")
        self.assertEqual(out[1].cn_text, "第一行\\N第二行")
        self.assertEqual(out[1].note, "梗")
        self.assertEqual(out[0].translation_source, "gemini_free:gemini-3.1-flash-lite")
        self.assertEqual((out[0].start_ms, out[0].end_ms, out[0].color_hex), (100, 900, "#16DBC6"))

    def test_gemini_translator_missing_id_repair_pass(self):
        import json, httpx
        from autosub.translate.api_translator import translate_tracks
        call_n = {"i": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1beta/models":
                return httpx.Response(200, json={"models": [
                    {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                ]})
            call_n["i"] += 1
            if call_n["i"] == 1:
                arr = [{"id": "t_0001", "cn": "一", "note": ""}, {"id": "t_0002", "cn": "二", "note": ""}]
            else:
                arr = [{"id": "t_0003", "cn": "三", "note": ""}]
            txt = "```json\n" + json.dumps(arr, ensure_ascii=False) + "\n```"
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": txt}]}}]})

        cfg = load_profile("parako_vertical_jackblock")
        tracks = [
            Track("t_0001", "dialogue", 0, 500, (0.2, 0.7, 0.8, 0.75), jp_text="一"),
            Track("t_0002", "dialogue", 500, 1000, (0.2, 0.7, 0.8, 0.75), jp_text="二"),
            Track("t_0003", "dialogue", 1000, 1500, (0.2, 0.7, 0.8, 0.75), jp_text="三"),
        ]
        with httpx.Client(transport=httpx.MockTransport(handler)) as cli:
            out, tel = translate_tracks(
                tracks, cfg, provider="gemini_free",
                api_key="AIzaMockFree8LVA", required_key_suffix="8LVA", http_client=cli,
            )
        self.assertEqual(call_n["i"], 2)
        self.assertEqual(tel["matched"], 3)
        self.assertEqual(tel["missing_ids"], [])
        self.assertEqual([t.cn_text for t in out], ["一", "二", "三"])

    def test_pastel_dark_core_ignores_vivid_classroom_background(self):
        from autosub.core.color import cie_delta_e
        pastel_rgb = hex_to_rgb("#B7D8C4")
        vivid_bg = hex_to_rgb("#6CA8BD")
        crop = _make_outlined_glyph_crop(
            fill_rgb=pastel_rgb,
            inner_rgb=(20, 20, 20),
            outer_rgb=(255, 255, 255),
            bg_rgb=vivid_bg,
            size=(72, 220),
        )
        res = extract_subtitle_color(crop, DetBox(0, 0, 220, 72), [])
        self.assertEqual(res.mode, "core_fill")
        de = cie_delta_e(res.rgb, pastel_rgb)
        self.assertLessEqual(de, 4.0, f"Pastel drifted too far: got {res.hex_rgb}, ΔE={de:.2f}")

    def test_require_dark_outline_blocks_red_ink_paper_props(self):
        cfg = load_profile("generic_vertical_auto")
        cfg.classifier.require_dark_outline = True
        cfg.classifier.require_white_halo = True
        # White paper with red ink (no black outline -> dk < 0.05)
        paper = np.full((1920, 1080, 3), (248, 248, 248), dtype=np.uint8)
        cv2.rectangle(paper, (460, 1280), (620, 1340), (65, 55, 210), 6)
        cv2.rectangle(paper, (480, 1295), (600, 1325), (65, 55, 210), -1)
        b_prop = DetBox(450, 1270, 630, 1350, score=0.90)
        self.assertEqual(classify_box_kind(b_prop, paper, cfg, [b_prop], sec=22.0), "decor")

        # Real 3-layer outlined subtitle over gray wall
        wall = np.full((1920, 1080, 3), (90, 105, 110), dtype=np.uint8)
        cv2.rectangle(wall, (240, 1270), (840, 1370), (255, 255, 255), -1)
        cv2.rectangle(wall, (254, 1284), (826, 1356), (18, 18, 18), -1)
        cv2.rectangle(wall, (268, 1298), (812, 1342), (196, 216, 183), -1)
        b_sub = DetBox(240, 1270, 840, 1370, score=0.95)
        self.assertEqual(classify_box_kind(b_sub, wall, cfg, [b_sub], sec=22.0), "dialogue")

    def test_centered_upper_vertical_dialogue_and_top_note_guard(self):
        cfg = load_profile("generic_vertical_auto")
        bg = np.full((1920, 1080, 3), (75, 80, 85), dtype=np.uint8)
        # Centered upper-middle haloed punchline at yc=0.33
        cv2.rectangle(bg, (280, 560), (800, 700), (255, 255, 255), -1)
        cv2.rectangle(bg, (295, 575), (785, 685), (18, 18, 18), -1)
        cv2.rectangle(bg, (310, 590), (770, 670), (253, 234, 126), -1)
        b_high = DetBox(280, 560, 800, 700, score=0.95)
        self.assertEqual(classify_box_kind(b_high, bg, cfg, [b_high], sec=3.4), "dialogue")

        # Micro top-edge dot -> decor
        b_dot = DetBox(220, 120, 245, 145, score=0.80)
        self.assertEqual(classify_box_kind(b_dot, bg, cfg, [b_dot], sec=5.0), "decor")

        # Off-center right top-edge non-halo blob -> decor
        b_right = DetBox(650, 80, 880, 220, score=0.80)
        self.assertEqual(classify_box_kind(b_right, bg, cfg, [b_right], sec=16.0), "decor")

    def test_layout_distant_upper_track_does_not_flip_bottom_dialogue(self):
        cfg = load_profile("generic_vertical_auto")
        meta = VideoMeta("x.mp4", 1080, 1920, 24.0, 1000, 10000)
        upper = Track("u1", "dialogue", 1000, 2000, (0.35, 0.36, 0.65, 0.44), jp_text="上")
        lower = Track("l1", "dialogue", 1000, 2000, (0.20, 0.66, 0.80, 0.75), jp_text="下")
        layout_tracks([upper, lower], meta, cfg)
        self.assertEqual(upper.placement, "below_jp")
        self.assertEqual(lower.placement, "above_jp")

    def test_auto_profile_generates_and_saves_reusable_json(self):
        from autosub.config.auto_profile import auto_generate_profile
        from autosub.config.profiles import save_profile_json

        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "synth_pastel.mp4"
            w, h, fps = 360, 640, 24.0
            vw = cv2.VideoWriter(str(mp4), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
            c_mint = _make_outlined_glyph_crop(hex_to_rgb("#B7D8C4"), (18, 18, 18), (255, 255, 255), (108, 168, 189), (56, 220))
            c_apricot = _make_outlined_glyph_crop(hex_to_rgb("#FDD99D"), (18, 18, 18), (255, 255, 255), (70, 90, 110), (56, 220))
            for i in range(48):
                fr = np.full((h, w, 3), (189, 168, 108) if i < 24 else (110, 90, 70), dtype=np.uint8)
                fr[420:476, 70:290] = c_mint if i < 24 else c_apricot
                vw.write(fr)
            vw.release()

            class FakeDet:
                provider = "fake"
                def detect(self, bgr):
                    return [DetBox(88, 432, 272, 464, score=0.96)]

            cfg, rep = auto_generate_profile(
                mp4,
                profile_key="auto_test_show",
                display_name="自动测试剧",
                detector=FakeDet(),
                sample_count=16,
            )
            self.assertTrue(rep.is_vertical)
            self.assertTrue(cfg.classifier.require_white_halo)
            self.assertTrue(cfg.classifier.require_dark_outline)
            self.assertEqual(cfg.color_policy, "direct_sample")
            self.assertEqual(cfg.outline_preset, "jackblock_default")
            self.assertGreaterEqual(len(rep.detected_speaker_hexes), 2)

            out_json = save_profile_json(cfg, Path(td) / "auto_test_show.json")
            self.assertTrue(out_json.exists())
            cfg2 = load_profile(out_json)
            self.assertEqual(cfg2.profile_key, "auto_test_show")
            self.assertTrue(cfg2.classifier.require_dark_outline)
            self.assertEqual(cfg2.color_policy, "direct_sample")
            self.assertEqual(cfg2.dialogue_y_range, cfg.dialogue_y_range)

    def test_universal_base_inheritance_and_flag_chan_profile(self):
        profs = list_profiles()
        self.assertNotIn("_universal_base", profs)
        for req in ("flag_chan", "parako", "hunxue_wanshiwu", "universal"):
            self.assertIn(req, profs)
        base = load_profile("_universal_base")
        self.assertEqual(base.color_policy, "direct_sample")
        self.assertEqual(base.face_flip_y_thresh, 0.38)
        for key in profs:
            cfg = load_profile(key)
            self.assertEqual(cfg.profile_key, key)
            self.assertEqual(cfg.timing.rec_recheck_conf, 0.92)
            # No OCR typo corrections or one-off/arc-only entries inside built-in glossaries
            for bad in (
                "富極", "サイデー", "さつすが",
                "家家写楽", "八本勝馬", "嘘松実里", "星立ヴィ蘭高校",
                "白黒の迷宮編", "アヌビス", "ホルス", "双角王", "フェン",
            ):
                self.assertNotIn(bad, cfg.translation.glossary)
        fc = load_profile("flag_chan", orientation="vertical")
        self.assertEqual(fc.color_policy, "direct_sample")
        self.assertTrue(fc.classifier.require_white_halo)
        self.assertTrue(fc.classifier.require_dark_outline)
        self.assertFalse(fc.classifier.enable_top_notes)
        self.assertEqual(fc.dialogue_y_range, (0.43, 0.81))
        self.assertEqual(fc.style_main.font_size, 105)
        self.assertEqual(fc.style_main.inner_bord, 8.0)
        self.assertEqual(fc.style_main.outer_bord, 12.0)
        self.assertEqual(fc.style_main.outer_shadow, 4.0)
        self.assertEqual(fc.style_title.name, "开场白")
        self.assertEqual(len(fc.palette), 10)
        fc_map = {p.style_name: p for p in fc.palette}
        self.assertEqual(fc_map["死亡flag#正文#1"].hex_rgb, "#F8FF42")
        self.assertEqual(fc_map["路人男#正文#1"].hex_rgb, "#39A4FC")
        self.assertTrue(all(not p.persona for p in fc.palette))
        self.assertTrue({"旁白#1", "转场#1"}.issubset({es.name for es in fc.extra_styles}))
        pk_v = load_profile("parako", orientation="vertical")
        pk_h = load_profile("parako", orientation="horizontal")
        self.assertEqual(len(pk_v.palette), 11)
        pk_map = {p.style_name: p for p in pk_v.palette}
        self.assertEqual(pk_map["多多光#正文#1"].hex_rgb, "#05C8C7")
        self.assertEqual(pk_map["多多光#正文#1"].outline_hex, "#342A20")
        self.assertEqual(pk_map["黑井正义#正文#1"].hex_rgb, "#F97F58")
        self.assertEqual(pk_map["黑井正义#正文#1"].outline_hex, "#2C2837")
        self.assertTrue(all(not p.persona for p in pk_v.palette))
        for arc_name in ("二宫合", "嘘松实里", "鲛岛明子", "马田止戈夫", "小作奈留"):
            self.assertFalse(any(arc_name in p.style_name for p in pk_v.palette))
        for p_cfg in (pk_v, pk_h):
            self.assertEqual(p_cfg.style_main.font_size, 90)
            self.assertEqual(p_cfg.style_main.inner_bord, 3.0)
            self.assertEqual(p_cfg.style_main.outer_bord, 10.0)
            self.assertEqual(p_cfg.style_main.outer_shadow, 0.0)
            self.assertEqual(p_cfg.style_note.font_size, 80)
            self.assertEqual(p_cfg.style_note.inner_bord, 5.0)
            self.assertEqual(p_cfg.style_note.shadow, 2.0)
            self.assertEqual((p_cfg.style_note.margin_l, p_cfg.style_note.margin_r, p_cfg.style_note.margin_v), (50, 0, 50))
            self.assertEqual(p_cfg.style_title.font_size, 120)
            self.assertEqual(p_cfg.style_title.inner_bord, 7.0)
        pk_extras = {es.name: es for es in pk_v.extra_styles}
        self.assertEqual(pk_extras["标题2"].primary_color, "#FFDE0B")
        self.assertEqual(pk_extras["黑色#正文#1"].border_style, 3)
        hx_v = load_profile("hunxue_wanshiwu", orientation="vertical")
        hx_h = load_profile("hunxue_wanshiwu", orientation="horizontal")
        self.assertEqual(len(hx_v.palette), 8)
        hx_map = {p.style_name: p for p in hx_v.palette}
        self.assertEqual(hx_map["千夜#正文#1"].hex_rgb, "#FD3132")
        self.assertEqual(hx_map["千夜#正文#1"].outline_hex, "#34240F")
        self.assertEqual(hx_map["冰雨#正文#1"].hex_rgb, "#97FDF9")
        self.assertEqual(hx_map["冰雨#正文#1"].outline_hex, "#163661")
        self.assertEqual(hx_map["希迪#正文#1"].hex_rgb, "#FFFD38")
        self.assertEqual(hx_map["希迪#正文#1"].outline_hex, "#4B2F02")
        self.assertTrue(all(not p.persona for p in hx_v.palette))
        for ch3_name in ("阿萨沃", "奇代", "马查索"):
            self.assertFalse(any(ch3_name in p.style_name for p in hx_v.palette))
        self.assertEqual(hx_v.style_main.font_name, "Source Han Sans CN Heavy")
        self.assertEqual(hx_v.style_main.font_size, 80)
        self.assertEqual(hx_v.style_main.scale_x, 105)
        self.assertEqual(hx_v.style_main.inner_bord, 4.5)
        self.assertEqual(hx_v.style_main.outer_bord, 0.0)
        self.assertEqual(hx_v.style_main.shadow, 3.0)
        self.assertEqual(hx_v.style_title.name, "开场白")
        self.assertTrue({"白色-棕边框", "旁白#1"}.issubset({es.name for es in hx_v.extra_styles}))
        self.assertEqual(hx_h.style_main.font_name, "Source Han Sans CN Heavy")
        self.assertEqual(hx_h.style_main.font_size, 85)
        self.assertEqual(hx_h.style_main.scale_x, 105)
        self.assertEqual(hx_h.style_main.inner_bord, 6.5)
        self.assertEqual(hx_h.style_main.outer_bord, 0.0)
        self.assertEqual(hx_h.style_main.shadow, 3.0)
        self.assertEqual(len(load_profile("parako_vertical_jackblock").palette), 11)
        self.assertEqual(fc.classifier.opening_title_sec, 0.0)
        fc_h = load_profile("flag_chan", orientation="horizontal")
        self.assertFalse(fc_h.is_vertical)
        self.assertEqual(fc_h.reference_resolution, (1920, 1080))
        self.assertEqual(fc_h.default_placement, "above_jp")
        self.assertEqual(fc_h.style_main.font_size, 107)
        self.assertEqual(fc_h.style_main.inner_bord, 7.0)
        self.assertEqual(fc_h.style_main.outer_bord, 11.0)
        self.assertEqual(fc_h.style_main.outer_shadow, 4.0)
        hx = load_profile("hunxue_wanshiwu", orientation="vertical")
        self.assertFalse(hx.classifier.require_white_halo)
        self.assertFalse(hx.classifier.require_dark_outline)
        self.assertEqual(hx.dialogue_y_range, (0.43, 0.82))
        self.assertIn("カゲチヨ", hx.translation.glossary)

    def test_top_frame_edge_hair_blob_rejected_universally(self):
        cfg = load_profile("_universal_base")
        cfg.classifier.enable_top_notes = True
        cfg.classifier.require_white_halo = True
        bg = np.full((1920, 1080, 3), (235, 235, 235), dtype=np.uint8)
        # Hair block touching top frame edge (y1=0, hn=0.141, xc=0.72) with dark+white pixels
        cv2.rectangle(bg, (544, 0), (1010, 270), (30, 25, 20), -1)
        cv2.rectangle(bg, (560, 10), (700, 120), (245, 245, 245), -1)
        b_hair = DetBox(544, 0, 1010, 270, score=0.45)
        self.assertEqual(classify_box_kind(b_hair, bg, cfg, [b_hair], sec=17.9), "decor")

    def test_tight_trim_crop_preserves_horizontal_edges(self):
        from autosub.timing.det_track import _tight_trim_crop
        crop = np.zeros((60, 180, 3), dtype=np.uint8)
        trimmed = _tight_trim_crop(crop, px=3)
        self.assertIsNotNone(trimmed)
        self.assertEqual(trimmed.shape, (54, 180, 3))

    def test_keyframe_skip_probation_never_zombifies_or_drops_short_preceding_line(self):
        cfg = load_profile("flag_chan_vertical")
        cfg.timing.sample_fps = 6.0
        cfg.timing.enable_keyframe_skip = True
        cfg.timing.keyframe_heartbeat = 3
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "probation.mp4"
            w, h, fps = 360, 640, 24.0
            vw = cv2.VideoWriter(str(mp4), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
            c_a = _make_outlined_glyph_crop(hex_to_rgb("#B9DDC4"), (18, 18, 18), (255, 255, 255), (60, 70, 75), (48, 140))
            c_b = _make_outlined_glyph_crop(hex_to_rgb("#B9DDC4"), (18, 18, 18), (255, 255, 255), (60, 70, 75), (48, 220))
            for i in range(132):  # 5.5s: 0..3.6s static A1, 3.6..4.3s short A2, 4.3..5.5s wider B
                fr = np.full((h, w, 3), (75, 70, 60), dtype=np.uint8)
                if i < 86:
                    fr[420:468, 70:290] = c_b
                elif i < 103:
                    fr[420:468, 110:250] = c_a
                else:
                    fr[420:468, 70:290] = c_b
                vw.write(fr)
            vw.release()

            class FakeDet:
                provider = "fake"
                def detect(self, bgr):
                    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
                    wm = ((hsv[:, :, 1] < 28) & (hsv[:, :, 2] > 225)).astype(np.uint8)
                    ys, xs = np.where(wm > 0)
                    if len(xs) < 120:
                        return []
                    return [DetBox(float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()), score=0.95)]

            class FakeRec:
                provider = "fake"
                def recognize_batch(self, crops):
                    return [("短い" if c.shape[1] < 185 else "長い字幕", 0.98) for c in crops]

            tracks, _ = run_det_track(mp4, cfg, detector=FakeDet(), recognizer=FakeRec())
            texts = [t.jp_text for t in tracks if t.kind == "dialogue"]
            self.assertIn("短い", texts)
            self.assertIn("長い字幕", texts)

    def test_same_row_sequential_overlap_clipped_and_never_stacked(self):
        cfg = load_profile("flag_chan_vertical")
        meta = VideoMeta("x.mp4", 1080, 1920, 24.0, 1000, 20000)
        t1 = Track("t1", "dialogue", 16000, 16667, (0.20, 0.66, 0.80, 0.75), jp_text="前句")
        t2 = Track("t2", "dialogue", 16542, 17333, (0.18, 0.66, 0.82, 0.75), jp_text="后句")
        snap_hard_cut_boundaries([t1, t2], snap_tol_ms=85)
        self.assertEqual(t1.end_ms, 16542)
        layout_tracks([t1, t2], meta, cfg)
        self.assertEqual(t1.placement, "above_jp")
        self.assertEqual(t2.placement, "above_jp")
        self.assertEqual(t1.pos_y, t2.pos_y)

    def test_row_anchor_quantization_eliminates_jitter_while_following_distinct_rows(self):
        cfg = load_profile("flag_chan_vertical")
        meta = VideoMeta("x.mp4", 1080, 1920, 24.0, 1000, 20000)
        main_lines = [
            Track("m1", "dialogue", 0, 800, (0.20, 0.644, 0.80, 0.760), jp_text="あ"),
            Track("m2", "dialogue", 800, 1600, (0.20, 0.662, 0.80, 0.750), jp_text="い"),
            Track("m3", "dialogue", 1600, 2400, (0.20, 0.664, 0.80, 0.750), jp_text="う"),
            Track("m4", "dialogue", 2400, 3200, (0.20, 0.668, 0.80, 0.748), jp_text="え"),
        ]
        mid = Track("mid", "dialogue", 3200, 4000, (0.20, 0.460, 0.80, 0.544), jp_text="中")
        high = Track("hi", "dialogue", 4000, 4800, (0.25, 0.288, 0.75, 0.378), jp_text="高")
        layout_tracks(main_lines + [mid, high], meta, cfg)
        self.assertEqual(len({t.pos_y for t in main_lines}), 1)
        self.assertEqual(mid.placement, "above_jp")
        self.assertLess(mid.pos_y, main_lines[0].pos_y - 250)
        self.assertEqual(high.placement, "below_jp")

    def test_dedup_contained_tracks_preserves_sequential_lines(self):
        from autosub.timing.det_track import dedup_contained_tracks
        t_prev = Track("p1", "dialogue", 6417, 7167, (0.22, 0.66, 0.78, 0.75), jp_text="お前は後で", ocr_conf=0.99)
        t_next = Track("p2", "dialogue", 7042, 8375, (0.16, 0.66, 0.85, 0.75), jp_text="職員室に来い！", ocr_conf=0.96)
        t_main = Track("u1", "dialogue", 12080, 13210, (0.244, 0.684, 0.689, 0.750), jp_text="うわー……", ocr_conf=0.89)
        t_ghost = Track("u2", "dialogue", 12080, 13210, (0.257, 0.692, 0.351, 0.738), jp_text="T", ocr_conf=0.78)
        kept = dedup_contained_tracks([t_prev, t_next, t_main, t_ghost])
        texts = [t.jp_text for t in kept]
        self.assertIn("お前は後で", texts)
        self.assertIn("職員室に来い！", texts)
        self.assertNotIn("T", texts)

    def test_long_lived_upper_logo_never_cascades_sequential_dialogues(self):
        cfg = load_profile("parako_vertical_jackblock")
        meta = VideoMeta("x.mp4", 1080, 1920, 24.0, 1000, 95000)
        t_logo = Track("t_logo", "dialogue", 85042, 90333, (0.25, 0.428, 0.75, 0.524), jp_text="JPR東海")
        seq = [
            Track("s1", "dialogue", 85250, 85833, (0.20, 0.625, 0.80, 0.687), jp_text="行一"),
            Track("s2", "dialogue", 85833, 86833, (0.20, 0.627, 0.80, 0.687), jp_text="行二"),
            Track("s3", "dialogue", 86833, 88208, (0.20, 0.625, 0.80, 0.687), jp_text="行三"),
            Track("s4", "dialogue", 88208, 90000, (0.20, 0.632, 0.80, 0.688), jp_text="行四"),
        ]
        layout_tracks([t_logo] + seq, meta, cfg)
        self.assertEqual(t_logo.placement, "below_jp")
        self.assertTrue(all(t.placement == "above_jp" for t in seq))
        self.assertEqual(len({t.pos_y for t in seq}), 1)
        self.assertLess(t_logo.pos_y, seq[0].pos_y)

        # Simultaneous 3-speaker block must still stack cleanly top-to-bottom
        st1 = Track("st1", "dialogue", 1000, 2000, (0.25, 0.58, 0.75, 0.63), jp_text="一")
        st2 = Track("st2", "dialogue", 1000, 2000, (0.25, 0.65, 0.75, 0.70), jp_text="二")
        st3 = Track("st3", "dialogue", 1000, 2000, (0.25, 0.72, 0.75, 0.77), jp_text="三")
        layout_tracks([st1, st2, st3], meta, cfg)
        self.assertLess(st1.pos_y, st2.pos_y)
        self.assertLess(st2.pos_y, st3.pos_y)

    def test_giant_vertical_art_box_and_top_edge_note_rejected_even_with_halo(self):
        cfg = load_profile("parako_vertical_jackblock")
        bg = np.full((1920, 1080, 3), (75, 80, 85), dtype=np.uint8)

        def _make_halo_box(x1: int, y1: int, x2: int, y2: int) -> DetBox:
            cv2.rectangle(bg, (x1, y1), (x2, y2), (255, 255, 255), -1)
            ix1, iy1 = x1 + 12, y1 + 12
            ix2, iy2 = x2 - 12, y2 - 12
            if ix2 > ix1 and iy2 > iy1:
                cv2.rectangle(bg, (ix1, iy1), (ix2, iy2), (18, 18, 18), -1)
            cx1, cy1 = x1 + 24, y1 + 24
            cx2, cy2 = x2 - 24, y2 - 24
            if cx2 > cx1 and cy2 > cy1:
                cv2.rectangle(bg, (cx1, cy1), (cx2, cy2), (220, 180, 90), -1)
            return DetBox(float(x1), float(y1), float(x2), float(y2), score=0.95)

        b_huge = _make_halo_box(30, 500, 1050, 1441)   # hn=0.490
        b_tall = _make_halo_box(300, 600, 670, 974)    # hn=0.195
        b_prop = _make_halo_box(280, 800, 740, 1103)   # hn=0.158
        b_top_edge = _make_halo_box(380, 0, 720, 401)  # y1=0, hn=0.209
        b_top_tall = _make_halo_box(380, 38, 600, 224) # y1=38, hn=0.097
        b_ok = _make_halo_box(150, 1200, 930, 1440)    # hn=0.125, wn=0.722 (wide expressive dialogue)

        for bad in (b_huge, b_tall, b_prop, b_top_edge, b_top_tall):
            self.assertEqual(classify_box_kind(bad, bg, cfg, [bad], sec=20.0), "decor")
        self.assertEqual(classify_box_kind(b_ok, bg, cfg, [b_ok], sec=20.0), "dialogue")

    def test_stray_single_ascii_letter_ghost_filter(self):
        from autosub.timing.det_track import _is_stray_single_ascii_ghost
        peer_a = Track("p1", "dialogue", 5125, 5958, (0.20, 0.65, 0.80, 0.74), jp_text="わ、わかった", ocr_conf=0.98)
        peer_b = Track("p2", "dialogue", 24625, 25333, (0.20, 0.65, 0.80, 0.74), jp_text="塗りに来たんだ!", ocr_conf=0.97)
        peer_c = Track("p3", "dialogue", 12000, 13200, (0.20, 0.65, 0.80, 0.74), jp_text="うわー……", ocr_conf=0.95)
        peers = [peer_a, peer_b, peer_c]

        g_n = Track("gn", "dialogue", 5208, 5667, (0.30, 0.65, 0.42, 0.72), jp_text="N", ocr_conf=0.74)
        g_m = Track("gm", "dialogue", 24875, 25167, (0.30, 0.60, 0.56, 0.73), jp_text="m", ocr_conf=0.97)
        g_t = Track("gt", "dialogue", 12100, 12800, (0.30, 0.65, 0.40, 0.72), jp_text="T", ocr_conf=0.95)
        self.assertTrue(_is_stray_single_ascii_ghost(g_n, peers))
        self.assertTrue(_is_stray_single_ascii_ghost(g_m, peers))
        self.assertTrue(_is_stray_single_ascii_ghost(g_t, peers))

        keep_num = Track("kn", "dialogue", 5200, 5500, (0.30, 0.65, 0.40, 0.72), jp_text="1", ocr_conf=0.96)
        keep_ok = Track("ko", "dialogue", 5200, 5500, (0.30, 0.65, 0.45, 0.72), jp_text="OK", ocr_conf=0.96)
        keep_jp = Track("kj", "dialogue", 5200, 5500, (0.30, 0.65, 0.40, 0.72), jp_text="あ", ocr_conf=0.96)
        keep_solo = Track("ks", "dialogue", 40000, 40800, (0.30, 0.65, 0.42, 0.72), jp_text="A", ocr_conf=0.96)
        for tr in (keep_num, keep_ok, keep_jp, keep_solo):
            self.assertFalse(_is_stray_single_ascii_ghost(tr, peers))

    def test_centered_top_row_vertical_dialogue_rescued_across_010_to_026(self):
        fc = load_profile("flag_chan_vertical")
        pk = load_profile("parako_vertical_jackblock")
        bg = np.full((1920, 1080, 3), (85, 95, 105), dtype=np.uint8)

        def _make_box(x1: int, y1: int, x2: int, y2: int) -> DetBox:
            cv2.rectangle(bg, (x1, y1), (x2, y2), (255, 255, 255), -1)
            cv2.rectangle(bg, (x1 + 10, y1 + 10), (x2 - 10, y2 - 10), (18, 18, 18), -1)
            cv2.rectangle(bg, (x1 + 22, y1 + 22), (x2 - 22, y2 - 22), (170, 210, 250), -1)
            return DetBox(float(x1), float(y1), float(x2), float(y2), score=0.95)

        b_line1 = _make_box(389, 175, 691, 319)  # yc=0.129, y1=0.091, wn=0.28, hn=0.075
        b_line2 = _make_box(189, 277, 891, 446)  # yc=0.188, wn=0.65, hn=0.088
        for sec in (1.0, 15.0):
            self.assertEqual(classify_box_kind(b_line1, bg, fc, [b_line1], sec=sec), "dialogue")
            self.assertEqual(classify_box_kind(b_line2, bg, fc, [b_line2], sec=sec), "dialogue")

        # Parako top-left note, top-edge tall blob, and opening title remain untouched
        b_note = _make_box(97, 100, 335, 168)    # yc=0.070, xc=0.20, wn=0.22, hn=0.035
        b_edge = _make_box(300, 38, 600, 224)    # y1=0.020, hn=0.097
        b_open = _make_box(200, 260, 880, 420)   # opening top title on Parako at sec=1.0
        self.assertEqual(classify_box_kind(b_note, bg, pk, [b_note], sec=12.0), "note")
        self.assertEqual(classify_box_kind(b_edge, bg, pk, [b_edge], sec=12.0), "decor")
        self.assertEqual(classify_box_kind(b_open, bg, pk, [b_open], sec=1.0), "title")

    def test_dark_outline_halo_rescues_thick_stroke_thin_white_and_blocks_white_shirt(self):
        from autosub.timing.track_classifier import has_subtitle_halo
        # Thick black stroke (~33%) + thin white halo (~6.8%) + pink fill
        crop_thick = np.full((100, 200, 3), (180, 110, 240), dtype=np.uint8)
        crop_thick[:33, :, :] = (12, 12, 12)          # 33% black stroke
        crop_thick[33:40, :, :] = (250, 250, 250)     # 7% white halo
        b = DetBox(0, 0, 200, 100, score=0.95)
        self.assertTrue(has_subtitle_halo(crop_thick, b, require_white_halo=True, require_dark_outline=True))

        # White T-shirt text (~85% pure white + ~11% black letters)
        crop_shirt = np.full((100, 200, 3), (250, 250, 250), dtype=np.uint8)
        crop_shirt[40:51, :, :] = (20, 20, 20)        # 11% black
        self.assertFalse(has_subtitle_halo(crop_shirt, b, require_white_halo=True, require_dark_outline=True))

    def test_overhead_numeric_prop_dropped_while_main_row_numbers_preserved(self):
        from autosub.timing.det_track import _is_overhead_numeric_prop
        pk = load_profile("parako_vertical_jackblock")
        fc = load_profile("flag_chan_vertical")
        p_forehead = Track("f1", "dialogue", 5920, 6670, (0.35, 0.18, 0.65, 0.26), jp_text="666")
        p_timer = Track("f2", "dialogue", 14040, 18710, (0.30, 0.19, 0.70, 0.29), jp_text="6\\N000.00.304")
        main_num = Track("m1", "dialogue", 32920, 35330, (0.35, 0.64, 0.65, 0.72), jp_text="666")
        main_one = Track("m2", "dialogue", 33710, 35330, (0.40, 0.62, 0.60, 0.68), jp_text="1")
        top_dlg = Track("t1", "dialogue", 3420, 4170, (0.30, 0.15, 0.70, 0.23), jp_text="なんで!?")
        self.assertTrue(_is_overhead_numeric_prop(p_forehead, pk))
        self.assertTrue(_is_overhead_numeric_prop(p_timer, pk))
        self.assertFalse(_is_overhead_numeric_prop(main_num, pk))
        self.assertFalse(_is_overhead_numeric_prop(main_one, pk))
        self.assertFalse(_is_overhead_numeric_prop(top_dlg, fc))

    def test_white_fill_dark_outline_core_extracted_as_pure_white(self):
        # Pure-white fill enclosed by thick black outline over colorful blurred background
        crop = _make_outlined_glyph_crop(
            fill_rgb=(252, 252, 252),
            inner_rgb=(18, 18, 18),
            outer_rgb=(245, 245, 245),
            bg_rgb=(140, 60, 75),
            size=(90, 260),
        )
        res = extract_subtitle_color(crop, DetBox(0, 0, 260, 90), [])
        self.assertEqual(res.hex_rgb, "#FFFFFF")
        self.assertEqual(res.mode, "uncolored")
        self.assertEqual(res.matched_style, "原文同色#正文#1")

    def test_contiguous_multiline_merge_handles_negative_overlap_and_no_skip(self):
        # 3-line same-speaker block with -0.025 negative overlap between adjacent lines
        l1 = Track("l1", "dialogue", 1000, 2500, (0.20, 0.550, 0.80, 0.650), speaker_style="男主蓝#正文#1", color_hex="#3BA3F4", jp_text="次は")
        l2 = Track("l2", "dialogue", 1000, 2500, (0.20, 0.625, 0.80, 0.725), speaker_style="男主蓝#正文#1", color_hex="#3BA3F4", jp_text="上手くやって")
        l3 = Track("l3", "dialogue", 1000, 2500, (0.20, 0.700, 0.80, 0.800), speaker_style="男主蓝#正文#1", color_hex="#3BA3F4", jp_text="みせるぞ!")
        merged = merge_multiline_tracks([l1, l3, l2])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].jp_text, "次は\\N上手くやって\\Nみせるぞ!")

        # Pure-white dark-outlined staggered card merges cleanly
        w1 = Track("w1", "dialogue", 55000, 56170, (0.20, 0.36, 0.80, 0.45), speaker_style="原文同色#正文#1", color_hex="#FFFFFF", color_mode="uncolored", jp_text="イギリスで")
        w2 = Track("w2", "dialogue", 55220, 56170, (0.20, 0.43, 0.80, 0.52), speaker_style="原文同色#正文#1", color_hex="#FFFFFF", color_mode="uncolored", jp_text="侮辱の意味")
        wm = merge_multiline_tracks([w1, w2])
        self.assertEqual(len(wm), 1)
        self.assertEqual(wm[0].jp_text, "イギリスで\\N侮辱の意味")

        # 3-speaker different-color stack MUST NOT merge
        s1 = Track("s1", "dialogue", 32920, 35330, (0.40, 0.62, 0.60, 0.67), speaker_style="洋红", color_hex="#F169DC", jp_text="1")
        s2 = Track("s2", "dialogue", 32920, 35330, (0.35, 0.65, 0.65, 0.71), speaker_style="紫", color_hex="#BF3AF4", jp_text="666")
        s3 = Track("s3", "dialogue", 32920, 35330, (0.30, 0.69, 0.70, 0.75), speaker_style="青", color_hex="#16DBC6", jp_text="1億…とか？")
        self.assertEqual(len(merge_multiline_tracks([s1, s2, s3])), 3)

    def test_post_translation_multiline_layout_no_collision_and_baseline_anchor(self):
        cfg = load_profile("flag_chan_vertical")
        meta = VideoMeta("x.mp4", 1080, 1920, 24.0, 1000, 60000)
        line_step = int(round(cfg.style_main.font_size * 1.18))
        t_a = Track("a", "dialogue", 1000, 3000, (0.20, 0.56, 0.80, 0.64), jp_text="小指？", cn_text="小指？")
        t_b = Track("b", "dialogue", 1000, 3000, (0.20, 0.66, 0.80, 0.74), jp_text="あ、恋人のこと？", cn_text="啊\\N是指恋人吗")
        layout_tracks([t_a, t_b], meta, cfg)
        a_bot = t_a.pos_y + (2 * line_step if t_a.placement == "below_jp" else 0)
        a_top = t_a.pos_y if t_a.placement == "below_jp" else t_a.pos_y - line_step
        b_top = t_b.pos_y if t_b.placement == "below_jp" else t_b.pos_y - 2 * line_step
        self.assertLessEqual(a_bot, b_top)
        self.assertLess(a_top, a_bot)

        # Single-line tracks on same baseline with varying top glyph height (! vs normal) share ONE pos_y
        b1 = Track("b1", "dialogue", 30000, 31000, (0.20, 0.660, 0.80, 0.740), jp_text="あ")
        b2 = Track("b2", "dialogue", 31000, 32000, (0.20, 0.615, 0.80, 0.742), jp_text="い!")
        b3 = Track("b3", "dialogue", 32000, 33000, (0.20, 0.658, 0.80, 0.739), jp_text="う")
        layout_tracks([b1, b2, b3], meta, cfg)
        self.assertEqual(len({t.pos_y for t in (b1, b2, b3)}), 1)

    def test_prompt_pack_no_slash_polish_and_split_half_retry(self):
        import json, httpx
        from autosub.translate.api_translator import _polish_cn_text, translate_tracks
        from autosub.translate.prompt_pack import export_web_prompt_pack

        cfg = load_profile("flag_chan_vertical")
        tr_ml = Track("t_0001", "dialogue", 0, 1000, (0.2, 0.6, 0.8, 0.7), jp_text="一行目\\N二行目")
        prompt = export_web_prompt_pack([tr_ml], cfg)
        self.assertNotIn(" / ", prompt.split("待翻译字幕 JSON：")[1])
        self.assertEqual(_polish_cn_text("展示手掌是 / 侮辱的意思", "dialogue"), "展示手掌是\\N侮辱的意思")
        self.assertEqual(_polish_cn_text("来\\N茄子", "dialogue"), "来茄子")

        # Full 12-line batch fails once -> split-half retry recovers all 12!
        calls = []
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1beta/models":
                return httpx.Response(200, json={"models": [
                    {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                ]})
            body = json.loads(request.content.decode())
            ptxt = body["contents"][0]["parts"][0]["text"]
            arr_in = json.loads(ptxt.split("```json\n")[-1].split("\n```")[0])
            calls.append(len(arr_in))
            if len(arr_in) == 12:
                return httpx.Response(503, json={"error": {"message": "overloaded"}})
            out = [{"id": it["id"], "cn": f"译_{it['id']}", "note": ""} for it in arr_in]
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(out, ensure_ascii=False)}]}}]})

        batch12 = [Track(f"t_{k:04d}", "dialogue", k * 500, (k + 1) * 500, (0.2, 0.6, 0.8, 0.7), jp_text=f"句{k}") for k in range(1, 13)]
        with httpx.Client(transport=httpx.MockTransport(handler)) as cli:
            _, tel = translate_tracks(batch12, cfg, provider="gemini_free", api_key="AIzaMock8LVA", required_key_suffix="8LVA", http_client=cli)
        self.assertEqual(calls, [12, 6, 6])
        self.assertEqual(tel["matched"], 12)
        self.assertEqual(tel["missing_ids"], [])

    def test_anti_shake_shift_sim_merges_shaken_text_and_splits_different_lines(self):
        from autosub.core.color import ColorResult
        from autosub.timing.det_track import _ActiveTrack, _halo_shift_sim, _same_track_match
        cfg = load_profile("flag_chan_vertical")
        # Construct crisp asymmetric 48x16 binary halo silhouette for sentence A vs distinct sentence B
        a_halo = np.zeros((16, 48), dtype=np.uint8)
        a_halo[3:13, 4:10] = 255
        a_halo[3:13, 14:18] = 255
        a_halo[6:10, 22:34] = 255
        a_halo[2:14, 38:42] = 255

        # Shaken copy of A shifted right by 3px and down by 1px
        a_shaken = np.zeros((16, 48), dtype=np.uint8)
        a_shaken[4:14, 7:13] = 255
        a_shaken[4:14, 17:21] = 255
        a_shaken[7:11, 25:37] = 255
        a_shaken[3:15, 41:45] = 255

        # Distinct sentence B with different stroke structure
        b_halo = np.zeros((16, 48), dtype=np.uint8)
        b_halo[2:6, 4:24] = 255
        b_halo[10:14, 10:30] = 255
        b_halo[2:14, 34:38] = 255
        b_halo[6:12, 42:46] = 255

        # Flat template guard returns 0.0
        self.assertEqual(_halo_shift_sim(np.zeros((16, 48), dtype=np.uint8), a_halo), 0.0)
        self.assertGreaterEqual(_halo_shift_sim(a_halo, a_shaken, max_shift=4), 0.85)
        self.assertLess(_halo_shift_sim(a_halo, b_halo, max_shift=4), 0.50)

        col_blue = ColorResult("#3BA3F4", hex_to_rgb("#3BA3F4"), "core_fill", "男主蓝#正文#1", 0.0, 206.0, 1.0)
        t_gray_a = np.full((16, 48), 90, dtype=np.uint8)
        t_gray_b = np.full((16, 48), 160, dtype=np.uint8)
        at = _ActiveTrack(
            track_id="t1", kind="dialogue", start_ms=1000, last_ms=1200, start_fidx=24, last_fidx=29,
            last_norm_box=(0.25, 0.61, 0.75, 0.72), last_thumb=t_gray_a, last_halo=a_halo,
            color=col_blue, color_votes=[col_blue], obs_count=3,
        )
        # Shaken same text merges even when bbox drifts slightly and raw gray diff is large
        self.assertTrue(_same_track_match(at, (0.28, 0.62, 0.78, 0.73), "dialogue", t_gray_b, a_shaken, col_blue, cfg))
        # Distinct same-color same-width text MUST split
        self.assertFalse(_same_track_match(at, (0.25, 0.61, 0.75, 0.72), "dialogue", t_gray_b, b_halo, col_blue, cfg))

        # Zoom-in onset match on uncolored white card (obs_count <= 2)
        col_w = ColorResult("#FFFFFF", (255, 255, 255), "uncolored", "原文同色#正文#1", 0.0, 0.0, 1.0)
        at_zoom = _ActiveTrack(
            track_id="tz", kind="dialogue", start_ms=66500, last_ms=66500, start_fidx=1596, last_fidx=1596,
            last_norm_box=(0.30, 0.42, 0.70, 0.50), last_thumb=t_gray_a, last_halo=a_halo,
            color=col_w, color_votes=[col_w], obs_count=1,
        )
        self.assertTrue(_same_track_match(at_zoom, (0.22, 0.40, 0.78, 0.52), "dialogue", t_gray_b, a_shaken, col_w, cfg))

    def test_steady_midlife_best_crop_skips_partial_edge_frames(self):
        from autosub.core.color import ColorResult
        from autosub.timing.det_track import _ActiveTrack, _select_steady_best_crop
        col = ColorResult("#FFFFFF", (255, 255, 255), "uncolored", "原文同色#正文#1", 0.0, 0.0, 1.0)
        dummy_t = np.zeros((16, 48), dtype=np.uint8)
        c_edge_start = np.full((30, 80, 3), 10, dtype=np.uint8)
        c_mid_small = np.full((30, 60, 3), 20, dtype=np.uint8)
        c_mid_best = np.full((40, 160, 3), 30, dtype=np.uint8)
        c_mid_ok = np.full((40, 150, 3), 40, dtype=np.uint8)
        c_edge_end = np.full((40, 160, 3), 50, dtype=np.uint8)
        at = _ActiveTrack(
            track_id="ts", kind="dialogue", start_ms=0, last_ms=1000, start_fidx=0, last_fidx=24,
            last_norm_box=(0.2, 0.6, 0.8, 0.7), last_thumb=dummy_t, last_halo=dummy_t,
            color=col, best_sharpness=999.0, best_frame_idx=0, best_crop=c_edge_start,
            obs_crops=[
                (0, 999.0, 6400.0, c_edge_start),   # ultra-sharp fade-in edge -> skipped
                (6, 500.0, 1800.0, c_mid_small),    # tiny mid-life box -> penalized by area/med_area
                (12, 420.0, 6400.0, c_mid_best),    # steady full-area sharp frame -> WINNER
                (18, 300.0, 6000.0, c_mid_ok),
                (24, 950.0, 6400.0, c_edge_end),    # ultra-sharp fade-out edge -> skipped
            ],
        )
        _select_steady_best_crop(at)
        self.assertEqual(at.best_frame_idx, 12)
        self.assertEqual(int(at.best_crop[0, 0, 0]), 30)

    def test_consolidate_shaking_fragments_absorbs_glitch_and_keeps_short_speaker(self):
        from autosub.timing.det_track import consolidate_shaking_fragments
        frag = Track("f1", "dialogue", 126375, 126542, (0.26, 0.61, 0.74, 0.72), color_hex="#3BA3F4", jp_text="才欠一！", ocr_conf=0.74, obs_count=2)
        host = Track("h1", "dialogue", 126542, 127333, (0.26, 0.61, 0.75, 0.72), color_hex="#3BA3F4", jp_text="オーケー！", ocr_conf=0.82, obs_count=5)
        diff_spk = Track("d1", "dialogue", 127333, 127540, (0.30, 0.61, 0.70, 0.72), color_hex="#F8FF42", jp_text="おい!", ocr_conf=0.78, obs_count=2)
        high_conf_short = Track("hc", "dialogue", 126180, 126375, (0.30, 0.61, 0.70, 0.72), color_hex="#3BA3F4", jp_text="あっ!", ocr_conf=0.95, obs_count=2)

        out, absorbed = consolidate_shaking_fragments([high_conf_short, frag, host, diff_spk])
        self.assertEqual(absorbed, 1)
        texts = [t.jp_text for t in out]
        self.assertNotIn("才欠一！", texts)
        self.assertIn("オーケー！", texts)
        self.assertIn("おい!", texts)
        self.assertIn("あっ!", texts)
        merged_host = next(t for t in out if t.jp_text == "オーケー！")
        self.assertEqual((merged_host.start_ms, merged_host.end_ms), (126375, 127333))
        self.assertEqual(merged_host.obs_count, 7)

    def test_video_style_fingerprint_dual_peaks_and_8_feature_soft_scorer(self):
        from autosub.timing.track_classifier import (
            build_video_style_fingerprint,
            filter_tracks_by_fingerprint,
        )
        cfg = load_profile("flag_chan_vertical")
        tracks = [
            # 6 bottom-zone centered dialogues (y≈0.69)
            Track(f"b{i}", "dialogue", i * 1000, i * 1000 + 900, (0.20, 0.65, 0.80, 0.73), jp_text=f"下{i}", ocr_conf=0.95)
            for i in range(6)
        ] + [
            # 2 upper-zone centered dialogues (y≈0.19) -> second peak!
            Track("u0", "dialogue", 6000, 7000, (0.22, 0.15, 0.78, 0.23), jp_text="上0", ocr_conf=0.94),
            Track("u1", "dialogue", 7000, 8000, (0.22, 0.15, 0.78, 0.23), jp_text="上1", ocr_conf=0.94),
            # 1 true centered line right at a peak with relay neighbor
            Track("ok_mid", "dialogue", 8000, 9000, (0.20, 0.40, 0.80, 0.48), jp_text="中真", ocr_conf=0.93),
            # 1 off-center occluded debris like 93.04s 食味 (xc=0.820, isolated)
            Track("debris", "dialogue", 2250, 3650, (0.72, 0.40, 0.92, 0.48), jp_text="食味", ocr_conf=0.74),
        ]
        fp = build_video_style_fingerprint(tracks)
        self.assertTrue(fp.is_centered_style)
        self.assertGreaterEqual(len(fp.y_peaks), 2)
        self.assertTrue(any(abs(p - 0.69) < 0.04 for p in fp.y_peaks))
        self.assertTrue(any(abs(p - 0.19) < 0.04 for p in fp.y_peaks))

        kept, dropped = filter_tracks_by_fingerprint(tracks, cfg, halo_scores={"debris": 0.94})
        ids = {t.id for t in kept}
        self.assertEqual(dropped, 1)
        self.assertNotIn("debris", ids)
        self.assertIn("ok_mid", ids)
        self.assertIn("u0", ids)
        self.assertIn("b0", ids)

    def test_bipartite_active_track_matching_prevents_adjacent_row_stealing(self):
        from autosub.core.color import ColorResult
        from autosub.timing.det_track import _ActiveTrack, _pair_match_score, _same_track_match
        cfg = load_profile("flag_chan_vertical")
        col_w = ColorResult("#FFFFFF", (255, 255, 255), "uncolored", "原文同色#正文#1", 0.0, 0.0, 1.0)
        t_gray = np.full((16, 48), 100, dtype=np.uint8)

        # Two crisp different white-card patterns sharing >82% white background (hiou >= 0.78, ncc < 0.50)
        card_a = np.full((16, 48), 255, dtype=np.uint8)
        card_a[5:11, 4:10] = 0
        card_a[5:11, 14:20] = 0
        card_b = np.full((16, 48), 255, dtype=np.uint8)
        card_b[5:11, 28:34] = 0
        card_b[5:11, 38:44] = 0

        at_top = _ActiveTrack(
            track_id="top", kind="dialogue", start_ms=0, last_ms=200, start_fidx=0, last_fidx=5,
            last_norm_box=(0.25, 0.610, 0.75, 0.720), last_thumb=t_gray, last_halo=card_a, color=col_w,
        )
        at_bot = _ActiveTrack(
            track_id="bot", kind="dialogue", start_ms=0, last_ms=200, start_fidx=0, last_fidx=5,
            last_norm_box=(0.25, 0.670, 0.75, 0.780), last_thumb=t_gray, last_halo=card_b, color=col_w,
        )
        # Same bbox with changed white-card text MUST split (guarded by NCC)
        self.assertFalse(_same_track_match(at_top, (0.25, 0.610, 0.75, 0.720), "dialogue", t_gray, card_b, col_w, cfg))
        # Bipartite score strictly prefers each track's own vertical row
        s_top_top = _pair_match_score(at_top, (0.25, 0.612, 0.75, 0.722), card_a)
        s_bot_top = _pair_match_score(at_bot, (0.25, 0.612, 0.75, 0.722), card_a)
        self.assertGreater(s_top_top, s_bot_top)

    def test_post_clique_pairwise_deoverlap_eliminates_staggered_collision(self):
        cfg = load_profile("flag_chan_vertical")
        meta = VideoMeta("x.mp4", 1080, 1920, 24.0, 1000, 140000)
        line_step = int(round(cfg.style_main.font_size * 1.18))
        # Reproduce staggered overlap t_0108/t_0109/t_0110 (pd5id 126.4-127.2s)
        t_a = Track("t_a", "dialogue", 126375, 127042, (0.259, 0.606, 0.756, 0.727), jp_text="才一年一！", cn_text="OK")
        t_b = Track("t_b", "dialogue", 126375, 127208, (0.259, 0.669, 0.745, 0.783), jp_text="茅ヶ！", cn_text="OK")
        t_c = Track("t_c", "dialogue", 127042, 127208, (0.263, 0.609, 0.746, 0.722), jp_text="オケ一！", cn_text="OK")
        layout_tracks([t_a, t_b, t_c], meta, cfg)
        b0, b1 = (t_b.pos_y, t_b.pos_y + line_step) if t_b.placement == "below_jp" else (t_b.pos_y - line_step, t_b.pos_y)
        c0, c1 = (t_c.pos_y, t_c.pos_y + line_step) if t_c.placement == "below_jp" else (t_c.pos_y - line_step, t_c.pos_y)
        self.assertLessEqual(min(b1, c1) - max(b0, c0), 4)

        # Concurrent quiz title + note rendered bands must never overlap
        tit = Track("tit", "title", 0, 2833, (0.224, 0.094, 0.788, 0.204), jp_text="○○と○○が\\N入っている料理", cn_text="包含XX和XX\\N的料理")
        nt = Track("nt", "note", 2708, 3667, (0.226, 0.195, 0.783, 0.245), jp_text="入っている料理", cn_text="包含的料理")
        layout_tracks([tit, nt], meta, cfg)
        t0, t1 = tit.pos_y, tit.pos_y + 2 * line_step
        n0, n1 = nt.pos_y, nt.pos_y + line_step
        self.assertLessEqual(min(t1, n1) - max(t0, n0), 4)

    def test_blind_round2_ui_op_landolt_and_tiny_digit_filters(self):
        from autosub.timing.det_track import _is_landolt_ring_prop, _is_tiny_concurrent_digit_glitch
        self.assertTrue(_is_landolt_ring_prop("COOC"))
        self.assertTrue(_is_landolt_ring_prop("OCCO"))
        self.assertFalse(_is_landolt_ring_prop("1000"))
        self.assertFalse(_is_landolt_ring_prop("OK"))

        peer = Track("p", "dialogue", 5250, 5750, (0.27, 0.668, 0.732, 0.753), jp_text="これいくら？")
        tiny_1 = Track("d1", "dialogue", 5250, 5375, (0.543, 0.773, 0.619, 0.812), jp_text="1")
        real_1 = Track("r1", "dialogue", 32920, 35330, (0.40, 0.62, 0.60, 0.68), jp_text="1")
        self.assertTrue(_is_tiny_concurrent_digit_glitch(tiny_1, [peer, tiny_1]))
        self.assertFalse(_is_tiny_concurrent_digit_glitch(real_1, [peer, real_1]))

    def test_secondary_rec_adoption_guard_rescues_katakana_and_blocks_truncation(self):
        from autosub.timing.det_track import _should_accept_secondary_ocr
        self.assertTrue(_should_accept_secondary_ocr("(7700)", 0.79, "(フフ…)", 0.88))
        self.assertTrue(_should_accept_secondary_ocr("トのの人!", 0.81, "トルコの人!", 0.97))
        self.assertTrue(_should_accept_secondary_ocr("TEUPT", 0.70, "イタリア", 0.68))
        # Must block symbol-dropping truncation even at 1.00 confidence!
        self.assertFalse(_should_accept_secondary_ocr("○○と○○が", 0.76, "とが", 1.00))
        self.assertFalse(_should_accept_secondary_ocr("おはよう", 0.80, "おはい", 0.81))

    def test_p3_suspect_latin_secondary_rescue_and_trailing_infinity_norm(self):
        from autosub.timing.det_track import (
            _is_suspect_latin_ocr,
            _normalize_ocr_trailing_infinity,
            _should_accept_secondary_ocr,
        )
        self.assertTrue(_is_suspect_latin_ocr("TEUPT"))
        self.assertTrue(_is_suspect_latin_ocr("TOUPT"))
        self.assertTrue(_is_suspect_latin_ocr("『TUJ"))
        self.assertFalse(_is_suspect_latin_ocr("OK"))
        self.assertFalse(_is_suspect_latin_ocr("GAME OVER"))
        self.assertFalse(_is_suspect_latin_ocr("イタリアで"))

        self.assertTrue(_should_accept_secondary_ocr("TOUPT", 0.85, "イタリアで", 0.64))
        self.assertTrue(_should_accept_secondary_ocr("『TUJ", 0.84, "「トイレ』", 0.70))
        self.assertFalse(_should_accept_secondary_ocr("パグラデで", 0.54, "心ラ光", 0.61))

        self.assertEqual(_normalize_ocr_trailing_infinity("これで今回も∞"), "これで今回も…")
        self.assertEqual(_normalize_ocr_trailing_infinity("Lv.∞"), "Lv.∞")

    def test_p3_layout_centered_top_note_side_cards_and_mixed_kind_deoverlap(self):
        cfg = load_profile("parako_vertical_jackblock")
        meta = VideoMeta("x.mp4", 1080, 1920, 24.0, 1000, 20000)
        line_step = int(round(cfg.style_main.font_size * 1.18))
        tit = Track("t_0001", "title", 0, 2833, (0.224, 0.094, 0.788, 0.204), jp_text="○○と○○が\\N入っている料理", cn_text="猜猜有什么\\N的料理")
        dlg_top = Track("t_0007", "dialogue", 2708, 19250, (0.226, 0.094, 0.788, 0.153), jp_text="○○と○○が", cn_text="含有○○和○○")
        note_mid = Track("t_0023", "note", 12875, 19250, (0.248, 0.151, 0.789, 0.202), jp_text="入っている動物", cn_text="的动物")
        card_l = Track("t_0018", "card", 9708, 13000, (0.135, 0.651, 0.392, 0.797), jp_text="白", cn_text="白")
        card_r = Track("t_0021", "card", 10875, 11667, (0.617, 0.650, 0.882, 0.801), jp_text="白", cn_text="白")
        layout_tracks([tit, dlg_top, note_mid, card_l, card_r], meta, cfg)

        # Centered wide top note stays centered (alignment=8), not left-aligned (7)!
        self.assertEqual(note_mid.alignment, 8)
        self.assertEqual(note_mid.pos_x, 540)
        # Side-by-side cards stay over their own left/right columns
        self.assertLess(card_l.pos_x, 400)
        self.assertGreater(card_r.pos_x, 700)
        # Top header overlaps eliminated
        def _band(tr):
            h = max(1, (tr.cn_text or tr.jp_text).count("\\N") + 1) * line_step
            top_anc = tr.placement in ("below_jp", "below_banner", "top_avoid") or tr.alignment in (7, 8, 9)
            return (tr.pos_y, tr.pos_y + h) if top_anc else (tr.pos_y - h, tr.pos_y)
        for a, b in ((tit, dlg_top), (dlg_top, note_mid)):
            a0, a1 = _band(a)
            b0, b1 = _band(b)
            self.assertLessEqual(min(a1, b1) - max(a0, b0), 4)

    def test_p3_prompt_pack_preserves_placeholder_and_tone_rule(self):
        from autosub.translate.prompt_pack import export_web_prompt_pack
        cfg = load_profile("flag_chan_vertical")
        prompt = export_web_prompt_pack([Track("t_0001", "dialogue", 0, 1000, (0.2, 0.6, 0.8, 0.7), jp_text="○○と○○が")], cfg)
        self.assertIn("占位符数量", prompt)
        self.assertIn("反问、转折、感叹语气", prompt)

    def test_runtime_paths_resolve_models_and_binaries_without_hardcoding(self):
        from autosub.config.schema import TimingConfig
        from autosub.runtime_paths import get_app_root, resolve_binary
        tc = TimingConfig()
        self.assertNotIn("_p0b_v6_sandbox", tc.det_model)
        self.assertNotIn("_p0b_v6_sandbox", tc.rec_model)
        self.assertTrue(tc.det_model.endswith("PP-OCRv6_det_small.onnx"))
        self.assertTrue(tc.rec_dict.endswith("ppocrv6_dict.txt"))
        self.assertTrue(
            tc.rec_model.endswith("PP-OCRv6_rec_medium.onnx")
            or tc.rec_model.endswith("PP-OCRv6_rec_small.onnx")
        )
        if (get_app_root() / "models" / "ppocrv6").is_dir():
            self.assertTrue(Path(tc.det_model).exists())
            self.assertTrue(Path(tc.rec_model).exists())
            self.assertTrue(Path(tc.rec_dict).exists())
        ffp = resolve_binary("ffprobe")
        self.assertTrue(bool(ffp))

    def test_gpu_probe_graceful_cpu_fallback_and_hardware_presets(self):
        from autosub.timing.ocr_runtime import apply_hardware_preset
        base = load_profile("flag_chan_vertical")

        # Auto-GPU with CUDA available
        c_cuda, hw_cuda = apply_hardware_preset(
            base, use_gpu=None,
            probe_result={"gpu_available": True, "backend": "cuda", "provider": "CUDAExecutionProvider", "elapsed_ms": 120, "message": "ok"},
        )
        self.assertEqual(c_cuda.timing.device, "cuda")
        self.assertEqual(c_cuda.timing.det_limit_side_len, 960)
        self.assertEqual(c_cuda.timing.sample_fps, 5.0)
        self.assertFalse(c_cuda.timing.enable_keyframe_skip)
        self.assertFalse(hw_cuda["fallback_to_cpu"])
        self.assertEqual(hw_cuda["mode_label"], "GPU 加速")

        # Auto-GPU with DirectML available
        c_dml, hw_dml = apply_hardware_preset(
            base, use_gpu=True,
            probe_result={"gpu_available": True, "backend": "dml", "provider": "DmlExecutionProvider", "elapsed_ms": 180, "message": "ok"},
        )
        self.assertEqual(c_dml.timing.device, "dml")
        self.assertFalse(c_dml.timing.enable_keyframe_skip)
        self.assertEqual(hw_dml["provider"], "DmlExecutionProvider")

        # GPU unavailable -> graceful CPU fallback (zero exception)
        c_fb, hw_fb = apply_hardware_preset(
            base, use_gpu=True,
            probe_result={"gpu_available": False, "backend": "cpu", "provider": "CPUExecutionProvider", "elapsed_ms": 5, "message": "no gpu"},
        )
        self.assertEqual(c_fb.timing.device, "cpu")
        self.assertTrue(hw_fb["fallback_to_cpu"])
        self.assertEqual(c_fb.timing.det_limit_side_len, 640)
        self.assertEqual(c_fb.timing.sample_fps, 4.0)
        self.assertTrue(c_fb.timing.enable_keyframe_skip)
        self.assertLessEqual(c_fb.timing.keyframe_heartbeat, 1)
        self.assertIn("rec_small", Path(c_fb.timing.rec_model).name)

        # Explicit CPU fast vs CPU 高精度（较慢）
        c_cpu, hw_cpu = apply_hardware_preset(base, use_gpu=False, cpu_high_accuracy=False)
        self.assertEqual(hw_cpu["mode_label"], "纯 CPU 模式")
        self.assertEqual(c_cpu.timing.secondary_rec_conf, 0.0)
        self.assertTrue(c_cpu.timing.enable_keyframe_skip)
        self.assertLessEqual(c_cpu.timing.keyframe_heartbeat, 1)

        c_hq, hw_hq = apply_hardware_preset(base, use_gpu=False, cpu_high_accuracy=True)
        self.assertEqual(hw_hq["mode_label"], "CPU 高精度（较慢）")
        self.assertEqual(c_hq.timing.det_limit_side_len, 768)
        self.assertEqual(c_hq.timing.rec_recheck_conf, 0.85)
        self.assertTrue(c_hq.timing.enable_keyframe_skip)
        self.assertLessEqual(c_hq.timing.keyframe_heartbeat, 1)
        self.assertIn("rec_medium", Path(c_hq.timing.rec_model).name)

    def test_cli_probe_json_output_runs_cleanly(self):
        import io, json
        from contextlib import redirect_stdout
        from autosub.cli import main as cli_main
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["probe", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertIn("gpu_available", data)
        self.assertIn("backend", data)
        self.assertIn("profiles", data)
        self.assertIn("flag_chan", data["profiles"])
        self.assertIn("hunxue_wanshiwu", data["profiles"])
        self.assertIn("profile_items", data)

    def test_ui_server_serves_html_and_probe_api(self):
        import json, threading, urllib.request
        from autosub.ui_server import create_ui_server
        srv = create_ui_server("127.0.0.1", 0)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            html = opener.open(f"http://127.0.0.1:{port}/", timeout=5).read().decode("utf-8")
            self.assertIn("AutoSubtitle v2", html)
            self.assertIn("灰风字幕组", html)
            self.assertNotIn("本地打轴 · 原色取色 · 智能防撞字", html)
            self.assertNotIn("纯视觉本地打轴", html)
            self.assertIn("dropZone", html)
            self.assertIn("https://aistudio.google.com/apikey", html)
            self.assertIn("geminiKeyInput", html)
            self.assertLess(html.index("免费 Gemini"), html.index("免 Key 网页包"))
            self.assertIn("开启 GPU 加速", html)
            self.assertIn("不使用 GPU 加速", html)
            self.assertIn("CPU 高精度（较慢）", html)
            probe = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/probe", timeout=5).read().decode("utf-8"))
            self.assertIn("gpu_available", probe)
            self.assertIn("profiles", probe)
            self.assertIn("gemini_key", probe)
            self.assertIn("studio_url", probe["gemini_key"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_ui_open_in_browser_defaults_to_browser_tab_and_supports_app_flag(self):
        from unittest.mock import patch
        from autosub.cli import build_parser
        from autosub.ui_server import _open_in_browser

        url = "http://127.0.0.1:18765"
        with patch("autosub.ui_server.webbrowser.open_new_tab", return_value=True) as m_tab, \
             patch("autosub.ui_server._open_app_window") as m_app:
            _open_in_browser(url, app_window=False)
            m_tab.assert_called_once_with(url)
            m_app.assert_not_called()

        with patch("autosub.ui_server.webbrowser.open_new_tab", return_value=True) as m_tab, \
             patch("autosub.ui_server._open_app_window") as m_app:
            _open_in_browser(url, app_window=True)
            m_app.assert_called_once_with(url)
            m_tab.assert_not_called()

        parser = build_parser()
        default_args = parser.parse_args(["ui"])
        self.assertFalse(default_args.app)
        self.assertFalse(default_args.no_browser)
        app_args = parser.parse_args(["ui", "--app", "--no-browser"])
        self.assertTrue(app_args.app)
        self.assertTrue(app_args.no_browser)

    def test_ui_launch_reuses_running_server_on_same_port(self):
        import socket, threading
        from unittest.mock import patch
        from autosub.ui_server import _is_existing_ui_server, create_ui_server, launch_ui

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            closed_port = s.getsockname()[1]
        self.assertFalse(_is_existing_ui_server("127.0.0.1", closed_port, timeout=0.2))

        srv = create_ui_server("127.0.0.1", 0)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            self.assertTrue(_is_existing_ui_server("127.0.0.1", port, timeout=1.0))
            with patch("autosub.ui_server._open_in_browser") as m_open:
                rc = launch_ui("127.0.0.1", port, open_window=True, app_window=False)
                self.assertEqual(rc, 0)
                m_open.assert_called_once_with(f"http://127.0.0.1:{port}", app_window=False)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_portable_launchers_have_error_pause_and_ui_cmd(self):
        import tempfile
        from autosub.packaging.build_portable import _write_local_cuda_launchers, _write_portable_launchers

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            _write_portable_launchers(tmp)
            _write_local_cuda_launchers(tmp, tmp)
            for name in ("启动打轴机.bat", "本地Python_启动打轴机.bat"):
                content = (tmp / name).read_text(encoding="utf-8")
                self.assertIn("-m autosub ui", content)
                self.assertIn("if errorlevel 1", content)
                self.assertIn("pause", content)

    def test_open_source_hygiene_no_machine_paths_or_dotenv_in_clean_zip(self):
        import tempfile, zipfile
        from autosub.packaging.build_portable import _zip_dir

        autosub_root = Path(__file__).resolve().parents[2] / "autosub"
        banned = ("GPTSoVits312", "5070Ti", "神成惠", "8LVA")
        for py in autosub_root.rglob("*.py"):
            txt = py.read_text(encoding="utf-8")
            for tok in banned:
                self.assertNotIn(tok, txt, f"Found personal/machine token {tok!r} in {py}")

        with tempfile.TemporaryDirectory() as td:
            stage = Path(td) / "pkg"
            (stage / "autosub").mkdir(parents=True)
            (stage / "dropped_videos").mkdir(parents=True)
            (stage / "autosub" / "ok.py").write_text("x = 1\n", encoding="utf-8")
            (stage / ".env").write_text("GEMINI_API_KEY=SECRET\n", encoding="utf-8")
            (stage / ".env.local").write_text("GEMINI_API_KEY=LOCAL\n", encoding="utf-8")
            (stage / ".env.example").write_text("GEMINI_API_KEY=\n", encoding="utf-8")
            (stage / "dropped_videos" / "clip.mp4").write_bytes(b"mp4")

            clean_zip = Path(td) / "clean.zip"
            _zip_dir(stage, clean_zip)
            with zipfile.ZipFile(clean_zip, "r") as zf:
                names = set(zf.namelist())
            self.assertIn("pkg/autosub/ok.py", names)
            self.assertIn("pkg/.env.example", names)
            self.assertNotIn("pkg/.env", names)
            self.assertNotIn("pkg/.env.local", names)
            self.assertFalse(any("dropped_videos" in n for n in names))

    def test_ui_server_upload_dropped_video_and_rejects_bad_ext(self):
        import json, tempfile, threading, urllib.error, urllib.parse, urllib.request
        from unittest.mock import patch
        from autosub.ui_server import create_ui_server

        with tempfile.TemporaryDirectory() as td:
            tmp_root = Path(td)
            with patch("autosub.ui_server.get_app_root", return_value=tmp_root):
                srv = create_ui_server("127.0.0.1", 0)
                port = srv.server_address[1]
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                try:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/upload?filename=../sample_clip.mp4",
                        data=b"fake-mp4-payload",
                        method="POST",
                        headers={"Content-Type": "application/octet-stream"},
                    )
                    with opener.open(req, timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        body = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(body["filename"], "sample_clip.mp4")
                    saved = Path(body["path"])
                    self.assertEqual(saved.resolve(), (tmp_root / "dropped_videos" / "sample_clip.mp4").resolve())
                    self.assertEqual(saved.read_bytes(), b"fake-mp4-payload")
                    with opener.open(
                        f"http://127.0.0.1:{port}/api/media?path=" + urllib.parse.quote(str(saved)),
                        timeout=5,
                    ) as mresp:
                        self.assertEqual(mresp.read(), b"fake-mp4-payload")

                    bad_req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/upload?filename=bad.txt",
                        data=b"hello",
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        opener.open(bad_req, timeout=5)
                    self.assertEqual(ctx.exception.code, 400)
                finally:
                    srv.shutdown()
                    srv.server_close()

    def test_ui_server_gemini_key_save_fallback_and_masking(self):
        import json, os, tempfile, threading, urllib.request
        from unittest.mock import patch
        from autosub.ui_server import create_ui_server

        with tempfile.TemporaryDirectory() as td:
            tmp_root = Path(td)
            (tmp_root / ".env").write_text("GEMINI_API_KEY=AIzaSyDefaultTestKey8LVA\n", encoding="utf-8")
            env_clean = {k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"}
            with patch.dict(os.environ, env_clean, clear=True), \
                 patch("autosub.ui_server.get_app_root", return_value=tmp_root):
                srv = create_ui_server("127.0.0.1", 0)
                port = srv.server_address[1]
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                try:
                    raw_probe = opener.open(f"http://127.0.0.1:{port}/api/probe", timeout=5).read().decode("utf-8")
                    self.assertNotIn("DefaultTestKey", raw_probe)
                    gk = json.loads(raw_probe)["gemini_key"]
                    self.assertEqual(gk["active_source"], "default")
                    self.assertTrue(gk["has_default"])
                    self.assertFalse(gk["has_custom"])
                    self.assertEqual(gk["default_masked"], "AIza…8LVA")

                    save_req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/gemini-key",
                        data=json.dumps({"api_key": "AIzaSyCustomUserKey9XYZ"}).encode("utf-8"),
                        method="POST",
                        headers={"Content-Type": "application/json"},
                    )
                    raw_save = opener.open(save_req, timeout=5).read().decode("utf-8")
                    self.assertNotIn("CustomUserKey", raw_save)
                    sgk = json.loads(raw_save)["gemini_key"]
                    self.assertEqual(sgk["active_source"], "custom")
                    self.assertEqual(sgk["custom_masked"], "AIza…9XYZ")
                    self.assertTrue((tmp_root / ".env.local").is_file())
                    self.assertIn("DefaultTestKey", (tmp_root / ".env").read_text(encoding="utf-8"))

                    reset_req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/gemini-key",
                        data=json.dumps({"api_key": ""}).encode("utf-8"),
                        method="POST",
                        headers={"Content-Type": "application/json"},
                    )
                    rgk = json.loads(opener.open(reset_req, timeout=5).read().decode("utf-8"))["gemini_key"]
                    self.assertEqual(rgk["active_source"], "default")
                    self.assertFalse(rgk["has_custom"])
                    self.assertTrue(rgk["has_default"])
                    self.assertFalse((tmp_root / ".env.local").exists())
                finally:
                    srv.shutdown()
                    srv.server_close()

    def test_ui_server_profile_crud_preserves_hidden_fields(self):
        import json, shutil, tempfile, threading, urllib.error, urllib.request
        from unittest.mock import patch
        import autosub.config.profiles as prof_mod
        from autosub.ui_server import create_ui_server

        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td) / "profiles"
            shutil.copytree(prof_mod.PROFILES_DIR, tmp_dir)
            with patch.object(prof_mod, "PROFILES_DIR", tmp_dir):
                srv = create_ui_server("127.0.0.1", 0)
                port = srv.server_address[1]
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                try:
                    listed = json.loads(opener.open(f"http://127.0.0.1:{port}/api/profiles", timeout=5).read().decode("utf-8"))
                    self.assertEqual([x["key"] for x in listed["profiles"]], ["flag_chan", "parako", "hunxue_wanshiwu", "universal"])

                    # Edit built-in flag_chan editable fields -> hidden classifier stays intact
                    edit_req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/profiles",
                        data=json.dumps({
                            "is_new": False,
                            "key": "flag_chan",
                            "display_name": "全力回避 Flag 酱",
                            "style_instructions": "测试新语气",
                            "glossary": {"死亡フラグ": "死亡Flag"},
                            "speakers": [{"name": "死亡Flag", "hex_rgb": "#F28BB5", "persona": "嘴硬心软"}],
                        }).encode("utf-8"),
                        method="POST",
                        headers={"Content-Type": "application/json"},
                    )
                    resp = json.loads(opener.open(edit_req, timeout=5).read().decode("utf-8"))
                    self.assertTrue(resp["ok"])
                    reloaded = prof_mod.load_profile("flag_chan", orientation="vertical")
                    self.assertEqual(reloaded.translation.style_instructions, "测试新语气")
                    self.assertTrue(reloaded.classifier.require_dark_outline)
                    self.assertEqual(reloaded.palette[0].persona, "嘴硬心软")

                    # Create custom series -> auto horizontal/vertical works
                    new_req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/profiles",
                        data=json.dumps({
                            "is_new": True,
                            "display_name": "测试新漫剧",
                            "style_instructions": "轻松吐槽",
                            "glossary": {"テスト": "测试"},
                            "speakers": [{"name": "主角", "hex_rgb": "#123456", "persona": "冷静"}],
                        }).encode("utf-8"),
                        method="POST",
                        headers={"Content-Type": "application/json"},
                    )
                    nresp = json.loads(opener.open(new_req, timeout=5).read().decode("utf-8"))
                    new_key = nresp["profile"]["key"]
                    self.assertFalse(prof_mod.load_profile(new_key, orientation="horizontal").is_vertical)
                    self.assertTrue(prof_mod.load_profile(new_key, orientation="vertical").is_vertical)

                    # Built-in cannot be deleted
                    bad_del = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/profiles/delete",
                        data=json.dumps({"key": "flag_chan"}).encode("utf-8"),
                        method="POST",
                        headers={"Content-Type": "application/json"},
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        opener.open(bad_del, timeout=5)
                    self.assertEqual(ctx.exception.code, 400)

                    # Custom can be deleted
                    ok_del = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/profiles/delete",
                        data=json.dumps({"key": new_key}).encode("utf-8"),
                        method="POST",
                        headers={"Content-Type": "application/json"},
                    )
                    dresp = json.loads(opener.open(ok_del, timeout=5).read().decode("utf-8"))
                    self.assertTrue(dresp["ok"])
                    self.assertNotIn(new_key, [x["key"] for x in dresp["profiles"]])
                finally:
                    srv.shutdown()
                    srv.server_close()

    def test_ui_font_and_font_size_controls_present(self):
        import threading, urllib.request
        from autosub.ui_server import create_ui_server

        srv = create_ui_server("127.0.0.1", 0)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            html = opener.open(f"http://127.0.0.1:{port}/", timeout=5).read().decode("utf-8")
            for token in (
                "fontSizeRange",
                "fontSizeNum",
                "framePreviewWrap",
                "previewSvg",
                "nextFrameBtn",
                "Resource Han Rounded CN",
            ):
                self.assertIn(token, html)

            font_resp = opener.open(f"http://127.0.0.1:{port}/api/font", timeout=5)
            self.assertEqual(font_resp.status, 200)
            font_bytes = font_resp.read()
            self.assertGreater(len(font_bytes), 1000)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_ui_preview_frame_endpoint_vertical_and_invalid(self):
        import json, tempfile, threading, urllib.error, urllib.request
        from autosub.ui_server import create_ui_server

        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "preview_vert.mp4"
            w, h, fps = 270, 480, 12.0
            vw = cv2.VideoWriter(str(mp4), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
            for _ in range(12):
                f = np.full((h, w, 3), (35, 35, 40), dtype=np.uint8)
                cv2.rectangle(f, (45, 310), (225, 350), (255, 255, 255), -1)
                cv2.rectangle(f, (50, 315), (220, 345), (20, 20, 20), -1)
                cv2.rectangle(f, (56, 321), (214, 339), (77, 255, 248), -1)
                vw.write(f)
            vw.release()

            srv = create_ui_server("127.0.0.1", 0)
            port = srv.server_address[1]
            th = threading.Thread(target=srv.serve_forever, daemon=True)
            th.start()
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/preview-frame",
                    data=json.dumps({"video_path": str(mp4), "profile": "flag_chan", "seed": 0}).encode("utf-8"),
                    method="POST",
                    headers={"Content-Type": "application/json"},
                )
                data = json.loads(opener.open(req, timeout=15).read().decode("utf-8"))
                self.assertTrue(data["image_data_url"].startswith("data:image/jpeg;base64,"))
                self.assertTrue(data["is_vertical"])
                self.assertEqual(data["play_res_x"], 1080)
                self.assertEqual(data["play_res_y"], 1920)
                self.assertEqual(data["default_font_size"], 105)
                self.assertEqual(data["inner_bord"], 8.0)
                self.assertEqual(data["outer_bord"], 12.0)
                self.assertEqual(data["outer_shadow"], 4.0)
                self.assertEqual(len(data["bbox"]), 4)

                bad_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/preview-frame",
                    data=json.dumps({"video_path": str(Path(td) / "missing.mp4"), "profile": "flag_chan"}).encode("utf-8"),
                    method="POST",
                    headers={"Content-Type": "application/json"},
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    opener.open(bad_req, timeout=5)
                self.assertEqual(ctx.exception.code, 400)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_font_size_override_applies_to_ass_output(self):
        import tempfile
        from autosub.ui_server import _apply_font_size_override

        cfg = load_profile("flag_chan", orientation="vertical")
        orig = cfg.style_main.font_size
        self.assertIsNone(_apply_font_size_override(cfg, None))
        self.assertEqual(cfg.style_main.font_size, orig)
        self.assertEqual(_apply_font_size_override(cfg, 10), 24)
        self.assertEqual(_apply_font_size_override(cfg, 999), 160)
        self.assertEqual(_apply_font_size_override(cfg, 76), 76)

        with tempfile.TemporaryDirectory() as td:
            meta = VideoMeta("dummy.mp4", 1080, 1920, 24.0, 48, 2000)
            tracks = [Track("t_0001", "dialogue", 0, 1000, (0.2, 0.65, 0.8, 0.72), jp_text="テスト", cn_text="测试字号")]
            layout_tracks(tracks, meta, cfg)
            ass_path = write_master_ass(tracks, meta, cfg, Path(td) / "fs76.ass")
            txt = ass_path.read_text(encoding="utf-8-sig")
            self.assertIn(f"Style: {cfg.style_main.name},{cfg.style_main.font_name},76,", txt)

    def test_op_matcher_detects_raw_op_skips_ocr_and_splices_finished_op(self):
        import shutil, tempfile
        from autosub.config.schema import OpTemplate
        from autosub.runtime_paths import resolve_binary
        from autosub.timing.op_matcher import burn_with_op_replacement, detect_op_in_video

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            w, h, fps = 320, 180, 12.0
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")

            def _draw_op_frame(t_idx: int) -> np.ndarray:
                f = np.full((h, w, 3), (30, 35, 45), dtype=np.uint8)
                # Distinct moving multi-band geometry so every sampled frame has unique dHash
                band_x = int((t_idx * 9) % (w - 90))
                band_y = int((t_idx * 7) % (h - 60))
                cv2.rectangle(f, (band_x, 15), (band_x + 80, 95), (220, 180, 60), -1)
                cv2.rectangle(f, (20, band_y), (140, band_y + 45), (60, 210, 190), -1)
                cv2.circle(f, (w - 30 - (t_idx * 6) % 240, 130 - (t_idx * 5) % 80), 26, (210, 70, 220), -1)
                # Add white-halo box to simulate distracting OP lyrics that must be skipped!
                cv2.rectangle(f, (80, 128), (240, 162), (255, 255, 255), -1)
                cv2.rectangle(f, (85, 133), (235, 157), (20, 20, 20), -1)
                cv2.rectangle(f, (90, 138), (230, 152), (50, 220, 250), -1)
                return f

            # 1) Full 7s video: 0-2s scene A (sub), 2-5s OP, 5-7s scene B (sub)
            full_mp4 = root / "full.mp4"
            raw_op_mp4 = root / "raw_op.mp4"
            fin_op_mp4 = root / "finished_op.mp4"
            unrelated_mp4 = root / "unrelated.mp4"

            vw_full = cv2.VideoWriter(str(full_mp4), fourcc, fps, (w, h))
            vw_op = cv2.VideoWriter(str(raw_op_mp4), fourcc, fps, (w, h))
            vw_fin = cv2.VideoWriter(str(fin_op_mp4), fourcc, fps, (w, h))
            vw_unr = cv2.VideoWriter(str(unrelated_mp4), fourcc, fps, (w, h))

            for i in range(int(7 * fps)):
                if i < int(2 * fps):
                    f = np.full((h, w, 3), (45, 70, 45), dtype=np.uint8)
                    cv2.rectangle(f, (60, 130), (260, 164), (255, 255, 255), -1)
                    cv2.rectangle(f, (65, 135), (255, 159), (20, 20, 20), -1)
                    cv2.rectangle(f, (70, 140), (250, 154), (240, 180, 60), -1)
                    vw_full.write(f)
                elif i < int(5 * fps):
                    op_f = _draw_op_frame(i - int(2 * fps))
                    vw_full.write(op_f)
                    vw_op.write(op_f)
                    # Distinctive finished OP color: magenta-purple (BGR 200, 40, 180)
                    fin_f = np.full((h, w, 3), (200, 40, 180), dtype=np.uint8)
                    vw_fin.write(fin_f)
                else:
                    f = np.full((h, w, 3), (85, 55, 35), dtype=np.uint8)
                    cv2.rectangle(f, (60, 130), (260, 164), (255, 255, 255), -1)
                    cv2.rectangle(f, (65, 135), (255, 159), (20, 20, 20), -1)
                    cv2.rectangle(f, (70, 140), (250, 154), (100, 240, 120), -1)
                    vw_full.write(f)

                uf = np.full((h, w, 3), (120, 120, 120), dtype=np.uint8)
                cv2.line(uf, (0, (i * 4) % h), (w, h - ((i * 5) % h)), (20, 20, 20), 8)
                vw_unr.write(uf)

            vw_full.release()
            vw_op.release()
            vw_fin.release()
            vw_unr.release()

            tpls = [OpTemplate(name="测试OP", raw_video=str(raw_op_mp4), finished_video=str(fin_op_mp4))]
            hit = detect_op_in_video(full_mp4, tpls)
            self.assertIsNotNone(hit)
            assert hit is not None
            self.assertEqual(hit.name, "测试OP")
            self.assertLessEqual(abs(hit.start_ms - 2000), 250)
            self.assertLessEqual(abs(hit.end_ms - 5000), 250)
            self.assertGreaterEqual(hit.match_ratio, 0.8)
            self.assertTrue((root / "raw_op.mp4.opsig.json").is_file())
            # Negative control: unrelated video must not false-trigger
            self.assertIsNone(detect_op_in_video(unrelated_mp4, tpls))

            # Run det_track with skip interval -> OP box must be completely skipped!
            cfg = load_profile("universal", orientation="horizontal")
            cfg.timing.sample_fps = 6.0
            cfg.timing.skip_rec = True

            class FakeDet:
                provider = "fake"
                def detect(self, bgr):
                    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
                    wm = ((hsv[:, :, 1] < 40) & (hsv[:, :, 2] > 230)).astype(np.uint8)
                    ys, xs = np.where(wm > 0)
                    if len(xs) < 200:
                        return []
                    return [DetBox(float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()), score=0.95)]

            tracks, tel = run_det_track(
                full_mp4, cfg, detector=FakeDet(), recognizer=None,
                skip_intervals_ms=[(hit.start_ms, hit.end_ms)],
            )
            self.assertGreaterEqual(tel["op_skipped_frames"], 10)
            for tr in tracks:
                mid = 0.5 * (tr.start_ms + tr.end_ms)
                self.assertFalse(hit.start_ms <= mid < hit.end_ms, f"Track leaked inside OP: {tr}")
            self.assertEqual(len([t for t in tracks if t.kind != "decor"]), 2)

            # Splice with ffmpeg if available
            ffmpeg_bin = resolve_binary("ffmpeg")
            if Path(ffmpeg_bin).is_file() or shutil.which(ffmpeg_bin):
                meta = VideoMeta(str(full_mp4), w, h, fps, int(7 * fps), 7000)
                ass_p = write_master_ass(tracks, meta, cfg, root / "op_test.ass")
                out_mp4 = root / "spliced.mp4"
                burn_with_op_replacement(full_mp4, ass_p, out_mp4, hit)
                self.assertTrue(out_mp4.is_file())
                cap = cv2.VideoCapture(str(out_mp4))
                self.assertTrue(cap.isOpened())
                cap.set(cv2.CAP_PROP_POS_MSEC, 3500.0)
                ok, mid_fr = cap.read()
                cap.release()
                self.assertTrue(ok and mid_fr is not None)
                # Center pixel should now be magenta-purple from finished_op.mp4!
                mb, mg, mr = [int(x) for x in mid_fr[h // 2, w // 2]]
                self.assertGreater(mb, 150)
                self.assertLess(mg, 90)
                self.assertGreater(mr, 130)

    def test_profile_op_templates_roundtrip_and_ui_controls(self):
        import json, shutil, tempfile, threading, urllib.request
        from unittest.mock import patch
        import autosub.config.profiles as prof_mod
        from autosub.ui_server import create_ui_server

        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td) / "profiles"
            shutil.copytree(prof_mod.PROFILES_DIR, tmp_dir)
            with patch.object(prof_mod, "PROFILES_DIR", tmp_dir):
                srv = create_ui_server("127.0.0.1", 0)
                port = srv.server_address[1]
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                try:
                    html = opener.open(f"http://127.0.0.1:{port}/", timeout=5).read().decode("utf-8")
                    self.assertIn("opTemplateList", html)
                    self.assertIn("addOpTemplateBtn", html)

                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/profiles",
                        data=json.dumps({
                            "is_new": False,
                            "key": "flag_chan",
                            "display_name": "全力回避 Flag 酱",
                            "style_instructions": "测试语气",
                            "glossary": {"死亡フラグ": "死亡Flag"},
                            "speakers": [],
                            "op_templates": [
                                {
                                    "name": "新OP-短",
                                    "raw_video": "op_clips/flag_raw.mp4",
                                    "finished_video": "op_clips/flag_fin.mp4",
                                }
                            ],
                        }).encode("utf-8"),
                        method="POST",
                        headers={"Content-Type": "application/json"},
                    )
                    resp = json.loads(opener.open(req, timeout=5).read().decode("utf-8"))
                    self.assertTrue(resp["ok"])
                    self.assertEqual(len(resp["profile"]["op_templates"]), 1)
                    reloaded = prof_mod.load_profile("flag_chan", orientation="horizontal")
                    self.assertEqual(len(reloaded.op_templates), 1)
                    self.assertEqual(reloaded.op_templates[0].name, "新OP-短")
                    self.assertEqual(reloaded.op_templates[0].finished_video, "op_clips/flag_fin.mp4")
                finally:
                    srv.shutdown()
                    srv.server_close()

    def test_ass_tv709_per_char_outlines_box_skip_and_ui_outline_preserve(self):
        import shutil, tempfile
        from unittest.mock import patch
        import autosub.config.profiles as prof_mod

        pk = load_profile("parako", orientation="vertical")
        fc = load_profile("flag_chan", orientation="horizontal")
        with tempfile.TemporaryDirectory() as td:
            meta_v = VideoMeta("pk.mp4", 1080, 1920, 24.0, 120, 5000)
            tracks_pk = [
                Track("t1", "dialogue", 0, 1000, (0.2, 0.6, 0.8, 0.7), speaker_style="多多光#正文#1", color_hex="#07C6C4", color_mode="core_fill", jp_text="あ"),
                Track("t2", "dialogue", 1000, 2000, (0.2, 0.6, 0.8, 0.7), speaker_style="黑井正义#正文#1", color_hex="#FA815A", color_mode="core_fill", jp_text="い"),
                Track("t3", "dialogue", 2000, 3000, (0.2, 0.6, 0.8, 0.7), speaker_style="黑色#正文#1", color_hex="#000000", color_mode="core_fill", jp_text="题"),
            ]
            m_pk = write_master_ass(tracks_pk, meta_v, pk, Path(td) / "pk.master.ass")
            f1_pk = embed_multiborder(m_pk, pk, Path(td) / "pk1.final.ass")
            f2_pk = embed_multiborder(f1_pk, pk, Path(td) / "pk2.final.ass")
            self.assertEqual(f1_pk.read_bytes(), f2_pk.read_bytes())
            pk_txt = f1_pk.read_text(encoding="utf-8-sig")
            self.assertIn("YCbCr Matrix: TV.709", pk_txt)
            self.assertIn("Style: 多多光#正文#1,Resource Han Rounded CN,90,&H00C4C607,&H00FFFFFF,&H00202A34,&H910E0807", pk_txt)
            self.assertIn("Style: 黑井正义#正文#1,Resource Han Rounded CN,90,&H005A81FA,&H00FFFFFF,&H0037282C,&H910E0807", pk_txt)
            self.assertIn("Style: 白边框#正文#2,Resource Han Rounded CN,90,&H00FFFFFF,&H00FFFFFF,&H00FFFFFF,&H17000000,-1,0,0,0,100,100,2.0,0,1,10.0,0.0,2,135,135,140,1", pk_txt)
            self.assertIn("Style: 标题2,Resource Han Rounded CN,120,&H000BDEFF,", pk_txt)
            self.assertIn("Style: 黑色#正文#1,Resource Han Rounded CN,90,&H00000000,&H00FFFFFF,&H00FFFFFF,&H910E0807,-1,0,0,0,100,100,2.0,0,3,5.0,0.0,2,135,135,140,1", pk_txt)
            self.assertIn("\\3c&H00FFFFFF&\\bord10\\shad0", pk_txt)
            # BorderStyle=3 white-box line must NOT be wrapped by 白边框#正文#2
            dlg_lines = [l for l in pk_txt.splitlines() if l.startswith("Dialogue:")]
            self.assertEqual(len(dlg_lines), 5)  # 2*2 normal dialogues + 1 unwrapped box banner

            meta_h = VideoMeta("fc.mp4", 1920, 1080, 24.0, 120, 5000)
            tracks_fc = [
                Track("f1", "dialogue", 0, 1000, (0.2, 0.8, 0.8, 0.9), speaker_style="死亡flag#正文#1", color_hex="#F8FF42", color_mode="core_fill", jp_text="う"),
            ]
            m_fc = write_master_ass(tracks_fc, meta_h, fc, Path(td) / "fc.master.ass")
            f1_fc = embed_multiborder(m_fc, fc, Path(td) / "fc1.final.ass")
            fc_txt = f1_fc.read_text(encoding="utf-8-sig")
            self.assertIn("YCbCr Matrix: TV.709", fc_txt)
            self.assertIn("Style: 白边框#正文#2,Resource Han Rounded CN,107,&H00FFFFFF,&H00FFFFFF,&H00FFFFFF,&H17000000,-1,0,0,0,100,100,2.0,0,1,11.0,4.0,2,135,135,160,1", fc_txt)
            self.assertIn("\\3c&H00FFFFFF&\\bord11\\shad4", fc_txt)

            hx = load_profile("hunxue_wanshiwu", orientation="horizontal")
            self.assertEqual(hx.default_placement, "above_jp")
            tracks_hx = [
                Track("h1", "dialogue", 0, 1000, (0.2, 0.89, 0.8, 0.99), speaker_style="千夜#正文#1", color_hex="#FD3132", color_mode="core_fill", jp_text="あ", cn_text="测试译文"),
                Track("h2", "dialogue", 1000, 2000, (0.2, 0.89, 0.8, 0.99), speaker_style="冰雨#正文#1", color_hex="#97FDF9", color_mode="core_fill", jp_text="い"),
            ]
            layout_tracks(tracks_hx, meta_h, hx)
            self.assertEqual(tracks_hx[0].placement, "above_jp")
            self.assertLessEqual(tracks_hx[0].pos_y, 965)
            m_hx = write_master_ass(tracks_hx, meta_h, hx, Path(td) / "hx.master.ass")
            f1_hx = embed_multiborder(m_hx, hx, Path(td) / "hx1.final.ass")
            hx_txt = f1_hx.read_text(encoding="utf-8-sig")
            self.assertIn("YCbCr Matrix: TV.709", hx_txt)
            self.assertIn("Style: 千夜#正文#1,Source Han Sans CN Heavy,85,&H003231FD,&H00FFFFFF,&H000F2434,&HA0000000,-1,0,0,0,105,100,0.0,0,1,6.5,3.0,2,10,10,115,1", hx_txt)
            self.assertIn("Style: 冰雨#正文#1,Source Han Sans CN Heavy,85,&H00F9FD97,&H00FFFFFF,&H00613616,&HA0000000,-1,0,0,0,105,100,0.0,0,1,6.5,3.0,2,10,10,115,1", hx_txt)
            self.assertIn("测试译文", hx_txt)
            self.assertNotIn("\\N{\\fs", hx_txt)
            self.assertNotIn("白边框#正文#2", hx_txt)

            # UI save_profile_editable preserves hidden outline_hex / outline_ass_bgr / back_color
            tmp_dir = Path(td) / "profiles"
            shutil.copytree(prof_mod.PROFILES_DIR, tmp_dir)
            with patch.object(prof_mod, "PROFILES_DIR", tmp_dir):
                prof_mod.save_profile_editable({
                    "is_new": False,
                    "key": "parako",
                    "display_name": "超能力高校",
                    "style_instructions": "保留描边测试",
                    "glossary": {"パラ高": "超能力高校"},
                    "speakers": [{"name": "多多光", "hex_rgb": "#05C8C7", "persona": ""}],
                })
                reloaded = prof_mod.load_profile("parako")
                self.assertEqual(reloaded.palette[0].outline_hex, "#342A20")
                self.assertEqual(reloaded.palette[0].outline_ass_bgr, "&H00202A34")
                self.assertEqual(reloaded.palette[0].back_color, "&H910E0807")


class TestWhisperAudioVerify(unittest.TestCase):
    def test_phonetic_kana_matches_japanese_homophones_and_variants(self):
        from autosub.core.audio_verify import phonetic_similarity

        self.assertGreaterEqual(phonetic_similarity("頭キレるよな", "頭切れるよなそういう"), 0.90)
        self.assertGreaterEqual(phonetic_similarity("熱い空気は上へ", "暑い空気は上"), 0.90)
        self.assertGreaterEqual(phonetic_similarity("保健室いこ！", "保健室行こう"), 0.90)
        self.assertGreaterEqual(phonetic_similarity("ドロドロだ", "どろどろだ"), 0.90)
        self.assertLess(phonetic_similarity("イス", "電子レンジで温"), 0.25)
        # Garbled OCR kanji/kana stays below the 0.60 match threshold so it is flagged for review.
        self.assertLess(phonetic_similarity("力ゲチ习", "ちょうど今影"), 0.60)

    def test_align_asr_to_tracks_classifies_match_mismatch_silent_prop_and_missed_gaps(self):
        from autosub.core.audio_verify import AsrSegment, AsrWord, align_asr_to_tracks

        t_match = Track("t_0001", "dialogue", 1000, 2200, (0.2, 0.7, 0.8, 0.8), jp_text="頭キレるよな", ocr_conf=0.98)
        t_prop = Track("t_0002", "dialogue", 1100, 1900, (0.1, 0.4, 0.3, 0.5), jp_text="アイス", ocr_conf=0.91)
        t_typo = Track("t_0003", "dialogue", 3000, 3800, (0.2, 0.7, 0.8, 0.8), jp_text="力ゲチ习", ocr_conf=0.80)
        t_card = Track("t_0004", "card", 5000, 6200, (0.2, 0.2, 0.8, 0.3), jp_text="能力紹介", ocr_conf=0.99)
        t_silent = Track("t_0005", "dialogue", 7000, 7800, (0.2, 0.7, 0.8, 0.8), jp_text="…", ocr_conf=0.90)

        words = [
            AsrWord(1000, 2200, "頭切れるよな", 0.95),
            AsrWord(3000, 3800, "影千代", 0.92),
            AsrWord(9000, 10200, "それ本当なのか", 0.94),
        ]
        segments = [
            AsrSegment(1000, 2200, "頭切れるよな", avg_logprob=-0.15, no_speech_prob=0.05),
            AsrSegment(3000, 3800, "影千代", avg_logprob=-0.20, no_speech_prob=0.08),
            # Inside OP skip window -> must NOT be flagged as missed
            AsrSegment(12000, 14000, "主題歌の歌詞だよ", avg_logprob=-0.15, no_speech_prob=0.05),
            # Real missed spoken line -> MUST be reported
            AsrSegment(9000, 10200, "それ本当なのか", avg_logprob=-0.18, no_speech_prob=0.05),
        ]
        tracks, stats = align_asr_to_tracks(
            [t_match, t_prop, t_typo, t_card, t_silent],
            words,
            segments,
            skip_intervals_ms=[(11500, 15000)],
        )
        self.assertEqual(t_match.asr_status, "match")
        self.assertEqual(t_prop.asr_status, "mismatch")
        self.assertIn("[语音疑似画面道具字]", t_prop.note)
        self.assertEqual(t_typo.asr_status, "mismatch")
        self.assertEqual(t_card.asr_status, "silent")
        self.assertEqual(t_silent.asr_status, "silent")
        self.assertEqual(stats["matched"], 1)
        self.assertEqual(stats["mismatched"], 2)
        self.assertEqual(stats["silent"], 2)
        self.assertEqual(len(stats["missed_segments"]), 1)
        self.assertEqual(stats["missed_segments"][0]["text"], "それ本当なのか")

    def test_prompt_pack_includes_asr_hint_only_on_mismatch_or_low_conf(self):
        import json
        from autosub.translate.prompt_pack import export_web_prompt_pack

        cfg = load_profile("universal")
        t_ok = Track("t_0001", "dialogue", 0, 1000, (0.2, 0.7, 0.8, 0.8), jp_text="おはよう", ocr_conf=0.98, asr_text="おはよう", asr_status="match")
        t_mis = Track("t_0002", "dialogue", 1000, 2000, (0.2, 0.7, 0.8, 0.8), jp_text="力ゲチ习", ocr_conf=0.95, asr_text="影千代", asr_status="mismatch")
        t_low = Track("t_0003", "dialogue", 2000, 3000, (0.2, 0.7, 0.8, 0.8), jp_text="え?", ocr_conf=0.77, asr_text="えっ?", asr_status="match")
        pack = export_web_prompt_pack([t_ok, t_mis, t_low], cfg)
        self.assertIn("Whisper 语音听写参考", pack)
        # Extract the JSON array block from the generated prompt
        m = pack.split("待翻译字幕 JSON：\n```json\n", 1)[1].split("\n```", 1)[0]
        arr = json.loads(m)
        by_id = {x["id"]: x for x in arr}
        self.assertNotIn("asr", by_id["t_0001"])
        self.assertEqual(by_id["t_0002"]["asr"], "影千代")
        self.assertEqual(by_id["t_0003"]["asr"], "えっ?")

    def test_tracks_json_roundtrip_preserves_asr_fields_and_audio_verify_summary(self):
        import json

        cfg = load_profile("universal")
        meta = VideoMeta("sample.mp4", 1080, 1920, 24.0, 240, 10000)
        t_unchecked = Track("t_0001", "dialogue", 0, 500, (0.2, 0.7, 0.8, 0.8), jp_text="テスト")
        t_checked = Track(
            "t_0002", "dialogue", 500, 1500, (0.2, 0.7, 0.8, 0.8),
            jp_text="力ゲチ习", asr_text="影千代", asr_status="mismatch", asr_sim=0.25, speech_ratio=0.95,
        )
        summary = {"enabled": True, "model": "large-v3", "matched": 0, "mismatched": 1, "silent": 0, "missed_segments": []}
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "x.tracks.json"
            export_tracks_json([t_unchecked, t_checked], meta, cfg, out, audio_verify=summary)
            raw = json.loads(out.read_text(encoding="utf-8"))
            self.assertNotIn("asr_status", raw["tracks"][0])
            self.assertEqual(raw["tracks"][1]["asr_status"], "mismatch")
            self.assertEqual(raw["audio_verify"]["model"], "large-v3")
            _, info, loaded = load_tracks_json(out)
            self.assertEqual(info["audio_verify"]["mismatched"], 1)
            self.assertEqual(loaded[0].asr_status, "unchecked")
            self.assertEqual(loaded[1].asr_text, "影千代")
            self.assertAlmostEqual(loaded[1].speech_ratio, 0.95)

    def test_probe_whisper_status_and_ui_probe_endpoint(self):
        import json
        import threading
        import urllib.request
        from autosub.core.audio_verify import probe_whisper_status
        from autosub.ui_server import create_ui_server

        st = probe_whisper_status()
        for k in ("available", "device", "compute_type", "cuda_available", "cached_models", "default_model"):
            self.assertIn(k, st)
        srv = create_ui_server(host="127.0.0.1", port=0)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/probe", timeout=5) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            self.assertIn("whisper", body)
            self.assertIn("available", body["whisper"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_align_asr_reduces_card_punctuation_interjection_noise_and_tags_multi_peer_prop(self):
        from autosub.core.audio_verify import AsrSegment, AsrWord, align_asr_to_tracks

        # 1) Pure punctuation track with neighbor speech overlap -> silent & cleared asr_text
        t_ellipsis = Track("t_0001", "dialogue", 7000, 7400, (0.4, 0.7, 0.6, 0.76), jp_text="…", ocr_conf=0.98)
        # 2) Visual card overlapping matched dialogue >= 30% -> silent & cleared asr_text
        t_card = Track("t_0002", "card", 1000, 2600, (0.2, 0.2, 0.8, 0.3), jp_text="能力：ゾンビ×吸血鬼", ocr_conf=0.99)
        t_dlg_under_card = Track("t_0003", "dialogue", 1500, 2800, (0.2, 0.7, 0.8, 0.8), jp_text="ちょうど今起きた", ocr_conf=0.98)
        # 3) Short high-conf kana interjection bleeding words from next matched track -> silent & cleared asr_text
        t_interj = Track("t_0004", "dialogue", 4000, 4300, (0.3, 0.7, 0.5, 0.8), jp_text="え？", ocr_conf=0.97)
        t_next = Track("t_0005", "dialogue", 4300, 5600, (0.2, 0.7, 0.8, 0.8), jp_text="でもさっきから", ocr_conf=0.98)
        # 4) Short non-kana digit misread followed by matched track -> MUST remain mismatch!
        t_digits = Track("t_0006", "dialogue", 6000, 6400, (0.4, 0.7, 0.6, 0.76), jp_text="88", ocr_conf=0.97)
        t_after_digits = Track("t_0007", "dialogue", 6400, 7000, (0.2, 0.7, 0.8, 0.8), jp_text="待ってよ", ocr_conf=0.98)
        # 5) Static prop covered >= 85% by UNION of 3 sequential short matched dialogues (each < 40%)
        t_prop = Track("t_0008", "dialogue", 10000, 12500, (0.1, 0.3, 0.3, 0.4), jp_text="アイス", ocr_conf=0.95)
        t_p1 = Track("t_0009", "dialogue", 10000, 10800, (0.2, 0.7, 0.8, 0.8), jp_text="温めなきゃ", ocr_conf=0.98)
        t_p2 = Track("t_0010", "dialogue", 10800, 11600, (0.2, 0.7, 0.8, 0.8), jp_text="とにかく", ocr_conf=0.98)
        t_p3 = Track("t_0011", "dialogue", 11600, 12500, (0.2, 0.7, 0.8, 0.8), jp_text="はやくして", ocr_conf=0.98)

        words = [
            AsrWord(7000, 7400, "おい待て", 0.90),
            AsrWord(1500, 2800, "ちょうど今起きた", 0.96),
            AsrWord(4050, 4450, "でもさっ", 0.92),
            AsrWord(4450, 5600, "きから", 0.95),
            AsrWord(6000, 6450, "待って", 0.94),
            AsrWord(6450, 7000, "よ", 0.95),
            AsrWord(10000, 10800, "温めなきゃ", 0.95),
            AsrWord(10800, 11600, "とにかく", 0.95),
            AsrWord(11600, 12500, "はやくして", 0.95),
        ]
        segments = [
            AsrSegment(1500, 2800, "ちょうど今起きた", avg_logprob=-0.1, no_speech_prob=0.05),
            AsrSegment(4050, 5600, "でもさっきから", avg_logprob=-0.1, no_speech_prob=0.05),
            AsrSegment(6000, 7000, "待ってよ", avg_logprob=-0.1, no_speech_prob=0.05),
            AsrSegment(10000, 12500, "温めなきゃとにかくはやくして", avg_logprob=-0.1, no_speech_prob=0.05),
        ]
        all_tracks = [
            t_ellipsis, t_card, t_dlg_under_card,
            t_interj, t_next,
            t_digits, t_after_digits,
            t_prop, t_p1, t_p2, t_p3,
        ]
        _, stats = align_asr_to_tracks(all_tracks, words, segments)
        self.assertEqual(t_ellipsis.asr_status, "silent")
        self.assertEqual(t_ellipsis.asr_text, "")
        self.assertEqual(t_card.asr_status, "silent")
        self.assertEqual(t_card.asr_text, "")
        self.assertEqual(t_dlg_under_card.asr_status, "match")
        self.assertEqual(t_interj.asr_status, "silent")
        self.assertEqual(t_interj.asr_text, "")
        self.assertEqual(t_next.asr_status, "match")
        self.assertEqual(t_digits.asr_status, "mismatch")
        self.assertEqual(t_prop.asr_status, "mismatch")
        self.assertIn("[语音疑似画面道具字]", t_prop.note)
        self.assertEqual(stats["matched"], 6)
        self.assertEqual(stats["mismatched"], 2)
        self.assertEqual(stats["silent"], 3)

    def test_phonetic_similarity_handles_comma_separated_digits_and_interjection_670ms(self):
        from autosub.core.audio_verify import AsrSegment, AsrWord, _has_pyopenjtalk, align_asr_to_tracks, phonetic_similarity

        if _has_pyopenjtalk():
            self.assertGreaterEqual(phonetic_similarity("いちに、いちに", "1,2,1,2"), 0.90)
        t_ah = Track("t_0001", "dialogue", 38710, 39380, (0.3, 0.7, 0.5, 0.8), jp_text="あ…", ocr_conf=0.96)
        t_next = Track("t_0002", "dialogue", 39380, 40500, (0.2, 0.7, 0.8, 0.8), jp_text="こういうこと", ocr_conf=0.98)
        words = [
            AsrWord(38800, 39450, "こうこと", 0.90),
            AsrWord(39450, 40500, "こういうこと", 0.95),
        ]
        segs = [AsrSegment(38800, 40500, "こういうこと", avg_logprob=-0.1, no_speech_prob=0.05)]
        align_asr_to_tracks([t_ah, t_next], words, segs)
        self.assertEqual(t_ah.asr_status, "silent")
        self.assertEqual(t_ah.asr_text, "")
        self.assertEqual(t_next.asr_status, "match")

    def test_whisper_cache_resolution_falls_back_when_hf_home_empty(self):
        import os
        from unittest import mock
        from autosub.core.audio_verify import _discover_cached_whisper_models_map, _resolve_local_whisper_model_dir

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            empty_hf = root / "empty_hf"
            empty_hf.mkdir()
            fake_home = root / "home"
            snap_small = fake_home / ".cache" / "huggingface" / "hub" / "models--Systran--faster-whisper-small" / "snapshots" / "abc123"
            snap_small.mkdir(parents=True)
            (snap_small / "model.bin").write_bytes(b"ok")
            refs_small = snap_small.parent.parent / "refs"
            refs_small.mkdir()
            (refs_small / "main").write_text("abc123", encoding="utf-8")

            snap_base = empty_hf / "hub" / "models--Systran--faster-whisper-base" / "snapshots" / "def456"
            snap_base.mkdir(parents=True)
            (snap_base / "model.bin").write_bytes(b"ok")
            refs_base = snap_base.parent.parent / "refs"
            refs_base.mkdir()
            (refs_base / "main").write_text("def456", encoding="utf-8")

            with mock.patch.dict(os.environ, {"HF_HOME": str(empty_hf), "HUGGINGFACE_HUB_CACHE": ""}, clear=False), \
                 mock.patch("pathlib.Path.home", return_value=fake_home):
                cmap = _discover_cached_whisper_models_map()
                self.assertIn("small", cmap)
                self.assertIn("base", cmap)
                self.assertEqual(_resolve_local_whisper_model_dir("small"), snap_small)
                self.assertEqual(_resolve_local_whisper_model_dir("base"), snap_base)


class TestLayoutAndHardCutFixes(unittest.TestCase):
    def test_horizontal_upper_stacked_notes_do_not_overlap_jp_or_each_other(self):
        cfg = load_profile("hunxue_wanshiwu", orientation="horizontal")
        meta = VideoMeta("sample.mp4", 1920, 1080, 24.0, 12000, 500000)
        pw, ph = cfg.reference_resolution
        t1 = Track(
            "t_0211", "note", 400460, 487500, (0.237, 0.235, 0.463, 0.286),
            jp_text="全員に1億円あげたら", cn_text="如果给大家1亿日元的话",
        )
        t2 = Track(
            "t_0212", "note", 400460, 487500, (0.179, 0.311, 0.518, 0.358),
            jp_text="みんなは何にお金を使いますか？", cn_text="大家都会用来买什么呢？",
        )
        t_dlg = Track(
            "t_0234", "dialogue", 445750, 448580, (0.179, 0.887, 0.819, 0.991),
            jp_text="大きな防音スタジオがついた家とか", cn_text="想要带超大隔音工作室的房子",
        )
        layout_tracks([t1, t2, t_dlg], meta, cfg)
        note_h = int(round(cfg.style_note.font_size * 1.05))
        def _vband(tr):
            if tr.alignment in (7, 8, 9):
                return (tr.pos_y, tr.pos_y + note_h)
            return (tr.pos_y - note_h, tr.pos_y)
        b1, b2 = _vband(t1), _vband(t2)
        jp1 = (int(t1.bbox[1] * ph), int(t1.bbox[3] * ph))
        jp2 = (int(t2.bbox[1] * ph), int(t2.bbox[3] * ph))
        # Neither CN note may overlap either burned-in JP bbox, nor each other.
        for bi, b in enumerate((b1, b2), 1):
            for ji, j in enumerate((jp1, jp2), 1):
                self.assertLessEqual(
                    min(b[1], j[1]) - max(b[0], j[0]), 2,
                    f"CN note {bi} band {b} overlapped JP {ji} band {j}",
                )
        self.assertLessEqual(min(b1[1], b2[1]) - max(b1[0], b2[0]), 2, f"CN notes overlapped: {b1} vs {b2}")

    def test_no_white_halo_hard_cut_splits_and_refines_end_precisely(self):
        from autosub.timing.det_track import _ActiveTrack, _frame_crop_is_same, _same_track_match
        from autosub.core.video_io import RawFrameWindow
        from autosub.core.color import ColorResult

        cfg = load_profile("hunxue_wanshiwu", orientation="vertical")
        h, w = 240, 360
        # Two completely different red-text-black-outline subtitles WITHOUT any white halo
        f_a = np.full((h, w, 3), (120, 120, 130), dtype=np.uint8)
        cv2.putText(f_a, "BAD!", (40, 140), cv2.FONT_HERSHEY_SIMPLEX, 2.2, (10, 10, 10), 12)
        cv2.putText(f_a, "BAD!", (40, 140), cv2.FONT_HERSHEY_SIMPLEX, 2.2, (30, 10, 225), 5)

        f_b = np.full((h, w, 3), (120, 120, 130), dtype=np.uint8)
        cv2.putText(f_b, "NEVERMIND", (10, 140), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (10, 10, 10), 10)
        cv2.putText(f_b, "NEVERMIND", (10, 140), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (30, 10, 225), 4)

        win = RawFrameWindow(capacity=10)
        win.put_bgr(0, f_a)
        win.put_bgr(1, f_a)
        win.put_bgr(2, f_b)
        norm_box = (0.02, 0.25, 0.98, 0.75)
        ref_a = win.crop_norm(1, norm_box)
        self.assertTrue(_frame_crop_is_same(win, 0, ref_a, norm_box))
        self.assertFalse(_frame_crop_is_same(win, 2, ref_a, norm_box))

        # Flat zero halo thumbs (no white outline) MUST NOT blindly match different lines!
        zero_halo = np.zeros((16, 48), dtype=np.uint8)
        gray_a = cv2.resize(cv2.cvtColor(f_a[60:180, 7:353], cv2.COLOR_BGR2GRAY), (48, 16))
        gray_b = cv2.resize(cv2.cvtColor(f_b[60:180, 7:353], cv2.COLOR_BGR2GRAY), (48, 16))
        col = ColorResult("#E10A1E", (225, 10, 30), "core_fill", "千夜#正文#1", 0.0, 355.0, 0.95)
        at = _ActiveTrack(
            track_id="t_1", kind="dialogue", start_ms=0, last_ms=200,
            start_fidx=0, last_fidx=6, last_norm_box=norm_box,
            last_thumb=gray_a, last_halo=zero_halo, color=col,
        )
        self.assertFalse(_same_track_match(at, norm_box, "dialogue", gray_b, zero_halo, col, cfg))


class TestEllipsisAndFadeTailFixes(unittest.TestCase):
    def test_three_dot_ellipsis_detector_rescues_solid_dots_without_touching_hollow_digits(self):
        from autosub.timing.det_track import (
            _SUSPECT_ELLIPSIS_MISREAD_RE,
            _is_three_dot_ellipsis_crop,
        )

        self.assertTrue(bool(_SUSPECT_ELLIPSIS_MISREAD_RE.match("88")))
        self.assertTrue(bool(_SUSPECT_ELLIPSIS_MISREAD_RE.match("888")))
        self.assertTrue(bool(_SUSPECT_ELLIPSIS_MISREAD_RE.match("000")))
        self.assertFalse(bool(_SUSPECT_ELLIPSIS_MISREAD_RE.match("666")))
        self.assertFalse(bool(_SUSPECT_ELLIPSIS_MISREAD_RE.match("100")))

        # 1) 3 collinear evenly spaced solid pink circles with dark outline + white halo
        pink_dots = np.full((68, 112, 3), (120, 125, 130), dtype=np.uint8)
        for cx in (31, 57, 83):
            cv2.circle(pink_dots, (cx, 33), 11, (250, 250, 250), -1)
            cv2.circle(pink_dots, (cx, 33), 9, (15, 15, 15), -1)
            cv2.circle(pink_dots, (cx, 33), 7, (140, 80, 235), -1)
        self.assertTrue(_is_three_dot_ellipsis_crop(pink_dots))

        # 2) 3 collinear evenly spaced solid white circles with dark outline on gray bg
        white_dots = np.full((68, 112, 3), (110, 115, 120), dtype=np.uint8)
        for cx in (31, 57, 83):
            cv2.circle(white_dots, (cx, 33), 9, (15, 15, 15), -1)
            cv2.circle(white_dots, (cx, 33), 7, (245, 245, 245), -1)
        self.assertTrue(_is_three_dot_ellipsis_crop(white_dots))

        # 3) Hollow digits '88', '888', '000' MUST return False
        for txt, scale, x0 in (("88", 1.5, 20), ("888", 1.25, 12), ("000", 1.25, 12)):
            img = np.full((68, 112, 3), (120, 125, 130), dtype=np.uint8)
            cv2.putText(img, txt, (x0, 50), cv2.FONT_HERSHEY_SIMPLEX, scale, (15, 15, 15), 8)
            cv2.putText(img, txt, (x0, 50), cv2.FONT_HERSHEY_SIMPLEX, scale, (245, 245, 245), 3)
            self.assertFalse(_is_three_dot_ellipsis_crop(img), f"Digit {txt!r} misclassified as ellipsis!")

    def test_fading_card_continuity_and_fade_tail_ghost_absorption(self):
        from autosub.core.color import ColorResult
        from autosub.timing.det_track import (
            _ActiveTrack,
            _same_track_match,
            absorb_fade_tail_ghosts,
        )

        cfg = load_profile("parako", orientation="vertical")
        norm_box = (0.34, 0.38, 0.65, 0.45)
        card_img = np.full((64, 192, 3), (242, 242, 242), dtype=np.uint8)
        cv2.putText(card_img, "KAGECHI", (12, 46), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (56, 14, 226), 4)
        faded_img = np.clip(card_img.astype(np.float32) * 0.65 + 40.0 * 0.35, 0, 255).astype(np.uint8)
        diff_img = np.full((64, 192, 3), (242, 242, 242), dtype=np.uint8)
        cv2.putText(diff_img, "OTHER", (28, 46), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (56, 14, 226), 4)

        g_orig = cv2.resize(cv2.cvtColor(card_img, cv2.COLOR_BGR2GRAY), (48, 16))
        g_fade = cv2.resize(cv2.cvtColor(faded_img, cv2.COLOR_BGR2GRAY), (48, 16))
        g_diff = cv2.resize(cv2.cvtColor(diff_img, cv2.COLOR_BGR2GRAY), (48, 16))
        h_orig = ((cv2.cvtColor(card_img, cv2.COLOR_BGR2GRAY) > 200).astype(np.uint8) * 255)
        h_orig = cv2.resize(h_orig, (48, 16))
        h_fade = np.zeros((16, 48), dtype=np.uint8)

        col_orig = ColorResult("#E20E38", (226, 14, 56), "core_fill", "card_red", 0.0, 348.0, 0.96)
        col_fade = ColorResult("#D5344A", (213, 52, 74), "core_fill", "card_red", 0.0, 352.0, 0.85)
        at = _ActiveTrack(
            track_id="t_7", kind="card", start_ms=6542, last_ms=8125,
            start_fidx=157, last_fidx=195, last_norm_box=norm_box,
            last_thumb=g_orig, last_halo=h_orig, color=col_orig, obs_count=10,
        )
        # Same card fading out & flipping kind card -> dialogue MUST continue the card track
        self.assertTrue(_same_track_match(at, norm_box, "dialogue", g_fade, h_fade, col_fade, cfg))
        # Different text flipping kind card -> dialogue MUST NOT match
        self.assertFalse(_same_track_match(at, norm_box, "dialogue", g_diff, h_fade, col_fade, cfg))

        # Fade-tail absorption: duplicate dialogue + garbled card tail absorbed into crisp card host
        t_card = Track("t_0007", "card", 6542, 8333, (0.344, 0.380, 0.643, 0.445), jp_text="カゲチヨ", ocr_conf=0.98, color_hex="#E20E38", obs_count=12)
        t_dup = Track("t_0011", "dialogue", 8167, 8542, (0.346, 0.382, 0.645, 0.448), jp_text="カゲチヨ", ocr_conf=0.97, color_hex="#D5344A", obs_count=3)
        t_ghost = Track("t_0013", "card", 8375, 8750, (0.350, 0.384, 0.647, 0.450), jp_text="力ゲチ习", ocr_conf=0.84, color_hex="#CC7566", obs_count=3)
        res = absorb_fade_tail_ghosts([t_card, t_dup, t_ghost])
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].kind, "card")
        self.assertEqual(res[0].jp_text, "カゲチヨ")
        self.assertEqual(res[0].start_ms, 6542)
        self.assertEqual(res[0].end_ms, 8750)
        self.assertEqual(res[0].obs_count, 18)

        # Two genuine long high-conf cards at the same bbox MUST both be kept
        c1 = Track("t_0001", "card", 1000, 3000, norm_box, jp_text="第1問", ocr_conf=0.98, obs_count=12)
        c2 = Track("t_0002", "card", 3100, 5000, norm_box, jp_text="第2問", ocr_conf=0.98, obs_count=12)
        res2 = absorb_fade_tail_ghosts([c1, c2])
        self.assertEqual(len(res2), 2)


class TestCycle3TimingAndDebrisFixes(unittest.TestCase):
    def test_contained_same_text_color_jitter_duplicate_merged(self):
        from autosub.timing.det_track import merge_split_same_text_tracks

        t_main = Track(
            "t_0110", "dialogue", 199960, 202250, (0.326, 0.874, 0.675, 1.0),
            jp_text="なんかヤダーー!!!", ocr_conf=0.98, color_hex="#ED1C33", color_mode="core_fill", obs_count=12,
        )
        t_jitter = Track(
            "t_0111", "dialogue", 201500, 201880, (0.325, 0.864, 0.736, 1.0),
            jp_text="なんかヤダーー!!!", ocr_conf=0.93, color_hex="#4EBDC8", color_mode="core_fill", obs_count=2,
        )
        res = merge_split_same_text_tracks([t_main, t_jitter])
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].color_hex, "#ED1C33")
        self.assertEqual(res[0].start_ms, 199960)
        self.assertEqual(res[0].end_ms, 202250)

    def test_horizontal_same_row_split_tracks_stitched_left_to_right(self):
        from autosub.timing.det_track import merge_horizontal_split_tracks

        t_l = Track(
            "t_0182", "dialogue", 336290, 340620, (0.276, 0.884, 0.473, 0.999),
            jp_text="…なんか、", ocr_conf=1.0, color_hex="#0619B9", color_mode="core_fill", obs_count=15,
        )
        t_r = Track(
            "t_0183", "dialogue", 336290, 340620, (0.472, 0.885, 0.726, 1.0),
            jp_text="物音がする？", ocr_conf=1.0, color_hex="#0619B9", color_mode="core_fill", obs_count=15,
        )
        res = merge_horizontal_split_tracks([t_r, t_l])
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].jp_text, "…なんか、物音がする？")
        self.assertEqual(res[0].bbox, (0.276, 0.884, 0.726, 1.0))

        # Different speaker color OR distant bubbles MUST stay separate
        t_diff_col = Track(
            "t_d1", "dialogue", 1000, 2000, (0.48, 0.885, 0.72, 1.0),
            jp_text="別の人", ocr_conf=1.0, color_hex="#ED1C33", color_mode="core_fill", obs_count=5,
        )
        t_diff_l = Track(
            "t_d2", "dialogue", 1000, 2000, (0.28, 0.885, 0.47, 1.0),
            jp_text="あっち", ocr_conf=1.0, color_hex="#0619B9", color_mode="core_fill", obs_count=5,
        )
        self.assertEqual(len(merge_horizontal_split_tracks([t_diff_l, t_diff_col])), 2)

        t_far = Track(
            "t_f2", "dialogue", 1000, 2000, (0.72, 0.885, 0.90, 1.0),
            jp_text="遠い", ocr_conf=1.0, color_hex="#0619B9", color_mode="core_fill", obs_count=5,
        )
        self.assertEqual(len(merge_horizontal_split_tracks([t_diff_l, t_far])), 2)

    def test_sequential_same_region_500ms_overlap_clipped_cleanly(self):
        from autosub.timing.det_track import snap_hard_cut_boundaries

        t_a = Track(
            "t_0146", "dialogue", 263750, 265120, (0.413, 0.880, 0.589, 1.0),
            jp_text="よかった", ocr_conf=1.0, color_hex="#A0FFFC", color_mode="core_fill",
        )
        t_b = Track(
            "t_0147", "dialogue", 264620, 266420, (0.397, 0.823, 0.617, 1.0),
            jp_text="なら", ocr_conf=0.97, color_hex="#A0FFFC", color_mode="core_fill",
        )
        res = snap_hard_cut_boundaries([t_a, t_b])
        self.assertEqual(res[0].end_ms, res[1].start_ms)
        self.assertEqual(res[0].end_ms, 265120)
        self.assertEqual(res[1].start_ms, 265120)

    def test_low_conf_latin_debris_filter_drops_hallucinations_but_keeps_common_words(self):
        from autosub.timing.det_track import _is_low_conf_latin_debris

        t_jp = Track("t1", "dialogue", 0, 2000, (0.2, 0.7, 0.8, 0.8), jp_text="お姉ちゃんやめて!", ocr_conf=0.98)
        t_an = Track("t2", "title", 670, 2080, (0.1, 0.4, 0.2, 0.5), jp_text="AN", ocr_conf=0.54)
        t_ugy = Track("t3", "dialogue", 500, 1000, (0.7, 0.3, 0.8, 0.4), jp_text="ugy", ocr_conf=0.66)
        t_ok = Track("t4", "dialogue", 500, 1000, (0.2, 0.7, 0.4, 0.8), jp_text="OK", ocr_conf=0.65)
        t_hi = Track("t5", "dialogue", 500, 1000, (0.2, 0.7, 0.4, 0.8), jp_text="UGS", ocr_conf=0.90)
        peers = [t_jp, t_an, t_ugy, t_ok, t_hi]
        self.assertTrue(_is_low_conf_latin_debris(t_an, peers))
        self.assertTrue(_is_low_conf_latin_debris(t_ugy, peers))
        self.assertFalse(_is_low_conf_latin_debris(t_ok, peers))
        self.assertFalse(_is_low_conf_latin_debris(t_hi, peers))


class TestCycle4HardeningAndUiAudit(unittest.TestCase):
    def test_secondary_ocr_rejects_diacritic_gibberish_and_low_conf_single_char_upgrade(self):
        from autosub.timing.det_track import _should_accept_secondary_ocr

        self.assertFalse(_should_accept_secondary_ocr("O", 0.34, "`ö", 0.65))
        self.assertFalse(_should_accept_secondary_ocr("O", 0.34, "`ü", 0.59))
        self.assertFalse(_should_accept_secondary_ocr("I", 0.37, "二", 0.83))
        self.assertTrue(_should_accept_secondary_ocr("材!", 0.49, "オラ!", 0.81))
        self.assertTrue(_should_accept_secondary_ocr("TEUPT", 0.60, "テスト", 0.78))
        self.assertTrue(_should_accept_secondary_ocr("I", 0.37, "死", 0.95))

    def test_tiny_concurrent_zero_prop_filter_drops_pushpins_keeps_real_numbers(self):
        from autosub.timing.det_track import _is_tiny_concurrent_zero_prop

        t_dlg = Track("t1", "dialogue", 30500, 32000, (0.20, 0.70, 0.80, 0.80), jp_text="分析済みなんだよ", ocr_conf=0.98)
        t_pins = Track("t2", "dialogue", 30880, 31620, (0.529, 0.789, 0.599, 0.829), jp_text="000", ocr_conf=0.93)
        t_real_num = Track("t3", "dialogue", 30880, 31620, (0.529, 0.789, 0.599, 0.829), jp_text="35000", ocr_conf=0.93)
        t_ellipsis = Track("t4", "dialogue", 30880, 31620, (0.529, 0.789, 0.599, 0.829), jp_text="…", ocr_conf=0.98)
        t_solo = Track("t5", "dialogue", 40000, 41000, (0.529, 0.789, 0.599, 0.829), jp_text="000", ocr_conf=0.93)
        peers = [t_dlg, t_pins, t_real_num, t_ellipsis, t_solo]
        self.assertTrue(_is_tiny_concurrent_zero_prop(t_pins, peers))
        self.assertFalse(_is_tiny_concurrent_zero_prop(t_real_num, peers))
        self.assertFalse(_is_tiny_concurrent_zero_prop(t_ellipsis, peers))
        self.assertFalse(_is_tiny_concurrent_zero_prop(t_solo, peers))

    def test_ui_serves_whisper_audit_panel_and_formats_flagged_tracks(self):
        import threading
        import urllib.request
        from autosub.core.audio_verify import AudioVerifyReport
        from autosub.ui_server import _build_audio_verify_ui_payload, create_ui_server

        t_ok = Track("t1", "dialogue", 0, 1000, (0.2, 0.7, 0.8, 0.8), jp_text="おはよう", ocr_conf=0.99, asr_status="match")
        t_mis = Track(
            "t2", "dialogue", 1000, 2000, (0.2, 0.7, 0.8, 0.8),
            jp_text="アイス", ocr_conf=0.92, asr_text="電子レンジ", asr_status="mismatch", asr_sim=0.10,
            note="[语音疑似画面道具字]",
        )
        t_sil = Track("t3", "dialogue", 2000, 2500, (0.2, 0.7, 0.8, 0.8), jp_text="…", ocr_conf=0.98, asr_status="silent")
        rep = AudioVerifyReport(
            enabled=True, model="large-v3", device="cuda", compute_type="float16",
            elapsed_sec=1.2, total_checked=3, matched=1, mismatched=1, silent=1,
            missed_segments=[{"start_ms": 5000, "end_ms": 6200, "text": "本当に？", "avg_logprob": -0.2}],
        )
        payload = _build_audio_verify_ui_payload([t_ok, t_mis, t_sil], rep)
        self.assertEqual(len(payload["flagged_tracks"]), 1)
        item = payload["flagged_tracks"][0]
        for k in ("id", "kind", "start_ms", "end_ms", "jp_text", "asr_text", "ocr_conf", "asr_sim", "note"):
            self.assertIn(k, item)
        self.assertEqual(item["jp_text"], "アイス")

        srv = create_ui_server(host="127.0.0.1", port=0)
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            html = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).read().decode("utf-8")
            self.assertIn('id="auditCard"', html)
            self.assertIn("renderAudioVerifyPanel", html)
            self.assertIn("seekPlayerToMs", html)
        finally:
            srv.shutdown()
            srv.server_close()


class TestCycle5AudioAndSeamFixes(unittest.TestCase):
    def test_horizontal_split_seam_overlap_dedups_duplicated_char(self):
        from autosub.timing.det_track import merge_horizontal_split_tracks

        t_l = Track(
            "t3", "dialogue", 1210, 2830, (0.1743, 0.6612, 0.5941, 0.7148),
            jp_text="いやあぶな、な", ocr_conf=0.95, color_hex="#16DBC6", color_mode="core_fill", obs_count=8,
        )
        t_r = Track(
            "t2", "dialogue", 1210, 2830, (0.5431, 0.6603, 0.8299, 0.7133),
            jp_text="なにこれ", ocr_conf=1.00, color_hex="#16DBC6", color_mode="core_fill", obs_count=8,
        )
        res = merge_horizontal_split_tracks([t_r, t_l])
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0].jp_text, "いやあぶな、なにこれ")

        # Non-overlapping adjacent boxes MUST NOT strip matching boundary characters
        a_l = Track("a1", "dialogue", 1000, 2000, (0.20, 0.66, 0.45, 0.71), jp_text="いい", ocr_conf=0.98, color_hex="#16DBC6", color_mode="core_fill", obs_count=5)
        a_r = Track("a2", "dialogue", 1000, 2000, (0.46, 0.66, 0.70, 0.71), jp_text="いの", ocr_conf=0.98, color_hex="#16DBC6", color_mode="core_fill", obs_count=5)
        res_adj = merge_horizontal_split_tracks([a_l, a_r])
        self.assertEqual(len(res_adj), 1)
        self.assertEqual(res_adj[0].jp_text, "いいいの")

    def test_audio_verify_skips_cleanly_on_video_without_audio_stream(self):
        from unittest import mock
        from autosub.core.audio_verify import verify_tracks_with_whisper

        t1 = Track("t1", "dialogue", 0, 1000, (0.2, 0.7, 0.8, 0.8), jp_text="テスト")
        fake_status = {
            "available": True, "device": "cpu", "compute_type": "int8",
            "cuda_available": False, "cached_models": [], "default_model": "small",
            "pyopenjtalk": False, "anime_whisper_available": False,
        }
        with mock.patch("autosub.core.audio_verify.probe_whisper_status", return_value=fake_status), \
             mock.patch("autosub.core.audio_verify._video_has_audio_stream", return_value=False):
            _, rep = verify_tracks_with_whisper("silent.mp4", [t1])
        self.assertFalse(rep.enabled)
        self.assertIn("不含音轨", rep.error)

    def test_anime_whisper_mismatch_recheck_rescues_anime_shout_and_keeps_prop(self):
        import sys
        from types import ModuleType, SimpleNamespace
        from unittest import mock
        from autosub.core.audio_verify import _recheck_mismatches_with_anime_whisper

        t_shout = Track(
            "t1", "dialogue", 18870, 19570, (0.2, 0.7, 0.8, 0.8),
            jp_text="まっず！？", asr_text="もっつ!全", asr_status="mismatch", asr_sim=0.33,
        )
        t_prop = Track(
            "t2", "dialogue", 630, 1000, (0.1, 0.3, 0.3, 0.4),
            jp_text="イス", asr_text="子レンジで", asr_status="mismatch", asr_sim=0.0,
            note="[语音疑似画面道具字]",
        )
        t_typo = Track(
            "t3", "dialogue", 3000, 3800, (0.2, 0.7, 0.8, 0.8),
            jp_text="力ゲチ习", asr_text="影千代", asr_status="mismatch", asr_sim=0.25,
        )
        reply_texts = iter(["まっぜぇ!?", "影千代"])

        class _StubModel:
            def transcribe(self, chunk, **_kw):
                return [SimpleNamespace(text=next(reply_texts))], None

        fake_fw = ModuleType("faster_whisper")
        fake_fw_audio = ModuleType("faster_whisper.audio")
        fake_fw_audio.decode_audio = lambda *_a, **_kw: np.zeros(16000 * 25, dtype=np.float32)  # type: ignore[attr-defined]
        with mock.patch.dict(sys.modules, {"faster_whisper": fake_fw, "faster_whisper.audio": fake_fw_audio}), \
             mock.patch("autosub.core.audio_verify._get_whisper_model", return_value=_StubModel()):
            rescued = _recheck_mismatches_with_anime_whisper(
                Path("dummy.mp4"), [t_shout, t_prop, t_typo],
                device="cuda", compute_type="float16", anime_dir=Path("dummy_aw"),
            )
        self.assertEqual(rescued, 1)
        self.assertEqual(t_shout.asr_status, "match")
        self.assertGreaterEqual(t_shout.asr_sim, 0.65)
        self.assertEqual(t_prop.asr_status, "mismatch")
        self.assertEqual(t_typo.asr_status, "mismatch")

    def test_review_regressions_all_critical_and_important_fixes(self):
        import json
        import sys
        from types import ModuleType, SimpleNamespace
        from unittest import mock
        from autosub.core.audio_verify import (
            AsrSegment,
            AsrWord,
            _discover_anime_whisper_dir,
            _discover_cached_whisper_models_map,
            _format_ts,
            _recheck_mismatches_with_anime_whisper,
            align_asr_to_tracks,
        )
        from autosub.core.video_io import RawFrameWindow
        from autosub.timing.det_track import (
            _frame_crop_is_same,
            absorb_fade_tail_ghosts,
            merge_horizontal_split_tracks,
            merge_split_same_text_tracks,
        )
        from autosub.translate.prompt_pack import export_web_prompt_pack

        # Finding #1: higher-obs/higher-conf contained track replaces low-obs/low-conf host
        t_bad = Track("t1", "dialogue", 1000, 3000, (0.2, 0.7, 0.8, 0.8), jp_text="すごい", ocr_conf=0.70, color_hex="#111111", color_mode="core_fill", obs_count=2)
        t_good = Track("t2", "dialogue", 1050, 2950, (0.2, 0.7, 0.8, 0.8), jp_text="すごい", ocr_conf=0.99, color_hex="#FF5566", color_mode="core_fill", obs_count=15)
        m1 = merge_split_same_text_tracks([t_bad, t_good])
        self.assertEqual(len(m1), 1)
        self.assertEqual(m1[0].color_hex, "#FF5566")
        self.assertAlmostEqual(m1[0].ocr_conf, 0.99)

        # Finding #2: 1px horizontal shake on white-halo subtitle MUST still match
        f1 = np.full((120, 320, 3), (80, 90, 100), dtype=np.uint8)
        cv2.putText(f1, "HELLO", (40, 80), cv2.FONT_HERSHEY_SIMPLEX, 2.0, (255, 255, 255), 10)
        cv2.putText(f1, "HELLO", (40, 80), cv2.FONT_HERSHEY_SIMPLEX, 2.0, (20, 20, 220), 4)
        f1_shift = np.roll(f1, 1, axis=1)
        win = RawFrameWindow(capacity=4)
        win.put_bgr(0, f1)
        win.put_bgr(1, f1_shift)
        box = (0.05, 0.15, 0.95, 0.90)
        self.assertTrue(_frame_crop_is_same(win, 1, win.crop_norm(0, box), box))

        # Finding #3: partial rescue count returned even if a later item raises
        s1 = Track("s1", "dialogue", 1000, 2000, (0.2, 0.7, 0.8, 0.8), jp_text="まっず！？", asr_text="もっつ", asr_status="mismatch", asr_sim=0.33)
        s2 = Track("s2", "dialogue", 3000, 4000, (0.2, 0.7, 0.8, 0.8), jp_text="おいおい", asr_text="違う", asr_status="mismatch", asr_sim=0.10)
        calls = {"n": 0}
        class _BoomAfterOne:
            def transcribe(self, chunk, **_kw):
                calls["n"] += 1
                if calls["n"] == 1:
                    return [SimpleNamespace(text="まっぜぇ!?")], None
                raise RuntimeError("CUDA OOM")
        fake_fw = ModuleType("faster_whisper")
        fake_fw_audio = ModuleType("faster_whisper.audio")
        fake_fw_audio.decode_audio = lambda *_a, **_kw: np.zeros(16000 * 10, dtype=np.float32)  # type: ignore[attr-defined]
        with mock.patch.dict(sys.modules, {"faster_whisper": fake_fw, "faster_whisper.audio": fake_fw_audio}), \
             mock.patch("autosub.core.audio_verify._get_whisper_model", return_value=_BoomAfterOne()):
            # Calls CPU fallback once for s2 and still safely returns partial rescue count 1
            rescued = _recheck_mismatches_with_anime_whisper(
                Path("d.mp4"), [s1, s2], device="cuda", compute_type="float16", anime_dir=Path("aw"),
            )
        self.assertEqual(rescued, 1)
        self.assertEqual(s1.asr_status, "match")

        # Finding #4: anime-whisper excluded from primary cached_models map
        with tempfile.TemporaryDirectory() as td:
            app_root = Path(td)
            aw_dir = app_root / "models" / "whisper" / "anime-whisper"
            aw_dir.mkdir(parents=True)
            (aw_dir / "model.bin").write_bytes(b"ok")
            with mock.patch("autosub.core.audio_verify.get_app_root", return_value=app_root):
                self.assertNotIn("anime-whisper", _discover_cached_whisper_models_map())
                self.assertEqual(_discover_anime_whisper_dir(), aw_dir)

        # Finding #5: sequential high-conf quiz cards kept separate
        c1 = Track("c1", "card", 1000, 3000, (0.2, 0.3, 0.8, 0.4), jp_text="第1問", ocr_conf=0.99, obs_count=12)
        c2 = Track("c2", "card", 3050, 3550, (0.2, 0.3, 0.8, 0.4), jp_text="第2問", ocr_conf=0.94, obs_count=5)
        self.assertEqual(len(absorb_fade_tail_ghosts([c1, c2])), 2)

        # Finding #6: Rule A does NOT silence a 10s card with only 250ms dialogue overlap
        card10 = Track("k1", "title", 0, 10000, (0.2, 0.1, 0.8, 0.2), jp_text="超長いタイトル", ocr_conf=0.98)
        dlg_tail = Track("d1", "dialogue", 9750, 10500, (0.2, 0.8, 0.8, 0.9), jp_text="はい", ocr_conf=0.98)
        ws = [AsrWord(1000, 5000, "全然違う話し声だよ", 0.95), AsrWord(9750, 10500, "はい", 0.95)]
        align_asr_to_tracks([card10, dlg_tail], ws, [AsrSegment(1000, 5000, "全然違う話し声だよ", -0.1, 0.05)])
        self.assertEqual(card10.asr_status, "mismatch")

        # Finding #8: Horizontal notes enforce clique concurrency & left-side single note stays \an7
        cfg_h = load_profile("hunxue_wanshiwu", orientation="horizontal")
        meta_h = VideoMeta("x.mp4", 1920, 1080, 24.0, 1500, 60000)
        n_hdr = Track("n0", "note", 0, 60000, (0.10, 0.10, 0.40, 0.15), jp_text="ヘッダー", cn_text="标题")
        n_s1 = Track("n1", "note", 1000, 5000, (0.10, 0.17, 0.40, 0.22), jp_text="一", cn_text="第一条")
        n_s2 = Track("n2", "note", 10000, 15000, (0.10, 0.24, 0.40, 0.29), jp_text="二", cn_text="第二条")
        layout_tracks([n_hdr, n_s1, n_s2], meta_h, cfg_h)
        # Sequential non-concurrent n_s1 & n_s2 must not chain into one giant stack
        self.assertLess(abs(n_s2.pos_y - n_s1.pos_y), 120)

        n_left = Track("nl", "note", 1000, 4000, (0.05, 0.20, 0.30, 0.25), jp_text="左メモ", cn_text="左侧备注文本很长")
        layout_tracks([n_left], meta_h, cfg_h)
        self.assertEqual(n_left.alignment, 7)

        # Finding #9: 3 overlapping horizontal fragments dedup cleanly across full accumulated text
        h1 = Track("h1", "dialogue", 1000, 2000, (0.10, 0.80, 0.40, 0.86), jp_text="ああいい", ocr_conf=0.98, color_hex="#FFFFFF", color_mode="uncolored", obs_count=5)
        h2 = Track("h2", "dialogue", 1000, 2000, (0.35, 0.80, 0.60, 0.86), jp_text="いいう", ocr_conf=0.98, color_hex="#FFFFFF", color_mode="uncolored", obs_count=5)
        h3 = Track("h3", "dialogue", 1000, 2000, (0.55, 0.80, 0.85, 0.86), jp_text="いうえ", ocr_conf=0.98, color_hex="#FFFFFF", color_mode="uncolored", obs_count=5)
        hm = merge_horizontal_split_tracks([h1, h2, h3])
        self.assertEqual(len(hm), 1)
        self.assertEqual(hm[0].jp_text, "ああいいうえ")

        # Finding #11: timestamp rounding overflow fixed
        self.assertEqual(_format_ts(59996), "01:00.00")

        # Prompt pack omits unrelated ASR hint on prop-tagged tracks
        t_prop = Track("tp", "dialogue", 100, 500, (0.1, 0.3, 0.3, 0.4), jp_text="アイス", asr_text="電子レンジ", asr_status="mismatch", note="[语音疑似画面道具字]")
        pack = export_web_prompt_pack([t_prop], load_profile("universal"))
        arr = json.loads(pack.split("待翻译字幕 JSON：\n```json\n", 1)[1].split("\n```", 1)[0])
        self.assertNotIn("asr", arr[0])


class TestBlind30M1Fixes(unittest.TestCase):
    def test_pale_cyan_with_white_outer_halo_stays_core_fill(self):
        crop = _make_outlined_glyph_crop(
            fill_rgb=hex_to_rgb("#9DDAEF"),
            inner_rgb=hex_to_rgb("#9DDAEF"),
            outer_rgb=(255, 255, 255),
            bg_rgb=(120, 140, 180),
            size=(110, 320),
        )
        res = extract_subtitle_color(crop, DetBox(0, 0, 320, 110), [])
        self.assertEqual(res.mode, "core_fill", f"Pale cyan inverted to white_core_ring: {res}")

    def test_colored_text_on_white_card_stays_core_fill(self):
        crop = np.full((100, 300, 3), (250, 250, 250), dtype=np.uint8)
        for x in (30, 100, 170, 240):
            cv2.rectangle(crop, (x, 22), (x + 42, 78), (60, 120, 220), -1)
        res = extract_subtitle_color(crop, DetBox(0, 0, 300, 100), [])
        self.assertNotEqual(res.mode, "white_core_ring", f"Colored text on white card misclassified: {res}")

    def test_embed_multiborder_zero_duplicate_3c_and_trailing_amp(self):
        import tempfile
        cfg = load_profile("parako", orientation="vertical")
        meta = VideoMeta("x.mp4", 1080, 1920, 24.0, 240, 10000)
        t = Track("t_0001", "dialogue", 0, 2000, (0.2, 0.7, 0.8, 0.78), jp_text="テスト", cn_text="测试", color_hex="#0619B9", color_mode="white_core_ring", speaker_style="角色1#正文#1")
        with tempfile.TemporaryDirectory() as td:
            m_ass = Path(td) / "m.ass"
            f_ass = Path(td) / "f.ass"
            write_master_ass([t], meta, cfg, m_ass)
            embed_multiborder(m_ass, cfg, f_ass)
            txt = f_ass.read_text(encoding="utf-8-sig")
            l1 = [ln for ln in txt.splitlines() if "L1_base" in ln][0]
            l2 = [ln for ln in txt.splitlines() if "L2_outer" in ln][0]
            self.assertIn(r"\3c&H00B91906&", l1)
            self.assertEqual(l2.count(r"\3c"), 1, f"Duplicate \\3c in L2_outer: {l2}")

    def test_whisper_bgm_segment_keep_rule(self):
        from autosub.core.audio_verify import _should_keep_asr_segment
        # High-confidence BGM-backed speech (0ASi12TNMZE: 0.73/-0.13, KTcYJAZZV3E: 0.82/-0.20) MUST be kept
        self.assertTrue(_should_keep_asr_segment(0.73, -0.13))
        self.assertTrue(_should_keep_asr_segment(0.82, -0.20))
        # Genuine silence / low-logprob noise MUST be dropped
        self.assertFalse(_should_keep_asr_segment(0.90, -0.85))
        self.assertFalse(_should_keep_asr_segment(0.75, -0.80))
        self.assertFalse(_should_keep_asr_segment(0.10, -1.20))


class TestBlind30M2Fixes(unittest.TestCase):
    def test_pure_num_timer_and_debris_punct_regex(self):
        from autosub.timing.det_track import _PURE_NUM_RE, _PURE_DEBRIS_PUNCT_RE
        for s in ("04:23", "4:22", "01:10", "04:23 5879", "100%"):
            self.assertTrue(_PURE_NUM_RE.match(s), s)
        for s in (".", "..", "#", "-"):
            self.assertTrue(_PURE_DEBRIS_PUNCT_RE.match(s), s)
        for keep in ("…", "...", "！？", "?", "！"):
            self.assertFalse(_PURE_DEBRIS_PUNCT_RE.match(keep), keep)

    def test_dot_digit_prop_filter(self):
        from autosub.timing.det_track import _is_tiny_concurrent_zero_prop
        host = Track("h", "dialogue", 7800, 9000, (0.10, 0.70, 0.90, 0.79), jp_text="ちゃんと食べなさい!")
        p1 = Track("p1", "dialogue", 7917, 8125, (0.354, 0.612, 0.488, 0.647), jp_text=".88.")
        p2 = Track("p2", "dialogue", 7958, 8667, (0.366, 0.610, 0.489, 0.644), jp_text="..8.")
        self.assertTrue(_is_tiny_concurrent_zero_prop(p1, [host, p1, p2]))
        self.assertTrue(_is_tiny_concurrent_zero_prop(p2, [host, p1, p2]))

    def test_scrolling_feed_dedup_collapses_chain(self):
        from autosub.timing.det_track import dedup_scrolling_feed_tracks
        chain = [
            Track("c1", "dialogue", 256500, 259000, (0.333, 0.807, 0.578, 0.844), jp_text="出口を探しながら、見つけたことが"),
            Track("c2", "dialogue", 259067, 261400, (0.333, 0.721, 0.579, 0.763), jp_text="出口を探しながら、見つけたことが"),
            Track("c3", "note", 265633, 267200, (0.333, 0.389, 0.578, 0.427), jp_text="出口を探しながら、見つけたことが"),
            Track("c4", "note", 267300, 269767, (0.332, 0.219, 0.579, 0.263), jp_text="出口を探しながら、見つけたことが"),
            Track("c5", "dialogue", 269833, 271733, (0.333, 0.120, 0.579, 0.177), jp_text="出口を探しながら、見つけたことが"),
        ]
        out = dedup_scrolling_feed_tracks(chain)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].id, "c1")

    def test_card_dialogue_flicker_merge_and_occluded_fragment_absorb(self):
        from autosub.timing.det_track import absorb_occluded_board_fragments, merge_split_same_text_tracks
        t1 = Track("t1", "dialogue", 21958, 22292, (0.181, 0.624, 0.810, 0.695), jp_text="チーズバーガー2つ", ocr_conf=1.0)
        t2 = Track("t2", "card", 22125, 23958, (0.180, 0.616, 0.834, 0.704), jp_text="チーズバーガー2つ", ocr_conf=0.99)
        t3 = Track("t3", "dialogue", 23792, 24167, (0.189, 0.626, 0.808, 0.690), jp_text="チーズバーガー2つ", ocr_conf=1.0)
        merged = merge_split_same_text_tracks([t1, t2, t3])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].kind, "dialogue")

        board = Track("b", "dialogue", 9750, 11290, (0.30, 0.16, 0.70, 0.22), jp_text="鍋に具は？")
        remnant = Track("r", "dialogue", 11290, 13200, (0.45, 0.16, 0.55, 0.22), jp_text="具")
        bubble = Track("u", "dialogue", 11290, 12250, (0.20, 0.60, 0.80, 0.68), jp_text="「肉！」")
        kept = absorb_occluded_board_fragments([board, remnant, bubble])
        self.assertEqual([t.id for t in kept], ["b", "u"])

    def test_promote_horizontal_static_top_banner_and_fingerprint_prop_guards(self):
        from autosub.timing.det_track import promote_horizontal_static_top_banners
        from autosub.timing.track_classifier import filter_tracks_by_fingerprint
        banner = Track("bn", "dialogue", 209917, 226375, (0.306, 0.034, 0.984, 0.109), jp_text="新曲配信中")
        d1 = Track("d1", "dialogue", 210667, 211417, (0.40, 0.75, 0.93, 0.98), jp_text="くらくらくら")
        d2 = Track("d2", "dialogue", 214292, 215542, (0.12, 0.71, 0.86, 0.98), jp_text="歌にしちゃお")
        promote_horizontal_static_top_banners([banner, d1, d2], is_vertical=False)
        self.assertEqual(banner.kind, "note")

        cfg = load_profile("hunxue_wanshiwu", orientation="vertical")
        base_dlgs = [
            Track(f"m{i}", "dialogue", i * 1000, i * 1000 + 900, (0.20, 0.65, 0.80, 0.73), jp_text=f"正常なセリフ{i}", ocr_conf=0.98)
            for i in range(6)
        ]
        prop_small = Track("ps", "dialogue", 1000, 1900, (0.535, 0.483, 0.605, 0.506), jp_text="にんじん", ocr_conf=0.91)
        prop_narrow = Track("pn", "dialogue", 2000, 5000, (0.288, 0.667, 0.319, 0.728), jp_text="心S", ocr_conf=0.87)
        prop_offband = Track("po", "dialogue", 3000, 3900, (0.371, 0.517, 0.661, 0.572), jp_text="SoftCreen", ocr_conf=0.93)
        kept, dropped = filter_tracks_by_fingerprint(base_dlgs + [prop_small, prop_narrow, prop_offband], cfg)
        ids = {t.id for t in kept}
        self.assertEqual(dropped, 3)
        self.assertFalse({"ps", "pn", "po"} & ids)


class TestBlind30M3LayoutFixes(unittest.TestCase):
    def test_horizontal_pairwise_collision_and_upper_note_clamp(self):
        cfg_h = load_profile("hunxue_wanshiwu", orientation="horizontal")
        meta_h = VideoMeta("x.mp4", 1920, 1080, 24.0, 2400, 100000)

        # Two concurrent bottom dialogues must not collide vertically
        d1 = Track("d1", "dialogue", 1000, 4000, (0.20, 0.78, 0.80, 0.86), jp_text="上の行", cn_text="上面台词")
        d2 = Track("d2", "dialogue", 1000, 4000, (0.20, 0.84, 0.80, 0.92), jp_text="下の行", cn_text="下面台词")
        layout_tracks([d1, d2], meta_h, cfg_h)
        step = int(round(cfg_h.style_main.font_size * 1.18))
        self.assertLessEqual(d1.pos_y, d2.pos_y - step)

        # Top banner note and bottom lyric dialogue stay cleanly separated
        bn = Track("bn", "note", 5000, 20000, (0.30, 0.04, 0.95, 0.11), jp_text="配信中", cn_text="各大平台上线中")
        ly = Track("ly", "dialogue", 6000, 8000, (0.20, 0.76, 0.80, 0.96), jp_text="歌うよ", cn_text="一起唱吧")
        layout_tracks([bn, ly], meta_h, cfg_h)
        self.assertLess(bn.pos_y, 200)
        self.assertGreater(ly.pos_y, 650)

        # Upper stacked Q&A note group must stay clamped above mid-screen faces (<= 56% height)
        n1 = Track("n1", "note", 30000, 40000, (0.25, 0.22, 0.75, 0.30), jp_text="質問1", cn_text="第一个问题\n第二行")
        n2 = Track("n2", "note", 30000, 40000, (0.25, 0.32, 0.75, 0.44), jp_text="質問2", cn_text="第二个问题\n第四行")
        layout_tracks([n1, n2], meta_h, cfg_h)
        n_step = int(round(cfg_h.style_note.font_size * 1.05))
        max_bot = max(
            (t.pos_y + (t.cn_text.count("\n") + 1) * n_step) if t.alignment in (7, 8, 9) else t.pos_y
            for t in (n1, n2)
        )
        self.assertLessEqual(max_bot, int(round(0.56 * 1080)) + 10)


class TestBlind30M4TranslateFixes(unittest.TestCase):
    def test_detect_batch_shift_catches_5tlcn_pattern(self):
        from autosub.translate.api_translator import _detect_batch_shift
        batch = [
            Track("t_0288", "dialogue", 0, 1000, (0, 0.7, 1, 0.8), jp_text="え？"),
            Track("t_0289", "dialogue", 1000, 2000, (0, 0.7, 1, 0.8), jp_text="どういうこと？"),
            Track("t_0290", "dialogue", 2000, 3000, (0, 0.7, 1, 0.8), jp_text="あなたたちは"),
            Track("t_0291", "dialogue", 3000, 4000, (0, 0.7, 1, 0.8), jp_text="この大食いトーナメントを通じて"),
            Track("t_0292", "dialogue", 4000, 5000, (0, 0.7, 1, 0.8), jp_text="さらに固く、何者にも引き裂けない"),
            Track("t_0293", "dialogue", 5000, 6000, (0, 0.7, 1, 0.8), jp_text="強い絆を手に入れました!"),
        ]
        shifted_map = {
            "t_0288": ("诶？", ""),
            "t_0289": ("这是什么意思？", ""),
            "t_0290": ("你们通过这场大胃王锦标赛", ""),
            "t_0291": ("获得了更加坚固的", ""),
            "t_0292": ("强力羁绊！", ""),
        }
        self.assertTrue(_detect_batch_shift(batch, shifted_map))
        clean_map = {
            "t_0288": ("诶？", ""),
            "t_0289": ("这是什么意思？", ""),
            "t_0290": ("你们", ""),
            "t_0291": ("通过这场大胃王锦标赛", ""),
            "t_0292": ("更加坚固、谁也无法拆散", ""),
            "t_0293": ("获得了强力羁绊！", ""),
        }
        self.assertFalse(_detect_batch_shift(batch, clean_map))

    def test_find_quality_defects_and_cross_batch_term_lock(self):
        import httpx
        from autosub.translate.api_translator import _collect_recurring_terms, _find_quality_defects, translate_tracks
        t1 = Track("t_0001", "dialogue", 0, 1000, (0, 0.7, 1, 0.8), jp_text="いやあ余裕かなって")
        t2 = Track("t_0002", "dialogue", 1000, 2000, (0, 0.7, 1, 0.8), jp_text="困らせるのに？")
        t3 = Track("t_0003", "dialogue", 2000, 3000, (0, 0.7, 1, 0.8), jp_text="食べられるって")
        t4 = Track("t_0004", "dialogue", 3000, 4000, (0, 0.7, 1, 0.8), jp_text="ママが前言ってた！")
        bad_mp = {
            "t_0001": ("いやあ余裕かなって", ""),
            "t_0002": ("让人困扰のに？", ""),
            "t_0003": ("妈妈以前是这么说的", ""),
            "t_0004": ("妈妈以前是这么说的", ""),
        }
        defects = [t.id for t in _find_quality_defects([t1, t2, t3, t4], bad_mp)]
        self.assertEqual(defects, ["t_0001", "t_0002", "t_0004"])

        # Cross-batch term lock extracts recurring katakana/titles and injects term_refs in batch 2
        cfg = load_profile("universal")
        cfg.translation.batch_size = 2
        tracks = [
            Track("t_0001", "dialogue", 0, 1000, (0, 0.7, 1, 0.8), jp_text="ミユウが来たよ"),
            Track("t_0002", "dialogue", 1000, 2000, (0, 0.7, 1, 0.8), jp_text="『テイペンサバイバー』やろう"),
            Track("t_0003", "dialogue", 2000, 3000, (0, 0.7, 1, 0.8), jp_text="ミユウも『テイペンサバイバー』好き"),
            Track("t_0004", "dialogue", 3000, 4000, (0, 0.7, 1, 0.8), jp_text="よし行こう"),
        ]
        terms = _collect_recurring_terms(tracks, cfg.translation.glossary)
        self.assertIn("ミユウ", terms)
        self.assertIn("『テイペンサバイバー』", terms)

        seen_prompts: list[str] = []

        def handler(req: httpx.Request) -> httpx.Response:
            import json as _json
            body = _json.loads(req.content.decode("utf-8"))
            txt = body["contents"][0]["parts"][0]["text"]
            seen_prompts.append(txt)
            if "t_0003" in txt:
                reply = '```json\n[{"id":"t_0003","cn":"美羽也喜欢《企鹅幸存者》","note":""},{"id":"t_0004","cn":"好出发吧","note":""}]\n```'
            else:
                reply = '```json\n[{"id":"t_0001","cn":"美羽来了哦","note":""},{"id":"t_0002","cn":"来玩《企鹅幸存者》吧","note":""}]\n```'
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": reply}]}}]})

        cli = httpx.Client(transport=httpx.MockTransport(handler))
        translate_tracks(tracks, cfg, provider="gemini_free", api_key="TEST_KEY_8LVA", discover_models=False, http_client=cli)
        self.assertGreaterEqual(len(seen_prompts), 2)
        self.assertIn("本片前文已出现的专名/人名译法参考", seen_prompts[1])
        self.assertIn("ミユウ", seen_prompts[1])
        self.assertIn("『テイペンサバイバー』", seen_prompts[1])

    def test_flag_chan_glossary_disambiguates_hametsu(self):
        fc = load_profile("flag_chan")
        self.assertEqual(fc.translation.glossary.get("破滅くん"), "破灭君")
        self.assertEqual(fc.translation.glossary.get("はめっちゃん"), "破灭酱")
        self.assertEqual(fc.translation.glossary.get("レーちゃん"), "恋酱")
        self.assertIn("严禁把毁灭Flag反译成「前辈」", fc.translation.style_instructions)

    def test_assign_direct_sample_colors_promotes_dark_wcr_cluster(self):
        from autosub.core.color import assign_direct_sample_colors
        t1 = Track("t_1", "dialogue", 0, 1000, (0, 0.7, 1, 0.8), jp_text="a", color_hex="#0918B7", color_mode="white_core_ring")
        t2 = Track("t_2", "dialogue", 1000, 2000, (0, 0.7, 1, 0.8), jp_text="b", color_hex="#0A19B8", color_mode="core_fill")
        t3 = Track("t_3", "dialogue", 2000, 3000, (0, 0.7, 1, 0.8), jp_text="c", color_hex="#0817B6", color_mode="core_fill")
        # Bright cluster with one stray white_core_ring vote must NOT promote siblings
        b1 = Track("t_4", "dialogue", 3000, 4000, (0, 0.7, 1, 0.8), jp_text="d", color_hex="#F28BB5", color_mode="white_core_ring")
        b2 = Track("t_5", "dialogue", 4000, 5000, (0, 0.7, 1, 0.8), jp_text="e", color_hex="#F38CB6", color_mode="core_fill")
        assign_direct_sample_colors([t1, t2, t3, b1, b2])
        self.assertEqual(t1.color_mode, "white_core_ring")
        self.assertEqual(t2.color_mode, "white_core_ring")
        self.assertEqual(t3.color_mode, "white_core_ring")
        self.assertEqual(b2.color_mode, "core_fill")
        # Single stray white_core_ring outlier in a 10-track dark cluster must NOT promote siblings
        outlier_dark = [
            Track(f"d_{i}", "dialogue", i * 1000, (i + 1) * 1000, (0, 0.7, 1, 0.8), jp_text="x",
                  color_hex="#0918B7", color_mode=("white_core_ring" if i == 0 else "core_fill"))
            for i in range(10)
        ]
        assign_direct_sample_colors(outlier_dark)
        self.assertEqual(outlier_dark[1].color_mode, "core_fill")

    def test_white_card_hollow_glyphs_stay_core_fill(self):
        import cv2
        import numpy as np
        from autosub.core.color import _extract_interior_pixels
        # Pure white card with 3 hollow dark-blue squares (simulating 口口口 / OOO counter-holes)
        img = np.full((48, 160, 3), 255, dtype=np.uint8)
        for x0 in (18, 66, 114):
            cv2.rectangle(img, (x0, 10), (x0 + 28, 38), (183, 24, 9), 5)  # BGR #0918B7
        ext = _extract_interior_pixels(img)
        self.assertIsNotNone(ext)
        self.assertFalse(ext[2])

    def test_dedup_scrolling_feed_ignores_wide_dialogue_peer(self):
        from autosub.timing.det_track import dedup_scrolling_feed_tracks
        long_note = Track("n_1", "note", 0, 6000, (0.05, 0.30, 0.35, 0.35), jp_text="注釈ラベル")
        wide_dlg = Track("d_1", "dialogue", 2500, 4500, (0.05, 0.32, 0.90, 0.39), jp_text="長いセリフだよ")
        dedup_scrolling_feed_tracks([long_note, wide_dlg])
        self.assertEqual(long_note.end_ms, 6000)

    def test_record_terms_skips_meta_note_poisoning(self):
        import httpx
        from autosub.translate.api_translator import translate_tracks
        cfg = load_profile("universal")
        cfg.translation.batch_size = 2
        tracks = [
            Track("t_0001", "dialogue", 0, 1000, (0, 0.7, 1, 0.8), jp_text="ミユウが来たよ"),
            Track("t_0002", "dialogue", 1000, 2000, (0, 0.7, 1, 0.8), jp_text="行こう"),
            Track("t_0003", "dialogue", 2000, 3000, (0, 0.7, 1, 0.8), jp_text="ミユウすごい"),
            Track("t_0004", "dialogue", 3000, 4000, (0, 0.7, 1, 0.8), jp_text="やったね"),
        ]
        seen_prompts: list[str] = []
        call_n = {"n": 0}
        def handler(req: httpx.Request) -> httpx.Response:
            import json as _json
            body = _json.loads(req.content.decode("utf-8"))
            txt = body["contents"][0]["parts"][0]["text"]
            seen_prompts.append(txt)
            call_n["n"] += 1
            if "t_0003" in txt:
                reply = '```json\n[{"id":"t_0003","cn":"美羽好厉害","note":""},{"id":"t_0004","cn":"太好了","note":""}]\n```'
            else:
                # Batch 1 + quality defect retry both return meta-note leak for t_0001
                reply = '```json\n[{"id":"t_0001","cn":"（注：此条对应原片逻辑，修正asr误读）","note":""},{"id":"t_0002","cn":"走吧","note":""}]\n```'
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": reply}]}}]})
        cli = httpx.Client(transport=httpx.MockTransport(handler))
        translate_tracks(tracks, cfg, provider="gemini_free", api_key="TEST_KEY_8LVA", discover_models=False, http_client=cli)
        # Batch 2 prompt must NOT contain poisoned meta-note as term reference
        b2_prompts = [p for p in seen_prompts if "t_0003" in p]
        self.assertTrue(b2_prompts)
        self.assertNotIn("修正asr误读", b2_prompts[0])

    def test_polish_cn_text_strips_llm_meta_note(self):
        from autosub.translate.api_translator import _polish_cn_text
        raw = "这就是原话的意思！（注：此条对应原片逻辑，修正asr误读）"
        self.assertEqual(_polish_cn_text(raw, "dialogue"), "这就是原话的意思！")
        self.assertEqual(_polish_cn_text("（译注: 修正原文逻辑）你好。", "dialogue"), "你好")

    def test_find_quality_defects_flags_meta_note_and_jp_only_kanji(self):
        from autosub.translate.api_translator import _find_quality_defects
        t1 = Track("t_1", "dialogue", 0, 1000, (0, 0.7, 1, 0.8), jp_text="そういうことだよ")
        t2 = Track("t_2", "note", 1000, 2000, (0, 0.1, 1, 0.2), jp_text="好評配信中！")
        t3 = Track("t_3", "dialogue", 2000, 3000, (0, 0.7, 1, 0.8), jp_text="行くぞ")
        mp = {
            "t_1": ("就是这样（注：此条对应原片逻辑，修正asr误读）", ""),
            "t_2": ("好評配信中！", ""),
            "t_3": ("走吧", ""),
        }
        self.assertEqual([t.id for t in _find_quality_defects([t1, t2, t3], mp)], ["t_1", "t_2"])

    def test_light_outline_extraction_and_black_core_ring(self):
        import cv2
        import numpy as np
        from autosub.core.color import extract_track_color_multiframe
        # Dark-blue fill enclosed by ice-white outline on sky background (Delai pattern)
        img = np.full((64, 220, 3), (225, 195, 145), dtype=np.uint8)  # light sky BGR
        cv2.putText(img, "DELAI", (18, 48), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (255, 237, 219), 11, cv2.LINE_AA)
        cv2.putText(img, "DELAI", (18, 48), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (183, 24, 9), 5, cv2.LINE_AA)
        res = extract_track_color_multiframe([img, img], [])
        self.assertIsNotNone(res)
        self.assertEqual(res.mode, "light_outline")
        self.assertTrue(res.outline_hex.startswith("#"))
        self.assertGreater(int(res.outline_hex[1:3], 16), 200)

        # Pure dark-outlined vivid yellow fill on bright sky (must stay core_fill with dark outline)
        img_d = np.full((64, 220, 3), (200, 180, 150), dtype=np.uint8)
        cv2.putText(img_d, "FLAG", (24, 48), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (10, 10, 10), 12, cv2.LINE_AA)
        cv2.putText(img_d, "FLAG", (24, 48), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (40, 235, 250), 5, cv2.LINE_AA)
        res_d = extract_track_color_multiframe([img_d, img_d], [])
        self.assertIsNotNone(res_d)
        self.assertEqual(res_d.mode, "core_fill")
        self.assertLess(int(res_d.outline_hex[1:3], 16), 90)

        # Black-core + vivid red ring on neutral gray background
        img_b = np.full((64, 180, 3), (150, 150, 150), dtype=np.uint8)
        for x0 in (20, 74, 128):
            cv2.rectangle(img_b, (x0, 14), (x0 + 34, 50), (30, 30, 230), 6)  # red ring BGR
            cv2.rectangle(img_b, (x0 + 4, 18), (x0 + 30, 46), (15, 15, 15), -1)  # black core
        res_b = extract_track_color_multiframe([img_b], [])
        self.assertIsNotNone(res_b)
        self.assertEqual(res_b.mode, "black_core_ring")

    def test_ensure_readable_outline_and_cluster_parity(self):
        from autosub.core.color import cluster_speaker_colors, ensure_readable_outline
        self.assertEqual(ensure_readable_outline("#0918B7", "#34240F"), "#E8F2FF")
        self.assertEqual(ensure_readable_outline("#FFFFFF", "#F8F8F8"), "#1A1A1A")
        self.assertEqual(ensure_readable_outline("#0918B7", "#DBEDFF"), "#DBEDFF")

        # cluster_speaker_colors must mirror light_outline + outline_hex stabilization + colored note sync
        tracks = [
            Track("t_1", "dialogue", 0, 1000, (0, 0.7, 1, 0.8), jp_text="a", color_hex="#0918B7", color_mode="light_outline", outline_hex="#DBEDFF"),
            Track("t_2", "dialogue", 1000, 2000, (0, 0.7, 1, 0.8), jp_text="b", color_hex="#0A19B6", color_mode="core_fill"),
            Track("t_3", "note", 2000, 3000, (0, 0.3, 1, 0.4), jp_text="c", color_hex="#0918B7", color_mode="core_fill", asr_status="match"),
        ]
        cluster_speaker_colors(tracks)
        self.assertEqual(tracks[1].color_mode, "light_outline")
        self.assertEqual(tracks[1].outline_hex, "#DBEDFF")
        self.assertEqual(tracks[2].kind, "note")
        self.assertEqual(tracks[2].color_mode, "light_outline")
        self.assertEqual(tracks[2].outline_hex, "#DBEDFF")

    def test_ass_note_preserves_speaker_color_and_tracks_json_roundtrip(self):
        from autosub.bridge.player_api import export_tracks_json, load_tracks_json
        cfg = load_profile("hunxue_wanshiwu")
        meta = VideoMeta("x.mp4", 1080, 1920, 30.0, 900, 30000)
        t_dlg = Track(
            "t_0001", "dialogue", 0, 1000, (0.2, 0.7, 0.8, 0.8),
            speaker_style="角色1#正文#1", color_hex="#0918B7", color_mode="core_fill",
            outline_hex="#34240F", jp_text="テスト", cn_text="测试",
        )
        t_note_spk = Track(
            "t_0002", "note", 1000, 2000, (0.1, 0.3, 0.6, 0.4),
            speaker_style="原文同色#正文#1", color_hex="#EB0118", color_mode="core_fill",
            outline_hex="#330000", jp_text="もしかして", cn_text="难道说", asr_status="match", color_conf=0.92,
        )
        t_note_white = Track(
            "t_0003", "note", 2000, 3000, (0.1, 0.1, 0.6, 0.2),
            speaker_style="原文同色#正文#1", color_hex="#FFFFFF", color_mode="uncolored",
            jp_text="質問", cn_text="提问",
        )
        with tempfile.TemporaryDirectory() as td:
            m_ass = write_master_ass([t_dlg, t_note_spk, t_note_white], meta, cfg, Path(td) / "out.master.ass")
            txt = m_ass.read_text(encoding="utf-8-sig")
            # Dark-blue fill with dark-brown outline must be rescued by readability guard!
            self.assertIn("Style: 角色1#正文#1,", txt)
            self.assertIn("&H00FFF2E8", txt)  # #E8F2FF in ASS BGR
            # Spoken colored note must retain red inline fill + dark outline
            self.assertIn("\\1c&H001801EB&\\3c&H00000033&", txt)
            # Plain white note must NOT get colored override
            note_lines = [l for l in txt.splitlines() if "t_0003|note" in l]
            self.assertEqual(len(note_lines), 1)
            self.assertNotIn("\\1c", note_lines[0])
            # tracks.json roundtrip preserves outline_hex / halo_hex / color_conf
            t_dlg.halo_hex = "#FFFFFF"
            jp = export_tracks_json([t_dlg, t_note_spk], meta, cfg, Path(td) / "t.tracks.json")
            _, _, loaded = load_tracks_json(jp)
            self.assertEqual(loaded[0].outline_hex, "#34240F")
            self.assertEqual(loaded[0].halo_hex, "#FFFFFF")
            self.assertAlmostEqual(loaded[1].color_conf, 0.92, places=2)

    def test_double_border_profile_keeps_dark_inner_border_for_bright_light_outline(self):
        pk = load_profile("parako", orientation="vertical")
        hx = load_profile("hunxue_wanshiwu", orientation="horizontal")
        meta = VideoMeta("x.mp4", 1080, 1920, 30.0, 900, 30000)
        t_pk = Track(
            "t_0001", "dialogue", 0, 1000, (0.2, 0.7, 0.8, 0.8),
            speaker_style="紫色#正文#1", color_hex="#CA54F9", color_mode="light_outline",
            outline_hex="#FFFFFF", jp_text="すごい", cn_text="好厉害",
        )
        t_delai = Track(
            "t_0002", "dialogue", 0, 1000, (0.2, 0.7, 0.8, 0.8),
            speaker_style="角色1#正文#1", color_hex="#0918B7", color_mode="light_outline",
            outline_hex="#DBEDFF", jp_text="調べて", cn_text="我查一下",
        )
        with tempfile.TemporaryDirectory() as td:
            m_pk = write_master_ass([t_pk], meta, pk, Path(td) / "pk.master.ass").read_text(encoding="utf-8-sig")
            # Double-border Parako keeps dark inner stroke (#58173A -> &H003A1758), NOT white
            st_pk = next(l for l in m_pk.splitlines() if l.startswith("Style: 紫色#正文#1,"))
            self.assertIn("&H003A1758", st_pk)
            self.assertNotIn("\\3c&H00FFFFFF&", m_pk)
            # Single-border Hunxue emits exact ice-white stroke (#DBEDFF -> &H00FFEDDB)
            m_hx = write_master_ass([t_delai], meta, hx, Path(td) / "hx.master.ass").read_text(encoding="utf-8-sig")
            st_hx = next(l for l in m_hx.splitlines() if l.startswith("Style: 角色1#正文#1,"))
            self.assertIn("&H00FFEDDB", st_hx)

    def test_missed_segments_use_spoken_union_and_contextual_promo_filter(self):
        from autosub.core.audio_verify import AsrSegment, AsrWord, align_asr_to_tracks
        silent_card = Track("c_1", "card", 0, 10000, (0.1, 0.1, 0.9, 0.3), jp_text="能力説明")
        silent_note = Track("n_1", "note", 10000, 20000, (0.1, 0.1, 0.9, 0.2), jp_text="質問コーナー")
        dlg_cov = Track("d_1", "dialogue", 25000, 26000, (0.2, 0.8, 0.8, 0.9), jp_text="本当だ")
        words = [
            AsrWord(25000, 26000, "本当だ", 0.95),
            AsrWord(30000, 31500, "チャンネル登録してね", 0.95),
        ]
        segs = [
            # Covered ONLY by silent card -> MUST still be reported as missed!
            AsrSegment(3000, 4500, "ちゃんと説明してよ", avg_logprob=-0.15, no_speech_prob=0.05),
            # Covered ONLY by silent note -> MUST still be reported as missed!
            AsrSegment(12000, 13800, "无人岛に持ってくなら", avg_logprob=-0.15, no_speech_prob=0.05),
            # Covered by dialogue (>=450ms and >=40%) -> suppressed
            AsrSegment(25000, 26000, "本当だ", avg_logprob=-0.15, no_speech_prob=0.05),
            # High-confidence mid-episode promo line -> MUST be kept!
            AsrSegment(30000, 31500, "チャンネル登録してね", avg_logprob=-0.15, no_speech_prob=0.05),
            # Outro promo line (start >= 85% of duration_ms) -> MUST be suppressed
            AsrSegment(110000, 112000, "ご視聴ありがとうございました", avg_logprob=-0.15, no_speech_prob=0.05),
            # Low-confidence promo line mid-episode -> MUST be suppressed
            AsrSegment(50000, 52000, "ご視聴ありがとうございました", avg_logprob=-0.70, no_speech_prob=0.10),
        ]
        _, stats = align_asr_to_tracks([silent_card, silent_note, dlg_cov], words, segs, duration_ms=120000)
        missed_texts = [m["text"] for m in stats["missed_segments"]]
        self.assertEqual(missed_texts, ["ちゃんと説明してよ", "无人岛に持ってくなら", "チャンネル登録してね"])

    def test_short_batch_shift_and_empty_after_polish_delivery_gate(self):
        import httpx
        from autosub.translate.api_translator import _detect_batch_shift, translate_tracks
        short_batch = [
            Track("t_1", "dialogue", 0, 1000, (0, 0.7, 1, 0.8), jp_text="すごい"),
            Track("t_2", "dialogue", 1000, 2000, (0, 0.7, 1, 0.8), jp_text="強力絆獲得"),
            Track("t_3", "dialogue", 2000, 3000, (0, 0.7, 1, 0.8), jp_text="最高だ"),
        ]
        self.assertTrue(_detect_batch_shift(short_batch, {"t_1": ("获得強力絆", ""), "t_2": ("最高啊", "")}))
        self.assertFalse(_detect_batch_shift(short_batch, {"t_1": ("好厉害", ""), "t_2": ("获得強力絆", ""), "t_3": ("最高啊", "")}))

        # Meta-note-only reply that polishes to "" MUST stay in missing_ids and trigger draft gate
        cfg = load_profile("universal")
        tracks = [
            Track("t_0001", "dialogue", 0, 1000, (0, 0.7, 1, 0.8), jp_text="そういうことだよ"),
            Track("t_0002", "dialogue", 1000, 2000, (0, 0.7, 1, 0.8), jp_text="行こう"),
        ]
        def handler(req: httpx.Request) -> httpx.Response:
            reply = '```json\n[{"id":"t_0001","cn":"（注：此条对应原片逻辑，修正asr误读）","note":""},{"id":"t_0002","cn":"走吧","note":""}]\n```'
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": reply}]}}]})
        cli = httpx.Client(transport=httpx.MockTransport(handler))
        _, tel = translate_tracks(tracks, cfg, provider="gemini_free", api_key="TEST_KEY_8LVA", discover_models=False, http_client=cli)
        self.assertEqual(tracks[0].cn_text, "")
        self.assertEqual(tel["matched"], 1)
        self.assertEqual(tel["missing_ids"], ["t_0001"])
        self.assertEqual(tel["quality_gate"]["status"], "draft")
        self.assertFalse(tel["quality_gate"]["passed"])

    def test_universal_bench_result_includes_p0_quality_fields(self):
        from dataclasses import asdict
        from autosub.eval.universal_bench import VideoBenchResult
        r = VideoBenchResult(
            video_name="demo.mp4", genre="manga_horizontal", profile_used="hunxue_wanshiwu",
            duration_sec=60.0, total_sec=20.0, speed_x=3.0, peak_ram_mb=512.0, peak_vram_mb=1024.0,
            dialogue_count=10, title_count=1, card_count=0, note_count=2, speaker_clusters=3,
            speaker_hexes=["#0918B7"], low_conf_count=0, auto_profile_sec=0.0,
            color_mode_counts={"light_outline": 10}, low_contrast_count=0,
            render_collision_count=0, colored_note_count=1,
        )
        d = asdict(r)
        self.assertEqual(d["color_mode_counts"], {"light_outline": 10})
        self.assertEqual(d["low_contrast_count"], 0)
        self.assertEqual(d["render_collision_count"], 0)
        self.assertEqual(d["colored_note_count"], 1)

    def test_gate_consistency_short_shift_split_and_raw_contrast_metrics(self):
        import httpx
        from autosub.core.audio_verify import AsrSegment, AsrWord, align_asr_to_tracks
        from autosub.eval.universal_bench import compute_contrast_counts
        from autosub.translate.api_translator import evaluate_translation_gate, translate_tracks

        # 1. evaluate_translation_gate MUST return status="draft" when residual defect exists (zero missing!)
        t_ok = Track("t_1", "dialogue", 0, 1000, (0, 0.7, 1, 0.8), jp_text="こんにちは", cn_text="你好")
        t_verb = Track("t_2", "dialogue", 1000, 2000, (0, 0.7, 1, 0.8), jp_text="いやあ余裕かなって", cn_text="いやあ余裕かなって")
        g = evaluate_translation_gate([t_ok, t_verb])
        self.assertFalse(g["passed"])
        self.assertEqual(g["status"], "draft")
        self.assertEqual(g["missing_count"], 0)
        self.assertEqual(g["defect_ids"], ["t_2"])

        # 2. Short 4-track shifted batch splits down to 1-line requests
        cfg = load_profile("universal")
        cfg.translation.batch_size = 4
        tracks = [
            Track("t_0001", "dialogue", 0, 1000, (0, 0.7, 1, 0.8), jp_text="すごい"),
            Track("t_0002", "dialogue", 1000, 2000, (0, 0.7, 1, 0.8), jp_text="強力絆獲得"),
            Track("t_0003", "dialogue", 2000, 3000, (0, 0.7, 1, 0.8), jp_text="最高だ"),
            Track("t_0004", "dialogue", 3000, 4000, (0, 0.7, 1, 0.8), jp_text="行こう"),
        ]
        batch_sizes: list[int] = []
        def handler(req: httpx.Request) -> httpx.Response:
            import json as _json
            body = _json.loads(req.content.decode("utf-8"))
            txt = body["contents"][0]["parts"][0]["text"]
            arr = _json.loads(txt.split("待翻译字幕 JSON：\n```json\n", 1)[1].split("\n```", 1)[0])
            batch_sizes.append(len(arr))
            if len(arr) == 4:
                reply = '```json\n[{"id":"t_0001","cn":"获得強力絆","note":""},{"id":"t_0002","cn":"最高啊","note":""},{"id":"t_0003","cn":"走吧","note":""}]\n```'
            else:
                one_id = arr[0]["id"]
                reply = f'```json\n[{{"id":"{one_id}","cn":"已修复","note":""}}]\n```'
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": reply}]}}]})
        cli = httpx.Client(transport=httpx.MockTransport(handler))
        translate_tracks(tracks, cfg, provider="gemini_free", api_key="TEST_KEY_8LVA", discover_models=False, http_client=cli)
        self.assertIn(1, batch_sizes)

        # 3. compute_contrast_counts distinguishes raw bad outlines from guarded output
        t_bad = Track("c_1", "dialogue", 0, 1000, (0, 0.7, 1, 0.8), color_hex="#0918B7", outline_hex="#34240F")
        raw_bad, after_bad = compute_contrast_counts([t_bad], "#34240F")
        self.assertEqual(raw_bad, 1)
        self.assertEqual(after_bad, 0)

        # 4. Long 5s speech segment with only 500ms dialogue overlap MUST remain flagged as missed
        d_short = Track("d_s", "dialogue", 0, 500, (0, 0.7, 1, 0.8), jp_text="うん")
        _, st = align_asr_to_tracks(
            [d_short],
            [AsrWord(0, 500, "うん", 0.95)],
            [AsrSegment(0, 5000, "とても長い説明セリフだよ", avg_logprob=-0.15, no_speech_prob=0.05)],
            duration_ms=20000,
        )
        self.assertEqual(len(st["missed_segments"]), 1)


class TestDropSentenceV2AndBT709Color(unittest.TestCase):
    def test_compute_halo_score_and_has_subtitle_halo_parity_for_bright_colored_dark_outline(self):
        from autosub.timing.track_classifier import compute_halo_score, has_subtitle_halo
        # Bright red fill (#FD3237 -> BGR 55, 50, 253, V>185) + dark brown outline (no white pixels)
        red_crop = np.full((40, 120, 3), (10, 25, 45), dtype=np.uint8)
        red_crop[10:30, 18:102] = (55, 50, 253)
        sc = compute_halo_score(red_crop, None, require_white_halo=False, require_dark_outline=False)
        self.assertGreaterEqual(sc, 0.55)
        self.assertTrue(has_subtitle_halo(red_crop, DetBox(0, 0, 120, 40), require_white_halo=False, require_dark_outline=False))

        # Dim saturated sign (V=100, S=180) + dark background MUST score 0.0 (no standalone chroma bypass!)
        dim_sign = np.full((40, 120, 3), (15, 15, 15), dtype=np.uint8)
        dim_sign[10:30, 18:102] = (30, 30, 100)
        sc_dim = compute_halo_score(dim_sign, None, require_white_halo=False, require_dark_outline=False)
        self.assertEqual(sc_dim, 0.0)
        self.assertFalse(has_subtitle_halo(dim_sign, DetBox(0, 0, 120, 40), require_white_halo=False, require_dark_outline=False))

    def test_fingerprint_bottom_bar_primary_peak_exemption_and_min_dialogue_guard(self):
        from autosub.timing.track_classifier import filter_tracks_by_fingerprint
        cfg = load_profile("hunxue_wanshiwu", orientation="horizontal")
        # 6 normal bottom-bar primary peak lines (yc≈0.945, hn=0.10)
        base = [
            Track(f"m{i}", "dialogue", i * 1000, i * 1000 + 900, (0.30, 0.895, 0.70, 0.995), jp_text=f"正常{i}", ocr_conf=0.98)
            for i in range(6)
        ]
        # Target line touching y2=1.0 with conf=0.86 & f_halo=0.0 (borderline before fix) -> KEPT via primary bottom-bar exemption
        touch_bot = Track("tb", "dialogue", 6000, 7100, (0.373, 0.886, 0.624, 1.0), jp_text="なんだ~～？", ocr_conf=0.86)
        # Oversized prop on same bottom peak (h_ratio = 1.8) MUST NOT receive exemption
        oversized = Track("ov", "dialogue", 7100, 7350, (0.35, 0.82, 0.65, 1.0), jp_text="大", ocr_conf=0.60)
        kept, _ = filter_tracks_by_fingerprint(
            base + [touch_bot, oversized],
            cfg,
            halo_scores={"tb": 0.0, "ov": 0.0},
        )
        kept_ids = {t.id for t in kept}
        self.assertIn("tb", kept_ids)
        self.assertNotIn("ov", kept_ids)

        # min_dialogue_count prevents bypassing fingerprint when stitched count drops < 6
        small_set = base[:4] + [
            Track("junk", "dialogue", 500, 1800, (0.76, 0.38, 0.94, 0.44), jp_text="雑字", ocr_conf=0.65)
        ]
        kept_bypass, dropped_bypass = filter_tracks_by_fingerprint(small_set, cfg, halo_scores={"junk": 0.0})
        self.assertEqual(dropped_bypass, 0)
        kept_guarded, dropped_guarded = filter_tracks_by_fingerprint(
            small_set, cfg, halo_scores={"junk": 0.0}, min_dialogue_count=6
        )
        self.assertEqual(dropped_guarded, 1)
        self.assertNotIn("junk", {t.id for t in kept_guarded})

    def test_stitch_adjacent_dialogue_shards_strict_guards(self):
        from autosub.timing.det_track import _ActiveTrack, _stitch_adjacent_dialogue_shards
        from autosub.core.color import ColorResult
        col = ColorResult("#A2FFFF", (162, 255, 255), "core_fill", "冰雨#正文#1", 0.0, 180.0, 1.0)
        g = np.zeros((16, 48), dtype=np.uint8)
        crop_lo = np.full((24, 80, 3), 50, dtype=np.uint8)
        crop_hi = np.full((24, 80, 3), 200, dtype=np.uint8)

        def _mk_at(tid, sharp, crop):
            return _ActiveTrack(
                tid, "dialogue", 0, 200, 0, 6, (0.39, 0.89, 0.61, 0.99), g, g, col,
                best_sharpness=sharp, best_crop=crop,
            )

        # 1. Valid 3 adjacent shards -> merged into 1, at_by_id rebounds to highest-conf shard
        t1 = Track("a1", "dialogue", 104200, 104400, (0.39, 0.89, 0.61, 0.99), color_hex="#A2FFFF", color_mode="core_fill", jp_text="そこはイヤ！", ocr_conf=0.90, obs_count=1)
        t2 = Track("a2", "dialogue", 104400, 104600, (0.39, 0.886, 0.61, 1.0), color_hex="#A2FFFF", color_mode="core_fill", jp_text="そこはイヤ！", ocr_conf=0.98, obs_count=1)
        t3 = Track("a3", "dialogue", 104650, 105200, (0.39, 0.893, 0.61, 0.993), color_hex="#A2FFFF", color_mode="core_fill", jp_text="そこはイヤ！", ocr_conf=0.92, obs_count=3)
        at_map = {"a1": _mk_at("a1", 10.0, crop_lo), "a2": _mk_at("a2", 99.0, crop_hi), "a3": _mk_at("a3", 20.0, crop_lo)}
        out = _stitch_adjacent_dialogue_shards([t1, t2, t3], at_map)
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0].start_ms, out[0].end_ms, out[0].obs_count), (104200, 105200, 5))
        self.assertIs(at_map[out[0].id].best_crop, crop_hi)

        # 2. Rejects A -> B -> A, cross-kind, 1-char edit, low IoU, and gap > 200ms
        aba = [
            Track("x1", "dialogue", 0, 200, (0.3, 0.89, 0.6, 0.99), jp_text="はい", ocr_conf=0.9),
            Track("xb", "dialogue", 200, 350, (0.3, 0.89, 0.6, 0.99), jp_text="いいえ", ocr_conf=0.9),
            Track("x2", "dialogue", 350, 550, (0.3, 0.89, 0.6, 0.99), jp_text="はい", ocr_conf=0.9),
        ]
        self.assertEqual(len(_stitch_adjacent_dialogue_shards(aba, {})), 3)

        # GPT Important #1 counterexample: overlapping intervening B (gap=-20ms) MUST still block A->B->A!
        aba_overlap = [
            Track("o1", "dialogue", 0, 1000, (0.3, 0.89, 0.6, 0.99), jp_text="はい", ocr_conf=0.9),
            Track("ob", "dialogue", 1000, 1220, (0.3, 0.89, 0.6, 0.99), jp_text="いいえ", ocr_conf=0.9),
            Track("o2", "dialogue", 1200, 2000, (0.3, 0.89, 0.6, 0.99), jp_text="はい", ocr_conf=0.9),
        ]
        self.assertEqual(len(_stitch_adjacent_dialogue_shards(aba_overlap, {})), 3)

        xkind = [
            Track("k1", "dialogue", 0, 200, (0.3, 0.89, 0.6, 0.99), jp_text="同じ", ocr_conf=0.9),
            Track("k2", "card", 200, 400, (0.3, 0.89, 0.6, 0.99), jp_text="同じ", ocr_conf=0.9),
        ]
        self.assertEqual(len(_stitch_adjacent_dialogue_shards(xkind, {})), 2)

        diff1 = [
            Track("d1", "dialogue", 0, 200, (0.3, 0.89, 0.6, 0.99), jp_text="ここか", ocr_conf=0.9),
            Track("d2", "dialogue", 200, 400, (0.3, 0.89, 0.6, 0.99), jp_text="そこか", ocr_conf=0.9),
        ]
        self.assertEqual(len(_stitch_adjacent_dialogue_shards(diff1, {})), 2)

        gap_big = [
            Track("g1", "dialogue", 0, 200, (0.3, 0.89, 0.6, 0.99), jp_text="同じ", ocr_conf=0.9),
            Track("g2", "dialogue", 450, 650, (0.3, 0.89, 0.6, 0.99), jp_text="同じ", ocr_conf=0.9),
        ]
        self.assertEqual(len(_stitch_adjacent_dialogue_shards(gap_big, {})), 2)

        low_iou = [
            Track("i1", "dialogue", 0, 200, (0.1, 0.89, 0.3, 0.99), jp_text="同じ", ocr_conf=0.9),
            Track("i2", "dialogue", 200, 400, (0.4, 0.89, 0.6, 0.99), jp_text="同じ", ocr_conf=0.9),
        ]
        self.assertEqual(len(_stitch_adjacent_dialogue_shards(low_iou, {})), 2)

    def test_flat_same_track_match_tolerates_bg_shift_and_splits_swaps(self):
        from autosub.timing.det_track import _ActiveTrack, _same_track_match
        from autosub.core.color import ColorResult
        cfg = load_profile("hunxue_wanshiwu", orientation="horizontal")
        col = ColorResult("#A2FFFF", (162, 255, 255), "core_fill", "冰雨#正文#1", 0.0, 180.0, 1.0)
        flat_halo = np.zeros((16, 48), dtype=np.uint8)

        # Build two dark-outlined cyan glyph crops with identical text glyphs on shifted bright/dark bg
        def _mk_text_crop(bg_val: int, text: str) -> np.ndarray:
            c = np.full((48, 220, 3), bg_val, dtype=np.uint8)
            cv2.putText(c, text, (14, 34), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (10, 20, 40), 7, cv2.LINE_AA)
            cv2.putText(c, text, (14, 34), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 162), 3, cv2.LINE_AA)
            return c

        c_a1 = _mk_text_crop(95, "HELLO!")
        c_a2 = _mk_text_crop(155, "HELLO!")  # huge background gray diff > 9.9, identical glyphs
        c_b = _mk_text_crop(95, "WORLD?")    # global swap
        g1 = cv2.resize(cv2.cvtColor(c_a1, cv2.COLOR_BGR2GRAY), (48, 16))
        g2 = cv2.resize(cv2.cvtColor(c_a2, cv2.COLOR_BGR2GRAY), (48, 16))
        gb = cv2.resize(cv2.cvtColor(c_b, cv2.COLOR_BGR2GRAY), (48, 16))

        at = _ActiveTrack(
            "t1", "dialogue", 0, 200, 0, 6, (0.35, 0.89, 0.65, 0.99),
            g1, flat_halo, col, last_crop=c_a1,
        )
        self.assertTrue(_same_track_match(at, (0.35, 0.89, 0.65, 0.99), "dialogue", g2, flat_halo, col, cfg, crop_bgr=c_a2))
        self.assertFalse(_same_track_match(at, (0.35, 0.89, 0.65, 0.99), "dialogue", gb, flat_halo, col, cfg, crop_bgr=c_b))

        # GPT Important #2 counterexample: blanking out one slice (text disappears on one side) MUST return min_gsl=0.0 & split!
        from autosub.timing.det_track import _aligned_glyph_edge_similarity
        c_blank_tail = c_a1.copy()
        c_blank_tail[:, int(c_blank_tail.shape[1] * 0.45):] = 140  # erase last glyphs & shift bg so g_diff > 9.9
        _, _, min_gsl_blank = _aligned_glyph_edge_similarity(c_a1, c_blank_tail, max_shift=4)
        self.assertEqual(min_gsl_blank, 0.0)
        g_blank = cv2.resize(cv2.cvtColor(c_blank_tail, cv2.COLOR_BGR2GRAY), (48, 16))
        self.assertFalse(_same_track_match(at, (0.35, 0.89, 0.65, 0.99), "dialogue", g_blank, flat_halo, col, cfg, crop_bgr=c_blank_tail))

    def test_non_white_halo_splits_same_speaker_over_white_wall_bg(self):
        from autosub.timing.det_track import _ActiveTrack, _crop_thumb_halo, _halo_shift_sim, _same_track_match
        from autosub.core.color import ColorResult
        cfg = load_profile("hunxue_wanshiwu", orientation="vertical")
        col = ColorResult("#9BFBFF", (155, 251, 255), "core_fill", "冰雨#正文#1", 0.0, 181.0, 1.0)

        # Two different dark-outlined sentences sitting over an identical large bright white wall
        def _mk_white_wall(text: str, bg_shift: int = 0) -> np.ndarray:
            c = np.full((60, 260, 3), 248 - bg_shift, dtype=np.uint8)
            cv2.putText(c, text, (32, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.90, (20, 40, 80), 7, cv2.LINE_AA)
            cv2.putText(c, text, (32, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.90, (255, 250, 160), 3, cv2.LINE_AA)
            return c

        full = DetBox(0, 0, 260, 60)
        c1 = _mk_white_wall("FIRST!", 0)
        c2_swap = _mk_white_wall("OTHER?", 0)
        c2_same = _mk_white_wall("FIRST!", 25)  # same text with shifted background brightness
        h1 = _crop_thumb_halo(c1, full)
        h2_swap = _crop_thumb_halo(c2_swap, full)
        h2_same = _crop_thumb_halo(c2_same, full)
        self.assertGreaterEqual(_halo_shift_sim(h1, h2_swap), 0.55)

        g1 = cv2.resize(cv2.cvtColor(c1, cv2.COLOR_BGR2GRAY), (48, 16))
        g2_swap = cv2.resize(cv2.cvtColor(c2_swap, cv2.COLOR_BGR2GRAY), (48, 16))
        g2_same = cv2.resize(cv2.cvtColor(c2_same, cv2.COLOR_BGR2GRAY), (48, 16))
        at = _ActiveTrack(
            "w1", "dialogue", 0, 200, 0, 6, (0.20, 0.65, 0.80, 0.72),
            g1, h1, col, last_crop=c1,
        )
        # Swap over identical white wall MUST split even with h_ncc >= 0.70!
        self.assertFalse(_same_track_match(at, (0.20, 0.65, 0.80, 0.72), "dialogue", g2_swap, h2_swap, col, cfg, crop_bgr=c2_swap))
        # Same text over brightness-shifted background MUST stay merged!
        self.assertTrue(_same_track_match(at, (0.20, 0.65, 0.80, 0.72), "dialogue", g2_same, h2_same, col, cfg, crop_bgr=c2_same))

    def test_zone_gray_thumb_and_refine_cluster_colors_ffmpeg(self):
        from unittest import mock
        from autosub.timing.det_track import _zone_gray_thumb, _refine_cluster_colors_ffmpeg, _ActiveTrack
        from autosub.core.color import ColorResult

        dark_bg = np.full((180, 320, 3), 20, dtype=np.uint8)
        dark_bg[130:170, 80:240] = (40, 40, 220)
        z = _zone_gray_thumb(dark_bg, 0.68, 0.98)
        self.assertEqual(z.shape, (120, 240))
        self.assertGreater(int((z > 50).sum()), 100)

        # Mock ffmpeg decoding returning true vivid neon green (#A6FC5D -> BGR 93, 252, 166)
        cfg = load_profile("hunxue_wanshiwu", orientation="horizontal")
        meta = VideoMeta("dummy.mp4", 320, 180, 30.0, 300, 10000, color_matrix="bt709")
        ff_frame = np.full((180, 320, 3), (20, 20, 20), dtype=np.uint8)
        ff_frame[125:175, 80:240] = (93, 252, 166)
        cv_crop = np.full((50, 160, 3), (20, 20, 20), dtype=np.uint8)
        cv_crop[8:42, 10:150] = (94, 238, 170)  # OpenCV-clipped #AAEE5E
        # Put dark outline ring inside ff_frame so _extract_color_layers detects closed dark outline
        ff_frame = np.full((180, 320, 3), (200, 200, 200), dtype=np.uint8)
        ff_frame[130:170, 86:234] = (20, 30, 10)
        ff_frame[136:164, 92:228] = (93, 252, 166)
        cv_crop = ff_frame[125:175, 80:240].copy()

        tr = Track("t1", "dialogue", 0, 1000, (0.25, 0.70, 0.75, 0.97), speaker_style="角色6#正文#1", color_hex="#AAEE5E", color_mode="core_fill", outline_hex="#393500", rep_frame_idx=30, color_conf=0.95)
        col = ColorResult("#AAEE5E", (170, 238, 94), "core_fill", "角色6#正文#1", 0.0, 88.0, 0.95)
        at_map = {"t1": _ActiveTrack("t1", "dialogue", 0, 1000, 0, 30, tr.bbox, np.zeros((16, 48), dtype=np.uint8), np.zeros((16, 48), dtype=np.uint8), col, best_crop=cv_crop)}
        tmp_vid = Path(__file__)  # exists() == True
        with mock.patch("autosub.timing.det_track.decode_frame_ffmpeg_exact", return_value=ff_frame):
            n_ref, _ = _refine_cluster_colors_ffmpeg([tr], tmp_vid, meta, cfg, at_map)
        self.assertEqual(n_ref, 1)
        self.assertEqual(tr.color_hex.upper(), "#A6FC5D")

        # Mismatched bright white cut frame (>30 gray diff) MUST be rejected
        bad_frame = np.full((180, 320, 3), 255, dtype=np.uint8)
        tr2 = Track("t2", "dialogue", 0, 1000, (0.25, 0.70, 0.75, 0.97), speaker_style="角色6#正文#1", color_hex="#AAEE5E", color_mode="core_fill", outline_hex="#393500", rep_frame_idx=30, color_conf=0.95)
        with mock.patch("autosub.timing.det_track.decode_frame_ffmpeg_exact", return_value=bad_frame):
            n_bad, _ = _refine_cluster_colors_ffmpeg([tr2], tmp_vid, meta, cfg, {"t2": at_map["t1"]})
        self.assertEqual(n_bad, 0)
        self.assertEqual(tr2.color_hex.upper(), "#AAEE5E")


class TestV211LayoutAnchorNoiseAndEchoGate(unittest.TestCase):
    def test_horizontal_row_anchor_quantization_and_vertical_shout(self):
        cfg_h = load_profile("flag_chan", orientation="horizontal")
        meta_h = VideoMeta("h.mp4", 1920, 1080, 24.0, 2400, 100000)
        lines = [
            Track("h1", "dialogue", 0, 1000, (0.20, 0.842, 0.80, 0.995), jp_text="待ち時間は…6時間！？"),
            Track("h2", "dialogue", 1000, 2000, (0.39, 0.816, 0.60, 1.000), jp_text="ちょっと"),
            Track("h3", "dialogue", 2000, 3000, (0.24, 0.806, 0.86, 1.000), jp_text="ジェットコースター？"),
            Track("h4", "dialogue", 3000, 4000, (0.20, 0.846, 0.80, 0.996), jp_text="これなんて書いてあるの…？"),
            Track("h5", "dialogue", 4000, 5000, (0.13, 0.775, 0.93, 1.000), jp_text="でもこんな人混みから探すの死"),
            Track("h6", "dialogue", 5000, 6000, (0.10, 0.777, 0.90, 0.995), jp_text="happy\\Nモブ美と遊園地デートに来ている!"),
        ]
        # Genuine 2-line JP subtitle must stay cleanly above the 1-line baseline
        ml = Track("ml1", "dialogue", 7000, 8500, (0.15, 0.730, 0.85, 0.995), jp_text="一行目の長い台詞\\N二行目の長い台詞")
        top_a = Track("ta", "dialogue", 9000, 10000, (0.25, 0.08, 0.75, 0.16), jp_text="上回避の台詞")
        layout_tracks(lines + [ml, top_a], meta_h, cfg_h)
        self.assertEqual(len({t.pos_y for t in lines}), 1)
        self.assertLess(ml.pos_y, lines[0].pos_y - 50)
        self.assertEqual(top_a.placement, "below_jp")

        # Concurrent horizontal dialogues still de-overlap cleanly
        c1 = Track("c1", "dialogue", 12000, 14000, (0.20, 0.78, 0.80, 0.86), jp_text="上の行", cn_text="上面")
        c2 = Track("c2", "dialogue", 12000, 14000, (0.20, 0.84, 0.80, 0.92), jp_text="下の行", cn_text="下面")
        layout_tracks([c1, c2], meta_h, cfg_h)
        self.assertLessEqual(c1.pos_y, c2.pos_y - int(round(cfg_h.style_main.font_size * 1.18)))

        # bilingual_bottom stays untouched
        cfg_bi = load_profile("flag_chan", orientation="horizontal", overrides={"default_placement": "bilingual_bottom"})
        bi = Track("bi", "dialogue", 0, 1000, (0.20, 0.82, 0.80, 0.99), jp_text="テスト")
        layout_tracks([bi], meta_h, cfg_bi)
        self.assertEqual(bi.placement, "bilingual_bottom")

        # Vertical tall 1-line shout (h=0.152) snaps to main vertical baseline without breaking distinct rows
        cfg_v = load_profile("hunxue_wanshiwu", orientation="vertical")
        meta_v = VideoMeta("v.mp4", 1080, 1920, 24.0, 1200, 50000)
        v_lines = [
            Track("v1", "dialogue", 0, 1000, (0.20, 0.660, 0.80, 0.748), jp_text="あ"),
            Track("v2", "dialogue", 1000, 2000, (0.20, 0.662, 0.80, 0.750), jp_text="い"),
            Track("v3", "dialogue", 2000, 3000, (0.20, 0.598, 0.80, 0.750), jp_text="でもこれ以上"),  # h=0.152 > old 0.140
            Track("v4", "dialogue", 3000, 4000, (0.20, 0.605, 0.80, 0.750), jp_text="うっさい!"),    # h=0.145 > old 0.140
        ]
        v_high = Track("vh", "dialogue", 5000, 6000, (0.20, 0.490, 0.80, 0.560), jp_text="別位置")
        layout_tracks(v_lines + [v_high], meta_v, cfg_v)
        self.assertEqual(len({t.pos_y for t in v_lines}), 1)
        self.assertLess(v_high.pos_y, v_lines[0].pos_y - 200)

    def test_legal_store_giant_prop_sign_and_low_conf_single_char_filters(self):
        from autosub.timing.det_track import (
            _is_concurrent_short_latin_prop,
            _is_giant_short_prop,
            _is_legal_or_store_boilerplate,
            merge_multiline_tracks,
        )
        from autosub.timing.track_classifier import filter_tracks_by_fingerprint

        cfg_h = load_profile("flag_chan", orientation="horizontal")
        # 1. Legal & store boilerplate
        tr_legal = Track("l1", "dialogue", 0, 1000, (0.42, 0.92, 0.98, 0.99), jp_text="AppleとAppleのロゴ、App Storeは商標です。 ©Plott Inc.")
        tr_badge = Track("l2", "dialogue", 0, 1000, (0.20, 0.92, 0.27, 0.96), color_mode="uncolored", jp_text="App Store")
        tr_ok_apple = Track("l3", "dialogue", 0, 1000, (0.20, 0.83, 0.80, 0.99), color_mode="core_fill", jp_text="アップルとアプリの話だよ")
        self.assertTrue(_is_legal_or_store_boilerplate(tr_legal))
        self.assertTrue(_is_legal_or_store_boilerplate(tr_badge))
        self.assertFalse(_is_legal_or_store_boilerplate(tr_ok_apple))

        # 2. Horizontal giant box & giant short prop
        bg = np.full((1080, 1920, 3), 40, dtype=np.uint8)
        cv2.rectangle(bg, (600, 740), (1060, 1074), (255, 255, 255), -1)
        cv2.rectangle(bg, (612, 752), (1048, 1062), (10, 10, 10), -1)
        cv2.rectangle(bg, (624, 764), (1036, 1050), (200, 200, 200), -1)
        giant_box = DetBox(600, 740, 1060, 1074, score=0.95)  # hn=0.309
        self.assertEqual(classify_box_kind(giant_box, bg, cfg_h, [giant_box], 7.0), "decor")
        self.assertTrue(_is_giant_short_prop(Track("g1", "dialogue", 0, 500, (0.31, 0.69, 0.55, 1.0), jp_text="死"), cfg_h))
        self.assertFalse(_is_giant_short_prop(Track("g2", "dialogue", 0, 500, (0.20, 0.82, 0.80, 1.0), jp_text="死"), cfg_h))

        # 3. Horizontal top-left sign rejected vs centered top-avoid kept
        bg_top = np.full((1080, 1920, 3), 40, dtype=np.uint8)
        for bx1, by1, bx2, by2 in ((408, 126, 722, 252), (760, 120, 1160, 220)):
            cv2.rectangle(bg_top, (bx1, by1), (bx2, by2), (255, 255, 255), -1)
            cv2.rectangle(bg_top, (bx1 + 12, by1 + 12), (bx2 - 12, by2 - 12), (10, 10, 10), -1)
            cv2.rectangle(bg_top, (bx1 + 26, by1 + 26), (bx2 - 26, by2 - 26), (220, 140, 240), -1)
        sign_box = DetBox(408, 126, 722, 252, score=0.95)   # xc=0.294, yc=0.175
        cent_box = DetBox(760, 120, 1160, 220, score=0.95)  # xc=0.500, yc=0.157
        self.assertEqual(classify_box_kind(sign_box, bg_top, cfg_h, [sign_box], 73.0), "decor")
        self.assertEqual(classify_box_kind(cent_box, bg_top, cfg_h, [cent_box], 73.0), "dialogue")

        # 4. Concurrent short Latin prop ('TE' dropped, 'OK' kept)
        peer = Track("p0", "dialogue", 1000, 3000, (0.25, 0.83, 0.75, 0.99), color_mode="core_fill", ocr_conf=0.95, jp_text="ノンストップ…")
        te = Track("te", "dialogue", 1000, 2700, (0.26, 0.63, 0.57, 0.94), color_mode="core_fill", ocr_conf=0.88, jp_text="TE")
        ok = Track("ok", "dialogue", 1000, 2700, (0.35, 0.83, 0.65, 0.99), color_mode="core_fill", ocr_conf=0.95, jp_text="OK")
        self.assertTrue(_is_concurrent_short_latin_prop(te, [peer, te]))
        self.assertFalse(_is_concurrent_short_latin_prop(ok, [peer, ok]))

        # 5. Low-conf single-char artifact overlapping high-conf CJK dialogue dropped; high-conf short interjection kept
        peers = [
            Track(f"d{i}", "dialogue", i * 1000, i * 1000 + 800, (0.20, 0.83, 0.80, 0.99), color_mode="core_fill", ocr_conf=0.97, jp_text="テスト台詞だよ")
            for i in range(6)
        ]
        stray_aki = Track("aki", "dialogue", 1000, 1800, (0.38, 0.76, 0.55, 1.00), color_mode="uncolored", ocr_conf=0.56, jp_text="秋")
        interj = Track("eh", "dialogue", 2000, 2800, (0.41, 0.83, 0.59, 0.99), color_mode="core_fill", ocr_conf=0.91, jp_text="え!?")
        kept, n_drop = filter_tracks_by_fingerprint(
            peers + [stray_aki, interj], cfg_h, halo_scores={"aki": 0.9, "eh": 0.95}, skip_rec=False,
        )
        kept_ids = {t.id for t in kept}
        self.assertNotIn("aki", kept_ids)
        self.assertIn("eh", kept_ids)
        self.assertGreaterEqual(n_drop, 1)

        # 6. Prevent shirt-print `happy` / uncolored `死` from fusing into CJK dialogue in merge_multiline_tracks
        t_happy = Track("u1", "dialogue", 1000, 3000, (0.25, 0.74, 0.42, 0.83), color_hex="#2E9EFD", color_mode="core_fill", jp_text="happy")
        t_dlg = Track("u2", "dialogue", 1000, 3000, (0.10, 0.83, 0.90, 0.99), color_hex="#2E9EFD", color_mode="core_fill", jp_text="モブ美と遊園地デートに来ている!")
        merged = merge_multiline_tracks([t_happy, t_dlg])
        self.assertEqual(len(merged), 2)
        t_shi = Track("s1", "dialogue", 5000, 6000, (0.30, 0.74, 0.45, 0.83), color_hex="#FCA8EE", color_mode="uncolored", jp_text="死")
        t_m = Track("s2", "dialogue", 5000, 6000, (0.20, 0.83, 0.80, 0.99), color_hex="#FCA8EE", color_mode="core_fill", jp_text="モブ男さん!?")
        merged_shi = merge_multiline_tracks([t_shi, t_m])
        self.assertEqual(len(merged_shi), 2)

    def test_echo_repetition_passes_gate_while_copy_paste_still_blocked(self):
        from autosub.translate.api_translator import _find_quality_defects, evaluate_translation_gate

        t98 = Track("t_0098", "dialogue", 0, 1000, (0, 0.8, 1, 1), jp_text="ジェットコースター生活を", cn_text="将体验整整一天的")
        t99 = Track("t_0099", "dialogue", 1000, 2000, (0, 0.8, 1, 1), jp_text="送っていただきます", cn_text="过山车生活")
        t100 = Track("t_0100", "dialogue", 2000, 3000, (0, 0.8, 1, 1), jp_text="ジエットコースター生活…？", cn_text="过山车生活…？")
        g_ok = evaluate_translation_gate([t98, t99, t100])
        self.assertTrue(g_ok["passed"])
        self.assertEqual(g_ok["status"], "complete")
        self.assertEqual(g_ok["defect_ids"], [])

        # True unrelated copy-paste hallucination MUST still be blocked
        b1 = Track("b1", "dialogue", 0, 1000, (0, 0.8, 1, 1), jp_text="食べられるって", cn_text="妈妈以前是这么说的")
        b2 = Track("b2", "dialogue", 1000, 2000, (0, 0.8, 1, 1), jp_text="ママが言ってた", cn_text="妈妈以前是这么说的")
        g_bad = evaluate_translation_gate([b1, b2])
        self.assertFalse(g_bad["passed"])
        self.assertEqual(g_bad["status"], "draft")
        self.assertEqual([t.id for t in _find_quality_defects([b1, b2], {"b1": (b1.cn_text, ""), "b2": (b2.cn_text, "")})], ["b2"])


class TestVisionRescueT1ToT4(unittest.TestCase):
    def test_prompt_pack_suspect_flag_and_api_repair_hint(self):
        import json
        import httpx
        from autosub.translate.api_translator import translate_tracks
        from autosub.translate.prompt_pack import (
            export_web_prompt_pack,
            parse_web_translation_reply,
            parse_web_translation_reply_ex,
        )

        cfg = load_profile("flag_chan", orientation="horizontal")
        t1 = Track("t_0001", "dialogue", 0, 1000, (0.2, 0.83, 0.8, 0.99), jp_text="わわっ!？")
        t2 = Track("t_0002", "dialogue", 1000, 2000, (0.2, 0.83, 0.8, 0.99), jp_text="死ジエット")

        p_default = export_web_prompt_pack([t1, t2], cfg)
        self.assertNotIn('"suspect": true', p_default)
        p_sus = export_web_prompt_pack([t1, t2], cfg, allow_suspect_flag=True, repair_hint="禁止残留平假名")
        self.assertIn('"suspect": true', p_sus)
        self.assertIn("禁止残留平假名", p_sus)

        reply = '```json\n[{"id":"t_0001","cn":"哇哇!?","note":""},{"id":"t_0002","cn":"死喷射","note":"","suspect":true}]\n```'
        mp_ex, miss_ex, sus_ids = parse_web_translation_reply_ex(reply, [t1, t2])
        self.assertEqual(miss_ex, [])
        self.assertEqual(sus_ids, {"t_0002"})
        mp_old, miss_old = parse_web_translation_reply(reply, [t1, t2])
        self.assertEqual(mp_old, mp_ex)
        self.assertEqual(miss_old, [])

        # translate_tracks propagates suspect_ids AND strips stray trailing `っ` after retry
        calls = []

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content.decode("utf-8"))
            txt = body["contents"][0]["parts"][0]["text"]
            calls.append(txt)
            if len(calls) == 1:
                ans = '[{"id":"t_0001","cn":"哇哇っ!?","note":""},{"id":"t_0002","cn":"喷射","note":"","suspect":true}]'
            else:
                # Simulate stubborn model echoing `っ` on retry
                ans = '[{"id":"t_0001","cn":"哇哇っ!?","note":""}]'
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": ans}]}}]})

        with httpx.Client(transport=httpx.MockTransport(handler)) as cli:
            _, tel = translate_tracks(
                [t1, t2], cfg, provider="gemini_free", api_key="DUMMY_TEST_KEY",
                discover_models=False, http_client=cli,
            )
        self.assertEqual(tel["suspect_ids"], ["t_0002"])
        self.assertEqual(t1.cn_text, "哇哇!?")
        self.assertGreaterEqual(len(calls), 2)
        self.assertIn("质量复检", calls[1])

    def test_select_suspect_candidates_all_four_tiers_and_budget(self):
        from autosub.translate.vision_rescue import select_suspect_candidates

        cfg_h = load_profile("flag_chan", orientation="horizontal")
        meta_h = VideoMeta("x.mp4", 1920, 1080, 24.0, 14640, 610000)

        # Build 18 normal colored dialogues (10 pink + 8 cyan) so T4 orphan/white_drop triggers fire cleanly
        base = []
        for i in range(18):
            is_pink = i < 10
            base.append(Track(
                f"b_{i:02d}", "dialogue", (i + 10) * 2000, (i + 10) * 2000 + 1200,
                (0.20, 0.835, 0.80, 0.995),
                speaker_style="恋爱flag#正文#1" if is_pink else "失恋flag#正文#1",
                color_hex="#FCA8EE" if is_pink else "#7DEAFD",
                color_mode="core_fill", color_conf=0.98, ocr_conf=0.97,
                jp_text="普通の台詞だよ", cn_text="普通台词", asr_status="match",
            ))
        # T1 targets
        t_qnum = Track("t_qnum", "dialogue", 77000, 78500, (0.37, 0.804, 0.61, 1.0), speaker_style="恋爱flag#正文#1", color_hex="#FCA8EE", color_mode="core_fill", color_conf=0.98, ocr_conf=0.82, jp_text='"3000', asr_status="silent")
        t_pref = Track("t_pref", "dialogue", 80000, 81500, (0.20, 0.835, 0.80, 0.995), speaker_style="恋爱flag#正文#1", color_hex="#FCA8EE", color_mode="core_fill", color_conf=0.98, ocr_conf=0.96, jp_text="happ間違いないって!", asr_status="match")
        t_inf = Track("t_inf", "dialogue", 111000, 112600, (0.13, 0.775, 0.93, 1.0), speaker_style="恋爱flag#正文#1", color_hex="#FCA8EE", color_mode="core_fill", color_conf=0.98, ocr_conf=0.95, jp_text="でもこんな人混みから探すの死", asr_status="match")
        t_peer = Track("t_peer", "dialogue", 30880, 33500, (0.10, 0.835, 0.90, 0.995), speaker_style="失恋flag#正文#1", color_hex="#7DEAFD", color_mode="core_fill", color_conf=0.98, ocr_conf=0.97, jp_text="モブ美と遊園地デートに来ている!", asr_status="match")
        t_happy = Track("t_happy", "dialogue", 30880, 33500, (0.21, 0.777, 0.38, 0.905), speaker_style="失恋flag#正文#1", color_hex="#7DEAFD", color_mode="core_fill", color_conf=0.98, ocr_conf=0.94, jp_text="happy", asr_status="mismatch")
        # T2 target
        t_ctx = Track("t_ctx", "dialogue", 200000, 201200, (0.20, 0.835, 0.80, 0.995), speaker_style="恋爱flag#正文#1", color_hex="#FCA8EE", color_mode="core_fill", color_conf=0.98, ocr_conf=0.97, jp_text="テスト", asr_status="match")
        # T3 mismatch target
        t_mm = Track("t_mm", "dialogue", 220000, 221200, (0.20, 0.835, 0.80, 0.995), speaker_style="恋爱flag#正文#1", color_hex="#FCA8EE", color_mode="core_fill", color_conf=0.98, ocr_conf=0.95, jp_text="れんれん？", asr_status="mismatch")
        # T4 orphan cluster + sudden white drop + polarity outlier
        t_orph = Track("t_orph", "dialogue", 326000, 327200, (0.20, 0.835, 0.80, 0.995), speaker_style="角色2#正文#1", color_hex="#938496", color_mode="core_fill", color_conf=0.67, ocr_conf=0.99, jp_text="失敗です", asr_status="match")
        # Sandwich white drop between b_00 (20000-21200) and b_01 (22000-23200) -> tighten gap <= 400ms
        t_wdrop = Track("t_wdrop", "dialogue", 21400, 21900, (0.20, 0.835, 0.80, 0.995), speaker_style="原文同色#正文#1", color_hex="#FFFFFF", color_mode="uncolored", color_conf=0.95, ocr_conf=0.99, jp_text="そうだよ", asr_status="match")
        t_pol = Track("t_pol", "dialogue", 350000, 351200, (0.20, 0.835, 0.80, 0.995), speaker_style="恋爱flag#正文#1", color_hex="#FCA8EE", color_mode="white_core_ring", color_conf=0.90, ocr_conf=0.98, jp_text="おおっ", asr_status="match")

        # Missed segments: 3 OP singing segments (<32s) + 1 mid-video + 1 outro (>=86%)
        missed = [
            {"start_ms": 5000, "end_ms": 8000, "text": "オープニング歌一", "avg_logprob": -0.2},
            {"start_ms": 10000, "end_ms": 14000, "text": "オープニング歌二", "avg_logprob": -0.2},
            {"start_ms": 18000, "end_ms": 22000, "text": "オープニング歌三", "avg_logprob": -0.2},
            {"start_ms": 290000, "end_ms": 291500, "text": "重力加速度", "avg_logprob": -0.22},
            {"start_ms": 600000, "end_ms": 605000, "text": "破滅フラグさんがXを始めた", "avg_logprob": -0.08},
        ]
        all_t = base + [t_qnum, t_pref, t_inf, t_peer, t_happy, t_ctx, t_mm, t_orph, t_wdrop, t_pol]
        cands = select_suspect_candidates(
            all_t, meta_h, cfg_h,
            suspect_ids={"t_ctx"}, gate_defect_ids={"t_ctx"}, missed_segments=missed, max_frames=16,
        )
        by_id = {c.item_id: c for c in cands}
        self.assertIn("T1_weird_text", by_id["t_qnum"].reasons)
        self.assertIn("T1_low_ocr", by_id["t_qnum"].reasons)
        self.assertIn("T1_weird_text", by_id["t_pref"].reasons)
        self.assertIn("T1_inflated_box", by_id["t_inf"].reasons)
        self.assertIn("T1_overlap_peer", by_id["t_happy"].reasons)
        self.assertIn("T2_ctx_suspect", by_id["t_ctx"].reasons)
        self.assertIn("T2_gate_defect", by_id["t_ctx"].reasons)
        self.assertIn("T3_asr_mismatch", by_id["t_mm"].reasons)
        self.assertIn("miss_03", by_id)  # mid-video missed kept
        self.assertNotIn("miss_00", by_id)  # OP skipped
        self.assertNotIn("miss_04", by_id)  # outro skipped
        self.assertIn("T4_orphan_cluster", by_id["t_orph"].reasons)
        self.assertIn("T4_white_drop", by_id["t_wdrop"].reasons)
        self.assertIn("T4_polarity_outlier", by_id["t_pol"].reasons)
        # Budget cap & priority ordering (P0 before P1 before P2)
        capped = select_suspect_candidates(all_t, meta_h, cfg_h, suspect_ids={"t_ctx"}, missed_segments=missed, max_frames=5)
        self.assertEqual(len(capped), 5)
        self.assertEqual([c.priority for c in capped], sorted(c.priority for c in capped))
        # Large clean cluster members must NOT be flagged by T4
        self.assertNotIn("b_05", by_id)

    def test_run_vision_rescue_guardrails_rescue_and_429_fallback(self):
        import json
        import httpx
        from autosub.core.audio_verify import AudioVerifyReport
        from autosub.translate.vision_rescue import run_vision_rescue

        cfg_h = load_profile("flag_chan", orientation="horizontal")
        meta_h = VideoMeta("x.mp4", 1920, 1080, 24.0, 14640, 610000)

        def _make_tracks():
            ts = [
                Track(f"m_{i}", "dialogue", 100000 + i * 2000, 101200 + i * 2000, (0.2, 0.83, 0.8, 0.99),
                      speaker_style="恋爱flag#正文#1", color_hex="#FCA8EE", color_mode="core_fill", color_conf=0.98, ocr_conf=0.98,
                      jp_text="普通の台詞", cn_text="普通台词", asr_status="match")
                for i in range(8)
            ]
            ts += [
                Track("t_happy", "dialogue", 30880, 33500, (0.21, 0.777, 0.38, 0.905), speaker_style="失恋flag#正文#1", color_hex="#7DEAFD", color_mode="core_fill", color_conf=0.98, ocr_conf=0.94, jp_text="happy", cn_text="dup", asr_status="mismatch"),
                Track("t_peer", "dialogue", 30880, 33500, (0.10, 0.835, 0.90, 0.995), speaker_style="失恋flag#正文#1", color_hex="#7DEAFD", color_mode="core_fill", color_conf=0.98, ocr_conf=0.98, jp_text="モブ美と遊園地デートに来ている!", cn_text="我和小美来游乐园约会了", asr_status="match"),
                Track("t_qnum", "dialogue", 77710, 79290, (0.37, 0.804, 0.61, 1.0), speaker_style="恋爱flag#正文#1", color_hex="#FCA8EE", color_mode="core_fill", color_conf=0.98, ocr_conf=0.82, jp_text='"3000', cn_text='"3000', asr_status="silent"),
                Track("t_keep_asr", "dialogue", 200000, 201200, (0.20, 0.835, 0.80, 0.995), speaker_style="恋爱flag#正文#1", color_hex="#FCA8EE", color_mode="core_fill", color_conf=0.98, ocr_conf=0.95, jp_text="死亡パイセン！", cn_text="死亡前辈！", asr_status="match"),
                Track("t_orph", "dialogue", 326000, 327200, (0.20, 0.835, 0.80, 0.995), speaker_style="角色2#正文#1", color_hex="#938496", color_mode="core_fill", color_conf=0.67, ocr_conf=0.99, jp_text="失敗です", cn_text="挑战失败", asr_status="match"),
            ]
            # Need >=15 colored dialogues for orphan cluster T4 trigger
            for i in range(8, 16):
                ts.append(Track(
                    f"m_{i}", "dialogue", 100000 + i * 2000, 101200 + i * 2000, (0.2, 0.83, 0.8, 0.99),
                    speaker_style="恋爱flag#正文#1", color_hex="#FCA8EE", color_mode="core_fill", color_conf=0.98, ocr_conf=0.98,
                    jp_text="普通の台詞", cn_text="普通台词", asr_status="match",
                ))
            return ts

        tracks = _make_tracks()
        audio_rep = AudioVerifyReport(
            enabled=True, model="large-v3", device="cuda", compute_type="float16",
            elapsed_sec=1.0, total_checked=len(tracks), matched=len(tracks) - 2, mismatched=1, silent=1,
            missed_segments=[
                {"start_ms": 290000, "end_ms": 291500, "text": "重力加速度", "avg_logprob": -0.2},
                {"start_ms": 400000, "end_ms": 402000, "text": "本当に大丈夫なの", "avg_logprob": -0.1},
            ],
        )

        def mock_ok(req: httpx.Request) -> httpx.Response:
            ans = [
                # Concurrent duplicate fix MUST auto-convert to drop!
                {"id": "t_happy", "action": "fix", "jp_text": "モブ美と遊園地デートに来ている!", "cn_text": "我和小美来游乐园约会了", "color_owner": "", "reason": "误读"},
                # Comic misread fixed cleanly
                {"id": "t_qnum", "action": "fix", "jp_text": "うう…", "cn_text": "呜呜…", "color_owner": "#123456", "reason": "气泡字体误读"},
                # Whisper-matched non-overlapping track drop MUST be blocked!
                {"id": "t_keep_asr", "action": "drop", "jp_text": "", "cn_text": "", "color_owner": "", "reason": "误判"},
                # Valid cluster reassignment accepted (never invents hex)
                {"id": "t_orph", "action": "keep", "jp_text": "失敗です", "cn_text": "挑战失败", "color_owner": "原文同色#正文#1", "reason": "旁白白字"},
                # Flag card dismissed
                {"id": "miss_00", "action": "no_subtitle", "jp_text": "", "cn_text": "", "color_owner": "", "reason": "举旗转场卡"},
                # Genuine missed dialogue rescued (MUST specify position="bottom")
                {"id": "miss_01", "action": "rescue_new", "position": "bottom", "jp_text": "本当に大丈夫なの？", "cn_text": "真的没关系吗？", "color_owner": "恋爱flag#正文#1", "reason": "底栏漏轴"},
            ]
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(ans, ensure_ascii=False)}]}}]})

        with httpx.Client(transport=httpx.MockTransport(mock_ok)) as cli:
            tracks, vr = run_vision_rescue(
                "dummy.mp4", tracks, meta_h, cfg_h,
                audio_rep=audio_rep, suspect_ids={"t_keep_asr"},
                api_key="DUMMY_TEST_KEY", http_client=cli,
                crop_extractor=lambda *_: b"\xff\xd8\xff\xe0FAKEJPEG",
            )
        tmap = {t.id: t for t in tracks}
        self.assertEqual(vr.tracks_dropped, 1)
        self.assertEqual(tmap["t_happy"].kind, "decor")
        self.assertEqual(tmap["t_qnum"].jp_text, "うう…")
        self.assertEqual(tmap["t_qnum"].cn_text, "呜呜…")
        # Invalid hex '#123456' MUST be ignored
        self.assertEqual(tmap["t_qnum"].color_hex, "#FCA8EE")
        # Whisper-matched track MUST survive blocked drop
        self.assertEqual(tmap["t_keep_asr"].kind, "dialogue")
        # Orphan color reassigned to valid cluster
        self.assertEqual(tmap["t_orph"].speaker_style, "原文同色#正文#1")
        self.assertEqual(tmap["t_orph"].color_hex, "#FFFFFF")
        # Missed segment 0 dismissed, missed segment 1 rescued
        self.assertEqual(vr.missed_dismissed, 1)
        self.assertEqual(vr.missed_rescued, 1)
        self.assertEqual(len(audio_rep.missed_segments), 0)
        self.assertTrue(any(t.jp_text == "本当に大丈夫なの？" and t.cn_text == "真的没关系吗？" for t in tracks))

        # 429 fallback across all models MUST silently preserve tracks without crashing
        tracks_429 = _make_tracks()
        with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(429, text="quota"))) as cli:
            tracks_out, vr_429 = run_vision_rescue(
                "dummy.mp4", tracks_429, meta_h, cfg_h,
                api_key="DUMMY_TEST_KEY", http_client=cli,
                crop_extractor=lambda *_: b"\xff\xd8\xff\xe0FAKEJPEG",
            )
        self.assertEqual(len(tracks_out), len(tracks_429))
        self.assertEqual(vr_429.tracks_dropped, 0)
        self.assertIn("HTTP_429", vr_429.error)

        # Low-sat gray orphan (#938496) MUST NOT remap to saturated pink; banner rescue_new MUST dismiss
        tracks_g = _make_tracks()
        ar_g = AudioVerifyReport(
            enabled=True, model="large-v3", device="cuda", compute_type="float16",
            elapsed_sec=1.0, total_checked=len(tracks_g), matched=len(tracks_g), mismatched=0, silent=0,
            missed_segments=[{"start_ms": 290000, "end_ms": 291500, "text": "重力加速度", "avg_logprob": -0.2}],
        )

        def mock_guard(req: httpx.Request) -> httpx.Response:
            ans = [
                {"id": "t_orph", "action": "keep", "position": "", "jp_text": "失敗です", "cn_text": "挑战失败", "color_owner": "恋爱flag#正文#1", "reason": "误猜粉色"},
                {"id": "miss_00", "action": "rescue_new", "position": "banner", "jp_text": "重力加速度", "cn_text": "重力加速度", "color_owner": "", "reason": "举旗卡"},
            ]
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(ans, ensure_ascii=False)}]}}]})

        with httpx.Client(transport=httpx.MockTransport(mock_guard)) as cli:
            tracks_g, vr_g = run_vision_rescue(
                "dummy.mp4", tracks_g, meta_h, cfg_h, audio_rep=ar_g,
                api_key="DUMMY_TEST_KEY", http_client=cli,
                crop_extractor=lambda *_: b"\xff\xd8\xff\xe0FAKEJPEG",
            )
        t_orph_g = next(t for t in tracks_g if t.id == "t_orph")
        self.assertEqual(t_orph_g.speaker_style, "角色2#正文#1")
        self.assertEqual(vr_g.missed_rescued, 0)
        self.assertEqual(vr_g.missed_dismissed, 1)
        self.assertEqual(len(ar_g.missed_segments), 0)


class TestFlagChanOpAndTransition(unittest.TestCase):
    """Covers Review Focus 1-5: Flag-chan built-in OP pHash, FPS-independent skip, transition cards, dual-layer ASS, vision rescue."""

    def test_flag_chan_horizontal_vs_vertical_op_and_transition_config(self):
        import json, shutil, tempfile
        from unittest import mock
        from autosub.config import profiles as prof_mod

        fc_h = load_profile("flag_chan", orientation="horizontal")
        self.assertEqual([t.name for t in fc_h.op_phash_templates], ["远古OP", "旧OP", "新OP-长", "新OP-短"])
        self.assertIsNotNone(fc_h.transition)
        assert fc_h.transition is not None
        self.assertTrue(fc_h.transition.enabled)
        self.assertEqual(fc_h.transition.style, "转场#1")
        self.assertEqual(len(fc_h.transition.anchor_phash_bits), 64)
        self.assertEqual(fc_h.transition.ocr_roi, (0.12, 0.18, 0.92, 0.68))

        fc_v = load_profile("flag_chan", orientation="vertical")
        self.assertEqual(fc_v.op_phash_templates, [])
        self.assertIsNone(fc_v.transition)

        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            for fn in ("_universal_base.json", "flag_chan.json"):
                shutil.copy2(prof_mod.PROFILES_DIR / fn, tmp_dir / fn)
            with mock.patch.object(prof_mod, "PROFILES_DIR", tmp_dir):
                prof_mod.save_profile_editable({
                    "key": "flag_chan",
                    "display_name": "全力回避 Flag 酱",
                    "style_instructions": "测试保留字段",
                    "glossary": {"モブ男": "路人男"},
                })
                raw_after = json.loads((tmp_dir / "flag_chan.json").read_text(encoding="utf-8"))
                self.assertEqual(len(raw_after["horizontal"]["op_phash_templates"]), 4)
                self.assertTrue(raw_after["horizontal"]["transition"]["enabled"])

    def test_phash_op_matcher_boundary_fps_independent_and_long_op_precedence(self):
        import tempfile
        from autosub.config.schema import OpPhashTemplate, OpScriptLine
        from autosub.timing.op_matcher import build_op_tracks, detect_phash_op_in_video, phash_u64
        from autosub.translate.api_translator import evaluate_translation_gate
        from autosub.translate.prompt_pack import _translatable_tracks

        def _make_pattern(seed: int) -> np.ndarray:
            img = np.zeros((180, 320, 3), dtype=np.uint8)
            rng = np.random.default_rng(seed)
            for _ in range(18):
                x1, x2 = sorted(rng.integers(0, 320, size=2).tolist())
                y1, y2 = sorted(rng.integers(0, 180, size=2).tolist())
                col = [int(c) for c in rng.integers(0, 256, size=3)]
                cv2.rectangle(img, (x1, y1), (max(x1 + 10, x2), max(y1 + 10, y2)), col, -1)
            return img

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fps = 30.0
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            pat_bg = _make_pattern(1)
            pat_long = _make_pattern(101)
            pat_short = _make_pattern(202)
            # Re-encode single frames with mp4v lossy codec so we measure actual decoded pHash
            probe_long = root / "probe_long.mp4"
            probe_short = root / "probe_short.mp4"
            for pp, pf in ((probe_long, pat_long), (probe_short, pat_short)):
                vw = cv2.VideoWriter(str(pp), fourcc, fps, (320, 180))
                for _ in range(3):
                    vw.write(pf)
                vw.release()
            cap_l = cv2.VideoCapture(str(probe_long))
            _, dec_long = cap_l.read()
            cap_l.release()
            cap_s = cv2.VideoCapture(str(probe_short))
            _, dec_short = cap_s.read()
            cap_s.release()
            h_long = phash_u64(dec_long)
            h_short = phash_u64(dec_short)

            # Build 30s video @ 30fps: t=1.0s has pat_long, t=4.0s has pat_short
            vid = root / "op30.mp4"
            vw = cv2.VideoWriter(str(vid), fourcc, fps, (320, 180))
            for i in range(int(30 * fps)):
                if int(1.0 * fps) <= i < int(1.3 * fps):
                    vw.write(pat_long)
                elif int(4.0 * fps) <= i < int(4.3 * fps):
                    vw.write(pat_short)
                else:
                    vw.write(pat_bg)
            vw.release()

            # Boundary checks against exact 10-bit (accepted via <=) / 11-bit (rejected) flips on h_short
            bits_10 = f"{h_short ^ ((1 << 10) - 1):064b}"
            bits_11 = f"{h_short ^ ((1 << 11) - 1):064b}"
            tpl_10 = OpPhashTemplate(
                name="新OP-短",
                phash_bits=bits_10,
                skip_sec=25.66,
                match_threshold=10,
                script=[OpScriptLine("绝对回收Death Flag决不放弃", 1.708, 5.3, "开场白")],
            )
            tpl_11 = OpPhashTemplate(
                name="新OP-短",
                phash_bits=bits_11,
                skip_sec=25.66,
                match_threshold=10,
                script=[OpScriptLine("绝对回收Death Flag决不放弃", 1.708, 5.3, "开场白")],
            )
            hit_10 = detect_phash_op_in_video(vid, [tpl_10])
            self.assertIsNotNone(hit_10)
            assert hit_10 is not None
            self.assertLessEqual(abs(hit_10.start_ms - 4000), 100)
            # FPS independence: end_ms - start_ms uses skip_sec=25.66 (NOT 616/30=20.53s)
            self.assertGreaterEqual(hit_10.end_ms - hit_10.start_ms, 25500)
            self.assertIsNone(detect_phash_op_in_video(vid, [tpl_11]))

            # Precedence: 新OP-长 (at t=1.0s) MUST beat 新OP-短 (at t=4.0s)
            tpl_long = OpPhashTemplate(
                name="新OP-长",
                phash_bits=f"{h_long:064b}",
                skip_sec=20.0,
                match_threshold=10,
                script=[
                    OpScriptLine("flag回收", 0.4, 2.15, "旁白#1"),
                    OpScriptLine("绝对回收Death Flag决不放弃", 2.5, 5.0, "开场白"),
                ],
            )
            hit_prec = detect_phash_op_in_video(vid, [tpl_10, tpl_long])
            self.assertIsNotNone(hit_prec)
            assert hit_prec is not None
            self.assertEqual(hit_prec.name, "新OP-长")
            self.assertLessEqual(abs(hit_prec.start_ms - 1000), 100)

            op_tracks = build_op_tracks(hit_prec, duration_ms=30000)
            self.assertEqual(len(op_tracks), 2)
            self.assertTrue(all(t.kind == "op" and t.jp_text == "" and t.cn_text for t in op_tracks))
            self.assertEqual(_translatable_tracks(op_tracks), [])
            self.assertTrue(evaluate_translation_gate(op_tracks)["passed"])

    def test_transition_detector_flag_card_and_ocr_roi_prop_exclusion(self):
        import tempfile
        from autosub.config.schema import TransitionDetectorConfig
        from autosub.timing.transition_detector import TransitionTracker, extract_transition_tracks, is_transition_card_frame

        # Construct synthetic yellow-border (#FAED30 -> BGR 48,237,250) + white-center card
        card = np.full((360, 640, 3), (48, 237, 250), dtype=np.uint8)
        cv2.rectangle(card, (90, 80), (550, 275), (255, 255, 255), -1)
        normal = np.full((360, 640, 3), (60, 65, 80), dtype=np.uint8)
        tcfg = TransitionDetectorConfig(
            enabled=True,
            style="转场#1",
            mode="flag_card",
            anchor_phash_bits="",
            ocr_roi=(0.12, 0.18, 0.92, 0.68),
            min_duration_ms=400,
            max_duration_ms=6000,
            merge_gap_ms=400,
        )
        ok_c, kind_c, _ = is_transition_card_frame(card, tcfg)
        self.assertTrue(ok_c)
        self.assertEqual(kind_c, "flag_card")
        self.assertFalse(is_transition_card_frame(normal, tcfg)[0])

        # Flag-interior box kept; bottom chibi `死` T-shirt box rejected!
        class FakeCardDet:
            provider = "fake"
            def detect(self, bgr):
                # Normalized: flag text y=0.35..0.55; chibi T-shirt `死` y=0.77..0.85
                return [
                    DetBox(160.0, 126.0, 480.0, 198.0, score=0.98),
                    DetBox(288.0, 277.0, 352.0, 306.0, score=0.99),
                ]

        class FakeCardRec:
            provider = "fake"
            def recognize_batch(self, crops):
                # Only 1 crop (flag text) should ever be passed!
                return [("重力加速度", 0.99)] * len(crops)

        tracker = TransitionTracker(tcfg, fps=10.0, raw_win=None)
        for i in range(8):
            tracker.observe(i, i * 100, card)
        tracker.flush_at(None)
        self.assertEqual(len(tracker.segments), 1)
        # Adaptive merge gap at low sample_fps=2.0 (500ms spacing > legacy 400ms threshold)
        low_fps_tracker = TransitionTracker(tcfg, fps=24.0, raw_win=None, sample_fps=2.0)
        for i in range(4):
            low_fps_tracker.observe(i * 12, i * 500, card)
        low_fps_tracker.flush_at(None)
        self.assertEqual(len(low_fps_tracker.segments), 1)
        self.assertGreaterEqual(low_fps_tracker.segments[0].end_ms - low_fps_tracker.segments[0].start_ms, 1500)
        cfg = load_profile("flag_chan", orientation="horizontal")
        tr_tracks = extract_transition_tracks(tracker.segments, tcfg, cfg, FakeCardDet(), FakeCardRec())
        self.assertEqual(len(tr_tracks), 1)
        self.assertEqual(tr_tracks[0].kind, "transition")
        self.assertEqual(tr_tracks[0].jp_text, "重力加速度")
        self.assertEqual(tr_tracks[0].speaker_style, "转场#1")
        self.assertIsNone(tr_tracks[0].pos_x)
        self.assertIsNone(tr_tracks[0].pos_y)

        # Single-pass run_det_track integration suppresses dialogue during card
        with tempfile.TemporaryDirectory() as td:
            vp = Path(td) / "card_ep.mp4"
            vw = cv2.VideoWriter(str(vp), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (640, 360))
            for i in range(30):
                vw.write(card if 10 <= i < 20 else normal)
            vw.release()
            cfg2 = load_profile("flag_chan", orientation="horizontal")
            cfg2.timing.sample_fps = 5.0
            cfg2.timing.secondary_rec_conf = 0.0
            assert cfg2.transition is not None
            cfg2.transition.mode = "flag_card"
            cfg2.transition.anchor_phash_bits = ""
            tracks, tel = run_det_track(vp, cfg2, detector=FakeCardDet(), recognizer=FakeCardRec())
            self.assertEqual(tel["counts_by_kind"]["transition"], 1)
            t_tr = [t for t in tracks if t.kind == "transition"][0]
            self.assertEqual(t_tr.jp_text, "重力加速度")
            # No dialogue track leaked inside transition window
            for t in tracks:
                if t.kind == "dialogue":
                    mid = 0.5 * (t.start_ms + t.end_ms)
                    self.assertFalse(t_tr.start_ms <= mid < t_tr.end_ms)

    def test_ass_multiborder_dual_layer_transition_and_single_layer_op_idempotent(self):
        import tempfile
        from autosub.core.ass_io import embed_multiborder, write_master_ass

        cfg = load_profile("flag_chan", orientation="horizontal")
        meta = VideoMeta(path="flag.mp4", width=1920, height=1080, fps=24.0, total_frames=2400, duration_ms=100000)
        tracks = [
            Track(id="op_01", kind="op", start_ms=1000, end_ms=3000, bbox=(0.2, 0.8, 0.8, 0.9), speaker_style="旁白#1", jp_text="", cn_text="flag回收"),
            Track(id="op_02", kind="op", start_ms=5000, end_ms=8000, bbox=(0.2, 0.8, 0.8, 0.9), speaker_style="开场白", jp_text="", cn_text="绝对回收Death Flag决不放弃"),
            Track(id="t_0001", kind="transition", start_ms=20000, end_ms=22500, bbox=(0.25, 0.35, 0.75, 0.55), speaker_style="转场#1", jp_text="重力加速度", cn_text="重力加速度"),
        ]
        layout_tracks(tracks, meta, cfg)
        for tr in tracks:
            self.assertIsNone(tr.pos_x)
            self.assertIsNone(tr.pos_y)
            self.assertIsNone(tr.alignment)

        with tempfile.TemporaryDirectory() as td:
            m_ass = Path(td) / "m.ass"
            f1_ass = Path(td) / "f1.ass"
            f2_ass = Path(td) / "f2.ass"
            write_master_ass(tracks, meta, cfg, m_ass)
            embed_multiborder(m_ass, cfg, f1_ass)
            embed_multiborder(f1_ass, cfg, f2_ass)
            txt1 = f1_ass.read_text(encoding="utf-8-sig")
            txt2 = f2_ass.read_text(encoding="utf-8-sig")
            self.assertEqual(txt1, txt2)
            # 开场白 stays single-layer
            kcb_lines = [ln for ln in txt1.splitlines() if ln.startswith("Dialogue:") and ",开场白," in ln]
            self.assertEqual(len(kcb_lines), 1)
            # 转场#1 expands to Layer 0 转场#2 + Layer 1 转场#1 (without \pos)
            tr_l0 = [ln for ln in txt1.splitlines() if ln.startswith("Dialogue: 0,") and ",转场#2," in ln]
            tr_l1 = [ln for ln in txt1.splitlines() if ln.startswith("Dialogue: 1,") and ",转场#1," in ln]
            self.assertEqual(len(tr_l0), 1)
            self.assertEqual(len(tr_l1), 1)
            self.assertNotIn("\\pos(", tr_l1[0])
            # 旁白#1 expands to Layer 0 旁白#2 + Layer 1 旁白#1
            nb_l0 = [ln for ln in txt1.splitlines() if ln.startswith("Dialogue: 0,") and ",旁白#2," in ln]
            nb_l1 = [ln for ln in txt1.splitlines() if ln.startswith("Dialogue: 1,") and ",旁白#1," in ln]
            self.assertEqual(len(nb_l0), 1)
            self.assertEqual(len(nb_l1), 1)

    def test_vision_rescue_transition_card_fixes_stylized_text_and_blocks_drop_and_color(self):
        import json
        import httpx
        from autosub.translate.vision_rescue import run_vision_rescue, select_suspect_candidates

        cfg_h = load_profile("flag_chan", orientation="horizontal")
        meta_h = VideoMeta(path="flag.mp4", width=1920, height=1080, fps=24.0, total_frames=14400, duration_ms=600000)
        tracks = [
            Track(id="t_tr1", kind="transition", start_ms=503500, end_ms=505700, bbox=(0.3, 0.4, 0.7, 0.6), speaker_style="转场#1", color_hex="#FFFFFF", color_mode="uncolored", jp_text="そしC…", cn_text="然后…", ocr_conf=0.54),
            Track(id="t_tr2", kind="transition", start_ms=146000, end_ms=148200, bbox=(0.25, 0.35, 0.75, 0.55), speaker_style="转场#1", color_hex="#FFFFFF", color_mode="uncolored", jp_text="", cn_text="", ocr_conf=0.0),
            Track(id="t_d1", kind="dialogue", start_ms=30000, end_ms=31500, bbox=(0.2, 0.84, 0.8, 0.94), speaker_style="路人男#正文#1", color_hex="#39A4FC", jp_text="俺の名はモブ男！", cn_text="我叫路人男！", ocr_conf=0.98),
        ]
        cands = select_suspect_candidates(tracks, meta_h, cfg_h)
        tr_cands = [c for c in cands if c.track_id in ("t_tr1", "t_tr2")]
        self.assertEqual(len(tr_cands), 2)
        for c in tr_cands:
            self.assertIn("T1_transition_card", c.reasons)
            self.assertEqual(c.crop_mode, "full_frame")

        def mock_handler(req: httpx.Request) -> httpx.Response:
            ans = [
                {"id": "t_tr1", "action": "fix", "position": "", "jp_text": "そして…", "cn_text": "然后……。", "color_owner": "路人男#正文#1", "reason": "手写体修正"},
                {"id": "t_tr2", "action": "drop", "position": "", "jp_text": "", "cn_text": "", "color_owner": "", "reason": "误判尝试删除"},
            ]
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(ans, ensure_ascii=False)}]}}]})

        with httpx.Client(transport=httpx.MockTransport(mock_handler)) as cli:
            out_tracks, rep = run_vision_rescue(
                "dummy.mp4", tracks, meta_h, cfg_h,
                api_key="DUMMY_TEST_KEY", http_client=cli,
                crop_extractor=lambda *_: b"\xff\xd8\xff\xe0FAKEJPEG",
            )
        t1 = next(t for t in out_tracks if t.id == "t_tr1")
        t2 = next(t for t in out_tracks if t.id == "t_tr2")
        self.assertEqual(t1.jp_text, "そして…")
        self.assertEqual(t1.cn_text, "然后……")
        self.assertEqual(t1.speaker_style, "转场#1")
        self.assertGreaterEqual(t1.ocr_conf, 0.95)
        self.assertEqual(t2.kind, "transition")
        self.assertEqual(rep.tracks_dropped, 0)


class TestCodexReviewFixes(unittest.TestCase):
    """Regression coverage for Codex adversarial review findings (P1-1..P1-5, P2-1..P2-3)."""

    def test_audio_verify_silent_transition_does_not_suppress_missed_speech(self):
        from autosub.core.audio_verify import AsrSegment, AsrWord, align_asr_to_tracks

        silent_tr = Track(
            id="t_tr_silent", kind="transition", start_ms=10000, end_ms=12000,
            bbox=(0.2, 0.3, 0.8, 0.6), speaker_style="转场#1", jp_text="第1章", ocr_conf=0.9,
        )
        words = [AsrWord(start_ms=10200, end_ms=11600, text="危ないよ", prob=0.95)]
        segs = [AsrSegment(start_ms=10200, end_ms=11600, text="危ないよ", avg_logprob=-0.1, no_speech_prob=0.02)]
        out, stats = align_asr_to_tracks([silent_tr], words, segs, duration_ms=60000)
        self.assertEqual(out[0].asr_status, "mismatch")
        self.assertEqual(len(stats["missed_segments"]), 1)

        # Voiced transition card matching Whisper SHOULD cover the segment
        voiced_tr = Track(
            id="t_tr_voiced", kind="transition", start_ms=20000, end_ms=22000,
            bbox=(0.2, 0.3, 0.8, 0.6), speaker_style="转场#1", jp_text="危ないよ", ocr_conf=0.9,
        )
        words2 = [AsrWord(start_ms=20200, end_ms=21600, text="危ないよ", prob=0.95)]
        segs2 = [AsrSegment(start_ms=20200, end_ms=21600, text="危ないよ", avg_logprob=-0.1, no_speech_prob=0.02)]
        out2, stats2 = align_asr_to_tracks([voiced_tr], words2, segs2, duration_ms=60000)
        self.assertEqual(out2[0].asr_status, "match")
        self.assertEqual(len(stats2["missed_segments"]), 0)

    def test_transition_ocr_roi_clamps_cross_boundary_box_and_rejects_mostly_outside(self):
        from types import SimpleNamespace
        from autosub.timing.transition_detector import TransitionSegment, extract_transition_tracks

        cfg_h = load_profile("flag_chan", orientation="horizontal")
        assert cfg_h.transition is not None
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        roi_y2 = int(round(cfg_h.transition.ocr_roi[3] * 1080))  # 734
        # Mark pixels below roi_y2 bright red so any bleed is immediately detectable
        frame[roi_y2:, :, 2] = 255

        box_a = SimpleNamespace(x1=500, y1=540, x2=1200, y2=780)   # inside ratio ~0.81 -> clamped
        box_b = SimpleNamespace(x1=500, y1=600, x2=1200, y2=1000)  # inside ratio ~0.335 -> rejected
        captured_crops: list[np.ndarray] = []

        class _FakeDet:
            def detect(self, _fr):
                return [box_a, box_b]

        class _FakeRec:
            def recognize_batch(self, crops):
                captured_crops.extend(crops)
                return [("テスト", 0.95) for _ in crops]

        seg = TransitionSegment(
            start_ms=5000, end_ms=7000, start_fidx=120, end_fidx=168,
            rep_fidx=144, rep_frame=frame, match_kind="flag_card",
        )
        tracks = extract_transition_tracks([seg], cfg_h.transition, cfg_h, _FakeDet(), _FakeRec())
        self.assertEqual(len(tracks), 1)
        self.assertEqual(len(captured_crops), 1)
        self.assertLessEqual(tracks[0].bbox[3], cfg_h.transition.ocr_roi[3])
        self.assertEqual(int(np.max(captured_crops[0][:, :, 2])), 0)

    def test_op_phash_grace_window_prefers_long_op_and_transition_equal_threshold(self):
        import tempfile
        import cv2
        from autosub.config.schema import OpPhashTemplate, OpScriptLine, TransitionDetectorConfig
        from autosub.timing.op_matcher import detect_phash_op_in_video, phash_u64
        from autosub.timing.transition_detector import is_transition_card_frame

        def _pat(seed: int) -> np.ndarray:
            rng = np.random.default_rng(seed)
            return cv2.resize(rng.integers(0, 255, (18, 32, 3), dtype=np.uint8), (320, 180), interpolation=cv2.INTER_NEAREST)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fps = 24.0
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            pat_bg, pat_hit = _pat(11), _pat(77)
            probe = root / "probe.mp4"
            vw = cv2.VideoWriter(str(probe), fourcc, fps, (320, 180))
            for _ in range(3):
                vw.write(pat_hit)
            vw.release()
            cap = cv2.VideoCapture(str(probe))
            _, dec = cap.read()
            cap.release()
            h_hit = phash_u64(dec)

            vid = root / "grace.mp4"
            vw = cv2.VideoWriter(str(vid), fourcc, fps, (320, 180))
            for i in range(int(10 * fps)):
                vw.write(pat_hit if int(1.0 * fps) <= i < int(2.2 * fps) else pat_bg)
            vw.release()

            # Short OP has dist=0, Long OP has dist=4 at exact threshold=4 within 1.5s grace window
            tpl_short = OpPhashTemplate(
                name="新OP-短", phash_bits=f"{h_hit:064b}", skip_sec=25.66, match_threshold=10,
                script=[OpScriptLine("短", 0.0, 1.0, "开场白")],
            )
            tpl_long = OpPhashTemplate(
                name="新OP-长", phash_bits=f"{h_hit ^ ((1 << 4) - 1):064b}", skip_sec=48.45, match_threshold=4,
                script=[OpScriptLine("长", 0.0, 1.0, "旁白#1")],
            )
            hit = detect_phash_op_in_video(vid, [tpl_short, tpl_long])
            self.assertIsNotNone(hit)
            assert hit is not None
            self.assertEqual(hit.name, "新OP-长")

        # Transition legacy_phash exact equality min_d == legacy_threshold MUST match
        frame = _pat(33)
        roi = (0.15, 0.74, 0.85, 0.84)
        fh, fw = frame.shape[:2]
        sw = frame[int(roi[1] * fh):int(roi[3] * fh), int(roi[0] * fw):int(roi[2] * fw)]
        sh = phash_u64(sw)
        tcfg_eq = TransitionDetectorConfig(
            enabled=True, mode="phash_only", legacy_roi=roi,
            legacy_hashes=[f"{sh ^ ((1 << 8) - 1):064b}"], legacy_threshold=8,
        )
        matched_eq, kind_eq, _ = is_transition_card_frame(frame, tcfg_eq)
        self.assertTrue(matched_eq)
        self.assertEqual(kind_eq, "legacy_phash")
        tcfg_over = TransitionDetectorConfig(
            enabled=True, mode="phash_only", legacy_roi=roi,
            legacy_hashes=[f"{sh ^ ((1 << 9) - 1):064b}"], legacy_threshold=8,
        )
        self.assertFalse(is_transition_card_frame(frame, tcfg_over)[0])

    def test_vision_rescue_blocks_unaligned_rescue_new_and_card_overlap(self):
        import json
        import httpx
        from autosub.core.audio_verify import AudioVerifyReport
        from autosub.translate.vision_rescue import run_vision_rescue

        cfg_h = load_profile("flag_chan", orientation="horizontal")
        meta_h = VideoMeta("x.mp4", 1920, 1080, 24.0, 14400, 600000)
        tracks = [
            Track("t_tr", "transition", 20000, 22000, (0.2, 0.35, 0.8, 0.6), speaker_style="转场#1", jp_text="第2話", ocr_conf=0.9),
            Track("t_d", "dialogue", 10000, 11500, (0.2, 0.83, 0.8, 0.96), speaker_style="路人男#正文#1", color_hex="#39A4FC", jp_text="普通", cn_text="普通", ocr_conf=0.98),
        ]
        ar = AudioVerifyReport(
            enabled=True, model="large-v3", device="cuda", compute_type="float16",
            elapsed_sec=0.5, total_checked=2, matched=2, mismatched=0, silent=0,
            missed_segments=[
                {"start_ms": 15000, "end_ms": 16500, "text": "やめてくれよ", "avg_logprob": -0.1},
                {"start_ms": 20100, "end_ms": 21900, "text": "ちょっと待って", "avg_logprob": -0.1},
            ],
        )

        def mock_handler(_req: httpx.Request) -> httpx.Response:
            ans = [
                {"id": "miss_00", "action": "rescue_new", "position": "bottom", "jp_text": "絶叫コースター", "cn_text": "尖叫过山车", "color_owner": "", "reason": "顶部标题误捞"},
                {"id": "miss_01", "action": "rescue_new", "position": "bottom", "jp_text": "ちょっとまって", "cn_text": "等一下", "color_owner": "", "reason": "与转场重叠"},
            ]
            # Deliberately give miss_01 different text (low asr_sim) to trigger overlap block
            ans[1]["jp_text"] = "第2話"
            ans[1]["cn_text"] = "第2话"
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(ans, ensure_ascii=False)}]}}]})

        with httpx.Client(transport=httpx.MockTransport(mock_handler)) as cli:
            out_tracks, rep = run_vision_rescue(
                "dummy.mp4", tracks, meta_h, cfg_h, audio_rep=ar,
                api_key="DUMMY_TEST_KEY", http_client=cli,
                crop_extractor=lambda *_: b"\xff\xd8\xff\xe0FAKEJPEG",
            )
        self.assertEqual(rep.missed_rescued, 0)
        self.assertEqual(len(out_tracks), 2)
        actions = {d["id"]: d["action"] for d in rep.details}
        self.assertEqual(actions["miss_00"], "rescue_blocked_asr_mismatch")
        # Note: miss_01 is blocked first by asr_mismatch (sim~0) unless sim>=0.30; verify un-dismissed
        self.assertIn(actions["miss_01"], ("rescue_blocked_asr_mismatch", "rescue_blocked_card_overlap"))
        self.assertEqual(len(ar.missed_segments), 2)

        # Direct card-overlap check when asr_sim is in [0.30, 0.60)
        ar2 = AudioVerifyReport(
            enabled=True, model="large-v3", device="cuda", compute_type="float16",
            elapsed_sec=0.5, total_checked=2, matched=2, mismatched=0, silent=0,
            missed_segments=[{"start_ms": 20100, "end_ms": 21900, "text": "あいうえおかき", "avg_logprob": -0.1}],
        )

        def mock_ov(_req: httpx.Request) -> httpx.Response:
            ans = [{"id": "miss_00", "action": "rescue_new", "position": "bottom", "jp_text": "あいうさしすせ", "cn_text": "啊", "color_owner": "", "reason": "重叠"}]
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(ans, ensure_ascii=False)}]}}]})

        with httpx.Client(transport=httpx.MockTransport(mock_ov)) as cli:
            out2, rep2 = run_vision_rescue(
                "dummy.mp4", list(tracks), meta_h, cfg_h, audio_rep=ar2,
                api_key="DUMMY_TEST_KEY", http_client=cli,
                crop_extractor=lambda *_: b"\xff\xd8\xff\xe0FAKEJPEG",
            )
        self.assertEqual(rep2.missed_rescued, 0)
        self.assertEqual(len(out2), 2)
        self.assertEqual(rep2.details[0]["action"], "rescue_blocked_card_overlap")

    def test_vision_rescue_blocks_drop_on_high_conf_bottom_mismatch_without_peer(self):
        import json
        import httpx
        from autosub.translate.vision_rescue import run_vision_rescue

        cfg_h = load_profile("flag_chan", orientation="horizontal")
        meta_h = VideoMeta("x.mp4", 1920, 1080, 24.0, 14400, 600000)
        tracks = [
            Track("t_hi", "dialogue", 10000, 11500, (0.2, 0.83, 0.8, 0.96), speaker_style="恋爱flag#正文#1", color_hex="#FCA8EE", jp_text="やめてよ！", cn_text="住手啊！", ocr_conf=0.92, asr_status="mismatch"),
            Track("t_lo", "dialogue", 20000, 21500, (0.2, 0.83, 0.8, 0.96), speaker_style="恋爱flag#正文#1", color_hex="#FCA8EE", jp_text="やめてよ！", cn_text="住手啊！", ocr_conf=0.60, asr_status="mismatch"),
            Track("t_prop", "dialogue", 30000, 31500, (0.2, 0.83, 0.8, 0.96), speaker_style="恋爱flag#正文#1", color_hex="#FCA8EE", jp_text="営業時間", cn_text="营业时间", ocr_conf=0.95, asr_status="mismatch", note="[语音疑似画面道具字]"),
        ]

        def mock_drop(_req: httpx.Request) -> httpx.Response:
            ans = [
                {"id": "t_hi", "action": "drop", "position": "", "jp_text": "", "cn_text": "", "color_owner": "", "reason": "误删高置信"},
                {"id": "t_lo", "action": "drop", "position": "", "jp_text": "", "cn_text": "", "color_owner": "", "reason": "低置信杂字"},
                {"id": "t_prop", "action": "drop", "position": "", "jp_text": "", "cn_text": "", "color_owner": "", "reason": "道具杂字"},
            ]
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(ans, ensure_ascii=False)}]}}]})

        with httpx.Client(transport=httpx.MockTransport(mock_drop)) as cli:
            out, rep = run_vision_rescue(
                "dummy.mp4", tracks, meta_h, cfg_h,
                suspect_ids={"t_hi", "t_lo", "t_prop"},
                api_key="DUMMY_TEST_KEY", http_client=cli,
                crop_extractor=lambda *_: b"\xff\xd8\xff\xe0FAKEJPEG",
            )
        tmap = {t.id: t for t in out}
        self.assertEqual(tmap["t_hi"].kind, "dialogue")
        self.assertEqual(tmap["t_lo"].kind, "decor")
        self.assertEqual(tmap["t_prop"].kind, "decor")
        self.assertTrue(any(d["id"] == "t_hi" and d["action"] == "drop_blocked_mismatch" for d in rep.details))

    def test_vision_rescue_records_crop_error_diagnostics_on_missing_video(self):
        from autosub.translate.vision_rescue import run_vision_rescue

        cfg_h = load_profile("flag_chan", orientation="horizontal")
        meta_h = VideoMeta("missing_video_for_test.mp4", 1920, 1080, 24.0, 2400, 100000)
        tracks = [
            Track("t_bad", "dialogue", 1000, 2500, (0.2, 0.83, 0.8, 0.96), speaker_style="恋爱flag#正文#1", color_hex="#FCA8EE", jp_text="??", cn_text="??", ocr_conf=0.4),
        ]
        _, rep = run_vision_rescue(
            "nonexistent_path_xyz_999.mp4", tracks, meta_h, cfg_h,
            suspect_ids={"t_bad"}, api_key="DUMMY_TEST_KEY",
        )
        self.assertEqual(rep.error, "no_crops_extracted")
        self.assertTrue(any(d.get("action") == "crop_error" and d.get("error") for d in rep.details))

    def test_ui_server_parse_bool_handles_string_false(self):
        from autosub.ui_server import _parse_bool

        self.assertIs(_parse_bool("false", True), False)
        self.assertIs(_parse_bool("0", True), False)
        self.assertIs(_parse_bool("no", True), False)
        self.assertIs(_parse_bool("", True), False)
        self.assertIs(_parse_bool("true", False), True)
        self.assertIs(_parse_bool("1", False), True)
        self.assertIs(_parse_bool(False, True), False)
        self.assertIs(_parse_bool(None, True), True)
        self.assertIs(_parse_bool(None, False), False)


class TestArm2TranslationAndUb16Fixes(unittest.TestCase):
    """Regression coverage for Arm 2 translation architecture, Gemma fallback, and Ub16F9RjqIg fixes."""

    def test_arm2_adaptive_batching_single_shot_vs_style_bible_chunks(self):
        import json
        import httpx
        from autosub.translate.api_translator import translate_tracks

        cfg = load_profile("flag_chan", orientation="horizontal")
        self.assertEqual(cfg.translation.batch_size, 56)

        # Case A: <=80 lines -> single-shot (1 POST, no style bible, JSON MIME enabled)
        small = [Track(f"t_{i:04d}", "dialogue", i * 1000, i * 1000 + 800, (0.2, 0.83, 0.8, 0.96), jp_text=f"テスト{i}") for i in range(1, 6)]
        small_reqs: list[dict] = []

        def h_small(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content.decode("utf-8"))
            small_reqs.append(body)
            ans = [{"id": t.id, "cn": f"测试{idx}", "note": ""} for idx, t in enumerate(small, 1)]
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(ans, ensure_ascii=False)}]}}]})

        with httpx.Client(transport=httpx.MockTransport(h_small)) as cli:
            out_s, tel_s = translate_tracks(small, cfg, api_key="TEST_KEY", discover_models=False, http_client=cli)
        self.assertEqual(len(small_reqs), 1)
        self.assertEqual(small_reqs[0]["generationConfig"].get("responseMimeType"), "application/json")
        self.assertIsNone(tel_s["style_bible"])
        self.assertEqual(tel_s["matched"], 5)

        # Case B: >80 lines (90) -> Stage 1 Style Bible + 2 chunks (56 + 34) with +-2 read-only context
        large = [Track(f"t_{i:04d}", "dialogue", i * 1000, i * 1000 + 800, (0.2, 0.83, 0.8, 0.96), jp_text=f"台詞{i}") for i in range(1, 91)]
        prompts_seen: list[str] = []

        def h_large(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content.decode("utf-8"))
            ptxt = body["contents"][0]["parts"][0]["text"]
            prompts_seen.append(ptxt)
            if "整集台本（id|说话人|日文）：" in ptxt:
                bible = {
                    "tone": "轻松搞笑",
                    "characters": {"路人男": {"self_ref": "我", "speech_style": "吐槽", "calls": {"No.13さん": "No.13前辈"}}},
                    "extra_glossary": {"テスト": "测试"},
                    "cross_line_groups": [["t_0009", "t_0010"]],
                }
                return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(bible, ensure_ascii=False)}]}}]})
            # Extract target IDs from the `待翻译字幕 JSON：` block
            arr_s = ptxt.split("待翻译字幕 JSON：\n```json\n", 1)[1].split("\n```", 1)[0]
            items = json.loads(arr_s)
            ans = [{"id": it["id"], "cn": f"译文{it['id']}", "note": ""} for it in items]
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(ans, ensure_ascii=False)}]}}]})

        with httpx.Client(transport=httpx.MockTransport(h_large)) as cli:
            out_l, tel_l = translate_tracks(large, cfg, api_key="TEST_KEY", discover_models=False, http_client=cli)
        self.assertEqual(len(prompts_seen), 3)
        self.assertIn("context_after", prompts_seen[1])
        self.assertIn("t_0057", prompts_seen[1])
        self.assertIn("context_before", prompts_seen[2])
        self.assertIn("t_0056", prompts_seen[2])
        self.assertIn("No.13前辈", prompts_seen[1])
        self.assertIn('["t_0009", "t_0010"]', prompts_seen[1])
        self.assertEqual(tel_l["matched"], 90)
        self.assertEqual(tel_l["batch_size_used"], 56)
        self.assertIsNotNone(tel_l["style_bible"])

    def test_gemma_fallback_and_400_json_mime_downgrade_and_thought_filter(self):
        import json
        import httpx
        from autosub.translate.api_translator import _call_gemini_once, _extract_gemini_text

        # Thought parts MUST be excluded when visible text exists
        payload = {"candidates": [{"content": {"parts": [
            {"thought": True, "text": "INTERNAL_THINKING"},
            {"text": '[{"id":"t_1","cn":"你好"}]'},
        ]}}]}
        self.assertEqual(_extract_gemini_text(payload), '[{"id":"t_1","cn":"你好"}]')

        # Gemini 400 with responseMimeType -> retries same model without responseMimeType
        seen_mimes: list[tuple[str, str | None]] = []

        def h_mime(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content.decode("utf-8"))
            mime = body["generationConfig"].get("responseMimeType")
            seen_mimes.append((req.url.path, mime))
            if "gemini-3.5-flash-lite" in req.url.path and mime == "application/json":
                return httpx.Response(400, json={"error": {"message": "unsupported responseMimeType"}})
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '[{"id":"t_1","cn":"好"}]'}]}}]})

        with httpx.Client(transport=httpx.MockTransport(h_mime)) as cli:
            ok1, st1, txt1, _ = _call_gemini_once(cli, "K", "gemini-3.5-flash-lite", "hi", 10.0, use_json_mime=True)
            ok2, st2, txt2, _ = _call_gemini_once(cli, "K", "gemma-4-31b-it", "hi", 10.0, use_json_mime=True)
        self.assertTrue(ok1 and st1 == 200)
        self.assertTrue(ok2 and st2 == 200)
        # First call tried MIME -> 400 -> retried without MIME
        self.assertEqual(seen_mimes[0][1], "application/json")
        self.assertIsNone(seen_mimes[1][1])
        # Gemma MUST omit responseMimeType on very first try
        self.assertIn("gemma-4-31b-it", seen_mimes[2][0])
        self.assertIsNone(seen_mimes[2][1])

    def test_quality_defects_and_gate_catch_trailing_garbage_latin(self):
        from autosub.translate.api_translator import (
            _find_quality_defects,
            _has_trailing_garbage_latin,
            evaluate_translation_gate,
        )

        self.assertTrue(_has_trailing_garbage_latin("正不断立起死亡Flag来着…va", "立ちまくりなのですが…"))
        self.assertFalse(_has_trailing_garbage_latin("死亡Flag", "死亡フラグ"))
        self.assertFalse(_has_trailing_garbage_latin("现在人类No.1", "いま、人間No.1"))
        self.assertFalse(_has_trailing_garbage_latin("身高180cm", "身長180cm"))
        self.assertFalse(_has_trailing_garbage_latin("没问题OK", "OKです"))

        t_bad = Track("t_0441", "dialogue", 727750, 729000, (0.2, 0.84, 0.8, 0.99), jp_text="立ちまくりなのですが…", cn_text="正不断立起死亡Flag来着…va")
        t_ok = Track("t_0442", "dialogue", 729000, 730000, (0.2, 0.84, 0.8, 0.99), jp_text="では失礼します！", cn_text="那么我先走啦！")
        self.assertEqual([t.id for t in _find_quality_defects([t_bad, t_ok], {t_bad.id: (t_bad.cn_text, ""), t_ok.id: (t_ok.cn_text, "")})], ["t_0441"])
        gate = evaluate_translation_gate([t_bad, t_ok])
        self.assertFalse(gate["passed"])
        self.assertEqual(gate["defect_ids"], ["t_0441"])

    def test_style_bible_prompt_and_cross_line_inversion_rules(self):
        from autosub.translate.prompt_pack import export_style_bible_prompt, export_web_prompt_pack

        cfg = load_profile("flag_chan", orientation="horizontal")
        tracks = [
            Track("t_0009", "dialogue", 37125, 38375, (0.2, 0.84, 0.8, 0.99), speaker_style="路人男#正文#1", jp_text="『失敗は成功のもと』"),
            Track("t_0010", "dialogue", 38375, 39125, (0.2, 0.84, 0.8, 0.99), speaker_style="路人男#正文#1", jp_text="っていうでしょ"),
        ]
        bp = export_style_bible_prompt(tracks, cfg)
        self.assertIn("唯一固定中文译法", bp)
        self.assertIn("人間No.1", bp)
        self.assertIn("cross_line_groups", bp)
        self.assertIn("t_0009|路人男|『失敗は成功のもと』", bp)

        pp = export_web_prompt_pack(
            tracks, cfg,
            style_bible={"tone": "搞笑"},
            context_before=[Track("t_0008", "dialogue", 35417, 37125, (0.2, 0.84, 0.8, 0.99), jp_text="大丈夫だよ", cn_text="没事的")],
            context_after=[Track("t_0011", "dialogue", 39125, 40458, (0.2, 0.84, 0.8, 0.99), jp_text="いつかうまくいくって！")],
            cross_line_groups=[["t_0009", "t_0010"]],
        )
        self.assertIn("失敗は成功のもと", pp)
        self.assertIn("失败是成功之母", pp)
        self.assertIn("context_before", pp)
        self.assertIn("context_after", pp)
        self.assertIn("禁止输出", pp)
        self.assertIn("随机拉丁字母", pp)

    def test_vision_rescue_fix_guardrails_block_t0010_adjacent_copy_and_asr_collapse(self):
        import json
        import httpx
        from autosub.translate.vision_rescue import run_vision_rescue

        cfg_h = load_profile("flag_chan", orientation="horizontal")
        meta_h = VideoMeta("x.mp4", 1920, 1080, 24.0, 14400, 600000)
        t9 = Track("t_0009", "dialogue", 37125, 38375, (0.24, 0.85, 0.75, 0.99), speaker_style="路人男#正文#1", color_hex="#2D9EFF", jp_text="『失敗は成功のもと』", cn_text="「失败是成功之母」", ocr_conf=0.99, asr_status="match", asr_text="敗は成功のもと")
        t10 = Track("t_0010", "dialogue", 38375, 39125, (0.28, 0.79, 0.70, 1.0), speaker_style="路人男#正文#1", color_hex="#2D9EFF", jp_text="っていうでしょ", cn_text="不是有句话这么说吗", ocr_conf=0.95, asr_status="match", asr_text="とって言うでしょいつ")
        t11 = Track("t_0011", "dialogue", 39125, 40458, (0.22, 0.84, 0.77, 1.0), speaker_style="路人男#正文#1", color_hex="#2D9EFF", jp_text="いつかうまくいくって！", cn_text="总有一天会顺利的！", ocr_conf=0.98, asr_status="match", asr_text="いつかうまくいくって")
        t441 = Track("t_0441", "dialogue", 727750, 729000, (0.20, 0.84, 0.80, 1.0), speaker_style="死神No.13#正文#1", color_hex="#93FD86", jp_text="立ちまくりなのですが…", cn_text="正不断立起死亡Flag来着…", ocr_conf=0.99, asr_status="match", asr_text="が立ちまくりなのですが")

        def mock_halluc(_req: httpx.Request) -> httpx.Response:
            ans = [
                {"id": "t_0010", "action": "fix", "jp_text": "いつかうまくいくって！", "cn_text": "总有一天会顺利的", "color_owner": "", "reason": "串行幻觉"},
                {"id": "t_0441", "action": "fix", "jp_text": "立ちまくりなのですが…", "cn_text": "正不断立起死亡Flag来着…va", "color_owner": "", "reason": "乱码尾缀"},
            ]
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(ans, ensure_ascii=False)}]}}]})

        with httpx.Client(transport=httpx.MockTransport(mock_halluc)) as cli:
            out, rep = run_vision_rescue(
                "dummy.mp4", [t9, t10, t11, t441], meta_h, cfg_h,
                suspect_ids={"t_0010", "t_0441"},
                api_key="DUMMY_TEST_KEY", http_client=cli,
                crop_extractor=lambda *_: b"\xff\xd8\xff\xe0FAKEJPEG",
            )
        tmap = {t.id: t for t in out}
        # t_0010 MUST preserve authentic JP & CN (neither replaced nor dropped!)
        self.assertEqual(tmap["t_0010"].kind, "dialogue")
        self.assertEqual(tmap["t_0010"].jp_text, "っていうでしょ")
        self.assertEqual(tmap["t_0010"].cn_text, "不是有句话这么说吗")
        # t_0441 MUST reject trailing garbage Latin `va` in fix
        self.assertEqual(tmap["t_0441"].cn_text, "正不断立起死亡Flag来着…")
        self.assertEqual(rep.tracks_dropped, 0)
        actions = {d["id"]: d["action"] for d in rep.details}
        self.assertEqual(actions["t_0010"], "fix_blocked_jp_adjacent")
        self.assertEqual(actions["t_0441"], "fix_blocked_cn")

        # ASR collapse without matching adjacent JP text
        t_solo = Track("t_solo", "dialogue", 50000, 51500, (0.2, 0.84, 0.8, 0.98), speaker_style="路人男#正文#1", color_hex="#2D9EFF", jp_text="本当に大丈夫だよ", cn_text="真的没关系哦", ocr_conf=0.95, asr_status="match", asr_text="本当に大丈夫だよ")

        def mock_asr_col(_req: httpx.Request) -> httpx.Response:
            ans = [{"id": "t_solo", "action": "fix", "jp_text": "まったく関係ない文", "cn_text": "完全无关的话", "color_owner": "", "reason": "乱改"}]
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(ans, ensure_ascii=False)}]}}]})

        with httpx.Client(transport=httpx.MockTransport(mock_asr_col)) as cli:
            out2, rep2 = run_vision_rescue(
                "dummy.mp4", [t_solo], meta_h, cfg_h,
                suspect_ids={"t_solo"},
                api_key="DUMMY_TEST_KEY", http_client=cli,
                crop_extractor=lambda *_: b"\xff\xd8\xff\xe0FAKEJPEG",
            )
        self.assertEqual(out2[0].jp_text, "本当に大丈夫だよ")
        self.assertEqual(out2[0].cn_text, "真的没关系哦")
        self.assertEqual(rep2.details[0]["action"], "fix_blocked_jp_asr_collapse")

    def test_vision_rescue_triggers_leading_shi_bleed_and_dim_short_orphan(self):
        from autosub.translate.vision_rescue import select_suspect_candidates

        cfg_h = load_profile("flag_chan", orientation="horizontal")
        meta_h = VideoMeta("x.mp4", 1920, 1080, 24.0, 14400, 600000)
        tracks = [
            Track(f"m_{i}", "dialogue", 100000 + i * 2000, 101200 + i * 2000, (0.2, 0.83, 0.8, 0.99),
                  speaker_style="恋爱flag#正文#1", color_hex="#FCA8EE", color_mode="core_fill", color_conf=0.98, ocr_conf=0.98,
                  jp_text="普通の台詞", cn_text="普通台词", asr_status="match")
            for i in range(16)
        ]
        tracks += [
            Track("t_0013", "dialogue", 41625, 42375, (0.24, 0.80, 0.61, 1.0), speaker_style="路人男#正文#1", color_hex="#2D9EFF", color_mode="core_fill", color_conf=1.0, ocr_conf=0.99, jp_text="死でも俺", cn_text="虽说如此但我", asr_status="match", asr_text="俺モ"),
            Track("t_ok1", "dialogue", 44000, 45000, (0.2, 0.84, 0.8, 0.99), speaker_style="恋爱flag#正文#1", color_hex="#FCA8EE", color_mode="core_fill", color_conf=1.0, ocr_conf=0.99, jp_text="死ぬな！", cn_text="别死啊！", asr_status="match", asr_text="死ぬな"),
            Track("t_ok2", "dialogue", 46000, 47000, (0.2, 0.84, 0.8, 0.99), speaker_style="恋爱flag#正文#1", color_hex="#FCA8EE", color_mode="core_fill", color_conf=1.0, ocr_conf=0.99, jp_text="死亡フラグ回収", cn_text="死亡Flag回收", asr_status="match", asr_text="死亡フラグ回収"),
            Track("t_0035", "dialogue", 69750, 69960, (0.37, 0.84, 0.63, 1.0), speaker_style="角色1#正文#1", color_hex="#6E8C6A", color_mode="core_fill", color_conf=0.94, ocr_conf=1.0, jp_text="それでは", cn_text="那么", asr_status="match"),
        ]
        cands = {c.track_id: c for c in select_suspect_candidates(tracks, meta_h, cfg_h, max_frames=16)}
        self.assertIn("t_0013", cands)
        self.assertIn("T1_leading_prop_kanji", cands["t_0013"].reasons)
        self.assertNotIn("t_ok1", cands)
        self.assertNotIn("t_ok2", cands)
        self.assertIn("t_0035", cands)
        self.assertIn("T4_dim_orphan", cands["t_0035"].reasons)
        self.assertEqual(cands["t_0035"].priority, 1)

    def test_track_classifier_drops_offband_lowercase_prop_ma(self):
        from autosub.timing.track_classifier import filter_tracks_by_fingerprint

        cfg_h = load_profile("flag_chan", orientation="horizontal")
        dlg_peers = [
            Track(f"p_{i}", "dialogue", i * 2000, i * 2000 + 1500, (0.20, 0.84, 0.80, 0.98),
                  speaker_style="路人男#正文#1", color_hex="#2D9EFF", ocr_conf=0.98, jp_text="普通の台詞だよ")
            for i in range(6)
        ]
        t_ma = Track("t_0327", "dialogue", 2000, 3200, (0.52, 0.66, 0.71, 0.82),
                     speaker_style="路人男#正文#1", color_hex="#2D9EFF", ocr_conf=0.96, jp_text="ma")
        t_ok = Track("t_ok", "dialogue", 4000, 5200, (0.35, 0.84, 0.65, 0.98),
                     speaker_style="路人男#正文#1", color_hex="#2D9EFF", ocr_conf=0.96, jp_text="OK")
        kept, dropped = filter_tracks_by_fingerprint(dlg_peers + [t_ma, t_ok], cfg_h)
        kept_ids = {t.id for t in kept}
        self.assertNotIn("t_0327", kept_ids)
        self.assertIn("t_ok", kept_ids)
        self.assertGreaterEqual(dropped, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
