#!/usr/bin/env python3
"""Minimal DHCP server for a direct PC <-> Colorlight card link.

为什么需要：直连时没有路由器做 DHCP，而板子的 BIOS 需要 (a) 一个地址，
(b) 一个 TFTP 服务器地址（option 66）。gateware 里烤死的是 192.168.31.231，
直连时那个地址不在这个网段上，所以这里用 option 66 告诉它真正的服务器。

用法：
    python dhcp_server.py --server 10.10.10.1 --offer 10.10.10.50

PC 的以太网口需要设成 10.10.10.1/24（脚本不负责改网卡）。
"""
import argparse
import socket
import struct
import time

MAGIC = b"\x63\x82\x53\x63"
OPT_MSG, OPT_SRV, OPT_LEASE, OPT_MASK, OPT_ROUTER, OPT_DNS, OPT_TFTP = 53, 54, 51, 1, 3, 6, 66
OPT_END = 255


def log(msg):
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


def parse_options(data):
    opts = {}
    i = 0
    while i < len(data):
        code = data[i]
        if code == OPT_END:
            break
        if code == 0:
            i += 1
            continue
        if i + 1 >= len(data):
            break
        ln = data[i + 1]
        opts[code] = data[i + 2:i + 2 + ln]
        i += 2 + ln
    return opts


def build_reply(req, msg_type, offer_ip, server_ip, lease=3600):
    xid = req[4:8]
    flags = req[10:12]
    chaddr = req[28:44]
    pkt = struct.pack("!BBBB", 2, 1, 6, 0)          # BOOTREPLY, ethernet, 6, 0 hops
    pkt += xid
    pkt += struct.pack("!HH", 0, struct.unpack("!H", flags)[0])
    pkt += struct.pack("!IIII", 0, int.from_bytes(offer_ip, "big"),
                       int.from_bytes(server_ip, "big"), 0)
    pkt += chaddr + b"\x00" * (16 - len(chaddr))
    pkt += b"\x00" * 64 + b"\x00" * 128
    pkt += MAGIC
    pkt += bytes([OPT_MSG, 1, msg_type])
    pkt += bytes([OPT_SRV, 4]) + server_ip
    pkt += bytes([OPT_LEASE, 4]) + struct.pack("!I", lease)
    pkt += bytes([OPT_MASK, 4]) + bytes([255, 255, 255, 0])
    pkt += bytes([OPT_ROUTER, 4]) + server_ip
    pkt += bytes([OPT_DNS, 4]) + server_ip
    tftp = socket.inet_ntoa(server_ip).encode()
    pkt += bytes([OPT_TFTP, len(tftp)]) + tftp
    pkt += bytes([OPT_END])
    return pkt


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="10.10.10.1")
    ap.add_argument("--offer", default="10.10.10.50")
    ap.add_argument("--port", type=int, default=67)
    args = ap.parse_args()

    server_ip = socket.inet_aton(args.server)
    offer_ip = socket.inet_aton(args.offer)

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.bind(("0.0.0.0", args.port))
    log(f"DHCP listening on 0.0.0.0:{args.port}  server={args.server}  offer={args.offer}")

    while True:
        data, addr = s.recvfrom(2048)
        if len(data) < 240 or data[236:240] != MAGIC:
            continue
        opts = parse_options(data[240:])
        mtype = opts.get(OPT_MSG, b"\x00")[0]
        mac = ":".join(f"{b:02x}" for b in data[28:34])
        if mtype == 1:      # DISCOVER
            log(f"DISCOVER from {mac} ({addr[0]}) -> OFFER {args.offer}")
            s.sendto(build_reply(data, 2, offer_ip, server_ip), ("255.255.255.255", 68))
        elif mtype == 3:    # REQUEST
            log(f"REQUEST  from {mac} ({addr[0]}) -> ACK {args.offer}")
            s.sendto(build_reply(data, 5, offer_ip, server_ip), ("255.255.255.255", 68))
        elif mtype == 7:
            log(f"RELEASE  from {mac}")


if __name__ == "__main__":
    main()
