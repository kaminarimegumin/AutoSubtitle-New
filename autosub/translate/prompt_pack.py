# -*- coding: utf-8 -*-
"""Zero-Ultra, Zero-API-Key translation bridge for any free web chat AI
(DeepSeek / Doubao / Kimi / Gemini / ChatGPT web).

Workflow for ordinary users:
1. Export a clean copy-paste prompt pack (.txt) from timed Track list.
2. Paste into any free web chat AI in the browser (1 turn translates the whole short video!).
3. Paste the AI's reply back -> strict 1-to-1 ID matching injects `cn_text` & `note` into tracks
   without shifting lines or touching timings/colors.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from autosub.config.schema import ProjectConfig
from autosub.core.models import Track

_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_LINE_ID_RE = re.compile(r"^\s*(?:[-*•]\s*)?(?:\[(t_\d{3,6})\]|(t_\d{3,6}))\s*(?:[:：\-—]\s*|\s+)(.+?)\s*$", re.MULTILINE)


def _translatable_tracks(tracks: list[Track]) -> list[Track]:
    return [
        t for t in tracks
        if t.kind in ("dialogue", "title", "card", "note", "transition") and (t.jp_text or "").strip()
    ]


def export_web_prompt_pack(
    tracks: list[Track],
    cfg: ProjectConfig,
    out_path: str | Path | None = None,
    term_refs: list[tuple[str, str, str]] | None = None,
    allow_suspect_flag: bool = False,
    repair_hint: str = "",
) -> str:
    """Build a ready-to-paste translation prompt for ANY free web chat AI."""
    items = []
    for t in _translatable_tracks(tracks):
        jp_clean = t.jp_text.replace("\\N", "\n").strip()
        item: dict = {
            "id": t.id,
            "kind": t.kind,
            "speaker": t.speaker_style.split("#")[0] if t.speaker_style else "",
            "jp": jp_clean,
        }
        asr_hint = (t.asr_text or "").strip()
        is_prop_tag = "[语音疑似画面道具字]" in (t.note or "")
        if is_prop_tag and len(jp_clean) <= 4 and not any("\u3040" <= ch <= "\u9fff" for ch in jp_clean):
            item["screen_text"] = True
        if asr_hint and (not is_prop_tag) and (t.asr_status == "mismatch" or t.ocr_conf < 0.90):
            item["asr"] = asr_hint
        items.append(item)
    has_asr_hints = any("asr" in it for it in items)
    series_label = cfg.translation.series_name.strip() or cfg.display_name
    style_hint = cfg.translation.style_instructions.strip() or (
        "自然、流畅、贴合原片语气的中文；句尾不要加句号 `。`；需要换行时用 `\\N`（不要用空格代替标点）；"
        "如果某句有谐音双关或文化梗，可在 `note` 字段写一句极简译注候选，否则留空字符串 `\"\"`。"
    )
    extra_lines = []
    next_idx = 6
    if cfg.translation.glossary:
        pairs = "、".join(f"「{k}」→「{v}」" for k, v in cfg.translation.glossary.items())
        extra_lines.append(f"{next_idx}. 专有名词与人名对照表：{pairs}。\n")
        next_idx += 1
    if term_refs:
        ref_pairs = "；".join(
            f"「{term}」见「{jp_s[:18]}」→「{cn_s[:18]}」"
            for term, jp_s, cn_s in term_refs[:12]
        )
        extra_lines.append(f"{next_idx}. 本片前文已出现的专名/人名译法参考（后续务必保持完全一致）：{ref_pairs}。\n")
        next_idx += 1
    persona_items = [
        f"{p.style_name.split('#')[0]}（{p.persona.strip()}）"
        for p in cfg.palette
        if getattr(p, "persona", "").strip()
    ]
    if persona_items:
        extra_lines.append(f"{next_idx}. 常用说话人设定：{'、'.join(persona_items)}。\n")
        next_idx += 1
    if has_asr_hints:
        extra_lines.append(
            f"{next_idx}. 部分条目附带 \"asr\"（Whisper 语音听写参考），仅在 \"jp\" 疑似 OCR 错字、漏字或乱码时结合上下文辅助纠偏；汉字写法、专有名词与标点优先以画面 \"jp\" 及对照表为准。\n"
        )
        next_idx += 1
    if allow_suspect_flag:
        extra_lines.append(
            f"{next_idx}. 若结合前后文判断某条 \"jp\" 明显存在 OCR 错字、截断、乱码或句首/句尾突兀混入画面背景字（如衣服印花英文或无关单字），可额外在该条目加 \"suspect\": true（正常台词不要加此字段）。\n"
        )
        next_idx += 1
    if repair_hint.strip():
        extra_lines.append(f"{next_idx}. {repair_hint.strip()}\n")
        next_idx += 1
    glossary_block = "".join(extra_lines)
    rules = (
        f"你是{series_label}的资深中文字幕组翻译。\n"
        "请把下面 JSON 里的外文字幕翻译成符合以下要求的中文：\n"
        "1. 严格保持每条 `id` 一一对应，禁止合并、拆分、漏行、把 `id+1` 的内容提前挪到 `id` 或改变顺序；短碎片只翻自身对应分句。\n"
        f"2. 翻译风格：{style_hint}\n"
        "3. `kind=\"title\"` 翻成简短有力的小标题；`kind=\"transition\"` 翻成简短有力的转场章节标题（句尾不加句号）；`kind=\"card\"` 保留人名/标题/标签格式；带 `\"screen_text\": true` 的画面短字按字面保留，不要脑补成无关台词。\n"
        "4. 禁止原样照抄日文或残留日文假名/助词（如「のに」「っ」「予定」等），禁止输出字面 ` / `；第一人称「ボク/俺/私」一律译作「我」，严禁脑补成「博主」等无关词；换行适中（5 个汉字以内短句不插 `\\N`），保留原文占位符数量（如两个「○○」不可省略为一个）及反问、转折、感叹语气。\n"
        "5. 只输出一个合法的 JSON 数组代码块，不要多余寒暄或解释：\n"
        f"{glossary_block}"
        "```json\n"
        "[{\"id\": \"t_0001\", \"cn\": \"示例译文\", \"note\": \"\"}]\n"
        "```\n\n"
        "待翻译字幕 JSON：\n"
        "```json\n"
        f"{json.dumps(items, ensure_ascii=False, indent=2)}\n"
        "```\n"
    )
    if out_path is not None:
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(rules, encoding="utf-8")
    return rules


def _extract_json_array(text: str) -> list[dict] | None:
    # 1) Prefer fenced ```json ... ``` blocks
    for m in _FENCED_JSON_RE.finditer(text):
        cand = m.group(1).strip()
        try:
            obj = json.loads(cand)
            if isinstance(obj, list):
                return obj
        except Exception:
            continue
    # 2) Fallback: outermost [ ... ] raw JSON array
    start = text.find("[")
    end = text.rfind("]")
    if start != -1 and end > start:
        cand = text[start:end + 1]
        try:
            obj = json.loads(cand)
            if isinstance(obj, list):
                return obj
        except Exception:
            pass
    return None


def parse_web_translation_reply_ex(
    reply_text: str,
    tracks: list[Track],
) -> tuple[dict[str, tuple[str, str]], list[str], set[str]]:
    """Parse AI web reply strictly by track `id`, also returning optional `suspect_ids`."""
    valid_ids = {t.id for t in _translatable_tracks(tracks)}
    mapping: dict[str, tuple[str, str]] = {}
    suspect_ids: set[str] = set()

    arr = _extract_json_array(reply_text or "")
    if arr is not None:
        for item in arr:
            if not isinstance(item, dict):
                continue
            tid = str(item.get("id", "")).strip()
            if tid not in valid_ids:
                continue
            cn = str(item.get("cn", "")).strip()
            note = str(item.get("note", "") or "").strip()
            if cn:
                mapping[tid] = (cn, note)
            if item.get("suspect") is True:
                suspect_ids.add(tid)
    else:
        for m in _LINE_ID_RE.finditer(reply_text or ""):
            tid = (m.group(1) or m.group(2) or "").strip()
            cn = m.group(3).strip()
            if tid in valid_ids and cn:
                mapping[tid] = (cn, "")

    missing = [t.id for t in _translatable_tracks(tracks) if t.id not in mapping]
    return mapping, missing, suspect_ids


def parse_web_translation_reply(
    reply_text: str,
    tracks: list[Track],
) -> tuple[dict[str, tuple[str, str]], list[str]]:
    """Parse AI web reply strictly by track `id`.

    Supports:
    - Fenced ```json [...] ``` array
    - Raw JSON array `[{\"id\": ..., \"cn\": ..., \"note\": ...}]`
    - Fallback numbered lines: `[t_0001] 译文` or `t_0001: 译文`

    Returns (mapping: {id: (cn_text, note)}, missing_ids).
    """
    mapping, missing, _suspects = parse_web_translation_reply_ex(reply_text, tracks)
    return mapping, missing


def apply_web_translations(
    tracks: list[Track],
    reply_text: str,
) -> tuple[list[Track], dict]:
    """Inject web AI translations strictly by `id` into tracks."""
    mapping, missing = parse_web_translation_reply(reply_text, tracks)
    translatable = _translatable_tracks(tracks)
    matched = 0
    for t in tracks:
        if t.id in mapping:
            cn, note = mapping[t.id]
            t.cn_text = cn
            if note:
                t.note = note
            t.translation_source = "web_prompt_pack"
            matched += 1
    return tracks, {
        "matched": matched,
        "total_translatable": len(translatable),
        "missing_ids": missing,
    }
