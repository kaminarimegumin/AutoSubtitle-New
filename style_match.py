"""Standalone M5 font/style matching; never imported by the main pipeline."""

from __future__ import annotations

import cv2
import json
import math
import re
import statistics
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ALLOWED_FONT_FILES = (
    "ResourceHanRoundedCN.ttf",
    "SourceHanSansCN-Heavy.otf",
    "SourceHanSansCN.otf",
    "SourceHanSerifCN-Heavy.otf",
)
DEFAULT_HEIGHT_RATIO = 1.5


@dataclass(frozen=True)
class AssStyle:
    name: str
    font_name: str
    font_size: float
    values: tuple[str, ...]


@dataclass(frozen=True)
class AssEvent:
    line_index: int
    dialogue_index: int
    style: str
    name: str
    start: str
    end: str
    text: str
    values: tuple[str, ...]


def _lines_without_endings(text: str) -> list[str]:
    return [line.rstrip("\r\n") for line in text.splitlines(keepends=True)]


def _field_index(fields: Sequence[str], name: str) -> int:
    try:
        return [field.strip().lower() for field in fields].index(name.lower())
    except ValueError as exc:
        raise ValueError(f"ASS Format is missing required field {name!r}") from exc


def _parse_ass(
    master_ass: str,
) -> tuple[list[str], list[str], dict[str, AssStyle], list[AssEvent]]:
    style_fields: list[str] = []
    event_fields: list[str] = []
    styles: dict[str, AssStyle] = {}
    events: list[AssEvent] = []
    section = ""

    for line_index, line in enumerate(_lines_without_endings(master_ass)):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip().lower()
            continue
        if section == "v4+ styles" and stripped.lower().startswith("format:"):
            style_fields = [part.strip() for part in line.split(":", 1)[1].split(",")]
        elif section == "events" and stripped.lower().startswith("format:"):
            event_fields = [part.strip() for part in line.split(":", 1)[1].split(",")]
        elif section == "v4+ styles" and stripped.lower().startswith("style:"):
            if not style_fields:
                raise ValueError("ASS Style encountered before its Format line")
            values = tuple(line.split(":", 1)[1].strip().split(",", len(style_fields) - 1))
            if len(values) != len(style_fields):
                raise ValueError(f"ASS Style field count mismatch on line {line_index + 1}")
            name = values[_field_index(style_fields, "Name")].strip()
            font_name = values[_field_index(style_fields, "Fontname")].strip()
            raw_size = values[_field_index(style_fields, "Fontsize")].strip()
            try:
                font_size = float(raw_size)
            except ValueError as exc:
                raise ValueError(f"Invalid Fontsize on ASS line {line_index + 1}") from exc
            styles[name] = AssStyle(name, font_name, font_size, values)
        elif section == "events" and stripped.lower().startswith("dialogue:"):
            if not event_fields:
                raise ValueError("ASS Dialogue encountered before its Format line")
            values = tuple(line.split(":", 1)[1].strip().split(",", len(event_fields) - 1))
            if len(values) != len(event_fields):
                raise ValueError(f"ASS Dialogue field count mismatch on line {line_index + 1}")
            events.append(
                AssEvent(
                    line_index=line_index,
                    dialogue_index=len(events),
                    style=values[_field_index(event_fields, "Style")].strip(),
                    name=values[_field_index(event_fields, "Name")].strip(),
                    start=values[_field_index(event_fields, "Start")].strip(),
                    end=values[_field_index(event_fields, "End")].strip(),
                    text=values[_field_index(event_fields, "Text")],
                    values=values,
                )
            )
    return style_fields, event_fields, styles, events


def parse_style_format(master_ass: str) -> list[str]:
    """Return the V4+ style Format fields in their original order."""
    style_fields, _, _, _ = _parse_ass(master_ass)
    if not style_fields:
        raise ValueError("No [V4+ Styles] Format line found")
    return style_fields


def parse_ass_styles(master_ass: str) -> dict[str, AssStyle]:
    """Parse style names, font names and sizes without rewriting the ASS."""
    _, _, styles, _ = _parse_ass(master_ass)
    if not styles:
        raise ValueError("No ASS styles found")
    return styles


def extract_video_file(master_ass: str) -> str | None:
    for line in _lines_without_endings(master_ass):
        if line.strip().lower().startswith("video file:"):
            value = line.split(":", 1)[1].strip()
            return value or None
    return None


def plain_event_text(text: str) -> str:
    plain = re.sub(r"\{[^}]*\}", "", text)
    plain = re.sub(r"\\[Nn]", " ", plain)
    return plain.replace(r"\h", " ").strip()


def existing_pos(text: str) -> list[float | int] | None:
    match = re.search(
        r"\\pos\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)", text
    )
    if not match:
        return None
    return [_clean_number(float(match.group(1))), _clean_number(float(match.group(2)))]


def _clean_number(value: float) -> float | int:
    return int(value) if float(value).is_integer() else float(value)


def _validate_bbox(bbox: Sequence[Any]) -> list[float | int]:
    if len(bbox) != 4:
        raise ValueError("OCR bbox must contain [x0, y0, x1, y1]")
    try:
        values = [float(value) for value in bbox]
    except (TypeError, ValueError) as exc:
        raise ValueError("OCR bbox coordinates must be numeric") from exc
    if not all(math.isfinite(value) for value in values):
        raise ValueError("OCR bbox coordinates must be finite")
    x0, y0, x1, y1 = values
    if x1 <= x0 or y1 <= y0:
        raise ValueError(f"Invalid OCR bbox: {bbox!r}")
    return [_clean_number(value) for value in values]


def bbox_center(bbox: Sequence[Any]) -> list[float | int]:
    x0, y0, x1, y1 = _validate_bbox(bbox)
    return [_clean_number((x0 + x1) / 2), _clean_number((y0 + y1) / 2)]


def bbox_to_font_size(
    bbox: Sequence[Any], height_ratio: float = DEFAULT_HEIGHT_RATIO
) -> int:
    if not math.isfinite(height_ratio) or height_ratio <= 0:
        raise ValueError("height_ratio must be a positive finite number")
    _, y0, _, y1 = _validate_bbox(bbox)
    # height_ratio = OCR 外框高度 / ASS 字号；本片人工样式 62、外框约 93 → 1.5。
    return max(1, math.floor((y1 - y0) / height_ratio + 0.5))


def load_font_manifest(
    font_dir: str | Path, manifest_path: str | Path
) -> list[dict[str, Any]]:
    """Load only explicitly allow-listed, OFL-1.1 licensed local fonts."""
    font_dir = Path(font_dir)
    manifest_path = Path(manifest_path)
    with manifest_path.open("r", encoding="utf-8-sig") as handle:
        manifest = json.load(handle)
    entries = manifest.get("fonts")
    if not isinstance(entries, list) or not entries:
        raise ValueError("Font manifest must contain a non-empty 'fonts' list")

    loaded: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Every font manifest entry must be an object")
        file_name = entry.get("file")
        if file_name not in ALLOWED_FONT_FILES:
            raise ValueError(f"Font is not allow-listed or has unconfirmed licensing: {file_name!r}")
        if file_name in seen:
            raise ValueError(f"Duplicate font manifest entry: {file_name}")
        seen.add(file_name)
        for key in ("font_name", "license", "license_url", "official_source"):
            if not isinstance(entry.get(key), str) or not entry[key].strip():
                raise ValueError(f"Font {file_name} is missing non-empty {key!r}")
        if entry["license"] != "OFL-1.1":
            raise ValueError(f"Font {file_name} must explicitly use OFL-1.1")
        if not entry["official_source"].startswith("https://"):
            raise ValueError(f"Font {file_name} needs an HTTPS official_source")
        path = font_dir / file_name
        if not path.is_file():
            raise FileNotFoundError(f"Licensed candidate font not found: {path}")
        try:
            # 当前 Pillow 的 FreeTypeFont 没有 __enter__，不能写成 with。
            font = ImageFont.truetype(str(path), 16)
            font.getname()
        except Exception as exc:
            raise ValueError(f"Pillow cannot load candidate font {path}: {exc}") from exc
        item = dict(entry)
        item["path"] = path
        loaded.append(item)
    return loaded


def _source_binary_mask(crop: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    if int(gray.min()) == int(gray.max()):
        return np.zeros_like(gray)
    _, white = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    black = cv2.bitwise_not(white)
    border = np.concatenate((gray[0, :], gray[-1, :], gray[1:-1, 0], gray[1:-1, -1]))

    def border_ratio(mask: np.ndarray) -> float:
        values = np.concatenate((mask[0, :], mask[-1, :], mask[1:-1, 0], mask[1:-1, -1]))
        return float(np.count_nonzero(values)) / max(1, values.size)

    # The less common border polarity is normally the centered subtitle ink.
    mask = white if border_ratio(white) <= border_ratio(black) else black
    if border.size == 0 or not np.any(mask):
        return np.zeros_like(gray)
    return mask


def _render_text_mask(text: str, font_path: Path, font_size: int) -> np.ndarray:
    if not text:
        raise ValueError("Cannot render empty subtitle text")
    font = ImageFont.truetype(str(font_path), font_size)
    probe = Image.new("L", (1, 1), 0)
    draw = ImageDraw.Draw(probe)
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
    padding = 4
    width = max(1, right - left + 2 * padding)
    height = max(1, bottom - top + 2 * padding)
    image = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(image)
    draw.text((padding - left, padding - top), text, font=font, fill=255)
    mask = np.asarray(image, dtype=np.uint8)
    points = cv2.findNonZero(mask)
    if points is None:
        raise ValueError(f"Font {font_path.name} rendered no visible pixels for {text!r}")
    x, y, width, height = cv2.boundingRect(points)
    return np.where(mask[y : y + height, x : x + width] > 0, 255, 0).astype(np.uint8)


def _fit_mask_height(mask: np.ndarray, target_width: int, target_height: int) -> np.ndarray:
    source_height, source_width = mask.shape
    scaled_width = max(1, round(source_width * target_height / source_height))
    resized = cv2.resize(mask, (scaled_width, target_height), interpolation=cv2.INTER_NEAREST)
    canvas = np.zeros((target_height, target_width), dtype=np.uint8)
    if scaled_width >= target_width:
        start = (scaled_width - target_width) // 2
        canvas[:] = resized[:, start : start + target_width]
    else:
        start = (target_width - scaled_width) // 2
        canvas[:, start : start + scaled_width] = resized
    return canvas


def _iou(first: np.ndarray, second: np.ndarray) -> float:
    union = np.count_nonzero(np.logical_or(first, second))
    if not union:
        return 0.0
    return float(np.count_nonzero(np.logical_and(first, second)) / union)


def _edges(mask: np.ndarray) -> np.ndarray:
    contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
    edges = np.zeros_like(mask)
    if contours:
        cv2.drawContours(edges, contours, -1, 255, 1)
    return edges


def _outline_distance_score(source_edges: np.ndarray, candidate_edges: np.ndarray) -> float:
    if not np.any(source_edges) or not np.any(candidate_edges):
        return 0.0
    to_source = cv2.distanceTransform(255 - source_edges, cv2.DIST_L2, 3)
    to_candidate = cv2.distanceTransform(255 - candidate_edges, cv2.DIST_L2, 3)
    candidate_distances = to_source[candidate_edges > 0]
    source_distances = to_candidate[source_edges > 0]
    mean_distance = (float(candidate_distances.mean()) + float(source_distances.mean())) / 2
    diagonal = math.hypot(*source_edges.shape)
    return max(0.0, 1.0 - 10.0 * mean_distance / max(1.0, diagonal))


def contour_similarity(source_crop: np.ndarray, rendered_mask: np.ndarray) -> dict[str, float]:
    """Compare a rendered glyph mask with a source crop using filled/contour IoU."""
    source_mask = _source_binary_mask(source_crop)
    target_height, target_width = source_mask.shape
    candidate_mask = _fit_mask_height(rendered_mask, target_width, target_height)
    source_edges = _edges(source_mask)
    candidate_edges = _edges(candidate_mask)
    mask_iou = _iou(source_mask, candidate_mask)
    contour_iou = _iou(source_edges, candidate_edges)
    distance_score = _outline_distance_score(source_edges, candidate_edges)
    score = 0.45 * mask_iou + 0.35 * contour_iou + 0.20 * distance_score
    return {
        "score": round(score, 6),
        "mask_iou": round(mask_iou, 6),
        "contour_iou": round(contour_iou, 6),
        "outline_distance_score": round(distance_score, 6),
    }


Scorer = Callable[[str, np.ndarray, Path, int], float | Mapping[str, Any]]


class StyleMatcher:
    """Match main dialogue events to OCR rows and produce an independent report."""

    def __init__(
        self,
        font_dir: str | Path,
        manifest_path: str | Path,
        *,
        height_ratio: float = DEFAULT_HEIGHT_RATIO,
        scorer: Scorer | None = None,
    ) -> None:
        if not math.isfinite(height_ratio) or height_ratio <= 0:
            raise ValueError("height_ratio must be a positive finite number")
        self.height_ratio = float(height_ratio)
        self.fonts = load_font_manifest(font_dir, manifest_path)
        self.scorer = scorer

    def _candidate_report(
        self,
        font: Mapping[str, Any],
        text: str,
        crop: np.ndarray | None,
        font_size: int,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
            "file": font["file"],
            "font_name": font["font_name"],
            "license": font["license"],
            "license_url": font["license_url"],
            "official_source": font["official_source"],
            "score": None,
            "status": "unavailable" if crop is None else "pending",
        }
        if crop is None:
            return result
        try:
            if self.scorer is None:
                rendered = _render_text_mask(text, font["path"], font_size)
                details = contour_similarity(crop, rendered)
            else:
                scored = self.scorer(text, crop, font["path"], font_size)
                details = dict(scored) if isinstance(scored, Mapping) else {"score": scored}
            score = float(details["score"])
            if not math.isfinite(score) or not 0.0 <= score <= 1.0:
                raise ValueError("scorer must return a finite score in [0, 1]")
            result.update(details)
            result["score"] = round(score, 6)
            result["status"] = "ok"
        except Exception as exc:
            result["status"] = "unavailable"
            result["error"] = f"{type(exc).__name__}: {exc}"
        return result

    def _read_crops(
        self,
        pairs: Sequence[tuple[AssEvent, Mapping[str, Any], list[float | int]]],
        video_path: str,
    ) -> tuple[list[np.ndarray | None], list[str]]:
        crops: list[np.ndarray | None] = [None] * len(pairs)
        warnings: list[str] = []
        capture = cv2.VideoCapture(video_path)
        if not capture.isOpened():
            capture.release()
            return crops, [f"Cannot open video; all source scores unavailable: {video_path}"]
        try:
            for index, (_, row, bbox) in enumerate(pairs):
                n = row.get("n", index + 1)
                frame_number = row["frame"]
                if not capture.set(cv2.CAP_PROP_POS_FRAMES, frame_number):
                    warnings.append(f"n={n}: cannot seek representative frame {frame_number}")
                    continue
                ok, frame = capture.read()
                if not ok or frame is None:
                    warnings.append(f"n={n}: cannot read representative frame {frame_number}")
                    continue
                frame_height, frame_width = frame.shape[:2]
                x0, y0, x1, y1 = [int(round(float(value))) for value in bbox]
                if x0 < 0 or y0 < 0 or x1 > frame_width or y1 > frame_height:
                    warnings.append(
                        f"n={n}: bbox {bbox} exceeds full frame {frame_width}x{frame_height}"
                    )
                    continue
                crop = frame[y0:y1, x0:x1]
                if crop.size == 0:
                    warnings.append(f"n={n}: empty source crop at frame {frame_number}")
                    continue
                crops[index] = crop.copy()
        finally:
            capture.release()
        return crops, warnings

    def match(
        self,
        master_ass: str,
        boxes: Sequence[Mapping[str, Any]],
        video_path: str | Path | None = None,
    ) -> dict[str, Any]:
        """Pair non-independent events with OCR rows in their original 20-item order."""
        _, _, styles, events = _parse_ass(master_ass)
        main_events = [event for event in events if "[独立" not in event.name]
        if len(main_events) != len(boxes):
            raise ValueError(
                f"Main dialogue/OCR row count mismatch: {len(main_events)} != {len(boxes)}"
            )
        resolved_video = str(video_path) if video_path is not None else extract_video_file(master_ass)
        if not resolved_video:
            raise ValueError("No video supplied and master ASS has no Video File entry")

        pairs: list[tuple[AssEvent, Mapping[str, Any], list[float | int]]] = []
        for index, (event, row) in enumerate(zip(main_events, boxes, strict=True)):
            if not isinstance(row, Mapping) or not isinstance(row.get("boxes"), list):
                raise ValueError(f"OCR row {index + 1} must contain a boxes list")
            if not row["boxes"]:
                raise ValueError(f"OCR row {index + 1} has no boxes")
            frame = row.get("frame")
            if isinstance(frame, bool) or not isinstance(frame, int) or frame < 0:
                raise ValueError(f"OCR row {index + 1} has invalid frame {frame!r}")
            candidates = []
            for box in row["boxes"]:
                if not isinstance(box, Mapping) or "box" not in box:
                    raise ValueError(f"OCR row {index + 1} contains an invalid box")
                validated = _validate_bbox(box["box"])
                candidates.append((float(validated[1]) + float(validated[3]), validated))
            bbox = max(candidates, key=lambda item: item[0])[1]
            pairs.append((event, row, bbox))

        crops, warnings = self._read_crops(pairs, resolved_video)
        segments: list[dict[str, Any]] = []
        for index, ((event, row, bbox), crop) in enumerate(zip(pairs, crops, strict=True)):
            if event.style not in styles:
                raise ValueError(f"Dialogue n={row.get('n', index + 1)} uses unknown style {event.style!r}")
            style = styles[event.style]
            text = plain_event_text(event.text)
            proposed_size = bbox_to_font_size(bbox, self.height_ratio)
            candidates = [
                self._candidate_report(font, text, crop, proposed_size) for font in self.fonts
            ]
            for candidate in candidates:
                if candidate["status"] != "ok" and crop is not None:
                    warnings.append(
                        f"n={row.get('n', index + 1)} font={candidate['file']}: "
                        f"{candidate.get('error', 'score unavailable')}"
                    )
            usable = [candidate for candidate in candidates if candidate["score"] is not None]
            best = max(usable, key=lambda candidate: candidate["score"]) if usable else None
            segments.append(
                {
                    "n": row.get("n", index + 1),
                    "frame": row["frame"],
                    "source": {
                        "dialogue_index": event.dialogue_index,
                        "start": event.start,
                        "end": event.end,
                        "style": event.style,
                        "name": event.name,
                        "text": text,
                        "raw_text": event.text,
                    },
                    "bbox": bbox,
                    "pos": bbox_center(bbox),
                    "current": {
                        "font_name": style.font_name,
                        "font_size": _clean_number(style.font_size),
                        "pos": existing_pos(event.text),
                    },
                    "proposed": {
                        "font_name": best["font_name"] if best else None,
                        "font_size": proposed_size,
                    },
                    "font_candidates": candidates,
                    "source_crop_available": crop is not None,
                }
            )

        candidate_averages: list[dict[str, Any]] = []
        for font_index, font in enumerate(self.fonts):
            scores = [
                segment["font_candidates"][font_index]["score"]
                for segment in segments
                if segment["font_candidates"][font_index]["score"] is not None
            ]
            candidate_averages.append(
                {
                    "file": font["file"],
                    "font_name": font["font_name"],
                    "license": font["license"],
                    "license_url": font["license_url"],
                    "official_source": font["official_source"],
                    "average_score": round(statistics.mean(scores), 6) if scores else None,
                    "scored_segments": len(scores),
                }
            )
        ranked = [item for item in candidate_averages if item["average_score"] is not None]
        winner = max(ranked, key=lambda item: item["average_score"]) if ranked else None
        sizes = [segment["proposed"]["font_size"] for segment in segments]
        median_size = _clean_number(float(statistics.median(sizes))) if sizes else None
        inherited = {"source": "inherited", "image_inferred": False}
        return {
            "schema": "autosubtitle.m5.style.v1",
            "draft_requires_human_review": True,
            "coordinate_space": "full_frame",
            "height_ratio": self.height_ratio,
            "video": resolved_video,
            "segments": segments,
            "overall": {
                "winner": winner,
                "median_proposed_font_size": median_size,
                "candidate_average_scores": candidate_averages,
            },
            "inner_outline": dict(inherited),
            "outer_outline": dict(inherited),
            "warnings": warnings,
            "limitations": [
                "OCR boxes and glyph-mask scores are approximate and do not prove the original typeface.",
                "Fontsize is bbox_height / height_ratio; event pos and inline colour/font overrides stay unchanged.",
                "Inner/outer outlines are inherited from ASS styles, never inferred from image pixels.",
                "Only full-frame coordinates are supported; no PlayRes/video rescaling is performed.",
                "Fonts sharing an ASS family name cannot be distinguished by weight without changing inherited Bold.",
            ],
        }

    def apply(self, master_ass: str, report: Mapping[str, Any]) -> str:
        """Return an ASS copy with only style-table Fontname/Fontsize changed."""
        overall = report.get("overall", {})
        winner = overall.get("winner") if isinstance(overall, Mapping) else None
        font_size = overall.get("median_proposed_font_size") if isinstance(overall, Mapping) else None
        if not isinstance(winner, Mapping) or not winner.get("font_name") or font_size is None:
            raise ValueError("Cannot apply a report without an overall winner and median font size")
        return apply_style_updates(master_ass, str(winner["font_name"]), float(font_size))


def apply_style_updates(master_ass: str, font_name: str, font_size: float) -> str:
    if not font_name or not math.isfinite(font_size) or font_size <= 0:
        raise ValueError("A non-empty font name and positive finite font size are required")
    style_fields = parse_style_format(master_ass)
    font_name_index = _field_index(style_fields, "Fontname")
    font_size_index = _field_index(style_fields, "Fontsize")
    output: list[str] = []
    section = ""
    for raw_line in master_ass.splitlines(keepends=True):
        line = raw_line.rstrip("\r\n")
        ending = raw_line[len(line) :]
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip().lower()
        if section == "v4+ styles" and stripped.lower().startswith("style:"):
            prefix, payload = line.split(":", 1)
            values = payload.split(",", len(style_fields) - 1)
            if len(values) != len(style_fields):
                raise ValueError("ASS Style field count mismatch during apply")
            values[font_name_index] = font_name
            values[font_size_index] = str(_clean_number(font_size))
            raw_line = prefix + ":" + ",".join(values) + ending
        output.append(raw_line)
    return "".join(output)
