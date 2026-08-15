# 🎬 视频压缩工具 (Video Compressor)

基于 **ffmpeg** 的跨平台视频压缩工具：保持原始格式与分辨率，支持三种压缩模式，
提供命令行 (CLI) 与图形界面 (tkinter GUI，**零第三方依赖**)。

## ✨ 功能特性

- **三种压缩模式**
  - `目标大小`：指定输出 MB 数，默认**两遍编码**，精确命中目标文件大小
  - `CRF`：恒定质量 (0–51，越小越清晰，常用 18–28)
  - `码率`：指定视频码率 (如 `1500k`、`2M`)
- **批量压缩**：支持 glob 通配符 (`*.mp4`)，逐文件确认或 `-y` 全自动
- **格式感知**：保持原格式或强制转换 (mp4/mkv/webm/avi 等)；
  自动选择兼容编码器 —— webm → VP9+Opus，wmv → 音频直拷，mp4/mov 自动 `+faststart` 便于网页播放
- **可选功能**：移除音频、缩放分辨率（奇数尺寸自动取偶，避免编码失败）
- **安全细节**：`--dry-run` 预览完整命令；两遍编码的统计文件自动清理；
  输出文件若已存在直接覆盖 (ffmpeg `-y`)
- **GUI 增强**：后台探测文件信息（不卡界面）、逐文件实时百分比、状态着色、
  同名输出自动加序号、编码中锁定文件列表、退出时终止子进程
- **跨平台**：Windows / macOS / Linux

## 📦 安装

1. **Python 3.10+**（GUI 仅需标准库 tkinter）
2. **ffmpeg**（含 ffprobe），任选一种安装方式：

   | 平台 | 命令 |
   |---|---|
   | Windows | `winget install ffmpeg` 或下载 https://ffmpeg.org/download.html |
   | macOS | `brew install ffmpeg` |
   | Debian/Ubuntu | `sudo apt install ffmpeg` |
   | Fedora | `sudo dnf install ffmpeg` |

   若 ffmpeg 不在 PATH 中，可将**所在目录**写入环境变量 `FFMPEG_PATH`。

## 🖥️ 图形界面

```bash
python compress_gui.py
```

Windows 下也可直接双击 `运行GUI.bat`。

使用步骤：添加文件 → 选择模式与参数 → （可选）预览参数 → 开始压缩 →
完成后在输出目录查看 `xxx_compressed.mp4`。

## ⌨️ 命令行

```bash
# 目标大小模式 (默认两遍编码，精确命中 ~99 MB)
python compress.py -i qm.mp4 --target-size 99

# CRF 质量模式
python compress.py -i video.mp4 --crf 23

# 指定码率模式
python compress.py -i video.mp4 --bitrate 1500k

# 批量压缩 (glob)
python compress.py -i "*.mp4" --target-size 50 -y

# 只预览命令，不实际编码
python compress.py -i video.mp4 --target-size 100 --dry-run

# 缩放 + 转换格式
python compress.py -i video.mp4 --resize 1280x720 --format mkv
```

| 参数 | 说明 |
|---|---|
| `-i, --input` | 输入文件，支持 glob |
| `-o, --output` | 单文件输出路径；目录（自动命名 `xxx_compressed.ext`）或批量输出目录 |
| `--target-size MB` | 目标大小 (MB) |
| `--crf N` | CRF 质量值 0–51 |
| `--bitrate RATE` | 视频码率，如 `1500k`、`2M` |
| `--preset` | `ultrafast / fast / medium / slow / veryslow` |
| `--audio-bitrate RATE` | 音频码率，默认 `128k` |
| `--no-audio` | 移除音频 |
| `--resize WxH` | 缩放输出，如 `1920x1080` |
| `--format EXT` | 强制输出格式 |
| `--single-pass` | 目标大小模式改用单遍编码（更快，大小不精确） |
| `--dry-run` | 仅打印 ffmpeg 命令 |
| `-y, --yes` | 批量模式跳过确认 |
| `--version` | 显示版本号 |

## 📁 项目结构

```
compress.py        核心逻辑：探测、码率计算、命令构建、单文件/批量压缩、CLI
compress_gui.py    tkinter 图形界面
运行GUI.bat        Windows 一键启动 GUI
```

## 🔒 隐私与安全

- 工具完全**离线**，不上传任何文件，不联网
- 代码中**不含任何密钥、口令或隐私信息**，可安全公开推送
- 推送前建议保留根目录 `.gitignore`（已排除 `__pycache__`、`.env`、压缩输出等）

## 📝 说明

- 两遍编码在目标大小模式下能精确命中目标（实测误差 < 3%）；单遍模式误差约 5–10%
- CRF 模式下输出大小不可预估，属于正常现象
- webm 输出使用 VP9 编码，速度较慢属正常（VP9 本身比 H.264 慢）
- 处理超长文件名/中文路径均安全（命令以列表形式传给 ffmpeg，不经 shell）
