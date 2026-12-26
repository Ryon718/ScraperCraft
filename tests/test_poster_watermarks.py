# -*- coding: utf-8 -*-
"""Poster 关键词水印与右下角分辨率角标测试（离线）。"""

import json
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from scrapercraft import config, organizer, poster_watermarks, video_attributes
from scrapercraft.engine import write_library_assets
from scrapercraft.images import (
    apply_poster_watermark,
    load_image_file,
    save_poster_with_watermark,
    watermark_original_path,
)
from scrapercraft.models import Metadata


class _DummyProvider:
    key = "dummy"

    def download_image(self, url, referer=""):
        return None


class PosterWatermarkRulesTest(unittest.TestCase):
    def test_parse_keywords(self):
        self.assertEqual(
            poster_watermarks.parse_keywords(" LTX，破解; 中字、LTX\n无码 "),
            ["LTX", "破解", "中字", "无码"],
        )
        self.assertEqual(poster_watermarks.parse_keywords([" LTX ", "ltx", ""]), ["LTX"])
        self.assertEqual(poster_watermarks.parse_keywords(""), [])
        self.assertEqual(poster_watermarks.parse_keywords(None), [])

    def test_match_keywords_case_and_nfkc(self):
        self.assertTrue(poster_watermarks.match_keywords("SNOS-469-LTX.mkv", ["ltx"]))
        self.assertTrue(poster_watermarks.match_keywords("ＡＢＰ－０３１ 破解 中字", ["破解"]))
        self.assertFalse(poster_watermarks.match_keywords("SNOS-469.mkv", ["LTX"]))
        self.assertFalse(poster_watermarks.match_keywords("SNOS-469-LTX.mkv", []))

    def test_resolve_labels_stack_with_existing_attributes(self):
        groups = {
            "ltx_keywords": ["LTX"],
            "crack_keywords": ["FIX", "破解"],
            "subtitle_keywords": ["中字"],
        }
        # 现有识别（中文字幕 + 破解）保留，自定义关键词叠加 LTX
        self.assertEqual(
            poster_watermarks.resolve_watermark_labels(
                "SNOS-469-LTX.UC", groups, base_labels=["破解", "中文字幕"]
            ),
            ["中文字幕", "破解", "LTX"],
        )
        # 自定义补充新标签，顺序固定且不重复
        self.assertEqual(
            poster_watermarks.resolve_watermark_labels(
                "MOVIE-FIX-中字", groups, base_labels=None
            ),
            ["中文字幕", "破解"],
        )
        self.assertEqual(
            poster_watermarks.resolve_watermark_labels("PLAIN.mkv", groups), []
        )
        # 旧识别仍可独立工作（叠加兼容）
        attrs = video_attributes.attributes_for_video("SNOS-469.restored.UC.mkv")
        self.assertEqual(attrs.watermark_labels, ["中文字幕", "破解"])
        self.assertEqual(poster_watermarks.resolve_watermark_labels(
            "SNOS-469.restored.UC.mkv",
            {"ltx_keywords": [], "crack_keywords": [], "subtitle_keywords": []},
            base_labels=attrs.watermark_labels), ["中文字幕", "破解"])

    def test_resolution_label(self):
        cases = (
            (3840, 2160, "4K"), (2560, 1440, "1080P"), (1920, 1080, "1080P"),
            (1280, 720, "720P"), (854, 480, "480P"), (7680, 4320, "8K"),
            (0, 0, ""), (None, None, ""), (320, 240, ""),
        )
        for w, h, expected in cases:
            self.assertEqual(poster_watermarks.resolution_label(w, h), expected, (w, h))

    def test_library_settings_roundtrip(self):
        default = config.LibrarySettings()
        self.assertEqual(default.poster_watermark_ltx_keywords, ["LTX"])
        self.assertFalse(default.poster_watermark_resolution)
        data = {
            "poster_watermark_ltx_keywords": "LEAK, LTX",
            "poster_watermark_crack_keywords": "破解, FIX",
            "poster_watermark_subtitle_keywords": "",
            "poster_watermark_resolution": True,
        }
        lib = config.LibrarySettings.from_dict(data)
        self.assertEqual(lib.poster_watermark_ltx_keywords, ["LEAK", "LTX"])
        self.assertEqual(lib.poster_watermark_crack_keywords, ["破解", "FIX"])
        self.assertEqual(lib.poster_watermark_subtitle_keywords, [])
        self.assertTrue(lib.poster_watermark_resolution)
        restored = config.LibrarySettings.from_dict(json.loads(json.dumps(lib.to_dict())))
        self.assertEqual(restored.to_dict(), lib.to_dict())
        # 旧配置缺字段时保留默认预设
        old = config.LibrarySettings.from_dict({"lock_nfo": True})
        self.assertEqual(old.poster_watermark_ltx_keywords, ["LTX"])
        self.assertFalse(old.poster_watermark_resolution)


class PosterWatermarkDrawingTest(unittest.TestCase):
    def test_ltx_and_resolution_badge_pixels(self):
        base = Image.new("RGB", (400, 600), (10, 10, 10))
        out = apply_poster_watermark(base, ["LTX", "中文字幕", "破解"], resolution="1080P")
        self.assertEqual(out.size, base.size)
        self.assertEqual(base.getpixel((380, 580)), (10, 10, 10), "不修改传入图像")
        # 右上角斜角标签区域出现非底色像素
        top_right_changed = any(
            out.getpixel((x, y)) != (10, 10, 10)
            for x in range(180, 400, 4) for y in range(0, 220, 4)
        )
        self.assertTrue(top_right_changed)
        # 右下角分辨率角标区域出现非底色像素
        bottom_right_changed = any(
            out.getpixel((x, y)) != (10, 10, 10)
            for x in range(280, 400, 4) for y in range(540, 600, 4)
        )
        self.assertTrue(bottom_right_changed)

    def test_resolution_only_and_no_watermark(self):
        base = Image.new("RGB", (400, 600), (10, 10, 10))
        same = apply_poster_watermark(base, [])
        self.assertEqual(same.getpixel((10, 10)), (10, 10, 10))
        self.assertEqual(same.getbbox(), base.getbbox())
        only_res = apply_poster_watermark(base, [], resolution="4K")
        self.assertTrue(any(
            only_res.getpixel((x, y)) != (10, 10, 10)
            for x in range(280, 400, 4) for y in range(540, 600, 4)
        ))

    def test_save_poster_with_watermark_keeps_clean_original(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "poster.jpg"
            base = Image.new("RGB", (400, 600), (18, 18, 18))
            save_poster_with_watermark(base, target, ["LTX"], resolution="720P",
                                       cache_root=root / "cache")
            clean = watermark_original_path(target, root / "cache")
            with Image.open(clean) as im:
                self.assertEqual(im.convert("RGB").getpixel((380, 580)), (18, 18, 18))
            with Image.open(target) as im:
                self.assertTrue(any(
                    im.convert("RGB").getpixel((x, y)) != (18, 18, 18)
                    for x in range(280, 400, 4) for y in range(540, 600, 4)
                ))


class PosterWatermarkEngineTest(unittest.TestCase):
    def test_write_library_assets_with_resolution_watermark(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "movie"
            meta = Metadata(id="SNOS-469", title="测试影片", provider="dummy")
            src = Image.new("RGB", (400, 600), (24, 24, 24))
            with mock.patch("scrapercraft.engine._fetch_poster_source",
                            return_value=(src, "https://example.test/poster.jpg")), \
                 mock.patch("scrapercraft.engine._fetch_landscape_image", return_value=None), \
                 mock.patch("scrapercraft.engine.write_nfo", return_value=None):
                result = write_library_assets(
                    _DummyProvider(), meta, folder,
                    watermark_labels=["LTX", "中文字幕"],
                    watermark_resolution="1080P",
                )
            self.assertTrue(result.poster_ok)
            with Image.open(folder / "poster.jpg") as im:
                rgb = im.convert("RGB")
                self.assertTrue(any(
                    rgb.getpixel((x, y)) != (24, 24, 24)
                    for x in range(280, 400, 4) for y in range(540, 600, 4)
                ), "右下角应绘制分辨率角标")


class PosterWatermarkOrganizerTest(unittest.TestCase):
    def test_organize_applies_custom_keywords_and_resolution(self):
        import tempfile
        from scrapercraft.providers.base import BaseProvider

        class FakeProvider(BaseProvider):
            key = "fake"
            display_name = "Fake"
            image_role_aliases = {"fanart": "poster", "thumb": "poster"}

            def search(self, keyword, limit=20):
                return []

            def fetch_metadata(self, subject_id):
                return None

            def download_image(self, url, referer=""):
                return b""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "SNOS-469-LTX-FIX-中字.mp4"
            video.write_bytes(b"fake-video")
            meta = Metadata(provider="fake", id="SNOS-469", title="测试影片",
                            poster_urls=["https://example.test/poster.jpg"])
            src = Image.new("RGB", (400, 600), (24, 24, 24))
            wm_cfg = config.LibrarySettings(
                poster_watermark_ltx_keywords=["LTX"],
                poster_watermark_crack_keywords=["FIX"],
                poster_watermark_subtitle_keywords=["中字"],
                poster_watermark_resolution=True,
            )
            probe = mock.Mock(ok=True, width=1920, height=1080, reason="")
            attrs = video_attributes.attributes_for_video(video)
            with mock.patch("scrapercraft.engine._fetch_poster_source",
                            return_value=(src, "https://example.test/poster.jpg")), \
                 mock.patch("scrapercraft.media_info.probe_video", return_value=probe), \
                 mock.patch("scrapercraft.images.default_cache_dir", return_value=root / "cache"):
                outcome = organizer.organize_video(
                    FakeProvider(), meta, video, root / "out",
                    log=lambda msg: None,
                    poster_watermark=wm_cfg, attributes=attrs,
                )
            self.assertTrue(outcome.ok, outcome.reason)
            self.assertEqual(attrs.watermark_labels, ["中文字幕", "破解", "LTX"])
            poster = load_image_file(Path(outcome.target_dir) / "poster.jpg")
            self.assertEqual(poster.size, (400, 600))
            self.assertTrue(any(
                poster.getpixel((x, y)) != (24, 24, 24)
                for x in range(280, 400, 4) for y in range(540, 600, 4)
            ), "右下角应出现 1080P 分辨率角标")


if __name__ == "__main__":
    unittest.main()
