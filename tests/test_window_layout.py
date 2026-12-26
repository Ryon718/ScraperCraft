# -*- coding: utf-8 -*-
"""窗口尺寸自适应与控件不被裁切测试（离线）。

覆盖：
- 主窗口初始尺寸按屏幕可用区域计算、居中且不小于最小可用尺寸；
- 主窗口初始与最小尺寸下各页签按钮/数据源中心“检查数据源连接”均可见；
- 长说明文字（插件目录、演员规则）随窗口宽度换行；
- 补刮（按网址刮削）弹窗初始尺寸足够显示右侧全部按钮，缩小后右侧区域可滚动到底部确认按钮；
- 子控件 Configure 事件不会触发说明文字循环更新。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft.gui import RetryDialog, ScraperApp  # noqa: E402
from scrapercraft.taskstore import TaskStore  # noqa: E402


def _task() -> dict:
    return {
        "id": 9001,
        "video_path": r"C:\src\489155.com@[中文字幕]Vixen.26.10.14.Kloe.Love-C.mp4",
        "code": "Vixen.26.10.14",
        "status": "failed",
        "provider": "theporndb_ext",
        "failure_reason": "no_result",
        "updated_at": "2026-12-26 12:00:00",
        "error_detail": "无匹配结果",
        "query": "Vixen.26.10.14",
    }


def _hidden_buttons(root) -> list:
    found = []

    def walk(widget):
        for child in widget.winfo_children():
            if child.winfo_class() in ("TButton", "Button"):
                try:
                    if not child.winfo_ismapped():
                        found.append(str(child.cget("text")))
                except Exception:  # noqa: BLE001
                    pass
            walk(child)

    walk(root)
    return found


class MainWindowLayoutTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="win_layout_")
        root = Path(self._tmp.name)
        self.store = TaskStore(root / "tasks.db")
        patcher = mock.patch("scrapercraft.log_utils.log_line")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app = ScraperApp(config_file=root / "config.json", store=self.store)
        self.app.update_idletasks()
        self.app.update()

    def tearDown(self):
        try:
            self.app._on_close()
        finally:
            self.store.close()
            self._tmp.cleanup()

    def test_initial_geometry_fits_screen_and_min_size_is_usable(self):
        app = self.app
        sw, sh = app.winfo_screenwidth(), app.winfo_screenheight()
        min_w, min_h = app.minsize()
        self.assertLessEqual(app.winfo_width(), sw)
        self.assertLessEqual(app.winfo_height(), sh)
        self.assertGreaterEqual(min_w, min(1200, sw - 80))
        self.assertGreaterEqual(min_h, min(780, max(640, sh - 130)))
        # 常见 1920×1080 下默认 1500×940、最小 1280×820
        if sw >= 1600 and sh >= 1000:
            self.assertEqual((app.winfo_width(), app.winfo_height()), (1500, 940))
            self.assertEqual((min_w, min_h), (1280, 820))
            self.assertGreaterEqual(app.winfo_x(), 0)
            self.assertGreaterEqual(app.winfo_y(), 0)

    def test_buttons_visible_at_initial_and_min_size(self):
        app = self.app
        tabs = [
            ("dashboard", app.tab_dash),
            ("batch", app.tab_batch),
            ("actors", app.tab_actors),
            ("failures", app.tab_failures),
            ("search", app.tab_search),
            ("providers", app.tab_providers),
            ("images", app.tab_images),
            ("library", app.tab_library),
        ]
        for geo in (None, "%dx%d" % app.minsize()):
            if geo:
                app.geometry(geo)
                app.update_idletasks()
                app.update()
            for name, tab in tabs:
                app.notebook.select(tab)
                app.update_idletasks()
                app.update()
                self.assertEqual(_hidden_buttons(tab), [], "%s 页签在 %s 下有按钮被裁掉" % (name, geo or "初始"))

    def test_long_hint_labels_wrap_with_tab_width(self):
        app = self.app
        app.geometry("%dx%d" % app.minsize())
        app.update_idletasks()
        app.update()
        # 数据源中心：插件路径长文本单独一行并按页签宽度换行，“检查数据源连接”保持可见
        app.notebook.select(app.tab_providers)
        app.update_idletasks()
        app.update()
        tab_w = app.tab_providers.winfo_width()
        self.assertTrue(app.btn_test_provider.winfo_ismapped())
        self.assertLessEqual(int(app.lbl_plugin_dir.cget("wraplength")), tab_w)
        self.assertEqual(app.btn_test_provider.winfo_manager(), "pack")
        # 演员库：规则说明换行且不把滚动条挤出页签
        app.notebook.select(app.tab_actors)
        app.update_idletasks()
        app.update()
        self.assertLessEqual(int(app.lbl_actor_rule.cget("wraplength")), app.tab_actors.winfo_width())


class RetryDialogLayoutTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="retry_layout_")
        root = Path(self._tmp.name)
        self.store = TaskStore(root / "tasks.db")
        patcher = mock.patch("scrapercraft.log_utils.log_line")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app = ScraperApp(config_file=root / "config.json", store=self.store)
        self.app.update_idletasks()
        self.app.update()
        self.app.notebook.select(self.app.tab_failures)
        self.app.update()
        self.dlg = RetryDialog(self.app, _task(), mode="url")
        self.dlg.update_idletasks()
        self.dlg.update()

    def tearDown(self):
        try:
            if self.dlg.winfo_exists():
                self.dlg.destroy()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.app._on_close()
        finally:
            self.store.close()
            self._tmp.cleanup()

    def test_initial_size_shows_all_right_panel_controls(self):
        dlg = self.dlg
        sw, sh = dlg.winfo_screenwidth(), dlg.winfo_screenheight()
        self.assertLessEqual(dlg.winfo_width(), sw)
        self.assertLessEqual(dlg.winfo_height(), sh)
        self.assertGreaterEqual(dlg.winfo_height(), min(880, max(620, sh - 130)))
        for name in ("btn_open_page", "btn_nfo_preview", "btn_nfo_edit", "btn_confirm"):
            widget = getattr(dlg, name)
            self.assertTrue(widget.winfo_ismapped(), "%s 应可见" % name)
            bottom = widget.winfo_rooty() - dlg.winfo_rooty() + widget.winfo_height()
            right = widget.winfo_rootx() - dlg.winfo_rootx() + widget.winfo_width()
            self.assertLessEqual(bottom, dlg.winfo_height(), "%s 超出窗口底部" % name)
            self.assertLessEqual(right, dlg.winfo_width(), "%s 超出窗口右侧" % name)
        # 初始高度下右侧内容无需滚动即可完整显示
        sc = dlg.right_scroller
        self.assertGreaterEqual(sc.canvas.winfo_height() + 2, sc.body.winfo_reqheight())

    def test_small_window_right_panel_scrolls_to_confirm_button(self):
        dlg = self.dlg
        dlg.geometry("920x600")
        dlg.update_idletasks()
        dlg.update()
        sc = dlg.right_scroller
        self.assertEqual((dlg.winfo_width(), dlg.winfo_height()), (920, 600))
        self.assertGreater(sc.body.winfo_reqheight(), sc.canvas.winfo_height(), "应出现可滚动内容")
        sc.canvas.yview_moveto(1.0)
        dlg.update_idletasks()
        dlg.update()
        self.assertGreater(sc.canvas.yview()[1], 0.99, "应能滚动到底部")
        bottom = dlg.btn_confirm.winfo_rooty() - dlg.winfo_rooty() + dlg.btn_confirm.winfo_height()
        self.assertLessEqual(bottom, dlg.winfo_height(), "滚动到底后确认按钮应在可视区")
        self.assertTrue(dlg.btn_confirm.winfo_ismapped())

    def test_child_configure_does_not_change_dialog_wrap(self):
        dlg = self.dlg
        before = int(dlg.lbl_task_info.cget("wraplength"))
        event = type("E", (), {"widget": dlg.ent_keyword, "width": 100})()
        dlg._on_dialog_configure(event)
        self.assertEqual(int(dlg.lbl_task_info.cget("wraplength")), before,
                         "子控件 Configure 不应改变弹窗文字换行宽度")

    def test_dialog_min_size_fits_narrow_screen(self):
        dlg = self.dlg
        min_w, min_h = dlg.minsize()
        self.assertGreaterEqual(min_w, 860)
        self.assertGreaterEqual(min_h, 540)
        dlg.geometry("%dx%d" % (min_w, min_h))
        dlg.update_idletasks()
        dlg.update()
        self.assertEqual((dlg.winfo_width(), dlg.winfo_height()), (min_w, min_h))
        # 顶部两段说明文字不会超出弹窗宽度（换行宽度已随窗口更新）
        for label in (dlg.lbl_task_info, dlg.lbl_url_tip):
            right = label.winfo_rootx() - dlg.winfo_rootx() + label.winfo_width()
            self.assertLessEqual(right, dlg.winfo_width() + 2)


if __name__ == "__main__":
    unittest.main()
