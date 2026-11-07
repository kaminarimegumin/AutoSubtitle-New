# -*- coding: utf-8 -*-
"""OCR 文字层：段内字幕切换细分 + 相邻重复段合并（纯逻辑，无 IO）。

一期的切分依据是画面 pHash / 颜色变化，遇到字体、颜色相同而只换文字的
连续台词会漏切，于是一个 Segment 横跨多条字幕；旧文字层每段只投票出一条
文本，段内其余台词就被静默丢弃。本模块用逐帧 pHash 的「稳定显示区间」
把这类段再切细，每个区间单独送 OCR，最后把相邻同文本段并回去修重复过切。

只在 --ocr 且使用真实 OCRBackend 时启用；不碰默认打轴路径、不改 profile、
不新增样式表行、不引入任何片源文本规则。
"""
from __future__ import annotations

import os
import re
from collections import Counter
from copy import copy
from difflib import SequenceMatcher

SPLIT_DEFAULTS = {
    'enabled': True,
    'min_stable_seconds': 0.15,
    'frames_per_block': 1,
    'merge_duplicates': True,
    'max_blocks': 6,
    'color_tolerance': 8,
    # 同一条字幕的淡入 / 抖动会让相邻稳定块读出略不同的文本；只在同一个
    # 原段细分出来的子段之间做「近似文本」合并，绝不跨段合并不同台词。
    'merge_similar': True,
    'similarity_ratio': 0.85,
    'similarity_max_extra': 2,
}

_PRIMARY_COLOR = re.compile(r'\\c&H([0-9A-Fa-f]{6,8})&')


def primary_color(prefix):
    """取行内主色码（忽略 \3c 描边色 / 其它标签），返回 6 位大写十六进制。"""
    m = _PRIMARY_COLOR.search(prefix or '')
    return m.group(1)[-6:].upper() if m else None


def colors_close(a, b, tolerance=8):
    """同色字幕的逐帧采样会有 ±1 噪声，短段还可能没采到描边色。

    只比主色各通道差值；没有主色码时退回字符串比较。
    """
    ca, cb = primary_color(a), primary_color(b)
    if ca is None or cb is None:
        return (a or '') == (b or '')
    pa = tuple(int(ca[i:i + 2], 16) for i in (0, 2, 4))
    pb = tuple(int(cb[i:i + 2], 16) for i in (0, 2, 4))
    return all(abs(x - y) <= tolerance for x, y in zip(pa, pb))


def split_config(cfg):
    """兼容 profile 写子字典 / 布尔值 / 缺省三种形式。"""
    out = dict(SPLIT_DEFAULTS)
    raw = (cfg or {}).get('segment_split')
    if isinstance(raw, dict):
        out.update({k: v for k, v in raw.items() if k in out})
    elif raw is False:
        out['enabled'] = False
    return out


def env_enabled():
    """统一的环境变量总闸，与 OCR 缓存 / 线程开关口径一致。"""
    return os.environ.get('AUTOSUBTITLE_OCR_SPLIT', '1').strip().lower() not in (
        '0', 'false', 'no', 'off', '')


def stable_blocks(hashes, start, end, fps, min_stable_seconds=0.15,
                  max_blocks=6):
    """把 [start, end) 按逐帧 pHash 划成稳定显示区间。

    返回 [(block_start, block_end, rep_frame), ...]，块无缝覆盖整段。
    连续相同 hash 且长度 >= min_stable_frames 的 run 作为锚点（字幕稳定期）；
    淡入 / 转场 / 抖动的短 run 就近并入锚点。无锚点时整段一块。
    rep_frame 落在锚点内部，绝不落在切换帧上。
    """
    start, end = max(0, int(start)), min(len(hashes), int(end))
    if end <= start:
        return []
    min_frames = max(2, int(round(float(fps) * float(min_stable_seconds))))
    max_blocks = max(1, int(max_blocks))

    runs, s = [], start
    for i in range(start + 1, end):
        if int(hashes[i]) != int(hashes[i - 1]):
            runs.append((s, i))
            s = i
    runs.append((s, end))

    anchors = [(a, b) for a, b in runs if b - a >= min_frames]
    if not anchors:
        return [(start, end, (start + end) // 2)]
    if len(anchors) > max_blocks:
        # 极端碎片：只保留最长的若干稳定期，再按时间顺序还原
        keep = sorted(anchors, key=lambda r: r[1] - r[0], reverse=True)[:max_blocks]
        anchors = sorted(keep)

    bounds = [start]
    for (_, b1), (a2, _) in zip(anchors, anchors[1:]):
        bounds.append((b1 + a2) // 2)
    bounds.append(end)

    out = []
    for k, (a, b) in enumerate(anchors):
        lo, hi = bounds[k], bounds[k + 1]
        if hi <= lo:
            continue
        rep = max(lo, min(hi - 1, (a + b) // 2))
        out.append((lo, hi, rep))
    return out


def _norm_text(text):
    """只保留字母 / 数字 / 汉字 / 假名，去掉标点与空白（OCR 抖动主要差在标点）。"""
    return ''.join(ch for ch in (text or '') if ch.isalnum())


def texts_equivalent(a, b, min_ratio=0.85, max_extra=2):
    """判断两条 OCR 结果是否是「同一条台词的抖动变体」而非两句不同台词。"""
    na, nb = _norm_text(a), _norm_text(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    short, long = (na, nb) if len(na) <= len(nb) else (nb, na)
    if short in long and len(long) - len(short) <= max_extra:
        return True
    return SequenceMatcher(None, na, nb).ratio() >= min_ratio


def can_merge(prev, cur, tolerance=8, allow_similar=True,
              min_ratio=0.85, max_extra=2):
    """相邻两段可否并成一条：连续、同文本、同主色、都没有独立非对白文字。

    role 是内部判据且可能映射到同一 style，不参与比较；color_prefix 只比
    主色数值，避免逐帧采样噪声把同一条台词挡住。
    """
    text = (getattr(prev, 'text', '') or '').strip()
    other = (getattr(cur, 'text', '') or '').strip()
    if not text or not other:
        return False
    same_text = text == other
    if not same_text:
        if not (allow_similar and texts_equivalent(text, other,
                                                   min_ratio, max_extra)):
            return False
        # 近似合并只限同一个原段细分出来的子段：跨段的两句不同台词，
        # 即使字面接近也不能并（例如「交換し」与「交換して」）。
        group = getattr(prev, 'split_group', None)
        if group is None or group != getattr(cur, 'split_group', None):
            return False
    if getattr(prev, 'end', None) != getattr(cur, 'start', None):
        return False
    for attr in ('style', 'ocr_kind'):
        if getattr(prev, attr, None) != getattr(cur, attr, None):
            return False
    if not colors_close(getattr(prev, 'color_prefix', ''),
                        getattr(cur, 'color_prefix', ''), tolerance):
        return False
    if getattr(prev, 'ocr_extras', None) or getattr(cur, 'ocr_extras', None):
        # 同一原段细分出的块本来就共享原段的独立事件时间，合并是「还原」
        # 而不是拉长；跨段合并才可能把标题 / 标签凭空提前显示，一律禁止。
        group = getattr(prev, 'split_group', None)
        return group is not None and group == getattr(cur, 'split_group', None)
    return True


def merge_adjacent_duplicates(segments, tolerance=8, allow_similar=True,
                              min_ratio=0.85, max_extra=2):
    """合并过切重复与同段 OCR 抖动变体；不修改传入对象，返回新列表。

    连续可合并的一组里，文本取**出现次数最多的读法**（平手再比置信度 /
    长度）——同一条字幕被采到多次，多数读法比单帧置信度更可靠。
    """
    out, group = [], []

    def flush():
        if not group:
            return
        counts = Counter((g.text or '').strip() for g in group)
        top = max(counts.values())
        best = max((g for g in group if counts[(g.text or '').strip()] == top),
                   key=lambda g: (getattr(g, 'ocr_score', 0) or 0,
                                  len(g.text or '')))
        first = group[0]
        first.end = group[-1].end
        first.text = best.text
        first.ocr_score = getattr(best, 'ocr_score', 0)
        first.ocr_low_conf = getattr(best, 'ocr_low_conf', False)
        first.actor = getattr(best, 'actor', '')
        # 同组独立文字取并集：细分前它们本来就覆盖整段，合并后不丢标签
        extras, seen = [], set()
        for g in group:
            for extra in (getattr(g, 'ocr_extras', None) or []):
                key = (extra.get('text'), extra.get('kind'))
                if key not in seen:
                    seen.add(key)
                    extras.append(extra)
        first.ocr_extras = extras
        out.append(first)
        group.clear()

    for seg in segments:
        item = copy(seg)
        if group and can_merge(group[-1], item, tolerance, allow_similar,
                               min_ratio, max_extra):
            group.append(item)
        else:
            flush()
            group.append(item)
    flush()
    return out


def prepare_segments(segments, hashes, fps, cfg):
    """纯数值预拆分：返回 (新段列表, 统计)。没有多字幕的段原样保留。

    拆出来的子段带 ``ocr_rep_frame``，TextLayer 用它取代表帧；其余字段
    复制原段（时间轴由块边界给出）。文本比较留到 OCR 之后再做。
    """
    sc = split_config(cfg)
    hashes = list(hashes) if hashes is not None else []
    out, split_count, block_total = [], 0, 0
    for index, seg in enumerate(segments):
        blocks = stable_blocks(hashes, seg.start, seg.end, fps,
                               sc['min_stable_seconds'], sc['max_blocks'])
        if len(blocks) < 2:
            out.append(seg)
            continue
        split_count += 1
        block_total += len(blocks)
        for lo, hi, rep in blocks:
            part = copy(seg)
            part.start, part.end = lo, hi
            part.ocr_rep_frame = rep
            part.ocr_extras = []
            part.split_group = index   # 近似文本合并只在同一原段内进行
            out.append(part)
    stats = {'enabled': True, 'split_segments': split_count,
             'blocks': block_total,
             'new_events': block_total - split_count}
    return out, stats
