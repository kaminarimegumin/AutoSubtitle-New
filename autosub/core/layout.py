# -*- coding: utf-8 -*-
"""JackBlock 2D collision-free subtitle layout engine."""
from __future__ import annotations

import re

from autosub.config.schema import ProjectConfig
from autosub.core.models import Track, VideoMeta

_CJK_KANA_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")


def _is_substantial_multiline_jp(jp_text: str) -> bool:
    """True only for genuine >=2-line JP subtitles (ignores 1-word T-shirt attachments like `happy\\N...` or `死\\N...`)."""
    parts = [p.strip() for p in (jp_text or "").replace("\\N", "\n").split("\n") if p.strip()]
    if len(parts) < 2:
        return False
    sub_lines = [p for p in parts if len(_CJK_KANA_RE.findall(p)) >= 3 or len(p) >= 6]
    return len(sub_lines) >= 2


def _overlaps_ms(a: Track, b: Track, tol_ms: int = 80) -> bool:
    return (a.start_ms < b.end_ms - tol_ms) and (b.start_ms < a.end_ms - tol_ms)


def _vertical_iou(a: Track, b: Track) -> float:
    inter = max(0.0, min(a.bbox[3], b.bbox[3]) - max(a.bbox[1], b.bbox[1]))
    union = max(1e-6, max(a.bbox[3], b.bbox[3]) - min(a.bbox[1], b.bbox[1]))
    return inter / union


def _rendered_line_count(tr: Track) -> int:
    txt = (tr.cn_text or "").strip() or (tr.jp_text or "").strip()
    return max(1, txt.count("\\N") + 1)


def _quantize_row_anchors(
    tracks: list[Track],
    is_vertical: bool = True,
    tol: float | None = None,
) -> dict[str, tuple[float, float]]:
    """Stabilize Y anchors per original JP row so lines on the same baseline share ONE exact pos_y.

    Clusters single-line `above_jp` rows by bottom baseline `y2` (immune to tall `！`/`~` upward growth
    and DBNet unclip inflation), keeping distinct vertical rows and genuine 2-line JP subtitles separated.
    """
    anchors: dict[str, tuple[float, float]] = {}

    above_all = [t for t in tracks if t.kind == "dialogue" and t.placement == "above_jp"]
    hs_1l = sorted(
        (t.bbox[3] - t.bbox[1])
        for t in above_all
        if not _is_substantial_multiline_jp(t.jp_text)
    )
    h_med = hs_1l[len(hs_1l) // 2] if hs_1l else (0.08 if is_vertical else 0.11)
    if is_vertical:
        eff_tol = 0.028 if tol is None else tol
        max_single_h = max(0.140, min(0.165, h_med * 1.75))
        below_tol = 0.026
    else:
        eff_tol = 0.042 if tol is None else tol
        max_single_h = max(0.220, min(0.295, h_med * 1.80))
        below_tol = 0.032

    def _cluster_above(items: list[Track]) -> None:
        clusters: list[dict] = []
        for tr in sorted(items, key=lambda t: t.bbox[3]):
            v = tr.bbox[3]
            best = None
            best_d = 999.0
            for cl in clusters:
                d = abs(v - cl["med"])
                if d <= eff_tol and d < best_d:
                    best_d = d
                    best = cl
            if best is not None:
                best["vals"].append(v)
                best["vals"].sort()
                best["med"] = best["vals"][len(best["vals"]) // 2]
                best["tracks"].append(tr)
            else:
                clusters.append({"vals": [v], "med": v, "tracks": [tr]})
        for cl in clusters:
            y1s = sorted(t.bbox[1] for t in cl["tracks"])
            if len(y1s) >= 2:
                med_y1 = y1s[len(y1s) // 2]
                if is_vertical:
                    anc_y1 = max(y1s[0], med_y1 - 0.012)
                else:
                    p10_y1 = y1s[max(0, int(len(y1s) * 0.10))]
                    anc_y1 = max(p10_y1, med_y1 - 0.008)
            else:
                anc_y1 = y1s[0]
            for tr in cl["tracks"]:
                cur_a1, cur_a2 = anchors.get(tr.id, (tr.bbox[1], tr.bbox[3]))
                anchors[tr.id] = (anc_y1, cur_a2)

    def _cluster_above_multiline(items: list[Track], y1_tol: float = 0.025) -> None:
        clusters: list[dict] = []
        for tr in sorted(items, key=lambda t: t.bbox[1]):
            v = tr.bbox[1]
            best = None
            best_d = 999.0
            for cl in clusters:
                d = abs(v - cl["med"])
                if d <= y1_tol and d < best_d:
                    best_d = d
                    best = cl
            if best is not None:
                best["vals"].append(v)
                best["vals"].sort()
                best["med"] = best["vals"][len(best["vals"]) // 2]
                best["tracks"].append(tr)
            else:
                clusters.append({"vals": [v], "med": v, "tracks": [tr]})
        for cl in clusters:
            if len(cl["tracks"]) < 2:
                continue
            y1s = sorted(t.bbox[1] for t in cl["tracks"])
            anc_y1 = max(y1s[0], y1s[len(y1s) // 2] - 0.006)
            for tr in cl["tracks"]:
                cur_a1, cur_a2 = anchors.get(tr.id, (tr.bbox[1], tr.bbox[3]))
                anchors[tr.id] = (anc_y1, cur_a2)

    def _cluster_below(items: list[Track]) -> None:
        clusters: list[dict] = []
        for tr in sorted(items, key=lambda t: t.bbox[3]):
            v = tr.bbox[3]
            best = None
            best_d = 999.0
            for cl in clusters:
                d = abs(v - cl["med"])
                if d <= below_tol and d < best_d:
                    best_d = d
                    best = cl
            if best is not None:
                best["vals"].append(v)
                best["vals"].sort()
                best["med"] = best["vals"][len(best["vals"]) // 2]
                best["tracks"].append(tr)
            else:
                clusters.append({"vals": [v], "med": v, "tracks": [tr]})
        for cl in clusters:
            anc_y2 = min(max(cl["vals"]), cl["vals"][len(cl["vals"]) // 2] + 0.010) if len(cl["vals"]) >= 2 else cl["vals"][0]
            for tr in cl["tracks"]:
                cur_a1, cur_a2 = anchors.get(tr.id, (tr.bbox[1], tr.bbox[3]))
                anchors[tr.id] = (cur_a1, anc_y2)

    above_single = [
        t for t in above_all
        if (not _is_substantial_multiline_jp(t.jp_text)) and (t.bbox[3] - t.bbox[1]) <= max_single_h
    ]
    below_items = [t for t in tracks if t.kind == "dialogue" and t.placement == "below_jp"]
    _cluster_above(above_single)
    if not is_vertical:
        above_ml = [t for t in above_all if _is_substantial_multiline_jp(t.jp_text)]
        if len(above_ml) >= 2:
            _cluster_above_multiline(above_ml)
    _cluster_below(below_items)
    return anchors


def _anchored_x(x1: float, x2: float, pw: int, center_x: int) -> int:
    xc = 0.5 * (x1 + x2)
    if abs(xc - 0.5) <= 0.14:
        return center_x
    raw_cx = int(round(xc * pw))
    return max(int(round(0.20 * pw)), min(int(round(0.80 * pw)), raw_cx))


def layout_tracks(tracks: list[Track], meta: VideoMeta, cfg: ProjectConfig) -> list[Track]:
    """Assign JackBlock-compliant placement & pixel coordinates (zero JP masking)."""
    pw, ph = cfg.reference_resolution
    line_step = int(round(cfg.style_main.font_size * 1.18))
    gap_px = 14 if cfg.is_vertical else 24
    center_x = pw // 2

    # Group concurrent dialogue tracks for vertical grouped CN-above-JP stacking
    dlg_tracks = [t for t in tracks if t.kind == "dialogue"]
    card_tracks = [t for t in tracks if t.kind == "card"]
    note_tracks = [t for t in tracks if t.kind == "note"]

    for tr in tracks:
        x1, y1, x2, y2 = tr.bbox
        cx = int(round(0.5 * (x1 + x2) * pw))

        if tr.kind == "title":
            tr.placement = "below_banner"
            tr.alignment = 8  # top-center anchored directly below banner/JP title
            tr.pos_x = center_x
            tr.pos_y = int(round(min(0.88, y2 + 0.008) * ph))
            continue

        if tr.kind == "note":
            tr.placement = "in_place"
            xc_norm = 0.5 * (x1 + x2)
            tr.alignment = 7 if (x1 < 0.35 and xc_norm < 0.42) else 8
            tr.pos_x = cfg.style_note.margin_l if tr.alignment == 7 else _anchored_x(x1, x2, pw, center_x)
            tr.pos_y = int(round(max(0.02, y1) * ph))
            continue

        if tr.kind == "card":
            # Flip ability card CN below banner if an active dialogue sits right above it (matches JackBlock 02_guess_color@32s!)
            crowded_above = any(
                _overlaps_ms(tr, d) and d.bbox[3] <= tr.bbox[1] + 0.04 and (tr.bbox[1] - d.bbox[3]) < 0.08
                for d in dlg_tracks
            )
            card_ax = _anchored_x(x1, x2, pw, center_x)
            if crowded_above:
                tr.placement = "below_jp"
                tr.alignment = 8
                tr.pos_x = card_ax
                tr.pos_y = int(round(min(0.94, y2 + 0.008) * ph))
            else:
                tr.placement = "above_jp"
                tr.alignment = 2
                tr.pos_x = card_ax
                tr.pos_y = int(round(max(0.08, y1 - 0.006) * ph))
            continue

        if tr.kind in ("decor", "op", "transition"):
            tr.placement = "in_place"
            tr.pos_x = None
            tr.pos_y = None
            tr.alignment = None
            continue

        # --- Dialogue tracks ---
        if not cfg.is_vertical:
            # Horizontal: default bilingual bottom, above_jp CN-only, or top_avoid if lower card exists
            has_bottom_card = any(_overlaps_ms(tr, c) and c.bbox[3] > 0.65 for c in card_tracks)
            if has_bottom_card:
                tr.placement = "top_avoid"
                tr.alignment = 8
                tr.pos_x = center_x
                tr.pos_y = 32
            elif cfg.default_placement == "above_jp":
                if y1 < 0.25:
                    tr.placement = "below_jp"
                    tr.alignment = 8
                    tr.pos_x = center_x
                    tr.pos_y = int(round(min(0.90, y2) * ph)) + 10
                else:
                    tr.placement = "above_jp"
                    tr.alignment = 2
                    tr.pos_x = center_x
                    base_y = ph - cfg.style_main.margin_v
                    jp_top_y = int(round(y1 * ph)) - 6
                    tr.pos_y = max(line_step + 24, min(base_y, jp_top_y))
            else:
                tr.placement = "bilingual_bottom"
                tr.alignment = 2
                tr.pos_x = center_x
                tr.pos_y = ph - 30 - int(round(cfg.style_main.font_size * 1.35))
            continue

        # Vertical JackBlock: default CN strictly above JP; flip below JP if JP sits high near face
        ax = _anchored_x(x1, x2, pw, center_x)
        if y1 < cfg.face_flip_y_thresh:
            tr.placement = "below_jp"
            tr.alignment = 8
            tr.pos_x = ax
            tr.pos_y = int(round(min(0.92, y2) * ph)) + gap_px
        else:
            tr.placement = "above_jp"
            tr.alignment = 2
            tr.pos_x = ax
            tr.pos_y = max(line_step, int(round(y1 * ph)) - gap_px)

    # Horizontal notes: keep translated upper stacked note groups cleanly below or above
    # burned-in JP bboxes while clamping lower intrusion so Q&A cards never crush mid-screen faces.
    if (not cfg.is_vertical) and note_tracks:
        note_step = int(round(cfg.style_note.font_size * 1.05))
        safe_h_bottom = int(round(0.86 * ph))
        safe_upper_bottom = int(round(0.56 * ph))
        translated_notes = [
            t for t in note_tracks
            if (t.cn_text or "").strip() and (t.cn_text or "").strip() != (t.jp_text or "").strip()
        ]
        visited_n: set[str] = set()
        for t in translated_notes:
            if t.id in visited_n:
                continue
            group = [t]
            visited_n.add(t.id)
            queue = [t]
            while queue:
                cur = queue.pop()
                cxc = 0.5 * (cur.bbox[0] + cur.bbox[2])
                for o in translated_notes:
                    if o.id in visited_n:
                        continue
                    # Enforce clique concurrency so a long header never chains sequential sub-notes.
                    if not all(
                        (min(m.end_ms, o.end_ms) - max(m.start_ms, o.start_ms))
                        >= max(120, int(0.40 * max(1, min(m.end_ms - m.start_ms, o.end_ms - o.start_ms))))
                        for m in group
                    ):
                        continue
                    oxc = 0.5 * (o.bbox[0] + o.bbox[2])
                    vgap = max(cur.bbox[1] - o.bbox[3], o.bbox[1] - cur.bbox[3])
                    if abs(cxc - oxc) <= 0.14 and vgap <= 0.08:
                        visited_n.add(o.id)
                        group.append(o)
                        queue.append(o)
            group.sort(key=lambda o: (o.bbox[1], o.bbox[0]))
            grp_x1 = min(o.bbox[0] for o in group)
            grp_x2 = max(o.bbox[2] for o in group)
            grp_y1 = min(o.bbox[1] for o in group)
            grp_y2 = max(o.bbox[3] for o in group)
            grp_cx = int(round(0.5 * (grp_x1 + grp_x2) * pw))
            grp_cx = max(int(round(0.20 * pw)), min(int(round(0.80 * pw)), grp_cx))
            total_h = sum(_rendered_line_count(o) * note_step for o in group)
            if len(group) >= 2 and grp_y2 <= 0.62:
                below_y = int(round(grp_y2 * ph)) + 10
                above_top = int(round(grp_y1 * ph)) - 10 - total_h
                if below_y + total_h <= safe_upper_bottom:
                    cursor = below_y
                    for o in group:
                        o.placement = "below_jp"
                        o.alignment = 8
                        o.pos_x = grp_cx
                        o.pos_y = cursor
                        cursor += _rendered_line_count(o) * note_step
                elif above_top >= 16:
                    cursor = int(round(grp_y1 * ph)) - 10
                    for o in reversed(group):
                        o.placement = "above_jp"
                        o.alignment = 2
                        o.pos_x = grp_cx
                        o.pos_y = cursor
                        cursor -= _rendered_line_count(o) * note_step
                else:
                    cursor = max(16, min(below_y, safe_upper_bottom - total_h))
                    for o in group:
                        o.placement = "below_jp"
                        o.alignment = 8
                        o.pos_x = grp_cx
                        o.pos_y = cursor
                        cursor += _rendered_line_count(o) * note_step
            elif len(group) == 1 and grp_x1 < 0.35 and (0.5 * (grp_x1 + grp_x2)) < 0.42:
                o = group[0]
                below_y = int(round(grp_y2 * ph)) + 8
                if below_y + total_h <= safe_h_bottom:
                    o.placement = "below_jp"
                    o.alignment = 7
                    o.pos_x = max(cfg.style_note.margin_l, int(round(grp_x1 * pw)))
                    o.pos_y = below_y

    # Stabilize Y anchors per original JP row on BOTH vertical and horizontal (zero bounce on same row!)
    if dlg_tracks:
        row_anchors = _quantize_row_anchors(dlg_tracks, is_vertical=cfg.is_vertical)
        base_y_h = ph - cfg.style_main.margin_v
        for tr in dlg_tracks:
            if tr.id not in row_anchors:
                continue
            ay1, ay2 = row_anchors[tr.id]
            if cfg.is_vertical:
                if tr.placement == "below_jp":
                    tr.pos_y = int(round(min(0.92, ay2) * ph)) + gap_px
                elif tr.placement == "above_jp":
                    tr.pos_y = max(line_step, int(round(ay1 * ph)) - gap_px)
            else:
                if tr.placement == "below_jp":
                    tr.pos_y = int(round(min(0.90, ay2) * ph)) + 10
                elif tr.placement == "above_jp":
                    tr.pos_y = max(line_step + 24, min(base_y_h, int(round(ay1 * ph)) - 6))

    # Resolve simultaneous vertical dialogue stacking: clique-constrained vertical coupling
    # using actual rendered \N line counts so post-translation wraps never collide!
    if cfg.is_vertical and len(dlg_tracks) > 1:
        safe_bottom_px = int(round(0.84 * ph))

        def _cn_band(tr: Track) -> tuple[int, int]:
            h_px = _rendered_line_count(tr) * line_step
            if tr.placement == "below_jp":
                return (tr.pos_y, tr.pos_y + h_px)
            return (tr.pos_y - h_px, tr.pos_y)

        def _is_concurrent(a: Track, b: Track) -> bool:
            ov_ms = min(a.end_ms, b.end_ms) - max(a.start_ms, b.start_ms)
            min_dur = max(1, min(a.end_ms - a.start_ms, b.end_ms - b.start_ms))
            return (ov_ms >= 180 or ov_ms >= 0.40 * min_dur) and _vertical_iou(a, b) < 0.50

        def _is_vertically_coupled(a: Track, b: Track) -> bool:
            vgap = max(a.bbox[1] - b.bbox[3], b.bbox[1] - a.bbox[3])
            if vgap > 0.16:
                return False
            if vgap <= 0.06:
                return True
            a0, a1 = _cn_band(a)
            b0, b1 = _cn_band(b)
            return min(a1, b1) - max(a0, b0) > -10

        visited: set[str] = set()
        for t in dlg_tracks:
            if t.id in visited:
                continue
            cluster = [t]
            visited.add(t.id)
            queue = [t]
            while queue:
                cur = queue.pop()
                for o in dlg_tracks:
                    if o.id in visited:
                        continue
                    if not _is_vertically_coupled(cur, o):
                        continue
                    if not all(_is_concurrent(m, o) for m in cluster):
                        continue
                    visited.add(o.id)
                    cluster.append(o)
                    queue.append(o)
            if len(cluster) <= 1:
                continue
            # Sort top-to-bottom matching JP speaker order
            cluster.sort(key=lambda o: (o.bbox[1], o.bbox[0]))
            heights = [_rendered_line_count(o) * line_step for o in cluster]
            total_h = sum(heights)
            top_jp_y = int(round(min(o.bbox[1] for o in cluster) * ph))
            bot_jp_y = int(round(max(o.bbox[3] for o in cluster) * ph))
            prefer_below = any(o.placement == "below_jp" for o in cluster)
            if prefer_below and (bot_jp_y + gap_px + total_h) > safe_bottom_px and top_jp_y >= total_h + gap_px + 40:
                prefer_below = False
            if not prefer_below:
                # Stack upward from top_jp_y - gap_px using each track's true pixel height
                cursor = max(total_h + 24, top_jp_y - gap_px)
                for o, h_px in zip(reversed(cluster), reversed(heights)):
                    o.placement = "above_jp"
                    o.pos_x = center_x
                    o.alignment = 2
                    o.pos_y = max(h_px, cursor)
                    cursor = o.pos_y - h_px
            else:
                cursor = min(safe_bottom_px - total_h, bot_jp_y + gap_px)
                cursor = max(24, cursor)
                for o, h_px in zip(cluster, heights):
                    o.placement = "below_jp"
                    o.pos_x = center_x
                    o.alignment = 8
                    o.pos_y = cursor
                    cursor += h_px

    # Unified post-clique pairwise residual collision resolver across ALL non-decor vertical tracks
    # (dialogue, title, note, card), respecting horizontal column separation for side-by-side cards.
    if cfg.is_vertical:
        safe_bottom_px = int(round(0.84 * ph))
        x_collide_thresh = int(round(0.35 * pw))

        def _is_top_anchored(tr: Track) -> bool:
            return (tr.placement in ("below_jp", "below_banner", "top_avoid")) or (tr.alignment in (7, 8, 9))

        def _vband(tr: Track) -> tuple[int, int]:
            h_px = _rendered_line_count(tr) * line_step
            if _is_top_anchored(tr):
                return (tr.pos_y, tr.pos_y + h_px)
            return (tr.pos_y - h_px, tr.pos_y)

        for _ in range(4):
            moved = False
            v_items = sorted(
                [t for t in tracks if t.kind != "decor" and t.pos_y is not None],
                key=lambda t: (t.start_ms, t.bbox[1], t.id),
            )
            for i in range(len(v_items)):
                a = v_items[i]
                for j in range(i + 1, len(v_items)):
                    b = v_items[j]
                    ov_ms = min(a.end_ms, b.end_ms) - max(a.start_ms, b.start_ms)
                    if ov_ms < 120:
                        continue
                    ax = a.pos_x if a.pos_x is not None else center_x
                    bx = b.pos_x if b.pos_x is not None else center_x
                    if abs(ax - bx) >= x_collide_thresh:
                        continue
                    a0, a1 = _vband(a)
                    b0, b1 = _vband(b)
                    if min(a1, b1) - max(a0, b0) <= 4:
                        continue
                    top_a, top_b = _is_top_anchored(a), _is_top_anchored(b)
                    both_top = top_a and top_b
                    in_upper_half = min(a0, b0) < int(round(0.45 * ph))
                    if both_top or (top_a != top_b and in_upper_half):
                        # Keep upper-origin track fixed and push lower-origin track cleanly below
                        if (a.bbox[1] < b.bbox[1] - 0.005) or (abs(a.bbox[1] - b.bbox[1]) <= 0.005 and a.start_ms <= b.start_ms):
                            fixed, mover = a, b
                        else:
                            fixed, mover = b, a
                        f0, f1 = _vband(fixed)
                        m_h = _rendered_line_count(mover) * line_step
                        if _is_top_anchored(mover):
                            mover.pos_y = min(safe_bottom_px - m_h, f1 + 4) if (f1 + 4 + m_h <= safe_bottom_px or in_upper_half) else max(24, f0 - m_h - 4)
                        else:
                            mover.pos_y = min(safe_bottom_px, f1 + 4 + m_h)
                    else:
                        # Bottom-anchored dialogue/stack: keep lower-origin track fixed and nudge higher-origin upward
                        if (a.bbox[1] < b.bbox[1] - 0.005) or (abs(a.bbox[1] - b.bbox[1]) <= 0.005 and a.start_ms > b.start_ms):
                            mover, fixed = a, b
                        else:
                            mover, fixed = b, a
                        f0, f1 = _vband(fixed)
                        m_h = _rendered_line_count(mover) * line_step
                        if _is_top_anchored(mover):
                            if f1 + m_h <= safe_bottom_px:
                                mover.pos_y = f1
                            else:
                                mover.pos_y = max(24, f0 - m_h)
                        else:
                            if f0 - m_h >= 24:
                                mover.pos_y = f0
                            else:
                                mover.pos_y = min(safe_bottom_px, f1 + m_h)
                    moved = True
            if not moved:
                break

    # Horizontal pairwise residual collision resolver across ALL non-decor tracks
    if not cfg.is_vertical:
        safe_bottom_h = ph - 16
        x_collide_h = int(round(0.45 * pw))

        def _h_step(tr: Track) -> int:
            if tr.kind == "note":
                return int(round(cfg.style_note.font_size * 1.05))
            if tr.kind == "title":
                return int(round(cfg.style_title.font_size * 1.10))
            return line_step

        def _h_is_top(tr: Track) -> bool:
            return (tr.placement in ("below_jp", "below_banner", "top_avoid")) or (tr.alignment in (7, 8, 9))

        def _h_vband(tr: Track) -> tuple[int, int]:
            h_px = _rendered_line_count(tr) * _h_step(tr)
            if _h_is_top(tr):
                return (tr.pos_y, tr.pos_y + h_px)
            return (tr.pos_y - h_px, tr.pos_y)

        for _ in range(5):
            moved = False
            h_items = sorted(
                [t for t in tracks if t.kind != "decor" and t.pos_y is not None],
                key=lambda t: (t.start_ms, t.bbox[1], t.id),
            )
            for i in range(len(h_items)):
                a = h_items[i]
                for j in range(i + 1, len(h_items)):
                    b = h_items[j]
                    ov_ms = min(a.end_ms, b.end_ms) - max(a.start_ms, b.start_ms)
                    if ov_ms < 120:
                        continue
                    ax = a.pos_x if a.pos_x is not None else center_x
                    bx = b.pos_x if b.pos_x is not None else center_x
                    if abs(ax - bx) >= x_collide_h:
                        continue
                    a0, a1 = _h_vband(a)
                    b0, b1 = _h_vband(b)
                    if min(a1, b1) - max(a0, b0) <= 4:
                        continue
                    top_a, top_b = _h_is_top(a), _h_is_top(b)
                    in_upper = min(a0, b0) < int(round(0.45 * ph))
                    if (top_a and top_b) or (top_a != top_b and in_upper):
                        if (a.bbox[1] < b.bbox[1] - 0.005) or (abs(a.bbox[1] - b.bbox[1]) <= 0.005 and a.start_ms <= b.start_ms):
                            fixed, mover = a, b
                        else:
                            fixed, mover = b, a
                        f0, f1 = _h_vband(fixed)
                        m_h = _rendered_line_count(mover) * _h_step(mover)
                        if _h_is_top(mover):
                            mover.pos_y = min(safe_bottom_h - m_h, f1 + 6) if f1 + 6 + m_h <= safe_bottom_h else max(24, f0 - m_h - 6)
                        else:
                            mover.pos_y = min(safe_bottom_h, f1 + 6 + m_h) if f1 + 6 + m_h <= safe_bottom_h else max(24 + m_h, f0 - 6)
                    else:
                        if (a.bbox[1] < b.bbox[1] - 0.005) or (abs(a.bbox[1] - b.bbox[1]) <= 0.005 and a.start_ms > b.start_ms):
                            mover, fixed = a, b
                        else:
                            mover, fixed = b, a
                        f0, f1 = _h_vband(fixed)
                        m_h = _rendered_line_count(mover) * _h_step(mover)
                        if _h_is_top(mover):
                            mover.pos_y = max(24, f0 - m_h - 6) if f0 - m_h - 6 >= 24 else min(safe_bottom_h - m_h, f1 + 6)
                        else:
                            if f0 - m_h - 6 >= 24:
                                mover.pos_y = max(24 + m_h, f0 - 6)
                            elif f1 + 6 + m_h <= safe_bottom_h:
                                mover.pos_y = min(safe_bottom_h, f1 + 6 + m_h)
                            else:
                                mover.pos_y = safe_bottom_h if (safe_bottom_h - f1) >= (f0 - 24) else (24 + m_h)
                    moved = True
            if not moved:
                break

    return tracks
