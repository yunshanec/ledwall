#!/bin/bash
# 在 WSL 里检查网络、Docker daemon，并测试拉镜像
set -u
GW=$(ip route show default | awk '{print $3}')
echo "gateway=$GW"
echo "dns=$(grep -m1 nameserver /etc/resolv.conf | awk '{print $2}')"

echo "--- 代理端口可达性（Windows 宿主）---"
for p in 33210 33211; do
  if timeout 3 bash -c "echo > /dev/tcp/$GW/$p" 2>/dev/null; then
    echo "  $GW:$p OPEN"
  else
    echo "  $GW:$p closed"
  fi
done

echo "--- 启动 docker daemon ---"
service docker start >/dev/null 2>&1 || true
for i in $(seq 1 15); do
  docker info >/dev/null 2>&1 && break
  sleep 1
done
docker info --format 'server={{.ServerVersion}} driver={{.Driver}} cgroup={{.CgroupVersion}}' 2>&1 || {
  echo "docker daemon 起不来，最近日志："
  tail -30 /var/log/docker.log 2>/dev/null || journalctl -u docker -n 30 2>/dev/null
  exit 1
}

echo "--- 测试拉镜像（Docker Hub 直连）---"
timeout 120 docker pull --quiet ubuntu:22.04 2>&1 | tail -3
docker images --format '{{.Repository}}:{{.Tag}} {{.Size}}' | head -5
