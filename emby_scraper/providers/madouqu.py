# -*- coding: utf-8 -*-
"""
MadouQu Provider（内置数据源）
MadouEmbyScraper v1.0.0+

功能：
- 搜索作品
- 获取作品详情
- 获取演员、片商、系列等信息
- 下载封面及背景图
- 支持详情页 URL 解析

注意：
- 站点经 Cloudflare 分发，请求需携带浏览器常规 Accept / Accept-Language 请求头；
- 麻豆趣站点接口可能变化，实际可用性取决于站点响应。
"""

from __future__ import annotations

import json
import re
import threading
from typing import Any, Dict, List, Optional
from urllib.parse import (
    parse_qs,
    quote,
    unquote,
    urlencode,
    urljoin,
    urlparse,
    urlsplit,
)

from ..errors import ParseError, ProviderError
from ..http_client import HttpClient
from ..models import (
    ImageDownload,
    Metadata,
    SearchResult,
)
from .base import BaseProvider
from .registry import register_provider


_HTML_ENTITY_MAP = {
    "amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'", "nbsp": " ",
    "ndash": "–", "mdash": "—", "hellip": "…", "ldquo": "“", "rdquo": "”",
    "lsquo": "‘", "rsquo": "’", "laquo": "«", "raquo": "»", "middot": "·",
    "bull": "•", "copy": "©", "reg": "®", "trade": "™", "times": "×",
    "divide": "÷", "deg": "°", "plusmn": "±", "yen": "¥", "euro": "€",
    "pound": "£", "cent": "¢", "sect": "§", "para": "¶", "ensp": " ",
    "emsp": " ", "thinsp": " ",
}
_HTML_ENTITY_RE = re.compile(
    r"&(?:#(\d+)|#[xX]([0-9a-fA-F]+)|([a-zA-Z][a-zA-Z0-9]+));"
)
_HTML_TAG_RE = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9:-]*)([^>]*)>", re.S)
_HTML_ATTR_RE = re.compile(
    r"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""",
    re.S,
)
_HTML_SKIP_RE = re.compile(r"(?is)<(script|style)\b[^>]*>.*?</\1\s*>")
_HTML_COMMENT_RE = re.compile(r"(?s)<!--.*?-->")
_CARD_RE = re.compile(r"<article\b([^>]*)>(.*?)</article>", re.I | re.S)
_CARD_POST_ID_RE = re.compile(r"\bpost-(\d+)\b", re.I)
_ANCHOR_RE = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.I | re.S)
_IMG_RE = re.compile(r"<img\b([^>]*)>", re.I)
_HEADING_RE = re.compile(r"<h[1-3]\b[^>]*>(.*?)</h[1-3]>", re.I | re.S)
_GENERIC_LINK_TITLES = {"新标签页打开", "打开", "查看", "详情", "立即播放"}
_SITE_SUFFIX_RE = re.compile(r"\s*[–—-]\s*麻豆区\s*$")
_IMAGE_CLASS_BLOCK_RE = re.compile(
    r"(?:^|\s)(?:mdqn-cover|logo|avatar|advert|ad-|ads?\b|banner|icon)(?:\s|$)", re.I
)


def _best_srcset_url(srcset):
    """从 srcset 中选择宽度/像素密度最大的候选 URL；无法识别描述时取首个。"""
    best_url = ""
    best_weight = -1.0
    for part in str(srcset or "").split(","):
        part = part.strip()
        if not part:
            continue
        tokens = part.split()
        url = tokens[0].strip()
        weight = 0.0
        if len(tokens) > 1:
            desc = tokens[1].strip().lower()
            try:
                if desc.endswith("w"):
                    weight = float(desc[:-1])
                elif desc.endswith("x"):
                    weight = float(desc[:-1]) * 100.0
            except ValueError:
                weight = 0.0
        if url and weight > best_weight:
            best_url = url
            best_weight = weight
    return best_url


def _looks_like_image_bytes(data):
    """按文件魔数判断常见图片格式，拒绝把 HTML/JSON 错误页当图片保存。"""
    if not data or not isinstance(data, (bytes, bytearray)):
        return False
    head = bytes(data[:32])
    if head.startswith(b"\xff\xd8\xff"):
        return True
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return True
    if head.startswith((b"GIF87a", b"GIF89a")):
        return True
    if head.startswith(b"BM"):
        return True
    if len(head) >= 12 and head[4:8] == b"ftyp" and head[8:12] in (
        b"avif", b"avis", b"heic", b"heix", b"mif1", b"msf1",
    ):
        return True
    return False


def _parse_attr_dict(attr_text):
    """把标签属性文本解析为小写属性名字典（反转义 HTML 实体）。"""
    attrs = {}
    for match in _HTML_ATTR_RE.finditer(attr_text or ""):
        name = match.group(1).lower()
        raw = match.group(2)
        if raw is None:
            raw = match.group(3)
        if raw is None:
            raw = match.group(4) or ""
        attrs[name] = _unescape_html(raw)
    return attrs


def _unescape_html(value):
    """反转义常见 HTML 字符实体（纯标准库实现，不依赖 html.parser）。"""

    def repl(match):
        dec, hexv, name = match.groups()
        if dec is not None:
            try:
                code = int(dec)
            except ValueError:
                return match.group(0)
            return chr(code) if 0 < code <= 0x10FFFF else match.group(0)
        if hexv is not None:
            try:
                code = int(hexv, 16)
            except ValueError:
                return match.group(0)
            return chr(code) if 0 < code <= 0x10FFFF else match.group(0)
        return _HTML_ENTITY_MAP.get(name.lower(), match.group(0))

    return _HTML_ENTITY_RE.sub(repl, str(value or ""))


class _HTMLTextParser:
    """提取网页文本及链接（纯正则扫描，不依赖 html.parser，兼容单文件 EXE）。"""

    def __init__(self):
        self.texts = []
        self.links = []

    def feed(self, html):
        text = str(html or "")
        text = _HTML_SKIP_RE.sub(" ", text)
        text = _HTML_COMMENT_RE.sub(" ", text)

        pos = 0
        for match in _HTML_TAG_RE.finditer(text):
            self._append_text(text[pos:match.start()])
            pos = match.end()

            closing = match.group(1) == "/"
            tag = match.group(2).lower()
            if closing or tag not in ("a", "img"):
                continue

            attrs = {}
            for attr in _HTML_ATTR_RE.finditer(match.group(3) or ""):
                name = attr.group(1).lower()
                raw = attr.group(2)
                if raw is None:
                    raw = attr.group(3)
                if raw is None:
                    raw = attr.group(4) or ""
                attrs[name] = _unescape_html(raw)

            url = attrs.get("href") or attrs.get("data-src") or attrs.get("src")
            if url:
                self.links.append({
                    "tag": tag,
                    "url": url,
                    "title": attrs.get("title", ""),
                    "alt": attrs.get("alt", ""),
                })

        self._append_text(text[pos:])

    def _append_text(self, chunk):
        value = _unescape_html(chunk).strip()
        if value:
            self.texts.append(value)


@register_provider
class MadouQuProvider(BaseProvider):

    key = "madouqu"
    name = "麻豆趣"
    display_name = "麻豆趣"
    provider_display = "麻豆趣"
    description = "麻豆趣（madouqu.com）公开搜索与详情（WordPress REST + 搜索页回退；封面/背景图）。"

    supports_direct_url = True
    internal_retries = True
    image_roles = ("poster", "fanart")
    image_hosts = ("madouqu.com",)
    # 本站详情页仅提供 16:9 横版主图：仅对麻豆趣自身放宽 poster 宽高比（兼容竖版/横版），
    # 不修改 images._ROLE_RULES 的全局默认，其他数据源仍要求 poster 宽高比 0.4–1.0。
    image_role_rules = {"poster": (0.4, 4.0, False)}
    # 按用户要求：fanart 与 thumb 直接复用 poster 的已保存文件，不缩放、不重新编码/不压缩像素。
    image_role_aliases = {"fanart": "poster", "thumb": "poster"}

    BASE_URL = "https://madouqu.com"

    # 站点经 Cloudflare 分发：缺少浏览器常规 Accept/Accept-Language 时，
    # 即使 URL 正确也会返回 HTTP 520 错误页（实测），因此按普通浏览器请求头发送。
    USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )
    REQUEST_HEADERS = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }

    options_schema = []

    def __init__(self, network=None, options=None):
        super().__init__(network=network, options=options)
        # 按图片 URL 关联各自详情页 Referer，避免并发刮削时依赖“最近一次详情页”导致串用。
        self._referer_lock = threading.Lock()
        self._image_referers = {}

        self.http = HttpClient(
            network=network,
            timeout=20,
            retries=2,
            max_bytes=30 * 1024 * 1024,
            user_agent=self.USER_AGENT,
        )

    # ---------------------------------------------------------
    # 基础工具
    # ---------------------------------------------------------

    @staticmethod
    def _first(data, *keys, default=None):
        if not isinstance(data, dict):
            return default

        for key in keys:
            value = data.get(key)
            if value not in (None, "", [], {}):
                return value

        return default

    @staticmethod
    def _clean(value):
        if value is None:
            return ""

        if isinstance(value, (int, float)):
            return str(value)

        return re.sub(r"\s+", " ", str(value)).strip()

    @staticmethod
    def _list(value):
        if value is None:
            return []

        if isinstance(value, list):
            return value

        if isinstance(value, str):
            return [
                x.strip()
                for x in re.split(r"[,，、|/]", value)
                if x.strip()
            ]

        return [value]

    def _get_json(self, url, params=None):
        status, headers, body, final_url = self.http.request(
            "GET",
            url,
            params=params,
            headers=dict(self.REQUEST_HEADERS),
        )

        if status < 200 or status >= 300:
            raise RuntimeError(
                "麻豆趣请求失败：HTTP {}".format(status)
            )

        try:
            return json.loads(body.decode("utf-8-sig"))
        except Exception as exc:
            raise RuntimeError(
                "麻豆趣返回内容不是有效 JSON：{}".format(exc)
            )

    def _get_html(self, url):
        status, headers, body, final_url = self.http.request(
            "GET",
            url,
            headers=dict(self.REQUEST_HEADERS),
        )

        if status < 200 or status >= 300:
            raise RuntimeError(
                "麻豆趣网页请求失败：HTTP {}".format(status)
            )

        return body.decode("utf-8", errors="replace"), final_url

    def build_search_url(self, keyword):
        """构造公开搜索页 URL：用 urlencode 对关键词做一次 UTF-8 编码，避免手动拼接/重复编码。"""
        return self.BASE_URL + "/?" + urlencode({"s": str(keyword)})

    @staticmethod
    def _http_status(exc):
        """从 HttpClient 异常文本中提取 HTTP 状态码（如 '服务端返回异常（HTTP 520）'）。"""
        match = re.search(r"HTTP\s*(\d{3})", str(exc or ""))
        return int(match.group(1)) if match else None

    def _absolute(self, url):
        if not url:
            return ""

        url = str(url).strip()

        if url.startswith("//"):
            return "https:" + url

        return urljoin(self.BASE_URL, url)

    # ---------------------------------------------------------
    # URL 识别
    # ---------------------------------------------------------

    def parse_url(self, url):
        try:
            parsed = urlparse(str(url or "").strip())

            if parsed.hostname not in (
                "madouqu.com",
                "www.madouqu.com",
            ):
                return None

            # WordPress 短链接：https://madouqu.com/?p=100608 -> 数字 post ID
            query = parse_qs(parsed.query or "")
            p_values = query.get("p") or []
            if p_values and re.fullmatch(r"\d+", str(p_values[0] or "")):
                return str(p_values[0])

            path = unquote(parsed.path).strip("/")
            parts = [part for part in path.split("/") if part]

            # 真实详情页：/video/<slug>/（排除 /video/tag/<slug>/ 标签页）
            if (
                len(parts) == 2
                and parts[0].lower() == "video"
                and parts[1].lower() != "tag"
            ):
                return parts[1]

            # 兼容旧路径：/movie/<id>、/movies/<id>、/post/<id>、/archives/<id>、/<id>.html
            patterns = [
                r"(?:movie|movies|post)/(\d+)",
                r"archives/(\d+)",
                r"(\d+)\.html?$",
            ]

            for pattern in patterns:
                match = re.search(pattern, path, re.I)
                if match:
                    return match.group(1)

            return None

        except Exception:
            return None

    # ---------------------------------------------------------
    # 搜索
    # ---------------------------------------------------------

    def search(self, keyword, limit=20):
        keyword = self._clean(keyword)

        if not keyword:
            return []

        results = []

        # 优先尝试 WordPress REST API（search 参数原样交给 HttpClient/requests 编码一次）。
        rest_error = None
        try:
            data = self._get_json(
                self.BASE_URL + "/wp-json/wp/v2/posts",
                params={
                    "search": keyword,
                    "per_page": min(max(int(limit), 1), 100),
                    "_embed": "1",
                },
            )

            if isinstance(data, list):
                results = self._parse_wp_search(data)

        except Exception as exc:
            rest_error = exc
            results = []

        if results:
            return results[:limit]

        # REST 返回 5xx（如 Cloudflare/源站 520）或 429 时不再请求搜索页，
        # 避免连续请求加重服务端压力；明确报错，绝不当成“搜索无结果”。
        if rest_error is not None:
            status = self._http_status(rest_error)
            if status == 429 or (status is not None and status >= 500):
                if status == 520:
                    reason = "站点返回 HTTP 520（Cloudflare/源站异常，并非搜索无结果）"
                else:
                    reason = "服务端异常（HTTP %d，并非搜索无结果）" % status
                raise RuntimeError(
                    "麻豆趣搜索失败：%s；已停止后续请求以避免加重服务端压力：%s"
                    % (reason, rest_error)
                ) from rest_error

        # REST API 无结果时回退公开搜索页面（URL 只编码一次）。
        if not results:
            try:
                url = self.build_search_url(keyword)
                html, final_url = self._get_html(url)
                results = self._parse_search_html(
                    html,
                    final_url,
                    limit,
                )
            except Exception as exc:
                raise RuntimeError(
                    "麻豆趣搜索失败：{}".format(exc)
                )

        return results[:limit]

    def _parse_wp_search(self, items):
        results = []

        for item in items:
            if not isinstance(item, dict):
                continue

            item_id = self._first(item, "id")
            title_obj = self._first(item, "title", default={})

            if isinstance(title_obj, dict):
                title = self._first(title_obj, "rendered", default="")
            else:
                title = title_obj

            link = self._first(item, "link", default="")

            embedded = item.get("_embedded", {})
            image = ""

            try:
                media = embedded.get("wp:featuredmedia", [])
                if media:
                    image = self._first(
                        media[0],
                        "source_url",
                        default="",
                    )
            except Exception:
                pass

            if not item_id or not title:
                continue

            results.append(
                SearchResult(
                    provider=self.key,
                    id=str(item_id),
                    title=self._clean(title),
                    image=self._absolute(image),
                    url=self._absolute(link),
                    provider_display=self.provider_display,
                    extra={
                        "source": "wordpress",
                    },
                )
            )

        return results

    def _is_video_detail_url(self, url):
        """判断是否为作品详情页链接（/video/<slug>/，排除 /video/tag/... 等标签页）。"""
        if not url:
            return False
        try:
            path = urlparse(self._absolute(url)).path.strip("/")
        except Exception:  # noqa: BLE001
            return False
        if not path.lower().startswith("video/"):
            return False
        parts = [p for p in path.split("/") if p]
        return len(parts) == 2 and parts[0].lower() == "video"

    @staticmethod
    def _strip_tags_text(html):
        value = re.sub(r"(?is)<(script|style)\b[^>]*>.*?</\1\s*>", " ", html or "")
        value = re.sub(r"(?s)<[^>]+>", " ", value)
        return re.sub(r"\s+", " ", _unescape_html(value)).strip()

    def _parse_search_html(self, html, base_url, limit):
        results = []
        seen = set()

        # 1) 新版主题（mdq-native）：<article class="resource-card post-<ID>"> + /video/<slug>/ 链接。
        for card in _CARD_RE.finditer(html or ""):
            card_attrs, body = card.group(1), card.group(2)
            id_match = _CARD_POST_ID_RE.search(card_attrs)
            subject_id = id_match.group(1) if id_match else ""
            href = ""
            title = ""
            image = ""

            # 标题优先取 h2/h3 内详情链接的文本（真实页面结构）
            for heading in _HEADING_RE.finditer(body):
                heading_html = heading.group(1)
                anchor = _ANCHOR_RE.search(heading_html)
                if not anchor:
                    continue
                a_attrs = _parse_attr_dict(anchor.group(1))
                cand_href = a_attrs.get("href", "")
                if self._is_video_detail_url(cand_href):
                    href = self._absolute(cand_href)
                    title = self._strip_tags_text(heading_html)
                    break

            for anchor in _ANCHOR_RE.finditer(body):
                a_attrs = _parse_attr_dict(anchor.group(1))
                cand_href = a_attrs.get("href", "")
                if not href and self._is_video_detail_url(cand_href):
                    href = self._absolute(cand_href)
                if not title:
                    a_text = self._strip_tags_text(anchor.group(2))
                    if a_text and a_text not in _GENERIC_LINK_TITLES:
                        title = a_text
                if not title:
                    a_title = self._clean(a_attrs.get("title", ""))
                    if a_title and a_title not in _GENERIC_LINK_TITLES:
                        title = a_title

            for img in _IMG_RE.finditer(body):
                img_attrs = _parse_attr_dict(img.group(1))
                src = img_attrs.get("data-src") or img_attrs.get("src") or ""
                if src and not image:
                    image = self._absolute(src)
                alt = self._clean(img_attrs.get("alt", ""))
                if not title and alt:
                    title = alt

            if not subject_id and href:
                subject_id = self.parse_url(href) or ""
            title = self._clean(title)
            if not subject_id or not title or not href or subject_id in seen:
                continue
            seen.add(subject_id)
            results.append(
                SearchResult(
                    provider=self.key,
                    id=str(subject_id),
                    title=title,
                    image=image,
                    url=href,
                    provider_display=self.provider_display,
                )
            )
            if len(results) >= limit:
                return results

        if results:
            return results

        # 2) 旧版/简单页面回退：常见 <a href=... title=...> 链接。
        parser = _HTMLTextParser()
        parser.feed(html or "")

        for link in parser.links:
            url = self._absolute(link["url"])

            if not url:
                continue

            subject_id = self.parse_url(url)

            if not subject_id or subject_id in seen:
                continue

            title = (
                link.get("title")
                or link.get("alt")
                or ""
            )

            if not title:
                continue

            seen.add(subject_id)

            results.append(
                SearchResult(
                    provider=self.key,
                    id=subject_id,
                    title=self._clean(title),
                    image="",
                    url=url,
                    provider_display=self.provider_display,
                )
            )

            if len(results) >= limit:
                break

        return results

    # ---------------------------------------------------------
    # 详情
    # ---------------------------------------------------------

    def _meta_content(self, html, key):
        """读取 head 中指定 name/property 的 meta content。"""
        source = str(html or "")
        lower = source.lower()
        head_end = lower.find("</head>")
        scope = source[:head_end] if head_end >= 0 else source
        target = str(key or "").lower()
        for match in re.finditer(r"<meta\b([^>]*)>", scope, re.I | re.S):
            attrs = _parse_attr_dict(match.group(1))
            names = {
                (attrs.get("property") or "").lower(),
                (attrs.get("name") or "").lower(),
            }
            if target in names:
                return self._clean(attrs.get("content", ""))
        return ""

    def _link_href(self, html, rel_token):
        """按 rel 查找 <link href>（如 canonical / shortlink）。"""
        target = str(rel_token or "").lower()
        for match in re.finditer(r"<link\b([^>]*)>", str(html or ""), re.I | re.S):
            attrs = _parse_attr_dict(match.group(1))
            rels = set((attrs.get("rel") or "").lower().split())
            href = self._clean(attrs.get("href", ""))
            if target in rels and href:
                return href
        return ""

    def _clean_title(self, value):
        """清理标题标签并去掉站点后缀“– 麻豆区”。"""
        text = self._strip_tags_text(value)
        text = _SITE_SUFFIX_RE.sub("", text).strip()
        return self._clean(text)

    def _find_main_article(self, html):
        """定位主文章 <article class="entry post-...">，排除相关资源卡片。"""
        fallback = ("", {}, "")
        for match in _CARD_RE.finditer(str(html or "")):
            attrs = _parse_attr_dict(match.group(1))
            classes = set((attrs.get("class") or "").lower().split())
            body = match.group(2)
            if "resource-card" in classes:
                continue
            if "entry" in classes or re.search(r"<h1\b", body, re.I):
                return match.group(0), attrs, body
            if not fallback[0] and "entry-content" in body.lower():
                fallback = (match.group(0), attrs, body)
        return fallback

    def _extract_wp_id(self, html, main_attrs=None):
        """从 shortlink / REST alternate / 主文章 article class 提取 WordPress post ID。"""
        for match in re.finditer(r"<link\b([^>]*)>", str(html or ""), re.I | re.S):
            attrs = _parse_attr_dict(match.group(1))
            rels = set((attrs.get("rel") or "").lower().split())
            href = attrs.get("href") or ""
            if "shortlink" in rels:
                found = re.search(r"[?&]p=(\d+)", href)
                if found:
                    return found.group(1)
            if "alternate" in rels and (attrs.get("type") or "").lower() == "application/json":
                found = re.search(r"/wp-json/wp/v2/posts/(\d+)", href)
                if found:
                    return found.group(1)
        if main_attrs:
            found = re.search(r"\bpost-(\d+)\b", main_attrs.get("class") or "")
            if found:
                return found.group(1)
        return ""

    def _extract_slug(self, html, detail_url=""):
        """从 canonical / og:url / 给定 URL 提取 /video/<slug>/ 中的作品编号。"""
        candidates = []
        for value in (
            self._link_href(html, "canonical"),
            self._meta_content(html, "og:url"),
            detail_url,
        ):
            if value:
                candidates.append(value)
        for candidate in candidates:
            try:
                path = unquote(urlparse(self._absolute(candidate)).path).strip("/")
            except Exception:  # noqa: BLE001
                continue
            parts = [part for part in path.split("/") if part]
            if len(parts) == 2 and parts[0].lower() == "video" and parts[1].lower() != "tag":
                return parts[1]
        found = re.search(r"/video/([^/?#]+)/?", str(html or ""), re.I)
        if found and found.group(1).lower() != "tag":
            return unquote(found.group(1))
        return ""

    def _page_detail_url(self, html, fallback=""):
        for value in (
            self._link_href(html, "canonical"),
            self._meta_content(html, "og:url"),
            fallback,
        ):
            if not value:
                continue
            abs_url = self._absolute(value)
            if re.match(r"^https?://", abs_url, re.I):
                return abs_url
        return self._absolute(fallback or "")

    def _extract_actors(self, main_body):
        """从主文章 entry-header 的 post-tag-label 或正文“麻豆女郎”段落提取演员。"""
        if not main_body:
            return []
        names = []

        def add(raw):
            name = self._clean(self._strip_tags_text(raw))
            if name and name != "麻豆女郎" and name not in names:
                names.append(name)

        header = re.search(
            r"<header\b[^>]*class=[\"'][^\"']*entry-header[^\"']*[\"'][^>]*>(.*?)</header>",
            main_body,
            re.I | re.S,
        )
        if header:
            for anchor in _ANCHOR_RE.finditer(header.group(1)):
                attrs = _parse_attr_dict(anchor.group(1))
                classes = (attrs.get("class") or "").lower().split()
                href = (attrs.get("href") or "").lower()
                if "post-tag-label" in classes or "/video/tag/" in href:
                    add(anchor.group(2))

        for para in re.finditer(r"<p\b[^>]*>(.*?)</p>", main_body, re.I | re.S):
            if "麻豆女郎" not in self._strip_tags_text(para.group(1)):
                continue
            for anchor in _ANCHOR_RE.finditer(para.group(1)):
                attrs = _parse_attr_dict(anchor.group(1))
                if "/video/tag/" in (attrs.get("href") or "").lower():
                    add(anchor.group(2))
        return names

    def _json_ld_objects(self, html):
        objects = []

        def walk(node):
            if isinstance(node, dict):
                if "@type" in node:
                    objects.append(node)
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        for match in re.finditer(
            r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
            str(html or ""),
            re.I | re.S,
        ):
            try:
                walk(json.loads(match.group(1).strip()))
            except Exception:  # noqa: BLE001
                continue
        return objects

    def _extract_premiered(self, html, main_body):
        for match in re.finditer(r"<time\b([^>]*)>(.*?)</time>", main_body or "", re.I | re.S):
            attrs = _parse_attr_dict(match.group(1))
            for value in (attrs.get("datetime", ""), self._strip_tags_text(match.group(2))):
                found = re.search(r"(\d{4}-\d{2}-\d{2})", value)
                if found:
                    return found.group(1)
        # 备用：JSON-LD WebPage / Article 等对象中的 datePublished。
        for obj in self._json_ld_objects(html):
            for key in ("datePublished", "dateModified"):
                value = obj.get(key)
                if isinstance(value, str):
                    found = re.search(r"(\d{4}-\d{2}-\d{2})", value)
                    if found:
                        return found.group(1)
        return ""

    def _image_url_from_img_attrs(self, attrs):
        """从图片标签属性提取 URL，兼容 src/data-src/data-original/data-lazy-src/srcset。"""
        for key in ("data-original", "data-lazy-src", "data-src"):
            value = self._clean(attrs.get(key, ""))
            if value and not value.startswith("data:"):
                return self._absolute(value)
        for key in ("srcset", "data-srcset"):
            best = _best_srcset_url(attrs.get(key, ""))
            if best and not best.startswith("data:"):
                return self._absolute(best)
        value = self._clean(attrs.get("src", ""))
        if value and not value.startswith("data:"):
            return self._absolute(value)
        return ""

    def _collect_posters(self, html, main_body):
        """封面候选：og:image -> twitter:image -> 主文章 lead 图 -> 主文章其他内容图。"""
        posters = []

        def add(url):
            value = self._clean(url)
            if not value or value.startswith("data:"):
                return
            abs_url = self._absolute(value)
            if re.match(r"^https?://", abs_url, re.I) and abs_url not in posters:
                posters.append(abs_url)

        add(self._meta_content(html, "og:image"))
        add(self._meta_content(html, "twitter:image"))

        if main_body:
            lead_urls = []
            other_urls = []
            for match in _IMG_RE.finditer(main_body):
                attrs = _parse_attr_dict(match.group(1))
                classes = attrs.get("class", "") or ""
                lower_classes = classes.lower()
                if "mdqn-cover" in lower_classes or _IMAGE_CLASS_BLOCK_RE.search(lower_classes):
                    continue
                url = self._image_url_from_img_attrs(attrs)
                if not url:
                    continue
                if "mdqn-article-lead" in lower_classes:
                    lead_urls.append(url)
                else:
                    other_urls.append(url)
            for url in lead_urls + other_urls:
                add(url)
        return posters[:5]

    # ---------------------------------------------------------
    # 详情
    # ---------------------------------------------------------

    def fetch_metadata(self, subject_id):
        """支持作品编号 slug、详情页 URL 或 WordPress 数字 post ID。

        - 字符串包含 http(s)：先经 parse_url() 识别为 slug 或数字 WP ID；
        - 纯数字：视为 WordPress post ID，优先 REST 查询再由 link 抓真实详情页；
        - 其他字符串（如 tx6085）：视为作品编号，请求真实详情页 /video/<slug>/。
        """
        raw = self._clean(subject_id)
        if not raw:
            raise ValueError("作品 ID 不能为空")

        source_url = raw if raw.startswith(("http://", "https://")) else ""
        target = self.parse_url(raw) if source_url else raw
        if not target:
            raise ValueError("无法识别麻豆趣作品 ID")

        # 1) WordPress 数字 post ID
        if str(target).isdigit():
            wp_id = str(target)
            data = None
            try:
                data = self._get_json(
                    self.BASE_URL + "/wp-json/wp/v2/posts/" + quote(wp_id),
                    params={"_embed": "1"},
                )
            except Exception:  # noqa: BLE001
                data = None

            if isinstance(data, dict):
                link = self._absolute(self._clean(data.get("link") or ""))
                if link and self.parse_url(link):
                    try:
                        html_text, final_url = self._get_html(link)
                        meta = self._metadata_from_html(
                            html_text,
                            final_url or link,
                            wp_id_hint=wp_id,
                        )
                        if not meta.detail_url:
                            meta.detail_url = link
                        return meta
                    except Exception:  # noqa: BLE001
                        pass
                meta = self._metadata_from_wp(data)
                return meta

            # REST 不可用时，用数字 post ID 的短链接回退（最终仍会跳到真实详情页）
            fallback_url = self.BASE_URL + "/?p=" + quote(wp_id)
            html_text, final_url = self._get_html(fallback_url)
            return self._metadata_from_html(
                html_text,
                final_url or source_url or fallback_url,
                wp_id_hint=wp_id,
            )

        # 2) 作品编号 slug / 真实详情页 URL：直接请求真实详情页，不使用 /?p=<slug>
        slug = str(target)
        detail_url = source_url or (
            self.BASE_URL + "/video/" + quote(slug) + "/"
        )
        html_text, final_url = self._get_html(detail_url)
        return self._metadata_from_html(
            html_text,
            final_url or detail_url,
            slug_hint=slug,
        )

    def _metadata_from_wp(self, item):
        """REST 单条文章兜底解析（不把正文明细/宣传摘要与磁力链接写入 plot）。"""
        title_obj = item.get("title", {})
        title = self._clean_title(
            title_obj.get("rendered", "") if isinstance(title_obj, dict) else title_obj
        )

        link = self._absolute(self._clean(item.get("link") or ""))
        wp_id = str(item.get("id") or "")
        slug = self._extract_slug("", link)

        date_text = self._clean(item.get("date") or item.get("date_gmt") or "")
        found = re.search(r"(\d{4}-\d{2}-\d{2})", date_text)
        premiered = found.group(1) if found else ""

        image = ""
        embedded = item.get("_embedded", {}) or {}
        try:
            media = embedded.get("wp:featuredmedia", [])
            if media:
                image = self._first(media[0], "source_url", default="")
        except Exception:  # noqa: BLE001
            image = ""
        if not image:
            try:
                yoast = item.get("yoast_head_json") or {}
                image = (yoast.get("og_image") or [{}])[0].get("url", "")
            except Exception:  # noqa: BLE001
                image = ""

        poster_urls = []
        if image:
            poster_urls.append(self._absolute(image))
        detail_link = link or (self.BASE_URL + "/")
        self._remember_image_referers(poster_urls, detail_link)

        return Metadata(
            provider=self.key,
            id=wp_id,
            title=title,
            original_title=title,
            kind="movie",
            year=premiered[:4] if re.match(r"^\d{4}-\d{2}-\d{2}$", premiered) else "",
            premiered=premiered,
            plot="",
            runtime=0,
            poster_urls=poster_urls,
            fanart_candidates=[],
            detail_url=detail_link,
            number=slug,
            studio="",
            series="",
            extra={
                "source": "wordpress",
                "wordpress_id": wp_id,
                "slug": slug,
            },
        )

    def _metadata_from_html(self, html, detail_url="", subject_id="",
                            wp_id_hint="", slug_hint=""):
        """从真实详情页 HTML 解析元数据（只读取主文章区域，避免相关资源污染）。"""
        html_text = str(html or "")
        _, main_attrs, main_body = self._find_main_article(html_text)
        subject = self._clean(subject_id)
        hint_id = self._clean(wp_id_hint)
        if not hint_id and subject.isdigit():
            hint_id = subject
        hint_slug = self._clean(slug_hint)
        if not hint_slug and subject and not subject.isdigit():
            hint_slug = subject

        # 标题：主文章 h1 -> og:title -> <title>
        title = ""
        h1_match = re.search(r"<h1\b[^>]*>(.*?)</h1>", main_body or "", re.I | re.S)
        if h1_match:
            title = self._clean_title(h1_match.group(1))
        if not title:
            title = self._clean_title(self._meta_content(html_text, "og:title"))
        if not title:
            title_match = re.search(r"<title\b[^>]*>(.*?)</title>", html_text, re.I | re.S)
            if title_match:
                title = self._clean_title(title_match.group(1))

        wp_id = hint_id or self._extract_wp_id(html_text, main_attrs)
        slug = hint_slug or self._extract_slug(html_text, detail_url)
        final_detail = self._page_detail_url(html_text, detail_url)
        premiered = self._extract_premiered(html_text, main_body)
        year = premiered[:4] if re.match(r"^\d{4}-\d{2}-\d{2}$", premiered) else ""
        actors = self._extract_actors(main_body)
        posters = self._collect_posters(html_text, main_body)
        self._remember_image_referers(posters, final_detail)

        return Metadata(
            provider=self.key,
            id=str(wp_id or ""),
            title=title,
            original_title=title,
            kind="movie",
            year=year,
            premiered=premiered,
            plot="",
            runtime=0,
            actors=actors,
            poster_urls=posters,
            fanart_candidates=[],
            detail_url=final_detail,
            number=slug or "",
            studio="",
            series="",
            extra={
                "source": "html",
                "wordpress_id": str(wp_id or ""),
                "slug": slug or "",
            },
        )

    # ---------------------------------------------------------
    # 图片
    # ---------------------------------------------------------

    def get_images(self, subject_id, meta=None):
        """返回 {'poster': [...], 'fanart': [...]}（与 BaseProvider 接口约定一致）。"""
        return super().get_images(subject_id, meta=meta)

    def _remember_image_referers(self, image_urls, detail_url):
        """记录“图片 URL -> 详情页 URL”的对应关系（线程安全，仅用于缺省 Referer）。"""
        detail = str(detail_url or "").strip()
        if not detail or not re.match(r"^https?://", detail, re.I):
            return
        urls = [str(u or "").strip() for u in (image_urls or []) if str(u or "").strip()]
        if not urls:
            return
        with self._referer_lock:
            for url in urls:
                self._image_referers[url] = detail
            if len(self._image_referers) > 512:
                for old in list(self._image_referers.keys())[:-256]:
                    self._image_referers.pop(old, None)

    def _resolve_image_referer(self, image_url, referer=None):
        """确定图片 Referer：显式任务级 referer > 图片 URL 关联的详情页 > 站点根地址。"""
        explicit = str(referer or "").strip()
        if explicit and re.match(r"^https?://", explicit, re.I):
            return explicit
        with self._referer_lock:
            mapped = self._image_referers.get(str(image_url or "").strip(), "")
        if mapped:
            return mapped
        return self.BASE_URL + "/"

    def download_image_info(self, url, referer=None):
        """下载图片并校验响应，返回真实 HTTP 状态与 Content-Type。

        使用现有 HttpClient（保留 SSRF 校验），请求带 User-Agent / Accept /
        Referer。Referer 优先使用调用方传入的任务级详情页 URL（referer），
        其次使用与当前图片 URL 关联的详情页 URL，最后回退站点根地址；不依赖
        共享 Provider 实例“最近一次详情页”，避免并发刮削时串用 Referer。
        拒绝非 2xx、非 image/* Content-Type 以及内容非有效图片的响应（如 HTML 错误页）。
        """
        target = self._absolute(str(url or "").strip())
        if not target:
            raise ParseError("图片下载失败：图片 URL 为空")
        headers = {
            "User-Agent": self.USER_AGENT,
            "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
            "Referer": self._resolve_image_referer(target, referer),
        }
        status, headers, body, final_url = self.http.request(
            "GET",
            target,
            headers=headers,
            max_bytes=30 * 1024 * 1024,
        )
        if status < 200 or status >= 300:
            raise ProviderError("图片下载失败：HTTP %s" % status)
        content_type = str(
            headers.get("Content-Type") or headers.get("content-type") or ""
        ).strip()
        lower_type = content_type.lower()
        if lower_type and (
            not lower_type.startswith("image/")
            or "html" in lower_type
            or "json" in lower_type
            or "xml" in lower_type
        ):
            raise ParseError("图片下载失败：响应不是图片（Content-Type=%s）" % content_type)
        if not _looks_like_image_bytes(body):
            raise ParseError("图片下载失败：响应内容不是有效图片")
        return ImageDownload(
            status=status,
            content_type=content_type,
            data=bytes(body),
            url=target,
            final_url=final_url,
        )

    def download_image(self, url, referer=None):
        return self.download_image_info(url, referer=referer).data

    def close(self):
        self.http.close()