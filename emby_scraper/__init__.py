# -*- coding: utf-8 -*-
"""兼容旧包名 ``emby_scraper`` 的别名包（v1.0.0 起核心包为 ``scrapercraft``）。

既有外置插件与脚本中的 ``from emby_scraper.providers import BaseProvider``
等导入无需修改：导入本包会把 ``emby_scraper`` 指向 ``scrapercraft`` 同一模块对象，
并通过 ``scrapercraft._compat`` 安装子模块别名查找器。新代码请使用 ``scrapercraft``。
"""

import scrapercraft as _scrapercraft  # noqa: F401
from scrapercraft._compat import install_legacy_alias

install_legacy_alias("scrapercraft")
