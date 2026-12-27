import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from vcompress.engine import encode, run_ffmpeg
from vcompress.errors import Cancelled, EncodeError
from vcompress.models import CompressConfig, VideoInfo
from vcompress.planning import make_plan
from vcompress.process import capture, terminate
from vcompress.progress import parse_progress, progress_records


class ProgressTests(unittest.TestCase):
    def test_machine_records_and_pass_boundaries(self):
        data = (
            "unexpected\nframe=10\nfps= 29.97\nout_time_us=1500000\nout_time_ms=666\n"
            "speed= 2.23x\ntotal_size=1048576\nprogress=continue\n"
            "out_time_ms=3000000\nspeed=N/A\nprogress=continue\n"
            "out_time=00:00:04.50\nprogress=continue\nprogress=end\n"
        )
        events = list(progress_records(data.splitlines(), 6, 2, 2))
        self.assertEqual([event.percent for event in events], [62.5, 75, 87.5, 100])
        self.assertEqual((events[0].seconds, events[0].speed, events[0].size_bytes), (1.5, "2.23x", 1048576))
        for label in ("第 2/2 遍", "speed=2.23x", "fps=29.97", "1.00 MB", "time=00:00:01"):
            self.assertIn(label, events[0].text)
        self.assertIsNone(events[1].fps)
        self.assertEqual(events[1].speed, "")
        self.assertEqual(parse_progress({"out_time_us": "99999999"}, 1, 1, 2).percent, 50)
        self.assertEqual(parse_progress({"out_time_us": "-5000"}, 1).percent, 0)
        self.assertIsNone(parse_progress({"out_time": "N/A"}, 0).percent)
        self.assertEqual(parse_progress({"progress": "end"}, 0, 1, 2).percent, 50)

    def test_real_pipes_drain_large_stderr_and_keep_last_diagnostic(self):
        command = [
            sys.executable, "-u", "-c",
            "import sys\n"
            "sys.stderr.write('x' * 500000 + 'last diagnostic')\n"
            "print('out_time_us=1000000\\nprogress=continue')\n"
            "print('out_time_us=500000\\nprogress=continue')\n"
            "sys.exit(7)",
        ]
        events = []
        with self.assertRaisesRegex(EncodeError, "last diagnostic") as error:
            run_ffmpeg(command, 2, progress_cb=lambda pct, text: events.append(pct))
        self.assertIn("退出码 7", str(error.exception))
        self.assertLess(len(str(error.exception)), 18_000)
        self.assertEqual(events, [50, 50])

    def test_cancel_silent_process_and_capture_reaps_it(self):
        # Both tools may be completely silent. Cancellation cannot depend on a pipe read.
        for operation in ("encode", "probe"):
            with self.subTest(operation=operation):
                stop = threading.Event()
                children = []
                original = subprocess.Popen
                timers = []

                def start(*args, **kwargs):
                    proc = original(*args, **kwargs)
                    children.append(proc)
                    timer = threading.Timer(0.15, stop.set)
                    timers.append(timer)
                    timer.start()
                    return proc

                command = [sys.executable, "-u", "-c", "import time; time.sleep(15)"]
                with patch("vcompress.process.subprocess.Popen", side_effect=start):
                    with self.assertRaises(Cancelled):
                        if operation == "encode":
                            run_ffmpeg(command, 10, stop_event=stop)
                        else:
                            capture(command, timeout=10, stop_event=stop)
                for timer in timers:
                    timer.join()
                self.assertEqual(len(children), 1)
                self.assertIsNotNone(children[0].returncode)
                self.assertTrue(children[0].stdout.closed)
                self.assertTrue(children[0].stderr.closed)

    def test_ctrl_c_from_callback_reaps_real_child(self):
        original = subprocess.Popen
        children = []

        def start(*args, **kwargs):
            children.append(original(*args, **kwargs))
            return children[-1]

        command = [sys.executable, "-u", "-c", "import time; print('progress=continue'); time.sleep(15)"]
        with patch("vcompress.process.subprocess.Popen", side_effect=start):
            with self.assertRaises(KeyboardInterrupt):
                run_ffmpeg(command, 5, progress_cb=Mock(side_effect=KeyboardInterrupt))
        self.assertIsNotNone(children[0].returncode)
        self.assertEqual(len(children), 1)

    def test_terminate_timeout_escalates_to_kill_and_wait(self):
        child = Mock()
        child.poll.return_value = None
        child.wait.side_effect = [subprocess.TimeoutExpired(["fake"], 1), -9]
        terminate(child)
        child.terminate.assert_called_once_with()
        child.kill.assert_called_once_with()
        self.assertEqual(child.wait.call_count, 2)

    def test_finite_timeout_for_probe(self):
        command = [sys.executable, "-c", "import time; time.sleep(10)"]
        with self.assertRaises(subprocess.TimeoutExpired):
            capture(command, timeout=0.05)


class SafeOutputTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src, self.out = self.root / "原始.mp4", self.root / "目标.mp4"
        self.src.write_bytes(b"source")
        self.out.write_bytes(b"previous output")
        self.info = VideoInfo(str(self.src), 6, 10, 640, 360, "h264", "aac", 1000000)
        self.cfg = CompressConfig("target_size", target_mb=0.8, overwrite=True)
        self.plan = make_plan(self.cfg, self.info, self.out)
        tools = patch("vcompress.engine.find_tool", return_value="ffmpeg")
        self.find = tools.start()
        self.addCleanup(tools.stop)

    def assert_originals(self):
        self.assertEqual(self.src.read_bytes(), b"source")
        self.assertEqual(self.out.read_bytes(), b"previous output")
        self.assertEqual(set(self.root.iterdir()), {self.src, self.out})

    def simulate(self, cmd, *args):
        log = Path(cmd[cmd.index("-passlogfile") + 1])
        self.assertEqual(log.parent.parent, self.out.parent)
        self.assertEqual(self.out.read_bytes(), b"previous output")
        if cmd[-1] == os.devnull:
            for suffix in ("-0.log", "-0.log.mbtree", "-0.log.temp"):
                Path(str(log) + suffix).write_text("pass")
        else:
            self.assertTrue(Path(str(log) + "-0.log").is_file())
            self.assertEqual(Path(cmd[-1]).parent, log.parent)
            Path(cmd[-1]).write_bytes(b"new video")

    def test_success_replaces_only_after_final_pass_and_cleans_all_logs(self):
        with patch("vcompress.engine.run_ffmpeg", side_effect=self.simulate):
            result = encode(self.plan)
        self.assertEqual(result.size_bytes, 9)
        self.assertEqual(len(result.commands), 2)
        self.assertEqual(self.out.read_bytes(), b"new video")
        self.assertEqual(self.src.read_bytes(), b"source")
        self.assertEqual(set(self.root.iterdir()), {self.src, self.out})

    def test_failure_ctrl_c_and_partial_output_preserve_existing_file(self):
        for pass_no in (1, 2):
            for error in (EncodeError("fake failure"), KeyboardInterrupt(), Cancelled("cancel")):
                def fail(cmd, *args):
                    self.simulate(cmd)
                    if int(cmd[cmd.index("-pass") + 1]) == pass_no:
                        raise error

                with self.subTest(pass_no=pass_no, error=error), patch("vcompress.engine.run_ffmpeg", side_effect=fail):
                    with self.assertRaises(type(error)):
                        encode(self.plan)
                    self.assert_originals()

    def test_cancellation_before_launch_and_just_before_publish(self):
        stop = threading.Event()
        stop.set()
        with self.assertRaises(Cancelled):
            encode(self.plan, stop_event=stop)
        self.find.assert_not_called()
        stop.clear()

        def cancel(cmd, *args):
            self.simulate(cmd)
            if cmd[-1] != os.devnull:
                stop.set()

        with patch("vcompress.engine.run_ffmpeg", side_effect=cancel), self.assertRaises(Cancelled):
            encode(self.plan, stop_event=stop)
        self.assert_originals()

    def test_empty_or_missing_staged_file_is_failure(self):
        for empty in (True, False):
            def invalid(cmd, *args):
                if empty and cmd[-1] != os.devnull:
                    Path(cmd[-1]).touch()

            with patch("vcompress.engine.run_ffmpeg", side_effect=invalid), self.assertRaises(EncodeError):
                encode(self.plan)
            self.assert_originals()

    def test_replace_failure_preserves_file_and_cleans_workspace(self):
        with patch("vcompress.engine.run_ffmpeg", side_effect=self.simulate):
            with patch("vcompress.engine.os.replace", side_effect=PermissionError("locked")):
                with self.assertRaisesRegex(EncodeError, "locked"):
                    encode(self.plan)
        self.assert_originals()

    def test_output_created_during_encode_cannot_be_clobbered(self):
        target = self.root / "race.mp4"
        for skip in (False, True):
            cfg = CompressConfig("crf", skip_existing=skip)
            plan = make_plan(cfg, self.info, target)

            def race(cmd, *args):
                Path(cmd[-1]).write_bytes(b"encoded")
                target.write_bytes(b"other writer")

            with patch("vcompress.engine.run_ffmpeg", side_effect=race):
                if skip:
                    self.assertTrue(encode(plan).skipped)
                else:
                    with self.assertRaisesRegex(EncodeError, "未覆盖"):
                        encode(plan)
            self.assertEqual(target.read_bytes(), b"other writer")
            target.unlink()
            self.assert_originals()

    def test_source_guard_even_when_overwriting_or_skipping(self):
        for cfg in (self.cfg, CompressConfig("crf", skip_existing=True)):
            with self.assertRaisesRegex(ValueError, "同一文件"):
                encode(make_plan(cfg, self.info, self.src))
        self.find.assert_not_called()
        self.assert_originals()

    def test_dry_run_never_makes_directories(self):
        cfg = CompressConfig("target_size", target_mb=1, dry_run=True)
        plan = make_plan(cfg, self.info, self.root / "missing" / "preview.mkv")
        with patch("vcompress.engine.run_ffmpeg") as runner, patch("pathlib.Path.mkdir") as mkdir:
            outcome = encode(plan)
        runner.assert_not_called()
        mkdir.assert_not_called()
        self.assertEqual(len(outcome.commands), 2)
        self.assertEqual(outcome.commands[0][-1], os.devnull)
        self.assertEqual(Path(outcome.commands[1][-1]).parent.parent, plan.output.parent)
        self.assert_originals()
