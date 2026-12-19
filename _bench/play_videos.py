#!/usr/bin/env python3
"""Play an MP4 on the Colorlight LED wall at 256x64 with synchronized audio.

The video is decoded once into memory at 24 fps, then frames are pushed over
the bitmap UDP protocol (port 7000) while its audio track is looped through
Windows' waveaudio (`winsound`).  Frames are scheduled from a wall clock, so
audio and video stay in step even if a frame has to be dropped.

Run:
    python play_videos.py                       # plays videos/showreel_256x64.mp4
    python play_videos.py myclip.mp4 --mute
    python play_videos.py myclip.mp4 --duration 20
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np

BENCH = Path(__file__).resolve().parent
BIN = BENCH / "bin"
if BIN.is_dir():
    os.environ["PATH"] = str(BIN) + os.pathsep + os.environ.get("PATH", "")
FFMPEG = shutil.which("ffmpeg") or str(BIN / "ffmpeg.exe")

W, H = 256, 64
FPS = 24.0
HEADER_FMT = "<2sHBBHH"
MAX_PAYLOAD = 1462
BYTES_PER_CHUNK = (MAX_PAYLOAD // 3) * 3  # 1461
N_CHUNKS = (W * H * 3 + BYTES_PER_CHUNK - 1) // BYTES_PER_CHUNK
DEFAULT_VIDEO = BENCH / "videos" / "showreel_256x64.mp4"
AUDIO_DIR = BENCH / "out" / "video_audio"


def send_packet(sock, data, dest):
    """Send one UDP chunk.

    Windows can transiently raise WSAENOBUFS (10055), so that is retried.
    A send timeout means the board/network went away: give up after two short
    attempts and let the main loop pause until the board answers HTTP again.
    """
    timeouts_left = 2
    for _ in range(100):
        try:
            sock.sendto(data, dest)
            return True
        except TimeoutError:
            timeouts_left -= 1
            if timeouts_left <= 0:
                return False
            time.sleep(0.02)
        except OSError as e:
            if getattr(e, "winerror", None) == 10055:
                time.sleep(0.01)
                continue
            return False
    return False


def decode_frames(video, fps=FPS):
    cmd = [FFMPEG, "-v", "error", "-i", str(video),
           "-vf", f"fps={fps:g},scale={W}:{H}:flags=lanczos",
           "-an", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    print(f"decoding {video} ...", flush=True)
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode("utf-8", "replace")[-1000:])
    frame_size = W * H * 3
    n = len(p.stdout) // frame_size
    if n == 0:
        raise RuntimeError("ffmpeg produced no frames")
    frames = np.frombuffer(p.stdout, dtype=np.uint8)[:n * frame_size].reshape(n, H, W, 3)
    print(f"  {n} frames, {n / fps:.2f}s, {frames.nbytes / 1e6:.1f} MB")
    return frames


def extract_audio(video, wav_out):
    cmd = [FFMPEG, "-y", "-v", "error", "-i", str(video), "-vn",
           "-map", "0:a:0", "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", str(wav_out)]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0 or not wav_out.exists() or wav_out.stat().st_size < 1000:
        return None
    return wav_out


def make_temp_audio(video):
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    wav = AUDIO_DIR / f"_playback_{Path(video).stem}.wav"
    out = extract_audio(video, wav)
    if out is None:
        # ffmpeg may leave an empty file behind
        try:
            wav.unlink()
        except OSError:
            pass
    return out


def board_status(host, timeout=2.5):
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://{host}/api/status", timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        return {"error": repr(e)}


def enable_dma(host, timeout=2.5):
    """The gateware runs with pixel DMA OFF after a cold boot."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(f"http://{host}/api/dma/on", data=b"", method="POST")
        with opener.open(req, timeout=timeout) as r:
            return True, r.read().decode("utf-8", "replace")
    except Exception as e:
        return False, repr(e)


def _health_monitor(host, interval, stop_event, down_event):
    """Poll the board in a thread so HTTP checks never stall video pacing."""
    fails = 0
    while not stop_event.wait(interval):
        info = board_status(host, timeout=1.5)
        if "error" in info:
            fails += 1
            if fails >= 2:
                down_event.set()
        else:
            fails = 0
            down_event.clear()
            # A short board reboot can come back between two slow health
            # checks without ever setting down_event; keep DMA enabled anyway.
            if info.get("dma_enabled") == 0:
                enable_dma(host)


def local_port_open(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.2)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def start_audio(wav):
    if wav is None:
        return False
    try:
        import winsound
        winsound.PlaySound(str(wav), winsound.SND_FILENAME | winsound.SND_ASYNC
                           | winsound.SND_LOOP | winsound.SND_NODEFAULT)
        return True
    except Exception as e:
        print("audio start failed:", e, file=sys.stderr)
        return False


def stop_audio():
    try:
        import winsound
        winsound.PlaySound(None, winsound.SND_PURGE)
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("video", nargs="?", default=str(DEFAULT_VIDEO))
    ap.add_argument("--host", default="10.10.10.50")
    ap.add_argument("--port", type=int, default=7000)
    ap.add_argument("--fps", type=float, default=FPS)
    ap.add_argument("--chunk-delay", type=float, default=0.00055,
                    help="seconds between UDP chunks (default 0.00055; too close to "
                         "zero stalls the board's frame swap)")
    ap.add_argument("--health-interval", type=float, default=5.0,
                    help="seconds between board /api/status checks (0 disables); the "
                         "player pauses audio and waits when the card disappears")
    ap.add_argument("--mute", action="store_true")
    ap.add_argument("--audio", default=None,
                    help="loop this WAV instead of extracting the video's audio track")
    ap.add_argument("--duration", type=float, default=0.0,
                    help="stop after this many seconds (0 = loop forever)")
    ap.add_argument("--force", action="store_true",
                    help="stream even if the web console appears to be running")
    args = ap.parse_args()

    video = Path(args.video)
    if not video.exists():
        ap.error(f"video not found: {video}")

    # The web console also owns port 7000; refuse to double-stream by default.
    if not args.force and local_port_open(8123):
        print("wall_web.py is listening on :8123 and is probably streaming to the board.", file=sys.stderr)
        print("Stop it first, or pass --force to stream anyway.", file=sys.stderr)
        sys.exit(2)

    info = board_status(args.host)
    board_was_offline = "error" in info
    if board_was_offline:
        print(f"board status unavailable: {info['error']}", file=sys.stderr)
        print("waiting for the board to come back before streaming", file=sys.stderr)
    else:
        print(f"board {args.host}: fw {info.get('version')}  gateware {info.get('gateware')}  "
              f"display {info.get('display_width')}x{info.get('display_height')}  "
              f"grid {info.get('grid')}")
        if int(info.get("display_width", 0)) != W or int(info.get("display_height", 0)) != H:
            print(f"warning: board geometry is {info.get('display_width')}x{info.get('display_height')}, "
                  f"streaming {W}x{H}", file=sys.stderr)
        ok, body = enable_dma(args.host)
        if ok:
            print("board DMA:", body)
        else:
            print("warning: could not enable board DMA:", body, file=sys.stderr)

    frames = decode_frames(video, args.fps)
    wav = None
    if not args.mute:
        if args.audio:
            wav = Path(args.audio)
            if not wav.exists():
                ap.error(f"audio file not found: {wav}")
        else:
            wav = make_temp_audio(video)
        if wav is None:
            print("warning: no audio track found (playing silent)", file=sys.stderr)

    dest = (args.host, args.port)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 20)
    except OSError:
        pass

    sock.settimeout(1.0)
    nframes = len(frames)
    frame_id = int(time.time()) & 0xFFFF
    start = time.monotonic()
    next_index = 0
    sent = 0
    skipped = 0
    audio_started = False
    audio_start_t = None
    last_report = start
    last_elapsed = -1.0
    offline = board_was_offline
    fail_frames = 0
    last_probe = 0.0
    health_down = threading.Event()
    monitor_stop = threading.Event()
    if args.health_interval > 0:
        threading.Thread(target=_health_monitor,
                         args=(args.host, args.health_interval, monitor_stop, health_down),
                         daemon=True).start()

    print(f"streaming {video.name} -> {args.host}:{args.port} at {args.fps:g} fps "
          f"({nframes} frames, loop={args.duration <= 0})")
    try:
        while True:
            elapsed = time.monotonic() - start
            if args.duration and elapsed >= args.duration:
                break

            if offline:
                now = time.monotonic()
                if now - last_probe >= 2.0:
                    last_probe = now
                    info = board_status(args.host, timeout=1.5)
                    if "error" not in info:
                        # A card that rebooted comes up with DMA off again.
                        ok, body = enable_dma(args.host)
                        if not ok:
                            print("warning: DMA enable after reconnect failed:", body,
                                  file=sys.stderr)
                        offline = False
                        fail_frames = 0
                        health_down.clear()
                        start = time.monotonic()
                        next_index = 0
                        sent = 0
                        skipped = 0
                        audio_started = False
                        audio_start_t = None
                        last_report = start
                        print("board reachable again - restarting stream and audio from frame 0",
                              flush=True)
                time.sleep(0.1)
                continue

            # The HTTP monitor runs in its own thread so it never delays a
            # frame. When it reports the card gone, pause the soundtrack and
            # wait for it to come back.
            if health_down.is_set():
                offline = True
                fail_frames = 0
                last_probe = time.monotonic()
                stop_audio()
                audio_started = False
                print("board unreachable (HTTP monitor) - paused audio, waiting to reconnect",
                      flush=True)
                continue

            target = int(elapsed * args.fps)
            if target < next_index:
                wait = start + next_index / args.fps - time.monotonic()
                if wait > 0:
                    time.sleep(min(wait, 0.02))
                continue
            if target > next_index:
                skipped += target - next_index
                next_index = target
            if args.duration and next_index / args.fps >= args.duration:
                break

            data = frames[next_index % nframes].tobytes()
            ok = True
            for k in range(N_CHUNKS):
                chunk = data[k * BYTES_PER_CHUNK:(k + 1) * BYTES_PER_CHUNK]
                hdr = struct.pack(HEADER_FMT, b"BM", frame_id, k, N_CHUNKS, W, H)
                if not send_packet(sock, hdr + chunk, dest):
                    ok = False
                    break
                if k < N_CHUNKS - 1 and args.chunk_delay > 0:
                    time.sleep(args.chunk_delay)
            if not ok:
                # The board stopped acknowledging UDP. Audio is paused only
                # after a few bad frames, and the card is polled over HTTP
                # until it is back; then both streams restart from frame 0.
                fail_frames += 1
                frame_id = (frame_id + 1) & 0xFFFF
                next_index += 1
                if fail_frames >= 3:
                    offline = True
                    fail_frames = 0
                    health_fails = 0
                    last_probe = time.monotonic()
                    stop_audio()
                    audio_started = False
                    print("board unreachable - paused audio, waiting for it to come back",
                          flush=True)
                continue

            fail_frames = 0
            if not audio_started and wav is not None:
                audio_start_t = time.monotonic()
                if start_audio(wav):
                    print(f"audio started ({(audio_start_t - start) * 1000:.0f} ms after video start)")
                audio_started = True
            frame_id = (frame_id + 1) & 0xFFFF
            next_index += 1
            sent += 1

            now = time.monotonic()
            if now - last_report >= 5.0:
                el = now - start
                print(f"  t={el:6.1f}s  sent={sent}  rate={sent / max(el, 1e-9):5.1f} fps  "
                      f"skipped={skipped}", flush=True)
                last_report = now
                last_elapsed = el
    except KeyboardInterrupt:
        print("stopping ...")
    finally:
        monitor_stop.set()
        stop_audio()
        try:
            sock.close()
        except OSError:
            pass
    el = time.monotonic() - start
    print(f"done: {sent} frames in {el:.1f}s ({sent / max(el, 1e-9):.1f} fps, skipped {skipped})")


if __name__ == "__main__":
    main()
