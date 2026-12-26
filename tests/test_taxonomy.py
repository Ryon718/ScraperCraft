# -*- coding: utf-8 -*-
"""v1.1：外部 JSON 标签归一规则（纯函数）测试。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft import taxonomy  # noqa: E402
from scrapercraft.models import Metadata  # noqa: E402


class TaxonomyTests(unittest.TestCase):
    def test_rules_file_loads(self):
        rules = taxonomy.load_rules()
        self.assertTrue(rules.get("groups"), "仓库应自带 configs/genre_aliases.json")
        self.assertIn("single_work", {g["key"] for g in rules["groups"]})

    def test_normalize_key_nfkc_casefold(self):
        self.assertEqual(taxonomy.normalize_key("　ＤＭＭ獨家  "), taxonomy.normalize_key("dmm獨家"))

    def test_synonyms_merge_with_primary_display(self):
        values = ["単体作品", "單體作品", "单体作品", "已婚婦女", "人妻・主婦",
                  "DMM獨家", "独占配信"]
        out = taxonomy.normalize_genres(values)
        self.assertEqual(out, ["単体作品", "人妻・主婦", "独占配信"])

    def test_quality_labels_normalized_and_4k_separate(self):
        out = taxonomy.normalize_genres(["4K", "ハイビジョン", "高畫質", "高画质", "4K"])
        self.assertEqual(out, ["4K", "高画质"])
        # 其余未确认画质写法不联动
        self.assertEqual(taxonomy.normalize_genres(["高清", "HD", "高畫質"]),
                         ["高清", "HD", "高画质"])
        self.assertEqual(taxonomy.normalize_tags(["高畫質", "ハイビジョン"]), ["高画质"])

    def test_unknown_label_preserved(self):
        self.assertEqual(taxonomy.normalize_genres(["原创标签"]), ["原创标签"])

    def test_tags_keep_same_keys_as_genres(self):
        # 旧断言要求剔除与 Genre 同键的 Tag；本次规则明确 Genre/Tag 是两个独立字段，
        # 即使内容相同也必须分别保留，因此改写预期，并继续验证归一与去重。
        genres = taxonomy.normalize_genres(["単体作品", "4K"])
        tags = taxonomy.normalize_tags(["單體作品", "4K", "独立tag"], genres)
        self.assertEqual(tags, ["単体作品", "4K", "独立tag"])

    def test_normalize_metadata_keeps_input_untouched(self):
        meta = Metadata(provider="p", id="1", title="T",
                        genres=["單體作品", "4K"], tags=["單體作品", "独立tag"],
                        external_ids={"p": "1"})
        cleaned, detail = taxonomy.normalize_metadata(meta)
        self.assertEqual(meta.genres, ["單體作品", "4K"], "原始 Metadata 不得被修改")
        self.assertEqual(cleaned.genres, ["単体作品", "4K"])
        # 同上：Tag 不再因与 Genre 同键而被删除
        self.assertEqual(cleaned.tags, ["単体作品", "独立tag"])
        self.assertEqual(detail["tags"]["source"], "independent")
        self.assertEqual(detail["genres"]["raw"], ["單體作品", "4K"])
        self.assertEqual(meta.external_ids, {"p": "1"})

    def test_missing_rules_falls_back_to_exact_dedupe(self):
        rules = {"version": 0, "groups": [], "never_merge": []}
        self.assertEqual(taxonomy.normalize_genres(["単体作品", "單體作品"], rules),
                         ["単体作品", "單體作品"])


if __name__ == "__main__":
    unittest.main()
