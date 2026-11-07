"""Independent CLI for AutoSubtitle M5 style matching."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Sequence

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from style_match import StyleMatcher, extract_video_file  # noqa: E402


def _read_text(path: Path) -> str:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return handle.read()


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=path.parent,
            prefix=path.name + ".",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_name = handle.name
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
    except Exception:
        if temporary_name is not None:
            Path(temporary_name).unlink(missing_ok=True)
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Match an ASS master against OCR boxes without entering engine/cli."
    )
    parser.add_argument("input", type=Path, help="input master ASS; never overwritten")
    parser.add_argument("--boxes", type=Path, required=True, help="OCR boxes JSON")
    parser.add_argument("--video", type=Path, help="real video; defaults to ASS Video File")
    parser.add_argument("--font-dir", type=Path, required=True, help="licensed font directory")
    parser.add_argument("--manifest", type=Path, required=True, help="font library JSON")
    parser.add_argument("--height-ratio", type=float, default=1.5)
    parser.add_argument(
        "--report-only", action="store_true", help="write only the JSON report, not styled ASS"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    input_path = args.input.resolve()
    boxes_path = args.boxes.resolve()
    manifest_path = args.manifest.resolve()
    report_path = input_path.with_name(input_path.stem + ".m5.style.json")
    styled_path = input_path.with_name(input_path.stem + ".m5.styled.master.ass")
    protected_inputs = {input_path, boxes_path, manifest_path}
    for output_path in (report_path, styled_path):
        if output_path.resolve() in protected_inputs:
            parser.error(f"refusing to overwrite input: {output_path}")

    try:
        master_ass = _read_text(input_path)
        with boxes_path.open("r", encoding="utf-8-sig") as handle:
            boxes = json.load(handle)
        if not isinstance(boxes, list):
            raise ValueError("OCR boxes JSON must be a list")

        video_path = args.video
        if video_path is None:
            video_value = extract_video_file(master_ass)
            if not video_value:
                raise ValueError("--video is required when the ASS has no Video File")
            video_path = Path(video_value)
            if not video_path.is_absolute():
                video_path = input_path.parent / video_path

        matcher = StyleMatcher(
            args.font_dir,
            manifest_path,
            height_ratio=args.height_ratio,
        )
        report = matcher.match(master_ass, boxes, video_path=video_path.resolve())
        report_json = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        _atomic_write_text(report_path, report_json)
        print(f"report: {report_path}")

        if not args.report_only:
            styled_ass = matcher.apply(master_ass, report)
            _atomic_write_text(styled_path, styled_ass)
            print(f"styled ASS: {styled_path}")
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        parser.exit(2, f"match_style: error: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
