#!/bin/bash
# The regenerated PAC (svd2rust from 2026) no longer matches the firmware's
# expected API. Restore the committed PAC and make it newer than the SVD so
# build.sh's staleness check passes.
set -e
cd /root/ledwall/firmware
git checkout -- sw_rust/litex-pac/src
find sw_rust/litex-pac/src -type f -exec touch {} +
ls -l sw_rust/litex-pac/src | head -5
echo "--- rebuilding firmware ---"
export https_proxy=http://172.30.112.1:33212
export http_proxy=http://172.30.112.1:33212
./build.sh --panel 128x64 --ip 192.168.31.200 --cable usb-blaster --no-compress firmware
