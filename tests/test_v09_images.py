# -*- coding: utf-8 -*-
"""v0.9.0 图片严格校验与图片资产管理测试（离线，不联网）。"""

from __future__ import annotations

import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from emby_scraper import images  # noqa: E402
from emby_scraper.image_assets import ImageManager  # noqa: E402
from emby_scraper.models import ImageCandidate, ImageDownload, Metadata  # noqa: E402
from emby_scraper.taskstore import TaskStore  # noqa: E402


def make_jpeg(width=600, height=900, seed=1, color=None) -> bytes:
    if color is not None:
        im = Image.new("RGB", (width, height), color)
    else:
        im = Image.effect_noise((width, height), 50 + seed).convert("RGB")
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def make_png(width=600, height=900, mode="RGBA", transparent=False) -> bytes:
    if mode == "RGBA":
        im = Image.new("RGBA", (width, height), (20, 40, 200, 255))
        if transparent:
            for x in range(0, 50):
                for y in range(0, 50):
                    im.putpixel((x, y), (0, 0, 0, 0))
    else:
        im = Image.new(mode, (width, height), 128)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def make_webp(width=600, height=900) -> bytes:
    im = Image.effect_noise((width, height), 30).convert("RGB")
    buf = io.BytesIO()
    im.save(buf, "WEBP", quality=80)
    return buf.getvalue()


def make_gif(width=600, height=900) -> bytes:
    im = Image.new("P", (width, height))
    buf = io.BytesIO()
    im.save(buf, "GIF")
    return buf.getvalue()


class FakeDownloader:
    def __init__(self, responses):
        self.responses = dict(responses)
        self.calls = []

    def download_image_info(self, url):
        self.calls.append(url)
        value = self.responses.get(url)
        if isinstance(value, Exception):
            raise value
        if value is None:
            return ImageDownload(status=404, content_type="text/html", data=b"<html>404</html>",
                                 url=url, final_url=url)
        if isinstance(value, bytes):
            return ImageDownload(status=200, content_type="image/jpeg", data=value, url=url, final_url=url)
        return value


class ImageValidationTests(unittest.TestCase):
    def test_detect_format_accepts_jpeg_png_webp_only(self):
        self.assertEqual(images.detect_format(make_jpeg()), "JPEG")
        self.assertEqual(images.detect_format(make_png()), "PNG")
        self.assertEqual(images.detect_format(make_webp()), "WEBP")
        self.assertEqual(images.detect_format(make_gif()), "")
        self.assertEqual(images.detect_format(b"<html><body>not image</body></html>"), "")
        self.assertEqual(images.detect_format(b'{"error": "rate limit"}'), "")
        self.assertEqual(images.detect_format(b'<svg xmlns="http://www.w3.org/2000/svg"></svg>'), "")
        self.assertEqual(images.detect_format(b""), "")

    def test_truncated_and_corrupt_rejected(self):
        good = make_jpeg()
        for cut in (10, 100, len(good) // 2):
            # 截断文件可能仍带 JPEG 魔数（detect_format 宽松），但严格校验必须拒绝
            v = images.validate_image_bytes(good[:cut], "poster")
            self.assertFalse(v.ok)
        # PNG 魔数但内容损坏
        bad_png = b"\x89PNG\r\n\x1a\n" + b"garbage" * 50
        self.assertFalse(images.validate_image_bytes(bad_png, "poster").ok)

    def test_role_rules_poster_and_fanart(self):
        landscape = make_jpeg(1600, 900)
        portrait = make_jpeg(600, 900)
        ok_p = images.validate_image_bytes(portrait, "poster")
        self.assertTrue(ok_p.ok, ok_p.reason)
        self.assertEqual((ok_p.width, ok_p.height), (600, 900))
        bad_p = images.validate_image_bytes(landscape, "poster")
        self.assertFalse(bad_p.ok)
        self.assertIn("宽高比", bad_p.reason)
        ok_f = images.validate_image_bytes(landscape, "fanart")
        self.assertTrue(ok_f.ok, ok_f.reason)
        bad_f = images.validate_image_bytes(portrait, "fanart")
        self.assertFalse(bad_f.ok)
        self.assertIn("横版", bad_f.reason)
        # 正方形海报允许（ratio=1.0），正方形 fanart 拒绝
        square = make_jpeg(600, 600)
        self.assertTrue(images.validate_image_bytes(square, "poster").ok)
        self.assertFalse(images.validate_image_bytes(square, "fanart").ok)
        # avatar 规则
        self.assertTrue(images.validate_image_bytes(make_jpeg(400, 400), "avatar").ok)
        self.assertFalse(images.validate_image_bytes(landscape, "avatar").ok)

    def test_size_and_bytes_limits(self):
        tiny = make_jpeg(100, 150)
        v = images.validate_image_bytes(tiny, "poster")
        self.assertFalse(v.ok)
        self.assertIn("过小", v.reason)
        huge = make_jpeg(9000, 12000)
        self.assertFalse(images.validate_image_bytes(huge, "poster").ok)
        v2 = images.validate_image_bytes(make_jpeg(), "poster", max_bytes=100)
        self.assertFalse(v2.ok)
        self.assertIn("大小上限", v2.reason)

    def test_html_json_svg_with_image_content_type_rejected(self):
        for payload in (b"<html>error</html>" * 20, b'{"msg":"forbidden"}' * 20,
                        b'<svg xmlns="http://www.w3.org/2000/svg"><script/></svg>' * 4):
            v = images.validate_image_bytes(payload, "poster")
            self.assertFalse(v.ok, payload[:10])

    def test_transparent_png_composited_on_white(self):
        raw = make_png(600, 900, "RGBA", transparent=True)
        v = images.validate_image_bytes(raw, "poster")
        self.assertTrue(v.ok, v.reason)
        self.assertEqual(v.format, "PNG")
        self.assertEqual(v.image.mode, "RGB")
        # 透明区域合成白底而非黑底
        self.assertGreaterEqual(v.image.getpixel((5, 5))[0], 240)
        self.assertGreaterEqual(v.image.getpixel((5, 5))[2], 240)
        # 保存到磁盘后的图片同样带白底
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "poster.jpg"
            images.save_jpeg(v.image, out)
            with Image.open(out) as im:
                px = im.convert("RGB").getpixel((5, 5))
                self.assertGreaterEqual(min(px), 235)

    def test_save_jpeg_refuses_video_extension(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                images.save_jpeg(Image.new("RGB", (400, 600)), Path(td) / "movie.mp4")

    def test_make_thumb_is_400x225_and_does_not_touch_source(self):
        with tempfile.TemporaryDirectory() as td:
            src_path = Path(td) / "big.jpg"
            raw = make_jpeg(600, 900)
            src_path.write_bytes(raw)
            with Image.open(src_path) as im:
                im.load()
                original_size = im.size
                thumb = images.make_thumb(im, (400, 225))
            self.assertEqual(thumb.size, (400, 225))
            self.assertEqual(src_path.read_bytes(), raw)
            with Image.open(src_path) as im:
                self.assertEqual(im.size, original_size)
            # 横版图同样 400×225
            with Image.open(io.BytesIO(make_jpeg(1600, 900))) as im:
                self.assertEqual(images.make_thumb(im).size, (400, 225))
            # 宽图中心裁剪：左右同色时中心颜色保留
            wide = Image.new("RGB", (800, 400), (0, 200, 0))
            wide.paste((255, 0, 0), (0, 0, 40, 400))  # 最左侧红条会被裁掉
            thumb2 = images.make_thumb(wide, (400, 225))
            self.assertEqual(thumb2.size, (400, 225))
            self.assertEqual(thumb2.getpixel((200, 112)), (0, 200, 0))


class WorkDirMixin:
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="mdc_v09_img_"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.db = self.root / "tasks.db"
        self.store = TaskStore(self.db)
        self.addCleanup(self.store.close)
        self.cache = self.root / "cache"
        self.mgr = ImageManager(self.store, cache_dir=self.cache)


class ImageAssetTests(WorkDirMixin, unittest.TestCase):
    def _asset(self, url, role="poster", provider="douban"):
        aid = self.mgr.add_candidate("w1", role, provider, url)
        self.assertTrue(aid)
        return aid

    def test_add_candidate_dedupes_by_work_role_url(self):
        a = self._asset("https://img.example.test/1.jpg")
        b = self._asset("https://img.example.test/1.jpg")
        self.assertEqual(a, b)
        c = self._asset("https://img.example.test/1.jpg", role="fanart")
        self.assertNotEqual(a, c)
        self.assertIsNone(self.mgr.add_candidate("w1", "poster", "douban", "   "))
        self.assertEqual(len(self.mgr.list_assets("w1")), 2)

    def test_collect_candidates_from_metadata_sources(self):
        meta = Metadata(
            provider="douban", id="1", title="T",
            poster_urls=["https://p/1.jpg", "https://p/2.jpg"],
            fanart_candidates=[ImageCandidate(url="https://f/1.jpg", width=1600, height=900)],
        )
        assets = self.mgr.collect_candidates("w9", [("douban", meta)])
        roles = sorted(a.role for a in assets)
        self.assertEqual(roles, ["fanart", "poster", "poster"])
        self.assertEqual(len(self.mgr.list_assets("w9")), 3)

    def test_download_and_validate_success_caches_jpeg(self):
        url = "https://img.example.test/p.jpg"
        raw = make_jpeg(600, 900)
        aid = self._asset(url)
        dl = FakeDownloader({url: raw})
        asset = self.mgr.download_and_validate(aid, dl)
        self.assertEqual(asset.status, "validated")
        self.assertEqual((asset.width, asset.height), (600, 900))
        self.assertEqual(asset.format, "JPEG")
        self.assertTrue(Path(asset.cache_path).is_file())
        self.assertEqual(Path(asset.cache_path).name, "%s.jpg" % asset.sha1)
        with Image.open(asset.cache_path) as im:
            self.assertEqual(im.size, (600, 900))

    def test_failures_are_isolated_and_retryable(self):
        good_raw = make_jpeg(600, 900)
        bad_url = "https://img.example.test/bad.jpg"
        good_url = "https://img.example.test/good.jpg"
        for url, response, fragment in (
            ("https://img.example.test/500.jpg",
             ImageDownload(status=500, content_type="image/jpeg", data=b"x"), "HTTP 500"),
            ("https://img.example.test/html.jpg",
             ImageDownload(status=200, content_type="text/html; charset=utf-8",
                           data=b"<html>" * 50), "Content-Type"),
            ("https://img.example.test/fakejpg.jpg",
             ImageDownload(status=200, content_type="image/jpeg",
                           data=b"<html>not image</html>" * 20), "格式"),
            ("https://img.example.test/net.jpg", RuntimeError("连接重置"), "下载失败"),
        ):
            aid = self._asset(url)
            asset = self.mgr.download_and_validate(aid, FakeDownloader({url: response}))
            self.assertEqual(asset.status, "failed", url)
            self.assertIn(fragment, asset.error)
        # 失败资产可独立重试成功，不影响其他资产
        bad_aid = self._asset(bad_url)
        self.mgr.download_and_validate(bad_aid, FakeDownloader({bad_url: RuntimeError("超时")}))
        self.assertEqual(self.mgr.get(bad_aid).status, "failed")
        retried = self.mgr.retry_asset(bad_aid, FakeDownloader({bad_url: good_raw}))
        self.assertEqual(retried.status, "validated")
        self.assertEqual(retried.error, "")
        # 另一个失败资产仍保持失败，不被连带修改
        other = self.mgr.get(self._asset("https://img.example.test/500.jpg"))
        self.assertEqual(other.status, "failed")

    def test_html_content_type_rejected_even_if_valid_image_bytes(self):
        url = "https://img.example.test/h.jpg"
        aid = self._asset(url)
        dl = FakeDownloader({url: ImageDownload(status=200, content_type="text/html",
                                                data=make_jpeg(600, 900), url=url)})
        asset = self.mgr.download_and_validate(aid, dl)
        self.assertEqual(asset.status, "failed")

    def test_wrong_aspect_asset_fails_validation(self):
        url = "https://img.example.test/landscape.jpg"
        aid = self._asset(url, role="poster")
        asset = self.mgr.download_and_validate(aid, FakeDownloader({url: make_jpeg(1600, 900)}))
        self.assertEqual(asset.status, "failed")
        self.assertIn("宽高比", asset.error)

    def test_select_lock_replace_and_selected_priority(self):
        u1, u2, u3 = ("https://p/1.jpg", "https://p/2.jpg", "https://p/3.jpg")
        a1, a2, a3 = self._asset(u1), self._asset(u2), self._asset(u3)
        dl = FakeDownloader({u1: make_jpeg(600, 900, 1), u2: make_jpeg(600, 900, 2),
                             u3: make_jpeg(600, 900, 3)})
        for a in (a1, a2, a3):
            self.assertEqual(self.mgr.download_and_validate(a, dl).status, "validated")
        # 未校验资产 select 不改变状态
        a_new = self._asset("https://p/4.jpg")
        self.assertEqual(self.mgr.select(a_new).status, "candidate")

        self.mgr.select(a1)
        self.assertTrue(self.mgr.get(a1).selected)
        self.assertFalse(self.mgr.get(a2).selected)
        self.assertEqual(self.mgr.selected_asset("w1", "poster").asset_id, a1)
        # 锁定 a1 后再选 a2：a1 的 selected_at 保留（锁定保护），但自动化优先返回锁定项
        self.mgr.lock(a1, True)
        self.mgr.select(a2)
        self.assertTrue(self.mgr.get(a1).selected)
        self.assertTrue(self.mgr.get(a2).selected)
        self.assertEqual(self.mgr.selected_asset("w1", "poster").asset_id, a1)
        # 人工替换：旧锁定解除，新选中并锁定
        self.mgr.replace("w1", "poster", a3)
        self.assertFalse(self.mgr.get(a1).selected)
        self.assertFalse(self.mgr.get(a1).locked)
        self.assertFalse(self.mgr.get(a2).selected)
        self.assertEqual(self.mgr.selected_asset("w1", "poster").asset_id, a3)
        self.assertTrue(self.mgr.get(a3).locked)
        # 不匹配 work/role 的替换返回 None
        self.assertIsNone(self.mgr.replace("w1", "fanart", a1))
        self.assertIsNone(self.mgr.replace("other", "poster", a1))

    def test_dedupe_same_role_same_sha1(self):
        raw = make_jpeg(600, 900, 7)
        u1, u2, u3 = "https://p/a.jpg", "https://p/b.jpg", "https://p/c.jpg"
        a1, a2, a3 = self._asset(u1), self._asset(u2), self._asset(u3)
        dl = FakeDownloader({u1: raw, u2: raw, u3: make_jpeg(600, 900, 8)})
        for a in (a1, a2, a3):
            self.mgr.download_and_validate(a, dl)
        self.mgr.lock(a1, True)
        self.mgr.select(a1)
        removed = self.mgr.dedupe("w1")
        self.assertEqual(removed, 1)
        ids = {a.asset_id for a in self.mgr.list_assets("w1", "poster")}
        self.assertEqual(ids, {a1, a3})

    def test_write_role_file_poster_fanart_thumb(self):
        poster_raw = make_jpeg(600, 900, 11)
        fanart_raw = make_jpeg(1600, 900, 12)
        a_p = self._asset("https://p/poster.jpg", "poster")
        a_f = self._asset("https://p/fanart.jpg", "fanart")
        dl = FakeDownloader({"https://p/poster.jpg": poster_raw, "https://p/fanart.jpg": fanart_raw})
        self.mgr.download_and_validate(a_p, dl)
        self.mgr.download_and_validate(a_f, dl)
        out = self.root / "library" / "movie"
        p = self.mgr.write_role_file("w1", "poster", out)
        f = self.mgr.write_role_file("w1", "fanart", out)
        t = self.mgr.write_role_file("w1", "thumb", out)
        self.assertEqual(Path(p).name, "poster.jpg")
        self.assertEqual(Path(f).name, "fanart.jpg")
        self.assertEqual(Path(t).name, "thumb.jpg")
        with Image.open(p) as im:
            self.assertEqual(im.size, (600, 900))
        with Image.open(f) as im:
            self.assertEqual(im.size, (1600, 900))
        with Image.open(t) as im:
            self.assertEqual(im.size, (400, 225))
        thumb_assets = self.mgr.list_assets("w1", "thumb")
        self.assertEqual(len(thumb_assets), 1)
        self.assertEqual(thumb_assets[0].width, 400)
        self.assertEqual(thumb_assets[0].height, 225)
        self.assertTrue(thumb_assets[0].source_url.startswith("derived:w1:"))
        self.assertEqual(thumb_assets[0].source_asset_id, a_f)
        # 重复写出不产生重复记录
        self.mgr.write_role_file("w1", "thumb", out)
        self.assertEqual(len(self.mgr.list_assets("w1", "thumb")), 1)
        # 没有已校验资产时返回 None
        self.assertIsNone(self.mgr.write_role_file("w_no_asset", "poster", out))
        # thumb 仅由 poster 派生也可
        self.mgr.write_role_file("w1", "thumb", out, filename="custom-thumb.jpg")
        self.assertTrue((out / "custom-thumb.jpg").is_file())

    def test_write_role_file_without_poster_returns_none(self):
        self.assertIsNone(self.mgr.write_role_file("w_empty", "poster", self.root / "x"))
        self.assertIsNone(self.mgr.write_role_file("w_empty", "thumb", self.root / "x"))


if __name__ == "__main__":
    unittest.main()
