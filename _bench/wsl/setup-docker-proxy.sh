#!/bin/bash
# 把 WSL 里的 docker daemon 指到 Windows 上的 Clash 代理。
# Windows 侧已经做了 portproxy: 0.0.0.0:33212 -> 127.0.0.1:33210。
# WSL 每次重启后网关 IP 可能变，所以这个脚本可以重复执行。
set -u

GW=$(ip route show default | awk '{print $3}')
PROXY="http://$GW:33212"
echo "gateway=$GW  proxy=$PROXY"

if systemctl is-system-running >/dev/null 2>&1; then
    echo "使用 systemd drop-in"
    mkdir -p /etc/systemd/system/docker.service.d
    cat > /etc/systemd/system/docker.service.d/http-proxy.conf <<EOF
[Service]
Environment="HTTP_PROXY=$PROXY"
Environment="HTTPS_PROXY=$PROXY"
Environment="NO_PROXY=localhost,127.0.0.1,::1,172.30.0.0/16"
EOF
    systemctl daemon-reload
    systemctl restart docker
else
    echo "使用 sysvinit"
    cat > /etc/default/docker <<EOF
export http_proxy=$PROXY
export https_proxy=$PROXY
export no_proxy=localhost,127.0.0.1,::1
EOF
    service docker restart
fi

for i in $(seq 1 20); do docker info >/dev/null 2>&1 && break; sleep 1; done
p=$(pgrep -x dockerd | head -1)
echo "dockerd pid=$p"
[ -n "$p" ] && tr '\0' '\n' < /proc/"$p"/environ | grep -i proxy || true
