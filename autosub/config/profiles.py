# -*- coding: utf-8 -*-
"""Profile loader and secondary outline preset definitions (JackBlock canonical)."""
from __future__ import annotations

import copy
import dataclasses
import json
from pathlib import Path
from typing import Any

from autosub.config.schema import (
    ClassifierConfig,
    HueRescueRule,
    PaletteEntry,
    ProjectConfig,
    StylePreset,
    TimingConfig,
    TranslationConfig,
)

PROFILES_DIR = Path(__file__).resolve().parent / "profiles"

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


def list_profiles() -> list[str]:
    if not PROFILES_DIR.exists():
        return []
    return sorted(p.stem for p in PROFILES_DIR.glob("*.json") if not p.stem.startswith("_"))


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


def load_profile(key: str | Path, overrides: dict[str, Any] | None = None) -> ProjectConfig:
    key_str = str(key)
    cand_path = Path(key_str)
    if key_str.lower().endswith(".json") and cand_path.exists():
        path = cand_path
    else:
        path = PROFILES_DIR / f"{key_str}.json"
    if not path.exists():
        raise FileNotFoundError(f"Unknown profile '{key_str}'. Available: {list_profiles()}")
    data = _load_raw_profile_dict(path)
    if overrides:
        data = _deep_merge(data, overrides)

    is_vert = bool(data.get("is_vertical", True))
    outline_preset = data.get("outline_preset", "jackblock_default")
    main_dict = dict(data["style_main"])
    if outline_preset in OUTLINE_PRESETS:
        orient = "vertical" if is_vert else "horizontal"
        for fk, fv in OUTLINE_PRESETS[outline_preset][orient].items():
            # Apply preset unless caller explicitly overrode style_main.<fk>
            if not (overrides and isinstance(overrides.get("style_main"), dict) and fk in overrides["style_main"]):
                main_dict[fk] = fv

    palette = [
        PaletteEntry(style_name=p["style_name"], hex_rgb=p["hex_rgb"], ass_bgr=p["ass_bgr"])
        for p in data.get("palette", [])
    ]
    hue_rescues = [HueRescueRule(**r) for r in data.get("hue_rescues", [])]
    classifier = ClassifierConfig(**data.get("classifier", {}))
    color_policy = data.get("color_policy", "direct_sample")
    color_cluster_delta_e = float(data.get("color_cluster_delta_e", 10.0))
    timing = TimingConfig(**data.get("timing", {}))
    translation = TranslationConfig(**data.get("translation", {}))
    ref_res = tuple(data["reference_resolution"])
    y_rng = tuple(data.get("dialogue_y_range", [0.45, 0.85] if is_vert else [0.72, 0.99]))
    return ProjectConfig(
        profile_key=data["profile_key"],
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
    )


def save_profile_json(cfg: ProjectConfig, out_path: str | Path) -> Path:
    """Persist a ProjectConfig (e.g. from auto_generate_profile) as a reusable JSON profile."""
    data = dataclasses.asdict(cfg)
    data["reference_resolution"] = list(cfg.reference_resolution)
    data["dialogue_y_range"] = list(cfg.dialogue_y_range)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out
