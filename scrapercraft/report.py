# -*- coding: utf-8 -*-
"""失败任务导出（CSV）。

不依赖界面：GUI 与测试共用同一实现。
CSV 使用 UTF-8 带 BOM（utf-8-sig），Windows Excel 直接双击打开不乱码。
"""

from __future__ import annotations

import csv
import io
import os
from pathlib import Path
from typing import Any, Dict, List, Sequence

from .config import VIDEO_EXTS
from .taskstore import STATUS_LABELS

FAILURE_CSV_HEADERS: List[str] = [
    "ID",
    "原始视频文件名",
    "原始文件路径",
    "识别番号",
    "搜索关键词",
    "失败原因",
    "错误详情",
    "当前状态",
    "失败时间",
    "最近数据源",
    "匹配影片",
    "输出路径",
    "尝试次数",
    "创建时间",
]


def failure_row_values(task: Dict[str, Any]) -> List[str]:
    """把一条任务记录转换为 CSV 行（字段顺序与 FAILURE_CSV_HEADERS 一致）。"""
    video_path = str(task.get("video_path") or "")
    return [
        str(task.get("id") or ""),
        Path(video_path).name if video_path else "",
        video_path,
        str(task.get("code") or ""),
        str(task.get("query") or ""),
        str(task.get("failure_reason") or ""),
        str(task.get("error_detail") or ""),
        STATUS_LABELS.get(str(task.get("status") or ""), str(task.get("status") or "")),
        str(task.get("updated_at") or ""),
        str(task.get("provider") or ""),
        str(task.get("matched_title") or task.get("movie_title") or ""),
        str(task.get("output_path") or ""),
        str(task.get("attempts") if task.get("attempts") is not None else ""),
        str(task.get("created_at") or ""),
    ]


def failure_rows_to_csv(rows: Sequence[Dict[str, Any]]) -> str:
    """生成 CSV 文本（不含 BOM）。"""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(FAILURE_CSV_HEADERS)
    for task in rows or []:
        writer.writerow(failure_row_values(task))
    return buf.getvalue()


def export_failures_csv(path, rows: Sequence[Dict[str, Any]]) -> int:
    """把失败任务写成 CSV 文件（UTF-8 BOM，原子写入），返回导出的行数。"""
    target = Path(path)
    if target.suffix.lower() in VIDEO_EXTS:
        raise ValueError("拒绝把报告写入视频文件扩展名：%s" % target.name)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = failure_rows_to_csv(rows)
    tmp = target.with_name(target.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write("\ufeff")
        fh.write(text)
    os.replace(str(tmp), str(target))
    return len(list(rows or []))
