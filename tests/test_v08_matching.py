# -*- coding: utf-8 -*-
"""v0.8.0 U5：可解释匹配评分 / 缺失字段 / 证据不足 / 否决 / 阈值 / 确认记忆（离线）。"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft.config import DEFAULT_MATCH_WEIGHTS  # noqa: E402
from scrapercraft.matching import (  # noqa: E402
    MatchBreakdown,
    MatchDecision,
    auto_pick,
    make_file_key,
    manual_decision_for,
    normalize_title,
    query_info_from_text,
    resolve_thresholds,
    resolve_weights,
    score_candidate,
    verify_metadata_match,
)
from scrapercraft.models import Metadata, SearchResult  # noqa: E402
from scrapercraft.taskstore import TaskStore  # noqa: E402


def full_query(**overrides):
    q = {
        "code": "ABC-123", "title": "流浪地球", "year": "2019",
        "premiered": "2019-02-05", "actors": ["吴京", "屈楚萧"],
        "studio": "中国电影股份有限公司", "runtime": 125,
    }
    q.update(overrides)
    return q


def full_candidate(**overrides):
    c = {
        "number": "ABC-123", "title": "流浪地球", "year": "2019",
        "premiered": "2019-02-05", "actors": ["吴京", "屈楚萧", "李光洁"],
        "studio": "中国电影股份有限公司", "runtime": 125,
    }
    c.update(overrides)
    return c


class ScoreCandidateTests(unittest.TestCase):
    def test_default_weights_and_thresholds(self):
        self.assertEqual(DEFAULT_MATCH_WEIGHTS, {
            "number": 55.0, "title": 15.0, "release_date": 10.0,
            "actors": 10.0, "studio": 5.0, "runtime": 5.0,
        })
        th = resolve_thresholds(None)
        self.assertEqual((th["auto"], th["confirm"], th["min_evidence"]), (90.0, 70.0, 70.0))
        self.assertEqual(resolve_weights(None), DEFAULT_MATCH_WEIGHTS)
        # 命名兼容与钳制
        th2 = resolve_thresholds({"auto_threshold": 85, "confirm_threshold": 95})
        self.assertEqual(th2["auto"], 85.0)
        self.assertEqual(th2["confirm"], 85.0, "confirm 不得高于 auto")

    def test_full_match_scores_100_and_auto(self):
        d = score_candidate(full_query(), full_candidate())
        self.assertEqual(d.decision, "auto")
        self.assertTrue(d.auto_allowed)
        self.assertAlmostEqual(d.score, 100.0)
        self.assertAlmostEqual(d.evidence_weight, 100.0)
        self.assertEqual(d.missing_fields, [])
        self.assertFalse(d.veto)
        self.assertEqual([b.field for b in d.breakdown],
                         ["number", "title", "release_date", "actors", "studio", "runtime"])
        self.assertTrue(all(b.status == "scored" for b in d.breakdown))
        self.assertTrue(all(isinstance(b, MatchBreakdown) for b in d.breakdown))

    def test_breakdown_structure_explainable(self):
        d = score_candidate(full_query(), full_candidate())
        for item in d.to_dict()["breakdown"]:
            for key in ("field", "raw", "max", "status", "reason", "matched", "ratio"):
                self.assertIn(key, item)
        record = d.to_record()
        self.assertEqual(record["decision"], "auto")
        self.assertEqual(record["evidence_weight"], 100)
        self.assertFalse(record["veto"])
        self.assertEqual(record["breakdown"]["decision"], "auto")
        self.assertTrue(any("总分" in line for line in d.explain_lines()))

    def test_missing_fields_not_scored_and_low_evidence(self):
        # 仅标题+年份：无可评估番号（55）/演员（10）/片商（5）/时长（5）
        d = score_candidate({"title": "流浪地球", "year": "2019"},
                            {"title": "流浪地球", "year": "2019"})
        self.assertEqual(d.decision, "insufficient_evidence")
        self.assertFalse(d.auto_allowed)
        self.assertEqual(set(d.missing_fields),
                         {"number", "actors", "studio", "runtime"})
        self.assertAlmostEqual(d.evidence_weight, 25.0)
        self.assertAlmostEqual(d.score, 15.0 + 7.0)
        by = {b.field: b for b in d.breakdown}
        self.assertEqual(by["number"].status, "missing")
        self.assertEqual(by["number"].raw, 0.0)
        self.assertFalse(d.veto, "缺失番号不得否决")

    def test_missing_never_vetoes(self):
        d = score_candidate(full_query(code=""), full_candidate(number="XYZ-999"))
        self.assertFalse(d.veto)
        self.assertIn("number", d.missing_fields)
        self.assertNotEqual(d.decision, "confirm" if d.evidence_weight < 70 else "auto")

    def test_evidence_threshold_boundary(self):
        # number(55)+title(15)+date(10)=80 证据；得分 55+9+7=71 → confirm
        d = score_candidate(
            {"code": "ABC-123", "title": "流浪地球", "year": "2019"},
            {"number": "ABC-123", "title": "流浪地球2", "year": "2019"},
        )
        self.assertAlmostEqual(d.evidence_weight, 80.0)
        self.assertAlmostEqual(d.score, 55.0 + 15.0 * 0.6 + 7.0)
        self.assertEqual(d.decision, "confirm")

    def test_low_score_with_enough_evidence_rejected(self):
        # 番号一致(55) + 标题不一致(0) + 年份一致但只有年份(7) = 62 < 70
        d = score_candidate({"code": "ABC-123", "title": "甲片", "year": "2019"},
                            {"number": "ABC-123", "title": "乙片", "year": "2019"})
        self.assertAlmostEqual(d.evidence_weight, 80.0)
        self.assertAlmostEqual(d.score, 62.0)
        self.assertEqual(d.decision, "reject")

    def test_score_boundary_auto_and_confirm(self):
        # 90 分：number 55 + title 15 + date 10 + actors 10 + studio 0 + runtime 0 = 90
        d = score_candidate(full_query(runtime=125, studio="片商A"),
                            full_candidate(runtime=200, studio="片商B"))
        self.assertAlmostEqual(d.score, 90.0)
        self.assertEqual(d.decision, "auto")
        # 85 分：演员交集一半(5) + 片商不一致(0) + 时长差 20 分钟(0) → 85 < 90 → confirm
        d2 = score_candidate(full_query(actors=["吴京", "甲"], runtime=125, studio="片商A"),
                             full_candidate(actors=["吴京", "丙"], runtime=145, studio="片商B"))
        self.assertAlmostEqual(d2.score, 55 + 15 + 10 + 5 + 0 + 0)
        self.assertEqual(d2.decision, "confirm")
        # 89.9 分 → confirm
        d3 = score_candidate(full_query(runtime=125, actors=["吴京", "甲", "乙", "丙", "丁"]),
                             full_candidate(runtime=200, actors=["吴京", "戊", "己", "庚", "辛"]))
        self.assertLess(d3.score, 90.0)
        self.assertEqual(d3.decision, "confirm")

    def test_number_conflict_veto_even_if_other_fields_perfect(self):
        d = score_candidate(full_query(), full_candidate(number="ABC-999"))
        self.assertTrue(d.veto)
        self.assertFalse(d.auto_allowed)
        self.assertEqual(d.decision, "confirm", "番号冲突强制人工确认")
        self.assertIn("number_conflict", d.veto_reason)
        self.assertEqual(d.conflicts["number"], ["ABC-123", "ABC-999"])
        by = {b.field: b for b in d.breakdown}
        self.assertEqual(by["number"].status, "veto")
        self.assertEqual(by["number"].raw, 0.0)
        self.assertAlmostEqual(d.score, 45.0)
        self.assertAlmostEqual(d.evidence_weight, 100.0)

    def test_number_contains_is_partial_not_veto(self):
        d = score_candidate({"code": "ABC-123", "title": "片", "year": "2019"},
                            {"number": "ABC-1234", "title": "片", "year": "2019"})
        self.assertFalse(d.veto)
        by = {b.field: b for b in d.breakdown}
        self.assertEqual(by["number"].status, "scored")
        self.assertAlmostEqual(by["number"].ratio, 0.6)
        self.assertAlmostEqual(d.evidence_weight, 80.0)
        self.assertAlmostEqual(d.score, 55 * 0.6 + 15 + 7)
        self.assertEqual(d.decision, "reject")

    def test_configurable_weights_and_thresholds(self):
        q = {"code": "ABC-123", "title": "流浪地球", "year": "2019"}
        c = {"number": "ABC-123", "title": "流浪地球", "year": "2019"}
        d = score_candidate(q, c, weights={"number": 60, "title": 20, "release_date": 20,
                                           "actors": 0, "studio": 0, "runtime": 0},
                            thresholds={"auto": 80, "confirm": 60, "min_evidence": 60})
        self.assertAlmostEqual(d.score, 55 * 60 / 55 + 15 * 20 / 15 + 7 * 20 / 10)
        self.assertEqual(d.decision, "auto")
        # min_evidence_weight 覆盖
        d2 = score_candidate(q, c, min_evidence_weight=95)
        self.assertEqual(d2.decision, "insufficient_evidence")

    def test_metadata_and_search_result_inputs(self):
        meta = Metadata(
            provider="tmdb", id="99", title="流浪地球", original_title="The Wandering Earth",
            year="2019", premiered="2019-02-05", actors=["吴京", "屈楚萧"],
            studio="中国电影股份有限公司", runtime=125, number="ABC-123",
        )
        d = verify_metadata_match(full_query(), meta)
        self.assertEqual(d.decision, "auto")
        self.assertAlmostEqual(d.score, 100.0)
        sr = SearchResult(provider="tmdb", id="99", title="流浪地球", year="2019",
                          extra={"number": "ABC-123"})
        d2 = score_candidate(full_query(), sr)
        self.assertEqual(set(d2.missing_fields), {"actors", "studio", "runtime"})
        self.assertEqual(d2.evidence_weight, 80.0)

    def test_verify_metadata_detects_conflict_from_detail(self):
        meta = Metadata(provider="tmdb", id="1", title="流浪地球", year="2019",
                        premiered="2019-02-05", actors=["吴京"], studio="中国电影股份有限公司",
                        runtime=125, number="ABC-999")
        d = verify_metadata_match(full_query(), meta)
        self.assertTrue(d.veto)
        self.assertEqual(d.decision, "confirm")
        self.assertIn("ABC-999", d.veto_reason)

    def test_query_info_from_text(self):
        info = query_info_from_text("ABC-123 流浪地球 2019.mkv", code="ABC-123")
        self.assertEqual(info["code"], "ABC-123")
        self.assertEqual(info["year"], "2019")
        self.assertIn("流浪地球", info["title"])
        info2 = query_info_from_text("流浪地球2")
        self.assertEqual(info2["code"], "")
        self.assertEqual(info2["year"], "")

    def test_legacy_auto_pick_unchanged(self):
        items = [SearchResult(provider="d", id="1", title="流浪地球", year="2019"),
                 SearchResult(provider="d", id="2", title="流浪地球", year="2019")]
        self.assertIsNone(auto_pick("流浪地球", items), "同名的两个候选不自动匹配")
        picked = auto_pick("流浪地球", [items[0]])
        self.assertEqual(picked.id, "1")
        self.assertEqual(normalize_title(" 流浪地球 "), "流浪地球")

    def test_no_candidate_or_empty_inputs_do_not_raise(self):
        d = score_candidate({}, {})
        self.assertEqual(d.decision, "insufficient_evidence")
        self.assertAlmostEqual(d.evidence_weight, 0.0)


class DecisionMemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="match_test_"))
        self.store = TaskStore(self.tmp / "tasks.db")

    def tearDown(self):
        try:
            self.store.close()
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)

    def test_file_key_and_manual_vs_auto_records(self):
        video = self.tmp / "movie" / "ABC-123.mp4"
        key = make_file_key(video)
        self.assertEqual(len(key), 40)
        self.assertNotEqual(key, make_file_key(self.tmp / "ABC-123.mp4"))
        d = score_candidate(full_query(), full_candidate())
        rec = d.to_record()
        # 自动结果不用于跳过人工弹窗
        self.store.save_match_decision(key, "tmdb", "99", decided_by="auto", **rec)
        self.assertIsNone(manual_decision_for(self.store, video, "tmdb", "99"))
        # 人工确认记录可记忆
        self.store.save_match_decision(key, "tmdb", "99", decided_by="manual", note="人工确认", **rec)
        row = manual_decision_for(self.store, video, "tmdb", "99")
        self.assertIsNotNone(row)
        self.assertEqual(row["decided_by"], "manual")
        self.assertEqual(row["decision"], "auto")
        self.assertEqual(row["score"], 100.0)
        self.assertEqual(row["evidence_weight"], 100)
        data = json.loads(row["breakdown_json"])
        self.assertEqual(data["decision"], "auto")
        self.assertEqual(len(data["breakdown"]), 6)
        # 其他候选 / 其他文件不混淆
        self.assertIsNone(manual_decision_for(self.store, video, "tmdb", "100"))
        self.assertIsNone(manual_decision_for(self.store, self.tmp / "other.mp4", "tmdb", "99"))
        rows = self.store.list_match_decisions(key)
        self.assertEqual(len(rows), 1)

    def test_profile_saved_for_insufficient_and_veto(self):
        key = make_file_key(self.tmp / "v.mp4")
        d = score_candidate(full_query(), full_candidate(number="ABC-999"))
        rec = d.to_record()
        self.store.save_match_decision(key, "douban", "1", decided_by="manual", **rec)
        row = self.store.get_manual_decision(key, "douban", "1")
        self.assertEqual(row["veto"], 1)
        self.assertEqual(row["evidence_weight"], 100)
        self.assertIn("number_conflict", row["conflict"])
        d2 = score_candidate({"title": "片"}, {"title": "片"})
        rec2 = d2.to_record()
        self.store.save_match_decision(key, "douban", "2", decided_by="auto", **rec2)
        row2 = self.store.query_one(
            "SELECT * FROM match_decisions WHERE file_key=? AND external_id='2'", (key,))
        self.assertEqual(row2["decision"], "insufficient_evidence")
        self.assertTrue(row2["missing_fields"])
        self.assertEqual(row2["missing_fields"], "number,release_date,actors,studio,runtime")


if __name__ == "__main__":
    unittest.main(verbosity=2)
