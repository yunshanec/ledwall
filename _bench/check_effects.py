#!/usr/bin/env python3
"""Smoke-test effects, palettes, clock styles and resolutions.

A regression check for the renderer: the old classic-bars code raised
"x1 must be greater than or equal to x0" at 175px because it tried to draw
256 bars into 175 columns. This test renders every supported combination
with synthetic audio data and exits non-zero on the first failure.

Run:  python _bench/check_effects.py
"""
from datetime import datetime
import sys

import numpy as np

import wall_web as w


def test_bands(n=w.N_BANDS):
    x = np.linspace(0.0, 1.0, n)
    return np.clip(
        0.75 * np.exp(-((x - 0.18) / 0.08) ** 2)
        + 0.55 * np.exp(-((x - 0.45) / 0.15) ** 2)
        + 0.35 * np.exp(-((x - 0.80) / 0.20) ** 2),
        0.0, 1.0,
    ).astype(np.float32)


def main():
    bands = test_bands()
    wave = (0.5 * np.sin(np.linspace(0, 6 * np.pi, w.ANALYSIS_WIDTH))).astype(np.float32)
    failures = []
    total = 0
    for res in w.RESOLUTIONS:
        width, height = w.resolution_size(res["value"])
        wave_w = w.resample_wave(wave, width)
        for effect in w.EFFECTS:
            for palette in w.PALETTE_DEFS:
                settings = dict(w.DEFAULT_SETTINGS)
                settings.update(effect=effect["id"], palette=palette["id"],
                                resolution=res["value"], bands=256)
                renderer = w.WallRenderer(width, height)
                try:
                    for active in (True, True, False):
                        renderer.render(bands, wave_w, settings, text="78.8",
                                        active=active, dt=1.0 / w.FPS)
                    total += 1
                except Exception as exc:  # pragma: no cover - failure path
                    failures.append((res["value"], effect["id"], palette["id"], repr(exc)))
    # Clock renderer: every style, both modes, both formats, every overlay
    # corner, at every resolution. This matrix deliberately uses the real
    # render path so shadow/glow geometry is included.
    clock_total = 0
    for res in w.RESOLUTIONS:
        width, height = w.resolution_size(res["value"])
        for style in w.CLOCK_STYLES:
            for mode in ("overlay", "fullscreen"):
                positions = ([p["value"] for p in w.CLOCK_POSITIONS]
                             if mode == "overlay" else ["tr"])
                for seconds in (True, False):
                    for pos in positions:
                        settings = dict(w.DEFAULT_SETTINGS)
                        settings.update(effect="curve", palette="rainbow",
                                        resolution=res["value"], clock_mode=mode,
                                        clock_style=style["id"], clock_seconds=seconds,
                                        clock_pos=pos)
                        renderer = w.WallRenderer(width, height)
                        try:
                            renderer.render(bands, wave_w, settings, text="78.8",
                                            active=False, dt=1.0 / w.FPS)
                            clock_total += 1
                        except Exception as exc:  # pragma: no cover - failure path
                            failures.append((res["value"], "clock-" + style["id"],
                                             f"{mode}/{seconds}/{pos}", repr(exc)))
    # A midnight rollover and a cache miss are the two state transitions that
    # can break a time-formatted clock.
    for seconds in (True, False):
        for mode in ("overlay", "fullscreen"):
            renderer = w.WallRenderer(175, 86)
            for stamp in (datetime(2026, 12, 19, 23, 59, 59),
                          datetime(2026, 12, 20, 0, 0, 0)):
                try:
                    renderer._clock_image(mode, "ice", seconds, stamp)
                except Exception as exc:  # pragma: no cover
                    failures.append(("clock-rollover", mode, str(stamp), repr(exc)))

    print(f"renders {total} ({len(w.EFFECTS)} effects x "
          f"{len(w.PALETTE_DEFS)} palettes x {len(w.RESOLUTIONS)} resolutions) "
          f"plus {clock_total} clock combinations")
    for res, effect, palette, error in failures[:20]:
        print(f"  {res} {effect} {palette}: {error}")
    if failures:
        print(f"FAIL: {len(failures)} combination(s)")
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
