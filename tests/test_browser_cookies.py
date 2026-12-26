# -*- coding: utf-8 -*-
"""一键从本机浏览器读取 Cookie 的离线测试（Windows DPAPI / CNG AES-GCM）。"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft import browser_cookies as bc  # noqa: E402


@unittest.skipUnless(sys.platform == "win32", "仅 Windows 支持 DPAPI / CNG")
class BrowserCookieCryptoTests(unittest.TestCase):
    def test_aes_gcm_nist_vector(self):
        # NIST SP 800-38D: AES-256, key=0^32, IV=0^12, PT=0^16
        key = bytes(32)
        iv = bytes(12)
        cipher = bytes.fromhex("cea7403d4d606b6e074ec5d3baf39d18")
        tag = bytes.fromhex("d0d1c8a799996bf0265b98b5d48ab919")
        blob = b"v10" + iv + cipher + tag
        self.assertEqual(bc._cng_aes_gcm_decrypt(key, blob), bytes(16))

    def test_decrypt_plain_value(self):
        self.assertEqual(bc._decrypt_cookie_value(b"", "plain=1", None), "plain=1")

    def test_decrypt_v10_without_key_returns_empty(self):
        self.assertEqual(bc._decrypt_cookie_value(b"v10" + b"0" * 40, "ignored", None), "")

    def test_decrypt_corrupt_value_returns_empty(self):
        self.assertEqual(bc._decrypt_cookie_value(b"v10short", "ignored", bytes(32)), "")

    def test_decrypt_legacy_dpapi_corrupt_is_safe(self):
        self.assertEqual(bc._decrypt_cookie_value(b"garbage", "", None), "")


class BrowserCookieDbTests(unittest.TestCase):
    def _make_db(self, directory: Path, rows):
        db = directory / "Cookies"
        conn = sqlite3.connect(str(db))
        conn.execute(
            "CREATE TABLE cookies ("
            "host_key TEXT, name TEXT, value TEXT, encrypted_value BLOB, expires_utc INTEGER)"
        )
        now = int((time.time() + bc._CHROME_EPOCH_OFFSET) * 1_000_000)
        for host, name, value, encrypted, expires in rows:
            conn.execute(
                "INSERT INTO cookies VALUES (?, ?, ?, ?, ?)",
                (host, name, value, encrypted, now + expires * 1_000_000),
            )
        conn.commit()
        conn.close()
        return db

    def test_read_cookie_file_filters_domain_and_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = self._make_db(
                Path(tmp),
                [
                    (".javlibrary.com", "clearv2", "tok1", b"", 3600),
                    ("www.javlibrary.com", "cf_clearance", "tok2", b"", 3600),
                    (".javlibrary.com", "expired", "old", b"", -3600),
                    (".example.com", "other", "no", b"", 3600),
                ],
            )
            got = bc._read_cookie_file(db, "javlibrary.com", None)
            self.assertEqual(got, {"clearv2": "tok1", "cf_clearance": "tok2"})

    def test_load_browser_cookies_picks_best_profile_and_builds_ua(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Edge" / "User Data"
            default = root / "Default"
            profile1 = root / "Profile 1"
            (default / "Network").mkdir(parents=True)
            (profile1 / "Network").mkdir(parents=True)
            self._make_db(
                default / "Network",
                [( ".javlibrary.com", "cf_clearance", "old", b"", 3600)],
            )
            self._make_db(
                profile1 / "Network",
                [
                    (".javlibrary.com", "clearv2", "new", b"", 3600),
                    (".javlibrary.com", "cf_clearance", "new2", b"", 3600),
                ],
            )
            with mock.patch.object(bc, "_browser_dirs", return_value=[("Edge", root)]), \
                 mock.patch.object(bc, "_load_aes_key", return_value=None), \
                 mock.patch.object(bc, "_build_user_agent", return_value="EDGE-UA/1.0"):
                bundle = bc.load_browser_cookies("javlibrary.com")
            self.assertEqual(bundle.browser, "Edge")
            self.assertEqual(bundle.profile, "Profile 1")
            self.assertEqual(bundle.user_agent, "EDGE-UA/1.0")
            self.assertIn("clearv2=new", bundle.cookie_header)
            self.assertIn("cf_clearance=new2", bundle.cookie_header)
            self.assertEqual(bundle.count, 2)

    def test_load_browser_cookies_reports_locked_browser(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Chrome" / "User Data"
            profile = root / "Default" / "Network"
            profile.mkdir(parents=True)
            self._make_db(profile, [(".javlibrary.com", "clearv2", "tok", b"", 3600)])
            with mock.patch.object(bc, "_browser_dirs", return_value=[("Chrome", root)]), \
                 mock.patch.object(bc, "_load_aes_key", return_value=None), \
                 mock.patch.object(bc, "_read_cookie_file", side_effect=PermissionError("locked")):
                with self.assertRaises(RuntimeError) as ctx:
                    bc.load_browser_cookies("javlibrary.com")
            msg = str(ctx.exception)
            self.assertIn("Chrome", msg)
            self.assertIn("正在运行并锁定", msg)

    def test_load_browser_cookies_empty_gives_guidance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Empty"
            root.mkdir()
            with mock.patch.object(bc, "_browser_dirs", return_value=[("Edge", root)]):
                with self.assertRaises(RuntimeError) as ctx:
                    bc.load_browser_cookies("javlibrary.com")
            self.assertIn("https://www.javlibrary.com", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
