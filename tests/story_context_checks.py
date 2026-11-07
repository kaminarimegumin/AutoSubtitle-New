# -*- coding: utf-8 -*-
"""第三十四轮：全片上下文（整片台本 / 片级梗概）专项自测。

不加载真实模型、不读真实视频、不调用真实 API、不依赖桌面产物路径。
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import subtitle_context as sc
import translation_layer as tl

# 一条「稻草一路往上换」的递进链 + 不翻译的标题/标签，模拟用户指出的
# 「只看前后两条必然猜错谁拿什么换了什么」。
STORY_ASS = (
    '[Script Info]\r\nTitle: story test\r\n\r\n'
    '[V4+ Styles]\r\nFormat: Name, Fontname, Fontsize\r\n'
    'Style: S,Arial,60\r\n\r\n'
    '[Events]\r\n'
    'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r\n'
    'Dialogue: 0,0:00:01.00,0:00:02.00,S,[独立标题],0,0,0,,能力：豪運\r\n'
    'Dialogue: 0,0:00:02.10,0:00:03.50,S,A,0,0,0,,わらしべするなよ\r\n'
    'Dialogue: 0,0:00:03.60,0:00:05.00,S,A,0,0,0,,その100万円と私の家を交換して\r\n'
    'Dialogue: 0,0:00:05.10,0:00:06.50,S,B,0,0,0,,マイホームゲット!\r\n'
    'Dialogue: 0,0:00:07.00,0:00:08.00,S,[独立标签],0,0,0,,PA\r\n'
    'Dialogue: 0,0:00:08.10,0:00:09.80,S,A,0,0,0,,その豪邸と王の資格を交換してくれ!\r\n'
    'Dialogue: 0,0:00:09.90,0:00:11.00,S,A,0,0,0,,今すぐ民から身を隠したいのだ!\r\n'
    'Dialogue: 0,0:00:11.10,0:00:12.50,S,B,0,0,0,,革命起こされたんだろう…\r\n'
    'Dialogue: 0,0:00:13.00,0:00:14.20,S,A,0,0,0,,この月全体の土地と交換だ\r\n'
)


def _raises(exc_type, fn):
    try:
        fn()
    except exc_type:
        return True
    return False


class FakeLLM:
    """只收请求块、返回占位译文；不联网。"""

    def __init__(self, supports_story=True):
        self.calls = []
        self.summaries = []
        self.supports_story = supports_story
        self.report_metadata = {
            'backend': 'fake', 'provider': 'fake', 'model': 'fake',
            'api_base': '', 'data_flow': 'injected_backend',
        }

    def translate_context_batch(self, chunks, **kwargs):
        self.calls.append(chunks)
        return {item['id']: '译文' + item['id']
                for chunk in chunks for item in chunk['items']}

    def summarize_story(self, script, target_chars=2200):
        self.summaries.append(script)
        text = '梗概：主角拿稻草一路往上换，先换房子再换豪宅与王位。'
        return {'kind': 'summary', 'text': text, 'units': script['units'],
                'chars': len(text),
                'sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
                'parts': 1}


class NoSummaryBackend(FakeLLM):
    summarize_story = None


def _chunks_with_story(story=None):
    units = sc.collect_dialogue_units(STORY_ASS, False)
    chunks = sc.build_context_chunks(units)
    if story is not None:
        for chunk in chunks:
            chunk['story'] = story
    return chunks


def run(check):
    print('[9] 全片上下文：整片台本 / 片级梗概 / 请求层去重')

    units = sc.collect_dialogue_units(STORY_ASS, False)
    script = sc.build_story_script(units)
    check(script['kind'] == 'full_script', '台本标记为全片原文')
    check(script['units'] == len(units) == 9, '台本覆盖整片全部 Dialogue 条目')
    check(script['chars'] == len(script['text']), '台本字符数与实际文本一致')
    for token in ('能力：豪運', 'わらしべするなよ', '100万円', 'マイホームゲット',
                  '豪邸', '王の資格', '革命', 'この月全体'):
        check(token in script['text'], f'台本含全片线索 {token}')
    check('[独立标题]' in script['text'], '不翻译的画面设定行也进台本')
    check('PA' in script['text'], '纯代号标签也作为背景保留')
    order = [script['text'].index(t) for t in
             ('わらしべするなよ', '100万円', '豪邸', 'この月全体')]
    check(order == sorted(order), '台本严格按时间顺序，递进链不被打乱')
    check(script['sha256'] == hashlib.sha256(
        script['text'].encode('utf-8')).hexdigest(), '台本 SHA 可复算')
    check(sc.build_story_script(units)['sha256'] == script['sha256'],
          '台本构造确定性，同输入同哈希')
    check(sc.build_story_script(units[:-1])['sha256'] != script['sha256'],
          '缺一段台词会改变台本哈希')
    check(sc.build_story_script([])['units'] == 0, '空母版不炸，返回空台本')
    check(sc.STORY_DEFAULTS['enabled'] and sc.STORY_DEFAULTS['max_chars'] > 0,
          '全片上下文默认开且有预算')

    check('story' in tl.CONTEXT_SYSTEM and 'kind=full_script' in tl.CONTEXT_SYSTEM,
          'system prompt 明确说明全片台本')
    check('不得逐条翻译 story' in tl.CONTEXT_SYSTEM and
          '与当前台词无关的背景' in tl.CONTEXT_SYSTEM,
          'system prompt 禁止把无关背景写进译文')
    check('谁拿什么换了什么' in tl.CONTEXT_SYSTEM and
          '交换物' in tl.CONTEXT_SYSTEM and '最简短的中文补足' in tl.CONTEXT_SYSTEM,
          '允许补足全片已明确的省略成分，同时禁止猜测与额外扩写')
    check('不得重复相邻 items' in tl.CONTEXT_SYSTEM and
          '「を」标记的对象方向' in tl.CONTEXT_SYSTEM and
          '用「把 A 和 B 换给我」' in tl.CONTEXT_SYSTEM,
          '交换句保留对象方向，且不把相邻数字或事实重复扩写')
    check('kind=summary' in tl.CONTEXT_SYSTEM, 'system prompt 兼容片级梗概')

    empty_story, empty_clean = tl.extract_story([])
    check(empty_story is None and empty_clean == [], '空请求块不出 story')
    plain = _chunks_with_story()
    no_story, clean = tl.extract_story(plain)
    check(no_story is None and len(clean) == len(plain), '无 story 时请求块原样')
    check(all('story' not in c for c in clean), '清理后请求块不含 story')
    shared, clean = tl.extract_story(_chunks_with_story(script))
    check(shared == script, '所有请求块共享同一份全片台本')
    check(all('story' not in c for c in clean), '请求层已剥离 chunk 内的 story')
    mixed = _chunks_with_story(script)
    mixed.append(dict(mixed[0]))
    mixed[-1]['story'] = {'kind': 'other'}
    check(_raises(ValueError, lambda: tl.extract_story(mixed)),
          '同一批请求台本不一致时整体失败，不写半成品')
    original = _chunks_with_story(script)
    tl.extract_story(original)
    check(all('story' in c for c in original), '提取不修改传入的请求块对象')

    # 请求层：每个 HTTP 请求只带一份 story，paragraphs 预算不缩水。
    backend = tl.DeepSeekBackend(api_key='x', provider='deepseek')
    captured = []

    def fake_chat(messages, json_mode=True):
        captured.append((messages, json_mode))
        payload = json.loads(messages[-1]['content'])
        ids = [item['id'] for para in payload['paragraphs']
               for item in para['items']]
        return json.dumps({'translations': [{'id': i, 'zh': '译' + i}
                                            for i in ids]}, ensure_ascii=False)

    with mock.patch.object(backend, '_chat', side_effect=fake_chat):
        result = backend.translate_context_batch(_chunks_with_story(script))
    ids = sc.expected_ids(_chunks_with_story())
    check(set(result) == set(ids), '带全片台本时仍按 id 严格返回全部译文')
    check(len(captured) >= 1, '至少发出一个翻译请求')
    check(all(json.loads(m[0][-1]['content']).get('story') == script
              for m in captured), '每个请求都带完整全片台本')
    check(all(all('story' not in para
                  for para in json.loads(m[0][-1]['content'])['paragraphs'])
              for m in captured), 'paragraphs 内不再重复携带台本')
    check(all(m[0][-1]['content'].count('"story"') == 1 for m in captured),
          '单个请求体里 story 只出现一次')
    check(all(m[1] is True for m in captured), '翻译请求仍强制 JSON 外壳')
    captured.clear()
    with mock.patch.object(backend, '_chat', side_effect=fake_chat):
        backend.translate_context_batch(_chunks_with_story())
    check(all('story' not in json.loads(m[0][-1]['content']) for m in captured),
          '未启用全片上下文时请求体与旧版完全一致')
    check(_raises(ValueError, lambda: backend.translate_context_batch(mixed)),
          '台本不一致在真实后端同样整体失败')

    # 长片降级：LLM 分块读完整片，滚动归纳。
    long_script = {'kind': 'full_script', 'units': 400,
                   'text': '\n'.join(f'L{i}|0:01:{i:02d}.00|台詞その{i}'
                                    for i in range(400))}
    summaries = []

    def fake_summary_chat(messages, json_mode=True):
        summaries.append((json.loads(messages[-1]['content']), json_mode))
        return f'已读第 {len(summaries)} 段：稻草换房再换王位。'

    with mock.patch.object(backend, '_chat', side_effect=fake_summary_chat):
        summary = backend.summarize_story(long_script, target_chars=800)
    check(summary['kind'] == 'summary', '长片降级产出片级梗概')
    check(len(summaries) >= 2, '超长台本按块读入，不是截头去尾')
    check(all(s[1] is False for s in summaries),
          '梗概请求是纯文本，不强制 JSON 外壳')
    check(summaries[0][0]['previous'] == '', '第一块无前文梗概')
    check(summaries[1][0]['previous'].startswith('已读第 1 段'),
          '后续块带上前面各段的滚动理解')
    covered = ''.join(s[0]['script'] for s in summaries)
    check(all(f'台詞その{i}' in covered for i in (0, 199, 399)),
          '片头 / 片中 / 片尾都被 LLM 读到，覆盖整个视频')
    check(summary['units'] == 400 and summary['parts'] == len(summaries),
          '梗概报告记录全片条目数与分块数')
    check(summary['sha256'] == hashlib.sha256(
        summary['text'].encode('utf-8')).hexdigest(), '梗概内容哈希可复算')
    msgs = [{'role': 'user', 'content': '{}'}]
    check('response_format' in backend._request_body(msgs, True),
          '翻译请求按能力带 JSON 外壳')
    check('response_format' not in backend._request_body(msgs, False),
          '梗概请求不带 JSON 外壳，免费 LLM 也不会 400')
    with mock.patch.object(backend, '_chat', return_value=''):
        check(_raises(ValueError,
                      lambda: backend.summarize_story(long_script)),
              '梗概返回空内容整体失败，不写半成品')
    check(_raises(ValueError,
                  lambda: backend.summarize_story({'text': '', 'units': 0})),
          '空台本不生成梗概，明确报错')

    # MasterTranslator 接线与报告。
    fake = FakeLLM()
    layer = tl.MasterTranslator(fake)
    text_full, report_full = layer.apply(STORY_ASS)
    check(report_full['story_enabled'] is True, '默认启用全片上下文')
    check(report_full['story_mode'] == 'full_script', '默认注入整片原文台本')
    check(report_full['story_units'] == 9, '报告记录台本覆盖条目数')
    check(report_full['story_injected_chunks'] == report_full['context_chunks'],
          '每个请求块都注入了全片台本')
    check(report_full['story_effective'] is True, 'LLM 档标记为能利用全片上下文')
    check(len(fake.calls) == 1, '翻译后端被调用一次')
    check(all(c.get('story') == script for c in fake.calls[0]),
          '后端收到的每个请求块都带同一份台本')
    check(text_full.count('Dialogue:') == STORY_ASS.count('Dialogue:'),
          '全片上下文不增删 ASS 事件')

    fake_off = FakeLLM()
    layer_off = tl.MasterTranslator(fake_off, story_mode='off')
    text_off, report_off = layer_off.apply(STORY_ASS)
    manual, _ = sc.translate_master_with_context(
        STORY_ASS, fake_off.translate_context_batch,
        glossary=dict(tl.DEFAULT_GLOSSARY),
        backend_meta={'data_flow': 'injected_backend'})
    check(text_off == manual, 'story_mode=off 产物与旧路径逐字节一致')
    check(report_off['story_enabled'] is False and
          report_off['story_injected_chunks'] == 0,
          '关闭时报告如实标记，不残留注入')
    check(all('story' not in c for c in fake_off.calls[0]),
          '关闭时后端请求块与旧版完全相同')

    fake_sum = FakeLLM()
    text_sum, report_sum = tl.MasterTranslator(
        fake_sum, story_mode='summary').apply(STORY_ASS)
    check(len(fake_sum.summaries) == 1, 'summary 模式先让 LLM 读完全片')
    check(report_sum['story_mode'] == 'summary', '报告标记使用片级梗概')
    check(report_sum['story_chars'] > 0, '报告记录梗概长度')
    check(text_sum.count('Dialogue:') == STORY_ASS.count('Dialogue:'),
          '梗概模式不增删事件')

    fake_auto = FakeLLM()
    auto_text, auto_report = tl.MasterTranslator(
        fake_auto, story_max_chars=10).apply(STORY_ASS)
    check(len(fake_auto.summaries) == 1 and
          auto_report['story_mode'] == 'summary',
          'full 模式台本超预算时自动降级为片级梗概，仍覆盖全片')
    check(auto_text.count('Dialogue:') == STORY_ASS.count('Dialogue:'),
          '自动降级不破坏 ASS 结构')
    check(_raises(ValueError, lambda: tl.MasterTranslator(
        NoSummaryBackend(), story_max_chars=10).apply(STORY_ASS)),
          '后端不支持梗概且超预算时明确报错，不静默丢上下文')
    check(_raises(ValueError, lambda: tl.MasterTranslator(
        FakeLLM(), story_mode='bogus').apply(STORY_ASS)),
          '非法 story_mode 明确报错')

    fake_no_llm = FakeLLM(supports_story=False)
    _, report_no_llm = tl.MasterTranslator(fake_no_llm).apply(STORY_ASS)
    check(report_no_llm['story_effective'] is False,
          '零 Key 机器直译档如实标记无法利用全片上下文')

    google = tl.GoogleTranslateBackend()
    check(google.supports_story is False, '谷歌零 Key 档标记无 LLM 理解能力')
    with mock.patch.object(google, '_translate_one', return_value='译'):
        g_result = google.translate_context_batch(_chunks_with_story(script))
    check(set(g_result) == set(ids),
          '谷歌档收到带台本的请求块仍能按 id 返回全部译文')

    # 缓存：同配置复用；换上下文策略必须重翻，不能拿旧草稿冒充。
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, 'in.master.ass')
        with open(src, 'w', encoding='utf-8') as f:
            f.write(STORY_ASS)
        cache_backend = FakeLLM()
        cached = tl.MasterTranslator(cache_backend)
        out, report_path, report1 = cached.run(src)
        check(os.path.isfile(out) and os.path.isfile(report_path),
              'run() 原子写出草稿与复核报告')
        check(report1['story_enabled'] is True, '落盘报告含全片上下文标记')
        _, _, report2 = cached.run(src)
        check(len(cache_backend.calls) == 1,
              '同配置缓存命中，不重复调用 API')
        check(report2['story_enabled'] is True, '缓存复用不改变报告口径')
        switched = tl.MasterTranslator(cache_backend, story_mode='off')
        switched.run(src, os.path.join(td, 'off.master.ass'),
                     os.path.join(td, 'off.json'))
        check(len(cache_backend.calls) == 2,
              '关闭全片上下文后缓存失效并重翻，不复用旧草稿')

    # CLI 参数接线。
    help_text = subprocess.run(
        [sys.executable, os.path.join(ROOT, 'tools', 'translate_master.py'),
         '--help'], capture_output=True, text=True, encoding='utf-8',
        check=True).stdout
    for flag in ('--story-mode', '--story-max-chars', '--story-summary-chars'):
        check(flag in help_text, f'CLI 暴露 {flag}')
