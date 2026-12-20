# -*- coding: utf-8 -*-
"""批量任务的扫描与状态统计（纯逻辑、与数据源无关）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from .config import VIDEO_EXTS
from .naming import derive_query

STATUS_PENDING = "待搜索"
STATUS_SEARCHING = "搜索中"
STATUS_CONFIRM = "待确认"
STATUS_SCRAPING = "刮削中"
STATUS_SUCCESS = "成功"
STATUS_FAILED = "失败"
STATUS_UNMATCHED = "未匹配"
STATUS_SKIPPED = "跳过"

STATUS_COLORS = {
    STATUS_PENDING: "#1565c0",
    STATUS_SEARCHING: "#1565c0",
    STATUS_SCRAPING: "#1565c0",
    STATUS_CONFIRM: "#b26a00",
    STATUS_SUCCESS: "#1a7f37",
    STATUS_FAILED: "#c62828",
    STATUS_UNMATCHED: "#757575",
    STATUS_SKIPPED: "#757575",
}

RETRYABLE = (STATUS_FAILED, STATUS_UNMATCHED)


@dataclass
class BatchTask:
    video: Path
    query: str
    code: str = ""
    guessed_year: str = ""
    status: str = STATUS_PENDING
    candidates: List[object] = field(default_factory=list)
    selected: Optional[object] = None
    error: str = ""
    base_name: str = ""
    written: List[str] = field(default_factory=list)
    missing: List[str] = field(default_factory=list)


def scan_videos(root) -> List[Path]:
    """递归扫描影片目录下的视频文件（跳过 . 开头的隐藏文件）。"""
    root = Path(root)
    found: List[Path] = []
    for p in root.rglob("*"):
        try:
            if not p.is_file():
                continue
        except OSError:
            continue
        if p.suffix.lower() not in VIDEO_EXTS:
            continue
        if p.name.startswith(".") or p.name.startswith("._"):
            continue
        found.append(p)
    found.sort(key=lambda x: str(x).lower())
    return found


class BatchState:
    def __init__(self, root=None, tasks: Optional[List[BatchTask]] = None,
                 provider: str = "") -> None:
        self.root = Path(root) if root else None
        self.provider = provider
        self.tasks: List[BatchTask] = list(tasks or [])

    @classmethod
    def from_folder(cls, root, provider: str = "") -> "BatchState":
        state = cls(root, provider=provider)
        for path in scan_videos(root):
            query, code, year = derive_query(path.stem)
            state.tasks.append(BatchTask(video=path, query=query, code=code, guessed_year=year))
        return state

    def stats(self) -> Dict[str, int]:
        counts = {
            "total": len(self.tasks), "success": 0, "failed": 0,
            "pending": 0, "unmatched": 0, "skipped": 0, "processing": 0,
        }
        for t in self.tasks:
            if t.status == STATUS_SUCCESS:
                counts["success"] += 1
            elif t.status == STATUS_FAILED:
                counts["failed"] += 1
            elif t.status == STATUS_UNMATCHED:
                counts["unmatched"] += 1
            elif t.status == STATUS_SKIPPED:
                counts["skipped"] += 1
            elif t.status == STATUS_CONFIRM:
                counts["pending"] += 1
            elif t.status == STATUS_SCRAPING:
                counts["processing"] += 1
        # 待确认 / 刮削中 视为已搜索完成的进度（与“3 / 5 成功2 失败0 待确认1”的口径一致）
        counts["processed"] = (
            counts["success"] + counts["failed"] + counts["unmatched"]
            + counts["skipped"] + counts["pending"] + counts["processing"]
        )
        return counts

    def next_confirm_index(self, after: int = -1) -> Optional[int]:
        n = len(self.tasks)
        for step in range(1, n + 1):
            idx = (after + step) % n
            if self.tasks[idx].status == STATUS_CONFIRM:
                return idx
        return None

    def reset_retryable(self) -> int:
        """把失败 / 未匹配的任务重置为待搜索，返回数量。"""
        count = 0
        for t in self.tasks:
            if t.status in RETRYABLE:
                t.status = STATUS_PENDING
                t.error = ""
                t.candidates = []
                t.selected = None
                count += 1
        return count

    def report(self) -> Dict:
        def _candidate_to_dict(c):
            if c is None:
                return None
            if hasattr(c, "__dict__"):
                return {k: v for k, v in c.__dict__.items() if isinstance(v, (str, int, float, bool, type(None)))}
            return c

        return {
            "root": str(self.root or ""),
            "provider": self.provider,
            "stats": self.stats(),
            "tasks": [
                {
                    "video": str(t.video),
                    "query": t.query,
                    "code": t.code,
                    "guessed_year": t.guessed_year,
                    "status": t.status,
                    "error": t.error,
                    "selected": _candidate_to_dict(t.selected),
                    "base_name": t.base_name,
                    "written": t.written,
                    "missing": t.missing,
                }
                for t in self.tasks
            ],
        }
