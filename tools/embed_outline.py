# -*- coding: utf-8 -*-
"""把「单层母版」批量嵌入边框层 —— 灰风字幕组 multiborder.lua 的离线等价实现。

参考：D:/Aegisub/aegisub-portable/automation/autoload/multiborder.lua（v2.0，NoiR）
样式命名规则：<样式名>#<组>#<层数> 或 <样式名>#<层数>
  #1 = 顶层字幕（翻译只改这一行），#2 / #3… = 由内到外的边框层。

用法：
    python tools/embed_outline.py 视频.master.ass             # -> 视频.ass
    python tools/embed_outline.py 视频.master.ass -o 成品.ass
    python tools/embed_outline.py 视频.master.ass --inplace
    python tools/embed_outline.py 视频.master.ass --check     # 只报告，不写文件

也可以直接在 Aegisub 里打开母版、运行宏「灰风字幕组/多边框 v2.0」，
效果一致；本脚本用于不开 Aegisub 的批量/自动化场景，且重复运行不会重复叠加。
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from engine import embed_outline, write_atomic  # noqa: E402


def count_dialogue(text: str) -> int:
    return sum(1 for line in text.splitlines() if line.startswith('Dialogue:'))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description='按样式层数批量嵌入边框层（等价于 Aegisub 宏「灰风字幕组/多边框 v2.0」）')
    ap.add_argument('input', help='单层母版 ASS 路径')
    ap.add_argument('-o', '--output', help='成品 ASS 路径，默认由 xxx.master.ass 推出 xxx.ass')
    ap.add_argument('--inplace', action='store_true', help='直接覆盖输入文件')
    ap.add_argument('--check', action='store_true', help='只报告会新增多少行，不写文件')
    args = ap.parse_args(argv)

    src = os.path.abspath(args.input)
    if not os.path.isfile(src):
        print(f'找不到输入文件：{src}', file=sys.stderr)
        return 2
    with open(src, 'r', encoding='utf-8-sig') as f:
        text = f.read().replace('\r\n', '\n')
    try:
        out = embed_outline(text)
    except ValueError as e:
        print(f'样式命名有问题：{e}', file=sys.stderr)
        return 1

    before, after = count_dialogue(text), count_dialogue(out)
    if after == before:
        print('未新增边框行：可能是样式名不符合 <样式名>#<组>#<层数> 规范、'
              '同组缺少 #1 根样式，或该文件已经是成品。')
    else:
        print(f'{os.path.basename(src)}: {before} 行 -> {after} 行'
              f'（新增 {after - before} 条边框层）')
    if args.check:
        return 0

    if args.inplace:
        dst = src
    elif args.output:
        dst = os.path.abspath(args.output)
    else:
        stem = src[:-4] if src.lower().endswith('.ass') else src
        if stem.endswith('.master'):
            stem = stem[:-7]
        dst = stem + '.ass'
    write_atomic(dst, out)
    print(f'已写入: {dst}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
