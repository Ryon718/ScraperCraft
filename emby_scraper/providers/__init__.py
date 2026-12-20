# -*- coding: utf-8 -*-
"""数据源插件包。

导入本包时自动发现并注册 Provider：
1. 内置 Provider 显式导入（保证 PyInstaller 单文件模式下也能加载）；
2. 源码运行时的内置模块自动发现（开发用）；
3. 外部插件目录（程序目录下 providers\\）中的所有 .py 文件（源码与 EXE 均支持）。

新增数据源无需修改任何核心代码：
- 推荐方式：把数据源 .py 文件放进程序目录下的 providers\\（模板见 providers\\_数据源模板.py），
  重启程序或在界面“数据源管理”页点击“刷新数据源”即可生效；
- 源码开发方式：在 emby_scraper/providers/ 下新建模块并用 @register_provider 注册。
核心引擎、NFO、GUI、CLI 均不需要修改。
"""

from __future__ import annotations

import importlib
import pkgutil

from .base import BaseProvider
from .loader import (
    PluginError,
    PluginReport,
    ensure_plugin_dir,
    import_plugin_file,
    last_report,
    load_plugins,
    plugin_dir,
    reload_plugins,
)
from .registry import (
    available_providers,
    create_provider,
    get_provider_class,
    provider_choices,
    provider_infos,
    provider_source,
    register_provider,
    unregister_provider,
)

_SKIP_MODULES = {"base", "registry", "loader"}


def discover_providers() -> int:
    """导入内置 Provider 并加载外部插件目录，返回内置模块数。"""
    count = 0

    # 1) 内置 Provider：显式静态导入，确保打包后（PYZ 内）可被 PyInstaller 收集
    try:
        from . import douban as _douban  # noqa: F401
        count += 1
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import tmdb as _tmdb  # noqa: F401
        count += 1
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import bangumi as _bangumi  # noqa: F401
        count += 1
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import madouqu as _madouqu  # noqa: F401
        count += 1
    except Exception:  # noqa: BLE001
        pass

    # 2) 源码运行时自动发现包内其它模块（开发用）
    try:
        for modinfo in pkgutil.iter_modules(__path__):
            name = modinfo.name
            if name.startswith("_") or name in _SKIP_MODULES or name in (
                "douban", "tmdb", "bangumi", "madouqu",
            ):
                continue
            try:
                importlib.import_module("%s.%s" % (__name__, name))
                count += 1
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        pass

    # 3) 外部插件目录：放 .py 文件即生效
    load_plugins()
    return count


discover_providers()

__all__ = [
    "BaseProvider",
    "PluginError",
    "PluginReport",
    "available_providers",
    "create_provider",
    "discover_providers",
    "ensure_plugin_dir",
    "get_provider_class",
    "import_plugin_file",
    "last_report",
    "load_plugins",
    "plugin_dir",
    "provider_choices",
    "provider_infos",
    "provider_source",
    "register_provider",
    "reload_plugins",
    "unregister_provider",
]
