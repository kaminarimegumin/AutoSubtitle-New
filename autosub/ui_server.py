# -*- coding: utf-8 -*-
"""Zero-dependency local desktop UI server for AutoSubtitle v2 (stdlib ThreadingHTTPServer).

Works identically in the local RTX 5070 Ti CUDA environment and the Python 3.12 Embeddable
portable green package. Opens in the system default browser by default (with optional `--app` desktop window).
"""
from __future__ import annotations

import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from autosub.bridge.player_api import export_tracks_json
from autosub.cli import _burn_preview, _gather_probe_info
from autosub.config.profiles import (
    delete_custom_profile,
    list_profile_summaries,
    list_profiles,
    load_profile,
    save_profile_editable,
)
from autosub.core.ass_io import embed_multiborder, write_master_ass
from autosub.core.layout import layout_tracks
from autosub.core.video_io import probe_video
from autosub.runtime_paths import get_app_root
from autosub.timing.det_track import run_det_track
from autosub.timing.ocr_runtime import OnnxDetector, OnnxRecognizer, apply_hardware_preset
from autosub.translate.api_translator import translate_tracks
from autosub.translate.prompt_pack import export_web_prompt_pack

_UI_HTML_PATH = Path(__file__).resolve().parent / "ui" / "index.html"
_MEDIA_EXTS = {".mp4", ".mkv", ".mov", ".webm", ".avi"}
_MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024
_INVALID_FNAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _sanitize_upload_filename(raw_name: str) -> tuple[str, str]:
    base = Path(str(raw_name or "").replace("\\", "/")).name
    clean = _INVALID_FNAME_RE.sub("_", base).strip(" .")
    suffix = Path(clean).suffix.lower()
    return clean, suffix


_AI_STUDIO_KEY_URL = "https://aistudio.google.com/apikey"


def _read_env_file_key(env_file: Path, key_name: str = "GEMINI_API_KEY") -> str:
    if not env_file.is_file():
        return ""
    try:
        raw = env_file.read_text(encoding="utf-8-sig", errors="ignore")
    except Exception:
        return ""
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        if k.strip() == key_name:
            return v.strip().strip('"').strip("'")
    return ""


def _mask_api_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) >= 10:
        return f"{k[:4]}…{k[-4:]}"
    if len(k) >= 4:
        return f"…{k[-4:]}"
    return "***"


def _get_gemini_key_status() -> dict[str, Any]:
    app_root = get_app_root()
    default_key = _read_env_file_key(app_root / ".env") or os.environ.get("GEMINI_API_KEY", "").strip()
    custom_key = _read_env_file_key(app_root / ".env.local")
    active_source = "custom" if custom_key else ("default" if default_key else "none")
    return {
        "has_default": bool(default_key),
        "default_masked": _mask_api_key(default_key),
        "has_custom": bool(custom_key),
        "custom_masked": _mask_api_key(custom_key),
        "active_source": active_source,
        "studio_url": _AI_STUDIO_KEY_URL,
    }


def _save_custom_gemini_key(raw_key: str) -> dict[str, Any]:
    k = str(raw_key or "").strip().strip('"').strip("'")
    if "\n" in k or "\r" in k:
        raise ValueError("API Key 不能包含换行符")
    local_env = get_app_root() / ".env.local"
    if not k:
        local_env.unlink(missing_ok=True)
    else:
        local_env.write_text(
            f"# 用户自定义 Gemini API Key（优先于 .env 默认 Key）\nGEMINI_API_KEY={k}\n",
            encoding="utf-8",
        )
    return _get_gemini_key_status()
_JOBS: dict[str, dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()


def _find_sample_preview() -> str:
    app_root = get_app_root()
    for cand in (
        app_root.parent / "test_val_videos" / "user_live" / "pd5id7ZwvjE_cn_preview.mp4",
        app_root.parent / "test_val_videos" / "blind_round2" / "pa8PJMVV2JE_cn_preview.mp4",
        app_root.parent / "test_val_videos" / "blind_round2" / "uCJKeirxUho_cn_preview.mp4",
    ):
        if cand.is_file():
            return str(cand)
    return ""


def _pick_local_video() -> str:
    # 1) Try native tkinter file dialog
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        selected = filedialog.askopenfilename(
            title="选择视频文件",
            filetypes=[("视频文件", "*.mp4 *.mkv *.mov *.webm *.avi"), ("所有文件", "*.*")],
        )
        root.destroy()
        return str(selected or "")
    except Exception:
        pass
    # 2) Fallback: PowerShell Windows Forms OpenFileDialog (works in Python Embeddable!)
    if os.name == "nt":
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$d = New-Object System.Windows.Forms.OpenFileDialog; "
            "$d.Filter = '视频文件|*.mp4;*.mkv;*.mov;*.webm;*.avi|所有文件|*.*'; "
            "$d.Title = '选择视频文件'; "
            "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.FileName }"
        )
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-STA", "-Command", ps],
                capture_output=True, text=True, timeout=120,
            )
            if r.returncode == 0:
                return r.stdout.strip()
        except Exception:
            pass
    return ""


def _update_job(job_id: str, **updates: Any) -> None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            return
        log_msg = updates.pop("log", None)
        if log_msg:
            job["logs"].append(str(log_msg))
            if len(job["logs"]) > 200:
                job["logs"] = job["logs"][-200:]
        job.update(updates)


def _run_job(job_id: str, payload: dict[str, Any], cached_probe: dict[str, Any]) -> None:
    try:
        vp = Path(str(payload.get("video_path", "")).strip().strip('"'))
        if not vp.is_file():
            _update_job(job_id, done=True, error=f"找不到视频文件：{vp}")
            return

        profile_key = str(payload.get("profile") or "flag_chan")
        use_gpu = bool(payload.get("use_gpu", True))
        cpu_hq = bool(payload.get("cpu_high_accuracy", False))
        tr_mode = str(payload.get("translate") or "gemini_free")
        do_burn = bool(payload.get("burn", False))

        meta = probe_video(vp)
        orient = "vertical" if meta.height >= meta.width else "horizontal"
        base_cfg = load_profile(profile_key, orientation=orient)
        cfg, hw = apply_hardware_preset(
            base_cfg,
            use_gpu=use_gpu,
            cpu_high_accuracy=bool(cpu_hq),
            probe_result=cached_probe if use_gpu else None,
        )
        orient_zh = "竖屏" if orient == "vertical" else "横屏"
        _update_job(
            job_id,
            progress=0.05,
            stage=f"已就绪：{hw['mode_label']}（自动适配{orient_zh}）",
            log=f"[硬件] {hw['message']} ({hw['det_limit_side_len']}px / {hw['sample_fps']}fps / {hw['rec_model']}) | 画幅={meta.width}x{meta.height} ({orient_zh})",
        )
        det = OnnxDetector(
            cfg.timing.det_model,
            device=cfg.timing.device,
            limit_side_len=cfg.timing.det_limit_side_len,
            det_thresh=cfg.timing.det_thresh,
            box_thresh=cfg.timing.box_thresh,
            unclip_ratio=cfg.timing.unclip_ratio,
            cpu_threads=cfg.timing.cpu_threads,
        )
        rec = OnnxRecognizer(
            cfg.timing.rec_model,
            cfg.timing.rec_dict,
            device=cfg.timing.device,
            cpu_threads=cfg.timing.cpu_threads,
        )

        def _on_prog(frac: float, msg: str) -> None:
            mapped = 0.08 + 0.62 * max(0.0, min(1.0, float(frac)))
            _update_job(job_id, progress=round(mapped, 3), stage=f"正在打轴识别：{msg}")

        t0 = time.perf_counter()
        tracks, tel = run_det_track(vp, cfg, detector=det, recognizer=rec, on_progress=_on_prog)
        layout_tracks(tracks, meta, cfg)
        dt = time.perf_counter() - t0
        active = [t for t in tracks if t.kind != "decor"]
        _update_job(
            job_id,
            progress=0.74,
            stage=f"打轴完成（{len(active)} 条，{tel['speed_x']:.2f}×）",
            log=f"[打轴] 耗时 {dt:.2f}s ({tel['speed_x']:.2f}x) | 轨数={len(active)} | 后端={tel['det_provider']}/{tel['rec_provider']}",
        )

        out_dir = vp.parent
        stem = vp.stem
        outputs: list[str] = []

        jp_master = out_dir / f"{stem}.jp.master.ass"
        jp_final = out_dir / f"{stem}.jp.final.ass"
        ocr_txt = out_dir / f"{stem}_ocr.txt"
        write_master_ass(tracks, meta, cfg, jp_master)
        embed_multiborder(jp_master, cfg, jp_final)
        ocr_txt.write_text(
            "\n".join(
                f"[{t.start_ms/1000.0:6.2f}s->{t.end_ms/1000.0:6.2f}s] ({t.kind} | {t.speaker_style} {t.color_hex} conf={t.ocr_conf:.2f}) {t.jp_text}"
                for t in active
            ) + "\n",
            encoding="utf-8",
        )
        outputs.extend([str(jp_final), str(ocr_txt)])

        burn_ass = jp_final
        burn_out = out_dir / f"{stem}_ocr_preview.mp4"
        if tr_mode == "web_prompt":
            prompt_txt = out_dir / f"{stem}_prompt_pack.txt"
            export_web_prompt_pack(tracks, cfg, out_path=prompt_txt)
            outputs.append(str(prompt_txt))
            _update_job(job_id, progress=0.84, stage="已导出免 Key 网页翻译包", log=f"[翻译] 已导出 {prompt_txt.name}")
        elif tr_mode == "gemini_free":
            app_root = get_app_root()
            env_path = app_root / ".env"
            inline_key = str(payload.get("gemini_api_key") or "").strip()
            if inline_key:
                _save_custom_gemini_key(inline_key)
                effective_key: str | None = inline_key
                key_label = "自定义 Key"
            else:
                saved_custom = _read_env_file_key(app_root / ".env.local")
                effective_key = saved_custom if saved_custom else None
                key_label = "自定义 Key" if saved_custom else "默认 Key"
            _update_job(
                job_id,
                progress=0.78,
                stage="正在调用免费 Gemini 翻译…",
                log=f"[翻译] 开始调用免费 Gemini 链（使用{key_label}）…",
            )
            _, tr_tel = translate_tracks(tracks, cfg, provider="gemini_free", env_path=env_path, api_key=effective_key)
            for _ in range(2):
                missing = [t for t in tracks if t.kind != "decor" and not t.cn_text.strip()]
                if not missing:
                    break
                time.sleep(2.0)
                translate_tracks(missing, cfg, provider="gemini_free", env_path=env_path, api_key=effective_key)
            layout_tracks(tracks, meta, cfg)
            cn_master = out_dir / f"{stem}.cn.master.ass"
            cn_final = out_dir / f"{stem}.cn.final.ass"
            tr_txt = out_dir / f"{stem}_translated.txt"
            write_master_ass(tracks, meta, cfg, cn_master)
            embed_multiborder(cn_master, cfg, cn_final)
            tr_txt.write_text(
                "\n".join(
                    f"[{t.start_ms/1000.0:6.2f}s->{t.end_ms/1000.0:6.2f}s] ({t.kind} | {t.speaker_style} {t.color_hex}) {t.jp_text}  =>  {t.cn_text}"
                    for t in active
                ) + "\n",
                encoding="utf-8",
            )
            matched = sum(1 for t in active if t.cn_text.strip())
            outputs.extend([str(cn_final), str(tr_txt)])
            burn_ass = cn_final
            burn_out = out_dir / f"{stem}_cn_preview.mp4"
            _update_job(
                job_id,
                progress=0.86,
                stage=f"翻译完成（{matched}/{len(active)}）",
                log=f"[翻译] 免费 Gemini 完成：{matched}/{len(active)} ({tr_tel['elapsed_sec']}s)",
            )

        tracks_json = out_dir / f"{stem}.tracks.json"
        export_tracks_json(tracks, meta, cfg, tracks_json)
        outputs.append(str(tracks_json))

        preview_mp4 = ""
        if do_burn:
            _update_job(job_id, progress=0.90, stage=f"正在压制预览成片 {burn_out.name} …", log=f"[压制] ffmpeg -> {burn_out.name}")
            _burn_preview(vp, burn_ass, burn_out)
            outputs.append(str(burn_out))
            preview_mp4 = str(burn_out)
            _update_job(job_id, log=f"[完成] 已生成预览：{burn_out.name}")

        _update_job(
            job_id,
            progress=1.0,
            stage=f"全部完成（共 {len(active)} 条字幕，{dt:.1f}s）",
            done=True,
            outputs=outputs,
            preview_mp4=preview_mp4,
            summary={"tracks": len(active), "speed_x": tel["speed_x"], "elapsed_sec": round(dt, 2)},
        )
    except Exception as exc:
        _update_job(job_id, done=True, error=str(exc), log=f"[错误] {type(exc).__name__}: {exc}")


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that avoids silent Windows double-bind and silences client aborts."""

    allow_reuse_address = os.name != "nt"

    def handle_error(self, request: Any, client_address: Any) -> None:
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)


def create_ui_server(host: str = "127.0.0.1", port: int = 18765) -> ThreadingHTTPServer:
    probe_cache = _gather_probe_info()
    probe_cache["sample_preview"] = _find_sample_preview()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, obj: Any, status: int = 200) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path in ("/", "/index.html"):
                raw = _UI_HTML_PATH.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(raw)
                return

            if parsed.path == "/api/probe":
                self._send_json(
                    dict(
                        probe_cache,
                        profiles=list_profiles(),
                        profile_items=list_profile_summaries(),
                        gemini_key=_get_gemini_key_status(),
                    )
                )
                return

            if parsed.path == "/api/profiles":
                self._send_json({"profiles": list_profile_summaries()})
                return

            if parsed.path == "/api/status":
                qs = urllib.parse.parse_qs(parsed.query)
                jid = (qs.get("job_id") or [""])[0]
                with _JOBS_LOCK:
                    job = _JOBS.get(jid)
                    if not job:
                        self._send_json({"error": "job not found"}, status=404)
                        return
                    self._send_json(dict(job))
                return

            if parsed.path == "/api/media":
                qs = urllib.parse.parse_qs(parsed.query)
                raw_path = (qs.get("path") or [""])[0]
                p = Path(raw_path)
                if not p.is_file() or p.suffix.lower() not in _MEDIA_EXTS:
                    self.send_error(HTTPStatus.NOT_FOUND, "media not found")
                    return
                size = p.stat().st_size
                ctype = mimetypes.guess_type(str(p))[0] or "video/mp4"
                range_hdr = self.headers.get("Range")
                start, end = 0, size - 1
                status = 200
                if range_hdr and range_hdr.startswith("bytes="):
                    rng = range_hdr.replace("bytes=", "").split(",")[0].strip()
                    s_part, e_part = rng.split("-", 1)
                    if s_part:
                        start = int(s_part)
                    if e_part:
                        end = min(size - 1, int(e_part))
                    if start >= size or start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.end_headers()
                        return
                    status = 206
                length = end - start + 1
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(length))
                if status == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                with open(p, "rb") as f:
                    f.seek(start)
                    rem = length
                    while rem > 0:
                        chunk = f.read(min(65536, rem))
                        if not chunk:
                            break
                        try:
                            self.wfile.write(chunk)
                        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                            break
                        rem -= len(chunk)
                return

            self.send_error(HTTPStatus.NOT_FOUND, "not found")

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/api/profiles":
                body = self._read_json()
                try:
                    saved = save_profile_editable(body)
                except (ValueError, FileNotFoundError) as exc:
                    self._send_json({"error": str(exc)}, status=400)
                    return
                self._send_json({"ok": True, "profile": saved, "profiles": list_profile_summaries()})
                return

            if parsed.path == "/api/profiles/delete":
                body = self._read_json()
                try:
                    delete_custom_profile(str(body.get("key") or ""))
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, status=400)
                    return
                self._send_json({"ok": True, "profiles": list_profile_summaries()})
                return

            if parsed.path == "/api/gemini-key":
                body = self._read_json()
                try:
                    status = _save_custom_gemini_key(body.get("api_key", ""))
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, status=400)
                    return
                self._send_json({"ok": True, "gemini_key": status})
                return

            if parsed.path == "/api/pick-file":
                self._send_json({"path": _pick_local_video()})
                return

            if parsed.path == "/api/upload":
                qs = urllib.parse.parse_qs(parsed.query)
                raw_name = (qs.get("filename") or [""])[0] or urllib.parse.unquote(self.headers.get("X-Filename") or "")
                clean_name, suffix = _sanitize_upload_filename(raw_name)
                if not clean_name or suffix not in _MEDIA_EXTS:
                    self._send_json({"error": "仅支持 mp4 / mkv / mov / webm / avi 视频文件"}, status=400)
                    return
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    length = 0
                if length <= 0:
                    self._send_json({"error": "上传文件为空"}, status=400)
                    return
                if length > _MAX_UPLOAD_BYTES:
                    self._send_json({"error": "视频文件超过 2GB 限制，请直接点浏览文件选择本地路径"}, status=413)
                    return
                drop_dir = get_app_root() / "dropped_videos"
                drop_dir.mkdir(parents=True, exist_ok=True)
                tmp_path = drop_dir / f".{uuid.uuid4().hex}.part"
                written = 0
                try:
                    with open(tmp_path, "wb") as f:
                        rem = length
                        while rem > 0:
                            chunk = self.rfile.read(min(65536, rem))
                            if not chunk:
                                break
                            f.write(chunk)
                            rem -= len(chunk)
                            written += len(chunk)
                    if written <= 0:
                        tmp_path.unlink(missing_ok=True)
                        self._send_json({"error": "上传文件为空"}, status=400)
                        return
                    dst = drop_dir / clean_name
                    try:
                        os.replace(tmp_path, dst)
                    except PermissionError:
                        dst = drop_dir / f"{Path(clean_name).stem}_{uuid.uuid4().hex[:6]}{suffix}"
                        os.replace(tmp_path, dst)
                except Exception as exc:
                    tmp_path.unlink(missing_ok=True)
                    self._send_json({"error": f"导入失败：{exc}"}, status=500)
                    return
                self._send_json({"path": str(dst.resolve()), "filename": dst.name, "size": written})
                return

            if parsed.path == "/api/open-folder":
                body = self._read_json()
                p = Path(str(body.get("path", "")))
                if os.name == "nt" and p.exists():
                    if p.is_file():
                        subprocess.Popen(["explorer", f"/select,{p}"])
                    else:
                        subprocess.Popen(["explorer", str(p)])
                self._send_json({"ok": True})
                return

            if parsed.path == "/api/run":
                body = self._read_json()
                jid = uuid.uuid4().hex[:10]
                with _JOBS_LOCK:
                    _JOBS[jid] = {
                        "job_id": jid,
                        "progress": 0.02,
                        "stage": "正在排队…",
                        "logs": [],
                        "done": False,
                        "error": "",
                        "outputs": [],
                        "preview_mp4": "",
                        "summary": {},
                    }
                th = threading.Thread(target=_run_job, args=(jid, body, probe_cache), daemon=True)
                th.start()
                self._send_json({"job_id": jid})
                return

            self.send_error(HTTPStatus.NOT_FOUND, "not found")

    try:
        return _QuietThreadingHTTPServer((host, port), Handler)
    except OSError:
        return _QuietThreadingHTTPServer((host, 0), Handler)


def _is_existing_ui_server(host: str, port: int, timeout: float = 0.6) -> bool:
    if port <= 0:
        return False
    url = f"http://{host}:{port}/api/probe"
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return False
            data = json.loads(resp.read().decode("utf-8"))
        return isinstance(data, dict) and "gpu_available" in data and "profiles" in data
    except Exception:
        return False


def _open_app_window(url: str) -> None:
    if os.name == "nt":
        for browser in (
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        ):
            if Path(browser).is_file():
                try:
                    subprocess.Popen(
                        [browser, f"--app={url}", "--window-size=1140,780", "--disable-extensions"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    return
                except Exception:
                    pass
    webbrowser.open_new_tab(url)


def _open_in_browser(url: str, app_window: bool = False) -> None:
    if app_window:
        _open_app_window(url)
        return
    try:
        if webbrowser.open_new_tab(url):
            return
    except Exception:
        pass
    if os.name == "nt":
        try:
            os.startfile(url)  # type: ignore[attr-defined]
            return
        except Exception:
            pass
    webbrowser.open(url)


def launch_ui(
    host: str = "127.0.0.1",
    port: int = 18765,
    open_window: bool = True,
    app_window: bool = False,
) -> int:
    if port > 0 and _is_existing_ui_server(host, port):
        url = f"http://{host}:{port}"
        print(f"AutoSubtitle v2 已在运行，直接打开：{url}", flush=True)
        if open_window:
            _open_in_browser(url, app_window=app_window)
        return 0

    srv = create_ui_server(host, port)
    actual_port = srv.server_address[1]
    url = f"http://{host}:{actual_port}"
    print(f"AutoSubtitle v2 界面已启动：{url}", flush=True)
    print("提示：请保持此黑框窗口开启，关闭本窗口将停止本地打轴服务。", flush=True)
    if open_window:
        threading.Timer(0.25, _open_in_browser, args=(url, app_window)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0
