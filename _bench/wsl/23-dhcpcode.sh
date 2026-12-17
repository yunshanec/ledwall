#!/bin/bash
docker run --rm litex-hub75 bash -c '
grep -n "udp_dhcp_request\|DHCP_DISCOVER\|DHCP_REQUEST\|udp_dhcp" /litex/litex/litex/soc/software/bios/net.c | head -40
echo ====
sed -n "/int udp_dhcp_request/,/^}/p" /litex/litex/litex/soc/software/bios/net.c | head -80
'
