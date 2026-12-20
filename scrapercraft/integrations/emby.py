# -*- coding: utf-8 -*-
"""可选 Emby 联动客户端（v0.9.5）。

- 仅使用 HTTP API：``GET {url}/System/Info`` 测试连接、``POST {url}/Library/Refresh`` 触发刷新；
- API Key 只通过 ``X-Emby-Token`` 请求头发送，不写入 URL/日志；
- 绝不访问 Emby 数据库；失败/超时仅返回结果，绝不抛异常影响独立刮削。
"""

from __future__ import annotations

import time
from typing import Any, Dict, Optional

from ..config import EmbySettings
from ..http_client import HttpClient
from ..log_utils import redact


def _elapsed_ms(start: float) -> int:
    return int(round((time.monotonic() - start) * 1000))


class EmbyClient:
    def __init__(self, settings: Optional[EmbySettings] = None, http: Any = None) -> None:
        self.settings = (settings or EmbySettings()).normalized()
        self._http = http

    def _client(self) -> Any:
        if self._http is not None:
            return self._http
        return HttpClient(timeout=self.settings.timeout, retries=0, allow_private=True,
                          secrets=[self.settings.api_key] if self.settings.api_key else None)

    def _request(self, method: str, path: str) -> Dict[str, Any]:
        started = time.monotonic()
        settings = self.settings
        if not settings.url:
            return {"ok": False, "status": 0, "detail": "未配置 Emby 地址", "elapsed_ms": 0}
        if not settings.api_key:
            return {"ok": False, "status": 0, "detail": "未配置 Emby API Key", "elapsed_ms": 0}
        url = settings.url.rstrip("/") + path
        headers = {"X-Emby-Token": settings.api_key, "Accept": "application/json"}
        try:
            result = self._client().request(
                method, url, headers=headers, timeout=settings.timeout,
                allow_private=True, max_bytes=64 * 1024,
            )
            status = int(result[0])
            ok = 200 <= status < 300
            detail = "HTTP %d" % status if not ok else "成功"
            return {"ok": ok, "status": status, "detail": detail,
                    "elapsed_ms": _elapsed_ms(started), "url": url}
        except Exception as exc:  # noqa: BLE001 - 失败隔离
            text = redact(str(exc)) or exc.__class__.__name__
            if settings.api_key:
                text = text.replace(settings.api_key, "***")
            return {"ok": False, "status": 0, "detail": text, "elapsed_ms": _elapsed_ms(started),
                    "url": url}

    def check_connection(self) -> Dict[str, Any]:
        """GET /System/Info 测试连接与鉴权（不要求 enabled 开关）。"""
        return self._request("GET", "/System/Info")

    def refresh_library(self) -> Dict[str, Any]:
        """POST /Library/Refresh 触发 Emby 扫描；未启用/未配置时安全跳过。"""
        settings = self.settings
        if not settings.enabled:
            return {"ok": False, "skipped": True, "status": 0, "detail": "Emby 联动未启用",
                    "elapsed_ms": 0}
        return self._request("POST", "/Library/Refresh")
        # （API Key 仅置于 X-Emby-Token 头，不出现在 URL）


def refresh_after_success(settings: Optional[EmbySettings] = None,
                          log: Optional[Any] = None) -> Dict[str, Any]:
    """整理成功后的可选刷新钩子：任何异常/失败都吞掉，不影响刮削结果。"""
    try:
        client = EmbyClient(settings)
        if not client.settings.enabled or not client.settings.refresh_on_success:
            return {"ok": False, "skipped": True, "detail": "Emby 联动未启用"}
        result = client.refresh_library()
        if log is not None:
            try:
                if result.get("ok"):
                    log("Emby 媒体库刷新已触发（%d ms）" % result.get("elapsed_ms", 0))
                elif not result.get("skipped"):
                    log("Emby 媒体库刷新失败（不影响刮削结果）：%s" % redact(result.get("detail", "")))
            except Exception:  # noqa: BLE001
                pass
        return result
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": 0, "detail": redact(str(exc))}
