#!/bin/bash
docker run --rm litex-hub75 bash -c '
grep -n "netboot\|flashboot\|serialboot\|boot_sequence" /litex/litex/litex/soc/software/bios/boot.c | head -40
echo =====
sed -n "/boot_sequence/,/^}/p" /litex/litex/litex/soc/software/bios/boot.c | head -60
'
