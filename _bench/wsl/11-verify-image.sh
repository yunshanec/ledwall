#!/bin/bash
# 验证镜像里的工具链齐全
echo "== image size =="
docker images litex-hub75 --format '{{.Size}}'
echo "== tools inside =="
docker run --rm litex-hub75 bash -c '
  set +e
  echo "yosys:        $(yosys -V 2>&1 | head -1)"
  echo "nextpnr:      $(nextpnr-ecp5 --version 2>&1 | head -1)"
  echo "ecppack:      $(command -v ecppack)"
  echo "riscv gcc:    $(riscv-none-elf-gcc --version 2>&1 | head -1)"
  echo "rustc:        $(rustc --version 2>&1)"
  echo "cargo:        $(cargo --version 2>&1)"
  echo "rust targets: $(rustup target list --installed 2>&1 | tr "\n" " ")"
  echo "python:       $(python3 --version 2>&1)"
  echo "litex:        $(python3 -c "import litex; print(litex.__version__ if hasattr(litex,\"__version__\") else \"ok\")" 2>&1)"
  echo "migen:        $(python3 -c "import migen; print(\"ok\")" 2>&1)"
  echo "PIL:          $(python3 -c "import PIL; print(PIL.__version__)" 2>&1)"
  echo "svd2rust:     $(command -v svd2rust)"
'
