# -*- coding: utf-8 -*-
"""Profile loader, orientation-universal merging, alias compatibility, and UI CRUD helpers."""
from __future__ import annotations

import copy
import dataclasses
import json
import re
from pathlib import Path
from typing import Any, Literal

from autosub.config.schema import (
    ClassifierConfig,
    HueRescueRule,
    OpPhashTemplate,
    OpScriptLine,
    OpTemplate,
    PaletteEntry,
    ProjectConfig,
    StylePreset,
    TimingConfig,
    TransitionDetectorConfig,
    TranslationConfig,
)
from autosub.core.color import rgb_to_ass_bgr

PROFILES_DIR = Path(__file__).resolve().parent / "profiles"

BUILTIN_PROFILES: tuple[str, ...] = ("flag_chan", "parako", "hunxue_wanshiwu", "universal")

_PROFILE_ALIASES: dict[str, tuple[str, Literal["vertical", "horizontal"], dict[str, Any] | None]] = {
    "flag_chan_vertical": ("flag_chan", "vertical", None),
    "parako_vertical_jackblock": (
        "parako",
        "vertical",
        {
            "_legacy_palette_file": "_legacy_parako_palette.json",
            "style_main": {
                "font_size": 62,
                "inner_color": "#202020",
                "inner_bord": 4.0,
                "outer_bord": 11.0,
                "outer_shadow": 0.0,
                "margin_l": 30,
                "margin_r": 30,
                "margin_v": 565,
            },
        },
    ),
    "parako_horizontal_jackblock": ("parako", "horizontal", {"_legacy_palette_file": "_legacy_parako_palette.json"}),
    "generic_vertical_auto": ("universal", "vertical", None),
    "generic_horizontal_auto": ("universal", "horizontal", None),
    "generic_horizontal_white": (
        "universal",
        "horizontal",
        {
            "outline_preset": "classic_white_shadow",
            "color_policy": "monochrome",
            "style_main": {
                "name": "正文#1",
                "font_name": "Source Han Sans CN",
                "font_size": 72,
                "spacing": 1.5,
                "inner_color": "#000000",
                "inner_bord": 2.5,
                "outer_bord": 0.0,
                "shadow": 2.0,
                "margin_l": 80,
                "margin_r": 80,
                "margin_v": 60,
            },
            "style_note": {"font_size": 48, "inner_bord": 3.0, "margin_l": 48, "margin_r": 48, "margin_v": 40},
            "style_title": {"font_name": "Source Han Sans CN", "font_size": 84, "inner_bord": 4.0, "shadow": 2.0, "margin_l": 80, "margin_r": 80, "margin_v": 100},
        },
    ),
}

OUTLINE_PRESETS: dict[str, dict[str, Any]] = {
    "jackblock_default": {
        "vertical": {"inner_color": "#202020", "inner_bord": 4.0, "outer_color": "#FFFFFF", "outer_bord": 11.0, "shadow": 0.0, "white_core_mode": False},
        "horizontal": {"inner_color": "#202020", "inner_bord": 3.0, "outer_color": "#FFFFFF", "outer_bord": 10.0, "shadow": 0.0, "white_core_mode": False},
    },
    "lowe_thin_black": {
        "vertical": {"inner_color": "#101010", "inner_bord": 2.5, "outer_color": "#FFFFFF", "outer_bord": 6.5, "shadow": 0.0, "white_core_mode": False},
        "horizontal": {"inner_color": "#101010", "inner_bord": 2.5, "outer_color": "#FFFFFF", "outer_bord": 6.5, "shadow": 0.0, "white_core_mode": False},
    },
    "painhee_white_core": {
        "vertical": {"inner_color": "#6044EF", "inner_bord": 6.0, "outer_color": "#FFFFFF", "outer_bord": 10.0, "shadow": 0.0, "white_core_mode": True},
        "horizontal": {"inner_color": "#6044EF", "inner_bord": 6.0, "outer_color": "#FFFFFF", "outer_bord": 10.0, "shadow": 0.0, "white_core_mode": True},
    },
    "noir_thick_black": {
        "vertical": {"inner_color": "#000000", "inner_bord": 7.0, "outer_color": "#FFFFFF", "outer_bord": 10.5, "shadow": 0.0, "white_core_mode": False},
        "horizontal": {"inner_color": "#000000", "inner_bord": 7.0, "outer_color": "#FFFFFF", "outer_bord": 10.5, "shadow": 0.0, "white_core_mode": False},
    },
    "classic_white_shadow": {
        "vertical": {"inner_color": "#000000", "inner_bord": 2.5, "outer_color": "#FFFFFF", "outer_bord": 0.0, "shadow": 2.0, "white_core_mode": False},
        "horizontal": {"inner_color": "#000000", "inner_bord": 2.5, "outer_color": "#FFFFFF", "outer_bord": 0.0, "shadow": 2.0, "white_core_mode": False},
    },
}

_SAFE_KEY_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_HEX_RE = re.compile(r"^#?[0-9a-fA-F]{6}$")


def list_profiles() -> list[str]:
    """List unified profile keys with built-ins first in canonical order."""
    if not PROFILES_DIR.exists():
        return []
    found = {p.stem for p in PROFILES_DIR.glob("*.json") if not p.stem.startswith("_")}
    ordered = [k for k in BUILTIN_PROFILES if k in found]
    custom = sorted(k for k in found if k not in BUILTIN_PROFILES)
    return ordered + custom


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _load_raw_profile_dict(path: Path, seen: set[Path] | None = None) -> dict[str, Any]:
    resolved = path.resolve()
    visited = set() if seen is None else set(seen)
    if resolved in visited:
        raise ValueError(f"Circular profile inheritance detected: {resolved}")
    visited.add(resolved)
    data = json.loads(resolved.read_text(encoding="utf-8"))
    parent_key = data.pop("extends", None)
    if parent_key:
        parent_str = str(parent_key)
        p_cand = Path(parent_str)
        if parent_str.lower().endswith(".json") and p_cand.exists():
            parent_path = p_cand
        else:
            parent_path = PROFILES_DIR / f"{parent_str}.json"
        if not parent_path.exists():
            raise FileNotFoundError(f"Parent profile '{parent_str}' not found (extended by {resolved.name})")
        base_data = _load_raw_profile_dict(parent_path, visited)
        data = _deep_merge(base_data, data)
    return data


def _normalize_hex(raw_hex: str) -> str:
    s = str(raw_hex or "").strip()
    if _HEX_RE.match(s):
        return "#" + s.lstrip("#").upper()
    return "#FFFFFF"


def load_profile(
    key: str | Path,
    overrides: dict[str, Any] | None = None,
    orientation: Literal["auto", "vertical", "horizontal"] = "auto",
) -> ProjectConfig:
    requested_key = str(key)
    cand_path = Path(requested_key)
    alias_overrides: dict[str, Any] | None = None
    eff_orient = orientation

    if requested_key.lower().endswith(".json") and cand_path.exists():
        path = cand_path
    elif requested_key in _PROFILE_ALIASES:
        target_key, forced_orient, alias_overrides = _PROFILE_ALIASES[requested_key]
        path = PROFILES_DIR / f"{target_key}.json"
        if eff_orient == "auto":
            eff_orient = forced_orient
    else:
        path = PROFILES_DIR / f"{requested_key}.json"

    if not path.exists():
        raise FileNotFoundError(f"Unknown profile '{requested_key}'. Available: {list_profiles()}")

    leaf_raw = json.loads(path.read_text(encoding="utf-8"))
    data = _load_raw_profile_dict(path)
    horiz_patch = data.pop("horizontal", None)

    is_target_horiz = eff_orient == "horizontal" or (eff_orient == "auto" and data.get("is_vertical") is False)
    if is_target_horiz:
        if isinstance(horiz_patch, dict):
            data = _deep_merge(data, horiz_patch)
        data["is_vertical"] = False
    elif eff_orient == "vertical":
        data["is_vertical"] = True

    leaf_explicit_main: set[str] = set()
    if isinstance(leaf_raw.get("style_main"), dict):
        leaf_explicit_main.update(leaf_raw["style_main"].keys())
    if is_target_horiz and isinstance((leaf_raw.get("horizontal") or {}).get("style_main"), dict):
        leaf_explicit_main.update(leaf_raw["horizontal"]["style_main"].keys())

    if alias_overrides:
        data = _deep_merge(data, alias_overrides)
    leg_pal_file = data.pop("_legacy_palette_file", None)
    if leg_pal_file:
        lp = PROFILES_DIR / str(leg_pal_file)
        if lp.is_file():
            data["palette"] = json.loads(lp.read_text(encoding="utf-8"))
    if overrides:
        data = _deep_merge(data, overrides)

    is_vert = bool(data.get("is_vertical", True))
    outline_preset = data.get("outline_preset", "jackblock_default")
    main_dict = dict(data["style_main"])
    explicit_ov_preset = isinstance(overrides, dict) and "outline_preset" in overrides
    explicit_al_preset = isinstance(alias_overrides, dict) and "outline_preset" in alias_overrides
    ov_main = (overrides or {}).get("style_main")
    al_main = (alias_overrides or {}).get("style_main")
    if outline_preset in OUTLINE_PRESETS:
        orient_key = "vertical" if is_vert else "horizontal"
        for fk, fv in OUTLINE_PRESETS[outline_preset][orient_key].items():
            if isinstance(ov_main, dict) and fk in ov_main:
                continue
            if explicit_ov_preset:
                main_dict[fk] = fv
                continue
            if isinstance(al_main, dict) and fk in al_main:
                continue
            if (not explicit_al_preset) and fk in leaf_explicit_main:
                continue
            main_dict[fk] = fv

    palette: list[PaletteEntry] = []
    for p in data.get("palette", []):
        hx = _normalize_hex(p.get("hex_rgb", "#FFFFFF"))
        bgr = str(p.get("ass_bgr") or "").strip() or rgb_to_ass_bgr(hx)
        raw_out_hex = str(p.get("outline_hex") or "").strip()
        out_hex = _normalize_hex(raw_out_hex) if raw_out_hex else ""
        out_bgr = str(p.get("outline_ass_bgr") or "").strip() or (rgb_to_ass_bgr(out_hex) if out_hex else "")
        b_col = str(p.get("back_color") or "").strip()
        palette.append(
            PaletteEntry(
                style_name=str(p["style_name"]),
                hex_rgb=hx,
                ass_bgr=bgr,
                persona=str(p.get("persona") or "").strip(),
                outline_hex=out_hex,
                outline_ass_bgr=out_bgr,
                back_color=b_col,
            )
        )

    extra_styles = [
        StylePreset(**es)
        for es in (data.get("extra_styles") or [])
        if isinstance(es, dict) and es.get("name")
    ]

    hue_rescues = [HueRescueRule(**r) for r in data.get("hue_rescues", [])]
    op_templates: list[OpTemplate] = []
    for raw_op in data.get("op_templates", []) or []:
        if not isinstance(raw_op, dict) or not str(raw_op.get("raw_video") or "").strip():
            continue
        op_templates.append(
            OpTemplate(
                name=str(raw_op.get("name") or Path(str(raw_op["raw_video"])).stem).strip(),
                raw_video=str(raw_op["raw_video"]).strip(),
                finished_video=str(raw_op.get("finished_video") or "").strip(),
                scan_max_sec=float(raw_op.get("scan_max_sec") or 210.0),
            )
        )
    op_phash_templates: list[OpPhashTemplate] = []
    for raw_ph in data.get("op_phash_templates", []) or []:
        if not isinstance(raw_ph, dict):
            continue
        bits = str(raw_ph.get("phash_bits") or "").strip()
        if not bits:
            continue
        script_lines: list[OpScriptLine] = []
        for ln in raw_ph.get("script") or []:
            if not isinstance(ln, dict):
                continue
            tx = str(ln.get("text") or "").strip()
            if not tx:
                continue
            script_lines.append(
                OpScriptLine(
                    text=tx,
                    start_sec=float(ln.get("start_sec", ln.get("start", 0.0))),
                    end_sec=float(ln.get("end_sec", ln.get("end", 0.0))),
                    style=str(ln.get("style") or "开场白").strip(),
                )
            )
        op_phash_templates.append(
            OpPhashTemplate(
                name=str(raw_ph.get("name") or "OP").strip(),
                phash_bits=bits,
                skip_sec=float(raw_ph.get("skip_sec") or 0.0),
                match_threshold=int(raw_ph.get("match_threshold", 10)),
                scan_max_sec=float(raw_ph.get("scan_max_sec", 180.0)),
                script=script_lines,
            )
        )
    transition_cfg: TransitionDetectorConfig | None = None
    tr_raw = data.get("transition")
    if isinstance(tr_raw, dict) and tr_raw.get("enabled"):
        def _t3(val: Any, default: tuple[int, int, int]) -> tuple[int, int, int]:
            if isinstance(val, (list, tuple)) and len(val) == 3:
                return (int(val[0]), int(val[1]), int(val[2]))
            return default

        def _t4(val: Any, default: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
            if isinstance(val, (list, tuple)) and len(val) == 4:
                return (float(val[0]), float(val[1]), float(val[2]), float(val[3]))
            return default

        transition_cfg = TransitionDetectorConfig(
            enabled=True,
            style=str(tr_raw.get("style") or "转场#1").strip(),
            mode=str(tr_raw.get("mode") or "hybrid").strip(),  # type: ignore[arg-type]
            border_hsv_min=_t3(tr_raw.get("border_hsv_min"), (20, 120, 200)),
            border_hsv_max=_t3(tr_raw.get("border_hsv_max"), (36, 255, 255)),
            border_min_ratio=float(tr_raw.get("border_min_ratio", 0.42)),
            center_roi=_t4(tr_raw.get("center_roi"), (0.15, 0.24, 0.85, 0.76)),
            center_white_min_ratio=float(tr_raw.get("center_white_min_ratio", 0.45)),
            anchor_roi=_t4(tr_raw.get("anchor_roi"), (0.0, 0.0, 0.18, 1.0)),
            anchor_phash_bits=str(tr_raw.get("anchor_phash_bits") or "").strip(),
            anchor_max_dist=int(tr_raw.get("anchor_max_dist", 10)),
            legacy_roi=_t4(tr_raw.get("legacy_roi"), (0.15625, 0.740741, 0.84375, 0.833333)),
            legacy_hashes=[str(h).strip() for h in (tr_raw.get("legacy_hashes") or []) if str(h).strip()],
            legacy_threshold=int(tr_raw.get("legacy_threshold", 8)),
            legacy_min_hits=int(tr_raw.get("legacy_min_hits", 2)),
            ocr_roi=_t4(tr_raw.get("ocr_roi"), (0.12, 0.18, 0.92, 0.68)),
            min_duration_ms=int(tr_raw.get("min_duration_ms", 450)),
            max_duration_ms=int(tr_raw.get("max_duration_ms", 6000)),
            merge_gap_ms=int(tr_raw.get("merge_gap_ms", 400)),
        )
    classifier = ClassifierConfig(**data.get("classifier", {}))
    color_policy = data.get("color_policy", "direct_sample")
    color_cluster_delta_e = float(data.get("color_cluster_delta_e", 10.0))
    timing = TimingConfig(**data.get("timing", {}))
    translation = TranslationConfig(**data.get("translation", {}))
    ref_res = tuple(data["reference_resolution"])
    y_rng = tuple(data.get("dialogue_y_range", [0.45, 0.85] if is_vert else [0.68, 0.98]))
    return ProjectConfig(
        profile_key=requested_key if requested_key in _PROFILE_ALIASES else data["profile_key"],
        display_name=data["display_name"],
        reference_resolution=(int(ref_res[0]), int(ref_res[1])),
        outline_preset=outline_preset,
        style_main=StylePreset(**main_dict),
        style_note=StylePreset(**data["style_note"]),
        style_title=StylePreset(**data["style_title"]),
        palette=palette,
        timing=timing,
        translation=translation,
        color_policy=color_policy,
        color_cluster_delta_e=color_cluster_delta_e,
        hue_rescues=hue_rescues,
        classifier=classifier,
        date_watermark=data.get("date_watermark"),
        date_watermark_note=data.get("date_watermark_note"),
        default_placement=data.get("default_placement", "above_jp" if is_vert else "bilingual_bottom"),
        is_vertical=is_vert,
        dialogue_y_range=(float(y_rng[0]), float(y_rng[1])),
        face_flip_y_thresh=float(data.get("face_flip_y_thresh", 0.50)),
        max_color_delta_e=float(data.get("max_color_delta_e", 34.0)),
        op_templates=op_templates,
        op_phash_templates=op_phash_templates,
        transition=transition_cfg,
        extra_styles=extra_styles,
    )


def _palette_entry_to_summary(entry: dict[str, Any]) -> dict[str, str]:
    raw_style = str(entry.get("style_name") or "").strip()
    short_name = raw_style.split("#")[0].strip() or raw_style
    raw_out = str(entry.get("outline_hex") or "").strip()
    return {
        "name": short_name,
        "hex_rgb": _normalize_hex(entry.get("hex_rgb", "#FFFFFF")),
        "persona": str(entry.get("persona") or "").strip(),
        "outline_hex": _normalize_hex(raw_out) if raw_out else "",
    }


def list_profile_summaries() -> list[dict[str, Any]]:
    """Return human-readable summary dicts for the Web UI dropdown and editor modal."""
    items: list[dict[str, Any]] = []
    for key in list_profiles():
        p = PROFILES_DIR / f"{key}.json"
        if not p.is_file():
            continue
        raw = json.loads(p.read_text(encoding="utf-8"))
        tr = raw.get("translation") if isinstance(raw.get("translation"), dict) else {}
        glossary = tr.get("glossary") if isinstance(tr.get("glossary"), dict) else {}
        try:
            fs_v = int(load_profile(key, orientation="vertical").style_main.font_size)
            fs_h = int(load_profile(key, orientation="horizontal").style_main.font_size)
        except Exception:
            fs_v, fs_h = 62, 84
        items.append({
            "key": key,
            "display_name": str(raw.get("display_name") or key),
            "builtin": key in BUILTIN_PROFILES,
            "series_name": str(tr.get("series_name") or ""),
            "style_instructions": str(tr.get("style_instructions") or ""),
            "glossary": {str(k): str(v) for k, v in glossary.items()},
            "speakers": [_palette_entry_to_summary(sp) for sp in raw.get("palette", []) if isinstance(sp, dict)],
            "default_font_size_vertical": fs_v,
            "default_font_size_horizontal": fs_h,
            "op_templates": [
                {
                    "name": str(op.get("name") or ""),
                    "raw_video": str(op.get("raw_video") or ""),
                    "finished_video": str(op.get("finished_video") or ""),
                }
                for op in raw.get("op_templates", [])
                if isinstance(op, dict) and str(op.get("raw_video") or "").strip()
            ],
        })
    return items


def _make_custom_key(raw_key: str, display_name: str) -> str:
    cleaned = _SAFE_KEY_RE.sub("_", str(raw_key or "").strip()).strip("_-").lower()
    if cleaned and not cleaned.startswith("_") and cleaned not in _PROFILE_ALIASES:
        return cleaned
    slug = _SAFE_KEY_RE.sub("_", str(display_name or "").strip()).strip("_-").lower()
    if slug and slug not in BUILTIN_PROFILES and slug not in _PROFILE_ALIASES:
        return f"custom_{slug[:32]}"
    # Deterministic fallback key for CJK-only names
    import hashlib
    h = hashlib.sha1(display_name.encode("utf-8")).hexdigest()[:8]
    return f"custom_{h}"


def save_profile_editable(payload: dict[str, Any]) -> dict[str, Any]:
    """Create or update ONLY the human-editable fields of a profile, preserving hidden backend settings."""
    display_name = str(payload.get("display_name") or "").strip()
    if not display_name:
        raise ValueError("系列名称不能为空")

    raw_key = str(payload.get("key") or "").strip()
    is_new = bool(payload.get("is_new", False)) or not raw_key

    if is_new:
        key = _make_custom_key(raw_key, display_name)
        target_path = PROFILES_DIR / f"{key}.json"
        base_suffix = 2
        orig_key = key
        while target_path.exists() or key in BUILTIN_PROFILES or key in _PROFILE_ALIASES:
            key = f"{orig_key}_{base_suffix}"
            target_path = PROFILES_DIR / f"{key}.json"
            base_suffix += 1
        raw_data: dict[str, Any] = {
            "extends": "_universal_base",
            "profile_key": key,
            "display_name": display_name,
            "color_policy": "direct_sample",
        }
    else:
        if raw_key.startswith("_") or raw_key in _PROFILE_ALIASES or "/" in raw_key or "\\" in raw_key or ".." in raw_key:
            raise ValueError(f"非法的配置标识：{raw_key}")
        key = raw_key
        target_path = PROFILES_DIR / f"{key}.json"
        if not target_path.is_file():
            raise FileNotFoundError(f"找不到系列配置：{key}")
        raw_data = json.loads(target_path.read_text(encoding="utf-8"))
        raw_data["profile_key"] = key
        raw_data["display_name"] = display_name

    # Update translation fields while preserving model/batch settings
    tr = raw_data.get("translation")
    if not isinstance(tr, dict):
        tr = {}
    series_name = str(payload.get("series_name") or "").strip() or f"《{display_name}》"
    tr["series_name"] = series_name
    tr["style_instructions"] = str(payload.get("style_instructions") or "").strip()

    raw_glossary = payload.get("glossary")
    clean_glossary: dict[str, str] = {}
    if isinstance(raw_glossary, dict):
        for gk, gv in raw_glossary.items():
            ks = str(gk or "").strip()
            vs = str(gv or "").strip()
            if ks and vs:
                clean_glossary[ks] = vs
    tr["glossary"] = clean_glossary
    raw_data["translation"] = tr

    # Update speakers (palette) while computing ass_bgr cleanly and preserving hidden outline/back colors
    raw_speakers = payload.get("speakers")
    if isinstance(raw_speakers, list):
        prev_pal_by_style = {
            str(p.get("style_name") or ""): p
            for p in raw_data.get("palette", [])
            if isinstance(p, dict) and p.get("style_name")
        }
        prev_pal_by_short = {
            str(p.get("style_name") or "").split("#")[0].strip(): p
            for p in raw_data.get("palette", [])
            if isinstance(p, dict) and p.get("style_name")
        }
        clean_palette: list[dict[str, Any]] = []
        for sp in raw_speakers:
            if not isinstance(sp, dict):
                continue
            name = str(sp.get("name") or "").strip()
            if not name:
                continue
            style_name = name if "#" in name else f"{name}#正文#1"
            prev = prev_pal_by_style.get(style_name) or prev_pal_by_short.get(name) or {}
            hx = _normalize_hex(sp.get("hex_rgb", "#FFFFFF"))
            entry: dict[str, Any] = {
                "style_name": style_name,
                "hex_rgb": hx,
                "ass_bgr": rgb_to_ass_bgr(hx),
            }
            persona = str(sp.get("persona") or "").strip()
            if persona:
                entry["persona"] = persona
            raw_out_hex = str(sp.get("outline_hex") or "").strip()
            if raw_out_hex:
                out_hx = _normalize_hex(raw_out_hex)
                entry["outline_hex"] = out_hx
                entry["outline_ass_bgr"] = str(sp.get("outline_ass_bgr") or "").strip() or rgb_to_ass_bgr(out_hx)
            elif str(prev.get("outline_hex") or "").strip():
                out_hx = _normalize_hex(str(prev["outline_hex"]))
                entry["outline_hex"] = out_hx
                entry["outline_ass_bgr"] = str(prev.get("outline_ass_bgr") or "").strip() or rgb_to_ass_bgr(out_hx)
            elif str(prev.get("outline_ass_bgr") or "").strip():
                entry["outline_ass_bgr"] = str(prev["outline_ass_bgr"]).strip()
            raw_back = str(sp.get("back_color") or "").strip()
            if raw_back:
                entry["back_color"] = raw_back
            elif str(prev.get("back_color") or "").strip():
                entry["back_color"] = str(prev["back_color"]).strip()
            clean_palette.append(entry)
        raw_data["palette"] = clean_palette

    raw_ops = payload.get("op_templates")
    if isinstance(raw_ops, list):
        clean_ops: list[dict[str, Any]] = []
        for op in raw_ops:
            if not isinstance(op, dict):
                continue
            raw_v = str(op.get("raw_video") or "").strip().strip('"')
            if not raw_v:
                continue
            fin_v = str(op.get("finished_video") or "").strip().strip('"')
            op_name = str(op.get("name") or "").strip() or Path(raw_v).stem
            clean_ops.append({
                "name": op_name,
                "raw_video": raw_v,
                "finished_video": fin_v,
            })
        raw_data["op_templates"] = clean_ops

    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    target_path.write_text(json.dumps(raw_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return next(item for item in list_profile_summaries() if item["key"] == key)


def delete_custom_profile(key: str) -> None:
    k = str(key or "").strip()
    if not k or k.startswith("_") or "/" in k or "\\" in k or ".." in k:
        raise ValueError(f"非法的配置标识：{k}")
    if k in BUILTIN_PROFILES:
        raise ValueError("内置系列配置不可删除")
    target = PROFILES_DIR / f"{k}.json"
    if target.is_file():
        target.unlink()


def save_profile_json(cfg: ProjectConfig, out_path: str | Path) -> Path:
    """Persist a ProjectConfig (e.g. from auto_generate_profile) as a reusable JSON profile."""
    data = dataclasses.asdict(cfg)
    data["reference_resolution"] = list(cfg.reference_resolution)
    data["dialogue_y_range"] = list(cfg.dialogue_y_range)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out
