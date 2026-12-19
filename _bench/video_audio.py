#!/usr/bin/env python3
"""Original synthesized soundtracks for the 256x64 LED wall videos.

All four tracks are 16 s seamless loops at 120 BPM in A minor, built from
synthesized oscillators, drums and noise.  No samples or third-party music
are used.  Events are mixed into a circular buffer so release tails wrap
around the loop boundary; echo/delay and the final high-pass are circular as
well, which makes the loop click-free.

Usage:
    python video_audio.py --clip neon_type
    python video_audio.py --all
"""
from __future__ import annotations

import argparse
import math
from functools import lru_cache
from pathlib import Path

import numpy as np
from scipy import signal
from scipy.io import wavfile

BENCH = Path(__file__).resolve().parent
OUT_DIR = BENCH / "out" / "video_audio"

SR = 44100
DURATION = 16.0
N = int(round(DURATION * SR))
BPM = 120.0
BEAT = 60.0 / BPM
BAR = 4.0 * BEAT
TWO_PI = 2.0 * math.pi

# two bars (4 s) of one chord each; the whole form is 8 bars / 16 s
SEGMENTS = [
    dict(start=0.0, root=45, chord=(57, 60, 64, 69), arp=(69, 72, 76, 81),
         lush=(57, 60, 64, 69, 71)),                                   # Am(add9)
    dict(start=4.0, root=41, chord=(53, 57, 60, 65), arp=(65, 69, 72, 77),
         lush=(53, 57, 60, 64, 69)),                                   # Fmaj7
    dict(start=8.0, root=48, chord=(55, 60, 64, 67), arp=(67, 72, 76, 79),
         lush=(55, 60, 64, 67, 71)),                                   # Cmaj7/G
    dict(start=12.0, root=43, chord=(55, 59, 62, 67), arp=(67, 71, 74, 79),
         lush=(55, 59, 62, 67, 69)),                                   # Gadd9
]

# D minor for the deep-sea piece: Dm - Bb - F - C
SEGMENTS_DM = [
    dict(start=0.0, root=38, chord=(50, 53, 57, 62), arp=(74, 77, 81, 86),
         lush=(50, 53, 57, 62, 64)),                                   # Dm(add9)
    dict(start=4.0, root=34, chord=(46, 50, 53, 58), arp=(70, 74, 77, 82),
         lush=(46, 50, 53, 58, 62)),                                   # Bb(add9)
    dict(start=8.0, root=41, chord=(53, 57, 60, 65), arp=(72, 77, 81, 84),
         lush=(53, 57, 60, 65, 69)),                                   # F
    dict(start=12.0, root=36, chord=(48, 52, 55, 60), arp=(72, 76, 79, 84),
         lush=(48, 52, 55, 60, 64)),                                   # C
]

# C major for the fireworks/New Year piece: C - G - Am - F
SEGMENTS_C = [
    dict(start=0.0, root=36, chord=(48, 52, 55, 60), arp=(72, 76, 79, 84),
         lush=(48, 52, 55, 60, 64)),                                   # C
    dict(start=4.0, root=43, chord=(55, 59, 62, 67), arp=(67, 71, 74, 79),
         lush=(55, 59, 62, 67, 71)),                                   # G
    dict(start=8.0, root=45, chord=(57, 60, 64, 69), arp=(69, 72, 76, 81),
         lush=(57, 60, 64, 69, 71)),                                   # Am
    dict(start=12.0, root=41, chord=(53, 57, 60, 65), arp=(65, 69, 72, 77),
         lush=(53, 57, 60, 65, 69)),                                   # F
]


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def midi_hz(midi):
    return 440.0 * (2.0 ** ((float(midi) - 69.0) / 12.0))


def smoothstep(a, b, x):
    t = np.clip((x - a) / (b - a), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


@lru_cache(maxsize=256)
def _sos(kind, c1, c2, order):
    if kind == "lp":
        return signal.butter(order, c1, btype="low", fs=SR, output="sos")
    if kind == "hp":
        return signal.butter(order, c1, btype="high", fs=SR, output="sos")
    return signal.butter(order, [c1, c2], btype="bandpass", fs=SR, output="sos")


def lp(x, cutoff, order=2):
    return signal.sosfilt(_sos("lp", float(cutoff), 0.0, int(order)), x)


def hp(x, cutoff, order=2):
    return signal.sosfilt(_sos("hp", float(cutoff), 0.0, int(order)), x)


def bp(x, lo, hi, order=2):
    return signal.sosfilt(_sos("bp", float(lo), float(hi), int(order)), x)


def adsr(gate, attack=0.005, decay=0.1, sustain=0.7, release=0.1):
    ng = max(1, int(round(gate * SR)))
    nr = max(0, int(round(release * SR)))
    env = np.ones(ng + nr, dtype=np.float32)
    a = min(int(round(attack * SR)), ng)
    if a > 0:
        env[:a] = np.linspace(0.0, 1.0, a, dtype=np.float32)
    d = min(int(round(decay * SR)), ng - a)
    if d > 0:
        env[a:a + d] = np.linspace(1.0, sustain, d, dtype=np.float32)
    if a + d < ng:
        env[a + d:ng] = sustain
    if nr > 0:
        start = env[ng - 1] if ng > 0 else 0.0
        env[ng:] = np.linspace(start, 0.0, nr, dtype=np.float32)
    return env


def fade_edges(sig, fin=0.001, fout=0.012):
    sig = np.asarray(sig, dtype=np.float32).copy()
    n = len(sig)
    a = min(int(round(fin * SR)), n)
    b = min(int(round(fout * SR)), n)
    if a > 1:
        sig[:a] *= np.linspace(0.0, 1.0, a, dtype=np.float32)
    if b > 1:
        sig[-b:] *= np.linspace(1.0, 0.0, b, dtype=np.float32)
    return sig


def normalize(sig, peak=1.0):
    sig = np.asarray(sig, dtype=np.float32)
    m = float(np.max(np.abs(sig))) if len(sig) else 0.0
    if m > 0:
        sig = sig * (peak / m)
    return sig.astype(np.float32)


def bus():
    return np.zeros((N, 2), dtype=np.float32)


def add(bus_, sig, when, gain=1.0, pan=0.0):
    """Add a mono/stereo event at `when` seconds into the circular mix."""
    if sig.ndim == 1:
        if abs(pan) < 1e-6:
            st = np.stack([sig, sig], axis=1)
        else:
            left = sig * min(1.0, 1.0 - pan)
            right = sig * min(1.0, 1.0 + pan)
            st = np.stack([left, right], axis=1)
    else:
        st = sig
    st = st.astype(np.float32, copy=False) * gain
    start = int(round(when * SR)) % N
    n = st.shape[0]
    first = min(n, N - start)
    bus_[start:start + first] += st[:first]
    if first < n:
        bus_[:n - first] += st[first:]


def pingpong(bus_, delay_s, feedback=0.35, wet=0.35, taps=4):
    out = bus_.copy()
    echo = bus_.copy()
    d = int(round(delay_s * SR))
    for k in range(1, taps + 1):
        echo = np.roll(echo, d, axis=0) * feedback
        if k % 2 == 1:
            echo = echo[:, ::-1]
        out += echo * wet
    return out.astype(np.float32)


def sidechain(bus_, depth=0.35):
    tt = np.arange(N, dtype=np.float32) / SR
    ph = (tt % BEAT) / BEAT
    duck = 1.0 - depth * np.exp(-ph * 7.0)
    return (bus_ * duck[:, None]).astype(np.float32)


def circular_highpass(mix, cutoff=25.0):
    spec = np.fft.rfft(mix, axis=0)
    f = np.fft.rfftfreq(N, 1.0 / SR)
    h = (f * f) / (f * f + cutoff * cutoff)
    spec *= h[:, None]
    return np.fft.irfft(spec, n=N, axis=0).astype(np.float32)


def periodic_noise(seed, lo, hi):
    rng = np.random.default_rng(seed)
    spec = rng.normal(size=N // 2 + 1) + 1j * rng.normal(size=N // 2 + 1)
    f = np.fft.rfftfreq(N, 1.0 / SR)
    spec *= ((f >= lo) & (f <= hi)).astype(np.float64)
    y = np.fft.irfft(spec, n=N)
    y -= y.mean()
    y /= (np.std(y) + 1e-9)
    return y.astype(np.float32)


def bus_stats(name, b):
    rms = float(np.sqrt(np.mean(b.astype(np.float64) ** 2)))
    peak = float(np.max(np.abs(b)))
    print(f"  {name:6s} rms {20*math.log10(rms+1e-12):6.1f} dBFS  peak {peak:.3f}")


def master(mix, name, stem_info=None):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    mix = circular_highpass(mix)
    mix -= mix.mean(axis=0, keepdims=True)
    rms = float(np.sqrt(np.mean(mix.astype(np.float64) ** 2)))
    if rms <= 1e-9:
        raise RuntimeError(f"empty mix: {name}")
    target_rms = 10.0 ** (-15.5 / 20.0)
    mix = (mix * (target_rms / rms)).astype(np.float32)
    peak = float(np.max(np.abs(mix)))
    if peak > 0.95:
        mix = (mix * (0.95 / peak)).astype(np.float32)
    pcm = np.int16(np.clip(mix, -1.0, 1.0) * 32767.0)
    out = OUT_DIR / f"{name}.wav"
    wavfile.write(out, SR, pcm)
    rms = float(np.sqrt(np.mean(mix.astype(np.float64) ** 2)))
    peak = float(np.max(np.abs(mix)))
    print(f"{name}: peak {peak:.3f}, rms {20*math.log10(rms):.1f} dBFS -> {out}")
    if stem_info:
        for stem_name, sig in stem_info.items():
            bus_stats(stem_name, sig)
    return mix


# --------------------------------------------------------------------------
# instruments
# --------------------------------------------------------------------------

def pad_note(midi, gate, cutoff=1600.0, attack=0.25, decay=0.5, sustain=0.78,
             release=0.9, detune=7.0):
    f = midi_hz(midi)
    ng = int(round(gate * SR))
    nr = int(round(release * SR))
    n = ng + nr
    t = np.arange(n, dtype=np.float32) / SR
    sig = np.zeros(n, dtype=np.float32)
    for i, cents in enumerate((-detune, 0.0, detune)):
        sig += signal.sawtooth(TWO_PI * f * (2.0 ** (cents / 1200.0)) * t + i * 0.6)
    sig = sig * np.float32(1.0 / 3.0)
    sig = lp(sig, cutoff, 2)
    env = adsr(gate, attack, decay, sustain, release)
    return (sig * env).astype(np.float32)


def bass_note(midi, gate, cutoff=650.0, attack=0.004, decay=0.14, sustain=0.55,
              release=0.05, sub=0.35, drive=1.0):
    f = midi_hz(midi)
    ng = int(round(gate * SR))
    nr = int(round(release * SR))
    n = ng + nr
    t = np.arange(n, dtype=np.float32) / SR
    sig = signal.sawtooth(TWO_PI * f * t)
    sig += 0.55 * signal.square(TWO_PI * f * t, duty=0.5)
    if sub:
        sig += sub * np.sin(TWO_PI * (f * 0.5) * t)
    sig = lp(sig, cutoff, 2)
    env = adsr(gate, attack, decay, sustain, release)
    sig = sig * env
    if drive and drive != 1.0:
        sig = np.tanh(sig * drive)
    return sig.astype(np.float32)


def sub_note(midi, gate, attack=0.8, decay=0.5, sustain=0.9, release=1.5,
             cutoff=220.0):
    f = midi_hz(midi)
    ng = int(round(gate * SR))
    nr = int(round(release * SR))
    n = ng + nr
    t = np.arange(n, dtype=np.float32) / SR
    sig = np.sin(TWO_PI * f * t) + 0.25 * np.sin(TWO_PI * f * 2.0 * t)
    sig = lp(sig.astype(np.float32), cutoff, 2)
    return (sig * adsr(gate, attack, decay, sustain, release)).astype(np.float32)


def pluck_note(midi, gate, cutoff=2800.0, attack=0.003, decay=0.10, sustain=0.0,
               release=0.10, detune=5.0):
    f = midi_hz(midi)
    ng = int(round(gate * SR))
    nr = int(round(release * SR))
    n = ng + nr
    t = np.arange(n, dtype=np.float32) / SR
    sig = signal.sawtooth(TWO_PI * f * (2.0 ** (detune / 1200.0)) * t)
    sig += signal.sawtooth(TWO_PI * f * (2.0 ** (-detune / 1200.0)) * t + 0.8)
    sig += 0.35 * signal.square(TWO_PI * (f * 2.0) * t, duty=0.5)
    sig *= np.float32(0.5)
    sig = lp(sig, cutoff, 2)
    env = adsr(gate, attack, decay, sustain, release)
    return (sig * env).astype(np.float32)


def bell_note(midi, decay=1.0, dur=3.0, attack=0.004):
    f = midi_hz(midi)
    n = int(round(dur * SR))
    t = np.arange(n, dtype=np.float32) / SR
    sig = np.zeros(n, dtype=np.float32)
    partials = ((1.0, 1.0, 0.0), (2.0, 0.36, 0.7), (3.01, 0.22, 1.3), (4.17, 0.12, 2.1))
    for ratio, amp, ph in partials:
        sig += amp * np.sin(TWO_PI * f * ratio * t + ph)
    env = np.exp(-t / decay).astype(np.float32)
    a = int(attack * SR)
    env[:a] *= np.linspace(0.0, 1.0, a, dtype=np.float32)
    env[-int(0.05 * SR):] *= np.linspace(1.0, 0.0, int(0.05 * SR), dtype=np.float32)
    return normalize(sig * env, 0.95)


# --------------------------------------------------------------------------
# drums
# --------------------------------------------------------------------------

def make_kick():
    rng = np.random.default_rng(101)
    dur = 0.42
    n = int(round(dur * SR))
    t = np.arange(n, dtype=np.float32) / SR
    f = 43.0 + 135.0 * np.exp(-t / 0.030)
    phase = TWO_PI * np.cumsum(f) / SR
    body = np.sin(phase) * np.exp(-t / 0.105)
    body += 0.18 * np.sin(2.0 * phase) * np.exp(-t / 0.05)
    click = bp(rng.normal(size=n), 1500, 8000, 2) * np.exp(-t / 0.0022) * 0.35
    sig = np.tanh(1.25 * (body + click))
    sig = fade_edges(sig, 0.001, 0.02)
    return normalize(sig, 0.95)


def make_snare(gated=False):
    rng = np.random.default_rng(202 + (1 if gated else 0))
    dur = 0.52 if gated else 0.26
    n = int(round(dur * SR))
    t = np.arange(n, dtype=np.float32) / SR
    noise = bp(rng.normal(size=n), 1300, 6500, 2)
    env = np.exp(-t / 0.07)
    tone = (0.55 * np.sin(TWO_PI * 185.0 * t) * np.exp(-t / 0.045)
            + 0.25 * np.sin(TWO_PI * 330.0 * t) * np.exp(-t / 0.03))
    sig = noise * env * 0.9 + tone
    if gated:
        tail = bp(rng.normal(size=n), 1500, 5200, 2)
        gate_env = 1.0 - smoothstep(0.20, 0.24, t)
        sig = sig + tail * np.exp(-t / 0.22) * 0.38 * gate_env
    sig = fade_edges(sig, 0.001, 0.03)
    return normalize(sig, 0.9)


def make_clap():
    rng = np.random.default_rng(303)
    n = int(round(0.36 * SR))
    t = np.arange(n, dtype=np.float32) / SR
    noise = bp(rng.normal(size=n), 950, 4000, 2)
    env = np.zeros(n, dtype=np.float32)
    for off in (0.0, 0.011, 0.022, 0.034):
        k = int(round(off * SR))
        tt = np.arange(n - k, dtype=np.float32) / SR
        env[k:] += np.exp(-tt / 0.013) * 0.22
    env += np.exp(-t / 0.085) * 0.4
    sig = fade_edges(noise * env, 0.001, 0.03)
    return normalize(sig, 0.85)


def make_hat(open_=False):
    rng = np.random.default_rng(404 + (1 if open_ else 0))
    dur = 0.36 if open_ else 0.09
    n = int(round(dur * SR))
    t = np.arange(n, dtype=np.float32) / SR
    noise = bp(rng.normal(size=n), 6500, 14000, 2)
    env = np.exp(-t / (0.10 if open_ else 0.02))
    sig = fade_edges(noise * env, 0.0005, 0.01)
    return normalize(sig, 0.8)


def make_crash():
    rng = np.random.default_rng(505)
    n = int(round(1.25 * SR))
    t = np.arange(n, dtype=np.float32) / SR
    noise = bp(rng.normal(size=n), 3000, 13000, 2)
    env = np.exp(-t / 0.35)
    sig = fade_edges(noise * env, 0.002, 0.06)
    return normalize(sig, 0.8)


def make_riser(dur=0.7):
    rng = np.random.default_rng(606)
    n = int(round(dur * SR))
    t = np.arange(n, dtype=np.float32) / SR
    noise = bp(rng.normal(size=n), 900, 6000, 2)
    u = t / dur
    env = u ** 2.2
    f = 110.0 * (1.0 + 3.0 * u)
    phase = TWO_PI * np.cumsum(f) / SR
    tone = np.sin(phase) * env * 0.25
    sig = noise * env * 0.8 + tone
    sig = fade_edges(sig, 0.02, 0.008)
    return normalize(sig, 0.75)


def lead_note(midi, gate, cutoff=3200.0, attack=0.02, decay=0.12, sustain=0.70,
              release=0.15, detune=6.0, vibrato=0.0035, vib_hz=5.2):
    """Bright synth lead with a small vibrato."""
    f = midi_hz(midi)
    ng = int(round(gate * SR))
    nr = int(round(release * SR))
    n = ng + nr
    t = np.arange(n, dtype=np.float32) / SR
    phase = TWO_PI * f * t + (f * vibrato / vib_hz) * np.sin(TWO_PI * vib_hz * t)
    phase2 = (TWO_PI * f * (2.0 ** (detune / 1200.0)) * t
              + (f * vibrato / vib_hz) * np.sin(TWO_PI * vib_hz * t + 0.5))
    sig = 0.55 * signal.sawtooth(phase)
    sig += 0.35 * signal.square(phase, duty=0.5)
    sig += 0.45 * signal.sawtooth(phase2)
    sig = sig / np.float32(1.35)
    sig = lp(sig.astype(np.float32), cutoff, 2)
    env = adsr(gate, attack, decay, sustain, release)
    return (sig * env).astype(np.float32)


def make_firework_boom():
    rng = np.random.default_rng(707)
    n = int(round(1.25 * SR))
    t = np.arange(n, dtype=np.float32) / SR
    f = 38.0 + 95.0 * np.exp(-t / 0.045)
    phase = TWO_PI * np.cumsum(f) / SR
    thump = np.sin(phase) * np.exp(-t / 0.14)
    noise = bp(rng.normal(size=n), 120, 2800, 2)
    crackle = bp(rng.normal(size=n), 1500, 6500, 2)
    env_noise = np.exp(-t / 0.09) + 0.22 * np.exp(-t / 0.45)
    sig = 0.9 * thump + 0.55 * noise * env_noise + 0.20 * crackle * np.exp(-t / 0.05)
    sig = fade_edges(np.tanh(1.2 * sig), 0.002, 0.08)
    return normalize(sig, 0.85)


def make_firework_whistle(dur=0.55):
    rng = np.random.default_rng(717)
    n = int(round(dur * SR))
    t = np.arange(n, dtype=np.float32) / SR
    u = np.clip(t / dur, 0.0, 1.0)
    f = 420.0 + 1400.0 * (u ** 1.6)
    phase = TWO_PI * np.cumsum(f) / SR
    tone = np.sin(phase) * (0.2 + 0.8 * u ** 1.3)
    shim = bp(rng.normal(size=n), 2500, 7000, 2) * (u ** 2.0) * 0.15
    sig = tone + shim
    sig *= smoothstep(0.0, 0.06, t)
    sig = fade_edges(sig, 0.0, 0.005)
    return normalize(sig, 0.75)

# --------------------------------------------------------------------------
# arrangement helpers
# --------------------------------------------------------------------------

def add_pad_chord(dest, start, midis, gate, gain, pan_spread=0.5, **kwargs):
    mids = list(midis)
    for i, m in enumerate(mids):
        sig = pad_note(m, gate, **kwargs)
        p = pan_spread * (2.0 * i / (len(mids) - 1) - 1.0) if len(mids) > 1 else 0.0
        add(dest, sig, start, gain, p)


def add_bass_pattern(dest, seg, pattern, step, gate, gain, **kwargs):
    for j, semis in enumerate(pattern):
        sig = bass_note(seg["root"] + semis, gate, **kwargs)
        add(dest, sig, seg["start"] + j * step, gain)


def add_arp_pattern(dest, seg, pattern, step, gate, gain, cutoff, pan_amount=0.3,
                    **kwargs):
    for j, idx in enumerate(pattern):
        sig = pluck_note(seg["arp"][idx % len(seg["arp"])], gate, cutoff=cutoff, **kwargs)
        g = gain * (1.25 if j % 4 == 0 else 0.92)
        pan = pan_amount * (1.0 if j % 2 else -1.0)
        add(dest, sig, seg["start"] + j * step, g, pan)


def drum_groove(kind):
    drums = bus()
    kick = make_kick()
    snare = make_snare(gated=(kind == "retro"))
    clap = make_clap()
    hat_c = make_hat(False)
    hat_o = make_hat(True)
    for beat in range(32):
        t = beat * BEAT
        kg = 0.88 if beat % 4 == 0 else 0.80
        if kind == "retro":
            add(drums, kick, t, kg * 0.9)
        elif kind == "warp":
            add(drums, kick, t, kg)
        else:
            add(drums, kick, t, kg)
        if beat % 4 in (1, 3):
            if kind == "retro":
                add(drums, snare, t, 0.50)
            elif kind == "warp":
                add(drums, snare, t, 0.40)
                add(drums, clap, t, 0.22)
            else:
                add(drums, snare, t, 0.40)
                add(drums, clap, t, 0.22)
    for step in range(128):
        t = step * 0.125
        if kind == "retro":
            if step % 4 == 0:
                add(drums, hat_c, t, 0.07)
            elif step % 4 == 2:
                add(drums, hat_o, t, 0.09)
        elif kind == "warp":
            add(drums, hat_c, t, 0.080 if step % 2 == 0 else 0.050)
            if step % 4 == 2:
                add(drums, hat_o, t, 0.11)
        else:
            add(drums, hat_c, t, 0.085 if step % 2 == 0 else 0.050)
            if step % 4 == 2:
                add(drums, hat_o, t, 0.10)
    if kind == "retro":
        snare_short = make_snare(False)
        for bar_start in (7.5, 15.5):
            for k in range(4):
                add(drums, snare_short, bar_start + k * 0.125, 0.14 + 0.05 * k)
    return drums


# --------------------------------------------------------------------------
# tracks
# --------------------------------------------------------------------------

def track_neon_type():
    print("rendering neon_type ...")
    drums = drum_groove("neon")
    fx = bus()
    crash = make_crash()
    riser = make_riser(0.7)
    for t in (0.0, 4.0, 8.0, 12.0):
        add(fx, crash, t, 0.17)
    for t in (3.3, 7.3, 11.3, 15.3):
        add(fx, riser, t, 0.12)

    pads = bus()
    for seg in SEGMENTS:
        add_pad_chord(pads, seg["start"], seg["chord"], 4.0, 0.185, 0.55,
                      cutoff=1700, attack=0.16, decay=0.5, sustain=0.80, release=0.9,
                      detune=7.0)
        add_pad_chord(pads, seg["start"], [m + 12 for m in seg["chord"]], 4.0, 0.075, 0.6,
                      cutoff=2400, attack=0.18, decay=0.5, sustain=0.75, release=0.8,
                      detune=8.0)

    bass = bus()
    bass_pattern = [0, 0, 0, 12, 0, 0, 7, 0, 0, 0, 12, 0, 0, 7, 0, 0]
    for seg in SEGMENTS:
        add_bass_pattern(bass, seg, bass_pattern, 0.25, 0.21, 0.52,
                         cutoff=650, attack=0.004, decay=0.14, sustain=0.55,
                         release=0.05, sub=0.35, drive=1.0)

    arps = bus()
    arp_base = [0, 1, 2, 3, 2, 1, 0, 1, 2, 3, 2, 1, 0, 2, 1, 3]
    for seg in SEGMENTS:
        add_arp_pattern(arps, seg, arp_base * 2, 0.125, 0.095, 0.28, 2600,
                        pan_amount=0.3, attack=0.003, decay=0.075, sustain=0.0,
                        release=0.09, detune=5.0)
    arps = pingpong(arps, 0.375, feedback=0.36, wet=0.32, taps=4)

    pads = sidechain(pads, 0.34)
    bass = sidechain(bass, 0.45)
    arps = sidechain(arps, 0.18)

    mix = drums * 0.65 + bass * 1.10 + pads * 1.35 + arps * 2.30 + fx * 2.00
    return master(mix, "neon_type", {"drums": drums, "bass": bass, "pads": pads,
                                     "arps": arps, "fx": fx})


def track_retro_sun():
    print("rendering retro_sun ...")
    drums = drum_groove("retro")
    fx = bus()
    crash = make_crash()
    riser = make_riser(0.7)
    for t in (0.0, 8.0):
        add(fx, crash, t, 0.18)
    for t in (7.2, 15.2):
        add(fx, riser, t, 0.08)

    pads = bus()
    for seg in SEGMENTS:
        add_pad_chord(pads, seg["start"], seg["chord"], 4.0, 0.20, 0.60,
                      cutoff=1200, attack=0.30, decay=0.60, sustain=0.82, release=1.1,
                      detune=9.0)
        add_pad_chord(pads, seg["start"], [m + 12 for m in seg["chord"]], 4.0, 0.07, 0.65,
                      cutoff=1800, attack=0.4, decay=0.6, sustain=0.75, release=1.0,
                      detune=10.0)

    bass = bus()
    bass_pattern = [0, 0, 0, 0, 12, 0, 7, 0, 0, 0, 12, 0, 7, 0, 12, 0]
    for seg in SEGMENTS:
        add_bass_pattern(bass, seg, bass_pattern, 0.25, 0.21, 0.46,
                         cutoff=620, attack=0.004, decay=0.16, sustain=0.55,
                         release=0.06, sub=0.40, drive=1.0)

    arps = bus()
    arp_base = [0, 1, 2, 3, 0, 1, 2, 3, 0, 2, 1, 3, 0, 2, 1, 3]
    for seg in SEGMENTS:
        add_arp_pattern(arps, seg, arp_base * 2, 0.125, 0.11, 0.27, 3200,
                        pan_amount=0.35, attack=0.003, decay=0.09, sustain=0.0,
                        release=0.12, detune=6.0)
    arps = pingpong(arps, 0.375, feedback=0.40, wet=0.36, taps=4)

    pads = sidechain(pads, 0.30)
    bass = sidechain(bass, 0.38)
    arps = sidechain(arps, 0.15)

    mix = drums * 0.65 + bass * 1.10 + pads * 1.35 + arps * 2.30 + fx * 2.00
    return master(mix, "retro_sun", {"drums": drums, "bass": bass, "pads": pads,
                                     "arps": arps, "fx": fx})


def track_aurora_forest():
    print("rendering aurora_forest ...")
    pads = bus()
    bass = bus()
    bells = bus()
    for seg in SEGMENTS:
        add_pad_chord(pads, seg["start"], seg["lush"], 4.0, 0.21, 0.75,
                      cutoff=900, attack=1.2, decay=1.0, sustain=0.86, release=1.8,
                      detune=9.0)
        add_pad_chord(pads, seg["start"], [m + 12 for m in seg["lush"]], 4.0, 0.085, 0.85,
                      cutoff=1500, attack=1.6, decay=1.0, sustain=0.80, release=2.2,
                      detune=10.0)
        add(bass, sub_note(seg["root"], 4.0, attack=0.8, decay=0.5, sustain=0.9,
                           release=1.5, cutoff=220.0), seg["start"], 0.35)
        for j, idx in enumerate([0, 2, 1, 3]):
            t = seg["start"] + j * 1.0
            sig = bell_note(seg["arp"][idx], decay=1.0, dur=3.0)
            add(bells, sig, t, 0.19, 0.25 if j % 2 else -0.25)
    bells = pingpong(bells, 1.0, feedback=0.45, wet=0.50, taps=5)

    # wind: periodic band-limited noise so the loop stays seamless
    wind = bus()
    tt = np.arange(N, dtype=np.float32) / SR
    env1 = (0.58 + 0.42 * np.sin(TWO_PI * (tt / DURATION) * 2.0 + 0.5)).astype(np.float32)
    env2 = (0.55 + 0.45 * np.sin(TWO_PI * (tt / DURATION) * 3.0 + 2.1)).astype(np.float32)
    low_l = periodic_noise(5101, 110, 850)
    low_r = periodic_noise(5202, 110, 850)
    high_l = periodic_noise(5303, 2200, 6000)
    high_r = periodic_noise(5404, 2200, 6000)
    wind += np.stack([low_l * env1, low_r * env2], axis=1) * 0.040
    wind += np.stack([high_l * env1, high_r * env2], axis=1) * 0.012

    mix = pads * 1.05 + bass * 0.55 + bells * 1.80 + wind * 1.40
    return master(mix, "aurora_forest", {"pads": pads, "bass": bass, "bells": bells,
                                         "wind": wind})


def track_warp():
    print("rendering warp ...")
    drums = drum_groove("warp")
    fx = bus()
    crash = make_crash()
    riser = make_riser(0.7)
    for t in (0.0, 8.0):
        add(fx, crash, t, 0.22)
    for t in (3.3, 7.3, 11.3, 15.3):
        add(fx, riser, t, 0.14 if t in (7.3, 15.3) else 0.10)

    pads = bus()
    for seg in SEGMENTS:
        add_pad_chord(pads, seg["start"], seg["chord"], 4.0, 0.185, 0.65,
                      cutoff=2100, attack=0.12, decay=0.4, sustain=0.78, release=0.7,
                      detune=11.0)
        add_pad_chord(pads, seg["start"], [m + 12 for m in seg["chord"]], 4.0, 0.08, 0.7,
                      cutoff=2800, attack=0.14, decay=0.4, sustain=0.72, release=0.6,
                      detune=12.0)

    bass = bus()
    bass_base = [0, 0, 12, 0, 0, 7, 0, 12]
    for seg in SEGMENTS:
        add_bass_pattern(bass, seg, bass_base * 4, 0.125, 0.10, 0.49,
                         cutoff=900, attack=0.003, decay=0.075, sustain=0.45,
                         release=0.04, sub=0.30, drive=1.1)

    arps = bus()
    arp_base = [0, 2, 1, 3, 2, 0, 3, 1, 0, 2, 1, 3, 2, 0, 3, 1]
    for seg in SEGMENTS:
        add_arp_pattern(arps, seg, arp_base * 2, 0.125, 0.09, 0.28, 3800,
                        pan_amount=0.35, attack=0.002, decay=0.07, sustain=0.0,
                        release=0.09, detune=5.0)
    arps = pingpong(arps, 0.25, feedback=0.32, wet=0.30, taps=4)

    pads = sidechain(pads, 0.42)
    bass = sidechain(bass, 0.52)
    arps = sidechain(arps, 0.28)

    mix = drums * 0.65 + bass * 1.15 + pads * 1.35 + arps * 2.70 + fx * 2.00
    return master(mix, "warp", {"drums": drums, "bass": bass, "pads": pads,
                               "arps": arps, "fx": fx})


def track_deep_sea():
    print("rendering deep_sea ...")
    segs = SEGMENTS_DM
    pads = bus()
    bass = bus()
    plucks = bus()
    bells = bus()
    for seg in segs:
        add_pad_chord(pads, seg["start"], seg["lush"], 4.0, 0.22, 0.75,
                      cutoff=850, attack=1.1, decay=1.0, sustain=0.86, release=1.8,
                      detune=10.0)
        add_pad_chord(pads, seg["start"], [m + 12 for m in seg["lush"]], 4.0, 0.08, 0.85,
                      cutoff=1400, attack=1.5, decay=1.0, sustain=0.80, release=2.1,
                      detune=11.0)
        add(bass, sub_note(seg["root"], 4.0, attack=0.8, decay=0.5, sustain=0.9,
                           release=1.5, cutoff=205.0), seg["start"], 0.34)
        add(bells, bell_note(seg["arp"][0], decay=1.2, dur=3.6), seg["start"], 0.13, -0.25)
        add(bells, bell_note(seg["arp"][2], decay=1.1, dur=3.2), seg["start"] + 2.0, 0.10, 0.25)
    bells = pingpong(bells, 1.0, feedback=0.50, wet=0.55, taps=5)

    arp_pat = [0, 2, 1, 3, 2, 1, 0, 2]
    for seg in segs:
        add_arp_pattern(plucks, seg, arp_pat, 0.5, 0.14, 0.28, 2200,
                        pan_amount=0.4, attack=0.006, decay=0.15, sustain=0.0,
                        release=0.18, detune=6.0)
    plucks = pingpong(plucks, 0.5, feedback=0.45, wet=0.42, taps=5)

    noise = bus()
    tt = np.arange(N, dtype=np.float32) / SR
    env1 = (0.55 + 0.45 * np.sin(TWO_PI * (tt / DURATION) * 2.0 + 0.7)).astype(np.float32)
    env2 = (0.52 + 0.48 * np.sin(TWO_PI * (tt / DURATION) * 3.0 + 2.4)).astype(np.float32)
    low_l = periodic_noise(6101, 80, 700)
    low_r = periodic_noise(6202, 80, 700)
    high_l = periodic_noise(6303, 1200, 3800)
    high_r = periodic_noise(6404, 1200, 3800)
    noise += np.stack([low_l * env1, low_r * env2], axis=1) * 0.036
    noise += np.stack([high_l * env1, high_r * env2], axis=1) * 0.010

    mix = pads * 1.0 + bass * 0.58 + plucks * 3.60 + bells * 3.20 + noise * 2.20
    return master(mix, "deep_sea", {"pads": pads, "bass": bass, "plucks": plucks,
                                    "bells": bells, "noise": noise})


def track_fireworks_2027():
    print("rendering fireworks_2027 ...")
    segs = SEGMENTS_C
    drums = drum_groove("warp")
    fx = bus()
    crash = make_crash()
    riser = make_riser(0.7)
    for t in (0.0, 4.0, 8.0, 12.0):
        add(fx, crash, t, 0.20)
    for t in (3.3, 7.3, 11.3, 15.3):
        add(fx, riser, t, 0.11)

    boom = make_firework_boom()
    whistle = make_firework_whistle()
    main_booms = [
        (0.20, 0.32, 0.00), (2.20, 0.28, 0.25), (4.10, 0.32, -0.25), (6.20, 0.28, 0.25),
        (8.20, 0.38, 0.00), (10.30, 0.28, -0.20), (12.20, 0.30, 0.25), (14.20, 0.35, 0.00),
    ]
    small_booms = [(1.40, 0.18, 0.15), (5.40, 0.18, -0.05),
                   (9.40, 0.18, -0.25), (13.40, 0.18, 0.30)]
    for when, gain, pan in main_booms + small_booms:
        add(fx, boom, when, gain, pan)
    for when, gain, pan in main_booms:
        add(fx, whistle, when - 0.55, gain * 0.38, pan)

    pads = bus()
    for seg in segs:
        add_pad_chord(pads, seg["start"], seg["chord"], 4.0, 0.18, 0.6,
                      cutoff=2000, attack=0.15, decay=0.5, sustain=0.8, release=0.8,
                      detune=8.0)
        add_pad_chord(pads, seg["start"], [m + 12 for m in seg["chord"]], 4.0, 0.075, 0.65,
                      cutoff=2800, attack=0.16, decay=0.5, sustain=0.75, release=0.7,
                      detune=9.0)

    bass = bus()
    bass_pat = [0, 0, 7, 0, 0, 12, 0, 7, 0, 0, 7, 0, 0, 12, 0, 7]
    for seg in segs:
        add_bass_pattern(bass, seg, bass_pat, 0.25, 0.21, 0.50,
                         cutoff=650, attack=0.004, decay=0.14, sustain=0.55,
                         release=0.05, sub=0.35, drive=1.0)

    arps = bus()
    arp_base = [0, 1, 2, 3, 2, 1, 0, 1, 2, 3, 2, 1, 0, 2, 1, 3]
    for seg in segs:
        add_arp_pattern(arps, seg, arp_base * 2, 0.125, 0.095, 0.27, 3600,
                        pan_amount=0.3, attack=0.003, decay=0.075, sustain=0.0,
                        release=0.09, detune=5.0)
    arps = pingpong(arps, 0.375, feedback=0.36, wet=0.32, taps=4)

    lead = bus()
    lead_notes = [
        (0.0, [76, 76, 79, 79, 84, 84, 79, 76]),      # C
        (4.0, [74, 74, 79, 79, 83, 83, 79, 74]),      # G
        (8.0, [76, 76, 81, 81, 84, 84, 81, 76]),      # Am
        (12.0, [77, 77, 81, 81, 84, 84, 81, 77]),     # F
    ]
    for start, notes in lead_notes:
        for j, midi in enumerate(notes):
            sig = lead_note(midi, 0.36, cutoff=3200, attack=0.02, decay=0.12,
                            sustain=0.68, release=0.15)
            add(lead, sig, start + j * 0.5, 0.20, 0.0)
    lead = pingpong(lead, 0.375, feedback=0.25, wet=0.20, taps=3)

    pads = sidechain(pads, 0.34)
    bass = sidechain(bass, 0.45)
    arps = sidechain(arps, 0.18)
    lead = sidechain(lead, 0.14)

    mix = (drums * 0.65 + bass * 1.10 + pads * 1.35 + arps * 2.10 + lead * 4.00
           + fx * 2.50)
    return master(mix, "fireworks_2027", {"drums": drums, "bass": bass, "pads": pads,
                                          "arps": arps, "lead": lead, "fx": fx})


TRACKS = {
    "neon_type": track_neon_type,
    "retro_sun": track_retro_sun,
    "aurora_forest": track_aurora_forest,
    "warp": track_warp,
    "deep_sea": track_deep_sea,
    "fireworks_2027": track_fireworks_2027,
}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--clip")
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()
    if args.all:
        for name in TRACKS:
            TRACKS[name]()
    elif args.clip:
        if args.clip not in TRACKS:
            ap.error(f"unknown track: {args.clip}")
        TRACKS[args.clip]()
    else:
        ap.error("choose --clip or --all")


if __name__ == "__main__":
    main()
