# -*- coding: utf-8 -*-
"""影片整理器：按第一主演建演员目录，每部影片独立文件夹，安全移动。

目录结构：
    <输出目录>/<第一主演>/<番号 演员名>/
        <原始视频文件名>        （绝不修改视频文件名）
        movie.nfo
        poster.jpg
        fanart.jpg
        thumb.jpg

安全原则：
- 只归入第一主演目录，不复制、不硬链接、不为其他演员创建副本；
- 第一主演支持“演员别名映射”（原始名 -> 标准目录名）；
- 目标目录已存在时按策略处理：fail（默认，交人工）/ suffix（番号 演员名 (2)）/ overwrite（先备份旧目录）/
  skip（跳过本片，源文件保留）；图形界面可在冲突时弹窗询问并展示已有目录内容；
- NFO 与必需图片全部写入并通过校验后，才移动视频；
- 移动前检查输出目录可写与跨盘剩余空间；跨盘使用分块复制 + 进度回调 + 可取消 + 大小/快速哈希校验；
- 视频移动失败或移动后校验失败时回滚，保留/还原源文件（覆盖模式下同时恢复旧目录）；
- 删除源视频前必须确认另一位置存在通过大小 + 采样指纹校验的有效副本；任何含视频的目标目录
  都不允许被清理（回滚失败时保留目标并报告路径，绝不删除可能为唯一副本的文件）；
- 原视频文件名永远不变，目录名对 Windows 非法字符做安全清理。
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
import time
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from . import engine, nfo_filters, poster_crops, poster_watermarks, source_cleanup, subtitles
from .config import LIBRARY_ASSETS, VIDEO_EXTS
from .models import Metadata
from .naming import extract_code, sanitize_filename
from .providers.base import BaseProvider
from .taskstore import FAIL_CONFLICT, FAIL_IMAGE, FAIL_MOVE, FAIL_NFO

UNKNOWN_ACTOR = "未知演员"
FALLBACK_TITLE = "未命名影片"
MAX_ACTOR_LEN = 60
MAX_TITLE_LEN = 80
MOVE_CHUNK_SIZE = 4 * 1024 * 1024          # 跨盘复制分块大小：4MB
MOVE_SPACE_MARGIN = 32 * 1024 * 1024       # 目标盘至少保留的余量：32MB
HASH_SAMPLE_SIZE = 1024 * 1024             # 快速校验采样：首/中/尾各 1MB

Logger = Optional[Callable[[str], None]]
ProgressCallback = Optional[Callable[[int, int], None]]
CancelCallback = Optional[Callable[[], bool]]
ConflictResolver = Optional[Callable[[Dict[str, Any]], str]]


class MoveCancelled(Exception):
    """移动过程中用户取消了操作（源文件保留，目标临时文件清理）。"""


class MoveError(OSError):
    """带状态信息的移动失败异常。

    调用方必须根据 source_deleted / target_exists 判断能否清理，禁止把所有移动失败
    都当作“源文件仍在”处理（同盘重命名成功后再校验失败时源已不存在）。
    """

    def __init__(self, message: str, *, stage: str = "",
                 source_deleted: bool = False, target_exists: bool = False,
                 target_verified: bool = False, target_is_only_copy: bool = False) -> None:
        super().__init__(message)
        self.stage = stage
        self.source_deleted = bool(source_deleted)
        self.target_exists = bool(target_exists)
        self.target_verified = bool(target_verified)
        self.target_is_only_copy = bool(target_is_only_copy)
        self.detail = str(message)


@dataclass
class OrganizeOutcome:
    ok: bool
    actor: str = ""
    movie_title: str = ""
    target_dir: Optional[Path] = None
    target_video: Optional[Path] = None
    reason: str = ""
    detail: str = ""
    rollback: bool = False
    written: List[str] = field(default_factory=list)
    # 随影片一并移动到目标目录的同名外挂字幕（主名跟随视频重命名；失败时只记日志、源字幕保留）。
    subtitles: List[str] = field(default_factory=list)
    # 整理成功后按关键词移入程序回收站（data\auto_deleted）的源目录杂项文件。
    cleaned_files: List[str] = field(default_factory=list)
    skipped: bool = False
    conflict_decision: str = ""
    # P0 安全状态：失败后源/目标文件是否保留，便于上层记录与人工处理
    source_preserved: bool = True
    target_preserved: bool = False
    rollback_verified: bool = False
    target_has_only_copy: bool = False


# ------------------------------------------------------------------ 演员与目录名
def _normalize_aliases(aliases) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not isinstance(aliases, dict):
        return out
    for raw, alias in aliases.items():
        src = str(raw or "").strip()
        dst = str(alias or "").strip()
        if src and dst:
            out[src] = dst
    return out


def resolve_actor_alias(name: str, aliases=None) -> str:
    """按演员别名映射解析标准名：先精确匹配，再忽略大小写匹配；未命中返回原名。"""
    raw = str(name or "").strip()
    table = _normalize_aliases(aliases)
    if not raw or not table:
        return raw
    if raw in table:
        return table[raw]
    lowered = {k.lower(): v for k, v in table.items()}
    return lowered.get(raw.lower(), raw)


_SITE_PREFIX_RE = re.compile(
    r"^(?:www\.)?[a-z0-9-]+\.(?:com|net|org|cn|tv|cc|me|xyz|top|vip|io|la|info|biz)[@._\-\s]*",
    re.I,
)
_CODE_CANDIDATE_RE = re.compile(r"^[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*$")
# 欧美数据源的「厂牌.年份.月份.日期」番号（ThePornDB 如 Vixen.26.10.14、AnalIntroductions.26.10.26）。
# 首段必须是字母开头的厂牌/站点名；后三段为年(2或4位)/月/日，避免把域名、分辨率等误当番号。
_WESTERN_DATE_CODE_RE = re.compile(
    r"^[A-Za-z][A-Za-z0-9]{0,39}"
    r"\.(?:19|20)?[0-9]{2}\.(?:0[1-9]|1[0-2])\.(?:0[1-9]|[12][0-9]|3[01])$"
)
_WESTERN_DATE_SEARCH_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"([A-Za-z][A-Za-z0-9]{0,39}"
    r"\.(?:19|20)?[0-9]{2}\.(?:0[1-9]|1[0-2])\.(?:0[1-9]|[12][0-9]|3[01]))"
    r"(?![A-Za-z0-9])"
)


def _extract_western_code(text: Any) -> str:
    """从文件名中提取欧美「厂牌.日期」番号（如 Vixen.26.10.14），保留原大小写。"""
    match = _WESTERN_DATE_SEARCH_RE.search(unicodedata.normalize("NFKC", str(text or "")))
    return match.group(1) if match else ""


def _setting_value(settings: Any, name: str, default: Any = None) -> Any:
    """读取 LibrarySettings / dict 中的字段；None 时返回默认值。"""
    if settings is None:
        return default
    if isinstance(settings, dict):
        return settings.get(name, default)
    return getattr(settings, name, default)


def clean_output_number(value: Any) -> str:
    """校验并归一化可作为整理文件名的番号。

    支持 JAV 番号（如 SSIS-001、FC2-PPV-1234567）与欧美数据源的
    「厂牌.日期」番号（如 Vixen.26.10.14、AnalIntroductions.26.10.26，保留原大小写）；
    其余含点号或其他非标准形式返回空串。
    """
    raw = unicodedata.normalize("NFKC", str(value or "")).strip()
    if not raw:
        return ""
    if "." in raw:
        return raw if _WESTERN_DATE_CODE_RE.fullmatch(raw) else ""
    raw = re.sub(r"\s+", "-", raw)
    if not _CODE_CANDIDATE_RE.fullmatch(raw):
        return ""
    if not re.search(r"[A-Za-z]", raw) or not re.search(r"\d", raw):
        return ""
    return raw


def output_base_number(meta: Metadata, video_path: Any) -> str:
    """整理文件名使用的番号：优先元数据番号，其次原始文件名中可识别的番号。"""
    meta_number = clean_output_number(getattr(meta, "number", ""))
    if meta_number:
        return meta_number
    video = Path(video_path)
    stem = unicodedata.normalize("NFKC", str(video.stem or ""))
    candidates: List[str] = []
    if "@" in stem:
        # 去掉站点前缀：www.98***.com@SSIS-001-C → SSIS-001-C
        candidates.append(stem.rsplit("@", 1)[-1])
    candidates.append(stem)
    for text in candidates:
        cleaned = _SITE_PREFIX_RE.sub("", text).strip(" @._-")
        try:
            from .video_attributes import strip_attribute_markers
            cleaned = strip_attribute_markers(cleaned)
        except Exception:  # noqa: BLE001 - 清理失败时保留原文继续识别
            pass
        code = clean_output_number(extract_code(cleaned))
        if not code:
            code = clean_output_number(_extract_western_code(cleaned))
        if code:
            return code
    return ""


def output_video_name(meta: Metadata, video_path: Any, labels: Any = None, *,
                      rename_by_number: bool = True) -> str:
    """整理后的视频文件名：<番号><水印后缀><原扩展名>。

    - 去掉番号前的前缀（站点域名 / 发布组等）；
    - 支持 JAV 番号与欧美「厂牌.日期」番号（如 Vixen.26.10.14 → Vixen.26.10.14-C）；
    - 水印标签映射：破解 -U、中文字幕 -C、LTX -LTX（顺序 -U-C-LTX）；
    - 关闭重命名、无可靠番号或无法识别的非标准编号时保留原文件名。
    """
    video = Path(video_path)
    if not rename_by_number:
        return video.name
    base = output_base_number(meta, video)
    if not base:
        return video.name
    suffix = poster_watermarks.filename_suffix(labels)
    stem = sanitize_filename(base + suffix, max_length=150, fallback=base)
    return stem + video.suffix


def subtitle_target_name(subtitle_path: Any, old_video_stem: str, new_video_stem: str) -> str:
    """字幕随视频重命名：保留语言/格式后缀（如 .zh.ass），仅替换视频主名部分。"""
    sub = Path(subtitle_path)
    stem = str(sub.stem or "")
    suffix = ""
    if old_video_stem and stem.lower().startswith(str(old_video_stem).lower()):
        suffix = stem[len(str(old_video_stem)):]
    target_stem = sanitize_filename(str(new_video_stem) + suffix, max_length=150,
                                    fallback=str(new_video_stem))
    return target_stem + sub.suffix


def actor_folder_name(meta: Metadata, aliases=None) -> str:
    """取演员列表原始顺序的第一位演员作为目录名；支持别名映射；空/缺失归入“未知演员”。"""
    for item in list(meta.actors or []):
        name = str(item or "").strip()
        if name:
            mapped = resolve_actor_alias(name, aliases) or name
            return sanitize_filename(mapped, max_length=MAX_ACTOR_LEN, fallback=UNKNOWN_ACTOR)
    return UNKNOWN_ACTOR


def movie_folder_name(meta: Metadata, video_path=None, actor_aliases=None) -> str:
    """影片目录名：优先“番号 演员名”（只取第一位演员，支持别名映射）；
    缺少番号时回退到影片标题，再回退到原始文件名。不再使用片名作为目录名。"""
    number = str(getattr(meta, "number", "") or "").strip()
    actor = ""
    if number:
        for item in list(meta.actors or []):
            name = str(item or "").strip()
            if name:
                actor = resolve_actor_alias(name, actor_aliases) or name
                break
        name = ("%s %s" % (number, actor)).strip() if actor else number
        return sanitize_filename(name, max_length=MAX_TITLE_LEN, fallback=FALLBACK_TITLE)
    title = (meta.title or "").strip() or (meta.original_title or "").strip()
    if not title and video_path is not None:
        title = Path(video_path).stem
    return sanitize_filename(title, max_length=MAX_TITLE_LEN, fallback=FALLBACK_TITLE)


def _next_available_target(actor_dir: Path, base_title: str) -> Tuple[str, Path]:
    """返回当前可用的 (目录名, 路径)：目录名不存在时用原名，否则尝试“番号 演员名 (2)”…"""
    first = actor_dir / base_title
    if not first.exists():
        return base_title, first
    for n in range(2, 1000):
        suffix = " (%d)" % n
        trimmed = (base_title[: MAX_TITLE_LEN - len(suffix)] or FALLBACK_TITLE[: max(1, MAX_TITLE_LEN - len(suffix))]).rstrip(" .")
        candidate = sanitize_filename((trimmed or FALLBACK_TITLE) + suffix,
                                      max_length=MAX_TITLE_LEN, fallback=FALLBACK_TITLE)
        path = actor_dir / candidate
        if not path.exists():
            return candidate, path
    fallback = "%s (%s)" % (base_title[:50], time.strftime("%H%M%S"))
    return fallback, actor_dir / fallback


def inspect_conflict(target_dir: Path, actor: str, movie_title: str, video_name: str,
                     src_size: int, actor_dir: Path) -> Dict[str, Any]:
    """收集冲突信息（已有目录列表、大小、建议的新目录名），供界面展示与决策。"""
    target_dir = Path(target_dir)
    entries: List[Dict[str, Any]] = []
    total = 0
    try:
        children = sorted(target_dir.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        children = []
    for child in children[:200]:
        try:
            is_dir = child.is_dir()
            size = 0 if is_dir else int(child.stat().st_size)
        except OSError:
            is_dir = False
            size = 0
        entries.append({"name": child.name, "size": size, "is_dir": is_dir})
        total += size
    suggested_title, suggested_dir = _next_available_target(Path(actor_dir), movie_title)
    return {
        "target_dir": str(target_dir),
        "actor": actor,
        "movie_title": movie_title,
        "video_name": video_name,
        "video_size": int(src_size),
        "existing_files": entries,
        "existing_total_size": total,
        "suggested_title": suggested_title,
        "suggested_dir": str(suggested_dir),
    }


# ------------------------------------------------------------------ 磁盘与移动
def _same_volume(src: Path, dst: Path) -> bool:
    try:
        return os.stat(str(src)).st_dev == os.stat(str(dst)).st_dev
    except OSError:
        return False


def _check_free_space(target_dir: Path, needed: int) -> None:
    """目标盘剩余空间检查：至少需要 文件大小 + 余量。"""
    try:
        free = shutil.disk_usage(str(target_dir)).free
    except OSError:
        return
    required = int(needed) + MOVE_SPACE_MARGIN
    if free < required:
        raise OSError(
            "目标磁盘剩余空间不足：至少需要 %.1f MB（文件 %.1f MB + 余量 %.1f MB），当前可用 %.1f MB"
            % (required / 1048576.0, needed / 1048576.0, MOVE_SPACE_MARGIN / 1048576.0, free / 1048576.0)
        )


def _file_fingerprint(path: Path, sample_size: int = HASH_SAMPLE_SIZE) -> str:
    """快速指纹：文件大小 + 首/中/尾各最多 1MB 内容的 SHA1，避免整文件重读。"""
    path = Path(path)
    size = path.stat().st_size
    hasher = hashlib.sha1()
    hasher.update(str(size).encode("ascii"))
    with open(str(path), "rb") as fh:
        hasher.update(fh.read(sample_size))
        if size > sample_size * 3:
            fh.seek(size // 2 - sample_size // 2)
            hasher.update(fh.read(sample_size))
        if size > sample_size:
            fh.seek(max(0, size - sample_size))
            hasher.update(fh.read(sample_size))
    return hasher.hexdigest()


def _fast_rename(src: Path, dst: Path) -> bool:
    """同盘原子重命名；跨盘或失败返回 False（由调用方走复制流程）。"""
    try:
        os.replace(str(src), str(dst))
        return True
    except OSError:
        return False


def _verify_copy(path: Path, expected_size: int, expected_fp: Optional[str] = None) -> List[str]:
    """校验副本存在、大小一致，并在提供 expected_fp 时校验采样指纹。"""
    path = Path(path)
    try:
        if not path.is_file():
            return ["副本不存在：%s" % path]
        actual_size = path.stat().st_size
    except OSError as exc:
        return ["副本不可读：%s（%s）" % (path, exc)]
    problems: List[str] = []
    if actual_size != int(expected_size):
        problems.append("副本大小不一致（期望 %d，实际 %d）：%s" % (int(expected_size), actual_size, path))
    if expected_fp:
        try:
            actual_fp = _file_fingerprint(path)
        except OSError as exc:
            problems.append("副本指纹读取失败：%s（%s）" % (path, exc))
        else:
            if actual_fp != expected_fp:
                problems.append("副本指纹不一致：%s" % path)
    return problems


def _has_video_files(directory: Path) -> bool:
    """目录内是否存在视频文件；无法确认时按“存在”处理（拒绝清理）。"""
    root = Path(directory)
    try:
        if not root.exists():
            return False
        if root.is_file():
            return root.suffix.lower() in VIDEO_EXTS
        for path in root.rglob("*"):
            try:
                if path.is_file() and path.suffix.lower() in VIDEO_EXTS:
                    return True
            except OSError:
                return True
    except OSError:
        return True
    return False


def _safe_cleanup_target(target_dir: Path, output_root: Path, actor: str) -> bool:
    """安全清理本次创建的目标目录：目录内发现任何视频文件即拒绝删除。

    返回 True 表示目标目录已不存在（可安全继续）；False 表示已拒绝/清理失败。
    """
    target = Path(target_dir)
    actor_dir = (Path(output_root) / actor) if output_root is not None and str(actor or "") else None
    if target.exists():
        if not target.is_dir() or _has_video_files(target):
            return False
        try:
            shutil.rmtree(str(target))
        except OSError:
            return False
        if target.exists():
            return False
    if actor_dir is not None:
        try:
            if actor_dir != target and actor_dir.is_dir() and not any(actor_dir.iterdir()):
                actor_dir.rmdir()
        except OSError:
            pass
    return True


def _safe_remove_staging(staging) -> bool:
    """暂存目录只应包含 NFO/图片；发现任何视频文件则拒绝清理。"""
    root = Path(staging)
    if not root.exists():
        return True
    if _has_video_files(root):
        return False
    shutil.rmtree(str(root), ignore_errors=True)
    return not root.exists()


def _cleanup_target(target_dir: Path, output_root: Path, actor: str) -> None:
    """兼容旧名称：始终走安全清理（含视频的目录拒绝删除）。"""
    _safe_cleanup_target(target_dir, output_root, actor)


def _safe_unlink_source(src: Path, dst: Path, src_size: int, src_fp: str) -> None:
    """删除源视频前必须校验目标副本；源状态不确定时保留双份。"""
    dst_problems = _verify_copy(dst, src_size, src_fp)
    if dst_problems:
        raise MoveError(
            "拒绝删除源文件：目标副本校验未通过：%s" % "；".join(dst_problems),
            stage="verify_before_unlink", source_deleted=False,
            target_exists=dst.exists(), target_verified=False)
    try:
        Path(src).unlink()
    except OSError as exc:
        src_present = False
        src_ok = False
        try:
            if Path(src).is_file():
                src_present = True
                src_ok = not _verify_copy(Path(src), src_size, src_fp)
        except OSError:
            src_present = False
            src_ok = False
        if src_present and src_ok:
            revoked = False
            try:
                Path(dst).unlink()
                revoked = not Path(dst).exists()
            except OSError:
                revoked = False
            raise MoveError(
                "删除源文件失败（源文件已确认完好；目标副本%s）：%s"
                % ("已撤销" if revoked else "撤销失败，已保留", exc),
                stage="unlink_source", source_deleted=False,
                target_exists=Path(dst).exists(), target_verified=True,
                target_is_only_copy=False) from exc
        raise MoveError(
            "删除源文件失败且无法确认源文件状态，已保留源与目标副本：%s" % exc,
            stage="unlink_source", source_deleted=False,
            target_exists=Path(dst).exists(), target_verified=True,
            target_is_only_copy=not (src_present and src_ok)) from exc


def _rollback_video(target_video: Path, source_video: Path,
                    src_size: int, src_fp: str) -> Tuple[bool, str]:
    """把目标视频校验移回源路径；失败时不删除任何文件。"""
    try:
        _move_file(Path(target_video), Path(source_video))
    except MoveCancelled:
        return False, "回滚移动被取消（已保留现有文件）"
    except Exception as exc:  # noqa: BLE001
        return False, "回滚移动失败：%s（已保留现有文件）" % exc
    problems = _verify_copy(Path(source_video), src_size, src_fp)
    if problems:
        return False, "回滚后源文件校验失败：%s" % "；".join(problems)
    return True, "已回滚，源文件已还原并通过校验"


def _move_file(src: Path, dst: Path, on_progress: ProgressCallback = None,
               cancel: CancelCallback = None,
               pause: CancelCallback = None) -> None:
    """把 src 移动到 dst。

    - 同盘：os.replace 瞬时完成；成功后必须校验目标，失败抛 MoveError 并保留目标（源已不存在）；
    - 跨盘：检查剩余空间 -> 4MB 分块复制到 .part（可回调进度、可取消、可在分块间暂停）-> fsync ->
      校验大小 + 快速指纹 -> 原子替换 -> 校验目标 -> 删除源（删源前已确认目标完整）。
    - 任一步失败都不删除可能包含唯一副本的文件；状态通过 MoveError 的字段告知调用方。
    - pause：返回 True 表示当前处于暂停状态；复制循环会在此阻塞等待（期间仍响应 cancel）。
    """
    src = Path(src)
    dst = Path(dst)
    if not src.is_file():
        raise FileNotFoundError("源文件不存在：%s" % src)
    if dst.exists():
        raise FileExistsError("目标文件已存在，拒绝覆盖：%s" % dst)
    src_size = src.stat().st_size
    try:
        src_fp = _file_fingerprint(src)
    except OSError as exc:
        raise MoveError("无法读取源文件校验指纹：%s" % exc, stage="precheck",
                        source_deleted=False, target_exists=False) from exc

    def emit_progress(done: int, total: int) -> None:
        if on_progress is None:
            return
        try:
            on_progress(int(done), int(total))
        except Exception:  # noqa: BLE001 - 进度回调异常不影响移动
            pass

    # 1) 同盘快速路径
    if _fast_rename(src, dst):
        problems = _verify_copy(dst, src_size, src_fp)
        if problems:
            raise MoveError(
                "同盘移动后目标校验失败（目标为唯一副本，已保留）：%s" % "；".join(problems),
                stage="verify_after_move", source_deleted=True,
                target_exists=dst.exists(), target_verified=False,
                target_is_only_copy=True)
        emit_progress(src_size, src_size)
        return
    if not src.exists():
        # os.replace 未报告成功但源已消失：仅在目标校验通过时视为成功，否则保留目标并报错
        if dst.is_file():
            problems = _verify_copy(dst, src_size, src_fp)
            if not problems:
                emit_progress(src_size, src_size)
                return
            raise MoveError(
                "移动源文件失败；源文件已不存在，目标校验未通过并已保留：%s" % "；".join(problems),
                stage="same_volume_rename", source_deleted=True,
                target_exists=True, target_verified=False, target_is_only_copy=True)
        raise MoveError("移动源文件失败：源文件已不存在", stage="same_volume_rename",
                        source_deleted=True, target_exists=False)

    # 2) 跨盘：空间检查 + 分块复制
    try:
        _check_free_space(dst.parent, src_size)
    except OSError as exc:
        raise MoveError(str(exc), stage="free_space", source_deleted=False,
                        target_exists=False) from exc
    tmp = dst.with_name(dst.name + ".part")
    try:
        if tmp.exists():
            tmp.unlink()
    except OSError:
        pass

    last_pct = -1
    last_time = 0.0

    def report(done: int, force: bool = False) -> None:
        nonlocal last_pct, last_time
        if on_progress is None:
            return
        pct = int(done * 100 / src_size) if src_size > 0 else 100
        now = time.monotonic()
        if force or pct - last_pct >= 1 or (now - last_time) >= 0.25:
            last_pct = pct
            last_time = now
            emit_progress(done, src_size)

    def _discard_tmp() -> None:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass

    try:
        try:
            with open(str(src), "rb") as fin, open(str(tmp), "wb") as fout:
                copied = 0
                while True:
                    if cancel is not None and cancel():
                        raise MoveCancelled("用户取消移动")
                    if pause is not None and pause():
                        # 暂停：在分块之间等待恢复；期间收到停止信号仍立即取消
                        while pause():
                            if cancel is not None and cancel():
                                raise MoveCancelled("用户取消移动")
                            time.sleep(0.1)
                        continue
                    chunk = fin.read(MOVE_CHUNK_SIZE)
                    if not chunk:
                        break
                    fout.write(chunk)
                    copied += len(chunk)
                    report(copied)
                fout.flush()
                try:
                    os.fsync(fout.fileno())
                except OSError:
                    pass
        except MoveCancelled:
            raise
        except OSError as exc:
            raise MoveError("复制视频失败：%s" % exc, stage="copy",
                            source_deleted=False, target_exists=dst.exists()) from exc

        part_problems = _verify_copy(tmp, src_size, src_fp)
        if part_problems:
            raise MoveError("复制后临时文件校验失败：%s" % "；".join(part_problems),
                            stage="verify_part", source_deleted=False,
                            target_exists=dst.exists())
        if dst.exists():
            raise FileExistsError("目标文件已存在，拒绝覆盖：%s" % dst)
        try:
            os.replace(str(tmp), str(dst))
        except OSError as exc:
            raise MoveError("定稿目标文件失败：%s" % exc, stage="replace_part",
                            source_deleted=False, target_exists=dst.exists()) from exc

        # 替换完成：删源前再次校验正式目标
        target_problems = _verify_copy(dst, src_size, src_fp)
        if target_problems:
            raise MoveError(
                "目标校验失败（源文件保留）：%s" % "；".join(target_problems),
                stage="post_verify", source_deleted=False,
                target_exists=dst.exists(), target_verified=False)
    except MoveCancelled:
        _discard_tmp()
        raise
    except MoveError:
        _discard_tmp()
        raise
    except Exception as exc:  # noqa: BLE001
        _discard_tmp()
        raise MoveError("移动视频失败：%s" % exc, stage="copy",
                        source_deleted=False, target_exists=dst.exists()) from exc

    # 3) 删除源文件：删前校验目标；删除失败时仅在源确认完好时撤销目标
    _safe_unlink_source(src, dst, src_size, src_fp)
    report(src_size, force=True)


def _backup_existing(target_dir: Path, actor_dir: Path, title: str) -> Path:
    """覆盖模式下把已有目标目录改名为同盘备份目录（瞬时、不改动内部文件）。"""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for i in range(100):
        backup = actor_dir / (".%s.bak-%s-%d" % (title[:40], stamp, i))
        if backup.exists():
            continue
        os.replace(str(target_dir), str(backup))
        if backup.is_dir() and not target_dir.exists():
            return backup
        # 状态异常：尝试把备份改名回原目标目录，避免旧目录被隐藏
        try:
            if backup.exists() and not target_dir.exists():
                os.replace(str(backup), str(target_dir))
        except OSError:
            pass
        raise OSError("备份已有目录后状态异常（备份=%s，目标=%s）" % (backup, target_dir))
    raise OSError("无法创建备份目录名")


def _snapshot_dir(root: Path) -> List[Tuple[str, int, int, str]]:
    """记录目录内文件的相对路径/大小/mtime_ns/视频指纹，用于确认备份未被外部改动。"""
    root = Path(root)
    entries: List[Tuple[str, int, int, str]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        st = path.stat()
        rel = path.relative_to(root).as_posix()
        fp = ""
        if path.suffix.lower() in VIDEO_EXTS:
            try:
                fp = _file_fingerprint(path)
            except OSError:
                fp = "ERROR"
        entries.append((rel, int(st.st_size), int(st.st_mtime_ns), fp))
    return entries


def _verify_target(target_dir: Path, target_video: Path, src_size: int,
                   required_assets=None) -> List[str]:
    problems: List[str] = []
    try:
        if not target_video.is_file():
            problems.append("目标视频不存在")
        elif target_video.stat().st_size != src_size:
            problems.append("目标视频大小与源文件不一致")
    except OSError as exc:
        problems.append("目标视频不可读：%s" % exc)
    for name in (tuple(required_assets) if required_assets is not None else LIBRARY_ASSETS):
        path = target_dir / name
        try:
            if not path.is_file() or path.stat().st_size <= 0:
                problems.append("缺少资源文件：%s" % name)
                continue
        except OSError:
            problems.append("资源文件不可读：%s" % name)
            continue
        if name == "movie.nfo":
            try:
                ET.parse(str(path))
            except ET.ParseError as exc:
                problems.append("NFO 无法解析：%s" % exc)
    return problems


@dataclass
class OrganizationPlan:
    """整理预览（只读计算结果，不创建/移动/删除任何文件）。"""

    actor: str = ""
    movie_title: str = ""
    target_dir: Optional[Path] = None
    conflict: bool = False
    suggested_title: str = ""
    suggested_dir: Optional[Path] = None
    source_size: int = 0
    free_space: int = 0
    same_volume: bool = True
    conflict_policy: str = "fail"
    existing_files: List[str] = field(default_factory=list)
    nfo_diff: List[str] = field(default_factory=list)
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "actor": self.actor,
            "movie_title": self.movie_title,
            "target_dir": str(self.target_dir) if self.target_dir is not None else "",
            "conflict": bool(self.conflict),
            "suggested_title": self.suggested_title,
            "suggested_dir": str(self.suggested_dir) if self.suggested_dir is not None else "",
            "source_size": int(self.source_size),
            "free_space": int(self.free_space),
            "same_volume": bool(self.same_volume),
            "cross_volume": not bool(self.same_volume),
            "conflict_policy": self.conflict_policy,
            "existing_files": list(self.existing_files),
            "nfo_diff": list(self.nfo_diff),
            "note": self.note,
        }


def plan_organization(meta: Metadata, video_path, output_root,
                      actor_aliases: Optional[Dict[str, str]] = None,
                      conflict_policy: str = "fail",
                      nfo_filter: Optional[Any] = None) -> OrganizationPlan:
    """只读计算整理目标目录、冲突、空间与 NFO 差异摘要；不触碰磁盘内容。"""
    meta, _filter_report = nfo_filters.apply_with_report(meta, nfo_filter)
    plan = OrganizationPlan(conflict_policy=str(conflict_policy or "fail"))
    video = Path(str(video_path or ""))
    out_root = Path(str(output_root or "")) if str(output_root or "").strip() else None
    if out_root is None:
        plan.note = "未设置整理输出目录"
        return plan
    plan.actor = actor_folder_name(meta, actor_aliases)
    plan.movie_title = movie_folder_name(meta, video, actor_aliases)
    actor_dir = out_root / plan.actor
    plan.target_dir = actor_dir / plan.movie_title
    try:
        if video.is_file():
            plan.source_size = int(video.stat().st_size)
        else:
            plan.note = "源视频不存在或不可读"
    except OSError as exc:
        plan.note = "无法读取源视频：%s" % exc
    probe = out_root
    try:
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        plan.free_space = int(shutil.disk_usage(str(probe)).free)
    except OSError:
        plan.free_space = 0
    try:
        if video.is_file():
            plan.same_volume = (os.stat(str(video)).st_dev == os.stat(str(probe)).st_dev)
        else:
            plan.same_volume = bool(_same_volume(video, out_root))
    except OSError:
        plan.same_volume = bool(_same_volume(video, out_root))
    if plan.target_dir.exists():
        plan.conflict = True
        try:
            plan.existing_files = sorted(p.name for p in plan.target_dir.iterdir())
        except OSError:
            plan.existing_files = []
        try:
            plan.suggested_title, plan.suggested_dir = _next_available_target(actor_dir, plan.movie_title)
        except OSError:
            plan.suggested_title, plan.suggested_dir = "", None
        nfo_path = plan.target_dir / "movie.nfo"
        if nfo_path.is_file():
            try:
                from . import nfo as nfo_utils
                plan.nfo_diff = [d.field for d in nfo_utils.diff_nfo(str(nfo_path), meta) if d.changed]
            except Exception:  # noqa: BLE001
                plan.nfo_diff = ["nfo_unreadable"]
    return plan


def organize_video(provider: BaseProvider, meta: Metadata, video_path,
                   output_root, log: Logger = None,
                   actor_aliases: Dict[str, str] = None,
                   conflict_policy: str = "fail",
                   conflict_resolver: ConflictResolver = None,
                   on_progress: ProgressCallback = None,
                   cancel: CancelCallback = None,
                   pause: CancelCallback = None,
                   lock_nfo: bool = True,
                   journal: Any = None,
                   batch_id: str = "",
                   task_id: Optional[int] = None,
                   work_id: str = "",
                   attributes: Optional[Any] = None,
                   crop_poster_from_fanart: bool = False,
                   poster_watermark: Optional[Any] = None,
                   nfo_filter: Optional[Any] = None,
                   protected_paths: Optional[Iterable[Any]] = None) -> OrganizeOutcome:
    """把一部影片刮削结果写入标准目录并移动视频。失败时源文件保留在原位置。

    pause 返回 True 时，跨盘复制会在分块之间暂停等待（仍响应 cancel）；
    lock_nfo=True 时 movie.nfo 写入 <lockdata>true</lockdata>。
    nfo_filter 开启时 NFO 排除导演 / 男演员，目录命名与 NFO 使用同一份过滤后的演员列表。
    protected_paths 为源目录清理时额外保护的路径（如批量任务中同批次其他待整理影片）。
    """
    log = log or (lambda _msg: None)
    meta, filter_report = nfo_filters.apply_with_report(meta, nfo_filter)
    for line in nfo_filters.report_lines(filter_report):
        log(line)
    rename_by_number = bool(_setting_value(poster_watermark, "organizer_rename_by_number", True))
    cleanup_enabled = bool(_setting_value(poster_watermark, "source_cleanup_enabled", False))
    cleanup_keywords = poster_watermarks.parse_keywords(
        _setting_value(poster_watermark, "source_cleanup_keywords", []))
    cleanup_include_videos = bool(
        _setting_value(poster_watermark, "source_cleanup_include_videos", False))
    video = Path(video_path)
    out_root = Path(output_root) if str(output_root or "").strip() else None
    actor = actor_folder_name(meta, actor_aliases)
    movie_title = movie_folder_name(meta, video, actor_aliases)
    # Provider 级图片角色策略：只有声明可选角色的数据源（如无独立背景图的站点）
    # 才不强制要求对应资源文件；默认仍为 movie.nfo / poster.jpg / fanart.jpg / thumb.jpg。
    required_assets = engine.required_library_assets(provider, meta)
    target_dir: Optional[Path] = (out_root / actor / movie_title) if out_root is not None else None
    backup_dir: Optional[Path] = None
    backup_snapshot: Optional[List[Tuple[str, int, int, str]]] = None
    conflict_decision = ""
    src_size = 0
    src_fp = ""

    def j_begin(action: str, **fields: Any) -> Optional[int]:
        if journal is None:
            return None
        try:
            fields.setdefault("task_id", task_id)
            fields.setdefault("work_id", str(work_id or ""))
            return journal.begin_op(batch_id, action=action, **fields)
        except Exception:  # noqa: BLE001 - 审计写入失败不影响整理安全流程
            return None

    def j_finish(op_id: Optional[int], state: str = "done", detail: str = "",
                 **fields: Any) -> None:
        if journal is None or op_id is None:
            return
        try:
            journal.finish_op(op_id, state, detail, **fields)
        except Exception:  # noqa: BLE001
            pass

    def _file_metrics(path: Path) -> Dict[str, Any]:
        try:
            st = path.stat()
            return {"size": int(st.st_size), "mtime": float(st.st_mtime),
                    "fingerprint": _file_fingerprint(path)}
        except OSError:
            return {}

    def restore_backup(allow_delete_target: bool = True) -> str:
        """失败时恢复覆盖模式下备份的旧目录；目标目录可能含唯一视频副本时禁止清理。"""
        nonlocal backup_dir
        if backup_dir is None:
            return ""
        op_restore = j_begin("restore_backup", src=str(backup_dir), dst=str(target_dir))
        if not allow_delete_target:
            j_finish(op_restore, "needs_review", "恢复跳过：目标目录可能含唯一视频副本，保留目标与备份")
            return "（旧目录备份位于：%s；目标目录可能含唯一视频副本，已保留目标与备份，请手动检查）" % backup_dir
        note = ""
        try:
            if target_dir is not None and target_dir.exists():
                if not _safe_cleanup_target(target_dir, out_root, actor):
                    j_finish(op_restore, "needs_review", "目标目录含视频或无法安全清理，保留备份")
                    return "（旧目录备份位于：%s；目标目录含视频或无法安全清理，已保留，请手动恢复）" % backup_dir
                if target_dir.parent is not None:
                    target_dir.parent.mkdir(parents=True, exist_ok=True)
            if backup_dir.exists():
                os.replace(str(backup_dir), str(target_dir))
                backup_dir = None
            j_finish(op_restore, "done", "旧目录备份已恢复")
        except OSError as exc:
            note = "（旧目录备份位于：%s，恢复失败：%s，请手动恢复）" % (backup_dir, exc)
            j_finish(op_restore, "failed", str(exc))
        return note

    def fail(reason: str, detail: str, rollback: bool = False,
             skipped: bool = False, decision: str = "",
             allow_restore_backup: bool = True,
             source_preserved: bool = True,
             target_preserved: bool = False,
             target_has_only_copy: bool = False) -> OrganizeOutcome:
        note = restore_backup(allow_delete_target=allow_restore_backup) if backup_dir is not None else ""
        return OrganizeOutcome(
            ok=False, actor=actor, movie_title=movie_title,
            reason=reason, detail=detail + note, rollback=rollback,
            rollback_verified=bool(rollback), skipped=skipped,
            conflict_decision=decision or conflict_decision,
            source_preserved=source_preserved,
            target_preserved=target_preserved,
            target_has_only_copy=target_has_only_copy,
        )

    if out_root is None:
        return fail(FAIL_MOVE, "未设置整理输出目录")

    # 1) 源视频存在且可读（同时记录大小与采样指纹，用于全程校验副本）
    try:
        if not video.is_file():
            raise FileNotFoundError("源视频不存在")
        src_size = video.stat().st_size
        with open(str(video), "rb") as fh:
            fh.read(1)
        src_fp = _file_fingerprint(video)
    except OSError as exc:
        return fail(FAIL_MOVE, "源视频不存在或不可读：%s" % exc)

    # 1.5) 发现同目录外挂字幕（与影片同主名，含 .zh / .chs / .en 等语言后缀）：
    #      等视频与资源全部落地并校验通过后再一并移动，失败/回滚时不触碰源字幕。
    sidecar_subtitles: List[Path] = []
    try:
        sidecar_subtitles = [item.path for item in subtitles.find_sidecar_subtitles(video)]
    except Exception as exc:  # noqa: BLE001 - 字幕发现失败不影响影片整理
        log("查找同名字幕失败（不影响影片整理）：%s" % exc)
    if sidecar_subtitles:
        log("发现同名字幕 %d 个（将随影片一并移动）：%s" % (
            len(sidecar_subtitles), "、".join(p.name for p in sidecar_subtitles)))

    # 2) 输出目录可写 + 跨盘剩余空间预检
    try:
        out_root.mkdir(parents=True, exist_ok=True)
        if not out_root.is_dir():
            raise OSError("不是有效目录")
        if not _same_volume(video, out_root):
            _check_free_space(out_root, src_size)
    except OSError as exc:
        return fail(FAIL_MOVE, "输出目录不可用或空间不足：%s（源文件保留在原位置）" % exc)

    actor_dir = out_root / actor
    target_dir = actor_dir / movie_title

    # 3) 目标目录冲突处理（不覆盖已有影片；由策略或界面回调决定）
    if target_dir.exists():
        decision = str(conflict_policy or "fail").strip().lower()
        if conflict_resolver is not None:
            try:
                info = inspect_conflict(target_dir, actor, movie_title, video.name, src_size, actor_dir)
                decision = str(conflict_resolver(info) or "fail").strip().lower()
            except Exception as exc:  # noqa: BLE001 - 回调失败按不处理处理，保证安全
                log("冲突选择回调异常，按“暂不处理”处理：%s" % exc)
                decision = "fail"
        if decision not in ("overwrite", "suffix", "skip", "fail"):
            decision = "fail"
        conflict_decision = decision
        log("目标目录已存在：%s（处理方式：%s）" % (target_dir, decision))
        if decision == "skip":
            return fail(FAIL_CONFLICT, "目标目录已存在，已选择跳过（源文件保留在原位置）：%s" % target_dir,
                        skipped=True, decision="skip")
        if decision == "fail":
            return fail(FAIL_CONFLICT, "目标目录已存在，已停止移动（不覆盖已有影片）：%s" % target_dir,
                        decision="fail")
        if decision == "suffix":
            movie_title, target_dir = _next_available_target(actor_dir, movie_title)
            log("目标目录已存在，改用新目录：%s" % target_dir)
        elif decision == "overwrite":
            try:
                actor_dir.mkdir(parents=True, exist_ok=True)
                backup_dir = _backup_existing(target_dir, actor_dir, movie_title)
                try:
                    backup_snapshot = _snapshot_dir(backup_dir)
                except OSError as exc:
                    backup_snapshot = None
                    log("无法记录旧目录备份快照（后续将保留备份不自动删除）：%s" % exc)
                log("已有目标目录已备份为：%s（新影片整理成功后校验未变才删除）" % backup_dir)
            except OSError as exc:
                backup_dir = None
                return fail(FAIL_MOVE, "备份已有目标目录失败，已停止：%s" % exc, decision="overwrite")

    staging = Path(tempfile.mkdtemp(prefix="emby_stage_"))
    op_stage = j_begin("stage_create", dst=str(staging))
    j_finish(op_stage, "done")
    try:
        # 4) 先把 NFO 与图片写入暂存目录并校验
        #    影片属性来自原始文件名 / 同名字幕；自定义关键词叠加兼容，水印只在最终 poster 输出阶段应用。
        if attributes is None:
            try:
                from .video_attributes import attributes_for_video
                attributes = attributes_for_video(video)
            except Exception:  # noqa: BLE001 - 属性识别失败时按普通影片处理
                attributes = None
        wm_cfg = poster_watermarks.poster_watermark_from_settings(poster_watermark)
        base_labels = getattr(attributes, "watermark_labels", None) if attributes else None
        saved_manual = None
        manual_box = None
        try:
            for url in list(getattr(meta, "poster_urls", None) or []):
                saved = poster_crops.get_manual_crop(url)
                if saved and saved.get("box"):
                    saved_manual = saved
                    manual_box = saved["box"]
                    log("应用已保存的 Poster 手工裁切区域（比例：%s）" % saved.get("aspect"))
                    break
        except Exception:  # noqa: BLE001 - 手工裁切读取失败时回退原图/自动裁切
            saved_manual = None
            manual_box = None
        manual_wm = saved_manual.get("watermark") if saved_manual else None
        watermark_custom_text = ""
        if isinstance(manual_wm, dict):
            # 手工裁切弹窗明确设置了自定义水印：以弹窗状态为准，覆盖设置页关键词规则
            watermark_labels = list(manual_wm.get("quick_labels") or [])
            watermark_custom_text = str(manual_wm.get("custom_text") or "")
            want_resolution = bool(manual_wm.get("resolution"))
            log("应用已保存的 Poster 自定义水印：%s" % (
                " + ".join(watermark_labels + ([watermark_custom_text] if watermark_custom_text else [])
                           + (["分辨率"] if want_resolution else [])) or "无"))
        else:
            watermark_labels = poster_watermarks.resolve_watermark_labels(
                video.stem, wm_cfg, base_labels=base_labels
            )
            want_resolution = bool(wm_cfg.get("resolution"))
        if attributes is not None:
            attributes.watermark_labels = list(watermark_labels)
        # 整理后的视频文件名：去掉番号前的前缀，番号后按水印标签追加 -U / -C / -LTX
        target_video_name = output_video_name(
            meta, video, watermark_labels, rename_by_number=rename_by_number)
        if target_video_name != video.name:
            log("整理后视频文件名：%s（原文件名：%s）" % (target_video_name, video.name))
        watermark_resolution = ""
        if want_resolution:
            try:
                from .media_info import probe_video
                probe = probe_video(video)
                if probe.ok:
                    watermark_resolution = poster_watermarks.resolution_label(probe.width, probe.height)
                    log("分辨率水印：%s（%dx%d）" % (
                        watermark_resolution or "无法归类", probe.width, probe.height))
                else:
                    log("分辨率探测跳过（不影响整理）：%s" % probe.reason)
            except Exception as exc:  # noqa: BLE001 - 可选探测失败绝不影响主流程
                log("分辨率探测失败（不影响整理）：%s" % exc)
        try:
            assets = engine.write_library_assets(provider, meta, staging, log=log,
                                                 lockdata=lock_nfo,
                                                 watermark_labels=watermark_labels,
                                                 crop_poster_from_fanart=crop_poster_from_fanart,
                                                 poster_crop_box=manual_box,
                                                 watermark_resolution=watermark_resolution,
                                                 watermark_custom_text=watermark_custom_text,
                                                 nfo_filter=nfo_filter)
        except Exception as exc:  # noqa: BLE001
            return fail(FAIL_NFO, "写入元数据时发生异常：%s" % exc)
        if assets.nfo_error:
            return fail(FAIL_NFO, "NFO 生成失败：%s" % assets.nfo_error)
        if assets.missing:
            return fail(FAIL_IMAGE, "必需图片未成功下载：%s" % "、".join(assets.missing))
        missing_staged = engine.library_assets_ok(staging, required_assets)
        if missing_staged:
            return fail(FAIL_IMAGE, "资源校验失败，缺少：%s" % "、".join(missing_staged))

        # 5) 原子创建目标影片目录（已存在即冲突）
        op_mkdir = j_begin("mkdir_target", dst=str(target_dir))
        try:
            actor_dir.mkdir(parents=True, exist_ok=True)
            target_dir.mkdir(exist_ok=False)
            j_finish(op_mkdir, "done")
        except FileExistsError:
            j_finish(op_mkdir, "failed", "目标目录已存在")
            return fail(FAIL_CONFLICT, "目标目录已存在，已停止移动（不覆盖已有影片）：%s" % target_dir)
        except OSError as exc:
            j_finish(op_mkdir, "failed", str(exc))
            return fail(FAIL_MOVE, "创建目标目录失败：%s" % exc)

        # 6) 写入资源文件到目标目录（同盘移动，瞬时；目标目录此时不含视频）
        asset_ops: List[Tuple[int, Path]] = []
        try:
            for name in required_assets:
                dest = target_dir / name
                op_asset = j_begin("asset_write", dst=str(dest))
                shutil.move(str(staging / name), str(dest))
                j_finish(op_asset, "done",
                         **(_file_metrics(dest) if journal is not None else {}))
                asset_ops.append((op_asset, dest))
        except Exception as exc:  # noqa: BLE001
            _safe_cleanup_target(target_dir, out_root, actor)
            return fail(FAIL_MOVE, "写入目标目录失败：%s（源文件未移动）" % exc)

        # 7) 移动视频（按番号 + 水印后缀重命名；跨盘分块复制带进度与取消）
        target_video = target_dir / target_video_name
        op_move = j_begin("move_video", src=str(video), dst=str(target_video),
                          size=int(src_size), fingerprint=str(src_fp))
        try:
            _move_file(video, target_video, on_progress=on_progress, cancel=cancel, pause=pause)
            j_finish(op_move, "done",
                     **(_file_metrics(target_video) if journal is not None else {}))
        except MoveCancelled:
            j_finish(op_move, "failed", "移动已取消")
            _safe_cleanup_target(target_dir, out_root, actor)
            return fail(FAIL_MOVE, "移动已取消，源文件已保留在原位置")
        except MoveError as exc:
            src_now = video.is_file()
            tgt_now = target_video.exists()
            j_finish(op_move, "failed", "移动失败（%s）：%s" % (exc.stage or "move", exc))
            if exc.source_deleted or (not src_now and tgt_now):
                # 源已不存在 / 目标可能为唯一副本：绝不清理目标目录，也不恢复旧备份覆盖它
                detail = "移动视频失败（%s）：%s；目标保留于：%s；源文件：%s；请人工检查" % (
                    exc.stage or "move", exc,
                    target_video if tgt_now else target_dir,
                    "仍在：%s" % video if src_now else "已不存在")
                return fail(FAIL_MOVE, detail, allow_restore_backup=False,
                            source_preserved=src_now,
                            target_preserved=bool(tgt_now or target_dir.exists()),
                            target_has_only_copy=bool(tgt_now and not src_now))
            if tgt_now:
                detail = "移动视频失败（%s）：%s；源文件与目标副本均已保留（目标：%s；源：%s），请人工检查" % (
                    exc.stage or "move", exc, target_video, video)
                return fail(FAIL_MOVE, detail, allow_restore_backup=False,
                            source_preserved=True, target_preserved=True,
                            target_has_only_copy=False)
            _safe_cleanup_target(target_dir, out_root, actor)
            return fail(FAIL_MOVE, "移动视频失败：%s（源文件已保留在原位置）" % exc,
                        source_preserved=src_now)
        except Exception as exc:  # noqa: BLE001
            # 未知异常 / 被替换的移动实现：按磁盘实际状态判断，绝不删除含视频的目标目录
            j_finish(op_move, "failed", "移动异常：%s" % exc)
            src_now = video.is_file()
            tgt_now = target_video.exists()
            if tgt_now:
                detail = "移动视频失败：%s；%s目标保留于：%s（源文件：%s），请人工检查" % (
                    exc, "目标可能为唯一副本；" if not src_now else "源与目标副本均在；",
                    target_video, "仍在：%s" % video if src_now else "已不存在")
                return fail(FAIL_MOVE, detail, allow_restore_backup=False,
                            source_preserved=src_now, target_preserved=True,
                            target_has_only_copy=bool(not src_now))
            _safe_cleanup_target(target_dir, out_root, actor)
            return fail(FAIL_MOVE, "移动视频失败：%s（源文件已保留在原位置）" % exc,
                        source_preserved=src_now)

        # 8) 移动完成后校验完整性与 NFO 可解析性；失败则回滚
        problems = _verify_target(target_dir, target_video, src_size, required_assets)
        op_verify = j_begin("verify_target", dst=str(target_dir))
        j_finish(op_verify, "failed" if problems else "done", "；".join(problems) if problems else "")
        if problems:
            src_now = video.is_file()
            rollback_ok = False
            rollback_msg = ""
            if src_now:
                # 源文件仍在：目标目录可能含另一份视频，保留双份并提示人工检查
                rollback_msg = "源文件仍存在，目标目录保留"
            elif target_video.is_file():
                rollback_ok, rollback_msg = _rollback_video(target_video, video, src_size, src_fp)
            else:
                rollback_msg = "目标视频不存在且源文件不存在，无法回滚"
            if rollback_ok:
                _safe_cleanup_target(target_dir, out_root, actor)
                return fail(FAIL_MOVE,
                            "移动后校验失败：%s（%s）" % ("；".join(problems), rollback_msg),
                            rollback=True, allow_restore_backup=True,
                            source_preserved=True, target_preserved=False)
            target_has_video = target_video.is_file()
            detail = "移动后校验失败：%s；%s；目标目录保留：%s；源文件：%s；请人工检查" % (
                "；".join(problems), rollback_msg, target_dir,
                "仍在：%s" % video if src_now else "已不存在")
            return fail(FAIL_MOVE, detail, rollback=False,
                        allow_restore_backup=not target_has_video,
                        source_preserved=src_now,
                        target_preserved=target_dir.exists(),
                        target_has_only_copy=bool(target_has_video and not src_now))

        # 8.5) 同目录同名字幕随影片一并移动到目标目录，并同步改为新视频主名（保留语言后缀，
        #      Emby 可直接匹配）。仅在视频与资源全部落地并校验通过后执行；单个字幕移动失败
        #      只记日志、源字幕保留，不影响已成功的影片整理。
        moved_subtitles: List[Path] = []
        for sub_src in sidecar_subtitles:
            if not sub_src.is_file():
                log("字幕源文件已不存在，跳过：%s" % sub_src.name)
                continue
            sub_name = subtitle_target_name(sub_src, video.stem, target_video.stem)
            sub_dst = target_dir / sub_name
            op_sub = j_begin("move_subtitle", src=str(sub_src), dst=str(sub_dst))
            if sub_dst.exists():
                j_finish(op_sub, "skipped", "目标目录已存在同名文件")
                log("目标目录已存在同名字幕，保留源字幕：%s" % sub_src.name)
                continue
            try:
                shutil.move(str(sub_src), str(sub_dst))
            except OSError as exc:
                j_finish(op_sub, "failed", str(exc))
                log("移动同名字幕失败（源字幕保留，不影响影片整理）：%s：%s" % (
                    sub_src.name, exc))
                continue
            j_finish(op_sub, "done", **(_file_metrics(sub_dst) if journal is not None else {}))
            moved_subtitles.append(sub_dst)
            if sub_name != sub_src.name:
                log("字幕随影片重命名：%s → %s" % (sub_src.name, sub_name))
        if moved_subtitles:
            log("已随影片移动同名字幕：%s" % "、".join(p.name for p in moved_subtitles))

        # 9) 覆盖模式：新影片成功落地并校验通过后，确认旧目录备份未被改动才删除
        if backup_dir is not None:
            can_delete = False
            if backup_snapshot is not None:
                try:
                    can_delete = (_snapshot_dir(backup_dir) == backup_snapshot)
                except OSError:
                    can_delete = False
            if can_delete:
                op_del = j_begin("delete_backup", dst=str(backup_dir))
                try:
                    shutil.rmtree(str(backup_dir))
                except OSError as exc:
                    j_finish(op_del, "failed", str(exc))
                    log("提示：旧目录备份未能完全删除（%s），可手动清理：%s" % (exc, backup_dir))
                else:
                    if backup_dir.exists():
                        j_finish(op_del, "failed", "备份目录仍存在")
                        log("提示：旧目录备份未能完全删除，可手动清理：%s" % backup_dir)
                    else:
                        j_finish(op_del, "done", "旧目录备份已删除")
                        backup_dir = None
            else:
                log("提示：旧目录备份内容已变化或无法确认安全，已保留不删除：%s" % backup_dir)
                backup_dir = None

        # 9.5) 源目录自动清理：仅在本片完整整理成功并校验通过后执行；按关键词匹配源目录顶层
        #      文件并移入程序回收站（data\auto_deleted，可恢复）；字幕/NFO/海报资源永不清理；
        #      视频默认跳过，仅在 source_cleanup_include_videos 开启时参与匹配，且当前影片、
        #      同名字幕与同批次其他待整理影片始终保护；清理失败只记日志，不影响已完成的整理。
        cleaned_files: List[str] = []
        if cleanup_enabled and cleanup_keywords:
            try:
                if video.parent.resolve() == out_root.resolve():
                    log("源目录与整理输出目录相同，已跳过源目录自动清理")
                else:
                    excluded = [video, target_video] + list(sidecar_subtitles)
                    excluded += [item for item in (protected_paths or ()) if item]
                    candidates = source_cleanup.find_matching_files(
                        video.parent, cleanup_keywords,
                        exclude_paths=excluded,
                        include_videos=cleanup_include_videos,
                    )
                    if candidates:
                        video_candidates = [
                            p for p in candidates if p.suffix.lower() in VIDEO_EXTS]
                        log("发现源目录匹配清理关键词的文件 %d 个（将移至程序回收站）：%s" % (
                            len(candidates), "、".join(p.name for p in candidates)))
                        if video_candidates:
                            log("其中视频文件 %d 个（当前影片与同批次待整理影片已保护）：%s" % (
                                len(video_candidates),
                                "、".join(p.name for p in video_candidates)))
                        cleanup_result = source_cleanup.quarantine_files(candidates)
                        cleaned_files = list(cleanup_result.get("moved") or [])
                        if cleaned_files:
                            log("已清理源目录匹配文件 %d 个（可在程序回收站恢复）：%s" % (
                                len(cleaned_files), cleanup_result.get("destination") or ""))
                        for src_path, err in cleanup_result.get("failed") or []:
                            log("清理源目录文件失败（源文件保留）：%s：%s" % (
                                Path(str(src_path)).name, err))
            except Exception as exc:  # noqa: BLE001 - 清理失败不影响已成功的整理
                log("源目录自动清理跳过（不影响已完成的整理）：%s" % exc)
        elif cleanup_enabled and not cleanup_keywords:
            log("源目录自动清理已开启但未填写关键词，已跳过")

        log("已整理到：%s" % target_dir)
        return OrganizeOutcome(
            ok=True, actor=actor, movie_title=movie_title,
            target_dir=target_dir, target_video=target_video,
            written=[str(target_video)] + [str(target_dir / n) for n in required_assets]
                    + [str(p) for p in moved_subtitles],
            subtitles=[str(p) for p in moved_subtitles],
            cleaned_files=cleaned_files,
            conflict_decision=conflict_decision,
        )
    finally:
        if not _safe_remove_staging(staging):
            log("警告：暂存目录包含视频文件或无法清理，已保留：%s" % staging)
