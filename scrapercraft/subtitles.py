# -*- coding: utf-8 -*-
"""外挂字幕发现与关联（v0.9.0）：只登记，不修改/不移动字幕内容。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

SUBTITLE_EXTS = (".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx")
_LANG_MAP = {
    "zh": "zh", "chi": "zh", "chs": "zh", "sc": "zh", "zh-cn": "zh", "zh_cn": "zh",
    "cht": "zh-Hant", "tc": "zh-Hant", "zh-tw": "zh-Hant", "zh-hk": "zh-Hant", "big5": "zh-Hant",
    "en": "en", "eng": "en", "english": "en",
    "ja": "ja", "jp": "ja", "jpn": "ja", "japanese": "ja",
    "ko": "ko", "kor": "ko", "korean": "ko",
    "fr": "fr", "frp": "fr", "de": "de", "ger": "de", "es": "es", "spa": "es",
    "ru": "ru", "rus": "ru", "th": "th", "vi": "vi", "id": "id",
    "chs&eng": "zh-en", "zho": "zh",
}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class SubtitleFile:
    path: Path
    language: str = ""
    format: str = ""


def parse_language(suffix: str) -> str:
    text = str(suffix or "").strip().strip(".").lower()
    if not text:
        return ""
    if text in _LANG_MAP:
        return _LANG_MAP[text]
    for part in re.split(r"[._\-\s]+", text):
        if part in _LANG_MAP:
            return _LANG_MAP[part]
    if re.fullmatch(r"[a-z]{2,3}", text):
        return text
    return ""


def find_sidecar_subtitles(video_path: Any) -> List[SubtitleFile]:
    """发现与视频同目录、同主文件名（含语言后缀）的外挂字幕。"""
    video = Path(video_path)
    directory = video.parent
    stem = video.stem
    if not directory.is_dir():
        return []
    found: List[SubtitleFile] = []
    try:
        for child in sorted(directory.iterdir()):
            if not child.is_file():
                continue
            if child.suffix.lower() not in SUBTITLE_EXTS:
                continue
            name_lower = child.stem.lower()
            stem_lower = stem.lower()
            if name_lower != stem_lower and not name_lower.startswith(stem_lower + "."):
                # 也允许视频主名后接 _zh / -en 之类的常见写法
                if not (name_lower.startswith(stem_lower) and len(name_lower) > len(stem_lower)
                        and name_lower[len(stem_lower)] in "._-"):
                    continue
            suffix = child.stem[len(stem):] if len(child.stem) > len(stem) else ""
            # 原名大小写可能不同，按长度截取
            if child.stem.lower().startswith(stem.lower()):
                suffix = child.stem[len(stem):]
            found.append(SubtitleFile(path=child, language=parse_language(suffix.removeprefix(".")),
                                      format=child.suffix.lower().lstrip(".")))
    except OSError:
        return []
    return found


def sync_subtitles(store: Any, file_id: str, video_path: Optional[str] = None) -> Dict[str, Any]:
    """扫描并同步该媒体文件的外挂字幕记录（幂等；只登记，不移动/不修改文件）。"""
    fid = str(file_id or "")
    if not fid:
        return {"added": 0, "removed": 0, "total": 0}
    if not video_path:
        row = store.query_one("SELECT path FROM media_files WHERE file_id=?", (fid,))
        if not row:
            return {"added": 0, "removed": 0, "total": 0}
        video_path = str(row["path"])
    found = find_sidecar_subtitles(video_path)
    found_paths = {str(f.path) for f in found}
    try:
        existing = store.query("SELECT path FROM subtitles WHERE file_id=? AND source='sidecar'", (fid,))
    except Exception:  # noqa: BLE001
        return {"added": 0, "removed": 0, "total": 0}
    existing_paths = {str(r["path"]) for r in existing}
    added = 0
    removed = 0
    now = _now()
    with store._connect() as conn:  # noqa: SLF001
        for sub in found:
            if str(sub.path) in existing_paths:
                continue
            conn.execute(
                "INSERT OR IGNORE INTO subtitles (file_id, path, language, format, source, created_at) "
                "VALUES (?,?,?,?,?,?)",
                (fid, str(sub.path), sub.language, sub.format, "sidecar", now),
            )
            added += 1
        for stale in existing_paths - found_paths:
            conn.execute("DELETE FROM subtitles WHERE file_id=? AND path=? AND source='sidecar'",
                         (fid, stale))
            removed += 1
    total = len(found_paths)
    return {"added": added, "removed": removed, "total": total}


def list_subtitles(store: Any, file_id: str) -> List[Dict[str, Any]]:
    return store.query("SELECT * FROM subtitles WHERE file_id=? ORDER BY path", (str(file_id),))
