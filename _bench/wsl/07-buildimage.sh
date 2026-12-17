#!/bin/bash
# ????????????????????? Windows ????????? COPY ?????# ??? apt/pip/rustup/cargo ?????USTC ???????????litex-hub75??set -euo pipefail
cd /root/ledwall/firmware

DL=/mnt/e/Project/ledwall/_bench/wsl/dl
OSS=oss-cad-suite-linux-x64-20240214.tgz
XPK=xpack-riscv-none-elf-gcc-13.2.0-2-linux-x64.tar.gz

for f in "$DL/$OSS" "$DL/$XPK"; do
    [ -s "$f" ] || { echo "??? $f"; exit 1; }
done
cp -f "$DL/$OSS" "$DL/$XPK" .

python3 - "$OSS" "$XPK" <<'PY'
import sys, re
oss, xpk = sys.argv[1], sys.argv[2]
src = open('Dockerfile').read()

# 1) FROM ????????ARG/ENV??it clone ??????
src = src.replace(
    "FROM ubuntu:22.04\n",
    "FROM ubuntu:22.04\n\nARG http_proxy\nARG https_proxy\nENV http_proxy=${http_proxy} https_proxy=${https_proxy}\n",
    1)

# 2) apt ??USTC
src = src.replace(
    "RUN apt-get update && apt-get install -y",
    "RUN sed -i 's|http://archive.ubuntu.com/ubuntu|http://mirrors.ustc.edu.cn/ubuntu|g; "
    "s|http://security.ubuntu.com/ubuntu|http://mirrors.ustc.edu.cn/ubuntu|g' /etc/apt/sources.list "
    "&& apt-get update && apt-get install -y",
    1)

# 3) oss-cad-suite??OPY ?????src = re.sub(
    r"# Install OSS CAD Suite.*?rm oss-cad-suite-linux-x64-20240214\.tgz\n",
    f"# Install OSS CAD Suite (downloaded on the host via proxy)\n"
    f"COPY {oss} /tmp/\n"
    f"RUN cd /opt && tar -xzf /tmp/{oss} && rm -f /tmp/{oss}\n",
    src, flags=re.S)

# 4) xpack RISC-V??OPY ?????src = re.sub(
    r"# Install RISC-V toolchain from xPack.*?rm xpack-riscv-none-elf-gcc-13\.2\.0-2-linux-x64\.tar\.gz\n",
    f"# Install RISC-V toolchain from xPack (downloaded on the host via proxy)\n"
    f"COPY {xpk} /tmp/\n"
    f"RUN mkdir -p /opt/xpack-riscv && tar -xzf /tmp/{xpk} -C /opt/xpack-riscv "
    f"--strip-components=1 && rm -f /tmp/{xpk}\n",
    src, flags=re.S)

# 5) pip ??USTC
src = src.replace("pip3 install --no-cache-dir",
                  "pip3 install --no-cache-dir -i https://mirrors.ustc.edu.cn/pypi/simple")

# 6) rustup ??USTC??argo ??USTC sparse index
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

# 7) ???????????Rust??ustc>=1.99 ??LLVM ?????? riscv-rt 0.13.0 ??inline asm
src += ("\n# Pinned older Rust for the firmware: riscv-rt 0.13.0 fails to assemble\n"
        "# under rustc >= 1.99 (see build.sh comment).\n"
        "RUN . /root/.cargo/env && \\\n"
        "    rustup toolchain install 1.79.0 --profile minimal && \\\n"
        "    rustup target add --toolchain 1.79.0 riscv32i-unknown-none-elf\n")

# 8) ????????src += "\n# ?????????????????????\nENV http_proxy= https_proxy=\n"

open('Dockerfile.fast', 'w').write(src)
print("Dockerfile.fast written")
PY

grep -n "COPY \|RUSTUP_DIST_SERVER\|ustc.edu.cn" Dockerfile.fast | head -20
docker build -f Dockerfile.fast -t litex-hub75 \
    --build-arg http_proxy="http://$(ip route show default | awk '{print $3}'):33212" \
    --build-arg https_proxy="http://$(ip route show default | awk '{print $3}'):33212" \
    .

