# -*- coding: utf-8 -*-
"""Poster 关键词水印与分辨率角标规则（纯函数，无第三方依赖）。

- 三组用户自定义关键词：LTX / 破解 / 中字（绘制标签为「中文字幕」）；
- 与现有 video_attributes 的文件名标记、同名字幕检测「叠加兼容」：
  旧识别结果作为 base_labels 保留，自定义关键词只做增量补充；
- 分辨率水印使用简短规格（4K / 1080P / 720P / 480P），由 ffprobe 宽高归类；
- 全部规则为纯函数，识别失败绝不抛异常影响刮削主流程。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

# 固定绘制顺序：保留旧版「中文字幕 + 破解」，新增 LTX 排在最后。
LABEL_ORDER: Tuple[str, ...] = ("中文字幕", "破解", "LTX")
LABEL_SUBTITLE = "中文字幕"
LABEL_CRACK = "破解"
LABEL_LTX = "LTX"

# 整理时文件名后缀：破解 -U、中文字幕 -C、LTX -LTX；按「破解 → 中文字幕 → LTX」顺序拼接。
_FILENAME_SUFFIX = {LABEL_CRACK: "U", LABEL_SUBTITLE: "C", LABEL_LTX: "LTX"}
_FILENAME_SUFFIX_ORDER: Tuple[str, ...] = (LABEL_CRACK, LABEL_SUBTITLE, LABEL_LTX)

DEFAULT_LTX_KEYWORDS: Tuple[str, ...] = ("LTX",)
DEFAULT_CRACK_KEYWORDS: Tuple[str, ...] = ("破解", "无码破解", "restored")
DEFAULT_SUBTITLE_KEYWORDS: Tuple[str, ...] = ("中字", "中文字幕")

_KEYWORD_SPLIT = re.compile(r"[,，;；\n\r\t|/、]+")
_MAX_KEYWORDS = 30
_MAX_KEYWORD_LEN = 40
_MAX_CUSTOM_LABELS = 3
_MAX_CUSTOM_LABEL_LEN = 12


def parse_keywords(value: Any) -> List[str]:
    """把用户输入的关键词串（逗号/分号/换行/顿号等分隔）归一化为去重列表。"""
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        parts: Iterable[Any] = value
    else:
        parts = _KEYWORD_SPLIT.split(str(value))
    out: List[str] = []
    seen = set()
    for item in parts:
        word = unicodedata.normalize("NFKC", str(item or "")).strip()
        if not word:
            continue
        word = word[:_MAX_KEYWORD_LEN]
        key = word.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(word)
        if len(out) >= _MAX_KEYWORDS:
            break
    return out


def format_keywords(words: Any) -> str:
    """把关键词列表格式化为设置页输入框文本（逗号分隔）。"""
    return ", ".join(parse_keywords(words))


def keyword_groups_from(obj: Any) -> Dict[str, List[str]]:
    """从 PosterWatermarkSettings / dict / None 提取三组关键词。"""
    if obj is None:
        return {
            "ltx": list(DEFAULT_LTX_KEYWORDS),
            "crack": list(DEFAULT_CRACK_KEYWORDS),
            "subtitle": list(DEFAULT_SUBTITLE_KEYWORDS),
        }
    def _get(name: str, default: Any):
        if isinstance(obj, Mapping):
            return obj.get(name, default)
        return getattr(obj, name, default)

    return {
        "ltx": parse_keywords(_get("ltx_keywords", DEFAULT_LTX_KEYWORDS)),
        "crack": parse_keywords(_get("crack_keywords", DEFAULT_CRACK_KEYWORDS)),
        "subtitle": parse_keywords(_get("subtitle_keywords", DEFAULT_SUBTITLE_KEYWORDS)),
    }


def normalize_labels(labels: Optional[Sequence[Any]]) -> List[str]:
    """只保留受支持的三种标签，按固定顺序去重返回。"""
    values = {str(x).strip() for x in (labels or []) if str(x or "").strip()}
    return [name for name in LABEL_ORDER if name in values]


def parse_custom_labels(value: Any) -> List[str]:
    """解析手动裁切弹窗的自定义水印文字（任意文字，逗号/分号/换行等分隔）。

    最多 3 项、每项 12 字；大小写不敏感去重，NFKC 归一化。
    """
    if value is None:
        return []
    parts = value if isinstance(value, (list, tuple, set)) else _KEYWORD_SPLIT.split(str(value))
    out: List[str] = []
    seen = set()
    for part in parts:
        text = unicodedata.normalize("NFKC", str(part or "")).strip()[:_MAX_CUSTOM_LABEL_LEN]
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
        if len(out) >= _MAX_CUSTOM_LABELS:
            break
    return out


def match_keywords(text: str, keywords: Any) -> bool:
    """文件名是否包含任一关键词（NFKC + 大小写不敏感子串匹配）。"""
    words = parse_keywords(keywords)
    if not words:
        return False
    stem = unicodedata.normalize("NFKC", str(text or "")).casefold()
    if not stem:
        return False
    return any(word.casefold() in stem for word in words)


def resolve_watermark_labels(stem: str, keyword_groups: Any = None,
                             base_labels: Optional[Sequence[Any]] = None) -> List[str]:
    """合并旧属性识别结果与自定义关键词，返回最终 Poster 标签列表。

    - base_labels 来自 video_attributes（现有破解 / 中文字幕识别 + 同名字幕检测）；
    - 三组关键词命中后分别追加 LTX / 破解 / 中文字幕；
    - 顺序固定「中文字幕 + 破解 + LTX」，去重，全都不命中则返回空列表。
    """
    groups = keyword_groups_from(keyword_groups)
    labels = set(normalize_labels(base_labels))
    if match_keywords(stem, groups.get("ltx")):
        labels.add(LABEL_LTX)
    if match_keywords(stem, groups.get("crack")):
        labels.add(LABEL_CRACK)
    if match_keywords(stem, groups.get("subtitle")):
        labels.add(LABEL_SUBTITLE)
    return normalize_labels(labels)


def filename_suffix(labels: Optional[Sequence[Any]]) -> str:
    """水印标签到整理文件名后缀的映射：破解 → -U，中文字幕 → -C，LTX → -LTX。

    多个标签按固定顺序「破解 → 中文字幕 → LTX」拼接（如 -U-C-LTX）；无标签返回空串。
    """
    values = set(normalize_labels(labels))
    parts = [_FILENAME_SUFFIX[name] for name in _FILENAME_SUFFIX_ORDER if name in values]
    return ("-" + "-".join(parts)) if parts else ""


def resolution_label(width: Any, height: Any) -> str:
    """根据 ffprobe 宽高归类为简短分辨率规格；无效尺寸返回空字符串。"""
    try:
        w, h = int(width or 0), int(height or 0)
    except (TypeError, ValueError):
        return ""
    if w < 100 or h < 100:
        return ""
    if h >= 3000 or w >= 7600:
        return "8K"
    if h >= 1800 or w >= 3800:
        return "4K"
    if h >= 1000:
        return "1080P"
    if h >= 700:
        return "720P"
    if h >= 400:
        return "480P"
    return ""


def poster_watermark_from_settings(settings: Any) -> Dict[str, Any]:
    """把 LibrarySettings（或 dict）转换成整理链路可用的水印配置字典。"""
    if settings is None:
        return {}
    def _get(name: str, default: Any = None):
        if isinstance(settings, Mapping):
            return settings.get(name, default)
        return getattr(settings, name, default)

    return {
        "ltx_keywords": parse_keywords(_get("poster_watermark_ltx_keywords", DEFAULT_LTX_KEYWORDS)),
        "crack_keywords": parse_keywords(_get("poster_watermark_crack_keywords", DEFAULT_CRACK_KEYWORDS)),
        "subtitle_keywords": parse_keywords(_get("poster_watermark_subtitle_keywords", DEFAULT_SUBTITLE_KEYWORDS)),
        "resolution": bool(_get("poster_watermark_resolution", False)),
    }
