# -*- coding: utf-8 -*-
"""旧 NFO 标题番号修复测试（离线）：增量更新自动修复 + 批量修复工具。"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft import nfo  # noqa: E402
from scrapercraft.models import Metadata  # noqa: E402

UUID = "eb33a879-75d0-44d6-9a36-7f041eda31e9"
OLD_WITH_UUID = """<?xml version="1.0" encoding="utf-8"?>
<movie>
  <title>eb33a879-75d0-44d6-9a36-7f041eda31e9 可爱紧致小穴试镜</title>
  <originaltitle>Cute Tight Pussy Audition</originaltitle>
  <sorttitle>eb33a879-75d0-44d6-9a36-7f041eda31e9</sorttitle>
  <num>Vixen.26.12.18</num>
  <dateadded>2026-12-25 22:41:15</dateadded>
  <year>2026</year>
  <plot>Lula is a mover and a shaker.</plot>
  <outline>已有独立短简介</outline>
  <runtime>46</runtime>
  <country>US</country>
  <studio>Vixen</studio>
  <publisher>Vixen Media Group</publisher>
  <director>Julia Grandi</director>
  <actor><name>Lula Stocch</name><type>Actor</type><order>0</order></actor>
  <uniqueid type="theporndb_ext" default="true">eb33a879-75d0-44d6-9a36-7f041eda31e9</uniqueid>
  <website>https://theporndb.net/scenes/vixen-cute-tight-pussy-audition</website>
  <lockdata>true</lockdata>
  <streamdetails><video><codec>h264</codec><width>1920</width><height>1080</height></video></streamdetails>
</movie>
"""

OLD_MISSING_PREFIX = """<?xml version="1.0" encoding="utf-8"?>
<movie>
  <title>可爱紧致小穴试镜</title>
  <originaltitle>Cute Tight Pussy Audition</originaltitle>
  <sorttitle>可爱紧致小穴试镜</sorttitle>
  <num>Vixen.26.12.18</num>
  <dateadded>2026-12-25 22:41:15</dateadded>
  <plot>Lula is a mover and a shaker.</plot>
  <uniqueid type="theporndb_ext" default="true">eb33a879-75d0-44d6-9a36-7f041eda31e9</uniqueid>
  <lockdata>true</lockdata>
  <streamdetails><video><codec>h264</codec><width>1920</width><height>1080</height></video></streamdetails>
</movie>
"""


def _meta(number="Vixen.26.12.18", title_cn="可爱紧致小穴试镜", provider="theporndb_ext", uid=UUID):
    return Metadata(
        provider=provider, id=uid, number=number,
        title="Cute Tight Pussy Audition", original_title="Cute Tight Pussy Audition",
        title_cn=title_cn, plot="Lula is a mover and a shaker.", year="2026",
        external_ids=[{"provider": provider, "id": uid}],
    )


class LegacyTitleUpdateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="legacy_nfo_update_"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        patcher = mock.patch("scrapercraft.paths.data_dir", return_value=self.root / "appdata")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.path = self.root / "movie.nfo"
        self.path.write_text(OLD_WITH_UUID, encoding="utf-8")

    def test_merge_repairs_uuid_title_and_sorttitle(self):
        res = nfo.update_nfo(_meta(), self.path, mode="merge", dateadded="2026-12-25 22:41:15")
        self.assertTrue(res["updated"])
        self.assertIn("title", res["changed"])
        self.assertIn("sorttitle", res["changed"])
        self.assertNotIn("title", res["protected"])
        self.assertNotIn("sorttitle", res["protected"])
        parsed = nfo.parse_nfo(self.path)
        self.assertEqual(parsed["title"], "Vixen.26.12.18 可爱紧致小穴试镜")
        self.assertEqual(parsed["sorttitle"], "Vixen.26.12.18")
        self.assertEqual(parsed["originaltitle"], "Cute Tight Pussy Audition")
        self.assertEqual(parsed["num"], "Vixen.26.12.18")
        self.assertEqual(parsed["uniqueids"],
                         [{"type": "theporndb_ext", "id": UUID, "default": True}])
        self.assertEqual(parsed["outline"], "已有独立短简介")
        self.assertEqual(parsed["publisher"], "Vixen Media Group")
        self.assertEqual(parsed["directors"], ["Julia Grandi"])
        self.assertEqual(parsed["actors"], ["Lula Stocch"])
        self.assertEqual(parsed["plot"], "Lula is a mover and a shaker.")
        self.assertEqual(parsed["lockdata"], "true")
        self.assertIsNotNone(ET.parse(self.path).getroot().find("streamdetails"))

    def test_merge_repairs_missing_number_prefix_when_title_is_bare_base(self):
        self.path.write_text(OLD_MISSING_PREFIX, encoding="utf-8")
        res = nfo.update_nfo(_meta(), self.path, mode="merge", dateadded="2026-12-25 22:41:15")
        parsed = nfo.parse_nfo(self.path)
        self.assertEqual(parsed["title"], "Vixen.26.12.18 可爱紧致小穴试镜")
        self.assertEqual(parsed["sorttitle"], "Vixen.26.12.18")
        self.assertIn("title", res["changed"])
        self.assertNotIn("title", res["protected"])

    def test_merge_keeps_manual_title_without_prefix_protected(self):
        xml = OLD_MISSING_PREFIX.replace(
            "<title>可爱紧致小穴试镜</title>", "<title>我的人工标题</title>").replace(
            "<sorttitle>可爱紧致小穴试镜</sorttitle>", "<sorttitle>人工排序</sorttitle>")
        self.path.write_text(xml, encoding="utf-8")
        res = nfo.update_nfo(_meta(), self.path, mode="merge", dateadded="2026-12-25 22:41:15")
        parsed = nfo.parse_nfo(self.path)
        self.assertEqual(parsed["title"], "我的人工标题")
        self.assertEqual(parsed["sorttitle"], "人工排序")
        self.assertIn("title", res["protected"])
        self.assertIn("sorttitle", res["protected"])

    def test_merge_same_legacy_behavior_for_jav_prefix(self):
        self.path.write_text(
            '<?xml version="1.0"?><movie><title>中文标题</title><sorttitle>中文标题</sorttitle>'
            '<num>SNOS-469</num></movie>', encoding="utf-8")
        meta = Metadata(provider="fanza", id="snos00469", number="SNOS-469",
                        title="日文原标题", title_cn="中文标题",
                        external_ids=[{"provider": "fanza", "id": "snos00469"}])
        res = nfo.update_nfo(meta, self.path, mode="merge", dateadded="2026-12-25 00:00:00")
        parsed = nfo.parse_nfo(self.path)
        self.assertEqual(parsed["title"], "SNOS-469 中文标题")
        self.assertEqual(parsed["sorttitle"], "SNOS-469")
        self.assertIn("title", res["changed"])


class LegacyTitleBatchRepairTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="legacy_nfo_batch_"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        patcher = mock.patch("scrapercraft.paths.data_dir", return_value=self.root / "appdata")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.out = self.root / "out"
        (self.out / "a").mkdir(parents=True)
        (self.out / "b").mkdir(parents=True)
        self.a = self.out / "a" / "movie.nfo"
        self.b = self.out / "b" / "movie.nfo"
        self.a.write_text(OLD_WITH_UUID, encoding="utf-8")
        self.b.write_text(OLD_MISSING_PREFIX, encoding="utf-8")

    def test_batch_repair_changes_titles_only_and_is_idempotent(self):
        before_a = nfo.parse_nfo(self.a)
        before_b = nfo.parse_nfo(self.b)
        res = nfo.repair_legacy_nfo_titles(self.out, backup=True)
        self.assertEqual(res["checked"], 2)
        self.assertEqual(sorted(res["changed"]), sorted([str(self.a), str(self.b)]))
        self.assertEqual(len(res["backups"]), 2)
        self.assertTrue(list((self.root / "appdata" / "nfo_backups").glob("*.bak")))
        for path, before in ((self.a, before_a), (self.b, before_b)):
            after = nfo.parse_nfo(path)
            self.assertEqual(after["title"], "Vixen.26.12.18 可爱紧致小穴试镜")
            self.assertEqual(after["sorttitle"], "Vixen.26.12.18")
            for key in ("num", "originaltitle", "dateadded", "plot", "outline", "year",
                        "runtime", "countries", "studio", "publisher", "directors",
                        "actors", "uniqueids", "website", "lockdata"):
                self.assertEqual(after.get(key), before.get(key), key)
            self.assertIsNotNone(ET.parse(path).getroot().find("streamdetails"))
        bytes_a = self.a.read_bytes()
        bytes_b = self.b.read_bytes()
        again = nfo.repair_legacy_nfo_titles(self.out, backup=True)
        self.assertEqual(again["changed"], [])
        self.assertEqual(again["unchanged"], sorted([str(self.a), str(self.b)]))
        self.assertEqual(again["backups"], [])
        self.assertEqual(self.a.read_bytes(), bytes_a)
        self.assertEqual(self.b.read_bytes(), bytes_b)

    def test_batch_repair_skips_manual_or_invalid_and_normalizes_case_duplicate(self):
        c = self.out / "c.nfo"
        c.write_text(
            '<?xml version="1.0"?><movie><title>vixen.26.12.18 可爱紧致小穴试镜</title>'
            '<sorttitle>vixen.26.12.18</sorttitle><num>Vixen.26.12.18</num></movie>',
            encoding="utf-8")
        d = self.out / "d.nfo"
        d.write_text(
            '<?xml version="1.0"?><movie><title>普通电影</title><num>普通电影</num></movie>',
            encoding="utf-8")
        e = self.out / "e.nfo"
        e.write_text("<movie><title>broken", encoding="utf-8")
        res = nfo.repair_legacy_nfo_titles(self.out, backup=False)
        self.assertIn(str(c), res["changed"])
        self.assertIn(str(d), res["skipped"])
        self.assertIn(str(e), res["skipped"])
        parsed_c = nfo.parse_nfo(c)
        self.assertEqual(parsed_c["title"], "Vixen.26.12.18 可爱紧致小穴试镜")
        self.assertEqual(parsed_c["sorttitle"], "Vixen.26.12.18")
        self.assertEqual(parsed_c["title"].count("26.12.18"), 1, "不重复添加番号")
        self.assertEqual(d.read_text(encoding="utf-8"),
                         '<?xml version="1.0"?><movie><title>普通电影</title><num>普通电影</num></movie>',
                         "中文 num 的普通电影 NFO 不处理")

    def test_batch_repair_requires_directory(self):
        with self.assertRaises(NotADirectoryError):
            nfo.repair_legacy_nfo_titles(self.root / "missing")


if __name__ == "__main__":
    unittest.main()
