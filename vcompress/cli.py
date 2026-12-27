"""中文命令行。终端交互、退出码和报告与编码引擎相互独立。"""

import argparse
import io
import json
import os
import sys
import tempfile
from pathlib import Path

from . import __version__
from .commands import format_command
from .engine import publish
from .errors import Cancelled
from .models import MIB, PRESETS, CompressConfig
from .paths import Job, plan_jobs
from .planning import CONTAINERS, parse_crf, parse_target_size, validate_config
from .service import BatchResult, Result, run_batch


def configure_console() -> None:
    """部分 Windows 管道沿用本地代码页，打印中文帮助或文件名也可能抛出异常。"""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper) and stream.encoding.lower() not in ("utf-8", "utf8"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")


def _interactive_input() -> bool:
    stream = sys.stdin
    if stream is None or stream.closed or not stream.isatty():
        return False
    if os.name != "nt":
        return True
    # Windows 的 isatty() 对 NUL 也可能返回 True，只有控制台句柄可以提问。
    import ctypes
    import msvcrt

    try:
        handle = msvcrt.get_osfhandle(stream.fileno())
    except (AttributeError, io.UnsupportedOperation):
        return True  # 宿主应用可以提供没有底层文件描述符的交互文本流。
    except (OSError, ValueError):
        return False
    mode = ctypes.c_ulong()
    return bool(ctypes.windll.kernel32.GetConsoleMode(ctypes.c_void_p(handle), ctypes.byref(mode)))


class _Parser(argparse.ArgumentParser):
    def format_help(self) -> str:
        return super().format_help().replace("usage: ", "用法  ", 1)

    def error(self, message: str) -> None:
        message = (
            message.replace("the following arguments are required:", "缺少必选参数")
            .replace("unrecognized arguments:", "无法识别参数")
            .replace("not allowed with argument", "不能同时使用")
            .replace("expected at least one argument", "至少需要一个值")
            .replace("expected one argument", "需要一个值")
            .replace("argument ", "参数 ")
        )
        self.exit(2, f"{self.prog} 参数错误：{message}\n使用 --help 查看帮助。\n")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="vcompress",
        description="本地视频压缩  ·  FFmpeg  |  默认使用 CRF 23，重名时自动编号",
        usage="%(prog)s -i 文件 [文件 ...] [-o 输出] [压缩模式] [选项]",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
        add_help=False,
        epilog="""示例
  vcompress -i video.mp4 --target-size 99
  vcompress -i video.mp4 --crf 23 --resize 1280x720 -o small.mp4
  vcompress -i "*.mp4" --bitrate 1500k -o out/ -y --report result.json
  vcompress -i clips/ --recursive --format webm --no-audio --dry-run

脚本用法与 python compress.py 或 python -m vcompress 相同。
非交互编码请提供 -y。它只跳过确认，覆盖已有文件还需 --overwrite。""",
    )
    inputs = parser.add_argument_group("输入与输出")
    inputs.add_argument("-i", "--input", required=True, action="extend", nargs="+", metavar="PATH",
                        help="一个或多个文件、目录或 glob 表达式，可多次使用")
    inputs.add_argument("-r", "--recursive", action="store_true", help="递归读取输入目录中的视频")
    inputs.add_argument("-o", "--output", default="", metavar="PATH",
                        help="单个文件的输出名，或输出目录。省略时写入源目录")
    inputs.add_argument("--format", dest="out_format", default="", metavar="EXT",
                        help=f"输出格式，默认沿用扩展名。支持 {' / '.join(CONTAINERS)}")
    conflict = inputs.add_mutually_exclusive_group()
    conflict.add_argument("--overwrite", action="store_true", help="编码成功后原子替换同名输出")
    conflict.add_argument("--skip-existing", action="store_true", help="已有同名文件时跳过该项")

    settings = parser.add_argument_group("压缩设置")
    mode = settings.add_mutually_exclusive_group()
    mode.add_argument("--target-size", metavar="MB", help="目标大小，1 MB = 1024² 字节，默认两遍")
    mode.add_argument("--crf", metavar="N", help="质量值 0 至 51，越小越清晰（默认 23）")
    mode.add_argument("--bitrate", metavar="RATE", help="视频码率，例如 1500k、1.5M")
    settings.add_argument("--single-pass", action="store_true", help="目标大小改用一遍，精度较低")
    settings.add_argument("--preset", default="medium", metavar="NAME",
                          help=f"编码速度 {' / '.join(PRESETS)}，默认 medium")
    settings.add_argument("--audio-bitrate", default="128k", metavar="RATE", help="音频码率，默认 128k")
    settings.add_argument("--no-audio", action="store_true", help="移除音频")
    settings.add_argument("--resize", default="", metavar="WxH", help="如 1280x720，奇数边长向下取偶")

    actions = parser.add_argument_group("运行方式")
    actions.add_argument("--dry-run", action="store_true", help="探测并打印各遍命令，不提问、不编码")
    actions.add_argument("-y", "--yes", action="store_true", help="跳过逐项确认，不授予覆盖权限")
    actions.add_argument("--report", metavar="PATH", help="把结果和命令写入新的 UTF-8 JSON 文件")
    actions.add_argument("--no-progress", action="store_true", help="关闭终端实时进度")
    actions.add_argument("-q", "--quiet", action="store_true", help="仅显示错误、确认提示和预览命令")
    actions.add_argument("--version", action="version", version=f"%(prog)s {__version__}", help="显示版本")
    actions.add_argument("-h", "--help", action="help", help="显示帮助")
    return parser


def config_from_args(args: argparse.Namespace) -> CompressConfig:
    if any(not path for path in args.input):
        raise ValueError("输入路径不能为空")
    if args.report == "":
        raise ValueError("报告路径不能为空")
    if args.single_pass and args.target_size is None:
        raise ValueError("--single-pass 需要配合 --target-size 使用")
    mode = "crf"
    if args.target_size is not None:
        mode = "target_size"
    elif args.bitrate is not None:
        mode = "bitrate"
    return validate_config(CompressConfig(
        mode=mode,
        target_mb=parse_target_size(args.target_size) if mode == "target_size" else 0,
        crf=parse_crf(args.crf) if args.crf is not None else 23,
        video_bitrate=args.bitrate or "",
        preset=args.preset,
        audio_bitrate=args.audio_bitrate,
        no_audio=args.no_audio,
        resize=args.resize,
        out_format=args.out_format,
        dry_run=args.dry_run,
        yes=args.yes,
        two_pass=not args.single_pass,
        overwrite=args.overwrite,
        skip_existing=args.skip_existing,
        recursive=args.recursive,
    ))


def _check_report(path: Path, jobs: list[Job], dry_run: bool) -> None:
    if os.path.lexists(path):
        raise ValueError(f"报告路径已存在，请为 --report 指定新文件：{path}")
    if any(parent.exists() and not parent.is_dir() for parent in path.parents):
        raise ValueError(f"报告的父目录被文件占用：{path.parent}")
    report = path.resolve()
    for job in jobs:
        if job.output:
            video = job.output.resolve()
            if video == report or video in report.parents or report in video.parents:
                raise ValueError("--report 路径不能与视频输出或其目录冲突")
    if dry_run and not path.parent.is_dir():
        raise ValueError("--dry-run 只在已有目录写报告，请选择已有的报告目录")


def write_report(path: Path, batch: BatchResult) -> None:
    """报告也是先写完再发布，不能覆盖先前文件或另一任务生成的报告。"""
    path.parent.mkdir(exist_ok=True, parents=True)
    staged = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=".vcompress-report-", delete=False
    )
    try:
        with staged:
            json.dump(batch.report(), staged, ensure_ascii=False, indent=2, allow_nan=False)
            staged.write("\n")
        publish(Path(staged.name), path, overwrite=False)
    finally:
        Path(staged.name).unlink(missing_ok=True)


def print_summary(batch: BatchResult) -> None:
    counts = batch.summary
    saved = counts["saved_bytes"] / MIB
    change = f"节省 {saved:.2f} MB" if saved >= 0 else f"增加 {-saved:.2f} MB"
    print(
        f"共 {counts['total']} 项  |  成功 {counts['ok']}  失败 {counts['fail']}  "
        f"跳过 {counts['skipped']}  取消 {counts['cancelled']}  "
        f"预览 {counts['dry_run']}  |  {change}"
    )


def print_result(item: Result, quiet: bool = False) -> None:
    if item.status == "failed":
        print(f"失败  {item.source}  {item.message}", file=sys.stderr)
    elif item.status == "dry_run":
        for index, command in enumerate(item.commands, 1):
            print(f"[dry-run {index}/{item.passes}] {format_command(command)}")
        print(f"成功后写入 {item.output}")
    elif not quiet:
        if item.status == "success":
            print(f"完成  {item.input_bytes / MIB:.2f} → {item.output_bytes / MIB:.2f} MB  {item.output}")
        elif item.status == "skipped":
            print(f"跳过  {item.source}（{item.message}）")
        else:
            print(f"已取消  {item.source}", file=sys.stderr)


def console_batch(
    cfg: CompressConfig, jobs: list[Job], *, quiet: bool = False, no_progress: bool = False
) -> BatchResult:
    will_ask = not (cfg.yes or cfg.dry_run) and any(not (job.error or job.skipped) for job in jobs)
    if will_ask and not _interactive_input():
        raise ValueError("非交互环境无法逐项确认。请加 -y/--yes 运行，或用 --dry-run 预览")
    show_progress = not (no_progress or quiet) and sys.stderr is not None and sys.stderr.isatty()
    active_line = False

    def confirm(index: int, job: Job) -> bool:
        while True:
            try:
                answer = input(
                    f"[{index + 1}/{len(jobs)}] 压缩 {job.source} → {job.output}？"
                    " [Y 确认 / n 跳过 / q 取消] "
                ).strip().lower()
            except EOFError as exc:
                raise Cancelled("输入已结束") from exc
            if answer in ("", "y", "yes"):
                return True
            if answer in ("n", "no"):
                return False
            if answer == "q":
                raise Cancelled("已取消")

    def start(index: int, job: Job) -> None:
        if not quiet:
            print(f"[{index + 1}/{len(jobs)}] {job.source}", flush=True)

    def progress(index: int, percent: float | None, text: str) -> None:
        nonlocal active_line
        if show_progress:
            label = f"{percent:5.1f}%" if percent is not None else "  --  "
            print(f"\r{label}  {text}     ", end="", flush=True, file=sys.stderr)
            active_line = True

    def finish(index: int, item: Result) -> None:
        nonlocal active_line
        if active_line:
            print(file=sys.stderr)
            active_line = False
        print_result(item, quiet)

    batch = run_batch(
        cfg, jobs, confirm=confirm, on_start=start, on_progress=progress, on_result=finish
    )
    if not quiet:
        print_summary(batch)
    return batch


def main(argv: list[str] | None = None) -> int:
    configure_console()
    args = build_parser().parse_args(argv)
    try:
        cfg = config_from_args(args)
        jobs = plan_jobs(cfg, args.input, args.output)
        report = Path(args.report).expanduser().absolute() if args.report else None
        if report:
            _check_report(report, jobs, cfg.dry_run)
        batch = console_batch(cfg, jobs, quiet=args.quiet, no_progress=args.no_progress)
        if report:
            write_report(report, batch)
        return batch.exit_code
    except ValueError as exc:
        print(f"参数错误：{exc}", file=sys.stderr)
        return 2
    except (RuntimeError, OSError) as exc:
        print(f"执行失败：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n已取消", file=sys.stderr)
        return 130
