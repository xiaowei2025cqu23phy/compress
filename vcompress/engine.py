"""可取消的 FFmpeg 执行与原子发布。"""

from __future__ import annotations

import os
import queue
import shutil
import subprocess
import threading
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .commands import command_for
from .discovery import find_tool
from .errors import EncodeError
from .paths import protect_source
from .planning import EncodingPlan
from .process import check_cancelled, child_process, terminate
from .progress import Progress, ProgressCallback, progress_records


def _monitor(
    proc: subprocess.Popen[str],
    duration: float,
    pass_no: int,
    passes: int,
    progress_cb: ProgressCallback | None,
    stop_event: threading.Event | None,
) -> str:
    """独立读取两个管道。调用线程定时检查取消，不能阻塞在 readline 上。"""
    messages: queue.Queue[Progress | Exception | None] = queue.Queue()
    errors: deque[str] = deque(maxlen=4)

    def read_progress() -> None:
        try:
            for progress in progress_records(proc.stdout, duration, pass_no, passes):
                messages.put(progress)
        except Exception as exc:
            messages.put(exc)
        finally:
            messages.put(None)

    def read_errors() -> None:
        try:
            while chunk := proc.stderr.read(4096):
                errors.append(chunk)
        except OSError as exc:
            errors.append(str(exc))

    readers = [threading.Thread(target=read_progress), threading.Thread(target=read_errors)]
    for reader in readers:
        reader.start()
    try:
        last_percent = 0.0
        while True:
            check_cancelled(stop_event)
            try:
                message = messages.get(timeout=0.1)
            except queue.Empty:
                continue
            if message is None:
                break
            if isinstance(message, Exception):
                raise EncodeError(f"读取 FFmpeg 进度失败：{message}") from message
            if progress_cb:
                percent = message.percent
                if percent is not None:
                    percent = last_percent = max(last_percent, percent)
                progress_cb(percent, message.text)
        while proc.poll() is None:
            check_cancelled(stop_event)
            try:
                proc.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                continue
    finally:
        # 先关闭子进程一侧的管道，再等待两个读取线程退出。
        if proc.poll() is None:
            terminate(proc)
        for reader in readers:
            reader.join()
    check_cancelled(stop_event)
    return "".join(errors).strip()


def run_ffmpeg(
    command: list[str],
    duration: float,
    pass_no: int = 1,
    passes: int = 1,
    progress_cb: ProgressCallback | None = None,
    stop_event: threading.Event | None = None,
) -> None:
    check_cancelled(stop_event)
    try:
        with child_process(command) as proc:
            diagnostic = _monitor(proc, duration, pass_no, passes, progress_cb, stop_event)
            if proc.returncode:
                raise EncodeError(
                    f"第 {pass_no}/{passes} 遍编码失败，FFmpeg 退出码 {proc.returncode}。"
                    f"\n{diagnostic or '未提供错误详情'}"
                )
    except OSError as exc:
        raise EncodeError(f"无法执行 FFmpeg：{exc}") from exc


def publish(staged: Path, destination: Path, *, overwrite: bool) -> None:
    """同一文件系统内原子发布。避免先检查再重命名的竞态覆盖其他程序的新文件。"""
    if overwrite:
        os.replace(staged, destination)
    elif os.name == "nt":
        # Windows 的 rename 在目标已存在时失败。POSIX 的 rename 会直接覆盖。
        os.rename(staged, destination)
    else:
        # 链接操作不会覆盖已有目录项，原暂存文件随工作目录一并清理。
        os.link(staged, destination)


@dataclass(frozen=True)
class Encoded:
    size_bytes: int
    commands: list[list[str]]
    skipped: bool = False


def encode(
    plan: EncodingPlan,
    progress_cb: ProgressCallback | None = None,
    stop_event: threading.Event | None = None,
) -> Encoded:
    """一次任务独占一个目标目录下的工作区，包含临时输出和全部两遍日志。"""
    check_cancelled(stop_event)
    cfg, destination = plan.config, plan.output.absolute()
    source = Path(plan.info.path)
    protect_source(source, destination)
    if os.path.lexists(destination):
        if cfg.skip_existing:
            return Encoded(0, [], skipped=True)
        if not cfg.overwrite:
            raise EncodeError(f"输出文件已存在，未覆盖：{destination}")
    executable = find_tool("ffmpeg", stop_event)
    work = destination.parent / f".vcompress-{uuid4().hex}"
    staged = work / f"output.{plan.ext}"
    if plan.passes == 2:
        commands = [command_for(plan, executable, staged, n, work / "pass") for n in (1, 2)]
    else:
        commands = [command_for(plan, executable, staged)]
    if cfg.dry_run:
        return Encoded(0, commands)

    check_cancelled(stop_event)
    destination.parent.mkdir(parents=True, exist_ok=True)
    work.mkdir(mode=0o700)
    try:
        for number, command in enumerate(commands, 1):
            run_ffmpeg(command, plan.info.duration, number, plan.passes, progress_cb, stop_event)
        check_cancelled(stop_event)
        if not staged.is_file() or staged.stat().st_size == 0:
            raise EncodeError("FFmpeg 没有生成有效的输出文件")
        size = staged.stat().st_size
        protect_source(source, destination)
        check_cancelled(stop_event)
        try:
            publish(staged, destination, overwrite=cfg.overwrite)
        except FileExistsError as exc:
            if cfg.skip_existing:
                return Encoded(0, commands, skipped=True)
            raise EncodeError(f"编码期间出现同名输出，未覆盖：{destination}") from exc
        except OSError as exc:
            raise EncodeError(f"无法原子写入 {destination}：{exc}") from exc
        return Encoded(size, commands)
    finally:
        shutil.rmtree(work)
