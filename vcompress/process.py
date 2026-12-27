"""子进程的共同生命周期，适用于版本检查、探测和编码。"""

from __future__ import annotations

import os
import subprocess
import threading
import time
from contextlib import contextmanager
from typing import Iterator

from .errors import Cancelled


def check_cancelled(stop_event: threading.Event | None) -> None:
    if stop_event is not None and stop_event.is_set():
        raise Cancelled("已取消")


def terminate(proc: subprocess.Popen) -> None:
    """先请求退出，超时强制结束。即使进程恰好退出也必须回收。"""
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            proc.kill()
        except ProcessLookupError:
            pass
    proc.wait()


_launch_lock = threading.Lock()


@contextmanager
def _no_error_dialogs() -> Iterator[None]:
    """Windows 子进程继承错误模式，缺 DLL 时避免弹窗阻塞后台任务。"""
    if os.name != "nt":
        yield
        return
    import ctypes

    kernel = ctypes.windll.kernel32
    with _launch_lock:
        previous = kernel.GetErrorMode()
        kernel.SetErrorMode(previous | 0x0001 | 0x0002)  # FAILCRITICALERRORS / NOGPFAULTERRORBOX
        try:
            yield
        finally:
            kernel.SetErrorMode(previous)


@contextmanager
def child_process(args: list[str]) -> Iterator[subprocess.Popen[str]]:
    """无交互地启动工具。所有异常路径（包括 Ctrl+C）先回收进程再关闭管道。"""
    with _no_error_dialogs():
        proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    with proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                terminate(proc)


def capture(
    args: list[str], *, timeout: float, stop_event: threading.Event | None = None
) -> subprocess.CompletedProcess[str]:
    """读取短命令的两个管道。静默的探测进程也可以取消。"""
    check_cancelled(stop_event)
    with child_process(args) as proc:
        deadline = time.monotonic() + timeout
        while True:
            check_cancelled(stop_event)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(args, timeout)
            try:
                stdout, stderr = proc.communicate(timeout=min(remaining, 0.15))
            except subprocess.TimeoutExpired:
                continue
            check_cancelled(stop_event)
            return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)
