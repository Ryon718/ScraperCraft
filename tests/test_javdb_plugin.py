# -*- coding: utf-8 -*-
"""JAVDB 外置插件离线测试：页面结构解析、挑战页识别、Cookie 与内网 FlareSolverr。"""

from __future__ import annotations

import importlib.util
import json
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
PLUGIN = ROOT / "dist" / "providers" / "javdb.py"

DETAIL_HTML = """<!DOCTYPE html>
<html><head><title> HALT-097 【個撮】 フェラなら撮らしてくれた！14 | JavDB 成人影片數據庫 </title>
<script src='/cdn-cgi/challenge-platform/scripts/jsd/main.js?ray=abc'></script>
</head><body>
<h2 class="title is-4">
  <strong>HALT-097 </strong>
  <strong class="current-title">【個撮】 フェラなら撮らしてくれた！14 あ～んぐり口内射精9人 </strong>
</h2>
<div class="column-video-cover"><img data-original="https://c0.jdbstatic.com/covers/gz/GZqVPm.jpg"></div>
<nav class="panel movie-panel-info">
  <div class="panel-block first-block">
    <strong>番號:</strong>
    <span class="value"><a href="/video_codes/HALT">HALT</a>-097</span>
    <a class="button is-white copy-to-clipboard"><span class="icon is-small"><i class="icon-copy"></i></span></a>
  </div>
  <div class="panel-block"><strong>日期:</strong><span class="value">2026-11-17</span></div>
  <div class="panel-block"><strong>時長:</strong><span class="value">117 分鍾</span></div>
  <div class="panel-block"><strong>導演:</strong><span class="value"><a href="/directors/eBDR">HALENTINO</a></span></div>
  <div class="panel-block"><strong>片商:</strong><span class="value"><a href="/makers/ZpeA">HALENTINO/妄想族</a></span></div>
  <div class="panel-block"><strong>系列:</strong><span class="value"><a href="/series/8gwE">【個撮】 フェラなら撮らしてくれた！</a></span></div>
  <div class="panel-block">
    <strong>評分:</strong>
    <span class="value"><span class="score-stars"><i class="icon-star"></i></span>&nbsp;4.0分, 由15人評價</span>
  </div>
  <div class="panel-block"><strong>類別:</strong><span class="value"><a href="/tags?c2=44">姐姐</a>,&nbsp;<a href="/tags?c3=49">內衣</a></span></div>
  <div class="panel-block"><strong>演員:</strong><span class="value"><a class="actor-female" href="/actors/Jp0d">冬愛ことね</a>, <a class="actor-female" href="/actors/ZXy46">北野未奈</a></span></div>
</nav>
<div class="preview-images"><a href="https://c0.jdbstatic.com/samples/gz/GZqVPm_l_0.jpg"><img src="https://c0.jdbstatic.com/samples/gz/GZqVPm_l_0.jpg"></a></div>
</body></html>"""

CHALLENGE_HTML = (
    "<html><head><title>Just a moment...</title></head>"
    "<body><script src='/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1'></script>"
    "<div class='challenge-form'></div></body></html>"
)

LOGIN_HTML = "<html><head><title> 登入 | JavDB 成人影片數據庫 </title></head><body></body></html>"


def load_plugin():
    if not PLUGIN.is_file():
        raise unittest.SkipTest("JAVDB 插件不存在")
    spec = importlib.util.spec_from_file_location("javdb_test_module", PLUGIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class JavDBPluginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load_plugin()

    def _provider(self, **options):
        return self.m.JavDBProvider(options=options)

    def test_schema_cookie_and_direct_url(self):
        schema = {o["name"]: o for o in self.m.JavDBProvider.options_schema}
        self.assertIn("cookie", schema)
        self.assertEqual(schema["cookie"]["type"], "password")
        self.assertTrue(self.m.JavDBProvider.supports_direct_url)

    def test_normal_page_not_treated_as_challenge(self):
        self.assertFalse(self.m.JavDBProvider._is_challenge(DETAIL_HTML))
        self.assertTrue(self.m.JavDBProvider._is_challenge(CHALLENGE_HTML))

    def test_extract_title_number_and_blocks(self):
        title, number = self.m.JavDBProvider._extract_title_number(DETAIL_HTML)
        self.assertEqual(number, "HALT-097")
        self.assertIn("フェラなら撮らしてくれた", title)
        self.assertNotIn("HALT-097", title)
        blocks = dict((k, self.m.clean_text(v)) for k, _, v in self.m.JavDBProvider._extract_blocks(DETAIL_HTML))
        self.assertEqual(len(blocks), 9)
        self.assertIn("2026-11-17", blocks["日期"])
        self.assertIn("4.0分", blocks["評分"])
        self.assertIn("冬愛ことね", blocks["演員"])

    def test_fetch_metadata_full_fields(self):
        p = self._provider()
        p._get_page = lambda url, referer=None: (DETAIL_HTML, "https://javdb.com/v/GZqVPm")
        meta = p.fetch_metadata("GZqVPm")
        self.assertEqual(meta.number, "HALT-097")
        self.assertEqual(meta.premiered, "2026-11-17")
        self.assertEqual(meta.year, 2026)
        self.assertEqual(meta.runtime, 117)
        self.assertEqual(meta.rating, 8.0)
        self.assertEqual(meta.studio, "HALENTINO/妄想族")
        self.assertEqual(meta.series, "【個撮】 フェラなら撮らしてくれた！")
        self.assertEqual(meta.actors, ["冬愛ことね", "北野未奈"])
        self.assertEqual(meta.genres, ["姐姐", "內衣"])
        self.assertTrue(meta.poster_urls)
        self.assertTrue(meta.fanart_candidates)

    def test_login_page_gives_cookie_hint(self):
        p = self._provider()
        p._get_page = lambda url, referer=None: (LOGIN_HTML, "https://javdb.com/login")
        with self.assertRaises(RuntimeError) as ctx:
            p.search("ABP-031")
        self.assertIn("Cookie", str(ctx.exception))
        with self.assertRaises(RuntimeError) as ctx:
            p.fetch_metadata("GZqVPm")
        self.assertIn("Cookie", str(ctx.exception))

    def test_cookie_header_sent_on_pages_and_images(self):
        captured = []

        def fake_request(method, url, headers=None, **kwargs):
            captured.append((url, dict(headers or {})))
            if method == "GET" and url.endswith(".jpg"):
                png = b"\x89PNG\r\n\x1a\n" + struct.pack(">II", 16, 24) + b"\x00" * 8
                return 200, {"Content-Type": "image/png"}, png, url
            return 200, {"Content-Type": "text/html"}, DETAIL_HTML.encode("utf-8"), url

        p = self._provider(cookie="Cookie: session=abc123; remember=1", request_interval=0)
        self.assertEqual(p.cookie, "session=abc123; remember=1")
        p.http.request = fake_request
        p._get_page("https://javdb.com/v/GZqVPm")
        p.download_image("https://c0.jdbstatic.com/covers/gz/GZqVPm.jpg")
        self.assertEqual(len(captured), 2)
        for _url, headers in captured:
            self.assertEqual(headers.get("Cookie"), "session=abc123; remember=1")

    def test_flaresolverr_private_endpoint_allowed(self):
        p = self._provider(flaresolverr_url="http://192.168.3.28:8191", use_flaresolverr=True)
        self.assertTrue(p._flare_http.allow_private)
        self.assertFalse(p.http.allow_private)
        calls = []

        def fake_flare(method, url, headers=None, data=None, **kwargs):
            calls.append((url, json.loads(data.decode("utf-8"))))
            body = json.dumps({"status": "ok", "solution": {"response": DETAIL_HTML, "url": "https://javdb.com/"}}).encode("utf-8")
            return 200, {"Content-Type": "application/json"}, body, url

        p._flare_http.request = fake_flare
        page, final = p._flare_get("https://javdb.com/")
        self.assertIn("HALT-097", page)
        self.assertEqual(final, "https://javdb.com/")
        self.assertEqual(calls[-1][0], "http://192.168.3.28:8191/v1")

    def test_parse_url(self):
        p = self._provider()
        self.assertEqual(p.parse_url("https://javdb.com/v/GZqVPm"), "GZqVPm")
        self.assertIsNone(p.parse_url("https://example.com/v/GZqVPm"))


if __name__ == "__main__":
    unittest.main()
