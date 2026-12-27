"""不接触文件系统的参数校验、容器策略和编码预算。"""

import math
import re
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path

from .models import MIB, PRESETS, CompressConfig, VideoInfo


@dataclass(frozen=True)
class Container:
    muxer: str
    video: str = "libx264"
    audio: str = "aac"
    faststart: bool = False
    payload_ratio: float = 0.98


CONTAINERS = {
    "mp4": Container("mp4", faststart=True),
    "mov": Container("mov", faststart=True),
    "m4v": Container("mp4", faststart=True),  # m4v 也可以指裸视频，显式封装为 MP4
    "mkv": Container("matroska"),
    "webm": Container("webm", "libvpx-vp9", "libopus"),
    "flv": Container("flv"),
    "ts": Container("mpegts", payload_ratio=0.92),
    "m2ts": Container("mpegts", payload_ratio=0.90),
    "mts": Container("mpegts", payload_ratio=0.90),
}

_BITRATE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*([kKmMgG]?)")
_UNITS = {"": 1, "k": 1_000, "m": 1_000_000, "g": 1_000_000_000}
_RESIZE = re.compile(r"([0-9]{1,5})\s*[xX×]\s*([0-9]{1,5})")
_MAX_BPS = 2_147_483_647
MIN_TARGET_BPS = 100_000


def _parse_bitrate(s: str) -> int:
    """十进制码率，可写 128k、1.5M、800。拒绝零、负数和非有限值。"""
    match = _BITRATE.fullmatch(s.strip()) if isinstance(s, str) else None
    if not match or len(match[1]) > 24:
        raise ValueError(f"无效的码率 {s!r}，请使用 128k、1500k 或 2M 等格式")
    value = int(Decimal(match[1]) * _UNITS[match[2].lower()])
    if not 0 < value <= _MAX_BPS:
        raise ValueError(f"码率 {s!r} 超出范围，必须大于 0 且不超过 {_MAX_BPS} bps")
    return value


def _rate_argument(rate: str) -> str:
    # FFmpeg 的单位区分大小写，尤其是 m 与 M。
    value = _parse_bitrate(rate)
    if value % 1_000_000 == 0:
        return f"{value // 1_000_000}M"
    if value % 1000 == 0:
        return f"{value // 1000}k"
    return str(value)


def normalize_resize(s: str | None) -> str:
    """标准化为 WxH，奇数边长向下取偶。空值表示按源尺寸编码。"""
    if s is None or s == "":
        return ""
    if not isinstance(s, str):
        raise ValueError("缩放尺寸应为 WxH，例如 1280x720")
    if not s.strip():
        return ""
    match = _RESIZE.fullmatch(s.strip())
    if not match:
        raise ValueError(f"无效的缩放尺寸 {s!r}，请使用 WxH，例如 1280x720")
    width, height = map(int, match.groups())
    if min(width, height) < 4 or max(width, height) > 16384:
        raise ValueError("缩放尺寸每边须为 4 至 16384 像素")
    return f"{width // 2 * 2}x{height // 2 * 2}"


def normalize_format(ext: str) -> str:
    if not isinstance(ext, str):
        raise ValueError("输出格式须为文件扩展名")
    name = ext.strip().lower().removeprefix(".")
    if name not in CONTAINERS:
        choices = "、".join(CONTAINERS)
        raise ValueError(f"不支持输出格式 {ext!r}。请用 --format 指定 {choices} 之一")
    return name


def parse_target_size(value: str | float) -> float:
    try:
        target = float(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError("目标大小须为数字（MB）") from exc
    if not math.isfinite(target) or target <= 0:
        raise ValueError("目标大小必须为大于 0 的有限数（MB）")
    return target


def parse_crf(value: str | int) -> int:
    if isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError as exc:
            raise ValueError("CRF 必须是 0 至 51 的整数") from exc
    if type(value) is not int or not 0 <= value <= 51:
        raise ValueError("CRF 必须是 0 至 51 的整数")
    return value


def validate_config(cfg: CompressConfig) -> CompressConfig:
    """返回规范化副本，避免 GUI 预览或旧接口调用修改用户的配置。"""
    if cfg.mode not in ("target_size", "crf", "bitrate"):
        raise ValueError(f"未知的压缩模式 {cfg.mode!r}")
    if cfg.overwrite and cfg.skip_existing:
        raise ValueError("--overwrite 与 --skip-existing 不能同时使用")
    if cfg.preset not in PRESETS:
        raise ValueError(f"预设须为 {'、'.join(PRESETS)} 之一")
    result = replace(cfg, resize=normalize_resize(cfg.resize))
    if cfg.out_format:
        result.out_format = normalize_format(cfg.out_format)
    if cfg.mode == "target_size":
        result.target_mb = parse_target_size(cfg.target_mb)
    elif cfg.mode == "crf":
        result.crf = parse_crf(cfg.crf)
    else:
        if _parse_bitrate(cfg.video_bitrate) < 1000:
            raise ValueError("视频码率至少为 1k")
        result.video_bitrate = _rate_argument(cfg.video_bitrate)
    if not cfg.no_audio:
        if not 6_000 <= _parse_bitrate(cfg.audio_bitrate) <= 512_000:
            raise ValueError("音频码率须在 6k 至 512k 之间")
        result.audio_bitrate = _rate_argument(cfg.audio_bitrate)
    return result


def _out_ext(cfg: CompressConfig, info: VideoInfo, out_path: str) -> str:
    suffix = Path(out_path).suffix.lower().lstrip(".")
    ext = normalize_format(cfg.out_format or suffix or info.container or Path(info.path).suffix)
    if suffix and ext != suffix:
        raise ValueError(f"输出扩展名 .{suffix} 与指定的 --format {ext} 不一致")
    return ext


def _audio_bps_for_size(cfg: CompressConfig, info: VideoInfo, ext: str) -> int:
    """音频始终按所选容器重新编码，预算与传给 FFmpeg 的码率一致。"""
    if cfg.no_audio or not info.has_audio:
        return 0
    bps = _parse_bitrate(cfg.audio_bitrate)
    if normalize_format(ext) == "webm" and info.audio_channels == 1 and bps > 256_000:
        raise ValueError("单声道 Opus 音频码率不能超过 256k")
    return bps


def calc_video_bitrate(
    info: VideoInfo, target_mb: float, audio_bps: int, *, payload_ratio: float = 0.98
) -> str:
    """先扣除封装和音频，再向下取整至 kbps。过低的预算不能靠提高码率补足。"""
    target = parse_target_size(target_mb)
    if not math.isfinite(info.duration) or info.duration <= 0:
        raise ValueError("无法获取有效视频时长，请使用 CRF 或指定码率")
    if not math.isfinite(audio_bps) or audio_bps < 0 or not 0 < payload_ratio <= 1:
        raise ValueError("音频码率或封装预算无效")
    # MB 与秒来回换算可能把正好 100000 bps 的预算表示成 99999.99999999997。
    # 先消除远小于 1 bps 的浮点误差，再按完整的 kbps 向下取整。
    video_bps = round(target * MIB * 8 * payload_ratio / info.duration - audio_bps, 6)
    if video_bps < MIN_TARGET_BPS:
        minimum = (MIN_TARGET_BPS + audio_bps) * info.duration / (8 * MIB * payload_ratio)
        if not math.isfinite(minimum * 1000):
            raise ValueError("视频时长超出可计算范围")
        minimum = math.ceil(minimum * 1000) / 1000
        raise ValueError(
            f"目标过小，扣除音频与封装开销后视频码率不足 100k。"
            f"请将目标增至约 {minimum:.3f} MB 以上，或降低音频码率、移除音频"
        )
    if not math.isfinite(video_bps) or video_bps > _MAX_BPS:
        raise ValueError("目标大小对应的视频码率过高，请降低目标大小")
    return f"{int(video_bps) // 1000}k"


@dataclass(frozen=True)
class EncodingPlan:
    config: CompressConfig
    info: VideoInfo
    output: Path
    ext: str
    passes: int
    video_bitrate: str
    audio_bps: int
    resize: str
    estimated_bytes: int | None

    @property
    def container(self) -> Container:
        return CONTAINERS[self.ext]


def make_plan(cfg: CompressConfig, info: VideoInfo, output: str | Path) -> EncodingPlan:
    cfg = validate_config(cfg)
    ext = _out_ext(cfg, info, str(output))
    ratio = CONTAINERS[ext].payload_ratio
    audio = _audio_bps_for_size(cfg, info, ext)
    rate = ""
    if cfg.mode == "target_size":
        rate = calc_video_bitrate(info, cfg.target_mb, audio, payload_ratio=ratio)
    elif cfg.mode == "bitrate":
        rate = cfg.video_bitrate
    estimated = None
    if rate and info.duration > 0:
        estimate = (_parse_bitrate(rate) + audio) * info.duration / (8 * ratio)
        if math.isfinite(estimate):
            estimated = int(estimate)
    resize = cfg.resize
    if not resize and (info.width % 2 or info.height % 2):
        if min(info.width, info.height) < 2:
            raise ValueError("源视频尺寸过小，请指定 --resize")
        resize = f"{info.width // 2 * 2}x{info.height // 2 * 2}"
    passes = 2 if cfg.mode == "target_size" and cfg.two_pass else 1
    return EncodingPlan(cfg, info, Path(output), ext, passes, rate, audio, resize, estimated)
