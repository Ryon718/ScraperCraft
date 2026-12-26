# -*- coding: utf-8 -*-
"""整理重命名（番号 + 水印后缀）与源目录关键词自动清理测试（离线）。

规则：
- 整理后视频文件名：去掉番号前前缀（如 www.98t.com@），格式 <番号>-U-C-LTX<原扩展名>；
  破解 → -U、中文字幕 → -C、LTX → -LTX，顺序 -U-C-LTX；无可靠番号/关闭开关保持原文件名；
- 同名字幕随视频重命名（保留语言后缀）；
- 整理成功后按关键词清理源目录顶层杂项文件，移入程序回收站（可恢复），
  跳过视频/字幕/NFO/poster/fanart/thumb；失败/跳过/取消不清理任何文件。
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
TESTS = Path(__file__).resolve().parent
for _p in (str(BASE), str(TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scrapercraft import organizer, pipeline, poster_watermarks, source_cleanup  # noqa: E402
from scrapercraft.config import LibrarySettings, NetworkSettings  # noqa: E402
from scrapercraft.models import ImageCandidate, Metadata  # noqa: E402
from scrapercraft.providers.base import BaseProvider  # noqa: E402
from scrapercraft.taskstore import TaskStore  # noqa: E402

POSTER_URL = "https://img.example.test/poster.jpg"
FANART_URL = "https://img.example.test/fanart.jpg"


def make_meta(number: str = "SSIS-001", actors=("演员A",)) -> Metadata:
    return Metadata(
        provider="fake", id="1", title="测试影片", original_title="测试影片",
        kind="movie", is_tv=False, year="2024", premiered="2024-05-01",
        plot="剧情简介", genres=["剧情"], countries=["中国大陆"],
        languages=["汉语普通话"], runtime=110, rating=7.8,
        directors=["导演甲"], actors=list(actors), tags=["示例"],
        number=number,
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


class OutputNamingPureTests(unittest.TestCase):
    def test_watermark_suffix_mapping_and_order(self):
        self.assertEqual(poster_watermarks.filename_suffix([]), "")
        self.assertEqual(poster_watermarks.filename_suffix(["破解"]), "-U")
        self.assertEqual(poster_watermarks.filename_suffix(["中文字幕"]), "-C")
        self.assertEqual(poster_watermarks.filename_suffix(["LTX"]), "-LTX")
        self.assertEqual(
            poster_watermarks.filename_suffix(["LTX", "破解", "中文字幕"]), "-U-C-LTX")
        self.assertEqual(poster_watermarks.filename_suffix(["未知"]), "")

    def test_output_name_uses_number_and_strips_site_prefix(self):
        meta = make_meta("SSIS-001")
        name = organizer.output_video_name(
            meta, "www.98t.com@SSIS-001-UC.mp4", ["破解", "中文字幕"])
        self.assertEqual(name, "SSIS-001-U-C.mp4")
        name3 = organizer.output_video_name(
            meta, "www.98t.com@SSIS-001-UC-LTX.mkv", ["破解", "中文字幕", "LTX"])
        self.assertEqual(name3, "SSIS-001-U-C-LTX.mkv")

    def test_output_name_falls_back_to_filename_code_without_site_prefix(self):
        meta = make_meta("")
        self.assertEqual(
            organizer.output_video_name(meta, "www.98t.com@ABP-031-C.mkv", ["中文字幕"]),
            "ABP-031-C.mkv")
        self.assertEqual(
            organizer.output_video_name(meta, "hhd800.com@MIDV-001.mkv", ["破解"]),
            "MIDV-001-U.mkv")

    def test_output_name_renames_western_date_code_with_watermark_suffix(self):
        # ThePornDB 欧美番号「厂牌.日期」同样按整理规则改名：去前缀 + 番号 + 水印后缀
        meta = make_meta("Vixen.26.10.14")
        self.assertEqual(
            organizer.output_video_name(
                meta, "489155.com@[中文字幕]Vixen.26.10.14.Kloe.Love-C.mp4", ["中文字幕"]),
            "Vixen.26.10.14-C.mp4")
        self.assertEqual(
            organizer.output_video_name(
                make_meta("Vixen.26.12.13"),
                "489155.com@[中文字幕]Vixen.26.12.13.Azul.Hermosa.And.Scarlett.Alexis.4k-C.mp4",
                ["中文字幕"]),
            "Vixen.26.12.13-C.mp4")
        self.assertEqual(
            organizer.output_video_name(
                make_meta("AnalIntroductions.26.10.26"),
                "AnalIntroductions.26.10.26.Marica.Chanelle.XXX.1080p.HEVC.x265.PRT.mp4", []),
            "AnalIntroductions.26.10.26.mp4")
        self.assertEqual(
            organizer.output_video_name(
                make_meta("vixen.26.12.18"),
                "vixen.26.12.18.lula.stocch.cute.tight.pussy.audition.xxx.mp4", []),
            "vixen.26.12.18.mp4")
        self.assertEqual(
            organizer.output_video_name(
                make_meta("Studio.25.08.26"), "Scene Name.mp4", ["破解"]),
            "Studio.25.08.26-U.mp4")
        # 无元数据番号时从文件名回退提取
        self.assertEqual(
            organizer.output_video_name(
                make_meta(""),
                "489155.com@[中文字幕]Vixen.26.12.08.Zofia.Dao.4k-C.mp4", ["中文字幕"]),
            "Vixen.26.12.08-C.mp4")
        # 关闭开关时保持原名
        self.assertEqual(
            organizer.output_video_name(
                meta, "489155.com@[中文字幕]Vixen.26.10.14.Kloe.Love-C.mp4", ["中文字幕"],
                rename_by_number=False),
            "489155.com@[中文字幕]Vixen.26.10.14.Kloe.Love-C.mp4")

    def test_western_date_code_rejects_domains_and_non_dates(self):
        self.assertEqual(organizer.clean_output_number("www.98t.com"), "")
        self.assertEqual(organizer.clean_output_number("Some.Movie.2024"), "")
        self.assertEqual(organizer.clean_output_number("Vixen.26.13.40"), "")
        self.assertEqual(organizer.clean_output_number("Vixen.26.10"), "")
        self.assertEqual(organizer.clean_output_number("1999.26.10.14"), "")
        self.assertEqual(organizer.clean_output_number("Vixen.26.10.14"), "Vixen.26.10.14")
        # 域名/普通影片名不会被泛化为可改名番号，仍保留原文件名
        self.assertEqual(
            organizer.output_video_name(make_meta(""), "Some.Movie.2024.1080p.mp4", ["破解"]),
            "Some.Movie.2024.1080p.mp4")

    def test_output_name_keeps_original_when_no_reliable_number(self):
        no_number = make_meta("")
        self.assertEqual(
            organizer.output_video_name(no_number, "没有番号的片名.mp4", ["破解"]),
            "没有番号的片名.mp4")

    def test_output_name_respects_switch_off(self):
        meta = make_meta("SSIS-001")
        self.assertEqual(
            organizer.output_video_name(
                meta, "www.98t.com@SSIS-001-C.mp4", ["中文字幕"], rename_by_number=False),
            "www.98t.com@SSIS-001-C.mp4")

    def test_subtitle_target_name_keeps_language_suffix(self):
        self.assertEqual(
            organizer.subtitle_target_name("D:/x/ABC-123.zh.ass", "ABC-123", "ABC-123-U-C"),
            "ABC-123-U-C.zh.ass")
        self.assertEqual(
            organizer.subtitle_target_name("D:/x/www.98t.com@ABC-123.C.srt",
                                           "www.98t.com@ABC-123", "ABC-123-U-C"),
            "ABC-123-U-C.C.srt")


class SourceCleanupUnitTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="cleanup_unit_")
        self.root = Path(self._tmp.name)
        self.src = self.root / "src"
        self.src.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def test_find_matching_files_skips_protected_and_matches_keywords(self):
        files = {
            "www.98t.com.url": True,
            "广告推荐.txt": True,
            "normal.txt": False,
            "www.98t.com@SSIS-001.mp4": False,   # 视频保护
            "www.98t.com@SSIS-001.srt": False,   # 字幕保护
            "movie.nfo": False,
            "poster.jpg": False,
            "fanart.jpg": False,
            "thumb.jpg": False,
        }
        for name in files:
            (self.src / name).write_bytes(b"x")
        (self.src / "www.98t.com_dir").mkdir()
        matched = source_cleanup.find_matching_files(self.src, "www.98, 广告")
        names = sorted(p.name for p in matched)
        self.assertEqual(names, ["www.98t.com.url", "广告推荐.txt"])
        self.assertFalse(any(name in names for name, expect in files.items() if not expect))

    def test_is_protected_file_video_switch(self):
        video = self.src / "www.98t.com@SSIS-001.mp4"
        video.write_bytes(b"x")
        sub = self.src / "www.98t.com@SSIS-001.srt"
        sub.write_text("x", encoding="utf-8")
        nfo = self.src / "movie.nfo"
        nfo.write_text("x", encoding="utf-8")
        poster = self.src / "poster.jpg"
        poster.write_bytes(b"x")
        self.assertTrue(source_cleanup.is_protected_file(video), "默认保护视频")
        self.assertFalse(source_cleanup.is_protected_file(video, include_videos=True),
                         "开启同时清理视频后视频不再受保护")
        for path in (sub, nfo, poster):
            self.assertTrue(source_cleanup.is_protected_file(path))
            self.assertTrue(source_cleanup.is_protected_file(path, include_videos=True),
                            "字幕/NFO/海报资源无论开关如何都受保护")

    def test_find_matching_files_include_videos_respects_excludes(self):
        names = [
            "www.98t.com@SSIS-001.mp4",   # 当前影片：exclude
            "www.98t.com@OTHER-001.mp4",  # 匹配关键词 + 开启视频清理 → 清理
            "normal.mp4",                 # 不匹配关键词 → 保留
            "www.98t.com@SSIS-001.srt",   # 字幕始终保护
            "www.98t.com.url",            # 杂项照常匹配
        ]
        for name in names:
            (self.src / name).write_bytes(b"x")
        excluded = [self.src / "www.98t.com@SSIS-001.mp4"]

        default_matched = source_cleanup.find_matching_files(
            self.src, "www.98", exclude_paths=excluded)
        self.assertEqual([p.name for p in default_matched], ["www.98t.com.url"],
                         "默认不清理视频")

        with_videos = source_cleanup.find_matching_files(
            self.src, "www.98", exclude_paths=excluded, include_videos=True)
        self.assertEqual(
            sorted(p.name for p in with_videos),
            sorted(["www.98t.com@OTHER-001.mp4", "www.98t.com.url"]),
            "开启后仅匹配关键词且未被 exclude 的视频进入清理范围")

    def test_quarantine_files_moves_to_timestamp_dir_without_overwrite(self):
        src = self.root / "qsrc"
        src.mkdir()
        a = src / "junk.txt"
        b = src / "广告.url"
        a.write_text("a", encoding="utf-8")
        b.write_text("b", encoding="utf-8")
        qroot = self.root / "auto_deleted"
        res = source_cleanup.quarantine_files([a, b], root=qroot, timestamp="20261225_180000")
        self.assertEqual(len(res["moved"]), 2)
        self.assertEqual(res["failed"], [])
        dest = Path(res["destination"])
        self.assertEqual(dest, qroot / "20261225_180000")
        self.assertTrue((dest / "junk.txt").is_file())
        self.assertTrue((dest / "广告.url").is_file())
        self.assertFalse(a.exists())
        self.assertFalse(b.exists())

        # 同一时间戳再次清理：使用新目录，不覆盖已有回收文件
        c = src / "junk.txt"
        c.write_text("c", encoding="utf-8")
        res2 = source_cleanup.quarantine_files([c], root=qroot, timestamp="20261225_180000")
        self.assertEqual(Path(res2["destination"]), qroot / "20261225_180000_2")
        self.assertEqual((dest / "junk.txt").read_text(encoding="utf-8"), "a")


class OrganizerRenameAndCleanupTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="organizer_rename_")
        self.root = Path(self._tmp.name)
        self.src = self.root / "src"
        self.out = self.root / "out"
        self.src.mkdir()
        self.out.mkdir()
        self.quarantine = self.root / "auto_deleted"

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, video, meta, settings, **kwargs):
        with mock.patch("scrapercraft.source_cleanup.default_quarantine_root",
                        return_value=self.quarantine), \
             mock.patch("scrapercraft.images.default_cache_dir", return_value=self.root / "cache"):
            return organizer.organize_video(
                FakeProvider(), meta, video, self.out, log=lambda m: None,
                poster_watermark=settings, **kwargs)

    def test_western_video_and_subtitle_renamed_when_organizing(self):
        # 真实问题样本：设置开启时欧美「厂牌.日期」番号也要去站前缀并加 -C 后缀
        video = self.src / "489155.com@[中文字幕]Vixen.26.10.14.Kloe.Love-C.mp4"
        video.write_bytes(b"video-bytes")
        sub = self.src / "489155.com@[中文字幕]Vixen.26.10.14.Kloe.Love-C.srt"
        sub.write_text("sub", encoding="utf-8")
        outcome = self._run(video, make_meta("Vixen.26.10.14"),
                            LibrarySettings(organizer_rename_by_number=True))
        self.assertTrue(outcome.ok, outcome.detail)
        self.assertEqual(outcome.target_video.name, "Vixen.26.10.14-C.mp4")
        self.assertTrue(outcome.target_video.is_file())
        self.assertFalse(video.exists())
        self.assertEqual([Path(p).name for p in outcome.subtitles], ["Vixen.26.10.14-C.srt"])
        self.assertTrue((outcome.target_dir / "Vixen.26.10.14-C.srt").is_file())
        self.assertFalse(sub.exists())

    def test_video_and_subtitles_renamed_and_source_junk_quarantined(self):
        video = self.src / "www.98t.com@SSIS-001-UC.mp4"
        video.write_bytes(b"video-bytes")
        subs = {
            "www.98t.com@SSIS-001-UC.srt": "sub-srt",
            "www.98t.com@SSIS-001-UC.zh.ass": "sub-zh",
        }
        for name, content in subs.items():
            (self.src / name).write_text(content, encoding="utf-8")
        junk = {
            "www.98t.com.url": "ad-url",
            "广告.txt": "ad",
            "poster_ad.jpg": "ad-image",  # 普通图片可按关键词清理
        }
        for name, content in junk.items():
            (self.src / name).write_text(content, encoding="utf-8")
        protected = {
            "movie.nfo": "keep-nfo",
            "poster.jpg": "keep-poster",
            "fanart.jpg": "keep-fanart",
            "thumb.jpg": "keep-thumb",
            "www.98t.com@OTHER-001.mp4": "other-video",
            "www.98t.com@OTHER-001.srt": "other-sub",
        }
        for name, content in protected.items():
            (self.src / name).write_text(content, encoding="utf-8")
        settings = LibrarySettings(
            organizer_rename_by_number=True,
            source_cleanup_enabled=True,
            source_cleanup_keywords=["www.98", "广告", "poster_ad"],
        )
        outcome = self._run(video, make_meta("SSIS-001"), settings)

        self.assertTrue(outcome.ok, outcome.detail)
        self.assertEqual(outcome.target_video.name, "SSIS-001-U-C.mp4")
        self.assertTrue((outcome.target_dir / "SSIS-001-U-C.mp4").is_file())
        self.assertEqual((outcome.target_dir / "SSIS-001-U-C.mp4").read_bytes(), b"video-bytes")
        self.assertFalse(video.exists())
        for name, content in subs.items():
            old_stem = Path(name).stem
            rest = old_stem[len(video.stem):]
            new_name = "SSIS-001-U-C" + rest + Path(name).suffix
            self.assertTrue((outcome.target_dir / new_name).is_file(), new_name)
            self.assertEqual((outcome.target_dir / new_name).read_text(encoding="utf-8"), content)
            self.assertFalse((self.src / name).exists())
        self.assertEqual(sorted(Path(p).name for p in outcome.subtitles),
                         sorted(["SSIS-001-U-C.srt", "SSIS-001-U-C.zh.ass"]))

        cleaned_names = sorted(Path(p).name for p in outcome.cleaned_files)
        self.assertEqual(cleaned_names, sorted(junk.keys()))
        dest = self.quarantine / next(p.name for p in self.quarantine.iterdir())
        for name, content in junk.items():
            self.assertFalse((self.src / name).exists(), name)
            self.assertEqual((dest / name).read_text(encoding="utf-8"), content)
        for name, content in protected.items():
            self.assertTrue((self.src / name).is_file(), "受保护文件不得清理：%s" % name)
            self.assertEqual((self.src / name).read_text(encoding="utf-8"), content)

    def test_rename_switch_off_keeps_original_name_and_subtitles(self):
        video = self.src / "www.98t.com@SSIS-001-C.mp4"
        video.write_bytes(b"video-bytes")
        (self.src / "www.98t.com@SSIS-001-C.srt").write_text("sub", encoding="utf-8")
        settings = LibrarySettings(organizer_rename_by_number=False,
                                   source_cleanup_enabled=False)
        outcome = self._run(video, make_meta("SSIS-001"), settings)
        self.assertTrue(outcome.ok, outcome.detail)
        self.assertEqual(outcome.target_video.name, "www.98t.com@SSIS-001-C.mp4")
        self.assertTrue((outcome.target_dir / "www.98t.com@SSIS-001-C.srt").is_file())

    def test_cleanup_not_run_when_move_fails(self):
        video = self.src / "www.98t.com@SSIS-001.mp4"
        video.write_bytes(b"video-bytes")
        junk = self.src / "www.98t.com.url"
        junk.write_text("ad", encoding="utf-8")
        settings = LibrarySettings(source_cleanup_enabled=True,
                                   source_cleanup_keywords=["www.98"])
        with mock.patch.object(organizer, "_move_file",
                               side_effect=organizer.MoveError("模拟移动失败", stage="copy")):
            outcome = organizer.organize_video(
                FakeProvider(), make_meta("SSIS-001"), video, self.out,
                poster_watermark=settings, log=lambda m: None)
        self.assertFalse(outcome.ok)
        self.assertTrue(video.is_file())
        self.assertTrue(junk.is_file(), "整理失败不得清理源目录")
        self.assertEqual(outcome.cleaned_files, [])

    def test_cleanup_failure_does_not_fail_organize(self):
        video = self.src / "www.98t.com@SSIS-001.mp4"
        video.write_bytes(b"video-bytes")
        junk = self.src / "www.98t.com.url"
        junk.write_text("ad", encoding="utf-8")
        settings = LibrarySettings(source_cleanup_enabled=True,
                                   source_cleanup_keywords=["www.98"])
        with mock.patch("scrapercraft.source_cleanup.quarantine_files",
                        side_effect=OSError("模拟清理失败")):
            outcome = self._run(video, make_meta("SSIS-001"), settings)
        self.assertTrue(outcome.ok, outcome.detail)
        self.assertTrue(junk.is_file(), "清理异常时源文件保留")
        self.assertEqual(outcome.cleaned_files, [])

    def test_cleanup_disabled_or_empty_keywords_keeps_junk(self):
        video = self.src / "www.98t.com@SSIS-001.mp4"
        video.write_bytes(b"video-bytes")
        junk = self.src / "www.98t.com.url"
        junk.write_text("ad", encoding="utf-8")
        outcome = self._run(video, make_meta("SSIS-001"),
                            LibrarySettings(source_cleanup_enabled=True,
                                            source_cleanup_keywords=[]))
        self.assertTrue(outcome.ok, outcome.detail)
        self.assertTrue(junk.is_file())

    def test_cleanup_include_videos_quarantines_matching_video_only(self):
        video = self.src / "SSIS-001.mp4"
        video.write_bytes(b"current-video")
        (self.src / "SSIS-001.srt").write_text("same-name-sub", encoding="utf-8")
        ad_video = self.src / "广告视频.mp4"
        ad_video.write_bytes(b"ad-video")
        other_video = self.src / "未命中影片.mp4"
        other_video.write_bytes(b"other-video")
        protected = {
            "movie.nfo": b"keep-nfo",
            "poster.jpg": b"keep-poster",
            "广告字幕.srt": b"keep-sub",
        }
        for name, content in protected.items():
            (self.src / name).write_bytes(content)
        settings = LibrarySettings(
            organizer_rename_by_number=True,
            source_cleanup_enabled=True,
            source_cleanup_keywords=["广告"],
            source_cleanup_include_videos=True,
        )
        outcome = self._run(video, make_meta("SSIS-001"), settings)

        self.assertTrue(outcome.ok, outcome.detail)
        # 当前影片已移动到目标目录（从未被清理）；同名字幕参与水印识别（-C）并随片改名移动
        self.assertEqual(outcome.target_video.name, "SSIS-001-C.mp4")
        self.assertTrue(outcome.target_video.is_file())
        self.assertTrue((outcome.target_dir / "SSIS-001-C.srt").is_file())
        self.assertFalse(video.exists())
        # 仅匹配关键词的广告视频进入回收站，未命中关键词的视频与字幕/NFO/海报保留
        dest = self.quarantine / next(p.name for p in self.quarantine.iterdir())
        self.assertTrue((dest / "广告视频.mp4").is_file())
        self.assertEqual((dest / "广告视频.mp4").read_bytes(), b"ad-video")
        self.assertFalse(ad_video.exists())
        self.assertTrue(other_video.is_file(), "未命中关键词的视频不得清理")
        for name, content in protected.items():
            self.assertTrue((self.src / name).is_file(), "受保护文件不得清理：%s" % name)
            self.assertEqual((self.src / name).read_bytes(), content)
        self.assertEqual(sorted(Path(p).name for p in outcome.cleaned_files), ["广告视频.mp4"])

    def test_cleanup_include_videos_off_by_default_keeps_matching_video(self):
        video = self.src / "SSIS-001.mp4"
        video.write_bytes(b"current-video")
        ad_video = self.src / "广告视频.mp4"
        ad_video.write_bytes(b"ad-video")
        junk = self.src / "广告.txt"
        junk.write_text("ad", encoding="utf-8")
        settings = LibrarySettings(
            source_cleanup_enabled=True,
            source_cleanup_keywords=["广告"],
            source_cleanup_include_videos=False,
        )
        outcome = self._run(video, make_meta("SSIS-001"), settings)
        self.assertTrue(outcome.ok, outcome.detail)
        self.assertTrue(ad_video.is_file(), "未开启同时清理视频时，匹配关键词的视频也应保留")
        self.assertFalse(junk.exists(), "杂项文件照常清理")
        self.assertEqual(sorted(Path(p).name for p in outcome.cleaned_files), ["广告.txt"])

    def test_cleanup_include_videos_protects_batch_pending_videos(self):
        video = self.src / "SSIS-001.mp4"
        video.write_bytes(b"current-video")
        pending = self.src / "广告列表_SSIS-002.mp4"   # 同批待整理影片：匹配关键词但必须保护
        pending.write_bytes(b"batch-video")
        ad_video = self.src / "广告视频.mp4"
        ad_video.write_bytes(b"ad-video")
        settings = LibrarySettings(
            source_cleanup_enabled=True,
            source_cleanup_keywords=["广告"],
            source_cleanup_include_videos=True,
        )
        outcome = self._run(video, make_meta("SSIS-001"), settings,
                            protected_paths=[pending])
        self.assertTrue(outcome.ok, outcome.detail)
        self.assertTrue(pending.is_file(), "同批次待整理影片不得被清理")
        self.assertEqual(pending.read_bytes(), b"batch-video")
        dest = self.quarantine / next(p.name for p in self.quarantine.iterdir())
        self.assertTrue((dest / "广告视频.mp4").is_file())
        self.assertEqual(sorted(Path(p).name for p in outcome.cleaned_files), ["广告视频.mp4"])


class ConfigNewFieldsTests(unittest.TestCase):
    def test_defaults_and_roundtrip(self):
        lib = LibrarySettings()
        self.assertTrue(lib.organizer_rename_by_number, "重命名默认开启")
        self.assertFalse(lib.source_cleanup_enabled, "自动清理默认关闭")
        self.assertEqual(lib.source_cleanup_keywords, [])
        self.assertFalse(lib.source_cleanup_include_videos, "同时清理视频默认关闭")
        old = LibrarySettings.from_dict({"lock_nfo": True})
        self.assertTrue(old.organizer_rename_by_number, "旧配置缺字段时重命名默认开启")
        self.assertFalse(old.source_cleanup_enabled)
        self.assertFalse(old.source_cleanup_include_videos, "旧配置缺字段时视频清理保持关闭")
        data = {
            "library": {
                "organizer_rename_by_number": False,
                "source_cleanup_enabled": True,
                "source_cleanup_keywords": "www.98t.com, 广告；www.98t.com",
                "source_cleanup_include_videos": True,
            }
        }
        loaded = LibrarySettings.from_dict(data["library"])
        self.assertFalse(loaded.organizer_rename_by_number)
        self.assertTrue(loaded.source_cleanup_enabled)
        self.assertEqual(loaded.source_cleanup_keywords, ["www.98t.com", "广告"])
        self.assertTrue(loaded.source_cleanup_include_videos)
        dumped = loaded.to_dict()
        self.assertIs(dumped["organizer_rename_by_number"], False)
        self.assertIs(dumped["source_cleanup_enabled"], True)
        self.assertEqual(dumped["source_cleanup_keywords"], ["www.98t.com", "广告"])
        self.assertIs(dumped["source_cleanup_include_videos"], True)
        self.assertIs(LibrarySettings.from_dict({}).to_dict()["source_cleanup_include_videos"], False)


class PipelineBatchProtectionTests(unittest.TestCase):
    """批量整理开启“同时清理视频文件”时，同批待整理影片不得被前一部影片的清理误移。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pipeline_cleanup_videos_")
        self.root = Path(self._tmp.name)
        self.src = self.root / "src"
        self.out = self.root / "out"
        self.src.mkdir()
        self.out.mkdir()
        self.store = TaskStore(self.root / "tasks.db")
        self.quarantine = self.root / "auto_deleted"

    def tearDown(self):
        try:
            self.store.close()
        except Exception:  # noqa: BLE001
            pass
        self._tmp.cleanup()

    def test_batch_protects_other_pending_videos_when_enabled(self):
        from test_v04 import FakeProvider as PipelineProvider, make_meta as pipe_meta, sr
        v1 = self.src / "SSIS-001.mp4"
        v2 = self.src / "SSIS-002.mp4"
        v1.write_bytes(b"video-1")
        v2.write_bytes(b"video-2")
        ad = self.src / "广告视频.mp4"
        ad.write_bytes(b"ad-video")
        provider = PipelineProvider(
            search_map={
                "SSIS-001": [sr("1", "SSIS-001")],
                "SSIS-002": [sr("2", "SSIS-002")],
            },
            meta_map={
                "1": pipe_meta(title="SSIS-001", actors=["演员A"], mid="1", number="SSIS-001"),
                "2": pipe_meta(title="SSIS-002", actors=["演员B"], mid="2", number="SSIS-002"),
            },
        )
        settings = LibrarySettings(
            organizer_rename_by_number=True,
            source_cleanup_enabled=True,
            source_cleanup_keywords=["SSIS", "广告"],
            source_cleanup_include_videos=True,
        )
        with mock.patch("scrapercraft.source_cleanup.default_quarantine_root",
                        return_value=self.quarantine), \
             mock.patch("scrapercraft.images.default_cache_dir",
                        return_value=self.root / "cache"):
            summary = pipeline.process_batch(
                self.store, provider, [v1, v2], self.out, poster_watermark=settings)
        self.assertEqual(summary["success"], 2, summary)
        # 两部影片都成功落到各自目标目录（第二部源视频未被第一部清理误移）
        targets = sorted(str(p.relative_to(self.out)) for p in self.out.rglob("SSIS-00*.mp4"))
        self.assertEqual(targets, [
            str(Path("演员A") / "SSIS-001 演员A" / "SSIS-001.mp4"),
            str(Path("演员B") / "SSIS-002 演员B" / "SSIS-002.mp4"),
        ])
        self.assertFalse(v1.exists())
        self.assertFalse(v2.exists())
        # 广告视频被清理到回收站，回收站里只有它（不含任何影片）
        quarantined = sorted(p.name for p in self.quarantine.rglob("*") if p.is_file())
        self.assertEqual(quarantined, ["广告视频.mp4"])
        self.assertFalse(ad.exists())


if __name__ == "__main__":
    unittest.main()
