# -*- coding: utf-8 -*-
"""v0.8.0 U4：候选去重分组与字段级合并（离线）。"""

from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft.entities import UserOverride  # noqa: E402
from scrapercraft.models import ImageCandidate, Metadata, SearchResult  # noqa: E402
from scrapercraft.providers import merger  # noqa: E402
from scrapercraft.providers.merger import (  # noqa: E402
    MergedEntry,
    group_candidates,
    merge_metadata,
    merged_to_work,
    normalize_candidate,
)


def make_meta(provider, sid, **kw):
    base = dict(provider=provider, id=sid, title="流浪地球", year="2019")
    base.update(kw)
    return Metadata(**base)


def entry(provider, sid, priority=0, **kw):
    return MergedEntry(provider=provider, metadata=make_meta(provider, sid, **kw), priority=priority)


class GroupCandidatesTests(unittest.TestCase):
    def test_same_provider_same_id_grouped(self):
        items = [
            SearchResult(provider="a", id="1", title="流浪地球"),
            SearchResult(provider="a", id="1", title="流浪地球（重复返回）"),
            SearchResult(provider="a", id="2", title="别的片"),
        ]
        groups = group_candidates(items)
        self.assertEqual(len(groups), 2)
        self.assertEqual(len(groups[0].candidates), 2)

    def test_cross_provider_same_title_and_year_grouped(self):
        items = [
            SearchResult(provider="douban", id="1", title="流浪地球", year="2019", score=3),
            SearchResult(provider="tmdb", id="99", title="流浪地球", year="2019", score=8),
        ]
        groups = group_candidates(items)
        self.assertEqual(len(groups), 1)
        g = groups[0]
        self.assertEqual(g.providers, ["douban", "tmdb"])
        self.assertEqual(g.conflict_flags, [])
        self.assertFalse(g.weak)
        self.assertEqual(g.best_score, 8.0)

    def test_cross_provider_different_year_not_grouped(self):
        items = [
            SearchResult(provider="douban", id="1", title="同名电影", year="2019"),
            SearchResult(provider="tmdb", id="99", title="同名电影", year="2022"),
        ]
        groups = group_candidates(items)
        self.assertEqual(len(groups), 2)

    def test_same_number_groups_even_titles_differ(self):
        items = [
            SearchResult(provider="a", id="1", title="ABC-123 某片"),
            SearchResult(provider="b", id="2", title="完全不同的译名", extra={"number": "ABC-123"}),
        ]
        groups = group_candidates(items)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].number, "ABC-123")
        self.assertEqual(groups[0].conflict_flags, [])

    def test_number_conflict_flagged_within_title_match(self):
        items = [
            SearchResult(provider="a", id="1", title="同名片", year="2020",
                         extra={"number": "ABC-111"}),
            SearchResult(provider="b", id="2", title="同名片", year="2020",
                         extra={"number": "ABC-222"}),
        ]
        groups = group_candidates(items)
        self.assertEqual(len(groups), 1)
        self.assertIn("number_conflict", groups[0].conflict_flags)
        self.assertEqual(groups[0].conflict_flags.count("number_conflict"), 1)

    def test_year_conflict_flagged(self):
        items = [
            SearchResult(provider="a", id="1", title="片名", year="2020", extra={"number": "X-1"}),
            SearchResult(provider="b", id="2", title="另一个标题", year="2021", extra={"number": "X-1"}),
        ]
        groups = group_candidates(items)
        self.assertEqual(len(groups), 1)
        self.assertIn("year_conflict", groups[0].conflict_flags)

    def test_contains_same_year_not_grouped(self):
        # v1.1 Q8：已删除“标题互相包含 + 同年”的弱分组规则。《流浪地球》与
        # 《流浪地球2》是不同作品，不得仅因标题包含关系进入同一合并组。
        items = [
            SearchResult(provider="a", id="1", title="流浪地球", year="2019"),
            SearchResult(provider="b", id="2", title="流浪地球2", year="2019"),
        ]
        groups = group_candidates(items)
        self.assertEqual(len(groups), 2)
        self.assertFalse(any(g.weak for g in groups))

    def test_contains_different_year_not_grouped(self):
        items = [
            SearchResult(provider="a", id="1", title="流浪地球", year="2019"),
            SearchResult(provider="b", id="2", title="流浪地球2", year="2023"),
        ]
        self.assertEqual(len(group_candidates(items)), 2)

    def test_same_provider_different_ids_not_merged_by_title(self):
        items = [
            SearchResult(provider="a", id="1", title="同名", year="2020"),
            SearchResult(provider="a", id="2", title="同名", year="2020"),
        ]
        groups = group_candidates(items)
        self.assertEqual(len(groups), 2)

    def test_normalize_candidate(self):
        n = normalize_candidate(SearchResult(provider="a", id="1", title="ABC-123 某片 2024"))
        self.assertEqual(n["number"], "ABC-123")
        self.assertEqual(n["year"], "2024")
        self.assertEqual(n["norm_title"], "abc123某片2024")

    def test_empty_candidates(self):
        self.assertEqual(group_candidates([]), [])


class MergeMetadataTests(unittest.TestCase):
    def test_scalar_fields_take_highest_priority_and_fill_missing(self):
        e1 = entry("douban", "1", 0, title="流浪地球", original_title="", studio="", plot="")
        e2 = entry("tmdb", "99", 1, title="The Wandering Earth", original_title="The Wandering Earth",
                   studio="中影", plot="太阳即将毁灭", year="2019", premiered="2019-02-05")
        merged = merge_metadata([e1, e2])
        m = merged.metadata
        self.assertEqual(m.title, "流浪地球")
        self.assertEqual(m.original_title, "The Wandering Earth")
        self.assertEqual(m.studio, "中影")
        self.assertEqual(m.plot, "太阳即将毁灭")
        self.assertEqual(m.premiered, "2019-02-05")
        # 每个字段有来源记录，且被选中的来源标 selected=True
        title_sources = [s for s in merged.sources if s["field"] == "title"]
        self.assertEqual([s["provider"] for s in title_sources], ["douban", "tmdb"])
        self.assertTrue(title_sources[0]["selected"])
        self.assertFalse(title_sources[1]["selected"])
        studio_sources = [s for s in merged.sources if s["field"] == "studio"]
        self.assertEqual(studio_sources[0]["provider"], "tmdb")

    def test_priority_order_overrides_result(self):
        e1 = entry("tmdb", "99", 0, title="The Wandering Earth", year="2019")
        e2 = entry("douban", "1", 1, title="流浪地球", year="2019")
        m1 = merge_metadata([e1, e2])
        self.assertEqual(m1.metadata.title, "The Wandering Earth")
        m2 = merge_metadata([e1, e2], priorities=["douban", "tmdb"])
        self.assertEqual(m2.metadata.title, "流浪地球")
        self.assertEqual(m2.metadata.provider, "douban")

    def test_numeric_fields_do_not_average(self):
        e1 = entry("a", "1", 0, runtime=0, rating=None)
        e2 = entry("b", "2", 1, runtime=125, rating=7.9)
        e3 = entry("c", "3", 2, runtime=100, rating=9.0)
        m = merge_metadata([e1, e2, e3]).metadata
        self.assertEqual(m.runtime, 125)
        self.assertEqual(m.rating, 7.9, "评分取高优先级值，不平均")

    def test_actors_dedupe_keep_order(self):
        e1 = entry("douban", "1", 0, actors=["吴京", "屈楚萧"])
        e2 = entry("tmdb", "99", 1, actors=["屈楚萧", "吴京", "李光洁", " 吴京 "])
        m = merge_metadata([e1, e2]).metadata
        self.assertEqual(m.actors, ["吴京", "屈楚萧", "李光洁"])

    def test_unordered_lists_union_order(self):
        e1 = entry("a", "1", 0, genres=["科幻", "灾难"], countries=["中国大陆"], tags=["太空"])
        e2 = entry("b", "2", 1, genres=["科幻", "冒险"], countries=["中国"], languages=["中文"],
                   tags=["太空", "末日"])
        m = merge_metadata([e1, e2]).metadata
        self.assertEqual(m.genres, ["科幻", "灾难", "冒险"])
        self.assertEqual(m.countries, ["中国大陆", "中国"])
        self.assertEqual(m.languages, ["中文"])
        self.assertEqual(m.tags, ["太空", "末日"])

    def test_external_ids_union_prefix(self):
        e1 = entry("douban", "1", 0, detail_url="https://movie.douban.com/1",
                   external_ids=[{"provider": "imdb", "id": "tt1"}])
        e2 = entry("tmdb", "99", 1, detail_url="https://tmdb/99", external_ids=[
            {"provider": "douban", "id": "1"}, {"provider": "imdb", "id": "tt1"},
            {"provider": "tvdb", "id": "555"},
        ])
        m = merge_metadata([e1, e2]).metadata
        self.assertEqual([(x["provider"], x["id"]) for x in m.external_ids], [
            ("douban", "1"), ("imdb", "tt1"), ("tmdb", "99"), ("tvdb", "555"),
        ])

    def test_images_merge_with_sources(self):
        e1 = entry("a", "1", 0, poster_urls=["https://a/p.jpg", "https://a/p2.jpg"],
                   fanart_candidates=[ImageCandidate("https://a/f.jpg", 1920, 1080, "f1")])
        e2 = entry("b", "2", 1, poster_urls=["https://a/p.jpg", "https://b/p.jpg"],
                   fanart_candidates=[ImageCandidate("https://a/f.jpg"), ImageCandidate("https://b/f.jpg")])
        merged = merge_metadata([e1, e2])
        m = merged.metadata
        self.assertEqual(m.poster_urls, ["https://a/p.jpg", "https://a/p2.jpg", "https://b/p.jpg"])
        self.assertEqual([c.url for c in m.fanart_candidates], ["https://a/f.jpg", "https://b/f.jpg"])
        fs = [s for s in merged.sources if s["field"] == "fanart_candidates"]
        self.assertEqual(len(fs), 2)

    def test_extra_whitelist_only(self):
        e1 = entry("a", "1", 0, extra={"set": {"name": "系列"}, "season": 1, "junk": "x"})
        e2 = entry("b", "2", 1, extra={"set": {"name": "另一系列"}, "episode": 3, "junk": "y"})
        m = merge_metadata([e1, e2]).metadata
        self.assertEqual(m.extra, {"set": {"name": "系列"}, "season": 1, "episode": 3})

    def test_number_conflict_requires_manual(self):
        e1 = entry("a", "1", 0, number="ABC-111", title="同名")
        e2 = entry("b", "2", 1, number="ABC-222", title="同名")
        merged = merge_metadata([e1, e2])
        self.assertEqual(merged.metadata.number, "ABC-111", "取高优先级并在冲突中列出全部")
        self.assertEqual(set(merged.conflicts["number"]), {"ABC-111", "ABC-222"})
        self.assertTrue(merged.requires_manual)
        self.assertIn("number", merged.conflict_summary())

    def test_number_conflict_resolved_by_locked_override(self):
        e1 = entry("a", "1", 0, number="ABC-111")
        e2 = entry("b", "2", 1, number="ABC-222")
        merged = merge_metadata([e1, e2], overrides={"number": UserOverride("number", "ABC-222", True)})
        self.assertEqual(merged.metadata.number, "ABC-222")
        self.assertFalse(merged.requires_manual, "用户锁定番号视为人工裁决")
        self.assertIn("number", merged.overrides_applied)
        self.assertTrue(any(s.get("override") for s in merged.sources if s["field"] == "number"))

    def test_locked_override_never_overwritten_by_auto(self):
        e1 = entry("a", "1", 0, title="自动标题A", actors=["演员A"])
        e2 = entry("b", "2", 1, title="自动标题B", actors=["演员B"])
        overrides = {
            "title": {"value": "手动标题", "locked": True},
            "actors": {"value": ["手动演员"], "locked": True},
        }
        merged = merge_metadata([e1, e2], overrides=overrides)
        self.assertEqual(merged.metadata.title, "手动标题")
        self.assertEqual(merged.metadata.actors, ["手动演员"])
        self.assertEqual(set(merged.overrides_applied), {"title", "actors"})
        # 未锁定字段仍按自动结果
        unlocked = merge_metadata([e1, e2], overrides={"title": {"value": "x", "locked": False}})
        self.assertEqual(unlocked.metadata.title, "自动标题A")

    def test_single_source_equivalent_to_metadata(self):
        src = make_meta("a", "1", title="单源", original_title="Orig", genres=["剧情"],
                        actors=["甲", "乙"], external_ids=[{"provider": "imdb", "id": "tt9"}],
                        number="S-1", studio="S", poster_urls=["https://p"], rating=8.1)
        merged = merge_metadata([MergedEntry("a", src, 0)])
        self.assertEqual(merged.metadata.title, "单源")
        self.assertEqual(merged.metadata.genres, ["剧情"])
        self.assertEqual(merged.metadata.actors, ["甲", "乙"])
        self.assertEqual(merged.metadata.number, "S-1")
        self.assertEqual(merged.metadata.rating, 8.1)
        self.assertFalse(merged.requires_manual)
        self.assertEqual(merged.conflicts, {})

    def test_input_metadata_not_mutated(self):
        e1 = entry("a", "1", 0, title="原始", actors=["甲"])
        before = copy.deepcopy(e1.metadata)
        merged = merge_metadata([e1, entry("b", "2", 1, title="另", actors=["乙"])])
        merged.metadata.actors.append("丙")
        self.assertEqual(e1.metadata, before)
        self.assertIsNot(e1.metadata, merged.metadata)

    def test_merged_to_work_keeps_sources_and_overrides(self):
        e1 = entry("a", "1", 0, title="片", number="N-1", extra={"set": {"name": "S"}})
        e2 = entry("b", "2", 1, title="片2", studio="厂")
        merged = merge_metadata([e1, e2], overrides={"title": {"value": "锁定标题", "locked": True}})
        work = merged_to_work(merged, overrides={"title": {"value": "锁定标题", "locked": True}})
        self.assertEqual(work.title, "锁定标题")
        self.assertIn("title", work.overrides)
        self.assertTrue(work.overrides["title"].locked)
        self.assertIn("studio", work.field_sources)
        self.assertIn("a", work.external_ids)
        self.assertEqual(work.external_ids["a"].external_id, "1")

    def test_empty_entries_raises(self):
        with self.assertRaises(ValueError):
            merge_metadata([])


if __name__ == "__main__":
    unittest.main(verbosity=2)
