#!/bin/bash
docker run --rm litex-hub75 bash -c '
echo "=== boot.c netboot / tftp ==="
grep -n "TFTP_SERVER_PORT\|tftp_get\|netboot\|udp_dhcp" /litex/litex/litex/soc/software/bios/boot.c | head -60
echo
echo "=== tftp port usage ==="
grep -rn "TFTP_SERVER_PORT" /litex/litex/litex/soc/software/ | head -20
'
