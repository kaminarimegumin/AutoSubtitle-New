# -*- coding: utf-8 -*-
"""从旧版 6 个 autosub 模块中抽取硬编码参数，生成 profiles/*.json。

只作为一次性迁移工具使用；生成后引擎只依赖 profiles/，不再读旧模块。
"""
import ast
import configparser
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG = os.path.join(ROOT, 'config')
OUT = os.path.join(ROOT, 'profiles')
REF_W, REF_H = 1920, 1080


def rel(x1, y1, x2, y2):
    """像素坐标 -> 相对坐标，使引擎支持任意分辨率。"""
    return [round(x1 / REF_W, 6), round(y1 / REF_H, 6),
            round(x2 / REF_W, 6), round(y2 / REF_H, 6)]


def read_colors(ini_name):
    cp = configparser.ConfigParser()
    cp.read(os.path.join(CONFIG, ini_name), encoding='utf-8')
    colors, reserved = {}, {}
    for section in cp.sections():
        item = dict(cp[section])
        if 'filter_lower' in item and 'filter_upper' in item:
            colors[section] = {
                'style': item.get('style', section),
                'lower': [int(v) for v in item['filter_lower'].split(',')],
                'upper': [int(v) for v in item['filter_upper'].split(',')],
                'disabled': cp.getboolean(section, 'disabled') if cp.has_option(section, 'disabled') else False,
            }
        else:
            reserved[section] = item.get('style', section)
    return colors, reserved


def seconds_from(node):
    """frames_to_timecode(frame_rate, begin_frame_num + (X * frame_rate)) -> X"""
    if not isinstance(node, ast.Call):
        return 0.0
    arg = node.args[1] if len(node.args) > 1 else None
    if isinstance(arg, ast.BinOp) and isinstance(arg.right, ast.BinOp):
        const = arg.right.left if isinstance(arg.right.left, ast.Constant) else arg.right.right
        if isinstance(const, ast.Constant):
            return float(const.value)
    if isinstance(arg, ast.BinOp) and isinstance(arg.right, ast.Constant):
        return float(arg.right.value)
    return 0.0


def extract_flag_openings(reserved):
    src = open(os.path.join(ROOT, 'flag.py'), 'r', encoding='utf-8').read()
    tree = ast.parse(src)
    tuples = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Tuple):
            name = node.targets[0].id if isinstance(node.targets[0], ast.Name) else ''
            try:
                tuples[name] = list(ast.literal_eval(node.value))
            except ValueError:
                pass
    order = ['opening_old', 'opening_new', 'opening_3_long', 'opening_3_short']
    names = ['远古OP', '旧OP', '新OP-长', '新OP-短']

    scripts = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == 'add_op':
            for match in node.body:
                if not isinstance(match, ast.Match):
                    continue
                for case in match.cases:
                    pat = case.pattern
                    if not isinstance(pat, ast.MatchValue) or not isinstance(pat.value, ast.Constant):
                        continue
                    idx = int(pat.value.value)
                    lines = []
                    for stmt in ast.walk(ast.Module(body=case.body, type_ignores=[])):
                        if not (isinstance(stmt, ast.Call) and getattr(stmt.func, 'id', '') == 'add_sub'):
                            continue
                        if len(stmt.args) < 4:
                            continue
                        text = ast.literal_eval(stmt.args[0])
                        role = ast.literal_eval(stmt.args[3])
                        lines.append({
                            'text': text,
                            'start': seconds_from(stmt.args[1]),
                            'end': seconds_from(stmt.args[2]),
                            'style': reserved.get(role, role),
                        })
                    scripts[idx] = lines

    result = []
    for idx, key in enumerate(order):
        h, skip, _lines = tuples[key]
        result.append({
            'name': names[idx],
            'hash': h,
            'skip_frames': skip,
            'match_threshold': 10,
            'script': scripts.get(idx, []),
        })
    return result


def base(key, display, style_file, detect_roi, speaker_roi, phash_thr,
         color_ini=None, switch_roi=None, transition=None, op_mode=None):
    colors, reserved = read_colors(color_ini) if color_ini else ({}, {})
    p = {
        'key': key,
        'display_name': display,
        'style_file': 'config/' + style_file,
        'reference_resolution': [REF_W, REF_H],
        'roi': {'detect': rel(*detect_roi), 'speaker': rel(*speaker_roi)},
        'detect': {
            'method': 'hybrid',
            'phash_threshold': phash_thr,
            'stable_threshold': 6,
            'stable_hold_frames': 3,
            'min_gap': {'fps_ratio': 0.5, 'offset_frames': -5},
            'presence': {
                'tophat_kernel': 15,
                'response_threshold': 24,
                'on_level': 0.55,
                'off_level': 0.35,
                'min_hold_frames': 3,
                'merge_gap_frames': 2,
            },
        },
        'speaker': {
            'mode': 'colors' if color_ini else 'fixed',
            'fixed_style': None if color_ini else '正文',
            'sample_stride': 2,
            'max_samples': 24,
            'min_rate': 0.2,
            'min_confidence': 0.6,
            'colors': colors,
            'reserved': reserved,
        },
        'special': {},
    }
    if switch_roi:
        p['roi']['switch'] = rel(*switch_roi)
    if transition:
        p['special']['transition'] = transition
    if op_mode:
        p['special']['opening_mode'] = op_mode
    return p


def build():
    profiles = {}

    flag = base('flag', '全力回避Flag酱', 'flag.txt',
                (810, 950, 910, 1045), (800, 940, 1100, 1040), 13,
                color_ini='flag_config.ini', switch_roi=(300, 800, 1620, 900),
                transition={
                    'hash': '1100000001000000000000001000001010100000100001010100010101000101',
                    'match_threshold': 10,
                    'start_offset': {'fps_ratio': 0.1, 'offset_frames': -3},
                    'style': flag_trans_style(),
                },
                op_mode='by_index')
    flag['speaker']['narrator'] = {'lower': [0, 0, 225], 'upper': [175, 5, 255], 'min_rate': 25}
    flag['special']['openings'] = extract_flag_openings(flag['speaker']['reserved'])
    profiles['flag'] = flag

    profiles['wsw'] = base('wsw', '混血万事屋', 'mixed.txt',
                           (910, 990, 1100, 1050), (910, 980, 1100, 1050), 16,
                           color_ini='mixed_config.ini', switch_roi=(360, 940, 1540, 1060),
                           transition={
                               'hash': '1000110001011000111100100000000000000000000000000000000000000000',
                               'match_threshold': 5,
                               'start_offset': {'fps_ratio': 0.1, 'offset_frames': 5},
                               'style': mixed_trans_style(),
                           })

    profiles['hn_white'] = base('hn_white', 'HundredNote 白字版', 'hn_white.txt',
                                (910, 990, 1100, 1050), (910, 980, 1100, 1050), 16)
    profiles['hn_color'] = base('hn_color', 'HundredNote 彩色版', 'hn_color.txt',
                                (910, 950, 1100, 1050), (910, 980, 1100, 1050), 16,
                                color_ini='hn_color_config.ini')
    profiles['hn_game'] = base('hn_game', 'HundredNote Game', 'hn_game.txt',
                               (150, 840, 350, 910), (150, 840, 350, 910), 16)
    profiles['parako'] = base('parako', '私立パラの丸高校', 'parako.txt',
                              (810, 950, 910, 1045), (800, 965, 1100, 1040), 13,
                              color_ini='parako_config.ini')

    os.makedirs(OUT, exist_ok=True)
    for key, p in profiles.items():
        path = os.path.join(OUT, key + '.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(p, f, ensure_ascii=False, indent=2)
        print(f'{key:10s} colors={len(p["speaker"]["colors"]):2d} '
              f'reserved={len(p["speaker"]["reserved"]):2d} '
              f'openings={len(p["special"].get("openings", []))} -> {path}')


def flag_trans_style():
    cp = configparser.ConfigParser()
    cp.read(os.path.join(CONFIG, 'flag_config.ini'), encoding='utf-8')
    return cp['trans']['style']


def mixed_trans_style():
    cp = configparser.ConfigParser()
    cp.read(os.path.join(CONFIG, 'mixed_config.ini'), encoding='utf-8')
    return cp['Trans']['style']


if __name__ == '__main__':
    build()
