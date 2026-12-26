import tempfile
import unittest
from pathlib import Path

from scrapercraft.gui import ScraperApp
from scrapercraft.taskstore import TaskStore
from scrapercraft import ui_theme


class TestFluentSettingsUi(unittest.TestCase):
    """Fluent 设置页只改变布局，不改变原配置控件及交互状态。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="scraper_fluent_ui_")
        root = Path(self._tmp.name)
        self.config_file = root / "config.json"
        self.store = TaskStore(root / "tasks.db")
        self.app = ScraperApp(config_file=self.config_file, store=self.store)
        self.app.withdraw()
        self.app.notebook.select(self.app.tab_settings)
        self.app.update()

    def tearDown(self) -> None:
        if getattr(self, "app", None) is not None:
            self.app._on_close()
        self.store.close()
        self._tmp.cleanup()

    def test_all_categories_and_original_controls_exist(self) -> None:
        app = self.app
        self.assertEqual(
            ["library", "translation", "nfo", "poster", "network", "multi", "emby"],
            list(app._settings_pages),
        )
        for key, page in app._settings_pages.items():
            app.settings_nav.select(key)
            app.update_idletasks()
            self.assertEqual("pack", page.winfo_manager(), key)
            for other_key, other in app._settings_pages.items():
                if other_key != key:
                    self.assertEqual("", other.winfo_manager(), other_key)
        for name in (
            "lb_sources", "lb_excludes", "ent_output", "txt_tr_prompt",
            "cmb_tr_engine", "cmb_tr_scope", "lb_multi_priority",
            "ent_match_auto", "ent_match_confirm", "ent_emby_url",
            "ent_emby_key", "btn_save_settings", "log_text",
        ):
            self.assertTrue(hasattr(app, name), name)

    def test_fluent_checkbutton_uses_original_variable(self) -> None:
        app = self.app
        frame = app.cmb_tr_engine.master
        checkbox = next(
            child for child in frame.winfo_children()
            if isinstance(child, ui_theme.FluentCheckbutton)
        )
        original = bool(app.var_tr_enabled.get())
        checkbox.invoke()
        self.assertEqual(not original, bool(app.var_tr_enabled.get()))
        app.settings_nav.select("library")
        app.settings_nav.select("translation")
        self.assertEqual(not original, bool(app.var_tr_enabled.get()))
        checkbox.invoke()
        self.assertEqual(original, bool(app.var_tr_enabled.get()))

    def test_log_collapses_without_losing_text(self) -> None:
        app = self.app
        self.assertFalse(app._log_expanded)
        self.assertEqual("", app.log_body.winfo_manager())
        app._append_log_lines(["Fluent UI 日志测试"])
        app.toggle_log()
        self.assertEqual("pack", app.log_body.winfo_manager())
        self.assertIn("Fluent UI 日志测试", app.log_text.get("1.0", "end"))
        app.toggle_log()
        self.assertEqual("", app.log_body.winfo_manager())
        self.assertIn("Fluent UI 日志测试", app.log_text.get("1.0", "end"))

    def test_min_window_has_no_horizontal_overflow(self) -> None:
        app = self.app
        app.geometry("1120x720+0+0")
        app.deiconify()
        app.update()
        available = app.settings_scroller.canvas.winfo_width()
        self.assertGreater(available, 500)
        for key, page in app._settings_pages.items():
            app.settings_nav.select(key)
            app.update_idletasks()
            self.assertLessEqual(
                page.winfo_reqwidth(), available + 1,
                "%s 请求宽度 %d 超过可用宽度 %d" % (
                    key, page.winfo_reqwidth(), available),
            )

    def test_save_button_still_uses_temp_config(self) -> None:
        app = self.app
        app.var_output.set(str(Path(self._tmp.name) / "library"))
        app.var_recursive.set(False)
        app.save_settings()
        self.assertTrue(self.config_file.is_file())
        self.assertEqual("设置已保存", app.var_status.get())
        self.assertIn("递归=否", app.log_text.get("1.0", "end"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
