# -*- coding: utf-8 -*-
"""整理时携带同名字幕测试（离线）。

规则：
- 源目录中与影片同主名（含 .zh / .chs / .en 等语言后缀）的外挂字幕随影片一并移动到目标目录；
- 字幕保持原文件名，目标目录与视频同主名，Emby 可直接匹配；
- 结果写入 ``OrganizeOutcome.subtitles`` 与 ``written``；
- 视频移动失败/回滚时不触碰源字幕；单个字幕移动失败只记日志、保留源字幕，不影响影片整理。
"""

from __future__ import annotations

import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft import organizer, subtitles  # noqa: E402
from scrapercraft.config import NetworkSettings  # noqa: E402
from scrapercraft.models import ImageCandidate, Metadata  # noqa: E402
from scrapercraft.providers.base import BaseProvider  # noqa: E402

POSTER_URL = "https://img.example.test/poster.jpg"
FANART_URL = "https://img.example.test/fanart.jpg"


def make_meta() -> Metadata:
    return Metadata(
        provider="fake", id="1", title="影片标题", original_title="影片标题",
        kind="movie", is_tv=False, year="2024", premiered="2024-05-01",
        plot="剧情简介", genres=["剧情"], countries=["中国大陆"],
        languages=["汉语普通话"], runtime=110, rating=7.8,
        directors=["导演甲"], actors=["演员A", "演员B"], tags=["示例"],
        poster_urls=[POSTER_URL],
        fanart_candidates=[ImageCandidate(url=FANART_URL, width=1600, height=900)],
        detail_url="https://fake.example.test/subject/1",
    )


class FakeProvider(BaseProvider):
    key = "fake"
    display_name = "测试数据源"

    def __init__(self):
        super().__init__(NetworkSettings(interval=0.0))

    def search(self, keyword, limit=20):
        return []

    def fetch_metadata(self, subject_id):
        return None

    def download_image(self, url, referer=None):
        buf = io.BytesIO()
        if "poster" in url:
            Image.new("RGB", (600, 900), (180, 120, 40)).save(buf, "JPEG", quality=90)
        else:
            Image.new("RGB", (1600, 900), (40, 120, 180)).save(buf, "JPEG", quality=90)
        return buf.getvalue()


class OrganizerSubtitleMoveTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="organizer_subs_")
        self.root = Path(self._tmp.name)
        self.src = self.root / "src"
        self.out = self.root / "out"
        self.src.mkdir()
        self.out.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def _video(self, name: str = "ABC-123.mp4", data: bytes = b"real-video-data") -> Path:
        path = self.src / name
        path.write_bytes(data)
        return path

    def test_same_name_subtitles_move_with_video(self):
        video = self._video()
        moved_names = ["ABC-123.srt", "ABC-123.zh.ass", "ABC-123.en.vtt", "ABC-123.chs.SRT"]
        untouched_names = ["Other.srt", "ABC-1235.srt", "ABC-123.nfo.bak"]
        for idx, name in enumerate(moved_names):
            (self.src / name).write_text("subtitle-%d" % idx, encoding="utf-8")
        for name in untouched_names:
            (self.src / name).write_text("keep", encoding="utf-8")
        logs = []

        outcome = organizer.organize_video(FakeProvider(), make_meta(), video, self.out,
                                           log=logs.append)

        self.assertTrue(outcome.ok, outcome.detail)
        target = outcome.target_dir
        # 同名字幕检测命中「中文字幕」水印规则 → 视频与字幕主名追加 -C，并保持主名一致
        renamed = {
            "ABC-123.srt": "ABC-123-C.srt",
            "ABC-123.zh.ass": "ABC-123-C.zh.ass",
            "ABC-123.en.vtt": "ABC-123-C.en.vtt",
            "ABC-123.chs.SRT": "ABC-123-C.chs.SRT",
        }
        self.assertEqual(outcome.target_video.name, "ABC-123-C.mp4")
        for idx, name in enumerate(moved_names):
            new_name = renamed[name]
            self.assertTrue((target / new_name).is_file(),
                            "同名字幕应随视频重命名并移动到目标目录：%s" % new_name)
            self.assertEqual((target / new_name).read_text(encoding="utf-8"), "subtitle-%d" % idx)
            self.assertFalse((self.src / name).exists(), "源字幕应已移动：%s" % name)
        for name in untouched_names:
            self.assertTrue((self.src / name).is_file(), "非同一影片的字幕不应移动：%s" % name)
            self.assertFalse((target / name).exists())
        expected_names = sorted(renamed[name] for name in moved_names)
        self.assertEqual(sorted(Path(p).name for p in outcome.subtitles), expected_names)
        self.assertEqual(sorted(Path(p).name for p in outcome.written
                                if Path(p).suffix.lower() in subtitles.SUBTITLE_EXTS),
                         expected_names)
        found = {f.path.name for f in subtitles.find_sidecar_subtitles(outcome.target_video)}
        self.assertEqual(found, set(expected_names), "目标目录中字幕应与视频保持同主名匹配关系")
        self.assertTrue(any("已随影片移动同名字幕" in line for line in logs), logs)
        self.assertTrue(any("发现同名字幕 4 个" in line for line in logs), logs)

    def test_video_move_failure_keeps_source_subtitles(self):
        video = self._video()
        (self.src / "ABC-123.srt").write_text("sub", encoding="utf-8")
        (self.src / "ABC-123.zh.ass").write_text("sub-zh", encoding="utf-8")
        with mock.patch.object(organizer, "_move_file",
                               side_effect=organizer.MoveError("模拟移动失败", stage="copy")):
            outcome = organizer.organize_video(FakeProvider(), make_meta(), video, self.out)
        self.assertFalse(outcome.ok)
        self.assertTrue(video.is_file(), "源视频保留")
        self.assertTrue((self.src / "ABC-123.srt").is_file(), "视频未落地时不得移动源字幕")
        self.assertTrue((self.src / "ABC-123.zh.ass").is_file())
        self.assertEqual(outcome.subtitles, [])
        leftovers = [p for p in self.out.rglob("*") if p.suffix.lower() in subtitles.SUBTITLE_EXTS]
        self.assertEqual(leftovers, [])

    def test_subtitle_move_failure_keeps_source_and_succeeds(self):
        video = self._video()
        (self.src / "ABC-123.srt").write_text("sub", encoding="utf-8")
        (self.src / "ABC-123.zh.ass").write_text("sub-zh", encoding="utf-8")
        real_move = shutil.move

        def flaky_move(src, dst, *args, **kwargs):
            if str(src).lower().endswith(".srt"):
                raise OSError("字幕文件被占用")
            return real_move(src, dst, *args, **kwargs)

        logs = []
        with mock.patch.object(organizer.shutil, "move", side_effect=flaky_move):
            outcome = organizer.organize_video(FakeProvider(), make_meta(), video, self.out,
                                               log=logs.append)
        self.assertTrue(outcome.ok, outcome.detail)
        target = outcome.target_dir
        self.assertTrue((self.src / "ABC-123.srt").is_file(), "移动失败的字幕保留在源目录")
        self.assertFalse((target / "ABC-123-C.srt").exists())
        self.assertTrue((target / "ABC-123-C.zh.ass").is_file(), "其他字幕继续移动并按新主名重命名")
        self.assertEqual([Path(p).name for p in outcome.subtitles], ["ABC-123-C.zh.ass"])
        self.assertTrue(any("移动同名字幕失败" in line for line in logs), logs)
        self.assertEqual((target / "ABC-123-C.mp4").read_bytes(), b"real-video-data")


if __name__ == "__main__":
    unittest.main()
