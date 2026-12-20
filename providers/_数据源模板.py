# -*- coding: utf-8 -*-
"""数据源插件模板（文件名以下划线开头，不会被自动加载）。

使用方法：
1. 复制本文件为同目录下的 my_source.py（去掉开头下划线）；
2. 按注释修改 key / display_name / description 以及 search、fetch_metadata、download_image；
3. 重启程序，或在界面“数据源管理”页点击“刷新数据源”。

注意：
- 只能使用绝对导入（from scrapercraft.xxx import ...），不要用相对导入；
- 旧包名兼容：from emby_scraper.xxx import ... 仍然有效（别名指向 scrapercraft，同一模块对象与注册表）；新插件请使用 scrapercraft；
- key 不能与内置数据源重名（内置：douban）；
- 所有方法只负责“取数据并转成统一模型”，NFO、图片落盘、整理移动由核心引擎完成；
- 不要在这里修改原始视频文件或写 NFO/图片，核心引擎会统一处理；
- 可选扩展接口（不实现也能运行）：get_detail / get_images / health_check /
  get_capabilities / download_image_info / close；可选声明 plugin_api = 1；
- 网络请求可使用 scrapercraft.http_client.HttpClient（SSRF 防护、超时、重试、脱敏）；
- 插件与主程序同进程同权限、不是沙箱，只加载可信文件。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

import requests
from requests.adapters import HTTPAdapter

from scrapercraft.models import ImageCandidate, Metadata, SearchResult
from scrapercraft.providers import BaseProvider, register_provider

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# 把下面两个地址改成目标站点的真实接口 / 页面地址
SEARCH_URL = "https://example.com/api/search"
DETAIL_URL = "https://example.com/api/item/{item_id}"
DETAIL_PAGE = "https://example.com/item/{item_id}/"


@register_provider
class MySourceProvider(BaseProvider):
    key = "my_source"                      # 唯一标识，英文小写，改掉它
    display_name = "我的数据源"             # 界面下拉框显示名
    description = "示例数据源模板：请替换为真实站点的搜索与详情解析。"
    supports_direct_url = False            # 若实现 parse_url，再改成 True

    # 可选：声明数据源参数。界面“数据源管理”页会按此自动生成表单并保存到 config.json 的
    # provider_options[key]，再通过 self.options 传给本实例（例如 API Key、Cookie、站点地址）。
    # 支持类型：text / password / textarea / number / bool / choice
    options_schema = [
        {"name": "api_key", "label": "API Key", "type": "password", "default": "",
         "help": "示例参数：站点接口密钥（没有可删除本段）"},
        {"name": "use_cache", "label": "启用结果缓存", "type": "bool", "default": True},
        {"name": "mode", "label": "检索模式", "type": "choice", "choices": ["fast", "full"], "default": "fast"},
        {"name": "timeout_override", "label": "超时秒数（0=使用全局）", "type": "number", "default": 0},
    ]

    def __init__(self, network=None, options=None) -> None:
        super().__init__(network, options)
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/html;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
        })
        if self.network.cookie:
            self.session.headers["Cookie"] = self.network.cookie
        if self.network.proxy:
            self.session.proxies = {"http": self.network.proxy, "https": self.network.proxy}

    # ------------------------------------------------------------------ 网络辅助
    def _get(self, url: str, **kwargs) -> requests.Response:
        kwargs.setdefault("timeout", self.network.timeout)
        # 读取界面里保存的参数示例：api_key = str(self.options.get("api_key") or "")
        resp = self.session.get(url, **kwargs)
        resp.raise_for_status()
        return resp

    # ------------------------------------------------------------------ 1. 搜索
    def search(self, keyword: str, limit: int = 20) -> List[SearchResult]:
        """按关键词搜索，返回统一结构的候选列表（核心引擎不会自动选第一条）。"""
        resp = self._get(SEARCH_URL, params={"q": keyword})
        data = resp.json()  # 如果站点返回 HTML，请改用 BeautifulSoup / 正则解析

        results: List[SearchResult] = []
        for item in (data.get("items") or [])[:limit]:
            item_id = str(item.get("id") or "")
            if not item_id:
                continue
            results.append(SearchResult(
                provider=self.key,
                id=item_id,
                title=str(item.get("title") or "").strip(),
                year=str(item.get("year") or "").strip(),
                sub_title=str(item.get("sub_title") or "").strip(),
                kind_hint=str(item.get("type") or "movie"),
                image=str(item.get("cover") or ""),
                url=DETAIL_PAGE.format(item_id=item_id),
            ))
        return results

    # ------------------------------------------------------------------ 2. 详情元数据
    def fetch_metadata(self, subject_id: str) -> Metadata:
        """抓取单个条目的完整元数据，并转换成统一 Metadata。"""
        resp = self._get(DETAIL_URL.format(item_id=subject_id))
        data: Dict[str, Any] = resp.json()

        # 图片候选：海报竖图放 poster_urls；背景横图放 fanart_candidates（有宽高更好筛选）
        poster = str(data.get("poster") or "")
        fanart = str(data.get("fanart") or "")
        return Metadata(
            provider=self.key,
            id=str(subject_id),
            title=str(data.get("title") or "").strip(),
            original_title=str(data.get("original_title") or "").strip(),
            kind="movie",
            is_tv=bool(data.get("is_tv")),
            year=str(data.get("year") or "").strip(),
            premiered=str(data.get("release_date") or "").strip(),
            plot=str(data.get("plot") or "").strip(),
            genres=[str(x) for x in (data.get("genres") or [])],
            countries=[str(x) for x in (data.get("countries") or [])],
            languages=[str(x) for x in (data.get("languages") or [])],
            runtime=int(data.get("runtime") or 0) or 0,
            rating=float(data.get("rating") or 0) or 0.0,
            directors=[str(x) for x in (data.get("directors") or [])],
            actors=[str(x) for x in (data.get("actors") or [])],  # 顺序即元数据顺序，第一位用于演员目录
            aka=[str(x) for x in (data.get("aka") or [])],
            tags=[str(x) for x in (data.get("tags") or [])],
            poster_urls=[poster] if poster else [],
            fanart_candidates=(
                [ImageCandidate(url=fanart, width=int(data.get("fanart_width") or 0),
                                height=int(data.get("fanart_height") or 0))]
                if fanart else []
            ),
            detail_url=DETAIL_PAGE.format(item_id=subject_id),
        )

    # ------------------------------------------------------------------ 3. 图片下载
    def download_image(self, url: str) -> bytes:
        """返回图片原始字节；核心引擎会校验图片有效性并统一落盘。"""
        headers = {"Referer": "https://example.com/", "Accept": "image/*,*/*;q=0.8"}
        resp = self._get(url, headers=headers, timeout=self.network.timeout)
        return resp.content

    # ------------------------------------------------------------------ 4. 按网址刮削（可选）
    def parse_url(self, url: str) -> Optional[str]:
        """从详情页 URL 中解析条目 ID；无法解析返回 None，绝不伪造成功。

        例如：https://example.com/item/12345/ -> "12345"
        实现后请同时把类属性 supports_direct_url 设为 True。
        """
        m = re.match(r"^https?://example\.com/item/([A-Za-z0-9_-]+)/?", str(url or "").strip())
        return m.group(1) if m else None
