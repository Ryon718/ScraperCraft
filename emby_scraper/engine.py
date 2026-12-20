# -*- coding: utf-8 -*-
"""核心刮削引擎（与数据源无关）。

职责：
1. 接收任意 BaseProvider 实例，调用它获取统一 Metadata；
2. 统一规划输出文件名（以元数据标题为前缀，清理非法字符）；
3. 写入 NFO 与 poster / fanart / thumb 三张图片，校验图片有效性；
4. 覆盖保护、原视频不动、异常隔离。

引擎不包含任何具体站点的解析逻辑；更换或新增数据源不需要修改本文件。
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .config import (
    LIBRARY_ASSETS,
    LIBRARY_FANART,
    LIBRARY_NFO,
    LIBRARY_POSTER,
    LIBRARY_THUMB,
)
from .errors import UnsupportedUrlError
from .images import (
    decode_image,
    load_image_file,
    make_thumb,
    make_thumbnail,
    save_jpeg,
    validate_image_bytes,
)
from .models import ImageCandidate, Metadata
from .naming import parse_episode, sanitize_filename
from .nfo import diff_nfo, update_nfo, write_nfo
from .providers.base import (
    BaseProvider,
    call_download_image,
    provider_image_role_aliases,
    provider_image_role_rules,
    provider_optional_image_roles,
)

MAX_BASENAME = 100
MAX_FULL_PATH = 235  # 给 Windows 260 字符路径上限留出余量

Logger = Optional[Callable[[str], None]]


@dataclass
class OutputPlan:
    directory: Path
    base_name: str
    nfo: Path
    poster: Path
    fanart: Path
    thumb: Path

    @property
    def assets(self) -> List[Path]:
        return [self.nfo, self.poster, self.fanart, self.thumb]


@dataclass
class ScrapeResult:
    plan: OutputPlan
    written: List[str] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)
    meta: Optional[Metadata] = None


def plan_outputs(directory, title: str) -> OutputPlan:
    directory = Path(directory)
    base = sanitize_filename(title, max_length=MAX_BASENAME)
    while len(base) > 6 and len(str(directory / (base + "-poster.jpg"))) > MAX_FULL_PATH:
        base = base[:-1].rstrip(" .")
    return OutputPlan(
        directory=directory,
        base_name=base,
        nfo=directory / (base + ".nfo"),
        poster=directory / (base + "-poster.jpg"),
        fanart=directory / (base + "-fanart.jpg"),
        thumb=directory / (base + "-thumb.jpg"),
    )


def existing_assets(plan: OutputPlan) -> List[Path]:
    return [p for p in plan.assets if p.exists()]


def fetch_meta(provider: BaseProvider, subject_id: str) -> Metadata:
    """统一入口：让 Provider 抓取并返回规范化元数据。"""
    meta = provider.fetch_metadata(str(subject_id))
    if meta is None:
        raise ValueError("数据源未返回元数据")
    return meta


def _fetch_first_image(provider: BaseProvider, urls: List[str],
                       log: Callable[[str], None], label: str,
                       role: str = "poster", meta: Optional[Metadata] = None):
    role_rules = provider_image_role_rules(provider, meta)
    referer = str(getattr(meta, "detail_url", "") or "") if meta is not None else ""
    for url in urls:
        if not url:
            continue
        try:
            raw = call_download_image(provider, url, referer=referer)
        except Exception as exc:  # noqa: BLE001
            log("%s下载失败：%s" % (label, exc))
            continue
        checked = validate_image_bytes(raw, role, role_rules=role_rules)
        if not checked.ok:
            log("%s校验未通过（%s），已丢弃" % (label, checked.reason))
            continue
        return checked.image
    return None


def _candidate_urls(candidates: Any) -> List[str]:
    urls: List[str] = []
    for item in candidates or []:
        if isinstance(item, ImageCandidate):
            url = item.url
        elif isinstance(item, dict):
            url = str(item.get("url") or "")
        else:
            url = str(item or "")
        if url and url not in urls:
            urls.append(url)
    return urls


def _copy_alias_file(src: Path, dst: Path) -> bool:
    """角色复用：原子复制的已保存图片文件（同字节、同像素，不缩放/不重编码）。"""
    try:
        if not src.is_file() or src.stat().st_size <= 0:
            return False
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + ".tmp")
        shutil.copyfile(src, tmp)
        tmp.replace(dst)
        return True
    except OSError:
        return False


def write_assets(provider: BaseProvider, meta: Metadata, directory,
                 overwrite: bool = False, log: Logger = None,
                 season: Optional[int] = None,
                 episode: Optional[int] = None,
                 lockdata: bool = True) -> ScrapeResult:
    """写 NFO 与三张图。overwrite=False 时保留已存在的同名文件。

    lockdata=True 时 NFO 写入 <lockdata>true</lockdata>（防 Emby 在线覆盖本地元数据）。
    """
    log = log or (lambda _msg: None)
    title = meta.title or meta.original_title or "未命名"
    plan = plan_outputs(directory, title)
    plan.directory.mkdir(parents=True, exist_ok=True)
    written: List[str] = []
    skipped: List[str] = []
    missing: List[str] = []
    role_aliases = provider_image_role_aliases(provider, meta)
    role_files = {"poster": plan.poster, "fanart": plan.fanart, "thumb": plan.thumb}

    # 1) NFO
    if plan.nfo.exists() and not overwrite:
        skipped.append(str(plan.nfo))
        log("NFO 已存在，保留：%s" % plan.nfo.name)
    elif plan.nfo.exists():
        # 保护人工 NFO（C6）：先记录差异，再按保护模式增量补充，不自动覆盖已有非空字段
        try:
            diff_fields = [d.field for d in diff_nfo(plan.nfo, meta, season=season, episode=episode)
                           if d.changed]
            if diff_fields:
                log("NFO 与当前元数据存在差异（人工内容受保护，不自动覆盖）：%s"
                    % "、".join(diff_fields))
            res = update_nfo(meta, plan.nfo, mode="merge", season=season, episode=episode,
                             lockdata=lockdata)
            if res.get("protected"):
                log("NFO 已有内容受保护：%s" % "、".join(res["protected"]))
            if res.get("updated"):
                written.append(str(plan.nfo))
                log("已增量补充 NFO：%s" % plan.nfo.name)
            else:
                skipped.append(str(plan.nfo))
                log("NFO 已存在且无需补充，保留：%s" % plan.nfo.name)
        except Exception as exc:  # noqa: BLE001 - 更新失败保留原文件
            skipped.append(str(plan.nfo))
            log("NFO 增量更新失败，保留原文件：%s（%s）" % (plan.nfo.name, exc))
    else:
        write_nfo(meta, plan.nfo, season=season, episode=episode, lockdata=lockdata)
        written.append(str(plan.nfo))
        log("已写入 NFO：%s" % plan.nfo.name)

    # 2) 海报 poster
    poster_img = None
    if plan.poster.exists() and not overwrite:
        skipped.append(str(plan.poster))
        log("海报已存在，保留：%s" % plan.poster.name)
        poster_img = load_image_file(plan.poster)
    else:
        poster_img = _fetch_first_image(provider, list(meta.poster_urls or []), log, "海报",
                                        meta=meta)
        if poster_img is not None:
            save_jpeg(poster_img, plan.poster)
            written.append(str(plan.poster))
            log("已保存海报：%s" % plan.poster.name)
        elif plan.poster.exists():
            poster_img = load_image_file(plan.poster)
            skipped.append(str(plan.poster))
        else:
            missing.append(str(plan.poster))
            log("未获取到有效海报，跳过 poster")

    # 3) 背景图 fanart（Provider 可声明与 poster 相同复用；否则只使用横版剧照候选）
    fanart_img = None
    if plan.fanart.exists() and not overwrite:
        skipped.append(str(plan.fanart))
        log("背景图已存在，保留：%s" % plan.fanart.name)
        fanart_img = load_image_file(plan.fanart)
    else:
        alias_src = role_files.get(role_aliases.get("fanart", ""))
        if alias_src is not None:
            if _copy_alias_file(alias_src, plan.fanart):
                fanart_img = load_image_file(plan.fanart)
                written.append(str(plan.fanart))
                log("已保存背景图（与 %s 相同，数据源策略不缩放/不重编码）：%s" % (
                    alias_src.name, plan.fanart.name))
            elif plan.fanart.exists():
                fanart_img = load_image_file(plan.fanart)
                skipped.append(str(plan.fanart))
            else:
                missing.append(str(plan.fanart))
                log("缺少可用于复制背景图的 %s，跳过 fanart" % alias_src.name)
        else:
            fanart_urls = _candidate_urls(meta.fanart_candidates)[:3]
            fanart_img = _fetch_first_image(provider, fanart_urls, log, "背景图", role="fanart",
                                            meta=meta)
            if fanart_img is not None:
                save_jpeg(fanart_img, plan.fanart)
                written.append(str(plan.fanart))
                log("已保存背景图（横版剧照）：%s" % plan.fanart.name)
            elif plan.fanart.exists():
                fanart_img = load_image_file(plan.fanart)
                skipped.append(str(plan.fanart))
            else:
                missing.append(str(plan.fanart))
                log("未找到可用的横版剧照，跳过 fanart（不伪造）")

    # 4) 缩略图 thumb（Provider 可声明与 poster/fanart 相同复用；否则按原规则缩放）
    if plan.thumb.exists() and not overwrite:
        skipped.append(str(plan.thumb))
        log("缩略图已存在，保留：%s" % plan.thumb.name)
    else:
        alias_src = role_files.get(role_aliases.get("thumb", ""))
        if alias_src is not None:
            if _copy_alias_file(alias_src, plan.thumb):
                written.append(str(plan.thumb))
                log("已保存缩略图（与 %s 相同，数据源策略不缩放/不重编码）：%s" % (
                    alias_src.name, plan.thumb.name))
            elif plan.thumb.exists():
                skipped.append(str(plan.thumb))
            else:
                missing.append(str(plan.thumb))
                log("缺少可用于复制缩略图的 %s，跳过 thumb" % alias_src.name)
        else:
            source = fanart_img or poster_img
            if source is not None:
                save_jpeg(make_thumbnail(source, 400), plan.thumb, quality=88)
                written.append(str(plan.thumb))
                log("已生成缩略图：%s" % plan.thumb.name)
            elif plan.thumb.exists():
                skipped.append(str(plan.thumb))
            else:
                missing.append(str(plan.thumb))
                log("缺少可用于生成缩略图的底图，跳过 thumb")

    return ScrapeResult(plan=plan, written=written, skipped=skipped,
                        missing=missing, meta=meta)


@dataclass
class LibraryAssetsResult:
    """资料库标准目录内固定命名资源的写入结果。"""

    written: List[str] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)
    optional_missing: List[str] = field(default_factory=list)
    nfo_error: str = ""
    poster_ok: bool = False
    fanart_ok: bool = False
    thumb_ok: bool = False


def _fetch_landscape_image(provider: BaseProvider, urls: List[str],
                           log: Callable[[str], None], label: str,
                           meta: Optional[Metadata] = None):
    """只接受横版图片（背景图），按真实内容校验，不把无关图片当作 fanart。"""
    role_rules = provider_image_role_rules(provider, meta)
    referer = str(getattr(meta, "detail_url", "") or "") if meta is not None else ""
    for url in urls:
        if not url:
            continue
        try:
            raw = call_download_image(provider, url, referer=referer)
        except Exception as exc:  # noqa: BLE001
            log("%s下载失败：%s" % (label, exc))
            continue
        checked = validate_image_bytes(raw, "fanart", role_rules=role_rules)
        if not checked.ok:
            log("%s校验未通过（%s），已丢弃" % (label, checked.reason))
            continue
        return checked.image
    return None


# 图片角色 -> 资料库固定资源文件名（用于 Provider 级可选角色判断）
_ROLE_LIBRARY_FILES = {
    "poster": LIBRARY_POSTER,
    "fanart": LIBRARY_FANART,
    "thumb": LIBRARY_THUMB,
}


def required_library_assets(provider: Any = None, meta: Optional[Metadata] = None) -> tuple:
    """当前 Provider 入库时必须存在的资源文件；仅在 Provider 声明可选角色时才省略对应文件。

    默认（未声明 optional_image_roles）与历史行为一致：movie.nfo / poster.jpg /
    fanart.jpg / thumb.jpg 全部必需，其他数据源行为不变。
    """
    optional_roles = set(provider_optional_image_roles(provider, meta))
    required = []
    for name in LIBRARY_ASSETS:
        role = next((r for r, fname in _ROLE_LIBRARY_FILES.items() if fname == name), "")
        if role and role in optional_roles:
            continue
        required.append(name)
    return tuple(required)


def write_library_assets(provider: BaseProvider, meta: Metadata, directory,
                         log: Logger = None, season: Optional[int] = None,
                         episode: Optional[int] = None,
                         lockdata: bool = True) -> LibraryAssetsResult:
    """按资料库标准命名写入：movie.nfo / poster.jpg / fanart.jpg / thumb.jpg。

    与 write_assets 的“标题前缀”命名不同，这里写入固定的 Emby 目录资源名。
    必需项缺失记录在 missing 中，由上层决定是否允许整理；Provider 声明为可选的
    图片角色（optional_image_roles）缺失时只记录在 optional_missing，不伪造文件。
    lockdata=True 时 NFO 写入 <lockdata>true</lockdata>（防 Emby 在线覆盖本地元数据）。
    """
    log = log or (lambda _msg: None)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    result = LibraryAssetsResult()
    optional_roles = set(provider_optional_image_roles(provider, meta))
    role_aliases = provider_image_role_aliases(provider, meta)
    poster_path = directory / LIBRARY_POSTER
    fanart_path = directory / LIBRARY_FANART
    thumb_path = directory / LIBRARY_THUMB
    role_files = {"poster": poster_path, "fanart": fanart_path, "thumb": thumb_path}

    # 1) NFO
    nfo_path = directory / LIBRARY_NFO
    try:
        write_nfo(meta, nfo_path, season=season, episode=episode, lockdata=lockdata)
        result.written.append(str(nfo_path))
    except Exception as exc:  # noqa: BLE001
        result.nfo_error = str(exc) or exc.__class__.__name__
        log("NFO 生成失败：%s" % result.nfo_error)

    # 2) 海报 poster.jpg
    poster_img = _fetch_first_image(provider, list(meta.poster_urls or []), log, "海报",
                                    meta=meta)
    if poster_img is not None:
        save_jpeg(poster_img, directory / LIBRARY_POSTER)
        result.written.append(str(directory / LIBRARY_POSTER))
        result.poster_ok = True
    else:
        result.missing.append(LIBRARY_POSTER)
        log("未获取到有效海报（poster.jpg）")

    # 3) 背景图 fanart.jpg（Provider 可声明与 poster 相同复用；否则只用横版剧照候选）
    fanart_img = None
    fanart_alias_src = role_files.get(role_aliases.get("fanart", ""))
    if fanart_alias_src is not None:
        if _copy_alias_file(fanart_alias_src, fanart_path):
            fanart_img = poster_img if fanart_alias_src == poster_path else load_image_file(fanart_path)
            result.written.append(str(fanart_path))
            result.fanart_ok = True
            log("背景图 fanart.jpg 与 %s 相同（数据源策略，不缩放/不重编码）" % fanart_alias_src.name)
        elif "fanart" in optional_roles:
            result.optional_missing.append(LIBRARY_FANART)
        else:
            result.missing.append(LIBRARY_FANART)
            log("缺少可用于复制背景图的 %s（fanart.jpg）" % fanart_alias_src.name)
    else:
        fanart_img = _fetch_landscape_image(
            provider, _candidate_urls(meta.fanart_candidates)[:3], log, "背景图", meta=meta
        )
        if fanart_img is not None:
            save_jpeg(fanart_img, fanart_path)
            result.written.append(str(fanart_path))
            result.fanart_ok = True
        elif "fanart" in optional_roles:
            result.optional_missing.append(LIBRARY_FANART)
            log("该数据源未提供独立背景图，跳过 fanart.jpg（不伪造）")
        else:
            result.missing.append(LIBRARY_FANART)
            log("未找到可用的横版剧照（fanart.jpg，不伪造）")

    # 4) 缩略图 thumb.jpg（Provider 可声明与 poster/fanart 相同复用；否则按原规则生成）
    thumb_alias_src = role_files.get(role_aliases.get("thumb", ""))
    if thumb_alias_src is not None:
        if _copy_alias_file(thumb_alias_src, thumb_path):
            result.written.append(str(thumb_path))
            result.thumb_ok = True
            log("缩略图 thumb.jpg 与 %s 相同（数据源策略，不缩放/不重编码）" % thumb_alias_src.name)
        else:
            result.missing.append(LIBRARY_THUMB)
            log("缺少可用于复制缩略图的 %s（thumb.jpg）" % thumb_alias_src.name)
    else:
        source = fanart_img or poster_img
        if source is not None:
            save_jpeg(make_thumb(source, (400, 225)), thumb_path, quality=88)
            log("已生成缩略图：thumb.jpg（底图：%s，%dx%d）" % (
                "横版剧照" if fanart_img is not None else "海报", source.width, source.height))
            result.written.append(str(thumb_path))
            result.thumb_ok = True
        else:
            result.missing.append(LIBRARY_THUMB)
            log("缺少可用于生成缩略图的底图（thumb.jpg）")

    return result


def library_assets_ok(directory, required=None) -> List[str]:
    """检查标准资源是否完整，返回缺失文件名列表。

    required 为 None 时检查全部标准资源（历史默认）；传入 Provider 级必需列表时
    只检查该列表（如声明 fanart 可选的 Provider 不要求 fanart.jpg）。
    """
    directory = Path(directory)
    names = tuple(required) if required is not None else LIBRARY_ASSETS
    missing: List[str] = []
    for name in names:
        path = directory / name
        try:
            if not path.is_file() or path.stat().st_size <= 0:
                missing.append(name)
        except OSError:
            missing.append(name)
    return missing


def resolve_url(provider: BaseProvider, url: str) -> str:
    """通用 URL Provider 接口：把详情页网址解析为数据源条目 ID。

    数据源不支持时抛出 UnsupportedUrlError（明确提示，不伪造成功）。
    """
    text = str(url or "").strip()
    if not text:
        raise UnsupportedUrlError("请输入影片详情页网址")
    parse = getattr(provider, "parse_url", None)
    if parse is None or not getattr(provider, "supports_direct_url", False):
        raise UnsupportedUrlError(
            "当前数据源（%s）不支持按网址刮削，请改用关键词或番号搜索"
            % (getattr(provider, "display_name", "") or getattr(provider, "key", ""))
        )
    try:
        subject_id = parse(text)
    except Exception:  # noqa: BLE001
        subject_id = None
    if not subject_id:
        raise UnsupportedUrlError(
            "当前数据源（%s）不支持解析该网址：%s"
            % (getattr(provider, "display_name", "") or getattr(provider, "key", ""), text)
        )
    return str(subject_id)


def scrape_subject(provider: BaseProvider, subject_id: str, directory,
                   overwrite: bool = False, log: Logger = None,
                   video_path=None) -> ScrapeResult:
    """完整流程：抓元数据 -> 按标题命名 -> 写入。"""
    meta = fetch_meta(provider, subject_id)
    season = episode = None
    if video_path is not None:
        parsed = parse_episode(Path(video_path).stem)
        if parsed:
            season, episode = parsed
    return write_assets(provider, meta, directory, overwrite=overwrite, log=log,
                        season=season, episode=episode)
