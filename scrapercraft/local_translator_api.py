# -*- coding: utf-8 -*-
"""本地 JAV & Movie Translator 翻译 API 适配（独立模块，PyInstaller 兼容）。

服务：http://192.168.3.101:8088（POST /translate/metadata，请求头 X-API-Key）。
设计原则：
- 原始字段（title / original_title / plot / actors / studio / number / 图片 / 日期）永不覆盖；
  中文译文只写入 Metadata.title_cn / overview_cn；
- API Key 只从本机配置读取，不写入源码、日志或报告；错误文本统一脱敏；
- 任意失败（超时/401/5xx/响应异常/保护词校验失败）都回退原文，不阻塞刮削；
- 对私有/回环地址禁用系统代理（避免 HTTP_PROXY 劫持局域网翻译服务）；
- 本地结果缓存 + 服务端缓存：已有译文/缓存命中时不重复请求；强制重译走批量 force 接口；
- 演员别名保护：meta.actors + config.actor_aliases 同组别名；简称别名同步到服务端术语表
  keep_original，并对译文做本地保护词/番号校验。
"""

from __future__ import annotations

import copy
import hashlib
import ipaddress
import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional
from urllib.parse import urlparse

import requests

from .config import DEFAULT_TRANSLATOR_API_URL, TranslationSettings
from .http_client import redact_secrets
from .models import Metadata
from .paths import app_dir

# 本地结果缓存版本：响应结构或保护逻辑调整时自增
API_ENGINE_CACHE_TAG = "api-v1"
# 服务端默认并发 1；批量刮削时串行发送翻译请求，避免堵塞本地 llama.cpp
MAX_CONCURRENT_REQUESTS = 1
_REQUEST_SEMAPHORE = threading.BoundedSemaphore(MAX_CONCURRENT_REQUESTS)
_GLOSSARY_LOCK = threading.Lock()
_GLOSSARY_DONE: set = set()

_JAV_NUMBER_RE = re.compile(r"^(?:\d{2,4}[A-Za-z]{2,10}|[A-Za-z]{1,10}\d{0,4})[-_]?\d{2,7}$")
_FC2_RE = re.compile(r"^FC2[-_]?PPV[-_]?\d{5,}$", re.I)
_JAV_PROVIDERS = {"fanza", "javbus", "javdb", "javlibrary", "madouqu", "madouqu_ext"}
_WESTERN_PROVIDERS = {"theporndb", "theporndb_ext"}

_KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

Logger = Optional[Callable[[str], None]]


class TranslatorApiError(RuntimeError):
    """翻译 API 调用异常（错误信息已脱敏，不包含 API Key）。"""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = int(status or 0)


# ---------------------------------------------------------------------- 基础工具
def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def _name_key(value: Any) -> str:
    return " ".join(str(value or "").split()).strip().casefold()


def _needs_translation_text(text: Any) -> bool:
    """原文是否含日文假名/拉丁字母且不是纯中文；纯中文/纯数字跳过翻译。"""
    value = _clean_text(text)
    if not value:
        return False
    if _CJK_RE.search(value) and not _KANA_RE.search(value) and not _LATIN_RE.search(value):
        return False
    return bool(_KANA_RE.search(value) or _LATIN_RE.search(value))


def _safe_error(exc: BaseException, api_key: str = "") -> str:
    text = str(exc) or exc.__class__.__name__
    text = redact_secrets(text, [api_key] if api_key else None)
    if api_key:
        text = text.replace(api_key, "***")
    text = " ".join(text.split())
    return text[:240]


def _is_local_endpoint(url: str) -> bool:
    """localhost / 回环 / 私有地址 / 链路本地地址：禁用环境代理直连。"""
    try:
        host = (urlparse(str(url or "")).hostname or "").strip().lower()
    except ValueError:
        return False
    if not host:
        return False
    if host in ("localhost", "::1"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved)


def _meta_providers(meta: Metadata) -> List[str]:
    found: List[str] = []
    prov = _clean_text(getattr(meta, "provider", "")).lower()
    if prov:
        found.append(prov)
    raw_ext = getattr(meta, "external_ids", None)
    items: Iterable[Any]
    if isinstance(raw_ext, dict):
        items = list(raw_ext.keys())
    elif isinstance(raw_ext, (list, tuple)):
        items = raw_ext
    else:
        items = []
    for item in items:
        if isinstance(item, dict):
            p = _clean_text(item.get("provider")).lower()
        else:
            p = _clean_text(item).lower()
        if p and p not in found:
            found.append(p)
    return found


def is_jav_number(value: Any) -> bool:
    number = _clean_text(value)
    if not number:
        return False
    if _FC2_RE.match(number):
        return True
    return bool(_JAV_NUMBER_RE.match(number))


def detect_media_type(meta: Metadata) -> str:
    """判定 media_type：'jav' | 'western' | ''（非 JAV/欧美成人源不调用）。"""
    if not isinstance(meta, Metadata):
        return ""
    providers = _meta_providers(meta)
    for prov in providers:
        if prov in _WESTERN_PROVIDERS or prov.startswith("theporndb"):
            return "western"
    for prov in providers:
        if prov in _JAV_PROVIDERS or prov.startswith("jav") or prov.startswith("madouqu"):
            return "jav"
    number = _clean_text(getattr(meta, "number", ""))
    if number and is_jav_number(number):
        return "jav"
    countries = " ".join(str(x or "") for x in (getattr(meta, "countries", None) or []))
    if "日本" in countries or "Japan" in countries:
        return "jav"
    return ""


# ---------------------------------------------------------------------- 演员保护词
def build_actor_protect_terms(actors: Iterable[Any], actor_aliases: Optional[Dict[str, str]] = None,
                              extra_terms: Optional[Iterable[Any]] = None) -> List[str]:
    """生成演员保护词集合：演员原始名 + 同组别名（不写死任何演员名）。

    ``actor_aliases`` 为“原始名 -> 标准名/标准目录名”映射；同一目标标准名下的所有
    原始名与标准名视为同一演员的别名集合。只要组内任一名称命中当前影片演员，
    整组全部纳入保护词。
    """
    originals = [_clean_text(a) for a in (actors or []) if _clean_text(a)]
    terms: List[str] = []
    seen = set()

    def add(term: Any) -> None:
        text = _clean_text(term)
        key = _name_key(text)
        if text and key and key not in seen:
            seen.add(key)
            terms.append(text)

    for item in originals:
        add(item)
    if not originals:
        for item in extra_terms or []:
            add(item)
        return terms

    aliases = actor_aliases if isinstance(actor_aliases, dict) else {}
    groups: Dict[str, Dict[str, Any]] = {}
    for raw, target in aliases.items():
        raw_text, target_text = _clean_text(raw), _clean_text(target)
        if not raw_text or not target_text:
            continue
        key = _name_key(target_text)
        group = groups.setdefault(key, {"names": [], "keys": set()})
        for name in (raw_text, target_text):
            nk = _name_key(name)
            if nk and nk not in group["keys"]:
                group["keys"].add(nk)
                group["names"].append(name)
    original_keys = {_name_key(x) for x in originals}
    for target_key, group in groups.items():
        if target_key in original_keys or (group["keys"] & original_keys):
            for name in group["names"]:
                add(name)
    for item in extra_terms or []:
        add(item)
    return terms


def actor_aliases_from_store(store: Any, actor_aliases: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """把演员资料库（people / person_aliases）的别名组并入 actor_aliases 映射。

    仅用于翻译保护词集合，不改变整理目录命名与演员归并规则；
    人工配置的 actor_aliases 优先，资料库只做补充。读取失败静默返回原映射。
    """
    merged: Dict[str, str] = {}
    for raw, target in (actor_aliases or {}).items():
        raw_text, target_text = _clean_text(raw), _clean_text(target)
        if raw_text and target_text:
            merged[raw_text] = target_text
    if store is None:
        return merged
    try:
        people = store.query(
            "SELECT person_id, name, name_original FROM people WHERE status='active'") or []
        aliases: Dict[str, List[str]] = {}
        try:
            rows = store.query(
                "SELECT pa.person_id, pa.alias FROM person_aliases pa "
                "JOIN people p ON p.person_id=pa.person_id WHERE p.status='active'") or []
            for row in rows:
                pid = _clean_text(row.get("person_id"))
                alias = _clean_text(row.get("alias"))
                if pid and alias:
                    aliases.setdefault(pid, []).append(alias)
        except Exception:  # noqa: BLE001 - 别名表不存在时只用姓名
            aliases = {}
    except Exception:  # noqa: BLE001 - 资料库不可用不影响翻译
        return merged
    for row in people:
        pid = _clean_text(row.get("person_id"))
        name = _clean_text(row.get("name"))
        original = _clean_text(row.get("name_original"))
        canonical = name or original
        if not canonical:
            continue
        group_names = [name, original] + list(aliases.get(pid, []))
        for alias in group_names:
            alias_text = _clean_text(alias)
            if not alias_text or _name_key(alias_text) == _name_key(canonical):
                continue
            merged.setdefault(alias_text, canonical)
    return merged


def _glossary_terms_for(protect_terms: Iterable[Any], actors: Iterable[Any],
                        text_blob: str) -> List[str]:
    """需要同步术语表 keep_original 的别名：非原始演员名、且可能出现在待译文本中。"""
    actor_keys = {_name_key(a) for a in (actors or []) if _clean_text(a)}
    out: List[str] = []
    seen = set()
    for term in protect_terms or []:
        text = _clean_text(term)
        key = _name_key(text)
        if not text or key in actor_keys or key in seen:
            continue
        if text and text in text_blob:
            seen.add(key)
            out.append(text)
    return out


def _missing_protected_terms(original: str, translated: str, terms: Iterable[Any]) -> List[str]:
    missing: List[str] = []
    for term in terms or []:
        text = _clean_text(term)
        if text and text in original and text not in translated:
            missing.append(text)
    return missing


def _missing_number_tokens(original: str, translated: str, number: Any) -> List[str]:
    code = _clean_text(number)
    if code and code in original and code not in translated:
        return [code]
    return []


# ---------------------------------------------------------------------- 客户端
def _normalize_batch_result(result: Any) -> Dict[str, Any]:
    """兼容批量接口可能的包装结构，取出 MetadataResponse 字段。"""
    if not isinstance(result, dict):
        return {}
    for key in ("metadata", "data", "response", "result"):
        nested = result.get(key)
        if isinstance(nested, dict) and (
            "title_cn" in nested or "overview_cn" in nested or "status" in nested
        ):
            return nested
    return result


class LocalTranslatorApiClient:
    """本地翻译 API 客户端（Key 只在请求头，不落日志）。"""

    def __init__(self, api_url: str = "", api_key: str = "", timeout: float = 120.0,
                 target_lang: str = "zh-CN") -> None:
        base = _clean_text(api_url) or DEFAULT_TRANSLATOR_API_URL
        if base.endswith("/"):
            base = base.rstrip("/")
        if base.endswith("/docs"):
            base = base[:-5].rstrip("/")
        self.base_url = base
        self.api_key = _clean_text(api_key)
        try:
            self.timeout = float(timeout)
        except (TypeError, ValueError):
            self.timeout = 120.0
        self.target_lang = _clean_text(target_lang) or "zh-CN"
        self.session = requests.Session()
        # 局域网/本机服务禁用环境代理，避免 HTTP_PROXY 劫持本地翻译请求
        if _is_local_endpoint(self.base_url):
            self.session.trust_env = False
        self.session.headers.update({
            "Accept": "application/json",
            "User-Agent": "ScraperCraft/1.1 local-translator-api",
        })

    # ------------------------------------------------------------------ 底层请求
    def _request(self, method: str, path: str, *, payload: Any = None, params: Any = None,
                 timeout: Optional[float] = None) -> Any:
        url = self.base_url + "/" + str(path or "").lstrip("/")
        headers: Dict[str, str] = {}
        if self.api_key:
            headers["X-API-Key"] = self.api_key
        if payload is not None:
            headers["Content-Type"] = "application/json"
        req_timeout = self.timeout if timeout is None else float(timeout)
        try:
            response = self.session.request(
                str(method or "GET").upper(), url, json=payload, params=params,
                headers=headers, timeout=req_timeout,
            )
        except requests.exceptions.Timeout as exc:
            raise TranslatorApiError("翻译 API 请求超时（%.0f 秒）" % req_timeout) from exc
        except requests.exceptions.RequestException as exc:
            raise TranslatorApiError("翻译 API 连接失败：%s" % _safe_error(exc, self.api_key)) from exc
        status = int(response.status_code)
        if status in (401, 403):
            raise TranslatorApiError("翻译 API 鉴权失败（HTTP %d），请检查 API Key" % status, status)
        if status >= 400:
            detail = ""
            try:
                body = response.json()
                if isinstance(body, dict):
                    raw = body.get("detail") or body.get("error") or body.get("message") or body
                    detail = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
                else:
                    detail = str(body)
            except ValueError:
                detail = (response.text or "").strip()
            detail = redact_secrets(str(detail), [self.api_key] if self.api_key else None)
            if self.api_key:
                detail = detail.replace(self.api_key, "***")
            detail = " ".join(detail.split())[:200]
            raise TranslatorApiError("翻译 API 返回错误（HTTP %d）：%s" % (status, detail or "无响应内容"), status)
        if not (response.content or b"").strip():
            return {}
        try:
            return response.json()
        except ValueError as exc:
            raise TranslatorApiError("翻译 API 返回非 JSON 响应", status) from exc

    # ------------------------------------------------------------------ 公开接口
    def health(self) -> Dict[str, Any]:
        data = self._request("GET", "/health", timeout=min(self.timeout, 15.0))
        return data if isinstance(data, dict) else {"status": "ok", "raw": data}

    def translate_metadata(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        data = self._request("POST", "/translate/metadata", payload=payload)
        if not isinstance(data, dict):
            raise TranslatorApiError("翻译 API 返回格式异常（非对象）")
        return data

    def translate_metadata_force(self, payload: Dict[str, Any], *,
                                 poll_interval: float = 0.5) -> Dict[str, Any]:
        """强制重译：POST /translate/batch（force=true，单条）+ 轮询任务结果。"""
        created = self._request(
            "POST", "/translate/batch",
            payload={"items": [payload], "concurrency": 1, "force": True},
        )
        if not isinstance(created, dict):
            raise TranslatorApiError("强制重译创建任务返回格式异常")
        task_id = _clean_text(created.get("task_id"))
        if not task_id:
            raise TranslatorApiError("强制重译未返回 task_id")
        deadline = time.monotonic() + max(self.timeout, 1.0)
        pending_statuses = {"pending", "queued", "running", "processing", "in_progress", "submitted"}
        failed_statuses = {"failed", "error", "cancelled", "canceled", "timeout"}
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TranslatorApiError("强制重译等待结果超时")
            data = self._request(
                "GET", "/translate/batch/%s" % task_id,
                params={"include_items": "true"},
                timeout=min(15.0, max(1.0, remaining)),
            )
            if not isinstance(data, dict):
                raise TranslatorApiError("强制重译查询返回格式异常")
            status = _clean_text(data.get("status")).lower()
            items = data.get("items") if isinstance(data.get("items"), list) else []
            item = items[0] if items and isinstance(items[0], dict) else None
            result = _normalize_batch_result(item.get("result")) if item else {}
            if result and ("title_cn" in result or "overview_cn" in result or "status" in result):
                if status in failed_statuses and not result.get("title_cn") and not result.get("overview_cn"):
                    raise TranslatorApiError("强制重译失败：%s" % (
                        _clean_text(item.get("error") or data.get("error") or status)))
                return result
            if status in failed_statuses:
                raise TranslatorApiError("强制重译失败：%s" % (
                    _clean_text((item or {}).get("error") or data.get("error") or status)))
            if item and _clean_text(item.get("status")).lower() in failed_statuses:
                raise TranslatorApiError("强制重译失败：%s" % (
                    _clean_text(item.get("error") or "任务失败")))
            if status and status not in pending_statuses and item is None and not data.get("error"):
                # 任务已完成但无 items（include_items 未返回）：再查一次仍无则视为失败
                raise TranslatorApiError("强制重译任务已完成但未返回结果")
            time.sleep(min(poll_interval, max(0.05, deadline - time.monotonic())))

    def _find_glossary_entry(self, term: str, target_lang: str) -> bool:
        data = self._request(
            "GET", "/glossary",
            params={"q": term, "target_lang": target_lang, "limit": 50},
            timeout=min(self.timeout, 20.0),
        )
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return False
        key = _name_key(term)
        for item in items:
            if not isinstance(item, dict):
                continue
            if _name_key(item.get("source_term")) != key:
                continue
            if not bool(item.get("keep_original")):
                continue
            if item.get("enabled") is False:
                continue
            item_target = _clean_text(item.get("target_lang")) or "zh-CN"
            if item_target != target_lang:
                continue
            return True
        return False

    def ensure_glossary_terms(self, terms: Iterable[Any], target_lang: str = "",
                              log: Logger = None) -> int:
        """确保别名简称在服务端术语表里有 keep_original 保护条目；返回新建数量。"""
        target = _clean_text(target_lang) or self.target_lang or "zh-CN"
        created = 0
        for raw in terms or []:
            term = _clean_text(raw)
            if not term:
                continue
            cache_key = (self.base_url.casefold(), target, _name_key(term))
            with _GLOSSARY_LOCK:
                if cache_key in _GLOSSARY_DONE:
                    continue
            try:
                if self._find_glossary_entry(term, target):
                    with _GLOSSARY_LOCK:
                        _GLOSSARY_DONE.add(cache_key)
                    continue
            except TranslatorApiError as exc:
                if log:
                    log("本地翻译 API：查询术语表失败（%s），继续翻译" % _safe_error(exc, self.api_key))
                continue
            payload = {
                "source_lang": "*",
                "target_lang": target,
                "source_term": term,
                "target_term": "",
                "category": "actor",
                "priority": 90,
                "keep_original": True,
                "enabled": True,
                "note": "ScraperCraft actor alias protection",
            }
            try:
                self._request("POST", "/glossary", payload=payload, timeout=min(self.timeout, 20.0))
                created += 1
                with _GLOSSARY_LOCK:
                    _GLOSSARY_DONE.add(cache_key)
            except TranslatorApiError as exc:
                if exc.status == 409:
                    with _GLOSSARY_LOCK:
                        _GLOSSARY_DONE.add(cache_key)
                    continue
                if log:
                    log("本地翻译 API：写入术语表 keep_original 失败（%s）：%s" % (
                        term, _safe_error(exc, self.api_key)))
        return created


# ---------------------------------------------------------------------- 本地缓存
class TranslatorApiCache:
    """metadata 翻译结果 SQLite 缓存（按原始输入+保护词+服务地址指纹）。"""

    def __init__(self, path: Optional[Any] = None, enabled: bool = True) -> None:
        self.path = Path(path) if path is not None else (app_dir() / "data" / "translation_api_cache.sqlite3")
        self.enabled = bool(enabled)
        self._lock = threading.Lock()

    def _connect(self) -> Optional[sqlite3.Connection]:
        if not self.enabled:
            return None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.path), timeout=5)
            conn.execute(
                "CREATE TABLE IF NOT EXISTS metadata_translations ("
                "key TEXT PRIMARY KEY, payload TEXT, result TEXT, updated_at INTEGER)"
            )
            conn.commit()
            return conn
        except (OSError, sqlite3.Error):
            return None

    @staticmethod
    def make_key(api_url: str, payload: Dict[str, Any], protect_terms: Iterable[Any]) -> str:
        body = {
            "v": API_ENGINE_CACHE_TAG,
            "api": _clean_text(api_url),
            "payload": payload,
            "protect": [_clean_text(t) for t in (protect_terms or [])],
        }
        raw = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        if not self.enabled:
            return None
        with self._lock:
            conn = self._connect()
            if conn is None:
                return None
            try:
                row = conn.execute(
                    "SELECT result FROM metadata_translations WHERE key=?", (str(key),)
                ).fetchone()
                if not row or not row[0]:
                    return None
                data = json.loads(row[0])
                return data if isinstance(data, dict) else None
            except (sqlite3.Error, ValueError, TypeError):
                return None
            finally:
                conn.close()

    def set(self, key: str, payload: Dict[str, Any], result: Dict[str, Any]) -> None:
        if not self.enabled:
            return
        with self._lock:
            conn = self._connect()
            if conn is None:
                return
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO metadata_translations (key, payload, result, updated_at) "
                    "VALUES (?,?,?,?)",
                    (str(key), json.dumps(payload, ensure_ascii=False),
                     json.dumps(result, ensure_ascii=False), int(time.time())),
                )
                conn.commit()
            except (sqlite3.Error, TypeError, ValueError):
                pass
            finally:
                conn.close()


# ---------------------------------------------------------------------- 结果应用
_FAILED_FIELD_STATUSES = {"failed", "error", "failure", "unauthorized", "timeout", "rejected"}
_EMPTY_FIELD_STATUSES = {"skipped", "empty", "not_found", "none"}


def _field_status_usable(result: Dict[str, Any], field_status_key: str) -> bool:
    overall = _clean_text(result.get("status")).lower()
    if overall in ("failed", "error", "failure", "unauthorized", "forbidden"):
        return False
    field_status = _clean_text(result.get(field_status_key)).lower()
    if field_status in _FAILED_FIELD_STATUSES or field_status in _EMPTY_FIELD_STATUSES:
        return False
    return True


def _translation_usable(candidate: Any, original: str, result: Dict[str, Any],
                        field_status_key: str) -> str:
    text = _clean_text(candidate)
    if not text:
        return ""
    if not _field_status_usable(result, field_status_key):
        return ""
    if text == _clean_text(original):
        # 原文需要翻译时，译文与原文完全相同视为未翻译（避免写脏结果）
        if _needs_translation_text(original):
            return ""
    return text


def _copy_metadata(meta: Metadata) -> Metadata:
    return Metadata(**{f: copy.deepcopy(getattr(meta, f)) for f in Metadata.__dataclass_fields__})


def _log_event(log: Logger, message: str) -> None:
    if log:
        try:
            log(message)
        except Exception:  # noqa: BLE001 - 日志回调失败不影响翻译/刮削
            pass


def apply_local_api_translation(
    meta: Metadata,
    settings: TranslationSettings,
    *,
    actor_aliases: Optional[Dict[str, str]] = None,
    log: Logger = None,
    cache: Optional[TranslatorApiCache] = None,
) -> Metadata:
    """调用本地翻译 API，返回带 title_cn/overview_cn 的 Metadata 副本。

    原始字段永不修改；任何异常/失败都回退（返回原文副本/已保留的译文），不抛出。
    """
    if not isinstance(meta, Metadata):
        return meta
    norm = settings.normalized() if isinstance(settings, TranslationSettings) else TranslationSettings.from_dict(
        getattr(settings, "__dict__", {}) or {}
    )
    if not norm.enabled:
        return meta
    new = _copy_metadata(meta)

    media_type = detect_media_type(meta)
    if not media_type:
        _log_event(log, "本地翻译 API 跳过：非 JAV/欧美成人来源（provider=%s）" % _clean_text(meta.provider))
        return new
    if media_type == "jav" and not norm.translate_jav:
        _log_event(log, "本地翻译 API 跳过：日本 JAV 翻译开关关闭")
        return new
    if media_type == "western" and not norm.translate_western:
        _log_event(log, "本地翻译 API 跳过：欧美成人影片翻译开关关闭")
        return new

    actors = [_clean_text(a) for a in (meta.actors or []) if _clean_text(a)]
    protect_terms = build_actor_protect_terms(
        actors, actor_aliases, extra_terms=getattr(meta, "actor_protect_terms", None),
    )
    new.actor_protect_terms = list(protect_terms)
    existing_title_cn = _clean_text(getattr(meta, "title_cn", ""))
    existing_overview_cn = _clean_text(getattr(meta, "overview_cn", ""))

    # 原始标题优先取 original_title（复用既有字段），没有时回退 title
    title_source = _clean_text(meta.original_title) or _clean_text(meta.title)
    overview_source = _clean_text(meta.plot)
    want_title = bool(title_source) and _needs_translation_text(title_source)
    want_overview = (norm.scope == "title_overview" and bool(overview_source)
                     and _needs_translation_text(overview_source))
    if not want_title and not want_overview and not norm.force_retranslate:
        _log_event(log, "本地翻译 API 跳过：原文为空或已是中文，无需翻译")
        return new

    if norm.force_retranslate:
        need_title, need_overview = want_title, want_overview
    else:
        need_title = want_title and not existing_title_cn
        need_overview = want_overview and not existing_overview_cn
        if not need_title and not need_overview:
            _log_event(log, "本地翻译 API：已有中文翻译，跳过请求")
            return new

    if not norm.api_key:
        _log_event(log, "本地翻译 API 未配置 API Key，跳过翻译并保留原文")
        return new

    send_title = title_source if need_title else ""
    send_overview = overview_source if need_overview else ""
    if not send_title and not send_overview:
        return new
    api_url = norm.api_url or DEFAULT_TRANSLATOR_API_URL
    payload: Dict[str, Any] = {
        "title": send_title,
        "overview": send_overview,
        "actors": actors,
        "studio": _clean_text(meta.studio),
        "source_lang": norm.source_language or "auto",
        "target_lang": norm.target_language or "zh-CN",
        "media_type": media_type,
    }
    text_blob = "\n".join(x for x in (send_title, send_overview) if x)
    glossary_terms = _glossary_terms_for(protect_terms, actors, text_blob)

    cache_obj = cache if cache is not None else TranslatorApiCache(enabled=norm.cache_enabled)
    cache_key: Optional[str] = None
    result: Optional[Dict[str, Any]] = None
    if norm.cache_enabled and not norm.force_retranslate:
        cache_key = TranslatorApiCache.make_key(api_url, payload, protect_terms)
        cached = cache_obj.get(cache_key)
        if isinstance(cached, dict):
            result = cached
            _log_event(log, "本地翻译 API：命中本地缓存，跳过网络请求")

    if result is None:
        client = LocalTranslatorApiClient(
            api_url, norm.api_key, timeout=norm.timeout, target_lang=norm.target_language,
        )
        try:
            with _REQUEST_SEMAPHORE:
                if glossary_terms:
                    try:
                        client.ensure_glossary_terms(glossary_terms, norm.target_language, log=log)
                    except Exception as exc:  # noqa: BLE001 - 术语表失败仍继续翻译
                        _log_event(log, "本地翻译 API：术语表保护同步失败：%s" % _safe_error(exc, norm.api_key))
                if norm.force_retranslate:
                    try:
                        result = client.translate_metadata_force(payload)
                    except Exception as exc:  # noqa: BLE001 - 强制重译失败回退普通接口
                        _log_event(log, "本地翻译 API：强制重译失败，回退普通接口：%s" % _safe_error(exc, norm.api_key))
                        result = client.translate_metadata(payload)
                else:
                    result = client.translate_metadata(payload)
        except Exception as exc:  # noqa: BLE001 - 任何 API 失败都不得中断刮削
            _log_event(log, "本地翻译 API 调用失败，保留原文：%s" % _safe_error(exc, norm.api_key))
            return new
        if not isinstance(result, dict):
            _log_event(log, "本地翻译 API 返回格式异常，保留原文")
            return new
        result = _normalize_batch_result(result)
        if norm.cache_enabled and cache_key and (
            _clean_text(result.get("title_cn")) or _clean_text(result.get("overview_cn"))
        ):
            try:
                cache_obj.set(cache_key, payload, result)
            except Exception:  # noqa: BLE001
                pass

    status_text = _clean_text(result.get("status")).lower() or "unknown"
    title_status = _clean_text(result.get("title_status")).lower()
    overview_status = _clean_text(result.get("overview_status")).lower()
    error_text = _clean_text(result.get("error"))
    if error_text:
        error_text = redact_secrets(error_text, [norm.api_key]).replace(norm.api_key, "***")[:160]

    title_ok = False
    overview_ok = False
    if need_title:
        candidate = _translation_usable(result.get("title_cn"), title_source, result, "title_status")
        if candidate:
            missing_terms = _missing_protected_terms(title_source, candidate, protect_terms)
            missing_numbers = _missing_number_tokens(title_source, candidate, meta.number)
            if missing_terms:
                _log_event(log, "本地翻译 API：标题译文丢失演员保护词（%s），回退原文" % "、".join(missing_terms[:3]))
            elif missing_numbers:
                _log_event(log, "本地翻译 API：标题译文未保留番号（%s），回退原文" % "、".join(missing_numbers))
            else:
                new.title_cn = candidate
                title_ok = True
        else:
            _log_event(log, "本地翻译 API：标题译文不可用，保留原文（status=%s, title_status=%s）"
                       % (status_text, title_status or "-"))
    if need_overview:
        candidate = _translation_usable(result.get("overview_cn"), overview_source, result, "overview_status")
        if candidate:
            missing_terms = _missing_protected_terms(overview_source, candidate, protect_terms)
            missing_numbers = _missing_number_tokens(overview_source, candidate, meta.number)
            if missing_terms:
                _log_event(log, "本地翻译 API：简介译文丢失演员保护词（%s），回退原文" % "、".join(missing_terms[:3]))
            elif missing_numbers:
                _log_event(log, "本地翻译 API：简介译文未保留番号（%s），回退原文" % "、".join(missing_numbers))
            else:
                new.overview_cn = candidate
                overview_ok = True
        else:
            _log_event(log, "本地翻译 API：简介译文不可用，保留原文（status=%s, overview_status=%s）"
                       % (status_text, overview_status or "-"))
    if title_ok or overview_ok:
        _log_event(log, "本地翻译 API 完成（media_type=%s，标题%s，简介%s）" % (
            media_type,
            "已翻译" if title_ok else ("已有译文" if existing_title_cn and not need_title else "未采用"),
            ("已翻译" if overview_ok else ("已有译文" if existing_overview_cn and not need_overview else "未采用"))
            if norm.scope == "title_overview" else "未请求",
        ))
    else:
        detail = ("，error=%s" % error_text) if error_text else ""
        _log_event(log, "本地翻译 API 未得到可用译文，保留原文（status=%s%s）" % (status_text, detail))
    return new


def verify_sample(settings: TranslationSettings, title: str = "", overview: str = "",
                  actor_aliases: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """设置页“验证元数据翻译”按钮：调用真实服务并返回结果字典（异常由调用方捕获）。"""
    norm = settings.normalized()
    if not norm.api_key:
        raise TranslatorApiError("未配置 API Key")
    sample_title = _clean_text(title) or "【独占配信】新人NO.1STYLE AVデビュー"
    sample_overview = _clean_text(overview) or "彼女は都会の小さなカフェで働いている。ある日、常連客の一人が店を訪れ……"
    payload = {
        "title": sample_title,
        "overview": sample_overview,
        "actors": [],
        "studio": "",
        "source_lang": norm.source_language or "auto",
        "target_lang": norm.target_language or "zh-CN",
        "media_type": "jav",
    }
    client = LocalTranslatorApiClient(
        norm.api_url or DEFAULT_TRANSLATOR_API_URL, norm.api_key,
        timeout=norm.timeout, target_lang=norm.target_language,
    )
    try:
        health = client.health()
    except Exception:  # noqa: BLE001 - health 不作为翻译必要条件
        health = {}
    result = client.translate_metadata(payload)
    result = _normalize_batch_result(result)
    return {
        "health": health,
        "result": result,
        "title": _clean_text(result.get("title_cn")) or sample_title,
        "overview": _clean_text(result.get("overview_cn")) or sample_overview,
        "status": _clean_text(result.get("status")) or "unknown",
    }
