# -*- coding: utf-8 -*-
"""v0.8.0 U2：统一数据模型 / Work 实体 / 缓存 v2 / 配置扩展测试（离线）。"""

from __future__ import annotations

import copy
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from emby_scraper.cache import (  # noqa: E402
    CachedProvider,
    ResultCache,
    metadata_from_dict,
    metadata_to_dict,
    options_fingerprint,
    search_result_from_dict,
    search_result_to_dict,
    wrap_provider,
)
from emby_scraper.config import (  # noqa: E402
    DEFAULT_MATCH_WEIGHTS,
    AppConfig,
    BackupSettings,
    MultiSourceSettings,
)
from emby_scraper.entities import (  # noqa: E402
    ExternalId,
    FieldSource,
    MediaFile,
    UserOverride,
    Work,
    apply_overrides,
    work_from_metadata,
    work_to_metadata,
)
from emby_scraper.models import (  # noqa: E402
    ImageCandidate,
    ImageDownload,
    Metadata,
    SearchResult,
)


def full_meta() -> Metadata:
    return Metadata(
        provider="tmdb", id="123", title="流浪地球", original_title="The Wandering Earth",
        kind="movie", is_tv=False, year="2019", premiered="2019-02-05", plot="太阳即将毁灭",
        genres=["科幻", "灾难"], countries=["中国大陆"], languages=["汉语普通话"],
        runtime=125, rating=7.9, directors=["郭帆"], actors=["吴京", "屈楚萧"],
        aka=["流浪地球：飞跃2020"], tags=["太空", "末日"],
        poster_urls=["https://img.test/p1.jpg"],
        fanart_candidates=[ImageCandidate(url="https://img.test/f1.jpg", width=1920, height=1080,
                                          description="横版剧照")],
        detail_url="https://www.themoviedb.org/movie/123",
        episodes_count=0,
        extra={"set": {"name": "流浪地球系列"}},
        number="T-123", studio="中国电影股份有限公司", publisher="中影发行",
        series="流浪地球系列",
        external_ids=[
            {"provider": "tmdb", "id": "123", "url": "https://www.themoviedb.org/movie/123"},
            {"provider": "imdb", "id": "tt7605074", "url": "https://www.imdb.com/title/tt7605074"},
        ],
        image_meta={"poster": {"width": 1000, "height": 1500}},
    )


class ModelTests(unittest.TestCase):
    def test_old_metadata_construction_gets_new_field_defaults(self):
        meta = Metadata(provider="douban", id="1", title="旧构造")
        self.assertEqual(meta.number, "")
        self.assertEqual(meta.studio, "")
        self.assertEqual(meta.publisher, "")
        self.assertEqual(meta.series, "")
        self.assertEqual(meta.external_ids, [])
        self.assertEqual(meta.image_meta, {})
        self.assertEqual(meta.extra, {})
        self.assertEqual(meta.genres, [])

    def test_metadata_new_fields_cache_roundtrip(self):
        meta = full_meta()
        data = json.loads(json.dumps(metadata_to_dict(meta), ensure_ascii=False))
        back = metadata_from_dict(data)
        for name in (
            "provider", "id", "title", "original_title", "kind", "is_tv", "year", "premiered",
            "plot", "genres", "countries", "languages", "runtime", "rating", "directors",
            "actors", "aka", "tags", "poster_urls", "detail_url", "episodes_count", "extra",
            "number", "studio", "publisher", "series", "external_ids", "image_meta",
        ):
            self.assertEqual(getattr(back, name), getattr(meta, name), name)
        self.assertEqual(len(back.fanart_candidates), 1)
        self.assertIsInstance(back.fanart_candidates[0], ImageCandidate)
        self.assertEqual(back.fanart_candidates[0].width, 1920)

    def test_metadata_from_dict_old_cache_payload_uses_defaults(self):
        """旧 v1 缓存载荷（没有新字段）也能解析，新字段取默认值。"""
        old = {"provider": "douban", "id": "5", "title": "旧缓存", "genres": ["剧情"]}
        meta = metadata_from_dict(old)
        self.assertEqual(meta.title, "旧缓存")
        self.assertEqual(meta.number, "")
        self.assertEqual(meta.external_ids, [])
        self.assertEqual(meta.image_meta, {})
        self.assertEqual(meta.genres, ["剧情"])

    def test_search_result_new_fields_cache_roundtrip(self):
        item = SearchResult(
            provider="douban", id="9", title="候选", year="2024", url="https://x.test/9",
            score=12.5, provider_display="豆瓣电影", extra={"rank": 1, "source": "suggest"},
        )
        data = json.loads(json.dumps(search_result_to_dict(item), ensure_ascii=False))
        back = search_result_from_dict(data)
        self.assertEqual(back.score, 12.5)
        self.assertEqual(back.provider_display, "豆瓣电影")
        self.assertEqual(back.extra, {"rank": 1, "source": "suggest"})
        self.assertEqual(back.title, "候选")
        # 旧载荷（无新字段）兼容
        legacy = search_result_from_dict({"provider": "douban", "id": "1", "title": "旧"})
        self.assertEqual(legacy.score, 0.0)
        self.assertEqual(legacy.provider_display, "")
        self.assertEqual(legacy.extra, {})

    def test_image_download_dataclass(self):
        dl = ImageDownload(status=200, content_type="image/jpeg", data=b"\xff\xd8", url="u",
                           final_url="u2")
        self.assertEqual(dl.status, 200)
        self.assertEqual(dl.content_type, "image/jpeg")
        self.assertEqual(dl.data, b"\xff\xd8")
        self.assertEqual(dl.final_url, "u2")
        self.assertEqual(ImageDownload().data, b"")


class WorkEntityTests(unittest.TestCase):
    def test_work_id_unique_and_explicit_stable(self):
        meta = full_meta()
        a = work_from_metadata(meta)
        b = work_from_metadata(meta)
        self.assertRegex(a.work_id, r"^[0-9a-f]{32}$")
        self.assertNotEqual(a.work_id, b.work_id)
        c = work_from_metadata(meta, work_id="fixed-id-1")
        self.assertEqual(c.work_id, "fixed-id-1")

    def test_work_from_metadata_maps_fields_and_sources(self):
        meta = full_meta()
        work = work_from_metadata(meta, priority=2)
        self.assertEqual(work.title, "流浪地球")
        self.assertEqual(work.release_date, "2019-02-05")
        self.assertEqual(work.aliases, ["流浪地球：飞跃2020"])
        self.assertEqual(work.number, "T-123")
        self.assertEqual(work.studio, "中国电影股份有限公司")
        self.assertEqual(work.publisher, "中影发行")
        self.assertEqual(work.series, "流浪地球系列")
        self.assertEqual(work.external_ids["tmdb"].external_id, "123")
        self.assertTrue(work.external_ids["tmdb"].is_primary)
        self.assertEqual(work.external_ids["imdb"].external_id, "tt7605074")
        self.assertFalse(work.external_ids["imdb"].is_primary)
        # 字段来源
        self.assertEqual(work.field_sources["title"][0].provider, "tmdb")
        self.assertEqual(work.field_sources["title"][0].priority, 2)
        self.assertEqual(work.field_sources["title"][0].value, "流浪地球")
        self.assertIn("number", work.field_sources)
        self.assertNotIn("episodes_count", work.field_sources)  # 0 值不算有值
        self.assertTrue(work.created_at)

    def test_external_id_primary_from_main_provider_even_without_meta_list(self):
        meta = Metadata(provider="douban", id="1291546", title="霸王别姬")
        work = work_from_metadata(meta)
        self.assertIn("douban", work.external_ids)
        self.assertEqual(work.external_ids["douban"].external_id, "1291546")
        self.assertTrue(work.external_ids["douban"].is_primary)

    def test_metadata_work_roundtrip_preserves_fields(self):
        meta = full_meta()
        work = work_from_metadata(meta, work_id="w1")
        back = work_to_metadata(work)
        for name in (
            "provider", "id", "title", "original_title", "kind", "is_tv", "year", "premiered",
            "plot", "genres", "countries", "languages", "runtime", "rating", "directors",
            "actors", "aka", "tags", "poster_urls", "detail_url", "episodes_count", "extra",
            "number", "studio", "publisher", "series", "image_meta",
        ):
            self.assertEqual(getattr(back, name), getattr(meta, name), name)
        self.assertEqual(back.provider, "tmdb")
        self.assertEqual(back.id, "123")
        self.assertEqual({x["provider"]: x["id"] for x in back.external_ids},
                         {"tmdb": "123", "imdb": "tt7605074"})
        self.assertEqual(len(back.fanart_candidates), 1)
        self.assertEqual(back.fanart_candidates[0].url, "https://img.test/f1.jpg")

    def test_locked_override_wins_and_persists_after_remerge(self):
        meta = full_meta()
        work = work_from_metadata(meta)
        work.overrides["title"] = UserOverride(field="title", value="用户手改标题", locked=True,
                                               note="人工校正")
        work.overrides["plot"] = UserOverride(field="plot", value="未锁定覆盖", locked=False)
        snapshot_title = work.title

        applied = apply_overrides(work)
        self.assertEqual(applied.title, "用户手改标题")
        self.assertEqual(applied.plot, meta.plot, "locked=False 的覆盖不应生效")
        self.assertEqual(work.title, snapshot_title, "apply_overrides 不修改原对象")

        # 幂等：再次应用仍为锁定值
        self.assertEqual(apply_overrides(applied).title, "用户手改标题")
        # 转回 Metadata 时锁定字段生效
        self.assertEqual(work_to_metadata(work).title, "用户手改标题")
        self.assertEqual(work_to_metadata(work).plot, meta.plot)

        # 模拟另一个来源重新合并（值不同）→ 保留用户覆盖记录后重新应用，锁定字段仍是用户值
        other = Work(work_id=work.work_id, title="新来源标题", plot="新来源简介")
        other.overrides = copy.deepcopy(work.overrides)
        merged = apply_overrides(other)
        self.assertEqual(merged.title, "用户手改标题")
        self.assertEqual(merged.plot, "新来源简介", "未锁定字段允许自动更新")

    def test_apply_overrides_unknown_field_is_ignored(self):
        work = Work(work_id="w", title="原标题")
        work.overrides["not_a_field"] = UserOverride(field="not_a_field", value="x", locked=True)
        applied = apply_overrides(work)
        self.assertEqual(applied.title, "原标题")
        self.assertFalse(hasattr(applied, "not_a_field"))

    def test_media_file_entity(self):
        media = MediaFile(path="E:/lib/A/电影/电影.mkv", work_id="w1", size=1000, mtime=1.5,
                          status="active", role="primary", task_id=3)
        self.assertRegex(media.file_id, r"^[0-9a-f]{32}$")
        self.assertEqual(media.path, "E:/lib/A/电影/电影.mkv")
        self.assertEqual(media.work_id, "w1")
        self.assertEqual(media.task_id, 3)
        self.assertNotEqual(MediaFile(path="x").file_id, MediaFile(path="x").file_id)

    def test_entities_basic_constructors(self):
        ext = ExternalId(provider="imdb", external_id="tt1", url="https://imdb.test/tt1", is_primary=False)
        src = FieldSource(field="title", provider="douban", value="标题", priority=1, fetched_at="t")
        ov = UserOverride(field="title", value="覆盖", locked=True, note="n", updated_at="t")
        work = Work(work_id="w", title="标题", external_ids={"imdb": ext},
                    field_sources={"title": [src]}, overrides={"title": ov})
        self.assertEqual(work.external_ids["imdb"].external_id, "tt1")
        self.assertEqual(work.field_sources["title"][0].value, "标题")
        self.assertEqual(work.overrides["title"].value, "覆盖")
        self.assertEqual(work_to_metadata(work).title, "覆盖")


class CacheV2Tests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="mdc_u2_cache_"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))

    def _cache(self, enabled=True):
        return ResultCache(self.root / "cache", ttl_seconds=3600, enabled=enabled)

    def test_v1_cache_entries_are_removed_as_incompatible(self):
        cache = self._cache()
        ns, key = "meta:fake", ["1", "fp"]
        self.assertTrue(cache.set(ns, key, {"title": "旧版本"}))
        path = cache._path(ns, key)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["v"] = 1
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.assertIsNone(cache.get(ns, key))
        self.assertFalse(path.exists(), "旧版本缓存文件应被自动清理")

    def test_cache_filenames_and_fingerprint_do_not_leak_secrets(self):
        secret = "SUPER-SECRET-API-KEY-123456"
        fp = options_fingerprint({"api_key": secret, "language": "zh-CN"})
        self.assertEqual(len(fp), 16)
        self.assertNotIn(secret, fp)
        # 参数变化 → 指纹变化
        self.assertNotEqual(fp, options_fingerprint({"api_key": "other", "language": "zh-CN"}))

        class P:
            key = "fake"
            display_name = "假源"
            supports_direct_url = False

            def __init__(self, options):
                self.options = options
                self.calls = 0

            def search(self, keyword, limit=20):
                self.calls += 1
                return [SearchResult(provider="fake", id="1", title="影片", score=3.0)]

        cache = self._cache()
        p1 = P({"api_key": secret})
        wrapped = wrap_provider(p1, cache)
        wrapped.search("kw")
        wrapped.search("kw")
        self.assertEqual(p1.calls, 1, "相同参数应命中缓存")
        names = [x.name for x in (self.root / "cache").glob("*")]
        self.assertTrue(names)
        for name in names:
            self.assertNotIn(secret, name)
        # 修改 options 后新包装实例不命中旧缓存
        p2 = P({"api_key": "rotated-key"})
        wrap_provider(p2, cache).search("kw")
        self.assertEqual(p2.calls, 1, "options 指纹变化后必须重新请求")

    def test_get_detail_cached_through_fetch_metadata(self):
        class P:
            key = "fake2"
            options = {"api_key": "k"}

            def __init__(self):
                self.calls = 0

            def search(self, keyword, limit=20):
                return []

            def fetch_metadata(self, subject_id):
                self.calls += 1
                return full_meta() if str(subject_id) == "123" else Metadata("fake2", subject_id, "x")

            def download_image(self, url):
                return b"img"

        p = P()
        wrapped = wrap_provider(p, self._cache())
        m1 = wrapped.get_detail("123")
        m2 = wrapped.get_detail("123")
        self.assertEqual(p.calls, 1)
        self.assertEqual(m1.title, "流浪地球")
        self.assertEqual(m2.external_ids, m1.external_ids)
        self.assertEqual(m2.number, "T-123")
        self.assertEqual(m2.image_meta, {"poster": {"width": 1000, "height": 1500}})

    def test_search_cache_keeps_new_search_result_fields(self):
        class P:
            key = "fake3"
            options = {}

            def __init__(self):
                self.calls = 0

            def search(self, keyword, limit=20):
                self.calls += 1
                return [SearchResult(provider="fake3", id="1", title="甲", score=7.5,
                                     provider_display="假三", extra={"rank": 2})]

            def fetch_metadata(self, subject_id):
                return None

            def download_image(self, url):
                return b""

        p = P()
        wrapped = wrap_provider(p, self._cache())
        first = wrapped.search("甲")
        second = wrapped.search("甲")
        self.assertEqual(p.calls, 1)
        self.assertEqual(second[0].score, 7.5)
        self.assertEqual(second[0].provider_display, "假三")
        self.assertEqual(second[0].extra, {"rank": 2})
        self.assertEqual(first[0].title, "甲")


class ConfigV08Tests(unittest.TestCase):
    def test_defaults(self):
        cfg = AppConfig()
        self.assertFalse(cfg.multi.enabled)
        self.assertEqual(cfg.multi.concurrency, 3)
        self.assertEqual(cfg.multi.timeout, 15.0)
        self.assertEqual(cfg.multi.retries, 2)
        self.assertEqual(cfg.multi.auto_threshold, 90.0)
        self.assertEqual(cfg.multi.confirm_threshold, 70.0)
        self.assertEqual(cfg.multi.weights, DEFAULT_MATCH_WEIGHTS)
        self.assertEqual(cfg.backup.keep, 10)
        data = cfg.to_dict()
        self.assertIn("multi", data)
        self.assertIn("backup", data)
        self.assertEqual(data["multi"]["enabled"], False)

    def test_old_config_without_multi_loads_defaults(self):
        old = {
            "provider": "douban",
            "network": {"proxy": "", "interval": 1.2, "timeout": 20.0, "cookie": ""},
            "library": {},
            "cache": {"enabled": True, "ttl_hours": 24},
            "provider_options": {"douban": {}},
            "actor_aliases": {},
        }
        cfg = AppConfig.from_dict(old)
        self.assertEqual(cfg.provider, "douban")
        self.assertFalse(cfg.multi.enabled)
        self.assertEqual(cfg.multi.providers, [])
        self.assertEqual(cfg.multi.weights["number"], 55.0)
        self.assertEqual(cfg.backup.keep, 10)
        self.assertTrue(AppConfig.from_dict(None).multi.enabled is False)

    def test_save_and_load_roundtrip(self):
        root = Path(tempfile.mkdtemp(prefix="mdc_u2_cfg_"))
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        path = root / "config.json"
        cfg = AppConfig(
            provider="douban",
            multi=MultiSourceSettings(
                enabled=True, providers=["douban", "tmdb"], concurrency=5, timeout=12.5,
                retries=1, auto_threshold=88, confirm_threshold=66,
                weights={"number": 50, "title": 20, "release_date": 10, "actors": 10,
                         "studio": 5, "runtime": 5},
            ),
            backup=BackupSettings(keep=7),
        )
        self.assertTrue(cfg.save(path))
        loaded = AppConfig.load(path)
        self.assertTrue(loaded.multi.enabled)
        self.assertEqual(loaded.multi.providers, ["douban", "tmdb"])
        self.assertEqual(loaded.multi.concurrency, 5)
        self.assertEqual(loaded.multi.timeout, 12.5)
        self.assertEqual(loaded.multi.retries, 1)
        self.assertEqual(loaded.multi.auto_threshold, 88.0)
        self.assertEqual(loaded.multi.confirm_threshold, 66.0)
        self.assertEqual(loaded.multi.weights["number"], 50.0)
        self.assertEqual(loaded.multi.weights["title"], 20.0)
        self.assertEqual(loaded.backup.keep, 7)

    def test_normalized_clamps_invalid_values(self):
        m = MultiSourceSettings(
            enabled=True, providers=[" douban ", "douban", "", "tmdb"],
            concurrency=99, timeout=0.1, retries=-3,
            auto_threshold=50, confirm_threshold=80,
            weights={"number": -5, "title": "bad", "runtime": 8},
        ).normalized()
        self.assertEqual(m.providers, ["douban", "tmdb"])
        self.assertEqual(m.concurrency, 8)
        self.assertEqual(m.timeout, 3.0)
        self.assertEqual(m.retries, 0)
        self.assertEqual(m.auto_threshold, 50.0)
        self.assertEqual(m.confirm_threshold, 50.0, "confirm 不得超过 auto")
        self.assertEqual(m.weights["number"], 0.0)
        self.assertEqual(m.weights["title"], 15.0)
        self.assertEqual(m.weights["runtime"], 8.0)
        self.assertEqual(m.weights["studio"], 5.0)

        low = MultiSourceSettings(concurrency=0, timeout=999, retries=99).normalized()
        self.assertEqual(low.concurrency, 1)
        self.assertEqual(low.timeout, 60.0)
        self.assertEqual(low.retries, 5)

        b = BackupSettings(keep="bad").normalized()
        self.assertEqual(b.keep, 10)
        self.assertEqual(BackupSettings(keep=0).normalized().keep, 1)
        self.assertEqual(BackupSettings(keep=999).normalized().keep, 100)
        self.assertEqual(BackupSettings.from_dict({"keep": 3}).keep, 3)
        self.assertEqual(BackupSettings.from_dict("x").keep, 10)


if __name__ == "__main__":
    unittest.main()
