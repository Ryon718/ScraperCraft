# -*- coding: utf-8 -*-
"""翻译范围（API）与「简介」翻译字段联动 / 历史矛盾配置自愈测试（离线，Tk 无窗口）。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft import ui_theme  # noqa: E402
from scrapercraft.config import AppConfig  # noqa: E402
from scrapercraft.gui import ScraperApp  # noqa: E402
from scrapercraft.taskstore import TaskStore  # noqa: E402


def find_checkbutton(widget, variable):
    try:
        children = widget.winfo_children()
    except Exception:  # noqa: BLE001
        return None
    for child in children:
        if isinstance(child, ui_theme.FluentCheckbutton) and child.variable is variable:
            return child
        found = find_checkbutton(child, variable)
        if found is not None:
            return found
    return None


class TranslationScopeUiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="tr_scope_ui_")
        self.root = Path(self._tmp.name)
        self.config_file = self.root / "config.json"
        self.store = TaskStore(self.root / "tasks.db")
        self._log_patch = mock.patch("scrapercraft.log_utils.log_line")
        self._log_patch.start()
        self.app = None

    def tearDown(self):
        try:
            if self.app is not None:
                self.app._on_close()
        finally:
            self._log_patch.stop()
            self.store.close()
            self._tmp.cleanup()

    def _write_config(self, *, fields, scope):
        data = {
            "provider": "theporndb_ext",
            "translation": {
                "enabled": True,
                "engine": "api",
                "target_language": "zh-CN",
                "fields": list(fields),
                "scope": scope,
                "api_url": "http://127.0.0.1:8088",
                "api_key": "test-key",
                "source_language": "en",
                "translate_jav": True,
                "translate_western": True,
                "force_retranslate": False,
            },
        }
        self.config_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def _create_app(self):
        self.app = ScraperApp(config_file=self.config_file, store=self.store)
        self.app.withdraw()
        return self.app

    def test_contradictory_scope_is_aligned_to_plot_field_on_load_and_saved(self):
        # 历史配置：字段勾选了简介，但 API 翻译范围为「仅翻译标题」→ 加载时以简介字段为准自愈
        self._write_config(fields=["title", "plot", "genre"], scope="title")
        app = self._create_app()
        self.assertEqual(app.var_tr_scope.get(), "标题和简介")
        self.assertTrue(app.var_tr_fields["plot"].get())
        self.assertEqual(app._translation_settings_from_ui().scope, "title_overview")
        app.save_settings()
        saved = AppConfig.load(self.config_file).translation
        self.assertEqual(saved.scope, "title_overview")
        self.assertIn("plot", saved.fields)

    def test_consistent_title_only_scope_is_kept(self):
        # 明确仅翻译标题（未勾选简介字段）的配置保持不变
        self._write_config(fields=["title", "genre"], scope="title")
        app = self._create_app()
        self.assertEqual(app.var_tr_scope.get(), "仅翻译标题")
        self.assertFalse(app.var_tr_fields["plot"].get())
        self.assertEqual(app._translation_settings_from_ui().scope, "title")

    def test_plot_checkbox_and_api_scope_stay_in_sync(self):
        self._write_config(fields=["title", "plot", "genre"], scope="title_overview")
        app = self._create_app()
        checkbox = find_checkbutton(app._settings_pages["translation"], app.var_tr_fields["plot"])
        self.assertIsNotNone(checkbox, "应能在翻译设置中找到简介字段复选框")
        self.assertTrue(app.var_tr_fields["plot"].get())
        self.assertEqual(app.var_tr_scope.get(), "标题和简介")

        # 取消勾选「简介」→ API 范围自动变为「仅翻译标题」
        checkbox.invoke()
        self.assertFalse(app.var_tr_fields["plot"].get())
        self.assertEqual(app.var_tr_scope.get(), "仅翻译标题")
        self.assertEqual(app._translation_settings_from_ui().scope, "title")

        # 重新勾选「简介」→ API 范围恢复「标题和简介」
        checkbox.invoke()
        self.assertTrue(app.var_tr_fields["plot"].get())
        self.assertEqual(app.var_tr_scope.get(), "标题和简介")
        self.assertEqual(app._translation_settings_from_ui().scope, "title_overview")

        # 直接改 API 下拉范围 → 简介字段同步勾选 / 取消
        app.var_tr_scope.set("仅翻译标题")
        app._on_tr_scope_changed()
        self.assertFalse(app.var_tr_fields["plot"].get())
        app.var_tr_scope.set("标题和简介")
        app._on_tr_scope_changed()
        self.assertTrue(app.var_tr_fields["plot"].get())
        self.assertEqual(app._translation_settings_from_ui().scope, "title_overview")

    def test_plot_checkbox_wired_to_command(self):
        self._write_config(fields=["title", "plot", "genre"], scope="title_overview")
        app = self._create_app()
        checkbox = find_checkbutton(app._settings_pages["translation"], app.var_tr_fields["plot"])
        self.assertIsNotNone(checkbox)
        self.assertEqual(checkbox.command, app._on_tr_plot_field_toggled)
        self.assertTrue(app.cmb_tr_scope.bind("<<ComboboxSelected>>"))


if __name__ == "__main__":
    unittest.main()
