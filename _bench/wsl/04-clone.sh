#!/bin/bash
# 在 WSL 里重新 clone 仓库（避免 Windows 检出的 CRLF 破坏 build.sh 的 shebang）
set -eu
export http_proxy=http://172.30.112.1:33212
export https_proxy=http://172.30.112.1:33212
git config --global core.autocrlf false

rm -rf /root/ledwall
git clone --quiet https://github.com/siegeld/ledwall /root/ledwall
cd /root/ledwall
git checkout --quiet 8d023b4399774a611676c2ce608df495a8cf82fb
echo "HEAD: $(git log -1 --format='%h %s')"

mkdir -p /root/ledwall/_bench
cp -a /mnt/e/Project/ledwall/_bench/. /root/ledwall/_bench/
find /root/ledwall/_bench -type f -name '*.sh' -print0 | xargs -0 sed -i 's/\r$//'

echo "--- build.sh 头部 ---"
head -3 /root/ledwall/firmware/build.sh
file /root/ledwall/firmware/build.sh
du -sh /root/ledwall
