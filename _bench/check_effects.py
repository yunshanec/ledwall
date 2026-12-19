#!/usr/bin/env python3
"""Smoke-test every effect x palette x resolution combination.

A regression check for the renderer: the old classic-bars code raised
"x1 must be greater than or equal to x0" at 175px because it tried to draw
256 bars into 175 columns. This test renders every supported combination
with synthetic audio data and exits non-zero on the first failure.

Run:  python _bench/check_effects.py
"""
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
                        renderer.render(bands, wave_w, settings, text="81",
                                        active=active, dt=1.0 / w.FPS)
                    total += 1
                except Exception as exc:  # pragma: no cover - failure path
                    failures.append((res["value"], effect["id"], palette["id"], repr(exc)))
    print(f"renders {total} ({len(w.EFFECTS)} effects x "
          f"{len(w.PALETTE_DEFS)} palettes x {len(w.RESOLUTIONS)} resolutions)")
    for res, effect, palette, error in failures[:20]:
        print(f"  {res} {effect} {palette}: {error}")
    if failures:
        print(f"FAIL: {len(failures)} combination(s)")
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
