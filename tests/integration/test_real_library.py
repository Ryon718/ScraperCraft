# -*- coding: utf-8 -*-
"""真实媒体库结构验证（v1.0.0 发布验收，联网，不混入离线单元测试）。

运行：
    python tests/integration/test_real_library.py

流程（真实网络 + 真实图片，不使用伪造素材）：
1. 使用真实免 Key 数据源（优先 Bangumi，回退豆瓣）搜索并抓取真实元数据；
2. 调用 organize_video 写入真实临时媒体库目录（movie.nfo / poster.jpg / fanart.jpg / thumb.jpg + 原视频），
   同时写入 OperationJournal 审计批次；
3. 逐项验证 Emby 目录/NFO 结构：
   - 原视频文件名保持不变、内容字节一致、已从源目录移走；
   - movie.nfo 为合法 XML：title 非空、lockdata=true、dateadded 非空、actor/order 连续、
     uniqueid 至少 1 个且有且仅有一个 default=true、website/plot 等存在；
   - poster.jpg / fanart.jpg / thumb.jpg 为真实 JPEG（Pillow 完整解码校验），
     poster 竖版（宽高比 0.4–1.0）、fanart 横版（1.3–4.0）、thumb 精确 400×225；
4. 验证批次撤销：dry_run 通过 → undo_batch 将视频移回源目录、删除资源、清理目标目录、任务复位；
5. 结果写入同目录 last_real_library_run.json（不含任何密钥）。
"""

from __future__ import annotations

import io
import json
import shutil
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from PIL import Image  # noqa: E402

from scrapercraft import nfo as nfo_utils  # noqa: E402
from scrapercraft.config import NetworkSettings  # noqa: E402
from scrapercraft.operations import OperationJournal, recover_interrupted_operations, undo_batch  # noqa: E402
from scrapercraft.organizer import organize_video  # noqa: E402
from scrapercraft.providers import create_provider  # noqa: E402
from scrapercraft.taskstore import TaskStore  # noqa: E402

REPORT_PATH = Path(__file__).resolve().parent / "last_real_library_run.json"


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _fetch_real_meta():
    """优先 Bangumi（免 Key、稳定），失败回退豆瓣；均失败返回 (None, errors)。"""
    errors = []
    network = NetworkSettings(interval=1.5, timeout=25.0)
    for key, keyword in (("bangumi", "千与千寻"), ("douban", "千与千寻")):
        try:
            provider = create_provider(key, network, {})
            results = list(provider.search(keyword, limit=5) or [])
            if not results:
                errors.append("%s: 搜索无结果" % key)
                continue
            meta = provider.fetch_metadata(str(results[0].id))
            if meta is None or not (meta.title or meta.original_title):
                errors.append("%s: 详情为空" % key)
                continue
            if not (meta.poster_urls and meta.fanart_candidates and meta.actors):
                errors.append("%s: 缺少真实媒体库必需字段（poster=%d fanart=%d actors=%d）" % (
                    key, len(meta.poster_urls or []), len(meta.fanart_candidates or []),
                    len(meta.actors or [])))
                continue
            return provider, key, meta, errors
        except Exception as exc:  # noqa: BLE001
            errors.append("%s: %s: %s" % (key, type(exc).__name__, exc))
    return None, "", None, errors


def main() -> int:
    report = {"at": _now(), "ok": False, "skipped": False, "errors": [], "checks": {}}
    provider, key, meta, fetch_errors = _fetch_real_meta()
    if provider is None:
        report["skipped"] = True
        report["errors"] = fetch_errors
        report["note"] = "真实数据源不可用（网络/限流），未执行媒体库结构验证；不伪造结果"
        REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("SKIPPED:", report["note"], fetch_errors)
        return 2
    report["provider"] = key
    report["provider_errors"] = fetch_errors
    report["meta"] = {"title": meta.title, "original_title": meta.original_title,
                      "provider": meta.provider, "id": meta.id, "kind": meta.kind,
                      "poster_urls": len(meta.poster_urls or []),
                      "fanart_candidates": len(meta.fanart_candidates or []),
                      "actors": len(meta.actors or [])}
    root = Path(tempfile.mkdtemp(prefix="mdc_real_library_"))
    store = None
    try:
        store = TaskStore(root / "tasks.db")
        journal = OperationJournal(store)
        src_dir = root / "待整理源目录"
        src_dir.mkdir()
        video_name = "真实验证影片.mkv"
        video = src_dir / video_name
        video_bytes = b"real-library-verification-video-" + b"0123456789" * 500
        video.write_bytes(video_bytes)
        st = video.stat()
        task_id = store.insert_task(str(video), source_dir=str(src_dir),
                                    file_size=st.st_size, file_mtime=st.st_mtime)
        out_root = root / "EmbyLibrary"
        batch_id = journal.new_batch("real_library_verify", output_root=str(out_root))
        outcome = organize_video(provider, meta, str(video), str(out_root), log=lambda m: None,
                                 journal=journal, batch_id=batch_id, task_id=task_id, work_id="real-verify")
        if not outcome.ok:
            report["errors"].append("organize_video 失败：%s / %s" % (outcome.reason, outcome.detail))
            return 1
        checks = {}
        target_dir = Path(outcome.target_dir)
        target_video = Path(outcome.target_video)
        checks["target_dir"] = str(target_dir)
        checks["files"] = sorted(p.name for p in target_dir.iterdir())
        checks["video_original_name_preserved"] = (target_video.name == video_name)
        checks["video_bytes_intact"] = (target_video.is_file() and target_video.read_bytes() == video_bytes)
        checks["source_moved_away"] = not video.exists()

        # NFO 结构
        parsed = nfo_utils.parse_nfo(str(target_dir / "movie.nfo"))
        uids = parsed.get("uniqueids") or []
        checks["nfo"] = {
            "root": parsed.get("root"),
            "title": parsed.get("title"),
            "lockdata": parsed.get("lockdata"),
            "dateadded": parsed.get("dateadded"),
            "year": parsed.get("year"),
            "actors_count": len(parsed.get("actors") or []),
            "actor_orders": parsed.get("actor_orders"),
            "uniqueids": uids,
            "website": parsed.get("website"),
            "plot_len": len(parsed.get("plot") or ""),
        }
        checks["nfo_title_ok"] = bool(parsed.get("title"))
        checks["nfo_lockdata_true"] = parsed.get("lockdata") == "true"
        checks["nfo_dateadded_ok"] = bool(parsed.get("dateadded"))
        orders = parsed.get("actor_orders") or []
        checks["nfo_actor_order_sequential"] = orders == list(range(len(orders)))
        checks["nfo_uniqueid_primary"] = (len(uids) >= 1 and
                                          sum(1 for u in uids if u.get("default")) == 1)
        checks["nfo_website_or_plot"] = bool(parsed.get("website") or parsed.get("plot"))

        # 图片真实格式与尺寸
        imgs = {}
        for name in ("poster.jpg", "fanart.jpg", "thumb.jpg"):
            path = target_dir / name
            raw = path.read_bytes() if path.is_file() else b""
            im = Image.open(io.BytesIO(raw))
            im.load()
            ratio = round(im.width / float(im.height), 3)
            imgs[name] = {"format": im.format, "size": [im.width, im.height], "bytes": len(raw),
                          "ratio": ratio}
        checks["images"] = imgs
        checks["poster_jpeg_portrait"] = (imgs["poster.jpg"]["format"] == "JPEG"
                                          and 0.4 <= imgs["poster.jpg"]["ratio"] <= 1.0)
        checks["fanart_jpeg_landscape"] = (imgs["fanart.jpg"]["format"] == "JPEG"
                                           and 1.3 <= imgs["fanart.jpg"]["ratio"] <= 4.0)
        checks["thumb_400x225_jpeg"] = (imgs["thumb.jpg"]["format"] == "JPEG"
                                        and imgs["thumb.jpg"]["size"] == [400, 225])
        report["checks"] = checks

        # 批次撤销（真实恢复路径）
        journal.finish_batch(batch_id, "finished", summary={"success": 1})
        preview = undo_batch(store, batch_id, dry_run=True)
        undo = undo_batch(store, batch_id)
        checks["undo_preview_ok"] = bool(preview.get("ok")) and len(preview.get("ready") or []) == 1
        checks["undo_ok"] = bool(undo.get("ok")) and len(undo.get("undone") or []) == 1
        checks["undo_restored_video"] = (video.is_file() and video.read_bytes() == video_bytes
                                         and not target_video.exists() and not target_dir.exists())
        checks["undo_task_pending"] = str(store.get(task_id).get("status")) == "pending"

        required = ("video_original_name_preserved", "video_bytes_intact", "source_moved_away",
                    "nfo_title_ok", "nfo_lockdata_true", "nfo_dateadded_ok",
                    "nfo_actor_order_sequential", "nfo_uniqueid_primary",
                    "poster_jpeg_portrait", "fanart_jpeg_landscape", "thumb_400x225_jpeg",
                    "undo_preview_ok", "undo_ok", "undo_restored_video", "undo_task_pending")
        report["failed_checks"] = [name for name in required if not checks.get(name)]
        report["ok"] = not report["failed_checks"]
        if report["ok"]:
            print("REAL_LIBRARY_OK: provider=%s title=%s files=%s" % (
                key, meta.title, checks["files"]))
            print("NFO:", json.dumps(checks["nfo"], ensure_ascii=False))
            print("IMAGES:", json.dumps(checks["images"], ensure_ascii=False))
            print("UNDO:", checks["undo_ok"], checks["undo_restored_video"], checks["undo_task_pending"])
            return 0
        print("REAL_LIBRARY_FAILED:", report["failed_checks"])
        return 1
    except Exception as exc:  # noqa: BLE001
        report["errors"].append("%s: %s" % (type(exc).__name__, exc))
        print("REAL_LIBRARY_ERROR:", exc)
        return 1
    finally:
        report["finished_at"] = _now()
        REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            if store is not None:
                store.close()
        except Exception:  # noqa: BLE001
            pass
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
