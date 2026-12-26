# -*- coding: utf-8 -*-
"""搜索结果 / 影片详情的本地缓存（默认 24 小时）。

目的：豆瓣等数据源有请求间隔限制，同一片名在扫描、重试、预览时会被反复请求；
把成功的搜索结果与元数据缓存到 data/cache（JSON 文件，原子写入），可显著减少请求。

设计：
- ResultCache：通用键值缓存（namespace + key -> JSON 载荷，带过期时间）；
- CachedProvider：包装任意 BaseProvider，缓存 search / fetch_metadata 的成功结果，
  其余属性与方法原样转发（key / display_name / parse_url / supports_direct_url / options ...）；
- 不缓存异常；空搜索结果也会缓存（同样受 TTL 限制，可在界面清空缓存）。

仅依赖统一模型 models.py，与具体站点无关。
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .models import ImageCandidate, ImageDownload, Metadata, SearchResult

DEFAULT_TTL_SECONDS = 24 * 3600
# v3：poster_urls / fanart_candidates 属于 Provider 选图逻辑的产物，会随插件实现变化。
# 旧版本缓存把竖版海报 URL 固化进元数据，插件改用横版背景图后仍命中旧缓存，
# 导致新选图逻辑长期不生效。提升版本让历史缓存自动失效。
# v4：Provider 实现指纹纳入插件源码摘要（番号/国家/演员过滤/搜索逻辑等任何改动都会换键），
# 避免插件升级后继续命中旧元数据缓存。
_CACHE_VERSION = 5  # v5：external_ids 兼容 dict/list 并保留 dmm 等值


def options_fingerprint(options: Any) -> str:
    """数据源参数指纹（只保留 SHA-1 摘要，不把明文 Key 写入缓存键）。"""
    try:
        raw = json.dumps(options or {}, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        raw = repr(options)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def provider_fingerprint(provider: Any) -> str:
    """Provider 实现指纹：把影响元数据/选图结果的类级策略纳入缓存键。

    插件（外置 .py）改动选图逻辑或图片策略后，即使参数与 TTL 未变，也不应命中最早
    缓存的元数据（其中 poster_urls / fanart_candidates 是旧逻辑的产物）。这里对关键
    类属性取稳定摘要；仅存摘要，不暴露 Key 或完整 URL。内置源无这些属性时退化为
    仅 key + 显示名，行为与历史一致。
    """
    attrs = (
        "image_role_rules", "image_role_aliases", "optional_image_roles", "image_roles",
    )
    payload: Dict[str, Any] = {}
    for name in attrs:
        value = getattr(provider, name, None)
        if value is not None:
            try:
                payload[name] = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
            except (TypeError, ValueError):
                payload[name] = repr(value)
    try:
        import inspect
        source_file = inspect.getsourcefile(type(provider)) or ""
        if source_file and os.path.isfile(source_file):
            with open(source_file, "rb") as fh:
                payload["_source"] = hashlib.sha1(fh.read(1024 * 1024)).hexdigest()[:16]
    except Exception:  # noqa: BLE001 - 取不到源码（如冻结内置源）时退化为仅类级策略
        pass
    try:
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        raw = repr(payload)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _norm_key(key: Any) -> str:
    raw = json.dumps(key, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


class ResultCache:
    """基于目录的 JSON 键值缓存。可在多线程中安全读写（原子替换 + 线程锁）。"""

    def __init__(self, directory, ttl_seconds: int = DEFAULT_TTL_SECONDS,
                 enabled: bool = True) -> None:
        self.directory = Path(directory)
        try:
            self.ttl = max(0, int(ttl_seconds))
        except (TypeError, ValueError):
            self.ttl = DEFAULT_TTL_SECONDS
        self.enabled = bool(enabled)
        self._lock = threading.Lock()

    def _path(self, namespace: str, key: Any) -> Path:
        return self.directory / ("%s_%s.json" % (_norm_key(namespace)[:12], _norm_key(key)))

    def get(self, namespace: str, key: Any, default: Any = None) -> Any:
        """读取未过期的缓存值；不存在 / 已过期 / 损坏返回 default。"""
        if not self.enabled:
            return default
        path = self._path(namespace, key)
        try:
            with open(str(path), "r", encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            return default
        try:
            data = json.loads(text)
        except ValueError:
            self._remove(path)  # 损坏的缓存文件直接清理
            return default
        if not isinstance(data, dict) or data.get("v") != _CACHE_VERSION:
            self._remove(path)
            return default
        try:
            expires = float(data.get("expires") or 0)
        except (TypeError, ValueError):
            expires = 0.0
        if expires <= time.time():
            self._remove(path)
            return default
        if "payload" not in data:
            return default
        return data["payload"]

    def set(self, namespace: str, key: Any, value: Any) -> bool:
        """写入缓存值；不可序列化或写入失败时返回 False（不影响正常流程）。"""
        if not self.enabled or self.ttl <= 0:
            return False
        try:
            payload = json.dumps(
                {"v": _CACHE_VERSION, "expires": time.time() + self.ttl, "payload": value},
                ensure_ascii=False,
            )
        except (TypeError, ValueError):
            return False
        path = self._path(namespace, key)
        tmp = path.with_name("%s.%d.%d.tmp" % (path.name, os.getpid(), threading.get_ident()))
        try:
            with self._lock:
                self.directory.mkdir(parents=True, exist_ok=True)
                with open(str(tmp), "w", encoding="utf-8") as fh:
                    fh.write(payload)
                os.replace(str(tmp), str(path))
            return True
        except OSError:
            self._remove(tmp)
            return False

    @staticmethod
    def _remove(path: Path) -> None:
        try:
            path.unlink()
        except OSError:
            pass

    def clear(self) -> int:
        """清空缓存目录下的缓存文件，返回删除的文件数。"""
        removed = 0
        try:
            files = list(self.directory.glob("*.json")) + list(self.directory.glob("*.tmp"))
        except OSError:
            return 0
        for path in files:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
        return removed

    def stats(self) -> Dict[str, int]:
        """返回缓存文件数量与占用字节数。"""
        files = 0
        total = 0
        try:
            for path in self.directory.glob("*.json"):
                try:
                    total += path.stat().st_size
                    files += 1
                except OSError:
                    continue
        except OSError:
            pass
        return {"files": files, "bytes": total}


# ------------------------------------------------------------------ 序列化
def search_result_to_dict(item: SearchResult) -> Dict[str, Any]:
    try:
        score = float(getattr(item, "score", 0.0) or 0.0)
    except (TypeError, ValueError):
        score = 0.0
    extra = getattr(item, "extra", None)
    return {
        "provider": item.provider,
        "id": str(item.id),
        "title": item.title,
        "year": item.year,
        "sub_title": item.sub_title,
        "kind_hint": item.kind_hint,
        "episode": item.episode,
        "image": item.image,
        "url": item.url,
        "score": score,
        "provider_display": str(getattr(item, "provider_display", "") or ""),
        "extra": dict(extra) if isinstance(extra, dict) else {},
    }


def search_result_from_dict(data: Dict[str, Any]) -> SearchResult:
    try:
        score = float(data.get("score") or 0.0)
    except (TypeError, ValueError):
        score = 0.0
    extra = data.get("extra")
    return SearchResult(
        provider=str(data.get("provider") or ""),
        id=str(data.get("id") or ""),
        title=str(data.get("title") or ""),
        year=str(data.get("year") or ""),
        sub_title=str(data.get("sub_title") or ""),
        kind_hint=str(data.get("kind_hint") or ""),
        episode=str(data.get("episode") or ""),
        image=str(data.get("image") or ""),
        url=str(data.get("url") or ""),
        score=score,
        provider_display=str(data.get("provider_display") or ""),
        extra=dict(extra) if isinstance(extra, dict) else {},
    )


def _fanart_to_list(candidates: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for item in candidates or []:
        if isinstance(item, ImageCandidate):
            out.append({"url": item.url, "width": item.width,
                        "height": item.height, "description": item.description})
        elif isinstance(item, dict):
            out.append(dict(item))
        else:
            url = str(item or "")
            if url:
                out.append({"url": url, "width": 0, "height": 0, "description": ""})
    return out


def _fanart_from_list(items: Any) -> List[ImageCandidate]:
    out: List[ImageCandidate] = []
    for item in items or []:
        if isinstance(item, dict):
            try:
                width = int(item.get("width") or 0)
            except (TypeError, ValueError):
                width = 0
            try:
                height = int(item.get("height") or 0)
            except (TypeError, ValueError):
                height = 0
            out.append(ImageCandidate(
                url=str(item.get("url") or ""), width=width, height=height,
                description=str(item.get("description") or ""),
            ))
    return out


def _external_ids_to_list(value: Any) -> List[Dict[str, str]]:
    """兼容 Provider 的 dict / list 两种 external_ids 写法，统一缓存为 list。"""
    out: List[Dict[str, str]] = []
    if isinstance(value, dict):
        pairs = [(str(k), v) for k, v in value.items()]
    elif isinstance(value, (list, tuple)):
        pairs = []
        for item in value:
            if isinstance(item, dict):
                pairs.append((str(item.get("provider") or ""), item))
            else:
                pairs.append(("", item))
    else:
        pairs = []
    for key, item in pairs:
        if isinstance(item, dict):
            provider = str(item.get("provider") or key or "").strip()
            ext_id = str(item.get("id") or item.get("external_id") or "").strip()
            url = str(item.get("url") or "")
        else:
            provider, ext_id, url = key.strip(), str(item or "").strip(), ""
        if provider and ext_id:
            out.append({"provider": provider, "id": ext_id, "url": url})
    return out


def metadata_to_dict(meta: Metadata) -> Dict[str, Any]:
    data: Dict[str, Any] = {}
    for f in dataclasses.fields(meta):
        value = getattr(meta, f.name)
        if f.name == "fanart_candidates":
            data[f.name] = _fanart_to_list(value)
        elif f.name == "external_ids":
            data[f.name] = _external_ids_to_list(value)
        elif f.name == "image_meta":
            data[f.name] = dict(value) if isinstance(value, dict) else {}
        elif f.name == "extra":
            data[f.name] = dict(value) if isinstance(value, dict) else {}
        elif isinstance(value, (list, tuple)):
            data[f.name] = [x for x in value]
        else:
            data[f.name] = value
    return data


def metadata_from_dict(data: Dict[str, Any]) -> Metadata:
    known = {f.name for f in dataclasses.fields(Metadata)}
    kwargs: Dict[str, Any] = {}
    for name in known:
        if name not in data:
            continue
        value = data[name]
        if name == "fanart_candidates":
            kwargs[name] = _fanart_from_list(value)
        elif name in ("genres", "countries", "languages", "directors", "actors",
                      "aka", "tags", "poster_urls"):
            kwargs[name] = [str(x) for x in (value or [])]
        elif name == "external_ids":
            # dict 是旧缓存/插件可能写入的格式，统一转为 list[dict]
            if isinstance(value, dict):
                value = [{"provider": k, "id": v} for k, v in value.items()]
            kwargs[name] = _external_ids_to_list(value)
        elif name in ("image_meta", "extra"):
            kwargs[name] = dict(value) if isinstance(value, dict) else {}
        elif name == "rating":
            try:
                kwargs[name] = float(value) if value is not None else None
            except (TypeError, ValueError):
                kwargs[name] = None
        elif name in ("runtime", "episodes_count"):
            try:
                kwargs[name] = int(value or 0)
            except (TypeError, ValueError):
                kwargs[name] = 0
        elif name == "is_tv":
            kwargs[name] = bool(value)
        else:
            kwargs[name] = "" if value is None else str(value)
    if "provider" not in kwargs:
        kwargs["provider"] = ""
    if "id" not in kwargs:
        kwargs["id"] = ""
    if "title" not in kwargs:
        kwargs["title"] = ""
    return Metadata(**kwargs)


# ------------------------------------------------------------------ 缓存包装器
class CachedProvider:
    """包装任意 Provider：缓存成功的 search / fetch_metadata 结果；其余属性原样转发。"""

    def __init__(self, inner: Any, cache: ResultCache) -> None:
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_cache", cache)
        # 参数指纹：同一数据源修改 API Key / 站点参数后不会命中旧缓存（只存摘要，不存明文）
        object.__setattr__(self, "_options_fp", options_fingerprint(getattr(inner, "options", None)))
        # 实现指纹：Provider 的选图/图片策略变化时旧元数据缓存自动失效（v3）
        object.__setattr__(self, "_provider_fp", provider_fingerprint(inner))

    # 其余属性 / 方法（key、display_name、description、supports_direct_url、options、
    # parse_url、client ...）全部转发给内部 Provider；注意本类不继承 BaseProvider，
    # 避免基类同名类属性（如 supports_direct_url=False）遮蔽内部实例的真实值。
    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def __repr__(self) -> str:
        return "CachedProvider(%r)" % (self._inner,)

    @property
    def inner(self) -> Any:
        return object.__getattribute__(self, "_inner")

    @property
    def cache(self) -> ResultCache:
        return object.__getattribute__(self, "_cache")

    def search(self, keyword: str, limit: int = 20) -> List[SearchResult]:
        cache = self.cache
        key = [str(keyword or "").strip().lower(), int(limit or 20), self._options_fp, self._provider_fp]
        cached = cache.get("search:%s" % self.inner.key, key)
        if isinstance(cached, list):
            results: List[SearchResult] = []
            for row in cached:
                if isinstance(row, dict):
                    results.append(search_result_from_dict(row))
            return results
        results = list(self.inner.search(keyword, limit=limit) or [])
        cache.set("search:%s" % self.inner.key, key,
                  [search_result_to_dict(r) for r in results])
        return results

    def fetch_metadata(self, subject_id: str) -> Metadata:
        cache = self.cache
        sid = str(subject_id)
        key = [sid, self._options_fp, self._provider_fp]
        cached = cache.get("meta:%s" % self.inner.key, key)
        if isinstance(cached, dict):
            return metadata_from_dict(cached)
        meta = self.inner.fetch_metadata(subject_id)
        if meta is not None:
            cache.set("meta:%s" % self.inner.key, key, metadata_to_dict(meta))
        return meta

    def get_detail(self, subject_id: str) -> Metadata:
        """新详情接口名复用同一缓存（与 fetch_metadata 共享缓存键）。"""
        return self.fetch_metadata(subject_id)

    def download_image(self, url: str, referer: Optional[str] = None) -> bytes:
        from .providers.base import call_download_image
        return call_download_image(self.inner, url, referer=referer)

    def download_image_info(self, url: str, referer: Optional[str] = None) -> ImageDownload:
        from .providers.base import call_download_image_info
        return call_download_image_info(self.inner, url, referer=referer)


def wrap_provider(provider: Any, cache: Optional[ResultCache]) -> Any:
    """缓存启用时包装 Provider，否则原样返回。"""
    if cache is None or not cache.enabled:
        return provider
    return CachedProvider(provider, cache)
