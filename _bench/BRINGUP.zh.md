# Colorlight 5A-75E V8.2 + 128×64 面板 —— 首次点亮清单

> 依据本仓库 v5.8.5 的 `firmware/docs/`（GETTING-STARTED / INSTALLATION / FLASHING /
> HARDWARE）。这里只做一件事：把那几篇按“你手上的东西”排成一条可执行的顺序。
> 命令全部来自文档，没有自创步骤。出问题时以 `firmware/docs/FLASHING.md` 为准。

目标：**一块 128×64 面板显示 grid 测试图** → 再谈视频和拼墙。

---

## 0. 物料核对

| 东西 | 状态 | 缺了会怎样 |
|---|---|---|
| 5A-75E V8.2 | ✅ | — |
| HUB75 排线（16 pin，面板自带） | ? | 无法出图 |
| 5V 电源 ≥ 5 A（单块 128×64） | ? | **看起来像软件 bug**（花屏/掉网/重启） |
| USB Blaster | ✅（但见 §10.1） | 能用，但写 flash 有风险 |
| 网线 + 有 DHCP 的路由器/交换机 | ✅ | 卡起不来，或拿不到 IP |
| Linux + Docker（本机 WSL2 或另一台） | ❌ | **构建不了**，仓库没有预编译固件 |
| 一块 128×64 面板（P2.5-12864-32S） | ✅ | — |

面板 `P2.5-12864-32S` = 128 列 × 64 行、1/32 扫描，正好等于 gateware 里的
`"128x64": {columns: 128, rows: 64, scan: 32}`，不需要自定义面板参数。

---

## 1. 接线（先别通电）

**JTAG**（FPGA U33 旁边的 4 pin + 2 pin 排针）：

| 板子焊盘 | 信号 | 接到 USB Blaster |
|---|---|---|
| J27 | TCK | TCK |
| J31 | TMS | TMS |
| J32 | TDI | TDI |
| J30 | TDO | TDO |
| J34 | GND | GND |
| J33 | 3.3V | 只作参考电平（VCC sense），**绝不能接 5V** |

你的 USB Blaster 是标准 10P（照片里的引脚表）：只要 **1、3、5、9、4、2/10** 六个引脚：

| Blaster 10P | 信号 | 接到板子 |
|---|---|---|
| 1 | TCK | J27 |
| 3 | TDO | J30 |
| 5 | TMS | J31 |
| 9 | TDI | J32 |
| 4 | VCC(TRGT) | J33（3.3V，只做电平参考） |
| 2 / 10 | GND | J34 |

6、7、8 空着。板上如果只是 6 个空焊孔，先焊 1×4 + 1×2 排针（或直接把 6 根线焊上去）；
这条线要反复插拔，建议焊排针 + 杜邦线，别焊死。

> 这块板的 JTAG 排针**没有引出 PROGRAMN**。所以“配置失败”只能靠断电或 REFRESH
> 恢复，没有复位线可拉（`FLASHING.md` §0b）。

**面板**：排线插卡上的 `J1`，另一端插面板的 `JIN`。注意排线方向（缺口/红边对
pin 1），以及 HUB75E 的 `E` 地址线——128×64/1/32 扫描必须用到它。

**网线**：接卡的一个 RJ45（先试靠面板连接器那一侧的，另一个是下游菊花链口）。

**电源**：面板和卡各自接到同一个 5V 电源，**共地**。先空载量一下电压，再插板。

---

## 2. 构建环境：Docker Desktop 传不了 USB（先搞清这一点）

Docker Desktop 是 WSL2 后端，容器跑在独立的 `docker-desktop` VM 里；而 `build.sh`
的烧录路径是 `docker run --privileged -v /dev/bus/usb:/dev/bus/usb`。Windows 的
Docker Desktop **没有任何办法把 USB 设备交给容器**，所以在它上面 `./build.sh sram`
必然失败——不是命令写错，是架构限制。

三条路，按推荐排序：

**B1（推荐）：WSL Ubuntu 里装 docker-ce，不用 Docker Desktop**
- `wsl --install -d Ubuntu`（你机器现在 `wsl -l` 返回 `E_ACCESSDENIED`，先修这个）
- Ubuntu 内 `sudo apt install docker.io && sudo service docker start`
- Windows 侧 `winget install usbipd`，然后管理员 `usbipd list` /
  `usbipd attach --wsl -b <busid>` 把 Blaster 挂进 WSL
- 容器和 USB 在同一个 VM 里，`build.sh` 原样可用，`sram` / `flash` / `recover` 全都能跑
- **把仓库拷进 WSL 的 ext4**（`cp -a /mnt/e/Project/ledwall ~/ledwall`），别在 `/mnt/e`
  上构建：9p 文件系统下 docker build 和 nextpnr 都慢一个数量级

**B2：Docker Desktop 只负责构建，烧录在 WSL 里原生做**
- 构建：`./build.sh docker` / `bitstream` / `firmware`（Docker Desktop 完全够用）
- 烧录：WSL 里装 `cmake libftdi1-dev libusb-1.0-0-dev`，用 `bash _bench/build-ofl.sh`
  编出 `openFPGALoader`，直接对它跑 `-c usb-blaster --detect` / `-f <bit>`
- 代价：`sram` 原本顺带起的 TFTP/dnsmasq 要自己起，绕过了 build.sh 的烧录封装

**B3：一台 x86 Linux 机器**（旧笔记本最省事）。树莓派不行：镜像里是
`oss-cad-suite-linux-x64` / `xpack-riscv linux-x64`。

```bash
cd firmware
./build.sh docker        # 第一次：Ubuntu 22.04 + 整套 FPGA 工具链，几十分钟
```

> 国内网络：Dockerfile 从 GitHub Releases 拉 oss-cad-suite / xpack / rustup。Docker
> Desktop 的代理设置只保证拉镜像，`RUN wget` 未必走代理，构建卡住先怀疑这里。

---

## 2.5 面板到货前就能做完的部分（不需要面板）

这一点值得强调：**除了最后一步“看玻璃”，整条链路都不需要面板。**面板在路上这一周
正好用来把最耗时的构建和最容易翻车的 JTAG 先解决掉。

1. 卡单独上电（不插面板、不插排线）
2. `./.ofl/bin/openFPGALoader --cable usb-blaster --detect` → `idcode 0x41111043`
3. `./build.sh --panel 128x64 --cable usb-blaster --no-compress bitstream`
4. `./build.sh firmware`
5. `./build.sh --panel 128x64 --cable usb-blaster --no-compress sram`
6. `curl http://<卡IP>/api/status`，浏览器开 `http://<卡IP>/`

第 6 步通了，说明这些东西全都正常：JTAG 线序、Blaster 质量、5V 供电、PHY/RGMII、
DHCP、固件、DDR、scan-out 时钟。面板到货那天只剩插 J1 + `grid` 图案。

现在就该下单/准备的东西：**5V ≥5A 电源**（单块 128×64 全白 4A）、**1×4 + 1×2
2.54 排针**（若板上是空焊孔）、**母对母杜邦线**、一根 spare HUB75 排线、一根网线。


---

## 2.6 补上仓库缺的 `.ofl/bin/openFPGALoader`

新 clone **没有** `.ofl/`（.gitignore 排除了它），而 `build.sh` 把烧录工具写死成
`${SCRIPT_DIR}/.ofl/bin/openFPGALoader`，且刻意不从 PATH 取。所以第一次 `sram` /
`flash` 会直接报 “openFPGALoader not found in the tree”。

用仓库里的脚本一次编好（v1.1.1 + #727 补丁）：

```bash
sudo apt install -y build-essential cmake pkg-config libftdi1-dev \
                    libusb-1.0-0-dev libudev-dev
bash _bench/build-ofl.sh          # 产物: firmware/.ofl/bin/openFPGALoader
```

版本按仓库自己的记录用 **v1.1.1**（`CHANGELOG.md`：不要用 oss-cad-suite 里的
v0.11.0，它不认识 GD25Q32，还会留下 SR1=0x1c）。另外 `./build.sh recover` 还要
`.ecpprog/bin/ecpprog`，可以从 oss-cad-suite 拷一个：
`mkdir -p firmware/.ecpprog/bin && cp /opt/oss-cad-suite/bin/ecpprog firmware/.ecpprog/bin/`。

---

## 4. 确认 JTAG 通

```bash
cd firmware
./.ofl/bin/openFPGALoader --cable usb-blaster --detect
```

期望 `idcode 0x41111043` + `LFE5U-25`。拿不到：

| 现象 | 先查 |
|---|---|
| `empty` | 板子没上电 / TCK-TMS-TDI-TDO 接反 / Blaster 没被 WSL 挂进来 |
| 有 idcode 但后续 bulk 传输 `CRC ERR` | 典型的烂 USB Blaster（§10.1）或压缩镜像（加 `--no-compress`） |

---

## 5. 第一次点亮（SRAM，掉电即失）

```bash
./build.sh --panel 128x64 --ip 192.168.1.50 --cable usb-blaster --no-compress bitstream
./build.sh firmware
./build.sh --panel 128x64 --cable usb-blaster --no-compress sram
```

`sram` 会通过 JTAG 把 bitstream 灌进 FPGA，同时在主机上起 TFTP（以及直连时用的
dnsmasq），板子的 BIOS 通过 DHCP 找到它、拉 `boot.bin`。**约 10 秒面板就该有图。**

```bash
curl http://192.168.1.50/api/status
curl -X POST http://192.168.1.50/api/display/pattern -d '{"name":"grid"}'
```

> 固件自己也会做一次 DHCP，所以它最终回答 HTTP 的地址**不一定**是 `--ip`。以
> `/api/status` 或路由器租约表里的那个为准。
> 网段不是 `192.168.1.x` 时，`--ip` 换成本网段的空闲地址，必要时加 `--host-ip`。

grid 图怎么看：白框四周完整、两条对角线在接缝处不断 = 全对。

---

## 6. 单面板布局：默认就对

新固件默认 `LayoutConfig::single_panel()`，即 `J1 → (0,0)`、grid 1×1，所以**一块
面板不需要写配置文件**。要多块时再建 `.tftp/<mac 用短横线>.yml`：

```yaml
grid: 1x1
panel_width: 128
panel_height: 64
J1: 0,0
mode: stream
```

（未知键会被静默忽略——写错了没有任何报错，先查拼写。）

---

## 7. 推图 / 推视频

**必须先开 DMA**，否则帧永远拼不完整、画面停在上一帧——看起来像死机：

```bash
curl -X POST http://192.168.1.50/api/dma/on
python3 tools/send_image.py picture.png --host 192.168.1.50 --width 128 --height 64
python3 tools/send_video.py video.mp4 --host 192.168.1.50 --width 128 --height 64 --fps 15 --loop
```

（每次重启都要重新 `dma/on`，它不持久化。）

---

## 8. 固化：拔掉电脑也能亮

```bash
./build.sh --panel 128x64 --cable usb-blaster --no-compress flash-all
# 断电 → 重新上电 → 约 6 秒自己起来
```

`flash-all` 先写 bitstream 再写 firmware（顺序是刻意的：写 bitstream 可能擦掉后面
的扇区）。注意它的另一半——`recover_card()`：**flash 里有一个坏镜像会阻止 FPGA 被
JTAG 配置**，症状是“板子像死了 + CRC ERR”，这时先 `./build.sh recover`。

---

## 9. 故障对照（文档实测过的）

| 现象 | 看哪里 |
|---|---|
| 画面冻住/花，计数器正常 | `/api/status` 的 `dma_enabled` |
| 测试图颜色不对 | `/api/display` 的 `mode`（indexed vs full colour） |
| 包在收但 `frames_completed` 为 0 | `mac_overflow`、`bad_size`、DMA |
| 网页打不开但 JSON 正常 | 固件 < v1.15.1 的 MTU bug |
| 一片黑或复制邻居 | `J<n>` 映射 / 排线插错口 |
| 白色内容才出问题 | 电源（§10.2） |

---

## 10. 三颗已知的雷

**10.1 USB Blaster 会静默损坏数据。** 文档实测 Waveshare 版：`--detect` 每次都过，
但 1 MB 连续传输 **29% 字节是错的**，`--freq` 也被忽略。短传输（IDCODE、4 KB）
完全正常——所以它看起来一直是好的。仓库工作台上的正常适配器是 **Tigard（FT2232H）**，
`build.sh` 默认就是 `ft2232_b`。建议花几十块买一个；在那之前，SRAM 加载有重试逻辑，
可以先跑通，但**别指望 USB Blaster 写 flash 一次成功**。

**10.2 电源不足不像电源问题。** 单块 128×64 全白 ≈ 4 A @5V，卡本身 <0.5 A。
2 A 适配器会表现为花屏、掉网、亮内容时重启——全都被当成固件 bug 查。

**10.3 JTAG 能力会随一次会话衰减。** 同一条线、同一块板，早段 SRAM 加载次次成功，
三十几次之后 **0/30**。短传输仍然完美。恢复办法是**断电**（软件 RESET/REFRESH 都
没用，PROGRAMN 没引出）。所以：一次坐下先把要写的东西准备好，再开始烧。

---

## 11. 点亮之后可以往哪走

1. **脱机程序**：`panels/*.yaml` → `tools/panelc.py` → 烧进固件，面板自己画，
   不需要服务器（`docs/PROGRAMMING.md`）。
2. **多面板拼墙**：`--outputs N` + `.yml` 里的 `J<n>`/grid，成本只是排线和电源。
3. **marquee 服务器**：DHCP/TFTP/OTA/场景/网页 UI（`server/`，Docker Compose）。
4. **多卡菊花链**：第二张卡插第一张的下游 RJ45，整排一个 IP（`ARCH.md` §14）。
5. **改 gateware**：Migen/LiteX，自己加逻辑（`docs/FPGA-GUIDE.md`）。
