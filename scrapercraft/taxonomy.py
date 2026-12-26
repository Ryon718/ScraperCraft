# -*- coding: utf-8 -*-
"""标签（Genre / Tag）归一规则：外部 JSON 规则 + 纯函数，不修改 Provider 原始值。

设计要点：
- 规则文件默认位于 ``<app_dir>/configs/genre_aliases.json``；文件缺失或损坏时
  退化为「NFKC + 空白折叠 + 精确去重」，不抛异常、不阻断刮削；
- 只输出归一后的展示值，Provider 原始值仍由 field_sources / 合并报告保留；
- 画质类标签（4K / ハイビジョン / 高畫質 等）默认互不合并；仅规则文件显式声明的同义组（如 高畫質 / 高画质 / ハイビジョン → 高画质）会归一，4K 等仍保持独立。
"""

from __future__ import annotations

import copy
import json
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .paths import app_dir

_RULES_CACHE: Dict[str, Any] = {}
_CACHE_KEY: Tuple[str, int, int] = ("", -1, -1)


def normalize_key(value: Any) -> str:
    """标签比较键：NFKC → 去首尾空白 → 空白折叠 → casefold。"""
    text = unicodedata.normalize("NFKC", str(value or ""))
    return " ".join(text.strip().split()).casefold()


def rules_path() -> Path:
    return app_dir() / "configs" / "genre_aliases.json"


def load_rules(path: Optional[Any] = None) -> Dict[str, Any]:
    """加载规则文件（带 mtime/size 缓存）；缺失或损坏时返回空规则。"""
    global _CACHE_KEY, _RULES_CACHE
    target = Path(path) if path is not None else rules_path()
    try:
        stat = target.stat()
        key = (str(target), int(stat.st_mtime_ns), int(stat.st_size))
    except OSError:
        key = (str(target), -1, -1)
    if _CACHE_KEY == key:
        return _RULES_CACHE
    rules: Dict[str, Any] = {"version": 0, "groups": [], "never_merge": []}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            groups = []
            for item in raw.get("groups") or []:
                if not isinstance(item, dict):
                    continue
                variants = [str(v) for v in (item.get("variants") or []) if str(v or "").strip()]
                if not variants:
                    continue
                groups.append({
                    "key": str(item.get("key") or normalize_key(variants[0])),
                    "display": str(item.get("display") or variants[0]),
                    "variants": variants,
                    "confirmed": bool(item.get("confirmed", True)),
                })
            never = []
            for item in raw.get("never_merge") or []:
                if isinstance(item, (list, tuple)):
                    never.append([str(v) for v in item if str(v or "").strip()])
            rules = {"version": raw.get("version", 1), "groups": groups, "never_merge": never}
    except (OSError, ValueError, TypeError):
        rules = {"version": 0, "groups": [], "never_merge": []}
    _CACHE_KEY = key
    _RULES_CACHE = rules
    return rules


def _alias_map(rules: Dict[str, Any]) -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    for group in rules.get("groups") or []:
        if not group.get("confirmed", True):
            continue
        display = str(group.get("display") or "")
        for variant in group.get("variants") or []:
            mapping[normalize_key(variant)] = display
    return mapping


def _dedupe(values: Iterable[Any]) -> List[str]:
    out: List[str] = []
    seen = set()
    for raw in values or []:
        text = str(raw or "").strip()
        if not text:
            continue
        key = normalize_key(text)
        if key and key not in seen:
            seen.add(key)
            out.append(text)
    return out


def normalize_genres(values: Iterable[Any], rules: Optional[Dict[str, Any]] = None) -> List[str]:
    """按规则归一 genre 并去重保序；未知标签原样保留，不翻译。"""
    rules = rules if isinstance(rules, dict) else load_rules()
    mapping = _alias_map(rules)
    out: List[str] = []
    seen = set()
    for raw in _dedupe(values):
        key = normalize_key(raw)
        display = mapping.get(key) or raw
        out_key = normalize_key(display) or key
        if out_key not in seen:
            seen.add(out_key)
            out.append(display)
    return out


def normalize_tags(values: Iterable[Any], genres: Optional[Iterable[Any]] = None,
                   rules: Optional[Dict[str, Any]] = None,
                   allow_genre_fallback: bool = True) -> List[str]:
    """独立归一 tag；与 genre 内容相同**不再剔除**。

    - 有独立 tag 原值时只归一这些值；
    - 没有任何独立 tag 时，可用最终归一化后的 genre 作为回退（由调用方决定是否开启）；
    - 不做 genre→tag 的反向删除，也不把其它元数据字段复制成 tag。
    """
    rules = rules if isinstance(rules, dict) else load_rules()
    raw_values = list(values or [])
    if not raw_values and allow_genre_fallback and genres:
        raw_values = list(genres)
    out: List[str] = []
    seen = set()
    mapping = _alias_map(rules)
    for raw in _dedupe(raw_values):
        key = normalize_key(raw)
        display = mapping.get(key) or raw
        out_key = normalize_key(display) or key
        if out_key and out_key not in seen:
            seen.add(out_key)
            out.append(display)
    return out


def normalize_metadata(meta: Any, rules: Optional[Dict[str, Any]] = None) -> Tuple[Any, Dict[str, Any]]:
    """返回（新 Metadata，清洗明细）；不修改入参，不修改原始缓存。

    清洗明细用于合并报告：``{"genres": {"raw": [...], "normalized": [...]},
    "tags": {...}}``。title 等其它字段保持原样。
    """
    from .models import Metadata

    if not isinstance(meta, Metadata):
        return meta, {}
    rules = rules if isinstance(rules, dict) else load_rules()
    raw_genres = list(meta.genres or [])
    raw_tags = list(meta.tags or [])
    genres = normalize_genres(raw_genres, rules)
    tags = normalize_tags(raw_tags, genres, rules)
    cleaned = Metadata(**{**{f: copy.deepcopy(getattr(meta, f)) for f in Metadata.__dataclass_fields__},
                          "genres": genres, "tags": tags})
    detail = {
        "genres": {"raw": list(raw_genres), "normalized": list(genres)},
        "tags": {
            "raw": list(raw_tags), "normalized": list(tags),
            "source": "independent" if raw_tags else ("genre_fallback" if genres else "none"),
        },
    }
    return cleaned, detail


def format_rules_digest(rules: Optional[Dict[str, Any]] = None) -> str:
    """规则文件摘要（便于合并报告追溯，不依赖文件文本全量落库）。"""
    import hashlib

    rules = rules if isinstance(rules, dict) else load_rules()
    payload = json.dumps(rules, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
