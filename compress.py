#!/usr/bin/env python3
"""v1 脚本与 Python 调用的兼容入口。新代码可以直接使用 vcompress。"""

import sys
import threading

from vcompress import __version__
from vcompress.cli import console_batch, main, print_result
from vcompress.commands import build_ffmpeg_cmd
from vcompress.discovery import find_tool, legacy_tool
from vcompress.errors import Cancelled, EncodeError, ToolError
from vcompress.media import parse_time as _parse_time
from vcompress.media import probe
from vcompress.models import CompressConfig, VideoInfo
from vcompress.paths import plan_jobs
from vcompress.planning import (
    _audio_bps_for_size,
    _out_ext,
    _parse_bitrate,
    calc_video_bitrate,
    normalize_resize,
)
from vcompress.progress import ProgressCallback
from vcompress.service import run_job

__all__ = [
    "FFMPEG", "FFPROBE", "FFMPEG_FOUND", "__version__", "probe", "calc_video_bitrate",
    "compress_single", "compress_batch", "normalize_resize", "_parse_bitrate",
    "_audio_bps_for_size", "_out_ext", "_parse_time", "build_ffmpeg_cmd",
    "VideoInfo", "CompressConfig", "main",
]


def __getattr__(name: str) -> str | bool:
    """保持路径常量的旧用法，仅在真正读取常量时检查工具。"""
    if name in ("FFMPEG", "FFPROBE"):
        return legacy_tool(name.lower())
    if name == "FFMPEG_FOUND":
        try:
            find_tool("ffmpeg")
            find_tool("ffprobe")
        except ToolError:
            return False
        return True
    raise AttributeError(name)


def compress_single(
    cfg: CompressConfig,
    in_path: str,
    out_path: str,
    progress_cb: ProgressCallback | None = None,
    quiet: bool = False,
    stop_event: threading.Event | None = None,
) -> bool:
    """成功、预览或按设置跳过返回 True，编码失败或停止返回 False。"""
    if stop_event is not None and stop_event.is_set():
        return False
    job, = plan_jobs(cfg, [in_path], out_path, directory=False, literal_inputs=True)

    def progress(percent: float | None, text: str) -> None:
        if progress_cb:
            progress_cb(percent, text)
        elif not quiet and sys.stdout is not None and sys.stdout.isatty():
            label = f"{percent:5.1f}%" if percent is not None else ""
            print(f"\r{label}  {text}    ", end="", flush=True)

    try:
        result = run_job(cfg, job, progress_cb=progress, stop_event=stop_event)
    except Cancelled:
        return False
    except (EncodeError, OSError) as exc:
        if not quiet:
            print(f"压缩失败：{exc}", file=sys.stderr)
        return False
    if not quiet and sys.stdout is not None and sys.stdout.isatty():
        print()
    print_result(result, quiet)
    return True


def compress_batch(cfg: CompressConfig, patterns: list[str], out_dir: str) -> dict:
    """沿用 v1 的三个返回键和预览计数，详细统计见 vcompress.run_batch。"""
    jobs = plan_jobs(cfg, patterns, out_dir, directory=True)
    summary = console_batch(cfg, jobs).summary
    return {
        "total": summary["total"],
        "ok": summary["ok"] + summary["dry_run"],
        "fail": summary["fail"],
    }


if __name__ == "__main__":
    raise SystemExit(main())
