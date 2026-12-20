# -*- coding: utf-8 -*-
"""架构测试：Provider 注册表、配置切换，以及“新增数据源无需修改核心引擎”。"""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from emby_scraper import engine  # noqa: E402
from emby_scraper.config import AppConfig, NetworkSettings  # noqa: E402
from emby_scraper.errors import ProviderError  # noqa: E402
from emby_scraper.models import ImageCandidate, Metadata, SearchResult  # noqa: E402
from emby_scraper.providers import (  # noqa: E402
    BaseProvider,
    available_providers,
    create_provider,
    get_provider_class,
    provider_choices,
    register_provider,
    unregister_provider,
)
from emby_scraper.providers.douban import DoubanProvider  # noqa: E402


def make_jpeg(width: int = 600, height: int = 900, seed: int = 0) -> bytes:
    im = Image.effect_noise((width, height), 64 + seed).convert("RGB")
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    return buf.getvalue()


class DummyProvider(BaseProvider):
    """用于验证扩展性的假数据源：不涉及任何真实站点。"""

    key = "dummy"
    display_name = "模拟数据源"
    description = "仅用于测试 Provider 接口与核心引擎"

    def __init__(self, network=None, options=None):
        super().__init__(network, options)
        self.image_calls = []

    def search(self, keyword, limit=20):
        return [SearchResult(
            provider=self.key, id="d1", title="示例影片", year="2024",
            sub_title="Sample", kind_hint="movie",
            image="https://example.test/poster.jpg", url="https://example.test/d1",
        )]

    def fetch_metadata(self, subject_id):
        return Metadata(
            provider=self.key, id=str(subject_id), title="示例影片",
            original_title="Sample", kind="movie", is_tv=False, year="2024",
            premiered="2024-05-01", plot="剧情简介", genres=["剧情"],
            countries=["中国大陆"], languages=["汉语普通话"], runtime=120,
            rating=7.5, directors=["导演甲"], actors=["演员乙"],
            aka=["Sample"], tags=["示例"],
            poster_urls=["https://example.test/poster.jpg"],
            fanart_candidates=[ImageCandidate(url="https://example.test/fanart.jpg",
                                              width=1600, height=900)],
            detail_url="https://example.test/d1",
        )

    def download_image(self, url):
        self.image_calls.append(url)
        if "poster" in url:
            return make_jpeg(600, 900)
        if "fanart" in url:
            return make_jpeg(1600, 900, 5)
        raise ProviderError("404")


class ArchitectureTests(unittest.TestCase):
    def test_douban_provider_registered_and_uses_interface(self):
        self.assertTrue(issubclass(DoubanProvider, BaseProvider))
        self.assertIn("douban", available_providers())
        self.assertEqual(get_provider_class("douban"), DoubanProvider)
        self.assertIn(("douban", "豆瓣电影"), provider_choices())

    def test_unknown_provider_raises(self):
        with self.assertRaises(ProviderError):
            create_provider("not_exists")

    def test_new_provider_plugs_into_existing_engine(self):
        register_provider(DummyProvider)
        try:
            self.assertIn("dummy", available_providers())
            provider = create_provider("dummy", NetworkSettings(interval=0.3), {"k": "v"})
            self.assertIsInstance(provider, DummyProvider)
            self.assertEqual(provider.options, {"k": "v"})

            results = provider.search("示例")
            self.assertEqual(results[0].provider, "dummy")

            meta = engine.fetch_meta(provider, "d1")
            self.assertEqual(meta.provider, "dummy")

            with tempfile.TemporaryDirectory() as td:
                folder = Path(td)
                result = engine.write_assets(provider, meta, folder, overwrite=True)
                self.assertEqual(result.plan.base_name, "示例影片")
                for suffix in (".nfo", "-poster.jpg", "-fanart.jpg", "-thumb.jpg"):
                    self.assertTrue((folder / ("示例影片" + suffix)).exists(), suffix)

                root = ET.parse(folder / "示例影片.nfo").getroot()
                self.assertEqual(root.tag, "movie")
                self.assertEqual(root.findtext("title"), "示例影片")
                self.assertEqual(root.findtext("rating"), "7.5")
                uid = root.find("uniqueid")
                self.assertEqual(uid.get("type"), "dummy")
                self.assertEqual(uid.text, "d1")
                self.assertEqual(root.findtext("website"), "https://example.test/d1")
        finally:
            unregister_provider("dummy")
        self.assertNotIn("dummy", available_providers())

    def test_provider_switch_via_config(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.json"
            cfg = AppConfig(
                provider="douban",
                network=NetworkSettings(proxy="http://127.0.0.1:7890", interval=1.5,
                                        timeout=15, cookie="bid=abc"),
                provider_options={"douban": {"custom": 1}},
            )
            self.assertTrue(cfg.save(path))
            loaded = AppConfig.load(path)
            self.assertEqual(loaded.provider, "douban")
            self.assertEqual(loaded.network.proxy, "http://127.0.0.1:7890")
            self.assertEqual(loaded.network.interval, 1.5)
            self.assertEqual(loaded.network.timeout, 15)
            self.assertEqual(loaded.network.cookie, "bid=abc")
            self.assertEqual(loaded.provider_options["douban"]["custom"], 1)

            # 切换数据源只改配置，不需要改核心引擎
            loaded.provider = "dummy"
            self.assertTrue(loaded.save(path))
            self.assertEqual(AppConfig.load(path).provider, "dummy")

    def test_config_missing_or_corrupt(self):
        with tempfile.TemporaryDirectory() as td:
            missing = AppConfig.load(Path(td) / "nope.json")
            self.assertEqual(missing.provider, "douban")
            self.assertEqual(missing.network.interval, 1.2)

            bad = Path(td) / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            self.assertEqual(AppConfig.load(bad).provider, "douban")

            weird = Path(td) / "weird.json"
            weird.write_text('{"provider": 123, "network": []}', encoding="utf-8")
            self.assertEqual(AppConfig.load(weird).provider, "douban")

    def test_network_settings_normalized(self):
        net = NetworkSettings(interval=0.01, timeout=0.5, proxy="  http://x  ").normalized()
        self.assertGreaterEqual(net.interval, 0.3)
        self.assertGreaterEqual(net.timeout, 3.0)
        self.assertEqual(net.proxy, "http://x")


if __name__ == "__main__":
    unittest.main()
