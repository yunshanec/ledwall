#!/bin/bash
# 用国内镜像 + 代理重建工具链镜像，产物仍叫 litex-hub75（build.sh 认这个名字）
set -eu
cd /root/ledwall/firmware
GW=$(ip route show default | awk '{print $3}')
PROXY="http://$GW:33212"

python3 - <<'PY'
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
src += "\n# 构建结束清掉代理，避免烤进镜像\nENV http_proxy= https_proxy=\n"
open('Dockerfile.fast', 'w').write(src)
PY

grep -n "ARG http_proxy\|ustc\|ENV http_proxy" Dockerfile.fast | head

docker build -f Dockerfile.fast -t litex-hub75 \
    --build-arg http_proxy="$PROXY" \
    --build-arg https_proxy="$PROXY" \
    .
