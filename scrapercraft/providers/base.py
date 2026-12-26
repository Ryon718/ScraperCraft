# -*- coding: utf-8 -*-
"""Provider 抽象基类。

新增数据源只需：
1. 在 scrapercraft/providers/ 下新建一个模块；
2. 定义一个 BaseProvider 子类并用 @register_provider 注册；
3. 实现 search / fetch_metadata / download_image 三个方法，
   把原始数据转换成 models.py 中的统一结构；
4. （可选）实现 parse_url，支持“按网址刮削”；不实现则视为不支持，
   程序会明确提示，不会伪造解析成功。

核心引擎、NFO 生成、图片写入、批量流程、GUI 均无需改动。
"""

from __future__ import annotations

import inspect
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Tuple

from ..config import NetworkSettings
from ..models import ImageCandidate, ImageDownload, Metadata, SearchResult


def normalize_options_schema(schema: Any) -> List[Dict[str, Any]]:
    """把 Provider.options_schema 规范化为统一结构（供 GUI 生成参数表单）。"""
    out: List[Dict[str, Any]] = []
    if not isinstance(schema, (list, tuple)):
        return out
    valid_types = {"text", "password", "textarea", "number", "bool", "choice"}
    for item in schema:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        kind = str(item.get("type") or "text").strip().lower()
        if kind not in valid_types:
            kind = "text"
        entry: Dict[str, Any] = {
            "name": name,
            "label": str(item.get("label") or name),
            "type": kind,
            "default": item.get("default", True if kind == "bool" else ""),
            "help": str(item.get("help") or ""),
        }
        if kind == "choice":
            choices = [str(x) for x in (item.get("choices") or [])]
            entry["choices"] = choices
            if not entry["default"] and choices:
                entry["default"] = choices[0]
        out.append(entry)
    return out


class BaseProvider(ABC):
    key: str = ""              # 唯一标识，如 "douban"
    display_name: str = ""     # 界面显示名
    description: str = ""      # 说明文字
    supports_direct_url: bool = False  # 是否支持“按详情页网址刮削”

    # 可选：数据源级图片策略（默认空 = 完全沿用 images 全局规则；不影响其他数据源）
    # image_role_rules: {role: (min_ratio, max_ratio, must_landscape)}，仅作用于该 Provider。
    image_role_rules: Dict[str, Any] = {}
    # 可选：该数据源可以合法缺失的图片角色（如无独立背景图的站点声明 ("fanart",)），
    # 仅影响该 Provider 的入库必需资源判断；缺失时不会伪造图片。
    optional_image_roles: Tuple[str, ...] = ()
    # 可选：图片角色复用策略（例如 {"fanart": "poster", "thumb": "poster"}）：
    # 目标角色直接字节级复制来源角色的已保存文件，不重新编码、不缩放。
    image_role_aliases: Dict[str, str] = {}
    # 可选：从横版 Fanart 裁切 Poster 时的水平锚点（center / left / right）。
    # 默认居中；整张 DVD 封面（封底+书脊+正面）类图可声明 right，取右侧正面封面。
    poster_crop_anchor: str = "center"

    # 可选：声明数据源参数（界面“数据源管理”页据此自动生成表单，保存到 config.json 的
    # provider_options[key]，并通过 self.options 传给 Provider 实例）。
    # 每项为 dict：name（参数名）、label（显示名）、type（text/password/textarea/number/bool/choice）、
    # default（默认值）、choices（choice 的选项列表）、help（说明）。示例：
    # options_schema = [
    #     {"name": "api_key", "label": "API Key", "type": "password", "default": "",
    #      "help": "站点接口密钥"},
    #     {"name": "use_cache", "label": "启用缓存", "type": "bool", "default": True},
    #     {"name": "mode", "label": "模式", "type": "choice", "choices": ["fast", "full"], "default": "fast"},
    # ]
    options_schema: List[Dict[str, Any]] = []

    def __init__(self, network: Optional[NetworkSettings] = None,
                 options: Optional[Dict[str, Any]] = None) -> None:
        self.network = (network or NetworkSettings()).normalized()
        self.options = dict(options or {})

    @classmethod
    def info(cls) -> Dict[str, str]:
        return {
            "key": cls.key,
            "display_name": cls.display_name or cls.key,
            "description": cls.description,
        }

    @abstractmethod
    def search(self, keyword: str, limit: int = 20) -> List[SearchResult]:
        """按关键词搜索，返回候选列表；不自动决定匹配项。"""

    @abstractmethod
    def fetch_metadata(self, subject_id: str) -> Metadata:
        """抓取单个条目的完整元数据（含海报 / 背景图候选 URL）。"""

    @abstractmethod
    def download_image(self, url: str) -> bytes:
        """下载图片原始字节；由核心引擎负责解码校验与落盘。"""

    # ------------------------------------------------------------------ 通用 URL 接口
    def parse_url(self, url: str) -> Optional[str]:
        """通用 URL Provider 接口：解析详情页网址，返回条目 ID。

        默认不支持；需要“按网址刮削”的数据源子类重写此方法并设置
        supports_direct_url = True。无法解析时必须返回 None。
        """
        return None

    def supports_url(self, url: str) -> bool:
        """该网址是否可由当前数据源直接解析。"""
        if not self.supports_direct_url:
            return False
        try:
            return bool(self.parse_url(url))
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------------ 可选扩展接口（v0.8.0）
    # 以下方法全部带默认实现，旧插件只需实现 search / fetch_metadata / download_image。
    def get_detail(self, subject_id: str) -> Metadata:
        """新详情接口名；默认等价于 fetch_metadata，旧 Provider 自动兼容。"""
        return self.fetch_metadata(subject_id)

    def get_images(self, subject_id: str, meta: Optional[Metadata] = None) -> Dict[str, List[Dict[str, Any]]]:
        """返回图片候选：{"poster": [...], "fanart": [...]}。

        默认由 meta.poster_urls / meta.fanart_candidates 生成；meta 为空时先抓详情。
        """
        if meta is None:
            meta = self.get_detail(subject_id)
        poster: List[Dict[str, Any]] = []
        fanart: List[Dict[str, Any]] = []
        for url in list(getattr(meta, "poster_urls", None) or []):
            text = str(url or "").strip()
            if text:
                poster.append({"url": text, "role": "poster"})
        for item in list(getattr(meta, "fanart_candidates", None) or []):
            if isinstance(item, ImageCandidate):
                if item.url:
                    fanart.append({"url": item.url, "role": "fanart",
                                   "width": int(item.width or 0),
                                   "height": int(item.height or 0),
                                   "description": item.description})
            elif isinstance(item, dict) and item.get("url"):
                fanart.append(dict(item))
            else:
                text = str(item or "").strip()
                if text:
                    fanart.append({"url": text, "role": "fanart"})
        return {"poster": poster, "fanart": fanart}

    def health_check(self) -> Dict[str, Any]:
        """数据源健康检查（轻量、可选；失败隔离由调用方负责）。"""
        return {"ok": True, "status": "unknown", "provider": self.key,
                "detail": "provider 未实现健康检查"}

    def get_capabilities(self) -> Dict[str, Any]:
        """数据源能力声明（调度、GUI 展示、重试策略使用）。"""
        return {
            "key": self.key,
            "direct_url": bool(self.supports_direct_url),
            "returns": ["search", "metadata", "images"],
            "internal_retries": bool(getattr(self, "internal_retries", False)),
            "image_roles": list(getattr(self, "image_roles", ("poster", "fanart"))),
        }

    def download_image_info(self, url: str, referer: Optional[str] = None) -> ImageDownload:
        """下载图片并返回带状态码/Content-Type 的结果；默认包装 download_image。

        referer 为可选的任务级详情页 URL；旧 Provider 的 download_image(url) 不接受该参数时，
        自动按原方式调用（不强制旧插件改动）。
        """
        data = call_download_image(self, url, referer=referer)
        return ImageDownload(status=200, content_type="", data=bytes(data or b""),
                             url=str(url), final_url=str(url))

    def close(self) -> None:
        """释放会话等资源（可选，默认无操作）。"""
        return None


def _accepts_keyword(fn: Any, name: str) -> bool:
    """判断可调用对象是否接受指定关键字参数（兼容 **kwargs）。"""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
        if param.name == name and param.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            return True
    return False


def call_download_image(provider: Any, url: str, referer: Optional[str] = None) -> bytes:
    """调用 Provider.download_image；仅当实现声明了 referer 参数时才传入任务级 Referer。"""
    fn = getattr(provider, "download_image", None)
    if not callable(fn):
        raise TypeError("数据源未实现 download_image：%r" % (provider,))
    ref = str(referer or "").strip()
    if ref and _accepts_keyword(fn, "referer"):
        return fn(url, referer=ref)
    return fn(url)


def call_download_image_info(provider: Any, url: str, referer: Optional[str] = None) -> ImageDownload:
    """调用 Provider.download_image_info（或回退 download_image），返回统一 ImageDownload。"""
    fn = getattr(provider, "download_image_info", None)
    ref = str(referer or "").strip()
    if callable(fn):
        if ref and _accepts_keyword(fn, "referer"):
            res = fn(url, referer=ref)
        else:
            res = fn(url)
        if isinstance(res, ImageDownload):
            return res
    data = call_download_image(provider, url, referer=ref)
    return ImageDownload(status=200, content_type="", data=bytes(data or b""),
                         url=str(url), final_url=str(url))


def _policy_target_provider(provider: Any, meta: Any = None, provider_key: str = "") -> Any:
    """解析 Provider 级图片策略应作用的目标 Provider（兼容单源 / 缓存包装 / 多源池）。"""
    if provider is None:
        return None
    providers = getattr(provider, "providers", None)
    getter = getattr(provider, "get", None)
    if isinstance(providers, (list, tuple)) and callable(getter):
        key = str(provider_key or getattr(meta, "provider", "") or "")
        if key:
            try:
                hit = getter(key)
            except Exception:  # noqa: BLE001
                hit = None
            if hit is not None:
                return hit
        if len(providers) == 1:
            return providers[0]
        return None
    return provider


def provider_image_role_rules(provider: Any, meta: Any = None,
                              provider_key: str = "") -> Dict[str, Tuple[float, float, bool]]:
    """读取 Provider 声明的图片角色校验规则覆盖（不修改 images 全局默认规则）。"""
    target = _policy_target_provider(provider, meta, provider_key)
    raw = getattr(target, "image_role_rules", None) if target is not None else None
    out: Dict[str, Tuple[float, float, bool]] = {}
    if isinstance(raw, dict):
        for role, value in raw.items():
            try:
                lo, hi, landscape = value
                out[str(role).strip().lower()] = (float(lo), float(hi), bool(landscape))
            except (TypeError, ValueError):
                continue
    return out


def provider_optional_image_roles(provider: Any, meta: Any = None,
                                  provider_key: str = "") -> Tuple[str, ...]:
    """读取 Provider 声明可合法缺失的图片角色（如 ("fanart",)）。"""
    target = _policy_target_provider(provider, meta, provider_key)
    raw = getattr(target, "optional_image_roles", ()) if target is not None else ()
    if isinstance(raw, str):
        raw = (raw,)
    try:
        return tuple(str(role).strip().lower() for role in (raw or ()) if str(role).strip())
    except TypeError:
        return ()


def provider_poster_crop_anchor(provider: Any, meta: Any = None,
                                provider_key: str = "") -> str:
    """读取 Provider 声明的 Fanart->Poster 裁切锚点（center/left/right，默认 center）。"""
    target = _policy_target_provider(provider, meta, provider_key)
    raw = getattr(target, "poster_crop_anchor", "center") if target is not None else "center"
    anchor = str(raw or "center").strip().lower()
    return anchor if anchor in ("center", "left", "right") else "center"


def provider_image_role_aliases(provider: Any, meta: Any = None,
                                provider_key: str = "") -> Dict[str, str]:
    """读取 Provider 声明的图片角色复用策略（目标角色 -> 来源角色）。"""
    target = _policy_target_provider(provider, meta, provider_key)
    raw = getattr(target, "image_role_aliases", None) if target is not None else None
    out: Dict[str, str] = {}
    if isinstance(raw, dict):
        for role, source in raw.items():
            dst = str(role).strip().lower()
            src = str(source).strip().lower()
            if dst and src and dst != src:
                out[dst] = src
    return out
