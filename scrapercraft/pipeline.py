# -*- coding: utf-8 -*-
"""刮削流水线：扫描 -> 识别 -> 搜索 -> 自动匹配/人工确认 -> 刮削 -> 整理移动 -> 登记。

与数据源无关：只依赖 BaseProvider 接口与统一元数据模型。
GUI、CLI、测试使用同一套函数，保证行为一致。
"""

from __future__ import annotations

import contextvars
import copy
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .config import VIDEO_EXTS
from .engine import resolve_url
from .errors import (
    AccessDeniedError,
    NetworkError,
    ParseError,
    ProviderError,
    UnsupportedUrlError,
)
from . import nfo_filters, taxonomy, workstore
from .matching import (
    auto_pick,
    make_file_key,
    manual_decision_for,
    query_info_from_text,
    score_candidate,
    verify_metadata_match,
)
from .models import Metadata, SearchResult
from .naming import derive_query, extract_code, guess_year
from .organizer import actor_folder_name, movie_folder_name, organize_video
from .providers.base import BaseProvider
from .video_attributes import attributes_for_video, persist_attributes
from .taskstore import (
    FAIL_AMBIGUOUS,
    FAIL_MOVE,
    FAIL_NETWORK,
    FAIL_NO_CODE,
    FAIL_NO_RESULT,
    FAIL_PARSE,
    FAIL_UNSUPPORTED_URL,
    STATUS_CONFIRM,
    STATUS_FAILED,
    STATUS_MOVING,
    STATUS_PENDING,
    STATUS_SCRAPING,
    STATUS_SEARCHING,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    STATUS_UNMATCHED,
    TaskStore,
)

EventHandler = Optional[Callable[[Dict[str, Any]], None]]


def _abs_path(path) -> str:
    """规范化的绝对路径（保留原始大小写，用于存储与文件操作）。"""
    return os.path.normpath(os.path.abspath(str(path)))


def _key(path) -> str:
    """用于比较/去重的路径键（Windows 下忽略大小写）。"""
    return os.path.normcase(_abs_path(path))


def _is_hidden(name: str) -> bool:
    return name.startswith(".") or name.startswith("._")


def _emit(on_event: EventHandler, event: Dict[str, Any]) -> None:
    if on_event is not None:
        try:
            on_event(event)
        except Exception:  # noqa: BLE001 - 事件回调异常不得中断流水线
            pass


def _log(on_event: EventHandler, message: str) -> None:
    _emit(on_event, {"type": "log", "message": str(message)})


# v0.9.5：操作审计上下文（journal, batch_id）；未启用时为 (None, "")
_OP_CONTEXT: "contextvars.ContextVar[Any]" = contextvars.ContextVar("mdc_op_context", default=None)


def _op_context():
    ctx = _OP_CONTEXT.get()
    if isinstance(ctx, tuple) and len(ctx) == 2:
        return ctx[0], str(ctx[1] or "")
    return None, ""


# 源目录清理保护上下文：同批次待整理源视频路径，开启“同时清理视频文件”时也不得误移同批其他影片。
_PROTECTED_SOURCE_VIDEOS: "contextvars.ContextVar[Any]" = contextvars.ContextVar(
    "mdc_cleanup_protected_videos", default=None)


def _protected_source_videos() -> tuple:
    ctx = _PROTECTED_SOURCE_VIDEOS.get()
    return tuple(ctx) if ctx else ()


def _notify_emby(on_event: EventHandler = None) -> None:
    """整理成功后的可选 Emby 刷新（失败完全隔离，绝不影响刮削结果）。"""
    try:
        from .config import AppConfig
        from .integrations.emby import refresh_after_success
        from .paths import config_path
        cfg = AppConfig.load(config_path())
        if not (cfg.emby.enabled and cfg.emby.refresh_on_success):
            return
        refresh_after_success(cfg.emby, log=lambda m: _log(on_event, m))
    except Exception:  # noqa: BLE001
        pass


def recover_on_startup(store: TaskStore, on_event: EventHandler = None) -> Dict[str, Any]:
    """GUI/CLI 启动时恢复未完成批次（幂等；异常不阻塞启动）。"""
    try:
        from .operations import recover_interrupted_operations
        summary = recover_interrupted_operations(store)
        batches = summary.get("batches") or []
        if batches:
            _log(on_event, "启动恢复：处理 %d 个未完成批次（%s）" % (
                len(batches), "、".join(sorted({b.get("new_status", "") for b in batches}))))
        if summary.get("stages_removed"):
            _log(on_event, "启动恢复：清理 %d 个过期暂存目录" % len(summary["stages_removed"]))
        return summary
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc), "batches": [], "counts": {}, "stages_removed": []}


# ------------------------------------------------------------------ 多源辅助（v0.8.0 U7）
def _as_pool(provider_or_pool, store: Optional[TaskStore] = None,
             on_event: EventHandler = None):
    """把单个 Provider 或 ProviderPool 统一成 ProviderPool（单源时行为与旧版完全一致）。"""
    from .providers.scheduler import ProviderPool
    if isinstance(provider_or_pool, ProviderPool):
        pool = provider_or_pool
        if store is not None and getattr(pool, "store", None) is None:
            pool.store = store
        return pool
    return ProviderPool([provider_or_pool], store=store, on_event=on_event)


def _is_multi(pool) -> bool:
    return len(getattr(pool, "providers", []) or []) > 1


def _match_thresholds(pool) -> Dict[str, float]:
    st = getattr(pool, "settings", None)
    auto = float(getattr(st, "auto_threshold", 90.0) or 90.0)
    confirm = float(getattr(st, "confirm_threshold", 70.0) or 70.0)
    return {"auto": auto, "confirm": confirm, "min_evidence": 70.0}


def _match_weights(pool) -> Dict[str, float]:
    st = getattr(pool, "settings", None)
    weights = getattr(st, "weights", None)
    return dict(weights) if isinstance(weights, dict) else None


def _group_refs(batch, top_candidate) -> List[Any]:
    """返回最高候选所在分组内的全部候选作为多源详情抓取引用。"""
    from .providers.scheduler import ProviderRef
    refs: List[Any] = []
    group_candidates = []
    for group in list(getattr(batch, "groups", None) or []):
        cands = list(getattr(group, "candidates", None) or [])
        if any(c is top_candidate for c in cands):
            group_candidates = cands
            break
    chosen = group_candidates or [top_candidate]
    seen = set()
    for idx, cand in enumerate(chosen):
        key = "%s:%s" % (cand.provider, cand.id)
        if not cand.provider or not cand.id or key in seen:
            continue
        seen.add(key)
        refs.append(ProviderRef(str(cand.provider), str(cand.id), priority=idx,
                                title=str(cand.title or ""), url=str(cand.url or "")))
    return refs


def _code_variants(value: Any) -> set:
    """番号比较用的规范化变体（原值大写 + extract_code 结果 + 前导零规范化）。"""
    text = str(value or "").strip().upper()
    if not text:
        return set()
    from .naming import canonical_number, extract_code
    forms = {text}
    code = extract_code(text)
    if code:
        forms.add(str(code).strip().upper())
    for item in list(forms):
        canon = canonical_number(item)
        if canon:
            forms.add(canon)
    return forms


def _candidate_number(candidate: Any) -> str:
    """从候选（SearchResult）提取规范化番号：extra.number/code 优先，其次标题。"""
    from .providers.merger import normalize_candidate
    try:
        return str(normalize_candidate(candidate).get("number") or "").strip().upper()
    except Exception:  # noqa: BLE001
        return ""


def _strong_identity_match(qinfo: Dict[str, Any], meta: Any, candidate: Any) -> bool:
    """番号完全一致视为强身份匹配。

    例如文件名只有番号时，查询侧只有 number 可评分（证据权重 55 < 70），
    但番号完全一致已足以锁定作品：允许自动采用并继续做多源字段互补。
    """
    q_forms = _code_variants((qinfo or {}).get("code"))
    if not q_forms:
        return False
    # 只认候选自身的番号；合并后的 meta.number 不再单独充当强身份证据（Q8）
    c_forms = _code_variants(_candidate_number(candidate))
    return bool(q_forms & c_forms)


# ------------------------------------------------------------------ 扫描
def scan_videos(sources, exclude_dirs: Optional[Sequence[str]] = None,
                recursive: bool = True) -> List[Path]:
    """扫描一个或多个源目录下的视频文件。

    - 支持多个源目录（自动去重）；
    - 支持递归 / 仅当前目录；
    - 支持排除目录（绝对路径按路径前缀排除；纯目录名按任意层级同名目录排除）；
    - 跳过隐藏文件 / 隐藏目录 / 非视频扩展名。
    """
    if isinstance(sources, (str, Path)):
        sources = [sources]
    excludes_raw = [str(e).strip() for e in (exclude_dirs or []) if str(e).strip()]
    abs_excludes: List[str] = []
    name_excludes = set()
    for item in excludes_raw:
        is_abs = os.path.isabs(item) or (len(item) > 1 and item[1] == ":")
        if is_abs:
            abs_excludes.append(_key(item))
        elif os.sep in item or "/" in item:
            abs_excludes.append(_key(item))
        else:
            name_excludes.add(item.lower())

    def excluded(path: str) -> bool:
        p = _key(path)
        for ex in abs_excludes:
            if p == ex or p.startswith(ex + os.sep):
                return True
        return False

    found: List[Path] = []
    seen = set()
    for src in sources or []:
        root = Path(str(src)).expanduser()
        try:
            if not root.is_dir():
                continue
            root_str = str(root)
            if recursive:
                walker: Iterable = os.walk(root_str)
            else:
                walker = [(root_str, [], os.listdir(root_str))]
            for dirpath, dirnames, filenames in walker:
                if recursive:
                    kept = []
                    for d in sorted(dirnames):
                        if _is_hidden(d) or d.lower() in name_excludes:
                            continue
                        if excluded(os.path.join(dirpath, d)):
                            continue
                        kept.append(d)
                    dirnames[:] = kept
                for fn in sorted(filenames):
                    if _is_hidden(fn):
                        continue
                    if Path(fn).suffix.lower() not in VIDEO_EXTS:
                        continue
                    full = os.path.join(dirpath, fn)
                    if excluded(full):
                        continue
                    key = _key(full)
                    if key in seen:
                        continue
                    seen.add(key)
                    found.append(Path(_abs_path(full)))
        except OSError:
            continue
    found.sort(key=lambda p: str(p).lower())
    return found


def _is_strict_descendant(path, parent) -> bool:
    """path 是否为 parent 的严格子路径（Windows 下忽略大小写与斜杠差异）。"""
    p = _key(path)
    root = _key(parent)
    return p != root and p.startswith(root + os.sep)


def collect_videos(sources, exclude_dirs: Optional[Sequence[str]] = None,
                   output_dir: str = "", recursive: bool = True) -> List[Path]:
    """扫描源目录；仅当输出目录严格位于源目录内部时，才自动排除输出目录。

    背景：
    - 输出目录在源目录之下（整理库放在待刮削目录的子文件夹）：自动排除输出目录，
      避免把已整理影片再次扫描；
    - 显式源目录本身位于输出目录之内（例如输出目录是父目录、源目录是其下 failed
      子目录）：不对该源目录套用输出目录自动排除，否则会漏扫全部文件；
    - 源目录与输出目录相同（原地整理：输出库根目录就是扫描根目录）：扫描该目录下
      全部视频（含 .strm）；已整理影片由任务库记录 / 已有 NFO 跳过，不在扫描阶段吞掉；
    - 用户显式设置的 exclude_dirs 始终生效。
    """
    if isinstance(sources, (str, Path)):
        sources = [sources]
    out = str(output_dir or "").strip()
    results: List[Path] = []
    seen = set()
    for src in sources or []:
        excludes = list(exclude_dirs or [])
        if out and _is_strict_descendant(out, src):
            excludes.append(out)
        for path in scan_videos([src], excludes, recursive=recursive):
            key = _key(path)
            if key in seen:
                continue
            seen.add(key)
            results.append(path)
    results.sort(key=lambda p: str(p).lower())
    return results


# ------------------------------------------------------------------ 错误分类
def classify_error(exc: BaseException) -> Tuple[str, str]:
    """把数据源异常映射到失败原因分类。"""
    detail = str(exc) or exc.__class__.__name__
    if isinstance(exc, UnsupportedUrlError):
        return FAIL_UNSUPPORTED_URL, detail
    if isinstance(exc, (NetworkError, AccessDeniedError)):
        return FAIL_NETWORK, detail
    if isinstance(exc, (ParseError, ProviderError)):
        return FAIL_PARSE, detail
    return FAIL_PARSE, "%s: %s" % (exc.__class__.__name__, detail)


# ------------------------------------------------------------------ 任务准备
@dataclass
class PreparedTask:
    task: Dict[str, Any]
    action: str  # "process" | "skip_done" | "skip_manual"


def find_existing_nfo(video_path) -> Optional[Path]:
    """检查影片旁边是否已有 NFO（同名 .nfo 或同目录 movie.nfo）。"""
    video = Path(video_path)
    for candidate in (video.with_suffix(".nfo"), video.parent / "movie.nfo"):
        try:
            if candidate.is_file() and candidate.stat().st_size > 0:
                return candidate
        except OSError:
            continue
    return None


def prepare_task(store: TaskStore, video_path, provider_key: str,
                 query_override: Optional[str] = None,
                 skip_if_nfo: bool = True) -> PreparedTask:
    """登记或更新任务；返回动作：处理 / 跳过已完成 / 跳过人工任务。

    skip_if_nfo=True（默认）：新扫描到的影片若源目录已有有效 NFO，视为已完成并跳过；
    skip_if_nfo=False：忽略源目录 NFO，只按任务库判断（上次因“已存在 NFO”自动跳过的任务会重新处理）。
    """
    video = Path(video_path)
    abs_path = _abs_path(video)
    st = video.stat()
    size, mtime = int(st.st_size), float(st.st_mtime)
    existing = store.get_by_path(abs_path)

    if query_override is not None:
        query = str(query_override).strip()
        old_code = (existing or {}).get("code", "")
        code = extract_code(query) or old_code
    else:
        query, code, _year = derive_query(video.stem)

    if existing is None:
        if skip_if_nfo:
            nfo = find_existing_nfo(video)
            if nfo is not None:
                # 检查是否已有 NFO：已有有效 NFO 的影片视为已完成，跳过以免重复整理
                task_id = store.insert_task(
                    abs_path, source_dir=str(video.parent), file_size=size, file_mtime=mtime,
                    code=code, query=query, provider=provider_key,
                    status=STATUS_SKIPPED, stage="已存在 NFO（%s），跳过" % nfo.name,
                )
                return PreparedTask(task=store.get(task_id), action="skip_manual")
        task_id = store.insert_task(
            abs_path, source_dir=str(video.parent), file_size=size, file_mtime=mtime,
            code=code, query=query, provider=provider_key,
        )
        return PreparedTask(task=store.get(task_id), action="process")

    same_file = (
        int(existing.get("file_size") or 0) == size
        and abs(float(existing.get("file_mtime") or 0) - mtime) < 1e-6
    )
    status = existing.get("status")
    if same_file:
        if status == STATUS_SUCCESS:
            out = existing.get("output_path") or ""
            if out and Path(out).exists():
                return PreparedTask(task=existing, action="skip_done")
        elif status in (STATUS_FAILED, STATUS_UNMATCHED):
            # 失败 / 未匹配的任务在再次扫描时自动重试（重新搜索并处理），
            # 不再被当作人工任务跳过；这样重开数据源、修好网络或换源后重新扫描即可恢复。
            pass
        elif status in (STATUS_CONFIRM, STATUS_SKIPPED):
            # 待确认 / 已跳过的任务保留给人工处理（失败任务中心），自动扫描不覆盖；
            # 例外：关闭“源目录已有 NFO 跳过”后，上次因源目录 NFO 被自动跳过的任务重新处理。
            auto_nfo_skip = (
                status == STATUS_SKIPPED
                and not skip_if_nfo
                and str(existing.get("stage") or "").startswith("已存在 NFO")
            )
            if not auto_nfo_skip:
                return PreparedTask(task=existing, action="skip_manual")

    # 新状态：文件发生变化、上次未完成或输出丢失 -> 重新检测
    store.reset_for_processing(existing["id"], provider_key, code, query, size, mtime)
    store.update_task(existing["id"], source_dir=str(video.parent))
    return PreparedTask(task=store.get(existing["id"]), action="process")


def _update(store: TaskStore, task_id: int, on_event: EventHandler,
            **fields: Any) -> Dict[str, Any]:
    store.update_task(task_id, **fields)
    task = store.get(task_id)
    _emit(on_event, {"type": "task", "task": task})
    return task


# ------------------------------------------------------------------ 核心处理
def _process_multi_search(store: TaskStore, pool, task_id: int, task: Dict[str, Any],
                          query: str, code: str, results: List[SearchResult], batch,
                          output_dir, on_event: EventHandler = None,
                          conflict_policy: str = "fail", conflict_resolver=None,
                          actor_aliases: Optional[Dict[str, str]] = None, cancel=None,
                          lock_nfo: bool = True, pause=None,
                          crop_poster_from_fanart: bool = False, poster_watermark: Any = None,
                          translation: Any = None, nfo_filter: Any = None) -> Dict[str, Any]:
    """多源搜索后的评分 / 详情核验 / 人工确认分流（v0.8.0 U7）。"""
    from .providers.scheduler import ProviderRef

    video = Path(task["video_path"])
    thresholds = _match_thresholds(pool)
    weights = _match_weights(pool)
    qinfo = query_info_from_text(query, code, year=guess_year(video.stem))
    # 已有作品元数据（任务已关联 work_id）可作为查询侧补充（演员/片商/时长/完整日期），
    # 用于复刮/更新时的二次核验；新文件没有该信息时保持缺失（不自动确认）。
    existing_wid = str(task.get("work_id") or "").strip()
    if existing_wid:
        try:
            work = workstore.load_work(store, existing_wid)
        except Exception:  # noqa: BLE001
            work = None
        if work is not None:
            if work.number and not qinfo.get("code"):
                qinfo["code"] = work.number
            if work.title:
                qinfo["title"] = work.title
            if work.year and not qinfo.get("year"):
                qinfo["year"] = work.year
            if work.release_date:
                qinfo["premiered"] = work.release_date
            if work.actors:
                qinfo["actors"] = list(work.actors)
            if work.studio:
                qinfo["studio"] = work.studio
            if work.runtime:
                qinfo["runtime"] = int(work.runtime)
    file_key = make_file_key(video)

    scored = []
    for idx, cand in enumerate(results):
        d = score_candidate(qinfo, cand, weights=weights, thresholds=thresholds)
        scored.append((cand, d, idx))
    scored_sorted = sorted(scored, key=lambda x: (-x[1].score, x[2]))
    top_cand, top_decision, _ = scored_sorted[0]
    cand_provider = str(top_cand.provider or pool.key)
    manual = manual_decision_for(store, video, cand_provider, str(top_cand.id))

    def _save(decision, provider, ext_id, by):
        try:
            store.save_match_decision(file_key, str(provider or ""), str(ext_id or ""),
                                      decided_by=by, **decision.to_record())
        except Exception:  # noqa: BLE001 - 记忆写入失败不影响流程
            pass

    def _confirm(detail: str, conflict: str = "", provider: str = "", ext_id: str = "",
                 title: str = "", url: str = "", stage: str = "待确认",
                 failure_reason: str = FAIL_AMBIGUOUS) -> Dict[str, Any]:
        task_now = _update(
            store, task_id, on_event, status=STATUS_CONFIRM, stage=stage,
            failure_reason=failure_reason, error_detail=detail,
            matched_id=str(ext_id or ""), matched_url=str(url or ""),
            matched_title=str(title or ""), provider=str(provider or ""),
        )
        return {"ok": False, "task": task_now, "error": detail, "candidates": results,
                "conflict": conflict}

    if manual is None:
        # 搜索阶段评分只用于排序；是否自动确认必须在抓取（同组多源）详情后的二次评分中决定，
        # 避免仅凭同名标题误自动整理，也让详情中的演员/片商/时长/完整日期参与核验。
        refs = _group_refs(batch, top_cand)
        try:
            merged = pool.fetch_merged(refs, query=qinfo)
        except Exception as exc:  # noqa: BLE001
            reason, detail = classify_error(exc)
            task_now = _update(store, task_id, on_event, status=STATUS_FAILED, stage="失败",
                               failure_reason=reason, error_detail="抓取详情失败：%s" % detail)
            return {"ok": False, "task": task_now, "error": task_now["error_detail"]}
        meta = merged.metadata
        final = verify_metadata_match(qinfo, meta, weights=weights, thresholds=thresholds)
        validation = getattr(merged, "member_validation", None) or {}
        dropped_members = list(validation.get("dropped") or [])
        if dropped_members:
            note = "成员番号冲突校验：剔除不同番号来源 %s" % "、".join(
                "%s(%s)" % (d.get("provider") or "?", d.get("number") or "无番号")
                for d in dropped_members)
            identity_values = ["查询 %s" % (validation.get("query_code") or "")]
            identity_values.extend(
                "%s:%s" % (d.get("provider") or "?", d.get("number") or "")
                for d in dropped_members)
            final.conflicts["member_identity"] = identity_values
            final.conflicts["number"] = identity_values
            merged.conflicts["member_identity"] = list(identity_values)
            merged.conflicts["number"] = list(identity_values)
            if final.decision == "auto":
                final.decision = "confirm"
            final.summary = (final.summary + "；" + note) if final.summary else note
            _log(on_event, note)
        if merged.requires_manual:
            final.conflicts.update(merged.conflicts)
            if final.decision == "auto":
                final.decision = "confirm"
            final.summary = "；".join(final.explain_lines())
        # 番号完全一致（且无冲突 / 无需人工裁决）时视为强身份匹配：
        # 仅番号的查询也能自动采用，并继续用各源详情做字段级互补合并。
        if (final.decision != "auto" and not final.veto and not merged.requires_manual
                and not dropped_members and _strong_identity_match(qinfo, meta, top_cand)):
            final.decision = "auto"
            note = "番号完全一致（强身份匹配），自动采用并跨源互补合并"
            final.summary = (final.summary + "；" + note) if final.summary else note
        _save(final, meta.provider or cand_provider, str(meta.id or top_cand.id), "auto")
        if final.veto or merged.requires_manual or final.decision != "auto":
            reason_text = final.veto_reason or merged.conflict_summary() or (
                "得分 %.1f / 阈值 %.0f（%s）" % (
                    final.score, float(thresholds.get("auto") or 90.0), final.decision))
            detail = "多源核验未通过自动确认：%s（来源：%s）；请人工确认候选" % (
                reason_text, "、".join(merged.matched_providers or [cand_provider]))
            return _confirm(detail, conflict=final.veto_reason or final.conflict_summary(),
                            provider=str(meta.provider or cand_provider),
                            ext_id=str(meta.id or ""), title=str(meta.title or ""),
                            url=str(meta.detail_url or ""),
                            stage="待确认（多源评分 %.1f）" % final.score)
        store.update_task(task_id, matched_id=str(meta.id),
                          matched_url=str(meta.detail_url or top_cand.url or ""),
                          matched_title=meta.display_title(),
                          provider=str(meta.provider or cand_provider))
        return scrape_subject(
            store, pool, task_id, str(meta.id or top_cand.id), output_dir,
            on_event=on_event, meta=meta, merged=merged,
            conflict_policy=conflict_policy, conflict_resolver=conflict_resolver,
            actor_aliases=actor_aliases, cancel=cancel, lock_nfo=lock_nfo, pause=pause,
            crop_poster_from_fanart=crop_poster_from_fanart, poster_watermark=poster_watermark,
            translation=translation,
            nfo_filter=nfo_filter,
        )

    # 命中人工确认记忆：跳过阈值，直接采用该候选（仍抓详情并合并）
    refs = _group_refs(batch, top_cand)
    try:
        merged = pool.fetch_merged(refs, query=qinfo)
    except Exception as exc:  # noqa: BLE001
        reason, detail = classify_error(exc)
        task_now = _update(store, task_id, on_event, status=STATUS_FAILED, stage="失败",
                           failure_reason=reason, error_detail="抓取详情失败：%s" % detail)
        return {"ok": False, "task": task_now, "error": task_now["error_detail"]}
    meta = merged.metadata
    store.update_task(task_id, matched_id=str(meta.id or top_cand.id),
                      matched_url=str(meta.detail_url or top_cand.url or ""),
                      matched_title=meta.display_title(),
                      provider=str(meta.provider or cand_provider))
    _log(on_event, "命中人工确认记忆，跳过阈值核验：%s" % top_cand.title)
    return scrape_subject(
        store, pool, task_id, str(meta.id or top_cand.id), output_dir,
        on_event=on_event, meta=meta, merged=merged,
        conflict_policy=conflict_policy, conflict_resolver=conflict_resolver,
        actor_aliases=actor_aliases, cancel=cancel, lock_nfo=lock_nfo, pause=pause,
        crop_poster_from_fanart=crop_poster_from_fanart, poster_watermark=poster_watermark,
        translation=translation,
        nfo_filter=nfo_filter,
    )


def _search_terms(query: str, code: str) -> List[str]:
    """搜索词顺序：文件名识别出番号时先用番号（最可靠），再回退到标题关键词。"""
    q = str(query or "").strip()
    c = str(code or "").strip()
    terms: List[str] = []
    if c and c != q:
        terms.append(c)
    if q:
        terms.append(q)
    if not terms and c:
        terms.append(c)
    return terms


def _search_pool_with_code_fallback(pool: Any, query: str, code: str,
                                    limit: int = 20):
    """多源搜索：番号优先，空结果时回退标题关键词；返回 (results, batch, term, terms)。"""
    terms = _search_terms(query, code)
    if not terms:
        return [], None, "", []
    batch = None
    used = terms[-1]
    for term in terms:
        batch = pool.search_all(term, limit=limit)
        used = term
        results = list(getattr(batch, "candidates", None) or [])
        if results:
            return results, batch, term, terms
    return [], batch, used, terms


def _search_single_with_code_fallback(provider: Any, query: str, code: str):
    """单源搜索：番号优先，空结果/异常时回退标题关键词；返回 (results, term, terms)。"""
    terms = _search_terms(query, code)
    if not terms:
        return [], "", []
    last_error: Optional[BaseException] = None
    succeeded = False
    for term in terms:
        try:
            results = list(provider.search(term) or [])
            succeeded = True
        except Exception as exc:  # noqa: BLE001 - 该词失败时尝试下一个词
            last_error = exc
            continue
        if results:
            return results, term, terms
    if not succeeded and last_error is not None:
        raise last_error
    return [], terms[-1], terms


def process_video(store: TaskStore, provider: Any, video_path,
                  output_dir, on_event: EventHandler = None,
                  query_override: Optional[str] = None,
                  task_id: Optional[int] = None,
                  conflict_policy: str = "fail",
                  conflict_resolver=None,
                  actor_aliases: Optional[Dict[str, str]] = None,
                  cancel=None,
                  lock_nfo: bool = True,
                  skip_if_nfo: bool = True,
                  pause=None,
                  crop_poster_from_fanart: bool = False, poster_watermark: Any = None,
                  translation: Any = None, nfo_filter: Any = None) -> Dict[str, Any]:
    """处理单个视频（可指定已有 task_id 强制重试）。单个任务异常不会抛出。

    provider 可以是单个 BaseProvider（旧行为不变）或 ProviderPool（多源模式）。
    """
    pool = _as_pool(provider, store=store, on_event=on_event)
    multi = _is_multi(pool)
    single = None if multi else pool.providers[0]
    primary_key = pool.key

    if task_id is not None:
        task = store.get(task_id)
        if task is None:
            return {"ok": False, "error": "任务不存在：%s" % task_id, "task": None}
        video = Path(task["video_path"])
        if not video.is_file():
            task = _update(store, task_id, on_event, status=STATUS_FAILED, stage="失败",
                           provider=primary_key, failure_reason=FAIL_MOVE,
                           error_detail="源视频文件不存在：%s" % video)
            return {"ok": False, "task": task, "error": task["error_detail"]}
        try:
            st = video.stat()
            size, mtime = int(st.st_size), float(st.st_mtime)
        except OSError as exc:
            task = _update(store, task_id, on_event, status=STATUS_FAILED, stage="失败",
                           provider=primary_key, failure_reason=FAIL_MOVE,
                           error_detail="读取源视频失败：%s" % exc)
            return {"ok": False, "task": task, "error": task["error_detail"]}
        if query_override is not None:
            query = str(query_override).strip()
            code = extract_code(query) or task.get("code") or ""
        else:
            query, code = task.get("query") or "", task.get("code") or ""
            if not query:
                derived_q, derived_code, _ = derive_query(video.stem)
                query = query or derived_q
                code = code or derived_code
        store.reset_for_processing(task_id, primary_key, code, query, size, mtime)
        task = store.get(task_id)
        _emit(on_event, {"type": "task", "task": task})
    else:
        try:
            prepared = prepare_task(store, video_path, primary_key,
                                    query_override=query_override, skip_if_nfo=skip_if_nfo)
        except OSError as exc:
            return {"ok": False, "error": "读取视频文件失败：%s" % exc, "task": None}
        task, action = prepared.task, prepared.action
        if action in ("skip_done", "skip_manual"):
            _emit(on_event, {"type": "task", "task": task})
            return {"ok": action == "skip_done", "skipped": True, "task": task, "reason": action}
        _emit(on_event, {"type": "task", "task": task})

    task_id = int(task["id"])
    video = Path(task["video_path"])
    query = str(task.get("query") or "").strip()
    code = str(task.get("code") or "").strip()

    if not query and not code:
        task = _update(store, task_id, on_event, status=STATUS_FAILED, stage="失败",
                       failure_reason=FAIL_NO_CODE,
                       error_detail="无法从文件名识别番号或搜索关键词：%s" % video.name)
        return {"ok": False, "task": task, "error": task["error_detail"]}
    if not query:
        query = code

    task = _update(store, task_id, on_event, status=STATUS_SEARCHING, stage="搜索中",
                   attempts=int(task.get("attempts") or 0) + 1, failure_reason="", error_detail="")

    if multi:
        try:
            results, batch, used_query, search_terms = _search_pool_with_code_fallback(
                pool, query, code, limit=20)
        except Exception as exc:  # noqa: BLE001
            reason, detail = classify_error(exc)
            task = _update(store, task_id, on_event, status=STATUS_FAILED, stage="失败",
                           failure_reason=reason, error_detail=detail)
            return {"ok": False, "task": task, "error": detail}
        if not results:
            fails = [a for a in (getattr(batch, "attempts", None) or []) if not a.ok]
            detail = "数据源未搜索到“%s”的结果" % used_query
            if len(search_terms) > 1:
                detail += "（已尝试：%s）" % "、".join(search_terms)
            if fails:
                detail += "（失败来源：%s）" % "；".join(
                    "%s:%s" % (a.provider, a.error_type) for a in fails)
            task = _update(store, task_id, on_event, status=STATUS_UNMATCHED, stage="未匹配",
                           failure_reason=FAIL_NO_RESULT, error_detail=detail,
                           matched_id="", matched_url="", matched_title="")
            return {"ok": False, "task": task, "error": detail, "candidates": []}
        return _process_multi_search(
            store, pool, task_id, task, query, code, results, batch, output_dir,
            on_event=on_event, conflict_policy=conflict_policy,
            conflict_resolver=conflict_resolver, actor_aliases=actor_aliases,
            cancel=cancel, lock_nfo=lock_nfo, pause=pause,
            crop_poster_from_fanart=crop_poster_from_fanart, poster_watermark=poster_watermark,
            translation=translation,
            nfo_filter=nfo_filter,
        )

    try:
        results, used_query, search_terms = _search_single_with_code_fallback(single, query, code)
    except Exception as exc:  # noqa: BLE001
        reason, detail = classify_error(exc)
        task = _update(store, task_id, on_event, status=STATUS_FAILED, stage="失败",
                       failure_reason=reason, error_detail=detail)
        return {"ok": False, "task": task, "error": detail}

    if not results:
        detail = "数据源未搜索到“%s”的结果" % used_query
        if len(search_terms) > 1:
            detail += "（已尝试：%s）" % "、".join(search_terms)
        task = _update(store, task_id, on_event, status=STATUS_UNMATCHED, stage="未匹配",
                       failure_reason=FAIL_NO_RESULT, error_detail=detail,
                       matched_id="", matched_url="", matched_title="")
        return {"ok": False, "task": task, "error": detail, "candidates": []}

    pick = auto_pick(query, results, code)
    if pick is None:
        detail = "搜索到 %d 个候选结果，无法确定唯一匹配，请人工选择" % len(results)
        task = _update(store, task_id, on_event, status=STATUS_CONFIRM, stage="待确认",
                       failure_reason=FAIL_AMBIGUOUS, error_detail=detail,
                       matched_id="", matched_url="", matched_title="")
        return {"ok": False, "task": task, "error": detail, "candidates": results}

    store.update_task(
        task_id, matched_id=str(pick.id), matched_url=pick.url or "",
        matched_title=pick.title or "", provider=primary_key,
    )
    return scrape_subject(
        store, single, task_id, pick.id, output_dir, on_event=on_event,
        conflict_policy=conflict_policy, conflict_resolver=conflict_resolver,
        actor_aliases=actor_aliases, cancel=cancel,
        lock_nfo=lock_nfo, pause=pause,
        crop_poster_from_fanart=crop_poster_from_fanart, poster_watermark=poster_watermark,
        translation=translation,
        nfo_filter=nfo_filter,
    )


def _obj_field(obj: Any, name: str, default: Any = "") -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _candidate_refs(pool: Any, candidate: Any) -> List[Any]:
    """人工确认候选后，把同一作品在其他已选数据源的详情也拉进来做字段互补。

    以所选候选来源为最高优先级，再按多源顺序用番号在其他源检索同一作品；
    其他源搜索失败或没有同番号结果时忽略，不影响已选候选本身。
    """
    from .providers.scheduler import ProviderRef
    from .providers.merger import normalize_candidate

    cand_provider = str(_obj_field(candidate, "provider") or pool.key)
    subject_id = str(_obj_field(candidate, "id"))
    title = str(_obj_field(candidate, "title") or "")
    url = str(_obj_field(candidate, "url") or "")
    refs: List[Any] = [ProviderRef(cand_provider, subject_id, 0, title, url)]
    number = _candidate_number(candidate)
    providers = list(getattr(pool, "providers", None) or [])
    if not number or len(providers) <= 1:
        return refs
    for provider in providers:
        key = str(getattr(provider, "key", "") or getattr(provider, "provider", "") or "")
        if not key or key == cand_provider:
            continue
        try:
            results = list(provider.search(number, limit=10) or [])
        except Exception:  # noqa: BLE001 - 其他源失败不影响人工确认
            continue
        for item in results:
            try:
                item_number = str(normalize_candidate(item).get("number") or "").strip().upper()
            except Exception:  # noqa: BLE001
                item_number = ""
            if item_number and item_number == number:
                refs.append(ProviderRef(
                    key, str(getattr(item, "id", "") or ""), len(refs),
                    str(getattr(item, "title", "") or ""),
                    str(getattr(item, "url", "") or ""),
                ))
                break
    return refs


def scrape_subject(store: TaskStore, provider: Any, task_id: int, subject_id: str,
                   output_dir, on_event: EventHandler = None,
                   meta: Optional[Metadata] = None,
                   conflict_policy: str = "fail",
                   conflict_resolver=None,
                   actor_aliases: Optional[Dict[str, str]] = None,
                   cancel=None,
                   lock_nfo: bool = True,
                   pause=None,
                   merged=None,
                   crop_poster_from_fanart: bool = False, poster_watermark: Any = None,
                   translation: Any = None, nfo_filter: Any = None) -> Dict[str, Any]:
    """抓取详情并按第一主演整理移动（支持单 Provider 或 ProviderPool；带锁定覆盖与 Work 登记）。"""
    pool = _as_pool(provider, store=store, on_event=on_event)
    multi = _is_multi(pool)
    single = None if multi else pool.providers[0]
    primary_key = pool.key
    task = store.get(task_id)
    if task is None:
        return {"ok": False, "error": "任务不存在：%s" % task_id, "task": None}
    task = _update(store, task_id, on_event, status=STATUS_SCRAPING, stage="抓取元数据",
                   provider=primary_key, failure_reason="", error_detail="")
    if meta is None:
        try:
            if multi:
                from .providers.scheduler import ProviderRef
                ref_key = str(task.get("provider") or primary_key)
                merged = pool.fetch_merged([ProviderRef(ref_key, str(subject_id), 0)])
                meta = merged.metadata
            else:
                meta = single.fetch_metadata(str(subject_id))
        except Exception as exc:  # noqa: BLE001
            reason, detail = classify_error(exc)
            task = _update(store, task_id, on_event, status=STATUS_FAILED, stage="失败",
                           failure_reason=reason, error_detail="抓取详情失败：%s" % detail)
            return {"ok": False, "task": task, "error": task["error_detail"]}
    if meta is None:
        task = _update(store, task_id, on_event, status=STATUS_FAILED, stage="失败",
                       failure_reason=FAIL_PARSE, error_detail="数据源未返回元数据")
        return {"ok": False, "task": task, "error": task["error_detail"]}

    # 单源路径同样走统一的标签清洗；清洗前快照保留为 field_sources 原始值。
    raw_meta: Optional[Metadata] = None
    if merged is None or not getattr(merged, "merge_report", None):
        try:
            raw_meta = copy.deepcopy(meta)
            meta, _cleaned = taxonomy.normalize_metadata(meta)
        except Exception:  # noqa: BLE001 - 清洗失败不改变原始元数据
            raw_meta = None

    # 用户锁定字段：已有作品（按外部 ID 匹配）的锁定覆盖永远优先于本次抓取结果
    existing_work_id = None
    try:
        meta, existing_work_id = workstore.apply_existing_overrides(store, meta)
    except Exception:  # noqa: BLE001 - 读取覆盖失败不阻塞刮削
        existing_work_id = None

    # NFO 内容过滤（可选）：不写入导演 / 男演员。此处统一过滤，使目录命名、NFO、作品库
    # 与翻译保护词使用同一份干净元数据；未开启时行为与原版本完全一致。
    try:
        meta, filter_report = nfo_filters.apply_with_report(meta, nfo_filter)
        for line in nfo_filters.report_lines(filter_report):
            _log(on_event, line)
    except Exception as exc:  # noqa: BLE001 - 过滤失败不阻塞刮削，保留原始元数据
        _log(on_event, "NFO 内容过滤失败（保持原元数据）：%s" % exc)

    # Poster 去水印：候选仅有 JAVDB 带站名水印的整张封面（或暂无海报）时，用同一番号
    # 从已启用的 JavBus / FANZA 补充官方无水印竖版原图；失败只记日志，不影响刮削。
    try:
        from . import poster_sources
        poster_sources.supplement_clean_poster(meta, pool, log=lambda msg: _log(on_event, msg))
    except Exception as exc:  # noqa: BLE001
        _log(on_event, "Poster 官方无水印来源补全跳过：%s" % exc)

    video_path = task["video_path"]
    # 增量功能：在移动源文件之前识别影片属性（文件名标记 + 同名字幕），
    # 用于最终 Poster 水印与 SQLite 结构化保存；识别失败时按普通影片处理。
    try:
        attributes = attributes_for_video(video_path)
    except Exception:  # noqa: BLE001 - 属性识别绝不影响刮削主流程
        attributes = None
    if attributes is not None:
        _log(on_event, "影片属性：%s；水印：%s" % (
            attributes.subtitle_source if attributes.has_chinese_subtitle else "无字幕属性",
            " + ".join(attributes.watermark_labels) if attributes.watermark_labels else "无"))
    actor = actor_folder_name(meta, actor_aliases)
    movie_title = movie_folder_name(meta, video_path, actor_aliases)
    task = _update(
        store, task_id, on_event, status=STATUS_MOVING, stage="下载图片 / 写入 NFO 并移动",
        matched_id=str(meta.id or subject_id),
        matched_url=meta.detail_url or task.get("matched_url") or "",
        matched_title=meta.display_title(),
        actor=actor, movie_title=movie_title,
        provider=meta.provider or primary_key,
    )

    if not str(output_dir or "").strip():
        task = _update(store, task_id, on_event, status=STATUS_FAILED, stage="失败",
                       failure_reason=FAIL_MOVE,
                       error_detail="未设置整理输出目录，无法移动影片（源文件保留在原位置）")
        return {"ok": False, "task": task, "error": task["error_detail"]}

    def on_move_progress(done: int, total: int) -> None:
        pct = int(done * 100 / total) if total else 100
        _emit(on_event, {
            "type": "move_progress", "task_id": task_id,
            "video_name": Path(video_path).name, "done": int(done),
            "total": int(total), "percent": pct,
        })

    # 翻译只作用于展示用副本：raw_meta / merged 与 workstore 仍保留原文快照
    display_meta = meta
    if translation is not None and getattr(translation, "enabled", False):
        try:
            from .translator import apply_translation

            translation_aliases = actor_aliases
            if str(getattr(translation, "engine", "") or "").strip().lower() == "api":
                try:
                    from .local_translator_api import actor_aliases_from_store

                    translation_aliases = actor_aliases_from_store(store, actor_aliases)
                except Exception:  # noqa: BLE001 - 演员资料库读取失败不影响翻译
                    translation_aliases = actor_aliases
            display_meta = apply_translation(
                meta, translation, log=lambda msg: _log(on_event, msg),
                actor_aliases=translation_aliases,
            )
        except Exception as exc:  # noqa: BLE001 - 翻译失败降级保留原文
            _log(on_event, "翻译初始化失败，保留原文：%s" % exc)
            display_meta = meta

    op_journal, op_batch = _op_context()
    outcome = organize_video(
        single if single is not None else pool, display_meta, video_path, output_dir,
        log=lambda msg: _log(on_event, msg),
        actor_aliases=actor_aliases,
        conflict_policy=conflict_policy,
        conflict_resolver=conflict_resolver,
        on_progress=on_move_progress,
        cancel=cancel,
        pause=(lambda: _is_paused(pause)) if pause is not None else None,
        lock_nfo=lock_nfo,
        journal=op_journal,
        batch_id=op_batch,
        task_id=int(task_id),
        work_id=str(existing_work_id or ""),
        attributes=attributes,
        crop_poster_from_fanart=crop_poster_from_fanart, poster_watermark=poster_watermark,
        nfo_filter=nfo_filter,
        protected_paths=_protected_source_videos(),
    )
    if outcome.ok:
        if attributes is not None:
            try:
                persist_attributes(store, attributes, task_id=task_id, video_path=video_path)
            except Exception:  # noqa: BLE001 - 属性保存失败不影响整理成功
                pass
        work_id = existing_work_id
        try:
            work_id = workstore.persist_success(
                store, meta, task_id=task_id,
                media_path=str(outcome.target_video or ""),
                merged=merged, work_id=existing_work_id, raw_meta=raw_meta,
            )
        except Exception:  # noqa: BLE001 - 持久化失败不改变整理成功结果
            pass
        if merged is not None and getattr(merged, "merge_report", None):
            try:
                from .providers.merger import format_merge_summary
                summary = format_merge_summary(merged)
                if summary:
                    _log(on_event, "合并摘要：%s" % summary)
            except Exception:  # noqa: BLE001 - 日志摘要不影响整理结果
                pass
        try:
            from .media_library import after_scrape_success
            after_scrape_success(store, task_id, str(outcome.target_video or ""),
                                 work_id=work_id, meta=meta)
        except Exception:  # noqa: BLE001 - 探测/字幕关联失败不影响整理结果
            pass
        _notify_emby(on_event)
        success_fields = dict(
            status=STATUS_SUCCESS, stage="完成",
            failure_reason="", error_detail="",
            output_path=str(outcome.target_video or outcome.target_dir),
            moved=1, actor=outcome.actor, movie_title=outcome.movie_title,
        )
        # 文件名里识别不出番号时（如欧美场景），用数据源刮削出的番号回填任务，便于界面显示与检索
        meta_number = str(meta.number or "").strip()
        if meta_number and not str(task.get("code") or "").strip():
            success_fields["code"] = meta_number
        task = _update(store, task_id, on_event, **success_fields)
        if work_id:
            try:
                task = store.get(task_id) or task
            except Exception:  # noqa: BLE001
                pass
        _log(on_event, "整理成功：%s → %s" % (Path(video_path).name, outcome.target_dir))
        return {"ok": True, "task": task, "outcome": outcome, "work_id": work_id}

    if outcome.skipped:
        task = _update(
            store, task_id, on_event, status=STATUS_SKIPPED,
            stage="目标冲突，已跳过（源文件保留）",
            failure_reason="", error_detail=outcome.detail, output_path="", moved=0,
        )
        _log(on_event, "已跳过［%s］：%s" % (Path(video_path).name, outcome.detail))
        return {"ok": False, "skipped": True, "task": task, "outcome": outcome,
                "error": outcome.detail}

    task = _update(
        store, task_id, on_event, status=STATUS_FAILED, stage="失败",
        failure_reason=outcome.reason, error_detail=outcome.detail,
        output_path="", moved=0,
    )
    _log(on_event, "整理失败［%s］：%s" % (Path(video_path).name, outcome.detail))
    return {"ok": False, "task": task, "outcome": outcome, "error": outcome.detail}


def scrape_candidate(store: TaskStore, provider: Any, task_id: int, candidate,
                     output_dir, on_event: EventHandler = None,
                     conflict_policy: str = "fail",
                     conflict_resolver=None,
                     actor_aliases: Optional[Dict[str, str]] = None,
                     cancel=None,
                     lock_nfo: bool = True,
                     pause=None,
                     crop_poster_from_fanart: bool = False, poster_watermark: Any = None,
                     translation: Any = None, nfo_filter: Any = None) -> Dict[str, Any]:
    """人工选择候选影片后执行刮削整理（记录人工确认；多源模式下合并该候选详情）。"""
    pool = _as_pool(provider, store=store, on_event=on_event)
    task = store.get(task_id)
    if task is None:
        return {"ok": False, "error": "任务不存在：%s" % task_id, "task": None}
    subject_id = str(_obj_field(candidate, "id"))
    cand_provider = str(_obj_field(candidate, "provider") or pool.key)
    cand_title = str(_obj_field(candidate, "title") or "")
    cand_url = str(_obj_field(candidate, "url") or "")

    if _is_multi(pool):
        try:
            refs = _candidate_refs(pool, candidate)
            merged = pool.fetch_merged(refs)
        except Exception as exc:  # noqa: BLE001
            reason, detail = classify_error(exc)
            task_now = _update(store, task_id, on_event, status=STATUS_FAILED, stage="失败",
                               failure_reason=reason, error_detail="抓取详情失败：%s" % detail)
            return {"ok": False, "task": task_now, "error": task_now["error_detail"]}
        meta = merged.metadata
        try:
            thresholds = _match_thresholds(pool)
            qinfo = query_info_from_text(str(task.get("query") or task.get("code") or ""),
                                         str(task.get("code") or ""))
            d = verify_metadata_match(qinfo, meta, weights=_match_weights(pool),
                                      thresholds=thresholds)
            store.save_match_decision(
                make_file_key(task["video_path"]), cand_provider, subject_id,
                score=d.score, decision="manual_confirm", conflict=d.veto_reason,
                decided_by="manual", breakdown=d.to_dict(),
                evidence_weight=int(d.evidence_weight), missing_fields=d.missing_fields,
                veto=d.veto,
            )
        except Exception:  # noqa: BLE001
            pass
        store.update_task(
            task_id, matched_id=str(meta.id or subject_id),
            matched_url=str(meta.detail_url or cand_url),
            matched_title=str(meta.title or cand_title),
            provider=str(meta.provider or cand_provider),
        )
        return scrape_subject(
            store, pool, task_id, str(meta.id or subject_id), output_dir,
            on_event=on_event, meta=meta, merged=merged,
            conflict_policy=conflict_policy, conflict_resolver=conflict_resolver,
            actor_aliases=actor_aliases, cancel=cancel, lock_nfo=lock_nfo, pause=pause,
            crop_poster_from_fanart=crop_poster_from_fanart, poster_watermark=poster_watermark,
            translation=translation,
            nfo_filter=nfo_filter,
        )

    # 单源：保持旧行为，仅额外写入人工确认记录（decided_by=manual）
    store.update_task(
        task_id, matched_id=subject_id, matched_url=cand_url,
        matched_title=cand_title, provider=cand_provider,
    )
    try:
        qinfo = query_info_from_text(str(task.get("query") or task.get("code") or ""),
                                     str(task.get("code") or ""))
        d = score_candidate(qinfo, candidate)
        store.save_match_decision(
            make_file_key(task["video_path"]), cand_provider, subject_id,
            score=d.score, decision="manual_confirm", conflict=d.veto_reason,
            decided_by="manual", breakdown=d.to_dict(),
            evidence_weight=int(d.evidence_weight), missing_fields=d.missing_fields, veto=d.veto,
        )
    except Exception:  # noqa: BLE001
        pass
    return scrape_subject(
        store, pool.providers[0], task_id, subject_id, output_dir, on_event=on_event,
        conflict_policy=conflict_policy, conflict_resolver=conflict_resolver,
        actor_aliases=actor_aliases, cancel=cancel, lock_nfo=lock_nfo, pause=pause,
        crop_poster_from_fanart=crop_poster_from_fanart, poster_watermark=poster_watermark,
        translation=translation,
        nfo_filter=nfo_filter,
    )


def retry_task(store: TaskStore, provider: BaseProvider, task_id: int, output_dir,
               keyword: Optional[str] = None, on_event: EventHandler = None,
               conflict_policy: str = "fail",
               conflict_resolver=None,
               actor_aliases: Optional[Dict[str, str]] = None,
               cancel=None,
               lock_nfo: bool = True,
               pause=None,
               crop_poster_from_fanart: bool = False, poster_watermark: Any = None,
               translation: Any = None, nfo_filter: Any = None) -> Dict[str, Any]:
    """失败任务重新搜索并自动处理（可手动指定关键词/番号）。"""
    task = store.get(task_id)
    if task is None:
        return {"ok": False, "error": "任务不存在：%s" % task_id, "task": None}
    return process_video(
        store, provider, task["video_path"], output_dir,
        on_event=on_event, query_override=keyword, task_id=task_id,
        conflict_policy=conflict_policy, conflict_resolver=conflict_resolver,
        actor_aliases=actor_aliases, cancel=cancel,
        lock_nfo=lock_nfo, pause=pause,
        crop_poster_from_fanart=crop_poster_from_fanart, poster_watermark=poster_watermark,
        translation=translation,
        nfo_filter=nfo_filter,
    )


# ------------------------------------------------------------------ 按网址刮削
def preview_url(provider: Any, url: str) -> Tuple[str, Metadata]:
    """解析详情页 URL 并抓取元数据用于预览（多源池：路由到支持该网址的源并可合并）。

    数据源不支持该网址时抛出 UnsupportedUrlError（明确提示，不伪造成功）。
    """
    pool = _as_pool(provider)
    if _is_multi(pool):
        from .providers.scheduler import ProviderRef
        target, subject_id = pool.resolve_url(url)
        key = str(getattr(target, "key", "") or "")
        merged = pool.fetch_merged([ProviderRef(key, str(subject_id), 0)])
        return str(subject_id), merged.metadata
    single = pool.providers[0] if pool.providers else provider
    subject_id = resolve_url(single, url)
    meta = single.fetch_metadata(subject_id)
    if meta is None:
        raise ParseError("数据源未返回元数据")
    return subject_id, meta


def scrape_url(store: TaskStore, provider: Any, task_id: int, url: str,
               output_dir, on_event: EventHandler = None,
               conflict_policy: str = "fail",
               conflict_resolver=None,
               actor_aliases: Optional[Dict[str, str]] = None,
               cancel=None,
               lock_nfo: bool = True,
               pause=None,
               crop_poster_from_fanart: bool = False, poster_watermark: Any = None,
               translation: Any = None, nfo_filter: Any = None) -> Dict[str, Any]:
    """按详情页 URL 刮削并整理；不支持的网址明确报错且不修改原任务状态。"""
    pool = _as_pool(provider, store=store, on_event=on_event)
    primary_key = pool.key
    try:
        subject_id, meta = preview_url(pool, url)
    except UnsupportedUrlError as exc:
        return {"ok": False, "error": str(exc), "reason": FAIL_UNSUPPORTED_URL}
    except Exception as exc:  # noqa: BLE001
        reason, detail = classify_error(exc)
        return {"ok": False, "error": detail, "reason": reason}
    store.update_task(
        task_id, provider=str(meta.provider or primary_key), matched_id=subject_id,
        matched_url=meta.detail_url or url, matched_title=meta.display_title(),
    )
    return scrape_subject(
        store, pool, task_id, subject_id, output_dir,
        on_event=on_event, meta=meta,
        conflict_policy=conflict_policy, conflict_resolver=conflict_resolver,
        actor_aliases=actor_aliases, cancel=cancel,
        lock_nfo=lock_nfo, pause=pause,
        crop_poster_from_fanart=crop_poster_from_fanart, poster_watermark=poster_watermark,
        translation=translation,
        nfo_filter=nfo_filter,
    )


# ------------------------------------------------------------------ 暂停 / 继续
def _is_paused(pause) -> bool:
    """pause 可为 threading.Event（调用 is_set）或返回 bool 的函数；None 表示不暂停。"""
    if pause is None:
        return False
    try:
        flag = pause.is_set() if hasattr(pause, "is_set") else pause()
        return bool(flag)
    except Exception:  # noqa: BLE001 - 暂停回调异常按未暂停处理
        return False


def _wait_if_paused(pause, stop_event=None) -> bool:
    """暂停时阻塞等待恢复；返回 True 表示等待期间收到停止信号。"""
    while _is_paused(pause):
        if stop_event is not None and stop_event.is_set():
            return True
        time.sleep(0.05)
    return bool(stop_event is not None and stop_event.is_set())


def _pause_gate(pause, stop_event, on_event: EventHandler = None) -> bool:
    """在每部影片开始前调用：暂停则阻塞等待，并发出 paused 事件；返回 True 表示应停止。"""
    if stop_event is not None and stop_event.is_set():
        return True
    if not _is_paused(pause):
        return False
    _emit(on_event, {"type": "paused", "paused": True})
    stopped = _wait_if_paused(pause, stop_event)
    _emit(on_event, {"type": "paused", "paused": False})
    return stopped


# ------------------------------------------------------------------ 批量
def _empty_summary(total: int) -> Dict[str, Any]:
    return {
        "total": int(total), "done": 0, "success": 0, "failed": 0,
        "unmatched": 0, "confirm": 0, "skipped": 0, "stopped": False,
    }


def _account(summary: Dict[str, Any], res: Dict[str, Any]) -> None:
    task = res.get("task") or {}
    status = task.get("status")
    if res.get("skipped"):
        summary["skipped"] += 1
    elif status == STATUS_SUCCESS:
        summary["success"] += 1
    elif status == STATUS_UNMATCHED:
        summary["unmatched"] += 1
    elif status == STATUS_CONFIRM:
        summary["confirm"] += 1
    elif status == STATUS_FAILED:
        summary["failed"] += 1


def process_batch(store: TaskStore, provider: BaseProvider, videos: Sequence,
                  output_dir, stop_event=None, on_event: EventHandler = None,
                  conflict_policy: str = "fail",
                  conflict_resolver=None,
                  actor_aliases: Optional[Dict[str, str]] = None,
                  lock_nfo: bool = True,
                  skip_if_nfo: bool = True,
                  pause=None,
                  crop_poster_from_fanart: bool = False, poster_watermark: Any = None,
                  journal: Any = None,
                  batch_id: str = "",
                  batch_kind: str = "scrape",
                  translation: Any = None, nfo_filter: Any = None) -> Dict[str, Any]:
    """批量队列：逐部处理，单个失败不影响其他影片；支持停止（移动中即时取消）与暂停/继续
    （每部影片之间、跨盘复制分块之间检查暂停）。

    journal（可选）：传入 OperationJournal 时为本批次创建审计批次并记录整理操作。
    """
    videos = list(videos or [])
    summary = _empty_summary(len(videos))
    created_batch = ""
    token = None
    protect_token = _PROTECTED_SOURCE_VIDEOS.set(
        tuple(_abs_path(str(v)) for v in videos if str(v or "").strip()))
    if journal is not None:
        try:
            if not batch_id:
                batch_id = journal.new_batch(
                    batch_kind, output_root=str(output_dir or ""),
                    options={"conflict_policy": conflict_policy, "total": len(videos)})
                created_batch = batch_id
            token = _OP_CONTEXT.set((journal, batch_id))
        except Exception:  # noqa: BLE001 - 审计失败不影响批量刮削
            journal, token = None, None
    try:
        for index, video in enumerate(videos, 1):
            if _pause_gate(pause, stop_event, on_event):
                summary["stopped"] = True
                break
            try:
                res = process_video(
                    store, provider, video, output_dir, on_event=on_event,
                    conflict_policy=conflict_policy, conflict_resolver=conflict_resolver,
                    actor_aliases=actor_aliases, cancel=stop_event,
                    lock_nfo=lock_nfo, skip_if_nfo=skip_if_nfo, pause=pause,
                    crop_poster_from_fanart=crop_poster_from_fanart, poster_watermark=poster_watermark,
                    translation=translation,
                    nfo_filter=nfo_filter,
                )
            except Exception as exc:  # noqa: BLE001 - 单部影片异常不得中断批次
                res = {"ok": False, "error": "处理异常：%s" % exc, "task": None}
                _log(on_event, "处理［%s］时发生异常：%s" % (Path(str(video)).name, exc))
            _account(summary, res)
            summary["done"] = index
            _emit(on_event, {"type": "progress", **summary})
    finally:
        try:
            _PROTECTED_SOURCE_VIDEOS.reset(protect_token)
        except Exception:  # noqa: BLE001
            pass
        if token is not None:
            try:
                _OP_CONTEXT.reset(token)
            except Exception:  # noqa: BLE001
                pass
        if journal is not None and created_batch:
            try:
                journal.finish_batch(created_batch, "finished", summary=dict(summary))
            except Exception:  # noqa: BLE001
                pass
    return summary


def process_task_ids(store: TaskStore, provider: BaseProvider, task_ids: Sequence[int],
                     output_dir, stop_event=None, on_event: EventHandler = None,
                     keyword: Optional[str] = None,
                     conflict_policy: str = "fail",
                     conflict_resolver=None,
                     actor_aliases: Optional[Dict[str, str]] = None,
                     lock_nfo: bool = True,
                     pause=None,
                     crop_poster_from_fanart: bool = False, poster_watermark: Any = None,
                     journal: Any = None,
                     batch_id: str = "",
                     batch_kind: str = "retry",
                     translation: Any = None, nfo_filter: Any = None) -> Dict[str, Any]:
    """批量重试指定任务（失败任务中心勾选后调用）；支持停止与暂停/继续。"""
    task_ids = list(task_ids or [])
    summary = _empty_summary(len(task_ids))
    created_batch = ""
    token = None
    protected_tasks: List[str] = []
    for tid in task_ids:
        try:
            task_row = store.get(int(tid))
        except Exception:  # noqa: BLE001 - 任务读取失败时仅少一条保护路径
            task_row = None
        path = str((task_row or {}).get("video_path") or "").strip()
        if path:
            protected_tasks.append(_abs_path(path))
    protect_token = _PROTECTED_SOURCE_VIDEOS.set(tuple(protected_tasks))
    if journal is not None:
        try:
            if not batch_id:
                batch_id = journal.new_batch(
                    batch_kind, output_root=str(output_dir or ""),
                    options={"conflict_policy": conflict_policy, "total": len(task_ids)})
                created_batch = batch_id
            token = _OP_CONTEXT.set((journal, batch_id))
        except Exception:  # noqa: BLE001
            journal, token = None, None
    try:
        for index, task_id in enumerate(task_ids, 1):
            if _pause_gate(pause, stop_event, on_event):
                summary["stopped"] = True
                break
            try:
                res = retry_task(store, provider, int(task_id), output_dir,
                                 keyword=keyword, on_event=on_event,
                                 conflict_policy=conflict_policy, conflict_resolver=conflict_resolver,
                                 actor_aliases=actor_aliases, cancel=stop_event,
                                 lock_nfo=lock_nfo, pause=pause,
                                 crop_poster_from_fanart=crop_poster_from_fanart, poster_watermark=poster_watermark,
                                 translation=translation, nfo_filter=nfo_filter)
            except Exception as exc:  # noqa: BLE001
                res = {"ok": False, "error": "重试异常：%s" % exc, "task": None}
                _log(on_event, "重试任务 %s 时发生异常：%s" % (task_id, exc))
            _account(summary, res)
            summary["done"] = index
            _emit(on_event, {"type": "progress", **summary})
    finally:
        try:
            _PROTECTED_SOURCE_VIDEOS.reset(protect_token)
        except Exception:  # noqa: BLE001
            pass
        if token is not None:
            try:
                _OP_CONTEXT.reset(token)
            except Exception:  # noqa: BLE001
                pass
        if journal is not None and created_batch:
            try:
                journal.finish_batch(created_batch, "finished", summary=dict(summary))
            except Exception:  # noqa: BLE001
                pass
    return summary
