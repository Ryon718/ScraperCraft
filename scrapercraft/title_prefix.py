# -*- coding: utf-8 -*-
"""Emby 标题统一编号前缀（日本 JAV + 欧美成人影片）。

规则（仅在 NFO 自动生成时调用，手动编辑 NFO 保持原样）：
- 日本 JAV：使用标准番号（如 SNOS-469 / IPX-123 / SSIS-001 / ABP-123 / FC2-PPV-1234567）；
- 欧美成人影片：IMDb ID（tt1234567）优先，其次主数据源/ThePornDB 稳定短作品 ID，
  再次经过校验的数据源显式编号（如 sku），最后使用元数据 `number`（含 ThePornDB 按
  站点+日期生成的番号，如 Vixen.26.12.23，保留原始大小写）；绝不使用演员/片商/数据库主键/任务 ID；
  标准 UUID 形式的内部主键同样不作为编号前缀（改由 number 提供可读番号）；
- title = 编号 + 空格 + 中文标题（中文缺失回退原标题）；已存在相同编号前缀时不重复添加；
- originaltitle 原样保留原始标题；sorttitle 在存在可靠编号时使用编号本身；
- 无可靠编号时保持原标题，不生成虚假编号，不改动 overview / 图片 / provider IDs。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .models import Metadata
from .naming import strip_number_prefix

# 日本 JAV 标准番号：要求显式连字符（或 FC2 形态），避免把年份/纯数字/普通词误当番号
_FC2_RE = re.compile(r"^FC2(?:[-_ ]?PPV)?[-_ ]?(\d{5,8})$", re.I)
# 例：SNOS-469 / SSIS-001 / ABP-123 / T28-123 / 200GANA-1234 / HEYZO-1234
_JAV_DASH_RE = re.compile(
    r"^((?:\d{1,4}[A-Za-z]{2,10})|(?:[A-Za-z]{1,10}\d{0,4}))[-_](\d{2,7})$"
)
_IMDB_RE = re.compile(r"^tt\d{7,10}$", re.I)
# ThePornDB 等数据源稳定作品 ID：允许 8 位 hex / 短 ID，必须有字母（排除纯数字主键）。
# 标准 UUID（8-4-4-4-12 十六进制）属于数据源内部主键，不作为标题编号前缀展示。
_TPDB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{5,63}$")
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
# 其他显式作品编号：需包含字母与数字，支持连字符/点/下划线
_OTHER_CODE_RE = re.compile(r"^(?=[A-Za-z0-9._-]{3,64}$)(?=.*[A-Za-z])(?=.*\d)[A-Za-z0-9][A-Za-z0-9._-]*$")
# ThePornDB 按站点+日期生成的番号（如 Vixen.26.12.23 / BrazzersExxtra.25.08.26）
_DERIVED_DATE_CODE_RE = re.compile(r"\.\d{2}\.\d{2}\.\d{2}$")

_JAV_PROVIDERS = {"fanza", "javbus", "javdb", "javlibrary"}
_WESTERN_PROVIDERS = {"theporndb", "theporndb_ext"}
_NON_JAV_PROVIDERS = {"douban", "bangumi", "tmdb", "madouqu", "madouqu_ext"}


def normalize_jav_number(value: Any) -> str:
    """校验并规范化日本 JAV 标准番号；非标准番号返回空串（不猜测、不补造）。"""
    raw = str(value or "").strip()
    if not raw:
        return ""
    fc2 = _FC2_RE.match(raw)
    if fc2:
        text = re.sub(r"[\s_]+", "-", raw.upper())
        return text
    match = _JAV_DASH_RE.match(raw)
    if not match:
        return ""
    prefix, digits = match.group(1).upper(), match.group(2)
    return "%s-%s" % (prefix, digits)


def _provider_list(meta: Metadata) -> List[str]:
    providers: List[str] = []

    def add(value: Any) -> None:
        text = str(value or "").strip().lower()
        if text and text not in providers:
            providers.append(text)

    add(getattr(meta, "provider", ""))
    raw_ext = getattr(meta, "external_ids", None)
    if isinstance(raw_ext, dict):
        for key in raw_ext.keys():
            add(key)
    elif isinstance(raw_ext, (list, tuple)):
        for item in raw_ext:
            if isinstance(item, dict):
                add(item.get("provider"))
    return providers


def _is_blocked_jav_provider(name: str) -> bool:
    return name in _NON_JAV_PROVIDERS or name.startswith("madouqu") or name.startswith("douban") \
        or name.startswith("bangumi") or name.startswith("tmdb")


def is_jav_metadata(meta: Metadata) -> bool:
    """是否按日本 JAV 规则解析番号前缀（排除豆瓣等普通影片与麻豆趣）。"""
    providers = _provider_list(meta)
    if any(p in _JAV_PROVIDERS or p.startswith("jav") for p in providers):
        return True
    if any(_is_blocked_jav_provider(p) for p in providers) and not any(
            p in _JAV_PROVIDERS or p.startswith("jav") for p in providers):
        return False
    countries = " ".join(str(x or "") for x in (getattr(meta, "countries", None) or []))
    if "日本" in countries or "japan" in countries.lower():
        return True
    return bool(normalize_jav_number(getattr(meta, "number", "")))


def is_western_adult_metadata(meta: Metadata) -> bool:
    """是否欧美成人影片（ThePornDB 等欧美成人数据源）。"""
    providers = _provider_list(meta)
    return any(p in _WESTERN_PROVIDERS or p.startswith("theporndb") for p in providers)


def _iter_provider_ids(meta: Metadata) -> List[Tuple[str, str]]:
    """按“主条目 → external_ids 顺序”列出 (provider, id)；不包含演员/片商/任务 ID。"""
    out: List[Tuple[str, str]] = []
    seen = set()

    def add(provider: Any, value: Any) -> None:
        p = str(provider or "").strip().lower()
        v = str(value or "").strip()
        if not p or not v:
            return
        if p in ("theporndb_ext", "theporndb"):
            p = "theporndb"
        elif p in ("imdb_id", "imdbid", "imdb_code"):
            p = "imdb"
        key = (p, v)
        if key in seen:
            return
        seen.add(key)
        out.append((p, v))

    add(getattr(meta, "provider", ""), getattr(meta, "id", ""))
    raw_ext = getattr(meta, "external_ids", None)
    if isinstance(raw_ext, dict):
        for key, value in raw_ext.items():
            if isinstance(value, dict):
                add(value.get("provider") or key, value.get("id") or value.get("external_id"))
            else:
                add(key, value)
    elif isinstance(raw_ext, (list, tuple)):
        for item in raw_ext:
            if isinstance(item, dict):
                add(item.get("provider"), item.get("id") or item.get("external_id"))
    return out


def _imdb_from_extra(meta: Metadata) -> List[str]:
    extra = getattr(meta, "extra", None)
    if not isinstance(extra, dict):
        return []
    out: List[str] = []
    for key in ("imdb_id", "imdbid", "imdb", "imdb_code"):
        value = str(extra.get(key) or "").strip()
        if value:
            out.append(value)
    for key in ("external_ids", "provider_ids"):
        nested = extra.get(key)
        if isinstance(nested, dict):
            for sub_key, sub_val in nested.items():
                if "imdb" in str(sub_key).lower() and sub_val:
                    out.append(str(sub_val))
        elif isinstance(nested, (list, tuple)):
            for item in nested:
                if isinstance(item, dict) and "imdb" in str(item.get("provider") or "").lower():
                    out.append(str(item.get("id") or ""))
    return out


def _valid_tpdb_id(value: str) -> bool:
    text = str(value or "").strip()
    if _UUID_RE.match(text):
        return False
    return bool(_TPDB_ID_RE.match(text) and re.search(r"[A-Za-z]", text))


def _valid_other_code(value: str, *, allow_derived_date: bool = False) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    if not allow_derived_date and _DERIVED_DATE_CODE_RE.search(text):
        return False
    return bool(_OTHER_CODE_RE.match(text))


def resolve_western_code(meta: Metadata) -> str:
    """欧美成人影片编号：IMDb ID > 稳定主数据源/ThePornDB 作品 ID > sku > 元数据 number。"""
    if not is_western_adult_metadata(meta):
        return ""
    ids = _iter_provider_ids(meta)

    # 1) IMDb ID（任意数据源提供，优先）
    imdb_candidates: List[str] = []
    for provider, value in ids:
        if provider == "imdb" and _IMDB_RE.match(value):
            imdb_candidates.append(value.lower())
    for value in _imdb_from_extra(meta):
        if _IMDB_RE.match(value):
            imdb_candidates.append(value.lower())
    if imdb_candidates:
        return imdb_candidates[0]

    # 2) ThePornDB 稳定作品 ID（主数据源优先，不回退混合其他 ID）；标准 UUID 内部主键不采用
    provider_primary = str(getattr(meta, "provider", "") or "").strip().lower()
    primary_id = str(getattr(meta, "id", "") or "").strip()
    if provider_primary in _WESTERN_PROVIDERS and _valid_tpdb_id(primary_id):
        return primary_id
    for provider, value in ids:
        if provider == "theporndb" and _valid_tpdb_id(value):
            return value

    # 3) 其他经过验证的作品编号：数据源显式 SKU / 非自动推导的 work number
    extra = getattr(meta, "extra", None) if isinstance(getattr(meta, "extra", None), dict) else {}
    sku = str(extra.get("sku") or "").strip()
    if _valid_other_code(sku):
        return sku.upper()
    number = str(getattr(meta, "number", "") or "").strip()
    # 包含 ThePornDB 按站点+日期生成的番号（如 Vixen.26.12.23）：作为可读番号前缀原样使用，
    # 保留元数据大小写（与 <num>、目录命名一致），不转为全大写。
    if _valid_other_code(number, allow_derived_date=True):
        return number
    return ""


def resolve_title_code(meta: Metadata) -> str:
    """返回该影片的 Emby 标题编号；无可靠编号返回空串。"""
    if not isinstance(meta, Metadata):
        return ""
    if getattr(meta, "is_tv", False) or str(getattr(meta, "kind", "") or "").lower() == "tv":
        return ""
    if is_jav_metadata(meta):
        return normalize_jav_number(getattr(meta, "number", ""))
    if is_western_adult_metadata(meta):
        return resolve_western_code(meta)
    return ""


def _same_code_only(text: str, code: str) -> bool:
    """文本本身是否只由该编号构成（忽略大小写/分隔符），避免把含编号的完整标题误判。"""
    def compact(value: str) -> str:
        return re.sub(r"[\s_-]+", "", str(value or "")).upper()
    return bool(compact(text)) and compact(text) == compact(code)


def _strip_all_own_prefix(text: str, code: str) -> str:
    """去掉文本开头重复出现的同一编号前缀（兼容前导零/大小写差异）。"""
    value = str(text or "").strip()
    if not value:
        return ""
    if _same_code_only(value, code):
        return ""
    for _ in range(4):
        stripped = strip_number_prefix(value, code).strip()
        if stripped == value:
            break
        if _same_code_only(stripped, code):
            return ""
        value = stripped
    return value


def compose_emby_titles(meta: Metadata, display_title: str, raw_original: str,
                        *, manual: bool = False) -> Tuple[str, str, str]:
    """生成 (title, originaltitle, sorttitle)。

    manual=True 时保持手动编辑内容不变；自动模式按统一编号前缀规则组合。
    """
    title = str(display_title or "").strip()
    original = str(raw_original or "").strip()
    if manual:
        return title, original, title
    code = resolve_title_code(meta)
    if not code:
        # 无可靠编号：保留原有标题，不生成虚假编号
        return title, original, title
    base = _strip_all_own_prefix(title, code)
    final_title = ("%s %s" % (code, base)).strip() if base else code
    # originaltitle 始终保留原始标题（不强行剥离去重）
    final_original = original or base or code
    return final_title, final_original, code
