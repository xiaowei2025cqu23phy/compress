import math
import os
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from vcompress.commands import build_ffmpeg_cmd, command_for
from vcompress.models import MIB, PRESETS, CompressConfig, VideoInfo
from vcompress.planning import (
    CONTAINERS,
    _audio_bps_for_size,
    _parse_bitrate,
    calc_video_bitrate,
    make_plan,
    normalize_resize,
    validate_config,
)


INFO = VideoInfo("相机 video.mp4", 30 * MIB, 60, 1920, 1080, "h264", "aac", 4_000_000,
                 192_000, "mp4", video_index=2, audio_index=3)


class RateTests(unittest.TestCase):
    def test_decimal_units_and_invalid_rates(self):
        for text, expected in (
            ("1.5M", 1_500_000), (" 192 K ", 192_000), ("1g", 10**9),
            ("1.001k", 1001), ("800", 800), ("0.5m", 500_000),
        ):
            with self.subTest(text=text):
                self.assertEqual(_parse_bitrate(text), expected)
        for invalid in ("", "0", "0.0k", "-1", "1e6", "2Mb", "NaN", "inf", ".5M", "9" * 5000, None):
            with self.subTest(invalid=str(invalid)[:20]), self.assertRaises(ValueError):
                _parse_bitrate(invalid)

    def test_budget_reserves_overhead_and_requested_audio(self):
        video = calc_video_bitrate(INFO, 10, 128_000)
        self.assertEqual(video, "1242k")
        cfg = CompressConfig("target_size", target_mb=10)
        for fmt in ("mp4", "webm", "mkv"):
            plan = make_plan(cfg, INFO, f"out.{fmt}")
            self.assertEqual(plan.passes, 2)
            self.assertEqual(plan.video_bitrate, video)
            self.assertEqual(plan.audio_bps, 128_000)
            self.assertLessEqual(plan.estimated_bytes, 10 * MIB)
            self.assertGreater(plan.estimated_bytes, 9.98 * MIB)
        ts_plan = make_plan(cfg, INFO, "out.ts")
        self.assertLess(_parse_bitrate(ts_plan.video_bitrate), _parse_bitrate(video))
        self.assertEqual(_audio_bps_for_size(cfg, replace(INFO, audio_codec="opus"), "webm"), 128_000)
        self.assertEqual(_audio_bps_for_size(replace(cfg, no_audio=True), INFO, "mp4"), 0)
        silent = replace(INFO, audio_codec="", audio_index=None)
        self.assertEqual(make_plan(cfg, silent, "out.mp4").video_bitrate, "1370k")

    def test_budget_floor_is_rejection_not_clamping(self):
        minimum = 228_000 * INFO.duration / (8 * MIB * 0.98)
        self.assertEqual(calc_video_bitrate(INFO, minimum, 128_000), "100k")
        for mb in (minimum - 0.0001, 0.01, -1, 0, math.inf, math.nan, 1e300):
            with self.subTest(mb=mb), self.assertRaises(ValueError):
                calc_video_bitrate(INFO, mb, 128_000)
        for duration in (0, -1, math.nan, math.inf):
            with self.assertRaises(ValueError):
                calc_video_bitrate(replace(INFO, duration=duration), 20, 0)
        with self.assertRaises(ValueError):
            calc_video_bitrate(INFO, 2, -100)

    def test_round_trip_at_integer_bitrate_boundaries(self):
        for duration in (1, 12.25, 60, 289, 578, 3600):
            info = replace(INFO, duration=duration)
            for video in (100, 101, 1500):
                budget = (video * 1000 + 128_000) * duration / (8 * MIB * 0.98)
                self.assertEqual(calc_video_bitrate(info, budget, 128_000), f"{video}k")
        with self.assertRaisesRegex(ValueError, "时长"):
            calc_video_bitrate(replace(INFO, duration=1e308), 1, 128_000)
        plan = make_plan(CompressConfig("bitrate", video_bitrate="100k"), replace(INFO, duration=1e308), "out.mp4")
        self.assertIsNone(plan.estimated_bytes)

    def test_resize_and_odd_source(self):
        self.assertEqual(normalize_resize(" 1281 × 721 "), "1280x720")
        self.assertEqual(normalize_resize("5X7"), "4x6")
        self.assertEqual(normalize_resize(None), "")
        for bad in ("0x20", "5x3", "2:4", "1920", "15x100000", "a", "-2x720"):
            with self.assertRaises(ValueError):
                normalize_resize(bad)
        odd = replace(INFO, width=1279, height=719)
        self.assertEqual(make_plan(CompressConfig("crf"), odd, "new.mkv").resize, "1278x718")

    def test_validate_copy_and_reject_invalid_config(self):
        source = CompressConfig("bitrate", video_bitrate=" 1.5 m", out_format=".MKV", resize="501x601")
        valid = validate_config(source)
        self.assertEqual((valid.video_bitrate, valid.out_format, valid.resize), ("1500k", "mkv", "500x600"))
        self.assertEqual(source.resize, "501x601")
        for cfg in (
            CompressConfig("unknown"), CompressConfig("crf", crf=-1), CompressConfig("crf", crf=52),
            CompressConfig("crf", crf=20.5), CompressConfig("bitrate", video_bitrate="0"),
            CompressConfig("bitrate", video_bitrate="999"), CompressConfig("target_size", target_mb=math.nan),
            CompressConfig("crf", preset="wrong"), CompressConfig("crf", audio_bitrate="5000k"),
            CompressConfig("crf", overwrite=True, skip_existing=True),
            CompressConfig("crf", out_format="../mp4"), CompressConfig("crf", out_format="avi"),
        ):
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                validate_config(cfg)
        for crf in (0, 51):
            self.assertEqual(validate_config(CompressConfig("crf", crf=crf)).crf, crf)
        with self.assertRaisesRegex(ValueError, "不一致"):
            make_plan(valid, INFO, "out.mp4")
        with self.assertRaisesRegex(ValueError, "不支持"):
            make_plan(CompressConfig("crf"), INFO, "out.wmv")


def option(command, key):
    return command[command.index(key) + 1]


class CommandTests(unittest.TestCase):
    def test_all_containers_and_modes(self):
        expected = {
            "mp4": "mp4", "mov": "mov", "m4v": "mp4", "mkv": "matroska", "webm": "webm",
            "flv": "flv", "ts": "mpegts", "m2ts": "mpegts", "mts": "mpegts",
        }
        self.assertEqual(set(CONTAINERS), expected.keys())
        for ext, muxer in expected.items():
            for mode in ("crf", "bitrate", "target_size"):
                with self.subTest(ext=ext, mode=mode):
                    cfg = CompressConfig(mode, target_mb=9, video_bitrate="800k", two_pass=False)
                    plan = make_plan(cfg, INFO, f"out.{ext}")
                    self.assertEqual(plan.passes, 1)
                    cmd = command_for(plan, "ffmpeg", plan.output)
                    self.assertEqual(option(cmd, "-f"), muxer)
                    self.assertEqual(option(cmd, "-c:v"), "libvpx-vp9" if ext == "webm" else "libx264")
                    self.assertEqual(option(cmd, "-c:a"), "libopus" if ext == "webm" else "aac")
                    self.assertEqual(option(cmd, "-b:a"), "128k")
                    self.assertEqual("+faststart" in cmd, ext in ("mp4", "mov", "m4v"))
                    self.assertEqual("-mpegts_m2ts_mode" in cmd, ext in ("m2ts", "mts"))
                    self.assertEqual("-preset" in cmd, ext != "webm")
                    self.assertEqual("-crf" in cmd, mode == "crf")
                    if mode == "crf" and ext == "webm":
                        self.assertEqual(option(cmd, "-b:v"), "0")
                    elif mode != "crf":
                        self.assertEqual(option(cmd, "-b:v"), plan.video_bitrate)
                    self.assertNotIn("-pass", cmd)
                    self.assertIn("-n", cmd)
                    self.assertNotIn("-y", cmd)
                    self.assertIn("-xerror", cmd)
                    self.assertEqual(option(cmd, "-abort_on"), "empty_output_stream")
                    self.assertEqual([cmd[i+1] for i, item in enumerate(cmd) if item == "-map"], ["0:2", "0:3"])
                    for switch in ("-nostdin", "-hide_banner", "-nostats", "-sn", "-dn", "yuv420p"):
                        self.assertIn(switch, cmd)
                    self.assertEqual(option(cmd, "-progress"), "pipe:1")
                    self.assertEqual(option(cmd, "-protocol_whitelist"), "file")
                    self.assertEqual(option(cmd, "-i"), str(Path(INFO.path).absolute()))

    @patch("vcompress.commands.legacy_tool", return_value="ffmpeg")
    def test_two_pass_legacy_signature(self, _):
        for preset in PRESETS:
            for ext in ("webm", "mp4"):
                cfg = CompressConfig("target_size", 10, preset=preset, resize="1279x719", dry_run=True)
                first = build_ffmpeg_cmd(cfg, INFO, f"out.{ext}", 1, "pass log")
                second = build_ffmpeg_cmd(cfg, INFO, f"out.{ext}", 2, "pass log")
                self.assertEqual(first[-3:], ["-f", "null", os.devnull])
                self.assertEqual(first.count("-map"), 1)
                self.assertIn("-an", first)
                self.assertNotIn("-c:a", first)
                self.assertNotIn("-movflags", first)
                self.assertNotIn("-abort_on", first)
                self.assertNotIn("-an", second)
                for n, cmd in enumerate((first, second), 1):
                    self.assertEqual(option(cmd, "-pass"), str(n))
                    self.assertEqual(option(cmd, "-passlogfile"), "pass log")
                    self.assertEqual(option(cmd, "-vf"), "scale=1278:718")
                    self.assertEqual(option(cmd, "-b:v"), "1242k")
                self.assertEqual(second[-1], f"out.{ext}")

    def test_silent_and_multichannel_audio(self):
        for info, mute in ((INFO, True), (replace(INFO, audio_index=None, audio_codec=""), False)):
            plan = make_plan(CompressConfig("crf", no_audio=mute), info, "out.mp4")
            cmd = command_for(plan, "ffmpeg", plan.output)
            self.assertEqual(cmd.count("-map"), 1)
            self.assertIn("-an", cmd)
            self.assertNotIn("-b:a", cmd)
            self.assertIsNone(plan.estimated_bytes)
        plan = make_plan(CompressConfig("crf"), replace(INFO, audio_channels=6), "out.webm")
        self.assertEqual(option(command_for(plan, "ffmpeg", plan.output), "-ac"), "2")

    def test_reject_bad_pass_combinations(self):
        with self.assertRaisesRegex(ValueError, "同一文件"):
            build_ffmpeg_cmd(CompressConfig("crf", overwrite=True), INFO, INFO.path)
        plan = make_plan(CompressConfig("target_size", 10), INFO, "out.mp4")
        for number, log in ((1, None), (3, Path("log"))):
            with self.assertRaises(ValueError):
                command_for(plan, "ffmpeg", plan.output, number, log)
        crf = make_plan(CompressConfig("crf"), INFO, "out.mkv")
        with self.assertRaises(ValueError):
            command_for(crf, "ffmpeg", crf.output, 1, Path("log"))
