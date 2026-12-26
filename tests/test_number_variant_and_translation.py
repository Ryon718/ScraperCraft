# -*- coding: utf-8 -*-
"""番号前导零变体合并 / 标题去番号 / 多源翻译链路回归测试。"""

from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for _p in (str(BASE), str(TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scrapercraft import pipeline  # noqa: E402
from scrapercraft.config import TranslationSettings  # noqa: E402
from scrapercraft.matching import score_candidate  # noqa: E402
from scrapercraft.models import SearchResult  # noqa: E402
from scrapercraft.naming import canonical_number, strip_number_prefix  # noqa: E402
from scrapercraft.nfo import build_nfo  # noqa: E402
from scrapercraft.providers.merger import (  # noqa: E402
    MergedEntry,
    group_candidates,
    merge_metadata,
)
from scrapercraft.providers.scheduler import ProviderPool, ProviderRef  # noqa: E402
from test_v04 import make_meta, sr  # noqa: E402
from test_multi_complement import MultiComplementBase, SourceFake, sr_number  # noqa: E402


class NumberCanonicalTests(unittest.TestCase):
    def test_canonical_number_removes_leading_zero(self):
        self.assertEqual(canonical_number("BHG-059"), "BHG-59")
        self.assertEqual(canonical_number("BHG-59"), "BHG-59")
        self.assertEqual(canonical_number("bhg-059"), "BHG-59")
        self.assertEqual(canonical_number("SNOS-469"), "SNOS-469")
        self.assertEqual(canonical_number("FC2-PPV-1234567"), "FC2-PPV-1234567")
        self.assertEqual(canonical_number(""), "")

    def test_strip_number_prefix_handles_zero_variants(self):
        self.assertEqual(strip_number_prefix("BHG-059 逆エステ", "BHG-059"), "逆エステ")
        self.assertEqual(strip_number_prefix("BHG-059 逆エステ", "BHG-59"), "逆エステ")
        self.assertEqual(strip_number_prefix("BHG-059", "BHG-59"), "BHG-059", "整串都是番号时保留")
        self.assertEqual(strip_number_prefix("逆エステ BHG-059", "BHG-59"), "逆エステ BHG-059",
                         "只剥离标题开头")
        self.assertEqual(strip_number_prefix("BHG-059X 逆エステ", "BHG-59"), "BHG-059X 逆エステ")

    def test_group_candidates_merges_zero_variant_without_conflict(self):
        a = sr("101", "BHG-059 逆エステにハマっちゃう", provider="javbus")
        a.extra["number"] = "BHG-059"
        b = sr("202", "逆エステにハマっちゃう", provider="fanza")
        b.extra["number"] = "BHG-59"
        groups = group_candidates([a, b])
        self.assertEqual(len(groups), 1, "前导零变体应归为同一作品")
        self.assertEqual(set(groups[0].providers), {"javbus", "fanza"})
        self.assertNotIn("number_conflict", groups[0].conflict_flags)

    def test_merge_metadata_variant_numbers_not_conflict_and_plot_filled(self):
        m1 = make_meta(title="BHG-059 逆エステ", mid="101", provider="javbus", number="BHG-059")
        m1.plot = ""
        m2 = make_meta(title="逆エステ", mid="202", provider="fanza", number="BHG-59")
        m2.plot = "原简介文本"
        merged = merge_metadata(
            [MergedEntry(provider="javbus", metadata=m1, priority=0),
             MergedEntry(provider="fanza", metadata=m2, priority=1)],
            priorities=["javbus", "fanza"],
        )
        self.assertFalse(merged.requires_manual, merged.conflicts)
        self.assertNotIn("number", merged.conflicts)
        self.assertEqual(merged.metadata.number, "BHG-059")
        self.assertEqual(merged.metadata.plot, "原简介文本", "简介应来自 FANZA 补全")

    def test_score_candidate_variant_number_full_match(self):
        c = SearchResult(provider="fanza", id="bhg00059", title="逆エステ", sub_title="BHG-59")
        c.extra["number"] = "BHG-59"
        d = score_candidate({"code": "BHG-059"}, c)
        num = [b for b in d.breakdown if b.field == "number"][0]
        self.assertTrue(num.matched)
        self.assertAlmostEqual(num.ratio, 1.0)


class NfoTitleTests(unittest.TestCase):
    def test_build_nfo_prepends_number_prefix_without_duplication(self):
        meta = make_meta(title="BHG-059 逆エステにハマっちゃう", mid="1",
                         provider="javbus", number="BHG-059")
        root = build_nfo(meta)
        title = root.findtext("title")
        self.assertEqual(title, "BHG-059 逆エステにハマっちゃう")
        self.assertEqual(root.findtext("originaltitle"), "BHG-059 逆エステにハマっちゃう")
        self.assertEqual(root.findtext("sorttitle"), "BHG-059")
        self.assertEqual(root.findtext("num"), "BHG-059")

    def test_build_nfo_keeps_manual_title_as_is(self):
        meta = make_meta(title="BHG-059 手填标题", mid="1", provider="javbus", number="BHG-059")
        meta.extra = dict(meta.extra or {}, manual=True)
        root = build_nfo(meta)
        self.assertEqual(root.findtext("title"), "BHG-059 手填标题")


class MultiVariantPipelineTests(MultiComplementBase):
    def _fake_pair(self):
        m1 = make_meta(title="BHG-059 逆エステにハマっちゃう", mid="101", provider="javbus",
                       number="BHG-059", studio="ゲインコーポレーション")
        m1.plot = ""
        m2 = make_meta(title="逆エステにハマっちゃう", mid="202", provider="fanza",
                       number="BHG-59", studio="ゲインコーポレーション")
        m2.plot = "おっぱい重すぎて肩こり"
        p1 = SourceFake(
            "javbus",
            search_map={"BHG-059": [sr_number("101", "BHG-059 逆エステにハマっちゃう", "BHG-059", "javbus")]},
            meta_map={"101": m1},
        )
        p2 = SourceFake(
            "fanza",
            search_map={"BHG-059": [sr_number("202", "逆エステにハマっちゃう", "BHG-59", "fanza")]},
            meta_map={"202": m2},
        )
        return p1, p2

    def test_variant_number_merges_fanza_plot_and_strips_title(self):
        p1, p2 = self._fake_pair()
        pool = self.make_pool([p1, p2])
        video = self.mkvideo("BHG-059.mp4")
        res = pipeline.process_video(self.store, pool, video, self.out)
        self.assertTrue(res.get("ok"), res.get("error"))
        nfo = (Path(res["task"]["output_path"]).parent / "movie.nfo").read_text("utf-8")
        self.assertIn("<plot>おっぱい重すぎて肩こり</plot>", nfo, "FANZA 简介应合并进入 NFO")
        self.assertIn("<title>BHG-059 逆エステにハマっちゃう</title>", nfo,
                      "标题应为「编号 + 中文/原标题」且不重复前缀")
        self.assertIn("<sorttitle>BHG-059</sorttitle>", nfo, "排序标题优先使用编号")
        self.assertIn("<originaltitle>逆エステにハマっちゃう</originaltitle>", nfo, "原始标题保持原文")
        self.assertIn("<num>BHG-059</num>", nfo)

    def test_multi_source_pipeline_applies_translation(self):
        p1, p2 = self._fake_pair()
        pool = self.make_pool([p1, p2])
        video = self.mkvideo("BHG-059.mp4")
        seen = {}

        def fake_apply(meta, settings, **kwargs):
            seen["title"] = meta.title
            seen["plot"] = meta.plot
            seen["fields"] = list(getattr(settings, "fields", []) or [])
            out = copy.deepcopy(meta)
            out.title = "中文标题（译文）"
            out.original_title = meta.title
            out.plot = "中文简介（译文）"
            return out

        settings = TranslationSettings(enabled=True, engine="local", fields=["title", "plot"])
        with mock.patch("scrapercraft.translator.apply_translation", side_effect=fake_apply):
            res = pipeline.process_video(self.store, pool, video, self.out, translation=settings)
        self.assertTrue(res.get("ok"), res.get("error"))
        self.assertEqual(seen.get("title"), "逆エステにハマっちゃう", "翻译输入应由合并结果（含 FANZA 简介）")
        self.assertEqual(seen.get("plot"), "おっぱい重すぎて肩こり")
        nfo = (Path(res["task"]["output_path"]).parent / "movie.nfo").read_text("utf-8")
        self.assertIn("<title>BHG-059 中文标题（译文）</title>", nfo,
                      "多源路径必须应用翻译并统一加编号前缀")
        self.assertIn("<sorttitle>BHG-059</sorttitle>", nfo)
        self.assertIn("<plot>中文简介（译文）</plot>", nfo)

    def test_pool_member_validation_accepts_zero_variant(self):
        p1, p2 = self._fake_pair()
        pool = self.make_pool([p1, p2])
        merged = pool.fetch_merged(
            [ProviderRef("javbus", "101", 0), ProviderRef("fanza", "202", 1)],
            query={"code": "BHG-059"},
        )
        validation = merged.member_validation
        self.assertEqual(validation.get("dropped"), [])
        self.assertEqual({d["provider"] for d in validation.get("accepted", [])}, {"javbus", "fanza"})

    def test_pool_keeps_query_number_spelling(self):
        p1, p2 = self._fake_pair()
        # fanza 优先级在前：其自身番号写作 BHG-59，应统一为查询/文件名写法 BHG-059
        pool = self.make_pool([p2, p1])
        merged = pool.fetch_merged(
            [ProviderRef("fanza", "202", 0), ProviderRef("javbus", "101", 1)],
            query={"code": "BHG-059"},
        )
        self.assertEqual(merged.metadata.number, "BHG-059")
        self.assertEqual(merged.metadata.plot, "おっぱい重すぎて肩こり")


if __name__ == "__main__":
    unittest.main(verbosity=2)
