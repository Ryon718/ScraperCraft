# -*- coding: utf-8 -*-
"""可选外部集成（v0.9.5）：Emby 仅通过 HTTP API 刷新通知，绝不访问 Emby 数据库。"""

from .emby import EmbyClient, refresh_after_success  # noqa: F401
