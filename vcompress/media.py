"""探测本地媒体并选择将要实际编码的流。"""

import json
import math
import os
import subprocess
import threading
from pathlib import Path

from .discovery import find_tool
from .errors import ProbeError
from .models import VideoInfo
from .process import capture


def number(value: object) -> float:
    """ffprobe 常用 N/A 表示未知值。禁止 NaN 或无穷大参与后面的运算。"""
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return result if math.isfinite(result) else 0.0


def parse_time(value: str) -> float:
    """解析时长标签和 FFmpeg 的 out_time，单位为秒。"""
    if value.lstrip().startswith("-"):
        return 0.0
    parts = value.strip().split(":")
    if not 1 <= len(parts) <= 3:
        return 0.0
    try:
        total = 0.0
        for part in parts:
            amount = float(part)
            if amount < 0:
                return 0.0
            total = total * 60 + amount
        return number(total)
    except ValueError:
        return 0.0


def _ratio(value: object) -> float:
    a, separator, b = str(value).partition("/")
    denominator = number(b) if separator else 1.0
    return max(0.0, number(number(a) / denominator)) if denominator > 0 else 0.0


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _stream(streams: list, kind: str) -> tuple[int | None, dict]:
    """优先默认流，无标记时选第一个。保留绝对索引供 -map 使用。"""
    first = (None, {})
    for position, stream in enumerate(streams):
        if not isinstance(stream, dict) or stream.get("codec_type") != kind:
            continue
        disposition = _object(stream.get("disposition"))
        if kind == "video" and number(disposition.get("attached_pic")):
            continue
        try:
            index = int(stream.get("index"))
        except (TypeError, ValueError, OverflowError):
            index = position
        candidate = (index if index >= 0 else position, stream)
        if number(disposition.get("default")):
            return candidate
        if first[0] is None:
            first = candidate
    return first


def _duration(stream: dict, fps: float = 0) -> float:
    seconds = number(stream.get("duration"))
    if seconds > 0:
        return seconds
    ticks = number(stream.get("duration_ts"))
    seconds = number(ticks * _ratio(stream.get("time_base")))
    if seconds > 0:
        return seconds
    for key, value in _object(stream.get("tags")).items():
        if str(key).upper().startswith("DURATION"):
            seconds = parse_time(str(value))
            if seconds > 0:
                return seconds
    if fps > 0:
        return max(0.0, number(number(stream.get("nb_frames")) / fps))
    return 0.0


def _rotation(video: dict) -> int:
    value = _object(video.get("tags")).get("rotate")
    side_data = video.get("side_data_list")
    if isinstance(side_data, list):
        for item in side_data:
            if isinstance(item, dict) and "rotation" in item:
                value = item["rotation"]
                break
    return round(number(value)) % 360


def parse_probe(data: str | dict, path: str | Path) -> VideoInfo:
    """解析 JSON。未知时长保留为 0，仍可使用 CRF 或指定码率。"""
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError as exc:
            raise ProbeError(f"ffprobe 输出不是有效的 JSON：{exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("streams"), list):
        raise ProbeError("ffprobe 输出缺少有效的流信息")

    video_index, video = _stream(data["streams"], "video")
    if video_index is None:
        raise ProbeError("未找到可编码的视频流（已排除封面图）")
    audio_index, audio = _stream(data["streams"], "audio")
    fmt = _object(data.get("format"))
    fps = _ratio(video.get("avg_frame_rate")) or _ratio(video.get("r_frame_rate"))
    duration = _duration(fmt) or _duration(video, fps) or _duration(audio)
    size = int(number(fmt.get("size")))
    if size <= 0:
        try:
            size = Path(path).stat().st_size
        except OSError as exc:
            raise ProbeError(f"无法读取文件大小：{exc}") from exc
    bit_rate = int(number(fmt.get("bit_rate")))
    if bit_rate <= 0 and duration:
        bit_rate = int(number(size * 8 / duration))

    width = max(0, int(number(video.get("width"))))
    height = max(0, int(number(video.get("height"))))
    rotation = _rotation(video)
    if rotation in (90, 270):
        width, height = height, width
    audio_bps = int(number(audio.get("bit_rate")))
    if audio_bps <= 0:
        audio_bps = int(number(_object(audio.get("tags")).get("BPS")))
    return VideoInfo(
        path=os.fspath(path),
        size_bytes=size,
        duration=duration,
        width=width,
        height=height,
        video_codec=str(video.get("codec_name") or ""),
        audio_codec=str(audio.get("codec_name") or ""),
        bit_rate=max(0, bit_rate),
        audio_bps=max(0, audio_bps),
        container=Path(path).suffix.lower().lstrip("."),
        fps=fps,
        rotation=rotation,
        video_index=video_index,
        audio_index=audio_index,
        audio_channels=max(0, int(number(audio.get("channels")))),
        sample_rate=max(0, int(number(audio.get("sample_rate")))),
    )


def probe(path: str | Path, *, stop_event: threading.Event | None = None) -> VideoInfo:
    source = Path(path)
    if not source.is_file():
        raise ProbeError(f"输入文件不存在或不可读：{source}")
    args = [
        find_tool("ffprobe", stop_event), "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", "-protocol_whitelist", "file",
        "-i", str(source.absolute()),
    ]
    try:
        result = capture(args, timeout=60, stop_event=stop_event)
    except subprocess.TimeoutExpired as exc:
        raise ProbeError(f"读取视频信息超时：{path}") from exc
    except OSError as exc:
        raise ProbeError(f"无法启动 ffprobe：{exc}") from exc
    if result.returncode:
        reason = result.stderr.strip()[-2000:] or f"ffprobe 退出码 {result.returncode}"
        raise ProbeError(f"无法读取视频信息：{reason}")
    return parse_probe(result.stdout, path)
