"""CLI、GUI 和 Python 接口共用的媒体信息与参数。"""

from dataclasses import dataclass

MIB = 1024 * 1024
PRESETS = ("ultrafast", "fast", "medium", "slow", "veryslow")


@dataclass
class VideoInfo:
    # 前十个字段的位置与 v1 保持一致。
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
    fps: float = 0.0
    rotation: int = 0
    video_index: int | None = None
    audio_index: int | None = None
    audio_channels: int = 0
    sample_rate: int = 0

    @property
    def size_mb(self) -> float:
        return self.size_bytes / MIB

    @property
    def duration_str(self) -> str:
        hours, remaining = divmod(int(self.duration), 3600)
        minutes, seconds = divmod(remaining, 60)
        if hours:
            return f"{hours}:{minutes:02d}:{seconds:02d}"
        return f"{minutes}:{seconds:02d}"

    @property
    def has_audio(self) -> bool:
        return self.audio_index is not None or bool(self.audio_codec)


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
    overwrite: bool = False
    skip_existing: bool = False
    recursive: bool = False
