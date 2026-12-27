"""仅在用户点击保存时记录压缩选项，不保存文件记录、目标目录或覆盖权限。"""

import json
import os
import sys
import tempfile
from pathlib import Path

from .models import CompressConfig
from .planning import validate_config

_KEYS = (
    "mode", "target_mb", "crf", "video_bitrate", "preset", "audio_bitrate",
    "no_audio", "resize", "out_format", "two_pass",
)


def preferences_path() -> Path:
    if sys.platform == "win32":
        base = Path(os.getenv("APPDATA") or Path.home() / "AppData/Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "vcompress" / "settings.json"


def load_preferences(path: Path) -> CompressConfig:
    defaults = CompressConfig("target_size", target_mb=99, video_bitrate="1500k")
    if not path.is_file():
        return defaults
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("需要 JSON 对象")
        for key in _KEYS:
            if key in data:
                expected = (int, float) if key == "target_mb" else (type(getattr(defaults, key)),)
                if type(data[key]) not in expected:
                    raise ValueError(f"{key} 类型错误")
                setattr(defaults, key, data[key])
        return validate_config(defaults)
    except ValueError as exc:
        raise ValueError(f"设置文件无效，已使用默认值。{exc}") from exc


def save_preferences(path: Path, config: CompressConfig) -> None:
    cfg = validate_config(config)
    data = {key: getattr(cfg, key) for key in _KEYS}
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    try:
        with temp:
            json.dump(data, temp, ensure_ascii=False, indent=2, allow_nan=False)
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)
