#!/bin/bash
docker tag litex-hub75:latest litex-hub75:pinned
docker run --rm litex-hub75 bash -c 'export PATH=/root/.cargo/bin:$PATH; rustup toolchain list; rustc +1.75.0 --version; rustup target list --installed --toolchain 1.75.0'
