import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from vcompress.cli import main
from vcompress.errors import EncodeError, ToolError
from vcompress.models import VideoInfo


class CliTests(unittest.TestCase):
    """从参数解析走到原子发布。仅替换外部工具，实际读写临时文件和 JSON。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "节日 clip.mp4"
        self.src.write_bytes(b"original video")
        self.out = self.root / "节日 clip_compressed.mp4"
        self.report = self.root / "结果.json"

        def probe(path, **kwargs):
            return VideoInfo(str(path), path.stat().st_size, 30, 640, 360, "h264", "aac", 2_000_000)

        def encode(command, duration, number, passes, callback, stop):
            callback(100 * number / passes, "speed=10x")
            if command[-1] != os.devnull:
                Path(command[-1]).write_bytes(b"video")

        for name, mock in (
            ("probe", patch("vcompress.service.probe", side_effect=probe)),
            ("tool", patch("vcompress.engine.find_tool", return_value="fake ffmpeg")),
            ("ffmpeg", patch("vcompress.engine.run_ffmpeg", side_effect=encode)),
        ):
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)

    def invoke(self, *args, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), patch("sys.stdin", stdin):
            try:
                code = main([str(arg) for arg in args])
            except SystemExit as exc:
                code = exc.code
        self.stdout, self.stderr = out.getvalue(), err.getvalue()
        return code

    def test_help_and_version_without_tools(self):
        self.assertEqual(self.invoke("--help"), 0)
        for token in ("--target-size", "--recursive", "--dry-run", "--skip-existing", "--report", "示例"):
            self.assertIn(token, self.stdout)
        self.assertEqual(self.invoke("--version"), 0)
        self.assertIn("2.0.0", self.stdout)
        self.tool.assert_not_called()
        self.probe.assert_not_called()

    def test_non_chinese_redirected_codepage_does_not_break_help_or_exit_code(self):
        stdout = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", write_through=True)
        stderr = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", write_through=True)
        with stdout, stderr, redirect_stdout(stdout), redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as done:
                main(["--help"])
            self.assertEqual(done.exception.code, 0)
            self.assertIn("视频压缩", stdout.buffer.getvalue().decode("utf-8"))
            self.assertEqual(main(["-i", str(self.root / "缺少文件.mp4"), "-y"]), 1)
            self.assertIn("缺少文件", stderr.buffer.getvalue().decode("utf-8"))

    def test_invalid_arguments_never_launch_tools(self):
        for args in (
            ("--target-size", "nan"), ("--target-size", 0), ("--bitrate", "garbage"),
            ("--crf", 55), ("--crf", "23.5"), ("--crf", 22, "--target-size", 10),
            ("--audio-bitrate", "0k"), ("--preset", "instantly"), ("--resize", "1280"),
            ("--overwrite", "--skip-existing"), ("--single-pass",), ("--format", "gif"), ("--report", ""),
        ):
            with self.subTest(args=args):
                self.assertEqual(self.invoke("-i", self.src, *args, "-y"), 2)
                self.assertIn("错误", self.stderr)
        self.ffmpeg.assert_not_called()
        self.probe.assert_not_called()

    def test_dry_run_precise_commands_no_implicit_writes_or_prompt(self):
        target = self.root / "new directory"
        with patch("builtins.input", side_effect=AssertionError("must not ask")):
            code = self.invoke("-i", self.src, "--target-size", "9.5", "--format", "WEBM", "-o", target,
                               "--audio-bitrate", "96k", "--resize", "321x181", "--dry-run", "--report", self.report)
        self.assertEqual(code, 0, self.stderr)
        self.assertFalse(target.exists())
        self.ffmpeg.assert_not_called()
        data = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(data["version"], "2.0.0")
        self.assertEqual(data["summary"]["dry_run"], 1)
        self.assertEqual(data["summary"]["ok"], 0)
        first, second = data["files"][0]["commands"]
        self.assertEqual(first[first.index("-pass") + 1], "1")
        self.assertEqual(second[second.index("-pass") + 1], "2")
        self.assertIn("scale=320:180", second)
        self.assertIn("libvpx-vp9", second)
        self.assertIn("libopus", second)
        self.assertEqual(first[first.index("-passlogfile") + 1], second[second.index("-passlogfile") + 1])
        self.assertEqual(Path(second[-1]).parent.parent, target)
        self.assertIn(second[-1], self.stdout)
        self.assertIn("节日 clip_compressed.webm", self.stdout)
        self.assertEqual(set(self.root.iterdir()), {self.src, self.report})

    def test_non_interactive_input_fails_without_yes(self):
        for source in (self.src, self.root / "*.mp4", self.root):
            with self.subTest(source=source):
                self.assertEqual(self.invoke("-i", source, "--crf", 21, stdin=io.StringIO("y\n")), 2)
                self.assertIn("--yes", self.stderr)
        with open(os.devnull, encoding="utf-8") as null:
            self.assertEqual(self.invoke("-i", self.src, stdin=null), 2)
            self.assertNotIn("Y 确认", self.stdout)
            self.assertIn("--yes", self.stderr)
        self.ffmpeg.assert_not_called()
        self.probe.assert_not_called()

    def test_interactive_answers_and_cancel_report(self):
        other = self.root / "other.mp4"
        other.write_bytes(b"other")
        stdin = io.StringIO("n\nq\n")
        stdin.isatty = lambda: True
        self.assertEqual(self.invoke("-i", self.src, other, "--report", self.report, stdin=stdin), 130)
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual([item["status"] for item in report["files"]], ["skipped", "cancelled"])
        self.ffmpeg.assert_not_called()

    def test_yes_auto_numbers_overwrite_replaces_and_skip_does_not_probe(self):
        self.out.write_bytes(b"old output")
        self.assertEqual(self.invoke("-i", self.src, "-y", "--quiet"), 0, self.stderr)
        self.assertFalse(self.stdout or self.stderr)
        self.assertEqual(self.out.read_bytes(), b"old output")
        numbered = self.root / "节日 clip_compressed_2.mp4"
        self.assertEqual(numbered.read_bytes(), b"video")
        command = self.ffmpeg.call_args.args[0]
        self.assertEqual(command[command.index("-crf") + 1], "23")
        self.assertNotEqual(Path(command[-1]), numbered)
        self.assertEqual(self.invoke("-i", self.src, "--skip-existing"), 0)
        self.assertIn("跳过", self.stdout)
        self.assertEqual(self.probe.call_count, 1)
        self.assertEqual(self.invoke("-i", self.src, "-y", "--overwrite", "--no-progress", "--report", self.report), 0)
        self.assertEqual(self.out.read_bytes(), b"video")
        self.assertEqual(self.src.read_bytes(), b"original video")
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(report["summary"]["saved_bytes"], len(b"original video") - 5)
        self.assertEqual(report["files"][0]["output"], str(self.out))

    def test_report_and_output_never_replace_src(self):
        for args in (("-o", self.src, "--overwrite"), ("--report", self.src, "--overwrite"),
                     ("--report", self.out), ("--report", self.root),
                     ("--report", self.out / "results.json"), ("--report", self.src / "bad.json"),
                     ("-o", self.root / "new", "--report", self.root / "new")):
            with self.subTest(args=args):
                self.assertNotEqual(self.invoke("-i", self.src, *args, "-y"), 0)
                self.assertEqual(self.src.read_bytes(), b"original video")
                self.assertFalse(self.out.exists())
        self.ffmpeg.assert_not_called()

    def test_failure_continues_and_returns_one(self):
        other = self.root / "good.mp4"
        other.write_bytes(b"good")
        original_encode = self.ffmpeg.side_effect

        def broken_first(cmd, *args):
            if cmd[cmd.index("-i") + 1] == str(self.src):
                raise EncodeError("encoder failed")
            original_encode(cmd, *args)

        self.ffmpeg.side_effect = broken_first
        code = self.invoke("-i", self.src, "-i", other, "--bitrate", "1.5M", "--no-audio", "-y",
                           "--format", "mkv", "--report", self.report, "--quiet")
        self.assertEqual(code, 1)
        self.assertIn("encoder failed", self.stderr)
        self.assertEqual(self.stdout, "")
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual([f["status"] for f in report["files"]], ["failed", "success"])
        self.assertIn("-an", report["files"][1]["commands"][0])
        self.assertEqual(report["files"][1]["video_bitrate"], "1500k")
        self.assertTrue((self.root / "good_compressed.mkv").is_file())
        self.assertFalse(any(self.root.glob(".vcompress-*")))

    def test_missing_single_input_with_named_output_is_reported(self):
        missing = self.root / "missing.mp4"
        code = self.invoke("-i", missing, "-o", self.out, "--report", self.report, "-y")
        self.assertEqual(code, 1, self.stderr)
        self.assertIn("没有匹配", self.stderr)
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(report["files"][0]["source"], str(missing))
        self.assertEqual(report["files"][0]["status"], "failed")
        self.assertFalse(self.out.exists())
        for batch in (self.root, self.root / "missing*.mp4"):
            self.assertEqual(self.invoke("-i", batch, "-o", self.out, "-y"), 2)
        self.probe.assert_not_called()
        self.ffmpeg.assert_not_called()

    def test_empty_match_no_tools_and_ctrl_c(self):
        self.assertEqual(self.invoke("-i", self.root / "none.*", "-y"), 1)
        self.assertIn("没有匹配", self.stderr)
        self.tool.side_effect = ToolError("缺少工具 ffmpeg")
        self.assertEqual(self.invoke("-i", self.src, "-y"), 1)
        self.assertIn("缺少工具", self.stderr)
        self.tool.side_effect = None
        self.ffmpeg.side_effect = KeyboardInterrupt
        self.assertEqual(self.invoke("-i", self.src, "-y", "--report", self.report), 130)
        self.assertIn("已取消", self.stderr)
        self.assertFalse(self.out.exists())
        self.assertEqual(json.loads(self.report.read_text(encoding="utf-8"))["summary"]["cancelled"], 1)
