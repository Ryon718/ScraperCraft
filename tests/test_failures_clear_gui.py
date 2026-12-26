# -*- coding: utf-8 -*-
"""任务中心清空失败任务 GUI 测试（离线，Tk 无窗口显示）。

覆盖：
- 「清空失败列表」清除全部 failed / unmatched / confirm 任务，失败列表与批量任务列表不再显示，
  成功任务与媒体文件保留，清空前调用自动备份；
- 右键「清除选中失败任务」只清除选中项；
- 运行中禁用/阻止清除；没有失败任务时给出提示且不调用备份。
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

from scrapercraft.gui import ScraperApp  # noqa: E402
from scrapercraft.taskstore import (  # noqa: E402
    STATUS_CONFIRM,
    STATUS_FAILED,
    STATUS_SUCCESS,
    STATUS_UNMATCHED,
    TaskStore,
)


class FailuresClearGuiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="gui_clear_failures_")
        self.root = Path(self._tmp.name)
        self.store = TaskStore(self.root / "tasks.db")
        self._log_patch = mock.patch("scrapercraft.log_utils.log_line")
        self._log_patch.start()
        self.app = ScraperApp(config_file=self.root / "config.json", store=self.store)
        self.app.withdraw()

    def tearDown(self):
        try:
            self.app._on_close()
        finally:
            self._log_patch.stop()
            self.store.close()
            self._tmp.cleanup()

    def _add_task(self, name: str, status: str, reason: str = ""):
        path = self.root / name
        path.write_bytes(b"video-bytes")
        tid = self.store.insert_task(str(path), str(self.root), 12, 1.0,
                                     code="X-001", query="X-001", provider="fake")
        fields = {"status": status}
        if reason:
            fields["failure_reason"] = reason
        self.store.update_task(tid, **fields)
        return tid, path

    def test_clear_failure_list_removes_from_failure_center_and_task_tree(self):
        app = self.app
        failed, failed_file = self._add_task("failed.mp4", STATUS_FAILED, "没有搜索结果")
        unmatched, _ = self._add_task("unmatched.mp4", STATUS_UNMATCHED)
        confirm, _ = self._add_task("confirm.mp4", STATUS_CONFIRM)
        success, _ = self._add_task("success.mp4", STATUS_SUCCESS)
        app.refresh_all()
        for tid in (failed, unmatched, confirm):
            self.assertTrue(app.fail_tree.exists(str(tid)))
            self.assertTrue(app.task_tree.exists(str(tid)))

        with mock.patch("scrapercraft.gui.messagebox.askyesno", return_value=True) as ask, \
             mock.patch.object(app.store, "backup_now", return_value=self.root / "backup") as backup:
            app.clear_failure_list()

        ask.assert_called_once()
        backup.assert_called_once()
        # 失败记录已删除且两个列表都不再显示
        for tid in (failed, unmatched, confirm):
            self.assertIsNone(self.store.get(tid))
            self.assertFalse(app.fail_tree.exists(str(tid)))
            self.assertFalse(app.task_tree.exists(str(tid)))
        self.assertEqual(app.fail_tree.get_children(), ())
        # 成功任务保留并仍显示在批量任务列表
        self.assertIsNotNone(self.store.get(success))
        self.assertTrue(app.task_tree.exists(str(success)))
        self.assertTrue(app.fail_tree.exists(str(success)) is False)
        # 媒体文件绝不被删除
        self.assertTrue(failed_file.is_file())
        self.assertIn("已清除 3 条失败任务记录", app.var_status.get())
        self.assertIn("已清除失败任务记录：3 条", app.log_text.get("1.0", "end"))

    def test_clear_selected_failures_only_removes_selected(self):
        app = self.app
        first, first_file = self._add_task("first.mp4", STATUS_FAILED, "没有搜索结果")
        second, _ = self._add_task("second.mp4", STATUS_UNMATCHED)
        quick_confirm, _ = self._add_task("quick.mp4", STATUS_CONFIRM)
        success, _ = self._add_task("success.mp4", STATUS_SUCCESS)
        app.refresh_all()
        app.fail_tree.selection_set((str(first), str(quick_confirm)))

        with mock.patch("scrapercraft.gui.messagebox.askyesno", return_value=True), \
             mock.patch.object(app.store, "backup_now", return_value=self.root / "backup"):
            app.clear_selected_failures()

        self.assertIsNone(self.store.get(first))
        self.assertIsNone(self.store.get(quick_confirm))
        self.assertIsNotNone(self.store.get(second), "未选中的失败任务不得被清除")
        self.assertIsNotNone(self.store.get(success))
        self.assertFalse(app.fail_tree.exists(str(first)))
        self.assertTrue(app.fail_tree.exists(str(second)))
        self.assertTrue(first_file.is_file())
        self.assertIn("已清除 2 条失败任务记录", app.var_status.get())

    def test_clear_failure_list_resets_removed_selected_task_panel(self):
        app = self.app
        failed, _ = self._add_task("selected.mp4", STATUS_FAILED, "没有搜索结果")
        app.refresh_all()
        app._selected_task_id = failed
        with mock.patch("scrapercraft.gui.messagebox.askyesno", return_value=True), \
             mock.patch.object(app.store, "backup_now", return_value=self.root / "backup"):
            app.clear_failure_list()
        self.assertIsNone(app._selected_task_id)
        self.assertEqual(app.var_info2.get(), "")
        self.assertFalse(app.task_tree.exists(str(failed)))

    def test_clear_failure_list_blocked_when_busy(self):
        app = self.app
        failed, _ = self._add_task("busy.mp4", STATUS_FAILED)
        app.refresh_all()
        app._busy = True
        try:
            with mock.patch("scrapercraft.gui.messagebox.showinfo") as info, \
                 mock.patch.object(app.store, "backup_now") as backup:
                app.clear_failure_list()
        finally:
            app._busy = False
        info.assert_called_once()
        backup.assert_not_called()
        self.assertIsNotNone(self.store.get(failed), "运行中不得清除失败任务")

    def test_clear_failure_list_noop_when_no_failure_tasks(self):
        app = self.app
        success, _ = self._add_task("success.mp4", STATUS_SUCCESS)
        app.refresh_all()
        with mock.patch("scrapercraft.gui.messagebox.showinfo") as info, \
             mock.patch("scrapercraft.gui.messagebox.askyesno") as ask, \
             mock.patch.object(app.store, "backup_now") as backup:
            app.clear_failure_list()
        info.assert_called_once()
        ask.assert_not_called()
        backup.assert_not_called()
        self.assertIsNotNone(self.store.get(success))


if __name__ == "__main__":
    unittest.main()
