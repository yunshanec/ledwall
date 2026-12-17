#!/usr/bin/env bash
# 构建 build.sh 期望的 .ofl/bin/openFPGALoader。
#
# 为什么需要这个脚本：仓库的 .gitignore 排除了 .ofl/，但 build.sh 把烧录工具
# 写死成 ${SCRIPT_DIR}/.ofl/bin/openFPGALoader（且刻意不从 PATH 取）。所以一个
# 全新的 clone 在第一次 sram/flash 时会报 "openFPGALoader not found in the tree"。
# 这里按仓库自己的记录重建：v1.1.1 + patches/openfpgaloader-727-uninit-xfer-rx.patch。
#
# 用法（在 Linux / WSL Ubuntu 里）：
#     bash _bench/build-ofl.sh
#
# 依赖：
#     sudo apt install -y build-essential cmake pkg-config \
#         libftdi1-dev libusb-1.0-0-dev libudev-dev git patch

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FW="$REPO/firmware"
SRC="${TMPDIR:-/tmp}/openFPGALoader-v1.1.1"
PATCH="$FW/patches/openfpgaloader-727-uninit-xfer-rx.patch"

for t in cmake git patch; do
    command -v "$t" >/dev/null || { echo "缺少 $t，先装依赖（见脚本头部注释）"; exit 1; }
done

echo "==> 拉取 openFPGALoader v1.1.1"
rm -rf "$SRC"
git clone --depth 1 --branch v1.1.1 https://github.com/trabucayre/openFPGALoader "$SRC"

echo "==> 打上 #727 补丁（未初始化的 xfer_rx 会让 IDCODE 读成垃圾）"
patch -d "$SRC" -p1 < "$PATCH"

echo "==> 编译并安装到 firmware/.ofl"
cmake -S "$SRC" -B "$SRC/build" \
      -DCMAKE_BUILD_TYPE=Release \
      -DCMAKE_INSTALL_PREFIX="$FW/.ofl"
cmake --build "$SRC/build" -j"$(nproc)"
cmake --install "$SRC/build"

echo
echo "==> 完成：$FW/.ofl/bin/openFPGALoader"
"$FW/.ofl/bin/openFPGALoader" --Version 2>/dev/null \
  || "$FW/.ofl/bin/openFPGALoader" --help | head -3

# 顺带说明 recover 目标还需要 ecpprog（它不在仓库里）：
#   ./build.sh recover 会同时要 .ofl/ 和 .ecpprog/
#   oss-cad-suite 自带一个，可以直接拷过来：
#     mkdir -p "$FW/.ecpprog/bin" && cp /opt/oss-cad-suite/bin/ecpprog "$FW/.ecpprog/bin/"
