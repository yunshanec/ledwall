import socket, struct, time

MAGIC = b"\x63\x82\x53\x63"

def build_discover(xid=0x12345678, mac=b"\x02\x00\x00\x00\x00\x01"):
    pkt = struct.pack("!BBBB", 1, 1, 6, 0)
    pkt += struct.pack("!I", xid) + struct.pack("!HH", 0, 0x8000)
    pkt += struct.pack("!IIII", 0, 0, 0, 0)
    pkt += mac + b"\x00" * 10 + b"\x00" * 64 + b"\x00" * 128
    pkt += MAGIC + bytes([53, 1, 1, 55, 3, 1, 3, 6, 255])
    return pkt

s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
s.bind(("0.0.0.0", 68))
s.settimeout(5)
s.sendto(build_discover(), ("255.255.255.255", 67))
try:
    data, addr = s.recvfrom(2048)
    print("reply from", addr, "len", len(data))
    yiaddr = socket.inet_ntoa(data[16:20])
    siaddr = socket.inet_ntoa(data[20:24])
    print("yiaddr", yiaddr, "siaddr", siaddr)
    # 解析 options
    i = 240
    while i < len(data):
        code = data[i]
        if code == 255: break
        if code == 0: i += 1; continue
        ln = data[i+1]
        val = data[i+2:i+2+ln]
        print(f"  option {code} = {val!r}")
        i += 2 + ln
except socket.timeout:
    print("no reply (server not running or blocked)")
