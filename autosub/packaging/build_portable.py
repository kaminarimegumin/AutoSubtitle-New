# -*- coding: utf-8 -*-
"""Build Route-1 portable DirectML green package (+ optional HQ addon & group-internal zip).

Route 1 (`onnxruntime-directml`) works across NVIDIA, AMD, Intel iGPU, and CPU-only Windows PCs
with zero CUDA Toolkit download and zero PyInstaller AV false-positives.

Security guarantee:
- The public package (`AutoSubtitle_v2_Portable_DirectML.zip`) and staging folder NEVER contain
  `.env`, `.env.local`, or `dropped_videos/`.
- If `--with-group-internal-zip` is explicitly passed, a separate
  `AutoSubtitle_v2_Portable_DirectML_GroupInternal_DO_NOT_UPLOAD.zip` is written with `.env`
  injected strictly inside that archive (never written to the staging directory).
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

from autosub.runtime_paths import get_app_root, resolve_binary

PY_EMBED_VER = "3.12.9"
PY_EMBED_URL = f"https://www.python.org/ftp/python/{PY_EMBED_VER}/python-{PY_EMBED_VER}-embed-amd64.zip"
GET_PIP_URL = "https://bootstrap.pypa.io/get-pip.py"
PORTABLE_PACKAGES = [
    "onnxruntime-directml",
    "opencv-python-headless",
    "numpy<2.3",
    "httpx",
    "psutil",
]

_EXCLUDED_TOP_NAMES = {".env", ".env.local", "dropped_videos"}
_EXCLUDED_SUFFIXES = {".pyc", ".pyo"}
_GROUP_INTERNAL_ZIP_NAME = "AutoSubtitle_v2_Portable_DirectML_GroupInternal_DO_NOT_UPLOAD.zip"
_GROUP_INTERNAL_WARNING_NAME = "【仅限字幕组内私发_切勿上传GitHub】.txt"


def _download(url: str, dst: Path) -> Path:
    if dst.exists() and dst.stat().st_size > 10_000:
        return dst
    dst.parent.mkdir(parents=True, exist_ok=True)
    print(f"  [下载] {url} -> {dst.name} ...", flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=180) as resp, open(dst, "wb") as f:
        shutil.copyfileobj(resp, f)
    return dst


def _write_crlf(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")
    path.write_bytes(data)


def _should_skip_in_clean_zip(rel_path: Path) -> bool:
    parts = rel_path.parts
    if not parts:
        return True
    if parts[0] in _EXCLUDED_TOP_NAMES:
        return True
    if any(p == "__pycache__" or p == "dropped_videos" for p in parts):
        return True
    name = rel_path.name
    if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
        return True
    if rel_path.suffix.lower() in _EXCLUDED_SUFFIXES:
        return True
    return False


def _zip_dir(
    src_dir: Path,
    out_zip: Path,
    *,
    extra_entries: dict[str, bytes] | None = None,
) -> float:
    if out_zip.exists():
        out_zip.unlink()
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in sorted(src_dir.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(src_dir)
            if _should_skip_in_clean_zip(rel):
                continue
            zf.write(p, arcname=f"{src_dir.name}/{rel.as_posix()}")
        if extra_entries:
            for arc_rel, payload in extra_entries.items():
                zf.writestr(f"{src_dir.name}/{arc_rel.lstrip('/')}", payload)
    return round(out_zip.stat().st_size / (1024 * 1024), 2)


def _dir_size_mb(p: Path) -> float:
    return round(sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) / (1024 * 1024), 2)


def _copy_clean_autosub(app_root: Path, dst_root: Path) -> None:
    dst = dst_root / "autosub"
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(
        app_root / "autosub",
        dst,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )


def _write_portable_launchers(out_dir: Path) -> None:
    interactive_bat = """@echo off
chcp 65001 >nul
title AutoSubtitle v2 打轴机（通用 GPU/CPU 版）
cd /d "%~dp0"
echo 正在启动 AutoSubtitle v2，稍后将自动在默认浏览器中打开 http://127.0.0.1:18765 ...
"%~dp0python\\python.exe" -m autosub ui
if errorlevel 1 (
  echo.
  echo [启动失败] 请把上方错误信息截图反馈。
  pause
)
"""
    _write_crlf(out_dir / "启动打轴机.bat", interactive_bat)

    drag_bat = """@echo off
chcp 65001 >nul
title AutoSubtitle v2 拖拽一键打轴（自动 GPU/CPU）
cd /d "%~dp0"
if "%~1"=="" (
  echo 请直接把视频文件拖到本脚本图标上松手即可自动打轴！
  pause
  exit /b 1
)
"%~dp0python\\python.exe" -m autosub run %* --profile flag_chan --gpu --translate web_prompt
echo.
echo 打轴完成！已生成 .jp.final.ass、.tracks.json 和 _prompt_pack.txt（位于原视频同目录）。
pause
"""
    _write_crlf(out_dir / "拖拽视频_自动加速打轴.bat", drag_bat)

    readme = """AutoSubtitle v2 通用绿色便携包（路线 1：DirectML 全显卡通用 + 自动回退纯 CPU）
================================================================================

1. 快速使用
   - 方法 A（推荐）：双击「启动打轴机.bat」会自动在系统默认浏览器中打开本地界面（http://127.0.0.1:18765）：
       1) 拖拽或浏览导入视频，会自动截取一帧含字幕的画面，可直接拖动滑块或输入数字实时预览中文字号
       2) 自动识别横竖屏，点「编辑 / 新建」可修改各系列的翻译语气、专有名词表与常用说话人
       3) 可自由切换「开启 GPU 加速（NVIDIA/AMD/Intel 通用）」或「纯 CPU / CPU 高精度（较慢）」
       4) 支持「免费 Gemini」（带 Google AI Studio 获取入口）、「免 Key 网页包」和「仅打轴」
   - 方法 B：直接把视频文件拖到「拖拽视频_自动加速打轴.bat」图标上。

2. 翻译与 API Key 说明
   - 开源版不含任何内置 API Key，请点界面上的「Google AI Studio ↗」免费领取并在输入框内粘贴保存（本地存入 `.env.local`）。
   - 或者复制 `.env.example` 改名为 `.env` 并填入 `GEMINI_API_KEY`。
   - 不想配置 Key 时，直接选「免 Key 网页包」，完成后把 `*_prompt_pack.txt` 贴到任意免费网页 AI 翻译即可。

3. 高精度模型扩展包（可选）
   - 基础包内置 PP-OCRv6_det_small + PP-OCRv6_rec_small（轻快省内存）。
   - 需要使用「GPU 加速」满血精度或「CPU 高精度（较慢）」时，将 `AutoSubtitle_v2_HQ_Models_Addon.zip` 解压覆盖到本目录即可（自动启用 rec_medium 与 rec_cjk_v5）。

4. 系统要求
   - Windows 10 / 11 (64 位)，无需安装 Python，无需安装 CUDA，无需安装 ffmpeg。
"""
    _write_crlf(out_dir / "使用说明.txt", readme)


def _write_local_cuda_launchers(
    app_root: Path,
    dist_root: Path,
    python_exe: str | None = None,
) -> None:
    py_bin = python_exe or sys.executable
    bat_menu = f"""@echo off
chcp 65001 >nul
title AutoSubtitle v2 本地 Python 版
cd /d "{app_root}"
echo 正在启动 AutoSubtitle v2，稍后将自动在默认浏览器中打开 http://127.0.0.1:18765 ...
"{py_bin}" -m autosub ui
if errorlevel 1 (
  echo.
  echo [启动失败] 请检查 Python 环境或上方错误信息。
  pause
)
"""
    _write_crlf(dist_root / "本地Python_启动打轴机.bat", bat_menu)

    bat_drag = f"""@echo off
chcp 65001 >nul
title AutoSubtitle v2 本地 Python 拖拽一键打轴
cd /d "{app_root}"
if "%~1"=="" (
  echo 请把视频文件拖到本脚本图标上松手即可自动打轴！
  pause
  exit /b 1
)
"{py_bin}" -m autosub run %* --profile flag_chan --gpu --translate web_prompt
echo.
pause
"""
    _write_crlf(dist_root / "本地Python_拖拽一键打轴.bat", bat_drag)


def _purge_sensitive_staging_files(pkg_dir: Path) -> None:
    for rel in (".env", ".env.local"):
        p = pkg_dir / rel
        if p.exists():
            p.unlink()
    drop_dir = pkg_dir / "dropped_videos"
    if drop_dir.exists():
        shutil.rmtree(drop_dir)
    for extra in pkg_dir.glob(".env.*"):
        if extra.name != ".env.example" and extra.is_file():
            extra.unlink()


def build_all(
    dist_root: Path | None = None,
    create_zips: bool = True,
    *,
    with_group_internal_zip: bool = False,
    env_source: Path | None = None,
    write_local_launchers: bool = False,
) -> dict:
    app_root = get_app_root()
    out_root = dist_root or (app_root / "dist_v2")
    cache_dir = out_root / "_cache"
    pkg_dir = out_root / "AutoSubtitle_v2_Portable_DirectML"
    py_dir = pkg_dir / "python"
    out_root.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    print("=== Building Route-1 Portable DirectML Package ===", flush=True)
    py_exe = str(py_dir / "python.exe")
    if not (py_dir / "python.exe").exists():
        py_zip = _download(PY_EMBED_URL, cache_dir / f"python-{PY_EMBED_VER}-embed-amd64.zip")
        get_pip = _download(GET_PIP_URL, cache_dir / "get-pip.py")
        py_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(py_zip, "r") as zf:
            zf.extractall(py_dir)
        pth_files = list(py_dir.glob("python*._pth"))
        if pth_files:
            pth = pth_files[0]
            zip_name = next((p.name for p in py_dir.glob("python*.zip")), "python312.zip")
            _write_crlf(pth, f"{zip_name}\n.\n..\nLib\\site-packages\nimport site\n")
        if not (py_dir / "Scripts" / "pip.exe").exists():
            print("  [安装] bootstrap pip ...", flush=True)
            subprocess.run([py_exe, str(get_pip), "--no-warn-script-location"], check=True)
        print(f"  [安装] {', '.join(PORTABLE_PACKAGES)} ...", flush=True)
        subprocess.run(
            [
                py_exe, "-m", "pip", "install", "--upgrade", "--no-warn-script-location",
                "--disable-pip-version-check", *PORTABLE_PACKAGES,
            ],
            check=True,
        )
    else:
        print("  [复用] 已安装嵌入式 Python 3.12 + DirectML 依赖，跳过下载", flush=True)

    # Copy pure source, fonts, base models, ffmpeg/ffprobe, and .env.example
    _copy_clean_autosub(app_root, pkg_dir)
    if (app_root / "fonts").exists():
        dst_fonts = pkg_dir / "fonts"
        if dst_fonts.exists():
            shutil.rmtree(dst_fonts)
        shutil.copytree(app_root / "fonts", dst_fonts)

    models_dst = pkg_dir / "models" / "ppocrv6"
    models_dst.mkdir(parents=True, exist_ok=True)
    for fname in ("PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_small.onnx", "ppocrv6_dict.txt"):
        src_f = app_root / "models" / "ppocrv6" / fname
        if not src_f.exists():
            raise FileNotFoundError(f"Missing model file: {src_f}")
        shutil.copy2(src_f, models_dst / fname)

    bin_dst = pkg_dir / "bin"
    bin_dst.mkdir(parents=True, exist_ok=True)
    for bname in ("ffmpeg", "ffprobe"):
        bp = resolve_binary(bname)
        if bp and Path(bp).exists():
            shutil.copy2(bp, bin_dst / f"{bname}.exe")

    _purge_sensitive_staging_files(pkg_dir)
    _write_crlf(
        pkg_dir / ".env.example",
        (
            "# 复制本文件改名为 .env，填入你的纯免费 Gemini API Key 即可启用自动翻译\n"
            "# 免费领取地址：https://aistudio.google.com/apikey\n"
            "# 安全提醒：切勿将包含真实 Key 的 .env 提交到 GitHub 或公开上传！\n"
            "GEMINI_API_KEY=\n"
        ),
    )
    _write_portable_launchers(pkg_dir)
    if write_local_launchers:
        _write_local_cuda_launchers(app_root, out_root)

    # Optional HQ models addon zip (for friends who want rec_medium + rec_cjk_v5)
    hq_zip = out_root / "AutoSubtitle_v2_HQ_Models_Addon.zip"
    hq_mb = 0.0
    if create_zips:
        print("  [打包] AutoSubtitle_v2_HQ_Models_Addon.zip ...", flush=True)
        with zipfile.ZipFile(hq_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for rel in (
                "models/ppocrv6/PP-OCRv6_rec_medium.onnx",
                "models/ppocrv5/rec_cjk_v5.onnx",
                "models/ppocrv5/dict_cjk_v5.txt",
            ):
                sp = app_root / rel
                if sp.exists():
                    zf.write(sp, arcname=f"AutoSubtitle_v2_Portable_DirectML/{rel}")
        hq_mb = round(hq_zip.stat().st_size / (1024 * 1024), 2)

    dir_mb = _dir_size_mb(pkg_dir)
    pkg_zip = out_root / "AutoSubtitle_v2_Portable_DirectML.zip"
    zip_mb = 0.0
    group_zip_path = out_root / _GROUP_INTERNAL_ZIP_NAME
    group_zip_mb = 0.0
    if create_zips:
        print("  [打包] AutoSubtitle_v2_Portable_DirectML.zip (干净开源版，不含 .env) ...", flush=True)
        zip_mb = _zip_dir(pkg_dir, pkg_zip)

        if with_group_internal_zip:
            env_file = env_source if env_source is not None else (app_root / ".env")
            if not env_file.is_file():
                raise FileNotFoundError(f"Requested group-internal zip, but .env not found: {env_file}")
            warning_txt = (
                "本压缩包内含字幕组默认共享 .env（Gemini API Key）。\n"
                "仅供组内私下传递使用，严禁上传到 GitHub / 公开网盘 / 公开论坛！\n"
                "公开分发请使用不带 GroupInternal 后缀的 AutoSubtitle_v2_Portable_DirectML.zip。\n"
            ).replace("\n", "\r\n").encode("utf-8")
            print(f"  [打包] {_GROUP_INTERNAL_ZIP_NAME} (组内私发版，仅在 zip 内注入 .env) ...", flush=True)
            group_zip_mb = _zip_dir(
                pkg_dir,
                group_zip_path,
                extra_entries={
                    ".env": env_file.read_bytes(),
                    _GROUP_INTERNAL_WARNING_NAME: warning_txt,
                },
            )

    summary = {
        "portable_dir": str(pkg_dir),
        "portable_dir_mb": dir_mb,
        "portable_zip": str(pkg_zip) if create_zips else "",
        "portable_zip_mb": zip_mb,
        "hq_addon_zip": str(hq_zip) if create_zips else "",
        "hq_addon_zip_mb": hq_mb,
        "group_internal_zip": str(group_zip_path) if (create_zips and with_group_internal_zip) else "",
        "group_internal_zip_mb": group_zip_mb,
    }
    print("\n=== BUILD SUMMARY ===", flush=True)
    for k, v in summary.items():
        if v != "" and v != 0.0:
            print(f"  {k}: {v}", flush=True)
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build AutoSubtitle v2 portable DirectML packages.")
    ap.add_argument("--no-zips", action="store_true", help="Only refresh staging folder without creating zip archives")
    ap.add_argument(
        "--with-group-internal-zip",
        action="store_true",
        help="Also emit a separate *_GroupInternal_DO_NOT_UPLOAD.zip containing local .env",
    )
    ap.add_argument(
        "--with-local-bat",
        action="store_true",
        help="Also write generic local Python launcher .bat files into dist_v2/",
    )
    args = ap.parse_args(argv)
    build_all(
        create_zips=not args.no_zips,
        with_group_internal_zip=bool(args.with_group_internal_zip),
        write_local_launchers=bool(args.with_local_bat),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
