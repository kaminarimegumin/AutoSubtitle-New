# -*- coding: utf-8 -*-
"""Zero-cost Gemini/Gemma 4 free-tier API translator with strict billing guards,
live model discovery, automatic 429 rollover, and strict 1-to-1 track ID injection.

Security guarantees:
- Never logs or echoes API key values.
- Hard allowlist rejects paid-only, zero-quota, or non-text Gemini models.
- Optional `required_key_suffix` blocks any HTTP call if the loaded key does not match.
- Paid DeepSeek is never invoked silently.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import time
import urllib.parse
from collections import Counter
from pathlib import Path
from typing import Literal

import httpx

from autosub.config.schema import ProjectConfig
from autosub.core.models import Track
from autosub.translate.prompt_pack import (
    _translatable_tracks,
    export_style_bible_prompt,
    export_web_prompt_pack,
    parse_web_translation_reply,
    parse_web_translation_reply_ex,
)

_REPAIR_HIRAGANA_HINT = (
    "【质量复检】以下条目此前译文残留了日语平假名（如 っ/の/て，例如 わわっ!? 必须译为「哇哇!?」不可写成「哇哇っ!?」）、"
    "句尾出现随机乱码英文字母（如 …va）、原样照抄或与邻句重复，请彻底改译为纯地道中文，绝不可保留任何日语平假名或句尾乱码字母。"
)
_STRAY_SOKUON_CN_RE = re.compile(r"っ(?=[!！?？…~～\s]|$)")
_TRAILING_GARBAGE_LATIN_RE = re.compile(r"[\u4e00-\u9fff…！？。、，）】」』]\s*([a-z]{1,4})$")
_SAFE_TRAILING_UNITS = frozenset({"cm", "mm", "km", "kg", "ml", "ms"})


def _has_trailing_garbage_latin(cn_text: str, jp_text: str = "") -> bool:
    """Return True if `cn_text` ends with stray lowercase Latin garbage absent from `jp_text`."""
    m = _TRAILING_GARBAGE_LATIN_RE.search((cn_text or "").strip())
    if not m:
        return False
    tail = m.group(1).lower()
    if tail in _SAFE_TRAILING_UNITS:
        return False
    return tail not in (jp_text or "").lower()

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
ZHIPU_CHAT_URL = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
GTX_URL = "https://translate.googleapis.com/translate_a/single"

_FORBIDDEN_MODEL_TOKENS = (
    "pro",
    "neon",
    "carbon",
    "image",
    "tts",
    "embedding",
    "live",
    "research",
    "lyria",
    "genie",
    "transcribe",
    "computer-use",
    "gemini-2.0-flash",
    "gemini-2-flash",
    "robotics",
    "deepseek",
)

_ALLOWED_FREE_PREFIXES = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3-flash",
    "gemini-2.5-flash-lite",
    "gemini-4-hydrogen",
    "gemini-helium",
    "gemma-4-",
    "gemma-3-",
)


def load_dotenv_keys(env_path: str | Path | None = None) -> dict[str, str]:
    """Load key=value pairs from `.env` merged with `os.environ` without ever logging values."""
    merged: dict[str, str] = {}
    for k, v in os.environ.items():
        s = (v or "").strip()
        if s:
            merged[k] = s
    p = Path(env_path) if env_path is not None else (Path(__file__).resolve().parents[2] / ".env")
    if p.is_file():
        raw = p.read_text(encoding="utf-8-sig", errors="ignore")
        for line in raw.splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            key_name = k.strip()
            val = v.strip().strip('"').strip("'")
            if key_name and val and not merged.get(key_name):
                merged[key_name] = val
    return merged


def is_allowed_free_gemini_model(model_id: str) -> bool:
    """Return True ONLY for verified free-tier Gemini/Gemma text generation models."""
    m = (model_id or "").strip().lower()
    if m.startswith("models/"):
        m = m[len("models/"):]
    if not m:
        return False
    for bad in _FORBIDDEN_MODEL_TOKENS:
        if bad in m:
            return False
    return any(m == pfx or m.startswith(pfx) for pfx in _ALLOWED_FREE_PREFIXES)


def discover_gemini_models(
    api_key: str,
    client: httpx.Client | None = None,
    timeout: float = 12.0,
) -> list[str]:
    """Metadata-only GET /v1beta/models (0 tokens, never billed)."""
    url = f"{GEMINI_API_BASE}/models?pageSize=200"
    headers = {"x-goog-api-key": api_key}
    own_client = client is None
    cli = client or httpx.Client(timeout=timeout)
    try:
        resp = cli.get(url, headers=headers, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
    finally:
        if own_client:
            cli.close()
    out: list[str] = []
    for item in data.get("models", []):
        methods = item.get("supportedGenerationMethods", [])
        if "generateContent" not in methods:
            continue
        name = str(item.get("name", "")).strip()
        if name.startswith("models/"):
            name = name[len("models/"):]
        if name:
            out.append(name)
    return out


def resolve_free_gemini_chain(
    requested_chain: list[str],
    available_models: list[str] | None = None,
) -> list[str]:
    """Filter strictly through the free allowlist and optionally map to exact live server IDs."""
    clean_req = [m.strip().removeprefix("models/") for m in requested_chain if m and m.strip()]
    safe_req = [m for m in clean_req if is_allowed_free_gemini_model(m)]
    if available_models is None:
        seen: set[str] = set()
        return [m for m in safe_req if not (m in seen or seen.add(m))]  # type: ignore[func-returns-value]

    safe_avail = [m.strip().removeprefix("models/") for m in available_models if is_allowed_free_gemini_model(m)]
    avail_set = {m.lower(): m for m in safe_avail}
    resolved: list[str] = []
    seen_r: set[str] = set()
    for req in safe_req:
        rl = req.lower()
        picked: str | None = None
        if rl in avail_set:
            picked = avail_set[rl]
        else:
            # Prefer shortest exact prefix match (e.g. gemini-3.1-flash-lite -> gemini-3.1-flash-lite-preview)
            stem = rl.removesuffix("-it")
            cands = [m for m in safe_avail if m.lower().startswith(rl) or m.lower().startswith(stem)]
            if cands:
                cands.sort(key=lambda s: (len(s), s))
                picked = cands[0]
        if picked and picked not in seen_r:
            resolved.append(picked)
            seen_r.add(picked)
    return resolved


def _polish_cn_text(cn: str, kind: str) -> str:
    txt = (cn or "").strip().replace("\r\n", "\n").replace("\n", "\\N")
    # Strip leaked LLM meta-commentary notes (e.g. "（注：此条对应原片逻辑，修正asr误读）")
    txt = _META_NOTE_RE.sub("", txt)
    # Clean accidental literal " / " separators echoed from prompts
    if " / " in txt:
        txt = txt.replace(" / ", "\\N")
    while "\\N\\N" in txt:
        txt = txt.replace("\\N\\N", "\\N")
    txt = txt.strip()
    # Collapse unnecessary \N inside very short single-clause dialogue phrases (e.g. 来\N茄子 -> 来茄子)
    if kind == "dialogue" and "\\N" in txt:
        plain = txt.replace("\\N", "").strip()
        parts = [p.strip() for p in txt.split("\\N") if p.strip()]
        if len(plain) <= 5 and not any(ch in plain for ch in ("？", "?", "！", "!", "…", "—")):
            if len(parts) == 2 and all(len(p) <= 3 for p in parts):
                txt = "".join(parts)
    if kind == "dialogue" and txt.endswith("。") and not (txt.endswith("……") or txt.endswith("。。。")):
        txt = txt[:-1].rstrip()
    return txt


def _extract_gemini_text(payload: dict) -> str:
    cands = payload.get("candidates") or []
    if not cands:
        return ""
    parts = (cands[0].get("content") or {}).get("parts") or []
    visible = [
        str(p.get("text", ""))
        for p in parts
        if isinstance(p, dict) and p.get("text") and not p.get("thought")
    ]
    if visible:
        return "\n".join(visible).strip()
    return "\n".join(str(p.get("text", "")) for p in parts if isinstance(p, dict) and p.get("text")).strip()


def _parse_json_object(text: str) -> dict | None:
    s = (text or "").strip()
    if not s:
        return None
    if "```" in s:
        m = re.search(r"```(?:json)?\s*([\s\S]*?)```", s, re.IGNORECASE)
        if m:
            s = m.group(1).strip()
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except (ValueError, json.JSONDecodeError):
        pass
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(s[start:end + 1])
            if isinstance(obj, dict):
                return obj
        except (ValueError, json.JSONDecodeError):
            return None
    return None


def _call_gemini_once(
    cli: httpx.Client,
    api_key: str,
    model_id: str,
    prompt: str,
    timeout_sec: float,
    *,
    max_output_tokens: int = 8192,
    temperature: float = 0.2,
    use_json_mime: bool = False,
) -> tuple[bool, int | None, str, str]:
    """Return (ok, http_status, text, err_reason). Never includes api_key in err_reason."""
    if not is_allowed_free_gemini_model(model_id):
        return False, None, "", f"blocked_non_free_model:{model_id}"
    url = f"{GEMINI_API_BASE}/models/{model_id}:generateContent"
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    is_gemma = model_id.strip().lower().startswith("gemma-")
    eff_json_mime = bool(use_json_mime and not is_gemma)

    def _send(with_mime: bool) -> tuple[bool, int | None, str, str]:
        gen_cfg: dict = {
            "temperature": temperature,
            "maxOutputTokens": max_output_tokens,
        }
        if with_mime:
            gen_cfg["responseMimeType"] = "application/json"
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": gen_cfg,
        }
        try:
            resp = cli.post(url, headers=headers, json=body, timeout=timeout_sec)
        except httpx.TimeoutException:
            return False, None, "", "timeout"
        except Exception as exc:
            return False, None, "", f"network_error:{type(exc).__name__}"

        if resp.status_code != 200:
            msg = ""
            try:
                err = resp.json().get("error") or {}
                msg = str(err.get("message", ""))[:180]
            except Exception:
                msg = resp.text[:180]
            return False, resp.status_code, "", msg or f"http_{resp.status_code}"

        try:
            data = resp.json()
        except Exception:
            return False, 200, "", "invalid_json_response"
        text = _extract_gemini_text(data)
        if not text:
            return False, 200, "", "empty_candidate_text"
        return True, 200, text, ""

    ok, status, text, reason = _send(eff_json_mime)
    if (not ok) and eff_json_mime and status == 400:
        return _send(False)
    return ok, status, text, reason


_HIRA_RE = re.compile(r"[\u3040-\u309f\u30c3]")
_KATA_TERM_RE = re.compile(r"[\u30a1-\u30f6\u30fc]{3,}")
_BRACKET_TITLE_RE = re.compile(r"『([^』]{2,18})』")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_META_NOTE_RE = re.compile(
    r"[（(]\s*(?:注|备注|说明|修正|译注)\s*[:：][^）)]*(?:asr|ASR|原片|误读|逻辑|校对|原文)[^）)]*[）)]"
)
_JP_ONLY_KANJI_RE = re.compile(r"(?:好評配信|配信中|絶賛発売|事前登録)")


def _norm_cmp(s: str) -> str:
    return "".join(ch for ch in (s or "") if ch.isalnum())


def _cjk_chars(s: str) -> set[str]:
    return set(_CJK_RE.findall(s or ""))


def _collect_recurring_terms(tracks: list[Track], existing_glossary: dict[str, str] | None = None) -> list[str]:
    """Find katakana names and bracketed titles appearing >=2 times across the video not in glossary."""
    known = set((existing_glossary or {}).keys())
    cnt: Counter[str] = Counter()
    for t in tracks:
        txt = t.jp_text or ""
        for m in _BRACKET_TITLE_RE.finditer(txt):
            term = f"『{m.group(1)}』"
            if term not in known and m.group(1) not in known:
                cnt[term] += 1
        for m in _KATA_TERM_RE.finditer(txt):
            term = m.group(0).strip("ー")
            if len(term) >= 3 and term not in known:
                cnt[term] += 1
    return [term for term, c in cnt.most_common(40) if c >= 2]


def _detect_batch_shift(batch: list[Track], mapping: dict[str, tuple[str, str]]) -> bool:
    """Detect off-by-one forward line shift inside a translated batch (including short 3-5 line batches)."""
    if len(batch) < 3 or not mapping:
        return False
    missing_tail = sum(1 for t in batch[-3:] if t.id not in mapping)
    missing_tot = sum(1 for t in batch if t.id not in mapping)
    bleed_pairs = 0
    for i in range(len(batch) - 1):
        t_cur, t_nxt = batch[i], batch[i + 1]
        if t_cur.id not in mapping:
            continue
        cn_cur = mapping[t_cur.id][0]
        jp_cur_cjk = _cjk_chars(t_cur.jp_text)
        jp_nxt_cjk = _cjk_chars(t_nxt.jp_text)
        cn_cur_cjk = _cjk_chars(cn_cur)
        # Forward bleed: >=2 kanji from jp[i+1] appear in cn[i] without appearing in jp[i]
        bleed = (jp_nxt_cjk & cn_cur_cjk) - jp_cur_cjk
        if len(bleed) >= 2:
            bleed_pairs += 1
    if 1 <= missing_tot <= 3 and missing_tail >= 1 and bleed_pairs >= 1:
        return True
    return len(batch) >= 6 and bleed_pairs >= 2


def _find_quality_defects(batch: list[Track], mapping: dict[str, tuple[str, str]]) -> list[Track]:
    """Return tracks whose translation is verbatim JP, retains hiragana, or duplicates its neighbor."""
    defects: list[Track] = []
    seen_ids: set[str] = set()
    prev_jp_n = ""
    prev2_jp_n = ""
    prev_cn_n = ""
    prev_cn_raw = ""
    for t in batch:
        if t.id not in mapping:
            prev2_jp_n = prev_jp_n
            prev_jp_n = _norm_cmp(t.jp_text)
            prev_cn_n = ""
            prev_cn_raw = ""
            continue
        cn_raw = mapping[t.id][0] or ""
        cn_n = _norm_cmp(cn_raw)
        jp_n = _norm_cmp(t.jp_text)
        has_hira_jp = bool(_HIRA_RE.search(t.jp_text or ""))
        kata_n = sum(1 for ch in (t.jp_text or "") if "\u30a1" <= ch <= "\u30f6")
        is_verbatim = bool(
            jp_n
            and cn_n == jp_n
            and (has_hira_jp or kata_n >= 2 or bool(_JP_ONLY_KANJI_RE.search(cn_raw)))
        )
        has_residual_hira = bool(_HIRA_RE.search(cn_raw))
        has_meta_note = bool(_META_NOTE_RE.search(cn_raw))
        has_trailing_garbage = _has_trailing_garbage_latin(cn_raw, t.jp_text)
        is_adj_dup = False
        if prev_cn_n and cn_n == prev_cn_n and len(cn_n) >= 4 and jp_n != prev_jp_n:
            is_legit_echo = False
            if (
                cn_raw.rstrip().endswith(("?", "？"))
                and (t.jp_text or "").rstrip().endswith(("?", "？"))
                and not prev_cn_raw.rstrip().endswith(("?", "？"))
                and len(cn_n) <= 10
            ):
                is_legit_echo = True
            else:
                for ref_jp in (prev_jp_n, prev2_jp_n):
                    if ref_jp and jp_n:
                        lcs = difflib.SequenceMatcher(None, jp_n, ref_jp).find_longest_match(
                            0, len(jp_n), 0, len(ref_jp),
                        ).size
                        if lcs >= max(4, int(0.55 * min(len(jp_n), len(ref_jp)))):
                            is_legit_echo = True
                            break
            is_adj_dup = not is_legit_echo
        if (is_verbatim or has_residual_hira or has_meta_note or has_trailing_garbage or is_adj_dup) and t.id not in seen_ids:
            defects.append(t)
            seen_ids.add(t.id)
        prev2_jp_n = prev_jp_n
        prev_jp_n = jp_n
        prev_cn_n = cn_n
        prev_cn_raw = cn_raw
    return defects


def _extract_style_bible(
    cli: httpx.Client,
    api_key: str,
    chain: list[str],
    tracks: list[Track],
    cfg: ProjectConfig,
    timeout_sec: float,
    attempts: list[dict],
    models_used: list[str],
) -> dict | None:
    """Stage 1: extract compact whole-episode style bible JSON (silently degrades to None)."""
    prompt = export_style_bible_prompt(tracks, cfg)
    eff_timeout = max(45.0, float(timeout_sec))
    for model_id in chain:
        t0 = time.perf_counter()
        ok, status, text, reason = _call_gemini_once(
            cli,
            api_key,
            model_id,
            prompt,
            eff_timeout,
            max_output_tokens=4096,
            temperature=0.1,
            use_json_mime=True,
        )
        ms = int(round((time.perf_counter() - t0) * 1000))
        rec = {
            "model": model_id,
            "stage": "style_bible",
            "status": status,
            "elapsed_ms": ms,
            "ok": ok,
            "reason": reason,
            "batch_size": len(tracks),
        }
        attempts.append(rec)
        if not ok:
            continue
        obj = _parse_json_object(text)
        if obj is None:
            rec["ok"] = False
            rec["reason"] = "unparseable_style_bible"
            continue
        clean: dict = {}
        if isinstance(obj.get("tone"), str) and obj["tone"].strip():
            clean["tone"] = obj["tone"].strip()[:120]
        if isinstance(obj.get("characters"), dict):
            clean["characters"] = obj["characters"]
        if isinstance(obj.get("extra_glossary"), dict):
            clean["extra_glossary"] = dict(list(obj["extra_glossary"].items())[:15])
        if isinstance(obj.get("cross_line_groups"), list):
            groups = [
                [str(x).strip() for x in g if str(x).strip()]
                for g in obj["cross_line_groups"]
                if isinstance(g, list) and len(g) >= 2
            ]
            if groups:
                clean["cross_line_groups"] = groups[:12]
        if model_id not in models_used:
            models_used.append(model_id)
        return clean or None
    return None


def _translate_batch_gemini_chain(
    cli: httpx.Client,
    api_key: str,
    chain: list[str],
    batch: list[Track],
    cfg: ProjectConfig,
    timeout_sec: float,
    attempts: list[dict],
    models_used: list[str],
    term_refs: list[tuple[str, str, str]] | None = None,
    allow_suspect_flag: bool = False,
    repair_hint: str = "",
    suspect_out: set[str] | None = None,
    style_bible: dict | None = None,
    context_before: list[Track] | None = None,
    context_after: list[Track] | None = None,
    context_cn_map: dict[str, str] | None = None,
    cross_line_groups: list[list[str]] | None = None,
    max_output_tokens: int = 8192,
    temperature: float = 0.2,
    use_json_mime: bool = False,
) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    """Run one batch with immediate 429/error rollover across `chain`.

    Returns (mapping: {id: (cn, note)}, source_by_id: {id: 'gemini_free:<model>'}).
    """
    prompt = export_web_prompt_pack(
        batch,
        cfg,
        term_refs=term_refs,
        allow_suspect_flag=allow_suspect_flag,
        repair_hint=repair_hint,
        style_bible=style_bible,
        context_before=context_before,
        context_after=context_after,
        context_cn_map=context_cn_map,
        cross_line_groups=cross_line_groups,
    )
    for model_id in chain:
        t0 = time.perf_counter()
        ok, status, text, reason = _call_gemini_once(
            cli,
            api_key,
            model_id,
            prompt,
            timeout_sec,
            max_output_tokens=max_output_tokens,
            temperature=temperature,
            use_json_mime=use_json_mime,
        )
        ms = int(round((time.perf_counter() - t0) * 1000))
        rec = {"model": model_id, "status": status, "elapsed_ms": ms, "ok": ok, "reason": reason, "batch_size": len(batch)}
        attempts.append(rec)
        if not ok:
            # Immediate rollover on 429/503/404/400/timeout — never spin in a retry loop!
            continue
        mapping, _missing, batch_suspects = parse_web_translation_reply_ex(text, batch)
        if not mapping:
            rec["ok"] = False
            rec["reason"] = "unparseable_reply"
            continue
        if suspect_out is not None and batch_suspects:
            suspect_out.update(batch_suspects)
        if model_id not in models_used:
            models_used.append(model_id)
        src_map = {tid: f"gemini_free:{model_id}" for tid in mapping}
        return mapping, src_map
    return {}, {}


def _call_zhipu_batch(
    cli: httpx.Client,
    zhipu_key: str,
    batch: list[Track],
    cfg: ProjectConfig,
    timeout_sec: float,
    attempts: list[dict],
) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    prompt = export_web_prompt_pack(batch, cfg)
    headers = {"Authorization": f"Bearer {zhipu_key}", "Content-Type": "application/json"}
    for model_id in ("glm-4.7-flash", "glm-4-flash"):
        t0 = time.perf_counter()
        try:
            resp = cli.post(
                ZHIPU_CHAT_URL,
                headers=headers,
                json={"model": model_id, "messages": [{"role": "user", "content": prompt}], "temperature": 0.2},
                timeout=timeout_sec,
            )
            ms = int(round((time.perf_counter() - t0) * 1000))
            if resp.status_code == 200:
                content = resp.json()["choices"][0]["message"]["content"]
                mapping, _ = parse_web_translation_reply(content, batch)
                attempts.append({"model": model_id, "status": 200, "elapsed_ms": ms, "ok": bool(mapping), "reason": ""})
                if mapping:
                    return mapping, {tid: f"zhipu_free:{model_id}" for tid in mapping}
            else:
                attempts.append({"model": model_id, "status": resp.status_code, "elapsed_ms": ms, "ok": False, "reason": resp.text[:160]})
        except Exception as exc:
            attempts.append({"model": model_id, "status": None, "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)), "ok": False, "reason": type(exc).__name__})
    return {}, {}


def _call_gtx_lines(
    cli: httpx.Client,
    tracks: list[Track],
    timeout_sec: float,
    attempts: list[dict],
) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    mapping: dict[str, tuple[str, str]] = {}
    t0 = time.perf_counter()
    for t in tracks:
        q = t.jp_text.replace("\\N", "\n").strip()
        if not q:
            continue
        url = f"{GTX_URL}?client=gtx&sl=ja&tl=zh-CN&dt=t&q={urllib.parse.quote(q)}"
        try:
            r = cli.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=min(10.0, timeout_sec))
            if r.status_code == 200:
                segs = r.json()[0]
                cn = "".join(str(seg[0]) for seg in segs if seg and seg[0]).strip()
                if cn:
                    mapping[t.id] = (cn, "")
        except Exception:
            continue
    attempts.append({
        "model": "google_gtx_free",
        "status": 200 if mapping else None,
        "elapsed_ms": int(round((time.perf_counter() - t0) * 1000)),
        "ok": bool(mapping),
        "reason": "" if mapping else "gtx_empty",
    })
    return mapping, {tid: "gtx_free" for tid in mapping}


def translate_tracks(
    tracks: list[Track],
    cfg: ProjectConfig,
    *,
    provider: Literal["gemini_free", "auto", "gtx"] = "gemini_free",
    env_path: str | Path | None = None,
    api_key: str | None = None,
    required_key_suffix: str | None = None,
    discover_models: bool = True,
    timeout_sec: float = 25.0,
    http_client: httpx.Client | None = None,
) -> tuple[list[Track], dict]:
    """Translate timed tracks strictly by `id` without touching timings or colors."""
    t_start = time.perf_counter()
    translatable = _translatable_tracks(tracks)
    keys = load_dotenv_keys(env_path)
    gkey = (api_key if api_key is not None else keys.get("GEMINI_API_KEY", "")).strip()

    # Hard key-suffix guard BEFORE making ANY HTTP request (prevents calling a Tier-1 paid key!)
    if required_key_suffix:
        if not gkey or not gkey.endswith(required_key_suffix):
            actual_tail = f"...{gkey[-4:]}" if len(gkey) >= 4 else "EMPTY"
            raise PermissionError(
                f"Refusing to send requests: expected GEMINI_API_KEY ending in '...{required_key_suffix}', got {actual_tail}."
            )

    if provider == "gemini_free" and not gkey:
        raise ValueError("GEMINI_API_KEY is missing (check .env).")

    attempts: list[dict] = []
    models_used: list[str] = []
    chain: list[str] = []
    all_mapping: dict[str, tuple[str, str]] = {}
    all_sources: dict[str, str] = {}
    suspect_ids: set[str] = set()
    style_bible: dict | None = None
    eff_bsize = max(1, int(cfg.translation.batch_size or 56))

    own_client = http_client is None
    cli = http_client or httpx.Client(timeout=max(60.0, timeout_sec))
    try:
        if provider in ("gemini_free", "auto") and gkey:
            requested = [cfg.translation.primary_model] + list(cfg.translation.fallback_models)
            avail: list[str] | None = None
            if discover_models:
                try:
                    avail = discover_gemini_models(gkey, client=cli, timeout=min(15.0, timeout_sec))
                except Exception as exc:
                    attempts.append({"model": "models.list", "status": None, "elapsed_ms": 0, "ok": False, "reason": type(exc).__name__})
                    avail = None
            chain = resolve_free_gemini_chain(requested, available_models=avail)
            if not chain:
                raise RuntimeError("No allowed free-tier Gemini/Gemma models matched the requested chain.")

            cfg_bsize = max(1, int(cfg.translation.batch_size or 56))
            if cfg_bsize >= 40:
                if len(translatable) <= 80:
                    eff_bsize = max(1, len(translatable))
                    use_bible = False
                    use_ctx_win = False
                else:
                    eff_bsize = cfg_bsize
                    use_bible = True
                    use_ctx_win = True
                max_out_tokens = 16384
                eff_timeout = max(60.0, float(timeout_sec))
            else:
                eff_bsize = cfg_bsize
                use_bible = False
                use_ctx_win = (cfg_bsize >= 16)
                max_out_tokens = 8192
                eff_timeout = max(30.0, float(timeout_sec))

            cross_groups: list[list[str]] = []
            if use_bible:
                style_bible = _extract_style_bible(
                    cli, gkey, chain, translatable, cfg, timeout_sec, attempts, models_used,
                )
                if style_bible and isinstance(style_bible.get("cross_line_groups"), list):
                    cross_groups = [
                        g for g in style_bible["cross_line_groups"]
                        if isinstance(g, list) and len(g) >= 2
                    ]

            recurring_terms = _collect_recurring_terms(translatable, cfg.translation.glossary)
            term_examples: dict[str, tuple[str, str]] = {}

            def _refs_for_batch(b: list[Track]) -> list[tuple[str, str, str]]:
                refs: list[tuple[str, str, str]] = []
                for term in recurring_terms:
                    if term not in term_examples:
                        continue
                    if any(term in (t.jp_text or "") for t in b):
                        jp_s, cn_s = term_examples[term]
                        refs.append((term, jp_s, cn_s))
                    if len(refs) >= 12:
                        break
                return refs

            def _record_terms(b: list[Track], mp: dict[str, tuple[str, str]]) -> None:
                for t in b:
                    if t.id not in mp:
                        continue
                    raw_val = (mp[t.id][0] or "").strip()
                    if _META_NOTE_RE.search(raw_val):
                        continue
                    cn_val = _polish_cn_text(raw_val, t.kind)
                    if (
                        not cn_val
                        or _HIRA_RE.search(cn_val)
                        or _norm_cmp(cn_val) == _norm_cmp(t.jp_text)
                    ):
                        continue
                    for term in recurring_terms:
                        if term in term_examples:
                            continue
                        if term in (t.jp_text or ""):
                            term_examples[term] = (t.jp_text.replace("\\N", " ").strip(), cn_val.replace("\\N", " ").strip())

            for i in range(0, len(translatable), eff_bsize):
                end = min(len(translatable), i + eff_bsize)
                batch = translatable[i:end]
                refs = _refs_for_batch(batch)
                ctx_b = translatable[max(0, i - 2):i] if use_ctx_win else None
                ctx_a = translatable[end:min(len(translatable), end + 2)] if use_ctx_win else None
                ctx_cn = (
                    {
                        t.id: _polish_cn_text(all_mapping[t.id][0], t.kind)
                        for t in (ctx_b or [])
                        if t.id in all_mapping
                    }
                    if use_ctx_win
                    else None
                )
                batch_ids = {t.id for t in batch}
                rel_groups = [g for g in cross_groups if any(tid in batch_ids for tid in g)] if cross_groups else None
                mp, sm = _translate_batch_gemini_chain(
                    cli, gkey, chain, batch, cfg, eff_timeout, attempts, models_used,
                    term_refs=refs,
                    allow_suspect_flag=True,
                    suspect_out=suspect_ids,
                    style_bible=style_bible,
                    context_before=ctx_b,
                    context_after=ctx_a,
                    context_cn_map=ctx_cn,
                    cross_line_groups=rel_groups,
                    max_output_tokens=max_out_tokens,
                    temperature=0.1,
                    use_json_mime=True,
                )
                # Off-by-one shift guard: discard shifted batch and split strictly smaller (down to 1-line chunks)
                if _detect_batch_shift(batch, mp):
                    mp, sm = {}, {}
                    chunk_sz = 1 if len(batch) <= 4 else (4 if len(batch) <= 8 else 8)
                    for j in range(0, len(batch), chunk_sz):
                        sub = batch[j:j + chunk_sz]
                        smp, ssm = _translate_batch_gemini_chain(
                            cli, gkey, chain, sub, cfg, eff_timeout, attempts, models_used,
                            term_refs=_refs_for_batch(sub),
                            style_bible=style_bible,
                            max_output_tokens=max_out_tokens,
                            temperature=0.1,
                            use_json_mime=True,
                        )
                        if len(sub) >= 3 and _detect_batch_shift(sub, smp):
                            smp, ssm = {}, {}
                            for one in sub:
                                omp, osm = _translate_batch_gemini_chain(
                                    cli, gkey, chain, [one], cfg, eff_timeout, attempts, models_used,
                                    term_refs=_refs_for_batch([one]),
                                    style_bible=style_bible,
                                    max_output_tokens=2048,
                                    temperature=0.1,
                                    use_json_mime=True,
                                )
                                smp.update(omp)
                                ssm.update(osm)
                        mp.update(smp)
                        sm.update(ssm)
                        _record_terms(sub, smp)
                all_mapping.update(mp)
                all_sources.update(sm)
                # Targeted repair: if whole batch failed, split in half once; else retry only missing IDs
                missing_batch = [t for t in batch if t.id not in all_mapping]
                if missing_batch:
                    if len(missing_batch) == len(batch) and len(batch) > 10:
                        mid = len(batch) // 2
                        for sub in (batch[:mid], batch[mid:]):
                            rmp, rsm = _translate_batch_gemini_chain(
                                cli, gkey, chain, sub, cfg, eff_timeout, attempts, models_used,
                                term_refs=_refs_for_batch(sub),
                                style_bible=style_bible,
                                max_output_tokens=max_out_tokens,
                                temperature=0.1,
                                use_json_mime=True,
                            )
                            all_mapping.update(rmp)
                            all_sources.update(rsm)
                    elif len(missing_batch) < len(batch):
                        rmp, rsm = _translate_batch_gemini_chain(
                            cli, gkey, chain, missing_batch, cfg, eff_timeout, attempts, models_used,
                            term_refs=_refs_for_batch(missing_batch),
                            style_bible=style_bible,
                            max_output_tokens=max_out_tokens,
                            temperature=0.1,
                            use_json_mime=True,
                        )
                        all_mapping.update(rmp)
                        all_sources.update(rsm)
                # Quality defect repair (1 pass): verbatim JP, residual hiragana, trailing garbage Latin, or adjacent dup
                defects = _find_quality_defects(batch, all_mapping)
                if defects:
                    dmp, dsm = _translate_batch_gemini_chain(
                        cli, gkey, chain, defects, cfg, eff_timeout, attempts, models_used,
                        term_refs=_refs_for_batch(defects),
                        repair_hint=_REPAIR_HIRAGANA_HINT,
                        style_bible=style_bible,
                        max_output_tokens=max_out_tokens,
                        temperature=0.1,
                        use_json_mime=True,
                    )
                    for dt in defects:
                        if dt.id not in dmp:
                            continue
                        new_cn = dmp[dt.id][0] or ""
                        old_cn = all_mapping.get(dt.id, ("", ""))[0] or ""
                        old_bad = bool(
                            _HIRA_RE.search(old_cn)
                            or _META_NOTE_RE.search(old_cn)
                            or _has_trailing_garbage_latin(old_cn, dt.jp_text)
                            or _norm_cmp(old_cn) == _norm_cmp(dt.jp_text)
                        )
                        new_bad = bool(
                            _HIRA_RE.search(new_cn)
                            or _META_NOTE_RE.search(new_cn)
                            or _has_trailing_garbage_latin(new_cn, dt.jp_text)
                            or _norm_cmp(new_cn) == _norm_cmp(dt.jp_text)
                        )
                        if (not new_bad) or (old_bad and new_cn != old_cn):
                            all_mapping[dt.id] = dmp[dt.id]
                            all_sources[dt.id] = dsm[dt.id]
                    # Narrow post-retry sanitizer: strip stray trailing/pre-punct `っ` (e.g. 哇哇っ!?)
                    # ONLY when doing so removes every hiragana character from `cn`.
                    for dt in defects:
                        cur_cn, cur_note = all_mapping.get(dt.id, ("", ""))
                        if cur_cn and "っ" in cur_cn:
                            cleaned_cn = _STRAY_SOKUON_CN_RE.sub("", cur_cn)
                            if cleaned_cn and not _HIRA_RE.search(cleaned_cn):
                                all_mapping[dt.id] = (cleaned_cn, cur_note)
                _record_terms(batch, all_mapping)

        # Optional free fallbacks ONLY when provider == "auto" (NEVER in strict "gemini_free" mode)
        if provider == "auto":
            remaining = [t for t in translatable if t.id not in all_mapping]
            zkey = keys.get("ZHIPU_API_KEY", "").strip()
            if remaining and cfg.translation.enable_glm_free and zkey:
                zmp, zsm = _call_zhipu_batch(cli, zkey, remaining, cfg, timeout_sec, attempts)
                all_mapping.update(zmp)
                all_sources.update(zsm)
                if zsm:
                    models_used.extend(sorted(set(zsm.values())))
                remaining = [t for t in translatable if t.id not in all_mapping]
            if remaining and cfg.translation.enable_gtx_fallback:
                gmp, gsm = _call_gtx_lines(cli, remaining, timeout_sec, attempts)
                all_mapping.update(gmp)
                all_sources.update(gsm)
                if gsm and "gtx_free" not in models_used:
                    models_used.append("gtx_free")
        elif provider == "gtx":
            gmp, gsm = _call_gtx_lines(cli, translatable, timeout_sec, attempts)
            all_mapping.update(gmp)
            all_sources.update(gsm)
            if gsm:
                models_used.append("gtx_free")
    finally:
        if own_client:
            cli.close()

    matched = 0
    for t in tracks:
        if t.id in all_mapping:
            raw_cn, note = all_mapping[t.id]
            polished = _polish_cn_text(raw_cn, t.kind)
            if not polished:
                continue
            t.cn_text = polished
            if note:
                t.note = note
            t.translation_source = all_sources.get(t.id, provider)
            matched += 1

    quality_gate = evaluate_translation_gate(tracks)
    missing_ids = quality_gate["missing_ids"]
    models_tried = list(dict.fromkeys(a["model"] for a in attempts if a.get("model") != "models.list"))
    telemetry = {
        "provider": provider,
        "key_tail": f"...{gkey[-4:]}" if len(gkey) >= 4 else "EMPTY",
        "resolved_chain": chain,
        "models_tried": models_tried,
        "models_used": models_used,
        "matched": matched,
        "total_translatable": len(translatable),
        "missing_ids": missing_ids,
        "suspect_ids": sorted(suspect_ids),
        "style_bible": style_bible,
        "batch_size_used": eff_bsize,
        "quality_gate": quality_gate,
        "elapsed_sec": round(time.perf_counter() - t_start, 2),
        "attempts": attempts,
    }
    return tracks, telemetry


def evaluate_translation_gate(tracks: list[Track]) -> dict:
    """Single source of truth for final delivery gate (complete iff 0 missing AND 0 defects)."""
    translatable = _translatable_tracks(tracks)
    missing_ids = [t.id for t in translatable if not t.cn_text.strip()]
    final_map = {t.id: (t.cn_text, t.note) for t in translatable if t.cn_text.strip()}
    defect_ids = [t.id for t in _find_quality_defects(translatable, final_map)]
    passed = (len(missing_ids) == 0 and len(defect_ids) == 0)
    return {
        "passed": passed,
        "status": "complete" if passed else "draft",
        "missing_count": len(missing_ids),
        "missing_ids": missing_ids,
        "defect_ids": defect_ids,
    }
