#!/bin/bash
docker run --rm litex-hub75 bash -c '
grep -rn "boot_sequence" /litex/litex/litex/soc/software/bios/ | head
echo =====
f=$(grep -rln "void boot_sequence" /litex/litex/litex/soc/software/bios/ | head -1)
echo "file: $f"
sed -n "/void boot_sequence/,/^}/p" "$f" | head -60
'
