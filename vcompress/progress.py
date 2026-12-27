"""解析 FFmpeg 的 -progress pipe:1 协议。"""

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass

from .media import number, parse_time
from .models import MIB

ProgressCallback = Callable[[float | None, str], None]


@dataclass(frozen=True)
class Progress:
    percent: float | None
    seconds: float
    speed: str
    fps: float | None
    size_bytes: int | None
    pass_no: int
    passes: int

    @property
    def text(self) -> str:
        hours, remaining = divmod(int(self.seconds), 3600)
        minutes, seconds = divmod(remaining, 60)
        parts = [f"第 {self.pass_no}/{self.passes} 遍", f"time={hours:02d}:{minutes:02d}:{seconds:02d}"]
        if self.speed:
            parts.append(f"speed={self.speed}")
        if self.fps is not None:
            parts.append(f"fps={self.fps:g}")
        if self.size_bytes is not None:
            parts.append(f"大小={self.size_bytes / MIB:.2f} MB")
        return "  ".join(parts)


def parse_progress(
    fields: Mapping[str, str], duration: float, pass_no: int = 1, passes: int = 1
) -> Progress:
    """历史字段 out_time_ms 与 out_time_us 实际上都以微秒计。"""
    seconds = parse_time(fields.get("out_time", ""))
    for key in ("out_time_us", "out_time_ms"):
        value = fields.get(key, "").strip()
        if value.lstrip("-").isdigit():
            seconds = max(0.0, number(value) / 1_000_000)
            break
    percent = None
    if fields.get("progress") == "end":
        percent = pass_no * 100.0 / passes
    elif duration > 0:
        percent = (pass_no - 1 + min(1.0, seconds / duration)) * 100.0 / passes
    speed = fields.get("speed", "").strip()
    fps = fields.get("fps", "").strip()
    size = fields.get("total_size", "").strip()
    return Progress(
        percent, seconds, "" if speed == "N/A" else speed,
        number(fps) if fps not in ("", "N/A") else None,
        int(size) if size.isdecimal() and len(size) < 24 else None,
        pass_no, passes,
    )


def progress_records(
    lines: Iterable[str], duration: float, pass_no: int, passes: int
) -> Iterator[Progress]:
    """progress=continue 或 progress=end 标记一组键值的结束。"""
    fields: dict[str, str] = {}
    for line in lines:
        key, separator, value = line.strip().partition("=")
        if not separator:
            continue
        fields[key] = value.strip()
        if key == "progress":
            yield parse_progress(fields, duration, pass_no, passes)
            fields.clear()
