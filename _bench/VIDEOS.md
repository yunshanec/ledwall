# 256×64 创意视频

给当前 2×1 屏（256×64）做的原创循环短片：第一期 4 段（64 秒联播），第二期 2 段（32 秒联播）。全部由 Python 逐帧生成、配乐由振荡器/噪声合成，没有使用任何现成视频或第三方音乐。

| 文件 | 时长 | 内容 | 配乐 |
|---|---|---|---|
| `videos/neon_type_256x64.mp4` | 16 s | 动态大字牌：点亮灵感 / 精彩继续 / 未来已来 / NEVER……STOP，渐变底色、黑描边白字、闪粉和流光点 | 120 BPM 合成器流行，四拍鼓 + 贝斯 + 琶音 |
| `videos/retro_sun_256x64.mp4` | 16 s | 合成波日落：扫描线太阳、霓虹山脉、透视网格、星空 | 120 BPM 合成波，门限混响军鼓 + 暖垫 + 琶音 |
| `videos/aurora_forest_256x64.mp4` | 16 s | 极光森林：流动极光帘幕、星空、松林剪影、萤火虫 | 氛围垫 + 钟琴 + 风噪 |
| `videos/warp_256x64.mp4` | 16 s | 星际跃迁：径向星流、中心光核、星云色带 | 120 BPM 高速琶音 + 滚动贝斯 |
| `videos/showreel_256x64.mp4` | 64 s | 第一期四段顺序拼接，循环播放 | 四段配乐顺序衔接 |
| `videos/showreel_preview_1024x256.mp4` | 64 s | 4× 最近邻放大的 PC 预览版（带声音） | 同上 |
| `videos/preview_sheet.png` | — | 第一期四段的关键帧总览 | — |
| `videos/deep_sea_256x64.mp4` | 16 s | 深海微光：水母、浮游生物、气泡、斜向光柱 | D 小调氛围电子，Dm–Bb–F–C，无鼓 |
| `videos/fireworks_2027_256x64.mp4` | 16 s | 2027 新年烟花：12 次烟花、城市剪影、星空、`2027` / `新年快乐` 动态标题 | C 大调节庆合成器，C–G–Am–F，加烟花呼啸/爆炸音效 |
| `videos/episode2_256x64.mp4` | 32 s | 第二期联播：深海微光 → 2027 新年烟花 | 两段配乐衔接 |
| `videos/episode2_preview_1024x256.mp4` | 32 s | 第二期 4× 放大的 PC 预览版（带声音） | 同上 |
| `videos/episode2_preview_sheet.png` | — | 第二期关键帧总览 | — |

所有视频均为 **256×64 / 24 fps / H.264 yuv420p + AAC 立体声**，按 24 fps 制作，因为板卡在这套 40 MHz gateware 下稳定接收 256×64 的上限约为 24 fps。每一段都是首尾无缝循环（音频用环形缓冲合成，混响尾巴跨过循环点）。

## 生成

依赖：Python 3.14、numpy、Pillow、scipy；ffmpeg（优先 `_bench/bin/ffmpeg.exe`）；Windows 自带字体（微软雅黑粗体、Impact、Arial Bold、Segoe UI Light）。

```powershell
# 重新合成全部六条音轨（WAV 在 out/video_audio/，不入库）
python _bench/video_audio.py --all

# 重新渲染全部视频 + 两期联播（各条已自带音轨）
python _bench/make_videos.py --all

# 只渲染某一段 / 只渲染某一期联播
python _bench/make_videos.py --clip deep_sea
python _bench/make_videos.py --showreel --order deep_sea,fireworks_2027 --out-name episode2_256x64.mp4

# 快速看几帧（不编码）
python _bench/make_videos.py --preview retro_sun --times 0,4,8,12
```

生成时间大致：单段 10–30 s；六段 + 两期联播约 2–3 min。

## 在屏上播放

```powershell
# 默认播放 videos/showreel_256x64.mp4，并按视频音轨播放声音
python _bench/play_videos.py

# 指定视频 + 精确循环的 WAV（推荐给 showreel）
python _bench/play_videos.py _bench/videos/showreel_256x64.mp4 `
    --audio _bench/out/video_audio/showreel.wav

# 第二期联播
python _bench/play_videos.py _bench/videos/episode2_256x64.mp4 `
    --audio _bench/out/video_audio/episode2_256x64.wav

# 静音 / 只播 20 s 试一下
python _bench/play_videos.py --mute
python _bench/play_videos.py --duration 20
```

播放器会把视频一次性解码进内存（showreel 1536 帧约 75 MB），然后：

- 以 24 fps 用 UDP 7000 端口的 bitmap 协议推给板卡；
- 用 Windows 默认输出设备循环播放音轨（`winsound`）；
- 按墙上时钟选帧，落后时自动跳帧，所以画面和音乐不会越跑越偏；
- 每 5 s 打印实际发送帧率，结束时打印总帧数/丢帧数；
- 启动/重连时自动 `POST /api/dma/on`。板卡冷启动后这个 DMA **默认是关的**，不打开的话流会被接收但画面冻住（`/api/status` 里 `dma_enabled=0`）；
- 后台线程每 5 s（`--health-interval`，0 关闭）查一次板卡 `/api/status`：连续两次查不到就暂停音频、进入等待，板卡恢复后自动打开 DMA、从第 0 帧重播。UDP 发送超时也不再让脚本崩溃；所以断电/拔网线只会让它暂停，不会出现未捕获的 `TimeoutError`；
- `wall_web.py` 的状态轮询也一样：发现 `dma_enabled == 0` 会自动打开。

默认 `--chunk-delay 0.00055`。这个值太小会让板卡帧缓冲来不及切换（曾经一次性灌入 34 个分片，导致画面停住，需要降速流才能恢复），所以不要随手改成 0。

**注意**：`wall_web.py`（频谱控制台）和 `play_videos.py` 都会独占向板卡推帧，不能同时运行。播放器启动时会检查本机 8123 端口，若控制台还在运行会拒绝启动；确实要试可加 `--force`。切回频谱控制台时，先停掉视频播放器，再重启 `wall_web.py`。

本次实测（第二期 episode2）：以 24.0 fps 推流、0 丢帧，板卡 `bitmap_frames` 计数约 25 fps、`underruns=0`、`dma_stalls=0`；像素扫描刷新率仍约 251–252 Hz。

## 说明

- 视频里的中文字用 Windows 字体实时栅格化，2× 超采样后用 LANCZOS 缩小到 256×64；标题是白字 + 黑描边，适配 LED 的高对比度和远距离观看。
- 音频全部为原创合成，无版权素材。第一期为 A 小调 Am–F–C–G；第二期深海为 D 小调 Dm–Bb–F–C，烟花为 C 大调 C–G–Am–F；全部 16 s、120 BPM，尾音跨循环点。
- 这套生成/播放脚本在 Windows + 当前板卡配置下测试；换机器时注意字体路径和 ffmpeg。
