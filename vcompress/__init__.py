"""本地视频压缩工具。导入包时不启动子进程，也不需要 tkinter。"""

__version__ = "2.0.0"

from .commands import build_ffmpeg_cmd
from .media import probe
from .models import CompressConfig, VideoInfo
from .paths import Job, plan_jobs
from .planning import calc_video_bitrate, make_plan, normalize_resize, validate_config
from .service import BatchResult, Result, run_batch, run_job

__all__ = [
    "__version__", "CompressConfig", "VideoInfo", "Job", "Result", "BatchResult",
    "probe", "normalize_resize", "validate_config", "calc_video_bitrate",
    "make_plan", "build_ffmpeg_cmd", "plan_jobs", "run_job", "run_batch",
]
