# -*- coding: utf-8 -*-
"""影片属性识别与 Poster 自动水印验收测试（增量功能）。"""

from __future__ import annotations

import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from scrapercraft import engine, pipeline
from scrapercraft.images import load_image_file, save_jpeg, watermark_original_path
from scrapercraft.models import Metadata
from scrapercraft.providers.base import BaseProvider
from scrapercraft.taskstore import TaskStore
from scrapercraft.video_attributes import (
    attributes_for_video,
    detect_filename_attributes,
    get_attributes,
    persist_attributes,
    strip_attribute_markers,
)

ROOT = Path(__file__).resolve().parents[1]


class FakeProvider(BaseProvider):
    key = "fake"
    display_name = "Fake"
    image_role_aliases = {"fanart": "poster", "thumb": "poster"}

    def search(self, keyword, limit=20):
        return []

    def fetch_metadata(self, subject_id):
        return Metadata(provider=self.key, id=str(subject_id), title="测试影片",
                        poster_urls=["http://example.invalid/poster.jpg"])

    def download_image(self, url, referer=""):
        return b""


def make_pattern(path, width=300, height=450):
    image = Image.new("RGB", (width, height), (20, 60, 140))
    for x in range(width):
        for y in range(height):
            if x > width // 2 and y > height // 2:
                image.putpixel((x, y), (240, 200, 40))
    from scrapercraft.images import save_jpeg
    save_jpeg(image, path, quality=92)
    return load_image_file(path)


def count_diff(a, b):
    return sum(1 for p, q in zip(a.getdata(), b.getdata()) if p != q)


class AttributeRecognitionTests(unittest.TestCase):
    def test_acceptance_samples(self):
        samples = [
            ("SNOS-469.restored.mp4", None, True, False, "none"),
            ("ABP-123-U.mp4", None, True, False, "none"),
            ("ABP-123-破解.mp4", None, True, False, "none"),
            ("ABP-123-无码破解.mp4", None, True, False, "none"),
            ("ABP-123-C.mp4", None, False, True, "filename"),
            ("ABP-123-中文字幕.mp4", None, False, True, "filename"),
            ("ABP-123-中字.mp4", None, False, True, "filename"),
            ("ABP-123-UC.mp4", None, True, True, "filename"),
            ("ABP-123.mp4", ".srt", False, True, "sidecar"),
            ("ABP-123.mp4", ".ass", False, True, "sidecar"),
            ("ABP-123.mp4", ".idx", False, False, "none"),
            ("ABP-123.mp4", None, False, False, "none"),
        ]
        for name, sub_ext, cracked, subtitle, source in samples:
            with self.subTest(name=name, sub_ext=sub_ext):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    video = root / name
                    video.write_bytes(b"video")
                    if sub_ext:
                        (root / ("ABP-123" + sub_ext)).write_text("x", encoding="utf-8")
                    attrs = attributes_for_video(video)
                    self.assertEqual(attrs.is_cracked, cracked)
                    self.assertEqual(attrs.has_chinese_subtitle, subtitle)
                    self.assertEqual(attrs.subtitle_source, source)
                    expected_labels = []
                    if subtitle:
                        expected_labels.append("中文字幕")
                    if cracked:
                        expected_labels.append("破解")
                    self.assertEqual(attrs.watermark_labels, expected_labels)

    def test_idx_with_sub_is_valid_and_foreign_subtitle_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "ABP-123.mp4"
            video.write_bytes(b"video")
            (root / "ABP-123.idx").write_text("x", encoding="utf-8")
            self.assertFalse(attributes_for_video(video).has_chinese_subtitle)
            (root / "ABP-123.sub").write_text("x", encoding="utf-8")
            self.assertTrue(attributes_for_video(video).has_chinese_subtitle)
            (root / "ABP-999.srt").write_text("x", encoding="utf-8")
            other = root / "ABP-777.mp4"
            other.write_bytes(b"video")
            self.assertFalse(attributes_for_video(other).has_chinese_subtitle)

    def test_combo_and_case_insensitive_and_both_sources(self):
        cracked, subtitle, markers = detect_filename_attributes("abp-123-uc")
        self.assertTrue(cracked and subtitle)
        self.assertEqual(markers, ["uc"])
        self.assertEqual(strip_attribute_markers("FC2-PPV-1234567-U"), "FC2-PPV-1234567 ")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "ABP-123-C.mp4"
            video.write_bytes(b"video")
            (root / "ABP-123-C.srt").write_text("x", encoding="utf-8")
            attrs = attributes_for_video(video)
            self.assertEqual(attrs.subtitle_source, "both")
            self.assertTrue(attrs.has_chinese_subtitle)

    def test_number_and_keyword_cleanup(self):
        cases = {
            "SNOS-469.restored": "SNOS-469",
            "ABP-123-U": "ABP-123",
            "ABP-123-破解": "ABP-123",
            "ABP-123-无码破解": "ABP-123",
            "ABP-123-C": "ABP-123",
            "ABP-123-中文字幕": "ABP-123",
            "ABP-123-中字": "ABP-123",
            "ABP-123-UC": "ABP-123",
            "SSIS-00123-中文字幕": "SSIS-00123",
            "FC2-PPV-1234567-U": "FC2-PPV-1234567",
        }
        for stem, code in cases.items():
            with self.subTest(stem=stem):
                attrs = attributes_for_video(Path(stem + ".mp4"))
                self.assertEqual(attrs.number, code)
                self.assertEqual(attrs.search_keyword, code)

    def test_javbus_search_uses_clean_number(self):
        jav_path = ROOT / "dist" / "providers" / "jav.py"
        if not jav_path.is_file():
            self.skipTest("外置 JavBus 插件不存在")
        spec = importlib.util.spec_from_file_location("javbus_acceptance", jav_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        provider = module.JavBusProvider()
        seen = []
        with mock.patch.object(provider, "search", side_effect=lambda kw, limit=20: seen.append(kw) or []):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                video = root / "SNOS-469.restored.mp4"
                video.write_bytes(b"video")
                store = TaskStore(root / "tasks.db")
                try:
                    prepared = pipeline.prepare_task(store, video, "javbus")
                    pipeline.process_video(store, provider, video, root / "out")
                    self.assertEqual(prepared.task["code"], "SNOS-469")
                    self.assertEqual(prepared.task["query"], "SNOS-469")
                    self.assertEqual(seen, ["SNOS-469"])
                finally:
                    store.close()


class PosterWatermarkTests(unittest.TestCase):
    def _write_assets(self, directory, labels, source_image):
        provider = FakeProvider()
        meta = Metadata(provider="fake", id="1", title="测试影片",
                        poster_urls=["http://example.invalid/poster.jpg"])
        with mock.patch.object(engine, "_fetch_first_image_with_url",
                               return_value=(source_image.copy(),
                                             "http://example.invalid/poster.jpg")):
            return engine.write_library_assets(
                provider, meta, directory, watermark_labels=labels, log=lambda msg: None)

    def test_labels_only_on_final_poster(self):
        for labels, expect_mark in ((["破解"], True), (["中文字幕"], True),
                                    (["中文字幕", "破解"], True), ([], False)):
            with self.subTest(labels=labels):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    source = make_pattern(root / "source.jpg")
                    clean_dir = root / "clean"
                    marked_dir = root / "marked"
                    clean_dir.mkdir()
                    marked_dir.mkdir()
                    with mock.patch("scrapercraft.images.default_cache_dir",
                                    return_value=root / "cache"):
                        self._write_assets(clean_dir, [], source)
                        result = self._write_assets(marked_dir, labels, source)
                    baseline = load_image_file(clean_dir / "poster.jpg")
                    poster = load_image_file(marked_dir / "poster.jpg")
                    fanart = load_image_file(marked_dir / "fanart.jpg")
                    thumb = load_image_file(marked_dir / "thumb.jpg")
                    self.assertTrue(result.poster_ok)
                    self.assertEqual(poster.size, source.size)
                    self.assertEqual(count_diff(fanart, baseline), 0, "fanart 不应有水印")
                    self.assertEqual(count_diff(thumb, baseline), 0, "thumb 不应有水印")
                    diff = count_diff(poster, baseline)
                    if expect_mark:
                        self.assertGreater(diff, 100)
                    else:
                        self.assertEqual(diff, 0)

    def test_repeat_scrape_no_double_watermark_and_clean_master_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_pattern(root / "source.jpg")
            clean_dir = root / "clean"
            clean_dir.mkdir()
            with mock.patch("scrapercraft.images.default_cache_dir", return_value=root / "cache"):
                self._write_assets(clean_dir, [], source)
                self._write_assets(root, ["中文字幕", "破解"], source)
                first = (root / "poster.jpg").read_bytes()
                self._write_assets(root, ["中文字幕", "破解"], source)
                second = (root / "poster.jpg").read_bytes()
            self.assertEqual(first, second, "重复刮削不应叠加水印")
            master = watermark_original_path(root / "poster.jpg", root / "cache")
            self.assertTrue(master.is_file())
            self.assertEqual(count_diff(load_image_file(master),
                                        load_image_file(clean_dir / "poster.jpg")), 0,
                             "干净底图应可重新生成无水印 Poster")


    def test_existing_poster_not_modified_when_overwrite_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = make_pattern(root / "source.jpg")
            poster = root / "poster.jpg"
            save_jpeg(source, poster)
            before = poster.read_bytes()
            provider = FakeProvider()
            meta = Metadata(provider="fake", id="1", title="测试影片",
                            poster_urls=["http://example.invalid/poster.jpg"])
            with mock.patch.object(engine, "_fetch_first_image", return_value=None):
                engine.write_assets(provider, meta, root, overwrite=False,
                                    watermark_labels=["破解"], log=lambda msg: None)
            self.assertEqual(poster.read_bytes(), before,
                             "保留已有海报时不应叠加水印")


class DatabaseCompatibilityTests(unittest.TestCase):
    def test_old_database_opens_and_attributes_persist(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "tasks.db"
            store = TaskStore(db_path)
            try:
                self.assertEqual(store.schema_version(), 4, "不应升级既有 schema 版本")
                store.execute(
                    "INSERT INTO tasks (video_path, created_at, updated_at) VALUES (?,?,?)",
                    (str(root / "old.mp4"), "2026-01-01 00:00:00", "2026-01-01 00:00:00"))
                attrs = attributes_for_video(root / "ABP-123-UC.mp4")
                self.assertTrue(persist_attributes(store, attrs, 1, str(root / "ABP-123-UC.mp4")))
                saved = get_attributes(store, video_path=str(root / "ABP-123-UC.mp4"))
                self.assertEqual(saved["watermark_labels"], ["中文字幕", "破解"])
                self.assertTrue(saved["is_cracked"])
                self.assertTrue(saved["has_chinese_subtitle"])
            finally:
                store.close()
            conn = sqlite3.connect(str(db_path))
            try:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 4)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM video_attributes").fetchone()[0], 1)
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
