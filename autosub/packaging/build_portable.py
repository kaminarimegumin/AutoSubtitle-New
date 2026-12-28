# -*- coding: utf-8 -*-
"""Build Route-1 portable DirectML green package (+ HQ models addon + local 5070 Ti CUDA launchers).

Route 1 (`onnxruntime-directml`) works across NVIDIA, AMD, Intel iGPU, and CPU-only Windows PCs
with zero CUDA Toolkit download and zero PyInstaller AV false-positives.
"""
from __future__ import annotations

import shutil
import subprocess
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

LOCAL_CUDA_PYTHON = r"D:\miniconda\envs\GPTSoVits312\python.exe"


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


def _zip_dir(src_dir: Path, out_zip: Path) -> float:
    if out_zip.exists():
        out_zip.unlink()
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in sorted(src_dir.rglob("*")):
            if p.is_file():
                zf.write(p, arcname=f"{src_dir.name}/{p.relative_to(src_dir).as_posix()}")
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
set PY="%~dp0python\\python.exe"

echo ========================================================
echo   AutoSubtitle v2 打轴机 - 环境检测中...
echo ========================================================
%PY% -m autosub probe
echo.
echo [加速模式选择]（检测到可用 GPU 时默认推荐 1）
echo   1. 开启 GPU 加速（自动检测，不可用自动转纯 CPU）
echo   2. 不使用 GPU 加速（纯 CPU）
echo   3. CPU 高精度（较慢，需安装 HQ 模型扩展包）
set /p ACC="请选择 [1/2/3，直接回车=1]: "
if "%ACC%"=="" set ACC=1

set GPU_FLAG=
if "%ACC%"=="1" set GPU_FLAG=--gpu
if "%ACC%"=="2" set GPU_FLAG=--no-gpu
if "%ACC%"=="3" set GPU_FLAG=--no-gpu --cpu-high-accuracy

echo.
echo [系列配置]
echo   1. 全力回避 Flag 酱 (flag_chan_vertical)
echo   2. 超能力高校 (parako_vertical_jackblock)
echo   3. 通用竖屏自动 (generic_vertical_auto)
set /p PR="请选择 [1/2/3，直接回车=1]: "
if "%PR%"=="" set PR=1
set PROFILE=flag_chan_vertical
if "%PR%"=="2" set PROFILE=parako_vertical_jackblock
if "%PR%"=="3" set PROFILE=generic_vertical_auto

echo.
echo [翻译方式]
echo   1. 导出免 Key 网页翻译包 (web_prompt)
echo   2. 免费 Gemini API (需在同目录 .env 填写 GEMINI_API_KEY)
echo   3. 仅打轴不出翻译 (none)
set /p TR="请选择 [1/2/3，直接回车=1]: "
if "%TR%"=="" set TR=1
set TR_MODE=web_prompt
if "%TR%"=="2" set TR_MODE=gemini_free
if "%TR%"=="3" set TR_MODE=none

echo.
set /p BURN="是否压制预览视频？[y/N，直接回车=N]: "
set BURN_FLAG=
if /I "%BURN%"=="y" set BURN_FLAG=--burn

echo.
set /p VID="请把视频文件或文件夹拖进窗口后按回车: "
if "%VID%"=="" (
  echo 未输入视频路径，已退出。
  pause
  exit /b 1
)

echo.
%PY% -m autosub run %VID% --profile %PROFILE% %GPU_FLAG% --translate %TR_MODE% %BURN_FLAG%
echo.
echo 全部完成！输出文件位于原视频同目录。
pause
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
"%~dp0python\\python.exe" -m autosub run %* --profile flag_chan_vertical --gpu --translate web_prompt
echo.
echo 打轴完成！已生成 .jp.final.ass、.tracks.json 和 _prompt_pack.txt（位于原视频同目录）。
pause
"""
    _write_crlf(out_dir / "拖拽视频_自动加速打轴.bat", drag_bat)

    readme = """AutoSubtitle v2 通用绿色便携包（路线 1：DirectML 全显卡通用 + 自动回退纯 CPU）
================================================================================

1. 快速使用
   - 方法 A（推荐）：双击「启动打轴机.bat」按提示选择：
       1) 开启 GPU 加速（自动检测 NVIDIA/AMD/Intel 显卡；失败自动切换纯 CPU）
       2) 不使用 GPU 加速（纯 CPU）
       3) CPU 高精度（较慢，需先解压 HQ 模型扩展包到 models/ 目录）
   - 方法 B：直接把视频文件拖到「拖拽视频_自动加速打轴.bat」图标上。

2. 免 Key 翻译流程（默认）
   - 完成后会在视频旁生成 *_prompt_pack.txt，把内容复制到任意免费网页 AI（DeepSeek / 豆包 / Kimi / Gemini）即可翻译。
   - 若想全自动调用免费 Gemini API：把 `.env.example` 复制改名为 `.env`，填入你的纯免费 GEMINI_API_KEY。

3. 高精度模型扩展包（可选）
   - 基础包内置 PP-OCRv6_det_small + PP-OCRv6_rec_small（轻快省内存）。
   - 需要使用「GPU 加速」满血精度或「CPU 高精度（较慢）」时，将 `AutoSubtitle_v2_HQ_Models_Addon.zip` 解压覆盖到本目录即可（自动启用 rec_medium 与 rec_cjk_v5）。

4. 系统要求
   - Windows 10 / 11 (64 位)，无需安装 Python，无需安装 CUDA，无需安装 ffmpeg。
"""
    _write_crlf(out_dir / "使用说明.txt", readme)


def _write_local_cuda_launchers(app_root: Path, dist_root: Path) -> None:
    env_file = app_root / ".env"
    bat_menu = f"""@echo off
chcp 65001 >nul
title AutoSubtitle v2 本机 5070 Ti CUDA 满血版
cd /d "{app_root}"
set PY="{LOCAL_CUDA_PYTHON}"

echo ========================================================
echo   AutoSubtitle v2（本机 5070 Ti CUDA 满血版）
echo ========================================================
%PY% -m autosub probe
echo.
echo [加速模式选择]（检测到 5070 Ti CUDA 默认推荐 1）
echo   1. 开启 GPU 加速（CUDA 满血，不可用自动转纯 CPU）
echo   2. 不使用 GPU 加速（纯 CPU）
echo   3. CPU 高精度（较慢）
set /p ACC="请选择 [1/2/3，直接回车=1]: "
if "%ACC%"=="" set ACC=1
set GPU_FLAG=--gpu
if "%ACC%"=="2" set GPU_FLAG=--no-gpu
if "%ACC%"=="3" set GPU_FLAG=--no-gpu --cpu-high-accuracy

echo.
echo [系列配置]
echo   1. 全力回避 Flag 酱 (flag_chan_vertical)
echo   2. 超能力高校 (parako_vertical_jackblock)
echo   3. 通用竖屏自动 (generic_vertical_auto)
set /p PR="请选择 [1/2/3，直接回车=1]: "
if "%PR%"=="" set PR=1
set PROFILE=flag_chan_vertical
if "%PR%"=="2" set PROFILE=parako_vertical_jackblock
if "%PR%"=="3" set PROFILE=generic_vertical_auto

echo.
echo [翻译方式]
echo   1. 免费 Gemini API（...8LVA 安全校验）
echo   2. 导出免 Key 网页翻译包 (web_prompt)
echo   3. 仅打轴 (none)
set /p TR="请选择 [1/2/3，直接回车=1]: "
if "%TR%"=="" set TR=1
set TR_ARGS=--translate gemini_free --env "{env_file}" --key-suffix 8LVA
if "%TR%"=="2" set TR_ARGS=--translate web_prompt
if "%TR%"=="3" set TR_ARGS=--translate none

echo.
set /p VID="请把视频文件或文件夹拖进窗口后按回车: "
if "%VID%"=="" exit /b 1
%PY% -m autosub run %VID% --profile %PROFILE% %GPU_FLAG% %TR_ARGS% --burn
echo.
pause
"""
    _write_crlf(dist_root / "5070Ti_CUDA_启动打轴机.bat", bat_menu)

    bat_drag = f"""@echo off
chcp 65001 >nul
title AutoSubtitle v2 本机 5070 Ti 拖拽一键出片
cd /d "{app_root}"
if "%~1"=="" (
  echo 请把视频文件拖到本脚本图标上松手即可满血出片！
  pause
  exit /b 1
)
"{LOCAL_CUDA_PYTHON}" -m autosub run %* --profile flag_chan_vertical --gpu --translate gemini_free --env "{env_file}" --key-suffix 8LVA --burn
echo.
pause
"""
    _write_crlf(dist_root / "5070Ti_CUDA_拖拽一键出片.bat", bat_drag)


def build_all(dist_root: Path | None = None, create_zips: bool = True) -> dict:
    app_root = get_app_root()
    out_root = dist_root or (app_root / "dist_v2")
    cache_dir = out_root / "_cache"
    pkg_dir = out_root / "AutoSubtitle_v2_Portable_DirectML"
    py_dir = pkg_dir / "python"
    out_root.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    print("=== Building Route-1 Portable DirectML Package ===", flush=True)
    py_zip = _download(PY_EMBED_URL, cache_dir / f"python-{PY_EMBED_VER}-embed-amd64.zip")
    get_pip = _download(GET_PIP_URL, cache_dir / "get-pip.py")

    if not (py_dir / "python.exe").exists():
        py_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(py_zip, "r") as zf:
            zf.extractall(py_dir)

    # Enable site-packages and parent app root import inside embedded python312._pth
    pth_files = list(py_dir.glob("python*._pth"))
    if pth_files:
        pth = pth_files[0]
        zip_name = next((p.name for p in py_dir.glob("python*.zip")), "python312.zip")
        _write_crlf(pth, f"{zip_name}\n.\n..\nLib\\site-packages\nimport site\n")

    py_exe = str(py_dir / "python.exe")
    if not (py_dir / "Scripts" / "pip.exe").exists():
        print("  [安装] bootstrap pip ...", flush=True)
        subprocess.run([py_exe, str(get_pip), "--no-warn-script-location"], check=True)

    # Install minimal portable packages (DirectML GPU + CPU fallback, zero PyTorch/PyQt)
    print(f"  [安装] {', '.join(PORTABLE_PACKAGES)} ...", flush=True)
    subprocess.run(
        [
            py_exe, "-m", "pip", "install", "--upgrade", "--no-warn-script-location",
            "--disable-pip-version-check", *PORTABLE_PACKAGES,
        ],
        check=True,
    )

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

    _write_crlf(
        pkg_dir / ".env.example",
        "# 复制本文件改名为 .env，填入你的纯免费 Gemini Key 即可启用自动翻译\nGEMINI_API_KEY=\n",
    )
    _write_portable_launchers(pkg_dir)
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
    if create_zips:
        print("  [打包] AutoSubtitle_v2_Portable_DirectML.zip ...", flush=True)
        zip_mb = _zip_dir(pkg_dir, pkg_zip)

    summary = {
        "portable_dir": str(pkg_dir),
        "portable_dir_mb": dir_mb,
        "portable_zip": str(pkg_zip) if create_zips else "",
        "portable_zip_mb": zip_mb,
        "hq_addon_zip": str(hq_zip) if create_zips else "",
        "hq_addon_zip_mb": hq_mb,
        "local_cuda_menu_bat": str(out_root / "5070Ti_CUDA_启动打轴机.bat"),
        "local_cuda_drag_bat": str(out_root / "5070Ti_CUDA_拖拽一键出片.bat"),
    }
    print("\n=== BUILD SUMMARY ===", flush=True)
    for k, v in summary.items():
        print(f"  {k}: {v}", flush=True)
    return summary


if __name__ == "__main__":
    build_all()
