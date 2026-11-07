# -*- coding: utf-8 -*-
"""M4 增强：上下文感知翻译 + 断句/换行同步（纯逻辑，不依赖网络与 GUI）。

设计约束（面向分发的通用性）：
  1) 一个 Dialogue 事件 <=> 一条译文，绝不增删事件、绝不改前九列与时间码；
  2) 段落上下文来自**完整字幕条目**（含标题/标签等不翻译行），不是被术语表
     或 ``\\N`` 切碎的片段；跨段落也提供前後各若干条作为场景线索；
  3) 断句行数、每行长度跟随原文行结构与事件时长；不依赖任何具体片源的
     字数、字体或分辨率，全部由参数控制；
  4) 后端只通过注入的 ``context_batch(chunks)`` 回调接入，缺能力可回退。

本模块只 import translation_layer 的纯函数；translation_layer 在实例方法里
延迟 import 本模块，因此没有循环依赖。
"""
from __future__ import annotations

import hashlib
import json
import math
import re

from translation_layer import (normalize_translation, should_translate,
                                split_leading_overrides)

_ASS_BREAK = re.compile(r'\\[Nn]')
_ASS_TIME = re.compile(r'^\s*(\d+):(\d{1,2}):(\d{1,2})(?:[.:](\d{1,3}))?\s*$')
_CUT_PUNCT = '，。！？；：、,.!?;:）」』】》”’…—～·'
_LINE_START_PUNCT = '，。！？；：、,.!?;:）」』】》”’…'

CONTEXT_DEFAULTS = {
    'context_window': 2,       # 段落前後各取几条完整字幕作为上下文
    'paragraph_gap': 2.0,      # 相邻事件间隔超过该秒数视为换段落
    'chunk_size': 12,          # 单次请求的待译条目上限
    'max_chars': 24,           # 每行中文软上限
    'chars_per_second': 0.0,   # >0 时按事件时长收紧每行字数（0=关闭）
    'max_lines': 0,            # 0=自适应（内置安全上限），>0 为硬上限
}

# 画面把一句日语切成多条短字幕时，翻译层要把它们还原成「完整语义句」再译。
# 全部是通用相对判据，不写死任何片源的字数 / 时长 / 字体。
SENTENCE_DEFAULTS = {
    'merge_gap': 0.75,         # 相邻条目间隔超过该秒数即断句（换镜头/换场景）
    'max_group_items': 5,      # 一组最多几条，宁可少并不把多句台词硬塞一句
    'max_group_chars': 40,     # 一组日文原文累计字符上限
}
_SENTENCE_END = '。！？!?…～~'
_EXTRA_MARK = '[独立'
_ASCII_TAG = re.compile(r'[A-Za-z0-9]{1,3}')
# 明确「这句说完了」的日语终助词 / 终止形；只用作断句线索，不改任何译文。
_TERMINAL_ENDINGS = (
    'ぞ', 'よ', 'ね', 'なよ', 'ぜ', 'わ', 'さ', 'かな', 'じゃん', 'だろ',
    'です', 'ます', 'だった', 'たい', 'ない', 'んだ', 'ん', 'だ', 'た',
)
# 明确「还没说完」的助词 / 接续形结尾。
_CONTINUATION_ENDINGS = (
    'と', 'に', 'の', 'は', 'が', 'を', 'も', 'で', 'へ', 'や', 'から',
    'まで', 'より', 'だけ', 'ほど', 'し', 'て', 'ず', 'ながら', 'たら',
    'けど', 'ので', 'のに', 'ため', 'まま', 'そう', 'よう', '以上', '以下',
    'な',                       # 连体形（容易な力）比终助词更常见于被切碎的字幕
)


# ---------------------------------------------------------------- ASS 解析
def parse_ass_time(value: str) -> float:
    """``H:MM:SS.cc`` / ``H:MM:SS.mmm`` -> 秒；非法值返回 0.0（不中断整片）。"""
    match = _ASS_TIME.match(value or '')
    if not match:
        return 0.0
    hour, minute, second, frac = match.groups()
    fraction = 0.0
    if frac:
        fraction = int(frac) / (10.0 ** len(frac))
    try:
        return int(hour) * 3600 + int(minute) * 60 + int(second) + fraction
    except (TypeError, ValueError):
        return 0.0


def collect_dialogue_units(ass_text: str, include_extras: bool = False) -> list[dict]:
    """把 ASS 解析成字幕条目序列；非 Dialogue 行原样留在 ``lines`` 里。

    每个条目都带物理行号、10 列原文、前导覆盖码、时间码和断句行数。
    不翻译的行（占位文本、独立事件）同样入列 —— 它们正是翻译所需的上下文。
    """
    lines = ass_text.splitlines(keepends=True)
    units: list[dict] = []
    for index, raw in enumerate(lines):
        line = raw.rstrip('\r\n')
        if not line.startswith('Dialogue:'):
            continue
        parts = line.split(',', 9)
        if len(parts) != 10:
            raise ValueError(f'第 {index + 1} 行 Dialogue 字段不足 10 列')
        prefix, body = split_leading_overrides(parts[9])
        name = parts[4].strip()
        translate = should_translate(name, body, include_extras)
        if (translate and _EXTRA_MARK in name and
                _ASCII_TAG.fullmatch(body.strip())):
            # 画面上的纯代号标签（PA / K / M）不是语言内容：保留原文，
            # 仍作为上下文提供给模型，避免被当成拟声词误译。
            translate = False
        if translate and re.search(r'\{[^{}]*\}', body):
            raise ValueError(f'第 {index + 1} 行正文含非前导 ASS 覆盖码，'
                             '为避免破坏样式已中止')
        start = parse_ass_time(parts[1])
        end = parse_ass_time(parts[2])
        eol = '\r\n' if raw.endswith('\r\n') else ('\n' if raw.endswith('\n') else '')
        units.append({
            'id': f'L{index}',
            'index': index,
            'eol': eol,
            'parts': parts,
            'prefix': prefix,
            'body': body,
            'name': name,
            'start': start,
            'end': end,
            'duration': max(0.0, end - start),
            'source_lines': _ASS_BREAK.split(body) if body else [''],
            'translate': translate,
        })
    return units


def source_text(unit: dict) -> str:
    """条目完整原文：``\\N`` 保留为断句线索，供模型理解分行。"""
    return unit['body'].strip()


# ---------------------------------------------------------------- 全片上下文
# 翻译任何一句时都能看到整部片子的台词链，而不只是前后各 window 条。
STORY_DEFAULTS = {
    'enabled': True,
    'max_chars': 6000,       # 全片台本超过该字符数则自动改走 LLM 片级梗概
    'summary_chars': 2200,   # 片级梗概的目标字数（软上限）
}


def build_story_script(units: list[dict]) -> dict:
    """把整片 Dialogue 按时间顺序整理成一份全片台本（含不翻译的画面设定行）。

    纯逻辑、确定性、不联网。id 沿用 ASS 物理行号，方便模型定位但不要求输出。
    """
    rows = []
    for unit in units:
        body = source_text(unit)
        if not body:
            continue
        start = (unit['parts'][1] or '').strip()
        name = (unit.get('name') or '').strip()
        label = f'[{name}]' if name else ''
        rows.append(f"{unit['id']}|{start}|{label}{body}")
    text = '\n'.join(rows)
    return {
        'kind': 'full_script',
        'text': text,
        'units': len(rows),
        'chars': len(text),
        'sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
    }


# ---------------------------------------------------------------- 段落上下文
def assign_paragraphs(units: list[dict], gap: float) -> list[int]:
    """按时间断层分段落；重叠或紧邻的事件属于同一段连续台词。"""
    labels: list[int] = []
    paragraph = 0
    previous_end = None
    for unit in units:
        if previous_end is not None and gap > 0 and unit['start'] - previous_end > gap:
            paragraph += 1
        labels.append(paragraph)
        if unit['end'] > 0:
            previous_end = unit['end'] if previous_end is None else max(previous_end, unit['end'])
    return labels


def needs_merge(text: str, next_text: str = '') -> bool:
    """判断这条短字幕是否「还没说完」，需要与下一条还原成整句。

    断句只看通用线索：句末标点、终助词 / 终止形 = 说完；助词 / 接续形 =
    未完；其余极短无标点片段（数词、名词）按未完处理。完全不依赖片源字数、
    字体或分辨率，判不准的片源会保守退化为逐条翻译。

    ``ん`` 既可能结束「～んだ」，也可能是「～んだろう／んでしょう」的前半段。
    只有后一条明确以这些推测表达开头时才越过该终止线索；没有后文时仍保持
    原来的单句判断，避免把普通的下一句也并进来。
    """
    stripped = (text or '').strip()
    if not stripped or stripped[-1] in _SENTENCE_END:
        return False
    following = (next_text or '').strip()
    if (stripped.endswith('ん') and
            following.startswith(('だろう', 'でしょう', 'では', 'じゃ'))):
        return True
    if any(stripped.endswith(word) for word in _TERMINAL_ENDINGS):
        return False
    if any(stripped.endswith(word) for word in _CONTINUATION_ENDINGS):
        return True
    return len(stripped) <= 6


def build_sentence_groups(units: list[dict], targets: list[int], labels: list[int], *,
                          merge_gap: float = 0.75,
                          max_group_items: int = 5,
                          max_group_chars: int = 40) -> list[list[int]]:
    """把被画面切碎的短字幕还原成「完整语义句」组，返回 units 索引分组。

    独立标题 / 标签只单独成组，不参与合并，也**不打断**前后台词的连续性。
    其余断组条件：相邻间隔过大、段落边界、前一句已说完、组内条数或长度达上限。
    """
    max_items = max(1, int(max_group_items))
    max_chars = max(1, int(max_group_chars))
    groups: list[list[int]] = []
    current: list[int] = []
    previous = None
    for target_position, i in enumerate(targets):
        unit = units[i]
        if _EXTRA_MARK in unit['name']:
            # 效果字单独成组；不 flush current、不更新 previous，
            # 这样画面上插进来的标签不会把一句台词切成两半。
            groups.append([i])
            continue
        next_text = ''
        for j in targets[target_position + 1:]:
            if _EXTRA_MARK not in units[j]['name']:
                next_text = source_text(units[j])
                break
        too_far = (previous is not None and merge_gap > 0 and
                   unit['start'] - units[previous]['end'] > merge_gap)
        para_break = previous is not None and labels[i] != labels[previous]
        if previous is not None and current and (too_far or para_break):
            groups.append(current)
            current = []
        current.append(i)
        previous = i
        # 句末标点 / 终助词优先结束整句；长度上限只是安全兜底，
        # 不能把句尾挤到下一组变成孤立短句。
        chars = sum(len(source_text(units[j])) for j in current)
        if (not needs_merge(source_text(unit), next_text) or
                len(current) >= max_items or chars >= max_chars):
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    return groups


def joined_source(units: list[dict], group: list[int]) -> str:
    """组内原文顺序拼接；连续重复（画面过切产生的重复段）只保留一次。"""
    parts: list[str] = []
    for i in group:
        text = source_text(units[i])
        if text and (not parts or parts[-1] != text):
            parts.append(text)
    return ''.join(parts)


def build_context_chunks(units: list[dict], *, window: int = 2,
                         paragraph_gap: float = 2.0,
                         chunk_size: int = 12,
                         sentence_merge: bool = False,
                         merge_gap: float = 0.75,
                         max_group_items: int = 5,
                         max_group_chars: int = 40) -> list[dict]:
    """构造带「完整语义句 + 段落上下文 + 前后条目」的请求块。

    ``before`` / ``after`` 是完整原句（含不翻译的标题/标签），``items`` 才是
    待译目标。开启 ``sentence_merge`` 后，同一句被切成的多条短字幕共享
    ``group_ja``（还原后的整句）、``group_size`` / ``group_index``，模型先整体
    理解整句再按段输出；每个 item 的 id 仍与物理行号一一对应。
    """
    window = max(0, int(window))
    chunk_size = max(1, int(chunk_size))
    labels = assign_paragraphs(units, paragraph_gap)

    def annotated(unit: dict) -> dict:
        return {'text': source_text(unit), 'role': unit['name'] or '对白'}

    targets = [i for i, unit in enumerate(units) if unit['translate']]
    if not targets:
        return []

    groups = (build_sentence_groups(units, targets, labels,
                                    merge_gap=merge_gap,
                                    max_group_items=max_group_items,
                                    max_group_chars=max_group_chars)
              if sentence_merge else [[i] for i in targets])

    # 按「同一段落 + 每 chunk_size 条」把整组打包；一个语义句组绝不被拆散。
    packed: list[list[list[int]]] = []
    current: list[list[int]] = []
    current_paragraph, count = None, 0
    for group in groups:
        para = labels[group[0]]
        if current and (para != current_paragraph or count + len(group) > chunk_size):
            packed.append(current)
            current, count = [], 0
        current_paragraph = para
        current.append(group)
        count += len(group)
    if current:
        packed.append(current)

    chunks: list[dict] = []
    for block in packed:
        flat = [i for group in block for i in group]
        # 效果字组可能先于同段合并组入列，取物理行号的最小/最大才正确
        first, last = min(flat), max(flat)
        para = labels[first]
        before = [annotated(units[j]) for j in range(max(0, first - window), first)]
        after = [annotated(units[j])
                 for j in range(last + 1, min(len(units), last + 1 + window))]
        items = []
        for group in block:
            whole = joined_source(units, group) if sentence_merge else ''
            size = len(group) if sentence_merge else 1
            for position, i in enumerate(group):
                unit = units[i]
                item = {
                    'id': unit['id'],
                    'ja': source_text(unit),
                    'lines': len(unit['source_lines']),
                    'ms': int(round(unit['duration'] * 1000)),
                    # 条目级上下文：同段落内紧邻的完整原句
                    'before': [source_text(units[j])
                               for j in range(max(0, i - window), i)
                               if labels[j] == para],
                    'after': [source_text(units[j])
                              for j in range(i + 1, min(len(units), i + 1 + window))
                              if labels[j] == para],
                }
                if size > 1:
                    item['group_ja'] = whole
                    item['group_size'] = size
                    item['group_index'] = position
                items.append(item)
        chunks.append({
            'paragraph': para,
            'before': before,
            'after': after,
            'items': items,
        })
    return chunks


def expected_ids(chunks: list[dict]) -> list[str]:
    return [item['id'] for chunk in chunks for item in chunk['items']]


def _reject_whole_sentence_copy(translations: dict[str, str],
                                chunks: list[dict] | None) -> None:
    """防止「把整句译文复制到每条短字幕」这种错误覆盖。

    同一 group_ja 且原文互不相同的多条字幕，若译文完全相同，说明模型没有
    按段切分，而是把整句（或同一个错译）塞给了每一条 —— 整体失败，不写半成品。
    """
    if not chunks:
        return
    groups: dict[tuple, list[tuple[str, str]]] = {}
    for chunk in chunks:
        for item in chunk.get('items') or []:
            whole = item.get('group_ja')
            if not whole or int(item.get('group_size') or 1) < 2:
                continue
            key = (chunk.get('paragraph'), whole)
            groups.setdefault(key, []).append((item['id'], item.get('ja', '')))
    for members in groups.values():
        values = [translations.get(ident, '') for ident, _ in members]
        sources = [ja for _, ja in members]
        if len(values) > 1 and len(set(values)) == 1 and len(set(sources)) > 1:
            raise ValueError('同一整句的各段译文完全相同：疑似整句译文覆盖每条短字幕')


def normalize_context_result(raw, wanted: list[str],
                             chunks: list[dict] | None = None) -> dict[str, str]:
    """严格校验后端返回：id 集合一致、译文非空、整句未被整段复制。"""
    expected = list(wanted)
    if isinstance(raw, dict):
        pairs = list(raw.items())
    elif isinstance(raw, (list, tuple)):
        pairs = []
        for entry in raw:
            if not isinstance(entry, dict) or 'id' not in entry or 'zh' not in entry:
                raise ValueError('上下文翻译返回项缺少 id / zh 字段')
            pairs.append((entry['id'], entry['zh']))
    else:
        raise ValueError('上下文翻译返回格式必须是 {id: 译文} 或 [{id, zh}]')
    out: dict[str, str] = {}
    for key, value in pairs:
        if not isinstance(key, str) or key not in expected:
            raise ValueError(f'上下文翻译返回了未知条目 id：{key!r}')
        if key in out:
            raise ValueError(f'上下文翻译返回了重复条目 id：{key}')
        if not isinstance(value, str) or not normalize_translation(value):
            raise ValueError(f'上下文翻译条目 {key} 的译文为空或非字符串')
        out[key] = normalize_translation(value)
    if set(out) != set(expected):
        missing = sorted(set(expected) - set(out))
        raise ValueError(f'上下文翻译返回数量不符：缺少 {missing[:5]}')
    _reject_whole_sentence_copy(out, chunks)
    return out


# ---------------------------------------------------------------- 断句与换行
def flatten_lines(text: str) -> str:
    """把模型可能自带的换行/``\\N`` 摊平，由本模块统一重排（不丢字）。"""
    return _ASS_BREAK.sub('', text or '').replace('\r', '').replace('\n', '').strip()


def _best_cut(text: str, lo: int, hi: int, target: int) -> int:
    """在 [lo, hi] 内选最接近目标的切点，标点后优先，避免标点落在行首。"""
    best, best_score = None, None
    for pos in range(lo, hi + 1):
        if pos <= 0 or pos >= len(text):
            continue
        score = abs(pos - target)
        if text[pos - 1] in _CUT_PUNCT:
            score -= 6
        elif text[pos - 1].isspace():
            score -= 3
        if text[pos] in _LINE_START_PUNCT:
            score += 8
        if best_score is None or score < best_score:
            best, best_score = pos, score
    return best if best is not None else min(max(target, lo), hi)


def _weights_for_lines(source_lines: list[str], count: int) -> list[int]:
    weights = [max(1, len(flatten_lines(s))) for s in source_lines] or [1]
    while len(weights) < count:
        idx = max(range(len(weights)), key=lambda i: weights[i])
        w = weights[idx]
        if w <= 1:
            weights.insert(idx + 1, 1)
        else:
            weights[idx] = (w + 1) // 2
            weights.insert(idx + 1, max(1, w // 2))
    return weights[:count]


def reflow_translation(source_lines: list[str], target_text: str, *,
                       duration: float = 0.0, max_chars: int = 24,
                       chars_per_second: float = 0.0,
                       max_lines: int = 0) -> tuple[str, dict]:
    """让中文断句跟随原句，并受事件时长约束；只改正文里的 ``\\N``。

    - 行数下限 = 原文字幕行数（原文两行，译文就两行，断句结构同步）；
    - 每行目标字数按原文各行长度比例分配（原句变长/变短，译文跟着变）；
    - ``chars_per_second > 0`` 时，短时间轴会收紧每行容量，必要时增加行数，
      但**始终留在同一个 ASS 事件内**，时间码一行不动；
    - 标点处优先断开，字符一个不丢、不重排、不补字。
    """
    text = flatten_lines(target_text)
    if not text:
        return '', {'lines': 0, 'adjusted': False, 'overrun': False}
    src = list(source_lines) or ['']
    base_lines = max(1, len(src))
    cap = max(1, int(max_chars))
    overrun = False
    if chars_per_second > 0 and duration > 0:
        readable = duration * float(chars_per_second)
        overrun = len(text) > readable
        time_cap = max(4, int(readable / base_lines))
        cap = min(cap, time_cap)
    needed = max(1, int(math.ceil(len(text) / cap)))
    n = max(base_lines, needed)
    hard_max = int(max_lines) if max_lines > 0 else max(4, base_lines + 2)
    n = min(n, max(1, hard_max))
    n = min(n, max(1, len(text)))       # 不能切出空行

    weights = _weights_for_lines(src, n)
    total = sum(weights) or 1
    cuts, acc = [], 0
    for w in weights[:-1]:
        acc += w
        cuts.append(int(round(len(text) * acc / total)))

    parts, prev = [], 0
    for i, cut in enumerate(cuts):
        lo = prev + 1
        remaining = n - i - 1
        hi = min(len(text) - remaining, cut + max(2, cap // 2))
        hi = max(lo, hi)
        pos = _best_cut(text, lo, hi, cut)
        parts.append(text[prev:pos])
        prev = pos
    parts.append(text[prev:])
    parts = [p for p in parts if p] or [text]
    return r'\N'.join(parts), {
        'lines': len(parts),
        'adjusted': len(parts) != base_lines,
        'overrun': overrun,
    }


def apply_glossary(text: str, glossary: dict | None) -> str:
    """译文里若残留日文专名，按术语表替换成中文定译（不猜测其它内容）。"""
    for source, target in sorted((glossary or {}).items(),
                                 key=lambda kv: len(kv[0]), reverse=True):
        if source and target and source in text:
            text = text.replace(source, target)
    return text


# ---------------------------------------------------------------- 编排
def translate_master_with_context(ass_text: str, context_batch, *,
                                  glossary: dict | None = None,
                                  max_chars: int = 24,
                                  include_extras: bool = False,
                                  context_window: int = 2,
                                  paragraph_gap: float = 2.0,
                                  chunk_size: int = 12,
                                  chars_per_second: float = 0.0,
                                  max_lines: int = 0,
                                  sentence_merge: bool = True,
                                  merge_gap: float = 0.75,
                                  max_group_items: int = 5,
                                  max_group_chars: int = 40,
                                  story: dict | None = None,
                                  backend_meta: dict | None = None) -> tuple[str, dict]:
    """上下文翻译主入口：只改第 10 列正文，其余字节逐字不变。

    ``story`` 非空时，每个请求块都携带同一份全片台本/片级梗概；后端在请求层
    只发送一份，避免按 chunk 重复放大体积。
    """
    lines = ass_text.splitlines(keepends=True)
    units = collect_dialogue_units(ass_text, include_extras)
    chunks = build_context_chunks(units, window=context_window,
                                  paragraph_gap=paragraph_gap,
                                  chunk_size=chunk_size,
                                  sentence_merge=sentence_merge,
                                  merge_gap=merge_gap,
                                  max_group_items=max_group_items,
                                  max_group_chars=max_group_chars)
    if story:
        for chunk in chunks:
            chunk['story'] = story
    merged_items = sum(1 for chunk in chunks for item in chunk['items']
                       if int(item.get('group_size') or 1) > 1)
    targets = [unit for unit in units if unit['translate']]
    rows = []
    for unit in units:
        if unit['translate']:
            continue
        rows.append({'line': unit['index'] + 1, 'name': unit['name'],
                     'source': unit['body'], 'status': 'skipped'})

    reflowed, overruns, glossary_hits = 0, 0, 0
    if targets:
        raw = context_batch(chunks)
        translations = normalize_context_result(raw, expected_ids(chunks), chunks)
        for unit in targets:
            zh = translations[unit['id']]
            fixed = apply_glossary(zh, glossary or {})
            glossary_hits += int(fixed != zh)
            rendered, info = reflow_translation(
                unit['source_lines'], fixed,
                duration=unit['duration'], max_chars=max_chars,
                chars_per_second=chars_per_second, max_lines=max_lines)
            reflowed += int(info['adjusted'])
            overruns += int(info['overrun'])
            unit['parts'][9] = unit['prefix'] + rendered
            lines[unit['index']] = ','.join(unit['parts']) + unit['eol']
            rows.append({'line': unit['index'] + 1, 'name': unit['name'],
                         'source': unit['body'], 'target': rendered,
                         'status': 'translated'})
    rows.sort(key=lambda row: row['line'])

    meta = dict(backend_meta or {})
    report = {
        'schema': 'autosubtitle.m4.translation.v2',
        'data_flow': meta.get('data_flow', 'injected_backend'),
        'backend': meta.get('backend', 'injected_backend'),
        'read_only_source': True,
        'draft_requires_human_review': True,
        'quality_notice': '自动翻译草稿；短字幕已按完整语义句合并理解后分段输出，'
                          '发布前仍须逐句人工复核。',
        'include_extras': include_extras,
        'max_chars_per_line': max_chars,
        'glossary_sha256': hashlib.sha256(
            json.dumps(glossary or {}, ensure_ascii=False,
                       sort_keys=True, separators=(',', ':'))
            .encode('utf-8')).hexdigest(),
        'dialogues': len(rows),
        'translated': len(targets),
        'skipped': len(rows) - len(targets),
        'glossary_hits': glossary_hits,
        'wrapped': reflowed,
        'context_mode': 'paragraph_window',
        'sentence_merge': sentence_merge,
        'merge_gap': merge_gap,
        'max_group_items': max_group_items,
        'sentence_groups': sum(1 for chunk in chunks
                               for item in chunk['items']
                               if int(item.get('group_size') or 1) > 1
                               and item.get('group_index') == 0),
        'merged_items': merged_items,
        'context_window': context_window,
        'paragraph_gap': paragraph_gap,
        'chunk_size': chunk_size,
        'chars_per_second': chars_per_second,
        'max_lines': max_lines,
        'context_chunks': len(chunks),
        'story_enabled': bool(story),
        'story_mode': story.get('kind', 'off') if story else 'off',
        'story_units': story.get('units', 0) if story else 0,
        'story_chars': story.get('chars', 0) if story else 0,
        'story_sha256': story.get('sha256', '') if story else '',
        'story_injected_chunks': len(chunks) if story else 0,
        'reflowed': reflowed,
        'overrun_rows': overruns,
        'rows': rows,
    }
    for key in ('provider', 'model', 'api_base', 'privacy_notice',
                'reasoning_effort', 'quality_tier', 'story_effective'):
        if key in meta:
            report[key] = meta[key]
    return ''.join(lines), report
