# -*- coding: utf-8 -*-
"""v0.9.5 可选 Emby 联动测试（仅 HTTP API、失败隔离、不访问 Emby 数据库）。"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from emby_scraper import pipeline  # noqa: E402
from emby_scraper.config import EmbySettings  # noqa: E402
from emby_scraper.integrations import emby as emby_mod  # noqa: E402
from emby_scraper.integrations.emby import EmbyClient, refresh_after_success  # noqa: E402


class FakeHttp:
    def __init__(self, result=(200, {}, b"{}", ""), exc=None):
        self.result = result
        self.exc = exc
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, "kwargs": kwargs})
        if self.exc is not None:
            raise self.exc
        if callable(self.result):
            return self.result(method, url, kwargs)
        return self.result


def make_settings(**kw):
    base = dict(enabled=True, url="http://192.168.1.20:8096/", api_key="SECRET_EMBY_KEY",
                refresh_on_success=True, timeout=5.0)
    base.update(kw)
    return EmbySettings(**base).normalized()


class EmbyClientTests(unittest.TestCase):
    def test_check_connection_uses_header_not_url(self):
        http = FakeHttp((200, {"Content-Type": "application/json"}, b'{"ServerName":"x"}', ""))
        client = EmbyClient(make_settings(), http=http)
        res = client.check_connection()
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], 200)
        self.assertIsInstance(res["elapsed_ms"], int)
        call = http.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(call["url"], "http://192.168.1.20:8096/System/Info")
        self.assertNotIn("SECRET_EMBY_KEY", call["url"])
        self.assertNotIn("api_key", call["url"])
        self.assertEqual(call["kwargs"]["headers"]["X-Emby-Token"], "SECRET_EMBY_KEY")
        self.assertTrue(call["kwargs"]["allow_private"], "局域网 Emby 允许私有地址")
        self.assertEqual(call["kwargs"]["timeout"], 5.0)

    def test_refresh_library_post_when_enabled(self):
        http = FakeHttp((204, {}, b"", ""))
        client = EmbyClient(make_settings(), http=http)
        res = client.refresh_library()
        self.assertTrue(res["ok"], res)
        call = http.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], "http://192.168.1.20:8096/Library/Refresh")
        self.assertEqual(call["kwargs"]["headers"]["X-Emby-Token"], "SECRET_EMBY_KEY")
        self.assertNotIn("SECRET_EMBY_KEY", call["url"])

    def test_disabled_or_unconfigured_skips_without_request(self):
        http = FakeHttp()
        res = EmbyClient(make_settings(enabled=False), http=http).refresh_library()
        self.assertFalse(res["ok"])
        self.assertTrue(res["skipped"])
        self.assertEqual(http.calls, [])
        http2 = FakeHttp()
        res2 = EmbyClient(make_settings(url=""), http=http2).check_connection()
        self.assertFalse(res2["ok"])
        self.assertIn("地址", res2["detail"])
        res3 = EmbyClient(make_settings(api_key=""), http=http2).check_connection()
        self.assertFalse(res3["ok"])
        self.assertIn("API Key", res3["detail"])
        self.assertEqual(http2.calls, [])

    def test_http_error_and_exception_isolated_and_redacted(self):
        http401 = FakeHttp((401, {}, b"", ""))
        res = EmbyClient(make_settings(), http=http401).refresh_library()
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], 401)
        self.assertIn("401", res["detail"])

        leaking = RuntimeError("boom api_key=SECRET_EMBY_KEY url=http://x?api_key=SECRET_EMBY_KEY")
        res2 = EmbyClient(make_settings(), http=FakeHttp(exc=leaking)).check_connection()
        self.assertFalse(res2["ok"])
        self.assertNotIn("SECRET_EMBY_KEY", res2["detail"])
        self.assertNotIn("SECRET_EMBY_KEY", json.dumps(res2, ensure_ascii=False))

        res3 = EmbyClient(make_settings(timeout=2.0), http=FakeHttp((500, {}, b"", ""))).check_connection()
        self.assertFalse(res3["ok"])
        self.assertEqual(res3["status"], 500)

    def test_refresh_after_success_checks_flags_and_isolates_errors(self):
        skipped1 = refresh_after_success(make_settings(enabled=False))
        self.assertTrue(skipped1.get("skipped"))
        skipped2 = refresh_after_success(make_settings(refresh_on_success=False))
        self.assertTrue(skipped2.get("skipped"))
        logs = []
        with mock.patch.object(emby_mod, "EmbyClient") as cls:
            inst = cls.return_value
            inst.settings = make_settings()
            inst.refresh_library.return_value = {"ok": True, "elapsed_ms": 12}
            res = refresh_after_success(make_settings(), log=logs.append)
        self.assertTrue(res["ok"])
        self.assertTrue(any("Emby 媒体库刷新已触发" in line for line in logs))
        logs2 = []
        with mock.patch.object(emby_mod, "EmbyClient") as cls:
            inst = cls.return_value
            inst.settings = make_settings()
            inst.refresh_library.return_value = {"ok": False, "status": 502, "detail": "HTTP 502"}
            res2 = refresh_after_success(make_settings(), log=logs2.append)
        self.assertFalse(res2["ok"])
        self.assertTrue(any("刷新失败" in line and "不影响刮削" in line for line in logs2))
        with mock.patch.object(emby_mod, "EmbyClient", side_effect=RuntimeError("初始化失败")):
            res3 = refresh_after_success(make_settings())
        self.assertFalse(res3["ok"])
        self.assertIn("初始化失败", res3["detail"])

    def test_no_database_access_in_emby_integration(self):
        src = (BASE / "emby_scraper" / "integrations" / "emby.py").read_text(encoding="utf-8")
        for forbidden in ("sqlite3", "TaskStore", "tasks.db", ".database", "execute("):
            self.assertNotIn(forbidden, src, "Emby 集成不得访问任何数据库：%s" % forbidden)
        init_src = (BASE / "emby_scraper" / "integrations" / "__init__.py").read_text(encoding="utf-8")
        self.assertNotIn("database", init_src)

    def test_pipeline_notify_emby_reads_config_and_isolated(self):
        root = Path(tempfile.mkdtemp(prefix="mdc_v095_emby_"))
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        cfg_path = root / "config.json"
        cfg_path.write_text(json.dumps({
            "emby": {"enabled": True, "url": "http://192.168.1.20:8096",
                     "api_key": "SECRET_KEY", "refresh_on_success": True, "timeout": 5}
        }), encoding="utf-8")
        logs = []
        with mock.patch("emby_scraper.paths.config_path", return_value=cfg_path), \
                mock.patch.object(emby_mod.EmbyClient, "refresh_library",
                                  return_value={"ok": True, "elapsed_ms": 7}):
            pipeline._notify_emby(lambda ev: logs.append(ev.get("message", "")))
        self.assertTrue(any("Emby 媒体库刷新已触发" in line for line in logs), logs)
        for line in logs:
            self.assertNotIn("SECRET_KEY", line)
        # 刷新失败仅记录日志，不抛异常
        logs2 = []
        with mock.patch("emby_scraper.paths.config_path", return_value=cfg_path), \
                mock.patch.object(emby_mod.EmbyClient, "refresh_library",
                                  return_value={"ok": False, "detail": "HTTP 500"}):
            pipeline._notify_emby(lambda ev: logs2.append(ev.get("message", "")))
        self.assertTrue(any("刷新失败" in line for line in logs2))
        # 配置不存在/损坏时静默跳过
        with mock.patch("emby_scraper.paths.config_path", return_value=root / "missing.json"):
            self.assertIsNone(pipeline._notify_emby(None))


if __name__ == "__main__":
    unittest.main()
