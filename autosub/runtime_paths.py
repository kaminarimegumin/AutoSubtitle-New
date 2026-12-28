# -*- coding: utf-8 -*-
"""Portable runtime path resolution for ONNX models, ffmpeg/ffprobe, and fonts.

Zero hardcoded machine paths: works identically from repo source, Python Embeddable
portable green packages, and frozen executables.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path


def get_app_root() -> Path:
    """Return root directory containing `models/`, `bin/`, `fonts/`, and `autosub/`."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def _candidate_roots() -> list[Path]:
    root = get_app_root()
    roots = [root]
    exe_parent = Path(sys.executable).resolve().parent
    if exe_parent != root:
        roots.append(exe_parent)
    if exe_parent.parent != root and exe_parent.parent not in roots:
        roots.append(exe_parent.parent)
    return roots


def resolve_model_path(explicit: str, *rel_candidates: str) -> str:
    """Resolve an explicit path if valid, otherwise search portable relative locations."""
    if explicit and explicit.strip():
        p = Path(explicit.strip())
        if p.exists():
            return str(p)
        for root in _candidate_roots():
            cp = root / p
            if cp.exists():
                return str(cp)
    for root in _candidate_roots():
        for rel in rel_candidates:
            cp = root / rel
            if cp.exists():
                return str(cp)
    # Dev-only last fallback for sibling sandbox folder (never required in packaged builds)
    dev_sandbox = get_app_root().parent / "_p0b_v6_sandbox" / "models"
    for rel in rel_candidates:
        cp = dev_sandbox / Path(rel).name
        if cp.exists():
            return str(cp)
    # Return canonical relative target so error messages stay readable
    if rel_candidates:
        return str(get_app_root() / rel_candidates[0])
    return explicit


def default_det_model() -> str:
    return resolve_model_path("", "models/ppocrv6/PP-OCRv6_det_small.onnx")


def default_rec_model(prefer_small: bool = False) -> str:
    if prefer_small:
        return resolve_model_path(
            "",
            "models/ppocrv6/PP-OCRv6_rec_small.onnx",
            "models/ppocrv6/PP-OCRv6_rec_medium.onnx",
        )
    return resolve_model_path(
        "",
        "models/ppocrv6/PP-OCRv6_rec_medium.onnx",
        "models/ppocrv6/PP-OCRv6_rec_small.onnx",
    )


def default_rec_dict() -> str:
    return resolve_model_path("", "models/ppocrv6/ppocrv6_dict.txt")


def default_secondary_rec_paths() -> tuple[str, str] | None:
    """Return `(rec_cjk_v5.onnx, dict_cjk_v5.txt)` if present locally, else `None`."""
    for root in _candidate_roots():
        dm = root / "models" / "ppocrv5" / "rec_cjk_v5.onnx"
        dd = root / "models" / "ppocrv5" / "dict_cjk_v5.txt"
        if dm.exists() and dd.exists():
            return (str(dm), str(dd))
    return None


def resolve_binary(name: str) -> str:
    """Prefer bundled `bin/<name>.exe`, then system PATH, then bare executable name."""
    exe_name = name if name.lower().endswith(".exe") else f"{name}.exe"
    for root in _candidate_roots():
        for rel in (f"bin/{exe_name}", exe_name):
            cp = root / rel
            if cp.exists():
                return str(cp)
    found = shutil.which(name) or shutil.which(exe_name)
    return found or name
