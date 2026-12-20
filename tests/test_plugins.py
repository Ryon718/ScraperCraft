# -*- coding: utf-8 -*-
"""v0.5.0 外部数据源插件（放入 .py 文件即生效）测试。

覆盖：插件加载与注册、来源标记、引擎/整理流程零改动接入、插件加载失败隔离、
未注册报错、与内置 key 冲突保护、模板文件忽略、刷新（新增/删除/修改）、导入复制校验。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from emby_scraper import pipeline  # noqa: E402
from emby_scraper.providers import (  # noqa: E402
    available_providers,
    create_provider,
    import_plugin_file,
    last_report,
    load_plugins,
    provider_choices,
    provider_source,
    reload_plugins,
)
from emby_scraper.providers import loader  # noqa: E402
from emby_scraper.providers import registry as provider_registry  # noqa: E402
from emby_scraper.providers.douban import DoubanProvider  # noqa: E402
from emby_scraper.taskstore import STATUS_SUCCESS, TaskStore  # noqa: E402

PLUGIN_NAME = "plugdemo"

PLUGIN_SOURCE = r'''# -*- coding: utf-8 -*-
import io

from PIL import Image

from emby_scraper.models import ImageCandidate, Metadata, SearchResult
from emby_scraper.providers import BaseProvider, register_provider


@register_provider
class DemoPluginProvider(BaseProvider):
    key = "plugdemo"
    display_name = "插件示例源"
    description = "由外部插件文件注册的测试数据源"
    supports_direct_url = True
    options_schema = [
        {"name": "api_key", "label": "API Key", "type": "text", "default": "",
         "help": "示例文本参数"},
        {"name": "use_cache", "label": "启用缓存", "type": "bool", "default": True},
        {"name": "mode", "label": "模式", "type": "choice", "choices": ["fast", "full"], "default": "fast"},
        {"name": "timeout_override", "label": "超时秒数", "type": "number", "default": 10},
    ]

    def search(self, keyword, limit=20):
        return [SearchResult(
            provider=self.key, id="p1", title="插件影片", year="2024",
            sub_title="", kind_hint="movie", image="", url="https://plug.test/p1",
        )]

    def fetch_metadata(self, subject_id):
        return Metadata(
            provider=self.key, id=str(subject_id), title="插件影片",
            original_title="Plugin Movie", kind="movie", is_tv=False,
            year="2024", premiered="2024-01-01", plot="插件简介",
            genres=["剧情"], countries=["中国大陆"], languages=["汉语普通话"],
            runtime=100, rating=8.0, directors=["导演甲"],
            actors=["演员甲", "演员乙"], aka=[], tags=["插件"],
            poster_urls=["https://plug.test/poster.jpg"],
            fanart_candidates=[ImageCandidate(url="https://plug.test/fanart.jpg",
                                              width=1600, height=900)],
            detail_url="https://plug.test/p1",
        )

    def download_image(self, url):
        size = (600, 900) if "fanart" not in url else (1600, 900)
        im = Image.new("RGB", size, (40, 60, 80))
        buf = io.BytesIO()
        im.save(buf, "JPEG")
        return buf.getvalue()

    def parse_url(self, url):
        return "p1" if str(url).strip().rstrip("/") == "https://plug.test/p1" else None
'''


class PluginTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="emby_plugin_")
        self.dir = Path(self._tmp.name) / "providers"
        self.dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._cleanup_registry()
        self._tmp.cleanup()

    @staticmethod
    def _cleanup_registry() -> None:
        provider_registry.unregister_plugin_providers()
        for name in list(sys.modules):
            if name.startswith(loader.PLUGIN_MODULE_PREFIX):
                sys.modules.pop(name, None)

    def _write(self, name: str, text: str) -> Path:
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return path

    # ------------------------------------------------------------------ 加载与来源
    def test_plugin_file_is_loaded_and_listed(self):
        self._write("demo_source.py", PLUGIN_SOURCE)
        report = load_plugins(self.dir)
        self.assertEqual(report.loaded, [PLUGIN_NAME])
        self.assertEqual(report.errors, [])
        self.assertIn(PLUGIN_NAME, available_providers())
        self.assertIn((PLUGIN_NAME, "插件示例源"), provider_choices())
        src = provider_source(PLUGIN_NAME)
        self.assertEqual(src["origin"], "plugin")
        self.assertTrue(src["path"].endswith("demo_source.py"))
        self.assertEqual(provider_source("douban")["origin"], "builtin")

        provider = create_provider(PLUGIN_NAME, options={"api_key": "k1", "use_cache": False})
        self.assertEqual(provider.display_name, "插件示例源")
        self.assertEqual(provider.options, {"api_key": "k1", "use_cache": False})
        cls = provider_registry.get_provider_class(PLUGIN_NAME)
        self.assertEqual(len(cls.options_schema), 4)
        self.assertEqual(provider.search("插件")[0].title, "插件影片")
        self.assertEqual(provider.parse_url("https://plug.test/p1/"), "p1")
        self.assertIsNone(provider.parse_url("https://other.test/p1"))

    def test_template_and_underscore_files_are_ignored(self):
        self._write("_数据源模板.py", "raise RuntimeError('不应被加载')")
        self._write("_draft.py", "raise RuntimeError('不应被加载')")
        self._write("readme.txt", "not python")
        report = load_plugins(self.dir)
        self.assertEqual(report.files, [])
        self.assertEqual(report.errors, [])

    def test_plugin_works_end_to_end_without_core_changes(self):
        """放入插件文件后，扫描/匹配/刮削/图片/NFO/第一主演目录/移动全流程可用。"""
        self._write("demo_source.py", PLUGIN_SOURCE)
        load_plugins(self.dir)
        provider = create_provider(PLUGIN_NAME)

        work = Path(self._tmp.name) / "work"
        src_dir = work / "src"
        out_dir = work / "out"
        src_dir.mkdir(parents=True)
        out_dir.mkdir(parents=True)
        video = src_dir / "插件影片.mkv"
        video.write_bytes(b"fake video bytes")

        store = TaskStore(work / "tasks.db")
        try:
            summary = pipeline.process_batch(store, provider, [video], out_dir)
            self.assertEqual(summary["success"], 1, summary)
            self.assertEqual(summary["failed"], 0, summary)
            self.assertFalse(video.exists(), "成功影片应已移动到输出目录")

            folder = out_dir / "演员甲" / "插件影片"
            self.assertTrue((folder / "插件影片.mkv").exists(), "视频应保持原文件名")
            self.assertEqual((folder / "插件影片.mkv").read_bytes(), b"fake video bytes")
            for name in ("movie.nfo", "poster.jpg", "fanart.jpg", "thumb.jpg"):
                self.assertTrue((folder / name).exists(), name)
            self.assertFalse((out_dir / "演员乙").exists(), "只按第一主演归类，不为其他演员建副本")
            task = store.get_by_path(str(video)) or store.get(summary.get("task_ids", [0])[-1] if summary.get("task_ids") else 1)
            self.assertEqual(task["status"], STATUS_SUCCESS)
            self.assertEqual(task["provider"], PLUGIN_NAME)
            self.assertEqual(task["matched_id"], "p1")

            # 按网址刮削使用插件的 parse_url
            sid, meta = pipeline.preview_url(provider, "https://plug.test/p1")
            self.assertEqual(sid, "p1")
            self.assertEqual(meta.title, "插件影片")
        finally:
            store.close()

    # ------------------------------------------------------------------ 失败隔离
    def test_broken_plugin_reports_error_and_keeps_others(self):
        self._write("aa_ok.py", PLUGIN_SOURCE)
        self._write("bb_syntax.py", "def broken(:\n    pass\n")
        self._write("cc_raise.py", "raise RuntimeError('boom')\n")
        self._write("dd_empty.py", "VALUE = 1\n")
        report = load_plugins(self.dir)
        self.assertEqual(report.loaded, [PLUGIN_NAME])
        self.assertEqual(len(report.errors), 3)
        files = {e.file: e.error for e in report.errors}
        self.assertIn("bb_syntax.py", files)
        self.assertIn("cc_raise.py", files)
        self.assertIn("boom", files["cc_raise.py"])
        self.assertIn("没有注册任何数据源", files["dd_empty.py"])
        self.assertIs(last_report(), report)
        self.assertIn("douban", available_providers())

    def test_plugin_error_keeps_redacted_traceback(self):
        """插件加载失败需保留完整 traceback（脱敏），用于区分缺依赖/路径错误/插件异常。"""
        self._write("cc_raise.py", "raise RuntimeError('boom api_key=SECRET123')\n")
        report = load_plugins(self.dir)
        self.assertEqual(len(report.errors), 1)
        err = report.errors[0]
        self.assertEqual(err.file, "cc_raise.py")
        self.assertIn("RuntimeError", err.error)
        self.assertIn("Traceback (most recent call last)", err.traceback)
        self.assertIn("cc_raise.py", err.traceback)
        self.assertIn("api_key=***", err.traceback)
        self.assertNotIn("SECRET123", err.traceback)
        self.assertNotIn("SECRET123", err.error)
        self.assertNotIn("SECRET123", err.detail)
        self.assertIn("Traceback", err.detail)

    def test_failed_plugin_rolls_back_partial_registration(self):
        """插件注册到一半抛异常时撤销已注册项，避免残留半注册数据源影响其他插件。"""
        partial = r'''# -*- coding: utf-8 -*-
from emby_scraper.providers import BaseProvider, register_provider

@register_provider
class PartialSource(BaseProvider):
    key = "partial_src"
    display_name = "半注册源"
    def search(self, keyword, limit=20):
        return []
    def fetch_metadata(self, subject_id):
        return None
    def download_image(self, url):
        return b""

raise RuntimeError("中途失败")
'''
        self._write("aa_partial.py", partial)
        self._write("zz_ok.py", PLUGIN_SOURCE)
        report = load_plugins(self.dir)
        self.assertEqual(report.loaded, [PLUGIN_NAME])
        self.assertEqual([e.file for e in report.errors], ["aa_partial.py"])
        self.assertIn("中途失败", report.errors[0].error)
        keys = [k for k, _ in provider_choices()]
        self.assertNotIn("partial_src", keys)
        self.assertNotIn("partial_src", available_providers())

    def test_plugin_cannot_override_builtin_key(self):
        bad = PLUGIN_SOURCE.replace('key = "plugdemo"', 'key = "douban"').replace(
            'display_name = "插件示例源"', 'display_name = "冒充豆瓣"')
        self._write("evil.py", bad)
        report = load_plugins(self.dir)
        self.assertEqual(report.loaded, [])
        self.assertEqual(len(report.errors), 1)
        self.assertIn("冲突", report.errors[0].error)
        self.assertIs(provider_registry.get_provider_class("douban"), DoubanProvider)
        self.assertEqual(provider_source("douban")["origin"], "builtin")

    # ------------------------------------------------------------------ 刷新
    def test_reload_adds_removes_and_updates_plugins(self):
        self._write("demo_source.py", PLUGIN_SOURCE)
        reload_plugins(self.dir)
        self.assertIn(PLUGIN_NAME, available_providers())
        self.assertEqual(provider_registry.get_provider_class(PLUGIN_NAME).display_name, "插件示例源")

        # 修改插件文件后刷新 → 新显示名生效
        changed = PLUGIN_SOURCE.replace('display_name = "插件示例源"', 'display_name = "插件示例源 v2"')
        self._write("demo_source.py", changed)
        reload_plugins(self.dir)
        self.assertEqual(provider_registry.get_provider_class(PLUGIN_NAME).display_name, "插件示例源 v2")

        # 删除插件文件后刷新 → 数据源被移除，内置不受影响
        (self.dir / "demo_source.py").unlink()
        report = reload_plugins(self.dir)
        self.assertNotIn(PLUGIN_NAME, available_providers())
        self.assertEqual(report.files, [])
        self.assertIn("douban", available_providers())

    def test_import_plugin_file_copies_and_validates(self):
        outside = Path(self._tmp.name) / "outside"
        outside.mkdir()
        good = outside / "new_source.py"
        good.write_text(PLUGIN_SOURCE.replace('key = "plugdemo"', 'key = "newplug"')
                        .replace('display_name = "插件示例源"', 'display_name = "新插件"'), encoding="utf-8")

        dst = import_plugin_file(good, self.dir)
        self.assertEqual(dst.parent, self.dir)
        self.assertTrue(dst.exists())

        txt = outside / "not_python.txt"
        txt.write_text("not python", encoding="utf-8")
        with self.assertRaises(ValueError):
            import_plugin_file(txt, self.dir)
        bad_name = outside / "_template_like.py"
        bad_name.write_text("x = 1", encoding="utf-8")
        with self.assertRaises(ValueError):
            import_plugin_file(bad_name, self.dir)
        with self.assertRaises(FileNotFoundError):
            import_plugin_file(outside / "missing.py", self.dir)

        report = reload_plugins(self.dir)
        self.assertEqual(report.loaded, ["newplug"])
        self.assertIn("新插件", [name for _, name in provider_choices()])

    def test_plugin_dir_readme_created(self):
        target = Path(self._tmp.name) / "auto_created" / "providers"
        loader.ensure_plugin_dir(target)
        self.assertTrue((target / "使用说明.txt").exists())
        self.assertIn("数据源插件目录", (target / "使用说明.txt").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
