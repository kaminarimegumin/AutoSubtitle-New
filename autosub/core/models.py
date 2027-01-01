# -*- coding: utf-8 -*-
"""Core dataclasses shared across timing, color, translation, layout, and export."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

TrackKind = Literal["dialogue", "title", "card", "note", "transition", "op", "decor"]
PlacementTag = Literal["above_jp", "below_jp", "top_avoid", "bilingual_bottom", "in_place", "below_banner"]
ColorMode = Literal["core_fill", "light_outline", "white_core_ring", "black_core_ring", "uncolored"]
AsrStatus = Literal["unchecked", "match", "mismatch", "silent"]


@dataclass
class VideoMeta:
    path: str
    width: int
    height: int
    fps: float
    total_frames: int
    duration_ms: int
    color_matrix: Literal["bt601", "bt709", "unknown"] = "unknown"


@dataclass
class DetBox:
    x1: float
    y1: float
    x2: float
    y2: float
    quad: list[list[float]] = field(default_factory=list)
    angle_deg: float = 0.0
    score: float = 0.0

    @property
    def bw(self) -> float:
        return max(0.0, self.x2 - self.x1)

    @property
    def bh(self) -> float:
        return max(0.0, self.y2 - self.y1)

    @property
    def xc(self) -> float:
        return 0.5 * (self.x1 + self.x2)

    @property
    def yc(self) -> float:
        return 0.5 * (self.y1 + self.y2)

    def normalized(self, w: int, h: int) -> tuple[float, float, float, float]:
        iw = float(max(1, w))
        ih = float(max(1, h))
        return (self.x1 / iw, self.y1 / ih, self.x2 / iw, self.y2 / ih)


@dataclass
class Track:
    id: str
    kind: TrackKind
    start_ms: int
    end_ms: int
    bbox: tuple[float, float, float, float]
    placement: PlacementTag = "above_jp"
    speaker_style: str = "原文同色#正文#1"
    color_hex: str = "#FFFFFF"
    color_mode: ColorMode = "core_fill"
    outline_hex: str = ""
    halo_hex: str = ""
    color_conf: float = 0.0
    jp_text: str = ""
    cn_text: str = ""
    ocr_conf: float = 0.0
    rep_frame_idx: int = 0
    translation_source: str = ""
    note: str = ""
    # Computed layout coords in target PlayRes pixels (optional)
    pos_x: int | None = None
    pos_y: int | None = None
    alignment: int | None = None
    # Optional Whisper audio cross-validation metadata
    asr_text: str = ""
    asr_status: AsrStatus = "unchecked"
    asr_sim: float = 0.0
    speech_ratio: float = 0.0
    # Internal debug/telemetry fields
    obs_count: int = 1
    is_static_card: bool = False
