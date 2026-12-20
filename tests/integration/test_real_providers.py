# -*- coding: utf-8 -*-
"""真实数据源集成检查（不混入离线单元测试）。

运行：
    python tests/integration/test_real_providers.py

检查项：
1. 豆瓣真实搜索 / 详情 / 图片（公开接口，可能受临时限流影响，带重试）；
2. Bangumi 真实搜索 / 详情 / 图片（公开接口，免 Key）；
3. 多源 ProviderPool（豆瓣 + Bangumi）：并行搜索、去重分组、详情合并、来源记录；
4. TMDB：仅当环境变量 TMDB_API_KEY / TMDB_ACCESS_TOKEN 存在时执行实时连接与搜索；
   未配置时明确标记 SKIPPED，不伪造结果、不以夹具代替。

结果写入同目录 last_real_run.json（不含任何密钥）。
"""

from __future__ import annotations

import io
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from PIL import Image  # noqa: E402

from emby_scraper.config import MultiSourceSettings, NetworkSettings  # noqa: E402
from emby_scraper.providers import create_provider  # noqa: E402
from emby_scraper.providers.scheduler import ProviderPool, ProviderRef  # noqa: E402

REPORT_PATH = Path(__file__).resolve().parent / "last_real_run.json"


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _open_image(raw: bytes) -> dict:
    im = Image.open(io.BytesIO(raw))
    im.load()
    return {"format": im.format, "width": im.width, "height": im.height, "bytes": len(raw)}


def _search_with_retry(provider, keyword: str, attempts: int = 3):
    last_error = None
    for i in range(attempts):
        t0 = time.monotonic()
        try:
            results = list(provider.search(keyword, limit=10) or [])
        except Exception as exc:  # noqa: BLE001
            last_error = "%s: %s" % (type(exc).__name__, exc)
            results = []
        elapsed = round(time.monotonic() - t0, 2)
        if results:
            return results, elapsed, None
        if i + 1 < attempts:
            time.sleep(4.0 + 2.0 * i)
    return [], 0.0, last_error or "搜索返回 0 条"


def check_douban(report: dict) -> bool:
    network = NetworkSettings(interval=1.2, timeout=20.0)
    provider = create_provider("douban", network, {})
    entry = {"provider": "douban"}
    ok = True
    try:
        results, elapsed, err = _search_with_retry(provider, "千与千寻")
        entry["search"] = {"count": len(results), "elapsed": elapsed, "error": err,
                           "titles": [r.title for r in results[:3]]}
        if not results:
            entry["ok"] = False
            report["douban"] = entry
            return False
        target = results[0]
        t0 = time.monotonic()
        meta = provider.fetch_metadata(target.id)
        entry["detail"] = {
            "elapsed": round(time.monotonic() - t0, 2), "id": meta.id, "title": meta.title,
            "year": meta.year, "actors": len(meta.actors), "poster_urls": len(meta.poster_urls),
            "fanart_candidates": len(meta.fanart_candidates),
        }
        image_info = None
        if meta.poster_urls:
            raw = provider.download_image(meta.poster_urls[0])
            image_info = _open_image(raw)
        entry["image"] = image_info
        entry["ok"] = bool(meta.title and meta.poster_urls and image_info and image_info["format"] == "JPEG")
        ok = entry["ok"]
    except Exception as exc:  # noqa: BLE001
        entry["ok"] = False
        entry["error"] = "%s: %s" % (type(exc).__name__, exc)
        ok = False
    finally:
        try:
            provider.close()
        except Exception:  # noqa: BLE001
            pass
    report["douban"] = entry
    return ok


def check_bangumi(report: dict) -> bool:
    network = NetworkSettings(interval=0.8, timeout=20.0)
    provider = create_provider("bangumi", network, {})
    entry = {"provider": "bangumi"}
    try:
        t0 = time.monotonic()
        results = list(provider.search("千与千寻", limit=5) or [])
        entry["search"] = {"count": len(results), "elapsed": round(time.monotonic() - t0, 2),
                           "titles": [(r.title, r.year) for r in results[:3]]}
        if not results:
            entry["ok"] = False
            report["bangumi"] = entry
            return False
        target = next((r for r in results if r.title == "千与千寻"), results[0])
        t0 = time.monotonic()
        meta = provider.fetch_metadata(target.id)
        entry["detail"] = {
            "elapsed": round(time.monotonic() - t0, 2), "id": meta.id, "title": meta.title,
            "year": meta.year, "runtime": meta.runtime, "directors": meta.directors[:2],
            "poster_urls": len(meta.poster_urls), "fanart_candidates": len(meta.fanart_candidates),
        }
        image_info = None
        if meta.poster_urls:
            raw = provider.download_image(meta.poster_urls[0])
            image_info = _open_image(raw)
        entry["image"] = image_info
        entry["health"] = provider.health_check()
        entry["ok"] = bool(meta.title and image_info and image_info["format"] == "JPEG"
                           and meta.fanart_candidates == [])
    except Exception as exc:  # noqa: BLE001
        entry["ok"] = False
        entry["error"] = "%s: %s" % (type(exc).__name__, exc)
    finally:
        try:
            provider.close()
        except Exception:  # noqa: BLE001
            pass
    report["bangumi"] = entry
    return bool(entry.get("ok"))


def check_multi(report: dict) -> bool:
    """真实多源：豆瓣 + Bangumi 对同一动画电影并行搜索、分组、合并详情。"""
    entry = {"providers": ["douban", "bangumi"]}
    network = NetworkSettings(interval=1.2, timeout=20.0)
    douban = create_provider("douban", network, {})
    bangumi = create_provider("bangumi", network, {})
    settings = MultiSourceSettings(enabled=True, providers=["douban", "bangumi"],
                                   concurrency=2, timeout=20.0, retries=1).normalized()
    pool = ProviderPool([douban, bangumi], settings)
    try:
        # 豆瓣若短时限流，等待后重试（仅用于本次集成检查）
        keywords = ["千与千寻", "龙猫"]
        batch = None
        for kw in keywords:
            for attempt in range(3):
                batch = pool.search_all(kw, limit=10)
                d_ok = any(a.provider == "douban" and a.ok and a.count > 0 for a in batch.attempts)
                b_ok = any(a.provider == "bangumi" and a.ok and a.count > 0 for a in batch.attempts)
                if d_ok and b_ok:
                    break
                time.sleep(4.0)
            if any(a.provider == "douban" and a.count > 0 for a in batch.attempts) and any(
                    a.provider == "bangumi" and a.count > 0 for a in batch.attempts):
                entry["keyword"] = kw
                break
        entry["attempts"] = [
            {"provider": a.provider, "ok": a.ok, "count": a.count,
             "elapsed": a.elapsed, "error_type": a.error_type} for a in batch.attempts
        ]
        groups = list(batch.groups or [])
        entry["groups"] = len(groups)
        both_group = None
        for g in groups:
            provs = set(g.providers)
            if {"douban", "bangumi"} <= provs:
                both_group = g
                break
        entry["merged_group_providers"] = sorted(both_group.providers) if both_group else []
        if both_group is None:
            entry["ok"] = False
            entry["note"] = "未找到同时被豆瓣与 Bangumi 命中的同一作品分组"
            report["multi"] = entry
            return False
        refs = [ProviderRef(c.provider, c.id, priority=i) for i, c in enumerate(both_group.candidates)]
        merged = pool.fetch_merged(refs)
        meta = merged.metadata
        entry["merged"] = {
            "title": meta.title, "year": meta.year,
            "providers": merged.matched_providers,
            "sources": len(merged.sources),
            "external_ids": [(e["provider"], e["id"]) for e in meta.external_ids],
            "actors": meta.actors[:5], "director": meta.directors[:2],
            "poster_count": len(meta.poster_urls), "fanart_count": len(meta.fanart_candidates),
            "conflicts": merged.conflicts, "requires_manual": merged.requires_manual,
        }
        entry["ok"] = bool(
            set(merged.matched_providers) >= {"douban", "bangumi"}
            and len(merged.sources) >= 6
            and meta.title
        )
    except Exception as exc:  # noqa: BLE001
        entry["ok"] = False
        entry["error"] = "%s: %s" % (type(exc).__name__, exc)
    finally:
        try:
            pool.close()
        except Exception:  # noqa: BLE001
            pass
    report["multi"] = entry
    return bool(entry.get("ok"))


def check_tmdb(report: dict) -> dict:
    key = os.environ.get("TMDB_API_KEY", "").strip()
    token = os.environ.get("TMDB_ACCESS_TOKEN", "").strip()
    if not (key or token):
        entry = {"ok": None, "skipped": True,
                 "reason": "未配置 TMDB_API_KEY / TMDB_ACCESS_TOKEN：TMDB 实时验收未执行（不伪造）"}
        report["tmdb"] = entry
        return entry
    provider = create_provider("tmdb", NetworkSettings(interval=0.5, timeout=15.0),
                               {"api_key": key} if key else {"access_token": token})
    entry = {"provider": "tmdb", "auth": "api_key" if key else "access_token"}
    try:
        entry["health"] = provider.health_check()
        results = list(provider.search("千与千寻", limit=5) or [])
        entry["search"] = {"count": len(results), "titles": [(r.title, r.year) for r in results[:3]]}
        if results:
            meta = provider.fetch_metadata(results[0].id)
            entry["detail"] = {"title": meta.title, "year": meta.year,
                               "runtime": meta.runtime, "poster_urls": len(meta.poster_urls),
                               "fanart_candidates": len(meta.fanart_candidates)}
            image_info = None
            if meta.poster_urls:
                raw = provider.download_image(meta.poster_urls[0])
                image_info = _open_image(raw)
            entry["image"] = image_info
            entry["ok"] = bool(entry["health"].get("ok") and meta.title and image_info)
        else:
            entry["ok"] = False
    except Exception as exc:  # noqa: BLE001
        entry["ok"] = False
        entry["error"] = "%s: %s" % (type(exc).__name__, exc)
    finally:
        try:
            provider.close()
        except Exception:  # noqa: BLE001
            pass
    # 确保报告不含任何密钥
    report["tmdb"] = entry
    return entry


def main() -> int:
    report = {"run_at": _now(), "python": sys.version.split()[0]}
    douban_ok = check_douban(report)
    print("[豆瓣] ok=%s" % douban_ok, json.dumps(
        {k: v for k, v in report["douban"].items() if k in ("ok", "search", "detail", "image", "error")},
        ensure_ascii=False)[:400])
    bangumi_ok = check_bangumi(report)
    print("[Bangumi] ok=%s" % bangumi_ok, json.dumps(
        {k: v for k, v in report["bangumi"].items() if k in ("ok", "search", "detail", "image", "error")},
        ensure_ascii=False)[:400])
    multi_ok = check_multi(report)
    print("[多源 豆瓣+Bangumi] ok=%s" % multi_ok, json.dumps(
        {k: v for k, v in report["multi"].items() if k in ("ok", "keyword", "attempts", "groups",
                                                            "merged_group_providers", "merged", "error", "note")},
        ensure_ascii=False)[:700])
    tmdb = check_tmdb(report)
    if tmdb.get("skipped"):
        print("[TMDB] SKIPPED -", tmdb.get("reason"))
    else:
        print("[TMDB] ok=%s" % tmdb.get("ok"), json.dumps(tmdb, ensure_ascii=False)[:400])
    report["summary"] = {
        "douban_ok": douban_ok, "bangumi_ok": bangumi_ok, "multi_ok": multi_ok,
        "tmdb": "skipped_no_key" if tmdb.get("skipped") else ("ok" if tmdb.get("ok") else "failed"),
        "all_required_ok": bool(douban_ok and bangumi_ok and multi_ok),
    }
    # 防止密钥意外落入报告
    text = json.dumps(report, ensure_ascii=False, indent=2)
    for secret in (os.environ.get("TMDB_API_KEY"), os.environ.get("TMDB_ACCESS_TOKEN")):
        if secret:
            text = text.replace(secret, "***")
    REPORT_PATH.write_text(text, encoding="utf-8")
    print("[summary]", report["summary"])
    return 0 if report["summary"]["all_required_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
