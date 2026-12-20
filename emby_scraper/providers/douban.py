# -*- coding: utf-8 -*-
"""豆瓣电影数据源 Provider。

仅使用无需登录的公开 JSON 接口：
- 搜索: https://movie.douban.com/j/subject_suggest?q=关键词
- 详情: https://m.douban.com/rexxar/api/v2/{movie|tv}/{id}
- 剧照: https://m.douban.com/rexxar/api/v2/{movie|tv}/{id}/photos?type=S

本模块把豆瓣返回的数据规范化为 models.SearchResult / models.Metadata，
其它模块不直接依赖豆瓣的字段结构。
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any, Dict, List, Optional

import requests

from ..config import DEFAULT_INTERVAL, DEFAULT_TIMEOUT, NetworkSettings
from ..errors import (
    AccessDeniedError,
    NetworkError,
    NotFoundError,
    ParseError,
    ProviderError,
    UnsafeUrlError,
)
from ..http_client import safe_url
from ..models import ImageCandidate, Metadata, SearchResult
from .base import BaseProvider
from .registry import register_provider

# ------------------------------------------------------------------ 接口常量
PROVIDER_KEY = "douban"
SEARCH_ENDPOINT = "https://movie.douban.com/j/subject_suggest"
SEARCH_FALLBACK_ENDPOINT = "https://m.douban.com/rexxar/api/v2/search/subjects"
API_BASE = "https://m.douban.com/rexxar/api/v2"
SUBJECT_PAGE = "https://movie.douban.com/subject/"
IMAGE_REFERER = "https://movie.douban.com/"

DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)

_BLOCK_STATUS = {403, 418, 429}


# ------------------------------------------------------------------ 工具函数
def _https(url: Any) -> str:
    u = str(url or "").strip()
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("http://"):
        return "https://" + u[len("http://"):]
    return u


def _text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value if value is not None else "")).strip()


def _str_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    out: List[str] = []
    for item in value:
        s = _text(item)
        if s and s not in out:
            out.append(s)
    return out


def _names(value: Any) -> List[str]:
    if not isinstance(value, (list, tuple)):
        return []
    out: List[str] = []
    for item in value:
        if isinstance(item, dict):
            s = _text(item.get("name"))
        else:
            s = _text(item)
        if s and s not in out:
            out.append(s)
    return out


def normalize_detail(raw: Dict[str, Any], kind: str, subject_id: str) -> Metadata:
    """把 rexxar 接口返回的原始 JSON 规范化为统一的 Metadata。"""
    title = _text(raw.get("title"))
    original_title = _text(raw.get("original_title"))
    year = _text(raw.get("year"))

    premiered = ""
    for p in _str_list(raw.get("pubdate")):
        m = re.search(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", p)
        if m:
            premiered = "%s-%02d-%02d" % (m.group(1), int(m.group(2)), int(m.group(3)))
            break

    durations = _str_list(raw.get("durations"))
    runtime = 0
    for d in durations:
        mh = re.search(r"(\d+)\s*小时", d)
        mm = re.search(r"(\d+)\s*分钟", d)
        if mh or mm:
            runtime = (int(mh.group(1)) if mh else 0) * 60 + (int(mm.group(1)) if mm else 0)
            break

    rating: Optional[float] = None
    rating_obj = raw.get("rating")
    if isinstance(rating_obj, dict):
        try:
            rating = float(rating_obj.get("value"))
        except (TypeError, ValueError):
            rating = None

    # 海报地址：优先尝试 l_ratio_poster 大图，再退回 m/s 尺寸
    pic = raw.get("pic") if isinstance(raw.get("pic"), dict) else {}
    raw_urls: List[str] = []
    for cand in (pic.get("large"), pic.get("normal"), raw.get("cover_url")):
        if isinstance(cand, str) and cand.strip():
            u = _https(cand.strip())
            if u and u not in raw_urls:
                raw_urls.append(u)
    poster_urls: List[str] = []
    for u in raw_urls:
        hi = u.replace("/m_ratio_poster/", "/l_ratio_poster/").replace(
            "/s_ratio_poster/", "/l_ratio_poster/"
        )
        for v in (hi, u):
            if v and v not in poster_urls:
                poster_urls.append(v)

    is_tv = bool(raw.get("is_tv")) or kind == "tv"
    try:
        episodes_count = int(raw.get("episodes_count") or 0)
    except (TypeError, ValueError):
        episodes_count = 0

    return Metadata(
        provider=PROVIDER_KEY,
        id=str(subject_id),
        title=title,
        original_title=original_title,
        kind="tv" if is_tv else "movie",
        is_tv=is_tv,
        year=year,
        premiered=premiered,
        plot=_text(raw.get("intro")),
        genres=_str_list(raw.get("genres")),
        countries=_str_list(raw.get("countries")),
        languages=_str_list(raw.get("languages")),
        runtime=runtime,
        rating=rating,
        directors=_names(raw.get("directors")),
        actors=_names(raw.get("actors")),
        aka=_str_list(raw.get("aka")),
        tags=_str_list(raw.get("tags")),
        poster_urls=poster_urls,
        fanart_candidates=[],
        detail_url=SUBJECT_PAGE + str(subject_id) + "/",
        episodes_count=episodes_count,
        extra={"durations": durations, "raw_kind": kind},
    )


# ------------------------------------------------------------------ HTTP 客户端
class DoubanClient:
    """带限速、超时、重试与访问受限提示的豆瓣客户端。"""

    def __init__(
        self,
        proxy: str = "",
        interval: float = DEFAULT_INTERVAL,
        timeout: float = DEFAULT_TIMEOUT,
        cookie: str = "",
        max_retries: int = 3,
        session: Optional[requests.Session] = None,
    ) -> None:
        self.interval = max(0.3, float(interval or 0.3))
        self.timeout = float(timeout or DEFAULT_TIMEOUT)
        self.cookie = (cookie or "").strip()
        self.max_retries = max(1, int(max_retries))
        self._lock = threading.Lock()
        self._last_request = 0.0

        if session is not None:
            self.session = session
        else:
            self.session = requests.Session()
            if proxy:
                self.session.proxies.update({"http": proxy, "https": proxy})

    # ------------------------------------------------------------------ 网络
    def _throttle(self) -> None:
        with self._lock:
            now = time.monotonic()
            wait = self.interval - (now - self._last_request)
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.monotonic()

    def _request(self, url: str, headers: Optional[Dict[str, str]] = None,
                 params: Optional[Dict[str, Any]] = None,
                 stream: bool = False) -> requests.Response:
        hdrs = dict(headers or {})
        if self.cookie:
            hdrs.setdefault("Cookie", self.cookie)
        try:
            url = safe_url(url)
        except UnsafeUrlError as exc:
            raise ProviderError("豆瓣请求地址不安全：%s" % exc) from exc

        attempt = 0
        while True:
            attempt += 1
            self._throttle()
            try:
                resp = self.session.get(
                    url, headers=hdrs, params=params, timeout=self.timeout,
                    stream=stream, allow_redirects=True,
                )
            except requests.RequestException as exc:
                if attempt < self.max_retries:
                    time.sleep(1.2 * attempt)
                    continue
                raise NetworkError("网络请求失败：%s" % exc) from exc

            final_url = resp.url or ""
            location = resp.headers.get("Location", "") or ""
            if "sec.douban.com" in final_url or "sec.douban.com" in location:
                resp.close()
                raise AccessDeniedError(
                    "豆瓣要求安全验证（被重定向到 sec.douban.com）。"
                    "请稍后再试、降低请求频率，或配置代理/Cookie 后重试"
                )
            # 重定向最终地址与 Location 也必须通过 SSRF 校验（不信任远端跳转）
            for redirect_url in (final_url, location):
                if redirect_url:
                    try:
                        safe_url(redirect_url)
                    except UnsafeUrlError as exc:
                        resp.close()
                        raise AccessDeniedError("豆瓣跳转到不安全地址，已拒绝：%s" % exc) from exc

            if resp.status_code in _BLOCK_STATUS:
                code = resp.status_code
                resp.close()
                raise AccessDeniedError(
                    "豆瓣访问受限（HTTP %s），可能触发了反爬或验证码。"
                    "请降低请求间隔、稍后再试，或配置代理/Cookie" % code
                )
            if resp.status_code == 404:
                resp.close()
                raise NotFoundError("豆瓣条目不存在（HTTP 404）")
            if resp.status_code >= 500:
                if attempt < self.max_retries:
                    resp.close()
                    time.sleep(1.5 * attempt)
                    continue
                code = resp.status_code
                resp.close()
                raise NetworkError("豆瓣服务器错误（HTTP %s），请稍后重试" % code)
            if resp.status_code >= 400:
                code = resp.status_code
                resp.close()
                raise ProviderError("豆瓣请求失败（HTTP %s）" % code)
            return resp

    # ------------------------------------------------------------------ 搜索
    def search(self, keyword: str, limit: int = 20) -> List[Dict[str, Any]]:
        kw = (keyword or "").strip()
        if not kw:
            return []
        resp = self._request(
            SEARCH_ENDPOINT,
            headers={
                "User-Agent": DESKTOP_UA,
                "Accept": "application/json, text/plain, */*",
                "Referer": "https://movie.douban.com/",
            },
            params={"q": kw},
        )
        try:
            data = resp.json()
        except ValueError as exc:
            raise ParseError("搜索接口返回的不是 JSON（可能被反爬拦截）") from exc
        if not isinstance(data, list):
            return []

        out: List[Dict[str, Any]] = []
        seen = set()
        for row in data:
            if not isinstance(row, dict):
                continue
            sid = str(row.get("id") or "").strip()
            title = _text(row.get("title"))
            if not sid or not title or sid in seen:
                continue
            seen.add(sid)
            out.append({
                "id": sid,
                "title": title,
                "year": _text(row.get("year")),
                "sub_title": _text(row.get("sub_title")),
                "episode": _text(row.get("episode")),
                "img": _https(row.get("img")),
                "url": SUBJECT_PAGE + sid + "/",
                "type": row.get("type") or "",
            })
            if len(out) >= limit:
                break
        if not out and kw:
            # 搜索建议接口在短时高频后可能返回空数组（限流表现），回退到移动端搜索接口
            out = self._search_fallback(kw, limit)
        return out

    def _search_fallback(self, kw: str, limit: int = 20) -> List[Dict[str, Any]]:
        """移动端 rexxar 搜索回退（仅当 subject_suggest 返回空时使用）。

        HTTP 403/418/429/5xx（含 520）与网络错误由 ``_request`` 抛出并向上传播，
        不得伪装成“搜索无结果”；仅当接口正常返回且确实没有条目时才返回空列表。
        """
        resp = self._request(
            SEARCH_FALLBACK_ENDPOINT,
            headers={
                "User-Agent": MOBILE_UA,
                "Accept": "application/json, text/plain, */*",
                "Referer": "https://m.douban.com/",
            },
            params={"q": kw},
        )
        try:
            data = resp.json()
        except ValueError as exc:
            raise ParseError("搜索回退接口返回的不是 JSON（可能被反爬拦截）") from exc
        if not isinstance(data, dict):
            return []
        raw_items = (data.get("subjects") or {}).get("items") if isinstance(data.get("subjects"), dict) else []
        out: List[Dict[str, Any]] = []
        seen = set()
        for row in list(raw_items or []):
            if not isinstance(row, dict):
                continue
            target = row.get("target") if isinstance(row.get("target"), dict) else {}
            sid = str(target.get("id") or row.get("target_id") or "").strip()
            title = _text(target.get("title"))
            if not sid or not title or sid in seen:
                continue
            seen.add(sid)
            uri = str(target.get("uri") or "")
            kind = "tv" if "/tv/" in uri else "movie"
            out.append({
                "id": sid,
                "title": title,
                "year": _text(target.get("year")),
                "sub_title": "",
                "episode": "",
                "img": _https(target.get("cover_url") or ""),
                "url": SUBJECT_PAGE + sid + "/",
                "type": kind,
            })
            if len(out) >= max(1, int(limit or 20)):
                break
        return out

    # ------------------------------------------------------------------ 详情
    def _api_get(self, kind: str, subject_id: str, suffix: str = "",
                 params: Optional[Dict[str, Any]] = None,
                 require_title: bool = True) -> Dict[str, Any]:
        url = "%s/%s/%s%s" % (API_BASE, kind, subject_id, suffix)
        resp = self._request(
            url,
            headers={
                "User-Agent": MOBILE_UA,
                "Referer": "https://m.douban.com/",
                "Accept": "application/json, text/plain, */*",
            },
            params=params,
        )
        try:
            data = resp.json()
        except ValueError as exc:
            raise ParseError("详情接口返回的不是 JSON（可能被反爬拦截）") from exc
        if not isinstance(data, dict) or (require_title and not data.get("title")):
            raise ParseError("详情接口返回内容异常")
        return data

    def get_detail(self, subject_id: str) -> Metadata:
        sid = str(subject_id).strip()
        if not sid:
            raise NotFoundError("缺少条目 ID")
        raw: Optional[Dict[str, Any]] = None
        kind = "movie"
        last_err: Optional[Exception] = None
        for candidate in ("movie", "tv"):
            try:
                data = self._api_get(candidate, sid)
                raw, kind = data, candidate
                break
            except (NotFoundError, ParseError) as exc:
                last_err = exc
                continue
        if raw is None:
            if isinstance(last_err, ProviderError):
                raise last_err
            raise NotFoundError("未找到该条目")
        return normalize_detail(raw, kind, sid)

    # ------------------------------------------------------------------ 剧照
    def get_stills(self, subject_id: str, kind: str = "movie",
                   count: int = 50) -> List[ImageCandidate]:
        """获取横版剧照候选（用于 fanart），按“接近 16:9 且分辨率高”排序。"""
        sid = str(subject_id).strip()
        kind = "tv" if kind == "tv" else "movie"
        try:
            data = self._api_get(
                kind, sid, "/photos", params={"type": "S", "count": count, "start": 0},
                require_title=False,
            )
        except ProviderError:
            return []

        candidates: List[ImageCandidate] = []
        for photo in data.get("photos") or []:
            if not isinstance(photo, dict):
                continue
            image = photo.get("image") or {}
            for size in ("large", "normal"):
                info = image.get(size) or {}
                url = _https(info.get("url"))
                try:
                    w = int(info.get("width") or 0)
                    h = int(info.get("height") or 0)
                except (TypeError, ValueError):
                    w, h = 0, 0
                if url and h > 0 and w >= 640 and w >= h * 1.25:
                    candidates.append(ImageCandidate(url=url, width=w, height=h,
                                                     description=_text(photo.get("description"))))
                    break

        unique: Dict[str, ImageCandidate] = {}
        for c in candidates:
            unique.setdefault(c.url, c)
        result = list(unique.values())
        result.sort(key=lambda c: (abs(c.width / float(c.height) - 16.0 / 9.0),
                                   -c.width * c.height))
        return result

    # ------------------------------------------------------------------ 图片
    _IMAGE_MIRROR_HOSTS = ("img1.doubanio.com", "img2.doubanio.com", "img3.doubanio.com")

    def _alternate_image_urls(self, url: str) -> List[str]:
        """同一张图片在豆瓣各镜像域名上的地址。

        某些镜像节点会对非浏览器请求返回安全验证页；这里只是换用同服务的
        其它镜像域名重试，不解析挑战脚本，也不伪造 Cookie。
        """
        from urllib.parse import urlsplit, urlunsplit

        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        if not host.endswith(".doubanio.com"):
            return []
        alternates: List[str] = []
        for mirror in self._IMAGE_MIRROR_HOSTS:
            if mirror == host:
                continue
            alternates.append(urlunsplit((parsed.scheme or "https", mirror, parsed.path, parsed.query, "")))
        return alternates

    def download_image(self, url: str, referer: str = IMAGE_REFERER) -> bytes:
        if not url:
            raise ProviderError("图片地址为空")
        last_error: Optional[Exception] = None
        for candidate in [url] + self._alternate_image_urls(url):
            try:
                resp = self._request(
                    candidate,
                    headers={
                        "User-Agent": MOBILE_UA,
                        "Referer": referer,
                        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
                    },
                    stream=True,
                )
            except ProviderError as exc:
                last_error = exc
                continue
            try:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                raw = resp.content
            finally:
                resp.close()
            if ctype.startswith("text/") or ctype.startswith("application/json"):
                last_error = ProviderError("图片地址返回了非图片内容（可能触发了 CDN 安全验证）")
                continue
            if not raw or len(raw) < 1024:
                last_error = ProviderError("图片内容过小，可能无效")
                continue
            if len(raw) > 30 * 1024 * 1024:
                raise ProviderError("图片文件过大（超过 30MB）")
            return raw
        if isinstance(last_error, ProviderError):
            raise last_error
        raise ProviderError("图片下载失败")


# ------------------------------------------------------------------ 详情页 URL
# 本数据源支持的详情页形式（仅豆瓣电影条目页）：
#   https://movie.douban.com/subject/35267208/
#   https://m.douban.com/movie/subject/35267208/
# 其它豆瓣域名（读书/音乐等）与第三方网址一律不支持，返回 None。
_SUBJECT_URL_RE = re.compile(
    r"^https?://(?:movie|m)\.douban\.com/(?:movie/)?subject/(\d+)/?(?:[?#].*)?$",
    re.I,
)


def parse_subject_url(url: str) -> Optional[str]:
    """解析豆瓣电影详情页 URL，成功返回条目 ID，不支持返回 None。"""
    text = (url or "").strip()
    if not text:
        return None
    m = _SUBJECT_URL_RE.match(text)
    return m.group(1) if m else None


# ------------------------------------------------------------------ Provider
@register_provider
class DoubanProvider(BaseProvider):
    key = PROVIDER_KEY
    display_name = "豆瓣电影"
    description = "豆瓣公开搜索/详情接口：支持片名、导演、演员关键词，适合中文影视元数据。"
    supports_direct_url = True
    image_hosts = ("doubanio.com",)

    def __init__(self, network: Optional[NetworkSettings] = None,
                 options: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(network=network, options=options)
        opts = self.options
        try:
            interval = float(opts.get("interval") or self.network.interval)
        except (TypeError, ValueError):
            interval = DEFAULT_INTERVAL
        try:
            timeout = float(opts.get("timeout") or self.network.timeout)
        except (TypeError, ValueError):
            timeout = DEFAULT_TIMEOUT
        proxy = str(opts.get("proxy") if opts.get("proxy") is not None else self.network.proxy)
        cookie = str(opts.get("cookie") if opts.get("cookie") is not None else self.network.cookie)
        self.client = DoubanClient(
            proxy=proxy,
            interval=interval,
            timeout=timeout,
            cookie=cookie,
        )

    def search(self, keyword: str, limit: int = 20) -> List[SearchResult]:
        rows = self.client.search(keyword, limit=limit)
        results: List[SearchResult] = []
        for row in rows:
            results.append(SearchResult(
                provider=self.key,
                id=row["id"],
                title=row["title"],
                year=row.get("year", ""),
                sub_title=row.get("sub_title", ""),
                kind_hint="tv" if row.get("episode") else "movie",
                episode=row.get("episode", ""),
                image=row.get("img", ""),
                url=row.get("url", ""),
            ))
        return results

    def fetch_metadata(self, subject_id: str) -> Metadata:
        meta = self.client.get_detail(str(subject_id))
        stills = self.client.get_stills(str(subject_id), meta.kind)
        meta.fanart_candidates = list(stills)
        return meta

    def download_image(self, url: str) -> bytes:
        return self.client.download_image(url)

    def parse_url(self, url: str) -> Optional[str]:
        """仅支持豆瓣电影条目详情页；其它网址返回 None（由上层明确提示不支持）。"""
        return parse_subject_url(url)
