# -*- coding: utf-8 -*-
"""第三十三轮：段内字幕切换细分 / 相邻重复合并专项自测（不加载模型、不联网）。"""
from __future__ import annotations

import os
from types import SimpleNamespace
from unittest import mock

import numpy as np

import segment_split as ss
import text_layer as tl


def _seg(start, end, text='', style='S', color_prefix='', extras=None,
         split_group=None):
    return SimpleNamespace(start=start, end=end, role='undefined', style=style,
                           confidence=1.0, text=text,
                           color_prefix=color_prefix, ocr_kind='subtitle',
                           ocr_score=0.9, ocr_low_conf=False, actor='',
                           ocr_extras=extras or [], ocr_box=(),
                           split_group=split_group)


def _feat(hashes, fps=24.0):
    n = len(hashes)
    return SimpleNamespace(pts=[i / fps for i in range(n)], count=n,
                           fps=fps, resolution=(1080, 1920),
                           hashes=np.array(hashes, dtype=np.uint64))


def _profile():
    return {'roi': {'detect': [0.0185, 0.6145833, 0.9815, 0.71875]},
            'ocr': {}}


class _FakeCap:
    def __init__(self):
        self.pos = 0

    def isOpened(self):
        return True

    def set(self, _prop, value):
        self.pos = int(value)
        return True

    def read(self):
        img = np.zeros((1920, 1080, 3), np.uint8)
        img[0, 0, 0] = min(255, self.pos)
        return True, img

    def release(self):
        pass


def _run_apply(text_by_frame, hashes, seg_start=0, seg_end=40,
               inject_reader=False, split_env='1', with_real_backend=True):
    """用 mock 的 OCRBackend / VideoCapture 跑一次 TextLayer.apply()。"""
    def reader(frame):
        text = text_by_frame.get(int(frame[0, 0, 0]), '共通')
        return [{'box': (100, 1200, 900, 1280), 'cy': 1240,
                 'text': text, 'score': 0.9}]

    class FakeBackend:
        thresholds = {'det_thresh': 0.2, 'det_box_thresh': 0.3,
                      'text_score': 0.3}

        def read(self, frame):
            return reader(frame)

    engine = SimpleNamespace(segments=[_seg(seg_start, seg_end)])
    feat = _feat(hashes)
    layer = tl.TextLayer('fake.mp4', _profile(), feat,
                         reader=reader if inject_reader else None)
    env = {'AUTOSUBTITLE_OCR_SPLIT': split_env,
           'AUTOSUBTITLE_OCR_CACHE': '0'}
    with mock.patch.dict(os.environ, env):
        with mock.patch.object(tl.cv2, 'VideoCapture',
                               lambda _p: _FakeCap()):
            if with_real_backend:
                with mock.patch('ocr_backend.OCRBackend', FakeBackend):
                    report = layer.apply(engine)
            else:
                report = layer.apply(engine)
    return engine, report


def run(check):
    # ---- 配置与总闸 ----
    d = ss.split_config({})
    check(d['enabled'] is True and d['min_stable_seconds'] == 0.15
          and d['frames_per_block'] == 1 and d['merge_duplicates'] is True,
          '细分配置有安全默认值')
    check(ss.split_config({'segment_split': {'min_stable_seconds': 0.3,
                                             'merge_duplicates': False}})
          ['merge_duplicates'] is False
          and ss.split_config({'segment_split': {'min_stable_seconds': 0.3}})
          ['min_stable_seconds'] == 0.3,
          'profile 子字典可覆盖单项，其余保留默认')
    check(ss.split_config({'segment_split': False})['enabled'] is False,
          '子字典写 False 可直接关闭细分')
    check('nope' not in ss.split_config({'segment_split': {'nope': 1}}),
          '未知配置键不会混进生效配置')
    with mock.patch.dict(os.environ, {'AUTOSUBTITLE_OCR_SPLIT': '0'}):
        check(ss.env_enabled() is False, '环境变量 0 可一键关闭细分')
    with mock.patch.dict(os.environ, {'AUTOSUBTITLE_OCR_SPLIT': 'off'}):
        check(ss.env_enabled() is False, '环境变量 off 同样关闭细分')

    # ---- 稳定显示区间 ----
    hashes = [1] * 20 + [2] * 20
    blocks = ss.stable_blocks(hashes, 0, 40, 24.0)
    check(len(blocks) == 2, '两个稳定期切成两块')
    check(blocks[0][0] == 0 and blocks[-1][1] == 40
          and all(blocks[i][1] == blocks[i + 1][0]
                  for i in range(len(blocks) - 1)),
          '块无缝覆盖整段且边界单调')
    check(0 < blocks[0][2] < 20 and 20 <= blocks[1][2] < 40,
          '代表帧落在各自稳定期内部，不落在切换帧')
    # 中间插入 2 帧过渡抖动：短 run 应就近并入锚点，不产生第三块
    noisy = [1] * 19 + [7, 8] + [2] * 19
    blocks2 = ss.stable_blocks(noisy, 0, 40, 24.0)
    check(len(blocks2) == 2, '淡入 / 转场的短 run 不单独成块')
    check(ss.stable_blocks([i for i in range(40)], 0, 40, 24.0)
          == [(0, 40, 20)], '全程抖动无锚点时整段一块，代表帧取中点')
    check(ss.stable_blocks([5] * 40, 0, 40, 24.0)
          == [(0, 40, 20)], '全程稳定只出一块，不会硬拆')
    check(ss.stable_blocks(hashes, 40, 40, 24.0) == [],
          '空区间返回空列表')
    check(ss.stable_blocks(hashes, 35, 999, 24.0)[0][0] == 35
          and ss.stable_blocks(hashes, 35, 999, 24.0)[-1][1] == 40,
          'end 越界自动裁剪到特征长度')
    many = []
    for k in range(5):
        many += [k + 1] * 10
    check(len(ss.stable_blocks(many, 0, 50, 24.0, max_blocks=3)) == 3,
          'max_blocks 限制极端碎片')

    # ---- 相邻重复合并 ----
    a = _seg(0, 10, '同じ', extras=[])
    b = _seg(10, 20, '同じ', extras=[])
    c = _seg(20, 30, '違う', extras=[])
    merged = ss.merge_adjacent_duplicates([a, b, c])
    check(len(merged) == 2 and merged[0].start == 0 and merged[0].end == 20
          and merged[0].text == '同じ' and merged[1].text == '違う',
          '相邻同文本段合并时间轴，不同文本不动')
    check(a.end == 10, '合并返回新对象，不修改传入段')
    check(ss.primary_color('{\\c&H7C78CC&\\3c&HFFFFFF&}') == '7C78CC',
          '主色提取忽略描边色标签')
    check(ss.colors_close('{\\c&H57EFB8&\\3c&HFFFFFF&}',
                          '{\\c&H57EFB8&}'),
          '同主色、描边色有无不影响合并')
    check(ss.colors_close('{\\c&H7C78CC&}', '{\\c&H7B78CD&}'),
          '主色 ±1 的逐帧采样噪声视为同色')
    check(not ss.colors_close('{\\c&H57EFB8&}', '{\\c&HC7C703&}'),
          '真正换色不合并')
    check(not ss.colors_close('{\\c&H000010&}', '{\\c&H000000&}', 8)
          and ss.colors_close('{\\c&H000010&}', '{\\c&H000000&}', 20),
          '颜色容差可配置且边界生效')
    check(ss.can_merge(
        _seg(0, 10, 'X', color_prefix='{\\c&H7C78CC&\\3c&HFFFFFF&}'),
        _seg(10, 20, 'X', color_prefix='{\\c&H7B78CD&}')),
        '采样噪声 + 描边色差异的相邻同台词可合并')
    check(ss.can_merge(_seg(0, 10, 'X', style='A'),
                       _seg(10, 20, 'X', style='B')) is False,
          '样式不同不合并')
    check(ss.can_merge(_seg(0, 10, 'X'), _seg(11, 20, 'X')) is False,
          '时间不连续不合并')
    check(ss.can_merge(_seg(0, 10, ''), _seg(10, 20, '')) is False,
          '空文本不合并')
    check(ss.can_merge(_seg(0, 10, 'X'),
                       _seg(10, 20, 'X',
                            extras=[{'text': 'M', 'kind': 'label'}])) is False,
          '跨段带独立非对白文字不合并，避免标签时间被拉长')
    tagged = [
        _seg(0, 10, '同じ', extras=[{'text': 'M', 'kind': 'label'}],
             split_group=3),
        _seg(10, 20, '同じ', extras=[{'text': 'M', 'kind': 'label'}],
             split_group=3),
        _seg(20, 30, '同じ', extras=[{'text': 'K', 'kind': 'title'}],
             split_group=3),
    ]
    merged_e = ss.merge_adjacent_duplicates(tagged)
    check(len(merged_e) == 1 and merged_e[0].end == 30
          and len(merged_e[0].ocr_extras) == 2,
          '同组带独立文字的块可合并还原，extras 取并集不丢标签')
    check(ss.merge_adjacent_duplicates([]) == [], '空段列表不抛异常')

    # ---- 同段 OCR 抖动变体（通用误拆修复）----
    check(ss.texts_equivalent('豪運.…', '豪運強…')
          and ss.texts_equivalent('力と交換…', '力と交換だ…'),
          '同条台词的标点 / 多字抖动判为等价')
    check(ss.texts_equivalent('その豪邸と', 'その豪邸と！'),
          '仅标点差异判为等价')
    check(not ss.texts_equivalent('その豪邸と', '王の資格を')
          and not ss.texts_equivalent('100万円', '100万以上る')
          and not ss.texts_equivalent('そろそろ', '終われって'),
          '真正不同的台词 / 数值串不会被误判为等价')
    jitter = [_seg(0, 10, '豪運.…', split_group=7),
              _seg(10, 20, '豪運強…', split_group=7),
              _seg(20, 30, '豪運.…', split_group=7)]
    merged_j = ss.merge_adjacent_duplicates(jitter)
    check(len(merged_j) == 1 and merged_j[0].start == 0
          and merged_j[0].end == 30,
          '同一原段细分出的抖动变体并回一条，不产生假台词')
    check(merged_j[0].text == '豪運.…',
          '组内按多数票选文本，不被单帧误识别的「豪運強…」带偏')
    check(jitter[1].text == '豪運強…', '合并返回新对象，不改传入段')
    cross = [_seg(0, 10, '交換し', split_group=1),
             _seg(10, 20, '交換して', split_group=2)]
    check(len(ss.merge_adjacent_duplicates(cross)) == 2,
          '跨段的近似文本不合并，避免吞掉相邻台词')
    check(len(ss.merge_adjacent_duplicates(jitter, allow_similar=False)) == 3,
          'merge_similar=False 可回退到只合并完全相同文本')

    # ---- 预拆分 ----
    prepared, stats = ss.prepare_segments(
        [_seg(0, 40, style='S', color_prefix='{\\c&H1&}')], hashes, 24.0, {})
    check(len(prepared) == 2 and stats['split_segments'] == 1
          and stats['blocks'] == 2 and stats['new_events'] == 1,
          '预拆分把一段拆成两块并给出统计')
    check(prepared[0].start == 0 and prepared[-1].end == 40
          and prepared[0].end == prepared[1].start,
          '子段时间轴无缝衔接')
    check(all(hasattr(p, 'ocr_rep_frame') for p in prepared)
          and prepared[0].style == 'S'
          and prepared[0].color_prefix == '{\\c&H1&}',
          '子段带代表帧并继承原段样式 / 颜色')
    check(prepared[0].split_group == prepared[1].split_group
          and prepared[0].split_group is not None,
          '同原段的子段带相同 split_group，供抖动变体合并限定范围')
    unchanged, stats0 = ss.prepare_segments([_seg(0, 10)], [3] * 10, 24.0, {})
    check(len(unchanged) == 1 and stats0['new_events'] == 0,
          '单稳定期段原样保留，不增加事件')

    # ---- 端到端接线（mock，无模型 / 无网络）----
    text_map = {10: '前半', 30: '後半'}
    eng, rep = _run_apply(text_map, hashes)
    check(rep['segment_split']['enabled'] is True
          and rep['segment_split']['split_segments'] == 1,
          '真实 OCR 分支启用段内细分并写进报告')
    check(len(eng.segments) == 2
          and eng.segments[0].text == '前半'
          and eng.segments[1].text == '後半',
          '段内两条不同台词各自出文本，不再被投票丢掉一条')
    eng2, rep2 = _run_apply({10: '同じ', 30: '同じ'}, hashes)
    check(len(eng2.segments) == 1 and eng2.segments[0].start == 0
          and eng2.segments[0].end == 40
          and rep2['segment_split']['merged_events'] == 1,
          '相邻同文本自动并回一条，修掉重复过切')
    eng3, rep3 = _run_apply(text_map, hashes, inject_reader=True)
    check(rep3['segment_split']['enabled'] is False
          and len(eng3.segments) == 1,
          '注入 reader 的自测仍走旧路径，调用次数契约不变')
    eng4, rep4 = _run_apply(text_map, hashes, split_env='0')
    check(rep4['segment_split']['enabled'] is False
          and len(eng4.segments) == 1,
          'AUTOSUBTITLE_OCR_SPLIT=0 可完整回退旧行为')
    check('ocr_cache' in rep and 'segments' in rep,
          '新增统计不破坏原有报告字段')
