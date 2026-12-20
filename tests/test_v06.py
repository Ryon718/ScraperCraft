# -*- coding: utf-8 -*-
"""MadouEmbyScraper v0.6.0 新功能单元测试（离线）。

覆盖：跨盘分块复制/进度/取消/空间不足/快速校验、目标目录冲突四种处理（fail/suffix/overwrite/skip）
及覆盖失败回滚、演员别名映射、thumb 优先横图、插件参数 schema、probe 调试命令、配置兼容。
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for _p in (str(BASE), str(TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PIL import Image  # noqa: E402

from emby_scraper import cli, engine, organizer, pipeline  # noqa: E402
from emby_scraper.config import AppConfig, NetworkSettings  # noqa: E402
from emby_scraper.organizer import (  # noqa: E402
    MoveCancelled,
    actor_folder_name,
    inspect_conflict,
    organize_video,
    resolve_actor_alias,
)
from emby_scraper.providers import create_provider, provider_choices, register_provider, unregister_provider  # noqa: E402
from emby_scraper.providers.base import BaseProvider, normalize_options_schema  # noqa: E402
from emby_scraper.taskstore import (  # noqa: E402
    FAIL_CONFLICT,
    FAIL_MOVE,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    TaskStore,
)
from test_v04 import FakeProvider, make_meta, sr  # noqa: E402


class V06Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="v06_test_")
        self.root = Path(self._tmp.name)
        self.src = self.root / "src"
        self.out = self.root / "out"
        self.src.mkdir()
        self.out.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def mkvideo(self, name: str, content=b"video-bytes", folder=None) -> Path:
        folder = folder or self.src
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_bytes(content)
        return path

    def provider(self, title="影片标题", actors=None, search_title=None) -> FakeProvider:
        actors = list(actors or ["演员A", "演员B"])
        meta = make_meta(title=title, actors=actors, mid="1")
        return FakeProvider(
            search_map={search_title or title: [sr("1", search_title or title)]},
            meta_map={"1": meta},
        )


# =========================================================================== 1. 跨盘移动优化
class MoveOptimizationTests(V06Base):
    def test_cross_volume_copy_progress_and_content(self):
        content = os.urandom(9 * 1024 * 1024)  # 3 个分块：4MB + 4MB + 1MB
        src = self.mkvideo("大文件.mkv", content)
        dst_dir = self.root / "dst"
        dst_dir.mkdir()
        dst = dst_dir / "大文件.mkv"
        events = []
        with mock.patch.object(organizer, "_fast_rename", return_value=False):
            organizer._move_file(src, dst, on_progress=lambda done, total: events.append((done, total)))
        self.assertFalse(src.exists(), "跨盘移动成功后源文件应删除")
        self.assertTrue(dst.exists())
        self.assertEqual(dst.read_bytes(), content)
        self.assertEqual(dst.stat().st_size, len(content))
        self.assertTrue(events, "跨盘复制应回调进度")
        self.assertEqual(events[-1], (len(content), len(content)))
        self.assertTrue(all(t == len(content) for _d, t in events))
        self.assertEqual([p.name for p in dst_dir.iterdir()], ["大文件.mkv"], "不应残留 .part 临时文件")

    def test_cross_volume_cancel_keeps_source_and_cleans_part(self):
        content = os.urandom(9 * 1024 * 1024)
        src = self.mkvideo("取消影片.mkv", content)
        dst_dir = self.root / "dst"
        dst_dir.mkdir()
        dst = dst_dir / "取消影片.mkv"
        flag = {"cancel": False}

        def on_progress(_done, _total):
            flag["cancel"] = True

        with mock.patch.object(organizer, "_fast_rename", return_value=False):
            with self.assertRaises(MoveCancelled):
                organizer._move_file(src, dst, on_progress=on_progress, cancel=lambda: flag["cancel"])
        self.assertTrue(src.exists(), "取消后源文件必须保留")
        self.assertEqual(src.read_bytes(), content)
        self.assertFalse(dst.exists())
        leftovers = [p.name for p in dst_dir.iterdir()]
        self.assertEqual(leftovers, [], "取消后应清理 .part 临时文件")

    def test_cross_volume_insufficient_space(self):
        src = self.mkvideo("空间不足.mkv", b"x" * (2 * 1024 * 1024))
        dst_dir = self.root / "dst"
        dst_dir.mkdir()
        dst = dst_dir / "空间不足.mkv"
        fake_usage = SimpleNamespace(total=10**9, used=10**9, free=1024)  # 仅 1KB 可用
        with mock.patch.object(organizer, "_fast_rename", return_value=False), \
                mock.patch.object(organizer.shutil, "disk_usage", return_value=fake_usage):
            with self.assertRaises(OSError) as ctx:
                organizer._move_file(src, dst)
        self.assertIn("剩余空间不足", str(ctx.exception))
        self.assertTrue(src.exists())
        self.assertFalse(dst.exists())
        self.assertEqual([p.name for p in dst_dir.iterdir()], [])

    def test_organize_preflight_free_space_failure_keeps_source(self):
        video = self.mkvideo("影片标题.mkv", b"v" * (1024 * 1024))
        provider = self.provider()
        fake_usage = SimpleNamespace(total=10**9, used=10**9, free=1)
        with mock.patch.object(organizer, "_same_volume", return_value=False), \
                mock.patch.object(organizer.shutil, "disk_usage", return_value=fake_usage):
            outcome = organize_video(provider, make_meta(title="影片标题"), video, self.out)
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.reason, FAIL_MOVE)
        self.assertIn("空间不足", outcome.detail)
        self.assertTrue(video.exists())
        self.assertFalse((self.out / "演员A" / "影片标题").exists())

    def test_organize_cancel_during_move_rolls_back_and_keeps_source(self):
        video = self.mkvideo("影片标题.mkv", b"cancel-me" * 1000)
        provider = self.provider()
        with mock.patch.object(organizer, "_fast_rename", return_value=False):
            outcome = organize_video(provider, make_meta(title="影片标题"), video, self.out,
                                     cancel=lambda: True)
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.reason, FAIL_MOVE)
        self.assertIn("取消", outcome.detail)
        self.assertTrue(video.exists(), "取消移动后源文件必须在原位置")
        target = self.out / "演员A" / "影片标题"
        self.assertFalse(target.exists(), "取消后目标目录应清理干净")
        self.assertFalse((self.out / "演员A").exists(), "空演员目录应一起清理")

    def test_fast_same_volume_move_reports_progress_once(self):
        src = self.mkvideo("同盘.mkv", b"same-volume")
        dst = self.out / "同盘.mkv"
        events = []
        organizer._move_file(src, dst, on_progress=lambda d, t: events.append((d, t)))
        self.assertTrue(dst.exists())
        self.assertFalse(src.exists())
        self.assertEqual(events, [(len(b"same-volume"), len(b"same-volume"))])


    def test_pipeline_emits_move_progress_event(self):
        video = self.mkvideo("进度影片.mkv", b"progress-video")
        meta = make_meta(title="进度影片", actors=["演员A"], mid="3")
        provider = FakeProvider(search_map={"进度影片": [sr("3", "进度影片")]},
                                meta_map={"3": meta})
        store = TaskStore(self.root / "tasks.db")
        events = []
        try:
            res = pipeline.process_video(store, provider, video, self.out, on_event=events.append)
            self.assertTrue(res["ok"], res)
            move_events = [e for e in events if e.get("type") == "move_progress"]
            self.assertTrue(move_events, "移动阶段应发出 move_progress 事件")
            last = move_events[-1]
            self.assertEqual(last["percent"], 100)
            self.assertEqual(last["done"], last["total"])
            self.assertEqual(last["video_name"], "进度影片.mkv")
        finally:
            store.close()


# =========================================================================== 2. 目标目录冲突处理
class ConflictPolicyTests(V06Base):
    def _precreate(self, title="影片标题", actor="演员A") -> Path:
        target = self.out / actor / title
        target.mkdir(parents=True)
        (target / "old.txt").write_bytes(b"old-content")
        return target

    def test_default_fail_keeps_source_and_existing(self):
        video = self.mkvideo("影片标题.mkv")
        target = self._precreate()
        outcome = organize_video(self.provider(), make_meta(title="影片标题"), video, self.out)
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.reason, FAIL_CONFLICT)
        self.assertTrue(video.exists())
        self.assertEqual((target / "old.txt").read_bytes(), b"old-content")
        self.assertFalse((target / "movie.nfo").exists())

    def test_suffix_moves_to_numbered_folder(self):
        video = self.mkvideo("影片标题.mkv", b"new-video")
        old = self._precreate()
        outcome = organize_video(self.provider(), make_meta(title="影片标题"), video, self.out,
                                 conflict_policy="suffix")
        self.assertTrue(outcome.ok, outcome.detail)
        new_dir = self.out / "演员A" / "影片标题 (2)"
        self.assertEqual(outcome.target_dir, new_dir)
        self.assertEqual(outcome.movie_title, "影片标题 (2)")
        self.assertFalse(video.exists())
        self.assertEqual((new_dir / "影片标题.mkv").read_bytes(), b"new-video")
        for name in ("movie.nfo", "poster.jpg", "fanart.jpg", "thumb.jpg"):
            self.assertTrue((new_dir / name).exists(), name)
        # 旧目录原样保留
        self.assertEqual([p.name for p in old.iterdir()], ["old.txt"])
        self.assertEqual((old / "old.txt").read_bytes(), b"old-content")

    def test_conflict_resolver_receives_info_and_can_choose_suffix(self):
        video = self.mkvideo("影片标题.mkv", b"v")
        old = self._precreate()
        (old / "poster.jpg").write_bytes(b"12345")
        captured = {}

        def resolver(info):
            captured.update(info)
            return "suffix"

        outcome = organize_video(self.provider(), make_meta(title="影片标题"), video, self.out,
                                 conflict_resolver=resolver)
        self.assertTrue(outcome.ok, outcome.detail)
        self.assertEqual(captured["movie_title"], "影片标题")
        self.assertEqual(captured["actor"], "演员A")
        self.assertEqual(captured["video_name"], "影片标题.mkv")
        self.assertEqual(captured["video_size"], 1)
        names = {e["name"] for e in captured["existing_files"]}
        self.assertEqual(names, {"old.txt", "poster.jpg"})
        self.assertEqual(captured["existing_total_size"], len(b"old-content") + 5)
        self.assertEqual(captured["suggested_title"], "影片标题 (2)")
        self.assertTrue(captured["suggested_dir"].endswith("影片标题 (2)"))
        self.assertTrue((self.out / "演员A" / "影片标题 (2)" / "movie.nfo").exists())

    def test_overwrite_replaces_old_folder_and_removes_backup(self):
        video = self.mkvideo("影片标题.mkv", b"new-content")
        old = self._precreate()
        outcome = organize_video(self.provider(), make_meta(title="影片标题"), video, self.out,
                                 conflict_policy="overwrite")
        self.assertTrue(outcome.ok, outcome.detail)
        self.assertEqual(outcome.target_dir, old)
        self.assertFalse((old / "old.txt").exists(), "覆盖后旧文件应被替换")
        self.assertEqual((old / "影片标题.mkv").read_bytes(), b"new-content")
        self.assertTrue((old / "movie.nfo").exists())
        actor_dir = self.out / "演员A"
        self.assertEqual([p.name for p in actor_dir.iterdir()], ["影片标题"], "成功后旧目录备份应删除")

    def test_overwrite_failure_restores_old_folder_and_keeps_source(self):
        video = self.mkvideo("影片标题.mkv", b"new-content")
        old = self._precreate()
        with mock.patch.object(organizer, "_move_file", side_effect=OSError("模拟移动失败")):
            outcome = organize_video(self.provider(), make_meta(title="影片标题"), video, self.out,
                                     conflict_policy="overwrite")
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.reason, FAIL_MOVE)
        self.assertTrue(video.exists(), "覆盖失败后源文件必须保留")
        self.assertTrue((old / "old.txt").exists(), "覆盖失败后旧目录必须恢复")
        self.assertEqual((old / "old.txt").read_bytes(), b"old-content")
        self.assertFalse((old / "movie.nfo").exists())
        leftovers = [p.name for p in (self.out / "演员A").iterdir()]
        self.assertEqual(leftovers, ["影片标题"], "备份目录应已恢复为原目录，不残留 .bak")

    def test_pipeline_conflict_skip_marks_task_skipped(self):
        video = self.mkvideo("影片标题.mkv", b"v")
        old = self._precreate()
        provider = self.provider()
        store = TaskStore(self.root / "tasks.db")
        try:
            res = pipeline.process_video(store, provider, video, self.out,
                                         conflict_resolver=lambda _info: "skip")
            self.assertFalse(res["ok"])
            self.assertTrue(res.get("skipped"))
            task = store.get_by_path(str(video))
            self.assertEqual(task["status"], STATUS_SKIPPED)
            self.assertEqual(task["failure_reason"], "")
            self.assertTrue(video.exists())
            self.assertEqual([p.name for p in old.iterdir()], ["old.txt"])
            self.assertEqual(store.failure_tasks(), [], "skipped 不应出现在失败任务列表")
        finally:
            store.close()

    def test_pipeline_conflict_resolver_suffix_updates_task(self):
        video = self.mkvideo("影片标题.mkv", b"v-suffix")
        old = self._precreate()
        provider = self.provider()
        store = TaskStore(self.root / "tasks.db")
        try:
            res = pipeline.process_video(store, provider, video, self.out,
                                         conflict_resolver=lambda _info: "suffix")
            self.assertTrue(res["ok"], res)
            task = store.get(res["task"]["id"])
            self.assertEqual(task["status"], STATUS_SUCCESS)
            self.assertEqual(task["movie_title"], "影片标题 (2)")
            self.assertIn("影片标题 (2)", task["output_path"])
            self.assertTrue((old / "old.txt").exists())
        finally:
            store.close()

    def test_pipeline_conflict_resolver_exception_defaults_to_fail_safely(self):
        video = self.mkvideo("影片标题.mkv", b"v")
        old = self._precreate()
        provider = self.provider()
        store = TaskStore(self.root / "tasks.db")
        try:
            res = pipeline.process_video(store, provider, video, self.out,
                                         conflict_resolver=lambda _info: (_ for _ in ()).throw(RuntimeError("ui error")))
            self.assertFalse(res["ok"])
            task = store.get_by_path(str(video))
            self.assertEqual(task["status"], "failed")
            self.assertTrue(video.exists())
            self.assertTrue((old / "old.txt").exists())
        finally:
            store.close()

    def test_inspect_conflict_handles_empty_and_multiple_suffixes(self):
        actor_dir = self.out / "演员A"
        target = actor_dir / "同名影片"
        target.mkdir(parents=True)
        (actor_dir / "同名影片 (2)").mkdir()
        info = inspect_conflict(target, "演员A", "同名影片", "a.mkv", 10, actor_dir)
        self.assertEqual(info["suggested_title"], "同名影片 (3)")
        self.assertEqual(info["existing_files"], [])


# =========================================================================== 4. 演员别名映射
class ActorAliasTests(V06Base):
    def test_config_roundtrip_and_legacy_compat(self):
        cfg = AppConfig(provider="douban")
        cfg.actor_aliases = {"演员甲": "标准甲", "  ": "无效", "raw": "  "}
        path = self.root / "config.json"
        cfg.save(path)
        loaded = AppConfig.load(path)
        self.assertEqual(loaded.actor_aliases, {"演员甲": "标准甲"}, "空白键/值在读取时应被清理")

        legacy = self.root / "legacy.json"
        legacy.write_text('{"provider": "douban", "network": {}, "library": {}}', encoding="utf-8")
        loaded2 = AppConfig.load(legacy)
        self.assertEqual(loaded2.actor_aliases, {})

    def test_alias_resolution_exact_case_insensitive_and_sanitize(self):
        aliases = {"演员甲": "标准甲", "Wu Jing": "吴京"}
        self.assertEqual(resolve_actor_alias("演员甲", aliases), "标准甲")
        self.assertEqual(resolve_actor_alias("wu jing", aliases), "吴京")
        self.assertEqual(resolve_actor_alias("其他人", aliases), "其他人")
        self.assertEqual(resolve_actor_alias("吴京", None), "吴京")

        meta = make_meta(title="影片", actors=["wu jing", "演员乙"])
        self.assertEqual(actor_folder_name(meta, aliases), "吴京")
        meta2 = make_meta(title="影片", actors=["演员甲"])
        self.assertEqual(actor_folder_name(meta2, {"演员甲": "A/B:C"}), "A B C")
        meta3 = make_meta(title="影片", actors=[])
        self.assertEqual(actor_folder_name(meta3, aliases), "未知演员")

    def test_pipeline_uses_alias_for_actor_directory(self):
        video = self.mkvideo("别名影片.mkv", b"alias-video")
        meta = make_meta(title="别名影片", actors=["演员甲", "演员乙"], mid="2")
        provider = FakeProvider(
            search_map={"别名影片": [sr("2", "别名影片")]},
            meta_map={"2": meta},
        )
        store = TaskStore(self.root / "tasks.db")
        try:
            res = pipeline.process_video(
                store, provider, video, self.out,
                actor_aliases={"演员甲": "标准演员目录"},
            )
            self.assertTrue(res["ok"], res)
            target = self.out / "标准演员目录" / "别名影片"
            self.assertTrue((target / "别名影片.mkv").exists())
            self.assertFalse((self.out / "演员甲").exists(), "不应生成未映射的原始演员目录")
            task = store.get_by_path(str(video))
            self.assertEqual(task["actor"], "标准演员目录")
        finally:
            store.close()


# =========================================================================== 8. thumb 优先横版剧照
class ThumbFromLandscapeTests(V06Base):
    def test_library_thumb_prefers_landscape_fanart(self):
        provider = self.provider()
        meta = make_meta(title="横图影片", actors=["演员A"])
        folder = self.root / "assets_ok"
        result = engine.write_library_assets(provider, meta, folder)
        self.assertTrue(result.thumb_ok)
        with Image.open(folder / "thumb.jpg") as im:
            self.assertEqual(im.size, (400, 225), "有横版剧照时 thumb 应为 16:9（400x225）")

    def test_library_thumb_falls_back_to_poster_without_fanart(self):
        provider = self.provider()
        meta = make_meta(title="竖图影片", actors=["演员A"], fanart=False)
        folder = self.root / "assets_fallback"
        result = engine.write_library_assets(provider, meta, folder)
        self.assertTrue(result.thumb_ok)
        self.assertIn("fanart.jpg", result.missing)
        with Image.open(folder / "thumb.jpg") as im:
            self.assertEqual(im.size, (400, 225), "v0.9.0：thumb 统一 400x225（cover 中心裁剪）")


# =========================================================================== 5. 插件参数 schema
class PluginOptionsSchemaTests(V06Base):
    def test_normalize_options_schema(self):
        schema = normalize_options_schema([
            {"name": "api_key", "label": "Key", "type": "password", "default": "x"},
            {"name": "flag", "type": "bool"},
            {"name": "mode", "type": "choice", "choices": ["a", "b"]},
            {"name": "bad", "type": "unknown"},
            {"name": "", "type": "text"},
            "not-a-dict",
        ])
        self.assertEqual([s["name"] for s in schema], ["api_key", "flag", "mode", "bad"])
        self.assertEqual(schema[0]["default"], "x")
        self.assertIs(schema[1]["default"], True)
        self.assertEqual(schema[2]["default"], "a")
        self.assertEqual(schema[3]["type"], "text")
        self.assertEqual(normalize_options_schema(None), [])

    def test_options_passed_to_provider_and_config(self):
        class OptProvider(BaseProvider):
            key = "optdemo"
            display_name = "参数演示"
            options_schema = [
                {"name": "api_key", "label": "API Key", "type": "password", "default": ""},
                {"name": "use_cache", "label": "缓存", "type": "bool", "default": True},
            ]

            def search(self, keyword, limit=20):
                return []

            def fetch_metadata(self, subject_id):
                raise NotImplementedError

            def download_image(self, url):
                raise NotImplementedError

        register_provider(OptProvider)
        try:
            cfg = AppConfig(provider="optdemo")
            cfg.provider_options["optdemo"] = {"api_key": "secret", "use_cache": False, "timeout": 30}
            path = self.root / "config.json"
            cfg.save(path)
            loaded = AppConfig.load(path)
            provider = create_provider(
                "optdemo", NetworkSettings(),
                loaded.provider_options.get("optdemo", {}),
            )
            self.assertEqual(provider.options["api_key"], "secret")
            self.assertIs(provider.options["use_cache"], False)
            self.assertIn(("optdemo", "参数演示"), provider_choices())
            self.assertEqual(len(normalize_options_schema(OptProvider.options_schema)), 2)
        finally:
            unregister_provider("optdemo")


# =========================================================================== 6. probe 调试命令
class ProbeCliTests(V06Base):
    def _run(self, provider, **kwargs):
        args = SimpleNamespace(keyword=kwargs.get("keyword", ""), limit=kwargs.get("limit", 20),
                               pick=kwargs.get("pick", None))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.cmd_probe(provider, args)
        return rc, buf.getvalue()

    def _provider(self):
        metas = {
            "1": make_meta(title="流浪地球2", actors=["吴京", "刘德华"], mid="1"),
            "9": make_meta(title="流浪地球", actors=["屈楚萧"], mid="9"),
        }
        return FakeProvider(
            search_map={"流浪地球2": [sr("1", "流浪地球2"), sr("9", "流浪地球")]},
            meta_map=metas,
        )

    def test_probe_lists_results_and_prints_metadata_fields(self):
        rc, text = self._run(self._provider(), keyword="流浪地球2")
        self.assertEqual(rc, 0)
        self.assertIn("搜索到 2 条结果", text)
        self.assertIn("id=1", text)
        self.assertIn("第 1 条元数据（1）", text)
        self.assertIn("流浪地球2", text)
        self.assertIn("吴京、刘德华", text)   # actors
        self.assertIn("poster_urls", text)
        self.assertIn("fanart_candidates", text)
        self.assertIn("detail_url", text)
        self.assertIn("已规范化", text)

    def test_probe_pick_selects_result(self):
        rc, text = self._run(self._provider(), keyword="流浪地球2", pick=2)
        self.assertEqual(rc, 0)
        self.assertIn("第 2 条元数据（9）", text)
        self.assertIn("屈楚萧", text)

    def test_probe_url_resolution_and_unsupported(self):
        rc, text = self._run(self._provider(), keyword="fake://1")
        self.assertEqual(rc, 0)
        self.assertIn("URL 解析成功：条目 ID = 1", text)
        self.assertIn("流浪地球2", text)

        from test_v04 import DummyNoUrlProvider
        rc2, text2 = self._run(DummyNoUrlProvider(), keyword="https://example.test/1")
        self.assertEqual(rc2, 1)
        self.assertIn("不支持", text2)

    def test_probe_empty_keyword_and_no_result(self):
        rc, text = self._run(self._provider(), keyword="")
        self.assertEqual(rc, 1)
        self.assertIn("请提供关键词", text)
        rc2, text2 = self._run(self._provider(), keyword="不存在影片")
        self.assertEqual(rc2, 1)
        self.assertIn("搜索到 0 条结果", text2)

    def test_parser_supports_probe_and_conflict_choices(self):
        from main import build_parser
        args = build_parser().parse_args(["--cli", "probe", "关键词", "--provider", "douban"])
        self.assertEqual(args.cli, "probe")
        self.assertEqual(args.keyword, "关键词")
        self.assertEqual(args.provider, "douban")
        args2 = build_parser().parse_args(["--cli", "organize", "--conflict", "suffix"])
        self.assertEqual(args2.conflict, "suffix")
        self.assertEqual(build_parser().parse_args(["--cli", "organize"]).conflict, "fail")


if __name__ == "__main__":
    unittest.main(verbosity=2)
