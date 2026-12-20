# -*- coding: utf-8 -*-
"""v0.8.0：Bangumi 免 Key 真实 Provider 的解析 / URL / 图片 / 错误映射测试（离线夹具）。"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from urllib.parse import urlsplit

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft.config import NetworkSettings  # noqa: E402
from scrapercraft.errors import (  # noqa: E402
    NetworkError,
    NotFoundError,
    ParseError,
    ProviderError,
    UnsafeUrlError,
)
from scrapercraft.providers import available_providers, get_provider_class, provider_source  # noqa: E402
from scrapercraft.providers.bangumi import (  # noqa: E402
    BangumiProvider,
    normalize_detail,
    normalize_search_item,
    parse_subject_url,
)

FIX = BASE / "tests" / "fixtures"
SEARCH = json.loads((FIX / "bgm_search.json").read_text(encoding="utf-8"))
DETAIL = json.loads((FIX / "bgm_detail.json").read_text(encoding="utf-8"))
DETAIL_TV = json.loads((FIX / "bgm_detail_tv.json").read_text(encoding="utf-8"))


class FakeHttp:
    def __init__(self, routes=None, errors=None, image=(200, {"Content-Type": "image/jpeg"}, b"\xff\xd8\xff\xe0jpg")):
        self.routes = dict(routes or {})
        self.errors = dict(errors or {})
        self.image = image
        self.calls = []

    def request(self, method, url, *, params=None, headers=None, data=None, json_body=None,
                timeout=None, max_bytes=None, allow_private=None):
        path = urlsplit(url).path
        self.calls.append({"method": method, "url": url, "path": path, "params": params,
                           "headers": dict(headers or {}), "json_body": json_body})
        if path in self.errors:
            raise self.errors[path]
        if path.startswith("/r/") or path.startswith("/pic/"):
            status, hdrs, body = self.image
            return status, dict(hdrs), bytes(body), url
        if path in self.routes:
            payload = self.routes[path]
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if not isinstance(payload, bytes) else payload
            return 200, {"Content-Type": "application/json"}, body, url
        raise NotFoundError("HTTP 404：%s" % url)

    def close(self):
        pass


def make_provider(routes=None, errors=None, image=None):
    p = BangumiProvider(NetworkSettings(interval=0.3, timeout=5.0), {})
    base = {"/v0/search/subjects": SEARCH, "/v0/subjects/311": DETAIL,
            "/v0/subjects/2": DETAIL_TV, "/v0/subjects/12345": DETAIL_TV}
    base.update(routes or {})
    p._http_client = FakeHttp(base, errors, **({"image": image} if image is not None else {}))
    return p


class BangumiTests(unittest.TestCase):
    def test_registered_builtin(self):
        self.assertIn("bangumi", available_providers())
        self.assertIs(get_provider_class("bangumi"), BangumiProvider)
        self.assertEqual(provider_source("bangumi")["origin"], "builtin")
        caps = BangumiProvider(NetworkSettings(), {}).get_capabilities()
        self.assertTrue(caps["direct_url"])
        self.assertFalse(caps["auth_required"])
        self.assertEqual(caps["image_roles"], ["poster"])

    def test_parse_url(self):
        self.assertEqual(parse_subject_url("https://bgm.tv/subject/311"), "311")
        self.assertEqual(parse_subject_url("https://www.bgm.tv/subject/311?foo=1"), "311")
        self.assertEqual(parse_subject_url("http://bangumi.tv/subject/12345/"), "12345")
        self.assertIsNone(parse_subject_url("https://bgm.tv/character/1"))
        self.assertIsNone(parse_subject_url("https://example.com/subject/311"))
        self.assertIsNone(parse_subject_url(""))
        p = make_provider()
        self.assertEqual(p.parse_url("https://bgm.tv/subject/311"), "311")

    def test_search_normalizes(self):
        p = make_provider()
        results = p.search("千与千寻", limit=5)
        self.assertEqual(len(results), 2)
        first = results[0]
        self.assertEqual(first.provider, "bangumi")
        self.assertEqual(first.id, "311")
        self.assertEqual(first.title, "千与千寻")
        self.assertEqual(first.sub_title, "千と千尋の神隠し")
        self.assertEqual(first.year, "2001")
        self.assertEqual(first.image, "https://lain.bgm.tv/pic/cover/l/9d/fc/311_GAg3x.jpg")
        self.assertEqual(first.url, "https://bgm.tv/subject/311")
        self.assertEqual(first.score, 8.6)
        second = results[1]
        self.assertEqual(second.title, "ハルチカ", "无中文名时使用原名")
        call = p._http_client.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["path"], "/v0/search/subjects")
        self.assertEqual(call["json_body"]["keyword"], "千与千寻")
        self.assertEqual(call["json_body"]["filter"]["type"], [2, 6])
        self.assertEqual(p.search("  "), [])

    def test_detail_mapping_movie(self):
        p = make_provider()
        meta = p.get_detail("311")
        self.assertEqual(meta.provider, "bangumi")
        self.assertEqual(meta.id, "311")
        self.assertEqual(meta.title, "千与千寻")
        self.assertEqual(meta.original_title, "千と千尋の神隠し")
        self.assertEqual(meta.kind, "movie")
        self.assertEqual(meta.is_tv, False)
        self.assertEqual(meta.premiered, "2001-07-20")
        self.assertEqual(meta.year, "2001")
        self.assertEqual(meta.runtime, 124)
        self.assertEqual(meta.rating, 8.6)
        self.assertEqual(meta.directors, ["宮崎駿"])
        self.assertEqual(meta.actors, ["柊瑠美", "入野自由"])
        self.assertEqual(meta.studio, "吉卜力工作室")
        self.assertEqual(meta.countries, ["日本"])
        self.assertIn("千与千寻的神隐", meta.aka)
        self.assertIn("Spirited Away", meta.aka)
        self.assertEqual(meta.poster_urls, ["https://lain.bgm.tv/pic/cover/l/9d/fc/311_GAg3x.jpg"])
        self.assertEqual(meta.fanart_candidates, [], "Bangumi 无横版图，不伪造")
        self.assertIn("奇幻", meta.genres)
        self.assertNotIn("2001", meta.genres, "纯数字标签不入类型")
        self.assertEqual([(e["provider"], e["id"]) for e in meta.external_ids], [("bangumi", "311")])
        self.assertEqual(meta.detail_url, "https://bgm.tv/subject/311")

    def test_detail_mapping_tv(self):
        p = make_provider()
        meta = p.get_detail("12345")
        self.assertEqual(meta.kind, "tv")
        self.assertTrue(meta.is_tv)
        self.assertEqual(meta.episodes_count, 12)
        self.assertEqual(meta.actors, ["声优甲", "声优乙"])
        self.assertEqual(meta.directors, ["监督甲"])
        self.assertEqual(meta.languages, ["日语"])
        self.assertEqual(meta.genres, ["科幻", "冒险"])
        self.assertEqual(meta.rating, 7.5)

    def test_invalid_detail_raises(self):
        p = make_provider()
        with self.assertRaises(NotFoundError):
            p.get_detail("abc")
        with self.assertRaises(NotFoundError):
            p.get_detail("")
        with self.assertRaises(NotFoundError):
            p.get_detail("999")  # FakeHttp 未配置该路径 → 404
        with self.assertRaises(ParseError):
            normalize_detail({}, "1")

    def test_error_mapping(self):
        p = make_provider(errors={"/v0/search/subjects": NetworkError("超时")})
        with self.assertRaises(ProviderError):
            p.search("x")
        p2 = make_provider(routes={"/v0/search/subjects": b"not json"})
        with self.assertRaises(ParseError):
            p2.search("x")
        p3 = make_provider(routes={"/v0/search/subjects": ["not", "dict"]})
        with self.assertRaises(ParseError):
            p3.search("x")

    def test_download_image_info_and_unsafe_url(self):
        p = make_provider(image=(200, {"Content-Type": "image/jpeg"}, b"\xff\xd8\xff\xe0real"))
        info = p.download_image_info("https://lain.bgm.tv/pic/cover/l/x.jpg")
        self.assertEqual(info.status, 200)
        self.assertEqual(info.content_type, "image/jpeg")
        self.assertEqual(info.data, b"\xff\xd8\xff\xe0real")
        with self.assertRaises(UnsafeUrlError):
            p.download_image("http://127.0.0.1/a.jpg")
        with self.assertRaises(UnsafeUrlError):
            p.download_image("ftp://lain.bgm.tv/a.jpg")

    def test_health_check(self):
        p = make_provider()
        h = p.health_check()
        self.assertTrue(h["ok"])
        self.assertEqual(h["status"], "ok")
        p2 = make_provider(errors={"/v0/subjects/2": NetworkError("connection refused")})
        h2 = p2.health_check()
        self.assertFalse(h2["ok"])
        self.assertEqual(h2["status"], "error")

    def test_normalize_search_item_invalid(self):
        self.assertIsNone(normalize_search_item({"id": 1, "name": ""}))
        self.assertIsNone(normalize_search_item("x"))
        self.assertIsNone(normalize_search_item({"name": "x"}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
