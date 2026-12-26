# -*- coding: utf-8 -*-
"""缓存失效回归测试。

背景：外置 Provider 的选图逻辑/图片策略改动后，旧元数据缓存（含竖版 poster_urls）
仍命中 24 小时，导致新逻辑长期不生效，且 fanart/thumb 通过 alias 复制了竖版海报。
本测试锁定：缓存版本升级 + Provider 实现指纹能让旧缓存自动失效。
"""
import unittest

from scrapercraft.cache import (
    _CACHE_VERSION,
    CachedProvider,
    ResultCache,
    options_fingerprint,
    provider_fingerprint,
)
from scrapercraft.models import Metadata, ImageCandidate


class _FakeProvider:
    key = "fake_cache_provider"
    display_name = "缓存测试源"
    image_role_rules = None
    image_role_aliases = None
    optional_image_roles = ()
    image_roles = ("poster", "fanart")

    def __init__(self, options=None):
        self.options = options or {}
        self.calls = 0
        self.poster_url = "https://example.invalid/landscape.jpg"

    def fetch_metadata(self, subject_id):
        self.calls += 1
        return Metadata(
            provider=self.key, id=subject_id, title="t", kind="movie",
            poster_urls=[self.poster_url],
            fanart_candidates=[ImageCandidate(url=self.poster_url)],
        )

    def search(self, keyword, limit=20):
        return []


class CacheInvalidationTests(unittest.TestCase):
    def test_cache_version_bumped_to_3(self):
        self.assertGreaterEqual(_CACHE_VERSION, 3)

    def test_old_version_cache_is_ignored(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            cache = ResultCache(d)
            # 手工写入一条 v2 旧缓存（模拟历史竖版海报元数据）
            from scrapercraft.cache import _norm_key
            key = _norm_key(["sid", options_fingerprint({}), "0123456789ab"])
            path = cache._path("meta:fake", key) if hasattr(cache, "_path") else None
            # 用公共 set 写不进 v2；直接落盘验证 get 对旧版本返回 default
            import hashlib
            name = hashlib.sha1(("meta:fake" + key).encode("utf-8")).hexdigest() + ".json"
            target = __import__("pathlib").Path(d) / name
            target.write_text(json.dumps({"v": 2, "expires": 9e18, "payload": {"title": "old"}}), encoding="utf-8")
            self.assertIsNone(cache.get("meta:fake", ["sid", options_fingerprint({}), "0123456789ab"]))

    def test_provider_fingerprint_changes_with_image_policy(self):
        p = _FakeProvider()
        fp1 = provider_fingerprint(p)
        p.image_role_rules = {"poster": (0.4, 4.0, False)}
        p.image_role_aliases = {"fanart": "poster", "thumb": "poster"}
        fp2 = provider_fingerprint(p)
        self.assertNotEqual(fp1, fp2, "图片策略变化必须改变 Provider 指纹")

    def test_provider_fingerprint_changes_with_plugin_source(self):
        import importlib.util
        import sys
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            plugin = Path(d) / "plugin_x.py"
            code = "class P:\n    key = 'x'\n    display_name = 'X'\n"
            plugin.write_text(code, encoding="utf-8")

            def load(name):
                spec = importlib.util.spec_from_file_location(name, plugin)
                module = importlib.util.module_from_spec(spec)
                sys.modules[name] = module
                spec.loader.exec_module(module)
                self.addCleanup(lambda: sys.modules.pop(name, None))
                return module.P()

            fp1 = provider_fingerprint(load("plugin_x_1"))
            # 模拟插件升级（番号/国家/演员过滤等逻辑修改），即使未改图片策略也要换键
            plugin.write_text(code + "\n# changed implementation\n", encoding="utf-8")
            spec = importlib.util.spec_from_file_location("plugin_x_2", plugin)
            module = importlib.util.module_from_spec(spec)
            sys.modules["plugin_x_2"] = module
            self.addCleanup(lambda: sys.modules.pop("plugin_x_2", None))
            spec.loader.exec_module(module)
            fp2 = provider_fingerprint(module.P())
            self.assertNotEqual(fp1, fp2, "插件源码变化必须改变 Provider 指纹")

    def test_metadata_cache_invalidated_when_provider_policy_changes(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            cache = ResultCache(d)
            inner = _FakeProvider()
            inner.poster_url = "https://example.invalid/portrait-800x1200.jpg"

            wrapped = CachedProvider(inner, cache)
            meta1 = wrapped.fetch_metadata("sid-1")
            self.assertEqual(meta1.poster_urls[0], inner.poster_url)
            self.assertEqual(inner.calls, 1)

            # 同一实例、同一参数、同一 ID：命中缓存，不再调用 inner
            wrapped.fetch_metadata("sid-1")
            self.assertEqual(inner.calls, 1)

            # 模拟插件升级：图片策略变化 -> 指纹变化 -> 缓存失效，重新抓取
            inner2 = _FakeProvider()
            inner2.image_role_rules = {"poster": (0.4, 4.0, False)}
            inner2.image_role_aliases = {"fanart": "poster", "thumb": "poster"}
            inner2.poster_url = "https://example.invalid/landscape.jpg"
            wrapped2 = CachedProvider(inner2, cache)
            meta2 = wrapped2.fetch_metadata("sid-1")
            self.assertEqual(meta2.poster_urls[0], "https://example.invalid/landscape.jpg")
            self.assertEqual(inner2.calls, 1)


if __name__ == "__main__":
    unittest.main()
