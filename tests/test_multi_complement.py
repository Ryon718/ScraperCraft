# -*- coding: utf-8 -*-
"""多源互补：仅番号自动采用并跨源补字段、人工确认后跨源补齐、GUI 勾选参与源。"""

from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for _p in (str(BASE), str(TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scrapercraft import pipeline  # noqa: E402
from scrapercraft.config import MultiSourceSettings  # noqa: E402
from scrapercraft.providers.scheduler import ProviderPool  # noqa: E402
from scrapercraft.taskstore import STATUS_CONFIRM, STATUS_SUCCESS, TaskStore  # noqa: E402
from test_v04 import FakeProvider, make_meta, sr  # noqa: E402


class SourceFake(FakeProvider):
    def __init__(self, key, **kwargs):
        super().__init__(**kwargs)
        self.key = key
        self.display_name = key

    def search(self, keyword, limit=20):
        items = super().search(keyword, limit=limit)
        for item in items:
            item.provider = self.key
        return items

    def fetch_metadata(self, subject_id):
        meta = copy.deepcopy(super().fetch_metadata(subject_id))
        meta.provider = self.key
        return meta


def sr_number(sid, title, number, provider):
    item = sr(sid, title, provider=provider)
    item.extra["number"] = number
    return item


class MultiComplementBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="multi_comp_")
        self.root = Path(self._tmp.name)
        self.src = self.root / "src"
        self.out = self.root / "out"
        self.src.mkdir()
        self.out.mkdir()
        self.store = TaskStore(self.root / "tasks.db")

    def tearDown(self):
        try:
            self.store.close()
        finally:
            self._tmp.cleanup()

    def make_pool(self, providers, **kw):
        settings = MultiSourceSettings(enabled=True, concurrency=2, timeout=3.0,
                                       retries=0, **kw).normalized()
        return ProviderPool(providers, settings, store=self.store)

    def mkvideo(self, name, content=b"video-bytes-0123456789"):
        path = self.src / name
        path.write_bytes(content)
        return path


class AutoComplementTests(MultiComplementBase):
    def test_code_only_query_auto_uses_and_fills_fields_from_other_sources(self):
        m1 = make_meta(title="测试影片", mid="101", provider="p1", actors=["演员甲"],
                       number="SNOS-469", studio="")
        m1.plot = ""
        m2 = make_meta(title="测试影片", mid="202", provider="p2",
                       actors=["演员甲", "演员乙"], number="SNOS-469", studio="片商B")
        m2.plot = "来源B的简介"
        p1 = SourceFake(
            "p1",
            search_map={"SNOS-469": [sr_number("101", "测试影片", "SNOS-469", "p1")]},
            meta_map={"101": m1},
        )
        p2 = SourceFake(
            "p2",
            search_map={"SNOS-469": [sr_number("202", "测试影片", "SNOS-469", "p2")]},
            meta_map={"202": m2},
        )
        pool = self.make_pool([p1, p2])
        video = self.mkvideo("SNOS-469.mp4")

        res = pipeline.process_video(self.store, pool, video, self.out)
        self.assertTrue(res.get("ok"), res.get("error"))
        self.assertEqual(res["task"]["status"], STATUS_SUCCESS,
                         "番号完全一致应自动采用，而不是弹人工候选选择")
        nfo = (Path(res["task"]["output_path"]).parent / "movie.nfo").read_text("utf-8")
        self.assertIn("<num>SNOS-469</num>", nfo)
        self.assertIn("<studio>片商B</studio>", nfo, "p1 缺失的片商应由 p2 补齐")
        self.assertIn("来源B的简介", nfo, "p1 缺失的简介应由 p2 补齐")
        self.assertIn("演员乙", nfo, "演员列表应跨源合并")

    def test_code_conflict_still_requires_manual_confirm(self):
        p1 = SourceFake(
            "p1",
            search_map={"SNOS-469": [sr_number("101", "影片一", "SNOS-469", "p1")]},
            meta_map={"101": make_meta(title="影片一", mid="101", provider="p1",
                                       number="SNOS-469")},
        )
        p2 = SourceFake(
            "p2",
            search_map={"SNOS-469": [sr_number("202", "影片一", "SNOS-469", "p2")]},
            meta_map={"202": make_meta(title="影片一", mid="202", provider="p2",
                                       number="OTHER-999")},
        )
        pool = self.make_pool([p1, p2])
        video = self.mkvideo("SNOS-469.mp4")
        res = pipeline.process_video(self.store, pool, video, self.out)
        self.assertFalse(res.get("ok"))
        self.assertEqual(self.store.get(int(res["task"]["id"]))["status"], STATUS_CONFIRM)
        self.assertTrue(video.is_file(), "冲突时不能自动移动源文件")


class ManualConfirmComplementTests(MultiComplementBase):
    def test_manual_confirm_merges_same_work_from_other_selected_sources(self):
        m1 = make_meta(title="测试影片", mid="101", provider="p1", actors=["演员甲"],
                       number="T-100", studio="")
        m1.plot = ""
        m2 = make_meta(title="测试影片", mid="202", provider="p2",
                       actors=["演员甲", "演员乙"], number="T-100", studio="片商B")
        p1 = SourceFake(
            "p1",
            search_map={"测试影片": [sr_number("101", "测试影片", "T-100", "p1")]},
            meta_map={"101": m1},
        )
        p2 = SourceFake(
            "p2",
            search_map={"T-100": [sr_number("202", "测试影片", "T-100", "p2")]},
            meta_map={"202": m2},
        )
        pool = self.make_pool([p1, p2])
        video = self.mkvideo("测试影片.mkv")

        res = pipeline.process_video(self.store, pool, video, self.out)
        self.assertFalse(res.get("ok"))
        self.assertEqual(res["task"]["status"], STATUS_CONFIRM, "无番号的标题匹配仍应人工确认")
        candidates = res["candidates"]
        self.assertEqual(len(candidates), 1)

        res2 = pipeline.scrape_candidate(self.store, pool, int(res["task"]["id"]),
                                         candidates[0], self.out)
        self.assertTrue(res2.get("ok"), res2.get("error"))
        self.assertEqual(res2["task"]["status"], STATUS_SUCCESS)
        self.assertIn("T-100", p2.search_calls, "人工确认后应用番号在其余源查找同一作品")
        nfo = (Path(res2["task"]["output_path"]).parent / "movie.nfo").read_text("utf-8")
        self.assertIn("<studio>片商B</studio>", nfo, "p1 缺失的片商应由 p2 补齐")
        self.assertIn("演员乙", nfo)


class GuiMultiSelectionTests(MultiComplementBase):
    def test_gui_checkbox_subset_is_saved(self):
        try:
            import tkinter as tk  # noqa: F401
            from scrapercraft.gui import ScraperApp
        except Exception as exc:  # noqa: BLE001
            self.skipTest("Tk 不可用：%s" % exc)
        base = self.root / "gui"
        base.mkdir()
        store = TaskStore(base / "tasks.db")
        try:
            app = ScraperApp(config_file=base / "config.json", store=store)
            app.withdraw()
            try:
                keys = list(app._multi_priority)
                self.assertGreaterEqual(len(keys), 2)
                self.assertEqual(app._multi_checked, set(keys), "首次默认全选")
                keep = keys[0]
                app._multi_checked = {keep}
                app._refresh_multi_priority_list()
                self.assertIn("☑", app.lb_multi_priority.get(keys.index(keep)))
                self.assertIn("☐", app.lb_multi_priority.get(1 - keys.index(keep)))
                app.var_multi_enabled.set(True)
                cfg = app._sync_config_from_ui()
                self.assertEqual(cfg.multi.providers, [keep],
                                 "只保存勾选的数据源（顺序即互补优先级）")
            finally:
                app._on_close()
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
