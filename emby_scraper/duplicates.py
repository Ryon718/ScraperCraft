# -*- coding: utf-8 -*-
"""重复文件检测与同作品多版本视图（v0.9.0）。

**只报告，绝不删除任何文件。** 相同文件（大小一致 + 采样指纹一致，可选全量 SHA1）
与同作品不同版本（分辨率/编码/时长不同）严格区分。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .config import VIDEO_EXTS


def _fingerprint(path: Path) -> str:
    try:
        from .organizer import _file_fingerprint
        return str(_file_fingerprint(path))
    except Exception:  # noqa: BLE001
        try:
            st = path.stat()
            with open(str(path), "rb") as fh:
                head = fh.read(1024 * 1024)
            return hashlib.sha1(("%d:%s" % (st.st_size, head[:64])).encode("utf-8")).hexdigest()
        except OSError:
            return ""


def _full_sha1(path: Path) -> str:
    h = hashlib.sha1()
    with open(str(path), "rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def find_exact_duplicates(paths: Iterable[Any], full_hash: bool = False) -> List[List[Path]]:
    """返回内容相同的文件组（每组 ≥2 个文件）；只读，不删除。"""
    by_size: Dict[int, List[Path]] = {}
    for raw in paths or []:
        p = Path(str(raw))
        try:
            if p.is_file() and p.suffix.lower() in VIDEO_EXTS:
                by_size.setdefault(int(p.stat().st_size), []).append(p)
        except OSError:
            continue
    groups: List[List[Path]] = []
    for size, items in sorted(by_size.items()):
        if size <= 0 or len(items) < 2:
            continue
        by_fp: Dict[str, List[Path]] = {}
        for p in items:
            try:
                fp = _full_sha1(p) if full_hash else _fingerprint(p)
            except OSError:
                continue
            if fp:
                by_fp.setdefault(fp, []).append(p)
        for same in by_fp.values():
            if len(same) >= 2:
                groups.append(sorted(same))
    return groups


def find_work_versions(store: Any, work_id: str) -> List[Dict[str, Any]]:
    """同一 Work 关联的多个媒体文件/版本（含分辨率、编码、时长、码率、大小）。"""
    rows = store.query(
        "SELECT file_id, work_id, task_id, path, size, mtime, role, status, width, height, "
        "duration, video_codec, audio_codec, container, bit_rate, probe_json, updated_at "
        "FROM media_files WHERE work_id=? ORDER BY path", (str(work_id),),
    )
    return rows


def build_duplicate_report(store: Any, root: Optional[Any] = None,
                           full_hash: bool = False) -> Dict[str, Any]:
    """扫描目录（若提供）报告重复文件 + 数据库中同 Work 多版本（只读）。"""
    report: Dict[str, Any] = {"scanned": 0, "exact_duplicates": [], "work_versions": {}}
    if root is not None:
        base = Path(str(root))
        paths: List[Path] = []
        if base.is_dir():
            try:
                for p in sorted(base.rglob("*")):
                    if p.is_file() and p.suffix.lower() in VIDEO_EXTS:
                        paths.append(p)
            except OSError:
                paths = []
        report["scanned"] = len(paths)
        report["exact_duplicates"] = [
            [str(p) for p in group] for group in find_exact_duplicates(paths, full_hash=full_hash)
        ]
    try:
        version_rows = store.query(
            "SELECT work_id, COUNT(*) AS n FROM media_files WHERE work_id IS NOT NULL AND work_id<>'' "
            "GROUP BY work_id HAVING COUNT(*)>1",
        )
        for row in version_rows:
            wid = str(row["work_id"])
            report["work_versions"][wid] = find_work_versions(store, wid)
    except Exception:  # noqa: BLE001
        pass
    return report
