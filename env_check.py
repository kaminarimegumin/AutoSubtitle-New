# -*- coding: utf-8 -*-
"""环境自检与打包路径解析（规格书 8.3 / 8.5，后端缺口之一）。

只读：不联网、不加载模型权重，启动时调用不会卡住界面。
"""
from __future__ import annotations

import json
import os
import shutil
import sys


def app_root() -> str:
    """exe 同级目录：models/ 与用户 .env 放这里。"""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def resource_root() -> str:
    """打包后的只读资源目录：PyInstaller onedir 的 _internal/。"""
    if getattr(sys, 'frozen', False):
        candidate = os.path.join(app_root(), '_internal')
        if os.path.isdir(candidate):
            return candidate
    return app_root()


def user_root() -> str:
    """可写配置目录（预设、日志、同意记录、可选 .env）。"""
    base = os.environ.get('APPDATA') or os.path.expanduser('~')
    path = os.path.join(base, 'AutoSubtitle')
    os.makedirs(path, exist_ok=True)
    return path


def _env_value(name: str) -> str:
    value = os.environ.get(name)
    if value:
        return value
    for path in (os.path.join(app_root(), '.env'),
                 os.path.join(user_root(), '.env')):
        if not os.path.isfile(path):
            continue
        try:
            with open(path, 'r', encoding='utf-8-sig') as handle:
                for line in handle:
                    line = line.strip()
                    if not line or line.startswith('#') or '=' not in line:
                        continue
                    key, raw = line.split('=', 1)
                    if key.strip() != name:
                        continue
                    raw = raw.strip()
                    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
                        raw = raw[1:-1]
                    return raw
        except OSError:
            pass
    return ''


def check_environment(root: str | None = None) -> dict:
    """返回五项状态：ocr / asr / ffmpeg / api_key / fonts。

    每项 {'ok': bool, 'detail': str, 'hint': str, 'optional': bool}
    """
    root = root or app_root()
    res = resource_root()
    out = {}

    rec = os.path.join(root, 'models', 'ppocrv5', 'rec_cjk_v5.onnx')
    dic = os.path.join(root, 'models', 'ppocrv5', 'dict_cjk_v5.txt')
    ocr_ok = os.path.isfile(rec) and os.path.isfile(dic)
    out['ocr'] = {
        'ok': ocr_ok,
        'detail': 'PP-OCRv5 CJK 模型就绪' if ocr_ok else 'OCR 模型缺失（约 165MB）',
        'hint': '' if ocr_ok else '点击下载模型；纯打轴不需要模型',
        'optional': True,
    }

    asr_bin = os.path.join(root, 'models', 'whispercpp', 'Release', 'whisper-cli.exe')
    asr_model = os.path.join(root, 'models', 'whispercpp', 'ggml-small.bin')
    asr_ok = os.path.isfile(asr_bin) and os.path.isfile(asr_model)
    out['asr'] = {
        'ok': asr_ok,
        'detail': 'whisper.cpp + ggml-small 就绪' if asr_ok else '声音校验模型缺失（约 475MB，可选）',
        'hint': '' if asr_ok else '只影响声音校验，不影响打轴与翻译',
        'optional': True,
    }

    ffmpeg = shutil.which('ffmpeg')
    out['ffmpeg'] = {
        'ok': bool(ffmpeg),
        'detail': ('ffmpeg: ' + os.path.basename(ffmpeg)) if ffmpeg else '未找到 ffmpeg，无法烧录预览',
        'hint': '' if ffmpeg else '安装 ffmpeg 并加入 PATH',
        'optional': False,
    }

    # 免费档是默认：零 Key 的谷歌翻译也属于「可用」，不能再拿有没有
    # DEEPSEEK_API_KEY 当翻译能力的唯一判据。决策口径统一用 resolve_provider。
    from translation_layer import (GENERIC_KEY_ENV, PROVIDER_ENV,
                                   resolve_provider)
    environ = dict(os.environ)
    for name in (PROVIDER_ENV, 'ZHIPU_API_KEY', 'DEEPSEEK_API_KEY',
                 GENERIC_KEY_ENV):
        value = _env_value(name)
        if value and not environ.get(name):
            environ[name] = value
    provider, note = resolve_provider(None, environ)
    keys = {
        'deepseek': _env_value('DEEPSEEK_API_KEY') or _env_value(GENERIC_KEY_ENV),
        'zhipu': _env_value('ZHIPU_API_KEY') or _env_value(GENERIC_KEY_ENV),
    }
    ok = provider == 'google' or bool(keys.get(provider))
    if provider == 'google':
        detail = '零 Key 谷歌翻译可用（机器直译，连贯性较弱）'
    elif ok:
        detail = ('智谱 GLM-4-Flash 免费 Key 已配置' if provider == 'zhipu'
                  else 'DeepSeek Key 已配置（付费档）')
    else:
        detail = f'已选 {provider} 但缺少对应 API Key，无法翻译'
    out['api_key'] = {
        'ok': ok,
        'detail': detail,
        'hint': '' if ok else '到「设置」填写；.env 里的值必须加双引号',
        'provider': provider,
        'note': note,
        'optional': True,
    }

    manifest = os.path.join(res, 'config', 'font_library.json')
    fonts_dir = os.path.join(res, 'fonts')
    missing_fonts = []
    try:
        with open(manifest, 'r', encoding='utf-8') as handle:
            entries = json.load(handle).get('fonts', [])
        missing_fonts = [e.get('file', '') for e in entries
                         if not os.path.isfile(os.path.join(fonts_dir, e.get('file', '')))]
        fonts_ok = bool(entries) and not missing_fonts
        detail = f'{len(entries)} 个白名单字体就绪' if fonts_ok else f'字体库不完整（缺 {len(missing_fonts)} 个）'
    except (OSError, ValueError, AttributeError):
        fonts_ok = False
        detail = '字体清单不可读，样式匹配不可用'
    out['fonts'] = {
        'ok': fonts_ok,
        'detail': detail,
        'hint': '' if fonts_ok else '缺少: ' + ', '.join(missing_fonts[:3]),
        'optional': True,
    }
    return out


def font_manifest() -> list[dict]:
    path = os.path.join(resource_root(), 'config', 'font_library.json')
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            return json.load(handle).get('fonts', [])
    except (OSError, ValueError):
        return []
