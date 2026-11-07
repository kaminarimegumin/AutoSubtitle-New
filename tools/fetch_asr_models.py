# -*- coding: utf-8 -*-
"""下载 M3 可选 whisper.cpp 后端与多语言模型（均 MIT，默认不入库）。

    python tools/fetch_asr_models.py --files binary,model
    python tools/fetch_asr_models.py --files model --model base

二进制：https://github.com/ggml-org/whisper.cpp/releases （MIT）
模型：https://hf-mirror.com/ggerganov/whisper.cpp （OpenAI Whisper，MIT）
"""
import argparse
import os
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'models', 'whispercpp')
BINARY_URL = ('https://github.com/ggml-org/whisper.cpp/releases/download/'
              'b5454/whisper-bin-x64.zip')


def download(url, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + '.part'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=120) as response, open(tmp, 'wb') as f:
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
    if os.path.getsize(tmp) < 1024:
        raise RuntimeError(f'下载内容异常：{url}')
    os.replace(tmp, dst)
    print(f'  {os.path.getsize(dst) / 1048576:.1f} MB -> {dst}')


def fetch_binary():
    exe = os.path.join(OUT, 'Release', 'whisper-cli.exe')
    if os.path.isfile(exe):
        print(f'  binary: 已存在 -> {exe}')
        return
    archive = os.path.join(OUT, 'whisper-bin-x64.zip')
    if not os.path.isfile(archive):
        download(BINARY_URL, archive)
    with zipfile.ZipFile(archive) as zf:
        zf.extractall(OUT)
    if not os.path.isfile(exe):
        raise RuntimeError('发布包里没有 Release/whisper-cli.exe')


def fetch_model(name):
    dst = os.path.join(OUT, f'ggml-{name}.bin')
    if os.path.isfile(dst) and os.path.getsize(dst) > 1048576:
        print(f'  model: 已存在 {os.path.getsize(dst) / 1048576:.1f} MB，跳过')
        return
    if name.endswith('.en'):
        raise ValueError('M3 日语校验必须使用不带 .en 的多语言模型')
    url = f'https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/ggml-{name}.bin'
    download(url, dst)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--files', default='binary,model', help='逗号分隔：binary / model')
    ap.add_argument('--model', default='small', help='多语言 Whisper 型号，默认 small')
    args = ap.parse_args()
    keys = [x.strip() for x in args.files.split(',') if x.strip()]
    if any(x not in {'binary', 'model'} for x in keys):
        ap.error('未知项；可选 binary / model')
    print(f'输出目录: {OUT}')
    for key in keys:
        fetch_binary() if key == 'binary' else fetch_model(args.model)
    print('全部完成')


if __name__ == '__main__':
    main()
