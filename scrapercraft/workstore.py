# -*- coding: utf-8 -*-
"""作品 / 媒体文件 / 字段来源 / 用户锁定的持久化（v0.8.0 U7）。

基于 M2 表：works、work_aliases、work_external_ids、field_sources、field_overrides、
media_files。所有函数都以 TaskStore 为唯一数据库入口，失败由调用方决定是否忽略。
"""

from __future__ import annotations

import copy
import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from .entities import (
    OVERRIDABLE_FIELDS,
    ExternalId,
    FieldSource,
    MediaFile,
    UserOverride,
    Work,
    apply_overrides,
    work_from_metadata,
    work_to_metadata,
)
from .models import Metadata


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _jloads(text: Any, default: Any) -> Any:
    if text in (None, ""):
        return default
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return default
    if default is None:
        return value
    return value if isinstance(value, type(default)) else default


def _jdump(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return json.dumps(str(value), ensure_ascii=False)


# ---------------------------------------------------------------------- 外部 ID 查找
def find_work_by_external(store: Any, provider: str, external_id: str) -> Optional[str]:
    prov = str(provider or "").strip()
    eid = str(external_id or "").strip()
    if not prov or not eid:
        return None
    try:
        row = store.query_one(
            "SELECT work_id FROM work_external_ids WHERE provider=? AND external_id=? LIMIT 1",
            (prov, eid),
        )
    except Exception:  # noqa: BLE001
        return None
    return str(row["work_id"]) if row else None


def external_ids_of(meta: Metadata) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    seen = set()
    if str(meta.provider or "").strip() and str(meta.id or "").strip():
        out.append({"provider": str(meta.provider).strip(), "id": str(meta.id).strip(),
                    "url": str(meta.detail_url or "")})
        seen.add((out[0]["provider"], out[0]["id"]))
    for item in list(meta.external_ids or []):
        if not isinstance(item, dict):
            continue
        p = str(item.get("provider") or "").strip()
        i = str(item.get("id") or item.get("external_id") or "").strip()
        if p and i and (p, i) not in seen:
            seen.add((p, i))
            out.append({"provider": p, "id": i, "url": str(item.get("url") or "")})
    return out


def find_work_by_meta(store: Any, meta: Metadata) -> Optional[str]:
    for ext in external_ids_of(meta):
        found = find_work_by_external(store, ext["provider"], ext["id"])
        if found:
            return found
    return None


# ---------------------------------------------------------------------- Work 读写
def load_work(store: Any, work_id: str) -> Optional[Work]:
    wid = str(work_id or "").strip()
    if not wid:
        return None
    row = store.query_one("SELECT * FROM works WHERE work_id=?", (wid,))
    if not row:
        return None
    work = Work(
        work_id=row["work_id"], number=row["number"] or "", title=row["title"] or "",
        original_title=row["original_title"] or "", kind=row["kind"] or "movie",
        is_tv=(row["kind"] or "") == "tv", year=row["year"] or "",
        release_date=row["release_date"] or "", runtime=int(row["runtime"] or 0),
        rating=(float(row["rating"]) if row["rating"] is not None else None),
        plot=row["plot"] or "", studio=row["studio"] or "", publisher=row["publisher"] or "",
        series=row["series"] or "", actors=_jloads(row["actors_json"], []),
        directors=_jloads(row["directors_json"], []), genres=_jloads(row["genres_json"], []),
        countries=_jloads(row["countries_json"], []), languages=_jloads(row["languages_json"], []),
        tags=_jloads(row["tags_json"], []), created_at=row["created_at"] or "",
        updated_at=row["updated_at"] or "",
    )
    try:
        report = _jloads(row["merge_report_json"], {})
        work.merge_report = report if isinstance(report, dict) else {}
    except (IndexError, KeyError, TypeError):
        pass
    try:
        work.aliases = [str(r["alias"]) for r in store.query(
            "SELECT alias FROM work_aliases WHERE work_id=? ORDER BY alias", (wid,))]
        for r in store.query(
                "SELECT provider, external_id, url, is_primary FROM work_external_ids "
                "WHERE work_id=? ORDER BY is_primary DESC, provider", (wid,)):
            work.external_ids[str(r["provider"])] = ExternalId(
                provider=str(r["provider"]), external_id=str(r["external_id"]),
                url=str(r["url"] or ""), is_primary=bool(r["is_primary"]),
            )
        for r in store.query(
                "SELECT * FROM field_sources WHERE work_id=? ORDER BY field, priority", (wid,)):
            work.field_sources.setdefault(str(r["field"]), []).append(FieldSource(
                field=str(r["field"]), provider=str(r["provider"]),
                value=_jloads(r["value_json"], None), priority=int(r["priority"] or 0),
                fetched_at=str(r["fetched_at"] or ""),
            ))
        for r in store.query("SELECT * FROM field_overrides WHERE work_id=?", (wid,)):
            work.overrides[str(r["field"])] = UserOverride(
                field=str(r["field"]), value=_jloads(r["value_json"], None),
                locked=bool(r["locked"]), note=str(r["note"] or ""),
                updated_at=str(r["updated_at"] or ""),
            )
    except Exception:  # noqa: BLE001 - 关联表异常时仍返回基础 Work
        pass
    return work


def save_work(store: Any, work: Work) -> str:
    """UPSERT Work 及别名 / 外部 ID / 字段来源 / 用户覆盖（单事务）。"""
    now = _now()
    wid = work.work_id or uuid.uuid4().hex
    work.work_id = wid
    if not work.created_at:
        work.created_at = now
    work.updated_at = now
    payload = (
        wid, str(work.number or ""), str(work.title or ""), str(work.original_title or ""),
        str(work.kind or "movie"), str(work.year or ""), str(work.release_date or ""),
        int(work.runtime or 0), work.rating, str(work.plot or ""), str(work.studio or ""),
        str(work.publisher or ""), str(work.series or ""),
        _jdump(list(work.actors or [])), _jdump(list(work.directors or [])),
        _jdump(list(work.genres or [])), _jdump(list(work.countries or [])),
        _jdump(list(work.languages or [])), _jdump(list(work.tags or [])),
        _jdump(work.merge_report or {}), work.created_at, work.updated_at,
    )
    with store._connect() as conn:  # noqa: SLF001 - 同一 TaskStore 事务连接
        conn.execute(
            "INSERT INTO works (work_id, number, title, original_title, kind, year, release_date, "
            "runtime, rating, plot, studio, publisher, series, actors_json, directors_json, "
            "genres_json, countries_json, languages_json, tags_json, merge_report_json, "
            "created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(work_id) DO UPDATE SET number=excluded.number, title=excluded.title, "
            "original_title=excluded.original_title, kind=excluded.kind, year=excluded.year, "
            "release_date=excluded.release_date, runtime=excluded.runtime, rating=excluded.rating, "
            "plot=excluded.plot, studio=excluded.studio, publisher=excluded.publisher, "
            "series=excluded.series, actors_json=excluded.actors_json, "
            "directors_json=excluded.directors_json, genres_json=excluded.genres_json, "
            "countries_json=excluded.countries_json, languages_json=excluded.languages_json, "
            "tags_json=excluded.tags_json, merge_report_json=excluded.merge_report_json, "
            "updated_at=excluded.updated_at",
            payload,
        )
        conn.execute("DELETE FROM work_aliases WHERE work_id=?", (wid,))
        conn.executemany(
            "INSERT OR IGNORE INTO work_aliases (work_id, alias) VALUES (?,?)",
            [(wid, str(a)) for a in (work.aliases or []) if str(a).strip()],
        )
        conn.execute("DELETE FROM work_external_ids WHERE work_id=?", (wid,))
        for key, ext in (work.external_ids or {}).items():
            if isinstance(ext, ExternalId):
                provider, eid, url, primary = ext.provider, ext.external_id, ext.url, bool(ext.is_primary)
            elif isinstance(ext, dict):
                provider = str(ext.get("provider") or key)
                eid = str(ext.get("external_id") or ext.get("id") or "")
                url, primary = str(ext.get("url") or ""), bool(ext.get("is_primary"))
            else:
                continue
            if not provider or not eid:
                continue
            # 同一外部 ID 只能归属一个作品
            conn.execute("DELETE FROM work_external_ids WHERE provider=? AND external_id=?",
                         (str(provider), str(eid)))
            conn.execute(
                "INSERT INTO work_external_ids (work_id, provider, external_id, url, is_primary, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (wid, str(provider), str(eid), str(url or ""), 1 if primary else 0, now),
            )
        conn.execute("DELETE FROM field_sources WHERE work_id=?", (wid,))
        for field_name, sources in (work.field_sources or {}).items():
            for src in (sources or []):
                if isinstance(src, dict):
                    provider = str(src.get("provider") or "")
                    value = src.get("value")
                    priority = int(src.get("priority") or 0)
                    fetched = str(src.get("fetched_at") or now)
                elif isinstance(src, FieldSource):
                    provider, value = src.provider, src.value
                    priority, fetched = int(src.priority or 0), str(src.fetched_at or now)
                else:
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO field_sources (work_id, field, provider, value_json, priority, fetched_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (wid, str(field_name), provider, _jdump(value), priority, fetched),
                )
        if work.overrides is not None:
            conn.execute("DELETE FROM field_overrides WHERE work_id=?", (wid,))
            for field_name, ov in (work.overrides or {}).items():
                if not isinstance(ov, UserOverride):
                    if isinstance(ov, dict):
                        ov = UserOverride(field=str(field_name), value=ov.get("value"),
                                          locked=bool(ov.get("locked", True)),
                                          note=str(ov.get("note") or ""))
                    else:
                        continue
                conn.execute(
                    "INSERT OR REPLACE INTO field_overrides (work_id, field, value_json, locked, note, updated_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (wid, str(ov.field or field_name), _jdump(ov.value), 1 if ov.locked else 0,
                     str(ov.note or ""), str(ov.updated_at or now)),
                )
    return wid


def set_override(store: Any, work_id: str, field: str, value: Any, locked: bool = True,
                 note: str = "") -> None:
    """设置用户字段覆盖/锁定（locked=True 时自动合并永不覆盖）。"""
    if field not in OVERRIDABLE_FIELDS:
        raise ValueError("字段不可覆盖：%s" % field)
    wid = str(work_id or "").strip()
    if not wid:
        raise ValueError("缺少 work_id")
    now = _now()
    with store._connect() as conn:  # noqa: SLF001
        if not conn.execute("SELECT 1 FROM works WHERE work_id=?", (wid,)).fetchone():
            raise ValueError("作品不存在：%s" % wid)
        conn.execute(
            "INSERT INTO field_overrides (work_id, field, value_json, locked, note, updated_at) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(work_id, field) DO UPDATE SET "
            "value_json=excluded.value_json, locked=excluded.locked, note=excluded.note, "
            "updated_at=excluded.updated_at",
            (wid, str(field), _jdump(value), 1 if locked else 0, str(note or ""), now),
        )


def clear_override(store: Any, work_id: str, field: str) -> None:
    with store._connect() as conn:  # noqa: SLF001
        conn.execute("DELETE FROM field_overrides WHERE work_id=? AND field=?", (str(work_id), str(field)))


def overrides_for_work(store: Any, work_id: Optional[str]) -> Dict[str, UserOverride]:
    if not work_id:
        return {}
    try:
        rows = store.query("SELECT * FROM field_overrides WHERE work_id=?", (str(work_id),))
    except Exception:  # noqa: BLE001
        return {}
    out: Dict[str, UserOverride] = {}
    for r in rows:
        out[str(r["field"])] = UserOverride(
            field=str(r["field"]), value=_jloads(r["value_json"], None),
            locked=bool(r["locked"]), note=str(r["note"] or ""),
            updated_at=str(r["updated_at"] or ""),
        )
    return out


def apply_existing_overrides(store: Any, meta: Metadata) -> tuple:
    """按外部 ID 找到已有作品后，把用户锁定字段应用到本次元数据（返回 (meta, work_id)）。"""
    work_id = find_work_by_meta(store, meta)
    if not work_id:
        return meta, None
    overrides = overrides_for_work(store, work_id)
    if not overrides:
        return meta, work_id
    result = copy.deepcopy(meta)
    valid = set(Metadata.__dataclass_fields__.keys())
    for fname, ov in overrides.items():
        if ov.locked and fname in valid and fname not in ("provider", "id"):
            setattr(result, fname, copy.deepcopy(ov.value))
    return result, work_id


# ---------------------------------------------------------------------- 媒体文件
def _fingerprint(path: str) -> str:
    try:
        from .organizer import _file_fingerprint
        return str(_file_fingerprint(Path(path)))
    except Exception:  # noqa: BLE001
        return ""


def register_media_file(store: Any, work_id: Optional[str], media_path: str,
                        task_id: Optional[int] = None, *, size: Optional[int] = None,
                        mtime: Optional[float] = None, fingerprint: str = "",
                        role: str = "primary", status: str = "active") -> Optional[str]:
    """登记/更新媒体文件（同一 path 只保留一行；一个 Work 可关联多个文件/版本）。"""
    path = str(media_path or "").strip()
    if not path:
        return None
    p = Path(path)
    try:
        st = p.stat()
        fsize, fmtime = int(st.st_size), float(st.st_mtime)
    except OSError:
        fsize, fmtime = int(size or 0), float(mtime or 0.0)
    if size is not None:
        fsize = int(size)
    if mtime is not None:
        fmtime = float(mtime)
    if not fingerprint:
        fingerprint = _fingerprint(path) if p.is_file() else ""
    now = _now()
    wid = str(work_id or "").strip() or None
    try:
        row = store.query_one("SELECT file_id FROM media_files WHERE path=?", (path,))
        if row:
            with store._connect() as conn:  # noqa: SLF001
                conn.execute(
                    "UPDATE media_files SET work_id=?, task_id=COALESCE(?, task_id), size=?, mtime=?, "
                    "fingerprint=?, role=?, status=?, updated_at=? WHERE file_id=?",
                    (wid, task_id, fsize, fmtime, fingerprint, str(role or "primary"),
                     str(status or "active"), now, str(row["file_id"])),
                )
            return str(row["file_id"])
        file_id = uuid.uuid4().hex
        with store._connect() as conn:  # noqa: SLF001
            conn.execute(
                "INSERT INTO media_files (file_id, work_id, task_id, path, source_dir, size, mtime, "
                "fingerprint, role, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (file_id, wid, task_id, path, str(p.parent), fsize, fmtime, fingerprint,
                 str(role or "primary"), str(status or "active"), now, now),
            )
        return file_id
    except Exception:  # noqa: BLE001 - 登记失败不影响整理结果
        return None


def persist_success(store: Any, meta: Metadata, *, task_id: Optional[int] = None,
                    media_path: str = "", merged: Any = None,
                    work_id: Optional[str] = None,
                    raw_meta: Optional[Metadata] = None) -> Optional[str]:
    """整理成功后保存 Work（含来源/覆盖/合并报告）+ 媒体文件 + 回填 task.work_id。

    raw_meta：单源路径清洗前的 Provider 原始 Metadata，用于 field_sources 保留原值。
    """
    try:
        wid = work_id or find_work_by_meta(store, meta)
        existing = load_work(store, wid) if wid else None
        work = work_from_metadata(meta, work_id=wid or None)
        if existing is not None:
            work.created_at = existing.created_at
            # 保留已有作品的外部 ID 与人工锁定覆盖
            for key, ext in existing.external_ids.items():
                work.external_ids.setdefault(key, ext)
            work.overrides = dict(existing.overrides)
            for ext_key, ext in existing.external_ids.items():
                if isinstance(ext, ExternalId):
                    work.external_ids[ext_key] = ExternalId(
                        provider=ext.provider, external_id=ext.external_id,
                        url=ext.url, is_primary=ext.is_primary,
                    )
            work = apply_overrides(work)
        # 合并来源（多源时字段来源可能包含多个 provider）
        if merged is not None and getattr(merged, "sources", None):
            grouped: Dict[str, List[FieldSource]] = {}
            for src in merged.sources:
                if src.get("override"):
                    continue
                grouped.setdefault(str(src.get("field")), []).append(FieldSource(
                    field=str(src.get("field")), provider=str(src.get("provider")),
                    value=copy.deepcopy(src.get("value")), priority=int(src.get("priority") or 0),
                    fetched_at=str(src.get("fetched_at") or ""),
                ))
            if grouped:
                work.field_sources = grouped
        elif raw_meta is not None:
            # 单源路径：清洗后的值写 Work，field_sources 保留 Provider 原始值与来源
            raw_work = work_from_metadata(raw_meta, work_id=wid or None)
            work.field_sources = raw_work.field_sources
        if merged is not None:
            report = getattr(merged, "merge_report", None)
            if isinstance(report, dict) and report:
                work.merge_report = copy.deepcopy(report)
        wid = save_work(store, work)
        if media_path:
            register_media_file(store, wid, media_path, task_id)
        if task_id is not None:
            try:
                store.update_task(int(task_id), work_id=wid)
            except Exception:  # noqa: BLE001
                pass
        return wid
    except Exception:  # noqa: BLE001 - 持久化失败不改变整理成功结果
        return work_id
