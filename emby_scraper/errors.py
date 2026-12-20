# -*- coding: utf-8 -*-
"""统一的异常类型：Provider 与核心引擎通过它们交流错误，不依赖具体数据源。"""

from __future__ import annotations

from typing import Any, Optional


class ScraperError(Exception):
    """刮削器错误的基类。"""


class ProviderError(ScraperError):
    """数据源相关错误的基类。"""


class NetworkError(ProviderError):
    """网络超时、连接失败、5xx 等可重试错误。"""


class AccessDeniedError(ProviderError):
    """403/418/429、验证码、安全验证页等访问受限情况。"""


class NotFoundError(ProviderError):
    """条目不存在（404）。"""


class ParseError(ProviderError):
    """返回内容不是预期格式。"""


class UnsupportedUrlError(ProviderError):
    """当前数据源不支持直接解析该网址（不得伪造解析成功）。"""


class ProviderTimeoutError(NetworkError):
    """请求超时（连接或读取超时）。"""


class ProviderAuthError(ProviderError):
    """数据源鉴权失败（缺少密钥、401 等）。"""


class RateLimitError(ProviderError):
    """请求被限流（429）。"""


class UnsafeUrlError(ProviderError):
    """URL 未通过安全校验（非 http/https、本机/内网/保留地址等 SSRF 防护）。"""


class MigrationError(ScraperError):
    """数据库迁移 / 备份 / 恢复错误。"""

    def __init__(self, message: str, *, version: Optional[int] = None,
                 reason: str = "", backup_dir: Any = None) -> None:
        super().__init__(message)
        self.version = version
        self.reason = reason or message
        self.backup_dir = str(backup_dir) if backup_dir else ""
