# -*- coding: utf-8 -*-
"""FlareSolverr 客户端与 JAVLibrary 插件接入的离线测试。"""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scrapercraft import flaresolverr as fs  # noqa: E402

PLUGIN = ROOT / "dist" / "providers" / "javlibrary.py"


def load_plugin():
    spec = importlib.util.spec_from_file_location("javlibrary_fs_test", PLUGIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FlareSolverrClientTests(unittest.TestCase):
    def test_normalize_endpoint(self):
        self.assertEqual(fs.normalize_endpoint(""), fs.DEFAULT_ENDPOINT)
        self.assertEqual(
            fs.normalize_endpoint("http://localhost:8191/v1"),
            "http://127.0.0.1:8191/v1",
        )
        self.assertEqual(
            fs.normalize_endpoint("http://127.0.0.1:8192"),
            "http://127.0.0.1:8192/v1",
        )
        with self.assertRaises(fs.FlareSolverrError):
            fs.normalize_endpoint("https://example.com/v1")
        with self.assertRaises(fs.FlareSolverrError):
            fs.normalize_endpoint("ftp://127.0.0.1/v1")

    def test_request_get_parses_solution(self):
        solution = {
            "status": "ok",
            "solution": {
                "url": "https://www.javlibrary.com/cn/vl_searchbyid.php?keyword=ABP-031",
                "status": 200,
                "headers": {"content-type": "text/html"},
                "response": "<html><body>ABP-031</body></html>",
                "cookies": [
                    {"name": "clearv2", "value": "abc"},
                    {"name": "cf_clearance", "value": "def"},
                ],
                "userAgent": "Mozilla/5.0 FlareSolverr-Firefox",
                "turnstile_token": "tok",
            },
        }
        http = mock.Mock()
        http.request.return_value = (200, {}, json.dumps(solution).encode("utf-8"), "")
        client = fs.FlareSolverrClient("http://127.0.0.1:8191/v1", http=http)
        result = client.request_get("https://www.javlibrary.com/cn/", session="s1")
        self.assertEqual(result.status, 200)
        self.assertIn("ABP-031", result.body)
        self.assertEqual(result.user_agent, "Mozilla/5.0 FlareSolverr-Firefox")
        self.assertEqual(result.cookie_header, "clearv2=abc; cf_clearance=def")
        self.assertEqual(result.turnstile_token, "tok")
        self.assertFalse(result.is_challenge)
        payload = http.request.call_args.kwargs["json_body"]
        self.assertEqual(payload["cmd"], "request.get")
        self.assertEqual(payload["session"], "s1")

    def test_challenge_detection(self):
        self.assertTrue(fs.FlareSolverrResult(body="<title>Just a moment...</title>").is_challenge)
        self.assertTrue(fs.FlareSolverrResult(body="<div class='cf-turnstile'></div>").is_challenge)
        self.assertFalse(fs.FlareSolverrResult(body="<div>normal page</div>").is_challenge)

    def test_connection_error_gives_setup_hint(self):
        http = mock.Mock()
        http.request.side_effect = RuntimeError("Connection refused")
        client = fs.FlareSolverrClient(http=http)
        with self.assertRaises(fs.FlareSolverrError) as ctx:
            client.request_get("https://www.javlibrary.com/cn/")
        self.assertIn("127.0.0.1:8191", str(ctx.exception))
        self.assertIn("FlareSolverr", str(ctx.exception))

    def test_status_error(self):
        raw = json.dumps({"status": "error", "message": "Challenge not detected"}).encode("utf-8")
        http = mock.Mock()
        http.request.return_value = (200, {}, raw, "")
        client = fs.FlareSolverrClient(http=http)
        with self.assertRaises(fs.FlareSolverrError) as ctx:
            client.request_get("https://www.javlibrary.com/cn/")
        self.assertIn("Challenge not detected", str(ctx.exception))


class JavLibraryFlareSolverrIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load_plugin()

    def test_options_schema_has_flaresolverr_url(self):
        schema = {o["name"]: o for o in self.m.JavLibraryProvider.options_schema}
        self.assertIn("flaresolverr_url", schema)
        self.assertEqual(schema["flaresolverr_url"]["default"], "")

    def test_request_uses_flaresolverr_and_syncs_ua_cookie(self):
        p = self.m.JavLibraryProvider(options={"flaresolverr_url": "http://127.0.0.1:8191/v1"})
        client = mock.Mock()
        client.session_create.return_value = None
        client.request_get.return_value = fs.FlareSolverrResult(
            url="https://www.javlibrary.com/cn/vl_searchbyid.php?keyword=ABP-031",
            status=200,
            body="<html><body>ABP-031 真实页面</body></html>",
            cookies=[{"name": "clearv2", "value": "x1"}],
            user_agent="FlareSolverr-UA/3.0",
        )
        p._flaresolverr = client
        text, headers, final_url = p._request("https://www.javlibrary.com/cn/vl_searchbyid.php?keyword=ABP-031")
        self.assertIn("ABP-031 真实页面", text)
        self.assertIn("clearv2", p._cookie_names())
        self.assertEqual(p.user_agent, "FlareSolverr-UA/3.0")
        self.assertIn("ABP-031", final_url)

    def test_challenge_response_raises_actionable_error(self):
        p = self.m.JavLibraryProvider(options={"flaresolverr_url": "http://127.0.0.1:8191/v1"})
        client = mock.Mock()
        client.request_get.return_value = fs.FlareSolverrResult(
            status=403, body="<title>Just a moment...</title>"
        )
        p._flaresolverr = client
        p._flaresolverr_session_ready = True
        with self.assertRaises(RuntimeError) as ctx:
            p._request("https://www.javlibrary.com/cn/")
        self.assertIn("Cloudflare", str(ctx.exception))
        self.assertIn("JavBus + FANZA", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
