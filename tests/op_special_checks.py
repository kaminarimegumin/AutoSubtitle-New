# -*- coding: utf-8 -*-
"""OP / 转场的真实 profile 配置 + 注入帧哈希回归；不冒充真实 OP 片源验收。"""
import copy

import numpy as np

from engine import FrameFeatures, Segment, TimelineEngine, hash_from_str, load_profile


def _features(n=700):
    return FrameFeatures(
        presence=np.zeros(n, np.float32), hashes=np.zeros(n, np.uint64),
        full_hashes=np.zeros(n, np.uint64), switch_hashes=np.zeros(n, np.uint64),
        rates=np.zeros((n, 1), np.float32), sampled=np.zeros(n, bool),
        pts=np.arange(n) / 30.0, fps=30.0, resolution=(1920, 1080))


def _engine(profile, op_index=None):
    eng = TimelineEngine(profile, op_index=op_index)
    eng.segments = [Segment(0, 20), Segment(400, 450)]
    return eng


def run(check):
    print('[19] OP / 转场：真实配置与注入帧边界（非真实 OP 片源）')
    profile = load_profile('flag')
    target = hash_from_str(profile['special']['openings'][0]['hash'])

    feat = _features()
    feat.full_hashes[7] = np.uint64(target)
    eng = _engine(copy.deepcopy(profile))
    events = eng._apply_opening(feat)
    check(eng.op_hit == {'name': '远古OP', 'start_frame': 7, 'end_frame': 322} and
          len(events) == 5 and events[0][3] == 'Opening' and
          [ (s.start, s.end) for s in eng.segments ] == [(400, 450)],
          'OP 精确帧命中类型/跳过区间/固定台词并剔除覆盖段')

    near = _features()
    near.full_hashes[7] = np.uint64(target ^ ((1 << 9) - 1))
    near_eng = _engine(copy.deepcopy(profile))
    check(len(near_eng._apply_opening(near)) == 5,
          'OP 汉明距离 9 在阈值 10 内命中')
    boundary = _features()
    boundary.full_hashes[7] = np.uint64(target ^ ((1 << 10) - 1))
    boundary_eng = _engine(copy.deepcopy(profile))
    check(boundary_eng._apply_opening(boundary) == [],
          'OP 汉明距离 10 按严格小于阈值拒绝')

    restricted = _engine(copy.deepcopy(profile), op_index=1)
    check(restricted._apply_opening(feat) == [],
          '指定 OP 序号时不会被其它 OP 指纹抢占')
    no_op = _engine(load_profile('parako_vertical'))
    check(no_op._apply_opening(feat) == [],
          '无 OP 配置的竖屏实片 profile 不会误命中')

    transition_profile = load_profile('flag')
    transition_target = hash_from_str(transition_profile['special']['transition']['hash'])
    transition_feat = _features()
    transition_feat.switch_hashes[10] = np.uint64(transition_target)
    transition_feat.switch_hashes[11] = np.uint64(transition_target)
    transition_eng = TimelineEngine(transition_profile)
    transition_eng.segments = [Segment(12, 40)]
    transition_eng._apply_transitions(transition_feat)
    check(transition_eng.segments[0].role == 'trans' and
          transition_eng.segments[0].style == '转场#1' and
          transition_eng.segments[0].start == 12,
          '转场连续真实配置哈希只命中一次并应用样式与非负起点偏移')
