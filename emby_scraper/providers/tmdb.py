# -*- coding: utf-8 -*-
"""TMDB 数据源 Provider（官方 API v3，v0.8.0 U6）。

- 认证：``api_key``（v3）或 ``access_token``（v4 Read Access Token），只接受
  options / 环境变量 ``TMDB_API_KEY`` / ``TMDB_ACCESS_TOKEN`` 注入，绝不硬编码；
- 未配置密钥：不发起任何网络请求，直接抛 ``ProviderAuthError``（文案明确“未配置 TMDB API Key”）；
- 网络请求统一走 ``HttpClient``（SSRF 防护、超时、重试、大小限制、错误映射），
  错误/日志/健康状态中的密钥经 ``redact_secrets`` 脱敏；
- 能力：搜索（movie/tv）、详情（含演职员/外部 ID/图片候选）、按网址解析、图片下载、健康检查；
- 失败隔离：任何异常只属于本数据源，由调度层（ProviderPool）记录，不影响其他源。
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from ..config import NetworkSettings
from ..errors import (
    NetworkError,
    NotFoundError,
    ParseError,
    ProviderAuthError,
    ProviderError,
)
from ..http_client import HttpClient, MAX_IMAGE_BYTES, redact_secrets, safe_url
from ..models import ImageCandidate, ImageDownload, Metadata, SearchResult
from .base import BaseProvider
from .registry import register_provider

PROVIDER_KEY = "tmdb"
API_BASE = "https://api.themoviedb.org/3"
IMAGE_BASE = "https://image.tmdb.org/t/p"
WEB_BASE = "https://www.themoviedb.org"

_API_KEY_ENV = "TMDB_API_KEY"
_ACCESS_TOKEN_ENV = "TMDB_ACCESS_TOKEN"
_ALLOWED_IMAGE_SIZES = ("original", "w780", "w500", "w1280")
_SAFE_SIZE_RE = re.compile(r"^(?:original|w(?:92|154|185|300|342|400|500|780|1280)|h(?:632|900|1080))$")


def image_url(file_path: str, size: str = "original") -> str:
    path = str(file_path or "").strip()
    if not path:
        return ""
    if path.startswith("http://") or path.startswith("https://"):
        return path
    sz = str(size or "").strip().lower()
    if not _SAFE_SIZE_RE.match(sz):
        sz = "original"
    if not path.startswith("/"):
        path = "/" + path
    return "%s/%s%s" % (IMAGE_BASE, sz, path)


def _year_of(date_text: Any) -> str:
    text = str(date_text or "").strip()
    return text[:4] if len(text) >= 4 and text[:4].isdigit() else ""


def _names(items: Any, key: str = "name") -> List[str]:
    out: List[str] = []
    for item in list(items or []):
        if isinstance(item, dict):
            value = str(item.get(key) or "").strip()
            if value and value not in out:
                out.append(value)
    return out


def normalize_search_item(raw: Dict[str, Any], size: str = "w500") -> Optional[SearchResult]:
    """把 /search/multi 的单条结果标准化为 SearchResult（保留电影/剧集类型）。"""
    if not isinstance(raw, dict):
        return None
    media_type = str(raw.get("media_type") or "").strip().lower()
    if media_type not in ("movie", "tv"):
        return None
    tid = raw.get("id")
    if tid is None:
        return None
    title = str(raw.get("title") or raw.get("name") or "").strip()
    if not title:
        return None
    original = str(raw.get("original_title") or raw.get("original_name") or "").strip()
    date_text = raw.get("release_date") if media_type == "movie" else raw.get("first_air_date")
    poster = image_url(str(raw.get("poster_path") or ""), "w342")
    try:
        score = float(raw.get("popularity") or 0.0)
    except (TypeError, ValueError):
        score = 0.0
    return SearchResult(
        provider=PROVIDER_KEY,
        id="%s:%s" % (media_type, tid),
        title=title,
        year=_year_of(date_text),
        sub_title=original,
        kind_hint=media_type,
        image=poster,
        url="%s/%s/%s" % (WEB_BASE, media_type, tid),
        score=score,
        provider_display="TMDB",
        extra={"media_type": media_type, "tmdb_id": str(tid)},
    )


def normalize_detail(raw: Dict[str, Any], media_type: str, subject_id: str,
                     image_size: str = "original") -> Metadata:
    """把 /movie/{id} 或 /tv/{id} 详情（含 credits/external_ids/images）转为统一 Metadata。"""
    if not isinstance(raw, dict) or not (raw.get("title") or raw.get("name")):
        raise ParseError("TMDB 详情返回内容异常（缺少标题）")
    is_tv = media_type == "tv"
    title = str(raw.get("title") or raw.get("name") or "").strip()
    original = str(raw.get("original_title") or raw.get("original_name") or "").strip()
    date_text = str((raw.get("release_date") if not is_tv else raw.get("first_air_date")) or "").strip()
    genres = _names(raw.get("genres"))
    countries = _names(raw.get("production_countries"))
    languages: List[str] = []
    for item in list(raw.get("spoken_languages") or []):
        if isinstance(item, dict):
            name = str(item.get("english_name") or item.get("name") or "").strip()
            if name and name not in languages:
                languages.append(name)
    runtime = 0
    if is_tv:
        for cand in list(raw.get("episode_run_time") or []):
            try:
                if int(cand or 0) > 0:
                    runtime = int(cand)
                    break
            except (TypeError, ValueError):
                continue
        if runtime <= 0 and isinstance(raw.get("last_episode_to_air"), dict):
            try:
                runtime = int(raw["last_episode_to_air"].get("runtime") or 0)
            except (TypeError, ValueError):
                runtime = 0
    else:
        try:
            runtime = int(raw.get("runtime") or 0)
        except (TypeError, ValueError):
            runtime = 0
    rating: Optional[float] = None
    try:
        vote = float(raw.get("vote_average") or 0.0)
        if vote > 0:
            rating = round(vote, 1)
    except (TypeError, ValueError):
        rating = None

    credits = raw.get("credits") if isinstance(raw.get("credits"), dict) else {}
    cast = list(credits.get("cast") or [])
    cast_sorted = sorted(
        [c for c in cast if isinstance(c, dict)],
        key=lambda c: (int(c.get("order") or 0) if str(c.get("order") or "0").isdigit() else 999),
    )
    actors: List[str] = []
    for member in cast_sorted:
        name = str(member.get("name") or "").strip()
        if name and name not in actors:
            actors.append(name)
        if len(actors) >= 20:
            break
    directors: List[str] = []
    for member in list(credits.get("crew") or []):
        if isinstance(member, dict) and str(member.get("job") or "") == "Director":
            name = str(member.get("name") or "").strip()
            if name and name not in directors:
                directors.append(name)
    if is_tv:
        for person in list(raw.get("created_by") or []):
            if isinstance(person, dict):
                name = str(person.get("name") or "").strip()
                if name and name not in directors:
                    directors.append(name)

    poster_paths: List[str] = []
    if raw.get("poster_path"):
        poster_paths.append(image_url(str(raw["poster_path"]), "w500"))
    images = raw.get("images") if isinstance(raw.get("images"), dict) else {}
    for item in list(images.get("posters") or []):
        if isinstance(item, dict):
            url = image_url(str(item.get("file_path") or ""), "w500")
            if url and url not in poster_paths:
                poster_paths.append(url)
    fanarts: List[ImageCandidate] = []
    seen_backdrops = set()
    for item in list(images.get("backdrops") or []):
        if not isinstance(item, dict):
            continue
        url = image_url(str(item.get("file_path") or ""), image_size)
        if not url or url in seen_backdrops:
            continue
        seen_backdrops.add(url)
        try:
            width = int(item.get("width") or 0)
            height = int(item.get("height") or 0)
        except (TypeError, ValueError):
            width = height = 0
        fanarts.append(ImageCandidate(
            url=url, width=width, height=height,
            description=str(item.get("iso_639_1") or ""),
        ))

    ext_raw = raw.get("external_ids") if isinstance(raw.get("external_ids"), dict) else {}
    tid = str(raw.get("id") or subject_id or "")
    page_url = "%s/%s/%s" % (WEB_BASE, media_type, tid)
    external_ids: List[Dict[str, str]] = [
        {"provider": "tmdb", "id": tid, "url": page_url},
    ]
    imdb_id = str(ext_raw.get("imdb_id") or "").strip()
    if imdb_id:
        external_ids.append({"provider": "imdb", "id": imdb_id,
                             "url": "https://www.imdb.com/title/%s/" % imdb_id})
    tvdb_id = ext_raw.get("tvdb_id")
    if tvdb_id:
        external_ids.append({"provider": "tvdb", "id": str(tvdb_id)})

    studio = ""
    companies = list(raw.get("production_companies") or [])
    if companies and isinstance(companies[0], dict):
        studio = str(companies[0].get("name") or "").strip()
    series = ""
    collection = raw.get("belongs_to_collection")
    if isinstance(collection, dict) and collection.get("name"):
        series = str(collection.get("name") or "").strip()
    episodes_count = 0
    if is_tv:
        try:
            episodes_count = int(raw.get("number_of_episodes") or 0)
        except (TypeError, ValueError):
            episodes_count = 0
    aka: List[str] = []
    # 详情接口不返回 alternative_titles；original_title 与 title 不同时作为别名候选
    if original and original != title:
        aka.append(original)
    extra: Dict[str, Any] = {}
    if series:
        extra["set"] = {"name": series}
    return Metadata(
        provider=PROVIDER_KEY,
        id=tid,
        title=title,
        original_title=original,
        kind=media_type,
        is_tv=is_tv,
        year=_year_of(date_text),
        premiered=date_text,
        plot=str(raw.get("overview") or "").strip(),
        genres=genres,
        countries=countries,
        languages=languages,
        runtime=runtime,
        rating=rating,
        directors=directors,
        actors=actors,
        aka=aka,
        tags=[],
        poster_urls=poster_paths,
        fanart_candidates=fanarts,
        detail_url=page_url,
        episodes_count=episodes_count,
        extra=extra,
        number="",
        studio=studio,
        publisher="",
        series=series,
        external_ids=external_ids,
        image_meta={"image_size": image_size, "backdrop_count": len(fanarts),
                    "poster_count": len(poster_paths)},
    )


def parse_subject_url(url: str) -> Optional[str]:
    """解析 TMDB 影片/剧集页面网址，返回 ``movie:ID`` / ``tv:ID``；其他返回 None。"""
    text = str(url or "").strip()
    if not text:
        return None
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if host not in ("www.themoviedb.org", "themoviedb.org", "m.themoviedb.org"):
        return None
    segs = [s for s in parts.path.split("/") if s]
    if len(segs) < 2:
        return None
    media_type = segs[0].lower()
    if media_type not in ("movie", "tv"):
        return None
    digits = ""
    for ch in segs[1]:
        if ch.isdigit():
            digits += ch
        else:
            break
    if not digits:
        return None
    return "%s:%s" % (media_type, digits)


@register_provider
class TmdbProvider(BaseProvider):
    key = PROVIDER_KEY
    display_name = "TMDB"
    description = "TMDB 官方 API v3：电影/剧集元数据、海报与横版背景图（需配置 API Key 或 Access Token）。"
    supports_direct_url = True
    internal_retries = True
    image_roles = ("poster", "fanart")
    image_hosts = ("image.tmdb.org",)
    options_schema = [
        {"name": "api_key", "label": "API Key (v3)", "type": "password", "default": "",
         "help": "TMDB v3 API Key；与 Access Token 二选一，优先使用 API Key。也可用环境变量 TMDB_API_KEY 注入。"},
        {"name": "access_token", "label": "Access Token (v4)", "type": "password", "default": "",
         "help": "TMDB v4 Read Access Token；也可用环境变量 TMDB_ACCESS_TOKEN 注入。"},
        {"name": "language", "label": "元数据语言", "type": "text", "default": "zh-CN",
         "help": "详情返回语言，如 zh-CN / en-US。"},
        {"name": "include_adult", "label": "包含成人内容", "type": "bool", "default": False,
         "help": "搜索时是否包含成人内容（默认关闭）。"},
        {"name": "image_size", "label": "背景图尺寸", "type": "choice",
         "choices": ["original", "w1280", "w780"], "default": "original",
         "help": "fanart 背景图下载尺寸（海报固定 w500）。"},
    ]

    def __init__(self, network: Optional[NetworkSettings] = None,
                 options: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(network=network, options=options)
        opts = self.options if isinstance(self.options, dict) else {}
        self.api_key = str(opts.get("api_key") or os.environ.get(_API_KEY_ENV) or "").strip()
        self.access_token = str(opts.get("access_token") or os.environ.get(_ACCESS_TOKEN_ENV) or "").strip()
        self.language = str(opts.get("language") or "zh-CN").strip() or "zh-CN"
        self.include_adult = bool(opts.get("include_adult", False))
        size = str(opts.get("image_size") or "original").strip().lower()
        self.image_size = size if size in _ALLOWED_IMAGE_SIZES else "original"
        self._http_client: Optional[HttpClient] = None

    # ------------------------------------------------------------------ 密钥 / 客户端
    def _secret_values(self) -> List[str]:
        return [s for s in (self.api_key, self.access_token) if s]

    def is_configured(self) -> bool:
        return bool(self.api_key or self.access_token)

    def _require_auth(self) -> None:
        if not (self.api_key or self.access_token):
            raise ProviderAuthError(
                "未配置 TMDB API Key：请在设置→数据源管理→TMDB 填写 api_key 或 access_token"
                "（也可设置环境变量 TMDB_API_KEY / TMDB_ACCESS_TOKEN）"
            )

    def _http(self) -> Any:
        if self._http_client is None:
            self._http_client = HttpClient(
                self.network, timeout=self.network.timeout, retries=2,
                secrets=self._secret_values(), user_agent="MadouEmbyScraper-TMDB",
            )
        return self._http_client

    def _redact(self, text: Any) -> str:
        return redact_secrets(text, self._secret_values())

    def _get_json(self, path: str, params: Optional[Dict[str, Any]] = None,
                  timeout: Optional[float] = None) -> Dict[str, Any]:
        self._require_auth()
        url = API_BASE + path
        q: Dict[str, Any] = {"language": self.language}
        if params:
            q.update(params)
        headers = {"Accept": "application/json"}
        if self.api_key:
            q["api_key"] = self.api_key
        else:
            headers["Authorization"] = "Bearer " + self.access_token
        client = self._http()
        try:
            if hasattr(client, "request"):
                _, _, body, _ = client.request("GET", url, params=q, headers=headers,
                                               timeout=timeout or self.network.timeout)
            elif hasattr(client, "get_json"):
                data = client.get_json(url, params=q, headers=headers,
                                       timeout=timeout or self.network.timeout)
                return data if isinstance(data, dict) else {}
            else:  # pragma: no cover - 测试替身至少实现 request/get_json
                raise ProviderError("TMDB HTTP 客户端不可用")
        except ProviderAuthError as exc:
            text = self._redact(str(exc))
            raise ProviderAuthError(
                "TMDB 鉴权失败：API Key / Access Token 无效或已失效（%s）" % text
            ) from exc
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NetworkError("TMDB 请求失败：%s" % self._redact(str(exc))) from exc
        try:
            data = json.loads(body.decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError, AttributeError) as exc:
            raise ParseError("TMDB 返回的不是合法 JSON") from exc
        if not isinstance(data, dict):
            raise ParseError("TMDB 返回格式异常")
        return data

    # ------------------------------------------------------------------ Provider 接口
    def search(self, keyword: str, limit: int = 20) -> List[SearchResult]:
        kw = str(keyword or "").strip()
        if not kw:
            return []
        self._require_auth()
        params = {"query": kw, "include_adult": "true" if self.include_adult else "false", "page": 1}
        data = self._get_json("/search/multi", params)
        out: List[SearchResult] = []
        seen = set()
        for raw in list(data.get("results") or []):
            item = normalize_search_item(raw if isinstance(raw, dict) else {})
            if item is None or item.id in seen:
                continue
            seen.add(item.id)
            out.append(item)
            if len(out) >= max(1, int(limit or 20)):
                break
        return out

    def fetch_metadata(self, subject_id: str) -> Metadata:
        return self.get_detail(subject_id)

    def get_detail(self, subject_id: str) -> Metadata:
        self._require_auth()
        text = str(subject_id or "").strip()
        if not text:
            raise NotFoundError("缺少 TMDB 条目 ID")
        media_type = ""
        tid = text
        if ":" in text:
            media_type, tid = text.split(":", 1)
            media_type = media_type.strip().lower()
            if media_type not in ("movie", "tv"):
                raise NotFoundError("不支持的 TMDB 条目类型：%s" % media_type)
        tid = tid.strip()
        if not tid or not tid.isdigit():
            raise NotFoundError("无效的 TMDB 条目 ID：%s" % text)
        append = "credits,external_ids,images"
        if media_type:
            data = self._get_json("/%s/%s" % (media_type, tid), {"append_to_response": append})
            return normalize_detail(data, media_type, tid, image_size=self.image_size)
        # 未指定类型：先 movie，再 tv
        last_error: Optional[Exception] = None
        for mt in ("movie", "tv"):
            try:
                data = self._get_json("/%s/%s" % (mt, tid), {"append_to_response": append})
            except NotFoundError as exc:
                last_error = exc
                continue
            return normalize_detail(data, mt, tid, image_size=self.image_size)
        raise last_error or NotFoundError("TMDB 条目不存在：%s" % tid)

    def get_images(self, subject_id: str, meta: Optional[Metadata] = None) -> Dict[str, List[Dict[str, Any]]]:
        if meta is None:
            meta = self.get_detail(subject_id)
        return {
            "poster": [{"url": u, "role": "poster"} for u in (meta.poster_urls or []) if u],
            "fanart": [
                {"url": c.url, "role": "fanart", "width": c.width, "height": c.height,
                 "description": c.description, "provider": PROVIDER_KEY}
                for c in (meta.fanart_candidates or [])
                if isinstance(c, ImageCandidate) and c.url
            ],
        }

    def download_image_info(self, url: str) -> ImageDownload:
        text = safe_url(url)
        client = self._http()
        try:
            if hasattr(client, "request"):
                status, headers, body, final_url = client.request(
                    "GET", text, headers={"Accept": "image/*"}, max_bytes=MAX_IMAGE_BYTES,
                )
                return ImageDownload(status=int(status), content_type=str(
                    headers.get("Content-Type") or headers.get("content-type") or ""),
                    data=bytes(body or b""), url=text, final_url=str(final_url or text))
            data = client.get_bytes(text, max_bytes=MAX_IMAGE_BYTES) if hasattr(client, "get_bytes") else b""
            return ImageDownload(status=200, content_type="", data=bytes(data or b""),
                                 url=text, final_url=text)
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NetworkError("图片下载失败：%s" % self._redact(str(exc))) from exc

    def download_image(self, url: str) -> bytes:
        return self.download_image_info(url).data

    def parse_url(self, url: str) -> Optional[str]:
        return parse_subject_url(url)

    def test_connection(self, timeout: float = 8.0) -> Dict[str, Any]:
        """连接测试（GUI/CLI 手动触发；不抛异常，返回状态字典，不含任何密钥）。"""
        if not self.is_configured():
            return {"ok": False, "status": "missing_api_key", "provider": PROVIDER_KEY,
                    "detail": "未配置 TMDB API Key"}
        try:
            data = self._get_json("/configuration", timeout=timeout)
        except ProviderAuthError:
            return {"ok": False, "status": "auth_failed", "provider": PROVIDER_KEY,
                    "detail": "API Key 无效或已失效（HTTP 401）"}
        except Exception as exc:  # noqa: BLE001
            detail = self._redact(str(exc))[:300]
            return {"ok": False, "status": "error", "provider": PROVIDER_KEY, "detail": detail}
        images = (data.get("images") or {}) if isinstance(data, dict) else {}
        secure = str(images.get("secure_base_url") or "").strip()
        return {"ok": True, "status": "ok", "provider": PROVIDER_KEY,
                "detail": "TMDB 连接正常（image_base=%s）" % (self._redact(secure) or "-")}

    def health_check(self) -> Dict[str, Any]:
        return self.test_connection(timeout=min(8.0, float(self.network.timeout or 8.0)))

    def get_capabilities(self) -> Dict[str, Any]:
        return {
            "key": PROVIDER_KEY,
            "direct_url": True,
            "returns": ["search", "metadata", "images"],
            "internal_retries": True,
            "image_roles": ["poster", "fanart"],
            "auth_required": True,
            "configured": self.is_configured(),
            "url_hint": "https://www.themoviedb.org/movie/<id> 或 /tv/<id>",
        }

    def close(self) -> None:
        client = self._http_client
        if client is not None:
            close = getattr(client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # noqa: BLE001
                    pass
        self._http_client = None
