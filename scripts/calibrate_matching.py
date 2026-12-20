# -*- coding: utf-8 -*-
"""匹配评分真实样本校准脚本（v0.8.0 U5 / C4）。

用法：
    python scripts/calibrate_matching.py --collect     # 用豆瓣真实接口采集样本 -> tests/calibration/samples.jsonl
    python scripts/calibrate_matching.py               # 回放样本并输出指标（默认 90/70 与网格对比）
    python scripts/calibrate_matching.py --report tests/calibration/report.json

说明：
- 样本含两种场景，均来自真实接口返回（豆瓣搜索 + 详情；TMDB 有 Key 时可在 samples 中追加）：
  * ``filename_only``：仅文件名可得信息（关键词/标题/年份），模拟新文件刮削；
  * ``existing_work``：已有作品元数据（标题/年份/演员/片商/时长）作为查询侧，模拟复刮核验。
- 报告只陈述实测指标，不以理论代替；阈值/权重是否调整由结果决定并写入 TEST_REPORT。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft.config import DEFAULT_MATCH_WEIGHTS, NetworkSettings  # noqa: E402
from scrapercraft.matching import score_candidate  # noqa: E402
from scrapercraft.matching import normalize_title  # noqa: E402
from scrapercraft.naming import extract_code  # noqa: E402
from scrapercraft.providers import create_provider  # noqa: E402
from scrapercraft.providers.merger import normalize_candidate  # noqa: E402

DEFAULT_SAMPLES = BASE / "tests" / "calibration" / "samples.jsonl"
DEFAULT_REPORT = BASE / "tests" / "calibration" / "report.json"

# 真实中文电影/剧集关键词（用于豆瓣真实搜索）
KEYWORDS = [
    "流浪地球", "流浪地球2", "满江红", "你好，李焕英", "哪吒之魔童降世", "战狼2",
    "红海行动", "唐人街探案", "唐人街探案3", "我不是药神", "西虹市首富", "长津湖",
    "长津湖之水门桥", "消失的她", "孤注一掷", "封神第一部：朝歌风云", "八角笼中",
    "独行月球", "人生大事", "悬崖之上", "万里归途", "无名", "满城尽带黄金甲",
    "让子弹飞", "霸王别姬", "活着", "大话西游之大圣娶亲", "无间道", "功夫",
    "少林足球", "美人鱼", "疯狂的外星人", "飞驰人生", "飞驰人生2", "热辣滚烫",
    "第二十条", "熊出没·逆转时空", "长安三万里", "深海", "白蛇：缘起",
]


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _candidate_snapshot(provider: str, item: Any, meta: Any = None) -> Dict[str, Any]:
    if meta is not None:
        return {
            "provider": provider,
            "id": str(meta.id or item.id),
            "title": str(meta.title or item.title),
            "year": str(meta.year or item.year),
            "number": str(meta.number or ""),
            "premiered": str(meta.premiered or ""),
            "actors": list(meta.actors or [])[:10],
            "studio": str(meta.studio or ""),
            "runtime": int(meta.runtime or 0),
            "detail_level": True,
        }
    norm = normalize_candidate(item)
    return {
        "provider": provider,
        "id": str(item.id),
        "title": str(item.title or ""),
        "year": str(item.year or ""),
        "number": norm.get("number", ""),
        "premiered": "",
        "actors": [],
        "studio": "",
        "runtime": 0,
        "detail_level": False,
    }


def collect(samples_path: Path, limit_keywords: int = 40) -> Dict[str, Any]:
    provider = create_provider("douban", NetworkSettings(interval=2.6, timeout=20.0), {})
    rows: List[Dict[str, Any]] = []
    errors: List[str] = []
    stats = {"keywords_tried": 0, "queries_with_match": 0, "details_ok": 0,
             "negatives": 0, "skipped": 0}
    try:
        for kw_idx, kw in enumerate(KEYWORDS[:limit_keywords]):
            stats["keywords_tried"] += 1
            results = None
            for attempt in range(3):
                try:
                    results = provider.search(kw, limit=8)
                except Exception as exc:  # noqa: BLE001
                    errors.append("search %s: %s" % (kw, exc))
                    results = None
                    time.sleep(4.0)
                    continue
                if results:
                    break
                # 空结果可能是短时限流：降速等待后重试
                time.sleep(6.0 + 4.0 * attempt)
            if not results:
                stats["skipped"] += 1
                continue
            kw_norm = normalize_title(kw)
            intended = None
            for item in results:
                if normalize_title(item.title) == kw_norm:
                    intended = item
                    break
            if intended is None:
                stats["skipped"] += 1
                continue
            stats["queries_with_match"] += 1
            try:
                detail = provider.fetch_metadata(intended.id)
            except Exception as exc:  # noqa: BLE001
                errors.append("detail %s/%s: %s" % (kw, intended.id, exc))
                detail = None
            if detail is not None:
                stats["details_ok"] += 1
            ts = _now()
            query_year = str((detail.year if detail else intended.year) or "")
            q_filename = {
                "keyword": kw, "title": kw, "code": extract_code(kw),
                "year": query_year,
            }
            q_existing = None
            if detail is not None:
                q_existing = {
                    "keyword": kw, "title": str(detail.title or kw),
                    "code": str(detail.number or extract_code(detail.title or kw)),
                    "year": str(detail.year or ""), "premiered": str(detail.premiered or ""),
                    "actors": list(detail.actors or []), "studio": str(detail.studio or ""),
                    "runtime": int(detail.runtime or 0),
                }
            # 正样本
            rows.append({
                "sample_id": "douban-%s-pos" % intended.id, "source": "douban_real",
                "scenario": "filename_only", "collected_at": ts, "query": q_filename,
                "candidate": _candidate_snapshot("douban", intended, detail),
                "label": True, "note": "真实搜索精确同名条目 + 真实详情" if detail else "真实搜索条目（详情失败，仅搜索层）",
            })
            if q_existing is not None:
                rows.append({
                    "sample_id": "douban-%s-pos-existing" % intended.id,
                    "source": "douban_real", "scenario": "existing_work",
                    "collected_at": ts, "query": q_existing,
                    "candidate": _candidate_snapshot("douban", intended, detail),
                    "label": True, "note": "已有作品元数据核验（查询侧即该作品真实详情字段）",
                })
            # 负样本：其它候选（最多 2 个，优先抓取第 1 个负样本详情）
            negatives = [x for x in results if str(x.id) != str(intended.id)]
            for n_idx, neg in enumerate(negatives[:2]):
                neg_detail = None
                if n_idx == 0 and kw_idx % 2 == 0:
                    try:
                        neg_detail = provider.fetch_metadata(neg.id)
                    except Exception as exc:  # noqa: BLE001
                        errors.append("neg detail %s/%s: %s" % (kw, neg.id, exc))
                stats["negatives"] += 1
                rows.append({
                    "sample_id": "douban-%s-neg-%s" % (intended.id, neg.id),
                    "source": "douban_real", "scenario": "filename_only",
                    "collected_at": ts, "query": q_filename,
                    "candidate": _candidate_snapshot("douban", neg, neg_detail),
                    "label": False,
                    "note": "同一真实搜索词下的其他候选（负样本）",
                })
                if q_existing is not None and neg_detail is not None:
                    rows.append({
                        "sample_id": "douban-%s-neg-%s-existing" % (intended.id, neg.id),
                        "source": "douban_real", "scenario": "existing_work",
                        "collected_at": ts, "query": q_existing,
                        "candidate": _candidate_snapshot("douban", neg, neg_detail),
                        "label": False,
                        "note": "已有作品元数据 vs 同搜索词下其他真实条目",
                    })
    finally:
        try:
            provider.close()
        except Exception:  # noqa: BLE001
            pass
    samples_path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(samples_path), "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"rows": len(rows), "stats": stats, "errors": errors[:20],
            "error_count": len(errors), "path": str(samples_path)}


def _metrics(rows: List[Dict[str, Any]], weights: Dict[str, float],
             thresholds: Dict[str, float]) -> Dict[str, Any]:
    out = defaultdict(int)
    for row in rows:
        d = score_candidate(row["query"], row["candidate"], weights=weights, thresholds=thresholds)
        label = bool(row.get("label"))
        out["total"] += 1
        out["positives" if label else "negatives"] += 1
        out["decision_%s" % d.decision] += 1
        if d.decision == "auto":
            if label:
                out["auto_correct"] += 1
            else:
                out["auto_wrong"] += 1
        if label:
            out["correct_%s" % d.decision] += 1
            if d.veto:
                out["correct_veto"] += 1
        else:
            out["wrong_%s" % d.decision] += 1
            if d.veto:
                out["wrong_veto"] += 1
    positives = out["positives"]
    negatives = out["negatives"]
    auto_total = out["auto_correct"] + out["auto_wrong"]
    result = {
        "total": out["total"], "positives": positives, "negatives": negatives,
        "auto_total": auto_total, "auto_correct": out["auto_correct"],
        "auto_wrong": out["auto_wrong"],
        "auto_precision": (out["auto_correct"] / auto_total) if auto_total else None,
        "auto_recall": (out["auto_correct"] / positives) if positives else None,
        "wrong_auto_rate": (out["auto_wrong"] / negatives) if negatives else 0.0,
        "correct_confirm": out["correct_confirm"],
        "correct_reject": out["correct_reject"],
        "correct_insufficient": out["correct_insufficient"],
        "wrong_confirm": out["wrong_confirm"],
        "wrong_reject": out["wrong_reject"],
        "false_reject_rate": (out["correct_reject"] / positives) if positives else 0.0,
        "veto_correct": out["correct_veto"], "veto_wrong": out["wrong_veto"],
        "insufficient_ratio": (out["decision_insufficient_evidence"] / out["total"]) if out["total"] else 0.0,
    }
    return result


def evaluate(samples_path: Path, report_path: Path) -> Dict[str, Any]:
    if not samples_path.is_file():
        raise SystemExit("样本文件不存在：%s（请先运行 --collect）" % samples_path)
    rows = [json.loads(line) for line in samples_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    by_scenario: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    by_source: Dict[str, int] = defaultdict(int)
    for r in rows:
        by_scenario[str(r.get("scenario") or "default")].append(r)
        by_source[str(r.get("source") or "?")] += 1
    weights = dict(DEFAULT_MATCH_WEIGHTS)
    base_thresholds = {"auto": 90.0, "confirm": 70.0, "min_evidence": 70.0}
    report: Dict[str, Any] = {
        "generated_at": _now(), "samples_path": str(samples_path),
        "sample_rows": len(rows), "by_source": dict(by_source),
        "weights": weights, "base_thresholds": base_thresholds, "scenarios": {},
        "grid": [],
        "notes": [
            "样本来自豆瓣真实接口（搜索 + 详情），非手写构造；",
            "filename_only 场景仅关键词/标题/年份可评估，证据权重上限 25 < 70，预期不会自动确认；",
            "existing_work 场景模拟复刮核验（查询侧为已有作品元数据）；",
            "默认配置 auto=90/confirm=70/min_evidence=70，未针对样本调参。",
        ],
    }
    for scenario, items in sorted(by_scenario.items()):
        report["scenarios"][scenario] = _metrics(items, weights, base_thresholds)
    # 阈值网格（仅 existing_work，用于判断是否需要调整）
    for auto in (80.0, 85.0, 90.0, 95.0):
        for confirm in (60.0, 70.0, 80.0):
            if confirm > auto:
                continue
            row = {"auto": auto, "confirm": confirm}
            for scenario, items in sorted(by_scenario.items()):
                m = _metrics(items, weights, {"auto": auto, "confirm": confirm, "min_evidence": 70.0})
                row[scenario] = {"auto_total": m["auto_total"], "auto_correct": m["auto_correct"],
                                 "auto_wrong": m["auto_wrong"], "auto_recall": m["auto_recall"],
                                 "false_reject_rate": m["false_reject_rate"]}
            report["grid"].append(row)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="匹配评分真实样本校准")
    parser.add_argument("--collect", action="store_true", help="调用豆瓣真实接口采集样本")
    parser.add_argument("--samples", default=str(DEFAULT_SAMPLES))
    parser.add_argument("--report", default=str(DEFAULT_REPORT))
    parser.add_argument("--keywords", type=int, default=40)
    args = parser.parse_args(argv)
    samples = Path(args.samples)
    if args.collect:
        res = collect(samples, limit_keywords=args.keywords)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    report = evaluate(samples, Path(args.report))
    print("== 校准结果（真实样本） ==")
    print("样本行数：%d，来源：%s" % (report["sample_rows"], report["by_source"]))
    for scenario, m in report["scenarios"].items():
        print("\n[%s]" % scenario)
        for k, v in m.items():
            print("  %-22s %s" % (k, v))
    print("\n报告：%s" % args.report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
