# -*- coding: utf-8 -*-
"""SQLite 任务数据库（断点续刮 / 失败任务中心 / 任务历史）。

所有模块通过 TaskStore 读写任务；GUI、流水线、测试共用同一套状态定义。
初始化时先用独立连接执行 database.ensure_migrated（版本化迁移 + 自动备份 + 校验），
再用单连接 + 可重入锁读写（WAL + busy_timeout + 外键开启）。
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence

from .database import (
    backup_database,
    current_version,
    ensure_migrated,
    restore_database,
)
from .http_client import redact_secrets

# ------------------------------------------------------------------ 任务状态
STATUS_PENDING = "pending"        # 待处理
STATUS_SEARCHING = "searching"    # 搜索中
STATUS_CONFIRM = "confirm"        # 待确认（多个候选 / 不能确定唯一匹配）
STATUS_SCRAPING = "scraping"      # 刮削中（抓取元数据）
STATUS_MOVING = "moving"          # 整理中（写资源 / 移动）
STATUS_SUCCESS = "success"        # 已完成
STATUS_FAILED = "failed"          # 失败（技术性失败或无法整理）
STATUS_UNMATCHED = "unmatched"    # 未匹配（没有搜索结果）
STATUS_SKIPPED = "skipped"        # 已跳过

STATUS_LABELS: Dict[str, str] = {
    STATUS_PENDING: "待处理",
    STATUS_SEARCHING: "搜索中",
    STATUS_CONFIRM: "待确认",
    STATUS_SCRAPING: "刮削中",
    STATUS_MOVING: "整理中",
    STATUS_SUCCESS: "已完成",
    STATUS_FAILED: "失败",
    STATUS_UNMATCHED: "未匹配",
    STATUS_SKIPPED: "已跳过",
}

STATUS_COLORS: Dict[str, str] = {
    STATUS_PENDING: "#607d8b",
    STATUS_SEARCHING: "#1565c0",
    STATUS_SCRAPING: "#1565c0",
    STATUS_MOVING: "#1565c0",
    STATUS_CONFIRM: "#b26a00",
    STATUS_SUCCESS: "#1a7f37",
    STATUS_FAILED: "#c62828",
    STATUS_UNMATCHED: "#c62828",
    STATUS_SKIPPED: "#757575",
}

PROCESSING_STATUSES = (STATUS_SEARCHING, STATUS_SCRAPING, STATUS_MOVING)
ACTIVE_STATUSES = (STATUS_PENDING, STATUS_CONFIRM) + PROCESSING_STATUSES
# 失败任务中心展示的状态：技术失败、未匹配、以及需要人工确认的候选
FAILURE_STATUSES = (STATUS_FAILED, STATUS_UNMATCHED, STATUS_CONFIRM)

# ------------------------------------------------------------------ 失败原因分类
FAIL_NO_CODE = "无法识别番号"
FAIL_NO_RESULT = "没有搜索结果"
FAIL_AMBIGUOUS = "多个候选结果无法确定"
FAIL_NETWORK = "网络连接失败"
FAIL_IMAGE = "图片下载失败"
FAIL_NFO = "NFO 生成失败"
FAIL_MOVE = "文件移动失败"
FAIL_PARSE = "数据源解析失败"
# 额外细分（在 8 类基础上补充，便于用户判断）
FAIL_CONFLICT = "目标目录重名冲突"
FAIL_UNSUPPORTED_URL = "网址不受当前数据源支持"

FAILURE_REASONS = (
    FAIL_NO_CODE, FAIL_NO_RESULT, FAIL_AMBIGUOUS, FAIL_NETWORK,
    FAIL_IMAGE, FAIL_NFO, FAIL_MOVE, FAIL_PARSE,
    FAIL_CONFLICT, FAIL_UNSUPPORTED_URL,
)

_COLUMNS = (
    "video_path", "source_dir", "file_size", "file_mtime", "code", "query",
    "provider", "matched_id", "matched_url", "matched_title", "actor",
    "movie_title", "status", "stage", "failure_reason", "error_detail",
    "output_path", "moved", "attempts", "created_at", "updated_at",
    "work_id",
)


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


_SCHEMA = """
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
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_updated ON tasks(updated_at);
CREATE INDEX IF NOT EXISTS idx_tasks_actor ON tasks(actor, status);
"""


class TaskStore:
    """任务持久化存储。db_path 为 SQLite 文件路径。"""

    def __init__(self, path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # 先用独立连接执行版本化迁移（M1/M2 自动备份 + 校验），完成后再打开主连接
        ensure_migrated(self.path)
        # 单连接 + 可重入锁：GUI 线程与工作线程共用，避免 WAL 下频繁开关连接产生竞争
        self._lock = threading.RLock()
        self._conn = self._open_connection()
        self._init_schema()

    def _open_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.DatabaseError:
            pass
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def _init_schema(self) -> None:
        """兼容补齐旧库缺失的旧列（建表/迁移已由 database.ensure_migrated 负责）。"""
        with self._connect() as conn:
            existing = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)")}
            for col in _COLUMNS:
                if col not in existing:
                    default = "TEXT NOT NULL DEFAULT ''" if col not in (
                        "file_size", "file_mtime", "moved", "attempts"
                    ) else "REAL NOT NULL DEFAULT 0" if col == "file_mtime" else "INTEGER NOT NULL DEFAULT 0"
                    conn.execute("ALTER TABLE tasks ADD COLUMN %s %s" % (col, default))
            # 增量功能兼容补齐：影片属性表（CREATE IF NOT EXISTS，旧库可直接打开，
            # 不升级 schema 版本、不改动任何既有表/数据）。
            from .video_attributes import VIDEO_ATTRIBUTES_DDL, VIDEO_ATTRIBUTES_INDEX
            conn.execute(VIDEO_ATTRIBUTES_DDL)
            conn.execute(VIDEO_ATTRIBUTES_INDEX)
            # 幂等补列：合并仲裁报告（不改 schema_version，旧库可直接打开）
            works_cols = {row["name"] for row in conn.execute("PRAGMA table_info(works)")}
            if works_cols and "merge_report_json" not in works_cols:
                conn.execute("ALTER TABLE works ADD COLUMN merge_report_json TEXT NOT NULL DEFAULT ''")

    # ------------------------------------------------------------------ 迁移 / 备份
    def schema_version(self) -> int:
        """当前数据库已应用的迁移版本。"""
        with self._connect() as conn:
            return current_version(conn)

    def backup_now(self, reason: str = "manual") -> Path:
        """手动立即备份当前数据库（SQLite Backup API），返回备份目录。"""
        safe = "".join(ch for ch in str(reason) if ch.isalnum() or ch in "-_") or "manual"
        return backup_database(self.path, self.path.parent / "backups", label="backup_" + safe)

    def restore_from(self, backup_path) -> Path:
        """从备份恢复数据库（恢复前自动备份当前库），并重新打开主连接。"""
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass
            try:
                restored = restore_database(backup_path, self.path)
            finally:
                # 无论恢复成功与否都重新建立连接，避免留下已关闭的主连接
                self._conn = self._open_connection()
            self._init_schema()
            return restored

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    def __del__(self) -> None:  # pragma: no cover - 兜底释放文件句柄（Windows 临时目录清理需要）
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _row(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        return dict(row) if row is not None else None

    # ------------------------------------------------------------------ 基础读写
    def get(self, task_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            return self._row(conn.execute("SELECT * FROM tasks WHERE id = ?", (int(task_id),)).fetchone())

    def get_by_path(self, video_path: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            return self._row(conn.execute("SELECT * FROM tasks WHERE video_path = ?", (str(video_path),)).fetchone())

    def insert_task(self, video_path: str, source_dir: str = "", file_size: int = 0,
                    file_mtime: float = 0.0, code: str = "", query: str = "",
                    provider: str = "", status: str = STATUS_PENDING,
                    stage: str = "待处理") -> int:
        ts = now_text()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO tasks (video_path, source_dir, file_size, file_mtime, code, query, "
                "provider, status, stage, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (str(video_path), source_dir, int(file_size), float(file_mtime), code or "",
                 query or "", provider or "", status, stage, ts, ts),
            )
            return int(cur.lastrowid)

    def update_task(self, task_id: int, **fields: Any) -> None:
        clean = {k: v for k, v in fields.items() if k in _COLUMNS and k not in ("created_at",)}
        clean["updated_at"] = now_text()
        cols = ", ".join("%s = ?" % k for k in clean)
        params = list(clean.values()) + [int(task_id)]
        with self._connect() as conn:
            conn.execute("UPDATE tasks SET %s WHERE id = ?" % cols, params)

    def clear_tasks(self) -> int:
        """清空任务列表（仅删除 tasks 表记录，不删除任何媒体文件或其它表数据）。"""
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM tasks")
            return int(cur.rowcount or 0)

    def clear_failures(self, task_ids: Optional[Sequence[int]] = None) -> int:
        """清除失败 / 未匹配 / 待确认任务记录（仅删除 tasks 表记录，不删除媒体文件或其它表数据）。

        task_ids 为 None 时清除全部失败状态任务；传入列表时只清除其中仍处于失败状态的任务，
        已完成 / 跳过 / 处理中的任务即使 id 在列表中也不会被删除。清除后这些记录不再出现在
        任务中心与批量刮削任务列表（列表均读取 tasks 表）。
        """
        with self._connect() as conn:
            if task_ids is None:
                cur = conn.execute(
                    "DELETE FROM tasks WHERE status IN (?,?,?)", list(FAILURE_STATUSES))
                return int(cur.rowcount or 0)
            ids: List[int] = []
            seen = set()
            for item in task_ids:
                try:
                    value = int(item)
                except (TypeError, ValueError):
                    continue
                if value not in seen:
                    seen.add(value)
                    ids.append(value)
            if not ids:
                return 0
            removed = 0
            # 分块删除，避免 SQLite 单条语句变量数量上限
            for start in range(0, len(ids), 400):
                chunk = ids[start:start + 400]
                marks = ",".join("?" for _ in chunk)
                cur = conn.execute(
                    "DELETE FROM tasks WHERE status IN (?,?,?) AND id IN (%s)" % marks,
                    list(FAILURE_STATUSES) + chunk,
                )
                removed += int(cur.rowcount or 0)
            return removed

    def reset_for_processing(self, task_id: int, provider: str, code: str, query: str,
                             size: int, mtime: float) -> None:
        ts = now_text()
        with self._connect() as conn:
            conn.execute(
                "UPDATE tasks SET file_size=?, file_mtime=?, code=?, query=?, provider=?, "
                "matched_id='', matched_url='', matched_title='', actor='', movie_title='', "
                "status=?, stage=?, failure_reason='', error_detail='', output_path='', moved=0, "
                "updated_at=? WHERE id=?",
                (int(size), float(mtime), code or "", query or "", provider or "",
                 STATUS_PENDING, "待处理", ts, int(task_id)),
            )

    def recover_stale(self) -> int:
        """程序异常退出后遗留的“处理中”任务恢复为待处理。"""
        ts = now_text()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE tasks SET status=?, stage=?, updated_at=? WHERE status IN (?,?,?)",
                (STATUS_PENDING, "待处理（上次未完成）", ts,
                 STATUS_SEARCHING, STATUS_SCRAPING, STATUS_MOVING),
            )
            return int(cur.rowcount or 0)

    # ------------------------------------------------------------------ 查询
    def list_tasks(self, status: Optional[str] = None, failure_only: bool = False,
                   limit: int = 500, order: str = "updated_at DESC, id DESC") -> List[Dict[str, Any]]:
        sql = "SELECT * FROM tasks"
        params: List[Any] = []
        if failure_only:
            sql += " WHERE status IN (?,?,?)"
            params += list(FAILURE_STATUSES)
        elif status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY %s LIMIT ?" % order
        params.append(int(limit))
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def failure_tasks(self, limit: int = 500) -> List[Dict[str, Any]]:
        return self.list_tasks(failure_only=True, limit=limit)

    def failure_counts(self) -> Dict[str, int]:
        """失败任务按失败原因分组统计：{失败原因: 数量}（按数量降序）。空原因归为“未分类”。"""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT COALESCE(NULLIF(failure_reason, ''), '未分类') AS reason, COUNT(*) AS n "
                "FROM tasks WHERE status IN (?,?,?) GROUP BY reason ORDER BY n DESC, reason",
                FAILURE_STATUSES,
            ).fetchall()
            return {str(r["reason"]): int(r["n"]) for r in rows}

    def stats(self) -> Dict[str, int]:
        ts = now_text()[:10]
        counts: Dict[str, int] = {
            "total": 0, "pending": 0, "searching": 0, "scraping": 0, "moving": 0,
            "confirm": 0, "success": 0, "failed": 0, "unmatched": 0, "skipped": 0,
            "today_success": 0,
        }
        with self._connect() as conn:
            for row in conn.execute("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status"):
                key = str(row["status"])
                counts[key] = int(row["n"])
                counts["total"] += int(row["n"])
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM tasks WHERE status=? AND substr(updated_at,1,10)=?",
                (STATUS_SUCCESS, ts),
            ).fetchone()
            counts["today_success"] = int(row["n"]) if row else 0
        counts["processing"] = counts["searching"] + counts["scraping"] + counts["moving"]
        counts["waiting"] = counts["pending"] + counts["confirm"]
        counts["failed_total"] = counts["failed"] + counts["unmatched"]
        counts["need_attention"] = counts["failed"] + counts["unmatched"] + counts["confirm"]
        return counts

    def actors(self) -> List[Dict[str, Any]]:
        """已成功整理的影片按第一主演聚合。"""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT actor, COUNT(*) AS count, MAX(updated_at) AS latest "
                "FROM tasks WHERE status=? AND actor<>'' GROUP BY actor ORDER BY actor",
                (STATUS_SUCCESS,),
            ).fetchall()
            return [dict(r) for r in rows]

    def movies_by_actor(self, actor: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM tasks WHERE status=? AND actor=? ORDER BY movie_title, id",
                (STATUS_SUCCESS, actor),
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------ 通用 SQL 辅助（v0.8+）
    def execute(self, sql: str, params: tuple = ()) -> int:
        """执行写语句，返回 lastrowid（非 INSERT 时为 rowcount）。"""
        with self._connect() as conn:
            cur = conn.execute(sql, params)
            return int(cur.lastrowid if cur.lastrowid else cur.rowcount or 0)

    def executemany(self, sql: str, rows: List[tuple]) -> int:
        with self._connect() as conn:
            cur = conn.executemany(sql, list(rows or []))
            return int(cur.rowcount or 0)

    def query(self, sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def query_one(self, sql: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            return self._row(conn.execute(sql, params).fetchone())

    # ------------------------------------------------------------------ 数据源健康状态（provider_health）
    def record_provider_health(self, provider_key: str, ok: bool, error: str = "",
                               error_type: str = "", latency_ms: int = 0) -> None:
        """记录一次数据源请求结果；失败只影响健康状态，不抛异常给调用方。"""
        key = str(provider_key or "").strip()
        if not key:
            return
        ts = now_text()
        try:
            msg = str(error or "")
            msg = redact_secrets(msg)[:300]
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT consecutive_failures FROM provider_health WHERE provider_key=?",
                    (key,),
                ).fetchone()
                if ok:
                    conn.execute(
                        "INSERT INTO provider_health (provider_key, status, last_ok_at, last_error_at, "
                        "last_error, latency_ms, consecutive_failures, updated_at) "
                        "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(provider_key) DO UPDATE SET "
                        "status='ok', last_ok_at=excluded.last_ok_at, last_error='', "
                        "latency_ms=excluded.latency_ms, consecutive_failures=0, updated_at=excluded.updated_at",
                        (key, "ok", ts, "", "", int(latency_ms or 0), 0, ts),
                    )
                else:
                    failures = int(row["consecutive_failures"] or 0) + 1 if row else 1
                    conn.execute(
                        "INSERT INTO provider_health (provider_key, status, last_ok_at, last_error_at, "
                        "last_error, latency_ms, consecutive_failures, updated_at) "
                        "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(provider_key) DO UPDATE SET "
                        "status='error', last_error_at=excluded.last_error_at, "
                        "last_error=excluded.last_error, latency_ms=excluded.latency_ms, "
                        "consecutive_failures=excluded.consecutive_failures, updated_at=excluded.updated_at",
                        (key, "error", "", ts, msg, int(latency_ms or 0), failures, ts),
                    )
        except sqlite3.Error:
            pass

    def provider_health(self) -> Dict[str, Dict[str, Any]]:
        try:
            rows = self.query("SELECT * FROM provider_health")
        except sqlite3.Error:
            return {}
        return {str(r["provider_key"]): r for r in rows}

    # ------------------------------------------------------------------ 匹配决策记忆（match_decisions）
    def save_match_decision(self, file_key: str, provider: str, external_id: str, *,
                            work_id: str = "", score: float = 0.0, decision: str = "",
                            conflict: str = "", decided_by: str = "auto", note: str = "",
                            breakdown: Any = None, evidence_weight: int = 0,
                            missing_fields: Optional[List[str]] = None,
                            veto: bool = False) -> None:
        import json as _json
        ts = now_text()
        bj = _json.dumps(breakdown if breakdown is not None else {}, ensure_ascii=False)
        mf = ",".join(str(x) for x in (missing_fields or []))
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO match_decisions (file_key, work_id, provider, external_id, score, "
                "evidence_weight, missing_fields, veto, breakdown_json, decision, conflict, "
                "decided_by, note, decided_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(file_key, provider, external_id) DO UPDATE SET "
                "work_id=excluded.work_id, score=excluded.score, "
                "evidence_weight=excluded.evidence_weight, missing_fields=excluded.missing_fields, "
                "veto=excluded.veto, breakdown_json=excluded.breakdown_json, "
                "decision=excluded.decision, conflict=excluded.conflict, "
                "decided_by=excluded.decided_by, note=excluded.note, decided_at=excluded.decided_at",
                (str(file_key), str(work_id or ""), str(provider or ""), str(external_id or ""),
                 float(score or 0.0), int(evidence_weight or 0), mf, 1 if veto else 0, bj,
                 str(decision or ""), str(conflict or ""), str(decided_by or "auto"),
                 str(note or ""), ts),
            )

    def get_manual_decision(self, file_key: str, provider: str,
                            external_id: str) -> Optional[Dict[str, Any]]:
        """查询人工确认记录（只有 decided_by='manual' 才可用于跳过人工弹窗）。"""
        try:
            return self.query_one(
                "SELECT * FROM match_decisions WHERE file_key=? AND provider=? AND external_id=? "
                "AND decided_by='manual'",
                (str(file_key), str(provider or ""), str(external_id or "")),
            )
        except sqlite3.Error:
            return None

    def list_match_decisions(self, file_key: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
        try:
            if file_key:
                return self.query(
                    "SELECT * FROM match_decisions WHERE file_key=? ORDER BY decided_at DESC, id DESC LIMIT ?",
                    (str(file_key), int(limit)),
                )
            return self.query(
                "SELECT * FROM match_decisions ORDER BY decided_at DESC, id DESC LIMIT ?",
                (int(limit),),
            )
        except sqlite3.Error:
            return []
