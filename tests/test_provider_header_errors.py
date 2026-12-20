# -*- coding: utf-8 -*-
"""任务二：豆瓣 / TMDB / Bangumi 请求头合理性与 403/429/520 错误语义（离线）。

说明：
- 不把麻豆趣的浏览器请求头机械复制到 API 型数据源；
- TMDB / Bangumi 走统一 HttpClient，403/429/520 等不得被当成空搜索结果；
- 豆瓣使用自身限速客户端（含 safe_url 校验），回退搜索不得吞掉 403/429/520。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for _p in (str(BASE), str(TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from emby_scraper.config import NetworkSettings  # noqa: E402
from emby_scraper.errors import (  # noqa: E402
    AccessDeniedError,
    NetworkError,
    RateLimitError,
)
from emby_scraper.providers.bangumi import BangumiProvider  # noqa: E402
from emby_scraper.providers.douban import (  # noqa: E402
    DESKTOP_UA,
    MOBILE_UA,
    DoubanClient,
    DoubanProvider,
)
from emby_scraper.providers.tmdb import TmdbProvider  # noqa: E402
from test_core import FakeResponse, FakeSession  # noqa: E402


class FakeHttpClient:
    """最小 HttpClient 替身：记录调用并可抛出指定异常。"""

    def __init__(self, response=None, exc=None):
        self.response = response
        self.exc = exc
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if self.exc is not None:
            raise self.exc
        return self.response

    def close(self):
        pass


class TmdbHeaderAndErrorTests(unittest.TestCase):
    def _provider(self, **kwargs):
        provider = TmdbProvider(network=NetworkSettings(), options={"api_key": "TESTKEY"})
        provider._http_client = FakeHttpClient(**kwargs)
        return provider

    def test_tmdb_headers_follow_official_api_not_browser(self):
        fake = FakeHttpClient(response=(200, {}, b'{"results": []}',
                                       "https://api.themoviedb.org/3/search/multi"))
        provider = TmdbProvider(network=NetworkSettings(), options={"api_key": "TESTKEY"})
        provider._http_client = fake
        self.assertEqual(provider.search("测试"), [])

        method, url, kwargs = fake.calls[0]
        self.assertEqual(method, "GET")
        self.assertTrue(url.startswith("https://api.themoviedb.org/3/search/multi"))
        headers = kwargs["headers"]
        self.assertEqual(headers.get("Accept"), "application/json")
        self.assertNotIn("Accept-Language", headers)
        self.assertNotIn("User-Agent", headers, "不应伪造浏览器 UA")
        self.assertEqual(kwargs["params"]["api_key"], "TESTKEY")
        self.assertEqual(kwargs["params"]["language"], "zh-CN")

        fresh = TmdbProvider(network=NetworkSettings(), options={"api_key": "TESTKEY"})
        try:
            ua = fresh._http().session.headers.get("User-Agent")
        finally:
            fresh.close()
        self.assertEqual(ua, "MadouEmbyScraper-TMDB")
        self.assertNotIn("Mozilla", ua)

    def test_tmdb_403_429_520_are_errors_not_empty_results(self):
        cases = [
            (NetworkError("服务端返回异常（HTTP 520）：https://api.themoviedb.org/3/search/multi"),
             NetworkError, "520"),
            (AccessDeniedError("访问被拒绝（HTTP 403）：https://api.themoviedb.org/3/search/multi"),
             AccessDeniedError, "403"),
            (RateLimitError("请求过于频繁（HTTP 429）：https://api.themoviedb.org/3/search/multi"),
             RateLimitError, "429"),
        ]
        for exc, expected, token in cases:
            with self.subTest(status=token):
                provider = self._provider(exc=exc)
                with self.assertRaises(expected) as ctx:
                    provider.search("测试")
                self.assertIn(token, str(ctx.exception))


class BangumiHeaderAndErrorTests(unittest.TestCase):
    def _provider(self, **kwargs):
        provider = BangumiProvider(network=NetworkSettings(), options={})
        provider._http_client = FakeHttpClient(**kwargs)
        return provider

    def test_bangumi_headers_follow_official_api_not_browser(self):
        fake = FakeHttpClient(response=(200, {}, b'{"data": []}',
                                       "https://api.bgm.tv/v0/search/subjects"))
        provider = BangumiProvider(network=NetworkSettings(), options={})
        provider._http_client = fake
        self.assertEqual(provider.search("测试", limit=5), [])

        method, url, kwargs = fake.calls[0]
        self.assertEqual(method, "POST")
        self.assertTrue(url.startswith("https://api.bgm.tv/v0/search/subjects"))
        headers = kwargs["headers"]
        self.assertEqual(headers.get("Accept"), "application/json")
        self.assertEqual(headers.get("Content-Type"), "application/json")
        self.assertNotIn("Accept-Language", headers)
        self.assertNotIn("User-Agent", headers)
        self.assertEqual(kwargs["json_body"]["keyword"], "测试")

        fresh = BangumiProvider(network=NetworkSettings(), options={})
        try:
            ua = fresh._http().session.headers.get("User-Agent")
        finally:
            fresh.close()
        self.assertTrue(ua.startswith("MadouEmbyScraper/BangumiProvider"))
        self.assertNotIn("Mozilla", ua)

    def test_bangumi_403_429_520_are_errors_not_empty_results(self):
        cases = [
            (NetworkError("服务端返回异常（HTTP 520）：https://api.bgm.tv/v0/search/subjects"),
             NetworkError, "520"),
            (AccessDeniedError("访问被拒绝（HTTP 403）：https://api.bgm.tv/v0/search/subjects"),
             AccessDeniedError, "403"),
            (RateLimitError("请求过于频繁（HTTP 429）：https://api.bgm.tv/v0/search/subjects"),
             RateLimitError, "429"),
        ]
        for exc, expected, token in cases:
            with self.subTest(status=token):
                provider = self._provider(exc=exc)
                with self.assertRaises(expected) as ctx:
                    provider.search("测试")
                self.assertIn(token, str(ctx.exception))


class DoubanHeaderAndErrorTests(unittest.TestCase):
    def test_douban_search_headers_use_site_user_agent_and_json_accept(self):
        sess = FakeSession([
            FakeResponse(data=[{"id": "1", "title": "某片", "year": "2020", "type": "movie"}],
                         url="https://movie.douban.com/j/subject_suggest"),
        ])
        client = DoubanClient(interval=0.3, session=sess)
        self.assertEqual(len(client.search("某片")), 1)
        headers = sess.calls[0]["headers"]
        self.assertEqual(headers.get("User-Agent"), DESKTOP_UA)
        self.assertIn("application/json", headers.get("Accept", ""))
        self.assertEqual(headers.get("Referer"), "https://movie.douban.com/")

    def test_douban_detail_headers_use_mobile_user_agent(self):
        sess = FakeSession([
            FakeResponse(data={"title": "某片", "id": "1"}, url="https://m.douban.com/rexxar/api/v2/movie/1"),
        ])
        client = DoubanClient(interval=0.3, session=sess)
        client._api_get("movie", "1")
        headers = sess.calls[0]["headers"]
        self.assertEqual(headers.get("User-Agent"), MOBILE_UA)
        self.assertEqual(headers.get("Referer"), "https://m.douban.com/")

    def test_douban_primary_520_raises_network_error_not_empty(self):
        sess = FakeSession([
            FakeResponse(status_code=520, url="https://movie.douban.com/j/subject_suggest"),
        ])
        client = DoubanClient(interval=0.3, max_retries=1, session=sess)
        with self.assertRaises(NetworkError) as ctx:
            client.search("测试")
        self.assertIn("520", str(ctx.exception))
        self.assertEqual(len(sess.calls), 1)


if __name__ == "__main__":
    unittest.main()
