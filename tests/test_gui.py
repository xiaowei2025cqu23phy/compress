import gc
import json
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from vcompress import gui_tasks
from vcompress.engine import run_ffmpeg
from vcompress.errors import ProbeError
from vcompress.models import CompressConfig, VideoInfo
from vcompress.preferences import load_preferences, save_preferences

try:
    import tkinter as tk
except ImportError:
    tk = None

if tk is not None:
    from vcompress.gui import POLICIES, VideoCompressApp


class GuiLogicTests(unittest.TestCase):
    """即使无显示器或未安装 tkinter，这些检查也会运行。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.settings = self.root / "config" / "settings.json"

    def test_persist_only_safe_options_and_validate_input(self):
        self.assertEqual(load_preferences(self.settings).target_mb, 99)
        cfg = CompressConfig("bitrate", video_bitrate="1.5M", preset="slow", overwrite=True,
                             yes=True, no_audio=True, resize="801x451", out_format="WebM")
        save_preferences(self.settings, cfg)
        data = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertFalse(set(data) & {"overwrite", "yes", "skip_existing", "dry_run", "recursive"})
        # Even a hand-edited file cannot silently enable overwrite.
        data["overwrite"] = True
        self.settings.write_text(json.dumps(data), encoding="utf-8")
        restored = load_preferences(self.settings)
        self.assertFalse(restored.overwrite)
        self.assertTrue(restored.no_audio)
        self.assertEqual((restored.mode, restored.video_bitrate, restored.out_format, restored.resize),
                         ("bitrate", "1500k", "webm", "800x450"))
        for invalid in ("{", "[]", '{"mode": "unknown"}', '{"mode": ["crf"]}', '{"no_audio": 1}'):
            self.settings.write_text(invalid, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "设置文件"):
                load_preferences(self.settings)

    def test_preview_uses_shared_plan_and_does_not_write(self):
        src = self.root / "测试.mp4"
        broken = self.root / "invalid.mp4"
        src.touch()
        broken.touch()
        dest = self.root / "new"
        rows = {
            src: (VideoInfo(str(src), 10, 60, 320, 180, "h264", "", 1000), ""),
            broken: (None, "读取失败"),
        }
        cfg = CompressConfig("target_size", target_mb=10, out_format="webm")
        lines = gui_tasks.preview(cfg, str(dest), rows)
        text = "\n".join(line for tag, line in lines)
        for expected in ("测试_compressed.webm", "1370k", "libvpx-vp9", "无音频", "2 遍", "预计", "读取失败"):
            self.assertIn(expected, text)
        self.assertFalse(dest.exists())

    def test_missing_queue_file_never_becomes_a_glob_or_directory(self):
        missing = self.root / "clip[1].mp4"
        other = self.root / "clip1.mp4"
        other.write_bytes(b"not selected")
        replaced = self.root / "folder.mp4"
        replaced.mkdir()
        (replaced / "unrelated.mp4").touch()
        valid = self.root / "ready.mp4"
        valid.touch()
        valid.with_name("ready_compressed.mp4").touch()
        snapshot = {path: (None, "") for path in (missing, replaced, valid)}
        cfg = CompressConfig("crf", skip_existing=True)
        lines = gui_tasks.preview(cfg, "", snapshot)
        self.assertEqual([value for kind, value in lines if kind == "title"],
                         [missing.name, replaced.name, valid.name])
        self.assertEqual(sum(kind == "error" for kind, _ in lines), 2)
        rows = dict(zip(snapshot, ("file-1", "file-2", "file-3")))
        with patch("vcompress.service.probe") as read:
            result = gui_tasks.encode_queue(cfg, "", rows, queue.Queue(), threading.Event())
        read.assert_not_called()
        self.assertEqual([row.status for row in result.items], ["failed", "failed", "skipped"])
        self.assertEqual(other.read_bytes(), b"not selected")

    def test_folder_scan_and_batch_events_use_ids(self):
        nested = self.root / "sub"
        nested.mkdir()
        sources = [self.root / "a.mp4", nested / "b.mkv"]
        for src in sources:
            src.touch()
            src.with_name(src.stem + "_compressed" + src.suffix).touch()
        stop = threading.Event()
        self.assertEqual(len(gui_tasks.scan_folder(self.root, False, stop)), 2)
        self.assertEqual(len(gui_tasks.scan_folder(self.root, True, stop)), 4)
        scanned = gui_tasks.scan_folder(self.root, True, stop, str(nested))
        self.assertEqual(scanned, [sources[0], self.root / "a_compressed.mp4"])
        self.assertEqual(len(gui_tasks.scan_folder(nested, True, stop, str(nested))), 2)
        events = queue.Queue()
        rows = dict(zip(sources, ("file-7", "file-19")))
        batch = gui_tasks.encode_queue(CompressConfig("crf", skip_existing=True), "", rows, events, stop)
        self.assertEqual(batch.summary["skipped"], 2)
        self.assertEqual([events.get_nowait()[:2] for _ in range(4)],
                         [("start", "file-7"), ("result", "file-7"), ("start", "file-19"), ("result", "file-19")])

    def test_smoke_entry_without_tkinter_and_cli_import(self):
        script = (
            "import sys\n"
            "sys.path.append(sys.argv[1])\n"
            "sys.modules['tkinter'] = None\n"
            "from vcompress.cli import build_parser\n"
            "import compress_gui\n"
            "assert build_parser().prog == 'vcompress'\n"
            "assert compress_gui.main(['--smoke-test']) == 0\n"
            "assert compress_gui.main([]) == 1\n"
        )
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", script, str(Path(__file__).resolve().parents[1])],
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("跳过", result.stdout)
        self.assertIn("缺少 tkinter", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


@unittest.skipUnless(tk is not None, "未安装 tkinter")
class GuiWindowTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"没有可用图形显示：{exc}")
        self.root.withdraw()
        self.closed = False
        self.errors = []
        self.root.report_callback_exception = lambda kind, error, tb: self.errors.append(error)
        self.root.bind("<Destroy>", self._destroyed)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.app = VideoCompressApp(self.root, settings_path=self.folder / "settings", check_tools=False)
        self.src = self.folder / "good.mp4"
        self.src.write_bytes(b"original")
        self.info = VideoInfo(str(self.src), 8, 5, 1920, 1080, "h264", "aac", 500000)

    def _destroyed(self, event):
        if event.widget is self.root:
            self.closed = True

    def pump_until(self, condition):
        deadline = time.monotonic() + 15
        while not condition() and time.monotonic() < deadline and not self.closed:
            self.root.update()
            if self.errors:
                raise self.errors[0]
            if not self.closed:
                self.root.tk.call("after", 10)
        self.assertTrue(condition(), "GUI 等待后台事件超时")

    def tearDown(self):
        if not self.closed:
            with patch("vcompress.gui.messagebox.askyesno", return_value=True):
                self.app._on_close()
                self.pump_until(lambda: self.closed)
        self.assertFalse(self.errors, self.errors)
        self.assertFalse(self.app._pending)
        del self.app, self.root
        gc.collect()

    def test_modes_and_live_controls(self):
        self.assertTrue(self.app.start_btn.instate(["disabled"]))
        self.app.mode_var.set("crf")
        self.app._on_mode_change()
        self.app.params["crf"].set("0")
        self.app.format_var.set("WEBM")
        self.app.policy_var.set(POLICIES[2])
        self.app.no_audio_var.set(True)
        self.app._sync_controls()
        self.assertTrue(self.app.audio_box.instate(["disabled"]))
        cfg = self.app._build_config()
        self.assertEqual((cfg.mode, cfg.crf, cfg.out_format, cfg.skip_existing), ("crf", 0, "webm", True))
        self.app.mode_var.set("bitrate")
        self.app._on_mode_change()
        self.assertEqual(self.app._build_config().video_bitrate, "1500k")
        self.app.mode_var.set("crf")
        self.app._on_mode_change()
        self.assertEqual(self.app._build_config().crf, 0)
        self.app._save_settings()
        self.assertFalse(load_preferences(self.app.settings_path).skip_existing)
        self.app.params["crf"].set("invalid")
        with self.assertRaisesRegex(ValueError, "CRF"):
            self.app._build_config()

    def test_remove_during_probe_invalid_and_duplicate_rows(self):
        old, invalid = self.folder / "slow.mp4", self.folder / "invalid.mp4"
        old.touch()
        invalid.touch()
        started, release = threading.Event(), threading.Event()
        threads = []

        def probe(path, **kwargs):
            threads.append(threading.get_ident())
            if path == old:
                started.set()
                release.wait(10)
                return VideoInfo(str(path), 40, 50, 10, 20, "wrong", "", 0)
            if path == invalid:
                raise ProbeError("无效文件")
            return self.info

        with patch("vcompress.gui.probe", side_effect=probe):
            self.app._add_paths([old, self.src, self.src])
            self.pump_until(started.is_set)
            stale, live = self.app.rows
            self.app.tree.selection_set(stale)
            self.app._remove_selected()
            self.app._add_paths([invalid])
            release.set()
            self.pump_until(lambda: not self.app._pending)
        self.assertNotIn(threading.get_ident(), threads)
        self.assertNotIn(stale, self.app.rows)
        self.assertEqual(len(self.app.rows), 2)
        self.assertEqual(self.app.tree.set(live, "编码"), "H264")
        last = list(self.app.rows)[-1]
        self.assertEqual(self.app.tree.set(last, "状态"), "读取失败")
        self.assertIn("无效文件", self.app.rows[last].problem)
        self.assertFalse(self.app.start_btn.instate(["disabled"]))
        self.app._clear_list()
        self.assertFalse(self.app.rows)

    def test_readding_replaced_path_retires_the_old_row_and_probe(self):
        replacement = self.folder / "replacement.mp4"
        replacement.write_bytes(b"new file")
        updated = VideoInfo(str(self.src), 8, 3, 320, 180, "vp9", "", 500000)
        started, release = threading.Event(), threading.Event()

        def probe(path, **kwargs):
            if not started.is_set():
                started.set()
                release.wait(10)
                return self.info
            return updated

        with patch("vcompress.gui.probe", side_effect=probe):
            self.app._add_paths([self.src])
            self.pump_until(started.is_set)
            old, = self.app.rows
            try:
                replacement.replace(self.src)
                self.app._add_paths([self.src])
            finally:
                release.set()
            self.pump_until(lambda: not self.app._pending)
        self.assertNotIn(old, self.app.rows)
        current, = self.app.rows
        self.assertIs(self.app.rows[current].info, updated)
        (self.folder / "good_compressed.mp4").touch()
        self.app.policy_var.set(POLICIES[2])
        self.app._start()
        self.pump_until(lambda: not self.app._running)
        self.assertEqual(self.app.tree.set(current, "状态"), "已跳过")
        self.assertEqual(self.app.progress_var.get(), 100)

    def test_finish_updates_progress_and_per_file_results(self):
        with patch("vcompress.gui.probe", return_value=self.info):
            self.app._add_paths([self.src])
            self.pump_until(self.app._ready)

        def write_video(cmd, duration, number, passes, callback, stop):
            callback(52, "speed=3.0x")
            Path(cmd[-1]).write_bytes(b"encoded")

        with patch("vcompress.service.probe", return_value=self.info), \
                patch("vcompress.engine.find_tool", return_value="ffmpeg"), \
                patch("vcompress.engine.run_ffmpeg", side_effect=write_video):
            self.app.mode_var.set("crf")
            self.app._on_mode_change()
            self.app._start()
            self.assertTrue(self.app.add_btn.instate(["disabled"]))
            self.app._clear_list()
            self.assertEqual(len(self.app.rows), 1)
            self.pump_until(lambda: not self.app._running)
        self.assertEqual(self.app.progress_var.get(), 100)
        self.assertEqual(self.app.tree.set(next(iter(self.app.rows)), "状态"), "已完成")
        self.assertFalse(self.app.add_btn.instate(["disabled"]))
        self.assertEqual((self.folder / "good_compressed.mp4").read_bytes(), b"encoded")

    def test_close_waits_for_real_silent_child_and_cleanup(self):
        started = threading.Event()
        children = []
        original_popen = subprocess.Popen

        def start(*args, **kwargs):
            proc = original_popen(*args, **kwargs)
            children.append(proc)
            started.set()
            return proc

        def simulate(command, *args):
            log = Path(command[command.index("-passlogfile") + 1])
            log.with_suffix(".log").write_bytes(b"stats")
            run_ffmpeg([sys.executable, "-c", "import time; time.sleep(20)"], *args)

        with patch("vcompress.gui.probe", return_value=self.info):
            self.app._add_paths([self.src])
            self.pump_until(self.app._ready)
        with patch("vcompress.service.probe", return_value=self.info), \
                patch("vcompress.engine.find_tool", return_value="ffmpeg"), \
                patch("vcompress.engine.run_ffmpeg", side_effect=simulate), \
                patch("vcompress.process.subprocess.Popen", side_effect=start), \
                patch("vcompress.gui.messagebox.askyesno", return_value=True):
            self.app._start()
            self.pump_until(started.is_set)
            self.app._on_close()
            self.pump_until(lambda: self.closed)
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].returncode)
        self.assertEqual(list(self.folder.iterdir()), [self.src])
