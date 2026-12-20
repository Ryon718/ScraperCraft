# -*- coding: utf-8 -*-
"""候选去重分组与多源字段级合并（v0.8.0 U4）。

- ``group_candidates``：把多源搜索结果按「同源同 id / 规范化标题+年份一致 / 番号一致 /
  标题互相包含且年份一致（弱分组）」聚合，并标注冲突；
- ``merge_metadata``：字段级合并（按优先级取第一个有效值、演员去重保序、集合型字段
  并集保序、外部 ID/图片并集、extra 白名单、番号冲突需人工确认），并保存每个字段的
  来源记录；最后应用用户锁定覆盖（锁定字段永远不被自动值覆盖）。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ..models import ImageCandidate, Metadata, SearchResult
from ..naming import extract_code, guess_year
from ..matching import normalize_title

# 标量文本字段：按优先级取第一个非空
_TEXT_FIELDS = (
    "title", "original_title", "year", "premiered", "studio", "publisher",
    "series", "plot", "detail_url",
)
# 有序列表（保序去重，后续源追加）
_ORDERED_LIST_FIELDS = ("actors", "directors")
# 集合型列表（并集去重保序）
_UNORDERED_LIST_FIELDS = ("genres", "countries", "languages", "tags", "aka")
# extra 只合并白名单键
_EXTRA_WHITELIST = ("set", "season", "episode")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _norm_token(value: Any) -> str:
    return " ".join(str(value or "").strip().split()).casefold()


def normalize_candidate(item: SearchResult) -> Dict[str, Any]:
    """规范化单条搜索候选：标题、番号、年份。"""
    title = str(getattr(item, "title", "") or "")
    sub = str(getattr(item, "sub_title", "") or "")
    extra = getattr(item, "extra", None) or {}
    explicit_number = str(extra.get("number") or extra.get("code") or "") if isinstance(extra, dict) else ""
    number = extract_code(explicit_number) or explicit_number.strip().upper() or extract_code(title + " " + sub)
    year = str(getattr(item, "year", "") or "").strip() or guess_year(title)
    return {
        "title": title,
        "norm_title": normalize_title(title),
        "number": number,
        "year": year,
        "kind": str(getattr(item, "kind_hint", "") or ""),
    }


@dataclass
class CandidateGroup:
    key: str
    candidates: List[SearchResult] = field(default_factory=list)
    providers: List[str] = field(default_factory=list)
    number: str = ""
    normalized_title: str = ""
    year: str = ""
    conflict_flags: List[str] = field(default_factory=list)
    weak: bool = False
    best_score: float = 0.0


def group_candidates(candidates: Sequence[SearchResult]) -> List[CandidateGroup]:
    """跨源候选去重分组（并查集）。返回按最高候选分降序的组列表。"""
    items = list(candidates or [])
    n = len(items)
    if n == 0:
        return []
    norms = [normalize_candidate(it) for it in items]
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int, weak: bool = False) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(n):
        for j in range(i + 1, n):
            a, b = items[i], items[j]
            na, nb = norms[i], norms[j]
            sa, sb = str(getattr(a, "provider", "") or ""), str(getattr(b, "provider", "") or "")
            ia, ib = str(getattr(a, "id", "") or ""), str(getattr(b, "id", "") or "")
            if sa and sa == sb and ia and ia == ib:
                union(i, j, weak=False)
                continue
            if sa and sa == sb:
                # 同一数据源的不同条目：只有番号一致才视为同一作品
                if na["number"] and na["number"] == nb["number"]:
                    union(i, j, weak=False)
                continue
            # 跨源规则
            if na["number"] and nb["number"] and na["number"] == nb["number"]:
                union(i, j, weak=False)
                continue
            if na["norm_title"] and na["norm_title"] == nb["norm_title"]:
                if not na["year"] or not nb["year"] or na["year"] == nb["year"]:
                    union(i, j, weak=False)
                    continue
            ta, tb = na["norm_title"], nb["norm_title"]
            if (ta and tb and na["year"] and na["year"] == nb["year"]
                    and min(len(ta), len(tb)) >= 2 and (ta in tb or tb in ta)):
                union(i, j, weak=True)

    members: Dict[int, List[int]] = {}
    for i in range(n):
        members.setdefault(find(i), []).append(i)

    groups: List[CandidateGroup] = []
    for root in sorted(members, key=lambda r: members[r][0]):
        idxs = members[root]
        # 组内任意一对满足强规则即非弱分组（仅标题互相包含的弱规则为弱分组）
        has_strong = False
        if len(idxs) > 1:
            for x in range(len(idxs)):
                for y in range(x + 1, len(idxs)):
                    i, j = idxs[x], idxs[y]
                    a, b = items[i], items[j]
                    sa, sb = str(a.provider or ""), str(b.provider or "")
                    ia, ib = str(a.id or ""), str(b.id or "")
                    na, nb = norms[i], norms[j]
                    if sa and sa == sb and ia and ia == ib:
                        has_strong = True
                    elif sa and sa == sb and na["number"] and na["number"] == nb["number"]:
                        has_strong = True
                    elif sa != sb and na["number"] and nb["number"] and na["number"] == nb["number"]:
                        has_strong = True
                    elif sa != sb and na["norm_title"] and na["norm_title"] == nb["norm_title"] and (
                            not na["year"] or not nb["year"] or na["year"] == nb["year"]):
                        has_strong = True
            weak = not has_strong
        else:
            weak = False

        cands = [items[i] for i in idxs]
        providers: List[str] = []
        numbers: List[str] = []
        years: List[str] = []
        for i in idxs:
            p = str(items[i].provider or "")
            if p and p not in providers:
                providers.append(p)
            if norms[i]["number"] and norms[i]["number"] not in numbers:
                numbers.append(norms[i]["number"])
            if norms[i]["year"] and norms[i]["year"] not in years:
                years.append(norms[i]["year"])
        flags: List[str] = []
        if len(numbers) > 1:
            flags.append("number_conflict")
        if len(years) > 1:
            flags.append("year_conflict")
        first = idxs[0]
        try:
            best = max(float(getattr(c, "score", 0.0) or 0.0) for c in cands)
        except (TypeError, ValueError):
            best = 0.0
        key = "%s:%s" % (str(items[first].provider or ""), str(items[first].id or "")) if (
                items[first].provider or items[first].id) else "g%d" % first
        group = CandidateGroup(
            key=key, candidates=cands, providers=providers,
            number=numbers[0] if numbers else "",
            normalized_title=norms[first]["norm_title"],
            year=years[0] if years else "",
            conflict_flags=flags, weak=weak, best_score=best,
        )
        groups.append(group)
    order = {id(g): idx for idx, g in enumerate(groups)}
    groups.sort(key=lambda g: (-g.best_score, order[id(g)]))
    return groups


# ---------------------------------------------------------------------- 字段合并
@dataclass
class MergedEntry:
    provider: str
    metadata: Metadata
    priority: int = 0


@dataclass
class MergedMetadata:
    metadata: Metadata
    sources: List[Dict[str, Any]] = field(default_factory=list)
    conflicts: Dict[str, List[Any]] = field(default_factory=dict)
    requires_manual: bool = False
    matched_providers: List[str] = field(default_factory=list)
    entries: List["MergedEntry"] = field(default_factory=list)
    attempts: List[Any] = field(default_factory=list)
    query: Dict[str, Any] = field(default_factory=dict)
    overrides_applied: List[str] = field(default_factory=list)

    def conflict_summary(self) -> str:
        parts: List[str] = []
        for fld, values in self.conflicts.items():
            parts.append("%s 冲突（%s）" % (fld, " / ".join(str(v) for v in values)))
        return "；".join(parts)


def _serialize_value(value: Any) -> Any:
    if isinstance(value, ImageCandidate):
        return {"url": value.url, "width": value.width, "height": value.height,
                "description": value.description}
    if isinstance(value, list):
        return [_serialize_value(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _serialize_value(v) for k, v in value.items()}
    return value


def _field_value(meta: Metadata, name: str) -> Any:
    return getattr(meta, name, None)


def _isEmpty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, dict)):
        return len(value) == 0
    return False


def _number_of(meta: Metadata) -> str:
    raw = str(meta.number or "").strip()
    if raw:
        return extract_code(raw) or raw.upper()
    return extract_code(str(meta.title or ""))


def _parse_overrides(overrides: Any) -> Dict[str, Tuple[Any, bool]]:
    """支持 {field: UserOverride | {value, locked} | raw_value} 与列表形式。"""
    out: Dict[str, Tuple[Any, bool]] = {}
    if not overrides:
        return out
    items: Iterable[Tuple[Any, Any]]
    if isinstance(overrides, dict):
        items = overrides.items()
    else:
        items = []
        for obj in (overrides or []):
            if isinstance(obj, dict):
                items.append((obj.get("field"), obj))
            elif hasattr(obj, "field"):
                items.append((getattr(obj, "field"), obj))
    for name, raw in items:
        fname = str(getattr(raw, "field", "") or name or "").strip()
        if not fname:
            continue
        if isinstance(raw, dict):
            value = raw.get("value")
            locked = bool(raw.get("locked", True))
        elif hasattr(raw, "value") and hasattr(raw, "locked"):
            value = getattr(raw, "value")
            locked = bool(getattr(raw, "locked", True))
        else:
            value, locked = raw, True
        out[fname] = (copy.deepcopy(value), locked)
    return out


def merge_metadata(entries: Sequence[MergedEntry],
                   priorities: Optional[Sequence[str]] = None,
                   overrides: Any = None) -> MergedMetadata:
    """按优先级做字段级合并；同字段多源不同按字段类型规则处理，禁止后一个源覆盖前一个。"""
    valid_entries = [e for e in (entries or []) if isinstance(e, MergedEntry)
                     and isinstance(e.metadata, Metadata)]
    if not valid_entries:
        raise ValueError("merge_metadata 需要至少一个 MergedEntry")
    rank_map: Dict[str, int] = {}
    if priorities:
        rank_map = {str(k): i for i, k in enumerate(priorities)}
    ranked = sorted(
        valid_entries,
        key=lambda e: (rank_map.get(e.provider, len(rank_map) + (e.priority or 0)), e.priority or 0),
    )
    sources: List[Dict[str, Any]] = []
    now = _now()

    def add_source(fld: str, provider: str, value: Any, priority: int, selected: bool) -> None:
        sources.append({
            "field": fld, "provider": provider,
            "value": _serialize_value(value), "priority": int(priority),
            "fetched_at": now, "selected": bool(selected),
        })

    conflicts: Dict[str, List[Any]] = {}
    requires_manual = False
    values: Dict[str, Any] = {}

    # 1) 番号（强标识，冲突否决）
    number_values: List[str] = []
    selected_number = ""
    selected_number_provider = ""
    for prio, e in enumerate(ranked):
        raw = _number_of(e.metadata)
        if raw:
            if raw not in number_values:
                number_values.append(raw)
            if not selected_number:
                selected_number = raw
                selected_number_provider = e.provider
            add_source("number", e.provider, raw, prio, raw == selected_number)
    if len(number_values) > 1:
        conflicts["number"] = list(number_values)
        requires_manual = True
    values["number"] = selected_number

    # 2) 标量文本字段：取优先级最高的第一个非空
    for fld in _TEXT_FIELDS:
        chosen = ""
        chosen_prio = -1
        for prio, e in enumerate(ranked):
            raw = _field_value(e.metadata, fld)
            text = str(raw or "").strip()
            if not text:
                continue
            if not chosen:
                chosen, chosen_prio = text, prio
        for prio, e in enumerate(ranked):
            text = str(_field_value(e.metadata, fld) or "").strip()
            if text:
                add_source(fld, e.provider, text, prio, prio == chosen_prio)
        values[fld] = chosen

    # 3) kind / is_tv
    kind = str(ranked[0].metadata.kind or "movie").strip() or "movie"
    values["kind"] = kind
    values["is_tv"] = kind == "tv" or bool(ranked[0].metadata.is_tv)

    # 4) 数值：runtime / episodes_count 取第一个 >0；rating 取第一个非 None（不平均）
    for fld in ("runtime", "episodes_count"):
        chosen = 0
        chosen_prio = -1
        for prio, e in enumerate(ranked):
            try:
                num = int(_field_value(e.metadata, fld) or 0)
            except (TypeError, ValueError):
                num = 0
            if num > 0:
                if chosen_prio < 0:
                    chosen, chosen_prio = num, prio
                add_source(fld, e.provider, num, prio, prio == chosen_prio)
        values[fld] = chosen

    rating: Optional[float] = None
    rating_prio = -1
    for prio, e in enumerate(ranked):
        raw = _field_value(e.metadata, "rating")
        if raw is None or raw == "":
            continue
        try:
            r = float(raw)
        except (TypeError, ValueError):
            continue
        if rating_prio < 0:
            rating, rating_prio = r, prio
        add_source("rating", e.provider, r, prio, prio == rating_prio)
    values["rating"] = rating

    # 5) 有序列表：最高优先级非空列表为基线，其余源去重追加到末尾
    for fld, cap in (("actors", 30), ("directors", 20)):
        baseline_provider = None
        merged_list: List[str] = []
        seen = set()
        per_provider: List[Tuple[int, str, List[str]]] = []
        for prio, e in enumerate(ranked):
            raw_list = [str(x).strip() for x in (_field_value(e.metadata, fld) or []) if str(x).strip()]
            if not raw_list:
                continue
            per_provider.append((prio, e.provider, raw_list))
            if baseline_provider is None:
                baseline_provider = e.provider
            for name in raw_list:
                key = _norm_token(name)
                if key and key not in seen:
                    seen.add(key)
                    if len(merged_list) < cap:
                        merged_list.append(name)
        for prio, provider, raw_list in per_provider:
            add_source(fld, provider, raw_list, prio, provider == baseline_provider)
        values[fld] = merged_list

    # 6) 集合型列表：按优先级顺序并集去重保序
    for fld in _UNORDERED_LIST_FIELDS:
        merged_set: List[str] = []
        seen = set()
        for prio, e in enumerate(ranked):
            raw_list = [str(x).strip() for x in (_field_value(e.metadata, fld) or []) if str(x).strip()]
            if not raw_list:
                continue
            added = False
            for token in raw_list:
                key = _norm_token(token)
                if key and key not in seen:
                    seen.add(key)
                    merged_set.append(token)
                    added = True
            add_source(fld, e.provider, raw_list, prio, added)
        values[fld] = merged_set

    # 7) 外部 ID：并集（按 provider,id 去重），最高优先级源在前
    external_ids: List[Dict[str, str]] = []
    seen_ext = set()
    for prio, e in enumerate(ranked):
        meta = e.metadata
        contributions: List[Dict[str, str]] = []
        if str(meta.provider or "").strip() and str(meta.id or "").strip():
            contributions.append({"provider": str(meta.provider).strip(),
                                  "id": str(meta.id).strip(),
                                  "url": str(meta.detail_url or "")})
        for item in list(meta.external_ids or []):
            if not isinstance(item, dict):
                continue
            p = str(item.get("provider") or "").strip()
            i = str(item.get("id") or item.get("external_id") or "").strip()
            if p and i:
                contributions.append({"provider": p, "id": i, "url": str(item.get("url") or "")})
        added_any = False
        for c in contributions:
            key = (c["provider"], c["id"])
            if key not in seen_ext:
                seen_ext.add(key)
                external_ids.append(c)
                added_any = True
        if contributions:
            add_source("external_ids", e.provider, contributions, prio, added_any)
    values["external_ids"] = external_ids

    # 8) 图片来源：poster_urls / fanart_candidates 并集保序
    posters: List[str] = []
    seen_p = set()
    for prio, e in enumerate(ranked):
        urls = [str(u).strip() for u in (e.metadata.poster_urls or []) if str(u).strip()]
        added = False
        for u in urls:
            if u not in seen_p:
                seen_p.add(u)
                posters.append(u)
                added = True
        if urls:
            add_source("poster_urls", e.provider, urls, prio, added)
    values["poster_urls"] = posters

    fanarts: List[ImageCandidate] = []
    seen_f = set()
    for prio, e in enumerate(ranked):
        items = []
        added = False
        for item in list(e.metadata.fanart_candidates or []):
            if isinstance(item, ImageCandidate):
                url = str(item.url or "").strip()
                if not url or url in seen_f:
                    continue
                seen_f.add(url)
                fanarts.append(ImageCandidate(url=url, width=int(item.width or 0),
                                              height=int(item.height or 0),
                                              description=str(item.description or "")))
                items.append({"url": url, "width": item.width, "height": item.height})
                added = True
        if items:
            add_source("fanart_candidates", e.provider, items, prio, added)
    values["fanart_candidates"] = fanarts

    # 9) extra 白名单 与 image_meta（高优先级优先，不深合并未知键）
    extra: Dict[str, Any] = {}
    for prio, e in enumerate(ranked):
        raw_extra = e.metadata.extra if isinstance(e.metadata.extra, dict) else {}
        contributed = {}
        for key in _EXTRA_WHITELIST:
            if key in raw_extra and key not in extra:
                extra[key] = copy.deepcopy(raw_extra[key])
                contributed[key] = copy.deepcopy(raw_extra[key])
        if contributed:
            add_source("extra", e.provider, contributed, prio, True)
    values["extra"] = extra

    image_meta: Dict[str, Any] = {}
    for prio, e in enumerate(ranked):
        raw_im = e.metadata.image_meta if isinstance(e.metadata.image_meta, dict) else {}
        for key, val in raw_im.items():
            if key not in image_meta:
                image_meta[key] = copy.deepcopy(val)
    values["image_meta"] = image_meta

    # 10) 主源 provider / id
    primary = ranked[0]
    for e in ranked:
        if str(e.metadata.id or "").strip():
            primary = e
            break
    values["provider"] = str(primary.provider or primary.metadata.provider or "")
    values["id"] = str(primary.metadata.id or "")

    metadata = Metadata(
        provider=values["provider"], id=values["id"], title=values["title"],
        original_title=values["original_title"], kind=values["kind"], is_tv=values["is_tv"],
        year=values["year"], premiered=values["premiered"], plot=values["plot"],
        genres=values["genres"], countries=values["countries"], languages=values["languages"],
        runtime=values["runtime"], rating=values["rating"], directors=values["directors"],
        actors=values["actors"], aka=values["aka"], tags=values["tags"],
        poster_urls=values["poster_urls"], fanart_candidates=values["fanart_candidates"],
        detail_url=values["detail_url"], episodes_count=values["episodes_count"],
        extra=values["extra"], number=values["number"], studio=values["studio"],
        publisher=values["publisher"], series=values["series"], external_ids=values["external_ids"],
        image_meta=values["image_meta"],
    )

    # 11) 用户锁定覆盖（永远最后应用）
    overrides_applied: List[str] = []
    parsed_overrides = _parse_overrides(overrides)
    valid_fields = set(Metadata.__dataclass_fields__.keys())
    for fname, (value, locked) in parsed_overrides.items():
        if not locked or fname not in valid_fields or fname in ("provider", "id"):
            continue
        setattr(metadata, fname, copy.deepcopy(value))
        overrides_applied.append(fname)
        sources.append({
            "field": fname, "provider": "user", "value": _serialize_value(value),
            "priority": -1, "fetched_at": now, "selected": True, "override": True,
        })
        if fname == "number":
            # 用户已锁定番号：视为人工裁决，解除因番号冲突导致的“必须人工确认”
            requires_manual = False

    return MergedMetadata(
        metadata=metadata,
        sources=sources,
        conflicts=conflicts,
        requires_manual=requires_manual,
        matched_providers=[e.provider for e in ranked],
        entries=ranked,
        overrides_applied=overrides_applied,
    )


def merged_to_work(merged: MergedMetadata, work_id: Optional[str] = None,
                   overrides: Any = None) -> Any:
    """把合并结果转成 entities.Work（含字段来源与覆盖记录，供 v0.8.0 持久化使用）。"""
    from ..entities import FieldSource, UserOverride, Work, work_from_metadata

    work = work_from_metadata(merged.metadata, work_id=work_id)
    grouped: Dict[str, List[FieldSource]] = {}
    for src in merged.sources:
        if src.get("override"):
            continue
        grouped.setdefault(str(src.get("field")), []).append(FieldSource(
            field=str(src.get("field")), provider=str(src.get("provider")),
            value=copy.deepcopy(src.get("value")), priority=int(src.get("priority") or 0),
            fetched_at=str(src.get("fetched_at") or ""),
        ))
    work.field_sources = grouped
    if overrides is not None:
        for fname, (value, locked) in _parse_overrides(overrides).items():
            work.overrides[fname] = UserOverride(field=fname, value=copy.deepcopy(value),
                                                 locked=bool(locked), updated_at=_now())
    return work
