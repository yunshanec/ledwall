#!/bin/bash
cd /root/ledwall/firmware || exit 1
O=./.ofl/bin/openFPGALoader
BIT=build/colorlight_5a_75e/gateware/colorlight_5a_75e.bit

echo "=== detect sweep ==="
for f in 6000000 3000000 1000000 500000 100000; do
  out=$($O --cable usb-blaster --freq $f --detect 2>&1)
  rc=$?
  if echo "$out" | grep -q "irlength"; then
    echo "freq $f: OK $(echo "$out" | grep -E 'idcode|model' | tr '\n' ' ')"
  else
    echo "freq $f: $out"
  fi
done

echo "=== load attempts ==="
for attempt in 1 2 3 4 5 6 7 8; do
  for f in 6000000 1000000 100000; do
    out=$($O --cable usb-blaster --freq $f "$BIT" 2>&1)
    rc=$?
    tail=$(echo "$out" | tail -2 | tr '\n' ' ')
    echo "attempt $attempt freq $f rc=$rc : $tail"
    if [ $rc -eq 0 ] && ! echo "$out" | grep -qiE "empty|no device|error|fail"; then
      echo "LOADED OK at freq $f"
      exit 0
    fi
  done
  sleep 2
done
echo "LOAD FAILED"
exit 1
