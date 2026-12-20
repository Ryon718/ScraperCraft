# -*- coding: utf-8 -*-
"""Provider 注册表：按 key 创建数据源实例，并记录每个数据源的来源（内置 / 外部插件）。

外部插件通过 loader.py 以文件方式加载；加载期间用 registration_scope()
标记来源，插件模块中 @register_provider 注册的类会自动带上来源信息。
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Tuple, Type

from ..config import NetworkSettings
from ..errors import ProviderError
from .base import BaseProvider

_REGISTRY: Dict[str, Type[BaseProvider]] = {}
_SOURCES: Dict[str, Dict[str, str]] = {}
_SCOPE: Dict[str, object] = {"origin": "builtin", "path": "", "keys": []}


def register_provider(cls: Type[BaseProvider]) -> Type[BaseProvider]:
    """装饰器：把 Provider 类注册到全局注册表。"""
    key = getattr(cls, "key", "")
    if not key:
        raise ValueError("Provider %r 缺少 key" % (cls,))
    existing = _REGISTRY.get(key)
    if existing is not None and existing is not cls:
        existing_origin = _SOURCES.get(key, {}).get("origin", "builtin")
        # 插件不允许覆盖内置数据源；插件之间重名由后加载者覆盖并更新来源
        if existing_origin == "builtin" and _SCOPE.get("origin") == "plugin":
            raise ValueError("Provider key %r 与内置数据源冲突，请更换 key" % key)
    _REGISTRY[key] = cls
    _SOURCES[key] = {
        "origin": str(_SCOPE.get("origin") or "builtin"),
        "path": str(_SCOPE.get("path") or ""),
    }
    scope_keys = _SCOPE.get("keys")
    if isinstance(scope_keys, list) and key not in scope_keys:
        scope_keys.append(key)
    return cls


def unregister_provider(key: str) -> None:
    _REGISTRY.pop(key, None)
    _SOURCES.pop(key, None)


@contextmanager
def registration_scope(origin: str, path: str = "") -> Iterator[List[str]]:
    """在 with 块内注册的 Provider 标记为指定来源，yield 本次注册的 key 列表。"""
    global _SCOPE
    prev = _SCOPE
    keys: List[str] = []
    _SCOPE = {"origin": origin, "path": path, "keys": keys}
    try:
        yield keys
    finally:
        _SCOPE = prev


def available_providers() -> Dict[str, Type[BaseProvider]]:
    return dict(_REGISTRY)


def provider_choices() -> List[Tuple[str, str]]:
    """返回 [(key, 显示名)]，用于 GUI 下拉框 / CLI 列表。"""
    return [(key, cls.display_name or key) for key, cls in _REGISTRY.items()]


def get_provider_class(key: str) -> Type[BaseProvider]:
    try:
        return _REGISTRY[key]
    except KeyError:
        raise ProviderError(
            "未知数据源：%s（可用：%s）" % (key, ", ".join(_REGISTRY.keys()) or "无")
        ) from None


def provider_source(key: str) -> Dict[str, str]:
    """返回数据源来源：{"origin": "builtin"|"plugin", "path": "..."}。"""
    return dict(_SOURCES.get(key, {"origin": "builtin", "path": ""}))


def provider_infos() -> List[Dict[str, Any]]:
    """返回全部已注册数据源的信息（含来源、路径、能力摘要；供 GUI/CLI 展示）。

    能力通过实例的 ``get_capabilities`` 获取；单个 Provider 实例化/能力查询失败只记录
    ``capabilities_error``，不影响其他数据源。
    """
    infos: List[Dict[str, Any]] = []
    for key, cls in _REGISTRY.items():
        src = provider_source(key)
        display = str(getattr(cls, "display_name", "") or key)
        info: Dict[str, Any] = {
            "key": key,
            "name": display,
            "display_name": display,
            "description": str(getattr(cls, "description", "") or ""),
            "origin": src.get("origin", "builtin"),
            "path": src.get("path", ""),
            "supports_direct_url": bool(getattr(cls, "supports_direct_url", False)),
            "capabilities": {},
        }
        try:
            inst = cls(network=NetworkSettings(), options={})
            try:
                caps = inst.get_capabilities()
                info["capabilities"] = caps if isinstance(caps, dict) else {}
            finally:
                close = getattr(inst, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:  # noqa: BLE001
                        pass
        except Exception as exc:  # noqa: BLE001
            info["capabilities_error"] = str(exc)
        if src.get("origin") == "plugin":
            try:
                from .loader import last_report
                api_versions = getattr(last_report(), "api_versions", {}) or {}
                if key in api_versions:
                    info["plugin_api"] = int(api_versions[key])
            except Exception:  # noqa: BLE001
                pass
        infos.append(info)
    return infos


def unregister_plugin_providers() -> List[str]:
    """移除所有外部插件注册的数据源，返回被移除的 key。"""
    removed = [key for key, src in _SOURCES.items() if src.get("origin") == "plugin"]
    for key in removed:
        _REGISTRY.pop(key, None)
        _SOURCES.pop(key, None)
    return removed


def create_provider(key: str, network: Optional[NetworkSettings] = None,
                    options: Optional[dict] = None) -> BaseProvider:
    cls = get_provider_class(key)
    return cls(network=network or NetworkSettings(), options=options or {})
