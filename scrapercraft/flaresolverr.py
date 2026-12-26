# -*- coding: utf-8 -*-
"""FlareSolverr 本地服务客户端（用于通过 Cloudflare 托管挑战）。

FlareSolverr 是一个需单独部署的本地代理服务（默认 http://127.0.0.1:8191/v1），
内部用真实浏览器执行 Cloudflare 的 JS / Turnstile 挑战，再通过 HTTP API 返回
页面 HTML、Cookie 与浏览器 User-Agent。

正确用法是让 FlareSolverr 直接代发页面请求（request.get 返回 solution.response），
而不是只把 Cookie 拿到本地用 Python requests 重放——后者 TLS 指纹与浏览器不一致，
仍会被 Cloudflare 识别拦截。

本客户端只连接用户显式配置的本机/内网 FlareSolverr 端点，拒绝公网地址，
避免把本模块变成 SSRF 出口。
"""

from __future__ import annotations

import ipaddress
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from .http_client import HttpClient

DEFAULT_ENDPOINT = "http://127.0.0.1:8191/v1"

CHALLENGE_MARKERS = (
    "just a moment...",
    "checking your browser",
    "challenge-platform",
    "cf-chl-",
    "cf-turnstile",
    "enable javascript and cookies to continue",
)


class FlareSolverrError(RuntimeError):
    """FlareSolverr 服务不可用或未能通过 Cloudflare 挑战。"""


@dataclass
class FlareSolverrResult:
    """一次 request.get 的结果。"""

    url: str = ""
    status: int = 0
    headers: Dict[str, Any] = field(default_factory=dict)
    body: str = ""
    cookies: List[Dict[str, Any]] = field(default_factory=list)
    user_agent: str = ""
    turnstile_token: str = ""

    @property
    def cookie_header(self) -> str:
        parts = []
        for item in self.cookies:
            name = str((item or {}).get("name") or "").strip()
            value = str((item or {}).get("value") or "")
            if name:
                parts.append("%s=%s" % (name, value))
        return "; ".join(parts)

    @property
    def is_challenge(self) -> bool:
        lower = (self.body or "").lower()
        return any(marker in lower for marker in CHALLENGE_MARKERS)


def normalize_endpoint(raw: str) -> str:
    """校验并规范化 FlareSolverr 端点；只允许本机/内网 HTTP(S)。"""
    text = str(raw or "").strip()
    if not text:
        return DEFAULT_ENDPOINT
    parsed = urlsplit(text)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise FlareSolverrError("FlareSolverr 地址必须是 http:// 或 https://：%s" % text)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise FlareSolverrError("FlareSolverr 地址缺少主机名：%s" % text)
    if host == "localhost":
        host = "127.0.0.1"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError as exc:
        raise FlareSolverrError(
            "FlareSolverr 地址请使用本机/内网 IP（例如 http://127.0.0.1:8191/v1）：%s" % text
        ) from exc
    if ip.is_loopback:
        pass
    elif ip.is_private or ip.is_link_local:
        pass
    else:
        raise FlareSolverrError("出于安全考虑，FlareSolverr 地址禁止指向公网：%s" % text)
    port = parsed.port or (443 if scheme == "https" else 80)
    path = parsed.path or "/v1"
    return "%s://%s:%d%s" % (scheme, host, port, path)


class FlareSolverrClient:
    """FlareSolverr HTTP API 的最小客户端。"""

    def __init__(
        self,
        endpoint: str = DEFAULT_ENDPOINT,
        *,
        timeout: float = 90.0,
        http: Optional[HttpClient] = None,
    ) -> None:
        self.endpoint = normalize_endpoint(endpoint)
        self.timeout = float(timeout)
        self.http = http or HttpClient(
            timeout=self.timeout,
            retries=0,
            allow_private=True,
            max_bytes=32 * 1024 * 1024,
        )

    def _post(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        try:
            status, _headers, body, _final = self.http.request(
                "POST",
                self.endpoint,
                json_body=payload,
                timeout=self.timeout,
                max_bytes=32 * 1024 * 1024,
                allow_private=True,
            )
        except Exception as exc:  # noqa: BLE001
            raise FlareSolverrError(
                "无法连接 FlareSolverr 服务（%s）。请先在 127.0.0.1:8191 启动 FlareSolverr；"
                "如端口不同，请在数据源参数中填写正确的服务地址。详情：%s"
                % (self.endpoint, exc)
            ) from exc

        try:
            data = json.loads(body.decode("utf-8", errors="replace") if isinstance(body, bytes) else str(body))
        except Exception as exc:  # noqa: BLE001
            raise FlareSolverrError(
                "FlareSolverr 返回了无法解析的响应（HTTP %s）：%s" % (status, str(body)[:200])
            ) from exc
        if not isinstance(data, dict):
            raise FlareSolverrError("FlareSolverr 返回格式异常。")
        if str(data.get("status") or "").lower() != "ok":
            raise FlareSolverrError(
                "FlareSolverr 请求失败：%s" % (data.get("message") or "未知错误")
            )
        return data

    def request_get(
        self,
        url: str,
        *,
        session: Optional[str] = None,
        max_timeout: int = 60000,
        return_only_cookies: bool = False,
        cookies: Optional[List[Dict[str, Any]]] = None,
    ) -> FlareSolverrResult:
        """通过 FlareSolverr 用真实浏览器打开目标 URL 并返回页面结果。"""
        payload: Dict[str, Any] = {
            "cmd": "request.get",
            "url": url,
            "maxTimeout": int(max_timeout),
        }
        if session:
            payload["session"] = session
        if return_only_cookies:
            payload["returnOnlyCookies"] = True
        if cookies:
            payload["cookies"] = cookies
        data = self._post(payload)
        solution = data.get("solution") or {}
        if not isinstance(solution, dict):
            raise FlareSolverrError("FlareSolverr 响应缺少 solution。")
        try:
            status = int(solution.get("status") or 0)
        except (TypeError, ValueError):
            status = 0
        return FlareSolverrResult(
            url=str(solution.get("url") or url),
            status=status,
            headers=solution.get("headers") or {},
            body=str(solution.get("response") or ""),
            cookies=solution.get("cookies") or [],
            user_agent=str(solution.get("userAgent") or ""),
            turnstile_token=str(solution.get("turnstile_token") or ""),
        )

    def session_create(self, session_id: str) -> None:
        self._post({"cmd": "sessions.create", "session": session_id})

    def session_destroy(self, session_id: str) -> None:
        self._post({"cmd": "sessions.destroy", "session": session_id})

    def health(self) -> bool:
        try:
            self._post({"cmd": "sessions.list"})
            return True
        except FlareSolverrError:
            return False
