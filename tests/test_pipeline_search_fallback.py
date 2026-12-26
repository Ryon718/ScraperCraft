# -*- coding: utf-8 -*-
"""流水线搜索：有番号时先用番号，空结果/失败再回退标题关键词。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft import pipeline  # noqa: E402
from scrapercraft.models import SearchResult  # noqa: E402


class _FakeBatch:
    def __init__(self, candidates=None, attempts=None):
        self.candidates = list(candidates or [])
        self.attempts = list(attempts or [])


class _FakePool:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def search_all(self, keyword, limit=20):
        self.calls.append(keyword)
        value = self.responses.get(keyword)
        if isinstance(value, Exception):
            raise value
        return value if value is not None else _FakeBatch()


class _FakeSingle:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def search(self, keyword, limit=20):
        self.calls.append(keyword)
        value = self.responses.get(keyword)
        if isinstance(value, Exception):
            raise value
        return value or []


class SearchFallbackTests(unittest.TestCase):
    def test_search_terms_code_first_then_title(self):
        self.assertEqual(pipeline._search_terms("泷泽萝拉LTX", "ABP-031"),
                         ["ABP-031", "泷泽萝拉LTX"])
        self.assertEqual(pipeline._search_terms("中文标题", "ABC-123"),
                         ["ABC-123", "中文标题"])
        self.assertEqual(pipeline._search_terms("SNOS-469", "SNOS-469"), ["SNOS-469"])
        self.assertEqual(pipeline._search_terms("流浪地球2", ""), ["流浪地球2"])

    def test_pool_uses_code_results_without_title_search(self):
        hit = SearchResult(provider="javbus", id="ABP-031", title="hit")
        pool = _FakePool({"ABP-031": _FakeBatch([hit])})
        results, batch, used, terms = pipeline._search_pool_with_code_fallback(
            pool, "泷泽萝拉LTX", "ABP-031")
        self.assertEqual([r.id for r in results], ["ABP-031"])
        self.assertEqual(used, "ABP-031")
        self.assertEqual(pool.calls, ["ABP-031"])
        self.assertEqual(terms, ["ABP-031", "泷泽萝拉LTX"])

    def test_pool_falls_back_to_title_when_code_empty(self):
        hit = SearchResult(provider="javbus", id="X-1", title="title hit")
        pool = _FakePool({"ABP-031": _FakeBatch(), "泷泽萝拉LTX": _FakeBatch([hit])})
        results, batch, used, terms = pipeline._search_pool_with_code_fallback(
            pool, "泷泽萝拉LTX", "ABP-031")
        self.assertEqual([r.id for r in results], ["X-1"])
        self.assertEqual(used, "泷泽萝拉LTX")
        self.assertEqual(pool.calls, ["ABP-031", "泷泽萝拉LTX"])

    def test_single_falls_back_after_code_empty_or_error(self):
        hit = SearchResult(provider="javbus", id="X-1", title="title hit")
        single = _FakeSingle({"ABP-031": [], "泷泽萝拉LTX": [hit]})
        results, used, _terms = pipeline._search_single_with_code_fallback(
            single, "泷泽萝拉LTX", "ABP-031")
        self.assertEqual([r.id for r in results], ["X-1"])
        self.assertEqual(used, "泷泽萝拉LTX")
        self.assertEqual(single.calls, ["ABP-031", "泷泽萝拉LTX"])

        single2 = _FakeSingle({"ABP-031": RuntimeError("404"), "泷泽萝拉LTX": [hit]})
        results2, used2, _ = pipeline._search_single_with_code_fallback(
            single2, "泷泽萝拉LTX", "ABP-031")
        self.assertEqual([r.id for r in results2], ["X-1"])
        self.assertEqual(used2, "泷泽萝拉LTX")

    def test_single_raises_only_when_all_terms_error(self):
        single = _FakeSingle({"ABP-031": RuntimeError("e1"),
                              "泷泽萝拉LTX": RuntimeError("e2")})
        with self.assertRaises(RuntimeError):
            pipeline._search_single_with_code_fallback(single, "泷泽萝拉LTX", "ABP-031")

        single_empty = _FakeSingle({"ABP-031": RuntimeError("e1"), "泷泽萝拉LTX": []})
        results, used, terms = pipeline._search_single_with_code_fallback(
            single_empty, "泷泽萝拉LTX", "ABP-031")
        self.assertEqual(results, [])
        self.assertEqual(used, "泷泽萝拉LTX")
        self.assertEqual(terms, ["ABP-031", "泷泽萝拉LTX"])

    def test_pool_empty_returns_terms_for_error_detail(self):
        pool = _FakePool({"ABP-031": _FakeBatch(), "泷泽萝拉LTX": _FakeBatch()})
        results, batch, used, terms = pipeline._search_pool_with_code_fallback(
            pool, "泷泽萝拉LTX", "ABP-031")
        self.assertEqual(results, [])
        self.assertEqual(used, "泷泽萝拉LTX")
        self.assertEqual(terms, ["ABP-031", "泷泽萝拉LTX"])


if __name__ == "__main__":
    unittest.main()
