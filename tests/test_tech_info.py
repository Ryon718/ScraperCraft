# -*- coding: utf-8 -*-
"""技术信息（ffprobe → NFO streamdetails）回填测试（v1.1.0 方案 B）。

覆盖：
- find_ffprobe 自动探测（环境变量 → 应用目录 → 常见路径 → PATH）
- build_streamdetails 元素构造（有效/无数据/失败）
- merge_probe_into_nfo 增量回填（新增/不覆盖人工编辑/重复幂等/强制覆盖/损坏 NFO）
- backfill_tech_info 定位影片旁 NFO（movie.nfo 优先，其次同名 .nfo）
- 端到端：探测真实测试视频 → 回填 → NFO 含正确技术字段
"""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scrapercraft import media_info, nfo
from scrapercraft.media_info import ProbeResult, find_ffprobe, probe_video
from scrapercraft.media_library import backfill_tech_info, _find_nfo_near_video
from scrapercraft.models import Metadata
from scrapercraft.nfo import build_streamdetails, merge_probe_into_nfo, write_nfo


def fake_probe(**overrides):
    base = dict(ok=True, reason="", width=1280, height=720, duration=123.4,
                video_codec="h264", audio_codec="aac", container="mov", bit_rate=5000000,
                raw={"format": {}, "streams": [
                    {"codec_type": "video", "codec_name": "h264"},
                    {"codec_type": "audio", "codec_name": "aac", "channels": 2},
                ]})
    base.update(overrides)
    return ProbeResult(**base)


class FindFFprobeTests(unittest.TestCase):
    def test_env_var_exe_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "ffprobe.exe"
            exe.write_bytes(b"x")
            with mock.patch.dict(os.environ, {"FFPROBE_PATH": str(exe)}):
                self.assertEqual(find_ffprobe(), str(exe))

    def test_env_var_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "ffprobe.exe"
            exe.write_bytes(b"x")
            with mock.patch.dict(os.environ, {"FFPROBE_PATH": tmp}):
                self.assertEqual(find_ffprobe(), str(exe))

    def test_falls_back_to_path(self):
        with mock.patch.dict(os.environ, {"FFPROBE_PATH": ""}), \
             mock.patch.object(media_info.shutil, "which", return_value="/usr/bin/ffprobe"):
            # 临时屏蔽常见路径探测，确保走到 PATH
            with mock.patch.object(media_info.os.path, "isfile", return_value=False):
                self.assertEqual(find_ffprobe(), "/usr/bin/ffprobe")


class BuildStreamdetailsTests(unittest.TestCase):
    def test_valid_result(self):
        el = build_streamdetails(fake_probe())
        self.assertIsNotNone(el)
        self.assertEqual(el.tag, "streamdetails")
        video = el.find("video")
        self.assertEqual(video.findtext("codec"), "h264")
        self.assertEqual(video.findtext("width"), "1280")
        self.assertEqual(video.findtext("height"), "720")
        self.assertEqual(video.findtext("durationinseconds"), "123")
        audio = el.find("audio")
        self.assertEqual(audio.findtext("codec"), "aac")
        self.assertEqual(audio.findtext("channels"), "2")

    def test_no_data_returns_none(self):
        self.assertIsNone(build_streamdetails(None))
        self.assertIsNone(build_streamdetails(fake_probe(ok=False)))
        self.assertIsNone(build_streamdetails(fake_probe(width=0, height=0, duration=0,
                                                          video_codec="", audio_codec="")))

    def test_duration_rounded(self):
        el = build_streamdetails(fake_probe(duration=123.6))
        self.assertEqual(el.find("video").findtext("durationinseconds"), "124")


class MergeProbeIntoNfoTests(unittest.TestCase):
    def _write_base_nfo(self, path):
        meta = Metadata(provider="javbus", id="SNOS-469", title="测试影片", runtime=123)
        write_nfo(meta, path)
        return path.read_text("utf-8")

    def test_adds_streamdetails_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            nfo_path = Path(tmp) / "movie.nfo"
            before = self._write_base_nfo(nfo_path)
            result = merge_probe_into_nfo(nfo_path, fake_probe())
            after = nfo_path.read_text("utf-8")
            self.assertTrue(result["updated"])
            self.assertIn("<streamdetails>", after)
            self.assertIn("<codec>h264</codec>", after)
            self.assertIn("<width>1280</width>", after)
            # 其它字段完全不变
            for line in before.splitlines():
                if "<streamdetails>" in line:
                    continue
                self.assertIn(line, after)

    def test_does_not_overwrite_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            nfo_path = Path(tmp) / "movie.nfo"
            self._write_base_nfo(nfo_path)
            merge_probe_into_nfo(nfo_path, fake_probe())
            modified = nfo_path.read_text("utf-8").replace("<width>1280</width>", "<width>999</width>")
            nfo_path.write_text(modified, "utf-8")
            result = merge_probe_into_nfo(nfo_path, fake_probe())
            self.assertFalse(result["updated"])
            self.assertIn("streamdetails", result["protected"])
            self.assertIn("<width>999</width>", nfo_path.read_text("utf-8"))

    def test_idempotent_no_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            nfo_path = Path(tmp) / "movie.nfo"
            self._write_base_nfo(nfo_path)
            merge_probe_into_nfo(nfo_path, fake_probe())
            first = nfo_path.read_text("utf-8")
            merge_probe_into_nfo(nfo_path, fake_probe())
            second = nfo_path.read_text("utf-8")
            self.assertEqual(first, second)
            self.assertEqual(second.count("<streamdetails>"), 1)

    def test_overwrite_rebuilds(self):
        with tempfile.TemporaryDirectory() as tmp:
            nfo_path = Path(tmp) / "movie.nfo"
            self._write_base_nfo(nfo_path)
            merge_probe_into_nfo(nfo_path, fake_probe())
            modified = nfo_path.read_text("utf-8").replace("<width>1280</width>", "<width>999</width>")
            nfo_path.write_text(modified, "utf-8")
            result = merge_probe_into_nfo(nfo_path, fake_probe(), overwrite=True)
            self.assertTrue(result["updated"])
            after = nfo_path.read_text("utf-8")
            self.assertIn("<width>1280</width>", after)
            self.assertEqual(after.count("<streamdetails>"), 1)

    def test_no_data_no_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            nfo_path = Path(tmp) / "movie.nfo"
            before = self._write_base_nfo(nfo_path)
            result = merge_probe_into_nfo(nfo_path, fake_probe(ok=False))
            self.assertFalse(result["updated"])
            self.assertEqual(nfo_path.read_text("utf-8"), before)

    def test_corrupt_nfo_not_touched(self):
        with tempfile.TemporaryDirectory() as tmp:
            nfo_path = Path(tmp) / "movie.nfo"
            nfo_path.write_text("not xml <<<", "utf-8")
            result = merge_probe_into_nfo(nfo_path, fake_probe())
            self.assertFalse(result["updated"])
            self.assertIn("corrupt_nfo", result["protected"])
            self.assertEqual(nfo_path.read_text("utf-8"), "not xml <<<")


class BackfillTests(unittest.TestCase):
    def test_find_movie_nfo_priority(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            video = d / "a.mp4"; video.write_bytes(b"x")
            same = d / "a.nfo"; same.write_text("<movie/>", "utf-8")
            lib = d / "movie.nfo"; lib.write_text("<movie/>", "utf-8")
            self.assertEqual(_find_nfo_near_video(video), lib)

    def test_find_same_name_nfo_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            video = d / "a.mp4"; video.write_bytes(b"x")
            same = d / "a.nfo"; same.write_text("<movie/>", "utf-8")
            self.assertEqual(_find_nfo_near_video(video), same)

    def test_no_nfo_returns_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "a.mp4"; video.write_bytes(b"x")
            out = backfill_tech_info(video, fake_probe())
            self.assertFalse(out["updated"])
            self.assertEqual(out["reason"], "nfo_not_found")


class EndToEndProbeTest(unittest.TestCase):
    def setUp(self):
        exe = find_ffprobe()
        if not exe:
            self.skipTest("未找到 ffprobe，跳过端到端探测测试")
        sample = Path(__file__).resolve().parent.parent / "_tmp" / "ffprobe_test.mp4"
        if not sample.is_file():
            self.skipTest("无测试视频样本，跳过端到端探测测试")
        self.sample = sample

    def test_real_probe_then_backfill(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            video = d / "t.mp4"
            shutil.copy(self.sample, video)
            nfo_path = d / "movie.nfo"
            write_nfo(Metadata(provider="javbus", id="1", title="片名"), nfo_path)
            result = probe_video(video)
            self.assertTrue(result.ok, result.reason)
            out = backfill_tech_info(video, result)
            self.assertTrue(out["updated"])
            text = nfo_path.read_text("utf-8")
            self.assertIn("<codec>h264</codec>", text)
            self.assertIn("<width>1280</width>", text)
            self.assertIn("<height>720</height>", text)
            self.assertIn("<codec>aac</codec>", text)
            self.assertIn("<title>片名</title>", text)


if __name__ == "__main__":
    unittest.main()
