#!/bin/bash
# 构建 128x64 的 bitstream + 固件，并把产物拷到 Windows 侧
set -eu
cd /root/ledwall/firmware
GW=$(ip route show default | awk '{print $3}')
export http_proxy="http://$GW:33212"
export https_proxy="http://$GW:33212"

# 卡上 BIOS 在自己 DHCP 拿不到 option 66 时，会回落到编译进 gateware 的 TFTP 地址。
# 这台机器的局域网地址是 192.168.31.231（Wi-Fi），TFTP 服务器就跑在 Windows 上。
sed -i 's|^TFTP_SERVER=.*|TFTP_SERVER="192.168.31.231"|' build.sh
grep -n '^TFTP_SERVER=' build.sh
grep -n '^IP_ADDRESS=' build.sh

# build.sh 用 -e CARGO_HOME=/project/.cargo-cache 跑固件构建，会把镜像里
# /root/.cargo/config.toml 的 USTC 镜像设置盖掉，所以这里补一份。
mkdir -p .cargo-cache
cat > .cargo-cache/config.toml <<'EOF'
[source.crates-io]
replace-with = 'ustc'

[source.ustc]
registry = "sparse+https://mirrors.ustc.edu.cn/crates.io-index/"
EOF

./build.sh --panel 128x64 --ip 192.168.31.200 --cable usb-blaster --no-compress \
    bitstream firmware

OUT=/mnt/e/Project/ledwall/_bench/out
mkdir -p "$OUT"
cp -v .tftp/boot.bin "$OUT"/
find build -name '*.bit' -newer build.sh -exec cp -v {} "$OUT"/ \; 2>/dev/null || true
find build -name '*.bit' -exec cp -v {} "$OUT"/ \; 2>/dev/null || true
echo "--- artifacts ---"
ls -l "$OUT"
