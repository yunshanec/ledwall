# LED Wall Studio（在线控制页）

打开：<http://127.0.0.1:8123/>

启动（页面服务、推流、播放三合一，运行后保持窗口/后台任务存活）：

```powershell
python E:\Project\ledwall\_bench\wall_web.py
```

可选参数：`--port 8123`、`--host 0.0.0.0`、`--board 10.10.10.50`、`--pixel-port 7000`。
默认监听 `0.0.0.0:8123`（本机和局域网内可访问，受 Windows 防火墙影响）。

## 依赖

- Python 3（本机 3.14），以及 `numpy`、`Pillow` 两个 pip 包
- `ffmpeg`：优先使用 `_bench/bin/ffmpeg.exe`，否则使用 PATH 里的 ffmpeg
  （用于解码音频、生成 MCI 循环播放的 WAV）
- 音频回放用 Windows 自带的 MCI，不需要额外安装

仓库不提交 `_bench/bin/`、`_bench/out/`、`_bench/music/`、`_bench/cap/`、
`_bench/wsl/dl/` 里的本机二进制、音乐和生成内容；换机器运行前需自备 ffmpeg
和音乐文件。

## 页面能做什么

- **屏幕分辨率**：参数卡片最上方可选 `175×86`（当前 DP3265S 屏，默认）、
  `174×86`（备用）、`128×64`、`256×64`、`64×128`、`64×64`、`96×48`、
  `64×32`。切换会同时改变
  推流帧尺寸、`/api/thumb` 预览、效果渲染尺寸和页面标题；分析波形固定按
  256 列保存、按输出宽度重采样，不会因为切分辨率重新解码。选的分辨率必须
  和板卡当前的 bitstream/布局一致，否则板卡会按 `bad_size` 丢弃画面。
- **音乐库**：上传 mp3 / wav / flac / m4a / ogg / opus 等文件，点列表即可切换曲目；
  切歌时会自动分析（FFT 频谱 + 波形）并从 0 开始播放，默认循环。
- **播放控制**：播放/暂停、从头播放、拖动进度条跳转、循环开关。音频通过 Windows MCI
  从电脑默认输出设备播放，画面按音频播放位置逐帧对齐。
- **7 种律动效果**（切换即时生效，卡片自带当前音频的缩略预览）：
  `经典频谱柱` / `居中对称` / `点阵柱` / `复古分段` / `示波器` / `火焰` / `频谱曲线`。
- **7 套调色板**：彩虹、霓虹、日落、海洋、翡翠、糖果、银白（火焰效果固定使用热力配色）。
- **实时参数**：频谱柱数量 64/128/256、频率刻度 对数/线性、灵敏度、拖尾、亮度、
  峰值点、波形叠加、星点粒子、顶部彩条、左上刷新率显示。
- **状态**：板卡在线状态、实时扫描刷新率（`/api/status` 每秒采样）、推流 fps。
- **左上角数字**：面板画面左上角实时显示板卡扫描刷新率（当前 175×86 / 1/43 扫约 81 Hz）。

## 文件与持久化

| 路径 | 说明 |
|---|---|
| `_bench/wall_web.py` | 页面服务 + 音频分析 + 效果渲染 + UDP 推流 + MCI 播放 |
| `_bench/web/index.html` | 单页前端（无外部依赖） |
| `_bench/music/` | 音乐库；首次启动会把项目根目录的音频复制进来 |
| `_bench/out/web_state.json` | 上次的设置与曲目，重启后自动恢复 |
| `_bench/out/spectrum_playback.wav` | 当前曲目给 MCI 播放的循环 WAV（自动生成） |

音频分析上限 10 分钟（超长文件截断），上传上限 150 MB。

## HTTP API（页面内部使用）

- `GET /api/state`：完整状态（设置、曲库、播放位置、刷新率、fps 等）
- `POST /api/track {"name"}`：选择曲目
- `POST /api/settings {...}`：修改任意设置（`effect`、`palette`、`bands`、`scale`、
  `gain`、`trail`、`brightness`、开关项、`loop`）
- `POST /api/play {"action":"toggle|play|pause"}`
- `POST /api/seek {"ms"}`
- `POST /api/restart`
- `POST /api/upload?name=<文件名>`：请求体为原始文件字节
- `POST /api/refresh`
- `GET /api/thumb?effect=<id>`：该效果在当前音频帧、当前输出分辨率的 PNG 预览

## 说明

- 页面关闭后服务端推流和音乐仍继续运行；停止需结束 `wall_web.py` 进程。
- 防火墙如拦截 8123 端口，本机访问不受影响；手机/其他设备需放行该端口。
- 之前的命令行版本仍可用：`python _bench/spectrum.py --audio <文件> --loop`（无 Web 控制）。
