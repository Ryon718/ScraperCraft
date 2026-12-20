# -*- coding: utf-8 -*-
"""演员资料库（v0.9.0 / C5）。

硬规则：
- 自动关联只允许 **精确姓名 / 已登记别名 / 精确外部 ID** 三类；
- 禁止任何形式的“相似姓名自动合并”（编辑距离、拼音、包含关系、共同作品等一律不自动合并）；
- 合并 / 拆分只能由人工触发，保留合并前快照与操作者，可人工撤销（undo_merge）/ 拆分（split_person）。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from .naming import sanitize_filename


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _norm(name: Any) -> str:
    return " ".join(str(name or "").split()).strip()


def _key(name: Any) -> str:
    return _norm(name).casefold()


def _jdump(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return "{}"


class PeopleManager:
    """people / person_aliases / person_external_ids / work_people / person_merges 管理。"""

    def __init__(self, store: Any) -> None:
        self.store = store

    # ------------------------------------------------------------------ 读取
    def get(self, person_id: str) -> Optional[Dict[str, Any]]:
        row = self.store.query_one("SELECT * FROM people WHERE person_id=?", (str(person_id),))
        return row

    def find_exact(self, name: str) -> Optional[str]:
        """仅按精确姓名（忽略大小写/首尾空白）查找 active 人物。"""
        key = _key(name)
        if not key:
            return None
        row = self.store.query_one(
            "SELECT person_id FROM people WHERE status='active' AND "
            "(lower(trim(name))=? OR lower(trim(name_original))=?) ORDER BY created_at, person_id LIMIT 1",
            (key, key),
        )
        return str(row["person_id"]) if row else None

    def find_by_alias(self, alias: str) -> Optional[str]:
        key = _key(alias)
        if not key:
            return None
        row = self.store.query_one(
            "SELECT pa.person_id FROM person_aliases pa JOIN people p ON p.person_id=pa.person_id "
            "WHERE p.status='active' AND lower(trim(pa.alias))=? ORDER BY pa.created_at LIMIT 1",
            (key,),
        )
        return str(row["person_id"]) if row else None

    def find_by_external_id(self, provider: str, external_id: str) -> Optional[str]:
        prov, eid = str(provider or "").strip(), str(external_id or "").strip()
        if not prov or not eid:
            return None
        row = self.store.query_one(
            "SELECT person_id FROM person_external_ids WHERE provider=? AND external_id=?",
            (prov, eid),
        )
        return str(row["person_id"]) if row else None

    def get_or_create(self, name: str, name_original: str = "") -> str:
        """精确姓名 / 已登记别名匹配；无匹配才创建新人物。绝不按相似姓名自动合并。"""
        clean = _norm(name) or _norm(name_original)
        if not clean:
            raise ValueError("演员姓名不能为空")
        for candidate in (clean, name_original):
            pid = self.find_exact(candidate)
            if pid:
                return pid
            pid = self.find_by_alias(candidate)
            if pid:
                return pid
        pid = uuid.uuid4().hex
        now = _now()
        self.store.execute(
            "INSERT INTO people (person_id, name, name_original, avatar_asset_id, status, "
            "merged_into, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
            (pid, clean, _norm(name_original), "", "active", "", now, now),
        )
        return pid

    def list_people(self, status: Optional[str] = "active") -> List[Dict[str, Any]]:
        if status:
            return self.store.query("SELECT * FROM people WHERE status=? ORDER BY name, person_id",
                                    (str(status),))
        return self.store.query("SELECT * FROM people ORDER BY name, person_id")

    # ------------------------------------------------------------------ 别名 / 外部 ID / 头像
    def add_alias(self, person_id: str, alias: str, source: str = "manual") -> bool:
        text = _norm(alias)
        if not text:
            return False
        with self.store._connect() as conn:  # noqa: SLF001
            conn.execute(
                "INSERT OR IGNORE INTO person_aliases (person_id, alias, source, created_at) VALUES (?,?,?,?)",
                (str(person_id), text, str(source or "manual"), _now()),
            )
        return True

    def remove_alias(self, person_id: str, alias: str) -> bool:
        with self.store._connect() as conn:  # noqa: SLF001
            cur = conn.execute("DELETE FROM person_aliases WHERE person_id=? AND alias=?",
                               (str(person_id), _norm(alias)))
            return bool(cur.rowcount)

    def list_aliases(self, person_id: str) -> List[Dict[str, Any]]:
        return self.store.query(
            "SELECT alias, source, created_at FROM person_aliases WHERE person_id=? ORDER BY created_at, alias",
            (str(person_id),),
        )

    def add_external_id(self, person_id: str, provider: str, external_id: str,
                        url: str = "") -> bool:
        prov, eid = str(provider or "").strip(), str(external_id or "").strip()
        if not prov or not eid:
            raise ValueError("外部 ID 需提供 provider 与 external_id")
        existing = self.find_by_external_id(prov, eid)
        if existing and existing != str(person_id):
            raise ValueError("外部 ID（%s:%s）已归属其他人物，请人工确认后再处理" % (prov, eid))
        with self.store._connect() as conn:  # noqa: SLF001
            conn.execute(
                "INSERT OR IGNORE INTO person_external_ids (person_id, provider, external_id, url, created_at) "
                "VALUES (?,?,?,?,?)",
                (str(person_id), prov, eid, str(url or ""), _now()),
            )
        return True

    def remove_external_id(self, person_id: str, provider: str, external_id: str) -> bool:
        with self.store._connect() as conn:  # noqa: SLF001
            cur = conn.execute(
                "DELETE FROM person_external_ids WHERE person_id=? AND provider=? AND external_id=?",
                (str(person_id), str(provider or ""), str(external_id or "")),
            )
            return bool(cur.rowcount)

    def list_external_ids(self, person_id: str) -> List[Dict[str, Any]]:
        return self.store.query(
            "SELECT provider, external_id, url, created_at FROM person_external_ids WHERE person_id=? "
            "ORDER BY provider, external_id", (str(person_id),),
        )

    def set_avatar(self, person_id: str, asset_id: str) -> None:
        with self.store._connect() as conn:  # noqa: SLF001
            conn.execute("UPDATE people SET avatar_asset_id=?, updated_at=? WHERE person_id=?",
                         (str(asset_id or ""), _now(), str(person_id)))

    def import_legacy_aliases(self, actor_aliases: Optional[Dict[str, str]],
                              source: str = "legacy") -> Dict[str, int]:
        """把旧 config.actor_aliases（原名→标准目录名）导入为精确别名记录。"""
        created = 0
        aliases = 0
        for raw, target in (actor_aliases or {}).items():
            src = _norm(raw)
            dst = _norm(target)
            if not src or not dst:
                continue
            existed = self.find_exact(dst) or self.find_by_alias(dst)
            pid = self.get_or_create(dst)
            if not existed:
                created += 1
            before = len(self.list_aliases(pid))
            self.add_alias(pid, src, source=source)
            if len(self.list_aliases(pid)) > before:
                aliases += 1
        return {"persons": created, "aliases_added": aliases}

    # ------------------------------------------------------------------ 作品关联
    def link_work(self, work_id: str, person_id: str, role: str = "actor", ord: int = 0) -> None:
        with self.store._connect() as conn:  # noqa: SLF001
            conn.execute(
                "INSERT OR IGNORE INTO work_people (work_id, person_id, role, ord) VALUES (?,?,?,?)",
                (str(work_id), str(person_id), str(role or "actor"), int(ord or 0)),
            )

    def list_works(self, person_id: str) -> List[Dict[str, Any]]:
        return self.store.query(
            "SELECT wp.work_id, wp.role, wp.ord, w.title, w.year, w.number "
            "FROM work_people wp JOIN works w ON w.work_id=wp.work_id "
            "WHERE wp.person_id=? ORDER BY wp.role, wp.ord, w.title",
            (str(person_id),),
        )

    # ------------------------------------------------------------------ 快照 / 人工合并
    def _snapshot(self, person_id: str) -> Dict[str, Any]:
        person = self.get(person_id) or {}
        return {
            "person_id": person_id,
            "name": person.get("name") or "",
            "name_original": person.get("name_original") or "",
            "avatar_asset_id": person.get("avatar_asset_id") or "",
            "status": person.get("status") or "active",
            "aliases": self.list_aliases(person_id),
            "external_ids": self.list_external_ids(person_id),
            "works": self.list_works(person_id),
        }

    def merge_persons(self, target_id: str, source_id: str, reason: str = "",
                      operator: str = "manual") -> int:
        """人工合并两个人格：记录合并前快照并重绑作品/别名/外部 ID；source 置 merged（软删除）。"""
        target, source = str(target_id or ""), str(source_id or "")
        if not target or not source or target == source:
            raise ValueError("合并需要两个不同的 person_id")
        trow, srow = self.get(target), self.get(source)
        if trow is None or srow is None:
            raise ValueError("待合并的人物不存在")
        if trow.get("status") != "active" or srow.get("status") != "active":
            raise ValueError("只有 active 状态的人物可以合并")
        tsnap = self._snapshot(target)
        ssnap = self._snapshot(source)
        now = _now()
        with self.store._connect() as conn:  # noqa: SLF001
            cur = conn.execute(
                "INSERT INTO person_merges (target_person_id, source_person_id, reason, snapshot_json, "
                "source_person_snapshot_json, merged_by, merged_at) VALUES (?,?,?,?,?,?,?)",
                (target, source, str(reason or ""), _jdump(tsnap), _jdump(ssnap),
                 str(operator or "manual"), now),
            )
            merge_id = int(cur.lastrowid)
            # 作品关联重绑
            for w in ssnap["works"]:
                conn.execute(
                    "INSERT OR IGNORE INTO work_people (work_id, person_id, role, ord) VALUES (?,?,?,?)",
                    (w["work_id"], target, w.get("role") or "actor", int(w.get("ord") or 0)),
                )
                conn.execute(
                    "DELETE FROM work_people WHERE work_id=? AND person_id=? AND role=?",
                    (w["work_id"], source, w.get("role") or "actor"),
                )
            # 别名迁移（保留 merged 标记）
            for a in ssnap["aliases"]:
                conn.execute(
                    "INSERT OR IGNORE INTO person_aliases (person_id, alias, source, created_at) VALUES (?,?,?,?)",
                    (target, a["alias"], "merged:%d" % merge_id, now),
                )
                conn.execute("DELETE FROM person_aliases WHERE person_id=? AND alias=?",
                             (source, a["alias"]))
            # 外部 ID 迁移
            for ext in ssnap["external_ids"]:
                conn.execute(
                    "UPDATE OR REPLACE person_external_ids SET person_id=? "
                    "WHERE person_id=? AND provider=? AND external_id=?",
                    (target, source, ext["provider"], ext["external_id"]),
                )
            conn.execute(
                "UPDATE people SET status='merged', merged_into=?, updated_at=? WHERE person_id=?",
                (target, now, source),
            )
        return merge_id

    def undo_merge(self, merge_id: int, operator: str = "manual") -> bool:
        """撤销一次人工合并：按快照恢复 source（active）、别名、外部 ID 与作品关联。"""
        row = self.store.query_one("SELECT * FROM person_merges WHERE merge_id=?", (int(merge_id),))
        if row is None or str(row.get("undone_at") or ""):
            return False
        try:
            ssnap = json.loads(row.get("source_person_snapshot_json") or "{}")
        except (TypeError, ValueError):
            ssnap = {}
        target = str(row["target_person_id"])
        source = str(row["source_person_id"])
        now = _now()
        with self.store._connect() as conn:  # noqa: SLF001
            # 恢复 source 人物行
            if self.get(source) is None:
                conn.execute(
                    "INSERT INTO people (person_id, name, name_original, avatar_asset_id, status, "
                    "merged_into, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                    (source, ssnap.get("name") or source, ssnap.get("name_original") or "",
                     ssnap.get("avatar_asset_id") or "", "active", "", now, now),
                )
            else:
                conn.execute(
                    "UPDATE people SET name=?, name_original=?, avatar_asset_id=?, status='active', "
                    "merged_into='', updated_at=? WHERE person_id=?",
                    (ssnap.get("name") or source, ssnap.get("name_original") or "",
                     ssnap.get("avatar_asset_id") or "", now, source),
                )
            for a in ssnap.get("aliases") or []:
                alias = a.get("alias")
                if not alias:
                    continue
                conn.execute(
                    "INSERT OR IGNORE INTO person_aliases (person_id, alias, source, created_at) VALUES (?,?,?,?)",
                    (source, alias, a.get("source") or "manual", a.get("created_at") or now),
                )
                conn.execute(
                    "DELETE FROM person_aliases WHERE person_id=? AND alias=? AND source=?",
                    (target, alias, "merged:%d" % int(merge_id)),
                )
            for ext in ssnap.get("external_ids") or []:
                conn.execute(
                    "UPDATE person_external_ids SET person_id=? "
                    "WHERE person_id=? AND provider=? AND external_id=?",
                    (source, target, ext.get("provider") or "", ext.get("external_id") or ""),
                )
            for w in ssnap.get("works") or []:
                conn.execute(
                    "INSERT OR IGNORE INTO work_people (work_id, person_id, role, ord) VALUES (?,?,?,?)",
                    (w.get("work_id"), source, w.get("role") or "actor", int(w.get("ord") or 0)),
                )
            conn.execute(
                "UPDATE person_merges SET undone_at=?, undone_by=? WHERE merge_id=?",
                (now, str(operator or "manual"), int(merge_id)),
            )
        return True

    def split_person(self, person_id: str, alias_to_split: str = "", *,
                     provider: Optional[str] = None, external_id: Optional[str] = None,
                     work_ids: Optional[List[str]] = None,
                     operator: str = "manual") -> str:
        """人工拆分：把指定别名/外部 ID/作品关联拆出为一个新人物，并留下审计记录。"""
        source = self.get(person_id)
        if source is None or source.get("status") != "active":
            raise ValueError("待拆分的人物不存在或不是 active")
        name = _norm(alias_to_split) or ("拆分-%s" % source.get("name"))
        new_id = uuid.uuid4().hex
        now = _now()
        moved: Dict[str, Any] = {"alias": "", "external_id": None, "work_ids": []}
        with self.store._connect() as conn:  # noqa: SLF001
            conn.execute(
                "INSERT INTO people (person_id, name, name_original, avatar_asset_id, status, "
                "merged_into, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (new_id, name, "", "", "active", "", now, now),
            )
            if alias_to_split:
                cur = conn.execute(
                    "UPDATE person_aliases SET person_id=?, source='split' WHERE person_id=? AND alias=?",
                    (new_id, str(person_id), _norm(alias_to_split)),
                )
                if cur.rowcount:
                    moved["alias"] = _norm(alias_to_split)
            if provider and external_id:
                cur = conn.execute(
                    "UPDATE person_external_ids SET person_id=? WHERE person_id=? AND provider=? AND external_id=?",
                    (new_id, str(person_id), str(provider), str(external_id)),
                )
                if cur.rowcount:
                    moved["external_id"] = {"provider": str(provider), "external_id": str(external_id)}
            for wid in list(work_ids or []):
                rows = conn.execute(
                    "SELECT work_id, role, ord FROM work_people WHERE work_id=? AND person_id=?",
                    (str(wid), str(person_id)),
                ).fetchall()
                for r in rows:
                    conn.execute(
                        "INSERT OR IGNORE INTO work_people (work_id, person_id, role, ord) VALUES (?,?,?,?)",
                        (r["work_id"], new_id, r["role"], int(r["ord"] or 0)),
                    )
                    conn.execute(
                        "DELETE FROM work_people WHERE work_id=? AND person_id=? AND role=?",
                        (r["work_id"], str(person_id), r["role"]),
                    )
                    moved["work_ids"].append(str(wid))
            conn.execute(
                "INSERT INTO person_merges (target_person_id, source_person_id, reason, snapshot_json, "
                "source_person_snapshot_json, merged_by, merged_at) VALUES (?,?,?,?,?,?,?)",
                (str(person_id), new_id, "split:%s" % name, _jdump(moved), _jdump({"split_from": person_id}),
                 str(operator or "manual"), now),
            )
        return new_id

    def list_merges(self, person_id: Optional[str] = None) -> List[Dict[str, Any]]:
        if person_id:
            return self.store.query(
                "SELECT * FROM person_merges WHERE target_person_id=? OR source_person_id=? "
                "ORDER BY merge_id DESC", (str(person_id), str(person_id)),
            )
        return self.store.query("SELECT * FROM person_merges ORDER BY merge_id DESC")

    # ------------------------------------------------------------------ 目录映射
    def directory_mapping(self, actor_aliases: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        """人物名 -> 标准目录名（人工别名优先，其次原名），沿用 sanitize_filename。"""
        aliases = actor_aliases or {}
        out: Dict[str, str] = {}
        for row in self.list_people("active"):
            pid = str(row["person_id"])
            names = [str(row["name"] or "")] + [a["alias"] for a in self.list_aliases(pid)]
            folder = ""
            for n in names:
                key = _norm(n)
                if key and key in aliases:
                    folder = aliases[key]
                    break
            if not folder:
                folder = str(row["name"] or "")
            out[pid] = sanitize_filename(folder or "未知演员") if folder else ""
        return out
