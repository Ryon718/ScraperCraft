# -*- coding: utf-8 -*-
"""统一 HTTP 客户端与安全基线（v0.8.0 U2 新代码使用）。

- ``safe_url``：仅允许 http/https；拒绝 localhost / *.local / *.internal / 回环 / 私有 /
  链路本地 / 保留 / 组播地址；重定向逐跳重新校验（SSRF 防护）。
- ``redact_secrets``：把 URL 参数 / Header 中的 api_key、token、cookie、Authorization 等脱敏。
- ``HttpClient``：封装 ``requests.Session``；代理、User-Agent、超时、响应大小上限、
  指数退避重试（429/5xx/网络异常，尊重 Retry-After）、统一异常映射。

说明：旧代码（DoubanClient 等）在 v0.8 保持不变；第三方插件可自行选择使用本模块。
"""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urljoin, urlsplit

import requests

from .config import APP_NAME, APP_VERSION, NetworkSettings
from .errors import (
    AccessDeniedError,
    NetworkError,
    NotFoundError,
    ParseError,
    ProviderAuthError,
    ProviderError,
    ProviderTimeoutError,
    RateLimitError,
    UnsafeUrlError,
)

USER_AGENT = "%s/%s" % (APP_NAME, APP_VERSION)
MAX_JSON_BYTES = 5 * 1024 * 1024
MAX_IMAGE_BYTES = 30 * 1024 * 1024
MAX_REDIRECTS = 5
RETRY_STATUSES = (429, 500, 502, 503, 504)

_BLOCKED_SUFFIXES = (
    ".local", ".localhost", ".internal", ".home.arpa", ".lan", ".localdomain",
)

_BEARER_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+")
_COOKIE_RE = re.compile(r"(?i)\b(set-cookie|cookie)\s*[:=]\s*[^\r\n]+")
_AUTH_HEADER_RE = re.compile(r"(?i)\b(proxy-authorization|authorization)\s*[:=]\s*[^\r\n]+")
_QUERY_SECRET_RE = re.compile(
    r"(?i)\b([a-z0-9_\-]*(?:api[_-]?key|access[_-]?token|token|password|passwd|pwd|"
    r"secret|session|signature|sig|auth)[a-z0-9_\-]*)(\s*[=:]\s*)([^&\s;,'\"<>]+)"
)


def redact_secrets(text: Any, secrets: Optional[Iterable[Any]] = None) -> str:
    """对日志/错误文本脱敏：显式密钥值、Bearer/Basic、Cookie、Authorization、常见参数。"""
    if text is None:
        return ""
    out = str(text)
    values: List[str] = []
    if secrets:
        for item in secrets:
            value = str(item or "")
            if value:
                values.append(value)
    # 先替换显式密钥（长的优先，避免短串先替换破坏长串）
    for value in sorted(set(values), key=len, reverse=True):
        out = out.replace(value, "***")
    out = _BEARER_RE.sub(lambda m: "%s ***" % m.group(1), out)
    out = _COOKIE_RE.sub(lambda m: "%s: ***" % m.group(1), out)
    out = _AUTH_HEADER_RE.sub(lambda m: "%s: ***" % m.group(1), out)
    out = _QUERY_SECRET_RE.sub(lambda m: "%s%s***" % (m.group(1), m.group(2)), out)
    return out


def _is_blocked_ip(ip_text: str, allow_private: bool) -> bool:
    try:
        ip = ipaddress.ip_address(str(ip_text).split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    # 2001::/32（Teredo）在部分 DNS/网络环境会被返回给公网域名；它不直连内网地址，
    # 不作为内网 SSRF 拦截，避免误伤公网图片/接口域名。（回环/链路本地/ULA 仍严格拒绝）
    if isinstance(ip, ipaddress.IPv6Address) and ip in ipaddress.ip_network("2001::/32"):
        ip = None
    if ip is None:
        return False
    if allow_private:
        return bool(ip.is_unspecified or ip.is_multicast)
    return bool(
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
        or ip.is_multicast or ip.is_unspecified or not ip.is_global
    )


def safe_url(url: Any, *, allow_private: bool = False) -> str:
    """校验 URL 并返回原字符串；不安全时抛 ``UnsafeUrlError``。"""
    raw = str(url or "").strip()
    if not raw:
        raise UnsafeUrlError("URL 为空")
    if any(ord(ch) < 0x20 or ch.isspace() for ch in raw):
        raise UnsafeUrlError("URL 包含空白或控制字符")
    try:
        parsed = urlsplit(raw)
    except ValueError as exc:
        raise UnsafeUrlError("URL 无法解析：%s" % exc) from exc
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise UnsafeUrlError("仅允许 http/https 链接，已拒绝 scheme=%s" % (scheme or "空"))
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeUrlError("URL 不允许包含账号或口令")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise UnsafeUrlError("URL 缺少主机名")
    if host == "localhost" or host == "0.0.0.0" or host.endswith(_BLOCKED_SUFFIXES):
        raise UnsafeUrlError("拒绝访问本机/内网域名：%s" % host)

    literal_ip = None
    try:
        ipaddress.ip_address(host.split("%")[0])
        literal_ip = host
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        if _is_blocked_ip(literal_ip, allow_private):
            raise UnsafeUrlError("拒绝访问回环/私有/保留地址：%s" % host)
        return raw

    # 域名：尽量解析并检查全部地址；解析失败时交由连接阶段报网络错误
    if not allow_private:
        try:
            port = parsed.port or (443 if scheme == "https" else 80)
        except ValueError as exc:
            raise UnsafeUrlError("URL 端口无效：%s" % exc) from exc
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError:
            infos = []
        for info in infos:
            try:
                addr = info[4][0]
            except (IndexError, TypeError):
                continue
            if _is_blocked_ip(addr, allow_private):
                raise UnsafeUrlError("域名解析到内网/保留地址（SSRF 防护）：%s -> %s" % (host, addr))
    return raw


def _retry_after_seconds(headers: Dict[str, Any]) -> float:
    if not headers:
        return 0.0
    raw = headers.get("Retry-After") or headers.get("retry-after")
    if raw is None:
        return 0.0
    try:
        return max(0.0, min(60.0, float(str(raw).strip())))
    except (TypeError, ValueError):
        return 0.0


class HttpClient:
    """统一 HTTP 客户端（同步）。

    ``session`` 可注入测试替身；否则创建独立 ``requests.Session``（按 network 设置代理）。
    不记录请求/响应日志；错误信息中的 URL 与文本均经 ``redact_secrets`` 脱敏。
    """

    def __init__(self, network: Optional[NetworkSettings] = None, *,
                 timeout: Optional[float] = None, retries: Optional[int] = None,
                 max_bytes: Optional[int] = None, session: Any = None,
                 allow_private: bool = False, secrets: Optional[Iterable[Any]] = None,
                 sleep: Optional[Callable[[float], None]] = None,
                 backoff: float = 0.3, user_agent: Optional[str] = None) -> None:
        self.network = (network or NetworkSettings()).normalized()
        try:
            self.timeout = float(self.network.timeout if timeout is None else timeout)
        except (TypeError, ValueError):
            self.timeout = 15.0
        try:
            self.retries = max(0, min(10, int(2 if retries is None else retries)))
        except (TypeError, ValueError):
            self.retries = 2
        try:
            self.max_bytes = max(1024, int(MAX_JSON_BYTES if max_bytes is None else max_bytes))
        except (TypeError, ValueError):
            self.max_bytes = MAX_JSON_BYTES
        self.allow_private = bool(allow_private)
        self._secrets: List[str] = [str(s) for s in (secrets or ()) if str(s or "")]
        self._sleep = sleep or time.sleep
        try:
            self._backoff = max(0.0, float(backoff))
        except (TypeError, ValueError):
            self._backoff = 0.3
        self._owns_session = session is None
        if session is None:
            session = requests.Session()
            session.headers.update({"User-Agent": user_agent or USER_AGENT})
            if self.network.proxy:
                session.proxies = {"http": self.network.proxy, "https": self.network.proxy}
        elif user_agent:
            try:
                session.headers.update({"User-Agent": user_agent})
            except Exception:  # noqa: BLE001
                pass
        self.session = session

    # ------------------------------------------------------------------ 内部辅助
    def _redact(self, text: Any) -> str:
        return redact_secrets(text, self._secrets)

    def _retry_delay(self, attempt: int, headers: Dict[str, Any]) -> float:
        delay = self._backoff * (2 ** max(0, int(attempt)))
        delay = max(delay, _retry_after_seconds(headers or {}))
        return min(60.0, max(0.0, delay))

    def _read_body(self, resp: Any, limit: int) -> bytes:
        if hasattr(resp, "iter_content"):
            chunks: List[bytes] = []
            total = 0
            for chunk in resp.iter_content(chunk_size=8192):
                if not chunk:
                    continue
                if isinstance(chunk, str):
                    chunk = chunk.encode("utf-8")
                if not isinstance(chunk, (bytes, bytearray)):
                    continue
                total += len(chunk)
                if total > limit:
                    raise ProviderError("响应超过大小上限（%d 字节）" % limit)
                chunks.append(bytes(chunk))
            return b"".join(chunks)
        content = getattr(resp, "content", b"") or b""
        if isinstance(content, str):
            content = content.encode("utf-8")
        if len(content) > limit:
            raise ProviderError("响应超过大小上限（%d 字节）" % limit)
        return bytes(content)

    def _send(self, method: str, url: str, *, params: Any, headers: Optional[Dict[str, str]],
              data: Any, json_body: Any, timeout: float, max_bytes: int,
              allow_private: bool) -> Tuple[int, Dict[str, Any], bytes, str]:
        current = safe_url(url, allow_private=allow_private)
        current_method = str(method or "GET").upper()
        current_params = params
        hop = 0
        while True:
            resp = self.session.request(
                current_method, current, params=current_params, headers=headers,
                data=data, json=json_body, timeout=timeout,
                allow_redirects=False, stream=True,
            )
            try:
                status = int(getattr(resp, "status_code", 0) or 0)
                resp_headers = dict(getattr(resp, "headers", None) or {})
                location = resp_headers.get("Location") or resp_headers.get("location")
                if status in (301, 302, 303, 307, 308) and location:
                    if hop >= MAX_REDIRECTS:
                        raise NetworkError(
                            "重定向次数过多（>%d）：%s" % (MAX_REDIRECTS, self._redact(current))
                        )
                    next_url = urljoin(current, str(location))
                    current = safe_url(next_url, allow_private=allow_private)
                    if status == 303 or (status in (301, 302) and current_method == "POST"):
                        current_method = "GET"
                        data = None
                        json_body = None
                    current_params = None
                    hop += 1
                    continue
                body = self._read_body(resp, max_bytes)
                return status, resp_headers, body, current
            finally:
                close = getattr(resp, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:  # noqa: BLE001
                        pass

    # ------------------------------------------------------------------ 公共接口
    def request(self, method: str, url: str, *, params: Any = None,
                headers: Optional[Dict[str, str]] = None, data: Any = None,
                json_body: Any = None, timeout: Optional[float] = None,
                max_bytes: Optional[int] = None,
                allow_private: Optional[bool] = None) -> Tuple[int, Dict[str, Any], bytes, str]:
        """发送请求并返回 (status, headers, body, final_url)；失败抛统一异常。"""
        limit = self.max_bytes if max_bytes is None else int(max_bytes)
        wait = self.timeout if timeout is None else float(timeout)
        allow = self.allow_private if allow_private is None else bool(allow_private)
        last_error: Optional[Exception] = None
        for attempt in range(self.retries + 1):
            try:
                status, resp_headers, body, final_url = self._send(
                    method, url, params=params, headers=headers, data=data,
                    json_body=json_body, timeout=wait, max_bytes=limit, allow_private=allow,
                )
            except ProviderError:
                raise
            except (requests.Timeout, TimeoutError) as exc:
                last_error = ProviderTimeoutError(
                    "请求超时（%ss）：%s" % (wait, self._redact(url))
                )
                last_error.__cause__ = exc
                retry_headers: Dict[str, Any] = {}
            except (requests.RequestException, OSError) as exc:
                last_error = NetworkError(
                    "网络请求失败：%s" % self._redact(str(exc))
                )
                last_error.__cause__ = exc
                retry_headers = {}
            else:
                if 200 <= status < 300:
                    return status, resp_headers, body, final_url
                if status in RETRY_STATUSES:
                    if attempt < self.retries:
                        self._sleep(self._retry_delay(attempt, resp_headers))
                        continue
                    if status == 429:
                        raise RateLimitError(
                            "请求过于频繁（HTTP 429）：%s" % self._redact(url)
                        )
                    raise NetworkError(
                        "服务端错误（HTTP %d）：%s" % (status, self._redact(url))
                    )
                if status == 401:
                    raise ProviderAuthError("鉴权失败（HTTP 401）：%s" % self._redact(url))
                if status == 403:
                    raise AccessDeniedError("访问被拒绝（HTTP 403）：%s" % self._redact(url))
                if status == 404:
                    raise NotFoundError("条目不存在（HTTP 404）：%s" % self._redact(url))
                if status == 429:
                    raise RateLimitError("请求过于频繁（HTTP 429）：%s" % self._redact(url))
                if 400 <= status < 500:
                    raise ProviderError("请求错误（HTTP %d）：%s" % (status, self._redact(url)))
                raise NetworkError(
                    "服务端返回异常（HTTP %d）：%s" % (status, self._redact(url))
                )
            if attempt < self.retries:
                self._sleep(self._retry_delay(attempt, retry_headers))
                continue
            assert last_error is not None
            raise last_error
        raise last_error or NetworkError("请求失败：%s" % self._redact(url))

    def get_bytes(self, url: str, *, params: Any = None,
                  headers: Optional[Dict[str, str]] = None,
                  timeout: Optional[float] = None, max_bytes: Optional[int] = None,
                  allow_private: Optional[bool] = None) -> bytes:
        _, _, body, _ = self.request(
            "GET", url, params=params, headers=headers, timeout=timeout,
            max_bytes=max_bytes, allow_private=allow_private,
        )
        return body

    def get_text(self, url: str, *, params: Any = None,
                 headers: Optional[Dict[str, str]] = None,
                 timeout: Optional[float] = None, max_bytes: Optional[int] = None,
                 allow_private: Optional[bool] = None) -> str:
        body = self.get_bytes(
            url, params=params, headers=headers, timeout=timeout,
            max_bytes=max_bytes, allow_private=allow_private,
        )
        if body.startswith(b"\xef\xbb\xbf"):
            body = body[3:]
        try:
            return body.decode("utf-8")
        except UnicodeDecodeError:
            return body.decode("gb18030", errors="replace")

    def get_json(self, url: str, *, params: Any = None,
                 headers: Optional[Dict[str, str]] = None,
                 timeout: Optional[float] = None, max_bytes: Optional[int] = None,
                 allow_private: Optional[bool] = None) -> Any:
        hdrs: Dict[str, str] = {"Accept": "application/json"}
        if headers:
            hdrs.update(headers)
        body = self.get_bytes(
            url, params=params, headers=hdrs, timeout=timeout,
            max_bytes=max_bytes, allow_private=allow_private,
        )
        try:
            text = body.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ParseError("响应不是 UTF-8 文本：%s" % self._redact(str(exc))) from exc
        try:
            return json.loads(text)
        except ValueError as exc:
            raise ParseError("响应不是合法 JSON：%s" % self._redact(str(exc))) from exc

    def close(self) -> None:
        close = getattr(self.session, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass

    def __enter__(self) -> "HttpClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
