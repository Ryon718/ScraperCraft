# -*- coding: utf-8 -*-
"""本地 JAV & Movie Translator 翻译 API 适配离线测试（本机假 HTTP 服务，不访问外网）。"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import requests

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
for _p in (str(ROOT), str(TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scrapercraft import local_translator_api as lta  # noqa: E402
from scrapercraft import pipeline, translator  # noqa: E402
from scrapercraft.config import (  # noqa: E402
    DEFAULT_TRANSLATOR_API_URL,
    AppConfig,
    TranslationSettings,
)
from scrapercraft.models import Metadata  # noqa: E402
from scrapercraft.nfo import build_nfo  # noqa: E402
from scrapercraft.taskstore import STATUS_SUCCESS, TaskStore  # noqa: E402
from test_v04 import FakeProvider, make_meta as v04_make_meta, sr  # noqa: E402


TEST_KEY = "UNIT-TEST-API-KEY-7f3a9c"


def make_meta(**kwargs):
    base = dict(
        provider="fanza", id="snos00469", number="SNOS-469",
        title="SNOS-469 専属NO.1STYLE 新人AVデビュー",
        original_title="SNOS-469 専属NO.1STYLE 新人AVデビュー",
        plot="彼女は都会の小さなカフェで働いている。\nある日、常連客が店を訪れる。",
        studio="S1 NO.1 STYLE", actors=["深田英美", "三上悠亜"],
        year="2026", premiered="2026-11-17", runtime=120, rating=8.6,
        genres=["単体作品"], tags=["単体作品"],
        external_ids=[{"provider": "fanza", "id": "snos00469"}, {"provider": "javbus", "id": "SNOS-469"}],
    )
    base.update(kwargs)
    return Metadata(**base)


def default_translate(payload):
    title = str(payload.get("title") or "")
    overview = str(payload.get("overview") or "")
    return {
        "title_original": title,
        "title_cn": ("中文标题：" + title) if title else "",
        "overview_original": overview,
        "overview_cn": ("中文简介：" + overview) if overview else "",
        "actors": list(payload.get("actors") or []),
        "studio": str(payload.get("studio") or ""),
        "status": "success",
        "source_lang": "ja" if payload.get("media_type") == "jav" else "en",
        "target_lang": payload.get("target_lang") or "zh-CN",
        "media_type": payload.get("media_type") or "jav",
        "title_status": "translated" if title else "skipped",
        "overview_status": "translated" if overview else "skipped",
        "title_cached": False,
        "overview_cached": False,
        "elapsed_ms": 12.5,
        "error": None,
    }


class FakeState:
    def __init__(self, key=TEST_KEY):
        self.key = key
        self.requests = []
        self.translate_factory = default_translate
        self.force_factory = lambda payload: dict(
            default_translate(payload),
            title_cn=("中文标题（强制重译）：" + str(payload.get("title") or ""))
            if payload.get("title") else "",
            overview_cn=("中文简介（强制重译）：" + str(payload.get("overview") or ""))
            if payload.get("overview") else "",
            title_status="translated",
            overview_status="translated",
        )
        self.fail_status = 0
        self.batch_create_fail = False
        self.batch_pending_polls = 1
        self.batch_payload = None
        self.glossary_items = []
        self.glossary_created = []
        self.lock = threading.Lock()


class FakeHandler(BaseHTTPRequestHandler):
    server_version = "FakeTranslator/1.0"

    @property
    def state(self) -> FakeState:
        return self.server.state  # type: ignore[attr-defined]

    def log_message(self, format, *args):  # noqa: A002
        return

    def _send(self, code, data=None):
        raw = json.dumps(data if data is not None else {}, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except ValueError:
            return {}

    def _record(self, method, body=None):
        with self.state.lock:
            self.state.requests.append({
                "method": method, "path": self.path.split("?", 1)[0],
                "query": self.path.split("?", 1)[1] if "?" in self.path else "",
                "headers": dict(self.headers.items()), "body": body,
            })

    def _auth_ok(self) -> bool:
        return self.headers.get("X-API-Key") == self.state.key

    def do_GET(self):  # noqa: N802
        self._record("GET")
        if not self._auth_ok():
            self._send(401, {"detail": "无效或缺失的 API Key（请在请求头 X-API-Key 中提供）"})
            return
        path = self.path.split("?", 1)[0]
        if path == "/health":
            self._send(200, {"status": "ok", "service": "fake"})
            return
        if path == "/glossary":
            query = ""
            if "?" in self.path:
                from urllib.parse import parse_qs, urlsplit
                query = (parse_qs(urlsplit(self.path).query).get("q") or [""])[0]
            items = list(self.state.glossary_items)
            if query:
                items = [x for x in items if query.casefold() in str(x.get("source_term", "")).casefold()]
            self._send(200, {"version": 1, "total": len(items), "items": items})
            return
        if path.startswith("/translate/batch/"):
            task_id = path.rsplit("/", 1)[-1]
            if task_id != "batch-1":
                self._send(404, {"detail": "not found"})
                return
            with self.state.lock:
                pending = self.state.batch_pending_polls
                if pending > 0:
                    self.state.batch_pending_polls -= 1
            if pending > 0:
                self._send(200, {
                    "task_id": "batch-1", "status": "running", "total": 1, "done": 0,
                    "success": 0, "failed": 0, "pending": 1, "progress": 0.0,
                    "created_at": "2026-12-24T00:00:00", "updated_at": "2026-12-24T00:00:00",
                    "finished_at": None, "error": None, "items": [],
                })
                return
            payload = self.state.batch_payload or {}
            result = self.state.force_factory(payload)
            self._send(200, {
                "task_id": "batch-1", "status": "completed", "total": 1, "done": 1,
                "success": 1, "failed": 0, "pending": 0, "progress": 1.0,
                "created_at": "2026-12-24T00:00:00", "updated_at": "2026-12-24T00:00:01",
                "finished_at": "2026-12-24T00:00:01", "error": None,
                "items": [{"index": 0, "status": "success", "attempts": 1,
                           "result": result, "error": None}],
            })
            return
        self._send(404, {"detail": "not found"})

    def do_POST(self):  # noqa: N802
        body = self._read_json()
        self._record("POST", body)
        if not self._auth_ok():
            self._send(401, {"detail": "无效或缺失的 API Key（请在请求头 X-API-Key 中提供）"})
            return
        if self.state.fail_status:
            self._send(self.state.fail_status, {"detail": "fault injected"})
            return
        path = self.path.split("?", 1)[0]
        if path == "/translate/metadata":
            self._send(200, self.state.translate_factory(body))
            return
        if path == "/translate/batch":
            if self.state.batch_create_fail:
                self._send(500, {"detail": "batch unavailable"})
                return
            self.state.batch_payload = body.get("items", [{}])[0] if isinstance(body.get("items"), list) else {}
            self.state.batch_pending_polls = 1
            self._send(202, {"task_id": "batch-1", "status": "pending", "total": 1})
            return
        if path == "/glossary":
            item = dict(body or {})
            item["id"] = len(self.state.glossary_items) + 1
            item["created_at"] = "2026-12-24T00:00:00"
            item["updated_at"] = "2026-12-24T00:00:00"
            self.state.glossary_items.append(item)
            self.state.glossary_created.append(item)
            self._send(201, item)
            return
        self._send(404, {"detail": "not found"})


class TranslatorApiTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeHandler)
        cls.server.state = FakeState()  # type: ignore[attr-defined]
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.state = self.server.state  # type: ignore[attr-defined]
        self.state.requests.clear()
        self.state.fail_status = 0
        self.state.batch_create_fail = False
        self.state.translate_factory = default_translate
        self.state.glossary_items = []
        self.state.glossary_created = []
        self.state.key = TEST_KEY
        self.state.batch_payload = None
        with lta._GLOSSARY_LOCK:
            lta._GLOSSARY_DONE.clear()

    def settings(self, **kwargs):
        base = dict(
            enabled=True, engine="api", api_url=self.base_url, api_key=TEST_KEY,
            target_language="zh-CN", source_language="auto", scope="title_overview",
            translate_jav=True, translate_western=True, force_retranslate=False,
            timeout=20.0, cache_enabled=False,
        )
        base.update(kwargs)
        return TranslationSettings(**base).normalized()

    def requests_to(self, path, method=None):
        out = []
        for req in self.state.requests:
            if req["path"] != path:
                continue
            if method and req["method"] != method:
                continue
            out.append(req)
        return out


class SettingsAndHelpersTests(unittest.TestCase):
    def test_defaults_and_api_engine_normalization(self):
        default = TranslationSettings().normalized()
        self.assertFalse(default.enabled)
        self.assertEqual(default.engine, "local")
        self.assertEqual(default.api_url, "")
        self.assertEqual(default.scope, "title_overview")
        self.assertEqual(default.source_language, "auto")
        self.assertTrue(default.translate_jav and default.translate_western)
        self.assertFalse(default.force_retranslate)
        self.assertEqual(default.timeout, 120.0)

        api = TranslationSettings(enabled=True, engine="api", timeout=9999, scope="bad").normalized()
        self.assertEqual(api.api_url, DEFAULT_TRANSLATOR_API_URL)
        self.assertEqual(api.scope, "title_overview")
        self.assertEqual(api.timeout, 600.0)
        self.assertEqual(TranslationSettings(engine="api", timeout=1).normalized().timeout, 5.0)
        self.assertEqual(TranslationSettings(engine="api", api_url="http://x:1/").normalized().api_url, "http://x:1")

        raw = api.to_dict()
        for key in ("source_language", "translate_jav", "translate_western", "scope",
                    "force_retranslate", "timeout", "api_key", "api_url"):
            self.assertIn(key, raw)
        self.assertEqual(TranslationSettings.from_dict(raw).to_dict(), raw)

    def test_config_persists_api_key_and_old_config_compatible(self):
        old = AppConfig.from_dict({"translation": {"enabled": True, "engine": "llm", "api_url": "http://a/v1"}})
        self.assertEqual(old.translation.engine, "llm")
        self.assertEqual(old.translation.source_language, "auto")
        self.assertEqual(old.translation.scope, "title_overview")
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.json"
            cfg = AppConfig()
            cfg.translation = TranslationSettings(
                enabled=True, engine="api", api_key="persist-key-123",
                api_url=DEFAULT_TRANSLATOR_API_URL, translate_jav=False,
                translate_western=True, scope="title", force_retranslate=True, timeout=45.0,
            )
            self.assertTrue(cfg.save(path))
            loaded = AppConfig.load(path)
            self.assertEqual(loaded.translation.api_key, "persist-key-123")
            self.assertEqual(loaded.translation.engine, "api")
            self.assertFalse(loaded.translation.translate_jav)
            self.assertEqual(loaded.translation.scope, "title")
            self.assertTrue(loaded.translation.force_retranslate)
            self.assertEqual(loaded.translation.timeout, 45.0)

    def test_metadata_reuses_original_fields_and_new_cn_fields(self):
        meta = make_meta(title="日本語タイトル", original_title="日本語原題", plot="日本語あらすじ")
        self.assertEqual(meta.title_original, "日本語原題")
        self.assertEqual(meta.overview_original, "日本語あらすじ")
        self.assertEqual(meta.title_cn, "")
        self.assertEqual(meta.overview_cn, "")
        self.assertEqual(lta._clean_text(meta.actor_protect_terms), "")

    def test_media_type_detection(self):
        self.assertEqual(lta.detect_media_type(make_meta()), "jav")
        self.assertEqual(lta.detect_media_type(make_meta(provider="javdb", number="ABP-031")), "jav")
        self.assertEqual(lta.detect_media_type(make_meta(provider="madouqu_ext", number="tx6085")), "jav")
        self.assertEqual(lta.detect_media_type(make_meta(
            provider="theporndb_ext", number="", title="Western Title")), "western")
        self.assertEqual(lta.detect_media_type(make_meta(
            provider="plugdemo", number="HEYZO-1234", external_ids=[])), "jav")
        self.assertEqual(lta.detect_media_type(make_meta(
            provider="plugdemo", number="FC2-PPV-1234567", external_ids=[])), "jav")
        self.assertEqual(lta.detect_media_type(make_meta(
            provider="plugdemo", number="", countries=["日本"], external_ids=[])), "jav")
        self.assertEqual(lta.detect_media_type(make_meta(
            provider="douban", number="", title="流浪地球", countries=["中国大陆"], external_ids=[])), "")

    def test_actor_protect_terms_group_aliases(self):
        aliases = {
            "深田英美": "深田えいみ",
            "えいみ": "深田えいみ",
            "深田えいみ": "深田えいみ",
            "別の俳優": "別の俳優2",
        }
        terms = lta.build_actor_protect_terms(["深田英美"], aliases)
        self.assertEqual(terms[:3], ["深田英美", "深田えいみ", "えいみ"])
        self.assertNotIn("別の俳優", terms)
        self.assertNotIn("別の俳優2", terms)
        # 目标标准名本身命中当前演员时也能带回整组别名
        terms2 = lta.build_actor_protect_terms(["深田えいみ"], aliases)
        self.assertEqual(set(terms2[:3]), {"深田英美", "深田えいみ", "えいみ"})
        # 没有别名时至少包含演员原名
        self.assertEqual(lta.build_actor_protect_terms(["演员甲", ""], None), ["演员甲"])

    def test_actor_aliases_from_people_store_group(self):
        class FakeStore:
            def query(self, sql, params=()):
                if "FROM person_aliases" in sql:
                    return [
                        {"person_id": "p1", "alias": "えいみ"},
                        {"person_id": "p1", "alias": "深田英美"},
                    ]
                return [
                    {"person_id": "p1", "name": "深田えいみ", "name_original": "深田えいみ"},
                    {"person_id": "p2", "name": "別の俳優", "name_original": ""},
                ]

        merged = lta.actor_aliases_from_store(FakeStore(), {"手動别名": "深田英美"})
        self.assertEqual(merged["えいみ"], "深田えいみ")
        self.assertEqual(merged["深田英美"], "深田えいみ")
        self.assertEqual(merged["手動别名"], "深田英美")
        terms = lta.build_actor_protect_terms(["深田英美"], merged)
        for name in ("深田英美", "深田えいみ", "えいみ"):
            self.assertIn(name, terms)

        class BrokenStore:
            def query(self, sql, params=()):
                raise RuntimeError("db down")

        self.assertEqual(lta.actor_aliases_from_store(BrokenStore(), {"a": "b"}), {"a": "b"})
        self.assertEqual(lta.actor_aliases_from_store(None, None), {})

    def test_local_endpoint_detection(self):
        self.assertTrue(lta._is_local_endpoint("http://192.168.3.101:8088"))
        self.assertTrue(lta._is_local_endpoint("http://127.0.0.1:8088"))
        self.assertTrue(lta._is_local_endpoint("http://localhost:8088"))
        self.assertFalse(lta._is_local_endpoint("https://api.example.com"))

    def test_jav_number_pattern(self):
        for value in ("SNOS-469", "SSIS-456", "ABP-031", "HEYZO-1234", "T28-123", "FC2-PPV-1234567"):
            self.assertTrue(lta.is_jav_number(value), value)
        for value in ("", "demo1", "2026"):
            self.assertFalse(lta.is_jav_number(value), value)


class ApplyTranslationTests(TranslatorApiTestBase):
    def test_jav_metadata_translation_keeps_original_fields_untouched(self):
        meta = make_meta()
        logs = []
        out = translator.apply_translation(meta, self.settings(), log=logs.append)

        self.assertIsNot(out, meta)
        # 中文译文写入独立字段
        self.assertEqual(out.title_cn, "中文标题：" + meta.original_title)
        self.assertEqual(out.overview_cn, "中文简介：" + meta.plot)
        # 所有原始字段保持不变
        self.assertEqual(out.title, meta.title)
        self.assertEqual(out.original_title, meta.original_title)
        self.assertEqual(out.plot, meta.plot)
        self.assertEqual(out.actors, meta.actors)
        self.assertEqual(out.studio, meta.studio)
        self.assertEqual(out.number, "SNOS-469")
        self.assertEqual(out.original_title, meta.original_title)
        self.assertEqual(out.external_ids, meta.external_ids)
        self.assertEqual(out.premiered, meta.premiered)
        self.assertEqual(meta.title_cn, "")
        self.assertEqual(meta.overview_cn, "")
        self.assertEqual(out.actor_protect_terms[:2], ["深田英美", "三上悠亜"])

        reqs = self.requests_to("/translate/metadata")
        self.assertEqual(len(reqs), 1)
        req = reqs[0]
        self.assertEqual(req["method"], "POST")
        self.assertEqual(req["headers"].get("X-API-Key"), TEST_KEY)
        self.assertEqual(req["body"], {
            "title": meta.original_title,
            "overview": meta.plot,
            "actors": ["深田英美", "三上悠亜"],
            "studio": "S1 NO.1 STYLE",
            "source_lang": "auto",
            "target_lang": "zh-CN",
            "media_type": "jav",
        })
        self.assertTrue(any("本地翻译 API 完成" in x for x in logs))

    def test_western_english_translation_uses_western_media_type(self):
        meta = make_meta(
            provider="theporndb_ext", number="", id="scene-1",
            title="Big Natural Tits Compilation", original_title="Big Natural Tits Compilation",
            plot="A brand new western scene with English description.",
            actors=["Johnny Sins"], studio="Brazzers",
            external_ids=[{"provider": "theporndb_ext", "id": "scene-1"}],
        )
        out = translator.apply_translation(meta, self.settings())
        self.assertEqual(out.title_cn, "中文标题：Big Natural Tits Compilation")
        self.assertTrue(out.overview_cn.startswith("中文简介：A brand new"))
        self.assertEqual(out.title, meta.title)
        self.assertEqual(out.plot, meta.plot)
        self.assertEqual(out.actors, ["Johnny Sins"])
        self.assertEqual(out.studio, "Brazzers")
        body = self.requests_to("/translate/metadata")[0]["body"]
        self.assertEqual(body["media_type"], "western")
        self.assertEqual(body["source_lang"], "auto")
        self.assertEqual(body["studio"], "Brazzers")

    def test_disabled_switch_never_calls_api(self):
        meta = make_meta()
        out = translator.apply_translation(meta, self.settings(enabled=False))
        self.assertEqual(out.title_cn, "")
        self.assertEqual(self.state.requests, [])

        out2 = translator.apply_translation(meta, self.settings(translate_jav=False))
        self.assertEqual(out2.title_cn, "")
        self.assertEqual(self.state.requests, [])

        western = make_meta(provider="theporndb_ext", number="", title="English Title",
                            original_title="English Title", plot="English plot")
        out3 = translator.apply_translation(western, self.settings(translate_western=False))
        self.assertEqual(out3.title_cn, "")
        self.assertEqual(self.state.requests, [])

    def test_other_provider_is_skipped_without_request(self):
        meta = make_meta(provider="douban", number="", title="流浪地球", original_title="流浪地球",
                         plot="中国人拯救地球", actors=["吴京"])
        out = translator.apply_translation(meta, self.settings())
        self.assertEqual(out.title_cn, "")
        self.assertEqual(self.state.requests, [])

    def test_title_only_scope_does_not_send_overview(self):
        meta = make_meta()
        out = translator.apply_translation(meta, self.settings(scope="title"))
        self.assertTrue(out.title_cn.startswith("中文标题："))
        self.assertEqual(out.overview_cn, "")
        self.assertEqual(out.plot, meta.plot)
        body = self.requests_to("/translate/metadata")[0]["body"]
        self.assertEqual(body["overview"], "")
        self.assertEqual(body["title"], meta.original_title)

    def test_no_api_key_skips_without_request(self):
        meta = make_meta()
        logs = []
        out = translator.apply_translation(meta, self.settings(api_key=""), log=logs.append)
        self.assertEqual(out.title_cn, "")
        self.assertEqual(self.state.requests, [])
        self.assertTrue(any("未配置 API Key" in x for x in logs))

    def test_api_401_and_500_fall_back_without_leaking_key(self):
        meta = make_meta()
        wrong_key = "WRONG-SECRET-KEY-AB12"
        logs = []
        out = translator.apply_translation(meta, self.settings(api_key=wrong_key), log=logs.append)
        self.assertEqual(out.title_cn, "")
        self.assertEqual(out.overview_cn, "")
        self.assertEqual(out.title, meta.title)
        self.assertEqual(out.plot, meta.plot)
        joined = "\n".join(logs)
        self.assertIn("鉴权失败", joined)
        self.assertNotIn(wrong_key, joined)

        self.state.requests.clear()
        self.state.fail_status = 500
        logs.clear()
        out2 = translator.apply_translation(meta, self.settings(), log=logs.append)
        self.assertEqual(out2.title_cn, "")
        joined2 = "\n".join(logs)
        self.assertIn("HTTP 500", joined2)
        self.assertNotIn(TEST_KEY, joined2)

    def test_connection_failure_and_timeout_fall_back(self):
        meta = make_meta()
        out = translator.apply_translation(meta, self.settings(api_url="http://127.0.0.1:1"), log=lambda _m: None)
        self.assertEqual(out.title_cn, "")
        self.assertEqual(out.title, meta.title)

        with mock.patch.object(requests.Session, "request", side_effect=requests.exceptions.Timeout("timed out")):
            logs = []
            out2 = translator.apply_translation(meta, self.settings(), log=logs.append)
        self.assertEqual(out2.title_cn, "")
        self.assertTrue(any("超时" in x for x in logs))
        self.assertNotIn(TEST_KEY, "\n".join(logs))

    def test_status_failed_or_field_failed_falls_back(self):
        meta = make_meta()

        def failed(_payload):
            base = default_translate(_payload)
            base.update(status="failed", title_cn="不应该采用的标题", overview_cn="不应该采用的简介",
                        error="model failure")
            return base

        self.state.translate_factory = failed
        out = translator.apply_translation(meta, self.settings())
        self.assertEqual(out.title_cn, "")
        self.assertEqual(out.overview_cn, "")

        def title_failed(payload):
            base = default_translate(payload)
            base.update(title_status="failed", title_cn="坏标题")
            return base

        self.state.translate_factory = title_failed
        out2 = translator.apply_translation(meta, self.settings())
        self.assertEqual(out2.title_cn, "")
        self.assertTrue(out2.overview_cn.startswith("中文简介："))

    def test_identical_or_empty_translation_is_not_accepted(self):
        meta = make_meta()

        def echoed(payload):
            base = default_translate(payload)
            base.update(title_cn=payload.get("title"), overview_cn="")
            return base

        self.state.translate_factory = echoed
        out = translator.apply_translation(meta, self.settings())
        self.assertEqual(out.title_cn, "")
        self.assertEqual(out.overview_cn, "")

    def test_existing_translation_skips_request_unless_forced(self):
        meta = make_meta(title_cn="已有中文标题", overview_cn="已有中文简介")
        logs = []
        out = translator.apply_translation(meta, self.settings(), log=logs.append)
        self.assertEqual(out.title_cn, "已有中文标题")
        self.assertEqual(out.overview_cn, "已有中文简介")
        self.assertEqual(self.state.requests, [])
        self.assertTrue(any("已有中文翻译" in x for x in logs))

    def test_partial_existing_translation_only_requests_missing_field(self):
        meta = make_meta(title_cn="已有中文标题", overview_cn="")
        out = translator.apply_translation(meta, self.settings())
        self.assertEqual(out.title_cn, "已有中文标题")
        self.assertTrue(out.overview_cn.startswith("中文简介："))
        reqs = self.requests_to("/translate/metadata")
        self.assertEqual(len(reqs), 1)
        self.assertEqual(reqs[0]["body"]["title"], "")
        self.assertEqual(reqs[0]["body"]["overview"], meta.plot)

    def test_local_cache_avoids_second_request(self):
        meta = make_meta()
        with tempfile.TemporaryDirectory() as td:
            cache = lta.TranslatorApiCache(Path(td) / "api_cache.sqlite3", enabled=True)
            settings = self.settings(cache_enabled=True)
            out1 = translator.apply_translation(meta, settings, cache=cache)
            self.assertTrue(out1.title_cn.startswith("中文标题："))
            self.assertEqual(len(self.requests_to("/translate/metadata")), 1)
            out2 = translator.apply_translation(make_meta(), settings, cache=cache)
            self.assertEqual(out2.title_cn, out1.title_cn)
            self.assertEqual(len(self.requests_to("/translate/metadata")), 1, "第二次应命中本地缓存")

    def test_force_retranslate_bypasses_cache_and_uses_batch_force(self):
        meta = make_meta()
        with tempfile.TemporaryDirectory() as td:
            cache = lta.TranslatorApiCache(Path(td) / "api_cache.sqlite3", enabled=True)
            settings = self.settings(cache_enabled=True)
            out1 = translator.apply_translation(meta, settings, cache=cache)
            self.assertTrue(out1.title_cn.startswith("中文标题："))
            forced = translator.apply_translation(
                meta, self.settings(cache_enabled=True, force_retranslate=True), cache=cache)
            self.assertEqual(forced.title_cn, "中文标题（强制重译）：" + meta.original_title)
            self.assertEqual(forced.overview_cn, "中文简介（强制重译）：" + meta.plot)
            self.assertEqual(forced.title, meta.title)
            self.assertEqual(forced.plot, meta.plot)
        batch_reqs = self.requests_to("/translate/batch", "POST")
        self.assertEqual(len(batch_reqs), 1)
        self.assertTrue(batch_reqs[0]["body"]["force"])
        self.assertEqual(batch_reqs[0]["body"]["items"][0]["title"], meta.original_title)
        self.assertEqual(len(self.requests_to("/translate/metadata")), 1, "普通请求只应发生首次")

    def test_force_retranslate_falls_back_to_normal_when_batch_fails(self):
        meta = make_meta()
        self.state.batch_create_fail = True
        logs = []
        out = translator.apply_translation(
            meta, self.settings(force_retranslate=True), log=logs.append)
        self.assertTrue(out.title_cn.startswith("中文标题："))
        self.assertTrue(any("强制重译失败" in x for x in logs))
        self.assertEqual(len(self.requests_to("/translate/batch", "POST")), 1)
        self.assertEqual(len(self.requests_to("/translate/metadata")), 1)

    def test_actor_alias_protection_glossary_and_validation(self):
        aliases = {
            "深田英美": "深田えいみ",
            "えいみ": "深田えいみ",
            "深田えいみ": "深田えいみ",
        }
        meta = make_meta(
            title="深田英美とえいみの共演作品",
            original_title="深田英美とえいみの共演作品",
            plot="深田英美とえいみが出演する作品です。",
            actors=["深田英美"],
        )
        out = translator.apply_translation(meta, self.settings(), actor_aliases=aliases)
        self.assertTrue(out.title_cn.startswith("中文标题："))
        self.assertTrue(out.overview_cn.startswith("中文简介："))
        self.assertEqual(set(out.actor_protect_terms[:3]), {"深田英美", "深田えいみ", "えいみ"})
        # 简称别名应通过术语表 keep_original 保护
        created = self.state.glossary_created
        self.assertTrue(created)
        self.assertTrue(all(x["keep_original"] for x in created))
        self.assertTrue(all(x["category"] == "actor" for x in created))
        self.assertTrue(all(x["source_lang"] == "*" for x in created))
        self.assertTrue(all(x["enabled"] for x in created))
        self.assertIn("えいみ", [x["source_term"] for x in created])

        # 若 API 译文丢失演员名，该字段必须回退原文
        def drop_actor(payload):
            base = default_translate(payload)
            base["title_cn"] = "中文标题：共演作品"
            base["overview_cn"] = "中文简介：出演作品。"
            return base

        self.state.translate_factory = drop_actor
        logs = []
        out2 = translator.apply_translation(meta, self.settings(), actor_aliases=aliases, log=logs.append)
        self.assertEqual(out2.title_cn, "")
        self.assertEqual(out2.overview_cn, "")
        self.assertTrue(any("丢失演员保护词" in x for x in logs))

    def test_glossary_existing_entry_is_not_recreated(self):
        self.state.glossary_items = [{
            "id": 7, "source_lang": "*", "target_lang": "zh-CN",
            "source_term": "えいみ", "target_term": "", "category": "actor",
            "priority": 90, "keep_original": True, "enabled": True,
        }]
        meta = make_meta(title="えいみ 主演作品", original_title="えいみ 主演作品",
                         actors=["深田英美"])
        out = translator.apply_translation(
            meta, self.settings(),
            actor_aliases={"深田英美": "深田えいみ", "えいみ": "深田えいみ"})
        self.assertTrue(out.title_cn.startswith("中文标题："))
        self.assertEqual(self.state.glossary_created, [])
        self.assertEqual(len(self.requests_to("/glossary", "GET")), 1)

    def test_number_protection_rejects_translation_that_drops_number(self):
        meta = make_meta(number="SNOS-469", title="SNOS-469 専属NO.1STYLE",
                         original_title="SNOS-469 専属NO.1STYLE")

        def drop_number(payload):
            base = default_translate(payload)
            base["title_cn"] = "中文标题：专属NO.1STYLE"
            return base

        self.state.translate_factory = drop_number
        logs = []
        out = translator.apply_translation(meta, self.settings(), log=logs.append)
        self.assertEqual(out.title_cn, "")
        self.assertEqual(out.number, "SNOS-469")
        self.assertTrue(any("未保留番号" in x for x in logs))

    def test_verify_sample_returns_title_overview_and_health(self):
        info = lta.verify_sample(self.settings())
        self.assertEqual(info["status"], "success")
        self.assertTrue(info["title"].startswith("中文标题："))
        self.assertTrue(info["overview"].startswith("中文简介："))
        self.assertEqual(info["health"].get("status"), "ok")

    def test_model_status_text_for_api_engine(self):
        text = translator.model_status_text(self.settings())
        self.assertIn("本地翻译 API", text)
        self.assertIn("API Key 已配置", text)
        text2 = translator.model_status_text(self.settings(api_key=""))
        self.assertIn("API Key 未配置", text2)


class NfoMultiLanguageTests(unittest.TestCase):
    def _meta(self, **kwargs):
        base = dict(
            provider="fanza", id="1", number="SNOS-469",
            title="SNOS-469 専属NO.1STYLE 新人AVデビュー",
            original_title="SNOS-469 専属NO.1STYLE 新人AVデビュー",
            plot="彼女は小さなカフェで働いている。\nある日常連客が訪れる。",
            studio="S1 NO.1 STYLE", actors=["深田英美", "三上悠亜"], year="2026",
            premiered="2026-11-17",
        )
        base.update(kwargs)
        return Metadata(**base)

    def test_build_nfo_outputs_chinese_display_and_original_both_preserved(self):
        meta = self._meta(
            title_cn="专属NO.1STYLE 新人AV出道",
            overview_cn="她在小镇的咖啡馆工作。\n某天常客来访。",
        )
        root = build_nfo(meta)
        # 统一编号前缀：title=编号+中文标题，originaltitle 保留原始标题，sorttitle 用编号
        self.assertEqual(root.findtext("title"), "SNOS-469 专属NO.1STYLE 新人AV出道")
        self.assertEqual(root.findtext("originaltitle"), "SNOS-469 専属NO.1STYLE 新人AVデビュー")
        self.assertEqual(root.findtext("sorttitle"), "SNOS-469")
        self.assertEqual(root.findtext("plot"), "她在小镇的咖啡馆工作。\n某天常客来访。")
        # 没有独立短简介数据时不生成 outline（不再把英文原文自动放入 outline）
        self.assertIsNone(root.find("outline"))
        self.assertEqual(root.findtext("num"), "SNOS-469")
        self.assertEqual(root.findtext("studio"), "S1 NO.1 STYLE")
        actors = [a.findtext("name") for a in root.findall("actor")]
        self.assertEqual(actors, ["深田英美", "三上悠亜"])

    def test_build_nfo_falls_back_to_original_when_no_translation(self):
        meta = self._meta()
        root = build_nfo(meta)
        self.assertEqual(root.findtext("title"), "SNOS-469 専属NO.1STYLE 新人AVデビュー")
        self.assertEqual(root.findtext("originaltitle"), "SNOS-469 専属NO.1STYLE 新人AVデビュー")
        self.assertEqual(root.findtext("sorttitle"), "SNOS-469")
        self.assertEqual(root.findtext("plot"), meta.plot)
        self.assertIsNone(root.find("outline"))

    def test_build_nfo_only_overview_translated(self):
        meta = self._meta(title_cn="", overview_cn="中文简介")
        root = build_nfo(meta)
        self.assertEqual(root.findtext("title"), "SNOS-469 専属NO.1STYLE 新人AVデビュー")
        self.assertEqual(root.findtext("sorttitle"), "SNOS-469")
        self.assertEqual(root.findtext("plot"), "中文简介")
        self.assertIsNone(root.find("outline"), "无独立 outline 数据时不生成 outline")

    def test_existing_old_engine_translation_behavior_unchanged(self):
        # 旧 NLLB/LLM 引擎：title/plot 已是译文，无 title_cn/overview_cn
        meta = self._meta(title="中文译文标题", original_title="原始日文标题",
                          plot="中文译文简介")
        root = build_nfo(meta)
        self.assertEqual(root.findtext("title"), "SNOS-469 中文译文标题")
        self.assertEqual(root.findtext("originaltitle"), "原始日文标题")
        self.assertEqual(root.findtext("sorttitle"), "SNOS-469")
        self.assertEqual(root.findtext("plot"), "中文译文简介")
        self.assertIsNone(root.find("outline"))

    def test_manual_outline_still_supported(self):
        meta = self._meta(extra={"manual": True, "outline": "手动短简介"})
        root = build_nfo(meta)
        self.assertEqual(root.findtext("outline"), "手动短简介")
        self.assertLess([el.tag for el in root].index("outline"), [el.tag for el in root].index("plot"))

    def test_independent_outline_only_with_explicit_data_in_translation_mode(self):
        meta = self._meta(overview_cn="中文简介", extra={"outline": "独立短简介"})
        root = build_nfo(meta)
        self.assertEqual(root.findtext("outline"), "独立短简介")
        self.assertEqual(root.findtext("plot"), "中文简介")
        self.assertNotIn("彼女", root.findtext("outline") or "")


class PipelineIntegrationTests(TranslatorApiTestBase):
    """真实刮削链路（离线假 Provider）：翻译成功写双语言 NFO；API 不可用不得导致刮削失败。"""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory(prefix="local_api_pipe_")
        root = Path(self._tmp.name)
        self.src = root / "src"
        self.out = root / "out"
        self.src.mkdir()
        self.out.mkdir()
        self.store = TaskStore(root / "tasks.db")

    def tearDown(self):
        try:
            self.store.close()
        except Exception:  # noqa: BLE001
            pass
        self._tmp.cleanup()
        super().tearDown()

    def _meta(self):
        meta = v04_make_meta(
            title="SNOS-469 専属NO.1STYLE 新人AVデビュー",
            actors=["深田英美"], mid="1", number="SNOS-469", studio="S1 NO.1 STYLE",
        )
        meta.original_title = "SNOS-469 専属NO.1STYLE 新人AVデビュー"
        meta.plot = "彼女は小さなカフェで働いている。\nある日常連客が訪れる。"
        meta.external_ids = [{"provider": "fanza", "id": "snos00469"}]
        return meta

    def _run(self, settings):
        video = self.src / "SNOS-469.mp4"
        video.write_bytes(b"video-bytes-snos469")
        provider = FakeProvider(
            search_map={"SNOS-469": [sr("1", "SNOS-469 専属NO.1STYLE 新人AVデビュー", year="2026")]},
            meta_map={"1": self._meta()},
        )
        res = pipeline.process_video(
            self.store, provider, video, str(self.out),
            translation=settings, actor_aliases={"深田英美": "深田えいみ"},
        )
        return res

    def test_pipeline_writes_dual_language_nfo_and_organization_unaffected(self):
        res = self._run(self.settings())
        self.assertTrue(res.get("ok"), res.get("error"))
        task = self.store.get(res["task"]["id"])
        self.assertEqual(task["status"], STATUS_SUCCESS)
        target_dir = Path(task["output_path"]).parent
        self.assertEqual(target_dir, self.out / "深田えいみ" / "SNOS-469 深田えいみ")
        root = ET.parse(target_dir / "movie.nfo").getroot()
        self.assertIn("中文标题：", root.findtext("title"))
        self.assertTrue(root.findtext("title").startswith("SNOS-469 "))
        self.assertEqual(root.findtext("sorttitle"), "SNOS-469")
        self.assertEqual(root.findtext("originaltitle"), "SNOS-469 専属NO.1STYLE 新人AVデビュー")
        self.assertIn("中文简介：", root.findtext("plot"))
        self.assertIsNone(root.find("outline"), "无独立原简介时应保持 outline 缺失")
        self.assertEqual(root.findtext("num"), "SNOS-469")
        self.assertEqual(root.findtext("studio"), "S1 NO.1 STYLE")
        self.assertEqual([a.findtext("name") for a in root.findall("actor")], ["深田英美"])

    def test_pipeline_succeeds_and_falls_back_to_original_when_api_unavailable(self):
        res = self._run(self.settings(api_url="http://127.0.0.1:1", timeout=5.0))
        self.assertTrue(res.get("ok"), res.get("error"))
        task = self.store.get(res["task"]["id"])
        self.assertEqual(task["status"], STATUS_SUCCESS)
        target_dir = Path(task["output_path"]).parent
        self.assertTrue((target_dir / "SNOS-469.mp4").is_file())
        root = ET.parse(target_dir / "movie.nfo").getroot()
        self.assertEqual(root.findtext("title"), "SNOS-469 専属NO.1STYLE 新人AVデビュー")
        self.assertEqual(root.findtext("originaltitle"), "SNOS-469 専属NO.1STYLE 新人AVデビュー")
        self.assertEqual(root.findtext("sorttitle"), "SNOS-469")
        self.assertEqual(root.findtext("plot"), "彼女は小さなカフェで働いている。\nある日常連客が訪れる。")
        self.assertIsNone(root.find("outline"))
        self.assertEqual(root.findtext("num"), "SNOS-469")
        self.assertEqual(root.findtext("studio"), "S1 NO.1 STYLE")
        self.assertEqual([a.findtext("name") for a in root.findall("actor")], ["深田英美"])


if __name__ == "__main__":
    unittest.main()
