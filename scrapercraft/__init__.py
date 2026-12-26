# -*- coding: utf-8 -*-
"""ScraperCraft（刮削工坊）核心包（v1.1.0）。"""

from .config import APP_DISPLAY_NAME, APP_NAME, APP_VERSION
from ._compat import install_legacy_alias

# 兼容旧包名 emby_scraper：让既有外置插件/脚本导入同一模块对象与注册表
install_legacy_alias(__name__)

__all__ = ["APP_NAME", "APP_DISPLAY_NAME", "APP_VERSION"]
