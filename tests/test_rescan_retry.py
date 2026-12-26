# -*- coding: utf-8 -*-
"""再次扫描时失败 / 未匹配任务自动重试的回归测试。"""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from scrapercraft import pipeline
from scrapercraft.errors import NetworkError
from scrapercraft.models import ImageCandidate, Metadata, SearchResult
from scrapercraft.providers.base import BaseProvider
from scrapercraft.taskstore import (
    STATUS_CONFIRM,
    STATUS_FAILED,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    STATUS_UNMATCHED,
    TaskStore,
)

POSTER_URL = "https://img.example.test/poster.jpg"
FANART_URL = "https://img.example.test/fanart.jpg"


def make_jpeg(width: int = 600, height: int = 900, seed: int = 0) -> bytes:
    im = Image.effect_noise((width, height), 64 + seed).convert("RGB")
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def make_meta(title: str = "影片标题", mid: str = "1", number: str = "") -> Metadata:
    return Metadata(
        provider="fake", id=str(mid), title=title, original_title=title,
        kind="movie", is_tv=False, year="2024", premiered="2024-05-01",
        runtime=110, actors=["演员A"], number=number,
        poster_urls=[POSTER_URL],
        fanart_candidates=[ImageCandidate(url=FANART_URL, width=1600, height=900)],
        detail_url="https://fake.example.test/subject/%s" % mid,
    )


def sr(sid: str = "1", title: str = "影片标题") -> SearchResult:
    return SearchResult(
        provider="fake", id=str(sid), title=title, year="2024",
        kind_hint="movie", url="https://fake.example.test/subject/%s" % sid,
    )


class FakeProvider(BaseProvider):
    key = "fake"
    display_name = "测试数据源"

    def __init__(self, search_map=None, meta_map=None, search_error=None):
        super().__init__()
        self.search_map = dict(search_map or {})
        self.meta_map = dict(meta_map or {})
        self.search_error = search_error
        self.search_calls = []

    def search(self, keyword, limit=20):
        self.search_calls.append(keyword)
        if self.search_error is not None:
            raise self.search_error
        return list(self.search_map.get(keyword, []))

    def fetch_metadata(self, subject_id):
        value = self.meta_map.get(str(subject_id))
        if value is None:
            raise NetworkError("未找到条目：%s" % subject_id)
        return value

    def download_image(self, url, referer=""):
        return make_jpeg(600, 900) if "poster" in url else make_jpeg(1600, 900, seed=5)


class RescanRetryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="rescan_retry_")
        self.root = Path(self._tmp.name)
        self.src = self.root / "src"
        self.out = self.root / "out"
        self.src.mkdir()
        self.out.mkdir()
        self.store = TaskStore(self.root / "tasks.db")

    def tearDown(self) -> None:
        try:
            self.store.close()
        except Exception:  # noqa: BLE001
            pass
        self._tmp.cleanup()

    def _video(self, name: str, content: bytes = b"video-bytes") -> Path:
        path = self.src / name
        path.write_bytes(content)
        return path

    def test_failed_task_is_retried_on_rescan(self):
        video = self._video("失败后重试.mkv")
        broken = FakeProvider(search_error=NetworkError("网络失败（模拟）"))
        first = pipeline.process_batch(self.store, broken, [video], self.out)
        self.assertEqual(first["failed"], 1)
        self.assertEqual(self.store.get_by_path(str(video))["status"], STATUS_FAILED)
        self.assertEqual(len(broken.search_calls), 1)

        working = FakeProvider(
            search_map={"失败后重试": [sr("1", "失败后重试")]},
            meta_map={"1": make_meta(title="失败后重试", mid="1")},
        )
        second = pipeline.process_batch(self.store, working, [video], self.out)
        self.assertEqual(second["skipped"], 0, "失败任务再次扫描不应被跳过")
        self.assertEqual(second["success"], 1)
        self.assertEqual(len(working.search_calls), 1, "再次扫描应重新搜索失败任务")
        self.assertEqual(self.store.get_by_path(str(video))["status"], STATUS_SUCCESS)

    def test_unmatched_task_is_retried_on_rescan(self):
        video = self._video("未匹配后重试.mkv")
        empty = FakeProvider(search_map={"未匹配后重试": []})
        first = pipeline.process_batch(self.store, empty, [video], self.out)
        self.assertEqual(first["unmatched"], 1)
        self.assertEqual(self.store.get_by_path(str(video))["status"], STATUS_UNMATCHED)

        found = FakeProvider(
            search_map={"未匹配后重试": [sr("2", "未匹配后重试")]},
            meta_map={"2": make_meta(title="未匹配后重试", mid="2")},
        )
        second = pipeline.process_batch(self.store, found, [video], self.out)
        self.assertEqual(second["skipped"], 0, "未匹配任务再次扫描不应被跳过")
        self.assertEqual(second["success"], 1)
        self.assertEqual(len(found.search_calls), 1)
        self.assertEqual(self.store.get_by_path(str(video))["status"], STATUS_SUCCESS)

    def test_confirm_task_is_still_skipped_on_rescan(self):
        video = self._video("待确认保留.mkv")
        provider = FakeProvider(search_map={"待确认保留": [sr("1", "候选甲"), sr("2", "候选乙")]})
        first = pipeline.process_batch(self.store, provider, [video], self.out)
        self.assertEqual(first["confirm"], 1)
        self.assertEqual(self.store.get_by_path(str(video))["status"], STATUS_CONFIRM)

        second = pipeline.process_batch(self.store, provider, [video], self.out)
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(len(provider.search_calls), 1, "待确认任务保留给人工，不应自动重试")
        self.assertEqual(self.store.get_by_path(str(video))["status"], STATUS_CONFIRM)

    def test_user_skipped_task_is_still_skipped_on_rescan(self):
        video = self._video("人工跳过保留.mkv")
        provider = FakeProvider(search_map={"人工跳过保留": [sr("1", "人工跳过保留")]})
        pipeline.process_batch(self.store, provider, [video], self.out)
        task = self.store.get_by_path(str(video))
        self.store.update_task(int(task["id"]), status=STATUS_SKIPPED, stage="已跳过")
        provider.search_calls.clear()

        second = pipeline.process_batch(self.store, provider, [video], self.out)
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(provider.search_calls, [], "人工跳过的任务不应被自动重试")
        self.assertEqual(self.store.get_by_path(str(video))["status"], STATUS_SKIPPED)

    def test_open_dir_prefers_organized_target(self):
        from scrapercraft.gui import task_explorer_target
        video = self._video("定位测试.mkv")
        organized = self.out / "演员A" / "定位测试" / "定位测试.mkv"
        organized.parent.mkdir(parents=True)
        organized.write_bytes(b"video-bytes")
        task = {"status": STATUS_SUCCESS, "video_path": str(video), "output_path": str(organized)}
        self.assertEqual(task_explorer_target(task), organized, "已整理任务应定位目标文件（目标目录）")
        # 未整理 / 失败任务：output_path 为空，定位源视频
        failed = {"status": STATUS_FAILED, "video_path": str(video), "output_path": ""}
        self.assertEqual(task_explorer_target(failed), video)
        # 目标文件被移走但目标目录存在：打开目标目录
        organized.unlink()
        self.assertEqual(task_explorer_target(task), organized.parent)
        # 两者都不存在：文件与所在目录均缺失时返回 None
        video.unlink()
        organized.parent.rmdir()
        self.src.rmdir()
        self.assertIsNone(task_explorer_target(task))

    def test_success_backfills_task_code_from_meta_number(self):
        video = self._video("SceneWithNoCode.mkv")
        provider = FakeProvider(
            search_map={"SceneWithNoCode": [sr("7", "SceneWithNoCode")]},
            meta_map={"7": make_meta(title="SceneWithNoCode", mid="7",
                                     number="Studio.25.08.26")},
        )
        summary = pipeline.process_batch(self.store, provider, [video], self.out)
        self.assertEqual(summary["success"], 1)
        task = self.store.get_by_path(str(video))
        self.assertEqual(task["code"], "Studio.25.08.26",
                         "文件名无番号时，成功刮削后应回填数据源给出的番号")


if __name__ == "__main__":
    unittest.main()
