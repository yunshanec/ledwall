#!/usr/bin/env python3
"""LED Wall Studio - a local web console for the LED wall spectrum visualizer.

Serves a single-page UI + JSON API and owns the stream to the Colorlight card:
picks a track from the music library, decodes + analyses it with ffmpeg, plays
it through Windows MCI (pause / seek / loop / position) and renders music
reactive effects at the current panel's size (175x86 here), pushed over UDP
port 7000. The panel's live refresh rate is read from /api/status and shown in
the top-left corner.

The panel size can be overridden for another module with the environment
variables LED_WALL_WIDTH and LED_WALL_HEIGHT.

Run:  python wall_web.py  (then open http://127.0.0.1:8123/)
"""
import argparse
import ctypes
import io
import json
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from datetime import datetime
import numpy as np
from PIL import Image, ImageDraw

BENCH_DIR = os.path.dirname(os.path.abspath(__file__))
BIN_DIR = os.path.join(BENCH_DIR, "bin")
if os.path.isdir(BIN_DIR) and BIN_DIR not in os.environ.get("PATH", ""):
    os.environ["PATH"] = BIN_DIR + os.pathsep + os.environ.get("PATH", "")

WIDTH = int(os.environ.get("LED_WALL_WIDTH", "175"))
HEIGHT = int(os.environ.get("LED_WALL_HEIGHT", "86"))
# The audio analysis is solved at 80 fps so the renderer can be driven at
# 30/60/80 fps without re-analysing the track when the target changes. FPS
# stays as the analysis rate for the older command-line helpers.
ANALYSIS_FPS = 80.0
FPS = ANALYSIS_FPS
TARGET_FPS_OPTIONS = [30, 60, 80]
DEFAULT_TARGET_FPS = 80.0
SR = 44100
N_BANDS = 256
MAX_SECONDS = 600.0
MAX_UPLOAD_BYTES = 150 * 1024 * 1024
HEADER_FMT = "<2sHBBHH"
MAX_PAYLOAD = 1462
BYTES_PER_CHUNK = (MAX_PAYLOAD // 3) * 3  # 1461 (pixel aligned)
# The gateware's UDP burst FIFO is only a handful of packets deep and drains
# slower than gigabit line rate. Sending a 31-chunk frame as one burst overflows
# it; this was previously hidden by a 15 fps target. Batch two packets, then
# leave 400 us between batches: <= 5,000 packets/s, the card's clean ceiling.
# At 175x86 a frame is 31 chunks, so the send phase costs ~6 ms and still fits
# under both 60 and 80 fps.
PACKET_BATCH = 2
PACKET_BATCH_GAP = 0.0004
ALLOWED_EXT = {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wma"}

# Selectable output geometries. The stream, the renderer, the preview and the
# per-pixel payload all follow the selected one; the card's bitstream/layout
# must be the same geometry (the page cannot change a fixed-geometry FPGA
# bitstream). 175x86 is the DP3265S panel on this bench; 174x86 is the backup
# for the earlier one-column-short mapping.
RESOLUTIONS = [
    {"value": "175x86", "label": "175 × 86 · DP3265S (当前)"},
    {"value": "174x86", "label": "174 × 86 · 备用"},
    {"value": "128x64", "label": "128 × 64 · 旧 P2.5"},
    {"value": "256x64", "label": "256 × 64 · 双屏/宽屏"},
    {"value": "64x128", "label": "64 × 128 · 竖屏"},
    {"value": "64x64", "label": "64 × 64"},
    {"value": "96x48", "label": "96 × 48"},
    {"value": "64x32", "label": "64 × 32"},
]
_current = f"{WIDTH}x{HEIGHT}"
if not any(r["value"] == _current for r in RESOLUTIONS):
    RESOLUTIONS.insert(0, {"value": _current, "label": f"{WIDTH} × {HEIGHT} · 当前"})
RESOLUTION_MAP = {r["value"]: r for r in RESOLUTIONS}
DEFAULT_RESOLUTION = f"{WIDTH}x{HEIGHT}"
# Analysis waveform is stored at a fixed width and resampled for each output
# resolution, so changing the panel size does not require re-decoding the
# track or invalidating the analysis cache.
ANALYSIS_WIDTH = 256

FONT3x5 = {
    "0": ["111", "101", "101", "101", "111"],
    "1": ["010", "110", "010", "010", "111"],
    "2": ["111", "001", "111", "100", "111"],
    "3": ["111", "001", "111", "001", "111"],
    "4": ["101", "101", "111", "001", "001"],
    "5": ["111", "100", "111", "001", "111"],
    "6": ["111", "100", "111", "101", "111"],
    "7": ["111", "001", "010", "010", "010"],
    "8": ["111", "101", "111", "101", "111"],
    "9": ["111", "101", "111", "001", "111"],
    "-": ["000", "000", "111", "000", "000"],
}

# `mode` decides how a palette is sampled:
#   horizontal        sampled left -> right by frequency / bar index
#   horizontal-scroll same, but the ramp moves across the panel over time
#   vertical          sampled bottom -> top inside each bar
#   bands             hard 7-colour bands instead of a smooth ramp
#   solid             one fixed colour
# The first seven are the studio's original palettes and are kept for
# existing saved settings. The 16 after them follow the AS1000 colour styles.
PALETTE_DEFS = [
    {"id": "rainbow", "name": "彩虹", "mode": "horizontal", "stops": [[255, 0, 190], [255, 55, 0], [255, 205, 0], [40, 255, 90], [0, 220, 255]]},
    {"id": "neon", "name": "霓虹", "mode": "horizontal", "stops": [[255, 0, 210], [150, 0, 255], [40, 90, 255], [0, 235, 255]]},
    {"id": "sunset", "name": "日落", "mode": "horizontal", "stops": [[110, 0, 160], [255, 0, 120], [255, 110, 0], [255, 220, 80]]},
    {"id": "ocean", "name": "海洋", "mode": "horizontal", "stops": [[0, 30, 90], [0, 110, 220], [0, 220, 255], [200, 255, 255]]},
    {"id": "emerald", "name": "翡翠", "mode": "horizontal", "stops": [[0, 70, 30], [0, 180, 70], [90, 255, 120], [210, 255, 220]]},
    {"id": "candy", "name": "糖果", "mode": "horizontal", "stops": [[255, 100, 170], [255, 170, 100], [255, 240, 120], [120, 220, 255]]},
    {"id": "mono", "name": "银白", "mode": "horizontal", "stops": [[255, 255, 255], [150, 150, 150]]},

    # AS1000 风格 16 色
    {"id": "v_bgr", "name": "上下·蓝绿红", "mode": "vertical", "stops": [[10, 40, 255], [0, 200, 120], [255, 40, 40]]},
    {"id": "v_wbp", "name": "上下·白蓝粉", "mode": "vertical", "stops": [[255, 255, 255], [40, 130, 255], [255, 90, 210]]},
    {"id": "v_gyr", "name": "上下·绿黄红", "mode": "vertical", "stops": [[0, 200, 80], [255, 230, 0], [255, 40, 30]]},
    {"id": "h_rainbow", "name": "左右·七彩", "mode": "horizontal", "stops": [[255, 0, 0], [255, 128, 0], [255, 255, 0], [0, 255, 0], [0, 220, 255], [0, 80, 255], [180, 0, 255]]},
    {"id": "h_rainbow_move", "name": "滚动·七彩", "mode": "horizontal-scroll", "scroll": 0.16,
     "stops": [[255, 0, 0], [255, 128, 0], [255, 255, 0], [0, 255, 0], [0, 220, 255], [0, 80, 255], [180, 0, 255]]},
    {"id": "rainbow_bands", "name": "条状·七彩", "mode": "bands",
     "colors": [[255, 0, 0], [255, 130, 0], [255, 255, 0], [0, 255, 0], [0, 220, 255], [40, 80, 255], [190, 0, 255]],
     "stops": [[255, 0, 0], [255, 130, 0], [255, 255, 0], [0, 255, 0], [0, 220, 255], [40, 80, 255], [190, 0, 255]]},
    {"id": "red", "name": "红", "mode": "solid", "stops": [[255, 0, 0], [255, 0, 0]]},
    {"id": "green", "name": "绿", "mode": "solid", "stops": [[0, 255, 0], [0, 255, 0]]},
    {"id": "blue", "name": "蓝", "mode": "solid", "stops": [[0, 0, 255], [0, 0, 255]]},
    {"id": "yellow", "name": "黄", "mode": "solid", "stops": [[255, 255, 0], [255, 255, 0]]},
    {"id": "azure", "name": "蔚蓝", "mode": "solid", "stops": [[0, 180, 255], [0, 180, 255]]},
    {"id": "purple", "name": "紫", "mode": "solid", "stops": [[190, 0, 255], [190, 0, 255]]},
    {"id": "white", "name": "白", "mode": "solid", "stops": [[255, 255, 255], [255, 255, 255]]},
    {"id": "orange", "name": "橙", "mode": "solid", "stops": [[255, 90, 0], [255, 90, 0]]},
    {"id": "emerald2", "name": "艾绿", "mode": "solid", "stops": [[0, 255, 130], [0, 255, 130]]},
    {"id": "pink", "name": "粉红", "mode": "solid", "stops": [[255, 80, 170], [255, 80, 170]]},
]

EFFECT_GROUPS = [
    {"id": "all", "name": "全部"},
    {"id": "bars", "name": "频谱柱"},
    {"id": "mirror", "name": "镜像"},
    {"id": "dots", "name": "点阵"},
    {"id": "wave", "name": "波形"},
    {"id": "style", "name": "风格"},
]

# 22 AS1000-style mood modes. They are bar presets: width/spacing, mirror and
# the animation of the floating peak dot. The 7 original effects are also
# included and remain selectable.
EFFECTS = [
    {"id": "bars", "name": "经典频谱柱", "desc": "频谱柱按频率排列，低音在左，高音在右，支持峰值点、星点和波形叠加。", "group": "bars"},
    {"id": "hair_fall", "name": "最细条·浮点下落", "desc": "1px 极细柱，白色浮点从柱顶缓慢下落。", "group": "bars"},
    {"id": "fine_fall", "name": "次细条·浮点下落", "desc": "细柱与间隔，白色浮点从柱顶下落。", "group": "bars"},
    {"id": "gap_fall", "name": "次细间隔·浮点下落", "desc": "次细间隔柱，白色浮点从柱顶下落。", "group": "bars"},
    {"id": "thick_fall", "name": "粗条间隔·浮点下落", "desc": "粗柱间隔，白色浮点从柱顶下落。", "group": "bars"},
    {"id": "hair_plain", "name": "最细条", "desc": "1px 极细频谱柱，不带浮点，画面干净。", "group": "bars"},
    {"id": "fine_plain", "name": "次细条", "desc": "细柱与间隔，不带浮点。", "group": "bars"},
    {"id": "gap_plain", "name": "次细间隔", "desc": "次细间隔柱，不带浮点。", "group": "bars"},
    {"id": "thick_plain", "name": "粗条间隔", "desc": "粗柱间隔，不带浮点。", "group": "bars"},
    {"id": "hair_up", "name": "最细条·上溢浮点", "desc": "1px 极细柱，浮点从柱顶持续向上溢出画面。", "group": "bars"},
    {"id": "thick_up", "name": "粗条间隔·上溢浮点", "desc": "粗柱间隔，浮点持续向上溢出画面。", "group": "bars"},
    {"id": "thick_bounce", "name": "粗条间隔·顶起消失", "desc": "粗柱间隔，浮点被柱顶顶起，追上后消失。", "group": "bars"},
    {"id": "hair_mirror_fall", "name": "最细镜像·浮点下落", "desc": "以中轴左右镜像，低频在中心，浮点下落。", "group": "mirror"},
    {"id": "fine_mirror_fall", "name": "次细镜像·浮点下落", "desc": "次细柱左右镜像，低频从中心向外，浮点下落。", "group": "mirror"},
    {"id": "gap_mirror_fall", "name": "次细间隔镜像·浮点下落", "desc": "次细间隔柱镜像，浮点下落。", "group": "mirror"},
    {"id": "thick_mirror_fall", "name": "粗条镜像·浮点下落", "desc": "粗柱间隔镜像，浮点下落。", "group": "mirror"},
    {"id": "hair_mirror_plain", "name": "最细镜像", "desc": "1px 极细柱左右镜像，不带浮点。", "group": "mirror"},
    {"id": "fine_mirror_plain", "name": "次细镜像", "desc": "次细柱左右镜像，不带浮点。", "group": "mirror"},
    {"id": "gap_mirror_plain", "name": "次细间隔镜像", "desc": "次细间隔柱镜像，不带浮点。", "group": "mirror"},
    {"id": "thick_mirror_plain", "name": "粗条镜像", "desc": "粗柱间隔镜像，不带浮点。", "group": "mirror"},
    {"id": "hair_mirror_both", "name": "最细镜像·上下溢出", "desc": "最细镜像柱，浮点同时向上溢出、向下回落。", "group": "mirror"},
    {"id": "short_dots", "name": "短单点", "desc": "64 列短单点，只显示每个频段的当前电平。", "group": "dots"},
    {"id": "long_dots", "name": "长单点", "desc": "64 列长单点，按电平拉出短光柱。", "group": "dots"},
    {"id": "dots", "name": "点阵柱", "desc": "64 列 2×2 LED 点阵柱，复古频谱灯风格。", "group": "dots"},
    {"id": "wave", "name": "示波器", "desc": "整屏波形曲线加拖影，不显示频谱柱。", "group": "wave"},
    {"id": "curve", "name": "频谱曲线", "desc": "连续曲线轮廓与半透明填充。", "group": "wave"},
    {"id": "blocks", "name": "复古分段", "desc": "32 列、每列 6 段的块状电平表，复古硬件风格。", "group": "style"},
    {"id": "fire", "name": "火焰", "desc": "按高度热力渐变的火焰柱，火星向上飘散。", "group": "style"},
    {"id": "mirror", "name": "居中对称", "desc": "居中镜像频谱，支持峰值、星点和波形叠加。", "group": "mirror"},
]
EFFECT_IDS = {e["id"] for e in EFFECTS}

# effect id -> geometry and floating-dot animation for the AS1000-style preset
# cards. Widths are in output pixels so the look stays consistent when the
# output resolution changes.
BAR_MODES = {
    "hair_fall": {"style": "hair", "mirror": False, "float": "fall"},
    "fine_fall": {"style": "fine", "mirror": False, "float": "fall"},
    "gap_fall": {"style": "gap", "mirror": False, "float": "fall"},
    "thick_fall": {"style": "thick", "mirror": False, "float": "fall"},
    "hair_plain": {"style": "hair", "mirror": False, "float": "none"},
    "fine_plain": {"style": "fine", "mirror": False, "float": "none"},
    "gap_plain": {"style": "gap", "mirror": False, "float": "none"},
    "thick_plain": {"style": "thick", "mirror": False, "float": "none"},
    "hair_up": {"style": "hair", "mirror": False, "float": "up"},
    "thick_up": {"style": "thick", "mirror": False, "float": "up"},
    "thick_bounce": {"style": "thick", "mirror": False, "float": "bounce"},
    "hair_mirror_fall": {"style": "hair", "mirror": True, "float": "fall"},
    "fine_mirror_fall": {"style": "fine", "mirror": True, "float": "fall"},
    "gap_mirror_fall": {"style": "gap", "mirror": True, "float": "fall"},
    "thick_mirror_fall": {"style": "thick", "mirror": True, "float": "fall"},
    "hair_mirror_plain": {"style": "hair", "mirror": True, "float": "none"},
    "fine_mirror_plain": {"style": "fine", "mirror": True, "float": "none"},
    "gap_mirror_plain": {"style": "gap", "mirror": True, "float": "none"},
    "thick_mirror_plain": {"style": "thick", "mirror": True, "float": "none"},
    "hair_mirror_both": {"style": "hair", "mirror": True, "float": "both"},
}

BAR_STYLES = {
    "hair": (1, 1),
    "fine": (2, 1),
    "gap": (3, 2),
    "thick": (5, 3),
}

CLOCK_STYLES = [
    {"id": "ice", "name": "冰蓝", "stops": [[255, 255, 255], [180, 235, 255], [90, 180, 255], [30, 100, 255]]},
    {"id": "rainbow", "name": "七彩霓虹", "stops": [[0, 220, 255], [0, 255, 150], [255, 235, 40], [255, 130, 30], [255, 40, 130], [190, 90, 255]]},
    {"id": "pink", "name": "霓虹粉", "stops": [[255, 210, 255], [255, 100, 230], [255, 40, 170], [160, 40, 255]]},
    {"id": "amber", "name": "琥珀", "stops": [[255, 250, 200], [255, 215, 90], [255, 135, 30], [255, 55, 0]]},
    {"id": "emerald", "name": "翠绿", "stops": [[230, 255, 235], [90, 255, 165], [20, 220, 130], [0, 150, 160]]},
    {"id": "white", "name": "纯白", "stops": [[255, 255, 255], [205, 225, 255]]},
]
CLOCK_STYLE_IDS = {s["id"] for s in CLOCK_STYLES}
CLOCK_MODES = [
    {"value": "off", "label": "关闭"},
    {"value": "overlay", "label": "叠加"},
    {"value": "fullscreen", "label": "纯时钟"},
]
CLOCK_MODE_VALUES = {m["value"] for m in CLOCK_MODES}
CLOCK_POSITIONS = [
    {"value": "tr", "label": "右上角"},
    {"value": "tl", "label": "左上角"},
    {"value": "br", "label": "右下角"},
    {"value": "bl", "label": "左下角"},
]
CLOCK_POSITION_VALUES = {p["value"] for p in CLOCK_POSITIONS}

DEFAULT_SETTINGS = {
    "effect": "bars",
    "palette": "rainbow",
    "resolution": DEFAULT_RESOLUTION,
    "target_fps": DEFAULT_TARGET_FPS,
    "bands": 256,
    "scale": "log",
    "gain": 1.0,
    "trail": 0.0,
    "brightness": 100.0,
    "peaks": True,
    "wave_overlay": True,
    "particles": True,
    "topline": True,
    "show_refresh": True,
    "loop": True,
    # Time display: overlay on the selected effect by default. The reference
    # panel in the videos shows an HH:MM:SS clock top-right on the spectrum.
    "clock_mode": "overlay",
    "clock_style": "ice",
    "clock_pos": "tr",
    "clock_seconds": True,
}


def build_palette(spec):
    mode = spec.get("mode", "horizontal")
    if mode == "bands":
        colors = np.asarray(spec["colors"], dtype=np.uint8)
        idx = np.arange(256) * len(colors) // 256
        return np.clip(colors[idx], 0, 255).astype(np.uint8)
    if mode == "solid":
        rgb = np.asarray(spec["stops"][0], dtype=np.uint8)
        return np.repeat(rgb[None, :], 256, axis=0)
    stops = np.asarray(spec["stops"], dtype=np.float32) / 255.0
    n = stops.shape[0]
    xs = np.linspace(0.0, 1.0, n)
    xi = np.linspace(0.0, 1.0, 256)
    cols = np.stack([np.interp(xi, xs, stops[:, c]) for c in range(3)], axis=1)
    return (np.clip(cols, 0.0, 1.0) * 255.0).astype(np.uint8)


PALETTE_SPECS = {d["id"]: d for d in PALETTE_DEFS}
PALETTES = {d["id"]: build_palette(d) for d in PALETTE_DEFS}
PALETTE_LISTS = {k: [tuple(int(v) for v in row) for row in arr] for k, arr in PALETTES.items()}
CLOCK_PALETTES = {s["id"]: build_palette({"stops": s["stops"], "mode": "horizontal"})
                  for s in CLOCK_STYLES}

HEAT_STOPS = np.array([
    [0.00, 255, 255, 220],
    [0.15, 255, 235, 140],
    [0.35, 255, 165, 40],
    [0.60, 255, 70, 0],
    [0.82, 160, 0, 0],
    [1.00, 50, 0, 0],
], dtype=np.float32)


def heat_colors(us):
    out = np.empty((len(us), 3), dtype=np.uint8)
    for c in range(3):
        out[:, c] = np.clip(np.interp(us, HEAT_STOPS[:, 0], HEAT_STOPS[:, c + 1]), 0, 255).astype(np.uint8)
    return out


def merge_settings(current, partial):
    out = dict(current)
    if not isinstance(partial, dict):
        return out
    if partial.get("effect") in EFFECT_IDS:
        out["effect"] = partial["effect"]
    if partial.get("palette") in PALETTE_LISTS:
        out["palette"] = partial["palette"]
    if "bands" in partial:
        try:
            b = int(partial["bands"])
            if b in (64, 128, 256):
                out["bands"] = b
        except (TypeError, ValueError):
            pass
    if partial.get("resolution") in RESOLUTION_MAP:
        out["resolution"] = partial["resolution"]
    if "target_fps" in partial:
        try:
            rate = int(partial["target_fps"])
            if rate in TARGET_FPS_OPTIONS:
                out["target_fps"] = float(rate)
        except (TypeError, ValueError):
            pass
    if partial.get("scale") in ("log", "lin"):
        out["scale"] = partial["scale"]
    if partial.get("clock_mode") in CLOCK_MODE_VALUES:
        out["clock_mode"] = partial["clock_mode"]
    if partial.get("clock_style") in CLOCK_STYLE_IDS:
        out["clock_style"] = partial["clock_style"]
    if partial.get("clock_pos") in CLOCK_POSITION_VALUES:
        out["clock_pos"] = partial["clock_pos"]
    for key, lo, hi in (("gain", 0.5, 2.0), ("trail", 0.0, 100.0), ("brightness", 20.0, 100.0)):
        if key in partial:
            try:
                out[key] = float(min(hi, max(lo, float(partial[key]))))
            except (TypeError, ValueError):
                pass
    out["gain"] = round(out["gain"], 2)
    out["trail"] = round(out["trail"], 1)
    out["brightness"] = round(out["brightness"], 1)
    for key in ("peaks", "wave_overlay", "particles", "topline", "show_refresh", "loop",
                "clock_seconds"):
        if key in partial:
            out[key] = bool(partial[key])
    return out


def resolution_size(value):
    """(width, height) of a selectable resolution, with the env default as fallback."""
    if value not in RESOLUTION_MAP:
        return WIDTH, HEIGHT
    w, h = value.lower().split("x", 1)
    return int(w), int(h)


def resample_wave(wave, width):
    """The analysed waveform at the fixed ANALYSIS_WIDTH to the output width.

    Effects index `wave[x]` for each output column; keeping the analysis at one
    width means a resolution change only resamples, it does not re-decode.
    """
    wave = np.asarray(wave, dtype=np.float32)
    if len(wave) == width:
        return wave
    if len(wave) == 0:
        return np.zeros(width, dtype=np.float32)
    src = np.linspace(0.0, len(wave) - 1.0, width)
    return np.interp(src, np.arange(len(wave), dtype=np.float32), wave).astype(np.float32)


# --------------------------------------------------------------------------- audio

def decode_audio_limited(path, sr=SR, max_seconds=MAX_SECONDS):
    cmd = ["ffmpeg", "-v", "error", "-i", path, "-t", str(max_seconds),
           "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.decode(errors="replace"))
    pcm = np.frombuffer(res.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    if len(pcm) == 0:
        raise RuntimeError("empty audio")
    return pcm


def _normalise_bands(db, n_bands, fps=ANALYSIS_FPS):
    """Remove each band's static level, map 40 dB to 0..1, smooth, normalise.

    The old per-frame release coefficient (0.78) was tuned at 15 fps. Keep the
    same release in real time when the analysis runs at 80 fps: a frame is
    four times shorter, so the coefficient must be raised to 0.78 ** (15/80).
    """
    ref = np.percentile(db, 95, axis=0)
    h = np.clip((db - ref[None, :] + 40.0) / 40.0, 0.0, 1.0)
    out = np.empty_like(h)
    prev = np.zeros(n_bands, dtype=np.float32)
    decay = 0.78 ** (15.0 / max(float(fps), 1e-6))
    for i in range(h.shape[0]):
        prev = np.maximum(h[i], prev * decay)
        out[i] = prev
    out = np.clip(out / max(float(np.percentile(out, 99.5)), 1e-6), 0.0, 1.0)
    return out.astype(np.float32)


def analyze_pcm(pcm, fps=FPS, n_bands=N_BANDS, width=ANALYSIS_WIDTH, sr=SR):
    dur = len(pcm) / float(sr)
    n = int(dur * fps)
    if n <= 0:
        raise RuntimeError("audio too short")
    win = 4096
    freqs = np.fft.rfftfreq(win, 1.0 / sr)
    envwin = np.hanning(win).astype(np.float32)

    log_edges = np.geomspace(40.0, min(16000.0, sr * 0.45), n_bands + 1)
    log_centers = np.sqrt(log_edges[:-1] * log_edges[1:])
    log_f = np.log2(log_centers)
    fpos_log = np.log2(np.maximum(freqs[1:], 1e-3))

    lin_lo, lin_hi = 30.0, min(12000.0, sr * 0.45)
    lin_edges = np.linspace(lin_lo, lin_hi, n_bands + 1)
    lin_centers = (lin_edges[:-1] + lin_edges[1:]) / 2.0
    lin_a = np.searchsorted(freqs, lin_edges[:-1])
    lin_b = np.searchsorted(freqs, lin_edges[1:])
    lin_cnt = np.maximum(lin_b - lin_a, 1)
    lin_empty = (lin_b - lin_a) == 0

    db_log = np.zeros((n, n_bands), dtype=np.float32)
    db_lin = np.zeros((n, n_bands), dtype=np.float32)
    for i in range(n):
        c = int(i / fps * sr)
        s = max(0, min(len(pcm) - win, c - win // 2))
        seg = pcm[s:s + win]
        if len(seg) < win:
            seg = np.pad(seg, (0, win - len(seg)))
        mag = np.abs(np.fft.rfft(seg * envwin))
        vals = np.interp(log_f, fpos_log, mag[1:])
        db_log[i] = 20.0 * np.log10(vals + 1e-7)
        cs = np.concatenate(([0.0], np.cumsum(mag.astype(np.float64))))
        vals_lin = (cs[lin_b] - cs[lin_a]) / lin_cnt
        if lin_empty.any():
            vals_lin[lin_empty] = np.interp(lin_centers[lin_empty], freqs, mag)
        db_lin[i] = 20.0 * np.log10(vals_lin + 1e-7)

    bands_log = _normalise_bands(db_log, n_bands, fps)
    bands_lin = _normalise_bands(db_lin, n_bands, fps)

    waves = np.empty((n, width), dtype=np.float32)
    idx = np.linspace(0, win - 1, width).astype(int)
    k = max(1, win // width) * 4
    kk = np.ones(k, dtype=np.float32) / k
    g = max(float(np.percentile(np.abs(pcm), 99.5)), 1e-6)
    for i in range(n):
        c = int(i / fps * sr)
        s = max(0, min(len(pcm) - win, c - win // 2))
        seg = pcm[s:s + win]
        if len(seg) < win:
            seg = np.pad(seg, (0, win - len(seg)))
        smooth = np.convolve(seg, kk, mode="same")
        waves[i] = np.clip(smooth[idx] / g, -1.0, 1.0)

    return {
        "bands_log": bands_log,
        "bands_lin": bands_lin,
        "waves": waves,
        "nframes": n,
        "fps": fps,
        "duration_ms": n / fps * 1000.0,
        "truncated": dur > MAX_SECONDS,
    }


def probe_duration(path):
    try:
        res = subprocess.run(["ffmpeg", "-hide_banner", "-i", path],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8)
        m = re.search(rb"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", res.stderr)
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return None


def make_loop_wav(src, duration_ms, out_path):
    dur = max(0.05, duration_ms / 1000.0)
    if os.path.exists(out_path):
        try:
            os.remove(out_path)
        except OSError:
            pass
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", src, "-t", f"{dur:.6f}",
           "-ac", "2", "-ar", str(SR), "-c:a", "pcm_s16le", out_path]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.decode(errors="replace"))


def sanitize_filename(name):
    name = os.path.basename(str(name).replace("\\", "/")).strip()
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = name.strip(". ")
    if not name:
        return ""
    base, ext = os.path.splitext(name)
    if len(base) > 110:
        base = base[:110]
    return base + ext


def send_packet(sock, data, dest):
    """sendto with retries: Windows can transiently raise WSAENOBUFS (10055)."""
    for _ in range(100):
        try:
            sock.sendto(data, dest)
            return True
        except OSError as e:
            if getattr(e, "winerror", None) == 10055:
                time.sleep(0.01)
                continue
            raise
    return False


def wait_until(deadline, stop_evt=None, spin=0.00015):
    """Sleep against an absolute deadline, then spin the last stretch.

    time.sleep on Windows overshoots a little; threading.Event.wait is much
    worse (it rounds sub-16 ms timeouts up to the system tick), so this helper
    deliberately never uses the event for the timing itself. It checks the
    stop flag between sleep slices instead. Python's own sleep uses the
    high-resolution Windows timer path. `spin` is how much of the tail to
    busy-wait: 150 us is enough for packet spacing, while the frame boundary
    uses a wider tail to absorb the OS's wake-up jitter and actually hold
    60/80 fps.
    """
    while True:
        rem = deadline - time.perf_counter()
        if rem <= 0.0:
            return
        if stop_evt is not None and stop_evt.is_set():
            return
        if rem > spin:
            # Long waits are sliced so shutdown stays responsive.
            time.sleep(min(rem - spin, 0.05))
        else:
            while time.perf_counter() < deadline:
                pass
            return


def send_frame_paced(sock, data, width, height, frame_id, dest, stop_evt):
    """Send one RGB888 frame in small paced batches.

    Returns (chunks, dropped). The stream loop waits for the frame period
    itself; this function only enforces the card-safe inter-packet spacing.
    """
    n_chunks = (len(data) + BYTES_PER_CHUNK - 1) // BYTES_PER_CHUNK
    dropped = 0
    first = True
    for start in range(0, n_chunks, PACKET_BATCH):
        if not first:
            if stop_evt.is_set():
                break
            wait_until(time.perf_counter() + PACKET_BATCH_GAP, stop_evt)
        first = False
        for k in range(start, min(start + PACKET_BATCH, n_chunks)):
            chunk = data[k * BYTES_PER_CHUNK:(k + 1) * BYTES_PER_CHUNK]
            hdr = struct.pack(HEADER_FMT, b"BM", frame_id, k, n_chunks, width, height)
            if not send_packet(sock, hdr + chunk, dest):
                dropped += 1
    return n_chunks, dropped


# --------------------------------------------------------------------------- MCI

class MciPlayer:
    """Thread-safe wrapper around MCI waveaudio, all commands on one thread."""

    def __init__(self):
        self.alias = "lwall"
        self.opened = False
        self.winmm = None
        self.lock = threading.RLock()
        self._ex = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mci")
        if os.name == "nt":
            try:
                w = ctypes.windll.winmm
                w.mciSendStringW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p]
                w.mciSendStringW.restype = ctypes.c_uint
                w.mciGetErrorStringW.argtypes = [ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint]
                w.mciGetErrorStringW.restype = ctypes.c_uint
                self.winmm = w
            except Exception:
                self.winmm = None

    def _cmd(self, cmd):
        buf = ctypes.create_unicode_buffer(512)
        r = self.winmm.mciSendStringW(cmd, buf, 511, None)
        if r:
            eb = ctypes.create_unicode_buffer(256)
            self.winmm.mciGetErrorStringW(r, eb, 255)
            raise RuntimeError(f"MCI error {r}: {eb.value}")
        return buf.value

    def _run(self, fn):
        return self._ex.submit(fn).result(timeout=3.0)

    def _close_sync(self):
        if self.winmm is None or not self.opened:
            self.opened = False
            return
        for cmd in (f"stop {self.alias}", f"close {self.alias}"):
            try:
                self._cmd(cmd)
            except Exception:
                pass
        self.opened = False

    def open(self, path):
        if self.winmm is None:
            raise RuntimeError("MCI 音频不可用（需要 Windows）")

        def f():
            self._close_sync()
            self._cmd(f'open "{path}" type waveaudio alias {self.alias}')
            try:
                self._cmd(f"set {self.alias} time format milliseconds")
            except Exception:
                pass
            self.opened = True

        self._run(f)

    def close(self):
        if self.winmm is None:
            return
        try:
            self._run(self._close_sync)
        except Exception:
            pass

    def _cmd_if_open(self, cmd):
        def f():
            if not self.opened:
                return
            self._cmd(cmd)

        self._run(f)

    def play(self):
        self._cmd_if_open(f"play {self.alias}")

    def pause(self):
        if self.winmm is None:
            return
        try:
            self._cmd_if_open(f"pause {self.alias}")
        except Exception:
            pass

    def resume(self):
        self._cmd_if_open(f"resume {self.alias}")

    def seek(self, ms):
        self._cmd_if_open(f"seek {self.alias} to {int(max(0, ms))}")

    def restart(self):
        """Pause (if needed), seek to 0 and start playing again."""
        if self.winmm is None:
            return

        def f():
            if not self.opened:
                return
            try:
                self._cmd(f"pause {self.alias}")
            except Exception:
                pass
            try:
                self._cmd(f"seek {self.alias} to 0")
            except Exception:
                pass
            self._cmd(f"play {self.alias}")

        self._run(f)

    def position_ms(self):
        if self.winmm is None or not self.opened:
            return 0

        def f():
            if not self.opened:
                return 0
            v = self._cmd(f"status {self.alias} position").strip()
            return max(0, int(v)) if v.isdigit() else 0

        try:
            return self._run(f)
        except Exception:
            return 0

    def mode(self):
        if self.winmm is None or not self.opened:
            return "stopped"

        def f():
            if not self.opened:
                return "stopped"
            return self._cmd(f"status {self.alias} mode").strip()

        try:
            return self._run(f)
        except Exception:
            return "stopped"

    def shutdown(self):
        if self.winmm is not None:
            try:
                self._run(self._close_sync)
            except Exception:
                pass
        try:
            self._ex.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            self._ex.shutdown(wait=False)


# --------------------------------------------------------------------------- renderer

class WallRenderer:
    def __init__(self, width=WIDTH, height=HEIGHT, fps=FPS):
        self.W, self.H = width, height
        self.fps = fps
        self.base = height - 1
        self.max_h = int(height * 0.70)
        self.peak_speed = max(8.0, height * 0.30)
        self.wave_center_small = int(height * 0.22)
        self.wave_amp_small = max(3, int(height * 0.13))
        self.wave_center_big = int(height * 0.55)
        self.wave_amp_big = max(4, int(height * 0.34))
        self.peaks = np.zeros(0, dtype=np.float32)
        self.peaks_up = np.zeros(0, dtype=np.float32)
        self.hold_peaks = np.zeros(0, dtype=np.float32)
        self.peak_up_speed = max(10.0, height * 0.35)
        self.smooth_prev = np.zeros(N_BANDS, dtype=np.float32)
        self.particles = []
        self.wave_hist = []
        self.rng = np.random.default_rng(20261217)
        self._key = None
        self._fire_strips = {}
        self._vg_cache = {}
        self._palette_id = None
        self._palette_mode = "horizontal"
        self.clock = 0.0
        self._clock_layouts = {}
        self._clock_images = {}
        self.cyan = (0, 225, 255)

    def _clear(self):
        self.peaks = np.zeros(0, dtype=np.float32)
        self.peaks_up = np.zeros(0, dtype=np.float32)
        self.hold_peaks = np.zeros(0, dtype=np.float32)
        self.smooth_prev = np.zeros(N_BANDS, dtype=np.float32)
        self.particles = []
        self.wave_hist = []

    def reset_state(self):
        self._clear()
        self._key = None
        self.clock = 0.0

    def _resample(self, h, n, mode="mean"):
        if n == len(h):
            return h
        k = len(h) // n
        if k <= 1:
            return np.interp(np.linspace(0, len(h) - 1, n), np.arange(len(h)), h).astype(np.float32)
        a = h[:n * k].reshape(n, k)
        return (a.max(axis=1) if mode == "max" else a.mean(axis=1)).astype(np.float32)

    def _layout(self, width, n):
        cell = max(1, width // n)
        bar_px = cell if cell <= 2 else cell - 1
        return cell, bar_px

    def _style_layout(self, style, mirror):
        """Pixel-accurate bar placements for an AS1000 style.

        Returns (placements, centres, n) where every placement is
        (band_index, x0, x1) and `centres[band]` holds one or two x
        positions (two for mirror modes). Low frequencies sit at the
        centre for mirror layouts.
        """
        cell, bar = BAR_STYLES[style]
        placements = []
        if mirror:
            center = self.W // 2
            n = max(1, (self.W - center + cell - 1) // cell)
            centres = [[] for _ in range(n)]
            for i in range(n):
                for bx in (center - (i + 1) * cell, center + i * cell):
                    x0 = max(0, bx)
                    x1 = min(self.W - 1, bx + bar - 1)
                    if x0 <= x1:
                        placements.append((i, x0, x1))
                        centres[i].append((x0 + x1) // 2)
        else:
            n = max(1, self.W // cell)
            offset = (self.W - n * cell) // 2
            centres = [[] for _ in range(n)]
            for i in range(n):
                x0 = offset + i * cell
                x1 = min(self.W - 1, x0 + bar - 1)
                placements.append((i, x0, x1))
                centres[i].append((x0 + x1) // 2)
        return placements, centres, n

    def _span_layout(self, n):
        """n bars distributed across the whole panel, with 1px gaps when
        there is room. The classic effect used `width // n` before, which
        left 47 of 175 columns empty at 128 bands and overflowed at 256.
        """
        n = max(1, min(int(n), self.W))
        gaps = 1 if n * 2 - 1 <= self.W else 0
        placements = []
        centres = [[] for _ in range(n)]
        for i in range(n):
            edge0 = int(i * self.W / n + 0.5)
            edge1 = int((i + 1) * self.W / n + 0.5)
            x0 = edge0
            x1 = edge1 - 1 - gaps
            if x1 < x0:
                x1 = edge1 - 1
            if x0 > self.W - 1:
                break
            placements.append((i, x0, min(self.W - 1, x1)))
            centres[i].append((x0 + min(self.W - 1, x1)) // 2)
        return placements, centres, n

    def _frame_palette(self, palette_id):
        """Colour list for this frame (handles the scrolling ramp)."""
        spec = PALETTE_SPECS.get(palette_id) or PALETTE_SPECS["rainbow"]
        pal = PALETTE_LISTS[spec["id"]]
        if spec.get("mode") == "horizontal-scroll":
            speed = float(spec.get("scroll", 0.15))
            shift = int(self.clock * speed * 256.0) % 256
            if shift:
                arr = np.roll(PALETTES[spec["id"]], shift, axis=0)
                pal = [tuple(int(v) for v in row) for row in arr]
        return pal, spec

    def _vertical_gradient(self, pal):
        key = self._palette_id
        cached = self._vg_cache.get(key)
        if cached is not None:
            return cached
        idx = np.linspace(255, 0, self.H).astype(int)
        rows = np.asarray(pal, dtype=np.uint8)[idx]
        arr = np.repeat(rows[:, None, :], self.W, axis=1)
        cached = Image.fromarray(arr, "RGB")
        self._vg_cache[key] = cached
        return cached

    def _paint_placements(self, img, d, placements, hpx, pal, n):
        """Fill bar rectangles. Vertical palettes fill the whole panel
        gradient through a 1-bit mask so one paste colours every bar."""
        if not placements:
            return
        if self._palette_mode == "vertical":
            mask = Image.new("L", (self.W, self.H), 0)
            md = ImageDraw.Draw(mask)
            for i, x0, x1 in placements:
                height = int(hpx[i])
                if height > 0:
                    md.rectangle([x0, self.base - height + 1, x1, self.base], fill=255)
            img.paste(self._vertical_gradient(pal), (0, 0), mask)
            return
        colors = self._pal_colors(pal, n)
        for i, x0, x1 in placements:
            height = int(hpx[i])
            if height > 0:
                d.rectangle([x0, self.base - height + 1, x1, self.base], fill=colors[i])

    def _peak_markers(self, d, centres, values, stride=1, size=1,
                      hpx=None, require_above=False):
        for i in range(0, len(values), stride):
            pk = int(round(float(values[i])))
            if pk <= 0:
                continue
            if require_above and hpx is not None and pk <= int(hpx[i]):
                continue
            y = self.base - pk
            if y < 0 or y >= self.base:
                continue
            for cx in centres[i]:
                if size > 1:
                    y0 = max(0, y - 1)
                    x0 = max(0, cx - 1)
                    d.rectangle([x0, y0, min(self.W - 1, x0 + size - 1),
                                 min(self.H - 1, y0 + size - 1)], fill=(255, 255, 255))
                else:
                    d.point((cx, y), fill=(255, 255, 255))

    # ---- clock -------------------------------------------------------------

    def _clock_layout(self, mode, show_seconds):
        """Geometry for a 7-segment HH:MM[:SS] clock.

        A full-screen clock uses almost all of the panel; the overlay clock is
        deliberately small and lives in a corner (the reference's up-right
        clock). Both sizes are derived from the panel dimensions so the same
        style works at every selectable resolution.
        """
        key = (mode, show_seconds)
        cached = self._clock_layouts.get(key)
        if cached is not None:
            return cached
        if show_seconds:
            n_digits, n_colons = 6, 2
            aspect_digit, aspect_colon, aspect_gap = 0.36, 0.14, 0.05
            pattern = "DD:DD:DD"
        else:
            n_digits, n_colons = 4, 1
            aspect_digit, aspect_colon, aspect_gap = 0.55, 0.20, 0.06
            pattern = "DD:DD"
        if mode == "fullscreen":
            avail_w = max(20, self.W - 4)
            avail_h = max(16, self.H - 4)
            start_h = max(8, avail_h)
            edge = 2
        else:
            edge = max(2, int(round(min(self.W, self.H) * 0.035)))
            avail_w = max(24, int(self.W * 0.58))
            avail_h = max(12, int(self.H * 0.20))
            start_h = max(8, avail_h)

        def metrics(height):
            dw = max(3, int(round(height * aspect_digit)))
            cw = max(2, int(round(height * aspect_colon)))
            gap = max(1, int(round(height * aspect_gap)))
            thick = max(2, int(round(height * 0.11)))
            glow = max(1, int(round(height * 0.04)))
            pad = glow + max(1, int(round(height * 0.03)))
            content_w = (n_digits * dw + n_colons * cw
                         + (n_digits + n_colons - 1) * gap)
            return {
                "h": height, "dw": dw, "cw": cw, "gap": gap,
                "thick": thick, "glow": glow, "pad": pad,
                "content_w": content_w,
                "box_w": content_w + 2 * pad,
                "box_h": height + 2 * pad,
            }

        chosen = None
        for height in range(start_h, 7, -1):
            candidate = metrics(height)
            if candidate["box_w"] <= avail_w and candidate["box_h"] <= avail_h:
                chosen = candidate
                break
        if chosen is None:
            chosen = metrics(8)
        pad = chosen["pad"]
        symbols = []
        x = pad
        slot = 0
        for i, ch in enumerate(pattern):
            if ch == "D":
                width = chosen["dw"]
                kind = "digit"
                index = slot
                slot += 1
            else:
                width = chosen["cw"]
                kind = "colon"
                index = None
            symbols.append({"kind": kind, "x": x, "w": width, "slot": index})
            x += width
            if i != len(pattern) - 1:
                x += chosen["gap"]
        content_w = chosen["content_w"]
        for symbol in symbols:
            center = symbol["x"] + symbol["w"] * 0.5 - pad
            symbol["frac"] = min(1.0, max(0.0, center / max(1, content_w)))
        chosen["symbols"] = symbols
        chosen["pattern"] = pattern
        chosen["edge"] = edge
        self._clock_layouts[key] = chosen
        return chosen

    @staticmethod
    def _clock_text(show_seconds, now=None):
        now = now or datetime.now()
        return now.strftime("%H:%M:%S" if show_seconds else "%H:%M")

    @staticmethod
    def _lighten(color, amount=0.18):
        return tuple(int(c + (255 - c) * amount) for c in color)

    @staticmethod
    def _draw_7seg_digit(draw, ch, x0, y0, w, h, thick, color, ss, draw_thick=None):
        # Seven-segment masks. Coordinates are in final pixels; multiply by
        # the supersample factor for anti-aliased rounding. `thick` defines
        # the segment centre lines, while `draw_thick` is the pen width — the
        # glow layers use the same geometry with a wider pen.
        segs = {
            "0": "ABCDEF", "1": "BC", "2": "ABGED", "3": "ABGCD",
            "4": "FGBC", "5": "AFGCD", "6": "AFGECD", "7": "ABC",
            "8": "ABCDEFG", "9": "ABCDFG",
        }.get(ch, "")
        dt = thick if draw_thick is None else draw_thick
        ext = max(0.0, (dt - thick) * 0.5)

        def S(v):
            return int(round(v * ss))

        def hbar(xa, xb, yc):
            top = yc - dt * 0.5
            draw.rounded_rectangle(
                [S(xa), S(top), S(xb), S(top + dt)],
                radius=max(1, S(dt * 0.36)), fill=color)

        def vbar(xc, ya, yb):
            left = xc - dt * 0.5
            draw.rounded_rectangle(
                [S(left), S(ya), S(left + dt), S(yb)],
                radius=max(1, S(dt * 0.36)), fill=color)

        gap = thick * 0.70
        hx0 = x0 + gap - ext
        hx1 = x0 + w - gap + ext
        if "A" in segs:
            hbar(hx0, hx1, y0 + thick * 0.5)
        if "G" in segs:
            hbar(hx0, hx1, y0 + h * 0.5)
        if "D" in segs:
            hbar(hx0, hx1, y0 + h - thick * 0.5)
        if "F" in segs:
            vbar(x0 + thick * 0.5, y0 + gap - ext, y0 + h * 0.5 - gap + ext)
        if "E" in segs:
            vbar(x0 + thick * 0.5, y0 + h * 0.5 + gap - ext, y0 + h - gap + ext)
        if "B" in segs:
            vbar(x0 + w - thick * 0.5, y0 + gap - ext, y0 + h * 0.5 - gap + ext)
        if "C" in segs:
            vbar(x0 + w - thick * 0.5, y0 + h * 0.5 + gap - ext, y0 + h - gap + ext)

    @staticmethod
    def _draw_clock_colon(draw, x0, y0, w, h, thick, color, ss, draw_thick=None):
        def S(v):
            return int(round(v * ss))
        dt = thick if draw_thick is None else draw_thick
        dot = max(2.0, thick * 0.9) + (dt - thick)
        cx = x0 + w / 2.0
        for cy in (y0 + h * 0.33, y0 + h * 0.67):
            draw.rounded_rectangle(
                [S(cx - dot / 2.0), S(cy - dot / 2.0),
                 S(cx + dot / 2.0), S(cy + dot / 2.0)],
                radius=max(1, S(dot * 0.36)), fill=color)

    def _clock_layers(self, mode, style_id, show_seconds, now=None):
        layout = self._clock_layout(mode, show_seconds)
        text = self._clock_text(show_seconds, now)
        pal = CLOCK_PALETTES[style_id]
        ss = 2
        bw, bh = layout["box_w"], layout["box_h"]
        colors = []
        for symbol in layout["symbols"]:
            idx = min(255, max(0, int(round(symbol["frac"] * 255))))
            colors.append(tuple(int(v) for v in pal[idx]))
        core_colors = [self._lighten(c, 0.18) for c in colors]
        glow = layout["glow"]
        base_thick = layout["thick"]
        thicknesses = (base_thick + 2 * glow, base_thick + glow, base_thick)
        alphas = (46, 90, 255)
        layers = []
        if mode == "overlay":
            # A dark halo behind the clock keeps the time readable when a
            # bright bar, curve, or waveform passes underneath it. On black
            # areas it is invisible, so the clock still reads as free-standing.
            shadow_thick = base_thick + 2 * glow + 2
            layer = Image.new("RGBA", (bw * ss, bh * ss), (0, 0, 0, 0))
            draw = ImageDraw.Draw(layer)
            y0 = layout["pad"]
            c = (0, 0, 0, 175)
            for symbol, ch in zip(layout["symbols"], text):
                if symbol["kind"] == "digit":
                    self._draw_7seg_digit(
                        draw, ch, symbol["x"], y0, symbol["w"], layout["h"],
                        base_thick, c, ss, draw_thick=shadow_thick)
                else:
                    self._draw_clock_colon(
                        draw, symbol["x"], y0, symbol["w"], layout["h"],
                        base_thick, c, ss, draw_thick=shadow_thick)
            layers.append(layer.resize((bw, bh), Image.Resampling.LANCZOS))
        for thick, alpha in zip(thicknesses, alphas):
            layer = Image.new("RGBA", (bw * ss, bh * ss), (0, 0, 0, 0))
            draw = ImageDraw.Draw(layer)
            y0 = layout["pad"]
            layer_colors = core_colors if alpha == 255 else colors
            for symbol, color, ch in zip(layout["symbols"], layer_colors, text):
                c = (color[0], color[1], color[2], alpha)
                if symbol["kind"] == "digit":
                    self._draw_7seg_digit(
                        draw, ch, symbol["x"], y0, symbol["w"], layout["h"],
                        base_thick, c, ss, draw_thick=thick)
                else:
                    self._draw_clock_colon(
                        draw, symbol["x"], y0, symbol["w"], layout["h"],
                        base_thick, c, ss, draw_thick=thick)
            layers.append(layer.resize((bw, bh), Image.Resampling.LANCZOS))
        out = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        for layer in layers:
            out.alpha_composite(layer)
        return out, layout, text

    def _clock_image(self, mode, style_id, show_seconds, now=None):
        text = self._clock_text(show_seconds, now)
        key = (mode, style_id, bool(show_seconds))
        cached = self._clock_images.get(key)
        if cached is not None and cached[0] == text:
            return cached[1], cached[2]
        image, layout, _ = self._clock_layers(mode, style_id, show_seconds, now)
        self._clock_images[key] = (text, image, layout)
        return image, layout

    def _clock_origin(self, mode, layout, settings):
        if mode == "fullscreen":
            return ((self.W - layout["box_w"]) // 2,
                    (self.H - layout["box_h"]) // 2)
        edge = layout["edge"]
        pos = settings.get("clock_pos", "tr")
        x = self.W - layout["box_w"] - edge if "r" in pos else edge
        y = self.H - layout["box_h"] - edge if "b" in pos else edge
        return max(0, x), max(0, y)

    def _draw_clock(self, img, mode, settings, now=None):
        style_id = settings.get("clock_style", "ice")
        if style_id not in CLOCK_STYLE_IDS:
            style_id = "ice"
        show_seconds = bool(settings.get("clock_seconds", True))
        clock_img, layout = self._clock_image(mode, style_id, show_seconds, now)
        x, y = self._clock_origin(mode, layout, settings)
        img.paste(clock_img, (x, y), clock_img)
        return layout

    def _text(self, d, text, x, y, color, scale=2):
        cx = x
        for ch in text:
            glyph = FONT3x5.get(ch)
            if glyph is None:
                cx += 4 * scale
                continue
            for gy, row in enumerate(glyph):
                for gx, v in enumerate(row):
                    if v == "1":
                        d.rectangle([cx + gx * scale, y + gy * scale,
                                     cx + gx * scale + scale - 1, y + gy * scale + scale - 1], fill=color)
            cx += 4 * scale

    def _topline(self, d, pal, lvl):
        f = 0.28 + 0.6 * max(0.0, min(1.0, lvl))
        for x in range(self.W):
            c = pal[min(255, x * 256 // self.W)]
            d.point((x, 0), fill=(int(c[0] * f), int(c[1] * f), int(c[2] * f)))

    def _wave_overlay(self, d, wave):
        pts = []
        for x in range(self.W):
            yy = int(round(self.wave_center_small + float(wave[x]) * self.wave_amp_small))
            pts.append((x, max(1, min(self.H - 2, yy))))
        d.line(pts, fill=(185, 195, 205), width=1)

    def _step_peaks(self, hvals, active, dt, speed=None):
        speed = self.peak_speed if speed is None else speed
        hvals = np.asarray(hvals, dtype=np.float32)
        if len(self.peaks) != len(hvals):
            self.peaks = np.zeros(len(hvals), dtype=np.float32)
        if active:
            self.peaks = np.maximum(hvals, np.maximum(self.peaks - speed * dt, 0.0))
        return self.peaks

    def _step_up_peaks(self, hvals, active, dt, speed=None):
        """Floating dots that keep rising above the bars and then leave the
        top of the panel. Values are pixel heights, so a value above max_h
        is already outside the bar area."""
        speed = self.peak_up_speed if speed is None else speed
        hvals = np.asarray(hvals, dtype=np.float32)
        if len(self.peaks_up) != len(hvals):
            self.peaks_up = np.zeros(len(hvals), dtype=np.float32)
        if active:
            self.peaks_up = np.maximum(hvals, self.peaks_up + speed * dt)
            self.peaks_up[self.peaks_up > self.H + 4] = 0.0
        return self.peaks_up

    def _step_hold_peaks(self, hvals, active, dt):
        """Peak dots that are pushed up by the bar and disappear when the
        bar catches up with them again (AS1000's "顶起后消失")."""
        hvals = np.asarray(hvals, dtype=np.float32)
        if len(self.hold_peaks) != len(hvals):
            self.hold_peaks = np.zeros(len(hvals), dtype=np.float32)
        if active:
            self.hold_peaks = np.maximum(hvals, self.hold_peaks)
        return self.hold_peaks

    def _particles(self, d, hpx, centers, colors, active, dt, ember=False):
        alive = []
        for p in self.particles:
            p["x"] += p["vx"] * dt
            p["y"] += p["vy"] * dt
            p["life"] -= dt
            if p["life"] > 0 and 0 <= p["x"] < self.W and 1 <= p["y"] < self.H:
                alive.append(p)
        self.particles = alive
        if active:
            h = np.asarray(hpx, dtype=np.float64)
            w = h + 0.5
            tot = w.sum()
            if tot > 0:
                w = w / tot
                for _ in range(2):
                    i = int(self.rng.choice(len(h), p=w))
                    if h[i] <= 0:
                        continue
                    cs = centers[i]
                    cx = cs[int(self.rng.integers(0, len(cs)))]
                    x = cx + int(self.rng.integers(-1, 2))
                    y = self.base - int(h[i]) - int(self.rng.integers(1, 4))
                    life = float(self.rng.uniform(1.2, 2.8))
                    if ember:
                        c = ((255, 230, 140), (255, 170, 40), (255, 90, 0), (255, 255, 220))[
                            int(self.rng.integers(0, 4))]
                        vy = -float(self.rng.uniform(10, 26))
                        vx = float(self.rng.uniform(-6, 6))
                    else:
                        c = colors[i]
                        vy = -float(self.rng.uniform(6, 20))
                        vx = float(self.rng.uniform(-5, 5))
                    self.particles.append({
                        "x": float(x), "y": float(y), "vx": vx, "vy": vy,
                        "life": life, "max": life, "color": c,
                    })
        if len(self.particles) > 160:
            self.particles = self.particles[-160:]
        for p in self.particles:
            fac = max(0.15, p["life"] / p["max"])
            c = p["color"]
            d.point((int(round(p["x"])), int(round(p["y"]))),
                    fill=(int(c[0] * fac), int(c[1] * fac), int(c[2] * fac)))

    def _fire_strip(self, bar_px, hpx):
        key = (bar_px, hpx)
        im = self._fire_strips.get(key)
        if im is not None:
            return im
        us = np.arange(hpx - 1, -1, -1, dtype=np.float32) / float(self.max_h)
        arr = heat_colors(np.clip(us, 0.0, 1.0))
        arr = np.repeat(arr[:, None, :], bar_px, axis=1)
        im = Image.fromarray(arr, "RGB")
        self._fire_strips[key] = im
        return im

    # ---- effects

    def _pal_colors(self, pal, n):
        return [pal[int(i * 255 / max(1, n - 1))] for i in range(n)]

    def _draw_bars_effect(self, img, d, h256, wave, settings, active, dt, pal):
        n = int(settings["bands"])
        placements, centers, n = self._span_layout(n)
        h = self._resample(h256, n)
        hpx = np.round(h * self.max_h).astype(int)
        colors = self._pal_colors(pal, n)
        self._paint_placements(img, d, placements, hpx, pal, n)
        if settings.get("peaks"):
            peaks = self._step_peaks(hpx.astype(np.float32), active, dt)
            step = max(1, n // 72)
            self._peak_markers(d, centers, peaks, stride=step)
        if settings.get("wave_overlay"):
            self._wave_overlay(d, wave)
        if settings.get("particles"):
            self._particles(d, hpx.astype(np.float32), centers, colors, active, dt)

    def _draw_bar_mode(self, img, d, h256, wave, settings, active, dt, pal,
                       style, mirror, float_mode):
        """Shared renderer for the 22 AS1000-style bar presets."""
        placements, centers, n = self._style_layout(style, mirror)
        h = self._resample(h256, n)
        hpx = np.round(h * self.max_h).astype(int)
        colors = self._pal_colors(pal, n)
        self._paint_placements(img, d, placements, hpx, pal, n)
        step = max(1, n // 72)
        size = 2 if BAR_STYLES[style][1] >= 3 else 1
        if settings.get("peaks", True) and float_mode != "none":
            if float_mode in ("fall", "both"):
                peaks = self._step_peaks(hpx.astype(np.float32), active, dt)
                self._peak_markers(d, centers, peaks, stride=step, size=size)
            if float_mode in ("up", "both"):
                up = self._step_up_peaks(hpx.astype(np.float32), active, dt)
                self._peak_markers(d, centers, up, stride=step, size=size)
            if float_mode == "bounce":
                held = self._step_hold_peaks(hpx.astype(np.float32), active, dt)
                self._peak_markers(d, centers, held, stride=step, size=size,
                                   hpx=hpx, require_above=True)
        if settings.get("wave_overlay"):
            self._wave_overlay(d, wave)
        # The no-dot modes stay clean even when star particles are enabled.
        if settings.get("particles") and float_mode != "none":
            self._particles(d, hpx.astype(np.float32), centers, colors, active, dt)

    def _draw_dot_mode(self, img, d, h256, wave, settings, active, dt, pal,
                       long_dots=False):
        """AS1000's short/long single-dot modes: 64 sample points, no bar."""
        placements, centers, n = self._span_layout(min(64, self.W))
        h = self._resample(h256, n)
        hpx = np.round(h * self.max_h).astype(int)
        colors = self._pal_colors(pal, n)
        streak = max(3, self.H // 14) if long_dots else 1
        vertical = self._palette_mode == "vertical"
        for i, x0, x1 in placements:
            cx = (x0 + x1) // 2
            y = max(0, self.base - int(hpx[i]))
            c = colors[i]
            if vertical:
                c = pal[min(255, int((self.base - y) * 255 / max(1, self.base)))]
            if long_dots:
                d.line([(cx, y), (cx, min(self.base, y + streak - 1))], fill=c, width=1)
            else:
                d.point((cx, y), fill=c)
        if settings.get("peaks"):
            peaks = self._step_peaks(hpx.astype(np.float32), active, dt)
            self._peak_markers(d, centers, peaks, stride=max(1, n // 72))
        if settings.get("wave_overlay"):
            self._wave_overlay(d, wave)
        if settings.get("particles"):
            self._particles(d, hpx.astype(np.float32), centers, colors, active, dt)

    def _draw_mirror_effect(self, img, d, h256, wave, settings, active, dt, pal):
        # Legacy 居中对称 mode: keeps the old band-count geometry, but now
        # uses the full width (the old n = W//2 left the last column black)
        # and shares the vertical-gradient / peak helpers with the new modes.
        n = min(int(settings["bands"]), (self.W + 1) // 2)
        h = self._resample(h256, n)
        half = self.W // 2
        cell = max(1, half // n)
        bar_px = cell if cell <= 2 else cell - 1
        hpx = np.round(h * self.max_h).astype(int)
        colors = self._pal_colors(pal, n)
        placements = []
        centers = [[] for _ in range(n)]
        for i in range(n):
            xl = half - (i + 1) * cell
            xr = half + i * cell
            for bx in (xl, xr):
                x0 = max(0, bx)
                x1 = min(self.W - 1, bx + bar_px - 1)
                if x0 <= x1:
                    placements.append((i, x0, x1))
                    centers[i].append((x0 + x1) // 2)
        self._paint_placements(img, d, placements, hpx, pal, n)
        if settings.get("peaks"):
            peaks = self._step_peaks(hpx.astype(np.float32), active, dt)
            step = max(1, n // 72)
            self._peak_markers(d, centers, peaks, stride=step)
        if settings.get("wave_overlay"):
            self._wave_overlay(d, wave)
        if settings.get("particles"):
            self._particles(d, hpx.astype(np.float32), centers, colors, active, dt)

    def _draw_dots_effect(self, img, d, h256, wave, settings, active, dt, pal):
        # 64-column LED dot matrix, spread across the full panel. The old
        # fixed cells left the rightmost columns blank at 175px and made
        # dots wider than their cells at 64px.
        n = min(64, self.W)
        placements, centers, n = self._span_layout(n)
        h = self._resample(h256, n)
        hpx = np.round(h * self.max_h).astype(int)
        colors = self._pal_colors(pal, n)
        dot_w = 2 if self.W >= n * 4 else 1
        dot_h = dot_w
        y_step = max(2, dot_h * 2)
        topy0 = self.base - dot_h + 1
        for i in range(n):
            cx = centers[i][0]
            x0 = max(0, min(self.W - dot_w, cx - dot_w // 2))
            if hpx[i] <= 0:
                continue
            top = self.base - hpx[i] + 1
            topy = topy0
            while topy >= top:
                c = colors[i]
                if self._palette_mode == "vertical":
                    cy = topy + dot_h // 2
                    c = pal[min(255, int((self.base - cy) * 255 / max(1, self.base)))]
                d.rectangle([x0, topy, x0 + dot_w - 1, topy + dot_h - 1], fill=c)
                topy -= y_step
        if settings.get("peaks"):
            peaks = self._step_peaks(hpx.astype(np.float32), active, dt)
            self._peak_markers(d, centers, peaks, stride=max(1, n // 64))
        if settings.get("wave_overlay"):
            self._wave_overlay(d, wave)
        if settings.get("particles"):
            self._particles(d, hpx.astype(np.float32), centers, colors, active, dt)

    def _draw_blocks_effect(self, img, d, h256, wave, settings, active, dt, pal):
        n = 32
        placements, centers, n = self._span_layout(n)
        h = self._resample(h256, n, mode="max")
        lit = np.round(h * 6).astype(int)
        colors = self._pal_colors(pal, n)
        gap = max(1, int(round(self.max_h * 0.033)))
        seg_h = max(2, (self.max_h - 5 * gap) // 6)
        step = seg_h + gap
        vertical = self._palette_mode == "vertical"
        mask = Image.new("L", (self.W, self.H), 0) if vertical else None
        md = ImageDraw.Draw(mask) if mask is not None else None
        xs = {}
        for i, x0, x1 in placements:
            xs[i] = (x0, x1)
            for k in range(lit[i]):
                y1 = self.base - step * k
                y0 = y1 - seg_h + 1
                if y0 >= 1:
                    if vertical:
                        md.rectangle([x0, y0, x1, y1], fill=255)
                    else:
                        d.rectangle([x0, y0, x1, y1], fill=colors[i])
        if vertical and mask is not None:
            img.paste(self._vertical_gradient(pal), (0, 0), mask)
        if settings.get("peaks"):
            peaks = self._step_peaks(lit.astype(np.float32), active, dt, speed=3.0)
            for i in range(n):
                pk = int(round(float(peaks[i])))
                if pk > lit[i] and pk > 0:
                    k = pk - 1
                    y1 = self.base - step * k
                    y0 = y1 - seg_h + 1
                    if y0 >= 1 and i in xs:
                        x0, x1 = xs[i]
                        d.rectangle([x0, y0, x1, y1], fill=(255, 255, 255))
        if settings.get("wave_overlay"):
            self._wave_overlay(d, wave)
        if settings.get("particles"):
            hp = np.maximum(lit * step - gap, 0).astype(np.float32)
            self._particles(d, hp, centers, colors, active, dt)

    def _draw_curve_effect(self, img, d, h256, wave, settings, active, dt, pal):
        # One curve sample per output column: h256 is the analysis array (256
        # bands), not the panel width. Resample so the axis, the particle
        # centres and the sampling weights all have the same length.
        h = np.clip(self._resample(h256, self.W), 0.0, 1.0)
        hpx = np.round(h * self.max_h).astype(int)
        colors = [pal[min(255, x * 256 // self.W)] for x in range(self.W)]
        for x in range(self.W):
            if hpx[x] > 0:
                c = colors[x]
                d.rectangle([x, self.base - hpx[x] + 1, x, self.base],
                            fill=(int(c[0] * 0.5), int(c[1] * 0.5), int(c[2] * 0.5)))
        for x in range(self.W - 1):
            y0 = self.base - int(hpx[x])
            y1 = self.base - int(hpx[x + 1])
            d.line([(x, y0), (x + 1, y1)], fill=colors[x], width=1)
        if settings.get("particles"):
            centers = [[x] for x in range(self.W)]
            self._particles(d, hpx.astype(np.float32), centers, colors, active, dt)

    def _draw_wave_effect(self, img, d, h256, wave, settings, active, dt, pal):
        # Per-frame AGC so quiet passages still show a readable waveform.
        m = float(np.percentile(np.abs(wave), 98.0))
        g = min(5.0, 0.9 / m) if m > 0.005 else 1.0
        wv = np.clip(np.asarray(wave, dtype=np.float32) * g, -1.0, 1.0)
        if active:
            self.wave_hist.append(wv.copy())
            if len(self.wave_hist) > 3:
                self.wave_hist.pop(0)
        for k, hw in enumerate(self.wave_hist[:-1] if active else self.wave_hist):
            shade = 70 + 45 * k
            pts = []
            for x in range(self.W):
                yy = int(round(self.wave_center_big + float(hw[x]) * self.wave_amp_big))
                pts.append((x, max(1, min(self.H - 2, yy))))
            d.line(pts, fill=(shade, shade, shade + 15), width=1)
        for x in range(self.W - 1):
            y0 = int(round(self.wave_center_big + float(wv[x]) * self.wave_amp_big))
            y1 = int(round(self.wave_center_big + float(wv[x + 1]) * self.wave_amp_big))
            y0 = max(1, min(self.H - 2, y0))
            y1 = max(1, min(self.H - 2, y1))
            d.line([(x, y0), (x + 1, y1)], fill=pal[min(255, x * 256 // self.W)], width=1)

    def _draw_fire_effect(self, img, d, h256, wave, settings, active, dt, pal):
        placements, centers, n = self._span_layout(int(settings["bands"]))
        h = self._resample(h256, n)
        hpx = np.round(h * self.max_h).astype(int)
        colors = self._pal_colors(pal, n)
        for i, x0, x1 in placements:
            bar_px = x1 - x0 + 1
            if hpx[i] > 0:
                img.paste(self._fire_strip(bar_px, int(hpx[i])),
                          (x0, self.base - int(hpx[i]) + 1))
        if settings.get("wave_overlay"):
            self._wave_overlay(d, wave)
        if settings.get("particles"):
            self._particles(d, hpx.astype(np.float32), centers, colors, active, dt, ember=True)

    # ---- entry point

    def render(self, bands, wave, settings, text="", active=True, dt=1.0 / 15.0):
        effect = settings.get("effect", "bars")
        clock_mode = settings.get("clock_mode", "off")
        now = datetime.now()
        key = (effect, int(settings.get("bands", 256)),
               settings.get("scale", "log"), clock_mode)
        if key != self._key:
            self._clear()
            self._key = key
        if active:
            self.clock += dt

        W, H = self.W, self.H
        img = Image.new("RGB", (W, H), (0, 0, 0))
        d = ImageDraw.Draw(img)
        if clock_mode == "fullscreen":
            self._draw_clock(img, "fullscreen", settings, now)
        else:
            h256 = np.clip(np.asarray(bands, dtype=np.float32) * float(settings.get("gain", 1.0)), 0.0, 1.0)
            release = 1.0 - 0.6 * (float(settings.get("trail", 0.0)) / 100.0)
            if release < 0.999:
                if active:
                    if self.smooth_prev.shape != h256.shape:
                        self.smooth_prev = np.zeros_like(h256)
                    self.smooth_prev = np.maximum(h256, self.smooth_prev * release)
                elif self.smooth_prev.shape != h256.shape or not self.smooth_prev.any():
                    pass
                if self.smooth_prev.shape == h256.shape and self.smooth_prev.any():
                    h256 = self.smooth_prev
            elif active:
                self.smooth_prev = h256.copy()

            if effect == "wave":
                lvl = min(1.0, float(np.mean(np.abs(wave))) * 2.0)
            else:
                k = max(2, len(h256) // 32)
                lvl = float(np.mean(np.sort(h256)[-k:]))

            pal, pal_spec = self._frame_palette(settings.get("palette", "rainbow"))
            self._palette_id = pal_spec["id"]
            self._palette_mode = pal_spec.get("mode", "horizontal")
            if effect == "bars":
                self._draw_bars_effect(img, d, h256, wave, settings, active, dt, pal)
            elif effect in BAR_MODES:
                cfg = BAR_MODES[effect]
                self._draw_bar_mode(img, d, h256, wave, settings, active, dt, pal,
                                    cfg["style"], cfg["mirror"], cfg["float"])
            elif effect in ("short_dots", "long_dots"):
                self._draw_dot_mode(img, d, h256, wave, settings, active, dt, pal,
                                    long_dots=(effect == "long_dots"))
            elif effect == "mirror":
                self._draw_mirror_effect(img, d, h256, wave, settings, active, dt, pal)
            elif effect == "dots":
                self._draw_dots_effect(img, d, h256, wave, settings, active, dt, pal)
            elif effect == "blocks":
                self._draw_blocks_effect(img, d, h256, wave, settings, active, dt, pal)
            elif effect == "wave":
                self._draw_wave_effect(img, d, h256, wave, settings, active, dt, pal)
            elif effect == "fire":
                self._draw_fire_effect(img, d, h256, wave, settings, active, dt, pal)
            else:
                self._draw_curve_effect(img, d, h256, wave, settings, active, dt, pal)

            if settings.get("topline", True):
                self._topline(d, pal, lvl)

        if text:
            self._text(d, text, 2, 2, self.cyan, 2)
        if clock_mode == "overlay":
            # Drawn after the spectrum (and the debug refresh number) so the
            # time stays readable even when bars or a waveform cross it.
            self._draw_clock(img, "overlay", settings, now)

        raw = img.tobytes()
        b = int(settings.get("brightness", 100.0))
        if b < 100:
            arr = np.frombuffer(raw, dtype=np.uint8).reshape(H, W, 3).astype(np.uint16)
            arr = (arr * max(0, b) // 100).astype(np.uint8)
            raw = arr.tobytes()
        return raw


# --------------------------------------------------------------------------- app

class App:
    def __init__(self, board_host="10.10.10.50", pixel_port=7000):
        self.board_host = board_host
        self.pixel_port = pixel_port
        self.music_dir = os.path.join(BENCH_DIR, "music")
        self.out_dir = os.path.join(BENCH_DIR, "out")
        os.makedirs(self.music_dir, exist_ok=True)
        os.makedirs(self.out_dir, exist_ok=True)
        self.state_file = os.path.join(self.out_dir, "web_state.json")
        self.wav_path = os.path.join(self.out_dir, "spectrum_playback.wav")

        self.lock = threading.RLock()
        self.load_lock = threading.Lock()
        self.settings = dict(DEFAULT_SETTINGS)
        self.settings = merge_settings(self.settings, self._load_persisted().get("settings", {}))
        self.width, self.height = resolution_size(self.settings.get("resolution"))
        saved = self._load_persisted().get("track")
        self._saved_track = saved

        self.track_name = None
        self.pending_track = None
        self.analysis = None
        self.analysis_cache = OrderedDict()
        self.loading = False
        self.load_token = 0
        self.error = None
        self.playing = False
        self.position_ms = 0.0
        self.duration_ms = 0.0
        self.refresh_hz = None
        self.board_online = False
        self.stream_fps = 0.0
        self._tracks = []
        self._dur_cache = {}

        self.renderer = WallRenderer(self.width, self.height, FPS)
        self.player = MciPlayer()
        self.stop_evt = threading.Event()
        self._sock = None

    # ---- persistence

    def _load_persisted(self):
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return {}

    def _persist(self):
        with self.lock:
            data = {"settings": dict(self.settings), "track": self.track_name}
        try:
            tmp = self.state_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.state_file)
        except Exception:
            pass

    # ---- library

    def _seed_library(self):
        try:
            existing = [n for n in os.listdir(self.music_dir) if os.path.splitext(n)[1].lower() in ALLOWED_EXT]
        except Exception:
            existing = []
        if existing:
            return
        try:
            for name in sorted(os.listdir(os.path.dirname(BENCH_DIR)), key=str.casefold):
                if os.path.splitext(name)[1].lower() not in ALLOWED_EXT:
                    continue
                src = os.path.join(os.path.dirname(BENCH_DIR), name)
                dst = os.path.join(self.music_dir, name)
                if os.path.isfile(src) and not os.path.exists(dst):
                    try:
                        import shutil
                        shutil.copy2(src, dst)
                    except Exception:
                        pass
        except Exception:
            pass

    def refresh_tracks(self):
        items = []
        try:
            names = os.listdir(self.music_dir)
        except Exception:
            names = []
        for fn in sorted(names, key=str.casefold):
            if os.path.splitext(fn)[1].lower() not in ALLOWED_EXT:
                continue
            path = os.path.join(self.music_dir, fn)
            if not os.path.isfile(path):
                continue
            try:
                st = os.stat(path)
            except OSError:
                continue
            key = (fn, st.st_mtime_ns, st.st_size)
            dur = self._dur_cache.get(key)
            if dur is None:
                dur = probe_duration(path)
                self._dur_cache[key] = dur
            items.append({"name": fn, "size": st.st_size, "duration": dur})
        with self.lock:
            self._tracks = items

    def _track_path(self, name):
        if not name or os.path.basename(name) != name:
            return None
        path = os.path.join(self.music_dir, name)
        if os.path.isfile(path) and os.path.splitext(name)[1].lower() in ALLOWED_EXT:
            return path
        return None

    def upload_target(self, name):
        safe = sanitize_filename(name)
        if not safe:
            return None
        base, ext = os.path.splitext(safe)
        if ext.lower() not in ALLOWED_EXT:
            return None
        with self.lock:
            final = safe
            n = 2
            while os.path.exists(os.path.join(self.music_dir, final)):
                final = f"{base}-{n}{ext}"
                n += 1
                if n > 999:
                    return None
        return os.path.join(self.music_dir, final), final

    # ---- analysis / loading

    def _get_analysis(self, path):
        try:
            st = os.stat(path)
        except OSError as e:
            raise RuntimeError(f"找不到文件: {e}")
        key = (path, st.st_mtime_ns, st.st_size)
        with self.lock:
            cached = self.analysis_cache.get(key)
            if cached is not None:
                self.analysis_cache.move_to_end(key)
                return cached
        pcm = decode_audio_limited(path)
        analysis = analyze_pcm(pcm)
        with self.lock:
            self.analysis_cache[key] = analysis
            while len(self.analysis_cache) > 3:
                self.analysis_cache.popitem(last=False)
        return analysis

    def select_track(self, name):
        path = self._track_path(name)
        with self.lock:
            if path is None:
                self.error = f"找不到音乐文件: {name}"
                return False
            self.load_token += 1
            token = self.load_token
            self.loading = True
            self.pending_track = name
            self.error = None
            self.playing = False
        try:
            self.player.pause()
        except Exception:
            pass
        threading.Thread(target=self._load_worker, args=(name, token, path), daemon=True).start()
        return True

    def _load_worker(self, name, token, path):
        with self.load_lock:
            with self.lock:
                if token != self.load_token:
                    return
            try:
                analysis = self._get_analysis(path)
                with self.lock:
                    if token != self.load_token:
                        return
                self.player.close()
                make_loop_wav(path, analysis["duration_ms"], self.wav_path)
                with self.lock:
                    if token != self.load_token:
                        return
                    self.player.open(self.wav_path)
                    self.analysis = analysis
                    self.track_name = name
                    self.pending_track = None
                    self.duration_ms = float(analysis["duration_ms"])
                    self.position_ms = 0.0
                    self.playing = True
                    self.loading = False
                    self.error = None
                    self.renderer.reset_state()
                    self.player.play()
                self._persist()
            except Exception as e:
                with self.lock:
                    if token == self.load_token:
                        self.loading = False
                        self.pending_track = None
                        self.error = str(e)

    # ---- transport

    def play_action(self, action="toggle"):
        with self.lock:
            if self.analysis is None or self.loading:
                return
            cur = self.playing
            want = (not cur) if action in (None, "", "toggle") else (action == "play")
            dur = self.duration_ms
        if want == cur:
            return
        try:
            if not want:
                self.player.pause()
            else:
                pos = self.player.position_ms()
                if pos >= dur - 80:
                    self.player.restart()
                elif self.player.mode() == "paused":
                    self.player.resume()
                else:
                    self.player.play()
        except Exception as e:
            with self.lock:
                self.error = str(e)
            return
        with self.lock:
            self.playing = want
            if want:
                self.position_ms = 0.0 if pos >= dur - 80 else float(pos)

    def seek(self, ms):
        with self.lock:
            if self.analysis is None:
                return
            ms = max(0.0, min(float(ms), self.duration_ms))
        try:
            mode = self.player.mode()
            if mode == "playing":
                self.player.pause()
                self.player.seek(ms)
                self.player.resume()
            else:
                self.player.seek(ms)
        except Exception as e:
            with self.lock:
                self.error = str(e)
            return
        with self.lock:
            self.position_ms = ms

    def restart(self):
        with self.lock:
            if self.analysis is None or self.loading:
                return
        try:
            self.player.restart()
        except Exception as e:
            with self.lock:
                self.error = str(e)
            return
        with self.lock:
            self.playing = True
            self.position_ms = 0.0

    def update_settings(self, partial):
        with self.lock:
            old_res = self.settings.get("resolution")
            self.settings = merge_settings(self.settings, partial)
            new_res = self.settings.get("resolution")
            if new_res != old_res:
                self.width, self.height = resolution_size(new_res)
                # A new size means new dimension-derived effect geometry. The
                # stream loop takes the renderer under the same lock, so the
                # swap is atomic with the frame it belongs to.
                self.renderer = WallRenderer(self.width, self.height, FPS)
            out = dict(self.settings)
        self._persist()
        return out

    # ---- refresh rate poller

    def _status_loop(self):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        prev = None
        vals = []
        while not self.stop_evt.is_set():
            online = False
            try:
                url = f"http://{self.board_host}/api/status"
                with opener.open(url, timeout=1.5) as r:
                    js = json.loads(r.read().decode("utf-8", "replace"))
                # The gateware comes up with the pixel DMA OFF after a cold
                # boot. Without this the stream is accepted but the panel stays
                # frozen (firmware/API.md, "POST /api/dma/on").
                if js.get("dma_enabled") == 0:
                    try:
                        req = urllib.request.Request(
                            f"http://{self.board_host}/api/dma/on", data=b"", method="POST")
                        with opener.open(req, timeout=1.5) as r:
                            r.read()
                    except Exception:
                        pass
                rc = js.get("refresh_count")
                clk = js.get("chain", {}).get("clock_ms")
                online = True
                if rc is not None and clk is not None:
                    rc = float(rc)
                    clk = float(clk)
                    if prev is not None:
                        dt = (clk - prev[1]) / 1000.0
                        if dt > 0.1 and rc >= prev[0]:
                            hz = (rc - prev[0]) / dt
                            if 10.0 < hz < 5000.0:
                                vals.append(hz)
                                vals[:] = vals[-3:]
                                with self.lock:
                                    self.refresh_hz = float(np.median(vals))
                    prev = (rc, clk)
            except Exception:
                online = False
            with self.lock:
                self.board_online = online
            self.stop_evt.wait(1.0)

    # ---- render/stream loop

    @staticmethod
    def _refresh_text(settings, hz, online):
        if not settings.get("show_refresh", True):
            return ""
        if not online or not hz:
            return "---"
        return str(int(round(hz)))

    @staticmethod
    def _analysis_frame(analysis, pos_ms, width, scale):
        """Interpolated bands/wave at the current audio position.

        Analysis is solved at 80 fps, while the stream target is 30/60/80.
        Linear interpolation between neighbouring analysis frames smooths the
        quantised MCI millisecond clock and keeps motion continuous even when
        the target is below 80. The previous code picked one 15 fps frame and
        held it, which is a large part of why the old stream looked steppy.
        """
        frames = len(analysis["waves"])
        afps = float(analysis.get("fps", ANALYSIS_FPS))
        fpos = max(0.0, float(pos_ms)) / 1000.0 * afps
        n0 = int(fpos)
        frac = fpos - n0
        i0 = n0 % frames
        i1 = (i0 + 1) % frames
        key = "bands_log" if scale == "log" else "bands_lin"
        bands0 = analysis[key][i0]
        waves0 = analysis["waves"][i0]
        if frac <= 1e-6:
            bands = bands0
            wave = waves0
        else:
            bands = bands0 * (1.0 - frac) + analysis[key][i1] * frac
            wave = waves0 * (1.0 - frac) + analysis["waves"][i1] * frac
        return (np.asarray(bands, dtype=np.float32),
                resample_wave(wave, width))

    def _stream_loop(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
        except Exception:
            pass
        dest = (self.board_host, self.pixel_port)
        frame_id = int(time.time()) & 0xFFFF
        fps_t0 = time.perf_counter()
        fps_count = 0
        last_t = None
        while not self.stop_evt.is_set():
            now = time.perf_counter()
            try:
                with self.lock:
                    analysis = self.analysis
                    settings = dict(self.settings)
                    width = self.width
                    height = self.height
                    renderer = self.renderer
                    playing = self.playing
                    refresh_hz = self.refresh_hz
                    board_online = self.board_online
                text = self._refresh_text(settings, refresh_hz, board_online)
                wave = np.zeros(width, dtype=np.float32)
                if analysis is None:
                    bands = np.zeros(N_BANDS, dtype=np.float32)
                    active = False
                    target = 10.0 if settings.get("clock_mode", "off") != "off" else 2.0
                else:
                    if playing:
                        pos = self.player.position_ms()
                        dur = self.duration_ms
                        if pos >= dur - 40.0:
                            if settings.get("loop", True):
                                self.player.restart()
                                pos = 0
                                with self.lock:
                                    self.position_ms = 0.0
                            else:
                                self.player.pause()
                                playing = False
                                with self.lock:
                                    self.playing = False
                                    self.position_ms = dur
                        else:
                            with self.lock:
                                self.position_ms = float(pos)
                    else:
                        with self.lock:
                            pos = self.position_ms
                    bands, wave = self._analysis_frame(
                        analysis, pos, width, settings.get("scale", "log"))
                    active = playing
                    if playing:
                        target = float(settings.get("target_fps", DEFAULT_TARGET_FPS))
                    else:
                        # A visible clock still needs to tick while the music
                        # is paused; the effect itself is static then.
                        target = 10.0 if settings.get("clock_mode", "off") != "off" else 4.0
                dt = (now - last_t) if last_t is not None else (1.0 / FPS)
                last_t = now
                data = renderer.render(bands, wave, settings, text=text, active=active,
                                       dt=max(0.001, min(0.2, dt)))
                _, dropped = send_frame_paced(
                    sock, data, width, height, frame_id, dest, self.stop_evt)
                if dropped:
                    print(f"warn: dropped {dropped} chunk(s) after retries",
                          file=sys.stderr, flush=True)
                frame_id = (frame_id + 1) & 0xFFFF
                fps_count += 1
                now2 = time.perf_counter()
                if now2 - fps_t0 >= 1.0:
                    with self.lock:
                        self.stream_fps = fps_count / (now2 - fps_t0)
                    fps_t0 = now2
                    fps_count = 0
                # Absolute frame deadline: keep the target exactly, and never
                # repay a late frame with a burst.
                wait_until(now + 1.0 / target, self.stop_evt, spin=0.0010)
            except Exception as e:
                print("stream error:", repr(e), file=sys.stderr, flush=True)
                traceback.print_exc()
                self.stop_evt.wait(0.2)
        try:
            sock.close()
        except Exception:
            pass

    # ---- snapshot / thumbnail

    def thumbnail_png(self, effect):
        if effect not in EFFECT_IDS:
            return None
        with self.lock:
            analysis = self.analysis
            settings = dict(self.settings)
            width = self.width
            height = self.height
            pos = self.position_ms
            hz = self.refresh_hz
            online = self.board_online
        if analysis is None:
            bands = np.zeros(N_BANDS, dtype=np.float32)
            wave = np.zeros(width, dtype=np.float32)
        else:
            bands, wave = self._analysis_frame(
                analysis, pos, width, settings.get("scale", "log"))
        s = dict(settings)
        s["effect"] = effect
        # These cards preview the effect itself. The live overlay/full-screen
        # clock has its own row of preview tiles below the player.
        s["clock_mode"] = "off"
        r = WallRenderer(width, height)
        text = self._refresh_text(s, hz, online)
        data = r.render(bands, wave, s, text=text, active=True, dt=1.0 / ANALYSIS_FPS)
        img = Image.frombytes("RGB", (width, height), data)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()

    def clock_thumbnail_png(self, style):
        if style not in CLOCK_STYLE_IDS:
            return None
        with self.lock:
            settings = dict(self.settings)
            width = self.width
            height = self.height
        s = dict(settings)
        s.update(clock_mode="fullscreen", clock_style=style,
                 show_refresh=False, brightness=100.0)
        r = WallRenderer(width, height)
        bands = np.zeros(N_BANDS, dtype=np.float32)
        wave = np.zeros(width, dtype=np.float32)
        data = r.render(bands, wave, s, text="", active=False,
                        dt=1.0 / ANALYSIS_FPS)
        img = Image.frombytes("RGB", (width, height), data)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()

    def state_snapshot(self):
        with self.lock:
            return {
                "settings": dict(self.settings),
                "resolutions": RESOLUTIONS,
                "width": self.width,
                "height": self.height,
                "effects": EFFECTS,
                "effect_groups": EFFECT_GROUPS,
                "palettes": PALETTE_DEFS,
                "clock_styles": CLOCK_STYLES,
                "clock_modes": CLOCK_MODES,
                "clock_positions": CLOCK_POSITIONS,
                "target_fps_options": TARGET_FPS_OPTIONS,
                "tracks": list(self._tracks),
                "track": self.track_name,
                "pending_track": self.pending_track,
                "loading": self.loading,
                "error": self.error,
                "playing": self.playing,
                "position_ms": int(self.position_ms),
                "duration_ms": int(self.duration_ms),
                "refresh_hz": (int(round(self.refresh_hz)) if self.refresh_hz else None),
                "stream_fps": round(self.stream_fps, 1),
                "board_online": self.board_online,
                "audio_ok": self.player.winmm is not None,
            }

    # ---- lifecycle

    def _initial_track(self):
        with self.lock:
            names = [t["name"] for t in self._tracks]
        if self._saved_track and self._saved_track in names:
            return self._saved_track
        return names[0] if names else None

    def start(self):
        self._seed_library()
        self.refresh_tracks()
        threading.Thread(target=self._status_loop, daemon=True).start()
        threading.Thread(target=self._stream_loop, daemon=True).start()
        name = self._initial_track()
        if name:
            self.select_track(name)
        else:
            with self.lock:
                self.error = "音乐库为空，请在页面里上传音乐"

    def shutdown(self):
        self.stop_evt.set()
        try:
            self.player.shutdown()
        except Exception:
            pass


# --------------------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "WallStudio/1.0"
    protocol_version = "HTTP/1.1"
    app = None
    web_dir = os.path.join(BENCH_DIR, "web")

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _read_json(self):
        try:
            n = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            return None
        if n <= 0:
            return {}
        if n > 2_000_000:
            return None
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return None

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if path in ("/", "/index.html"):
                try:
                    with open(os.path.join(self.web_dir, "index.html"), "rb") as f:
                        self._send(200, f.read(), "text/html; charset=utf-8")
                except Exception as e:
                    self._send(500, f"index.html missing: {e}", "text/plain; charset=utf-8")
                return
            if path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
                return
            if path == "/api/state":
                self._json(self.app.state_snapshot())
                return
            if path == "/api/thumb":
                qs = urllib.parse.parse_qs(parsed.query)
                effect = (qs.get("effect") or [""])[0]
                png = self.app.thumbnail_png(effect)
                if png is None:
                    self._json({"ok": False, "error": "unknown effect"}, 404)
                else:
                    self._send(200, png, "image/png")
                return
            if path == "/api/clock_thumb":
                qs = urllib.parse.parse_qs(parsed.query)
                style = (qs.get("style") or [""])[0]
                png = self.app.clock_thumbnail_png(style)
                if png is None:
                    self._json({"ok": False, "error": "unknown clock style"}, 404)
                else:
                    self._send(200, png, "image/png")
                return
            self._json({"ok": False, "error": "not found"}, 404)
        except Exception as e:
            self._json({"ok": False, "error": str(e)}, 500)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/upload":
                self._handle_upload(parsed)
                return
            data = self._read_json()
            if data is None:
                self._json({"ok": False, "error": "invalid json"}, 400)
                return
            if path == "/api/settings":
                self.app.update_settings(data)
                self._json({"ok": True})
            elif path == "/api/track":
                name = str(data.get("name", ""))
                ok = self.app.select_track(name)
                self._json({"ok": bool(ok), "error": self.app.error if not ok else None})
            elif path == "/api/play":
                self.app.play_action(str(data.get("action", "toggle")))
                self._json({"ok": True})
            elif path == "/api/seek":
                try:
                    ms = int(data.get("ms", 0))
                except (TypeError, ValueError):
                    ms = 0
                self.app.seek(ms)
                self._json({"ok": True})
            elif path == "/api/restart":
                self.app.restart()
                self._json({"ok": True})
            elif path == "/api/refresh":
                self.app.refresh_tracks()
                self._json({"ok": True})
            else:
                self._json({"ok": False, "error": "not found"}, 404)
        except Exception as e:
            self._json({"ok": False, "error": str(e)}, 500)

    def _handle_upload(self, parsed):
        qs = urllib.parse.parse_qs(parsed.query)
        name = (qs.get("name") or [""])[0]
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            self._json({"ok": False, "error": "空文件"}, 400)
            return
        if length > MAX_UPLOAD_BYTES:
            self._json({"ok": False, "error": "文件过大（上限 150 MB）"}, 413)
            return
        target = self.app.upload_target(name)
        if target is None:
            self._json({"ok": False, "error": "不支持的文件类型或文件名"}, 400)
            return
        path, final_name = target
        tmp = path + ".part"
        try:
            remaining = length
            with open(tmp, "wb") as f:
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        break
                    f.write(chunk)
                    remaining -= len(chunk)
            if remaining > 0:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                self._json({"ok": False, "error": "上传中断"}, 400)
                return
            os.replace(tmp, path)
        except Exception as e:
            try:
                os.remove(tmp)
            except OSError:
                pass
            self._json({"ok": False, "error": str(e)}, 500)
            return
        self.app.refresh_tracks()
        self._json({"ok": True, "name": final_name})


def main():
    ap = argparse.ArgumentParser(description="LED Wall Studio web console")
    ap.add_argument("--host", default="0.0.0.0", help="UI listen address (default 0.0.0.0)")
    ap.add_argument("--port", type=int, default=8123, help="UI listen port (default 8123)")
    ap.add_argument("--board", default="10.10.10.50", help="card IPv4 address")
    ap.add_argument("--pixel-port", type=int, default=7000)
    args = ap.parse_args()

    app = App(board_host=args.board, pixel_port=args.pixel_port)
    app.start()
    Handler.app = app

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    srv = Server((args.host, args.port), Handler)
    print(f"LED Wall Studio: http://127.0.0.1:{args.port}/", flush=True)
    if args.host == "0.0.0.0":
        try:
            ips = sorted({ai[4][0] for ai in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)})
            for ip in ips:
                if not ip.startswith("127."):
                    print(f"  also: http://{ip}:{args.port}/", flush=True)
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        app.shutdown()


if __name__ == "__main__":
    main()
