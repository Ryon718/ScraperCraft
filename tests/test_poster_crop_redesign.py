# -*- coding: utf-8 -*-
"""Poster 新逻辑离线测试：默认原图 / 自动裁切右边 / 手工裁切区域。

规则：
- 默认使用数据源提供的原始海报，不主动改变比例、不自动裁切；
- 无竖版海报时用数据源主图/大图原图，不裁切；
- 开启“自动裁切右边”时从原图右侧按 2:3 裁切，不改 fanart.jpg；
- 手工裁切区域优先于自动裁切开关，按原图 URL 持久化；
- 水印只作用于最终 poster.jpg，fanart.jpg 保持原样。
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageChops

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft import engine, images, poster_crops  # noqa: E402
from scrapercraft.config import AppConfig, LibrarySettings  # noqa: E402
from scrapercraft.models import ImageCandidate, Metadata, SearchResult  # noqa: E402
from scrapercraft.providers.base import BaseProvider, NetworkSettings  # noqa: E402

POSTER_URL = "https://poster.example.test/original.jpg"
FANART_URL = "https://poster.example.test/fanart.jpg"


def make_stripe_landscape(width: int = 1200, height: int = 600) -> bytes:
    """左红 / 中绿 / 右蓝横版图，用于验证裁切锚点。"""
    im = Image.new("RGB", (width, height), (0, 200, 0))
    third = width // 3
    im.paste(Image.new("RGB", (third, height), (220, 20, 20)), (0, 0))
    im.paste(Image.new("RGB", (width - 2 * third, height), (20, 20, 220)), (2 * third, 0))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def make_portrait_poster(width: int = 600, height: int = 900) -> bytes:
    im = Image.new("RGB", (width, height), (180, 120, 40))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=92)
    return buf.getvalue()


class PosterProvider(BaseProvider):
    key = "postertest"
    display_name = "Poster 测试源"
    supports_direct_url = False

    def __init__(self, *, poster: bytes = b"", fanart: bytes = b"",
                 meta: Metadata = None):
        super().__init__(NetworkSettings(interval=0.3))
        self.poster = poster
        self.fanart = fanart
        self.meta = meta

    def search(self, keyword, limit=20):
        title = self.meta.title if self.meta else "ABP-031 测试影片"
        return [SearchResult(provider=self.key, id="abp00031", title=title,
                             year="2013", kind_hint="movie",
                             url="https://poster.example.test/abp00031")]

    def fetch_metadata(self, subject_id):
        if self.meta is not None:
            return self.meta
        return Metadata(
            provider=self.key, id="abp00031", title="ABP-031 测试影片",
            number="ABP-031", actors=["演员A"],
            poster_urls=[POSTER_URL] if self.poster else [],
            fanart_candidates=[ImageCandidate(url=FANART_URL, width=1200, height=600)]
            if self.fanart else [],
        )

    def download_image(self, url, referer=None):
        if url == POSTER_URL:
            return self.poster
        if url == FANART_URL:
            return self.fanart
        raise AssertionError("unexpected url: %s" % url)


class PosterCropHelpersTests(unittest.TestCase):
    def test_crop_poster_right_only_when_wider(self):
        with Image.open(io.BytesIO(make_stripe_landscape())) as im:
            src = im.convert("RGB")
        cropped = images.crop_poster_right(src)
        self.assertEqual(cropped.size, (400, 600))
        self.assertGreater(cropped.getpixel((200, 300))[2], 140, "应取右侧蓝色区域")
        self.assertEqual(src.size, (1200, 600), "原图不被修改")

        portrait = Image.open(io.BytesIO(make_portrait_poster())).convert("RGB")
        kept = images.crop_poster_right(portrait)
        self.assertEqual(kept.size, (600, 900), "竖版海报不裁切")

        tiny = Image.new("RGB", (300, 160), (10, 20, 30))
        self.assertIsNone(images.crop_poster_right(tiny), "裁切后短边不足则拒绝伪造")

    def test_crop_poster_by_box_and_geometry(self):
        with Image.open(io.BytesIO(make_stripe_landscape())) as im:
            src = im.convert("RGB")
        cropped = images.crop_poster_by_box(src, (0.0, 0.0, 1.0 / 3.0, 1.0))
        self.assertEqual(cropped.size, (400, 600))
        self.assertGreater(cropped.getpixel((200, 300))[0], 140, "手工框选左侧红色区域")
        self.assertIsNone(images.crop_poster_by_box(src, (0.0, 0.0, 0.01, 0.01)))
        self.assertIsNone(images.crop_poster_by_box(None, (0.0, 0.0, 1.0, 1.0)))
        right = poster_crops.default_right_box(1200, 600)
        self.assertAlmostEqual(right[0], 2.0 / 3.0, places=6)
        self.assertEqual(right[1:], (0.0, 1.0, 1.0))
        self.assertEqual(poster_crops.default_right_box(600, 900), (0.0, 0.0, 1.0, 1.0))
        fitted = poster_crops.fit_aspect_box((0.0, 0.0, 1.0, 1.0), 2.0 / 3.0, 1200, 600)
        self.assertAlmostEqual((fitted[2] - fitted[0]) * 1200 / ((fitted[3] - fitted[1]) * 600),
                               2.0 / 3.0, places=3)


class LibraryAssetsRedesignTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="poster_redesign_")
        self.root = Path(self._tmp.name)
        self.crop_store = self.root / "poster_crops.json"
        self.landscape = make_stripe_landscape()
        self.portrait = make_portrait_poster()

    def tearDown(self):
        self._tmp.cleanup()

    def _meta(self, *, poster: bool = True):
        return Metadata(
            provider="postertest", id="abp00031", title="ABP-031 测试影片",
            number="ABP-031", actors=["演员A"],
            poster_urls=[POSTER_URL] if poster else [],
            fanart_candidates=[ImageCandidate(url=FANART_URL, width=1200, height=600)],
        )

    def _provider(self, *, poster: bytes = b"", fanart: bytes = b""):
        return PosterProvider(poster=poster, fanart=fanart)

    def test_default_keeps_source_original_without_crop(self):
        provider = self._provider(poster=self.landscape, fanart=self.landscape)
        folder = self.root / "default"
        logs = []
        with mock.patch("scrapercraft.poster_crops._store_path", return_value=self.crop_store):
            result = engine.write_library_assets(
                provider, self._meta(), folder, log=logs.append,
                crop_poster_from_fanart=False,
            )
        self.assertTrue(result.poster_ok)
        self.assertFalse(result.poster_cropped)
        with Image.open(folder / "poster.jpg") as poster:
            self.assertEqual(poster.size, (1200, 600), "默认保留原始海报比例")
            self.assertGreater(poster.convert("RGB").getpixel((60, 300))[0], 140)
        with Image.open(folder / "fanart.jpg") as fanart:
            self.assertEqual(fanart.size, (1200, 600))

    def test_default_uses_source_main_image_when_no_portrait_poster(self):
        provider = self._provider(fanart=self.landscape)
        folder = self.root / "main_image"
        with mock.patch("scrapercraft.poster_crops._store_path", return_value=self.crop_store):
            result = engine.write_library_assets(
                provider, self._meta(poster=False), folder,
                crop_poster_from_fanart=False,
            )
        self.assertTrue(result.poster_ok)
        self.assertFalse(result.poster_cropped)
        with Image.open(folder / "poster.jpg") as poster:
            self.assertEqual(poster.size, (1200, 600), "无竖版海报时使用数据源主图原图")
        with Image.open(folder / "fanart.jpg") as fanart:
            self.assertEqual(fanart.size, (1200, 600))

    def test_auto_crop_right_switch(self):
        provider = self._provider(poster=self.landscape, fanart=self.landscape)
        folder = self.root / "auto"
        logs = []
        with mock.patch("scrapercraft.poster_crops._store_path", return_value=self.crop_store):
            result = engine.write_library_assets(
                provider, self._meta(), folder, log=logs.append,
                crop_poster_from_fanart=True,
            )
        self.assertTrue(result.poster_ok)
        self.assertTrue(result.poster_cropped)
        with Image.open(folder / "poster.jpg") as poster:
            self.assertEqual(poster.size, (400, 600))
            self.assertGreater(poster.convert("RGB").getpixel((200, 300))[2], 140)
        with Image.open(folder / "fanart.jpg") as fanart:
            self.assertEqual(fanart.size, (1200, 600), "fanart 不得被裁切")
        self.assertTrue(any("右侧自动裁切" in line for line in logs), logs)

    def test_auto_crop_right_keeps_portrait_original(self):
        provider = self._provider(poster=self.portrait, fanart=self.landscape)
        folder = self.root / "portrait"
        with mock.patch("scrapercraft.poster_crops._store_path", return_value=self.crop_store):
            result = engine.write_library_assets(
                provider, self._meta(), folder, crop_poster_from_fanart=True,
            )
        self.assertTrue(result.poster_ok)
        self.assertFalse(result.poster_cropped)
        with Image.open(folder / "poster.jpg") as poster:
            self.assertEqual(poster.size, (600, 900))

    def test_manual_crop_overrides_auto_crop(self):
        with mock.patch("scrapercraft.poster_crops._store_path", return_value=self.crop_store):
            poster_crops.save_manual_crop(POSTER_URL, (0.0, 0.0, 1.0 / 3.0, 1.0), "2:3（海报）")
            provider = self._provider(poster=self.landscape, fanart=self.landscape)
            folder = self.root / "manual"
            logs = []
            result = engine.write_library_assets(
                provider, self._meta(), folder, log=logs.append,
                crop_poster_from_fanart=True,
            )
        self.assertTrue(result.poster_cropped)
        with Image.open(folder / "poster.jpg") as poster:
            self.assertEqual(poster.size, (400, 600))
            self.assertGreater(poster.convert("RGB").getpixel((200, 300))[0], 140,
                               "手工选择左侧区域应优先于自动裁切右边")
        self.assertTrue(any("手工选择区域" in line for line in logs), logs)

    def test_manual_crop_via_explicit_box_and_prefix_mode(self):
        provider = self._provider(poster=self.landscape, fanart=self.landscape)
        folder = self.root / "prefix"
        with mock.patch("scrapercraft.poster_crops._store_path", return_value=self.crop_store):
            result = engine.write_assets(
                provider, self._meta(), folder,
                crop_poster_from_fanart=False,
                poster_crop_box=(0.0, 0.0, 1.0 / 3.0, 1.0),
            )
        target = folder / "ABP-031 测试影片-poster.jpg"
        self.assertTrue(target.is_file())
        with Image.open(target) as poster:
            self.assertEqual(poster.size, (400, 600))
            self.assertGreater(poster.convert("RGB").getpixel((200, 300))[0], 140)
        self.assertNotIn(str(target), result.missing)

    def test_watermark_applies_to_final_poster_only(self):
        provider = self._provider(poster=self.landscape, fanart=self.landscape)
        clean_dir = self.root / "clean"
        marked_dir = self.root / "marked"
        with mock.patch("scrapercraft.poster_crops._store_path", return_value=self.crop_store):
            with mock.patch("scrapercraft.images.default_cache_dir", return_value=self.root / "cache_a"):
                engine.write_library_assets(
                    provider, self._meta(), clean_dir,
                    crop_poster_from_fanart=True,
                )
            with mock.patch("scrapercraft.images.default_cache_dir", return_value=self.root / "cache_b"):
                engine.write_library_assets(
                    provider, self._meta(), marked_dir,
                    crop_poster_from_fanart=True,
                    watermark_labels=["破解"],
                )
        clean = Image.open(clean_dir / "poster.jpg").convert("RGB")
        marked = Image.open(marked_dir / "poster.jpg").convert("RGB")
        self.assertEqual(clean.size, marked.size)
        diff = ImageChops.difference(clean, marked).convert("L")
        self.assertGreater(diff.getextrema()[1], 30, "水印应出现在最终裁切后的海报上")
        self.assertEqual((clean_dir / "fanart.jpg").read_bytes(),
                         (marked_dir / "fanart.jpg").read_bytes())


class PosterCropPersistenceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="poster_store_")
        self.path = Path(self._tmp.name) / "poster_crops.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_save_get_delete(self):
        with mock.patch("scrapercraft.poster_crops._store_path", return_value=self.path):
            self.assertIsNone(poster_crops.get_manual_crop(POSTER_URL))
            self.assertIsNotNone(poster_crops.save_manual_crop(
                POSTER_URL, (0.2, 0.1, 0.8, 0.9), "3:4"))
            entry = poster_crops.get_manual_crop(POSTER_URL)
            self.assertEqual(entry["aspect"], "3:4")
            for got, want in zip(entry["box"], (0.2, 0.1, 0.8, 0.9)):
                self.assertAlmostEqual(got, want, places=4)
            self.assertTrue(poster_crops.delete_manual_crop(POSTER_URL))
            self.assertIsNone(poster_crops.get_manual_crop(POSTER_URL))
            self.assertFalse(poster_crops.delete_manual_crop(POSTER_URL))

    def test_corrupted_store_is_ignored(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{broken json", encoding="utf-8")
        with mock.patch("scrapercraft.poster_crops._store_path", return_value=self.path):
            self.assertIsNone(poster_crops.get_manual_crop(POSTER_URL))
            self.assertIsNotNone(poster_crops.save_manual_crop(POSTER_URL, (0.1, 0.1, 0.9, 0.9)))
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.assertEqual(len(data), 1)


class ConfigDefaultsTests(unittest.TestCase):
    def test_default_off_and_alias_roundtrip(self):
        self.assertFalse(LibrarySettings().poster_auto_crop_right)
        self.assertFalse(LibrarySettings().poster_crop_from_fanart)
        legacy = LibrarySettings.from_dict({"poster_crop_from_fanart": True})
        self.assertFalse(legacy.poster_auto_crop_right, "旧配置不继承历史开启值，默认不裁切")
        on = LibrarySettings.from_dict({"poster_auto_crop_right": True})
        self.assertTrue(on.poster_crop_from_fanart)
        data = AppConfig.from_dict({"library": {"poster_auto_crop_right": True}}).to_dict()
        self.assertIs(data["library"]["poster_auto_crop_right"], True)
        self.assertIs(data["library"]["poster_crop_from_fanart"], True)
        self.assertTrue(AppConfig.from_dict(data).library.poster_auto_crop_right)


if __name__ == "__main__":
    unittest.main()
