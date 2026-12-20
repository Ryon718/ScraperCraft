# -*- coding: utf-8 -*-
"""v0.9.5 操作审计 / 崩溃恢复状态机 / 批次撤销 / 整理预览测试（真实文件，离线）。"""

from __future__ import annotations

import io
import os
import shutil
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

from emby_scraper import operations, organizer  # noqa: E402
from emby_scraper.errors import ProviderError  # noqa: E402
from emby_scraper.models import ImageCandidate, Metadata  # noqa: E402
from emby_scraper.operations import (  # noqa: E402
    OperationJournal,
    prune_backups,
    recover_interrupted_operations,
    undo_batch,
)
from emby_scraper.organizer import organize_video, plan_organization  # noqa: E402
from emby_scraper.providers.base import BaseProvider  # noqa: E402
from emby_scraper.taskstore import TaskStore  # noqa: E402


def _jpeg(w, h, seed=1):
    im = Image.effect_noise((w, h), 50 + seed).convert("RGB")
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    return buf.getvalue()


class FakeImageProvider(BaseProvider):
    key = "fake"
    display_name = "测试源"

    def __init__(self):
        super().__init__()
        self.images = {
            "https://img.test/poster.jpg": _jpeg(600, 900, 1),
            "https://img.test/still.jpg": _jpeg(1600, 900, 2),
        }

    def search(self, keyword, limit=20):
        return []

    def fetch_metadata(self, subject_id):
        return self.make_meta("默认影片")

    def download_image(self, url):
        if url not in self.images:
            raise ProviderError("404")
        return self.images[url]

    def make_meta(self, title, actors=("演员甲",)):
        return Metadata(
            provider="fake", id="1", title=title, original_title=title, kind="movie",
            year="2024", premiered="2024-01-01", plot="简介", genres=["剧情"],
            countries=["中国"], languages=["中文"], runtime=100, rating=7.5,
            directors=["导演甲"], actors=list(actors),
            poster_urls=["https://img.test/poster.jpg"],
            fanart_candidates=[ImageCandidate(url="https://img.test/still.jpg", width=1600, height=900)],
            detail_url="https://fake.test/1",
        )


class OpBase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="mdc_v095_ops_"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.store = TaskStore(self.root / "tasks.db")
        self.addCleanup(self.store.close)
        self.journal = OperationJournal(self.store)
        self.provider = FakeImageProvider()
        self.lib = self.root / "lib"
        self._counter = 0

    def organize_one(self, title="影片", batch_id=None, out=None, video_bytes=None, status="success"):
        self._counter += 1
        n = self._counter
        src_dir = self.root / ("src%d" % n)
        src_dir.mkdir(parents=True, exist_ok=True)
        video = src_dir / ("VID-%03d.mp4" % n)
        data = video_bytes if video_bytes is not None else ("video-content-%d-" % n).encode() * 20
        video.write_bytes(data)
        st = video.stat()
        tid = self.store.insert_task(str(video), source_dir=str(src_dir), file_size=st.st_size,
                                     file_mtime=st.st_mtime)
        bid = batch_id or self.journal.new_batch("scrape", output_root=str(out or self.lib))
        meta = self.provider.make_meta(title if n == 1 else "%s%d" % (title, n))
        outcome = organize_video(
            self.provider, meta, str(video), str(out or self.lib),
            journal=self.journal, batch_id=bid, task_id=tid, work_id="w-test",
        )
        self.assertTrue(outcome.ok, outcome.detail)
        self.store.update_task(tid, status=status, output_path=str(outcome.target_video),
                               moved=1)
        return {
            "tid": tid, "batch_id": bid, "src": video, "dst": Path(outcome.target_video),
            "target_dir": Path(outcome.target_dir), "data": data,
        }

    def op_states(self, batch_id):
        return {op["op_id"]: op for op in self.journal.list_ops(batch_id)}

    def move_op(self, batch_id, task_id):
        ops = [op for op in self.journal.list_ops(batch_id)
               if op["action"] == "move_video" and op["task_id"] == task_id]
        return ops[0]


class JournalBasicsTests(OpBase):
    def test_batch_and_operation_write_order(self):
        bid = self.journal.new_batch("scrape", output_root="/tmp/lib", options={"total": 2})
        batch = self.journal.get_batch(bid)
        self.assertEqual((batch["kind"], batch["status"], batch["output_root"]), ("scrape", "running", "/tmp/lib"))
        self.assertEqual([b["batch_id"] for b in self.journal.list_batches()], [bid])

        op1 = self.journal.begin_op(bid, task_id=1, work_id="w1", action="move_video",
                                    src="/src/a.mp4", dst="/dst/a.mp4", size=10, fingerprint="fp")
        row = self.store.query_one("SELECT * FROM operation_logs WHERE op_id=?", (op1,))
        self.assertEqual((row["state"], row["seq"], row["task_id"], row["action"]), ("planned", 1, 1, "move_video"))
        op2 = self.journal.begin_op(bid, task_id=2, action="move_video", src="/src/b.mp4", dst="/dst/b.mp4")
        self.assertEqual(self.store.query_one("SELECT seq FROM operation_logs WHERE op_id=?", (op2,))["seq"], 2)
        self.journal.finish_op(op1, "done", "已移动", size=11, mtime=123.5, fingerprint="fp2")
        row = self.store.query_one("SELECT * FROM operation_logs WHERE op_id=?", (op1,))
        self.assertEqual((row["state"], row["detail"], row["size"], row["mtime"], row["fingerprint"]),
                         ("done", "已移动", 11, 123.5, "fp2"))
        self.assertEqual([o["op_id"] for o in self.journal.list_ops(bid, state="planned")], [op2])
        self.journal.finish_op(op2, "failed", "磁盘满")
        self.journal.finish_batch(bid, "finished", summary={"total": 2, "failed": 1})
        batch = self.journal.get_batch(bid)
        self.assertEqual(batch["status"], "finished")
        self.assertTrue(batch["finished_at"])
        self.assertEqual(batch["summary_json"], '{"total": 2, "failed": 1}')

        run_id = self.journal.record_recovery("2026-01-01 00:00:00", "ok", {"x": 1})
        runs = self.journal.list_recoveries()
        self.assertEqual(runs[0]["run_id"], run_id)
        self.assertEqual(runs[0]["result"], "ok")

    def test_prune_backups_only_touches_own_backup_dirs(self):
        backups = self.root / "custom_backups"
        backups.mkdir()
        for i in range(5):
            d = backups / ("backup_%d" % i)
            d.mkdir()
            (d / "tasks.db").write_bytes(b"db")
            os.utime(d, (1000 + i, 1000 + i))
        pm = backups / "pre_migration_v2_old"
        pm.mkdir()
        (pm / "tasks.db").write_bytes(b"db")
        os.utime(pm, (500, 500))
        other = backups / "用户自建目录"
        other.mkdir()
        os.utime(other, (100, 100))
        video_backup = backups / "backup_with_video"
        video_backup.mkdir()
        (video_backup / "x.mp4").write_bytes(b"video")
        os.utime(video_backup, (200, 200))
        removed = prune_backups(backups, keep=2)
        remaining = sorted(p.name for p in backups.iterdir() if p.is_dir())
        # 保留最近 2 个 backup_*（3,4）+ 非自身目录 + 含视频的备份目录（安全清理拒绝）
        self.assertIn("backup_3", remaining)
        self.assertIn("backup_4", remaining)
        self.assertIn("用户自建目录", remaining)
        self.assertIn("backup_with_video", remaining)
        self.assertNotIn("backup_0", remaining)
        self.assertNotIn("pre_migration_v2_old", remaining)
        self.assertEqual(removed, 4)
        self.assertTrue((video_backup / "x.mp4").is_file())


class OrganizeJournalTests(OpBase):
    def test_organize_records_operations_in_order(self):
        item = self.organize_one("顺序影片")
        ops = self.journal.list_ops(item["batch_id"])
        actions = [op["action"] for op in ops]
        self.assertEqual(actions.count("asset_write"), 4)
        self.assertIn("mkdir_target", actions)
        self.assertIn("move_video", actions)
        self.assertIn("verify_target", actions)
        self.assertEqual(actions[-1], "verify_target", "verify_target 应在移动完成之后")
        self.assertTrue(all(op["state"] == "done" for op in ops), [(o["action"], o["state"]) for o in ops])
        mv = self.move_op(item["batch_id"], item["tid"])
        self.assertEqual(mv["task_id"], item["tid"])
        self.assertEqual(mv["work_id"], "w-test")
        stat = item["dst"].stat()
        self.assertEqual(mv["size"], int(stat.st_size))
        self.assertAlmostEqual(mv["mtime"], stat.st_mtime, places=3)
        self.assertEqual(mv["fingerprint"], organizer._file_fingerprint(item["dst"]))
        self.assertEqual(mv["src"], str(item["src"]))
        self.assertEqual(mv["dst"], str(item["dst"]))
        # asset_write 记录目标目录内实际资源
        assets = {Path(o["dst"]).name for o in ops if o["action"] == "asset_write"}
        self.assertEqual(assets, {"movie.nfo", "poster.jpg", "fanart.jpg", "thumb.jpg"})


class RecoveryTests(OpBase):
    def _planned_move(self, bid, tid, src, dst, data=None):
        if data is not None:
            src.parent.mkdir(parents=True, exist_ok=True)
            src.write_bytes(data)
        return self.journal.begin_op(
            bid, task_id=tid, action="move_video", src=str(src), dst=str(dst),
            size=len(data or b""), fingerprint=organizer._file_fingerprint(src) if src.is_file() else "")

    def test_recover_five_move_states(self):
        # a) src 存在、dst 不存在、仅 .part：复位待处理并清理 .part
        bid_a = self.journal.new_batch("scrape")
        src_a = self.root / "a" / "src.mp4"
        dst_a = self.root / "a_out" / "dst.mp4"
        src_a.parent.mkdir(parents=True)
        src_a.write_bytes(b"a-video-data")
        dst_a.parent.mkdir(parents=True)
        part_a = dst_a.with_name(dst_a.name + ".part")
        part_a.write_bytes(b"partial")
        tid_a = self.store.insert_task(str(src_a), status="moving")
        op_a = self._planned_move(bid_a, tid_a, src_a, dst_a)
        # b) src 与 dst 均存在且均有效：保留双份，needs_review
        bid_b = self.journal.new_batch("scrape")
        src_b = self.root / "b" / "src.mp4"
        dst_b = self.root / "b_out" / "dst.mp4"
        src_b.parent.mkdir(parents=True)
        src_b.write_bytes(b"b-video-data")
        dst_b.parent.mkdir(parents=True)
        dst_b.write_bytes(b"b-video-data")
        tid_b = self.store.insert_task(str(src_b), status="moving")
        op_b = self.journal.begin_op(bid_b, task_id=tid_b, action="move_video", src=str(src_b), dst=str(dst_b),
                                     size=len(b"b-video-data"), fingerprint=organizer._file_fingerprint(src_b))
        # c) src 不存在、dst 校验有效：标记 done，不删除 dst
        bid_c = self.journal.new_batch("scrape")
        src_c = self.root / "c" / "src.mp4"
        dst_c = self.root / "c_out" / "dst.mp4"
        dst_c.parent.mkdir(parents=True)
        dst_c.write_bytes(b"c-video-data")
        tid_c = self.store.insert_task(str(src_c), status="moving")
        op_c = self.journal.begin_op(bid_c, task_id=tid_c, action="move_video", src=str(src_c), dst=str(dst_c),
                                     size=len(b"c-video-data"), fingerprint=organizer._file_fingerprint(dst_c))
        # d) src 不存在、dst 存在但损坏：needs_review + 保留文件
        bid_d = self.journal.new_batch("scrape")
        src_d = self.root / "d" / "src.mp4"
        dst_d = self.root / "d_out" / "dst.mp4"
        dst_d.parent.mkdir(parents=True)
        dst_d.write_bytes(b"corrupted")
        tid_d = self.store.insert_task(str(src_d), status="moving")
        op_d = self.journal.begin_op(bid_d, task_id=tid_d, action="move_video", src=str(src_d), dst=str(dst_d),
                                     size=999, fingerprint="expected-fp")
        # e) 仅 .part 存在：needs_review，保留 .part
        bid_e = self.journal.new_batch("scrape")
        src_e = self.root / "e" / "src.mp4"
        dst_e = self.root / "e_out" / "dst.mp4"
        src_e.parent.mkdir(parents=True)
        dst_e.parent.mkdir(parents=True)
        part_e = dst_e.with_name(dst_e.name + ".part")
        part_e.write_bytes(b"only-part")
        op_e = self._planned_move(bid_e, None, src_e, dst_e)

        summary = recover_interrupted_operations(self.store, cleanup_stages=False)
        by_id = {o["op_id"]: o for o in self.journal.list_ops()}
        self.assertEqual(by_id[op_a]["state"], "rolled_back")
        self.assertFalse(part_a.exists())
        self.assertTrue(src_a.is_file())
        self.assertEqual(self.store.get(tid_a)["status"], "pending")
        self.assertEqual(self.journal.get_batch(bid_a)["status"], "interrupted")

        self.assertEqual(by_id[op_b]["state"], "needs_review")
        self.assertTrue(src_b.is_file() and dst_b.is_file())
        self.assertEqual(self.journal.get_batch(bid_b)["status"], "needs_review")

        self.assertEqual(by_id[op_c]["state"], "done")
        self.assertTrue(dst_c.is_file())
        self.assertEqual(self.journal.get_batch(bid_c)["status"], "interrupted")

        self.assertEqual(by_id[op_d]["state"], "needs_review")
        self.assertTrue(dst_d.is_file())
        self.assertEqual(dst_d.read_bytes(), b"corrupted")
        self.assertEqual(self.journal.get_batch(bid_d)["status"], "needs_review")

        self.assertEqual(by_id[op_e]["state"], "needs_review")
        self.assertTrue(part_e.is_file())
        self.assertEqual(part_e.read_bytes(), b"only-part")
        self.assertEqual(self.journal.get_batch(bid_e)["status"], "needs_review")

        self.assertEqual(summary["counts"]["rolled_back"], 1)
        self.assertEqual(summary["counts"]["done"], 1)
        self.assertEqual(summary["counts"]["needs_review"], 3)
        self.assertEqual(len(summary["batches"]), 5)
        runs = self.journal.list_recoveries()
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["result"], "needs_review")
        self.assertIn("batches", runs[0]["detail"])
        # 不存在 running 批次，重复运行幂等且不改变文件
        again = recover_interrupted_operations(self.store, cleanup_stages=False)
        self.assertEqual(again["batches"], [])
        self.assertTrue(src_a.is_file() and dst_b.is_file() and dst_c.is_file() and part_e.is_file())

    def test_recover_directories_and_restore_backup(self):
        out_root = self.root / "lib"
        # mkdir_target：仅资源文件的目标目录 → 安全清理
        bid1 = self.journal.new_batch("scrape")
        tdir1 = out_root / "演员甲" / "影片一"
        tdir1.mkdir(parents=True)
        (tdir1 / "movie.nfo").write_text("<movie/>", encoding="utf-8")
        op1 = self.journal.begin_op(bid1, action="mkdir_target", dst=str(tdir1))
        # mkdir_target：含视频 → 拒绝清理
        bid2 = self.journal.new_batch("scrape")
        tdir2 = out_root / "演员甲" / "影片二"
        tdir2.mkdir(parents=True)
        (tdir2 / "movie.nfo").write_text("<movie/>", encoding="utf-8")
        video_in_dir = tdir2 / "唯一副本.mp4"
        video_in_dir.write_bytes(b"unique-video")
        op2 = self.journal.begin_op(bid2, action="mkdir_target", dst=str(tdir2))
        # stage_create：无视频暂存目录清理
        bid3 = self.journal.new_batch("scrape")
        stage = self.root / "emby_stage_iso"
        stage.mkdir()
        (stage / "movie.nfo").write_text("<movie/>", encoding="utf-8")
        op3 = self.journal.begin_op(bid3, action="stage_create", dst=str(stage))
        # asset_write 计划中：仅标记 interrupted，不删除
        bid4 = self.journal.new_batch("scrape")
        asset_file = self.root / "keep_dir" / "poster.jpg"
        asset_file.parent.mkdir(parents=True)
        asset_file.write_bytes(b"img")
        op4 = self.journal.begin_op(bid4, action="asset_write", dst=str(asset_file))
        # restore_backup：保留 backup 与 target，needs_review
        bid5 = self.journal.new_batch("scrape")
        backup = self.root / "backup_old"
        backup.mkdir()
        (backup / "movie.nfo").write_text("<movie/>", encoding="utf-8")
        op5 = self.journal.begin_op(bid5, action="restore_backup", src=str(backup), dst=str(self.root / "target"))
        self.journal.begin_op(bid5, action="move_asset", dst=str(asset_file))

        recover_interrupted_operations(self.store, cleanup_stages=False)
        by_id = {o["op_id"]: o for o in self.journal.list_ops()}
        self.assertEqual(by_id[op1]["state"], "rolled_back")
        self.assertFalse(tdir1.exists())
        self.assertEqual(by_id[op2]["state"], "needs_review")
        self.assertTrue((tdir2 / "movie.nfo").is_file())
        self.assertEqual(video_in_dir.read_bytes(), b"unique-video")
        self.assertEqual(by_id[op3]["state"], "rolled_back")
        self.assertFalse(stage.exists())
        self.assertEqual(by_id[op4]["state"], "interrupted")
        self.assertTrue(asset_file.is_file())
        self.assertEqual(by_id[op5]["state"], "needs_review")
        self.assertTrue(backup.is_dir() and (backup / "movie.nfo").is_file())
        self.assertEqual(self.journal.get_batch(bid5)["status"], "needs_review")

    def test_old_stage_dirs_only_removed_when_no_video_and_old(self):
        temp_root = Path(tempfile.gettempdir())
        token = "mdc_v095_%d" % os.getpid()
        old_safe = temp_root / ("emby_stage_%s_old_safe" % token)
        old_video = temp_root / ("emby_stage_%s_old_video" % token)
        fresh_safe = temp_root / ("emby_stage_%s_fresh" % token)
        for d in (old_safe, old_video, fresh_safe):
            if d.exists():
                shutil.rmtree(d)
            d.mkdir()
            (d / "movie.nfo").write_text("<movie/>", encoding="utf-8")
        (old_video / "unique.mp4").write_bytes(b"video-bytes")
        old_time = time.time() - 7200
        os.utime(old_safe, (old_time, old_time))
        os.utime(old_video, (old_time, old_time))
        self.addCleanup(lambda: [shutil.rmtree(d, ignore_errors=True)
                                 for d in (old_safe, old_video, fresh_safe)])

        summary = recover_interrupted_operations(self.store, cleanup_stages=True, stage_max_age=3600)
        self.assertIn(str(old_safe), [str(Path(p)) for p in summary["stages_removed"]])
        self.assertFalse(old_safe.exists())
        self.assertTrue(old_video.is_dir())
        self.assertEqual((old_video / "unique.mp4").read_bytes(), b"video-bytes")
        self.assertTrue(fresh_safe.is_dir())


class UndoBatchTests(OpBase):
    def test_dry_run_then_successful_undo_restores_source_and_cleans_assets(self):
        item = self.organize_one("撤销影片")
        bid, tid = item["batch_id"], item["tid"]
        self.journal.finish_batch(bid, "finished", summary={"success": 1})
        target_dir = item["target_dir"]
        dst = item["dst"]
        originals = {p.name: p.read_bytes() for p in target_dir.iterdir()}

        preview = undo_batch(self.store, bid, dry_run=True)
        self.assertTrue(preview["ok"])
        self.assertEqual(len(preview["ready"]), 1)
        self.assertEqual(preview["blocked"], [])
        self.assertEqual(preview["undone"], [])
        self.assertTrue(dst.is_file())
        self.assertFalse(item["src"].exists())

        result = undo_batch(self.store, bid)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["undone"], [tid])
        self.assertEqual(result["failed"], [])
        self.assertEqual(item["src"].read_bytes(), item["data"])
        self.assertFalse(dst.exists())
        self.assertFalse(target_dir.exists())
        self.assertEqual(self.store.get(tid)["status"], "pending")
        # 操作日志：move_video 标记 undone，并写入 undo 记录
        ops = self.journal.list_ops(bid)
        mv = self.move_op(bid, tid)
        self.assertEqual(mv["state"], "undone")
        self.assertEqual(len([o for o in ops if o["action"] == "undo" and o["state"] == "done"]), 1)
        # 再次撤销被拒绝
        again = undo_batch(self.store, bid)
        self.assertFalse(again["ok"])
        self.assertIn("已撤销", again["error"])
        self.assertEqual(originals["movie.nfo"], originals["movie.nfo"])

    def test_video_modified_scenarios_blocked_without_touching_files(self):
        cases = {
            "appended": lambda d, data: d.write_bytes(data + b"extra"),
            "truncated": lambda d, data: d.write_bytes(data[:len(data) // 2]),
            "replaced_same_size": lambda d, data: d.write_bytes(b"X" * len(data)),
            "deleted": lambda d, data: d.unlink(),
            "mtime_changed": lambda d, data: os.utime(d, (time.time() - 100, time.time() - 100)),
        }
        for name, mutate in cases.items():
            with self.subTest(case=name):
                item = self.organize_one("篡改-%s" % name, out=self.root / ("lib_" + name))
                bid, tid, dst = item["batch_id"], item["tid"], item["dst"]
                self.journal.finish_batch(bid, "finished")
                mutate(dst, item["data"])
                snapshot = None
                if dst.exists():
                    snapshot = (dst.read_bytes(), dst.stat().st_mtime_ns)
                assets_before = {p.name: p.read_bytes() for p in item["target_dir"].iterdir()
                                 if p.name != dst.name}
                preview = undo_batch(self.store, bid, dry_run=True)
                self.assertFalse(preview["ok"])
                self.assertEqual(preview["ready"], [])
                self.assertEqual(len(preview["blocked"]), 1)
                reasons = preview["blocked"][0]["reasons"]
                self.assertTrue(any(r.startswith("blocked_modified") for r in reasons), reasons)

                result = undo_batch(self.store, bid)
                self.assertFalse(result["ok"])
                self.assertTrue(result["aborted"])
                self.assertIn("整批中止", result["error"])
                self.assertEqual(result["undone"], [])
                # 文件未被覆盖/删除
                if snapshot is not None:
                    self.assertTrue(dst.is_file())
                    self.assertEqual(dst.read_bytes(), snapshot[0])
                    self.assertEqual(dst.stat().st_mtime_ns, snapshot[1])
                else:
                    self.assertFalse(dst.exists())
                for aname, content in assets_before.items():
                    self.assertEqual((item["target_dir"] / aname).read_bytes(), content)
                self.assertFalse(item["src"].exists())

    def test_asset_modified_and_source_occupied_and_extra_file_and_symlink(self):
        # 1) 资源文件被修改 → blocked_asset_modified
        item = self.organize_one("资源篡改", out=self.root / "lib_asset")
        bid = item["batch_id"]
        self.journal.finish_batch(bid, "finished")
        poster = item["target_dir"] / "poster.jpg"
        poster.write_bytes(poster.read_bytes() + b"tampered")
        assets_snapshot = {p.name: p.read_bytes() for p in item["target_dir"].iterdir()}
        preview = undo_batch(self.store, bid, dry_run=True)
        reasons = preview["blocked"][0]["reasons"]
        self.assertTrue(any(r.startswith("blocked_asset_modified") for r in reasons), reasons)
        result = undo_batch(self.store, bid)
        self.assertTrue(result["aborted"])
        self.assertTrue(item["dst"].is_file())
        for n, content in assets_snapshot.items():
            self.assertEqual((item["target_dir"] / n).read_bytes(), content)

        # 2) 源路径被占用 → blocked_source_occupied
        item2 = self.organize_one("源占用", out=self.root / "lib_src")
        bid2 = item2["batch_id"]
        self.journal.finish_batch(bid2, "finished")
        item2["src"].write_bytes(b"new-occupying-file")
        preview2 = undo_batch(self.store, bid2, dry_run=True)
        reasons2 = preview2["blocked"][0]["reasons"]
        self.assertTrue(any(r.startswith("blocked_source_occupied") for r in reasons2), reasons2)
        res2 = undo_batch(self.store, bid2)
        self.assertTrue(res2["aborted"])
        self.assertEqual(item2["src"].read_bytes(), b"new-occupying-file")
        self.assertTrue(item2["dst"].is_file())

        # 3) 目标目录含未登记文件（尤其视频）→ blocked_uncertain
        item3 = self.organize_one("未登记", out=self.root / "lib_extra")
        bid3 = item3["batch_id"]
        self.journal.finish_batch(bid3, "finished")
        extra = item3["target_dir"] / "unregistered.mp4"
        extra.write_bytes(b"extra-unique-video")
        preview3 = undo_batch(self.store, bid3, dry_run=True)
        reasons3 = preview3["blocked"][0]["reasons"]
        self.assertTrue(any(r.startswith("blocked_uncertain") for r in reasons3), reasons3)
        res3 = undo_batch(self.store, bid3)
        self.assertTrue(res3["aborted"])
        self.assertEqual(extra.read_bytes(), b"extra-unique-video")
        self.assertTrue(item3["dst"].is_file())

        # 4) 符号链接/重解析点 → blocked_uncertain
        item4 = self.organize_one("符号链接", out=self.root / "lib_link")
        bid4 = item4["batch_id"]
        self.journal.finish_batch(bid4, "finished")
        with mock.patch.object(operations, "_is_link", side_effect=lambda p: str(p) == str(item4["dst"])):
            preview4 = undo_batch(self.store, bid4, dry_run=True)
        reasons4 = preview4["blocked"][0]["reasons"]
        self.assertTrue(any(r.startswith("blocked_uncertain") for r in reasons4), reasons4)
        self.assertTrue(item4["dst"].is_file())

    def test_only_ready_subset_and_abort_whole_batch_by_default(self):
        bid = self.journal.new_batch("scrape", output_root=str(self.lib))
        good = self.organize_one("正常影片", batch_id=bid, out=self.lib)
        bad = self.organize_one("异常影片", batch_id=bid, out=self.lib)
        self.journal.finish_batch(bid, "finished")
        bad["dst"].write_bytes(bad["data"] + b"modified")
        bad_bytes = bad["dst"].read_bytes()

        preview = undo_batch(self.store, bid, dry_run=True)
        self.assertEqual(len(preview["ready"]), 1)
        self.assertEqual(len(preview["blocked"]), 1)
        self.assertEqual(preview["ready"][0]["task_id"], good["tid"])
        self.assertEqual(preview["blocked"][0]["task_id"], bad["tid"])
        self.assertFalse(preview["ok"])

        aborted = undo_batch(self.store, bid, only_ready=False)
        self.assertTrue(aborted["aborted"])
        self.assertFalse(aborted["ok"])
        self.assertTrue(good["dst"].is_file(), "默认整批中止，不应撤销任何任务")
        self.assertFalse(good["src"].exists())
        self.assertTrue(bad["dst"].is_file())

        subset = undo_batch(self.store, bid, only_ready=True)
        self.assertTrue(subset["ok"], subset)
        self.assertEqual(subset["undone"], [good["tid"]])
        self.assertEqual(len(subset["blocked"]), 1)
        # 通过校验的任务已恢复；被阻止任务文件完全未动
        self.assertTrue(good["src"].is_file())
        self.assertFalse(good["dst"].exists())
        self.assertFalse(good["target_dir"].exists())
        self.assertTrue(bad["dst"].is_file())
        self.assertEqual(bad["dst"].read_bytes(), bad_bytes)
        self.assertTrue((bad["target_dir"] / "poster.jpg").is_file())
        self.assertFalse(bad["src"].exists())

    def test_midway_failure_stops_and_keeps_remaining_files(self):
        bid = self.journal.new_batch("scrape", output_root=str(self.lib))
        first = self.organize_one("第一个", batch_id=bid, out=self.lib)
        second = self.organize_one("第二个", batch_id=bid, out=self.lib)
        self.journal.finish_batch(bid, "finished")
        real_move = organizer._move_file
        calls = []

        def flaky_move(src, dst, **kwargs):
            calls.append((str(src), str(dst)))
            if len(calls) == 2:
                raise OSError("模拟磁盘错误")
            return real_move(src, dst, **kwargs)

        with mock.patch.object(organizer, "_move_file", side_effect=flaky_move):
            result = undo_batch(self.store, bid)
        self.assertFalse(result["ok"])
        self.assertEqual(len(result["undone"]), 1)
        self.assertEqual(len(result["failed"]), 1)
        self.assertIn("模拟磁盘错误", result["failed"][0]["error"])
        self.assertEqual(result["undone"], [first["tid"]])
        # 第一个已撤销；第二个完整保留（视频 + 资源），不再删除任何文件
        self.assertTrue(first["src"].is_file())
        self.assertFalse(first["dst"].exists())
        self.assertFalse(first["target_dir"].exists())
        self.assertTrue(second["dst"].is_file())
        self.assertEqual(second["dst"].read_bytes(), second["data"])
        for name in ("movie.nfo", "poster.jpg", "fanart.jpg", "thumb.jpg"):
            self.assertTrue((second["target_dir"] / name).is_file())
        self.assertFalse(second["src"].exists())
        # 第二个任务状态未被改变
        self.assertEqual(self.store.get(second["tid"])["status"], "success")

    def test_no_force_parameter_and_batch_status_gate(self):
        item = self.organize_one("状态门禁")
        bid = item["batch_id"]
        # 批次仍在 running：拒绝撤销
        res = undo_batch(self.store, bid)
        self.assertFalse(res["ok"])
        self.assertTrue(res["aborted"])
        self.assertIn("finished", res["error"])
        self.journal.finish_batch(bid, "finished")
        with self.assertRaises(TypeError):
            undo_batch(self.store, bid, force=True)  # type: ignore[call-arg]
        missing = undo_batch(self.store, "no-such-batch")
        self.assertFalse(missing["ok"])
        self.assertIn("不存在", missing["error"])

    def test_plan_organization_is_read_only(self):
        video = self.root / "preview" / "原片.mp4"
        video.parent.mkdir(parents=True)
        video.write_bytes(b"preview-video-bytes")
        meta = self.provider.make_meta("预览影片")
        out_root = self.root / "preview_lib"
        plan = plan_organization(meta, video, out_root, {"演员甲": "标准演员"})
        self.assertEqual(plan.actor, "标准演员")
        self.assertIn("预览影片", plan.movie_title)
        self.assertFalse(plan.conflict)
        self.assertEqual(plan.source_size, len(b"preview-video-bytes"))
        self.assertTrue(plan.same_volume)
        self.assertGreater(plan.free_space, 0)
        self.assertFalse(out_root.exists(), "预览不得创建输出目录")
        d = plan.to_dict()
        self.assertFalse(d["conflict"])
        self.assertFalse(d["cross_volume"])
        self.assertEqual(d["actor"], "标准演员")

        # 构造已存在目标目录（含人工 NFO 与未登记文件）
        target = out_root / "标准演员" / plan.movie_title
        target.mkdir(parents=True)
        (target / "movie.nfo").write_text("<movie><title>人工标题</title></movie>", encoding="utf-8")
        (target / "existing.mp4").write_bytes(b"existing")
        before = sorted(str(p) for p in out_root.rglob("*"))
        plan2 = plan_organization(meta, video, out_root, {"演员甲": "标准演员"})
        self.assertTrue(plan2.conflict)
        self.assertIn("movie.nfo", plan2.existing_files)
        self.assertIn("existing.mp4", plan2.existing_files)
        self.assertTrue(plan2.suggested_dir is not None and not plan2.suggested_dir.exists())
        self.assertIn("title", plan2.nfo_diff)
        after = sorted(str(p) for p in out_root.rglob("*"))
        self.assertEqual(before, after, "预览不得创建/修改任何文件或目录")
        self.assertTrue((target / "existing.mp4").is_file())


if __name__ == "__main__":
    unittest.main()
