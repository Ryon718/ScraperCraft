# -*- coding: utf-8 -*-
"""v0.8.0 U1 数据库迁移测试（真实 SQLite 文件，不联网）。

覆盖：
- v0.7.0 真实基线 DDL 上 M1/M2 迁移、自动备份、结构/数据校验；
- 旧 tasks 22 列/行数据/旧查询兼容，不删除不改写旧字段；
- 同 (provider, matched_id) 复用 work、无匹配信息任务不建 work、路径冲突跳过；
- M1/M2 备份实际恢复演练、恢复后再次迁移；
- 幂等重复打开/重复 run_migrations；
- 失败注入：非法 SQL、data_step 抛错、verify_step 返回问题、备份失败；
- 备份恢复前自动备份当前库、坏备份拒绝恢复。
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from emby_scraper import database, paths  # noqa: E402
from emby_scraper.database import (  # noqa: E402
    LEGACY_TASKS_COLUMNS,
    LEGACY_TASKS_DDL,
    LEGACY_TASKS_INDEXES,
    M1,
    M2,
    MIGRATIONS,
    Migration,
    MigrationError,
)
from emby_scraper.taskstore import TaskStore  # noqa: E402

FIXED_TS = "2025-01-01 10:00:00"


def build_legacy_db(db_path: Path, rows=None) -> Path:
    """按 v0.7.0 原始 DDL 建库并可选插入 tasks 样例。"""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    try:
        con.execute(LEGACY_TASKS_DDL)
        for stmt in LEGACY_TASKS_INDEXES:
            con.execute(stmt)
        sample = rows if rows is not None else default_rows()
        for r in sample:
            cols = [k for k in LEGACY_TASKS_COLUMNS if k != "id" and k in r]
            con.execute(
                "INSERT INTO tasks (%s) VALUES (%s)" % (", ".join(cols), ",".join("?" * len(cols))),
                [r[c] for c in cols],
            )
        con.commit()
    finally:
        con.close()
    return db_path


def default_rows():
    """6 类状态样例（含同一 provider+matched_id 的两条 success）。"""
    base = {
        "source_dir": "D:/src", "file_size": 1000, "file_mtime": 1700000000.5,
        "code": "", "query": "", "provider": "", "matched_id": "", "matched_url": "",
        "matched_title": "", "actor": "", "movie_title": "", "status": "pending",
        "stage": "", "failure_reason": "", "error_detail": "", "output_path": "",
        "moved": 0, "attempts": 0, "created_at": FIXED_TS, "updated_at": FIXED_TS,
    }

    def mk(idx, **kw):
        item = dict(base)
        item.update(kw)
        return item

    return [
        # 1 success（同一作品：douban/1291546）
        mk(1, video_path="D:/src/bbj-a.mp4", provider="douban", matched_id="1291546",
           matched_url="https://movie.douban.com/subject/1291546/", matched_title="霸王别姬",
           code="DB-001", actor="张国荣", movie_title="霸王别姬", status="success",
           output_path="E:/lib/张国荣/霸王别姬/霸王别姬.mp4", moved=1, attempts=1),
        # 2 success（同一作品第二个文件）
        mk(2, video_path="D:/src/bbj-b.mkv", provider="douban", matched_id="1291546",
           matched_url="https://movie.douban.com/subject/1291546/", matched_title="霸王别姬",
           code="DB-001", actor="张国荣", movie_title="霸王别姬", status="success",
           output_path="E:/lib/张国荣/霸王别姬/霸王别姬-b.mkv", moved=1, attempts=1),
        # 3 failed（无匹配信息）
        mk(3, video_path="D:/src/failed.mp4", status="failed", failure_reason="网络连接失败",
           error_detail="timeout", attempts=2),
        # 4 confirm
        mk(4, video_path="D:/src/confirm.mp4", provider="douban", matched_id="555",
           matched_url="https://movie.douban.com/subject/555/", matched_title="候选电影",
           code="A-555", movie_title="候选电影", status="confirm", query="A-555"),
        # 5 unmatched（有 code，无 matched_id）
        mk(5, video_path="D:/src/unmatched.mp4", provider="douban", code="X-9",
           query="X-9", status="unmatched", failure_reason="没有搜索结果"),
        # 6 skipped（完全无匹配信息）
        mk(6, video_path="D:/src/skipped.mp4", status="skipped"),
        # 7 pending（不同 provider + matched_id）
        mk(7, video_path="D:/src/pending.mp4", provider="tmdb", matched_id="777",
           matched_url="https://www.themoviedb.org/movie/777", matched_title="待处理电影",
           code="T-777", movie_title="待处理电影", status="pending"),
    ]


def open_raw(db_path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    return con


def legacy_query_expectations(db_path: Path):
    """用纯 SQL 根据 v0.7 行为计算旧 TaskStore 查询的期望值。"""
    con = open_raw(db_path)
    try:
        rows = [dict(r) for r in con.execute("SELECT * FROM tasks ORDER BY id")]
        failures = con.execute(
            "SELECT COALESCE(NULLIF(failure_reason, ''), '未分类') AS reason, COUNT(*) AS n "
            "FROM tasks WHERE status IN ('failed','unmatched','confirm') "
            "GROUP BY reason ORDER BY n DESC, reason"
        ).fetchall()
        actors = con.execute(
            "SELECT actor, COUNT(*) AS count, MAX(updated_at) AS latest FROM tasks "
            "WHERE status='success' AND actor<>'' GROUP BY actor ORDER BY actor"
        ).fetchall()
    finally:
        con.close()
    legacy = [{k: r[k] for k in LEGACY_TASKS_COLUMNS} for r in rows]
    counts = {"total": len(rows)}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    for key in ("pending", "searching", "scraping", "moving", "confirm", "success",
                "failed", "unmatched", "skipped"):
        counts.setdefault(key, 0)
    counts["today_success"] = 0
    counts["processing"] = counts["searching"] + counts["scraping"] + counts["moving"]
    counts["waiting"] = counts["pending"] + counts["confirm"]
    counts["failed_total"] = counts["failed"] + counts["unmatched"]
    counts["need_attention"] = counts["failed"] + counts["unmatched"] + counts["confirm"]
    return {
        "rows": rows,
        "legacy": legacy,
        "failure_counts": {str(r["reason"]): int(r["n"]) for r in failures},
        "stats": counts,
        "actors": [dict(r) for r in actors],
    }


def strip_legacy(task: dict) -> dict:
    return {k: task[k] for k in LEGACY_TASKS_COLUMNS}


class U1Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="mdc_u1_"))
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def backup_dirs(self, db_path: Path, prefix: str = "pre_migration"):
        bdir = db_path.parent / "backups"
        if not bdir.is_dir():
            return []
        return sorted(p for p in bdir.iterdir() if p.is_dir() and p.name.startswith(prefix))

    def assert_migrated_shape(self, db_path: Path):
        con = open_raw(db_path)
        try:
            self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(con.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 4)
            versions = [r[0] for r in con.execute("SELECT version FROM schema_migrations ORDER BY version")]
            self.assertEqual(versions, [1, 2, 3, 4])
            tables = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            for name in ("tasks", "schema_migrations", "works", "work_aliases", "work_external_ids",
                         "media_files", "field_sources", "field_overrides", "match_decisions",
                         "provider_health"):
                self.assertIn(name, tables)
            indexes = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='index'")}
            for name in ("idx_tasks_status", "idx_tasks_updated", "idx_tasks_actor",
                         "idx_tasks_work", "idx_works_number", "idx_works_title",
                         "idx_work_ext_work", "idx_media_work", "idx_media_task"):
                self.assertIn(name, indexes)
            cols = [r[1] for r in con.execute("PRAGMA table_info(tasks)")]
            self.assertEqual(cols, list(LEGACY_TASKS_COLUMNS) + ["work_id"])
            work_cols = {r[1] for r in con.execute("PRAGMA table_info(works)")}
            for name in ("work_id", "number", "title", "original_title", "kind", "year",
                         "release_date", "runtime", "rating", "plot", "studio", "publisher",
                         "series", "actors_json", "directors_json", "genres_json",
                         "countries_json", "languages_json", "tags_json", "created_at",
                         "updated_at"):
                self.assertIn(name, work_cols)
        finally:
            con.close()


class MigrationApplyTests(U1Base):
    def test_legacy_fixture_matches_v070_baseline(self):
        db = build_legacy_db(self.root / "tasks.db")
        con = open_raw(db)
        try:
            cols = [r[1] for r in con.execute("PRAGMA table_info(tasks)")]
            self.assertEqual(cols, list(LEGACY_TASKS_COLUMNS))
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 0)
            idx = {r[1] for r in con.execute("PRAGMA index_list(tasks)") if r[1].startswith("idx_")}
            self.assertEqual(idx, {"idx_tasks_status", "idx_tasks_updated", "idx_tasks_actor"})
            self.assertEqual(con.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 7)
        finally:
            con.close()

    def test_m1_m2_apply_with_auto_backups_and_verification(self):
        db = build_legacy_db(self.root / "tasks.db")
        before_conn = open_raw(db)
        before = database.snapshot_tasks(before_conn)
        before_conn.close()
        expected = legacy_query_expectations(db)

        store = TaskStore(db)
        try:
            self.assertEqual(store.schema_version(), 4)
            self.assertEqual(store._conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            # 旧查询完全兼容
            for row in expected["rows"]:
                live = store.get(row["id"])
                self.assertEqual(
                    [live[k] for k in LEGACY_TASKS_COLUMNS],
                    [row[k] for k in LEGACY_TASKS_COLUMNS],
                )
            self.assertEqual(store.get_by_path("D:/src/bbj-a.mp4")["id"], 1)
            self.assertEqual(store.failure_counts(), expected["failure_counts"])
            self.assertEqual(store.stats(), expected["stats"])
            self.assertEqual(store.actors(), expected["actors"])
            all_tasks = store.list_tasks()
            self.assertEqual([t["id"] for t in all_tasks], [7, 6, 5, 4, 3, 2, 1])
        finally:
            store.close()

        # 自动备份：M1 与 M2 各自独立目录
        v1_dirs = [p for p in self.backup_dirs(db) if "_v1_" in p.name]
        v2_dirs = [p for p in self.backup_dirs(db) if "_v2_" in p.name]
        self.assertEqual(len(v1_dirs), 1, self.backup_dirs(db))
        self.assertEqual(len(v2_dirs), 1, self.backup_dirs(db))
        for bdir, ver in ((v1_dirs[0], 1), (v2_dirs[0], 2)):
            manifest = json.loads((bdir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "ok")
            self.assertEqual(manifest["version"], ver)
            self.assertEqual(manifest["integrity"], "ok")
            self.assertIn("tasks.db", manifest["files"])
            self.assertTrue((bdir / "tasks.db").is_file())
            result = json.loads((bdir / "migration_result.json").read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["version"], ver)
            for check in ("integrity_check", "foreign_key_check", "schema_migrations",
                          "user_version", "objects", "legacy_tasks_columns",
                          "legacy_tasks_rows", "backfill_references"):
                self.assertIn(check, result["checks"])
        v2_result = json.loads((v2_dirs[0] / "migration_result.json").read_text(encoding="utf-8"))
        self.assertEqual(v2_result["stats"]["works"], 4)  # 1291546, 555, X-9, tmdb/777
        self.assertEqual(v2_result["stats"]["external_ids"], 3)
        self.assertEqual(v2_result["stats"]["media_files"], 7)

        # 迁移后结构、数据、旧列哈希
        self.assert_migrated_shape(db)
        con = open_raw(db)
        self.assertEqual(database.snapshot_tasks(con)["tasks_hash"], before["tasks_hash"])
        self.assertEqual(database._tasks_hash(con), before["tasks_hash"])
        con.close()

    def test_tasks_end_state_matches_expected_compare(self):
        """legacy_query_rows 辅助函数自身校验：与迁移前快照一致。"""
        db = build_legacy_db(self.root / "tasks.db")
        expected = legacy_query_expectations(db)
        store = TaskStore(db)
        try:
            for row in expected["rows"]:
                live = store.get(row["id"])
                got = {k: live[k] for k in LEGACY_TASKS_COLUMNS}
                self.assertEqual(got, row)
        finally:
            store.close()

    def test_backfill_mapping_dedupes_and_missing_info(self):
        db = build_legacy_db(self.root / "tasks.db")
        store = TaskStore(db)
        try:
            con = open_raw(db)
            tasks = {r["id"]: dict(r) for r in con.execute("SELECT * FROM tasks")}
            works = {r["work_id"]: dict(r) for r in con.execute("SELECT * FROM works")}
            media = [dict(r) for r in con.execute("SELECT * FROM media_files ORDER BY task_id")]
            exts = [dict(r) for r in con.execute("SELECT * FROM work_external_ids")]

            # 两条 success 同一 (douban, 1291546) → 同一 work
            self.assertTrue(tasks[1]["work_id"])
            self.assertEqual(tasks[1]["work_id"], tasks[2]["work_id"])
            works_for_pair = [w for w in works.values()
                              if w["title"] == "霸王别姬" and w["number"] == "DB-001"]
            self.assertEqual(len(works_for_pair), 1)
            self.assertEqual(works_for_pair[0]["kind"], "movie")
            self.assertEqual(works_for_pair[0]["actors_json"], "[]")
            # 外部 ID 记录
            ext = [e for e in exts if e["provider"] == "douban" and e["external_id"] == "1291546"]
            self.assertEqual(len(ext), 1)
            self.assertEqual(ext[0]["work_id"], tasks[1]["work_id"])
            self.assertEqual(ext[0]["url"], "https://movie.douban.com/subject/1291546/")
            self.assertEqual(ext[0]["is_primary"], 1)
            # 无匹配信息：failed / skipped → 不建 work
            self.assertEqual(tasks[3]["work_id"], "")
            self.assertEqual(tasks[6]["work_id"], "")
            # 有 code 无 matched_id → 独立 work
            self.assertTrue(tasks[5]["work_id"])
            self.assertNotEqual(tasks[5]["work_id"], tasks[1]["work_id"])
            self.assertNotEqual(tasks[4]["work_id"], tasks[1]["work_id"])
            self.assertNotEqual(tasks[4]["work_id"], tasks[7]["work_id"])

            self.assertEqual(len(works), 4)
            self.assertEqual(len(media), 7)
            by_task = {m["task_id"]: m for m in media}
            # success 用 output_path 且 active
            self.assertEqual(by_task[1]["path"], "E:/lib/张国荣/霸王别姬/霸王别姬.mp4")
            self.assertEqual(by_task[1]["status"], "active")
            self.assertEqual(by_task[1]["work_id"], tasks[1]["work_id"])
            self.assertEqual(by_task[2]["work_id"], tasks[1]["work_id"])
            # 非 success 用 video_path、task_only
            self.assertEqual(by_task[3]["path"], "D:/src/failed.mp4")
            self.assertEqual(by_task[3]["status"], "task_only")
            self.assertIsNone(by_task[3]["work_id"], "无匹配信息的 media_files.work_id 为 NULL（外键兼容）")
            self.assertEqual(by_task[5]["status"], "task_only")
            self.assertIsNone(by_task[6]["work_id"])
            self.assertEqual(by_task[7]["work_id"], tasks[7]["work_id"])
            self.assertEqual(by_task[1]["size"], 1000)
            self.assertAlmostEqual(by_task[1]["mtime"], 1700000000.5)
            con.close()
        finally:
            store.close()

    def test_backfill_path_conflict_skips_second_without_aborting(self):
        rows = [
            {"video_path": "D:/src/a.mp4", "status": "success", "provider": "douban",
             "matched_id": "1", "matched_title": "A", "code": "A-1",
             "output_path": "E:/lib/A/A/a.mp4", "created_at": FIXED_TS, "updated_at": FIXED_TS},
            {"video_path": "E:/lib/A/A/a.mp4", "status": "pending", "provider": "douban",
             "matched_id": "2", "matched_title": "B", "code": "B-2",
             "created_at": FIXED_TS, "updated_at": FIXED_TS},
        ]
        db = build_legacy_db(self.root / "tasks.db", rows=rows)
        store = TaskStore(db)
        try:
            self.assertEqual(store.schema_version(), 4)
            con = open_raw(db)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 2)
            media = [dict(r) for r in con.execute("SELECT * FROM media_files")]
            self.assertEqual(len(media), 1)
            self.assertEqual(media[0]["path"], "E:/lib/A/A/a.mp4")
            self.assertEqual(con.execute("SELECT COUNT(*) FROM works").fetchone()[0], 2)
            con.close()
            v2 = [p for p in self.backup_dirs(db) if "_v2_" in p.name][0]
            result = json.loads((v2 / "migration_result.json").read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["stats"]["skipped"], 1)
        finally:
            store.close()

    def test_empty_database_migrates(self):
        db = self.root / "empty.db"
        store = TaskStore(db)
        try:
            self.assertEqual(store.schema_version(), 4)
            self.assertEqual(store.list_tasks(), [])
            self.assertEqual(store.stats()["total"], 0)
        finally:
            store.close()
        self.assert_migrated_shape(db)
        self.assertEqual(len(self.backup_dirs(db)), 4)
        con = open_raw(db)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM works").fetchone()[0], 0)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM media_files").fetchone()[0], 0)
        con.close()

    def test_reopen_idempotent_no_duplicate_backups(self):
        db = build_legacy_db(self.root / "tasks.db")
        first = TaskStore(db)
        first.close()
        backups_before = sorted(p.name for p in self.backup_dirs(db))
        expected = legacy_query_expectations(db)

        second = TaskStore(db)
        try:
            self.assertEqual(second.schema_version(), 4)
            self.assertEqual(sorted(p.name for p in self.backup_dirs(db)), backups_before)
            con = open_raw(db)
            self.assertEqual(
                [r[0] for r in con.execute("SELECT version FROM schema_migrations ORDER BY version")],
                [1, 2, 3, 4],
            )
            self.assertEqual(con.execute("SELECT COUNT(*) FROM works").fetchone()[0], 4)
            con.close()
            self.assertEqual(second.failure_counts(), expected["failure_counts"])
        finally:
            second.close()

        # 直接重复调用 run_migrations 返回空列表且不产生新备份
        conn = database.connect(db)
        try:
            self.assertEqual(database.run_migrations(conn, db), [])
        finally:
            conn.close()
        self.assertEqual(sorted(p.name for p in self.backup_dirs(db)), backups_before)

    def test_old_sql_query_compatibility(self):
        db = build_legacy_db(self.root / "tasks.db")
        expected = legacy_query_expectations(db)
        TaskStore(db).close()
        con = open_raw(db)
        try:
            rows = con.execute(
                "SELECT id, video_path, provider, matched_id, status, output_path, actor "
                "FROM tasks WHERE status = ? ORDER BY id", ("success",)
            ).fetchall()
            self.assertEqual([r["id"] for r in rows], [1, 2])
            full = con.execute("SELECT * FROM tasks WHERE video_path = ?", ("D:/src/confirm.mp4",)).fetchone()
            for col in LEGACY_TASKS_COLUMNS:
                self.assertIn(col, full.keys())
            self.assertEqual(full["matched_title"], "候选电影")
            self.assertEqual(full["failure_reason"], "")
            # 旧 INSERT 语句（不带 work_id）仍可执行，work_id 取默认值 ''
            con.execute(
                "INSERT INTO tasks (video_path, status, created_at, updated_at) VALUES (?,?,?,?)",
                ("D:/src/old-insert.mp4", "pending", FIXED_TS, FIXED_TS),
            )
            con.commit()
            new_row = con.execute("SELECT * FROM tasks WHERE video_path=?",
                                  ("D:/src/old-insert.mp4",)).fetchone()
            self.assertEqual(new_row["work_id"], "")
            self.assertEqual(new_row["source_dir"], "")
        finally:
            con.close()
        self.assertEqual(len(expected["rows"]), 7)

    def test_config_json_copied_into_backups(self):
        app = self.root / "app"
        (app / "data").mkdir(parents=True)
        (app / "config.json").write_text('{"provider": "douban"}', encoding="utf-8")
        db = app / "data" / "tasks.db"
        TaskStore(db).close()
        bdirs = self.backup_dirs(db)
        self.assertEqual(len(bdirs), 4)
        for bdir in bdirs:
            self.assertTrue((bdir / "config.json").is_file())
            self.assertEqual((bdir / "config.json").read_bytes(), (app / "config.json").read_bytes())
            manifest = json.loads((bdir / "manifest.json").read_text(encoding="utf-8"))
            self.assertIn("config.json", manifest["files"])
        self.assertTrue(str(paths.backups_dir()).endswith("backups"))


class BackupRestoreDrillTests(U1Base):
    def test_m1_and_m2_backup_restore_drill_and_retry(self):
        db = build_legacy_db(self.root / "tasks.db")
        con = open_raw(db)
        before = database.snapshot_tasks(con)
        con.close()
        expected = legacy_query_expectations(db)

        store = TaskStore(db)
        store.close()
        v1_dir = [p for p in self.backup_dirs(db) if "_v1_" in p.name][0]
        v2_dir = [p for p in self.backup_dirs(db) if "_v2_" in p.name][0]
        v1_backup = v1_dir / "tasks.db"
        v2_backup = v2_dir / "tasks.db"
        self.assertTrue(v1_backup.is_file())
        self.assertTrue(v2_backup.is_file())

        # M1 备份 = 迁移前 v0.7.0 原始状态
        restored_v1 = self.root / "restored_from_v1.db"
        database.restore_database(v1_dir, restored_v1, make_pre_restore_backup=False)
        rc = open_raw(restored_v1)
        try:
            self.assertEqual(rc.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertIsNone(rc.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
            ).fetchone())
            self.assertEqual([r[1] for r in rc.execute("PRAGMA table_info(tasks)")],
                             list(LEGACY_TASKS_COLUMNS))
            self.assertEqual(rc.execute("PRAGMA user_version").fetchone()[0], 0)
            self.assertEqual(database.snapshot_tasks(rc)["tasks_hash"], before["tasks_hash"])
            self.assertEqual(rc.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 7)
            self.assertEqual(
                sorted(r[1] for r in rc.execute("PRAGMA index_list(tasks)") if r[1].startswith("idx_")),
                ["idx_tasks_actor", "idx_tasks_status", "idx_tasks_updated"],
            )
        finally:
            rc.close()

        # 恢复的 M1 备份可再次成功迁移
        retry = TaskStore(restored_v1)
        try:
            self.assertEqual(retry.schema_version(), 4)
            self.assertEqual(retry.failure_counts(), expected["failure_counts"])
            con = open_raw(restored_v1)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM works").fetchone()[0], 4)
            self.assertEqual(database.snapshot_tasks(con)["tasks_hash"], before["tasks_hash"])
            con.close()
        finally:
            retry.close()

        # M2 备份 = 已应用 M1（version 1）状态
        restored_v2 = self.root / "restored_from_v2.db"
        database.restore_database(v2_dir, restored_v2, make_pre_restore_backup=False)
        rc = open_raw(restored_v2)
        try:
            self.assertEqual(rc.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(rc.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual([r[0] for r in rc.execute("SELECT version FROM schema_migrations")], [1])
            self.assertIsNone(rc.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='works'").fetchone())
            self.assertEqual(database.snapshot_tasks(rc)["tasks_hash"], before["tasks_hash"])
        finally:
            rc.close()
        # 恢复库再次迁移成功
        retry2 = TaskStore(restored_v2)
        try:
            self.assertEqual(retry2.schema_version(), 4)
            self.assertEqual(retry2.failure_counts(), expected["failure_counts"])
            self.assertEqual(retry2._conn.execute("SELECT COUNT(*) FROM works").fetchone()[0], 4)
        finally:
            retry2.close()

    def test_restore_creates_pre_restore_backup_and_rejects_bad_backup(self):
        db = build_legacy_db(self.root / "tasks.db")
        store = TaskStore(db)
        store.close()
        v1_dir = [p for p in self.backup_dirs(db) if "_v1_" in p.name][0]

        # 恢复前自动备份当前库（v2 状态）
        before_names = {p.name for p in self.backup_dirs(db, "")}
        database.restore_database(v1_dir, db)
        after_dirs = self.backup_dirs(db, "")
        new_dirs = [p for p in after_dirs if p.name not in before_names]
        self.assertEqual(len(new_dirs), 1)
        self.assertTrue(new_dirs[0].name.startswith("pre_restore_"))
        self.assertTrue((new_dirs[0] / "tasks.db").is_file())
        pre_manifest = json.loads((new_dirs[0] / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(pre_manifest["status"], "ok")
        con = open_raw(db)
        # v1 备份 = 迁移前 v0.7.0 状态（user_version=0，无 schema_migrations）
        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 0)
        self.assertIsNone(con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'").fetchone())
        self.assertIsNone(con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='works'").fetchone())
        self.assertEqual(con.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 7)
        con.close()

        # 恢复后仍可通过 TaskStore 再次迁移到 2
        store = TaskStore(db)
        try:
            self.assertEqual(store.schema_version(), 4)
        finally:
            store.close()

        # 坏备份 / 不存在的备份：拒绝且数据库不变
        bad = self.root / "bad_backup.db"
        bad.write_bytes(b"not a sqlite database")
        with self.assertRaises(MigrationError) as ctx:
            database.restore_database(bad, db)
        self.assertEqual(ctx.exception.reason, "restore_failed")
        with self.assertRaises(MigrationError):
            database.restore_database(self.root / "missing_dir", db)
        con = open_raw(db)
        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 4)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 7)
        con.close()

    def test_backup_now_and_restore_from_taskstore(self):
        db = self.root / "tasks.db"
        store = TaskStore(db)
        try:
            store.insert_task("D:/src/one.mp4", source_dir="D:/src", code="ONE-1")
            store.insert_task("D:/src/two.mp4", source_dir="D:/src", code="TWO-2")
            bdir = store.backup_now("unit_check")
            self.assertTrue(bdir.is_dir())
            self.assertIn("backup_unit_check_", bdir.name)
            manifest = json.loads((bdir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "ok")
            # 备份内容包含 WAL 中的提交数据（Backup API 一致性）
            bcon = open_raw(bdir / "tasks.db")
            self.assertEqual(bcon.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 2)
            bcon.close()
            # 修改当前库后从备份恢复
            store.insert_task("D:/src/three.mp4", code="THREE-3")
            self.assertEqual(len(store.list_tasks()), 3)
            store.restore_from(bdir)
            self.assertEqual(store.schema_version(), 4)
            self.assertEqual([t["code"] for t in store.list_tasks(order="id")], ["ONE-1", "TWO-2"])
            pre = [p for p in self.backup_dirs(db, "pre_restore")]
            self.assertEqual(len(pre), 1, "restore_from 应先生成 pre_restore 备份")
        finally:
            store.close()


class FailureInjectionTests(U1Base):
    def test_bad_sql_rolls_back_all_ddl_and_allows_restore_and_retry(self):
        db = build_legacy_db(self.root / "tasks.db")
        con = open_raw(db)
        before_snap = database.snapshot_tasks(con)
        con.close()
        bad_m2 = dataclasses.replace(
            M2, statements=M2.statements + ("CREATE TABLE broken (id INTEGER",))
        conn = database.connect(db)
        try:
            with self.assertRaises(MigrationError) as ctx:
                database.run_migrations(conn, db, migrations=(M1, bad_m2))
            err = ctx.exception
            self.assertEqual(err.version, 2)
            self.assertTrue(err.backup_dir)
            self.assertTrue(Path(err.backup_dir).is_dir())
            self.assertTrue(Path(err.backup_dir).name.startswith("pre_migration_v2_"))
            # M1 已提交；M2 全部回滚（DDL 也回滚）
            self.assertEqual(database.current_version(conn), 1)
            self.assertEqual(database._integrity_problems(conn), [])
            self.assertIsNone(conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='works'").fetchone())
            self.assertIsNone(conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='broken'").fetchone())
            self.assertEqual(
                [r["name"] for r in conn.execute("PRAGMA table_info(tasks)")],
                list(LEGACY_TASKS_COLUMNS),
            )
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(database.snapshot_tasks(conn)["tasks_hash"], before_snap["tasks_hash"])
        finally:
            conn.close()

        backup_dir = Path(err.backup_dir)
        result = json.loads((backup_dir / "migration_result.json").read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["version"], 2)
        self.assertEqual(result["reason"], "apply_failed")
        self.assertEqual(result["integrity_after_rollback"], "ok")

        # 从本次备份恢复（恢复前自动备份当前 v1 库）
        restored = self.root / "restored_from_failed.db"
        database.restore_database(backup_dir, restored, make_pre_restore_backup=False)
        rc = open_raw(restored)
        try:
            self.assertEqual(rc.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(rc.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(database.snapshot_tasks(rc)["tasks_hash"], before_snap["tasks_hash"])
            self.assertIsNone(rc.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='works'").fetchone())
        finally:
            rc.close()

        # 失败后原库可正常重试并成功
        store = TaskStore(db)
        try:
            self.assertEqual(store.schema_version(), 4)
            con = open_raw(db)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM works").fetchone()[0], 4)
            self.assertEqual(database.snapshot_tasks(con)["tasks_hash"], before_snap["tasks_hash"])
            con.close()
        finally:
            store.close()

    def test_data_step_exception_rolls_back(self):
        db = build_legacy_db(self.root / "tasks.db")
        con = open_raw(db)
        before_snap = database.snapshot_tasks(con)
        con.close()

        def boom(_conn):
            raise RuntimeError("模拟 data_step 失败")

        bad_m2 = dataclasses.replace(M2, data_step=boom)
        conn = database.connect(db)
        try:
            with self.assertRaises(MigrationError) as ctx:
                database.run_migrations(conn, db, migrations=(M1, bad_m2))
            self.assertEqual(ctx.exception.version, 2)
            self.assertEqual(database.current_version(conn), 1)
            self.assertIsNone(conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='works'").fetchone())
            self.assertEqual(
                [r["name"] for r in conn.execute("PRAGMA table_info(tasks)")],
                list(LEGACY_TASKS_COLUMNS),
                "ALTER TABLE tasks ADD COLUMN work_id 必须随事务回滚",
            )
            self.assertEqual(database.snapshot_tasks(conn)["tasks_hash"], before_snap["tasks_hash"])
        finally:
            conn.close()

    def test_verify_step_problem_rolls_back(self):
        db = build_legacy_db(self.root / "tasks.db")
        con = open_raw(db)
        before_snap = database.snapshot_tasks(con)
        con.close()
        bad_m2 = dataclasses.replace(M2, verify_step=lambda _c: ["模拟校验问题"])
        conn = database.connect(db)
        try:
            with self.assertRaises(MigrationError) as ctx:
                database.run_migrations(conn, db, migrations=(M1, bad_m2))
            self.assertEqual(ctx.exception.reason, "verify_failed")
            self.assertEqual(database.current_version(conn), 1)
            self.assertEqual(database._integrity_problems(conn), [])
            self.assertIsNone(conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='works'").fetchone())
            self.assertEqual(database.snapshot_tasks(conn)["tasks_hash"], before_snap["tasks_hash"])
        finally:
            conn.close()
        result_files = list((db.parent / "backups").glob("pre_migration_v2_*/migration_result.json"))
        self.assertEqual(len(result_files), 1)
        result = json.loads(result_files[0].read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "verify_failed")

    def test_backup_failure_aborts_migration_before_changes(self):
        db = build_legacy_db(self.root / "tasks.db")
        con = open_raw(db)
        before_snap = database.snapshot_tasks(con)
        con.close()
        conn = database.connect(db)
        try:
            with mock.patch.object(
                database, "backup_database",
                side_effect=MigrationError("模拟磁盘空间不足", reason="backup_failed"),
            ):
                with self.assertRaises(MigrationError) as ctx:
                    database.run_migrations(conn, db, migrations=(M1,))
            self.assertEqual(ctx.exception.reason, "backup_failed")
            self.assertEqual(database.current_version(conn), 0)
            self.assertIsNone(conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'").fetchone())
            self.assertEqual(database.snapshot_tasks(conn)["tasks_hash"], before_snap["tasks_hash"])
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 0)
        finally:
            conn.close()
        self.assertEqual(self.backup_dirs(db), [])

    def test_verify_detects_tasks_tampering(self):
        """verify_migrated_database 直接校验：篡改 tasks 旧列数据会被发现。"""
        db = build_legacy_db(self.root / "tasks.db")
        conn = database.connect(db)
        try:
            database.run_migrations(conn, db, migrations=(M1,))
            before = database.snapshot_tasks(conn)
            conn.execute("UPDATE tasks SET movie_title='被改写' WHERE id=1")
            conn.commit()
            problems = database.verify_migrated_database(conn, before, M1)
            joined = "；".join(problems)
            self.assertIn("tasks 旧列数据发生变化", joined)
            self.assertNotIn("user_version", joined)
        finally:
            conn.close()


class MigrationDefinitionTests(unittest.TestCase):
    def test_paths_backups_dir(self):
        self.assertEqual(paths.backups_dir(), paths.data_dir() / "backups")

    def test_migrations_are_ordered_and_checksummed(self):
        self.assertEqual([m.version for m in MIGRATIONS], [1, 2, 3, 4])
        self.assertEqual([m.name for m in MIGRATIONS], ["legacy_v0.7.0_baseline", "v0.8.0_core_entities", "v0.9.0_media_people_assets", "v0.9.5_operations_and_recovery"])
        for m in MIGRATIONS:
            self.assertTrue(m.needs_backup)
            self.assertTrue(m.checksum())
            self.assertEqual(len(m.checksum()), 64)
            # 每条语句必须是单条 SQL（sqlite3.execute 不接受 multi-statement）
            for stmt in m.statements:
                self.assertNotIn(";", stmt)
        self.assertTrue(any("schema_migrations" in s for s in M1.statements))


if __name__ == "__main__":
    unittest.main()
