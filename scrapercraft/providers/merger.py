# -*- coding: utf-8 -*-
"""候选去重分组与多源字段级合并（v0.8.0 U4 / v1.1 数据质量整改）。

- ``group_candidates``：按「同源同 id / 跨源番号一致 / 双方同年且标题精确相同」聚合；
  「标题互相包含 + 同年」的弱分组已移除，避免把不同作品拼在一起；
- ``merge_metadata``：字段级仲裁。每类字段有独立规则（官方源优先、勾选顺序回退）：
  日期组联动、rating<=0 无效、runtime 分钟容差、演员包含链、Genre/Tag 分开清洗、
  外部 ID 兼容 dict/list；番号冲突仍需人工确认；最后应用用户锁定覆盖。
  原始 Provider 值进入 sources，归一结果与采用原因进入 merge_report。
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .. import poster_sources, taxonomy
from ..models import ImageCandidate, Metadata, SearchResult
from ..naming import canonical_number, extract_code, guess_year, strip_number_prefix
from ..matching import normalize_title

# 标量文本字段：按字段级优先级取第一个非空（year/premiered 由日期组联动处理）
_TEXT_FIELDS = (
    "title", "original_title", "studio", "publisher", "series", "plot", "detail_url",
)
# 集合型列表（并集去重保序；genres/tags 由 taxonomy 单独清洗）
_UNORDERED_LIST_FIELDS = ("countries", "languages", "aka")
# extra 只合并白名单键
_EXTRA_WHITELIST = ("set", "season", "episode")

# 字段级优先级：官方源优先，未列出的 Provider 按勾选顺序回退。
# 不是所有字段共用一个 Provider 顺序（Q6）。
_OFFICIAL_FIRST: Tuple[str, ...] = ("fanza", "javbus", "javlibrary", "theporndb")
FIELD_PRIORITY: Dict[str, Tuple[str, ...]] = {
    "title": _OFFICIAL_FIRST,
    "original_title": _OFFICIAL_FIRST,
    "year": _OFFICIAL_FIRST,
    "premiered": _OFFICIAL_FIRST,
    "runtime": _OFFICIAL_FIRST,
    "studio": _OFFICIAL_FIRST,
    "publisher": _OFFICIAL_FIRST,
    "series": _OFFICIAL_FIRST,
    "plot": _OFFICIAL_FIRST,
    "actors": _OFFICIAL_FIRST,
    "genres": _OFFICIAL_FIRST,
    "tags": _OFFICIAL_FIRST,
    "rating": ("theporndb", "javlibrary", "fanza", "javbus"),
}
_FIELD_REASON: Dict[str, str] = {
    "title": "字段级优先级：官方源优先，勾选顺序回退",
    "original_title": "字段级优先级：官方源优先，勾选顺序回退",
    "studio": "独立字段：制作商口径，不跨字段填充、不翻译",
    "publisher": "独立字段：发行商口径，不跨字段填充、不翻译",
    "series": "字段级优先级：官方源优先，勾选顺序回退",
    "plot": "取优先级最高的非空完整简介，不截断",
    "detail_url": "字段级优先级：官方源优先，勾选顺序回退",
    "year": "由最终 premiered 年份联动校正",
    "premiered": "取格式合法的最高优先级日期，冲突逐源留痕",
    "runtime": "单位=分钟；取最高优先级有效值，差异>3分钟记冲突",
    "rating": "忽略 None 与 <=0；取最高优先级有效评分，不平均",
    "actors": "仅精确包含链取最大集合，否则只用主源署名；展示名仅在有他源独立署名精确背书时替换括号内别名；不做身份归并",
    "genres": "按外部 JSON 规则归一去重，保留主源显示写法",
    "tags": "独立 Tag 优先；无独立 Tag 时由最终归一化 Genre 回退；与 Genre 同内容也保留，不互相删除",
    "series": "字段级优先级：官方源优先，勾选顺序回退；不把 Studio/Publisher/演员/番号推定为系列",
    "number": "番号一致才合并；跨源番号冲突需人工确认",
}
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RUNTIME_TOLERANCE = 3


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _norm_token(value: Any) -> str:
    return " ".join(str(value or "").strip().split()).casefold()


def _same_number(a: Any, b: Any) -> bool:
    """跨源番号是否同一作品：按 canonical 比较（兼容前导零差异，如 BHG-59 / BHG-059）。"""
    ca, cb = canonical_number(a), canonical_number(b)
    return bool(ca and cb and ca == cb)


def normalize_candidate(item: SearchResult) -> Dict[str, Any]:
    """规范化单条搜索候选：标题、番号、年份（match_title 仅用于匹配/归组）。"""
    title = str(getattr(item, "title", "") or "")
    sub = str(getattr(item, "sub_title", "") or "")
    extra = getattr(item, "extra", None) or {}
    explicit_number = str(extra.get("number") or extra.get("code") or "") if isinstance(extra, dict) else ""
    number = extract_code(explicit_number) or explicit_number.strip().upper() or extract_code(title + " " + sub)
    year = str(getattr(item, "year", "") or "").strip() or guess_year(title)
    return {
        "title": title,
        "norm_title": normalize_title(title),
        "match_title": normalize_title(strip_number_prefix(title, number)),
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
                if _same_number(na["number"], nb["number"]):
                    union(i, j, weak=False)
                continue
            # 跨源规则：番号一致，或双方同年且标题精确相同（不再用标题互相包含）
            if _same_number(na["number"], nb["number"]):
                union(i, j, weak=False)
                continue
            ta, tb = na["match_title"], nb["match_title"]
            if ta and tb and ta == tb and na["year"] and nb["year"] and na["year"] == nb["year"]:
                union(i, j, weak=False)

    members: Dict[int, List[int]] = {}
    for i in range(n):
        members.setdefault(find(i), []).append(i)

    groups: List[CandidateGroup] = []
    for root in sorted(members, key=lambda r: members[r][0]):
        idxs = members[root]
        # 弱分组规则已移除：现在所有分组都由强身份规则产生（番号一致 / 同年精确同名）
        weak = False

        cands = [items[i] for i in idxs]
        providers: List[str] = []
        numbers: List[str] = []
        number_keys = set()
        years: List[str] = []
        for i in idxs:
            p = str(items[i].provider or "")
            if p and p not in providers:
                providers.append(p)
            if norms[i]["number"]:
                # 冲突以 canonical 判断（前导零差异不算冲突），展示保留首个原写法
                n_key = canonical_number(norms[i]["number"]) or norms[i]["number"]
                if n_key not in number_keys:
                    number_keys.add(n_key)
                    numbers.append(norms[i]["number"])
            if norms[i]["year"] and norms[i]["year"] not in years:
                years.append(norms[i]["year"])
        flags: List[str] = []
        if len(number_keys) > 1:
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
    # 字段来源与仲裁报告：采用值 / 各源原始值 / 采用原因 / 归一结果
    merge_report: Dict[str, Any] = field(default_factory=dict)
    # 成员级身份校验：查询有番号时，逐成员用自身番号比对，不合格者不参与合并
    member_validation: Dict[str, Any] = field(default_factory=dict)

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


def _valid_date(value: Any) -> bool:
    text = str(value or "").strip()
    if not _DATE_RE.match(text):
        return False
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def _ranked_for_field(ranked: Sequence[MergedEntry], fld: str,
                      rank_map: Dict[str, int],
                      priority_map: Optional[Dict[str, Tuple[str, ...]]] = None
                      ) -> List[Tuple[int, MergedEntry]]:
    """字段级排序：官方源优先，未列入字段规则的 Provider 按勾选顺序回退。"""
    priority_map = priority_map or FIELD_PRIORITY
    seq = priority_map.get(fld, _OFFICIAL_FIRST)

    def key(item: Tuple[int, MergedEntry]) -> Tuple[int, int, int]:
        prio, entry = item
        provider = str(entry.provider or "")
        try:
            official = seq.index(provider)
        except ValueError:
            official = len(seq)
        base = rank_map.get(provider, len(rank_map) + prio)
        return (official, base, prio)

    return sorted(enumerate(ranked), key=key)


def _set_of(values: Iterable[Any]) -> set:
    return {k for k in (_norm_token(v) for v in (values or [])) if k}


def _is_containment_chain(lists: Sequence[List[str]]) -> bool:
    """所有非空列表按规范化集合构成包含链（两两可比）才允许取最大集合。"""
    sets = [_set_of(v) for v in lists if v]
    sets.sort(key=len)
    for i in range(len(sets) - 1):
        if not sets[i].issubset(sets[i + 1]):
            return False
    return True


def _ordered_union(lists: Sequence[List[str]]) -> List[str]:
    """按最小集合先行的原始顺序取并集，保持既有演员顺序语义。"""
    out: List[str] = []
    seen = set()
    for raw in lists:
        for name in raw:
            key = _norm_token(name)
            if key and key not in seen:
                seen.add(key)
                out.append(name)
    return out


# 只识别“整条署名末尾只有一个括号组”的形式；嵌套/多组/中途括号一律不处理。
_BRACKETED_NAME_RE = re.compile(r"^(?P<main>[^（）()]+?)\s*[（(](?P<alias>[^（）()]+?)[）)]\s*$")


def _has_brackets(text: str) -> bool:
    return any(ch in text for ch in "（）()")


def resolve_actor_display_names(
        selected: Sequence[str],
        actor_lists: Sequence[Tuple[int, str, List[str]]],
) -> Tuple[List[str], Dict[str, Any]]:
    """只解析最终展示名，不做演员身份归并，也不改任何来源原始署名。

    窄规则：某来源给出“主名称（括号内别名）”，另一个来源给出**完全等于**
    括号内内容的独立署名（自身不带括号）时，该条最终展示名采用独立署名。
    证据不足、存在同名歧义或形式不符合时一律原样保留。
    """
    result = [str(x).strip() for x in (selected or []) if str(x or "").strip()]
    detail: Dict[str, Any] = {"applied": False, "resolved": []}
    if len(actor_lists) < 2 or not result:
        return result, detail

    # 独立署名：其它来源中自身不带括号的名字 → 提供该名字的来源列表
    independent: Dict[str, List[str]] = {}
    for _prio, provider, names in actor_lists:
        for name in names:
            text = str(name or "").strip()
            if text and not _has_brackets(text):
                providers = independent.setdefault(text, [])
                if provider not in providers:
                    providers.append(provider)

    occupied = set(result)
    for idx, name in enumerate(result):
        match = _BRACKETED_NAME_RE.match(name)
        if not match:
            continue
        main = match.group("main").strip()
        alias = match.group("alias").strip()
        if not main or not alias or alias not in independent:
            continue
        # 提供括号署名的来源自身不算“独立证据”
        bracket_sources = {provider for _p, provider, names in actor_lists if name in names}
        witnesses = [p for p in independent[alias] if p not in bracket_sources]
        if not witnesses:
            continue
        # 已有同名演员时替换会造成重复/歧义，不猜测
        if alias in occupied and alias != name:
            continue
        result[idx] = alias
        occupied.discard(name)
        occupied.add(alias)
        detail["resolved"].append({
            "from": name, "to": alias,
            "evidence_provider": witnesses[0],
            "rule": "括号内别名由他源独立署名精确匹配",
        })
    detail["applied"] = bool(detail["resolved"])
    return result, detail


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
                   overrides: Any = None,
                   field_priorities: Optional[Dict[str, Sequence[str]]] = None) -> MergedMetadata:
    """按字段级规则合并；内置官方源优先，勾选顺序回退，用户配置字段优先级可覆盖。"""
    valid_entries = [e for e in (entries or []) if isinstance(e, MergedEntry)
                     and isinstance(e.metadata, Metadata)]
    if not valid_entries:
        raise ValueError("merge_metadata 需要至少一个 MergedEntry")
    rank_map: Dict[str, int] = {}
    if priorities:
        rank_map = {str(k): i for i, k in enumerate(priorities)}
    priority_map = dict(FIELD_PRIORITY)
    for key, seq in (field_priorities or {}).items():
        name = str(key or "").strip()
        if name and isinstance(seq, (list, tuple)):
            cleaned_seq = tuple(str(x) for x in seq if str(x).strip())
            if cleaned_seq:
                priority_map[name] = cleaned_seq

    def ranked_field(fld: str, _unused: Any = None) -> List[Tuple[int, MergedEntry]]:
        return _ranked_for_field(ranked, fld, rank_map, priority_map)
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

    # 1) 番号（强标识，冲突否决）；前导零差异（BHG-59 / BHG-059）不算冲突
    number_values: List[str] = []
    number_keys = set()
    selected_number = ""
    selected_number_provider = ""
    for prio, e in enumerate(ranked):
        raw = _number_of(e.metadata)
        if raw:
            n_key = canonical_number(raw) or raw
            if n_key not in number_keys:
                number_keys.add(n_key)
                number_values.append(raw)
            if not selected_number:
                selected_number = raw
                selected_number_provider = e.provider
            add_source("number", e.provider, raw, prio, raw == selected_number)
    if len(number_keys) > 1:
        conflicts["number"] = list(number_values)
        requires_manual = True
    values["number"] = selected_number

    # 2) 标量文本字段：字段级优先级（官方源优先，勾选顺序回退）
    for fld in _TEXT_FIELDS:
        ordered = ranked_field(fld)
        chosen = ""
        chosen_prio = -1
        distinct: List[str] = []
        for prio, e in ordered:
            text = str(_field_value(e.metadata, fld) or "").strip()
            if not text:
                continue
            if not chosen:
                chosen, chosen_prio = text, prio
            if text not in distinct:
                distinct.append(text)
        for prio, e in ordered:
            text = str(_field_value(e.metadata, fld) or "").strip()
            if text:
                add_source(fld, e.provider, text, prio, prio == chosen_prio)
        if len(distinct) > 1:
            conflicts[fld] = list(distinct)
        values[fld] = chosen

    # 3) 日期组：premiered 取合法最高优先级值；year 与 premiered 联动
    date_order = ranked_field("premiered")
    valid_dates: List[str] = []
    for prio, e in date_order:
        text = str(_field_value(e.metadata, "premiered") or "").strip()
        if not text:
            continue
        add_source("premiered", e.provider, text, prio, _valid_date(text) and text not in valid_dates)
        if _valid_date(text) and text not in valid_dates:
            valid_dates.append(text)
    selected_premiered = valid_dates[0] if valid_dates else ""
    if len(valid_dates) > 1:
        conflicts["premiered"] = list(valid_dates)
    values["premiered"] = selected_premiered

    derived_year = selected_premiered[:4] if selected_premiered else ""
    year_order = ranked_field("year")
    raw_years: List[str] = []
    for prio, e in year_order:
        text = str(_field_value(e.metadata, "year") or "").strip()
        if not text:
            continue
        add_source("year", e.provider, text, prio, not derived_year or text == derived_year)
        if text not in raw_years:
            raw_years.append(text)
    if derived_year:
        values["year"] = derived_year
        if any(y != derived_year for y in raw_years if y):
            conflicts["year"] = raw_years + ([derived_year] if derived_year not in raw_years else [])
    else:
        values["year"] = raw_years[0] if raw_years else ""

    # 4) kind / is_tv
    kind = str(ranked[0].metadata.kind or "movie").strip() or "movie"
    values["kind"] = kind
    values["is_tv"] = kind == "tv" or bool(ranked[0].metadata.is_tv)

    # 5) 数值：runtime（分钟）取有效值并记录容差外冲突；rating<=0 视为无效
    for fld in ("runtime", "episodes_count"):
        ordered = ranked_field(fld)
        chosen = 0
        chosen_prio = -1
        nums: List[int] = []
        for prio, e in ordered:
            try:
                num = int(_field_value(e.metadata, fld) or 0)
            except (TypeError, ValueError):
                num = 0
            if num <= 0:
                continue
            if nums:
                nums.append(num)
            else:
                nums = [num]
            if chosen_prio < 0:
                chosen, chosen_prio = num, prio
            add_source(fld, e.provider, num, prio, prio == chosen_prio)
        if fld == "runtime" and nums and (max(nums) - min(nums)) > _RUNTIME_TOLERANCE:
            conflicts["runtime"] = nums
        values[fld] = chosen

    rating: Optional[float] = None
    rating_prio = -1
    valid_ratings: List[float] = []
    for prio, e in ranked_field("rating"):
        raw = _field_value(e.metadata, "rating")
        if raw is None or raw == "":
            continue
        try:
            r = float(raw)
        except (TypeError, ValueError):
            continue
        if r <= 0 or r > 10:
            continue
        if r not in valid_ratings:
            valid_ratings.append(r)
        if rating_prio < 0:
            rating, rating_prio = r, prio
        add_source("rating", e.provider, r, prio, prio == rating_prio)
    if len(valid_ratings) > 1:
        conflicts["rating"] = list(valid_ratings)
    values["rating"] = rating

    # 6) 演员：只有构成精确包含链才取最大集合，否则只用演员主源；不做身份归并
    actor_order = ranked_field("actors")
    actor_lists: List[Tuple[int, str, List[str]]] = []
    for prio, e in actor_order:
        raw_list = [str(x).strip() for x in (_field_value(e.metadata, "actors") or []) if str(x).strip()]
        if raw_list:
            actor_lists.append((prio, e.provider, raw_list))
    actor_sets = [_set_of(v) for _p, _n, v in actor_lists]
    chained = _is_containment_chain([v for _p, _n, v in actor_lists])
    if chained:
        actor_value = _ordered_union([v for _p, _n, v in actor_lists])[:30]
    else:
        actor_value = list(actor_lists[0][2])[:30] if actor_lists else []
    # 原始署名先入 sources（只读快照，后续展示名解析不改写它）
    for prio, provider, raw_list in actor_lists:
        add_source("actors", provider, raw_list, prio, prio == actor_lists[0][0])
    if len({frozenset(s) for s in actor_sets}) > 1:
        conflicts["actors"] = ["%s: %s" % (provider, "、".join(v)) for _p, provider, v in actor_lists]
    # 展示名解析独立于身份仲裁：只在有他源独立署名背书时替换，否则原样保留
    actor_display: Dict[str, Any] = {"applied": False, "resolved": []}
    if actor_lists:
        actor_value, actor_display = resolve_actor_display_names(actor_value, actor_lists)
    values["actors"] = actor_value

    # 6b) 导演保持原有跨源去重追加（本次不调整导演规则）
    directors: List[str] = []
    seen_dir = set()
    for prio, e in enumerate(ranked):
        raw_list = [str(x).strip() for x in (_field_value(e.metadata, "directors") or []) if str(x).strip()]
        if not raw_list:
            continue
        added = False
        for name in raw_list:
            key = _norm_token(name)
            if key and key not in seen_dir:
                seen_dir.add(key)
                if len(directors) < 20:
                    directors.append(name)
                    added = True
        add_source("directors", e.provider, raw_list, prio, added)
    values["directors"] = directors

    # 6c) Genre / Tag 独立清洗：原始值留在 sources；Tag 优先独立值，否则由最终 Genre 回退
    genre_raw: List[str] = []
    tag_raw: List[str] = []
    tag_raw_by_provider: List[Tuple[int, str, List[str]]] = []
    for prio, e in ranked_field("genres"):
        raw_list = [str(x).strip() for x in (_field_value(e.metadata, "genres") or []) if str(x).strip()]
        if raw_list:
            genre_raw.extend(raw_list)
            add_source("genres", e.provider, raw_list, prio, False)
    for prio, e in ranked_field("tags"):
        raw_list = [str(x).strip() for x in (_field_value(e.metadata, "tags") or []) if str(x).strip()]
        if raw_list:
            tag_raw.extend(raw_list)
            tag_raw_by_provider.append((prio, e.provider, raw_list))
            add_source("tags", e.provider, raw_list, prio, False)

    values["genres"] = taxonomy.normalize_genres(genre_raw)

    # 判断“独立 Tag”：某来源的 tag 集合不等于它自己的 genre 集合（曾经 tags=list(genres) 不算独立）
    independent_tag_values: List[str] = []
    tag_providers: List[str] = []
    for _prio, provider, raw_list in tag_raw_by_provider:
        entry = next((e for e in valid_entries if e.provider == provider), None)
        if entry is None:
            continue
        own_genres = {taxonomy.normalize_key(v) for v in (_field_value(entry.metadata, "genres") or [])}
        own_tags = {taxonomy.normalize_key(v) for v in raw_list}
        if own_tags and own_tags != own_genres:
            independent_tag_values.extend(raw_list)
            if provider not in tag_providers:
                tag_providers.append(provider)
    if independent_tag_values:
        values["tags"] = taxonomy.normalize_tags(independent_tag_values, allow_genre_fallback=False)
        tag_origin: Dict[str, Any] = {"source": "independent", "providers": tag_providers}
    else:
        # 无独立 Tag：由最终归一化 Genre 生成，内容相同也照样写入 NFO
        values["tags"] = list(values["genres"])
        tag_origin = {"source": "genre_fallback", "providers": []}

    for fld in ("genres", "tags"):
        final_keys = {taxonomy.normalize_key(v) for v in values[fld]}
        for src in sources:
            if src.get("field") != fld or src.get("override"):
                continue
            if fld == "tags" and tag_origin["source"] == "genre_fallback":
                src["selected"] = False
                continue
            raw_vals = src.get("value") if isinstance(src.get("value"), list) else [src.get("value")]
            src["selected"] = any(taxonomy.normalize_key(v) in final_keys for v in raw_vals)

    # 6d) 其它集合型列表（国家/语言/别名）并集去重保序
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
        raw_ext = meta.external_ids
        # 兼容两种 Provider 返回格式：list[{"provider","id"}] 与 dict{provider: id}
        if isinstance(raw_ext, dict):
            ext_items: List[Tuple[str, Any]] = list(raw_ext.items())
        elif isinstance(raw_ext, (list, tuple)):
            ext_items = []
            for item in raw_ext:
                if isinstance(item, dict):
                    ext_items.append((str(item.get("provider") or ""), item))
                else:
                    ext_items.append(("", item))
        else:
            ext_items = []
        for key, item in ext_items:
            if isinstance(item, dict):
                p = str(item.get("provider") or key or "").strip()
                i = str(item.get("id") or item.get("external_id") or "").strip()
                url = str(item.get("url") or "")
            else:
                p, i, url = str(key).strip(), str(item or "").strip(), ""
            if p and i:
                contributions.append({"provider": p, "id": i, "url": url})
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
    # 去水印排序：官方无水印原图优先，JAVDB 带站名水印的整张封面仅作兜底（组内保序）。
    values["poster_urls"] = poster_sources.order_poster_candidates(posters)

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

    # 11) 统一清洗（幂等；单源路径复用同一函数），先于人工覆盖，避免改写用户锁定值
    metadata, cleaned = taxonomy.normalize_metadata(metadata)
    cleaned.setdefault("tags", {})["source"] = tag_origin["source"]
    cleaned["tags"]["providers"] = list(tag_origin["providers"])

    # 12) 用户锁定覆盖（永远最后应用）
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

    # 13) 生成可追溯的只读合并报告（覆盖字段以最终值为准）
    if "genres" in overrides_applied:
        cleaned["genres"]["normalized"] = list(metadata.genres or [])
    if "tags" in overrides_applied:
        cleaned["tags"]["normalized"] = list(metadata.tags or [])
    field_report: Dict[str, Any] = {}
    for src in sources:
        fld = str(src.get("field") or "")
        item = field_report.setdefault(fld, {
            "selected": None, "selected_provider": "", "reason": _FIELD_REASON.get(fld, "字段级优先级"),
            "sources": [],
        })
        item["sources"].append({
            "provider": src.get("provider"), "priority": src.get("priority"),
            "value": src.get("value"), "selected": bool(src.get("selected")),
            "override": bool(src.get("override")),
        })
        if src.get("override") or (src.get("selected") and item["selected"] is None):
            item["selected"] = src.get("value")
            item["selected_provider"] = str(src.get("provider") or "")
    # Tag 的最终采用值：独立 Tag 或由最终 Genre 回退；原始 sources 不变
    if "tags" not in overrides_applied:
        tag_item = field_report.setdefault("tags", {
            "selected": None, "selected_provider": "",
            "reason": _FIELD_REASON["tags"], "sources": [],
        })
        tag_item["selected"] = list(metadata.tags or [])
        tag_item["selected_provider"] = (
            "genre_fallback" if tag_origin["source"] == "genre_fallback"
            else "/".join(tag_origin["providers"])
        )
        tag_item["reason"] = "%s；采用方式：%s" % (
            _FIELD_REASON["tags"], tag_origin["source"])

    # 展示名解析只改报告中的“最终采用值”，sources 仍是各 Provider 原始署名
    if actor_display.get("applied") and "actors" not in overrides_applied:
        actor_item = field_report.setdefault("actors", {
            "selected": None, "selected_provider": "",
            "reason": _FIELD_REASON["actors"], "sources": [],
        })
        actor_item["selected"] = list(metadata.actors or [])
        actor_item["selected_provider"] = actor_display["resolved"][0]["evidence_provider"]
        actor_item["reason"] = "%s；展示名解析：%s" % (
            _FIELD_REASON["actors"],
            "；".join("%s→%s（证据来源 %s）" % (r["from"], r["to"], r["evidence_provider"])
                     for r in actor_display["resolved"]),
        )

    merge_report = {
        "version": 1,
        "generated_at": now,
        "providers": [e.provider for e in ranked],
        "fields": field_report,
        "actor_display": copy.deepcopy(actor_display),
        "conflicts": copy.deepcopy(conflicts),
        "cleaned": cleaned,
        "rules_digest": taxonomy.format_rules_digest(),
        "overrides_applied": list(overrides_applied),
    }

    return MergedMetadata(
        metadata=metadata,
        sources=sources,
        conflicts=conflicts,
        requires_manual=requires_manual,
        matched_providers=[e.provider for e in ranked],
        entries=ranked,
        overrides_applied=overrides_applied,
        merge_report=merge_report,
    )


def format_merge_summary(merged: Any) -> str:
    """生成一行合并摘要，供日志展示（不修改任何数据）。"""
    if merged is None:
        return ""
    report = getattr(merged, "merge_report", None) or {}
    fields = report.get("fields") or {}
    parts: List[str] = []
    for fld in ("genres", "tags", "actors", "premiered", "runtime", "rating", "studio", "publisher"):
        item = fields.get(fld) or {}
        selected = item.get("selected")
        provider = item.get("selected_provider") or ""
        if selected is None:
            continue
        if isinstance(selected, list):
            text = "/".join(str(v) for v in selected)
        else:
            text = str(selected)
        parts.append("%s ← %s%s" % (fld, provider or "?", text[:40]))
    conflicts = getattr(merged, "conflicts", None) or {}
    if conflicts:
        parts.append("冲突：" + "、".join(sorted(conflicts.keys())))
    return "；".join(parts)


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
