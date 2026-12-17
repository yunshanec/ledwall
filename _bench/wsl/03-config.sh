#!/bin/bash
# 准备构建目录 + 让容器里的 cargo/apt 也能走代理
set -eu
GW=$(ip route show default | awk '{print $3}')
mkdir -p /root/.docker
cat > /root/.docker/config.json <<EOF
{
  "proxies": {
    "default": {
      "httpProxy": "http://$GW:33212",
      "httpsProxy": "http://$GW:33212",
      "noProxy": "localhost,127.0.0.1,::1,172.30.0.0/16"
    }
  }
}
EOF
echo "--- .docker/config.json ---"; cat /root/.docker/config.json

echo "--- 拷仓库到 ext4 ---"
mkdir -p /root/ledwall
cp -a /mnt/e/Project/ledwall/. /root/ledwall/
du -sh /root/ledwall
ls /root/ledwall
