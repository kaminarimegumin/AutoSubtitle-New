# -*- coding: utf-8 -*-
"""动态字幕带 ROI：字幕上下挪动时，自动把检测/取色框跟过去。

设计要点（M0 实片实测后定稿）：
  1) **只平移 y、保持框高不变**。presence 分数是「字幕像素 / ROI 面积」，
     框高一变，分母就变，迟滞阈值会全部失准 —— 这是最容易踩的坑。
  2) 主路径是工程自有的 HSV 前景掩码全画面滑窗，**零新依赖**；
     OCR 文字框只作可选交叉验证（M0 实测通用轻量模型逐帧覆盖率仅 43%，
     但全片 y 主峰很准，适合兜底而非主判据）。
  3) 搜索范围限制在画面中下部，避开顶部标题 / 台标（M0 里 5 帧误判
     全部来自橙色大标题，它的掩码峰值比字幕还高）。
  4) 按时间块取中位 + 块间中值滤波，既能跟随片内位置变化，又抗单帧噪声。
  5) 任何一步失败都退回 dy=0，也就是原来的固定 ROI，绝不中断打轴。

本模块不 import engine，避免循环依赖：掩码函数与固定框由调用方传入。
"""
from __future__ import annotations

import numpy as np

DEFAULTS = {
    'source': 'hsv',              # hsv | ocr | hybrid
    'sample_every': 12,           # 每隔多少帧采一帧做滑窗
    'ocr_every': 48,              # source 含 ocr 时的稀疏采样步长
    'block_seconds': 4.0,         # 时间块长度
    'min_hits_per_block': 3,      # 块内至少几个有效样本才更新中心
    'search_y_min_ratio': 0.35,   # 搜索范围（占画面高度）
    'search_y_max_ratio': 0.95,
    'min_peak': 3000,             # 滑窗峰值低于此值视为「这帧没字幕」
    'max_shift_ratio': 0.35,      # 相对固定中心的最大偏移
    'smooth_blocks': 3,           # 块间中值滤波窗口（奇数）
    # 死区：固定 ROI 本身有半个框高的容差。滑窗找到的「最密横带」通常比
    # 框中心偏上几十像素（字幕上沿笔画更密），若照单全收会把 ROI 无谓地
    # 挪动，裁切内容一变，pHash 切点和取色样本都会漂。只有偏离超过死区
    # 才认为「字幕真的换了位置」。
    'dead_zone_ratio': 0.5,       # 相对框高，0 表示完全跟随
    'ocr_min_box_height': 12,
}


def shift_box(box, dy: int, frame_h: int) -> tuple[int, int, int, int]:
    """保持高度不变地垂直平移 ROI；越界时整体夹回画面内。"""
    x1, y1, x2, y2 = box
    height = y2 - y1
    if height <= 0 or height > frame_h:
        return box
    top = int(max(0, min(frame_h - height, y1 + int(dy))))
    return (x1, top, x2, top + height)


def band_center_from_mask(mask: np.ndarray, win_h: int, *,
                          y_min: float = 0, y_max: float | None = None,
                          min_peak: float = 0):
    """在整幅掩码上用高度 win_h 的滑窗找字幕像素最密的横带。

    返回 (中心 y, 窗口内像素数)；峰值不足 min_peak 时中心返回 None。
    这是纯函数，便于不依赖视频直接做单元断言。
    """
    m = np.asarray(mask)
    if m.ndim != 2 or win_h <= 0 or m.shape[0] < win_h:
        return None, 0.0
    h = m.shape[0]
    y_max = h if y_max is None else y_max
    row = m.sum(axis=1).astype(np.float64)
    conv = np.convolve(row, np.ones(win_h, dtype=np.float64), mode='valid')
    lo = int(max(0, y_min))
    hi = int(min(h - win_h, y_max - win_h))
    if hi < lo:
        lo, hi = 0, h - win_h
    seg = conv[lo:hi + 1]
    if seg.size == 0:
        return None, 0.0
    k = int(np.argmax(seg))
    peak = float(seg[k])
    if peak < min_peak:
        return None, peak
    return lo + k + win_h / 2.0, peak


def _median_filter(values: list[float], width: int) -> list[float]:
    if width <= 1 or len(values) < 3:
        return list(values)
    r = width // 2
    out = []
    for i in range(len(values)):
        a, b = max(0, i - r), min(len(values), i + r + 1)
        out.append(float(np.median(values[a:b])))
    return out


def _ocr_centers(frames_idx, cap, total, cfg, info):
    """可选的 OCR 文字框中心采样；缺依赖/异常时返回空列表，不影响主流程。"""
    import cv2
    try:
        from rapidocr_onnxruntime import RapidOCR
        ocr = RapidOCR()
    except Exception as exc:            # pragma: no cover - 取决于是否装了 OCR
        info['ocr_error'] = f'{type(exc).__name__}: {exc}'
        return []
    out = []
    for i in frames_idx:
        cap.set(cv2.CAP_PROP_POS_FRAMES, i)
        ok, fr = cap.read()
        if not ok:
            continue
        try:
            result, _ = ocr(fr)
        except Exception:
            continue
        for item in (result or []):
            try:
                pts = np.asarray(item[0], dtype=float).reshape(-1, 2)
            except (IndexError, TypeError, ValueError):
                continue
            y1, y2 = float(pts[:, 1].min()), float(pts[:, 1].max())
            if y2 - y1 >= float(cfg['ocr_min_box_height']):
                out.append((y1 + y2) / 2.0)
    info['ocr_boxes'] = len(out)
    return out


def estimate_offsets(videopath: str, frame_shape, total: int, fps: float, *,
                     fixed_box, mask_fn, config: dict | None = None,
                     info: dict | None = None, cancel=None) -> np.ndarray:
    """返回逐帧 y 偏移数组（长度 total）；任何异常都安全退回全 0。"""
    info = info if info is not None else {}
    cfg = {**DEFAULTS, **(config or {})}
    offsets = np.zeros(max(0, total), dtype=np.int32)
    if total <= 0 or fps <= 0:
        return offsets

    h = frame_shape[0]
    win_h = fixed_box[3] - fixed_box[1]
    fixed_cy = (fixed_box[1] + fixed_box[3]) / 2.0
    y_min = float(cfg['search_y_min_ratio']) * h
    y_max = float(cfg['search_y_max_ratio']) * h
    step = max(1, int(cfg['sample_every']))
    sample_idx = list(range(0, total, step))
    centers: list[tuple[int, float]] = []

    import cv2
    cap = cv2.VideoCapture(videopath)
    if not cap.isOpened():
        info['error'] = '无法打开视频，已回退固定 ROI'
        return offsets
    try:
        for i in sample_idx:
            if cancel and cancel():
                from engine import CancelledError
                raise CancelledError('用户取消')
            cap.set(cv2.CAP_PROP_POS_FRAMES, i)
            ok, fr = cap.read()
            if not ok:
                continue
            mask = mask_fn(fr)
            cy, peak = band_center_from_mask(
                mask, win_h, y_min=y_min, y_max=y_max,
                min_peak=float(cfg['min_peak']))
            if cy is not None:
                centers.append((i, cy))
        if 'ocr' in str(cfg['source']):
            ocr_idx = list(range(0, total, max(1, int(cfg['ocr_every']))))
            ocr_centers = _ocr_centers(ocr_idx, cap, total, cfg, info)
            if ocr_centers:
                hist, edges = np.histogram(ocr_centers, bins=24, range=(0, h))
                k = int(np.argmax(hist))
                info['ocr_peak'] = [float(edges[k]), float(edges[k + 1])]
                info['ocr_center'] = float(np.median(ocr_centers))
    finally:
        cap.release()

    info['sampled'] = len(sample_idx)
    info['valid_samples'] = len(centers)
    info['fixed_center'] = fixed_cy

    # OCR 兜底：HSV 全片一个有效样本都没有时，用文字框主峰顶上
    if not centers and info.get('ocr_center') is not None:
        centers = [(0, float(info['ocr_center']))]
        info['fallback'] = 'ocr'
    if not centers:
        info['fallback'] = 'fixed'
        return offsets

    block = max(1, int(round(fps * float(cfg['block_seconds']))))
    n_blocks = (total + block - 1) // block
    block_cy: list[float] = []
    last = float(np.median([c for _, c in centers]))
    min_hits = max(1, int(cfg['min_hits_per_block']))
    for b in range(n_blocks):
        lo, hi = b * block, (b + 1) * block
        vals = [c for i, c in centers if lo <= i < hi]
        if len(vals) >= min_hits:
            last = float(np.median(vals))
        block_cy.append(last)
    if str(cfg['source']) != 'ocr':
        block_cy = _median_filter(block_cy, int(cfg['smooth_blocks']))
    info['block_centers'] = [round(x, 1) for x in block_cy]

    max_shift = float(cfg['max_shift_ratio']) * h
    dead = float(cfg['dead_zone_ratio']) * win_h
    suppressed = 0
    for b, cy in enumerate(block_cy):
        delta = cy - fixed_cy
        if abs(delta) <= dead:
            dy = 0
            suppressed += 1
        else:
            dy = int(round(max(-max_shift, min(max_shift, delta))))
        offsets[b * block:min(total, (b + 1) * block)] = dy
    info['dead_zone'] = dead
    info['suppressed_blocks'] = suppressed
    info['offsets_minmax'] = [int(offsets.min()), int(offsets.max())]
    return offsets
