# -*- coding: utf-8 -*-
"""Two-stage multimodal triage & guarded vision rescue (T1-T4) via free-tier Gemini.

Design principles:
- Local engines (PP-OCRv6, Whisper, ffmpeg color pooling) handle ~97% of frames at zero LLM cost.
- Only 1%-3% suspect frames (hard-capped at `max_frames=16`, `batch_size=8`) are sent as compact
  context crops (<=768px JPEG) to the verified zero-cost Gemini allowlist chain.
- Color reassignment is strictly "multiple-choice, never guess hex": models can only pick from
  locally extracted high-confidence palette clusters.
- Deterministic guardrails prevent false deletion of Whisper-matched lines, convert duplicate
  concurrent fixes into `drop`, sanitize stray hiragana `っ`, and silently degrade on 429/timeout.
"""
from __future__ import annotations

import base64
import json
import logging
import re
import subprocess
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Literal

import httpx

from autosub.config.schema import ProjectConfig
from autosub.core.audio_verify import AudioVerifyReport, phonetic_similarity
from autosub.core.color import hex_to_rgb
from autosub.core.layout import _is_substantial_multiline_jp
from autosub.core.models import Track, VideoMeta
from autosub.runtime_paths import resolve_binary
from autosub.translate.api_translator import (
    GEMINI_API_BASE,
    _HIRA_RE,
    _META_NOTE_RE,
    _has_trailing_garbage_latin,
    _norm_cmp,
    _polish_cn_text,
    discover_gemini_models,
    load_dotenv_keys,
    resolve_free_gemini_chain,
)

_logger = logging.getLogger(__name__)
_CJK_KANA_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
_UNMATCHED_QUOTE_NUM_RE = re.compile(r"^[\"'`“”‘’]\s*\d{2,}")
_LOWER_PREFIX_CJK_RE = re.compile(r"^[a-z]{2,6}[\u3040-\u9fff]")
_PURE_LOWER_LINE_RE = re.compile(r"^[a-z]{1,6}$")
_NUM_UNIT_RE = re.compile(r"^[\d,\.\s\-\+:：/%％円秒分時回枚個本歳年月日~〜!！?？]+$")
_SAFE_SHORT_ASCII = frozenset({
    "OK", "NG", "VS", "TV", "CM", "BGM", "SNS", "FPS", "END", "NEW", "OLD", "YES", "NO", "OFF",
    "GO", "HP", "MP", "AI", "PC", "CD", "STOP", "START", "FREE", "NEXT", "OPEN", "CLOSE", "GOOD",
    "BAD", "LOVE", "FLAG", "GAME", "OVER", "TIME", "PLAY", "TEST", "QUIZ", "GOAL", "RANK",
    "STAGE", "CLEAR", "BONUS", "LEVEL", "SCORE", "INFO", "HELP", "LIVE", "HIGH", "LOW", "MAX",
    "MIN", "TOP", "PRO", "VIP", "MVP", "DNA", "NPC", "WIN", "LOSE",
})
_STRAY_SOKUON_RE = re.compile(r"っ(?=[!！?？…~～\s]|$)")
_LEADING_SHI_BLEED_RE = re.compile(
    r"^死(?:でも|けど|だって|だから|ちょっと|まだ|もう|これ|それ|あれ|なん|どう|いや|えっ|あっ|おい|ねぇ|ねえ|ほら|やっ|まじ|マジ|本当|俺|私|僕|モブ|フラグ)"
)

CropMode = Literal["bottom_band", "bbox_pad", "full_frame"]


@dataclass
class SuspectItem:
    kind: Literal["track", "missed"]
    item_id: str
    track_id: str
    seg_idx: int
    priority: int  # 0=P0, 1=P1, 2=P2
    reasons: list[str]
    timestamp_ms: int
    crop_mode: CropMode


@dataclass
class VisionRescueReport:
    enabled: bool
    model: str = ""
    frames_sent: int = 0
    batches: int = 0
    elapsed_sec: float = 0.0
    tracks_fixed: int = 0
    tracks_dropped: int = 0
    missed_rescued: int = 0
    missed_dismissed: int = 0
    colors_reassigned: int = 0
    details: list[dict] = field(default_factory=list)
    error: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _approx_color_name(hex_rgb: str) -> str:
    try:
        r, g, b = hex_to_rgb(hex_rgb)
    except Exception:
        return "未知"
    mx, mn = max(r, g, b), min(r, g, b)
    if mx - mn < 26:
        if mx >= 210:
            return "白色"
        if mx <= 60:
            return "黑色"
        return "灰色"
    d = float(mx - mn)
    if mx == r:
        h = (60.0 * ((g - b) / d)) % 360.0
    elif mx == g:
        h = 60.0 * ((b - r) / d) + 120.0
    else:
        h = 60.0 * ((r - g) / d) + 240.0
    if h < 18 or h >= 342:
        return "红色"
    if h < 42:
        return "橙色"
    if h < 68:
        return "黄色"
    if h < 160:
        return "绿色"
    if h < 205:
        return "浅蓝/青色"
    if h < 255:
        return "蓝色"
    if h < 295:
        return "紫色"
    return "粉色"


def _sanitize_stray_sokuon(cn_text: str) -> str:
    """Remove trailing/pre-punctuation Japanese sokuon `っ` ONLY if it clears all hiragana."""
    if not cn_text or "っ" not in cn_text:
        return cn_text
    cleaned = _STRAY_SOKUON_RE.sub("", cn_text)
    if cleaned and not _HIRA_RE.search(cleaned):
        return cleaned
    return cn_text


def _strip_single_word_ascii(s: str) -> str:
    return re.sub(r"[^A-Za-z]+", "", s or "").upper()


def _overlap_ms(a: Track, b: Track) -> int:
    return max(0, min(int(a.end_ms), int(b.end_ms)) - max(int(a.start_ms), int(b.start_ms)))


def _build_palette_clusters(tracks: list[Track], cfg: ProjectConfig) -> dict[str, dict]:
    """Collect locally extracted high-confidence clusters (count >= 3) + uncolored white."""
    counts: Counter[str] = Counter()
    samples: dict[str, list[Track]] = {}
    for t in tracks:
        if t.kind != "dialogue" or not t.speaker_style or t.color_mode == "uncolored":
            continue
        counts[t.speaker_style] += 1
        samples.setdefault(t.speaker_style, []).append(t)

    clusters: dict[str, dict] = {}
    for style_name, cnt in counts.most_common():
        if cnt < 3:
            continue
        members = samples[style_name]
        rep_hex = Counter(m.color_hex.upper() for m in members if m.color_hex).most_common(1)[0][0]
        out_cands = [m.outline_hex.upper() for m in members if m.outline_hex]
        rep_out = Counter(out_cands).most_common(1)[0][0] if out_cands else ""
        rep_mode = Counter(m.color_mode for m in members).most_common(1)[0][0]
        clusters[style_name] = {
            "speaker_style": style_name,
            "color_hex": rep_hex,
            "outline_hex": rep_out,
            "color_mode": rep_mode,
            "color_name": _approx_color_name(rep_hex),
            "count": cnt,
        }
    clusters.setdefault(
        "原文同色#正文#1",
        {
            "speaker_style": "原文同色#正文#1",
            "color_hex": "#FFFFFF",
            "outline_hex": "",
            "color_mode": "uncolored",
            "color_name": "白色/无彩色",
            "count": sum(1 for t in tracks if t.kind == "dialogue" and t.color_mode == "uncolored"),
        },
    )
    return clusters


def select_suspect_candidates(
    tracks: list[Track],
    meta: VideoMeta,
    cfg: ProjectConfig,
    *,
    suspect_ids: set[str] | list[str] | None = None,
    gate_defect_ids: set[str] | list[str] | None = None,
    missed_segments: list[dict] | None = None,
    max_frames: int = 16,
) -> list[SuspectItem]:
    """Deterministically triage T1-T4 suspect tracks and mid-video missed segments."""
    if max_frames <= 0:
        return []
    active = [t for t in tracks if t.kind in ("dialogue", "title", "card", "note", "transition")]
    dlgs = [t for t in active if t.kind == "dialogue"]
    s_ids = set(suspect_ids or ())
    g_ids = set(gate_defect_ids or ())

    hs_1l = sorted(
        (t.bbox[3] - t.bbox[1])
        for t in dlgs
        if not _is_substantial_multiline_jp(t.jp_text)
    )
    h_med = hs_1l[len(hs_1l) // 2] if hs_1l else (0.08 if cfg.is_vertical else 0.11)
    inflated_thresh = max(0.14 if cfg.is_vertical else 0.205, h_med * 1.32)

    color_counts: Counter[str] = Counter(
        t.speaker_style for t in dlgs if t.color_mode != "uncolored" and t.speaker_style
    )
    total_colored = sum(color_counts.values())
    has_color_cast = (cfg.color_policy != "monochrome" and len(color_counts) >= 2)
    uncolored_ratio = (
        sum(1 for t in dlgs if t.color_mode == "uncolored") / float(max(1, len(dlgs)))
    )
    polarity_counts: Counter[str] = Counter(t.color_mode for t in dlgs)

    merged: dict[str, SuspectItem] = {}

    def _add(
        item_id: str,
        kind: Literal["track", "missed"],
        track_id: str,
        seg_idx: int,
        priority: int,
        reason: str,
        ts_ms: int,
        crop_mode: CropMode,
    ) -> None:
        cur = merged.get(item_id)
        if cur is None:
            merged[item_id] = SuspectItem(
                kind=kind,
                item_id=item_id,
                track_id=track_id,
                seg_idx=seg_idx,
                priority=priority,
                reasons=[reason],
                timestamp_ms=int(ts_ms),
                crop_mode=crop_mode,
            )
        else:
            if priority < cur.priority:
                cur.priority = priority
            if reason not in cur.reasons:
                cur.reasons.append(reason)

    def _track_crop_mode(tr: Track) -> CropMode:
        if (not cfg.is_vertical) and tr.bbox[3] >= 0.65:
            return "bottom_band"
        return "bbox_pad"

    dlgs_sorted = sorted(dlgs, key=lambda t: (t.start_ms, t.bbox[1]))
    dlg_pos = {t.id: i for i, t in enumerate(dlgs_sorted)}

    for tr in active:
        txt = (tr.jp_text or "").strip()
        mid_ms = (int(tr.start_ms) + int(tr.end_ms)) // 2
        if tr.kind == "transition":
            prio = 0 if ((not txt) or float(tr.ocr_conf or 0.0) < 0.93 or tr.asr_status == "mismatch") else 1
            _add(tr.id, "track", tr.id, -1, prio, "T1_transition_card", mid_ms, "full_frame")
            if tr.id in s_ids:
                _add(tr.id, "track", tr.id, -1, 0, "T2_ctx_suspect", mid_ms, "full_frame")
            if tr.id in g_ids:
                _add(tr.id, "track", tr.id, -1, 0, "T2_gate_defect", mid_ms, "full_frame")
            if tr.asr_status == "mismatch":
                _add(tr.id, "track", tr.id, -1, 1, "T3_asr_mismatch", mid_ms, "full_frame")
            continue
        if not txt:
            continue
        cm = _track_crop_mode(tr)
        bh = float(tr.bbox[3] - tr.bbox[1])
        bw = float(tr.bbox[2] - tr.bbox[0])
        dur_ms = max(1, int(tr.end_ms) - int(tr.start_ms))

        # --- T1 (P0): Local OCR text, geometry, confidence, overlap ---
        if tr.kind == "dialogue":
            has_cjk = bool(_CJK_KANA_RE.search(txt))
            if tr.color_mode != "uncolored":
                is_quote_num = bool(_UNMATCHED_QUOTE_NUM_RE.match(txt))
                is_lower_prefix = bool(_LOWER_PREFIX_CJK_RE.match(txt))
                is_weird_latin = (
                    not has_cjk
                    and len(txt) >= 2
                    and not _NUM_UNIT_RE.match(txt)
                    and _strip_single_word_ascii(txt) not in _SAFE_SHORT_ASCII
                )
                if is_quote_num or is_lower_prefix or is_weird_latin:
                    _add(tr.id, "track", tr.id, -1, 0, "T1_weird_text", mid_ms, cm)

            # Leading stray `死` clothing-bleed (e.g. `死でも俺`) without touching real `死ぬ/死ね/死亡フラグ/死神`
            if txt.startswith("死") and len(txt) >= 3:
                asr_clean = (tr.asr_text or "").lstrip()
                shi_asr_bleed = bool(
                    asr_clean
                    and not asr_clean.startswith(("死", "し"))
                    and phonetic_similarity(txt[1:], asr_clean) >= phonetic_similarity(txt, asr_clean) + 0.05
                )
                if _LEADING_SHI_BLEED_RE.match(txt) or shi_asr_bleed:
                    _add(tr.id, "track", tr.id, -1, 0, "T1_leading_prop_kanji", mid_ms, cm)

            parts = [p.strip() for p in txt.replace("\\N", "\n").split("\n") if p.strip()]
            has_suspect_nl = len(parts) >= 2 and any(
                len(p) <= 2 or bool(_PURE_LOWER_LINE_RE.match(p))
                for p in parts
            )
            if (not _is_substantial_multiline_jp(txt) and h_med > 0 and bh > inflated_thresh) or has_suspect_nl:
                _add(tr.id, "track", tr.id, -1, 0, "T1_inflated_box", mid_ms, cm)

            # Overlapping weaker/shorter track against a wider/longer CJK dialogue peer
            need_ov = max(120, int(0.50 * dur_ms))
            has_stronger_peer = any(
                o is not tr
                and _CJK_KANA_RE.search(o.jp_text or "")
                and _overlap_ms(tr, o) >= need_ov
                and ((o.bbox[2] - o.bbox[0]) >= bw * 1.15 or len((o.jp_text or "").strip()) > len(txt) + 2)
                for o in dlgs
            )
            if has_stronger_peer:
                _add(tr.id, "track", tr.id, -1, 0, "T1_overlap_peer", mid_ms, cm)

        if float(tr.ocr_conf or 0.0) < 0.84:
            prio = 0 if (tr.asr_status != "match" or len(txt) <= 5) else 1
            _add(tr.id, "track", tr.id, -1, prio, "T1_low_ocr", mid_ms, cm)

        # --- T2 (P0): Context LLM suspect flag & residual quality gate defects ---
        if tr.id in s_ids:
            _add(tr.id, "track", tr.id, -1, 0, "T2_ctx_suspect", mid_ms, cm)
        if tr.id in g_ids:
            _add(tr.id, "track", tr.id, -1, 0, "T2_gate_defect", mid_ms, cm)

        # --- T3 (P1): Whisper mismatch ---
        if tr.asr_status == "mismatch":
            _add(tr.id, "track", tr.id, -1, 1, "T3_asr_mismatch", mid_ms, cm)

        # --- T4 (P2): Color & speaker ownership anomalies ---
        if has_color_cast and tr.kind == "dialogue":
            if tr.color_mode != "uncolored":
                if total_colored >= 15 and color_counts.get(tr.speaker_style, 0) <= 2:
                    _add(tr.id, "track", tr.id, -1, 2, "T4_orphan_cluster", mid_ms, cm)
                    if color_counts.get(tr.speaker_style, 0) == 1 and dur_ms <= 400:
                        try:
                            mx_rgb = max(hex_to_rgb(tr.color_hex))
                        except Exception:
                            mx_rgb = 255
                        if mx_rgb < 180:
                            _add(tr.id, "track", tr.id, -1, 1, "T4_dim_orphan", mid_ms, cm)
                cc = float(tr.color_conf or 0.0)
                if 0.0 < cc < 0.55 and (color_counts.get(tr.speaker_style, 0) <= 5 or cc < 0.35):
                    _add(tr.id, "track", tr.id, -1, 2, "T4_low_color_conf", mid_ms, cm)
            elif tr.asr_status == "match" and uncolored_ratio < 0.15:
                pos = dlg_pos.get(tr.id, -1)
                if 0 < pos < len(dlgs_sorted) - 1:
                    prev_t, next_t = dlgs_sorted[pos - 1], dlgs_sorted[pos + 1]
                    if (
                        prev_t.color_mode != "uncolored"
                        and next_t.color_mode != "uncolored"
                        and prev_t.speaker_style == next_t.speaker_style
                        and (tr.start_ms - prev_t.end_ms) <= 400
                        and (next_t.start_ms - tr.end_ms) <= 400
                    ):
                        _add(tr.id, "track", tr.id, -1, 2, "T4_white_drop", mid_ms, cm)

            if (
                len(dlgs) >= 20
                and tr.color_mode in ("light_outline", "white_core_ring", "black_core_ring")
                and polarity_counts.get(tr.color_mode, 0) <= 2
            ):
                _add(tr.id, "track", tr.id, -1, 2, "T4_polarity_outlier", mid_ms, cm)

    # --- T3 (P1): Mid-video Whisper missed segments (skip OP singing cluster & outro promo zone) ---
    segs = list(missed_segments or ())
    op_cluster_cnt = sum(1 for s in segs if int(s.get("start_ms", 0)) < 32_000)
    outro_start = max(int(meta.duration_ms * 0.86), int(meta.duration_ms) - 25_000) if meta.duration_ms >= 90_000 else meta.duration_ms + 1
    for idx, seg in enumerate(segs):
        s_ms = int(seg.get("start_ms", 0))
        e_ms = int(seg.get("end_ms", 0))
        txt_s = str(seg.get("text", "") or "").strip()
        if s_ms < 32_000 and op_cluster_cnt >= 3:
            continue
        if s_ms >= outro_start:
            continue
        if float(seg.get("avg_logprob", -1.0)) <= -0.45:
            continue
        if (e_ms - s_ms) < 500 or len(_CJK_KANA_RE.findall(txt_s)) < 3:
            continue
        _add(
            f"miss_{idx:02d}",
            "missed",
            "",
            idx,
            1,
            "T3_missed_segment",
            (s_ms + e_ms) // 2,
            "full_frame",
        )

    ordered = sorted(merged.values(), key=lambda it: (it.priority, -len(it.reasons), it.timestamp_ms))
    return ordered[:max_frames]


def _extract_crop_jpeg_diag(
    video_path: Path,
    meta: VideoMeta,
    item: SuspectItem,
    track: Track | None,
    is_vertical: bool,
) -> tuple[bytes | None, str]:
    if not video_path.is_file():
        return None, f"video_not_found:{video_path}"
    ffmpeg = resolve_binary("ffmpeg")
    if not ffmpeg:
        return None, "ffmpeg_not_found"
    if item.kind == "track" and track is not None and int(track.rep_frame_idx) > 0 and meta.fps > 0:
        sec = float(track.rep_frame_idx) / float(meta.fps)
    else:
        sec = max(0.0, float(item.timestamp_ms) / 1000.0)
    out_w = 540 if is_vertical else 768
    if item.crop_mode == "bottom_band":
        vf = f"crop=iw:ih*0.42:0:ih*0.58,scale={out_w}:-2"
    elif item.crop_mode == "bbox_pad" and track is not None:
        b = track.bbox
        y0 = max(0.0, float(b[1]) - 0.16)
        y1 = min(1.0, float(b[3]) + 0.12)
        if y1 - y0 < 0.25:
            yc = 0.5 * (y0 + y1)
            y0 = max(0.0, yc - 0.125)
            y1 = min(1.0, y0 + 0.25)
            y0 = max(0.0, y1 - 0.25)
        vf = f"crop=iw:ih*{y1 - y0:.4f}:0:ih*{y0:.4f},scale={out_w}:-2"
    else:
        vf = f"scale={out_w}:-2"
    cmd = [
        ffmpeg, "-v", "error",
        "-ss", f"{sec:.3f}",
        "-i", str(video_path),
        "-frames:v", "1",
        "-vf", vf,
        "-f", "image2pipe",
        "-vcodec", "mjpeg",
        "-q:v", "4",
        "-",
    ]
    try:
        data = subprocess.check_output(cmd, stderr=subprocess.PIPE, timeout=20.0)
        if not data:
            return None, "empty_output"
        return data, ""
    except subprocess.CalledProcessError as exc:
        stderr_txt = (exc.stderr or b"").decode("utf-8", errors="replace").strip()
        if len(stderr_txt) > 160:
            stderr_txt = stderr_txt[-160:]
        err = f"CalledProcessError(rc={exc.returncode}): {stderr_txt}" if stderr_txt else f"CalledProcessError(rc={exc.returncode})"
        _logger.warning("vision_rescue ffmpeg crop failed for %s: %s", item.item_id, err)
        return None, err
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        _logger.warning("vision_rescue ffmpeg crop failed for %s: %s", item.item_id, err)
        return None, err


def _extract_crop_jpeg(
    video_path: Path,
    meta: VideoMeta,
    item: SuspectItem,
    track: Track | None,
    is_vertical: bool,
) -> bytes | None:
    buf, _ = _extract_crop_jpeg_diag(video_path, meta, item, track, is_vertical)
    return buf


def _parse_json_response(text: str) -> list[dict] | None:
    s = (text or "").strip()
    if not s:
        return None
    try:
        obj = json.loads(s)
        if isinstance(obj, list):
            return obj
    except Exception:
        pass
    start = s.find("[")
    end = s.rfind("]")
    if start != -1 and end > start:
        try:
            obj = json.loads(s[start:end + 1])
            if isinstance(obj, list):
                return obj
        except Exception:
            return None
    return None


def _build_batch_parts(
    batch: list[SuspectItem],
    tracks: list[Track],
    missed_segments: list[dict],
    palette_clusters: dict[str, dict],
    cfg: ProjectConfig,
    jpegs: dict[str, bytes],
) -> list[dict]:
    active = [t for t in tracks if t.kind in ("dialogue", "title", "card", "note", "transition")]
    t_idx = {t.id: i for i, t in enumerate(active)}
    series_label = cfg.translation.series_name.strip() or cfg.display_name
    pal_menu = "；".join(
        f"{name}（{info['color_name']} {info['color_hex']}，{info['count']}句）"
        for name, info in list(palette_clusters.items())[:12]
    )
    glossary_s = ""
    if cfg.translation.glossary:
        pairs = "、".join(f"「{k}」→「{v}」" for k, v in list(cfg.translation.glossary.items())[:25])
        glossary_s = f"\n核心专名对照：{pairs}。"

    parts: list[dict] = [
        {
            "text": (
                f"你是{series_label}的字幕组视觉终审校对员。下面给你一批本地引擎（OCR / Whisper / 取色）标记出的可疑帧，"
                "请直接根据原片截图与上下文做精准裁定：\n"
                "【绝对原则】\n"
                "1. 仔细区分底部双描边真实台词与画面背景里的衣服印花（如 T 恤 `happy life.` / `死`）、招牌、水印、过场转场卡！\n"
                "2. 对 `kind=track` 条目，只能输出以下 `action` 之一：\n"
                "   - `keep`：OCR 日文原文与中译均准确（若颜色明显归属错簇，仍可填写 `color_owner`）。\n"
                "   - `fix`：修正 OCR 错字/花字误读/混入背景字（如 `\"3000`→`うう…`、`happ間違いないって!`→`間違いないって!`、`死見つけられるわけないって`→`見つけられるわけないって`），并给出纯地道中文 `cn_text`（禁止句尾加中文句号 `。`，严禁残留任何日语平假名如 `っ`）。\n"
                "   - `drop`：当前条目完全是衣服印花/招牌/背景杂字，或与【同屏并发轨】重复指向同一句真实字幕。\n"
                "   - 注意：若条目标记为 `track_kind=transition`，它是剧中全屏举旗转场标题卡，**严禁**判 `drop`！请只读取白色旗面正中的大号艺术字日文（忽略底部 Q 版人物衣服上的 `死` 等杂字），修正 `jp_text` 并译出简短有力的中文标题 `cn_text`（句尾不加句号 `。`，严禁残留平假名），`color_owner` 必须留空 `\"\"`。\n"
                "3. 对 `kind=missed`（Whisper 听出人声但未打到轴）条目，只能输出以下 `action` 之一：\n"
                "   - `no_subtitle`：画面是全屏转场卡/举旗过场（如 Q 版人物举着纯色/波点背景大字标题旗）/片尾引导/纯旁白，底部**没有**常规对白字幕，必须判 `no_subtitle` 消警，严禁把居中标题旗当字幕补捞！\n"
                "   - `rescue_new`：仅当画面**底部 25% 常规对白区**确实存在一句漏掉的真实双描边日文字幕时才使用！此时必须设 `\"position\": \"bottom\"`，照图准确抄出 `jp_text`、译出 `cn_text`，并从色簇菜单选出 `color_owner`。\n"
                "4. 【选色不猜色】如涉及色彩存疑（含 `T4_`）或 `rescue_new`，`color_owner` 只能严格原样复制下方色簇名之一（不确定请填 `\"\"`），严禁自编色号或新名字；若原片日文字幕描边/主色明显为**黑/深灰/中性无彩色或纯白字**，必须选 `原文同色#正文#1`，绝不可按说话人或剧情猜测改派成粉色/蓝色等彩色：\n"
                f"   可选色簇：{pal_menu}{glossary_s}\n"
                "5. 严格返回 JSON 数组，每个元素字段：`id`, `action`, `position`（`rescue_new` 时填 `bottom` 或 `banner`，其余填 `\"\"`）, `jp_text`, `cn_text`, `color_owner`, `reason`（不超过 25 字）。"
            )
        }
    ]

    for item in batch:
        jpeg = jpegs[item.item_id]
        if item.kind == "track":
            i = t_idx[item.track_id]
            tr = active[i]
            ctx = []
            for j in range(max(0, i - 2), min(len(active), i + 3)):
                if j == i:
                    continue
                tt = active[j]
                ctx.append(f"  [{j - i:+d}] JP={tt.jp_text!r} | CN={tt.cn_text!r}")
            peers = [
                f"  - {o.id} JP={o.jp_text!r}"
                for o in active
                if o is not tr and o.kind == "dialogue" and _overlap_ms(tr, o) >= max(120, int(0.45 * max(1, tr.end_ms - tr.start_ms)))
            ]
            peer_block = ("\n同屏并发轨（若当前条目只是衣服印花/背景字而真字幕已在并发轨中，请直接判 drop）:\n" + "\n".join(peers[:4])) if peers else ""
            meta_txt = (
                f"\n---\nID: {item.item_id} | kind=track | track_kind={tr.kind} | 触发: {','.join(item.reasons)}\n"
                f"时间: {tr.start_ms/1000:.2f}s–{tr.end_ms/1000:.2f}s | ocr_conf={tr.ocr_conf:.2f} | 当前色簇={tr.speaker_style} ({tr.color_hex}, {tr.color_mode}, cc={tr.color_conf:.2f})\n"
                f"当前OCR日文: {tr.jp_text!r}\n"
                f"当前中译: {tr.cn_text!r}\n"
                f"Whisper({tr.asr_status}): {tr.asr_text!r}{peer_block}\n"
                f"上下文:\n" + "\n".join(ctx) + "\n截图:"
            )
        else:
            seg = missed_segments[item.seg_idx]
            s_ms = int(seg.get("start_ms", 0))
            e_ms = int(seg.get("end_ms", 0))
            near = [
                f"  [{t.start_ms/1000:.2f}s] JP={t.jp_text!r}"
                for t in active
                if t.end_ms >= s_ms - 3000 and t.start_ms <= e_ms + 3000
            ]
            meta_txt = (
                f"\n---\nID: {item.item_id} | kind=missed | 触发: {','.join(item.reasons)}\n"
                f"Whisper漏轴区间: {s_ms/1000:.2f}s–{e_ms/1000:.2f}s | ASR={seg.get('text', '')!r}\n"
                f"附近已有轴:\n" + ("\n".join(near[:5]) if near else "  (无)") + "\n全帧截图:"
            )
        parts.append({"text": meta_txt})
        parts.append({
            "inline_data": {
                "mime_type": "image/jpeg",
                "data": base64.b64encode(jpeg).decode("ascii"),
            }
        })
    return parts


def _median_dialogue_bbox(tracks: list[Track], is_vertical: bool) -> tuple[float, float, float, float]:
    dlgs = [t for t in tracks if t.kind == "dialogue" and not _is_substantial_multiline_jp(t.jp_text)]
    if not dlgs:
        return (0.20, 0.65, 0.80, 0.74) if is_vertical else (0.20, 0.83, 0.80, 0.99)
    y1s = sorted(t.bbox[1] for t in dlgs)
    y2s = sorted(t.bbox[3] for t in dlgs)
    mid = len(dlgs) // 2
    return (0.20, round(y1s[mid], 4), 0.80, round(y2s[mid], 4))


def _call_multimodal_chain(
    cli: httpx.Client,
    api_key: str,
    chain: list[str],
    parts: list[dict],
    timeout_sec: float,
) -> tuple[list[dict] | None, str, str]:
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    payload = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }
    last_err = ""
    for model_id in chain:
        url = f"{GEMINI_API_BASE}/models/{model_id}:generateContent"
        try:
            resp = cli.post(url, headers=headers, json=payload, timeout=timeout_sec)
            if resp.status_code != 200:
                last_err = f"{model_id}:HTTP_{resp.status_code}"
                continue
            data = resp.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = _parse_json_response(text)
            if parsed is not None:
                return parsed, model_id, ""
            last_err = f"{model_id}:unparseable_json"
        except Exception as exc:
            last_err = f"{model_id}:{type(exc).__name__}"
    return None, "", last_err


def run_vision_rescue(
    video_path: str | Path,
    tracks: list[Track],
    meta: VideoMeta,
    cfg: ProjectConfig,
    *,
    audio_rep: AudioVerifyReport | None = None,
    suspect_ids: set[str] | list[str] | None = None,
    gate_defect_ids: set[str] | list[str] | None = None,
    env_path: str | Path | None = None,
    api_key: str | None = None,
    required_key_suffix: str | None = None,
    max_frames: int = 16,
    batch_size: int = 8,
    timeout_sec: float = 45.0,
    http_client: httpx.Client | None = None,
    crop_extractor: Callable[[Path, VideoMeta, SuspectItem, Track | None, bool], bytes | None] | None = None,
) -> tuple[list[Track], VisionRescueReport]:
    """Run budgeted T1-T4 multimodal vision rescue on suspect tracks & mid-video missed segments."""
    t0 = time.perf_counter()
    keys = load_dotenv_keys(env_path)
    gkey = (api_key if api_key is not None else keys.get("GEMINI_API_KEY", "")).strip()
    if required_key_suffix:
        if not gkey or not gkey.endswith(required_key_suffix):
            return tracks, VisionRescueReport(
                enabled=False,
                elapsed_sec=round(time.perf_counter() - t0, 2),
                error="key_suffix_mismatch",
            )
    if not gkey:
        return tracks, VisionRescueReport(enabled=False, error="missing_gemini_api_key")

    missed_segs = list(audio_rep.missed_segments) if (audio_rep is not None and audio_rep.missed_segments) else []
    candidates = select_suspect_candidates(
        tracks,
        meta,
        cfg,
        suspect_ids=suspect_ids,
        gate_defect_ids=gate_defect_ids,
        missed_segments=missed_segs,
        max_frames=max_frames,
    )
    if not candidates:
        return tracks, VisionRescueReport(
            enabled=True,
            elapsed_sec=round(time.perf_counter() - t0, 2),
        )

    vpath = Path(video_path)
    track_by_id = {t.id: t for t in tracks}
    jpegs: dict[str, bytes] = {}
    ready: list[SuspectItem] = []
    crop_err_details: list[dict] = []
    for item in candidates:
        tr = track_by_id.get(item.track_id) if item.kind == "track" else None
        if crop_extractor is None:
            buf, err_msg = _extract_crop_jpeg_diag(vpath, meta, item, tr, cfg.is_vertical)
        else:
            try:
                buf = crop_extractor(vpath, meta, item, tr, cfg.is_vertical)
                err_msg = "" if buf else "empty_output"
            except Exception as exc:
                buf = None
                err_msg = f"{type(exc).__name__}: {exc}"
                _logger.warning("vision_rescue custom crop_extractor failed for %s: %s", item.item_id, err_msg)
        if buf:
            jpegs[item.item_id] = buf
            ready.append(item)
        elif err_msg:
            crop_err_details.append({
                "id": item.item_id,
                "action": "crop_error",
                "stage": "ffmpeg_crop",
                "crop_mode": item.crop_mode,
                "error": err_msg,
            })
    if not ready:
        return tracks, VisionRescueReport(
            enabled=True,
            elapsed_sec=round(time.perf_counter() - t0, 2),
            error="no_crops_extracted",
            details=crop_err_details,
        )

    palette_clusters = _build_palette_clusters(tracks, cfg)
    rep = VisionRescueReport(enabled=True, details=crop_err_details)
    own_client = http_client is None
    cli = http_client or httpx.Client(timeout=timeout_sec)
    try:
        requested = [cfg.translation.primary_model] + list(cfg.translation.fallback_models)
        avail: list[str] | None = None
        if http_client is None:
            try:
                avail = discover_gemini_models(gkey, client=cli, timeout=min(15.0, timeout_sec))
            except Exception:
                avail = None
        chain = resolve_free_gemini_chain(requested, available_models=avail)
        if not chain:
            rep.error = "no_allowed_free_models"
            rep.elapsed_sec = round(time.perf_counter() - t0, 2)
            return tracks, rep

        dismiss_indices: set[int] = set()
        new_tracks: list[Track] = []
        max_num = max(
            (int(t.id.split("_")[1]) for t in tracks if t.id.startswith("t_") and t.id.split("_")[1].isdigit()),
            default=len(tracks),
        )
        med_bbox = _median_dialogue_bbox(tracks, cfg.is_vertical)

        bsize = max(1, int(batch_size))
        for start in range(0, len(ready), bsize):
            batch = ready[start:start + bsize]
            parts = _build_batch_parts(batch, tracks, missed_segs, palette_clusters, cfg, jpegs)
            parsed, model_id, err = _call_multimodal_chain(cli, gkey, chain, parts, timeout_sec)
            rep.frames_sent += len(batch)
            rep.batches += 1
            if parsed is None:
                rep.error = err or "multimodal_call_failed"
                continue
            if not rep.model:
                rep.model = model_id
            res_by_id = {
                str(r.get("id", "")).strip(): r
                for r in parsed
                if isinstance(r, dict) and str(r.get("id", "")).strip()
            }
            for item in batch:
                r = res_by_id.get(item.item_id)
                if not r:
                    continue
                action = str(r.get("action", "")).strip().lower()
                new_jp = str(r.get("jp_text", "") or "").strip()
                new_cn = str(r.get("cn_text", "") or "").strip()
                color_owner = str(r.get("color_owner", "") or "").strip()
                reason = str(r.get("reason", "") or "").strip()

                if item.kind == "track":
                    tr = track_by_id.get(item.track_id)
                    if tr is None or tr.kind == "decor":
                        continue
                    active_peers = [
                        o for o in tracks
                        if o is not tr
                        and o.kind == "dialogue"
                        and _overlap_ms(tr, o) >= max(120, int(0.50 * max(1, tr.end_ms - tr.start_ms)))
                    ]
                    has_strong_peer = any(
                        _CJK_KANA_RE.search(o.jp_text or "")
                        and ((o.bbox[2] - o.bbox[0]) >= (tr.bbox[2] - tr.bbox[0]) * 1.05 or len((o.jp_text or "").strip()) >= len((tr.jp_text or "").strip()))
                        for o in active_peers
                    )
                    # Guardrail 2: concurrent duplicate fix auto-converts to drop
                    if action == "fix" and new_jp and active_peers:
                        norm_new = _norm_cmp(new_jp)
                        if norm_new and any(
                            norm_new == _norm_cmp(o.jp_text)
                            or (len(norm_new) >= 4 and len(_norm_cmp(o.jp_text)) >= 4 and norm_new in _norm_cmp(o.jp_text))
                            for o in active_peers
                            if _CJK_KANA_RE.search(o.jp_text or "")
                        ):
                            action = "drop"
                            reason = (reason + " | " if reason else "") + "并发同文自动转drop"

                    if action == "drop":
                        if tr.kind == "transition":
                            rep.details.append({"id": tr.id, "action": "transition_drop_blocked", "reasons": item.reasons, "reason": reason})
                            continue
                        # Guardrail 1: never delete a Whisper-matched non-overlapping dialogue track
                        # or a high-confidence bottom dialogue `mismatch` track without a strong peer.
                        y_lo, y_hi = cfg.dialogue_y_range
                        tr_yc = 0.5 * (float(tr.bbox[1]) + float(tr.bbox[3]))
                        in_dialogue_band = (y_lo - 0.05) <= tr_yc <= (y_hi + 0.05)
                        clean_jp_len = len(_CJK_KANA_RE.findall(tr.jp_text or ""))
                        has_t1_artifact = any(rn.startswith("T1_") for rn in item.reasons)
                        has_prop_note = "[语音疑似画面道具字]" in (tr.note or "")
                        protect_mismatch = (
                            tr.asr_status == "mismatch"
                            and not has_strong_peer
                            and in_dialogue_band
                            and float(tr.ocr_conf or 0.0) >= 0.85
                            and clean_jp_len >= 3
                            and not has_t1_artifact
                            and not has_prop_note
                        )
                        if (tr.asr_status == "match" and not has_strong_peer) or protect_mismatch:
                            rep.details.append({
                                "id": tr.id,
                                "action": "drop_blocked" if tr.asr_status == "match" else "drop_blocked_mismatch",
                                "reasons": item.reasons,
                                "reason": reason,
                            })
                            continue
                        tr.kind = "decor"
                        tr.note = (tr.note + " | " if tr.note else "") + f"[视觉复核丢弃:{reason}]"
                        rep.tracks_dropped += 1
                        rep.details.append({"id": tr.id, "action": "drop", "old_jp": tr.jp_text, "reasons": item.reasons, "reason": reason})
                        continue

                    changed_line = False
                    if action == "fix":
                        old_jp, old_cn = tr.jp_text, tr.cn_text
                        dlgs_ord = sorted(
                            (o for o in tracks if o.kind == "dialogue"),
                            key=lambda x: (x.start_ms, x.bbox[1]),
                        )
                        adj_neighbors: list[Track] = []
                        if tr in dlgs_ord:
                            pos_t = dlgs_ord.index(tr)
                            if pos_t > 0:
                                prev_d = dlgs_ord[pos_t - 1]
                                if (tr.start_ms - prev_d.end_ms) <= 2500:
                                    adj_neighbors.append(prev_d)
                            if pos_t + 1 < len(dlgs_ord):
                                next_d = dlgs_ord[pos_t + 1]
                                if (next_d.start_ms - tr.end_ms) <= 2500:
                                    adj_neighbors.append(next_d)

                        jp_blocked_action = ""
                        jp_changed = False
                        if new_jp and new_jp != tr.jp_text:
                            norm_new_jp = _norm_cmp(new_jp)
                            norm_old_jp = _norm_cmp(tr.jp_text)
                            # Hard guardrail 1A: block adjacent-copy JP hallucination (e.g. overwriting t_0010 with t_0011)
                            if norm_new_jp and any(
                                (
                                    norm_new_jp == _norm_cmp(adj.jp_text)
                                    or (
                                        len(norm_new_jp) >= 4
                                        and norm_new_jp in _norm_cmp(adj.jp_text)
                                        and norm_old_jp != _norm_cmp(adj.jp_text)
                                        and norm_old_jp not in _norm_cmp(adj.jp_text)
                                    )
                                )
                                for adj in adj_neighbors
                                if _norm_cmp(adj.jp_text)
                            ):
                                jp_blocked_action = "fix_blocked_jp_adjacent"
                            # Hard guardrail 1B: block fix that collapses an existing Whisper match
                            elif tr.kind == "dialogue" and tr.asr_status == "match" and tr.asr_text:
                                old_sim = phonetic_similarity(tr.jp_text, tr.asr_text)
                                new_sim = phonetic_similarity(new_jp, tr.asr_text)
                                if old_sim >= 0.60 and new_sim < 0.50 and (old_sim - new_sim) >= 0.25:
                                    jp_blocked_action = "fix_blocked_jp_asr_collapse"

                            if jp_blocked_action:
                                rep.details.append({
                                    "id": tr.id,
                                    "action": jp_blocked_action,
                                    "old_jp": tr.jp_text,
                                    "rejected_jp": new_jp,
                                    "reasons": item.reasons,
                                    "reason": reason,
                                })
                            else:
                                tr.jp_text = new_jp.replace("\n", "\\N")
                                jp_changed = True
                                if tr.kind == "transition":
                                    tr.ocr_conf = max(float(tr.ocr_conf or 0.0), 0.95)
                                changed_line = True
                                if tr.asr_text:
                                    sim = phonetic_similarity(tr.jp_text, tr.asr_text)
                                    tr.asr_sim = round(sim, 3)
                                    clean_len = len(re.sub(r"\W+", "", tr.jp_text))
                                    if tr.asr_status == "mismatch" and sim >= (0.50 if clean_len <= 2 else 0.60):
                                        tr.asr_status = "match"

                        # Never apply `new_cn` when `new_jp` was rejected as a cross-line hallucination
                        if new_cn and not jp_blocked_action:
                            polish_kind = "title" if tr.kind == "transition" else tr.kind
                            cand_cn = _sanitize_stray_sokuon(_polish_cn_text(new_cn, polish_kind))
                            if tr.kind == "transition" and cand_cn.endswith("。") and not (cand_cn.endswith("……") or cand_cn.endswith("。。。")):
                                cand_cn = cand_cn[:-1].rstrip()
                            # Hard guardrail 2: reject trailing Latin garbage or adjacent-duplicate CN copy
                            norm_cand_cn = _norm_cmp(cand_cn)
                            cn_is_garb = _has_trailing_garbage_latin(cand_cn, tr.jp_text)
                            cn_is_adj_dup = bool(
                                len(norm_cand_cn) >= 4
                                and any(
                                    _norm_cmp(adj.cn_text) == norm_cand_cn
                                    and _norm_cmp(adj.jp_text) != _norm_cmp(tr.jp_text)
                                    for adj in adj_neighbors
                                    if adj.cn_text
                                )
                            )
                            if cn_is_garb or cn_is_adj_dup:
                                if not jp_changed:
                                    rep.details.append({
                                        "id": tr.id,
                                        "action": "fix_blocked_cn",
                                        "old_cn": old_cn,
                                        "rejected_cn": cand_cn,
                                        "reasons": item.reasons,
                                        "reason": reason,
                                    })
                            else:
                                old_bad = bool(not old_cn or _HIRA_RE.search(old_cn) or _META_NOTE_RE.search(old_cn) or _has_trailing_garbage_latin(old_cn, tr.jp_text))
                                new_bad = bool(not cand_cn or _HIRA_RE.search(cand_cn) or _META_NOTE_RE.search(cand_cn))
                                if (not new_bad) or (old_bad and cand_cn and cand_cn != old_cn and not _META_NOTE_RE.search(cand_cn)):
                                    if cand_cn != tr.cn_text:
                                        tr.cn_text = cand_cn
                                        changed_line = True
                        if changed_line:
                            tr.translation_source = f"vision_rescue:{model_id}"
                            rep.tracks_fixed += 1
                            rep.details.append({
                                "id": tr.id, "action": "fix",
                                "old_jp": old_jp, "new_jp": tr.jp_text,
                                "old_cn": old_cn, "new_cn": tr.cn_text,
                                "reasons": item.reasons, "reason": reason,
                            })

                    # Guardrail 4: color reassignment ONLY from locally extracted clusters
                    # + low-saturation gray tracks may NOT be remapped into high-saturation character colors
                    if (
                        tr.kind != "transition"
                        and color_owner
                        and color_owner in palette_clusters
                        and color_owner != tr.speaker_style
                        and (
                            any(rn.startswith("T4_") for rn in item.reasons)
                            or float(tr.color_conf or 0.0) < 0.60
                            or tr.color_mode == "uncolored"
                        )
                    ):
                        pal = palette_clusters[color_owner]
                        def _hex_sat(hx: str) -> float:
                            try:
                                rr, gg, bb = hex_to_rgb(hx)
                            except Exception:
                                return 0.0
                            mx_ = max(rr, gg, bb)
                            return 0.0 if mx_ == 0 else (mx_ - min(rr, gg, bb)) / float(mx_)

                        src_sat = _hex_sat(tr.color_hex)
                        dst_sat = _hex_sat(pal["color_hex"])
                        if tr.color_mode != "uncolored" and src_sat < 0.22 and dst_sat >= 0.25:
                            rep.details.append({
                                "id": tr.id, "action": "color_blocked_low_sat",
                                "old_style": tr.speaker_style, "new_style": color_owner, "reason": reason,
                            })
                        else:
                            old_style = tr.speaker_style
                            tr.speaker_style = pal["speaker_style"]
                            tr.color_hex = pal["color_hex"]
                            tr.outline_hex = pal["outline_hex"]
                            tr.color_mode = pal["color_mode"]
                            rep.colors_reassigned += 1
                            rep.details.append({
                                "id": tr.id, "action": "color",
                                "old_style": old_style, "new_style": color_owner,
                                "reasons": item.reasons, "reason": reason,
                            })
                else:
                    # Missed Whisper segment handling
                    seg = missed_segs[item.seg_idx]
                    s_ms = int(seg.get("start_ms", 0))
                    e_ms = int(seg.get("end_ms", 0))
                    pos_tag = str(r.get("position", "") or "").strip().lower()
                    if action == "no_subtitle":
                        dismiss_indices.add(item.seg_idx)
                        rep.missed_dismissed += 1
                        rep.details.append({
                            "id": item.item_id, "action": "no_subtitle",
                            "start_ms": s_ms, "end_ms": e_ms, "asr": seg.get("text", ""), "reason": reason,
                        })
                    elif action == "rescue_new" and pos_tag == "banner":
                        # Center/banner transition cards are NOT bottom dialogue subtitles.
                        dismiss_indices.add(item.seg_idx)
                        rep.missed_dismissed += 1
                        rep.details.append({
                            "id": item.item_id, "action": "no_subtitle",
                            "start_ms": s_ms, "end_ms": e_ms, "asr": seg.get("text", ""), "reason": f"banner转消警|{reason}",
                        })
                    elif action == "rescue_new" and pos_tag == "bottom" and new_jp and new_cn:
                        seg_text = str(seg.get("text", "") or "")
                        asr_sim = phonetic_similarity(new_jp, seg_text)
                        norm_new = _norm_cmp(new_jp)
                        # Guardrail A: rescued text must phonetically align with the Whisper segment
                        if len(_CJK_KANA_RE.findall(seg_text)) >= 2 and asr_sim < 0.30:
                            rep.details.append({
                                "id": item.item_id,
                                "action": "rescue_blocked_asr_mismatch",
                                "start_ms": s_ms,
                                "end_ms": e_ms,
                                "jp": new_jp,
                                "asr": seg_text,
                                "asr_sim": round(asr_sim, 3),
                                "reason": reason,
                            })
                            continue
                        # Guardrail B: block rescue overlapping an existing transition/title/card
                        seg_dur = max(1, e_ms - s_ms)
                        ov_thresh = max(120, int(0.50 * seg_dur))
                        card_overlap = False
                        card_text_match = False
                        for t in tracks:
                            if t.kind not in ("transition", "title", "card"):
                                continue
                            ov_ms = max(0, min(e_ms, t.end_ms) - max(s_ms, t.start_ms))
                            if ov_ms < ov_thresh:
                                continue
                            norm_t = _norm_cmp(t.jp_text)
                            matched_txt = bool(len(norm_new) >= 3 and norm_t and (norm_new in norm_t or norm_t in norm_new))
                            if matched_txt or asr_sim < 0.60:
                                card_overlap = True
                                if matched_txt:
                                    card_text_match = True
                                break
                        if card_overlap:
                            if card_text_match:
                                dismiss_indices.add(item.seg_idx)
                            rep.details.append({
                                "id": item.item_id,
                                "action": "rescue_blocked_card_overlap",
                                "start_ms": s_ms,
                                "end_ms": e_ms,
                                "jp": new_jp,
                                "asr": seg_text,
                                "asr_sim": round(asr_sim, 3),
                                "reason": reason,
                            })
                            continue
                        cand_cn = _sanitize_stray_sokuon(_polish_cn_text(new_cn, "dialogue"))
                        dup = any(
                            t.kind != "decor"
                            and t.end_ms >= s_ms - 1500
                            and t.start_ms <= e_ms + 1500
                            and _norm_cmp(t.jp_text) == norm_new
                            for t in tracks + new_tracks
                        )
                        if dup or not cand_cn or _HIRA_RE.search(cand_cn) or _META_NOTE_RE.search(cand_cn):
                            dismiss_indices.add(item.seg_idx)
                            continue
                        pal = palette_clusters.get(color_owner) or palette_clusters["原文同色#正文#1"]
                        max_num += 1
                        nt = Track(
                            id=f"t_{max_num:04d}",
                            kind="dialogue",
                            start_ms=s_ms,
                            end_ms=e_ms,
                            bbox=med_bbox,
                            placement="above_jp",
                            speaker_style=pal["speaker_style"],
                            color_hex=pal["color_hex"],
                            color_mode=pal["color_mode"],
                            outline_hex=pal["outline_hex"],
                            color_conf=0.80,
                            jp_text=new_jp.replace("\n", "\\N"),
                            cn_text=cand_cn,
                            ocr_conf=0.90,
                            rep_frame_idx=int(round(((s_ms + e_ms) / 2000.0) * max(1.0, meta.fps))),
                            translation_source=f"vision_rescue:{model_id}",
                            note="[视觉补捞]",
                            asr_text=seg_text,
                            asr_status="match",
                            asr_sim=round(asr_sim, 3),
                            speech_ratio=1.0,
                        )
                        new_tracks.append(nt)
                        dismiss_indices.add(item.seg_idx)
                        rep.missed_rescued += 1
                        rep.details.append({
                            "id": nt.id, "action": "rescue_new",
                            "start_ms": s_ms, "end_ms": e_ms,
                            "jp": nt.jp_text, "cn": nt.cn_text,
                            "color_owner": nt.speaker_style, "reason": reason,
                        })

        if audio_rep is not None and dismiss_indices:
            audio_rep.missed_segments = [
                seg for idx, seg in enumerate(missed_segs) if idx not in dismiss_indices
            ]
        if new_tracks:
            tracks.extend(new_tracks)
            tracks.sort(key=lambda t: (t.start_ms, t.bbox[1], t.bbox[0]))
    finally:
        if own_client:
            cli.close()

    rep.elapsed_sec = round(time.perf_counter() - t0, 2)
    return tracks, rep
