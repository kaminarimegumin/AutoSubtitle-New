# -*- coding: utf-8 -*-
"""ASS .master.ass writer & idempotent multiborder (.final.ass) post-embedder (JackBlock style)."""
from __future__ import annotations

from pathlib import Path

from autosub.config.schema import ProjectConfig
from autosub.core.color import rgb_to_ass_bgr
from autosub.core.models import Track, VideoMeta

BORDER_MARKER = "; [AUTOSUB_MULTIBORDER_EMBEDDED]"
L1_MARKER = "L1_base"
L2_MARKER = "L2_outer"


def _fmt_ass_time(ms: int) -> str:
    ms = max(0, int(round(ms)))
    h = ms // 3600000
    ms %= 3600000
    m = ms // 60000
    ms %= 60000
    s = ms // 1000
    cs = (ms % 1000) // 10
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _build_header(cfg: ProjectConfig, tracks: list[Track] | None = None) -> tuple[list[str], dict[str, str]]:
    pw, ph = cfg.reference_resolution
    sm, sn, st = cfg.style_main, cfg.style_note, cfg.style_title
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {pw}",
        f"PlayResY: {ph}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        f"; Profile: {cfg.profile_key} | OutlinePreset: {cfg.outline_preset}",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
    ]
    # Core main & optional outer border styles
    primary_ass = rgb_to_ass_bgr(sm.primary_color)
    inner_ass = rgb_to_ass_bgr(sm.inner_color)
    outer_ass = rgb_to_ass_bgr(sm.outer_color)
    bold_i = -1 if sm.bold else 0
    emitted: dict[str, str] = {}
    lines.append(
        f"Style: {sm.name},{sm.font_name},{sm.font_size},{primary_ass},&H00FFFFFF,{inner_ass},&H00000000,"
        f"{bold_i},0,0,0,100,100,{sm.spacing},0,1,{sm.inner_bord},{sm.shadow},{sm.alignment},"
        f"{sm.margin_l},{sm.margin_r},{sm.margin_v},1"
    )
    emitted[sm.name] = sm.primary_color.upper()
    if "原文同色#正文#1" not in emitted and tracks and any(t.speaker_style == "原文同色#正文#1" for t in tracks):
        lines.append(
            f"Style: 原文同色#正文#1,{sm.font_name},{sm.font_size},&H00FFFFFF,&H00FFFFFF,{inner_ass},&H00000000,"
            f"{bold_i},0,0,0,100,100,{sm.spacing},0,1,{sm.inner_bord},{sm.shadow},{sm.alignment},"
            f"{sm.margin_l},{sm.margin_r},{sm.margin_v},1"
        )
        emitted["原文同色#正文#1"] = "#FFFFFF"
    if sm.outer_bord > 0:
        lines.append(
            f"Style: 白边框#正文#2,{sm.font_name},{sm.font_size},&H00FFFFFF,&H00FFFFFF,{outer_ass},&H00000000,"
            f"{bold_i},0,0,0,100,100,{sm.spacing},0,1,{sm.outer_bord},0,{sm.alignment},"
            f"{sm.margin_l},{sm.margin_r},{sm.margin_v},1"
        )
        emitted["白边框#正文#2"] = "#FFFFFF"
    # Emit hardcoded palette styles ONLY when color_policy == "palette"
    if cfg.color_policy == "palette":
        for p in cfg.palette:
            if p.style_name in emitted:
                continue
            lines.append(
                f"Style: {p.style_name},{sm.font_name},{sm.font_size},{p.ass_bgr},&H00FFFFFF,{inner_ass},&H00000000,"
                f"{bold_i},0,0,0,100,100,{sm.spacing},0,1,{sm.inner_bord},{sm.shadow},{sm.alignment},"
                f"{sm.margin_l},{sm.margin_r},{sm.margin_v},1"
            )
            emitted[p.style_name] = p.hex_rgb.upper()
    # Dynamic exact-sampled or auto-clustered speaker styles (raw subtitle hex!)
    if tracks:
        for tr in tracks:
            if tr.kind not in ("dialogue", "card") or not tr.speaker_style or tr.speaker_style in emitted:
                continue
            hx = tr.color_hex.upper()
            lines.append(
                f"Style: {tr.speaker_style},{sm.font_name},{sm.font_size},{rgb_to_ass_bgr(hx)},&H00FFFFFF,{inner_ass},&H00000000,"
                f"{bold_i},0,0,0,100,100,{sm.spacing},0,1,{sm.inner_bord},{sm.shadow},{sm.alignment},"
                f"{sm.margin_l},{sm.margin_r},{sm.margin_v},1"
            )
            emitted[tr.speaker_style] = hx
    # Note & title styles
    lines.append(
        f"Style: {sn.name},{sn.font_name},{sn.font_size},&H00FFFFFF,&H00FFFFFF,{rgb_to_ass_bgr(sn.inner_color)},"
        f"&H910E0807,-1,0,0,0,100,100,{sn.spacing},0,1,{sn.inner_bord},{sn.shadow},{sn.alignment},"
        f"{sn.margin_l},{sn.margin_r},{sn.margin_v},1"
    )
    lines.append(
        f"Style: {st.name},{st.font_name},{st.font_size},&H00FFFFFF,&H00FFFFFF,{rgb_to_ass_bgr(st.inner_color)},"
        f"&H910E0807,-1,0,0,0,100,100,{st.spacing},0,1,{st.inner_bord},{st.shadow},{st.alignment},"
        f"{st.margin_l},{st.margin_r},{st.margin_v},1"
    )
    lines += [
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    return lines, emitted


def write_master_ass(
    tracks: list[Track],
    meta: VideoMeta,
    cfg: ProjectConfig,
    out_path: str | Path,
) -> Path:
    """Write single-layer editable .master.ass (preserving JP text in Effect field for review/translation)."""
    lines, emitted_style_hex = _build_header(cfg, tracks=tracks)
    # Optional JackBlock opening date watermark
    if cfg.date_watermark:
        wm_txt = f"原视频发布于{cfg.date_watermark}"
        if cfg.date_watermark_note:
            wm_txt += f"\\N{cfg.date_watermark_note}"
        lines.append(
            f"Dialogue: 20,0:00:00.00,{_fmt_ass_time(min(4000, max(1000, meta.duration_ms)))},"
            f"{cfg.style_note.name},watermark,0,0,0,,{wm_txt}"
        )

    for tr in tracks:
        if tr.kind == "decor":
            continue
        style = tr.speaker_style if tr.kind in ("dialogue", "card") else (
            cfg.style_title.name if tr.kind == "title" else cfg.style_note.name
        )
        text = tr.cn_text.strip() or tr.jp_text.strip()
        if not text:
            continue
        tags = ""
        if tr.alignment is not None:
            tags += f"\\an{tr.alignment}"
        if tr.pos_x is not None and tr.pos_y is not None:
            tags += f"\\pos({tr.pos_x},{tr.pos_y})"
        # Inline color override when speaker fell back to 原文同色 or white-core ring
        if tr.kind in ("dialogue", "card"):
            if cfg.style_main.white_core_mode or tr.color_mode == "white_core_ring":
                tags += f"\\1c&H00FFFFFF&\\3c{rgb_to_ass_bgr(tr.color_hex)}"
            elif style == "原文同色#正文#1" and tr.color_hex.upper() != "#FFFFFF":
                tags += f"\\1c{rgb_to_ass_bgr(tr.color_hex)}"
            elif cfg.color_policy == "direct_sample" and tr.color_hex.upper() != emitted_style_hex.get(style, ""):
                tags += f"\\1c{rgb_to_ass_bgr(tr.color_hex)}"
        prefix = f"{{{tags}}}" if tags else ""
        # On horizontal native bilingual, emit CN above JP
        if (not cfg.is_vertical) and tr.kind == "dialogue" and tr.cn_text.strip() and tr.jp_text.strip():
            jp_size = int(round(cfg.style_main.font_size / 0.79))
            body = f"{prefix}{tr.cn_text.strip()}\\N{{\\fs{jp_size}}}{tr.jp_text.strip()}"
        else:
            body = f"{prefix}{text}"
        name_field = f"{tr.id}|{tr.kind}"
        eff = tr.jp_text.replace("\n", " ").replace(",", "，")[:80] if tr.cn_text.strip() else ""
        lines.append(
            f"Dialogue: 1,{_fmt_ass_time(tr.start_ms)},{_fmt_ass_time(tr.end_ms)},"
            f"{style},{name_field},0,0,0,{eff},{body}"
        )

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    return out


def embed_multiborder(
    master_ass: str | Path,
    cfg: ProjectConfig,
    out_path: str | Path,
) -> Path:
    """Idempotently expand single-layer Dialogue lines into JackBlock outer-white + inner-border stack.

    Running embed_multiborder twice on its own output produces byte-identical output.
    """
    src_text = Path(master_ass).read_text(encoding="utf-8-sig")
    raw_lines = src_text.splitlines()
    sm = cfg.style_main
    outer_ass = rgb_to_ass_bgr(sm.outer_color)

    out_lines: list[str] = []
    seen_marker = False
    for line in raw_lines:
        if line.strip() == BORDER_MARKER:
            seen_marker = True
            out_lines.append(line)
            continue
        if line.startswith("Dialogue:"):
            parts = line.split(",", 9)
            if len(parts) < 10:
                out_lines.append(line)
                continue
            layer_s, start, end, style, name, ml, mr, mv, eff, text = parts
            # Skip previously generated outer layer lines (idempotency!)
            if eff == L2_MARKER or (name.endswith(f"|{L2_MARKER}")):
                continue
            if eff == L1_MARKER:
                eff = ""
            # Only apply multiborder to dialogue/card styles
            is_main = "#正文#" in style
            if is_main and sm.outer_bord > 0:
                if not seen_marker:
                    out_lines.append(BORDER_MARKER)
                    seen_marker = True
                # Lower layer: outer white ring (Layer 0)
                outer_text = text
                if "\\3c" in outer_text:
                    # Keep outer layer border strictly outer_color
                    import re
                    outer_text = re.sub(r"\\3c&H[0-9A-Fa-f]{8}&", "", outer_text)
                if outer_text.startswith("{"):
                    outer_text = outer_text.replace("}", f"\\3c{outer_ass}\\bord{sm.outer_bord}\\shad0}}", 1)
                else:
                    outer_text = f"{{\\3c{outer_ass}\\bord{sm.outer_bord}\\shad0}}{outer_text}"
                out_lines.append(f"Dialogue: 0,{start},{end},白边框#正文#2,{name},{ml},{mr},{mv},{L2_MARKER},{outer_text}")
                out_lines.append(f"Dialogue: 1,{start},{end},{style},{name},{ml},{mr},{mv},{L1_MARKER},{text}")
            else:
                out_lines.append(line)
        else:
            out_lines.append(line)

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(out_lines) + "\n", encoding="utf-8-sig")
    return out
