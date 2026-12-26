# -*- coding: utf-8 -*-
"""NFO 元数据字段完整性测试（离线）。

覆盖：基础字段映射、Genre/Tag 回退与独立值、Publisher/Director 有无、
Series/Overview 与空 set 保护、outline 仅独立数据、NFO 解析/手动保存往返保真、
连续保存幂等、update_nfo 增量补充缺失字段，以及 ThePornDB 欧美样本规则。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import tkinter as tk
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

LONG_PLOT = "完整剧情段落。" * 120  # 720 字，超过旧版 300 字截断阈值

SAMPLE_NFO = """<?xml version="1.0" encoding="utf-8"?>
<movie>
  <title>Marica Chanelle 希望她的双手按摩总是以 DP 三人行收场</title>
  <originaltitle>Marica Chanelle Wants Her Four-Hand Massages To Always End In A DP Threesome</originaltitle>
  <sorttitle>Marica Chanelle 希望她的双手按摩总是以 DP 三人行收场</sorttitle>
  <num>AnalIntroductions.26.10.26</num>
  <dateadded>2026-12-25 23:03:31</dateadded>
  <year>2026</year>
  <premiered>2026-10-26</premiered>
  <releasedate>2026-10-26</releasedate>
  <outline>已有独立短简介</outline>
  <plot>像Marica Chanelle这样丰满的发型师生活令人疲惫。</plot>
  <runtime>38</runtime>
  <country>US</country>
  <studio>Anal Introductions</studio>
  <publisher>Private</publisher>
  <director>Private</director>
  <actor><name>Marica Chanelle</name><type>Actor</type><order>0</order></actor>
  <genre>已有类别</genre>
  <tag>已有标签</tag>
  <uniqueid type="theporndb_ext" default="true">a3c1f862-6528-4caa-9d30-977197e74146</uniqueid>
  <website>https://theporndb.net/scenes/analintroductions-marica-chanelle</website>
  <lockdata>true</lockdata>
  <streamdetails>
    <video><codec>hevc</codec><width>1920</width><height>1080</height><durationinseconds>2266</durationinseconds></video>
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


class NfoFieldMappingTests(unittest.TestCase):
    def test_basic_fields_written_and_empty_fields_omitted(self):
        meta = Metadata(
            provider="test", id="id-1", title="测试标题", original_title="Original Title",
            number="Vixen.26.12.18", year="2026", premiered="2026-12-18", plot=LONG_PLOT,
            runtime=118, countries=["US", "JP"], studio="StudioX", publisher="PublisherY",
            directors=["DirectorA"], actors=["ActorA", "ActorB"], rating=8.26,
            genres=["类别一"], tags=["标签一"],
        )
        root = nfo.build_nfo(meta, lockdata=True, dateadded="2026-12-20 00:00:00")
        self.assertEqual(root.findtext("title"), "测试标题")
        self.assertEqual(root.findtext("originaltitle"), "Original Title")
        self.assertEqual(root.findtext("sorttitle"), "测试标题")
        self.assertEqual(root.findtext("num"), "Vixen.26.12.18")
        self.assertEqual(root.findtext("year"), "2026")
        self.assertEqual(root.findtext("premiered"), "2026-12-18")
        self.assertEqual(root.findtext("releasedate"), "2026-12-18")
        self.assertEqual(root.findtext("plot"), LONG_PLOT)
        self.assertEqual(root.findtext("runtime"), "118")
        self.assertEqual([e.text for e in root.findall("country")], ["US", "JP"])
        self.assertEqual(root.findtext("studio"), "StudioX")
        self.assertEqual(root.findtext("publisher"), "PublisherY")
        self.assertEqual([e.text for e in root.findall("director")], ["DirectorA"])
        self.assertEqual([a.findtext("name") for a in root.findall("actor")], ["ActorA", "ActorB"])
        self.assertEqual([e.text for e in root.findall("genre")], ["类别一"])
        self.assertEqual([e.text for e in root.findall("tag")], ["标签一"])
        self.assertEqual(root.findtext("rating"), "8.3")
        self.assertIsNone(root.find("outline"), "无独立 outline 数据不生成")
        self.assertIsNone(root.find("set"))

        minimal = nfo.build_nfo(Metadata(provider="test", id="id-2", title="仅标题"))
        # originaltitle 在缺失原始标题时按既有规则回退为标题（非空节点）
        self.assertEqual(minimal.findtext("originaltitle"), "仅标题")
        self.assertEqual(minimal.findtext("sorttitle"), "仅标题")
        for tag in ("year", "premiered", "releasedate", "plot", "outline",
                    "runtime", "rating", "country", "studio", "publisher", "director",
                    "actor", "genre", "tag", "set"):
            self.assertIsNone(minimal.find(tag), tag)

    def test_outline_only_from_independent_data_and_plot_not_truncated(self):
        meta = Metadata(provider="test", id="1", title="T", plot=LONG_PLOT,
                        overview_cn="中文完整简介。" + "内容" * 200)
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("plot"), meta.overview_cn)
        self.assertIsNone(root.find("outline"), "缺失独立 outline 时不从 plot 截取")
        self.assertEqual(len(root.findtext("plot") or ""), len(meta.overview_cn))

        explicit = Metadata(provider="test", id="1", title="T", plot=LONG_PLOT,
                            overview_cn="中文简介", extra={"outline": "独立短简介"})
        root2 = nfo.build_nfo(explicit)
        self.assertEqual(root2.findtext("outline"), "独立短简介")
        self.assertEqual(root2.findtext("plot"), "中文简介")
        tags = [el.tag for el in root2]
        self.assertLess(tags.index("outline"), tags.index("plot"))

        only_plot = nfo.build_nfo(Metadata(provider="test", id="1", title="T", plot=LONG_PLOT))
        self.assertEqual(only_plot.findtext("plot"), LONG_PLOT)
        self.assertIsNone(only_plot.find("outline"))

    def test_publisher_and_director_present_or_absent(self):
        absent = nfo.build_nfo(Metadata(provider="test", id="1", title="T"))
        self.assertIsNone(absent.find("publisher"))
        self.assertIsNone(absent.find("director"))
        present = nfo.build_nfo(Metadata(provider="test", id="1", title="T",
                                         publisher="发行商", directors=["导演一", "导演二"]))
        self.assertEqual(present.findtext("publisher"), "发行商")
        self.assertEqual([e.text for e in present.findall("director")], ["导演一", "导演二"])

    def test_series_and_overview_set_and_no_false_set(self):
        meta = Metadata(provider="test", id="1", title="T", series="系列甲",
                        extra={"set": {"name": "系列甲", "overview": "系列简介甲"}})
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("set/name"), "系列甲")
        self.assertEqual(root.findtext("set/overview"), "系列简介甲")
        self.assertIsNone(root.find("series"))

        plain = nfo.build_nfo(Metadata(provider="test", id="1", title="T", series="系列乙"))
        self.assertEqual(plain.findtext("set/name"), "系列乙")
        self.assertIsNone(plain.find("set/overview"))

        none = nfo.build_nfo(Metadata(provider="test", id="1", title="T", studio="片商",
                                      publisher="发行商", actors=["演员"], number="ABC-001"))
        self.assertIsNone(none.find("set"), "不得把 Studio/Publisher/演员/番号当作系列")

    def test_genre_tag_independent_and_fallback(self):
        # 无独立 Tag：由最终 Genre 回退生成 Tag，内容相同也保留
        merged = merge_metadata([MergedEntry(
            "p1", Metadata(provider="p1", id="1", title="T", genres=["类型A", "类型B"]), 0)])
        self.assertEqual(merged.metadata.genres, ["类型A", "类型B"])
        self.assertEqual(merged.metadata.tags, merged.metadata.genres)
        root = nfo.build_nfo(merged.metadata)
        self.assertEqual([e.text for e in root.findall("genre")], ["类型A", "类型B"])
        self.assertEqual([e.text for e in root.findall("tag")], ["类型A", "类型B"])

        # 有独立 Tag：优先独立值，不和 Genre 混写
        merged2 = merge_metadata([MergedEntry(
            "p1", Metadata(provider="p1", id="2", title="T",
                           genres=["类型A"], tags=["独立标签X", "独立标签Y"]), 0)])
        self.assertEqual(merged2.metadata.genres, ["类型A"])
        self.assertEqual(merged2.metadata.tags, ["独立标签X", "独立标签Y"])
        root2 = nfo.build_nfo(merged2.metadata)
        self.assertEqual([e.text for e in root2.findall("genre")], ["类型A"])
        self.assertEqual([e.text for e in root2.findall("tag")], ["独立标签X", "独立标签Y"])

    def test_update_nfo_merge_fills_missing_scalar_and_list_fields(self):
        with tempfile.TemporaryDirectory(prefix="nfo_update_fill_") as tmp:
            path = Path(tmp) / "movie.nfo"
            path.write_text(
                '<?xml version="1.0" encoding="utf-8"?><movie>'
                '<title>人工标题</title><plot>人工简介</plot>'
                '<uniqueid type="theporndb_ext" default="true">uid-1</uniqueid>'
                '<lockdata>true</lockdata>'
                '<streamdetails><video><codec>h264</codec></video></streamdetails>'
                '</movie>', encoding="utf-8")
            meta = Metadata(provider="theporndb_ext", id="uid-1", title="新标题", number="N-1",
                            plot="新简介", studio="制作商", publisher="发行商",
                            directors=["导演"], genres=["类别"], tags=["标签"])
            res = nfo.update_nfo(meta, path, mode="merge", dateadded="2026-12-25 00:00:00")
            self.assertTrue(res["updated"])
            self.assertIn("title", res["protected"])
            self.assertIn("plot", res["protected"])
            parsed = nfo.parse_nfo(path)
            self.assertEqual(parsed["title"], "人工标题")
            self.assertEqual(parsed["plot"], "人工简介")
            self.assertEqual(parsed["num"], "N-1")
            self.assertEqual(parsed["studio"], "制作商")
            self.assertEqual(parsed["publisher"], "发行商")
            self.assertEqual(parsed["directors"], ["导演"])
            self.assertEqual(parsed["genres"], ["类别"])
            self.assertEqual(parsed["tags"], ["标签"])
            self.assertEqual(parsed["lockdata"], "true")
            self.assertEqual(parsed["uniqueids"], [{"type": "theporndb_ext", "id": "uid-1", "default": True}])
            root = ET.parse(path).getroot()
            self.assertEqual(root.findtext("streamdetails/video/codec"), "h264")


class NfoRoundtripAndEditorTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="nfo_complete_"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        patcher = mock.patch("scrapercraft.paths.data_dir", return_value=self.root / "appdata")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.path = self.root / "movie.nfo"
        self.path.write_text(SAMPLE_NFO, encoding="utf-8")

    def test_parse_nfo_reads_all_sample_fields(self):
        parsed = nfo.parse_nfo(self.path)
        self.assertEqual(parsed["title"], "Marica Chanelle 希望她的双手按摩总是以 DP 三人行收场")
        self.assertEqual(parsed["originaltitle"],
                         "Marica Chanelle Wants Her Four-Hand Massages To Always End In A DP Threesome")
        self.assertEqual(parsed["num"], "AnalIntroductions.26.10.26")
        self.assertEqual(parsed["year"], "2026")
        self.assertEqual(parsed["premiered"], "2026-10-26")
        self.assertEqual(parsed["releasedate"], "2026-10-26")
        self.assertEqual(parsed["outline"], "已有独立短简介")
        self.assertEqual(parsed["plot"], "像Marica Chanelle这样丰满的发型师生活令人疲惫。")
        self.assertEqual(parsed["runtime"], "38")
        self.assertEqual(parsed["countries"], ["US"])
        self.assertEqual(parsed["studio"], "Anal Introductions")
        self.assertEqual(parsed["publisher"], "Private")
        self.assertEqual(parsed["directors"], ["Private"])
        self.assertEqual(parsed["actors"], ["Marica Chanelle"])
        self.assertEqual(parsed["genres"], ["已有类别"])
        self.assertEqual(parsed["tags"], ["已有标签"])
        self.assertEqual(parsed["website"], "https://theporndb.net/scenes/analintroductions-marica-chanelle")
        self.assertEqual(parsed["lockdata"], "true")
        fields = nfo.manual_fields_from_nfo(parsed)
        self.assertEqual(fields["genres"], "已有类别")
        self.assertEqual(fields["publisher"], "Private")
        self.assertEqual(fields["outline"], "已有独立短简介")

    def test_manual_save_preserves_other_fields_and_is_idempotent(self):
        before = nfo.parse_nfo(self.path)
        before_stream = _stream_signature(ET.fromstring(self.path.read_text(encoding="utf-8")))
        fields = nfo.manual_fields_from_nfo(before)
        fields["genres"] = "已有类别,新增类别"
        result = nfo.write_manual_nfo(self.path, fields, lockdata=True, backup=True)
        self.assertTrue(result["changed"])
        root = ET.fromstring(self.path.read_text(encoding="utf-8"))
        after = nfo.parse_nfo(root)
        self.assertEqual(after["genres"], ["已有类别", "新增类别"])
        self.assertEqual(_stream_signature(root), before_stream, "streamdetails 不丢失")
        for key in ("title", "originaltitle", "sorttitle", "num", "year", "premiered",
                    "releasedate", "outline", "plot", "runtime", "countries", "studio",
                    "publisher", "directors", "actors", "tags", "uniqueids", "website",
                    "lockdata", "dateadded", "actor_orders"):
            self.assertEqual(after.get(key), before.get(key), key)
        self.assertTrue(list((self.root / "appdata" / "nfo_backups").glob("*.bak")))

        bytes_after_first = self.path.read_bytes()
        second = nfo.write_manual_nfo(self.path, nfo.manual_fields_from_nfo(after),
                                      lockdata=True, backup=True)
        self.assertFalse(second["changed"], "连续保存两次不应产生无意义变化")
        self.assertEqual(self.path.read_bytes(), bytes_after_first)

    def test_manual_save_without_genres_key_keeps_existing_genres(self):
        parsed = nfo.parse_nfo(self.path)
        fields = nfo.manual_fields_from_nfo(parsed)
        fields.pop("genres")
        fields["title"] = "新标题"
        nfo.write_manual_nfo(self.path, fields, lockdata=True, backup=False)
        after = nfo.parse_nfo(self.path)
        self.assertEqual(after["title"], "新标题")
        self.assertEqual(after["genres"], ["已有类别"], "旧调用未提供 genres 键时保留原类别")

    def test_gui_editor_shows_and_edits_genres_without_losing_fields(self):
        tk_root = tk.Tk()
        tk_root.withdraw()
        self.addCleanup(tk_root.destroy)
        parsed = nfo.parse_nfo(self.path)
        fields = nfo.manual_fields_from_nfo(parsed)
        dialog = nfo_gui_dialog(tk_root, self.path, fields)
        try:
            self.assertIn("genres", dialog._vars, "GUI 编辑器应显示类别字段")
            self.assertEqual(dialog._vars["genres"].get(), "已有类别")
            self.assertEqual(dialog._vars["publisher"].get(), "Private")
            dialog._vars["genres"].set("GUI类别一,GUI类别二")
            with mock.patch("scrapercraft.gui.messagebox.showinfo") as info:
                dialog.save()
                info.assert_called_once()
        finally:
            try:
                dialog.destroy()
            except tk.TclError:
                pass
        after = nfo.parse_nfo(self.path)
        self.assertEqual(after["genres"], ["GUI类别一", "GUI类别二"])
        self.assertEqual(after["outline"], "已有独立短简介")
        self.assertEqual(after["uniqueids"], parsed["uniqueids"])
        self.assertEqual(after["website"], parsed["website"])
        root = ET.fromstring(self.path.read_text(encoding="utf-8"))
        self.assertIsNotNone(root.find("streamdetails"))

    def test_theporndb_sample_regeneration_rules(self):
        # 模拟真实 ThePornDB 欧美样本经新映射后的元数据（tags 为空、site.network=Private、directors=Private）
        meta = Metadata(
            provider="theporndb_ext", id="a3c1f862-6528-4caa-9d30-977197e74146",
            title="Marica Chanelle Wants Her Four-Hand Massages To Always End In A DP Threesome",
            original_title="Marica Chanelle Wants Her Four-Hand Massages To Always End In A DP Threesome",
            title_cn="Marica Chanelle 希望她的双手按摩总是以 DP 三人行收场",
            overview_cn="像Marica Chanelle这样丰满的发型师生活令人疲惫。",
            number="AnalIntroductions.26.10.26", year="2026", premiered="2026-10-26",
            plot="The life of a hairdresser as plump as Marica Chanelle is exhausting.",
            runtime=38, countries=["US"], studio="Anal Introductions", publisher="Private",
            directors=["Private"], actors=["Marica Chanelle"], genres=[], tags=[],
            detail_url="https://theporndb.net/scenes/analintroductions-marica-chanelle",
            external_ids=[{"provider": "theporndb_ext",
                           "id": "a3c1f862-6528-4caa-9d30-977197e74146"}],
        )
        root = nfo.build_nfo(meta, lockdata=True, dateadded="2026-12-25 23:03:31")
        self.assertEqual(root.findtext("title"), "AnalIntroductions.26.10.26 " + meta.title_cn)
        self.assertEqual(root.findtext("sorttitle"), "AnalIntroductions.26.10.26")
        self.assertEqual(root.findtext("originaltitle"),
                         "Marica Chanelle Wants Her Four-Hand Massages To Always End In A DP Threesome")
        self.assertEqual(root.findtext("plot"), meta.overview_cn)
        self.assertIsNone(root.find("outline"), "无独立 outline 时不保留英文剧情副本")
        self.assertEqual(root.findtext("publisher"), "Private")
        self.assertEqual([e.text for e in root.findall("director")], ["Private"])
        self.assertIsNone(root.find("genre"), "数据源无类别时保持缺失")
        self.assertIsNone(root.find("tag"), "数据源无标签时保持缺失")
        self.assertIsNone(root.find("set"), "无可信系列时保持缺失")
        self.assertEqual(root.findtext("num"), "AnalIntroductions.26.10.26")
        self.assertEqual(root.findtext("studio"), "Anal Introductions")


def nfo_gui_dialog(parent, nfo_path, fields):
    from scrapercraft.gui import ManualNfoDialog
    return ManualNfoDialog(parent, video_path="E:/lib/movie.mp4", nfo_path=nfo_path,
                           fields=fields, lock_nfo=True)


if __name__ == "__main__":
    unittest.main()
