"""按需验证 FFmpeg 可执行文件。PATH 中较早的损坏版本不会挡住后面的安装。"""

import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

from .errors import ToolError
from .process import capture, check_cancelled


def _common_dirs() -> Iterator[Path]:
    if sys.platform == "win32":
        local = os.getenv("LOCALAPPDATA")
        if local:
            packages = Path(local) / "Microsoft/WinGet/Packages"
            yield from sorted(packages.glob("*FFmpeg*/*/bin"), reverse=True)
            yield Path(local) / "Microsoft/WinGet/Links"
        yield Path("C:/ffmpeg/bin")
        yield Path(os.getenv("ProgramFiles", "C:/Program Files")) / "ffmpeg/bin"
        yield Path(os.getenv("ProgramData", "C:/ProgramData")) / "chocolatey/bin"
        yield Path.home() / "scoop/apps/ffmpeg/current/bin"
    else:
        if sys.platform == "darwin":
            yield Path("/opt/homebrew/bin")
            yield Path("/opt/homebrew/opt/ffmpeg/bin")
            yield Path("/usr/local/opt/ffmpeg/bin")
            yield Path("/opt/local/bin")
        yield Path("/usr/local/bin")
        yield Path("/usr/bin")


def _env_path(name: str) -> Path | None:
    value = os.getenv(name, "").strip().strip('"')
    try:
        return Path(value).expanduser().absolute() if value else None
    except (OSError, RuntimeError, ValueError) as exc:
        raise ToolError(f"无法解析 {name} 指定的路径 {value!r}：{exc}") from exc


def _candidates(name: str, explicit: Path | None, companion: Path | None) -> Iterator[Path]:
    exe = name + (".exe" if os.name == "nt" else "")
    if explicit is not None:
        # 明确指定的工具若损坏，报告设置错误，不能悄悄换成其他版本。
        yield explicit / exe if explicit.is_dir() else explicit
        return
    if companion is not None:
        yield (companion if companion.is_dir() else companion.parent) / exe
    for directory in os.get_exec_path():
        directory = directory.strip('"')
        if directory:
            yield Path(directory).absolute() / exe
    for directory in _common_dirs():
        yield directory / exe


def _check_version(path: Path, name: str, stop_event: threading.Event | None, *, timeout: float) -> str:
    result = capture([str(path), "-version"], timeout=timeout, stop_event=stop_event)
    if result.returncode:
        if (result.returncode & 0xFFFFFFFF) == 0xC0000135:
            return "缺少所需的 DLL (0xc0000135)"
        detail = result.stderr.strip()[-300:]
        return f"退出码 {result.returncode} {detail}".strip()
    if not result.stdout.lstrip().lower().startswith(f"{name} version "):
        return f"版本信息与 {name} 不符"
    return ""


# 只缓存成功的检查。用户修复配置或替换文件后，应当可以直接重试。
_verified: dict[tuple, tuple[Path, int, int]] = {}


def find_tool(name: str, stop_event: threading.Event | None = None) -> str:
    """返回可运行工具的绝对路径。两个工具可分别指定，或者放在同一目录。"""
    if name not in ("ffmpeg", "ffprobe"):
        raise ValueError(f"未知工具 {name!r}")
    check_cancelled(stop_event)
    variable = f"{name.upper()}_PATH"
    explicit = _env_path(variable)
    companion = _env_path("FFMPEG_PATH" if name == "ffprobe" else "FFPROBE_PATH")
    key = (name, explicit, companion, os.getenv("PATH"), os.getenv("LOCALAPPDATA"))
    cached = _verified.get(key)
    if cached:
        path, mtime, size = cached
        try:
            stat = path.stat()
            if stat.st_mtime_ns == mtime and stat.st_size == size:
                return str(path)
        except OSError:
            pass
        _verified.pop(key, None)

    errors: list[str] = []
    retry: Path | None = None

    def verify(path: Path, *, quick: bool) -> bool:
        nonlocal retry
        check_cancelled(stop_event)
        try:
            if not path.is_file():
                if not quick:
                    errors.append(f"{path} 不存在或不是文件")
                return False
            stat = path.stat()
            problem = _check_version(path, name, stop_event, timeout=6 if quick else 60)
            if not problem:
                _verified[key] = (path, stat.st_mtime_ns, stat.st_size)
                return True
        except subprocess.TimeoutExpired:
            # 大型 Windows 构建冷启动可能耗时数十秒。先试完其他候选，再给首个超时项一次机会。
            if quick and retry is None:
                retry = path
                return False
            problem = "版本检查超时"
        except OSError as exc:
            problem = str(exc)
        errors.append(f"{path}（{problem}）")
        return False

    seen: set[Path] = set()
    for path in _candidates(name, explicit, companion):
        if path in seen:
            continue
        seen.add(path)
        if verify(path, quick=explicit is None):
            return str(path)
    if retry is not None and verify(retry, quick=False):
        return str(retry)
    details = " ".join(errors[:3])
    hint = f"请安装包含 ffmpeg 和 ffprobe 的 FFmpeg，或将 {variable} 设为目录或可执行文件路径。"
    raise ToolError(f"未找到可用的 {name}。{details} {hint}")


def legacy_tool(name: str) -> str:
    """仅兼容旧的路径常量和离线命令构建。真正执行前必须调用 find_tool。"""
    try:
        return find_tool(name)
    except ToolError:
        return name
