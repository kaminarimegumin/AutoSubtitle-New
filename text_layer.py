# -*- coding: utf-8 -*-
"""M2 文字层：把 OCR 识别结果按「已验证的时间轴」回填到 Segment。

设计原则：
  1) **不逐帧跑 OCR**。复用一期已经 F1=1.00 的切分结果，每段只取
     frames_per_segment 个代表帧，段内投票出稳定台词。
  2) **默认关闭**（profile 的 ocr.enabled=false），关掉时 engine 行为一字不变。
  3) **不改样式表**。分类结果写进 ASS 的 Actor 列（[标题] / [标签] / [其它] /
     [?]）；独立非对白事件（extra_events）复用段原有样式、只在 Name 列区分，
     样式映射 style_map 留作可选扩展。往 config/*.txt 加样式会让默认路径
     ASS 头部多一行、破坏逐字节一致，所以一律不加。
  4) 本模块只依赖 cv2 + ocr_backend，不 import engine，避免循环依赖。
  5) 文字后处理只做「已观测错误串」的纯字符串替换：不依赖模型、不动时间轴
     / 取色 / 描边，也不纳入 color_signature（旧缓存继续可用）。
  6) 独立事件与复核清单都是**默认关闭的可选开关**，只在 --ocr 分支生效；
     .review.txt 是额外文件，不进 ASS，产物零影响。

分类依据只有 bbox 的 y 与高度，不训练模型：
  - 字幕带内                -> subtitle（对白字幕）
  - 带子上方且字很大        -> title（节目标题 / 大报幕）
  - 带子上方但字小          -> label（能力标签 / 角标 / 台标）
  - 其它                    -> other
"""
from __future__ import annotations

from collections import Counter

import cv2

from ocr_cache import FrameCache
from segment_split import (SPLIT_DEFAULTS, env_enabled as split_env_enabled,
                           merge_adjacent_duplicates, prepare_segments)

DEFAULTS = {
    'enabled': False,
    'frames_per_segment': 2,
    'band_margin': 60,
    'min_confidence': 0.6,
    'title_min_height': 40,
    'min_text_chars': 1,
    'style_map': {},
    'mark_kind': True,
    'mark_low_conf': True,
    'mark_extra_kinds': True,
    'line_group_tol': 50,
    'keep_placeholder_on_empty': True,
    'normalize_text': True,
    # 第十六轮：独立非对白事件 / 低置信复核通道，一律默认关闭
    'extra_events': False,
    'max_extras_per_segment': 4,
    'review_file': False,
    # 第十九轮：字幕带放大预处理（默认关闭）。实测本片 CER 5.41% → 3.78%，
    # 纯 cv2 INTER_CUBIC，不换模型、不引 LLM。多帧投票最多只到 4.86%，
    # 详见 tests/real/m2_preproc_exp.py 与计划书 12.11。
    'zoom_band': False,
    'zoom_band_pad': 80,
    'zoom_band_scale': 2.0,
    # 第二十三轮：中文一律排在原文之外（台词在上、标题在下），间距与行距。
    # 原片字幕是烧录的，ASS 只能叠加；贴着原文字缘会读成重影。
    'cn_gap': 10,
    'cn_line_h': 78,
    # 第三十三轮：段内字幕切换细分。一期的 pHash 切分遇到「同色同字体只换
    # 文字」会漏切，一段横跨多条台词，旧投票模型只留一条文本。这里按逐帧
    # pHash 的稳定显示区间把段切细，每个区间独立出文本；只在 --ocr 且真实
    # OCRBackend 生效，注入 reader 的自测与默认打轴路径都不受影响。
    'segment_split': dict(SPLIT_DEFAULTS),
}

LABELS = {'subtitle': '', 'title': '[标题]', 'label': '[标签]',
          'other': '[其它]'}
EXTRA_LABELS = {'title': '[+标题]', 'label': '[+标签]', 'other': '[+其它]'}
EXTRA_EVENT_LABELS = {'title': '[独立标题]', 'label': '[独立标签]',
                      'other': '[独立其它]'}

# M2 文字后处理：PP-OCRv5 CJK rec 在本片上**已观测**的确定性误识。
# 只登记「整串」，绝不做字符级全局替换 —— よ / つ / 一 / や 在正确日语里
# 本来就存在，全局替换会把已经对的文本改坏。新片源的新误识须经人工 CER
# 抽检确认再往表里加，别凭猜测扩表。
OCR_TEXT_FIXES = (
    ('ちよっと', 'ちょっと'),   # 拗音 ょ 被读成大假名 よ
    ('破つた', '破った'),       # 促音 っ 被读成 つ
    ('なつてる', 'なってる'),   # 同上
    ('ゲ一ム', 'ゲーム'),       # 长音 ー 被读成汉字「一」
    ('じや', 'じゃ'),           # 拗音 ゃ 被读成 や；「じや」连写在日语中不合法
)


def normalize_ocr_text(text, cfg=None):
    """把 OCR 台词里的「小假名 / 长音」确定性误识改回正确写法。

    纯字符串函数：不用 cv2、不依赖 OCR 模型，因此在没拉 165MB 模型的机器上
    也能单测。只在 --ocr 分支被调用（ocr.enabled=false 时 engine 根本不加载
    本模块），ocr.normalize_text=false 可一键退回原文。

    ⚠️ 范围克制：漏字 / 复合错（如 `レべじやいじん` → `レベルじゃないん`）
    不靠规则硬猜，留给下一步的人工 CER 抽检；本轮只修上表登记过的串。
    """
    if not text or not (cfg or {}).get('normalize_text',
                                       DEFAULTS['normalize_text']):
        return text
    for wrong, right in OCR_TEXT_FIXES:
        text = text.replace(wrong, right)
    return text


def extra_box_xyxy(box, zoom=None):
    """OCR 检测框 -> 全帧 (x0, y0, x1, y1)；残缺框返回 None。

    zoom 为 (y_offset, scale)：--ocr-zoom 时 box 是放大图坐标，要换回全帧。
    """
    if not box or len(box) < 4:
        return None
    try:
        x0, y0, x1, y1 = (float(v) for v in box[:4])
    except (TypeError, ValueError):
        return None
    if zoom:
        offset, scale = zoom
        if scale and scale > 0:
            x0, x1 = x0 / scale, x1 / scale
            y0, y1 = y0 / scale + offset, y1 / scale + offset
    return x0, y0, x1, y1


def extra_position_prefix(box, zoom=None, below=False, gap=10.0,
                          stack=0, line_h=78.0, block_bottom=None):
    """独立事件（标题 / 标签 / 效果字）的定位前缀；无框返回空串。

    位置规则（第二十三轮，按参考图定）：
      * 默认放原文**上方**：`\\an2` 底对齐，底边 = 原文顶边 - gap；
      * below=True 放原文**下方**：`\\an8` 顶对齐。标题块两行已经占满橙色框，
        中文只能接在最后一行下面，多行时按 line_h 依次下排（stack）。
    两种都避免压在烧录原文上，颜色另由 e['color'] 照抄原文。
    """
    xy = extra_box_xyxy(box, zoom)
    if xy is None:
        return ''
    x0, y0, x1, y1 = xy
    cx = (x0 + x1) / 2.0
    if below:
        base = y1 if block_bottom is None else float(block_bottom)
        return '{\\an8\\pos(%.0f,%.0f)}' % (cx, base + gap + stack * line_h)
    return '{\\an2\\pos(%.0f,%.0f)}' % (cx, y0 - gap)


def build_extra_events(segments, features, cfg, zoom=None):
    """把每段 ocr_extras 里的标题 / 标签做成独立 ASS 事件（可选、默认关）。

    返回与 engine.events 同构的 (start, end, style, name, text) 列表。
    设计取舍：
      * **不改样式表**：复用该段原有 style，类别靠 Name 列的 [独立标题] 等区分。
        往 config/*.txt 加样式会让默认路径的 ASS 头部多一行，破坏逐字节一致。
      * 时间沿用所在段（非对白文字没有自己的时间轴，别去猜）。
      * 位置：标题类接在标题块下面，其余放原文上方，都不压在原文上。
      * 颜色：优先用 OCR 阶段按各自检测框取到的字心色（e['color']），
        没有才退回该段台词色 —— 标题的白字不会再被台词色染成青绿。
      * 同段同文本去重 + max_extras_per_segment 限量，避免多帧误检刷屏。
    """
    if not cfg.get('extra_events', DEFAULTS['extra_events']):
        return []
    limit = max(0, int(cfg.get('max_extras_per_segment',
                              DEFAULTS['max_extras_per_segment'])))
    if limit == 0:
        return []
    gap = float(cfg.get('cn_gap', DEFAULTS['cn_gap']))
    line_h = float(cfg.get('cn_line_h', DEFAULTS['cn_line_h']))
    pts, count = features.pts, int(features.count)
    out = []
    for seg in segments:
        extras = getattr(seg, 'ocr_extras', None) or []
        if not extras:
            continue
        a = float(pts[seg.start])
        b = float(pts[min(seg.end, count - 1)])
        seen, items = set(), []
        for e in extras:
            text = (e.get('text') or '').strip()
            if not text or text in seen:
                continue
            seen.add(text)
            items.append((e, text))
            if len(items) >= limit:
                break
        # 标题块有多行时统一接在最低一行的下面，避免中文插进原文两行之间
        bottoms = [extra_box_xyxy(e.get('box'), zoom) for e, _ in items
                   if (e.get('kind') or 'other') == 'title']
        bottoms = [v[3] for v in bottoms if v]
        block_bottom = max(bottoms) if bottoms else None
        stack = 0
        for e, text in items:
            kind = e.get('kind') or 'other'
            below = block_bottom is not None and kind == 'title'
            prefix = extra_position_prefix(e.get('box'), zoom, below=below,
                                           gap=gap, stack=stack,
                                           line_h=line_h,
                                           block_bottom=block_bottom)
            if below:
                stack += 1
            out.append((a, b, seg.style,
                        EXTRA_EVENT_LABELS.get(kind,
                                               EXTRA_EVENT_LABELS['other']),
                        prefix + (e.get('color') or seg.color_prefix) + text))
    return out


def render_review_text(report, video_name=''):
    """把 OCR 报告里的「待人工复核」内容渲染成纯文本（不依赖文件 IO）。

    低置信段给出 raw -> 校正后 两列，方便对照 master.ass 直接改；非对白文字
    与校正命中一并列出，作为人工 CER 抽检的底稿。默认不生成，须 --review。
    """
    lines = [
        'AutoSubtitle · OCR 人工复核清单',
        f'片源: {video_name or "(未指定)"}',
        ('段数 %s / 已识别 %s / 低置信 %s / 独立非对白事件 %s'
         % (report.get('segments', 0), report.get('recognized', 0),
            report.get('low_conf', 0), report.get('extra_events', 0))),
        '',
        '【一、低置信段】逐段核对，确认后直接改 xxx.master.ass 的台词列',
    ]
    rows = report.get('low_conf_segments') or []
    if not rows:
        lines.append('  （无）')
    else:
        for r in rows:
            lines.append('  段%02d  %s  score=%.3f  actor=%s' % (
                r.get('segment', 0), r.get('time', ''),
                float(r.get('score', 0)), r.get('actor') or '-'))
            lines.append('    raw : %s' % (r.get('raw') or ''))
            lines.append('    text: %s' % (r.get('text') or ''))
    lines += ['',
              '【二、非对白文字】已标在 Actor 列；extra_events 开启时另出独立 ASS 事件']
    nd = report.get('non_dialog') or []
    if not nd:
        lines.append('  （无）')
    else:
        for e in nd:
            lines.append('  [%-5s] %s' % (e.get('kind', 'other'),
                                          e.get('text', '')))
    lines += ['',
              '【三、文字后处理命中】normalize_text 只在 --ocr 分支生效']
    norm = report.get('normalizations') or []
    if not norm:
        lines.append('  （无）')
    else:
        for n in norm:
            lines.append('  段%02d  %s  ->  %s' % (
                n.get('segment', 0), n.get('raw', ''), n.get('text', '')))
    lines += ['',
              '提示：本清单是人工复核入口，不会自动改文本；漏字 / 复合错一律由人判断，',
              '      别往 OCR_TEXT_FIXES 里凭猜测加规则。']
    return '\n'.join(lines) + '\n'


def classify_rows(rows, band, cfg):
    """把一帧的 OCR 结果分成 (字幕带内, 其它区域)。"""
    margin = float(cfg.get('band_margin', DEFAULTS['band_margin']))
    lo, hi = band[0] - margin, band[1] + margin
    sub, others = [], []
    for r in rows:
        h = r['box'][3] - r['box'][1]
        cy = r['cy']
        if lo <= cy <= hi:
            kind = 'subtitle'
        elif cy < lo and h >= float(cfg.get('title_min_height',
                                            DEFAULTS['title_min_height'])):
            kind = 'title'
        elif cy < lo:
            kind = 'label'
        else:
            kind = 'other'
        (sub if kind == 'subtitle' else others).append((r, kind))
    return sub, others


def frame_candidate(rows, band, cfg):
    """单帧 -> 候选 {text, score, kind, extras, other_kinds}；无文字返回 None。

    字幕带内可能同时落着「台词」和更下方的名牌 / 能力标签（实测第 6 段
    「不知火蛍」+「能力：炎」被拼成一句）。按 y 离带中心的距离取最近的一簇
    作为台词，其余带内文字归入 extras，避免串行。
    """
    sub, others = classify_rows(rows, band, cfg)
    if sub:
        center = (band[0] + band[1]) / 2.0
        tol = float(cfg.get('line_group_tol', 50))
        ranked = sorted(sub, key=lambda x: abs(x[0]['cy'] - center))
        near = abs(ranked[0][0]['cy'] - center)
        group = [x for x in ranked
                 if abs(x[0]['cy'] - center) <= near + tol]
        chosen = {id(r) for r, _ in group}
        others = others + [(r, 'other') for r, _ in ranked
                           if id(r) not in chosen]
        items = sorted(group, key=lambda x: x[0]['box'][0])
        text = ''.join(r['text'] for r, _ in items)
        score = sum(r['score'] for r, _ in items) / len(items)
        kind = 'subtitle'
        # 台词簇的联合 bbox：定位中文时要按原文顶边往上抬，不能再猜样式 MarginV
        box = [min(r['box'][0] for r, _ in items),
               min(r['box'][1] for r, _ in items),
               max(r['box'][2] for r, _ in items),
               max(r['box'][3] for r, _ in items)]
    elif others:
        r, kind = max(others, key=lambda x: (x[0]['score'], len(x[0]['text'])))
        text, score = r['text'], r['score']
        box = list(r['box'])
    else:
        return None
    extras = [{'text': r['text'], 'kind': k, 'score': r['score'],
               'box': r['box']} for r, k in others if k != 'subtitle'][:8]
    # 先留原始识别串（人工 CER 抽检要对比），再做纯字符串校正；
    # 放在「每帧候选」这一步，段内投票自然按校正后的文本对齐。
    return {'text': normalize_ocr_text(text, cfg), 'raw_text': text,
            'score': float(score), 'kind': kind,
            'box': box,
            'extras': extras,
            'other_kinds': sorted({k for _, k in others if k != 'subtitle'})}


def vote_text(candidates, cfg):
    """段内多帧投票：同文本多数胜出，平手取置信度高/文本长者。"""
    min_chars = max(1, int(cfg.get('min_text_chars', DEFAULTS['min_text_chars'])))
    cands = [c for c in candidates
             if c and c['text'] and len(c['text']) >= min_chars]
    if not cands:
        # 短文本保护：min_text_chars 调大、或整段只识别出一两个字符（「え？」）
        # 时，旧逻辑返回 None 会让整条字幕事件凭空消失。这里退回全部非空
        # 候选，仍由投票 / 置信度决定，绝不因为「字少」丢掉一条字幕。
        cands = [c for c in candidates
                 if c and (c.get('text') or '').strip()]
    if not cands:
        return None
    counts = Counter(c['text'] for c in cands)
    top = max(counts.values())
    tied = [c for c in cands if counts[c['text']] == top]
    best = max(tied, key=lambda c: (c['score'], len(c['text'])))
    out = dict(best)
    out['low_conf'] = best['score'] < float(
        cfg.get('min_confidence', DEFAULTS['min_confidence']))
    out['votes'] = top
    # 其它区域文字类别取所有代表帧的并集，单帧漏检不影响整段标注
    out['other_kinds'] = sorted({k for c in cands
                                 for k in c.get('other_kinds', [])})
    return out


def actor_label(kind, low_conf, cfg, other_kinds=None):
    """生成 ASS 的 Actor（Name）列标记，供译者在 Aegisub 里一眼看出类别。"""
    parts = []
    if cfg.get('mark_kind', True) and kind in ('title', 'label', 'other'):
        parts.append(LABELS.get(kind, '[其它]'))
    if cfg.get('mark_extra_kinds', True) and other_kinds:
        for k in other_kinds:
            if k != kind and k in EXTRA_LABELS:
                parts.append(EXTRA_LABELS[k])
    if low_conf and cfg.get('mark_low_conf', True):
        parts.append('[?]')
    return ''.join(parts)


def band_from_profile(profile, resolution):
    """不 import engine，自己按相对坐标算字幕带，避免循环依赖。"""
    w, h = resolution
    rel = profile['roi']['detect']
    vals = [int(round(v * (w if i % 2 == 0 else h))) for i, v in enumerate(rel)]
    return vals[1], vals[3]


class TextLayer:
    def __init__(self, videopath, profile, features, reader=None):
        self.video = videopath
        self.p = profile
        self.cfg = {**DEFAULTS, **(profile.get('ocr') or {})}
        # 独立事件与低置信明细都要按段取逐帧时间戳，必须留住 features；
        # 只存 fps/count 会让 apply() 在 OCR 实片上 AttributeError。
        self.features = features
        self.band = band_from_profile(profile, features.resolution)
        self.fps = float(features.fps or 24.0)
        self.count = int(features.count)
        self._reader = reader
        self._dst_space = None   # 视频色彩空间（懒探测，只给独立事件取色用）
        raw_split = self.cfg.get('segment_split')
        self._split_cfg = {**SPLIT_DEFAULTS,
                           **(raw_split if isinstance(raw_split, dict) else {})}

    def _frames_for(self, seg):
        rep = getattr(seg, 'ocr_rep_frame', None)
        if rep is not None:
            # 细分块内画面稳定：默认只取锚点内一帧，多帧只是可选的投票余量
            n = max(1, int(self._split_cfg.get('frames_per_block', 1)))
            if n == 1:
                return [max(0, min(self.count - 1, rep))]
            step = max(1, (seg.end - seg.start) // (n + 1))
            return sorted({max(seg.start, min(seg.end - 1,
                            rep + (j - (n - 1) // 2) * step))
                           for j in range(n)})
        n = max(1, int(self.cfg['frames_per_segment']))
        length = max(1, seg.end - seg.start)
        if length <= n:
            # 短时长字幕逐帧取样：等分采样很容易只落在淡入 / 淡出帧上，
            # 导致 OCR 读不到文字，进而整段文本被判空。
            picks = list(range(seg.start, seg.end))
        elif n == 1:
            picks = [seg.start + length // 2]
        else:
            picks = [int(seg.start + length * (k + 1) / (n + 1))
                     for k in range(n)]
        seen, out = set(), []
        for p in picks:
            p = max(0, min(self.count - 1, p))
            if p not in seen:
                seen.add(p)
                out.append(p)
        return out

    def _prepare_frame(self, frame):
        """可选：只裁字幕带放大后送 OCR（默认关闭时原帧原样返回）。

        第十九轮实测：本片把字幕带 2× 放大能把 CER 从 5.41% 降到 3.78%
        （补回长音与整句漏字），比加帧投票有效得多。放大后检测框坐标整体
        缩放，因此 band 必须同步换算；同时记录 (y1, scale) 供
        build_extra_events 把 extras 的 box 换回全帧坐标。

        这是**纯预处理**：不改模型、不改后处理、不改时间轴 / 取色 / 描边。
        """
        self._zoom_transform = None
        if not self.cfg.get('zoom_band', DEFAULTS['zoom_band']):
            return frame, self.band
        pad = max(0, int(self.cfg.get('zoom_band_pad',
                                      DEFAULTS['zoom_band_pad'])))
        scale = float(self.cfg.get('zoom_band_scale',
                                   DEFAULTS['zoom_band_scale']))
        if scale <= 0:
            return frame, self.band
        y1 = max(0, int(self.band[0]) - pad)
        y2 = min(frame.shape[0], int(self.band[1]) + pad)
        big = cv2.resize(frame[y1:y2, :, :], None, fx=scale, fy=scale,
                         interpolation=cv2.INTER_CUBIC)
        band = ((self.band[0] - y1) * scale, (self.band[1] - y1) * scale)
        self._zoom_transform = (y1, scale)
        return big, band

    def _sample_extra_colors(self, frames, extras):
        """按每个独立事件自己的检测框取字心色，让中文与原文同色。

        直接复用 engine 的取色器（白色闭合环 / 细笔画几何），不新增算法。
        **逐帧取、挑笔画像素最多的那一帧**：段尾常有淡出，半透明的标题会
        把颜色混成米白/褐色（实测 t=1.6s 白字取成 #ECDAC4）。
        取不到就留空，build_extra_events 会退回该段台词色。
        """
        from engine import ass_color, foreground_mask, subtitle_colors
        pcfg = ((self.p.get('detect') or {}).get('presence') or {}).get('color')
        ccfg = (self.p.get('speaker') or {}).get('color_extract')
        if not pcfg or not ccfg or not frames:
            return
        if self._dst_space is None:
            try:
                from engine import detect_color_space
                self._dst_space = detect_color_space(
                    self.video, self.p.get('color_space')) or ''
            except Exception:
                self._dst_space = ''
        pad = 4
        for e in extras:
            xy = extra_box_xyxy(e.get('box'))
            if xy is None:
                continue
            best_px, best_core = -1, None
            for frame in frames:
                h, w = frame.shape[:2]
                x0 = max(0, int(round(xy[0])) - pad)
                y0 = max(0, int(round(xy[1])) - pad)
                x1 = min(w, int(round(xy[2])) + pad)
                y1 = min(h, int(round(xy[3])) + pad)
                if x1 - x0 < 8 or y1 - y0 < 8:
                    continue
                crop = frame[y0:y1, x0:x1]
                try:
                    fg = foreground_mask(crop, pcfg)
                    if int(fg.sum()) <= best_px:
                        continue
                    core, _ = subtitle_colors(crop, fg, ccfg,
                                              self._dst_space or None)
                except Exception:
                    continue
                if core is not None:
                    best_px, best_core = int(fg.sum()), core
            if best_core is not None:
                e['color'] = '{\\c' + ass_color(best_core) + '}'

    def apply(self, engine, progress=None, cancel=None):
        """逐段取帧识别并回填；返回统计 report。

        帧级缓存只在真实 OCRBackend 上启用：注入 reader 的单元自测仍按
        旧行为逐帧调用，缓存不会改变它们的调用次数契约。
        """
        injected_reader = self._reader is not None
        thresholds = None
        if self._reader is None:
            from ocr_backend import OCRBackend
            backend = OCRBackend()
            self._reader = backend.read
            thresholds = backend.thresholds
        cache = FrameCache(self.video, self.cfg, self.band, thresholds,
                           enabled=thresholds is not None)
        # 段内细分只在真实 OCR 分支启用：注入 reader 的自测保持旧的取帧
        # 次数契约，默认（无 --ocr）打轴路径完全不经过这里。
        split_on = (not injected_reader and self._split_cfg['enabled']
                    and split_env_enabled()
                    and getattr(self.features, 'hashes', None) is not None)
        split_stats = {'enabled': split_on, 'split_segments': 0,
                       'blocks': 0, 'new_events': 0, 'merged_events': 0}
        if split_on:
            engine.segments, detail = prepare_segments(
                engine.segments, self.features.hashes, self.fps, self.cfg)
            split_stats.update(detail)
        segments = engine.segments
        cap = cv2.VideoCapture(self.video)
        if not cap.isOpened():
            raise IOError(f'无法打开视频: {self.video}')
        kinds, low_conf = Counter(), 0
        normalized = []   # 被校正过的段，留作人工 CER 抽检原料
        low_conf_rows = []  # 低置信段明细，供 .review.txt 人工复核通道
        self.extra_events = []  # 独立非对白事件（默认关闭时恒为空）
        try:
            for k, seg in enumerate(segments, 1):
                if cancel and cancel():
                    from engine import CancelledError
                    raise CancelledError('用户取消')
                cands = []
                zoom_tf = None
                frames_read = []
                for fi in self._frames_for(seg):
                    cap.set(cv2.CAP_PROP_POS_FRAMES, fi)
                    ok, fr = cap.read()
                    if not ok:
                        continue
                    ocr_frame, ocr_band = self._prepare_frame(fr)
                    zoom_tf = self._zoom_transform
                    # 取色跟着「送进 OCR 的那张图」走：--ocr-zoom 时 box 是
                    # 放大图坐标，拿原帧去裁会整个错位。
                    frames_read.append(ocr_frame)
                    rows = cache.get(fi)
                    if rows is None:
                        rows = self._reader(ocr_frame)
                        cache.put(fi, rows)
                    cands.append(frame_candidate(rows, ocr_band, self.cfg))
                    if cancel and cancel():
                        break
                res = vote_text(cands, self.cfg)
                if res:
                    seg.text = res['text']
                    seg.ocr_kind = res['kind']
                    seg.ocr_score = res['score']
                    seg.ocr_low_conf = res['low_conf']
                    seg.actor = actor_label(res['kind'], res['low_conf'],
                                            self.cfg, res.get('other_kinds'))
                    seg.ocr_extras = list(res.get('extras') or [])
                    seg.ocr_box = extra_box_xyxy(res.get('box'), zoom_tf) or ()
                    if seg.ocr_extras:
                        # 标题 / 标签各自取色：照抄原文，别用台词色去染
                        self._sample_extra_colors(frames_read, seg.ocr_extras)
                    if res.get('raw_text') and res['raw_text'] != res['text']:
                        normalized.append({'segment': k,
                                           'raw': res['raw_text'],
                                           'text': res['text']})
                    style_map = self.cfg.get('style_map') or {}
                    if res['kind'] in style_map:
                        seg.style = style_map[res['kind']]
                    kinds[res['kind']] += 1
                    low_conf += int(res['low_conf'])
                    if res['low_conf']:
                        pts = self.features.pts
                        a = float(pts[seg.start])
                        b = float(pts[min(seg.end, self.count - 1)])
                        low_conf_rows.append({
                            'segment': k, 'time': f'{a:.2f}s-{b:.2f}s',
                            'raw': res.get('raw_text', ''),
                            'text': res['text'], 'score': res['score'],
                            'actor': seg.actor,
                        })
                else:
                    seg.ocr_kind = ''
                    seg.ocr_low_conf = False
                    seg.actor = ''
                    seg.ocr_extras = []
                    if not self.cfg.get('keep_placeholder_on_empty', True):
                        seg.text = ''
                if progress:
                    progress(0.92 + 0.06 * k / max(1, len(segments)),
                             f'OCR 文本 {k}/{len(segments)}')
        finally:
            cap.release()
        # 细分后把「同一条台词被切两刀」的相邻重复事件并回去（修过切）
        if split_on and self._split_cfg['merge_duplicates']:
            before = len(engine.segments)
            engine.segments = merge_adjacent_duplicates(
                engine.segments,
                self._split_cfg.get('color_tolerance', 8),
                self._split_cfg.get('merge_similar', True),
                self._split_cfg.get('similarity_ratio', 0.85),
                self._split_cfg.get('similarity_max_extra', 2))
            split_stats['merged_events'] = before - len(engine.segments)
        segments = engine.segments
        non_dialog = {}
        for seg in segments:
            for e in getattr(seg, 'ocr_extras', []) or []:
                non_dialog.setdefault(e['text'], e['kind'])
        self.extra_events = build_extra_events(
            segments, self.features, self.cfg,
            zoom=getattr(self, '_zoom_transform', None))
        return {'segments': len(segments), 'kinds': dict(kinds),
                'low_conf': low_conf,
                'low_conf_segments': low_conf_rows,
                'recognized': sum(kinds.values()),
                'normalizations': normalized,
                'normalized_segments': len(normalized),
                'extra_events': len(self.extra_events),
                'segment_split': split_stats,
                'ocr_cache': cache.stats(),
                'non_dialog': [{'text': t, 'kind': k}
                               for t, k in sorted(non_dialog.items())]}


def apply_text_layer(videopath, profile, engine, features,
                     progress=None, cancel=None):
    """engine.build() 之后调用：回填文本与 Actor 标记，再刷新 events。"""
    layer = TextLayer(videopath, profile, features)
    report = layer.apply(engine, progress=progress, cancel=cancel)
    # 独立非对白事件必须在 refresh_events() 之后追加（它会重建 events）。
    # 默认关闭时 layer.extra_events 恒为空，产物与第十四轮逐字节一致。
    engine.refresh_events()
    if layer.extra_events:
        engine.events.extend(layer.extra_events)
        engine.events.sort(key=lambda e: e[0])
    return report
