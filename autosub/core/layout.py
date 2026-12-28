# -*- coding: utf-8 -*-
"""JackBlock 2D collision-free subtitle layout engine."""
from __future__ import annotations

from autosub.config.schema import ProjectConfig
from autosub.core.models import Track, VideoMeta


def _overlaps_ms(a: Track, b: Track, tol_ms: int = 80) -> bool:
    return (a.start_ms < b.end_ms - tol_ms) and (b.start_ms < a.end_ms - tol_ms)


def _vertical_iou(a: Track, b: Track) -> float:
    inter = max(0.0, min(a.bbox[3], b.bbox[3]) - max(a.bbox[1], b.bbox[1]))
    union = max(1e-6, max(a.bbox[3], b.bbox[3]) - min(a.bbox[1], b.bbox[1]))
    return inter / union


def _quantize_row_anchors(tracks: list[Track], tol: float = 0.026) -> dict[str, tuple[float, float]]:
    """Stabilize Y anchors per original JP row so lines on the same row share ONE exact pos_y.

    Tracks distinct vertical rows faithfully while eliminating ±15-46px glyph-height bounce
    (e.g., exclamation marks or tildes).
    """
    anchors: dict[str, tuple[float, float]] = {}

    def _cluster_axis(items: list[Track], get_val, compute_anchor, is_top: bool) -> None:
        clusters: list[dict] = []
        for tr in sorted(items, key=get_val):
            v = get_val(tr)
            best = None
            best_d = 999.0
            for cl in clusters:
                d = abs(v - cl["med"])
                if d <= tol and d < best_d:
                    best_d = d
                    best = cl
            if best is not None:
                best["vals"].append(v)
                best["vals"].sort()
                m = len(best["vals"])
                best["med"] = best["vals"][m // 2]
                best["tracks"].append(tr)
            else:
                clusters.append({"vals": [v], "med": v, "tracks": [tr]})
        for cl in clusters:
            anc = compute_anchor(cl["vals"]) if len(cl["vals"]) >= 2 else cl["vals"][0]
            for tr in cl["tracks"]:
                cur_a1, cur_a2 = anchors.get(tr.id, (tr.bbox[1], tr.bbox[3]))
                anchors[tr.id] = (anc, cur_a2) if is_top else (cur_a1, anc)

    above_items = [t for t in tracks if t.kind == "dialogue" and t.placement == "above_jp"]
    below_items = [t for t in tracks if t.kind == "dialogue" and t.placement == "below_jp"]
    _cluster_axis(
        above_items,
        lambda t: t.bbox[1],
        lambda vs: max(min(vs), vs[len(vs) // 2] - 0.012),
        is_top=True,
    )
    _cluster_axis(
        below_items,
        lambda t: t.bbox[3],
        lambda vs: min(max(vs), vs[len(vs) // 2] + 0.010),
        is_top=False,
    )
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
            tr.alignment = 7 if x1 < 0.35 else 8
            tr.pos_x = cfg.style_note.margin_l if tr.alignment == 7 else cx
            tr.pos_y = int(round(max(0.02, y1) * ph))
            continue

        if tr.kind == "card":
            # Flip ability card CN below banner if an active dialogue sits right above it (matches JackBlock 02_guess_color@32s!)
            crowded_above = any(
                _overlaps_ms(tr, d) and d.bbox[3] <= tr.bbox[1] + 0.04 and (tr.bbox[1] - d.bbox[3]) < 0.08
                for d in dlg_tracks
            )
            if crowded_above:
                tr.placement = "below_jp"
                tr.alignment = 8
                tr.pos_x = center_x
                tr.pos_y = int(round(min(0.94, y2 + 0.008) * ph))
            else:
                tr.placement = "above_jp"
                tr.alignment = 2
                tr.pos_x = center_x
                tr.pos_y = int(round(max(0.08, y1 - 0.006) * ph))
            continue

        if tr.kind == "decor":
            tr.placement = "in_place"
            continue

        # --- Dialogue tracks ---
        if not cfg.is_vertical:
            # Horizontal: default bilingual bottom, jump to top_avoid if concurrent lower nameplate/card exists
            has_bottom_card = any(_overlaps_ms(tr, c) and c.bbox[3] > 0.65 for c in card_tracks)
            if has_bottom_card:
                tr.placement = "top_avoid"
                tr.alignment = 8
                tr.pos_x = center_x
                tr.pos_y = 32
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

    # Stabilize vertical Y anchors per original JP row (zero bounce on same row!)
    if cfg.is_vertical and dlg_tracks:
        row_anchors = _quantize_row_anchors(dlg_tracks)
        for tr in dlg_tracks:
            if tr.id not in row_anchors:
                continue
            ay1, ay2 = row_anchors[tr.id]
            if tr.placement == "below_jp":
                tr.pos_y = int(round(min(0.92, ay2) * ph)) + gap_px
            elif tr.placement == "above_jp":
                tr.pos_y = max(line_step, int(round(ay1 * ph)) - gap_px)

    # Resolve simultaneous vertical dialogue stacking: clique-constrained vertical coupling
    # so long-lived upper tracks never transitively cascade non-overlapping sequential lines.
    if cfg.is_vertical and len(dlg_tracks) > 1:
        def _cn_band(tr: Track) -> tuple[int, int]:
            if tr.placement == "below_jp":
                return (tr.pos_y, tr.pos_y + line_step)
            return (tr.pos_y - line_step, tr.pos_y)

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
            if all(o.placement == "above_jp" for o in cluster):
                top_jp_y = int(round(min(o.bbox[1] for o in cluster) * ph))
                n = len(cluster)
                for idx, o in enumerate(cluster):
                    # idx=0 (top speaker) sits highest; idx=n-1 sits directly above JP block
                    o.pos_x = center_x
                    o.alignment = 2
                    o.pos_y = max(line_step, top_jp_y - gap_px - (n - 1 - idx) * line_step)
            elif any(o.placement == "below_jp" for o in cluster):
                bot_jp_y = int(round(max(o.bbox[3] for o in cluster) * ph))
                for idx, o in enumerate(cluster):
                    o.pos_x = center_x
                    o.alignment = 8
                    o.pos_y = min(ph - line_step, bot_jp_y + gap_px + idx * line_step)

    return tracks
