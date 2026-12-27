# -*- coding: utf-8 -*-
"""Export/import contract for .tracks.json v1 consumed by the browser video player."""
from __future__ import annotations

import json
from pathlib import Path

from autosub.config.schema import ProjectConfig
from autosub.core.models import Track, VideoMeta

SCHEMA_VERSION = "autosub.tracks.v1"


def export_tracks_json(
    tracks: list[Track],
    meta: VideoMeta,
    cfg: ProjectConfig,
    out_path: str | Path,
) -> Path:
    payload = {
        "schema": SCHEMA_VERSION,
        "profile": cfg.profile_key,
        "outline_preset": cfg.outline_preset,
        "video": {
            "path": meta.path,
            "width": meta.width,
            "height": meta.height,
            "fps": meta.fps,
            "duration_ms": meta.duration_ms,
        },
        "tracks": [
            {
                "id": t.id,
                "kind": t.kind,
                "start_ms": t.start_ms,
                "end_ms": t.end_ms,
                "bbox": list(t.bbox),
                "placement": t.placement,
                "speaker_style": t.speaker_style,
                "color_hex": t.color_hex,
                "color_mode": t.color_mode,
                "jp_text": t.jp_text,
                "cn_text": t.cn_text,
                "ocr_conf": t.ocr_conf,
                "rep_frame_idx": t.rep_frame_idx,
                "translation_source": t.translation_source,
                "note": t.note,
                "pos_x": t.pos_x,
                "pos_y": t.pos_y,
                "alignment": t.alignment,
            }
            for t in tracks
        ],
    }
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def load_tracks_json(path: str | Path) -> tuple[VideoMeta, dict, list[Track]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema") != SCHEMA_VERSION:
        raise ValueError(f"Unsupported schema: {data.get('schema')}")
    v = data["video"]
    meta = VideoMeta(
        path=v["path"],
        width=int(v["width"]),
        height=int(v["height"]),
        fps=float(v["fps"]),
        total_frames=int(round(float(v["duration_ms"]) * float(v["fps"]) / 1000.0)),
        duration_ms=int(v["duration_ms"]),
    )
    info = {"profile": data.get("profile"), "outline_preset": data.get("outline_preset")}
    tracks = [
        Track(
            id=t["id"],
            kind=t["kind"],
            start_ms=int(t["start_ms"]),
            end_ms=int(t["end_ms"]),
            bbox=tuple(t["bbox"]),
            placement=t.get("placement", "above_jp"),
            speaker_style=t.get("speaker_style", "原文同色#正文#1"),
            color_hex=t.get("color_hex", "#FFFFFF"),
            color_mode=t.get("color_mode", "core_fill"),
            jp_text=t.get("jp_text", ""),
            cn_text=t.get("cn_text", ""),
            ocr_conf=float(t.get("ocr_conf", 0.0)),
            rep_frame_idx=int(t.get("rep_frame_idx", 0)),
            translation_source=t.get("translation_source", ""),
            note=t.get("note", ""),
            pos_x=t.get("pos_x"),
            pos_y=t.get("pos_y"),
            alignment=t.get("alignment"),
        )
        for t in data.get("tracks", [])
    ]
    return meta, info, tracks
