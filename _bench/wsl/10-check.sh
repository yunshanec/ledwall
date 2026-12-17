#!/bin/bash
cd /root/ledwall/firmware || exit 1
echo "== files =="
ls -l oss-cad-suite-linux-x64-20240214.tgz xpack-riscv-none-elf-gcc-13.2.0-2-linux-x64.tar.gz
echo "== gzip integrity (this takes ~20s each) =="
if gzip -t oss-cad-suite-linux-x64-20240214.tgz; then echo "oss: OK"; else echo "oss: BAD"; fi
if gzip -t xpack-riscv-none-elf-gcc-13.2.0-2-linux-x64.tar.gz; then echo "xpack: OK"; else echo "xpack: BAD"; fi
echo "== tar listing sanity =="
tar -tzf oss-cad-suite-linux-x64-20240214.tgz | head -3
tar -tzf xpack-riscv-none-elf-gcc-13.2.0-2-linux-x64.tar.gz | head -3
