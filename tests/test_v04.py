# -*- coding: utf-8 -*-
"""ScraperCraft v0.4.0 新功能单元测试（离线，使用假数据源）。"""

from __future__ import annotations

import io
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft import engine, organizer, pipeline  # noqa: E402
from scrapercraft.config import AppConfig, LibrarySettings, NetworkSettings  # noqa: E402
from scrapercraft.errors import (  # noqa: E402
    NetworkError,
    ParseError,
    ProviderError,
    UnsupportedUrlError,
)
from scrapercraft.matching import auto_pick  # noqa: E402
from scrapercraft.models import ImageCandidate, Metadata, SearchResult  # noqa: E402
from scrapercraft.organizer import (  # noqa: E402
    actor_folder_name,
    movie_folder_name,
    organize_video,
)
from scrapercraft.pipeline import (  # noqa: E402
    classify_error,
    prepare_task,
    preview_url,
    process_batch,
    process_task_ids,
    process_video,
    retry_task,
    scan_videos,
    scrape_candidate,
    scrape_url,
)
from scrapercraft.providers.base import BaseProvider  # noqa: E402
from scrapercraft.providers.douban import DoubanProvider  # noqa: E402
from scrapercraft.taskstore import (  # noqa: E402
    FAIL_AMBIGUOUS,
    FAIL_CONFLICT,
    FAIL_IMAGE,
    FAIL_MOVE,
    FAIL_NETWORK,
    FAIL_NO_CODE,
    FAIL_NO_RESULT,
    FAIL_NFO,
    FAIL_PARSE,
    FAIL_UNSUPPORTED_URL,
    STATUS_CONFIRM,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_SEARCHING,
    STATUS_SUCCESS,
    STATUS_UNMATCHED,
    TaskStore,
)

POSTER_URL = "https://img.example.test/poster.jpg"
FANART_URL = "https://img.example.test/fanart.jpg"


def make_jpeg(width: int = 600, height: int = 900, seed: int = 0) -> bytes:
    im = Image.effect_noise((width, height), 64 + seed).convert("RGB")
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def make_meta(title: str = "影片标题", actors=("演员A", "演员B"), mid: str = "1",
              fanart: bool = True, **kwargs) -> Metadata:
    return Metadata(
        provider=kwargs.pop("provider", "fake"),
        id=str(mid),
        title=title,
        original_title=kwargs.pop("original_title", title),
        kind="movie",
        is_tv=False,
        year="2024",
        premiered="2024-05-01",
        plot="剧情简介",
        genres=["剧情"],
        countries=["中国大陆"],
        languages=["汉语普通话"],
        runtime=110,
        rating=7.8,
        directors=["导演甲"],
        actors=list(actors),
        tags=["示例"],
        poster_urls=[POSTER_URL],
        fanart_candidates=(
            [ImageCandidate(url=FANART_URL, width=1600, height=900)] if fanart else []
        ),
        detail_url="https://fake.example.test/subject/%s" % mid,
        **kwargs,
    )


def sr(sid: str = "1", title: str = "影片标题", sub: str = "", year: str = "2024",
       provider: str = "fake") -> SearchResult:
    return SearchResult(
        provider=provider, id=str(sid), title=title, year=year,
        sub_title=sub, kind_hint="movie",
        url="https://fake.example.test/subject/%s" % sid,
    )


class FakeProvider(BaseProvider):
    """离线假数据源：仅用于测试核心流水线，不访问任何网站。"""

    key = "fake"
    display_name = "测试数据源"
    description = "离线测试用"
    supports_direct_url = True

    def __init__(self, search_map=None, meta_map=None, fail_image: bool = False,
                 search_error=None, meta_error=None):
        super().__init__(NetworkSettings(interval=0.3))
        self.search_map = dict(search_map or {})
        self.meta_map = dict(meta_map or {})
        self.fail_image = fail_image
        self.search_error = search_error
        self.meta_error = meta_error
        self.search_calls = []
        self.image_calls = []

    def search(self, keyword, limit=20):
        self.search_calls.append(keyword)
        if self.search_error is not None:
            raise self.search_error
        value = self.search_map.get(keyword, [])
        if isinstance(value, Exception):
            raise value
        return list(value)

    def fetch_metadata(self, subject_id):
        if self.meta_error is not None:
            raise self.meta_error
        value = self.meta_map.get(str(subject_id))
        if isinstance(value, Exception):
            raise value
        if value is None:
            raise ProviderError("未找到条目：%s" % subject_id)
        return value

    def download_image(self, url):
        self.image_calls.append(url)
        if self.fail_image:
            raise ProviderError("图片下载失败（模拟）")
        if "poster" in url:
            return make_jpeg(600, 900)
        return make_jpeg(1600, 900, seed=5)

    def parse_url(self, url):
        m = re.match(r"^fake://([A-Za-z0-9_-]+)$", (url or "").strip())
        return m.group(1) if m else None


class DummyNoUrlProvider(FakeProvider):
    key = "nourl"
    display_name = "无网址数据源"
    supports_direct_url = False

    def parse_url(self, url):
        return "should-not-be-used"


class V04Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="v04_test_")
        self.root = Path(self._tmp.name)
        self.src = self.root / "src"
        self.out = self.root / "out"
        self.src.mkdir()
        self.out.mkdir()
        self.store = TaskStore(self.root / "tasks.db")

    def tearDown(self) -> None:
        try:
            self.store.close()
        except Exception:  # noqa: BLE001
            pass
        self._tmp.cleanup()

    def mkvideo(self, rel: str, content: bytes = b"video-bytes", root: Path = None) -> Path:
        path = (root or self.src) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def library_files(self, directory: Path):
        return sorted(p.name for p in directory.iterdir())


# =========================================================================== 目录结构 / 演员分类
class LayoutTests(V04Base):
    def test_first_actor_rule_and_unknown_actor(self):
        self.assertEqual(actor_folder_name(make_meta(actors=["演员A", "演员B", "演员C"])), "演员A")
        self.assertEqual(actor_folder_name(make_meta(actors=[])), "未知演员")
        self.assertEqual(actor_folder_name(make_meta(actors=["", "  ", "演员B"])), "演员B")
        self.assertEqual(actor_folder_name(make_meta(actors=["  演员甲  "])), "演员甲")
        # 演员目录名清理 Windows 非法字符 / 保留名
        cleaned = actor_folder_name(make_meta(actors=['A/B:C*D?E"F<G>H|I']))
        self.assertNotRegex(cleaned, r'[<>:"/\\|?*]')
        self.assertEqual(actor_folder_name(make_meta(actors=["CON"])), "_CON")
        self.assertEqual(actor_folder_name(make_meta(actors=[".."])), "未知演员")

    def test_movie_folder_falls_back_to_title_without_number(self):
        video = Path("ABC-123 原始文件名.mp4")
        self.assertEqual(movie_folder_name(make_meta(title="影片标题"), video), "影片标题")
        self.assertEqual(movie_folder_name(make_meta(title="A/B:C*D?E"), video), "A B C D E")
        self.assertEqual(movie_folder_name(make_meta(title="", original_title="原始标题"), video), "原始标题")
        self.assertEqual(movie_folder_name(make_meta(title="", original_title=""), video), "ABC-123 原始文件名")
        self.assertLessEqual(len(movie_folder_name(make_meta(title="长" * 300), video)), 80)

    def test_movie_folder_uses_number_and_first_actor(self):
        video = Path("XYZ-999.mp4")
        self.assertEqual(
            movie_folder_name(make_meta(title="片名", number="XYZ-999", actors=["演员A", "演员B"])),
            "XYZ-999 演员A",
        )
        self.assertEqual(
            movie_folder_name(make_meta(title="片名", number="XYZ-999", actors=[])), "XYZ-999",
        )
        self.assertEqual(
            movie_folder_name(make_meta(title="片名", number="XYZ-999", actors=["旧名"]),
                              actor_aliases={"旧名": "新名"}),
            "XYZ-999 新名",
        )
        cleaned = movie_folder_name(make_meta(title="片名", number="A/B", actors=["C:D"]))
        self.assertNotRegex(cleaned, r'[<>:"/\\|?*]')

    def test_organize_uses_number_actor_folder_with_alias(self):
        video = self.mkvideo("XYZ-999.mp4", b"real-video-data")
        meta = make_meta(title="片名", number="XYZ-999", actors=["旧名", "演员B"], mid="101")
        outcome = organize_video(FakeProvider(), meta, video, self.out,
                                 actor_aliases={"旧名": "新名"})
        self.assertTrue(outcome.ok, outcome.detail)
        target = self.out / "新名" / "XYZ-999 新名"
        self.assertEqual(outcome.actor, "新名")
        self.assertEqual(outcome.movie_title, "XYZ-999 新名")
        self.assertEqual(outcome.target_dir, target)
        self.assertTrue((target / "XYZ-999.mp4").is_file())
        self.assertTrue((target / "movie.nfo").is_file())
        self.assertFalse((self.out / "旧名").exists())

    def test_organize_success_structure_and_no_duplicates(self):
        video = self.mkvideo("ABC-123.mp4", b"real-video-data")
        provider = FakeProvider()
        meta = make_meta(title="影片标题", actors=["演员A", "演员B"], mid="100")

        outcome = organize_video(provider, meta, video, self.out)

        self.assertTrue(outcome.ok, outcome.detail)
        target = self.out / "演员A" / "影片标题"
        self.assertEqual(outcome.target_dir, target)
        self.assertEqual(
            self.library_files(target),
            sorted(["ABC-123.mp4", "movie.nfo", "poster.jpg", "fanart.jpg", "thumb.jpg"]),
        )
        # 视频保留原始文件名与原始字节
        self.assertEqual((target / "ABC-123.mp4").read_bytes(), b"real-video-data")
        self.assertFalse(video.exists(), "源视频应已移动")
        # 只归入第一主演，不为其他演员创建副本
        self.assertFalse((self.out / "演员B").exists())
        all_videos = [p for p in self.out.rglob("*") if p.suffix == ".mp4"]
        self.assertEqual(len(all_videos), 1)
        # NFO 与图片校验
        import xml.etree.ElementTree as ET
        root = ET.parse(target / "movie.nfo").getroot()
        self.assertEqual(root.tag, "movie")
        self.assertEqual(root.findtext("title"), "影片标题")
        self.assertEqual(root.find("actor").findtext("name"), "演员A")
        with Image.open(target / "poster.jpg") as im:
            self.assertEqual(im.size, (600, 900))
        with Image.open(target / "fanart.jpg") as im:
            self.assertEqual(im.size, (1600, 900))
        with Image.open(target / "thumb.jpg") as im:
            self.assertLessEqual(im.size[0], 400)

    def test_organize_unknown_actor_goes_to_unknown_folder(self):
        video = self.mkvideo("NOACTOR.mp4", b"v")
        provider = FakeProvider()
        outcome = organize_video(provider, make_meta(title="无演员影片", actors=[]), video, self.out)
        self.assertTrue(outcome.ok, outcome.detail)
        self.assertEqual(outcome.actor, "未知演员")
        self.assertTrue((self.out / "未知演员" / "无演员影片" / "NOACTOR.mp4").exists())

    def test_move_failure_keeps_source_and_cleans_target(self):
        video = self.mkvideo("MOVE-FAIL.mp4", b"keep-me")
        provider = FakeProvider()
        with mock.patch("scrapercraft.organizer._move_file", side_effect=OSError("磁盘错误")):
            outcome = organize_video(provider, make_meta(title="移动失败影片"), video, self.out)
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.reason, FAIL_MOVE)
        self.assertIn("源文件已保留", outcome.detail)
        self.assertEqual(video.read_bytes(), b"keep-me")
        self.assertFalse((self.out / "演员A").exists(), "失败后不应留下目标目录")

    def test_verify_failure_rolls_back_video(self):
        video = self.mkvideo("VERIFY-FAIL.mp4", b"rollback-data")
        provider = FakeProvider()
        with mock.patch("scrapercraft.organizer._verify_target", return_value=["目标视频大小不一致"]):
            outcome = organize_video(provider, make_meta(title="校验失败影片"), video, self.out)
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.reason, FAIL_MOVE)
        self.assertTrue(outcome.rollback)
        self.assertTrue(video.exists(), "校验失败应回滚源文件")
        self.assertEqual(video.read_bytes(), b"rollback-data")
        self.assertFalse((self.out / "演员A").exists())

    def test_target_conflict_stops_without_overwrite(self):
        video = self.mkvideo("ABC-123.mp4", b"new-source")
        target = self.out / "演员A" / "影片标题"
        target.mkdir(parents=True)
        (target / "ABC-123.mp4").write_bytes(b"existing-movie")
        (target / "keep.txt").write_text("do not touch", encoding="utf-8")
        provider = FakeProvider()

        outcome = organize_video(provider, make_meta(title="影片标题"), video, self.out)

        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.reason, FAIL_CONFLICT)
        self.assertEqual((target / "ABC-123.mp4").read_bytes(), b"existing-movie")
        self.assertEqual((target / "keep.txt").read_text(encoding="utf-8"), "do not touch")
        self.assertEqual(self.library_files(target), ["ABC-123.mp4", "keep.txt"])
        self.assertTrue(video.exists(), "冲突时源文件不得移动")
        self.assertEqual(video.read_bytes(), b"new-source")
        self.assertEqual(provider.image_calls, [], "冲突预检应发生在下载之前")

    def test_image_failure_marks_failure_and_keeps_source(self):
        video = self.mkvideo("IMG-FAIL.mp4", b"v")
        provider = FakeProvider(fail_image=True)
        outcome = organize_video(provider, make_meta(title="图片失败影片"), video, self.out)
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.reason, FAIL_IMAGE)
        self.assertIn("poster.jpg", outcome.detail)
        self.assertTrue(video.exists())
        self.assertFalse((self.out / "演员A").exists())

    def test_missing_fanart_is_not_silently_treated_as_success(self):
        video = self.mkvideo("NO-FANART.mp4", b"v")
        provider = FakeProvider()
        outcome = organize_video(provider, make_meta(title="缺背景图", fanart=False), video, self.out)
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.reason, FAIL_IMAGE)
        self.assertIn("fanart.jpg", outcome.detail)
        self.assertTrue(video.exists())

    def test_nfo_failure_marks_failure(self):
        video = self.mkvideo("NFO-FAIL.mp4", b"v")
        provider = FakeProvider()
        with mock.patch("scrapercraft.engine.write_nfo", side_effect=OSError("磁盘已满")):
            outcome = organize_video(provider, make_meta(title="NFO 失败影片"), video, self.out)
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.reason, FAIL_NFO)
        self.assertTrue(video.exists())
        self.assertFalse((self.out / "演员A").exists())


# =========================================================================== 匹配规则
class MatchingTests(unittest.TestCase):
    def test_exact_title_single(self):
        items = [sr("1", "流浪地球2"), sr("2", "流浪地球")]
        self.assertEqual(auto_pick("流浪地球2", items).id, "1")

    def test_multiple_exact_is_ambiguous(self):
        items = [sr("1", "流浪地球"), sr("2", "流浪地球")]
        self.assertIsNone(auto_pick("流浪地球", items))

    def test_code_unique_hit(self):
        items = [sr("1", "其他片名", "ABC-123"), sr("2", "另一片名")]
        self.assertEqual(auto_pick("中文标题", items, code="ABC-123").id, "1")

    def test_single_similar_result(self):
        items = [sr("1", "流浪地球2：飞向太空")]
        self.assertEqual(auto_pick("流浪地球2", items).id, "1")

    def test_single_unrelated_is_not_auto(self):
        items = [sr("1", "完全无关的影片")]
        self.assertIsNone(auto_pick("流浪地球2", items))

    def test_punctuation_and_fullwidth_normalized(self):
        items = [sr("1", "Spider-Man: No Way Home")]
        self.assertEqual(auto_pick("spider man no way home", items).id, "1")
        self.assertEqual(auto_pick("Ｓｐｉｄｅｒ－Ｍａｎ", [sr("2", "Spider Man")]).id, "2")

    def test_empty_results(self):
        self.assertIsNone(auto_pick("流浪地球", []))


# =========================================================================== 扫描
class ScanTests(V04Base):
    def test_multi_source_exclude_recursive_and_formats(self):
        src2 = self.root / "src2"
        src2.mkdir()
        exts = ["mkv", "mp4", "avi", "wmv", "mov", "ts", "m4v", "strm"]
        for i, ext in enumerate(exts):
            self.mkvideo("top_%d.%s" % (i, ext))
        self.mkvideo("sub/繁花.S01E01.mp4")
        self.mkvideo("sub/note.txt")
        self.mkvideo("excluded_dir/不应扫描.mkv")
        self.mkvideo(".hidden/隐藏目录.mkv")
        self.mkvideo(".hidden_file.mp4")
        self.mkvideo("._dot.mkv")
        self.mkvideo("第二来源/影片.mov", root=src2)

        found = scan_videos([self.src, src2], exclude_dirs=[str(self.src / "excluded_dir")])
        names = {p.name for p in found}
        for i, ext in enumerate(exts):
            self.assertIn("top_%d.%s" % (i, ext), names)
        self.assertIn("繁花.S01E01.mp4", names)
        self.assertIn("影片.mov", names)
        self.assertNotIn("note.txt", names)
        self.assertNotIn("不应扫描.mkv", names)
        self.assertNotIn("隐藏目录.mkv", names)
        self.assertNotIn(".hidden_file.mp4", names)
        self.assertNotIn("._dot.mkv", names)
        self.assertEqual(len(found), len(set(found)))

        # 非递归：只扫描每个源目录顶层
        flat = scan_videos([self.src, src2], exclude_dirs=[str(self.src / "excluded_dir")], recursive=False)
        flat_names = {p.name for p in flat}
        self.assertNotIn("繁花.S01E01.mp4", flat_names)
        self.assertNotIn("影片.mov", flat_names)
        self.assertIn("top_0.mkv", flat_names)

        # 纯目录名排除任意层级的同名目录
        named = scan_videos([self.src], exclude_dirs=["excluded_dir", "sub"])
        self.assertFalse(any(p.name in ("不应扫描.mkv", "繁花.S01E01.mp4") for p in named))

        # 输出目录位于源目录内部时自动排除，避免把已整理影片再次扫描
        nested_out = self.src / "输出库"
        inside = self.mkvideo("out_inside.mkv", root=nested_out)
        videos = pipeline.collect_videos([self.src], output_dir=str(nested_out))
        self.assertNotIn(inside, videos)

    def test_duplicate_sources_deduplicated(self):
        self.mkvideo("A.mkv")
        found = scan_videos([self.src, self.src])
        self.assertEqual(len(found), 1)

    def test_explicit_source_inside_output_dir_is_still_scanned(self):
        # 输出目录为父目录、显式源目录是其下的 failed 子目录：不得把整个输出目录当排除项导致漏扫
        failed = self.out / "failed"
        failed.mkdir(parents=True)
        mp4 = self.mkvideo("待刮削影片.mp4", root=failed)
        strm = self.mkvideo("网盘影片.strm", root=failed)
        ignored = self.mkvideo("说明.txt", root=failed)
        organized = self.mkvideo("已整理影片.mp4", root=self.out / "演员" / "影片")
        self.assertTrue(mp4.is_file() and strm.is_file() and ignored.is_file()
                        and organized.is_file())

        found = pipeline.collect_videos([str(failed)], output_dir=str(self.out))
        names = {p.name for p in found}
        self.assertEqual(names, {"待刮削影片.mp4", "网盘影片.strm"},
                         "显式子目录源内的视频（含 .strm）应被扫描，且不扫输出库其他文件")
        # 用户显式排除规则仍然生效
        excluded = pipeline.collect_videos(
            [str(failed)], exclude_dirs=[str(failed / "待刮削影片.mp4")],
            output_dir=str(self.out))
        self.assertEqual({p.name for p in excluded}, {"网盘影片.strm"})
        # 源目录等于输出目录（原地整理）：不能把整个源目录排除；应扫描全部视频（含 .strm），
        # 已整理影片交由后续任务库记录 / 已有 NFO 判断跳过。
        found_same = pipeline.collect_videos([str(self.out)], output_dir=str(self.out))
        self.assertEqual({p.name for p in found_same},
                         {"待刮削影片.mp4", "网盘影片.strm", "已整理影片.mp4"})
        # 源目录等于输出目录时，用户显式排除规则仍然生效
        excluded_same = pipeline.collect_videos(
            [str(self.out)], exclude_dirs=[str(self.out / "演员")],
            output_dir=str(self.out))
        self.assertEqual({p.name for p in excluded_same}, {"待刮削影片.mp4", "网盘影片.strm"})

    def test_source_equal_output_scan_and_nfo_skip(self):
        # 原地整理场景：源目录=输出目录，扫描阶段必须看到全部视频；已整理影片由 NFO 跳过
        root = self.root / "inplace"
        root.mkdir()
        pending = self.mkvideo("待处理.mkv", root=root)
        organized_dir = root / "演员" / "已整理"
        organized = self.mkvideo("已整理.mkv", root=organized_dir)
        (organized_dir / "movie.nfo").write_text(
            "<movie><title>已整理</title></movie>", encoding="utf-8")

        found = pipeline.collect_videos([str(root)], output_dir=str(root))
        self.assertEqual({p.name for p in found}, {"待处理.mkv", "已整理.mkv"})

        prep_pending = pipeline.prepare_task(self.store, pending, "fake", skip_if_nfo=True)
        self.assertEqual(prep_pending.action, "process")
        prep_organized = pipeline.prepare_task(self.store, organized, "fake", skip_if_nfo=True)
        self.assertEqual(prep_organized.action, "skip_manual")
        self.assertIn("已存在 NFO", prep_organized.task.get("stage") or "")


# =========================================================================== 流水线：多部批量
class PipelineBatchTests(V04Base):
    def _catalog(self):
        return {
            "流浪地球2": [sr("1", "流浪地球2"), sr("9", "流浪地球")],
            "无结果影片": [],
            "多个候选": [sr("2", "候选甲"), sr("3", "候选乙")],
            "繁花": [sr("4", "繁花")],
        }

    def test_multi_movie_batch_end_to_end(self):
        v1 = self.mkvideo("流浪地球2.2023.1080p.mkv", b"v1-bytes")
        v2 = self.mkvideo("无结果影片.mkv", b"v2-bytes")
        v3 = self.mkvideo("多个候选.mkv", b"v3-bytes")
        v4 = self.mkvideo("繁花.2024.1080p.mp4", b"v4-bytes")
        provider = FakeProvider(
            search_map=self._catalog(),
            meta_map={
                "1": make_meta(title="流浪地球2", actors=["吴京", "刘德华"], mid="1"),
                "4": make_meta(title="繁花", actors=["胡歌"], mid="4"),
            },
        )
        events = []
        summary = process_batch(
            self.store, provider, scan_videos([self.src]), self.out,
            on_event=events.append,
        )
        self.assertEqual(summary["total"], 4)
        self.assertEqual(summary["done"], 4)
        self.assertEqual((summary["success"], summary["unmatched"], summary["confirm"], summary["failed"]),
                         (2, 1, 1, 0))
        self.assertFalse(summary["stopped"])

        # 成功影片：按第一主演归类、独立目录、固定资源名、原视频名不变
        t1 = self.out / "吴京" / "流浪地球2"
        self.assertEqual(
            self.library_files(t1),
            sorted(["流浪地球2.2023.1080p.mkv", "movie.nfo", "poster.jpg", "fanart.jpg", "thumb.jpg"]),
        )
        self.assertEqual((t1 / "流浪地球2.2023.1080p.mkv").read_bytes(), b"v1-bytes")
        self.assertFalse(v1.exists())
        self.assertFalse((self.out / "刘德华").exists(), "不应为第二主演创建目录")

        t4 = self.out / "胡歌" / "繁花"
        self.assertTrue((t4 / "繁花.2024.1080p.mp4").exists())
        self.assertFalse(v4.exists())

        # 失败 / 待确认影片严格保留在原位置
        self.assertEqual(v2.read_bytes(), b"v2-bytes")
        self.assertEqual(v3.read_bytes(), b"v3-bytes")
        self.assertFalse((self.out / "吴京" / "无结果影片").exists())

        # 数据库记录
        r1 = self.store.get_by_path(str(v1))
        self.assertEqual(r1["status"], STATUS_SUCCESS)
        self.assertEqual(r1["provider"], "fake")
        self.assertEqual(r1["matched_id"], "1")
        self.assertEqual(r1["actor"], "吴京")
        self.assertEqual(r1["movie_title"], "流浪地球2")
        self.assertEqual(r1["moved"], 1)
        self.assertEqual(Path(r1["output_path"]), t1 / "流浪地球2.2023.1080p.mkv")
        self.assertEqual(r1["file_size"], len(b"v1-bytes"))
        self.assertGreater(r1["file_mtime"], 0)
        self.assertTrue(r1["created_at"] and r1["updated_at"])

        r2 = self.store.get_by_path(str(v2))
        self.assertEqual(r2["status"], STATUS_UNMATCHED)
        self.assertEqual(r2["failure_reason"], FAIL_NO_RESULT)
        self.assertEqual(r2["code"], "")
        self.assertIn("无结果影片", r2["error_detail"])
        self.assertEqual(r2["output_path"], "")

        r3 = self.store.get_by_path(str(v3))
        self.assertEqual(r3["status"], STATUS_CONFIRM)
        self.assertEqual(r3["failure_reason"], FAIL_AMBIGUOUS)
        self.assertEqual(self.store.get_by_path(str(v4))["status"], STATUS_SUCCESS)

        # 失败任务中心只列出失败 / 未匹配 / 待确认
        failures = self.store.failure_tasks()
        self.assertEqual({f["id"] for f in failures}, {r2["id"], r3["id"]})
        self.assertTrue(all(f["video_path"] and f["failure_reason"] and f["updated_at"] for f in failures))

        st = self.store.stats()
        self.assertEqual(st["total"], 4)
        self.assertEqual(st["success"], 2)
        self.assertEqual(st["today_success"], 2)
        self.assertEqual(st["unmatched"], 1)
        self.assertEqual(st["confirm"], 1)
        self.assertEqual(st["waiting"], 1)
        self.assertEqual(st["failed_total"], 1)

        actors = {a["actor"]: a["count"] for a in self.store.actors()}
        self.assertEqual(actors, {"吴京": 1, "胡歌": 1})

        # 事件流：有 task / progress / log
        kinds = {e["type"] for e in events}
        self.assertIn("task", kinds)
        self.assertIn("progress", kinds)
        self.assertIn("log", kinds)
        progress_events = [e for e in events if e["type"] == "progress"]
        self.assertEqual(progress_events[-1]["done"], 4)

    def test_confirm_task_can_be_scraped_after_manual_selection(self):
        v = self.mkvideo("多个候选.mkv", b"v3")
        provider = FakeProvider(
            search_map={"多个候选": [sr("2", "候选甲"), sr("3", "候选乙")]},
            meta_map={"3": make_meta(title="候选乙", actors=["演员C"], mid="3")},
        )
        res = process_video(self.store, provider, v, self.out)
        self.assertEqual(res["task"]["status"], STATUS_CONFIRM)
        self.assertEqual(len(res["candidates"]), 2)
        task_id = res["task"]["id"]

        picked = res["candidates"][1]
        done = scrape_candidate(self.store, provider, task_id, picked, self.out)
        self.assertTrue(done["ok"], done.get("error"))
        task = self.store.get(task_id)
        self.assertEqual(task["status"], STATUS_SUCCESS)
        self.assertEqual(task["matched_id"], "3")
        self.assertEqual(task["failure_reason"], "")
        self.assertTrue((self.out / "演员C" / "候选乙" / "多个候选.mkv").exists())
        self.assertEqual(self.store.failure_tasks(), [])

    def test_existing_nfo_is_skipped(self):
        v = self.mkvideo("已有元数据影片.mkv", b"v")
        (self.src / "已有元数据影片.nfo").write_text("<movie><title>旧</title></movie>", encoding="utf-8")
        provider = FakeProvider(search_map={"已有元数据影片": [sr("1", "已有元数据影片")]})
        summary = process_batch(self.store, provider, scan_videos([self.src]), self.out)
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(summary["success"], 0)
        self.assertEqual(provider.search_calls, [], "已有 NFO 的影片应跳过重复刮削")
        self.assertTrue(v.exists())
        task = self.store.get_by_path(str(v))
        self.assertEqual(task["status"], "skipped")
        self.assertIn("NFO", task["stage"])
        self.assertEqual(self.store.failure_tasks(), [])

    def test_skipped_confirm_task_is_preserved_and_not_auto_failed(self):
        v = self.mkvideo("多个候选.mkv", b"v")
        provider = FakeProvider(search_map={"多个候选": [sr("2", "候选甲"), sr("3", "候选乙")]})
        first = process_video(self.store, provider, v, self.out)
        self.assertEqual(first["task"]["status"], STATUS_CONFIRM)
        # 再次扫描：人工任务保留，不覆盖
        second = process_video(self.store, provider, v, self.out)
        self.assertTrue(second.get("skipped"))
        self.assertEqual(second["task"]["status"], STATUS_CONFIRM)
        self.assertEqual(len(provider.search_calls), 1)


# =========================================================================== 失败原因分类登记
class FailureRegistrationTests(V04Base):
    def _run_single(self, provider, name="单影片.mkv", content=b"v"):
        before = sorted(str(p) for p in self.out.rglob("*") if p.suffix.lower() in (".mp4", ".mkv"))
        video = self.mkvideo(name, content)
        res = process_video(self.store, provider, video, self.out)
        task = self.store.get_by_path(str(video))
        self.assertEqual(task["status"], res["task"]["status"])
        self.assertTrue(video.exists(), "失败影片必须保留在原始目录")
        after = sorted(str(p) for p in self.out.rglob("*") if p.suffix.lower() in (".mp4", ".mkv"))
        self.assertEqual(before, after, "失败影片不应被移动或复制到输出目录")
        return video, task

    def test_no_code_failure(self):
        provider = FakeProvider()
        with mock.patch("scrapercraft.pipeline.derive_query", return_value=("", "", "")):
            _, task = self._run_single(provider, "无法识别.mkv")
        self.assertEqual(task["status"], STATUS_FAILED)
        self.assertEqual(task["failure_reason"], FAIL_NO_CODE)
        self.assertEqual(self.store.failure_tasks()[0]["id"], task["id"])

    def test_no_result_failure(self):
        provider = FakeProvider(search_map={"单影片": []})
        _, task = self._run_single(provider)
        self.assertEqual(task["status"], STATUS_UNMATCHED)
        self.assertEqual(task["failure_reason"], FAIL_NO_RESULT)

    def test_network_failure(self):
        for exc in (NetworkError("连接超时"), ProviderError("HTTP 500")):
            pass
        provider = FakeProvider(search_error=NetworkError("连接超时"))
        _, task = self._run_single(provider)
        self.assertEqual(task["status"], STATUS_FAILED)
        self.assertEqual(task["failure_reason"], FAIL_NETWORK)
        self.assertIn("连接超时", task["error_detail"])

    def test_parse_failure_on_search(self):
        provider = FakeProvider(search_error=ParseError("搜索接口返回非 JSON"))
        _, task = self._run_single(provider)
        self.assertEqual(task["failure_reason"], FAIL_PARSE)

    def test_parse_failure_on_detail(self):
        provider = FakeProvider(
            search_map={"单影片": [sr("1", "单影片")]},
            meta_error=ParseError("详情接口解析失败"),
        )
        _, task = self._run_single(provider)
        self.assertEqual(task["status"], STATUS_FAILED)
        self.assertEqual(task["failure_reason"], FAIL_PARSE)
        self.assertIn("抓取详情失败", task["error_detail"])

    def test_image_failure(self):
        provider = FakeProvider(
            search_map={"单影片": [sr("1", "单影片")]},
            meta_map={"1": make_meta(title="单影片")},
            fail_image=True,
        )
        _, task = self._run_single(provider)
        self.assertEqual(task["status"], STATUS_FAILED)
        self.assertEqual(task["failure_reason"], FAIL_IMAGE)
        self.assertIn("poster.jpg", task["error_detail"])

    def test_nfo_failure(self):
        provider = FakeProvider(
            search_map={"单影片": [sr("1", "单影片")]},
            meta_map={"1": make_meta(title="单影片")},
        )
        with mock.patch("scrapercraft.engine.write_nfo", side_effect=OSError("写入失败")):
            _, task = self._run_single(provider)
        self.assertEqual(task["failure_reason"], FAIL_NFO)

    def test_move_failure(self):
        provider = FakeProvider(
            search_map={"单影片": [sr("1", "单影片")]},
            meta_map={"1": make_meta(title="单影片")},
        )
        with mock.patch("scrapercraft.organizer._move_file", side_effect=OSError("移动被拒绝")):
            _, task = self._run_single(provider)
        self.assertEqual(task["status"], STATUS_FAILED)
        self.assertEqual(task["failure_reason"], FAIL_MOVE)

    def test_conflict_failure_recorded(self):
        target = self.out / "演员A" / "单影片"
        target.mkdir(parents=True)
        (target / "单影片.mkv").write_bytes(b"existing")
        provider = FakeProvider(
            search_map={"单影片": [sr("1", "单影片")]},
            meta_map={"1": make_meta(title="单影片")},
        )
        _, task = self._run_single(provider)
        self.assertEqual(task["failure_reason"], FAIL_CONFLICT)
        self.assertEqual((target / "单影片.mkv").read_bytes(), b"existing")

    def test_classify_error_categories(self):
        self.assertEqual(classify_error(NetworkError("x"))[0], FAIL_NETWORK)
        self.assertEqual(classify_error(ParseError("x"))[0], FAIL_PARSE)
        self.assertEqual(classify_error(UnsupportedUrlError("x"))[0], FAIL_UNSUPPORTED_URL)


# =========================================================================== 断点恢复 / 持久化
class ResumeTests(V04Base):
    def test_task_store_persists_across_reopen_and_recovers_stale(self):
        db = self.root / "persist.db"
        store1 = TaskStore(db)
        v1 = self.mkvideo("待处理影片.mkv", b"pending")
        v2 = self.mkvideo("中断影片.mkv", b"stale")
        t1 = store1.insert_task(str(v1), source_dir=str(self.src), file_size=v1.stat().st_size,
                                file_mtime=v1.stat().st_mtime, code="", query="待处理影片", provider="fake")
        t2 = store1.insert_task(str(v2), source_dir=str(self.src), file_size=v2.stat().st_size,
                                file_mtime=v2.stat().st_mtime, code="", query="中断影片", provider="fake",
                                status=STATUS_SEARCHING, stage="搜索中")
        del store1

        store2 = TaskStore(db)
        pending = store2.get(t1)
        self.assertEqual(pending["status"], STATUS_PENDING)
        self.assertEqual(pending["file_size"], len(b"pending"))
        self.assertEqual(store2.recover_stale(), 1)
        recovered = store2.get(t2)
        self.assertEqual(recovered["status"], STATUS_PENDING)
        self.assertIn("上次未完成", recovered["stage"])
        self.assertEqual(store2.stats()["pending"], 2)

        provider = FakeProvider(
            search_map={"待处理影片": [sr("11", "待处理影片")], "中断影片": []},
            meta_map={"11": make_meta(title="待处理影片", actors=["演员R"], mid="11")},
        )
        summary = process_batch(store2, provider, scan_videos([self.src]), self.out)
        self.assertEqual(summary["success"], 1)
        self.assertEqual(summary["unmatched"], 1)
        self.assertEqual(store2.get(t1)["status"], STATUS_SUCCESS)
        self.assertEqual(store2.get(t2)["status"], STATUS_UNMATCHED)

        del store2
        store3 = TaskStore(db)
        self.assertEqual(store3.get(t1)["status"], STATUS_SUCCESS)
        self.assertEqual(store3.get(t2)["failure_reason"], FAIL_NO_RESULT)
        self.assertEqual({f["id"] for f in store3.failure_tasks()}, {t2})
        store3.close()

    def test_completed_unchanged_is_skipped_and_changed_file_is_redetected(self):
        v1 = self.mkvideo("测试影片.mkv", b"done-bytes")
        provider = FakeProvider(
            search_map={"测试影片": [sr("1", "测试影片")]},
            meta_map={"1": make_meta(title="测试影片", actors=["演员A"], mid="1")},
        )
        first = process_batch(self.store, provider, scan_videos([self.src]), self.out)
        self.assertEqual(first["success"], 1)
        target_video = self.out / "演员A" / "测试影片" / "测试影片.mkv"
        self.assertTrue(target_video.exists())
        self.assertFalse(v1.exists())

        # 模拟用户把已整理好的影片（同名同大小同 mtime）放回源目录后再次扫描
        shutil.copy2(str(target_video), str(v1))
        provider.search_calls.clear()
        second = process_batch(self.store, provider, scan_videos([self.src]), self.out)
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(second["success"], 0)
        self.assertEqual(provider.search_calls, [], "已完成且未变化的影片不应重复搜索")
        self.assertTrue(v1.exists())
        self.assertEqual((v1).stat().st_size, target_video.stat().st_size)

        # 文件发生变化（大小 + mtime）的失败影片允许重新检测
        v2 = self.mkvideo("变化影片.mkv", b"old-bytes")
        provider.search_map["变化影片"] = []
        process_batch(self.store, provider, [v2], self.out)
        self.assertEqual(self.store.get_by_path(str(v2))["failure_reason"], FAIL_NO_RESULT)
        import time
        time.sleep(0.02)
        v2.write_bytes(b"new-bytes-changed")
        provider.search_map["变化影片"] = [sr("22", "变化影片")]
        provider.meta_map["22"] = make_meta(title="变化影片", actors=["演员B"], mid="22")
        summary = process_batch(self.store, provider, [v2], self.out)
        self.assertEqual(summary["success"], 1)
        task = self.store.get_by_path(str(v2))
        self.assertEqual(task["status"], STATUS_SUCCESS)
        self.assertEqual(Path(task["output_path"]), self.out / "演员B" / "变化影片" / "变化影片.mkv")
        self.assertEqual(task["file_size"], len(b"new-bytes-changed"))


# =========================================================================== 人工补刮 / 批量重试
class ManualRetryTests(V04Base):
    def test_retry_with_new_keyword_moves_and_updates_status(self):
        v = self.mkvideo("手动补刮.mkv", b"manual")
        provider = FakeProvider(search_map={"手动补刮": []})
        first = process_video(self.store, provider, v, self.out)
        task_id = first["task"]["id"]
        self.assertEqual(first["task"]["status"], STATUS_UNMATCHED)
        self.assertEqual(len(self.store.failure_tasks()), 1)

        provider.search_map["手动补刮"] = [sr("7", "手动补刮")]  # 豆瓣重新搜索到结果
        provider.meta_map["7"] = make_meta(title="手动补刮", actors=["演员M"], mid="7")
        done = retry_task(self.store, provider, task_id, self.out, keyword="手动补刮")
        self.assertTrue(done["ok"], done.get("error"))
        task = self.store.get(task_id)
        self.assertEqual(task["status"], STATUS_SUCCESS)
        self.assertEqual(task["failure_reason"], "")
        self.assertEqual(task["matched_id"], "7")
        self.assertEqual(task["attempts"], 2)
        self.assertEqual(task["query"], "手动补刮")
        self.assertTrue((self.out / "演员M" / "手动补刮" / "手动补刮.mkv").exists())
        self.assertFalse(v.exists())
        self.assertEqual(self.store.failure_tasks(), [])
        self.assertEqual(self.store.stats()["today_success"], 1)

    def test_batch_retry_multiple_tasks(self):
        va = self.mkvideo("批量A.mkv", b"a")
        vb = self.mkvideo("批量B.mkv", b"b")
        provider = FakeProvider(search_map={"批量A": [], "批量B": []})
        process_batch(self.store, provider, [va, vb], self.out)
        ids = [self.store.get_by_path(str(p))["id"] for p in (va, vb)]
        self.assertEqual(len(self.store.failure_tasks()), 2)

        provider.search_map["批量A"] = [sr("31", "批量A")]
        provider.search_map["批量B"] = [sr("32", "批量B")]
        provider.meta_map["31"] = make_meta(title="批量A", actors=["演员A"], mid="31")
        provider.meta_map["32"] = make_meta(title="批量B", actors=["演员B"], mid="32")
        summary = process_task_ids(self.store, provider, ids, self.out)
        self.assertEqual((summary["total"], summary["success"], summary["failed"]), (2, 2, 0))
        self.assertEqual(self.store.failure_tasks(), [])
        self.assertTrue((self.out / "演员A" / "批量A" / "批量A.mkv").exists())
        self.assertTrue((self.out / "演员B" / "批量B" / "批量B.mkv").exists())
        self.assertFalse(va.exists() or vb.exists())

    def test_manual_keyword_override_can_fix_wrong_name(self):
        v = self.mkvideo("乱码文件名XYZ.mkv", b"z")
        provider = FakeProvider(search_map={"乱码文件名XYZ": []})
        first = process_video(self.store, provider, v, self.out)
        task_id = first["task"]["id"]

        provider.search_map["正确片名"] = [sr("88", "正确片名")]
        provider.meta_map["88"] = make_meta(title="正确片名", actors=["演员Z"], mid="88")
        done = retry_task(self.store, provider, task_id, self.out, keyword="正确片名")
        self.assertTrue(done["ok"], done.get("error"))
        self.assertEqual(done["task"]["query"], "正确片名")
        self.assertTrue((self.out / "演员Z" / "正确片名" / "乱码文件名XYZ.mkv").exists())


# =========================================================================== 按网址刮削
class UrlScrapeTests(V04Base):
    def test_douban_parse_url_formats(self):
        provider = DoubanProvider()
        self.assertTrue(provider.supports_direct_url)
        cases = {
            "https://movie.douban.com/subject/35267208/": "35267208",
            "https://movie.douban.com/subject/35267208": "35267208",
            "http://movie.douban.com/subject/35267208/?from=tag": "35267208",
            "https://m.douban.com/movie/subject/35267208/": "35267208",
            "  https://m.douban.com/movie/subject/34874646?from=x  ": "34874646",
        }
        for url, expected in cases.items():
            self.assertEqual(provider.parse_url(url), expected, url)
            self.assertTrue(provider.supports_url(url))
        unsupported = [
            "https://book.douban.com/subject/35267208/",
            "https://music.douban.com/subject/35267208/",
            "https://example.com/subject/35267208/",
            "https://movie.douban.com/celebrity/12345/",
            "not a url",
            "",
        ]
        for url in unsupported:
            self.assertIsNone(provider.parse_url(url), url)
            self.assertFalse(provider.supports_url(url), url)
        with self.assertRaises(UnsupportedUrlError) as ctx:
            engine.resolve_url(provider, "https://example.com/subject/1/")
        self.assertIn("不支持解析该网址", str(ctx.exception))

    def test_generic_provider_without_url_support_is_rejected(self):
        provider = DummyNoUrlProvider()
        self.assertFalse(provider.supports_url("fake://1"))
        with self.assertRaises(UnsupportedUrlError) as ctx:
            engine.resolve_url(provider, "https://any.example/1")
        self.assertIn("不支持按网址刮削", str(ctx.exception))

    def test_preview_and_scrape_url_success(self):
        provider = FakeProvider(meta_map={"777": make_meta(title="网址影片", actors=["演员U"], mid="777")})
        sid, meta = preview_url(provider, "fake://777")
        self.assertEqual(sid, "777")
        self.assertEqual(meta.title, "网址影片")

        v = self.mkvideo("网址影片.mkv", b"url-video")
        first = process_video(self.store, provider, v, self.out)  # 搜索无结果 -> 未匹配
        task_id = first["task"]["id"]
        self.assertEqual(first["task"]["status"], STATUS_UNMATCHED)

        done = scrape_url(self.store, provider, task_id, "fake://777", self.out)
        self.assertTrue(done["ok"], done.get("error"))
        task = self.store.get(task_id)
        self.assertEqual(task["status"], STATUS_SUCCESS)
        self.assertEqual(task["matched_id"], "777")
        self.assertEqual(task["failure_reason"], "")
        target = self.out / "演员U" / "网址影片"
        self.assertEqual(
            self.library_files(target),
            sorted(["网址影片.mkv", "movie.nfo", "poster.jpg", "fanart.jpg", "thumb.jpg"]),
        )
        self.assertFalse(v.exists())
        self.assertEqual(self.store.failure_tasks(), [])

    def test_unsupported_url_reports_clear_error_and_keeps_task(self):
        provider = FakeProvider()
        v = self.mkvideo("网址影片.mkv", b"url-video")
        first = process_video(self.store, provider, v, self.out)
        task_id = first["task"]["id"]
        before = self.store.get(task_id)

        result = scrape_url(self.store, provider, task_id, "https://unsupported.example/movie/1", self.out)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], FAIL_UNSUPPORTED_URL)
        self.assertIn("不支持解析该网址", result["error"])
        after = self.store.get(task_id)
        self.assertEqual(after["status"], before["status"])
        self.assertEqual(after["failure_reason"], before["failure_reason"])
        self.assertTrue(v.exists())

    def test_url_scrape_for_wrong_type_url_clearly_rejected(self):
        # 豆瓣 Provider：不支持的网址明确报错，不得伪造成功
        provider = DoubanProvider()
        v = self.mkvideo("网址影片.mkv", b"x")
        task_id = self.store.insert_task(str(v), source_dir=str(self.src), query="网址影片", provider="douban")
        result = scrape_url(self.store, provider, task_id, "https://music.douban.com/subject/123/", self.out)
        self.assertFalse(result["ok"])
        self.assertIn("不支持解析该网址", result["error"])
        self.assertEqual(self.store.get(task_id)["matched_id"], "")


# =========================================================================== 配置
class LibraryConfigTests(unittest.TestCase):
    def test_library_settings_roundtrip_and_legacy_compat(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.json"
            cfg = AppConfig(
                provider="douban",
                network=NetworkSettings(interval=1.5),
                library=LibrarySettings(
                    source_dirs=["E:\\源1", "E:\\源2", "E:\\源1"],
                    exclude_dirs=["E:\\源1\\待删除"],
                    output_dir="E:\\EmbyLibrary",
                    recursive=False,
                ),
            )
            self.assertTrue(cfg.save(path))
            loaded = AppConfig.load(path)
            self.assertEqual(loaded.library.source_dirs, ["E:\\源1", "E:\\源2"])
            self.assertEqual(loaded.library.exclude_dirs, ["E:\\源1\\待删除"])
            self.assertEqual(loaded.library.output_dir, "E:\\EmbyLibrary")
            self.assertFalse(loaded.library.recursive)

            legacy = Path(td) / "legacy.json"
            legacy.write_text('{"provider": "douban", "network": {"interval": 1.2}}', encoding="utf-8")
            old = AppConfig.load(legacy)
            self.assertEqual(old.library.source_dirs, [])
            self.assertEqual(old.library.output_dir, "")
            self.assertTrue(old.library.recursive)


if __name__ == "__main__":
    unittest.main()
