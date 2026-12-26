# -*- coding: utf-8 -*-
"""FANZA / DMM（GraphQL 版）外置插件离线测试。"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "dist" / "providers" / "fanza.py"


def load_plugin():
    if not PLUGIN.is_file():
        raise unittest.SkipTest("FANZA 插件不存在")
    spec = importlib.util.spec_from_file_location("fanza_test_module", PLUGIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FanzaPluginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load_plugin()

    def _provider(self):
        return self.m.FanzaProvider(options={"category": "videoa"})

    def test_code_cid_conversion(self):
        self.assertEqual(self.m._cid_guess("SNOS-469"), "snos00469")
        self.assertEqual(self.m._cid_guess("SSIS-00123"), "ssis00123")
        self.assertEqual(self.m._code_from_cid("snos00469"), "SNOS-469")
        self.assertEqual(self.m._code_from_cid("ssis00123"), "SSIS-123")
        self.assertEqual(self.m.extract_number("SNOS-469.restored.mp4"), "SNOS-469")
        self.assertEqual(self.m.extract_cid("https://video.dmm.co.jp/av/content/?id=snos00469"), "snos00469")

    def test_search_maps_result_fields(self):
        provider = self._provider()

        def fake_search(keyword, limit=20):
            return [{
                "id": "snos00469", "title": "测试标题", "deliveryStartDate": "2026-11-19T15:00:00Z",
                "maker": {"name": "S1"}, "packageImage": {"largeUrl": "https://img.test/snos00469pl.jpg"},
            }]

        provider._search_items = fake_search
        results = provider.search("SNOS-469", limit=5)
        self.assertEqual(len(results), 1)
        item = results[0]
        self.assertEqual(item.id, "snos00469")
        self.assertEqual(item.sub_title, "SNOS-469")
        self.assertEqual(item.year, "2026")
        self.assertEqual(item.url, "https://video.dmm.co.jp/av/content/?id=snos00469")

    def test_search_falls_back_to_guessed_cid(self):
        provider = self._provider()
        provider._search_items = lambda keyword, limit=20: []

        def fake_detail(cid):
            if cid == "snos00469":
                return {"id": cid, "title": "回退标题", "deliveryStartDate": "2026-11-19T15:00:00Z"}
            return {}

        provider._detail = fake_detail
        results = provider.search("SNOS-469", limit=5)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].id, "snos00469")
        self.assertEqual(results[0].title, "回退标题")
        self.assertEqual(results[0].sub_title, "SNOS-469")

    def test_fetch_metadata_fields(self):
        provider = self._provider()
        detail = {
            "id": "snos00469",
            "title": "テスト作品",
            "description": "一行目<br>二行目<br><br>三行目",
            "deliveryStartDate": "2026-11-19T15:00:00Z",
            "duration": 8935,
            "maker": {"name": "エスワン"},
            "label": {"name": "S1 NO.1 STYLE"},
            "series": None,
            "actresses": [{"name": "みなみ羽琉"}],
            "genres": [{"name": "単体作品"}, {"name": "拘束"}],
            "packageImage": {"largeUrl": "https://img.test/snos00469pl.jpg"},
            "sampleImages": [{"imageUrl": "https://img.test/snos00469-1.jpg"}],
        }
        provider._detail = lambda cid: detail if cid == "snos00469" else {}
        meta = provider.fetch_metadata("snos00469")
        self.assertEqual(meta.number, "SNOS-469")
        self.assertEqual(meta.title, "テスト作品")
        self.assertEqual(meta.premiered, "2026-11-20")
        self.assertEqual(meta.year, "2026")
        self.assertEqual(meta.runtime, 149)
        self.assertEqual(meta.countries, ["JP"])
        self.assertEqual(meta.actors, ["みなみ羽琉"])
        self.assertEqual(meta.directors, [])
        self.assertEqual(meta.genres, ["単体作品", "拘束"])
        self.assertEqual(meta.plot, "一行目\n二行目\n三行目")
        self.assertEqual(meta.poster_urls[0], "https://img.test/snos00469ps.jpg")
        self.assertEqual(meta.poster_urls[1], "https://img.test/snos00469pl.jpg")
        self.assertEqual(meta.fanart_candidates[0].url, "https://img.test/snos00469pl.jpg")


if __name__ == "__main__":
    unittest.main()
