#!/bin/bash
docker run --rm litex-hub75 bash -c '
sed -n "1,140p" /litex/litex/litex/soc/software/libliteeth/tftp.c
'
