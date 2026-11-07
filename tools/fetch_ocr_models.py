# -*- coding: utf-8 -*-
"""下载 PP-OCRv5 ONNX 模型供 M2 横评（HuggingFace 直连不通，走 hf-mirror）。

    python tools/fetch_ocr_models.py --files det
    python tools/fetch_ocr_models.py --files det,rec,dict

模型存到 <源码>/models/ppocrv5/（已加入 .gitignore，不入库）。
来源：https://hf-mirror.com/monkt/paddleocr-onnx （Apache-2.0）
"""
import argparse
import os
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'models', 'ppocrv5')
BASE = 'https://hf-mirror.com/monkt/paddleocr-onnx/resolve/main/'
FILES = {
    'det': ('detection/v5/det.onnx', 'det_v5.onnx'),
    'rec': ('languages/chinese/rec.onnx', 'rec_cjk_v5.onnx'),
    'dict': ('languages/chinese/dict.txt', 'dict_cjk_v5.txt'),
}


def fetch(key):
    remote, local = FILES[key]
    url = BASE + remote
    dst = os.path.join(OUT, local)
    if os.path.isfile(dst) and os.path.getsize(dst) > 1024:
        print(f'  {key}: 已存在 {os.path.getsize(dst)/1048576:.1f} MB，跳过')
        return dst
    os.makedirs(OUT, exist_ok=True)
    print(f'  {key}: {url}')
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    started = time.time()
    with urllib.request.urlopen(req, timeout=60) as r, open(dst, 'wb') as f:
        total = int(r.headers.get('Content-Length') or 0)
        done, mark = 0, 0
        while True:
            chunk = r.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if done // (10 * 1048576) > mark:
                mark = done // (10 * 1048576)
                pct = f'{100*done/total:.0f}%' if total else '?'
                print(f'    {done/1048576:.0f} MB / {total/1048576:.0f} MB ({pct})',
                      flush=True)
    size = os.path.getsize(dst)
    print(f'  {key}: 完成 {size/1048576:.1f} MB，用时 {time.time()-started:.1f}s -> {dst}')
    if size < 1024:
        raise RuntimeError(f'{key} 下载内容异常（{size} 字节）')
    return dst


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--files', default='det',
                    help='逗号分隔：det / rec / dict')
    args = ap.parse_args()
    keys = [k.strip() for k in args.files.split(',') if k.strip()]
    bad = [k for k in keys if k not in FILES]
    if bad:
        ap.error(f'未知项 {bad}，可选 {list(FILES)}')
    print(f'输出目录: {OUT}')
    for k in keys:
        fetch(k)
    print('全部完成')


if __name__ == '__main__':
    sys.exit(main())
