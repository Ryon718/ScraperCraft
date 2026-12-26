# -*- coding: utf-8 -*-
"""统一作品 / 媒体文件实体（v0.8.0 U2）。

设计目标：
- ``Work`` 以 UUID 文本为主键（不以番号作为主键），保存合并后的元数据、别名、
  外部 ID、字段级来源（``field_sources``）与用户覆盖/锁定（``overrides``）；
- ``MediaFile`` 记录本地视频文件（一个 Work 可关联多个文件/版本）；
- ``Metadata`` 与 ``Work`` 可通过 ``work_from_metadata`` / ``work_to_metadata`` 往返；
- ``apply_overrides`` 在合并最后一步执行：``locked=True`` 的用户字段永远覆盖自动值，
  不参与后续自动更新（不会被任何 Provider 合并覆盖）。

仅依赖 models.py，不依赖具体数据源或数据库实现。
"""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from .models import ImageCandidate, Metadata

# Metadata 字段 -> Work 字段（work_from_metadata / work_to_metadata 使用）
_META_TO_WORK = {
    "title": "title",
    "original_title": "original_title",
    "kind": "kind",
    "is_tv": "is_tv",
    "year": "year",
    "premiered": "release_date",
    "plot": "plot",
    "genres": "genres",
    "countries": "countries",
    "languages": "languages",
    "runtime": "runtime",
    "rating": "rating",
    "directors": "directors",
    "actors": "actors",
    "aka": "aliases",
    "tags": "tags",
    "poster_urls": "poster_urls",
    "fanart_candidates": "fanart_candidates",
    "detail_url": "detail_url",
    "episodes_count": "episodes_count",
    "extra": "extra",
    "number": "number",
    "studio": "studio",
    "publisher": "publisher",
    "series": "series",
    "image_meta": "image_meta",
}

_LIST_FIELDS = ("genres", "countries", "languages", "directors", "actors", "aliases",
                "tags", "poster_urls")
_STR_FIELDS = ("title", "original_title", "kind", "year", "release_date", "plot",
               "studio", "publisher", "series", "number", "detail_url")
# 允许用户覆盖/锁定的字段（排除标识、来源、覆盖记录与时间戳等内部字段）
OVERRIDABLE_FIELDS = (
    "number", "title", "original_title", "aliases", "kind", "is_tv", "year",
    "release_date", "runtime", "rating", "plot", "studio", "publisher", "series",
    "genres", "countries", "languages", "tags", "directors", "actors",
    "poster_urls", "fanart_candidates", "detail_url", "episodes_count",
    "image_meta", "extra",
)


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _new_id() -> str:
    return uuid.uuid4().hex


@dataclass
class ExternalId:
    """数据源外部 ID（如 tmdb=123 / imdb=tt... / douban=1291546）。"""

    provider: str
    external_id: str
    url: str = ""
    is_primary: bool = False


@dataclass
class FieldSource:
    """字段级来源记录（某字段的值由哪个 Provider 提供、优先级与抓取时间）。"""

    field: str
    provider: str
    value: Any = None
    priority: int = 0
    fetched_at: str = ""


@dataclass
class UserOverride:
    """用户手工覆盖/锁定字段（locked=True 时自动合并永远不得覆盖）。"""

    field: str
    value: Any = None
    locked: bool = True
    note: str = ""
    updated_at: str = ""


@dataclass
class Work:
    """统一作品实体（UUID 主键）。"""

    work_id: str = field(default_factory=_new_id)
    number: str = ""
    title: str = ""
    original_title: str = ""
    aliases: List[str] = field(default_factory=list)
    kind: str = "movie"
    is_tv: bool = False
    year: str = ""
    release_date: str = ""
    runtime: int = 0
    rating: Optional[float] = None
    plot: str = ""
    studio: str = ""
    publisher: str = ""
    series: str = ""
    genres: List[str] = field(default_factory=list)
    countries: List[str] = field(default_factory=list)
    languages: List[str] = field(default_factory=list)
    directors: List[str] = field(default_factory=list)
    actors: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    poster_urls: List[str] = field(default_factory=list)
    fanart_candidates: List[ImageCandidate] = field(default_factory=list)
    detail_url: str = ""
    episodes_count: int = 0
    image_meta: Dict[str, Any] = field(default_factory=dict)
    extra: Dict[str, Any] = field(default_factory=dict)
    # 只读合并仲裁报告：采用值 / 各源原始值 / 采用原因 / 归一结果
    merge_report: Dict[str, Any] = field(default_factory=dict)
    external_ids: Dict[str, ExternalId] = field(default_factory=dict)
    field_sources: Dict[str, List[FieldSource]] = field(default_factory=dict)
    overrides: Dict[str, UserOverride] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""


@dataclass
class MediaFile:
    """本地媒体文件（一个作品可关联多个画质/编码/字幕版本）。"""

    path: str = ""
    file_id: str = field(default_factory=_new_id)
    work_id: str = ""
    source_dir: str = ""
    size: int = 0
    mtime: float = 0.0
    fingerprint: str = ""
    role: str = "primary"      # primary | version
    status: str = "active"
    task_id: Optional[int] = None


def _external_from_metadata(meta: Metadata) -> Dict[str, ExternalId]:
    out: Dict[str, ExternalId] = {}
    entries = list(getattr(meta, "external_ids", None) or [])
    for item in entries:
        if not isinstance(item, dict):
            continue
        provider = str(item.get("provider") or "").strip()
        ext_id = str(item.get("id") or item.get("external_id") or "").strip()
        if not provider or not ext_id:
            continue
        out[provider] = ExternalId(
            provider=provider,
            external_id=ext_id,
            url=str(item.get("url") or ""),
            is_primary=bool(item.get("is_primary")) or (
                provider == str(meta.provider or "") and ext_id == str(meta.id or "")
            ),
        )
    main_provider = str(meta.provider or "").strip()
    main_id = str(meta.id or "").strip()
    if main_provider and main_id and main_provider not in out:
        out[main_provider] = ExternalId(
            provider=main_provider,
            external_id=main_id,
            url=str(meta.detail_url or ""),
            is_primary=True,
        )
    if out and not any(x.is_primary for x in out.values()):
        if main_provider in out:
            out[main_provider].is_primary = True
        else:
            next(iter(out.values())).is_primary = True
    return out


def _value_present(field_name: str, value: Any) -> bool:
    if field_name in _LIST_FIELDS:
        return bool(value)
    if field_name == "rating":
        return value is not None
    if field_name == "runtime" or field_name == "episodes_count":
        return bool(value)
    if field_name in ("image_meta", "extra"):
        return bool(value)
    if field_name == "fanart_candidates":
        return bool(value)
    if field_name == "is_tv":
        return bool(value)
    return bool(str(value or "").strip())


def work_from_metadata(meta: Metadata, *, work_id: Optional[str] = None,
                       priority: int = 0) -> Work:
    """把单个数据源的 Metadata 转成 Work（并记录字段来源）。"""
    if not isinstance(meta, Metadata):
        raise TypeError("work_from_metadata 需要 Metadata 实例")
    now = _now_text()
    work = Work(work_id=str(work_id) if work_id else _new_id(), created_at=now, updated_at=now)
    for meta_name, work_name in _META_TO_WORK.items():
        value = getattr(meta, meta_name, None)
        if work_name in _LIST_FIELDS:
            if work_name == "fanart_candidates":
                value = [copy.deepcopy(c) for c in (value or [])]
            else:
                value = [str(x) for x in (value or []) if str(x) != ""]
        elif work_name in ("image_meta", "extra"):
            value = copy.deepcopy(value) if isinstance(value, dict) else {}
        setattr(work, work_name, value)
    # runtime / episodes_count 强转 int，rating 保持 float/None
    try:
        work.runtime = int(work.runtime or 0)
    except (TypeError, ValueError):
        work.runtime = 0
    try:
        work.episodes_count = int(work.episodes_count or 0)
    except (TypeError, ValueError):
        work.episodes_count = 0
    if work.rating is not None:
        try:
            work.rating = float(work.rating)
        except (TypeError, ValueError):
            work.rating = None
    work.external_ids = _external_from_metadata(meta)
    provider = str(meta.provider or "")
    work.field_sources = {}
    for work_name in _META_TO_WORK.values():
        value = getattr(work, work_name)
        if _value_present(work_name, value):
            work.field_sources[work_name] = [FieldSource(
                field=work_name, provider=provider, value=copy.deepcopy(value),
                priority=int(priority), fetched_at=now,
            )]
    return work


def apply_overrides(work: Work) -> Work:
    """返回应用了用户锁定覆盖字段的新 Work（不修改原对象，幂等）。

    仅 ``locked=True`` 的覆盖生效；``locked=False`` 视为记录但不覆盖自动值。
    """
    if not work.overrides:
        return copy.deepcopy(work)
    result = copy.deepcopy(work)
    valid = set(OVERRIDABLE_FIELDS)
    for name, override in work.overrides.items():
        if not isinstance(override, UserOverride):
            continue
        if not override.locked or name not in valid:
            continue
        if name in ("fanart_candidates", "extra", "image_meta"):
            setattr(result, name, copy.deepcopy(override.value))
        else:
            setattr(result, name, copy.deepcopy(override.value))
    return result


def work_to_metadata(work: Work) -> Metadata:
    """把 Work（先应用锁定覆盖）转回 Metadata，供 NFO / 引擎复用。"""
    applied = apply_overrides(work)
    external_ids: List[Dict[str, str]] = []
    primary_provider = ""
    primary_id = ""
    ordered = sorted(
        applied.external_ids.values(),
        key=lambda x: (0 if getattr(x, "is_primary", False) else 1),
    )
    for ext in ordered:
        if not isinstance(ext, ExternalId):
            continue
        entry: Dict[str, str] = {"provider": str(ext.provider or ""), "id": str(ext.external_id or "")}
        if ext.url:
            entry["url"] = str(ext.url)
        external_ids.append(entry)
        if not primary_provider and ext.provider:
            primary_provider = str(ext.provider)
            primary_id = str(ext.external_id)
    return Metadata(
        provider=primary_provider,
        id=primary_id,
        title=str(applied.title or ""),
        original_title=str(applied.original_title or ""),
        kind=str(applied.kind or "movie"),
        is_tv=bool(applied.is_tv),
        year=str(applied.year or ""),
        premiered=str(applied.release_date or ""),
        plot=str(applied.plot or ""),
        genres=list(applied.genres or []),
        countries=list(applied.countries or []),
        languages=list(applied.languages or []),
        runtime=int(applied.runtime or 0),
        rating=applied.rating,
        directors=list(applied.directors or []),
        actors=list(applied.actors or []),
        aka=list(applied.aliases or []),
        tags=list(applied.tags or []),
        poster_urls=list(applied.poster_urls or []),
        fanart_candidates=copy.deepcopy(applied.fanart_candidates or []),
        detail_url=str(applied.detail_url or ""),
        episodes_count=int(applied.episodes_count or 0),
        extra=copy.deepcopy(applied.extra or {}),
        number=str(applied.number or ""),
        studio=str(applied.studio or ""),
        publisher=str(applied.publisher or ""),
        series=str(applied.series or ""),
        external_ids=external_ids,
        image_meta=copy.deepcopy(applied.image_meta or {}),
    )
