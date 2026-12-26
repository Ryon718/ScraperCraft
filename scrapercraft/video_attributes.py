# -*- coding: utf-8 -*-
"""影片属性识别（增量功能）：破解 / 中文字幕标记、同名字幕检测与属性持久化。

设计原则：
- 纯函数优先，不改动现有命名解析、番号提取与字幕关联逻辑；
- 标记识别只作用于文件名 stem，原文件名与现有番号识别保持兼容；
- 数据库采用「CREATE TABLE IF NOT EXISTS」兼容补齐，不升级 schema 版本，
  旧库打开后自动获得新表，旧数据完全不动。
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .subtitles import SUBTITLE_EXTS

# 组合标记必须排在单字符标记之前，避免 -UC 被拆成 -U / -C。
# 分隔符支持 - / . / _ / 空白；标记不区分大小写。
_MARKER_RE = re.compile(
    r"(^|[-._\s])"
    r"(无码破解|中文字幕|restored|破解|中字|uc|u|c)"
    r"(?=$|[-._\s])",
    re.I,
)

_CRACKED_MARKERS = {"restored", "u", "破解", "无码破解"}
_SUBTITLE_MARKERS = {"c", "中文字幕", "中字"}

# 兼容补齐表：不进入 database.MIGRATIONS，因此不改变 user_version / schema_version。
VIDEO_ATTRIBUTES_DDL = (
    "CREATE TABLE IF NOT EXISTS video_attributes ("
    "task_id INTEGER NOT NULL DEFAULT 0, "
    "video_path TEXT NOT NULL DEFAULT '', "
    "original_name TEXT NOT NULL DEFAULT '', "
    "number TEXT NOT NULL DEFAULT '', "
    "search_keyword TEXT NOT NULL DEFAULT '', "
    "is_cracked INTEGER NOT NULL DEFAULT 0, "
    "has_chinese_subtitle INTEGER NOT NULL DEFAULT 0, "
    "subtitle_source TEXT NOT NULL DEFAULT 'none', "
    "watermark_labels TEXT NOT NULL DEFAULT '[]', "
    "sidecar_paths TEXT NOT NULL DEFAULT '', "
    "detected_at TEXT NOT NULL DEFAULT '')"
)
VIDEO_ATTRIBUTES_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_video_attributes_task ON video_attributes(task_id)"
)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class VideoAttributes:
    """结构化影片属性（可持久化）。"""

    original_name: str = ""
    video_path: str = ""
    stem: str = ""
    number: str = ""
    search_keyword: str = ""
    is_cracked: bool = False
    has_chinese_subtitle: bool = False
    subtitle_source: str = "none"
    watermark_labels: List[str] = field(default_factory=list)
    sidecar_paths: List[str] = field(default_factory=list)
    filename_markers: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "original_name": self.original_name,
            "video_path": self.video_path,
            "stem": self.stem,
            "number": self.number,
            "search_keyword": self.search_keyword,
            "is_cracked": bool(self.is_cracked),
            "has_chinese_subtitle": bool(self.has_chinese_subtitle),
            "subtitle_source": self.subtitle_source,
            "watermark_labels": list(self.watermark_labels),
            "sidecar_paths": list(self.sidecar_paths),
            "filename_markers": list(self.filename_markers),
        }


def detect_filename_attributes(text: str) -> Tuple[bool, bool, List[str]]:
    """从文件名 stem 识别属性。

    返回 (is_cracked, has_chinese_subtitle, markers)。``markers`` 保留原始匹配文本，
    组合标记 -UC 只出现一次（u+c），不会被拆开或漏识别。
    """
    normalized = unicodedata.normalize("NFKC", str(text or ""))
    cracked = False
    subtitle = False
    markers: List[str] = []
    for match in _MARKER_RE.finditer(normalized):
        token = str(match.group(2) or "").lower()
        markers.append(match.group(2))
        if token == "uc":
            cracked = True
            subtitle = True
        elif token in _CRACKED_MARKERS:
            cracked = True
        elif token in _SUBTITLE_MARKERS:
            subtitle = True
    return cracked, subtitle, markers


def strip_attribute_markers(text: str) -> str:
    """剔除破解 / 字幕附加标记，返回用于搜索的干净文本。

    ``extract_code`` 本身保持不变；调用方在提取番号之前先剔除标记，
    因此 ``SNOS-469.restored`` 的番号与关键词都会是 ``SNOS-469``。
    """
    normalized = unicodedata.normalize("NFKC", str(text or ""))

    def _replace(match):
        sep = match.group(1) or ""
        return sep if sep.isspace() else " "

    return _MARKER_RE.sub(_replace, normalized)


def find_matching_subtitle_files(video_path: Any) -> List[Path]:
    """发现与影片「同主文件名」的字幕文件；其他影片的字幕一律不认。

    - 支持 .srt/.ass/.ssa/.vtt/.sub/.idx；
    - .idx 必须存在同名 .sub 才有效（大小写不敏感）。
    """
    video = Path(video_path)
    parent = video.parent
    try:
        if not parent.is_dir():
            return []
        entries = sorted(p for p in parent.iterdir() if p.is_file())
    except OSError:
        return []
    stem = video.stem.casefold()
    names_lower = {p.name.casefold() for p in entries}
    found: List[Path] = []
    for child in entries:
        ext = child.suffix.lower()
        if ext not in SUBTITLE_EXTS:
            continue
        if child.stem.casefold() != stem:
            continue
        if ext == ".idx" and (child.stem + ".sub").casefold() not in names_lower:
            continue
        found.append(child)
    return found


def attributes_for_video(video_path: Any) -> VideoAttributes:
    """综合文件名标记 + 同名字幕检测，生成结构化属性。"""
    from .naming import derive_query  # 局部导入，避免 naming <-> 本模块循环导入

    video = Path(video_path)
    stem = video.stem
    cracked, subtitle_from_name, markers = detect_filename_attributes(stem)
    sidecars = find_matching_subtitle_files(video)
    subtitle_from_file = bool(sidecars)
    has_subtitle = bool(subtitle_from_name or subtitle_from_file)
    if subtitle_from_name and subtitle_from_file:
        source = "both"
    elif subtitle_from_name:
        source = "filename"
    elif subtitle_from_file:
        source = "sidecar"
    else:
        source = "none"
    labels: List[str] = []
    if has_subtitle:
        labels.append("中文字幕")
    if cracked:
        labels.append("破解")
    query, code, _year = derive_query(stem)
    return VideoAttributes(
        original_name=video.name,
        video_path=str(video),
        stem=stem,
        number=str(code or ""),
        search_keyword=str(query or code or ""),
        is_cracked=bool(cracked),
        has_chinese_subtitle=bool(has_subtitle),
        subtitle_source=source,
        watermark_labels=labels,
        sidecar_paths=[str(p) for p in sidecars],
        filename_markers=markers,
    )


def ensure_table(store: Any) -> bool:
    """幂等补齐 video_attributes 表（旧库兼容，不改变 schema 版本）。"""
    try:
        store.execute(VIDEO_ATTRIBUTES_DDL)
        store.execute(VIDEO_ATTRIBUTES_INDEX)
        return True
    except Exception:  # noqa: BLE001 - 属性持久化失败绝不影响刮削
        return False


def persist_attributes(store: Any, attrs: VideoAttributes, task_id: int = 0,
                       video_path: str = "") -> bool:
    """把属性写入 SQLite（失败只返回 False，不抛异常）。"""
    if store is None or attrs is None:
        return False
    try:
        if not ensure_table(store):
            return False
        store.execute(
            "INSERT OR REPLACE INTO video_attributes "
            "(task_id, video_path, original_name, number, search_keyword, is_cracked, "
            "has_chinese_subtitle, subtitle_source, watermark_labels, sidecar_paths, detected_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                int(task_id or 0),
                str(video_path or attrs.video_path or ""),
                str(attrs.original_name or ""),
                str(attrs.number or ""),
                str(attrs.search_keyword or ""),
                1 if attrs.is_cracked else 0,
                1 if attrs.has_chinese_subtitle else 0,
                str(attrs.subtitle_source or "none"),
                json.dumps(list(attrs.watermark_labels), ensure_ascii=False),
                ";".join(str(p) for p in attrs.sidecar_paths),
                _now(),
            ),
        )
        return True
    except Exception:  # noqa: BLE001
        return False


def get_attributes(store: Any, video_path: str = "", task_id: int = 0) -> Optional[Dict[str, Any]]:
    """读取已保存属性（不存在返回 None）。"""
    if store is None:
        return None
    try:
        if video_path:
            row = store.query_one(
                "SELECT * FROM video_attributes WHERE video_path=? ORDER BY task_id DESC LIMIT 1",
                (str(video_path),),
            )
        else:
            row = store.query_one(
                "SELECT * FROM video_attributes WHERE task_id=? ORDER BY rowid DESC LIMIT 1",
                (int(task_id or 0),),
            )
        if not row:
            return None
        data = dict(row)
        try:
            data["watermark_labels"] = json.loads(data.get("watermark_labels") or "[]")
        except (TypeError, ValueError):
            data["watermark_labels"] = []
        data["is_cracked"] = bool(data.get("is_cracked"))
        data["has_chinese_subtitle"] = bool(data.get("has_chinese_subtitle"))
        return data
    except Exception:  # noqa: BLE001
        return None


def normalize_labels(labels: Optional[Sequence[Any]]) -> List[str]:
    """水印标签归一化：只保留「破解 / 中文字幕」，固定顺序「中文字幕 + 破解」。"""
    values = {str(x).strip() for x in (labels or []) if str(x or "").strip()}
    result: List[str] = []
    if "中文字幕" in values:
        result.append("中文字幕")
    if "破解" in values:
        result.append("破解")
    return result
