# -*- coding: utf-8 -*-
"""M4/M5 纯函数与实例级自测；不加载真实模型、不读真实视频。"""
import hashlib
import io
import json
import os
import tempfile
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
import style_match
import translation_layer

from engine import embed_outline
from style_match import (StyleMatcher, apply_style_updates, bbox_center,
                         bbox_to_font_size, contour_similarity,
                         load_font_manifest, parse_ass_styles)
from translation_layer import (DeepSeekBackend, MasterTranslator, default_output_paths,
                               should_translate, split_glossary,
                               split_leading_overrides, translate_master,
                               wrap_chinese)

SAMPLE_ASS = (
    '[Script Info]\r\nTitle: test\r\n\r\n'
    '[V4+ Styles]\r\n'
    'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, '
    'BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, '
    'BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\r\n'
    'Style: 原文同色#正文#1,Resource Han Rounded CN,62,&H00FFFFFF,&H00FFFFFF,'
    '&H00202020,&H00000000,-1,0,0,0,100,100,2,0,1,4,0,2,30,30,565,1\r\n'
    'Style: 白边框#正文#2,Resource Han Rounded CN,62,&H00FFFFFF,&H00FFFFFF,'
    '&H00FFFFFF,&H00000000,-1,0,0,0,100,100,2,0,1,11,0,2,30,30,565,1\r\n\r\n'
    '[Events]\r\n'
    'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r\n'
    'Dialogue: 0,0:00:01.00,0:00:02.00,原文同色#正文#1,#01,0,0,0,,'
    '{\\an5\\pos(540,1265)}{\\c&H112233&}こんにちは,元気?\r\n'
    'Dialogue: 0,0:00:02.00,0:00:03.00,原文同色#正文#1,[独立标题],0,0,0,,'
    '{\\c&H112233&}紙を最後に\r\n'
    'Dialogue: 0,0:00:03.00,0:00:04.00,原文同色#正文#1,#03,0,0,0,,示范性字幕3\r\n'
)


class FakeBackend:
    def translate_batch(self, texts):
        return ['译:' + text for text in texts]


def _raises(exc_type, fn):
    try:
        fn()
    except exc_type:
        return True
    return False


def run(check):
    print('[17] M4 API 翻译母版后处理（假后端 / 模拟 HTTP / 实例级）')
    prefix, body = split_leading_overrides(r'{\an5\pos(1,2)}{\c&H112233&}本文')
    check(prefix == r'{\an5\pos(1,2)}{\c&H112233&}' and body == '本文',
          'M4 完整保留多个前导 ASS 覆盖码')
    check(not should_translate('[独立标题]', '紙を最後に') and
          should_translate('[独立标题]', '紙を最後に', True) and
          not should_translate('', '示范性字幕3'),
          'M4 默认跳过独立事件与占位文本')
    check(split_glossary('不知火 蛍です', {'不知火 蛍': '不知火萤'}) ==
          [('不知火 蛍', '不知火萤'), ('です', None)],
          'M4 术语表切分保留定译')
    check(wrap_chinese('短句', 24) == ('短句', False), 'M4 短译文不折行')
    wrapped, did_wrap = wrap_chinese('这是一句很长的话，而且后半句也一样长', 8)
    check(did_wrap and r'\N' in wrapped and wrapped.replace(r'\N', '') ==
          '这是一句很长的话，而且后半句也一样长', 'M4 行长约束只插换行不丢字')

    output, report = translate_master(SAMPLE_ASS, FakeBackend().translate_batch)
    check(report['translated'] == 1 and report['skipped'] == 2 and
          report['draft_requires_human_review'], 'M4 只翻译主事件并强制人工复核标记')
    check(r'{\an5\pos(540,1265)}{\c&H112233&}译:こんにちは,元気?' in output,
          'M4 文本含逗号时仍只改第 10 列')
    check('0:00:01.00,0:00:02.00,原文同色#正文#1,#01' in output,
          'M4 时间轴/样式/Name 不变')
    check(r'{\c&H112233&}紙を最後に' in output and '示范性字幕3' in output,
          'M4 跳过行正文逐字不变')
    check(output.splitlines()[0] == '[Script Info]' and '\r\n' in output,
          'M4 非 Dialogue 与原换行口径保留')
    check(embed_outline(output).count('Dialogue:') == 6 and
          embed_outline(embed_outline(output)) == embed_outline(output),
          'M4 草稿后嵌入层数与幂等保持')
    check(_raises(ValueError, lambda: translate_master(
        SAMPLE_ASS, lambda texts: [])), 'M4 后端数量不符会整体失败')
    check(_raises(ValueError, lambda: translate_master(
        SAMPLE_ASS, lambda texts: ['' for _ in texts])), 'M4 空译文不写半成品')
    bad_inline = SAMPLE_ASS.replace('こんにちは,元気?', r'こん{\b1}にちは')
    check(_raises(ValueError, lambda: translate_master(
        bad_inline, FakeBackend().translate_batch)), 'M4 拒绝可能损坏样式的正文内覆盖码')
    ass_path, json_path = default_output_paths('dir/foo.master.ass')
    check(ass_path.endswith('foo.zh-CN.draft.master.ass') and
          json_path.endswith('foo.zh-CN.draft.json'), 'M4 默认输出不覆盖输入')

    with tempfile.TemporaryDirectory() as td:
        source = os.path.join(td, 'in.master.ass')
        with open(source, 'wb') as f:
            f.write(SAMPLE_ASS.encode('utf-8'))
        layer = MasterTranslator(FakeBackend(), glossary={})
        out, sidecar, run_report = layer.run(source)
        first = open(out, 'rb').read()
        check(os.path.isfile(out) and os.path.isfile(sidecar) and
              open(source, 'rb').read() == SAMPLE_ASS.encode('utf-8'),
              'M4 实例 run 写出独立文件且输入字节不变')
        check(run_report['source_sha256'] == hashlib.sha256(SAMPLE_ASS.encode()).hexdigest() and
              run_report['output_sha256'] == hashlib.sha256(first).hexdigest(),
              'M4 报告含可核对的输入/输出 SHA256')
        layer.backend.translate_batch = mock.Mock(
            side_effect=AssertionError('有效缓存不应再次调用翻译后端'))
        layer.run(source)
        check(open(out, 'rb').read() == first and
              not layer.backend.translate_batch.called,
              'M4 同输入同配置复用完整产物且不再次调用 API')
        check(_raises(ValueError, lambda: layer.run(source, source)),
              'M4 实例入口拒绝覆盖输入')
        check(_raises(ValueError, lambda: layer.run(source, out, out)),
              'M4 拒绝把母版和报告写到同一路径')
    lazy = DeepSeekBackend(api_key='unit-secret')
    check(lazy.model and lazy.base_url == 'https://api.deepseek.com' and
          lazy.translate_batch([]) == [], 'M4 API 后端构造与空批次不发请求')

    class FakeResponse:
        def __init__(self, translations):
            self.translations = translations

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            content = json.dumps({'translations': self.translations}, ensure_ascii=False)
            return json.dumps({'choices': [{'message': {'content': content}}]},
                              ensure_ascii=False).encode('utf-8')

    captured = {}

    def fake_urlopen(request, timeout):
        captured['url'] = request.full_url
        captured['timeout'] = timeout
        captured['body'] = json.loads(request.data.decode('utf-8'))
        captured['auth'] = request.get_header('Authorization')
        payload = json.loads(captured['body']['messages'][1]['content'])
        if 'items' in payload:
            # 旧版逐句批量接口
            items = payload['items']
            translations = (['你好', '谢谢'] if items == ['こんにちは', 'ありがとう']
                            else ['译:' + text for text in items])
        else:
            # 上下文接口：paragraphs[].items[] 带 id，按 id 返回
            entries = [item for chunk in payload['paragraphs']
                       for item in chunk['items']]
            translations = [{'id': item['id'], 'zh': '译:' + item['ja']}
                            for item in entries]
        return FakeResponse(translations)

    with mock.patch.object(translation_layer.urllib.request, 'urlopen', fake_urlopen):
        translated = lazy.translate_batch(['こんにちは', 'ありがとう'])
    check(translated == ['你好', '谢谢'] and
          captured['url'] == 'https://api.deepseek.com/chat/completions' and
          captured['body']['model'] == translation_layer.DEFAULT_MODEL,
          'M4 DeepSeek 实例请求标准端点并按原顺序解析 JSON')
    check(captured['body']['response_format'] == {'type': 'json_object'} and
          json.loads(captured['body']['messages'][1]['content']) ==
          {'items': ['こんにちは', 'ありがとう']},
          'M4 API 批量请求使用结构化 JSON 且只提交台词数组')
    check(captured['auth'] == 'Bearer unit-secret' and captured['timeout'] == 120,
          'M4 API 密钥只进入请求头且超时生效')
    # 第二十四轮：思考档位可调（none 关思考；low/high/max 设强度）
    check('reasoning_effort' not in captured['body'] and
          'thinking' not in captured['body'],
          'M4 未指定档位时不发思考参数（服务端默认 high，与旧行为一致）')
    for level in ('low', 'high', 'max'):
        with mock.patch.object(translation_layer.urllib.request, 'urlopen',
                               fake_urlopen):
            DeepSeekBackend(api_key='unit-secret',
                            effort=level).translate_batch(['こんにちは'])
        check(captured['body']['reasoning_effort'] == level and
              captured['body']['thinking'] == {'type': 'enabled'},
              f'M4 档位 {level} 写入 reasoning_effort 并显式开启思考')
    with mock.patch.object(translation_layer.urllib.request, 'urlopen',
                           fake_urlopen):
        DeepSeekBackend(api_key='unit-secret',
                        effort='none').translate_batch(['こんにちは'])
    check('reasoning_effort' not in captured['body'] and
          captured['body']['thinking'] == {'type': 'disabled'},
          'M4 档位 none 只关思考，不发自相矛盾的 reasoning_effort')
    check(_raises(ValueError, lambda: DeepSeekBackend(effort='medium')),
          'M4 拒绝未支持的档位名，不静默接受')
    check(DeepSeekBackend(api_key='k', effort='low').report_metadata.get(
              'reasoning_effort') == 'low' and
          'reasoning_effort' not in DeepSeekBackend(api_key='k').report_metadata,
          'M4 仅显式指定时才把档位写进报告元数据（旧缓存不因此失效）')
    check(_raises(ValueError, lambda: DeepSeekBackend._parse_translations(
        '{"translations":["只有一句"]}', 2)), 'M4 API 返回数量不符会整体失败')
    with mock.patch.dict(os.environ, {}, clear=True):
        missing_key = DeepSeekBackend()
        check(_raises(RuntimeError, lambda: missing_key.translate_batch(['こんにちは'])),
              'M4 缺少 API Key 时明确失败且不写产物')

    with mock.patch.object(translation_layer.urllib.request, 'urlopen', fake_urlopen):
        api_output, api_report = MasterTranslator(lazy, glossary={}).apply(SAMPLE_ASS)
    check(api_report['data_flow'] == 'third_party_api' and
          api_report['model'] == translation_layer.DEFAULT_MODEL and '译:こんにちは' in api_output,
          'M4 API 实例接入母版后处理并记录第三方数据流向')
    check('unit-secret' not in json.dumps(api_report, ensure_ascii=False) and
          'unit-secret' not in api_output, 'M4 报告与 ASS 不泄露 API Key')

    auth_error = translation_layer.urllib.error.HTTPError(
        'https://api.deepseek.com/chat/completions', 401, 'Unauthorized', None,
        io.BytesIO(b'{"error":{"message":"api key: unit-secret is invalid"}}'))
    try:
        with mock.patch.object(translation_layer.urllib.request, 'urlopen',
                               side_effect=auth_error):
            lazy.translate_batch(['こんにちは'])
        raise AssertionError('M4 401 测试应抛出 RuntimeError')
    except RuntimeError as exc:
        message = str(exc)
        check('401' in message and 'API Key' in message and
              'unit-secret' not in message and 'invalid' not in message,
              'M4 认证错误提示可操作且不泄露上游密钥信息')

    print('[18] M5 授权字体样式匹配（假评分器 / 实例级）')
    check(bbox_center([10, 20, 110, 113]) == [60, 66.5] and
          bbox_to_font_size([10, 20, 110, 113], 1.5) == 62,
          'M5 bbox 中心与字号按高度/1.5 反推')
    check(_raises(ValueError, lambda: bbox_center([1, 2, 1, 9])) and
          _raises(ValueError, lambda: bbox_to_font_size([1, 2, 3, 9], 0)),
          'M5 非法 bbox/比例被拒绝')
    styles = parse_ass_styles(SAMPLE_ASS)
    check(styles['原文同色#正文#1'].font_size == 62 and
          styles['白边框#正文#2'].font_name == 'Resource Han Rounded CN',
          'M5 按 Format 解析真实两层样式')
    styled = apply_style_updates(SAMPLE_ASS, 'Test Font', 60)
    check(styled.count('Test Font') == 2 and ',60,' in styled and
          ',4,0,2,' in styled and ',11,0,2,' in styled,
          'M5 成对改字体/字号且描边字段不变')
    check([line for line in styled.splitlines() if line.startswith('Dialogue:')] ==
          [line for line in SAMPLE_ASS.splitlines() if line.startswith('Dialogue:')],
          'M5 应用样式时事件/pos/颜色逐字不变')
    check(embed_outline(embed_outline(styled)) == embed_outline(styled),
          'M5 样式副本后嵌入仍幂等')

    mask = np.zeros((48, 96), np.uint8)
    cv2.putText(mask, 'A', (20, 38), cv2.FONT_HERSHEY_SIMPLEX, 1.0, 255, 2)
    crop = cv2.cvtColor(mask, cv2.COLOR_GRAY2BGR)
    identical = contour_similarity(crop, mask)
    check(identical['score'] == 1.0, 'M5 相同轮廓得分归一为 1')

    with tempfile.TemporaryDirectory() as td:
        unknown = os.path.join(td, 'unknown.json')
        with open(unknown, 'w', encoding='utf-8') as f:
            json.dump({'fonts': [{'file': 'CangErYuYangTiW02-2.ttf'}]}, f)
        check(_raises(ValueError, lambda: load_font_manifest(td, unknown)),
              'M5 授权未确认字体被白名单拒绝')
        bad_license = os.path.join(td, 'bad-license.json')
        entry = {'file': 'SourceHanSansCN.otf', 'font_name': 'x',
                 'license': 'unknown', 'license_url': 'https://example.com',
                 'official_source': 'https://example.com'}
        with open(bad_license, 'w', encoding='utf-8') as f:
            json.dump({'fonts': [entry]}, f)
        check(_raises(ValueError, lambda: load_font_manifest(td, bad_license)),
              'M5 非 OFL-1.1 候选被明确拒绝')
        # FreeTypeFont 没有上下文管理器；假字体也刻意不提供 __enter__。
        dummy_font = os.path.join(td, 'SourceHanSansCN.otf')
        Path(dummy_font).write_bytes(b'fake')
        valid = os.path.join(td, 'valid.json')
        entry['license'] = 'OFL-1.1'
        with open(valid, 'w', encoding='utf-8') as f:
            json.dump({'fonts': [entry]}, f)
        original_truetype = style_match.ImageFont.truetype
        class FontWithoutContext:
            def getname(self):
                return ('Source Han Sans CN', 'Bold')
        try:
            style_match.ImageFont.truetype = lambda *_args: FontWithoutContext()
            loaded = load_font_manifest(td, valid)
        finally:
            style_match.ImageFont.truetype = original_truetype
        check(len(loaded) == 1 and loaded[0]['font_name'] == 'x',
              'M5 字体加载兼容无上下文管理器的 Pillow FreeTypeFont')

    matcher = StyleMatcher.__new__(StyleMatcher)
    matcher.height_ratio = 1.5
    matcher.fonts = [
        {'file': 'a.ttf', 'font_name': 'Fake Round', 'license': 'OFL-1.1',
         'license_url': 'https://example.com/a', 'official_source': 'https://example.com',
         'path': Path('a.ttf')},
        {'file': 'b.ttf', 'font_name': 'Fake Serif', 'license': 'OFL-1.1',
         'license_url': 'https://example.com/b', 'official_source': 'https://example.com',
         'path': Path('b.ttf')},
    ]
    matcher.scorer = lambda text, crop, path, size: 0.9 if path.name == 'a.ttf' else 0.4
    matcher._read_crops = lambda pairs, video: (
        [np.zeros((93, 200, 3), np.uint8) for _ in pairs], [])
    boxes = [
        {'n': 1, 'frame': 10, 'boxes': [{'box': [10, 20, 110, 113], 'cy': 66}]},
        {'n': 3, 'frame': 20, 'boxes': [{'box': [20, 30, 160, 123], 'cy': 76}]},
    ]
    matched = matcher.match(SAMPLE_ASS, boxes, video_path='fake.mp4')
    check(len(matched['segments']) == 2 and
          matched['overall']['winner']['font_name'] == 'Fake Round' and
          matched['overall']['median_proposed_font_size'] == 62,
          'M5 实例 match 跑通主事件配对/汇总/最佳字体')
    check(matched['segments'][0]['pos'] == [60, 66.5] and
          matched['inner_outline']['source'] == 'inherited' and
          not matched['inner_outline']['image_inferred'],
          'M5 报告记录位置且描边明确为继承而非反推')
    applied = matcher.apply(SAMPLE_ASS, matched)
    check('Fake Round' in applied and ',62,' in applied,
          'M5 实例 apply 应用总体最佳字体与中位字号')
    empty_report = {'overall': {'winner': None, 'median_proposed_font_size': None}}
    check(_raises(ValueError, lambda: matcher.apply(SAMPLE_ASS, empty_report)),
          'M5 无有效候选时拒绝静默写样式')
