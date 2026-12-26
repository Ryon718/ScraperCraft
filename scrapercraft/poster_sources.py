# -*- coding: utf-8 -*-
"""Poster 候选来源去水印优化（JAVDB 带站名水印封面仅作兜底）。

背景：JAVDB 详情页 ``covers/*.jpg`` 是 800×538 的整张 DVD 封面（封底 + 书脊 + 正面），
部分为二次上传图，叠加了 ``javdb.com`` 半透明站名水印；新版 Poster 放宽比例校验后，
这类带水印封面可能直接成为最终 ``poster.jpg``。本模块提供三层优化：

1. ``is_watermarked_cover(url)``：识别 JAVDB 封面（整张 DVD 封面，含站名水印风险）；
2. ``order_poster_candidates(urls)``：官方无水印原图优先，JAVDB 封面排到最后（保序去重）；
3. ``supplement_clean_poster(meta, pool, log)``：候选只有 JAVDB 封面或为空时，用同一番号
   从已启用的 JavBus / FANZA 等数据源补充官方无水印竖版海报（失败静默跳过）。

不改变 Provider 采集、多源字段仲裁优先级与图片校验规则；仅调整 Poster 候选顺序与补充来源。
"""

from __future__ import annotations

import re
from typing import Any, Callable, Iterable, List, Optional
from urllib.parse import urlparse

# JAVDB 封面 CDN / 站点：/covers/ 路径下为整张 DVD 封面，部分叠有 javdb.com 水印。
_WATERMARKED_HOST_MARKS = ("jdbstatic.com", "javdb")
_WATERMARKED_PATH_MARKS = ("/covers/",)

# 可补充官方无水印竖版海报的数据源（按优先顺序）。
OFFICIAL_SUPPLEMENT_PROVIDERS = ("javbus", "fanza", "javlibrary")


def is_watermarked_cover(url: Any) -> bool:
    """是否为已知带站名水印风险的 JAVDB 整张 DVD 封面 URL。"""
    text = str(url or "").strip()
    if not text:
        return False
    try:
        parsed = urlparse(text)
        host = (parsed.netloc or "").lower()
        path = (parsed.path or "").lower()
    except Exception:  # noqa: BLE001 - 非法 URL 一律视为普通来源
        return False
    if not host or not path:
        return False
    host_marked = any(mark in host for mark in _WATERMARKED_HOST_MARKS)
    path_marked = any(mark in path for mark in _WATERMARKED_PATH_MARKS)
    return bool(host_marked and path_marked)


def has_clean_poster(urls: Optional[Iterable[Any]]) -> bool:
    """候选中是否存在非 JAVDB 带水印封面的海报 URL。"""
    return any(str(u or "").strip() and not is_watermarked_cover(u) for u in (urls or []))


def order_poster_candidates(urls: Optional[Iterable[Any]]) -> List[str]:
    """官方无水印原图优先，JAVDB 带水印封面排到最后；组内保持原顺序并去重。"""
    clean: List[str] = []
    watermarked: List[str] = []
    seen = set()
    for raw in urls or []:
        url = str(raw or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        if is_watermarked_cover(url):
            watermarked.append(url)
        else:
            clean.append(url)
    return clean + watermarked


def describe_poster_source(url: Any) -> str:
    """用于日志 / 提示的简短来源描述。"""
    text = str(url or "").strip()
    if not text:
        return "未知"
    if is_watermarked_cover(text):
        return "JAVDB 封面（整张 DVD 封面，部分含站名水印）"
    try:
        host = (urlparse(text).netloc or "").lower()
    except Exception:  # noqa: BLE001
        host = ""
    if "dmm.co.jp" in host or "dmm.com" in host:
        return "DMM 官方原图"
    return host or "数据源原图"


def _number_key(value: Any) -> str:
    from .naming import canonical_number

    text = str(value or "").strip()
    if not text:
        return ""
    return str(canonical_number(text) or re.sub(r"[^A-Z0-9]", "", text.upper()))


def _provider_display(provider: Any, key: str) -> str:
    return str(getattr(provider, "display_name", "") or getattr(provider, "name", "")
               or key or "数据源")


def _result_id(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("id") or "").strip()
    return str(getattr(item, "id", "") or "").strip()


def _clean_urls_from_meta(meta: Any, wanted_number: str) -> List[str]:
    """从补充源的元数据里取官方无水印海报；番号不一致时丢弃（避免错配）。"""
    if meta is None:
        return []
    other_number = str(getattr(meta, "number", "") or "").strip()
    if other_number and wanted_number and _number_key(other_number) != wanted_number:
        return []
    urls = [str(u or "").strip() for u in (getattr(meta, "poster_urls", None) or [])]
    return order_poster_candidates([u for u in urls if u and not is_watermarked_cover(u)])


def _try_provider_clean_posters(provider: Any, number: str, wanted_number: str) -> List[str]:
    # 1) 直接按番号取详情（JavBus 等支持）
    try:
        meta = provider.fetch_metadata(number)
    except Exception:  # noqa: BLE001
        meta = None
    urls = _clean_urls_from_meta(meta, wanted_number)
    if urls:
        return urls
    # 2) 按番号搜索后取匹配详情（FANZA 等需要内部作品 ID）
    try:
        results = list(provider.search(number, limit=5) or [])
    except Exception:  # noqa: BLE001
        results = []
    for item in results[:3]:
        rid = _result_id(item)
        if not rid:
            continue
        try:
            meta = provider.fetch_metadata(rid)
        except Exception:  # noqa: BLE001
            continue
        urls = _clean_urls_from_meta(meta, wanted_number)
        if urls:
            return urls
    return []


def supplement_clean_poster(meta: Any, pool: Any,
                            log: Optional[Callable[[str], None]] = None,
                            *, providers: Optional[Iterable[str]] = None) -> bool:
    """候选海报只有 JAVDB 带水印封面（或为空）时，从其他已启用源补充官方无水印海报。

    - 仅在 ``meta.poster_urls`` 中不存在非 JAVDB 封面候选时触发；
    - 用同一番号依次尝试 JavBus / FANZA / JAVLibrary（先直接按番号取详情，再按番号搜索）；
    - 补充的官方原图排到 ``meta.poster_urls`` 最前；返回是否补充成功；
    - 任何失败都静默跳过（只记日志），不影响刮削主流程。
    """
    if meta is None or pool is None:
        return False
    existing: List[str] = []
    for raw in (getattr(meta, "poster_urls", None) or []):
        url = str(raw or "").strip()
        if url and url not in existing:
            existing.append(url)
    if has_clean_poster(existing):
        return False
    number = str(getattr(meta, "number", "") or "").strip()
    wanted = _number_key(number)
    if not number or not wanted:
        return False
    current_key = str(getattr(meta, "provider", "") or "").strip().lower()
    keys = tuple(providers) if providers is not None else OFFICIAL_SUPPLEMENT_PROVIDERS
    getter = getattr(pool, "get", None)
    if not callable(getter):
        return False
    for raw_key in keys:
        key = str(raw_key or "").strip().lower()
        if not key or key == current_key:
            continue
        try:
            provider = getter(key)
        except Exception:  # noqa: BLE001
            provider = None
        if provider is None:
            continue
        try:
            clean = _try_provider_clean_posters(provider, number, wanted)
        except Exception:  # noqa: BLE001
            clean = []
        if not clean:
            continue
        meta.poster_urls = clean + [u for u in existing if u not in clean]
        if callable(log):
            log("Poster 候选仅有 JAVDB 带站名水印封面，已从 %s 补充官方无水印原图：%s" % (
                _provider_display(provider, key), describe_poster_source(clean[0])))
        return True
    return False
