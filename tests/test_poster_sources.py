# -*- coding: utf-8 -*-
"""Poster 来源去水印优化测试（离线）。

规则：
- JAVDB 详情页 ``covers/*.jpg`` 为整张 DVD 封面（部分叠有 javdb.com 水印），识别为水印封面；
- 合并与取图时官方无水印原图优先，JAVDB 水印封面仅作兜底；
- 候选只有 JAVDB 水印封面时，用同一番号从已启用的 JavBus / FANZA 补充官方竖版海报；
- 补充失败静默跳过，不破坏已有元数据与刮削流程。
"""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft import engine, poster_sources  # noqa: E402
from scrapercraft.config import NetworkSettings  # noqa: E402
from scrapercraft.models import Metadata, SearchResult  # noqa: E402
from scrapercraft.providers.base import BaseProvider  # noqa: E402
from scrapercraft.providers.merger import MergedEntry, merge_metadata  # noqa: E402

JAVDB_COVER = "https://c0.jdbstatic.com/covers/5n/5nDV68.jpg"
JAVDB_COVER_2 = "https://c0.jdbstatic.com/covers/vd/vD06n.jpg"
JAVDB_SAMPLE = "https://c0.jdbstatic.com/samples/5n/5nDV68_l_0.jpg"
DMM_POSTER = "https://awsimgsrc.dmm.co.jp/pics_dig/digital/video/snos00469/snos00469jp-1.jpg"
FANZA_POSTER = "https://awsimgsrc.dmm.co.jp/pics_dig/digital/video/snos00469/snos00469ps.jpg"
FANART_URL = "https://dmm.example.test/sample.jpg"


def make_image_bytes(size=(400, 600), color=(30, 120, 220)) -> bytes:
    im = Image.new("RGB", size, color)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=95)
    return buf.getvalue()


def make_meta(provider: str = "javdb", **kwargs) -> Metadata:
    data = dict(provider=provider, id="5nDV68", title="测试影片", number="SNOS-469")
    data.update(kwargs)
    return Metadata(**data)


class PosterSourceHelpersTest(unittest.TestCase):
    def test_is_watermarked_cover(self):
        self.assertTrue(poster_sources.is_watermarked_cover(JAVDB_COVER))
        self.assertTrue(poster_sources.is_watermarked_cover("https://javdb.com/covers/abc.jpg"))
        self.assertTrue(poster_sources.is_watermarked_cover("https://c0.jdbstatic.com/covers/vd/vD06n.jpg"))
        # JAVDB 剧照样本与官方 DMM 封面不算水印封面
        self.assertFalse(poster_sources.is_watermarked_cover(JAVDB_SAMPLE))
        self.assertFalse(poster_sources.is_watermarked_cover(DMM_POSTER))
        self.assertFalse(poster_sources.is_watermarked_cover(FANZA_POSTER))
        self.assertFalse(poster_sources.is_watermarked_cover(""))
        self.assertFalse(poster_sources.is_watermarked_cover(None))
        self.assertFalse(poster_sources.is_watermarked_cover("not a url"))

    def test_order_poster_candidates_prefers_clean_and_keeps_order(self):
        ordered = poster_sources.order_poster_candidates([
            JAVDB_COVER, DMM_POSTER, JAVDB_COVER_2, FANZA_POSTER, DMM_POSTER,
        ])
        self.assertEqual(ordered, [DMM_POSTER, FANZA_POSTER, JAVDB_COVER, JAVDB_COVER_2])
        # 全是干净来源时保持原顺序
        self.assertEqual(poster_sources.order_poster_candidates([DMM_POSTER, FANZA_POSTER]),
                         [DMM_POSTER, FANZA_POSTER])
        # 全是水印封面时同样保持原顺序
        self.assertEqual(poster_sources.order_poster_candidates([JAVDB_COVER, JAVDB_COVER_2]),
                         [JAVDB_COVER, JAVDB_COVER_2])
        self.assertEqual(poster_sources.order_poster_candidates([]), [])
        self.assertEqual(poster_sources.order_poster_candidates(None), [])

    def test_has_clean_and_describe(self):
        self.assertFalse(poster_sources.has_clean_poster([JAVDB_COVER]))
        self.assertTrue(poster_sources.has_clean_poster([JAVDB_COVER, DMM_POSTER]))
        self.assertFalse(poster_sources.has_clean_poster([]))
        self.assertIn("JAVDB", poster_sources.describe_poster_source(JAVDB_COVER))
        self.assertEqual(poster_sources.describe_poster_source(DMM_POSTER), "DMM 官方原图")


class MergePosterOrderTest(unittest.TestCase):
    def test_merge_prefers_clean_official_poster_over_javdb_cover(self):
        javdb = MergedEntry(provider="javdb", priority=0, metadata=make_meta(
            provider="javdb", poster_urls=[JAVDB_COVER]))
        javbus = MergedEntry(provider="javbus", priority=1, metadata=make_meta(
            provider="javbus", poster_urls=[DMM_POSTER]))
        merged = merge_metadata([javdb, javbus], priorities=["javdb", "javbus"])
        self.assertEqual(merged.metadata.poster_urls, [DMM_POSTER, JAVDB_COVER],
                         "即使 JAVDB 排第一，官方无水印原图也应排在 Poster 首位")

    def test_merge_keeps_order_when_all_clean(self):
        a = MergedEntry(provider="fanza", priority=0, metadata=make_meta(
            provider="fanza", poster_urls=[FANZA_POSTER]))
        b = MergedEntry(provider="javbus", priority=1, metadata=make_meta(
            provider="javbus", poster_urls=[DMM_POSTER]))
        merged = merge_metadata([a, b], priorities=["fanza", "javbus"])
        self.assertEqual(merged.metadata.poster_urls, [FANZA_POSTER, DMM_POSTER])


class PosterSourceProvider(BaseProvider):
    key = "posterprobe"
    display_name = "Poster 来源测试源"

    def __init__(self, payloads):
        super().__init__(NetworkSettings(interval=0.0))
        self.payloads = dict(payloads)
        self.calls = []

    def search(self, keyword, limit=20):
        return []

    def fetch_metadata(self, subject_id):
        return None

    def download_image(self, url, referer=None):
        self.calls.append(url)
        if url in self.payloads:
            return self.payloads[url]
        raise AssertionError("unexpected url: %s" % url)


class EnginePosterSelectionTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="poster_sources_engine_")
        self.root = Path(self._tmp.name)
        self.javdb_bytes = make_image_bytes((800, 538), (210, 30, 30))
        self.dmm_bytes = make_image_bytes((400, 600), (20, 110, 220))

    def tearDown(self):
        self._tmp.cleanup()

    def test_engine_uses_clean_poster_first(self):
        provider = PosterSourceProvider({JAVDB_COVER: self.javdb_bytes, DMM_POSTER: self.dmm_bytes})
        meta = make_meta(poster_urls=[JAVDB_COVER, DMM_POSTER], fanart_candidates=[])
        logs = []
        folder = self.root / "clean_first"
        result = engine.write_library_assets(provider, meta, folder, log=logs.append)
        self.assertTrue(result.poster_ok)
        self.assertEqual(provider.calls, [DMM_POSTER], "应优先下载无水印官方原图，不下载 JAVDB 封面")
        with Image.open(folder / "poster.jpg") as im:
            r, _g, b = im.convert("RGB").getpixel((200, 300))
            self.assertGreater(b, r + 80, "最终 Poster 应来自无水印官方原图")
        self.assertTrue(any("无水印官方原图优先" in line for line in logs), logs)

    def test_engine_falls_back_to_javdb_cover_with_hint(self):
        provider = PosterSourceProvider({JAVDB_COVER: self.javdb_bytes})
        meta = make_meta(poster_urls=[JAVDB_COVER], fanart_candidates=[])
        logs = []
        folder = self.root / "only_javdb"
        result = engine.write_library_assets(provider, meta, folder, log=logs.append)
        self.assertTrue(result.poster_ok)
        with Image.open(folder / "poster.jpg") as im:
            r, _g, b = im.convert("RGB").getpixel((400, 270))
            self.assertGreater(r, b + 80, "无水印替代来源时保留 JAVDB 封面原图")
        self.assertTrue(any("JAVDB" in line and "水印" in line for line in logs), logs)


class FakeProvider:
    def __init__(self, key, *, detail_by_id=None, search_results=None, display_name=""):
        self.key = key
        self.display_name = display_name or key
        self.detail_by_id = dict(detail_by_id or {})
        self.search_results = list(search_results or [])
        self.calls = []

    def fetch_metadata(self, subject_id):
        self.calls.append(("fetch", subject_id))
        if subject_id in self.detail_by_id:
            value = self.detail_by_id[subject_id]
            if isinstance(value, Exception):
                raise value
            return value
        raise RuntimeError("not found: %s" % subject_id)

    def search(self, keyword, limit=20):
        self.calls.append(("search", keyword))
        return list(self.search_results)


class FakePool:
    def __init__(self, providers):
        self._providers = dict(providers)

    def get(self, key):
        return self._providers.get(key)


class SupplementCleanPosterTest(unittest.TestCase):
    def test_supplement_from_javbus_by_number(self):
        javbus_meta = make_meta(provider="javbus", id="SNOS-469", poster_urls=[DMM_POSTER])
        javbus = FakeProvider("javbus", detail_by_id={"SNOS-469": javbus_meta}, display_name="JavBus")
        pool = FakePool({"javbus": javbus})
        meta = make_meta(provider="javdb", poster_urls=[JAVDB_COVER])
        logs = []
        ok = poster_sources.supplement_clean_poster(meta, pool, log=logs.append)
        self.assertTrue(ok)
        self.assertEqual(meta.poster_urls, [DMM_POSTER, JAVDB_COVER])
        self.assertTrue(any("补充官方无水印原图" in line and "JavBus" in line for line in logs), logs)

    def test_supplement_from_fanza_via_search(self):
        fanza_meta = make_meta(provider="fanza", id="snos00469", poster_urls=[FANZA_POSTER])
        fanza = FakeProvider(
            "fanza",
            detail_by_id={"SNOS-469": RuntimeError("需要内部 ID"), "snos00469": fanza_meta},
            search_results=[SearchResult(provider="fanza", id="snos00469", title="测试影片")],
            display_name="FANZA",
        )
        pool = FakePool({"fanza": fanza})
        meta = make_meta(provider="javdb", poster_urls=[JAVDB_COVER])
        self.assertTrue(poster_sources.supplement_clean_poster(meta, pool))
        self.assertEqual(meta.poster_urls, [FANZA_POSTER, JAVDB_COVER])
        self.assertEqual([c for c in fanza.calls if c[0] == "search"], [("search", "SNOS-469")])

    def test_skip_when_already_has_clean_or_provider_fails(self):
        calls = []

        class CountingProvider(FakeProvider):
            def fetch_metadata(self, subject_id):
                calls.append(subject_id)
                return super().fetch_metadata(subject_id)

        provider = CountingProvider("javbus", display_name="JavBus")
        pool = FakePool({"javbus": provider})
        meta = make_meta(provider="javdb", poster_urls=[DMM_POSTER, JAVDB_COVER])
        self.assertFalse(poster_sources.supplement_clean_poster(meta, pool))
        self.assertEqual(calls, [], "已有干净候选时不得发起补全请求")

        failing = FakeProvider("javbus", detail_by_id={"SNOS-469": RuntimeError("blocked")})
        meta2 = make_meta(provider="javdb", poster_urls=[JAVDB_COVER])
        self.assertFalse(poster_sources.supplement_clean_poster(meta2, FakePool({"javbus": failing})))
        self.assertEqual(meta2.poster_urls, [JAVDB_COVER], "补全失败时保持原元数据不变")

    def test_skip_mismatched_number_and_empty_pool(self):
        wrong = make_meta(provider="javbus", id="ABP-031", number="ABP-031", poster_urls=[DMM_POSTER])
        provider = FakeProvider("javbus", detail_by_id={"SNOS-469": wrong}, display_name="JavBus")
        meta = make_meta(provider="javdb", poster_urls=[JAVDB_COVER])
        self.assertFalse(poster_sources.supplement_clean_poster(meta, FakePool({"javbus": provider})))
        self.assertEqual(meta.poster_urls, [JAVDB_COVER])

        no_number = make_meta(provider="javdb", number="", poster_urls=[JAVDB_COVER])
        self.assertFalse(poster_sources.supplement_clean_poster(no_number, FakePool({"javbus": provider})))
        self.assertFalse(poster_sources.supplement_clean_poster(make_meta(poster_urls=[JAVDB_COVER]), None))


if __name__ == "__main__":
    unittest.main()
