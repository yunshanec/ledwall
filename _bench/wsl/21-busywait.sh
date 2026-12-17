#!/bin/bash
docker run --rm litex-hub75 bash -c '
grep -rn "void busy_wait\|busy_wait([[][a-z0-9_]*[]])" /litex/litex/litex/soc/software/libbase/ /litex/litex/litex/soc/software/common/ 2>/dev/null | head -10
grep -rn "busy_wait" /litex/litex/litex/soc/software/libbase/system.c 2>/dev/null | head
sed -n "/void busy_wait/,/^}/p" /litex/litex/litex/soc/software/libbase/system.c 2>/dev/null | head -20
'
