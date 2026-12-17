#!/bin/bash
docker run --rm litex-hub75 bash -c '
f=$(grep -rln "tftp_get" /litex/litex/litex/soc/software/libliteeth/ | head -1)
echo "file: $f"
sed -n "/tftp_get/,/^}/p" "$f" | head -120
'
