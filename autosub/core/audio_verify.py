# -*- coding: utf-8 -*-
"""Optional local Whisper audio cross-validation for spoken dialogue tracks.

Non-destructive design:
- Lazy-imports `faster_whisper`, `ctranslate2`, and `pyopenjtalk` so lightweight
  installs without speech dependencies continue working unchanged.
- Never silently overwrites readable OCR text or deletes silent visual cards.
- Aligns spoken Japanese phonetically (katakana reading via `pyopenjtalk` when
  available, with a pure-Python kana fallback) to avoid false mismatch alerts on
  homophones and kanji/kana spelling variants.
- Flags suspected OCR mismatches, simultaneous prop-text overlays, and unmatched
  spoken segments, and feeds concise ASR hints to translation only when helpful.
"""
from __future__ import annotations

import difflib
import importlib.util
import os
import re
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from autosub.core.models import Track
from autosub.runtime_paths import get_app_root
from autosub.timing.ocr_runtime import preload_cuda_dlls

_MODEL_PREF_ORDER = ("large-v3", "large-v3-turbo", "medium", "small", "base", "tiny")
_SMALL_PREF_ORDER = ("small", "base", "tiny", "medium", "large-v3-turbo", "large-v3")
_HALLUCINATION_SUBSTRINGS = (
    "ご視聴ありがとうございました",
    "チャンネル登録",
    "字幕作成",
    "最後までご視聴",
    "高評価",
)
_PUNCT_RE = re.compile(
    r"(\\N|[\s\u3000、。！？!?\.,:;；：…・ー―\-—~～「」『』()（）【】\[\]<>《》\"'`^_+=*/\\|♪♡♥★☆※])+"
)
_NON_KANA_RE = re.compile(r"[^\u3040-\u30ff]+")
_SMALL_KANA_MAP = str.maketrans({
    "ァ": "ア",
    "ィ": "イ",
    "ゥ": "ウ",
    "ェ": "エ",
    "ォ": "オ",
    "ャ": "ヤ",
    "ュ": "ユ",
    "ョ": "ヨ",
    "ッ": "ツ",
    "ヮ": "ワ",
})
_CJK_OR_KANA_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")

_MODEL_CACHE_LOCK = threading.Lock()
_MODEL_CACHE: dict[tuple[str, str, str], object] = {}
_CT2_DLLS_READY = False
_PYOPENJTALK_AVAIL: bool | None = None


@dataclass
class AsrWord:
    start_ms: int
    end_ms: int
    text: str
    prob: float = 1.0


@dataclass
class AsrSegment:
    start_ms: int
    end_ms: int
    text: str
    avg_logprob: float = 0.0
    no_speech_prob: float = 0.0


@dataclass
class AudioVerifyReport:
    enabled: bool
    model: str
    device: str
    compute_type: str
    elapsed_sec: float
    total_checked: int
    matched: int
    mismatched: int
    silent: int
    missed_segments: list[dict] = field(default_factory=list)
    error: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _ensure_ct2_cuda_dlls() -> bool:
    """Register CUDA/cuBLAS DLL directories before CTranslate2 initializes on Windows."""
    global _CT2_DLLS_READY
    if os.name != "nt":
        return True
    preload_cuda_dlls()
    env_root = Path(sys.prefix)
    candidate_dirs: list[Path] = [
        env_root / "Lib" / "site-packages" / "ctranslate2",
        env_root / "Lib" / "site-packages" / "torch" / "lib",
        env_root / "Lib" / "site-packages" / "nvidia" / "cublas" / "bin",
        env_root / "Lib" / "site-packages" / "nvidia" / "cudnn" / "bin",
    ]
    found_cublas = False
    for d in candidate_dirs:
        if not d.is_dir():
            continue
        ds = str(d)
        try:
            if hasattr(os, "add_dll_directory"):
                os.add_dll_directory(ds)
        except OSError:
            pass
        cur_path = os.environ.get("PATH", "")
        if ds.lower() not in cur_path.lower():
            os.environ["PATH"] = ds + os.pathsep + cur_path
        if (d / "cublas64_12.dll").is_file() or (d / "cublas64_11.dll").is_file():
            found_cublas = True
    _CT2_DLLS_READY = found_cublas
    return found_cublas


def _find_hf_snapshot(model_dir: Path) -> Path | None:
    """Resolve the local snapshot directory containing `model.bin` inside an HF cache repo dir."""
    refs_main = model_dir / "refs" / "main"
    if refs_main.is_file():
        try:
            rev = refs_main.read_text(encoding="utf-8").strip()
        except OSError:
            rev = ""
        if rev:
            snap = model_dir / "snapshots" / rev
            if (snap / "model.bin").is_file():
                return snap
    snap_root = model_dir / "snapshots"
    if snap_root.is_dir():
        for model_bin in sorted(snap_root.glob("*/model.bin")):
            return model_bin.parent
    return None


def _hf_hub_roots() -> list[Path]:
    raw_roots: list[Path] = []
    env_hub = (os.environ.get("HUGGINGFACE_HUB_CACHE") or "").strip()
    if env_hub:
        raw_roots.append(Path(env_hub))
    env_hf = (os.environ.get("HF_HOME") or "").strip()
    if env_hf:
        raw_roots.append(Path(env_hf) / "hub")
    raw_roots.append(Path.home() / ".cache" / "huggingface" / "hub")
    seen: set[str] = set()
    out: list[Path] = []
    for r in raw_roots:
        key = str(r).lower()
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def _discover_cached_whisper_models_map() -> dict[str, Path]:
    """Return `{model_name: local_snapshot_dir}` scanning app dir, HF env vars, and default user cache.

    Excludes secondary `anime-whisper` models (2-layer decoder; unsafe for primary `word_timestamps=True`).
    """
    found: dict[str, Path] = {}
    local_root = get_app_root() / "models" / "whisper"
    if local_root.is_dir():
        try:
            children = sorted(local_root.iterdir())
        except OSError:
            children = []
        for child in children:
            if "anime-whisper" in child.name.lower():
                continue
            if child.is_dir() and (child / "model.bin").is_file():
                found.setdefault(child.name, child)

    for hf_hub in _hf_hub_roots():
        if not hf_hub.is_dir():
            continue
        try:
            children = sorted(hf_hub.iterdir())
        except OSError:
            continue
        for child in children:
            if "anime-whisper" in child.name.lower():
                continue
            if not child.is_dir() or not child.name.startswith("models--Systran--faster-whisper-"):
                continue
            name = child.name.removeprefix("models--Systran--faster-whisper-")
            if not name or name in found:
                continue
            snap = _find_hf_snapshot(child)
            if snap is not None:
                found[name] = snap
    return found


def _resolve_local_whisper_model_dir(model_name: str) -> Path | None:
    """Return the exact local snapshot directory for `model_name`, or None if not cached locally."""
    if not model_name:
        return None
    return _discover_cached_whisper_models_map().get(model_name)


def _discover_cached_whisper_models() -> list[str]:
    """Return locally cached faster-whisper model names ordered by accuracy preference."""
    found = set(_discover_cached_whisper_models_map().keys())
    ordered = [m for m in _MODEL_PREF_ORDER if m in found]
    ordered.extend(sorted(found - set(ordered)))
    return ordered


def _has_pyopenjtalk() -> bool:
    global _PYOPENJTALK_AVAIL
    if _PYOPENJTALK_AVAIL is None:
        _PYOPENJTALK_AVAIL = importlib.util.find_spec("pyopenjtalk") is not None
    return bool(_PYOPENJTALK_AVAIL)


def probe_whisper_status() -> dict:
    """Safely report optional faster-whisper availability, CUDA readiness, and cached models."""
    available = importlib.util.find_spec("faster_whisper") is not None
    cached = _discover_cached_whisper_models()
    cuda_ok = False
    device = "cpu"
    compute_type = "int8"
    if available:
        try:
            _ensure_ct2_cuda_dlls()
            import ctranslate2

            cuda_ok = int(ctranslate2.get_cuda_device_count()) > 0
            if cuda_ok and os.name == "nt":
                cuda_ok = _CT2_DLLS_READY
        except Exception:
            cuda_ok = False
        if cuda_ok:
            device = "cuda"
            compute_type = "float16"

    if cuda_ok:
        default_model = next((m for m in _MODEL_PREF_ORDER if m in cached), "large-v3")
    else:
        default_model = next((m for m in _SMALL_PREF_ORDER if m in cached), "small")

    return {
        "available": available,
        "device": device,
        "compute_type": compute_type,
        "cuda_available": cuda_ok,
        "cached_models": cached,
        "default_model": default_model,
        "pyopenjtalk": _has_pyopenjtalk(),
        "anime_whisper_available": _discover_anime_whisper_dir() is not None,
    }


def _strip_punct(text: str) -> str:
    return _PUNCT_RE.sub("", text or "").strip()


def _hira_to_kata(text: str) -> str:
    out_chars: list[str] = []
    for ch in text:
        code = ord(ch)
        if 0x3041 <= code <= 0x3096:
            out_chars.append(chr(code + 0x60))
        else:
            out_chars.append(ch)
    return "".join(out_chars)


def _to_phonetic_kana(text: str) -> str:
    clean = _strip_punct(text)
    if not clean:
        return ""
    g2p_in = (text or "").replace("\\N", " ").strip()
    kana = ""
    if _has_pyopenjtalk():
        try:
            import pyopenjtalk

            # Keep punctuation separators (e.g. "1,2,1,2") so G2P reads individual digits
            # ("イチ，ニ，イチ，ニ") instead of collapsing them into "1212" ("センニヒヤクジユニ").
            kana = pyopenjtalk.g2p(g2p_in, kana=True) or ""
        except Exception:
            kana = ""
    if not kana:
        kana = clean
    kana = _hira_to_kata(kana)
    kana = _NON_KANA_RE.sub("", kana)
    kana = kana.replace("ー", "").translate(_SMALL_KANA_MAP)
    # Normalize common Japanese long-vowel spelling pairs (e.g. イコウ vs イコ, オウ vs オ)
    kana = re.sub(r"([オコソトノホモヨロ])ウ", r"\1", kana)
    kana = re.sub(r"([エケセテネヘメレ])イ", r"\1", kana)
    return kana


def _partial_ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if short == long_:
        return 1.0
    if len(short) == 1:
        # Guard 1-character tokens against spurious substring hits in long ASR windows.
        if len(long_) <= 3 and short in long_:
            return 0.85
        return 0.35 if short in long_ else 0.0
    n = len(short)
    m = len(long_)
    best = difflib.SequenceMatcher(None, short, long_).ratio()
    if m > n:
        if short in long_:
            return 1.0
        for i in range(0, m - n + 1):
            r = difflib.SequenceMatcher(None, short, long_[i : i + n]).ratio()
            if r > best:
                best = r
                if best >= 0.99:
                    break
        # Allow ±1 length slack for small kana / omitted particles
        if best < 0.90 and n >= 3:
            win = n + 1
            for i in range(0, max(1, m - win + 1)):
                r = difflib.SequenceMatcher(None, short, long_[i : i + win]).ratio()
                if r > best:
                    best = r
    return best


def phonetic_similarity(ocr_jp: str, asr_window: str) -> float:
    """Compute substring-aware phonetic similarity in [0.0, 1.0] for Japanese text."""
    raw_ocr = _strip_punct(ocr_jp)
    raw_asr = _strip_punct(asr_window)
    if not raw_ocr or not raw_asr:
        return 0.0
    raw_sim = _partial_ratio(raw_ocr, raw_asr)
    kana_ocr = _to_phonetic_kana(ocr_jp)
    kana_asr = _to_phonetic_kana(asr_window)
    kana_sim = _partial_ratio(kana_ocr, kana_asr) if (kana_ocr and kana_asr) else 0.0
    return max(raw_sim, kana_sim)


def _format_ts(ms: int) -> str:
    total_cs = int(round(max(0, ms) / 10.0))
    m = total_cs // 6000
    s_cs = total_cs % 6000
    return f"{m:02d}:{s_cs // 100:02d}.{s_cs % 100:02d}"


def _overlaps_skip(start_ms: int, end_ms: int, skip_intervals_ms: list[tuple[int, int]] | None) -> bool:
    if not skip_intervals_ms:
        return False
    for sk_s, sk_e in skip_intervals_ms:
        if min(end_ms, sk_e) - max(start_ms, sk_s) > 100:
            return True
    return False


def _union_overlap_ms(start_ms: int, end_ms: int, intervals: list[tuple[int, int]]) -> int:
    """Return total milliseconds inside [start_ms, end_ms] covered by the union of intervals."""
    spans: list[tuple[int, int]] = []
    for a, b in intervals:
        s = max(start_ms, int(a))
        e = min(end_ms, int(b))
        if e > s:
            spans.append((s, e))
    if not spans:
        return 0
    spans.sort()
    cur_s, cur_e = spans[0]
    total = 0
    for s, e in spans[1:]:
        if s <= cur_e:
            if e > cur_e:
                cur_e = e
        else:
            total += cur_e - cur_s
            cur_s, cur_e = s, e
    total += cur_e - cur_s
    return total


def align_asr_to_tracks(
    tracks: list[Track],
    words: list[AsrWord],
    segments: list[AsrSegment],
    skip_intervals_ms: list[tuple[int, int]] | None = None,
    duration_ms: int | None = None,
) -> tuple[list[Track], dict]:
    """Align Whisper word/segment timestamps to OCR tracks without modifying `jp_text`."""
    active_tracks = [t for t in tracks if t.kind in ("dialogue", "card", "title", "note", "transition")]

    for tr in active_tracks:
        s_ms, e_ms = int(tr.start_ms), int(tr.end_ms)
        dur = max(1, e_ms - s_ms)
        covered = sum(
            max(0, min(e_ms, w.end_ms) - max(s_ms, w.start_ms))
            for w in words
            if w.prob >= 0.20 and w.end_ms > s_ms and w.start_ms < e_ms
        )
        speech_ratio = min(1.0, covered / float(dur))

        tight_words = [
            w for w in words
            if w.prob >= 0.15 and (s_ms - 90) <= (0.5 * (w.start_ms + w.end_ms)) <= (e_ms + 90)
        ]
        if not tight_words:
            tight_words = [
                w for w in words
                if w.prob >= 0.15 and w.end_ms >= s_ms - 160 and w.start_ms <= e_ms + 160
            ]
        asr_text = "".join(w.text for w in tight_words).strip()
        win_words = [
            w for w in words
            if w.prob >= 0.15 and w.end_ms >= s_ms - 180 and w.start_ms <= e_ms + 180
        ]
        asr_window = "".join(w.text for w in win_words).strip()
        clean_jp = _strip_punct(tr.jp_text)

        sim = 0.0
        if not clean_jp:
            # Pure punctuation lines (e.g. '…', '！？') never mismatch due to neighbor speech bleed.
            status = "silent"
            asr_text = ""
        elif speech_ratio < 0.10 and not _strip_punct(asr_text):
            status = "silent"
        else:
            sim = max(
                phonetic_similarity(tr.jp_text, asr_window),
                phonetic_similarity(tr.jp_text, asr_text),
            )
            match_thresh = 0.50 if len(clean_jp) <= 2 else 0.60
            if sim >= match_thresh:
                status = "match"
            elif tr.kind in ("title", "card", "note", "transition") and speech_ratio < 0.35:
                status = "silent"
            elif len(_strip_punct(asr_text)) >= 2 and speech_ratio >= 0.18:
                status = "mismatch"
            else:
                status = "silent"

        tr.asr_text = asr_text
        tr.asr_status = status  # type: ignore[assignment]
        tr.asr_sim = round(sim, 3)
        tr.speech_ratio = round(speech_ratio, 3)

    # Post-alignment refinement pass (Rules A/B/C).
    matched_dialogues = [t for t in active_tracks if t.kind == "dialogue" and t.asr_status == "match"]

    for tr in active_tracks:
        if tr.asr_status != "mismatch":
            continue
        dur = max(1, int(tr.end_ms) - int(tr.start_ms))
        peer_intervals = [(o.start_ms, o.end_ms) for o in matched_dialogues if o is not tr]

        # Rule A: Unspoken visual card/title/note overlapping matched dialogue (>=25% and >=250ms).
        if tr.kind in ("card", "title", "note", "transition"):
            cov = _union_overlap_ms(tr.start_ms, tr.end_ms, peer_intervals)
            if cov >= max(250, int(dur * 0.25)):
                tr.asr_status = "silent"
                tr.asr_text = ""
                tr.asr_sim = 0.0
            continue

        # Rule B: Short high-conf Japanese kana interjection bleeding words from an adjacent matched track.
        clean_jp = _strip_punct(tr.jp_text)
        asr_clean = _strip_punct(tr.asr_text)
        if (
            tr.kind == "dialogue"
            and 1 <= len(clean_jp) <= 3
            and _CJK_OR_KANA_RE.search(clean_jp)
            and tr.ocr_conf >= 0.75
            and dur <= 750
            and asr_clean
        ):
            is_adjacent_bleed = False
            for other in matched_dialogues:
                if other is tr:
                    continue
                ov = max(0, min(tr.end_ms, other.end_ms) - max(tr.start_ms, other.start_ms))
                if ov >= dur * 0.50:
                    continue
                if (-180 <= (other.start_ms - tr.end_ms) <= 280) or (-180 <= (tr.start_ms - other.end_ms) <= 280):
                    bleed_sim = max(
                        phonetic_similarity(tr.asr_text, other.jp_text),
                        phonetic_similarity(tr.asr_text, other.asr_text),
                    )
                    if bleed_sim >= 0.60:
                        is_adjacent_bleed = True
                        break
            if is_adjacent_bleed:
                tr.asr_status = "silent"
                tr.asr_text = ""
                tr.asr_sim = 0.0
                continue

        # Rule C: Non-destructive prop-text tag using UNION coverage of all matched dialogue peers.
        if tr.kind == "dialogue" and tr.asr_sim < 0.40 and len(clean_jp) <= 4:
            cov = _union_overlap_ms(tr.start_ms, tr.end_ms, peer_intervals)
            if cov >= dur * 0.50 and "[语音疑似画面道具字]" not in (tr.note or ""):
                tr.note = (tr.note + " | " if tr.note else "") + "[语音疑似画面道具字]"

    matched = sum(1 for t in active_tracks if t.asr_status == "match")
    mismatched = sum(1 for t in active_tracks if t.asr_status == "mismatch")
    silent = sum(1 for t in active_tracks if t.asr_status == "silent")

    # Detect clear spoken segments NOT covered by the union of spoken/matched tracks
    # (silent visual cards/notes/titles must never suppress real missed speech!).
    spoken_cover_intervals = [
        (t.start_ms, t.end_ms)
        for t in active_tracks
        if t.kind in ("dialogue", "transition") or t.asr_status == "match"
    ]
    _promo_hallucinations = tuple(h for h in _HALLUCINATION_SUBSTRINGS if h != "字幕作成")
    missed_segments: list[dict] = []
    for seg in segments:
        txt = (seg.text or "").strip()
        if not txt or seg.no_speech_prob >= 0.50 or seg.avg_logprob <= -0.80:
            continue
        seg_dur = max(1, seg.end_ms - seg.start_ms)
        if seg_dur < 350:
            continue
        if _overlaps_skip(seg.start_ms, seg.end_ms, skip_intervals_ms):
            continue
        if "字幕作成" in txt:
            continue
        if any(h in txt for h in _promo_hallucinations):
            in_outro = bool(duration_ms and duration_ms > 0 and seg.start_ms >= int(duration_ms * 0.85))
            if seg.no_speech_prob >= 0.25 or seg.avg_logprob < -0.55 or in_outro:
                continue
        cjk_len = len(_CJK_OR_KANA_RE.findall(_strip_punct(txt)))
        if cjk_len < 3:
            continue
        cov_ms = _union_overlap_ms(seg.start_ms, seg.end_ms, spoken_cover_intervals)
        if seg_dur >= 2500:
            is_covered = (cov_ms / float(seg_dur)) >= 0.40
        else:
            is_covered = (cov_ms >= 450) or (cov_ms / float(seg_dur) >= 0.40)
        if not is_covered:
            missed_segments.append({
                "start_ms": int(seg.start_ms),
                "end_ms": int(seg.end_ms),
                "text": txt,
                "avg_logprob": round(float(seg.avg_logprob), 3),
            })

    stats = {
        "total_checked": len(active_tracks),
        "matched": matched,
        "mismatched": mismatched,
        "silent": silent,
        "missed_segments": missed_segments,
    }
    return tracks, stats


def _get_whisper_model(
    model_size: str,
    device: str,
    compute_type: str,
    local_files_only: bool,
    use_cache: bool = True,
) -> object:
    if not use_cache:
        from faster_whisper import WhisperModel

        return WhisperModel(
            model_size,
            device=device,
            compute_type=compute_type,
            local_files_only=local_files_only,
        )
    key = (model_size, device, compute_type)
    with _MODEL_CACHE_LOCK:
        cached = _MODEL_CACHE.get(key)
        if cached is not None:
            return cached
        from faster_whisper import WhisperModel

        model = WhisperModel(
            model_size,
            device=device,
            compute_type=compute_type,
            local_files_only=local_files_only,
        )
        _MODEL_CACHE[key] = model
        return model


def _discover_anime_whisper_dir() -> Path | None:
    """Locate an optional local CTranslate2 `anime-whisper` model directory (never downloads)."""
    local_root = get_app_root() / "models" / "whisper"
    if local_root.is_dir():
        try:
            children = sorted(local_root.iterdir())
        except OSError:
            children = []
        for child in children:
            if child.is_dir() and "anime-whisper" in child.name.lower() and (child / "model.bin").is_file():
                return child
    for hf_hub in _hf_hub_roots():
        if not hf_hub.is_dir():
            continue
        try:
            children = sorted(hf_hub.iterdir())
        except OSError:
            continue
        for child in children:
            if not child.is_dir() or "anime-whisper" not in child.name.lower() or not child.name.startswith("models--"):
                continue
            snap = _find_hf_snapshot(child)
            if snap is not None:
                return snap
    return None


def _video_has_audio_stream(video_path: Path) -> bool:
    """Return True if `video_path` contains at least one audio stream (safe fallback True)."""
    try:
        import av

        with av.open(str(video_path)) as container:
            return len(container.streams.audio) > 0
    except Exception:
        return True


def _recheck_mismatches_with_anime_whisper(
    video_path: Path,
    tracks: list[Track],
    device: str,
    compute_type: str,
    anime_dir: Path | None = None,
    max_items: int = 30,
    language: str = "ja",
) -> int:
    """Single-utterance re-check on non-prop `mismatch` lines using optional local `anime-whisper`.

    Uses `word_timestamps=False`, no `initial_prompt`, and `use_cache=False` so it never
    hits 32-layer `alignment_heads` crashes or permanently pins a second model in VRAM.
    """
    if (language or "").lower() != "ja":
        return 0
    candidates = [
        tr for tr in tracks
        if tr.kind == "dialogue"
        and tr.asr_status == "mismatch"
        and "[语音疑似画面道具字]" not in (tr.note or "")
        and len(_strip_punct(tr.jp_text)) >= 2
    ][:max_items]
    if not candidates:
        return 0
    aw_dir = anime_dir if anime_dir is not None else _discover_anime_whisper_dir()
    if aw_dir is None:
        return 0

    rescued = 0
    try:
        from faster_whisper.audio import decode_audio

        cur_device = device
        try:
            aw_model = _get_whisper_model(
                str(aw_dir), cur_device, compute_type, local_files_only=True, use_cache=False,
            )
        except Exception:
            if cur_device == "cuda":
                cur_device = "cpu"
                aw_model = _get_whisper_model(
                    str(aw_dir), "cpu", "int8", local_files_only=True, use_cache=False,
                )
            else:
                return 0
        wav = decode_audio(str(video_path), sampling_rate=16000)
        total_samples = len(wav)
        fell_back_cpu = cur_device == "cpu"
        for tr in candidates:
            s_i = max(0, int((int(tr.start_ms) - 120) * 16))
            e_i = min(total_samples, int((int(tr.end_ms) + 120) * 16))
            if e_i - s_i < 3200:
                continue
            chunk = wav[s_i:e_i]
            try:
                segs, _ = aw_model.transcribe(  # type: ignore[attr-defined]
                    chunk,
                    language="ja",
                    beam_size=5,
                    vad_filter=False,
                    word_timestamps=False,
                    condition_on_previous_text=False,
                )
                aw_text = "".join(str(getattr(sg, "text", "") or "") for sg in segs).strip()
            except Exception:
                if not fell_back_cpu:
                    fell_back_cpu = True
                    aw_model = _get_whisper_model(
                        str(aw_dir), "cpu", "int8", local_files_only=True, use_cache=False,
                    )
                    segs, _ = aw_model.transcribe(  # type: ignore[attr-defined]
                        chunk,
                        language="ja",
                        beam_size=5,
                        vad_filter=False,
                        word_timestamps=False,
                        condition_on_previous_text=False,
                    )
                    aw_text = "".join(str(getattr(sg, "text", "") or "") for sg in segs).strip()
                else:
                    continue
            if not _strip_punct(aw_text):
                continue
            aw_sim = phonetic_similarity(tr.jp_text, aw_text)
            clean_jp = _strip_punct(tr.jp_text)
            match_thresh = 0.50 if len(clean_jp) <= 2 else 0.60
            if aw_sim >= match_thresh and aw_sim >= float(tr.asr_sim or 0.0) + 0.12:
                tr.asr_status = "match"
                tr.asr_text = aw_text
                tr.asr_sim = round(aw_sim, 3)
                rescued += 1
        return rescued
    except Exception:
        return rescued


def _should_keep_asr_segment(no_sp: float, avg_lp: float) -> bool:
    """Reject genuine silence/hallucinations while keeping high-confidence BGM-backed speech."""
    if avg_lp < -1.15:
        return False
    if no_sp >= 0.88 and avg_lp < -0.50:
        return False
    if no_sp >= 0.72 and avg_lp < -0.75:
        return False
    return True


def verify_tracks_with_whisper(
    video_path: str | Path,
    tracks: list[Track],
    model_size: str = "auto",
    device: str = "auto",
    language: str = "ja",
    skip_intervals_ms: list[tuple[int, int]] | None = None,
    on_progress: Callable[[float, str], None] | None = None,
) -> tuple[list[Track], AudioVerifyReport]:
    """Run local faster-whisper over `video_path` and annotate OCR tracks with ASR checks."""
    t0 = time.perf_counter()
    status = probe_whisper_status()
    if not status["available"]:
        return tracks, AudioVerifyReport(
            enabled=False, model="", device="", compute_type="",
            elapsed_sec=0.0, total_checked=0, matched=0, mismatched=0, silent=0,
            error="未安装 faster-whisper，已跳过语音校验。",
        )
    if not _video_has_audio_stream(Path(video_path)):
        return tracks, AudioVerifyReport(
            enabled=False, model="", device="", compute_type="",
            elapsed_sec=round(time.perf_counter() - t0, 2),
            total_checked=0, matched=0, mismatched=0, silent=0,
            error="视频不含音轨，已跳过语音校验。",
        )

    use_device = status["device"] if device == "auto" else device
    if use_device == "cuda" and not status["cuda_available"]:
        use_device = "cpu"
    compute_type = "float16" if use_device == "cuda" else "int8"

    chosen_model = status["default_model"] if (not model_size or model_size == "auto") else model_size
    local_dir = _resolve_local_whisper_model_dir(chosen_model)
    model_ref = str(local_dir) if local_dir is not None else chosen_model
    local_only = local_dir is not None

    if on_progress:
        on_progress(0.1, f"加载 Whisper ({chosen_model}/{use_device})…")

    try:
        model = _get_whisper_model(model_ref, use_device, compute_type, local_files_only=local_only)
    except Exception as exc:
        if use_device == "cuda":
            use_device = "cpu"
            compute_type = "int8"
            try:
                model = _get_whisper_model(model_ref, use_device, compute_type, local_files_only=local_only)
            except Exception as exc2:
                return tracks, AudioVerifyReport(
                    enabled=False, model=chosen_model, device=use_device, compute_type=compute_type,
                    elapsed_sec=round(time.perf_counter() - t0, 2),
                    total_checked=0, matched=0, mismatched=0, silent=0,
                    error=f"Whisper 模型加载失败：{exc2}",
                )
        else:
            return tracks, AudioVerifyReport(
                enabled=False, model=chosen_model, device=use_device, compute_type=compute_type,
                elapsed_sec=round(time.perf_counter() - t0, 2),
                total_checked=0, matched=0, mismatched=0, silent=0,
                error=f"Whisper 模型加载失败：{exc}",
            )

    if on_progress:
        on_progress(0.35, f"Whisper 正在听写有声台词 ({chosen_model})…")

    try:
        raw_segs, _info = model.transcribe(  # type: ignore[attr-defined]
            str(video_path),
            language=language,
            beam_size=5,
            vad_filter=False,
            word_timestamps=True,
            condition_on_previous_text=False,
            no_speech_threshold=0.60,
            compression_ratio_threshold=2.4,
            log_prob_threshold=-1.0,
        )
        words: list[AsrWord] = []
        segments: list[AsrSegment] = []
        for s in raw_segs:
            no_sp = float(getattr(s, "no_speech_prob", 0.0) or 0.0)
            avg_lp = float(getattr(s, "avg_logprob", 0.0) or 0.0)
            if not _should_keep_asr_segment(no_sp, avg_lp):
                continue
            segments.append(AsrSegment(
                start_ms=int(round(float(s.start) * 1000.0)),
                end_ms=int(round(float(s.end) * 1000.0)),
                text=str(s.text or "").strip(),
                avg_logprob=avg_lp,
                no_speech_prob=no_sp,
            ))
            s_words = getattr(s, "words", None)
            if s_words:
                for w in s_words:
                    words.append(AsrWord(
                        start_ms=int(round(float(w.start) * 1000.0)),
                        end_ms=int(round(float(w.end) * 1000.0)),
                        text=str(w.word or ""),
                        prob=float(getattr(w, "probability", 1.0) or 0.0),
                    ))
            elif (s.text or "").strip():
                words.append(AsrWord(
                    start_ms=int(round(float(s.start) * 1000.0)),
                    end_ms=int(round(float(s.end) * 1000.0)),
                    text=str(s.text or ""),
                    prob=0.5,
                ))
    except Exception as exc:
        return tracks, AudioVerifyReport(
            enabled=False, model=chosen_model, device=use_device, compute_type=compute_type,
            elapsed_sec=round(time.perf_counter() - t0, 2),
            total_checked=0, matched=0, mismatched=0, silent=0,
            error=f"Whisper 转写失败：{exc}",
        )

    if on_progress:
        on_progress(0.85, "正在做日文读音对齐与漏轴检测…")

    est_dur_ms = max([t.end_ms for t in tracks] + [s.end_ms for s in segments] + [0])
    tracks, stats = align_asr_to_tracks(
        tracks,
        words,
        segments,
        skip_intervals_ms=skip_intervals_ms,
        duration_ms=est_dur_ms or None,
    )
    _recheck_mismatches_with_anime_whisper(
        Path(video_path), tracks, device=use_device, compute_type=compute_type, language=language,
    )
    # Always recompute counts from tracks so partial recheck updates can never desync report totals.
    active_checked = [t for t in tracks if t.kind in ("dialogue", "card", "title", "note", "transition")]
    stats["matched"] = sum(1 for t in active_checked if t.asr_status == "match")
    stats["mismatched"] = sum(1 for t in active_checked if t.asr_status == "mismatch")
    stats["silent"] = sum(1 for t in active_checked if t.asr_status == "silent")
    elapsed = round(time.perf_counter() - t0, 2)
    report = AudioVerifyReport(
        enabled=True,
        model=chosen_model,
        device=use_device,
        compute_type=compute_type,
        elapsed_sec=elapsed,
        total_checked=stats["total_checked"],
        matched=stats["matched"],
        mismatched=stats["mismatched"],
        silent=stats["silent"],
        missed_segments=stats["missed_segments"],
    )
    if on_progress:
        on_progress(1.0, f"语音校验完成（匹配 {report.matched} / 分歧 {report.mismatched}）")
    return tracks, report


def write_audio_verify_report(
    tracks: list[Track],
    report: AudioVerifyReport,
    out_path: str | Path,
) -> Path:
    """Write a readable UTF-8 review report listing mismatches, missed speech, and silent cards."""
    lines = [
        f"# Whisper 语音校验报告",
        f"状态：{'已启用' if report.enabled else '未启用'} | 模型：{report.model or '-'} ({report.device or '-'}/{report.compute_type or '-'}) | 耗时：{report.elapsed_sec:.2f}s",
        f"汇总：共核对 {report.total_checked} 条 | 匹配 {report.matched} | 分歧 {report.mismatched} | 无声/纯画面 {report.silent} | 疑似漏轴 {len(report.missed_segments)}",
    ]
    if report.error:
        lines.append(f"异常：{report.error}")

    mismatches = [t for t in tracks if t.kind != "decor" and t.asr_status == "mismatch"]
    lines.append("")
    lines.append(f"## [疑似错字/分歧台词] ({len(mismatches)})")
    if not mismatches:
        lines.append("（无）")
    else:
        for t in mismatches:
            hint = f"  {t.note}" if t.note else ""
            lines.append(
                f"[{_format_ts(t.start_ms)}->{_format_ts(t.end_ms)}] "
                f"({t.kind} | conf={t.ocr_conf:.2f} sim={t.asr_sim:.2f} sp={t.speech_ratio:.2f}) "
                f"OCR={t.jp_text!r} | ASR={t.asr_text!r}{hint}"
            )

    lines.append("")
    lines.append(f"## [疑似漏轴有声片段] ({len(report.missed_segments)})")
    if not report.missed_segments:
        lines.append("（无）")
    else:
        for m in report.missed_segments:
            lines.append(
                f"[{_format_ts(m['start_ms'])}->{_format_ts(m['end_ms'])}] "
                f"(logprob={m['avg_logprob']:.2f}) ASR={m['text']!r}"
            )

    silents = [t for t in tracks if t.kind != "decor" and t.asr_status == "silent"]
    lines.append("")
    lines.append(f"## [无声/纯画面字幕] ({len(silents)})")
    if not silents:
        lines.append("（无）")
    else:
        for t in silents:
            lines.append(
                f"[{_format_ts(t.start_ms)}->{_format_ts(t.end_ms)}] "
                f"({t.kind} | conf={t.ocr_conf:.2f} sp={t.speech_ratio:.2f}) OCR={t.jp_text!r}"
            )

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out
