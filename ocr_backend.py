# -*- coding: utf-8 -*-
"""M2 选定 OCR 后端：轻量 v3 检测 + PP-OCRv5 CJK 识别。

M2-1 横评（同一批 20 帧，见 tests/real/m2_ocr_bench.py）结论：

    baseline_v3    覆盖率 0.526  假名占比 0.031  置信 0.60  （中文乱码）
    v3_lowthr      覆盖率 0.842  假名占比 0.028  置信 0.54
    v5det_v3rec    覆盖率 0.737  假名占比 0.069  置信 0.55  （84MB det，更慢更差）
    v3det_v5rec    覆盖率 1.000  假名占比 0.677  置信 0.74  ← 本模块采用
    v5det_v5rec    det 已判不值得，未采用

关键判断：瓶颈在**识别字典**（v3 是中文小字典），不在检测模型。
所以保留 2.3MB 的 v3 det 并调低阈值，只把 rec 换成 PP-OCRv5 CJK（80.6MB）。

依赖：
  - pip 包 rapidocr-onnxruntime==1.2.3 + onnxruntime（**不要装 opencv-python**）
  - 模型由 `python tools/fetch_ocr_models.py --files rec,dict` 下载到 models/ppocrv5/
    该目录已加入 .gitignore，换机器后需重新拉取。

已知接口缺陷（在 _load 里打补丁）：1.2.3 的 UpdateParameters 只给
`rec_model_path` 去前缀，`rec_keys_path` 会原样留在 config['Rec']，而
TextRecognizer 读的是 `config['Rec']['keys_path']`，导致换字典时报
"character_dict_path should not be None"。补丁只在本进程内生效，不改包文件。

用法：
    from ocr_backend import OCRBackend
    ocr = OCRBackend()
    for r in ocr.read(frame):
        print(r['text'], r['score'], r['box'])
"""
from __future__ import annotations

import os

import numpy as np

ROOT = os.path.dirname(os.path.abspath(__file__))
MODEL_DIR = os.path.join(ROOT, 'models', 'ppocrv5')
REC5 = os.path.join(MODEL_DIR, 'rec_cjk_v5.onnx')
DICT5 = os.path.join(MODEL_DIR, 'dict_cjk_v5.txt')

LOW_THRESHOLD = {'det_thresh': 0.2, 'det_box_thresh': 0.3, 'text_score': 0.3}
MIN_BOX_SIDE = 12

_patch_done = False
_threads_done = False


def default_threads() -> int:
    """实测（32 核 / onnxruntime 1.31.1 / 本片 1080×1920）：
    默认拉满 32 线程 3.50s/帧，16 线程 2.40s/帧，12 线程 3.35s，
    8 线程 2.83s，4 线程及以下明显更慢。小机器取全部核，大机器封顶 16。

    可用 AUTOSUBTITLE_OCR_THREADS 显式覆盖，便于同行按自己 CPU 调。
    """
    raw = os.environ.get('AUTOSUBTITLE_OCR_THREADS', '').strip()
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return max(1, min(16, os.cpu_count() or 4))


def _patch_session_threads():
    """onnxruntime 1.2.3 的 OrtInferSession 用无参 SessionOptions()，
    不暴露 intra/inter 线程配置，在 32 核机器上会拉满线程导致小 batch
    识别被同步开销拖慢。这里只在本进程内包装类工厂，不改包文件；
    线程数不影响推理数值（实测各档文本与置信度逐字一致）。
    """
    global _threads_done
    if _threads_done:
        return
    from rapidocr_onnxruntime import utils as u
    original = u.SessionOptions
    threads = default_threads()

    def patched():
        so = original()
        so.intra_op_num_threads = threads
        so.inter_op_num_threads = 1
        return so

    u.SessionOptions = patched
    _threads_done = True


def _patch_rapidocr_keys():
    """让 rec_keys_path 真正落到 config['Rec']['keys_path']。"""
    global _patch_done
    if _patch_done:
        return
    from rapidocr_onnxruntime import utils as u
    original = u.UpdateParameters.update_rec_params

    def patched(self, config, rec_dict):
        if 'rec_keys_path' in rec_dict:
            rec_dict = dict(rec_dict)
            rec_dict['keys_path'] = rec_dict.pop('rec_keys_path')
        return original(self, config, rec_dict)

    u.UpdateParameters.update_rec_params = patched
    _patch_done = True


class OCRBackend:
    """懒加载 OCR 引擎；模型缺失时给出可操作的提示而不是晦涩报错。"""

    def __init__(self, model_dir: str | None = None,
                 thresholds: dict | None = None):
        self.model_dir = model_dir or MODEL_DIR
        self.rec_path = os.path.join(self.model_dir, 'rec_cjk_v5.onnx')
        self.dict_path = os.path.join(self.model_dir, 'dict_cjk_v5.txt')
        self.thresholds = dict(thresholds or LOW_THRESHOLD)
        self._engine = None

    def available(self) -> bool:
        return os.path.isfile(self.rec_path) and os.path.isfile(self.dict_path)

    def _load(self):
        if self._engine is not None:
            return self._engine
        if not self.available():
            raise FileNotFoundError(
                'OCR 模型缺失。请先运行：\n'
                '  python tools/fetch_ocr_models.py --files rec,dict\n'
                f'期望路径：{self.rec_path} / {self.dict_path}')
        import rapidocr_onnxruntime as r
        from rapidocr_onnxruntime import RapidOCR

        pkg = os.path.dirname(r.__file__)
        v3det = os.path.join(pkg, 'models', 'ch_PP-OCRv3_det_infer.onnx')
        _patch_rapidocr_keys()
        _patch_session_threads()
        self._engine = RapidOCR(
            det_model_path=v3det,
            rec_model_path=self.rec_path,
            rec_keys_path=self.dict_path,
            **self.thresholds)
        return self._engine

    @staticmethod
    def _box(pts):
        a = np.asarray(pts, dtype=float).reshape(-1, 2)
        return (float(a[:, 0].min()), float(a[:, 1].min()),
                float(a[:, 0].max()), float(a[:, 1].max()))

    def read(self, frame) -> list[dict]:
        """返回 [{box:(x1,y1,x2,y2), cy, text, score}, ...]，按 y 排序。"""
        eng = self._load()
        result, _ = eng(frame)
        out = []
        for item in (result or []):
            try:
                box, text, score = item[0], str(item[1]), float(item[2])
            except (IndexError, TypeError, ValueError):
                continue
            x1, y1, x2, y2 = self._box(box)
            if y2 - y1 < MIN_BOX_SIDE or x2 - x1 < MIN_BOX_SIDE:
                continue
            out.append({'box': (x1, y1, x2, y2), 'cy': (y1 + y2) / 2,
                        'text': text, 'score': score})
        out.sort(key=lambda r: r['cy'])
        return out
