# -*- coding: utf-8 -*-
"""M4：把单层日文 ASS 母版翻成独立中文草稿（默认走免费翻译服务）。

每个翻译请求都附带整片台本（--story-mode full，默认），让模型结合整部视频
理解人物、设定与递进关系；超长片自动改走 LLM 通读全片后的片级梗概
（--story-mode summary）。零 Key 机器直译档没有 LLM 理解能力，会如实标记。

    python tools/translate_master.py input.master.ass
    python tools/translate_master.py input.master.ass --story-mode summary
    python tools/translate_master.py input.master.ass --provider zhipu
    python tools/translate_master.py input.master.ass --provider deepseek

默认 ``--provider auto``：有 ZHIPU_API_KEY 就用永久免费的智谱 GLM-4-Flash，
否则降级到零 Key 谷歌翻译（机器直译、连贯性较弱）。DeepSeek 是显式指定的
付费高质量档，默认绝不产生费用。密钥只读环境变量或源码 .env；台词正文会
发送到所选第三方服务。输出 <输入名>.zh-CN.draft.master.ass + 复核 JSON。
草稿复核后，再用 python tools/embed_outline.py "<草稿母版>" 后嵌入。
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from translation_layer import (DEFAULT_GLOSSARY, EFFORT_LEVELS,  # noqa: E402
                               LITERAL_TIER, MasterTranslator, build_backend)


def load_glossary(path):
    if not path:
        return dict(DEFAULT_GLOSSARY)
    with open(path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    if not isinstance(data, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                             for k, v in data.items()):
        raise ValueError('术语表必须是 {"日语原文": "中文定译"} 的 JSON 对象')
    return data


def main(argv=None):
    from dotenv import load_dotenv
    load_dotenv(os.path.join(ROOT, '.env'))
    ap = argparse.ArgumentParser(description='M4 日译中：独立中文草稿母版（默认免费服务）')
    ap.add_argument('input', help='单层 .master.ass；不要输入已后嵌入的成品')
    ap.add_argument('-o', '--output', help='输出母版；默认 <输入>.zh-CN.draft.master.ass')
    ap.add_argument('--report', help='复核 JSON；默认与输出草稿同名')
    ap.add_argument('--provider',
                    default=os.environ.get('TRANSLATION_PROVIDER', 'auto'),
                    choices=('auto', 'zhipu', 'google', 'deepseek'),
                    help='翻译服务：auto（默认，优先永久免费的智谱 GLM-4-Flash，'
                         '缺 Key 时降级零 Key 谷歌翻译）/ zhipu / google / deepseek')
    ap.add_argument('--base-url', default=os.environ.get('TRANSLATION_BASE_URL'),
                    help='覆盖服务地址；deepseek 档另读 DEEPSEEK_BASE_URL，'
                         'google 档另读 GOOGLE_TRANSLATE_BASE_URL')
    ap.add_argument('--model', default=os.environ.get('TRANSLATION_MODEL'),
                    help='覆盖模型名；deepseek 档另读 DEEPSEEK_MODEL')
    ap.add_argument('--effort', default=os.environ.get('TRANSLATION_EFFORT'),
                    choices=EFFORT_LEVELS,
                    help='思考档位 none/low/high/max，仅 DeepSeek 档有效；默认 low')
    ap.add_argument('--timeout', type=int, default=120, help='单次请求超时秒数，默认 120')
    ap.add_argument('--glossary', help='可选 JSON 术语表；提供后完全替换默认术语表')
    ap.add_argument('--max-chars', type=int, default=24, help='每行中文字符软上限，默认 24')
    ap.add_argument('--include-extras', action='store_true',
                    help='也翻译 Name 含 [独立…] 的标题/标签/效果字；默认跳过')
    ap.add_argument('--context-window', type=int, default=2, metavar='N',
                    help='每条字幕参考前后 N 条完整原文 + 段落上下文；'
                         '0 = 关闭并回退到旧版逐句批量翻译，默认 2')
    ap.add_argument('--paragraph-gap', type=float, default=2.0, metavar='SEC',
                    help='相邻字幕间隔超过该秒数视为换段落，默认 2.0')
    ap.add_argument('--chunk-size', type=int, default=12, metavar='N',
                    help='单次请求的待译条目上限，默认 12')
    ap.add_argument('--chars-per-second', type=float, default=0.0, metavar='CPS',
                    help='>0 时按事件时长收紧每行字数（如 8），'
                         '短句不会塞进读不完的字；0 = 关闭时长约束')
    ap.add_argument('--max-lines', type=int, default=0, metavar='N',
                    help='中文字幕最多 N 行；0 = 按原文行数自适应（默认）')
    ap.add_argument('--no-sentence-merge', dest='sentence_merge',
                    action='store_false',
                    help='关闭「整句合并」：被画面切断的短字幕各自独立翻译（旧行为）')
    ap.add_argument('--merge-gap', type=float, default=0.75, metavar='SEC',
                    help='相邻短字幕间隔超过该秒数即视为两句，默认 0.75')
    ap.add_argument('--max-group-items', type=int, default=5, metavar='N',
                    help='一个完整语义句最多包含几条短字幕，默认 5')
    ap.add_argument('--max-group-chars', type=int, default=40, metavar='N',
                    help='一个完整语义句的日文累计字符上限，默认 40')
    ap.add_argument('--story-mode', choices=('full', 'summary', 'off'),
                    default=os.environ.get('TRANSLATION_STORY_MODE', 'full'),
                    help='全片上下文：full（默认，每个请求都带整片原文台本）/ '
                         'summary（让 LLM 先读完全片归纳片级梗概）/ '
                         'off（回退旧的局部窗口）')
    ap.add_argument('--story-max-chars', type=int, default=6000, metavar='N',
                    help='full 模式台本超过 N 字符自动改走片级梗概，默认 6000')
    ap.add_argument('--story-summary-chars', type=int, default=2200, metavar='N',
                    help='片级梗概目标字数，默认 2200')
    args = ap.parse_args(argv)
    if not args.input.lower().endswith('.master.ass'):
        ap.error('请输入单层 .master.ass，成品请先不要翻译')
    backend, info = build_backend(args.provider, base_url=args.base_url,
                                  model=args.model, effort=args.effort,
                                  timeout=args.timeout)
    print(f"翻译服务：{info['provider']} — {info['note']}")
    layer = MasterTranslator(backend, glossary=load_glossary(args.glossary),
                             max_chars=args.max_chars,
                             include_extras=args.include_extras,
                             context=args.context_window > 0,
                             context_window=max(1, args.context_window),
                             paragraph_gap=args.paragraph_gap,
                             chunk_size=args.chunk_size,
                             chars_per_second=args.chars_per_second,
                             max_lines=args.max_lines,
                             sentence_merge=args.sentence_merge,
                             merge_gap=args.merge_gap,
                             max_group_items=args.max_group_items,
                             max_group_chars=args.max_group_chars,
                             story_mode=args.story_mode,
                             story_max_chars=args.story_max_chars,
                             story_summary_chars=args.story_summary_chars)
    output, report_path, report = layer.run(args.input, args.output, args.report)
    print(f"中文草稿母版: {output}")
    print(f"逐句复核报告: {report_path}")
    print(f"翻译 {report['translated']} 行，跳过 {report['skipped']} 行，"
          f"术语命中 {report['glossary_hits']} 处，同步断句 {report['wrapped']} 行")
    mode = report.get('context_mode', 'flat')
    if mode == 'paragraph_window':
        print(f"上下文：前后各 {report['context_window']} 条 + 段落分块 "
              f"{report['context_chunks']} 组，超时容量提示 {report['overrun_rows']} 行")
        if report.get('sentence_merge'):
            print(f"整句合并：{report['sentence_groups']} 组 / "
                  f"{report['merged_items']} 条短字幕已按完整语义句理解后分段输出")
        else:
            print('整句合并：已关闭（短字幕逐条独立翻译）')
    else:
        print('上下文：已关闭（旧版逐句批量翻译）')
    print(f"模型 {backend.model}，质量档 {info['quality_tier']}")
    story_mode = report.get('story_mode', 'off')
    if story_mode != 'off':
        print(f"全片上下文：{story_mode} / {report.get('story_units', 0)} 条 / "
              f"{report.get('story_chars', 0)} 字符，注入 "
              f"{report.get('story_injected_chunks', 0)} 个请求块")
        if report.get('story_effective') is False:
            print('提示：零 Key 机器直译档没有 LLM 理解能力，全片台本被忽略；'
                  '配置 ZHIPU_API_KEY 或显式 --provider deepseek 才能结合全片理解。')
    if getattr(backend, 'effort', None):
        print(f"思考档位 {backend.effort}")
    print('数据流向：仅台词正文发送到所选翻译服务；密钥不写入产物；必须逐句人工复核')
    if info['quality_tier'] == LITERAL_TIER:
        print('提示：当前是零 Key 机器直译档，前后文连贯性明显弱于大模型；'
              '配置 ZHIPU_API_KEY 即可切到永久免费的智谱 GLM-4-Flash。'
              '谷歌端点在国内网络可能不可达，可用 --base-url 指向兼容端点。')
    print(f'复核后可后嵌入: python tools/embed_outline.py "{output}"')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
