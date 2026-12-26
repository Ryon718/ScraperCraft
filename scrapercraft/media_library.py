# -*- coding: utf-8 -*-
"""媒体库登记、探测/字幕后处理与增量扫描（v0.9.0）。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from . import subtitles as subtitle_utils
from .media_info import ProbeResult, probe_video, update_media_probe
from .workstore import register_media_file as _register_media_file


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def register_media_file(store: Any, work_id: str, path: Any, task_id: Optional[int] = None,
                        **kwargs: Any) -> Optional[str]:
    return _register_media_file(store, work_id, str(path), task_id, **kwargs)


def _find_nfo_near_video(video_path: Any) -> Optional[Path]:
    """定位影片旁已写好的 NFO：优先同目录 movie.nfo，其次同名 .nfo。"""
    video = Path(video_path)
    candidates = (video.parent / "movie.nfo", video.with_suffix(".nfo"))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def backfill_tech_info(video_path: Any, result: Any) -> Dict[str, Any]:
    """把 ffprobe 结果回填到影片旁 NFO（方案 B 核心，失败不影响主流程）。"""
    nfo = _find_nfo_near_video(video_path)
    if nfo is None:
        return {"updated": False, "reason": "nfo_not_found"}
    try:
        from .nfo import merge_probe_into_nfo
        return merge_probe_into_nfo(nfo, result)
    except Exception as exc:  # noqa: BLE001
        return {"updated": False, "reason": str(exc) or exc.__class__.__name__}


def after_scrape_success(store: Any, task_id: int, target_video: Any,
                         work_id: Optional[str] = None,
                         probe: bool = True, meta: Any = None) -> Dict[str, Any]:
    """整理成功后的媒体登记 / ffprobe（可选）/ 字幕关联；任何失败都不影响刮削结果。"""
    out: Dict[str, Any] = {"file_id": None, "probe_ok": False, "subtitles": None}
    try:
        path = str(target_video or "")
        if not path:
            return out
        row = store.query_one("SELECT file_id, work_id FROM media_files WHERE path=?", (path,))
        if row is not None:
            file_id = str(row["file_id"])
            wid = work_id or (row.get("work_id") or None)
            if wid and not row.get("work_id"):
                try:
                    store.execute("UPDATE media_files SET work_id=? WHERE file_id=?", (str(wid), file_id))
                except Exception:  # noqa: BLE001
                    pass
        else:
            wid = work_id
            if not wid and task_id is not None:
                trow = store.get(int(task_id))
                wid = (trow or {}).get("work_id") or None
            file_id = _register_media_file(store, wid, path, int(task_id) if task_id is not None else None)
        out["file_id"] = file_id
        if not file_id:
            return out
        # 演员资料库：按精确姓名（或已登记别名）关联，相似姓名绝不自动合并
        if meta is not None and work_id:
            try:
                from .people import PeopleManager
                pm = PeopleManager(store)
                seen_names = set()
                ord_idx = 0
                for name in list(getattr(meta, "actors", None) or []):
                    nm = str(name or "").strip()
                    if not nm or nm.casefold() in seen_names:
                        continue
                    seen_names.add(nm.casefold())
                    pid = pm.get_or_create(nm)
                    pm.link_work(str(work_id), pid, "actor", ord_idx)
                    ord_idx += 1
            except Exception:  # noqa: BLE001
                pass
        if probe:
            result: ProbeResult = probe_video(path)
            if result.ok:
                update_media_probe(store, file_id, result)
                # 方案 B：探测成功后把技术信息增量回填到影片旁 NFO（失败不影响整理）
                filled = backfill_tech_info(path, result)
                out["nfo_tech"] = filled
            out["probe_ok"] = bool(result.ok)
            out["probe_reason"] = result.reason
        out["subtitles"] = subtitle_utils.sync_subtitles(store, file_id, video_path=path)
    except Exception:  # noqa: BLE001
        pass
    return out


@dataclass
class ScanReport:
    new: List[str] = field(default_factory=list)
    changed: List[str] = field(default_factory=list)
    pending: List[str] = field(default_factory=list)
    unchanged: List[str] = field(default_factory=list)
    missing_files: List[str] = field(default_factory=list)
    scanned: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "scanned": self.scanned, "new": list(self.new), "changed": list(self.changed),
            "pending": list(self.pending), "unchanged": list(self.unchanged),
            "missing_files": list(self.missing_files),
            "counts": {"new": len(self.new), "changed": len(self.changed),
                       "pending": len(self.pending), "unchanged": len(self.unchanged),
                       "missing": len(self.missing_files)},
        }


def scan_incremental(store: Any, sources: Sequence[Any],
                     exclude_dirs: Optional[Sequence[str]] = None,
                     output_dir: str = "", recursive: bool = True) -> ScanReport:
    """增量扫描：新文件 / 变化文件 / 待处理 / 未变已完成 / 缺失已登记文件（只读扫描 + 标记 missing）。"""
    from . import pipeline
    report = ScanReport()
    videos = pipeline.collect_videos(sources, exclude_dirs, output_dir, recursive)
    report.scanned = len(videos)
    seen_keys = set()
    for video in videos:
        try:
            st = video.stat()
            size, mtime = int(st.st_size), float(st.st_mtime)
        except OSError:
            continue
        abs_path = os.path.normpath(os.path.abspath(str(video)))
        seen_keys.add(os.path.normcase(abs_path))
        task = store.get_by_path(abs_path)
        if task is None:
            report.new.append(abs_path)
            continue
        same = (int(task.get("file_size") or 0) == size
                and abs(float(task.get("file_mtime") or 0.0) - mtime) < 1e-6)
        if not same:
            report.changed.append(abs_path)
            continue
        status = task.get("status")
        output = str(task.get("output_path") or "")
        if status == "success" and output and os.path.isfile(output):
            report.unchanged.append(abs_path)
        elif status in ("failed", "confirm", "unmatched", "skipped", "pending"):
            report.pending.append(abs_path)
        else:
            report.pending.append(abs_path)

    # 已登记媒体文件缺失：标记 status='missing'（不删除记录、不删除任何文件）
    try:
        rows = store.query("SELECT file_id, path, status FROM media_files")
    except Exception:  # noqa: BLE001
        rows = []
    for row in rows:
        path = str(row.get("path") or "")
        if not path:
            continue
        if os.path.isfile(path):
            if str(row.get("status") or "") == "missing":
                try:
                    store.execute("UPDATE media_files SET status='active', updated_at=? WHERE file_id=?",
                                  (_now(), str(row["file_id"])))
                except Exception:  # noqa: BLE001
                    pass
            continue
        # 源目录里的任务视频已被移动时，media_files 记录的是目标路径；目标缺失才标 missing
        report.missing_files.append(path)
        if str(row.get("status") or "") != "missing":
            try:
                store.execute("UPDATE media_files SET status='missing', updated_at=? WHERE file_id=?",
                              (_now(), str(row["file_id"])))
            except Exception:  # noqa: BLE001
                pass
    return report


def process_incremental(store: Any, provider: Any, output_dir: str, report: ScanReport,
                        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
                        **kwargs: Any) -> Dict[str, Any]:
    """对增量扫描出的新文件 / 变化文件执行批量刮削（待处理任务可由失败中心重试）。"""
    from . import pipeline
    videos = [Path(p) for p in list(report.changed) + list(report.new)]
    if not videos:
        return {"total": 0, "done": 0, "success": 0, "failed": 0, "unmatched": 0,
                "confirm": 0, "skipped": 0, "stopped": False}
    return pipeline.process_batch(store, provider, videos, output_dir,
                                 on_event=on_event, **kwargs)
