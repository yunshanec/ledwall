#!/bin/bash
set -e
cd /root/ledwall/firmware
python3 - <<'PY'
p = 'sw_rust/barsign_disp/src/hub75.rs'
s = open(p).read()
old = """    #[cfg(not(feature = "spwm"))]
    pub fn underruns(&self) -> u32 {
        0
    }
"""
new = old + """
    // network.rs reports this unconditionally; the HUB75 (non-spwm) stage has
    // no such CSR, so answer 0 rather than fail to compile.
    #[cfg(not(feature = "spwm"))]
    pub fn underruns_raw(&self) -> u32 {
        0
    }
"""
assert old in s, "anchor not found"
assert 'fn underruns_raw' in s
s = s.replace(old, new, 1)
open(p, 'w').write(s)
print("patched hub75.rs")
PY
grep -n "underruns_raw" sw_rust/barsign_disp/src/hub75.rs | head
echo "--- rebuild firmware ---"
export https_proxy=http://172.30.112.1:33212
export http_proxy=http://172.30.112.1:33212
./build.sh --panel 128x64 --ip 192.168.31.200 --cable usb-blaster --no-compress firmware
