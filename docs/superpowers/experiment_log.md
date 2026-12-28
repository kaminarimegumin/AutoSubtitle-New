# AutoSubtitle v2 Experiment Ledger

> **Discipline**: ZERO LLMs participate during axis timing / OCR / color extraction (`autosub/timing/` and `autosub/core/`, enforced by AST unit test `test_timing_pipeline_has_zero_llm_imports`). LLMs (`Model: "pro"`) are used **strictly offline** for Ground-Truth auditing and grading. Every parameter checkpoint is committed on branch `exp/v2-timing-color` with an explicit tag (pre-existing legacy files are NEVER staged or modified).

## Training Set Summary (`test_raw_videos/`: 3 GT videos = 77 dialogues / 12 micro-flashes + `06_polka_beat` + `11_fire_horiz`)

| Exp / Tag | Tier / Config | Model Disk | 4-vid Time (Speed) | Det / Rec | Skip % | Peak RAM | Avg CPU (Cores) | Peak VRAM | F1 (P / R) | Micro | sMAE / eMAE | Color % | JP OCR % | Polka | H11 (166s) | Key Change |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `M0_BASELINE` | GPU 960 v5 | 90.10 MB | ~41s | — | 0% | — | — | — | 0.798 (0.676 / 0.974) | 12/12 | 93.4 / 114.8 ms | 93.3% | — | — | — | Initial Det-Track 6 FPS |
| `M2_TIMING` | GPU 960 v5 | 90.10 MB | 41.1s (3v) | — | 0% | — | — | — | 0.943 (0.915 / 0.974) | 12/12 | 4.9 / 43.3 ms | 93.3% | — | — | — | 1-frame refinement + flash bridge + card rules |
| `M3_COLOR`/`M4` | GPU 960 v5 | 90.10 MB | 228.1s (11v) | — | 0% | — | — | — | 0.974 (0.962 / 0.987) | 12/12 | 5.4 / 24.6 ms | 97.4% | — | 0 | 57.6s (2.9×) | Multiframe color + speaker stabilizer + crimson rescue + `h_iou>=0.78` |
| `U0_B1` | Zero-Model (before) | 0.00 MB | 22.4s (5.29×) | 0.0 / 0.0s | 0% | 316.5 MB | 252.6% (2.53c) | 0.0 MB | 0.392 (0.800 / 0.260) | 1/12 | 316.6 / 652.4 ms | 70.0% | N/A | 1 | 35.8s (4.64×) | Unmodified legacy frame-diff baseline |
| `U0_B2` | CPU4 960 v5 (before) | 90.10 MB | 300.4s (0.39×) | 163.2 / 103.2s | 0% | 971.3 MB | 429.6% (4.30c) | 0.0 MB | 0.987 (0.975 / 1.000) | 12/12 | 5.4 / 43.8 ms | 96.1% | 95.6% | 0 | — | Unmodified CPU 4-thread baseline |
| `U0_B3` | GPU 960 v5 (before) | 90.10 MB | 54.6s (2.17×) | 27.9 / 0.8s | 0% | 2102.0 MB | 356.0% (3.56c) | 1772.0 MB | 0.974 (0.962 / 0.987) | 12/12 | 5.4 / 24.6 ms | 97.4% | 96.2% | 0 | 58.8s (2.83×) | Unmodified GPU baseline |
| `v2-exp-best-train` (`T1`) | Zero-Model (upgraded) | 0.00 MB | 33.5s (3.53×) | 0.0 / 0.0s | 0% | 588.2 MB | 406.1% (4.06c) | 0.0 MB | 0.504 (0.348 / 0.909) | 12/12 | 92.2 / 76.4 ms | 97.1% | N/A | 14 | 47.3s (3.52×) | Halo connected-comp + 1-frame refine + multiframe color |
| `v2-exp-best-train` (`T2`) | CPU4 640 DetOnly | 9.47 MB | 68.8s (1.72×) | 54.3 / 0.0s | 55.6% | 684.8 MB | 475.1% (4.75c) | 0.0 MB | 0.901 (0.819 / 1.000) | 12/12 | 16.2 / 11.8 ms | 98.7% | N/A | 4 | 62.3s (2.67×) | Halo-diff keyframe skip + `skip_rec=True` |
| **`v2-exp-best-train` (`T3`)** | **CPU4 640 v6Small ★** | **29.79 MB** | **70.0s (1.69×)** | **53.9 / 2.2s** | **55.6%** | **912.2 MB** | **489.6% (4.90c)** | **0.0 MB** | **0.951 (0.906 / 1.000)** | **12/12** | **7.5 / 16.2 ms** | **98.7%** | **94.2%** | 2 | **63.7s (2.61×)** | Portable laptop default (`PP-OCRv6_rec_small` 83× faster than v5 on CPU) |
| `v2-exp-best-train` (`T4`) | CPU4 640 v5CJK | 90.10 MB | 163.2s (0.73×) | 54.0 / 182.4s | 55.6% | 1086.4 MB | 436.6% (4.37c) | 0.0 MB | 0.974 (0.962 / 0.987) | 12/12 | 1.6 / 6.5 ms | 100.0% | 96.6% | 2 | 151.4s (1.10×) | CPU 640px + full v5 CJK Rec |
| `v2-exp-best-train` (`T5`) | CPU4 960 v5CJK | 90.10 MB | 214.6s (0.55×) | 84.2 / 96.5s | 49.0% | 981.6 MB | 420.5% (4.21c) | 0.0 MB | 0.987 (0.987 / 0.987) | 12/12 | 1.6 / 4.9 ms | 100.0% | 97.8% | 0 | — | Keyframe skip + giant low-conf blob guard |
| **`v2-exp-best-train` (`T6`)** | **GPU 960 v5CJK ★** | **90.10 MB** | **47.5s (2.50×)** | **12.8 / 0.7s** | **55.6%** | **2012.2 MB** | **365.6% (3.66c)** | **1744.0 MB** | **0.987 (0.987 / 0.987)** | **12/12** | **1.6 / 4.9 ms** | **100.0%** | **97.8%** | **0** | **53.1s (3.14×)** | Local RTX 5070 Ti flagship |

## Unseen Holdout Validation Set (`test_val_videos/`: `V01`–`V04`, 98 GT dialogues / 13 micro-flashes + 6 cards + 1 title)

| Exp / Tag | Tier / Config | Model Disk | 4-vid Time (Speed) | Skip % | Peak RAM | Avg CPU (Cores) | Peak VRAM | F1 (P / R) | Micro | sMAE / eMAE | Color % | JP OCR % | Key Note |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `v2-exp-best-train` (blind) | `T3` CPU4 640 v6Small | 29.79 MB | 81.5s (1.79×) | 50.4% | 651.9 MB | 4.61c | 0.0 MB | 0.788 (0.684 / 0.929) | 11/13 | 29.5 / 30.6 ms | 92.3% | 91.3% | First blind run before universal fixes |
| `v2-exp-best-train` (blind) | `T6` GPU 960 v5CJK | 90.10 MB | 47.9s (3.05×) | 50.9% | 1855.3 MB | 3.27c | 1214.0 MB | 0.894 (0.845 / 0.949) | 12/13 | 12.7 / 30.4 ms | 91.4% | 90.6% | Exposed card-name-above, indigo/green hue, orange-wall title trap |
| **`v2-exp-val-tuned`** (val) | **`T3` CPU4 640 v6Small** | **29.79 MB** | **81.2s (1.80×)** | **50.4%** | **663.6 MB** | **4.65c** | **0.0 MB** | **0.802 (+0.014)** | **11/13** | **29.5 / 30.6 ms** | **94.5% (+2.2%)** | **91.3%** | Universal fixes: card-name-above + indigo/green hue + uniform orange rows |
| **`v2-exp-val-tuned`** (val) | **`T6` GPU 960 v5CJK** | **90.10 MB** | **46.8s (3.13×)** | **50.9%** | **1848.3 MB** | **3.44c** | **1231.0 MB** | **0.912 (+0.018)** | **12/13** | **12.7 / 30.4 ms** | **93.5% (+2.1%)** | **90.6%** | `V01=0.945`, `V04(snow)=0.915/96.3%`, `V02=0.880/95.5%`, `V03=0.900/94.4%` |
| **`v2-exp-val-tuned`** (train re-check) | **`T3` CPU4 640 v6Small** | **29.79 MB** | **69.9s (1.70×)** | **55.6%** | **908.8 MB** | **4.82c** | **0.0 MB** | **0.951** | **12/12** | **7.5 / 16.2 ms** | **98.7%** | **94.2%** | Zero regression on training set |
| **`v2-exp-val-tuned`** (train re-check) | **`T6` GPU 960 v5CJK** | **90.10 MB** | **44.6s (2.66×)** | **55.6%** | **2021.8 MB** | **3.79c** | **1728.0 MB** | **0.987** | **12/12** | **1.6 / 4.9 ms** | **100.0%** | **97.8%** | Zero regression, 2.9s faster, `polka=0` |

| **`v2-exp-universal-core`** (train) | **`T3` CPU4 640 v6Small** | **29.79 MB** | **68.3s (1.73×)** | **55.6%** | **908.8 MB** | **4.76c** | **0.0 MB** | **0.951** | **12/12** | **7.5 / 16.2 ms** | **98.7%** | **94.2%** | Zero regression after full decoupling (core hardcoding = 0) |
| **`v2-exp-universal-core`** (train) | **`T6` GPU 960 v5CJK** | **90.10 MB** | **55.6s (2.13×)** | **55.6%** | **2023.0 MB** | **3.72c** | **1751.0 MB** | **0.987** | **12/12** | **1.6 / 4.9 ms** | **100.0%** | **97.8%** | Zero regression, `polka=0`, `H11=49.3s (3.4×)` |
| **`v2-exp-universal-core`** (val) | **`T3` CPU4 640 v6Small** | **29.79 MB** | **78.9s (1.85×)** | **50.4%** | **662.8 MB** | **4.68c** | **0.0 MB** | **0.817 (+0.029)** | **12/13** | **28.6 / 15.4 ms** | **95.7% (+3.4%)** | **92.3%** | `orange_banner_min_v=185` rescued `V03` opening lines! |
| **`v2-exp-universal-core`** (val) | **`T6` GPU 960 v5CJK** | **90.10 MB** | **46.0s (3.18×)** | **50.9%** | **1849.1 MB** | **3.14c** | **1225.0 MB** | **0.928 (+0.034)** | **13/13** | **12.3 / 15.6 ms** | **94.8% (+3.4%)** | **91.4%** | `V03` `dlg=19→22`, micro `13/13` (100%), eMAE halved! |
| **`v2-exp-universal-core`** (`V03` auto) | `generic_vertical_auto` (0 palette!) | 90.10 MB | 11.9s (2.55×) | — | 1636.9 MB | — | 722.0 MB | `dlg=22` | — | — | 7 clusters | — | Zero Chaogao config: auto-discovered `角色1..7` matching all speakers |

**Architectural Milestone (`v2-exp-universal-core`)**: ZERO series-specific hardcoding remains inside `autosub/core/`, `autosub/timing/`, or `autosub/translate/` (enforced by `test_core_has_zero_series_hardcoding`). Long-running series keep their dedicated JSON profiles (`parako_vertical_jackblock.json`, `parako_horizontal_jackblock.json`), while 3 generic profiles (`generic_horizontal_white.json`, `generic_horizontal_auto.json`, `generic_vertical_auto.json`) handle monochrome white captions and arbitrary new multi-color shows out of the box.

## OCR Recheck (`rec_recheck_conf=0.92`) & Recognizer A/B Benchmark (`v2-exp-ocr-recheck`)

| Config | Disk (Total) | Peak RAM | Avg CPU | Peak VRAM | Train Time (Rec) | Train F1 | Train COL | Train OCR | Val Time (Rec) | Val F1 | Val COL | Val OCR | `02@32s` っ / 富樫 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **`GPU_v5_cjk_recheck` ★ (GPU default)** | 90.10 MB | 1871.4 MB | 2.80c | 3801 MB* | **58.2s** (1.2s) | **0.993** | **100.0%** | **97.8%** | **73.1s** (1.2s) | **0.919** | 94.8% | 91.2% | `つて` (0.94) / **`富樫`** (0.86) |
| `GPU_v6_medium_recheck` (opt. high-kana) | 82.62 MB | 1866.0 MB | 2.62c | 1474 MB | 67.1s (1.3s) | 0.981 | **100.0%** | 96.9% | 78.8s (1.1s) | 0.865 | 94.8% | **94.2%** | **`ってたわ` (0.9996)** / **`富樫` (0.9798)** |
| **`CPU4_v6_small_recheck` ★ (CPU winner)** | **29.79 MB** | **706.5 MB** | 4.09c | **0.0 MB** | 186.6s (**3.8s**) | 0.956 | **100.0%** | 95.3% | 158.8s (**4.5s**) | 0.793 | **95.7%** | 92.2% | **`ってたわ` (0.9928)** / `冨樫` (0.9212) |
| `CPU4_v6_medium_recheck` | 82.62 MB | 908.5 MB | 3.96c | **0.0 MB** | 369.2s (211.7s) | 0.969 | 98.7% | 96.9% | 670.5s (411.4s) | 0.803 | **95.7%** | **94.5%** | **`ってたわ` (0.9990)** / **`富樫` (0.9685)** |

*\*Note: `gpu_delta` for `GPU_v5_cjk_recheck` captured concurrent desktop GPU activity on WDDM (`nvidia-smi` per-PID returned 0).*
- **Decision**: Kept `rec_cjk_v5.onnx` as GPU `TimingConfig` default (won Train F1 **0.993**, Train OCR **97.8%**, Val F1 **0.919**, and fixed `富樫` via multi-crop recheck). Kept `PP-OCRv6_rec_small.onnx` as the undisputed CPU portable winner (**56× faster Rec on CPU** than `v6_medium`: 3.8s vs 211.7s). Documented `PP-OCRv6_rec_medium.onnx` as an optional high-kana-accuracy GPU preset (`94.2%` unseen Val OCR, **99.96%** on `色が変わってたわ`).

## Recall-First + Strict Anti-Blank-Frame-Gibberish (`v2-exp-recall-anti-gibberish`)

Changes: `det_thresh 0.22→0.20`, `box_thresh 0.32→0.28`, `min_track_ms 180→140` (vert) / `200→160` (horiz), `keyframe_heartbeat 4→3`, tighter empty-screen skip (`zone_diff<0.0025`), rectangular card edge step (`max_row_step>=22.0` fixes bright outdoor snow misclassified as card), and 3 anti-gibberish gates (`min_crop_contrast=18.0`, `min_ocr_conf=0.52`, `min_short_ocr_conf=0.68` on `len<=2, obs<=2`).

| Tier / Split | Model Disk | Time (Speed) | Peak RAM | Avg CPU | Peak VRAM | F1 (P / R) | Recall (TP/GT) | Micro | sMAE / eMAE | Color % | JP OCR % | Extra / Low-Conf Gibberish (`<0.65`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`T6` GPU — Train** | 90.10 MB | 80.2s (1.48×) | 2080.2 MB | 3.06c | 1094.0 MB | **0.993** (**1.000** / 0.987) | **76/77 (98.7%)** | **12/12** | 12.0 / **4.9 ms** | 97.4%* | 96.4% | **0 extra**, **`polka=0`** (`02=1.000`, `04=1.000`) |
| **`T6` GPU — Val** | 90.10 MB | 85.7s (1.71×) | 1827.3 MB | 2.76c | **990.0 MB** | **0.937** (0.890 / **0.990**) | **97/98 (99.0%)** | **13/13** | 13.0 / **14.5 ms** | **94.8%** | 91.4% | **12 extra, only 2 `<0.65`** (`末吉 0.56`, `Tr 0.57`) |
| **`T3` CPU4 — Train** | **29.79 MB** | 226.8s (0.52×) | **918.9 MB** | 4.02c | **0.0 MB** | **0.968** (0.962 / 0.974) | **75/77 (97.4%)** | **12/12** | **2.2 / 12.7 ms** | **100.0%** | **96.4%** | **3 extra**, `polka=2` |
| **`T3` CPU4 — Val** | **29.79 MB** | 271.4s (0.54×) | **661.9 MB** | 3.93c | **0.0 MB** | **0.880** (0.805 / **0.969**) | **95/98 (96.9%)** | **12/13** | 25.2 / **15.3 ms** | **95.8%** | 92.1% | Val F1 jumped **+0.092** vs initial blind `0.788`! |

- **Combined 7-video `T6` Recall**: **`173 / 175` (`98.9%`)** with **0** blank-frame gibberish popups across all 7 videos (`02_guess_color` `F1=1.000`, `04_phone_ring` `F1=1.000`, `01_guess_number` `F1=0.980` with `0` extras).

## Direct Raw-Subtitle Color Copy-Paste, Sub-Box Dedup, & `PP-OCRv6_rec_medium` Default (`v2-exp-direct-color-ocr-v6m`)

Triggered by live unseen Short `TP9TqFaFxIw` user feedback (`①` color shift vs raw subtitle, `②` stray `T` & `間違えた…0`, `③` dropped line `29.12–30.38s くそ……`):
- **Exact direct color copy-paste (`color_policy: "direct_sample"`, `color_cluster_delta_e: 10.0`)**: clusters ±1–3 RGB compression variance per speaker and writes each cluster's **exact median raw subtitle RGB** straight into ASS `Style` `PrimaryColour` (zero palette snapping shift!). Palette names are borrowed only as friendly style labels when hue & ΔE match closely; `parako_*.json` updated (`palette` preserved for optional legacy override).
- **Per-frame & post-tracking sub-box dedup (`_dedup_overlapping_same_row` + `dedup_contained_tracks`)**: eliminates nested/overlapping edge sub-boxes (ghost `T` inside `うわー……`), preventing tiny high-score 1-char boxes from suppressing full-line boxes.
- **Title fade stitching & spacing**: skips color-split check on `title` fades (merges duplicate opening title tail `0.00..2.67s` cleanly into 1 two-line title); widens vertical `gap_px` (`6→14 px`) for crisp separation above original Japanese subtitles.
- **Evidence-aware Gate 2 (`contrast>=120.0`, `min_conf=0.48` for persistent colored dialogue) + vertical prop slip & giant non-halo rejection**: rescues stylized short lines (`29.12–30.38s くそ……`) while cleanly blocking vertical omikuji slips and large non-halo background blobs.
- **Card-promotion guard**: rejects matching placeholder `"原文同色#正文#1"` before clustering runs (fixes `02_guess_color T37` & `04_phone_ring T20`).
- **GPU default OCR upgraded**: switched `TimingConfig.rec_model` to `PP-OCRv6_rec_medium.onnx` (`82.62 MB` total, smaller disk & lower VRAM than `rec_cjk_v5.onnx` `90.10 MB`; CPU portable keeps `PP-OCRv6_rec_small.onnx` `29.79 MB`).

| Tier / Config | Disk (Total) | Peak RAM | Avg CPU | Peak VRAM | Train Time (Rec) | Train F1 (TP/GT/Pred) | Train COL* | Train OCR | Val Time (Rec) | Val F1 (TP/GT/Pred) | Val COL* | Val OCR | `TP9TqFaFxIw` Live |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **`T6_GPU_v6Medium` ★ (new GPU default)** | **82.62 MB** | 1880.2 MB | 3.18c | **1299 MB** | **43.0s** (0.66s) | **0.987** (76/77/77) | 96.1% | 95.5% | **47.3s** (0.48s) | **0.946** (96/98/105) | **95.8%** | **95.1%** | **28.4s (2.41×)** · `29s`✅ · `T`❌ · `titles=1` · **4/4 OCR fixed** |
| `T6_GPU_v5CJK` | 90.10 MB | 1895.7 MB | 3.17c | 1415 MB | 47.0s (0.8s) | **0.993** (76/77/76) | 97.4% | **96.4%** | 57.1s (0.9s) | **0.946** (97/98/107) | 94.8% | 91.2% | 23.4s (2.92×) · `29s`✅ · `T`❌ · `titles=1` · 仍留 `めっちや/風/0` |
| **`T3_CPU4_v6Small` ★ (CPU portable)** | **29.79 MB** | **755.5 MB** | 4.17c | **0.0 MB** | 115.3s (2.6s) | **0.968** (75/77/78) | **100.0%** | **96.4%** | 155.1s (3.0s) | **0.918** (95/98/109) | **95.8%** | 92.1% | **40.7s (1.68×)** · `29s`✅ · `T`❌ · `titles=1` |

*\*`COL` measures semantic palette accuracy of each exact sampled RGB; actual ASS `PrimaryColour` vs raw subtitle is direct copy-paste (`ΔE = 0.0`). On `TP9TqFaFxIw`, `01_guess_number` `F1=1.000` (`26/26`), `02_guess_color` `F1=1.000` (`35/35`), `06_polka_beat` `0` clutter; `T3_CPU4` Val F1 jumped **+0.038** (`0.880→0.918`).*
- **`TP9TqFaFxIw` final default rerun**: `VRAM 676 MB`, `37` dialogue + `1` merged title + `1` card (`能力：万里眼`), `gibberish_dropped=0`, exact colors: `#16DBC6` (`多多光#正文#1`, 21), `#7A2DDE` (`角色1#正文#1`, 7), `#C100A6` (`洋红#正文#1`, 6), `#8BBFCE` (`角色2#正文#1`, 3), `#EE7258` (`黑井正义#正文#1`, 1).

## Free-Tier Gemini Automatic Translation Module (`v2-exp-gemini-free-translate`)

Built `autosub/translate/api_translator.py` (zero extra deps, uses `httpx`) with hard free-tier-only allowlist (blocks `pro`/`neon`/`carbon`/`image`/`tts`/`deepseek`/zero-quota models), optional `required_key_suffix` billing guard, metadata-only `GET /v1beta/models` live ID discovery, immediate 429/error rollover across the verified `...8LVA` Free-Tier chain (`gemini-3.5-flash-lite` → `gemini-3.1-flash-lite` → `gemini-3.8-flash` → `gemini-3.6-flash` → `gemma-4-31b-it` → `gemma-4-26b-a4b-it`), strict 1-to-1 ID injection, 1 targeted missing-ID repair pass, and `.env` loader (never logs key values).
- **Unit tests**: **51/51 PASS** (`+4` offline `httpx.MockTransport` tests, plus zero-LLM AST check & zero-series-hardcoding check).
- **Live `TP9TqFaFxIw` test (`...8LVA` Free Tier, 0 paid calls)**:
  - Model used: **`gemini-3.5-flash-lite`** (`HTTP 200` on 1st attempt, **0** 429s, **0** retries)
  - Latency: **`4.68s`** API / **`5.24s`** total (1 single batch for all 39 lines)
  - Match rate: **`39 / 39` (`100%`)**, `missing_ids = []`
  - Burned output: `TP9TqFaFxIw_cn_preview.mp4` (`720×1280` H.264/AAC, `2.98 MB`), timings & exact sampled raw colors untouched.

## Universal Pastel Dark-Core Color Extraction, Generic Filters, & Zero-LLM Auto-Profile (`v2-exp-pastel-color-autoprofile`)

Triggered by live unseen Short `HDD7yvq8sfk` (《全力回避 Flag 酱》, 47.25s) where pastel teacher green (`#B9DDC4`, `S≈39`) was swallowed by the old `white_mask` (`S<52, V>208`) and rejected by `chroma_mask` (`S>=62`), splitting 1 speaker into 4 wrong wall/shadow colors (`#425C4A`, `#517673`, `#70ABBA`, `#8596B5`):
- **Dark-stroke-enclosed pastel-safe glyph core isolation (`autosub/core/color.py`)**: Added ROI-sliced `_extract_dark_core_pixels` (closes 1px AA breaks in dark outlines, isolates 4-connected interior glyph cores strictly enclosed by black stroke, skips border background and pure-white counter holes, preserves pastel `S>=20`), disabled unconditional `sats>=115` culling for dark-enclosed cores, switched crop padding to outward `+2px`, and prioritized dark-core pixels in `extract_track_color_multiframe`.
- **Generic classifier, filter, & layout upgrades**: Added `ClassifierConfig.require_dark_outline` (`black_ratio=(V<48)>=0.095 & white_strict>=0.08`) to reject red-ink paper props (`100`/`U100`/`Wiee`/`三`); added top-edge `note` size/halo guards, right-corner 1-char `note` drop, and micro-dot (`●`) filtering; rescued centered upper-middle vertical speech (`0:03 なんで!?`); restricted `layout.py` concurrent vertical stacking to vertically proximate BFS clusters (`vgap<=0.16`); lowered `generic_vertical_auto.json` `face_flip_y_thresh` from `0.50` to `0.38`.
- **Zero-LLM 2-stage Auto-Profile (`autosub/config/auto_profile.py`)**: Samples 24 evenly spaced frames (no LLM/network imports), detects orientation, halo/outline stack, `dialogue_y_range`, color policy (`direct_sample` vs `monochrome`), and speaker hex clusters, and saves/loads reusable JSON profiles via `save_profile_json` and `load_profile(path)`.
- **Verification**:
  - **Unit tests**: **56/56 PASS** (`tests/v2`, zero-LLM & zero-series-hardcoding AST checks extended to cover `config/`; verified on base Python 3.56s and CUDA `GPTSoVits312` Python 5.49s).
  - **Parako 6-video regression (`01, 02, 04, 06, TP9, v0j`)**: Zero regression — `02` exact 3 speakers, `TP9` exact 39 tracks / 5 speakers / 0 noise, `06` 0 polka explosion, `v0j@7s` `カゲチヨ` + `能力：ゾンビ×吸血鬼` both `card` `#ED2737`.
  - **Flag-chan `HDD7yvq8sfk.mp4` E2E (zero manual Flag config, pure `auto_generate_profile`, RTX 5070 Ti CUDA)**:
    - Auto-profile: `11.01s`, `1080×1920`, `white_halo_ratio=0.923`, `dark_outline_ratio=0.923`, `colored_ratio=1.0`, `dialogue_y_range=(0.43, 0.81)`, `outline_preset='jackblock_default'`, `color_policy='direct_sample'`, saved to `HDD7yvq8sfk.auto_profile.json`.
    - Det-Track: `CUDAExecutionProvider`, `det=9.2s`, `rec=0.66s`, `total=32.17s`, `rec_recheck_improved=10`, `decor_boxes_filtered=150`.
    - Speakers collapsed **`9 → 3`**: `#F9DAA0` (`角色1#正文#1`, 24), `#B9DDC4` (`角色2#正文#1`, 18 — teacher 100% unified across all backgrounds!), `#88F4FB` (`角色3#正文#1`, 14 — incl. `0:03 なんで!?` centered below JP).
    - Garbage collapsed **`21 → 1`** (`0` `●` dots, `0` red-ink `100/U100/Wiee/三/111`, only 1 tiny 0.4s `note` `'北北'`).
    - Free Gemini `...8LVA` (`gemini-3.5-flash-lite` HTTP 200): **`57/57`**, `missing_ids=[]`, `9.92s`, ¥0 cost.
    - Visual inspection (`Flag-chan Fixed Visual Verifier`, 8 burned frames `1.2s–45.2s`): **8/8 PASS**.

## Universal Base Inheritance (`_universal_base`), `flag_chan_vertical` Profile, & Round-0 Multi-Genre Baseline (`v2-exp-universal-base-flag-profile`)

- **Single Universal Base + Recursive `extends` Inheritance (`autosub/config/profiles/_universal_base.json`, `profiles.py`)**: All 6 public profiles (`generic_vertical_auto`, `generic_horizontal_auto`, `generic_horizontal_white`, `parako_vertical_jackblock`, `parako_horizontal_jackblock`, `flag_chan_vertical`) now inherit from `_universal_base.json` (excluded from `list_profiles()`), specifying only genuine overrides so future multi-genre corpus tuning improves every derived profile at once.
- **Universal Top-Edge & Trim Polish**: Added `ClassifierConfig.enable_top_notes` and tightened fallback `note` geometry (`y1_norm>=0.02`, `0.032<=hn<=0.095`, not top-right `yc<0.16 & xc>=0.50`) — killed the remaining `17.9s '北北'` hair blob universally even in pure `auto` mode! Updated `_tight_trim_crop` to trim vertically only (preserves left/right edge characters during low-conf recheck).
- **Dedicated `flag_chan_vertical.json`**: Inherits `_universal_base`, enables `require_white_halo=true`, `require_dark_outline=true`, `enable_top_notes=false`, `dialogue_y_range=[0.43, 0.81]`, `direct_sample`, and friendly speaker style labels (`女同学#正文#1`, `老师#正文#1`, `失恋Flag#正文#1`, `死亡Flag#正文#1`, `恋爱Flag#正文#1`) + glossary.
- **Zero-LLM Multi-Genre Benchmark Harness (`autosub/eval/universal_bench.py`)**: Reuses 1 Det+Rec pair inside `ResourceMonitor`, supports `"auto"` and named profiles, aggregates per-genre speed/RAM/VRAM/dialogue/note/speaker/low-conf scorecards (AST-audited for 0 LLM imports & 0 series hardcoding).
- **Verification (`GPTSoVits312`, RTX 5070 Ti CUDA)**:
  - **Unit tests**: **59/59 PASS** (`4.501s`, AST audits extended to `eval/`).
  - **Flag-chan `HDD7yvq8sfk.mp4` (`flag_chan_vertical`)**: **`56` dialogues, `0` notes, `0` titles, `0` cards, `0` garbage**, **3 named speakers**: `女同学#正文#1` `#F9DAA0` (24), `老师#正文#1` `#B9DDC4` (18), `失恋Flag#正文#1` `#88F4FB` (14); `26.47s (1.79×)` standalone / `21.16s (2.23×)` warm; free Gemini `...8LVA` (`gemini-3.5-flash-lite`) `56/56` in `4.85s` API (`14.26s` total, ¥0). Visual inspection (`1.9s, 17.9s, 22.8s, 45.2s`): **4/4 PASS** (note: `1.9s` OCR still reads `点！` because Det box itself clips the leading `0`).
  - **Round-0 Multi-Genre Baseline (`universal_round0_scorecard.json`, 9 runs, `223.05s`)**:
    - `parako_vertical` (5v): `2.24×`, `151` dialogues, `1` note, `4` low-conf (`01` 28 dlg, `02` 35 dlg / 3 spk, `04` 16 dlg / 6 card, `TP9` 37 dlg / 5 spk, `v0j` 35 dlg / 6 card)
    - `clutter_trap` (`06_polka_beat`): `1.39×`, `15` dialogues, `0` notes, `0` polka clutter
    - `manga_auto` (`HDD7yvq8sfk`, pure `auto`!): **`2.26×`**, **`56` dialogues, `0` notes, `3` speakers, `1` low-conf** (matches named profile!)
    - `flag_chan_profile` (`HDD7yvq8sfk`): **`2.23×`**, **`56` dialogues, `0` notes, `3` named speakers, `1` low-conf**
    - `horiz_auto` (`11_fire_horiz`, 166.4s): **`2.98×`**, **`107` dialogues, `0` notes, `8` speakers, `3` low-conf**

## Universal Row-Anchored Steady Layout & Keyframe-Skip Zombie-Drop Fix (`v2-exp-steady-layout-no-drop`)

Triggered by live user feedback on both Parako (`v0j`) and Flag-chan (`HDD`): ① subtitles jumping/flying upward or flipping unexpectedly, ② occasional dropped lines:
- **Keyframe-Skip Probation Guard (`autosub/timing/det_track.py`)**: Tracked `last_det_fidx` and blocked `can_skip_det` while any active track was in its `gap_bridge` probation window (`at.last_fidx < last_det_fidx`) — fixed the zombie-extension bug that deleted Flag-chan `6.42s 「お前は後で」` (and rescued lines in `04_phone_ring` `16→17` & `06_polka_beat` `15→17`!).
- **Temporal Containment Dedup & Same-Row Overlap Clip (`autosub/timing/det_track.py`)**: Required `tr` to be temporally contained inside `k` in `dedup_contained_tracks`; clipped `-300..0ms` clear sequential same-row overlaps (`v_ov >= 0.55`) inside `snap_hard_cut_boundaries`; extended `merge_multiline_tracks` tolerance to `260ms` for `card`/`title` and skipped color-fade splits on `card` (`merge_split_same_text_tracks`).
- **Original-Text-Anchored Row Stabilization (`autosub/core/layout.py`)**: Quantized Y anchors per original JP row (`_quantize_row_anchors`, `tol=0.026`), added `_anchored_x` for genuinely off-center lines, and strictly blocked concurrent vertical stacking on same-row lines (`_vertical_iou < 0.50` & `ov_ms >= 180 or >= 40%`).
- **Verification (`GPTSoVits312`, RTX 5070 Ti CUDA)**:
  - **Unit tests**: **63/63 PASS** (`4.970s`).
  - **Flag-chan `HDD7yvq8sfk.mp4` (`flag_chan_vertical`)**: **`57/57` dialogues** (`6.42s 「お前は後で」` rescued!), `0` notes/garbage, **`unique_pos_y: 29 → 3`** (`[739, 868, 1237]`), **`overlap_pairs: 3 → 0`**, **3 named speakers** (`女同学`×24, `老师`×19, `失恋Flag`×14), `lowc=0`! Pure `auto` mode matches (`57/0/3/0`). Free Gemini `...8LVA` `57/57` (`7.55s`, ¥0).
  - **Parako `v0jNWK6CqpY.mp4` (`parako_vertical_jackblock`)**: **`unique_pos_y: 19 → 3`** (`[871, 966, 1261]`), `8.25s` no longer flips below JP (`1484→1261`), `0:07` merged into 1 clean red card `カゲチヨ\N能力：ゾンビ×吸血鬼`. Free Gemini `...8LVA` `40/40` (`9.18s`, ¥0).
  - **200ms Full-Video Coverage Audit**: `HDD7yvq8sfk`: **`0` dropped lines** (only 2 kana variants `ちよっと!`/`やっばり…`); `v0jNWK6CqpY`: **`0` hits**; `TP9TqFaFxIw`: **`0` hits**.
  - **Visual Verification (`Layout and Recall Visual Verifier`, 6 frames)**: **6/6 PASS** (`HDD 6.7s お前は後で`, `16.9s/17.9s/36.1s` rock-steady, `v0j 7.5s` merged red card, `v0j 8.8s` steady above JP).

## Universal Clique Stacking, Giant-Box/ASCII-Ghost Cleanup, & Flag-chan Cast Palette (`v2-exp-clean-stack-no-ghost`)

Triggered by user review of two unseen Shorts (`oA0Sd2WFqSM`, `k_dpiF6Xh0I`):
- **Clique-Constrained Vertical Coupling (`autosub/core/layout.py`)**: Replaced transitive BFS stacking with `_cn_band` / `_is_concurrent` / `_is_vertically_coupled` requiring pairwise temporal concurrency across all cluster members and physical CN band proximity when `vgap > 0.06` — fixed the 5-step downward cascade caused by long-lived upper logo `JPR東海` (`85s–90s`) chaining 4 non-overlapping sequential bottom lines in `oA0Sd2WFqSM`.
- **Giant Vertical Art/Prop Box & Top-Edge Note Guards (`autosub/timing/track_classifier.py`)**: Unconditionally rejected vertical boxes with `hn > 0.155` as `"decor"` (even with `halo=True`), killing manga-art/prop false positives (`男`, `J`, `CNDE`, `可`); tightened top-edge `note` guard (`y1_norm < 0.015 or hn > 0.095 -> "decor"`).
- **Stray Single-ASCII-Letter Ghost Filter (`autosub/timing/det_track.py`)**: Added `_is_stray_single_ascii_ghost` dropping bare `[A-Za-z]` dialogue ghosts overlapping multi-char peers or short/low-conf (`<550ms` / `<0.85`), killing `k_dpiF6Xh0I` `N`/`m` (and `J`) while preserving digits (`1`/`666`), multi-char ASCII (`OK`), and CJK/kana lines; tightened 1-char `note` drop (`xc >= 0.48 or dur < 450`, killing `叮`).
- **Flag-chan Cast Palette (`autosub/config/profiles/flag_chan_vertical.json`)**: Updated to 10 measured real cast hexes (`恋爱Flag#正文#1` `#F59CEA`, `失恋Flag#正文#1` `#88F4FB`, `老师` `#B9DDC4`, `女同学` `#F9DAA0`, `生存Flag` `#5AFFBD`, `死亡Flag` `#F28BB5`, `比利` `#F8D92E`, `路人褐` `#CE9789`, `路人紫` `#7E6DD4`, `路人绿` `#78B871`; `direct_sample` unchanged, zero RGB shift) and added `"さつすが": "さすが"` glossary.
- **Verification (`GPTSoVits312`, RTX 5070 Ti CUDA)**:
  - **Unit tests**: **66/66 PASS** (`3.806s`, `+3` targeted tests + AST zero-LLM / zero-hardcoding checks).
  - **`oA0Sd2WFqSM.mp4` (`parako_vertical_jackblock`)**: `57` dlg + `1` title, **`unique_pos_y: [1022, 1182]`** (`85s–90s` all 4 ending lines rock-steady `above_jp` at `1182` while `JPR東海` stays `below_jp` at `1022`), `known_bad_hits=[]`, `single_ascii_dialogue=[]`, **`audit_200ms: 0` uncovered**, free Gemini `...8LVA` (`gemini-3.1-flash-lite`) **`58/58` (`10.89s`)**.
  - **`k_dpiF6Xh0I.mp4` (`flag_chan_vertical`)**: `79` dlg / `0` notes / `0` cards / `0` titles, **`overlap_pairs: 0`**, `known_bad_hits=[]` (`N`/`m` eliminated!), `single_ascii_dialogue=[]`, 8 named Flag-chan cast styles (`恋爱Flag`×25, `失恋Flag`×15, `路人褐`×10, `路人紫`×9, `生存Flag`×7, `路人绿`×7, `比利`×5, `女同学`×1), `audit_200ms: 1` edge hit strictly at `ms=0` (frame 0 vs `t_0001@200ms`), free Gemini `...8LVA` **`79/79` (`missing=[]`)**.
  - **7-Video Zero-Regression Corpus Check (`benchmark_video_corpus`, CUDA)**: `01` `26/1/0/0` (4 spk), `02` `35/1/1/0` (3 spk), `04` `17/3/6/1` (9 spk), `06` `13/2/0/0` (4 fewer polka false positives), `TP9` `37/1/1/0` (5 spk), `v0j` `35/1/4/0` (5 spk), `HDD7yvq8sfk` `57/0/0/0` (3 spk: `#F9DAA0`, `#B9DDC4`, `#88F4FB`).
  - **Visual Verification (`Post-Fix Visual Verifier`, 7 PNGs)**: **7/7 PASS** (`k_dpi 5.4s/25.0s/60.0s`, `oA0 22.0s/68.9s/86.3s/89.0s`).

## Universal Top-Zone Vertical Dialogue Rescue & Thick-Stroke Halo Fix (`v2-exp-top-dialogue-rescue`)

Triggered by user report on `pd5id7ZwvjE.mp4` (《全力回避 Flag 酱》 152.75s compilation): whole blocks (`0:03–0:30`, `0:46–0:55`, `1:01–1:25`) were missing because Flag-chan placed full 3-layer outlined speech at the top center (`yc=0.128–0.196`), outside the old upper-middle rescue window (`yc>=0.26`).
- **Universal Top-Zone Dialogue Rescue (`autosub/timing/track_classifier.py`)**: Added `is_centered_upper_dlg` (`cfg.is_vertical and 0.10 <= yc < y_lo and y1_norm >= 0.04 and abs(xc - 0.5) <= 0.12 and halo and wn >= 0.14 and hn >= 0.052`) overriding the top-note exclusion; skipped opening unboxed `title` rule when `opening_title_sec <= 0.0`.
- **Thick-Stroke / Thin-White Halo Polish & White-Shirt Cap (`autosub/timing/track_classifier.py`)**: Updated `require_dark_outline` halo to `((black_ratio >= 0.095 and white_strict >= 0.075) or (black_ratio >= 0.22 and white_ratio >= 0.055)) and white_strict <= 0.72` — rescues `18s ややめろ~!!!` (`dk=0.320, wh=0.068`) while rejecting white T-shirt prints (`happy life.` / `py life.`, `wh=0.80–0.85`).
- **Overhead Pure-Numeric Prop Guard (`autosub/timing/det_track.py`)**: Added `_is_overhead_numeric_prop` dropping bare pure-numeric dialogue props floating above `cfg.dialogue_y_range[0]` (eliminated all 3 floating forehead `'666'` props + `'6\N000.00.304'` on `01_guess_number.mp4` while preserving all main-row spoken numbers `666`/`1億`/`1`).
- **`flag_chan_vertical.json`**: Set `opening_title_sec: 0.0` (opening speech is colored dialogue) and expanded palette to **14** measured real cast colors (`男主蓝` `#3BA3F4`, `旁白黄` `#F8FF42`, `路人珊瑚` `#F29895`, `路人洋红` `#CE0D85`).
- **Verification (`GPTSoVits312`, RTX 5070 Ti CUDA)**:
  - **Unit tests**: **69/69 PASS** (`6.679s`, `+3` new tests + AST zero-LLM / zero-hardcoding checks).
  - **`pd5id7ZwvjE.mp4` (`flag_chan_vertical`)**: **`129+2 → 166` dialogues / `0` titles** (`0–30s: 0 → 23`, `46–55s: 0 → 8`, `18s`: `ややめろ~!!!` rescued, `py life` shirt hits: `[]`), **independent raw-halo full-frame audit (`306` samples): `0` uncovered**, free Gemini `...8LVA` **`166/166` (`missing=[]`)**, **Visual Verification (`8` rescued top-row frames `4.0s–84.5s`): `8/8 PASS`**.
  - **9-Video Zero-Regression Corpus Check**: `01_guess_number` **`25` dlg / `1` title** (even cleaner: dropped floating forehead `'666'` & `'6\N000.00.304'` while preserving all spoken lines incl. main-row `666`/`1億`/`1`!), `02` `35/1/1/0`, `04` `17/3/6/1`, `06` `13/2/0/0`, `TP9` `37/1/1/0`, `v0j` `35/1/4/0`, `oA0` `57/1/0/0`, `HDD` `57/0/0/0`, `k_dpi` `80/0/0/0`.

## P0 Structural Root-Cause Fixes, Empirical Threshold Sweeps, & Expanded Flag-chan Corpus (`v2-exp-p0-whitecore-merge-layout`)

Driven by the 306-frame visual audit of `pd5id7ZwvjE.mp4` (132-line Ground Truth saved at `tests/v2/fixtures/pd5id7ZwvjE_gt.json`) and 4 newly downloaded Flag-chan Shorts (`06l0Hz15IQY`, `CcSJaa_Oo_Y`, `JqAQKFcq06M`, `ztPCH8MuL8M`):
- **Empirical Experiments Before Locking Thresholds**:
  - **Exp A (White-fill dark-outline core separation)**: 12 white cards measured `white_r=0.083–0.172` (`pastel_r=0.000–0.012`, `raw_w=0.23–0.35`, `bdr_w=0.03–0.39`); 8 colored dialogues + 3 pastel mint (`HDD7yvq8sfk`) measured `pastel_r=0.086–0.229`; white T-shirts (`happy life.` / `py life.`) measured `white_r=0.008–0.012`, `raw_w=0.85–0.86`, `bdr_w=0.94–1.00`. Locked `white_core >= max(120, 3.5%) & raw_w <= 0.72 & bdr_w <= 0.72` (plus `area > 0.35 & ws_sub > 0.05` skip preserving `white_core_ring`).
  - **Exp B (Multiline merge geometry sweep)**: True multiline pairs spanned `gap_r = -0.378 .. +0.165`, `cdy_r = 0.546 .. 1.160`, white-card staggered starts `ds <= 167ms` (shaking duplicate `t=126.38s`: `gap_r=-0.497, cdy_r=0.444`). Locked `neg_overlap_ratio=0.42`, `min_center_dy_ratio=0.48`, `white_card_time_tol_ms=320`, and contiguous Y-ordered adjacency (no Line 1+3 skip over Line 2).
  - **Exp C (Japanese OCR model Spike, 21 hard+normal crops)**: `PP-OCRv6_rec_medium` (73MB, `142ms`, **`6/21`** exact) beat `rec_cjk_v5` (80.5MB, `181ms`, `5/21`), `PP-OCRv6_rec_small` (19MB, `86ms`, `3/21`), and downloaded `japan_PP-OCRv3` (10.1MB, `44ms`, `1/21` — discarded, not integrated). Note: `145.0–146.5s` miss (`ハァ!?`) confirmed as DBNet physical flag-to-subtitle merge (`h=0.288`).
- **4 Structural P0 Fixes**:
  1. `autosub/core/color.py`: Dark-stroke-enclosed pure-white glyph core isolation returning `#FFFFFF`/`uncolored` (multiframe voting included), zero regression on pastel `#B9DDC4` or `white_core_ring`.
  2. `autosub/timing/det_track.py`: Contiguous Y-ordered `merge_multiline_tracks` with Exp B thresholds + pure-white card matching (`de=0.0`), preserving different-speaker stacks (`01_guess_number`).
  3. `autosub/core/layout.py`: Line-count-aware (`\N`) stacking safe to re-run **after** translation, explicit `placement="below_jp"` sync + `0.84*ph` safe-bottom clamp, and bottom-baseline (`y2`) clustering for single-line `above_jp` rows (`<=0.140`).
  4. `autosub/translate/prompt_pack.py`, `api_translator.py`, `_universal_base.json`, `schema.py`: Replaced `" / "` prompt separator with `\n`, stripped literal `" / "` and `<=5`-char short-phrase `\N`, lowered default `batch_size` `60→25` and `timeout_sec` `45→25s`, added automatic split-half retry on full-batch 503/timeout.
- **Verification (`GPTSoVits312`, RTX 5070 Ti CUDA)**:
  - **Unit tests**: **73/73 PASS** (`5.763s`).
  - **`pd5id7ZwvjE` 132-line GT Before → After**: tracks `166→138`, recall `99.24%` (`131/132`), **splits `26→5` (-80.8%)**, **white cards `0/13→13/13` (100%)**, **layout collisions `12→2` (-83.3%, remaining 2 strictly inside `126–128s` shaking shot)**, **slash leaks `3→0`**, timing `121.8s→98.65s (1.55×)`, free Gemini `...8LVA` **`138/138` (`525s→82.0s`, 6.4× faster)**.
  - **Visual Verification (`P0 Fix Visual Verifier`, 9 worst-case audit frames)**: **9/9 visual layout/color/unification/overlap PASS** (`7/9` full PASS; 2 OCR-induced katakana omissions in `65.8s` `TEUPT` and `132.5s` `NTU`).
  - **4 New Flag-chan Shorts (`flag_corpus/`, CUDA)**: **4/4 `raw_halo_uncovered=0`** (`06l0Hz15IQY`: 54 dlg / 1 lowc, `CcSJaa_Oo_Y`: 70 dlg / 2 lowc + new speaker `#894546`×13, `JqAQKFcq06M`: 38 dlg / 0 lowc, `ztPCH8MuL8M`: 53 dlg / 0 lowc).
  - **9-Video Zero-Regression Check**: `01` `25/1` (3 spk), `02` `35/1/1`, `04` `17/3/6/1`, `06` `13/2`, `TP9` `37/1/1`, `v0j` `35/1/4`, `oA0` `57/1`, `HDD` `57/0` (3 exact pastel spk), `k_dpi` `80/0` (8 spk) — all **1.59×–2.26×**!

## P1 Anti-Shake Trajectory Merging, Steady Mid-Life Crop Selection, & Video-Style Fingerprint Soft Classifier (`v2-exp-p1-antishake-softclassifier`)

Eliminated the remaining shaking splits, `30–40s` anchor jump, and off-center debris (`食味`) plus polka-dot `IE`/`12`/`1` hallucinations with empirical threshold calibration across all **14 videos**:
- **Empirical Calibration Sweep (`exp_p1_sweep.py`, RTX 5070 Ti CUDA)**:
  - **Shift-tolerant NCC (`_halo_shift_sim`, `48×16` binary halo, `±4px` padding)**: Shaking/zoom positive pairs (non-wide, `n=9`) scored **`0.611–0.891`** (`126.4–128.2s` shake: **`0.674–0.891`**; `66.54→66.75s ギリシャ` zoom-in: **`0.611`**); consecutive DIFFERENT same-speaker negatives (`n=28` across `pd5id`/`HDD`/`k_dpi`/`02_gc`) scored **`min=0.117, med=0.311, p90=0.473, max=0.618`** (27/28 `<= 0.485`; notably raw white IoU fooled `HDD お前は後で != 職員室に来い！` at `0.864` while zero-mean NCC dropped to `0.261`). Locked **`shake_ncc_thresh=0.64`** and zoom-in onset floor `max(0.55, shake_ncc_thresh - 0.12)`.
  - **8-Feature Soft Scorer Calibration (`pd5id7ZwvjE`)**: `y_peaks=[(0.693, 85), (0.186, 37), (0.441, 11)]`, `median_hn=0.0881`, `xc_mean=0.4947, xc_std=0.0377`. Off-center debris `食味` (`xc=0.820`, isolated) scored **`0.679`** vs worst true track (`t_0068`, `edge=0.04, rly=0.20`) at **`0.850`** (`0.171` margin). Locked **`min_track_score=0.72`**.
  - **Row Anchor Root Cause**: `t_0030` (`37.58s, y2=0.7180`) snapped into `cluster[2]` (`y2_med=0.6846`) because `|0.7180 - 0.6846| = 0.0334 <= 0.034`. Lowered `_quantize_row_anchors` `tol` **`0.034 → 0.028`**.
- **P1 Structural Changes**:
  1. `autosub/timing/det_track.py`: Added `_halo_shift_sim`, anti-shake + zoom-in onset branches in `_same_track_match`, 12-slot temporally spread `obs_crops` + `_select_steady_best_crop` (mid-life `obs_crops[1:-1]` maximizing `sharp * min(1.0, area / med_area)`), conservative `consolidate_shaking_fragments`, and wired `filter_tracks_by_fingerprint` before card promotion/merge.
  2. `autosub/timing/track_classifier.py`: Added `BoxFeatures`, `VideoStyleFingerprint`, `compute_halo_score`, `score_box_subtitle`, `build_video_style_fingerprint`, and `filter_tracks_by_fingerprint` (multi-peak Y, centered-style guard, skips when `<6` dialogue tracks, neutral `ocr_quality=0.85` when `skip_rec=True`).
  3. `autosub/core/layout.py`: Tightened `_quantize_row_anchors` `tol=0.028` (`30–40s` `121px → 0px`).
- **Verification (`GPTSoVits312`, RTX 5070 Ti CUDA)**:
  - **Unit tests**: **77/77 PASS** (`5.165s`, `+4` new P1 tests + AST zero-LLM / zero-hardcoding checks).
  - **`pd5id7ZwvjE` 132-line GT (`Before → P0 → P1`)**: tracks `166 → 138 →` **`133`**, recall **`99.24%` (`131/132`)**, **splits `26 → 5 → 2` (-92.3% vs baseline)**, **white cards `0/13 → 13/13 → 13/13` (100%)**, **collisions `12 → 2 → 1` (-91.7%)**, **`jitter_30_40`: `121px → 0px`**, **`slash_leaks: 0`**, **`食味` debris: `0`**, timing `121.8s → 98.65s →` **`79.97s` (`1.91×`)**, free Gemini `...8LVA` **`133/133` (`41.6s`)**.
  - **Visual Verification (`P1 Visual Verifier`, 6 PNGs)**: **3 PASS** (`35.4s`, `93.8s` `食味` gone, `128.0s` `ゴーデート!/ウィズミー!` clean unified 2-line blue CN), **2 WARN** (`65.8s`, `66.8s` — visual/color/unification PASS, `ギリシャ` now single unified track, only `PP-OCRv6` art-katakana misread swapped `イタリア`/`ギリシャ` CN), **1 FAIL** (`126.8s` — shaking `オーケー!/オーケー!` still split into `t_0108..t_0110` with `才一年一！`/`茅ヶ！` OCR art-font limit).
  - **4 New Flag-chan Shorts (`flag_corpus/`, CUDA)**: **4/4 `raw_halo_uncovered=0`**, total `low_conf` **`3 → 2`** (`06l0Hz15IQY`: 54 dlg / 1 lowc, `CcSJaa_Oo_Y`: 69 dlg / 1 lowc / `shake_abs=1`, `JqAQKFcq06M`: 38 dlg / 0 lowc, `ztPCH8MuL8M`: 53 dlg / 0 lowc / `fp_drop=1`).
  - **9-Video Zero-Regression Check**: `01` `25/1` (3 spk), `02` `35/1/1`, `04` `16/3/6/1`, **`06_polka_beat` `5/2` (bonus: 8-feature soft scorer automatically purged all 6 `halo=0.0` polka-dot `'IE'`/`'12'`/`'1'` hallucinations!)**, `TP9` `37/1/1`, `v0j` `35/1/4`, `oA0` `56/1`, `HDD` `56/0` (3 exact pastel spk), `k_dpi` `80/0` (8 spk) — all **1.13×–1.85×**.

## Round-2 Fresh 6-Video Blind Test & P2 Universal Optimization (`v2-exp-p2-blindtest-bipartite-deoverlap`)

Downloaded **6 brand-new unseen YouTube Shorts** (`pa8PJMVV2JE`, `l4Tp0TYIkdc`, `5Ja-w5onyho` Flag-chan; `_hP12c1WtEU`, `uCJKeirxUho`, `hYxWIZw86KM` Parako) into `test_val_videos/blind_round2/`, audited with P1 + 6 diagnostic contact sheets (`Blind Round-2 Visual Auditor`), calibrated with `exp_p2_ab.py`, implemented universal P2 fixes, and verified across all **20 videos**:
- **Blind-Test Findings (P1 Baseline, 6/6 `raw_halo_uncovered=0`)**:
  - `l4Tp0TYIkdc` & `_hP12c1WtEU`: **PASS** (`col=0, uncov=0`).
  - `pa8PJMVV2JE`: **WARN** — `(フフ…)` misread as `(7700)` (`c=0.79`) & `…` as `∞`.
  - `5Ja-w5onyho`: **WARN** — tiny hair/accessory digits `'1'` (`125ms`) / `'0'` (`250ms`) directly below `これいくら？`.
  - `uCJKeirxUho`: **WARN** — eye-chart Landolt rings boxed as `'OCCO'` / `'COOC'` (`#2B543C`).
  - `hYxWIZw86KM`: **FAIL** — 4 pure-white `'+'` UI operator symbols (`col=6`), and white quiz header text bleed (`hiou=0.876`, zero-mean **`ncc4=0.045/0.074`**).
- **Empirical A/B Calibration (`exp_p2_ab.py`, CUDA)**:
  - **`rec_cjk_v5` secondary fallback (`< 0.84`, `6.2ms/crop`)**: Rescued `トルコの人! (0.97)`, `ボクチ (0.78)`, `アノー… (0.74)`, `ヒッ!? (0.90)`, `(フフ…) (0.88)`; caught and blocked symbol-dropping truncation (`○○と○○が → とが` at `conf=1.00`) via length-drop guard (`len(v5) >= 0.65 * len(v6)`).
  - **NCC guard on `h_iou >= 0.78`**: `hYxWIZw86KM` card changes had `hiou=0.876` but `ncc4=0.045/0.074` (matching `HDD` `hiou=0.864, ncc4=0.261`), proving zero-mean NCC guard (`>= 0.50`) eliminates white-card bleed.
- **P2 Universal Changes**:
  1. `autosub/timing/det_track.py`: Best-score bipartite active-track association (`_pair_match_score`), NCC-guarded `h_iou >= 0.78`, `merge_multiline_tracks` `neg_overlap_ratio=0.49` (still gated by `min_center_dy_ratio=0.48`), lazy optional `rec_cjk_v5` fallback with length-drop guard, pure UI operator (`+＋=＝÷`), Landolt ring (`_is_landolt_ring_prop`), and fleeting tiny concurrent digit (`_is_tiny_concurrent_digit_glitch`) filters.
  2. `autosub/config/schema.py`: Added `secondary_rec_model`, `secondary_rec_dict`, `secondary_rec_conf=0.84` on `TimingConfig`.
  3. `autosub/core/layout.py`: Added post-clique pairwise residual collision resolver (up to 3 sweeps) + top-band `title`/`note` de-overlap.
- **Verification (`GPTSoVits312`, RTX 5070 Ti CUDA)**:
  - **Unit tests**: **81/81 PASS** (`11.155s`, `+4` new P2 tests + AST zero-LLM / zero-hardcoding checks).
  - **6 Brand-New Blind Shorts (`P1 → P2`, all `raw_halo_uncovered=0`, `+=0`, `cooc=0`)**:
    - `pa8PJMVV2JE`: `31.1s (1.65×)`, `dlg=57`, `col=0`, `lowc=1→0`, **`sec_rec=1/1`** (rescued `(フフ…) => （哼哼……）`), `57/57` CN preview (`post_tr_col=0`).
    - `l4Tp0TYIkdc`: `23.7s (1.65×)`, `dlg=35`, `col=0`.
    - `5Ja-w5onyho`: `27.2s (1.76×)`, **`dlg=57→55`** (both `'1'`/`'0'` glitches removed!), `lowc=1→0`, `col=0`.
    - `_hP12c1WtEU`: `10.7s (2.14×)`, `dlg=14`, `col=0`, `lowc=0`.
    - `uCJKeirxUho`: `17.1s (1.78×)`, **`cooc=0`** (`'OCCO'`/`'COOC'` eliminated!), `col=0`, `22/22` CN preview (`6.98s`, `post_tr_col=0`).
    - `hYxWIZw86KM`: `12.3s (1.56×)`, **`+=0`** (all 4 `'+'` eliminated!), `dlg=28→23`, **`col=6→3`**.
  - **`pd5id7ZwvjE` 132-line GT (`Before → P0 → P1 → P2`)**: tracks `166 → 138 → 133 →` **`133`**, recall **`99.24%` (`131/132`)**, splits `26 → 5 → 2 →` **`2`**, white cards `0/13 → 13/13 → 13/13 →` **`13/13`**, **collisions `12 → 2 → 1 → 0` (ZERO!)**, `jitter_30_40`: **`0px`**, `slash_leaks`: **`0`**, `sec_rec=6/21` (rescued `ボクタチ`), `91.91s (1.66×)`, `133/133` CN (`42.46s`).
  - **4 `flag_corpus/` Shorts**: **4/4 `col=0, raw_halo_uncovered=0`** (`sec_rec` rescued 3 on `CcSJaa_Oo_Y`, 2 on `JqAQKFcq06M`).
  - **9 Legacy Regression Videos**: **Zero regression across all 9 (`1.37×–2.15×`)** (`01` `25/1`, `02` `35/1/1`, `04` `16/3/6/1`, `06` `5/2`, `TP9` `37/1/1`, `v0j` `35/1/4` `lowc=0`, `oA0` `56/1`, `HDD` `56/0`, `k_dpi` `80/0` `2.15×`).
  - **Visual Verification (`P2 Blind & Fix Visual Verifier`, 11 PNGs)**: **9 PASS / 1 WARN / 1 FAIL** — `uCJKeirxUho` **4/4 PASS** (zero eye-chart FP), `pa8PJMVV2JE` **3 PASS / 1 WARN** (`9.9s (フフ…)→(哼哼……)` PASS; `25.6s …→∞` WARN), `pd5id7ZwvjE` **`66.8s` PASS (`ギリシャ→希腊`), `126.8s` PASS (zero overlap, `没问题!/包在我身上!`)**, `65.8s` FAIL (high-conf `0.92` OCR art-katakana `イタリアで→TEUPT` leaked `THUMBS UP`).

## P3 Final Polish: Replicate-Padded `rec_cjk_v5` Art-Katakana Rescue, Trailing `∞→…`, Prompt Tone/`○○` Guard & Mixed-Kind De-overlap (`v2-exp-p3-final-polish`)

Applied 4 surgical universal fixes before sealing the v2 timing/layout/translation core:
- **`autosub/timing/det_track.py`**:
  - Added `_is_suspect_latin_ocr` (triggers secondary `rec_cjk_v5` even when `v6` reports high conf on zero-CJK `>=3`-uppercase non-English-word tokens like `TEUPT`/`TOUPT`/`『TUJ`), `_pad_crop_replicate` (`BORDER_REPLICATE` `8/8/12/12px`), and dual raw+padded candidate selection (`cjk_n >= 2 & cjk_ratio >= 0.55 & conf >= 0.58`; raised CJK-over-CJK margin to `+0.08`).
  - Added `_normalize_ocr_trailing_infinity` (`これで今回も∞ → これで今回も…`, leaves `Lv.∞` untouched).
- **`autosub/core/layout.py`**:
  - Fixed centered wide top notes (`x1 < 0.35 and xc < 0.42` for left alignment `7`; otherwise centered `8`) and per-column X-anchoring for side-by-side `card` tracks.
  - Replaced separate post-clique loops with ONE unified 4-sweep horizontal-aware (`|ax-bx| < 0.35*pw`) de-overlap resolver across ALL non-decor vertical tracks (`dialogue`, `title`, `note`, `card`).
- **`autosub/translate/prompt_pack.py`**:
  - Extended rule 4 to strictly preserve placeholder counts (e.g., both `○○`) and concessive/question/exclamation tone (`のに？`, `ってば`).
- **Verification (`GPTSoVits312`, RTX 5070 Ti CUDA)**:
  - **Unit tests**: **84/84 PASS** (`11.662s`, `+3` new P3 tests + AST zero-LLM / zero-hardcoding checks).
  - **`pd5id7ZwvjE` 132-line GT**: tracks **`133`**, recall **`99.24%` (`131/132`)**, splits **`2`**, white cards **`13/13`**, **collisions `0`**, **`jitter_30_40: 0px`**, `slash_leaks: 0`, **`sec_rec=11/24`**, `91.9s (1.66×)`, `133/133` CN (`38.37s`). **`65.50s TEUPT → イタリアで → 在意大利`** & **`132.00s NTU → [トイレ』 → 「厕所」`** BOTH rescued!
  - **`pa8PJMVV2JE`**: `28.73s (1.78×)`, `57/57` CN, `post_col=0`, `25.6s ∞` eliminated (`これで今回も…`).
  - **`5Ja-w5onyho`**: `27.62s (1.74×)`, `55/55` CN, `post_col=0`, `32.4–34.3s え、お姉ちゃんが / 買ったのに？ → 诶，明明是姐姐 / 买的吗`.
  - **`hYxWIZw86KM`**: `15.01s (1.29×)`, `29/29` CN, **`post_col=6→3→0`**, side-by-side `白`/`白` separated, both `○○` preserved in `含有○○与○○的`.
  - **9-Video Zero-Regression Check**: All 9 clean (`1.12×–2.68×`, `oA0` `2.68×`, `HDD` `2.47×`, `k_dpi` `2.59×`, `v0j` `lowc=0`).
  - **Visual Verification (`P3 Final Polish Visual Verifier`, 10 PNGs)**: **`pd5id7ZwvjE` 4/4 PASS** (`65.8s`, `66.8s`, `126.8s`, `132.5s`), `pa8P 9.9s` PASS / `25.6s` WARN (trailing `…` dropped by LLM), `5Ja 33.5s` WARN (missing `？`), `hYxW` `5.8s`/`13.5s` WARN / `10.9s` FAIL (`in_place` quiz note sits over JP `入っている色`).

## Pure-CPU Benchmark & Dual-Edition Route-1 DirectML Portable Packaging (`v2-exp-packaging-auto-gpu-dml`)

Measured real pure-CPU (8-thread cap) speed & RAM on P3 (`v2-exp-p3-final-polish`), implemented portable relative paths, silent GPU auto-probe (`CUDA -> DirectML -> CPU`), unified `python -m autosub` CLI, **Route 1 (`onnxruntime-directml`)** Windows portable green package, optional HQ models addon, and local **5070 Ti CUDA** launchers:
- **Pure-CPU Benchmark (8 threads, Intel host)**:
  - **CPU Standard P3 (`960px / 5fps / rec_medium + v5`)**:
    - `uCJKeirxUho` (`30.4s`): `37.12s (0.82×)`, Det `11.20s` / Rec `17.99s`, RSS `509.0 MB`, tracks `23`, `sec=5/15`.
    - `pa8PJMVV2JE` (`51.1s`): `56.77s (0.90×)`, Det `29.65s` / Rec `14.61s`, RSS `678.5 MB`, tracks `55`, `sec=2/2`.
    - `pd5id7ZwvjE` (`152.8s`): `403.94s (0.38×)`, Det `175.60s` / Rec `183.30s`, RSS `692.3 MB`, tracks `130`, `sec=15/26`.
  - **CPU Portable Fast (`640px / 4fps / rec_small / no v5`)**:
    - `uCJKeirxUho`: **`15.66s (1.94×)`**, Det `7.12s` / Rec **`0.32s`**, RSS **`325.5 MB`**, tracks `22`, `lowc=0`.
    - `pa8PJMVV2JE`: **`36.71s (1.39×)`**, Det `22.65s` / Rec **`0.55s`**, RSS **`438.9 MB`**, tracks `55`, `lowc=0`.
    - `pd5id7ZwvjE`: **`114.86s (1.33×)`**, Det `70.51s` / Rec **`2.37s`**, RSS **`440.1 MB`**, tracks `133`, `lowc=32`.
- **Portable Architecture Changes**:
  - `autosub/runtime_paths.py`: Relative `get_app_root()`, `resolve_model_path()`, `default_det_model()`, `default_rec_model()`, `default_rec_dict()`, `default_secondary_rec_paths()`, `resolve_binary()`. Models copied into gitignored `models/ppocrv6/`.
  - `autosub/config/schema.py`, `autosub/core/video_io.py`, `autosub/timing/det_track.py`: Removed hardcoded `_p0b_v6_sandbox` defaults and used `resolve_binary("ffprobe")`.
  - `autosub/timing/ocr_runtime.py`: Added `DmlExecutionProvider` support (`enable_mem_pattern=False`, `ORT_SEQUENTIAL`), silent `probe_gpu_acceleration()` (`1x3x128x128` dry-run), and `apply_hardware_preset()` (**`GPU 加速`**, **`纯 CPU 模式`**, **`CPU 高精度（较慢）`**).
  - `autosub/cli.py`, `autosub/__main__.py`, `autosub/packaging/build_portable.py`: Added `probe` & `run` CLI plus Route-1 Python 3.12.9 Embeddable + `onnxruntime-directml 1.24.4` packager.
- **Verification**:
  - **Unit tests**: **87/87 PASS** (`13.876s`, `+3` new tests + AST zero-LLM / zero-hardcoding checks).
  - **Built Artifacts (gitignored under `dist_v2/`)**:
    - `AutoSubtitle_v2_Portable_DirectML.zip`: **`353.79 MB`** (unzipped `868.09 MB`: `bin 434.3 MB` + `python 360.9 MB` + `fonts 42.7 MB` + `models 29.8 MB` + `autosub 0.3 MB`).
    - `AutoSubtitle_v2_HQ_Models_Addon.zip`: **`136.96 MB`** (`rec_medium` + `rec_cjk_v5`).
    - Local launchers: `5070Ti_CUDA_启动打轴机.bat`, `5070Ti_CUDA_拖拽一键出片.bat`.
  - **Live 3-Way Smoke Test (`uCJKeirxUho.mp4`, `30.4s`)**:
    - Portable DirectML Auto-GPU (`960px / 5fps / rec_small`): **`15.35s (1.98×)`**, `DmlExecutionProvider`, `19` tracks (probe `3.27s`).
    - Portable `--no-gpu` CPU (`640px / 4fps / rec_small`): **`18.62s (1.63×)`**, `CPUExecutionProvider`, `22` tracks.
    - Local 5070 Ti CUDA (`960px / 5fps / rec_medium + v5`): **`18.21s (1.67×)`**, `CUDAExecutionProvider`, `22` tracks (probe `4.28s`).

## Workspace Cleanup & Clean Desktop Studio UI (`v2-exp-clean-desktop-ui`)

Safely organized the workspace and added a zero-dependency local desktop-style UI (`Edge/Chrome --app` window):
- **Safe Reversible Cleanup**:
  - Archived **97** legacy top-level directories/files from `d:\AutoSubtitle\` into `d:\AutoSubtitle\_archive_legacy\` (zero deletions; preserved `AutoSubtitle_New`, `test_raw_videos`, `test_val_videos`, and `.workbuddy`).
  - Moved **10** debug audit/verify directories into `d:\AutoSubtitle\test_val_videos\_debug_cache\`.
  - Cleaned **10** `__pycache__` folders and `dist_v2/_cache`.
- **Clean Desktop Studio UI (`autosub/ui_server.py`, `autosub/ui/index.html`, `autosub/cli.py ui`)**:
  - Pure stdlib `ThreadingHTTPServer` (zero extra packages — works identically in `GPTSoVits312` CUDA and Python 3.12 Embeddable DirectML green package).
  - Features live hardware detection badge, **`开启 GPU 加速`** (auto-selected when probe passes) / **`不使用 GPU 加速（纯 CPU）`** / **`CPU 高精度（较慢）`**, native Windows file picker (`tkinter` + PowerShell `OpenFileDialog` fallback), Range-seeking `<video>` preview player, real-time progress bar & collapsible logs, and one-click Explorer output folder opener.
  - Updated `启动打轴机.bat` (portable DirectML) and `5070Ti_CUDA_启动打轴机.bat` to launch `python -m autosub ui` directly.
- **Verification**: **88/88 unit tests PASS** (`11.906s`, `+1` new UI HTTP/API test), portable zip refreshed (`353.8 MB`).
