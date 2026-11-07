# -*- coding: utf-8 -*-
"""AutoSubtitle 改进版引擎：单引擎 + profile 驱动、可重入、可缓存特征。

与旧版的差别：
  1. 所有状态封装在 TimelineEngine / FrameFeatures 实例里，无模块级可变全局，可连续处理多个视频。
  2. ROI 使用相对坐标，支持任意分辨率。
  3. 检测从「相邻帧 pHash 差异」升级为「字幕前景存在性（tophat/blackhat + 迟滞双阈值）
     + 段内稳定跳变再切分」，既判字幕有无，也判内容更换。
  4. 说话人由「单帧取最大占比」升级为「区间多帧投票 + 置信度」。
  5. 时间码使用未取整的真实帧率并四舍五入到百分秒，可选读取 PTS 以支持 VFR。
  6. 结果先写临时文件再原子替换；支持取消与进度回调。
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Callable, Iterable

import cv2
import numpy as np

from dynamic_roi import estimate_offsets, shift_box

ROOT = os.path.dirname(os.path.abspath(__file__))
PROFILE_DIR = os.path.join(ROOT, 'profiles')

ProgressCB = Callable[[float, str], None]
CancelCB = Callable[[], bool]


class CancelledError(Exception):
    pass


def load_profile(key: str) -> dict:
    path = os.path.join(PROFILE_DIR, key + '.json')
    if not os.path.isfile(path):
        raise FileNotFoundError(f'未知视频类型: {key}（可用: {", ".join(list_profiles())}）')
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)


def list_profiles() -> list[str]:
    return sorted(p[:-5] for p in os.listdir(PROFILE_DIR) if p.endswith('.json'))


def phash_u64(img: np.ndarray) -> int:
    """与旧版完全一致的 8x8 DCT 感知哈希（INTER_CUBIC、含 DC 项的均值）。

    必须保持一致，否则 profile 里从旧代码抽取的 OP / 转场指纹无法匹配。
    """
    small = cv2.resize(img, (8, 8), interpolation=cv2.INTER_CUBIC)
    if small.ndim == 3:
        small = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    dct = cv2.dct(small.astype(np.float32))[:8, :8]
    avg = dct.mean()
    bits = 0
    for v in dct.flatten():
        bits = (bits << 1) | (1 if v > avg else 0)
    return bits


def hash_from_str(s: str) -> int:
    return int(s, 2)


def popcount(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def roi_abs(frame_shape, relative) -> tuple[int, int, int, int]:
    h, w = frame_shape[:2]
    x1, y1, x2, y2 = [int(round(v * (w if i % 2 == 0 else h))) for i, v in enumerate(relative)]
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(w, x2), min(h, y2)
    if x2 <= x1 or y2 <= y1:
        raise ValueError(f'字幕区域为空，请检查 profile 的 roi 配置: {(x1, y1, x2, y2)}')
    return x1, y1, x2, y2


def crop(frame, box):
    x1, y1, x2, y2 = box
    return frame[y1:y2, x1:x2]


def presence_score(roi: np.ndarray, kernel: int, threshold: int) -> float:
    """字幕是细小的高对比笔画：tophat/blackhat 响应面积即「文字存在感」。"""
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (kernel, kernel))
    top = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, k)
    black = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, k)
    resp = cv2.max(top, black)
    mask = cv2.threshold(resp, threshold, 255, cv2.THRESH_BINARY)[1]
    return float(cv2.countNonZero(mask)) / mask.size


def foreground_mask(roi: np.ndarray, cfg: dict) -> np.ndarray:
    """按 HSV 配色圈出「字幕像素」，而不是背景里所有高对比细节。

    很多片子的字幕是「白字 + 彩色描边」，配色跨整部片子稳定；背景里的浅色纸、
    衣服、肤色则不满足这个组合。规则由 profile 的 presence.color 配置，
    因此新增频道无需改代码。返回的 bool 掩码还能给说话人判定当作用域。
    """
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV) if roi.ndim == 3 else roi
    shape = hsv.shape[:2]
    wr = cfg.get('white')
    white = (cv2.inRange(hsv, np.array(wr['lower'], np.uint8),
                         np.array(wr['upper'], np.uint8)) > 0) if wr else np.zeros(shape, bool)
    accent = np.zeros(shape, bool)
    for r in cfg.get('accent', []):
        accent |= cv2.inRange(hsv, np.array(r['lower'], np.uint8),
                              np.array(r['upper'], np.uint8)) > 0
    k = int(cfg.get('outline_dilate', 0))
    if k > 0 and accent.any():
        # 彩色像素必须紧邻白字，排除背景里孤立的同色块
        near = cv2.dilate(white.astype(np.uint8), np.ones((k, k), np.uint8)) > 0
        accent &= near
    return (white | accent) if cfg.get('include_white', True) else accent


def color_foreground_score(roi: np.ndarray, cfg: dict) -> float:
    mask = foreground_mask(roi, cfg)
    return float(mask.sum()) / mask.size


def foreground_score(roi: np.ndarray, cfg: dict) -> float:
    """字幕存在感统一入口：颜色规则优先，否则回退到灰度形态学。"""
    if cfg.get('mode', 'tophat') == 'color':
        return color_foreground_score(roi, cfg.get('color') or cfg)
    return presence_score(roi, cfg['tophat_kernel'], cfg['response_threshold'])


def enabled_colors(profile) -> list[tuple[str, dict]]:
    return [(k, v) for k, v in profile['speaker']['colors'].items() if not v.get('disabled')]


def color_rates(roi: np.ndarray, colors: list[tuple[str, dict]], narrator: dict | None,
                mask: np.ndarray | None = None):
    """统计各配色的命中率。给了 mask 时只在字幕笔画内统计，分母也是前景像素数，
    避免人物衣服、纸张、桌面的颜色把说话人判定带偏。"""
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    fg = mask if mask is not None else np.ones(hsv.shape[:2], bool)
    total = float(fg.sum()) or 1.0

    def hit(lo, hi) -> float:
        m = cv2.inRange(hsv, np.array(lo, np.uint8), np.array(hi, np.uint8))
        m[~fg] = 0
        return cv2.countNonZero(m) / total * 100.0

    out = [hit(rule['lower'], rule['upper']) for _, rule in colors]
    if narrator:
        out.append(hit(narrator['lower'], narrator['upper']))
    return out


def dominant_bgr(px: np.ndarray, step: int = 12, refine: float = 0.0):
    """量化 BGR 直方图取「众数色」，再在字幕笔画像素里直接取稳健色中心。

    比直接取全局中位数稳得多：当字心色和旁边背景色各占一半时，
    中位数会混出一个原片里根本不存在的中间色，众数则只认笔画本身。

    `refine > 0` 时开启「直接取色」：以最大量化块的中心作种子，把颜色距离
    在 refine 内的**原始笔画像素**全部纳回再取中位数。这样跨在量化块边界上
    的抗锯齿/压缩色散不会被硬边界切掉一半，颜色更接近肉眼看到的笔画平均色；
    同时背景色离种子很远，仍被排除。`refine=0` 保留旧的纯量化众数行为供 A/B。
    """
    if len(px) == 0:
        return None, 0.0
    a = np.asarray(px, np.int32).reshape(-1, 3)
    q = a // step
    keys, inv, counts = np.unique(q, axis=0, return_inverse=True, return_counts=True)
    i = int(np.argmax(counts))
    seed = np.median(a[inv == i], axis=0)
    share = float(counts[i]) / len(a)
    if refine > 0:
        dist = np.linalg.norm(a.astype(float) - seed, axis=1)
        near = a[dist <= refine]
        # 纳入样本不得少于主簇本身，避免半径过小反而丢信息
        if len(near) >= (inv == i).sum():
            return np.median(near, axis=0), float(len(near)) / len(a)
    return seed, share


def _white_ring_stroke(low: np.ndarray, high: np.ndarray, cfg: dict):
    """白色描边闭合成环时，环内孔洞就是字心，环本身就是描边。

    这样字心像素被白色环物理隔开，紧邻字幕的青制服 / 红衣服 / 绿背景
    都进不了样本，从根上消掉「背景色被识别到」。
    """
    wc = cv2.morphologyEx(low * 255, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    contours, hier = cv2.findContours(wc, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    holes = np.zeros(low.shape, np.uint8)
    if hier is not None:
        lo = float(cfg.get('hole_min_area', 8))
        hi = float(cfg.get('hole_max_area', 8000))
        for i, hh in enumerate(hier[0]):
            if hh[3] != -1 and lo <= cv2.contourArea(contours[i]) <= hi:
                cv2.drawContours(holes, contours, i, 255, -1)
    holes = holes > 0
    k = int(cfg.get('ring_dilate', 9))
    ring = ((low > 0) &
            (cv2.dilate(holes.astype(np.uint8), np.ones((k, k), np.uint8)) > 0) &
            ~holes)
    return holes & (high > 0), ring


def _thin_stroke(low: np.ndarray, high: np.ndarray, cfg: dict):
    """回退路径：没有闭合白环时，用形态学 tophat 只留细笔画，再按距离变换
    把「笔画内层」当字心、「笔画外缘」当描边。白字彩边 / 彩字白边都自动适配。
    """
    cand = ((low | high) * 255).astype(np.uint8)
    k = int(cfg.get('tophat_kernel', 25))
    opened = cv2.morphologyEx(cand, cv2.MORPH_OPEN,
                              cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    stroke = (cand > 0) & (opened == 0)
    # 笔画本身就比核还粗时 tophat 会掏空；此时退回全亮掩膜，宁可多算也不漏色
    if stroke.sum() < int(cfg.get('min_pixels', 120)):
        stroke = cand > 0
    dist = cv2.distanceTransform(stroke.astype(np.uint8), cv2.DIST_L2, 5)
    return stroke & (dist >= 2.0), stroke & (dist <= 1.6)


# ---------------------------------------------------------------------------
# 色彩空间：cv2 解码域 -> 播放器显示域
# ---------------------------------------------------------------------------
# cv2.VideoCapture 经 FFmpeg swscale 把 YUV 转 BGR 时默认按 BT.601 矩阵，
# 而 HD 视频普遍标记为 BT.709、播放器也按 BT.709 显示。ASS 字幕由 libass
# 直接在 RGB 空间渲染、不再过 YUV 转换，所以若把 cv2 看到的值原样写进 ASS，
# 字幕会系统性偏色（典型表现：比原片偏绿、偏亮）。取色结果必须换算到显示域。
# 变换在 RGB 域是线性的：RGB_dst = M_dst @ inv(M_src) @ RGB_src；亮度范围因子
# (1.164) 在 src/dst 同一 range 时自动抵消，中性灰（黑/白）保持不变。
_YUV2RGB = {
    'bt601': np.array([[1.164, 0.0, 1.596],
                       [1.164, -0.392, -0.813],
                       [1.164, 2.017, 0.0]]),
    'bt709': np.array([[1.164, 0.0, 1.793],
                       [1.164, -0.213, -0.534],
                       [1.164, 2.115, 0.0]]),
}
_SPACE_MATRIX_CACHE: dict[tuple[str, str], np.ndarray] = {}


def rgb_space_matrix(src: str = 'bt601', dst: str = 'bt709') -> np.ndarray:
    """RGB_src -> RGB_dst 的 3x3 线性变换矩阵。"""
    key = (src, dst)
    if key not in _SPACE_MATRIX_CACHE:
        if src not in _YUV2RGB or dst not in _YUV2RGB:
            return np.eye(3)
        _SPACE_MATRIX_CACHE[key] = _YUV2RGB[dst] @ np.linalg.inv(_YUV2RGB[src])
    return _SPACE_MATRIX_CACHE[key]


def convert_bgr_space(bgr, src: str = 'bt601', dst: str | None = None):
    """把 cv2 解码域的 BGR 换算到播放器显示域；无需转换时原样返回。"""
    if bgr is None or not dst or dst == src or dst not in _YUV2RGB:
        return bgr
    rgb = np.asarray(bgr, dtype=float)[::-1]
    out = rgb_space_matrix(src, dst) @ rgb
    return np.clip(out, 0.0, 255.0)[::-1]


def convert_image_space(img: np.ndarray, src: str = 'bt601',
                        dst: str | None = None) -> np.ndarray:
    """整幅 BGR 图换算到播放器显示域，供「色块 vs 原帧」色卡做公平对比。
    与 convert_bgr_space 共用同一矩阵，单像素结果完全一致。"""
    if not dst or dst == src or dst not in _YUV2RGB:
        return img
    T = rgb_space_matrix(src, dst)
    rgb = np.asarray(img, dtype=np.float32)[..., ::-1]
    out = np.clip(rgb @ T.T, 0.0, 255.0)
    return out[..., ::-1].astype(np.uint8)


def detect_color_space(videopath: str, setting: str = 'auto') -> str:
    """探测视频的 YUV->RGB 矩阵，返回 'bt709' / 'bt601' / ''（不做转换）。

    profile 顶层 `color_space` 可设 auto / bt709 / bt601 / none 强制指定。
    auto 优先读 ffprobe 的 color_space 标记；没有 ffprobe 或无标记时按分辨率推断
    （HD 及以上按 bt709）。返回值始终相对 cv2 的 bt601 解码域而言。
    """
    key = str(setting or 'auto').lower()
    if key == 'none':
        return ''
    if key in _YUV2RGB:
        return key
    probe = shutil.which('ffprobe')
    if probe:
        try:
            r = subprocess.run(
                [probe, '-v', 'error', '-select_streams', 'v:0',
                 '-show_entries', 'stream=color_space,color_primaries,width,height',
                 '-of', 'default=noprint_wrappers=1:nokey=0', videopath],
                capture_output=True, text=True, timeout=10)
            info = dict(line.split('=', 1) for line in r.stdout.splitlines() if '=' in line)
            cs = (info.get('color_space') or info.get('color_primaries') or '').lower()
            if cs.startswith('bt709'):
                return 'bt709'
            if cs.startswith('bt601') or cs.startswith('smpte170'):
                return 'bt601'
            w = int(info.get('width', 0) or 0)
            h = int(info.get('height', 0) or 0)
            return 'bt709' if max(w, h) >= 720 else 'bt601'
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    return 'bt709'   # 无 ffprobe：现代 HD 源默认按 BT.709 处理


def subtitle_colors(roi: np.ndarray, fg: np.ndarray, cfg: dict,
                    dst_space: str | None = None):
    """从字幕笔画里测出「字心色」与「描边色」(BGR)，供中文字幕照抄。

    新版不再假设「白字 + 彩色描边」，也不靠色相猜该不该对调：
      1) 优先找白色描边闭合成的环，环内孔洞 = 字心，环 = 描边（几何定方向）；
      2) 找不到环就回退到细笔画 tophat + 距离变换，内层 = 字心、外缘 = 描边；
      3) 两处都用量化直方图众数取色，避免背景色与笔画色混成中间色。
    `mode: sat` 可切回旧版「低饱和中位数=字心」逻辑做 A/B 对比。
    """
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    _h, s, v = cv2.split(hsv)
    min_px = int(cfg.get('min_pixels', 120))

    def fix(core, outline):
        # 只校正「写进 ASS 的颜色」，不动切点/前景掩码用的 HSV 阈值
        return (convert_bgr_space(core, dst=dst_space),
                convert_bgr_space(outline, dst=dst_space))

    if cfg.get('mode', 'geometry') == 'sat':
        core_m = (fg & (s < int(cfg.get('core_sat_max', 60))) &
                  (v > int(cfg.get('core_val_min', 200))))
        acc_m = (fg & (s >= int(cfg.get('accent_sat_min', 70))) &
                 (v > int(cfg.get('accent_val_min', 120))))

        def med(m):
            px = roi[m]
            if len(px) < min_px:
                return None
            if len(px) > 4000:
                px = px[::max(1, len(px) // 4000)]
            return np.median(px, axis=0)

        return fix(med(core_m), med(acc_m))

    low = ((s < int(cfg.get('white_sat_max', 70))) &
           (v > int(cfg.get('white_val_min', 205)))).astype(np.uint8)
    high = ((s > int(cfg.get('color_sat_min', 55))) &
            (v > int(cfg.get('color_val_min', 120)))).astype(np.uint8)

    fill, ring = _white_ring_stroke(low, high, cfg)
    if fill.sum() >= min_px and ring.sum() >= min_px:
        core_px, outline_px = roi[fill], roi[ring]
    else:
        inner, outer = _thin_stroke(low, high, cfg)
        if inner.sum() < min_px or outer.sum() < min_px:
            return None, None
        core_px, outline_px = roi[inner], roi[outer]

    step = max(4, int(cfg.get('quant_step', 12)))
    refine = float(cfg.get('refine_radius', 0))
    core, _ = dominant_bgr(core_px, step, refine)
    outline, _ = dominant_bgr(outline_px, step, refine)
    if core is None or outline is None:
        return None, None
    # 原片描边若是纯白，采样会带一点抗锯齿偏色；按需吸回纯白
    if cfg.get('snap_white', False):
        b, g, r = (float(x) for x in outline)
        mx, mn = max(b, g, r), min(b, g, r)
        if mx > 235 and (mx - mn) <= 25:
            outline = np.array([255, 255, 255], dtype=float)
    return fix(core, outline)


def color_signature(profile: dict, video_space: str | None = None) -> str:
    """取色配置的指纹。特征缓存里存着每帧颜色，换算法/换色彩空间后旧缓存会
    静默给出错色，用这个签名让 CLI 能识别并拒绝复用过期缓存。"""
    import json
    cfg = profile.get('speaker', {})
    payload = {'mode': cfg.get('mode'),
               'color_stride': cfg.get('color_stride', 1),
               'color_extract': cfg.get('color_extract') or {},
               'color_space': video_space}
    # 动态 ROI 会改变每一帧的裁切位置，取色结果自然不同：启用时把 ROI 配置
    # 纳入指纹，避免拿 fixed 的缓存喂 dynamic。fixed 模式签名保持原样，
    # 旧缓存继续可用。
    roi = profile.get('roi', {})
    if roi.get('mode', 'fixed') == 'dynamic':
        payload['roi'] = {'mode': 'dynamic', 'dynamic': roi.get('dynamic') or {}}
    return json.dumps(payload, sort_keys=True, ensure_ascii=False)


def ass_color(bgr) -> str:
    """ASS 颜色是 &HBBGGRR&，OpenCV 正好是 BGR 顺序。"""
    ch = [max(0, min(255, int(round(float(x))))) for x in bgr]
    return f'&H{ch[0]:02X}{ch[1]:02X}{ch[2]:02X}&'


def color_override(core, accent, cfg: dict) -> str:
    """生成行内颜色覆盖码：\\c 主色(字心)、\\3c 描边色。"""
    parts = []
    if core is not None and cfg.get('emit_core', True):
        parts.append('\\c' + ass_color(core))
    if accent is not None and cfg.get('emit_outline', True):
        parts.append('\\3c' + ass_color(accent))
    return '{' + ''.join(parts) + '}' if parts else ''


def layered_outline(text: str, layers: dict):
    """把单层描边的一行文本拆成「底层粗白边 + 上层细黑边」两条，返回 (下, 上)。

    综艺字幕常见三层结构：彩色字心 -> 深色细内边 -> 白色粗外边。
    ASS 一行只能有一层 ``\\3c``，所以借用两个 Layer 叠加模拟：
      Layer 0 = ``\\bord`` 大 + 白 ``\\3c``（整圈白边）
      Layer 1 = ``\\bord`` 小 + 深色 ``\\3c``（盖住白边内侧，只留外圈白边）
    两行的 ``\\c`` 与文字完全相同，字心重合后仍是原色，取色值不受影响。
    没有 ``\\c`` 覆盖码的行（如 OP 固定文本）返回 None，保持单层原样。
    """
    import re
    m = re.search(r'\\c&H([0-9A-Fa-f]{6})&', text)
    if not m:
        return None
    core = m.group(1)
    plain = re.sub(r'\{[^}]*\}', '', text)
    outer = layers.get('outer_color', '&H00FFFFFF&')
    inner = layers.get('inner_color', '&H00202020&')
    bo = float(layers.get('outer_bord', 11))
    bi = float(layers.get('inner_bord', 4))
    fs = layers.get('font_size')
    fs_tag = f'\\fs{int(fs)}' if fs else ''
    common = f'\\c&H{core}&{fs_tag}'
    lower = f'{{\\bord{bo:g}\\3c{outer}{common}}}{plain}'
    upper = f'{{\\bord{bi:g}\\3c{inner}{common}}}{plain}'
    return lower, upper


# --- 灰风字幕组「多边框」工作流 -------------------------------------------------
# 参考 D:/Aegisub/aegisub-portable/automation/autoload/multiborder.lua (v2.0, NoiR)
# 样式命名：<样式名>#<组>#<层数> 或 <样式名>#<层数>；#1 = 顶层字幕，#2/#3… = 由内到外的边框。
# 生成期只出单层 #1 母版（翻译时一行一句），最后一步再由宏/本函数批量把边框层嵌入。

_STYLE_NAME_RE = re.compile(r'^(.+)#(\d+)$')
_INLINE_OUTLINE_RE = re.compile(
    r'\\(?:3c&H[0-9A-Fa-f]{6}&|bord\d+(?:\.\d+)?|xbord\d+(?:\.\d+)?|'
    r'ybord\d+(?:\.\d+)?|shad\d+(?:\.\d+)?)')


def style_layer_info(name: str):
    """按 multiborder.lua 的命名规范解析样式名，返回 (组名, 层数)；不合规则返回 None。"""
    name = re.sub(r'\s+', '', name or '')
    m = _STYLE_NAME_RE.match(name)
    if not m:
        return None
    stem, layer = m.group(1), int(m.group(2))
    group = stem.rsplit('#', 1)[-1] if '#' in stem else stem
    return group, layer


def master_text(text: str) -> str:
    """母版行内只保留字心色 ``\\c``；描边色/宽度一律交给样式表里的 #1、#2 样式。

    否则 ``\\3c`` 会连 #1 样式的细黑边一起覆盖成白色，边框就白做了。
    """
    def clean(m):
        body = _INLINE_OUTLINE_RE.sub('', m.group(0)[1:-1])
        return '{' + body + '}' if body else ''
    return re.sub(r'\{[^}]*\}', clean, text)


def embed_outline(ass_text: str) -> str:
    """把单层母版批量嵌入边框层，等价于 Aegisub 宏「灰风字幕组/多边框 v2.0」。

    与 Lua 宏一致的规则：
      * 扫描 ``[V4+ Styles]``，按组收集层数 > 1 的边框样式；组内无 #1 根样式则跳过；
      * 同组同层重复直接报错（Lua 宏会中止，避免不可预期的叠加）；
      * 对每个 #1 Dialogue 行做深拷贝，依次套用 #2、#3…，顶层 Layer 抬高、
        边框层由内到外 Layer 递减，插在原行后面；行内 override（含 ``\\c``）原样保留。
    比 Lua 宏多一层保护：已存在同组边框行的句子会跳过，因此可重复运行而不重复叠加。
    """
    lines = ass_text.splitlines(keepends=True)
    groups: dict[str, list[tuple[int, str]]] = {}
    existing: set[tuple[str, str, str]] = set()
    for raw in lines:
        line = raw.rstrip('\r\n')
        if line.startswith('Style:'):
            style_name = line[6:].split(',', 1)[0].strip()
            info = style_layer_info(style_name)
            if info and info[1] > 0:
                groups.setdefault(info[0], []).append((info[1], style_name))
        elif line.startswith('Dialogue:'):
            p = line.split(',', 9)
            if len(p) == 10:
                info = style_layer_info(p[3])
                if info and info[1] > 1:
                    existing.add((p[1], p[2], info[0]))

    frames: dict[str, list[str]] = {}
    for group, entries in groups.items():
        if not any(layer == 1 for layer, _ in entries):
            continue
        borders = sorted((e for e in entries if e[0] > 1), key=lambda x: x[0])
        seen: set[int] = set()
        for layer, style in borders:
            if layer in seen:
                raise ValueError(f'样式组「{group}」存在同层重复边框（层数 {layer}）：'
                                 '请删掉其中一个，或改成不同层数')
            seen.add(layer)
        if borders:
            frames[group] = [style for _, style in borders]
    if not frames:
        return ass_text

    out: list[str] = []
    for raw in lines:
        line = raw.rstrip('\r\n')
        eol = raw[len(line):]
        out.append(raw)
        if not line.startswith('Dialogue:'):
            continue
        parts = line.split(',', 9)
        if len(parts) < 10:
            continue
        info = style_layer_info(parts[3])
        if not info or info[1] != 1 or info[0] not in frames:
            continue
        if (parts[1], parts[2], info[0]) in existing:
            continue
        border_styles = frames[info[0]]
        count = len(border_styles) + 1
        try:
            base_layer = int(parts[0][len('Dialogue:'):].strip())
        except ValueError:
            base_layer = 0
        parts[0] = f'Dialogue: {base_layer + count - 1}'
        out[-1] = ','.join(parts) + eol
        for j, style in enumerate(border_styles, start=2):
            clone = list(parts)
            clone[3] = style
            clone[0] = f'Dialogue: {count - j}'
            out.append(','.join(clone) + eol)
    return ''.join(out)


@dataclass
class FrameFeatures:
    presence: np.ndarray      # (n,) 字幕前景响应比例
    hashes: np.ndarray        # (n,) 检测区 pHash
    full_hashes: np.ndarray   # (n,) 全帧 pHash，仅 OP 需要
    switch_hashes: np.ndarray # (n,) 转场区 pHash
    rates: np.ndarray         # (n, n_colors[+1]) 采样帧的颜色占比
    sampled: np.ndarray       # (n,) 是否采样了颜色
    pts: np.ndarray           # (n,) 每帧时间（秒）
    fps: float
    resolution: tuple[int, int]
    core_bgr: np.ndarray | None = None    # (n,3) 每帧字幕字心中位色(BGR)，-1 表示无效帧
    accent_bgr: np.ndarray | None = None  # (n,3) 每帧描边中位色(BGR)
    color_sig: str = ''                  # 生成这些颜色时的取色配置指纹

    @property
    def count(self) -> int:
        return len(self.presence)

    def save(self, path: str):
        d = dict(presence=self.presence, hashes=self.hashes,
                 full_hashes=self.full_hashes, switch_hashes=self.switch_hashes,
                 rates=self.rates, sampled=self.sampled, pts=self.pts,
                 fps=np.array(self.fps), resolution=np.array(self.resolution),
                 color_sig=np.array(self.color_sig))
        if self.core_bgr is not None:
            d['core_bgr'] = self.core_bgr
            d['accent_bgr'] = self.accent_bgr
        np.savez_compressed(path, **d)

    @classmethod
    def load(cls, path: str):
        d = np.load(path)
        n = len(d['presence'])
        # 旧缓存没有颜色通道时填 -1，sample_color 模式会安静地跳过着色
        core = d['core_bgr'] if 'core_bgr' in d else np.full((n, 3), -1, np.float32)
        accent = d['accent_bgr'] if 'accent_bgr' in d else np.full((n, 3), -1, np.float32)
        sig = str(d['color_sig']) if 'color_sig' in d else ''
        return cls(presence=d['presence'], hashes=d['hashes'], full_hashes=d['full_hashes'],
                   switch_hashes=d['switch_hashes'], rates=d['rates'], sampled=d['sampled'],
                   pts=d['pts'], fps=float(d['fps']),
                   resolution=tuple(int(x) for x in d['resolution']),
                   core_bgr=core, accent_bgr=accent, color_sig=sig)


def extract_features(videopath: str, profile: dict, *, use_pts: bool = False,
                     progress: ProgressCB | None = None, cancel: CancelCB | None = None,
                     op_scan_seconds: float = 180.0) -> FrameFeatures:
    cap = cv2.VideoCapture(videopath)
    if not cap.isOpened():
        raise IOError(f'无法打开视频: {videopath}')

    fps = float(cap.get(cv2.CAP_PROP_FPS))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    if not fps or fps <= 0 or math.isnan(fps):
        fps = 30.0

    ret, first = cap.read()
    if not ret:
        cap.release()
        raise IOError(f'视频没有可读帧: {videopath}')
    h, w = first.shape[:2]
    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)

    detect_box = roi_abs(first.shape, profile['roi']['detect'])
    speaker_box = roi_abs(first.shape, profile['roi']['speaker'])
    switch_box = roi_abs(first.shape, profile['roi']['switch']) if 'switch' in profile['roi'] else None
    has_opening = bool(profile['special'].get('openings'))
    has_switch = switch_box is not None and 'transition' in profile['special']
    op_limit = int(fps * op_scan_seconds)

    cfg = profile['detect']['presence']
    spk = profile['speaker']
    colors = enabled_colors(profile)
    narrator = spk.get('narrator')
    stride = max(1, int(spk.get('sample_stride', 2)))
    # 取色要跑轮廓检测，比颜色占比统计贵得多；单独给一个稀疏步长，
    # 切点用的 rates 仍按 sample_stride 逐帧采，不受影响。
    color_stride = max(1, int(spk.get('color_stride', stride)))
    n_rates = len(colors) + (1 if narrator else 0)
    fcfg = cfg.get('color') or cfg
    # 动态字幕带 ROI（可选增强）：只用 HSV 掩码滑窗估计字幕带中心，
    # 逐帧把检测框/取色框整体平移，框高保持不变 —— presence 是「字幕像素
    # 占 ROI 面积」的比例，框高一变迟滞阈值就会全部失准。
    roi_cfg = profile.get('roi', {})
    offsets = None
    if roi_cfg.get('mode', 'fixed') == 'dynamic' and total > 0:
        roi_info: dict = {}
        try:
            offsets = estimate_offsets(
                videopath, first.shape, total, fps,
                fixed_box=detect_box,
                mask_fn=lambda fr: foreground_mask(fr, fcfg),
                config=roi_cfg.get('dynamic'),
                info=roi_info, cancel=cancel)
        except Exception as exc:
            print(f'  动态 ROI 失败，已回退固定 ROI: {exc}', file=sys.stderr)
            offsets = None
        if offsets is not None:
            extra = f"，回退={roi_info['fallback']}" if roi_info.get('fallback') else ''
            print(f"  动态字幕带: 有效样本 {roi_info.get('valid_samples')}/"
                  f"{roi_info.get('sampled')}，偏移 {roi_info.get('offsets_minmax', [0, 0])}"
                  + extra, file=sys.stderr)
    use_fg_mask = (spk.get('mask_mode') == 'foreground'
                   and cfg.get('mode') == 'color'
                   and bool(fcfg.get('white') or fcfg.get('accent')))
    color_mode = spk.get('mode') == 'sample_color'
    ccfg = spk.get('color_extract') or {}
    # 只有取色需要换算到播放器显示域；切点用的 HSV 阈值仍在 cv2 解码域标定
    dst_space = (detect_color_space(videopath, profile.get('color_space'))
                 if color_mode else '')

    presence, hashes, full_hashes, switch_hashes, rates, sampled, pts = [], [], [], [], [], [], []
    core_list, accent_list = [], []
    idx = 0
    try:
        while True:
            if cancel and cancel():
                raise CancelledError('用户取消')
            ret, frame = cap.read()
            if not ret:
                break
            dy = int(offsets[idx]) if offsets is not None and idx < len(offsets) else 0
            dbox = shift_box(detect_box, dy, h) if dy else detect_box
            sbox = shift_box(speaker_box, dy, h) if dy else speaker_box
            droi = crop(frame, dbox)
            presence.append(foreground_score(droi, cfg))
            hashes.append(phash_u64(droi))
            if has_opening and idx < op_limit:
                full_hashes.append(phash_u64(frame))
            else:
                full_hashes.append(0)
            if has_switch:
                switch_hashes.append(phash_u64(crop(frame, switch_box)))
            else:
                switch_hashes.append(0)
            sample_now = idx % stride == 0
            need_rates = sample_now and spk['mode'] in ('colors', 'sample_color') and bool(n_rates)
            need_colors = (sample_now and color_mode and use_fg_mask
                           and idx % color_stride == 0)
            fmask = None
            if need_rates or need_colors:
                sroi = crop(frame, sbox)
                fmask = foreground_mask(sroi, fcfg) if use_fg_mask else None
                if need_rates:
                    rates.append(color_rates(sroi, colors, narrator, mask=fmask))
                    sampled.append(True)
                else:
                    rates.append([0.0] * n_rates if n_rates else [])
                    sampled.append(False)
            else:
                rates.append([0.0] * n_rates if n_rates else [])
                sampled.append(False)
            if need_colors and fmask is not None:
                core, accent = subtitle_colors(sroi, fmask, ccfg, dst_space)
                core_list.append(core if core is not None else [-1, -1, -1])
                accent_list.append(accent if accent is not None else [-1, -1, -1])
            else:
                core_list.append([-1, -1, -1])
                accent_list.append([-1, -1, -1])
            pts.append(float(cap.get(cv2.CAP_PROP_POS_MSEC)) / 1000.0)
            idx += 1
            if progress and idx % 200 == 0:
                frac = idx / total if total else 0.0
                progress(min(0.7, 0.7 * frac), f'解码帧 {idx}/{total or "?"}')
    finally:
        cap.release()

    n = idx
    if n == 0:
        raise IOError('视频没有可读帧')
    pts_arr = np.asarray(pts, dtype=np.float64)
    # PTS 不可用时（全 0 / 非单调）回退到帧号，且保留未取整的真实帧率
    pts_ok = use_pts and np.all(pts_arr > 0) and np.all(np.diff(pts_arr) >= -1e-6)
    if not pts_ok:
        pts_arr = np.arange(n, dtype=np.float64) / fps

    if progress:
        progress(0.7, '特征提取完成')
    return FrameFeatures(
        presence=np.asarray(presence, dtype=np.float32),
        hashes=np.asarray(hashes, dtype=np.uint64),
        full_hashes=np.asarray(full_hashes, dtype=np.uint64),
        switch_hashes=np.asarray(switch_hashes, dtype=np.uint64),
        rates=np.asarray(rates, dtype=np.float32).reshape(n, n_rates) if n_rates else np.zeros((n, 0), np.float32),
        sampled=np.asarray(sampled, dtype=bool),
        pts=pts_arr, fps=fps, resolution=(w, h),
        core_bgr=np.asarray(core_list, dtype=np.float32) if color_mode else None,
        accent_bgr=np.asarray(accent_list, dtype=np.float32) if color_mode else None,
        color_sig=color_signature(profile, dst_space) if color_mode else '',
    )


def _runs(mask: np.ndarray) -> list[tuple[int, int, bool]]:
    out, start, cur = [], 0, bool(mask[0])
    for i in range(1, len(mask)):
        v = bool(mask[i])
        if v != cur:
            out.append((start, i, cur))
            start, cur = i, v
    out.append((start, len(mask), cur))
    return out


@dataclass
class Segment:
    start: int
    end: int
    role: str = 'undefined'
    style: str = ''
    confidence: float = 1.0
    text: str = ''
    color_prefix: str = ''     # ASS 行内颜色覆盖码（sample_color 模式）
    # M2 文字层（可选）：OCR 识别结果与分类标记，默认全为空
    ocr_kind: str = ''
    ocr_score: float = 0.0
    ocr_low_conf: bool = False
    actor: str = ''            # 写进 ASS 的 Name 列，如 [标题] / [?]
    ocr_extras: list = field(default_factory=list)   # 同帧的非对白文字（③ 原料）
    ocr_box: tuple = ()        # 台词簇在全帧坐标下的 bbox，用来把中文抬到原文上方


class TimelineEngine:
    """无全局状态：一个实例可反复 build，用于批量处理与参数实验。"""

    def __init__(self, profile: dict, *, debug_text: bool = False,
                 progress: ProgressCB | None = None, cancel: CancelCB | None = None,
                 op_index: int | None = None):
        self.p = profile
        self.debug_text = debug_text
        self.progress = progress
        self.cancel = cancel
        self.op_index = op_index
        self.features: FrameFeatures | None = None
        self.segments: list[Segment] = []
        self.events: list[tuple[float, float, str, str, str]] = []
        self.op_events: list[tuple[float, float, str, str, str]] = []

    def _style_for(self, role: str) -> str:
        spk = self.p['speaker']
        if spk['mode'] == 'sample_color':
            # 不按人物划分：统一样式，颜色由行内覆盖码逐行决定
            return spk.get('fixed_style') or spk.get('reserved', {}).get('undefined', '未定义')
        if spk['mode'] == 'fixed':
            return spk['fixed_style']
        colors = dict(enabled_colors(self.p))
        if role in colors:
            return colors[role]['style']
        reserved = spk.get('reserved', {})
        return reserved.get(role, reserved.get('undefined', '未定义'))

    def _presence_segments(self, f: FrameFeatures) -> list[tuple[int, int]]:
        cfg = self.p['detect']['presence']
        scores = f.presence
        mode = cfg.get('threshold_mode', 'adaptive')
        if mode == 'ratio':
            # 颜色前景的「无字幕」基线很干净（通常不足峰值的 1/4），
            # 直接按峰值取固定比例最稳：不受句子长短造成的多峰分布影响。
            hi_r = float(np.percentile(scores, 99))
            on_thr = max(1e-6, hi_r * float(cfg.get('peak_ratio', 0.22)))
            off_thr = on_thr * float(cfg.get('off_ratio', 0.6))
            # 短语气词保护：只按峰值比例定熄灭阈值，会把「え？」这种两个字的
            # 短句（前景像素往往只有长句的 1/4）误判成字幕消失，整句被丢掉。
            # 熄灭阈值不得高于「空白基线上方 off_floor_ratio 量程」；用 min
            # 保证只会更不容易熄灭，绝不会把阈值抬高而新增漏检。
            # p2 取干净空白基线（本片空白帧约 7%，短句帧约 2.5% 不会污染它）。
            lo_r = float(np.percentile(scores, 2))
            floor = lo_r + (hi_r - lo_r) * float(cfg.get('off_floor_ratio', 0.08))
            off_thr = min(off_thr, floor)
        elif mode == 'otsu':
            # 真正双峰分布的片子可用 Otsu 自动找谷底。
            lo_v = float(np.percentile(scores, 1))
            hi_v = float(np.percentile(scores, 99))
            if hi_v - lo_v < 1e-9:
                on_thr = off_thr = hi_v * 0.5
            else:
                clipped = np.clip(scores, lo_v, hi_v)
                norm = ((clipped - lo_v) / (hi_v - lo_v) * 255).astype(np.uint8).reshape(-1, 1)
                t, _ = cv2.threshold(norm, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
                thr = lo_v + float(t) / 255.0 * (hi_v - lo_v)
                hyst = float(cfg.get('hysteresis', 0.15))
                on_thr, off_thr = thr * (1 + hyst / 2), thr * (1 - hyst / 2)
        else:
            # p20 作为「无字幕」基线、p99 作为「有字幕」峰值：即使字幕只占全片 5% 也能分出来
            lo, hi = float(np.percentile(scores, 20)), float(np.percentile(scores, 99))
            span = hi - lo
            # 峰值上限保护：不同句子字数/亮度差异很大，单靠分位数比例会漏掉短句
            peak_cap = max(0.005, hi * cfg.get('peak_cap', 0.25))
            if span < 0.002:
                on_thr, off_thr = max(hi * 0.5, 0.002), max(hi * 0.3, 0.001)
            else:
                on_thr = min(lo + cfg['on_level'] * span, peak_cap)
                off_thr = min(lo + cfg['off_level'] * span, on_thr * 0.6)
        on = np.zeros(f.count, dtype=bool)
        cur = False
        for i, s in enumerate(scores):
            if not cur and s >= on_thr:
                cur = True
            elif cur and s <= off_thr:
                cur = False
            on[i] = cur
        runs = _runs(on)
        merge_gap = max(1, int(cfg['merge_gap_frames']))
        min_hold = max(1, int(cfg['min_hold_frames']))
        # 合并短暂熄灭（淡出/闪烁），再丢弃过短的亮段
        merged: list[list[int]] = []
        for s, e, v in runs:
            if v:
                if merged and s - merged[-1][1] <= merge_gap:
                    merged[-1][1] = e
                else:
                    merged.append([s, e])
        # 短时长字幕保护：min_hold 原本会把「只有几帧的独立字幕」直接丢掉，
        # 例如一闪而过的「え？」或只显示 2 帧的效果字。判据不写死任何片源：
        #   1) 段内前景峰值达到全片峰值的一定比例 -> 排除压缩噪声 / 闪烁；
        #   2) 该亮段两侧存在超过 merge_gap 的空白 -> 说明是独立字幕而非
        #      同一句的抖动（merge 阶段已合并近距离亮段，这里再确认边界）；
        #   3) 长度不低于 min_short_frames（默认 1 帧，时间戳仍合法）。
        # 关掉保护时行为与旧版完全一致：只保留 >= min_hold 的亮段。
        short_cfg = (self.p['detect'].get('short_segments') or
                     cfg.get('short_segments') or {})
        keep_short = bool(short_cfg.get('keep_short_segments', True))
        min_short = max(1, int(short_cfg.get('min_short_frames', 1)))
        peak_ratio = max(0.0, float(short_cfg.get('short_peak_ratio', 0.02)))
        require_gap = bool(short_cfg.get('require_blank_gap', True))
        peak_floor = float(np.percentile(scores, 99)) * peak_ratio
        out: list[tuple[int, int]] = []
        for i, (s, e) in enumerate(merged):
            if e - s >= min_hold:
                out.append((s, e))
                continue
            if not keep_short or e - s < min_short:
                continue
            if peak_ratio > 0 and float(np.max(scores[s:e])) < peak_floor:
                continue
            if require_gap:
                left = merged[i - 1][1] if i > 0 else 0
                right = merged[i + 1][0] if i + 1 < len(merged) else f.count
                if s - left <= merge_gap or right - e <= merge_gap:
                    continue
            out.append((s, e))
        return out

    def _split_by_hash(self, f: FrameFeatures, s: int, e: int) -> list[tuple[int, int]]:
        cfg = self.p['detect']
        thr = int(cfg['phash_threshold'])
        hold = max(1, int(cfg['stable_hold_frames']))
        stable = int(cfg['stable_threshold'])
        cuts = [s]
        i = s + 1
        while i < e:
            if popcount(int(f.hashes[i]), int(f.hashes[i - 1])) >= thr:
                j_limit = min(e, i + 1 + hold)
                stable_after = j_limit > i + 1 and all(
                    popcount(int(f.hashes[j]), int(f.hashes[i])) < stable for j in range(i + 1, j_limit))
                if stable_after:
                    cuts.append(i)
                    i += hold
                    continue
            i += 1
        cuts.append(e)
        return [(cuts[k], cuts[k + 1]) for k in range(len(cuts) - 1) if cuts[k + 1] > cuts[k]]

    def _color_cuts(self, f: FrameFeatures, s: int, e: int) -> list[int]:
        """主色发生「稳定变化」的帧也是换句信号。

        pHash 只看灰度低频，彩色字幕换角色但字形相近时不会变；颜色序列能补上这个盲区。
        """
        spk = self.p['speaker']
        colors = enabled_colors(self.p)
        n = len(colors)
        if spk['mode'] not in ('colors', 'sample_color') or not n or f.rates.shape[1] < n:
            return []
        idxs = np.flatnonzero(f.sampled[s:e]) + s
        if len(idxs) < 5:
            return []
        main = [int(np.argmax(f.rates[i, :n])) if float(f.rates[i, :n].max()) >= spk['min_rate'] else -1
                for i in idxs]
        hold = max(1, int(self.p['detect'].get('color_change_hold', 2)))
        cuts, k = [], 1
        while k + hold < len(main):
            if main[k] != main[k - 1] and main[k] >= 0 and all(x == main[k] for x in main[k:k + hold + 1]):
                cuts.append(int(idxs[k]))
                k += hold + 1
            else:
                k += 1
        return cuts

    def _identify(self, f: FrameFeatures, s: int, e: int) -> tuple[str, float]:
        spk = self.p['speaker']
        if spk['mode'] == 'sample_color':
            return '', 1.0          # 不再按人物/角色命名，Actor 列留空
        if spk['mode'] != 'colors' or f.rates.shape[1] == 0:
            return 'text', 1.0
        idxs = np.flatnonzero(f.sampled[s:e]) + s
        max_samples = int(spk.get('max_samples', 24))
        if len(idxs) > max_samples:
            idxs = idxs[np.linspace(0, len(idxs) - 1, max_samples).astype(int)]
        if not len(idxs):
            return 'undefined', 0.0
        colors = enabled_colors(self.p)
        narrator = spk.get('narrator')
        votes: dict[str, int] = {}
        for i in idxs:
            row = f.rates[i]
            rates = row[:len(colors)]
            best = int(np.argmax(rates)) if len(rates) else -1
            if best < 0 or rates[best] < spk['min_rate']:
                if narrator and len(row) > len(colors) and row[-1] > narrator['min_rate']:
                    role = 'narrator'
                else:
                    role = 'undefined'
            else:
                role = colors[best][0]
            votes[role] = votes.get(role, 0) + 1
        role, cnt = max(votes.items(), key=lambda kv: kv[1])
        conf = cnt / len(idxs)
        if conf < spk.get('min_confidence', 0.6):
            return 'undefined', conf
        return role, conf

    def _sample_colors(self, f: FrameFeatures, s: int, e: int) -> str:
        """整段多帧投票，取字心色/描边色的中位数，生成 ASS 行内覆盖码。"""
        spk = self.p['speaker']
        if spk.get('mode') != 'sample_color' or f.core_bgr is None or f.accent_bgr is None:
            return ''
        # 跳过段首尾的淡入淡出帧，只量稳定显示期间的颜色
        margin = int(spk.get('color_margin_frames', 2))
        idxs = [i for i in range(s + margin, min(e - margin, f.count))
                if f.core_bgr[i, 0] >= 0]
        if not idxs:
            idxs = [i for i in range(s, min(e, f.count)) if f.core_bgr[i, 0] >= 0]
        if not idxs:
            return ''
        max_samples = int(spk.get('max_samples', 24))
        if len(idxs) > max_samples:
            idxs = list(np.asarray(idxs)[np.linspace(0, len(idxs) - 1, max_samples).astype(int)])
        ccfg = spk.get('color_extract') or {}
        # 先四舍五入再取精确众数：ass_color 也用 round，避免 int32 截断带来系统性 -1 偏差
        cores = np.rint(np.asarray([f.core_bgr[i] for i in idxs])).astype(np.int32)
        accents = np.rint(np.asarray(
            [f.accent_bgr[i] for i in idxs if f.accent_bgr[i, 0] >= 0])).astype(np.int32)
        # 帧级也用众数而非中位：万一某帧分割失效取到杂色，不会把整段颜色拖成
        # 一个原片里不存在的折中色（与笔画级取色保持同一套「只认真实色」原则）
        core = dominant_bgr(cores, 1)[0]
        # 描边像素太少的段不强行着色，避免把背景杂色当成描边
        accent = (dominant_bgr(accents, 1)[0]
                  if len(accents) >= max(3, len(idxs) // 4) else None)
        return color_override(core, accent, ccfg)

    def _phash_segments(self, f: FrameFeatures, min_gap: int) -> list[tuple[int, int]]:
        """旧版「相邻帧跳变 + 最小间隔去抖」逻辑，保留为回退路径和对比基线。"""
        thr = int(self.p['detect']['phash_threshold'])
        cuts = [0]
        for i in range(1, f.count):
            if (i - cuts[-1] > min_gap and
                    popcount(int(f.hashes[i]), int(f.hashes[i - 1])) > thr):
                cuts.append(i)
        cuts.append(f.count)
        return [(cuts[k], cuts[k + 1]) for k in range(len(cuts) - 1)
                if cuts[k + 1] - cuts[k] >= min_gap]

    def _build_segments(self, f: FrameFeatures) -> list[Segment]:
        dcfg = self.p['detect']
        min_gap = max(1, int(f.fps * dcfg['min_gap']['fps_ratio'] + dcfg['min_gap']['offset_frames']))
        method = dcfg.get('method', 'hybrid')
        pres = self._presence_segments(f)
        # 每个 presence 亮段都是「前后有明确空白间隔」的独立显示区间。只在
        # 组内部用 min_gap 抑制 hash / 颜色切分产生的碎片，绝不让组边界被
        # 合并或过滤吞掉 —— 短时长字幕漏检的根因就在这里。
        if method == 'phash':
            groups = [self._phash_segments(f, min_gap)]
        elif method == 'presence':
            groups = [[pair] for pair in pres]
        else:
            groups = []
            for s, e in pres:
                inner = [seg[1] for seg in self._split_by_hash(f, s, e)][:-1]
                inner += self._color_cuts(f, s, e)
                bounds = [s] + sorted({c for c in inner if s < c < e}) + [e]
                groups.append([(bounds[k], bounds[k + 1])
                               for k in range(len(bounds) - 1)])

        short_cfg = dcfg.get('short_segments') or {}
        keep_short = bool(short_cfg.get('keep_short_segments', True))
        segs: list[Segment] = []
        for group in groups:
            merged: list[list[int]] = []
            for s, e in group:
                # 只合并「过短的碎片」；紧邻的两段是正常切分结果，不能按间隙合并
                if merged and e - s < min_gap:
                    merged[-1][1] = e
                else:
                    merged.append([s, e])
            for s, e in merged:
                # 整组只有一段 == 一个完整的短显示区间：即使短于 min_gap
                # 也保留成独立事件，时间码仍由 pts 原样给出。
                if e - s >= min_gap or (keep_short and len(group) == 1):
                    segs.append(Segment(s, e))

        for num, seg in enumerate(segs, 1):
            seg.role, seg.confidence = self._identify(f, seg.start, seg.end)
            seg.style = self._style_for(seg.role)
            seg.text = f'示范性字幕{num}' if self.debug_text else ''
            seg.color_prefix = self._sample_colors(f, seg.start, seg.end)
        return segs

    def _apply_transitions(self, f: FrameFeatures):
        tr = self.p['special'].get('transition')
        if not tr or not np.any(f.switch_hashes):
            return
        target = hash_from_str(tr['hash'])
        thr = int(tr['match_threshold'])
        hits = [i for i, h in enumerate(f.switch_hashes)
                if h and popcount(int(h), target) < thr]
        # 连续命中合并为一次转场
        groups: list[int] = []
        for i in hits:
            if not groups or i - groups[-1] > f.fps:
                groups.append(i)
        offset = int(f.fps * tr['start_offset']['fps_ratio']) + tr['start_offset']['offset_frames']
        for frame_no in groups:
            for seg in self.segments:
                if seg.start <= frame_no < seg.end or (seg.start > frame_no and
                                                       seg.start - frame_no < f.fps):
                    seg.role, seg.confidence, seg.style = 'trans', 1.0, tr['style']
                    seg.start = min(seg.end - 1, max(seg.start, seg.start + offset))
                    break

    def _apply_opening(self, f: FrameFeatures) -> list[tuple[float, float, str, str, str]]:
        openings = self.p['special'].get('openings') or []
        if not openings or not np.any(f.full_hashes):
            return []
        candidates = [self.op_index] if self.op_index is not None else range(len(openings))
        best = None  # (汉明距离, OP 序号, 起始帧)
        for oi in candidates:
            target = hash_from_str(openings[oi]['hash'])
            thr = int(openings[oi]['match_threshold'])
            for i, h in enumerate(f.full_hashes):
                if not h:
                    continue
                dist = popcount(int(h), target)
                if dist < thr:
                    if best is None or dist < best[0]:
                        best = (dist, oi, i)
                    break
        if not best:
            return []
        _, oi, start_frame = best
        op = openings[oi]
        end_frame = min(f.count, start_frame + int(op['skip_frames']))
        base_t = float(f.pts[start_frame])
        self.op_hit = {'name': op['name'], 'start_frame': start_frame, 'end_frame': end_frame}
        # 落在 OP 区间内的普通字幕行不再输出
        self.segments = [s for s in self.segments
                         if not (start_frame <= s.start < end_frame or start_frame < s.end <= end_frame)]
        return [(base_t + line['start'], base_t + line['end'], line['style'], 'Opening',
                 line['text']) for line in op['script']]

    def build(self, features: FrameFeatures) -> 'TimelineEngine':
        if self.cancel and self.cancel():
            raise CancelledError('用户取消')
        self.features = features
        self.segments = self._build_segments(features)
        if self.progress:
            self.progress(0.85, f'生成 {len(self.segments)} 个字幕区间')
        self._apply_transitions(features)
        op_events = self._apply_opening(features)
        self.op_events = list(op_events)
        self.refresh_events()
        if self.progress:
            self.progress(0.92, '时间轴构建完成')
        return self

    def _compose_events(self):
        f = self.features
        use_actor = bool(self.p.get('ocr', {}).get('enabled'))
        return [(float(f.pts[s.start]),
                 float(f.pts[min(s.end, f.count - 1)]),
                 s.style,
                 s.actor if use_actor else s.role,
                 self._text_position_prefix(s) + s.color_prefix + s.text)
                for s in self.segments]

    def _text_position_prefix(self, s):
        """把台词摆到烧录原文的**上方**：{\\an2\\pos} 底边 = 原文顶边 - 间距。

        原片字幕是烧在画面里的，ASS 只能叠加；样式 MarginV=565 会让中文底边
        落在 1355，而实测原文字块 1217-1310，两行字缘相压约 14px。这里优先
        用 OCR 量到的台词 bbox 顶边，没跑 OCR 时退回 profile 字幕带上沿。
        """
        w, h = self.features.resolution
        gap = float((self.p.get('ocr') or {}).get('cn_gap', 10))
        box = getattr(s, 'ocr_box', None) or ()
        if len(box) >= 4:
            top = float(box[1])
        else:
            top = float(self.p['roi']['detect'][1]) * h
        y = max(float((self.p.get('ocr') or {}).get('cn_min_y', 90)),
                top - gap)
        return '{\\an2\\pos(%d,%d)}' % (int(round(w / 2.0)), int(round(y)))

    def refresh_events(self):
        """文字层等后处理改写 Segment 后重建 events（OP 事件保持不变）。"""
        self.events = self._compose_events()
        self.events.extend(self.op_events)
        self.events.sort(key=lambda e: e[0])
        return self

    def render(self, videopath: str, master: bool = False) -> str:
        style_path = os.path.join(ROOT, self.p['style_file'])
        with open(style_path, 'r', encoding='utf-8') as f:
            stylecode = f.read()
        head = f"""[Script Info]
Title: AutoSubtitle Aegisub file
ScriptType: v4.00+
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: None
PlayResX: {self.features.resolution[0]}
PlayResY: {self.features.resolution[1]}

[Aegisub Project Garbage]
Audio File: {os.path.abspath(videopath)}
Video File: {os.path.abspath(videopath)}

[V4+ Styles]
{stylecode}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
        layers = self.p.get('speaker', {}).get('outline_layers') or {}
        post = bool(layers.get('enabled')) and layers.get('mode') == 'post'
        master_lines: list[str] = []
        embedded_lines: list[str] = []
        for a, b, style, name, text in self.events:
            stamp = f'{timecode(a)},{timecode(b)},{style},{name},0,0,0,,'
            # 母版：一行一句，行内只留字心色，描边交给 #1 / #2 样式
            master_lines.append(f'Dialogue: 0,{stamp}{master_text(text)}\n')
            # 旧模式：生成期直接把双行展开
            pair = (layered_outline(text, layers)
                    if layers.get('enabled') and not post else None)
            if pair:
                # Layer 数值大的画在上面：0 白边在下、1 黑边+字心在上
                embedded_lines.append(f'Dialogue: 0,{stamp}{pair[0]}\n')
                embedded_lines.append(f'Dialogue: 1,{stamp}{pair[1]}\n')
            else:
                embedded_lines.append(f'Dialogue: 1,{stamp}{text}\n')
        if master:
            return head + ''.join(master_lines)
        if post:
            # 与灰风宏等价的「后嵌入」：母版单行可编辑，成品才展开边框层
            return embed_outline(head + ''.join(master_lines))
        return head + ''.join(embedded_lines)


def timecode(seconds: float) -> str:
    """四舍五入到百分秒，正确处理进位（旧版用 int 截断，会系统性偏早）。"""
    millis = int(math.floor(max(0.0, seconds) * 1000 + 0.5))
    centis = (millis + 5) // 10
    h, rem = divmod(centis, 360000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f'{h}:{m:02d}:{s:02d}.{cs:02d}'


def write_atomic(path: str, content: str):
    directory = os.path.dirname(os.path.abspath(path)) or '.'
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.autosubtitle-', suffix='.ass', dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def autosub(videopath: str, subpath: str, profile: str | dict = 'flag', *,
            debug_text: bool = False, use_pts: bool = False, op_index: int | None = None,
            features: FrameFeatures | None = None, features_out: str | None = None,
            progress: ProgressCB | None = None, cancel: CancelCB | None = None,
            dry_run: bool = False) -> dict:
    """兼容旧版签名的主入口；返回统计信息字典，不抛错时即完成。"""
    p = load_profile(profile) if isinstance(profile, str) else profile
    if features is None:
        features = extract_features(videopath, p, use_pts=use_pts, progress=progress, cancel=cancel)
        if features_out:
            features.save(features_out)
    engine = TimelineEngine(p, debug_text=debug_text, progress=progress, cancel=cancel,
                            op_index=op_index).build(features)
    # M2 文字层（可选）：按已验证的时间轴逐段取帧跑 OCR，回填台词与分类标记。
    # 默认关闭，关闭时下面这段完全不执行，产物一字不变。
    ocr_report = None
    if p.get('ocr', {}).get('enabled'):
        from text_layer import apply_text_layer
        ocr_report = apply_text_layer(videopath, p, engine, features,
                                      progress=progress, cancel=cancel)
    # M3 声音校验（可选）：只读 segments + PTS，输出句级偏差/漏句候选报告。
    # 不刷新 events、不改文本或切点；默认关闭时不导入后端、不启动音频处理。
    asr_report = None
    if p.get('asr', {}).get('enabled', False):
        from asr_layer import apply_asr_layer
        asr_report = apply_asr_layer(videopath, p, engine, features,
                                     progress=progress, cancel=cancel)
    _layers = p.get('speaker', {}).get('outline_layers') or {}
    _post = bool(_layers.get('enabled')) and _layers.get('mode') == 'post'
    final_ass = engine.render(videopath)
    master_ass = engine.render(videopath, master=True) if _post else None
    master_path = os.path.splitext(subpath)[0] + '.master.ass' if _post else None
    if not dry_run:
        write_atomic(subpath, final_ass)
        if master_ass is not None:
            # 母版 = 单行可编辑；翻译只改这里，改完再跑一次边框后嵌入即可
            write_atomic(master_path, master_ass)
    if progress:
        progress(1.0, '完成')
    # 边框层展开后一个事件会对应多条 Dialogue，报告里给出 ASS 物理行数
    ass_lines = sum(1 for line in final_ass.splitlines()
                    if line.startswith('Dialogue:'))
    return {
        'frames': features.count,
        'fps': features.fps,
        'resolution': features.resolution,
        'segments': len(engine.segments),
        'events': len(engine.events),
        'ass_lines': ass_lines,
        'master': master_path,
        'opening': getattr(engine, 'op_hit', None),
        'roles': {r: sum(1 for s in engine.segments if s.role == r)
                  for r in sorted({s.role for s in engine.segments})},
        'colored': sum(1 for s in engine.segments if s.color_prefix),
        'ocr': ocr_report,
        'asr': asr_report,
        'engine': engine,
    }
