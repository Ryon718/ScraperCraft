# -*- coding: utf-8 -*-
"""命令行模式：search / scrape / batch（旧版单目录写入）/ organize（自动整理）/ probe（插件调试）。

默认启用搜索/详情本地缓存（config.json 的 cache 设置）；--no-cache 可临时关闭。
"""

from __future__ import annotations

import re
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import List, Optional

from . import nfo_filters, pipeline
from .cache import ResultCache, wrap_provider
from .batch import (
    STATUS_CONFIRM,
    STATUS_FAILED,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    STATUS_UNMATCHED,
    BatchState,
)
from .config import AppConfig, DEFAULT_PROVIDER, MultiSourceSettings, NetworkSettings
from .engine import existing_assets, fetch_meta, plan_outputs, write_assets
from .errors import ScraperError
from .models import SearchResult
from .naming import parse_episode
from .paths import cache_dir, config_path, db_path
from .providers import create_provider, provider_choices
from .providers.base import BaseProvider
from .providers.scheduler import ProviderPool, ProviderRef
from .taskstore import TaskStore


def build_provider(args) -> BaseProvider:
    """按 命令行参数 > config.json > 默认值 的顺序解析数据源与网络设置。"""
    cfg_path = Path(args.config).expanduser() if getattr(args, "config", "") else config_path()
    cfg = AppConfig.load(cfg_path)
    key = (getattr(args, "provider", "") or cfg.provider or DEFAULT_PROVIDER).strip()
    network = NetworkSettings(
        proxy=getattr(args, "proxy", None) if getattr(args, "proxy", None) is not None else cfg.network.proxy,
        interval=getattr(args, "interval", None) if getattr(args, "interval", None) is not None else cfg.network.interval,
        timeout=getattr(args, "timeout", None) if getattr(args, "timeout", None) is not None else cfg.network.timeout,
        cookie=getattr(args, "cookie", None) if getattr(args, "cookie", None) is not None else cfg.network.cookie,
    ).normalized()
    provider = create_provider(key, network, cfg.provider_options.get(key, {}))
    if getattr(args, "no_cache", False) or not cfg.cache.enabled:
        return provider
    return wrap_provider(provider, ResultCache(
        cache_dir(), ttl_seconds=int(cfg.cache.ttl_hours) * 3600, enabled=True,
    ))


def _cli_config(args) -> AppConfig:
    cfg_path = Path(args.config).expanduser() if getattr(args, "config", "") else config_path()
    return AppConfig.load(cfg_path)


def _cli_network(args, cfg: AppConfig) -> NetworkSettings:
    return NetworkSettings(
        proxy=getattr(args, "proxy", None) if getattr(args, "proxy", None) is not None else cfg.network.proxy,
        interval=getattr(args, "interval", None) if getattr(args, "interval", None) is not None else cfg.network.interval,
        timeout=getattr(args, "timeout", None) if getattr(args, "timeout", None) is not None else cfg.network.timeout,
        cookie=getattr(args, "cookie", None) if getattr(args, "cookie", None) is not None else cfg.network.cookie,
    ).normalized()


def build_pool(args) -> ProviderPool:
    """按命令行参数与配置组装数据源池（单源池或并行多源池）。

    - ``--provider`` 显式指定且未加 ``--multi`` / ``--providers`` 时强制单源；
    - ``--multi`` 启用多源，``--no-multi`` 强制单源；
    - 否则沿用 config.json 的 ``multi.enabled``（默认关闭，保持 v0.7 行为）。
    """
    cfg = _cli_config(args)
    network = _cli_network(args, cfg)
    cache = None
    if not getattr(args, "no_cache", False) and cfg.cache.enabled:
        cache = ResultCache(cache_dir(), ttl_seconds=int(cfg.cache.ttl_hours) * 3600, enabled=True)

    def make(key: str) -> Any:
        provider = create_provider(key, network, cfg.provider_options.get(key, {}))
        return wrap_provider(provider, cache) if cache is not None else provider

    explicit = str(getattr(args, "provider", "") or "").strip()
    single_key = str(getattr(args, "provider", "") or cfg.provider or DEFAULT_PROVIDER).strip()
    raw_providers = getattr(args, "providers", "") or ""
    arg_providers = [x.strip() for x in str(raw_providers).split(",") if x.strip()]
    force_multi = bool(getattr(args, "multi", False)) or bool(arg_providers)
    force_single = bool(getattr(args, "no_multi", False)) or (bool(explicit) and not force_multi)
    multi_enabled = force_multi or (bool(cfg.multi.enabled) and not force_single)
    settings = cfg.multi.normalized()
    if not multi_enabled:
        key = arg_providers[0] if arg_providers and not explicit else single_key
        return ProviderPool([make(key)], MultiSourceSettings(enabled=False, providers=[key]))
    keys: List[str] = []
    for k in (arg_providers or list(settings.providers) or [x[0] for x in provider_choices()]):
        if k not in keys:
            keys.append(k)
    if explicit and explicit not in keys:
        keys.insert(0, explicit)
    if not keys:
        keys = [single_key]
    settings = MultiSourceSettings(
        enabled=True, providers=keys, concurrency=settings.concurrency,
        timeout=settings.timeout, retries=settings.retries,
        auto_threshold=settings.auto_threshold, confirm_threshold=settings.confirm_threshold,
        weights=settings.weights,
    ).normalized()
    return ProviderPool([make(k) for k in keys], settings)


def _pool_mode(provider: Any) -> bool:
    return isinstance(provider, ProviderPool) and len(provider.providers) > 1


def _search_candidates(provider: Any, keyword: str, limit: int = 20):
    """返回 (candidates, batch_or_None)；pool 多源时使用并行搜索。"""
    if isinstance(provider, ProviderPool) and len(provider.providers) > 1:
        batch = provider.search_all(keyword, limit=limit)
        return list(batch.candidates), batch
    return list(provider.search(keyword, limit=limit) or []), None


def _print_attempts(batch) -> None:
    if batch is None:
        return
    for a in batch.attempts:
        if a.ok:
            print("  - 来源 %s：%d 条（%.2fs）" % (a.provider, a.count, a.elapsed))
        else:
            print("  - 来源 %s：失败 [%s] %s" % (a.provider, a.error_type, a.error))


def _print_results(items: List[SearchResult]) -> None:
    for i, item in enumerate(items, 1):
        sub = item.sub_title or ""
        sub_part = " / %s" % sub if sub and sub != item.title else ""
        prov_part = " 来源=%s" % (item.provider or "-")
        score_part = " 分=%.0f" % float(item.score or 0) if float(item.score or 0) else ""
        print("  %2d. %s (%s) [%s]%s%s%s" % (
            i, item.title, item.year or "-", item.kind_label, sub_part, prov_part, score_part))
        print("      详情页：%s" % item.url)


def _ask_pick(max_index: int, prompt: str = "选择编号（直接回车=取消）") -> Optional[int]:
    try:
        raw = input(prompt + "：").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    if not raw:
        return None
    try:
        idx = int(raw)
    except ValueError:
        print("无效编号")
        return None
    if 1 <= idx <= max_index:
        return idx - 1
    print("编号超出范围")
    return None


def _ask_conflict(existing) -> str:
    print("以下文件已存在：")
    for f in existing:
        print("  -", Path(f).name)
    while True:
        try:
            choice = input("选择：o=覆盖 / k=保留 / c=取消（默认 k）：").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return "cancel"
        if choice in ("", "k", "keep", "保留"):
            return "keep"
        if choice in ("o", "overwrite", "覆盖"):
            return "overwrite"
        if choice in ("c", "cancel", "取消"):
            return "cancel"
        print("请输入 o / k / c")


def _scrape_one(provider: BaseProvider, item: SearchResult, directory: Path, args,
                video_path: Optional[Path] = None, meta=None):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    if meta is None:
        meta = fetch_meta(provider, item.id)
    plan = plan_outputs(directory, meta.display_title())
    existing = existing_assets(plan)
    overwrite = False
    if existing:
        if getattr(args, "overwrite", False):
            overwrite = True
        elif getattr(args, "keep", False):
            overwrite = False
        else:
            mode = _ask_conflict(existing)
            if mode == "cancel":
                print("已取消。")
                return None
            overwrite = (mode == "overwrite")
    parsed = parse_episode(Path(video_path).stem) if video_path else None
    season, episode = parsed if parsed else (None, None)
    lib = _cli_config(args).library
    crop_poster_from_fanart = bool(lib.poster_crop_from_fanart)
    result = write_assets(provider, meta, directory, overwrite=overwrite,
                          log=lambda m: print("  " + m), season=season, episode=episode,
                          crop_poster_from_fanart=crop_poster_from_fanart,
                          nfo_filter=nfo_filters.settings_from_library(lib))
    print("完成：%s（写入 %d，保留 %d，缺失 %d）" % (
        plan.base_name, len(result.written), len(result.skipped), len(result.missing)))
    return result


def cmd_search(provider: Any, args) -> int:
    results, batch = _search_candidates(provider, args.keyword, limit=args.limit or 20)
    _print_attempts(batch)
    if not results:
        print("未搜索到结果。")
        return 1
    print("共 %d 条结果：" % len(results))
    _print_results(results)
    return 0


def cmd_scrape(provider: BaseProvider, args) -> int:
    if not args.keyword:
        print("请提供关键词，例如：main.py --cli scrape \"流浪地球2\" --out D:\\Movies")
        return 1
    results, batch = _search_candidates(provider, args.keyword, limit=args.limit or 20)
    _print_attempts(batch)
    if not results:
        print("未搜索到结果。")
        return 1
    print("搜索“%s”的结果：" % args.keyword)
    _print_results(results)
    pick = args.pick
    if pick is None:
        picked = _ask_pick(len(results))
        if picked is None:
            print("已取消。")
            return 0
        pick = picked + 1
    if not (1 <= pick <= len(results)):
        print("编号超出范围。")
        return 1
    item = results[pick - 1]
    print("已选择：%s（%s）" % (item.title, item.url))
    out = Path(args.out).expanduser() if args.out else Path.cwd()
    meta = None
    if _pool_mode(provider):
        merged = provider.fetch_merged([ProviderRef(item.provider, item.id, 0)])
        meta = merged.metadata
        print("多源合并来源：%s" % "、".join(merged.matched_providers))
    _scrape_one(provider, item, out, args, meta=meta)
    return 0


def cmd_batch(provider: BaseProvider, args) -> int:
    if not args.folder:
        print("请提供影片目录，例如：main.py --cli batch D:\\Movies")
        return 1
    root = Path(args.folder).expanduser()
    if not root.is_dir():
        print("目录不存在：%s" % root)
        return 1
    state = BatchState.from_folder(root, provider=provider.key)
    if not state.tasks:
        print("目录中未找到视频文件。")
        return 1
    total = len(state.tasks)
    print("共扫描到 %d 个视频文件。" % total)

    for i, task in enumerate(state.tasks, 1):
        print("\n[%d/%d] %s" % (i, total, task.video.name))
        extra = "  番号：%s" % task.code if task.code else ""
        print("  搜索关键词：%s%s" % (task.query or "（空）", extra))
        try:
            candidates, batch = _search_candidates(provider, task.query)
            _print_attempts(batch)
        except Exception as exc:  # noqa: BLE001
            task.status = STATUS_FAILED
            task.error = str(exc)
            print("  搜索失败：%s" % exc)
            continue
        if not candidates:
            task.status = STATUS_UNMATCHED
            task.error = "数据源未搜索到结果"
            print("  未搜索到结果（已记录，可稍后重试）")
            continue
        task.candidates = candidates
        _print_results(candidates)
        while True:
            try:
                raw = input("  选择编号（s=跳过，q=退出，直接回车=稍后处理）：").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print()
                print("已退出。")
                return 0
            if raw in ("q", "quit"):
                print("已退出。")
                return 0
            if raw in ("s", "skip"):
                task.status = STATUS_SKIPPED
                break
            if raw == "":
                task.status = STATUS_CONFIRM
                break
            try:
                idx = int(raw)
            except ValueError:
                print("  请输入数字 / s / q")
                continue
            if 1 <= idx <= len(candidates):
                task.selected = candidates[idx - 1]
                try:
                    result = _scrape_one(provider, task.selected, task.video.parent, args,
                                         video_path=task.video)
                    if result is None:
                        task.status = STATUS_CONFIRM
                    else:
                        task.status = STATUS_SUCCESS
                        task.base_name = result.plan.base_name
                        task.written = list(result.written)
                        task.missing = list(result.missing)
                    break
                except Exception as exc:  # noqa: BLE001
                    task.status = STATUS_FAILED
                    task.error = str(exc)
                    print("  刮削失败：%s" % exc)
                    break
            print("  编号超出范围")

    st = state.stats()
    print("\n==== 批量结束 ====")
    print("成功：%d  失败：%d  待确认：%d  未匹配：%d  跳过：%d" % (
        st["success"], st["failed"], st["pending"], st["unmatched"], st["skipped"]))
    if st["failed"] or st["unmatched"]:
        print("失败 / 未匹配清单：")
        for task in state.tasks:
            if task.status in (STATUS_FAILED, STATUS_UNMATCHED):
                print("  [%s] %s  %s" % (task.status, task.video.name, task.error))
    return 0


def _fmt_size(size) -> str:
    try:
        value = float(size)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return ("%d %s" % (value, unit)) if unit == "B" else ("%.1f %s" % (value, unit))
        value /= 1024.0
    return "?"


def _print_meta(meta) -> None:
    """打印统一 Metadata 的全部字段，便于编写 / 调试数据源插件。"""
    print("元数据字段（已规范化，可直接生成 Emby NFO）：")
    for f in dataclass_fields(meta):
        value = getattr(meta, f.name)
        if f.name == "fanart_candidates":
            if value:
                parts = []
                for c in value:
                    if isinstance(c, dict):
                        parts.append(str(c.get("url") or ""))
                    else:
                        parts.append("%s (%sx%s)" % (getattr(c, "url", c), getattr(c, "width", 0) or "?", getattr(c, "height", 0) or "?"))
                text = "\n      ".join(p for p in parts if p) or "（空）"
            else:
                text = "（空）"
        elif isinstance(value, list):
            if f.name == "poster_urls":
                text = "\n      ".join(str(x) for x in value) if value else "（空）"
            else:
                text = "、".join(str(x) for x in value) if value else "（空）"
        elif f.name == "plot":
            raw = str(value or "")
            text = (raw[:97] + "…") if len(raw) > 100 else (raw or "（空）")
        else:
            text = str(value) if value not in (None, "") else "（空）"
        print("  %-18s %s" % (f.name + ":", text))


def cmd_probe(provider: Any, args) -> int:
    """插件调试：查看搜索结果与统一元数据字段（支持关键词与详情页 URL；多源时显示评分/来源/冲突）。"""
    keyword = str(getattr(args, "keyword", "") or "").strip()
    if not keyword:
        print("请提供关键词或详情页网址，例如：main.py --cli probe --provider douban 流浪地球2")
        return 1
    print("调试目标：%s" % keyword)
    multi = _pool_mode(provider)

    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", keyword):
        if not getattr(provider, "supports_direct_url", False):
            print("该数据源不支持“按网址刮削”，请改用关键词搜索。")
            return 1
        try:
            subject_id, meta = pipeline.preview_url(provider, keyword)
        except Exception as exc:  # noqa: BLE001
            print("网址解析 / 抓取失败：%s" % exc)
            return 1
        print("URL 解析成功：条目 ID = %s" % subject_id)
        _print_meta(meta)
        return 0

    try:
        results, batch = _search_candidates(provider, keyword, limit=getattr(args, "limit", 20) or 20)
    except Exception as exc:  # noqa: BLE001
        print("搜索失败：%s" % exc)
        return 1
    if batch is not None:
        _print_attempts(batch)
    print("搜索到 %d 条结果：" % len(results))
    if not results:
        return 1
    scored = {}
    if multi:
        from .matching import query_info_from_text, score_candidate
        qinfo = query_info_from_text(keyword)
        for item in results:
            scored[id(item)] = score_candidate(
                qinfo, item, weights=provider.settings.weights,
                thresholds={"auto": provider.settings.auto_threshold,
                            "confirm": provider.settings.confirm_threshold, "min_evidence": 70.0})
    for i, item in enumerate(results, 1):
        extra = ""
        if multi:
            d = scored.get(id(item))
            if d is not None:
                extra = " 来源=%s 评分=%.1f(%s)%s" % (
                    item.provider, d.score, d.decision,
                    " 否决=%s" % d.veto_reason if d.veto else "")
        print("  %2d. %s (%s) [%s] id=%s%s" % (
            i, item.title, item.year or "-", item.kind_label, item.id, extra))
        print("      详情页：%s" % item.url)
    pick = getattr(args, "pick", None) or 1
    if not (1 <= int(pick) <= len(results)):
        print("--pick 超出范围（1-%d）" % len(results))
        return 1
    item = results[int(pick) - 1]
    print("\n-- 第 %d 条元数据（%s） --" % (int(pick), item.id))
    try:
        if multi:
            merged = provider.fetch_merged([ProviderRef(item.provider, item.id, 0)])
            meta = merged.metadata
            print("多源合并来源：%s；字段来源记录 %d 条；冲突：%s" % (
                "、".join(merged.matched_providers), len(merged.sources),
                merged.conflict_summary() or "无"))
        else:
            meta = fetch_meta(provider, item.id)
    except Exception as exc:  # noqa: BLE001
        print("抓取详情失败：%s" % exc)
        return 1
    _print_meta(meta)
    print("\n提示：NFO / 图片落盘与整理移动由核心引擎自动完成；字段为空属正常情况（数据源未提供）。")
    return 0


def cmd_organize(provider: BaseProvider, args) -> int:
    """v0.4 自动整理：扫描 -> 搜索 -> 唯一可靠自动刮削 -> 第一主演目录 -> 移动 / 失败登记。"""
    sources = [str(s) for s in (getattr(args, "source", None) or []) if str(s).strip()]
    if getattr(args, "folder", ""):
        sources.append(str(args.folder))
    if not sources:
        print("请提供源目录，例如：main.py --cli organize --source D:\\待整理 --out E:\\EmbyLibrary")
        return 1
    out = str(getattr(args, "out", "") or "").strip()
    if not out:
        print("请提供整理输出目录：--out E:\\EmbyLibrary")
        return 1
    excludes = [str(s) for s in (getattr(args, "exclude", None) or []) if str(s).strip()]
    recursive = not bool(getattr(args, "no_recursive", False))
    videos = pipeline.collect_videos(sources, excludes, out, recursive)
    print("数据源：%s；扫描到 %d 个视频文件；输出目录：%s" % (
        provider.display_name or provider.key, len(videos), out))
    if not videos:
        print("未找到可处理的视频文件。")
        return 1
    store_path = getattr(args, "db", "") or str(db_path())
    store = TaskStore(store_path)
    try:
        pipeline.recover_on_startup(store, on_event=lambda ev: print("  " + str(ev.get("message") or "")))
    except Exception:  # noqa: BLE001
        pass
    cfg_path = Path(args.config).expanduser() if getattr(args, "config", "") else config_path()
    cfg = AppConfig.load(cfg_path)
    conflict = str(getattr(args, "conflict", "") or "fail").strip().lower()
    if conflict not in ("fail", "suffix", "overwrite", "skip"):
        conflict = "fail"
    try:
        def on_event(ev):
            kind = ev.get("type")
            if kind == "log":
                print("  " + str(ev.get("message") or ""))
            elif kind == "progress":
                print("[%d/%d] 成功 %d  失败 %d  未匹配 %d  待确认 %d  跳过 %d" % (
                    ev.get("done", 0), ev.get("total", 0), ev.get("success", 0), ev.get("failed", 0),
                    ev.get("unmatched", 0), ev.get("confirm", 0), ev.get("skipped", 0)))

        skip_if_nfo = bool(cfg.library.skip_if_nfo) and not bool(getattr(args, "ignore_existing_nfo", False))
        try:
            from .operations import OperationJournal
            journal = OperationJournal(store)
        except Exception:  # noqa: BLE001
            journal = None
        summary = pipeline.process_batch(
            store, provider, videos, out, on_event=on_event,
            conflict_policy=conflict, actor_aliases=dict(cfg.actor_aliases),
            lock_nfo=bool(cfg.library.lock_nfo), skip_if_nfo=skip_if_nfo,
            poster_watermark=cfg.library,
            nfo_filter=nfo_filters.settings_from_library(cfg.library),
            journal=journal,
        )
        print("\n==== 整理结束 ====")
        print("共 %d，成功 %d，失败 %d，未匹配 %d，待确认 %d，跳过 %d%s" % (
            summary["total"], summary["success"], summary["failed"], summary["unmatched"],
            summary["confirm"], summary["skipped"], "（已停止）" if summary["stopped"] else ""))
        fails = store.failure_tasks()
        if fails:
            print("失败 / 待确认任务（影片保留在原位置，可在图形界面“失败任务”页补刮）：")
            for t in fails:
                print("  [%s] %s：%s" % (
                    t.get("failure_reason") or "", Path(t["video_path"]).name,
                    (t.get("error_detail") or "")[:120]))
        print("任务数据库：%s" % store_path)
        return 0
    finally:
        store.close()


def cmd_provider_test(provider: Any, args) -> int:
    """数据源连接测试（不打印任何密钥；只输出状态与脱敏后的细节）。"""
    target = str(getattr(args, "provider", "") or "").strip()
    if isinstance(provider, ProviderPool):
        items = [(p.key, p) for p in provider.providers if not target or p.key == target]
    else:
        items = [(getattr(provider, "key", "?"), provider)]
    if not items:
        print("未找到数据源：%s" % target)
        return 1
    all_ok = True
    for key, p in items:
        tester = getattr(p, "test_connection", None)
        try:
            if callable(tester):
                res = tester()
                if not isinstance(res, dict):
                    res = {"ok": bool(res), "status": "ok" if res else "error", "detail": ""}
            elif callable(getattr(p, "health_check", None)):
                res = p.health_check()
                if not isinstance(res, dict):
                    res = {"ok": bool(res), "status": "", "detail": ""}
            else:
                res = {"ok": False, "status": "unsupported", "detail": "该数据源不支持连接测试"}
        except Exception as exc:  # noqa: BLE001
            from .http_client import redact_secrets
            res = {"ok": False, "status": "error", "detail": redact_secrets(str(exc))[:300]}
        ok = bool(res.get("ok"))
        all_ok = all_ok and ok
        print("连接测试 [%s]：%s（status=%s）%s" % (
            key, "成功" if ok else "失败", res.get("status") or ("ok" if ok else "error"),
            (" - " + str(res.get("detail")) if res.get("detail") else "")))
    return 0 if all_ok else 1


def cmd_organize_preview(provider: Any, args) -> int:
    """只读整理预览：计算目标目录/冲突/空间/NFO 差异，不创建、不移动、不删除任何文件。"""
    keyword = str(getattr(args, "keyword", "") or "").strip()
    if not keyword:
        print("请提供关键词或影片网址，例如：main.py --cli organize-preview 流浪地球2 --out E:\\EmbyLibrary")
        return 1
    if not str(getattr(args, "out", "") or "").strip():
        print("请提供 --out 输出目录（仅用于计算，不会创建）。")
        return 1
    cfg_file = Path(args.config).expanduser() if getattr(args, "config", "") else config_path()
    cfg = AppConfig.load(cfg_file)
    from .organizer import plan_organization
    multi = isinstance(provider, ProviderPool) and len(provider.providers) > 1
    primary = provider.providers[0] if isinstance(provider, ProviderPool) and provider.providers else provider
    meta = None
    if re.match(r"(?i)^https?://", keyword):
        from .engine import resolve_url
        try:
            sid = resolve_url(primary, keyword)
            meta = primary.fetch_metadata(str(sid))
        except Exception as exc:  # noqa: BLE001
            print("网址解析失败：%s" % exc)
            return 1
    else:
        results, batch = _search_candidates(provider, keyword, limit=args.limit or 20)
        _print_attempts(batch)
        if not results:
            print("未搜索到结果。")
            return 1
        _print_results(results)
        pick = args.pick if args.pick is not None else 1
        if not (1 <= pick <= len(results)):
            print("编号超出范围。")
            return 1
        item = results[pick - 1]
        try:
            if multi:
                merged = provider.fetch_merged([ProviderRef(item.provider, item.id, 0)])
                meta = merged.metadata
            else:
                meta = primary.fetch_metadata(str(item.id))
        except Exception as exc:  # noqa: BLE001
            print("抓取元数据失败：%s" % exc)
            return 1
    if meta is None:
        print("数据源未返回元数据。")
        return 1
    video_path = Path(args.folder) if getattr(args, "folder", "") else Path(keyword[:40] + ".mp4")
    plan = plan_organization(meta, video_path, args.out,
                             cfg.actor_aliases, getattr(args, "conflict", "fail") or "fail",
                             nfo_filter=nfo_filters.settings_from_library(cfg.library))
    print("整理预览（只读，不创建/移动任何文件）：")
    print("  标题：%s" % (meta.title or meta.original_title or ""))
    print("  演员目录：%s" % plan.actor)
    print("  影片目录：%s" % plan.movie_title)
    print("  目标路径：%s%s" % (plan.target_dir,
                               "（已存在，将冲突）" if plan.conflict else "（不存在）"))
    if plan.conflict:
        print("  建议不冲突目录：%s" % (plan.suggested_dir or "（无）"))
        print("  现有文件：%s" % ("、".join(plan.existing_files) or "（空）"))
        print("  NFO 差异：%s" % ("、".join(plan.nfo_diff) or "无"))
    print("  源文件大小：%d 字节；目标盘可用：%d 字节；%s" % (
        plan.source_size, plan.free_space, "同盘" if plan.same_volume else "跨盘"))
    if plan.note:
        print("  提示：%s" % plan.note)
    return 0


def run_cli(args) -> int:
    try:
        from .log_utils import log_line, setup_logging
        from .paths import logs_dir
        setup_logging(logs_dir(), level="INFO")
        log_line("INFO", "CLI 启动：%s" % getattr(args, "cli", ""))
    except Exception:  # noqa: BLE001 - 日志初始化失败不影响命令行
        pass
    try:
        pool = build_pool(args)
    except ScraperError as exc:
        print("错误：%s" % exc)
        return 1
    if len(pool.providers) > 1:
        print("数据源：多源并行（%s）" % " + ".join(
            "%s(%s)" % (getattr(p, "display_name", "") or p.key, p.key) for p in pool.providers))
    else:
        provider = pool.providers[0] if pool.providers else pool
        print("数据源：%s (%s)" % (
            getattr(provider, "display_name", "") or pool.key, pool.key))
    if args.cli == "search":
        return cmd_search(pool, args)
    if args.cli == "scrape":
        return cmd_scrape(pool, args)
    if args.cli == "batch":
        return cmd_batch(pool, args)
    if args.cli == "organize":
        return cmd_organize(pool, args)
    if args.cli == "probe":
        return cmd_probe(pool, args)
    if args.cli == "provider-test":
        return cmd_provider_test(pool, args)
    if args.cli == "organize-preview":
        return cmd_organize_preview(pool, args)
    print("未知命令：%s" % args.cli)
    return 1
