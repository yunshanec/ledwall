#!/bin/bash
# 通过 Windows 侧的 portproxy(33212 -> Clash 33210) 让 WSL 和 docker 走代理
set -u
GW=$(ip route show default | awk '{print $3}')
PROXY="http://$GW:33212"

echo "--- 测试代理: $PROXY ---"
curl -sS -m 15 -o /dev/null -w "github.com      %{http_code} %{time_total}s\n" -x "$PROXY" https://github.com || true
curl -sS -m 15 -o /dev/null -w "registry-1     %{http_code} %{time_total}s\n" -x "$PROXY" https://registry-1.docker.io/v2/ || true
curl -sS -m 15 -o /dev/null -w "objects.github %{http_code} %{time_total}s\n" -x "$PROXY" -L https://github.com/trabucayre/openFPGALoader/archive/refs/tags/v1.1.1.tar.gz || true

echo "--- 给 docker daemon 配代理 ---"
mkdir -p /etc/systemd/system/docker.service.d
cat > /etc/default/docker <<EOF
export http_proxy=$PROXY
export https_proxy=$PROXY
export no_proxy=localhost,127.0.0.1,::1
EOF
service docker restart >/dev/null 2>&1 || service docker start >/dev/null 2>&1
for i in $(seq 1 20); do docker info >/dev/null 2>&1 && break; sleep 1; done

echo "--- 再拉一次 ubuntu:22.04 ---"
timeout 300 docker pull --quiet ubuntu:22.04 2>&1 | tail -3
docker images --format '{{.Repository}}:{{.Tag}} {{.Size}}'
