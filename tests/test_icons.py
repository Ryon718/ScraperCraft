# -*- coding: utf-8 -*-
"""图标资源与侧边栏图标接入测试（方案 3 应用图标 + 自绘导航图标）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from scrapercraft import ui_theme  # noqa: E402

NAV_KEYS = ("work", "scrape", "actors", "tasks", "search", "providers", "images", "library", "settings")


class IconAssetsTests(unittest.TestCase):
    def test_assets_dir_points_to_project_assets(self):
        d = ui_theme.assets_dir()
        self.assertTrue(d.is_dir(), d)
        self.assertTrue((d / "icons").is_dir())

    def test_app_ico_has_multiple_sizes(self):
        ico = ROOT / "assets" / "icons" / "app.ico"
        self.assertTrue(ico.is_file())
        with Image.open(ico) as im:
            self.assertEqual(im.format, "ICO")
            sizes = set(im.info.get("sizes") or set())
        for expected in ((16, 16), (32, 32), (48, 48)):
            self.assertIn(expected, sizes)

    def test_app_pngs_exist_and_are_square_rgba(self):
        for size in (24, 32, 48, 64, 128, 256):
            p = ROOT / "assets" / "icons" / ("app_%d.png" % size)
            self.assertTrue(p.is_file(), p)
            with Image.open(p) as im:
                self.assertEqual(im.size, (size, size))
                self.assertEqual(im.mode, "RGBA")

    def test_nav_icons_exist_in_both_states(self):
        nav_dir = ROOT / "assets" / "icons" / "nav"
        for key in NAV_KEYS:
            for suffix in ("", "_active"):
                p = nav_dir / ("%s%s.png" % (key, suffix))
                self.assertTrue(p.is_file(), p)
                with Image.open(p) as im:
                    self.assertEqual(im.size, (48, 48))
                    self.assertEqual(im.mode, "RGBA")

    def test_mapping_covers_all_nav_icons(self):
        self.assertEqual(set(ui_theme.NAV_ICON_FILES.values()), set(NAV_KEYS))
        self.assertTrue(set(ui_theme.NAV_ICON_FILES.keys()).issubset(set(ui_theme.NAV_ICONS.keys())))


class SidebarIconTests(unittest.TestCase):
    def test_sidebar_uses_png_icons(self):
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        try:
            nb = ui_theme.SidebarNotebook(root, brand="刮削工坊")
            nb.pack()
            for name in ("工作台", "智能刮削", "设置"):
                page = tk.Frame(nb)
                nb.add(page, text=name)
            root.update_idletasks()
            first, second = nb.tabs()[0], nb.tabs()[1]
            for page in nb.tabs():
                self.assertTrue(nb._items[page]["has_image"])
            # 初始第一页为当前页：显示黑色 active 图标，其余为灰色图标
            self.assertEqual(nb._items[first]["icon"].cget("image"), str(nb._items[first]["icon_active"]))
            self.assertEqual(nb._items[second]["icon"].cget("image"), str(nb._items[second]["icon_inactive"]))
            # 切换后图标状态互换
            nb.select(second)
            root.update_idletasks()
            self.assertEqual(nb._items[second]["icon"].cget("image"), str(nb._items[second]["icon_active"]))
            self.assertEqual(nb._items[first]["icon"].cget("image"), str(nb._items[first]["icon_inactive"]))
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main(verbosity=2)
