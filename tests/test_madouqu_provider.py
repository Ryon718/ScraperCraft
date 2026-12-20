# -*- coding: utf-8 -*-
"""麻豆趣 Provider（内置模块 scrapercraft/providers/madouqu.py）离线测试。

覆盖：内置注册与来源、中文关键词单次 UTF-8 URL 编码、百分号/特殊字符编码、
避免重复编码、HTTP 520 明确报错且不继续回退请求、正常搜索 HTML 解析、
浏览器常规请求头、外置同名插件不能重复注册/覆盖内置源。
所有测试均使用假 HttpClient，不发起真实网络请求。
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft import engine, images  # noqa: E402
from scrapercraft.errors import NetworkError, ParseError, ProviderError  # noqa: E402
from scrapercraft.nfo import build_nfo  # noqa: E402
from scrapercraft.organizer import organize_video  # noqa: E402
from scrapercraft.providers import (  # noqa: E402
    available_providers,
    load_plugins,
    provider_source,
)
from scrapercraft.providers.base import (  # noqa: E402
    provider_image_role_aliases,
    provider_image_role_rules,
    provider_optional_image_roles,
)
from scrapercraft.providers.madouqu import MadouQuProvider  # noqa: E402
from PIL import Image  # noqa: E402

TARGET_URL = "https://madouqu.com/video/tx6085/"
FIXTURE_HTML_PATH = BASE / "tests" / "fixtures" / "madouqu_tx6085.html"
FIXTURE_HTML = FIXTURE_HTML_PATH.read_text(encoding="utf-8")
FIXTURE_BYTES = FIXTURE_HTML_PATH.read_bytes()
EXPECTED_TITLE = "绿茶秘书肉穴侍奉骚穴秘书怎么都操不够"
EXPECTED_COVER = (
    "https://img.madouqu.com/wp-content/uploads/2026/11/"
    "5786fcaa428916b9db8e5917dc996d1d.webp"
)


class FakeHttp:
    """最小 HttpClient 替身：记录每次请求并返回预置响应。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        if not self.responses:
            raise AssertionError("出现预期之外的额外 HTTP 请求：%s" % url)
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def close(self):
        pass


def make_webp_bytes(width=64, height=64):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (width, height), (100, 120, 140)).save(buf, "WEBP")
    return buf.getvalue()


class MadouQuProviderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.Provider = MadouQuProvider

    def setUp(self):
        self.provider = self.Provider(options={})
        # 关闭真实 HttpClient，测试中统一替换为 FakeHttp
        self.provider.http.close()

    def tearDown(self):
        try:
            self.provider.close()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 内置注册
    def test_builtin_registration_and_capabilities(self):
        src = provider_source("madouqu")
        self.assertEqual(src["origin"], "builtin")
        self.assertEqual(src["path"], "")
        self.assertIs(available_providers().get("madouqu"), MadouQuProvider)
        fresh = self.Provider(options={})
        try:
            caps = fresh.get_capabilities()
            self.assertTrue(caps["direct_url"])
            self.assertTrue(caps["internal_retries"])
            self.assertEqual(caps["image_roles"], ["poster", "fanart"])
            self.assertEqual(fresh.image_hosts, ("madouqu.com",))
        finally:
            fresh.close()

    def test_external_madouqu_plugin_cannot_duplicate_or_override_builtin(self):
        plugin_src = (
            "# -*- coding: utf-8 -*-\n"
            "from scrapercraft.providers import BaseProvider, register_provider\n"
            "@register_provider\n"
            "class FakeMadouQu(BaseProvider):\n"
            "    key = 'madouqu'\n"
            "    display_name = '外部重复麻豆趣'\n"
            "    def search(self, keyword, limit=20): return []\n"
            "    def fetch_metadata(self, subject_id): return None\n"
            "    def download_image(self, url): return b''\n"
        )
        with tempfile.TemporaryDirectory(prefix="emby_madouqu_dup_") as tmp:
            pdir = Path(tmp) / "providers"
            pdir.mkdir()
            (pdir / "madouqu.py").write_text(plugin_src, encoding="utf-8")
            report = load_plugins(pdir)
        self.assertEqual(report.loaded, [])
        self.assertEqual(len(report.errors), 1)
        self.assertIn("冲突", report.errors[0].error)
        self.assertIs(available_providers().get("madouqu"), MadouQuProvider)
        self.assertEqual(provider_source("madouqu")["origin"], "builtin")

    # ------------------------------------------------------------------ URL 编码
    def test_chinese_keyword_url_encoded_exactly_once(self):
        url = self.provider.build_search_url("测试")
        self.assertEqual(url, "https://madouqu.com/?s=%E6%B5%8B%E8%AF%95")
        self.assertNotIn("%25", url, "不得出现二次编码（%25）")
        self.assertNotIn("%6E", url)
        self.assertNotIn("%6B", url)
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(query["s"], ["测试"])
        # 大写十六进制 UTF-8 字节（E6 B5 8B E8 AF 95）各出现一次
        self.assertEqual(url.count("E6%B5%8B%E8%AF%95"), 1)

    def test_percent_and_special_chars_encoded(self):
        keyword = "100% 纯/a&b?c#d"
        expected = "https://madouqu.com/?" + urlencode({"s": keyword})
        url = self.provider.build_search_url(keyword)
        self.assertEqual(url, expected)
        self.assertIn("100%25", url, "字面量 % 应编码为 %25")
        self.assertTrue(url.endswith("s=100%25+%E7%BA%AF%2Fa%26b%3Fc%23d"))
        self.assertEqual(parse_qs(urlsplit(url).query)["s"], [keyword])

    def test_already_encoded_looking_keyword_is_not_double_quoted(self):
        # 用户输入看起来像百分号编码的字符串时，按普通文本处理：只在最外层编码一次
        raw = "%E6%B5%8B%E8%AF%95"
        url = self.provider.build_search_url(raw)
        self.assertEqual(url, "https://madouqu.com/?" + urlencode({"s": raw}))
        self.assertEqual(parse_qs(urlsplit(url).query)["s"], [raw])

    def test_avoid_double_encoding_in_search_request(self):
        html = (
            '<html><body>'
            '<a href="https://madouqu.com/movie/101.html" title="示例影片一">甲</a>'
            '</body></html>'
        ).encode("utf-8")
        fake = FakeHttp([
            (200, {}, b"[]", "https://madouqu.com/wp-json/wp/v2/posts"),  # REST 无结果
            (200, {}, html, "https://madouqu.com/?s=%E6%B5%8B%E8%AF%95"),  # HTML 回退
        ])
        self.provider.http = fake
        results = self.provider.search("测试", limit=20)
        self.assertEqual(len(results), 1)
        self.assertEqual(len(fake.calls), 2)

        rest_call, html_call = fake.calls
        # REST 参数保持原始关键词，由 HttpClient/requests 负责编码一次
        self.assertEqual(rest_call["params"]["search"], "测试")
        self.assertEqual(parse_qs(urlsplit(rest_call["url"]).query).get("search"), None)
        # 回退搜索页 URL 单次编码，不出现 %25 / 二次编码
        self.assertEqual(html_call["url"], "https://madouqu.com/?s=%E6%B5%8B%E8%AF%95")
        self.assertNotIn("%25", html_call["url"])
        self.assertEqual(parse_qs(urlsplit(html_call["url"]).query)["s"], ["测试"])

    # ------------------------------------------------------------------ 请求头
    def test_browser_like_headers_sent_on_requests(self):
        fake = FakeHttp([
            (200, {}, b"[]", "https://madouqu.com/wp-json/wp/v2/posts"),
            (200, {}, b"<html><body></body></html>", "https://madouqu.com/?s=test"),
        ])
        self.provider.http = fake
        self.provider.search("test")
        for call in fake.calls:
            headers = call.get("headers") or {}
            self.assertIn("text/html", headers.get("Accept", ""))
            self.assertIn("zh-CN", headers.get("Accept-Language", ""))
        self.assertIn("Mozilla/5.0", self.Provider.USER_AGENT)
        self.assertIn("KHTML, like Gecko", self.Provider.USER_AGENT)

        fresh = self.Provider(options={})
        try:
            self.assertEqual(
                fresh.http.session.headers.get("User-Agent"), self.Provider.USER_AGENT
            )
        finally:
            fresh.close()

    # ------------------------------------------------------------------ HTML 解析
    def test_search_parses_html_results(self):
        html = (
            "<html><body>"
            '<a href="https://madouqu.com/movie/101.html" title="示例影片一">第一</a>'
            '<a href="/post/202" title="第二部 &amp; 特别版">第二</a>'
            '<a href="https://madouqu.com/category/action" title="分类页">忽略</a>'
            '<a href="https://madouqu.com/movie/101.html" title="重复项">重复</a>'
            '<img data-src="https://img.madouqu.com/cover.jpg" alt="封面">'
            "</body></html>"
        ).encode("utf-8")
        fake = FakeHttp([
            (200, {}, b"[]", "https://madouqu.com/wp-json/wp/v2/posts"),
            (200, {}, html, "https://madouqu.com/?s=%E7%A4%BA%E4%BE%8B"),
        ])
        self.provider.http = fake
        results = self.provider.search("示例", limit=10)
        self.assertEqual([r.id for r in results], ["101", "202"])
        self.assertEqual([r.title for r in results], ["示例影片一", "第二部 & 特别版"])
        self.assertEqual(
            [r.url for r in results],
            ["https://madouqu.com/movie/101.html", "https://madouqu.com/post/202"],
        )
        self.assertTrue(all(r.provider == "madouqu" for r in results))

        # limit 生效
        fake2 = FakeHttp([
            (200, {}, b"[]", "https://madouqu.com/wp-json/wp/v2/posts"),
            (200, {}, html, "https://madouqu.com/?s=%E7%A4%BA%E4%BE%8B"),
        ])
        self.provider.http = fake2
        self.assertEqual([r.id for r in self.provider.search("示例", limit=1)], ["101"])

    def test_search_parses_current_theme_card_html(self):
        """真实站点新版主题：article.resource-card.post-<ID> + /video/<slug>/ + h2 文本/图片 alt。"""
        html = (
            '<html><body><header><h1>搜索：示例</h1><span>2 条结果</span></header>'
            '<div class="resource-grid">'
            '<article class="resource-card post-108260 post type-post category-xb">'
            '<a class="cover-link" href="https://madouqu.com/video/xb9137/" title="新标签页打开">'
            '<img class="mdqn-cover" src="https://img.madouqu.com/thumb1.webp" alt="示例影片一"></a>'
            '<div class="card-body"><div class="card-meta">'
            '<a class="category-label" href="https://madouqu.com/gccm/xb/" title="新标签页打开">分类</a>'
            '</div><h2><a href="https://madouqu.com/video/xb9137/" title="新标签页打开">'
            '示例影片一 &amp; 特别版</a></h2><p class="card-excerpt">简介</p></div></article>'
            '<article class="resource-card post-99597 post type-post category-xb">'
            '<a class="cover-link" href="https://madouqu.com/video/tx1149/" title="新标签页打开">'
            '<img src="https://img.madouqu.com/thumb2.webp" alt="第二部"></a>'
            '<div class="card-body"><h2><a href="https://madouqu.com/video/tx1149/" '
            'title="新标签页打开">第二部 影片</a></h2></div></article>'
            '<a href="https://madouqu.com/video/tag/demo/" title="标签页">标签页</a>'
            "</div></body></html>"
        ).encode("utf-8")
        fake = FakeHttp([
            (200, {}, b"[]", "https://madouqu.com/wp-json/wp/v2/posts"),
            (200, {}, html, "https://madouqu.com/?s=%E7%A4%BA%E4%BE%8B"),
        ])
        self.provider.http = fake
        results = self.provider.search("示例", limit=20)
        self.assertEqual([r.id for r in results], ["108260", "99597"])
        self.assertEqual([r.title for r in results], ["示例影片一 & 特别版", "第二部 影片"])
        self.assertEqual(
            [r.url for r in results],
            ["https://madouqu.com/video/xb9137/", "https://madouqu.com/video/tx1149/"],
        )
        self.assertEqual(results[0].image, "https://img.madouqu.com/thumb1.webp")

        fake_limit = FakeHttp([
            (200, {}, b"[]", "https://madouqu.com/wp-json/wp/v2/posts"),
            (200, {}, html, "https://madouqu.com/?s=%E7%A4%BA%E4%BE%8B"),
        ])
        self.provider.http = fake_limit
        self.assertEqual([r.id for r in self.provider.search("示例", limit=1)], ["108260"])

    # ------------------------------------------------------------------ HTTP 520
    def test_http_520_rest_error_raises_clear_error_without_fallback(self):
        fake = FakeHttp([
            NetworkError("服务端返回异常（HTTP 520）：https://madouqu.com/wp-json/wp/v2/posts"),
        ])
        self.provider.http = fake
        with self.assertRaises(RuntimeError) as ctx:
            self.provider.search("测试")
        message = str(ctx.exception)
        self.assertIn("麻豆趣搜索失败", message)
        self.assertIn("HTTP 520", message)
        self.assertIn("并非搜索无结果", message)
        self.assertEqual(len(fake.calls), 1, "520 后不得继续请求搜索页，避免加重服务端压力")

    def test_http_520_html_fallback_raises_not_empty(self):
        fake = FakeHttp([
            (200, {}, b"[]", "https://madouqu.com/wp-json/wp/v2/posts"),
            NetworkError("服务端返回异常（HTTP 520）：https://madouqu.com/?s=%E6%B5%8B%E8%AF%95"),
        ])
        self.provider.http = fake
        with self.assertRaises(RuntimeError) as ctx:
            self.provider.search("测试")
        message = str(ctx.exception)
        self.assertIn("麻豆趣搜索失败", message)
        self.assertIn("HTTP 520", message)
        self.assertNotIn("未搜索到", message)
        self.assertEqual(len(fake.calls), 2)

    def test_search_with_empty_html_returns_empty_list(self):
        fake = FakeHttp([
            (200, {}, b"[]", "https://madouqu.com/wp-json/wp/v2/posts"),
            (200, {}, b"<html><body>no results</body></html>", "https://madouqu.com/?s=none"),
        ])
        self.provider.http = fake
        self.assertEqual(self.provider.search("none"), [])

    # ------------------------------------------------------------------ 详情页解析（tx6085 固定样本）
    def _fake_fixture_page(self):
        fake = FakeHttp([
            (200, {"Content-Type": "text/html; charset=UTF-8"}, FIXTURE_BYTES, TARGET_URL),
        ])
        self.provider.http = fake
        return fake

    def test_parse_url_recognizes_video_slug_and_wordpress_shortlink(self):
        p = self.provider
        self.assertEqual(p.parse_url(TARGET_URL), "tx6085")
        self.assertEqual(p.parse_url("https://madouqu.com/video/tx6085"), "tx6085")
        self.assertEqual(p.parse_url("https://www.madouqu.com/video/tx6085/"), "tx6085")
        self.assertEqual(p.parse_url("https://madouqu.com/?p=100608"), "100608")
        self.assertIsNone(p.parse_url("https://madouqu.com/video/tag/example/"))
        self.assertEqual(p.parse_url("https://madouqu.com/movie/101.html"), "101")
        self.assertEqual(p.parse_url("https://madouqu.com/archives/202"), "202")
        self.assertTrue(p.supports_url(TARGET_URL))

    def test_fetch_metadata_fixed_sample_fields(self):
        fake = self._fake_fixture_page()
        meta = self.provider.fetch_metadata(TARGET_URL)
        self.assertEqual(len(fake.calls), 1)
        call = fake.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(call["url"], TARGET_URL)
        self.assertNotIn("?p=", call["url"])
        headers = call.get("headers") or {}
        self.assertIn("text/html", headers.get("Accept", ""))
        self.assertIn("zh-CN", headers.get("Accept-Language", ""))

        self.assertEqual(meta.provider, "madouqu")
        self.assertEqual(meta.id, "100608")
        self.assertEqual(meta.number, "tx6085")
        self.assertNotEqual(meta.id, meta.number)
        self.assertEqual(meta.title, EXPECTED_TITLE)
        self.assertEqual(meta.original_title, EXPECTED_TITLE)
        self.assertNotIn("麻豆区", meta.title)
        self.assertEqual(meta.premiered, "2026-11-02")
        self.assertEqual(meta.year, "2026")
        self.assertEqual(meta.actors, ["情深叉喔"])
        self.assertEqual(meta.runtime, 0)
        self.assertEqual(meta.studio, "")
        self.assertEqual(meta.series, "")
        self.assertEqual(meta.detail_url, TARGET_URL)

    def test_fetch_metadata_by_slug_requests_real_detail_page(self):
        fake = self._fake_fixture_page()
        meta = self.provider.fetch_metadata("tx6085")
        self.assertEqual(fake.calls[0]["url"], TARGET_URL)
        self.assertNotIn("?p=", fake.calls[0]["url"])
        self.assertEqual(meta.id, "100608")
        self.assertEqual(meta.number, "tx6085")

    def test_fetch_metadata_numeric_wp_id_uses_rest_then_detail_html(self):
        rest_item = {
            "id": 100608,
            "link": TARGET_URL,
            "title": {"rendered": EXPECTED_TITLE},
            "date": "2026-11-02T14:27:11",
        }
        rest_url = "https://madouqu.com/wp-json/wp/v2/posts/100608"
        fake = FakeHttp([
            (200, {}, json.dumps(rest_item).encode("utf-8"), rest_url),
            (200, {"Content-Type": "text/html; charset=UTF-8"}, FIXTURE_BYTES, TARGET_URL),
        ])
        self.provider.http = fake
        meta = self.provider.fetch_metadata("100608")
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(fake.calls[0]["url"], rest_url)
        self.assertEqual(fake.calls[0]["params"], {"_embed": "1"})
        self.assertEqual(fake.calls[1]["url"], TARGET_URL)
        self.assertNotIn("?p=", fake.calls[1]["url"])
        self.assertEqual(meta.id, "100608")
        self.assertEqual(meta.number, "tx6085")

    def test_title_priority_h1_then_og_then_title_with_suffix_cleanup(self):
        html = (
            '<html><head><title>标签标题 – 麻豆区</title>'
            '<meta property="og:title" content="OG 标题 – 麻豆区"></head><body>'
            '<article class="entry post-1"><header class="entry-header">'
            '<h1>H1 标题</h1></header><div class="entry-content"></div></article>'
            "</body></html>"
        )
        meta = self.provider._metadata_from_html(html, "https://madouqu.com/video/abc/")
        self.assertEqual(meta.title, "H1 标题")

        html_no_h1 = html.replace("<h1>H1 标题</h1>", "")
        meta = self.provider._metadata_from_html(html_no_h1, "https://madouqu.com/video/abc/")
        self.assertEqual(meta.title, "OG 标题")

        html_no_og = html_no_h1.replace(
            '<meta property="og:title" content="OG 标题 – 麻豆区">', ""
        )
        meta = self.provider._metadata_from_html(html_no_og, "https://madouqu.com/video/abc/")
        self.assertEqual(meta.title, "标签标题")

    def test_actors_from_header_or_model_paragraph_ignore_related_cards(self):
        html = (
            "<html><head><title>测试</title></head><body>"
            '<article class="entry post-1"><header class="entry-header"><h1>测试</h1>'
            '<a class="post-tag-label" href="https://madouqu.com/video/tag/actor-a/">演员甲</a>'
            "</header><div class=\"entry-content\">"
            '<p><a title="model；新标签页打开" href="https://madouqu.com/tags">麻豆女郎</a>：'
            '<a href="https://madouqu.com/video/tag/actor-b/">演员乙</a></p></div></article>'
            '<section class="related"><article class="resource-card post-9">'
            '<a class="post-tag-label" href="https://madouqu.com/video/tag/other/">其他演员</a>'
            '<img class="mdqn-cover" src="https://img.madouqu.com/related.webp">'
            "</article></section></body></html>"
        )
        meta = self.provider._metadata_from_html(
            html, "https://madouqu.com/video/test/"
        )
        self.assertEqual(meta.actors, ["演员甲", "演员乙"])
        self.assertNotIn("其他演员", meta.actors)

        body_only = html.replace(
            '<a class="post-tag-label" href="https://madouqu.com/video/tag/actor-a/">演员甲</a>',
            "",
        )
        meta = self.provider._metadata_from_html(
            body_only, "https://madouqu.com/video/test/"
        )
        self.assertEqual(meta.actors, ["演员乙"])

    def test_premiered_falls_back_to_jsonld_when_time_missing(self):
        html = (
            "<html><head><script type=\"application/ld+json\">"
            '{"@context":"https://schema.org","@graph":[{"@type":"WebPage",'
            '"datePublished":"2026-11-02T14:27:11+08:00"}]}'
            "</script></head><body>"
            '<article class="entry post-1"><header class="entry-header"><h1>无时间</h1>'
            "</header></article></body></html>"
        )
        meta = self.provider._metadata_from_html(
            html, "https://madouqu.com/video/notime/"
        )
        self.assertEqual(meta.premiered, "2026-11-02")
        self.assertEqual(meta.year, "2026")

    def test_fixed_sample_plot_empty_and_ignores_promo_and_magnet(self):
        self._fake_fixture_page()
        meta = self.provider.fetch_metadata(TARGET_URL)
        self.assertEqual(meta.plot, "")
        text = meta.plot + " " + json.dumps(meta.extra, ensure_ascii=False)
        for forbidden in ("糖心片名", "麻豆女郎", "下载地址", "Magnet", "magnet:"):
            self.assertNotIn(forbidden, text)

    def test_fixed_sample_poster_excludes_logo_and_related_thumbnails(self):
        self._fake_fixture_page()
        meta = self.provider.fetch_metadata(TARGET_URL)
        self.assertEqual(meta.poster_urls, [EXPECTED_COVER])
        self.assertEqual(meta.fanart_candidates, [])
        joined = " ".join(meta.poster_urls)
        self.assertNotIn("mdqn-logo", joined)
        self.assertNotIn("1776740248", joined)
        self.assertNotIn("-168x112", joined)

    def test_poster_priority_and_img_lazy_attributes(self):
        html = (
            "<html><head>"
            '<meta property="og:image" content="https://img.madouqu.com/og.webp">'
            '<meta name="twitter:image" content="https://img.madouqu.com/tw.webp">'
            "</head><body>"
            '<article class="entry post-1"><header class="entry-header"></header>'
            '<div class="entry-content">'
            '<img class="mdqn-article-lead" src="https://img.madouqu.com/lead.webp">'
            '<img class="mdqn-cover" src="https://img.madouqu.com/related.webp">'
            '<img class="logo" src="https://img.madouqu.com/logo.webp">'
            "</div></article></body></html>"
        )
        meta = self.provider._metadata_from_html(html, "https://madouqu.com/video/p1/")
        self.assertEqual(
            meta.poster_urls,
            [
                "https://img.madouqu.com/og.webp",
                "https://img.madouqu.com/tw.webp",
                "https://img.madouqu.com/lead.webp",
            ],
        )

        for attr in ("data-src", "data-original", "data-lazy-src"):
            lazy_html = (
                '<html><head></head><body><article class="entry post-1">'
                '<div class="entry-content"><img class="mdqn-article-lead" '
                'src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" '
                '%s="https://img.madouqu.com/lazy-%s.webp"></div>'
                "</article></body></html>" % (attr, attr.replace("_", "-"))
            )
            meta = self.provider._metadata_from_html(
                lazy_html, "https://madouqu.com/video/p2/"
            )
            self.assertEqual(
                meta.poster_urls,
                ["https://img.madouqu.com/lazy-%s.webp" % attr.replace("_", "-")],
            )

        srcset_html = (
            '<html><head></head><body><article class="entry post-1">'
            '<div class="entry-content"><img class="mdqn-article-lead" '
            'srcset="https://img.madouqu.com/small.webp 300w, '
            'https://img.madouqu.com/large.webp 1200w"></div>'
            "</article></body></html>"
        )
        meta = self.provider._metadata_from_html(
            srcset_html, "https://madouqu.com/video/p3/"
        )
        self.assertEqual(meta.poster_urls, ["https://img.madouqu.com/large.webp"])

    def test_download_image_uses_referer_and_validates_valid_image(self):
        image_bytes = make_webp_bytes()
        fake = FakeHttp([
            (200, {"Content-Type": "text/html; charset=UTF-8"}, FIXTURE_BYTES, TARGET_URL),
            (200, {
                "Content-Type": "image/webp",
                "Content-Length": str(len(image_bytes)),
            }, image_bytes, EXPECTED_COVER),
        ])
        self.provider.http = fake
        meta = self.provider.fetch_metadata(TARGET_URL)
        info = self.provider.download_image_info(meta.poster_urls[0])
        self.assertEqual(info.status, 200)
        self.assertEqual(info.content_type, "image/webp")
        self.assertEqual(info.data, image_bytes)
        self.assertGreater(len(info.data), 0)

        call = fake.calls[1]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(call["url"], EXPECTED_COVER)
        headers = call.get("headers") or {}
        self.assertEqual(headers.get("Referer"), TARGET_URL)
        self.assertIn("Mozilla/5.0", headers.get("User-Agent", ""))
        self.assertTrue(headers.get("Accept", "").startswith("image/"))

        self.provider.http = FakeHttp([
            (200, {"Content-Type": "image/webp"}, image_bytes, EXPECTED_COVER),
        ])
        self.assertEqual(self.provider.download_image(EXPECTED_COVER), image_bytes)

    def test_download_image_rejects_html_error_page_and_fake_image_type(self):
        self.provider.http = FakeHttp([
            (200, {"Content-Type": "text/html; charset=UTF-8"},
             b"<html><body>error</body></html>", EXPECTED_COVER),
        ])
        with self.assertRaises(ParseError):
            self.provider.download_image(EXPECTED_COVER)

        self.provider.http = FakeHttp([
            (200, {"Content-Type": "image/webp"},
             b"<html><body>not an image</body></html>", EXPECTED_COVER),
        ])
        with self.assertRaises(ParseError):
            self.provider.download_image(EXPECTED_COVER)

        self.provider.http = FakeHttp([
            (403, {"Content-Type": "text/html"}, b"forbidden", EXPECTED_COVER),
        ])
        with self.assertRaises(ProviderError):
            self.provider.download_image(EXPECTED_COVER)

    def test_direct_detail_url_can_be_resolved_and_previewed(self):
        from scrapercraft import pipeline

        fake = self._fake_fixture_page()
        subject_id, meta = pipeline.preview_url(self.provider, TARGET_URL)
        self.assertEqual(subject_id, "tx6085")
        self.assertEqual(meta.id, "100608")
        self.assertEqual(meta.number, "tx6085")
        self.assertEqual(meta.title, EXPECTED_TITLE)
        self.assertEqual(fake.calls[0]["url"], TARGET_URL)

    def test_nfo_uses_wordpress_id_as_uniqueid_not_slug(self):
        self._fake_fixture_page()
        meta = self.provider.fetch_metadata(TARGET_URL)
        root = build_nfo(meta, lockdata=True)
        uniqueids = root.findall("uniqueid")
        self.assertEqual(len(uniqueids), 1)
        self.assertEqual(uniqueids[0].text, "100608")
        self.assertEqual(uniqueids[0].get("type"), "madouqu")
        self.assertEqual(uniqueids[0].get("default"), "true")
        self.assertEqual(root.findtext("title"), EXPECTED_TITLE)
        self.assertEqual(root.findtext("premiered"), "2026-11-02")
        self.assertEqual(root.findtext("website"), TARGET_URL)
        self.assertEqual(
            [node.findtext("name") for node in root.findall("actor")],
            ["情深叉喔"],
        )
        self.assertIsNone(root.find("plot"))
        self.assertIsNone(root.find("runtime"))

    # ------------------------------------------------------------------ 横版主图入库兼容（v1.0.0）
    def test_provider_image_policy_is_scoped_and_global_rule_unchanged(self):
        raw = make_webp_bytes(1920, 1080)
        # 全局默认规则不变：其他数据源的横版 poster 仍被拒绝
        self.assertEqual(images._ROLE_RULES["poster"], (0.4, 1.0, False))
        default_result = images.validate_image_bytes(raw, "poster")
        self.assertFalse(default_result.ok)
        self.assertIn("宽高比", default_result.reason)

        rules = provider_image_role_rules(self.provider)
        self.assertEqual(rules, {"poster": (0.4, 4.0, False)})
        scoped = images.validate_image_bytes(raw, "poster", role_rules=rules)
        self.assertTrue(scoped.ok, scoped.reason)
        self.assertEqual((scoped.width, scoped.height), (1920, 1080))
        # 未声明策略的数据源仍沿用全局规则
        self.assertEqual(provider_image_role_rules(object()), {})

        optional = provider_optional_image_roles(self.provider)
        self.assertEqual(optional, ())
        aliases = provider_image_role_aliases(self.provider)
        self.assertEqual(aliases, {"fanart": "poster", "thumb": "poster"})
        self.assertEqual(
            engine.required_library_assets(self.provider),
            ("movie.nfo", "poster.jpg", "fanart.jpg", "thumb.jpg"),
        )
        self.assertEqual(
            engine.required_library_assets(object()),
            ("movie.nfo", "poster.jpg", "fanart.jpg", "thumb.jpg"),
        )

    def test_get_images_returns_standard_dict_contract(self):
        self._fake_fixture_page()
        result = self.provider.get_images(TARGET_URL)
        self.assertIsInstance(result, dict)
        self.assertEqual(result["poster"], [{"url": EXPECTED_COVER, "role": "poster"}])
        self.assertEqual(result["fanart"], [])

    def test_referer_is_task_scoped_and_concurrency_safe(self):
        url_a = "https://madouqu.com/video/aaa/"
        url_b = "https://madouqu.com/video/bbb/"
        cover_a = "https://img.madouqu.com/a.webp"
        cover_b = "https://img.madouqu.com/b.webp"

        def page(slug, wp_id, title, cover):
            return (
                '<html><head><title>%s – 麻豆区</title>'
                '<link rel="canonical" href="https://madouqu.com/video/%s/">'
                '<meta property="og:image" content="%s"></head><body>'
                '<article class="entry post-%s"><header class="entry-header">'
                '<h1>%s</h1></header><div class="entry-content"></div>'
                "</article></body></html>" % (title, slug, cover, wp_id, title)
            ).encode("utf-8")

        image_bytes = make_webp_bytes(320, 180)
        fake = FakeHttp([
            (200, {"Content-Type": "text/html"}, page("aaa", 11, "作品A", cover_a), url_a),
            (200, {"Content-Type": "text/html"}, page("bbb", 22, "作品B", cover_b), url_b),
            (200, {"Content-Type": "image/webp"}, image_bytes, cover_a),
            (200, {"Content-Type": "image/webp"}, image_bytes, cover_b),
            (200, {"Content-Type": "image/webp"}, image_bytes, cover_a),
        ])
        self.provider.http = fake
        meta_a = self.provider.fetch_metadata(url_a)
        meta_b = self.provider.fetch_metadata(url_b)
        self.provider.download_image_info(meta_a.poster_urls[0])
        self.provider.download_image_info(meta_b.poster_urls[0])
        self.provider.download_image_info(meta_a.poster_urls[0], referer=url_b)

        self.assertEqual((fake.calls[2]["headers"] or {}).get("Referer"), url_a)
        self.assertEqual((fake.calls[3]["headers"] or {}).get("Referer"), url_b)
        self.assertEqual((fake.calls[4]["headers"] or {}).get("Referer"), url_b)

    def test_fixed_sample_organizer_writes_landscape_poster_and_copies_to_fanart_thumb(self):
        from PIL import Image as PILImage

        image_bytes = make_webp_bytes(1920, 1080)
        fake = FakeHttp([
            (200, {"Content-Type": "text/html; charset=UTF-8"}, FIXTURE_BYTES, TARGET_URL),
            (200, {"Content-Type": "image/webp", "Content-Length": str(len(image_bytes))},
             image_bytes, EXPECTED_COVER),
        ])
        self.provider.http = fake
        meta = self.provider.fetch_metadata(TARGET_URL)
        self.assertEqual(meta.title, EXPECTED_TITLE)
        self.assertEqual(meta.actors, ["情深叉喔"])
        self.assertEqual(meta.premiered, "2026-11-02")
        self.assertEqual(meta.plot, "")

        with tempfile.TemporaryDirectory(prefix="madouqu_organize_") as tmp:
            root = Path(tmp)
            src = root / "src"
            out = root / "out"
            src.mkdir()
            out.mkdir()
            video = src / "tx6085-sample.mkv"
            video.write_bytes(b"video-bytes-for-organizer")

            outcome = organize_video(self.provider, meta, video, out)
            self.assertTrue(outcome.ok, outcome.detail)
            target_dir = Path(outcome.target_dir)
            self.assertEqual(outcome.actor, "情深叉喔")
            self.assertEqual(outcome.movie_title, EXPECTED_TITLE)
            files = sorted(p.name for p in target_dir.iterdir())
            self.assertEqual(
                files,
                sorted(["tx6085-sample.mkv", "movie.nfo", "poster.jpg",
                        "fanart.jpg", "thumb.jpg"]),
            )
            self.assertFalse(video.exists(), "原视频应已移动")
            self.assertEqual((target_dir / "tx6085-sample.mkv").read_bytes(),
                             b"video-bytes-for-organizer")

            poster_bytes = (target_dir / "poster.jpg").read_bytes()
            self.assertEqual((target_dir / "fanart.jpg").read_bytes(), poster_bytes,
                             "fanart.jpg 应与 poster.jpg 完全相同")
            self.assertEqual((target_dir / "thumb.jpg").read_bytes(), poster_bytes,
                             "thumb.jpg 应与 poster.jpg 完全相同，不压缩像素")
            for name in ("poster.jpg", "fanart.jpg", "thumb.jpg"):
                with PILImage.open(target_dir / name) as im:
                    self.assertEqual(im.format, "JPEG")
                    self.assertEqual(im.size, (1920, 1080), name)

            nfo_text = (target_dir / "movie.nfo").read_text(encoding="utf-8")
            self.assertIn("<title>%s</title>" % EXPECTED_TITLE, nfo_text)
            self.assertIn("<premiered>2026-11-02</premiered>", nfo_text)
            self.assertIn("<name>情深叉喔</name>", nfo_text)
            self.assertIn('<uniqueid type="madouqu" default="true">100608</uniqueid>', nfo_text)
            self.assertIn("<website>%s</website>" % TARGET_URL, nfo_text)
            self.assertNotIn("<plot>", nfo_text)
            self.assertNotIn("<runtime>", nfo_text)

        # 只下载一次主图；fanart/thumb 由 poster 复用，不再额外请求或伪造其他图片
        image_calls = [c for c in fake.calls if c["url"] == EXPECTED_COVER]
        self.assertEqual(len(image_calls), 1)
        self.assertEqual((image_calls[0].get("headers") or {}).get("Referer"), TARGET_URL)
        self.assertEqual(len(fake.calls), 2)

    def test_write_assets_prefix_mode_also_aliases_fanart_and_thumb_to_poster(self):
        image_bytes = make_webp_bytes(1920, 1080)
        fake = FakeHttp([
            (200, {"Content-Type": "text/html; charset=UTF-8"}, FIXTURE_BYTES, TARGET_URL),
            (200, {"Content-Type": "image/webp"}, image_bytes, EXPECTED_COVER),
        ])
        self.provider.http = fake
        meta = self.provider.fetch_metadata(TARGET_URL)
        with tempfile.TemporaryDirectory(prefix="madouqu_assets_") as tmp:
            result = engine.write_assets(self.provider, meta, tmp)
            folder = Path(tmp)
            poster = folder / (EXPECTED_TITLE + "-poster.jpg")
            fanart = folder / (EXPECTED_TITLE + "-fanart.jpg")
            thumb = folder / (EXPECTED_TITLE + "-thumb.jpg")
            self.assertEqual(result.missing, [])
            self.assertTrue(poster.is_file() and fanart.is_file() and thumb.is_file())
            self.assertEqual(fanart.read_bytes(), poster.read_bytes())
            self.assertEqual(thumb.read_bytes(), poster.read_bytes())


if __name__ == "__main__":
    unittest.main()
