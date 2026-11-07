# -*- coding: utf-8 -*-
"""改进版命令行入口：6 种视频类型、批量、进度、取消、特征缓存、参数实验。

    python cli.py --list-profiles
    python cli.py -p flag -i video.mp4 -o out.ass --op 1
    python cli.py -p hn_color -i video.mp4 --method phash --dry-run
    python cli.py -p wsw --batch ./videos --features-dir ./cache
"""
from __future__ import annotations

import argparse
import os
import signal
import sys
import time

from engine import (CancelledError, autosub, list_profiles, load_profile,
                    extract_features, FrameFeatures, color_signature,
                    detect_color_space)

VIDEO_EXT = {'.mp4', '.mkv', '.webm', '.mov', '.flv', '.m4v', '.avi'}
_cancelled = False


def _on_sigint(_sig, _frame):
    global _cancelled
    _cancelled = True


def progress_bar(frac: float, msg: str):
    width = 24
    done = int(width * max(0.0, min(1.0, frac)))
    sys.stderr.write(f'\r[{"#" * done}{"." * (width - done)}] {frac * 100:5.1f}%  {msg:<28}')
    sys.stderr.flush()
    if frac >= 1.0:
        sys.stderr.write('\n')


def build_parser():
    ap = argparse.ArgumentParser(description='AutoSubtitle 改进版打轴引擎')
    ap.add_argument('-p', '--profile', default='flag', help='视频类型，见 --list-profiles')
    ap.add_argument('--profile-file', help='直接加载自定义 profile JSON（新增频道无需改代码）')
    ap.add_argument('-i', '--input', help='输入视频文件')
    ap.add_argument('-o', '--output', help='输出 ass 路径，默认与视频同目录同名')
    ap.add_argument('--batch', help='批量处理该目录下的所有视频')
    ap.add_argument('--list-profiles', action='store_true', help='列出可用视频类型')
    ap.add_argument('--op', type=int, help='强制指定 OP 类型序号（仅 flag 系列）')
    ap.add_argument('--method', choices=['hybrid', 'presence', 'phash'],
                    help='覆盖检测方法，用于 A/B 对比')
    ap.add_argument('--roi-mode', choices=['fixed', 'dynamic'],
                    help='覆盖字幕带定位：dynamic 会自动跟随上下移动的字幕')
    ap.add_argument('--ocr', action='store_true',
                    help='启用 OCR 文字层：逐段识别日语原文并标注标题/标签/低置信')
    ap.add_argument('--review', action='store_true',
                    help='配合 --ocr：额外输出 <output>.review.txt 人工复核清单')
    ap.add_argument('--extra-events', action='store_true',
                    help='配合 --ocr：把标题/标签等非对白文字做成独立 ASS 事件')
    ap.add_argument('--ocr-zoom', action='store_true',
                    help='配合 --ocr：字幕带 2× 放大后再识别（实测 CER 5.41%%→3.78%%，默认关）')
    ap.add_argument('--ocr-frames', type=int, metavar='N',
                    help='配合 --ocr：每段代表帧数（默认取 profile 的 2；实测 3 帧略优于 2 帧，7 帧无额外收益）')
    ap.add_argument('--asr', action='store_true',
                    help='M3：用本地 whisper.cpp 做句级声音校验，额外写 <output>.asr.json；不改时间轴')
    ap.add_argument('--pts', action='store_true', help='使用视频 PTS 时间戳（适合 VFR）')
    ap.add_argument('--debug-text', action='store_true', help='写入「示范性字幕N」便于校对')
    ap.add_argument('--dry-run', action='store_true', help='只报告切点，不写文件')
    ap.add_argument('--features', help='从 .npz 特征缓存读取，跳过解码')
    ap.add_argument('--features-dir', help='把每部视频的特征缓存到该目录，便于反复调参')
    ap.add_argument('--quiet', action='store_true', help='不显示进度条')
    return ap


def resolve(args, video: str) -> tuple[str, dict, str | None, FrameFeatures | None]:
    if args.profile_file:
        import json
        with open(args.profile_file, 'r', encoding='utf-8') as f:
            profile = json.load(f)
    else:
        profile = load_profile(args.profile)
    if args.method:
        profile['detect']['method'] = args.method
    if args.roi_mode:
        profile.setdefault('roi', {})['mode'] = args.roi_mode
    if args.ocr:
        profile.setdefault('ocr', {})['enabled'] = True
    if args.review:
        profile.setdefault('ocr', {})['review_file'] = True
    if args.extra_events:
        profile.setdefault('ocr', {})['extra_events'] = True
    if args.ocr_zoom:
        profile.setdefault('ocr', {})['zoom_band'] = True
    if args.ocr_frames is not None:
        profile.setdefault('ocr', {})['frames_per_segment'] = max(1, args.ocr_frames)
    if args.asr:
        profile.setdefault('asr', {})['enabled'] = True
    if args.ocr_zoom and args.extra_events:
        # 第十九轮实片实测：放大只裁字幕带，画面上方的标题卡 / 标签全被裁掉，
        # 独立非对白事件会从 11 行掉到 2 行。物理限制，提前告知而不是静默退化。
        print('  警告：--ocr-zoom 只裁字幕带放大，画面上方的标题 / 标签会被裁掉，'
              '--extra-events 生成的独立事件会大幅减少（本片实测 11→2 行）；'
              '两者不建议同时使用。', file=sys.stderr)
    output = args.output or os.path.splitext(video)[0] + '.ass'
    cache_out = None
    if args.features_dir:
        os.makedirs(args.features_dir, exist_ok=True)
        cache_out = os.path.join(args.features_dir,
                                 os.path.basename(video) + '.npz')
    features = None
    cache_path = args.features or (cache_out if cache_out and os.path.isfile(cache_out) else None)
    if cache_path:
        features = FrameFeatures.load(cache_path)
        # 缓存里存着逐帧取色结果；取色算法/参数变了，旧颜色会静默写进 ASS
        if (profile.get('speaker', {}).get('mode') == 'sample_color' and
                features.color_sig != color_signature(
                    profile, detect_color_space(video, profile.get('color_space')))):
            print(f'  特征缓存 {os.path.basename(cache_path)} 的取色配置与当前 profile 不一致，'
                  f'已忽略缓存并重新解码（建议重新生成 .npz）', file=sys.stderr)
            features = None
    return output, profile, cache_out, features


def run_one(video: str, args, output: str | None = None, *,
            progress_callback=None, cancel_callback=None) -> dict:
    global _cancelled
    if cancel_callback is None:
        _cancelled = False
    output, profile, cache_out, features = resolve(args, video)
    if args.output:
        output = args.output
    progress = (progress_callback if progress_callback is not None else
                (None if args.quiet else progress_bar))
    started = time.time()
    result = autosub(
        video, output, profile,
        debug_text=args.debug_text, use_pts=args.pts, op_index=args.op,
        features=features, features_out=cache_out,
        progress=progress, cancel=cancel_callback or (lambda: _cancelled),
        dry_run=args.dry_run,
    )
    result['elapsed'] = time.time() - started
    result['output'] = output
    result['video'] = video
    ocr_cfg = profile.get('ocr', {}) if isinstance(profile, dict) else {}
    if ocr_cfg.get('review_file') and result.get('ocr') and not args.dry_run:
        # 复核清单是额外文件，不进 ASS；默认关闭时这一段完全不执行。
        from engine import write_atomic
        from text_layer import render_review_text
        review_path = os.path.splitext(output)[0] + '.review.txt'
        write_atomic(review_path,
                     render_review_text(result['ocr'], os.path.basename(video)))
        result['review'] = review_path
    asr_cfg = profile.get('asr', {}) if isinstance(profile, dict) else {}
    if asr_cfg.get('report_file', True) and result.get('asr') and not args.dry_run:
        # M3 校验报告是独立 JSON 侧车，不写进 ASS，也不改变母版/成品。
        from engine import write_atomic
        from asr_layer import render_asr_json
        asr_path = os.path.splitext(output)[0] + '.asr.json'
        write_atomic(asr_path, render_asr_json(result['asr']))
        result['asr_report'] = asr_path
    return result


def report(result: dict, args):
    n = result.get('ass_lines', result['events'])
    layered = (f"，ASS 物理 {n} 行（边框层已嵌入）" if n != result['events'] else '')
    print(f"{os.path.basename(result['video'])}: {result['frames']} 帧 @ {result['fps']:.3f} fps, "
          f"{result['resolution'][0]}x{result['resolution'][1]}, "
          f"{result['segments']} 段 -> {result['events']} 行{layered}，耗时 {result['elapsed']:.1f}s")
    if result['opening']:
        op = result['opening']
        print(f"  识别到 OP: {op['name']}（帧 {op['start_frame']}–{op['end_frame']}）")
    if result.get('colored'):
        print(f"  同色着色: {result['colored']}/{result['segments']} 段"
              f"（字心色 + 描边色逐段取自原字幕）")
    elif any(k for k in result['roles']):
        print('  角色分布: ' + ', '.join(f'{k}={v}' for k, v in result['roles'].items() if k))
    if result.get('ocr'):
        o = result['ocr']
        print(f"  OCR 文本层: {o['recognized']}/{o['segments']} 段识别，"
              f"低置信 {o['low_conf']} 段，分类 {o['kinds']}")
        if o.get('non_dialog'):
            sample = '/'.join(x['text'] for x in o['non_dialog'][:5])
            print(f"  非对白文字 {len(o['non_dialog'])} 种（已标在 Actor 列）: {sample}")
        if o.get('extra_events'):
            print(f"  独立非对白事件 {o['extra_events']} 行（Name 列标 [独立标题] 等）")
    if result.get('review'):
        print(f"  人工复核清单: {result['review']}")
    if result.get('asr'):
        a = result['asr']
        print(f"  ASR 校验: 匹配 {a['matched']}/{a['segments']} 段，"
              f"漏画面候选 {a['possible_missing_visual']}，"
              f"偏移超阈 {a['offset_flagged']} 段（未改时间轴）")
        if a.get('text_matched'):
            print(f"  ASR/OCR 文本 CER: {a['cer'] * 100:.2f}%（仅供复核）")
    if result.get('asr_report'):
        print(f"  ASR 句级报告: {result['asr_report']}")
    if args.dry_run:
        for seg in result['engine'].segments:
            f = result['engine'].features
            from engine import timecode, master_text
            # 母版里描边由样式表负责，这里显示真正写进 ASS 的行内覆盖码
            tag = (master_text(seg.color_prefix).strip('{}')
                   if seg.color_prefix else seg.role)
            print(f"  {timecode(f.pts[seg.start])} → {timecode(f.pts[min(seg.end, f.count - 1)])}  "
                  f"{tag:<32} style={seg.style}")
    elif not args.quiet:
        print(f"  成品（可挂播放器）: {result['output']}")
        if result.get('master'):
            print(f"  母版（一行一句，翻译改这里）: {result['master']}")
            print('  改完母版后重嵌边框: python tools/embed_outline.py "<母版路径>"')
            print('  或在 Aegisub 里运行宏「灰风字幕组/多边框 v2.0」')


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.list_profiles:
        for key in list_profiles():
            print(f'{key:10s} {load_profile(key)["display_name"]}')
        return 0
    if not args.input and not args.batch:
        print('请用 -i 指定视频，或用 --batch 指定目录；--help 查看全部参数', file=sys.stderr)
        return 2

    signal.signal(signal.SIGINT, _on_sigint)
    videos = []
    if args.batch:
        videos = sorted(os.path.join(args.batch, f) for f in os.listdir(args.batch)
                        if os.path.splitext(f)[1].lower() in VIDEO_EXT)
        if args.output:
            print('--batch 模式下 -o 会被忽略', file=sys.stderr)
            args.output = None
    else:
        videos = [args.input]
    if not videos:
        print('没有找到可处理的视频', file=sys.stderr)
        return 2

    failed = []
    for video in videos:
        if _cancelled:
            break
        try:
            report(run_one(video, args), args)
        except CancelledError:
            print('\n已取消，未留下半成品文件', file=sys.stderr)
            return 130
        except KeyboardInterrupt:
            print('\n已取消', file=sys.stderr)
            return 130
        except Exception as exc:
            failed.append((video, str(exc)))
            print(f'  失败: {os.path.basename(video)}: {exc}', file=sys.stderr)
    if failed:
        print(f'\n{len(failed)} 个文件失败:', file=sys.stderr)
        for video, msg in failed:
            print(f'  {video}: {msg}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
