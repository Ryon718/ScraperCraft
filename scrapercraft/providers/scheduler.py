# -*- coding: utf-8 -*-
"""多数据源并行调度（v0.8.0 U3）。

- ``ProviderPool``：把多个 Provider 组成带优先级的池，并行搜索 / 并行抓详情；
  每个请求有独立超时与重试（内部已重试的 Provider 不叠加），单源异常/超时/鉴权失败
  只记录到 attempts，不影响其他源；
- 健康状态：每次尝试后生成 health_updates，并可写入 ``provider_health`` 表（失败不影响刮削）；
- URL 路由：``resolve_url`` 依次询问支持按网址刮削的源；
- 合并：``fetch_merged`` 把多源详情交给 ``merger.merge_metadata`` 做字段级合并。

Provider 只要求实现 BaseProvider 的 search / fetch_metadata / download_image；
其余能力通过 getattr 容错读取，旧插件无需任何改动。
"""

from __future__ import annotations

import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from ..config import MultiSourceSettings, NetworkSettings
from ..errors import (
    NetworkError,
    ProviderError,
    ProviderTimeoutError,
    RateLimitError,
    UnsupportedUrlError,
)
from ..http_client import redact_secrets
from ..models import ImageDownload, Metadata, SearchResult
from .base import call_download_image_info


@dataclass
class ProviderAttempt:
    """一次数据源尝试的结果（供 GUI/日志/健康统计展示）。"""

    provider: str
    ok: bool
    elapsed: float = 0.0
    attempts: int = 1
    error_type: str = ""
    error: str = ""
    count: int = 0


@dataclass
class SearchBatch:
    """多源搜索结果：原始候选（按源优先级排列）+ 去重分组 + 各源尝试记录。"""

    candidates: List[SearchResult] = field(default_factory=list)
    attempts: List[ProviderAttempt] = field(default_factory=list)
    health_updates: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    groups: List[Any] = field(default_factory=list)

    @property
    def ok_providers(self) -> List[str]:
        return [a.provider for a in self.attempts if a.ok]

    @property
    def failed_providers(self) -> List[str]:
        return [a.provider for a in self.attempts if not a.ok]


@dataclass
class ProviderRef:
    """指向某个数据源的一条结果（用于多源抓详情合并）。"""

    provider_key: str
    subject_id: str
    priority: int = 0
    title: str = ""
    url: str = ""


@dataclass
class _CallResult:
    ok: bool
    value: Any = None
    error: Optional[BaseException] = None
    attempts: int = 1
    elapsed: float = 0.0
    timed_out: bool = False


def _provider_key(provider: Any) -> str:
    return str(getattr(provider, "key", "") or getattr(provider, "provider", "") or "")


def _internal_retries(provider: Any) -> bool:
    try:
        caps = provider.get_capabilities()
        if isinstance(caps, dict) and caps.get("internal_retries"):
            return True
    except Exception:  # noqa: BLE001
        pass
    return bool(getattr(provider, "internal_retries", False))


class ProviderPool:
    """带优先级的多数据源池（线程安全：无共享可变状态，仅调用 Provider）。"""

    def __init__(self, providers: Sequence[Any], settings: Optional[MultiSourceSettings] = None,
                 on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
                 store: Any = None) -> None:
        self.providers: List[Any] = [p for p in (providers or []) if p is not None]
        self.settings = (settings or MultiSourceSettings()).normalized()
        self.on_event = on_event
        self.store = store
        # 按配置 providers 列表排序（列出的优先；未列出的按原顺序排在其后）
        order = list(self.settings.providers or [])
        if order:
            def rank(item: Tuple[int, Any]) -> Tuple[int, int]:
                idx, p = item
                key = _provider_key(p)
                return (order.index(key) if key in order else len(order), idx)
            self.providers = [p for _, p in sorted(enumerate(self.providers), key=rank)]

    # ------------------------------------------------------------------ 基础信息
    @property
    def key(self) -> str:
        """兼容旧接口：返回主源（优先级最高）的 key。"""
        return _provider_key(self.providers[0]) if self.providers else ""

    @property
    def display_name(self) -> str:
        return " + ".join(str(getattr(p, "display_name", "") or _provider_key(p))
                          for p in self.providers) or "多数据源"

    @property
    def supports_direct_url(self) -> bool:
        return any(bool(getattr(p, "supports_direct_url", False)) for p in self.providers)

    @property
    def provider_keys(self) -> List[str]:
        return [_provider_key(p) for p in self.providers]

    def get(self, key: str) -> Optional[Any]:
        for p in self.providers:
            if _provider_key(p) == key:
                return p
        return None

    def __len__(self) -> int:
        return len(self.providers)

    def search(self, keyword: str, limit: int = 20) -> List[SearchResult]:
        """兼容旧接口：委托主源搜索（多源请使用 search_all）。"""
        if not self.providers:
            return []
        return list(self.providers[0].search(keyword, limit=limit) or [])

    def fetch_metadata(self, subject_id: str) -> Metadata:
        """兼容旧接口：委托主源抓详情（多源请使用 fetch_merged）。"""
        if not self.providers:
            raise ProviderError("没有可用的数据源")
        return self.providers[0].fetch_metadata(subject_id)

    def __repr__(self) -> str:
        return "ProviderPool(%s)" % ", ".join(self.provider_keys)

    def close(self) -> None:
        for p in self.providers:
            close = getattr(p, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001
                    pass

    # ------------------------------------------------------------------ 并行执行核心
    def _is_retryable(self, provider_key: str, exc: BaseException) -> bool:
        if isinstance(exc, (ProviderTimeoutError, NetworkError, RateLimitError)):
            p = self.get(provider_key)
            return not (p is not None and _internal_retries(p))
        return False

    def _call_all(self, calls: Dict[str, Callable[[], Any]]) -> Dict[str, _CallResult]:
        """并行执行 {key: callable}；每个请求独立超时，可重试错误最多重试 settings.retries 次。"""
        results: Dict[str, _CallResult] = {}
        if not calls:
            return results
        try:
            timeout = max(0.001, float(self.settings.timeout))
        except (TypeError, ValueError):
            timeout = 15.0
        try:
            retries = max(0, int(self.settings.retries))
        except (TypeError, ValueError):
            retries = 0
        workers = max(1, min(int(self.settings.concurrency or 1), len(calls)))
        executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="provider-pool")
        submitted_at: Dict[str, float] = {k: time.monotonic() for k in calls}
        attempt_no: Dict[str, int] = {k: 1 for k in calls}
        future_to_key: Dict[Any, str] = {}
        future_deadline: Dict[Any, float] = {}

        def submit(key: str) -> None:
            fut = executor.submit(calls[key])
            future_to_key[fut] = key
            future_deadline[fut] = time.monotonic() + timeout

        try:
            for key in calls:
                submit(key)
            while future_to_key:
                now = time.monotonic()
                nearest = min(future_deadline.values())
                wait_for = max(0.0, min(0.25, nearest - now))
                done, _ = wait(list(future_to_key.keys()), timeout=wait_for,
                               return_when=FIRST_COMPLETED)
                for fut in done:
                    key = future_to_key.pop(fut)
                    future_deadline.pop(fut, None)
                    elapsed = time.monotonic() - submitted_at[key]
                    try:
                        value = fut.result()
                    except BaseException as exc:  # noqa: BLE001 - 单源异常必须隔离
                        if self._is_retryable(key, exc) and attempt_no[key] <= retries:
                            attempt_no[key] += 1
                            self._backoff_sleep(attempt_no[key] - 1)
                            submitted_at[key] = time.monotonic()
                            submit(key)
                        else:
                            results[key] = _CallResult(
                                ok=False, error=exc, attempts=attempt_no[key], elapsed=elapsed,
                            )
                    else:
                        results[key] = _CallResult(
                            ok=True, value=value, attempts=attempt_no[key], elapsed=elapsed,
                        )
                if not future_to_key:
                    break
                now = time.monotonic()
                for fut in [f for f, dl in future_deadline.items() if dl <= now]:
                    if fut.done():
                        continue  # 下一轮 wait 会立即返回并处理
                    key = future_to_key.pop(fut)
                    future_deadline.pop(fut, None)
                    fut.cancel()
                    elapsed = time.monotonic() - submitted_at[key]
                    if attempt_no[key] <= retries and retries > 0:
                        attempt_no[key] += 1
                        self._backoff_sleep(attempt_no[key] - 1)
                        submitted_at[key] = time.monotonic()
                        submit(key)
                    else:
                        err = ProviderTimeoutError(
                            "数据源 %s 请求超时（>%.2fs）" % (key, timeout)
                        )
                        results[key] = _CallResult(
                            ok=False, error=err, attempts=attempt_no[key],
                            elapsed=elapsed, timed_out=True,
                        )
        finally:
            # 不等待卡死的源：取消排队任务并立即返回（超时源的结果已记录）
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except Exception:  # noqa: BLE001
                try:
                    executor.shutdown(wait=False)
                except Exception:  # noqa: BLE001
                    pass
        return results

    @staticmethod
    def _backoff_sleep(attempt: int) -> None:
        time.sleep(min(0.5, 0.05 * max(0, int(attempt))))

    # ------------------------------------------------------------------ 健康状态
    def _record_health(self, updates: Dict[str, Dict[str, Any]]) -> None:
        store = self.store
        if store is None or not updates:
            return
        record = getattr(store, "record_provider_health", None)
        if not callable(record):
            return
        for key, info in updates.items():
            try:
                record(
                    key, bool(info.get("ok")), error=str(info.get("error") or ""),
                    error_type=str(info.get("error_type") or ""),
                    latency_ms=int(info.get("latency_ms") or 0),
                )
            except Exception:  # noqa: BLE001 - 健康状态写入失败不影响刮削
                pass

    def _emit(self, event: Dict[str, Any]) -> None:
        if self.on_event is not None:
            try:
                self.on_event(event)
            except Exception:  # noqa: BLE001
                pass

    def _build_attempt(self, key: str, res: _CallResult) -> ProviderAttempt:
        if res.ok:
            return ProviderAttempt(provider=key, ok=True, elapsed=round(res.elapsed, 3),
                                   attempts=res.attempts)
        exc = res.error or ProviderError("未知错误")
        err_type = "timeout" if (res.timed_out or isinstance(exc, ProviderTimeoutError)) else exc.__class__.__name__
        message = redact_secrets(str(exc) or exc.__class__.__name__)
        return ProviderAttempt(
            provider=key, ok=False, elapsed=round(res.elapsed, 3),
            attempts=res.attempts, error_type=err_type, error=message[:300],
        )

    # ------------------------------------------------------------------ 搜索
    def search_all(self, keyword: str, limit: int = 20) -> SearchBatch:
        """并行搜索所有数据源；单源失败/超时不影响其他源。"""
        calls: Dict[str, Callable[[], Any]] = {}
        for p in self.providers:
            key = _provider_key(p)
            if not key or key in calls:
                continue

            def _call(provider: Any = p) -> Any:
                return provider.search(keyword, limit=limit)

            calls[key] = _call

        raw = self._call_all(calls)
        batch = SearchBatch()
        updates: Dict[str, Dict[str, Any]] = {}
        for p in self.providers:
            key = _provider_key(p)
            if key not in raw or any(a.provider == key for a in batch.attempts):
                continue
            res = raw[key]
            attempt = self._build_attempt(key, res)
            items: List[SearchResult] = []
            if res.ok:
                try:
                    for item in list(res.value or []):
                        if not isinstance(item, SearchResult):
                            continue
                        item.provider = key
                        if not item.provider_display:
                            item.provider_display = str(getattr(p, "display_name", "") or key)
                        items.append(item)
                except Exception as exc:  # noqa: BLE001 - 返回值异常按该源失败处理
                    attempt = ProviderAttempt(provider=key, ok=False, elapsed=attempt.elapsed,
                                              attempts=attempt.attempts,
                                              error_type=exc.__class__.__name__,
                                              error=redact_secrets(str(exc))[:300])
                    items = []
            attempt.count = len(items)
            batch.attempts.append(attempt)
            batch.candidates.extend(items)
            updates[key] = {
                "ok": attempt.ok, "error": attempt.error, "error_type": attempt.error_type,
                "latency_ms": int(attempt.elapsed * 1000), "count": len(items),
            }
        batch.health_updates = updates
        self._record_health(updates)
        # 候选去重分组（merger 在 U4 引入；缺失时保持空分组）
        try:
            from .merger import group_candidates
            batch.groups = group_candidates(batch.candidates)
        except Exception:  # noqa: BLE001
            batch.groups = []
        self._emit({
            "type": "pool_search", "keyword": keyword,
            "providers": [
                {"provider": a.provider, "ok": a.ok, "count": a.count,
                 "error_type": a.error_type} for a in batch.attempts
            ],
        })
        return batch

    # ------------------------------------------------------------------ 详情
    def fetch_merged(self, refs: Sequence[ProviderRef],
                     query: Optional[Dict[str, Any]] = None,
                     overrides: Optional[Dict[str, Any]] = None) -> Any:
        """并行抓取多个来源的详情并做字段级合并（返回 merger.MergedMetadata）。

        - 单源失败/超时被忽略并记录，至少一个源成功即可；
        - 全部失败时抛出第一个源的真实异常（不伪造元数据）。
        """
        entries: List[Tuple[int, str, Metadata]] = []
        attempts: List[ProviderAttempt] = []
        updates: Dict[str, Dict[str, Any]] = {}
        errors: List[BaseException] = []
        ordered_refs: List[ProviderRef] = []
        seen = set()
        for ref in refs or []:
            key = str(getattr(ref, "provider_key", "") or getattr(ref, "provider", "") or "")
            sid = str(getattr(ref, "subject_id", "") or getattr(ref, "id", "") or "")
            if not key or not sid or (key, sid) in seen:
                continue
            seen.add((key, sid))
            ordered_refs.append(ProviderRef(key, sid, int(getattr(ref, "priority", 0) or 0),
                                            str(getattr(ref, "title", "") or ""),
                                            str(getattr(ref, "url", "") or "")))
        ordered_refs.sort(key=lambda r: r.priority)

        calls: Dict[str, Callable[[], Any]] = {}
        ref_by_key: Dict[str, ProviderRef] = {}
        for ref in ordered_refs:
            if ref.provider_key in calls:
                continue
            provider = self.get(ref.provider_key)
            if provider is None:
                continue
            ref_by_key[ref.provider_key] = ref

            def _call(p: Any = provider, sid: str = ref.subject_id) -> Any:
                getter = getattr(p, "get_detail", None)
                if callable(getter) and type(p).__name__ != "CachedProvider":
                    return getter(sid)
                return p.fetch_metadata(sid)

            calls[ref.provider_key] = _call

        raw = self._call_all(calls)
        for ref in ordered_refs:
            key = ref.provider_key
            if key not in raw or key in updates:
                continue
            res = raw[key]
            attempt = self._build_attempt(key, res)
            attempts.append(attempt)
            updates[key] = {
                "ok": attempt.ok, "error": attempt.error, "error_type": attempt.error_type,
                "latency_ms": int(attempt.elapsed * 1000),
            }
            if res.ok:
                meta = res.value
                if isinstance(meta, dict):
                    try:
                        meta = Metadata(**meta)
                    except Exception:  # noqa: BLE001
                        meta = None
                if isinstance(meta, Metadata):
                    if not meta.provider:
                        meta.provider = key
                    entries.append((ref.priority, key, meta))
                elif meta is not None:
                    attempt.ok = False
                    attempt.error_type = "ParseError"
                    attempt.error = "详情返回类型不是 Metadata"
            if not res.ok and res.error is not None:
                errors.append(res.error)
            elif res.ok and not isinstance(res.value, Metadata):
                errors.append(ProviderError("数据源 %s 返回了无效详情" % key))

        self._record_health(updates)
        self._emit({"type": "pool_fetch", "attempts": [
            {"provider": a.provider, "ok": a.ok, "error_type": a.error_type} for a in attempts
        ]})
        if not entries:
            if errors:
                first = errors[0]
                if isinstance(first, ProviderError):
                    raise first
                raise ProviderError("抓取详情失败：%s" % redact_secrets(str(first)))
            raise ProviderError("没有可用的数据源抓取详情")

        # 成员级身份校验：查询有番号时，每个 ref 必须用「自身」番号比对，
        # 不得靠同组其它成员的番号蒙混进入合并（Q8）。
        validation: Dict[str, Any] = {"query_code": "", "accepted": [], "dropped": []}
        query_code = str((query or {}).get("code") or "").strip() if isinstance(query, dict) else ""
        if query_code and len(entries) > 1:
            from ..naming import canonical_number, extract_code

            def _forms(value: Any) -> set:
                text = str(value or "").strip().upper()
                if not text:
                    return set()
                out = {text}
                code = extract_code(text)
                if code:
                    out.add(str(code).strip().upper())
                # 兼容前导零等写法差异：BHG-059 与 BHG-59 视为同一番号
                for item in list(out):
                    canon = canonical_number(item)
                    if canon:
                        out.add(canon)
                return out

            wanted = _forms(query_code)
            accepted: List[Tuple[int, str, Metadata]] = []
            dropped: List[Dict[str, str]] = []
            for prio, key, meta in entries:
                own = _forms(getattr(meta, "number", ""))
                if own & wanted:
                    accepted.append((prio, key, meta))
                else:
                    dropped.append({"provider": key, "number": str(getattr(meta, "number", "") or "")})
            if accepted:
                entries = accepted
            validation = {
                "query_code": query_code,
                "accepted": [{"provider": k, "number": str(getattr(m, "number", "") or "")}
                             for _p, k, m in entries],
                "dropped": dropped,
            }

        from .merger import MergedEntry, merge_metadata
        merged_entries = [MergedEntry(provider=key, metadata=meta, priority=prio)
                          for prio, key, meta in sorted(entries, key=lambda x: x[0])]
        merged = merge_metadata(
            merged_entries, overrides=overrides,
            priorities=list(self.settings.providers or []),
            field_priorities=getattr(self.settings, "field_priorities", None),
        )
        merged.attempts = attempts
        merged.member_validation = validation
        if query:
            merged.query = dict(query)
        # 番号写法统一：若查询番号与合并结果等价（仅前导零等写法差异），
        # 采用查询/文件名里的原始写法（如 BHG-059），避免 NFO 番号与文件名不一致。
        raw_query_code = ""
        if isinstance(query, dict):
            raw_query_code = str(query.get("raw_code") or query_code or "").strip()
        if raw_query_code and getattr(merged, "metadata", None) is not None:
            try:
                from ..naming import canonical_number

                selected = str(merged.metadata.number or "").strip()
                if selected and canonical_number(selected) == canonical_number(raw_query_code):
                    merged.metadata.number = raw_query_code
            except Exception:  # noqa: BLE001
                pass
        return merged

    # ------------------------------------------------------------------ URL 路由
    def resolve_url(self, url: str) -> Tuple[Any, str]:
        """按注册/优先级顺序询问支持按网址刮削的数据源，返回 (provider, subject_id)。"""
        text = str(url or "").strip()
        tried: List[str] = []
        for p in self.providers:
            key = _provider_key(p)
            if not bool(getattr(p, "supports_direct_url", False)):
                continue
            tried.append(key)
            try:
                sid = p.parse_url(text)
            except Exception:  # noqa: BLE001
                sid = None
            if sid:
                return p, str(sid)
        raise UnsupportedUrlError(
            "没有数据源支持解析该网址：%s（已尝试：%s）" % (
                text, ", ".join(tried) or "无支持按网址刮削的数据源")
        )

    # ------------------------------------------------------------------ 图片下载路由
    def _image_candidates(self, url: str) -> List[Any]:
        """按 URL 主机名猜测所属数据源（Provider 可选声明 image_hosts），其余按顺序兜底。"""
        from urllib.parse import urlsplit
        try:
            host = (urlsplit(str(url or "")).hostname or "").lower()
        except ValueError:
            host = ""
        preferred: List[Any] = []
        for p in self.providers:
            hosts = getattr(p, "image_hosts", None) or ()
            for h in hosts:
                suffix = str(h or "").lower().strip(".")
                if host and suffix and (host == suffix or host.endswith("." + suffix)):
                    preferred.append(p)
                    break
        return preferred + [p for p in self.providers if p not in preferred]

    def download_image_info(self, url: str, referer: Optional[str] = None) -> ImageDownload:
        """按图片 URL 路由到对应数据源下载；支持 download_image_info 的源返回真实状态码。"""
        last_error: Optional[BaseException] = None
        for p in self._image_candidates(url):
            try:
                return call_download_image_info(p, url, referer=referer)
            except Exception as exc:  # noqa: BLE001 - 尝试下一个数据源
                last_error = exc
                continue
        if isinstance(last_error, ProviderError):
            raise last_error
        raise ProviderError("没有数据源能下载该图片：%s" % redact_secrets(str(last_error or "")))

    def download_image(self, url: str, referer: Optional[str] = None) -> bytes:
        return self.download_image_info(url, referer=referer).data

    def test_connection(self) -> Dict[str, Any]:
        """逐个数据源做连接/健康检查（不抛异常），返回 {key: 状态字典}。"""
        report = self.run_health_checks()
        return {"ok": all(bool(v.get("ok")) for v in report.values()) if report else False,
                "status": "ok" if report and all(bool(v.get("ok")) for v in report.values()) else "error",
                "providers": report}

    # ------------------------------------------------------------------ 健康检查
    def health(self) -> Dict[str, Dict[str, Any]]:
        """读取持久化的数据源健康状态（无记录时返回 unknown）。"""
        store = self.store
        saved: Dict[str, Dict[str, Any]] = {}
        if store is not None:
            getter = getattr(store, "provider_health", None)
            if callable(getter):
                try:
                    saved = dict(getter() or {})
                except Exception:  # noqa: BLE001
                    saved = {}
        out: Dict[str, Dict[str, Any]] = {}
        for p in self.providers:
            key = _provider_key(p)
            info = dict(saved.get(key) or {})
            info.setdefault("provider_key", key)
            info.setdefault("status", "unknown")
            info.setdefault("consecutive_failures", 0)
            info.setdefault("last_ok_at", "")
            info.setdefault("last_error_at", "")
            info.setdefault("last_error", "")
            info.setdefault("latency_ms", 0)
            out[key] = info
        return out

    def run_health_checks(self) -> Dict[str, Dict[str, Any]]:
        """并行执行各源 health_check（用于 GUI/CLI 手动触发），返回并写入健康状态。"""
        calls: Dict[str, Callable[[], Any]] = {}
        for p in self.providers:
            key = _provider_key(p)
            if not key or key in calls:
                continue

            def _call(provider: Any = p) -> Any:
                return provider.health_check()

            calls[key] = _call
        raw = self._call_all(calls)
        updates: Dict[str, Dict[str, Any]] = {}
        report: Dict[str, Dict[str, Any]] = {}
        for key, res in raw.items():
            if res.ok and isinstance(res.value, dict):
                info = dict(res.value)
                ok = bool(info.get("ok", False))
                status = str(info.get("status") or ("ok" if ok else "error"))
                detail = redact_secrets(str(info.get("detail") or info.get("error") or ""))[:300]
                report[key] = {"ok": ok, "status": status, "detail": detail,
                               "elapsed": round(res.elapsed, 3)}
                updates[key] = {"ok": ok, "error": detail if not ok else "",
                                "error_type": status if not ok else "",
                                "latency_ms": int(res.elapsed * 1000)}
            else:
                exc = res.error or ProviderError("健康检查失败")
                details = redact_secrets(str(exc))[:300]
                report[key] = {"ok": False, "status": "error", "detail": details,
                               "elapsed": round(res.elapsed, 3)}
                updates[key] = {"ok": False, "error": details,
                                "error_type": exc.__class__.__name__,
                                "latency_ms": int(res.elapsed * 1000)}
        self._record_health(updates)
        return report


def make_pool(providers: Iterable[Any], settings: Optional[MultiSourceSettings] = None,
              store: Any = None, on_event: Optional[Callable[[Dict[str, Any]], None]] = None) -> ProviderPool:
    return ProviderPool(list(providers or []), settings=settings or MultiSourceSettings(),
                        on_event=on_event, store=store)
