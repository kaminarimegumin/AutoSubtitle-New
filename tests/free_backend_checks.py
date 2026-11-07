# -*- coding: utf-8 -*-
"""第三十一轮：免费翻译后端（智谱 GLM / 谷歌零 Key）纯函数与模拟 HTTP 自测。

不联网、不读真实 .env、不发真实请求；所有网络访问都被 mock 替换。
"""
import hashlib
import json
import os
import tempfile
import urllib.parse
from unittest import mock

import translation_layer as tl


SAMPLE_ASS = (
    '[Script Info]\r\nTitle: free backend test\r\n\r\n'
    '[V4+ Styles]\r\n'
    'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, '
    'BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, '
    'BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\r\n'
    'Style: Default,Arial,60,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,'
    '0,0,0,0,100,100,0,0,1,2,0,2,30,30,30,1\r\n\r\n'
    '[Events]\r\n'
    'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r\n'
    'Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,こんにちは\r\n'
)


def _raises(exc_type, fn):
    try:
        fn()
    except exc_type:
        return True
    return False


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        if isinstance(self.payload, (dict, list)):
            return json.dumps(self.payload, ensure_ascii=False).encode('utf-8')
        return self.payload.encode('utf-8') if isinstance(self.payload, str) \
            else self.payload


def google_fake(captured, mapping=None, fail=False):
    """模拟 Google gtx 端点；按 q 参数返回译文。"""
    def fake(request, timeout):
        captured.append(request.full_url)
        if fail:
            raise tl.urllib.error.URLError('simulated network failure')
        query = urllib.parse.parse_qs(urllib.parse.urlparse(request.full_url).query)
        source = query['q'][0]
        translated = (mapping or {}).get(source, '译:' + source)
        return FakeResponse([[[translated, source, None, None, 10]], None, 'ja'])
    return fake


def chat_fake(captured, translations=None):
    """模拟 OpenAI 兼容 chat/completions；按请求体 items/paragraphs 回译文。"""
    def fake(request, timeout):
        captured.append({'url': request.full_url,
                         'body': json.loads(request.data.decode('utf-8')),
                         'auth': request.get_header('Authorization')})
        payload = json.loads(captured[-1]['body']['messages'][1]['content'])
        if 'paragraphs' in payload:
            entries = [item for chunk in payload['paragraphs']
                       for item in chunk['items']]
            result = [{'id': item['id'], 'zh': '译:' + item['ja']}
                      for item in entries]
        else:
            result = ['译:' + text for text in payload['items']]
        if translations:
            result = translations(result)
        content = json.dumps({'translations': result}, ensure_ascii=False)
        return FakeResponse({'choices': [{'message': {'content': content}}]})
    return fake


def run(check):
    print('[31] 免费翻译后端（智谱 / 谷歌零 Key / provider 工厂）')

    # ---- 预设与选择 ----------------------------------------------------
    check(tl.PROVIDER_PRESETS['zhipu']['free'] and
          not tl.PROVIDER_PRESETS['deepseek']['free'],
          '预设标明智谱免费、DeepSeek 付费')
    check(tl.PROVIDER_PRESETS['zhipu']['model'] == 'glm-4-flash' and
          tl.PROVIDER_PRESETS['zhipu']['api_base'].endswith('/api/paas/v4'),
          '智谱预设使用官方 OpenAI 兼容端点与免费模型')
    check(not tl.PROVIDER_PRESETS['zhipu']['json_format'] and
          not tl.PROVIDER_PRESETS['zhipu']['reasoning'],
          '智谱预设关闭 OpenAI 专有参数（避免 HTTP 400）')
    check(tl.PROVIDER_PRESETS['deepseek']['json_format'] and
          tl.PROVIDER_PRESETS['deepseek']['reasoning'],
          'DeepSeek 预设仍开启原有能力，行为不变')

    empty = {}
    check(tl.resolve_provider(None, empty)[0] == 'google' and
          tl.resolve_provider('auto', empty)[0] == 'google',
          'auto 在无任何 Key 时降级到零 Key 谷歌档')
    check(tl.resolve_provider(None, {'DEEPSEEK_API_KEY': 'sk-paid'})[0] == 'google',
          '仅有付费 DeepSeek Key 时 auto 也不产生费用')
    check(tl.resolve_provider(None, {'ZHIPU_API_KEY': 'free-key'})[0] == 'zhipu',
          'auto 检测到智谱免费 Key 时启用 GLM-4-Flash')
    check(tl.resolve_provider(None, {tl.GENERIC_KEY_ENV: 'generic'})[0] == 'zhipu',
          '通用别名 AUTOSUBTITLE_API_KEY 同样启用免费 LLM')
    for name in ('deepseek', 'zhipu', 'google'):
        check(tl.resolve_provider(name, empty)[0] == name,
              f'显式指定 {name} 不被 auto 逻辑覆盖')
    check(_raises(ValueError, lambda: tl.resolve_provider('unknown', empty)),
          '未知 provider 明确报错，不静默回退')
    check(tl.resolve_provider(None, {tl.PROVIDER_ENV: 'zhipu'})[0] == 'zhipu',
          '环境变量 TRANSLATION_PROVIDER 可全局指定服务')

    check(tl.api_key_for('deepseek', {'DEEPSEEK_API_KEY': 'a'}) == 'a' and
          tl.api_key_for('zhipu', {'ZHIPU_API_KEY': 'b'}) == 'b' and
          tl.api_key_for('zhipu', {tl.GENERIC_KEY_ENV: 'c'}) == 'c' and
          tl.api_key_for('deepseek', {}) == '',
          'Key 按服务隔离读取且通用别名生效')
    check(tl.api_key_for('zhipu', {'DEEPSEEK_API_KEY': 'paid'}) == '',
          '付费 Key 不会被误用成智谱 Key')

    # ---- 工厂 ----------------------------------------------------------
    backend, info = tl.build_backend('auto', environ={})
    check(isinstance(backend, tl.GoogleTranslateBackend) and
          info['provider'] == 'google' and
          info['quality_tier'] == tl.LITERAL_TIER,
          'auto 无 Key 构造零 Key 谷歌后端')
    check(backend.report_metadata['provider'] == 'Google Translate' and
          backend.report_metadata['quality_tier'] == tl.LITERAL_TIER and
          backend.report_metadata['data_flow'] == 'third_party_api',
          '谷歌档报告记录零 Key 机器直译质量级别')
    zb, zi = tl.build_backend('zhipu', environ={'ZHIPU_API_KEY': 'free'})
    check(isinstance(zb, tl.DeepSeekBackend) and zi['provider'] == 'zhipu' and
          zb.base_url == tl.PROVIDER_PRESETS['zhipu']['api_base'] and
          zb.model == 'glm-4-flash' and zb.key_env == 'ZHIPU_API_KEY',
          '智谱档复用同一 HTTP 层，只换预设')
    check(not zb.supports_json_format and not zb.supports_reasoning,
          '智谱档能力开关正确关闭')
    polluted = {'DEEPSEEK_BASE_URL': 'https://wrong.example',
                'DEEPSEEK_MODEL': 'wrong-model',
                'DEEPSEEK_EFFORT': 'max', 'ZHIPU_API_KEY': 'free'}
    polluted_backend, _ = tl.build_backend('zhipu', environ=polluted)
    check(polluted_backend.base_url == tl.PROVIDER_PRESETS['zhipu']['api_base'] and
          polluted_backend.model == 'glm-4-flash',
          'DeepSeek 专属环境变量不污染免费档')
    db, _ = tl.build_backend('deepseek', environ={})
    check(db.base_url == tl.DEFAULT_API_BASE and db.model == tl.DEFAULT_MODEL and
          db.supports_json_format and db.supports_reasoning,
          '显式 DeepSeek 档与改造前默认行为一致')
    check(len({backend.report_metadata['backend'],
               zb.report_metadata['backend'],
               db.report_metadata['backend']}) == 3,
          '三个服务的 backend 元数据互不相同，缓存不会串档')

    # ---- 请求体能力开关（模拟 HTTP）------------------------------------
    captured = []
    with mock.patch.dict(os.environ, {'ZHIPU_API_KEY': 'free-unit'}, clear=True):
        with mock.patch.object(tl.urllib.request, 'urlopen', chat_fake(captured)):
            zb.translate_batch(['こんにちは'])
    body = captured[-1]['body']
    check(captured[-1]['url'].endswith('/api/paas/v4/chat/completions') and
          captured[-1]['auth'] == 'Bearer free-unit',
          '智谱档请求官方端点且用智谱 Key 鉴权')
    check('response_format' not in body and 'reasoning_effort' not in body and
          'thinking' not in body and body['model'] == 'glm-4-flash',
          '免费 LLM 不发送任何 OpenAI 专有参数')
    ds_captured = []
    with mock.patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'paid-unit'}, clear=True):
        with mock.patch.object(tl.urllib.request, 'urlopen', chat_fake(ds_captured)):
            db.translate_batch(['こんにちは'])
    check(ds_captured[-1]['body']['response_format'] == {'type': 'json_object'},
          'DeepSeek 档仍发送结构化 JSON 参数（零退化）')

    # ---- JSON 外壳兼容（免费模型可能夹带解释）----------------------------
    check(tl._loads_json('```json\n{"a":1}\n```') == {'a': 1},
          '兼容代码围栏包裹的 JSON')
    check(tl._loads_json('以下是译文：\n{"translations":["你好"]}\n请复核') ==
          {'translations': ['你好']},
          '兼容免费模型在 JSON 前后夹带解释文字')
    check(_raises(json.JSONDecodeError, lambda: tl._loads_json('完全没有 JSON')),
          '无 JSON 时仍明确失败，不猜测译文')

    # ---- 整句按比例回切 -------------------------------------------------
    whole = '差不多该被说结束了吧'
    parts = tl.split_group_translation(whole, ['そろそろ', '終われって'])
    check(parts is not None and len(parts) == 2 and
          ''.join(parts) == whole and all(parts) and parts[0] != parts[1],
          '整句中文按原文长度比例切成两段，不丢字不重复整句')
    three = tl.split_group_translation('我想和他交换这个', ['私は', '彼と', '交換したい'])
    check(three is not None and len(three) == 3 and
          ''.join(three) == '我想和他交换这个' and len(set(three)) == 3,
          '三段切分每段非空且互不相同')
    check(tl.split_group_translation('你好', ['x']) == ['你好'],
          '单段直接返回整句')
    check(tl.split_group_translation('短', ['ああ', 'いい', 'うう']) is None and
          tl.split_group_translation('', ['あ', 'い']) is None,
          '中文短于段数或为空时返回 None，交由调用方回退')
    check(''.join(tl.split_group_translation('第一句，第二句，第三句',
                                            ['ああ', 'いい']) or []) ==
          '第一句，第二句，第三句',
          '标点优先切分仍不丢字')

    # ---- 谷歌零 Key 后端 ------------------------------------------------
    urls = []
    g = tl.GoogleTranslateBackend(base_url='https://unit.example')
    with mock.patch.object(tl.urllib.request, 'urlopen', google_fake(urls)):
        out = g.translate_batch(['こんにちは', 'ありがとう'])
    check(out == ['译:こんにちは', '译:ありがとう'],
          '谷歌档批量翻译逐条对应且顺序不变')
    parsed = urllib.parse.parse_qs(urllib.parse.urlparse(urls[0]).query)
    check(parsed['client'] == ['gtx'] and parsed['sl'] == ['ja'] and
          parsed['tl'] == ['zh-CN'] and 'sk-' not in urls[0] and
          'key' not in parsed,
          '谷歌档请求无鉴权、无 Key，语言方向固定日译中')
    chunks = [{
        'paragraph': 0, 'before': [], 'after': [],
        'items': [
            {'id': 'L1', 'ja': 'そろそろ', 'group_ja': 'そろそろ終われって',
             'group_size': 2, 'group_index': 0},
            {'id': 'L2', 'ja': '終われって', 'group_ja': 'そろそろ終われって',
             'group_size': 2, 'group_index': 1},
            {'id': 'L3', 'ja': 'ありがとう'},
        ],
    }]
    group_urls = []
    mapping = {'そろそろ終われって': '差不多该被说结束了吧'}
    with mock.patch.object(tl.urllib.request, 'urlopen',
                           google_fake(group_urls, mapping)):
        result = g.translate_context_batch(chunks)
    check(set(result) == {'L1', 'L2', 'L3'} and
          result['L1'] + result['L2'] == '差不多该被说结束了吧' and
          result['L3'] == '译:ありがとう',
          '谷歌档也按整句理解后按 id 回切，独立条目单独翻译')
    check(any('そろそろ終われって' in urllib.parse.unquote(u) for u in group_urls),
          '同一整句只发一次请求，不逐段孤立直译')
    failed = []
    with mock.patch.object(tl.urllib.request, 'urlopen',
                           google_fake(failed, fail=True)):
        check(_raises(RuntimeError, lambda: g.translate_batch(['こんにちは'])),
              '公共端点网络失败明确报错，不静默返回空译文')
    check(tl.split_group_translation('', ['そろそろ', '終われって']) is None,
          '整句译文为空时切分返回 None，触发逐段回退')
    short_group_urls = []
    with mock.patch.object(tl.urllib.request, 'urlopen',
                           google_fake(short_group_urls, {'そろそろ終われって': '短'})):
        fallback = g.translate_context_batch(chunks)
    check(set(fallback) == {'L1', 'L2', 'L3'} and
          all(fallback.values()) and fallback['L1'] != fallback['L2'],
          '整句切不开时逐段回退，绝不把同一整句复制到每条短字幕')

    # ---- 端到端：报告元数据 / 时间轴 / 缓存隔离 -------------------------
    translated_urls = []
    with mock.patch.object(tl.urllib.request, 'urlopen',
                           google_fake(translated_urls)):
        out_ass, report = tl.MasterTranslator(g, glossary={}).apply(SAMPLE_ASS)
    check(report['provider'] == 'Google Translate' and
          report['quality_tier'] == tl.LITERAL_TIER and
          report['data_flow'] == 'third_party_api',
          '端到端报告记录免费零 Key 档与质量级别')
    check('0:00:01.00,0:00:02.00,Default' in out_ass and
          out_ass.splitlines()[0] == '[Script Info]' and
          '译:こんにちは' in out_ass,
          '免费档只改第 10 列，时间轴与前九列逐字不变')

    with tempfile.TemporaryDirectory() as td:
        source = os.path.join(td, 'in.master.ass')
        with open(source, 'wb') as handle:
            handle.write(SAMPLE_ASS.encode('utf-8'))
        cache_urls = []
        with mock.patch.object(tl.urllib.request, 'urlopen',
                               google_fake(cache_urls)):
            layer = tl.MasterTranslator(g, glossary={})
            layer.run(source)
            draft = os.path.join(td, 'in.zh-CN.draft.master.ass')
            first_bytes = open(draft, 'rb').read()
        count_after_first = len(cache_urls)
        with mock.patch.object(tl.urllib.request, 'urlopen',
                               google_fake(cache_urls)):
            layer.run(source)
        check(len(cache_urls) == count_after_first,
              '同配置完整产物复用，不重复请求免费端点')
        switched = []
        distinct = lambda rows: [
            {'id': row['id'], 'zh': '智谱:' + row['zh'][2:]} for row in rows]
        with mock.patch.dict(os.environ, {'ZHIPU_API_KEY': 'free-unit'}, clear=True):
            with mock.patch.object(tl.urllib.request, 'urlopen',
                                   chat_fake(switched, distinct)):
                tl.MasterTranslator(zb, glossary={}).run(source)
        check(len(switched) > 0,
              '切换到智谱免费档后缓存正确失效并重翻，不拿旧档译文冒充')
        check(hashlib.sha256(first_bytes).hexdigest() !=
              hashlib.sha256(open(os.path.join(td, 'in.zh-CN.draft.master.ass'),
                                  'rb').read()).hexdigest(),
              '换服务后产物确实变化，缓存键区分 provider')
