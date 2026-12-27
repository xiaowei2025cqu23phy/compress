"""把已校验的编码计划翻译成参数列表，全程不使用 shell 执行命令。"""

import os
import shlex
import subprocess
from pathlib import Path

from .discovery import legacy_tool
from .models import CompressConfig, VideoInfo
from .paths import protect_source
from .planning import EncodingPlan, make_plan

# VP9 使用自己的速度参数，保留界面上的五档预设。
_VP9_SPEED = {"ultrafast": "5", "fast": "4", "medium": "3", "slow": "2", "veryslow": "0"}


def command_for(
    plan: EncodingPlan,
    executable: str,
    destination: Path,
    pass_no: int | None = None,
    passlog: Path | None = None,
) -> list[str]:
    cfg, info, container = plan.config, plan.info, plan.container
    if pass_no is not None:
        if plan.passes != 2 or pass_no not in (1, 2) or not passlog:
            raise ValueError("两遍编码需要目标大小模式、遍次 1 或 2 以及统计文件路径")
    cmd = [
        executable, "-nostdin", "-hide_banner", "-loglevel", "warning", "-xerror",
        "-progress", "pipe:1", "-nostats", "-y" if pass_no == 1 else "-n",
    ]
    if pass_no != 1:
        # 空容器也有文件头。只在正式输出时要求每条映射流都有数据包。
        cmd += ["-abort_on", "empty_output_stream"]
    cmd += [
        "-protocol_whitelist", "file", "-i", str(Path(info.path).absolute()),
        "-map", f"0:{info.video_index}" if info.video_index is not None else "0:V:0",
    ]
    audio = pass_no != 1 and bool(plan.audio_bps)
    if audio:
        cmd += ["-map", f"0:{info.audio_index}" if info.audio_index is not None else "0:a:0?"]
    cmd += ["-map_metadata", "-1", "-map_chapters", "-1", "-sn", "-dn", "-c:v", container.video]
    if container.video == "libx264":
        cmd += ["-preset", cfg.preset]
    else:
        cmd += ["-deadline", "good", "-cpu-used", _VP9_SPEED[cfg.preset]]
    if cfg.mode == "crf":
        cmd += ["-crf", str(cfg.crf)]
        if container.video == "libvpx-vp9":
            cmd += ["-b:v", "0"]
    else:
        cmd += ["-b:v", plan.video_bitrate]
    if pass_no is not None:
        cmd += ["-pass", str(pass_no), "-passlogfile", str(passlog)]
    if plan.resize:
        cmd += ["-vf", "scale=" + plan.resize.replace("x", ":")]
    cmd += ["-pix_fmt", "yuv420p"]
    if audio:
        cmd += ["-c:a", container.audio, "-b:a", cfg.audio_bitrate]
        if info.audio_channels > 2:
            cmd += ["-ac", "2"]
    else:
        cmd += ["-an"]
    if pass_no == 1:
        return cmd + ["-f", "null", os.devnull]
    if container.faststart:
        cmd += ["-movflags", "+faststart"]
    if plan.ext in ("mts", "m2ts"):
        cmd += ["-mpegts_m2ts_mode", "1"]
    return cmd + ["-f", container.muxer, str(destination)]


def build_ffmpeg_cmd(
    cfg: CompressConfig,
    info: VideoInfo,
    out_path: str,
    pass_no: int | None = None,
    passlog: str | None = None,
) -> list[str]:
    """v1 接口，仅生成命令。安全写入和两遍调度由编码引擎负责。"""
    protect_source(Path(info.path), Path(out_path))
    plan = make_plan(cfg, info, out_path)
    return command_for(
        plan, legacy_tool("ffmpeg"), plan.output, pass_no, Path(passlog) if passlog else None
    )


def format_command(args: list[str]) -> str:
    """使用当前平台的参数引用规则显示命令，JSON 报告另存原始参数数组。"""
    return subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)
