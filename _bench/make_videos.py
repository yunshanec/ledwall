#!/usr/bin/env python3
"""Generate original 256x64 looping videos for the LED wall.

The clips are rendered procedurally at 2x supersampling with Pillow/numpy and
encoded by ffmpeg (video + original synthesized soundtrack).  No stock footage
is used.

Examples:
    python make_videos.py --font-test
    python make_videos.py --preview neon_type --times 0,2,4
    python make_videos.py --clip neon_type
    python make_videos.py --all
"""
from __future__ import annotations

import argparse
import math
import os
import shutil
import subprocess
import sys
import time
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage
from scipy.io import wavfile

BENCH = Path(__file__).resolve().parent
BIN = BENCH / "bin"
if BIN.is_dir():
    os.environ["PATH"] = str(BIN) + os.pathsep + os.environ.get("PATH", "")
FFMPEG = shutil.which("ffmpeg") or str(BIN / "ffmpeg.exe")
VIDEO_DIR = BENCH / "videos"
OUT_DIR = BENCH / "out" / "video_build"
PREVIEW_DIR = BENCH / "out" / "video_preview"
AUDIO_DIR = BENCH / "out" / "video_audio"

W, H = 256, 64
SS = 2
RW, RH = W * SS, H * SS
FPS = 24
SR = 44100

YY, XX = np.mgrid[0:RH, 0:RW].astype(np.float32)
XF = XX / SS
YF = YY / SS

FONT_CN = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_CN_HEI = r"C:\Windows\Fonts\simhei.ttf"
FONT_EN = r"C:\Windows\Fonts\impact.ttf"
FONT_LATIN = r"C:\Windows\Fonts\arialbd.ttf"
FONT_LIGHT = r"C:\Windows\Fonts\segoeuil.ttf"


# --------------------------------------------------------------------------
# small math helpers
# --------------------------------------------------------------------------

def clamp01(x):
    return np.clip(x, 0.0, 1.0).astype(np.float32)


def smoothstep(a, b, x):
    t = clamp01((x - a) / (b - a))
    return t * t * (3.0 - 2.0 * t)


def ease_out_cubic(x):
    x = min(max(x, 0.0), 1.0)
    return 1.0 - (1.0 - x) ** 3


def ease_out_back(x, overshoot=1.35):
    x = min(max(x, 0.0), 1.0)
    c3 = overshoot + 1.0
    return 1.0 + c3 * (x - 1.0) ** 3 + overshoot * (x - 1.0) ** 2


def ease_in_out(x):
    x = min(max(x, 0.0), 1.0)
    return x * x * (3.0 - 2.0 * x)


def rgb(*c):
    return np.array(c, dtype=np.float32)


def mix_color(a, b, t):
    return a * (1.0 - t) + b * t


# --------------------------------------------------------------------------
# palettes / backgrounds
# --------------------------------------------------------------------------

def make_palette(stops, n=1024):
    """stops: [(pos, (r,g,b)), ...] -> (n,3) float32 RGB 0..255."""
    pos = np.array([s[0] for s in stops], dtype=np.float32)
    cols = np.array([s[1] for s in stops], dtype=np.float32)
    x = np.linspace(0.0, 1.0, n, dtype=np.float32)
    out = np.empty((n, 3), dtype=np.float32)
    for c in range(3):
        out[:, c] = np.interp(x, pos, cols[:, c])
    return out


@lru_cache(maxsize=32)
def _palette_cached(stops_key, n=1024):
    return make_palette(stops_key, n)


def gradient_background(stops, t=0.0, phase=0.0, angle=-24.0, speed=0.06,
                        stripes=0.06, highlight=0.10, cycles=1.0):
    """Smooth multi-stop gradient with a slow drift, faint diagonal bands and a
    soft moving highlight.  Returns (RH, RW, 3) float32 0..255."""
    stops_key = tuple((p, tuple(c)) for p, c in stops)
    pal = _palette_cached(stops_key)
    ang = math.radians(angle)
    u = (math.cos(ang) * (XF / W) + math.sin(ang) * (YF / H)) * cycles
    u = (u + phase + speed * t) % 1.0
    idx = (u * (len(pal) - 1)).astype(np.int32)
    frame = pal[idx].copy()
    if stripes:
        band = 0.5 + 0.5 * np.sin(2 * math.pi * (XF / W * 2.3 + YF / H * 1.1 + t * 0.16))
        frame *= (1.0 - stripes + stripes * band)[..., None]
    if highlight:
        cx = (0.5 + 0.38 * math.sin(2 * math.pi * 0.09 * t + 0.4)) * W
        cy = H * (0.24 + 0.10 * math.sin(2 * math.pi * 0.13 * t))
        glow = np.exp(-((XF - cx) / (W * 0.34)) ** 2 - ((YF - cy) / (H * 0.75)) ** 2)
        frame += glow[..., None] * (255.0 * highlight)
    return np.clip(frame, 0, 255)


# --------------------------------------------------------------------------
# text rendering
# --------------------------------------------------------------------------

@lru_cache(maxsize=64)
def _font_cached(path, size, index):
    try:
        return ImageFont.truetype(path, size, index=index)
    except OSError:
        return ImageFont.truetype(path, size)


def render_text(text, font_path, size, fill=(255, 255, 255), stroke=(0, 0, 0),
                stroke_width=0, tracking=0, index=0):
    """Render text to a tightly cropped RGBA sprite (high-res pixels)."""
    font = _font_cached(font_path, int(size), index)
    asc, desc = font.getmetrics()
    pad = int(stroke_width) + 8
    if tracking:
        total = sum(font.getlength(ch) + tracking for ch in text) - tracking
    else:
        total = font.getlength(text)
    layer_w = int(total + pad * 2 + 24)
    layer_h = int(asc + desc + pad * 2 + 24)
    layer = Image.new("RGBA", (max(1, layer_w), max(1, layer_h)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    x = float(pad + 8)
    y = float(pad + 8)
    if tracking:
        for ch in text:
            draw.text((x, y), ch, font=font, fill=fill, stroke_width=stroke_width,
                      stroke_fill=stroke)
            x += font.getlength(ch) + tracking
    else:
        draw.text((x, y), text, font=font, fill=fill, stroke_width=stroke_width,
                  stroke_fill=stroke)
    bbox = layer.getbbox()
    if bbox is None:
        return Image.new("RGBA", (1, 1), (0, 0, 0, 0))
    return layer.crop(bbox)


@lru_cache(maxsize=128)
def _fit_text_cached(text, font_path, max_w, max_h, stroke_width, tracking, index,
                     fill, stroke, start):
    for size in range(int(start), 7, -1):
        sprite = render_text(text, font_path, size, fill=fill, stroke=stroke,
                             stroke_width=stroke_width, tracking=tracking, index=index)
        if sprite.width <= max_w and sprite.height <= max_h:
            return sprite, size
    sprite = render_text(text, font_path, 8, fill=fill, stroke=stroke,
                         stroke_width=stroke_width, tracking=tracking, index=index)
    return sprite, 8


def fit_text(text, font_path, max_w, max_h, fill=(255, 255, 255), stroke=(0, 0, 0),
             stroke_width=0, tracking=0, index=0, start=220):
    """Largest text sprite that fits inside max_w x max_h (high-res pixels)."""
    return _fit_text_cached(text, font_path, int(max_w), int(max_h), int(stroke_width),
                            float(tracking), index, tuple(fill), tuple(stroke), int(start))


def _overlay_rgba(dst, arr, x0, y0, opacity=1.0):
    """Alpha-composite a float RGBA image (0..255) at integer (x0, y0)."""
    h, w = arr.shape[:2]
    x1, y1 = x0 + w, y0 + h
    dx0, dy0 = max(0, x0), max(0, y0)
    dx1, dy1 = min(dst.shape[1], x1), min(dst.shape[0], y1)
    if dx1 <= dx0 or dy1 <= dy0:
        return
    sx0, sy0 = dx0 - x0, dy0 - y0
    sub = arr[sy0:sy0 + (dy1 - dy0), sx0:sx0 + (dx1 - dx0)]
    a = sub[..., 3:4] / 255.0 * opacity
    dst[dy0:dy1, dx0:dx1] = dst[dy0:dy1, dx0:dx1] * (1.0 - a) + sub[..., :3] * a


def blit_sprite(frame, sprite, cx, cy, opacity=1.0, scale=1.0):
    """Composite sprite centered on final-pixel coordinate (cx, cy)."""
    if scale != 1.0:
        sw = max(1, int(round(sprite.width * scale)))
        sh = max(1, int(round(sprite.height * scale)))
        sprite = sprite.resize((sw, sh), Image.Resampling.LANCZOS)
    arr = np.asarray(sprite).astype(np.float32)
    x0 = int(round(cx * SS - sprite.width / 2))
    y0 = int(round(cy * SS - sprite.height / 2))
    _overlay_rgba(frame, arr, x0, y0, opacity)


def glow_sprite(frame, sprite, cx, cy, color, sigma=5.0, strength=0.6, scale=1.0):
    """Add an additive blurred glow derived from sprite alpha."""
    if scale != 1.0:
        sw = max(1, int(round(sprite.width * scale)))
        sh = max(1, int(round(sprite.height * scale)))
        sprite = sprite.resize((sw, sh), Image.Resampling.LANCZOS)
    alpha = np.asarray(sprite)[..., 3].astype(np.float32)
    pad = int(sigma * 3)
    alpha = np.pad(alpha, pad)
    blurred = ndimage.gaussian_filter(alpha, sigma=sigma)
    x0 = int(round(cx * SS - sprite.width / 2)) - pad
    y0 = int(round(cy * SS - sprite.height / 2)) - pad
    h, w = blurred.shape
    dx0, dy0 = max(0, x0), max(0, y0)
    dx1, dy1 = min(frame.shape[1], x0 + w), min(frame.shape[0], y0 + h)
    if dx1 <= dx0 or dy1 <= dy0:
        return
    sx0, sy0 = dx0 - x0, dy0 - y0
    g = blurred[sy0:sy0 + (dy1 - dy0), sx0:sx0 + (dx1 - dx0)] / 255.0
    col = np.array(color, dtype=np.float32)
    frame[dy0:dy1, dx0:dx1] += g[..., None] * col * strength


def downsample(frame):
    img = Image.fromarray(np.uint8(np.clip(frame, 0, 255)))
    img = img.resize((W, H), Image.Resampling.LANCZOS)
    return np.asarray(img, dtype=np.uint8)


# --------------------------------------------------------------------------
# preview/encode helpers
# --------------------------------------------------------------------------

def save_preview(name, fn, times, tile_scale=3, cols=2):
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    tiles = []
    for t in times:
        frame = downsample(fn(float(t), int(round(t * FPS)), int(round(16 * FPS))))
        img = Image.fromarray(frame).resize((W * tile_scale, H * tile_scale), Image.Resampling.NEAREST)
        tiles.append((t, img))
    tw, th = W * tile_scale, H * tile_scale
    label_h = 18
    rows = (len(tiles) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * tw, rows * (th + label_h)), (14, 14, 18))
    draw = ImageDraw.Draw(sheet)
    for i, (t, img) in enumerate(tiles):
        x = (i % cols) * tw
        y = (i // cols) * (th + label_h)
        sheet.paste(img, (x, y + label_h))
        draw.text((x + 6, y + 3), f"{name}  t={t:.2f}s", fill=(200, 200, 210))
    p = PREVIEW_DIR / f"{name}_sheet.png"
    sheet.save(p)
    print(p)


def clip_total_frames(name):
    return int(round(CLIP_DURATION[name] * FPS))


def audio_for_clip(name):
    p = AUDIO_DIR / f"{name}.wav"
    return p if p.exists() else None


def _open_encoder(out_path, duration, audio_path=None):
    VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-"]
    if audio_path:
        cmd += ["-i", str(audio_path)]
    cmd += ["-map", "0:v:0"]
    if audio_path:
        cmd += ["-map", "1:a:0"]
    cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p",
            "-profile:v", "high", "-g", "48", "-bf", "2", "-movflags", "+faststart"]
    if audio_path:
        cmd += ["-c:a", "aac", "-b:a", "192k"]
    cmd += ["-t", f"{duration:.3f}", str(out_path)]
    return subprocess.Popen(cmd, stdin=subprocess.PIPE)


def _pump_frames(proc, names):
    t0 = time.monotonic()
    done = 0
    for name in names:
        fn = CLIPS[name]
        nframes = clip_total_frames(name)
        for i in range(nframes):
            frame = fn(i / FPS, i, nframes)
            proc.stdin.write(downsample(frame).tobytes())
            done += 1
            if done % 96 == 0:
                print(f"  {name}: frame {i+1}/{nframes} (total {done}, {time.monotonic()-t0:.1f}s)", flush=True)
    proc.stdin.close()
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"ffmpeg failed (exit {rc})")
    return done


def encode_clip(name, use_audio=True):
    audio_path = audio_for_clip(name) if use_audio else None
    nframes = clip_total_frames(name)
    out_path = VIDEO_DIR / f"{name}_256x64.mp4"
    print("encoding", name, "->", out_path, "(audio: %s)" % (audio_path.name if audio_path else "none"))
    proc = _open_encoder(out_path, CLIP_DURATION[name], audio_path)
    done = _pump_frames(proc, [name])
    print(f"done {name}: {done} frames, {out_path.stat().st_size} bytes")


def _concat_wavs(names, out_path):
    parts = []
    sr = None
    for name in names:
        path = AUDIO_DIR / f"{name}.wav"
        if not path.exists():
            return None
        rate, data = wavfile.read(path)
        if sr is None:
            sr = rate
        elif rate != sr:
            return None
        parts.append(data)
    if not parts:
        return None
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wavfile.write(out_path, sr, np.concatenate(parts, axis=0))
    return out_path


def encode_showreel(order=None, use_audio=True, out_name="showreel_256x64.mp4",
                    audio_name="showreel.wav"):
    order = order or ["neon_type", "retro_sun", "aurora_forest", "warp"]
    audio = _concat_wavs(order, AUDIO_DIR / audio_name) if use_audio else None
    duration = sum(CLIP_DURATION[n] for n in order)
    out_path = VIDEO_DIR / out_name
    print("encoding showreel", order, "->", out_path, "(audio: %s)" % (audio.name if audio else "none"))
    proc = _open_encoder(out_path, duration, audio)
    done = _pump_frames(proc, order)
    print(f"done showreel: {done} frames, {out_path.stat().st_size} bytes")


def add_sparkle(frame, cx, cy, size, strength, color=(255, 255, 255)):
    """Additive four-point twinkle (coordinates in final pixels)."""
    radius = int(math.ceil(size * 2.5 * SS)) + 2
    x0, y0 = int(round(cx * SS)) - radius, int(round(cy * SS)) - radius
    x1, y1 = x0 + 2 * radius + 1, y0 + 2 * radius + 1
    dx0, dy0 = max(0, x0), max(0, y0)
    dx1, dy1 = min(frame.shape[1], x1), min(frame.shape[0], y1)
    if dx1 <= dx0 or dy1 <= dy0:
        return
    yy, xx = np.mgrid[dy0:dy1, dx0:dx1].astype(np.float32)
    dx = np.abs(xx / SS - cx)
    dy = np.abs(yy / SS - cy)
    arm_h = np.clip(1.0 - dx / max(size, 0.1), 0, 1) * np.exp(-(dy / 0.55) ** 2)
    arm_v = np.clip(1.0 - dy / max(size, 0.1), 0, 1) * np.exp(-(dx / 0.55) ** 2)
    core = np.exp(-(dx * dx + dy * dy) / 0.8)
    mask = clamp01(arm_h + arm_v + core)
    frame[dy0:dy1, dx0:dx1] += mask[..., None] * np.array(color, dtype=np.float32) * strength


def add_dot(frame, cx, cy, radius, color, alpha=1.0, glow=0.0):
    """Additive antialiased LED dot with optional soft halo."""
    r = int(math.ceil((radius + glow * 2.5) * SS)) + 2
    x0, y0 = int(round(cx * SS)) - r, int(round(cy * SS)) - r
    x1, y1 = x0 + 2 * r + 1, y0 + 2 * r + 1
    dx0, dy0 = max(0, x0), max(0, y0)
    dx1, dy1 = min(frame.shape[1], x1), min(frame.shape[0], y1)
    if dx1 <= dx0 or dy1 <= dy0:
        return
    yy, xx = np.mgrid[dy0:dy1, dx0:dx1].astype(np.float32)
    d = np.sqrt((xx / SS - cx) ** 2 + (yy / SS - cy) ** 2)
    core = 1.0 - smoothstep(radius - 0.55, radius + 0.55, d)
    mask = core * alpha
    if glow > 0:
        mask = mask + np.exp(-(d / glow) ** 2) * alpha * 0.35
    frame[dy0:dy1, dx0:dx1] += clamp01(mask)[..., None] * np.array(color, dtype=np.float32)


def dark_neon_background(t):
    frame = gradient_background(
        [(0.0, (6, 3, 24)), (0.45, (20, 4, 48)), (0.8, (10, 6, 44)), (1.0, (2, 12, 34))],
        t, angle=-34, speed=0.035, stripes=0.03, highlight=0.0)
    blobs = [
        ((235, 0, 150), 0.20, 0.22, 0.17, 0.70, 0.11, 0.00, 62.0, 34.0, 0.72),
        ((0, 150, 255), 0.83, 0.80, 0.14, 0.55, 0.09, 0.35, 58.0, 34.0, 0.62),
        ((130, 30, 255), 0.55, 0.10, 0.18, 0.50, 0.07, 0.60, 48.0, 26.0, 0.48),
    ]
    for col, fx, fy, ax, ay, speed, phase, sx, sy, gain in blobs:
        cx = (fx + ax * math.sin(2 * math.pi * speed * t + phase)) * W
        cy = (fy + ay * math.cos(2 * math.pi * speed * 0.8 * t + phase * 1.3)) * H
        g = np.exp(-((XF - cx) / sx) ** 2 - ((YF - cy) / sy) ** 2)
        frame += g[..., None] * np.array(col, dtype=np.float32) * gain
    # thin moving scan lines
    lines = 0.5 + 0.5 * np.sin(2 * math.pi * (YF / H * 7.0 - t * 0.45))
    frame += smoothstep(0.93, 1.0, lines)[..., None] * np.array([34, 14, 70], dtype=np.float32)
    return np.clip(frame, 0, 255)


# --------------------------------------------------------------------------
# clip 1: kinetic typography
# --------------------------------------------------------------------------

NEON_PALETTES = [
    [(0.00, (255, 0, 166)), (0.22, (255, 42, 92)), (0.48, (255, 118, 26)),
     (0.74, (255, 198, 46)), (1.00, (255, 240, 122))],
    [(0.00, (10, 252, 238)), (0.28, (0, 142, 255)), (0.55, (62, 60, 255)),
     (0.80, (158, 32, 255)), (1.00, (255, 64, 198))],
    [(0.00, (0, 250, 172)), (0.25, (40, 250, 88)), (0.48, (168, 250, 30)),
     (0.72, (255, 220, 36)), (1.00, (255, 112, 12))],
]
NEON_BG = [
    dict(angle=-24, speed=0.065, phase=0.00),
    dict(angle=26, speed=-0.065, phase=0.37),
    dict(angle=-32, speed=0.060, phase=0.63),
]
NEON_SCENES = [
    dict(title="点亮灵感", sub="LIGHT UP YOUR IDEA", direction="left"),
    dict(title="精彩继续", sub="KEEP IT SHINING", direction="right"),
    dict(title="未来已来", sub="THE FUTURE IS BRIGHT", direction="up"),
]

TITLE_W = W * SS - 24
TITLE_H = 84
TITLE_CY = 28.5
SUB_W = W * SS - 72
SUB_H = 24
SUB_CY = 57.0
SUB_H_CN = 30


def neon_title_frame(t, tl, scene, pulse):
    """Return background + title/subtitle for scenes 0-2."""
    cfg = NEON_SCENES[scene]
    bg = NEON_BG[scene]
    frame = gradient_background(NEON_PALETTES[scene], t, phase=bg["phase"],
                                angle=bg["angle"], speed=bg["speed"])
    frame *= 0.978 + 0.045 * pulse

    title, _size = fit_text(cfg["title"], FONT_CN, TITLE_W, TITLE_H, stroke_width=5)
    sub, _ssize = fit_text(cfg["sub"], FONT_LATIN, SUB_W, SUB_H, stroke_width=2,
                           tracking=4.0, fill=(255, 255, 255))
    tw, th = title.width / SS, title.height / SS
    if cfg["direction"] == "left":
        p = ease_out_back(min(tl / 0.60, 1.0), 0.45)
        cx = W / 2 + (1.0 - p) * -(W / 2 + tw / 2 + 18)
        cy = TITLE_CY
    elif cfg["direction"] == "right":
        p = ease_out_back(min(tl / 0.60, 1.0), 0.45)
        cx = W / 2 + (1.0 - p) * (W / 2 + tw / 2 + 18)
        cy = TITLE_CY
    else:
        p = ease_out_back(min(tl / 0.62, 1.0), 0.75)
        cx = W / 2
        cy = TITLE_CY + (1.0 - p) * 34
    cx += 1.2 * math.sin(2 * math.pi * 0.21 * t + scene * 1.7)
    cy += 0.7 * math.sin(2 * math.pi * 0.17 * t + scene * 0.9)
    scale = (0.72 + 0.28 * p) * (1.0 + 0.012 * pulse) if cfg["direction"] == "up" else (1.0 + 0.012 * pulse)
    blit_sprite(frame, title, cx, cy, scale=scale)

    top = smoothstep(0.40, 0.78, tl)
    sub_cy = SUB_CY + (1.0 - top) * 4.0
    blit_sprite(frame, sub, W / 2, sub_cy, opacity=top)

    # sparkles in the corners
    sparkle_cfg = [
        [(22.0, 14.0, 4.0, 0.10), (232.0, 50.0, 3.2, 0.45), (34.0, 52.0, 2.6, 0.80)],
        [(30.0, 16.0, 3.6, 0.30), (224.0, 12.0, 3.0, 0.65), (228.0, 52.0, 2.8, 0.05)],
        [(20.0, 50.0, 3.4, 0.50), (236.0, 16.0, 4.0, 0.20), (40.0, 18.0, 2.6, 0.85)],
    ][scene]
    for sx, sy, size, phase in sparkle_cfg:
        twinkle = 0.30 + 0.70 * (0.5 + 0.5 * math.sin(2 * math.pi * (0.85 * t + phase)))
        add_sparkle(frame, sx, sy, size, 0.75 * twinkle)
    return frame


def neon_type(t, i, n):
    scene = int(t // 4.0) % 4
    tl = t - (t // 4.0) * 4.0
    beat = (t / 0.5) % 1.0
    pulse = math.exp(-beat * 5.0)
    if scene < 3:
        frame = neon_title_frame(t, tl, scene, pulse)
    else:
        frame = dark_neon_background(t)
        frame *= 0.975 + 0.05 * pulse
        # Two kinetic words with a stream of dots between them.
        full = "NEVER......STOP"
        _sprite, size = fit_text(full, FONT_EN, TITLE_W, TITLE_H, stroke_width=5)
        never = render_text("NEVER", FONT_EN, size, stroke_width=5)
        stop = render_text("STOP", FONT_EN, size, stroke_width=5)
        nw, sw = never.width / SS, stop.width / SS
        p = ease_out_back(min(tl / 0.62, 1.0), 0.45)
        tx1 = 12.0 + nw / 2 + (1.0 - p) * -(W * 0.8)
        tx2 = W - 12.0 - sw / 2 + (1.0 - p) * (W * 0.8)
        ty = 28.0 + 0.7 * math.sin(2 * math.pi * 0.17 * t + 2.2)
        glow_sprite(frame, never, tx1, ty, (255, 30, 160), sigma=7.0, strength=0.55)
        glow_sprite(frame, stop, tx2, ty, (0, 190, 255), sigma=7.0, strength=0.50)
        blit_sprite(frame, never, tx1, ty)
        blit_sprite(frame, stop, tx2, ty)
        dot_start = 12.0 + nw + 7.0
        dot_end = W - 12.0 - sw - 7.0
        dot_cx = (dot_start + dot_end) / 2
        dot_cy = 39.0 + (0.4 * math.sin(2 * math.pi * 0.5 * t))
        dot_area = max(8.0, dot_end - dot_start)
        dot_opacity = smoothstep(0.42, 0.85, tl)
        dots_visible = int(6 * smoothstep(0.35, 0.8, tl))
        if dot_opacity > 0.01:
            travel = (t * 14.0) % dot_area
            for k in range(dots_visible):
                x = dot_start + ((k * dot_area / 6.0 + travel) % dot_area)
                b = 0.65 + 0.35 * max(0.0, math.sin(2 * math.pi * (t * 1.0 - k * 0.16)))
                add_dot(frame, x, dot_cy, 1.65, (180, 250, 255), alpha=dot_opacity * b, glow=3.0)
        sub, _ = fit_text("让光一直在", FONT_CN, SUB_W, SUB_H_CN, stroke_width=2,
                          tracking=2.0)
        sub_top = smoothstep(0.55, 0.95, tl)
        blit_sprite(frame, sub, W / 2, 56.5 + (1.0 - sub_top) * 4.0, opacity=sub_top)
    # quick white flash masks the scene cut
    flash = 40.0 * (1.0 - min(tl / 0.18, 1.0)) ** 2
    frame += flash
    return np.clip(frame, 0, 255)


# --------------------------------------------------------------------------
# clip 2: retro sun / synthwave grid
# --------------------------------------------------------------------------

RETRO_HORIZON = 42.0
RETRO_SUN_CY = 31.0
RETRO_SUN_R = 21.0


def vertical_ramp(stops, y0, y1):
    stops_key = tuple((p, tuple(c)) for p, c in stops)
    pal = _palette_cached(stops_key)
    v = clamp01((YF - y0) / (y1 - y0))
    idx = (v * (len(pal) - 1)).astype(np.int32)
    return pal[idx]


def _make_stars():
    rng = np.random.default_rng(7)
    colors = [(255, 255, 255), (190, 225, 255), (255, 205, 240), (255, 240, 200)]
    stars = []
    while len(stars) < 92:
        x = float(rng.uniform(2.0, W - 2.0))
        y = float(rng.uniform(2.0, RETRO_HORIZON - 4.0))
        if (x - 128.0) ** 2 + (y - RETRO_SUN_CY) ** 2 < (RETRO_SUN_R + 7.0) ** 2:
            continue
        stars.append((x, y, float(rng.uniform(0.45, 0.95)), float(rng.uniform(0.35, 1.0)),
                      int(rng.integers(2, 5)), float(rng.uniform(0.0, 1.0)),
                      colors[int(rng.integers(0, len(colors)))]))
    return stars


RETRO_STARS = _make_stars()
RETRO_BIG_STARS = [
    (26.0, 13.0, 2.4, 0.35, 3, 0.12, (255, 235, 245)),
    (74.0, 26.0, 1.8, 0.55, 4, 0.42, (210, 230, 255)),
    (203.0, 18.0, 2.1, 0.30, 3, 0.71, (255, 225, 240)),
    (226.0, 29.0, 1.7, 0.50, 2, 0.88, (230, 245, 255)),
]

RETRO_FAR_PTS = [(0, 29), (10, 22), (22, 27), (33, 18), (46, 26), (60, 20), (74, 29),
                 (88, 25), (102, 34), (114, 39), (128, 40.5), (142, 39), (156, 34),
                 (170, 25), (184, 31), (198, 18), (212, 27), (226, 21), (240, 28), (256, 23)]
RETRO_NEAR_PTS = [(0, 37), (14, 32), (28, 36), (42, 30), (58, 37), (72, 40), (88, 41),
                  (104, 41.5), (128, 41.7), (152, 41.5), (168, 41), (184, 37), (196, 31),
                  (208, 37), (222, 32), (236, 39), (250, 35), (256, 36)]


def _ridge(pts):
    xfin = XF[0, :]
    xs = np.array([p[0] for p in pts], dtype=np.float32)
    ys = np.array([p[1] for p in pts], dtype=np.float32)
    return np.interp(xfin, xs, ys).astype(np.float32)


RETRO_FAR_RIDGE = _ridge(RETRO_FAR_PTS)
RETRO_NEAR_RIDGE = _ridge(RETRO_NEAR_PTS)


def retro_sun(t, i, n):
    T = CLIP_DURATION["retro_sun"]
    horizon = RETRO_HORIZON
    cx, sy, sr = 128.0, RETRO_SUN_CY, RETRO_SUN_R
    frame = vertical_ramp(
        [(0.0, (8, 4, 36)), (0.30, (40, 6, 82)), (0.58, (108, 8, 112)),
         (0.82, (215, 26, 112)), (1.0, (255, 150, 70))],
        0.0, horizon)

    # star field
    for x, y, rad, bright, cycles, phase, color in RETRO_STARS:
        tw = 0.55 + 0.45 * math.sin(2 * math.pi * (cycles * t / T + phase))
        add_dot(frame, x, y, rad, color, alpha=bright * tw)
    for x, y, size, bright, cycles, phase, color in RETRO_BIG_STARS:
        tw = 0.55 + 0.45 * math.sin(2 * math.pi * (cycles * t / T + phase))
        add_sparkle(frame, x, y, size, 0.65 * bright * tw, color=color)

    # soft sun bloom
    d = np.sqrt((XF - cx) ** 2 + (YF - sy) ** 2)
    halo = np.exp(-((d - sr * 0.75) / (sr * 0.85)) ** 2)
    frame += halo[..., None] * np.array([150, 30, 80], dtype=np.float32) * 0.55
    # broad horizon bloom behind the mountains
    frame += np.exp(-((YF - horizon) / 8.0) ** 2)[..., None] * np.array([80, 10, 40], dtype=np.float32) * 0.55

    # sun with scrolling horizontal cuts
    v = clamp01((YF - (sy - sr)) / (2.0 * sr))
    sun_pal = _palette_cached(((0.0, (255, 240, 115)), (0.38, (255, 178, 62)),
                              (0.64, (255, 78, 100)), (0.84, (235, 36, 140)),
                              (1.0, (205, 20, 165))))
    sun_col = sun_pal[(v * (len(sun_pal) - 1)).astype(np.int32)]
    sun_mask = 1.0 - smoothstep(sr - 0.6, sr + 0.6, d)
    period = 5.0
    phase = (t / T * 24.0 * period) % period
    mod = np.mod(YF - phase, period)
    thick = 0.45 + 2.8 * smoothstep(sy - 6.0, horizon, YF)
    cut = (1.0 - smoothstep(thick - 0.35, thick + 0.35, mod)) * smoothstep(sy - 8.0, sy - 1.0, YF)
    sun_mask = sun_mask * (1.0 - cut)
    frame = frame * (1.0 - sun_mask[..., None]) + sun_col * sun_mask[..., None]
    # thin bright rim
    rim = np.exp(-((d - sr) / 0.65) ** 2)
    frame += rim[..., None] * np.array([255, 175, 90], dtype=np.float32) * 0.45

    # horizon neon line
    frame += np.exp(-((YF - horizon) / 0.65) ** 2)[..., None] * np.array([120, 220, 255], dtype=np.float32) * 0.55

    # far mountains
    far_mask = smoothstep(-0.55, 0.55, YF - RETRO_FAR_RIDGE[None, :])
    far_col = vertical_ramp([(0.0, (34, 6, 68)), (0.55, (58, 10, 92)), (1.0, (104, 15, 105))], 16.0, horizon)
    frame = frame * (1.0 - far_mask[..., None]) + far_col * far_mask[..., None]
    fd = np.abs(YF - RETRO_FAR_RIDGE[None, :])
    frame += (np.exp(-(fd / 0.55) ** 2) * 0.70 + np.exp(-(fd / 2.2) ** 2) * 0.20)[..., None] * np.array([255, 70, 185], dtype=np.float32)

    # near mountains
    near_mask = smoothstep(-0.55, 0.55, YF - RETRO_NEAR_RIDGE[None, :])
    near_col = vertical_ramp([(0.0, (10, 2, 26)), (0.6, (18, 3, 38)), (1.0, (42, 7, 62))], 28.0, horizon)
    frame = frame * (1.0 - near_mask[..., None]) + near_col * near_mask[..., None]
    nd = np.abs(YF - RETRO_NEAR_RIDGE[None, :])
    frame += (np.exp(-(nd / 0.50) ** 2) * 0.50 + np.exp(-(nd / 2.0) ** 2) * 0.16)[..., None] * np.array([70, 215, 255], dtype=np.float32)

    # floor
    u = clamp01((YF - horizon) / (H - horizon))
    floor = vertical_ramp([(0.0, (32, 6, 58)), (0.45, (16, 3, 36)), (1.0, (4, 2, 14))], horizon, float(H))
    refl = np.exp(-((XF - cx) / (7.0 + 0.60 * np.maximum(YF - horizon, 0))) ** 2) * np.exp(-np.maximum(YF - horizon, 0) / 15.0)
    ripple = 0.75 + 0.25 * np.sin(2 * math.pi * (YF / 7.0 + 2.0 * t / T))
    floor += (refl * ripple)[..., None] * np.array([255, 65, 130], dtype=np.float32) * 0.80

    below = YF >= horizon
    uu_all = clamp01((YF - horizon) / (H - horizon))
    fade_near = smoothstep(horizon + 0.6, horizon + 7.0, YF)

    # radial grid lines (magenta)
    radials = np.zeros_like(XF)
    for k in range(-8, 9):
        xb = cx + k * 28.0
        xline = cx + (xb - cx) * uu_all
        dist = np.abs(XF - xline)
        radials += np.exp(-(dist / 0.58) ** 2) * 0.75 + np.exp(-(dist / 1.9) ** 2) * 0.15
    radials *= fade_near * below
    floor += radials[..., None] * np.array([255, 48, 195], dtype=np.float32) * 0.62

    # horizontal grid lines (cyan) moving toward the viewer
    phase = (t / T * 4.0) % 1.0
    lines = np.zeros_like(XF)
    for k in range(-1, 11):
        uu = (k + phase) / 10.0
        if 0.0 <= uu <= 1.0:
            y = horizon + (H - horizon) * (uu ** 1.8)
            dist = np.abs(YF - y)
            lines += np.exp(-(dist / 0.55) ** 2) * (0.35 + 0.65 * uu)
    lines *= fade_near * below
    floor += lines[..., None] * np.array([58, 208, 255], dtype=np.float32) * 0.58

    floor_mask = smoothstep(horizon - 0.5, horizon + 0.5, YF)
    frame = frame * (1.0 - floor_mask[..., None]) + floor * floor_mask[..., None]

    # light horizon haze in front
    frame += np.exp(-((YF - horizon) / 1.6) ** 2)[..., None] * np.array([24, 110, 150], dtype=np.float32) * 0.22
    return np.clip(frame, 0, 255)


# --------------------------------------------------------------------------
# clip 3: aurora over a pine forest
# --------------------------------------------------------------------------

def _make_aurora_stars():
    rng = np.random.default_rng(21)
    colors = [(255, 255, 255), (200, 225, 255), (255, 210, 240), (210, 255, 230)]
    stars = []
    while len(stars) < 90:
        x = float(rng.uniform(2.0, W - 2.0))
        y = float(rng.uniform(2.0, 50.0))
        stars.append((x, y, float(rng.uniform(0.40, 0.95)), float(rng.uniform(0.30, 0.95)),
                      int(rng.integers(2, 6)), float(rng.uniform(0.0, 1.0)),
                      colors[int(rng.integers(0, len(colors)))]))
    return stars


AURORA_STARS = _make_aurora_stars()
AURORA_BIG_STARS = [
    (33.0, 10.0, 2.2, 0.40, 3, 0.20, (230, 240, 255)),
    (91.0, 21.0, 1.7, 0.50, 4, 0.61, (220, 255, 240)),
    (178.0, 12.0, 2.0, 0.45, 2, 0.83, (255, 230, 250)),
    (229.0, 25.0, 1.6, 0.40, 3, 0.37, (230, 240, 255)),
]

AURORA_LAYERS = [
    dict(base=26.5, a1=5.0, f1=0.65, m1=1, p1=0.0, a2=2.5, f2=1.50, m2=2, p2=1.0,
         dd=13.0, du=7.0, rf1=18.0, rm1=3, rp1=0.4, rf2=31.0, rm2=2, rp2=1.7,
         ef=0.55, em=1, ep=0.5, gain=0.30, cf=0.40, cm=1, cp=0.3,
         ca=(0, 150, 200), cb=(20, 130, 120)),
    dict(base=30.0, a1=7.5, f1=0.75, m1=1, p1=1.2, a2=3.0, f2=1.85, m2=2, p2=0.2,
         dd=9.0, du=3.0, rf1=24.0, rm1=2, rp1=1.1, rf2=39.0, rm2=3, rp2=0.4,
         ef=0.80, em=1, ep=1.3, gain=0.72, cf=0.55, cm=1, cp=1.0,
         ca=(30, 255, 150), cb=(0, 215, 190)),
    dict(base=34.0, a1=4.5, f1=0.90, m1=2, p1=2.0, a2=2.0, f2=2.20, m2=3, p2=0.7,
         dd=6.0, du=2.2, rf1=29.0, rm1=3, rp1=2.0, rf2=46.0, rm2=2, rp2=0.9,
         ef=0.65, em=2, ep=0.2, gain=0.42, cf=0.70, cm=2, cp=2.3,
         ca=(50, 255, 130), cb=(0, 200, 255)),
    dict(base=23.0, a1=6.0, f1=0.85, m1=1, p1=0.4, a2=2.5, f2=1.70, m2=2, p2=2.4,
         dd=5.0, du=4.0, rf1=22.0, rm1=2, rp1=1.4, rf2=34.0, rm2=4, rp2=0.1,
         ef=0.70, em=1, ep=1.0, gain=0.36, cf=0.60, cm=1, cp=0.7,
         ca=(120, 40, 255), cb=(255, 70, 200)),
]


def aurora_layer_rgb(t, T, cfg):
    xn = XF / W
    yc = (cfg["base"]
          + cfg["a1"] * np.sin(2 * math.pi * (cfg["f1"] * xn + cfg["m1"] * t / T) + cfg["p1"])
          + cfg["a2"] * np.sin(2 * math.pi * (cfg["f2"] * xn - cfg["m2"] * t / T) + cfg["p2"]))
    dy = YF - yc
    profile = np.where(dy >= 0.0, np.exp(-(dy / cfg["dd"]) ** 2),
                       np.exp(-(dy / cfg["du"]) ** 2))
    rays = (0.58
            + 0.26 * np.sin(2 * math.pi * (cfg["rf1"] * xn + cfg["rm1"] * t / T) + cfg["rp1"])
            + 0.16 * np.sin(2 * math.pi * (cfg["rf2"] * xn - cfg["rm2"] * t / T) + cfg["rp2"]))
    env = 0.65 + 0.35 * np.sin(2 * math.pi * (cfg["ef"] * xn + cfg["em"] * t / T) + cfg["ep"])
    inten = clamp01(profile * rays * env * cfg["gain"])
    mix = 0.5 + 0.5 * np.sin(2 * math.pi * (cfg["cf"] * xn + cfg["cm"] * t / T) + cfg["cp"])
    ca = np.array(cfg["ca"], dtype=np.float32)
    cb = np.array(cfg["cb"], dtype=np.float32)
    col = ca[None, None, :] * mix[..., None] + cb[None, None, :] * (1.0 - mix[..., None])
    return inten[..., None] * col


def _make_aurora_trees():
    rng = np.random.default_rng(23)
    mask = np.zeros((RH, RW), dtype=bool)
    x = -10.0
    while x < W + 10.0:
        h = float(rng.uniform(9.0, 19.0))
        w = h * float(rng.uniform(0.52, 0.72))
        for k in range(3):
            apex = 64.0 - h + k * (h / 3.4)
            base = 64.0 - h + (k + 1) * (h / 3.4) + 1.0
            half = w * (0.45 + 0.55 * (k + 1) / 3.0)
            shape = (YF >= apex + np.abs(XF - x) * ((base - apex) / half)) & (YF <= base)
            mask |= shape
        mask |= (np.abs(XF - x) <= 0.7) & (YF >= 61.0) & (YF <= 64.0)
        x += float(rng.uniform(8.0, 15.0))
    ground_top = 62.0 + 0.4 * np.sin(2 * math.pi * 0.6 * XF / W + 0.7) + 0.2 * np.sin(2 * math.pi * 1.4 * XF / W + 1.2)
    mask |= (YF >= ground_top)
    return mask


AURORA_TREE_MASK = _make_aurora_trees()
AURORA_TREE_GLOW = ndimage.gaussian_filter(AURORA_TREE_MASK.astype(np.float32), sigma=2.2)
AURORA_TREE_FILL = vertical_ramp([(0.0, (2, 9, 16)), (0.5, (1, 6, 12)), (1.0, (0, 3, 8))], 46.0, 64.0)

AURORA_FIREFLIES = []
_rng_ff = np.random.default_rng(29)
for _k in range(7):
    AURORA_FIREFLIES.append((
        float(_rng_ff.uniform(18.0, 238.0)), float(_rng_ff.uniform(48.0, 61.0)),
        float(_rng_ff.uniform(3.0, 10.0)), float(_rng_ff.uniform(1.0, 3.0)),
        float(_rng_ff.uniform(0.0, 1.0)), float(_rng_ff.uniform(0.0, 1.0)),
        int(_rng_ff.integers(1, 4)), float(_rng_ff.uniform(0.65, 1.0))))


def aurora_forest(t, i, n):
    T = CLIP_DURATION["aurora_forest"]
    frame = vertical_ramp(
        [(0.0, (2, 4, 20)), (0.35, (5, 10, 34)), (0.62, (3, 22, 42)),
         (0.82, (0, 14, 26)), (1.0, (0, 6, 12))],
        0.0, float(H))

    for x, y, rad, bright, cycles, phase, color in AURORA_STARS:
        tw = 0.55 + 0.45 * math.sin(2 * math.pi * (cycles * t / T + phase))
        add_dot(frame, x, y, rad, color, alpha=bright * tw)
    for x, y, size, bright, cycles, phase, color in AURORA_BIG_STARS:
        tw = 0.55 + 0.45 * math.sin(2 * math.pi * (cycles * t / T + phase))
        add_sparkle(frame, x, y, size, 0.55 * bright * tw, color=color)

    aurora_rgb = np.zeros_like(frame)
    for cfg in AURORA_LAYERS:
        aurora_rgb += aurora_layer_rgb(t, T, cfg)
    bloom = ndimage.gaussian_filter(aurora_rgb, sigma=(3.0, 3.0, 0.0))
    frame += aurora_rgb + bloom * 0.30

    # dark conifer silhouettes with a faint aurora-lit edge
    frame += AURORA_TREE_GLOW[..., None] * np.array([20, 130, 95], dtype=np.float32) * 0.22
    frame = frame * (1.0 - AURORA_TREE_MASK[..., None]) + AURORA_TREE_FILL * AURORA_TREE_MASK[..., None]

    # fireflies drifting among the pines
    for bx, by, ax, ay, ph1, ph2, cycles, bright in AURORA_FIREFLIES:
        fx = bx + ax * math.sin(2 * math.pi * cycles * t / T + ph1 * 2 * math.pi)
        fy = by + ay * math.sin(2 * math.pi * cycles * 2 * t / T + ph2 * 2 * math.pi)
        tw = 0.35 + 0.65 * max(0.0, math.sin(2 * math.pi * (cycles * 2 * t / T + ph1)))
        add_dot(frame, fx, fy, 0.85, (190, 255, 120), alpha=bright * tw, glow=2.8)

    # gentle vignette at the corners
    vx = (XF - W / 2) / (W / 2)
    vy = (YF - H / 2) / (H / 2)
    frame *= (1.0 - 0.12 * clamp01((vx * vx + vy * vy) * 0.5))[..., None]
    return np.clip(frame, 0, 255)


# --------------------------------------------------------------------------
# clip 4: hyperspace warp
# --------------------------------------------------------------------------

def _make_warp_stars():
    rng = np.random.default_rng(41)
    n = 650
    rad = np.sqrt(rng.random(n)) * 1.05
    ang = rng.random(n) * 2.0 * math.pi
    x = rad * np.cos(ang)
    y = rad * np.sin(ang)
    z0 = rng.random(n)
    cycles = rng.choice([3, 4, 5], size=n)
    bright = rng.uniform(0.40, 1.0, n)
    pal = np.array([(255, 255, 255), (165, 225, 255), (255, 150, 230),
                    (255, 220, 150), (140, 255, 220)], dtype=np.float32)
    cols = pal[rng.integers(0, len(pal), size=n)]
    return dict(x=x, y=y, z0=z0, cycles=cycles.astype(np.float32), bright=bright, cols=cols)


WARP_STARS = _make_warp_stars()


def _warp_z(stars, t, T, dt=0.0):
    """Star depths over time; t in seconds, returns z (near=0.05, far=1)."""
    tt = t - dt
    phase = (stars["z0"] - stars["cycles"] * (tt / T)
             - 0.11 * np.sin(2 * math.pi * 2.0 * tt / T))
    phase = np.mod(phase, 1.0)
    return 0.05 + 0.95 * phase


def warp(t, i, n):
    T = CLIP_DURATION["warp"]
    cx, cy = 128.0, 32.0
    focal = 72.0
    frame = vertical_ramp(
        [(0.0, (5, 9, 32)), (0.45, (8, 8, 34)), (0.75, (4, 4, 22)), (1.0, (1, 2, 10))],
        0.0, float(H))

    # slow nebula colour washes
    blobs = [
        ((100, 0, 170), 0.20, 0.25, 0.18, 0.65, 0.10, 0.0, 72.0, 38.0, 0.42),
        ((0, 110, 200), 0.82, 0.75, 0.15, 0.55, 0.08, 0.35, 66.0, 34.0, 0.36),
        ((190, 0, 90), 0.55, 0.10, 0.22, 0.45, 0.07, 0.70, 60.0, 26.0, 0.26),
    ]
    for col, fx, fy, ax, ay, speed, phase, sx, sy, gain in blobs:
        bx = (fx + ax * math.sin(2 * math.pi * speed * t + phase)) * W
        by = (fy + ay * math.cos(2 * math.pi * speed * 0.8 * t + phase * 1.4)) * H
        g = np.exp(-((XF - bx) / sx) ** 2 - ((YF - by) / sy) ** 2)
        frame += g[..., None] * np.array(col, dtype=np.float32) * gain

    # luminous core; stars provide the motion
    rr = np.sqrt((XF - cx) ** 2 + (YF - cy) ** 2)
    frame += np.exp(-(rr / 21.0) ** 2)[..., None] * np.array([45, 80, 170], dtype=np.float32) * 0.42
    frame += np.exp(-(rr / 4.5) ** 2)[..., None] * np.array([150, 190, 255], dtype=np.float32) * 0.50

    # star streaks
    stars = WARP_STARS
    z_now = _warp_z(stars, t, T)
    z_prev = _warp_z(stars, t, T, dt=0.12)
    layer = Image.new("RGB", (RW, RH), (0, 0, 0))
    draw = ImageDraw.Draw(layer)
    for k in range(len(stars["x"])):
        zn, zp = float(z_now[k]), float(z_prev[k])
        if zp < zn or zn < 0.052:
            continue
        xn, yn = stars["x"][k], stars["y"][k]
        x0 = (cx + xn / zp * focal) * SS
        y0 = (cy + yn / zp * focal) * SS
        x1 = (cx + xn / zn * focal) * SS
        y1 = (cy + yn / zn * focal) * SS
        margin = 80 * SS
        if (x0 < -margin and x1 < -margin) or (y0 < -margin and y1 < -margin) \
                or (x0 > RW + margin and x1 > RW + margin) or (y0 > RH + margin and y1 > RH + margin):
            continue
        bright = float(stars["bright"][k]) * (0.55 + 0.60 * (1.0 - zn))
        col = stars["cols"][k] * min(1.25, bright)
        rgb = (int(min(255, col[0])), int(min(255, col[1])), int(min(255, col[2])))
        width = 2 if bright < 0.55 else (3 if bright < 0.85 else 4)
        draw.line([(x0, y0), (x1, y1)], fill=rgb, width=width)
        if bright > 0.70:
            r = 1.0 * SS * (0.7 + 0.5 * bright)
            draw.ellipse((x1 - r, y1 - r, x1 + r, y1 + r), fill=rgb)

    star_arr = np.asarray(layer, dtype=np.float32)
    star_glow = ndimage.gaussian_filter(star_arr, sigma=(2.2, 2.2, 0.0))
    frame += star_arr + star_glow * 0.34

    # edge vignette
    vx = (XF - W / 2) / (W / 2)
    vy = (YF - H / 2) / (H / 2)
    frame *= (1.0 - 0.16 * clamp01((vx * vx + vy * vy) * 0.5))[..., None]
    return np.clip(frame, 0, 255)


# --------------------------------------------------------------------------
# clip 5: 2027 New Year fireworks
# --------------------------------------------------------------------------

FIREWORK_BURST_TIMES = (0.20, 1.40, 2.20, 4.10, 5.40, 6.20, 8.20, 9.40,
                        10.30, 12.20, 13.40, 14.20)

FIREWORK_TITLE_PHASES = [
    dict(start=0.0, end=4.0, main="2027", font=FONT_EN, glow=(255, 170, 70),
         sub="HAPPY NEW YEAR", sub_font=FONT_LATIN, sub_tracking=4.0),
    dict(start=4.0, end=8.0, main="新年快乐", font=FONT_CN, glow=(255, 90, 170),
         sub="2027", sub_font=FONT_EN, sub_tracking=2.0),
]


def _make_firework_specs():
    return [
        dict(t=0.20, x=78, y=24, kind="peony", count=120, speed=34.0, gravity=8.0,
             drag=0.58, life=2.3, size=1.05, up=1.5,
             colors=[(255, 230, 150), (255, 255, 255), (255, 170, 70)]),
        dict(t=1.40, x=158, y=30, kind="peony", count=55, speed=24.0, gravity=8.0,
             drag=0.70, life=1.8, size=0.80, up=1.0,
             colors=[(120, 255, 210), (200, 255, 255), (60, 180, 255)]),
        dict(t=2.20, x=185, y=18, kind="ring", count=90, speed=37.0, gravity=3.0,
             drag=0.55, life=2.0, size=0.98, up=0.5,
             colors=[(60, 230, 255), (180, 255, 255), (40, 140, 255)]),
        dict(t=4.10, x=58, y=27, kind="willow", count=110, speed=26.0, gravity=20.0,
             drag=0.40, life=2.7, size=1.0, up=0.8,
             colors=[(255, 190, 110), (255, 230, 160), (255, 140, 40)]),
        dict(t=5.40, x=122, y=16, kind="peony", count=55, speed=24.0, gravity=8.0,
             drag=0.70, life=1.8, size=0.80, up=1.0,
             colors=[(255, 120, 220), (255, 210, 245), (255, 255, 255)]),
        dict(t=6.20, x=198, y=29, kind="peony", count=110, speed=32.0, gravity=9.0,
             drag=0.65, life=2.2, size=1.0, up=1.0,
             colors=[(80, 255, 160), (200, 255, 180), (255, 220, 80)]),
        dict(t=8.20, x=128, y=20, kind="peony", count=170, speed=40.0, gravity=9.0,
             drag=0.55, life=2.5, size=1.15, up=1.5,
             colors=[(255, 255, 255), (255, 210, 120), (90, 220, 255), (255, 120, 230)]),
        dict(t=9.40, x=58, y=18, kind="ring", count=50, speed=28.0, gravity=4.0,
             drag=0.60, life=1.6, size=0.85, up=0.5,
             colors=[(255, 225, 140), (255, 255, 220), (255, 150, 60)]),
        dict(t=10.30, x=72, y=16, kind="willow", count=105, speed=24.0, gravity=18.0,
             drag=0.42, life=2.6, size=0.95, up=0.5,
             colors=[(255, 220, 140), (255, 180, 80), (255, 255, 230)]),
        dict(t=12.20, x=188, y=22, kind="peony", count=115, speed=36.0, gravity=8.0,
             drag=0.60, life=2.3, size=1.05, up=1.2,
             colors=[(255, 100, 220), (255, 190, 240), (90, 200, 255)]),
        dict(t=13.40, x=206, y=30, kind="peony", count=55, speed=24.0, gravity=8.0,
             drag=0.70, life=1.8, size=0.80, up=1.0,
             colors=[(90, 220, 255), (220, 245, 255), (255, 255, 255)]),
        dict(t=14.20, x=112, y=26, kind="peony", count=140, speed=36.0, gravity=10.0,
             drag=0.58, life=2.4, size=1.1, up=1.0,
             colors=[(255, 240, 160), (255, 140, 60), (255, 255, 255)]),
    ]


def _make_firework_bursts():
    rng = np.random.default_rng(902)
    bursts = []
    for spec in _make_firework_specs():
        n = spec["count"]
        kind = spec["kind"]
        if kind == "ring":
            theta = np.linspace(0.0, 2.0 * math.pi, n, endpoint=False) + rng.uniform(-0.07, 0.07, n)
            speed = spec["speed"] * rng.uniform(0.92, 1.04, n)
        else:
            theta = rng.uniform(0.0, 2.0 * math.pi, n)
            if kind == "willow":
                speed = spec["speed"] * rng.uniform(0.35, 0.95, n)
            else:
                speed = spec["speed"] * rng.uniform(0.35, 1.00, n)
        vx = np.cos(theta) * speed
        vy = np.sin(theta) * speed - spec["up"]
        palette = np.array(spec["colors"], dtype=np.float32)
        colors = palette[rng.integers(0, len(palette), n)]
        bursts.append(dict(
            t=spec["t"], ox=spec["x"], oy=spec["y"], kind=kind,
            vx=vx, vy=vy, colors=colors, drag=spec["drag"],
            gravity=spec["gravity"], life=spec["life"] * rng.uniform(0.75, 1.0, n),
            bright=rng.uniform(0.55, 1.0, n),
            size=spec["size"] * rng.uniform(0.75, 1.35, n),
            tw_freq=rng.uniform(8.0, 20.0, n), tw_phase=rng.uniform(0.0, 2.0 * math.pi, n),
            trail=0.17,
            idx=rng.uniform(0.0, 2.0 * math.pi, n),
        ))
    return bursts


FIREWORKS = _make_firework_bursts()


def _make_firework_stars():
    rng = np.random.default_rng(808)
    colors = [(255, 255, 255), (210, 225, 255), (255, 230, 210), (200, 240, 255)]
    stars = []
    for _ in range(95):
        x = float(rng.uniform(2.0, W - 2.0))
        y = float(rng.uniform(2.0, 47.0))
        stars.append((x, y, float(rng.uniform(0.38, 0.95)),
                      float(rng.uniform(0.30, 0.95)), int(rng.integers(2, 6)),
                      float(rng.uniform(0.0, 1.0)),
                      colors[int(rng.integers(0, len(colors)))]))
    return stars


FIREWORK_STARS = _make_firework_stars()
FIREWORK_BIG_STARS = [
    (28.0, 10.0, 2.0, 0.35, 3, 0.20, (255, 235, 220)),
    (86.0, 19.0, 1.5, 0.45, 4, 0.58, (220, 240, 255)),
    (172.0, 12.0, 1.8, 0.40, 2, 0.83, (255, 225, 235)),
    (232.0, 22.0, 1.6, 0.35, 3, 0.40, (230, 245, 255)),
]


def _make_fireworks_city():
    img = Image.new("RGB", (RW, RH), (0, 0, 0))
    alpha = Image.new("L", (RW, RH), 0)
    d = ImageDraw.Draw(img)
    da = ImageDraw.Draw(alpha)
    rng = np.random.default_rng(771)
    window_cols = [(255, 205, 125), (120, 220, 255), (255, 130, 185), (255, 235, 190)]
    x = 0.0
    while x < W:
        w = float(rng.uniform(4.0, 12.0))
        h = float(rng.uniform(4.5, 9.5))
        top = 64.0 - h
        x1 = min(W, x + w)
        box = (int(round(x * SS)), int(round(top * SS)),
               int(round(x1 * SS)), RH)
        d.rectangle(box, fill=(4, 7, 18))
        da.rectangle(box, fill=255)
        # a stepped roof on some buildings
        if w > 6.0 and rng.random() < 0.45:
            rw = w * rng.uniform(0.35, 0.60)
            rx0 = x + (w - rw) / 2.0
            rh = rng.uniform(0.7, 1.7)
            box2 = (int(round(rx0 * SS)), int(round((top - rh) * SS)),
                    int(round((rx0 + rw) * SS)), int(round((top + 0.8) * SS)))
            d.rectangle(box2, fill=(5, 8, 21))
            da.rectangle(box2, fill=255)
            top -= rh
        # antenna and a red aircraft-warning light
        if rng.random() < 0.16:
            ax = (x + w * rng.uniform(0.25, 0.75)) * SS
            ay0 = (top - 4.0) * SS
            ay1 = top * SS
            d.line([(ax, ay0), (ax, ay1)], fill=(8, 11, 24), width=2)
            da.line([(ax, ay0), (ax, ay1)], fill=255, width=2)
            d.ellipse((ax - 2, ay0 - 2, ax + 2, ay0 + 2), fill=(200, 40, 40))
            da.ellipse((ax - 2, ay0 - 2, ax + 2, ay0 + 2), fill=255)
        # windows
        y = top + 1.0
        while y < 62.5:
            xw = x + 0.9
            while xw < x1 - 0.8:
                if rng.random() < 0.15:
                    col = window_cols[int(rng.integers(0, len(window_cols)))]
                    mul = float(rng.uniform(0.35, 0.85))
                    c = tuple(int(v * mul) for v in col)
                    wx = int(round(xw * SS))
                    wy = int(round(y * SS))
                    d.rectangle((wx, wy, wx + 3, wy + 3), fill=c)
                xw += 1.9
            y += 2.1
        x = x1 + float(rng.uniform(0.0, 1.0))
    city_rgb = np.asarray(img, dtype=np.float32)
    city_alpha = np.asarray(alpha, dtype=np.float32) / 255.0
    return city_rgb, city_alpha


CITY_RGB, CITY_ALPHA = _make_fireworks_city()


def _fireworks_title(frame, t, T, pulse):
    for ph in FIREWORK_TITLE_PHASES:
        s, e = ph["start"], ph["end"]
        if not (s <= t < e):
            continue
        lt = t - s
        plen = e - s
        entry_a = smoothstep(0.0, 0.25, lt)
        exit_a = smoothstep(0.0, 0.35, plen - lt)
        alpha = min(1.0, entry_a, exit_a)
        if alpha <= 0.005:
            continue
        pop = ease_out_back(min(lt / 0.45, 1.0), 0.55)
        scale = (0.72 + 0.28 * pop) * (1.0 + 0.012 * pulse)
        title, _size = fit_text(ph["main"], ph["font"], W * SS - 24, 70.0,
                                stroke_width=5)
        sub, _ssize = fit_text(ph["sub"], ph["sub_font"], 440.0, 22.0,
                               stroke_width=2, tracking=ph["sub_tracking"])
        glow_sprite(frame, title, W / 2, 26.0, ph["glow"], sigma=7.0,
                    strength=0.55 * alpha, scale=scale)
        blit_sprite(frame, title, W / 2, 26.0, opacity=alpha, scale=scale)
        sub_a = min(smoothstep(0.18, 0.55, lt), exit_a)
        if sub_a > 0.01:
            blit_sprite(frame, sub, W / 2, 49.5, opacity=sub_a)


def fireworks_2027(t, i, n):
    T = CLIP_DURATION["fireworks_2027"]
    frame = vertical_ramp(
        [(0.0, (2, 4, 18)), (0.42, (6, 6, 28)), (0.72, (18, 7, 42)),
         (0.88, (46, 11, 48)), (1.0, (70, 16, 42))],
        0.0, float(H))
    # warm city glow near the horizon
    frame += np.exp(-((YF - 55.0) / 13.0) ** 2)[..., None] * np.array([55, 16, 38], dtype=np.float32) * 0.55
    # stars
    for x, y, rad, bright, cycles, phase, color in FIREWORK_STARS:
        tw = 0.55 + 0.45 * math.sin(2 * math.pi * (cycles * t / T + phase))
        add_dot(frame, x, y, rad, color, alpha=bright * tw)
    for x, y, size, bright, cycles, phase, color in FIREWORK_BIG_STARS:
        tw = 0.55 + 0.45 * math.sin(2 * math.pi * (cycles * t / T + phase))
        add_sparkle(frame, x, y, size, 0.55 * bright * tw, color=color)

    # fireworks: one additive layer, drawn with PIL and blurred for bloom
    layer = Image.new("RGB", (RW, RH), (0, 0, 0))
    d = ImageDraw.Draw(layer)
    for b in FIREWORKS:
        age = (t - b["t"]) % T
        life = b["life"]
        if age >= float(np.max(life)):
            continue
        alive = age < life
        if not bool(np.any(alive)):
            continue
        # flash / afterglow at the burst origin
        ox, oy = b["ox"] * SS, b["oy"] * SS
        if age < 0.17:
            fade = (1.0 - age / 0.17) ** 2
            col = b["colors"][0] * fade
            r = (2.6 + 5.0 * (age / 0.17)) * SS
            d.ellipse((ox - r, oy - r, ox + r, oy + r),
                      fill=tuple(int(min(255, v)) for v in col))
        if age < 1.2:
            fade = (1.0 - age / 1.2) ** 2
            col = b["colors"][0] * (0.18 * fade)
            r = (6.0 + 18.0 * min(age, 1.0)) * SS
            d.ellipse((ox - r, oy - r, ox + r, oy + r),
                      fill=tuple(int(min(255, v)) for v in col))

        def pos(a):
            k = b["drag"]
            ef = np.exp(-k * a)
            return (b["ox"] + b["vx"] * (1.0 - ef) / k,
                    b["oy"] + b["vy"] * (1.0 - ef) / k + 0.5 * b["gravity"] * a * a)

        xn, yn = pos(age)
        xp, yp = pos(max(0.0, age - b["trail"]))
        fade = np.clip(1.0 - age / life, 0.0, 1.0) ** 1.25
        for j in np.nonzero(alive)[0]:
            x0, x1 = float(xp[j]), float(xn[j])
            y0, y1 = float(yp[j]), float(yn[j])
            if (x1 < -8.0 or x1 > W + 8.0 or y1 < -8.0 or y1 > H + 8.0):
                continue
            tw = 0.78 + 0.22 * math.sin(2 * math.pi * (b["tw_freq"][j] * age + b["tw_phase"][j]))
            bright = float(b["bright"][j] * fade[j] * tw)
            if bright < 0.02:
                continue
            c = b["colors"][j] * bright
            fill = tuple(int(min(255, v)) for v in c)
            width = 2 if bright < 0.40 else (3 if bright < 0.72 else 4)
            d.line([(x0 * SS, y0 * SS), (x1 * SS, y1 * SS)], fill=fill, width=width)
            r = max(0.7, float(b["size"][j]) * (0.65 + 0.45 * bright)) * SS
            d.ellipse((x1 * SS - r, y1 * SS - r, x1 * SS + r, y1 * SS + r), fill=fill)
    arr = np.asarray(layer, dtype=np.float32)
    frame += arr + ndimage.gaussian_filter(arr, sigma=(2.6, 2.6, 0.0)) * 0.48

    # city silhouette in front of the fireworks
    frame = frame * (1.0 - CITY_ALPHA[..., None]) + CITY_RGB * CITY_ALPHA[..., None]

    beat = (t / 0.5) % 1.0
    pulse = math.exp(-beat * 5.0)
    _fireworks_title(frame, t, T, pulse)
    return np.clip(frame, 0, 255)


# --------------------------------------------------------------------------
# clip 6: deep sea bioluminescence
# --------------------------------------------------------------------------

def add_ring(frame, cx, cy, radius, color, alpha=1.0, width=0.55):
    """Additive thin ring (bubbles)."""
    r = int(math.ceil((radius + width * 2) * SS)) + 2
    x0, y0 = int(round(cx * SS)) - r, int(round(cy * SS)) - r
    x1, y1 = x0 + 2 * r + 1, y0 + 2 * r + 1
    dx0, dy0 = max(0, x0), max(0, y0)
    dx1, dy1 = min(frame.shape[1], x1), min(frame.shape[0], y1)
    if dx1 <= dx0 or dy1 <= dy0:
        return
    yy, xx = np.mgrid[dy0:dy1, dx0:dx1].astype(np.float32)
    d = np.sqrt((xx / SS - cx) ** 2 + (yy / SS - cy) ** 2)
    ring = np.exp(-((d - radius) / width) ** 2) * alpha
    frame[dy0:dy1, dx0:dx1] += ring[..., None] * np.array(color, dtype=np.float32)


def _make_deep_particles():
    rng = np.random.default_rng(1313)
    cols = [(160, 245, 255), (90, 220, 255), (200, 255, 235), (80, 170, 255)]
    parts = []
    for _ in range(115):
        x0 = float(rng.uniform(0.0, W))
        y0 = float(rng.uniform(2.0, 62.0))
        drift = int(rng.integers(-1, 2))
        amp = float(rng.uniform(1.0, 4.0))
        ycycles = int(rng.integers(1, 3))
        twcycles = int(rng.integers(2, 6))
        parts.append((x0, y0, float(rng.uniform(0.36, 0.85)), float(rng.uniform(0.25, 0.85)),
                      drift, amp, ycycles, twcycles, float(rng.uniform(0.0, 1.0)),
                      cols[int(rng.integers(0, len(cols)))]))
    return parts


DEEP_PARTICLES = _make_deep_particles()
DEEP_BUBBLES = []
_rng_bub = np.random.default_rng(1414)
for _ in range(16):
    DEEP_BUBBLES.append((float(_rng_bub.uniform(8.0, 248.0)), float(_rng_bub.uniform(0.0, 64.0)),
                         int(_rng_bub.integers(1, 4)), float(_rng_bub.uniform(0.7, 2.2)),
                         float(_rng_bub.uniform(0.0, 1.0)), float(_rng_bub.uniform(0.25, 0.65))))

DEEP_JELLY = [
    dict(x0=74.0, y0=29.0, ax=23.0, ay=4.5, nx=1, ny=2, px=0.2, py=1.1,
         rx=17.0, ry=10.5, color=(40, 230, 255), tentacles=7, length=27.0, gain=1.0,
         pulse_cycles=3, phase=0.0, nxx=1),
    dict(x0=181.0, y0=24.0, ax=14.0, ay=3.5, nx=1, ny=1, px=1.7, py=0.4,
         rx=11.0, ry=7.2, color=(190, 95, 255), tentacles=6, length=21.0, gain=0.88,
         pulse_cycles=4, phase=1.4, nxx=2),
    dict(x0=221.0, y0=45.0, ax=9.0, ay=2.6, nx=2, ny=1, px=2.4, py=2.0,
         rx=7.0, ry=4.8, color=(80, 255, 185), tentacles=4, length=13.0, gain=0.70,
         pulse_cycles=5, phase=2.3, nxx=1),
    dict(x0=132.0, y0=49.0, ax=11.0, ay=2.0, nx=1, ny=1, px=0.9, py=1.8,
         rx=5.0, ry=3.4, color=(40, 130, 190), tentacles=0, length=0.0, gain=0.48,
         pulse_cycles=4, phase=0.8, nxx=1),
]


def _draw_jellyfish(d, spec, t, T):
    cx = spec["x0"] + spec["ax"] * math.sin(2 * math.pi * spec["nx"] * t / T + spec["px"])
    cy = spec["y0"] + spec["ay"] * math.sin(2 * math.pi * spec["ny"] * t / T + spec["py"])
    pulse = 1.0 + 0.055 * math.sin(2 * math.pi * spec["pulse_cycles"] * t / T + spec["phase"])
    rx = spec["rx"] * pulse
    ry = spec["ry"] * (1.0 - 0.40 * (pulse - 1.0))
    col = np.array(spec["color"], dtype=np.float32)
    gain = spec["gain"]

    # bell: upper arc from left to right, then a scalloped lower edge
    top = []
    for k in range(21):
        th = math.pi + math.pi * k / 20.0
        top.append((cx + rx * math.cos(th), cy + ry * math.sin(th)))
    bottom = []
    wave_phase = 2 * math.pi * (2.0 * t / T) + spec["phase"]
    for k in range(1, 21):
        u = k / 20.0
        x = cx + rx * (1.0 - 2.0 * u)
        y = cy + 0.32 * ry * math.sin(math.pi * u) * (0.72 + 0.28 * math.sin(2 * math.pi * 3 * u + wave_phase))
        bottom.append((x, y))
    poly = [(int(round(px * SS)), int(round(py * SS))) for px, py in top + bottom]
    fill = tuple(int(max(0, min(255, v * gain * 0.14))) for v in col)
    d.polygon(poly, fill=fill)
    top_px = [(int(round(px * SS)), int(round(py * SS))) for px, py in top]
    d.line(top_px, fill=tuple(int(max(0, min(255, v * gain))) for v in col),
           width=2 if rx < 12 else 3)
    bot_px = [(int(round(px * SS)), int(round(py * SS))) for px, py in bottom]
    d.line(bot_px, fill=tuple(int(max(0, min(255, v * gain * 0.58))) for v in col), width=2)
    # faint inner arc
    inner = []
    for k in range(15):
        th = math.pi + math.pi * k / 14.0
        inner.append((int(round((cx + rx * 0.62 * math.cos(th)) * SS)),
                      int(round((cy + ry * 0.62 * math.sin(th)) * SS))))
    d.line(inner, fill=tuple(int(max(0, min(255, v * gain * 0.28))) for v in col), width=2)
    # a few glowing cells inside the bell
    cell_phase = 2 * math.pi * (2.0 * t / T) + spec["phase"] * 2.0
    for k in range(4 if rx > 10 else 2):
        u = -0.55 + 1.10 * k / max(1, (3 if rx > 10 else 1))
        x = cx + rx * u
        y = cy - ry * (0.10 + 0.32 * math.sin(math.pi * (k + 0.5) / (4 if rx > 10 else 2)) + 0.06 * math.sin(cell_phase + k))
        r = 1.1 if rx > 10 else 0.8
        d.ellipse((x * SS - r * SS, y * SS - r * SS, x * SS + r * SS, y * SS + r * SS),
                  fill=tuple(int(max(0, min(255, v * gain * 0.75))) for v in col))

    # tentacles: several tapering wavy lines
    n = spec["tentacles"]
    if n and spec["length"] > 0:
        for k in range(n):
            frac = (k + 0.5) / n
            sx = cx + rx * (-0.78 + 1.56 * frac)
            length = spec["length"] * (0.72 + 0.28 * math.sin(2 * math.pi * (k * 0.31 + 0.1) + spec["phase"]))
            pts = []
            for s in range(17):
                v = s / 16.0
                wob = math.sin(2 * math.pi * (1.7 * v - 2.0 * t / T) + k * 0.9 + spec["phase"]) * (2.4 + 0.25 * k) * (v ** 0.72)
                x = sx + wob + (frac - 0.5) * 0.6 * v
                y = cy + 0.22 * ry + length * v
                pts.append((x * SS, y * SS))
            for s in range(16):
                v = s / 16.0
                c = col * gain * (0.46 * (1.0 - v) + 0.08)
                fillc = tuple(int(max(0, min(255, x))) for x in c)
                d.line([pts[s], pts[s + 1]], fill=fillc, width=2 if s < 9 else 1)


def deep_sea(t, i, n):
    T = CLIP_DURATION["deep_sea"]
    frame = vertical_ramp(
        [(0.0, (3, 22, 48)), (0.35, (2, 14, 38)), (0.72, (1, 8, 24)), (1.0, (0, 3, 12))],
        0.0, float(H))
    # surface light and slanted god rays
    frame += np.exp(-((YF - 0.0) / 9.0) ** 2)[..., None] * np.array([14, 70, 95], dtype=np.float32) * 0.45
    for k in range(5):
        shift = 12.0 * math.sin(2 * math.pi * (k + 1) * t / T + k * 0.7)
        x_top = (0.08 + 0.21 * k) * W + shift
        beam_x = x_top + (YF / H) * (28.0 + 6.0 * k)
        width = (7.0 + 0.22 * YF) * (0.85 + 0.15 * math.sin(2 * math.pi * t / T + k * 1.1))
        beam = np.exp(-((XF - beam_x) / width) ** 2) * (0.70 + 0.30 * math.sin(2 * math.pi * t / T + k * 0.9))
        frame += beam[..., None] * np.array([18, 78, 105], dtype=np.float32) * 0.15

    # bioluminescent particles
    for x0, y0, rad, bright, drift, amp, yc, twc, ph, color in DEEP_PARTICLES:
        x = (x0 + drift * W * t / T) % W
        y = y0 + amp * math.sin(2 * math.pi * yc * t / T + ph * 6.2831853)
        tw = 0.45 + 0.55 * max(0.0, math.sin(2 * math.pi * twc * t / T + ph * 6.2831853))
        add_dot(frame, x, y, rad, color, alpha=bright * tw, glow=1.2 if rad > 0.72 else 0.0)

    # bubbles
    for bx, by, cyc, rad, ph, alpha in DEEP_BUBBLES:
        x = bx + 2.5 * math.sin(2 * math.pi * 2 * t / T + ph * 6.2831853)
        y = (by - cyc * H * (t / T)) % H
        tw = 0.55 + 0.45 * math.sin(2 * math.pi * 3 * t / T + ph * 6.2831853)
        add_ring(frame, x, y, rad, (150, 225, 255), alpha=alpha * tw, width=0.45)

    # jellyfish, back to front
    jelly = Image.new("RGB", (RW, RH), (0, 0, 0))
    d = ImageDraw.Draw(jelly)
    for spec in DEEP_JELLY:
        _draw_jellyfish(d, spec, t, T)
    jarr = np.asarray(jelly, dtype=np.float32)
    frame += jarr + ndimage.gaussian_filter(jarr, sigma=(3.0, 3.0, 0.0)) * 0.42
    # a little extra soft water glow around the main bell
    main_cx = 74.0 + 23.0 * math.sin(2 * math.pi * 1 * t / T + 0.2)
    main_cy = 29.0 + 4.5 * math.sin(2 * math.pi * 2 * t / T + 1.1)
    g = np.exp(-(((XF - main_cx) / 30.0) ** 2 + ((YF - main_cy) / 20.0) ** 2))
    frame += g[..., None] * np.array([8, 95, 120], dtype=np.float32) * 0.30

    # gentle vignette
    vx = (XF - W / 2) / (W / 2)
    vy = (YF - H / 2) / (H / 2)
    frame *= (1.0 - 0.15 * clamp01((vx * vx + vy * vy) * 0.5))[..., None]
    return np.clip(frame, 0, 255)


CLIPS = {"neon_type": neon_type, "retro_sun": retro_sun,
         "aurora_forest": aurora_forest, "warp": warp,
         "fireworks_2027": fireworks_2027, "deep_sea": deep_sea}
CLIP_DURATION = {"neon_type": 16.0, "retro_sun": 16.0,
                 "aurora_forest": 16.0, "warp": 16.0,
                 "fireworks_2027": 16.0, "deep_sea": 16.0}


def font_test():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stops = [(0.0, (255, 0, 170)), (0.35, (255, 50, 80)), (0.7, (255, 130, 20)), (1.0, (255, 220, 90))]
    bg = gradient_background(stops, t=1.3)
    variants = [
        ("yahei", "点亮灵感", FONT_CN, 0, 8),
        ("simhei", "点亮灵感", FONT_CN_HEI, 0, 8),
        ("impact", "START AGAIN", FONT_EN, 0, 8),
        ("dengb", "点亮灵感", r"C:\Windows\Fonts\Dengb.ttf", 0, 8),
    ]
    for label, text, path, index, stroke in variants:
        frame = bg.copy()
        sprite, size = fit_text(text, path, W * SS - 24, H * SS - 28,
                                stroke_width=stroke, index=index)
        blit_sprite(frame, sprite, W / 2, H / 2 + 2)
        img = Image.fromarray(downsample(frame)).resize((W * 4, H * 4), Image.Resampling.NEAREST)
        p = OUT_DIR / f"fonttest_{label}.png"
        img.save(p)
        print(p, "font size", size, "sprite", sprite.size)


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--font-test", action="store_true")
    ap.add_argument("--preview")
    ap.add_argument("--times", default="0,2,4,6,8,10,12,14")
    ap.add_argument("--clip")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--showreel", action="store_true")
    ap.add_argument("--order", default=None,
                    help="comma-separated clip names for --showreel")
    ap.add_argument("--out-name", default=None,
                    help="output filename for --showreel (default showreel_256x64.mp4)")
    ap.add_argument("--silent", action="store_true")
    args = ap.parse_args()
    if args.font_test:
        font_test()
        return
    if args.preview:
        if args.preview not in CLIPS:
            ap.error(f"unknown clip: {args.preview} ({', '.join(CLIPS)})")
        times = [float(x) for x in args.times.split(",") if x.strip()]
        save_preview(args.preview, CLIPS[args.preview], times)
        return
    if args.clip:
        if args.clip not in CLIPS:
            ap.error(f"unknown clip: {args.clip} ({', '.join(CLIPS)})")
        encode_clip(args.clip, use_audio=not args.silent)
        return
    if args.all:
        for name in CLIPS:
            encode_clip(name, use_audio=not args.silent)
        encode_showreel(use_audio=not args.silent)
        encode_showreel(["deep_sea", "fireworks_2027"], use_audio=not args.silent,
                        out_name="episode2_256x64.mp4",
                        audio_name="episode2_256x64.wav")
        return
    if args.showreel:
        order = [x.strip() for x in args.order.split(",") if x.strip()] if args.order else None
        out_name = args.out_name or "showreel_256x64.mp4"
        audio_name = ("showreel.wav" if out_name == "showreel_256x64.mp4"
                      else Path(out_name).with_suffix(".wav").name)
        encode_showreel(order, use_audio=not args.silent, out_name=out_name,
                        audio_name=audio_name)
        return
    ap.error("no mode selected")


if __name__ == "__main__":
    main()
