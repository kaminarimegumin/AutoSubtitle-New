# -*- coding: utf-8 -*-
"""Unified portable CLI for AutoSubtitle v2 (probe + batch run)."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from autosub import __version__
from autosub.bridge.player_api import export_tracks_json
from autosub.config.profiles import list_profile_summaries, list_profiles, load_profile
from autosub.config.schema import OpTemplate
from autosub.core.ass_io import embed_multiborder, write_master_ass
from autosub.core.audio_verify import (
    probe_whisper_status,
    verify_tracks_with_whisper,
    write_audio_verify_report,
)
from autosub.core.layout import layout_tracks
from autosub.core.video_io import probe_video
from autosub.runtime_paths import (
    default_det_model,
    default_rec_dict,
    default_rec_model,
    default_secondary_rec_paths,
    get_app_root,
    resolve_binary,
)
from autosub.timing.det_track import run_det_track
from autosub.timing.op_matcher import (
    build_op_tracks,
    burn_with_op_replacement,
    detect_op_in_video,
    detect_phash_op_in_video,
)
from autosub.timing.ocr_runtime import (
    OnnxDetector,
    OnnxRecognizer,
    apply_hardware_preset,
    probe_gpu_acceleration,
)
from autosub.translate.api_translator import evaluate_translation_gate, translate_tracks
from autosub.translate.prompt_pack import export_web_prompt_pack
from autosub.translate.vision_rescue import run_vision_rescue

_VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".webm", ".avi"}


def _collect_videos(inputs: list[str]) -> list[Path]:
    found: list[Path] = []
    for raw in inputs:
        p = Path(raw.strip().strip('"'))
        if p.is_dir():
            for child in sorted(p.iterdir()):
                if child.is_file() and child.suffix.lower() in _VIDEO_EXTS:
                    found.append(child)
        elif p.is_file():
            found.append(p)
        else:
            print(f"[跳过] 找不到路径：{raw}", file=sys.stderr)
    return found


def _burn_preview(video_path: Path, ass_path: Path, out_mp4: Path) -> None:
    ffmpeg = resolve_binary("ffmpeg")
    esc = str(ass_path.resolve()).replace("\\", "/").replace(":", "\\:")
    fonts_dir = get_app_root() / "fonts"
    if fonts_dir.is_dir():
        esc_fonts = str(fonts_dir.resolve()).replace("\\", "/").replace(":", "\\:")
        vf = f"ass='{esc}':fontsdir='{esc_fonts}'"
    else:
        vf = f"ass='{esc}'"
    subprocess.run(
        [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(video_path),
            "-vf", vf,
            "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-c:a", "copy",
            str(out_mp4),
        ],
        check=True,
    )


def _gather_probe_info() -> dict:
    det_p = default_det_model()
    gpu = probe_gpu_acceleration(det_p)
    rec_med = default_rec_model(prefer_small=False)
    rec_sml = default_rec_model(prefer_small=True)
    rec_dict = default_rec_dict()
    sec = default_secondary_rec_paths()
    models = {}
    for key, p_str in (
        ("det_small", det_p),
        ("rec_medium", rec_med),
        ("rec_small", rec_sml),
        ("rec_dict", rec_dict),
        ("rec_cjk_v5", sec[0] if sec else ""),
    ):
        exists = bool(p_str and Path(p_str).exists())
        models[key] = {
            "exists": exists,
            "path": p_str if exists else "",
            "mb": round(Path(p_str).stat().st_size / (1024 * 1024), 2) if exists else 0.0,
        }
    return {
        "version": __version__,
        "app_root": str(get_app_root()),
        "gpu_available": gpu["gpu_available"],
        "backend": gpu["backend"],
        "provider": gpu["provider"],
        "available_providers": gpu.get("available_providers", []),
        "elapsed_ms": gpu.get("elapsed_ms", 0),
        "message": gpu["message"],
        "ffmpeg": resolve_binary("ffmpeg"),
        "ffprobe": resolve_binary("ffprobe"),
        "models": models,
        "profiles": list_profiles(),
        "profile_items": list_profile_summaries(),
        "whisper": probe_whisper_status(),
    }


def _cmd_probe(args: argparse.Namespace) -> int:
    info = _gather_probe_info()
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    print(f"AutoSubtitle v{info['version']} 环境检测")
    print(f"  程序根目录: {info['app_root']}")
    print(f"  加速状态  : {info['message']}（耗时 {info['elapsed_ms']}ms）")
    print(f"  默认推荐  : {'开启 GPU 加速' if info['gpu_available'] else '纯 CPU 模式'}")
    print(f"  ffmpeg    : {info['ffmpeg']}")
    print(f"  ffprobe   : {info['ffprobe']}")
    print("  模型文件  :")
    for k, m in info["models"].items():
        st = f"{m['mb']:.2f} MB" if m["exists"] else "未安装"
        print(f"    - {k:11s}: {st}")
    print(f"  可用配置  : {', '.join(info['profiles'])}")
    wh = info.get("whisper") or {}
    if wh.get("available"):
        cached = ", ".join(wh.get("cached_models") or []) or "无（首次运行需下载）"
        print(
            f"  语音校验  : faster-whisper ({wh.get('device', 'cpu').upper()}/{wh.get('compute_type', 'int8')}，"
            f"默认 {wh.get('default_model')}，已缓存: {cached})"
        )
    else:
        print("  语音校验  : 未安装 faster-whisper（可选扩展）")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    videos = _collect_videos(args.inputs)
    if not videos:
        print("未找到任何可处理的视频文件。", file=sys.stderr)
        return 1

    use_gpu: bool | None = None
    if args.gpu:
        use_gpu = True
    elif args.no_gpu:
        use_gpu = False

    probe_cfg = load_profile(args.profile)
    cfg_probe, hw = apply_hardware_preset(
        probe_cfg,
        use_gpu=use_gpu,
        cpu_high_accuracy=bool(args.cpu_high_accuracy),
    )
    print(
        f"[硬件] {hw['message']} | 档位={hw['mode_label']} "
        f"({hw['det_limit_side_len']}px / {hw['sample_fps']}fps / {hw['rec_model']})",
        flush=True,
    )

    det = OnnxDetector(
        cfg_probe.timing.det_model,
        device=cfg_probe.timing.device,
        limit_side_len=cfg_probe.timing.det_limit_side_len,
        det_thresh=cfg_probe.timing.det_thresh,
        box_thresh=cfg_probe.timing.box_thresh,
        unclip_ratio=cfg_probe.timing.unclip_ratio,
        cpu_threads=cfg_probe.timing.cpu_threads,
    )
    rec = OnnxRecognizer(
        cfg_probe.timing.rec_model,
        cfg_probe.timing.rec_dict,
        device=cfg_probe.timing.device,
        cpu_threads=cfg_probe.timing.cpu_threads,
    )
    env_path = Path(args.env) if args.env else (get_app_root() / ".env")

    for idx, vp in enumerate(videos, 1):
        out_dir = Path(args.out_dir) if args.out_dir else vp.parent
        out_dir.mkdir(parents=True, exist_ok=True)
        stem = vp.stem
        meta = probe_video(vp)
        orient = "vertical" if meta.height >= meta.width else "horizontal"
        cfg, _ = apply_hardware_preset(
            load_profile(args.profile, orientation=orient),
            use_gpu=use_gpu,
            cpu_high_accuracy=bool(args.cpu_high_accuracy),
        )
        if args.font_size and args.font_size > 0:
            cfg.style_main.font_size = max(24, min(160, int(args.font_size)))
        if args.raw_op:
            cfg.op_templates = [
                OpTemplate(
                    name=Path(args.raw_op).stem,
                    raw_video=args.raw_op,
                    finished_video=args.finished_op or "",
                )
            ] + list(cfg.op_templates)
        print(f"\n[{idx}/{len(videos)}] {vp.name} ({meta.width}x{meta.height}, {orient}, {meta.duration_ms/1000.0:.1f}s) ...", flush=True)

        op_match = detect_op_in_video(vp, cfg.op_templates) if cfg.op_templates else None
        op_phash_match = None
        if op_match is None and cfg.op_phash_templates:
            op_phash_match = detect_phash_op_in_video(vp, cfg.op_phash_templates)
        skip_intervals_ms = None
        if op_match is not None:
            skip_intervals_ms = [(op_match.start_ms, op_match.end_ms)]
            print(
                f"  [OP] 命中「{op_match.name}」({op_match.start_ms/1000.0:.2f}s->{op_match.end_ms/1000.0:.2f}s，"
                f"匹配率 {op_match.match_ratio:.0%})，已跳过该段 OCR 与翻译",
                flush=True,
            )
        elif op_phash_match is not None:
            skip_intervals_ms = [(op_phash_match.start_ms, op_phash_match.end_ms)]
            print(
                f"  [OP] 命中内置指纹「{op_phash_match.name}」({op_phash_match.start_ms/1000.0:.2f}s->{op_phash_match.end_ms/1000.0:.2f}s，"
                f"距离={op_phash_match.hamming_dist}，共 {len(op_phash_match.script)} 句歌词轴)",
                flush=True,
            )

        t0 = time.perf_counter()
        tracks, tel = run_det_track(
            vp,
            cfg,
            detector=det,
            recognizer=rec,
            skip_intervals_ms=skip_intervals_ms,
        )
        if op_phash_match is not None:
            tracks.extend(build_op_tracks(op_phash_match, meta.duration_ms))
            tracks.sort(key=lambda t: (t.start_ms, t.bbox[1], t.bbox[0]))
        layout_tracks(tracks, meta, cfg)
        dt = time.perf_counter() - t0
        active = [t for t in tracks if t.kind != "decor"]
        trans_cnt = sum(1 for t in active if t.kind == "transition")
        op_cnt = sum(1 for t in active if t.kind == "op")
        extra_tag = ""
        if op_cnt or trans_cnt:
            extra_tag = f" | OP={op_cnt} | 转场={trans_cnt}"
        print(
            f"  [打轴] {dt:.2f}s ({tel['speed_x']:.2f}x) | 轨数={len(active)}{extra_tag} "
            f"| 后端={tel['det_provider']}/{tel['rec_provider']}",
            flush=True,
        )

        audio_rep = None
        audio_rep_dict: dict | None = None
        if args.whisper:
            tracks, audio_rep = verify_tracks_with_whisper(
                vp,
                tracks,
                model_size=args.whisper_model,
                device=("cpu" if use_gpu is False else "auto"),
                skip_intervals_ms=skip_intervals_ms,
            )
            audio_rep_dict = audio_rep.to_dict()
            av_txt = out_dir / f"{stem}_audio_verify.txt"
            write_audio_verify_report(tracks, audio_rep, av_txt)
            if audio_rep.enabled:
                print(
                    f"  [语音] Whisper ({audio_rep.model}/{audio_rep.device}) {audio_rep.elapsed_sec:.2f}s "
                    f"| 匹配={audio_rep.matched} | 分歧={audio_rep.mismatched} "
                    f"| 无声={audio_rep.silent} | 疑似漏轴={len(audio_rep.missed_segments)}",
                    flush=True,
                )
            else:
                print(f"  [语音] 跳过：{audio_rep.error}", flush=True)

        jp_master = out_dir / f"{stem}.jp.master.ass"
        jp_final = out_dir / f"{stem}.jp.final.ass"
        ocr_txt = out_dir / f"{stem}_ocr.txt"
        write_master_ass(tracks, meta, cfg, jp_master)
        embed_multiborder(jp_master, cfg, jp_final)

        def _fmt_asr_tag(t) -> str:
            if t.asr_status == "match":
                return " [ASR✓]"
            if t.asr_status == "mismatch":
                return f" [ASR? {t.asr_text}]"
            if t.asr_status == "silent":
                return " [无声]"
            return ""

        ocr_txt.write_text(
            "\n".join(
                f"[{t.start_ms/1000.0:6.2f}s->{t.end_ms/1000.0:6.2f}s] ({t.kind} | {t.speaker_style} {t.color_hex} conf={t.ocr_conf:.2f}){_fmt_asr_tag(t)} {t.jp_text or t.cn_text}"
                for t in active
            ) + "\n",
            encoding="utf-8",
        )

        burn_ass = jp_final
        burn_out = out_dir / f"{stem}_ocr_preview.mp4"
        if args.translate == "web_prompt":
            prompt_txt = out_dir / f"{stem}_prompt_pack.txt"
            export_web_prompt_pack(tracks, cfg, out_path=prompt_txt)
            print(f"  [翻译] 已导出免 Key 网页翻译包：{prompt_txt}", flush=True)
        elif args.translate == "gemini_free":
            _, tr_tel = translate_tracks(
                tracks, cfg, provider="gemini_free",
                env_path=env_path,
                required_key_suffix=args.key_suffix or None,
            )
            for _ in range(2):
                missing = [t for t in tracks if t.kind not in ("decor", "op") and (t.jp_text or "").strip() and not t.cn_text.strip()]
                if not missing:
                    break
                time.sleep(2.0)
                translate_tracks(
                    missing, cfg, provider="gemini_free",
                    env_path=env_path,
                    required_key_suffix=args.key_suffix or None,
                )
            if not args.no_vision_rescue:
                gate_pre = evaluate_translation_gate(tracks)
                tracks, vr_rep = run_vision_rescue(
                    vp,
                    tracks,
                    meta,
                    cfg,
                    audio_rep=audio_rep,
                    suspect_ids=tr_tel.get("suspect_ids"),
                    gate_defect_ids=gate_pre["defect_ids"],
                    env_path=env_path,
                    required_key_suffix=args.key_suffix or None,
                )
                if vr_rep.frames_sent > 0:
                    print(
                        f"  [视觉复核] ({vr_rep.model or '降级'}) {vr_rep.frames_sent}帧/{vr_rep.batches}批 {vr_rep.elapsed_sec:.2f}s "
                        f"| 改={vr_rep.tracks_fixed} | 删={vr_rep.tracks_dropped} "
                        f"| 补捞={vr_rep.missed_rescued} | 消警={vr_rep.missed_dismissed} | 校色={vr_rep.colors_reassigned}"
                        + (f" | 错误={vr_rep.error}" if vr_rep.error else ""),
                        flush=True,
                    )
                if (vr_rep.tracks_fixed + vr_rep.tracks_dropped + vr_rep.missed_rescued + vr_rep.colors_reassigned + vr_rep.missed_dismissed) > 0:
                    active = [t for t in tracks if t.kind != "decor"]
                    layout_tracks(tracks, meta, cfg)
                    write_master_ass(tracks, meta, cfg, jp_master)
                    embed_multiborder(jp_master, cfg, jp_final)
                    ocr_txt.write_text(
                        "\n".join(
                            f"[{t.start_ms/1000.0:6.2f}s->{t.end_ms/1000.0:6.2f}s] ({t.kind} | {t.speaker_style} {t.color_hex} conf={t.ocr_conf:.2f}){_fmt_asr_tag(t)} {t.jp_text or t.cn_text}"
                            for t in active
                        ) + "\n",
                        encoding="utf-8",
                    )
                    if audio_rep is not None:
                        audio_rep_dict = audio_rep.to_dict()
                        write_audio_verify_report(tracks, audio_rep, av_txt)
            layout_tracks(tracks, meta, cfg)
            gate = evaluate_translation_gate(tracks)
            is_draft = not gate["passed"]
            if is_draft:
                cn_master = out_dir / f"{stem}.cn.draft.master.ass"
                cn_final = out_dir / f"{stem}.cn.draft.ass"
                burn_out = out_dir / f"{stem}_cn_draft_preview.mp4"
            else:
                cn_master = out_dir / f"{stem}.cn.master.ass"
                cn_final = out_dir / f"{stem}.cn.final.ass"
                burn_out = out_dir / f"{stem}_cn_preview.mp4"
            tr_txt = out_dir / f"{stem}_translated.txt"
            write_master_ass(tracks, meta, cfg, cn_master)
            embed_multiborder(cn_master, cfg, cn_final)
            tr_header = (
                f"# [DRAFT] 缺译 {gate['missing_count']} 条：{', '.join(gate['missing_ids'][:15])} | "
                f"缺陷 {len(gate['defect_ids'])} 条：{', '.join(gate['defect_ids'][:15])}\n"
                if is_draft
                else ""
            )
            tr_txt.write_text(
                tr_header
                + "\n".join(
                    f"[{t.start_ms/1000.0:6.2f}s->{t.end_ms/1000.0:6.2f}s] ({t.kind} | {t.speaker_style} {t.color_hex}) {t.jp_text or '[OP模板]'}  =>  {t.cn_text}"
                    for t in active
                ) + "\n",
                encoding="utf-8",
            )
            matched = sum(1 for t in active if t.cn_text.strip())
            if is_draft:
                print(
                    f"  [翻译警告] 草稿模式：缺译 {gate['missing_count']} / 缺陷 {len(gate['defect_ids'])}，已输出 {cn_final.name}（未覆盖 .cn.final.ass）",
                    flush=True,
                )
            else:
                print(f"  [翻译] 免费 Gemini 完成：{matched}/{len(active)} ({tr_tel['elapsed_sec']}s)", flush=True)
            burn_ass = cn_final

        tracks_json = out_dir / f"{stem}.tracks.json"
        export_tracks_json(tracks, meta, cfg, tracks_json, audio_verify=audio_rep_dict)
        print(f"  [输出] {jp_final.name} | {tracks_json.name}", flush=True)

        if args.burn:
            if op_match is not None and op_match.finished_video and Path(op_match.finished_video).is_file():
                print(f"  [压制] 正在压制并用成品 OP 替换 {op_match.start_ms/1000.0:.1f}s–{op_match.end_ms/1000.0:.1f}s ...", flush=True)
                burn_with_op_replacement(vp, burn_ass, burn_out, op_match)
            else:
                print(f"  [压制] 正在压制预览视频 {burn_out.name} ...", flush=True)
                _burn_preview(vp, burn_ass, burn_out)
            print(f"  [完成] {burn_out}", flush=True)

    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="autosub", description="AutoSubtitle v2 打轴机（自动 GPU 加速 / 纯 CPU 双模式）")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp_probe = sub.add_parser("probe", help="检测本机 GPU 加速状态、模型与 ffmpeg")
    sp_probe.add_argument("--json", action="store_true", help="输出 JSON 格式")
    sp_probe.set_defaults(func=_cmd_probe)

    sp_run = sub.add_parser("run", help="运行打轴（可选翻译与压制预览）")
    sp_run.add_argument("inputs", nargs="+", help="视频文件或包含视频的目录")
    sp_run.add_argument("--profile", default="flag_chan", help="配置名或 JSON 路径（横竖自动适配）")
    grp_gpu = sp_run.add_mutually_exclusive_group()
    grp_gpu.add_argument("--gpu", action="store_true", help="开启 GPU 加速（不可用自动回退纯 CPU）")
    grp_gpu.add_argument("--no-gpu", action="store_true", help="不使用 GPU 加速（纯 CPU）")
    sp_run.add_argument("--cpu-high-accuracy", action="store_true", help="纯 CPU 下启用「CPU 高精度（较慢）」")
    sp_run.add_argument("--translate", choices=["none", "web_prompt", "gemini_free"], default="web_prompt")
    sp_run.add_argument("--burn", action="store_true", help="使用 ffmpeg 压制预览 mp4")
    sp_run.add_argument("--out-dir", default="", help="输出目录（默认与原视频同目录）")
    sp_run.add_argument("--env", default="", help=".env 文件路径（用于 gemini_free）")
    sp_run.add_argument("--key-suffix", default="", help="可选 GEMINI_API_KEY 尾号安全校验")
    sp_run.add_argument("--font-size", type=int, default=0, help="覆盖正文字号（像素，默认按配置自动）")
    sp_run.add_argument("--raw-op", default="", help="生肉 OP 片段路径（识别命中后跳过该段打轴与翻译）")
    sp_run.add_argument("--finished-op", default="", help="成品 OP 片段路径（配合 --raw-op 和 --burn 替换 OP 段）")
    sp_run.add_argument("--whisper", action="store_true", help="启用本地 Whisper 对有声台词做语音校验、漏轴预警与翻译辅助纠偏")
    sp_run.add_argument("--whisper-model", default="auto", choices=["auto", "tiny", "base", "small", "medium", "large-v3"], help="Whisper 模型大小（默认 auto 自动推荐）")
    sp_run.add_argument("--no-vision-rescue", action="store_true", help="关闭 gemini_free 翻译后的多模态可疑帧视觉复核")
    sp_run.set_defaults(func=_cmd_run)

    sp_ui = sub.add_parser("ui", help="启动干净的本地桌面打轴机界面")
    sp_ui.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    sp_ui.add_argument("--port", type=int, default=18765, help="监听端口（默认 18765）")
    sp_ui.add_argument("--no-browser", action="store_true", help="仅启动服务，不自动打开浏览器")
    sp_ui.add_argument("--app", action="store_true", help="使用 Edge/Chrome 无地址栏独立应用窗口打开（默认在系统默认浏览器新标签页打开）")
    sp_ui.set_defaults(func=_cmd_ui)
    return p


def _cmd_ui(args: argparse.Namespace) -> int:
    from autosub.ui_server import launch_ui
    return launch_ui(
        host=args.host,
        port=args.port,
        open_window=not args.no_browser,
        app_window=bool(args.app),
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
