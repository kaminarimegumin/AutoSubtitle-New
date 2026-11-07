# -*- coding: utf-8 -*-
r"""烧录预览封装（规格书 8.2，后端缺口之一）。

Windows 中文路径 + 盘符冒号是已踩过的坑：ffmpeg 的 ass 滤镜里不能出现
`C\:/...`。做法是切到临时目录，滤镜里只写 ASCII 相对文件名，输出先落到
临时目录，再搬回用户指定的（可能是中文的）目标路径。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from typing import Callable

from env_check import app_root, font_manifest, resource_root


class BurnCancelled(Exception):
    """用户取消；不留下半成品 mp4。"""


def _probe_duration(ffprobe: str, video: str) -> float:
    try:
        proc = subprocess.run(
            [ffprobe, '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'default=noprint_wrappers=1:nokey=1', video],
            capture_output=True, text=True, timeout=15)
        return float(proc.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


def _cleanup(tmp: str, files: list[str]) -> None:
    """只删本次自己创建的明确文件，不做递归目录删除。"""
    for path in files:
        try:
            if os.path.isfile(path):
                os.remove(path)
        except OSError:
            pass
    for sub in (os.path.join(tmp, 'fonts'), tmp):
        try:
            if os.path.isdir(sub):
                os.rmdir(sub)
        except OSError:
            pass


def burn_preview(video: str, ass: str, out: str, fonts_dir: str | None = None,
                 duration: float | None = None, crf: int = 18,
                 preset: str = 'medium',
                 progress: Callable[[float, str], None] | None = None,
                 cancel: Callable[[], bool] | None = None) -> dict:
    """把成品 ASS 烧进视频，返回 {'out','seconds','elapsed','size'}。"""
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        raise FileNotFoundError('未找到 ffmpeg，无法烧录预览')
    ffprobe = shutil.which('ffprobe')
    if not os.path.isfile(video):
        raise FileNotFoundError('视频不存在: ' + video)
    if not os.path.isfile(ass):
        raise FileNotFoundError('成品 ASS 不存在: ' + ass)

    tmp = tempfile.mkdtemp(prefix='asburn_')
    tmp_fonts = os.path.join(tmp, 'fonts')
    os.makedirs(tmp_fonts, exist_ok=True)
    tracked: list[str] = []
    started = time.time()
    try:
        ass_tmp = os.path.join(tmp, '_burn.ass')
        with open(ass, 'r', encoding='utf-8-sig') as handle:
            text = handle.read().replace('\r\n', '\n')
        with open(ass_tmp, 'w', encoding='utf-8') as handle:
            handle.write(text)
        tracked.append(ass_tmp)

        root = fonts_dir or os.path.join(resource_root(), 'fonts')
        for entry in font_manifest():
            name = entry.get('file')
            if not name:
                continue
            src = os.path.join(root, name)
            if os.path.isfile(src):
                dst = os.path.join(tmp_fonts, name)
                shutil.copy2(src, dst)
                tracked.append(dst)

        total = duration or (_probe_duration(ffprobe, video) if ffprobe else 0.0)
        out_tmp = os.path.join(tmp, '_out.mp4')
        tracked.append(out_tmp)

        cmd = [
            ffmpeg, '-hide_banner', '-loglevel', 'error', '-y',
            '-i', os.path.abspath(video),
            '-vf', 'ass=_burn.ass:fontsdir=fonts',
            '-c:v', 'libx264', '-crf', str(crf), '-preset', preset,
            '-c:a', 'copy',
        ]
        if duration:
            cmd += ['-t', str(duration)]
        cmd += ['-progress', 'pipe:1', '-nostats', '_out.mp4']

        if progress:
            progress(0.0, '正在启动 ffmpeg…')
        proc = subprocess.Popen(
            cmd, cwd=tmp, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True,
            encoding='utf-8', errors='replace', bufsize=1)

        cancelled = False
        for line in proc.stdout or []:
            if cancel and cancel():
                cancelled = True
                proc.terminate()
                break
            line = line.strip()
            if line.startswith('out_time_ms=') and total > 0:
                try:
                    seconds = float(line.split('=', 1)[1]) / 1_000_000.0
                except ValueError:
                    continue
                frac = min(0.99, max(0.0, seconds / total))
                if progress:
                    progress(frac, f'烧录中 {seconds:.1f}s / {total:.1f}s')
            elif line == 'progress=end' and progress:
                progress(0.99, '编码收尾…')
        proc.wait()
        if cancelled:
            raise BurnCancelled('已取消，未写入半成品 mp4')
        if proc.returncode != 0:
            raise RuntimeError(f'ffmpeg 退出码 {proc.returncode}；请检查 ASS 与字体路径')
        if not os.path.isfile(out_tmp) or os.path.getsize(out_tmp) == 0:
            raise RuntimeError('ffmpeg 未产出视频')

        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        shutil.copy2(out_tmp, out)
        if progress:
            progress(1.0, '烧录完成')
        return {
            'out': out,
            'seconds': total,
            'elapsed': round(time.time() - started, 1),
            'size': os.path.getsize(out),
        }
    finally:
        _cleanup(tmp, tracked)
        # mkdtemp 落在系统临时目录；仅删除本次创建的明确文件与空目录。
        try:
            if os.path.isdir(tmp):
                os.rmdir(tmp)
        except OSError:
            pass
