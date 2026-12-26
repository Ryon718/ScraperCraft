# -*- coding: utf-8 -*-
"""Poster 手工裁切 GUI 入口与写盘离线测试（Tk 无窗口显示）。"""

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

from scrapercraft import poster_crops  # noqa: E402
from scrapercraft.gui import ScraperApp  # noqa: E402
from scrapercraft.images import save_jpeg, watermark_original_path  # noqa: E402
from scrapercraft.poster_crop_dialog import PosterCropDialog  # noqa: E402
from scrapercraft.taskstore import TaskStore  # noqa: E402


class PosterCropGuiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="poster_gui_")
        self.root = Path(self._tmp.name)
        self.store = TaskStore(self.root / "tasks.db")
        self.app = ScraperApp(config_file=self.root / "config.json", store=self.store)
        self.app.withdraw()
        self.src = Image.new("RGB", (1200, 600), (0, 200, 0))
        self.src.paste(Image.new("RGB", (400, 600), (20, 20, 220)), (800, 0))

    def tearDown(self):
        try:
            self.app._on_close()
        finally:
            self.store.close()
            self._tmp.cleanup()

    def test_preview_entry_and_default_switch(self):
        self.assertEqual(self.app.lbl_cover2.cget("cursor"), "hand2")
        self.assertEqual(self.app.lbl_cover1.cget("cursor"), "hand2")
        self.assertTrue(self.app.lbl_cover2.bind("<Button-1>"))
        self.assertTrue(self.app.lbl_cover1.bind("<Button-1>"))
        self.assertFalse(self.app.var_crop_from_fanart.get(), "自动裁切右边默认关闭")

    def test_dialog_save_and_reset(self):
        saved = []
        reset = []
        dlg = PosterCropDialog(
            self.app, self.src,
            on_save=lambda box, aspect: saved.append((box, aspect)),
            on_reset=lambda: reset.append(True),
        )
        self.assertGreater(dlg._box[0], 0.6, "默认框从右侧开始，与自动裁切一致")
        dlg._aspect_var.set("自由比例")
        dlg._on_aspect_change()
        dlg._save()
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0][1], "自由比例")
        self.assertEqual(len(saved[0][0]), 4)

        dlg2 = PosterCropDialog(self.app, self.src, on_reset=lambda: reset.append(True))
        dlg2._reset()
        self.assertEqual(reset, [True])

    def test_portrait_poster_defaults_to_original_ratio_full_image(self):
        from scrapercraft.poster_crop_dialog import (
            ORIGINAL_ASPECT_LABEL, aspect_ratio_for, default_aspect_label,
        )
        for dims in ((458, 651), (379, 538), (600, 900)):
            src = Image.new("RGB", dims, (10, 20, 30))
            dlg = PosterCropDialog(self.app, src)
            self.assertEqual(dlg._aspect_label, ORIGINAL_ASPECT_LABEL, dims)
            self.assertEqual(dlg._aspect_var.get(), ORIGINAL_ASPECT_LABEL)
            self.assertEqual(tuple(round(v, 6) for v in dlg._box), (0.0, 0.0, 1.0, 1.0),
                             "竖版海报默认应保留整张原图，不被 2:3 裁掉左右")
            self.assertIn("%dx%d" % dims, dlg._status_var.get())
            dlg.destroy()
        # 458×651 设为原图比例后切到 2:3 会裁掉左右；再切回原图比例恢复整图
        src = Image.new("RGB", (458, 651), (10, 20, 30))
        dlg = PosterCropDialog(self.app, src)
        dlg._aspect_var.set("2:3（海报）")
        dlg._on_aspect_change()
        cropped_w = (dlg._box[2] - dlg._box[0]) * 458
        self.assertLess(cropped_w, 458)
        self.assertAlmostEqual(cropped_w / ((dlg._box[3] - dlg._box[1]) * 651), 2.0 / 3.0, places=3)
        dlg._aspect_var.set(ORIGINAL_ASPECT_LABEL)
        dlg._on_aspect_change()
        self.assertAlmostEqual(dlg._box[2] - dlg._box[0], 1.0, places=6)
        self.assertAlmostEqual(dlg._box[3] - dlg._box[1], 1.0, places=6)
        saved = []
        dlg._on_save = lambda box, aspect: saved.append((box, aspect))
        dlg._save()
        self.assertEqual(saved[0][1], ORIGINAL_ASPECT_LABEL)
        self.assertEqual(len(saved[0][0]), 4)
        # 宽图/DVD 封面仍默认 2:3 右侧正面
        self.assertEqual(default_aspect_label(self.src), "2:3（海报）")
        self.assertAlmostEqual(aspect_ratio_for(ORIGINAL_ASPECT_LABEL, 458, 651), 458 / 651, places=6)

    def test_manual_crop_updates_library_poster_and_keeps_clean_master(self):
        target = self.root / "poster.jpg"
        save_jpeg(self.src, target)
        clean = watermark_original_path(target, self.root / "cache")
        save_jpeg(self.src, clean)
        crop_box = (2.0 / 3.0, 0.0, 1.0, 1.0)
        cropped = poster_crops.normalize_box(crop_box)
        self.assertIsNotNone(cropped)
        with mock.patch("scrapercraft.images.default_cache_dir", return_value=self.root / "cache"), \
                mock.patch("scrapercraft.gui.cache_dir", return_value=self.root / "cache"):
            self.app._write_cropped_poster_to_library(
                str(target), self.src.crop((800, 0, 1200, 600))
            )
        with Image.open(target) as out_img:
            self.assertEqual(out_img.size, (400, 600))
        with Image.open(clean) as clean_img:
            self.assertEqual(clean_img.size, (1200, 600), "干净底图应保留原始海报，可再次编辑")
        self.assertTrue(any(p.name.startswith("poster_") for p in (self.root / "cache" / "poster_backups").iterdir()))


if __name__ == "__main__":
    unittest.main()
