# -*- coding: utf-8 -*-
"""JAVLibrary 外置插件离线测试：Cookie / User-Agent 配置与挑战页识别。"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
PLUGIN = ROOT / "dist" / "providers" / "javlibrary.py"

CHALLENGE_HTML = (
    "<html><head><title>Just a moment...</title></head>"
    "<body><script src='/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1'></script>"
    "</body></html>"
)


def load_plugin():
    if not PLUGIN.is_file():
        raise unittest.SkipTest("JAVLibrary 插件不存在")
    spec = importlib.util.spec_from_file_location("javlibrary_test_module", PLUGIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class JavLibraryCookieTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load_plugin()

    def _provider(self, **options):
        return self.m.JavLibraryProvider(options=options)

    def test_options_schema_has_cookie_and_user_agent(self):
        schema = {o["name"]: o for o in self.m.JavLibraryProvider.options_schema}
        self.assertIn("cookie", schema)
        self.assertIn("user_agent", schema)
        self.assertEqual(schema["cookie"]["type"], "password")
        self.assertEqual(schema["user_agent"]["type"], "text")

    def test_cookie_is_loaded_into_session_and_sent(self):
        p = self._provider(
            cookie="cf_clearance=abc123; __cf_bm=xyz",
            user_agent="UA-TEST/1.0",
        )
        self.assertEqual(p._cookie_names(), {"cf_clearance", "__cf_bm"})
        prepared = p.http.session.prepare_request(
            requests.Request("GET", "https://www.javlibrary.com/cn/")
        )
        cookie_header = prepared.headers.get("Cookie", "")
        self.assertIn("cf_clearance=abc123", cookie_header)
        self.assertIn("__cf_bm=xyz", cookie_header)

    def test_cookie_prefix_and_attributes_are_tolerated(self):
        p = self._provider(
            cookie="Cookie: cf_clearance=v1; path=/; domain=.javlibrary.com; secure; HttpOnly"
        )
        self.assertEqual(p._cookie_names(), {"cf_clearance"})

    def test_empty_cookie_is_safe(self):
        p = self._provider()
        self.assertEqual(p._cookie_names(), set())
        self.assertEqual(p.user_agent, self.m.USER_AGENT)

    def test_request_uses_configured_user_agent(self):
        p = self._provider(user_agent="MY-UA/2.0")
        captured = {}

        def fake_request(method, url, headers=None, **kwargs):
            captured.update(headers or {})
            return (200, {}, b"<html><title>ok</title></html>", url)

        p.http.request = fake_request
        text, _, _ = p._request("https://www.javlibrary.com/cn/")
        self.assertIn("ok", text)
        self.assertEqual(captured.get("User-Agent"), "MY-UA/2.0")

    def test_download_image_uses_configured_user_agent(self):
        p = self._provider(user_agent="IMG-UA/1.0")
        captured = {}

        def fake_request(method, url, headers=None, **kwargs):
            captured.update(headers or {})
            return (200, {"Content-Type": "image/jpeg"}, b"\xff\xd8\xff" + b"0" * 64, url)

        p.http.request = fake_request
        try:
            p.download_image("https://www.javlibrary.com/images/1.jpg")
        except Exception:
            pass  # 只关心请求头，不关心假图是否通过校验
        self.assertEqual(captured.get("User-Agent"), "IMG-UA/1.0")

    def test_challenge_page_error_mentions_cookie(self):
        p = self._provider(cookie="cf_clearance=abc")
        p.http.request = lambda *a, **k: (
            403, {}, CHALLENGE_HTML.encode("utf-8"), "https://www.javlibrary.com/cn/"
        )
        with self.assertRaises(RuntimeError) as ctx:
            p._request("https://www.javlibrary.com/cn/")
        message = str(ctx.exception)
        self.assertIn("cf_clearance", message)
        self.assertIn("Cookie", message)

    def test_http_403_error_mentions_cookie(self):
        p = self._provider()

        def denied(*args, **kwargs):
            raise RuntimeError("访问被拒绝（HTTP 403）：https://www.javlibrary.com/cn/")

        p.http.request = denied
        with self.assertRaises(RuntimeError) as ctx:
            p._request("https://www.javlibrary.com/cn/")
        message = str(ctx.exception)
        self.assertIn("cf_clearance", message)
        self.assertIn("403", message)


if __name__ == "__main__":
    unittest.main()
