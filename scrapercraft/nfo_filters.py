# -*- coding: utf-8 -*-
"""NFO 内容过滤：按设置排除导演与男演员，避免写入 movie.nfo。

设计边界：
- 只过滤元数据里的 ``directors`` / ``actors`` 展示字段，不修改数据源、图片、标题、简介、
  演员目录命名（目录命名在流水线过滤后的元数据上计算，因而也不会选到被过滤掉的演员）；
- 男演员识别只依据数据源返回的可靠性别信息（ThePornDB performers.gender、JavDB 男優行 /
  actor-male 标记、JavBus 男優标签与 /pics/actor/ 头像路径），以及用户在设置页填写的
  补充男演员名单；无任何性别证据的演员保守保留，不靠名字猜测性别；
- 默认关闭，关闭时行为与原版本完全一致。
"""

from __future__ import annotations

import copy
import re
import unicodedata
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from .models import Metadata

# 设置键（统一使用 dict 在流水线 / 线程间传递）
_KEY_DIRECTORS = "filter_directors"
_KEY_MALE_ACTORS = "filter_male_actors"
_KEY_MALE_NAMES = "male_names"

_NAME_SPLIT = re.compile(r"[,，;；\n\r\t|/、]+")
_MAX_NAMES = 200
_MAX_NAME_LEN = 60


def _clean_text(value: Any) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip()


def parse_male_names(value: Any) -> List[str]:
    """解析补充男演员名单（逗号 / 分号 / 顿号 / 换行分隔），去重保序。"""
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        parts: List[str] = []
        for item in value:
            parts.extend(_NAME_SPLIT.split(str(item or "")))
    else:
        parts = _NAME_SPLIT.split(str(value))
    names: List[str] = []
    seen: Set[str] = set()
    for part in parts:
        name = _clean_text(part)[:_MAX_NAME_LEN]
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        names.append(name)
        if len(names) >= _MAX_NAMES:
            break
    return names


def default_settings() -> Dict[str, Any]:
    return {_KEY_DIRECTORS: False, _KEY_MALE_ACTORS: False, _KEY_MALE_NAMES: []}


def normalize_settings(value: Any) -> Dict[str, Any]:
    """把 LibrarySettings / dict / None 归一为过滤设置 dict。"""
    result = default_settings()
    if value is None:
        return result
    if isinstance(value, Mapping):
        result[_KEY_DIRECTORS] = bool(
            value.get(_KEY_DIRECTORS, value.get("directors", value.get("nfo_filter_directors", False)))
        )
        result[_KEY_MALE_ACTORS] = bool(
            value.get(_KEY_MALE_ACTORS, value.get("male_actors", value.get("nfo_filter_male_actors", False)))
        )
        raw_names = value.get(
            _KEY_MALE_NAMES,
            value.get("nfo_filter_male_names", value.get("male_actor_names", [])),
        )
        result[_KEY_MALE_NAMES] = parse_male_names(raw_names)
        return result
    # LibrarySettings 等对象
    result[_KEY_DIRECTORS] = bool(getattr(value, "nfo_filter_directors", False))
    result[_KEY_MALE_ACTORS] = bool(getattr(value, "nfo_filter_male_actors", False))
    result[_KEY_MALE_NAMES] = parse_male_names(getattr(value, "nfo_filter_male_names", []))
    return result


def settings_from_library(library: Any) -> Dict[str, Any]:
    return normalize_settings(library)


def is_active(settings: Any) -> bool:
    cfg = normalize_settings(settings)
    return bool(cfg[_KEY_DIRECTORS] or cfg[_KEY_MALE_ACTORS])


def _is_male_gender(value: Any) -> bool:
    """解析性别文本：female / 女 优先判女，其次 male / 男 / m。"""
    text = _clean_text(value).casefold()
    if not text:
        return False
    if "female" in text or "woman" in text or "女" in text:
        return False
    if "male" in text or "man" in text or "男" in text:
        return True
    return text in ("m", "1", "boy")


def _name_keys(name: Any) -> Set[str]:
    """姓名归一化键：全名 + 去括号别名（如「みなみ羽琉（みなと羽琉）」）。"""
    text = _clean_text(name).casefold()
    text = re.sub(r"\s+", " ", text).strip()
    keys: Set[str] = set()
    if not text:
        return keys
    keys.add(text)
    base = re.split(r"[（(]", text, maxsplit=1)[0].strip()
    if base:
        keys.add(base)
    return keys


def _gender_pairs_from_extra(extra: Any) -> List[Tuple[str, Any]]:
    """从 Metadata.extra 提取 (姓名, 性别) 证据，兼容多种数据源写法。"""
    if not isinstance(extra, Mapping):
        return []
    pairs: List[Tuple[str, Any]] = []
    for key in ("actor_genders", "performer_genders", "gender_map", "actor_sex"):
        mapping = extra.get(key)
        if isinstance(mapping, Mapping):
            for name, gender in mapping.items():
                if isinstance(gender, Mapping):
                    gender = gender.get("gender") or gender.get("sex")
                pairs.append((str(name or ""), gender))
    for key in ("performers", "actors_detail", "raw_performers"):
        items = extra.get(key)
        if isinstance(items, (list, tuple)):
            for item in items:
                if not isinstance(item, Mapping):
                    continue
                name = item.get("name") or item.get("full_name") or ""
                gender = item.get("gender") or item.get("sex")
                if not gender:
                    inner = item.get("extra")
                    if not isinstance(inner, Mapping):
                        inner = item.get("extras")
                    if isinstance(inner, Mapping):
                        gender = inner.get("gender") or inner.get("sex")
                pairs.append((str(name or ""), gender))
    return [(name, gender) for name, gender in pairs if str(name or "").strip() and str(gender or "").strip()]


def male_actor_names(meta: Metadata, extra_names: Optional[Sequence[Any]] = None) -> Set[str]:
    """汇总男性演员姓名归一化键：数据源显式标记 + 性别映射 + 用户补充名单。"""
    keys: Set[str] = set()
    if meta is None:
        return keys
    extra = meta.extra if isinstance(meta.extra, dict) else {}
    for key in ("male_actors", "male_performers", "excluded_actors", "male_actor_names"):
        raw = extra.get(key)
        if isinstance(raw, str):
            raw = [raw]
        if isinstance(raw, (list, tuple, set)):
            for name in raw:
                if isinstance(name, Mapping):
                    name = name.get("name") or ""
                keys.update(_name_keys(name))
    for name, gender in _gender_pairs_from_extra(extra):
        if _is_male_gender(gender):
            keys.update(_name_keys(name))
    for name in extra_names or ():
        keys.update(_name_keys(name))
    keys.discard("")
    return keys


def _actor_is_male(name: Any, male_keys: Set[str]) -> bool:
    if not male_keys:
        return False
    return bool(_name_keys(name) & male_keys)


def apply_with_report(meta: Metadata, settings: Any = None) -> Tuple[Metadata, Dict[str, Any]]:
    """返回过滤后的元数据副本与过滤报告（不修改传入对象）。"""
    cfg = normalize_settings(settings)
    report: Dict[str, Any] = {
        "enabled": bool(cfg[_KEY_DIRECTORS] or cfg[_KEY_MALE_ACTORS]),
        "filter_directors": bool(cfg[_KEY_DIRECTORS]),
        "filter_male_actors": bool(cfg[_KEY_MALE_ACTORS]),
        "removed_directors": [],
        "removed_actors": [],
    }
    if meta is None or not report["enabled"]:
        return meta, report
    result = copy.copy(meta)
    if cfg[_KEY_DIRECTORS]:
        report["removed_directors"] = [
            str(d).strip() for d in (meta.directors or []) if str(d or "").strip()
        ]
        result.directors = []
    else:
        result.directors = list(meta.directors or [])
    if cfg[_KEY_MALE_ACTORS]:
        male_keys = male_actor_names(meta, cfg[_KEY_MALE_NAMES])
        kept: List[str] = []
        for actor in meta.actors or []:
            text = str(actor or "").strip()
            if not text:
                continue
            if _actor_is_male(text, male_keys):
                report["removed_actors"].append(text)
            else:
                kept.append(actor)
        result.actors = kept
    else:
        result.actors = list(meta.actors or [])
    return result, report


def apply_to_metadata(meta: Metadata, settings: Any = None) -> Metadata:
    """过滤导演 / 男演员后的 Metadata 副本；未启用时原样返回。"""
    if meta is None or not is_active(settings):
        return meta
    filtered, _report = apply_with_report(meta, settings)
    return filtered


def report_lines(report: Any) -> List[str]:
    """生成面向日志的中文摘要；未移除任何内容时返回空列表。"""
    if not isinstance(report, Mapping):
        return []
    lines: List[str] = []
    removed_directors = list(report.get("removed_directors") or [])
    removed_actors = list(report.get("removed_actors") or [])
    if removed_directors:
        lines.append("NFO 过滤：已排除导演 %d 位（%s）" % (
            len(removed_directors), "、".join(removed_directors[:8])))
    if removed_actors:
        lines.append("NFO 过滤：已排除男演员 %d 位（%s）" % (
            len(removed_actors), "、".join(removed_actors[:8])))
    return lines


def filter_manual_fields(fields: Mapping[str, Any], base_meta: Optional[Metadata],
                         settings: Any = None) -> Dict[str, str]:
    """手动编辑 NFO 表单预填过滤：开启后清空导演并按已知性别去掉男演员。"""
    cfg = normalize_settings(settings)
    out = {str(k): "" if v is None else str(v) for k, v in dict(fields or {}).items()}
    if not cfg[_KEY_DIRECTORS] and not cfg[_KEY_MALE_ACTORS]:
        return out
    if cfg[_KEY_DIRECTORS]:
        out["directors"] = ""
    if cfg[_KEY_MALE_ACTORS]:
        text = out.get("actors", "")
        if text.strip():
            male_keys = male_actor_names(base_meta, cfg[_KEY_MALE_NAMES]) if base_meta is not None else set()
            male_keys.update(_name_keys(n) for n in cfg[_KEY_MALE_NAMES])
            kept: List[str] = []
            seen: Set[str] = set()
            for part in _NAME_SPLIT.split(text):
                name = _clean_text(part)
                if not name:
                    continue
                if _actor_is_male(name, male_keys):
                    continue
                key = name.casefold()
                if key in seen:
                    continue
                seen.add(key)
                kept.append(name)
            out["actors"] = ", ".join(kept)
    return out
