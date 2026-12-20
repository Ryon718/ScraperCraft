# -*- coding: utf-8 -*-
"""核心逻辑单元测试（离线，使用 fixtures 模拟豆瓣返回）。"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

import requests
from PIL import Image

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from emby_scraper import batch, engine, naming, nfo  # noqa: E402
from emby_scraper.engine import existing_assets, plan_outputs, write_assets  # noqa: E402
from emby_scraper.errors import AccessDeniedError, ProviderError  # noqa: E402
from emby_scraper.images import decode_image, make_thumbnail, save_jpeg  # noqa: E402
from emby_scraper.models import ImageCandidate, Metadata, SearchResult  # noqa: E402
from emby_scraper.providers.base import BaseProvider  # noqa: E402
from emby_scraper.providers.douban import (  # noqa: E402
    DoubanClient,
    DoubanProvider,
    normalize_detail,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load_json(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def make_jpeg(width: int = 600, height: int = 900, seed: int = 0) -> bytes:
    im = Image.effect_noise((width, height), 64 + seed).convert("RGB")
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    return buf.getvalue()


POSTER_URL = "https://img9.doubanio.com/view/photo/l_ratio_poster/public/p1.jpg"
STILL_URL = "https://img9.doubanio.com/view/photo/l/public/p2.jpg"


def make_meta(title: str = "流浪地球2", with_still: bool = True) -> Metadata:
    return Metadata(
        provider="douban",
        id="35267208",
        title=title,
        original_title=title,
        kind="movie",
        is_tv=False,
        year="2023",
        premiered="2023-01-22",
        plot="剧情简介",
        genres=["科幻", "冒险"],
        countries=["中国大陆"],
        languages=["汉语普通话"],
        runtime=173,
        rating=8.3,
        directors=["郭帆"],
        actors=["吴京", "刘德华"],
        aka=["The Wandering Earth II"],
        tags=[],
        poster_urls=[POSTER_URL, "https://img9.doubanio.com/view/photo/m_ratio_poster/public/p1.jpg"],
        fanart_candidates=([ImageCandidate(url=STILL_URL, width=1600, height=900)] if with_still else []),
        detail_url="https://movie.douban.com/subject/35267208/",
    )


class FakeProvider(BaseProvider):
    """仅为引擎测试提供图片下载响应，不带任何真实数据源逻辑。"""

    key = "fake"
    display_name = "测试数据源"

    def __init__(self, responses=None):
        super().__init__()
        self.responses = dict(responses or {})
        self.calls = []

    def search(self, keyword, limit=20):
        return []

    def fetch_metadata(self, subject_id):
        return make_meta()

    def download_image(self, url):
        self.calls.append(url)
        value = self.responses.get(url)
        if isinstance(value, Exception):
            raise value
        if value is None:
            raise ProviderError("404")
        return value


class FakeResponse:
    def __init__(self, data=None, status_code=200, url="https://example.test/",
                 headers=None, content=b"", json_error=False):
        self._data = data
        self.status_code = status_code
        self.url = url
        self.headers = headers or {}
        self.content = content
        self._json_error = json_error

    def json(self):
        if self._json_error:
            raise ValueError("not json")
        return self._data

    def close(self):
        return None


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, headers=None, params=None, timeout=None, stream=False, allow_redirects=True):
        self.calls.append({"url": url, "params": params, "headers": headers or {}})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


# --------------------------------------------------------------------------- 命名
class NamingTests(unittest.TestCase):
    def test_extract_code(self):
        self.assertEqual(naming.extract_code("ABC-123.mp4"), "ABC-123")
        self.assertEqual(naming.extract_code("abc123 中文标题"), "ABC-123")
        self.assertEqual(naming.extract_code("FC2-PPV-1234567"), "FC2-PPV-1234567")
        self.assertEqual(naming.extract_code("HDR10 1080p x265"), "")

    def test_derive_query(self):
        cases = {
            "流浪地球2.2023.1080p.WEB-DL.x265": ("流浪地球2", "", "2023"),
            "[电影天堂] 流浪地球2 (2023) 4K HDR 中字": ("流浪地球2", "", "2023"),
            "繁花.S01E01.1080p.WEB-DL": ("繁花", "", ""),
            "ABC-123.中文标题.2024.1080p": ("中文标题", "ABC-123", "2024"),
            "2012.1080p": ("2012", "", "2012"),
            "1917.2019.1080p": ("1917", "", "2019"),
            "银翼杀手2049.2017.1080p": ("银翼杀手2049", "", "2017"),
            "Spider-Man.No.Way.Home.2021.1080p.BluRay.x264-GROUP": ("Spider Man No Way Home", "", "2021"),
            "FC2-PPV-1234567": ("FC2-PPV-1234567", "FC2-PPV-1234567", ""),
            "无名 2023 1080p 国语中字": ("无名", "", "2023"),
        }
        for stem, expected in cases.items():
            self.assertEqual(naming.derive_query(stem), expected, stem)

    def test_sanitize_filename(self):
        cleaned = naming.sanitize_filename('a<b>:c/d\\e|f?g*h')
        self.assertNotRegex(cleaned, r'[<>:"/\\|?*]')
        self.assertEqual(naming.sanitize_filename("CON"), "_CON")
        self.assertEqual(naming.sanitize_filename("流浪地球2：飞向太空"), "流浪地球2：飞向太空")
        self.assertEqual(naming.sanitize_filename("  名字...  "), "名字")
        self.assertEqual(naming.sanitize_filename(""), "未命名")
        self.assertLessEqual(len(naming.sanitize_filename("长" * 300)), 100)
        self.assertEqual(naming.sanitize_filename("A B/C:D*E?F"), "A B C D E F")

    def test_parse_episode(self):
        self.assertEqual(naming.parse_episode("繁花.S01E01.1080p"), (1, 1))
        self.assertEqual(naming.parse_episode("剧名 第12集"), (1, 12))
        self.assertEqual(naming.parse_episode("EP03"), (1, 3))
        self.assertIsNone(naming.parse_episode("流浪地球2"))


# --------------------------------------------------------------------------- NFO
class NfoTests(unittest.TestCase):
    def setUp(self):
        self.movie = normalize_detail(load_json("movie.json"), "movie", "35267208")
        self.tv = normalize_detail(load_json("tv.json"), "tv", "34874646")

    def test_movie_nfo(self):
        data = nfo.build_nfo_bytes(self.movie)
        self.assertTrue(data.startswith(b"<?xml"))
        root = ET.fromstring(data)
        self.assertEqual(root.tag, "movie")
        self.assertEqual(root.findtext("title"), "流浪地球2")
        self.assertEqual(root.findtext("year"), "2023")
        self.assertEqual(root.findtext("premiered"), "2023-01-22")
        self.assertEqual(root.findtext("rating"), "8.3")
        self.assertEqual(root.findtext("runtime"), "173")
        self.assertIn("科幻", [e.text for e in root.findall("genre")])
        self.assertIn("郭帆", [e.text for e in root.findall("director")])
        actors = [a.findtext("name") for a in root.findall("actor")]
        self.assertIn("吴京", actors)
        uid = root.find("uniqueid")
        self.assertEqual(uid.get("type"), "douban")
        self.assertEqual(uid.text, "35267208")
        self.assertEqual(root.findtext("website"), "https://movie.douban.com/subject/35267208/")
        self.assertIn("The Wandering Earth Ⅱ", [e.text for e in root.findall("tag")])

    def test_tv_nfo_roots(self):
        show = nfo.build_nfo(self.tv)
        self.assertEqual(show.tag, "tvshow")
        self.assertEqual(show.findtext("showtitle"), "繁花")
        self.assertEqual(show.findtext("title"), "繁花")
        episode = nfo.build_nfo(self.tv, season=1, episode=2)
        self.assertEqual(episode.tag, "episodedetails")
        self.assertEqual(episode.findtext("season"), "1")
        self.assertEqual(episode.findtext("episode"), "2")

    def test_write_nfo_chinese_path(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "影片 标题.nfo"
            nfo.write_nfo(self.movie, path)
            root = ET.parse(path).getroot()
            self.assertEqual(root.findtext("title"), "流浪地球2")
            self.assertFalse(Path(str(path) + ".tmp").exists())


# --------------------------------------------------------------------------- 图片
class ImageTests(unittest.TestCase):
    def test_decode_and_thumbnail(self):
        raw = make_jpeg(600, 900)
        image = decode_image(raw)
        self.assertIsNotNone(image)
        self.assertEqual(image.mode, "RGB")
        self.assertIsNone(decode_image(b"<html><body>not an image</body></html>" * 50))
        self.assertIsNone(decode_image(b""))
        thumb = make_thumbnail(image, 400)
        self.assertLessEqual(thumb.size[0], 400)
        self.assertLess(thumb.size[1], image.size[1])

    def test_save_jpeg(self):
        with tempfile.TemporaryDirectory() as td:
            image = decode_image(make_jpeg(300, 450))
            path = Path(td) / "x-poster.jpg"
            save_jpeg(image, path)
            self.assertTrue(path.exists())
            self.assertGreater(path.stat().st_size, 1000)
            self.assertFalse(Path(str(path) + ".tmp").exists())


# --------------------------------------------------------------------------- 引擎
class EngineTests(unittest.TestCase):
    def test_plan_outputs_unified_prefix(self):
        plan = plan_outputs(Path(tempfile.gettempdir()), "流浪地球2")
        self.assertEqual(plan.nfo.name, "流浪地球2.nfo")
        self.assertEqual(plan.poster.name, "流浪地球2-poster.jpg")
        self.assertEqual(plan.fanart.name, "流浪地球2-fanart.jpg")
        self.assertEqual(plan.thumb.name, "流浪地球2-thumb.jpg")
        self.assertEqual(len(existing_assets(plan)), 0)

    def test_unified_title_prefix_and_original_untouched(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            video = folder / "原始文件名.mkv"
            video.write_bytes(b"fake video bytes")
            client = FakeProvider({
                POSTER_URL: make_jpeg(600, 900),
                STILL_URL: make_jpeg(1600, 900, seed=20),
            })
            logs = []
            result = write_assets(client, make_meta(), folder, log=logs.append)

            self.assertEqual(result.plan.base_name, "流浪地球2")
            for suffix in (".nfo", "-poster.jpg", "-fanart.jpg", "-thumb.jpg"):
                self.assertTrue((folder / ("流浪地球2" + suffix)).exists(), suffix)
            self.assertFalse((folder / ("原始文件名" + ".nfo")).exists())
            self.assertEqual(video.read_bytes(), b"fake video bytes")
            self.assertEqual(sorted(p.name for p in folder.iterdir()),
                             sorted(["原始文件名.mkv", "流浪地球2.nfo", "流浪地球2-poster.jpg",
                                     "流浪地球2-fanart.jpg", "流浪地球2-thumb.jpg"]))
            self.assertEqual(len(result.written), 4)
            self.assertEqual(result.missing, [])
            with Image.open(folder / "流浪地球2-poster.jpg") as im:
                self.assertEqual(im.size, (600, 900))
            with Image.open(folder / "流浪地球2-fanart.jpg") as im:
                self.assertGreater(im.size[0], im.size[1])
                self.assertEqual(im.size, (1600, 900))
            with Image.open(folder / "流浪地球2-thumb.jpg") as im:
                self.assertLessEqual(im.size[0], 400)
            root = ET.parse(folder / "流浪地球2.nfo").getroot()
            self.assertEqual(root.findtext("title"), "流浪地球2")
            self.assertEqual(root.find("uniqueid").get("type"), "douban")

    def test_existing_files_kept_without_overwrite(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            (folder / "原始.mkv").write_bytes(b"x")
            client = FakeProvider({POSTER_URL: make_jpeg(), STILL_URL: make_jpeg(1600, 900, 10)})
            first = write_assets(client, make_meta(), folder)
            self.assertEqual(len(first.written), 4)

            client2 = FakeProvider({})
            second = write_assets(client2, make_meta(), folder, overwrite=False)
            self.assertEqual(second.written, [])
            self.assertEqual(len(second.skipped), 4)
            self.assertEqual(client2.calls, [])

    def test_overwrite_replaces_existing(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            old = folder / "流浪地球2-poster.jpg"
            old.write_bytes(b"old-data")
            client = FakeProvider({POSTER_URL: make_jpeg(600, 900), STILL_URL: make_jpeg(1600, 900, 3)})
            result = write_assets(client, make_meta(), folder, overwrite=True)
            self.assertIn("流浪地球2-poster.jpg", [Path(p).name for p in result.written])
            self.assertGreater(old.stat().st_size, 1000)

    def test_no_fake_fanart_and_missing_images(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            client = FakeProvider({POSTER_URL: make_jpeg(600, 900)})
            result = write_assets(client, make_meta(with_still=False), folder)
            self.assertTrue((folder / "流浪地球2.nfo").exists())
            self.assertTrue((folder / "流浪地球2-poster.jpg").exists())
            self.assertTrue((folder / "流浪地球2-thumb.jpg").exists())
            self.assertFalse((folder / "流浪地球2-fanart.jpg").exists())
            missing_names = [Path(p).name for p in result.missing]
            self.assertIn("流浪地球2-fanart.jpg", missing_names)

            folder2 = Path(td) / "second"
            folder2.mkdir()
            client2 = FakeProvider({})
            result2 = write_assets(client2, make_meta(with_still=False), folder2)
            self.assertEqual([p.name for p in folder2.iterdir()], ["流浪地球2.nfo"])
            self.assertEqual(len(result2.missing), 3)

    def test_invalid_image_bytes_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            client = FakeProvider({
                POSTER_URL: b"<html>error page</html>" * 100,
                STILL_URL: b"not-image" * 500,
            })
            result = write_assets(client, make_meta(), folder)
            self.assertFalse((folder / "流浪地球2-poster.jpg").exists())
            self.assertFalse((folder / "流浪地球2-fanart.jpg").exists())
            self.assertFalse((folder / "流浪地球2-thumb.jpg").exists())
            self.assertEqual(len(result.missing), 3)

    def test_illegal_title_chars_sanitized(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            client = FakeProvider({POSTER_URL: make_jpeg(), STILL_URL: make_jpeg(1600, 900)})
            meta = make_meta(title='A/B:C*D?E "F"')
            result = write_assets(client, meta, folder)
            self.assertEqual(result.plan.base_name, "A B C D E F")
            self.assertTrue((folder / "A B C D E F-poster.jpg").exists())
            root = ET.parse(folder / "A B C D E F.nfo").getroot()
            self.assertEqual(root.findtext("title"), 'A/B:C*D?E "F"')

    def test_engine_does_not_depend_on_douban(self):
        import inspect
        source = inspect.getsource(engine).lower()
        self.assertNotIn("douban", source)
        self.assertNotIn("豆瓣", source)
        nfo_source = inspect.getsource(nfo).lower()
        self.assertNotIn("douban", nfo_source)
        self.assertNotIn("豆瓣", nfo_source)


# --------------------------------------------------------------------------- 批量
class BatchTests(unittest.TestCase):
    def test_scan_and_stats(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "sub").mkdir()
            (root / "流浪地球2.2023.1080p.mkv").write_bytes(b"x")
            (root / "sub" / "繁花.S01E01.1080p.mp4").write_bytes(b"x")
            (root / "sub" / "无番号 中文片名.mkv").write_bytes(b"x")
            (root / "readme.txt").write_text("x", encoding="utf-8")
            (root / ".hidden.mp4").write_bytes(b"x")

            state = batch.BatchState.from_folder(root, provider="douban")
            by_name = {t.video.name: t for t in state.tasks}
            self.assertEqual(len(state.tasks), 3)
            self.assertNotIn("readme.txt", by_name)
            self.assertNotIn(".hidden.mp4", by_name)
            self.assertEqual(by_name["流浪地球2.2023.1080p.mkv"].query, "流浪地球2")
            self.assertEqual(by_name["繁花.S01E01.1080p.mp4"].query, "繁花")
            self.assertEqual(by_name["无番号 中文片名.mkv"].query, "无番号 中文片名")

            st = state.stats()
            self.assertEqual((st["total"], st["processed"], st["pending"]), (3, 0, 0))

            state.tasks[0].status = batch.STATUS_SUCCESS
            state.tasks[1].status = batch.STATUS_FAILED
            state.tasks[1].error = "网络错误"
            state.tasks[2].status = batch.STATUS_CONFIRM
            st = state.stats()
            self.assertEqual((st["processed"], st["success"], st["failed"], st["pending"]), (3, 1, 1, 1))
            self.assertEqual(state.next_confirm_index(-1), 2)

            self.assertEqual(state.reset_retryable(), 1)
            self.assertEqual(state.tasks[1].status, batch.STATUS_PENDING)
            self.assertEqual(state.tasks[2].status, batch.STATUS_CONFIRM)

            report = state.report()
            self.assertEqual(report["provider"], "douban")
            self.assertEqual(len(report["tasks"]), 3)
            self.assertEqual(report["stats"]["total"], 3)


# --------------------------------------------------------------------------- 豆瓣 Provider
class DoubanClientTests(unittest.TestCase):
    def test_search_parses_suggest(self):
        sess = FakeSession([FakeResponse(data=load_json("suggest.json"),
                                         url="https://movie.douban.com/j/subject_suggest?q=x")])
        client = DoubanClient(interval=0.3, session=sess)
        results = client.search("流浪地球")
        self.assertEqual(results[0]["id"], "26266893")
        self.assertEqual(results[0]["title"], "流浪地球")
        self.assertEqual(results[0]["url"], "https://movie.douban.com/subject/26266893/")
        self.assertTrue(results[0]["img"].startswith("https://"))
        self.assertEqual(sess.calls[0]["params"], {"q": "流浪地球"})
        self.assertEqual(client.search("   "), [])
        self.assertEqual(len(sess.calls), 1)

    def test_provider_search_returns_unified_results(self):
        provider = DoubanProvider()
        provider.client = DoubanClient(
            interval=0.3,
            session=FakeSession([FakeResponse(data=load_json("suggest.json"),
                                              url="https://movie.douban.com/j/subject_suggest")]),
        )
        results = provider.search("流浪地球")
        self.assertTrue(results)
        self.assertIsInstance(results[0], SearchResult)
        self.assertEqual(results[0].provider, "douban")
        self.assertEqual(results[0].title, "流浪地球")
        self.assertEqual(results[0].kind_label, "电影")
        self.assertEqual(results[0].url, "https://movie.douban.com/subject/26266893/")

    def test_blocked_status_raises(self):
        sess = FakeSession([FakeResponse(status_code=403)])
        client = DoubanClient(interval=0.3, session=sess)
        with self.assertRaises(AccessDeniedError) as ctx:
            client.search("x")
        self.assertIn("403", str(ctx.exception))

    def test_sec_redirect_raises(self):
        sess = FakeSession([FakeResponse(data={}, status_code=200,
                                         url="https://sec.douban.com/c?r=https%3A%2F%2Fmovie.douban.com")])
        client = DoubanClient(interval=0.3, session=sess)
        with self.assertRaises(AccessDeniedError):
            client._request("https://m.douban.com/rexxar/api/v2/movie/1")

    def test_retry_then_success(self):
        err = requests.exceptions.ConnectionError("boom")
        sess = FakeSession([
            err,
            FakeResponse(data=load_json("suggest.json"), url="https://movie.douban.com/j/subject_suggest"),
        ])
        client = DoubanClient(interval=0.3, session=sess)
        with mock.patch("emby_scraper.providers.douban.time.sleep"):
            results = client.search("流浪地球")
        self.assertTrue(results)
        self.assertEqual(len(sess.calls), 2)

    def test_detail_falls_back_to_tv(self):
        sess = FakeSession([
            FakeResponse(status_code=404, url="https://m.douban.com/rexxar/api/v2/movie/34874646"),
            FakeResponse(data=load_json("tv.json"), url="https://m.douban.com/rexxar/api/v2/tv/34874646"),
        ])
        client = DoubanClient(interval=0.3, session=sess)
        meta = client.get_detail("34874646")
        self.assertEqual(meta.title, "繁花")
        self.assertTrue(meta.is_tv)
        self.assertEqual(meta.kind, "tv")
        self.assertEqual(len(sess.calls), 2)

    def test_stills_filter_landscape(self):
        sess = FakeSession([FakeResponse(
            data=load_json("photos.json"),
            url="https://m.douban.com/rexxar/api/v2/movie/35267208/photos",
        )])
        client = DoubanClient(interval=0.3, session=sess)
        stills = client.get_stills("35267208", "movie")
        self.assertTrue(stills)
        for still in stills:
            self.assertIsInstance(still, ImageCandidate)
            self.assertGreaterEqual(still.width, still.height * 1.25)
        self.assertLess(abs(stills[0].width / stills[0].height - 16 / 9), 0.2)

    def test_provider_fetch_metadata_attaches_stills(self):
        provider = DoubanProvider()
        provider.client = DoubanClient(interval=0.3, session=FakeSession([
            FakeResponse(data=load_json("movie.json"), url="https://m.douban.com/rexxar/api/v2/movie/35267208"),
            FakeResponse(data=load_json("photos.json"), url="https://m.douban.com/rexxar/api/v2/movie/35267208/photos"),
        ]))
        meta = provider.fetch_metadata("35267208")
        self.assertIsInstance(meta, Metadata)
        self.assertEqual(meta.title, "流浪地球2")
        self.assertTrue(meta.fanart_candidates)
        self.assertTrue(all(isinstance(c, ImageCandidate) for c in meta.fanart_candidates))

    def test_download_image_rejects_non_image(self):
        sess = FakeSession([
            FakeResponse(status_code=200, content=b"<html>error</html>" * 200,
                         headers={"Content-Type": "text/html; charset=utf-8"},
                         url="https://img9.doubanio.com/x.jpg"),
            FakeResponse(status_code=200, content=b"<html>error</html>" * 200,
                         headers={"Content-Type": "text/html; charset=utf-8"},
                         url="https://img1.doubanio.com/x.jpg"),
            FakeResponse(status_code=200, content=b"<html>error</html>" * 200,
                         headers={"Content-Type": "text/html; charset=utf-8"},
                         url="https://img2.doubanio.com/x.jpg"),
            FakeResponse(status_code=200, content=b"<html>error</html>" * 200,
                         headers={"Content-Type": "text/html; charset=utf-8"},
                         url="https://img3.doubanio.com/x.jpg"),
        ])
        client = DoubanClient(interval=0.3, session=sess)
        with self.assertRaises(ProviderError):
            client.download_image("https://img9.doubanio.com/x.jpg")

    def test_download_image_falls_back_to_mirror(self):
        jpeg = make_jpeg(600, 900)
        sess = FakeSession([
            FakeResponse(status_code=200, content=b"<html>challenge</html>" * 100,
                         headers={"Content-Type": "text/html"},
                         url="https://img9.doubanio.com/x.jpg"),
            FakeResponse(status_code=200, content=jpeg,
                         headers={"Content-Type": "image/jpeg"},
                         url="https://img1.doubanio.com/x.jpg"),
        ])
        client = DoubanClient(interval=0.3, session=sess)
        raw = client.download_image("https://img9.doubanio.com/x.jpg")
        self.assertEqual(raw, jpeg)
        self.assertEqual(len(sess.calls), 2)
        self.assertIn("img1.doubanio.com", sess.calls[1]["url"])

    def test_normalize_movie_fields(self):
        meta = normalize_detail(load_json("movie.json"), "movie", "35267208")
        self.assertIsInstance(meta, Metadata)
        self.assertEqual(meta.provider, "douban")
        self.assertEqual(meta.title, "流浪地球2")
        self.assertEqual(meta.year, "2023")
        self.assertEqual(meta.premiered, "2023-01-22")
        self.assertEqual(meta.rating, 8.3)
        self.assertEqual(meta.runtime, 173)
        self.assertIn("科幻", meta.genres)
        self.assertIn("郭帆", meta.directors)
        self.assertIn("吴京", meta.actors)
        self.assertIn("l_ratio_poster", meta.poster_urls[0])
        self.assertEqual(meta.detail_url, "https://movie.douban.com/subject/35267208/")
        self.assertFalse(meta.is_tv)


if __name__ == "__main__":
    unittest.main()
