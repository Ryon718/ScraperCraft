# -*- coding: utf-8 -*-
"""v0.9.0 媒体信息（ffprobe 可选）/ 字幕关联 / 重复检测（只读）/ 多版本 / 增量扫描测试。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft import duplicates, media_info, media_library, subtitles  # noqa: E402
from scrapercraft.media_info import ProbeResult, probe_video, update_media_probe  # noqa: E402
from scrapercraft.media_library import (  # noqa: E402
    after_scrape_success,
    register_media_file,
    scan_incremental,
)
from scrapercraft.models import Metadata  # noqa: E402
from scrapercraft.providers.base import BaseProvider  # noqa: E402
from scrapercraft.taskstore import TaskStore  # noqa: E402

NOW = "2026-01-01 00:00:00"


def _completed(stdout="", stderr="", rc=0):
    return subprocess.CompletedProcess(args=["ffprobe"], returncode=rc, stdout=stdout, stderr=stderr)


FFPROBE_JSON = json.dumps({
    "streams": [
        {"codec_type": "video", "width": 1920, "height": 1080, "codec_name": "h264",
         "bit_rate": "4500000", "duration": "5400.5"},
        {"codec_type": "audio", "codec_name": "aac", "duration": "5400.5"},
    ],
    "format": {"format_name": "matroska,webm", "duration": "5400.5", "bit_rate": "4800000"},
})


class MediaBase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="mdc_v09_media_"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.store = TaskStore(self.root / "tasks.db")
        self.addCleanup(self.store.close)

    def add_work(self, wid="w1", title="影片"):
        self.store.execute(
            "INSERT INTO works (work_id, title, created_at, updated_at) VALUES (?,?,?,?)",
            (wid, title, NOW, NOW),
        )
        return wid

    def make_video(self, directory: Path, name="movie.mp4", data=b"video-bytes-123456"):
        directory.mkdir(parents=True, exist_ok=True)
        p = directory / name
        p.write_bytes(data)
        return p


class ProbeTests(MediaBase):
    def test_probe_missing_file(self):
        r = probe_video(self.root / "nope.mp4", runner=lambda *a, **k: _completed(FFPROBE_JSON))
        self.assertFalse(r.ok)
        self.assertIn("不存在", r.reason)

    def test_probe_without_ffprobe_is_nonfatal(self):
        v = self.make_video(self.root)
        with mock.patch.object(media_info, "find_ffprobe", return_value=None):
            r = probe_video(v, ffprobe_path=None)
        self.assertFalse(r.ok)
        self.assertIn("ffprobe", r.reason)

    def test_probe_success_parses_fields(self):
        v = self.make_video(self.root)
        calls = []

        def runner(cmd, **kwargs):
            calls.append((cmd, kwargs))
            return _completed(FFPROBE_JSON)

        r = probe_video(v, ffprobe_path="C:/bin/ffprobe.exe", runner=runner)
        self.assertTrue(r.ok, r.reason)
        self.assertEqual((r.width, r.height), (1920, 1080))
        self.assertEqual(r.video_codec, "h264")
        self.assertEqual(r.audio_codec, "aac")
        self.assertEqual(r.duration, 5400.5)
        self.assertEqual(r.container, "matroska")
        self.assertEqual(r.bit_rate, 4800000)
        self.assertEqual(calls[0][0][0], "C:/bin/ffprobe.exe")
        self.assertIn("-show_streams", calls[0][0])

    def test_probe_hides_console_window_on_windows(self):
        v = self.make_video(self.root)
        kwargs_seen = {}

        def runner(cmd, **kwargs):
            kwargs_seen.update(kwargs)
            return _completed(FFPROBE_JSON)

        r = probe_video(v, ffprobe_path="C:/bin/ffprobe.exe", runner=runner)
        self.assertTrue(r.ok, r.reason)
        self.assertTrue(kwargs_seen.get("capture_output"))
        if os.name == "nt":
            flags = int(kwargs_seen.get("creationflags") or 0)
            self.assertTrue(flags & int(subprocess.CREATE_NO_WINDOW),
                            "Windows 下启动 ffprobe 必须隐藏控制台窗口（CREATE_NO_WINDOW）")
        else:
            self.assertNotIn("creationflags", kwargs_seen)

    def test_probe_failures_return_reason_not_raise(self):
        v = self.make_video(self.root)

        def timeout_runner(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, 1)

        def crash_runner(cmd, **kw):
            raise OSError("无法执行")

        r1 = probe_video(v, ffprobe_path="ffprobe", runner=timeout_runner, timeout=3)
        self.assertFalse(r1.ok)
        self.assertIn("超时", r1.reason)
        r2 = probe_video(v, ffprobe_path="ffprobe", runner=crash_runner)
        self.assertFalse(r2.ok)
        self.assertIn("执行失败", r2.reason)
        r3 = probe_video(v, ffprobe_path="ffprobe",
                         runner=lambda *a, **k: _completed("", "Invalid data found\n", rc=1))
        self.assertFalse(r3.ok)
        self.assertIn("Invalid data found", r3.reason)
        r4 = probe_video(v, ffprobe_path="ffprobe",
                         runner=lambda *a, **k: _completed("not json"))
        self.assertFalse(r4.ok)
        r5 = probe_video(v, ffprobe_path="ffprobe", runner=lambda *a, **k: _completed("[]"))
        self.assertFalse(r5.ok)
        r6 = probe_video(v, ffprobe_path="ffprobe", runner=lambda *a, **k: _completed("{}"))
        self.assertTrue(r6.ok)
        self.assertEqual((r6.width, r6.height, r6.duration), (0, 0, 0.0))

    def test_update_media_probe_writes_columns_and_ignores_failed(self):
        wid = self.add_work()
        v = self.make_video(self.root)
        fid = register_media_file(self.store, wid, str(v), task_id=None)
        self.assertTrue(fid)
        self.assertFalse(update_media_probe(self.store, fid, ProbeResult(ok=False, reason="x")))
        row = self.store.query_one("SELECT * FROM media_files WHERE file_id=?", (fid,))
        self.assertEqual(row["width"], 0)
        ok = update_media_probe(self.store, fid, ProbeResult(
            ok=True, width=1920, height=1080, duration=100.5, video_codec="h264",
            audio_codec="aac", container="mp4", bit_rate=123456, raw={"k": "v"}))
        self.assertTrue(ok)
        row = self.store.query_one("SELECT * FROM media_files WHERE file_id=?", (fid,))
        self.assertEqual((row["width"], row["height"], row["video_codec"], row["audio_codec"],
                          row["container"], row["bit_rate"]), (1920, 1080, "h264", "aac", "mp4", 123456))
        self.assertAlmostEqual(row["duration"], 100.5)
        self.assertEqual(json.loads(row["probe_json"]), {"k": "v"})
        self.assertIsInstance(update_media_probe(self.store, "missing-id", ProbeResult(ok=True)), bool)


class SubtitleTests(MediaBase):
    def test_parse_language(self):
        self.assertEqual(subtitles.parse_language("zh"), "zh")
        self.assertEqual(subtitles.parse_language("zh-CN"), "zh")
        self.assertEqual(subtitles.parse_language("chs"), "zh")
        self.assertEqual(subtitles.parse_language("cht"), "zh-Hant")
        self.assertEqual(subtitles.parse_language("eng"), "en")
        self.assertEqual(subtitles.parse_language("ja"), "ja")
        self.assertEqual(subtitles.parse_language(""), "")
        self.assertEqual(subtitles.parse_language("xx"), "xx")
        self.assertEqual(subtitles.parse_language("unknown"), "")

    def test_find_sidecar_subtitles_matches_same_stem_only(self):
        d = self.root / "subs"
        d.mkdir()
        v = self.make_video(d, "Movie.2024.mkv")
        for name in ("Movie.2024.srt", "Movie.2024.zh.ass", "Movie.2024.en.srt",
                     "Movie.2024.chs&eng.vtt", "Other.srt", "Movie.2024-fanart.jpg"):
            (d / name).write_text("sub", encoding="utf-8")
        found = subtitles.find_sidecar_subtitles(v)
        names = sorted(f.path.name for f in found)
        self.assertEqual(names, ["Movie.2024.chs&eng.vtt", "Movie.2024.en.srt",
                                 "Movie.2024.srt", "Movie.2024.zh.ass"])
        by_name = {f.path.name: f for f in found}
        self.assertEqual(by_name["Movie.2024.srt"].language, "")
        self.assertEqual(by_name["Movie.2024.zh.ass"].language, "zh")
        self.assertEqual(by_name["Movie.2024.zh.ass"].format, "ass")
        self.assertEqual(by_name["Movie.2024.en.srt"].language, "en")
        self.assertEqual(by_name["Movie.2024.chs&eng.vtt"].language, "zh-en")

    def test_sync_subtitles_idempotent_and_removes_stale_entries(self):
        wid = self.add_work()
        d = self.root / "lib"
        d.mkdir()
        v = self.make_video(d, "影片.mp4")
        (d / "影片.srt").write_text("srt", encoding="utf-8")
        (d / "影片.zh.ass").write_text("ass", encoding="utf-8")
        fid = register_media_file(self.store, wid, str(v), task_id=None)

        r1 = subtitles.sync_subtitles(self.store, fid, video_path=str(v))
        self.assertEqual(r1, {"added": 2, "removed": 0, "total": 2})
        r2 = subtitles.sync_subtitles(self.store, fid)
        self.assertEqual(r2, {"added": 0, "removed": 0, "total": 2})
        listed = subtitles.list_subtitles(self.store, fid)
        self.assertEqual(sorted(x["path"] for x in listed), [str(d / "影片.srt"), str(d / "影片.zh.ass")])

        (d / "影片.zh.ass").unlink()
        (d / "影片.ja.srt").write_text("ja", encoding="utf-8")
        r3 = subtitles.sync_subtitles(self.store, fid, video_path=str(v))
        self.assertEqual(r3, {"added": 1, "removed": 1, "total": 2})
        self.assertEqual(sorted(Path(x["path"]).name for x in subtitles.list_subtitles(self.store, fid)),
                         ["影片.ja.srt", "影片.srt"])
        # 字幕文件本身未被修改/移动
        self.assertEqual((d / "影片.ja.srt").read_text(encoding="utf-8"), "ja")
        self.assertFalse(subtitles.sync_subtitles(self.store, "", video_path=str(v))["total"])


class DuplicateTests(MediaBase):
    def test_find_exact_duplicates_reports_without_deleting(self):
        d = self.root / "dups"
        a = self.make_video(d, "a.mp4", b"same-content-" * 100)
        b = self.make_video(d, "b.mp4", b"same-content-" * 100)
        c = self.make_video(d, "c.mp4", b"different-" * 100)
        groups = duplicates.find_exact_duplicates([a, b, c])
        self.assertEqual(len(groups), 1)
        self.assertEqual(sorted(p.name for p in groups[0]), ["a.mp4", "b.mp4"])
        for p in (a, b, c):
            self.assertTrue(p.is_file(), "重复检测只读，绝不删除文件")
        self.assertEqual(duplicates.find_exact_duplicates([a, b, c], full_hash=True)[0][0].name, "a.mp4")
        # 非视频扩展名忽略
        (d / "note.txt").write_text("same-content-" * 100, encoding="utf-8")
        self.assertEqual(len(duplicates.find_exact_duplicates([a, b, c, d / "note.txt"])), 1)

    def test_work_versions_same_work_multiple_files(self):
        wid = self.add_work()
        d = self.root / "multi"
        f1 = self.make_video(d, "版本1-1080p.mp4", b"v1" * 1000)
        f2 = self.make_video(d, "版本2-720p.mp4", b"v2" * 1000)
        other = self.add_work("w2", "另一部")
        fid1 = register_media_file(self.store, wid, str(f1), role="primary")
        fid2 = register_media_file(self.store, wid, str(f2), role="alternative")
        register_media_file(self.store, other, str(self.make_video(d, "other.mp4")), role="primary")
        update_media_probe(self.store, fid1, ProbeResult(ok=True, width=1920, height=1080,
                                                         video_codec="h264", container="mp4"))
        update_media_probe(self.store, fid2, ProbeResult(ok=True, width=1280, height=720,
                                                         video_codec="hevc", container="mp4"))
        rows = duplicates.find_work_versions(self.store, wid)
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["file_id"] for r in rows}, {fid1, fid2})
        report = duplicates.build_duplicate_report(self.store, root=d)
        self.assertEqual(report["scanned"], 3)
        self.assertIn(wid, report["work_versions"])
        self.assertNotIn(other, report["work_versions"])
        self.assertEqual(len(report["work_versions"][wid]), 2)
        self.assertTrue(f1.is_file() and f2.is_file())


class AfterScrapeTests(MediaBase):
    def test_after_scrape_success_registers_media_people_subtitles(self):
        wid = self.add_work()
        d = self.root / "lib"
        d.mkdir()
        v = self.make_video(d, "影片.mp4")
        (d / "影片.srt").write_text("srt", encoding="utf-8")
        meta = Metadata(provider="douban", id="1", title="影片", actors=["演员A", "演员B", "演员A"])
        out = after_scrape_success(self.store, 1, str(v), work_id=wid, probe=False, meta=meta)
        self.assertTrue(out["file_id"])
        row = self.store.query_one("SELECT * FROM media_files WHERE file_id=?", (out["file_id"],))
        self.assertEqual(row["work_id"], wid)
        self.assertEqual(row["path"], str(v))
        self.assertEqual(out["subtitles"]["added"], 1)
        # 演员库按精确名关联并保留顺序
        from scrapercraft.people import PeopleManager
        pm = PeopleManager(self.store)
        linked = self.store.query(
            "SELECT p.name, wp.ord FROM work_people wp JOIN people p ON p.person_id=wp.person_id "
            "WHERE wp.work_id=? ORDER BY wp.ord", (wid,)
        )
        self.assertEqual([(r["name"], r["ord"]) for r in linked], [("演员A", 0), ("演员B", 1)])
        self.assertEqual(len(pm.list_people()), 2)

    def test_after_scrape_probe_ok_and_failure_nonfatal(self):
        wid = self.add_work()
        d = self.root / "lib2"
        v = self.make_video(d)
        with mock.patch.object(media_library, "probe_video", return_value=ProbeResult(
                ok=True, width=1280, height=720, video_codec="h264")):
            out = after_scrape_success(self.store, 1, str(v), work_id=wid, probe=True)
        self.assertTrue(out["probe_ok"])
        row = self.store.query_one("SELECT width, height FROM media_files WHERE file_id=?", (out["file_id"],))
        self.assertEqual((row["width"], row["height"]), (1280, 720))
        # 探测失败不影响登记与字幕
        with mock.patch.object(media_library, "probe_video", return_value=ProbeResult(ok=False, reason="无 ffprobe")):
            out2 = after_scrape_success(self.store, 2, str(v), work_id=wid, probe=True)
        self.assertFalse(out2["probe_ok"])
        self.assertEqual(out2["file_id"], out["file_id"], "同一路径复用 media_files 行")
        # 空路径不抛错
        self.assertEqual(after_scrape_success(self.store, 3, "", probe=False)["file_id"], None)


class _EmptyProvider(BaseProvider):
    key = "fake"
    display_name = "测试源"

    def search(self, keyword, limit=20):
        return []

    def fetch_metadata(self, subject_id):
        raise AssertionError("不应抓取详情")

    def download_image(self, url):
        raise AssertionError("不应下载图片")


class IncrementalScanTests(MediaBase):
    def test_scan_incremental_classifies_and_marks_missing_without_deleting(self):
        wid = self.add_work()
        src = self.root / "src"
        out_dir = self.root / "out"
        out_dir.mkdir()
        f_new = self.make_video(src, "new.mp4", b"new-file")
        f_changed = self.make_video(src, "changed.mp4", b"changed-file")
        f_done = self.make_video(src, "done.mp4", b"done-file")
        f_failed = self.make_video(src, "failed.mp4", b"failed-file")
        output_file = out_dir / "done.mp4"
        output_file.write_bytes(b"organized")

        def stat(p):
            st = p.stat()
            return int(st.st_size), float(st.st_mtime)

        s, m = stat(f_changed)
        self.store.insert_task(str(f_changed), source_dir=str(src), file_size=1, file_mtime=m + 5)
        s, m = stat(f_done)
        tid = self.store.insert_task(str(f_done), source_dir=str(src), file_size=s, file_mtime=m)
        self.store.update_task(tid, status="success", output_path=str(output_file))
        s, m = stat(f_failed)
        self.store.insert_task(str(f_failed), source_dir=str(src), file_size=s, file_mtime=m,
                               status="failed")
        missing_target = out_dir / "已删除.mp4"
        fid_missing = register_media_file(self.store, wid, str(missing_target), status="active")
        # 已存在但标记 missing 的记录在文件重新出现后恢复 active
        vanished = out_dir / "重新出现.mp4"
        fid_back = register_media_file(self.store, wid, str(vanished), status="missing")

        report = scan_incremental(self.store, [src], output_dir=str(out_dir))
        norm = lambda p: os.path.normpath(os.path.abspath(str(p)))
        self.assertEqual(report.scanned, 4)
        self.assertEqual([norm(p) for p in report.new], [norm(f_new)])
        self.assertEqual([norm(p) for p in report.changed], [norm(f_changed)])
        self.assertEqual([norm(p) for p in report.unchanged], [norm(f_done)])
        self.assertEqual([norm(p) for p in report.pending], [norm(f_failed)])
        self.assertEqual({norm(p) for p in report.missing_files},
                         {norm(missing_target), norm(vanished)})
        row = self.store.query_one("SELECT status FROM media_files WHERE file_id=?", (fid_missing,))
        self.assertEqual(row["status"], "missing")
        row_back = self.store.query_one("SELECT status FROM media_files WHERE file_id=?", (fid_back,))
        self.assertEqual(row_back["status"], "missing")
        self.assertEqual(report.to_dict()["counts"],
                         {"new": 1, "changed": 1, "pending": 1, "unchanged": 1, "missing": 2})
        # 只读扫描：所有视频文件原样保留
        for p in (f_new, f_changed, f_done, f_failed, output_file):
            self.assertTrue(p.is_file())

    def test_process_incremental_empty_and_single_file(self):
        from scrapercraft.media_library import process_incremental, ScanReport
        empty = process_incremental(self.store, _EmptyProvider(), str(self.root / "out"), ScanReport())
        self.assertEqual(empty["total"], 0)
        src = self.root / "inc"
        v = self.make_video(src, "NEW-001.mp4", b"incremental-video")
        report = ScanReport(new=[str(v)])
        res = process_incremental(self.store, _EmptyProvider(), str(self.root / "out"), report)
        self.assertEqual(res["total"], 1)
        row = self.store.get_by_path(os.path.normpath(os.path.abspath(str(v))))
        self.assertIsNotNone(row)
        self.assertEqual(row["status"], "unmatched")
        self.assertTrue(v.is_file())


if __name__ == "__main__":
    unittest.main()
