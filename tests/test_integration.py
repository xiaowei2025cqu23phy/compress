"""用实际的本地工具生成和检查短视频。没有工具的开发环境仍能运行全部单元测试。"""

import io
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import compress
from vcompress import CompressConfig, plan_jobs, probe, run_batch, run_job
from vcompress.cli import main
from vcompress.commands import command_for
from vcompress.discovery import find_tool
from vcompress.errors import ToolError
from vcompress.process import capture


def check_tools():
    try:
        ffmpeg = find_tool("ffmpeg")
        find_tool("ffprobe")
        result = capture([ffmpeg, "-hide_banner", "-encoders"], timeout=15)
        if result.returncode:
            return "", set(), f"无法查询 FFmpeg 编码器：{result.stderr.strip()}"
        encoders = {parts[1] for line in result.stdout.splitlines() if len(parts := line.split()) >= 2}
        if not {"aac", "libx264"} <= encoders:
            return "", set(), "生成样本需要 libx264 与 aac"
        return ffmpeg, encoders, ""
    except (OSError, ToolError, subprocess.TimeoutExpired) as exc:
        return "", set(), f"FFmpeg 工具不可用：{exc}"


FFMPEG, ENCODERS, SKIP_REASON = check_tools()


@unittest.skipUnless(FFMPEG, SKIP_REASON)
class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="vcompress-集成 测试-")
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.src = cls.root / "彩色 test.mp4"
        result = capture([
            FFMPEG, "-v", "error", "-nostdin", "-f", "lavfi",
            "-i", "testsrc2=size=320x180:rate=25:duration=3",
            "-f", "lavfi", "-i", "sine=frequency=520:sample_rate=44100:duration=3",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "96k", str(cls.src),
        ], timeout=45)
        if result.returncode:
            raise RuntimeError(f"生成测试视频失败：{result.stderr}")
        cls.original = cls.src.read_bytes()

    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(folder.cleanup)
        self.out = Path(folder.name)

    def tearDown(self):
        self.assertEqual(self.src.read_bytes(), self.original)
        self.assertFalse(list(self.out.rglob(".vcompress-*")))

    def test_crf_resize_no_audio_then_silent_input(self):
        output = self.out / "无声.mkv"
        cfg = CompressConfig("crf", crf=27, preset="ultrafast", no_audio=True, resize="161x91")
        percentages = []
        success = compress.compress_single(
            cfg, str(self.src), str(output), lambda pct, _: percentages.append(pct), True
        )
        self.assertTrue(success)
        self.assertEqual(percentages, sorted(percentages))
        self.assertEqual(percentages[-1], 100)
        info = probe(output)
        self.assertEqual((info.width, info.height, info.video_codec), (160, 90, "h264"))
        self.assertAlmostEqual(info.fps, 25, delta=0.2)
        self.assertFalse(info.has_audio)
        silent_cfg = CompressConfig("bitrate", video_bitrate="200k", out_format="m4v", preset="ultrafast")
        result = run_job(silent_cfg, plan_jobs(silent_cfg, [output])[0])
        self.assertEqual(result.audio_bps, 0)
        self.assertFalse(probe(result.output).has_audio)

    def test_two_pass_budget_overwrite_and_skip(self):
        dest = self.out / "完成.mp4"
        dest.write_bytes(b"keep me")
        cfg = CompressConfig("target_size", target_mb=0.18, audio_bitrate="64k", preset="fast", overwrite=True)
        steps = []
        result = run_job(cfg, plan_jobs(cfg, [self.src], dest)[0], progress_cb=lambda p, t: steps.append((p, t)))
        self.assertEqual(result.passes, 2)
        self.assertTrue(any(p == 50 and "1/2" in label for p, label in steps))
        self.assertEqual(steps[-1][0], 100)
        info = probe(dest)
        self.assertEqual((info.video_codec, info.audio_codec), ("h264", "aac"))
        self.assertAlmostEqual(info.duration, 3, delta=0.2)
        self.assertAlmostEqual(info.size_mb, cfg.target_mb, delta=cfg.target_mb * 0.18)
        before = dest.read_bytes()
        self.assertLess(before.index(b"moov"), before.index(b"mdat"))
        skip = CompressConfig("crf", skip_existing=True)
        self.assertEqual(run_job(skip, plan_jobs(skip, [self.src], dest)[0]).status, "skipped")
        self.assertEqual(dest.read_bytes(), before)
        rejected = run_batch(cfg, plan_jobs(cfg, [self.src], self.src))
        self.assertEqual(rejected.summary["fail"], 1)

    def test_target_single_pass_and_mov(self):
        cfg = CompressConfig("target_size", target_mb=0.16, two_pass=False, preset="ultrafast", out_format="mov")
        item = run_job(cfg, plan_jobs(cfg, [self.src], self.out)[0])
        self.assertEqual(item.passes, 1)
        self.assertNotIn("-pass", item.commands[0])
        info = probe(item.output)
        self.assertEqual((info.container, info.video_codec, info.audio_codec), ("mov", "h264", "aac"))
        self.assertAlmostEqual(info.duration, 3, delta=0.2)

    @unittest.skipUnless("png" in ENCODERS, "生成封面需要 PNG 编码器")
    def test_rotation_cover_art_and_second_default_audio_track(self):
        source = self.out / "- [封面] 影片.mp4"
        # 使用两个不同的采样率，以便回读验证选的是第二条音轨。
        prefix = [FFMPEG, "-nostdin", "-v", "error"]
        streams = [
            "-i", str(self.src), "-f", "lavfi", "-i", "sine=sample_rate=48000:duration=3",
            "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=1:d=1",
            "-map", "0:v", "-map", "0:a", "-map", "1:a", "-map", "2:v",
            "-c", "copy", "-c:a:1", "aac", "-c:v:1", "png", "-threads:v:1", "1",
            "-disposition:a:0", "0", "-disposition:a:1", "default", "-disposition:v:1", "attached_pic",
        ]
        setup = capture([*prefix, "-display_rotation:v:0", "90", *streams, str(source)], timeout=45)
        if setup.returncode and "display_rotation" in setup.stderr:
            # 旧版 FFmpeg 在复制视频流时通过 rotate 元数据写入旋转矩阵。
            setup = capture([*prefix, *streams, "-metadata:s:v:0", "rotate=90", str(source)], timeout=45)
        self.assertEqual(setup.returncode, 0, setup.stderr)
        info = probe(source)
        self.assertEqual((info.width, info.height, info.audio_index, info.sample_rate), (180, 320, 2, 48000))
        cfg = CompressConfig("crf", preset="ultrafast")
        result = run_job(cfg, plan_jobs(cfg, [source])[0])
        output = probe(result.output)
        self.assertEqual((output.width, output.height, output.rotation), (180, 320, 0))
        self.assertEqual((output.audio_index, output.sample_rate), (1, 48000))
        for path, expected in ((source, (4, 1)), (result.output, (2, 0))):
            data = capture([find_tool("ffprobe"), "-v", "error", "-print_format", "json",
                            "-show_streams", str(path)], timeout=30)
            self.assertEqual(data.returncode, 0, data.stderr)
            tracks = json.loads(data.stdout)["streams"]
            self.assertEqual((len(tracks), sum(t["disposition"]["attached_pic"] for t in tracks)), expected)

    @unittest.skipUnless({"libvpx-vp9", "libopus"} <= ENCODERS, "缺少 VP9 或 Opus 编码器")
    def test_vp9_opus_two_pass(self):
        cfg = CompressConfig("target_size", target_mb=0.15, audio_bitrate="64k", preset="ultrafast",
                             out_format="webm")
        result = run_job(cfg, plan_jobs(cfg, [self.src], self.out)[0])
        info = probe(result.output)
        self.assertEqual((info.video_codec, info.audio_codec), ("vp9", "opus"))
        self.assertAlmostEqual(info.size_mb, cfg.target_mb, delta=cfg.target_mb * 0.25)
        self.assertAlmostEqual(info.duration, 3, delta=0.2)

    def test_recursive_batch_failure_numbering_and_real_report(self):
        for folder in ("a", "b"):
            (self.out / folder).mkdir()
            shutil.copyfile(self.src, self.out / folder / "same.mp4")
        (self.out / "a" / "bad.mp4").write_bytes(b"invalid video stream")
        target, report = self.out / "result", self.out / "report.json"
        stderr = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
            code = main([
                "-i", str(self.out), str(self.out / "b" / "same.mp4"), "-r", "-y", "-o", str(target),
                "--format", "flv", "--preset", "ultrafast", "--bitrate", "360k", "--report", str(report),
            ])
        self.assertEqual(code, 1, stderr.getvalue())
        data = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual([item["status"] for item in data["files"]], ["failed", "success", "success"])
        self.assertEqual(data["summary"]["total"], 3)
        expected = {target / "same_compressed.flv", target / "same_compressed_2.flv"}
        self.assertEqual(set(target.iterdir()), expected)
        for path in expected:
            info = probe(path)
            self.assertEqual((info.video_codec, info.audio_codec), ("h264", "aac"))
        saved = 2 * self.src.stat().st_size - sum(p.stat().st_size for p in expected)
        self.assertEqual(data["summary"]["saved_bytes"], saved)

    def test_transport_stream_muxers(self):
        for ext in ("ts", "m2ts", "mts"):
            with self.subTest(ext=ext):
                cfg = CompressConfig("crf", preset="ultrafast", out_format=ext)
                result = run_job(cfg, plan_jobs(cfg, [self.src], self.out)[0])
                info = probe(result.output)
                self.assertEqual((info.video_codec, info.audio_codec), ("h264", "aac"))
                self.assertAlmostEqual(info.duration, 3, delta=0.2)
                self.assertEqual(Path(result.output).stat().st_size % (188 if ext == "ts" else 192), 0)

    def test_cancel_real_two_pass_does_not_publish(self):
        target = self.out / "old output.mp4"
        target.write_bytes(b"existing")
        stop = threading.Event()
        cfg = CompressConfig("target_size", target_mb=0.16, overwrite=True)
        batch = run_batch(
            cfg, plan_jobs(cfg, [self.src], target),
            on_progress=lambda *_: stop.set(), stop_event=stop,
        )
        self.assertEqual(batch.exit_code, 130)
        self.assertEqual(batch.items[0].status, "cancelled")
        self.assertEqual(target.read_bytes(), b"existing")
        self.assertEqual(list(self.out.iterdir()), [target])

    def test_real_empty_stream_cannot_replace_a_good_file(self):
        target = self.out / "previous.mp4"
        target.write_bytes(b"previous")
        cfg = CompressConfig("crf", overwrite=True, no_audio=True)

        def empty_video(*args):
            # Force a header-only container, even though the source probes correctly.
            command = command_for(*args)
            return [*command[:-1], "-t", "0", command[-1]]

        with patch("vcompress.engine.command_for", side_effect=empty_video):
            batch = run_batch(cfg, plan_jobs(cfg, [self.src], target))
        self.assertEqual(batch.exit_code, 1)
        self.assertIn("退出码", batch.items[0].message)
        self.assertEqual(target.read_bytes(), b"previous")
