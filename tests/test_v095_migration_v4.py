# -*- coding: utf-8 -*-
"""v0.9.5 M4 迁移测试（C2：自动备份 + 结构/数据校验 + 实际恢复演练 + 幂等 + 失败回滚）。"""

from __future__ import annotations

import dataclasses
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft import database  # noqa: E402
from scrapercraft.database import M1, M2, M3, M4, MigrationError  # noqa: E402
from scrapercraft.taskstore import TaskStore  # noqa: E402
from tests.test_v08_migration import build_legacy_db, open_raw  # noqa: E402

V4_TABLES = ("batches", "operation_logs", "recovery_runs")
V4_INDEXES = ("idx_ops_batch_seq", "idx_ops_task", "idx_ops_state")


class M4Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="mdc_v095_m4_"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))

    def backup_dirs(self, db_path: Path, prefix: str = "pre_migration"):
        bdir = db_path.parent / "backups"
        if not bdir.is_dir():
            return []
        return sorted(p for p in bdir.iterdir() if p.is_dir() and p.name.startswith(prefix))

    def make_v3_db(self, name="tasks.db"):
        db = build_legacy_db(self.root / name)
        conn = database.connect(db)
        try:
            applied = database.run_migrations(conn, db, migrations=(M1, M2, M3))
            self.assertEqual([int(v) for v in applied], [1, 2, 3])
            self.assertEqual(database.current_version(conn), 3)
        finally:
            conn.close()
        return db


class M4ApplyTests(M4Base):
    def test_v4_backup_verify_schema_and_restore_drill(self):
        db = self.make_v3_db()
        con = open_raw(db)
        before = database.snapshot_tasks(con)
        con.close()
        store = TaskStore(db)
        try:
            self.assertEqual(store.schema_version(), 4)
            con = open_raw(db)
            try:
                self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(con.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(
                    [r[0] for r in con.execute("SELECT version FROM schema_migrations ORDER BY version")],
                    [1, 2, 3, 4])
                tables = {r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
                for name in V4_TABLES:
                    self.assertIn(name, tables)
                indexes = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='index'")}
                for name in V4_INDEXES:
                    self.assertIn(name, indexes)
                self.assertEqual(con.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 7)
                self.assertEqual(con.execute("SELECT COUNT(*) FROM works").fetchone()[0], 4)
                self.assertEqual(database.snapshot_tasks(con)["tasks_hash"], before["tasks_hash"])
                self.assertEqual(con.execute("SELECT COUNT(*) FROM batches").fetchone()[0], 0)
            finally:
                con.close()
        finally:
            store.close()

        v4_dirs = [p for p in self.backup_dirs(db) if "_v4_" in p.name]
        self.assertEqual(len(v4_dirs), 1, self.backup_dirs(db))
        v4_dir = v4_dirs[0]
        manifest = json.loads((v4_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual((manifest["status"], manifest["version"], manifest["integrity"]), ("ok", 4, "ok"))
        result = json.loads((v4_dir / "migration_result.json").read_text(encoding="utf-8"))
        self.assertEqual((result["status"], result["version"]), ("ok", 4))
        for check in ("integrity_check", "foreign_key_check", "schema_migrations", "user_version",
                      "objects", "backfill_references"):
            self.assertIn(check, result["checks"])

        # 实际恢复演练：v4 备份是迁移前 v3 状态
        restored = self.root / "restored_v3.db"
        database.restore_database(v4_dir, restored, make_pre_restore_backup=False)
        rc = open_raw(restored)
        try:
            self.assertEqual(rc.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(rc.execute("PRAGMA user_version").fetchone()[0], 3)
            self.assertEqual([r[0] for r in rc.execute("SELECT version FROM schema_migrations ORDER BY version")],
                             [1, 2, 3])
            self.assertIsNone(rc.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='operation_logs'").fetchone())
            self.assertEqual(database.snapshot_tasks(rc)["tasks_hash"], before["tasks_hash"])
            self.assertEqual(rc.execute("SELECT COUNT(*) FROM people").fetchone()[0], 0)
        finally:
            rc.close()
        # 恢复的 v3 库可以再次迁移到 4
        again = TaskStore(restored)
        try:
            self.assertEqual(again.schema_version(), 4)
            cols = {r[1] for r in again._conn.execute("PRAGMA table_info(operation_logs)")}
            self.assertIn("fingerprint", cols)
        finally:
            again.close()

    def test_reopen_idempotent_and_no_duplicate_backups(self):
        db = self.make_v3_db()
        first = TaskStore(db)
        first.close()
        before = sorted(p.name for p in self.backup_dirs(db))
        second = TaskStore(db)
        try:
            self.assertEqual(second.schema_version(), 4)
            conn = database.connect(db)
            try:
                self.assertEqual(database.run_migrations(conn, db), [])
            finally:
                conn.close()
        finally:
            second.close()
        self.assertEqual(sorted(p.name for p in self.backup_dirs(db)), before)
        self.assertEqual(len([p for p in self.backup_dirs(db) if "_v4_" in p.name]), 1)


class M4SafetyTests(M4Base):
    def test_bad_sql_rolls_back_to_v3_and_retry_succeeds(self):
        db = self.make_v3_db()
        con = open_raw(db)
        before = database.snapshot_tasks(con)
        con.close()
        bad_m4 = dataclasses.replace(
            M4, statements=M4.statements + ("CREATE TABLE broken_m4 (id INTEGER",))
        conn = database.connect(db)
        try:
            with self.assertRaises(MigrationError) as ctx:
                database.run_migrations(conn, db, migrations=(M1, M2, M3, bad_m4))
            self.assertEqual(ctx.exception.version, 4)
            self.assertTrue(Path(ctx.exception.backup_dir).name.startswith("pre_migration_v4_"))
            self.assertEqual(database.current_version(conn), 3)
            self.assertIsNone(conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='batches'").fetchone())
            self.assertIsNone(conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='broken_m4'").fetchone())
            self.assertEqual(database.snapshot_tasks(conn)["tasks_hash"], before["tasks_hash"])
        finally:
            conn.close()
        store = TaskStore(db)
        try:
            self.assertEqual(store.schema_version(), 4)
        finally:
            store.close()

    def test_verify_m4_detects_schema_and_status_problems(self):
        db = self.make_v3_db()
        store = TaskStore(db)
        store.close()
        con = open_raw(db)
        try:
            self.assertEqual(database._verify_m4(con), [])
            con.execute("INSERT INTO batches (batch_id, kind, status, created_at) VALUES ('b1','scrape','bogus','2026-01-01')")
            con.commit()
            problems = database._verify_m4(con)
            self.assertTrue(any("非法 status" in p for p in problems), problems)
            con.execute("DELETE FROM batches WHERE batch_id='b1'")
            con.execute("DROP INDEX idx_ops_task")
            con.commit()
            problems2 = database._verify_m4(con)
            self.assertTrue(any("idx_ops_task" in p for p in problems2), problems2)
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main()
