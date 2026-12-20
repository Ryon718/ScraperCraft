# -*- coding: utf-8 -*-
"""v0.8.0 U6：TMDB Provider 解析 / 无 Key / 错误映射 / 脱敏 / 缓存键 / URL（离线夹具）。"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from emby_scraper.cache import CachedProvider, ResultCache  # noqa: E402
from emby_scraper.config import MultiSourceSettings, NetworkSettings  # noqa: E402
from emby_scraper.errors import (  # noqa: E402
    NetworkError,
    NotFoundError,
    ProviderAuthError,
    UnsafeUrlError,
)
from emby_scraper.models import Metadata, SearchResult  # noqa: E402
from emby_scraper.providers import (  # noqa: E402
    available_providers,
    create_provider,
    get_provider_class,
    load_plugins,
    provider_infos,
    provider_source,
)
from emby_scraper.providers import loader as plugin_loader  # noqa: E402
from emby_scraper.providers import registry as provider_registry  # noqa: E402
from emby_scraper.providers.scheduler import ProviderPool  # noqa: E402
from emby_scraper.providers.tmdb import (  # noqa: E402
    TmdbProvider,
    image_url,
    normalize_detail,
    normalize_search_item,
    parse_subject_url,
)
from emby_scraper.taskstore import TaskStore  # noqa: E402

FIX = BASE / "tests" / "fixtures"
SEARCH_FIXTURE = json.loads((FIX / "tmdb_search_multi.json").read_text(encoding="utf-8"))
MOVIE_FIXTURE = json.loads((FIX / "tmdb_detail_movie.json").read_text(encoding="utf-8"))
TV_FIXTURE = json.loads((FIX / "tmdb_detail_tv.json").read_text(encoding="utf-8"))
CONFIG_FIXTURE = json.loads((FIX / "tmdb_config.json").read_text(encoding="utf-8"))

PLACEHOLDER_KEY = "placeholder-api-key-not-real"
PLACEHOLDER_TOKEN = "placeholder-access-token-not-real"


class FakeHttp:
    """按路径返回夹具的 HTTP 客户端替身（记录每次请求）。"""

    def __init__(self, routes=None, errors=None, image=(200, {"Content-Type": "image/jpeg"},
                                                          b"\xff\xd8\xff\xe0FAKEJPG")):
        self.routes = dict(routes or {})
        self.errors = dict(errors or {})
        self.image = image
        self.calls = []

    def request(self, method, url, *, params=None, headers=None, data=None, json_body=None,
                timeout=None, max_bytes=None, allow_private=None):
        parsed = urlsplit(url)
        path = parsed.path
        self.calls.append({
            "method": method, "url": url, "path": path,
            "params": dict(params or {}), "headers": dict(headers or {}),
            "timeout": timeout, "max_bytes": max_bytes,
        })
        if path in self.errors:
            raise self.errors[path]
        if path.startswith("/t/p/"):
            status, hdrs, body = self.image
            return status, dict(hdrs), bytes(body), url
        if path in self.routes:
            payload = self.routes[path]
            body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
            return 200, {"Content-Type": "application/json"}, body, url
        raise NotFoundError("HTTP 404：%s" % url)

    def close(self):
        pass


def make_provider(options=None, routes=None, errors=None, image=None):
    opts = {"api_key": PLACEHOLDER_KEY}
    if options is not None:
        opts = options
    p = TmdbProvider(NetworkSettings(interval=0.3, timeout=5.0), opts)
    base_routes = {
        "/3/search/multi": SEARCH_FIXTURE,
        "/3/movie/93456": MOVIE_FIXTURE,
        "/3/tv/1396": TV_FIXTURE,
        "/3/configuration": CONFIG_FIXTURE,
    }
    base_routes.update(routes or {})
    if image is not None:
        p._http_client = FakeHttp(base_routes, errors, image=image)
    else:
        p._http_client = FakeHttp(base_routes, errors)
    return p


class TmdbKeyAndAuthTests(unittest.TestCase):
    def setUp(self):
        self._env = mock.patch.dict(os.environ, {}, clear=False)
        self._env.start()
        os.environ.pop("TMDB_API_KEY", None)
        os.environ.pop("TMDB_ACCESS_TOKEN", None)

    def tearDown(self):
        self._env.stop()

    def test_no_key_raises_clear_error_without_network(self):
        p = TmdbProvider(NetworkSettings(), {})
        fake = FakeHttp()
        p._http_client = fake
        self.assertFalse(p.is_configured())
        with self.assertRaises(ProviderAuthError) as ctx:
            p.search("流浪地球")
        self.assertIn("未配置 TMDB API Key", str(ctx.exception))
        with self.assertRaises(ProviderAuthError) as ctx2:
            p.get_detail("movie:93456")
        self.assertIn("未配置 TMDB API Key", str(ctx2.exception))
        self.assertEqual(fake.calls, [], "无 Key 时不得发起任何网络请求")
        h = p.health_check()
        self.assertFalse(h["ok"])
        self.assertEqual(h["status"], "missing_api_key")
        self.assertNotIn(PLACEHOLDER_KEY, json.dumps(h, ensure_ascii=False))

    def test_env_api_key_injection(self):
        os.environ["TMDB_API_KEY"] = PLACEHOLDER_KEY
        p = TmdbProvider(NetworkSettings(), {})
        self.assertTrue(p.is_configured())
        self.assertEqual(p.api_key, PLACEHOLDER_KEY)

    def test_env_access_token_injection(self):
        os.environ["TMDB_ACCESS_TOKEN"] = PLACEHOLDER_TOKEN
        p = TmdbProvider(NetworkSettings(), {})
        self.assertTrue(p.is_configured())
        self.assertEqual(p.access_token, PLACEHOLDER_TOKEN)
        self.assertEqual(p.api_key, "")

    def test_api_key_goes_in_query_param(self):
        p = make_provider()
        p.search("流浪地球")
        call = p._http_client.calls[0]
        self.assertEqual(call["params"].get("api_key"), PLACEHOLDER_KEY)
        self.assertNotIn("Authorization", call["headers"])

    def test_access_token_goes_in_header_not_query(self):
        p = make_provider(options={"access_token": PLACEHOLDER_TOKEN})
        p.search("流浪地球")
        call = p._http_client.calls[0]
        self.assertEqual(call["headers"].get("Authorization"), "Bearer " + PLACEHOLDER_TOKEN)
        self.assertNotIn("api_key", call["params"])

    def test_api_key_preferred_over_access_token(self):
        p = make_provider(options={"api_key": PLACEHOLDER_KEY, "access_token": PLACEHOLDER_TOKEN})
        p.search("流浪地球")
        call = p._http_client.calls[0]
        self.assertEqual(call["params"].get("api_key"), PLACEHOLDER_KEY)
        self.assertNotIn("Authorization", call["headers"])

    def test_auth_failure_redacts_secret(self):
        secret = "SECRET-TMDB-KEY-XYZ"
        p = make_provider(options={"api_key": secret}, errors={
            "/3/search/multi": ProviderAuthError(
                "鉴权失败（HTTP 401）：https://api.themoviedb.org/3/search/multi?api_key=%s" % secret)
        })
        with self.assertRaises(ProviderAuthError) as ctx:
            p.search("流浪地球")
        msg = str(ctx.exception)
        self.assertNotIn(secret, msg)
        self.assertIn("TMDB 鉴权失败", msg)

    def test_health_check_variants_and_redaction(self):
        secret = "SECRET-TMDB-KEY-ABC"
        # ok
        p_ok = make_provider()
        h = p_ok.health_check()
        self.assertTrue(h["ok"])
        self.assertEqual(h["status"], "ok")
        self.assertNotIn(PLACEHOLDER_KEY, json.dumps(h, ensure_ascii=False))
        # auth_failed
        p_bad = make_provider(options={"api_key": secret}, errors={
            "/3/configuration": ProviderAuthError("鉴权失败（HTTP 401） api_key=%s" % secret)
        })
        h2 = p_bad.health_check()
        self.assertFalse(h2["ok"])
        self.assertEqual(h2["status"], "auth_failed")
        self.assertNotIn(secret, json.dumps(h2, ensure_ascii=False))
        # 其他错误
        p_err = make_provider(options={"api_key": secret}, errors={
            "/3/configuration": NetworkError("超时 https://api.themoviedb.org/3/configuration?api_key=%s" % secret)
        })
        h3 = p_err.health_check()
        self.assertFalse(h3["ok"])
        self.assertEqual(h3["status"], "error")
        self.assertNotIn(secret, json.dumps(h3, ensure_ascii=False))

    def test_401_from_real_http_client_maps_auth_error(self):
        # 使用真实 HttpClient + 伪造 session，验证 401 → ProviderAuthError 且脱敏
        class Resp:
            status_code = 401
            headers = {}
            content = b'{"status_message":"Invalid API key"}'
            url = "https://api.themoviedb.org/3/search/multi"
            def iter_content(self, chunk_size=8192):
                yield self.content
            def close(self):
                pass

        class Session:
            def __init__(self):
                self.calls = []
            def request(self, method, url, **kwargs):
                self.calls.append((method, url, kwargs))
                return Resp()
            def close(self):
                pass

        secret = "SECRET-VIA-HTTPCLIENT"
        p = TmdbProvider(NetworkSettings(interval=0.3, timeout=5.0), {"api_key": secret})
        from emby_scraper.http_client import HttpClient
        sess = Session()
        p._http_client = HttpClient(NetworkSettings(interval=0.3, timeout=5.0), retries=0,
                                    secrets=[secret], session=sess, sleep=lambda s: None)
        with self.assertRaises(ProviderAuthError) as ctx:
            p.search("流浪地球")
        self.assertNotIn(secret, str(ctx.exception))
        self.assertEqual(len(sess.calls), 1, "401 不重试")


class TmdbSearchTests(unittest.TestCase):
    def setUp(self):
        os.environ.pop("TMDB_API_KEY", None)

    def test_search_multi_normalizes_and_filters_person(self):
        p = make_provider()
        results = p.search("流浪地球", limit=10)
        self.assertEqual([r.id for r in results], ["movie:93456", "tv:1396", "movie:35267208"])
        movie = results[0]
        self.assertEqual(movie.provider, "tmdb")
        self.assertEqual(movie.title, "流浪地球")
        self.assertEqual(movie.sub_title, "The Wandering Earth")
        self.assertEqual(movie.year, "2019")
        self.assertEqual(movie.kind_hint, "movie")
        self.assertEqual(movie.kind_label, "电影")
        self.assertEqual(movie.image, "https://image.tmdb.org/t/p/w342/p1.jpg")
        self.assertEqual(movie.url, "https://www.themoviedb.org/movie/93456")
        self.assertEqual(movie.score, 50.5)
        self.assertEqual(movie.extra.get("media_type"), "movie")
        tv = results[1]
        self.assertEqual(tv.kind_hint, "tv")
        self.assertEqual(tv.kind_label, "剧集")
        self.assertEqual(tv.year, "2008")
        self.assertEqual(tv.extra.get("tmdb_id"), "1396")
        call = p._http_client.calls[0]
        self.assertEqual(call["path"], "/3/search/multi")
        self.assertEqual(call["params"].get("query"), "流浪地球")
        self.assertEqual(call["params"].get("language"), "zh-CN")
        self.assertEqual(call["params"].get("include_adult"), "false")

    def test_search_limit_and_empty(self):
        p = make_provider()
        self.assertEqual(len(p.search("流浪地球", limit=1)), 1)
        before = len(p._http_client.calls)
        self.assertEqual(p.search("  "), [])
        self.assertEqual(len(p._http_client.calls), before, "空关键词不发起请求")

    def test_normalize_search_item_invalid(self):
        self.assertIsNone(normalize_search_item({"media_type": "person", "name": "x"}))
        self.assertIsNone(normalize_search_item({"media_type": "movie", "title": ""}))
        self.assertIsNone(normalize_search_item("not dict"))
        self.assertEqual(image_url("/a.jpg", "w500"), "https://image.tmdb.org/t/p/w500/a.jpg")
        self.assertEqual(image_url("https://cdn.test/a.jpg"), "https://cdn.test/a.jpg")
        self.assertEqual(image_url(""), "")


class TmdbDetailTests(unittest.TestCase):
    def test_movie_detail_full_mapping(self):
        p = make_provider()
        meta = p.get_detail("movie:93456")
        self.assertIsInstance(meta, Metadata)
        self.assertEqual(meta.provider, "tmdb")
        self.assertEqual(meta.id, "93456")
        self.assertEqual(meta.title, "流浪地球")
        self.assertEqual(meta.original_title, "The Wandering Earth")
        self.assertEqual(meta.kind, "movie")
        self.assertFalse(meta.is_tv)
        self.assertEqual(meta.year, "2019")
        self.assertEqual(meta.premiered, "2019-02-05")
        self.assertIn("流浪地球计划", meta.plot)
        self.assertEqual(meta.genres, ["科幻", "剧情"])
        self.assertEqual(meta.countries, ["中国大陆"])
        self.assertEqual(meta.languages, ["Mandarin"])
        self.assertEqual(meta.runtime, 125)
        self.assertEqual(meta.rating, 7.4)
        self.assertEqual(meta.directors, ["郭帆"], "只取导演，不含编剧")
        self.assertEqual(meta.actors, ["吴京", "屈楚萧", "李光洁"], "按 order 排序")
        self.assertEqual(meta.studio, "中国电影股份有限公司")
        self.assertEqual(meta.series, "流浪地球系列")
        self.assertEqual(meta.extra.get("set"), {"name": "流浪地球系列"})
        self.assertEqual(meta.detail_url, "https://www.themoviedb.org/movie/93456")
        self.assertEqual(meta.premiered[:4], "2019")
        self.assertEqual(meta.aka, ["The Wandering Earth"])
        self.assertEqual(meta.episodes_count, 0)
        # 海报（w500）去重 + 背景图（默认 original）去重
        self.assertEqual(meta.poster_urls, [
            "https://image.tmdb.org/t/p/w500/p1.jpg",
            "https://image.tmdb.org/t/p/w500/p2.jpg",
        ])
        self.assertEqual([c.url for c in meta.fanart_candidates], [
            "https://image.tmdb.org/t/p/original/b1.jpg",
            "https://image.tmdb.org/t/p/original/b2.jpg",
        ])
        self.assertEqual((meta.fanart_candidates[0].width, meta.fanart_candidates[0].height),
                         (1920, 1080))
        ext = [(e["provider"], e["id"]) for e in meta.external_ids]
        self.assertEqual(ext, [("tmdb", "93456"), ("imdb", "tt7605074")])
        detail_call = p._http_client.calls[0]
        self.assertEqual(detail_call["path"], "/3/movie/93456")
        self.assertEqual(detail_call["params"].get("append_to_response"), "credits,external_ids,images")

    def test_image_size_option_applies_to_backdrops(self):
        p = make_provider(options={"api_key": PLACEHOLDER_KEY, "image_size": "w780"})
        meta = p.get_detail("movie:93456")
        self.assertTrue(all("https://image.tmdb.org/t/p/w780/" in c.url for c in meta.fanart_candidates))

    def test_tv_detail_mapping(self):
        p = make_provider()
        meta = p.get_detail("tv:1396")
        self.assertEqual(meta.kind, "tv")
        self.assertTrue(meta.is_tv)
        self.assertEqual(meta.title, "绝命毒师")
        self.assertEqual(meta.year, "2008")
        self.assertEqual(meta.runtime, 47)
        self.assertEqual(meta.episodes_count, 62)
        self.assertEqual(meta.directors, ["Vince Gilligan"])
        self.assertEqual(meta.actors, ["Bryan Cranston", "Aaron Paul"])
        self.assertEqual(meta.rating, 8.9)
        ext = [(e["provider"], e["id"]) for e in meta.external_ids]
        self.assertEqual(ext, [("tmdb", "1396"), ("imdb", "tt0903747"), ("tvdb", "81189")])
        self.assertEqual(meta.detail_url, "https://www.themoviedb.org/tv/1396")

    def test_plain_id_tries_movie_then_tv(self):
        p = make_provider(errors={"/3/movie/1396": NotFoundError("不存在")})
        meta = p.get_detail("1396")
        self.assertEqual(meta.kind, "tv")
        self.assertEqual([c["path"] for c in p._http_client.calls], ["/3/movie/1396", "/3/tv/1396"])

    def test_detail_not_found_raises(self):
        p = make_provider()
        with self.assertRaises(NotFoundError):
            p.get_detail("movie:999999")
        with self.assertRaises(NotFoundError):
            p.get_detail("person:123")
        with self.assertRaises(NotFoundError):
            p.get_detail("movie:abc")
        with self.assertRaises(NotFoundError):
            p.get_detail("")

    def test_normalize_detail_requires_title(self):
        from emby_scraper.errors import ParseError
        with self.assertRaises(ParseError):
            normalize_detail({"id": 1}, "movie", "1")

    def test_get_images_from_meta(self):
        p = make_provider()
        meta = p.get_detail("movie:93456")
        images = p.get_images("movie:93456", meta=meta)
        self.assertEqual(len(images["poster"]), 2)
        self.assertEqual(len(images["fanart"]), 2)
        self.assertTrue(all(x["role"] == "fanart" for x in images["fanart"]))
        self.assertEqual(images["fanart"][0]["width"], 1920)

    def test_capabilities_do_not_leak_key(self):
        p = make_provider()
        caps = p.get_capabilities()
        self.assertTrue(caps["auth_required"])
        self.assertTrue(caps["configured"])
        self.assertTrue(caps["internal_retries"])
        self.assertNotIn(PLACEHOLDER_KEY, json.dumps(caps, ensure_ascii=False))


class TmdbUrlImageAndIntegrationTests(unittest.TestCase):
    def test_parse_url(self):
        self.assertEqual(parse_subject_url("https://www.themoviedb.org/movie/93456"),
                         "movie:93456")
        self.assertEqual(parse_subject_url("https://www.themoviedb.org/movie/93456-xxx?language=zh-CN"),
                         "movie:93456")
        self.assertEqual(parse_subject_url("https://www.themoviedb.org/tv/1396/season/1"),
                         "tv:1396")
        self.assertEqual(parse_subject_url("https://themoviedb.org/movie/550"), "movie:550")
        self.assertIsNone(parse_subject_url("https://www.themoviedb.org/person/123"))
        self.assertIsNone(parse_subject_url("https://www.imdb.com/title/tt1/"))
        self.assertIsNone(parse_subject_url("https://www.themoviedb.org/movie/"))
        self.assertIsNone(parse_subject_url(""))
        p = make_provider()
        self.assertEqual(p.parse_url("https://www.themoviedb.org/movie/93456"), "movie:93456")
        self.assertTrue(p.supports_url("https://www.themoviedb.org/tv/1396"))

    def test_download_image_info_and_unsafe_url(self):
        p = make_provider(image=(200, {"Content-Type": "image/jpeg"}, b"\xff\xd8\xff\xe0ok"))
        info = p.download_image_info("https://image.tmdb.org/t/p/w500/p1.jpg")
        self.assertEqual(info.status, 200)
        self.assertEqual(info.content_type, "image/jpeg")
        self.assertEqual(info.data[:4], b"\xff\xd8\xff\xe0")
        self.assertEqual(info.url, "https://image.tmdb.org/t/p/w500/p1.jpg")
        calls = len(p._http_client.calls)
        with self.assertRaises(UnsafeUrlError):
            p.download_image_info("http://127.0.0.1/secret.jpg")
        with self.assertRaises(UnsafeUrlError):
            p.download_image_info("file:///C:/a.jpg")
        self.assertEqual(len(p._http_client.calls), calls, "不安全 URL 不得发出请求")
        self.assertEqual(p.download_image("https://image.tmdb.org/t/p/w500/p1.jpg")[:4],
                         b"\xff\xd8\xff\xe0")

    def test_cache_key_changes_with_api_key_and_cache_has_no_secret(self):
        tmp = Path(tempfile.mkdtemp(prefix="tmdb_cache_"))
        try:
            cache = ResultCache(tmp)
            secret_a = "SECRET-CACHE-KEY-AAA"
            secret_b = "SECRET-CACHE-KEY-BBB"
            p_a = make_provider(options={"api_key": secret_a})
            wrapped_a = CachedProvider(p_a, cache)
            r1 = wrapped_a.search("流浪地球")
            self.assertEqual(len(r1), 3)
            # 相同 key 再次搜索命中缓存（不再请求）
            calls_a = len(p_a._http_client.calls)
            r2 = wrapped_a.search("流浪地球")
            self.assertEqual(len(r2), 3)
            self.assertEqual(len(p_a._http_client.calls), calls_a)
            # 修改 api_key 后不命中旧缓存
            p_b = make_provider(options={"api_key": secret_b})
            wrapped_b = CachedProvider(p_b, cache)
            wrapped_b.search("流浪地球")
            self.assertEqual(len(p_b._http_client.calls), 1)
            # 缓存文件不含明文密钥
            for f in tmp.glob("*.json"):
                text = f.read_text(encoding="utf-8")
                self.assertNotIn(secret_a, text)
                self.assertNotIn(secret_b, text)
                self.assertNotIn(secret_a, f.name)
            for f in tmp.glob("*"):
                self.assertNotIn(secret_a, f.name)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_no_hardcoded_secret_in_source_or_fixtures(self):
        src = (BASE / "emby_scraper" / "providers" / "tmdb.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"[0-9a-fA-F]{32}", src), "源码不得出现 32 位十六进制密钥样式")
        self.assertIsNone(re.search(r"api_key\s*=\s*[\"'][A-Za-z0-9_-]{8,}[\"']", src))
        self.assertNotIn("SECRET-", src)
        for f in FIX.glob("tmdb_*.json"):
            self.assertIsNone(re.search(r"[0-9a-fA-F]{32}", f.read_text(encoding="utf-8")))

    def test_builtin_registered_and_plugin_cannot_override(self):
        self.assertIn("tmdb", available_providers())
        self.assertIs(get_provider_class("tmdb"), TmdbProvider)
        self.assertEqual(provider_source("tmdb")["origin"], "builtin")
        infos = {i["key"]: i for i in provider_infos()}
        self.assertIn("tmdb", infos)
        self.assertEqual(infos["tmdb"]["origin"], "builtin")
        self.assertIn("capabilities", infos["tmdb"])
        # 插件使用内置 key 必须被拒绝
        tmp = tempfile.mkdtemp(prefix="tmdb_plugin_")
        try:
            pdir = Path(tmp) / "providers"
            pdir.mkdir()
            (pdir / "evil_tmdb.py").write_text(
                "from emby_scraper.providers import BaseProvider, register_provider\n"
                "from emby_scraper.models import Metadata, SearchResult\n"
                "@register_provider\n"
                "class P(BaseProvider):\n"
                "    key = 'tmdb'\n"
                "    display_name = '假TMDB'\n"
                "    def search(self, k, limit=20): return []\n"
                "    def fetch_metadata(self, sid): return Metadata(provider='tmdb', id='1', title='x')\n"
                "    def download_image(self, url): return b''\n",
                encoding="utf-8",
            )
            report = load_plugins(pdir)
            try:
                self.assertIs(get_provider_class("tmdb"), TmdbProvider, "内置 tmdb 不得被插件覆盖")
                self.assertTrue(any("冲突" in e.error for e in report.errors), report.errors)
                self.assertNotIn("tmdb", report.loaded)
            finally:
                provider_registry.unregister_plugin_providers()
                for name in list(sys.modules):
                    if name.startswith(plugin_loader.PLUGIN_MODULE_PREFIX):
                        sys.modules.pop(name, None)
                plugin_loader._LAST_REPORT = plugin_loader.PluginReport()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_tmdb_failure_isolated_in_pool_and_health_recorded(self):
        tmp = Path(tempfile.mkdtemp(prefix="tmdb_pool_"))
        store = TaskStore(tmp / "tasks.db")
        try:
            tmdb = TmdbProvider(NetworkSettings(), {})  # 无 Key
            tmdb._http_client = FakeHttp()

            class Good:
                key = "good"
                display_name = "好源"
                supports_direct_url = False
                options = {}

                def search(self, keyword, limit=20):
                    return [SearchResult(provider="good", id="1", title="流浪地球", year="2019")]

                def get_capabilities(self):
                    return {"key": "good", "internal_retries": False}

                def close(self):
                    pass

            pool = ProviderPool([tmdb, Good()], MultiSourceSettings(concurrency=2, retries=2),
                                store=store)
            batch = pool.search_all("流浪地球")
            by = {a.provider: a for a in batch.attempts}
            self.assertTrue(by["good"].ok)
            self.assertFalse(by["tmdb"].ok)
            self.assertEqual(by["tmdb"].error_type, "ProviderAuthError")
            self.assertEqual(by["tmdb"].attempts, 1)
            self.assertEqual([c.provider for c in batch.candidates], ["good"])
            row = store.provider_health()["tmdb"]
            self.assertEqual(row["status"], "error")
            self.assertIn("未配置 TMDB API Key", row["last_error"])
            self.assertNotIn(PLACEHOLDER_KEY, row["last_error"])
        finally:
            store.close()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
