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

## Unseen Holdout Validation Set (`test_val_videos/`: `V01`–`V04`)

*(To be appended after blind validation run.)*
