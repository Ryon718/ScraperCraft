# -*- coding: utf-8 -*-
"""Genre / Tag / Series 三字段完整链路测试（离线）。

覆盖：多源归一、Tag 独立优先与 Genre 回退、Series 标准 <set> 输出、
NFO 读取回填编辑器、编辑器保存、以及含 uniqueid/website/streamdetails 的往返保真。
"""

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
from scrapercraft.providers.merger import MergedEntry, merge_metadata  # noqa: E402

ROUNDSLIP_NFO = """<?xml version="1.0" encoding="utf-8"?>
<movie>
  <title>往返样本</title>
  <originaltitle>Roundtrip Sample</originaltitle>
  <sorttitle>往返样本</sorttitle>
  <num>RT-001</num>
  <dateadded>2026-01-02 03:04:05</dateadded>
  <rating>7.9</rating>
  <year>2026</year>
  <premiered>2026-01-01</premiered>
  <releasedate>2026-01-01</releasedate>
  <plot>完整简介</plot>
  <outline>简短摘要</outline>
  <runtime>118</runtime>
  <genre>単体作品</genre>
  <genre>4K</genre>
  <country>JP</country>
  <studio>制作商A</studio>
  <publisher>发行商B</publisher>
  <actor><name>演员甲</name><type>Actor</type><order>0</order></actor>
  <tag>独立标签一</tag>
  <tag>独立标签二</tag>
  <uniqueid type="dmm" default="true">rt001</uniqueid>
  <uniqueid type="javbus">RT-001</uniqueid>
  <website>https://example.test/detail/rt001</website>
  <set><name>系列甲</name><overview>系列简介甲</overview></set>
  <trailer>https://example.test/trailer.mp4</trailer>
  <want_count>42</want_count>
  <lockdata>true</lockdata>
  <streamdetails>
    <video><codec>h264</codec><width>1920</width><height>1080</height></video>
    <audio><codec>aac</codec><channels>2</channels></audio>
  </streamdetails>
</movie>
"""


def _stream_signature(root: ET.Element):
    el = root.find("streamdetails")
    if el is None:
        return None
    xml = ET.tostring(el, encoding="unicode")
    try:
        return ET.canonicalize(xml, strip_text=True)
    except (AttributeError, TypeError):
        return "".join(xml.split())


class GenreTagSeriesTests(unittest.TestCase):
    def test_genres_multi_source_synonyms_and_quality_labels(self):
        entries = [
            MergedEntry("fanza", Metadata(provider="fanza", id="1", title="T",
                                          genres=["単体作品", "4K", "ハイビジョン"]), 0),
            MergedEntry("javbus", Metadata(provider="javbus", id="2", title="T",
                                           genres=["單體作品", "高畫質", "4K"]), 1),
        ]
        merged = merge_metadata(entries)
        self.assertEqual(merged.metadata.genres, ["単体作品", "4K", "高画质"])
        self.assertEqual([e.text for e in nfo.build_nfo(merged.metadata).findall("genre")],
                         ["単体作品", "4K", "高画质"])
        raw = [s["value"] for s in merged.sources if s["field"] == "genres"]
        self.assertIn("單體作品", raw[1], "Provider 原始写法必须保留")

    def test_independent_tag_wins_over_genre_fallback(self):
        entries = [
            MergedEntry("p1", Metadata(provider="p1", id="1", title="T",
                                       genres=["genreA"], tags=["genreA"]), 0),
            MergedEntry("p2", Metadata(provider="p2", id="2", title="T",
                                       genres=["genreB"], tags=["tagX", "tagY", "tagX"]), 1),
        ]
        merged = merge_metadata(entries)
        self.assertEqual(merged.metadata.tags, ["tagX", "tagY"])
        self.assertEqual(merged.merge_report["cleaned"]["tags"]["source"], "independent")
        self.assertEqual(merged.merge_report["cleaned"]["tags"]["providers"], ["p2"])
        self.assertEqual([e.text for e in nfo.build_nfo(merged.metadata).findall("tag")],
                         ["tagX", "tagY"])
        raw = [s["value"] for s in merged.sources if s["field"] == "tags"]
        self.assertEqual(raw, [["genreA"], ["tagX", "tagY", "tagX"]])

    def test_tag_fallback_from_final_genres_and_same_content_kept(self):
        entries = [
            MergedEntry("p1", Metadata(provider="p1", id="1", title="T",
                                       genres=["単体作品", "4K"], tags=["単体作品", "4K"]), 0),
        ]
        merged = merge_metadata(entries)
        self.assertEqual(merged.metadata.tags, merged.metadata.genres)
        root = nfo.build_nfo(merged.metadata)
        self.assertEqual([e.text for e in root.findall("tag")],
                         [e.text for e in root.findall("genre")])
        self.assertEqual(merged.merge_report["cleaned"]["tags"]["source"], "genre_fallback")

    def test_no_genre_no_tag_outputs_nothing(self):
        merged = merge_metadata([MergedEntry("p", Metadata(provider="p", id="1", title="T"), 0)])
        self.assertEqual(merged.metadata.tags, [])
        self.assertIsNone(nfo.build_nfo(merged.metadata).find("tag"))

    def test_series_set_output_and_no_false_series(self):
        meta = Metadata(provider="p", id="1", title="T", series="系列甲",
                        studio="制作商A", publisher="发行商B", actors=["演员甲"])
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("set/name"), "系列甲")
        self.assertIsNone(root.find("set/overview"))
        self.assertIsNone(root.find("series"), "不得实现成普通 <series> 字段")

        overview = Metadata(provider="p", id="1", title="T", series="系列甲",
                            extra={"set": {"name": "系列甲", "overview": "系列简介"}})
        self.assertEqual(nfo.build_nfo(overview).findtext("set/overview"), "系列简介")

        no_series = Metadata(provider="p", id="1", title="T",
                             studio="制作商A", publisher="发行商B", actors=["演员甲"])
        self.assertIsNone(nfo.build_nfo(no_series).find("set"))

    def test_series_conflict_records_sources_and_reason(self):
        entries = [
            MergedEntry("fanza", Metadata(provider="fanza", id="1", title="T", series="系列甲"), 0),
            MergedEntry("javbus", Metadata(provider="javbus", id="2", title="T", series="系列乙"), 1),
        ]
        merged = merge_metadata(entries)
        self.assertEqual(merged.metadata.series, "系列甲")
        self.assertEqual(merged.conflicts["series"], ["系列甲", "系列乙"])
        report = merged.merge_report["fields"]["series"]
        self.assertEqual(len(report["sources"]), 2)
        self.assertIn("不把 Studio/Publisher/演员/番号推定为系列", report["reason"])


class NfoRoundtripTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="sc_gts_roundtrip_"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        patcher = mock.patch("scrapercraft.paths.data_dir", return_value=self.root / "appdata")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.path = self.root / "movie.nfo"
        self.path.write_text(ROUNDSLIP_NFO, encoding="utf-8")

    def test_read_back_fills_all_three_fields(self):
        parsed = nfo.parse_nfo(self.path)
        fields = nfo.manual_fields_from_nfo(parsed)
        self.assertEqual(parsed["genres"], ["単体作品", "4K"])
        self.assertEqual(parsed["tags"], ["独立标签一", "独立标签二"])
        self.assertEqual(parsed["set"], "系列甲")
        self.assertEqual(parsed["set_overview"], "系列简介甲")
        self.assertEqual(fields["series"], "系列甲")
        self.assertEqual(fields["series_overview"], "系列简介甲")
        self.assertEqual(fields["tags"], "独立标签一,独立标签二")
        self.assertIn("series_overview", nfo.MANUAL_NFO_FIELDS)

    def test_no_change_save_preserves_all_original_content(self):
        before = nfo.parse_nfo(self.path)
        before_stream = _stream_signature(ET.fromstring(self.path.read_text(encoding="utf-8")))
        fields = nfo.manual_fields_from_nfo(before)
        result = nfo.write_manual_nfo(self.path, fields, lockdata=True, backup=False)
        self.assertTrue(result["changed"])
        after_root = ET.fromstring(self.path.read_text(encoding="utf-8"))
        after = nfo.parse_nfo(after_root)
        self.assertEqual(after, before, "所有已解析字段都应原样保留")
        self.assertEqual(_stream_signature(after_root), before_stream, "streamdetails 不得丢失")
        # 再次读取并保存应完全不变化
        second = nfo.write_manual_nfo(self.path, nfo.manual_fields_from_nfo(after),
                                      lockdata=True, backup=False)
        self.assertFalse(second["changed"])

    def test_edit_tags_and_series_only_touches_those_fields(self):
        before = nfo.parse_nfo(self.path)
        before_stream = _stream_signature(ET.fromstring(self.path.read_text(encoding="utf-8")))
        fields = nfo.manual_fields_from_nfo(before)
        fields["tags"] = "新标签A,新标签B"
        fields["series"] = "新系列"
        fields["series_overview"] = "新系列简介"
        nfo.write_manual_nfo(self.path, fields, lockdata=True, backup=False)
        after = nfo.parse_nfo(self.path)
        self.assertEqual(after["tags"], ["新标签A", "新标签B"])
        self.assertEqual(after["set"], "新系列")
        self.assertEqual(after["set_overview"], "新系列简介")
        self.assertEqual(_stream_signature(ET.fromstring(self.path.read_text(encoding="utf-8"))),
                         before_stream, "streamdetails 不得丢失")
        for key in ("num", "title", "plot", "genres", "uniqueids", "website",
                    "lockdata", "dateadded", "actor_orders"):
            if key in before:
                self.assertEqual(after.get(key), before.get(key), key)


if __name__ == "__main__":
    unittest.main()
