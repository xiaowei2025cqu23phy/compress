"""有序展开输入，并在写入任何文件之前为整个批次分配输出名。"""

import glob
import os
import threading
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from .errors import Cancelled
from .models import CompressConfig
from .planning import CONTAINERS, normalize_format, validate_config
from .process import check_cancelled

VIDEO_EXTENSIONS = frozenset(CONTAINERS) | {
    "avi", "wmv", "mpg", "mpeg", "vob", "3gp", "3g2", "asf", "mxf", "ogv", "rmvb", "f4v",
}


@dataclass(frozen=True)
class Job:
    source: Path
    output: Path | None = None
    error: str = ""
    skipped: bool = False


def identity(path: Path) -> tuple:
    """用文件标识识别硬链接和符号链接。不存在的路径按规范化文件名比较。"""
    try:
        stat = path.stat()
        if stat.st_ino:
            return stat.st_dev, stat.st_ino
    except FileNotFoundError:
        pass
    return (path.resolve(),)


def protect_source(source: Path, output: Path) -> None:
    if source.resolve() == output.resolve() or identity(source) == identity(output):
        raise ValueError(f"输入和输出不能是同一文件（包括链接）：{source}")


def _ordered(paths: Iterable[Path], stop_event: threading.Event | None) -> list[Path]:
    # 大目录和递归 glob 在收集结果时也要响应停止请求。
    matches = []
    for path in paths:
        check_cancelled(stop_event)
        matches.append(path)
    matches.sort(key=lambda p: (str(p).casefold(), str(p)))
    return matches


def directory_files(
    directory: Path, recursive: bool, stop_event: threading.Event | None = None,
    *, exclude: Path | None = None,
) -> Iterator[Path]:
    """只对目录输入按扩展名筛选，用目录标识截断 Windows 联接点形成的环。"""
    visited: set[tuple] = set()
    # 输出目录在源目录内时，重跑不应把上次的结果作为新输入。直接点名的目录仍要处理。
    if exclude and exclude.is_dir():
        excluded = identity(exclude)
        if excluded != identity(directory):
            visited.add(excluded)

    def walk(folder: Path) -> Iterator[Path]:
        check_cancelled(stop_event)
        key = identity(folder)
        if key in visited:
            return
        visited.add(key)
        for entry in _ordered(folder.iterdir(), stop_event):
            check_cancelled(stop_event)
            if entry.is_file() and entry.suffix.lower().lstrip(".") in VIDEO_EXTENSIONS:
                yield entry
            elif (
                recursive and not entry.name.startswith(".vcompress-")
                and not entry.is_symlink() and entry.is_dir()
            ):
                yield from walk(entry)

    yield from walk(directory)


def _matches(
    pattern: str, recursive: bool, stop_event: threading.Event | None, exclude: Path | None,
    literal_inputs: bool,
) -> Iterable[Path]:
    path = Path(pattern).expanduser()
    # 含有方括号的真实文件名优先于 glob。
    if path.is_file():
        return [path]
    if literal_inputs:
        # 已选文件被删除后，不能把其中的 [] 等字符重新解释为通配符。
        return []
    if path.is_dir():
        return directory_files(path, recursive, stop_event, exclude=exclude)
    files = (Path(item) for item in glob.iglob(str(path), recursive=True) if os.path.isfile(item))
    return _ordered(files, stop_event)


def expand_inputs(
    patterns: Iterable[str | Path], recursive: bool = False, *,
    stop_event: threading.Event | None = None, exclude: Path | None = None,
    literal_inputs: bool = False,
) -> list[Job]:
    """按参数顺序去重，未匹配的项也保留为一个可报告的失败。"""
    jobs = []
    seen: set[tuple] = set()
    for pattern in patterns:
        check_cancelled(stop_event)
        found = False
        try:
            for path in _matches(os.fspath(pattern), recursive, stop_event, exclude, literal_inputs):
                check_cancelled(stop_event)
                found = True
                key = identity(path)
                if key not in seen:
                    seen.add(key)
                    jobs.append(Job(path.absolute()))
        except Cancelled:
            raise
        except (OSError, RuntimeError) as exc:
            jobs.append(Job(Path(pattern), error=f"无法读取输入 {pattern}：{exc}"))
            continue
        if not found:
            reason = "输入文件不存在或不可读" if literal_inputs else "没有匹配的输入文件"
            jobs.append(Job(Path(pattern), error=f"{reason}：{pattern}"))
    return jobs


def is_batch(patterns: list[str | Path]) -> bool:
    if len(patterns) != 1:
        return True
    path = Path(patterns[0]).expanduser()
    if path.is_file():
        return False
    # 缺失的普通文件仍是单项输入，交由 expand_inputs 记录失败并生成报告。
    return path.is_dir() or glob.escape(str(path)) != str(path)


def _output_directory(output: str | Path, batch: bool) -> bool:
    """批量输入总是输出到目录。单文件还可指定已有目录或无扩展名的新目录。"""
    if not output:
        return True
    path = Path(output).expanduser()
    trailing = os.fspath(output).endswith(tuple(sep for sep in (os.sep, os.altsep) if sep))
    if path.is_dir() or trailing or (not path.suffix and not path.is_file()):
        return True
    if batch:
        raise ValueError("批量、目录或通配符输入的 -o 必须为目录。新目录名含点时请在末尾加路径分隔符")
    return False


def _reserve(
    source: Path, requested: Path, cfg: CompressConfig, protected: set[tuple],
    next_number: dict[Path, int], stop_event: threading.Event | None,
) -> Job:
    """同一批次内即使允许覆盖，也不能让两个任务共用一个输出名。"""
    if requested.parent.exists() and not requested.parent.is_dir():
        raise ValueError(f"输出目录被文件占用：{requested.parent}")
    protect_source(source, requested)
    normalize_format(requested.suffix or cfg.out_format or source.suffix)
    if cfg.out_format and requested.suffix and requested.suffix.lower() != f".{cfg.out_format}":
        raise ValueError(f"输出扩展名 {requested.suffix} 与 --format {cfg.out_format} 不一致")

    # 自动命名总以 _compressed 结尾，编号只追加到其后。同名输入可从上次分配处继续查找。
    key = requested.parent.resolve() / requested.name
    number = next_number.get(key, 1)
    while True:
        check_cancelled(stop_event)
        candidate = requested if number == 1 else requested.with_name(f"{requested.stem}_{number}{requested.suffix}")
        exists = os.path.lexists(candidate)
        may_replace = cfg.overwrite and (not exists or identity(candidate) not in protected)
        if not exists or may_replace or cfg.skip_existing:
            if exists and not candidate.is_file():
                raise ValueError(f"输出位置不是普通文件：{candidate}")
            next_number[key] = number + 1
            return Job(source, candidate, skipped=exists and cfg.skip_existing)
        number += 1


def plan_jobs(
    cfg: CompressConfig,
    patterns: list[str | Path],
    output: str | Path = "",
    *,
    directory: bool | None = None,
    literal_inputs: bool = False,
    stop_event: threading.Event | None = None,
) -> list[Job]:
    """仅规划路径。literal_inputs 用于已选文件，禁止将失效的路径当作目录或 glob。"""
    check_cancelled(stop_event)
    cfg = validate_config(cfg)
    if directory is None:
        directory = _output_directory(output, is_batch(patterns))
    target = Path(output).expanduser().absolute() if output else None
    if directory and target and target.exists() and not target.is_dir():
        raise ValueError(f"输出位置不是目录：{target}")
    entries = expand_inputs(patterns, cfg.recursive, stop_event=stop_event, literal_inputs=literal_inputs,
                            exclude=target if directory and cfg.recursive else None)
    if not directory and (not output or len(entries) != 1):
        raise ValueError("单一输出文件必须对应一个输入文件")
    protected: set[tuple] = set()
    if cfg.overwrite:
        for entry in entries:
            check_cancelled(stop_event)
            if not entry.error:
                protected.add(identity(entry.source))
    next_number: dict[Path, int] = {}
    jobs = []
    for entry in entries:
        check_cancelled(stop_event)
        if entry.error:
            jobs.append(entry)
            continue
        source = entry.source
        if directory:
            suffix = f".{cfg.out_format}" if cfg.out_format else source.suffix
            dest = (target or source.parent) / f"{source.stem}_compressed{suffix}"
        else:
            assert target is not None
            dest = target
        try:
            jobs.append(_reserve(source, dest, cfg, protected, next_number, stop_event))
        except Cancelled:
            raise
        except (ValueError, OSError, RuntimeError) as exc:
            jobs.append(replace(entry, error=str(exc)))
    return jobs
