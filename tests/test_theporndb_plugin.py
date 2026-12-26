# -*- coding: utf-8 -*-
"""ThePornDB 外置插件修复测试（离线，不访问真实 API）。"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "dist" / "providers" / "theporndb.py"


def load_plugin():
    if not PLUGIN.is_file():
        raise unittest.SkipTest("ThePornDB 外置插件不存在")
    spec = importlib.util.spec_from_file_location("theporndb_test_module", PLUGIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ThePornDBPluginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load_plugin()

    def _provider(self):
        return self.m.ThePornDBExtProvider(options={"api_token": "test-token"})

    def test_derive_query_truncates_at_word_boundary(self):
        from scrapercraft.naming import derive_query
        name = ("BrazzersExxtra.25.08.26.Melissa.Stratton.Perfect.Housewifes."
                "Grimy.Threeway.XXX.1080p.HEVC.x265.PRT")
        query, code, year = derive_query(name)
        self.assertLessEqual(len(query), 80)
        self.assertEqual(code, "")
        self.assertTrue(all(len(t) > 1 for t in query.split()),
                        "截断不应把 PRT 切成单字母 P")
        self.assertNotIn("PRT", query)

    def test_search_variants_cleans_noise_and_shortens(self):
        variants = self.m._search_variants(
            "BrazzersExxtra 25 08 26 Melissa Stratton Perfect Housewifes Grimy Threeway XXX P"
        )
        self.assertEqual(
            variants[0],
            "BrazzersExxtra 25 08 26 Melissa Stratton Perfect Housewifes Grimy Threeway",
        )
        self.assertIn("BrazzersExxtra 25 08 26 Melissa Stratton", variants)
        self.assertTrue(all("XXX" not in v and " P " not in (" %s " % v) for v in variants))

    def test_derive_number_scene_and_jav(self):
        site = {"name": "Brazzers Exxtra", "short_name": "brazzersexxtra"}
        raw = {"external_id": "11321331", "title": "Perfect Housewife's Grimy Threeway"}
        self.assertEqual(
            self.m._derive_number(raw, "scenes", site, "2025-08-26"),
            "BrazzersExxtra.25.08.26",
        )
        # sku 优先
        self.assertEqual(
            self.m._derive_number({**raw, "sku": "CUSTOM-001"}, "scenes", site, "2025-08-26"),
            "CUSTOM-001",
        )
        # JAV 用 external_id 并大写
        self.assertEqual(
            self.m._derive_number({"external_id": "snos-469"}, "jav", {"name": "S1"}, "2026-11-20"),
            "SNOS-469",
        )
        # JAV 无 external_id 时从标题前缀提取
        self.assertEqual(
            self.m._derive_number({"title": "ABP-123 - Momo Sakai"}, "jav", {}, "2014-04-01"),
            "ABP-123",
        )

    def test_countries_defaults_and_override(self):
        self.assertEqual(self.m._countries({}, "scenes"), ["US"])
        self.assertEqual(self.m._countries({}, "movies"), ["US"])
        self.assertEqual(self.m._countries({}, "jav"), ["JP"])
        self.assertEqual(self.m._countries({"country": "Canada"}, "scenes"), ["Canada"])
        self.assertEqual(self.m._countries({"countries": ["US", "JP"]}, "scenes"), ["US", "JP"])

    def test_female_actors_filter_and_gender_verification(self):
        performers = [
            {"name": "Melissa Stratton", "extra": {"gender": "Female"}},
            {"name": "Mick Blue", "extra": {"gender": "Female"}},  # TPDB 详情错标，需二次核对
            {"name": "Victor Ray", "extra": {"gender": "Male"}},
        ]

        def resolver(name, fallback=""):
            if name == "Mick Blue":
                return "Male"
            return fallback

        self.assertEqual(
            self.m._female_names(performers, resolver),
            ["Melissa Stratton"],
        )

    def test_name_match_score_handles_word_order_and_typo(self):
        self.assertEqual(self.m._name_match_score("Dimitri Shadow", "Shadow Dimitri"), 1.0)
        self.assertGreaterEqual(self.m._name_match_score("Terry Banks", "Terry Bangz"), 0.78)
        self.assertEqual(self.m._name_match_score("Mia", "Mila"), 0.0)

    def test_search_falls_back_to_shorter_query(self):
        provider = self._provider()
        calls = []
        target = "BrazzersExxtra 25 08 26 Melissa Stratton"

        def fake_api(path, params=None):
            q = (params or {}).get("q", "")
            calls.append(q)
            if path == "scenes" and q == target:
                return {"data": [{
                    "id": "abc", "title": "Perfect Housewife's Grimy Threeway",
                    "date": "2025-08-26", "site": {"name": "Brazzers Exxtra"},
                    "slug": "abc",
                }]}
            return {"data": []}

        provider._api = fake_api
        results = provider.search(
            "BrazzersExxtra 25 08 26 Melissa Stratton Perfect Housewifes Grimy Threeway XXX P",
            limit=5,
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].title, "Perfect Housewife's Grimy Threeway")
        self.assertGreater(len(set(calls)), 1, "首次查询为空时应尝试缩短后的回退关键词")
        self.assertEqual(calls[-1], target)

    def test_fetch_metadata_offline_fields(self):
        provider = self._provider()
        detail = {
            "id": "568bc77f", "title": "Perfect Housewife's Grimy Threeway",
            "date": "2025-08-26", "duration": 1608, "description": "desc",
            "external_id": "11321331", "sku": None,
            "site": {"name": "Brazzers Exxtra", "short_name": "brazzersexxtra"},
            "background": {"full": "https://cdn.example.test/bg.jpg"},
            "performers": [
                {"name": "Melissa Stratton", "extra": {"gender": "Female"}},
                {"name": "Mick Blue", "extra": {"gender": "Female"}},
                {"name": "Victor Ray", "extra": {"gender": "Male"}},
            ],
            "directors": [{"name": "Some Director"}],
            "tags": [{"name": "TagA"}],
        }

        def fake_api(path, params=None):
            if path == "performers":
                return {"data": [{"name": "Mick Blue", "extras": {"gender": "Male"}}]}
            return {"data": detail}

        provider._api = fake_api
        meta = provider.fetch_metadata("scenes:568bc77f")
        self.assertEqual(meta.number, "BrazzersExxtra.25.08.26")
        self.assertEqual(meta.countries, ["US"])
        self.assertEqual(meta.actors, ["Melissa Stratton"])
        self.assertEqual(meta.directors, ["Some Director"],
                         "数据源显式提供 directors 时应映射到 Metadata.directors")
        self.assertEqual(meta.poster_urls, ["https://cdn.example.test/bg.jpg"])
        # 插件字段：tags 保留，类别（genres）缺失时以 tags 兜底，避免 NFO <genre> 为空
        self.assertEqual(meta.tags, ["TagA"])
        self.assertEqual(meta.genres, ["TagA"])

    def test_fetch_metadata_genres_from_categories_or_tags(self):
        from scrapercraft import nfo
        provider = self._provider()

        def make_detail(extra=None):
            detail = {
                "id": "5e43fb3c-1e4e-4a5a-9a99-4bb1a36471c0",
                "title": "Cute Tight Pussy Audition",
                "date": "2026-12-18", "duration": 2760,
                "description": "Lula is a mover and a shaker.",
                "site": {"name": "Vixen"},
                "performers": [{"name": "Lula Stocch", "extra": {"gender": "Female"}}],
                "tags": [{"name": "Blowjob"}, {"name": "Big Tits"}],
            }
            if extra:
                detail.update(extra)
            return detail

        provider._api = lambda path, params=None: {"data": make_detail(
            {"categories": [{"name": "CategoryA"}, {"name": "CategoryB"}]})}
        meta = provider.fetch_metadata("scenes:5e43fb3c-1e4e-4a5a-9a99-4bb1a36471c0")
        self.assertEqual(meta.genres, ["CategoryA", "CategoryB"], "有 categories 时优先作为类别")
        self.assertEqual(meta.tags, ["Blowjob", "Big Tits"], "tags 原样保留")

        provider._api = lambda path, params=None: {"data": make_detail()}
        meta2 = provider.fetch_metadata("scenes:5e43fb3c-1e4e-4a5a-9a99-4bb1a36471c0")
        self.assertEqual(meta2.genres, ["Blowjob", "Big Tits"], "无 categories 时以 tags 作为类别")
        root = nfo.build_nfo(meta2)
        self.assertEqual([g.text for g in root.findall("genre")], ["Blowjob", "Big Tits"],
                         "ThePornDB 刮削的 NFO 应写入类别字段")

    def test_publisher_and_director_mapping_from_nested_network(self):
        from scrapercraft import nfo
        provider = self._provider()
        detail = {
            "id": "a3c1f862-6528-4caa-9d30-977197e74146",
            "title": "Marica Chanelle Wants Her Four-Hand Massages To Always End In A DP Threesome",
            "date": "2026-10-26", "duration": 2266,
            "description": "The life of a hairdresser is exhausting.",
            "rating": 0, "tags": [],
            "site": {"name": "Anal Introductions",
                     "network": {"id": 765, "name": "Private"}},
            "directors": [{"id": 5213, "name": "Private"}],
            "performers": [{"name": "Marica Chanelle", "extra": {"gender": "Female"}}],
            "movies": [{"id": "1c81bb92", "title": "Sexual Threesomes Vol. 2",
                        "description": "Movie overview"}],
        }
        provider._api = lambda path, params=None: {"data": detail}
        meta = provider.fetch_metadata("scenes:a3c1f862-6528-4caa-9d30-977197e74146")
        self.assertEqual(meta.studio, "Anal Introductions")
        self.assertEqual(meta.publisher, "Private", "发行商读取 site.network.name")
        self.assertEqual(meta.directors, ["Private"], "导演读取 raw.directors")
        self.assertEqual(meta.genres, [], "数据源无 tags/categories 时不得编造类别")
        self.assertEqual(meta.tags, [], "数据源无 tags 时不得编造标签")
        self.assertEqual(meta.series, "", "关联 movies 不等同于 Series，不自动填充")
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("publisher"), "Private")
        self.assertEqual([e.text for e in root.findall("director")], ["Private"])
        self.assertIsNone(root.find("genre"))
        self.assertIsNone(root.find("tag"))
        self.assertIsNone(root.find("set"))

    def test_fetch_metadata_exposes_imdb_and_provider_work_ids(self):
        provider = self._provider()
        detail = {
            "id": "568bc77f", "title": "Perfect Housewife's Grimy Threeway",
            "date": "2025-08-26", "duration": 1608,
            "external_id": "11321331", "sku": None,
            "imdb_id": "tt1234567",
            "site": {"name": "Brazzers Exxtra"},
            "performers": [{"name": "Melissa Stratton", "extra": {"gender": "Female"}}],
        }

        def fake_api(path, params=None):
            return {"data": detail}

        provider._api = fake_api
        meta = provider.fetch_metadata("scenes:568bc77f")
        ids = [(x["provider"], x["id"]) for x in meta.external_ids]
        self.assertIn(("theporndb_ext", "568bc77f"), ids)
        self.assertIn(("imdb", "tt1234567"), ids)
        # 演员/站点 ID 不得出现在 provider IDs 中
        self.assertNotIn("11321331", [i for _, i in ids])

        # 无 IMDb 字段时只保留 ThePornDB 作品 ID
        detail2 = dict(detail)
        detail2.pop("imdb_id")
        provider._api = lambda path, params=None: {"data": detail2}
        meta2 = provider.fetch_metadata("scenes:568bc77f")
        self.assertEqual([(x["provider"], x["id"]) for x in meta2.external_ids],
                         [("theporndb_ext", "568bc77f")])

    def test_extract_imdb_id_from_various_shapes(self):
        self.assertEqual(self.m._extract_imdb_id({"imdb_id": "tt1234567"}), "tt1234567")
        self.assertEqual(self.m._extract_imdb_id({"imdb": "https://www.imdb.com/title/tt7654321/"}), "tt7654321")
        self.assertEqual(self.m._extract_imdb_id(
            {"external_ids": [{"provider": "imdb", "id": "tt9999999"}]}), "tt9999999")
        self.assertEqual(self.m._extract_imdb_id({"imdb_id": "bad"}), "")


if __name__ == "__main__":
    unittest.main()
