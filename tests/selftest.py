# -*- coding: utf-8 -*-
"""不依赖真实片源的自测：合成视频 + 手工特征，覆盖新引擎的关键路径。"""
import copy
import itertools
import os
import sys
import tempfile

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from engine import (CancelledError, FrameFeatures, TimelineEngine, autosub,
                    hash_from_str, phash_u64, roi_abs, timecode, write_atomic)  # noqa: E402

W, H, FPS = 960, 540, 30
A_HSV = (32, 170, 250)
B_HSV = (77, 134, 243)


def hsv2bgr(h, s, v):
    return tuple(int(x) for x in cv2.cvtColor(
        np.uint8([[[h, s, v]]]), cv2.COLOR_HSV2BGR)[0][0])


def legacy_phash(img):
    """旧版实现，用来证明新 u64 指纹与旧版 64 位字符串完全等价。"""
    small = cv2.resize(img, (8, 8), interpolation=cv2.INTER_CUBIC)
    small = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
    dct = cv2.dct(small)
    avg = sum(dct[i, j] for i, j in itertools.product(range(8), range(8))) / 64
    return ''.join('1' if dct[i, j] > avg else '0'
                   for i, j in itertools.product(range(8), range(8)))


def test_profile():
    return {
        'key': 'test', 'display_name': '合成测试', 'style_file': 'config/flag.txt',
        'reference_resolution': [1920, 1080],
        'roi': {'detect': [0.15, 0.78, 0.85, 0.95], 'speaker': [0.15, 0.78, 0.85, 0.95]},
        'detect': {
            'method': 'hybrid', 'phash_threshold': 13, 'stable_threshold': 6,
            'stable_hold_frames': 3, 'min_gap': {'fps_ratio': 0.5, 'offset_frames': -5},
            'presence': {'tophat_kernel': 15, 'response_threshold': 24,
                         'on_level': 0.55, 'off_level': 0.35,
                         'min_hold_frames': 3, 'merge_gap_frames': 2},
        },
        'speaker': {
            'mode': 'colors', 'fixed_style': None, 'sample_stride': 2, 'max_samples': 24,
            'min_rate': 0.2, 'min_confidence': 0.6,
            'colors': {
                'alpha': {'style': '路人男#正文#1', 'lower': [30, 130, 244],
                          'upper': [35, 205, 255], 'disabled': False},
                'beta': {'style': '生存flag#正文#1', 'lower': [73, 89, 231],
                         'upper': [81, 179, 255], 'disabled': False},
            },
            'reserved': {'undefined': '未定义#正文#1'},
        },
        'special': {},
    }


def draw_bars(frame, count, color, frame_no):
    x0 = int(W * 0.15) + (int(W * 0.7) - (count * 10 + (count - 1) * 8)) // 2
    y0 = int(H * 0.80)
    for k in range(count):
        x = x0 + k * 18
        cv2.rectangle(frame, (x, y0), (x + 10, y0 + 60), color, -1)
    # 背景里缓慢移动的暗色物体，验证背景运动不会造成误切
    cx = 120 + (frame_no * 3) % (W - 240)
    cv2.circle(frame, (cx, 180), 45, (55, 55, 55), -1)


def make_video(path):
    fourcc = cv2.VideoWriter_fourcc(*'mp4v')
    writer = cv2.VideoWriter(path, fourcc, FPS, (W, H))
    if not writer.isOpened():
        raise RuntimeError('无法创建合成视频（VideoWriter 不可用）')
    a, b = hsv2bgr(*A_HSV), hsv2bgr(*B_HSV)
    for i in range(300):
        frame = np.full((H, W, 3), 40, np.uint8)
        if 30 <= i < 90:
            draw_bars(frame, 7, a, i)
        elif 120 <= i < 180:
            draw_bars(frame, 5, b, i)
        elif 180 <= i < 240:
            draw_bars(frame, 9, a, i)
        writer.write(frame)
    writer.release()


def synthetic_features(n=100):
    """手工构造：0-39 平稳、40 处稳定跳变、40-99 平稳。"""
    hashes = np.zeros(n, np.uint64)
    hashes[40:] = np.uint64(0xFFFFFFFFFFFFFFFF)
    presence = np.ones(n, np.float32) * 0.2
    rates = np.zeros((n, 2), np.float32)
    sampled = np.zeros(n, bool)
    sampled[::2] = True
    rates[::2, 0] = 8.0
    rates[::2, 1] = 0.0
    return FrameFeatures(
        presence=presence, hashes=hashes, full_hashes=np.zeros(n, np.uint64),
        switch_hashes=np.zeros(n, np.uint64), rates=rates, sampled=sampled,
        pts=np.arange(n) / 30.0, fps=30.0, resolution=(960, 540))


def color_tile(inner, outer, w=54, h=22):
    """造一个「外层描边 + 内层字心」的矩形笔画。"""
    t = np.zeros((h, w, 3), np.uint8)
    t[:] = outer
    t[4:h - 4, 4:w - 4] = inner
    return t


def test_short_interjection(check):
    """短语气词保护：ratio 模式下两个字的「え？」不能被误判成字幕熄灭。"""
    print('[11] 短语气词：ratio 模式的熄灭阈值下限')
    n = 140
    presence = np.ones(n, np.float32) * 0.212      # 长句峰值
    presence[60:78] = 0.0265                       # 18 帧短句，只有峰值的 1/8
    presence[78:94] = 0.000019                     # 真正的空白基线
    presence[94:] = 0.0585                         # 另一条长句
    feat = FrameFeatures(
        presence=presence, hashes=np.zeros(n, np.uint64),
        full_hashes=np.zeros(n, np.uint64), switch_hashes=np.zeros(n, np.uint64),
        rates=np.zeros((n, 2), np.float32), sampled=np.ones(n, bool),
        pts=np.arange(n) / 30.0, fps=30.0, resolution=(960, 540))

    def segments(floor_ratio):
        p = copy.deepcopy(test_profile())
        p['detect']['method'] = 'presence'
        p['detect']['presence'].update({
            'threshold_mode': 'ratio', 'peak_ratio': 0.22, 'off_ratio': 0.6,
            'off_floor_ratio': floor_ratio, 'min_hold_frames': 2,
            'merge_gap_frames': 1,
        })
        return TimelineEngine(p)._presence_segments(feat)

    def covers(segs, frame):
        return any(s <= frame < e for s, e in segs)

    new = segments(0.08)
    old = segments(1.0)        # floor 抬高到峰值 -> 等价于修复前的纯比例逻辑
    check(covers(new, 68), '短语气词帧仍判为「有字幕」，不再被整句丢掉')
    check(not covers(old, 68), '对照：修复前的纯比例阈值确实会丢掉短句')
    check(not covers(new, 85), '空白帧没有被新下限误判成字幕')
    check(segments(0.20) and not covers(segments(0.20), 68),
          'off_floor_ratio 可调：调大后重新变严格')


def test_dynamic_roi(check):
    """动态字幕带：滑窗定中心、只平移不换高度、片内位置变化能跟随。"""
    print('[12] 动态字幕带 ROI')
    from dynamic_roi import band_center_from_mask, estimate_offsets, shift_box
    from engine import color_signature

    m = np.zeros((200, 100), np.uint8)
    m[60:80, :] = 1
    cy, peak = band_center_from_mask(m, 20)
    check(abs(cy - 70.0) < 1e-6 and peak == 2000, '滑窗能定位字幕带中心')
    check(band_center_from_mask(m, 20, y_min=100, min_peak=1)[0] is None,
          '搜索范围限制能挡住范围外的标题文字')
    check(band_center_from_mask(m, 20, min_peak=1e9)[0] is None,
          '峰值过低时判为「这一帧没字幕」')

    b = (10, 100, 110, 140)
    check(shift_box(b, 25, 200) == (10, 125, 110, 165), '平移后框高不变')
    check(shift_box(b, 500, 200) == (10, 160, 110, 200), '向下越界整体夹回画面内')
    check(shift_box(b, -500, 200) == (10, 0, 110, 40), '向上越界整体夹回画面内')

    # 合成片：前 30 帧字幕带在 y=300，后 30 帧突然挪到 y=440
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, 'band.mp4')
        writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*'mp4v'),
                                 30.0, (960, 540))
        for i in range(60):
            fr = np.zeros((540, 960, 3), np.uint8)
            y = 300 if i < 30 else 440
            fr[y:y + 92, 100:800] = 255
            writer.write(fr)
        writer.release()

        fixed = (100, 421, 800, 513)          # 高 92，中心 467
        cfg = {'block_seconds': 0.5, 'sample_every': 3,
               'min_hits_per_block': 2, 'search_y_min_ratio': 0.0,
               'search_y_max_ratio': 1.0, 'min_peak': 1000,
               'max_shift_ratio': 0.9, 'smooth_blocks': 1,
               'dead_zone_ratio': 0.0}
        info = {}
        off = estimate_offsets(path, (540, 960, 3), 60, 30.0,
                               fixed_box=fixed,
                               mask_fn=lambda fr: fr[:, :, 0] > 128,
                               config=cfg, info=info)
        check(abs(float(off[:15].mean()) - (-121)) < 12,
              '前半段字幕带被定位到 y≈346（偏移 -121）')
        check(abs(float(off[45:].mean()) - 19) < 12,
              '后半段字幕带挪到 y≈486 后能跟着移动')
        check(info.get('fallback') is None, '正常片源不需要回退')
        info3 = {}
        off3 = estimate_offsets(path, (540, 960, 3), 60, 30.0,
                                fixed_box=fixed,
                                mask_fn=lambda fr: fr[:, :, 0] > 128,
                                config=dict(cfg, dead_zone_ratio=0.5), info=info3)
        check(abs(float(off3[:15].mean()) - (-121)) < 12,
              '死区之外仍然跟随字幕带')
        check(not off3[45:].any(),
              '死区之内保持固定 ROI，避免无谓平移导致切点/取色漂移')
        check(info3.get('suppressed_blocks', 0) > 0, '被抑制的块有诊断记录')

        info2 = {}
        off2 = estimate_offsets(path, (540, 960, 3), 60, 30.0,
                                fixed_box=fixed,
                                mask_fn=lambda fr: fr[:, :, 0] > 128,
                                config=dict(cfg, min_peak=1e9), info=info2)
        check(not off2.any() and info2.get('fallback') == 'fixed',
              '全片无有效字幕时安全退回固定 ROI')

    base = color_signature(test_profile(), 'bt709')
    p_dyn = copy.deepcopy(test_profile())
    p_dyn['roi']['mode'] = 'dynamic'
    p_dyn['roi']['dynamic'] = {'source': 'hsv'}
    p_fix = copy.deepcopy(test_profile())
    p_fix['roi']['mode'] = 'fixed'
    check(color_signature(p_dyn, 'bt709') != base,
          '动态 ROI 纳入取色签名，不会误用 fixed 缓存')
    check(color_signature(p_fix, 'bt709') == base,
          'fixed 模式签名保持原样，旧缓存继续可用')


def test_text_layer(check):
    """M2 文字层：分类、段内投票、Actor 标记、events 刷新。"""
    print('[13] OCR 文字层：分类 / 投票 / 标记 / 事件刷新')
    from text_layer import (DEFAULTS, actor_label, band_from_profile,
                            classify_rows, frame_candidate, vote_text)

    cfg = dict(DEFAULTS)
    band = (1180, 1380)

    def row(y1, y2, text, score=0.9):
        return {'box': (100, y1, 300, y2), 'cy': (y1 + y2) / 2,
                'text': text, 'score': score}

    sub = row(1200, 1250, 'え?')
    title = row(200, 280, '紙を最後に', 0.8)
    label = row(300, 325, '修复系', 0.7)
    sub_r, other_r = classify_rows([sub, title, label], band, cfg)
    check(len(sub_r) == 1 and len(other_r) == 2, '字幕带与非字幕区被分开')
    check({k for _, k in other_r} == {'title', 'label'},
          '大标题与小标签按字号区分')
    cand = frame_candidate([sub, title, label], band, cfg)
    check(cand['text'] == 'え?' and cand['kind'] == 'subtitle',
          '字幕带文本优先作为该段台词')
    check([e['text'] for e in cand['extras']] == ['紙を最後に', '修复系'],
          '画面其它文字单独保留，供 ③ 分类使用')
    check(cand['other_kinds'] == ['label', 'title'],
          '其它区域文字的类别被记录')
    upper = row(1200, 1250, '不知火蛍')
    lower = row(1400, 1440, '能力：炎', 0.7)
    mixed = frame_candidate([upper, lower, title], band, cfg)
    check(mixed['text'] == '不知火蛍',
          '带内多行只取最靠近中心的一行，不串行')
    check(any(e['text'] == '能力：炎' for e in mixed['extras']),
          '被排除的带内文字归入 extras')
    check(frame_candidate([title, label], band, cfg)['kind'] == 'title',
          '没有对白字幕时回落到顶部大标题')

    a = {'text': 'はい', 'score': 0.9, 'kind': 'subtitle', 'extras': []}
    b = {'text': 'はい', 'score': 0.8, 'kind': 'subtitle', 'extras': []}
    d = {'text': 'いいえ', 'score': 0.99, 'kind': 'subtitle', 'extras': []}
    v = vote_text([a, b, d], cfg)
    check(v['text'] == 'はい' and v['votes'] == 2, '段内多数文本胜出')
    check(vote_text([a, d], cfg)['text'] == 'いいえ', '平手取置信度高的')
    check(vote_text([{'text': 'え?', 'score': 0.4, 'kind': 'subtitle',
                      'extras': []}], cfg)['low_conf'] is True,
          '低置信被标记出来')
    check(vote_text([None, None], cfg) is None, '全帧无文本返回 None')
    check(vote_text([dict(a, other_kinds=['title']),
                     dict(b, other_kinds=['label'])], cfg)['other_kinds']
          == ['label', 'title'], '非对白类别取多帧并集')

    check(actor_label('subtitle', False, cfg, ['title']) == '[+标题]',
          '伴随标题写进 Actor 列')
    check(actor_label('subtitle', True, cfg, ['title']) == '[+标题][?]',
          '伴随标题与低置信同时标记')
    check(actor_label('subtitle', False, cfg) == '', '普通对白不加标记')
    check(actor_label('title', False, cfg) == '[标题]', '标题写入标记')
    check(actor_label('label', True, cfg) == '[标签][?]', '标签与低置信同时标记')
    check(band_from_profile(test_profile(), (960, 540)) == (421, 513),
          '字幕带相对坐标换算正确')

    feat = synthetic_features()
    plain = TimelineEngine(test_profile(), debug_text=True).build(feat)
    check(plain.events[0][3] == plain.segments[0].role,
          '默认关闭 OCR 时 Name 列仍是原来的角色')
    p = copy.deepcopy(test_profile())
    p['ocr'] = {'enabled': True}
    eng = TimelineEngine(p, debug_text=True).build(feat)
    eng.segments[0].actor = '[标题]'
    eng.segments[0].text = '紙を最後に'
    eng.refresh_events()
    check(eng.events[0][3] == '[标题]', 'OCR 开启时 Actor 列写分类标记')
    check('紙を最後に' in eng.events[0][4], 'OCR 文本写进 ASS 事件')

    print('[14] OCR 文字后处理：小假名 / 长音校正（纯字符串、零退化）')
    from text_layer import OCR_TEXT_FIXES, normalize_ocr_text

    check(normalize_ocr_text('ちよっと') == 'ちょっと',
          '拗音 ょ 误识被校正')
    check(normalize_ocr_text('ゲ一ム') == 'ゲーム',
          '长音 ー 被读成汉字「一」时校正')
    check(normalize_ocr_text('破つた、なつてる') == '破った、なってる',
          '促音 っ 误识被校正（多条规则叠加）')
    check(normalize_ocr_text('じやない') == 'じゃない',
          '拗音 ゃ 误识被校正')
    good = 'ちょっとゲームじゃない、破った、なってる、一'
    check(normalize_ocr_text(good) == good,
          '已经正确的日语不被改动（不做字符级全局替换）')
    check(normalize_ocr_text('一') == '一',
          '单独的汉字「一」不会被误改成长音')
    check(normalize_ocr_text('ちよっと', {'normalize_text': False})
          == 'ちよっと', '开关关闭时原样返回，可一键回退')
    check(DEFAULTS['normalize_text'] is True and DEFAULTS['enabled'] is False,
          '校正默认开、OCR 文字层默认关，默认路径不加载本模块')
    fixed = frame_candidate([row(1200, 1250, 'ちよっと')], band, cfg)
    check(fixed['text'] == 'ちょっと' and fixed['raw_text'] == 'ちよっと',
          '每帧候选保留原始识别串，供人工 CER 抽检')
    off = dict(cfg, normalize_text=False)
    check(frame_candidate([row(1200, 1250, 'ちよっと')], band, off)['text']
          == 'ちよっと', '关闭校正时 frame_candidate 走原文')
    check(all(isinstance(a, tuple) and len(a) == 2 for a in OCR_TEXT_FIXES),
          '校正表是「错误串→正确串」二元组，便于人工抽检后扩充')

    print('[15] 独立非对白事件 / 低置信复核通道（默认关闭、零退化）')
    import json as _json
    from types import SimpleNamespace
    from text_layer import (EXTRA_EVENT_LABELS, build_extra_events,
                            render_review_text)

    with open(os.path.join(ROOT, 'profiles', 'parako_vertical.json'),
              encoding='utf-8') as f:
        real_ocr = _json.load(f)['ocr']
    check(real_ocr['enabled'] is False and real_ocr['extra_events'] is False
          and real_ocr['review_file'] is False,
          '真实 profile 三个开关默认全关，默认路径零退化')
    check(DEFAULTS['extra_events'] is False
          and DEFAULTS['review_file'] is False,
          'DEFAULTS 里两个新开关也默认关闭')

    feat2 = SimpleNamespace(pts=[i / 24.0 for i in range(240)], count=240)
    s1 = SimpleNamespace(start=24, end=48, style='原文同色#正文#1',
                         color_prefix='{\\c&HC8C703&}',
                         ocr_extras=[{'text': '能力：炎', 'kind': 'label'},
                                     {'text': '能力：炎', 'kind': 'label'},
                                     {'text': '修复系', 'kind': 'title'}])
    s2 = SimpleNamespace(start=72, end=96, style='原文同色#正文#1',
                         color_prefix='{\\c&H9B852E&}',
                         ocr_extras=[{'text': '再現系', 'kind': 'other'}])
    s3 = SimpleNamespace(start=120, end=144, style='原文同色#正文#1',
                         color_prefix='', ocr_extras=[])
    segs = [s1, s2, s3]
    check(build_extra_events(segs, feat2, dict(DEFAULTS)) == [],
          '开关关闭时不产生任何独立事件')
    ev = build_extra_events(segs, feat2, dict(DEFAULTS, extra_events=True))
    check(len(ev) == 3, '同段去重 + 空段跳过，独立事件数正确')
    check(ev[0][2] == '原文同色#正文#1',
          '独立事件复用段原有样式，不改样式表（默认产物零退化）')
    check(ev[0][3] == EXTRA_EVENT_LABELS['label'] == '[独立标签]',
          '独立事件在 Name 列标类别，不靠样式名区分')
    check(ev[0][4] == '{\\c&HC8C703&}能力：炎',
          '独立事件沿用段字心色前缀')
    check(ev[0][0] == 1.0 and ev[0][1] == 2.0,
          '独立事件时间沿用所在段，不猜新时间轴')
    check('[独立标题]' in [e[3] for e in ev]
          and '[独立其它]' in [e[3] for e in ev],
          'title / other 类别也各自出独立事件')
    check(len(build_extra_events(segs, feat2,
                                 dict(DEFAULTS, extra_events=True,
                                      max_extras_per_segment=1))) == 2,
          'max_extras_per_segment 限量生效')
    check(build_extra_events(segs, feat2,
                             dict(DEFAULTS, extra_events=True,
                                  max_extras_per_segment=0)) == [],
          '限量 0 等价于关闭')

    rep = {'segments': 20, 'recognized': 20, 'low_conf': 1,
           'extra_events': 3,
           'low_conf_segments': [{'segment': 18, 'time': '26.46s-27.21s',
                                  'raw': 'え?', 'text': 'え?',
                                  'score': 0.42, 'actor': '[?]'}],
           'non_dialog': [{'text': '能力：炎', 'kind': 'label'}],
           'normalizations': [{'segment': 2, 'raw': 'ちよっと',
                               'text': 'ちょっと'}]}
    txt = render_review_text(rep, 'test.mp4')
    check('低置信段' in txt and 'え?' in txt and '0.420' in txt,
          '复核清单含低置信段明细与置信度')
    check('能力：炎' in txt and 'ちよっと  ->  ちょっと' in txt,
          '复核清单含非对白文字与校正命中，可作 CER 抽检底稿')
    check('不会自动改文本' in txt,
          '复核清单明确是人工入口，不自动改文本也不扩规则表')
    check(render_review_text({'segments': 0, 'low_conf': 0}).count('（无）') == 3,
          '空报告也能渲染，不抛异常')
    # 回归：第十六轮首跑实片时 TextLayer 漏存 features，apply() 里取逐帧
    # 时间戳会 AttributeError；纯函数断言抓不到，这里补上实例级防线。
    from text_layer import TextLayer
    fake_feat = SimpleNamespace(pts=[i / 24.0 for i in range(240)],
                                count=240, fps=24.0,
                                resolution=(1080, 1920))
    fake_p = {'roi': {'detect': [0.0185, 0.6145833, 0.9815, 0.71875]},
              'ocr': {}}
    tl = TextLayer('dummy.mp4', fake_p, fake_feat, reader=lambda fr: [])
    check(tl.features is fake_feat,
          'TextLayer 保留 features，apply() 能按段取逐帧时间戳')
    check(len(build_extra_events([s1], tl.features,
                                 dict(DEFAULTS, extra_events=True))) == 2,
          '用 TextLayer 自己的 features 也能构造独立事件')
    # 第十九轮：字幕带放大预处理。实例级断言（纯函数自测抓不到 apply() 链路）。
    zoom_p = {'roi': fake_p['roi'], 'ocr': {'zoom_band': True}}
    tl_z = TextLayer('dummy.mp4', zoom_p, fake_feat, reader=lambda fr: [])
    img = np.zeros((1920, 1080, 3), np.uint8)
    big, zband = tl_z._prepare_frame(img)
    check(big.shape == (720, 2160, 3), '字幕带 2× 放大后尺寸正确')
    check(tuple(int(v) for v in zband) == (160, 560),
          '放大后 band 同步换算，检测框不会错位')
    plain_frame, plain_band = tl._prepare_frame(img)
    check(plain_frame is img and plain_band == tl.band,
          '默认关闭时原帧原样返回，OCR 行为零变化')
    check(DEFAULTS['zoom_band'] is False and tl.cfg['zoom_band'] is False
          and tl_z.cfg['zoom_band'] is True,
          '放大开关默认关、profile 可显式开启')
    # 第二十二轮：独立事件必须按 OCR 检测框定位，否则全部叠在字幕带里。
    from text_layer import extra_position_prefix
    s4 = SimpleNamespace(start=24, end=48, style='原文同色#正文#1',
                         color_prefix='{\\c&HC8C703&}',
                         ocr_extras=[{'text': '修复系', 'kind': 'title',
                                      'box': [200, 150, 400, 250]}])
    ev_pos = build_extra_events([s4], feat2,
                                dict(DEFAULTS, extra_events=True))
    # 第二十三轮：标题接在标题块下面（an8 顶对齐），不再压在原文上
    check(ev_pos[0][4] == '{\\an8\\pos(300,260)}{\\c&HC8C703&}修复系',
          '标题类独立事件接在检测框下方，不再压在烧录原文上')
    check(extra_position_prefix(None) == ''
          and extra_position_prefix([1, 2, 3]) == '',
          '缺框 / 残框时退回样式默认位置，不抛异常')
    check(extra_position_prefix([200, 300, 400, 500],
                                zoom=(160, 2.0)) == '{\\an2\\pos(150,300)}',
          '--ocr-zoom 的放大图坐标换回全帧坐标；默认放原文上方')
    s5 = SimpleNamespace(start=24, end=48, style='原文同色#正文#1',
                         color_prefix='{\\c&HC8C703&}',
                         ocr_extras=[{'text': '啊', 'kind': 'label',
                                      'box': [500, 1200, 560, 1300],
                                      'color': '{\\c&H2E9BFF&}'}])
    ev5 = build_extra_events([s5], feat2, dict(DEFAULTS, extra_events=True))
    check(ev5[0][4] == '{\\an2\\pos(530,1190)}{\\c&H2E9BFF&}啊',
          '标签类放原文上方，且用它自己框内取到的颜色')
    s6 = SimpleNamespace(start=24, end=48, style='原文同色#正文#1',
                         color_prefix='{\\c&HC8C703&}',
                         ocr_extras=[{'text': '紙を最後に', 'kind': 'title',
                                      'box': [300, 190, 780, 280]},
                                     {'text': '破った人が負け', 'kind': 'title',
                                      'box': [300, 330, 780, 420]}])
    ev6 = build_extra_events([s6], feat2, dict(DEFAULTS, extra_events=True))
    check(ev6[0][4].startswith('{\\an8\\pos(540,430)}')
          and ev6[1][4].startswith('{\\an8\\pos(540,508)}'),
          '多行标题按块下排：第一行接块底，第二行再加一个行距')
    check(DEFAULTS['cn_gap'] == 10 and DEFAULTS['cn_line_h'] == 78,
          '中文与原文的间距 / 标题行距有默认值，可由 profile 覆盖')
    check('[独立标题]' not in [e[3] for e in
                                build_extra_events([s1], feat2,
                                                   dict(DEFAULTS))],
          '开关关闭时定位改动不产生任何事件（默认路径零退化）')


def test_color_extraction(check, feat):
    print('[7] 取色：字心/描边方向与背景污染')
    from engine import subtitle_colors, dominant_bgr, color_signature
    cfg = {'mode': 'geometry', 'white_sat_max': 70, 'white_val_min': 205,
           'color_sat_min': 55, 'color_val_min': 120, 'min_pixels': 120,
           'quant_step': 12, 'snap_white': True}
    CYAN = np.array([200, 220, 30], np.int32)     # BGR 青
    WHITE = np.array([255, 255, 255], np.int32)
    MUD = np.array([153, 141, 65], np.int32)      # 背景暗青：旧算法会把它混进描边色

    def scene(inner, outer):
        img = np.full((132, 520, 3), 35, np.uint8)
        for x in (20, 150, 280, 410):
            img[20:42, x:x + 54] = color_tile(inner, outer)
        img[44:120, 20:500] = MUD                 # 紧贴字幕的大片背景色
        return img

    def close(a, b, tol=14):
        return a is not None and np.max(np.abs(np.asarray(a) - np.asarray(b))) <= tol

    fg = np.ones((132, 520), bool)
    # A 彩字心 + 白描边（竖屏实片的真实配色），旁边有干扰背景
    roi = scene(CYAN, WHITE)
    core, outline = subtitle_colors(roi, fg, cfg)
    check(close(core, CYAN), '彩字心识别正确，未被背景色带偏')
    check(close(outline, WHITE), '白描边识别正确，字心/描边没有对调')
    core709, outline709 = subtitle_colors(roi, fg, cfg, 'bt709')
    check(close(outline709, WHITE), 'BT.709 校正后白描边仍是纯白')
    check(not close(core709, core), 'BT.709 校正确实改变了字心色')

    # 旧 sat 模式保留可复现：它把白色判成字心，正是这次要修的反向 bug
    old_core, _ = subtitle_colors(roi, fg, dict(cfg, mode='sat'))
    check(close(old_core, WHITE), 'sat 旧模式仍复现「字心=白」的历史行为')

    # B 白字心 + 彩描边：几何判据自动反向，不靠色相特判
    roi2 = scene(WHITE, CYAN)
    core2, outline2 = subtitle_colors(roi2, fg, cfg)
    check(close(core2, WHITE), '白字心场景：字心判成白')
    check(close(outline2, CYAN), '白字心场景：描边判成青')

    blank = np.full((132, 520, 3), 35, np.uint8)
    c3, o3 = subtitle_colors(blank, fg, cfg)
    check(c3 is None and o3 is None, '无字幕帧不着色')

    # 众数取色能顶住 50% 背景混入，中位数会混出原片不存在的中间色
    px = np.vstack([np.tile(CYAN, (150, 1)), np.tile(MUD, (150, 1))])
    dom, _ = dominant_bgr(px, 12)
    check(close(dom, CYAN) or close(dom, MUD), '颜色众数只认真实存在的颜色')
    med = np.median(px, axis=0)
    check(not close(med, CYAN) and not close(med, MUD), '对照：全局中位数会被混成中间色')

    # 「直接取色」：颜色跨在量化块边界上时不该被硬边界切掉一半
    true = np.array([100, 150, 200], np.int32)
    spread = np.vstack([np.tile(true + d, (100, 1))
                        for d in ([0, 0, 0], [6, 6, 6], [-6, -6, -6], [10, 10, 10])])
    old_dom, _ = dominant_bgr(spread, 12)
    new_dom, _ = dominant_bgr(spread, 12, 24)
    check(np.linalg.norm(new_dom - true) < np.linalg.norm(old_dom - true),
          '直接取色比硬量化众数更贴近笔画真实色')
    check(np.allclose(dominant_bgr(spread, 12)[0], old_dom),
          'refine=0 时保留旧量化众数行为')
    # 笔画像素池已由白环孔洞隔离，残留背景只可能是少量杂点
    bg = np.tile([30, 200, 60], (50, 1))
    mixed, _ = dominant_bgr(np.vstack([spread, bg]), 12, 24)
    check(np.linalg.norm(mixed - true) < 12, '直接取色仍排除远离种子的背景杂点')

    # 帧级聚合用众数：单帧分割失效取到杂色，不该把整段拖成折中色
    from engine import TimelineEngine
    g = copy.copy(feat)
    n = min(40, feat.count - 2)
    g.core_bgr = np.full((feat.count, 3), -1, np.float32)
    g.accent_bgr = np.full((feat.count, 3), -1, np.float32)
    g.core_bgr[10:n] = [200, 200, 0]
    g.accent_bgr[10:n] = [255, 255, 255]
    g.core_bgr[15] = [30, 60, 200]
    pf = test_profile()
    pf['speaker']['mode'] = 'sample_color'
    pf['speaker']['color_extract'] = {'emit_core': True, 'emit_outline': True}
    code = TimelineEngine(pf)._sample_colors(g, 10, n)
    check('\\c&HC8C800&' in code, '帧级众数挡住单帧离群色')

    # 特征缓存必须带取色配置指纹，否则换算法后旧缓存会静默写错色
    s1 = color_signature({'speaker': {'mode': 'sample_color',
                                      'color_extract': {'mode': 'geometry'}}})
    s2 = color_signature({'speaker': {'mode': 'sample_color',
                                      'color_extract': {'mode': 'sat'}}})
    check(s1 != s2, '取色配置签名可区分新旧算法')
    with tempfile.TemporaryDirectory() as td:
        fp = os.path.join(td, 'c.npz')
        g = copy.copy(feat)
        g.color_sig = s1
        g.save(fp)
        check(FrameFeatures.load(fp).color_sig == s1, '缓存往返保留取色签名')


def test_color_space(check):
    print('[8] 色彩空间：cv2 BT.601 -> 播放器 BT.709')
    from engine import (rgb_space_matrix, convert_bgr_space, convert_image_space,
                        detect_color_space, color_signature, ass_color)
    check(np.allclose(rgb_space_matrix('bt601', 'bt601'), np.eye(3)),
          '同矩阵变换为单位阵')
    # 中性灰轴必须不变，否则纯白描边会被染色
    for val in (0, 128, 255):
        out = convert_bgr_space([val] * 3, dst='bt709')
        check(np.allclose(out, val, atol=1e-6), f'中性灰 {val} 不随矩阵改变')
    # 实片实测：cv2 读到 #14DBC6，播放器显示 #00C8C8
    cv2_cyan = [198, 219, 20]
    disp = convert_bgr_space(cv2_cyan, dst='bt709')
    check(np.allclose(disp, [200, 200, 0], atol=6),
          'BT.601→709 校正命中播放器实测色')
    check(ass_color(disp) != ass_color(cv2_cyan), '校正前后 ASS 颜色码确实不同')
    back = convert_bgr_space(disp, src='bt709', dst='bt601')
    check(np.allclose(back, cv2_cyan, atol=1e-6), '矩阵变换可逆')
    tile = np.zeros((2, 3, 3), np.uint8)
    tile[:] = cv2_cyan
    check(np.allclose(convert_image_space(tile, dst='bt709')[0, 0], disp, atol=1),
          '整图变换与单像素变换一致')
    check(np.allclose(convert_bgr_space(cv2_cyan), cv2_cyan),
          '未指定目标空间时原样返回')
    check(convert_bgr_space(None, dst='bt709') is None, 'None 安全透传')
    check(detect_color_space('no_such_file.mp4', 'none') == '',
          'color_space=none 可关闭校正')
    check(detect_color_space('no_such_file.mp4', 'bt601') == 'bt601',
          '可强制指定 bt601')
    prof = {'speaker': {'mode': 'sample_color',
                        'color_extract': {'mode': 'geometry'}}}
    check(color_signature(prof, 'bt709') != color_signature(prof, 'bt601'),
          '缓存签名区分色彩空间')
    check(color_signature(prof, None) != color_signature(prof, 'bt709'),
          '旧缓存（无空间标记）会被识别为过期')


def test_layered_outline(check, feat):
    print('[9] 双层描边：彩色字心 + 黑细边 + 白粗边')
    from engine import layered_outline
    cfg = {'enabled': True, 'inner_color': '&H00202020&', 'inner_bord': 4,
           'outer_color': '&H00FFFFFF&', 'outer_bord': 11}
    src = '{\\c&HC8C703&\\3c&HFFFFFF&}示范性字幕4'
    lower, upper = layered_outline(src, cfg)
    check('\\bord11' in lower and '\\3c&H00FFFFFF&' in lower, '底层是粗白边')
    check('\\bord4' in upper and '\\3c&H00202020&' in upper, '上层是细黑边')
    check('\\c&HC8C703&' in lower and '\\c&HC8C703&' in upper,
          '两行字心色完全一致，取色值不被改写')
    check(upper.endswith('示范性字幕4') and '{\\' not in upper.split('}')[1],
          '上层覆盖码之后只保留纯文本')
    check(layered_outline('没有颜色码的文本', cfg) is None, '无主色覆盖码时退回单层')
    check('\\fs80' in layered_outline(src, dict(cfg, font_size=80))[1],
          '可选字号覆盖生效')

    p = test_profile()
    p['speaker']['mode'] = 'sample_color'
    p['speaker']['fixed_style'] = 'Default'
    p['speaker']['outline_layers'] = dict(cfg)
    eng = TimelineEngine(p)
    eng.features = feat
    eng.events = [(0.0, 1.0, 'Default', '', src)]
    lines = [l for l in eng.render('dummy.mp4').splitlines()
             if l.startswith('Dialogue:')]
    check(len(lines) == 2, '单事件渲染成两条 Dialogue（Layer 0/1）')
    check(lines[0].startswith('Dialogue: 0,') and '\\bord11' in lines[0],
          'Layer 0 白边在下')
    check(lines[1].startswith('Dialogue: 1,') and '\\bord4' in lines[1],
          'Layer 1 黑边+字心在上')
    p['speaker']['outline_layers']['enabled'] = False
    eng2 = TimelineEngine(p)
    eng2.features = feat
    eng2.events = list(eng.events)
    check(len([l for l in eng2.render('dummy.mp4').splitlines()
               if l.startswith('Dialogue:')]) == 1, '关闭开关后恢复单层描边')


def test_post_outline(check, feat):
    print('[10] 灰风字幕组「边框后嵌入」工作流')
    from engine import (style_layer_info, master_text, embed_outline,
                        load_profile, TimelineEngine)
    check(style_layer_info('原文同色#正文#1') == ('正文', 1), '三组式样式名解析')
    check(style_layer_info('白边框#正文#2') == ('正文', 2), '边框层样式名解析')
    check(style_layer_info('旁白#1') == ('旁白', 1), '两组式样式名解析')
    check(style_layer_info('译注') is None, '不带层数的样式不参与')

    src = '{\\c&HC8C703&\\3c&HFFFFFF&\\bord11}示范性字幕4'
    cleaned = master_text(src)
    check('\\c&HC8C703&' in cleaned and '\\3c' not in cleaned
          and '\\bord' not in cleaned, '母版只留字心色，描边交给样式表')

    head = ('[V4+ Styles]\nFormat: Name, Fontname, Fontsize\n'
            'Style: 原文同色#正文#1,X,62\n'
            'Style: 白边框#正文#2,X,62\n\n[Events]\n'
            'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n')
    master = (head +
              'Dialogue: 0,0:00:01.00,0:00:02.00,原文同色#正文#1,,0,0,0,,{\\c&HC8C703&}第一句\n'
              'Dialogue: 0,0:00:03.00,0:00:04.00,原文同色#正文#1,,0,0,0,,{\\c&HED7257&}第二句\n')
    out = embed_outline(master)
    dlg = [l for l in out.splitlines() if l.startswith('Dialogue:')]
    check(len(dlg) == 4, '两句母版嵌入后变 4 行')
    check(dlg[0].startswith('Dialogue: 1,') and '原文同色#正文#1' in dlg[0],
          '顶层 #1 的 Layer 被抬高')
    check(dlg[1].startswith('Dialogue: 0,') and ',白边框#正文#2,' in dlg[1],
          '边框层 #2 在下，样式名无多余空格')
    check(dlg[1].endswith(dlg[0].split(',', 9)[-1]),
          '边框行继承原文与行内字心色（取色值不变）')
    check(len([l for l in embed_outline(out).splitlines()
               if l.startswith('Dialogue:')]) == 4, '重复运行不会重复叠加')
    plain = 'Dialogue: 0,0:00:01.00,0:00:02.00,译注,,0,0,0,,x\n'
    check(embed_outline(plain) == plain, '无边框样式时原样返回')

    dup = head.replace('Style: 白边框#正文#2,X,62',
                       'Style: 白边框#正文#2,X,62\nStyle: 黑边框#正文#2,X,62')
    try:
        embed_outline(dup)
        check(False, '同层重复边框应中止')
    except ValueError:
        check(True, '同层重复边框会报错（与 Lua 宏一致）')

    p = load_profile('parako_vertical')
    check(p['speaker']['outline_layers'].get('mode') == 'post',
          '竖屏 profile 启用后嵌入模式')
    with open(p['style_file'], 'r', encoding='utf-8') as f:
        style_text = f.read()
    infos = [style_layer_info(l[6:].split(',', 1)[0].strip())
             for l in style_text.splitlines() if l.startswith('Style:')]
    check(any(i == ('正文', 1) for i in infos) and any(i == ('正文', 2) for i in infos),
          '样式表含 #1 顶层与 #2 边框层，可直接跑 Aegisub 宏')

    eng = TimelineEngine(p)
    eng.features = feat
    eng.events = [(0.0, 1.0, '原文同色#正文#1', '', src)]
    m_lines = [l for l in eng.render('dummy.mp4', master=True).splitlines()
               if l.startswith('Dialogue:')]
    f_lines = [l for l in eng.render('dummy.mp4').splitlines()
               if l.startswith('Dialogue:')]
    check(len(m_lines) == 1 and '\\3c' not in m_lines[0],
          '母版一句话一行、无描边覆盖码')
    check(len(f_lines) == 2 and f_lines[0].startswith('Dialogue: 1,')
          and f_lines[1].startswith('Dialogue: 0,'),
          '成品由后嵌入展开成 2 行（#1 在上、#2 在下）')


def test_asr_layer(check):
    print('[16] M3 ASR 句级校验（只读、默认关闭、零退化）')
    import json as _json
    from types import SimpleNamespace
    import asr_layer
    from asr_layer import (DEFAULTS, build_asr_report, levenshtein,
                           normalize_for_match, parse_whisper_json,
                           render_asr_json, visual_segments)

    with open(os.path.join(ROOT, 'profiles', 'parako_vertical.json'),
              encoding='utf-8') as f:
        real_asr = _json.load(f)['asr']
    check(DEFAULTS['enabled'] is False and real_asr['enabled'] is False,
          '真实 profile 与 DEFAULTS 的 ASR 均默认关闭')
    check(normalize_for_match(' {\\c&HFFFFFF&}え？ ゲーム！') == 'えゲーム',
          '匹配规范化去覆盖码/空白/标点并保留假名与长音')
    check(levenshtein('ゲーム', 'ゲ一ム') == 1 and levenshtein('', 'あ') == 1,
          'ASR/OCR 文本编辑距离覆盖替换与插入')

    payload = {'transcription': [{'offsets': {'from': 1200, 'to': 2100},
                                  'text': ' こんにちは。'}]}
    speech = parse_whisper_json(payload)
    check(speech == [{'start': 1.2, 'end': 2.1, 'text': 'こんにちは。'}],
          'whisper.cpp 毫秒 offsets 正确换算为秒')
    feat = SimpleNamespace(pts=[i / 24.0 for i in range(240)], count=240)
    segs = [SimpleNamespace(start=24, end=48, text='こんにちは'),
            SimpleNamespace(start=72, end=96, text='え?'),
            SimpleNamespace(start=120, end=144, text='示范性字幕3')]
    fake_engine = SimpleNamespace(segments=segs)
    visuals = visual_segments(fake_engine, feat)
    check(visuals[0]['start'] == 1.0 and visuals[0]['end'] == 2.0,
          '视觉段复用 ASS 的 PTS 与右开 end 口径')
    check(visuals[2]['reference_text'] is None,
          '占位文本不会被当成 ASR 文本真值')

    cfg = dict(DEFAULTS, offset_threshold=0.05)
    report = build_asr_report(fake_engine, feat, speech, cfg)
    row = report['rows'][0]
    check(row['start_delta'] == 0.2 and row['end_delta'] == 0.1,
          '偏差按 ASR - 画面计算并保留正负方向')
    check(row['offset_flags'] == ['start_offset', 'end_offset'],
          '起止偏移分别按阈值标记')
    borderline = build_asr_report(fake_engine, feat,
                                  [{'start': 1.80004, 'end': 2.1, 'text': 'こんにちは'}],
                                  dict(DEFAULTS, offset_threshold=0.8))
    check(borderline['rows'][0]['start_delta'] == 0.8 and
          not borderline['rows'][0]['offset_flags'],
          '阈值判断与 JSON 偏差统一使用 0.1ms 报告口径')
    check(report['possible_missing_speech'] == 2 and
          report['unmatched'][0]['kind'] == 'visual_without_asr',
          '画面有段而声音未匹配会列入漏语音候选')
    check(report['timing']['start']['median'] == 0.2 and
          report['timing']['start']['max_abs'] == 0.2,
          '句级偏差汇总使用中位数与绝对值统计')
    check(report['cer'] == 0.0 and report['total_ref_chars'] == 5,
          '有 OCR/真值文本时计算匹配段 CER')

    extra_speech = speech + [{'start': 5.0, 'end': 5.8, 'text': '追加の発話'},
                             {'start': 7.0, 'end': 7.8, 'text': '画面にない発話'}]
    report2 = build_asr_report(fake_engine, feat, extra_speech, cfg)
    check(report2['possible_missing_visual'] == 1 and
          any(x['kind'] == 'asr_without_visual' for x in report2['unmatched']),
          '声音有段而画面未匹配会列入漏句候选')
    merged = build_asr_report(fake_engine, feat,
                              [{'start': 1.0, 'end': 4.0, 'text': 'こんにちはえ?'}], cfg)
    check(merged['matched'] == 2 and merged['alignment_groups'] == 1 and
          merged['rows'][0]['segment'] == '1-2' and merged['cer'] == 0.0,
          '连续画面段共享一个 ASR 段时只计一次文本和时间')
    empty = build_asr_report(fake_engine, feat, [], cfg)
    check(empty['matched'] == 0 and empty['cer'] is None and
          empty['timing']['start']['median'] is None,
          '空 ASR 不用 0 秒或 0 CER 冒充有效结果')
    check('追加の発話' in render_asr_json(report2) and report2['read_only'],
          'JSON 报告保留日文并明确只读边界')

    # 实例级主链路：假后端注入，不依赖真实程序/模型；ASR 开关不得改 ASS。
    feat2 = synthetic_features()
    with tempfile.TemporaryDirectory() as td:
        p0 = test_profile()
        out0 = os.path.join(td, 'plain.ass')
        plain = autosub('dummy.mp4', out0, p0, features=feat2)
        check(plain['asr'] is None, '缺省 asr 键时主入口不启动声音校验')
        p_off = copy.deepcopy(p0)
        p_off['asr'] = {'enabled': False}
        out_off = os.path.join(td, 'off.ass')
        autosub('dummy.mp4', out_off, p_off, features=feat2)
        check(open(out0, 'rb').read() == open(out_off, 'rb').read(),
              '显式关闭 ASR 与无 asr 键的 ASS 逐字节一致')
        original = asr_layer.transcribe_whisper_cpp
        try:
            asr_layer.transcribe_whisper_cpp = lambda *_args, **_kwargs: speech
            p_on = copy.deepcopy(p0)
            p_on['asr'] = {'enabled': True, 'report_file': False}
            out_on = os.path.join(td, 'on.ass')
            checked = autosub('dummy.mp4', out_on, p_on, features=feat2)
        finally:
            asr_layer.transcribe_whisper_cpp = original
        check(checked['asr'] is not None and checked['asr']['read_only'],
              'ASR 开启时通过假后端走通 autosub 实例链路')
        check(open(out0, 'rb').read() == open(out_on, 'rb').read(),
              'ASR 开启后最终 ASS 仍逐字节不变')
        check([(s.start, s.end, s.text) for s in checked['engine'].segments] ==
              [(s.start, s.end, s.text) for s in plain['engine'].segments],
              'ASR 校验不改切点或既有文本')


def main():
    passed = 0

    def check(cond, label):
        nonlocal passed
        assert cond, '失败: ' + label
        passed += 1
        print('  OK  ' + label)

    rng = np.random.default_rng(7)
    print('[1] 与旧版指纹兼容性')
    for _ in range(5):
        img = rng.integers(0, 256, (64, 48, 3), dtype=np.uint8)
        check(int(legacy_phash(img), 2) == phash_u64(img), 'pHash 位串一致')
    check(roi_abs((540, 960, 3), [0.15, 0.78, 0.85, 0.95]) == (144, 421, 816, 513),
          'ROI 相对坐标随分辨率缩放')

    print('[2] 时间码')
    check(timecode(1.005) == '0:00:01.01', '四舍五入而非截断')
    check(timecode(59.999) == '0:01:00.00', '百分秒进位正确')
    check(timecode(3661.5) == '1:01:01.50', '小时进位正确')

    print('[3] 分段与投票（手工特征）')
    p = test_profile()
    f = synthetic_features()
    eng = TimelineEngine(p).build(f)
    roles = [s.role for s in eng.segments]
    check('alpha' in roles, '颜色投票识别角色')
    p2 = test_profile()
    p2['detect']['method'] = 'phash'
    eng2 = TimelineEngine(p2).build(f)
    check(len(eng2.segments) >= 1, 'phash 回退路径可用')
    cuts = TimelineEngine(p)._split_by_hash(f, 0, 100)
    check(any(s == 40 or e == 40 for s, e in cuts), '段内稳定跳变被切开')

    print('[4] 合成视频端到端')
    with tempfile.TemporaryDirectory() as td:
        video = os.path.join(td, 'synthetic.mp4')
        make_video(video)
        out = os.path.join(td, 'out.ass')
        res = autosub(video, out, p, debug_text=True)
        check(2 <= res['segments'] <= 4, f"切出 {res['segments']} 段（预期 2–4）")
        times = [float(res['engine'].features.pts[s.start]) for s in res['engine'].segments]
        check(abs(times[0] - 1.0) < 0.25, f'首段起点 {times[0]:.2f}s ≈ 1.0s')
        check(res['roles'].get('alpha', 0) >= 1 and res['roles'].get('beta', 0) >= 1,
              '不同颜色的说话人都被识别')
        content = open(out, 'r', encoding='utf-8').read()
        check(content.count('Dialogue:') == res['events'], 'ASS 事件行数一致')
        check('[V4+ Styles]' in content and 'PlayResX: 960' in content, 'ASS 头与分辨率正确')
        check(not [x for x in os.listdir(td) if x.startswith('.autosubtitle-')],
              '原子写出无临时文件残留')

        print('[5] 可重入 / 缓存 / dry-run / 取消')
        res2 = autosub(video, out + '2', p, debug_text=True)
        check([(e[2], e[3]) for e in res['engine'].events] ==
              [(e[2], e[3]) for e in res2['engine'].events], '连续两次运行结果一致')
        cache = os.path.join(td, 'feat.npz')
        autosub(video, out, p, features_out=cache)
        check(os.path.isfile(cache), '特征缓存已保存')
        res3 = autosub(video, out, p, features=FrameFeatures.load(cache))
        check(res3['frames'] == res['frames'], '从缓存重建帧数一致')
        dry = os.path.join(td, 'dry.ass')
        autosub(video, dry, p, dry_run=True)
        check(not os.path.exists(dry), 'dry-run 不写文件')
        try:
            autosub(video, out, p, cancel=lambda: True)
            check(False, '取消应抛异常')
        except CancelledError:
            check(True, '取消被正确响应')

    print('[6] 真实 profile 冒烟（不改分辨率也能跑）')
    from engine import load_profile
    real = load_profile('flag')
    eng3 = TimelineEngine(real)
    eng3.build(f)
    check(eng3.render('dummy.mp4').startswith('[Script Info]'), 'flag profile 可渲染 ASS')

    test_color_extraction(check, f)
    test_color_space(check)
    test_layered_outline(check, f)
    test_post_outline(check, f)
    test_short_interjection(check)
    test_dynamic_roi(check)
    test_text_layer(check)
    test_asr_layer(check)
    from m4_m5_checks import run as test_m4_m5
    test_m4_m5(check)
    from op_special_checks import run as test_op_special
    test_op_special(check)
    from gui_checks import run as test_gui
    test_gui(check)
    from context_checks import run as test_context
    test_context(check)
    from free_backend_checks import run as test_free_backend
    test_free_backend(check)
    print('[7] OCR 帧级缓存与 ONNX 线程配置')
    from ocr_cache_checks import run as test_ocr_cache
    test_ocr_cache(check)
    print('[8] OCR 段内字幕切换细分与相邻重复合并')
    from segment_split_checks import run as test_segment_split
    test_segment_split(check)
    from story_context_checks import run as test_story_context
    test_story_context(check)

    print(f'\n全部通过：{passed} 项断言')


if __name__ == '__main__':
    main()
