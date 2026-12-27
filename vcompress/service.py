"""单文件和批处理的公共执行路径。此模块不读终端、不接触 GUI。"""

import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Literal

from . import __version__
from .engine import encode
from .errors import Cancelled, VCompressError
from .media import probe
from .models import CompressConfig
from .paths import Job, protect_source
from .planning import EncodingPlan, make_plan, validate_config
from .process import check_cancelled
from .progress import ProgressCallback

Status = Literal["success", "failed", "skipped", "cancelled", "dry_run"]


@dataclass
class Result:
    source: str
    output: str | None
    status: Status
    message: str = ""
    input_bytes: int = 0
    output_bytes: int = 0
    video_bitrate: str = ""
    audio_bps: int = 0
    passes: int = 0
    commands: list[list[str]] = field(default_factory=list)

    @property
    def saved_bytes(self) -> int:
        return self.input_bytes - self.output_bytes if self.status == "success" else 0


def _result(job: Job, status: Status, message: str = "") -> Result:
    return Result(str(job.source), str(job.output) if job.output else None, status, message)


@dataclass
class BatchResult:
    items: list[Result] = field(default_factory=list)

    @property
    def summary(self) -> dict[str, int]:
        return {
            "total": len(self.items),
            "ok": sum(item.status == "success" for item in self.items),
            "fail": sum(item.status == "failed" for item in self.items),
            "skipped": sum(item.status == "skipped" for item in self.items),
            "cancelled": sum(item.status == "cancelled" for item in self.items),
            "dry_run": sum(item.status == "dry_run" for item in self.items),
            "saved_bytes": sum(item.saved_bytes for item in self.items),
        }

    @property
    def exit_code(self) -> int:
        counts = self.summary
        if counts["cancelled"]:
            return 130
        return 1 if counts["fail"] or not self.items else 0

    def report(self) -> dict:
        return {
            "version": __version__,
            "summary": self.summary,
            "files": [asdict(item) | {"saved_bytes": item.saved_bytes} for item in self.items],
        }


def run_job(
    cfg: CompressConfig,
    job: Job,
    *,
    stop_event: threading.Event | None = None,
    progress_cb: ProgressCallback | None = None,
    plan_cb: Callable[[EncodingPlan], None] | None = None,
) -> Result:
    """运行一个已分配路径的任务。参数、探测和编码异常交由调用方处理。"""
    check_cancelled(stop_event)
    if job.error or job.output is None:
        raise ValueError(job.error or "缺少输出路径")
    if job.skipped:
        protect_source(job.source, job.output)
        return _result(job, "skipped", "输出已存在")
    info = probe(job.source, stop_event=stop_event)
    plan = make_plan(cfg, info, job.output)
    if plan_cb:
        plan_cb(plan)
    encoded = encode(plan, progress_cb, stop_event)
    if encoded.skipped:
        return _result(job, "skipped", "输出已存在")
    return Result(
        str(job.source), str(job.output), "dry_run" if cfg.dry_run else "success",
        input_bytes=info.size_bytes, output_bytes=encoded.size_bytes,
        video_bitrate=plan.video_bitrate, audio_bps=plan.audio_bps, passes=plan.passes,
        commands=encoded.commands,
    )


def run_batch(
    cfg: CompressConfig,
    jobs: list[Job],
    *,
    stop_event: threading.Event | None = None,
    confirm: Callable[[int, Job], bool] | None = None,
    on_start: Callable[[int, Job], None] | None = None,
    on_progress: Callable[[int, float | None, str], None] | None = None,
    on_result: Callable[[int, Result], None] | None = None,
) -> BatchResult:
    """逐个执行。失败不影响下一项，取消则把所有未启动项也标为已取消。"""
    cfg = validate_config(cfg)
    stop = stop_event if stop_event is not None else threading.Event()
    batch = BatchResult()
    for index, job in enumerate(jobs):
        try:
            check_cancelled(stop)
            ask = confirm and not (cfg.yes or cfg.dry_run or job.error or job.skipped)
            if ask and not confirm(index, job):
                result = _result(job, "skipped", "用户跳过")
            else:
                if on_start:
                    on_start(index, job)

                def progress(percent: float | None, text: str, i: int = index) -> None:
                    if on_progress:
                        on_progress(i, percent, text)

                result = run_job(cfg, job, stop_event=stop, progress_cb=progress)
        except (Cancelled, KeyboardInterrupt):
            stop.set()
            result = _result(job, "cancelled", "已取消")
        except (ValueError, VCompressError, OSError) as exc:
            result = _result(job, "failed", str(exc))
        batch.items.append(result)
        if on_result:
            on_result(index, result)
    return batch
