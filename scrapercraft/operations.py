# -*- coding: utf-8 -*-
"""操作审计日志、批次恢复状态机与批次撤销（v0.9.5 / M4）。

- `OperationJournal`：批次（batches）/ 操作（operation_logs）/ 恢复记录（recovery_runs）；
  写入顺序固定为“先写 planned 并提交 → 执行 → 写 done/failed”，崩溃后以未完成记录恢复；
- `recover_interrupted_operations`：启动时处理未 finished 批次（保留任何可能是唯一副本的文件）；
- `undo_batch`：只对完整性/修改状态全部校验通过的批次执行撤销；任何不确定一律 blocked，
  **不存在 force=True**；支持 dry_run 与 only_ready。
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import organizer
from .taskstore import STATUS_PENDING

UNDO_BLOCKED_PREFIX = "blocked_"


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _jdump(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return "{}"


def _norm(path: Any) -> str:
    text = str(path or "").strip()
    if not text:
        return ""
    try:
        return os.path.normcase(os.path.normpath(os.path.abspath(text)))
    except (OSError, ValueError):
        return os.path.normcase(os.path.normpath(text))


def _is_link(path: Path) -> bool:
    try:
        return os.path.islink(str(path))
    except OSError:
        return False


def _sha1_full(path: Path) -> str:
    h = hashlib.sha1()
    with open(str(path), "rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _mtime_close(a: float, b: float, tolerance: float = 2.0) -> bool:
    return abs(float(a) - float(b)) <= float(tolerance)


def _unlink_asset(path: Path) -> None:
    """撤销时删除已通过完整性校验的本次批次资源文件（绝不对视频调用）。"""
    target = Path(path)
    if target.suffix.lower() in (".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".ts", ".m4v", ".rmvb", ".webm"):
        raise ValueError("拒绝删除视频文件：%s" % target.name)
    target.unlink()


def prune_backups(backups_root: Any, keep: int = 10) -> int:
    """仅清理 backups 目录下自身的 backup_* / pre_migration_* 旧备份，保留最近 keep 份。"""
    root = Path(str(backups_root or ""))
    if not str(root) or not root.is_dir():
        return 0
    try:
        keep_n = max(1, int(keep))
    except (TypeError, ValueError):
        keep_n = 10
    candidates: List[Path] = []
    try:
        for p in root.iterdir():
            if p.is_dir() and (p.name.startswith("backup_") or p.name.startswith("pre_migration_")):
                candidates.append(p)
    except OSError:
        return 0
    candidates.sort(key=lambda p: (p.stat().st_mtime if p.exists() else 0.0, p.name))
    removed = 0
    for p in candidates[:-keep_n] if len(candidates) > keep_n else []:
        try:
            if organizer._safe_cleanup_target(p, None, ""):
                removed += 1
        except Exception:  # noqa: BLE001
            continue
    return removed


class OperationJournal:
    def __init__(self, store: Any) -> None:
        self.store = store

    # ------------------------------------------------------------------ 批次
    def new_batch(self, kind: str, output_root: str = "", options: Optional[Dict[str, Any]] = None) -> str:
        import uuid
        batch_id = uuid.uuid4().hex
        now = _now()
        with self.store._connect() as conn:  # noqa: SLF001
            conn.execute(
                "INSERT INTO batches (batch_id, kind, status, output_root, options_json, "
                "summary_json, created_at, finished_at) VALUES (?,?,?,?,?,?,?,?)",
                (batch_id, str(kind or "scrape"), "running", str(output_root or ""),
                 _jdump(options or {}), "{}", now, ""),
            )
        return batch_id

    def finish_batch(self, batch_id: str, status: str = "finished",
                     summary: Optional[Dict[str, Any]] = None) -> None:
        now = _now()
        with self.store._connect() as conn:  # noqa: SLF001
            if summary is not None:
                conn.execute(
                    "UPDATE batches SET status=?, summary_json=?, finished_at=? WHERE batch_id=?",
                    (str(status or "finished"), _jdump(summary), now, str(batch_id)),
                )
            else:
                conn.execute(
                    "UPDATE batches SET status=?, finished_at=? WHERE batch_id=?",
                    (str(status or "finished"), now, str(batch_id)),
                )

    def get_batch(self, batch_id: str) -> Optional[Dict[str, Any]]:
        return self.store.query_one("SELECT * FROM batches WHERE batch_id=?", (str(batch_id),))

    def list_batches(self, limit: int = 50) -> List[Dict[str, Any]]:
        return self.store.query(
            "SELECT * FROM batches ORDER BY created_at DESC, batch_id DESC LIMIT ?", (int(limit),))

    # ------------------------------------------------------------------ 操作记录
    def begin_op(self, batch_id: str, task_id: Optional[int] = None, work_id: str = "",
                 action: str = "", *, src: str = "", dst: str = "", size: int = 0,
                 mtime: float = 0.0, fingerprint: str = "", sha1_full: str = "",
                 detail: str = "") -> int:
        now = _now()
        with self.store._connect() as conn:  # noqa: SLF001
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS n FROM operation_logs WHERE batch_id=?",
                (str(batch_id),),
            ).fetchone()
            seq = int(row["n"] if row is not None else 0) + 1
            cur = conn.execute(
                "INSERT INTO operation_logs (batch_id, task_id, work_id, seq, action, src, dst, "
                "size, mtime, fingerprint, sha1_full, state, detail, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (str(batch_id), task_id, str(work_id or ""), seq, str(action or ""),
                 str(src or ""), str(dst or ""), int(size or 0), float(mtime or 0.0),
                 str(fingerprint or ""), str(sha1_full or ""), "planned", str(detail or ""),
                 now, now),
            )
            return int(cur.lastrowid)

    def finish_op(self, op_id: int, state: str = "done", detail: str = "", *,
                  src: Optional[str] = None, dst: Optional[str] = None,
                  size: Optional[int] = None, mtime: Optional[float] = None,
                  fingerprint: Optional[str] = None, sha1_full: Optional[str] = None) -> None:
        sets = ["state=?", "detail=?", "updated_at=?"]
        params: List[Any] = [str(state or "done"), str(detail or ""), _now()]
        for name, value in (("src", src), ("dst", dst), ("size", size), ("mtime", mtime),
                            ("fingerprint", fingerprint), ("sha1_full", sha1_full)):
            if value is not None:
                sets.append("%s=?" % name)
                params.append(value)
        params.append(int(op_id))
        with self.store._connect() as conn:  # noqa: SLF001
            conn.execute("UPDATE operation_logs SET %s WHERE op_id=?" % ", ".join(sets), params)

    def list_ops(self, batch_id: Optional[str] = None, task_id: Optional[int] = None,
                 action: Optional[str] = None, state: Optional[str] = None,
                 limit: int = 1000) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM operation_logs WHERE 1=1"
        params: List[Any] = []
        if batch_id is not None:
            sql += " AND batch_id=?"
            params.append(str(batch_id))
        if task_id is not None:
            sql += " AND task_id=?"
            params.append(int(task_id))
        if action:
            sql += " AND action=?"
            params.append(str(action))
        if state:
            sql += " AND state=?"
            params.append(str(state))
        sql += " ORDER BY op_id ASC LIMIT ?"
        params.append(int(limit))
        return self.store.query(sql, tuple(params))

    def record_recovery(self, started_at: str, result: str, detail: Any) -> int:
        now = _now()
        with self.store._connect() as conn:  # noqa: SLF001
            cur = conn.execute(
                "INSERT INTO recovery_runs (started_at, finished_at, result, detail) VALUES (?,?,?,?)",
                (str(started_at or now), now, str(result or ""), _jdump(detail)),
            )
            return int(cur.lastrowid)

    def list_recoveries(self, limit: int = 20) -> List[Dict[str, Any]]:
        return self.store.query(
            "SELECT * FROM recovery_runs ORDER BY run_id DESC LIMIT ?", (int(limit),))


# ---------------------------------------------------------------------- 恢复状态机
def _reset_task_pending(store: Any, task_id: Any) -> None:
    if task_id is None:
        return
    try:
        store.update_task(int(task_id), status=STATUS_PENDING, stage="恢复为待处理")
    except Exception:  # noqa: BLE001
        pass


def _stats_ok(path: Path, size: int, fingerprint: str) -> bool:
    try:
        if not path.is_file():
            return False
        if size and int(path.stat().st_size) != int(size):
            return False
        if fingerprint and organizer._file_fingerprint(path) != str(fingerprint):
            return False
        return True
    except OSError:
        return False


def _recover_move_op(journal: OperationJournal, op: Dict[str, Any]) -> str:
    src = Path(str(op.get("src") or ""))
    dst = Path(str(op.get("dst") or ""))
    if not str(src) or not str(dst):
        journal.finish_op(op["op_id"], "needs_review", "移动记录缺少 src/dst，保留现状待人工处理")
        return "needs_review"
    size = int(op.get("size") or 0)
    fp = str(op.get("fingerprint") or "")
    part = dst.with_name(dst.name + ".part")
    src_exists, dst_exists = src.is_file(), dst.is_file()
    closed = False
    tmp_discarded = False

    def discard_part() -> None:
        nonlocal closed, tmp_discarded
        if closed:
            return
        try:
            if part.exists() and part.is_file():
                part.unlink()
                tmp_discarded = True
        except OSError:
            pass
        closed = True

    try:
        if src_exists and not dst_exists:
            if part.exists():
                discard_part()
            journal.finish_op(
                op["op_id"], "rolled_back",
                "源文件仍在、目标不存在：视为未移动%s" % ("（已清理 .part）" if tmp_discarded else ""))
            _reset_task_pending(journal.store, op.get("task_id"))
            return "rolled_back"
        if src_exists and dst_exists:
            src_ok, dst_ok = _stats_ok(src, size, fp), _stats_ok(dst, size, fp)
            detail = "源与目标均存在（%s），已保留双份，需人工确认" % (
                "均校验有效" if src_ok and dst_ok else "校验状态不一致")
            journal.finish_op(op["op_id"], "needs_review", detail)
            return "needs_review"
        if not src.exists() and dst_exists:
            if _stats_ok(dst, size, fp):
                journal.finish_op(op["op_id"], "done", "移动已完成，仅日志未收尾（目标保留）")
                return "done"
            journal.finish_op(op["op_id"], "needs_review",
                              "目标存在但校验失败且源不存在：唯一副本可能损坏，保留文件待人工处理")
            return "needs_review"
        if part.exists():
            journal.finish_op(op["op_id"], "needs_review",
                              "仅存在未完成分片 .part，保留待人工处理")
            if src_exists:
                _reset_task_pending(journal.store, op.get("task_id"))
            return "needs_review"
        journal.finish_op(op["op_id"], "failed", "源与目标均不存在")
        _reset_task_pending(journal.store, op.get("task_id"))
        return "failed"
    except Exception as exc:  # noqa: BLE001
        journal.finish_op(op["op_id"], "needs_review", "恢复检查异常，保留现状：%s" % exc)
        return "needs_review"


def _recover_minor_op(journal: OperationJournal, op: Dict[str, Any]) -> str:
    action = str(op.get("action") or "")
    dst = Path(str(op.get("dst") or ""))
    if action in ("mkdir_target", "stage_create") and str(dst) and dst.is_dir():
        try:
            if action == "stage_create":
                cleaned = organizer._safe_cleanup_target(dst, None, "")
            else:
                actor_dir = dst.parent
                out_root = actor_dir.parent if actor_dir.name else None
                cleaned = organizer._safe_cleanup_target(dst, out_root if out_root else None,
                                                         actor_dir.name if out_root else "")
        except Exception:  # noqa: BLE001
            cleaned = False
        if cleaned:
            journal.finish_op(op["op_id"], "rolled_back",
                              "未完成 %s：已安全清理本次新建目录（无视频）" % action)
            _reset_task_pending(journal.store, op.get("task_id"))
            return "rolled_back"
        journal.finish_op(op["op_id"], "needs_review",
                          "未完成 %s：目录含视频或无法安全清理，已保留待人工处理" % action)
        return "needs_review"
    journal.finish_op(op["op_id"], "interrupted", "未完成 %s：保留现状，未自动删除" % action)
    return "interrupted"


def _cleanup_old_stages(max_age: float) -> List[str]:
    removed: List[str] = []
    temp_root = Path(tempfile.gettempdir())
    try:
        candidates = sorted(temp_root.glob("emby_stage_*"))
    except OSError:
        return removed
    now = time.time()
    for path in candidates:
        try:
            if not path.is_dir() or _is_link(path):
                continue
            if now - float(path.stat().st_mtime) < float(max_age):
                continue
            if organizer._safe_remove_staging(path):
                removed.append(str(path))
        except OSError:
            continue
    return removed


def recover_interrupted_operations(store: Any, journal: Optional[OperationJournal] = None,
                                   cleanup_stages: bool = True,
                                   stage_max_age: float = 24 * 3600) -> Dict[str, Any]:
    """启动恢复：处理未 finished 批次与超过 24h 的 emby_stage_* 目录（无视频才清理）。"""
    journal = journal or OperationJournal(store)
    started = _now()
    summary: Dict[str, Any] = {
        "batches": [], "moves": [], "minor": [], "stages_removed": [],
        "counts": {"rolled_back": 0, "done": 0, "needs_review": 0, "failed": 0,
                   "interrupted": 0},
    }
    running = store.query(
        "SELECT * FROM batches WHERE status='running' ORDER BY created_at DESC, batch_id DESC")
    for batch in running:
        batch_id = str(batch["batch_id"])
        ops = journal.list_ops(batch_id)
        planned = [op for op in ops if str(op.get("state") or "") == "planned"]
        results: List[str] = []
        for op in planned:
            action = str(op.get("action") or "")
            if action == "move_video":
                state = _recover_move_op(journal, op)
                summary["moves"].append({"batch_id": batch_id, "op_id": op["op_id"],
                                         "task_id": op.get("task_id"), "state": state,
                                         "src": op.get("src"), "dst": op.get("dst")})
            elif action == "restore_backup":
                journal.finish_op(op["op_id"], "needs_review",
                                  "未完成 restore_backup：保留 backup 与 target 待人工处理")
                state = "needs_review"
                summary["minor"].append({"batch_id": batch_id, "op_id": op["op_id"],
                                         "action": action, "state": state})
            elif action in ("move_asset", "asset_write", "verify_target"):
                journal.finish_op(op["op_id"], "interrupted",
                                  "未完成 %s：保留现状，未自动删除" % action)
                state = "interrupted"
                summary["minor"].append({"batch_id": batch_id, "op_id": op["op_id"],
                                         "action": action, "state": state})
            else:
                state = _recover_minor_op(journal, op)
                summary["minor"].append({"batch_id": batch_id, "op_id": op["op_id"],
                                         "action": action, "state": state})
            results.append(state)
            if state in summary["counts"]:
                summary["counts"][state] += 1
        still_open = [op for op in journal.list_ops(batch_id) if op.get("state") == "planned"]
        has_review = any(op.get("state") == "needs_review" for op in journal.list_ops(batch_id))
        if still_open:
            new_status = "interrupted"
        elif has_review:
            new_status = "needs_review"
        else:
            new_status = "interrupted"
        try:
            current_summary = json.loads(batch.get("summary_json") or "{}")
            if not isinstance(current_summary, dict):
                current_summary = {}
        except (TypeError, ValueError):
            current_summary = {}
        current_summary["recovery"] = {
            "at": _now(), "states": results, "has_needs_review": has_review,
        }
        journal.finish_batch(batch_id, status=new_status, summary=current_summary)
        summary["batches"].append({"batch_id": batch_id, "new_status": new_status,
                                   "planned_ops": len(planned), "results": results})
    if cleanup_stages:
        summary["stages_removed"] = _cleanup_old_stages(stage_max_age)
    has_review = bool(summary["counts"]["needs_review"])
    overall = "needs_review" if has_review else "ok"
    detail = {"batches": summary["batches"], "moves": summary["moves"],
              "minor": summary["minor"], "stages_removed": summary["stages_removed"],
              "counts": summary["counts"]}
    summary["run_id"] = journal.record_recovery(started, overall, detail)
    summary["result"] = overall
    summary["started_at"] = started
    return summary


# ---------------------------------------------------------------------- 批次撤销
def _task_check(store: Any, journal: OperationJournal, batch_id: str,
                move_op: Dict[str, Any], ops: List[Dict[str, Any]]) -> Dict[str, Any]:
    """逐文件前置校验：完整性 + 修改状态 + 源占用 + 未登记文件 + 符号链接。"""
    dst = Path(str(move_op.get("dst") or ""))
    src = Path(str(move_op.get("src") or ""))
    target_dir = dst.parent
    reasons: List[str] = []
    asset_ops: List[Dict[str, Any]] = []
    for op in ops:
        if str(op.get("action") or "") != "asset_write" or str(op.get("state") or "") != "done":
            continue
        apath = Path(str(op.get("dst") or ""))
        if _norm(apath.parent) == _norm(target_dir):
            asset_ops.append(op)

    if _is_link(src) or _is_link(dst) or _is_link(target_dir):
        reasons.append("blocked_uncertain: 路径包含符号链接/重解析点，拒绝处理")

    # 1) 目标视频完整性
    if not dst.is_file():
        reasons.append("blocked_modified: 目标视频不存在")
    else:
        try:
            st = dst.stat()
            if int(st.st_size) != int(move_op.get("size") or 0):
                reasons.append("blocked_modified: 目标视频大小与日志不一致（%d != %d）"
                               % (st.st_size, int(move_op.get("size") or 0)))
            elif not _mtime_close(st.st_mtime, float(move_op.get("mtime") or 0.0)):
                reasons.append("blocked_modified: 目标视频 mtime 与日志不一致")
            elif str(move_op.get("fingerprint") or "") and \
                    organizer._file_fingerprint(dst) != str(move_op.get("fingerprint")):
                reasons.append("blocked_modified: 目标视频指纹与日志不一致（可能被替换/修改）")
            elif str(move_op.get("sha1_full") or "") and _sha1_full(dst) != str(move_op.get("sha1_full")):
                reasons.append("blocked_modified: 目标视频全量 SHA1 与日志不一致")
        except OSError as exc:
            reasons.append("blocked_modified: 无法读取目标视频：%s" % exc)

    # 2) 资源文件完整性
    for op in asset_ops:
        apath = Path(str(op.get("dst") or ""))
        if _is_link(apath) or not apath.is_file():
            reasons.append("blocked_asset_modified: 资源文件缺失或不可读（%s）" % apath.name)
            continue
        try:
            st = apath.stat()
            if int(st.st_size) != int(op.get("size") or 0):
                reasons.append("blocked_asset_modified: 资源文件大小变化（%s）" % apath.name)
            elif not _mtime_close(st.st_mtime, float(op.get("mtime") or 0.0)):
                reasons.append("blocked_asset_modified: 资源文件 mtime 变化（%s）" % apath.name)
            elif str(op.get("fingerprint") or "") and organizer._file_fingerprint(apath) != str(op.get("fingerprint")):
                reasons.append("blocked_asset_modified: 资源文件指纹变化（%s）" % apath.name)
        except OSError as exc:
            reasons.append("blocked_asset_modified: 无法读取资源文件（%s）：%s" % (apath.name, exc))

    # 3) 源路径必须空闲
    try:
        if os.path.lexists(str(src)):
            reasons.append("blocked_source_occupied: 源路径已被占用：%s" % src)
    except OSError:
        reasons.append("blocked_source_occupied: 无法检查源路径：%s" % src)

    # 4) 目标目录中不得有未登记文件（尤其视频）
    if target_dir.is_dir():
        allowed = {dst.name} | {Path(str(op.get("dst") or "")).name for op in asset_ops}
        try:
            entries = {p.name for p in target_dir.iterdir()}
        except OSError as exc:
            entries = set()
            reasons.append("blocked_uncertain: 无法列出目标目录：%s" % exc)
        extra = sorted(entries - allowed)
        if extra:
            reasons.append("blocked_uncertain: 目标目录含未登记文件/目录：%s" % "、".join(extra))
    elif not target_dir.exists():
        reasons.append("blocked_uncertain: 目标目录不存在")
    else:
        reasons.append("blocked_uncertain: 目标路径不是目录")

    # 去重原因并保持顺序
    seen = set()
    unique: List[str] = []
    for r in reasons:
        if r not in seen:
            seen.add(r)
            unique.append(r)
    return {
        "task_id": move_op.get("task_id"), "op_id": move_op.get("op_id"),
        "work_id": move_op.get("work_id") or "", "src": str(src), "dst": str(dst),
        "target_dir": str(target_dir), "reasons": unique,
        "asset_op_ids": [int(op["op_id"]) for op in asset_ops],
    }


def _public_entry(entry: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "task_id": entry.get("task_id"), "op_id": entry.get("op_id"),
        "work_id": entry.get("work_id"), "src": entry.get("src"), "dst": entry.get("dst"),
        "target_dir": entry.get("target_dir"), "reasons": list(entry.get("reasons") or []),
        "asset_op_ids": list(entry.get("asset_op_ids") or []),
    }


def _undo_one(store: Any, journal: OperationJournal, batch_id: str,
              entry: Dict[str, Any], ops: List[Dict[str, Any]]) -> None:
    """执行单个任务的撤销（全部校验通过才会到达这里）。"""
    dst, src = Path(entry["dst"]), Path(entry["src"])
    target_dir = Path(entry["target_dir"])
    asset_ops = [op for op in ops if int(op.get("op_id") or 0) in set(entry["asset_op_ids"])]
    # 撤销前再次校验（防止预览与执行之间被外部修改）
    recheck = _task_check(store, journal, batch_id,
                          next(op for op in ops if int(op["op_id"]) == int(entry["op_id"])), ops)
    if recheck["reasons"]:
        raise RuntimeError("撤销前复核未通过：%s" % "；".join(recheck["reasons"]))
    # 1) 视频移回源位置（P0 _move_file：目标已存在拒绝、校验失败保留双份）
    organizer._move_file(dst, src)
    if not src.is_file() or dst.exists():
        raise RuntimeError("视频移回源位置后状态异常（源存在=%s，目标存在=%s）" % (src.is_file(), dst.exists()))
    # 2) 删除本批次资源文件（删除前逐个再次校验）
    for op in sorted(asset_ops, key=lambda o: int(o.get("op_id") or 0), reverse=True):
        apath = Path(str(op.get("dst") or ""))
        try:
            if not apath.is_file():
                continue
            st = apath.stat()
            if int(st.st_size) != int(op.get("size") or 0) or \
                    not _mtime_close(st.st_mtime, float(op.get("mtime") or 0.0)) or \
                    (str(op.get("fingerprint") or "") and organizer._file_fingerprint(apath) != str(op.get("fingerprint"))):
                raise RuntimeError("资源文件复核未通过，停止清理：%s" % apath.name)
            _unlink_asset(apath)
        except OSError as exc:
            raise RuntimeError("删除资源文件失败：%s（%s）" % (apath.name, exc))
        journal.finish_op(op["op_id"], "undone", "撤销：资源文件已删除")
    # 3) 清理仅含本批次资源的目标目录（含任何视频即拒绝）
    if target_dir.is_dir():
        actor_dir = target_dir.parent
        out_root = actor_dir.parent
        cleaned = organizer._safe_cleanup_target(
            target_dir, out_root if str(out_root) else None,
            actor_dir.name if str(out_root) else "")
        if target_dir.exists() and not cleaned:
            raise RuntimeError("目标目录含未登记内容，未清理：%s" % target_dir)
    # 4) 记录撤销并复位任务（保留上次结果字段供审计）
    now = _now()
    undo_id = journal.begin_op(batch_id, task_id=entry.get("task_id"), work_id=entry.get("work_id") or "",
                               action="undo", src=str(src), dst=str(dst), detail="批次撤销")
    journal.finish_op(undo_id, "done", "已撤销并移回源位置")
    journal.finish_op(entry["op_id"], "undone", "撤销：视频已移回源位置（%s）" % now)
    if entry.get("task_id") is not None:
        store.update_task(int(entry["task_id"]), status=STATUS_PENDING, stage="已撤销，待处理")


def undo_batch(store: Any, batch_id: str, dry_run: bool = False, only_ready: bool = False,
               journal: Optional[OperationJournal] = None) -> Dict[str, Any]:
    """撤销已完成批次；任一步不确定即 blocked；不存在跳过校验的强制模式。"""
    journal = journal or OperationJournal(store)
    result: Dict[str, Any] = {
        "ok": False, "batch_id": str(batch_id), "dry_run": bool(dry_run),
        "only_ready": bool(only_ready), "ready": [], "blocked": [],
        "undone": [], "failed": [], "aborted": False, "error": "",
    }
    batch = journal.get_batch(batch_id)
    if batch is None:
        result["error"] = "批次不存在：%s" % batch_id
        return result
    if str(batch.get("status") or "") != "finished":
        result["error"] = "仅允许撤销 status='finished' 的批次（当前：%s）" % batch.get("status")
        result["aborted"] = True
        return result
    ops = journal.list_ops(batch_id)
    move_ops = [op for op in ops if str(op.get("action") or "") == "move_video"]
    done_moves = [op for op in move_ops if str(op.get("state") or "") == "done"]
    not_done = [op for op in move_ops if str(op.get("state") or "") != "done"]
    undone_moves = [op for op in move_ops if str(op.get("state") or "") == "undone"]
    if not move_ops:
        result["error"] = "批次没有 move_video 记录，无法撤销"
        return result
    if undone_moves and len(undone_moves) == len(move_ops):
        result["error"] = "批次已撤销"
        return result
    if not_done:
        result["error"] = "批次存在未完成的 move_video 记录（%d 条），禁止撤销" % len(not_done)
        result["aborted"] = True
        return result
    unlink_bad = [op for op in ops if str(op.get("action") or "") == "unlink_source"
                  and str(op.get("state") or "") != "done"]
    if unlink_bad:
        result["error"] = "批次存在未完成的 unlink_source 记录，禁止撤销"
        result["aborted"] = True
        return result

    for op in done_moves:
        entry = _task_check(store, journal, batch_id, op, ops)
        if entry["reasons"]:
            result["blocked"].append(_public_entry(entry))
        else:
            result["ready"].append(entry)

    if dry_run:
        result["ok"] = not result["blocked"]
        result["dry_run"] = True
        return result
    if result["blocked"] and not only_ready:
        result["aborted"] = True
        result["ok"] = False
        result["error"] = "存在被阻止的任务（%d 个），整批中止；未修改任何文件" % len(result["blocked"])
        return result
    if not result["ready"]:
        result["ok"] = False
        result["error"] = "没有可撤销的任务"
        return result

    for entry in result["ready"]:
        try:
            _undo_one(store, journal, batch_id, entry, ops)
            result["undone"].append(entry.get("task_id"))
        except Exception as exc:  # noqa: BLE001 - 任一步失败立即停止，不再删除其他文件
            result["failed"].append({"task_id": entry.get("task_id"), "dst": entry.get("dst"),
                                     "error": str(exc)})
            break
    result["ok"] = not result["failed"]
    if result["failed"]:
        result["error"] = "撤销中途失败并已停止：%s" % result["failed"][0]["error"]
    return result
