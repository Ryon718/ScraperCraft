# -*- coding: utf-8 -*-
"""手动编辑元数据 / NFO 预设表单测试（离线，不访问网络）。"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft import nfo  # noqa: E402
from scrapercraft.models import ImageCandidate, Metadata  # noqa: E402

SAMPLE_FIELDS = {
    "number": "VLOG-12",
    "countries": "日本,中国大陆",
    "year": "2026",
    "actors": "演员甲，演员乙、演员丙",
    "title": "手动标题",
    "original_title": "Original Title",
    "plot": "第一行简介\n第二行",
    "outline": "简短原简介",
    "genres": "类别一,类别二",
    "tags": "标签一,标签二",
    "premiered": "2026-12-20",
    "runtime": "120分钟",
    "rating": "8.5",
    "want_count": "1234",
    "directors": "导演A,导演B",
    "series": "系列X",
    "studio": "制作商Y",
    "publisher": "发行商Z",
    "poster_url": "https://img.test/poster.webp",
    "fanart_url": "https://img.test/fanart.webp",
    "trailer": "https://trailer.test/v.mp4",
}


class ManualNfoFieldsTests(unittest.TestCase):
    def test_nfo_path_for_video(self):
        self.assertEqual(nfo.nfo_path_for_video("E:/lib/a.mp4"), Path("E:/lib/a.nfo"))
        self.assertEqual(nfo.nfo_path_for_video("E:/lib/b.strm"), Path("E:/lib/b.nfo"))
        self.assertEqual(nfo.nfo_path_for_video(r"E:\lib\c.mkv"), Path("E:/lib/c.nfo"))
        self.assertIsNone(nfo.nfo_path_for_video(""))
        self.assertIsNone(nfo.nfo_path_for_video(None))

    def test_split_manual_list_and_runtime_rating_parsing(self):
        self.assertEqual(nfo.split_manual_list("甲，乙、丙; 丁；戊\n己,甲"),
                         ["甲", "乙", "丙", "丁", "戊", "己"])
        self.assertEqual(nfo.split_manual_list(["a", " b ", "a"]), ["a", "b"])
        self.assertEqual(nfo.split_manual_list(""), [])
        self.assertEqual(nfo.split_manual_urls("https://a/1.png\nhttps://b/2.png\n"),
                         ["https://a/1.png", "https://b/2.png"])
        self.assertEqual(nfo.parse_manual_runtime(""), 0)
        self.assertEqual(nfo.parse_manual_runtime("120"), 120)
        self.assertEqual(nfo.parse_manual_runtime("120分钟"), 120)
        self.assertEqual(nfo.parse_manual_runtime("90 min"), 90)
        self.assertEqual(nfo.parse_manual_rating(""), None)
        self.assertEqual(nfo.parse_manual_rating("8.5"), 8.5)
        self.assertEqual(nfo.parse_manual_rating("10"), 10.0)
        for bad in ("abc", "-1", "1.5"):
            with self.assertRaises(ValueError):
                nfo.parse_manual_runtime(bad)
        for bad in ("abc", "-0.1", "10.1", "nan", "inf"):
            with self.assertRaises(ValueError):
                nfo.parse_manual_rating(bad)

    def test_manual_fields_build_expected_nfo_tags(self):
        meta = nfo.manual_fields_to_metadata(SAMPLE_FIELDS, video_path="E:/lib/VLOG-12.mp4")
        self.assertEqual(meta.provider, "manual")
        self.assertEqual(meta.id, "VLOG-12")
        self.assertEqual(meta.number, "VLOG-12")
        self.assertEqual(meta.title, "手动标题")
        self.assertEqual(meta.original_title, "Original Title")
        self.assertEqual(meta.year, "2026")
        self.assertEqual(meta.premiered, "2026-12-20")
        self.assertEqual(meta.runtime, 120)
        self.assertEqual(meta.rating, 8.5)
        self.assertEqual(meta.countries, ["日本", "中国大陆"])
        self.assertEqual(meta.actors, ["演员甲", "演员乙", "演员丙"])
        self.assertEqual(meta.directors, ["导演A", "导演B"])
        self.assertEqual(meta.genres, ["类别一", "类别二"])
        self.assertEqual(meta.tags, ["标签一", "标签二"])
        self.assertEqual(meta.series, "系列X")
        self.assertEqual(meta.studio, "制作商Y")
        self.assertEqual(meta.publisher, "发行商Z")
        self.assertEqual(meta.poster_urls, ["https://img.test/poster.webp"])
        self.assertEqual([c.url for c in meta.fanart_candidates], ["https://img.test/fanart.webp"])
        self.assertTrue(meta.extra.get("manual"))
        self.assertEqual(meta.extra.get("outline"), "简短原简介")
        self.assertEqual(meta.extra.get("want_count"), "1234")
        self.assertEqual(meta.extra.get("trailer"), "https://trailer.test/v.mp4")
        self.assertEqual(meta.extra.get("set"), {"name": "系列X"})

        root = nfo.build_nfo(meta, lockdata=True, dateadded="2026-12-20 21:00:00")
        self.assertEqual(root.tag, "movie")
        for tag, expected in (
            ("title", "手动标题"),
            ("originaltitle", "Original Title"),
            ("sorttitle", "手动标题"),
            ("num", "VLOG-12"),
            ("dateadded", "2026-12-20 21:00:00"),
            ("year", "2026"),
            ("premiered", "2026-12-20"),
            ("releasedate", "2026-12-20"),
            ("runtime", "120"),
            ("rating", "8.5"),
            ("plot", "第一行简介\n第二行"),
            ("outline", "简短原简介"),
            ("studio", "制作商Y"),
            ("publisher", "发行商Z"),
            ("trailer", "https://trailer.test/v.mp4"),
            ("want_count", "1234"),
            ("lockdata", "true"),
        ):
            self.assertEqual(root.findtext(tag), expected, tag)
        self.assertEqual([e.text for e in root.findall("country")], ["日本", "中国大陆"])
        self.assertEqual([e.text for e in root.findall("genre")], ["类别一", "类别二"])
        self.assertEqual([e.text for e in root.findall("director")], ["导演A", "导演B"])
        self.assertEqual([e.text for e in root.findall("tag")], ["标签一", "标签二"])
        self.assertEqual([a.findtext("name") for a in root.findall("actor")],
                         ["演员甲", "演员乙", "演员丙"])
        self.assertEqual([a.findtext("order") for a in root.findall("actor")], ["0", "1", "2"])
        self.assertEqual(root.findtext("set/name"), "系列X")
        thumb = root.find("thumb")
        self.assertEqual(thumb.attrib.get("aspect"), "poster")
        self.assertEqual(thumb.text, "https://img.test/poster.webp")
        self.assertEqual(root.findtext("fanart/thumb"), "https://img.test/fanart.webp")
        uids = root.findall("uniqueid")
        self.assertEqual(len(uids), 1)
        self.assertEqual((uids[0].attrib.get("type"), uids[0].attrib.get("default"), uids[0].text),
                         ("manual", "true", "VLOG-12"))

    def test_empty_title_and_year_derived_from_premiered(self):
        meta = nfo.manual_fields_to_metadata(
            {"premiered": "2024-05-06", "rating": "", "runtime": "", "plot": "简介"},
            video_path="E:/lib/某影片.mp4",
        )
        self.assertEqual(meta.title, "某影片")
        self.assertEqual(meta.original_title, "某影片")
        self.assertEqual(meta.year, "2024")
        self.assertEqual(meta.rating, None)
        self.assertEqual(meta.runtime, 0)
        self.assertEqual(meta.id, "某影片")
        self.assertEqual(meta.provider, "manual")


class ManualNfoWriteTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="mdc_manual_nfo_"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        patcher = mock.patch("scrapercraft.paths.data_dir", return_value=self.root / "appdata")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_write_new_nfo_and_roundtrip_prefill(self):
        path = self.root / "VLOG-12.nfo"
        result = nfo.write_manual_nfo(path, SAMPLE_FIELDS, video_path=r"E:\lib\VLOG-12.mp4")
        self.assertTrue(result["changed"])
        self.assertEqual(result["backup"], "")
        self.assertEqual(Path(result["path"]), path)
        self.assertTrue(path.is_file())
        parsed = nfo.parse_nfo(path)
        self.assertEqual(parsed["root"], "movie")
        self.assertEqual(parsed["num"], "VLOG-12")
        self.assertEqual(parsed["title"], "手动标题")
        self.assertEqual(parsed["plot"], "第一行简介\n第二行")
        self.assertEqual(parsed["outline"], "简短原简介")
        self.assertEqual(parsed["genres"], ["类别一", "类别二"])
        self.assertEqual(parsed["tags"], ["标签一", "标签二"])
        self.assertEqual(parsed["set"], "系列X")
        self.assertEqual(parsed["series"], "系列X")
        self.assertEqual(parsed["studio"], "制作商Y")
        self.assertEqual(parsed["publisher"], "发行商Z")
        self.assertEqual(parsed["want_count"], "1234")
        self.assertEqual(parsed["trailer"], "https://trailer.test/v.mp4")
        self.assertEqual(parsed["poster_url"], "https://img.test/poster.webp")
        self.assertEqual(parsed["fanart_url"], "https://img.test/fanart.webp")
        self.assertEqual(parsed["lockdata"], "true")
        self.assertTrue(parsed["dateadded"])

        prefill = nfo.manual_fields_from_nfo(parsed)
        self.assertEqual(set(prefill), set(nfo.MANUAL_NFO_FIELDS))
        self.assertEqual(prefill["number"], "VLOG-12")
        self.assertEqual(prefill["countries"], "日本,中国大陆")
        self.assertEqual(prefill["actors"], "演员甲,演员乙,演员丙")
        self.assertEqual(prefill["directors"], "导演A,导演B")
        self.assertEqual(prefill["genres"], "类别一,类别二")
        self.assertEqual(prefill["tags"], "标签一,标签二")
        self.assertEqual(prefill["runtime"], "120")
        self.assertEqual(prefill["rating"], "8.5")
        self.assertEqual(prefill["series"], "系列X")

        # 内容完全相同再次保存：不重写、不产生备份
        before = path.read_bytes()
        again = nfo.write_manual_nfo(path, SAMPLE_FIELDS)
        self.assertFalse(again["changed"])
        self.assertEqual(again["backup"], "")
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((self.root / "VLOG-12.nfo.bak").exists())

    def test_update_backs_up_and_preserves_auto_identity_and_dateadded(self):
        path = self.root / "movie.nfo"
        auto_meta = Metadata(
            provider="madouqu", id="100608", title="旧标题", number="tx6085",
            actors=["旧演员"], plot="旧简介", runtime=0,
            poster_urls=["https://img.test/old.webp"],
            fanart_candidates=[ImageCandidate(url="https://img.test/oldfan.webp")],
        )
        nfo.write_nfo(auto_meta, path, lockdata=False, dateadded="2025-01-01 00:00:00")
        old_bytes = path.read_bytes()
        old_parsed = nfo.parse_nfo(path)
        fields = nfo.manual_fields_from_nfo(old_parsed)
        fields["title"] = "新标题"
        fields["actors"] = "新演员"
        fields["rating"] = "9.0"
        fields["runtime"] = "95"
        fields["number"] = "tx9999"
        fields["poster_url"] = "https://img.test/new.webp"
        fields["fanart_url"] = ""
        result = nfo.write_manual_nfo(path, fields, lockdata=False, backup=True)
        self.assertTrue(result["changed"])
        # 备份移到程序数据目录，不再在影片目录产生 .bak
        self.assertFalse((self.root / "movie.nfo.bak").exists())
        backups = list((self.root / "appdata" / "nfo_backups").glob("*.bak"))
        self.assertEqual(len(backups), 1)
        backup = backups[0]
        self.assertEqual(backup.read_bytes(), old_bytes)
        self.assertEqual(result["backup"], str(backup))

        parsed = nfo.parse_nfo(path)
        self.assertEqual(parsed["title"], "新标题")
        self.assertEqual(parsed["num"], "tx9999")
        self.assertEqual(parsed["actors"], ["新演员"])
        self.assertEqual(parsed["runtime"], "95")
        self.assertEqual(parsed["rating"], "9.0")
        # 非 manual 来源的 uniqueid 与 dateadded 保留，不改变 Emby 条目身份
        self.assertEqual(parsed["uniqueids"],
                         [{"type": "madouqu", "id": "100608", "default": True}])
        self.assertEqual(parsed["dateadded"], "2025-01-01 00:00:00")
        self.assertEqual(parsed["lockdata"], "")
        self.assertEqual(parsed["poster_url"], "https://img.test/new.webp")
        self.assertEqual(parsed["fanart_url"], "")
        self.assertIsNone(nfo.build_nfo(result["meta"]).find("fanart"))

    def test_manual_identity_follows_number_and_clears_removed_fields(self):
        path = self.root / "a.nfo"
        nfo.write_manual_nfo(path, SAMPLE_FIELDS)
        parsed = nfo.parse_nfo(path)
        self.assertEqual(parsed["uniqueids"][0]["id"], "VLOG-12")
        self.assertEqual(parsed["uniqueids"][0]["type"], "manual")

        fields = dict(SAMPLE_FIELDS)
        fields.update({
            "number": "VLOG-13", "outline": "", "genres": "", "series": "", "want_count": "",
            "trailer": "", "fanart_url": "", "poster_url": "", "rating": "", "runtime": "",
        })
        result = nfo.write_manual_nfo(path, fields, lockdata=True)
        self.assertTrue(result["changed"])
        parsed2 = nfo.parse_nfo(path)
        self.assertEqual(parsed2["num"], "VLOG-13")
        self.assertEqual(parsed2["uniqueids"],
                         [{"type": "manual", "id": "VLOG-13", "default": True}])
        root = nfo.build_nfo(result["meta"])
        for tag in ("outline", "genre", "set", "want_count", "trailer", "fanart", "thumb",
                    "rating", "runtime"):
            self.assertIsNone(root.find(tag), tag)
        # 原 NFO 备份在程序数据目录，影片目录不留 .bak
        self.assertFalse((self.root / "a.nfo.bak").exists())
        self.assertTrue(list((self.root / "appdata" / "nfo_backups").glob("*.bak")))

    def test_invalid_input_does_not_write_file(self):
        path = self.root / "bad.nfo"
        for bad in ({"runtime": "abc"}, {"runtime": "12.5"}, {"rating": "11"},
                    {"rating": "abc"}, {"runtime": "-3"}):
            fields = dict(SAMPLE_FIELDS)
            fields.update(bad)
            with self.assertRaises(ValueError):
                nfo.write_manual_nfo(path, fields)
            self.assertFalse(path.exists(), bad)

    def test_write_rejects_non_nfo_extension(self):
        for name in ("movie.mp4", "movie.mkv", "movie.txt", "movie"):
            with self.assertRaises(ValueError):
                nfo.write_manual_nfo(self.root / name, SAMPLE_FIELDS)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_corrupt_existing_nfo_is_backed_up_before_overwrite(self):
        path = self.root / "broken.nfo"
        path.write_bytes(b"<movie><title>broken")
        result = nfo.write_manual_nfo(path, SAMPLE_FIELDS)
        self.assertTrue(result["changed"])
        self.assertFalse((self.root / "broken.nfo.bak").exists())
        backups = list((self.root / "appdata" / "nfo_backups").glob("broken_*.bak"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), b"<movie><title>broken")
        self.assertEqual(result["backup"], str(backups[0]))
        parsed = nfo.parse_nfo(path)
        self.assertEqual(parsed["title"], "手动标题")

    def test_non_manual_nfo_output_unchanged_for_artwork(self):
        meta = Metadata(
            provider="douban", id="1", title="自动影片", plot="长" * 400,
            poster_urls=["https://img.test/p.webp"],
            fanart_candidates=[ImageCandidate(url="https://img.test/f.webp")],
            number="N-1", studio="制片厂", publisher="发行方",
        )
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("num"), "N-1")
        self.assertEqual(root.findtext("studio"), "制片厂")
        self.assertEqual(root.findtext("publisher"), "发行方")
        # v1.1 Q4：自动模式不再机械复制 plot[:300]；只有显式 outline 才输出。
        self.assertIsNone(root.findtext("outline"))
        # 自动刮削输出不新增远端图片标签，避免改变既有 NFO 行为
        self.assertIsNone(root.find("thumb"))
        self.assertIsNone(root.find("fanart"))
        self.assertIsNone(root.find("trailer"))
        self.assertIsNone(root.find("want_count"))


if __name__ == "__main__":
    unittest.main()
