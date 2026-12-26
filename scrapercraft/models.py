# -*- coding: utf-8 -*-
"""统一数据模型。

所有数据源（Provider）把各自接口返回的原始数据转换成这里的
SearchResult / ImageCandidate / Metadata，再交给核心刮削引擎。
引擎、NFO 生成、图片管理只依赖这些字段，不感知具体来源。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class SearchResult:
    """搜索结果候选项（用于人工选择）。"""

    provider: str
    id: str
    title: str
    year: str = ""
    sub_title: str = ""
    kind_hint: str = ""      # "movie" | "tv" | ""
    episode: str = ""         # 搜索结果中附带的集数信息（若有）
    image: str = ""           # 封面缩略图 URL
    url: str = ""             # 详情页地址
    # v0.8.0 追加（带默认值，旧构造 / 旧缓存兼容）
    score: float = 0.0        # 数据源相关度 / 匹配置信分（越大越靠前）
    provider_display: str = ""  # 数据源显示名（界面展示用）
    extra: Dict[str, Any] = field(default_factory=dict)  # 数据源扩展字段（原样传递）

    @property
    def kind_label(self) -> str:
        if self.kind_hint == "tv" or self.episode:
            return "剧集"
        return "电影"


@dataclass
class ImageCandidate:
    """候选图片（如横版剧照），用于 fanart。"""

    url: str
    width: int = 0
    height: int = 0
    description: str = ""


@dataclass
class Metadata:
    """统一元数据字段结构（Emby NFO 的唯一输入）。"""

    provider: str
    id: str
    title: str
    original_title: str = ""
    kind: str = "movie"               # "movie" | "tv"
    is_tv: bool = False
    year: str = ""
    premiered: str = ""
    plot: str = ""
    genres: List[str] = field(default_factory=list)
    countries: List[str] = field(default_factory=list)
    languages: List[str] = field(default_factory=list)
    runtime: int = 0                   # 分钟
    rating: Optional[float] = None     # 0-10
    directors: List[str] = field(default_factory=list)
    actors: List[str] = field(default_factory=list)
    aka: List[str] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)
    poster_urls: List[str] = field(default_factory=list)
    fanart_candidates: List[ImageCandidate] = field(default_factory=list)
    detail_url: str = ""
    episodes_count: int = 0
    extra: Dict[str, Any] = field(default_factory=dict)  # 数据源扩展字段，不参与通用 NFO 输出
    # v0.8.0 追加（带默认值，旧构造 / 旧缓存兼容）
    number: str = ""                                        # 番号 / 编号
    studio: str = ""                                        # 片商 / 制作公司
    publisher: str = ""                                     # 发行商
    series: str = ""                                        # 系列
    external_ids: List[Dict[str, str]] = field(default_factory=list)  # [{"provider","id","url"}]
    image_meta: Dict[str, Any] = field(default_factory=dict)  # 候选图片尺寸/来源等扩展信息
    # 本地翻译 API：中文译文独立保存，原始 title / original_title / plot 永不被译文覆盖。
    # title_original 复用 original_title（回退 title），overview_original 复用 plot，见下方属性。
    title_cn: str = ""
    overview_cn: str = ""
    actor_protect_terms: List[str] = field(default_factory=list)  # 演员原始名 + 同组别名保护词

    @property
    def title_original(self) -> str:
        """原始标题（复用现有 original_title 字段，缺失时回退 title）。"""
        return (self.original_title or self.title or "").strip()

    @property
    def overview_original(self) -> str:
        """原始简介（复用现有 plot 字段；API 翻译不覆盖 plot）。"""
        return self.plot or ""

    def display_title(self) -> str:
        return (self.title or self.original_title or "未命名").strip()


@dataclass
class ImageDownload:
    """图片下载结果（v0.8.0：包含真实 HTTP 状态与 Content-Type，供 v0.9 图片校验使用）。"""

    status: int = 0
    content_type: str = ""
    data: bytes = b""
    url: str = ""
    final_url: str = ""
