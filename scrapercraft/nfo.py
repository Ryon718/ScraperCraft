# -*- coding: utf-8 -*-
"""生成 Emby / Kodi 兼容的 NFO 元数据文件。

输入统一为 models.Metadata，不依赖任何具体数据源。
"""

from __future__ import annotations

import copy
import hashlib
import os
import re
import shutil
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import nfo_filters
from .config import VIDEO_EXTS
from .models import ImageCandidate, Metadata
from .title_prefix import compose_emby_titles


def _sub(parent: ET.Element, tag: str, text: Any) -> Optional[ET.Element]:
    if text is None:
        return None
    value = str(text).strip()
    if not value:
        return None
    el = ET.SubElement(parent, tag)
    el.text = value
    return el


def nfo_root_tag(meta: Metadata, season: Optional[int] = None,
                 episode: Optional[int] = None) -> str:
    if not (meta.is_tv or meta.kind == "tv"):
        return "movie"
    return "episodedetails" if episode is not None else "tvshow"


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def build_nfo(meta: Metadata, season: Optional[int] = None,
              episode: Optional[int] = None,
              root_tag: Optional[str] = None,
              lockdata: bool = True,
              dateadded: Optional[str] = None,
              preserved_elements: Optional[List[ET.Element]] = None) -> ET.Element:
    """把统一元数据映射为 Emby NFO 元素树。

    - lockdata=True 写入 <lockdata>true</lockdata>：Emby 读取后会锁定该影片元数据，
      不再用在线数据源（TMDB 等）覆盖本地抓取的标题、简介、海报等；
    - dateadded：加入媒体库时间（默认当前时间）；
    - <actor> 按元数据原始顺序写入 <order>（从 0 开始），Emby/Kodi 据此排序演员；
    - <set>：当 meta.extra["set"] 提供合集名（字符串或 {"name", "overview"}）时写入。
    - 手动编辑（extra["manual"]=True）时额外写入封面/背景图/预告片/想看人数等扩展字段。
    """
    tag = root_tag or nfo_root_tag(meta, season, episode)
    root = ET.Element(tag)
    extra = meta.extra if isinstance(meta.extra, dict) else {}

    title_cn = str(getattr(meta, "title_cn", "") or "").strip()
    overview_cn = str(getattr(meta, "overview_cn", "") or "").strip()
    # 原始标题：API 翻译模式保留 meta.title / original_title 为原文，中文标题只来自 title_cn；
    # 旧 NLLB/LLM 模式无 title_cn，行为与历史版本完全一致（title 已为译文）。
    raw_title = (meta.title or meta.original_title or "").strip()
    raw_original = (meta.original_title or meta.title or meta.original_title or raw_title).strip()
    display_title = title_cn or raw_title
    # Emby 标题统一编号前缀（JAV 标准番号 / 欧美 IMDb ID 或稳定作品 ID）：
    # title=编号+中文标题、originaltitle 保留原始标题、sorttitle 优先用编号；
    # 手动编辑 NFO 保持用户填写原样；无可靠编号时保留原标题。
    title, originaltitle, sorttitle = compose_emby_titles(
        meta, display_title, raw_original, manual=bool(extra.get("manual")),
    )
    _sub(root, "title", title)
    _sub(root, "originaltitle", originaltitle)
    _sub(root, "sorttitle", sorttitle)
    _sub(root, "num", meta.number)
    _sub(root, "dateadded", dateadded or _now_text())

    if tag in ("episodedetails", "tvshow"):
        _sub(root, "showtitle", title)
        if season is not None and episode is not None:
            _sub(root, "season", season)
            _sub(root, "episode", episode)

    rating = meta.rating
    if rating not in (None, "", 0, "0"):
        try:
            value = float(rating)
            if value > 0:
                _sub(root, "rating", round(value, 1))
        except (TypeError, ValueError):
            _sub(root, "rating", rating)

    _sub(root, "year", meta.year)
    if meta.premiered:
        _sub(root, "premiered", meta.premiered)
        _sub(root, "releasedate", meta.premiered)

    original_plot = meta.plot or ""
    # 简介 / 短简介：plot 始终保留完整剧情（翻译 API 模式下用完整中文译文，否则原文），
    # 绝不因 outline 被截断。outline 只在存在独立短简介数据（手动编辑或显式 extra["outline"]）
    # 时输出；不再自动复制原始简介或从 plot 截取，避免英文原文/截断文本被当成中文 outline。
    # outline 放在 plot 之前：Jellyfin 不解析 outline，Emby 若映射也为后出现的 plot 覆盖。
    _sub(root, "outline", extra.get("outline"))
    _sub(root, "plot", overview_cn or original_plot)
    if meta.runtime:
        _sub(root, "runtime", meta.runtime)

    for g in meta.genres or []:
        _sub(root, "genre", g)
    for c in meta.countries or []:
        _sub(root, "country", c)
    if meta.languages:
        _sub(root, "language", meta.languages[0])
    _sub(root, "studio", meta.studio)
    _sub(root, "publisher", meta.publisher)
    for d in meta.directors or []:
        _sub(root, "director", d)
    order = 0
    for actor in meta.actors or []:
        name = str(actor or "").strip()
        if not name:
            continue
        el = ET.SubElement(root, "actor")
        _sub(el, "name", name)
        _sub(el, "type", "Actor")
        _sub(el, "order", order)
        order += 1

    tags = []
    for t in list(meta.tags or []) + list(meta.aka or []):
        t = str(t or "").strip()
        if t and t not in tags:
            tags.append(t)
    for t in tags[:20]:
        _sub(root, "tag", t)

    ext_entries = []
    raw_ext = meta.external_ids
    if isinstance(raw_ext, dict):
        ext_items = [(str(k), v) for k, v in raw_ext.items()]
    elif isinstance(raw_ext, (list, tuple)):
        ext_items = []
        for item in raw_ext:
            ext_items.append((str(item.get("provider") or "") if isinstance(item, dict) else "", item))
    else:
        ext_items = []
    seen_uid = set()
    for key, item in ext_items:
        if isinstance(item, dict):
            prov = str(item.get("provider") or key or "").strip()
            eid = str(item.get("id") or item.get("external_id") or "").strip()
        else:
            prov, eid = key.strip(), str(item or "").strip()
        if prov and eid and (prov, eid) not in seen_uid:
            seen_uid.add((prov, eid))
            ext_entries.append((prov, eid))
    if ext_entries:
        primary_idx = 0
        for idx, (prov, eid) in enumerate(ext_entries):
            if prov == str(meta.provider or "") and eid == str(meta.id or ""):
                primary_idx = idx
                break
        for idx, (prov, eid) in enumerate(ext_entries):
            uid = ET.SubElement(root, "uniqueid", {
                "type": prov,
                "default": "true" if idx == primary_idx else "false",
            })
            uid.text = eid
    elif meta.id:
        uid = ET.SubElement(root, "uniqueid", {
            "type": meta.provider or "unknown",
            "default": "true",
        })
        uid.text = str(meta.id)
    _sub(root, "website", meta.detail_url)

    collection = extra.get("set")
    # 系列统一写标准电影集合 <set>；没有 extra 覆盖时用统一元数据的 series 字段
    if isinstance(collection, dict) and not str(collection.get("name") or "").strip():
        collection = ""
    if not collection and str(meta.series or "").strip():
        collection = str(meta.series).strip()
    if isinstance(collection, str) and collection.strip():
        set_el = ET.SubElement(root, "set")
        _sub(set_el, "name", collection)
    elif isinstance(collection, dict) and str(collection.get("name") or "").strip():
        set_el = ET.SubElement(root, "set")
        _sub(set_el, "name", collection.get("name"))
        _sub(set_el, "overview", collection.get("overview"))

    # 手动编辑模式：写入截图表单中的图片/预告片/想看人数等扩展字段（自动刮削输出保持原样）
    if extra.get("manual"):
        poster = next((str(u).strip() for u in (meta.poster_urls or []) if str(u).strip()), "")
        if poster:
            thumb = ET.SubElement(root, "thumb", {"aspect": "poster"})
            thumb.text = poster
        fanart_url = ""
        for item in meta.fanart_candidates or []:
            url = item.get("url", "") if isinstance(item, dict) else getattr(item, "url", "")
            if str(url).strip():
                fanart_url = str(url).strip()
                break
        if fanart_url:
            fanart_el = ET.SubElement(root, "fanart")
            ft = ET.SubElement(fanart_el, "thumb")
            ft.text = fanart_url
        trailer = str(extra.get("trailer") or "").strip()
        if trailer:
            _sub(root, "trailer", trailer)
        want = str(extra.get("want_count") or "").strip()
        if want:
            _sub(root, "want_count", want)

    # 手动编辑时保留原 NFO 中不属于本函数的节点（如 streamdetails），避免保存丢字段
    for element in preserved_elements or []:
        try:
            root.append(copy.deepcopy(element))
        except Exception:  # noqa: BLE001 - 单个异常节点不影响主体写出
            continue

    if lockdata:
        _sub(root, "lockdata", "true")
    return root


def build_nfo_bytes(meta: Metadata, season: Optional[int] = None,
                    episode: Optional[int] = None,
                    root_tag: Optional[str] = None,
                    lockdata: bool = True,
                    dateadded: Optional[str] = None,
                    preserved_elements: Optional[List[ET.Element]] = None) -> bytes:
    root = build_nfo(meta, season=season, episode=episode, root_tag=root_tag,
                     lockdata=lockdata, dateadded=dateadded,
                     preserved_elements=preserved_elements)
    try:
        ET.indent(root, space="  ")
    except AttributeError:  # Python < 3.9
        pass
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def write_nfo(meta: Metadata, path, season: Optional[int] = None,
              episode: Optional[int] = None,
              root_tag: Optional[str] = None,
              lockdata: bool = True,
              dateadded: Optional[str] = None,
              preserved_elements: Optional[List[ET.Element]] = None) -> Path:
    """原子写入 NFO（先写 .tmp 再替换，避免写一半损坏）。"""
    path = Path(path)
    if path.suffix.lower() in VIDEO_EXTS:
        raise ValueError("拒绝写入视频文件扩展名：%s" % path.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = build_nfo_bytes(meta, season=season, episode=episode, root_tag=root_tag,
                           lockdata=lockdata, dateadded=dateadded,
                           preserved_elements=preserved_elements)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)
    return path


# ====================================================================== v0.9.0：解析 / 差异 / 增量更新
from dataclasses import dataclass as _dataclass, field as _field
from typing import Dict as _Dict, List as _List


@_dataclass
class FieldDiff:
    field: str
    existing: Any = None
    new: Any = None
    changed: bool = False


def _text_of(root: ET.Element, tag: str) -> str:
    el = root.find(tag)
    return "" if el is None or el.text is None else str(el.text).strip()


def _list_of(root: ET.Element, tag: str) -> _List[str]:
    return [str(el.text or "").strip() for el in root.findall(tag) if str(el.text or "").strip()]


def _element_to_dict(root: ET.Element) -> _Dict[str, Any]:
    actors = []
    for el in root.findall("actor"):
        actors.append({
            "name": _text_of(el, "name"),
            "order": int(el.findtext("order") or 0) if str(el.findtext("order") or "").strip().isdigit() else 0,
            "type": _text_of(el, "type"),
        })
    actors.sort(key=lambda a: (a["order"], a["name"]))
    uniqueids = []
    for el in root.findall("uniqueid"):
        uniqueids.append({
            "type": str(el.attrib.get("type") or ""),
            "id": str(el.text or "").strip(),
            "default": str(el.attrib.get("default") or "").lower() == "true",
        })
    set_el = root.find("set")
    set_name = _text_of(set_el, "name") if set_el is not None else ""
    set_overview = _text_of(set_el, "overview") if set_el is not None else ""
    fanart_el = root.find("fanart")
    fanart_url = _text_of(fanart_el, "thumb") if fanart_el is not None else ""
    return {
        "root": str(root.tag),
        "title": _text_of(root, "title"),
        "originaltitle": _text_of(root, "originaltitle"),
        "sorttitle": _text_of(root, "sorttitle"),
        "num": _text_of(root, "num"),
        "plot": _text_of(root, "plot"),
        "outline": _text_of(root, "outline"),
        "year": _text_of(root, "year"),
        "premiered": _text_of(root, "premiered"),
        "releasedate": _text_of(root, "releasedate"),
        "runtime": _text_of(root, "runtime"),
        "rating": _text_of(root, "rating"),
        "lockdata": _text_of(root, "lockdata").lower(),
        "dateadded": _text_of(root, "dateadded"),
        "website": _text_of(root, "website"),
        "genres": _list_of(root, "genre"),
        "countries": _list_of(root, "country"),
        "directors": _list_of(root, "director"),
        "tags": _list_of(root, "tag"),
        "actors": [a["name"] for a in actors],
        "actor_orders": [a["order"] for a in actors],
        "uniqueids": uniqueids,
        "set": set_name,
        "set_overview": set_overview,
        "series": _text_of(root, "series") or set_name,
        "studio": _text_of(root, "studio"),
        "publisher": _text_of(root, "publisher"),
        "want_count": _text_of(root, "want_count"),
        "trailer": _text_of(root, "trailer"),
        "poster_url": _text_of(root, "thumb"),
        "fanart_url": fanart_url,
        "season": _text_of(root, "season"),
        "episode": _text_of(root, "episode"),
    }


def parse_nfo(source: Any) -> _Dict[str, Any]:
    """解析 NFO 文件路径或 XML 文本，返回字段字典（不含未知自定义标签）。"""
    if isinstance(source, ET.Element):
        return _element_to_dict(source)
    text = str(source or "")
    if os.path.isfile(text):
        tree = ET.parse(text)
        return _element_to_dict(tree.getroot())
    root = ET.fromstring(text.encode("utf-8") if isinstance(text, str) else text)
    return _element_to_dict(root)


def _diff_dicts(existing: _Dict[str, Any], new: _Dict[str, Any]) -> _List[FieldDiff]:
    fields = ("title", "originaltitle", "plot", "year", "premiered", "runtime", "rating",
              "lockdata", "dateadded", "website", "genres", "countries", "directors", "tags",
              "actors", "uniqueids", "set", "set_overview", "season", "episode")
    diffs: _List[FieldDiff] = []
    for fld in fields:
        old_val = existing.get(fld)
        new_val = new.get(fld)
        if fld == "actors":
            same = list(old_val or []) == list(new_val or [])
        elif fld == "uniqueids":
            old_u = [(u.get("type"), u.get("id")) for u in (old_val or [])]
            new_u = [(u.get("type"), u.get("id")) for u in (new_val or [])]
            same = old_u == new_u
        else:
            same = (old_val or "") == (new_val or "")
        diffs.append(FieldDiff(field=fld, existing=old_val, new=new_val, changed=not same))
    return diffs


def diff_nfo(existing: Any, meta: Metadata, season: Optional[int] = None,
             episode: Optional[int] = None) -> _List[FieldDiff]:
    """对比已有 NFO（路径/文本/字典）与按当前元数据生成的结果。"""
    fresh = _element_to_dict(build_nfo(meta, season=season, episode=episode))
    if isinstance(existing, dict):
        old = existing
    elif isinstance(existing, ET.Element):
        old = parse_nfo(existing)
    elif existing:
        try:
            old = parse_nfo(existing)
        except Exception:  # noqa: BLE001
            old = {}
    else:
        old = {}
    return _diff_dicts(old, fresh)


# 旧版自动生成标题的异常前缀（ThePornDB 作品 UUID 被误当作编号前缀）
_LEGACY_UUID_TITLE_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?:\s+|$)", re.I)
# 可用于标题编号修复的番号形态（必须含数字，排除纯中文/纯文字）
_REPAIRABLE_NUM_RE = re.compile(r"^(?=.*\d)[A-Za-z0-9][A-Za-z0-9._-]{2,63}$")


def _legacy_title_repairable(old_title: Any, old_sorttitle: Any,
                             fresh_title: Any, fresh_sorttitle: Any) -> bool:
    """旧 NFO 的 title/sorttitle 是否可明确判定为旧版自动生成且缺少正确番号。

    仅接受两种低风险形态，不碰人工改写的标题：
    1) 旧标题 = UUID 内部主键前缀 + 当前无前缀标题；
    2) 旧标题 = 当前无前缀标题，且 sorttitle 为空或等于该无前缀标题。
    """
    code = str(fresh_sorttitle or "").strip()
    fresh = str(fresh_title or "").strip()
    old = str(old_title or "").strip()
    if not code or not old or not fresh or old == fresh:
        return False
    prefix = code + " "
    if not fresh.startswith(prefix):
        return False
    base = fresh[len(prefix):].strip()
    old_sort = str(old_sorttitle or "").strip()
    match = _LEGACY_UUID_TITLE_RE.match(old)
    if match:
        rest = old[match.end():].strip()
        if rest == base:
            return True
    if base and old == base and old_sort in ("", base):
        return True
    return False


def _repair_title_with_number(title: Any, number: Any) -> str:
    """把旧标题修复为 `番号 + 空格 + 原题`（去 UUID 前缀、去重复番号、保留番号大小写）。"""
    text = str(title or "").strip()
    num = str(number or "").strip()
    if not num:
        return text
    match = _LEGACY_UUID_TITLE_RE.match(text)
    if match:
        text = text[match.end():].strip()
    if not text or text == num:
        return num
    if text.casefold().startswith(num.casefold() + " "):
        rest = text[len(num):].strip()
        return ("%s %s" % (num, rest)).strip() if rest else num
    return "%s %s" % (num, text)


def _repair_sorttitle_with_number(old_sort: Any, old_title: Any,
                                  new_title: Any, number: Any) -> str:
    sort = str(old_sort or "").strip()
    if not sort:
        return number
    if _LEGACY_UUID_TITLE_RE.match(sort):
        return number
    if sort.casefold() == str(number or "").strip().casefold():
        return number
    if sort in (str(old_title or "").strip(), str(new_title or "").strip()):
        return number
    return sort


def repair_legacy_nfo_titles(directory: Any, *, recursive: bool = True,
                             backup: bool = True) -> _Dict[str, Any]:
    """批量修复旧版自动生成的 NFO 标题番号前缀（只改 title / sorttitle）。

    - 仅处理 .nfo 且 `num` 为可用编号（含数字的字母数字编号，如 Vixen.26.12.18、
      AnalIntroductions.26.10.26、CARIB-112626-001）；无 num / 中文 num 跳过；
    - title：去掉旧 UUID 前缀，确保以 `num + 空格` 开头（已带相同番号不重复，保留 num 大小写）；
    - sorttitle：为空、等于旧标题、为 UUID 或等于新标题时设为 num；其它自定义 sorttitle 保留；
    - 其余节点（uniqueid/website/outline/streamdetails/actor 等）原样保留；原子写入；
    - 修改前通过 `_save_nfo_backup` 备份到 data/nfo_backups（不在影片目录产生 .bak）；
    - 重复执行不产生变化；返回 changed / unchanged / skipped / backups 清单。
    """
    base_path = Path(directory)
    if not base_path.is_dir():
        raise NotADirectoryError("目录不存在：%s" % base_path)
    files = sorted(base_path.rglob("*.nfo") if recursive else base_path.glob("*.nfo"))
    out: Dict[str, Any] = {"checked": len(files), "changed": [], "unchanged": [],
                           "skipped": [], "backups": []}
    for path in files:
        try:
            tree = ET.parse(path)
            root = tree.getroot()
        except Exception:  # noqa: BLE001 - 损坏 / 非 XML 文件跳过
            out["skipped"].append(str(path))
            continue
        number = _text_of(root, "num").strip()
        title_el = root.find("title")
        if title_el is None or not number or not _REPAIRABLE_NUM_RE.match(number):
            out["skipped"].append(str(path))
            continue
        old_title = str(title_el.text or "").strip()
        new_title = _repair_title_with_number(old_title, number)
        sort_el = root.find("sorttitle")
        old_sort = str(sort_el.text or "").strip() if sort_el is not None else ""
        new_sort = _repair_sorttitle_with_number(old_sort, old_title, new_title, number)
        title_same = new_title == old_title
        sort_same = sort_el is not None and new_sort == old_sort
        if title_same and sort_same:
            out["unchanged"].append(str(path))
            continue
        if backup:
            saved = _save_nfo_backup(path)
            if saved:
                out["backups"].append(saved)
        title_el.text = new_title
        if sort_el is None:
            sort_el = ET.Element("sorttitle")
            sort_el.text = new_sort
            root.insert(list(root).index(title_el) + 1, sort_el)
        else:
            sort_el.text = new_sort
        try:
            ET.indent(root, space="  ")
        except AttributeError:  # Python < 3.9
            pass
        data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
        out["changed"].append(str(path))
    return out


def update_nfo(meta: Metadata, path: Any, mode: str = "merge",
               protect_fields: Optional[_List[str]] = None,
               overwrite_fields: Optional[_List[str]] = None,
               season: Optional[int] = None,
               episode: Optional[int] = None,
               root_tag: Optional[str] = None,
               lockdata: bool = True,
               dateadded: Optional[str] = None) -> _Dict[str, Any]:
    """增量更新已有 NFO：

    - ``mode="merge"``（默认）：只补充缺失字段，不覆盖任何已有非空值（保护人工编辑内容）；
    - 仅 ``overwrite_fields`` 中列出的字段且不在 ``protect_fields`` 中时才允许覆盖已有值；
    - 写入始终使用 .tmp + os.replace 原子替换；返回 {"updated", "changed", "protected"}。
    """
    path = Path(path)
    if path.suffix.lower() in VIDEO_EXTS:
        raise ValueError("拒绝写入视频文件扩展名：%s" % path.name)
    protect = {str(x).strip().lower() for x in (protect_fields or []) if str(x).strip()}
    overwrite = {str(x).strip().lower() for x in (overwrite_fields or []) if str(x).strip()}
    if mode not in ("merge", "update"):
        mode = "merge"
    fresh = build_nfo(meta, season=season, episode=episode, root_tag=root_tag,
                      lockdata=lockdata, dateadded=dateadded)
    if not path.is_file() or path.stat().st_size == 0:
        write_nfo(meta, path, season=season, episode=episode, root_tag=root_tag,
                  lockdata=lockdata, dateadded=dateadded)
        return {"updated": True, "changed": ["(new_file)"], "protected": []}
    try:
        tree = ET.parse(path)
        root = tree.getroot()
    except Exception:  # noqa: BLE001 - 损坏 NFO 不直接覆盖（保守保留原文件，改为不写入）
        return {"updated": False, "changed": [], "protected": ["corrupt_nfo"], "error": "现有 NFO 不是合法 XML"}

    # 旧版自动生成 NFO 的标题番号修复：仅当旧标题可明确判定为自动产物的异常前缀
    # （UUID 内部主键前缀，或完全等于当前无前缀标题且 sorttitle 也不含编号）时，
    # 在 merge 模式下也把 title / sorttitle 改成带番号的新值；人工改写的标题仍受保护。
    old_title_el = root.find("title")
    old_sort_el = root.find("sorttitle")
    legacy_title_fix = _legacy_title_repairable(
        old_title_el.text if old_title_el is not None else "",
        old_sort_el.text if old_sort_el is not None else "",
        fresh.findtext("title") or "",
        fresh.findtext("sorttitle") or "",
    )

    changed: _List[str] = []
    protected: _List[str] = []

    def can_overwrite(tag: str) -> bool:
        return mode == "update" and tag in overwrite and tag not in protect

    scalar_tags = ("title", "originaltitle", "sorttitle", "num", "plot", "outline", "year",
                   "premiered", "releasedate", "runtime", "rating", "studio", "publisher",
                   "showtitle", "season", "episode", "dateadded", "website")
    for tag in scalar_tags:
        fresh_el = fresh.find(tag)
        if fresh_el is None or fresh_el.text is None or not str(fresh_el.text).strip():
            continue
        fresh_text = str(fresh_el.text).strip()
        cur = root.find(tag)
        if cur is None or not str(cur.text or "").strip():
            if cur is None:
                el = ET.SubElement(root, tag)
            else:
                el = cur
            el.text = fresh_text
            changed.append(tag)
        elif str(cur.text).strip() != fresh_text:
            if tag == "title" and legacy_title_fix:
                cur.text = fresh_text
                changed.append(tag)
            elif tag == "sorttitle" and legacy_title_fix:
                cur.text = fresh_text
                changed.append(tag)
            elif can_overwrite(tag):
                cur.text = fresh_text
                changed.append(tag)
            else:
                protected.append(tag)

    repeated = ("genre", "country", "language", "director", "tag", "actor", "uniqueid")
    for tag in repeated:
        fresh_els = fresh.findall(tag)
        if not fresh_els:
            continue
        existing = root.findall(tag)
        if not existing:
            for el in fresh_els:
                root.append(el)
            changed.append(tag)
            continue
        # 已有内容：默认保留（人工编辑保护）；仅在允许覆盖时替换
        existing_proj = [ET.tostring(el, encoding="unicode").strip() for el in existing]
        fresh_proj = [ET.tostring(el, encoding="unicode").strip() for el in fresh_els]
        if existing_proj == fresh_proj:
            continue
        if can_overwrite(tag):
            for el in existing:
                root.remove(el)
            for el in fresh_els:
                root.append(el)
            changed.append(tag)
        else:
            protected.append(tag)

    set_fresh = fresh.find("set")
    if set_fresh is not None:
        cur_set = root.find("set")
        if cur_set is None:
            root.append(set_fresh)
            changed.append("set")
        elif ET.tostring(cur_set, encoding="unicode").strip() != ET.tostring(set_fresh, encoding="unicode").strip():
            if can_overwrite("set"):
                root.remove(cur_set)
                root.append(set_fresh)
                changed.append("set")
            else:
                protected.append("set")

    if fresh.find("lockdata") is not None and root.find("lockdata") is None:
        root.append(fresh.find("lockdata"))
        changed.append("lockdata")

    result = {"updated": bool(changed), "changed": changed, "protected": protected}
    if changed:
        try:
            ET.indent(root, space="  ")
        except AttributeError:
            pass
        data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    return result


# ====================================================================== 技术信息回填（v1.1.0，方案 B）
# 探测发生在 NFO 写入之后，因此以纯增量方式把 ffprobe 结果回填到已写好的 NFO。
# 只操作 <streamdetails> 节点，不触碰任何其它字段（人工编辑内容绝对安全）。
# Kodi / Emby 标准结构：
#   <streamdetails>
#     <video><codec>h264</codec><width>..</width><height>..</height>
#            <durationinseconds>..</durationinseconds></video>
#     <audio><codec>aac</codec><channels>..</channels></audio>
#   </streamdetails>

def build_streamdetails(result: Any) -> Optional[ET.Element]:
    """把 ffprobe 探测结果构造成 <streamdetails> 元素；无有效数据时返回 None。"""
    if result is None or not getattr(result, "ok", False):
        return None
    width = int(getattr(result, "width", 0) or 0)
    height = int(getattr(result, "height", 0) or 0)
    duration = float(getattr(result, "duration", 0.0) or 0.0)
    vcodec = str(getattr(result, "video_codec", "") or "").strip()
    acodec = str(getattr(result, "audio_codec", "") or "").strip()
    if not (width or height or vcodec or acodec or duration):
        return None
    root = ET.Element("streamdetails")
    video = ET.SubElement(root, "video")
    if vcodec:
        _sub(video, "codec", vcodec)
    if width:
        _sub(video, "width", width)
    if height:
        _sub(video, "height", height)
    if duration > 0:
        _sub(video, "durationinseconds", int(round(duration)))
    audio = ET.SubElement(root, "audio")
    if acodec:
        _sub(audio, "codec", acodec)
    # 声道数从 raw.streams 里取（可选，取不到就不写）
    channels = 0
    raw = getattr(result, "raw", None)
    if isinstance(raw, dict):
        for stream in (raw.get("streams") or []):
            if isinstance(stream, dict) and stream.get("codec_type") == "audio":
                try:
                    channels = int(stream.get("channels") or 0)
                except (TypeError, ValueError):
                    channels = 0
                break
    if channels > 0:
        _sub(audio, "channels", channels)
    return root


def merge_probe_into_nfo(path: Any, result: Any, *, overwrite: bool = False) -> _Dict[str, Any]:
    """把 ffprobe 结果增量回填到已写好的 NFO（只动 <streamdetails>）。

    - 默认不覆盖已有 <streamdetails>（保护人工编辑）；overwrite=True 才重建；
    - 任何异常都保守返回 {"updated": False}，绝不影响刮削/整理结果；
    - 原子写入 .tmp + os.replace。
    """
    out: _Dict[str, Any] = {"updated": False, "changed": [], "protected": []}
    fresh = build_streamdetails(result)
    if fresh is None:
        out["protected"].append("no_probe_data")
        return out
    path = Path(path)
    if path.suffix.lower() in VIDEO_EXTS:
        out["protected"].append("video_path_refused")
        return out
    try:
        if not path.is_file() or path.stat().st_size == 0:
            tree = ET.ElementTree(ET.Element("movie"))
            root = tree.getroot()
        else:
            tree = ET.parse(path)
            root = tree.getroot()
    except Exception:  # noqa: BLE001 - 损坏 NFO 不覆盖
        return {"updated": False, "changed": [], "protected": ["corrupt_nfo"]}

    cur = root.find("streamdetails")
    if cur is not None:
        same = ET.tostring(cur, encoding="unicode").strip() == ET.tostring(fresh, encoding="unicode").strip()
        if same:
            return out
        if not overwrite:
            out["protected"].append("streamdetails")
            return out
        root.remove(cur)
    root.append(fresh)
    try:
        ET.indent(root, space="  ")
    except AttributeError:  # Python < 3.9
        pass
    data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)
    out["updated"] = True
    out["changed"].append("streamdetails")
    return out


# ====================================================================== 手动编辑元数据 / NFO（预设填空题）
# 表单字段与 NFO 标签对应关系：
#   番号→num，国家→country，年代→year，演员→actor，标题→title，原标题→originaltitle，
#   简介→plot，原简介→outline（仅独立数据，不从 plot 截取），类别→genre，标签→tag，
#   发行日期→premiered/releasedate，时长→runtime，评分→rating，想看人数→want_count，
#   导演→director，系列→set/name，制作商→studio，发行商→publisher，
#   封面图地址→thumb aspect=poster，背景图地址→fanart/thumb，预告片地址→trailer。
MANUAL_NFO_FIELDS = (
    "number", "countries", "year", "actors", "title", "original_title",
    "plot", "outline", "genres", "tags", "premiered", "runtime", "rating",
    "want_count", "directors", "series", "series_overview", "studio", "publisher",
    "poster_url", "fanart_url", "trailer",
)


def split_manual_list(value: Any) -> List[str]:
    """把表单里的多值文本拆成列表（支持中英文逗号、顿号、分号、换行）。"""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        raw_items = [str(x) for x in value]
    else:
        text = str(value)
        for sep in ("，", "、", "；", ";"):
            text = text.replace(sep, ",")
        raw_items = []
        for line in text.splitlines():
            raw_items.extend(line.split(","))
    result: List[str] = []
    seen = set()
    for item in raw_items:
        text = str(item).strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def split_manual_urls(value: Any) -> List[str]:
    """图片/预告片地址按行拆分（允许粘贴多个地址，每行一个）。"""
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple)) else str(value).splitlines()
    result: List[str] = []
    seen = set()
    for item in items:
        text = str(item).strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def nfo_path_for_video(video_path: Any) -> Optional[Path]:
    """未整理/失败视频的同目录同名 NFO 路径（如 a.mp4 → a.nfo）。"""
    text = str(video_path or "").strip()
    if not text:
        return None
    return Path(text).with_suffix(".nfo")


def manual_fields_from_metadata(meta: Metadata) -> Dict[str, str]:
    """由现有元数据生成编辑表单预填值。"""
    extra = meta.extra if isinstance(meta.extra, dict) else {}
    set_info = extra.get("set")
    set_name = ""
    set_overview = ""
    if isinstance(set_info, str):
        set_name = set_info.strip()
    elif isinstance(set_info, dict):
        set_name = str(set_info.get("name") or "").strip()
        set_overview = str(set_info.get("overview") or "").strip()
    rating = "" if meta.rating in (None, "") else str(meta.rating)
    runtime = str(meta.runtime) if meta.runtime else ""
    poster_url = next((str(u).strip() for u in (meta.poster_urls or []) if str(u).strip()), "")
    fanart_url = ""
    for item in meta.fanart_candidates or []:
        url = item.get("url", "") if isinstance(item, dict) else getattr(item, "url", "")
        if str(url).strip():
            fanart_url = str(url).strip()
            break
    return {
        "number": str(meta.number or ""),
        "countries": ",".join(meta.countries or []),
        "year": str(meta.year or ""),
        "actors": ",".join(meta.actors or []),
        "title": str(meta.title or ""),
        "original_title": str(meta.original_title or ""),
        "plot": str(meta.plot or ""),
        "outline": str(extra.get("outline") or ""),
        "genres": ",".join(meta.genres or []),
        "tags": ",".join(meta.tags or []),
        "premiered": str(meta.premiered or ""),
        "runtime": runtime,
        "rating": rating,
        "want_count": str(extra.get("want_count") or ""),
        "directors": ",".join(meta.directors or []),
        "series": str(meta.series or set_name or ""),
        "series_overview": set_overview,
        "studio": str(meta.studio or ""),
        "publisher": str(meta.publisher or ""),
        "poster_url": poster_url,
        "fanart_url": fanart_url,
        "trailer": str(extra.get("trailer") or ""),
    }


def manual_fields_from_nfo(parsed: Dict[str, Any]) -> Dict[str, str]:
    """解析已有 NFO（parse_nfo 结果）为编辑表单预填值。"""
    parsed = parsed if isinstance(parsed, dict) else {}
    return {
        "number": str(parsed.get("num") or ""),
        "countries": ",".join(parsed.get("countries") or []),
        "year": str(parsed.get("year") or ""),
        "actors": ",".join(parsed.get("actors") or []),
        "title": str(parsed.get("title") or ""),
        "original_title": str(parsed.get("originaltitle") or ""),
        "plot": str(parsed.get("plot") or ""),
        "outline": str(parsed.get("outline") or ""),
        "genres": ",".join(parsed.get("genres") or []),
        "tags": ",".join(parsed.get("tags") or []),
        "premiered": str(parsed.get("premiered") or ""),
        "runtime": str(parsed.get("runtime") or ""),
        "rating": str(parsed.get("rating") or ""),
        "want_count": str(parsed.get("want_count") or ""),
        "directors": ",".join(parsed.get("directors") or []),
        "series": str(parsed.get("series") or parsed.get("set") or ""),
        "series_overview": str(parsed.get("set_overview") or ""),
        "studio": str(parsed.get("studio") or ""),
        "publisher": str(parsed.get("publisher") or ""),
        "poster_url": str(parsed.get("poster_url") or ""),
        "fanart_url": str(parsed.get("fanart_url") or ""),
        "trailer": str(parsed.get("trailer") or ""),
    }


def parse_manual_runtime(value: Any) -> int:
    """表单时长（整数分钟，可带“分钟/min”）→ int；空值返回 0。"""
    text = str(value or "").strip()
    if not text:
        return 0
    if text.endswith("分钟"):
        text = text[:-2].strip()
    elif text.lower().endswith("min"):
        text = text[:-3].strip()
    if not text.isdigit():
        raise ValueError("时长必须是整数分钟数（例如 120）：%s" % value)
    minutes = int(text)
    if minutes > 100000:
        raise ValueError("时长数值过大：%s" % value)
    return minutes


def parse_manual_rating(value: Any) -> Optional[float]:
    """表单评分（0–10，可留空）→ float 或 None。"""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        score = float(text)
    except ValueError:
        raise ValueError("评分必须是 0–10 的数字（可留空）：%s" % value) from None
    if score != score or score < 0 or score > 10:
        raise ValueError("评分必须在 0–10 之间：%s" % value)
    return round(score, 2)


def manual_fields_to_metadata(fields: Dict[str, Any], *, base: Optional[Metadata] = None,
                              video_path: Any = None,
                              existing: Optional[Dict[str, Any]] = None) -> Metadata:
    """把预设表单字段转成 Metadata（供 NFO 生成与后续整理使用）。"""
    fields = fields if isinstance(fields, dict) else {}
    existing = existing if isinstance(existing, dict) else {}

    def text(key: str) -> str:
        value = fields.get(key, "")
        return "" if value is None else str(value).strip()

    video_stem = Path(str(video_path)).stem if str(video_path or "").strip() else ""
    number = text("number")
    title = text("title") or (base.title if base is not None else "") or number or video_stem or "未命名"
    original_title = text("original_title") or title
    countries = split_manual_list(fields.get("countries"))
    actors = split_manual_list(fields.get("actors"))
    directors = split_manual_list(fields.get("directors"))
    tags = split_manual_list(fields.get("tags"))
    year = text("year")
    premiered = text("premiered")
    if not year and premiered:
        head = premiered[:4]
        if head.isdigit():
            year = head
    runtime = parse_manual_runtime(fields.get("runtime"))
    rating = parse_manual_rating(fields.get("rating"))
    plot = str(fields.get("plot") or "").strip()
    outline = str(fields.get("outline") or "").strip()
    series = text("series")
    series_overview = text("series_overview")
    studio = text("studio")
    publisher = text("publisher")
    want_count = text("want_count")
    trailer = text("trailer")
    poster_urls = split_manual_urls(fields.get("poster_url"))
    fanart_urls = split_manual_urls(fields.get("fanart_url"))
    fanart_candidates = [ImageCandidate(url=url, description="手动编辑背景图") for url in fanart_urls]

    extra: Dict[str, Any] = dict(base.extra) if base is not None and isinstance(base.extra, dict) else {}
    extra["manual"] = True
    if outline:
        extra["outline"] = outline
    else:
        extra.pop("outline", None)
    if want_count:
        extra["want_count"] = want_count
    else:
        extra.pop("want_count", None)
    if trailer:
        extra["trailer"] = trailer
    else:
        extra.pop("trailer", None)
    if series:
        old_set = extra.get("set")
        overview = series_overview
        if not overview and isinstance(old_set, dict) and str(old_set.get("name") or "").strip() == series:
            overview = str(old_set.get("overview") or "").strip()
        extra["set"] = {"name": series}
        if overview:
            extra["set"]["overview"] = overview
    else:
        extra.pop("set", None)

    provider = "manual"
    uid = ""
    old_uids = existing.get("uniqueids") if isinstance(existing.get("uniqueids"), list) else []
    if old_uids:
        primary = next((u for u in old_uids if isinstance(u, dict) and u.get("default")), old_uids[0])
        if isinstance(primary, dict) and str(primary.get("id") or "").strip():
            old_type = str(primary.get("type") or "manual").strip() or "manual"
            old_id = str(primary.get("id") or "").strip()
            if old_type == "manual":
                provider, uid = "manual", number or old_id
            else:
                provider, uid = old_type, old_id
    if not uid and base is not None and str(base.provider or "").strip() and str(base.id or "").strip():
        provider, uid = str(base.provider).strip(), str(base.id).strip()
    if not uid:
        provider = "manual"
        uid = number or video_stem or title

    # 保留原 NFO 的全部 uniqueid；主 ID 仍由 provider/id 决定 default=true
    external_ids: List[Dict[str, str]] = []
    for item in old_uids:
        if not isinstance(item, dict):
            continue
        uid_type = str(item.get("type") or "").strip()
        uid_value = str(item.get("id") or "").strip()
        if not uid_type or not uid_value:
            continue
        if uid_type == "manual" and uid_value != uid:
            continue  # 番号已改，旧 manual id 不再保留
        external_ids.append({"provider": uid_type, "id": uid_value})
    if not external_ids and base is not None and base.external_ids:
        raw_ext = base.external_ids
        if isinstance(raw_ext, dict):
            iterable = [(str(k), v) for k, v in raw_ext.items()]
        else:
            iterable = [(str(x.get("provider") or "") if isinstance(x, dict) else "", x)
                        for x in raw_ext]
        for key, val in iterable:
            ext_id = str(val.get("id") or val.get("external_id") or "") if isinstance(val, dict) else str(val)
            if key and ext_id:
                external_ids.append({"provider": key, "id": ext_id})
    if not any(e["provider"] == provider and e["id"] == uid for e in external_ids):
        external_ids.insert(0, {"provider": provider, "id": uid})

    detail_url = str(existing.get("website") or "").strip()
    if not detail_url and base is not None:
        detail_url = str(base.detail_url or "").strip()
    # 类别（Genre）：表单提供 genres 字段时以表单为准（可清空）；旧调用未提供该键时保留
    # 基准元数据 / 已有 NFO 的类别，避免手动保存悄悄丢失类别。
    if "genres" in fields:
        genres = split_manual_list(fields.get("genres"))
    else:
        genres = list(base.genres or []) if base is not None else list(existing.get("genres") or [])
    languages = list(base.languages or []) if base is not None else []
    aka = list(base.aka or []) if base is not None else []

    return Metadata(
        provider=provider,
        id=uid,
        title=title,
        original_title=original_title,
        kind="movie",
        is_tv=False,
        year=year,
        premiered=premiered,
        plot=plot,
        genres=genres,
        countries=countries,
        languages=languages,
        runtime=runtime,
        rating=rating,
        directors=directors,
        actors=actors,
        aka=aka,
        tags=tags,
        poster_urls=poster_urls,
        fanart_candidates=fanart_candidates,
        detail_url=detail_url,
        number=number,
        studio=studio,
        publisher=publisher,
        series=series,
        external_ids=external_ids,
        extra=extra,
    )


# build_nfo 自己负责的标签；手动编辑重建 NFO 时只保留这些之外的原节点
_NFO_MANAGED_TAGS = frozenset({
    "title", "originaltitle", "sorttitle", "num", "dateadded", "showtitle",
    "season", "episode", "rating", "year", "premiered", "releasedate",
    "plot", "outline", "runtime", "genre", "country", "language", "studio",
    "publisher", "director", "actor", "tag", "uniqueid", "website", "set",
    "thumb", "fanart", "trailer", "want_count", "lockdata",
})


def _unmanaged_elements(root: Optional[ET.Element]) -> List[ET.Element]:
    """提取原 NFO 中不由 build_nfo 生成的节点（streamdetails 等），供手动保存时保留。"""
    if root is None:
        return []
    return [el for el in list(root) if str(el.tag or "").strip() not in _NFO_MANAGED_TAGS]


def _save_nfo_backup(path: Path) -> str:
    """把旧 NFO 备份到程序数据目录（data/nfo_backups），不在影片目录里留下 .bak 文件。"""
    try:
        from .paths import data_dir
        folder = Path(data_dir()) / "nfo_backups"
        folder.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha1(str(path.resolve()).lower().encode("utf-8")).hexdigest()[:10]
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        stem = (path.stem or "nfo")[:40].replace(" ", "_")
        target = folder / ("%s_%s_%s.bak" % (stem, key, stamp))
        shutil.copyfile(path, target)
        return str(target)
    except Exception:  # noqa: BLE001 - 备份失败不应阻止保存
        return ""


def write_manual_nfo(path: Any, fields: Dict[str, Any], *, base: Optional[Metadata] = None,
                     video_path: Any = None, lockdata: bool = True,
                     backup: bool = True, nfo_filter: Optional[Any] = None) -> Dict[str, Any]:
    """按预设表单生成/覆盖 NFO。

    - 仅允许写入 .nfo 文件，原子写入（.tmp + os.replace）；
    - 已有 NFO 内容不同时先把旧文件备份到 data/nfo_backups（不在影片目录产生 .bak）；
    - 保留原 NFO 的 dateadded 与主 uniqueid（非 manual 类型时），避免改变 Emby 条目身份；
    - ``nfo_filter`` 开启时按设置排除导演 / 男演员（即使表单里仍填有也不会写入 NFO）；
    - 返回 {"path", "changed", "backup", "meta"}。
    """
    path = Path(path)
    if path.suffix.lower() != ".nfo":
        raise ValueError("手动编辑只允许写入 .nfo 文件：%s" % path.name)
    old: Dict[str, Any] = {}
    old_root: Optional[ET.Element] = None
    existed = False
    if path.is_file():
        existed = True
        try:
            old = parse_nfo(path)
            old_root = ET.parse(path).getroot()
        except Exception:  # noqa: BLE001 - 原 NFO 损坏时允许手动覆盖（覆盖前会备份）
            old, old_root = {}, None
    preserved = _unmanaged_elements(old_root)
    meta = manual_fields_to_metadata(fields, base=base, video_path=video_path, existing=old)
    meta, filter_report = nfo_filters.apply_with_report(meta, nfo_filter)
    dateadded = str(old.get("dateadded") or "").strip() or _now_text()
    new_bytes = build_nfo_bytes(meta, lockdata=bool(lockdata), dateadded=dateadded,
                                preserved_elements=preserved)
    changed = True
    if existed:
        try:
            changed = path.read_bytes() != new_bytes
        except OSError:
            changed = True
    backup_path = ""
    if changed and existed and backup:
        backup_path = _save_nfo_backup(path)
    if changed:
        # 复用既有原子写入函数（.tmp + os.replace，已登记在安全白名单中）
        write_nfo(meta, path, lockdata=bool(lockdata), dateadded=dateadded,
                  preserved_elements=preserved)
    return {"path": str(path), "changed": changed, "backup": backup_path, "meta": meta,
            "filter_report": filter_report}
