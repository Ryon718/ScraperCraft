# -*- coding: utf-8 -*-
"""v0.8.0 U3：ProviderPool 并行调度 / 超时 / 重试 / 失败隔离 / 健康状态 / URL 路由（离线）。"""

from __future__ import annotations

import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft.config import MultiSourceSettings  # noqa: E402
from scrapercraft.errors import (  # noqa: E402
    NetworkError,
    ParseError,
    ProviderAuthError,
    ProviderError,
    UnsupportedUrlError,
)
from scrapercraft.models import Metadata, SearchResult  # noqa: E402
from scrapercraft.providers.base import BaseProvider  # noqa: E402
from scrapercraft.providers.scheduler import (  # noqa: E402
    ProviderPool,
    ProviderRef,
    SearchBatch,
)
from scrapercraft.taskstore import TaskStore  # noqa: E402


class FakeProvider(BaseProvider):
    key = "fake"
    display_name = "假数据源"
    description = "测试用"
    supports_direct_url = False

    def __init__(self, key="fake", display="假数据源", *, results=None, delay=0.0,
                 fail=None, fail_times=0, internal_retries=False, url_prefix=""):
        super().__init__(options={})
        self.key = key
        self.display_name = display
        self._results = list(results or [])
        self.delay = float(delay)
        self.fail = fail
        self.fail_times = int(fail_times)
        self.calls = 0
        self.fetch_calls = 0
        self._lock = threading.Lock()
        self._active = 0
        self.max_active = 0
        if internal_retries:
            self.internal_retries = True
        self.url_prefix = url_prefix
        if url_prefix:
            self.supports_direct_url = True
        self.meta_by_id = {}

    def search(self, keyword, limit=20):
        with self._lock:
            self.calls += 1
            call_no = self.calls
            self._active += 1
            self.max_active = max(self.max_active, self._active)
        try:
            if self.delay:
                time.sleep(self.delay)
            if self.fail is not None and call_no <= self.fail_times or (self.fail is not None and self.fail_times < 0):
                raise self.fail
            return [SearchResult(provider=self.key, id="%s-%s" % (self.key, keyword),
                                 title="%s 标题" % self.key, year="2024",
                                 score=float(i)) for i, _ in enumerate(self._results or [1])]
        finally:
            with self._lock:
                self._active -= 1

    def fetch_metadata(self, subject_id):
        self.fetch_calls += 1
        if self.delay:
            time.sleep(self.delay)
        if self.fail is not None and self.fail_times < 0:
            raise self.fail
        if subject_id in self.meta_by_id:
            return self.meta_by_id[subject_id]
        return Metadata(provider=self.key, id=subject_id, title="%s 标题" % self.key)

    def download_image(self, url):
        return b"\xff\xd8\xff"

    def parse_url(self, url):
        text = str(url)
        if self.url_prefix and text.startswith(self.url_prefix):
            return "id-" + text.rstrip("/").rsplit("/", 1)[-1]
        return None


class PoolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pool_test_"))
        self.store = TaskStore(self.tmp / "tasks.db")

    def tearDown(self):
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)

    def _pool(self, pool_providers, **settings_kw):
        settings = MultiSourceSettings(**settings_kw).normalized()
        pool = ProviderPool(pool_providers, settings, store=self.store)
        return pool

    # ------------------------------------------------------------------ 搜索
    def test_search_all_merges_sources_and_sets_provider(self):
        p1 = FakeProvider("a", results=[1, 2])
        p2 = FakeProvider("b", results=[1])
        pool = self._pool([p1, p2])
        batch = pool.search_all("流浪地球", limit=5)
        self.assertIsInstance(batch, SearchBatch)
        self.assertEqual([c.provider for c in batch.candidates], ["a", "a", "b"])
        self.assertTrue(all(c.provider_display for c in batch.candidates))
        self.assertEqual([a.provider for a in batch.attempts], ["a", "b"])
        self.assertTrue(all(a.ok for a in batch.attempts))
        self.assertEqual([a.count for a in batch.attempts], [2, 1])
        self.assertEqual(pool.key, "a")
        self.assertTrue(batch.groups, "搜索结果应完成去重分组")

    def test_priority_order_from_settings(self):
        p1 = FakeProvider("a")
        p2 = FakeProvider("b")
        pool = self._pool([p1, p2], providers=["b", "a"])
        self.assertEqual(pool.provider_keys, ["b", "a"])
        self.assertEqual(pool.key, "b")
        batch = pool.search_all("x")
        self.assertEqual(batch.candidates[0].provider, "b")

    def test_concurrency_limit_respected(self):
        # 4 个 0.15s 源、并发上限 3：约 0.30s 完成（串行需 0.60s，并发 4 约 0.15s）
        ps = [FakeProvider(k, delay=0.15) for k in ("p1", "p2", "p3", "p4")]
        pool = self._pool(ps, concurrency=3)
        start = time.monotonic()
        batch = pool.search_all("k")
        elapsed = time.monotonic() - start
        self.assertTrue(all(a.ok for a in batch.attempts))
        self.assertGreaterEqual(elapsed, 0.24, "不应超过并发上限并行")
        self.assertLess(elapsed, 0.55, "应实际并行，不能串行")

    def test_concurrency_one_is_serial(self):
        ps = [FakeProvider(k, delay=0.06) for k in ("p1", "p2", "p3")]
        pool = self._pool(ps, concurrency=1)
        start = time.monotonic()
        pool.search_all("k")
        elapsed = time.monotonic() - start
        self.assertGreaterEqual(elapsed, 0.15, "并发 1 必须串行执行")

    def test_timeout_isolated_from_fast_provider(self):
        slow = FakeProvider("slow", delay=0.5)
        fast = FakeProvider("fast")
        pool = self._pool([slow, fast], concurrency=2, retries=0)
        pool.settings.timeout = 0.08
        start = time.monotonic()
        batch = pool.search_all("k")
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 0.45, "超时源不得阻塞整体返回")
        by = {a.provider: a for a in batch.attempts}
        self.assertTrue(by["fast"].ok)
        self.assertFalse(by["slow"].ok)
        self.assertEqual(by["slow"].error_type, "timeout")
        self.assertEqual([c.provider for c in batch.candidates], ["fast"])
        self.assertEqual(batch.health_updates["slow"]["ok"], False)
        self.assertEqual(batch.health_updates["slow"]["error_type"], "timeout")

    def test_retry_times_for_retryable_error(self):
        flaky = FakeProvider("flaky", fail=NetworkError("临时网络失败"), fail_times=2)
        pool = self._pool([flaky], retries=2)
        batch = pool.search_all("k")
        attempt = batch.attempts[0]
        self.assertTrue(attempt.ok)
        self.assertEqual(attempt.attempts, 3)
        self.assertEqual(flaky.calls, 3)
        self.assertTrue(attempt.ok)

    def test_retry_exhausted_records_error(self):
        bad = FakeProvider("bad", fail=NetworkError("一直失败"), fail_times=-1)
        pool = self._pool([bad], retries=2)
        batch = pool.search_all("k")
        attempt = batch.attempts[0]
        self.assertFalse(attempt.ok)
        self.assertEqual(attempt.attempts, 3)
        self.assertEqual(bad.calls, 3)
        self.assertIn("一直失败", attempt.error)

    def test_internal_retries_not_stacked(self):
        flaky = FakeProvider("inner", fail=NetworkError("失败"), fail_times=1, internal_retries=True)
        pool = self._pool([flaky], retries=2)
        batch = pool.search_all("k")
        self.assertFalse(batch.attempts[0].ok)
        self.assertEqual(batch.attempts[0].attempts, 1)
        self.assertEqual(flaky.calls, 1)

    def test_non_retryable_error_not_retried(self):
        bad = FakeProvider("bad", fail=ParseError("解析失败"), fail_times=-1)
        pool = self._pool([bad], retries=2)
        batch = pool.search_all("k")
        self.assertFalse(batch.attempts[0].ok)
        self.assertEqual(batch.attempts[0].attempts, 1)
        self.assertEqual(batch.attempts[0].error_type, "ParseError")
        self.assertEqual(bad.calls, 1)

    def test_auth_failure_isolated(self):
        noisy = FakeProvider("auth", fail=ProviderAuthError("未配置 API Key"), fail_times=-1)
        good = FakeProvider("ok")
        pool = self._pool([noisy, good], retries=2)
        batch = pool.search_all("k")
        by = {a.provider: a for a in batch.attempts}
        self.assertFalse(by["auth"].ok)
        self.assertEqual(by["auth"].error_type, "ProviderAuthError")
        self.assertEqual(by["auth"].attempts, 1, "鉴权失败不重试")
        self.assertTrue(by["ok"].ok)
        self.assertEqual(batch.failed_providers, ["auth"])
        self.assertEqual(batch.ok_providers, ["ok"])

    def test_health_persisted_and_failures_counted(self):
        good = FakeProvider("good")
        bad = FakeProvider("bad", fail=NetworkError("网络不通"), fail_times=-1)
        pool = self._pool([good, bad], retries=0)
        pool.search_all("k")
        health = self.store.provider_health()
        self.assertEqual(health["good"]["status"], "ok")
        self.assertEqual(health["good"]["consecutive_failures"], 0)
        self.assertEqual(health["bad"]["status"], "error")
        self.assertEqual(health["bad"]["consecutive_failures"], 1)
        self.assertIn("网络不通", health["bad"]["last_error"])
        pool.search_all("k")
        health = self.store.provider_health()
        self.assertEqual(health["bad"]["consecutive_failures"], 2)
        info = pool.health()
        self.assertEqual(info["bad"]["status"], "error")
        self.assertNotIn("unknown", (info["good"]["status"], info["bad"]["status"]))

    def test_health_message_redacts_secret(self):
        bad = FakeProvider("bad", fail=ProviderAuthError("401 api_key=SECRET-123456"),
                           fail_times=-1)
        pool = self._pool([bad], retries=0)
        pool.search_all("k")
        row = self.store.provider_health()["bad"]
        self.assertNotIn("SECRET-123456", row["last_error"])
        batch = pool.search_all("k")
        self.assertNotIn("SECRET-123456", batch.attempts[0].error)

    def test_store_failure_does_not_break_search(self):
        class NoHealth:
            def record_provider_health(self, *a, **k):
                raise RuntimeError("db down")

        pool = ProviderPool([FakeProvider("a")], MultiSourceSettings(), store=NoHealth())
        batch = pool.search_all("k")
        self.assertTrue(batch.attempts[0].ok)

    # ------------------------------------------------------------------ 详情合并
    def test_fetch_merged_merges_priority_and_fields(self):
        p1 = FakeProvider("douban")
        p1.meta_by_id["1"] = Metadata(
            provider="douban", id="1", title="流浪地球", year="2019", runtime=125,
            actors=["吴京", "屈楚萧"], studio="", poster_urls=["https://d/p.jpg"],
            external_ids=[{"provider": "douban", "id": "1", "url": "https://movie.douban.com/1"}],
        )
        p2 = FakeProvider("tmdb")
        p2.meta_by_id["99"] = Metadata(
            provider="tmdb", id="99", title="The Wandering Earth", year="2019", runtime=120,
            actors=["屈楚萧", "吴京", "李光洁"], studio="中影", original_title="The Wandering Earth",
            poster_urls=["https://t/p.jpg"],
            fanart_candidates=[],
            external_ids=[{"provider": "tmdb", "id": "99"}, {"provider": "imdb", "id": "tt7605074"}],
        )
        pool = self._pool([p1, p2], retries=0)
        merged = pool.fetch_merged([
            ProviderRef("douban", "1", priority=0),
            ProviderRef("tmdb", "99", priority=1),
        ])
        meta = merged.metadata
        self.assertEqual(meta.title, "流浪地球")
        self.assertEqual(meta.studio, "中影", "高优先级缺失字段向下补")
        self.assertEqual(meta.runtime, 125, "数值取高优先级")
        self.assertEqual(meta.actors, ["吴京", "屈楚萧", "李光洁"], "演员保序去重追加")
        self.assertEqual(meta.poster_urls, ["https://d/p.jpg", "https://t/p.jpg"])
        ext = {(e["provider"], e["id"]) for e in meta.external_ids}
        self.assertEqual(ext, {("douban", "1"), ("tmdb", "99"), ("imdb", "tt7605074")})
        self.assertEqual(merged.matched_providers, ["douban", "tmdb"])
        self.assertFalse(merged.requires_manual)
        self.assertEqual(meta.provider, "douban")
        self.assertEqual(meta.id, "1")

    def test_fetch_merged_ignores_failed_source(self):
        bad = FakeProvider("bad", fail=NetworkError("超时"), fail_times=-1)
        good = FakeProvider("good")
        pool = self._pool([bad, good], retries=0)
        merged = pool.fetch_merged([ProviderRef("bad", "x", 0), ProviderRef("good", "y", 1)])
        self.assertEqual(merged.metadata.title, "good 标题")
        self.assertEqual(merged.matched_providers, ["good"])
        by = {a.provider: a for a in merged.attempts}
        self.assertFalse(by["bad"].ok)
        self.assertTrue(by["good"].ok)

    def test_fetch_merged_all_failed_raises_real_error(self):
        bad = FakeProvider("bad", fail=ProviderAuthError("未配置 TMDB API Key"), fail_times=-1)
        pool = self._pool([bad], retries=0)
        with self.assertRaises(ProviderAuthError):
            pool.fetch_merged([ProviderRef("bad", "x", 0)])

    def test_fetch_merged_unknown_provider_raises(self):
        pool = self._pool([FakeProvider("a")], retries=0)
        with self.assertRaises(ProviderError):
            pool.fetch_merged([ProviderRef("ghost", "x", 0)])

    # ------------------------------------------------------------------ URL 路由 / 健康检查
    def test_resolve_url_routes_to_supporting_provider(self):
        plain = FakeProvider("plain")
        db = FakeProvider("db", url_prefix="https://movie.douban.com/subject/")
        pool = self._pool([plain, db], retries=0)
        provider, sid = pool.resolve_url("https://movie.douban.com/subject/1291546/")
        self.assertIs(provider, db)
        self.assertEqual(sid, "id-1291546")

    def test_resolve_url_unsupported_lists_tried(self):
        plain = FakeProvider("plain")
        other = FakeProvider("other", url_prefix="https://x.test/")
        pool = self._pool([plain, other], retries=0)
        with self.assertRaises(UnsupportedUrlError) as ctx:
            pool.resolve_url("https://unknown.test/movie/1")
        self.assertIn("other", str(ctx.exception))

    def test_run_health_checks_parallel_and_recorded(self):
        class H(FakeProvider):
            def health_check(self):
                if self.key == "bad":
                    return {"ok": False, "status": "auth_failed", "detail": "api_key=SECRET-999"}
                return {"ok": True, "status": "ok", "detail": "连接正常"}

        pool = self._pool([H("good"), H("bad")], retries=0)
        report = pool.run_health_checks()
        self.assertTrue(report["good"]["ok"])
        self.assertEqual(report["good"]["status"], "ok")
        self.assertFalse(report["bad"]["ok"])
        self.assertEqual(report["bad"]["status"], "auth_failed")
        self.assertNotIn("SECRET-999", report["bad"]["detail"])
        health = self.store.provider_health()
        self.assertEqual(health["good"]["status"], "ok")
        self.assertEqual(health["bad"]["status"], "error")
        self.assertNotIn("SECRET-999", health["bad"]["last_error"])

    def test_close_and_empty_pool(self):
        p = FakeProvider("a")
        pool = self._pool([p])
        pool.close()
        empty = ProviderPool([], MultiSourceSettings())
        self.assertEqual(empty.key, "")
        self.assertEqual(empty.search_all("x").candidates, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
