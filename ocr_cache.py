# -*- coding: utf-8 -*-
"""M2 OCR 帧级结果缓存：同一视频 + 同一送检配置 + 同一帧号只推理一次。

只缓存 ``OCRBackend.read()`` 的返回值（box/cy/text/score），不缓存图像，
不改识别结果；缓存未命中时照常推理，读损坏/写失败一律静默回退，不中断主流程。

键包含视频指纹（路径 + 大小 + mtime）、影响「送进 OCR 的像素」的配置
（zoom 开关/倍率/padding）与检测阈值，换片源 / 换参数 / 升级缓存格式自动失效。

默认开启。环境变量：
    AUTOSUBTITLE_OCR_CACHE=0        关闭（回到逐帧推理的旧行为）
    AUTOSUBTITLE_OCR_CACHE_DIR=...  改缓存目录（分发时可指向临时盘）
"""
from __future__ import annotations

import hashlib
import json
import os

CACHE_VERSION = 2

# 只有这些配置会改变送进 OCR 的像素；投票/分类/行距等不影响 read()，
# 不纳入键，避免无关参数一改就把已付过 CPU 的结果全部作废。
PIXEL_KEYS = ('zoom_band', 'zoom_band_scale', 'zoom_band_pad')


def enabled_by_env() -> bool:
    return os.environ.get('AUTOSUBTITLE_OCR_CACHE', '1').strip().lower() \
        not in ('0', 'false', 'no', 'off')


def cache_root() -> str:
    override = os.environ.get('AUTOSUBTITLE_OCR_CACHE_DIR', '').strip()
    if override:
        return override
    base = (os.environ.get('LOCALAPPDATA') or os.environ.get('XDG_CACHE_HOME')
            or os.path.join(os.path.expanduser('~'), '.cache'))
    return os.path.join(base, 'AutoSubtitle', 'ocr_cache')


def _video_id(video: str) -> str:
    try:
        st = os.stat(video)
        return '%s|%d|%d' % (os.path.abspath(video), st.st_size, int(st.st_mtime))
    except OSError:
        return os.path.abspath(video)


def build_key(video, cfg, band, thresholds) -> str:
    payload = {
        'version': CACHE_VERSION,
        'video': _video_id(video),
        'band': [float(x) for x in band],
        'pixels': {k: cfg.get(k) for k in PIXEL_KEYS},
        'thresholds': dict(thresholds or {}),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]


def _encode(rows):
    return [{'box': [float(v) for v in r['box']], 'cy': float(r['cy']),
             'text': str(r['text']), 'score': float(r['score'])} for r in rows]


def _decode(data):
    if not isinstance(data, list):
        raise ValueError('缓存不是数组')
    out = []
    for r in data:
        box = r['box']
        if not isinstance(box, list) or len(box) != 4:
            raise ValueError('缓存 box 结构损坏')
        out.append({'box': tuple(float(v) for v in box),
                    'cy': float(r['cy']), 'text': str(r['text']),
                    'score': float(r['score'])})
    return out


class FrameCache:
    """内存优先 + 磁盘持久化；两者都不影响下游对返回值的只读使用。"""

    def __init__(self, video, cfg, band, thresholds=None, enabled=True):
        self.enabled = bool(enabled) and enabled_by_env()
        self.dir = (os.path.join(cache_root(),
                                 build_key(video, cfg, band, thresholds))
                    if self.enabled else '')
        self._mem = {}
        self.hits = 0
        self.misses = 0

    def get(self, fi):
        if not self.enabled:
            return None
        fi = int(fi)
        if fi in self._mem:
            self.hits += 1
            return [dict(r) for r in self._mem[fi]]
        path = os.path.join(self.dir, '%d.json' % fi)
        try:
            with open(path, 'r', encoding='utf-8') as handle:
                rows = _decode(json.load(handle))
        except (OSError, ValueError, KeyError, TypeError):
            self.misses += 1
            return None
        self._mem[fi] = rows
        self.hits += 1
        return [dict(r) for r in rows]

    def put(self, fi, rows):
        if not self.enabled:
            return
        fi = int(fi)
        stored = _encode(rows)
        self._mem[fi] = [dict(r, box=tuple(r['box'])) for r in stored]
        try:
            os.makedirs(self.dir, exist_ok=True)
            path = os.path.join(self.dir, '%d.json' % fi)
            tmp = path + '.%d.tmp' % os.getpid()
            with open(tmp, 'w', encoding='utf-8') as handle:
                json.dump(stored, handle, ensure_ascii=False)
            os.replace(tmp, path)
        except (OSError, TypeError, ValueError):
            pass   # 缓存只是加速，写不进去不影响识别

    def stats(self):
        return {'enabled': self.enabled, 'hits': self.hits,
                'misses': self.misses, 'dir': self.dir}
