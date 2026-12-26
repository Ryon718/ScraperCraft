# -*- coding: utf-8 -*-
"""配置方案（ConfigProfiles）与清空任务列表的回归测试（离线，无 GUI）。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft.config import AppConfig, ConfigProfiles  # noqa: E402
from scrapercraft.taskstore import (  # noqa: E402
    STATUS_CONFIRM,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    STATUS_UNMATCHED,
    TaskStore,
)


class ConfigProfilesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="profiles_test_")
        self.root = Path(self._tmp.name)
        self.base_file = self.root / "config.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _cfg(self, name="outA", provider="douban", cookie=""):
        cfg = AppConfig()
        cfg.provider = provider
        cfg.library.source_dirs = [str(self.root / ("src_" + name))]
        cfg.library.exclude_dirs = [str(self.root / ("ex_" + name))]
        cfg.library.output_dir = str(self.root / ("out_" + name))
        cfg.library.recursive = False
        cfg.library.skip_if_nfo = False
        cfg.library.lock_nfo = False
        cfg.network.interval = 2.5
        cfg.cache.ttl_hours = 12
        cfg.provider_options[provider] = {"token": "opt_" + name}
        return cfg

    def test_default_mode_keeps_legacy_single_config_file(self):
        ConfigProfiles(self.base_file)  # 未创建 profiles 时不产生 configs 目录
        self.assertFalse((self.root / "configs").exists())
        cp = ConfigProfiles(self.base_file)
        name, cfg = cp.load_startup()
        self.assertEqual(name, "默认")
        self.assertEqual(cfg.library.output_dir, "")

    def test_create_switch_rename_and_startup_reload(self):
        cp = ConfigProfiles(self.base_file)
        cfg_a = self._cfg("A", provider="douban")
        self.assertTrue(cp.ensure_initialized(cfg_a))
        self.assertTrue((self.root / "configs" / "profiles.json").is_file())
        self.assertTrue(cp.path_for("默认").is_file())

        self.assertTrue(cp.add("配置A", cfg_a))
        self.assertFalse(cp.add("配置A", cfg_a), "重名配置应拒绝")
        cfg_b = self._cfg("B", provider="madouqu")
        self.assertTrue(cp.add("配置B", cfg_b))
        self.assertEqual(cp.active, "配置B")

        # 切换读取
        loaded_a = cp.load("配置A")
        self.assertEqual(loaded_a.library.output_dir, str(self.root / "out_A"))
        self.assertEqual(loaded_a.provider, "douban")
        self.assertEqual(loaded_a.provider_options["douban"]["token"], "opt_A")
        loaded_b = cp.load("配置B")
        self.assertEqual(loaded_b.library.output_dir, str(self.root / "out_B"))
        self.assertEqual(loaded_b.provider, "madouqu")
        self.assertFalse(loaded_b.library.recursive)
        self.assertEqual(loaded_b.network.interval, 2.5)

        # 重命名后文件与注册表同步更新，新实例启动读取新名称
        self.assertTrue(cp.rename("配置B", "工作"))
        self.assertIn("工作", cp.profiles)
        self.assertNotIn("配置B", cp.profiles)
        self.assertEqual(cp.active, "工作")
        self.assertTrue(cp.path_for("工作").is_file())
        self.assertFalse(cp.path_for("配置B").is_file())

        # 重命名释放的旧名称可再次创建，且不会覆盖“工作”
        cfg_new = self._cfg("NEW", provider="bangumi")
        self.assertTrue(cp.add("配置B", cfg_new))
        self.assertEqual(cp.load("工作").provider, "madouqu")
        self.assertEqual(cp.load("配置B").provider, "bangumi")

        cp2 = ConfigProfiles(self.base_file)
        self.assertTrue(cp2.initialized)
        self.assertEqual(cp2.active, "配置B")
        name, cfg = cp2.load_startup()
        self.assertEqual(name, "配置B")
        self.assertEqual(cfg.provider, "bangumi")

    def test_remove_moves_file_to_deleted_backup_and_keeps_last(self):
        cp = ConfigProfiles(self.base_file)
        cfg_a = self._cfg("A")
        self.assertTrue(cp.ensure_initialized(cfg_a))
        self.assertTrue(cp.add("配置A", cfg_a))
        self.assertTrue(cp.remove("配置A"))
        self.assertNotIn("配置A", cp.profiles)
        self.assertIn("默认", cp.profiles)
        deleted = self.root / "configs" / "deleted"
        self.assertTrue(deleted.is_dir())
        self.assertTrue(any(deleted.iterdir()))
        # 至少保留一个方案
        self.assertFalse(cp.remove("默认"))
        self.assertEqual(list(cp.profiles), ["默认"])

    def test_registry_rejects_path_traversal(self):
        pdir = self.root / "configs"
        pdir.mkdir(parents=True)
        (pdir / "profiles.json").write_text(
            json.dumps({"active": "坏", "profiles": {"坏": "../outside.json"}}),
            encoding="utf-8",
        )
        cp = ConfigProfiles(self.base_file)
        self.assertFalse(cp.initialized)
        self.assertEqual(cp.profiles, {})


class ClearTaskListTests(unittest.TestCase):
    def test_clear_tasks_only_removes_task_rows(self):
        with tempfile.TemporaryDirectory(prefix="clear_tasks_test_") as td:
            root = Path(td)
            store = TaskStore(root / "tasks.db")
            try:
                video = root / "video.mp4"
                video.write_bytes(b"video")
                tid = store.insert_task(str(video), str(root), 5, 1.0,
                                        code="X1", query="X1", provider="fake")
                store.update_task(tid, status=STATUS_SUCCESS, output_path=str(root / "out" / video.name))
                self.assertEqual(store.stats()["total"], 1)
                removed = store.clear_tasks()
                self.assertEqual(removed, 1)
                self.assertEqual(store.stats()["total"], 0)
                self.assertEqual(store.list_tasks(), [])
                self.assertTrue(video.is_file(), "清空任务列表不得删除媒体文件")
            finally:
                store.close()


class ClearFailureTasksTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="clear_failures_test_")
        self.root = Path(self._tmp.name)
        self.store = TaskStore(self.root / "tasks.db")

    def tearDown(self):
        try:
            self.store.close()
        finally:
            self._tmp.cleanup()

    def _add(self, name: str, status: str) -> int:
        path = self.root / name
        path.write_bytes(b"video")
        tid = self.store.insert_task(str(path), str(self.root), 1, 1.0,
                                     code="X1", query="X1", provider="fake")
        self.store.update_task(tid, status=status)
        return tid

    def test_clear_failures_removes_only_failed_unmatched_confirm(self):
        failed = self._add("failed.mp4", STATUS_FAILED)
        unmatched = self._add("unmatched.mp4", STATUS_UNMATCHED)
        confirm = self._add("confirm.mp4", STATUS_CONFIRM)
        success = self._add("success.mp4", STATUS_SUCCESS)
        skipped = self._add("skipped.mp4", STATUS_SKIPPED)
        pending = self._add("pending.mp4", STATUS_PENDING)
        self.assertEqual(sum(self.store.failure_counts().values()), 3)

        removed = self.store.clear_failures()
        self.assertEqual(removed, 3)
        self.assertEqual(self.store.failure_tasks(), [])
        self.assertEqual(self.store.failure_counts(), {})
        for tid in (failed, unmatched, confirm):
            self.assertIsNone(self.store.get(tid), "失败类任务记录应被清除")
        for tid in (success, skipped, pending):
            self.assertIsNotNone(self.store.get(tid), "成功/跳过/待处理任务不得被清除")
        self.assertEqual(self.store.stats()["total"], 3)
        self.assertTrue((self.root / "failed.mp4").is_file(), "清除失败任务不得删除媒体文件")

    def test_clear_failures_by_ids_only_removes_selected_failure_rows(self):
        failed = self._add("failed.mp4", STATUS_FAILED)
        unmatched = self._add("unmatched.mp4", STATUS_UNMATCHED)
        confirm = self._add("confirm.mp4", STATUS_CONFIRM)
        success = self._add("success.mp4", STATUS_SUCCESS)

        removed = self.store.clear_failures(task_ids=[failed, success, "bad-id"])
        self.assertEqual(removed, 1, "传入 id 时只删除处于失败状态的选中任务")
        self.assertIsNone(self.store.get(failed))
        self.assertIsNotNone(self.store.get(unmatched))
        self.assertIsNotNone(self.store.get(confirm))
        self.assertIsNotNone(self.store.get(success), "成功任务即使 id 在列表也不得删除")
        self.assertEqual(self.store.clear_failures(task_ids=[]), 0)
        self.assertEqual(self.store.clear_failures(task_ids=[success]), 0)


if __name__ == "__main__":
    unittest.main()
