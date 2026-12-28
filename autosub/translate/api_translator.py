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

import os
import time
import urllib.parse
from pathlib import Path
from typing import Literal

import httpx

from autosub.config.schema import ProjectConfig
from autosub.core.models import Track
from autosub.translate.prompt_pack import (
    _translatable_tracks,
    export_web_prompt_pack,
    parse_web_translation_reply,
)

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
    return "\n".join(str(p.get("text", "")) for p in parts if isinstance(p, dict) and p.get("text")).strip()


def _call_gemini_once(
    cli: httpx.Client,
    api_key: str,
    model_id: str,
    prompt: str,
    timeout_sec: float,
) -> tuple[bool, int | None, str, str]:
    """Return (ok, http_status, text, err_reason). Never includes api_key in err_reason."""
    if not is_allowed_free_gemini_model(model_id):
        return False, None, "", f"blocked_non_free_model:{model_id}"
    url = f"{GEMINI_API_BASE}/models/{model_id}:generateContent"
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 4096},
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


def _translate_batch_gemini_chain(
    cli: httpx.Client,
    api_key: str,
    chain: list[str],
    batch: list[Track],
    cfg: ProjectConfig,
    timeout_sec: float,
    attempts: list[dict],
    models_used: list[str],
) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    """Run one batch with immediate 429/error rollover across `chain`.

    Returns (mapping: {id: (cn, note)}, source_by_id: {id: 'gemini_free:<model>'}).
    """
    prompt = export_web_prompt_pack(batch, cfg)
    for model_id in chain:
        t0 = time.perf_counter()
        ok, status, text, reason = _call_gemini_once(cli, api_key, model_id, prompt, timeout_sec)
        ms = int(round((time.perf_counter() - t0) * 1000))
        rec = {"model": model_id, "status": status, "elapsed_ms": ms, "ok": ok, "reason": reason, "batch_size": len(batch)}
        attempts.append(rec)
        if not ok:
            # Immediate rollover on 429/503/404/400/timeout — never spin in a retry loop!
            continue
        mapping, _missing = parse_web_translation_reply(text, batch)
        if not mapping:
            rec["ok"] = False
            rec["reason"] = "unparseable_reply"
            continue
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

    own_client = http_client is None
    cli = http_client or httpx.Client(timeout=timeout_sec)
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

            bsize = max(1, int(cfg.translation.batch_size or 25))
            for i in range(0, len(translatable), bsize):
                batch = translatable[i:i + bsize]
                mp, sm = _translate_batch_gemini_chain(
                    cli, gkey, chain, batch, cfg, timeout_sec, attempts, models_used,
                )
                all_mapping.update(mp)
                all_sources.update(sm)
                # Targeted repair: if whole batch failed, split in half once; else retry only missing IDs
                missing_batch = [t for t in batch if t.id not in all_mapping]
                if missing_batch:
                    if len(missing_batch) == len(batch) and len(batch) > 10:
                        mid = len(batch) // 2
                        for sub in (batch[:mid], batch[mid:]):
                            rmp, rsm = _translate_batch_gemini_chain(
                                cli, gkey, chain, sub, cfg, timeout_sec, attempts, models_used,
                            )
                            all_mapping.update(rmp)
                            all_sources.update(rsm)
                    elif len(missing_batch) < len(batch):
                        rmp, rsm = _translate_batch_gemini_chain(
                            cli, gkey, chain, missing_batch, cfg, timeout_sec, attempts, models_used,
                        )
                        all_mapping.update(rmp)
                        all_sources.update(rsm)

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
            t.cn_text = _polish_cn_text(raw_cn, t.kind)
            if note:
                t.note = note
            t.translation_source = all_sources.get(t.id, provider)
            matched += 1

    missing_ids = [t.id for t in translatable if t.id not in all_mapping]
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
        "elapsed_sec": round(time.perf_counter() - t_start, 2),
        "attempts": attempts,
    }
    return tracks, telemetry
