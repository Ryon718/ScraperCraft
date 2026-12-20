# -*- coding: utf-8 -*-
"""MadouEmbyScraper v0.7.0 新功能单元测试（离线）。

覆盖：
1. 单实例锁（acquire / 第二次被拒 / release 后可再获取 / 上下文管理）；
2. NFO 防覆盖字段：lockdata、dateadded、actor order、set，以及引擎 / 整理器的 lock_nfo 透传；
3. 源目录已有 NFO 的跳过开关（默认跳过、关闭后重新处理、用户手动跳过不受影响）与配置读写；
4. 搜索 / 详情本地缓存：ResultCache、CachedProvider、序列化、异常不缓存、流水线复用、CLI 包装；
5. 批量暂停 / 继续：影片之间暂停、暂停时停止、跨盘复制分块暂停、整理器暂停、批量重试暂停；
6. 失败任务中心：按原因分组统计、CSV 导出（BOM / 转义 / 原子写入）。
"""

from __future__ import annotations

import csv
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for _p in (str(BASE), str(TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from emby_scraper import cache as cache_mod  # noqa: E402
from emby_scraper import cli, engine, nfo, organizer, pipeline, report  # noqa: E402
from emby_scraper.cache import (  # noqa: E402
    CachedProvider,
    ResultCache,
    metadata_from_dict,
    metadata_to_dict,
    wrap_provider,
)
from emby_scraper.config import (  # noqa: E402
    AppConfig,
    CacheSettings,
    LibrarySettings,
    NetworkSettings,
)
from emby_scraper.errors import NetworkError, ProviderError  # noqa: E402
from emby_scraper.models import ImageCandidate  # noqa: E402
from emby_scraper.naming import sanitize_filename  # noqa: E402
from emby_scraper.single_instance import InstanceLock  # noqa: E402
from emby_scraper.taskstore import (  # noqa: E402
    FAIL_AMBIGUOUS,
    FAIL_IMAGE,
    FAIL_NETWORK,
    FAIL_NO_RESULT,
    STATUS_CONFIRM,
    STATUS_FAILED,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    STATUS_UNMATCHED,
    TaskStore,
)
from test_v04 import FakeProvider, make_meta, sr  # noqa: E402


class V07Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="v07_test_")
        self.root = Path(self._tmp.name)
        self.src = self.root / "src"
        self.out = self.root / "out"
        self.src.mkdir()
        self.out.mkdir()
        self._stores = []

    def tearDown(self) -> None:
        for store in getattr(self, "_stores", []):
            try:
                store.close()
            except Exception:  # noqa: BLE001
                pass
        self._stores = []
        self._tmp.cleanup()

    def _track(self, store: TaskStore) -> TaskStore:
        self._stores.append(store)
        return store

    def mkvideo(self, name: str, content=b"video-bytes", folder=None) -> Path:
        folder = folder or self.src
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_bytes(content)
        return path

    def provider(self, title="影片标题", actors=None, search_title=None, mid="1") -> FakeProvider:
        actors = list(actors or ["演员A", "演员B"])
        meta = make_meta(title=title, actors=actors, mid=mid)
        return FakeProvider(
            search_map={search_title or title: [sr(mid, search_title or title)]},
            meta_map={mid: meta},
        )


# =========================================================================== 1. 单实例锁
class SingleInstanceTests(V07Base):
    def test_second_acquire_fails_until_release(self):
        path = self.root / "data" / "app.lock"
        first = InstanceLock(path)
        self.assertTrue(first.acquire())
        self.assertTrue(first.locked)
        self.assertTrue(path.is_file())

        second = InstanceLock(path)
        self.assertFalse(second.acquire(), "第一个实例持锁时第二个实例必须被拒绝")
        self.assertFalse(second.locked)
        holder = second.holder_text()
        self.assertIn(str(os.getpid()), holder)
        self.assertIn("PID", holder)

        first.release()
        self.assertFalse(first.locked)
        self.assertTrue(second.acquire(), "释放后应允许再次获取")
        second.release()
        self.assertFalse(second.locked)

    def test_context_manager_and_reacquire(self):
        path = self.root / "nested" / "dir" / "app.lock"
        with InstanceLock(path) as lock:
            self.assertTrue(lock.locked)
            other = InstanceLock(path)
            self.assertFalse(other.acquire())
        self.assertFalse(lock.locked)
        again = InstanceLock(path)
        self.assertTrue(again.acquire())
        again.release()

    def test_acquire_is_idempotent_for_same_lock(self):
        path = self.root / "app.lock"
        lock = InstanceLock(path)
        self.assertTrue(lock.acquire())
        self.assertTrue(lock.acquire())
        lock.release()
        lock.release()  # 重复释放不抛异常


    def test_parser_supports_new_flags(self):
        from main import build_parser
        args = build_parser().parse_args(["--cli", "organize", "--ignore-existing-nfo", "--no-cache"])
        self.assertTrue(args.ignore_existing_nfo)
        self.assertTrue(args.no_cache)
        defaults = build_parser().parse_args(["--cli", "organize"])
        self.assertFalse(defaults.ignore_existing_nfo)
        self.assertFalse(defaults.no_cache)


class MainSingleInstanceTests(V07Base):
    def test_gui_start_refused_when_instance_lock_held(self):
        import main as main_mod
        import emby_scraper.gui as gui_mod
        from emby_scraper import paths as paths_mod

        # 使用隔离的临时锁文件：避免与正在运行的真实 GUI 实例（data/app.lock）冲突
        with tempfile.TemporaryDirectory(prefix="v07_lock_") as td:
            lock_path = Path(td) / "app.lock"
            lock = InstanceLock(lock_path)
            self.assertTrue(lock.acquire())
            shown = []
            try:
                with mock.patch.object(paths_mod, "lock_file", return_value=lock_path), \
                        mock.patch.object(gui_mod, "run_gui", side_effect=AssertionError("持锁时不应启动 GUI")), \
                        mock.patch("tkinter.messagebox.showinfo", lambda *a, **k: shown.append(a)):
                    rc = main_mod.main([])
                self.assertEqual(rc, 0)
                self.assertTrue(shown, "应弹出“程序已在运行”提示")
                self.assertIn("已在运行", str(shown[0][1]))
            finally:
                lock.release()


# =========================================================================== 2. NFO 防覆盖字段
class NfoV07Tests(V07Base):
    def test_lockdata_default_and_disabled(self):
        meta = make_meta(title="锁定测试")
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("lockdata"), "true")
        self.assertEqual(nfo.build_nfo(meta, lockdata=False).find("lockdata"), None)

    def test_dateadded_default_format_and_custom(self):
        meta = make_meta(title="日期测试")
        root = nfo.build_nfo(meta, dateadded="2024-01-02 03:04:05")
        self.assertEqual(root.findtext("dateadded"), "2024-01-02 03:04:05")
        auto = nfo.build_nfo(meta).findtext("dateadded")
        self.assertRegex(auto, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")

    def test_actor_order_and_blank_names_skipped(self):
        meta = make_meta(title="演员排序", actors=["演员甲", "  ", "演员乙", "演员丙"])
        root = nfo.build_nfo(meta)
        actors = root.findall("actor")
        self.assertEqual([a.findtext("name") for a in actors], ["演员甲", "演员乙", "演员丙"])
        self.assertEqual([a.findtext("order") for a in actors], ["0", "1", "2"])
        self.assertTrue(all(a.findtext("type") == "Actor" for a in actors))

    def test_set_from_extra_dict_and_string(self):
        meta = make_meta(title="系列影片", extra={"set": {"name": "流浪地球系列", "overview": "系列简介"}})
        el = nfo.build_nfo(meta).find("set")
        self.assertIsNotNone(el)
        self.assertEqual(el.findtext("name"), "流浪地球系列")
        self.assertEqual(el.findtext("overview"), "系列简介")

        meta2 = make_meta(title="系列影片2", extra={"set": "某系列"})
        el2 = nfo.build_nfo(meta2).find("set")
        self.assertEqual(el2.findtext("name"), "某系列")
        self.assertIsNone(el2.find("overview"))

        self.assertIsNone(nfo.build_nfo(make_meta(title="普通影片")).find("set"))

    def test_write_nfo_file_roundtrip(self):
        meta = make_meta(title="落盘测试", actors=["甲", "乙"])
        path = self.root / "out.nfo"
        nfo.write_nfo(meta, path, lockdata=False, dateadded="2024-05-06 07:08:09")
        root = ET.parse(path).getroot()
        self.assertEqual(root.findtext("dateadded"), "2024-05-06 07:08:09")
        self.assertIsNone(root.find("lockdata"))
        self.assertEqual([a.findtext("order") for a in root.findall("actor")], ["0", "1"])

    def test_engine_library_assets_respects_lockdata(self):
        provider = self.provider(title="锁定开关")
        meta = make_meta(title="锁定开关", actors=["演员A"])
        folder = self.root / "lib1"
        engine.write_library_assets(provider, meta, folder, lockdata=True)
        self.assertEqual(ET.parse(folder / "movie.nfo").getroot().findtext("lockdata"), "true")

        folder2 = self.root / "lib2"
        engine.write_library_assets(provider, meta, folder2, lockdata=False)
        self.assertIsNone(ET.parse(folder2 / "movie.nfo").getroot().find("lockdata"))

    def test_organize_video_lock_nfo_flag(self):
        video = self.mkvideo("锁定整理.mkv", b"lock-nfo-video")
        provider = self.provider(title="锁定整理")
        outcome = organizer.organize_video(
            provider, make_meta(title="锁定整理", actors=["演员L"]), video, self.out, lock_nfo=False,
        )
        self.assertTrue(outcome.ok, outcome.detail)
        root = ET.parse(outcome.target_dir / "movie.nfo").getroot()
        self.assertIsNone(root.find("lockdata"))
        self.assertIsNotNone(root.findtext("dateadded"))
        self.assertEqual(root.findtext("sorttitle"), "锁定整理")

        video2 = self.mkvideo("锁定整理2.mkv", b"lock-nfo-video-2")
        outcome2 = organizer.organize_video(
            provider, make_meta(title="锁定整理2", actors=["演员L"]), video2, self.out,
        )
        self.assertTrue(outcome2.ok, outcome2.detail)
        self.assertEqual(ET.parse(outcome2.target_dir / "movie.nfo").getroot().findtext("lockdata"), "true")


# =========================================================================== 3. 源目录 NFO 跳过开关
class SkipExistingNfoTests(V07Base):
    def _store(self):
        return self._track(TaskStore(self.root / "tasks.db"))

    def test_default_skips_video_with_existing_source_nfo(self):
        video = self.mkvideo("跳过影片.mkv")
        (self.src / "跳过影片.nfo").write_text("<movie><title>旧</title></movie>", encoding="utf-8")
        provider = self.provider(title="跳过影片")
        store = self._store()
        summary = pipeline.process_batch(store, provider, [video], self.out)
        task = store.get_by_path(str(video))
        self.assertEqual(task["status"], STATUS_SKIPPED)
        self.assertTrue(task["stage"].startswith("已存在 NFO"))
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(provider.search_calls, [], "已有 NFO 的影片不应再请求数据源")
        self.assertTrue(video.exists(), "源目录 NFO 跳过时不得移动原视频")
        self.assertEqual(list(self.out.rglob("*.mkv")), [])

    def test_disabled_switch_processes_video_with_source_nfo(self):
        video = self.mkvideo("忽略NFO影片.mkv")
        (self.src / "忽略NFO影片.nfo").write_text("<movie><title>旧</title></movie>", encoding="utf-8")
        provider = self.provider(title="忽略NFO影片", actors=["演员N"])
        store = self._store()
        summary = pipeline.process_batch(store, provider, [video], self.out, skip_if_nfo=False)
        self.assertEqual(summary["success"], 1)
        task = store.get_by_path(str(video))
        self.assertEqual(task["status"], STATUS_SUCCESS)
        self.assertTrue((self.out / "演员N" / "忽略NFO影片" / "忽略NFO影片.mkv").exists())
        self.assertFalse(video.exists())

    def test_previously_auto_skipped_task_reprocessed_when_switch_off(self):
        video = self.mkvideo("重新处理影片.mkv")
        (self.src / "重新处理影片.nfo").write_text("<movie><title>旧</title></movie>", encoding="utf-8")
        provider = self.provider(title="重新处理影片", actors=["演员P"])
        store = self._store()
        pipeline.process_batch(store, provider, [video], self.out)
        self.assertEqual(store.get_by_path(str(video))["status"], STATUS_SKIPPED)

        summary = pipeline.process_batch(store, provider, [video], self.out, skip_if_nfo=False)
        self.assertEqual(summary["success"], 1, "关闭开关后上次因源目录 NFO 自动跳过的任务应重新处理")
        self.assertEqual(store.get_by_path(str(video))["status"], STATUS_SUCCESS)

    def test_user_skipped_task_stays_skipped_even_when_switch_off(self):
        video = self.mkvideo("人工跳过.mkv")
        provider = FakeProvider(
            search_map={"人工跳过": [sr("1", "候选甲"), sr("2", "候选乙")]},
            meta_map={"1": make_meta(title="候选甲", mid="1"), "2": make_meta(title="候选乙", mid="2")},
        )
        store = self._store()
        pipeline.process_batch(store, provider, [video], self.out)
        task = store.get_by_path(str(video))
        self.assertEqual(task["status"], STATUS_CONFIRM)
        store.update_task(int(task["id"]), status=STATUS_SKIPPED, stage="已跳过")
        calls_before = len(provider.search_calls)

        summary = pipeline.process_batch(store, provider, [video], self.out, skip_if_nfo=False)
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(store.get_by_path(str(video))["status"], STATUS_SKIPPED)
        self.assertEqual(len(provider.search_calls), calls_before, "人工跳过的任务不应被自动重试")

    def test_prepare_task_flag_directly(self):
        video = self.mkvideo("直接调用.mkv")
        video.with_suffix(".nfo").write_text("<movie/>", encoding="utf-8")
        store = self._store()
        prepared = pipeline.prepare_task(store, video, "fake", skip_if_nfo=True)
        self.assertEqual(prepared.action, "skip_manual")
        prepared2 = pipeline.prepare_task(store, video, "fake", skip_if_nfo=False)
        self.assertEqual(prepared2.action, "process")

    def test_config_roundtrip_and_legacy_defaults(self):
        path = self.root / "config.json"
        cfg = AppConfig(
            library=LibrarySettings(skip_if_nfo=False, lock_nfo=False),
            cache=CacheSettings(enabled=False, ttl_hours=48),
        )
        self.assertTrue(cfg.save(path))
        loaded = AppConfig.load(path)
        self.assertFalse(loaded.library.skip_if_nfo)
        self.assertFalse(loaded.library.lock_nfo)
        self.assertFalse(loaded.cache.enabled)
        self.assertEqual(loaded.cache.ttl_hours, 48)

        legacy = self.root / "legacy.json"
        legacy.write_text('{"provider": "douban", "library": {"recursive": true}}', encoding="utf-8")
        old = AppConfig.load(legacy)
        self.assertTrue(old.library.skip_if_nfo, "旧配置默认：源目录已有 NFO 跳过")
        self.assertTrue(old.library.lock_nfo, "旧配置默认：写入 lockdata")
        self.assertTrue(old.cache.enabled, "旧配置默认：启用缓存")
        self.assertEqual(old.cache.ttl_hours, 24)

    def test_cache_settings_clamped(self):
        self.assertEqual(CacheSettings(ttl_hours=0).normalized().ttl_hours, 1)
        self.assertEqual(CacheSettings(ttl_hours=99999).normalized().ttl_hours, 720)
        self.assertEqual(CacheSettings(ttl_hours="abc").normalized().ttl_hours, 24)


# =========================================================================== 4. 本地缓存
class CacheV07Tests(V07Base):
    def _cache(self, ttl=3600, enabled=True):
        return ResultCache(self.root / "cache", ttl_seconds=ttl, enabled=enabled)

    def test_result_cache_roundtrip_clear_and_stats(self):
        cache = self._cache()
        self.assertEqual(cache.get("ns", "k", "miss"), "miss")
        self.assertTrue(cache.set("ns", "k", {"items": [1, 2, 3], "标题": "流浪地球"}))
        self.assertEqual(cache.get("ns", "k"), {"items": [1, 2, 3], "标题": "流浪地球"})
        self.assertEqual(cache.get("ns", "other", "miss"), "miss")
        stats = cache.stats()
        self.assertEqual(stats["files"], 1)
        self.assertGreater(stats["bytes"], 0)
        self.assertEqual(cache.clear(), 1)
        self.assertEqual(cache.stats(), {"files": 0, "bytes": 0})
        self.assertEqual(cache.get("ns", "k", "miss"), "miss")

    def test_result_cache_expired_entry_removed(self):
        cache = self._cache(ttl=100)
        cache.set("ns", "k", "value")
        path = cache._path("ns", "k")
        self.assertTrue(path.exists())
        data = json.loads(path.read_text(encoding="utf-8"))
        data["expires"] = time.time() - 5
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(cache.get("ns", "k", "expired"), "expired")
        self.assertFalse(path.exists(), "过期缓存应被清理")

    def test_result_cache_corrupt_file_is_miss(self):
        cache = self._cache()
        cache.set("ns", "k", "ok")
        cache._path("ns", "k").write_text("{not json", encoding="utf-8")
        self.assertIsNone(cache.get("ns", "k"))
        self.assertFalse(cache._path("ns", "k").exists())

    def test_result_cache_disabled_and_unserializable(self):
        disabled = self._cache(enabled=False)
        self.assertFalse(disabled.set("ns", "k", "v"))
        self.assertEqual(disabled.get("ns", "k", "miss"), "miss")

        cache = self._cache()
        self.assertFalse(cache.set("ns", "bad", object()))
        self.assertEqual(cache.get("ns", "bad", "miss"), "miss")

        zero = self._cache(ttl=0)
        self.assertFalse(zero.set("ns", "k", "v"))

    def test_cached_provider_caches_search_without_calling_inner(self):
        provider = FakeProvider(
            search_map={"流浪地球": [sr("1", "流浪地球")]},
            meta_map={"1": make_meta(title="流浪地球", mid="1")},
        )
        cached = wrap_provider(provider, self._cache())
        self.assertIsInstance(cached, CachedProvider)
        first = cached.search("流浪地球")
        self.assertEqual([r.title for r in first], ["流浪地球"])
        self.assertEqual(provider.search_calls, ["流浪地球"])
        # 清空内部映射：若命中缓存，仍能返回同样结果
        provider.search_map.clear()
        second = cached.search("流浪地球")
        self.assertEqual([(r.id, r.title, r.url) for r in second], [(r.id, r.title, r.url) for r in first])
        self.assertEqual(provider.search_calls, ["流浪地球"], "第二次命中缓存不应再次请求数据源")
        # 不同关键词仍走数据源
        cached.search("其他片名")
        self.assertEqual(len(provider.search_calls), 2)

    def test_cached_provider_caches_metadata(self):
        provider = FakeProvider(meta_map={"7": make_meta(title="缓存详情", actors=["甲", "乙"], mid="7")})
        cached = wrap_provider(provider, self._cache())
        meta = cached.fetch_metadata("7")
        self.assertEqual(meta.title, "缓存详情")
        provider.meta_map.clear()
        meta2 = cached.fetch_metadata("7")
        self.assertEqual(meta2.title, "缓存详情")
        self.assertEqual(meta2.actors, ["甲", "乙"])
        self.assertEqual([c.url for c in meta2.fanart_candidates], [c.url for c in meta.fanart_candidates])
        provider.meta_map["8"] = make_meta(title="新详情", mid="8")
        self.assertEqual(cached.fetch_metadata("8").title, "新详情")

    def test_cached_provider_does_not_cache_errors(self):
        provider = FakeProvider(search_error=NetworkError("网络不可用"), meta_error=NetworkError("网络不可用"))
        cached = wrap_provider(provider, self._cache())
        for _ in range(2):
            with self.assertRaises(NetworkError):
                cached.search("失败片名")
            with self.assertRaises(NetworkError):
                cached.fetch_metadata("1")
        self.assertEqual(len(provider.search_calls), 2, "异常结果不应被缓存")
        self.assertEqual(self._cache().stats()["files"], 0)

    def test_cached_provider_delegates_attributes_and_parse_url(self):
        provider = FakeProvider()
        cached = wrap_provider(provider, self._cache())
        self.assertEqual(cached.key, "fake")
        self.assertEqual(cached.display_name, "测试数据源")
        self.assertIs(cached.supports_direct_url, True)
        self.assertEqual(cached.parse_url("fake://123"), "123")
        self.assertIsNone(cached.parse_url("https://other.test/1"))
        self.assertIs(cached.inner, provider)
        self.assertIn("CachedProvider", repr(cached))

        from test_v04 import DummyNoUrlProvider
        no_url = DummyNoUrlProvider()
        wrapped_nourl = wrap_provider(no_url, self._cache())
        self.assertIs(wrapped_nourl.supports_direct_url, False, "转发时不得被基类默认值遮蔽")

    def test_wrap_provider_disabled_returns_inner(self):
        provider = FakeProvider()
        self.assertIs(wrap_provider(provider, self._cache(enabled=False)), provider)
        self.assertIs(wrap_provider(provider, None), provider)

    def test_metadata_roundtrip_preserves_all_fields(self):
        meta = make_meta(
            title="序列化影片", original_title="Original", actors=["甲", "乙"], mid="9",
            extra={"set": {"name": "系列"}, "durations": ["2小时"]},
        )
        meta.aka = ["又名一"]
        meta.rating = 8.6
        meta.episodes_count = 12
        data = json.loads(json.dumps(metadata_to_dict(meta), ensure_ascii=False))
        back = metadata_from_dict(data)
        for field in ("provider", "id", "title", "original_title", "kind", "is_tv", "year", "premiered",
                      "plot", "genres", "countries", "languages", "runtime", "rating", "directors",
                      "actors", "aka", "tags", "poster_urls", "detail_url", "episodes_count", "extra"):
            self.assertEqual(getattr(back, field), getattr(meta, field), field)
        self.assertEqual(len(back.fanart_candidates), len(meta.fanart_candidates))
        self.assertIsInstance(back.fanart_candidates[0], ImageCandidate)
        self.assertEqual(back.fanart_candidates[0].url, meta.fanart_candidates[0].url)
        self.assertEqual(back.fanart_candidates[0].width, 1600)

    def test_pipeline_reuses_cached_search_between_videos(self):
        va = self.mkvideo("甲影片.mkv")
        vb = self.mkvideo("乙影片.mkv")
        # 两个同名候选 → 无法自动匹配 → 待确认（不会移动），两次使用同一关键词
        provider = FakeProvider(
            search_map={"流浪地球": [sr("1", "流浪地球"), sr("2", "流浪地球")]},
            meta_map={"1": make_meta(title="流浪地球", mid="1"),
                      "2": make_meta(title="流浪地球", mid="2")},
        )
        cached = wrap_provider(provider, self._cache())
        store = self._track(TaskStore(self.root / "tasks-cache.db"))
        res1 = pipeline.process_video(store, cached, va, self.out, query_override="流浪地球")
        res2 = pipeline.process_video(store, cached, vb, self.out, query_override="流浪地球")
        self.assertEqual(res1["task"]["status"], STATUS_CONFIRM)
        self.assertEqual(res2["task"]["status"], STATUS_CONFIRM)
        self.assertEqual(provider.search_calls, ["流浪地球"], "相同关键词第二次应命中缓存")

    def test_cli_build_provider_wraps_cache_unless_no_cache(self):
        cfg_path = self.root / "cli_config.json"
        cfg = AppConfig(provider="douban", cache=CacheSettings(enabled=True, ttl_hours=12))
        cfg.save(cfg_path)

        def make_args(**over):
            values = dict(provider="douban", config=str(cfg_path), proxy=None, interval=None,
                          timeout=None, cookie=None, no_cache=False)
            values.update(over)
            return SimpleNamespace(**values)

        provider = cli.build_provider(make_args())
        self.assertIsInstance(provider, CachedProvider)
        self.assertEqual(provider.key, "douban")

        raw = cli.build_provider(make_args(no_cache=True))
        self.assertNotIsInstance(raw, CachedProvider)
        self.assertEqual(raw.key, "douban")


# =========================================================================== 5. 暂停 / 继续
class PauseV07Tests(V07Base):
    def _store(self):
        return self._track(TaskStore(self.root / "tasks.db"))

    def test_pause_blocks_between_videos_then_resumes(self):
        videos = [self.mkvideo("暂停甲.mkv"), self.mkvideo("暂停乙.mkv")]
        provider = FakeProvider(
            search_map={"暂停甲": [sr("1", "暂停甲")], "暂停乙": [sr("2", "暂停乙")]},
            meta_map={"1": make_meta(title="暂停甲", actors=["演员A"], mid="1"),
                      "2": make_meta(title="暂停乙", actors=["演员A"], mid="2")},
        )
        store = self._store()
        pause = threading.Event()
        pause.set()
        events = []
        holder = {}

        def run():
            holder["summary"] = pipeline.process_batch(
                store, provider, videos, self.out, on_event=events.append, pause=pause,
            )

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        deadline = time.time() + 3
        while time.time() < deadline and not any(
                e.get("type") == "paused" and e.get("paused") for e in events):
            time.sleep(0.02)
        time.sleep(0.25)
        self.assertTrue(worker.is_alive(), "暂停期间批量线程应保持等待")
        self.assertEqual(provider.search_calls, [], "暂停期间不应开始处理下一部影片")
        self.assertTrue(any(e.get("type") == "paused" and e.get("paused") for e in events))

        pause.clear()
        worker.join(8)
        self.assertFalse(worker.is_alive())
        summary = holder["summary"]
        self.assertFalse(summary["stopped"])
        self.assertEqual(summary["done"], 2)
        self.assertEqual(summary["success"], 2)
        self.assertEqual(set(provider.search_calls), {"暂停甲", "暂停乙"})
        self.assertEqual(len(provider.search_calls), 2)
        paused_flags = [e.get("paused") for e in events if e.get("type") == "paused"]
        self.assertEqual(paused_flags, [True, False])
        self.assertTrue((self.out / "演员A" / "暂停甲" / "暂停甲.mkv").exists())
        self.assertTrue((self.out / "演员A" / "暂停乙" / "暂停乙.mkv").exists())

    def test_stop_while_paused_ends_batch_without_processing(self):
        videos = [self.mkvideo("停止甲.mkv"), self.mkvideo("停止乙.mkv")]
        provider = FakeProvider()
        store = self._store()
        pause = threading.Event()
        stop = threading.Event()
        pause.set()
        holder = {}

        def run():
            holder["summary"] = pipeline.process_batch(
                store, provider, videos, self.out, stop_event=stop, pause=pause,
            )

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        time.sleep(0.25)
        self.assertTrue(worker.is_alive())
        stop.set()
        worker.join(5)
        self.assertFalse(worker.is_alive(), "暂停状态下收到停止应立即结束")
        summary = holder["summary"]
        self.assertTrue(summary["stopped"])
        self.assertEqual(summary["done"], 0)
        self.assertEqual(provider.search_calls, [])

    def test_move_file_pauses_between_chunks_then_finishes(self):
        content = os.urandom(9 * 1024 * 1024)
        src = self.mkvideo("暂停复制.mkv", content)
        dst_dir = self.root / "dst_move"
        dst_dir.mkdir()
        dst = dst_dir / "暂停复制.mkv"
        paused = threading.Event()
        paused.set()
        errors = []

        def run():
            try:
                with mock.patch.object(organizer, "_fast_rename", return_value=False):
                    organizer._move_file(src, dst, pause=lambda: paused.is_set())
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        time.sleep(0.3)
        self.assertTrue(worker.is_alive(), "暂停时跨盘复制应阻塞等待")
        self.assertTrue(src.exists())
        self.assertFalse(dst.exists(), "暂停期间不应完成文件落地")
        paused.clear()
        worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(dst.exists())
        self.assertFalse(src.exists())
        self.assertEqual(dst.read_bytes(), content)
        self.assertEqual([p.name for p in dst_dir.iterdir()], ["暂停复制.mkv"])

    def test_cancel_during_pause_still_cancels_move(self):
        content = os.urandom(9 * 1024 * 1024)
        src = self.mkvideo("暂停取消.mkv", content)
        dst_dir = self.root / "dst_cancel"
        dst_dir.mkdir()
        dst = dst_dir / "暂停取消.mkv"
        paused = threading.Event()
        paused.set()
        stop = threading.Event()
        errors = []

        def run():
            try:
                with mock.patch.object(organizer, "_fast_rename", return_value=False):
                    organizer._move_file(src, dst, cancel=stop.is_set, pause=lambda: paused.is_set())
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        time.sleep(0.25)
        stop.set()
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], organizer.MoveCancelled)
        self.assertTrue(src.exists(), "暂停中停止必须保留源文件")
        self.assertEqual([p.name for p in dst_dir.iterdir()], [], "不得残留 .part 临时文件")

    def test_organize_video_pause_wired_to_move(self):
        content = os.urandom(8 * 1024 * 1024)
        video = self.mkvideo("暂停整理.mkv", content)
        provider = self.provider(title="暂停整理", actors=["演员Z"])
        paused = threading.Event()
        paused.set()
        holder = {}

        def run():
            with mock.patch.object(organizer, "_fast_rename", return_value=False):
                holder["outcome"] = organizer.organize_video(
                    provider, make_meta(title="暂停整理", actors=["演员Z"]), video, self.out,
                    pause=lambda: paused.is_set(),
                )

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        time.sleep(0.3)
        self.assertTrue(worker.is_alive(), "整理器应把暂停传给跨盘复制")
        self.assertTrue(video.exists())
        paused.clear()
        worker.join(15)
        self.assertFalse(worker.is_alive())
        outcome = holder["outcome"]
        self.assertTrue(outcome.ok, outcome.detail)
        self.assertTrue((self.out / "演员Z" / "暂停整理" / "暂停整理.mkv").exists())
        self.assertFalse(video.exists())

    def test_process_task_ids_pause_and_resume(self):
        video = self.mkvideo("重试暂停.mkv")
        provider = FakeProvider(
            search_map={"重试暂停": []},
            meta_map={},
        )
        store = self._store()
        pipeline.process_video(store, provider, video, self.out)
        task = store.get_by_path(str(video))
        self.assertEqual(task["status"], STATUS_UNMATCHED)

        provider.search_map["重试暂停"] = [sr("5", "重试暂停")]
        provider.meta_map["5"] = make_meta(title="重试暂停", actors=["演员R"], mid="5")
        calls_before = len(provider.search_calls)
        pause = threading.Event()
        pause.set()
        holder = {}

        def run():
            holder["summary"] = pipeline.process_task_ids(
                store, provider, [int(task["id"])], self.out, pause=pause,
            )

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        time.sleep(0.25)
        self.assertTrue(worker.is_alive())
        self.assertEqual(len(provider.search_calls), calls_before, "暂停期间不应重试任务")
        pause.clear()
        worker.join(8)
        self.assertFalse(worker.is_alive())
        self.assertEqual(holder["summary"]["success"], 1)
        self.assertEqual(store.get(int(task["id"]))["status"], STATUS_SUCCESS)


# =========================================================================== 6. 失败任务中心
class FailureCenterV07Tests(V07Base):
    def _store(self):
        return self._track(TaskStore(self.root / "tasks.db"))

    def _add(self, store, name, status=STATUS_FAILED, reason="", **fields):
        tid = store.insert_task(
            str(self.src / name), source_dir=str(self.src), code=fields.pop("code", ""),
            query=fields.pop("query", ""), provider=fields.pop("provider", "fake"),
            status=status, stage=fields.pop("stage", ""),
        )
        extra = {"status": status, "failure_reason": reason}
        extra.update(fields)
        store.update_task(tid, **extra)
        return tid

    def test_failure_counts_group_and_sort(self):
        store = self._store()
        self.assertEqual(store.failure_counts(), {})
        self._add(store, "a.mkv", STATUS_FAILED, FAIL_NO_RESULT)
        self._add(store, "b.mkv", STATUS_UNMATCHED, FAIL_NO_RESULT)
        self._add(store, "c.mkv", STATUS_FAILED, FAIL_NO_RESULT)
        self._add(store, "d.mkv", STATUS_FAILED, FAIL_NETWORK)
        self._add(store, "e.mkv", STATUS_CONFIRM, FAIL_AMBIGUOUS)
        self._add(store, "f.mkv", STATUS_FAILED, "")
        self._add(store, "g.mkv", STATUS_SUCCESS, "")
        counts = store.failure_counts()
        self.assertEqual(counts, {
            FAIL_NO_RESULT: 3, FAIL_NETWORK: 1, FAIL_AMBIGUOUS: 1, "未分类": 1,
        })
        self.assertEqual(list(counts.keys())[0], FAIL_NO_RESULT, "按数量降序")
        self.assertNotIn("g.mkv", [Path(t["video_path"]).name for t in store.failure_tasks()
                                   if t["status"] == STATUS_SUCCESS])

    def test_export_failures_csv_bom_headers_and_escaping(self):
        store = self._store()
        t1 = self._add(store, "带,逗号.mkv", STATUS_FAILED, FAIL_IMAGE, code="ABC-123",
                       query="片名", error_detail='错误含,逗号与"引号"\n以及换行', matched_title="匹配片")
        t2 = self._add(store, "网络失败.mkv", STATUS_FAILED, FAIL_NETWORK, attempts=2,
                       error_detail="超时")
        rows = store.failure_tasks()
        rows = sorted(rows, key=lambda t: int(t["id"]))
        target = self.root / "导出" / "失败任务.csv"
        count = report.export_failures_csv(target, rows)
        self.assertEqual(count, 2)
        self.assertTrue(target.is_file())
        self.assertFalse(target.with_name(target.name + ".tmp").exists())
        raw = target.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "CSV 应带 UTF-8 BOM 以便 Excel 直接打开")
        text = raw.decode("utf-8-sig", errors="replace")
        parsed = list(csv.reader(text.splitlines(keepends=True)))
        self.assertEqual(parsed[0], report.FAILURE_CSV_HEADERS)
        self.assertEqual(len(parsed), 3)
        row1 = dict(zip(report.FAILURE_CSV_HEADERS, parsed[1]))
        self.assertEqual(row1["原始视频文件名"], "带,逗号.mkv")
        self.assertEqual(row1["识别番号"], "ABC-123")
        self.assertEqual(row1["失败原因"], FAIL_IMAGE)
        self.assertEqual(row1["当前状态"], "失败")
        self.assertEqual(row1["错误详情"], '错误含,逗号与"引号"\n以及换行')
        self.assertEqual(row1["匹配影片"], "匹配片")
        row2 = dict(zip(report.FAILURE_CSV_HEADERS, parsed[2]))
        self.assertEqual(row2["尝试次数"], "2")
        self.assertEqual(row2["失败原因"], FAIL_NETWORK)
        self.assertEqual(int(row2["ID"]), int(t2))
        self.assertEqual(int(row1["ID"]), int(t1))

    def test_failure_row_values_for_skipped_and_empty(self):
        row = report.failure_row_values({"video_path": "", "status": STATUS_SKIPPED, "id": 3})
        values = dict(zip(report.FAILURE_CSV_HEADERS, row))
        self.assertEqual(values["原始视频文件名"], "")
        self.assertEqual(values["当前状态"], "已跳过")
        self.assertEqual(values["失败原因"], "")
        # 仅表头的空导出
        csv_text = report.failure_rows_to_csv([])
        self.assertEqual(csv_text.strip().splitlines()[0], ",".join(report.FAILURE_CSV_HEADERS))


if __name__ == "__main__":
    unittest.main(verbosity=2)
