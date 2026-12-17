#!/bin/bash
# Repack the existing .config as a compressed bitstream, and try loading it.
set -e
cd /root/ledwall/firmware
D=build/colorlight_5a_75e/gateware
ls -l $D/*.config $D/*.bit
docker run --rm -v /root/ledwall:/project litex-hub75 bash -c \
  "cd /project/firmware/$D && ecppack --compress colorlight_5a_75e.config colorlight_5a_75e_compressed.bit && ls -l colorlight_5a_75e_compressed.bit"
ls -l $D/colorlight_5a_75e_compressed.bit
cp $D/colorlight_5a_75e_compressed.bit /mnt/e/Project/ledwall/_bench/out/
