# -*- coding: utf-8 -*-
"""v0.9.5 日志轮转 / 全链路脱敏 / SSRF 防护（豆瓣入口） / 数据库备份恢复测试。"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from emby_scraper import database  # noqa: E402
from emby_scraper.config import AppConfig, EmbySettings  # noqa: E402
from emby_scraper.errors import AccessDeniedError, ProviderError, UnsafeUrlError  # noqa: E402
from emby_scraper.http_client import safe_url  # noqa: E402
from emby_scraper.log_utils import (  # noqa: E402
    list_log_files,
    log_line,
    redact,
    redact_provider_options,
    setup_logging,
)
from emby_scraper.providers.douban import DoubanClient  # noqa: E402
from emby_scraper.taskstore import TaskStore  # noqa: E402


class FakeResponse:
    def __init__(self, status_code=200, url="https://movie.douban.com/", headers=None, data=None):
        self.status_code = status_code
        self.url = url
        self.headers = headers or {}
        self._data = data if data is not None else {}
        self.closed = False

    def json(self):
        return self._data

    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append({"url": url, "kwargs": kwargs})
        if not self.responses:
            raise AssertionError("不应发出网络请求")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class RedactTests(unittest.TestCase):
    def test_redact_removes_all_common_secret_forms(self):
        secrets = ["SECRET_A1", "SECRET_B2", "SECRET_C3", "SECRET_D4", "SECRET_E5", "SECRET_F6"]
        samples = [
            "GET https://api.test/x?api_key=SECRET_A1&lang=zh",
            '{"api_key": "SECRET_B2", "language": "zh-CN"}',
            "Authorization: Bearer SECRET_C3",
            "Cookie: session=SECRET_D4; csrftoken=SECRET_D4",
            "X-Emby-Token: SECRET_E5",
            "password=SECRET_F6&access_token=SECRET_F6 secret=SECRET_F6",
            "Set-Cookie: sid=SECRET_D4; Path=/; HttpOnly",
            "https://api.test/x?access_token=SECRET_F6#frag",
        ]
        for text in samples:
            out = redact(text)
            for secret in secrets:
                self.assertNotIn(secret, out, "未脱敏：%r -> %r" % (text, out))
            self.assertIn("***", out)
        # 非敏感内容保留
        self.assertEqual(redact("普通日志：整理成功 3 部影片"), "普通日志：整理成功 3 部影片")
        self.assertIn("语言 zh-CN", redact('语言 zh-CN "api_key": "SECRET_B2"'))

    def test_redact_provider_options_hides_only_sensitive_keys(self):
        opts = {"api_key": "SECRET_KEY", "access_token": "SECRET_TOK", "language": "zh-CN",
                "include_adult": False, "nested": {"password": "SECRET_PW", "timeout": 5},
                "cookie": "SECRET_COOKIE", "tmdb_api_key": "SECRET_T2"}
        safe = redact_provider_options(opts)
        joined = str(safe)
        for secret in ("SECRET_KEY", "SECRET_TOK", "SECRET_PW", "SECRET_COOKIE", "SECRET_T2"):
            self.assertNotIn(secret, joined)
        self.assertEqual(safe["language"], "zh-CN")
        self.assertFalse(safe["include_adult"])
        self.assertEqual(safe["api_key"], "***")
        self.assertEqual(safe["nested"]["timeout"], 5)
        self.assertEqual(safe["nested"]["password"], "***")


class RotatingLogTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="mdc_v095_log_"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.addCleanup(lambda: setup_logging(None))

    def test_setup_logging_rotates_and_redacts(self):
        logs = self.root / "logs"
        logger = setup_logging(logs, level="INFO", max_bytes=400, backup_count=2)
        self.assertEqual(len(logger.handlers), 1)
        for i in range(80):
            log_line("INFO", "第%02d行 api_key=SECRET_ROT Cookie: sid=SECRET_CK %s" % (i, "填充" * 25))
        for h in logger.handlers:
            h.flush()
        files = sorted(p.name for p in logs.iterdir())
        self.assertIn("scraper.log", files)
        self.assertIn("scraper.log.1", files, "达到大小上限后应轮转出 scraper.log.1")
        self.assertLessEqual(len(files), 3, "backup_count=2 时最多保留 1+2 个文件：%s" % files)
        for name in files:
            text = (logs / name).read_text(encoding="utf-8")
            self.assertNotIn("SECRET_ROT", text)
            self.assertNotIn("SECRET_CK", text)
            self.assertIn("***", text)
        self.assertEqual(len(logger.handlers), 1, "重复初始化不应叠加处理器")
        listed = [p.name for p in list_log_files(logs)]
        self.assertIn("scraper.log", listed)

    def test_log_line_accepts_legacy_daily_log_name_in_listing(self):
        logs = self.root / "logs2"
        logs.mkdir()
        (logs / "scraper_20260101.log").write_text("legacy", encoding="utf-8")
        names = [p.name for p in list_log_files(logs)]
        self.assertEqual(names, ["scraper_20260101.log"])


class SsrfAndDoubanGuardTests(unittest.TestCase):
    def test_safe_url_blocks_private_and_non_http(self):
        bad = [
            "http://127.0.0.1/x", "http://localhost/x", "http://[::1]/x",
            "http://10.0.0.5/x", "http://172.16.0.1/x", "http://192.168.1.10/x",
            "http://169.254.169.254/latest/meta-data", "http://0.0.0.0/x",
            "file:///C:/Windows/win.ini", "ftp://example.com/a",
            "http://user:pass@example.com/x", "http://example.com/a b",
            "", None,
        ]
        for url in bad:
            with self.assertRaises(UnsafeUrlError, msg=str(url)):
                safe_url(url)
        self.assertEqual(safe_url("https://movie.douban.com/subject/1291561/"),
                         "https://movie.douban.com/subject/1291561/")

    def test_douban_client_rejects_unsafe_url_before_network(self):
        sess = FakeSession([])
        client = DoubanClient(interval=0.3, session=sess)
        with self.assertRaises(ProviderError):
            client._request("http://127.0.0.1:8080/secret")
        self.assertEqual(sess.calls, [])

    def test_douban_client_rejects_redirect_to_private_address(self):
        sess = FakeSession([FakeResponse(status_code=302, headers={"Location": "http://127.0.0.1/secret"},
                                         url="https://movie.douban.com/j/subject_suggest")])
        client = DoubanClient(interval=0.3, session=sess)
        with self.assertRaises(AccessDeniedError):
            client._request("https://movie.douban.com/j/subject_suggest")

    def test_douban_client_normal_request_still_works(self):
        sess = FakeSession([FakeResponse(data={"ok": True}, url="https://movie.douban.com/j/subject_suggest")])
        client = DoubanClient(interval=0.3, session=sess)
        resp = client._request("https://movie.douban.com/j/subject_suggest")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(sess.calls[0]["url"], "https://movie.douban.com/j/subject_suggest")


class BackupRestoreTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="mdc_v095_bak_"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.store = TaskStore(self.root / "tasks.db")
        self.addCleanup(self.store.close)

    def test_backup_now_and_restore_from_roundtrip(self):
        self.store.insert_task("D:/src/one.mp4", code="ONE-1")
        self.store.insert_task("D:/src/two.mp4", code="TWO-2")
        bdir = self.store.backup_now("manual")
        self.assertTrue(bdir.is_dir())
        self.assertIn("backup_manual_", bdir.name)
        self.assertTrue((bdir / "tasks.db").is_file())
        self.store.insert_task("D:/src/three.mp4", code="THREE-3")
        self.assertEqual(len(self.store.list_tasks()), 3)
        self.store.restore_from(bdir)
        pre_dirs = [p for p in (self.root / "backups").iterdir() if p.name.startswith("pre_restore_")]
        self.assertEqual(len(pre_dirs), 1, "恢复前应自动备份当前库")
        self.assertEqual(self.store.schema_version(), 4)
        self.assertEqual(sorted(t["code"] for t in self.store.list_tasks()), ["ONE-1", "TWO-2"])
        # 恢复失败不影响原库
        bad = self.root / "bad_backup"
        bad.mkdir()
        (bad / "tasks.db").write_bytes(b"not sqlite")
        with self.assertRaises(Exception):
            self.store.restore_from(bad)
        self.assertEqual(sorted(t["code"] for t in self.store.list_tasks()), ["ONE-1", "TWO-2"])

    def test_config_emby_defaults_and_roundtrip(self):
        cfg = AppConfig.from_dict({"provider": "douban"})
        self.assertFalse(cfg.emby.enabled)
        self.assertFalse(cfg.emby.refresh_on_success)
        self.assertEqual(cfg.emby.url, "")
        cfg.emby = EmbySettings(enabled=True, url="http://192.168.1.5:8096/", api_key="K-123",
                                refresh_on_success=True, timeout=99).normalized()
        data = cfg.to_dict()
        self.assertEqual(data["emby"]["url"], "http://192.168.1.5:8096")
        self.assertEqual(data["emby"]["timeout"], 30.0)
        cfg2 = AppConfig.from_dict(data)
        self.assertTrue(cfg2.emby.enabled)
        self.assertEqual(cfg2.emby.api_key, "K-123")
        self.assertTrue(cfg2.emby.refresh_on_success)
        # 保存为本地明文 JSON（文档需提示风险，不声称加密）
        path = self.root / "config.json"
        self.assertTrue(cfg2.save(path))
        self.assertIn("K-123", path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
