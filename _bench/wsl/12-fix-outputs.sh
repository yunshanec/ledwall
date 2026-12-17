#!/bin/bash
set -e
cd /root/ledwall/firmware
python3 - <<'PY'
import re
p = 'sw_rust/barsign_disp/src/hub75.rs'
s = open(p).read()
s2 = re.sub(r'pub const OUTPUTS: u8 = \d+;', 'pub const OUTPUTS: u8 = 6;', s)
open(p, 'w').write(s2)
print([l for l in s2.splitlines() if 'pub const OUTPUTS' in l])
PY
grep -n "CHAIN_LENGTH" sw_rust/barsign_disp/src/hub75.rs | head -3
