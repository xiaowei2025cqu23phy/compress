import os
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from vcompress.errors import Cancelled
from vcompress.models import CompressConfig
from vcompress.paths import expand_inputs, plan_jobs


class PathTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "source.mp4"
        self.src.write_bytes(b"unchanged")
        self.cfg = CompressConfig("crf")

    def test_default_existing_files_and_explicit_output(self):
        self.assertEqual(plan_jobs(self.cfg, [self.src])[0].output.name, "source_compressed.mp4")
        for name in ("source_compressed.mp4", "source_compressed_2.mp4"):
            (self.root / name).write_bytes(b"keep")
        self.assertEqual(plan_jobs(replace(self.cfg, yes=True), [self.src])[0].output.name,
                         "source_compressed_3.mp4")
        explicit = self.root / "custom.mkv"
        self.assertEqual(plan_jobs(self.cfg, [self.src], explicit)[0].output, explicit)
        explicit.touch()
        self.assertEqual(plan_jobs(self.cfg, [self.src], explicit)[0].output, self.root / "custom_2.mkv")
        for flag in ("overwrite", "skip_existing"):
            job = plan_jobs(replace(self.cfg, **{flag: True}), [self.src], explicit)[0]
            self.assertEqual(job.output, explicit)
            self.assertEqual(job.skipped, flag == "skip_existing")
        self.assertEqual((self.root / "source_compressed.mp4").read_bytes(), b"keep")

    def test_protect_source_aliases_and_hardlinks(self):
        for cfg in (self.cfg, replace(self.cfg, overwrite=True), replace(self.cfg, skip_existing=True)):
            job = plan_jobs(cfg, [self.src], self.src)[0]
            self.assertIn("同一文件", job.error)
        link = self.root / "link.mp4"
        try:
            os.link(self.src, link)
        except OSError as exc:
            self.skipTest(f"测试目录不支持硬链接：{exc}")
        self.assertEqual(len(expand_inputs([self.src, link])), 1)
        self.assertIn("同一文件", plan_jobs(replace(self.cfg, overwrite=True), [self.src], link)[0].error)
        self.assertEqual(self.src.read_bytes(), b"unchanged")

    def test_symlink_source_cannot_be_replaced(self):
        link = self.root / "alias.mp4"
        try:
            link.symlink_to(self.src)
        except OSError as exc:
            self.skipTest(f"当前系统无符号链接权限：{exc}")
        self.assertIn("同一文件", plan_jobs(replace(self.cfg, overwrite=True), [self.src], link)[0].error)

    def test_same_stem_batch_reserves_even_with_overwrite_and_protects_other_sources(self):
        other = self.root / "sub" / self.src.name
        other.parent.mkdir()
        other.touch()
        occupied = self.root / "source_compressed.mp4"
        occupied.touch()
        for cfg in (self.cfg, replace(self.cfg, overwrite=True)):
            jobs = plan_jobs(cfg, [self.src, other, occupied], self.root)
            self.assertEqual([job.output.name for job in jobs],
                             ["source_compressed_2.mp4", "source_compressed_3.mp4", "source_compressed_compressed.mp4"])
            self.assertFalse(any(j.skipped or j.error for j in jobs))
        jobs = plan_jobs(replace(self.cfg, overwrite=True), [self.src, other], self.root)
        self.assertEqual([j.output.name for j in jobs], ["source_compressed.mp4", "source_compressed_2.mp4"])
        jobs = plan_jobs(replace(self.cfg, skip_existing=True), [self.src, other, occupied], self.root)
        self.assertTrue(jobs[0].skipped)
        self.assertEqual(jobs[1].output.name, "source_compressed_2.mp4")

    def test_recursive_rerun_does_not_recompress_its_dedicated_output_subfolder(self):
        output = self.root / "results"
        output.mkdir()
        existing = output / "source_compressed.mp4"
        existing.touch()
        cfg = replace(self.cfg, recursive=True, skip_existing=True)
        jobs = plan_jobs(cfg, [self.root], output)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].source, self.src)
        self.assertTrue(jobs[0].skipped)
        explicit = plan_jobs(cfg, [self.root, existing], output)
        self.assertEqual([job.source for job in explicit], [self.src, existing])
        self.assertEqual(plan_jobs(cfg, [output], output)[0].source, existing)

    def test_many_same_stems_keep_order_without_rescanning_every_number(self):
        inputs = []
        for index in range(15):
            folder = self.root / str(index)
            folder.mkdir()
            path = folder / "clip.mp4"
            path.touch()
            inputs.append(path)
        target = self.root / "output"
        target.mkdir()
        (target / "clip_compressed_2.mp4").touch()
        with patch("vcompress.paths.os.path.lexists", wraps=os.path.lexists) as exists:
            jobs = plan_jobs(self.cfg, inputs, target)
        self.assertEqual([job.source for job in jobs], inputs)
        self.assertEqual(len({job.output for job in jobs}), len(inputs))
        self.assertEqual(jobs[0].output.name, "clip_compressed.mp4")
        self.assertEqual(jobs[-1].output.name, "clip_compressed_16.mp4")
        self.assertLessEqual(exists.call_count, len(inputs) + 1)

    def test_path_planning_can_be_cancelled_before_or_during_discovery(self):
        stop = threading.Event()

        def patterns():
            yield self.src
            stop.set()
            yield self.root

        with self.assertRaises(Cancelled):
            expand_inputs(patterns(), recursive=True, stop_event=stop)
        with self.assertRaises(Cancelled):
            plan_jobs(self.cfg, [self.src], stop_event=stop)

    def test_stop_during_glob_collection_and_numbering(self):
        stop = threading.Event()

        def matches():
            yield str(self.src)
            stop.set()
            yield str(self.src)
            self.fail("停止后仍在收集匹配项")

        with patch("vcompress.paths.glob.iglob", return_value=matches()), self.assertRaises(Cancelled):
            expand_inputs([self.root / "*.mp4"], stop_event=stop)
        stop.clear()

        def existing(path):
            self.assertFalse(stop.is_set(), "停止后仍在查找可用输出名")
            stop.set()
            return True

        with patch("vcompress.paths.os.path.lexists", side_effect=existing), self.assertRaises(Cancelled):
            plan_jobs(self.cfg, [self.src], stop_event=stop)

    def test_order_glob_directory_recursion_dedup_and_unmatched(self):
        a = self.root / "A.MOV"
        b = self.root / "b.mp4"
        literal = self.root / "pic[1].mp4"
        nested = self.root / "sub" / "movie.mkv"
        nested.parent.mkdir()
        for path in (a, b, literal, nested, self.root / "notes.txt"):
            path.touch()
        # Explicit file first, then sorted matches in this argument, then later patterns.
        jobs = expand_inputs([self.src, self.root / "*.mp4", literal, a, self.root / "missing.*", b])
        self.assertEqual([j.source for j in jobs[:4]], [self.src, b, literal, a])
        self.assertEqual(len(jobs), 5)
        self.assertIn("没有匹配", jobs[-1].error)
        self.assertEqual([j.source for j in expand_inputs([self.root])], [a, b, literal, self.src])
        self.assertEqual([j.source for j in expand_inputs([self.root], True)], [a, b, literal, self.src, nested])
        self.assertEqual(expand_inputs([self.root / "**" / "*.mkv"])[0].source, nested)
        self.assertEqual(expand_inputs([literal])[0].source, literal)
        self.assertEqual(expand_inputs([self.root / "notes.txt"])[0].error, "")

    def test_single_and_batch_output_semantics_are_side_effect_free(self):
        cfg = replace(self.cfg, out_format="WEBM")
        dest = self.root / "new directory"
        for folder in (self.root, dest, str(dest) + os.sep):
            job = plan_jobs(cfg, [self.src], folder)[0]
            self.assertEqual(job.output, Path(folder) / "source_compressed.webm")
        self.assertFalse(dest.exists())
        job = plan_jobs(cfg, [self.src], self.root / "bad.mp4")[0]
        self.assertIn("不一致", job.error)
        with self.assertRaisesRegex(ValueError, "目录"):
            plan_jobs(cfg, [self.root / "*.mp4"], self.root / "bad.webm")
        folder = str(self.root / "out.with.dot") + os.sep
        self.assertEqual(plan_jobs(cfg, [self.root], folder)[0].output.parent, Path(folder))
        self.assertFalse(Path(folder).exists())
        unsupported = self.root / "unsupported.avi"
        unsupported.touch()
        self.assertIn("--format", plan_jobs(self.cfg, [unsupported])[0].error)
        self.assertEqual(plan_jobs(cfg, [unsupported])[0].output.suffix, ".webm")
