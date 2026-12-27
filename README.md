# vcompress 2.0 · 本地视频压缩

用一个中文图形界面或一条命令，按**目标大小、画质或视频码率**压缩本地视频。可以一次处理多个文件或整个文件夹，先预览输出，再决定是否编码。默认保留已有文件，重名时自动编号。

需要 Python 3.10 或更新版本，以及可用的 `ffmpeg` 和 `ffprobe`。运行时只使用 Python 标准库，图形界面使用 tkinter。程序不上传视频，也不需要联网。

## 快速开始

在仓库目录中即可运行，无需先安装 Python 包。

```bash
# Windows 也可双击「运行GUI.bat」
python compress_gui.py

# 查看帮助和版本
python -m vcompress --help
python compress.py --version

# 检查视频，预览两遍命令和最终路径
python compress.py -i video.mp4 --target-size 99 --dry-run

# 开始编码，默认生成 video_compressed.mp4
python compress.py -i video.mp4 --target-size 99
```

交互运行时，按 Enter 或输入 `y` 确认，`n` 跳过当前项，`q` 取消剩余任务。脚本、管道和其他没有交互输入的环境请使用 `-y`。**`-y` 只跳过确认。** 替换旧文件还需要显式指定 `--overwrite`。

## 安装与工具发现

安装包含 ffprobe 的 FFmpeg 发行版。普通输出需要 `libx264` 和 `aac`，WebM 需要 `libvpx-vp9` 和 `libopus`。请使用支持 `-progress` 与 `-abort_on empty_output_stream` 的版本。如果 Python 发行版没有附带 tkinter，仍可使用命令行。

| 平台 | 常用安装方式 |
| --- | --- |
| Windows | `winget install Gyan.FFmpeg` 或从 [FFmpeg 下载页](https://ffmpeg.org/download.html) 选择 Windows 构建 |
| macOS | `brew install ffmpeg` |
| Debian / Ubuntu | `sudo apt install ffmpeg`，缺少图形组件时安装 `python3-tk` |

也可以在虚拟环境中执行可编辑安装。安装完成后可在其他目录使用两个命令。

```bash
python -m pip install -e .
vcompress --version
vcompress-gui
```

工具按需发现。程序优先检查显式指定的路径、配套工具所在目录，然后检查 PATH 和常见安装目录（含 Windows WinGet）。每个候选都要通过 `-version` 检查。PATH 中缺少 DLL 或无法运行的版本会被跳过。如果显式指定的工具无法运行，将报告具体路径和原因。

```powershell
# PowerShell 中指定一个包含两项工具的目录
$env:FFMPEG_PATH = 'C:\ffmpeg\bin'

# 也可以分别指定可执行文件
$env:FFMPEG_PATH = 'D:\Video Tools\ffmpeg.exe'
$env:FFPROBE_PATH = 'D:\Video Tools\ffprobe.exe'
```

在 macOS 或 Linux 中可使用 `export FFMPEG_PATH=/opt/ffmpeg/bin`。下面的命令会输出程序实际找到的工具路径。

```bash
python -c "from vcompress.discovery import find_tool; print(find_tool('ffmpeg')); print(find_tool('ffprobe'))"
```

## 图形界面

![Windows 上的 vcompress，文件队列及右侧压缩与输出设置](docs/gui.png)

1. 点击“添加文件”或“添加文件夹”。要遍历子目录，先勾选“含子目录”。程序在后台读取大小、时长、显示分辨率和编码。双击条目查看路径、帧率、音频和诊断信息。
2. 选择压缩模式、速度、音频码率及缩放尺寸。可跟随源文件扩展名，也可指定输出格式。输出目录留空时，各视频保存到各自的源文件夹。
3. 点击“预览计划”检查每个输出路径、编码器、遍数、视频码率与估算大小。CRF 模式无法预估大小。点击“开始压缩”后队列和设置会锁定。
4. 底部显示整个队列的进度，当前行显示单个视频跨遍次的百分比。可随时停止，关闭窗口会先确认取消，再等待子进程退出与临时文件清理。处理结束后可打开输出目录。

快捷键包括 `Ctrl+O` 添加文件、`Delete` 移除选中项、`Enter` 查看条目、`Ctrl+Enter` 开始、`Esc` 停止。

“保存为默认”只保存压缩选项，不记录视频路径、输出目录或覆盖权限。设置文件位于 Windows 的 `%APPDATA%\vcompress\settings.json`、macOS 的 `~/Library/Application Support/vcompress/settings.json`，或 Linux 的 `$XDG_CONFIG_HOME/vcompress/settings.json`（默认在 `~/.config` 下）。

## 命令行用法

下列命令也可以把 `python compress.py` 换成 `python -m vcompress` 或安装后的 `vcompress`。

```bash
# 每个文件的目标为 99 MB，默认两遍
python compress.py -i video.mp4 --target-size 99

# 用质量模式缩小画面并移除音频，写入指定的 MKV 文件
python compress.py -i "家庭 影片.mov" --crf 23 --resize 1280x720 --no-audio -o small.mkv

# 多个输入和通配符，转为 WebM，保存一份新的 JSON 报告
python compress.py -i "clips/*.mp4" intro.mov --bitrate 1500k --format webm -o web/ -y --report web.json

# 递归处理文件夹，已存在的结果跳过
python compress.py -i videos/ -r --crf 25 --format mp4 -o exports/ --skip-existing -y

# 单遍预演。指定单遍只适用于目标大小模式
python compress.py -i video.mp4 --target-size 50 --single-pass --audio-bitrate 96k --dry-run

# 明确允许替换已有输出，成功后才发布
python compress.py -i video.mp4 --crf 21 -o final.mp4 --overwrite -y
```

### 选择模式

| 参数 | 适用情况 | 计算方式 |
| --- | --- | --- |
| `--target-size MB` | 需要接近某个文件大小 | 每个文件单独计算预算。默认两遍，`--single-pass` 可节省时间 |
| `--crf N` | 更关心画质 | 0 到 51 的整数，通常数值越小画质越高。命令行未选模式时使用 CRF 23 |
| `--bitrate RATE` | 已知需要的视频码率 | 支持 `1500k`、`1.5M` 等十进制单位，音频另计 |

三种模式互斥。大小沿用旧版单位，**1 MB = 1,048,576 字节**。目标模式先扣除封装开销，再减去实际要编码的音频码率。无音轨或使用 `--no-audio` 时音频预算为零。普通容器预留 2%，TS 预留 8%，M2TS 和 MTS 预留 10%。视频预算向下取整到 kbps，低于 100 kbps 会拒绝并提示调整目标。无法确定时长时可使用其他两种模式。

目标大小是估计值。短视频、静态画面、可变码率音频和传输流封装都可能让最终大小偏离目标。如果平台有严格的上传上限，请留出余量并检查实际输出。

### 输入、编码和自动化参数

| 参数 | 行为 |
| --- | --- |
| `-i` / `--input` | 一个或多个本地路径、目录或 glob。可重复使用，按参数顺序去重。建议给通配符加引号 |
| `-r` / `--recursive` | 递归扫描目录中的常见视频扩展名。带 `**` 的 glob 本身支持递归 |
| `-o` / `--output` | 单个明确的输入文件可指定输出文件或目录。批量、目录、通配符输入需要目录 |
| `--format EXT` | 指定支持的输出扩展名。若同时指定输出文件名，两者必须一致 |
| `--preset NAME` | `ultrafast`、`fast`、`medium`（默认）、`slow`、`veryslow`。VP9 映射到自身速度参数 |
| `--audio-bitrate RATE` | 音频默认 `128k`，可指定 `96k` 等。单声道 Opus 最高 `256k` |
| `--no-audio` | 不写音轨 |
| `--resize WxH` | 指定宽和高，每边 4 至 16384，奇数向下取偶。默认使用旋转后的显示尺寸并处理奇数边 |
| `--overwrite` / `--skip-existing` | 互斥。前者在成功后替换同名目标，后者跳过已有目标。默认自动编号 |
| `--dry-run` | 读取媒体信息，打印每遍的完整命令与最终路径。不会提问、编码、创建输出目录或两遍日志 |
| `-y` / `--yes` | 跳过逐项确认，非交互式编码需要此选项 |
| `--report PATH` | 向新文件写入 UTF-8 JSON。预演时也可显式请求报告，但报告目录须已存在 |
| `--no-progress` / `-q`、`--quiet` | 前者关闭终端进度。静默模式保留错误、确认提示和预演命令。重定向时默认不刷进度 |
| `-h` / `--help`、`--version` | 显示帮助或版本，无需启动 FFmpeg |

### 输出安全

- 无 `-o` 时，`movie.mp4` 默认写到同目录的 `movie_compressed.mp4`。已存在时依次尝试 `movie_compressed_2.mp4`、`movie_compressed_3.mp4`。显式指定 `final.mp4` 后若重名则尝试 `final_2.mp4`。
- 已有目录、末尾带路径分隔符的路径、没有扩展名的新路径按目录处理。新目录名含点时请加末尾分隔符。指定统一输出目录时会把结果放在同一层，自动区分同名输入。
- 递归扫描时，若已指定的输出目录位于输入目录下，程序会跳过该子目录。在图形界面中可先设置输出目录，再添加文件夹。直接传入的文件、通配符和已选队列仍按显式选择处理。如果源文件和旧结果放在一起，扫描时可能同时选中两者。
- 即使使用 `--overwrite`，也禁止向源文件及指向它的链接写入。同一批次会预留所有输入和已分配的输出名。
- 编码先写入目标目录内的独立临时子目录。正式输出要求每条映射流都有数据包，所有遍次成功且产物非空后才原子发布。失败或取消会清理临时输出和两遍统计。预演显示的临时路径只供本次计划参考，实际执行会分配新的随机路径。
- 在没有覆盖权限时，若编码期间出现同名文件，程序保留它并报告失败或按 `--skip-existing` 跳过。POSIX 系统的无覆盖发布需要文件系统支持硬链接。

### 报告与退出码

报告包含 `version`、`summary` 和有序的 `files`。每项记录输入、输出、状态、错误信息、输入输出字节数和编码参数。成功或预演时 `commands` 保存每遍的完整参数数组。报告含本地路径，分享前请检查。报告路径必须是新文件，即使传了 `--overwrite` 也不会覆盖旧报告。

`summary` 包含 `total`、`ok`、`fail`、`skipped`、`cancelled`、`dry_run` 和 `saved_bytes`。只统计成功项的空间变化，负值表示输出变大。单个文件失败不会中止后续项目。

| 退出码 | 含义 |
| --- | --- |
| 0 | 成功、按策略跳过，或预演成功 |
| 1 | 未匹配到输入、探测、编码或文件操作失败 |
| 2 | 参数错误，或非交互环境缺少确认选项 |
| 130 | 用户取消或按下 Ctrl+C |

## 容器与限制

| 输出扩展名 | 视频 / 音频 | 封装处理 |
| --- | --- | --- |
| `mp4`、`mov`、`m4v` | H.264 / AAC | 启用 `+faststart`。M4V 使用 MP4 封装 |
| `mkv`、`flv` | H.264 / AAC | 分别使用 Matroska、FLV |
| `webm` | VP9 / Opus | 使用独立的 VP9 质量与速度选项 |
| `ts`、`m2ts`、`mts` | H.264 / AAC | MPEG-TS，后两者使用 M2TS 模式 |

默认沿用输入扩展名。AVI、WMV 等文件可作为输入，输出请用 `--format mp4` 等受支持的格式。程序只选一条非封面视频流和至多一条音轨，优先使用默认流。不保留附加音轨、字幕或章节，原文件的元数据也可能丢失。多声道音频混为双声道，视频统一输出 8 位 `yuv420p`，不适用于需要保留 HDR、透明通道或无损归档的场景。

## Python 接口与兼容性

```python
from vcompress import CompressConfig, plan_jobs, run_batch

config = CompressConfig("crf", crf=23, out_format="mp4", skip_existing=True)
jobs = plan_jobs(config, ["clips/*.mov"], "out/")
batch = run_batch(config, jobs, on_progress=lambda i, pct, text: print(i, pct, text))
print(batch.summary)
```

Python 服务默认不读终端。可传入 `threading.Event` 作为 `stop_event`，调用 `set()` 请求停止。逐项回调的索引从 0 开始。旧的 `import compress`、`VideoInfo`、`CompressConfig`、`compress_single`、`compress_batch` 及命令构建函数仍可使用。旧代码需注意默认重名策略已改为自动编号。

## 开发与测试

```bash
python -m compileall -q vcompress tests compress.py compress_gui.py
python -m unittest discover -s tests -v
python -m vcompress.gui --smoke-test
```

`tests/` 使用标准库 unittest。集成测试在临时目录生成短视频并回读结果，缺少 FFmpeg、ffprobe 或所需编码器时跳过相关用例。无图形显示时跳过窗口测试，设置、队列事件和预览逻辑仍可测试。GitHub Actions 在 Ubuntu 与 Windows 上安装 FFmpeg 并运行测试，Ubuntu 使用虚拟显示器。

核心代码位于 `vcompress/`。`paths` 和 `planning` 负责路径与预算，`media` 负责探测，`commands`、`engine` 和 `service` 负责构建命令与调度。`cli` 与 `gui` 提供两种入口。更多细节见[架构与测试说明](docs/ARCHITECTURE.md)和[更新记录](CHANGELOG.md)。
