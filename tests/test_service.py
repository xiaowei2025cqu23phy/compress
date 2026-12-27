import io
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import compress
from vcompress.engine import Encoded
from vcompress.errors import Cancelled, EncodeError, ProbeError
from vcompress.models import CompressConfig, VideoInfo
from vcompress.paths import Job
from vcompress.service import BatchResult, Result, run_batch


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.cfg = CompressConfig("crf")
        self.jobs = [Job(Path(f"{letter}.mp4"), Path(f"{letter}-out.mp4")) for letter in "abcd"]

    def test_mixed_results_continue_in_order_and_do_not_count_failed_bytes(self):
        self.jobs[1] = Job(Path("broken.mp4"), error="invalid file")
        self.jobs[2] = Job(Path("c.mp4"), Path("existing.mp4"), skipped=True)
        starts, results, messages = [], [], []

        def probe(source, **kwargs):
            return VideoInfo(str(source), 100, 30, 640, 480, "h264", "", 1000)

        def encode(plan, callback, stop):
            callback(50, "half done")
            return Encoded(80 if plan.info.path == "a.mp4" else 110, [])

        with patch("vcompress.service.probe", side_effect=probe) as read:
            with patch("vcompress.service.encode", side_effect=encode):
                batch = run_batch(
                    self.cfg, self.jobs, on_start=lambda i, job: starts.append(i),
                    on_progress=lambda *args: messages.append(args),
                    on_result=lambda i, result: results.append(result.status),
                )
        self.assertEqual(read.call_count, 2)
        self.assertEqual(starts, [0, 1, 2, 3])
        self.assertEqual(results, ["success", "failed", "skipped", "success"])
        self.assertEqual(messages, [(0, 50, "half done"), (3, 50, "half done")])
        self.assertEqual(batch.summary, {
            "total": 4, "ok": 2, "fail": 1, "skipped": 1, "cancelled": 0, "dry_run": 0, "saved_bytes": 10,
        })
        self.assertEqual(batch.report()["files"][3]["saved_bytes"], -10)
        self.assertEqual(batch.exit_code, 1)

    def test_confirmation_no_and_quit(self):
        answers = Mock(side_effect=[False, True, Cancelled("quit")])
        with patch("vcompress.service.run_job", return_value=Result("b", "out", "success")) as run:
            batch = run_batch(self.cfg, self.jobs, confirm=answers)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(answers.call_count, 3)
        self.assertEqual([r.status for r in batch.items], ["skipped", "success", "cancelled", "cancelled"])
        self.assertEqual(batch.exit_code, 130)

    def test_cancel_before_start_and_keyboard_interrupt(self):
        stop = threading.Event()
        stop.set()
        with patch("vcompress.service.run_job") as run:
            batch = run_batch(self.cfg, self.jobs, stop_event=stop)
            run.assert_not_called()
        self.assertEqual(batch.summary["cancelled"], 4)
        stop.clear()
        with patch("vcompress.service.run_job", side_effect=[ProbeError("bad input"), KeyboardInterrupt]) as run:
            batch = run_batch(self.cfg, self.jobs, stop_event=stop)
        self.assertTrue(stop.is_set())
        self.assertEqual(run.call_count, 2)
        self.assertEqual(batch.summary["fail"], 1)
        self.assertEqual(batch.summary["cancelled"], 3)
        self.assertEqual(batch.exit_code, 130)
        self.assertEqual(BatchResult().exit_code, 1)

    def test_dry_run_and_yes_bypass_only_confirmation(self):
        for cfg in (CompressConfig("crf", yes=True), CompressConfig("crf", dry_run=True)):
            confirm = Mock(side_effect=AssertionError("must not ask"))
            with patch("vcompress.service.run_job", return_value=Result("a", "b", "success")) as run:
                batch = run_batch(cfg, self.jobs, confirm=confirm)
            self.assertEqual(batch.exit_code, 0)
            self.assertEqual(run.call_count, 4)
            self.assertFalse(run.call_args.args[0].overwrite)


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "legacy.mp4"
        self.src.write_bytes(b"legacy file")
        self.dest = self.root / "out.mp4"
        self.info = compress.VideoInfo(str(self.src), 11, 125.7, 640, 480, "h264", "aac", 1024, 96000, "mp4")
        self.cfg = compress.CompressConfig("crf", 0, 20, "", "fast", "128k", False, "", "", False, True, True)

    @patch("vcompress.discovery.find_tool", return_value="ffmpeg")
    def test_exported_names_and_old_model_positions(self, _):
        required = {
            "FFMPEG", "FFPROBE", "FFMPEG_FOUND", "__version__", "probe", "calc_video_bitrate",
            "compress_single", "compress_batch", "normalize_resize", "_parse_bitrate", "_audio_bps_for_size",
            "build_ffmpeg_cmd", "VideoInfo", "CompressConfig", "main",
        }
        with patch("compress.find_tool", return_value="tool"):
            for name in required:
                self.assertTrue(hasattr(compress, name), name)
            self.assertIs(compress.FFMPEG_FOUND, True)
        self.assertEqual(compress.__version__, "2.0.0")
        self.assertEqual(self.info.duration_str, "2:05")
        self.assertEqual(self.cfg.preset, "fast")
        self.assertEqual(self.cfg.crf, 20)
        self.assertEqual(compress._parse_bitrate("1M"), 1_000_000)
        self.assertEqual(compress._audio_bps_for_size(self.cfg, self.info, "mp4"), 128000)
        self.assertIn("-crf", compress.build_ffmpeg_cmd(self.cfg, self.info, str(self.dest)))

    def test_missing_dynamic_constants_are_quiet_and_well_typed(self):
        from vcompress.errors import ToolError

        with patch("compress.find_tool", side_effect=ToolError("missing")):
            self.assertFalse(compress.FFMPEG_FOUND)
        with patch("vcompress.discovery.find_tool", side_effect=ToolError("missing")):
            self.assertEqual((compress.FFMPEG, compress.FFPROBE), ("ffmpeg", "ffprobe"))

    def test_old_single_callback_stop_and_exceptions(self):
        progress = Mock()
        stop = threading.Event()

        def encode(plan, cb, event):
            self.assertIs(event, stop)
            cb(33.0, "time=00:00:04")
            return Encoded(5, [])

        with patch("vcompress.service.probe", return_value=self.info):
            with patch("vcompress.service.encode", side_effect=encode):
                self.assertTrue(compress.compress_single(self.cfg, str(self.src), str(self.dest), progress, True, stop))
            progress.assert_called_once_with(33.0, "time=00:00:04")
            for error in (EncodeError(), Cancelled()):
                with patch("vcompress.service.encode", side_effect=error):
                    self.assertFalse(compress.compress_single(self.cfg, str(self.src), str(self.dest), quiet=True))
            with self.assertRaisesRegex(ValueError, "同一文件"):
                compress.compress_single(self.cfg, str(self.src), str(self.src))
            stop.set()
            self.assertFalse(compress.compress_single(self.cfg, str(self.src), str(self.dest), stop_event=stop))
        with patch("vcompress.service.probe", side_effect=ProbeError("bad input")):
            with self.assertRaisesRegex(RuntimeError, "bad input"):
                compress.compress_single(self.cfg, str(self.src), str(self.dest))

    def test_old_single_does_not_expand_a_missing_filename(self):
        missing = self.root / "legac[y].mp4"
        with patch("vcompress.service.probe") as read, self.assertRaisesRegex(ValueError, "不存在"):
            compress.compress_single(self.cfg, str(missing), str(self.dest))
        read.assert_not_called()
        self.assertFalse(self.dest.exists())

    def test_old_batch_and_single_dry_run_no_output(self):
        self.cfg.dry_run = True
        self.cfg.yes = False
        buffer = io.StringIO()
        with patch("vcompress.service.probe", return_value=self.info), redirect_stdout(buffer):
            with patch("vcompress.engine.find_tool", return_value="ffmpeg"):
                result = compress.compress_batch(self.cfg, [str(self.root / "*.mp4")], str(self.root / "new"))
                one = compress.compress_single(self.cfg, str(self.src), str(self.dest))
        self.assertEqual(result, {"total": 1, "ok": 1, "fail": 0})
        self.assertTrue(one)
        self.assertEqual(buffer.getvalue().count("[dry-run"), 2)
        self.assertEqual(list(self.root.iterdir()), [self.src])
