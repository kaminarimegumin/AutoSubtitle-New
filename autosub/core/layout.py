# -*- coding: utf-8 -*-
"""JackBlock 2D collision-free subtitle layout engine."""
from __future__ import annotations

from autosub.config.schema import ProjectConfig
from autosub.core.models import Track, VideoMeta


def _overlaps_ms(a: Track, b: Track, tol_ms: int = 80) -> bool:
    return (a.start_ms < b.end_ms - tol_ms) and (b.start_ms < a.end_ms - tol_ms)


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
        if y1 < cfg.face_flip_y_thresh:
            tr.placement = "below_jp"
            tr.alignment = 8
            tr.pos_x = center_x
            tr.pos_y = int(round(min(0.92, y2) * ph)) + gap_px
        else:
            tr.placement = "above_jp"
            tr.alignment = 2
            tr.pos_x = center_x
            tr.pos_y = max(line_step, int(round(y1 * ph)) - gap_px)

    # Resolve simultaneous vertical dialogue stacking: group nearby concurrent CN lines only!
    if cfg.is_vertical and len(dlg_tracks) > 1:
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
                    if o.id in visited or not _overlaps_ms(cur, o):
                        continue
                    vgap = max(cur.bbox[1] - o.bbox[3], o.bbox[1] - cur.bbox[3])
                    if vgap <= 0.16:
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
