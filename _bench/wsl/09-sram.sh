#!/bin/bash
# JTAG detect + SRAM 加载（掉电即失），用于第一次点亮前的验证
set -uo pipefail
cd /root/ledwall/firmware
OFL=./.ofl/bin/openFPGALoader
CABLE="${CABLE:-usb-blaster}"
BIT=$(ls -t build/colorlight_5a_75e/gateware/*.bit 2>/dev/null | head -1)

[ -x "$OFL" ] || { echo "缺 $OFL —— 先跑 _bench/build-ofl.sh"; exit 1; }
[ -n "${BIT:-}" ] || { echo "缺 bitstream —— 先跑 06-build.sh"; exit 1; }
echo "bitstream: $BIT"

echo "=== detect ==="
"$OFL" --cable "$CABLE" --detect 2>&1 || { echo "detect 失败：检查接线/供电/tcK.."; exit 2; }

echo "=== load to SRAM ==="
for i in 1 2 3 4 5; do
    if "$OFL" --cable "$CABLE" "$BIT" 2>&1; then
        echo "SRAM 加载成功（第 $i 次）"
        exit 0
    fi
    echo "第 $i 次失败，重试..."
    "$OFL" --cable "$CABLE" --detect >/dev/null 2>&1
    sleep 2
done
echo "SRAM 加载失败"
exit 3
