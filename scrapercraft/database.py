# -*- coding: utf-8 -*-
"""SQLite 数据库迁移框架（v0.8.0 U1）。

职责：
- ``schema_migrations`` 版本登记与幂等执行；
- 每次迁移前使用 SQLite Backup API 自动备份（C2 强制，不提供关闭开关）；
- 逐条 SQL 执行 + 数据回填步骤 + 迁移后结构与数据校验；
- 显式事务：失败 ROLLBACK；数据库完整性受损时从本次备份自动恢复；
- ``restore_database`` 备份恢复（恢复前先备份当前库）。

只负责数据库层；不触碰视频文件，不删除任何旧表/旧字段。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .errors import MigrationError

APP_SCHEMA_VERSION = 4

# ------------------------------------------------------------------ v0.7.0 真实基线

LEGACY_TASKS_COLUMNS: Tuple[str, ...] = (
    "id", "video_path", "source_dir", "file_size", "file_mtime", "code", "query",
    "provider", "matched_id", "matched_url", "matched_title", "actor", "movie_title",
    "status", "stage", "failure_reason", "error_detail", "output_path", "moved",
    "attempts", "created_at", "updated_at",
)

LEGACY_TASKS_DDL = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    video_path TEXT NOT NULL UNIQUE,
    source_dir TEXT NOT NULL DEFAULT '',
    file_size INTEGER NOT NULL DEFAULT 0,
    file_mtime REAL NOT NULL DEFAULT 0,
    code TEXT NOT NULL DEFAULT '',
    query TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    matched_id TEXT NOT NULL DEFAULT '',
    matched_url TEXT NOT NULL DEFAULT '',
    matched_title TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    movie_title TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    stage TEXT NOT NULL DEFAULT '',
    failure_reason TEXT NOT NULL DEFAULT '',
    error_detail TEXT NOT NULL DEFAULT '',
    output_path TEXT NOT NULL DEFAULT '',
    moved INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
""".strip()

LEGACY_TASKS_INDEXES: Tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)",
    "CREATE INDEX IF NOT EXISTS idx_tasks_updated ON tasks(updated_at)",
    "CREATE INDEX IF NOT EXISTS idx_tasks_actor ON tasks(actor, status)",
)

# ------------------------------------------------------------------ 基础工具


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(str(path), "rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def connect(db_path) -> sqlite3.Connection:
    """统一连接参数：WAL + busy_timeout + 外键开启。"""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.DatabaseError:
        pass
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _integrity_problems(conn: sqlite3.Connection) -> List[str]:
    try:
        rows = [str(r[0]) for r in conn.execute("PRAGMA integrity_check").fetchall()]
    except sqlite3.Error as exc:
        return ["integrity_check 执行失败：%s" % exc]
    if rows != ["ok"]:
        return ["integrity_check 未通过：%s" % "; ".join(rows[:5])]
    return []


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (str(name),)
    ).fetchone()
    return row is not None


def _index_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (str(name),)
    ).fetchone()
    return row is not None


def _table_columns(conn: sqlite3.Connection, table: str) -> List[sqlite3.Row]:
    return list(conn.execute("PRAGMA table_info(%s)" % table))


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    return any(str(r["name"]) == column for r in _table_columns(conn, table))


def current_version(conn: sqlite3.Connection) -> int:
    """已应用的最高迁移版本；没有任何迁移记录时返回 0。"""
    if not _table_exists(conn, "schema_migrations"):
        return 0
    row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()
    return int(row[0]) if row else 0


def _applied_versions(conn: sqlite3.Connection) -> List[int]:
    if not _table_exists(conn, "schema_migrations"):
        return []
    return [int(r[0]) for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]


# ------------------------------------------------------------------ 迁移定义


@dataclass
class Migration:
    version: int
    name: str
    statements: Tuple[str, ...] = ()
    data_step: Optional[Callable[[sqlite3.Connection], Optional[Dict[str, Any]]]] = None
    verify_step: Optional[Callable[[sqlite3.Connection], List[str]]] = None
    # C2：所有迁移强制备份；该字段仅作声明，run_migrations 不会跳过备份
    needs_backup: bool = True
    # 迁移后必须存在的对象：("table", name) / ("index", name) / ("column", "table.column")
    objects: Tuple[Tuple[str, str], ...] = ()

    def checksum(self) -> str:
        blob = self.name + "\n" + "\n".join(self.statements)
        return _sha256_text(blob)


def _backfill_m2(conn: sqlite3.Connection) -> Dict[str, Any]:
    """M2 回填：works / work_external_ids / media_files / tasks.work_id（幂等）。

    - 同 (provider, matched_id) 的任务复用同一 work；
    - 无匹配信息（matched_id/matched_title/code 均为空）的任务不建 work，media_files.work_id=''；
    - 不修改旧列值，不删除任何任务；
    - 路径冲突时跳过第二条 media_files 并计数，不中止迁移。
    """
    now = now_text()
    stats: Dict[str, int] = {
        "works": 0, "external_ids": 0, "media_files": 0,
        "tasks_linked": 0, "skipped": 0, "existing": 0,
    }
    works_by_key: Dict[Tuple[str, str], str] = {}
    rows = list(conn.execute("SELECT * FROM tasks ORDER BY id"))
    for row in rows:
        item = dict(row)
        task_id = int(item["id"])
        if conn.execute("SELECT 1 FROM media_files WHERE task_id=? LIMIT 1", (task_id,)).fetchone():
            stats["existing"] += 1
            continue

        provider = str(item.get("provider") or "").strip()
        matched_id = str(item.get("matched_id") or "").strip()
        matched_title = str(item.get("matched_title") or "").strip()
        movie_title = str(item.get("movie_title") or "").strip()
        code = str(item.get("code") or "").strip()
        matched_url = str(item.get("matched_url") or "").strip()
        work_id = str(item.get("work_id") or "").strip()

        if not work_id and (matched_id or matched_title or code):
            key = (provider, matched_id) if matched_id else None
            if key and key in works_by_key:
                work_id = works_by_key[key]
            else:
                existing_work = None
                if key:
                    found = conn.execute(
                        "SELECT work_id FROM work_external_ids WHERE provider=? AND external_id=?",
                        key,
                    ).fetchone()
                    if found:
                        existing_work = str(found[0])
                if existing_work:
                    work_id = existing_work
                else:
                    work_id = uuid.uuid4().hex
                    conn.execute(
                        "INSERT INTO works (work_id, number, title, original_title, kind, year, "
                        "release_date, runtime, rating, plot, studio, publisher, series, "
                        "actors_json, directors_json, genres_json, countries_json, languages_json, "
                        "tags_json, created_at, updated_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (work_id, code, matched_title or movie_title, "", "movie", "", "", 0,
                         None, "", "", "", "", "[]", "[]", "[]", "[]", "[]", "[]", now, now),
                    )
                    stats["works"] += 1
                if key:
                    works_by_key[key] = work_id

            if matched_id:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO work_external_ids "
                    "(work_id, provider, external_id, url, is_primary, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (work_id, provider, matched_id, matched_url, 1, now),
                )
                if cur.rowcount:
                    stats["external_ids"] += 1
            conn.execute("UPDATE tasks SET work_id=? WHERE id=?", (work_id, task_id))
            stats["tasks_linked"] += 1

        status = str(item.get("status") or "")
        output_path = str(item.get("output_path") or "").strip()
        video_path = str(item.get("video_path") or "").strip()
        media_path = output_path if (status == "success" and output_path) else video_path
        if not media_path:
            stats["skipped"] += 1
            continue
        if conn.execute("SELECT 1 FROM media_files WHERE path=? LIMIT 1", (media_path,)).fetchone():
            stats["skipped"] += 1
            continue
        conn.execute(
            "INSERT INTO media_files (file_id, work_id, task_id, path, source_dir, size, mtime, "
            "fingerprint, role, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                uuid.uuid4().hex, work_id or None, task_id, media_path,
                str(item.get("source_dir") or ""), int(item.get("file_size") or 0),
                float(item.get("file_mtime") or 0.0), "", "primary",
                "active" if status == "success" else "task_only", now, now,
            ),
        )
        stats["media_files"] += 1
    return stats


# ------------------------------------------------------------------ M1 / M2 定义

M1_STATEMENTS: Tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS schema_migrations ("
    "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL, "
    "checksum TEXT NOT NULL DEFAULT '')",
    LEGACY_TASKS_DDL,
) + LEGACY_TASKS_INDEXES

M2_STATEMENTS: Tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS works ("
    "work_id TEXT PRIMARY KEY, number TEXT NOT NULL DEFAULT '', "
    "title TEXT NOT NULL DEFAULT '', original_title TEXT NOT NULL DEFAULT '', "
    "kind TEXT NOT NULL DEFAULT 'movie', year TEXT NOT NULL DEFAULT '', "
    "release_date TEXT NOT NULL DEFAULT '', runtime INTEGER NOT NULL DEFAULT 0, rating REAL, "
    "plot TEXT NOT NULL DEFAULT '', studio TEXT NOT NULL DEFAULT '', "
    "publisher TEXT NOT NULL DEFAULT '', series TEXT NOT NULL DEFAULT '', "
    "actors_json TEXT NOT NULL DEFAULT '[]', directors_json TEXT NOT NULL DEFAULT '[]', "
    "genres_json TEXT NOT NULL DEFAULT '[]', countries_json TEXT NOT NULL DEFAULT '[]', "
    "languages_json TEXT NOT NULL DEFAULT '[]', tags_json TEXT NOT NULL DEFAULT '[]', "
    "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_works_number ON works(number)",
    "CREATE INDEX IF NOT EXISTS idx_works_title ON works(title)",
    "CREATE TABLE IF NOT EXISTS work_aliases ("
    "work_id TEXT NOT NULL REFERENCES works(work_id) ON DELETE CASCADE, "
    "alias TEXT NOT NULL, PRIMARY KEY (work_id, alias))",
    "CREATE TABLE IF NOT EXISTS work_external_ids ("
    "work_id TEXT NOT NULL REFERENCES works(work_id) ON DELETE CASCADE, "
    "provider TEXT NOT NULL, external_id TEXT NOT NULL, url TEXT NOT NULL DEFAULT '', "
    "is_primary INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, "
    "PRIMARY KEY (provider, external_id))",
    "CREATE INDEX IF NOT EXISTS idx_work_ext_work ON work_external_ids(work_id)",
    "CREATE TABLE IF NOT EXISTS media_files ("
    "file_id TEXT PRIMARY KEY, "
    # NULL 表示尚未关联作品（与外键约束兼容；'' 会违反 REFERENCES works(work_id)）
    "work_id TEXT REFERENCES works(work_id) ON DELETE SET NULL, "
    "task_id INTEGER, path TEXT NOT NULL UNIQUE, source_dir TEXT NOT NULL DEFAULT '', "
    "size INTEGER NOT NULL DEFAULT 0, mtime REAL NOT NULL DEFAULT 0, "
    "fingerprint TEXT NOT NULL DEFAULT '', role TEXT NOT NULL DEFAULT 'primary', "
    "status TEXT NOT NULL DEFAULT 'active', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_media_work ON media_files(work_id)",
    "CREATE INDEX IF NOT EXISTS idx_media_task ON media_files(task_id)",
    "CREATE TABLE IF NOT EXISTS field_sources ("
    "work_id TEXT NOT NULL REFERENCES works(work_id) ON DELETE CASCADE, "
    "field TEXT NOT NULL, provider TEXT NOT NULL, value_json TEXT NOT NULL, "
    "priority INTEGER NOT NULL DEFAULT 0, fetched_at TEXT NOT NULL, "
    "PRIMARY KEY (work_id, field, provider))",
    "CREATE TABLE IF NOT EXISTS field_overrides ("
    "work_id TEXT NOT NULL REFERENCES works(work_id) ON DELETE CASCADE, "
    "field TEXT NOT NULL, value_json TEXT NOT NULL, locked INTEGER NOT NULL DEFAULT 1, "
    "note TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL, PRIMARY KEY (work_id, field))",
    "CREATE TABLE IF NOT EXISTS match_decisions ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, file_key TEXT NOT NULL, "
    "work_id TEXT NOT NULL DEFAULT '', provider TEXT NOT NULL DEFAULT '', "
    "external_id TEXT NOT NULL DEFAULT '', score REAL NOT NULL DEFAULT 0, "
    "evidence_weight INTEGER NOT NULL DEFAULT 0, missing_fields TEXT NOT NULL DEFAULT '', "
    "veto INTEGER NOT NULL DEFAULT 0, breakdown_json TEXT NOT NULL DEFAULT '{}', "
    "decision TEXT NOT NULL DEFAULT '', conflict TEXT NOT NULL DEFAULT '', "
    "decided_by TEXT NOT NULL DEFAULT 'auto', note TEXT NOT NULL DEFAULT '', "
    "decided_at TEXT NOT NULL, UNIQUE (file_key, provider, external_id))",
    "CREATE TABLE IF NOT EXISTS provider_health ("
    "provider_key TEXT PRIMARY KEY, status TEXT NOT NULL DEFAULT 'unknown', "
    "last_ok_at TEXT NOT NULL DEFAULT '', last_error_at TEXT NOT NULL DEFAULT '', "
    "last_error TEXT NOT NULL DEFAULT '', latency_ms INTEGER NOT NULL DEFAULT 0, "
    "consecutive_failures INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL)",
    "ALTER TABLE tasks ADD COLUMN work_id TEXT NOT NULL DEFAULT ''",
    "CREATE INDEX IF NOT EXISTS idx_tasks_work ON tasks(work_id)",
)

M1 = Migration(
    version=1,
    name="legacy_v0.7.0_baseline",
    statements=M1_STATEMENTS,
    objects=(
        ("table", "schema_migrations"),
        ("table", "tasks"),
        ("index", "idx_tasks_status"),
        ("index", "idx_tasks_updated"),
        ("index", "idx_tasks_actor"),
    ),
)

M2 = Migration(
    version=2,
    name="v0.8.0_core_entities",
    statements=M2_STATEMENTS,
    data_step=_backfill_m2,
    objects=(
        ("table", "works"),
        ("table", "work_aliases"),
        ("table", "work_external_ids"),
        ("table", "media_files"),
        ("table", "field_sources"),
        ("table", "field_overrides"),
        ("table", "match_decisions"),
        ("table", "provider_health"),
        ("index", "idx_works_number"),
        ("index", "idx_works_title"),
        ("index", "idx_work_ext_work"),
        ("index", "idx_media_work"),
        ("index", "idx_media_task"),
        ("index", "idx_tasks_work"),
        ("column", "tasks.work_id"),
    ),
)

M3_STATEMENTS: Tuple[str, ...] = (
    # 图片资产（v0.9.0）
    "CREATE TABLE IF NOT EXISTS image_assets ("
    "asset_id TEXT PRIMARY KEY, work_id TEXT NOT NULL DEFAULT '', role TEXT NOT NULL, "
    "provider TEXT NOT NULL DEFAULT '', source_url TEXT NOT NULL DEFAULT '', "
    "cache_path TEXT NOT NULL DEFAULT '', sha1 TEXT NOT NULL DEFAULT '', "
    "format TEXT NOT NULL DEFAULT '', width INTEGER NOT NULL DEFAULT 0, "
    "height INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'candidate', "
    "locked INTEGER NOT NULL DEFAULT 0, source_asset_id TEXT NOT NULL DEFAULT '', "
    "error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, selected_at TEXT NOT NULL DEFAULT '')",
    "CREATE INDEX IF NOT EXISTS idx_image_assets_work_role ON image_assets(work_id, role)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_image_assets_url ON image_assets(work_id, role, source_url) "
    "WHERE source_url <> ''",
    # 演员资料库（C5：仅精确匹配/别名/外部 ID，不按相似姓名自动合并）
    "CREATE TABLE IF NOT EXISTS people ("
    "person_id TEXT PRIMARY KEY, name TEXT NOT NULL, name_original TEXT NOT NULL DEFAULT '', "
    "avatar_asset_id TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'active', "
    "merged_into TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS person_aliases ("
    "person_id TEXT NOT NULL REFERENCES people(person_id) ON DELETE CASCADE, "
    "alias TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'manual', created_at TEXT NOT NULL, "
    "PRIMARY KEY (person_id, alias))",
    "CREATE INDEX IF NOT EXISTS idx_person_alias_alias ON person_aliases(alias)",
    "CREATE TABLE IF NOT EXISTS person_external_ids ("
    "person_id TEXT NOT NULL REFERENCES people(person_id) ON DELETE CASCADE, "
    "provider TEXT NOT NULL, external_id TEXT NOT NULL, url TEXT NOT NULL DEFAULT '', "
    "created_at TEXT NOT NULL, PRIMARY KEY (provider, external_id), "
    "UNIQUE (person_id, provider, external_id))",
    "CREATE INDEX IF NOT EXISTS idx_person_ext_person ON person_external_ids(person_id)",
    "CREATE TABLE IF NOT EXISTS person_merges ("
    "merge_id INTEGER PRIMARY KEY AUTOINCREMENT, target_person_id TEXT NOT NULL, "
    "source_person_id TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '', "
    "snapshot_json TEXT NOT NULL DEFAULT '{}', source_person_snapshot_json TEXT NOT NULL DEFAULT '{}', "
    "merged_by TEXT NOT NULL DEFAULT 'manual', merged_at TEXT NOT NULL, "
    "undone_at TEXT NOT NULL DEFAULT '', undone_by TEXT NOT NULL DEFAULT '')",
    "CREATE INDEX IF NOT EXISTS idx_person_merges_target ON person_merges(target_person_id)",
    "CREATE INDEX IF NOT EXISTS idx_person_merges_source ON person_merges(source_person_id)",
    "CREATE TABLE IF NOT EXISTS work_people ("
    "work_id TEXT NOT NULL REFERENCES works(work_id) ON DELETE CASCADE, "
    "person_id TEXT NOT NULL REFERENCES people(person_id) ON DELETE CASCADE, "
    "role TEXT NOT NULL DEFAULT 'actor', ord INTEGER NOT NULL DEFAULT 0, "
    "PRIMARY KEY (work_id, person_id, role))",
    "CREATE INDEX IF NOT EXISTS idx_work_people_person ON work_people(person_id, role, ord)",
    # 字幕关联
    "CREATE TABLE IF NOT EXISTS subtitles ("
    "subtitle_id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "file_id TEXT NOT NULL REFERENCES media_files(file_id) ON DELETE CASCADE, "
    "path TEXT NOT NULL UNIQUE, language TEXT NOT NULL DEFAULT '', "
    "format TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'sidecar', created_at TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_subtitles_file ON subtitles(file_id)",
    # 媒体信息列
    "ALTER TABLE media_files ADD COLUMN width INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE media_files ADD COLUMN height INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE media_files ADD COLUMN duration REAL NOT NULL DEFAULT 0",
    "ALTER TABLE media_files ADD COLUMN video_codec TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE media_files ADD COLUMN audio_codec TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE media_files ADD COLUMN container TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE media_files ADD COLUMN bit_rate INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE media_files ADD COLUMN probe_json TEXT NOT NULL DEFAULT ''",
)


def _backfill_m3(conn: sqlite3.Connection) -> Dict[str, Any]:
    """M3 回填：从 works.actors_json 精确创建 people 与 work_people（禁止相似名自动合并）。"""
    stats = {"people_created": 0, "people_reused": 0, "work_people": 0}
    if not _table_exists(conn, "works") or not _table_exists(conn, "people"):
        return stats
    now = now_text()
    persons: Dict[str, str] = {}  # casefold 精确名 -> person_id

    def load_person(name: str) -> str:
        key = " ".join(str(name or "").split()).casefold()
        if not key:
            return ""
        if key in persons:
            stats["people_reused"] += 1
            return persons[key]
        row = conn.execute(
            "SELECT person_id FROM people WHERE lower(trim(name))=? OR lower(trim(name_original))=? "
            "ORDER BY created_at, person_id LIMIT 1", (key, key),
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT person_id FROM person_aliases WHERE lower(trim(alias))=? ORDER BY person_id LIMIT 1",
                (key,),
            ).fetchone()
        if row is not None:
            pid = str(row[0])
            stats["people_reused"] += 1
        else:
            pid = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO people (person_id, name, name_original, avatar_asset_id, status, "
                "merged_into, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (pid, str(name).strip(), "", "", "active", "", now, now),
            )
            stats["people_created"] += 1
        persons[key] = pid
        return pid

    works = conn.execute("SELECT work_id, actors_json FROM works ORDER BY created_at, work_id").fetchall()
    for work in works:
        try:
            actors = json.loads(work["actors_json"] or "[]")
        except (TypeError, ValueError):
            actors = []
        if not isinstance(actors, list):
            actors = []
        seen_in_work = set()
        ord_idx = 0
        for actor in actors:
            name = str(actor or "").strip()
            if not name:
                continue
            key = " ".join(name.split()).casefold()
            if key in seen_in_work:
                continue
            seen_in_work.add(key)
            pid = load_person(name)
            if not pid:
                continue
            cur = conn.execute(
                "INSERT OR IGNORE INTO work_people (work_id, person_id, role, ord) VALUES (?,?,?,?)",
                (str(work["work_id"]), pid, "actor", ord_idx),
            )
            if cur.rowcount:
                stats["work_people"] += 1
            ord_idx += 1
    return stats


def _verify_m3(conn: sqlite3.Connection) -> List[str]:
    problems: List[str] = []
    if _table_exists(conn, "work_people") and _table_exists(conn, "people"):
        orphans = int(conn.execute(
            "SELECT COUNT(*) FROM work_people WHERE person_id NOT IN (SELECT person_id FROM people)"
        ).fetchone()[0])
        if orphans:
            problems.append("work_people 存在 %d 条孤立 person_id" % orphans)
    if _table_exists(conn, "works") and _table_exists(conn, "work_people"):
        for row in conn.execute("SELECT work_id, actors_json FROM works").fetchall():
            try:
                actors = json.loads(row["actors_json"] or "[]")
            except (TypeError, ValueError):
                actors = []
            if not isinstance(actors, list):
                actors = []
            distinct = []
            seen = set()
            for a in actors:
                text = str(a or "").strip()
                key = " ".join(text.split()).casefold()
                if key and key not in seen:
                    seen.add(key)
                    distinct.append(text)
            n = int(conn.execute(
                "SELECT COUNT(*) FROM work_people WHERE work_id=? AND role='actor'",
                (str(row["work_id"]),),
            ).fetchone()[0])
            if n < len(distinct):
                problems.append("work_people 回填不足：%s（%d < %d）" % (row["work_id"], n, len(distinct)))
    if _table_exists(conn, "image_assets"):
        orphan_img = int(conn.execute(
            "SELECT COUNT(*) FROM image_assets WHERE work_id<>'' AND work_id NOT IN (SELECT work_id FROM works)"
        ).fetchone()[0])
        if orphan_img:
            problems.append("image_assets 存在 %d 条孤立 work_id" % orphan_img)
    return problems


M3 = Migration(
    version=3,
    name="v0.9.0_media_people_assets",
    statements=M3_STATEMENTS,
    data_step=_backfill_m3,
    verify_step=_verify_m3,
    objects=(
        ("table", "image_assets"),
        ("table", "people"),
        ("table", "person_aliases"),
        ("table", "person_external_ids"),
        ("table", "person_merges"),
        ("table", "work_people"),
        ("table", "subtitles"),
        ("index", "idx_image_assets_work_role"),
        ("index", "idx_image_assets_url"),
        ("index", "idx_person_alias_alias"),
        ("index", "idx_person_ext_person"),
        ("index", "idx_person_merges_target"),
        ("index", "idx_person_merges_source"),
        ("index", "idx_work_people_person"),
        ("index", "idx_subtitles_file"),
        ("column", "media_files.width"),
        ("column", "media_files.height"),
        ("column", "media_files.duration"),
        ("column", "media_files.video_codec"),
        ("column", "media_files.audio_codec"),
        ("column", "media_files.container"),
        ("column", "media_files.bit_rate"),
        ("column", "media_files.probe_json"),
    ),
)

M4_STATEMENTS: Tuple[str, ...] = (
    # v0.9.5：操作审计、批次恢复与撤销
    "CREATE TABLE IF NOT EXISTS batches ("
    "batch_id TEXT PRIMARY KEY, kind TEXT NOT NULL, "
    "status TEXT NOT NULL DEFAULT 'running', output_root TEXT NOT NULL DEFAULT '', "
    "options_json TEXT NOT NULL DEFAULT '{}', summary_json TEXT NOT NULL DEFAULT '{}', "
    "created_at TEXT NOT NULL, finished_at TEXT NOT NULL DEFAULT '')",
    "CREATE TABLE IF NOT EXISTS operation_logs ("
    "op_id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id TEXT NOT NULL DEFAULT '', task_id INTEGER, "
    "work_id TEXT NOT NULL DEFAULT '', seq INTEGER NOT NULL DEFAULT 0, action TEXT NOT NULL, "
    "src TEXT NOT NULL DEFAULT '', dst TEXT NOT NULL DEFAULT '', size INTEGER NOT NULL DEFAULT 0, "
    "mtime REAL NOT NULL DEFAULT 0, fingerprint TEXT NOT NULL DEFAULT '', "
    "sha1_full TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'planned', "
    "detail TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_ops_batch_seq ON operation_logs(batch_id, seq)",
    "CREATE INDEX IF NOT EXISTS idx_ops_task ON operation_logs(task_id)",
    "CREATE INDEX IF NOT EXISTS idx_ops_state ON operation_logs(state)",
    "CREATE TABLE IF NOT EXISTS recovery_runs ("
    "run_id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL, "
    "finished_at TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '', "
    "detail TEXT NOT NULL DEFAULT '')",
)


def _verify_m4(conn: sqlite3.Connection) -> List[str]:
    problems: List[str] = []
    required = {
        "batches": ("batch_id", "kind", "status", "output_root", "options_json",
                    "summary_json", "created_at", "finished_at"),
        "operation_logs": ("op_id", "batch_id", "task_id", "work_id", "seq", "action", "src",
                           "dst", "size", "mtime", "fingerprint", "sha1_full", "state",
                           "detail", "created_at", "updated_at"),
        "recovery_runs": ("run_id", "started_at", "finished_at", "result", "detail"),
    }
    for table, cols in required.items():
        if not _table_exists(conn, table):
            continue
        actual = {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)}
        missing = [c for c in cols if c not in actual]
        if missing:
            problems.append("%s 缺少列：%s" % (table, ", ".join(missing)))
    if _table_exists(conn, "operation_logs"):
        for idx in ("idx_ops_batch_seq", "idx_ops_task", "idx_ops_state"):
            row = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name=?", (idx,)).fetchone()
            if row is None:
                problems.append("operation_logs 缺少索引：%s" % idx)
    if _table_exists(conn, "batches"):
        bad = int(conn.execute(
            "SELECT COUNT(*) FROM batches WHERE status NOT IN ('running','finished','failed',"
            "'needs_review','interrupted')").fetchone()[0])
        if bad:
            problems.append("batches 存在 %d 条非法 status" % bad)
    return problems


M4 = Migration(
    version=4,
    name="v0.9.5_operations_and_recovery",
    statements=M4_STATEMENTS,
    data_step=None,
    verify_step=_verify_m4,
    objects=(
        ("table", "batches"),
        ("table", "operation_logs"),
        ("table", "recovery_runs"),
        ("index", "idx_ops_batch_seq"),
        ("index", "idx_ops_task"),
        ("index", "idx_ops_state"),
    ),
)

MIGRATIONS: Tuple[Migration, ...] = (M1, M2, M3, M4)


# ------------------------------------------------------------------ 备份与恢复


def _copy_bytes(src: Path, dst: Path) -> None:
    with open(str(src), "rb") as fin, open(str(dst), "wb") as fout:
        while True:
            chunk = fin.read(1024 * 1024)
            if not chunk:
                break
            fout.write(chunk)


def _unique_backup_dir(backups_dir: Path, prefix: str) -> Path:
    base = backups_dir / ("%s_%s" % (prefix, _stamp()))
    if not base.exists():
        return base
    for i in range(1, 1000):
        cand = Path(str(base) + "_%d" % i)
        if not cand.exists():
            return cand
    raise MigrationError("无法生成唯一备份目录：%s" % base, reason="backup_failed")


def backup_database(
    db_path,
    backups_dir=None,
    *,
    version: Optional[int] = None,
    label: str = "pre_migration",
    verify_integrity: bool = True,
) -> Path:
    """用 SQLite Backup API 生成一致性备份，返回备份目录。

    目录结构：``<backups_dir>/<label>_v<N>_<stamp>/tasks.db``，
    附带 ``config.json``（存在时）与 ``manifest.json``。
    任何失败都抛 ``MigrationError``，调用方据此中止迁移且不修改数据库。
    """
    source = Path(db_path)
    if not source.is_file():
        raise MigrationError("数据库文件不存在，无法备份：%s" % source,
                             version=version, reason="backup_failed")
    target_root = Path(backups_dir) if backups_dir else source.parent / "backups"
    prefix = "%s_v%d" % (label, int(version)) if version is not None else label
    backup_dir = _unique_backup_dir(target_root, prefix)
    try:
        backup_dir.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        raise MigrationError("创建备份目录失败：%s" % exc, version=version,
                             reason="backup_failed") from exc
    backup_db = backup_dir / "tasks.db"
    src_conn = None
    dst_conn = None
    try:
        src_conn = sqlite3.connect(str(source), timeout=30.0)
        dst_conn = sqlite3.connect(str(backup_db))
        src_conn.backup(dst_conn)
        dst_conn.commit()
        if verify_integrity:
            rows = [str(r[0]) for r in dst_conn.execute("PRAGMA integrity_check").fetchall()]
            if rows != ["ok"]:
                raise MigrationError(
                    "备份文件完整性校验失败：%s" % "; ".join(rows[:5]),
                    version=version, reason="backup_failed", backup_dir=backup_dir,
                )
        sqlite_version = sqlite3.sqlite_version
    except MigrationError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise MigrationError("SQLite Backup 备份失败：%s" % exc, version=version,
                             reason="backup_failed", backup_dir=backup_dir) from exc
    finally:
        for conn in (dst_conn, src_conn):
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    config_copied = ""
    cfg = source.resolve().parent.parent / "config.json"
    try:
        if cfg.is_file():
            dst_cfg = backup_dir / "config.json"
            _copy_bytes(cfg, dst_cfg)
            config_copied = dst_cfg.name
    except OSError as exc:
        try:
            (backup_dir / "manifest.json").write_text(
                json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass
        raise MigrationError("备份 config.json 失败：%s" % exc, version=version,
                             reason="backup_failed", backup_dir=backup_dir) from exc

    files: Dict[str, Any] = {}
    for fname in ("tasks.db", "config.json"):
        fpath = backup_dir / fname
        if fpath.is_file():
            files[fname] = {"size": fpath.stat().st_size, "sha256": _sha256_file(fpath)}
    manifest = {
        "status": "ok",
        "created_at": now_text(),
        "label": label,
        "version": version,
        "source_db": str(source),
        "backup_db": str(backup_db),
        "sqlite_version": sqlite_version,
        "integrity": "ok" if verify_integrity else "skipped",
        "files": files,
    }
    try:
        (backup_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:
        raise MigrationError("写入备份清单失败：%s" % exc, version=version,
                             reason="backup_failed", backup_dir=backup_dir) from exc
    return backup_dir


def _resolve_backup_db(backup_path) -> Path:
    p = Path(backup_path)
    if p.is_dir():
        p = p / "tasks.db"
    return p


def restore_database(backup_path, db_path, *, pre_restore_backup_dir=None,
                     make_pre_restore_backup: bool = True) -> Path:
    """把备份恢复到 ``db_path``（先备份当前库，再执行恢复与完整性校验）。

    ``backup_path`` 可以是备份目录（含 tasks.db）或 tasks.db 文件。
    返回恢复后的数据库路径。失败抛 ``MigrationError``。
    """
    backup_db = _resolve_backup_db(backup_path)
    target = Path(db_path)
    if not backup_db.is_file():
        raise MigrationError("备份数据库不存在：%s" % backup_db, reason="restore_failed")

    # 校验备份本身可读且完整
    chk = None
    try:
        chk = sqlite3.connect("file:%s?mode=ro" % backup_db.as_posix(), uri=True)
        rows = [str(r[0]) for r in chk.execute("PRAGMA integrity_check").fetchall()]
    except sqlite3.Error as exc:
        raise MigrationError("备份数据库无法读取：%s" % exc, reason="restore_failed") from exc
    finally:
        if chk is not None:
            chk.close()
    if rows != ["ok"]:
        raise MigrationError("备份数据库完整性校验失败：%s" % "; ".join(rows[:5]),
                             reason="restore_failed")

    target.parent.mkdir(parents=True, exist_ok=True)
    pre_dir: Optional[Path] = None
    if make_pre_restore_backup and target.is_file() and target.stat().st_size > 0:
        backups_dir = Path(pre_restore_backup_dir) if pre_restore_backup_dir else target.parent / "backups"
        try:
            # 当前库可能已损坏，这里只做字节级一致拷贝前先尝试 Backup API（不校验完整性）
            pre_dir = backup_database(target, backups_dir, label="pre_restore",
                                      verify_integrity=False)
        except MigrationError as exc:
            raise MigrationError("恢复前备份当前数据库失败，已中止：%s" % exc,
                                 reason="restore_failed") from exc

    src_conn = None
    dst_conn = None
    try:
        src_conn = sqlite3.connect(str(backup_db), timeout=30.0)
        dst_conn = sqlite3.connect(str(target), timeout=30.0)
        src_conn.backup(dst_conn)
        dst_conn.commit()
    except Exception as exc:  # noqa: BLE001
        # 恢复失败：若已有恢复前备份，尝试写回
        if pre_dir is not None and (pre_dir / "tasks.db").is_file():
            try:
                for conn in (dst_conn, src_conn):
                    if conn is not None:
                        try:
                            conn.close()
                        except sqlite3.Error:
                            pass
                src_conn = sqlite3.connect(str(pre_dir / "tasks.db"), timeout=30.0)
                dst_conn = sqlite3.connect(str(target), timeout=30.0)
                src_conn.backup(dst_conn)
                dst_conn.commit()
            except Exception:  # noqa: BLE001
                pass
        raise MigrationError("恢复数据库失败：%s" % exc, reason="restore_failed",
                             backup_dir=pre_dir) from exc
    finally:
        for conn in (dst_conn, src_conn):
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass

    verify = None
    try:
        verify = connect(target)
        problems = _integrity_problems(verify)
        if not problems:
            fk_rows = verify.execute("PRAGMA foreign_key_check").fetchall()
            if fk_rows:
                problems.append("foreign_key_check 未通过：%d 行" % len(fk_rows))
    except sqlite3.Error as exc:
        problems = ["恢复后打开失败：%s" % exc]
    finally:
        if verify is not None:
            verify.close()
    if problems:
        raise MigrationError("恢复后校验失败：%s" % "；".join(problems),
                             reason="restore_failed", backup_dir=pre_dir)
    return target


# ------------------------------------------------------------------ 快照与校验


def snapshot_tasks(conn: sqlite3.Connection) -> Dict[str, Any]:
    """记录 tasks 旧列结构、行数与旧列数据哈希（迁移前后比对基线）。"""
    snap: Dict[str, Any] = {
        "tables": [],
        "tasks_columns": [],
        "tasks_count": 0,
        "tasks_hash": _sha256_text("[]"),
    }
    try:
        snap["tables"] = sorted(
            str(r[0]) for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        )
    except sqlite3.Error:
        return snap
    if not _table_exists(conn, "tasks"):
        return snap
    cols = _table_columns(conn, "tasks")
    snap["tasks_columns"] = [
        [str(r["name"]), str(r["type"]), int(r["notnull"]), r["dflt_value"], int(r["pk"])]
        for r in cols
    ]
    names = [str(r["name"]) for r in cols]
    legacy_here = [c for c in LEGACY_TASKS_COLUMNS if c in names]
    rows = conn.execute(
        "SELECT %s FROM tasks ORDER BY id" % ", ".join(legacy_here)
    ).fetchall()
    snap["tasks_count"] = len(rows)
    canonical = json.dumps(
        [[row[c] for c in legacy_here] for row in rows],
        ensure_ascii=False, separators=(",", ":"), default=str,
    )
    snap["tasks_hash"] = _sha256_text(canonical)
    return snap


def _tasks_hash(conn: sqlite3.Connection) -> str:
    names = [str(r["name"]) for r in _table_columns(conn, "tasks")]
    legacy_here = [c for c in LEGACY_TASKS_COLUMNS if c in names]
    if not legacy_here:
        return _sha256_text("[]")
    rows = conn.execute(
        "SELECT %s FROM tasks ORDER BY id" % ", ".join(legacy_here)
    ).fetchall()
    canonical = json.dumps(
        [[row[c] for c in legacy_here] for row in rows],
        ensure_ascii=False, separators=(",", ":"), default=str,
    )
    return _sha256_text(canonical)


def verify_migrated_database(
    conn: sqlite3.Connection,
    before_snapshot: Dict[str, Any],
    migration: Migration,
    *,
    stats: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """迁移后结构与数据校验；返回问题列表（空表示通过）。"""
    problems: List[str] = []
    problems.extend(_integrity_problems(conn))

    try:
        fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_rows:
            problems.append("foreign_key_check 未通过：%d 行" % len(fk_rows))
    except sqlite3.Error as exc:
        problems.append("foreign_key_check 执行失败：%s" % exc)

    try:
        if int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) != 1:
            problems.append("PRAGMA foreign_keys 未开启")
    except (sqlite3.Error, TypeError, IndexError) as exc:
        problems.append("读取 foreign_keys 失败：%s" % exc)

    # schema_migrations 版本连续且包含目标版本
    if not _table_exists(conn, "schema_migrations"):
        problems.append("缺少 schema_migrations 表")
    else:
        versions = _applied_versions(conn)
        expected = list(range(1, int(migration.version) + 1))
        if versions != expected:
            problems.append("schema_migrations 版本不一致：%s != %s" % (versions, expected))
        row = conn.execute(
            "SELECT name, checksum FROM schema_migrations WHERE version=?",
            (int(migration.version),),
        ).fetchone()
        if row is None:
            problems.append("schema_migrations 缺少版本 %d" % migration.version)
        elif str(row["name"]) != migration.name:
            problems.append("schema_migrations 版本 %d 名称不一致" % migration.version)

    try:
        uv = int(conn.execute("PRAGMA user_version").fetchone()[0])
    except (sqlite3.Error, TypeError, IndexError):
        uv = -1
    if uv != int(migration.version):
        problems.append("PRAGMA user_version=%s，期望 %d" % (uv, migration.version))

    # 迁移声明的对象必须存在
    for kind, name in migration.objects:
        if kind == "table" and not _table_exists(conn, name):
            problems.append("缺少表：%s" % name)
        elif kind == "index" and not _index_exists(conn, name):
            problems.append("缺少索引：%s" % name)
        elif kind == "column":
            table, _, column = str(name).partition(".")
            if not _table_exists(conn, table) or not _column_exists(conn, table, column):
                problems.append("缺少列：%s" % name)

    # tasks 旧列保持原定义（不删除、不改类型/约束）
    if not _table_exists(conn, "tasks"):
        problems.append("缺少 tasks 表")
    else:
        after_cols = {
            str(r["name"]): [str(r["name"]), str(r["type"]), int(r["notnull"]),
                             r["dflt_value"], int(r["pk"])]
            for r in _table_columns(conn, "tasks")
        }
        for col in before_snapshot.get("tasks_columns", []):
            cname = col[0]
            if cname not in after_cols:
                problems.append("tasks 旧列被删除：%s" % cname)
            elif after_cols[cname] != list(col):
                problems.append("tasks 旧列定义被修改：%s" % cname)
        count_now = int(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])
        if count_now != int(before_snapshot.get("tasks_count", 0)):
            problems.append(
                "tasks 行数变化：%d -> %d" % (int(before_snapshot.get("tasks_count", 0)), count_now)
            )
        if _tasks_hash(conn) != before_snapshot.get("tasks_hash"):
            problems.append("tasks 旧列数据发生变化")

    # 回填一致性
    if stats:
        if "media_files" in stats:
            n = int(conn.execute("SELECT COUNT(*) FROM media_files WHERE task_id IS NOT NULL").fetchone()[0])
            if n < int(stats.get("media_files") or 0):
                problems.append("media_files 回填数量不符：%d < %d" % (n, int(stats["media_files"])))
        if _table_exists(conn, "works") and _table_exists(conn, "media_files"):
            orphan = int(conn.execute(
                "SELECT COUNT(*) FROM media_files WHERE work_id IS NOT NULL AND work_id<>'' "
                "AND work_id NOT IN (SELECT work_id FROM works)"
            ).fetchone()[0])
            if orphan:
                problems.append("media_files 存在 %d 条孤立 work_id" % orphan)
        if _table_exists(conn, "works") and _table_exists(conn, "work_external_ids"):
            orphan = int(conn.execute(
                "SELECT COUNT(*) FROM work_external_ids WHERE work_id NOT IN (SELECT work_id FROM works)"
            ).fetchone()[0])
            if orphan:
                problems.append("work_external_ids 存在 %d 条孤立 work_id" % orphan)

    if migration.verify_step is not None:
        try:
            extra = migration.verify_step(conn)
        except Exception as exc:  # noqa: BLE001
            problems.append("verify_step 执行失败：%s" % exc)
        else:
            if extra:
                problems.extend(str(x) for x in extra)

    return problems


# ------------------------------------------------------------------ 迁移执行


def _write_result(backup_dir: Optional[Path], payload: Dict[str, Any]) -> None:
    if backup_dir is None:
        return
    try:
        (Path(backup_dir) / "migration_result.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        pass


def _apply_migration(
    conn: sqlite3.Connection,
    db_path: Path,
    backups_dir: Optional[Path],
    migration: Migration,
) -> Dict[str, Any]:
    started = time.time()
    # C2：每一次迁移（含 M1）执行前必须使用 SQLite Backup API 自动备份
    try:
        backup_dir = backup_database(
            db_path, backups_dir, version=migration.version, label="pre_migration"
        )
    except MigrationError as exc:
        raise MigrationError(
            "迁移 v%d 前自动备份失败，已中止（数据库未改动）：%s" % (migration.version, exc),
            version=migration.version, reason="backup_failed",
        ) from exc

    before = snapshot_tasks(conn)
    stats: Dict[str, Any] = {}
    try:
        conn.execute("BEGIN IMMEDIATE")
        for stmt in migration.statements:
            try:
                conn.execute(stmt)
            except sqlite3.OperationalError as exc:
                # 重复执行幂等：列已存在视为已应用
                if "duplicate column name" in str(exc).lower():
                    continue
                raise
        if migration.data_step is not None:
            result = migration.data_step(conn)
            stats = dict(result or {})
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at, checksum) VALUES (?,?,?,?)",
            (int(migration.version), migration.name, now_text(), migration.checksum()),
        )
        conn.execute("PRAGMA user_version = %d" % int(migration.version))
        problems = verify_migrated_database(conn, before, migration, stats=stats)
        if problems:
            raise MigrationError(
                "迁移 v%d 后校验失败：%s" % (migration.version, "；".join(problems)),
                version=migration.version, reason="verify_failed", backup_dir=backup_dir,
            )
        conn.execute("COMMIT")
    except Exception as exc:  # noqa: BLE001
        rollback_error = ""
        try:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
        except sqlite3.Error as rexc:
            rollback_error = str(rexc)
        integrity_after = _integrity_problems(conn)
        restored = False
        restore_note = ""
        if integrity_after:
            # 数据库完整性异常：自动从本次迁移前备份恢复
            try:
                restore_database(backup_dir, db_path, make_pre_restore_backup=False)
                restored = True
                restore_note = "已从备份恢复：%s" % backup_dir
            except Exception as rexc:  # noqa: BLE001
                restore_note = "从备份恢复失败：%s（备份位于 %s）" % (rexc, backup_dir)
        reason = exc.reason if isinstance(exc, MigrationError) else "apply_failed"
        payload = {
            "status": "failed",
            "version": migration.version,
            "name": migration.name,
            "reason": reason,
            "error": str(exc),
            "rollback_error": rollback_error,
            "integrity_after_rollback": "ok" if not integrity_after else "；".join(integrity_after),
            "restored_from_backup": restored,
            "restore_note": restore_note,
            "backup_dir": str(backup_dir),
            "elapsed_ms": int((time.time() - started) * 1000),
            "finished_at": now_text(),
        }
        _write_result(backup_dir, payload)
        if isinstance(exc, MigrationError):
            if not exc.backup_dir:
                exc.backup_dir = str(backup_dir)
            raise
        raise MigrationError(
            "迁移 v%d 失败并已回滚：%s" % (migration.version, exc),
            version=migration.version, reason=reason, backup_dir=backup_dir,
        ) from exc

    elapsed_ms = int((time.time() - started) * 1000)
    payload = {
        "status": "ok",
        "version": migration.version,
        "name": migration.name,
        "backup_dir": str(backup_dir),
        "checksum": migration.checksum(),
        "stats": stats,
        "integrity": "ok",
        "foreign_key_check": "ok",
        "tasks_snapshot": {
            "count": before.get("tasks_count", 0),
            "hash": before.get("tasks_hash", ""),
        },
        "checks": [
            "integrity_check",
            "foreign_key_check",
            "schema_migrations",
            "user_version",
            "objects",
            "legacy_tasks_columns",
            "legacy_tasks_rows",
            "backfill_references",
        ],
        "elapsed_ms": elapsed_ms,
        "finished_at": now_text(),
    }
    _write_result(backup_dir, payload)
    return stats


def run_migrations(
    conn: sqlite3.Connection,
    db_path=None,
    backups_dir=None,
    *,
    migrations: Optional[Sequence[Migration]] = None,
) -> List[int]:
    """在 ``conn`` 上执行尚未应用的迁移，返回本次实际应用的版本列表。

    - 每个版本：先自动备份 -> 快照 -> ``BEGIN IMMEDIATE`` -> 逐条 SQL -> data_step ->
      登记 schema_migrations + user_version -> 迁移后校验 -> ``COMMIT``；
    - 任何异常：ROLLBACK（数据库损坏时自动从本次备份恢复），抛 ``MigrationError``。
    """
    plan = tuple(MIGRATIONS if migrations is None else migrations)
    if db_path is None:
        row = conn.execute("PRAGMA database_list").fetchone()
        file_value = str(row[2]) if row is not None and len(row) > 2 else ""
        if not file_value:
            raise MigrationError("run_migrations 需要文件型数据库", reason="invalid_db")
        db_path = file_value
    db_file = Path(db_path)
    db_file.parent.mkdir(parents=True, exist_ok=True)

    if conn.in_transaction:
        conn.commit()
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    old_isolation = conn.isolation_level
    conn.isolation_level = None  # 显式事务控制
    try:
        applied = set(_applied_versions(conn))
        executed: List[int] = []
        for migration in sorted(plan, key=lambda m: int(m.version)):
            if int(migration.version) in applied:
                continue
            _apply_migration(conn, db_file, backups_dir, migration)
            applied.add(int(migration.version))
            executed.append(int(migration.version))
        return executed
    finally:
        try:
            conn.isolation_level = old_isolation
        except sqlite3.Error:
            pass


def ensure_migrated(db_path, backups_dir=None, *,
                    migrations: Optional[Sequence[Migration]] = None) -> int:
    """打开独立连接执行迁移并关闭，返回迁移后的版本号（幂等）。"""
    db_file = Path(db_path)
    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(db_file)
    try:
        run_migrations(conn, db_file, backups_dir, migrations=migrations)
        return current_version(conn)
    finally:
        try:
            conn.close()
        except sqlite3.Error:
            pass

