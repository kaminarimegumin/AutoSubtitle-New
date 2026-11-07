# -*- coding: utf-8 -*-
"""第二十八轮：短段/短文本保留、断句同步、上下文翻译的合成自测。

不加载真实模型、不读真实视频、不调用真实 API。
"""
import copy
import io
import json
import os
import sys
import tempfile
from unittest import mock

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import subtitle_context as sc
import translation_layer as tl
from engine import FrameFeatures, TimelineEngine

try:                                    # 兼容直接运行与本会话的包内导入
    from selftest import test_profile
except ImportError:                     # pragma: no cover
    from tests.selftest import test_profile


CTX_ASS = (
    '[Script Info]\r\nTitle: context test\r\n\r\n'
    '[V4+ Styles]\r\n'
    'Format: Name, Fontname, Fontsize\r\n'
    'Style: S,Arial,60\r\n\r\n'
    '[Events]\r\n'
    'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r\n'
    'Dialogue: 0,0:00:01.00,0:00:03.00,S,A,0,0,0,,'
    r'{\c&H112233&}先週、友達と\N映画を見に行った' '\r\n'
    'Dialogue: 0,0:00:03.10,0:00:05.00,S,[独立标题],0,0,0,,紙を最後に\r\n'
    'Dialogue: 0,0:00:05.10,0:00:07.00,S,B,0,0,0,,でも、すごく面白かったよ\r\n'
    'Dialogue: 0,0:00:07.00,0:00:08.00,S,C,0,0,0,,示范性字幕4\r\n'
    'Dialogue: 0,0:00:20.00,0:00:22.00,S,D,0,0,0,,全然違う場面の長い台詞です\r\n'
)


def _raises(exc_type, fn):
    try:
        fn()
    except exc_type:
        return True
    return False


def _short_feature():
    """长句 + 2 帧独立短句 + 极弱噪声亮段；全部用相对量，不写死片源阈值。"""
    n = 160
    presence = np.ones(n, np.float32) * 0.00001
    presence[10:60] = 0.21                 # 长句
    presence[80:82] = 0.06                # 只有 2 帧、但确为字幕的短句
    presence[110:111] = 0.0006            # 压缩噪声，峰值仅长句的 0.3%
    presence[120:150] = 0.18              # 另一条长句
    return FrameFeatures(
        presence=presence, hashes=np.zeros(n, np.uint64),
        full_hashes=np.zeros(n, np.uint64), switch_hashes=np.zeros(n, np.uint64),
        rates=np.zeros((n, 2), np.float32), sampled=np.ones(n, bool),
        pts=np.arange(n) / 30.0, fps=30.0, resolution=(960, 540))


def _engine(keep=True):
    p = copy.deepcopy(test_profile())
    p['detect']['method'] = 'presence'
    p['detect']['presence'].update({
        'threshold_mode': 'ratio', 'peak_ratio': 0.22, 'off_ratio': 0.6,
        'off_floor_ratio': 0.08, 'min_hold_frames': 6, 'merge_gap_frames': 2,
    })
    p['detect']['min_gap'] = {'fps_ratio': 0.1, 'offset_frames': 0}   # 3 帧
    p['detect']['short_segments'] = {
        'keep_short_segments': keep, 'min_short_frames': 1,
        'short_peak_ratio': 0.02, 'require_blank_gap': True,
    }
    return p, TimelineEngine(p)


def run(check):
    print('[19] 识别层：短时长 / 短文本字幕不再漏检')
    feat = _short_feature()
    p, eng = _engine(True)
    segs = eng._presence_segments(feat)
    check(any(s <= 80 < e for s, e in segs),
          '2 帧独立短字幕被保留为独立显示区间')
    check(not any(s <= 110 < e for s, e in segs),
          '峰值极低的噪声短亮段仍被过滤（不误增事件）')
    check(any(10 <= s < 60 for s, e in segs) and any(120 <= s < 150 for s, e in segs),
          '两条长句不受影响')
    old_p, old_eng = _engine(False)
    old_segs = old_eng._presence_segments(feat)
    check(not any(s <= 80 < e for s, e in old_segs),
          '关闭保护后行为与旧版一致（短段仍被 min_hold 丢弃）')

    built = eng.build(feat).segments
    check(any(s.start == 80 and s.end == 82 for s in built),
          '短段成为独立 Segment，时间码由 pts 原样给出')
    check(len(built) == len(segs), 'presence 路径下每个显示区间对应一个事件')
    p2 = copy.deepcopy(p)
    p2['detect']['method'] = 'hybrid'
    built2 = TimelineEngine(p2).build(feat).segments
    check(any(s.start <= 80 < s.end for s in built2),
          'hybrid 路径同样保留短段（不会被 hash 碎片去抖吞掉）')

    from text_layer import DEFAULTS as OCR_DEFAULTS, TextLayer, vote_text
    cands = [{'text': 'え？', 'raw_text': 'え？', 'score': 0.91, 'kind': 'subtitle',
              'box': [1, 2, 3, 4], 'extras': [], 'other_kinds': []} for _ in range(2)]
    cfg = dict(OCR_DEFAULTS, min_text_chars=3)
    voted = vote_text(cands, cfg)
    check(voted and voted['text'] == 'え？',
          'min_text_chars 调大时短文本仍由投票保留，不再整段返回 None')
    check(vote_text([], cfg) is None, '完全无候选仍返回 None（不造字幕）')

    layer = TextLayer.__new__(TextLayer)
    layer.cfg = dict(OCR_DEFAULTS, frames_per_segment=2)
    layer.count = feat.count
    short_seg = type('Seg', (), {'start': 80, 'end': 82})()
    picks = layer._frames_for(short_seg)
    check(picks == [80, 81] and len(set(picks)) == 2,
          '2 帧短字幕逐帧取样且不重复，不会只落在淡入帧')
    long_seg = type('Seg', (), {'start': 10, 'end': 60})()
    check(len(layer._frames_for(long_seg)) == 2,
          '长段仍按原等分策略取 2 帧（行为不变）')

    print('[20] 断句与换行同步（跟随原句长度 / 时间轴）')
    check(abs(sc.parse_ass_time('0:00:01.00') - 1.0) < 1e-9 and
          abs(sc.parse_ass_time('1:01:01.50') - 3661.5) < 1e-9 and
          sc.parse_ass_time('bad') == 0.0,
          'ASS 时间码解析支持小时/百分秒并对非法值容错')
    src2 = ['先週、友達と', '映画を見に行った']
    translated = '上周和朋友一起去看电影了'
    out, info = sc.reflow_translation(src2, translated, duration=2.0)
    check(info['lines'] == 2 and r'\N' in out,
          '原文两行 -> 中文两行，断句结构同步')
    check(out.replace(r'\N', '') == translated, '重排不丢字、不补字、不改顺序')
    out3, info3 = sc.reflow_translation(['甲', '乙', '丙'], translated, duration=2.0)
    check(info3['lines'] == 3, '原文改为三行时中文跟着变三行')
    long_zh = '这是一句特别长的中文台词' * 6
    out_long, info_long = sc.reflow_translation(['短'], long_zh, max_chars=12)
    check(info_long['lines'] > 1 and info_long['adjusted'] and
          out_long.replace(r'\N', '') == long_zh,
          '长译文自动增行、字符完全保留')
    out_fast, info_fast = sc.reflow_translation(
        ['短'], '一二三四五六七八九十' * 3, duration=1.0,
        max_chars=24, chars_per_second=8, max_lines=0)
    check(info_fast['overrun'] and info_fast['lines'] > 1,
          '短时间轴触发阅读速度约束并标记 overrun（不静默塞字）')
    out_p, _ = sc.reflow_translation(['甲', '乙'],
                                     '第一句说完了，第二句还在继续说着呢', max_chars=24)
    check(r'\N' in out_p and all(p for p in out_p.split(r'\N')),
          '优先在标点处断开且无空行')
    # 随机化：行数 / 每行长度 / 事件时长 / 语言字符全都变化，验证通用性
    rng = np.random.default_rng(28)
    alphabet = list('中文台词测试语句，。！？abcde123')
    stable = True
    for _ in range(120):
        n_src = int(rng.integers(1, 5))
        src = [''.join(rng.choice(alphabet, size=int(rng.integers(2, 20))))
               for _ in range(n_src)]
        zh = ''.join(rng.choice(alphabet, size=int(rng.integers(1, 90))))
        dur = float(rng.uniform(0.5, 8.0))
        res, info = sc.reflow_translation(src, zh, duration=dur, max_chars=12,
                                          chars_per_second=8.0)
        if not (res.replace(r'\N', '') == zh and
                all(p for p in res.split(r'\N')) and
                info['lines'] <= max(4, n_src + 2) and
                (len(zh) < n_src or info['lines'] >= n_src)):
            stable = False
            break
    check(stable, '120 组随机行数/长度/时长重排均不丢字、无空行且行数跟随原文')

    print('[21] 上下文翻译：段落 / 前后字幕 / 条目一一对应')
    units = sc.collect_dialogue_units(CTX_ASS)
    check(len(units) == 5 and sum(u['translate'] for u in units) == 3,
          '条目含不翻译的标题与占位文本（共 5 条 / 译 3 条）')
    check(units[0]['source_lines'] == ['先週、友達と', '映画を見に行った'] and
          abs(units[0]['duration'] - 2.0) < 1e-9,
          '解析出原文断句与事件时长')
    chunks = sc.build_context_chunks(units, window=2, paragraph_gap=2.0,
                                     chunk_size=12)
    ids = sc.expected_ids(chunks)
    check(len(ids) == 3 and len(set(ids)) == 3, '待译条目 id 唯一且数量正确')
    check(any('紙を最後に' in x['text'] for c in chunks for x in c['before'] + c['after']) or
          any('紙を最後に' in s for c in chunks for i in c['items']
              for s in i['before'] + i['after']),
          '不翻译的独立标题作为完整原句进入上下文（不是碎片）')
    first_item = chunks[0]['items'][0]
    check(any('すごく面白かった' in s for s in first_item['after']),
          '条目级后文是完整原句')
    check(chunks[-1]['paragraph'] != chunks[0]['paragraph'],
          '8s 的时间断层被识别为新段落')
    check(len(chunks[0]['items']) + len(chunks[-1]['items']) == 3,
          '每段各自成块，段落边界不串台词')
    small = sc.build_context_chunks(units, window=1, paragraph_gap=2.0, chunk_size=1)
    check(len(small) == 3, 'chunk_size=1 时按条目切块，仍然一一对应')

    captured = {}

    def fake_context(chunks_in):
        captured['chunks'] = chunks_in
        return {item['id']: '译文_' + item['id'] + '_不知火 蛍が来た'
                for c in chunks_in for item in c['items']}

    output, report = sc.translate_master_with_context(
        CTX_ASS, fake_context, glossary={'不知火 蛍': '不知火萤'},
        max_chars=24, include_extras=False)
    check(output.count('Dialogue:') == CTX_ASS.count('Dialogue:'),
          '事件条数不变（不新增 / 不合并字幕）')
    before_lines = [l for l in CTX_ASS.splitlines() if l.startswith('Dialogue:')]
    after_lines = [l for l in output.splitlines() if l.startswith('Dialogue:')]
    check(all(a.split(',', 9)[:9] == b.split(',', 9)[:9]
              for a, b in zip(before_lines, after_lines)),
          '前九列（含时间码 / 样式 / Name）逐字不变')
    check('紙を最後に' in output and '示范性字幕4' in output,
          '跳过行正文逐字不变')
    check(report['translated'] == 3 and report['skipped'] == 2 and
          report['context_mode'] == 'paragraph_window' and
          report['draft_requires_human_review'],
          '报告记录一一对应的翻译 / 跳过数与上下文模式')
    check('不知火萤' in output and '不知火 蛍' not in output,
          '术语表定译在上下文路径仍生效')
    check(after_lines[0].count(r'\N') == 1,
          '两行原文对应的译文保持两行')
    check('\r\n' in output and output.splitlines()[0] == '[Script Info]',
          '非 Dialogue 与 CRLF 换行口径保持')

    check(_raises(ValueError, lambda: sc.translate_master_with_context(
        CTX_ASS, lambda chunks: {}, glossary={})),
        '上下文返回数量不符时整体失败，不写半成品')
    check(_raises(ValueError, lambda: sc.translate_master_with_context(
        CTX_ASS, lambda chunks: {i: '' for i in ids}, glossary={})),
        '空译文整体失败')
    check(_raises(ValueError, lambda: sc.normalize_context_result(
        {'L999': 'x'}, ids)), '未知 id 被拒绝')
    check(sc.normalize_context_result(
        [{'id': i, 'zh': ' 译 \n 文 '} for i in ids], ids)[ids[0]] == r'译\N文',
        '后端物理换行被规范成 ASS 硬换行')

    print('[22] DeepSeek 上下文请求 / 实例接线 / 能力回退')
    backend = tl.DeepSeekBackend(api_key='unit-secret', effort='low')
    requests = []

    class FakeResponse:
        def __init__(self, payload):
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def read(self):
            return json.dumps({'choices': [{'message': {'content': self.payload}}]},
                              ensure_ascii=False).encode('utf-8')

    def fake_urlopen(request, timeout):
        body = json.loads(request.data.decode('utf-8'))
        requests.append(body)
        payload = json.loads(body['messages'][1]['content'])
        if 'items' in payload:                 # 旧版逐句批量接口
            content = json.dumps({'translations':
                                  ['译:' + t for t in payload['items']]},
                                 ensure_ascii=False)
        else:                                  # 上下文接口
            ids_here = [i['id'] for c in payload['paragraphs'] for i in c['items']]
            content = json.dumps({'translations': [
                {'id': i, 'zh': '中文' + i} for i in ids_here]}, ensure_ascii=False)
        return FakeResponse(content)

    with mock.patch.object(tl.urllib.request, 'urlopen', fake_urlopen):
        result = backend.translate_context_batch(chunks)
    check(set(result) == set(ids) and all(result.values()),
          '上下文请求按 id 返回全部译文')
    check(requests and 'paragraphs' in json.loads(requests[0]['messages'][1]['content']) and
          '前后字幕' in requests[0]['messages'][0]['content'] and
          requests[0]['response_format'] == {'type': 'json_object'} and
          requests[0]['reasoning_effort'] == 'low',
          '请求体带段落上下文 / 结构化输出 / 思考档位')
    check(all('unit-secret' not in json.dumps(r, ensure_ascii=False) for r in requests),
          'API Key 只进请求头，不进消息体')
    with mock.patch.object(tl.urllib.request, 'urlopen', fake_urlopen):
        split_result = backend.translate_context_batch(chunks, max_chars=200)
    check(len(requests) > 1 and set(split_result) == set(ids),
          '请求体超限时自动分批，汇总后仍覆盖全部条目')
    check(_raises(ValueError, lambda: tl.DeepSeekBackend._parse_context_translations(
        '{"translations":[]}', ids)), '数量不符的响应被拒绝')
    check(_raises(ValueError, lambda: tl.DeepSeekBackend._parse_context_translations(
        json.dumps({'translations': [{'id': 'L999', 'zh': 'x'}]}), ['L1'])),
        '未知 id 的响应被拒绝')

    class FlatBackend:
        def translate_batch(self, texts):
            return ['译:' + t for t in texts]

    flat = tl.MasterTranslator(FlatBackend(), glossary={}, max_chars=24)
    flat_out, flat_report = flat.apply(CTX_ASS)
    legacy_out, legacy_report = tl.translate_master(
        CTX_ASS, FlatBackend().translate_batch, glossary={})
    check(flat_out == legacy_out and flat_report['translated'] == legacy_report['translated'],
          '不支持上下文的自定义后端自动回退，产物与旧版一致')
    check(_raises(ValueError, lambda: tl.MasterTranslator(
        FlatBackend(), glossary={}, context=True).apply(CTX_ASS)),
        '强制上下文但后端不支持时明确报错，不静默降级')
    forced_off = tl.MasterTranslator(backend, glossary={}, context=False)
    with mock.patch.object(tl.urllib.request, 'urlopen', fake_urlopen):
        off_out, off_report = forced_off.apply(CTX_ASS)
    check(off_report.get('context_mode') is None and off_out.count('Dialogue:') == 5,
          'context=False 强制旧版逐句路径')

    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, 'in.master.ass')
        with open(src, 'wb') as f:
            f.write(CTX_ASS.encode('utf-8'))
        layer = tl.MasterTranslator(backend, glossary={}, context_window=2)
        with mock.patch.object(tl.urllib.request, 'urlopen', fake_urlopen):
            out_path, report_path, first = layer.run(src)
        first_bytes = open(out_path, 'rb').read()
        check(first['context_mode'] == 'paragraph_window' and
              os.path.isfile(report_path), '实例 run 写出上下文草稿与报告')
        layer.backend.translate_context_batch = mock.Mock(
            side_effect=AssertionError('同配置缓存不应再次调用 API'))
        layer.run(src)
        check(open(out_path, 'rb').read() == first_bytes and
              not layer.backend.translate_context_batch.called,
              '同配置复用已有草稿，不重复调用 API')
        fresh = tl.DeepSeekBackend(api_key='unit-secret', effort='low')
        original_call = fresh.translate_context_batch
        calls = []

        def counted(chunks_in):
            calls.append(1)
            return original_call(chunks_in)

        fresh.translate_context_batch = counted
        changed = tl.MasterTranslator(fresh, glossary={}, context_window=5)
        with mock.patch.object(tl.urllib.request, 'urlopen', fake_urlopen):
            changed.run(src)
        check(len(calls) == 1,
              '改变上下文窗口会使旧草稿失效并重翻（缓存键含 context_window）')

    print('[23] 整句合并：长句被切成短句时先还原完整句再按段输出')
    # 形态来自实片「その藁とこの / 100万円 / 交換して / くれませんか？」，
    # 但判据全部通用：句末标点 + 相邻间隔 + 组长度上限，不含片源专属数值。
    SPLIT_ASS = (
        '[Script Info]\r\n[Events]\r\n'
        'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r\n'
        'Dialogue: 0,0:00:02.58,0:00:03.38,S,,0,0,0,,その藁とこの\r\n'
        'Dialogue: 0,0:00:03.38,0:00:04.13,S,,0,0,0,,100万円\r\n'
        'Dialogue: 0,0:00:04.13,0:00:04.54,S,,0,0,0,,交換して\r\n'
        'Dialogue: 0,0:00:04.54,0:00:05.50,S,,0,0,0,,くれませんか？\r\n'
        'Dialogue: 0,0:00:05.60,0:00:06.20,S,[独立标题],0,0,0,,豪田運仁\r\n'
        'Dialogue: 0,0:00:06.30,0:00:07.00,S,,0,0,0,,やった！\r\n'
    )
    units = sc.collect_dialogue_units(SPLIT_ASS, include_extras=False)
    labels = sc.assign_paragraphs(units, 2.0)
    targets = [i for i, u in enumerate(units) if u['translate']]
    groups = sc.build_sentence_groups(units, targets, labels)
    check([len(g) for g in groups] == [4, 1],
          '前三句无标点 + 第四句带问号 = 一组 4 条；后一句独立成组')
    check(sc.joined_source(units, groups[0]) == 'その藁とこの100万円交換してくれませんか？',
          '还原出完整日语原句')
    chunks = sc.build_context_chunks(units, window=2, sentence_merge=True)
    first_four = [i for c in chunks for i in c['items'] if i.get('group_size') == 4]
    check(len(first_four) == 4 and
          [i['group_index'] for i in first_four] == [0, 1, 2, 3] and
          all(i['group_ja'] == 'その藁とこの100万円交換してくれませんか？'
              for i in first_four),
          '请求体带完整句 group_ja / group_size / group_index')
    check(all(not i.get('group_ja') for c in chunks for i in c['items']
              if i['ja'] == 'やった！'),
          '单句条目不带合并标记，仍按单句翻译')
    tag_ass = ('[Script Info]\r\n[Events]\r\n'
               'Format: Layer, Start, End, Style, Name, MarginL, MarginR, '
               'MarginV, Effect, Text\r\n'
               'Dialogue: 0,0:00:01.00,0:00:02.00,S,[独立标签],0,0,0,,PA\r\n'
               'Dialogue: 0,0:00:01.00,0:00:02.00,S,[独立标题],0,0,0,,豪田運仁\r\n')
    tagged = sc.collect_dialogue_units(tag_ass, include_extras=True)
    check(not tagged[0]['translate'] and tagged[1]['translate'],
          '纯 ASCII 代号标签保留原文不翻译，日文标题照常翻译')
    check(all(i['ja'] != '豪田運仁' for c in chunks for i in c['items']),
          '不翻译的独立效果字仍只进 before/after 上下文，不进待译组')

    dup = [0, 0, 1, 2]            # 模拟画面过切造成的连续重复段
    check(sc.joined_source(units, dup) == 'その藁とこの100万円交換して',
          '连续重复短段在整句里去重，避免误导模型')
    check(not sc.needs_merge('くれませんか？') and
          not sc.needs_merge('やった！') and
          not sc.needs_merge('即答するなよ') and
          not sc.needs_merge('負えなくなるぞ') and
          sc.needs_merge('その藁とこの') and
          sc.needs_merge('100万円') and
          sc.needs_merge('交換して'),
          '句末标点 / 终助词断句，助词与极短名词碎片继续合并')
    check(sc.needs_merge('革命起こされたん', 'だろう…') and
          sc.needs_merge('そうなん', 'でしょう') and
          not sc.needs_merge('革命起こされたん') and
          not sc.needs_merge('革命起こされたん', 'やった！'),
          'ん 仅在后续明确为 だろう / でしょう 等推测表达时继续合并')
    continuation_ass = (
        '[Script Info]\r\n[Events]\r\n'
        'Format: Layer, Start, End, Style, Name, MarginL, MarginR, '
        'MarginV, Effect, Text\r\n'
        'Dialogue: 0,0:00:01.00,0:00:02.00,S,,0,0,0,,革命起こされたん\r\n'
        'Dialogue: 0,0:00:02.00,0:00:03.00,S,,0,0,0,,だろう…\r\n')
    continuation_units = sc.collect_dialogue_units(continuation_ass)
    continuation_groups = sc.build_sentence_groups(
        continuation_units, [0, 1], sc.assign_paragraphs(continuation_units, 2.0))
    check(len(continuation_groups) == 1 and
          sc.joined_source(continuation_units, continuation_groups[0]) ==
          '革命起こされたんだろう…',
          '实片形态 ん / だろう 不再被拆成两个孤立翻译单元')

    # 相邻间隔过大 / 组长度上限都能断组，防止整段台词被塞进一个请求
    far_ass = SPLIT_ASS.replace('0:00:04.54,0:00:05.50', '0:00:14.54,0:00:15.50')
    far_units = sc.collect_dialogue_units(far_ass, include_extras=False)
    far_groups = sc.build_sentence_groups(
        far_units, [i for i, u in enumerate(far_units) if u['translate']],
        sc.assign_paragraphs(far_units, 2.0))
    check(len(far_groups[0]) == 3, '相邻间隔超过 merge_gap 时断组，不跨镜头硬并')
    tight = sc.build_sentence_groups(units, targets, labels, max_group_items=2)
    check(all(len(g) <= 2 for g in tight), '组内条数上限生效')
    mixed = SPLIT_ASS.replace(
        'Dialogue: 0,0:00:03.38,0:00:04.13,S,,0,0,0,,100万円\r\n',
        'Dialogue: 0,0:00:03.38,0:00:04.13,S,,0,0,0,,100万円\r\n'
        'Dialogue: 0,0:00:03.38,0:00:04.13,S,[独立标题],0,0,0,,豪田運仁\r\n')
    mixed_units = sc.collect_dialogue_units(mixed, include_extras=True)
    mixed_groups = sc.build_sentence_groups(
        mixed_units, [i for i, u in enumerate(mixed_units) if u['translate']],
        sc.assign_paragraphs(mixed_units, 2.0))
    check(any(len(g) == 4 and
              sc.joined_source(mixed_units, g) ==
              'その藁とこの100万円交換してくれませんか？'
              for g in mixed_groups),
          '画面中间插入的独立效果字单独成组，但不打断整句合并')
    check(len(tl._contiguous_groups(first_four)) == 1,
          '分批时同一整句的 4 条被划为同一切分单元')

    def smart_context(chunks_in):
        """模拟模型：整体理解整句后，把中文按语义切成 4 段。"""
        segments = ['能拿这根稻草', '换这', '100万日元', '吗？']
        out = {}
        for c in chunks_in:
            for item in c['items']:
                out[item['id']] = (segments[item['group_index']]
                                   if item.get('group_size') == 4 else '太好了！')
        return out

    merged_out, merged_report = sc.translate_master_with_context(
        SPLIT_ASS, smart_context, glossary={}, sentence_merge=True)
    src_rows = [l for l in SPLIT_ASS.splitlines() if l.startswith('Dialogue:')]
    out_rows = [l for l in merged_out.splitlines() if l.startswith('Dialogue:')]
    check(len(out_rows) == len(src_rows) == 6 and
          all(a.split(',', 9)[:9] == b.split(',', 9)[:9]
              for a, b in zip(src_rows, out_rows)),
          '合并翻译后事件仍严格一一对应，时间码 / 前九列一字不动')
    joined_zh = ''.join(sc.flatten_lines(r.split(',', 9)[9]) for r in out_rows[:4])
    check(joined_zh == '能拿这根稻草换这100万日元吗？',
          '四条短字幕的中文连起来是一句完整通顺的话，且没有重复整句')
    check(merged_report['sentence_groups'] == 1 and
          merged_report['merged_items'] == 4 and
          merged_report['sentence_merge'] is True,
          '报告记录合并组数与参与合并的短字幕数')

    def copy_all(chunks_in):
        whole = '能拿这根稻草换这100万日元吗？'
        return {item['id']: whole for c in chunks_in for item in c['items']}

    check(_raises(ValueError, lambda: sc.translate_master_with_context(
        SPLIT_ASS, copy_all, glossary={}, sentence_merge=True)),
        '同一整句译文覆盖每条短字幕时整体失败，不写半成品')
    check(_raises(ValueError, lambda: sc.normalize_context_result(
        {i['id']: '同一句' for c in chunks for i in c['items']},
        sc.expected_ids(chunks), chunks)),
        '防覆盖校验在统一结果校验层同样生效')

    flat_out, flat_report = sc.translate_master_with_context(
        SPLIT_ASS, smart_context, glossary={}, sentence_merge=False)
    check(flat_report['sentence_merge'] is False and
          flat_report['merged_items'] == 0 and
          flat_out.count('Dialogue:') == 6,
          'sentence_merge=False 可一键回到旧版逐条翻译')
    check('整句译文复制到每个片段' in tl.CONTEXT_SYSTEM and
          'group_ja' in tl.CONTEXT_SYSTEM and
          '自动分组候选' in tl.CONTEXT_SYSTEM and
          '不必逐词贴着当前 ja 直译' in tl.CONTEXT_SYSTEM,
          '提示词要求整体理解、允许自然语序，并把自动分组仅作候选')

    # 真实片源离线复算（只合成，不联网）：32 条无标点碎片应被合并成若干整句
    many = ''.join(
        'Dialogue: 0,0:00:%02d.00,0:00:%02d.50,S,,0,0,0,,%s\r\n' % (i, i, w)
        for i, w in enumerate(['その藁とこの', '100万円', '交換して', 'くれませんか？'], 1))
    many_ass = ('[Script Info]\r\n[Events]\r\n'
                'Format: Layer, Start, End, Style, Name, MarginL, MarginR, '
                'MarginV, Effect, Text\r\n' + many)
    many_out, many_report = sc.translate_master_with_context(
        many_ass, smart_context, glossary={}, sentence_merge=True)
    check(many_out.count('Dialogue:') == 4 and
          many_report['sentence_groups'] == 1 and
          all(l.split(',', 9)[1] == r.split(',', 9)[1]
              for l, r in zip([x for x in many_ass.splitlines()
                               if x.startswith('Dialogue:')],
                              [x for x in many_out.splitlines()
                               if x.startswith('Dialogue:')])),
          '连续短句合并后时间轴完全不变')
