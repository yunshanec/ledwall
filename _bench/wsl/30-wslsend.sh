#!/bin/bash
cd /root/ledwall/firmware || exit 1
echo "--- PIL? ---"
python3 -c 'import PIL; print("Pillow", PIL.__version__)' 2>&1
echo "--- send from WSL ---"
python3 tools/send_image.py /mnt/e/Project/ledwall/_bench/out/hello128x64.png --host 10.10.10.50 --width 128 --height 64 2>&1
sleep 3
python3 tools/send_image.py /mnt/e/Project/ledwall/_bench/out/hello128x64.png --host 10.10.10.50 --width 128 --height 64 2>&1
