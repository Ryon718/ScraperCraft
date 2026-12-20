# -*- coding: utf-8 -*-
"""v0.9.0 M3 迁移测试（C2：自动备份 + 校验 + 实际恢复演练 + 幂等 + 失败回滚）。"""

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

from emby_scraper import database  # noqa: E402
from emby_scraper.database import M1, M2, M3, MigrationError  # noqa: E402
from emby_scraper.taskstore import TaskStore  # noqa: E402
from tests.test_v08_migration import build_legacy_db, open_raw  # noqa: E402

V3_TABLES = ("image_assets", "people", "person_aliases", "person_external_ids",
             "person_merges", "work_people", "subtitles")
V3_MEDIA_COLUMNS = ("width", "height", "duration", "video_codec", "audio_codec",
                    "container", "bit_rate", "probe_json")


class V3Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="mdc_v09_m3_"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))

    def backup_dirs(self, db_path: Path, prefix: str = "pre_migration"):
        bdir = db_path.parent / "backups"
        if not bdir.is_dir():
            return []
        return sorted(p for p in bdir.iterdir() if p.is_dir() and p.name.startswith(prefix))

    def make_v2_db(self, name="tasks.db"):
        db = build_legacy_db(self.root / name)
        conn = database.connect(db)
        try:
            applied = database.run_migrations(conn, db, migrations=(M1, M2))
            self.assertEqual([int(v) for v in applied], [1, 2])
            self.assertEqual(database.current_version(conn), 2)
        finally:
            conn.close()
        return db

    def set_actors(self, db, work_id, actors):
        con = database.connect(db)
        try:
            con.execute("UPDATE works SET actors_json=? WHERE work_id=?",
                        (json.dumps(actors, ensure_ascii=False), work_id))
            con.commit()
        finally:
            con.close()


class M3ApplyTests(V3Base):
    def test_full_migration_creates_v3_backup_and_schema(self):
        db = build_legacy_db(self.root / "tasks.db")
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
                tables = {r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
                for name in V3_TABLES:
                    self.assertIn(name, tables)
                media_cols = {r[1] for r in con.execute("PRAGMA table_info(media_files)")}
                for col in V3_MEDIA_COLUMNS:
                    self.assertIn(col, media_cols)
                indexes = {r[1] for r in con.execute("PRAGMA index_list('image_assets')")}
                self.assertTrue({"idx_image_assets_work_role", "idx_image_assets_url"} <= indexes)
                # 旧数据保留
                self.assertEqual(con.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 7)
                self.assertEqual(con.execute("SELECT COUNT(*) FROM works").fetchone()[0], 4)
                self.assertEqual(con.execute("SELECT COUNT(*) FROM media_files").fetchone()[0], 7)
                self.assertEqual(database.snapshot_tasks(con)["tasks_hash"], before["tasks_hash"])
                self.assertEqual(
                    [r[0] for r in con.execute("SELECT version FROM schema_migrations ORDER BY version")],
                    [1, 2, 3, 4])
            finally:
                con.close()
        finally:
            store.close()

        v3_dirs = [p for p in self.backup_dirs(db) if "_v3_" in p.name]
        self.assertEqual(len(v3_dirs), 1, self.backup_dirs(db))
        v3_dir = v3_dirs[0]
        manifest = json.loads((v3_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["status"], "ok")
        self.assertEqual(manifest["version"], 3)
        self.assertEqual(manifest["integrity"], "ok")
        result = json.loads((v3_dir / "migration_result.json").read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["version"], 3)
        for check in ("integrity_check", "foreign_key_check", "schema_migrations",
                      "user_version", "objects", "backfill_references"):
            self.assertIn(check, result["checks"])
        # 备份本身是迁移前 v2 状态
        bcon = open_raw(v3_dir / "tasks.db")
        try:
            self.assertEqual(bcon.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertIsNone(bcon.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='people'").fetchone())
            self.assertEqual(bcon.execute("SELECT COUNT(*) FROM works").fetchone()[0], 4)
        finally:
            bcon.close()

    def test_v3_backup_restore_drill_and_remigrate(self):
        db = build_legacy_db(self.root / "tasks.db")
        store = TaskStore(db)
        store.close()
        con = open_raw(db)
        snap_before = database.snapshot_tasks(con)
        con.close()
        v3_dir = [p for p in self.backup_dirs(db) if "_v3_" in p.name][0]

        restored = self.root / "restored_v2.db"
        database.restore_database(v3_dir, restored, make_pre_restore_backup=False)
        rc = open_raw(restored)
        try:
            self.assertEqual(rc.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(rc.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual([r[0] for r in rc.execute("SELECT version FROM schema_migrations ORDER BY version")],
                             [1, 2])
            self.assertEqual(rc.execute("SELECT COUNT(*) FROM works").fetchone()[0], 4)
            self.assertIsNone(rc.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='people'").fetchone())
            self.assertEqual(database.snapshot_tasks(rc)["tasks_hash"], snap_before["tasks_hash"])
            media_cols = {r[1] for r in rc.execute("PRAGMA table_info(media_files)")}
            self.assertNotIn("probe_json", media_cols)
        finally:
            rc.close()

        # 恢复后的 v2 库再次迁移到 3 成功
        again = TaskStore(restored)
        try:
            self.assertEqual(again.schema_version(), 4)
            self.assertEqual(again._conn.execute("SELECT COUNT(*) FROM works").fetchone()[0], 4)
            self.assertEqual(again._conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 7)
            cols = {r[1] for r in again._conn.execute("PRAGMA table_info(media_files)")}
            self.assertIn("probe_json", cols)
        finally:
            again.close()


class M3BackfillTests(V3Base):
    def test_people_backfill_exact_name_and_no_similar_merge(self):
        db = self.make_v2_db()
        con = database.connect(db)
        try:
            works = [r["work_id"] for r in con.execute("SELECT work_id FROM works ORDER BY created_at, work_id")]
        finally:
            con.close()
        self.assertEqual(len(works), 4)
        self.set_actors(db, works[0], ["张伟", "李小龙", "张伟"])
        self.set_actors(db, works[1], ["张玮", "李小龙"])
        self.set_actors(db, works[2], ["张伟", "Bruce Lee"])
        self.set_actors(db, works[3], [])

        store = TaskStore(db)
        try:
            self.assertEqual(store.schema_version(), 4)
            con = open_raw(db)
            try:
                people = [dict(r) for r in con.execute("SELECT * FROM people ORDER BY name")]
                names = sorted(p["name"] for p in people)
                self.assertEqual(names, sorted(["张伟", "张玮", "李小龙", "Bruce Lee"]))
                by_name = {p["name"]: p["person_id"] for p in people}
                self.assertNotEqual(by_name["张伟"], by_name["张玮"], "相似姓名不能自动合并")
                wp = [dict(r) for r in con.execute(
                    "SELECT work_id, person_id, role, ord FROM work_people ORDER BY work_id, ord")]
                by_work = {}
                for r in wp:
                    by_work.setdefault(r["work_id"], []).append(r)
                w0 = by_work[works[0]]
                self.assertEqual([r["ord"] for r in w0], [0, 1])
                self.assertEqual({r["person_id"] for r in w0}, {by_name["张伟"], by_name["李小龙"]})
                # 重复演员名在同一作品内只保留一条
                self.assertEqual(sum(1 for r in w0 if r["person_id"] == by_name["张伟"]), 1)
                w2 = by_work[works[2]]
                self.assertEqual({r["person_id"] for r in w2}, {by_name["张伟"], by_name["Bruce Lee"]})
                self.assertNotIn(works[3], by_work)
                # 同一演员跨作品复用同一 person_id
                all_pids = {r["person_id"] for r in wp}
                self.assertEqual(len(all_pids), 4)
                rows = con.execute("SELECT COUNT(*) FROM works WHERE actors_json<>'[]'").fetchone()[0]
                self.assertEqual(rows, 3)
            finally:
                con.close()
        finally:
            store.close()

        v3_result = json.loads(
            ([p for p in self.backup_dirs(db) if "_v3_" in p.name][0] / "migration_result.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(v3_result["status"], "ok")
        stats = v3_result["stats"]
        self.assertEqual(stats["people_created"], 4)
        self.assertEqual(stats["work_people"], 6)
        self.assertEqual(stats["people_reused"], 2)

    def test_reopen_is_idempotent_no_duplicate_people_or_backups(self):
        db = self.make_v2_db()
        con = database.connect(db)
        try:
            wid = con.execute("SELECT work_id FROM works LIMIT 1").fetchone()[0]
        finally:
            con.close()
        self.set_actors(db, wid, ["演员甲", "演员乙"])
        first = TaskStore(db)
        first.close()
        backups_before = sorted(p.name for p in self.backup_dirs(db))
        con = open_raw(db)
        people_before = con.execute("SELECT COUNT(*) FROM people").fetchone()[0]
        wp_before = con.execute("SELECT COUNT(*) FROM work_people").fetchone()[0]
        con.close()

        second = TaskStore(db)
        try:
            self.assertEqual(second.schema_version(), 4)
            con = open_raw(db)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM people").fetchone()[0], people_before)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM work_people").fetchone()[0], wp_before)
            con.close()
        finally:
            second.close()
        self.assertEqual(sorted(p.name for p in self.backup_dirs(db)), backups_before)
        conn = database.connect(db)
        try:
            self.assertEqual(database.run_migrations(conn, db), [])
        finally:
            conn.close()


class M3SafetyTests(V3Base):
    def test_verify_m3_detects_missing_backfill_and_orphan_assets(self):
        db = self.make_v2_db()
        con = database.connect(db)
        try:
            wid = con.execute("SELECT work_id FROM works LIMIT 1").fetchone()[0]
            con.execute("UPDATE works SET actors_json=? WHERE work_id=?",
                        (json.dumps(["演员甲", "演员乙"], ensure_ascii=False), wid))
            con.commit()
        finally:
            con.close()
        store = TaskStore(db)
        try:
            conn = open_raw(db)
            try:
                self.assertEqual(database._verify_m3(conn), [])
                wp_count = conn.execute("SELECT COUNT(*) FROM work_people WHERE work_id=?", (wid,)).fetchone()[0]
                self.assertEqual(wp_count, 2)
                conn.execute("DELETE FROM work_people WHERE work_id=?", (wid,))
                conn.commit()
                problems = database._verify_m3(conn)
                self.assertTrue(any("回填不足" in p for p in problems), problems)
                conn.execute(
                    "INSERT INTO image_assets (asset_id, work_id, role, source_url, created_at) "
                    "VALUES ('a1', 'no-such-work', 'poster', 'https://x/1.jpg', '2026-01-01')")
                conn.commit()
                problems2 = database._verify_m3(conn)
                self.assertTrue(any("孤立 work_id" in p for p in problems2), problems2)
            finally:
                conn.close()
        finally:
            store.close()

    def test_m3_bad_sql_rolls_back_to_v2_and_allows_retry(self):
        db = self.make_v2_db()
        con = open_raw(db)
        before = database.snapshot_tasks(con)
        con.close()
        bad_m3 = dataclasses.replace(
            M3, statements=M3.statements + ("CREATE TABLE broken_m3 (id INTEGER",))
        conn = database.connect(db)
        try:
            with self.assertRaises(MigrationError) as ctx:
                database.run_migrations(conn, db, migrations=(M1, M2, bad_m3))
            err = ctx.exception
            self.assertEqual(err.version, 3)
            self.assertTrue(Path(err.backup_dir).name.startswith("pre_migration_v3_"))
            self.assertEqual(database.current_version(conn), 2)
            self.assertIsNone(conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='people'").fetchone())
            self.assertIsNone(conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='broken_m3'").fetchone())
            cols = {r[1] for r in conn.execute("PRAGMA table_info(media_files)")}
            self.assertNotIn("probe_json", cols, "ALTER TABLE 必须随事务回滚")
            self.assertEqual(database.snapshot_tasks(conn)["tasks_hash"], before["tasks_hash"])
            self.assertEqual(database.current_version(conn), 2)
        finally:
            conn.close()
        # 失败后重试成功
        store = TaskStore(db)
        try:
            self.assertEqual(store.schema_version(), 4)
            conn = open_raw(db)
            try:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(media_files)")}
                self.assertIn("probe_json", cols)
            finally:
                conn.close()
        finally:
            store.close()

    def test_m3_verify_step_failure_rolls_back(self):
        db = self.make_v2_db()
        con = open_raw(db)
        before = database.snapshot_tasks(con)
        con.close()
        bad_m3 = dataclasses.replace(M3, verify_step=lambda _c: ["模拟 M3 校验失败"])
        conn = database.connect(db)
        try:
            with self.assertRaises(MigrationError) as ctx:
                database.run_migrations(conn, db, migrations=(M1, M2, bad_m3))
            self.assertEqual(ctx.exception.reason, "verify_failed")
            self.assertEqual(database.current_version(conn), 2)
            self.assertIsNone(conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='people'").fetchone())
            self.assertEqual(database.snapshot_tasks(conn)["tasks_hash"], before["tasks_hash"])
        finally:
            conn.close()
        v3_dirs = [p for p in self.backup_dirs(db) if "_v3_" in p.name]
        self.assertEqual(len(v3_dirs), 1)
        result = json.loads((v3_dirs[0] / "migration_result.json").read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["reason"], "verify_failed")
        # 之后正常迁移仍可成功
        store = TaskStore(db)
        try:
            self.assertEqual(store.schema_version(), 4)
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
