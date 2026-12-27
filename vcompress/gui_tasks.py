"""后台任务只接收 Python 数据，通过 Future 和事件队列返回结果。"""

from pathlib import Path
from queue import Queue
from threading import Event

from .discovery import find_tool
from .models import MIB, CompressConfig, VideoInfo
from .paths import directory_files, plan_jobs
from .planning import make_plan
from .process import check_cancelled
from .service import BatchResult, run_batch


def inspect_tools(stop: Event) -> tuple[str, str]:
    return find_tool("ffmpeg", stop), find_tool("ffprobe", stop)


def scan_folder(folder: Path, recursive: bool, stop: Event, destination: str = "") -> list[Path]:
    """添加文件夹时忽略事先指定的输出子目录，已明确选中的文件仍留在队列。"""
    exclude = Path(destination).expanduser() if recursive and destination else None
    return list(directory_files(folder, recursive, stop, exclude=exclude))


def preview(
    cfg: CompressConfig, destination: str, files: dict[Path, tuple[VideoInfo | None, str]],
    stop: Event | None = None,
) -> list[tuple[str, str]]:
    """预览复用实际的输出分配和码率预算，但不创建任何目录。"""
    lines = []
    jobs = plan_jobs(cfg, list(files), destination, directory=True, literal_inputs=True, stop_event=stop)
    for job in jobs:
        check_cancelled(stop)
        lines.append(("title", job.source.name))
        if job.output:
            lines.append(("path", f"→ {job.output}"))
        info, problem = files[job.source]
        if job.skipped:
            lines.append(("body", "输出已存在，将跳过"))
        elif job.error or not info:
            lines.append(("error", job.error or problem or "尚未取得视频信息"))
        else:
            try:
                plan = make_plan(cfg, info, job.output)
            except ValueError as exc:
                lines.append(("error", str(exc)))
                continue
            video = plan.video_bitrate or f"CRF {cfg.crf}"
            audio = f"{plan.container.audio} {cfg.audio_bitrate}" if plan.audio_bps else "无音频"
            resize = plan.resize or f"{info.width}x{info.height}"
            estimate = (
                f"预计 {plan.estimated_bytes / MIB:.2f} MB"
                if plan.estimated_bytes is not None else "大小无法预估"
            )
            lines.append(("body", f"{plan.container.video} {video}  ·  {audio}  ·  "
                                  f"{resize}  ·  {plan.passes} 遍  ·  {estimate}"))
            if cfg.overwrite and job.output.exists():
                lines.append(("error", "成功后将替换已有输出"))
    return lines


def encode_queue(
    cfg: CompressConfig, destination: str, rows: dict[Path, str], events: Queue, stop: Event
) -> BatchResult:
    """从队列快照生成任务，按行 ID 回传状态。"""
    check_cancelled(stop)
    jobs = plan_jobs(cfg, list(rows), destination, directory=True, literal_inputs=True, stop_event=stop)
    if len(jobs) != len(rows) or any(job.source not in rows for job in jobs):
        raise ValueError("输入文件在加入队列后发生变化，请重新添加")
    ids = [rows[job.source] for job in jobs]
    return run_batch(
        cfg, jobs, stop_event=stop,
        on_start=lambda i, job: events.put(("start", ids[i], (i, job))),
        on_progress=lambda i, pct, text: events.put(("progress", ids[i], (i, pct, text))),
        on_result=lambda i, result: events.put(("result", ids[i], (i, result))),
    )
