# -*- coding: utf-8 -*-
"""日志轮转与全链路脱敏（v0.9.5）。

- ``setup_logging``：按大小轮转写 ``logs/scraper.log``（保留按天旧文件兼容读取）；
- ``redact`` / ``redact_provider_options``：过滤 Cookie/Authorization/api_key/token/
  access_token/password/secret 等敏感信息，供 UI 日志、CLI 与异常提示统一使用。
"""

from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, Optional

LOGGER_NAME = "madouemby"
DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_BACKUP_COUNT = 7
_SENSITIVE_KEYWORDS = ("api_key", "apikey", "access_token", "token", "password", "passwd",
                       "secret", "cookie", "authorization", "x-emby-token")

_KV_RE = re.compile(
    r"(?i)\b(api_key|apikey|access_token|token|password|passwd|secret|set-cookie|cookie|"
    r"authorization|x-emby-token)\b(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s&;,\"'}]+)")
_HEADER_RE = re.compile(r"(?i)((?:set-)?cookie\s*:\s*|authorization\s*:\s*[^\r\n]*?)([^\r\n]+)")
_JSON_RE = re.compile(
    r"(?i)(\"(?:api_key|apikey|access_token|token|password|passwd|secret|cookie|authorization)\""
    r"\s*:\s*\")([^\"]*)(\")")
_BEARER_RE = re.compile(r"(?i)\b(Bearer\s+)([A-Za-z0-9._~+/=-]{4,})")
_URL_QUERY_RE = re.compile(r"(?i)([?&](?:api_key|access_token|token|password|secret|key)=)([^&\s#]+)")


def redact(text: Any) -> str:
    """把文本中的凭据/令牌替换为 ***（保持其余内容可读）。"""
    value = "" if text is None else str(text)
    if not value:
        return value
    value = _BEARER_RE.sub(lambda m: m.group(1) + "***", value)
    value = _HEADER_RE.sub(lambda m: m.group(1).rstrip() + " ***", value)
    value = _JSON_RE.sub(lambda m: m.group(1) + "***" + m.group(3), value)
    value = _KV_RE.sub(lambda m: m.group(1) + m.group(2) + "***", value)
    value = _URL_QUERY_RE.sub(lambda m: m.group(1) + "***", value)
    return value


def is_sensitive_key(key: Any) -> bool:
    name = str(key or "").strip().lower()
    return any(word in name for word in _SENSITIVE_KEYWORDS)


def redact_provider_options(options: Any) -> Dict[str, Any]:
    """返回可安全打印的配置副本：敏感键仅显示掩码，不暴露原值。"""
    out: Dict[str, Any] = {}
    if not isinstance(options, dict):
        return out
    for key, value in options.items():
        if is_sensitive_key(key):
            out[str(key)] = "***" if str(value or "") else ""
        elif isinstance(value, dict):
            out[str(key)] = redact_provider_options(value)
        else:
            out[str(key)] = value
    return out


def setup_logging(logs_dir: Any = None, level: str = "INFO",
                  max_bytes: int = DEFAULT_MAX_BYTES,
                  backup_count: int = DEFAULT_BACKUP_COUNT) -> logging.Logger:
    """配置并返回轮转文件日志器（scraper.log）；重复调用会替换已有文件处理器。"""
    logger = logging.getLogger(LOGGER_NAME)
    try:
        logger.setLevel(getattr(logging, str(level or "INFO").upper(), logging.INFO))
    except Exception:  # noqa: BLE001
        logger.setLevel(logging.INFO)
    # 清理旧的处理器，避免重复写入/句柄泄漏
    for handler in list(logger.handlers):
        try:
            handler.close()
        except Exception:  # noqa: BLE001
            pass
        logger.removeHandler(handler)
    logger.propagate = False
    if logs_dir is None:
        return logger
    try:
        logs = Path(logs_dir)
        logs.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            str(logs / "scraper.log"), maxBytes=max(1024, int(max_bytes)),
            backupCount=max(1, int(backup_count)), encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(handler)
    except OSError:
        pass
    return logger


def log_line(level: str, message: Any, logger: Optional[logging.Logger] = None) -> str:
    """写入脱敏后的日志行并返回脱敏文本（便于同时更新 UI）。"""
    text = redact(message)
    lg = logger or logging.getLogger(LOGGER_NAME)
    lvl = str(level or "info").upper()
    try:
        if lvl == "ERROR":
            lg.error(text)
        elif lvl == "WARNING":
            lg.warning(text)
        elif lvl == "DEBUG":
            lg.debug(text)
        else:
            lg.info(text)
    except Exception:  # noqa: BLE001
        pass
    return text


def list_log_files(logs_dir: Any) -> list:
    """列出日志目录中的日志文件（兼容读取旧 scraper_YYYYMMDD.log）。"""
    logs = Path(logs_dir)
    if not logs.is_dir():
        return []
    try:
        return sorted((p for p in logs.iterdir()
                       if p.is_file() and (p.name == "scraper.log" or p.name.startswith("scraper.log.")
                                           or (p.name.startswith("scraper_") and p.suffix == ".log"))),
                      key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return []
