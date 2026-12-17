# ledwall 5A-75E 实机 Runbook（2026-12-17 走通）

目标达成：JTAG detect → SRAM 加载 → BIOS DHCP → TFTP boot.bin → 固件 HTTP API 全部跑通。
面板未接，所以还没看 `grid` 图案。

## 环境

- WSL 发行版 `ledwall`（Ubuntu 22.04，root）；仓库在 `/root/ledwall`（LF 换行）
- docker 镜像 `litex-hub75:latest` = `:pinned`（约 13 GB），里面有
  yosys 0.38 / nextpnr-ecp5 0.7 / xpack GCC 13.2 / Rust 1.100 + **1.79**（固件用）
- 镜像构建脚本：`_bench/wsl/build-image.sh`（apt/pip/rustup/cargo 全走 USTC，
  大件 `oss-cad-suite` / `xpack` 从 Windows 侧的 `_bench/wsl/dl/` COPY 进去）
- 烧录工具：`/root/ledwall/firmware/.ofl/bin/openFPGALoader` v1.1.1 + #727 补丁

## 产物

- bitstream: `firmware/build/colorlight_5a_75e/gateware/colorlight_5a_75e.bit`（693,633 B）
  - 128x64 / outputs 6 / chain 1 / **未压缩**，TFTP 地址 192.168.31.231（被 DHCP 66 覆盖）
  - 也有一份压缩版 `..._compressed.bit`（496,095 B）
- 固件: `firmware/.tftp/boot.bin`（514,320 B，v5.8.5）
- 两者的副本在 `_bench/out/`

## 直连网络（无路由器）

- 电脑“以太网”口 = **10.10.10.1/24**（静态，DHCP 关）
- Windows 侧服务（都在 `_bench/` 下，Python，管理员）：
  - `dhcp_server.py --server 10.10.10.1 --offer 10.10.10.50`（UDP 67，option 66 = 10.10.10.1）
  - `tftp_server.py _bench/out --port 6969`（UDP 6969）
- 防火墙已放行 UDP 67/68、69、6969
- 板子 MAC `02:02:05:36:13:6a` → IP 10.10.10.50

> **TFTP 关键点**：BIOS 的客户端 RRQ 带 `blksize=1024` 选项，期望 OACK。
> 普通 512 字节服务器会让它把第一块当最后一块（日志表现为 block 2 timeout）。
> `_bench/tftp_server.py` 已实现 blksize + OACK。

## 接线结论（实测）

- JTAG：J27=TCK、J30=TDO、J31=TMS、J32=TDI、J33=3.3V→Blaster 4 脚、J34=GND
  - **VCC(TRGT) 必须接 3.3V**：悬空时 detect 时好时坏（多数组件能读 IDCODE，长传输失败）
  - 不接时 `--detect` 会间歇性 `empty`；接上后所有频率都稳定
- 2×2 焊盘丝印：左上 J32、右上 J30、左下 J31、右下 J27（按丝印行读）
- 网线插 **eth0（主口）**：插错（下游菊花链口）链路也 up，但一个包都不发
- 电源：板上 5V 输入（板子自带 LED 亮）

## 上电/加载步骤（每次重启后）

```bash
# WSL 保持运行
wsl -d ledwall -- bash -lc 'sleep 100000' &
# Blaster 挂载（管理员，一次 bind，之后 attach）
usbipd bind --busid 1-3
usbipd attach --wsl --busid 1-3

# detect + 加载（推荐频率 1 MHz）
cd /root/ledwall/firmware
./.ofl/bin/openFPGALoader --cable usb-blaster --freq 1000000 --detect
./.ofl/bin/openFPGALoader --cable usb-blaster --freq 1000000 \
    build/colorlight_5a_75e/gateware/colorlight_5a_75e_compressed.bit
```

加载后约 10 秒：BIOS DHCP → RRQ boot.bin → 固件启动。

## 验证

```bash
curl --noproxy '*' http://10.10.10.50/api/status
curl --noproxy '*' http://10.10.10.50/api/bitstream
curl --noproxy '*' -X POST http://10.10.10.50/api/dma/on
python tools/send_image.py pic.png --host 10.10.10.50 --width 128 --height 64
```

实测返回：`"version":"5.8.5"`、`"gateware":"5a-75e-128x64-out6-v3.6.3 40MHz"`、
`"ip":"10.10.10.50"`、`"chain":{"port1_link":false}`（网线在 eth0）。

DMA 打开后发 128x64 图：`dma_pixels` 8192（=128×64），说明像素 DMA 收齐了整帧。

## 构建时踩过的坑（已修，重装环境时注意）

1. `build.sh` 有 CRLF → 在 WSL 里重新 `git clone`（LF）
2. 容器内 GitHub 下载只有 22 KB/s → 大件在 Windows 下载、COPY 进镜像
3. 镜像里 rustc 1.100 汇编不了 `riscv-rt 0.13.0` → 镜像加装 Rust **1.79**，
   `sw_rust/barsign_disp/rust-toolchain.toml` 钉住；1.79 也支持 Cargo.lock v4
4. `./build.sh pac` 用新 svd2rust 生成的 PAC 和固件 API 不匹配 →
   `git checkout -- sw_rust/litex-pac/src` + `touch`（时间戳新于 SVD）
5. 上游 bug：`network.rs` 无条件下调用 `underruns_raw()`，但该函数只在 `spwm`
   feature 下存在 → 在 `hub75.rs` 补了 `#[cfg(not(feature = "spwm"))]` 的 0 桩
6. `pub const OUTPUTS` 默认 4，而 bitstream 是 6 路 → 改成 6 才能过 build.sh 检查
7. `FIRMWARE_IMAGE=litex-hub75:pinned`：需要 `docker tag litex-hub75:latest litex-hub75:pinned`
8. `build.sh` 的 `sram` 在 WSL 里起 TFTP，但 WSL 是 NAT，板子够不到 → TFTP 放 Windows
9. 代理：WSL 里 127.0.0.1 是 WSL 自己；用 `portproxy 33212 → 33210` + WSL 网关 IP

## 还没做

- **面板到货后**：插 J1（128×64 P2.5，1/32 扫描），`curl -X POST .../api/display/pattern -d '{"name":"grid"}'`
- **固化到 flash**（脱机启动）：`./build.sh flash-all`；克隆 Blaster 的 bulk 传输
  可能损坏（文档实测 29% 字节错），**用前要验证**；更稳的是换 FT2232H/Tigard
- 多面板/拼墙、marquee 服务器（`server/`）

## 2026-12-17 下午：面板 + 视频 + 固化

- 面板: P2.5-12864-32S-V4.4, 驱动 IC Chipone ICN2037BP (列) + ICN2012 (行), 移位寄存器型，走默认 hub75 输出级。
- 实测需要 `rgb_order: GBR`（否则蓝/红互换）。已写进 `_bench/out/02-02-05-36-13-6a.yml`。
- 两块面板: J1 左 / J2 右 -> `grid: 2x1`, `virtual 256x64`；已通过 `--default-config` 烤进固件。
- 推视频: **必须从 Windows 推**（WSL 的 NAT 路径会丢 chunk）；Windows 上 ffmpeg 在 `_bench/bin/`（来自 imageio-ffmpeg）。
- 固化: `./build.sh --panel 128x64 --cable usb-blaster --no-compress flash-all`
  - bitstream -> 0x0，boot.fbi -> 0x100000；`/api/flash` 确认 offset0 是位流前缀、0x100000 是 FBI 头。
  - 停掉 TFTP 后 `openFPGALoader --reset`（Refresh）能从 flash 启动：固件 5.8.5、2x1、GBR 都在（来自烤进去的 default-config）。
  - **golden (0x200000) 还没写**，所以 OTA bitstream 更新会被拒（NoGolden）；要 OTA 才需要写 golden。
  - 注意: `./build.sh verify-firmware` 的 JTAG 回读会把正在跑的 FPGA 弄停（板子掉线），需要重新 SRAM 加载才回来；之后不要在生产卡上跑。
- 关于 `send_image.py` 的坑: frame_id = int(time.time()) & 0xFFFF，一秒内连发两帧会撞 ID -> 不翻转/花屏；间隔 >1s 或连续推视频（frame_id 递增）没问题。
