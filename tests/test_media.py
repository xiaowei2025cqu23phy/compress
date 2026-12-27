import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from vcompress import discovery
from vcompress.errors import Cancelled, ProbeError, ToolError
from vcompress.media import parse_probe, parse_time, probe


def completed(text="", code=0, stderr=""):
    return subprocess.CompletedProcess(["tool"], code, text, stderr)


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bin = self.root / "good tools"
        self.bin.mkdir()
        self.ffmpeg = self.bin / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
        self.ffprobe = self.bin / ("ffprobe.exe" if os.name == "nt" else "ffprobe")
        for path in (self.ffmpeg, self.ffprobe):
            path.touch()
        env = patch.dict(os.environ, {"FFMPEG_PATH": "", "FFPROBE_PATH": "", "PATH": str(self.root)})
        env.start()
        self.addCleanup(env.stop)
        common = patch.object(discovery, "_common_dirs", return_value=[])
        common.start()
        self.addCleanup(common.stop)

    def test_import_is_silent_and_does_not_start_a_process(self):
        code = (
            "import subprocess, sys\n"
            "sys.path.append(sys.argv[1])\n"
            "def fail(*a, **k): raise AssertionError('unexpected tool launch')\n"
            "subprocess.Popen = fail\n"
            "import vcompress, compress\n"
            "assert 'tkinter' not in sys.modules\n"
            "assert compress.__version__ == '2.0.0'\n"
        )
        # Load the checkout in a fresh interpreter, without site hooks, ambient PYTHONPATH or .pyc writes.
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", code, str(Path(__file__).resolve().parents[1])],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((result.stdout, result.stderr), ("", ""))

    @patch("vcompress.discovery.capture")
    def test_env_directory_companion_executable_and_cache(self, capture):
        os.environ["FFMPEG_PATH"] = str(self.bin)
        capture.side_effect = [completed("ffmpeg version 6"), completed("ffprobe version 6")]
        self.assertEqual(discovery.find_tool("ffmpeg"), str(self.ffmpeg))
        self.assertEqual(discovery.find_tool("ffmpeg"), str(self.ffmpeg))
        self.assertEqual(discovery.find_tool("ffprobe"), str(self.ffprobe))
        self.assertEqual(capture.call_count, 2)
        renamed = self.root / "my custom tool.exe"
        renamed.touch()
        os.environ["FFMPEG_PATH"] = str(renamed)
        os.environ["FFPROBE_PATH"] = str(self.ffprobe)
        capture.side_effect = [completed("ffmpeg version 7"), completed("ffprobe version 6")]
        self.assertEqual(discovery.find_tool("ffmpeg"), str(renamed))
        self.assertEqual(discovery.find_tool("ffprobe"), str(self.ffprobe))

    @patch("vcompress.discovery.capture")
    def test_bad_path_candidate_does_not_hide_good_copy(self, capture):
        broken = self.root / self.ffmpeg.name
        broken.touch()
        os.environ["PATH"] = os.pathsep.join((str(self.root), str(self.bin)))
        capture.side_effect = [completed(code=0xC0000135), completed("ffmpeg version 7.1")]
        self.assertEqual(discovery.find_tool("ffmpeg"), str(self.ffmpeg))
        self.assertEqual([call.args[0][0] for call in capture.call_args_list], [str(broken), str(self.ffmpeg)])

    @patch("vcompress.discovery.capture")
    def test_cold_start_with_automatic_and_explicit_paths(self, capture):
        stop = threading.Event()

        def slow_version(args, *, timeout, stop_event):
            self.assertIs(stop_event, stop)
            if timeout < 40:
                raise subprocess.TimeoutExpired(args, timeout)
            self.assertLessEqual(timeout, 60)
            return completed("ffprobe version 7.1")

        capture.side_effect = slow_version
        os.environ["PATH"] = str(self.bin)
        self.assertEqual(discovery.find_tool("ffprobe", stop), str(self.ffprobe))
        self.assertEqual(discovery.find_tool("ffprobe", stop), str(self.ffprobe))
        self.assertEqual(capture.call_count, 2)  # 首次快速检查、一次延长重试，之后命中缓存。
        os.environ["FFPROBE_PATH"] = str(self.ffprobe)
        self.assertEqual(discovery.find_tool("ffprobe", stop), str(self.ffprobe))
        self.assertEqual(capture.call_count, 3)

    @patch("vcompress.discovery.capture")
    def test_timeout_does_not_hold_up_a_working_fallback(self, capture):
        (self.root / self.ffmpeg.name).touch()
        os.environ["PATH"] = os.pathsep.join((str(self.root), str(self.bin)))
        capture.side_effect = [subprocess.TimeoutExpired("ffmpeg", 6), completed("ffmpeg version 7.1")]
        self.assertEqual(discovery.find_tool("ffmpeg"), str(self.ffmpeg))
        self.assertEqual([call.kwargs["timeout"] for call in capture.call_args_list], [6, 6])

    @patch("vcompress.discovery.capture")
    def test_only_one_long_retry_and_only_for_timeouts(self, capture):
        (self.root / self.ffprobe.name).touch()
        os.environ["PATH"] = os.pathsep.join((str(self.root), str(self.bin)))
        capture.side_effect = subprocess.TimeoutExpired("ffprobe", 6)
        with self.assertRaisesRegex(ToolError, "超时"):
            discovery.find_tool("ffprobe")
        self.assertEqual([call.kwargs["timeout"] for call in capture.call_args_list], [6, 6, 60])
        capture.reset_mock()
        capture.side_effect = [completed(code=0xC0000135), completed("ffmpeg version 7")]
        with self.assertRaisesRegex(ToolError, "DLL"):
            discovery.find_tool("ffprobe")
        self.assertEqual(capture.call_count, 2)

    @patch("vcompress.discovery.capture")
    def test_explicit_broken_override_is_not_silently_ignored(self, capture):
        os.environ["FFPROBE_PATH"] = str(self.ffprobe)
        for outcome, message in (
            (completed("ffmpeg version 4"), "不符"),
            (completed(code=0xC0000135), "DLL"),
            (FileNotFoundError("bad tool"), "bad tool"),
            (subprocess.TimeoutExpired("ffprobe", 6), "超时"),
        ):
            capture.side_effect = [outcome]
            with self.subTest(outcome=outcome), self.assertRaisesRegex(ToolError, message):
                discovery.find_tool("ffprobe")
        os.environ["FFMPEG_PATH"] = str(self.root / "absent")
        with self.assertRaisesRegex(ToolError, "FFMPEG_PATH"):
            discovery.find_tool("ffmpeg")
        self.assertEqual(discovery.legacy_tool("ffmpeg"), "ffmpeg")
        stop = threading.Event()
        stop.set()
        with self.assertRaises(Cancelled):
            discovery.find_tool("ffmpeg", stop)


class ProbeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "- 中文 Clip.MP4"
        self.path.write_bytes(b"12345678")

    def test_cover_rotation_fps_and_audio(self):
        sample = {
            "streams": [
                {"index": 0, "codec_type": "video", "disposition": {"attached_pic": 1, "default": 1}},
                {"index": 1, "codec_type": "subtitle"},
                {"index": 2, "codec_type": "audio", "codec_name": "mp3"},
                {"index": 3, "codec_type": "video", "codec_name": "h264",
                 "width": 1920, "height": 1080, "duration": "N/A", "duration_ts": "180000",
                 "time_base": "1/90000", "avg_frame_rate": "0/0", "r_frame_rate": "30000/1001",
                 "side_data_list": [{"rotation": -90}], "tags": {"rotate": "180"}},
                {"index": 4, "codec_type": "audio", "disposition": {"default": "1"},
                 "codec_name": "aac", "bit_rate": "96000", "channels": 2, "sample_rate": "44100"},
            ],
            "format": {"duration": "NaN", "size": "N/A", "bit_rate": None},
        }
        info = parse_probe(json.dumps(sample), self.path)
        self.assertEqual((info.video_index, info.audio_index), (3, 4))
        self.assertEqual((info.width, info.height, info.rotation), (1080, 1920, 270))
        self.assertEqual((info.size_bytes, info.duration, info.bit_rate, info.container), (8, 2.0, 32, "mp4"))
        self.assertAlmostEqual(info.fps, 29.97, places=2)
        self.assertEqual((info.audio_codec, info.audio_bps, info.audio_channels, info.sample_rate),
                         ("aac", 96000, 2, 44100))

    def test_metadata_fallbacks_and_unknown_audio_codec(self):
        data = {
            "streams": [None, {"codec_type": "video", "width": "720", "height": 1280,
                                "tags": {"rotate": "90", "DURATION-eng": "01:02:03.5"}},
                        {"codec_type": "audio", "tags": {"BPS": "124000"}}],
            "format": {"size": "12345", "bit_rate": "54321"},
        }
        info = parse_probe(data, self.path)
        self.assertTrue(info.has_audio)
        self.assertEqual(info.audio_bps, 124_000)
        self.assertEqual((info.width, info.height), (1280, 720))
        self.assertEqual((info.duration, info.duration_str), (3723.5, "1:02:03"))
        self.assertEqual((info.size_bytes, info.bit_rate), (12345, 54321))
        data["streams"][1] = {"codec_type": "video", "avg_frame_rate": "24/1", "nb_frames": "120"}
        self.assertEqual(parse_probe(data, self.path).duration, 5)
        data["streams"][1]["nb_frames"] = "N/A"
        data["streams"][2]["duration"] = "4.25"
        self.assertEqual(parse_probe(data, self.path).duration, 4.25)

    def test_default_stream_unknown_values_silent(self):
        data = {"streams": [{"codec_type": "video"}, {"codec_type": "video", "index": 7,
                "width": "N/A", "height": "nan", "disposition": {"default": True},
                "avg_frame_rate": "inf", "tags": None, "side_data_list": ["bad"]}], "format": None}
        info = parse_probe(data, self.path)
        self.assertEqual(info.video_index, 7)
        self.assertFalse(info.has_audio)
        self.assertEqual((info.fps, info.duration, info.width, info.height), (0, 0, 0, 0))
        self.assertEqual(parse_time("2:05.25"), 125.25)
        for invalid in ("10:ab", "NaN", "", "1:2:3:4", "-00:00:03.0"):
            self.assertEqual(parse_time(invalid), 0)

    def test_invalid_json_missing_stream_and_audio_only(self):
        for data in (
            "{broken", "[]", None, {"streams": None}, {"streams": [{"codec_type": "audio"}]},
            {"streams": [{"codec_type": "video", "disposition": {"attached_pic": "1"}}]},
        ):
            with self.subTest(data=data), self.assertRaises(ProbeError):
                parse_probe(data, self.path)

    @patch("vcompress.media.find_tool", return_value="ffprobe")
    @patch("vcompress.media.capture")
    def test_probe_errors_and_arguments(self, capture, find):
        with self.assertRaises(ProbeError):
            probe(self.path.with_suffix(".missing"))
        find.assert_not_called()
        capture.side_effect = [
            completed(code=1, stderr="invalid stream"), subprocess.TimeoutExpired("probe", 2),
            OSError("can't start"), completed('{"streams":[{"codec_type":"video"}]}'),
        ]
        for reason in ("invalid stream", "超时", "can't start"):
            with self.assertRaisesRegex(ProbeError, reason):
                probe(self.path)
        self.assertEqual(probe(self.path).size_bytes, 8)
        args = capture.call_args.args[0]
        self.assertEqual(args[-2:], ["-i", str(self.path.absolute())])
        self.assertEqual(args[args.index("-protocol_whitelist") + 1], "file")
