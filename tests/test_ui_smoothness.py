# -*- coding: utf-8 -*-
"""界面流畅度与子进程隐藏窗口测试（离线，Tk 无窗口显示）。

覆盖：
- ffprobe 子进程隐藏控制台窗口（Windows CREATE_NO_WINDOW）；
- 事件批量处理：多条日志合并插入、仪表盘刷新合并、失败/演员列表合并 + 批量运行时节流；
- 日志文本框最大行数限制；
- 本地封面解码缓存（复用 / 文件变化失效）且不改变裁切用原图；
- 分辨率角标文本内存缓存避免重复 ffprobe。
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft import media_info  # noqa: E402
from scrapercraft.gui import ScraperApp  # noqa: E402
from scrapercraft.images import decode_image  # noqa: E402
from scrapercraft.taskstore import STATUS_SUCCESS, TaskStore  # noqa: E402


class HiddenWindowHelperTests(unittest.TestCase):
    def test_hidden_process_kwargs_platform(self):
        kwargs = media_info.hidden_process_kwargs()
        if os.name == "nt":
            flags = int(kwargs.get("creationflags") or 0)
            self.assertTrue(flags & int(subprocess.CREATE_NO_WINDOW))
        else:
            self.assertEqual(kwargs, {})


class GuiSmoothnessTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="gui_smooth_")
        self.root = Path(self._tmp.name)
        self.store = TaskStore(self.root / "tasks.db")
        self.app = ScraperApp(config_file=self.root / "config.json", store=self.store)
        self.app.withdraw()

    def tearDown(self):
        try:
            self.app._on_close()
        finally:
            self.store.close()
            self._tmp.cleanup()

    def test_poll_batches_logs_and_dashboard_refresh(self):
        app = self.app
        for i in range(30):
            app.q.put(("log", "批量日志 %d" % i))
        app.after = lambda *a, **k: None  # 不重复调度轮询
        with mock.patch.object(app, "_refresh_dashboard") as dash, \
             mock.patch.object(app, "refresh_failures") as fails, \
             mock.patch.object(app, "refresh_actors") as actors, \
             mock.patch("scrapercraft.log_utils.log_line"):
            app._poll()
        text = app.log_text.get("1.0", "end")
        for i in (0, 15, 29):
            self.assertIn("批量日志 %d" % i, text)
        dash.assert_not_called()
        fails.assert_not_called()
        actors.assert_not_called()

    def test_task_events_defer_and_merge_failures_actors_refresh(self):
        app = self.app
        task_a = {"id": 9001, "video_path": str(self.root / "A-001.mp4"),
                  "status": STATUS_SUCCESS, "output_path": ""}
        task_b = {"id": 9002, "video_path": str(self.root / "A-002.mp4"),
                  "status": STATUS_SUCCESS, "output_path": ""}
        with mock.patch.object(app, "_refresh_dashboard") as dash, \
             mock.patch.object(app, "refresh_failures") as fails, \
             mock.patch.object(app, "refresh_actors") as actors:
            app._poll_batch = True
            app._handle_task_event({"type": "task", "task": task_a})
            app._handle_task_event({"type": "task", "task": task_b})
            fails.assert_not_called()
            actors.assert_not_called()
            dash.assert_not_called()
            app._poll_batch = False
            app._flush_pending_ui()
            fails.assert_called_once()
            actors.assert_called_once()
            dash.assert_called_once()

    def test_batch_mode_throttles_failures_and_actors_refresh(self):
        app = self.app
        app._batch_running = True
        now = time.monotonic()
        app._last_failures_refresh = now
        app._last_actors_refresh = now
        app._failures_dirty = True
        app._actors_dirty = True
        with mock.patch.object(app, "refresh_failures") as fails, \
             mock.patch.object(app, "refresh_actors") as actors:
            app._flush_pending_ui()
            fails.assert_not_called()
            actors.assert_not_called()
            self.assertTrue(app._failures_dirty)
            self.assertTrue(app._actors_dirty)
            app._last_failures_refresh = now - 2.0
            app._last_actors_refresh = now - 2.0
            app._flush_pending_ui()
            fails.assert_called_once()
            actors.assert_called_once()
            self.assertFalse(app._failures_dirty)
            self.assertFalse(app._actors_dirty)

    def test_log_text_is_capped(self):
        app = self.app
        app._LOG_TEXT_MAX_LINES = 50
        with mock.patch("scrapercraft.log_utils.log_line"):
            app._append_log_lines(["第 %d 条日志" % i for i in range(80)])
        content = app.log_text.get("1.0", "end-1c")
        lines = [line for line in content.splitlines() if line.strip()]
        self.assertLessEqual(len(lines), 50)
        self.assertIn("第 79 条日志", content)
        self.assertNotIn("第 0 条日志", content)

    def test_local_cover_cache_reuses_and_invalidates_on_change(self):
        app = self.app
        cover = self.root / "poster.jpg"
        Image.new("RGB", (300, 450), (10, 20, 30)).save(cover, "JPEG")
        first = app._load_local_cover_cached(cover)
        self.assertIsNotNone(first)
        with mock.patch("scrapercraft.gui.decode_image") as decoder:
            second = app._load_local_cover_cached(cover)
            decoder.assert_not_called()
        self.assertIs(second, first)
        Image.new("RGB", (320, 480), (90, 80, 70)).save(cover, "JPEG")
        with mock.patch("scrapercraft.gui.decode_image", wraps=decode_image) as decoder:
            third = app._load_local_cover_cached(cover)
            decoder.assert_called_once()
        self.assertIsNotNone(third)
        self.assertIsNot(third, first)
        self.assertEqual(third.size, (320, 480))

    def test_show_task_cover_keeps_original_image_for_crop(self):
        app = self.app
        movie_dir = self.root / "movie"
        movie_dir.mkdir()
        cover = movie_dir / "poster.jpg"
        Image.new("RGB", (300, 450), (10, 20, 30)).save(cover, "JPEG")
        task = {"id": 1, "video_path": str(self.root / "src.mp4"),
                "output_path": str(movie_dir / "X-001.mp4"),
                "status": STATUS_SUCCESS}
        app._show_task_cover(task)
        info = app._preview_sources.get("batch", {})
        self.assertIsNotNone(info.get("image"))
        self.assertEqual(info["image"].size, (300, 450), "预览缓存不得替换裁切用原图")

    def test_resolution_text_cached_between_calls(self):
        app = self.app
        video = self.root / "X-001.mp4"
        video.write_bytes(b"video-bytes")
        probe = mock.Mock(ok=True, width=1920, height=1080, reason="")
        with mock.patch.object(self.store, "query_one", return_value=None), \
             mock.patch("scrapercraft.media_info.probe_video", return_value=probe) as pv:
            first = app._poster_watermark_resolution_text(str(video))
            second = app._poster_watermark_resolution_text(str(video))
        self.assertEqual((first, second), ("1080P", "1080P"))
        pv.assert_called_once()


if __name__ == "__main__":
    unittest.main()
