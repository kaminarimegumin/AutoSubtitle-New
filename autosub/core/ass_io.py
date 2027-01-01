# -*- coding: utf-8 -*-
"""ASS .master.ass writer & idempotent multiborder (.final.ass) post-embedder (JackBlock style)."""
from __future__ import annotations

from pathlib import Path

from autosub.config.schema import ProjectConfig
from autosub.core.color import ensure_readable_outline, hex_to_rgb, relative_luminance, rgb_to_ass_bgr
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


def _fmt_style_line(
    name: str,
    font_name: str,
    font_size: int,
    primary_ass: str,
    outline_ass: str,
    back_color: str,
    bold: bool,
    spacing: float,
    border_style: int,
    outline: float,
    shadow: float,
    alignment: int,
    margin_l: int,
    margin_r: int,
    margin_v: int,
    scale_x: int = 100,
) -> str:
    bold_i = -1 if bold else 0
    bc = back_color or "&H00000000"
    return (
        f"Style: {name},{font_name},{font_size},{primary_ass},&H00FFFFFF,{outline_ass},{bc},"
        f"{bold_i},0,0,0,{scale_x},100,{spacing},0,{border_style},{outline},{shadow},{alignment},"
        f"{margin_l},{margin_r},{margin_v},1"
    )


def _build_header(
    cfg: ProjectConfig,
    tracks: list[Track] | None = None,
) -> tuple[list[str], dict[str, str], dict[str, str]]:
    pw, ph = cfg.reference_resolution
    sm, sn, st = cfg.style_main, cfg.style_note, cfg.style_title
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {pw}",
        f"PlayResY: {ph}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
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
    pal_by_style = {p.style_name: p for p in cfg.palette}
    extra_by_name = {es.name: es for es in cfg.extra_styles}
    emitted: dict[str, str] = {}
    emitted_outline: dict[str, str] = {}
    lines.append(
        _fmt_style_line(
            sm.name, sm.font_name, sm.font_size, primary_ass, inner_ass, sm.back_color,
            sm.bold, sm.spacing, sm.border_style, sm.inner_bord, sm.shadow,
            sm.alignment, sm.margin_l, sm.margin_r, sm.margin_v, scale_x=sm.scale_x,
        )
    )
    emitted[sm.name] = sm.primary_color.upper()
    emitted_outline[sm.name] = sm.inner_color.upper()
    if "原文同色#正文#1" not in emitted and tracks and any(t.speaker_style == "原文同色#正文#1" for t in tracks):
        lines.append(
            _fmt_style_line(
                "原文同色#正文#1", sm.font_name, sm.font_size, "&H00FFFFFF", inner_ass, sm.back_color,
                sm.bold, sm.spacing, sm.border_style, sm.inner_bord, sm.shadow,
                sm.alignment, sm.margin_l, sm.margin_r, sm.margin_v, scale_x=sm.scale_x,
            )
        )
        emitted["原文同色#正文#1"] = "#FFFFFF"
        emitted_outline["原文同色#正文#1"] = sm.inner_color.upper()
    if sm.outer_bord > 0:
        lines.append(
            _fmt_style_line(
                "白边框#正文#2", sm.font_name, sm.font_size, "&H00FFFFFF", outer_ass, sm.outer_back_color or "&H17000000",
                sm.bold, sm.spacing, 1, sm.outer_bord, sm.outer_shadow,
                sm.alignment, sm.margin_l, sm.margin_r, sm.margin_v, scale_x=sm.scale_x,
            )
        )
        emitted["白边框#正文#2"] = "#FFFFFF"
    # Emit hardcoded palette styles ONLY when color_policy == "palette"
    if cfg.color_policy == "palette":
        for p in cfg.palette:
            if p.style_name in emitted:
                continue
            p_inner = p.outline_ass_bgr or (rgb_to_ass_bgr(p.outline_hex) if p.outline_hex else inner_ass)
            p_back = p.back_color or sm.back_color
            lines.append(
                _fmt_style_line(
                    p.style_name, sm.font_name, sm.font_size, p.ass_bgr, p_inner, p_back,
                    sm.bold, sm.spacing, sm.border_style, sm.inner_bord, sm.shadow,
                    sm.alignment, sm.margin_l, sm.margin_r, sm.margin_v, scale_x=sm.scale_x,
                )
            )
            emitted[p.style_name] = p.hex_rgb.upper()
    # Dynamic exact-sampled or auto-clustered speaker styles (raw subtitle hex + stroke!)
    has_light_outer_ring = (sm.outer_bord > 0) and (relative_luminance(hex_to_rgb(sm.outer_color)) > 0.70)
    if tracks:
        for tr in tracks:
            if tr.kind not in ("dialogue", "card") or not tr.speaker_style or tr.speaker_style in emitted or tr.speaker_style in extra_by_name:
                continue
            hx = tr.color_hex.upper()
            pe = pal_by_style.get(tr.speaker_style)
            use_light_inner = (
                tr.color_mode == "light_outline"
                and bool(tr.outline_hex)
                and ((not has_light_outer_ring) or relative_luminance(hex_to_rgb(hx)) < 0.08)
            )
            if use_light_inner:
                t_inner_hex = tr.outline_hex.upper()
                t_inner = rgb_to_ass_bgr(t_inner_hex)
            elif pe and (pe.outline_ass_bgr or pe.outline_hex):
                t_inner_hex = (pe.outline_hex or sm.inner_color).upper()
                t_inner = pe.outline_ass_bgr or rgb_to_ass_bgr(pe.outline_hex)
            elif tr.outline_hex and not (tr.color_mode == "light_outline" and has_light_outer_ring):
                t_inner_hex = tr.outline_hex.upper()
                t_inner = rgb_to_ass_bgr(t_inner_hex)
            else:
                t_inner_hex = sm.inner_color.upper()
                t_inner = inner_ass
            # Readability guard: never emit dark-on-dark or bright-on-bright unreadable styles
            if tr.color_mode not in ("white_core_ring", "black_core_ring"):
                safe_hex = ensure_readable_outline(hx, t_inner_hex)
                if safe_hex.upper() != t_inner_hex:
                    t_inner_hex = safe_hex.upper()
                    t_inner = rgb_to_ass_bgr(t_inner_hex)
            t_back = (pe.back_color or sm.back_color) if pe else sm.back_color
            lines.append(
                _fmt_style_line(
                    tr.speaker_style, sm.font_name, sm.font_size, rgb_to_ass_bgr(hx), t_inner, t_back,
                    sm.bold, sm.spacing, sm.border_style, sm.inner_bord, sm.shadow,
                    sm.alignment, sm.margin_l, sm.margin_r, sm.margin_v, scale_x=sm.scale_x,
                )
            )
            emitted[tr.speaker_style] = hx
            emitted_outline[tr.speaker_style] = t_inner_hex
    # Note & title styles
    lines.append(
        _fmt_style_line(
            sn.name, sn.font_name, sn.font_size, rgb_to_ass_bgr(sn.primary_color), rgb_to_ass_bgr(sn.inner_color),
            sn.back_color or "&H910E0807", sn.bold, sn.spacing, sn.border_style, sn.inner_bord, sn.shadow,
            sn.alignment, sn.margin_l, sn.margin_r, sn.margin_v, scale_x=sn.scale_x,
        )
    )
    emitted[sn.name] = sn.primary_color.upper()
    lines.append(
        _fmt_style_line(
            st.name, st.font_name, st.font_size, rgb_to_ass_bgr(st.primary_color), rgb_to_ass_bgr(st.inner_color),
            st.back_color or "&H910E0807", st.bold, st.spacing, st.border_style, st.inner_bord, st.shadow,
            st.alignment, st.margin_l, st.margin_r, st.margin_v, scale_x=st.scale_x,
        )
    )
    emitted[st.name] = st.primary_color.upper()
    # Optional series extra styles (e.g. secondary title, box banner, narration, transition)
    for es in cfg.extra_styles:
        if es.name in emitted:
            continue
        lines.append(
            _fmt_style_line(
                es.name, es.font_name, es.font_size, rgb_to_ass_bgr(es.primary_color), rgb_to_ass_bgr(es.inner_color),
                es.back_color or "&H910E0807", es.bold, es.spacing, es.border_style, es.inner_bord, es.shadow,
                es.alignment, es.margin_l, es.margin_r, es.margin_v, scale_x=es.scale_x,
            )
        )
        emitted[es.name] = es.primary_color.upper()
    lines += [
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    return lines, emitted, emitted_outline


def write_master_ass(
    tracks: list[Track],
    meta: VideoMeta,
    cfg: ProjectConfig,
    out_path: str | Path,
) -> Path:
    """Write single-layer editable .master.ass (preserving JP text in Effect field for review/translation)."""
    lines, emitted_style_hex, emitted_style_outline = _build_header(cfg, tracks=tracks)
    pal_by_style = {p.style_name: p for p in cfg.palette}
    has_light_outer_ring = (
        cfg.style_main.outer_bord > 0
        and relative_luminance(hex_to_rgb(cfg.style_main.outer_color)) > 0.70
    )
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
        if tr.kind in ("dialogue", "card", "op", "transition"):
            style = tr.speaker_style
        elif tr.kind == "title":
            style = cfg.style_title.name
        else:
            style = cfg.style_note.name
        text = tr.cn_text.strip() or tr.jp_text.strip()
        if not text:
            continue
        tags = ""
        if tr.alignment is not None:
            tags += f"\\an{tr.alignment}"
        if tr.pos_x is not None and tr.pos_y is not None:
            tags += f"\\pos({tr.pos_x},{tr.pos_y})"
        # Inline color & stroke polarity overrides (with readability contrast guard)
        if tr.kind in ("dialogue", "card"):
            pe = pal_by_style.get(style)
            pe_has_outline = bool(pe and (pe.outline_hex or pe.outline_ass_bgr))
            if cfg.style_main.white_core_mode or tr.color_mode == "white_core_ring":
                tags += f"\\1c&H00FFFFFF&\\3c{rgb_to_ass_bgr(tr.color_hex)}&"
            elif tr.color_mode == "black_core_ring":
                tags += f"\\1c&H00121212&\\3c{rgb_to_ass_bgr(tr.color_hex)}&"
            elif tr.color_mode == "light_outline":
                use_light_inner = (not has_light_outer_ring) or relative_luminance(hex_to_rgb(tr.color_hex)) < 0.08
                if style == "原文同色#正文#1" or tr.color_hex.upper() != emitted_style_hex.get(style, ""):
                    tags += f"\\1c{rgb_to_ass_bgr(tr.color_hex)}&"
                if use_light_inner:
                    safe_out = ensure_readable_outline(tr.color_hex, tr.outline_hex or "#E8F2FF")
                    if style == "原文同色#正文#1" or safe_out.upper() != emitted_style_outline.get(style, ""):
                        tags += f"\\3c{rgb_to_ass_bgr(safe_out)}&"
            else:
                if style == "原文同色#正文#1" and tr.color_hex.upper() != "#FFFFFF":
                    tags += f"\\1c{rgb_to_ass_bgr(tr.color_hex)}&"
                elif cfg.color_policy in ("direct_sample", "auto_cluster") and tr.color_hex.upper() != emitted_style_hex.get(style, ""):
                    tags += f"\\1c{rgb_to_ass_bgr(tr.color_hex)}&"
                if tr.outline_hex and cfg.color_policy in ("direct_sample", "auto_cluster") and not pe_has_outline:
                    safe_out = ensure_readable_outline(tr.color_hex, tr.outline_hex)
                    if style == "原文同色#正文#1" or safe_out.upper() != emitted_style_outline.get(style, ""):
                        tags += f"\\3c{rgb_to_ass_bgr(safe_out)}&"
        elif (
            tr.kind == "note"
            and tr.color_mode != "uncolored"
            and tr.color_hex.upper() != "#FFFFFF"
            and (tr.asr_status == "match" or tr.color_conf >= 0.45)
        ):
            # Preserve speaker color polarity even when layout classifies a spoken line as `note`
            if tr.color_mode == "white_core_ring":
                tags += f"\\1c&H00FFFFFF&\\3c{rgb_to_ass_bgr(tr.color_hex)}&"
            elif tr.color_mode == "black_core_ring":
                tags += f"\\1c&H00121212&\\3c{rgb_to_ass_bgr(tr.color_hex)}&"
            else:
                safe_out = ensure_readable_outline(tr.color_hex, tr.outline_hex or cfg.style_note.inner_color)
                tags += f"\\1c{rgb_to_ass_bgr(tr.color_hex)}&\\3c{rgb_to_ass_bgr(safe_out)}&"
        prefix = f"{{{tags}}}" if tags else ""
        # On horizontal native bilingual, emit CN above JP
        if (
            (not cfg.is_vertical)
            and cfg.default_placement == "bilingual_bottom"
            and tr.kind == "dialogue"
            and tr.cn_text.strip()
            and tr.jp_text.strip()
        ):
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

    defined_styles: set[str] = set()
    box_styles: set[str] = set()
    for line in raw_lines:
        if line.startswith("Style:"):
            s_parts = [p.strip() for p in line[6:].split(",")]
            if s_parts and s_parts[0]:
                defined_styles.add(s_parts[0])
            if len(s_parts) >= 16 and s_parts[15] == "3":
                box_styles.add(s_parts[0])

    bord_str = f"{sm.outer_bord:g}"
    shad_str = f"{sm.outer_shadow:g}"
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
            # Only apply multiborder to non-box dialogue/card styles
            is_main = ("#正文#" in style) and (style not in box_styles)
            comp_style = f"{style[:-2]}#2" if style.endswith("#1") else ""
            is_paired_extra = (not is_main) and (style not in box_styles) and bool(comp_style) and (comp_style in defined_styles)
            if is_main and sm.outer_bord > 0:
                if not seen_marker:
                    out_lines.append(BORDER_MARKER)
                    seen_marker = True
                # Lower layer: outer white ring (Layer 0)
                outer_text = text
                if "\\3c" in outer_text:
                    # Keep outer layer border strictly outer_color
                    import re
                    outer_text = re.sub(r"\\3c&H[0-9A-Fa-f]{6,8}&?", "", outer_text)
                if outer_text.startswith("{"):
                    outer_text = outer_text.replace("}", f"\\3c{outer_ass}&\\bord{bord_str}\\shad{shad_str}}}", 1)
                else:
                    outer_text = f"{{\\3c{outer_ass}&\\bord{bord_str}\\shad{shad_str}}}{outer_text}"
                out_lines.append(f"Dialogue: 0,{start},{end},白边框#正文#2,{name},{ml},{mr},{mv},{L2_MARKER},{outer_text}")
                out_lines.append(f"Dialogue: 1,{start},{end},{style},{name},{ml},{mr},{mv},{L1_MARKER},{text}")
            elif is_paired_extra:
                if not seen_marker:
                    out_lines.append(BORDER_MARKER)
                    seen_marker = True
                out_lines.append(f"Dialogue: 0,{start},{end},{comp_style},{name},{ml},{mr},{mv},{L2_MARKER},{text}")
                out_lines.append(f"Dialogue: 1,{start},{end},{style},{name},{ml},{mr},{mv},{L1_MARKER},{text}")
            else:
                out_lines.append(line)
        else:
            out_lines.append(line)

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(out_lines) + "\n", encoding="utf-8-sig")
    return out
