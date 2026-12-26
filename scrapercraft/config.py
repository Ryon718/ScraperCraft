# -*- coding: utf-8 -*-
"""全局配置（与具体数据源无关）。

包含：
- 应用名称 / 版本
- 网络设置（代理、请求间隔、超时、Cookie）—— 所有数据源共用
- 资料库设置（扫描源目录、排除目录、输出目录、递归开关）
- 配置文件 AppConfig（来源选择、网络设置、资料库设置、各数据源独立参数）
- 视频扩展名、Emby 资源后缀等公共常量
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

from . import nfo_filters as nfo_filter_rules
from . import poster_watermarks as wm_rules

APP_NAME = "ScraperCraft"
APP_DISPLAY_NAME = "刮削工坊"
APP_VERSION = "1.1.0"

DEFAULT_PROVIDER = "douban"
DEFAULT_INTERVAL = 1.2   # 两次请求之间的最小间隔（秒）
DEFAULT_TIMEOUT = 20.0   # 单次请求超时（秒）

VIDEO_EXTS = {
    ".mp4", ".mkv", ".avi", ".wmv", ".mov", ".m4v", ".ts", ".m2ts",
    ".webm", ".flv", ".mpg", ".mpeg", ".rmvb", ".rm",
    ".strm",
}

# 三张图片与 NFO 的后缀（与 Emby 命名习惯一致；单目录刮削 / 旧版兼容用）
IMAGE_SUFFIXES = ("-poster.jpg", "-fanart.jpg", "-thumb.jpg")
ALL_ASSET_SUFFIXES = (".nfo",) + IMAGE_SUFFIXES

# 整理到资料库时，每部影片独立目录内的固定文件名
LIBRARY_NFO = "movie.nfo"
LIBRARY_POSTER = "poster.jpg"
LIBRARY_FANART = "fanart.jpg"
LIBRARY_THUMB = "thumb.jpg"
LIBRARY_ASSETS = (LIBRARY_NFO, LIBRARY_POSTER, LIBRARY_FANART, LIBRARY_THUMB)


@dataclass
class NetworkSettings:
    """所有数据源共用的网络参数。"""

    proxy: str = ""
    interval: float = DEFAULT_INTERVAL
    timeout: float = DEFAULT_TIMEOUT
    cookie: str = ""

    def normalized(self) -> "NetworkSettings":
        try:
            interval = float(self.interval)
        except (TypeError, ValueError):
            interval = DEFAULT_INTERVAL
        try:
            timeout = float(self.timeout)
        except (TypeError, ValueError):
            timeout = DEFAULT_TIMEOUT
        return NetworkSettings(
            proxy=str(self.proxy or "").strip(),
            interval=max(0.3, interval),
            timeout=max(3.0, timeout),
            cookie=str(self.cookie or "").strip(),
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> "NetworkSettings":
        net = cls()
        if not isinstance(data, dict):
            return net.normalized()
        if isinstance(data.get("proxy"), str):
            net.proxy = data["proxy"]
        if isinstance(data.get("cookie"), str):
            net.cookie = data["cookie"]
        for name in ("interval", "timeout"):
            try:
                value = data.get(name)
                if value is not None:
                    setattr(net, name, float(value))
            except (TypeError, ValueError):
                pass
        return net.normalized()


def _clean_path_list(value: Any) -> List[str]:
    if not isinstance(value, (list, tuple)):
        return []
    out: List[str] = []
    for item in value:
        s = str(item or "").strip()
        if s and s not in out:
            out.append(s)
    return out


@dataclass
class LibrarySettings:
    """资料库整理设置：待扫描源目录（可多个）、排除目录、整理输出目录、扫描与 NFO 行为。"""

    source_dirs: List[str] = field(default_factory=list)
    exclude_dirs: List[str] = field(default_factory=list)
    output_dir: str = ""
    recursive: bool = True
    # 扫描时：源目录里已有 NFO 的影片是否自动跳过（视为已完成）。关闭后只按任务库判断。
    skip_if_nfo: bool = True
    # 写入 NFO 时附带 <lockdata>true</lockdata>，避免 Emby 用在线元数据覆盖本地抓取结果。
    lock_nfo: bool = True
    # NFO 内容过滤：开启后 NFO 不写入导演 / 男演员（默认关闭；男演员只依据数据源性别信息与补充名单判断）。
    nfo_filter_directors: bool = False
    nfo_filter_male_actors: bool = False
    nfo_filter_male_names: List[str] = field(default_factory=list)
    # 自动裁切右边：开启后从数据源原始海报右侧按 2:3 裁切生成 Poster；
    # 关闭时保留原始海报，不主动改变比例、不裁切。手工裁切区域优先级更高。
    poster_auto_crop_right: bool = False
    # Poster 关键词水印：三组可自定义关键词（叠加兼容现有文件名标记 / 同名字幕识别）。
    poster_watermark_ltx_keywords: List[str] = field(
        default_factory=lambda: list(wm_rules.DEFAULT_LTX_KEYWORDS))
    poster_watermark_crack_keywords: List[str] = field(
        default_factory=lambda: list(wm_rules.DEFAULT_CRACK_KEYWORDS))
    poster_watermark_subtitle_keywords: List[str] = field(
        default_factory=lambda: list(wm_rules.DEFAULT_SUBTITLE_KEYWORDS))
    # 右下角分辨率水印开关（简短规格：4K / 1080P / 720P / 480P；默认关闭）。
    poster_watermark_resolution: bool = False
    # 整理时按番号重命名视频：去掉番号前的前缀（如 www.xxx.com@），番号后按水印标签追加 -U / -C / -LTX；默认开启。
    organizer_rename_by_number: bool = True
    # 整理成功后清理源目录中匹配关键词的杂项文件（移入 data\auto_deleted 可恢复；默认关闭，关键词为空不生效）。
    source_cleanup_enabled: bool = False
    source_cleanup_keywords: List[str] = field(default_factory=list)
    # 同时清理匹配关键词的视频文件（默认关闭）：开启后视频也进入关键词清理范围；
    # 当前整理影片、其同名字幕与同批次其他待整理影片始终保护，字幕/NFO/海报资源始终跳过。
    source_cleanup_include_videos: bool = False

    @property
    def poster_crop_from_fanart(self) -> bool:
        """旧字段兼容别名：语义已统一为“自动裁切右边”。"""
        return bool(self.poster_auto_crop_right)

    @poster_crop_from_fanart.setter
    def poster_crop_from_fanart(self, value: bool) -> None:
        self.poster_auto_crop_right = bool(value)

    def normalized(self) -> "LibrarySettings":
        return LibrarySettings(
            source_dirs=_clean_path_list(self.source_dirs),
            exclude_dirs=_clean_path_list(self.exclude_dirs),
            output_dir=str(self.output_dir or "").strip(),
            recursive=bool(self.recursive),
            skip_if_nfo=bool(self.skip_if_nfo),
            lock_nfo=bool(self.lock_nfo),
            nfo_filter_directors=bool(self.nfo_filter_directors),
            nfo_filter_male_actors=bool(self.nfo_filter_male_actors),
            nfo_filter_male_names=nfo_filter_rules.parse_male_names(self.nfo_filter_male_names),
            poster_auto_crop_right=bool(self.poster_auto_crop_right),
            poster_watermark_ltx_keywords=wm_rules.parse_keywords(self.poster_watermark_ltx_keywords),
            poster_watermark_crack_keywords=wm_rules.parse_keywords(self.poster_watermark_crack_keywords),
            poster_watermark_subtitle_keywords=wm_rules.parse_keywords(self.poster_watermark_subtitle_keywords),
            poster_watermark_resolution=bool(self.poster_watermark_resolution),
            organizer_rename_by_number=bool(self.organizer_rename_by_number),
            source_cleanup_enabled=bool(self.source_cleanup_enabled),
            source_cleanup_keywords=wm_rules.parse_keywords(self.source_cleanup_keywords),
            source_cleanup_include_videos=bool(self.source_cleanup_include_videos),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_dirs": list(self.source_dirs),
            "exclude_dirs": list(self.exclude_dirs),
            "output_dir": self.output_dir,
            "recursive": bool(self.recursive),
            "skip_if_nfo": bool(self.skip_if_nfo),
            "lock_nfo": bool(self.lock_nfo),
            "nfo_filter_directors": bool(self.nfo_filter_directors),
            "nfo_filter_male_actors": bool(self.nfo_filter_male_actors),
            "nfo_filter_male_names": list(self.nfo_filter_male_names),
            "poster_auto_crop_right": bool(self.poster_auto_crop_right),
            "poster_crop_from_fanart": bool(self.poster_auto_crop_right),
            "poster_watermark_ltx_keywords": list(self.poster_watermark_ltx_keywords),
            "poster_watermark_crack_keywords": list(self.poster_watermark_crack_keywords),
            "poster_watermark_subtitle_keywords": list(self.poster_watermark_subtitle_keywords),
            "poster_watermark_resolution": bool(self.poster_watermark_resolution),
            "organizer_rename_by_number": bool(self.organizer_rename_by_number),
            "source_cleanup_enabled": bool(self.source_cleanup_enabled),
            "source_cleanup_keywords": list(self.source_cleanup_keywords),
            "source_cleanup_include_videos": bool(self.source_cleanup_include_videos),
        }

    @classmethod
    def from_dict(cls, data: Any) -> "LibrarySettings":
        lib = cls()
        if not isinstance(data, dict):
            return lib.normalized()
        lib.source_dirs = _clean_path_list(data.get("source_dirs"))
        lib.exclude_dirs = _clean_path_list(data.get("exclude_dirs"))
        if isinstance(data.get("output_dir"), str):
            lib.output_dir = data["output_dir"].strip()
        if isinstance(data.get("recursive"), bool):
            lib.recursive = data["recursive"]
        if isinstance(data.get("skip_if_nfo"), bool):
            lib.skip_if_nfo = data["skip_if_nfo"]
        if isinstance(data.get("lock_nfo"), bool):
            lib.lock_nfo = data["lock_nfo"]
        if isinstance(data.get("nfo_filter_directors"), bool):
            lib.nfo_filter_directors = data["nfo_filter_directors"]
        if isinstance(data.get("nfo_filter_male_actors"), bool):
            lib.nfo_filter_male_actors = data["nfo_filter_male_actors"]
        if "nfo_filter_male_names" in data:
            lib.nfo_filter_male_names = nfo_filter_rules.parse_male_names(
                data.get("nfo_filter_male_names"))
        # 新字段默认关闭；仅认新字段，避免旧配置中历史开启值违背“默认不裁切”。
        if isinstance(data.get("poster_auto_crop_right"), bool):
            lib.poster_auto_crop_right = data["poster_auto_crop_right"]
        # 水印字段：缺省沿用默认预设，显式传入空列表/空字符串表示清空该组关键词。
        for field_name, key in (
            ("poster_watermark_ltx_keywords", "poster_watermark_ltx_keywords"),
            ("poster_watermark_crack_keywords", "poster_watermark_crack_keywords"),
            ("poster_watermark_subtitle_keywords", "poster_watermark_subtitle_keywords"),
        ):
            if key in data:
                setattr(lib, field_name, wm_rules.parse_keywords(data.get(key)))
        if isinstance(data.get("poster_watermark_resolution"), bool):
            lib.poster_watermark_resolution = data["poster_watermark_resolution"]
        if isinstance(data.get("organizer_rename_by_number"), bool):
            lib.organizer_rename_by_number = data["organizer_rename_by_number"]
        if isinstance(data.get("source_cleanup_enabled"), bool):
            lib.source_cleanup_enabled = data["source_cleanup_enabled"]
        if "source_cleanup_keywords" in data:
            lib.source_cleanup_keywords = wm_rules.parse_keywords(data.get("source_cleanup_keywords"))
        # 新字段默认关闭：旧配置缺少该字段时保持“视频不参与关键词清理”。
        if isinstance(data.get("source_cleanup_include_videos"), bool):
            lib.source_cleanup_include_videos = data["source_cleanup_include_videos"]
        return lib.normalized()


@dataclass
class CacheSettings:
    """搜索 / 详情本地缓存设置（默认启用，24 小时过期）。"""

    enabled: bool = True
    ttl_hours: int = 24

    def normalized(self) -> "CacheSettings":
        try:
            ttl = int(self.ttl_hours)
        except (TypeError, ValueError):
            ttl = 24
        return CacheSettings(enabled=bool(self.enabled), ttl_hours=max(1, min(720, ttl)))

    def to_dict(self) -> Dict[str, Any]:
        return {"enabled": bool(self.enabled), "ttl_hours": int(self.ttl_hours)}

    @classmethod
    def from_dict(cls, data: Any) -> "CacheSettings":
        cache = cls()
        if not isinstance(data, dict):
            return cache.normalized()
        if isinstance(data.get("enabled"), bool):
            cache.enabled = data["enabled"]
        if data.get("ttl_hours") is not None:
            cache.ttl_hours = data["ttl_hours"]
        return cache.normalized()


DEFAULT_MATCH_WEIGHTS = {
    "number": 55.0,
    "title": 15.0,
    "release_date": 10.0,
    "actors": 10.0,
    "studio": 5.0,
    "runtime": 5.0,
}


@dataclass
class MultiSourceSettings:
    """多数据源调度与匹配设置（默认关闭；关闭时行为与 v0.7 单源完全一致）。"""

    enabled: bool = False
    providers: List[str] = field(default_factory=list)   # 优先级顺序（空 = 使用当前 provider / 默认顺序）
    concurrency: int = 3                                 # 并行请求的数据源上限
    timeout: float = 15.0                                # 单源搜索/详情超时（秒）
    retries: int = 2                                     # 单源外层重试次数（内部已重试的数据源不叠加）
    auto_threshold: float = 90.0                         # 自动确认阈值（>= 且无冲突）
    confirm_threshold: float = 70.0                      # 人工确认阈值（70-89 人工确认；<70 不自动匹配）
    weights: Dict[str, float] = field(default_factory=lambda: dict(DEFAULT_MATCH_WEIGHTS))
    # 字段级 Provider 优先级：{field: [provider, ...]}；为空时使用内置官方源优先规则。
    field_priorities: Dict[str, List[str]] = field(default_factory=dict)

    def normalized(self) -> "MultiSourceSettings":
        providers: List[str] = []
        for item in self.providers or []:
            name = str(item or "").strip()
            if name and name not in providers:
                providers.append(name)
        try:
            concurrency = int(self.concurrency)
        except (TypeError, ValueError):
            concurrency = 3
        try:
            timeout = float(self.timeout)
        except (TypeError, ValueError):
            timeout = 15.0
        try:
            retries = int(self.retries)
        except (TypeError, ValueError):
            retries = 2
        try:
            auto_threshold = float(self.auto_threshold)
        except (TypeError, ValueError):
            auto_threshold = 90.0
        try:
            confirm_threshold = float(self.confirm_threshold)
        except (TypeError, ValueError):
            confirm_threshold = 70.0
        auto_threshold = max(0.0, min(100.0, auto_threshold))
        confirm_threshold = max(0.0, min(100.0, confirm_threshold))
        if confirm_threshold > auto_threshold:
            confirm_threshold = auto_threshold
        weights: Dict[str, float] = {}
        raw_weights = self.weights if isinstance(self.weights, dict) else {}
        for key, default in DEFAULT_MATCH_WEIGHTS.items():
            try:
                value = float(raw_weights.get(key, default))
            except (TypeError, ValueError):
                value = float(default)
            if value < 0:
                value = 0.0
            weights[key] = value
        field_priorities: Dict[str, List[str]] = {}
        raw_fields = self.field_priorities if isinstance(self.field_priorities, dict) else {}
        for key, items in raw_fields.items():
            name = str(key or "").strip()
            seq: List[str] = []
            if name and isinstance(items, (list, tuple)):
                for value in items:
                    provider = str(value or "").strip()
                    if provider and provider not in seq:
                        seq.append(provider)
            if name and seq:
                field_priorities[name] = seq
        return MultiSourceSettings(
            enabled=bool(self.enabled),
            providers=providers,
            concurrency=max(1, min(8, concurrency)),
            timeout=max(3.0, min(60.0, timeout)),
            retries=max(0, min(5, retries)),
            auto_threshold=auto_threshold,
            confirm_threshold=confirm_threshold,
            weights=weights,
            field_priorities=field_priorities,
        )

    def to_dict(self) -> Dict[str, Any]:
        norm = self.normalized()
        return {
            "enabled": bool(norm.enabled),
            "providers": list(norm.providers),
            "concurrency": int(norm.concurrency),
            "timeout": float(norm.timeout),
            "retries": int(norm.retries),
            "auto_threshold": float(norm.auto_threshold),
            "confirm_threshold": float(norm.confirm_threshold),
            "weights": {str(k): float(v) for k, v in norm.weights.items()},
            "field_priorities": {str(k): list(v) for k, v in norm.field_priorities.items()},
        }

    @classmethod
    def from_dict(cls, data: Any) -> "MultiSourceSettings":
        cfg = cls()
        if not isinstance(data, dict):
            return cfg.normalized()
        if isinstance(data.get("enabled"), bool):
            cfg.enabled = data["enabled"]
        raw_providers = data.get("providers")
        if isinstance(raw_providers, (list, tuple)):
            cfg.providers = [str(x) for x in raw_providers if str(x or "").strip()]
        for name in ("concurrency", "timeout", "retries", "auto_threshold", "confirm_threshold"):
            if data.get(name) is not None:
                setattr(cfg, name, data[name])
        if isinstance(data.get("weights"), dict):
            cfg.weights = dict(data["weights"])
        if isinstance(data.get("field_priorities"), dict):
            cfg.field_priorities = {
                str(k): list(v) if isinstance(v, (list, tuple)) else []
                for k, v in data["field_priorities"].items()
            }
        return cfg.normalized()


@dataclass
class BackupSettings:
    """数据库自动备份保留份数（v0.8 先定义；清理逻辑在 v0.9.5 设置页接入）。"""

    keep: int = 10

    def normalized(self) -> "BackupSettings":
        try:
            keep = int(self.keep)
        except (TypeError, ValueError):
            keep = 10
        return BackupSettings(keep=max(1, min(100, keep)))

    def to_dict(self) -> Dict[str, Any]:
        return {"keep": int(self.normalized().keep)}

    @classmethod
    def from_dict(cls, data: Any) -> "BackupSettings":
        cfg = cls()
        if isinstance(data, dict):
            if data.get("keep") is not None:
                cfg.keep = data["keep"]
        return cfg.normalized()


@dataclass
class EmbySettings:
    """可选 Emby 联动（仅 HTTP API，不访问 Emby 数据库）。默认关闭。"""

    enabled: bool = False
    url: str = ""
    api_key: str = ""
    refresh_on_success: bool = False
    timeout: float = 5.0

    def normalized(self) -> "EmbySettings":
        url = str(self.url or "").strip().rstrip("/")
        try:
            timeout = float(self.timeout)
        except (TypeError, ValueError):
            timeout = 5.0
        return EmbySettings(
            enabled=bool(self.enabled), url=url, api_key=str(self.api_key or "").strip(),
            refresh_on_success=bool(self.refresh_on_success),
            timeout=max(1.0, min(30.0, timeout)),
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self.normalized())

    @classmethod
    def from_dict(cls, data: Any) -> "EmbySettings":
        cfg = cls()
        if isinstance(data, dict):
            cfg.enabled = bool(data.get("enabled", False))
            cfg.url = data.get("url", "")
            cfg.api_key = data.get("api_key", "")
            cfg.refresh_on_success = bool(data.get("refresh_on_success", False))
            if data.get("timeout") is not None:
                cfg.timeout = data["timeout"]
        return cfg.normalized()


def _clean_aliases(value: Any) -> Dict[str, str]:
    """演员别名映射：原始演员名 -> 标准目录名；清理空白与无效项。"""
    out: Dict[str, str] = {}
    if not isinstance(value, dict):
        return out
    for raw, alias in value.items():
        src = str(raw or "").strip()
        dst = str(alias or "").strip()
        if not src or not dst:
            continue
        out[src] = dst
    return out


DEFAULT_TRANSLATION_PROMPT = (
    "你是专业的影视元数据译者，请把下面的文本翻译为{lang}。\n"
    "要求：\n"
    "1. 译文忠实、自然、通顺，完整保留原文信息与语气，不增删、不总结、不解释。\n"
    "2. 使用简体中文表达，不要照抄日文原文；人名、番号、厂牌名保留原文或通用译名，不生造音译。\n"
    "3. 保留原有段落与换行；片名简洁自然。\n"
    "4. 只输出译文，不要引号、代码块、前后缀或说明。\n"
    "{content}"
)
# 旧版默认提示词（旧配置中若仍是这些默认值则自动迁移到新模板）
LEGACY_TRANSLATION_PROMPTS = (
    "自动识别原文语言，将以下内容翻译为{lang}。只输出最终翻译结果。\n{content}",
    "自动识别原文语言，将以下内容翻译为中文。只输出最终翻译结果。\n{content}",
    # 旧 JSON 字段映射提示词：小模型易把键值对调/漏翻，已改为逐字段纯文本翻译
    "你是专业的影视元数据译者，请把下面 JSON 中各字段翻译为中文。\n"
    "要求：\n"
    "1. 译文自然通顺、符合目标语言表达习惯，完整保留原文信息与语气，不增删、不总结、不解释。\n"
    "2. plot 保留原有段落与换行；title 简洁自然，保留番号与专有名词。\n"
    "3. 人名、番号、厂牌名保留原文或通用译名，不生造音译。\n"
    "4. 只输出 JSON 对象，键名与输入完全一致，不要代码块、前后缀或说明。\n"
    "{content}",
)
TRANSLATION_FIELDS = ("title", "plot", "genre", "tag", "series")
# 本地 JAV & Movie Translator 服务默认地址（API Key 只从 config.json / 设置页读取）
DEFAULT_TRANSLATOR_API_URL = "http://192.168.3.101:8088"
TRANSLATION_SCOPES = ("title_overview", "title")


@dataclass
class TranslationSettings:
    """元数据展示字段翻译设置（默认关闭；不影响演员名、番号与文件名）。"""

    enabled: bool = False
    engine: str = "local"                    # "local"（NLLB）| "llm"（OpenAI 兼容）| "api"（本地翻译 API）
    target_language: str = "zh-CN"
    fields: List[str] = field(default_factory=lambda: ["title", "plot", "genre"])
    prompt: str = DEFAULT_TRANSLATION_PROMPT
    api_url: str = ""                         # LLM 接口地址；engine=api 时默认 DEFAULT_TRANSLATOR_API_URL
    api_key: str = ""                         # LLM/本地翻译 API 的 Key；仅持久化到本机配置，不写日志
    model: str = ""
    model_dir: str = ""
    cache_enabled: bool = True
    # 本地翻译 API 专用选项
    source_language: str = "auto"            # auto（自动识别）/ ja / en
    translate_jav: bool = True               # 日本 JAV 翻译开关
    translate_western: bool = True           # 欧美成人影片翻译开关
    scope: str = "title_overview"            # "title_overview"（标题和简介）| "title"（仅标题）
    force_retranslate: bool = False          # 强制重新翻译（绕过本地与服务端缓存）
    timeout: float = 120.0                   # API 超时（秒），范围 5–600

    def normalized(self) -> "TranslationSettings":
        engine = str(self.engine or "").strip().lower()
        if engine not in ("local", "llm", "api"):
            engine = "local"
        fields = [str(f or "").strip().lower() for f in (self.fields or [])]
        fields = [f for f in TRANSLATION_FIELDS if f in fields]
        if not fields:
            fields = ["title"]
        prompt = str(self.prompt or "").strip()
        # 旧版 JSON 字段映射提示词的 {lang} 可能已被保存为具体语言（如“中文”），按特征一并迁移
        if (not prompt or prompt in {item.strip() for item in LEGACY_TRANSLATION_PROMPTS}
                or "只输出 JSON 对象，键名与输入完全一致" in prompt):
            prompt = DEFAULT_TRANSLATION_PROMPT
        api_url = str(self.api_url or "").strip()
        if engine == "api" and not api_url:
            api_url = DEFAULT_TRANSLATOR_API_URL
        if api_url and engine == "api":
            api_url = api_url.rstrip("/")
        scope = str(self.scope or "").strip().lower()
        if scope not in TRANSLATION_SCOPES:
            scope = "title_overview"
        source_language = str(self.source_language or "auto").strip() or "auto"
        try:
            timeout = float(self.timeout)
        except (TypeError, ValueError):
            timeout = 120.0
        if timeout < 5:
            timeout = 5.0
        elif timeout > 600:
            timeout = 600.0
        return TranslationSettings(
            enabled=bool(self.enabled), engine=engine,
            target_language=str(self.target_language or "zh-CN").strip() or "zh-CN",
            fields=fields,
            prompt=prompt,
            api_url=api_url,
            api_key=str(self.api_key or "").strip(),
            model=str(self.model or "").strip(),
            model_dir=str(self.model_dir or "").strip(),
            cache_enabled=bool(self.cache_enabled),
            source_language=source_language,
            translate_jav=bool(self.translate_jav),
            translate_western=bool(self.translate_western),
            scope=scope,
            force_retranslate=bool(self.force_retranslate),
            timeout=timeout,
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self.normalized())

    @classmethod
    def from_dict(cls, data: Any) -> "TranslationSettings":
        cfg = cls()
        if not isinstance(data, dict):
            return cfg.normalized()
        for key in ("enabled", "cache_enabled", "translate_jav", "translate_western", "force_retranslate"):
            if isinstance(data.get(key), bool):
                setattr(cfg, key, data[key])
        for key in ("engine", "target_language", "prompt", "api_url", "api_key", "model", "model_dir",
                    "source_language", "scope"):
            if isinstance(data.get(key), str):
                setattr(cfg, key, data[key])
        raw_timeout = data.get("timeout")
        if isinstance(raw_timeout, (int, float)) and not isinstance(raw_timeout, bool):
            cfg.timeout = float(raw_timeout)
        elif isinstance(raw_timeout, str):
            try:
                cfg.timeout = float(raw_timeout.strip())
            except ValueError:
                pass
        if isinstance(data.get("fields"), (list, tuple)):
            cfg.fields = [str(f) for f in data["fields"]]
        return cfg.normalized()


@dataclass
class AppConfig:
    """持久化配置：当前数据源、网络设置、资料库设置、缓存设置、各 Provider 参数、演员别名映射。"""

    provider: str = DEFAULT_PROVIDER
    network: NetworkSettings = field(default_factory=NetworkSettings)
    library: LibrarySettings = field(default_factory=LibrarySettings)
    cache: CacheSettings = field(default_factory=CacheSettings)
    provider_options: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    actor_aliases: Dict[str, str] = field(default_factory=dict)
    # v0.8.0 追加（旧 config.json 缺失时使用默认值，不改变旧行为）
    multi: MultiSourceSettings = field(default_factory=MultiSourceSettings)
    backup: BackupSettings = field(default_factory=BackupSettings)
    emby: EmbySettings = field(default_factory=EmbySettings)
    # v1.1 追加（旧 config.json 缺失时使用默认值，不改变旧行为）
    translation: TranslationSettings = field(default_factory=TranslationSettings)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider": self.provider,
            "network": self.network.to_dict(),
            "library": self.library.to_dict(),
            "cache": self.cache.to_dict(),
            "provider_options": self.provider_options,
            "actor_aliases": dict(self.actor_aliases),
            "multi": self.multi.to_dict(),
            "backup": self.backup.to_dict(),
            "emby": self.emby.to_dict(),
            "translation": self.translation.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Any) -> "AppConfig":
        cfg = cls()
        if not isinstance(data, dict):
            return cfg
        if isinstance(data.get("provider"), str) and data["provider"].strip():
            cfg.provider = data["provider"].strip()
        cfg.network = NetworkSettings.from_dict(data.get("network"))
        cfg.library = LibrarySettings.from_dict(data.get("library"))
        cfg.cache = CacheSettings.from_dict(data.get("cache"))
        options = data.get("provider_options")
        if isinstance(options, dict):
            cfg.provider_options = {
                str(key): (value if isinstance(value, dict) else {})
                for key, value in options.items()
            }
        cfg.actor_aliases = _clean_aliases(data.get("actor_aliases"))
        cfg.multi = MultiSourceSettings.from_dict(data.get("multi"))
        cfg.backup = BackupSettings.from_dict(data.get("backup"))
        cfg.emby = EmbySettings.from_dict(data.get("emby"))
        cfg.translation = TranslationSettings.from_dict(data.get("translation"))
        return cfg

    @classmethod
    def load(cls, path) -> "AppConfig":
        """读取配置；文件不存在或损坏时返回默认配置，不影响启动。"""
        try:
            text = Path(path).read_text(encoding="utf-8")
            return cls.from_dict(json.loads(text))
        except (OSError, ValueError):
            return cls()

    def save(self, path) -> bool:
        """原子保存配置。"""
        try:
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(target)
            return True
        except OSError:
            return False


def profile_filename(name: str) -> str:
    """把配置名转换为 configs 目录下的安全文件名（保留可读名称 + 短哈希防重名）。"""
    text = str(name or "").strip()
    safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", text).strip(" .")
    if not safe:
        safe = "profile"
    safe = safe[:48]
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
    return "%s_%s.json" % (safe, digest)


class ConfigProfiles:
    """程序目录下的多套命名配置（每套为完整 AppConfig：目录设置 / 数据源设置等）。

    存储布局（与程序 config.json 同目录）：
      <程序目录>/config.json             当前生效配置的镜像（兼容 CLI / 旧逻辑）
      <程序目录>/configs/profiles.json   {"active": 名称, "profiles": {名称: 文件名}}
      <程序目录>/configs/<名称_hash>.json 各配置方案完整快照

    未创建过配置方案时保持旧行为：只读写 config.json，不创建 configs 目录。
    """

    DEFAULT_NAME = "默认"

    def __init__(self, base_config_file) -> None:
        self.base_file = Path(base_config_file)
        self.dir = self.base_file.parent / "configs"
        self.registry_file = self.dir / "profiles.json"
        self.active = self.DEFAULT_NAME
        self.profiles: Dict[str, str] = {}
        self.initialized = False
        self._load_registry()

    def _load_registry(self) -> None:
        try:
            data = json.loads(self.registry_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        raw = data.get("profiles")
        if not isinstance(raw, dict):
            return
        clean: Dict[str, str] = {}
        for name, filename in raw.items():
            key = str(name or "").strip()
            value = str(filename or "").strip()
            if not key or not value:
                continue
            # 仅接受 configs 目录下的纯文件名，拒绝路径穿越
            if "/" in value or "\\" in value or value in (".", ".."):
                continue
            clean[key] = value
        if not clean:
            return
        self.profiles = clean
        active = str(data.get("active") or self.DEFAULT_NAME).strip()
        self.active = active if active in clean else next(iter(clean))
        self.initialized = True

    def _write_registry(self) -> bool:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            data = {"version": 1, "active": self.active, "profiles": dict(self.profiles)}
            tmp = self.registry_file.with_name(self.registry_file.name + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.registry_file)
            return True
        except OSError:
            return False

    @property
    def names(self) -> List[str]:
        return list(self.profiles.keys())

    def path_for(self, name: str) -> Path:
        filename = self.profiles.get(name, "") or profile_filename(name)
        return self.dir / filename

    def _unique_filename(self, name: str) -> str:
        """生成不与 configs 目录现有文件冲突的方案文件名（避免删除/重命名后同名覆盖）。"""
        base = profile_filename(name)
        if not (self.dir / base).exists():
            return base
        stem = base[:-5] if base.endswith(".json") else base
        index = 2
        while (self.dir / ("%s_%d.json" % (stem, index))).exists():
            index += 1
        return "%s_%d.json" % (stem, index)

    def load_startup(self) -> Tuple[str, AppConfig]:
        """读取上次激活的配置方案；未启用配置方案时回退 config.json。"""
        if self.initialized and self.active in self.profiles:
            path = self.path_for(self.active)
            if path.is_file():
                return self.active, AppConfig.load(path)
        if self.initialized and self.profiles:
            fallback = self.DEFAULT_NAME if self.DEFAULT_NAME in self.profiles else next(iter(self.profiles))
            self.active = fallback
            return fallback, AppConfig.load(self.base_file)
        return self.DEFAULT_NAME, AppConfig.load(self.base_file)

    def load(self, name: str) -> AppConfig:
        return AppConfig.load(self.path_for(str(name or "").strip()))

    def ensure_initialized(self, cfg: AppConfig) -> bool:
        """首次使用配置方案：把当前配置保存为“默认”方案并写入注册表。"""
        if self.initialized and self.profiles:
            return True
        name = self.DEFAULT_NAME
        self.profiles = {name: self._unique_filename(name)}
        self.active = name
        self.initialized = True
        if not cfg.save(self.path_for(name)):
            self.profiles = {}
            self.initialized = False
            return False
        return self._write_registry()

    def save_profile(self, name: str, cfg: AppConfig) -> bool:
        key = str(name or "").strip()
        if not key:
            return False
        if key not in self.profiles:
            self.profiles[key] = self._unique_filename(key)
        self.active = key
        if not cfg.save(self.path_for(key)):
            return False
        return self._write_registry()

    def add(self, name: str, cfg: AppConfig) -> bool:
        """新建配置方案（以当前配置内容保存）。名称已存在时返回 False。"""
        key = str(name or "").strip()
        if not key or key in self.profiles:
            return False
        if not self.initialized and not self.ensure_initialized(cfg):
            return False
        if not self.dir.is_dir():
            try:
                self.dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                return False
        self.profiles[key] = self._unique_filename(key)
        self.active = key
        if not cfg.save(self.path_for(key)):
            self.profiles.pop(key, None)
            self.active = self.DEFAULT_NAME if self.DEFAULT_NAME in self.profiles else next(iter(self.profiles or {}), self.DEFAULT_NAME)
            return False
        return self._write_registry()

    def rename(self, old: str, new: str) -> bool:
        old_key = str(old or "").strip()
        new_key = str(new or "").strip()
        if old_key not in self.profiles or not new_key or new_key in self.profiles:
            return False
        if old_key == new_key:
            return True
        old_filename = self.profiles[old_key]
        new_filename = self._unique_filename(new_key)
        old_path = self.dir / old_filename
        new_path = self.dir / new_filename
        if old_path.is_file():
            try:
                old_path.replace(new_path)
            except OSError:
                return False
        reordered: Dict[str, str] = {}
        for key, value in self.profiles.items():
            if key == old_key:
                reordered[new_key] = new_filename
            else:
                reordered[key] = value
        self.profiles = reordered
        if self.active == old_key:
            self.active = new_key
        return self._write_registry()

    def remove(self, name: str, backup_dir: Any = None) -> bool:
        """删除配置方案：文件移动到 configs/deleted 备份，不删除任何媒体/数据库文件。"""
        key = str(name or "").strip()
        if key not in self.profiles or len(self.profiles) <= 1:
            return False
        filename = self.profiles.pop(key)
        if self.active == key:
            self.active = self.DEFAULT_NAME if self.DEFAULT_NAME in self.profiles else next(iter(self.profiles))
        path = self.dir / filename
        try:
            if path.is_file():
                target_dir = Path(backup_dir) if backup_dir else (self.dir / "deleted")
                target_dir.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                target = target_dir / ("%s_%s" % (stamp, filename))
                path.replace(target)
        except OSError:
            pass
        return self._write_registry()
