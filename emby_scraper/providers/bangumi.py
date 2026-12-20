# -*- coding: utf-8 -*-
"""Bangumi（番组计划）数据源 Provider（免 Key 公开 API，v0.8.0 可选第二真实源）。

- 公开接口：POST /v0/search/subjects 搜索、GET /v0/subjects/{id} 详情、lain.bgm.tv 封面；
- 以动画/日剧/剧场版为主，只有竖版封面，**没有横版 fanart**（不伪造，缺失由引擎记录）；
- 网络请求统一走 HttpClient（超时/重试/大小限制/SSRF 防护）；
- 已知限制：元数据字段（导演/主演/片长/片商）来自 infobox，可能缺失；仅海报，无背景图。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from ..config import NetworkSettings
from ..errors import NetworkError, NotFoundError, ParseError, ProviderError
from ..http_client import HttpClient, MAX_IMAGE_BYTES, redact_secrets, safe_url
from ..models import ImageDownload, Metadata, SearchResult
from .base import BaseProvider
from .registry import register_provider

PROVIDER_KEY = "bangumi"
API_BASE = "https://api.bgm.tv"
WEB_BASE = "https://bgm.tv"
_SEARCH_TYPES = [2, 6]  # 2=动画, 6=三次元（真人影视）


def parse_subject_url(url: str) -> Optional[str]:
    text = str(url or "").strip()
    if not text:
        return None
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if host not in ("bgm.tv", "www.bgm.tv", "bangumi.tv", "www.bangumi.tv", "m.bgm.tv"):
        return None
    segs = [s for s in parts.path.split("/") if s]
    if len(segs) >= 2 and segs[0].lower() == "subject" and segs[1].isdigit():
        return segs[1]
    return None


def _year_of(date_text: Any) -> str:
    text = str(date_text or "").strip()
    return text[:4] if len(text) >= 4 and text[:4].isdigit() else ""


def _infobox_map(raw: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for item in list(raw or []):
        if isinstance(item, dict) and item.get("key"):
            out[str(item["key"]).strip()] = item.get("value")
    return out


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts: List[str] = []
        for item in value:
            if isinstance(item, dict):
                text = str(item.get("v") or item.get("value") or "").strip()
            else:
                text = str(item or "").strip()
            if text:
                parts.append(text)
        return " / ".join(parts)
    if isinstance(value, dict):
        return str(value.get("v") or value.get("value") or "").strip()
    return str(value or "").strip()


def _split_names(text: str) -> List[str]:
    out: List[str] = []
    for chunk in re.split(r"[、,，/;；|]+", str(text or "")):
        name = chunk.strip()
        if name and name not in out:
            out.append(name)
    return out


def normalize_search_item(raw: Dict[str, Any]) -> Optional[SearchResult]:
    if not isinstance(raw, dict):
        return None
    sid = raw.get("id")
    if sid is None:
        return None
    name = str(raw.get("name") or "").strip()
    name_cn = str(raw.get("name_cn") or "").strip()
    title = name_cn or name
    if not title:
        return None
    images = raw.get("images") if isinstance(raw.get("images"), dict) else {}
    image = str(images.get("large") or images.get("common") or raw.get("image") or "").strip()
    try:
        score = float((raw.get("rating") or {}).get("score") or 0.0) if isinstance(raw.get("rating"), dict) else 0.0
    except (TypeError, ValueError):
        score = 0.0
    return SearchResult(
        provider=PROVIDER_KEY,
        id=str(sid),
        title=title,
        year=_year_of(raw.get("date")),
        sub_title=name if name_cn and name and name != name_cn else "",
        kind_hint="tv",
        image=image,
        url="%s/subject/%s" % (WEB_BASE, sid),
        score=score,
        provider_display="Bangumi",
        extra={"subject_type": raw.get("type") or "", "name": name},
    )


def normalize_detail(raw: Dict[str, Any], subject_id: str) -> Metadata:
    if not isinstance(raw, dict) or not (raw.get("name") or raw.get("name_cn")):
        raise ParseError("Bangumi 详情返回内容异常（缺少标题）")
    sid = str(raw.get("id") or subject_id)
    name = str(raw.get("name") or "").strip()
    name_cn = str(raw.get("name_cn") or "").strip()
    title = name_cn or name
    info = _infobox_map(raw.get("infobox"))
    platform = str(raw.get("platform") or _as_text(info.get("平台")) or "").strip()
    is_movie = any(k in platform for k in ("剧场版", "电影")) or (
        str(raw.get("eps") or "") == "1" and "电视" not in platform and not platform
    )
    kind = "movie" if is_movie else "tv"
    date_text = str(raw.get("date") or _as_text(info.get("上映年度")) or "").strip()
    m_date = re.search(r"(\d{4})[-年/.](\d{1,2})[-月/.](\d{1,2})", date_text)
    premiered = ""
    if m_date:
        premiered = "%04d-%02d-%02d" % (int(m_date.group(1)), int(m_date.group(2)), int(m_date.group(3)))
    elif _year_of(date_text):
        premiered = _year_of(date_text)
    rating: Optional[float] = None
    if isinstance(raw.get("rating"), dict):
        try:
            val = float(raw["rating"].get("score") or 0.0)
            if val > 0:
                rating = round(val, 1)
        except (TypeError, ValueError):
            rating = None
    genres: List[str] = []
    for tag in list(raw.get("tags") or [])[:12]:
        if isinstance(tag, dict):
            tname = str(tag.get("name") or "").strip()
            if tname and tname not in genres and len(tname) <= 12 and not tname.isdigit():
                genres.append(tname)
        if len(genres) >= 8:
            break
    actors: List[str] = []
    for key in ("主演", "声优", "配音", "CAST"):
        if info.get(key):
            actors.extend(_split_names(_as_text(info.get(key))))
    directors: List[str] = []
    for key in ("导演", "監督", "监督", "总导演"):
        if info.get(key) and not directors:
            directors.extend(_split_names(_as_text(info.get(key))))
    studio = ""
    for key in ("动画制作", "制作", "製作", "出品公司", "制作公司", "制片"):
        if info.get(key):
            studio = _as_text(info.get(key))
            if studio:
                break
    countries: List[str] = []
    for key in ("国家/地区", "制片国家/地区", "地区"):
        if info.get(key):
            countries = _split_names(_as_text(info.get(key)))
            if countries:
                break
    languages: List[str] = []
    for key in ("语言", "对白语言"):
        if info.get(key):
            languages = _split_names(_as_text(info.get(key)))
            if languages:
                break
    runtime = 0
    runtime_text = _as_text(info.get("片长") or info.get("时长"))
    if runtime_text:
        m_run = re.search(r"(\d{1,4})\s*分", runtime_text)
        if m_run:
            runtime = int(m_run.group(1))
    aka: List[str] = []
    if name and name != title:
        aka.append(name)
    alias_val = info.get("别名")
    if alias_val:
        for alias in _split_names(_as_text(alias_val)):
            if alias not in aka:
                aka.append(alias)
    images = raw.get("images") if isinstance(raw.get("images"), dict) else {}
    poster = str(images.get("large") or images.get("common") or raw.get("image") or "").strip()
    poster_urls = [poster] if poster else []
    external_ids = [{"provider": PROVIDER_KEY, "id": sid, "url": "%s/subject/%s" % (WEB_BASE, sid)}]
    try:
        eps = int(raw.get("total_episodes") or raw.get("eps") or 0)
    except (TypeError, ValueError):
        eps = 0
    extra: Dict[str, Any] = {}
    if platform:
        extra["platform"] = platform
    return Metadata(
        provider=PROVIDER_KEY,
        id=sid,
        title=title,
        original_title=name if name and name != title else "",
        kind=kind,
        is_tv=(kind == "tv"),
        year=_year_of(premiered or date_text),
        premiered=premiered,
        plot=str(raw.get("summary") or "").strip(),
        genres=genres,
        countries=countries,
        languages=languages,
        runtime=runtime,
        rating=rating,
        directors=directors,
        actors=actors,
        aka=aka,
        tags=[],
        poster_urls=poster_urls,
        fanart_candidates=[],  # Bangumi 不提供横版背景图（不伪造）
        detail_url="%s/subject/%s" % (WEB_BASE, sid),
        episodes_count=eps if kind == "tv" else 0,
        extra=extra,
        number="",
        studio=studio,
        publisher="",
        series="",
        external_ids=external_ids,
        image_meta={"image_size": "large", "has_fanart": False},
    )


@register_provider
class BangumiProvider(BaseProvider):
    key = PROVIDER_KEY
    display_name = "Bangumi 番组计划"
    description = "Bangumi 公开 API（免 Key）：动画/剧场版/日剧条目与封面；仅有竖版封面，无横版背景图。"
    supports_direct_url = True
    internal_retries = True
    image_roles = ("poster",)
    image_hosts = ("bgm.tv",)

    def __init__(self, network: Optional[NetworkSettings] = None,
                 options: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(network=network, options=options)
        self._http_client: Optional[HttpClient] = None

    def _http(self) -> Any:
        if self._http_client is None:
            self._http_client = HttpClient(
                self.network, timeout=self.network.timeout, retries=2,
                user_agent="MadouEmbyScraper/BangumiProvider (https://example.local)",
            )
        return self._http_client

    def _get_json(self, method: str, path: str, *, params: Any = None,
                  json_body: Any = None) -> Dict[str, Any]:
        url = API_BASE + path
        headers = {"Accept": "application/json"}
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        client = self._http()
        try:
            if hasattr(client, "request"):
                _, _, body, _ = client.request(method, url, params=params, headers=headers,
                                               json_body=json_body)
            elif hasattr(client, "get_json"):
                data = client.get_json(url)
                return data if isinstance(data, dict) else {}
            else:  # pragma: no cover
                raise ProviderError("Bangumi HTTP 客户端不可用")
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NetworkError("Bangumi 请求失败：%s" % redact_secrets(str(exc))) from exc
        try:
            import json
            data = json.loads(body.decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError, AttributeError) as exc:
            raise ParseError("Bangumi 返回的不是合法 JSON") from exc
        if not isinstance(data, dict):
            raise ParseError("Bangumi 返回格式异常")
        return data

    def search(self, keyword: str, limit: int = 20) -> List[SearchResult]:
        kw = str(keyword or "").strip()
        if not kw:
            return []
        data = self._get_json(
            "POST", "/v0/search/subjects",
            params={"limit": max(1, min(30, int(limit or 20))), "offset": 0},
            json_body={"keyword": kw, "filter": {"type": list(_SEARCH_TYPES)}},
        )
        out: List[SearchResult] = []
        seen = set()
        for raw in list(data.get("data") or []):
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
        sid = str(subject_id or "").strip()
        if not sid or not sid.isdigit():
            raise NotFoundError("无效的 Bangumi 条目 ID：%s" % subject_id)
        data = self._get_json("GET", "/v0/subjects/%s" % sid)
        return normalize_detail(data, sid)

    def download_image_info(self, url: str) -> ImageDownload:
        text = safe_url(url)
        client = self._http()
        try:
            if hasattr(client, "request"):
                status, headers, body, final_url = client.request(
                    "GET", text, headers={"Accept": "image/*", "Referer": WEB_BASE + "/"},
                    max_bytes=MAX_IMAGE_BYTES,
                )
                return ImageDownload(
                    status=int(status),
                    content_type=str(headers.get("Content-Type") or headers.get("content-type") or ""),
                    data=bytes(body or b""), url=text, final_url=str(final_url or text),
                )
            data = client.get_bytes(text, max_bytes=MAX_IMAGE_BYTES) if hasattr(client, "get_bytes") else b""
            return ImageDownload(status=200, content_type="", data=bytes(data or b""),
                                 url=text, final_url=text)
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise NetworkError("图片下载失败：%s" % redact_secrets(str(exc))) from exc

    def download_image(self, url: str) -> bytes:
        return self.download_image_info(url).data

    def parse_url(self, url: str) -> Optional[str]:
        return parse_subject_url(url)

    def test_connection(self, timeout: float = 8.0) -> Dict[str, Any]:
        try:
            self._get_json("GET", "/v0/subjects/2")
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "status": "error", "provider": PROVIDER_KEY,
                    "detail": redact_secrets(str(exc))[:300]}
        return {"ok": True, "status": "ok", "provider": PROVIDER_KEY, "detail": "Bangumi 连接正常"}

    def health_check(self) -> Dict[str, Any]:
        return self.test_connection()

    def get_capabilities(self) -> Dict[str, Any]:
        return {
            "key": PROVIDER_KEY, "direct_url": True,
            "returns": ["search", "metadata", "images"],
            "internal_retries": True, "image_roles": ["poster"],
            "auth_required": False, "configured": True,
            "note": "仅有竖版封面（无横版 fanart）；以动画/剧场版为主",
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
