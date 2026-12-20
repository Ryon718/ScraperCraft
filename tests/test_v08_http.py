# -*- coding: utf-8 -*-
"""v0.8.0 U2：统一 HTTP 客户端与安全基线测试（离线替身，不访问真实网络）。"""

from __future__ import annotations

import socket
import sys
import unittest
from pathlib import Path
from unittest import mock

import requests

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from emby_scraper.config import NetworkSettings  # noqa: E402
from emby_scraper.errors import (  # noqa: E402
    AccessDeniedError,
    NetworkError,
    NotFoundError,
    ParseError,
    ProviderAuthError,
    ProviderError,
    ProviderTimeoutError,
    RateLimitError,
    UnsafeUrlError,
)
from emby_scraper.http_client import (  # noqa: E402
    MAX_JSON_BYTES,
    USER_AGENT,
    HttpClient,
    redact_secrets,
    safe_url,
)


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None):
        self.status_code = status
        self._body = body if isinstance(body, (bytes, bytearray)) else str(body).encode("utf-8")
        self.headers = dict(headers or {})
        self.closed = False

    def iter_content(self, chunk_size=8192):
        data = bytes(self._body)
        for i in range(0, len(data), chunk_size):
            yield data[i:i + chunk_size]

    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        if self.responses:
            item = self.responses.pop(0)
        else:
            item = FakeResponse(200, b"{}")
        if isinstance(item, Exception):
            raise item
        if callable(item):
            item = item(url, kwargs)
        return item

    def close(self):
        pass


def make_client(responses, **kwargs):
    session = FakeSession(responses)
    sleeps = []
    kwargs.setdefault("retries", 2)
    kwargs.setdefault("backoff", 0.3)
    kwargs.setdefault("sleep", sleeps.append)
    client = HttpClient(session=session, **kwargs)
    return client, session, sleeps


class SafeUrlTests(unittest.TestCase):
    def test_public_http_https_allowed(self):
        for url in ("https://example.com/api/search?q=test",
                    "http://example.com/a/b",
                    "https://api.themoviedb.org/3/search/movie?query=matrix"):
            self.assertEqual(safe_url(url), url)

    def test_rejects_unsafe_schemes_hosts_and_credentials(self):
        bad = [
            "", "   ",
            "file:///C:/Windows/win.ini", "ftp://example.com/file",
            "javascript:alert(1)", "gopher://example.com/", "data:text/plain,hi",
            "http://localhost/x", "http://localhost.:8080/x",
            "http://127.0.0.1:8080/", "http://127.1.2.3/",
            "http://10.0.0.5/", "http://172.16.0.1/", "http://172.31.255.254/",
            "http://192.168.1.1/", "http://169.254.169.254/latest/meta-data",
            "http://100.64.0.1/", "http://[::1]/", "http://[fe80::1]/",
            "http://[fc00::1]/", "http://0.0.0.0/",
            "http://foo.local/a", "http://svc.internal/a", "http://box.lan/a",
            "http://user:pass@example.com/a", "http://example.com/a b",
            "https:///no-host",
        ]
        for url in bad:
            with self.subTest(url=url):
                with self.assertRaises(UnsafeUrlError):
                    safe_url(url)

    def test_dns_resolution_to_private_ip_blocked(self):
        with mock.patch("emby_scraper.http_client.socket.getaddrinfo",
                        return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                                       ("10.10.10.10", 443))]):
            with self.assertRaises(UnsafeUrlError) as ctx:
                safe_url("https://looks-public.example/api")
            self.assertIn("10.10.10.10", str(ctx.exception))

    def test_dns_resolution_to_public_ip_allowed(self):
        with mock.patch("emby_scraper.http_client.socket.getaddrinfo",
                        return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                                       ("93.184.216.34", 443))]):
            self.assertEqual(safe_url("https://looks-public.example/api"),
                             "https://looks-public.example/api")

    def test_dns_failure_defers_to_network_error(self):
        with mock.patch("emby_scraper.http_client.socket.getaddrinfo",
                        side_effect=socket.gaierror("not resolvable")):
            self.assertEqual(safe_url("https://unknown-host.example/api"),
                             "https://unknown-host.example/api")

    def test_allow_private_opt_in_and_localhost_still_blocked(self):
        self.assertEqual(safe_url("http://127.0.0.1:1234/x", allow_private=True),
                         "http://127.0.0.1:1234/x")
        self.assertEqual(safe_url("http://10.0.0.1/x", allow_private=True), "http://10.0.0.1/x")
        with self.assertRaises(UnsafeUrlError):
            safe_url("http://localhost/x", allow_private=True)
        with self.assertRaises(UnsafeUrlError):
            safe_url("ftp://127.0.0.1/x", allow_private=True)


class RedactTests(unittest.TestCase):
    def test_query_parameters_are_masked(self):
        url = ("https://api.test/v3/search?api_key=SECRET123&query=matrix"
               "&access_token=tok-abc&password=pw&session=sid1")
        out = redact_secrets(url)
        self.assertNotIn("SECRET123", out)
        self.assertNotIn("tok-abc", out)
        self.assertNotIn("pw", out.replace("api_key", ""))
        self.assertNotIn("sid1", out)
        self.assertIn("api_key=***", out)
        self.assertIn("query=matrix", out)

    def test_headers_and_bearer_are_masked(self):
        text = ("Authorization: Bearer abc.def.ghi\n"
                "Cookie: bid=xyz123; uid=9\n"
                "Proxy-Authorization: Basic dXNlcjpwYXNz")
        out = redact_secrets(text)
        self.assertNotIn("abc.def.ghi", out)
        self.assertNotIn("xyz123", out)
        self.assertNotIn("dXNlcjpwYXNz", out)
        self.assertIn("***", out)
        self.assertEqual(redact_secrets(None), "")

    def test_explicit_secret_values_are_masked(self):
        out = redact_secrets("request failed with key KEY-XYZ and KEY", ["KEY-XYZ", "KEY"])
        self.assertNotIn("KEY-XYZ", out)
        self.assertIn("***", out)

    def test_normal_text_unchanged(self):
        self.assertEqual(redact_secrets("普通文本 https://example.com/a?q=1"),
                         "普通文本 https://example.com/a?q=1")


class HttpClientTests(unittest.TestCase):
    def test_get_json_params_headers_and_response_closed(self):
        resp = FakeResponse(200, b'{"ok": true}')
        client, session, _ = make_client([resp], timeout=7)
        data = client.get_json("https://api.test/v3/search",
                               params={"query": "x"}, headers={"X-Test": "1"})
        self.assertEqual(data, {"ok": True})
        call = session.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(call["url"], "https://api.test/v3/search")
        self.assertEqual(call["params"], {"query": "x"})
        self.assertEqual(call["headers"]["X-Test"], "1")
        self.assertEqual(call["headers"]["Accept"], "application/json")
        self.assertEqual(call["timeout"], 7.0)
        self.assertIs(call["allow_redirects"], False)
        self.assertTrue(resp.closed)

    def test_size_limit_raises_without_retry(self):
        body = b"x" * 4096
        client, session, sleeps = make_client([FakeResponse(200, body)], max_bytes=2048)
        with self.assertRaises(ProviderError) as ctx:
            client.get_bytes("https://api.test/big")
        self.assertIn("大小上限", str(ctx.exception))
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(sleeps, [])

    def test_timeout_retries_then_success(self):
        client, session, sleeps = make_client([
            requests.Timeout("t1"), requests.Timeout("t2"),
            FakeResponse(200, b'{"ok": 1}'),
        ], retries=2, backoff=0.3)
        result = client.get_json("https://api.test/retry")
        self.assertEqual(result, {"ok": 1})
        self.assertEqual(len(session.calls), 3)
        self.assertEqual(sleeps, [0.3, 0.6])

    def test_timeout_exhausted_raises_provider_timeout_and_redacts(self):
        url = "https://api.test/x?api_key=SECRET-999"
        client, session, _ = make_client([requests.Timeout("t")] * 3, retries=2)
        with self.assertRaises(ProviderTimeoutError) as ctx:
            client.get_json(url)
        self.assertEqual(len(session.calls), 3)
        self.assertNotIn("SECRET-999", str(ctx.exception))
        self.assertIn("***", str(ctx.exception))

    def test_connection_error_retry_then_network_error(self):
        client, session, _ = make_client([requests.ConnectionError("down")] * 2, retries=1)
        with self.assertRaises(NetworkError):
            client.get_bytes("https://api.test/x")
        self.assertEqual(len(session.calls), 2)

    def test_5xx_retry_then_success_and_exhausted(self):
        client, session, _ = make_client([FakeResponse(500, b"err"), FakeResponse(200, b"ok")],
                                         retries=1)
        self.assertEqual(client.get_bytes("https://api.test/a"), b"ok")
        self.assertEqual(len(session.calls), 2)

        client2, session2, _ = make_client([FakeResponse(503, b"err")] * 3, retries=2)
        with self.assertRaises(NetworkError) as ctx:
            client2.get_bytes("https://api.test/a")
        self.assertIn("503", str(ctx.exception))
        self.assertEqual(len(session2.calls), 3)

    def test_429_respects_retry_after_and_maps_when_exhausted(self):
        client, session, sleeps = make_client([
            FakeResponse(429, b"", {"Retry-After": "2"}), FakeResponse(200, b"ok"),
        ], retries=1, backoff=0.1)
        self.assertEqual(client.get_bytes("https://api.test/a"), b"ok")
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(len(sleeps), 1)
        self.assertGreaterEqual(sleeps[0], 2.0)

        client2, session2, _ = make_client([FakeResponse(429, b"")] * 2, retries=1)
        with self.assertRaises(RateLimitError):
            client2.get_bytes("https://api.test/a")
        self.assertEqual(len(session2.calls), 2)

    def test_non_retryable_5xx_520_raises_without_retry(self):
        """HTTP 520 不在可重试状态列表：只请求一次并明确报错（不是空结果）。"""
        client, session, sleeps = make_client([FakeResponse(520, b"bad origin")], retries=2)
        with self.assertRaises(NetworkError) as ctx:
            client.get_bytes("https://api.test/x")
        self.assertIn("520", str(ctx.exception))
        self.assertEqual(len(session.calls), 1, "520 不应无意义重试")
        self.assertEqual(sleeps, [])

    def test_status_mapping_no_retry_on_client_errors(self):
        cases = [
            (401, ProviderAuthError),
            (403, AccessDeniedError),
            (404, NotFoundError),
            (400, ProviderError),
            (304, NetworkError),
        ]
        for status, expected in cases:
            with self.subTest(status=status):
                client, session, sleeps = make_client([FakeResponse(status, b"")], retries=2)
                with self.assertRaises(expected):
                    client.get_bytes("https://api.test/x?api_key=SECRET-XYZ")
                self.assertEqual(len(session.calls), 1, "4xx/304 不应重试")
                self.assertEqual(sleeps, [])

    def test_404_error_redacts_secret_in_url(self):
        client, session, _ = make_client([FakeResponse(404, b"")], retries=0)
        with self.assertRaises(NotFoundError) as ctx:
            client.get_bytes("https://api.test/x?api_key=SECRET-XYZ")
        self.assertNotIn("SECRET-XYZ", str(ctx.exception))
        self.assertIn("***", str(ctx.exception))

    def test_redirects_followed_and_each_hop_validated(self):
        client, session, _ = make_client([
            FakeResponse(302, b"", {"Location": "https://api.test/v2"}),
            FakeResponse(200, b'{"v": 2}'),
        ], retries=0)
        self.assertEqual(client.get_json("https://api.test/v1"), {"v": 2})
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(session.calls[1]["url"], "https://api.test/v2")
        self.assertTrue(all(c["allow_redirects"] is False for c in session.calls))

    def test_redirect_to_private_host_blocked(self):
        client, session, _ = make_client([
            FakeResponse(302, b"", {"Location": "http://127.0.0.1/secret"}),
            FakeResponse(200, b"should-not-happen"),
        ], retries=0)
        with self.assertRaises(UnsafeUrlError):
            client.get_bytes("https://api.test/start")
        self.assertEqual(len(session.calls), 1)
        self.assertEqual(session.calls[0]["url"], "https://api.test/start")

    def test_redirect_loop_limit(self):
        def loop(url, kwargs):
            return FakeResponse(302, b"", {"Location": "https://api.test/loop"})

        client, session, _ = make_client([loop] * 20, retries=0)
        with self.assertRaises(NetworkError) as ctx:
            client.get_bytes("https://api.test/loop")
        self.assertIn("重定向次数过多", str(ctx.exception))
        self.assertEqual(len(session.calls), 6)  # 初次 + 5 次重定向

    def test_redirect_without_location_is_error(self):
        client, session, _ = make_client([FakeResponse(302, b"", {})], retries=0)
        with self.assertRaises(NetworkError):
            client.get_bytes("https://api.test/x")
        self.assertEqual(len(session.calls), 1)

    def test_post_303_switches_to_get_without_body(self):
        client, session, _ = make_client([
            FakeResponse(303, b"", {"Location": "https://api.test/done"}),
            FakeResponse(200, b"ok"),
        ], retries=0)
        status, headers, body, final = client.request("POST", "https://api.test/submit",
                                                      json_body={"a": 1})
        self.assertEqual(status, 200)
        self.assertEqual(body, b"ok")
        self.assertEqual(final, "https://api.test/done")
        self.assertEqual(session.calls[0]["method"], "POST")
        self.assertEqual(session.calls[1]["method"], "GET")
        self.assertIsNone(session.calls[1]["json"])
        self.assertIsNone(session.calls[1]["data"])

    def test_text_decode_utf8_and_gb18030(self):
        client, _, _ = make_client([FakeResponse(200, "中文UTF8".encode("utf-8"))], retries=0)
        self.assertEqual(client.get_text("https://api.test/utf8"), "中文UTF8")
        client2, _, _ = make_client([FakeResponse(200, "中文GBK".encode("gb18030"))], retries=0)
        self.assertEqual(client2.get_text("https://api.test/gbk"), "中文GBK")

    def test_invalid_json_raises_parse_error(self):
        client, _, _ = make_client([FakeResponse(200, b"<html>challenge</html>")], retries=0)
        with self.assertRaises(ParseError):
            client.get_json("https://api.test/page")

    def test_unsafe_url_blocked_before_request(self):
        client, session, _ = make_client([FakeResponse(200, b"{}")], retries=0)
        with self.assertRaises(UnsafeUrlError):
            client.get_json("http://127.0.0.1/admin")
        self.assertEqual(session.calls, [])

    def test_real_session_configuration(self):
        net = NetworkSettings(proxy="http://127.0.0.1:7890", timeout=9)
        client = HttpClient(net)
        try:
            self.assertEqual(client.timeout, 9.0)
            self.assertEqual(client.max_bytes, MAX_JSON_BYTES)
            self.assertEqual(client.session.proxies,
                             {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"})
            self.assertEqual(client.session.headers.get("User-Agent"), USER_AGENT)
            self.assertIn("MadouEmbyScraper", client.session.headers.get("User-Agent", ""))
            with client as ctx:
                self.assertIs(ctx, client)
        finally:
            client.close()


if __name__ == "__main__":
    unittest.main()
