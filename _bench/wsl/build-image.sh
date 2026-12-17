#!/bin/bash
# Regenerate Dockerfile.fast and build litex-hub75 (LF-only, run from /mnt/e).
set -euo pipefail
cd /root/ledwall/firmware

GW=$(ip route show default | awk '{print $3}')
PROXY="http://$GW:33212"
RUST_VER="1.79.0"

OSS=oss-cad-suite-linux-x64-20240214.tgz
XPK=xpack-riscv-none-elf-gcc-13.2.0-2-linux-x64.tar.gz

python3 - "$OSS" "$XPK" "$RUST_VER" <<'PY'
import re, sys
oss, xpk, rust_ver = sys.argv[1], sys.argv[2], sys.argv[3]
src = open('Dockerfile').read()

src = src.replace(
    "FROM ubuntu:22.04\n",
    "FROM ubuntu:22.04\n\nARG http_proxy\nARG https_proxy\nENV http_proxy=${http_proxy} https_proxy=${https_proxy}\n",
    1)

src = src.replace(
    "RUN apt-get update && apt-get install -y",
    "RUN sed -i 's|http://archive.ubuntu.com/ubuntu|http://mirrors.ustc.edu.cn/ubuntu|g; "
    "s|http://security.ubuntu.com/ubuntu|http://mirrors.ustc.edu.cn/ubuntu|g' /etc/apt/sources.list "
    "&& apt-get update && apt-get install -y",
    1)

src = re.sub(
    r"# Install OSS CAD Suite.*?rm oss-cad-suite-linux-x64-20240214\.tgz\n",
    f"# Install OSS CAD Suite (host-downloaded)\nCOPY {oss} /tmp/\n"
    f"RUN cd /opt && tar -xzf /tmp/{oss} && rm -f /tmp/{oss}\n",
    src, flags=re.S)

src = re.sub(
    r"# Install RISC-V toolchain from xPack.*?rm xpack-riscv-none-elf-gcc-13\.2\.0-2-linux-x64\.tar\.gz\n",
    f"# Install RISC-V toolchain from xPack (host-downloaded)\nCOPY {xpk} /tmp/\n"
    f"RUN mkdir -p /opt/xpack-riscv && tar -xzf /tmp/{xpk} -C /opt/xpack-riscv "
    f"--strip-components=1 && rm -f /tmp/{xpk}\n",
    src, flags=re.S)

src = src.replace("pip3 install --no-cache-dir",
                  "pip3 install --no-cache-dir -i https://mirrors.ustc.edu.cn/pypi/simple")

src = src.replace(
    "# Install Rust for firmware\nRUN curl",
    "# Install Rust for firmware\n"
    "ENV RUSTUP_DIST_SERVER=https://mirrors.ustc.edu.cn/rust-static \\\n"
    "    RUSTUP_UPDATE_ROOT=https://mirrors.ustc.edu.cn/rust-static/rustup\n"
    "RUN mkdir -p /root/.cargo && printf '%s\\n' \\\n"
    "      '[source.crates-io]' \\\n"
    "      \"replace-with = 'ustc'\" \\\n"
    "      '[source.ustc]' \\\n"
    "      'registry = \"sparse+https://mirrors.ustc.edu.cn/crates.io-index/\"' \\\n"
    "      > /root/.cargo/config.toml\n"
    "RUN curl")

src += ("\n# Pinned older Rust for the firmware build: riscv-rt 0.13.0 does not\n"
        "# assemble under rustc >= 1.99 (see build.sh). 1.79 also understands\n"
        "# the repo's Cargo.lock v4.\n"
        "RUN . /root/.cargo/env && \\\n"
        f"    rustup toolchain install {rust_ver} --profile minimal && \\\n"
        f"    rustup target add --toolchain {rust_ver} riscv32i-unknown-none-elf\n")

src += "\nENV http_proxy= https_proxy=\n"
open('Dockerfile.fast', 'w').write(src)
print("Dockerfile.fast written; rust =", rust_ver)
PY

grep -n "rustup toolchain install" Dockerfile.fast
docker build -f Dockerfile.fast -t litex-hub75 \
    --build-arg http_proxy="$PROXY" --build-arg https_proxy="$PROXY" .
docker tag litex-hub75:latest litex-hub75:pinned
echo "tagged pinned"
