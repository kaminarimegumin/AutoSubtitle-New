# -*- coding: utf-8 -*-
"""M3：whisper.cpp 句级声音校验。只生成报告，绝不修改画面时间轴。

偏差统一定义为 ASR 时间 - 画面字幕时间；未匹配项保持 None，不冒充 0。
后端和模型默认位于 models/whispercpp/（被 .gitignore 排除），可用
``python tools/fetch_asr_models.py`` 重新获取。纯对齐逻辑不依赖第三方包。
"""
from __future__ import annotations

import json
import math
import os
import re
import statistics
import subprocess
import tempfile
import unicodedata

ROOT = os.path.dirname(os.path.abspath(__file__))
DEFAULTS = {
    'enabled': False,
    'binary': 'models/whispercpp/Release/whisper-cli.exe',
    'model': 'models/whispercpp/ggml-small.bin',
    'ffmpeg': 'ffmpeg',
    'language': 'ja',
    'threads': 4,
    'beam_size': 5,
    'no_gpu': True,
    'offset_threshold': 0.8,
    'match_max_gap': 2.0,
    'min_match_score': 0.0,
    'min_text_similarity': 0.1,
    'report_file': True,
}
_PLACEHOLDER = re.compile(r'^示范性字幕\d+$')
_OVERRIDE = re.compile(r'\{[^{}]*\}')


def asr_config(profile):
    cfg = dict(DEFAULTS)
    cfg.update(profile.get('asr', {}) or {})
    return cfg


def normalize_for_match(text):
    """ASR/OCR 比较口径：NFKC、去 ASS 覆盖码/空白/标点，保留长音。"""
    text = unicodedata.normalize('NFKC', _OVERRIDE.sub('', text or ''))
    return ''.join(ch for ch in text
                   if ch == 'ー' or ch.isalnum() or unicodedata.category(ch).startswith('M'))


def levenshtein(a, b):
    """短句字符级编辑距离；O(n*m) 时间、O(m) 空间，无新增依赖。"""
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def parse_whisper_json(payload):
    """把 whisper.cpp JSON 转成统一结构；offsets 单位是毫秒。"""
    rows = []
    for item in payload.get('transcription', []):
        offsets = item.get('offsets', {})
        if 'from' not in offsets or 'to' not in offsets:
            continue
        start, end = offsets['from'] / 1000.0, offsets['to'] / 1000.0
        if start < 0 or end < start:
            continue
        rows.append({'start': start, 'end': end,
                     'text': item.get('text', '').strip()})
    return rows


def visual_segments(engine, features):
    """复用 ASS 的 PTS 口径：end 是右开帧号，显示终点取 min(end, count-1)。"""
    rows = []
    for i, seg in enumerate(engine.segments, 1):
        raw = (getattr(seg, 'text', '') or '').strip()
        reference = raw if raw and not _PLACEHOLDER.fullmatch(raw) else None
        rows.append({
            'segment': i,
            'start': float(features.pts[seg.start]),
            'end': float(features.pts[min(seg.end, features.count - 1)]),
            'reference_text': reference,
        })
    return rows


def _overlap(a, b):
    return max(0.0, min(a['end'], b['end']) - max(a['start'], b['start']))


def match_segments(visuals, speech, max_gap=2.0, min_score=0.0,
                   min_text_similarity=0.1):
    """每个画面段选最佳 ASR 段；允许连续画面段共享一个合并的 ASR 段。"""
    candidates = []
    for vi, visual in enumerate(visuals):
        vmid = (visual['start'] + visual['end']) / 2.0
        vref = normalize_for_match(visual.get('reference_text') or '')
        for ai, heard in enumerate(speech):
            amid = (heard['start'] + heard['end']) / 2.0
            gap = abs(vmid - amid)
            overlap = _overlap(visual, heard)
            if overlap <= 0 and gap > max_gap:
                continue
            shortest = max(1e-6, min(visual['end'] - visual['start'],
                                     heard['end'] - heard['start']))
            time_score = overlap / shortest - 0.2 * gap
            hyp = normalize_for_match(heard.get('text', ''))
            text_score = 0.0
            if vref:
                # 有参考文本时，完全不相干的 ASR 段不能仅靠时间重叠吸收漏句。
                if not hyp:
                    continue
                text_score = 1.0 - levenshtein(vref, hyp) / max(len(vref), len(hyp), 1)
                if text_score < min_text_similarity and time_score < 0.5:
                    # 同音汉字/假名（つぎおれ→次俺）文本可为 0 相似，只有强时间
                    # 重叠才放行；弱重叠不允许相邻 ASR 段吸收被删除的漏句。
                    continue
            candidates.append((time_score + 1.5 * text_score, vi, ai))
    pairs = []
    used_v, used_a = set(), set()
    for score, vi, ai in sorted(candidates, key=lambda x: (-x[0], x[1], x[2])):
        if score < min_score or vi in used_v:
            continue
        used_v.add(vi)
        used_a.add(ai)
        pairs.append((vi, ai))
    unmatched_v = [i for i in range(len(visuals)) if i not in used_v]
    unmatched_a = [i for i in range(len(speech)) if i not in used_a]
    return sorted(pairs), unmatched_v, unmatched_a


def _delta_stats(values):
    if not values:
        return {'median': None, 'mean_abs': None, 'p90_abs': None, 'max_abs': None}
    ordered = sorted(abs(v) for v in values)
    p90 = ordered[min(len(ordered) - 1, math.ceil(len(ordered) * 0.9) - 1)]
    return {'median': round(statistics.median(values), 4),
            'mean_abs': round(statistics.mean(ordered), 4),
            'p90_abs': round(p90, 4), 'max_abs': round(ordered[-1], 4)}


def build_asr_report(engine, features, speech, cfg=None, *, model=''):
    cfg = dict(DEFAULTS, **(cfg or {}))
    visuals = visual_segments(engine, features)
    pairs, missing_speech, missing_visual = match_segments(
        visuals, speech, float(cfg['match_max_gap']), float(cfg['min_match_score']),
        float(cfg['min_text_similarity']))
    # Whisper 常把连续两句合成一个 ASR 段。把这样的 pairs 合并为一个对齐组，
    # 文本与时间都只计一次，避免把第二句误报成漏语音或重复计算 CER。
    groups = []
    for vi, ai in pairs:
        if groups and groups[-1]['ai'] == ai and groups[-1]['vis'][-1] + 1 == vi:
            groups[-1]['vis'].append(vi)
        else:
            groups.append({'vis': [vi], 'ai': ai})
    rows, total_edits, total_ref_chars = [], 0, 0
    for group in groups:
        vis, ai = group['vis'], group['ai']
        heard = speech[ai]
        first, last = visuals[vis[0]], visuals[vis[-1]]
        # 报告以 0.1ms 为统一口径：阈值判断、JSON 数值与汇总统计使用同一值。
        start_delta = round(heard['start'] - first['start'], 4)
        end_delta = round(heard['end'] - last['end'], 4)
        flags = []
        if abs(start_delta) > cfg['offset_threshold']:
            flags.append('start_offset')
        if abs(end_delta) > cfg['offset_threshold']:
            flags.append('end_offset')
        references = [visuals[vi].get('reference_text') for vi in vis]
        references = [x for x in references if x]
        reference = '\n'.join(references) if references else None
        hypothesis = heard.get('text', '')
        dist = ref_len = None
        if reference:
            dist = levenshtein(normalize_for_match(reference), normalize_for_match(hypothesis))
            ref_len = len(normalize_for_match(reference))
            total_edits += dist
            total_ref_chars += ref_len
        segment_ids = [visuals[vi]['segment'] for vi in vis]
        rows.append({
            'segment': segment_ids[0] if len(segment_ids) == 1 else
                       f'{segment_ids[0]}-{segment_ids[-1]}',
            'segment_ids': segment_ids, 'asr_segment': ai + 1,
            'merged_visual_segments': len(vis),
            'visual_start': round(first['start'], 4), 'visual_end': round(last['end'], 4),
            'asr_start': round(heard['start'], 4), 'asr_end': round(heard['end'], 4),
            'start_delta': start_delta, 'end_delta': end_delta,
            'offset_flags': flags, 'reference_text': reference, 'asr_text': hypothesis,
            'text_distance': dist, 'reference_length': ref_len,
        })
    unmatched = []
    for vi in missing_speech:
        v = visuals[vi]
        unmatched.append({'kind': 'visual_without_asr', 'segment': v['segment'],
                          'start': round(v['start'], 4), 'end': round(v['end'], 4),
                          'text': v.get('reference_text')})
    for ai in missing_visual:
        a = speech[ai]
        unmatched.append({'kind': 'asr_without_visual', 'asr_segment': ai + 1,
                          'start': round(a['start'], 4), 'end': round(a['end'], 4),
                          'text': a.get('text', '')})
    return {
        'schema_version': 1, 'backend': 'whisper.cpp', 'model': model,
        'language': cfg['language'], 'video_frames': features.count,
        'segments': len(visuals), 'asr_segments': len(speech),
        'matched': len(visuals) - len(missing_speech), 'alignment_groups': len(rows),
        'offset_threshold': cfg['offset_threshold'],
        'delta_definition': 'ASR 时间 - 画面字幕时间；正值表示 ASR 区间更晚',
        'offset_flagged': sum(bool(r['offset_flags']) for r in rows),
        'possible_missing_visual': len(missing_visual),
        'possible_missing_speech': len(missing_speech),
        'text_matched': total_ref_chars > 0,
        'total_ref_chars': total_ref_chars, 'total_edits': total_edits,
        'cer': round(total_edits / total_ref_chars, 5) if total_ref_chars else None,
        'timing': {'start': _delta_stats([r['start_delta'] for r in rows]),
                   'end': _delta_stats([r['end_delta'] for r in rows])},
        'rows': rows, 'unmatched': unmatched,
        'read_only': True,
        'note': 'ASR 只校验漏句与句级偏移，不修改画面时间轴；连续画面段可共享 ASR 段；未匹配需人工复核，不等同确定错误',
    }


def _run_command(cmd, cancel=None, cwd=None):
    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding='utf-8', errors='replace',
                            creationflags=creationflags, cwd=cwd)
    while True:
        try:
            stdout, stderr = proc.communicate(timeout=0.25)
            break
        except subprocess.TimeoutExpired:
            if cancel and cancel():
                proc.terminate()
                proc.communicate()
                from engine import CancelledError  # 延迟导入，避免模块循环依赖
                raise CancelledError()
    if proc.returncode:
        detail = (stderr or stdout).strip()[-1600:]
        raise RuntimeError(f'ASR 外部命令失败（exit {proc.returncode}）：{detail}')
    return stdout


def transcribe_whisper_cpp(videopath, profile, cancel=None):
    cfg = asr_config(profile)
    binary = cfg['binary'] if os.path.isabs(cfg['binary']) else os.path.join(ROOT, cfg['binary'])
    model = cfg['model'] if os.path.isabs(cfg['model']) else os.path.join(ROOT, cfg['model'])
    if not os.path.isfile(binary) or not os.path.isfile(model):
        raise RuntimeError('M3 ASR 程序或模型缺失；先运行 '
                           'python tools/fetch_asr_models.py --files binary,model')
    with tempfile.TemporaryDirectory(prefix='autosubtitle-asr-') as td:
        wav = os.path.join(td, 'audio.wav')
        outbase = os.path.join(td, 'transcript')
        _run_command([cfg['ffmpeg'], '-hide_banner', '-loglevel', 'error', '-y',
                      '-i', videopath, '-vn', '-ac', '1', '-ar', '16000',
                      '-c:a', 'pcm_s16le', wav], cancel)
        # whisper.cpp b5454 在 Windows 会把含中文用户名的模型绝对路径错误转成
        # ANSI，随后崩溃；cwd + ASCII 相对模型名可稳定绕过，exe 绝对路径不受影响。
        whisper_cmd = [binary, '-m', os.path.basename(model), '-f', wav,
                       '-l', cfg['language'], '-t', str(cfg['threads']),
                       '-bs', str(cfg['beam_size']), '-np', '-oj', '-of', outbase]
        if cfg.get('no_gpu'):
            whisper_cmd.append('-ng')
        _run_command(whisper_cmd, cancel, cwd=os.path.dirname(model))
        with open(outbase + '.json', encoding='utf-8-sig') as f:
            return parse_whisper_json(json.load(f))


def apply_asr_layer(videopath, profile, engine, features, *, progress=None,
                    cancel=None, reader=None):
    """实例级入口；reader 可注入假 ASR，离线测试无需程序、模型或音频。"""
    cfg = asr_config(profile)
    if progress:
        progress(0.85, 'ASR 声音校验')
    speech = (reader(videopath) if reader else
              transcribe_whisper_cpp(videopath, profile, cancel=cancel))
    report = build_asr_report(engine, features, speech, cfg,
                              model=os.path.basename(cfg['model']))
    report['video'] = os.path.basename(videopath)
    return report


def render_asr_json(report):
    return json.dumps(report, ensure_ascii=False, indent=2) + '\n'
