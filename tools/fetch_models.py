#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Download PP-OCRv6 (base/hq) and optional PP-OCRv5 CJK fallback ONNX models.

Zero third-party dependencies. All URLs point to verified Apache-2.0 upstream releases:
- ModelScope: https://www.modelscope.cn/models/RapidAI/RapidOCR (tag v3.9.2)
- Hugging Face: DjB314/RapidOCR (v3.9.2 mirror) & monkt/paddleocr-onnx

Usage:
    python tools/fetch_models.py --preset base       # ~30 MB (det_small + rec_small + dict)
    python tools/fetch_models.py --preset hq         # ~184 MB (adds rec_medium + rec_cjk_v5)
    python tools/fetch_models.py --preset hq --dry-run
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

MODEL_SPECS: list[dict[str, object]] = [
    {
        "id": "v6_det_small",
        "preset": "base",
        "dest": "models/ppocrv6/PP-OCRv6_det_small.onnx",
        "sha256": "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f",
        "urls": {
            "modelscope": "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.9.2/onnx/PP-OCRv6/det/PP-OCRv6_det_small.onnx",
            "huggingface": "https://huggingface.co/DjB314/RapidOCR/resolve/main/v3.9.2/onnx/PP-OCRv6/det/PP-OCRv6_det_small.onnx",
            "hf-mirror": "https://hf-mirror.com/DjB314/RapidOCR/resolve/main/v3.9.2/onnx/PP-OCRv6/det/PP-OCRv6_det_small.onnx",
        },
    },
    {
        "id": "v6_rec_small",
        "preset": "base",
        "dest": "models/ppocrv6/PP-OCRv6_rec_small.onnx",
        "sha256": "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884",
        "urls": {
            "modelscope": "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.9.2/onnx/PP-OCRv6/rec/PP-OCRv6_rec_small.onnx",
            "huggingface": "https://huggingface.co/DjB314/RapidOCR/resolve/main/v3.9.2/onnx/PP-OCRv6/rec/PP-OCRv6_rec_small.onnx",
            "hf-mirror": "https://hf-mirror.com/DjB314/RapidOCR/resolve/main/v3.9.2/onnx/PP-OCRv6/rec/PP-OCRv6_rec_small.onnx",
        },
    },
    {
        "id": "v6_dict",
        "preset": "base",
        "dest": "models/ppocrv6/ppocrv6_dict.txt",
        "sha256": "b5f2bfe2bdd94484",
        "sha256_prefix_only": True,
        "urls": {
            "modelscope": "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.9.2/paddle/PP-OCRv6/rec/PP-OCRv6_rec_small/ppocrv6_dict.txt",
            "huggingface": "https://huggingface.co/DjB314/RapidOCR/resolve/main/v3.9.2/paddle/PP-OCRv6/rec/PP-OCRv6_rec_small/ppocrv6_dict.txt",
            "hf-mirror": "https://hf-mirror.com/DjB314/RapidOCR/resolve/main/v3.9.2/paddle/PP-OCRv6/rec/PP-OCRv6_rec_small/ppocrv6_dict.txt",
        },
    },
    {
        "id": "v6_rec_medium",
        "preset": "hq",
        "dest": "models/ppocrv6/PP-OCRv6_rec_medium.onnx",
        "sha256": "eef444829dbbe18d7fea59a3f6eb75647518d2b3a9568d27c92e42940204894b",
        "urls": {
            "modelscope": "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.9.2/onnx/PP-OCRv6/rec/PP-OCRv6_rec_medium.onnx",
            "huggingface": "https://huggingface.co/DjB314/RapidOCR/resolve/main/v3.9.2/onnx/PP-OCRv6/rec/PP-OCRv6_rec_medium.onnx",
            "hf-mirror": "https://hf-mirror.com/DjB314/RapidOCR/resolve/main/v3.9.2/onnx/PP-OCRv6/rec/PP-OCRv6_rec_medium.onnx",
        },
    },
    {
        "id": "v5_rec_cjk",
        "preset": "hq",
        "dest": "models/ppocrv5/rec_cjk_v5.onnx",
        "sha256": "26fa4f47060f58e25962b9af6beaee05c8182b90e026c4ecc6db165d9dfdc38a",
        "urls": {
            "huggingface": "https://huggingface.co/monkt/paddleocr-onnx/resolve/main/languages/chinese/rec.onnx",
            "hf-mirror": "https://hf-mirror.com/monkt/paddleocr-onnx/resolve/main/languages/chinese/rec.onnx",
        },
    },
    {
        "id": "v5_dict_cjk",
        "preset": "hq",
        "dest": "models/ppocrv5/dict_cjk_v5.txt",
        "sha256": "d1979e9f794c464c",
        "sha256_prefix_only": True,
        "urls": {
            "huggingface": "https://huggingface.co/monkt/paddleocr-onnx/resolve/main/languages/chinese/dict.txt",
            "hf-mirror": "https://hf-mirror.com/monkt/paddleocr-onnx/resolve/main/languages/chinese/dict.txt",
        },
    },
]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _matches_hash(path: Path, spec: dict[str, object]) -> bool:
    expected = str(spec.get("sha256") or "").lower()
    if not expected:
        return True
    actual = _sha256_file(path).lower()
    if spec.get("sha256_prefix_only"):
        return actual.startswith(expected)
    return actual == expected


def _candidate_urls(spec: dict[str, object], mirror: str) -> list[tuple[str, str]]:
    url_map = spec["urls"]
    assert isinstance(url_map, dict)
    if mirror != "auto":
        if mirror in url_map:
            return [(mirror, str(url_map[mirror]))]
        return [(k, str(v)) for k, v in url_map.items()]
    order = ("modelscope", "huggingface", "hf-mirror")
    return [(k, str(url_map[k])) for k in order if k in url_map]


def _download_file(url: str, dst: Path) -> None:
    tmp = dst.with_suffix(dst.suffix + ".part")
    dst.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, "wb") as f:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            next_mark = 10 * 1024 * 1024
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if done >= next_mark:
                    next_mark += 10 * 1024 * 1024
                    if total > 0:
                        print(f"    {done / 1048576:.1f} / {total / 1048576:.1f} MB ({done * 100 / total:.0f}%)", flush=True)
                    else:
                        print(f"    {done / 1048576:.1f} MB", flush=True)
        shutil.move(str(tmp), str(dst))
        print(f"  [完成] {dst.name} ({dst.stat().st_size / 1048576:.2f} MB, {time.perf_counter() - t0:.1f}s)", flush=True)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Fetch ONNX OCR models for AutoSubtitle v2.")
    ap.add_argument("--preset", choices=("base", "hq", "all"), default="hq", help="base (~30MB) or hq/all (~184MB)")
    ap.add_argument("--mirror", choices=("auto", "modelscope", "huggingface", "hf-mirror"), default="auto")
    ap.add_argument("--dry-run", action="store_true", help="List target files and URLs without downloading")
    args = ap.parse_args(argv)

    want_hq = args.preset in ("hq", "all")
    selected = [s for s in MODEL_SPECS if s["preset"] == "base" or (want_hq and s["preset"] == "hq")]

    print(f"AutoSubtitle v2 模型清单 (preset={args.preset}, mirror={args.mirror}):")
    for spec in selected:
        dst = ROOT / str(spec["dest"])
        cands = _candidate_urls(spec, args.mirror)
        if args.dry_run:
            status = "已存在" if dst.is_file() else "待下载"
            print(f"  - [{status}] {spec['dest']}")
            for m_name, url in cands:
                print(f"      ({m_name}) {url}")
            continue

        if dst.is_file() and _matches_hash(dst, spec):
            print(f"  [跳过] {spec['dest']}（已存在且 SHA-256 校验通过）", flush=True)
            continue

        last_err: Exception | None = None
        for m_name, url in cands:
            print(f"  [下载] {spec['dest']} <- {m_name}", flush=True)
            try:
                _download_file(url, dst)
                if not _matches_hash(dst, spec):
                    dst.unlink(missing_ok=True)
                    raise ValueError(f"SHA-256 mismatch for {spec['dest']}")
                last_err = None
                break
            except Exception as exc:
                last_err = exc
                print(f"    [回退] {m_name} 失败: {exc}", file=sys.stderr, flush=True)
        if last_err is not None:
            print(f"  [失败] 无法下载 {spec['dest']}: {last_err}", file=sys.stderr)
            return 1

    print("全部完成。" if not args.dry_run else "Dry-run 结束。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
