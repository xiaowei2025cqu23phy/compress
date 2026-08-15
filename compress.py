#!/usr/bin/env python3
"""
视频压缩工具 — 基于 ffmpeg，保持格式/分辨率，支持三种压缩模式。

模式:
  target_size  目标大小 (MB)。默认两遍编码，精确命中目标文件大小
  crf          恒定质量 (0-51，越小越清晰，常用 18-28)
  bitrate      指定视频码率 (如 1500k, 2M)

输出容器自动选择兼容的编码器 (如 webm → VP9/Opus，wmv → 音频直拷)，
mp4/mov 等容器自动添加 +faststart 便于网页播放。
"""

import argparse
import glob
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

__version__ = "1.1.0"

# ── ffmpeg 路径 ──────────────────────────────────────────────

def _find_ffmpeg_dir() -> Path | None:
    """Locate ffmpeg installation directory. Multi-platform."""
    env_ffmpeg = os.environ.get("FFMPEG_PATH")
    if env_ffmpeg:
        p = Path(env_ffmpeg)
        exe = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
        if p.is_file():
            return p.parent
        if (p / exe).is_file():
            return p

    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        return Path(ffmpeg_bin).parent

    if sys.platform == "win32":
        try:
            pkg = Path(os.environ["LOCALAPPDATA"]) / "Microsoft/WinGet/Packages"
            candidates = sorted(pkg.glob("Gyan.FFmpeg_*"), reverse=True)
            if candidates:
                bins = sorted(candidates[0].glob("ffmpeg-*/bin"))
                if bins:
                    return bins[0]
        except Exception:
            pass
        for base in [
            Path("C:/ffmpeg/bin"),
            Path(os.environ.get("ProgramFiles", "C:/Program Files"), "ffmpeg/bin"),
            Path(os.environ.get("USERPROFILE", ""), "scoop/apps/ffmpeg/current/bin"),
        ]:
            try:
                if (base / "ffmpeg.exe").exists():
                    return base
            except Exception:
                pass
    elif sys.platform == "darwin":
        for base in [
            Path("/usr/local/opt/ffmpeg/bin"),
            Path("/opt/homebrew/opt/ffmpeg/bin"),
            Path("/opt/local/bin"),
        ]:
            if (base / "ffmpeg").exists():
                return base
    else:
        for base in [Path("/usr/bin"), Path("/usr/local/bin")]:
            if (base / "ffmpeg").exists():
                return base
    return None


_FFMPEG_DIR = _find_ffmpeg_dir()
FFMPEG_FOUND = _FFMPEG_DIR is not None

if FFMPEG_FOUND:
    _stem = str(_FFMPEG_DIR)
    FFMPEG  = os.path.join(_stem, "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
    FFPROBE = os.path.join(_stem, "ffprobe.exe" if sys.platform == "win32" else "ffprobe")
else:
    _msg = (
        "\n❌ 未找到 ffmpeg！请先安装：\n"
        "   Windows:  winget install ffmpeg\n"
        "            或 https://ffmpeg.org/download.html\n"
        "   macOS:    brew install ffmpeg\n"
        "   Linux:    sudo apt install ffmpeg  (Debian/Ubuntu)\n"
        "            sudo dnf install ffmpeg   (Fedora)\n"
        "\n安装后重启终端，或将 ffmpeg 所在目录写入环境变量 FFMPEG_PATH。\n"
    )
    FFMPEG  = "ffmpeg"
    FFPROBE = "ffprobe"
    print(_msg, file=sys.stderr)


# ── 数据结构 ─────────────────────────────────────────────────
@dataclass
class VideoInfo:
    path: str
    size_bytes: int
    duration: float
    width: int
    height: int
    video_codec: str
    audio_codec: str
    bit_rate: int
    audio_bps: int = 0
    container: str = ""

    @property
    def size_mb(self) -> float:
        return self.size_bytes / 1024 / 1024

    @property
    def duration_str(self) -> str:
        total = int(self.duration)
        h, rem = divmod(total, 3600)
        m, s = divmod(rem, 60)
        if h:
            return f"{h}:{m:02d}:{s:02d}"
        return f"{m}:{s:02d}"


@dataclass
class CompressConfig:
    mode: str
    target_mb: float = 0
    crf: int = 23
    video_bitrate: str = ""
    preset: str = "medium"
    audio_bitrate: str = "128k"
    no_audio: bool = False
    resize: str = ""
    out_format: str = ""
    dry_run: bool = False
    yes: bool = False
    two_pass: bool = True


# ── 参数解析与校验 ───────────────────────────────────────────
_BITRATE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kKmMgG]?)\s*$")
_UNITS = {"": 1, "k": 1_000, "m": 1_000_000, "g": 1_000_000_000}


def _parse_bitrate(s: str) -> int:
    """'128k' -> 128000, '1.5M' -> 1500000, '800' -> 800。非法输入抛 ValueError。"""
    m = _BITRATE_RE.match(s or "")
    if not m:
        raise ValueError(f"无效的码率: {s!r} (例如 128k, 1500k, 2M)")
    return int(float(m.group(1)) * _UNITS[m.group(2).lower()])


def _valid_bitrate_str(s: str) -> str:
    if not _BITRATE_RE.match(s or ""):
        raise argparse.ArgumentTypeError(f"无效码率: {s!r} (例如 128k, 1500k, 2M)")
    return s


_RESIZE_RE = re.compile(r"^\s*(\d{1,5})\s*[xX×]\s*(\d{1,5})\s*$")


def normalize_resize(s: str | None) -> str:
    """校验并规范化缩放参数 'WxH'，奇数尺寸向下取偶 (H.264 要求)。返回 '' 表示不缩放。"""
    s = (s or "").strip()
    if not s:
        return ""
    m = _RESIZE_RE.match(s)
    if not m:
        raise ValueError(f"无效的缩放参数: {s!r} (应为 WxH，例如 1920x1080)")
    w, h = int(m.group(1)), int(m.group(2))
    if w < 4 or h < 4:
        raise ValueError("缩放尺寸每边至少为 4 像素")
    if w % 2:
        w -= 1
    if h % 2:
        h -= 1
    return f"{w}x{h}"


def _check_crf(value: str) -> int:
    try:
        crf = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(f"CRF 必须是整数，收到: {value!r}")
    if not 0 <= crf <= 51:
        raise argparse.ArgumentTypeError("CRF 必须在 0-51 之间")
    return crf


def _num(v, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _int(v, default: int = 0) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


# ── FFprobe 信息获取 ─────────────────────────────────────────
def probe(path: str) -> VideoInfo:
    args = [
        FFPROBE, "-v", "quiet", "-print_format", "json",
        "-show_format", "-show_streams", path,
    ]
    try:
        r = subprocess.run(args, capture_output=True, text=True, check=True,
                           encoding="utf-8", errors="replace")
    except subprocess.CalledProcessError as e:
        raise RuntimeError(
            f"无法读取视频信息: {e.stderr.strip() or 'ffprobe 执行失败'}") from e

    try:
        data = json.loads(r.stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"ffprobe 输出解析失败: {e}") from e

    v_stream = None
    a_stream = None
    for s in data.get("streams", []):
        if s.get("codec_type") == "video" and v_stream is None:
            v_stream = s
        elif s.get("codec_type") == "audio" and a_stream is None:
            a_stream = s

    if v_stream is None:
        raise RuntimeError("该文件中未找到视频流，无法压缩")

    fmt = data.get("format", {})
    return VideoInfo(
        path=path,
        size_bytes=_int(fmt.get("size")),
        duration=_num(fmt.get("duration")),
        width=_int(v_stream.get("width")),
        height=_int(v_stream.get("height")),
        video_codec=v_stream.get("codec_name", "") or "",
        audio_codec=a_stream.get("codec_name", "") if a_stream else "",
        bit_rate=_int(fmt.get("bit_rate")),
        audio_bps=_int(a_stream.get("bit_rate")) if a_stream else 0,
        container=Path(path).suffix.lstrip(".").lower(),
    )


# ── 码率计算 ─────────────────────────────────────────────────
def calc_video_bitrate(info: VideoInfo, target_mb: float, audio_bps: int) -> str:
    """按目标大小 + 音频开销计算视频码率 (bps -> 'Nk')。"""
    if target_mb <= 0:
        raise ValueError("目标大小必须大于 0 MB")
    if info.duration <= 0:
        raise ValueError("无法获取视频时长，无法使用目标大小模式")
    target_bytes = target_mb * 1024 * 1024
    usable = target_bytes * 0.98  # 预留容器/复用开销
    audio_total = audio_bps * info.duration / 8
    video_bytes = usable - audio_total
    if video_bytes <= 0:
        raise ValueError(
            f"音频开销 ({audio_total / 1024 / 1024:.1f} MB) 已接近目标大小，"
            f"请增大目标或降低音频码率")
    video_bps = max(100_000, int(video_bytes * 8 / info.duration))
    return f"{video_bps // 1000}k"


# ── 容器感知的编码器/封装选择 ────────────────────────────────
_FASTSTART_EXTS = {"mp4", "mov", "m4v", "3gp", "3g2", "f4v"}


def _out_ext(cfg: CompressConfig, info: VideoInfo, out_path: str) -> str:
    if cfg.out_format:
        return cfg.out_format.lower().lstrip(".")
    return os.path.splitext(out_path)[1].lstrip(".").lower() or info.container


def _video_codec(ext: str) -> str:
    return "libvpx-vp9" if ext == "webm" else "libx264"


def _audio_action(cfg: CompressConfig, info: VideoInfo, ext: str) -> str:
    """音频策略: 'none' | 'copy' | 编码器名 (aac/libopus)。"""
    if cfg.no_audio or not info.audio_codec:
        return "none"
    if ext == "webm":
        return "copy" if info.audio_codec in ("opus", "vorbis") else "libopus"
    if ext in ("wmv", "asf", "mpg", "mpeg", "vob", "mxf", "ogv", "flac", "rmvb"):
        return "copy"  # 容器不兼容 aac，直拷原音频最稳妥
    return "aac"


def _audio_bps_for_size(cfg: CompressConfig, info: VideoInfo, ext: str) -> int:
    """目标大小模式下用于估算的音频码率 (bps)。"""
    action = _audio_action(cfg, info, ext)
    if action == "none":
        return 0
    if action == "copy":
        return info.audio_bps or _parse_bitrate(cfg.audio_bitrate)
    return _parse_bitrate(cfg.audio_bitrate)


# ── 命令构建 ─────────────────────────────────────────────────
def _video_enc_args(vcodec: str, cfg: CompressConfig, bitrate_arg: str,
                    pass_no: int | None, passlog: str | None) -> list[str]:
    args = ["-c:v", vcodec]
    if vcodec == "libx264":
        args += ["-preset", cfg.preset]
        if cfg.mode == "crf":
            args += ["-crf", str(cfg.crf)]
        elif cfg.mode == "bitrate":
            args += ["-b:v", cfg.video_bitrate]
        else:  # target_size
            args += ["-b:v", bitrate_arg]
            if pass_no:
                args += ["-pass", str(pass_no), "-passlogfile", passlog]
    else:  # libvpx-vp9 (webm)
        args += ["-deadline", "good", "-cpu-used", "4"]
        if cfg.mode == "crf":
            args += ["-crf", str(cfg.crf), "-b:v", "0"]
        elif cfg.mode == "bitrate":
            args += ["-b:v", cfg.video_bitrate]
        else:
            args += ["-b:v", bitrate_arg]
            if pass_no:
                args += ["-pass", str(pass_no), "-passlogfile", passlog]
    return args


def build_ffmpeg_cmd(cfg: CompressConfig, info: VideoInfo, out_path: str,
                     pass_no: int | None = None, passlog: str | None = None) -> list[str]:
    """构建 ffmpeg 命令。pass_no=1 返回两遍编码的第一遍 (写统计信息，不产出视频)。"""
    ext = _out_ext(cfg, info, out_path)
    vcodec = _video_codec(ext)
    cmd = [FFMPEG, "-y", "-hide_banner", "-i", info.path]

    if cfg.mode == "target_size":
        audio_bps = _audio_bps_for_size(cfg, info, ext)
        vbr = calc_video_bitrate(info, cfg.target_mb, audio_bps)
        if pass_no == 1:
            cmd += _video_enc_args(vcodec, cfg, vbr, 1, passlog)
            if cfg.resize:
                cmd += ["-vf", f"scale={cfg.resize}"]
            cmd += ["-pix_fmt", "yuv420p", "-an", "-f", "null", os.devnull]
            return cmd
        cmd += _video_enc_args(vcodec, cfg, vbr, pass_no, passlog)
    elif cfg.mode == "crf":
        cmd += _video_enc_args(vcodec, cfg, "", None, None)
    elif cfg.mode == "bitrate":
        cmd += _video_enc_args(vcodec, cfg, cfg.video_bitrate, None, None)

    if cfg.resize:
        cmd += ["-vf", f"scale={cfg.resize}"]
    cmd += ["-pix_fmt", "yuv420p"]  # 保证播放器兼容性 (10bit 源也转为 8bit yuv420p)

    action = _audio_action(cfg, info, ext)
    if action == "none":
        cmd += ["-an"]
    elif action == "copy":
        cmd += ["-c:a", "copy"]
    else:
        cmd += ["-c:a", action, "-b:a", cfg.audio_bitrate]

    if ext in _FASTSTART_EXTS:
        cmd += ["-movflags", "+faststart"]
    cmd += [out_path]
    return cmd


# ── 进度解析 ─────────────────────────────────────────────────
_PROGRESS_RE = re.compile(r"time=(\S+)\s+.*?speed=\s*(\S+)")


def _parse_progress(line: str) -> tuple[str, str] | None:
    if "time=" not in line:
        return None
    m = _PROGRESS_RE.search(line)
    if m:
        return (m.group(1), m.group(2))
    return None


def _parse_time(s: str) -> float:
    """'hh:mm:ss.xx' / 'mm:ss.xx' / 'ss.xx' -> 秒数。"""
    parts = s.split(":")
    try:
        if len(parts) == 3:
            h, m, sec = parts
            return int(h) * 3600 + int(m) * 60 + float(sec)
        if len(parts) == 2:
            m, sec = parts
            return int(m) * 60 + float(sec)
        return float(s)
    except ValueError:
        return 0.0


# ── ffmpeg 执行 ──────────────────────────────────────────────
def _run_ffmpeg(cmd: list[str], info: VideoInfo, passes: int, pass_no: int,
                progress_cb, stop_event) -> int:
    """执行单遍 ffmpeg 并解析进度。progress_cb(pct_or_None, text)；stop_event 置位即终止。返回退出码。"""
    try:
        proc = subprocess.Popen(cmd, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                text=True, encoding="utf-8", errors="replace")
    except OSError as e:
        print(f"  ❌ 无法启动 ffmpeg: {e}", file=sys.stderr)
        return 1

    total_dur = info.duration
    try:
        for line in proc.stderr:
            if stop_event is not None and stop_event.is_set():
                proc.terminate()
                break
            line = line.strip()
            if not line:
                continue
            p = _parse_progress(line)
            if not p:
                continue
            text = f"time={p[0]} speed={p[1]}"
            pct = None
            if total_dur > 0:
                t = _parse_time(p[0])
                pct = min(100.0, t / total_dur * 100)
                if passes > 1:
                    pct = ((pass_no - 1) * 100.0 + pct) / passes
            if progress_cb:
                progress_cb(pct, text)
            else:
                sys.stdout.write(f"\r  {text}" + " " * 10)
                sys.stdout.flush()
    finally:
        try:
            proc.wait()
        except Exception:
            pass
    return proc.returncode


# ── 单文件压缩 ───────────────────────────────────────────────
def compress_single(cfg: CompressConfig, in_path: str, out_path: str,
                    progress_cb=None, quiet: bool = False, stop_event=None) -> bool:
    """压缩单个文件。

    成功返回 True；编码失败返回 False。
    参数/探测错误 (ValueError/RuntimeError) 抛给调用方处理。
    progress_cb(pct_or_None, text) 用于进度回调；stop_event 置位时终止编码。
    """
    info = probe(in_path)
    passes = 2 if (cfg.mode == "target_size" and cfg.two_pass) else 1

    if not quiet:
        print(f"\n{'=' * 60}")
        print(f"  输入: {info.path}")
        print(f"  大小: {info.size_mb:.1f} MB | 时长: {info.duration_str}")
        print(f"  分辨率: {info.width}x{info.height} | 编码: {info.video_codec}")
        mode_desc = {
            "target_size": f"目标大小 {cfg.target_mb:g} MB ({'两遍' if passes == 2 else '单遍'})",
            "crf": f"CRF {cfg.crf}",
            "bitrate": f"码率 {cfg.video_bitrate}",
        }[cfg.mode]
        audio_desc = "无" if cfg.no_audio else cfg.audio_bitrate
        print(f"  模式: {mode_desc} | 预设: {cfg.preset} | 音频: {audio_desc}")
        if cfg.resize:
            print(f"  缩放: {cfg.resize}")
        print(f"  输出: {out_path}")

    if cfg.dry_run:
        tmpdir = tempfile.mkdtemp(prefix="cmp_dryrun_")
        try:
            for p in range(1, passes + 1):
                passlog = os.path.join(tmpdir, "passlog") if passes > 1 else None
                cmd = build_ffmpeg_cmd(cfg, info, out_path,
                                       pass_no=p if passes > 1 else None, passlog=passlog)
                tag = f"[pass {p}] " if passes > 1 else ""
                print(f"  [dry-run] {tag}{' '.join(shlex.quote(a) for a in cmd)}")
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        return True

    tmpdir = None
    try:
        for p in range(1, passes + 1):
            if passes > 1:
                if tmpdir is None:
                    tmpdir = tempfile.mkdtemp(prefix="cmp_pass_")
                passlog = os.path.join(tmpdir, "passlog")
            else:
                passlog = None
            if not quiet:
                label = f"  [Pass {p}/{passes}] 编码中..." if passes > 1 else "  编码中..."
                print(label, flush=True)
            cmd = build_ffmpeg_cmd(cfg, info, out_path,
                                   pass_no=p if passes > 1 else None, passlog=passlog)
            code = _run_ffmpeg(cmd, info, passes, p, progress_cb, stop_event)
            if code != 0:
                if stop_event is not None and stop_event.is_set():
                    return False  # 用户主动停止
                print(f"  ❌ 编码失败 (pass {p}, ffmpeg 退出码 {code})", file=sys.stderr)
                return False
        if not os.path.isfile(out_path):
            print("  ❌ 压缩失败: 未生成输出文件", file=sys.stderr)
            return False
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)

    out_size = os.path.getsize(out_path)
    out_mb = out_size / 1024 / 1024
    saved = info.size_bytes - out_size
    pct = saved / info.size_bytes * 100 if info.size_bytes else 0
    if not quiet:
        print(f"  完成: {info.size_mb:.1f}MB -> {out_mb:.1f}MB (节省 {pct:.0f}%)")
    return True


# ── 批量压缩 ─────────────────────────────────────────────────
def compress_batch(cfg: CompressConfig, patterns: list[str], out_dir: str) -> dict:
    files = []
    for pat in patterns:
        matched = sorted(glob.glob(pat, recursive=True))
        if not matched:
            print(f"⚠ 未匹配到文件: '{pat}'")
        files.extend(matched)

    files = sorted({f for f in files if os.path.isfile(f)})
    if not files:
        print("❌ 没有找到任何输入文件")
        return {"total": 0, "ok": 0, "fail": 0}

    print(f"\n找到 {len(files)} 个文件")
    total_ok = 0
    total_fail = 0
    total_saved = 0

    for i, f in enumerate(files, 1):
        name = os.path.splitext(os.path.basename(f))[0]
        ext = cfg.out_format or os.path.splitext(f)[1].lstrip(".")
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
            out = os.path.join(out_dir, f"{name}_compressed.{ext}")
        else:
            out = os.path.join(os.path.dirname(f), f"{name}_compressed.{ext}")

        if not cfg.yes and not cfg.dry_run:
            ans = input(f"\n[{i}/{len(files)}] 压缩 '{name}'? [Y/n/q]: ").strip().lower()
            if ans == "q":
                break
            if ans and ans != "y":
                print("  跳过")
                continue

        try:
            ok = compress_single(cfg, f, out)
        except (ValueError, RuntimeError) as e:
            print(f"  ❌ {e}")
            ok = False
        if ok:
            total_ok += 1
            if not cfg.dry_run:
                orig = os.path.getsize(f)
                new = os.path.getsize(out)
                total_saved += orig - new
        else:
            total_fail += 1

    print(f"\n{'=' * 60}")
    print(f"  总计: {total_ok} 成功 / {total_fail} 失败 / {len(files)} 个文件")
    if total_saved:
        print(f"  共节省: {total_saved / 1024 / 1024:.1f} MB")
    return {"total": len(files), "ok": total_ok, "fail": total_fail}


# ── CLI ──────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(
        description="视频压缩工具 — 保持格式/分辨率，基于 ffmpeg",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python compress.py -i qm.mp4 --target-size 99
  python compress.py -i video.mp4 --crf 23
  python compress.py -i video.mp4 --bitrate 1500k
  python compress.py -i "*.mp4" --target-size 50
  python compress.py -i video.mp4 --target-size 100 --dry-run
  python compress.py -i video.mp4 --resize 1280x720 --format mkv
        """,
    )

    parser.add_argument("-i", "--input", required=True, nargs="+",
                        help="输入文件 (支持 glob: *.mp4)")
    parser.add_argument("-o", "--output", default="",
                        help="输出文件路径 (单文件), 或输出目录 (批量/目录)")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    group = parser.add_mutually_exclusive_group()
    group.add_argument("--target-size", type=float, metavar="MB",
                       help="目标文件大小 (MB, 默认两遍编码精确命中)")
    group.add_argument("--crf", type=_check_crf, metavar="N",
                       help="CRF 质量值 (0-51, 越小越清晰, 常用 18-28)")
    group.add_argument("--bitrate", type=_valid_bitrate_str, metavar="RATE",
                       help="视频码率 (如 1500k, 2M)")

    parser.add_argument("--preset", default="medium",
                        choices=["ultrafast", "fast", "medium", "slow", "veryslow"],
                        help="编码速度预设 (默认 medium)")
    parser.add_argument("--audio-bitrate", default="128k", type=_valid_bitrate_str,
                        metavar="RATE", help="音频码率 (默认 128k)")
    parser.add_argument("--no-audio", action="store_true", help="移除音频")
    parser.add_argument("--resize", type=normalize_resize, metavar="WxH",
                        help="缩放输出 (如 1920x1080, 奇数尺寸自动取偶)")
    parser.add_argument("--format", dest="out_format", metavar="EXT",
                        help="强制输出格式 (如 mp4, mkv, webm)")
    parser.add_argument("--single-pass", action="store_true",
                        help="目标大小模式使用单遍编码 (更快但大小不精确)")
    parser.add_argument("--dry-run", action="store_true", help="仅预览命令，不编码")
    parser.add_argument("--yes", "-y", action="store_true", help="跳过确认 (批量)")

    args = parser.parse_args()

    if args.target_size is not None:
        if args.target_size <= 0:
            parser.error("--target-size 必须大于 0")
        mode = "target_size"
    elif args.crf is not None:
        mode = "crf"
    elif args.bitrate:
        mode = "bitrate"
    else:
        mode = "crf"
        args.crf = 23

    cfg = CompressConfig(
        mode=mode,
        target_mb=args.target_size or 0,
        crf=args.crf if args.crf is not None else 23,
        video_bitrate=args.bitrate or "",
        preset=args.preset,
        audio_bitrate=args.audio_bitrate,
        no_audio=args.no_audio,
        resize=args.resize or "",
        out_format=(args.out_format or "").lower(),
        dry_run=args.dry_run,
        yes=args.yes,
        two_pass=not args.single_pass,
    )

    try:
        inputs = args.input
        is_single = len(inputs) == 1 and os.path.isfile(inputs[0])

        if is_single:
            in_path = inputs[0]
            out_path = args.output
            if out_path and os.path.isdir(out_path):
                name, ext = os.path.splitext(os.path.basename(in_path))
                ext = f".{cfg.out_format}" if cfg.out_format else ext
                out_path = os.path.join(out_path, f"{name}_compressed{ext}")
            elif not out_path:
                name, ext = os.path.splitext(os.path.basename(in_path))
                ext = f".{cfg.out_format}" if cfg.out_format else ext
                out_path = os.path.join(os.path.dirname(in_path), f"{name}_compressed{ext}")
            compress_single(cfg, in_path, out_path)
        else:
            compress_batch(cfg, inputs, args.output)
    except (ValueError, RuntimeError) as e:
        print(f"❌ {e}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\n已取消", file=sys.stderr)
        sys.exit(130)


if __name__ == "__main__":
    main()
