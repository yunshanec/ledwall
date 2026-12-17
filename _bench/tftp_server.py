#!/usr/bin/env python3
"""Minimal TFTP server (RFC 1350 + RFC 2348 blksize) for the Colorlight card.

Why this and not build.sh's tftpd.py: that one runs inside WSL, whose NAT
network the card on the physical LAN cannot reach. This runs on Windows.

The LiteX BIOS TFTP client sends an option request `blksize=1024` and expects
an OACK; a plain 512-byte server makes it treat the first 512-byte DATA block
as the last one (it compares length against BLOCK_SIZE=1024), so it ACKs block
1 and drops the rest. That is the "block 2 timeout" in the log.

Usage:
    python tftp_server.py <root> [--port 6969] [--host 0.0.0.0]
"""
import argparse
import os
import socket
import struct
import sys
import time

OP_RRQ, OP_DATA, OP_ACK, OP_ERROR, OP_OACK = 1, 3, 4, 5, 6
TIMEOUT = 6.0
RETRIES = 10


def log(msg):
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


def parse_rrq(data):
    """Return (filename, options_dict)."""
    parts = data[2:].split(b"\x00")
    if len(parts) < 2:
        return None, {}
    name = parts[0].decode(errors="replace")
    opts = {}
    i = 2
    while i + 1 < len(parts) and parts[i]:
        key = parts[i].decode(errors="replace").lower()
        val = parts[i + 1].decode(errors="replace")
        opts[key] = val
        i += 2
    return name, opts


def send_block(sock, addr, block, payload, blksize):
    pkt = struct.pack("!HH", OP_DATA, block) + payload
    for attempt in range(RETRIES):
        sock.sendto(pkt, addr)
        deadline = time.time() + TIMEOUT
        while time.time() < deadline:
            try:
                data, peer = sock.recvfrom(2048)
            except socket.timeout:
                break
            if peer != addr:
                continue
            op, = struct.unpack("!H", data[:2])
            if op == OP_ACK and struct.unpack("!H", data[2:4])[0] == block:
                return True
            if op == OP_ERROR:
                log(f"  client error: {data[4:]}")
                return False
            # duplicate/other ACK: keep waiting
        log(f"  block {block} timeout, retry {attempt + 1}")
    return False


def serve_file(sock, addr, path, blksize):
    size = os.path.getsize(path)
    log(f"  sending {os.path.basename(path)} ({size} bytes, blksize {blksize}) to {addr[0]}:{addr[1]}")
    with open(path, "rb") as f:
        block = 1
        while True:
            chunk = f.read(blksize)
            if not send_block(sock, addr, block, chunk, blksize):
                log("  giving up")
                return
            if len(chunk) < blksize:
                log("  done")
                return
            block = (block + 1) & 0xFFFF


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("root")
    ap.add_argument("--port", type=int, default=6969)
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((args.host, args.port))
    log(f"TFTP root={root} listening on {args.host}:{args.port}")
    for name in sorted(os.listdir(root)):
        log(f"  available: {name}")

    while True:
        data, addr = sock.recvfrom(4096)
        if len(data) < 4:
            continue
        op, = struct.unpack("!H", data[:2])
        if op != OP_RRQ:
            continue
        name, opts = parse_rrq(data)
        if name is None:
            continue
        log(f"RRQ '{name}' from {addr[0]}:{addr[1]} opts={opts}")
        path = os.path.join(root, os.path.basename(name))
        if not os.path.isfile(path):
            log(f"  not found: {name}")
            sock.sendto(struct.pack("!HH", OP_ERROR, 1) + b"File not found\x00", addr)
            continue

        blksize = 512
        if "blksize" in opts:
            try:
                want = int(opts["blksize"])
            except ValueError:
                want = 0
            if 8 <= want <= 1468:
                blksize = want
                oack = struct.pack("!H", OP_OACK) + b"blksize\x00" + str(blksize).encode() + b"\x00"
                sock.sendto(oack, addr)
                # wait for ACK(0)
                sock.settimeout(TIMEOUT)
                ok = False
                for _ in range(RETRIES):
                    try:
                        ack, peer = sock.recvfrom(2048)
                    except socket.timeout:
                        sock.sendto(oack, addr)
                        continue
                    if peer == addr and ack[:4] == struct.pack("!HH", OP_ACK, 0):
                        ok = True
                        break
                if not ok:
                    log("  no ACK for OACK, skipping")
                    continue
        try:
            sock.settimeout(TIMEOUT)
            serve_file(sock, addr, path, blksize)
        except Exception as exc:  # noqa: BLE001
            log(f"  error: {exc}")
        finally:
            sock.settimeout(None)


if __name__ == "__main__":
    sys.exit(main())
