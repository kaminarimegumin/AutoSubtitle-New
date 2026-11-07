# -*- coding: utf-8 -*-
"""M4：日语→简体中文草稿翻译，只处理单层 ASS 母版的文本列。

默认不进入 engine/cli 主链路。输出独立 ``*.zh-CN.draft.master.ass`` 与 JSON
复核报告；时间轴、样式、Name、颜色、位置和换行口径不变。
第三十一轮起默认走免费服务（智谱 GLM-4-Flash / 零 Key 谷歌翻译），DeepSeek
是显式指定的付费高质量档；台词只发送到所选第三方服务，密钥只从环境变量或
本地 .env 读取，不得写入代码或产物。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_API_BASE = 'https://api.deepseek.com'
# 第二十五轮横评（31 行实片、flash/pro × 四档）：标题「紙を最後に」被 OCR 切成
# 独立事件后，flash 四档全部误读成动词修饰（「最后撕纸」），pro 四档全对
# （「把纸留到最后」），4:0 跨档位一致。成本差不到一分钱，故默认改用 pro。
DEFAULT_MODEL = 'deepseek-v4-pro'
# DeepSeek V4 系列的思考档位：none 关闭思考，其余为开启后的强度。
# 不传（None）时由服务端按默认 high 处理，与旧行为完全一致。
EFFORT_LEVELS = ('none', 'low', 'high', 'max')
DEFAULT_GLOSSARY = {
    '不知火 蛍': '不知火萤',
    '不知火蛍': '不知火萤',
    'ひかる': '小萤',
}
DEFAULTS = {
    'source_lang': 'ja',
    'target_lang': 'zh',
    'threads': 4,
    'max_decoding_length': 128,
    'max_chars_per_line': 24,
    'include_extras': False,
}

# ---------------------------------------------------------------- 翻译服务预设
# 默认走免费链：智谱 GLM-4-Flash 是长期免费的 OpenAI 兼容 LLM（需注册免费
# Key），Google gtx 是零 Key 公共翻译端点（开箱即用的应急档，机器直译）。
# DeepSeek 保留为显式指定的高质量付费档。新增服务只需在这里加一项，主干
# 不需要 if/else 分支；能力开关决定哪些 OpenAI 专有参数可以发。
PROVIDER_PRESETS = {
    'deepseek': {
        'label': 'DeepSeek',
        'api_base': DEFAULT_API_BASE,
        'model': DEFAULT_MODEL,
        'key_env': 'DEEPSEEK_API_KEY',
        'json_format': True,
        'reasoning': True,
        'free': False,
        'privacy_notice': '仅日语台词正文会发送到 DeepSeek；视频、帧图像、时间轴、颜色和 API Key 不发送。',
    },
    'zhipu': {
        'label': '智谱 GLM',
        'api_base': 'https://open.bigmodel.cn/api/paas/v4',
        # GLM-4-Flash 长期免费；OpenAI 兼容端点见 docs.bigmodel.cn。
        'model': 'glm-4-flash',
        'key_env': 'ZHIPU_API_KEY',
        # 官方文档未承诺 response_format / reasoning_effort / thinking，
        # 免费档一律不发送，否则会 HTTP 400 未知参数。
        'json_format': False,
        'reasoning': False,
        'free': True,
        'privacy_notice': '仅日语台词正文会发送到智谱 BigModel；视频、帧图像、时间轴、颜色和 API Key 不发送。',
    },
}
DEFAULT_PROVIDER = 'auto'
PROVIDER_ENV = 'TRANSLATION_PROVIDER'
GENERIC_KEY_ENV = 'AUTOSUBTITLE_API_KEY'
GOOGLE_BASE_ENV = 'GOOGLE_TRANSLATE_BASE_URL'
GOOGLE_DEFAULT_BASE = 'https://translate.googleapis.com'
GOOGLE_PRIVACY_NOTICE = (
    '零 Key 公共翻译端点：仅台词正文发送，无鉴权、不保证留存策略；'
    '逐句机器直译，整句合并后的中文按原文片段长度比例切分，语义可能错位，'
    '发布前必须逐句人工复核。'
)
LITERAL_TIER = 'literal_fallback'
LLM_TIER = 'llm_context'
_PLACEHOLDER = re.compile(r'^示范性字幕\d+$')
_LEADING_OVERRIDES = re.compile(r'\A(?:\{[^{}]*\})+')
_ASS_BREAK = re.compile(r'\\[Nn]')

# 上下文翻译：before/after 与 story 用于理解；不得混入无关背景，但可补足
# 全片已经明确的省略指代。group_ja 是自动分组候选，允许结合相邻原文纠偏，
# 再按段输出；禁止逐段孤立直译，也禁止把整句译文复制到每一段。
CONTEXT_SYSTEM = (
    '你是专业的日译中字幕翻译器。输入 JSON 的 paragraphs 是若干段连续字幕，'
    '每段含 before（前文字幕，仅供理解语境）、items（需要翻译的目标）与 '
    'after（后文字幕，仅供理解语境）。请结合同一段落的上下文、前后字幕、'
    '说话人标记和事件时长翻译，人称、时态、语气、专名、敬语和省略要跨句一致。'
    '重要：item 若带 group_ja，表示程序把 group_size 条相邻短字幕候选还原成一段连续日文，'
    'group_index 是它在其中的顺序。先结合 group_ja 整体理解，再把中文按 group_size '
    '切成对应数量的片段，按 group_index 顺序分别作为各 id 的 zh 输出。'
    'group_ja 只是自动分组候选，可能因 OCR 错字或日语语法而边界不准；若它与同请求中'
    '相邻 items 或 story 的语法明显冲突，要结合相邻原文恢复真实句义，不能把错误边界当作事实。'
    '各段中文可按自然语序在组内重组，不必逐词贴着当前 ja 直译；片段连起来必须是完整、'
    '通顺、不重复的中文，并按显示顺序和时长合理分配。若 group_ja 开头混入了片名、标签等'
    '明显不属于该句的成分，把那部分单独译成短语，其余片段仍组成通顺整句。'
    '严禁把整句译文复制到每个片段，'
    '严禁逐段孤立直译（例如只翻出「和这个」「100万日元」这类不成句的残片），'
    '严禁把 before / after 中无关的内容写进译文，严禁合并、拆分、遗漏 items。'
    '没有 group_ja 的 item 也要参考相邻条目，避免把未说完的片段误当成完整句。'
    '输入 JSON 若含 story，那是整部视频按时间顺序的全部台词与画面文字'
    '（kind=full_script），或大模型通读全片后归纳的片级理解（kind=summary）。'
    '必须先通读 story，把握人物关系、贯穿全片的设定、反复出现的事物与事件因果，'
    '再决定 items 里每个代词的指代、语序和语气；尤其不要只凭字面猜并列或互换关系，'
    '要依据全片已发生的事判断谁拿什么换了什么。story 只用于理解当前 items：'
    '不得逐条翻译 story，也不得加入与当前台词无关的背景、事件或解释；但当前原文省略的'
    '指代、交换物等若已由 story 明确交代，可以用最简短的中文补足，不得猜测或额外扩写；'
    '补足时不得重复相邻 items 已经表达的数字或事实，原文只有指代或语气时就只译指代或语气。'
    '翻译交换句必须保留「を」标记的对象方向：除非 story 明确证明 A/B 是拿出去的一方，'
    '不得把「AとBを交換してくれ」写成「用 A 和 B 交换」；无法确定另一方时保留省略，'
    '用「把 A 和 B 换给我」这类不颠倒方向的说法。items 的原文始终是唯一翻译对象。'
    '只返回一个 JSON 对象：{"translations":[{"id":"L12","zh":"译文"}]}，'
    '数组长度必须与所有 items 总数一致，id 必须逐条对应且顺序不变。'
)

STORY_SUMMARY_SYSTEM = (
    '你在为日译中字幕翻译做整片理解。输入 JSON 含 script（按时间顺序的一段日文台本，'
    '也含画面上的标题、标签、效果字）、part（第几段/共几段）、'
    'previous（此前各段已归纳出的全片理解）。请通读 script 并结合 previous，'
    '用简体中文归纳：登场人物与称呼、贯穿全片的核心设定与反复出现的事物、'
    '事件的因果与递进关系（尤其是「拿什么换了什么」这类连续交换链）、'
    '以及需要在全片保持一致译法的专名。只输出归纳本身，不要翻译台词、'
    '不要逐句列举、不要输出 JSON 或任何解释；控制在 800 字以内。'
)


def extract_story(chunks):
    """请求块共享同一份全片台本；返回 (story, 去掉 story 后的 chunks)。

    放在请求层而不是纯逻辑层，是为了每个 HTTP 请求只带一份 story，
    不让 chunk 数量把整片台本重复放大。
    """
    chunks = list(chunks or [])
    if not chunks:
        return None, []
    first = chunks[0].get('story')
    if any(chunk.get('story') != first for chunk in chunks):
        raise ValueError('同一批上下文请求携带了不一致的全片台本')
    clean = [{key: value for key, value in chunk.items() if key != 'story'}
             for chunk in chunks]
    return (first or None), clean


def _loads_json(content):
    """解析译文 JSON；兼容代码围栏与免费模型在 JSON 前后夹带的解释文字。

    只放宽「外壳」，不放宽校验：数量、id 集合、空译文仍逐项严格检查，
    失败就整体中止，绝不写半成品。
    """
    fenced = re.fullmatch(r'```(?:json)?\s*(.*?)\s*```', content, re.DOTALL)
    text = fenced.group(1) if fenced else content
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find('{'), text.rfind('}')
        if start < 0 or end <= start:
            raise
        return json.loads(text[start:end + 1])


def _contiguous_groups(items):
    """按 group_ja 把连续 item 划成组；独立 item 各自成组。"""
    runs, current, key = [], [], None
    for item in items:
        item_key = item.get('group_ja') or ('solo', item.get('id'))
        if current and item_key != key:
            runs.append(current)
            current = []
        key = item_key
        current.append(item)
    if current:
        runs.append(current)
    return runs


def split_context_chunks(chunks, max_chars=6000, max_chunks=8):
    """按请求体大小分批；过大时按「完整语义句」边界拆，不拆散同一句。

    每个被拆出的片段仍保留 group_ja / group_size / group_index，模型依旧能
    看到还原后的整句，只是同组其它段不在这次请求里。
    """
    expanded = []
    for chunk in chunks or []:
        items = chunk.get('items') or []
        if not items:
            continue
        if len(json.dumps(chunk, ensure_ascii=False)) <= max_chars:
            expanded.append(chunk)
            continue
        for run in _contiguous_groups(items):
            sub = dict(chunk)
            sub['items'] = run
            if len(run) == 1 or len(json.dumps(sub, ensure_ascii=False)) <= max_chars:
                expanded.append(sub)
                continue
            for item in run:
                single = dict(chunk)
                single['items'] = [item]
                expanded.append(single)
    groups, current, size = [], [], 0
    for chunk in expanded:
        n = len(json.dumps(chunk, ensure_ascii=False))
        if current and (size + n > max_chars or len(current) >= max_chunks):
            groups.append(current)
            current, size = [], 0
        current.append(chunk)
        size += n
    if current:
        groups.append(current)
    return groups


def split_leading_overrides(text):
    """返回 (原样保留的全部前导覆盖码, 可见正文)；正文中的覆盖码另行拒绝。"""
    match = _LEADING_OVERRIDES.match(text or '')
    prefix = match.group(0) if match else ''
    return prefix, (text or '')[len(prefix):]


def should_translate(name, text, include_extras=False):
    body = text.strip()
    if not body or _PLACEHOLDER.fullmatch(body):
        return False
    if not include_extras and '[独立' in (name or ''):
        return False
    return True


def split_glossary(text, glossary):
    """把专名切成直接替换段，避免模型改写；普通段仍按整句送翻译器。"""
    terms = sorted(((k, v) for k, v in (glossary or {}).items() if k),
                   key=lambda item: len(item[0]), reverse=True)
    parts, pos = [], 0
    while pos < len(text):
        found = None
        for source, target in terms:
            at = text.find(source, pos)
            if at >= 0 and (found is None or at < found[0] or
                            (at == found[0] and len(source) > len(found[1]))):
                found = (at, source, target)
        if found is None:
            parts.append((text[pos:], None))
            break
        at, source, target = found
        if at > pos:
            parts.append((text[pos:at], None))
        parts.append((source, target))
        pos = at + len(source)
    if not text:
        return []
    return parts


def wrap_chinese(text, max_chars=24):
    """只在超长时插入一个 ASS 换行；优先标点，不增加/重排事件。"""
    text = text.strip()
    if max_chars <= 0 or len(text) <= max_chars or _ASS_BREAK.search(text):
        return text, False
    if len(text) > max_chars * 2:
        # 草稿不静默丢字；超过两行容量时仍硬折行，并在报告里记录。
        pass
    target = len(text) // 2
    candidates = [i + 1 for i, ch in enumerate(text[:-1])
                  if ch in '，。！？；：、,.!?;:' and 1 <= i + 1 < len(text)]
    if candidates:
        cut = min(candidates, key=lambda i: (abs(i - target), i))
    else:
        cut = target
    return text[:cut] + r'\N' + text[cut:], True


def normalize_translation(text):
    """后端输出只保留纯文本；真实换行转成 ASS 硬换行，不带到物理行外。"""
    text = (text or '').replace('\r\n', '\n').replace('\r', '\n').strip()
    text = re.sub(r'\s*\n\s*', r'\\N', text)
    return text.strip()


def translate_bodies(bodies, translate_batch, glossary=None, max_chars=24):
    """翻译正文列表；专名和既有 \\N 分段保持顺序，返回译文与统计。"""
    jobs, layouts = [], []
    for body in bodies:
        lines = _ASS_BREAK.split(body)
        line_layouts = []
        for line in lines:
            parts = split_glossary(line, glossary or {})
            line_layout = []
            for source, fixed in parts:
                if fixed is not None:
                    line_layout.append(('fixed', fixed, source))
                elif source.strip():
                    line_layout.append(('job', len(jobs), source))
                    jobs.append(source)
                else:
                    line_layout.append(('fixed', source, ''))
            line_layouts.append(line_layout)
        layouts.append(line_layouts)
    translated = list(translate_batch(jobs)) if jobs else []
    if len(translated) != len(jobs):
        raise ValueError(f'翻译后端返回数量不符：输入 {len(jobs)}，输出 {len(translated)}')
    if any(not normalize_translation(x) for x in translated):
        raise ValueError('翻译后端返回空译文；已中止，不写半成品')
    outputs, hits, wrapped = [], 0, 0
    for line_layouts in layouts:
        out_lines = []
        for layout in line_layouts:
            chunks = []
            for kind, value, source in layout:
                if kind == 'fixed':
                    chunks.append(value)
                    if source and value:
                        hits += 1
                else:
                    chunks.append(normalize_translation(translated[value]))
            line, did_wrap = wrap_chinese(''.join(chunks), max_chars)
            wrapped += int(did_wrap)
            out_lines.append(line)
        outputs.append(r'\N'.join(out_lines))
    return outputs, {'glossary_hits': hits, 'wrapped': wrapped}


def translate_master(ass_text, translate_batch, glossary=None, max_chars=24,
                     include_extras=False, backend_meta=None):
    """翻译母版文本；除 Dialogue 第 10 列正文外，所有字节原样保留。"""
    lines = ass_text.splitlines(keepends=True)
    entries, rows = [], []
    for index, raw in enumerate(lines):
        line = raw.rstrip('\r\n')
        if not line.startswith('Dialogue:'):
            continue
        parts = line.split(',', 9)
        if len(parts) != 10:
            raise ValueError(f'第 {index + 1} 行 Dialogue 字段不足 10 列')
        prefix, body = split_leading_overrides(parts[9])
        name = parts[4].strip()
        if not should_translate(name, body, include_extras):
            rows.append({'line': index + 1, 'name': name, 'source': body,
                         'status': 'skipped'})
            continue
        if re.search(r'\{[^{}]*\}', body):
            raise ValueError(f'第 {index + 1} 行正文含非前导 ASS 覆盖码，'
                             '为避免破坏样式已中止')
        entries.append((index, parts, prefix, body, name))
    outputs, stats = translate_bodies([x[3] for x in entries], translate_batch,
                                      glossary=glossary, max_chars=max_chars)
    for entry, translated in zip(entries, outputs):
        index, parts, prefix, source, name = entry
        parts[9] = prefix + translated
        raw = lines[index]
        eol = '\r\n' if raw.endswith('\r\n') else ('\n' if raw.endswith('\n') else '')
        lines[index] = ','.join(parts) + eol
        rows.append({'line': index + 1, 'name': name, 'source': source,
                     'target': translated, 'status': 'translated'})
    rows.sort(key=lambda row: row['line'])
    meta = dict(backend_meta or {})
    report = {
        'schema': 'autosubtitle.m4.translation.v1',
        'data_flow': meta.get('data_flow', 'injected_backend'),
        'backend': meta.get('backend', 'injected_backend'),
        'read_only_source': True,
        'draft_requires_human_review': True,
        'quality_notice': '自动翻译草稿；口语、省略与专名可能误译，发布前必须逐句人工复核。',
        'include_extras': include_extras,
        'max_chars_per_line': max_chars,
        'glossary_sha256': hashlib.sha256(json.dumps(
            glossary or {}, ensure_ascii=False, sort_keys=True,
            separators=(',', ':')).encode('utf-8')).hexdigest(),
        'dialogues': len(rows),
        'translated': len(entries),
        'skipped': len(rows) - len(entries),
        'glossary_hits': stats['glossary_hits'],
        'wrapped': stats['wrapped'],
        'rows': rows,
    }
    for key in ('provider', 'model', 'api_base', 'privacy_notice',
                'reasoning_effort', 'quality_tier'):
        if key in meta:
            report[key] = meta[key]
    return ''.join(lines), report


def default_output_paths(input_path):
    directory = os.path.dirname(os.path.abspath(input_path))
    name = os.path.basename(input_path)
    if name.lower().endswith('.master.ass'):
        stem = name[:-len('.master.ass')]
    else:
        stem = os.path.splitext(name)[0]
    base = os.path.join(directory, stem + '.zh-CN.draft')
    return base + '.master.ass', base + '.json'


def render_translation_json(report):
    return json.dumps(report, ensure_ascii=False, indent=2) + '\n'


class DeepSeekBackend:
    """OpenAI 兼容 Chat Completions 批量日译中；构造对象本身不联网。

    类名保留是为了不破坏既有调用与自测；默认参数与默认行为仍与 DeepSeek
    官方档逐字一致。换 provider 只是换预设，不复制一套 HTTP 层。
    """

    def __init__(self, api_key=None, base_url=DEFAULT_API_BASE,
                 model=DEFAULT_MODEL, timeout=120, effort=None,
                 provider='deepseek', label=None, key_env=None,
                 supports_json_format=True, supports_reasoning=True,
                 privacy_notice=None, quality_tier=LLM_TIER):
        preset = PROVIDER_PRESETS.get(provider, {})
        self.api_key = api_key
        self.base_url = (base_url or DEFAULT_API_BASE).rstrip('/')
        self.model = model or DEFAULT_MODEL
        self.timeout = max(1, int(timeout))
        self.provider = provider
        self.label = label or preset.get('label', 'DeepSeek')
        self.key_env = key_env or preset.get('key_env', 'DEEPSEEK_API_KEY')
        self.supports_json_format = bool(supports_json_format)
        self.supports_reasoning = bool(supports_reasoning)
        self.privacy_notice = privacy_notice or PROVIDER_PRESETS['deepseek']['privacy_notice']
        self.quality_tier = quality_tier
        effort = (effort or '').strip().lower() or None
        if effort is not None and effort not in EFFORT_LEVELS:
            raise ValueError('effort 只支持 %s，收到 %r'
                             % ('/'.join(EFFORT_LEVELS), effort))
        self.effort = effort
        self.supports_story = True

    @property
    def report_metadata(self):
        meta = {
            # 默认档保持原字符串：已有人工复核草稿的缓存比对不因升级失效。
            'backend': ('DeepSeek Chat Completions API' if self.provider == 'deepseek'
                        else f'{self.label} Chat Completions API'),
            'provider': self.label,
            'model': self.model,
            'api_base': self.base_url,
            'data_flow': 'third_party_api',
            'privacy_notice': self.privacy_notice,
            'quality_tier': self.quality_tier,
        }
        # 只在显式指定且服务支持时记录：旧报告没有这个键，缓存比对仍视为同配置，
        # 不会因为升级代码就重翻已经人工复核过的草稿。
        if self.effort and self.supports_reasoning:
            meta['reasoning_effort'] = self.effort
        return meta

    @staticmethod
    def _response_text(payload):
        try:
            content = payload['choices'][0]['message']['content']
        except (KeyError, IndexError, TypeError) as exc:
            raise ValueError('翻译 API 响应缺少 choices[0].message.content') from exc
        if not isinstance(content, str) or not content.strip():
            raise ValueError('翻译 API 返回了空内容')
        return content.strip()

    @staticmethod
    def _parse_translations(content, expected):
        # 支持 json_object 的服务返回纯 JSON；不带该功能的免费模型可能夹带解释。
        data = _loads_json(content)
        translations = data.get('translations') if isinstance(data, dict) else None
        if not isinstance(translations, list) or len(translations) != expected:
            actual = len(translations) if isinstance(translations, list) else '非数组'
            raise ValueError(f'翻译 API 译文数量不符：输入 {expected}，输出 {actual}')
        if any(not isinstance(text, str) or not text.strip() for text in translations):
            raise ValueError('翻译 API 返回空译文或非字符串译文')
        return translations

    def _request_body(self, messages, json_mode=True):
        # OpenAI 专有参数按服务实际能力发送；免费 LLM 普遍不支持
        # response_format / reasoning_effort / thinking，硬发会 400。
        request_body = {'model': self.model, 'messages': messages}
        if self.supports_json_format and json_mode:
            request_body['response_format'] = {'type': 'json_object'}
        request_body['temperature'] = 0.2
        request_body['stream'] = False
        if self.supports_reasoning:
            if self.effort == 'none':
                # 思考关闭时才允许 temperature 生效；两者同时传会自相矛盾。
                request_body['thinking'] = {'type': 'disabled'}
            elif self.effort:
                request_body['reasoning_effort'] = self.effort
                request_body['thinking'] = {'type': 'enabled'}
        return request_body

    def _chat(self, messages, json_mode=True):
        """两种翻译路径共用的 HTTP 层；鉴权与脱敏口径保持一致。

        ``json_mode=False`` 用于片级梗概这类纯文本输出，避免强制 JSON 外壳。
        """
        api_key = self.api_key or api_key_for(self.provider)
        if not api_key:
            raise RuntimeError(f'未配置 {self.key_env}；请在环境变量或源码 .env 中设置后重试')
        request = urllib.request.Request(
            self.base_url + '/chat/completions',
            data=json.dumps(self._request_body(messages, json_mode),
                            ensure_ascii=False).encode('utf-8'),
            headers={
                'Authorization': 'Bearer ' + api_key,
                'Content-Type': 'application/json; charset=utf-8',
                'Accept': 'application/json',
                'User-Agent': 'AutoSubtitle-M4/1.0',
            },
            method='POST',
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            # 上游认证错误可能带密钥尾号；认证失败只给可操作的安全提示。
            if exc.code in (401, 403):
                raise RuntimeError(
                    f'{self.label} API HTTP {exc.code}：API Key 无效或无权访问；'
                    f'请检查 {self.key_env} 与账户状态后重试') from exc
            detail = exc.read().decode('utf-8', errors='replace')[:2000]
            detail = detail.replace(api_key, '[已隐藏]')
            detail = re.sub(r'(?i)(api[_ ]?key\s*:\s*)[^\s,}"]+',
                            r'\1[已隐藏]', detail)
            detail = re.sub(r'(?i)Bearer\s+[^\s,}"]+', 'Bearer [已隐藏]', detail)
            raise RuntimeError(f'{self.label} API HTTP {exc.code}: {detail}') from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError(f'{self.label} API 请求或响应解析失败: {exc}') from exc
        return self._response_text(payload)

    def translate_batch(self, texts):
        """旧接口：扁平台词数组逐条翻译。保留为回退路径与第三方后端契约。"""
        texts = list(texts)
        if not texts:
            return []
        system = (
            '你是专业的日译中字幕翻译器。把用户 JSON 中 items 数组的每句日语翻译成自然、'
            '简洁的简体中文口语。结合数组内相邻台词理解上下文，但每条必须独立对应，禁止合并、'
            '遗漏、解释或添加原文没有的信息。保留数字与语气，避免书面腔。只返回一个 JSON 对象：'
            '{"translations":["第一句译文","第二句译文"]}，数组顺序和长度必须与 items 完全一致。'
        )
        content = self._chat([
            {'role': 'system', 'content': system},
            {'role': 'user', 'content': json.dumps({'items': texts}, ensure_ascii=False)},
        ])
        try:
            return self._parse_translations(content, len(texts))
        except json.JSONDecodeError as exc:
            raise ValueError(f'{self.label} 未返回有效 JSON 译文') from exc

    @staticmethod
    def _parse_context_translations(content, expected):
        data = _loads_json(content)
        translations = data.get('translations') if isinstance(data, dict) else None
        if not isinstance(translations, list) or len(translations) != len(expected):
            actual = len(translations) if isinstance(translations, list) else '非数组'
            raise ValueError(f'翻译 API 上下文译文数量不符：输入 {len(expected)}，输出 {actual}')
        out = {}
        for entry in translations:
            if not isinstance(entry, dict):
                raise ValueError('翻译 API 上下文译文项必须是含 id / zh 的对象')
            key, value = entry.get('id'), entry.get('zh')
            if not isinstance(key, str) or key not in expected or key in out:
                raise ValueError(f'翻译 API 上下文译文 id 缺失 / 重复 / 未知：{key!r}')
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f'翻译 API 上下文条目 {key} 译文为空')
            out[key] = value
        if set(out) != set(expected):
            raise ValueError('翻译 API 上下文译文 id 集合与 items 不一致')
        return out

    def summarize_story(self, script, target_chars=2200):
        """分块读完整片台本，滚动归纳出一份片级理解；每块都读到，不丢片尾。

        超过上下文预算的长片用这份梗概替代逐字全片台本，仍然覆盖整个视频。
        """
        lines = (script.get('text') or '').splitlines()
        blocks, current, size = [], [], 0
        for line in lines:
            if current and size + len(line) + 1 > 4000:
                blocks.append('\n'.join(current))
                current, size = [], 0
            current.append(line)
            size += len(line) + 1
        if current:
            blocks.append('\n'.join(current))
        if not blocks:
            raise ValueError('全片台本为空，无法生成片级梗概')
        summary = ''
        for index, block in enumerate(blocks, 1):
            content = self._chat([
                {'role': 'system', 'content': STORY_SUMMARY_SYSTEM},
                {'role': 'user', 'content': json.dumps(
                    {'part': f'{index}/{len(blocks)}', 'previous': summary,
                     'script': block, 'target_chars': target_chars},
                    ensure_ascii=False)},
            ], json_mode=False)
            if not (content or '').strip():
                raise ValueError('片级梗概返回空内容；已中止，不写半成品')
            summary = content.strip()
        return {
            'kind': 'summary',
            'text': summary,
            'units': script.get('units', len(lines)),
            'chars': len(summary),
            'sha256': hashlib.sha256(summary.encode('utf-8')).hexdigest(),
            'parts': len(blocks),
        }

    def translate_context_batch(self, chunks, *, max_chars=6000):
        """带全片台本、前后字幕与段落上下文的批量翻译，返回 ``{条目 id: 译文}``。

        story 在每个请求里只发一份；大文件按请求体大小自动分批；任何一批
        数量 / id / 空译文不符都整体失败，不会写出半份草稿。
        """
        story, chunks = extract_story(chunks)
        if not chunks:
            return {}
        overhead = (len(json.dumps({'story': story}, ensure_ascii=False))
                    if story else 0)
        # story 额外占位，paragraphs 本身的预算不因此缩水。
        budget = max_chars + overhead
        all_ids = [item['id'] for chunk in chunks for item in chunk['items']]
        result = {}
        for group in split_context_chunks(chunks, max_chars=budget):
            wanted = [item['id'] for chunk in group for item in chunk['items']]
            payload = {'paragraphs': group}
            if story:
                payload['story'] = story
            content = self._chat([
                {'role': 'system', 'content': CONTEXT_SYSTEM},
                {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
            ])
            try:
                result.update(self._parse_context_translations(content, wanted))
            except json.JSONDecodeError as exc:
                raise ValueError(f'{self.label} 未返回有效 JSON 上下文译文') from exc
        if set(result) != set(all_ids):
            raise ValueError('上下文翻译结果缺少条目，已中止，不写半成品')
        return result


class MasterTranslator:
    """可注入假后端的实例级入口；run() 原子写出，失败不留半成品。

    ``context`` 三态：None=后端支持上下文就自动启用；True=强制启用（不支持
    则明确报错）；False=回到旧版逐句批量翻译。自定义后端只要实现
    ``translate_context_batch(chunks)`` 就能获得上下文能力，无需改本类。
    """

    def __init__(self, backend, glossary=None, max_chars=24, include_extras=False,
                 context=None, context_window=2, paragraph_gap=2.0,
                 chunk_size=12, chars_per_second=0.0, max_lines=0,
                 sentence_merge=True, merge_gap=0.75,
                 max_group_items=5, max_group_chars=40,
                 story_mode='full', story_max_chars=6000,
                 story_summary_chars=2200):
        self.backend = backend
        self.glossary = dict(DEFAULT_GLOSSARY if glossary is None else glossary)
        self.max_chars = max_chars
        self.include_extras = include_extras
        self.context = context
        self.context_window = max(0, int(context_window))
        self.paragraph_gap = max(0.0, float(paragraph_gap))
        self.chunk_size = max(1, int(chunk_size))
        self.chars_per_second = max(0.0, float(chars_per_second))
        self.max_lines = max(0, int(max_lines))
        self.sentence_merge = bool(sentence_merge)
        self.merge_gap = max(0.0, float(merge_gap))
        self.max_group_items = max(1, int(max_group_items))
        self.max_group_chars = max(1, int(max_group_chars))
        if story_mode not in ('full', 'summary', 'off'):
            raise ValueError('story_mode 只支持 full / summary / off')
        self.story_mode = story_mode
        self.story_max_chars = max(100, int(story_max_chars))
        self.story_summary_chars = max(200, int(story_summary_chars))

    def _build_story(self, ass_text):
        """生成每个请求都能看到的全片上下文；超预算时交给 LLM 读完全片归纳。"""
        from subtitle_context import build_story_script, collect_dialogue_units
        units = collect_dialogue_units(ass_text, self.include_extras)
        script = build_story_script(units)
        if self.story_mode == 'summary' or (
                self.story_mode == 'full' and
                script['chars'] > self.story_max_chars):
            summarizer = getattr(self.backend, 'summarize_story', None)
            if not callable(summarizer):
                raise ValueError(
                    '全片台本超过预算或指定了 summary，但当前翻译后端不支持'
                    '片级梗概（缺少 summarize_story）；请换用 LLM 档，或调大 '
                    '--story-max-chars / 使用 --story-mode off')
            return summarizer(script, target_chars=self.story_summary_chars)
        return script

    def _use_context(self):
        capable = callable(getattr(self.backend, 'translate_context_batch', None))
        if self.context is True and not capable:
            raise ValueError('后端不支持上下文翻译：缺少 translate_context_batch')
        return capable and self.context is not False

    def _meta(self, use_context, story=None):
        meta = dict(getattr(self.backend, 'report_metadata', None) or {})
        if use_context:
            # 写进报告并参与缓存比对：换了翻译/排版策略必须重新生成草稿，
            # 不能拿旧版逐句译文冒充同配置产物。
            meta['context_mode'] = 'paragraph_window'
            meta['context_window'] = self.context_window
            meta['chars_per_second'] = self.chars_per_second
            meta['sentence_merge'] = self.sentence_merge
            meta['merge_gap'] = self.merge_gap
        if story:
            meta['story_mode'] = story.get('kind', 'off')
            meta['story_sha256'] = story.get('sha256', '')
            meta['story_effective'] = bool(getattr(
                self.backend, 'supports_story', True))
        return meta

    def apply(self, ass_text):
        use_context = self._use_context()
        story = (self._build_story(ass_text)
                 if use_context and self.story_mode != 'off' else None)
        meta = self._meta(use_context, story)
        if use_context:
            from subtitle_context import translate_master_with_context
            return translate_master_with_context(
                ass_text, self.backend.translate_context_batch,
                glossary=self.glossary, max_chars=self.max_chars,
                include_extras=self.include_extras,
                context_window=self.context_window,
                paragraph_gap=self.paragraph_gap,
                chunk_size=self.chunk_size,
                chars_per_second=self.chars_per_second,
                max_lines=self.max_lines,
                sentence_merge=self.sentence_merge,
                merge_gap=self.merge_gap,
                max_group_items=self.max_group_items,
                max_group_chars=self.max_group_chars,
                story=story, backend_meta=meta)
        return translate_master(ass_text, self.backend.translate_batch,
                                glossary=self.glossary, max_chars=self.max_chars,
                                include_extras=self.include_extras,
                                backend_meta=meta)

    def run(self, input_path, output_path=None, report_path=None):
        from engine import write_atomic
        default_ass, default_report = default_output_paths(input_path)
        output_path = output_path or default_ass
        report_path = report_path or default_report
        if os.path.abspath(input_path) == os.path.abspath(output_path):
            raise ValueError('M4 不允许覆盖输入母版')
        if os.path.abspath(output_path) == os.path.abspath(report_path):
            raise ValueError('M4 输出母版与报告不能是同一路径')
        with open(input_path, 'rb') as f:
            source_bytes = f.read()
        source_hash = hashlib.sha256(source_bytes).hexdigest()

        # 外部 LLM 即使低 temperature 也不保证逐字确定；完整且同配置的已有
        # 产物直接复用，避免重复调用 API 或覆盖正在复核的草稿。
        if os.path.isfile(output_path) and os.path.isfile(report_path):
            try:
                with open(output_path, 'rb') as f:
                    existing_output = f.read()
                with open(report_path, 'r', encoding='utf-8') as f:
                    existing = json.load(f)
                use_context = self._use_context()
                meta = self._meta(use_context)
                same_backend = all(existing.get(key) == value
                                   for key, value in meta.items()
                                   if key in ('backend', 'provider', 'model',
                                              'api_base', 'data_flow',
                                              'reasoning_effort'))
                # 上下文/排版参数也决定产物；这些键只在上下文模式下比较，
                # 旧版逐句草稿与自定义后端不因此失效。
                same_context = (not use_context or all(
                    existing.get(key) == value for key, value in (
                        ('context_mode', 'paragraph_window'),
                        ('context_window', self.context_window),
                        ('paragraph_gap', self.paragraph_gap),
                        ('chars_per_second', self.chars_per_second),
                        ('max_lines', self.max_lines),
                        ('sentence_merge', self.sentence_merge),
                        ('merge_gap', self.merge_gap),
                        ('story_enabled', self.story_mode != 'off'),
                    )))
                expected_glossary = hashlib.sha256(json.dumps(
                    self.glossary, ensure_ascii=False, sort_keys=True,
                    separators=(',', ':')).encode('utf-8')).hexdigest()
                if (existing.get('source_sha256') == source_hash and
                        existing.get('output_sha256') == hashlib.sha256(
                            existing_output).hexdigest() and
                        existing.get('output_file') == os.path.basename(output_path) and
                        existing.get('glossary_sha256') == expected_glossary and
                        existing.get('max_chars_per_line') == self.max_chars and
                        existing.get('include_extras') == self.include_extras and
                        same_backend and same_context):
                    return output_path, report_path, existing
            except (OSError, UnicodeError, json.JSONDecodeError, TypeError):
                # 损坏或旧格式侧车不构成有效缓存；按正常流程原子重建。
                pass

        source_text = source_bytes.decode('utf-8-sig')
        output_text, report = self.apply(source_text)
        report['source_sha256'] = source_hash
        report['source_file'] = os.path.basename(input_path)
        report['output_file'] = os.path.basename(output_path)
        output_bytes = output_text.encode('utf-8')
        report['output_sha256'] = hashlib.sha256(output_bytes).hexdigest()
        write_atomic(output_path, output_text)
        write_atomic(report_path, render_translation_json(report))
        return output_path, report_path, report


# ---------------------------------------------------------------- 免费翻译服务
def _env_value(names, environ=None):
    environ = os.environ if environ is None else environ
    for name in names:
        value = (environ.get(name) or '').strip()
        if value:
            return value
    return ''


def api_key_for(provider, environ=None):
    """按服务取 Key；通用别名 AUTOSUBTITLE_API_KEY 对所有服务生效。"""
    preset = PROVIDER_PRESETS.get(provider, {})
    return _env_value([preset.get('key_env', 'DEEPSEEK_API_KEY'),
                       GENERIC_KEY_ENV], environ)


def resolve_provider(preference=None, environ=None):
    """返回 ``(provider, 说明)``。auto：有免费 LLM Key 用智谱，否则零 Key 谷歌档。

    刻意不因「检测到 DEEPSEEK_API_KEY」就回退到付费档：免费源是默认，
    要用 DeepSeek 必须显式指定，避免用户在不知情时产生费用。
    """
    environ = os.environ if environ is None else environ
    pref = (preference or environ.get(PROVIDER_ENV) or DEFAULT_PROVIDER).strip().lower()
    if pref in ('auto', ''):
        if _env_value(['ZHIPU_API_KEY', GENERIC_KEY_ENV], environ):
            return 'zhipu', '检测到智谱免费 Key：使用 GLM-4-Flash（永久免费）'
        return 'google', '未配置智谱 Key：自动降级到零 Key 谷歌翻译（机器直译，质量较低）'
    if pref not in ('deepseek', 'zhipu', 'google'):
        raise ValueError(f'未知翻译服务 {pref!r}；可选 auto / deepseek / zhipu / google')
    return pref, f'显式指定翻译服务：{pref}'


def split_group_translation(whole_zh, fragments):
    """把整句中文按各日语片段长度比例切回 N 段；不丢字、不重排、标点优先。

    切不出 N 个非空段时返回 None，调用方明确回退到逐段独立翻译，绝不把
    整句译文复制到每条短字幕（那正是「错误译文覆盖所有长句」的成因）。
    """
    text = re.sub(r'\\[Nn]', '', whole_zh or '')
    text = re.sub(r'\s+', '', text).strip()
    n = len(fragments or [])
    if n <= 1:
        return [text] if text else None
    if len(text) < n:
        return None
    weights = [max(1, len((frag or '').strip())) for frag in fragments]
    total = sum(weights) or 1
    cuts, acc = [], 0
    for weight in weights[:-1]:
        acc += weight
        cuts.append(int(round(len(text) * acc / total)))
    parts, prev = [], 0
    for index, cut in enumerate(cuts):
        remaining = n - index - 1
        lo = prev + 1
        hi = min(len(text) - remaining, cut + 3)
        cut = min(max(cut, lo), hi)
        best, best_score = cut, None
        for pos in range(lo, hi + 1):
            score = abs(pos - cut)
            if text[pos - 1] in '，。！？；：、,.!?;:':
                score -= 4
            if best_score is None or score < best_score:
                best, best_score = pos, score
        parts.append(text[prev:best])
        prev = best
    parts.append(text[prev:])
    return parts if all(parts) else None


class GoogleTranslateBackend:
    """零 Key 公共翻译端点（Google gtx），免费应急档，构造不联网。

    - 逐句机器直译，没有大模型的上下文理解，质量明显低于 LLM 档；
    - 仍实现 translate_context_batch：先整句翻译 group_ja 再按原文片段
      长度比例切回各 id，尽量保住「整句理解」；切不开就逐段翻译；
    - 国内网络不通时可设 GOOGLE_TRANSLATE_BASE_URL 指向自建兼容端点。
    """

    def __init__(self, base_url=None, timeout=15, source='ja', target='zh-CN'):
        self.base_url = (base_url or os.environ.get(GOOGLE_BASE_ENV)
                         or GOOGLE_DEFAULT_BASE).rstrip('/')
        self.timeout = max(1, int(timeout))
        self.source, self.target = source, target
        self.model, self.effort = 'gtx', None
        # 公共翻译端点没有 LLM 理解能力：story 会被忽略，报告里如实标记。
        self.supports_story = False

    @property
    def report_metadata(self):
        return {
            'backend': 'Google Translate gtx (零 Key)',
            'provider': 'Google Translate',
            'model': 'gtx',
            'api_base': self.base_url,
            'data_flow': 'third_party_api',
            'privacy_notice': GOOGLE_PRIVACY_NOTICE,
            'quality_tier': LITERAL_TIER,
        }

    def _translate_one(self, text):
        if not (text or '').strip():
            return ''
        query = urllib.parse.urlencode({
            'client': 'gtx', 'sl': self.source, 'tl': self.target,
            'dt': 't', 'q': text,
        })
        url = self.base_url + '/translate_a/single?' + query
        request = urllib.request.Request(url, headers={
            'User-Agent': 'AutoSubtitle-M4/1.0',
            'Accept': 'application/json',
        })
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode('utf-8'))
            segments = payload[0]
            if not isinstance(segments, list):
                raise ValueError('公共翻译端点返回结构异常')
            out = ''.join(str(part[0]) for part in segments
                          if isinstance(part, list) and part and part[0])
            if not out.strip():
                raise ValueError('公共翻译端点返回空译文')
            return out
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError,
                json.JSONDecodeError, IndexError, TypeError, ValueError) as exc:
            raise RuntimeError(f'公共翻译端点请求或解析失败: {exc}') from exc

    def translate_batch(self, texts):
        return [self._translate_one(text) for text in texts]

    def translate_context_batch(self, chunks, *, max_chars=6000):
        """整句优先、按 id 回切；任何空译文整体失败，不写半成品。

        该档没有 LLM 理解能力，全片台本被明确忽略（见 supports_story）。
        """
        _, chunks = extract_story(chunks)
        result = {}
        for chunk in chunks or []:
            groups = {}
            for item in chunk.get('items') or []:
                whole = item.get('group_ja')
                if whole and int(item.get('group_size') or 1) > 1:
                    key = (chunk.get('paragraph'), whole, item['group_size'])
                    groups.setdefault(key, []).append(item)
                else:
                    result[item['id']] = self._translate_one(item.get('ja', ''))
            for (_para, whole, _size), members in groups.items():
                members = sorted(members,
                                 key=lambda it: int(it.get('group_index') or 0))
                parts = split_group_translation(
                    self._translate_one(whole), [m.get('ja', '') for m in members])
                if parts is None or len(parts) != len(members):
                    parts = [self._translate_one(m.get('ja', '')) for m in members]
                for item, zh in zip(members, parts):
                    result[item['id']] = zh
        if any(not (value or '').strip() for value in result.values()):
            raise RuntimeError('公共翻译端点返回空译文；已中止，不写半成品')
        return result


def build_backend(provider=None, *, base_url=None, model=None, effort=None,
                  timeout=120, api_key=None, environ=None):
    """按预设构造翻译后端，返回 ``(backend, info)``；不联网、不校验 Key。

    ``auto`` 是默认：优先永久免费的智谱 GLM-4-Flash，缺 Key 时降级到零 Key
    谷歌档。DeepSeek 只能通过显式指定启用，默认绝不产生费用。
    """
    environ = os.environ if environ is None else environ
    name, note = resolve_provider(provider, environ)
    if name == 'google':
        backend = GoogleTranslateBackend(
            base_url=base_url or environ.get(GOOGLE_BASE_ENV),
            timeout=min(timeout, 30))
        return backend, {'provider': name, 'note': note,
                         'quality_tier': LITERAL_TIER}
    preset = PROVIDER_PRESETS[name]
    if name == 'deepseek':
        url_env, model_env, effort_env = ('DEEPSEEK_BASE_URL', 'DEEPSEEK_MODEL',
                                          'DEEPSEEK_EFFORT')
    else:
        url_env, model_env, effort_env = ('TRANSLATION_BASE_URL', 'TRANSLATION_MODEL',
                                          'TRANSLATION_EFFORT')
    resolved_effort = effort if effort is not None else environ.get(effort_env)
    if name == 'deepseek' and not resolved_effort:
        # 与旧 CLI 默认一致：pro + low 是第二十五轮横评选定的档位。
        resolved_effort = 'low'
    backend = DeepSeekBackend(
        api_key=api_key,
        base_url=base_url or environ.get(url_env) or preset['api_base'],
        model=model or environ.get(model_env) or preset['model'],
        timeout=timeout,
        effort=resolved_effort,
        provider=name,
        label=preset['label'],
        key_env=preset['key_env'],
        supports_json_format=preset['json_format'],
        supports_reasoning=preset['reasoning'],
        privacy_notice=preset['privacy_notice'])
    return backend, {'provider': name, 'note': note,
                       'quality_tier': LLM_TIER}
