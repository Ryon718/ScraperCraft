# -*- coding: utf-8 -*-
"""整理成功后的源目录杂项清理：按用户关键词匹配并移入程序回收站（可恢复）。

安全边界：
- 只在影片整理成功并校验通过后调用；失败 / 跳过 / 取消的任务不触碰任何源文件；
- 只扫描当前影片所在源目录的顶层文件（不递归、不处理目录与符号链接）；
- 默认永远跳过视频、字幕、NFO 与 poster.jpg / fanart.jpg / thumb.jpg，以及正在整理的影片与其同名字幕；
- include_videos=True（设置页「同时清理匹配关键词的视频文件」，默认关闭）时视频文件可参与关键词清理，
  但当前整理的影片、其同名字幕、同批次其他待整理影片（由整理器通过 exclude_paths 传入）仍始终保护；
  字幕、NFO 与 poster/fanart/thumb 无论该开关如何都跳过；
- 关键词为文件名 NFKC + 大小写不敏感的任意子串匹配（逗号 / 分号 / 换行等分隔）；
- 不直接永久删除：移动到 data\\auto_deleted\\<时间戳>\\，可手动找回；同名目标自动追加序号不覆盖。
"""

from __future__ import annotations

import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from .config import LIBRARY_ASSETS, VIDEO_EXTS
from .paths import data_dir
from .poster_watermarks import match_keywords, parse_keywords
from .subtitles import SUBTITLE_EXTS

PROTECTED_ASSET_NAMES = {str(name).casefold() for name in LIBRARY_ASSETS}
PROTECTED_ASSET_NAMES.update({"poster.jpg", "fanart.jpg", "thumb.jpg"})


def default_quarantine_root() -> Path:
    """程序回收站根目录：data\\auto_deleted。"""
    return data_dir() / "auto_deleted"


def is_protected_file(path: Any, *, include_videos: bool = False) -> bool:
    """字幕、NFO 与固定海报资源永远不进入自动清理范围；视频默认保护，开启 include_videos 后放开。"""
    candidate = Path(path)
    ext = candidate.suffix.lower()
    if ext in SUBTITLE_EXTS or ext == ".nfo":
        return True
    if ext in VIDEO_EXTS:
        return not include_videos
    return candidate.name.casefold() in PROTECTED_ASSET_NAMES


def find_matching_files(source_dir: Any, keywords: Any, *,
                        exclude_paths: Iterable[Any] = (),
                        include_videos: bool = False,
                        ) -> List[Path]:
    """在源目录顶层查找文件名匹配任一关键词的杂项文件（只读，不移动）。

    ``exclude_paths`` 用于排除当前整理影片、同名字幕与同批次其他待整理影片等已知路径；
    ``include_videos=True`` 时视频文件也参与关键词匹配（当前影片仍由 exclude_paths 保护）。
    """
    words = parse_keywords(keywords)
    if not words:
        return []
    directory = Path(source_dir)
    try:
        if not directory.is_dir():
            return []
    except OSError:
        return []
    skip = set()
    for item in exclude_paths or ():
        try:
            skip.add(os.path.normcase(str(Path(item).resolve())))
        except OSError:
            continue
    try:
        children = sorted(directory.iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        return []
    matched: List[Path] = []
    for child in children:
        try:
            if child.is_symlink() or not child.is_file():
                continue
            resolved = child.resolve()
        except OSError:
            continue
        if os.path.normcase(str(resolved)) in skip:
            continue
        if is_protected_file(child, include_videos=include_videos):
            continue
        if match_keywords(child.name, words):
            matched.append(child)
    return matched


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    for index in range(2, 10000):
        candidate = path.with_name("%s (%d)%s" % (stem, index, suffix))
        if not candidate.exists():
            return candidate
    raise OSError("无法为回收站生成不冲突的文件名：%s" % path)


def _unique_dir(base_root: Path, stamp: str) -> Path:
    first = base_root / stamp
    if not first.exists():
        return first
    for index in range(2, 10000):
        candidate = base_root / ("%s_%d" % (stamp, index))
        if not candidate.exists():
            return candidate
    raise OSError("无法创建回收站时间目录：%s" % base_root)


def quarantine_files(files: Sequence[Any], *, root: Any = None,
                     timestamp: str = "") -> Dict[str, Any]:
    """把匹配文件逐个移动到程序回收站目录，返回移动结果（不永久删除）。

    返回 {"destination": 回收目录, "moved": [原路径...], "failed": [(原路径, 错误)...]}；
    单个文件失败只记录，不影响其他文件；没有可移动文件时不创建目录。
    """
    sources = [Path(item) for item in (files or []) if str(item or "").strip()]
    result: Dict[str, Any] = {"destination": "", "moved": [], "failed": []}
    if not sources:
        return result
    base_root = Path(root) if str(root or "").strip() else default_quarantine_root()
    stamp = str(timestamp or "").strip() or datetime.now().strftime("%Y%m%d_%H%M%S")
    try:
        base_root.mkdir(parents=True, exist_ok=True)
        dest_dir = _unique_dir(base_root, stamp)
        dest_dir.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        result["failed"] = [(str(src), str(exc)) for src in sources]
        return result
    result["destination"] = str(dest_dir)
    for src in sources:
        try:
            if not src.is_file() or src.is_symlink():
                raise FileNotFoundError("文件不存在或不是普通文件")
            dst = _unique_path(dest_dir / src.name)
            shutil.move(str(src), str(dst))
        except Exception as exc:  # noqa: BLE001 - 单个文件失败不影响其他清理项
            result["failed"].append((str(src), str(exc)))
        else:
            result["moved"].append(str(src))
    if not result["moved"]:
        # 全部失败时不留空目录
        try:
            dest_dir.rmdir()
            result["destination"] = ""
        except OSError:
            pass
    return result
