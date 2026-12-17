#!/bin/bash
docker run --rm litex-hub75 bash -c '
grep -rln "udp_dhcp_request" /litex/litex/litex/soc/software/ | head
echo ====
f=$(grep -rln "int udp_dhcp_request" /litex/litex/litex/soc/software/ | head -1)
echo "file: $f"
sed -n "/int udp_dhcp_request/,/^}/p" "$f" | head -120
'
