# -*- coding: utf-8 -*-
"""Poster 自动裁切右边开关与兼容链路测试（离线）。

规则：
- 默认使用数据源提供的原始海报（无竖版海报时取数据源主图原图），不裁切、不改比例；
- 仅当“自动裁切右边”开关启用时，从原图右侧按 2:3 裁切生成 Poster；
- 原 Fanart / 原始海报文件与像素保持不变，不把横版主图改写为竖版；
- 竖版 Poster 或尺寸不足时永不强行裁切；
- JavBus bigImage 为整张 DVD 封面（封底+书脊+正面），自动裁切取右侧正面。
"""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft import engine, images, organizer, pipeline  # noqa: E402
from scrapercraft.config import AppConfig, LibrarySettings, NetworkSettings  # noqa: E402
from scrapercraft.models import ImageCandidate, Metadata, SearchResult  # noqa: E402
from scrapercraft.providers.base import BaseProvider  # noqa: E402
from scrapercraft.taskstore import FAIL_IMAGE, TaskStore  # noqa: E402

POSTER_URL = "https://crop.example.test/poster.jpg"
FANART_URL = "https://crop.example.test/fanart.jpg"


def make_stripe_landscape(width: int = 1200, height: int = 600) -> bytes:
    """横版三色图：左红 / 中绿 / 右蓝，用于验证不同裁切锚点。"""
    im = Image.new("RGB", (width, height), (0, 200, 0))
    third = width // 3
    left = Image.new("RGB", (third, height), (220, 20, 20))
    right = Image.new("RGB", (width - 2 * third, height), (20, 20, 220))
    im.paste(left, (0, 0))
    im.paste(right, (2 * third, 0))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def make_portrait_poster(width: int = 600, height: int = 900) -> bytes:
    im = Image.new("RGB", (width, height), (180, 120, 40))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=92)
    return buf.getvalue()


class CropProvider(BaseProvider):
    """离线测试 Provider：poster 可失败/无效，fanart 返回指定横版图。"""

    key = "croptest"
    display_name = "裁切测试源"
    supports_direct_url = False

    def __init__(self, *, poster_ok: bool = False, fanart: bytes = b"",
                 anchor: str = "center", meta: Metadata = None):
        super().__init__(NetworkSettings(interval=0.3))
        self.poster_ok = bool(poster_ok)
        self.fanart = fanart
        self.poster_crop_anchor = anchor
        self.meta = meta
        self.calls = []

    def search(self, keyword, limit=20):
        title = self.meta.title if self.meta is not None else "ABP-031 测试影片"
        return [SearchResult(provider=self.key, id="abp00031", title=title, year="2013",
                             sub_title="", kind_hint="movie",
                             url="https://crop.example.test/abp00031")]

    def fetch_metadata(self, subject_id):
        if self.meta is not None:
            return self.meta
        return Metadata(provider=self.key, id=str(subject_id), title="ABP-031 测试影片",
                        number="ABP-031", actors=["演员A"],
                        poster_urls=[POSTER_URL],
                        fanart_candidates=[ImageCandidate(url=FANART_URL,
                                                          width=1200, height=600)])

    def download_image(self, url, referer=None):
        self.calls.append(url)
        if url == POSTER_URL:
            if self.poster_ok:
                return make_portrait_poster()
            return b"<html>not an image</html>" * 30
        if url == FANART_URL:
            return self.fanart
        raise AssertionError("unexpected url: %s" % url)


class CropHelperTests(unittest.TestCase):
    def test_crop_aspect_and_anchors(self):
        raw = make_stripe_landscape()
        with Image.open(io.BytesIO(raw)) as im:
            src = im.convert("RGB")
        center = images.crop_fanart_to_poster(src, "center")
        left = images.crop_fanart_to_poster(src, "left")
        right = images.crop_fanart_to_poster(src, "right")
        self.assertEqual(center.size, (400, 600))
        self.assertAlmostEqual(center.width / center.height, 2 / 3, places=3)
        self.assertEqual(left.size, (400, 600))
        self.assertEqual(right.size, (400, 600))
        # 中心像素颜色对应锚点
        self.assertGreater(center.getpixel((200, 300))[1], 140)
        self.assertGreater(left.getpixel((200, 300))[0], 140)
        self.assertGreater(right.getpixel((200, 300))[2], 140)
        # 原图不被修改
        self.assertEqual(src.size, (1200, 600))

    def test_crop_rejects_portrait_and_tiny_images(self):
        portrait = Image.new("RGB", (600, 900), (10, 20, 30))
        self.assertIsNone(images.crop_fanart_to_poster(portrait))
        # 横版但裁切后短边 107 < 150：拒绝
        tiny = Image.new("RGB", (300, 160), (10, 20, 30))
        self.assertIsNone(images.crop_fanart_to_poster(tiny))
        self.assertIsNone(images.crop_fanart_to_poster(None))


class LibraryAssetsCropTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="crop_test_")
        self.root = Path(self._tmp.name)
        self.fanart = make_stripe_landscape()
        self.meta = Metadata(provider="croptest", id="abp00031", title="ABP-031 测试影片",
                             number="ABP-031", actors=["演员A"],
                             poster_urls=[POSTER_URL],
                             fanart_candidates=[ImageCandidate(url=FANART_URL,
                                                               width=1200, height=600)])

    def tearDown(self):
        self._tmp.cleanup()

    def test_crop_enabled_generates_portrait_poster_and_keeps_fanart_landscape(self):
        provider = CropProvider(poster_ok=False, fanart=self.fanart, anchor="right", meta=self.meta)
        folder = self.root / "on"
        logs = []
        result = engine.write_library_assets(provider, self.meta, folder,
                                             log=logs.append, crop_poster_from_fanart=True)
        self.assertTrue(result.poster_ok)
        self.assertTrue(result.poster_cropped)
        self.assertTrue(result.fanart_ok)
        self.assertNotIn("poster.jpg", result.missing)
        self.assertTrue((folder / "poster.jpg").is_file())
        with Image.open(folder / "poster.jpg") as poster:
            self.assertEqual(poster.size, (400, 600))
            # right 锚点裁到右侧蓝色区域
            self.assertGreater(poster.convert("RGB").getpixel((200, 300))[2], 140)
        with Image.open(folder / "fanart.jpg") as fanart:
            self.assertEqual(fanart.size, (1200, 600))
            rgb = fanart.convert("RGB")
            # 原 Fanart 仍完整保留左红右蓝，未被裁成竖版
            self.assertGreater(rgb.getpixel((60, 300))[0], 140)
            self.assertGreater(rgb.getpixel((1140, 300))[2], 140)
        self.assertTrue(any("右侧自动裁切" in line for line in logs), logs)

    def test_auto_crop_right_ignores_provider_anchor(self):
        """自动裁切右边固定取右侧，不再受 Provider 的 center/left 锚点影响。"""
        provider = CropProvider(poster_ok=False, fanart=self.fanart, anchor="center", meta=self.meta)
        folder = self.root / "right"
        result = engine.write_library_assets(provider, self.meta, folder,
                                             crop_poster_from_fanart=True)
        self.assertTrue(result.poster_cropped)
        with Image.open(folder / "poster.jpg") as poster:
            self.assertGreater(poster.convert("RGB").getpixel((200, 300))[2], 140)

    def test_crop_disabled_keeps_source_original(self):
        """关闭自动裁切右边时保留数据源主图原图，不裁切、不改比例。"""
        provider = CropProvider(poster_ok=False, fanart=self.fanart, meta=self.meta)
        folder = self.root / "off"
        result = engine.write_library_assets(provider, self.meta, folder,
                                             crop_poster_from_fanart=False)
        self.assertTrue(result.poster_ok)
        self.assertFalse(result.poster_cropped)
        self.assertNotIn("poster.jpg", result.missing)
        with Image.open(folder / "poster.jpg") as poster:
            self.assertEqual(poster.size, (1200, 600))
        self.assertTrue((folder / "fanart.jpg").is_file())

    def test_valid_portrait_poster_never_cropped(self):
        provider = CropProvider(poster_ok=True, fanart=self.fanart, meta=self.meta)
        folder = self.root / "native"
        result = engine.write_library_assets(provider, self.meta, folder,
                                             crop_poster_from_fanart=True)
        self.assertTrue(result.poster_ok)
        self.assertFalse(result.poster_cropped)
        with Image.open(folder / "poster.jpg") as poster:
            self.assertEqual(poster.size, (600, 900))

    def test_tiny_source_kept_original_instead_of_fake_crop(self):
        """小尺寸原图不伪造裁切：保留原图；若开启自动裁切也安全回退原图。"""
        tiny = make_stripe_landscape(300, 160)
        provider = CropProvider(poster_ok=False, fanart=tiny, meta=self.meta)
        folder = self.root / "tiny"
        result = engine.write_library_assets(provider, self.meta, folder,
                                             crop_poster_from_fanart=True)
        self.assertTrue(result.poster_ok)
        self.assertFalse(result.poster_cropped)
        with Image.open(folder / "poster.jpg") as poster:
            self.assertEqual(poster.size, (300, 160))

    def test_watermark_only_on_cropped_poster_not_fanart(self):
        clean_dir = self.root / "clean"
        marked_dir = self.root / "marked"
        cache_a = self.root / "cache_a"
        cache_b = self.root / "cache_b"
        provider = CropProvider(poster_ok=False, fanart=self.fanart, anchor="center", meta=self.meta)
        with mock.patch("scrapercraft.images.default_cache_dir", return_value=cache_a):
            engine.write_library_assets(provider, self.meta, clean_dir,
                                        crop_poster_from_fanart=True)
        with mock.patch("scrapercraft.images.default_cache_dir", return_value=cache_b):
            engine.write_library_assets(provider, self.meta, marked_dir,
                                        crop_poster_from_fanart=True,
                                        watermark_labels=["破解"])
        from PIL import ImageChops
        clean_poster = Image.open(clean_dir / "poster.jpg").convert("RGB")
        marked_poster = Image.open(marked_dir / "poster.jpg").convert("RGB")
        self.assertEqual(clean_poster.size, marked_poster.size)
        diff = ImageChops.difference(clean_poster, marked_poster).convert("L")
        self.assertIsNotNone(diff.getbbox(), "裁切生成的 poster 应同样应用水印")
        self.assertGreater(diff.getextrema()[1], 30, "水印应在裁切生成的 poster 上可见")
        self.assertEqual((clean_dir / "fanart.jpg").read_bytes(),
                         (marked_dir / "fanart.jpg").read_bytes(),
                         "fanart 不应被水印或裁切改写")

    def test_prefix_mode_write_assets_honors_switch(self):
        meta = Metadata(provider="croptest", id="abp00031", title="ABP-031 测试影片",
                        number="ABP-031", actors=["演员A"],
                        poster_urls=[POSTER_URL],
                        fanart_candidates=[ImageCandidate(url=FANART_URL)])
        on_dir = self.root / "prefix_on"
        provider_on = CropProvider(poster_ok=False, fanart=self.fanart, anchor="right")
        res_on = engine.write_assets(provider_on, meta, on_dir,
                                     crop_poster_from_fanart=True)
        self.assertTrue((on_dir / "ABP-031 测试影片-poster.jpg").is_file())
        self.assertNotIn(str(on_dir / "ABP-031 测试影片-poster.jpg"), res_on.missing)
        with Image.open(on_dir / "ABP-031 测试影片-poster.jpg") as poster:
            self.assertEqual(poster.size, (400, 600))
        with Image.open(on_dir / "ABP-031 测试影片-fanart.jpg") as fanart:
            self.assertEqual(fanart.size, (1200, 600))

        off_dir = self.root / "prefix_off"
        provider_off = CropProvider(poster_ok=False, fanart=self.fanart, anchor="right")
        res_off = engine.write_assets(provider_off, meta, off_dir,
                                      crop_poster_from_fanart=False)
        self.assertTrue((off_dir / "ABP-031 测试影片-poster.jpg").is_file())
        self.assertNotIn(str(off_dir / "ABP-031 测试影片-poster.jpg"), res_off.missing)
        with Image.open(off_dir / "ABP-031 测试影片-poster.jpg") as poster:
            self.assertEqual(poster.size, (1200, 600))


class CropConfigAndPlumbingTests(unittest.TestCase):
    def test_config_default_and_roundtrip(self):
        self.assertFalse(LibrarySettings().poster_auto_crop_right, "默认保留原始海报不裁切")
        self.assertFalse(LibrarySettings().poster_crop_from_fanart)
        old = LibrarySettings.from_dict({"lock_nfo": False})
        self.assertFalse(old.poster_auto_crop_right, "旧配置缺字段时默认关闭")
        legacy_on = LibrarySettings.from_dict({"poster_crop_from_fanart": True})
        self.assertFalse(legacy_on.poster_auto_crop_right, "旧配置不继承历史开启值")
        on = LibrarySettings.from_dict({"poster_auto_crop_right": True})
        self.assertTrue(on.poster_crop_from_fanart)
        data = AppConfig.from_dict({"library": {"poster_auto_crop_right": True}}).to_dict()
        self.assertIs(data["library"]["poster_auto_crop_right"], True)
        self.assertIs(data["library"]["poster_crop_from_fanart"], True)
        self.assertIs(AppConfig.from_dict(data).library.poster_auto_crop_right, True)

    def _run_pipeline(self, folder: Path, crop: bool):
        meta = Metadata(provider="croptest", id="abp00031", title="ABP-031 测试影片",
                        number="ABP-031", actors=["演员A"],
                        poster_urls=[POSTER_URL],
                        fanart_candidates=[ImageCandidate(url=FANART_URL,
                                                          width=1200, height=600)])
        provider = CropProvider(poster_ok=False, fanart=make_stripe_landscape(800, 539),
                                anchor="right", meta=meta)
        root = folder / ("on" if crop else "off")
        root.mkdir(parents=True, exist_ok=True)
        video = root / "ABP-031.mp4"
        video.write_bytes(b"video-bytes")
        out = root / "out"
        store = TaskStore(str(root / "tasks.db"))
        try:
            res = pipeline.process_video(store, provider, video, out,
                                         crop_poster_from_fanart=crop)
        finally:
            store.close()
        return res, out, video

    def test_pipeline_forwards_crop_switch(self):
        with tempfile.TemporaryDirectory(prefix="crop_pipe_") as td:
            root = Path(td)
            ok, out_on, src_on = self._run_pipeline(root, True)
            self.assertTrue(ok["ok"], ok)
            target = Path(str(ok["task"]["output_path"])).parent
            self.assertTrue((target / "poster.jpg").is_file())
            self.assertTrue((target / "fanart.jpg").is_file())
            self.assertFalse(src_on.exists())
            with Image.open(target / "poster.jpg") as poster:
                self.assertEqual(poster.size, (359, 539))
            with Image.open(target / "fanart.jpg") as fanart:
                self.assertEqual(fanart.size, (800, 539))

            ok_off, _out_off, src_off = self._run_pipeline(root, False)
            self.assertTrue(ok_off["ok"], ok_off)
            target_off = Path(str(ok_off["task"]["output_path"])).parent
            self.assertTrue((target_off / "poster.jpg").is_file())
            with Image.open(target_off / "poster.jpg") as poster:
                self.assertEqual(poster.size, (800, 539), "关闭开关保留数据源主图原图")
            self.assertFalse(src_off.exists())

    def test_organizer_forwards_crop_switch(self):
        with tempfile.TemporaryDirectory(prefix="crop_org_") as td:
            root = Path(td)
            meta = Metadata(provider="croptest", id="abp00031", title="ABP-031 测试影片",
                            number="ABP-031", actors=["演员A"],
                            poster_urls=[POSTER_URL],
                            fanart_candidates=[ImageCandidate(url=FANART_URL)])
            for crop, name in ((True, "on"), (False, "off")):
                work = root / name
                work.mkdir()
                video = work / "ABP-031.mp4"
                video.write_bytes(b"video-bytes")
                provider = CropProvider(poster_ok=False, fanart=make_stripe_landscape(800, 539),
                                        anchor="right", meta=meta)
                out = work / "out"
                outcome = organizer.organize_video(provider, meta, video, out,
                                                   crop_poster_from_fanart=crop)
                self.assertTrue(outcome.ok, outcome.detail)
                target = Path(outcome.target_dir)
                self.assertTrue((target / "poster.jpg").is_file())
                with Image.open(target / "poster.jpg") as poster:
                    self.assertEqual(poster.size, (359, 539) if crop else (800, 539))
                self.assertFalse(video.exists())

    def test_javbus_plugin_declares_right_anchor(self):
        import importlib.util
        plugin = BASE / "dist" / "providers" / "jav.py"
        spec = importlib.util.spec_from_file_location("_jav_crop_test", plugin)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.JavBusProvider.poster_crop_anchor, "right")
        provider = module.JavBusProvider()
        self.assertEqual(provider.poster_crop_anchor, "right")


if __name__ == "__main__":
    unittest.main()
