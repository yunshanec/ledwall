#!/bin/bash
cd /root/ledwall/firmware || exit 1
O=./.ofl/bin/openFPGALoader
BIT=build/colorlight_5a_75e/gateware/colorlight_5a_75e.bit

for attempt in 1 2 3 4 5 6; do
  for f in 6000000 1000000 100000; do
    echo "--- attempt $attempt freq $f ---"
    if $O --cable usb-blaster --freq $f --detect 2>&1 | grep -q "irlength"; then
      echo "detect OK"
      if $O --cable usb-blaster --freq $f "$BIT" 2>&1 | tail -4; then
        echo "LOADED OK (freq $f)"
        exit 0
      fi
    else
      echo "detect empty"
    fi
  done
  sleep 2
done
echo "FAILED after attempts"
exit 1
