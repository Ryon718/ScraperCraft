# -*- coding: utf-8 -*-
"""元数据翻译模块离线测试：配置、受控类别、缓存、降级与模型下载。"""

from __future__ import annotations

import functools
import hashlib
import http.server
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scrapercraft import translator  # noqa: E402
from scrapercraft.config import AppConfig, DEFAULT_TRANSLATION_PROMPT, TranslationSettings  # noqa: E402
from scrapercraft.models import Metadata  # noqa: E402


def make_meta(**kwargs):
    base = dict(
        provider="javdb", id="GZqVPm", title="HALT-097 【個撮】 フェラなら撮らしてくれた！",
        original_title="", plot="【個撮】 フェラなら撮らしてくれた！14", number="HALT-097",
        premiered="2026-11-17", runtime=117, rating=8.0,
        actors=["冬愛ことね", "北野未奈"], genres=["単体作品", "人妻・主婦", "未收录类别"],
        tags=["単体作品"], studio="HALENTINO/妄想族", series="【個撮】 フェラなら撮らしてくれた！",
        external_ids={"javdb": "GZqVPm"},
    )
    base.update(kwargs)
    return Metadata(**base)


class TranslationSettingsTests(unittest.TestCase):
    def test_defaults_disabled_and_old_config_compatible(self):
        cfg = AppConfig.from_dict({"provider": "douban"})
        self.assertFalse(cfg.translation.enabled)
        self.assertEqual(cfg.translation.engine, "local")
        self.assertEqual(cfg.translation.fields, ["title", "plot", "genre"])
        self.assertEqual(cfg.translation.prompt, DEFAULT_TRANSLATION_PROMPT)

    def test_normalized_filters_fields_and_engine(self):
        s = TranslationSettings(enabled=True, engine="unknown", fields=["title", "actors", "genre", "title"])
        n = s.normalized()
        self.assertEqual(n.engine, "local")
        self.assertEqual(n.fields, ["title", "genre"])
        self.assertEqual(TranslationSettings(fields=["actors"]).normalized().fields, ["title"])
        roundtrip = TranslationSettings.from_dict(n.to_dict())
        self.assertEqual(roundtrip.to_dict(), n.to_dict())


class TranslationCoreTests(unittest.TestCase):
    def test_should_translate(self):
        self.assertTrue(translator.should_translate("HALT-097 フェラなら撮らしてくれた"))
        self.assertTrue(translator.should_translate("New Release Story"))
        self.assertFalse(translator.should_translate("中文标题"))
        self.assertFalse(translator.should_translate("12345"))
        self.assertFalse(translator.should_translate(""))

    def test_taxonomy_controlled_mapping(self):
        out = translator.translate_taxonomy(["単体作品", "人妻・主婦", "フェラ", "未知类别"])
        self.assertEqual(out, ["单体作品", "人妻/主妇", "口交", "未知类别"])

    def test_quality_labels_dedupe_after_translation(self):
        out = translator.translate_taxonomy(["高畫質", "ハイビジョン", "高画质", "4K"])
        self.assertEqual(out, ["高画质", "4K"])

    def test_cache_key_and_sqlite_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            c = translator.TranslationCache(Path(td) / "cache.sqlite3", enabled=True)
            k = translator.TranslationCache.make_key("原文", "zh-CN", "local")
            self.assertIsNone(c.get(k))
            c.set(k, "原文", "zh-CN", "local", "译文")
            self.assertEqual(c.get(k), "译文")
            self.assertEqual(translator.TranslationCache.make_key("原文", "zh-CN", "local"), k)
            disabled = translator.TranslationCache(Path(td) / "cache.sqlite3", enabled=False)
            self.assertIsNone(disabled.get(k))

    def test_apply_translation_preserves_identity_fields_and_original(self):
        calls = []

        def fake_translate(self, text, target="zh-CN", *, max_chars=400):
            calls.append(text)
            return "译文：" + text.split()[0]

        orig = translator.LocalNllbEngine.translate
        translator.LocalNllbEngine.translate = fake_translate
        try:
            with tempfile.TemporaryDirectory() as td:
                meta = make_meta()
                settings = TranslationSettings(
                    enabled=True, engine="local", fields=["title", "plot", "genre", "series"],
                    cache_enabled=False,
                )
                cache = translator.TranslationCache(Path(td) / "cache.sqlite3", enabled=False)
                out = translator.apply_translation(meta, settings, cache=cache)
                self.assertIsNot(out, meta)
                self.assertEqual(out.original_title, meta.title)
                self.assertTrue(out.title.startswith("译文："))
                self.assertTrue(out.plot.startswith("译文："))
                self.assertEqual(out.extra.get("original_plot"), meta.plot)
                self.assertEqual(out.extra.get("original_series"), meta.series)
                self.assertEqual(out.genres, ["单体作品", "人妻/主妇", "未收录类别"])
                self.assertEqual(out.tags, ["単体作品"])
                self.assertEqual(out.actors, meta.actors)
                self.assertEqual(out.number, "HALT-097")
                self.assertEqual(out.premiered, "2026-11-17")
                self.assertEqual(out.runtime, 117)
                self.assertEqual(out.rating, 8.0)
                self.assertEqual(out.external_ids, meta.external_ids)
                # 入参保持原样
                self.assertEqual(meta.title, "HALT-097 【個撮】 フェラなら撮らしてくれた！")
                self.assertEqual(meta.genres, ["単体作品", "人妻・主婦", "未收录类别"])
                self.assertGreaterEqual(len(calls), 3)
        finally:
            translator.LocalNllbEngine.translate = orig

    def test_cache_hit_skips_engine_and_failure_degrades(self):
        with tempfile.TemporaryDirectory() as td:
            cache = translator.TranslationCache(Path(td) / "cache.sqlite3", enabled=True)
            key = translator.TranslationCache.make_key(
                "HALT-097 フェラ", "zh-CN", translator.LOCAL_ENGINE_CACHE_TAG, "")
            cache.set(key, "HALT-097 フェラ", "zh-CN", translator.LOCAL_ENGINE_CACHE_TAG, "缓存译文")
            settings = TranslationSettings(enabled=True, engine="local", fields=["title"])
            meta = make_meta(title="HALT-097 フェラ")
            out = translator.apply_translation(meta, settings, cache=cache)
            self.assertEqual(out.title, "缓存译文")

            failing = TranslationSettings(enabled=True, engine="local", fields=["title", "genre"])
            orig = translator.LocalNllbEngine.translate

            def boom(self, text, target="zh-CN", *, max_chars=400):
                raise RuntimeError("模型不可用")

            translator.LocalNllbEngine.translate = boom
            try:
                fresh = make_meta(title="ABCDE テスト")
                out2 = translator.apply_translation(fresh, failing, cache=cache, log=lambda m: None)
                self.assertEqual(out2.title, fresh.title)
                self.assertEqual(out2.genres, ["单体作品", "人妻/主妇", "未收录类别"])
            finally:
                translator.LocalNllbEngine.translate = orig

    def test_llm_engine_request_and_json_parse(self):
        captured = {}
        settings = TranslationSettings(
            enabled=True, engine="llm", api_url="http://127.0.0.1:11434/v1",
            api_key="sk-test", model="qwen2.5:7b",
            prompt="翻成{lang}：\n{content}",
        )

        class FakeHttp:
            def request(self, method, url, headers=None, json_body=None, **kwargs):
                captured.update(url=url, headers=headers, body=json_body)
                content = "```json\n" + json.dumps({"title": "中文标题"}) + "\n```"
                payload = {"choices": [{"message": {"content": content}}]}
                return 200, {}, json.dumps(payload).encode("utf-8"), url

        res = translator.LlmEngine(settings, http=FakeHttp()).translate_fields({"title": "日本語タイトル"})
        self.assertEqual(res, {"title": "中文标题"})
        self.assertEqual(captured["url"], "http://127.0.0.1:11434/v1/chat/completions")
        self.assertEqual(captured["headers"]["Authorization"], "Bearer sk-test")
        self.assertIn("翻成简体中文", captured["body"]["messages"][0]["content"])

    def test_local_engine_requires_model(self):
        with tempfile.TemporaryDirectory() as td:
            engine = translator.LocalNllbEngine(Path(td))
            self.assertFalse(engine.ready)
            with self.assertRaises(RuntimeError) as ctx:
                engine.translate("テスト")
            self.assertIn("尚未下载", str(ctx.exception))
            self.assertIn("未下载", translator.model_status_text(TranslationSettings(model_dir=td)))

    def test_download_model_uses_fallback_source_and_checks_size(self):
        files = {"a.bin": b"hello-model", "b.txt": b"cfg"}
        manifest = (
            ("a.bin", len(files["a.bin"]), hashlib.sha256(files["a.bin"]).hexdigest()),
            ("b.txt", len(files["b.txt"]), ""),
        )
        server_dir = Path(tempfile.mkdtemp(prefix="tr_http_"))
        for name, data in files.items():
            (server_dir / name).write_bytes(data)
        handler = type("Handler", (http.server.SimpleHTTPRequestHandler,), {})
        handler.log_message = lambda *args, **kwargs: None
        httpd = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(handler, directory=str(server_dir))
        )
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        orig_files = translator.MODEL_FILES
        try:
            translator.MODEL_FILES = manifest
            with tempfile.TemporaryDirectory() as td:
                settings = TranslationSettings(model_dir=td)
                bad_source = "http://127.0.0.1:1"
                good_source = "http://127.0.0.1:%d" % port
                progress = []
                out = translator.download_model(settings, progress=lambda n, d, tot: progress.append((n, d)),
                                                sources=(bad_source, good_source))
                self.assertEqual(out, Path(td))
                for name, data in files.items():
                    self.assertEqual((Path(td) / name).read_bytes(), data)
                self.assertTrue(progress)
                self.assertTrue(translator.model_ready(settings))
                self.assertIn("已就绪", translator.model_status_text(settings))
        finally:
            translator.MODEL_FILES = orig_files
            httpd.shutdown()
            httpd.server_close()


    def test_default_prompt_is_plain_text_and_legacy_prompt_migrates(self):
        self.assertNotIn("JSON", DEFAULT_TRANSLATION_PROMPT)
        self.assertIn("{lang}", DEFAULT_TRANSLATION_PROMPT)
        self.assertIn("{content}", DEFAULT_TRANSLATION_PROMPT)
        legacy = "自动识别原文语言，将以下内容翻译为中文。只输出最终翻译结果。\n{content}"
        self.assertEqual(TranslationSettings.from_dict({"prompt": legacy}).prompt,
                         DEFAULT_TRANSLATION_PROMPT)
        legacy_json = (
            "你是专业的影视元数据译者，请把下面 JSON 中各字段翻译为中文。\n"
            "要求：\n1. 译文自然通顺、符合目标语言表达习惯，完整保留原文信息与语气，不增删、不总结、不解释。\n"
            "2. plot 保留原有段落与换行；title 简洁自然，保留番号与专有名词。\n"
            "3. 人名、番号、厂牌名保留原文或通用译名，不生造音译。\n"
            "4. 只输出 JSON 对象，键名与输入完全一致，不要代码块、前后缀或说明。\n{content}"
        )
        self.assertEqual(TranslationSettings.from_dict({"prompt": legacy_json}).prompt,
                         DEFAULT_TRANSLATION_PROMPT)
        custom = "翻成{lang}：\n{content}"
        self.assertEqual(TranslationSettings.from_dict({"prompt": custom}).prompt, custom)

    def test_llm_translate_text_plain_output_and_language_label(self):
        captured = {}
        settings = TranslationSettings(
            enabled=True, engine="llm", api_url="http://127.0.0.1:11434/v1", model="qwen3:8b",
        )

        class FakeHttp:
            def request(self, method, url, headers=None, json_body=None, **kwargs):
                captured.update(body=json_body)
                payload = {"choices": [{"message": {"content": "  “这是译文”  "}}]}
                return 200, {}, json.dumps(payload).encode("utf-8"), url

        out = translator.LlmEngine(settings, http=FakeHttp()).translate("日本語のタイトルです")
        self.assertEqual(out, "这是译文")
        prompt = captured["body"]["messages"][0]["content"]
        self.assertIn("简体中文", prompt)
        self.assertIn("日本語のタイトルです", prompt)
        self.assertNotIn("{content}", prompt)

    def test_translation_acceptability_rejects_copy_and_partial(self):
        ok = translator._translation_acceptable
        self.assertTrue(ok("逆エステにハマっちゃう、デカ乳Oカップ妻", "沉迷逆向美容的巨乳妻子"))
        self.assertFalse(ok("逆エステにハマっちゃう、デカ乳Oカップ妻", "逆エステにハマっちゃう、デカ乳Oカップ妻"))
        self.assertFalse(ok(
            "おっぱい重すぎて肩こりが慢性的にひどいんです、最近",
            "胸部太重导致肩颈疼痛\n恥ずかしいんですが、最近 感度の調子も悪いみたいなんです",
        ))
        self.assertTrue(ok("New Release Story", "新作发布故事"))
        self.assertFalse(ok("New Release Story", "New Release Story"))
        self.assertFalse(ok("日本語タイトル", "  "))

    def test_llm_translate_retries_once_then_raises(self):
        calls = []
        settings = TranslationSettings(
            enabled=True, engine="llm", api_url="http://127.0.0.1:11434/v1", model="qwen3:8b",
        )

        class FakeHttp:
            def request(self, method, url, headers=None, json_body=None, **kwargs):
                calls.append(json_body["messages"][0]["content"])
                payload = {"choices": [{"message": {"content": "おっぱい重すぎて肩こり"}}]}
                return 200, {}, json.dumps(payload).encode("utf-8"), url

        with self.assertRaises(RuntimeError):
            translator.LlmEngine(settings, http=FakeHttp()).translate(
                "おっぱい重すぎて肩こりが慢性的にひどいんです"
            )
        self.assertEqual(len(calls), 2)
        self.assertIn("上一次输出未完成翻译", calls[1])

    def test_llm_translate_chunks_long_text(self):
        calls = []

        class FakeHttp:
            def request(self, method, url, headers=None, json_body=None, **kwargs):
                prompt = json_body["messages"][0]["content"]
                calls.append(prompt)
                payload = {"choices": [{"message": {"content": "译文段落"}}]}
                return 200, {}, json.dumps(payload).encode("utf-8"), url

        settings = TranslationSettings(
            enabled=True, engine="llm", api_url="http://127.0.0.1:11434/v1", model="qwen3:8b",
        )
        long_text = "\n".join(["あ" * 200 for _ in range(5)])
        out = translator.LlmEngine(settings, http=FakeHttp()).translate(long_text)
        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual(out.count("译文段落"), len(calls))

    def test_apply_translation_llm_field_by_field_and_no_bad_cache(self):
        settings = TranslationSettings(
            enabled=True, engine="llm", fields=["title", "plot"], cache_enabled=True,
            api_url="http://127.0.0.1:11434/v1", model="qwen3:8b",
        )
        logs = []
        orig = translator.LlmEngine.translate

        def fake(self, text):
            if text.startswith("日本語タイトル"):
                return "中文标题"
            return text  # 照抄原文，应判不合格

        translator.LlmEngine.translate = fake
        try:
            with tempfile.TemporaryDirectory() as td:
                cache = translator.TranslationCache(Path(td) / "cache.sqlite3", enabled=True)
                meta = make_meta(title="日本語タイトル", plot="日本語のあらすじです")
                out = translator.apply_translation(meta, settings, cache=cache, log=logs.append)
                self.assertEqual(out.title, "中文标题")
                self.assertEqual(out.plot, meta.plot)
                self.assertEqual(out.original_title, meta.title)
                self.assertTrue(any("校验" in m or "失败" in m for m in logs))
                import sqlite3
                conn = sqlite3.connect(str(Path(td) / "cache.sqlite3"))
                try:
                    rows = conn.execute("SELECT source, translated FROM translations").fetchall()
                finally:
                    conn.close()
                self.assertEqual(rows, [("日本語タイトル", "中文标题")])
                self.assertEqual(translator.LLM_ENGINE_CACHE_TAG, "llm-v2")
        finally:
            translator.LlmEngine.translate = orig

    def test_llm_prompt_braces_and_timeout(self):
        captured = {}
        settings = TranslationSettings(
            enabled=True, engine="llm", api_url="http://127.0.0.1:11434/v1",
            model="qwen2.5:7b",
            prompt='翻成{lang}，按 {"title": "..."} 格式返回 JSON：\n{content}',
        )

        class FakeHttp:
            def request(self, method, url, headers=None, json_body=None, **kwargs):
                captured.update(body=json_body, timeout=kwargs.get("timeout"))
                payload = {"choices": [{"message": {"content": json.dumps({"title": "中文标题"})}}]}
                return 200, {}, json.dumps(payload).encode("utf-8"), url

        res = translator.LlmEngine(settings, http=FakeHttp()).translate_fields({"title": "日本語タイトル"})
        self.assertEqual(res, {"title": "中文标题"})
        content = captured["body"]["messages"][0]["content"]
        self.assertIn('翻成简体中文，按 {"title": "..."} 格式返回 JSON', content)
        self.assertIn('"title": "日本語タイトル"', content)
        self.assertIs(captured["body"].get("think"), False)
        self.assertEqual(captured["timeout"], translator.LLM_TIMEOUT_SECONDS)

    def test_local_endpoint_disables_env_proxy_remote_keeps_it(self):
        local = TranslationSettings(
            enabled=True, engine="llm", api_url="http://127.0.0.1:11434/v1", model="qwen3:8b",
        )
        self.assertFalse(translator.LlmEngine(local).http.session.trust_env)
        lan = TranslationSettings(
            enabled=True, engine="llm", api_url="http://192.168.3.28:11434/v1", model="qwen3:8b",
        )
        self.assertFalse(translator.LlmEngine(lan).http.session.trust_env)
        remote = TranslationSettings(
            enabled=True, engine="llm", api_url="https://api.deepseek.com/v1", model="deepseek-chat",
        )
        self.assertTrue(translator.LlmEngine(remote).http.session.trust_env)
        self.assertTrue(translator._is_local_endpoint("http://localhost:11434/v1"))
        self.assertFalse(translator._is_local_endpoint("https://api.deepseek.com/v1"))

    def test_non_ollama_endpoint_does_not_send_think_field(self):
        captured = {}

        class FakeHttp:
            def request(self, method, url, headers=None, json_body=None, **kwargs):
                captured.update(body=json_body)
                payload = {"choices": [{"message": {"content": json.dumps({"title": "中文"})}}]}
                return 200, {}, json.dumps(payload).encode("utf-8"), url

        settings = TranslationSettings(
            enabled=True, engine="llm", api_url="https://api.deepseek.com/v1", model="deepseek-chat",
        )
        translator.LlmEngine(settings, http=FakeHttp()).translate_fields({"title": "日本語"})
        self.assertNotIn("think", captured["body"])
        self.assertTrue(translator._is_ollama_endpoint("http://127.0.0.1:11434/v1"))
        self.assertTrue(translator._is_ollama_endpoint("http://192.168.3.28:11434/v1"))
        self.assertFalse(translator._is_ollama_endpoint("https://api.deepseek.com/v1"))

    def test_nllb_sentence_split_and_batch_decoding_params(self):
        self.assertEqual(
            translator._split_sentences("最初の文。次の文！「三つ目？」最後"),
            ["最初の文。", "次の文！", "「三つ目？」", "最後"],
        )
        long_parts = translator._split_sentences("あ" * 250, max_chars=100)
        self.assertEqual([len(p) for p in long_parts], [100, 100, 50])

        class FakeSp:
            def encode(self, text, out_type=str):
                return list(text)

        class FakeTr:
            def __init__(self):
                self.calls = []

            def translate_batch(self, tokenized, **kwargs):
                self.calls.append((tokenized, kwargs))
                results = []
                for idx in range(len(tokenized)):
                    item = type("R", (), {})()
                    item.hypotheses = [["译%d" % idx]]
                    results.append(item)
                return results

        with tempfile.TemporaryDirectory() as td:
            engine = translator.LocalNllbEngine(Path(td))
            engine._sp = FakeSp()
            engine._translator = FakeTr()
            out = engine.translate("最初の文。次の文！\n\n三行目。", target="zh-CN")
            self.assertEqual(out, "译0译1\n\n译2")
            tokenized, kwargs = engine._translator.calls[0]
            self.assertEqual(len(tokenized), 3)
            self.assertEqual(kwargs["beam_size"], translator.NLLB_BEAM_SIZE)
            self.assertEqual(kwargs["beam_size"], 4)
            self.assertEqual(kwargs["no_repeat_ngram_size"], translator.NLLB_NO_REPEAT_NGRAM_SIZE)
            self.assertEqual(kwargs["target_prefix"], [["zho_Hans"]] * 3)


if __name__ == "__main__":
    unittest.main()
