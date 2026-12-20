# -*- coding: utf-8 -*-
"""v0.8.0：豆瓣搜索结果为空时的移动端搜索回退（离线）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for _p in (str(BASE), str(TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from emby_scraper.errors import AccessDeniedError, NetworkError  # noqa: E402
from emby_scraper.providers.douban import DoubanClient, DoubanProvider  # noqa: E402
from test_core import FakeResponse, FakeSession  # noqa: E402

FALLBACK_DATA = {
    "types": [{"type": "movie", "total": "2"}],
    "subjects": {"items": [
        {"layout": "subject", "target": {
            "id": "1291561", "title": "千与千寻", "year": "2001", "uri": "douban://douban.com/movie/1291561",
            "cover_url": "http://img1.doubanio.com/view/photo/large/public/p1.jpg", "rating": {"value": 9.4},
        }, "target_type": "movie"},
        {"layout": "subject", "target": {
            "id": "35890216", "title": "特别篇", "year": "2022", "uri": "douban://douban.com/tv/35890216",
            "cover_url": "https://img9.doubanio.com/view/photo/large/public/p2.jpg",
        }, "target_type": "tv"},
        {"layout": "subject", "target": {"id": "", "title": "无效"}},
    ]},
}


class DoubanFallbackTests(unittest.TestCase):
    def test_empty_suggest_falls_back_to_mobile_search(self):
        sess = FakeSession([
            FakeResponse(data=[], url="https://movie.douban.com/j/subject_suggest"),
            FakeResponse(data=FALLBACK_DATA, url="https://m.douban.com/rexxar/api/v2/search/subjects"),
        ])
        client = DoubanClient(interval=0.3, session=sess)
        rows = client.search("千与千寻")
        self.assertEqual([r["id"] for r in rows], ["1291561", "35890216"])
        self.assertEqual(rows[0]["title"], "千与千寻")
        self.assertEqual(rows[0]["year"], "2001")
        self.assertEqual(rows[0]["url"], "https://movie.douban.com/subject/1291561/")
        self.assertTrue(rows[0]["img"].startswith("https://"), "图片链接统一升级为 https")
        self.assertEqual(rows[0]["type"], "movie")
        self.assertEqual(rows[1]["type"], "tv")
        self.assertEqual(len(sess.calls), 2)
        self.assertEqual(sess.calls[1]["params"], {"q": "千与千寻"})

    def test_non_empty_suggest_does_not_call_fallback(self):
        sess = FakeSession([
            FakeResponse(data=[{"id": "1", "title": "某片", "year": "2020", "img": "", "url": "", "type": "movie"}],
                         url="https://movie.douban.com/j/subject_suggest"),
        ])
        client = DoubanClient(interval=0.3, session=sess)
        rows = client.search("某片")
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(sess.calls), 1)

    def test_fallback_http_403_raises_access_denied_not_empty(self):
        sess = FakeSession([
            FakeResponse(data=[], url="https://movie.douban.com/j/subject_suggest"),
            FakeResponse(status_code=403, url="https://m.douban.com/rexxar/api/v2/search/subjects"),
        ])
        client = DoubanClient(interval=0.3, max_retries=1, session=sess)
        with self.assertRaises(AccessDeniedError) as ctx:
            client.search("x")
        self.assertIn("403", str(ctx.exception))
        self.assertEqual(len(sess.calls), 2)

    def test_fallback_http_520_is_error_not_empty_result(self):
        sess = FakeSession([
            FakeResponse(data=[], url="https://movie.douban.com/j/subject_suggest"),
            FakeResponse(status_code=520, url="https://m.douban.com/rexxar/api/v2/search/subjects"),
        ])
        client = DoubanClient(interval=0.3, max_retries=1, session=sess)
        with self.assertRaises(NetworkError) as ctx:
            client.search("测试")
        self.assertIn("HTTP 520", str(ctx.exception))
        self.assertEqual(len(sess.calls), 2, "回退 520 不得被当成空搜索结果")

    def test_fallback_http_429_raises_rate_limited_not_empty(self):
        sess = FakeSession([
            FakeResponse(data=[], url="https://movie.douban.com/j/subject_suggest"),
            FakeResponse(status_code=429, url="https://m.douban.com/rexxar/api/v2/search/subjects"),
        ])
        client = DoubanClient(interval=0.3, max_retries=1, session=sess)
        with self.assertRaises(AccessDeniedError) as ctx:
            client.search("测试")
        self.assertIn("429", str(ctx.exception))

    def test_fallback_normal_empty_response_returns_empty_list(self):
        sess = FakeSession([
            FakeResponse(data=[], url="https://movie.douban.com/j/subject_suggest"),
            FakeResponse(data={"subjects": {"items": []}},
                         url="https://m.douban.com/rexxar/api/v2/search/subjects"),
        ])
        client = DoubanClient(interval=0.3, session=sess)
        self.assertEqual(client.search("没有结果"), [])

    def test_provider_maps_fallback_results(self):
        provider = DoubanProvider()
        provider.client = DoubanClient(
            interval=0.3,
            session=FakeSession([
                FakeResponse(data=[], url="https://movie.douban.com/j/subject_suggest"),
                FakeResponse(data=FALLBACK_DATA, url="https://m.douban.com/rexxar/api/v2/search/subjects"),
            ]),
        )
        results = provider.search("千与千寻", limit=1)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].provider, "douban")
        self.assertEqual(results[0].id, "1291561")
        self.assertEqual(results[0].kind_label, "电影")


if __name__ == "__main__":
    unittest.main(verbosity=2)
