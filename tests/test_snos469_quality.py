# -*- coding: utf-8 -*-
"""v1.1 数据质量整改：SNOS-469 真实三源样本 + 字段仲裁正反向测试。

样本值来自 dist/data/cache 中 fanza / javbus / javlibrary 合并前的 Metadata。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft.cache import metadata_from_dict, metadata_to_dict  # noqa: E402
from scrapercraft.models import ImageCandidate, Metadata, SearchResult  # noqa: E402
from scrapercraft.nfo import build_nfo  # noqa: E402
from scrapercraft.providers.merger import (  # noqa: E402
    MergedEntry,
    group_candidates,
    merge_metadata,
    merged_to_work,
    normalize_candidate,
    strip_number_prefix,
)

FANZA_GENRES = ["単体作品", "拘束", "超乳", "人妻・主婦", "SM", "独占配信", "4K", "ハイビジョン"]
JAVBUS_GENRES = ["SM", "已婚婦女", "拘束", "高畫質", "超乳", "單體作品", "4K", "DMM獨家"]
JAVLIB_GENRES = ["SM", "拘束", "单体作品", "已婚妇女", "超乳"]
FANZA_TITLE = "朝、何食わぬ顔で旦那を見送ったあと、ご近所愛人宅でマゾ調教される平日の昼下がり みなみ羽琉"
PLOT = "みなみ羽琉。既婚。爆乳。ドM。" + "剧情正文" * 80


def snos_entries():
    fanza = Metadata(
        provider="fanza", id="snos00469", title=FANZA_TITLE, number="SNOS-469",
        year="2026", premiered="2026-11-20", runtime=149, rating=None,
        studio="エスワン ナンバーワンスタイル", publisher="S1 NO.1 STYLE",
        actors=["みなみ羽琉（みなと羽琉）"], directors=[],
        genres=list(FANZA_GENRES), tags=list(FANZA_GENRES),
        plot=PLOT, countries=["JP"], languages=["ja"],
        external_ids={"fanza": "snos00469", "dmm": "snos00469"},
    )
    javbus = Metadata(
        provider="javbus", id="SNOS-469", title="SNOS-469 " + FANZA_TITLE,
        number="SNOS-469", year="2026", premiered="2026-11-20", runtime=148,
        studio="エスワン ナンバーワンスタイル", publisher="S1 NO.1 STYLE",
        actors=["みなと羽琉"], directors=["赤井彗星"],
        genres=list(JAVBUS_GENRES), tags=list(JAVBUS_GENRES),
        external_ids={"javbus": "SNOS-469"},
    )
    javlib = Metadata(
        provider="javlibrary", id="javme3yxtu",
        title="SNOS-469 朝、何食わぬ顔で旦那を見送ったあと、ご近所愛人宅でマゾ調教される平日の昼下がり",
        number="SNOS-469", year="2026", premiered="2026-11-24", runtime=150, rating=6.0,
        studio="S1 NO.1 STYLE", publisher="S1 NO.1 STYLE",
        actors=["みなと羽琉"], directors=["赤井彗星"],
        genres=list(JAVLIB_GENRES), tags=list(JAVLIB_GENRES),
        external_ids={"javlibrary": "javme3yxtu"},
    )
    return [MergedEntry("fanza", fanza, 0), MergedEntry("javbus", javbus, 1),
            MergedEntry("javlibrary", javlib, 2)]


class Snos469QualityTests(unittest.TestCase):
    def setUp(self):
        self.merged = merge_metadata(
            snos_entries(), priorities=["fanza", "javbus", "javlibrary"])

    def test_genres_cleaned_eight_and_quality_label_merged(self):
        self.assertEqual(self.merged.metadata.genres, [
            "単体作品", "拘束", "超乳", "人妻・主婦", "SM", "独占配信",
            "4K", "高画质"])
        root = build_nfo(self.merged.metadata)
        self.assertEqual(len(root.findall("genre")), 8)
        for label in ("4K", "高画质"):
            self.assertIn(label, self.merged.metadata.genres)
        for raw_label in ("ハイビジョン", "高畫質"):
            self.assertNotIn(raw_label, self.merged.metadata.genres)

    def test_tags_fallback_from_final_genres(self):
        # 旧断言要求 Tag 为空；本次规则改为：无独立 Tag 时由最终 Genre 生成，
        # 且即使与 Genre 完全相同也必须分别写入 NFO。
        self.assertEqual(self.merged.metadata.tags, self.merged.metadata.genres)
        root = build_nfo(self.merged.metadata)
        self.assertEqual([e.text for e in root.findall("tag")], self.merged.metadata.genres)
        self.assertEqual(self.merged.merge_report["cleaned"]["tags"]["source"], "genre_fallback")

    def test_raw_provider_values_preserved_in_sources(self):
        raw_genres = [s for s in self.merged.sources if s["field"] == "genres"]
        self.assertEqual(len(raw_genres), 3)
        javbus_raw = next(s["value"] for s in raw_genres if s["provider"] == "javbus")
        self.assertIn("已婚婦女", javbus_raw)
        self.assertIn("DMM獨家", javbus_raw)
        report = self.merged.merge_report
        self.assertEqual(report["cleaned"]["genres"]["raw"][0], "単体作品")

    def test_actor_display_uses_bare_name_and_raw_conflict_recorded(self):
        # 旧断言在此规则变更中必须改写：括号内别名已由 JavBus 独立署名精确背书，
        # 因此最终展示名改为独立署名；各源原始署名仍完整保留在 sources/conflicts。
        self.assertEqual(self.merged.metadata.actors, ["みなと羽琉"])
        root = build_nfo(self.merged.metadata)
        self.assertEqual([a.findtext("name") for a in root.findall("actor")],
                         ["みなと羽琉"])
        self.assertIn("actors", self.merged.conflicts)
        self.assertIn("javbus", str(self.merged.conflicts["actors"]))
        raw = [s["value"] for s in self.merged.sources if s["field"] == "actors"]
        self.assertEqual(raw, [["みなみ羽琉（みなと羽琉）"], ["みなと羽琉"], ["みなと羽琉"]])

    def test_plot_full_and_no_auto_outline(self):
        self.assertEqual(self.merged.metadata.plot, PLOT)
        root = build_nfo(self.merged.metadata)
        self.assertIsNone(root.findtext("outline"))
        explicit = Metadata(provider="p", id="1", title="T", plot=PLOT,
                            extra={"outline": "独立摘要"})
        self.assertEqual(build_nfo(explicit).findtext("outline"), "独立摘要")

    def test_studio_publisher_independent_and_conflict_tracked(self):
        self.assertEqual(self.merged.metadata.studio, "エスワン ナンバーワンスタイル")
        self.assertEqual(self.merged.metadata.publisher, "S1 NO.1 STYLE")
        self.assertIn("studio", self.merged.conflicts)
        self.assertNotIn("publisher", self.merged.conflicts)

    def test_date_runtime_rating_rules(self):
        m = self.merged.metadata
        self.assertEqual(m.premiered, "2026-11-20")
        self.assertEqual(m.year, "2026")
        self.assertEqual(m.runtime, 149)
        self.assertEqual(m.rating, 6.0)
        self.assertEqual(self.merged.conflicts["premiered"],
                         ["2026-11-20", "2026-11-24"])
        self.assertNotIn("runtime", self.merged.conflicts,
                         "148/149/150 差值在 3 分钟容差内，不记冲突但仍保留来源")

    def test_dmm_uniqueid_from_dict_external_ids(self):
        ids = [(x["provider"], x["id"]) for x in self.merged.metadata.external_ids]
        self.assertIn(("dmm", "snos00469"), ids)
        root = build_nfo(self.merged.metadata)
        uids = {u.get("type"): u.text for u in root.findall("uniqueid")}
        self.assertEqual(uids["dmm"], "snos00469")
        self.assertEqual(uids["fanza"], "snos00469")
        defaults = [u.get("type") for u in root.findall("uniqueid") if u.get("default") == "true"]
        self.assertEqual(defaults, ["fanza"])

    def test_merge_report_has_selected_value_source_and_reason(self):
        report = self.merged.merge_report
        self.assertTrue(report["fields"]["premiered"]["selected_provider"])
        self.assertTrue(report["fields"]["premiered"]["reason"])
        self.assertEqual(len(report["fields"]["premiered"]["sources"]), 3)


class ArbitrationRulesTests(unittest.TestCase):
    def test_rating_zero_does_not_block_valid_value(self):
        a = Metadata(provider="p1", id="1", title="T", rating=0.0)
        b = Metadata(provider="p2", id="2", title="T", rating=7.8)
        merged = merge_metadata([MergedEntry("p1", a, 0), MergedEntry("p2", b, 1)])
        self.assertEqual(merged.metadata.rating, 7.8)
        self.assertEqual(build_nfo(merged.metadata).findtext("rating"), "7.8")
        allzero = merge_metadata([MergedEntry("p1", a, 0)])
        self.assertIsNone(allzero.metadata.rating)

    def test_year_follows_premiered(self):
        a = Metadata(provider="p1", id="1", title="T", year="2023", premiered="")
        b = Metadata(provider="p2", id="2", title="T", year="2024", premiered="2024-05-01")
        merged = merge_metadata([MergedEntry("p1", a, 0), MergedEntry("p2", b, 1)])
        self.assertEqual(merged.metadata.year, "2024")
        self.assertIn("year", merged.conflicts)

    def test_title_number_prefix_only_for_matching(self):
        self.assertEqual(strip_number_prefix("SNOS-469 朝、何食わぬ顔", "SNOS-469"),
                         "朝、何食わぬ顔")
        self.assertEqual(strip_number_prefix("SNOS-469X 朝、", "SNOS-469"), "SNOS-469X 朝、")
        a = SearchResult(provider="a", id="1", title="SNOS-469 朝、何食わぬ顔", year="2026",
                         extra={"number": "SNOS-469"})
        norm = normalize_candidate(a)
        self.assertEqual(norm["norm_title"], "snos469朝何食顔", "原始标题保留")
        self.assertEqual(norm["match_title"], "朝何食顔", "仅匹配键剥离番号前缀")

    def test_contains_title_not_grouped_but_exact_same_year_grouped(self):
        a = SearchResult(provider="a", id="1", title="流浪地球", year="2019")
        b = SearchResult(provider="b", id="2", title="流浪地球2", year="2019")
        self.assertEqual(len(group_candidates([a, b])), 2)
        c = SearchResult(provider="c", id="3", title="流浪地球", year="2019")
        self.assertEqual(len(group_candidates([a, c])), 1)

    def test_external_ids_dict_and_list_are_equivalent(self):
        base = dict(provider="p", id="1", title="T")
        d = merge_metadata([MergedEntry("p", Metadata(**base, external_ids={"dmm": "cid"}), 0)])
        l = merge_metadata([MergedEntry("p", Metadata(
            **base, external_ids=[{"provider": "dmm", "id": "cid"}]), 0)])
        self.assertEqual(d.metadata.external_ids, l.metadata.external_ids)

    def test_locked_override_applied_after_cleaning(self):
        meta = Metadata(provider="p", id="1", title="T", genres=["科幻"])
        merged = merge_metadata(
            [MergedEntry("p", meta, 0)],
            overrides={"genres": {"value": ["用户锁定值"], "locked": True}})
        self.assertEqual(merged.metadata.genres, ["用户锁定值"])
        self.assertEqual(merged.merge_report["cleaned"]["genres"]["normalized"], ["用户锁定值"])

    def test_cache_roundtrip_preserves_dict_external_ids(self):
        meta = Metadata(provider="fanza", id="snos00469", title="T",
                        external_ids={"fanza": "snos00469", "dmm": "snos00469"})
        dumped = metadata_to_dict(meta)
        self.assertEqual([(x["provider"], x["id"]) for x in dumped["external_ids"]],
                         [("fanza", "snos00469"), ("dmm", "snos00469")])
        restored = metadata_from_dict(dumped)
        self.assertEqual([(x["provider"], x["id"]) for x in restored.external_ids],
                         [("fanza", "snos00469"), ("dmm", "snos00469")])

    def test_single_source_image_and_number_unchanged(self):
        meta = Metadata(provider="fanza", id="snos00469", title=FANZA_TITLE,
                        number="SNOS-469", poster_urls=["https://img.test/ps.jpg"],
                        fanart_candidates=[ImageCandidate("https://img.test/pl.jpg", 1280, 720)])
        merged = merge_metadata([MergedEntry("fanza", meta, 0)])
        self.assertEqual(merged.metadata.title, FANZA_TITLE)
        self.assertEqual(merged.metadata.poster_urls, ["https://img.test/ps.jpg"])


class ActorDisplayNameTests(unittest.TestCase):
    """演员展示名窄规则：只在有他源独立署名精确背书时替换括号内别名。"""

    def test_snos469_outputs_bare_name_only(self):
        merged = merge_metadata(snos_entries(), priorities=["fanza", "javbus", "javlibrary"])
        self.assertEqual(merged.metadata.actors, ["みなと羽琉"])
        root = build_nfo(merged.metadata)
        actors = root.findall("actor")
        self.assertEqual(len(actors), 1)
        self.assertEqual([(a.findtext("name"), a.findtext("type"), a.findtext("order"))
                          for a in actors], [("みなと羽琉", "Actor", "0")])
        self.assertEqual(merged.merge_report["actor_display"]["resolved"][0]["to"], "みなと羽琉")

    def test_only_fanza_keeps_original_bracketed_signature(self):
        fanza = Metadata(
            provider="fanza", id="snos00469", title="T", number="SNOS-469",
            actors=["みなみ羽琉（みなと羽琉）"],
        )
        merged = merge_metadata([MergedEntry("fanza", fanza, 0)])
        self.assertEqual(merged.metadata.actors, ["みなみ羽琉（みなと羽琉）"])
        self.assertEqual([a.findtext("name") for a in build_nfo(merged.metadata).findall("actor")],
                         ["みなみ羽琉（みなと羽琉）"])
        self.assertFalse(merged.merge_report["actor_display"]["applied"])

    def test_no_bare_alias_from_other_source_means_no_replacement(self):
        fanza = Metadata(provider="fanza", id="1", title="T", actors=["主角（别名）"])
        for other in ("旁支演员", "别名（另一形式）", "主角（别名）"):
            merged = merge_metadata([
                MergedEntry("fanza", fanza, 0),
                MergedEntry("javbus", Metadata(provider="javbus", id="2", title="T",
                                               actors=[other]), 1),
            ])
            self.assertEqual(merged.metadata.actors, ["主角（别名）"],
                             "无独立署名证据时不得替换：%s" % other)
            self.assertFalse(merged.merge_report["actor_display"]["applied"])

    def test_multi_actor_alias_not_cross_applied(self):
        fanza = Metadata(provider="fanza", id="1", title="T",
                         actors=["主演（别名）", "其他演员（乙）"])
        # 只有第二位演员的括号别名得到独立署名证据，不能串到第一位演员
        merged = merge_metadata([
            MergedEntry("fanza", fanza, 0),
            MergedEntry("javbus", Metadata(provider="javbus", id="2", title="T",
                                           actors=["乙"]), 1),
        ])
        self.assertEqual(merged.metadata.actors, ["主演（别名）", "乙"])
        self.assertEqual([r["to"] for r in merged.merge_report["actor_display"]["resolved"]], ["乙"])

        # 别名已作为独立演员存在时替换会造成重复/歧义，保持原样
        fanza2 = Metadata(provider="fanza", id="1", title="T", actors=["主演（别名）", "别名"])
        merged2 = merge_metadata([
            MergedEntry("fanza", fanza2, 0),
            MergedEntry("javbus", Metadata(provider="javbus", id="2", title="T",
                                           actors=["别名"]), 1),
        ])
        self.assertEqual(merged2.metadata.actors, ["主演（别名）", "别名"])
        self.assertFalse(merged2.merge_report["actor_display"]["applied"])

    def test_field_sources_keep_raw_signatures(self):
        entries = snos_entries()
        merged = merge_metadata(entries, priorities=["fanza", "javbus", "javlibrary"])
        work = merged_to_work(merged)
        raw = [fs.value for fs in work.field_sources["actors"]]
        self.assertEqual(raw, [["みなみ羽琉（みなと羽琉）"], ["みなと羽琉"], ["みなと羽琉"]])
        # 原始 Provider 对象也未被就地改写
        self.assertEqual(entries[0].metadata.actors, ["みなみ羽琉（みなと羽琉）"])
        self.assertEqual(merged.merge_report["fields"]["actors"]["selected"], ["みなと羽琉"])
        self.assertEqual(merged.merge_report["fields"]["actors"]["sources"][0]["value"],
                         ["みなみ羽琉（みなと羽琉）"])

    def test_nested_or_multiple_brackets_are_never_rewritten(self):
        fanza = Metadata(provider="fanza", id="1", title="T", actors=["主演（别名）（其他）"])
        merged = merge_metadata([
            MergedEntry("fanza", fanza, 0),
            MergedEntry("javbus", Metadata(provider="javbus", id="2", title="T",
                                           actors=["别名"]), 1),
        ])
        self.assertEqual(merged.metadata.actors, ["主演（别名）（其他）"])


if __name__ == "__main__":
    unittest.main()
