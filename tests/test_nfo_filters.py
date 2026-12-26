# -*- coding: utf-8 -*-
"""NFO 内容过滤（不写入导演 / 男演员）离线测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from scrapercraft import config, engine, nfo, nfo_filters, organizer
from scrapercraft.models import Metadata
from scrapercraft.providers.base import BaseProvider


class _FakeProvider(BaseProvider):
    key = "fake"
    display_name = "Fake"
    image_role_aliases = {"fanart": "poster", "thumb": "poster"}

    def search(self, keyword, limit=20):
        return []

    def fetch_metadata(self, subject_id):
        return None

    def download_image(self, url, referer=""):
        return b""


def _sample_meta(**overrides):
    extra = {
        "actor_genders": {
            "Olivia Austin": "Female",
            "Cash": "Male",
            "Mick Blue": "male",
            "Dimitri Shadow": "Male",
        },
        "male_actors": ["Cash", "Mick Blue", "Dimitri Shadow"],
    }
    data = dict(
        provider="fake",
        id="SCENE-1",
        title="Sample Scene",
        number="SCENE-1",
        directors=["Greg Lansky"],
        actors=["Olivia Austin", "Cash", "Mick Blue", "Dimitri Shadow"],
        poster_urls=["https://example.test/poster.jpg"],
        extra=extra,
    )
    data.update(overrides)
    return Metadata(**data)


class NfoFilterRulesTest(unittest.TestCase):
    def test_settings_defaults_and_roundtrip(self):
        default = config.LibrarySettings()
        self.assertFalse(default.nfo_filter_directors)
        self.assertFalse(default.nfo_filter_male_actors)
        self.assertEqual(default.nfo_filter_male_names, [])
        lib = config.LibrarySettings.from_dict({
            "nfo_filter_directors": True,
            "nfo_filter_male_actors": True,
            "nfo_filter_male_names": "Cash，Mick Blue; Cash\nMick Blue",
        })
        self.assertTrue(lib.nfo_filter_directors)
        self.assertTrue(lib.nfo_filter_male_actors)
        self.assertEqual(lib.nfo_filter_male_names, ["Cash", "Mick Blue"])
        restored = config.LibrarySettings.from_dict(json.loads(json.dumps(lib.to_dict())))
        self.assertEqual(restored.to_dict(), lib.to_dict())
        old = config.LibrarySettings.from_dict({"lock_nfo": True})
        self.assertFalse(old.nfo_filter_directors)
        self.assertFalse(old.nfo_filter_male_actors)
        self.assertEqual(old.nfo_filter_male_names, [])

    def test_parse_male_names(self):
        self.assertEqual(nfo_filters.parse_male_names(" Cash, mick blue；MICK BLUE、 "),
                         ["Cash", "mick blue"])
        self.assertEqual(nfo_filters.parse_male_names(["A", "a", "B"]), ["A", "B"])
        self.assertEqual(nfo_filters.parse_male_names(None), [])

    def test_filter_disabled_keeps_original_metadata(self):
        meta = _sample_meta()
        out, report = nfo_filters.apply_with_report(meta, None)
        self.assertIs(out, meta)
        self.assertFalse(report["enabled"])
        self.assertEqual(out.actors, meta.actors)
        self.assertEqual(out.directors, meta.directors)

    def test_filter_directors_only(self):
        meta = _sample_meta()
        out, report = nfo_filters.apply_with_report(meta, {"filter_directors": True})
        self.assertEqual(out.directors, [])
        self.assertEqual(out.actors, meta.actors, "只过滤导演时演员不受影响")
        self.assertEqual(report["removed_directors"], ["Greg Lansky"])
        self.assertEqual(report["removed_actors"], [])
        self.assertEqual(meta.directors, ["Greg Lansky"], "不修改传入元数据")

    def test_filter_male_actors_by_gender_evidence(self):
        meta = _sample_meta(extra={
            "actor_genders": {
                "Olivia Austin": "Female", "Cash": "Male01",
                "Mick Blue": "male", "Dimitri Shadow": "Male",
            },
        })
        out, report = nfo_filters.apply_with_report(meta, {"filter_male_actors": True})
        self.assertEqual(out.actors, ["Olivia Austin"])
        self.assertEqual(out.directors, ["Greg Lansky"], "只过滤男演员时导演保留")
        self.assertEqual(report["removed_actors"], ["Cash", "Mick Blue", "Dimitri Shadow"])
        self.assertEqual(meta.actors, ["Olivia Austin", "Cash", "Mick Blue", "Dimitri Shadow"])

    def test_filter_male_actors_supports_parenthesis_alias_and_performers_list(self):
        meta = Metadata(
            provider="fake", id="x", title="t", number="x",
            directors=["Dir A"], actors=["女优甲（别名甲）", "男优乙"],
            extra={"performers": [
                {"name": "男优乙", "extra": {"gender": "Male"}},
                {"name": "女优甲", "extra": {"gender": "Female"}},
            ]},
        )
        out, report = nfo_filters.apply_with_report(meta, {"filter_male_actors": True})
        self.assertEqual(out.actors, ["女优甲（别名甲）"])
        self.assertEqual(report["removed_actors"], ["男优乙"])

    def test_custom_male_names_work_without_gender_evidence(self):
        meta = Metadata(provider="fake", id="x", title="t", number="x",
                        directors=["D"], actors=["Olivia Austin", "Cash", "另一位"])
        out, report = nfo_filters.apply_with_report(
            meta, {"filter_directors": True, "filter_male_actors": True,
                   "male_names": "cash, 另一位"})
        self.assertEqual(out.actors, ["Olivia Austin"])
        self.assertEqual(out.directors, [])
        self.assertEqual(report["removed_actors"], ["Cash", "另一位"])
        self.assertEqual(report["removed_directors"], ["D"])

    def test_filter_manual_fields(self):
        base = _sample_meta()
        fields = {"directors": "Greg Lansky", "actors": "Olivia Austin, Cash, Mick Blue",
                  "title": "Sample"}
        out = nfo_filters.filter_manual_fields(
            fields, base, {"filter_directors": True, "filter_male_actors": True})
        self.assertEqual(out["directors"], "")
        self.assertEqual(out["actors"], "Olivia Austin")
        self.assertEqual(out["title"], "Sample")
        unchanged = nfo_filters.filter_manual_fields(fields, base, None)
        self.assertEqual(unchanged["directors"], "Greg Lansky")


class NfoFilterOutputTest(unittest.TestCase):
    def test_engine_write_library_assets_filters_nfo(self):
        from scrapercraft.engine import write_library_assets

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "movie"
            meta = _sample_meta()
            src = Image.new("RGB", (400, 600), (24, 24, 24))
            with mock.patch("scrapercraft.engine._fetch_poster_source",
                            return_value=(src, "https://example.test/poster.jpg")), \
                 mock.patch("scrapercraft.engine._fetch_landscape_image", return_value=None), \
                 mock.patch("scrapercraft.images.default_cache_dir", return_value=Path(tmp) / "cache"):
                result = write_library_assets(
                    _FakeProvider(), meta, folder,
                    nfo_filter={"filter_directors": True, "filter_male_actors": True},
                )
            self.assertFalse(result.nfo_error)
            parsed = nfo.parse_nfo(folder / "movie.nfo")
            self.assertEqual(parsed["directors"], [])
            self.assertEqual(parsed["actors"], ["Olivia Austin"])

            off_dir = Path(tmp) / "movie_off"
            with mock.patch("scrapercraft.engine._fetch_poster_source",
                            return_value=(src, "https://example.test/poster.jpg")), \
                 mock.patch("scrapercraft.engine._fetch_landscape_image", return_value=None), \
                 mock.patch("scrapercraft.images.default_cache_dir", return_value=Path(tmp) / "cache"):
                write_library_assets(_FakeProvider(), meta, off_dir)
            parsed_off = nfo.parse_nfo(off_dir / "movie.nfo")
            self.assertEqual(parsed_off["directors"], ["Greg Lansky"])
            self.assertEqual(parsed_off["actors"],
                             ["Olivia Austin", "Cash", "Mick Blue", "Dimitri Shadow"])

    def test_manual_nfo_write_applies_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "movie.nfo"
            fields = {"title": "Title", "actors": "Olivia Austin, Cash", "directors": "Greg Lansky"}
            result = nfo.write_manual_nfo(
                path, fields, lockdata=True, backup=False,
                nfo_filter={"filter_directors": True, "filter_male_actors": True,
                            "male_names": "Cash"},
            )
            parsed = nfo.parse_nfo(path)
            self.assertEqual(parsed["directors"], [])
            self.assertEqual(parsed["actors"], ["Olivia Austin"])
            self.assertEqual(result["meta"].actors, ["Olivia Austin"])
            self.assertEqual(result["meta"].directors, [])

    def test_organizer_uses_filtered_actor_for_folder_and_nfo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "SCENE-1.mp4"
            video.write_bytes(b"fake-video")
            meta = _sample_meta(
                actors=["Cash", "Olivia Austin", "Mick Blue"],
                directors=["Greg Lansky"],
            )
            src = Image.new("RGB", (400, 600), (24, 24, 24))
            with mock.patch("scrapercraft.engine._fetch_poster_source",
                            return_value=(src, "https://example.test/poster.jpg")), \
                 mock.patch("scrapercraft.images.default_cache_dir", return_value=root / "cache"):
                outcome = organizer.organize_video(
                    _FakeProvider(), meta, video, root / "out",
                    log=lambda msg: None,
                    nfo_filter={"filter_directors": True, "filter_male_actors": True},
                )
            self.assertTrue(outcome.ok, outcome.reason)
            self.assertEqual(outcome.actor, "Olivia Austin",
                             "男演员不应作为第一主演目录")
            target = Path(outcome.target_dir)
            self.assertIn("Olivia Austin", str(target))
            parsed = nfo.parse_nfo(target / "movie.nfo")
            self.assertEqual(parsed["directors"], [])
            self.assertEqual(parsed["actors"], ["Olivia Austin"])


class NfoFilterPipelineTest(unittest.TestCase):
    def test_pipeline_process_video_forwards_filter(self):
        from scrapercraft import pipeline
        from scrapercraft.models import SearchResult
        from scrapercraft.taskstore import TaskStore

        class SearchProvider(_FakeProvider):
            def __init__(self, meta):
                self.meta = meta

            def search(self, keyword, limit=20):
                return [SearchResult(provider="fake", id=self.meta.id,
                                     title=self.meta.title, url="https://example.test/1",
                                     score=10.0)]

            def fetch_metadata(self, subject_id):
                return self.meta

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "Sample Scene.mp4"
            video.write_bytes(b"fake-video")
            out = root / "out"
            meta = _sample_meta(
                title="Sample Scene",
                actors=["Cash", "Olivia Austin", "Mick Blue"],
                directors=["Greg Lansky"],
            )
            provider = SearchProvider(meta)
            store = TaskStore(str(root / "tasks.db"))
            src = Image.new("RGB", (400, 600), (24, 24, 24))
            try:
                with mock.patch("scrapercraft.engine._fetch_poster_source",
                                return_value=(src, "https://example.test/poster.jpg")), \
                     mock.patch("scrapercraft.engine._fetch_landscape_image", return_value=None), \
                     mock.patch("scrapercraft.images.default_cache_dir", return_value=root / "cache"):
                    res = pipeline.process_video(
                        store, provider, video, out,
                        nfo_filter={"filter_directors": True, "filter_male_actors": True},
                    )
            finally:
                store.close()
            self.assertTrue(res.get("ok"), res.get("error"))
            target = Path(str(res["task"]["output_path"])).parent
            self.assertIn("Olivia Austin", str(target))
            parsed = nfo.parse_nfo(target / "movie.nfo")
            self.assertEqual(parsed["directors"], [])
            self.assertEqual(parsed["actors"], ["Olivia Austin"])


class ProviderGenderEvidenceTest(unittest.TestCase):
    def test_javdb_records_and_excludes_male_markers(self):
        import importlib.util
        root = Path(__file__).resolve().parents[1]
        plugin = root / "dist" / "providers" / "javdb.py"
        spec = importlib.util.spec_from_file_location("javdb_nfo_filter_test", plugin)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        html = """<html><head><title>TEST-001 标题 | JavDB</title></head><body>
        <h2 class="title is-4"><strong>TEST-001 </strong><strong class="current-title">标题</strong></h2>
        <div class="column-video-cover"><img data-original="https://img.test/cover.jpg"></div>
        <nav class="panel movie-panel-info">
          <div class="panel-block"><strong>番號:</strong><span class="value">TEST-001</span></div>
          <div class="panel-block"><strong>導演:</strong><span class="value"><a href="/directors/x">男导演</a></span></div>
          <div class="panel-block"><strong>演員:</strong><span class="value"><a class="actor-female" href="/actors/a">女优甲</a>, <a class="actor-male" href="/actors/b">男优乙</a></span></div>
        </nav></body></html>"""
        provider = module.JavDBProvider(options={})
        provider._get_page = lambda url, referer=None: (html, "https://javdb.com/v/TEST001")
        meta = provider.fetch_metadata("TEST001")
        self.assertEqual(meta.actors, ["女优甲"])
        self.assertEqual(meta.directors, ["男导演"])
        self.assertIn("男优乙", meta.extra.get("male_actors", []))
        self.assertEqual(meta.extra.get("actor_genders", {}).get("男优乙"), "male")
        filtered = nfo_filters.apply_to_metadata(
            meta, {"filter_directors": True, "filter_male_actors": True})
        self.assertEqual(filtered.directors, [])
        self.assertEqual(filtered.actors, ["女优甲"])

    def test_javbus_gender_evidence_from_avatar_and_male_label(self):
        import importlib.util
        root = Path(__file__).resolve().parents[1]
        plugin = root / "dist" / "providers" / "jav.py"
        spec = importlib.util.spec_from_file_location("javbus_nfo_filter_test", plugin)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        html = """<html><body>
        <div id="avatar-waterfall">
          <a class="avatar-box" href="https://www.javbus.com/star/1">
            <div class="photo-frame"><img src="/pics/actress/1_a.jpg" title="女优甲"></div>
            <span>女优甲</span>
          </a>
          <a class="avatar-box" href="https://www.javbus.com/star/2">
            <div class="photo-frame"><img src="/pics/actor/2_a.jpg" title="男优乙"></div>
            <span>男优乙</span>
          </a>
        </div></div>
        <p><span class="header">導演:</span> <a href="/director/9">男导演</a></p>
        </body></html>"""
        provider = module.JavBusProvider(options={})
        genders = provider._extract_actor_genders(html)
        self.assertEqual(genders.get("女优甲"), "female")
        self.assertEqual(genders.get("男优乙"), "male")

    def test_theporndb_extra_exposes_gender_evidence(self):
        import importlib.util
        root = Path(__file__).resolve().parents[1]
        plugin = root / "dist" / "providers" / "theporndb.py"
        spec = importlib.util.spec_from_file_location("theporndb_nfo_filter_test", plugin)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        provider = module.ThePornDBExtProvider(options={"api_token": "test-token"})
        detail = {
            "id": "abc", "title": "Scene", "date": "2026-01-02", "duration": 100,
            "external_id": "scene-1", "sku": None,
            "site": {"name": "Site"},
            "performers": [
                {"name": "Olivia Austin", "extra": {"gender": "Female"}},
                {"name": "Cash", "extra": {"gender": "Male"}},
            ],
        }
        provider._api = lambda path, params=None: ({"data": detail} if path != "performers"
                                                   else {"data": []})
        meta = provider.fetch_metadata("scenes:abc")
        self.assertEqual(meta.actors, ["Olivia Austin"])
        self.assertEqual(meta.directors, [])
        self.assertEqual(meta.extra.get("male_actors"), ["Cash"])
        self.assertEqual(meta.extra.get("actor_genders", {}).get("Cash"), "Male")


if __name__ == "__main__":
    unittest.main()
