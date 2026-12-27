# AutoSubtitle v2 (JackBlock Chaogao-First) Refactoring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Refactor `AutoSubtitle_New` into a clean, single-pass, dual-mode (zero-model visual + local offline Det-Track OCR) subtitle timing, JackBlock-standard typesetting, free-first Gemini translation, and dual-target (CPU portable / RTX 5070 Ti GPU) packaged application with a `.tracks.json` v1 bridge for the browser video player.

**Architecture:** One unified `autosub/` package driven strictly by typed JSON configs and Profiles (zero business env vars). Both timing engines (`legacy_visual` and streaming `det_track`) emit identical `Track` objects through a single-pass ring-buffered video pipeline, feeding shared dual-mode color extraction, 5-track classification (with 6-trap clutter rejection), free-first anti-429 Gemini translation, JackBlock 2D collision-free layout + idempotent multi-border ASS output, `.tracks.json` v1 export, faststart MP4 burning, and a modular PyQt6 UI.

**Architecture Diagram:**

```mermaid
graph TD
    subgraph "Config & Contracts"
        CFG["autosub/config (schema.py, profiles.py)"]
        MOD["autosub/core/models.py"]
    end
    subgraph "Single-Pass Media & Timing"
        VID["core/video_io.py (RingBuffer + BT.709 + Flash)"]
        OCR["timing/ocr_runtime.py (ONNX GPU/CPU + Bucket + Cache)"]
        CLS["timing/track_classifier.py (5-track + 6-trap filter)"]
        DT["timing/det_track.py (Mode 2 Default)"]
        LV["timing/legacy_visual.py (Mode 1 Zero-Model)"]
        COL["core/color.py (Core/White-Core + 9+2 Palette)"]
    end
    subgraph "Translation & Typesetting"
        TR["translate/ (prompts, providers, router)"]
        LAY["core/layout.py (JackBlock 2D Avoidance)"]
        ASS["core/ass_io.py (master.ass + Idempotent Multiborder)"]
    end
    subgraph "Export, Bridge & Delivery"
        BRG["bridge/player_api.py (.tracks.json v1)"]
        BRN["export/burner.py (FFmpeg +faststart)"]
        CLI["cli.py"]
        UI["ui/ (PyQt6 modular)"]
        PKG["packaging/ (CPU Portable & Local RTX)"]
    end
    CFG --> DT & LV & COL & TR & LAY & ASS
    VID --> DT & LV
    OCR --> DT
    DT --> CLS --> COL
    LV --> COL
    COL --> MOD --> TR --> LAY --> ASS --> BRG & BRN
    CLI --> DT & LV & TR & BRG & BRN
    UI --> CLI
    PKG --> UI & CLI
```

**Tech Stack:** Python 3.12 · `opencv-python-headless==4.14.0.94` · `PyQt6` · `numpy` · `onnxruntime` (CPU dist) / `onnxruntime-gpu` + `torch/lib` DLL preload (local RTX) · `PP-OCRv6_det_small.onnx` (9.9MB) · `PP-OCRv5_rec_cjk.onnx` (84.5MB default) / `PP-OCRv6_rec_small.onnx` (21MB optional fast CPU) · `pyclipper` · `httpx` (or stdlib `urllib`) · FFmpeg (`-movflags +faststart`) · `pytest` · PyInstaller.

**Spec:** [2026-12-28-chaogao-jackblock-refactor-spec.md](file:///d:/AutoSubtitle/AutoSubtitle_New/docs/superpowers/specs/2026-12-28-chaogao-jackblock-refactor-spec.md)

## Global Constraints

- **OpenCV Iron Rule**: `opencv-python-headless==4.14.0.94` ONLY; never install `opencv-python` in the project `.venv` (Qt plugin collision with PyQt6).
- **Zero Business Env Vars**: Zero `AUTOSUBTITLE_*` environment variable reads anywhere inside `autosub/` (only API keys or explicit CLI/GUI config fields).
- **JackBlock Canonical Default**: Default profiles are `parako_vertical_jackblock` (`Resource Han Rounded CN`, `Fontsize=62, Spacing=2, Outline=4+11, MarginV=565`) and `parako_horizontal_jackblock` (`Fontsize=90, Spacing=2, Outline=3+10, MarginV=140`); `译注` uses `Source Han Sans CN`. `Lowe` / `PainHee` / `NoiR` are optional secondary `outline_preset` values.
- **No Unapproved Paid APIs**: `allow_paid_deepseek` defaults to `False`; never invoke paid DeepSeek/tier APIs silently.
- **Offline Timing**: Neither `legacy_visual` nor `det_track` calls any online API or LLM/VLM.
- **Unicode-Safe Paths**: Handle Chinese directory/file paths safely (e.g., `np.fromfile` + `cv2.imdecode` / `cv2.imencode` for images; ASCII temp scratch if needed).
- **Non-Destructive Git Workflow**: Take a safety tag/snapshot in Task 0 before refactoring; archive dead upstream files instead of deleting without backup.
- **Wait for Browser Integration**: Keep `autosub/bridge/player_api.py` decoupled via `.tracks.json` v1 so the parallel browser-player conversation integrates cleanly without merge conflicts.

## Review Focus

1. **Sub-second micro-flash speaker switch (`0.42s` / 10 frames)**: e.g., `BV1P2UDz9EPY@17.08s` (`はい` sky-blue embedded between two teal lines at the exact same coordinates) — must split into 3 separate `Track` objects without dropping or merging (`Task 5`).
2. **Pure-white (`#FFFFFF`) / pure-black (`#000000`) flash frames & fade ghosting**: e.g., `00:31` white flash splitting the same line — tracker must bridge across flash frames without splitting tracks and skip low-alpha fade frames during representative OCR frame selection (`Task 2`, `Task 5`).
3. **6-trap detector explosion inputs**: repeating polka dots, 7-column calendar digits, tilted vertical exam text, radial roulette digits, thin vertical brush manuscript, and enclosed card/promo micro-text — none may enter the `dialogue` track (`Task 5`).
4. **Confusable speaker color pairs & `白芯-彩边-白边` auto-inversion**: `亮紫 #A83AC1` vs `粉洋红 #BD5BB2` (`ΔH=22.4°`, `RGB=41.9`), `青绿 #27B5A4` vs `天蓝 #3F88C3` (`ΔH=38.3°`), and PainHee/nameplate white-core glyphs — must sample the right chromatic region and fall back to `原文同色#正文#1` when ambiguous instead of misattributing (`Task 3`).
5. **Gemini 429 / 503 / malformed JSON fallback chain**: must degrade cleanly down the free chain (`gemini-3.5-flash-lite` → `3.1-flash-lite` → `3.8-flash` → `3.6-flash` → `gemma-3-27b-it` → `glm-4-flash` → `gtx`), preserve 1-to-1 `track_id` mapping without dropping lines, and make **0** calls to DeepSeek when `allow_paid_deepseek=False` (`Task 7`).

---

### Task 0: Safety Snapshot & Clean Python 3.12 Package Skeleton

**Files:**
- Create: `pyproject.toml`, `requirements-cpu.txt`, `requirements-gpu.txt`
- Create: `autosub/__init__.py` (plus empty subpackage `__init__.py` for `config/`, `core/`, `timing/`, `translate/`, `bridge/`, `export/`, `ui/`)
- Test: `tests/test_smoke_skeleton.py`

**Interfaces:**
- Produces: Clean importable `autosub` package (`__version__ = "2.0.0"`) and verified Python 3.12 `.venv` with `opencv-python-headless==4.14.0.94`, `PyQt6`, `numpy`, `pyclipper`, `pytest`.

- [ ] **Step 1: Create safety git tag/branch backup** (preserve current pre-refactor working tree state without losing the 6 modified + 13 untracked files). Run `git -C d:\AutoSubtitle\AutoSubtitle_New status --short` and confirm clean backup commit/branch `legacy-v1-snapshot`.
- [ ] **Step 2: Create clean Python 3.12 `.venv` and install pinned dependencies** (`opencv-python-headless==4.14.0.94`, `PyQt6`, `numpy`, `pyclipper`, `pytest`; verify `pip list | findstr opencv` shows ONLY `opencv-python-headless`).
- [ ] **Step 3: Write `tests/test_smoke_skeleton.py`** asserting `import autosub`, `autosub.__version__ == "2.0.0"`, `cv2.__version__.startswith("4.14")`, and zero `AUTOSUBTITLE_` references under `autosub/`.
- [ ] **Step 4: Run `pytest tests/test_smoke_skeleton.py -v`** → Expected: FAIL before skeleton exists.
- [ ] **Step 5: Create `pyproject.toml`, `requirements-cpu.txt`, `requirements-gpu.txt`, and `autosub/**/__init__.py`**.
- [ ] **Step 6: Run `pytest tests/test_smoke_skeleton.py -v`** → Expected: PASS.
- [ ] **Step 7: Commit** (`chore: create legacy snapshot and autosub v2 skeleton`).

---

### Task 1: Typed Config System & JackBlock Canonical Profiles

**Files:**
- Create: `autosub/config/schema.py`
- Create: `autosub/config/profiles.py`
- Create: `autosub/config/profiles/parako_vertical_jackblock.json`
- Create: `autosub/config/profiles/parako_horizontal_jackblock.json`
- Test: `tests/test_config_profiles.py`

**Interfaces:**
- Produces:
  - `@dataclass class StylePreset`: `name`, `font_name`, `font_size`, `spacing`, `inner_color`, `inner_bord`, `outer_color`, `outer_bord`, `shadow`, `alignment`, `margin_l`, `margin_r`, `margin_v`, `white_core_mode: bool`.
  - `@dataclass class PaletteEntry`: `style_name: str`, `hex_rgb: str`, `ass_bgr: str`.
  - `@dataclass class TimingConfig`: `mode: Literal["det_track", "legacy_visual"]`, `sample_fps: float`, `det_model: str`, `rec_model: str`, `rec_dict: str`, `device: Literal["auto", "cuda", "cpu"]`, `cpu_threads: int`, `flash_white_mean: float`, `flash_black_mean: float`.
  - `@dataclass class TranslationConfig`: `enabled: bool`, `primary_model: str`, `fallback_models: list[str]`, `enable_glm_free: bool`, `enable_gtx_fallback: bool`, `allow_paid_deepseek: bool`, `batch_size: int`.
  - `@dataclass class ProjectConfig`: `profile_key`, `reference_resolution`, `outline_preset`, `style_main`, `style_note`, `style_title`, `palette: list[PaletteEntry]`, `timing: TimingConfig`, `translation: TranslationConfig`, `date_watermark: str | None`, `date_watermark_note: str | None`, `default_placement: Literal["above_jp", "below_jp", "bilingual_bottom"]`.
  - `load_profile(key: str, overrides: dict | None = None) -> ProjectConfig`
  - `list_profiles() -> list[str]`

- [ ] **Step 1: Write failing tests in `tests/test_config_profiles.py`**:
  - `test_jackblock_vertical_defaults()`: asserts `font_name == "Resource Han Rounded CN"`, `font_size == 62`, `inner_bord == 4`, `outer_bord == 11`, `margin_v == 565`, `sample_fps == 5.0`, `allow_paid_deepseek is False`, `len(palette) == 11` (official 9 + `#FFFF70` + `#F427B8`).
  - `test_jackblock_horizontal_defaults()`: asserts `font_size == 90`, `inner_bord == 3`, `outer_bord == 10`, `margin_v == 140`, `style_note.font_name == "Source Han Sans CN"`, `style_note.font_size == 80`, `default_placement == "bilingual_bottom"`.
  - `test_secondary_outline_presets()`: verifies `lowe_thin_black`, `painhee_white_core` (`white_core_mode=True`, `inner_color="#6044EF"`), `noir_thick_black`.
  - `test_zero_business_env_vars()`: monkeypatches `AUTOSUBTITLE_MOVING_BOX="0"` and asserts `load_profile("parako_vertical_jackblock").timing.mode == "det_track"` (env var completely ignored).
- [ ] **Step 2: Run `pytest tests/test_config_profiles.py -v`** → Expected: FAIL (module missing).
- [ ] **Step 3: Implement `schema.py`, `profiles.py`, and both JackBlock JSON profile files** embedding exact verified constants from `config/parako_vertical.txt`, `config/parako.txt`, and `chaogao_60_playbook.md`.
- [ ] **Step 4: Run `pytest tests/test_config_profiles.py -v`** → Expected: PASS.
- [ ] **Step 5: Commit** (`feat: add typed config schema and JackBlock chaogao profiles`).

---

### Task 2: Core Data Models & Single-Pass Ring-Buffered Video Stream

**Files:**
- Create: `autosub/core/models.py`
- Create: `autosub/core/video_io.py`
- Test: `tests/test_video_io.py`

**Interfaces:**
- Produces:
  - `@dataclass class VideoMeta`: `path: str`, `width: int`, `height: int`, `fps: float`, `total_frames: int`, `duration_ms: int`, `color_matrix: Literal["bt601", "bt709", "unknown"]`.
  - `@dataclass class DetBox`: `x1: float`, `y1: float`, `x2: float`, `y2: float`, `quad: list[list[float]]`, `angle_deg: float`, `score: float`.
  - `@dataclass class Track`: `id: str`, `kind: Literal["dialogue", "title", "card", "note", "decor"]`, `start_ms: int`, `end_ms: int`, `bbox: tuple[float, float, float, float]` (normalized), `placement: Literal["above_jp", "below_jp", "top_avoid", "bilingual_bottom", "in_place"]`, `speaker_style: str`, `color_hex: str`, `color_mode: Literal["core_fill", "white_core_ring", "uncolored"]`, `jp_text: str`, `cn_text: str`, `ocr_conf: float`, `rep_frame_idx: int`, `translation_source: str`, `note: str`.
  - `probe_video(path: str | Path) -> VideoMeta`
  - `iter_video_frames(path: str | Path, target_fps: float, ring_capacity: int = 32) -> Iterator[tuple[int, int, np.ndarray, bool]]` (yields `(frame_idx, ts_ms, bgr_display, is_flash)`; never does 2nd-pass seeks while inside `ring_capacity`).
  - `is_flash_frame(bgr: np.ndarray, white_mean: float = 246.0, black_mean: float = 10.0, max_std: float = 6.0) -> Literal["none", "white", "black"]`
  - `calibrate_bt601_to_bt709(bgr: np.ndarray, matrix: str) -> np.ndarray`

- [ ] **Step 1: Write failing tests in `tests/test_video_io.py`** (synthesize small in-memory/tmp MP4 via OpenCV):
  - `test_flash_frame_detection()`: asserts pure white (`255`) returns `"white"`, pure black (`0`) returns `"black"`, normal textured frame returns `"none"`.
  - `test_single_pass_ring_buffer_no_seek()`: verifies `iter_video_frames` yields monotonic timestamps and ring cache serves recent frames without re-opening `VideoCapture`.
  - `test_bt601_to_bt709_transform_idempotent_on_bt709()`: confirms `matrix="bt709"` returns unchanged pixels while `matrix="bt601"` applies calibrated matrix.
- [ ] **Step 2: Run `pytest tests/test_video_io.py -v`** → Expected: FAIL.
- [ ] **Step 3: Implement `models.py` and `video_io.py`** (preserving Unicode-safe `ffprobe` metadata read and BT.601→BT.709 calibration).
- [ ] **Step 4: Run `pytest tests/test_video_io.py -v`** → Expected: PASS.
- [ ] **Step 5: Commit** (`feat: add core track models and single-pass ring-buffered video IO`).

---

### Task 3: Dual-Mode Color Extractor & 10-Cluster Confusable-Pair Guard

**Files:**
- Create: `autosub/core/color.py`
- Test: `tests/test_color_extractor.py`

**Interfaces:**
- Consumes: `PaletteEntry` (`autosub.config.schema`), `DetBox` (`autosub.core.models`).
- Produces:
  - `@dataclass class ColorResult`: `hex_rgb: str`, `mode: Literal["core_fill", "white_core_ring", "uncolored"]`, `matched_style: str`, `delta_e: float`, `confidence: float`.
  - `extract_subtitle_color(bgr: np.ndarray, box: DetBox, palette: list[PaletteEntry], prev_hex: str | None = None, max_delta_e: float = 28.0) -> ColorResult`
  - `rgb_to_ass_bgr(hex_rgb: str) -> str`
  - `cie_delta_e(rgb1: tuple[int, int, int], rgb2: tuple[int, int, int]) -> float`

- [ ] **Step 1: Write failing tests in `tests/test_color_extractor.py`** (synthetic rendered glyph crops — Review Focus #4):
  - `test_core_fill_ignores_black_and_white_rings()`: cyan `#05C8C7` fill + 4px `#202020` inner + 11px `#FFFFFF` outer over noisy red shirt background → extracts within `ΔE < 8` of `#05C8C7`, `matched_style == "多多光#正文#1"`, `mode == "core_fill"`.
  - `test_white_core_color_ring_auto_detect()`: `#FFFFFF` core + `#6044EF` ring + thin `#FFFFFF` outer (PainHee style) → `mode == "white_core_ring"`, extracts `#6044EF` hue cleanly instead of white!
  - `test_confusable_purple_vs_pink_separation()`: `#A83AC1` matches `紫色#正文#1`, `#BD5BB2` matches `粉色#正文#1`, `#0BC6BD` matches `多多光#正文#1`, `#359BED` matches `蓝色#正文#1`, `#FFFF70` matches `暖黄#正文#1`.
  - `test_unknown_guest_color_falls_back_to_original_color()`: novel brown/teal-gray `#966F48` returns `matched_style == "原文同色#正文#1"` with sampled `hex_rgb` intact (no forced wrong speaker).
  - `test_rgb_to_ass_bgr_roundtrip()`: asserts `"#05C8C7"` → `"&H00C7C805"`, `"#FFFF70"` → `"&H0070FFFF"`.
- [ ] **Step 2: Run `pytest tests/test_color_extractor.py -v`** → Expected: FAIL.
- [ ] **Step 3: Implement `autosub/core/color.py`** using box interior erosion (`pad_x=6%, pad_y=14%`), white-core ring check, circular Hue histogram peak ±10° median RGB, CIE Lab ΔE matching against `palette`, and optional previous-frame hue smoothing when a track spans multiple stable frames.
- [ ] **Step 4: Run `pytest tests/test_color_extractor.py -v`** → Expected: PASS.
- [ ] **Step 5: Commit** (`feat: add dual-mode core/ring color extractor with confusable-pair guard`).

---

### Task 4: Local Offline ONNX Runtime & 2-Level Cache

**Files:**
- Create: `autosub/timing/ocr_runtime.py`
- Test: `tests/test_ocr_runtime.py`

**Interfaces:**
- Consumes: `DetBox` (`autosub.core.models`), `TimingConfig` (`autosub.config.schema`).
- Produces:
  - `class OnnxDetector`: `detect(bgr: np.ndarray, limit_side_len: int = 960) -> list[DetBox]`
  - `class OnnxRecognizer`: `recognize_batch(crops: list[np.ndarray]) -> list[tuple[str, float]]` (width-bucketing `(160, 320, 480, 640, 960)` + CTC decode)
  - `class OcrCache`: SQLite/JSON disk cache keyed by `(video_sha256_head, model_hash, frame_idx_or_crop_hash)` for instant re-runs.
  - `preload_cuda_dlls() -> bool` (preloads `torch/lib` BEFORE importing `onnxruntime`).
  - `resolve_cpu_threads(requested: int) -> int` (`min(8, max(2, os.cpu_count() // 2))` when `requested <= 0`).

- [ ] **Step 1: Write failing tests in `tests/test_ocr_runtime.py`**:
  - `test_cpu_thread_cap_prevents_thrashing()`: verifies `resolve_cpu_threads(0)` returns `<= 8` and `>= 2`.
  - `test_width_bucket_selection()`: verifies crops of width `120, 290, 450, 600, 1100` map to `(160, 320, 480, 640, 960)`.
  - `test_cache_roundtrip_and_invalidation()`: write → hit → change model hash → miss.
  - `test_gpu_or_cpu_smoke_on_local_models()`: loads `PP-OCRv6_det_small.onnx` + `PP-OCRv5_rec_cjk.onnx` if present on disk (pytest mark `real_models`) and asserts non-empty boxes/text on one frame from `_verify_新片全流程_20261112/frames_caption`.
- [ ] **Step 2: Run `pytest tests/test_ocr_runtime.py -v`** → Expected: FAIL.
- [ ] **Step 3: Implement `ocr_runtime.py`** (CUDA DLL preload before `onnxruntime` import, `cudnn_conv_algo_search='HEURISTIC'`, CPU thread cap, `pyclipper` unclip with OpenCV fallback, `PP-OCRv5_rec_cjk` default + optional `PP-OCRv6_rec_small`).
- [ ] **Step 4: Run `pytest tests/test_ocr_runtime.py -v`** → Expected: PASS.
- [ ] **Step 5: Commit** (`feat: add offline ONNX det/rec runtime with width bucketing and cache`).

---

### Task 5: Dual Timing Engines + 5-Track Classifier & 6-Trap Clutter Filter

**Files:**
- Create: `autosub/timing/track_classifier.py`
- Create: `autosub/timing/legacy_visual.py`
- Create: `autosub/timing/det_track.py`
- Test: `tests/test_track_classifier.py`
- Test: `tests/test_det_track_engine.py`

**Interfaces:**
- Consumes: `ProjectConfig`, `Track`, `DetBox`, `iter_video_frames`, `is_flash_frame`, `extract_subtitle_color`, `OnnxDetector`, `OnnxRecognizer`, `OcrCache`.
- Produces:
  - `classify_box_kind(box: DetBox, bgr: np.ndarray, cfg: ProjectConfig, siblings: list[DetBox], sec: float) -> Literal["dialogue", "title", "card", "note", "decor"]`
  - `run_det_track(video_path: str | Path, cfg: ProjectConfig, on_progress: Callable[[float, str], None] | None = None) -> list[Track]`
  - `run_legacy_visual(video_path: str | Path, cfg: ProjectConfig, on_progress: Callable[[float, str], None] | None = None) -> list[Track]`

- [ ] **Step 1: Write failing tests in `tests/test_track_classifier.py`** (Review Focus #3 — all 6 real-world explosion traps):
  - `test_rejects_repeating_polka_dot_scribbles()` → `decor`
  - `test_rejects_7col_calendar_digits()` → `decor`
  - `test_rejects_vertical_tilted_exam_and_manuscript_columns()` → `decor`
  - `test_rejects_radial_roulette_digits()` → `decor`
  - `test_separates_enclosed_promo_card_micro_text_from_bottom_dialogue()` → card text `decor`, bottom double-outlined line `dialogue`.
  - `test_detects_orange_banner_title_even_in_lower_middle()` → `title` (handles `BV1wVzhBpEDa`).
  - `test_detects_translucent_ability_card_separately_from_dialogue()` → `card`.
- [ ] **Step 2: Write failing tests in `tests/test_det_track_engine.py`** (Review Focus #1 & #2):
  - `test_042s_micro_flash_speaker_switch_splits_into_three_tracks()`: synthetic 24fps clip with Teal line (0–1.5s) → Sky-Blue `はい` (1.50–1.92s = 10 frames) → Teal line (1.92–3.5s) at identical coordinates → asserts **3 distinct tracks**, middle duration `350–500ms`, distinct colors (`#05C8C7` / `#2A9DF7` / `#05C8C7`).
  - `test_white_and_black_flash_frames_do_not_split_active_track()`: synthetic clip with same line across 2 pure-white `#FFFFFF` frames → asserts **1 continuous track** with representative OCR frame NOT equal to flash frame.
  - `test_legacy_visual_zero_model_produces_blank_colored_tracks()`: runs `run_legacy_visual` with zero ONNX imports/models and returns valid `Track` list with `jp_text == ""` and sampled speaker color.
  - `test_c_clip_5_windows_regression()` (marked `real_models`, using `d:\AutoSubtitle\核对_20261115_C片问题点\00m*_原片左_OCR右.mp4`): verifies parallel title+blue line in W1 and 8 consecutive same-pos lines in W3 split cleanly.
- [ ] **Step 3: Run `pytest tests/test_track_classifier.py tests/test_det_track_engine.py -v`** → Expected: FAIL.
- [ ] **Step 4: Implement `track_classifier.py`, `legacy_visual.py`, and `det_track.py`** (single-pass ring-buffered Det-Track with color-change + pixel-hash split trigger, flash-frame gap bridging, clear-frame selection avoiding fades, lazy batched Rec, per-frame orange/translucent detection).
- [ ] **Step 5: Run `pytest tests/test_track_classifier.py tests/test_det_track_engine.py -v`** → Expected: PASS (including `real_models` C-clip windows).
- [ ] **Step 6: Commit** (`feat: add dual timing engines with 5-track classifier and 6-trap filter`).

---

### Task 6: JackBlock 2D Collision-Free Layout & Idempotent Multi-Border ASS

**Files:**
- Create: `autosub/core/layout.py`
- Create: `autosub/core/ass_io.py`
- Test: `tests/test_layout_and_ass.py`

**Interfaces:**
- Consumes: `ProjectConfig`, `Track`, `VideoMeta`.
- Produces:
  - `layout_tracks(tracks: list[Track], meta: VideoMeta, cfg: ProjectConfig) -> list[Track]` (sets final `placement` and non-overlapping screen coordinates).
  - `write_master_ass(tracks: list[Track], meta: VideoMeta, cfg: ProjectConfig, out_path: str | Path) -> Path`
  - `embed_multiborder(master_ass: str | Path, cfg: ProjectConfig, out_path: str | Path) -> Path` (idempotent: running twice produces byte-identical `.final.ass`).

- [ ] **Step 1: Write failing tests in `tests/test_layout_and_ass.py`**:
  - `test_vertical_default_above_jp_and_face_flip_below()`: high JP box (`y1=0.42`) flips `placement` to `"below_jp"`; normal (`y1=0.60`) stays `"above_jp"`.
  - `test_simultaneous_multi_speaker_groups_cn_above_jp()`: 3 overlapping dialogue tracks at `t=33s` preserve speaker colors and stack with zero bounding-box overlap, all CN above JP.
  - `test_horizontal_bottom_card_bumps_dialogue_to_top()`: horizontal video with concurrent `card` near bottom bumps `dialogue` to `placement == "top_avoid"` (`Alignment=8`).
  - `test_master_ass_jackblock_styles_and_watermark()`: asserts `Resource Han Rounded CN`, `Fontsize=62` (vert) / `90` (horiz), `Source Han Sans CN` for `译注`, optional `原视频发布于2026年12月28日` watermark event.
  - `test_multiborder_idempotency_and_presets()`: `embed_multiborder(master)` run twice yields **byte-identical** `.final.ass` with `Outline=4` + `Outline=11` (vert default), and also supports `lowe_thin_black` and `painhee_white_core`.
- [ ] **Step 2: Run `pytest tests/test_layout_and_ass.py -v`** → Expected: FAIL.
- [ ] **Step 3: Implement `layout.py` and `ass_io.py`** (including deterministic `\pos` / `\an` placement and stable layer tags `L1_base` / `L2_white_border` so re-running replaces layers cleanly).
- [ ] **Step 4: Run `pytest tests/test_layout_and_ass.py -v`** → Expected: PASS.
- [ ] **Step 5: Commit** (`feat: add JackBlock 2D layout engine and idempotent multiborder ASS writer`).

---

### Task 7: Free-First Anti-429 Translation Router & JackBlock Prompt

**Files:**
- Create: `autosub/translate/prompts.py`
- Create: `autosub/translate/providers.py`
- Create: `autosub/translate/router.py`
- Test: `tests/test_translate_router.py`

**Interfaces:**
- Consumes: `Track`, `TranslationConfig`.
- Produces:
  - `build_jackblock_prompt(tracks: list[Track], is_vertical: bool) -> tuple[str, str]` (`(system_prompt, user_json_payload)`).
  - `class TranslationRouter`: `translate_tracks(tracks: list[Track], cfg: TranslationConfig, api_keys: dict[str, str], is_vertical: bool = True) -> list[Track]`
  - Default free chain: `["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.8-flash", "gemini-3.6-flash", "gemma-3-27b-it"]` → optional `glm-4-flash` → optional `gtx` emergency fallback; DeepSeek (`deepseek-v4-pro`, `effort="low"`) ONLY when `cfg.allow_paid_deepseek is True`.

- [ ] **Step 1: Write failing tests in `tests/test_translate_router.py`** (Review Focus #5, all HTTP mocked):
  - `test_single_batch_packs_short_video_into_one_request()`: 35 short-video tracks hit `gemini-3.5-flash-lite` **exactly once**.
  - `test_429_falls_back_down_free_chain_without_calling_deepseek()`: `3.5-flash-lite` returns `429`, `3.1-flash-lite` returns `503`, `3.8-flash` succeeds → asserts all tracks filled 1-to-1, `translation_source == "gemini-3.8-flash"`, **0** calls to DeepSeek!
  - `test_malformed_json_or_missing_id_retries_then_falls_back()`: ensures zero silent line dropping.
  - `test_gtx_emergency_fallback_tags_source()`: marks `translation_source == "gtx_fallback"`.
  - `test_deepseek_only_called_when_explicitly_opted_in()`: `allow_paid_deepseek=True` enables DeepSeek when selected/needed.
  - `test_jackblock_prompt_rules()`: asserts system prompt specifies no trailing `。`, colloquial tone, `4–9` chars line break hint for vertical, no space-as-punctuation, and `{"id","cn","note"}` schema.
- [ ] **Step 2: Run `pytest tests/test_translate_router.py -v`** → Expected: FAIL.
- [ ] **Step 3: Implement `prompts.py`, `providers.py`, and `router.py`** (OpenAI-compatible `https://generativelanguage.googleapis.com/v1beta/openai/chat/completions`, Zhipu free endpoint, DeepSeek endpoint, zero-key `gtx` endpoint, strict `track_id` reconciliation).
- [ ] **Step 4: Run `pytest tests/test_translate_router.py -v`** → Expected: PASS.
- [ ] **Step 5: Commit** (`feat: add free-first anti-429 Gemini translation router with JackBlock prompt`).

---

### Task 8: Browser Player Bridge (`.tracks.json` v1), Faststart Burner & Unified CLI

**Files:**
- Create: `autosub/bridge/player_api.py`
- Create: `autosub/export/burner.py`
- Create: `autosub/cli.py`
- Test: `tests/test_bridge_and_cli.py`

**Interfaces:**
- Consumes: `ProjectConfig`, `VideoMeta`, `Track`, `run_det_track`, `run_legacy_visual`, `TranslationRouter`, `layout_tracks`, `write_master_ass`, `embed_multiborder`.
- Produces:
  - `export_tracks_json(tracks: list[Track], meta: VideoMeta, cfg: ProjectConfig, out_path: str | Path) -> Path` (schema `"autosub.tracks.v1"`).
  - `load_tracks_json(path: str | Path) -> tuple[VideoMeta, dict, list[Track]]`
  - `burn_preview_mp4(video_path: str | Path, ass_path: str | Path, out_path: str | Path, ffmpeg_exe: str = "ffmpeg") -> Path` (always passes `-movflags +faststart`).
  - CLI command: `python -m autosub.cli run <video> --profile parako_vertical_jackblock --mode det_track|legacy_visual [--translate] [--burn] [--out-dir DIR] [--outline-preset PRESET] [--watermark-date YYYY年M月D日] [--allow-paid-deepseek]`.

- [ ] **Step 1: Write failing tests in `tests/test_bridge_and_cli.py`**:
  - `test_tracks_json_v1_roundtrip()`: asserts `"schema": "autosub.tracks.v1"`, all required keys present, roundtrip equals original `Track` list.
  - `test_burn_preview_command_includes_faststart()`: mocks `subprocess.run` and asserts `-movflags` + `+faststart` in command args and proper ASS path escaping on Windows.
  - `test_cli_help_and_dry_run_flags()`: verifies CLI parses all flags and rejects unknown profile cleanly.
- [ ] **Step 2: Run `pytest tests/test_bridge_and_cli.py -v`** → Expected: FAIL.
- [ ] **Step 3: Implement `player_api.py`, `burner.py`, and `cli.py`**.
- [ ] **Step 4: Run `pytest tests/test_bridge_and_cli.py -v`** → Expected: PASS.
- [ ] **Step 5: Commit** (`feat: add .tracks.json v1 player bridge, faststart burner, and unified CLI`).

---

### Task 9: Modular PyQt6 UI, Dual Packaging & Legacy Archival

**Files:**
- Create: `autosub/ui/main_window.py`, `autosub/ui/settings_panel.py`, `autosub/ui/worker.py`, `autosub/ui/track_table.py`
- Create: `packaging/build_cpu_dist.py`, `packaging/build_local_gpu.py`
- Move (archive, do NOT hard-delete): 13 dead upstream Echoosx files + obsolete `GUI.py` / `gui_app.py` → `archive_legacy/`
- Test: `tests/test_ui_headless.py`

**Interfaces:**
- Consumes: `autosub.cli` pipeline API, `load_profile`, `list_profiles`, `export_tracks_json`, `load_tracks_json`.
- Produces:
  - Single unified PyQt6 main window (defaulting to `parako_vertical_jackblock`, dropdown for `parako_horizontal_jackblock`, timing mode toggle `离线 OCR 多轨 / 纯传统零模型`, `outline_preset` switcher `JackBlock / Lowe / PainHee / NoiR`, date watermark field, API key box, explicit opt-in checkbox `允许付费 DeepSeek 兜底`, progress bar, and button to open/export `.tracks.json` for browser player).
  - Two PyInstaller build scripts producing `dist/AutoSubtitle_CPU_Portable/` and `dist/AutoSubtitle_Local_RTX/`.

- [ ] **Step 1: Write failing headless Qt test in `tests/test_ui_headless.py`** (`QT_QPA_PLATFORM=offscreen`): instantiates `MainWindow`, verifies default profile is `parako_vertical_jackblock`, `allow_paid_deepseek` checkbox starts **unchecked**, and switching profile updates font/outline preview labels.
- [ ] **Step 2: Run `pytest tests/test_ui_headless.py -v`** → Expected: FAIL.
- [ ] **Step 3: Implement modular `autosub/ui/*`**, porting clean UX polish from `gui_v2.py` while eliminating global state and env-var hacks.
- [ ] **Step 4: Run `pytest tests/test_ui_headless.py -v`** → Expected: PASS.
- [ ] **Step 5: Archive 13 dead upstream Echoosx files + old GUIs into `archive_legacy/`** (after confirming zero imports from `autosub/`).
- [ ] **Step 6: Create `packaging/build_cpu_dist.py` and `packaging/build_local_gpu.py`** (bundling `config/font_library.json` OFL fonts, profiles, and ONNX models cleanly).
- [ ] **Step 7: Run full verification suite**:
  - `pytest -v` (all unit + headless + real C-clip regression tests pass)
  - Benchmark 46s test video A: GPU `< 20s`, CPU fast tier `< 75s`
  - Smoke-test both CLI runs (`det_track` and `legacy_visual`) and verify `AUTOSUBTITLE_` has `0` hits in `autosub/`
- [ ] **Step 8: Commit** (`feat: add modular PyQt6 UI, dual packaging scripts, and archive legacy files`).

---

## Self-Review Check

- **Spec coverage**: Every spec requirement maps to a concrete task — JackBlock defaults & 11-color palette (`Task 1`, `Task 3`), single-pass ring buffer + flash + BT.709 (`Task 2`), offline ONNX + CUDA preload + CPU thread cap + 2-level cache (`Task 4`), dual engines + 5-track + 6-trap clutter filter (`Task 5`), 2D collision-free layout + idempotent multiborder (`Task 6`), free-first Gemini chain + opt-in DeepSeek (`Task 7`), `.tracks.json` v1 bridge + faststart burner + CLI (`Task 8`), modular UI + dual packaging + archival (`Task 9`).
- **Step clarity**: Every test names exact assertions and spec values; every code step fixes module path, signatures, and contracts without dumping program bodies.
- **Type consistency**: `ProjectConfig`, `PaletteEntry`, `StylePreset`, `TimingConfig`, `TranslationConfig`, `VideoMeta`, `DetBox`, `Track`, `ColorResult` match identically across Tasks 1–9.
- **Review Focus coverage**: All 5 failure modes (`0.42s` switch, white/black flash, 6 explosion traps, confusable hues / white-core inversion, Gemini 429/bad-JSON/no-DeepSeek) have explicit failing-first tests pinned in their owning tasks.
- **Proportion**: Plan stays concise and decision-focused; ready to execute task-by-task as soon as the parallel browser-player conversation wraps up and the user approves.
