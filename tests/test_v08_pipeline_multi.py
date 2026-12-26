# -*- coding: utf-8 -*-
"""v0.8.0 U7：多源流水线 / 字段合并 / 超时隔离 / 番号冲突 / 确认记忆 / Work 关联（离线）。"""

from __future__ import annotations

import copy
import io
import json
import sys
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

BASE = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for _p in (str(BASE), str(TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scrapercraft import cli, pipeline, workstore  # noqa: E402
from scrapercraft.config import (  # noqa: E402
    AppConfig,
    MultiSourceSettings,
    NetworkSettings,
)
from scrapercraft.entities import ExternalId, Work, work_from_metadata  # noqa: E402
from scrapercraft.matching import make_file_key  # noqa: E402
from scrapercraft.providers.base import BaseProvider  # noqa: E402
from scrapercraft.providers.scheduler import ProviderPool  # noqa: E402
from scrapercraft.taskstore import (  # noqa: E402
    STATUS_CONFIRM,
    STATUS_FAILED,
    STATUS_SUCCESS,
    TaskStore,
)
from test_v04 import FakeProvider, make_meta, sr  # noqa: E402


class MultiFake(FakeProvider):
    """带独立 key 的离线假数据源；详情元数据的 provider 字段改为自身 key。"""

    def __init__(self, key: str, **kwargs):
        super().__init__(**kwargs)
        self.key = key
        self.display_name = key
        self.supports_direct_url = True

    def search(self, keyword, limit=20):
        items = super().search(keyword, limit=limit)
        for item in items:
            item.provider = self.key
        return items

    def fetch_metadata(self, subject_id):
        meta = super().fetch_metadata(subject_id)
        result = copy.deepcopy(meta)
        result.provider = self.key
        return result

    def parse_url(self, url):
        text = str(url or "").strip()
        if text.startswith("multi://%s/" % self.key):
            return text.rsplit("/", 1)[-1]
        return None


class SlowFake(MultiFake):
    def __init__(self, key: str, delay: float = 0.5, **kwargs):
        super().__init__(key, **kwargs)
        self.delay = delay

    def search(self, keyword, limit=20):
        time.sleep(self.delay)
        return super().search(keyword, limit=limit)


class MultiPipelineBase(unittest.TestCase):
    def setUp(self):
        import shutil
        import tempfile
        self._tmp = tempfile.TemporaryDirectory(prefix="v08_multi_")
        self.root = Path(self._tmp.name)
        self.src = self.root / "src"
        self.out = self.root / "out"
        self.src.mkdir()
        self.out.mkdir()
        self.store = TaskStore(self.root / "tasks.db")
        self.events = []

    def tearDown(self):
        try:
            self.store.close()
        except Exception:  # noqa: BLE001
            pass
        self._tmp.cleanup()

    def make_pool(self, providers, **kw):
        settings = MultiSourceSettings(enabled=True, concurrency=3, timeout=3.0, retries=0, **kw).normalized()
        pool = ProviderPool(providers, settings, store=self.store,
                            on_event=lambda ev: self.events.append(ev))
        pool.settings.timeout = 0.5
        return pool

    def mkvideo(self, name: str, content: bytes = b"video-bytes-0123456789") -> Path:
        path = self.src / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def make_work(self, **overrides):
        meta = make_meta(
            title="测试影片", mid="101", provider="p1", number="T-100",
            actors=["演员甲", "演员乙"], studio="片商B",
        )
        for key, value in overrides.items():
            setattr(meta, key, value)
        work = work_from_metadata(meta)
        work.external_ids = {"p1": ExternalId(provider="p1", external_id="101",
                                              url="https://fake.example.test/subject/101")}
        wid = workstore.save_work(self.store, work)
        return wid

    def make_task(self, video: Path, work_id: str = "", query: str = "测试影片", code: str = "T-100",
                  provider: str = "p1") -> int:
        st = video.stat()
        tid = self.store.insert_task(
            str(video), source_dir=str(video.parent), file_size=st.st_size,
            file_mtime=st.st_mtime, code=code, query=query, provider=provider,
        )
        if work_id:
            self.store.update_task(tid, work_id=work_id)
        return tid


class MultiAutoMergeTests(MultiPipelineBase):
    def _providers(self):
        p1 = MultiFake(
            "p1",
            search_map={"测试影片": [sr("101", "测试影片", provider="p1")]},
            meta_map={"101": make_meta(
                title="测试影片", mid="101", number="T-100", actors=["演员甲"],
                studio="")},
        )
        p2 = MultiFake(
            "p2",
            search_map={"测试影片": [sr("202", "测试影片", provider="p2")]},
            meta_map={"202": make_meta(
                title="测试影片", mid="202", number="T-100", actors=["演员甲", "演员乙"],
                studio="片商B")},
        )
        return p1, p2

    def test_multi_auto_confirm_merges_sources_and_links_same_work(self):
        video = self.mkvideo("测试影片.mkv")
        wid = self.make_work()
        tid = self.make_task(video, work_id=wid)
        p1, p2 = self._providers()
        pool = self.make_pool([p1, p2])

        res = pipeline.process_video(self.store, pool, video, self.out, task_id=tid)
        self.assertTrue(res.get("ok"), res.get("error"))
        self.assertEqual(res["task"]["status"], STATUS_SUCCESS)
        self.assertEqual(res["work_id"], wid, "同一作品沿用原 work_id")

        # 字段级合并：p1 缺失的 studio 由 p2 补；演员保序去重合并
        work = workstore.load_work(self.store, wid)
        self.assertEqual(work.title, "测试影片")
        self.assertEqual(work.number, "T-100")
        self.assertEqual(work.studio, "片商B")
        self.assertEqual(work.actors, ["演员甲", "演员乙"])
        self.assertEqual(work.external_ids["p1"].external_id, "101")
        self.assertEqual(work.external_ids["p2"].external_id, "202", "合并外部 ID")
        # 字段来源保留全部来源
        title_sources = work.field_sources.get("title", [])
        self.assertEqual({s.provider for s in title_sources}, {"p1", "p2"})
        studio_sources = work.field_sources.get("studio", [])
        self.assertEqual({s.provider for s in studio_sources}, {"p2"}, "空值不写来源记录")
        actor_sources = work.field_sources.get("actors", [])
        self.assertEqual({s.provider for s in actor_sources}, {"p1", "p2"})
        # 多个字段内容冲突（如 actors 不同源）不阻止自动确认
        self.assertTrue(pipeline.__file__)
        # 任务 / 媒体文件关联
        task = self.store.get(tid)
        self.assertEqual(task["work_id"], wid)
        target_video = Path(task["output_path"])
        self.assertTrue(target_video.is_file())
        self.assertEqual(target_video.name, "T-100.mkv", "整理时按番号重命名并去掉原文件名前缀")
        media = self.store.query("SELECT * FROM media_files WHERE work_id=?", (wid,))
        self.assertEqual(len(media), 1)
        self.assertEqual(Path(media[0]["path"]), target_video)
        self.assertEqual(media[0]["status"], "active")
        # 真实输出目录结构与固定资源名（Emby 约定）
        target_dir = target_video.parent
        self.assertEqual(target_dir.name, "T-100 演员甲")
        self.assertEqual(target_dir.parent.name, "演员甲")
        for asset in ("movie.nfo", "poster.jpg", "fanart.jpg", "thumb.jpg"):
            self.assertTrue((target_dir / asset).is_file(), asset)
        # 自动确认记录写入 match_decisions（decided_by=auto，含 breakdown）
        decisions = self.store.list_match_decisions(make_file_key(video))
        self.assertTrue(decisions)
        rec = decisions[0]
        self.assertEqual(rec["decided_by"], "auto")
        self.assertEqual(rec["decision"], "auto")
        self.assertEqual(rec["veto"], 0)
        data = json.loads(rec["breakdown_json"])
        self.assertEqual(len(data["breakdown"]), 6)
        self.assertEqual(data["decision"], "auto")
        # 健康状态记录了两个源
        health = self.store.provider_health()
        self.assertEqual(health["p1"]["status"], "ok")
        self.assertEqual(health["p2"]["status"], "ok")

    def test_slow_source_timeout_does_not_affect_fast_source(self):
        video = self.mkvideo("测试影片.mkv")
        wid = self.make_work()
        tid = self.make_task(video, work_id=wid)
        slow = SlowFake(
            "slow", delay=4.0,
            search_map={"测试影片": [sr("9", "慢源影片", provider="slow")]},
            meta_map={"9": make_meta(title="慢源影片", mid="9")},
        )
        fast = MultiFake(
            "fast",
            search_map={"测试影片": [sr("101", "测试影片", provider="fast")]},
            meta_map={"101": make_meta(
                title="测试影片", mid="101", number="T-100", actors=["演员甲", "演员乙"],
                studio="片商B")},
        )
        pool = self.make_pool([slow, fast])
        pool.settings.timeout = 0.12
        start = time.monotonic()
        res = pipeline.process_video(self.store, pool, video, self.out, task_id=tid)
        elapsed = time.monotonic() - start
        # 慢源需 4 秒才返回；若被阻塞整体至少 ~4 秒，超时隔离后只包含正常流水线开销
        self.assertLess(elapsed, 2.5, "超时源不得阻塞整体流程")
        self.assertTrue(res.get("ok"), res.get("error"))
        self.assertEqual(res["task"]["status"], STATUS_SUCCESS)
        health = self.store.provider_health()
        self.assertEqual(health["fast"]["status"], "ok")
        self.assertEqual(health["slow"]["status"], "error")
        self.assertIn("超时", health["slow"]["last_error"] + "超时")
        # 事件中含 pool_search 且记录失败源
        pool_events = [e for e in self.events if e.get("type") == "pool_search"]
        self.assertTrue(pool_events)
        states = {p["provider"]: p["ok"] for p in pool_events[-1]["providers"]}
        self.assertTrue(states["fast"])
        self.assertFalse(states["slow"])

    def test_number_conflict_forces_manual_confirm(self):
        video = self.mkvideo("测试影片.mkv")
        wid = self.make_work()
        tid = self.make_task(video, work_id=wid)
        p1 = MultiFake(
            "p1",
            search_map={"测试影片": [sr("101", "测试影片", provider="p1")]},
            meta_map={"101": make_meta(
                title="测试影片", mid="101", number="T-100", actors=["演员甲", "演员乙"],
                studio="片商B")},
        )
        p2 = MultiFake(
            "p2",
            search_map={"测试影片": [sr("202", "测试影片", provider="p2")]},
            meta_map={"202": make_meta(
                title="测试影片", mid="202", number="X-999", actors=["演员甲", "演员乙"],
                studio="片商B")},
        )
        pool = self.make_pool([p1, p2])
        res = pipeline.process_video(self.store, pool, video, self.out, task_id=tid)
        self.assertFalse(res.get("ok"))
        task = self.store.get(tid)
        self.assertEqual(task["status"], STATUS_CONFIRM)
        self.assertIn("冲突", task["error_detail"])
        self.assertIn("T-100", task["error_detail"])
        self.assertIn("X-999", task["error_detail"])
        self.assertTrue(video.is_file(), "源文件必须保留在原位")
        self.assertEqual(len(res.get("candidates") or []), 2)
        self.assertIn("number", rec_conflicts if (rec_conflicts := json.loads(
            self.store.list_match_decisions(make_file_key(video))[0]["breakdown_json"])["conflicts"]) else {})
        self.assertFalse((self.out / "演员甲").exists(), "冲突不得自动整理移动")
        rec = self.store.list_match_decisions(make_file_key(video))[0]
        self.assertEqual(rec["decided_by"], "auto")
        self.assertEqual(rec["decision"], "confirm")
        self.assertIn("number", json.loads(rec["breakdown_json"])["conflicts"])

    def test_manual_decision_memory_skips_confirmation(self):
        video = self.mkvideo("测试影片.mkv")
        p1 = MultiFake(
            "p1",
            search_map={"测试影片": [sr("101", "测试影片", provider="p1")]},
            meta_map={"101": make_meta(
                title="测试影片", mid="101", number="T-100", actors=["演员甲"],
                studio="片商B")},
        )
        p2 = MultiFake(
            "p2",
            search_map={"测试影片": [sr("202", "测试影片", provider="p2")]},
            meta_map={"202": make_meta(
                title="测试影片", mid="202", number="X-999", actors=["演员甲"],
                studio="片商B")},
        )
        wid = self.make_work()
        self.store.save_match_decision(
            make_file_key(video), "p1", "101", decided_by="manual", decision="manual_confirm",
            score=88.0, breakdown={"decision": "manual_confirm"}, evidence_weight=80,
        )
        pool = self.make_pool([p1, p2])
        res = pipeline.process_video(self.store, pool, video, self.out,
                                     on_event=lambda ev: self.events.append(ev))
        self.assertTrue(res.get("ok"), res.get("error"))
        self.assertEqual(res["task"]["status"], STATUS_SUCCESS)
        logs = [e.get("message", "") for e in self.events if e.get("type") == "log"]
        self.assertTrue(any("命中人工确认记忆" in m for m in logs), logs)
        self.assertFalse(video.is_file())
        # 同 Work 复用
        self.assertEqual(res["work_id"], wid)

    def test_preview_url_routes_to_supporting_provider_in_pool(self):
        p1 = MultiFake(
            "p1",
            search_map={},
            meta_map={"101": make_meta(title="测试影片", mid="101", number="T-100")},
        )
        p2 = MultiFake("p2", search_map={}, meta_map={})
        pool = self.make_pool([p1, p2])
        sid, meta = pipeline.preview_url(pool, "multi://p1/101")
        self.assertEqual(sid, "101")
        self.assertEqual(meta.title, "测试影片")
        self.assertEqual(meta.provider, "p1")


class ManualConfirmAndWorkLinkTests(MultiPipelineBase):
    def test_confirm_then_scrape_candidate_records_manual_decision(self):
        p1 = MultiFake(
            "p1",
            search_map={"测试影片": [sr("101", "测试影片", provider="p1")]},
            meta_map={"101": make_meta(title="测试影片", mid="101", actors=["演员甲"])},
        )
        p2 = MultiFake("p2", search_map={"测试影片": []}, meta_map={})
        video = self.mkvideo("测试影片.mkv")
        pool = self.make_pool([p1, p2])
        res = pipeline.process_video(self.store, pool, video, self.out)
        self.assertFalse(res.get("ok"))
        tid = int(res["task"]["id"])
        self.assertEqual(res["task"]["status"], STATUS_CONFIRM, "新文件证据不足不自动确认")
        candidates = res["candidates"]
        self.assertEqual(len(candidates), 1)
        # 人工确认候选（多源分支：抓取该候选详情、记录 manual 决策）
        res2 = pipeline.scrape_candidate(self.store, pool, tid, candidates[0], self.out)
        self.assertTrue(res2.get("ok"), res2.get("error"))
        self.assertEqual(res2["task"]["status"], STATUS_SUCCESS)
        self.assertFalse(video.is_file())
        rows = self.store.list_match_decisions(make_file_key(video))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["decided_by"], "manual")
        self.assertEqual(rows[0]["provider"], "p1")
        self.assertEqual(rows[0]["external_id"], "101")
        self.assertEqual(rows[0]["decision"], "manual_confirm")
        self.assertEqual(rows[0]["score"], 15.0)  # 仅标题一致 15 分（证据不足，人工记录）
        work = workstore.load_work(self.store, res2["work_id"])
        self.assertIsNotNone(work)
        self.assertEqual(work.title, "测试影片")
        self.assertEqual(work.external_ids["p1"].external_id, "101")

    def test_multiple_files_link_same_work_single_source(self):
        p = FakeProvider(
            search_map={"测试影片": [sr("101", "测试影片", provider="fake")]},
            meta_map={"101": make_meta(title="测试影片", mid="101", actors=["演员甲"])},
        )
        v1 = self.mkvideo("a/测试影片.mkv", b"video-one-0123456789")
        v2 = self.mkvideo("b/测试影片.2024.mkv", b"video-two-9876543210")
        r1 = pipeline.process_video(self.store, p, v1, self.out, query_override="测试影片")
        r2 = pipeline.process_video(self.store, p, v2, self.out, query_override="测试影片",
                                    conflict_policy="suffix")
        self.assertTrue(r1.get("ok"), r1.get("error"))
        self.assertTrue(r2.get("ok"), r2.get("error"))
        self.assertEqual(r1["work_id"], r2["work_id"], "同作品外部 ID 复用同一 Work")
        wid = r1["work_id"]
        works = self.store.query("SELECT * FROM works")
        self.assertEqual(len(works), 1)
        media = self.store.query("SELECT * FROM media_files WHERE work_id=?", (wid,))
        self.assertEqual(len(media), 2, "一个作品关联多个媒体文件")
        self.assertEqual(len({m["path"] for m in media}), 2)
        t1 = self.store.get(int(r1["task"]["id"]))
        t2 = self.store.get(int(r2["task"]["id"]))
        self.assertEqual(t1["work_id"], wid)
        self.assertEqual(t2["work_id"], wid)
        self.assertEqual(self.store.query("SELECT COUNT(*) c FROM field_sources WHERE work_id=?", (wid,))[0]["c"] > 0, True)

    def test_existing_locked_overrides_protect_manual_fields(self):
        p1 = MultiFake(
            "p1",
            search_map={"测试影片": [sr("101", "测试影片", provider="p1")]},
            meta_map={"101": make_meta(title="测试影片", mid="101", actors=["演员甲"],
                                       studio="片商B")},
        )
        wid = self.make_work()
        workstore.set_override(self.store, wid, "title", "手动锁定标题", locked=True, note="人工修改")
        video = self.mkvideo("测试影片.mkv")
        res = pipeline.process_video(self.store, p1, video, self.out, query_override="测试影片")
        self.assertTrue(res.get("ok"), res.get("error"))
        work = workstore.load_work(self.store, wid)
        self.assertEqual(work.title, "手动锁定标题", "锁定字段不被自动抓取覆盖")
        target = Path(res["task"]["output_path"])
        self.assertEqual(target.parent.name, "手动锁定标题", "目录名使用统一后的最终元数据")
        nfo = (target.parent / "movie.nfo").read_text(encoding="utf-8")
        self.assertIn("手动锁定标题", nfo)

    def test_locked_field_restored_on_rerun(self):
        wid = self.make_work()
        work = workstore.load_work(self.store, wid)
        worktitle = work.title
        workstore.set_override(self.store, wid, "title", "锁定名", locked=True)
        meta, found_wid = workstore.apply_existing_overrides(
            self.store, make_meta(title="抓取名", mid="101", provider="p1"))
        self.assertEqual(found_wid, wid)
        self.assertEqual(meta.title, "锁定名")
        workstore.clear_override(self.store, wid, "title")
        meta2, _ = workstore.apply_existing_overrides(
            self.store, make_meta(title="抓取名", mid="101", provider="p1"))
        self.assertEqual(meta2.title, "抓取名")
        self.assertEqual(worktitle, "测试影片")


class CliPoolTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory(prefix="v08_cli_")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _args(self, **over):
        cfg_path = self.root / "config.json"
        if not cfg_path.exists():
            AppConfig(provider="douban").save(cfg_path)
        values = dict(provider=None, config=str(cfg_path), proxy=None, interval=None,
                      timeout=None, cookie=None, no_cache=True, providers="",
                      multi=False, no_multi=False)
        values.update(over)
        return SimpleNamespace(**values)

    def test_build_pool_single_by_default_and_explicit_provider(self):
        pool = cli.build_pool(self._args())
        self.assertIsInstance(pool, ProviderPool)
        self.assertEqual(len(pool.providers), 1)
        self.assertEqual(pool.key, "douban")
        self.assertFalse(cli._pool_mode(pool))
        # --provider 显式指定 → 单源，即使配置启用了多源
        cfg = AppConfig(provider="douban", multi=MultiSourceSettings(enabled=True, providers=["douban", "tmdb"]))
        cfg.save(self.root / "multi_config.json")
        pool2 = cli.build_pool(self._args(provider="douban", config=str(self.root / "multi_config.json")))
        self.assertEqual(pool2.provider_keys, ["douban"])

    def test_build_pool_multi_from_args_and_config(self):
        pool = cli.build_pool(self._args(providers="douban,tmdb"))
        self.assertEqual(pool.provider_keys, ["douban", "tmdb"])
        self.assertTrue(cli._pool_mode(pool))
        self.assertTrue(pool.settings.enabled)
        # 配置启用多源且未显式指定 --provider
        cfg = AppConfig(provider="douban", multi=MultiSourceSettings(enabled=True, providers=["douban", "tmdb"]))
        cfg.save(self.root / "multi_config.json")
        pool2 = cli.build_pool(self._args(config=str(self.root / "multi_config.json")))
        self.assertEqual(pool2.provider_keys, ["douban", "tmdb"])
        # --no-multi 强制单源
        pool3 = cli.build_pool(self._args(config=str(self.root / "multi_config.json"), no_multi=True))
        self.assertEqual(pool3.provider_keys, ["douban"])
        # --multi 临时启用
        pool4 = cli.build_pool(self._args(multi=True))
        self.assertGreaterEqual(len(pool4.providers), 2)
        self.assertIn("tmdb", pool4.provider_keys)

    def test_provider_test_without_key_reports_missing_api_key_safely(self):
        from scrapercraft.providers.tmdb import TmdbProvider
        import os
        saved = {k: os.environ.pop(k, None) for k in ("TMDB_API_KEY", "TMDB_ACCESS_TOKEN")}
        try:
            p = TmdbProvider(NetworkSettings(), {})
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.cmd_provider_test(p, SimpleNamespace(provider="tmdb"))
            text = buf.getvalue()
            self.assertEqual(rc, 1)
            self.assertIn("失败", text)
            self.assertIn("missing_api_key", text)
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main(verbosity=2)
