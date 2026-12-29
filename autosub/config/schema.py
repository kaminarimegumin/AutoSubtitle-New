# -*- coding: utf-8 -*-
"""Strongly typed configuration dataclasses for AutoSubtitle v2."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from autosub.runtime_paths import default_det_model, default_rec_dict, default_rec_model

TimingMode = Literal["det_track", "legacy_visual"]
DeviceMode = Literal["auto", "gpu", "cuda", "dml", "cpu"]
PlacementMode = Literal["above_jp", "below_jp", "bilingual_bottom"]
ColorPolicy = Literal["direct_sample", "palette", "auto_cluster", "monochrome"]


@dataclass
class StylePreset:
    name: str
    font_name: str = "Resource Han Rounded CN"
    font_size: int = 62
    bold: bool = True
    scale_x: int = 100
    spacing: float = 2.0
    primary_color: str = "#FFFFFF"
    inner_color: str = "#202020"
    back_color: str = "&H00000000"
    inner_bord: float = 4.0
    outer_color: str = "#FFFFFF"
    outer_bord: float = 11.0
    outer_back_color: str = "&H17000000"
    shadow: float = 0.0
    outer_shadow: float = 0.0
    alignment: int = 2
    margin_l: int = 30
    margin_r: int = 30
    margin_v: int = 565
    border_style: int = 1
    white_core_mode: bool = False


@dataclass
class PaletteEntry:
    style_name: str
    hex_rgb: str
    ass_bgr: str
    persona: str = ""
    outline_hex: str = ""
    outline_ass_bgr: str = ""
    back_color: str = ""


@dataclass
class HueRescueRule:
    """Data-driven hue rescue/disambiguation rule (lives in series profile JSON, never hardcoded)."""
    style_name: str
    h_min: float
    h_max: float
    min_sat: float = 70.0
    min_val: float = 90.0
    override_from: str = ""


@dataclass
class OpTemplate:
    """Series-configurable OP clip pair: match with `raw_video`, optionally replace with `finished_video`."""
    name: str
    raw_video: str
    finished_video: str = ""
    scan_max_sec: float = 210.0


@dataclass
class ClassifierConfig:
    """Series-configurable box classification switches (zero hardcoded show tropes in core)."""
    require_white_halo: bool = True
    require_dark_outline: bool = False
    enable_top_notes: bool = True
    enable_orange_title_banner: bool = False
    orange_banner_min_v: int = 185
    enable_category_pill_rule: bool = False
    enable_translucent_card: bool = True
    card_keywords: list[str] = field(default_factory=list)
    opening_title_sec: float = 3.8


@dataclass
class TimingConfig:
    mode: TimingMode = "det_track"
    sample_fps: float = 5.0
    det_model: str = field(default_factory=default_det_model)
    rec_model: str = field(default_factory=default_rec_model)
    rec_dict: str = field(default_factory=default_rec_dict)
    det_limit_side_len: int = 960
    det_thresh: float = 0.20
    box_thresh: float = 0.28
    unclip_ratio: float = 1.6
    device: DeviceMode = "auto"
    cpu_threads: int = 0
    flash_white_mean: float = 246.0
    flash_black_mean: float = 10.0
    flash_max_std: float = 6.0
    ring_capacity: int = 32
    min_track_ms: int = 140
    color_split_hue_deg: float = 22.0
    pixel_split_diff: float = 18.0
    gap_bridge_ms: int = 220
    enable_keyframe_skip: bool = True
    keyframe_heartbeat: int = 3
    skip_rec: bool = False
    rec_recheck_conf: float = 0.92
    secondary_rec_model: str = ""
    secondary_rec_dict: str = ""
    secondary_rec_conf: float = 0.84
    min_ocr_conf: float = 0.52
    min_short_ocr_conf: float = 0.68
    min_crop_contrast: float = 18.0


@dataclass
class TranslationConfig:
    enabled: bool = True
    primary_model: str = "gemini-3.5-flash-lite"
    fallback_models: list[str] = field(default_factory=lambda: [
        "gemini-3.1-flash-lite",
        "gemini-3.8-flash",
        "gemini-3.6-flash",
        "gemma-4-31b-it",
        "gemma-4-26b-a4b-it",
    ])
    enable_glm_free: bool = True
    enable_gtx_fallback: bool = True
    allow_paid_deepseek: bool = False
    batch_size: int = 25
    series_name: str = ""
    style_instructions: str = ""
    glossary: dict[str, str] = field(default_factory=dict)


@dataclass
class ProjectConfig:
    profile_key: str
    display_name: str
    reference_resolution: tuple[int, int]
    outline_preset: str
    style_main: StylePreset
    style_note: StylePreset
    style_title: StylePreset
    palette: list[PaletteEntry]
    timing: TimingConfig = field(default_factory=TimingConfig)
    translation: TranslationConfig = field(default_factory=TranslationConfig)
    color_policy: ColorPolicy = "direct_sample"
    color_cluster_delta_e: float = 10.0
    hue_rescues: list[HueRescueRule] = field(default_factory=list)
    classifier: ClassifierConfig = field(default_factory=ClassifierConfig)
    date_watermark: str | None = None
    date_watermark_note: str | None = None
    default_placement: PlacementMode = "above_jp"
    is_vertical: bool = True
    dialogue_y_range: tuple[float, float] = (0.45, 0.85)
    face_flip_y_thresh: float = 0.50
    max_color_delta_e: float = 34.0
    op_templates: list[OpTemplate] = field(default_factory=list)
    extra_styles: list[StylePreset] = field(default_factory=list)
