# -*- coding: utf-8 -*-
"""v0.9.0 NFO 多 uniqueid / 解析 / 差异 / 保护式增量更新测试。"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft import nfo  # noqa: E402
from scrapercraft.models import Metadata  # noqa: E402


def make_meta(**kw):
    ext = kw.pop("external_ids", [])
    base = dict(
        provider="douban", id="1291561", title="千与千寻", original_title="千与千寻",
        kind="movie", is_tv=False, year="2001", premiered="2001-07-20",
        plot="少女千寻的冒险", genres=["动画", "奇幻"], countries=["日本"],
        languages=["日语"], runtime=125, rating=9.4, directors=["宫崎骏"],
        actors=["柊瑠美", "入野自由"], tags=["吉卜力"], detail_url="https://movie.douban.com/subject/1291561/",
        external_ids=ext,
    )
    base.update(kw)
    return Metadata(**base)


class NfoBuildTests(unittest.TestCase):
    def test_multiple_uniqueids_with_primary_default(self):
        meta = make_meta(external_ids=[
            {"provider": "douban", "id": "1291561"},
            {"provider": "bangumi", "id": "311"},
            {"provider": "tmdb", "id": "movie:129"},
        ])
        root = nfo.build_nfo(meta)
        uids = root.findall("uniqueid")
        self.assertEqual([(u.attrib["type"], u.text, u.attrib["default"]) for u in uids], [
            ("douban", "1291561", "true"),
            ("bangumi", "311", "false"),
            ("tmdb", "movie:129", "false"),
        ])

    def test_primary_uniqueid_marked_even_if_not_first(self):
        meta = make_meta(external_ids=[
            {"provider": "bangumi", "id": "311"},
            {"provider": "douban", "id": "1291561"},
        ])
        uids = nfo.build_nfo(meta).findall("uniqueid")
        self.assertEqual([(u.attrib["type"], u.attrib["default"]) for u in uids],
                         [("bangumi", "false"), ("douban", "true")])

    def test_legacy_single_uniqueid_when_no_external_ids(self):
        meta = make_meta()
        uids = nfo.build_nfo(meta).findall("uniqueid")
        self.assertEqual(len(uids), 1)
        self.assertEqual(uids[0].attrib["type"], "douban")
        self.assertEqual(uids[0].attrib["default"], "true")
        self.assertEqual(uids[0].text, "1291561")

    def test_external_ids_ignored_when_incomplete(self):
        meta = make_meta(external_ids=[{"provider": "tmdb", "id": ""}, {"provider": "", "id": "1"}])
        uids = nfo.build_nfo(meta).findall("uniqueid")
        self.assertEqual([(u.attrib["type"], u.text, u.attrib["default"]) for u in uids],
                         [("douban", "1291561", "true")])

    def test_actor_order_set_lockdata(self):
        meta = make_meta(actors=["演员甲", "", "演员乙"], extra={"set": {"name": "合集名", "overview": "合集简介"}})
        root = nfo.build_nfo(meta)
        actors = root.findall("actor")
        self.assertEqual([(a.findtext("name"), a.findtext("order")) for a in actors],
                         [("演员甲", "0"), ("演员乙", "1")])
        self.assertEqual(root.findtext("set/name"), "合集名")
        self.assertEqual(root.findtext("set/overview"), "合集简介")
        self.assertEqual(root.findtext("lockdata"), "true")
        root2 = nfo.build_nfo(make_meta(extra={"set": "字符串合集"}), lockdata=False)
        self.assertEqual(root2.findtext("set/name"), "字符串合集")
        self.assertIsNone(root2.find("set/overview"))
        self.assertIsNone(root2.find("lockdata"))

    def test_tv_episode_root_and_season_episode(self):
        meta = make_meta(kind="tv", is_tv=True, title="剧集")
        root = nfo.build_nfo(meta, season=1, episode=2)
        self.assertEqual(root.tag, "episodedetails")
        self.assertEqual(root.findtext("season"), "1")
        self.assertEqual(root.findtext("episode"), "2")
        self.assertEqual(root.findtext("showtitle"), "剧集")
        self.assertEqual(nfo.build_nfo(meta).tag, "tvshow")


class NfoParseDiffTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="mdc_v09_nfo_"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))

    def test_parse_nfo_from_path_text_and_element(self):
        meta = make_meta(external_ids=[{"provider": "douban", "id": "1291561"},
                                       {"provider": "bangumi", "id": "311"}],
                         actors=["乙演员", "甲演员"])
        path = self.root / "movie.nfo"
        nfo.write_nfo(meta, path, dateadded="2026-01-01 00:00:00")
        parsed = nfo.parse_nfo(str(path))
        self.assertEqual(parsed["root"], "movie")
        self.assertEqual(parsed["title"], "千与千寻")
        self.assertEqual(parsed["year"], "2001")
        self.assertEqual(parsed["genres"], ["动画", "奇幻"])
        self.assertEqual(parsed["directors"], ["宫崎骏"])
        self.assertEqual(parsed["actors"], ["乙演员", "甲演员"])
        self.assertEqual(parsed["actor_orders"], [0, 1])
        self.assertEqual(parsed["uniqueids"][0], {"type": "douban", "id": "1291561", "default": True})
        self.assertEqual(parsed["uniqueids"][1], {"type": "bangumi", "id": "311", "default": False})
        self.assertEqual(parsed["lockdata"], "true")
        self.assertEqual(parsed["dateadded"], "2026-01-01 00:00:00")

        text = path.read_text(encoding="utf-8")
        self.assertEqual(nfo.parse_nfo(text)["title"], "千与千寻")
        self.assertEqual(nfo.parse_nfo(ET.parse(path).getroot())["title"], "千与千寻")

    def test_diff_nfo_reports_changed_fields(self):
        meta = make_meta()
        existing = nfo.build_nfo(meta, lockdata=True, dateadded="2026-01-01 00:00:00")
        meta2 = make_meta(title="新标题", plot="新简介", year="2002",
                          external_ids=[{"provider": "douban", "id": "1291561"},
                                        {"provider": "bangumi", "id": "311"}])
        diffs = nfo.diff_nfo(existing, meta2)
        by_field = {d.field: d for d in diffs}
        self.assertTrue(by_field["title"].changed)
        self.assertEqual(by_field["title"].existing, "千与千寻")
        self.assertEqual(by_field["title"].new, "新标题")
        self.assertTrue(by_field["plot"].changed)
        self.assertTrue(by_field["year"].changed)
        self.assertTrue(by_field["uniqueids"].changed)
        self.assertFalse(by_field["genres"].changed)
        # 路径输入对比
        path = self.root / "m.nfo"
        nfo.write_nfo(meta, path, dateadded="2026-01-01 00:00:00")
        self.assertTrue({d.field: d for d in nfo.diff_nfo(str(path), meta2)}["title"].changed)
        # 不可解析内容当作空文件：全部字段 changed
        diffs_bad = {d.field: d for d in nfo.diff_nfo("<movie><broken", meta)}
        self.assertTrue(diffs_bad["title"].changed)


class NfoUpdateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="mdc_v09_nfoup_"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.path = self.root / "movie.nfo"
        self.date = "2026-01-01 00:00:00"

    def test_new_and_empty_file_created(self):
        meta = make_meta()
        res = nfo.update_nfo(meta, self.path, dateadded=self.date)
        self.assertTrue(res["updated"])
        self.assertEqual(res["changed"], ["(new_file)"])
        self.assertTrue(self.path.is_file())
        self.assertEqual(nfo.parse_nfo(str(self.path))["title"], "千与千寻")
        # 空文件按新建处理
        empty = self.root / "empty.nfo"
        empty.write_bytes(b"")
        res2 = nfo.update_nfo(meta, empty, dateadded=self.date)
        self.assertTrue(res2["updated"])
        self.assertGreater(empty.stat().st_size, 50)
        self.assertFalse(Path(str(empty) + ".tmp").exists())

    def test_merge_only_fills_missing_and_never_overwrites_manual_fields(self):
        self.path.write_text(
            '<?xml version="1.0" encoding="utf-8"?>\n<movie><title>人工标题</title>'
            '<year>1999</year><plot>人工简介</plot></movie>', encoding="utf-8")
        meta = make_meta(title="新标题", year="2001", plot="新简介", rating=9.4)
        res = nfo.update_nfo(meta, self.path, mode="merge", dateadded=self.date)
        self.assertTrue(res["updated"])
        self.assertIn("title", res["protected"])
        self.assertIn("year", res["protected"])
        self.assertIn("plot", res["protected"])
        self.assertNotIn("title", res["changed"])
        self.assertIn("originaltitle", res["changed"])
        self.assertIn("rating", res["changed"])
        parsed = nfo.parse_nfo(str(self.path))
        self.assertEqual(parsed["title"], "人工标题")
        self.assertEqual(parsed["year"], "1999")
        self.assertEqual(parsed["plot"], "人工简介")
        self.assertEqual(parsed["originaltitle"], "千与千寻")
        self.assertEqual(parsed["rating"], "9.4")
        self.assertEqual(parsed["lockdata"], "true")
        self.assertFalse(Path(str(self.path) + ".tmp").exists())

    def test_update_mode_overwrites_only_whitelisted_fields(self):
        self.path.write_text(
            '<movie><title>人工标题</title><year>1999</year><plot>人工简介</plot></movie>',
            encoding="utf-8")
        meta = make_meta(title="新标题", year="2001", plot="新简介")
        res = nfo.update_nfo(meta, self.path, mode="update", overwrite_fields=["title"],
                             dateadded=self.date)
        parsed = nfo.parse_nfo(str(self.path))
        self.assertEqual(parsed["title"], "新标题")
        self.assertEqual(parsed["year"], "1999")
        self.assertEqual(parsed["plot"], "人工简介")
        self.assertIn("title", res["changed"])
        self.assertIn("year", res["protected"])
        self.assertIn("plot", res["protected"])

    def test_protect_fields_blocks_overwrite(self):
        self.path.write_text('<movie><title>人工标题</title></movie>', encoding="utf-8")
        meta = make_meta(title="新标题")
        res = nfo.update_nfo(meta, self.path, mode="update", overwrite_fields=["title"],
                             protect_fields=["title"])
        self.assertEqual(nfo.parse_nfo(str(self.path))["title"], "人工标题")
        self.assertIn("title", res["protected"])
        self.assertNotIn("title", res["changed"])

    def test_repeated_lists_only_replaced_when_allowed(self):
        self.path.write_text(
            '<movie><title>千与千寻</title><genre>手工类型</genre><uniqueid type="douban" default="true">1291561</uniqueid></movie>',
            encoding="utf-8")
        meta = make_meta()
        res = nfo.update_nfo(meta, self.path, mode="merge", dateadded=self.date)
        self.assertIn("genre", res["protected"])
        parsed = nfo.parse_nfo(str(self.path))
        self.assertEqual(parsed["genres"], ["手工类型"])
        self.assertIn("actor", res["changed"])
        # update 模式且允许覆盖 genre 才替换
        res2 = nfo.update_nfo(meta, self.path, mode="update", overwrite_fields=["genre"])
        self.assertIn("genre", res2["changed"])
        self.assertEqual(nfo.parse_nfo(str(self.path))["genres"], ["动画", "奇幻"])

    def test_corrupt_nfo_preserved_untouched(self):
        raw = b"<movie><title>broken"
        self.path.write_bytes(raw)
        res = nfo.update_nfo(make_meta(), self.path, mode="update", overwrite_fields=["title"])
        self.assertFalse(res["updated"])
        self.assertIn("corrupt_nfo", res["protected"])
        self.assertEqual(res["changed"], [])
        self.assertEqual(self.path.read_bytes(), raw)
        self.assertFalse(Path(str(self.path) + ".tmp").exists())

    def test_identical_content_no_rewrite(self):
        meta = make_meta()
        nfo.write_nfo(meta, self.path, dateadded=self.date)
        mtime_before = self.path.stat().st_mtime_ns
        res = nfo.update_nfo(meta, self.path, dateadded=self.date)
        self.assertFalse(res["updated"])
        self.assertEqual(res["changed"], [])
        self.assertEqual(self.path.stat().st_mtime_ns, mtime_before)

    def test_refuses_video_extension_targets(self):
        for name in ("movie.mp4", "movie.mkv", "movie.avi"):
            with self.assertRaises(ValueError):
                nfo.update_nfo(make_meta(), self.root / name)
            with self.assertRaises(ValueError):
                nfo.write_nfo(make_meta(), self.root / name)


class EngineExportProtectionTests(unittest.TestCase):
    def test_engine_write_assets_overwrite_preserves_manual_nfo(self):
        import io
        from PIL import Image
        from scrapercraft import engine
        from scrapercraft.errors import ProviderError
        from scrapercraft.providers.base import BaseProvider

        def jpeg(w, h, seed):
            im = Image.effect_noise((w, h), 50 + seed).convert("RGB")
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=90)
            return buf.getvalue()

        images = {
            "https://img.test/poster.jpg": jpeg(600, 900, 1),
            "https://img.test/still.jpg": jpeg(1600, 900, 2),
        }

        class P(BaseProvider):
            key = "fake"
            display_name = "测试"

            def search(self, keyword, limit=20):
                return []

            def fetch_metadata(self, subject_id):
                raise ProviderError("not used")

            def download_image(self, url):
                if url not in images:
                    raise ProviderError("404")
                return images[url]

        meta = make_meta(title="流浪地球2", original_title="流浪地球2",
                         poster_urls=["https://img.test/poster.jpg"],
                         fanart_candidates=[{"url": "https://img.test/still.jpg"}])
        root = Path(tempfile.mkdtemp(prefix="mdc_v09_export_"))
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        video = root / "原始.mkv"
        video.write_bytes(b"fake-video-bytes")
        manual_nfo = root / "流浪地球2.nfo"
        manual_nfo.write_text(
            '<?xml version="1.0" encoding="utf-8"?><movie><title>我的人工标题</title>'
            '<year>1999</year><plot>手工简介</plot></movie>', encoding="utf-8")
        logs = []
        result = engine.write_assets(P(), meta, root, overwrite=True, log=logs.append)
        parsed = nfo.parse_nfo(str(manual_nfo))
        self.assertEqual(parsed["title"], "我的人工标题")
        self.assertEqual(parsed["plot"], "手工简介")
        # 缺失字段被增量补充，人工字段受保护
        self.assertEqual(parsed["originaltitle"], "流浪地球2")
        self.assertTrue(any("受保护" in line for line in logs))
        self.assertTrue((root / "流浪地球2-poster.jpg").is_file())
        self.assertEqual(video.read_bytes(), b"fake-video-bytes")
        self.assertTrue(str(manual_nfo) in result.skipped or str(manual_nfo) in result.written)


if __name__ == "__main__":
    unittest.main()
