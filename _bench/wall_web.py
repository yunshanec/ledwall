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

import numpy as np
from PIL import Image, ImageDraw

BENCH_DIR = os.path.dirname(os.path.abspath(__file__))
BIN_DIR = os.path.join(BENCH_DIR, "bin")
if os.path.isdir(BIN_DIR) and BIN_DIR not in os.environ.get("PATH", ""):
    os.environ["PATH"] = BIN_DIR + os.pathsep + os.environ.get("PATH", "")

WIDTH = int(os.environ.get("LED_WALL_WIDTH", "175"))
HEIGHT = int(os.environ.get("LED_WALL_HEIGHT", "86"))
FPS = 15.0
SR = 44100
N_BANDS = 256
MAX_SECONDS = 600.0
MAX_UPLOAD_BYTES = 150 * 1024 * 1024
HEADER_FMT = "<2sHBBHH"
MAX_PAYLOAD = 1462
BYTES_PER_CHUNK = (MAX_PAYLOAD // 3) * 3  # 1461 (pixel aligned)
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

PALETTE_DEFS = [
    {"id": "rainbow", "name": "彩虹", "stops": [[255, 0, 190], [255, 55, 0], [255, 205, 0], [40, 255, 90], [0, 220, 255]]},
    {"id": "neon", "name": "霓虹", "stops": [[255, 0, 210], [150, 0, 255], [40, 90, 255], [0, 235, 255]]},
    {"id": "sunset", "name": "日落", "stops": [[110, 0, 160], [255, 0, 120], [255, 110, 0], [255, 220, 80]]},
    {"id": "ocean", "name": "海洋", "stops": [[0, 30, 90], [0, 110, 220], [0, 220, 255], [200, 255, 255]]},
    {"id": "emerald", "name": "翡翠", "stops": [[0, 70, 30], [0, 180, 70], [90, 255, 120], [210, 255, 220]]},
    {"id": "candy", "name": "糖果", "stops": [[255, 100, 170], [255, 170, 100], [255, 240, 120], [120, 220, 255]]},
    {"id": "mono", "name": "银白", "stops": [[255, 255, 255], [150, 150, 150]]},
]

EFFECTS = [
    {"id": "bars", "name": "经典频谱柱", "desc": "频谱柱按频率排列，低音在左，高音在右，支持峰值点、星点和波形叠加。"},
    {"id": "mirror", "name": "居中对称", "desc": "频谱从中心向两侧镜像展开，低音位于中心。"},
    {"id": "dots", "name": "点阵柱", "desc": "64 列 2×2 LED 点阵柱，复古频谱灯风格。"},
    {"id": "blocks", "name": "复古分段", "desc": "32 列、每列 6 段的块状电平表，复古硬件风格。"},
    {"id": "wave", "name": "示波器", "desc": "整屏波形曲线加拖影，不显示频谱柱。"},
    {"id": "fire", "name": "火焰", "desc": "按高度热力渐变的火焰柱，火星向上飘散。"},
    {"id": "curve", "name": "频谱曲线", "desc": "连续曲线轮廓与半透明填充。"},
]
EFFECT_IDS = {e["id"] for e in EFFECTS}

DEFAULT_SETTINGS = {
    "effect": "bars",
    "palette": "rainbow",
    "resolution": DEFAULT_RESOLUTION,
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
}


def build_palette(stops):
    stops = np.asarray(stops, dtype=np.float32) / 255.0
    n = stops.shape[0]
    xs = np.linspace(0.0, 1.0, n)
    xi = np.linspace(0.0, 1.0, 256)
    cols = np.stack([np.interp(xi, xs, stops[:, c]) for c in range(3)], axis=1)
    return (np.clip(cols, 0.0, 1.0) * 255.0).astype(np.uint8)


PALETTES = {d["id"]: build_palette(d["stops"]) for d in PALETTE_DEFS}
PALETTE_LISTS = {k: [tuple(int(v) for v in row) for row in arr] for k, arr in PALETTES.items()}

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
    if partial.get("scale") in ("log", "lin"):
        out["scale"] = partial["scale"]
    for key, lo, hi in (("gain", 0.5, 2.0), ("trail", 0.0, 100.0), ("brightness", 20.0, 100.0)):
        if key in partial:
            try:
                out[key] = float(min(hi, max(lo, float(partial[key]))))
            except (TypeError, ValueError):
                pass
    out["gain"] = round(out["gain"], 2)
    out["trail"] = round(out["trail"], 1)
    out["brightness"] = round(out["brightness"], 1)
    for key in ("peaks", "wave_overlay", "particles", "topline", "show_refresh", "loop"):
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


def _normalise_bands(db, n_bands):
    """Remove each band's static level, map 40 dB to 0..1, smooth, normalise."""
    ref = np.percentile(db, 95, axis=0)
    h = np.clip((db - ref[None, :] + 40.0) / 40.0, 0.0, 1.0)
    out = np.empty_like(h)
    prev = np.zeros(n_bands, dtype=np.float32)
    for i in range(h.shape[0]):
        prev = np.maximum(h[i], prev * 0.78)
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

    bands_log = _normalise_bands(db_log, n_bands)
    bands_lin = _normalise_bands(db_lin, n_bands)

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
        self.smooth_prev = np.zeros(N_BANDS, dtype=np.float32)
        self.particles = []
        self.wave_hist = []
        self.rng = np.random.default_rng(20261217)
        self._key = None
        self._fire_strips = {}
        self.cyan = (0, 225, 255)

    def _clear(self):
        self.peaks = np.zeros(0, dtype=np.float32)
        self.smooth_prev = np.zeros(N_BANDS, dtype=np.float32)
        self.particles = []
        self.wave_hist = []

    def reset_state(self):
        self._clear()
        self._key = None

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
        h = self._resample(h256, n)
        cell, bar_px = self._layout(self.W, n)
        hpx = np.round(h * self.max_h).astype(int)
        colors = self._pal_colors(pal, n)
        centers = []
        for i in range(n):
            x0 = i * cell
            x1 = min(self.W - 1, x0 + bar_px - 1)
            if hpx[i] > 0:
                d.rectangle([x0, self.base - hpx[i] + 1, x1, self.base], fill=colors[i])
            centers.append([x0 + bar_px // 2])
        if settings.get("peaks"):
            peaks = self._step_peaks(hpx.astype(np.float32), active, dt)
            step = max(1, n // 64)
            for i in range(0, n, step):
                pk = int(round(float(peaks[i])))
                if pk > 0:
                    y = self.base - pk
                    if y >= 1:
                        d.point((centers[i][0], y), fill=(255, 255, 255))
        if settings.get("wave_overlay"):
            self._wave_overlay(d, wave)
        if settings.get("particles"):
            self._particles(d, hpx.astype(np.float32), centers, colors, active, dt)

    def _draw_mirror_effect(self, img, d, h256, wave, settings, active, dt, pal):
        n = min(int(settings["bands"]), self.W // 2)
        h = self._resample(h256, n)
        half = self.W // 2
        cell = max(1, half // n)
        bar_px = cell if cell <= 2 else cell - 1
        hpx = np.round(h * self.max_h).astype(int)
        colors = self._pal_colors(pal, n)
        centers = []
        for i in range(n):
            xl = half - (i + 1) * cell
            xr = half + i * cell
            for x0 in (xl, xr):
                if hpx[i] > 0:
                    d.rectangle([x0, self.base - hpx[i] + 1, x0 + bar_px - 1, self.base], fill=colors[i])
            centers.append([xl + bar_px // 2, xr + bar_px // 2])
        if settings.get("peaks"):
            peaks = self._step_peaks(hpx.astype(np.float32), active, dt)
            step = max(1, n // 64)
            for i in range(0, n, step):
                pk = int(round(float(peaks[i])))
                if pk > 0:
                    y = self.base - pk
                    if y >= 1:
                        for cx in centers[i]:
                            d.point((cx, y), fill=(255, 255, 255))
        if settings.get("wave_overlay"):
            self._wave_overlay(d, wave)
        if settings.get("particles"):
            self._particles(d, hpx.astype(np.float32), centers, colors, active, dt)

    def _draw_dots_effect(self, img, d, h256, wave, settings, active, dt, pal):
        # A 64-column LED dot matrix: 2x2 dots with 2px gaps on both axes.
        n = 64
        h = self._resample(h256, n)
        cell = self.W // n  # 4
        dot_w = 2
        xoff = (cell - dot_w) // 2
        hpx = np.round(h * self.max_h).astype(int)
        colors = self._pal_colors(pal, n)
        centers = []
        for i in range(n):
            x0 = i * cell + xoff
            centers.append([i * cell + cell // 2])
            if hpx[i] > 0:
                top = self.base - hpx[i] + 1
                y = self.base - 1
                while y >= top:
                    d.rectangle([x0, y, x0 + dot_w - 1, y + 1], fill=colors[i])
                    y -= 4
        if settings.get("peaks"):
            peaks = self._step_peaks(hpx.astype(np.float32), active, dt)
            step = max(1, n // 64)
            for i in range(0, n, step):
                pk = int(round(float(peaks[i])))
                if pk > 0:
                    y = self.base - pk
                    if y >= 1:
                        d.point((centers[i][0], y), fill=(255, 255, 255))
        if settings.get("wave_overlay"):
            self._wave_overlay(d, wave)
        if settings.get("particles"):
            self._particles(d, hpx.astype(np.float32), centers, colors, active, dt)

    def _draw_blocks_effect(self, img, d, h256, wave, settings, active, dt, pal):
        n = 32
        h = self._resample(h256, n, mode="max")
        lit = np.round(h * 6).astype(int)
        cell = self.W // n
        bar_px = cell - 2
        colors = self._pal_colors(pal, n)
        centers = []
        for i in range(n):
            x0 = i * cell
            x1 = min(self.W - 1, x0 + bar_px - 1)
            centers.append([x0 + bar_px // 2])
            for k in range(lit[i]):
                y1 = self.base - 8 * k
                y0 = y1 - 5
                if y0 >= 1:
                    d.rectangle([x0, y0, x1, y1], fill=colors[i])
        if settings.get("peaks"):
            peaks = self._step_peaks(lit.astype(np.float32), active, dt, speed=3.0)
            for i in range(n):
                pk = int(round(float(peaks[i])))
                if pk > lit[i] and pk > 0:
                    k = pk - 1
                    y1 = self.base - 8 * k
                    y0 = y1 - 5
                    if y0 >= 1:
                        x0 = i * cell
                        d.rectangle([x0, y0, x0 + bar_px - 1, y1], fill=(255, 255, 255))
        if settings.get("wave_overlay"):
            self._wave_overlay(d, wave)
        if settings.get("particles"):
            hp = np.maximum(lit * 8 - 2, 0).astype(np.float32)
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
        n = int(settings["bands"])
        h = self._resample(h256, n)
        cell, bar_px = self._layout(self.W, n)
        hpx = np.round(h * self.max_h).astype(int)
        centers = []
        colors = self._pal_colors(pal, n)
        for i in range(n):
            x0 = i * cell
            if hpx[i] > 0:
                img.paste(self._fire_strip(bar_px, int(hpx[i])), (x0, self.base - int(hpx[i]) + 1))
            centers.append([x0 + bar_px // 2])
        if settings.get("wave_overlay"):
            self._wave_overlay(d, wave)
        if settings.get("particles"):
            self._particles(d, hpx.astype(np.float32), centers, colors, active, dt, ember=True)

    # ---- entry point

    def render(self, bands, wave, settings, text="", active=True, dt=1.0 / 15.0):
        effect = settings.get("effect", "bars")
        key = (effect, int(settings.get("bands", 256)), settings.get("scale", "log"))
        if key != self._key:
            self._clear()
            self._key = key

        W, H = self.W, self.H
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

        pal = PALETTE_LISTS.get(settings.get("palette", "rainbow"), PALETTE_LISTS["rainbow"])
        img = Image.new("RGB", (W, H), (0, 0, 0))
        d = ImageDraw.Draw(img)
        if effect == "bars":
            self._draw_bars_effect(img, d, h256, wave, settings, active, dt, pal)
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

    def _stream_loop(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
        except Exception:
            pass
        dest = (self.board_host, self.pixel_port)
        frame_id = int(time.time()) & 0xFFFF
        fps_t0 = time.monotonic()
        fps_count = 0
        last_t = None
        while not self.stop_evt.is_set():
            now = time.monotonic()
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
                    target = 2.0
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
                    frames = len(analysis["waves"])
                    idx = int((pos / 1000.0) * FPS) % frames
                    key = "bands_log" if settings.get("scale", "log") == "log" else "bands_lin"
                    bands = analysis[key][idx]
                    wave = resample_wave(analysis["waves"][idx], width)
                    active = playing
                    target = FPS if playing else 4.0
                dt = (now - last_t) if last_t is not None else (1.0 / FPS)
                last_t = now
                data = renderer.render(bands, wave, settings, text=text, active=active,
                                       dt=max(0.001, min(0.2, dt)))
                n_chunks = (width * height * 3 + BYTES_PER_CHUNK - 1) // BYTES_PER_CHUNK
                chunk_delay = (0.82 / target) / n_chunks
                for k in range(n_chunks):
                    chunk = data[k * BYTES_PER_CHUNK:(k + 1) * BYTES_PER_CHUNK]
                    hdr = struct.pack(HEADER_FMT, b"BM", frame_id, k, n_chunks, width, height)
                    if not send_packet(sock, hdr + chunk, dest):
                        print("warn: dropped a chunk after retries", file=sys.stderr, flush=True)
                    if k < n_chunks - 1:
                        time.sleep(chunk_delay)
                frame_id = (frame_id + 1) & 0xFFFF
                fps_count += 1
                now2 = time.monotonic()
                if now2 - fps_t0 >= 1.0:
                    with self.lock:
                        self.stream_fps = fps_count / (now2 - fps_t0)
                    fps_t0 = now2
                    fps_count = 0
                rem = (1.0 / target) - (time.monotonic() - now)
                if rem > 0:
                    self.stop_evt.wait(rem)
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
            frames = len(analysis["waves"])
            idx = int((pos / 1000.0) * FPS) % frames
            key = "bands_log" if settings.get("scale", "log") == "log" else "bands_lin"
            bands = analysis[key][idx]
            wave = resample_wave(analysis["waves"][idx], width)
        s = dict(settings)
        s["effect"] = effect
        r = WallRenderer(width, height)
        text = self._refresh_text(s, hz, online)
        data = r.render(bands, wave, s, text=text, active=False, dt=1.0 / FPS)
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
                "palettes": PALETTE_DEFS,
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
