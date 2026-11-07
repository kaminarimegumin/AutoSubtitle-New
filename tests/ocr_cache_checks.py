# -*- coding: utf-8 -*-
"""第三十二轮：OCR 帧级缓存 + ONNX 线程调优的纯函数自测。

不加载 ONNX 模型、不打开视频、不联网；只验证缓存失效/回退契约与线程配置。
"""
import json
import os
import tempfile
from unittest import mock

import ocr_backend
import ocr_cache


CFG = {'frames_per_segment': 2, 'zoom_band': False,
       'zoom_band_scale': 2.0, 'zoom_band_pad': 80,
       'cn_gap': 10, 'min_confidence': 0.6}
THR = {'det_thresh': 0.2, 'det_box_thresh': 0.3, 'text_score': 0.3}
BAND = (1180, 1380)
ROWS = [{'box': (10.0, 20.0, 300.0, 60.0), 'cy': 40.0,
         'text': 'こんにちは', 'score': 0.91},
        {'box': (50.0, 1200.0, 900.0, 1280.0), 'cy': 1240.0,
         'text': '何この紙を元通りに', 'score': 0.87}]


def run(check):
    # --- 环境开关与目录 -------------------------------------------------
    with mock.patch.dict(os.environ, {}, clear=True):
        check(ocr_cache.enabled_by_env() is True, '缓存默认开启')
        check(ocr_cache.cache_root().endswith(
            os.path.join('AutoSubtitle', 'ocr_cache')), '默认缓存目录在用户缓存区')
    for value in ('0', 'off', 'FALSE', 'no'):
        with mock.patch.dict(os.environ, {'AUTOSUBTITLE_OCR_CACHE': value}):
            check(ocr_cache.enabled_by_env() is False,
                  'AUTOSUBTITLE_OCR_CACHE=%s 关闭缓存' % value)
    with mock.patch.dict(os.environ, {'AUTOSUBTITLE_OCR_CACHE_DIR': '/tmp/ocrx'}):
        check(ocr_cache.cache_root() == '/tmp/ocrx', '缓存目录可被环境变量覆盖')

    # --- 键的失效边界 ---------------------------------------------------
    with tempfile.TemporaryDirectory() as td:
        video = os.path.join(td, 'clip.mp4')
        with open(video, 'wb') as f:
            f.write(b'0123456789')
        base = ocr_cache.build_key(video, CFG, BAND, THR)
        check(base == ocr_cache.build_key(video, CFG, BAND, THR),
              '同视频同配置缓存键稳定')
        check(len(base) == 24 and base.isalnum(), '缓存键是定长十六进制摘要')

        cfg2 = dict(CFG, zoom_band=True)
        check(ocr_cache.build_key(video, cfg2, BAND, THR) != base,
              'zoom 开关变化使缓存失效')
        cfg3 = dict(CFG, zoom_band_scale=1.5)
        check(ocr_cache.build_key(video, cfg3, BAND, THR) != base,
              'zoom 倍率变化使缓存失效')
        cfg4 = dict(CFG, cn_gap=99, min_confidence=0.9)
        check(ocr_cache.build_key(video, cfg4, BAND, THR) == base,
              '不影响送检像素的参数不误伤缓存')
        check(ocr_cache.build_key(video, CFG, (1180, 1400), THR) != base,
              '字幕带变化使缓存失效')
        check(ocr_cache.build_key(video, CFG, BAND, dict(THR, text_score=0.5))
              != base, '检测阈值变化使缓存失效')
        with open(video, 'ab') as f:
            f.write(b'changed')
        check(ocr_cache.build_key(video, CFG, BAND, THR) != base,
              '视频大小变化使缓存失效')
        before_mtime = ocr_cache.build_key(video, CFG, BAND, THR)
        os.utime(video, (1000000000, 1000000000))
        check(ocr_cache.build_key(video, CFG, BAND, THR) != before_mtime,
              '视频 mtime 变化使缓存失效')
        missing = os.path.join(td, 'missing.mp4')
        check(ocr_cache.build_key(missing, CFG, BAND, THR)
              == ocr_cache.build_key(missing, CFG, BAND, THR)
              and ocr_cache.build_key(missing, CFG, BAND, THR) != base,
              '不存在的视频也有稳定且不同的指纹')

        # --- 编解码 -----------------------------------------------------
        decoded = ocr_cache._decode(ocr_cache._encode(ROWS))
        check(len(decoded) == 2 and decoded[0]['text'] == 'こんにちは',
              '编码往返文本一致')
        check(isinstance(decoded[0]['box'], tuple) and len(decoded[0]['box']) == 4,
              '解码后 box 恢复为四元 tuple')
        check(decoded[1]['score'] == 0.87 and isinstance(decoded[1]['cy'], float),
              '解码后置信度与中心点为 float')
        for broken in ({'box': [1, 2, 3]}, {'foo': 1}, 'not-a-list', None):
            try:
                ocr_cache._decode([broken] if isinstance(broken, dict) else broken)
                ok = False
            except (ValueError, KeyError, TypeError):
                ok = True
            check(ok, '损坏缓存结构被拒绝并触发回退')

        # --- 内存 + 磁盘缓存 ---------------------------------------------
        cache_dir = os.path.join(td, 'cache')
        with mock.patch.dict(os.environ, {'AUTOSUBTITLE_OCR_CACHE_DIR': cache_dir}):
            c1 = ocr_cache.FrameCache(video, CFG, BAND, THR)
            check(c1.get(7) is None, '未写入时缓存未命中')
            c1.put(7, ROWS)
            hit = c1.get(7)
            check(hit is not None and hit[1]['text'] == '何この紙を元通りに',
                  '同帧号命中缓存')
            check(c1.get(8) is None, '不同帧号互不串用')
            hit[0]['text'] = 'MUTATED'
            check(c1.get(7)[0]['text'] == 'こんにちは',
                  '返回值是副本，下游改动不污染缓存')
            check(c1.stats()['hits'] == 2 and c1.stats()['misses'] == 2,
                  '命中/未命中计数正确')

            c2 = ocr_cache.FrameCache(video, CFG, BAND, THR)
            c2.put(8, ROWS)
            c3 = ocr_cache.FrameCache(video, CFG, BAND, THR)
            check(c3.get(7) is not None and c3.get(8) is not None,
                  '跨实例/跨运行的磁盘缓存可读回')
            check(c3.get(7)[0]['box'] == (10.0, 20.0, 300.0, 60.0),
                  '磁盘读回的 box 数值与类型一致')

            bad = os.path.join(c3.dir, '8.json')
            with open(bad, 'w', encoding='utf-8') as f:
                f.write('{ this is not json')
            c4 = ocr_cache.FrameCache(video, CFG, BAND, THR)
            check(c4.get(8) is None, '损坏 JSON 由新实例读取时静默回退')

            with mock.patch.dict(os.environ, {'AUTOSUBTITLE_OCR_CACHE': '0'}):
                off = ocr_cache.FrameCache(video, CFG, BAND, THR)
                off.put(99, ROWS)
                check(off.get(99) is None and off.stats()['enabled'] is False,
                      '环境变量关闭后既不读也不写')
            check(ocr_cache.FrameCache(video, CFG, BAND, THR, enabled=False)
                  .get(7) is None, '显式 enabled=False 关闭缓存')

    # --- ONNX 线程配置 ---------------------------------------------------
    with mock.patch.dict(os.environ, {}, clear=True):
        with mock.patch.object(ocr_backend.os, 'cpu_count', return_value=32):
            check(ocr_backend.default_threads() == 16,
                  '32 核机器封顶 16 线程（实测甜点）')
        with mock.patch.object(ocr_backend.os, 'cpu_count', return_value=4):
            check(ocr_backend.default_threads() == 4, '小机器使用全部核心')
    with mock.patch.dict(os.environ, {'AUTOSUBTITLE_OCR_THREADS': '8'}):
        check(ocr_backend.default_threads() == 8, '线程数可用环境变量覆盖')
    with mock.patch.dict(os.environ, {'AUTOSUBTITLE_OCR_THREADS': 'abc'}):
        check(ocr_backend.default_threads() >= 1, '非法线程数回退到自动值')

    import rapidocr_onnxruntime.utils as u
    original = u.SessionOptions
    was_done = ocr_backend._threads_done
    try:
        with mock.patch.object(ocr_backend, '_threads_done', False):
            with mock.patch.dict(os.environ, {'AUTOSUBTITLE_OCR_THREADS': '6'}):
                ocr_backend._patch_session_threads()
                so = u.SessionOptions()
                check(so.intra_op_num_threads == 6,
                      'SessionOptions 被注入 intra_op_num_threads')
                check(so.inter_op_num_threads == 1,
                      'inter_op_num_threads 固定为 1')
    finally:
        u.SessionOptions = original
        ocr_backend._threads_done = was_done
    check(ocr_cache.CACHE_VERSION >= 2, '缓存格式带版本号，升级可整体失效')
