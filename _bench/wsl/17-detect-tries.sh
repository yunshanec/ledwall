#!/bin/bash
cd /root/ledwall/firmware || exit 1
O=./.ofl/bin/openFPGALoader
echo "== default =="
$O --cable usb-blaster --detect 2>&1 | tail -3
for f in 100000 500000 1000000 3000000 6000000; do
  echo "== freq $f =="
  $O --cable usb-blaster --freq $f --detect 2>&1 | tail -2
done
echo "== verbose =="
$O -v --cable usb-blaster --detect 2>&1 | head -30
