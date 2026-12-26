# -*- coding: utf-8 -*-
"""手动裁切弹窗自定义水印离线测试（持久化 / 绘制 / 整理链路 / GUI 控件）。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft import config, organizer, poster_crops, poster_watermarks  # noqa: E402
from scrapercraft.images import apply_poster_watermark, save_jpeg  # noqa: E402
from scrapercraft.models import Metadata  # noqa: E402
from scrapercraft.providers.base import BaseProvider  # noqa: E402


class _FakeProvider(BaseProvider):
    key = "fake"
    display_name = "Fake"
    image_role_aliases = {"fanart": "poster", "thumb": "poster"}

    def search(self, keyword, limit=20):
        return []

    def fetch_metadata(self, subject_id):
        return None

    def download_image(self, url, referer=""):
        return b""


class PosterCropWatermarkRulesTest(unittest.TestCase):
    def test_parse_custom_labels(self):
        self.assertEqual(
            poster_watermarks.parse_custom_labels("专属字样, 破解；LTX / 专属字样\n无码"),
            ["专属字样", "破解", "LTX"],
        )
        self.assertEqual(poster_watermarks.parse_custom_labels(""), [])
        self.assertEqual(poster_watermarks.parse_custom_labels("ABCDEFGHIJKLMNOP"), ["ABCDEFGHIJKL"])

    def test_normalize_watermark(self):
        wm = poster_crops.normalize_watermark({
            "custom_text": "自制, LTX, 自制",
            "quick_labels": ["LTX", "破解", "未知标签"],
            "resolution": True,
        })
        self.assertEqual(wm["custom_text"], "自制, LTX")
        self.assertEqual(wm["quick_labels"], ["破解", "LTX"])
        self.assertTrue(wm["resolution"])
        self.assertEqual(
            poster_crops.normalize_watermark(None),
            {"custom_text": "", "quick_labels": [], "resolution": False},
        )

    def test_persist_roundtrip_and_legacy_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = root / "poster_crops.json"
            url = "https://example.test/poster.jpg"
            with mock.patch("scrapercraft.poster_crops._store_path", return_value=store):
                self.assertIsNone(poster_crops.get_manual_crop(url))
                saved = poster_crops.save_manual_crop(
                    url, (0.3, 0.0, 1.0, 1.0), "2:3（海报）",
                    watermark={"custom_text": "专属字样", "quick_labels": ["LTX"], "resolution": True},
                )
                self.assertEqual(saved["watermark"]["custom_text"], "专属字样")
                loaded = poster_crops.get_manual_crop(url)
                self.assertEqual(loaded["watermark"]["quick_labels"], ["LTX"])
                self.assertTrue(loaded["watermark"]["resolution"])
                # 只更新裁切框时保留原有水印配置
                poster_crops.save_manual_crop(url, (0.2, 0.0, 1.0, 1.0), "自由比例")
                loaded2 = poster_crops.get_manual_crop(url)
                self.assertEqual(loaded2["box"], [0.2, 0.0, 1.0, 1.0])
                self.assertEqual(loaded2["watermark"]["custom_text"], "专属字样")
                # 旧记录无 watermark 键 -> 返回 None，沿用设置页默认规则
                import json
                data = json.loads(store.read_text(encoding="utf-8"))
                key = poster_crops._url_key(url)
                data[key].pop("watermark")
                store.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                self.assertIsNone(poster_crops.get_manual_crop(url)["watermark"])

    def test_custom_text_draws_without_resizing(self):
        base = Image.new("RGB", (400, 600), (10, 10, 10))
        plain = apply_poster_watermark(base, [], custom_text="")
        marked = apply_poster_watermark(base, ["LTX"], resolution="1080P", custom_text="专属字样")
        self.assertEqual(marked.size, plain.size)
        # 左上角自定义文字胶囊出现非底色像素
        self.assertTrue(any(
            marked.getpixel((x, y)) != (10, 10, 10)
            for x in range(0, 200, 4) for y in range(0, 140, 4)
        ))
        # 右上角斜角快捷标签出现非底色像素
        self.assertTrue(any(
            marked.getpixel((x, y)) != (10, 10, 10)
            for x in range(260, 400, 4) for y in range(0, 180, 4)
        ))
        # 右下角分辨率角标
        self.assertTrue(any(
            marked.getpixel((x, y)) != (10, 10, 10)
            for x in range(280, 400, 4) for y in range(540, 600, 4)
        ))
        # 底图本身不被修改
        self.assertEqual(base.getpixel((10, 10)), (10, 10, 10))

    def test_custom_text_respects_max_entries(self):
        base = Image.new("RGB", (400, 600), (10, 10, 10))
        out = apply_poster_watermark(
            base, ["中文字幕", "破解", "LTX"], custom_text="甲, 乙, 丙, 丁"
        )
        self.assertEqual(out.size, (400, 600))


class PosterCropWatermarkOrganizerTest(unittest.TestCase):
    def test_organize_applies_saved_manual_watermark(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "SNOS-469.mp4"
            video.write_bytes(b"fake-video")
            url = "https://example.test/poster.jpg"
            meta = Metadata(provider="fake", id="SNOS-469", title="测试影片", poster_urls=[url])
            src = Image.new("RGB", (400, 600), (24, 24, 24))
            store = root / "poster_crops.json"
            with mock.patch("scrapercraft.poster_crops._store_path", return_value=store):
                poster_crops.save_manual_crop(
                    url, (0.2, 0.0, 1.0, 1.0), "2:3（海报）",
                    watermark={"custom_text": "专属字样", "quick_labels": ["LTX"], "resolution": True},
                )
                probe = mock.Mock(ok=True, width=1920, height=1080, reason="")
                with mock.patch("scrapercraft.engine._fetch_poster_source",
                                return_value=(src, url)), \
                     mock.patch("scrapercraft.media_info.probe_video", return_value=probe), \
                     mock.patch("scrapercraft.images.default_cache_dir", return_value=root / "cache"):
                    outcome = organizer.organize_video(
                        _FakeProvider(), meta, video, root / "out",
                        log=lambda msg: None,
                        poster_watermark=config.LibrarySettings(poster_watermark_resolution=False),
                    )
            self.assertTrue(outcome.ok, outcome.reason)
            poster = Image.open(Path(outcome.target_dir) / "poster.jpg").convert("RGB")
            self.assertEqual(poster.size, (320, 600), "手工裁切框应生效")
            # 自定义快捷标签 LTX（右上角）
            self.assertTrue(any(
                poster.getpixel((x, y)) != (24, 24, 24)
                for x in range(160, 320, 4) for y in range(0, 220, 4)
            ))
            # 自定义文字胶囊（左上角）
            self.assertTrue(any(
                poster.getpixel((x, y)) != (24, 24, 24)
                for x in range(0, 160, 4) for y in range(0, 120, 4)
            ))
            # 手工水印记录中的分辨率角标覆盖设置页关闭状态
            self.assertTrue(any(
                poster.getpixel((x, y)) != (24, 24, 24)
                for x in range(220, 320, 4) for y in range(540, 600, 4)
            ))


class PosterCropDialogWatermarkGuiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import tkinter as tk
        cls._tk = tk.Tk()
        cls._tk.withdraw()

    @classmethod
    def tearDownClass(cls):
        cls._tk.destroy()

    def test_dialog_collects_and_clears_watermark(self):
        from scrapercraft.poster_crop_dialog import PosterCropDialog
        saved = []
        src = Image.new("RGB", (1200, 600), (0, 200, 0))
        dlg = PosterCropDialog(
            self._tk, src,
            watermark={"custom_text": "专属字样", "quick_labels": ["LTX"], "resolution": True},
            on_save=lambda box, aspect, wm: saved.append((box, aspect, wm)),
        )
        self.assertEqual(dlg._wm_custom_var.get(), "专属字样")
        self.assertTrue(dlg._wm_quick_vars["LTX"].get())
        self.assertTrue(dlg._wm_res_var.get())
        dlg._wm_custom_var.set("自制, 破解, 专属字样")
        dlg._wm_quick_vars["破解"].set(True)
        dlg._clear_watermark()
        self.assertEqual(dlg._collect_watermark(),
                         {"custom_text": "", "quick_labels": [], "resolution": False})
        dlg._wm_custom_var.set("自制, LTX")
        dlg._wm_quick_vars["中文字幕"].set(True)
        dlg._wm_res_var.set(True)
        dlg._save()
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0][2], {
            "custom_text": "自制, LTX",
            "quick_labels": ["中文字幕"],
            "resolution": True,
        })

    def test_dialog_backward_compatible_two_arg_callback(self):
        from scrapercraft.poster_crop_dialog import PosterCropDialog
        saved = []
        dlg = PosterCropDialog(
            self._tk, Image.new("RGB", (1200, 600), (0, 200, 0)),
            on_save=lambda box, aspect: saved.append((box, aspect)),
        )
        dlg._save()
        self.assertEqual(len(saved), 1)

    def test_app_write_cropped_poster_with_override(self):
        from scrapercraft.gui import ScraperApp
        from scrapercraft.taskstore import TaskStore
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = TaskStore(root / "tasks.db")
            app = ScraperApp(config_file=root / "config.json", store=store)
            try:
                app.withdraw()
                target = root / "poster.jpg"
                save_jpeg(Image.new("RGB", (400, 600), (18, 18, 18)), target)
                clean = root / "cache" / "watermark_original" / "clean.jpg"
                clean.parent.mkdir(parents=True, exist_ok=True)
                save_jpeg(Image.new("RGB", (400, 600), (18, 18, 18)), clean)
                with mock.patch("scrapercraft.gui.cache_dir", return_value=root / "cache"), \
                     mock.patch("scrapercraft.gui.watermark_original_path", return_value=clean), \
                     mock.patch("scrapercraft.gui.load_image_file", return_value=None):
                    app._write_cropped_poster_to_library(
                        str(target), Image.new("RGB", (400, 600), (18, 18, 18)),
                        watermark_override={
                            "custom_text": "专属字样",
                            "quick_labels": ["LTX"],
                            "resolution": False,
                        },
                    )
                with Image.open(target) as im:
                    rgb = im.convert("RGB")
                    self.assertTrue(any(
                        rgb.getpixel((x, y)) != (18, 18, 18)
                        for x in range(260, 400, 4) for y in range(0, 180, 4)
                    ), "右上角应出现快捷标签水印")
                    self.assertTrue(any(
                        rgb.getpixel((x, y)) != (18, 18, 18)
                        for x in range(0, 200, 4) for y in range(0, 140, 4)
                    ), "左上角应出现自定义文字水印")
            finally:
                app._on_close()
                store.close()


if __name__ == "__main__":
    unittest.main()
