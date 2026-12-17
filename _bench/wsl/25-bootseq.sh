#!/bin/bash
docker run --rm litex-hub75 bash -c '
sed -n "/void boot_sequence/,/^}/p" /litex/litex/litex/soc/software/bios/boot.c
echo ====
grep -n "netboot()" /litex/litex/litex/soc/software/bios/boot.c | head
'
