# -*- coding: utf-8 -*-
"""旧包名 ``emby_scraper`` 兼容层。

v1.0.0 起核心 Python 包由 ``emby_scraper`` 更名为 ``scrapercraft``。
为让既有外置插件与脚本里的 ``from emby_scraper... import ...`` 继续工作，
这里在内存中为旧包名安装一个导入别名：

- ``emby_scraper`` 与 ``scrapercraft`` 指向**同一个模块对象**；
- ``emby_scraper.providers.base`` 等子模块也映射到 ``scrapercraft`` 下已加载的
  **同一模块对象**，不会二次执行模块代码，因此 ``BaseProvider`` 类对象与
  Provider 注册表完全共享，不会出现重复注册或“两套 registry”。

兼容层只在内存中生效，不复制源码；新代码请直接使用 ``scrapercraft``。
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.util
import sys

LEGACY_PACKAGE = "emby_scraper"
CURRENT_PACKAGE = "scrapercraft"


class _AliasLoader(importlib.abc.Loader):
    """返回已存在模块对象的加载器（不重新执行模块代码）。"""

    def __init__(self, module):
        self._module = module

    def create_module(self, spec):  # noqa: D401 - importlib 接口
        return self._module

    def exec_module(self, module):  # noqa: D401 - importlib 接口
        return None


class _LegacyAliasFinder(importlib.abc.MetaPathFinder):
    """把 ``emby_scraper`` / ``emby_scraper.*`` 映射到 ``scrapercraft`` 的同一模块对象。"""

    def find_spec(self, fullname, path=None, target=None):  # noqa: D401 - importlib 接口
        if fullname == LEGACY_PACKAGE:
            real_name = CURRENT_PACKAGE
        elif fullname.startswith(LEGACY_PACKAGE + "."):
            real_name = CURRENT_PACKAGE + fullname[len(LEGACY_PACKAGE):]
        else:
            return None
        try:
            module = importlib.import_module(real_name)
        except ImportError:
            return None
        spec = importlib.util.spec_from_loader(
            fullname,
            _AliasLoader(module),
            origin=getattr(module, "__file__", None),
        )
        if spec is not None and hasattr(module, "__path__"):
            # 标记为包，使 ``import emby_scraper.providers.base`` 的子模块查找成立
            spec.submodule_search_locations = list(module.__path__)
        return spec


def install_legacy_alias(current_name: str = CURRENT_PACKAGE) -> None:
    """安装 ``emby_scraper`` → ``scrapercraft`` 别名（幂等）。

    由 ``scrapercraft/__init__.py`` 与 ``emby_scraper/__init__.py`` 共同调用：
    无论先导入新包名还是旧包名，最终 ``sys.modules['emby_scraper']`` 都指向
    同一个 ``scrapercraft`` 模块对象，且后续子模块导入通过 meta path finder 解析。
    """

    base = sys.modules.get(current_name) or sys.modules.get(CURRENT_PACKAGE)
    if base is None:
        return
    if not any(isinstance(finder, _LegacyAliasFinder) for finder in sys.meta_path):
        sys.meta_path.insert(0, _LegacyAliasFinder())
    sys.modules[LEGACY_PACKAGE] = base
