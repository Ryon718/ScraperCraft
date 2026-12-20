# -*- coding: utf-8 -*-
"""v0.8.0 U2：Provider 可选接口兼容、插件加载扩展与 provider_infos 测试（离线）。"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from emby_scraper.models import ImageCandidate, ImageDownload, Metadata, SearchResult  # noqa: E402
from emby_scraper.providers import (  # noqa: E402
    BaseProvider,
    available_providers,
    create_provider,
    get_provider_class,
    last_report,
    load_plugins,
    loader,
    provider_choices,
    provider_infos,
    provider_source,
    register_provider,
    reload_plugins,
    unregister_provider,
)
from emby_scraper.providers import registry as provider_registry  # noqa: E402
from emby_scraper.providers.douban import DoubanProvider  # noqa: E402

LEGACY_PLUGIN = r'''# -*- coding: utf-8 -*-
from emby_scraper.models import ImageCandidate, Metadata, SearchResult
from emby_scraper.providers import BaseProvider, register_provider


@register_provider
class LegacyPluginProvider(BaseProvider):
    key = "legacyplug"
    display_name = "旧风格插件"
    description = "只实现三个抽象方法（v0.5 风格）"

    def search(self, keyword, limit=20):
        return [SearchResult(provider=self.key, id="L1", title="旧插件影片", year="2023")]

    def fetch_metadata(self, subject_id):
        return Metadata(
            provider=self.key, id=str(subject_id), title="旧插件影片", original_title="Legacy",
            kind="movie", is_tv=False, year="2023", premiered="2023-03-04", plot="简介",
            genres=["剧情"], countries=["中国大陆"], languages=["汉语普通话"], runtime=90,
            rating=6.5, directors=["导演甲"], actors=["演员甲"], aka=["又名"],
            tags=["标签"], poster_urls=["https://legacy.test/p.jpg"],
            fanart_candidates=[ImageCandidate(url="https://legacy.test/f.jpg",
                                              width=1280, height=720)],
            detail_url="https://legacy.test/L1",
        )

    def download_image(self, url):
        return b"IMAGE-BYTES"
'''

API2_PLUGIN = LEGACY_PLUGIN.replace(
    "@register_provider\nclass LegacyPluginProvider",
    "plugin_api = 2\n\n\n@register_provider\nclass LegacyPluginProvider",
).replace('key = "legacyplug"', 'key = "apiplug"').replace(
    'display_name = "旧风格插件"', 'display_name = "API2 插件"')


class ProviderCompatBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mdc_u2_plug_")
        self.dir = Path(self._tmp.name) / "providers"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._cleanup_registry()
        loader._LAST_REPORT = loader.PluginReport()

    def tearDown(self):
        self._cleanup_registry()
        loader._LAST_REPORT = loader.PluginReport()
        self._tmp.cleanup()

    @staticmethod
    def _cleanup_registry():
        provider_registry.unregister_plugin_providers()
        for name in list(sys.modules):
            if name.startswith(loader.PLUGIN_MODULE_PREFIX):
                sys.modules.pop(name, None)

    def write(self, name: str, text: str) -> Path:
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return path


class OptionalInterfaceTests(ProviderCompatBase):
    def test_legacy_plugin_loads_and_optional_interfaces_have_defaults(self):
        self.write("legacy_source.py", LEGACY_PLUGIN)
        report = load_plugins(self.dir)
        self.assertEqual(report.loaded, ["legacyplug"], report.errors)
        self.assertEqual(report.errors, [])
        self.assertEqual(report.api_versions, {"legacyplug": 1}, "未声明 plugin_api 视为兼容版本 1")

        provider = create_provider("legacyplug")
        self.assertIsInstance(provider, BaseProvider)
        self.assertIn(("legacyplug", "旧风格插件"), provider_choices())

        # 旧三件套接口保持可用
        results = provider.search("旧插件")
        self.assertEqual(results[0].title, "旧插件影片")
        meta = provider.fetch_metadata("L1")
        self.assertEqual(meta.title, "旧插件影片")
        self.assertEqual(provider.download_image("https://legacy.test/p.jpg"), b"IMAGE-BYTES")

        # 新可选接口全部有默认实现
        self.assertEqual(provider.get_detail("L1").title, "旧插件影片")
        images = provider.get_images("L1")
        self.assertEqual([x["url"] for x in images["poster"]], ["https://legacy.test/p.jpg"])
        self.assertEqual(images["poster"][0]["role"], "poster")
        self.assertEqual(images["fanart"][0]["url"], "https://legacy.test/f.jpg")
        self.assertEqual(images["fanart"][0]["width"], 1280)
        self.assertEqual(images["fanart"][0]["height"], 720)
        # 传入 meta 时不再抓详情
        images2 = provider.get_images("ignored", meta=meta)
        self.assertEqual(images2["fanart"][0]["description"], "")

        health = provider.health_check()
        self.assertIs(health["ok"], True)
        self.assertEqual(health["status"], "unknown")
        self.assertIn("未实现健康检查", health["detail"])

        caps = provider.get_capabilities()
        self.assertEqual(caps["key"], "legacyplug")
        self.assertIs(caps["direct_url"], False)
        self.assertIn("search", caps["returns"])
        self.assertIs(caps["internal_retries"], False)
        self.assertEqual(caps["image_roles"], ["poster", "fanart"])

        info = provider.download_image_info("https://legacy.test/p.jpg")
        self.assertIsInstance(info, ImageDownload)
        self.assertEqual(info.status, 200)
        self.assertEqual(info.data, b"IMAGE-BYTES")
        self.assertEqual(info.url, "https://legacy.test/p.jpg")
        self.assertIsNone(provider.close())

    def test_abstract_methods_remain_only_three(self):
        self.assertEqual(
            set(BaseProvider.__abstractmethods__),
            {"search", "fetch_metadata", "download_image"},
        )

        class MissingDownload(BaseProvider):
            key = "missing"

            def search(self, keyword, limit=20):
                return []

            def fetch_metadata(self, subject_id):
                return Metadata("missing", subject_id, "x")

        with self.assertRaises(TypeError):
            MissingDownload()

    def test_custom_overrides_of_optional_interfaces_are_used(self):
        class CustomProvider(BaseProvider):
            key = "custom_opt"
            display_name = "自定义可选接口"
            supports_direct_url = True

            def search(self, keyword, limit=20):
                return [SearchResult(provider=self.key, id="1", title="t", score=9.0)]

            def fetch_metadata(self, subject_id):
                return Metadata(self.key, subject_id, "基础标题")

            def download_image(self, url):
                return b"base"

            def get_detail(self, subject_id):
                return Metadata(self.key, subject_id, "覆盖后的详情")

            def get_images(self, subject_id, meta=None):
                return {"poster": [{"url": "https://c.test/p.jpg"}], "fanart": []}

            def health_check(self):
                return {"ok": False, "status": "auth_failed", "detail": "无效密钥"}

            def get_capabilities(self):
                return {"key": self.key, "direct_url": True, "returns": ["search"], "internal_retries": True, "image_roles": ["poster"]}

            def download_image_info(self, url):
                return ImageDownload(status=206, content_type="image/png", data=b"PNG", url=url)

            def close(self):
                self.closed = True

        register_provider(CustomProvider)
        try:
            p = create_provider("custom_opt")
            self.assertEqual(p.get_detail("1").title, "覆盖后的详情")
            self.assertEqual(p.get_images("1")["poster"][0]["url"], "https://c.test/p.jpg")
            self.assertEqual(p.health_check()["status"], "auth_failed")
            self.assertIs(p.get_capabilities()["internal_retries"], True)
            info = p.download_image_info("https://c.test/p.jpg")
            self.assertEqual((info.status, info.content_type, info.data), (206, "image/png", b"PNG"))
            p.close()
            self.assertTrue(getattr(p, "closed", False))
        finally:
            unregister_provider("custom_opt")


class RegistryAndLoaderTests(ProviderCompatBase):
    def test_plugin_cannot_override_builtin_key(self):
        bad = LEGACY_PLUGIN.replace('key = "legacyplug"', 'key = "douban"')
        self.write("evil.py", bad)
        report = load_plugins(self.dir)
        self.assertEqual(report.loaded, [])
        self.assertEqual(len(report.errors), 1)
        self.assertIn("冲突", report.errors[0].error)
        self.assertIs(get_provider_class("douban"), DoubanProvider)
        self.assertEqual(provider_source("douban")["origin"], "builtin")

    def test_plugin_api_version_recorded(self):
        self.write("api2.py", API2_PLUGIN)
        report = load_plugins(self.dir)
        self.assertEqual(report.loaded, ["apiplug"], report.errors)
        self.assertEqual(report.api_versions, {"apiplug": 2})
        infos = {x["key"]: x for x in provider_infos()}
        self.assertEqual(infos["apiplug"]["plugin_api"], 2)
        self.assertEqual(infos["apiplug"]["origin"], "plugin")
        self.assertTrue(infos["apiplug"]["path"].endswith("api2.py"))

    def test_provider_infos_includes_builtin_and_capabilities(self):
        self.write("legacy_source.py", LEGACY_PLUGIN)
        load_plugins(self.dir)
        infos = {x["key"]: x for x in provider_infos()}
        self.assertIn("douban", infos)
        douban = infos["douban"]
        self.assertEqual(douban["origin"], "builtin")
        self.assertEqual(douban["name"], "豆瓣电影")
        self.assertEqual(douban["display_name"], "豆瓣电影")
        self.assertTrue(douban["supports_direct_url"])
        caps = douban["capabilities"]
        for key in ("key", "direct_url", "returns", "internal_retries", "image_roles"):
            self.assertIn(key, caps)
        self.assertEqual(caps["key"], "douban")

        plugin = infos["legacyplug"]
        self.assertEqual(plugin["origin"], "plugin")
        self.assertEqual(plugin["name"], "旧风格插件")
        self.assertEqual(plugin["plugin_api"], 1)
        self.assertEqual(plugin["capabilities"]["key"], "legacyplug")
        self.assertNotIn("capabilities_error", plugin)

    def test_oversized_and_broken_plugins_isolated(self):
        self.write("aa_good.py", LEGACY_PLUGIN)
        self.write("bb_oversize.py", "VALUE = '" + ("x" * (loader.MAX_PLUGIN_FILE_BYTES + 64)) + "'\n")
        self.write("cc_syntax.py", "def broken(:\n    pass\n")
        self.write("dd_raise.py", "raise RuntimeError('boom')\n")
        report = load_plugins(self.dir)
        self.assertEqual(report.loaded, ["legacyplug"])
        self.assertEqual(len(report.errors), 3, report.errors)
        files = {e.file: e.error for e in report.errors}
        self.assertIn("过大", files["bb_oversize.py"])
        self.assertIn("SyntaxError", files["cc_syntax.py"])
        self.assertIn("boom", files["dd_raise.py"])
        # 内置数据源不受影响
        self.assertIn("douban", available_providers())

    def test_reload_removes_plugin_from_infos(self):
        self.write("legacy_source.py", LEGACY_PLUGIN)
        reload_plugins(self.dir)
        self.assertIn("legacyplug", {x["key"] for x in provider_infos()})
        (self.dir / "legacy_source.py").unlink()
        report = reload_plugins(self.dir)
        self.assertEqual(report.loaded, [])
        self.assertNotIn("legacyplug", {x["key"] for x in provider_infos()})
        self.assertIn("douban", {x["key"] for x in provider_infos()})

    def test_provider_infos_survives_broken_provider_capabilities(self):
        class BadCapabilityProvider(BaseProvider):
            key = "bad_caps"
            display_name = "能力检查失败源"

            def search(self, keyword, limit=20):
                return []

            def fetch_metadata(self, subject_id):
                return Metadata(self.key, subject_id, "x")

            def download_image(self, url):
                return b""

            def get_capabilities(self):
                raise RuntimeError("capability error")

        register_provider(BadCapabilityProvider)
        try:
            infos = {x["key"]: x for x in provider_infos()}
            self.assertIn("bad_caps", infos)
            self.assertEqual(infos["bad_caps"]["capabilities"], {})
            self.assertIn("capability error", infos["bad_caps"]["capabilities_error"])
            self.assertIn("douban", {x["key"] for x in provider_infos()})
        finally:
            unregister_provider("bad_caps")


if __name__ == "__main__":
    unittest.main()
