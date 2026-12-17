#!/usr/bin/env python3
"""Music-spectrum visualizer streamed to the LED wall (default 256x64).

Look: 256 rainbow-gradient bars across the width (low -> high frequency, left
to right), sparse white peak dots, drifting sparkles, a thin waveform, and the
card's live scan-out refresh rate in the top-left corner (read every second
from /api/status). Bars are rendered at the panel's native resolution and
pushed over UDP (port 7000, same "BM" chunk protocol as tools/send_image.py).

Without --audio it plays a procedural, music-like pattern (no audio file
needed). With --audio song.mp3 the bars are driven by a real FFT of the
decoded audio (ffmpeg must be on PATH), and the audio is also played through
the PC's default output device so you hear what the bars show. The track plays
once unless --loop is given. --mute suppresses the local playback.
"""
import argparse
import colorsys
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request

import numpy as np
from PIL import Image, ImageDraw

try:
    import winsound
except ImportError:  # not on Windows
    winsound = None

HEADER_FMT = "<2sHBBHH"
HEADER_SIZE = struct.calcsize(HEADER_FMT)
MAX_PAYLOAD = 1462
BYTES_PER_CHUNK = (MAX_PAYLOAD // 3) * 3  # 1461 (pixel-aligned)

SR = 44100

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


def build_palette(n):
    """Pink/magenta (bass, left) -> orange -> green -> cyan (treble, right)."""
    cols = []
    for i in range(n):
        t = i / max(1, n - 1)
        h = ((320.0 + 225.0 * t) % 360.0) / 360.0
        r, g, b = colorsys.hsv_to_rgb(h, 0.88, 1.0)
        cols.append((int(r * 255), int(g * 255), int(b * 255)))
    return cols


def make_procedural(fps, seconds, n_bands, width, seed, bpm):
    """Synthesize a pseudo-music spectrum: kick/snare/hat + melody + sweeps."""
    rng = np.random.default_rng(seed)
    n = int(seconds * fps)
    t = np.arange(n, dtype=np.float32) / fps
    xf = np.linspace(0.0, 1.0, n_bands, dtype=np.float32)

    beat_hz = bpm / 60.0
    ph = (t * beat_hz) % 1.0
    bidx = np.floor(t * beat_hz).astype(int)
    kick = np.exp(-ph * 7.0) * (ph < 0.55)
    snare = np.where(bidx % 2 == 1, np.exp(-ph * 9.0), 0.0)
    hat_ph = (ph + 0.5) % 1.0
    hat = np.exp(-hat_ph * 22.0) * 0.55

    low = np.exp(-((xf - 0.05) / 0.13) ** 2)
    mid = np.exp(-((xf - 0.42) / 0.16) ** 2)
    high = np.exp(-((xf - 0.88) / 0.12) ** 2)
    tilt = 0.35 + 0.65 * np.exp(-2.2 * xf)

    bands = (
        kick[:, None] * low[None, :] * 1.0
        + snare[:, None] * mid[None, :] * 0.8
        + hat[:, None] * high[None, :] * 0.7
        + 0.16 * tilt[None, :]
    )

    # Melody notes with a fast attack / slow decay (widths scale with band count).
    n_slots = int(seconds * beat_hz)
    for s in range(n_slots):
        if rng.random() < 0.45:
            start = s / beat_hz
            dur = rng.uniform(0.8, 2.4) / beat_hz
            center = rng.uniform(0.15, 0.92) * n_bands
            wid = rng.uniform(0.019, 0.055) * n_bands
            amp = rng.uniform(0.35, 0.75)
            f0 = int(start * fps)
            f1 = min(n, int((start + dur) * fps))
            if f1 <= f0:
                continue
            tt = (np.arange(f0, f1) - f0) / float(max(1, f1 - f0 - 1))
            env = np.minimum(tt * 8.0, 1.0) * np.exp(-tt * 2.0)
            prof = np.exp(-((np.arange(n_bands) - center) / wid) ** 2)
            bands[f0:f1] += (amp * env)[:, None] * prof[None, :]

    # Periodic sweeps.
    for s in range(0, n_slots, 8):
        start = s / beat_hz
        dur = 4.0 / beat_hz
        f0, f1 = int(start * fps), min(n, int((start + dur) * fps))
        if f1 <= f0:
            continue
        centers = (np.linspace(0.92, 0.12, f1 - f0) if (s // 8) % 2 == 0
                   else np.linspace(0.12, 0.92, f1 - f0)) * n_bands
        for k in range(f1 - f0):
            prof = np.exp(-((np.arange(n_bands) - centers[k]) / (0.047 * n_bands)) ** 2)
            bands[f0 + k] += 0.25 * prof * (0.5 + 0.5 * np.sin(np.pi * k / max(1, f1 - f0 - 1)))

    # Spatially smooth noise so 1-pixel-wide bars don't turn into grass.
    coarse_n = max(8, n_bands // 6)
    coarse = rng.random((n, coarse_n)).astype(np.float32)
    xc = np.linspace(0.0, 1.0, coarse_n)
    xb = np.linspace(0.0, 1.0, n_bands)
    noise = np.empty((n, n_bands), dtype=np.float32)
    for i in range(n):
        noise[i] = np.interp(xb, xc, coarse[i])
    bands += 0.06 * noise * tilt[None, :]

    # Fast attack, slow release.
    out = np.empty_like(bands)
    prev = np.zeros(n_bands, dtype=np.float32)
    for i in range(n):
        prev = np.maximum(bands[i], prev * 0.80)
        out[i] = prev
    p = max(float(np.percentile(out, 99.0)), 1e-6)
    out = np.clip(out / p, 0.0, 1.0).astype(np.float32)

    waves = np.empty((n, width), dtype=np.float32)
    xw = np.linspace(0.0, 1.0, width, dtype=np.float32)
    for i in range(n):
        w = (
            0.55 * np.sin(2 * np.pi * (xw * 3.0 + t[i] * 1.7))
            + 0.30 * np.sin(2 * np.pi * (xw * 7.0 - t[i] * 2.9))
            + 0.15 * np.sin(2 * np.pi * (xw * 13.0 + t[i] * 4.3))
        )
        waves[i] = w * (0.18 + 0.75 * kick[i] + 0.25 * hat[i])
    return out, waves


def decode_audio(path, sr=SR):
    """Decode an audio file to mono float32 PCM with ffmpeg."""
    cmd = [
        "ffmpeg", "-v", "error", "-i", path,
        "-ac", "1", "-ar", str(sr), "-f", "s16le", "-",
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.decode(errors="replace"))
    return np.frombuffer(res.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def make_audio_pcm(pcm, fps, n_bands, width, sr=SR, max_seconds=None):
    """Per-frame band heights + waveform from decoded PCM.

    Bands are log-spaced from 40 Hz to 16 kHz, so index 0 is bass and the last
    index is treble. Magnitudes are sampled (interpolated) at the band centers
    so all 256 columns carry information even though the FFT bin count is
    smaller than the band count at low frequencies.
    """
    if max_seconds:
        pcm = pcm[: int(max_seconds * sr)]
    dur = len(pcm) / float(sr)
    n = int(dur * fps)
    if n <= 0:
        raise RuntimeError("audio too short")

    win = 4096
    freqs = np.fft.rfftfreq(win, 1.0 / sr)
    edges = np.geomspace(40.0, min(16000.0, sr * 0.45), n_bands + 1)
    centers = np.sqrt(edges[:-1] * edges[1:])
    centers_log = np.log2(centers)
    fpos_log = np.log2(np.maximum(freqs[1:], 1e-3))
    envwin = np.hanning(win).astype(np.float32)

    db = np.zeros((n, n_bands), dtype=np.float32)
    for i in range(n):
        c = int(i / fps * sr)
        s = max(0, min(len(pcm) - win, c - win // 2))
        seg = pcm[s:s + win]
        if len(seg) < win:
            seg = np.pad(seg, (0, win - len(seg)))
        mag = np.abs(np.fft.rfft(seg * envwin))
        vals = np.interp(centers_log, fpos_log, mag[1:])
        db[i] = 20.0 * np.log10(vals + 1e-7)

    # Remove each band's static level, then map a 40 dB window to 0..1.
    ref = np.percentile(db, 95, axis=0)
    h = np.clip((db - ref[None, :] + 40.0) / 40.0, 0.0, 1.0)

    out = np.empty_like(h)
    prev = np.zeros(n_bands, dtype=np.float32)
    for i in range(n):
        prev = np.maximum(h[i], prev * 0.78)
        out[i] = prev
    out = np.clip(out / max(float(np.percentile(out, 99.5)), 1e-6), 0.0, 1.0).astype(np.float32)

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
    return out, waves


def _status_url(host, http_port):
    port = "" if int(http_port) == 80 else f":{http_port}"
    return f"http://{host}{port}/api/status"


def _refresh_counters(js):
    rc = js.get("refresh_count")
    clk = js.get("chain", {}).get("clock_ms")
    if rc is None or clk is None:
        return None
    return float(rc), float(clk)


def query_refresh_hz(host, http_port=80, interval=1.0):
    """Read the card's scan-out refresh rate from two /api/status samples."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    url = _status_url(host, http_port)
    try:
        with opener.open(url, timeout=2.0) as r:
            a = _refresh_counters(json.loads(r.read().decode("utf-8", "replace")))
        time.sleep(interval)
        with opener.open(url, timeout=2.0) as r:
            b = _refresh_counters(json.loads(r.read().decode("utf-8", "replace")))
    except Exception:
        return None
    if a is None or b is None:
        return None
    dt = (b[1] - a[1]) / 1000.0
    if dt <= 0.05 or b[0] < a[0]:
        return None
    hz = (b[0] - a[0]) / dt
    return hz if 10.0 < hz < 5000.0 else None


def _refresh_poller(host, http_port, state, stop_evt):
    """Background thread: keep state['text'] = live panel refresh rate (Hz)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    url = _status_url(host, http_port)
    prev = None
    vals = []
    while not stop_evt.is_set():
        try:
            with opener.open(url, timeout=1.5) as r:
                js = json.loads(r.read().decode("utf-8", "replace"))
            cur = _refresh_counters(js)
            if cur is not None:
                if prev is not None:
                    dt = (cur[1] - prev[1]) / 1000.0
                    if dt > 0.1 and cur[0] >= prev[0]:
                        hz = (cur[0] - prev[0]) / dt
                        if 10.0 < hz < 5000.0:
                            vals.append(hz)
                            vals[:] = vals[-3:]
                            state["text"] = str(int(round(float(np.median(vals)))))
                prev = cur
        except Exception:
            pass
        stop_evt.wait(1.0)


def prepare_playback_wav(audio_path, duration, sr=SR):
    """Make a WAV trimmed to exactly the visual loop length, for winsound."""
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out", "spectrum_playback.wav")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-i", audio_path,
        "-t", f"{duration:.6f}",
        "-ac", "2", "-ar", str(sr), "-c:a", "pcm_s16le", out,
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.decode(errors="replace"))
    return out


class Renderer:
    def __init__(self, width, height, bpm, n_bands=256, seed=1):
        self.W, self.H = width, height
        self.n_bands = n_bands
        self.colors = build_palette(n_bands)
        self.bar_w = max(1, width // n_bands)
        self.bar_px = max(1, self.bar_w - 1)
        self.base = height - 1
        self.max_h = int(height * 0.70)
        self.peaks = np.zeros(n_bands, dtype=np.float32)
        self.peak_step = max(1, n_bands // 64)
        self.particles = []
        self.rng = np.random.default_rng(seed + 99)
        self.wave_center = int(height * 0.22)
        self.wave_amp = max(3, int(height * 0.13))
        self.peak_speed = max(8.0, height * 0.30)
        self.bpm = bpm
        self.cyan = (0, 225, 255)

    def _draw_text(self, d, text, x, y, color, scale):
        cx = x
        for ch in text:
            glyph = FONT3x5.get(ch)
            if glyph is None:
                cx += 4 * scale
                continue
            for gy, row in enumerate(glyph):
                for gx, v in enumerate(row):
                    if v == "1":
                        d.rectangle(
                            [cx + gx * scale, y + gy * scale,
                             cx + gx * scale + scale - 1, y + gy * scale + scale - 1],
                            fill=color,
                        )
            cx += 4 * scale

    def _update_particles(self, dt, heights):
        alive = []
        for p in self.particles:
            p["x"] += p["vx"] * dt
            p["y"] += p["vy"] * dt
            p["life"] -= dt
            if p["life"] > 0 and 0 <= p["x"] < self.W and 1 <= p["y"] < self.H:
                alive.append(p)
        self.particles = alive
        w = heights.astype(np.float64) + 1e-3
        w /= w.sum()
        for _ in range(2):
            band = int(self.rng.choice(self.n_bands, p=w))
            hpx = int(round(float(np.clip(heights[band], 0, 1)) * self.max_h))
            if hpx < 3:
                continue
            x = band * self.bar_w + self.bar_px // 2 + int(self.rng.integers(-1, 2))
            y = self.base - hpx - int(self.rng.integers(1, 4))
            life = float(self.rng.uniform(1.2, 2.8))
            self.particles.append({
                "x": float(x), "y": float(y),
                "vx": float(self.rng.uniform(-5, 5)),
                "vy": float(-self.rng.uniform(6, 20)),
                "life": life, "max": life,
                "color": self.colors[band],
            })
        if len(self.particles) > 140:
            self.particles = self.particles[-140:]

    def render(self, heights, wave, dt, text=None):
        W, H = self.W, self.H
        img = Image.new("RGB", (W, H), (0, 0, 0))
        d = ImageDraw.Draw(img)

        # Thin gradient status line across the top, brightness tracks the level.
        lvl = float(np.mean(np.sort(heights)[-max(4, self.n_bands // 8):]))
        f = 0.28 + 0.6 * lvl
        for x in range(W):
            c = self.colors[min(self.n_bands - 1, x * self.n_bands // W)]
            d.point((x, 0), fill=(int(c[0] * f), int(c[1] * f), int(c[2] * f)))

        # Bars and falling peak dots (one dot every peak_step bars).
        for i in range(self.n_bands):
            hpx = int(round(float(np.clip(heights[i], 0, 1)) * self.max_h))
            x0 = i * self.bar_w
            x1 = min(W - 1, x0 + self.bar_px - 1)
            if hpx > 0:
                d.rectangle([x0, self.base - hpx + 1, x1, self.base], fill=self.colors[i])
            if hpx >= self.peaks[i]:
                self.peaks[i] = hpx
            else:
                self.peaks[i] = max(0.0, self.peaks[i] - self.peak_speed * dt)
            if i % self.peak_step == 0:
                pk = int(round(self.peaks[i]))
                if pk > 0:
                    py = self.base - pk
                    if py >= 1:
                        d.point((min(W - 1, x0 + self.bar_px // 2), py), fill=(255, 255, 255))

        # Thin waveform line in the upper third.
        pts = []
        for x in range(W):
            yy = int(round(self.wave_center + float(wave[x]) * self.wave_amp))
            pts.append((x, max(1, min(H - 2, yy))))
        d.line(pts, fill=(185, 195, 205), width=1)

        # Drifting sparkles above the bar tops.
        self._update_particles(dt, heights)
        for p in self.particles:
            fac = max(0.15, p["life"] / p["max"])
            c = p["color"]
            d.point((int(round(p["x"])), int(round(p["y"]))),
                    fill=(int(c[0] * fac), int(c[1] * fac), int(c[2] * fac)))

        # Live refresh-rate digits, top-left, drawn last so they stay readable.
        if text:
            self._draw_text(d, text, 2, 2, self.cyan, 2)
        return img.tobytes()


def _send_packet(sock, data, dest):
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


def main():
    ap = argparse.ArgumentParser(description="Stream a music-spectrum visualizer to the LED wall")
    ap.add_argument("--host", default="10.10.10.50")
    ap.add_argument("--port", type=int, default=7000)
    ap.add_argument("--width", type=int, default=256)
    ap.add_argument("--height", type=int, default=64)
    ap.add_argument("--fps", type=float, default=15.0)
    ap.add_argument("--bpm", type=int, default=122)
    ap.add_argument("--audio", default=None, help="audio file to visualize (mp3/wav/flac/...)")
    ap.add_argument("--loop", action="store_true", help="loop audio when it ends")
    ap.add_argument("--mute", action="store_true", help="do not play the audio out loud")
    ap.add_argument("--seconds", type=float, default=0.0, help="stop after N seconds (0 = forever)")
    ap.add_argument("--http-port", type=int, default=80,
                    help="card HTTP port used to read the panel refresh rate")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--snapshot", default=None, help="render a preview PNG and exit")
    ap.add_argument("--snapshot-frame", type=int, default=90,
                    help="frame index used by --snapshot (default 90)")
    args = ap.parse_args()

    n_bands = min(256, args.width)
    if args.audio:
        if not os.path.isfile(args.audio):
            print(f"error: audio not found: {args.audio}", file=sys.stderr)
            sys.exit(1)
        pcm = decode_audio(args.audio)
        frames, waves = make_audio_pcm(pcm, args.fps, n_bands, args.width)
    else:
        frames, waves = make_procedural(args.fps, 60.0, n_bands, args.width, args.seed, args.bpm)

    r = Renderer(args.width, args.height, args.bpm, n_bands, seed=args.seed)

    if args.snapshot:
        hz = query_refresh_hz(args.host, args.http_port)
        text = f"{int(round(hz))}" if hz else "---"
        target = max(0, min(args.snapshot_frame, len(frames) - 1))
        data = None
        for j in range(target + 1):
            data = r.render(frames[j], waves[j], 1.0 / args.fps, text=text)
        Image.frombytes("RGB", (args.width, args.height), data).save(args.snapshot)
        print("wrote", args.snapshot, "refresh", text)
        return

    loop_seconds = len(frames) / args.fps
    frame_period = 1.0 / args.fps
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    dest = (args.host, args.port)
    n_chunks = (args.width * args.height * 3 + BYTES_PER_CHUNK - 1) // BYTES_PER_CHUNK
    chunk_delay = (0.82 / args.fps) / n_chunks
    frame_id = int(time.time()) & 0xFFFF

    refresh_state = {"text": "---"}
    stop_evt = threading.Event()
    poller = threading.Thread(
        target=_refresh_poller,
        args=(args.host, args.http_port, refresh_state, stop_evt),
        daemon=True,
    )
    poller.start()

    print(
        f"streaming spectrum{' (audio: ' + os.path.basename(args.audio) + ')' if args.audio else ' (procedural)'}"
        f" {args.width}x{args.height} @ {args.fps:.1f} fps -> {args.host}:{args.port}",
        file=sys.stderr,
    )

    # Play the audio on the PC's default output device, in sync with the bars.
    sound_wav = None
    if args.audio and not args.mute:
        if winsound is None:
            print("warn: winsound unavailable; audio is not played out loud", file=sys.stderr)
        else:
            try:
                sound_wav = prepare_playback_wav(args.audio, loop_seconds)
            except Exception as e:
                print(f"warn: could not prepare audio playback: {e}", file=sys.stderr)
    if args.audio and args.mute:
        print("audio out: muted (--mute)", file=sys.stderr)
    if sound_wav is not None:
        flags = winsound.SND_FILENAME | winsound.SND_ASYNC
        if args.loop:
            flags |= winsound.SND_LOOP
        try:
            winsound.PlaySound(sound_wav, flags)
            print(f"audio out: {os.path.basename(args.audio)} on the default playback device"
                  f"{' (looping)' if args.loop else ''}", file=sys.stderr)
        except Exception as e:
            print(f"warn: could not start audio playback: {e}", file=sys.stderr)
            sound_wav = None

    t_start = time.monotonic()
    deadline = t_start + args.seconds if args.seconds > 0 else None
    end_time = t_start + loop_seconds if (args.audio and not args.loop) else None
    count = 0
    try:
        while True:
            if deadline and time.monotonic() >= deadline:
                break
            if end_time and time.monotonic() >= end_time:
                break
            # Wall-clock indexing keeps bars in step with the sound even when
            # the achieved send rate is below the analysis frame rate.
            elapsed = time.monotonic() - t_start
            i = int(elapsed * args.fps) % len(frames)
            t0 = time.monotonic()
            data = r.render(frames[i], waves[i], frame_period,
                            text=refresh_state["text"])
            for k in range(n_chunks):
                chunk = data[k * BYTES_PER_CHUNK:(k + 1) * BYTES_PER_CHUNK]
                hdr = struct.pack(HEADER_FMT, b"BM", frame_id, k, n_chunks,
                                  args.width, args.height)
                if not _send_packet(sock, hdr + chunk, dest):
                    print("\nwarn: dropped a chunk after retries", file=sys.stderr)
                if k < n_chunks - 1:
                    time.sleep(chunk_delay)
            frame_id = (frame_id + 1) & 0xFFFF
            count += 1
            if count % 30 == 0:
                el = time.monotonic() - t_start
                print(f"\rframe {count}  {count / max(el, 1e-6):.1f} fps  {refresh_state['text']} Hz",
                      end="", file=sys.stderr, flush=True)
            rem = frame_period - (time.monotonic() - t0)
            if rem > 0:
                time.sleep(rem)
    except KeyboardInterrupt:
        pass
    finally:
        if winsound is not None:
            try:
                winsound.PlaySound(None, 0)
            except Exception:
                pass
        stop_evt.set()
        sock.close()
    el = time.monotonic() - t_start
    print(f"\nDone: {count} frames in {el:.1f}s ({count / max(el, 1e-6):.1f} fps)",
          file=sys.stderr)


if __name__ == "__main__":
    main()
