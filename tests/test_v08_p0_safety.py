# -*- coding: utf-8 -*-
"""P0 视频文件安全修复测试（离线故障注入）。

覆盖计划 v1.0.0 §2.5 失败矩阵与 §2.0 全局审查：
- 同盘/跨盘移动的后置校验失败不删除唯一副本（旧 D1/D2）；
- 移动后回滚失败不清理含视频的目标目录（旧 D3）；
- 覆盖模式回滚失败不删除新片/不覆盖备份（旧 D4）；
- 删源失败且源状态不确定时保留双份（旧 D5）；
- 断盘、权限异常、磁盘空间不足、目标校验失败、回滚失败、取消/暂停、崩溃点；
- 资源写入覆盖不触碰视频、资源写入器拒绝视频扩展名；
- 全仓破坏性调用 AST 静态白名单检查。
"""

from __future__ import annotations

import ast
import builtins
import errno
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for _p in (str(BASE), str(TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from PIL import Image  # noqa: E402

from scrapercraft import engine, images, nfo, organizer, report  # noqa: E402
from scrapercraft.models import Metadata  # noqa: E402
from scrapercraft.organizer import (  # noqa: E402
    FAIL_CONFLICT,
    FAIL_MOVE,
    MoveCancelled,
    MoveError,
    OrganizeOutcome,
    organize_video,
)
from test_v04 import make_meta  # noqa: E402
from test_v06 import V06Base  # noqa: E402


def _video_files_under(root: Path):
    return [p for p in Path(root).rglob("*") if p.is_file() and p.suffix.lower() in {".mkv", ".mp4"}]


class P0MoveFileTests(V06Base):
    def _mkbig(self, name="大影片.mkv", mb=9) -> Path:
        return self.mkvideo(name, os.urandom(mb * 1024 * 1024))

    def test_same_volume_post_verify_fail_keeps_only_copy(self):
        src = self.mkvideo("同盘校验失败.mkv", b"only-copy-data")
        dst_dir = self.root / "dst"
        dst_dir.mkdir()
        dst = dst_dir / "同盘校验失败.mkv"
        with mock.patch.object(organizer, "_verify_copy", return_value=["模拟指纹不一致"]):
            with self.assertRaises(MoveError) as ctx:
                organizer._move_file(src, dst)
        err = ctx.exception
        self.assertTrue(err.source_deleted)
        self.assertTrue(err.target_exists)
        self.assertFalse(err.target_verified)
        self.assertTrue(err.target_is_only_copy)
        self.assertEqual(err.stage, "verify_after_move")
        self.assertFalse(src.exists(), "同盘替换后源已不存在")
        self.assertTrue(dst.is_file(), "目标为唯一副本，必须保留")
        self.assertEqual(dst.read_bytes(), b"only-copy-data")

    def test_same_volume_rename_false_but_target_valid_is_success(self):
        src = self.mkvideo("已移动.mkv", b"moved-data")
        dst_dir = self.root / "dst"
        dst_dir.mkdir()
        dst = dst_dir / "已移动.mkv"

        def moved_but_false(a, b):
            os.replace(str(a), str(b))
            return False

        events = []
        with mock.patch.object(organizer, "_fast_rename", side_effect=moved_but_false):
            organizer._move_file(src, dst, on_progress=lambda d, t: events.append((d, t)))
        self.assertFalse(src.exists())
        self.assertEqual(dst.read_bytes(), b"moved-data")
        self.assertTrue(events)

    def test_same_volume_rename_false_source_missing_target_invalid_keeps_target(self):
        src = self.mkvideo("异常.mkv", b"orig")
        dst_dir = self.root / "dst"
        dst_dir.mkdir()
        dst = dst_dir / "异常.mkv"

        def create_corrupt_target_and_remove_source(a, b):
            # 模拟同盘替换“部分完成且结果异常”：源消失、目标内容校验不通过
            Path(b).write_bytes(b"corrupt!")
            Path(a).unlink()
            return False

        with mock.patch.object(organizer, "_fast_rename", side_effect=create_corrupt_target_and_remove_source):
            with self.assertRaises(MoveError) as ctx:
                organizer._move_file(src, dst)
        err = ctx.exception
        self.assertTrue(err.source_deleted)
        self.assertTrue(err.target_exists)
        self.assertTrue(err.target_is_only_copy)
        self.assertTrue(dst.exists(), "校验失败的目标也要保留，交由人工处理")
        self.assertFalse(src.exists())

    def test_wrong_existing_destination_refused(self):
        src = self.mkvideo("源.mkv", b"source-data")
        dst = self.root / "dst.mkv"
        dst.write_bytes(b"existing-data")
        with self.assertRaises(FileExistsError):
            organizer._move_file(src, dst)
        self.assertEqual(src.read_bytes(), b"source-data")
        self.assertEqual(dst.read_bytes(), b"existing-data")

    def test_cross_volume_cancel_keeps_source_and_cleans_part(self):
        src = self._mkbig("取消.mkv")
        dst_dir = self.root / "dst"
        dst_dir.mkdir()
        dst = dst_dir / "取消.mkv"
        state = {"cancel": False}

        def on_progress(_d, _t):
            state["cancel"] = True

        with mock.patch.object(organizer, "_fast_rename", return_value=False):
            with self.assertRaises(MoveCancelled):
                organizer._move_file(src, dst, on_progress=on_progress,
                                     cancel=lambda: state["cancel"])
        self.assertTrue(src.is_file())
        self.assertFalse(dst.exists())
        self.assertEqual([p.name for p in dst_dir.iterdir()], [])

    def test_cross_volume_free_space_precheck_keeps_source(self):
        src = self.mkvideo("空间不足.mkv", b"x" * (2 * 1024 * 1024))
        dst_dir = self.root / "dst"
        dst_dir.mkdir()
        dst = dst_dir / "空间不足.mkv"
        fake = type("U", (), {"total": 10**9, "used": 10**9, "free": 1024})()
        with mock.patch.object(organizer, "_fast_rename", return_value=False), \
                mock.patch.object(organizer.shutil, "disk_usage", return_value=fake):
            with self.assertRaises(OSError) as ctx:
                organizer._move_file(src, dst)
        self.assertIn("剩余空间不足", str(ctx.exception))
        self.assertTrue(src.is_file())
        self.assertFalse(dst.exists())
        self.assertEqual([p.name for p in dst_dir.iterdir()], [])

    def _patch_organizer_open(self, src: Path, tmp: Path, *, mode: str):
        """在 organizer 模块命名空间注入 open 包装，模拟复制期间的读盘/写盘故障。"""
        real_open = builtins.open
        state = {"src_opens": 0}

        class _DisconnectReader:
            def __init__(self, fh):
                self._fh = fh
                self._reads = 0

            def read(self, n=-1):
                self._reads += 1
                if self._reads >= 2:
                    raise OSError(errno.EIO, "Input/output error")
                return self._fh.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self._fh.close()
                return False

        class _EnospcWriter:
            def __init__(self, fh):
                self._fh = fh
                self._writes = 0

            def write(self, data):
                if self._writes >= 1:
                    raise OSError(errno.ENOSPC, "No space left on device")
                self._writes += 1
                return self._fh.write(data)

            def __getattr__(self, name):
                return getattr(self._fh, name)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                self._fh.close()
                return False

        def fake_open(file, open_mode="r", *a, **kw):
            fh = real_open(file, open_mode, *a, **kw)
            try:
                p = Path(str(file))
            except Exception:  # noqa: BLE001
                return fh
            if mode == "read_error" and p == Path(src) and "r" in open_mode:
                state["src_opens"] += 1
                if state["src_opens"] >= 2:  # 第一次用于指纹，第二次用于复制
                    return _DisconnectReader(fh)
            if mode == "enospc" and p == Path(tmp) and "w" in open_mode:
                return _EnospcWriter(fh)
            return fh

        return mock.patch.object(organizer, "open", side_effect=fake_open, create=True)

    def test_cross_volume_source_disconnect_during_copy_keeps_source(self):
        src = self._mkbig("断盘.mkv")
        dst_dir = self.root / "dst"
        dst_dir.mkdir()
        dst = dst_dir / "断盘.mkv"
        tmp = dst.with_name(dst.name + ".part")
        with mock.patch.object(organizer, "_fast_rename", return_value=False), \
                self._patch_organizer_open(src, tmp, mode="read_error"):
            with self.assertRaises(MoveError) as ctx:
                organizer._move_file(src, dst)
        self.assertEqual(ctx.exception.stage, "copy")
        self.assertFalse(ctx.exception.source_deleted)
        self.assertTrue(src.is_file(), "源盘读取中断：源文件必须保留")
        self.assertEqual(src.stat().st_size, 9 * 1024 * 1024)
        self.assertFalse(dst.exists())
        self.assertFalse(tmp.exists())

    def test_cross_volume_disk_full_during_copy_cleans_part_keeps_source(self):
        src = self._mkbig("磁盘满.mkv")
        dst_dir = self.root / "dst"
        dst_dir.mkdir()
        dst = dst_dir / "磁盘满.mkv"
        tmp = dst.with_name(dst.name + ".part")
        with mock.patch.object(organizer, "_fast_rename", return_value=False), \
                self._patch_organizer_open(src, tmp, mode="enospc"):
            with self.assertRaises(MoveError) as ctx:
                organizer._move_file(src, dst)
        self.assertEqual(ctx.exception.stage, "copy")
        self.assertTrue(src.is_file(), "目标盘写满：源文件必须保留")
        self.assertFalse(dst.exists())
        self.assertFalse(tmp.exists(), ".part 临时文件应清理")
        self.assertEqual([p.name for p in dst_dir.iterdir()], [])

    def test_cross_volume_part_fingerprint_mismatch_keeps_source(self):
        src = self.mkvideo("坏副本.mkv", b"payload" * 1000)
        dst_dir = self.root / "dst"
        dst_dir.mkdir()
        dst = dst_dir / "坏副本.mkv"
        with mock.patch.object(organizer, "_fast_rename", return_value=False), \
                mock.patch.object(organizer, "_file_fingerprint", side_effect=["good", "bad"]):
            with self.assertRaises(MoveError) as ctx:
                organizer._move_file(src, dst)
        self.assertEqual(ctx.exception.stage, "verify_part")
        self.assertTrue(src.is_file())
        self.assertFalse(dst.exists())
        self.assertFalse(dst.with_name(dst.name + ".part").exists())

    def test_cross_volume_replace_failure_keeps_source(self):
        src = self.mkvideo("替换失败.mkv", b"payload" * 5000)
        dst_dir = self.root / "dst"
        dst_dir.mkdir()
        dst = dst_dir / "替换失败.mkv"
        with mock.patch.object(organizer, "_fast_rename", return_value=False), \
                mock.patch.object(organizer.os, "replace", side_effect=OSError("replace denied")):
            with self.assertRaises(MoveError) as ctx:
                organizer._move_file(src, dst)
        self.assertEqual(ctx.exception.stage, "replace_part")
        self.assertTrue(src.is_file())
        self.assertFalse(dst.exists())
        self.assertFalse(dst.with_name(dst.name + ".part").exists())

    def test_cross_volume_post_replace_verify_fail_keeps_source_and_target(self):
        src = self.mkvideo("定稿校验.mkv", b"payload" * 5000)
        dst_dir = self.root / "dst"
        dst_dir.mkdir()
        dst = dst_dir / "定稿校验.mkv"
        # 调用顺序：源指纹 -> .part 指纹 -> 目标 post-verify 指纹
        with mock.patch.object(organizer, "_fast_rename", return_value=False), \
                mock.patch.object(organizer, "_file_fingerprint", side_effect=["good", "good", "bad"]):
            with self.assertRaises(MoveError) as ctx:
                organizer._move_file(src, dst)
        err = ctx.exception
        self.assertEqual(err.stage, "post_verify")
        self.assertFalse(err.source_deleted)
        self.assertTrue(err.target_exists)
        self.assertTrue(src.is_file(), "删源前目标校验失败：源文件必须保留")
        self.assertTrue(dst.is_file(), "已生成的目标保留，不自动删除视频")
        self.assertEqual(dst.read_bytes(), b"payload" * 5000)
        self.assertFalse(dst.with_name(dst.name + ".part").exists())

    def test_unlink_source_permission_error_keeps_verified_source(self):
        src = self.mkvideo("删源拒绝.mkv", b"payload" * 5000)
        dst_dir = self.root / "dst"
        dst_dir.mkdir()
        dst = dst_dir / "删源拒绝.mkv"
        orig_unlink = Path.unlink

        def fake_unlink(self_path, *a, **kw):
            if Path(self_path) == src:
                raise PermissionError("源文件被拒绝删除")
            return orig_unlink(self_path, *a, **kw)

        with mock.patch.object(organizer, "_fast_rename", return_value=False), \
                mock.patch.object(Path, "unlink", fake_unlink):
            with self.assertRaises(MoveError) as ctx:
                organizer._move_file(src, dst)
        err = ctx.exception
        self.assertEqual(err.stage, "unlink_source")
        self.assertFalse(err.source_deleted)
        self.assertFalse(err.target_is_only_copy)
        self.assertTrue(src.is_file(), "源删除失败且源完好：源文件保留")
        self.assertEqual(src.read_bytes(), b"payload" * 5000)
        self.assertFalse(dst.exists(), "源确认完好时目标副本应撤销")

    def test_unlink_source_uncertain_state_keeps_both_copies(self):
        src = self.mkvideo("删源不确定.mkv", b"payload" * 5000)
        dst_dir = self.root / "dst"
        dst_dir.mkdir()
        dst = dst_dir / "删源不确定.mkv"
        orig_unlink = Path.unlink

        def fake_unlink(self_path, *a, **kw):
            if Path(self_path) == src:
                orig_unlink(self_path, *a, **kw)
                raise OSError("unlink reported error after removing")
            return orig_unlink(self_path, *a, **kw)

        with mock.patch.object(organizer, "_fast_rename", return_value=False), \
                mock.patch.object(Path, "unlink", fake_unlink):
            with self.assertRaises(MoveError) as ctx:
                organizer._move_file(src, dst)
        err = ctx.exception
        self.assertEqual(err.stage, "unlink_source")
        self.assertTrue(err.target_is_only_copy)
        self.assertFalse(src.exists())
        self.assertTrue(dst.is_file(), "源状态不确定时绝不删除目标副本")
        self.assertEqual(dst.read_bytes(), b"payload" * 5000)

    def test_crash_after_replace_before_unlink_keeps_both_copies(self):
        src = self.mkvideo("崩溃1.mkv", b"crash-data" * 1000)
        dst_dir = self.root / "dst"
        dst_dir.mkdir()
        dst = dst_dir / "崩溃1.mkv"
        with mock.patch.object(organizer, "_fast_rename", return_value=False), \
                mock.patch.object(organizer, "_safe_unlink_source", side_effect=KeyboardInterrupt("模拟崩溃")):
            with self.assertRaises(KeyboardInterrupt):
                organizer._move_file(src, dst)
        self.assertTrue(src.is_file(), "删源前崩溃：源文件保留")
        self.assertTrue(dst.is_file(), "目标副本保留")
        self.assertEqual(src.read_bytes(), dst.read_bytes())

    def test_crash_after_unlink_keeps_target(self):
        src = self.mkvideo("崩溃2.mkv", b"crash-data" * 1000)
        dst_dir = self.root / "dst"
        dst_dir.mkdir()
        dst = dst_dir / "崩溃2.mkv"
        real_unlink = organizer._safe_unlink_source

        def unlink_then_crash(*args, **kwargs):
            real_unlink(*args, **kwargs)
            raise KeyboardInterrupt("模拟删源后崩溃")

        with mock.patch.object(organizer, "_fast_rename", return_value=False), \
                mock.patch.object(organizer, "_safe_unlink_source", side_effect=unlink_then_crash):
            with self.assertRaises(KeyboardInterrupt):
                organizer._move_file(src, dst)
        self.assertFalse(src.exists())
        self.assertTrue(dst.is_file(), "删源后崩溃：目标为唯一副本，必须保留")
        self.assertEqual(dst.read_bytes(), b"crash-data" * 1000)


class P0OrganizeTests(V06Base):
    def test_organize_same_volume_post_verify_fail_keeps_target_only_copy(self):
        video = self.mkvideo("影片标题.mkv", b"unique-video-data")
        provider = self.provider(title="影片标题")
        with mock.patch.object(organizer, "_verify_copy", return_value=["模拟同盘后置校验失败"]):
            outcome = organize_video(provider, make_meta(title="影片标题"), video, self.out)
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.reason, FAIL_MOVE)
        target = self.out / "演员A" / "影片标题"
        target_video = target / "影片标题.mkv"
        self.assertFalse(video.exists())
        self.assertTrue(target_video.is_file(), "唯一副本绝不能被清理（旧 D1）")
        self.assertEqual(target_video.read_bytes(), b"unique-video-data")
        self.assertTrue(outcome.target_preserved)
        self.assertTrue(outcome.target_has_only_copy)
        self.assertFalse(outcome.source_preserved)
        self.assertIn(str(target_video), outcome.detail)

    def test_organize_cross_volume_post_verify_fail_keeps_source_and_target(self):
        video = self.mkvideo("双份保留.mkv", b"stream-video" * 2000)
        provider = self.provider(title="双份保留")
        # organize 步骤 1 取指纹(1)；_move_file 源(2)、.part(3)、目标 post-verify(4) 失败
        with mock.patch.object(organizer, "_fast_rename", return_value=False), \
                mock.patch.object(organizer, "_file_fingerprint",
                                  side_effect=["good", "good", "good", "bad"]):
            outcome = organize_video(provider, make_meta(title="双份保留"), video, self.out)
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.reason, FAIL_MOVE)
        target_dir = self.out / "演员A" / "双份保留"
        target_video = target_dir / "双份保留.mkv"
        self.assertTrue(video.is_file(), "源文件必须保留")
        self.assertTrue(target_video.is_file(), "目标文件保留，不自动删除视频")
        self.assertEqual(video.read_bytes(), target_video.read_bytes())
        self.assertTrue(outcome.source_preserved)
        self.assertTrue(outcome.target_preserved)
        self.assertFalse(outcome.target_has_only_copy)

    def test_organize_permission_error_creating_output_keeps_source(self):
        video = self.mkvideo("权限.mkv", b"perm-data")
        provider = self.provider(title="权限")
        with mock.patch.object(Path, "mkdir", side_effect=PermissionError("拒绝访问")):
            outcome = organize_video(provider, make_meta(title="权限"), video, self.out)
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.reason, FAIL_MOVE)
        self.assertTrue(video.is_file())
        self.assertEqual(video.read_bytes(), b"perm-data")
        self.assertIn("源文件保留", outcome.detail)

    def test_organize_move_error_with_partial_target_keeps_both(self):
        video = self.mkvideo("部分目标.mkv", b"source-bytes")
        provider = self.provider(title="部分目标")
        target_dir = self.out / "演员A" / "部分目标"

        def fake_move(src, dst, **kwargs):
            Path(dst).parent.mkdir(parents=True, exist_ok=True)
            Path(dst).write_bytes(Path(src).read_bytes())
            raise MoveError("模拟写入后失败", stage="copy",
                            source_deleted=False, target_exists=True, target_verified=False)

        with mock.patch.object(organizer, "_move_file", side_effect=fake_move):
            outcome = organize_video(provider, make_meta(title="部分目标"), video, self.out)
        self.assertFalse(outcome.ok)
        target_video = target_dir / "部分目标.mkv"
        self.assertTrue(video.is_file())
        self.assertTrue(target_video.is_file(), "目标目录含视频时禁止清理")
        self.assertTrue(outcome.source_preserved)
        self.assertTrue(outcome.target_preserved)
        self.assertIn(str(target_video), outcome.detail)

    def test_rollback_failure_never_cleans_target_dir(self):
        """旧 D3：校验失败 + 回滚移动也失败时，目标唯一副本必须保留。"""
        video = self.mkvideo("回滚失败.mkv", b"rollback-fail-data")
        provider = self.provider(title="回滚失败")
        target_dir = self.out / "演员A" / "回滚失败"
        target_video = target_dir / "回滚失败.mkv"
        real_move = organizer._move_file
        calls = {"n": 0}

        def move_then_fail(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return real_move(*args, **kwargs)
            raise OSError("源盘断开，回滚失败")

        with mock.patch.object(organizer, "_verify_target", return_value=["模拟 NFO 损坏"]), \
                mock.patch.object(organizer, "_move_file", side_effect=move_then_fail):
            outcome = organize_video(provider, make_meta(title="回滚失败"), video, self.out)

        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.reason, FAIL_MOVE)
        self.assertFalse(outcome.rollback)
        self.assertFalse(video.exists())
        self.assertTrue(target_video.is_file(), "回滚失败时目标唯一副本必须保留（旧 D3 缺陷）")
        self.assertEqual(target_video.read_bytes(), b"rollback-fail-data")
        self.assertTrue((target_dir / "movie.nfo").is_file())
        self.assertTrue(outcome.target_preserved)
        self.assertTrue(outcome.target_has_only_copy)
        self.assertFalse(outcome.source_preserved)
        self.assertIn("回滚失败", outcome.detail)
        self.assertIn(str(target_dir), outcome.detail)
        self.assertTrue(target_dir.is_dir())

    def test_rollback_success_removes_target_and_restores_source(self):
        video = self.mkvideo("回滚成功.mkv", b"rollback-ok")
        provider = self.provider(title="回滚成功")
        with mock.patch.object(organizer, "_verify_target", return_value=["模拟 NFO 损坏"]):
            outcome = organize_video(provider, make_meta(title="回滚成功"), video, self.out)
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.reason, FAIL_MOVE)
        self.assertTrue(outcome.rollback)
        self.assertTrue(outcome.rollback_verified)
        self.assertTrue(video.is_file())
        self.assertEqual(video.read_bytes(), b"rollback-ok")
        self.assertFalse((self.out / "演员A" / "回滚成功").exists())
        self.assertFalse((self.out / "演员A").exists())
        self.assertIn("回滚", outcome.detail)

    def test_overwrite_rollback_failure_keeps_new_target_and_backup(self):
        """旧 D4：覆盖模式 + 回滚失败时，不能先删新目录再恢复旧备份。"""
        video = self.mkvideo("覆盖回滚.mkv", b"new-movie-data")
        old = self.out / "演员A" / "覆盖回滚"
        old.mkdir(parents=True)
        (old / "old.txt").write_bytes(b"old-content")
        provider = self.provider(title="覆盖回滚")
        real_move = organizer._move_file
        calls = {"n": 0}

        def move_then_fail(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return real_move(*args, **kwargs)
            raise OSError("回滚时源盘不可用")

        with mock.patch.object(organizer, "_verify_target", return_value=["模拟校验失败"]), \
                mock.patch.object(organizer, "_move_file", side_effect=move_then_fail):
            outcome = organize_video(provider, make_meta(title="覆盖回滚"), video, self.out,
                                     conflict_policy="overwrite")
        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.reason, FAIL_MOVE)
        self.assertFalse(outcome.rollback)
        new_target_video = old / "覆盖回滚.mkv"
        self.assertTrue(new_target_video.is_file(), "新片唯一副本必须保留（旧 D4 缺陷）")
        self.assertEqual(new_target_video.read_bytes(), b"new-movie-data")
        backups = [p for p in (self.out / "演员A").iterdir() if p.name.startswith(".覆盖回滚.bak-")]
        self.assertEqual(len(backups), 1, "旧目录备份必须保留")
        self.assertEqual((backups[0] / "old.txt").read_bytes(), b"old-content")
        self.assertIn("旧目录备份位于", outcome.detail)
        self.assertTrue(outcome.target_preserved)
        self.assertTrue(outcome.target_has_only_copy)

    def test_overwrite_rollback_success_restores_old_folder(self):
        video = self.mkvideo("覆盖恢复.mkv", b"new-video")
        old = self.out / "演员A" / "覆盖恢复"
        old.mkdir(parents=True)
        (old / "old.txt").write_bytes(b"old-content")
        provider = self.provider(title="覆盖恢复")
        with mock.patch.object(organizer, "_verify_target", return_value=["模拟校验失败"]):
            outcome = organize_video(provider, make_meta(title="覆盖恢复"), video, self.out,
                                     conflict_policy="overwrite")
        self.assertFalse(outcome.ok)
        self.assertTrue(outcome.rollback)
        self.assertTrue(video.is_file())
        self.assertEqual(video.read_bytes(), b"new-video")
        self.assertEqual((old / "old.txt").read_bytes(), b"old-content")
        self.assertFalse((old / "覆盖恢复.mkv").exists())
        names = [p.name for p in (self.out / "演员A").iterdir()]
        self.assertEqual(names, ["覆盖恢复"], "恢复后不应残留 .bak 备份目录")

    def test_overwrite_backup_modified_is_retained_not_deleted(self):
        video = self.mkvideo("备份保护.mkv", b"new-video")
        old = self.out / "演员A" / "备份保护"
        old.mkdir(parents=True)
        (old / "old.txt").write_bytes(b"old-content")
        provider = self.provider(title="备份保护")
        snapshots = iter([[("sentinel-a",)], [("sentinel-b",)]])

        def fake_snapshot(_path):
            return next(snapshots)

        with mock.patch.object(organizer, "_snapshot_dir", side_effect=fake_snapshot):
            outcome = organize_video(provider, make_meta(title="备份保护"), video, self.out,
                                     conflict_policy="overwrite")
        self.assertTrue(outcome.ok, outcome.detail)
        backups = [p for p in (self.out / "演员A").iterdir() if p.name.startswith(".备份保护.bak-")]
        self.assertEqual(len(backups), 1, "备份快照不一致时不得删除旧目录备份")
        self.assertEqual((backups[0] / "old.txt").read_bytes(), b"old-content")
        self.assertTrue((old / "备份保护.mkv").is_file())

    def test_organize_crash_after_unlink_preserves_target(self):
        video = self.mkvideo("崩溃整理.mkv", b"crash-organize")
        provider = self.provider(title="崩溃整理")
        real_unlink = organizer._safe_unlink_source

        def unlink_then_crash(*args, **kwargs):
            real_unlink(*args, **kwargs)
            raise KeyboardInterrupt("模拟删源后崩溃")

        with mock.patch.object(organizer, "_fast_rename", return_value=False), \
                mock.patch.object(organizer, "_safe_unlink_source", side_effect=unlink_then_crash):
            with self.assertRaises(KeyboardInterrupt):
                organize_video(provider, make_meta(title="崩溃整理"), video, self.out)
        target_video = self.out / "演员A" / "崩溃整理" / "崩溃整理.mkv"
        self.assertFalse(video.exists())
        self.assertTrue(target_video.is_file(), "异常退出后目标唯一副本必须保留")
        self.assertEqual(target_video.read_bytes(), b"crash-organize")
        leftover_stage = [p for p in Path(tempfile.gettempdir()).glob("emby_stage_*")]
        # 仅验证既有 staging 不会含视频；不强制要求清理系统临时目录中的旧目录
        for stage in leftover_stage:
            self.assertFalse(_video_files_under(stage), "暂存目录不应出现视频文件：%s" % stage)


class P0GlobalGuardTests(V06Base):
    def test_engine_write_assets_overwrite_does_not_touch_video(self):
        folder = self.root / "overwrite_guard"
        folder.mkdir()
        video = folder / "覆盖测试.mp4"
        video.write_bytes(b"original-video-bytes")
        st_before = video.stat()
        provider = self.provider(title="覆盖测试")
        meta = make_meta(title="覆盖测试", actors=["演员A"], mid="1")
        # 先写入一次资源，再以 overwrite=True 覆盖资源
        engine.write_assets(provider, meta, folder, overwrite=True)
        engine.write_assets(provider, meta, folder, overwrite=True)
        self.assertTrue(video.is_file())
        self.assertEqual(video.read_bytes(), b"original-video-bytes")
        st_after = video.stat()
        self.assertEqual((st_after.st_size, st_after.st_mtime_ns), (st_before.st_size, st_before.st_mtime_ns))
        self.assertTrue((folder / "覆盖测试-poster.jpg").is_file())

    def test_resource_writers_refuse_video_extensions(self):
        folder = self.root / "writer_guard"
        folder.mkdir()
        meta = make_meta(title="写入保护", actors=["演员A"], mid="1")
        for name, call in [
            ("保护.mp4", lambda p: nfo.write_nfo(meta, p)),
            ("保护.mkv", lambda p: images.save_jpeg(Image.new("RGB", (10, 10), "red"), p)),
            ("保护.avi", lambda p: report.export_failures_csv(p, [])),
        ]:
            target = folder / name
            target.write_bytes(b"VIDEO-DATA")
            with self.assertRaises(ValueError):
                call(target)
            self.assertEqual(target.read_bytes(), b"VIDEO-DATA", "拒绝写入时原文件必须保持不变：%s" % name)

    def test_cleanup_target_refuses_directory_with_video(self):
        target = self.root / "guarded" / "演员A" / "影片"
        target.mkdir(parents=True)
        vid = target / "keep.mkv"
        vid.write_bytes(b"only-video-copy")
        ok = organizer._safe_cleanup_target(target, self.root / "guarded", "演员A")
        self.assertFalse(ok)
        self.assertTrue(vid.is_file(), "含视频的目标目录禁止清理")
        self.assertEqual(vid.read_bytes(), b"only-video-copy")

    def test_safe_cleanup_allows_resource_only_directory(self):
        actor_dir = self.root / "guarded2" / "演员A"
        target = actor_dir / "影片"
        target.mkdir(parents=True)
        (target / "movie.nfo").write_text("<movie/>", encoding="utf-8")
        ok = organizer._safe_cleanup_target(target, self.root / "guarded2", "演员A")
        self.assertTrue(ok)
        self.assertFalse(target.exists())
        self.assertFalse(actor_dir.exists(), "空演员目录可一并清理")

    def test_staging_cleanup_refuses_directory_containing_video(self):
        stage = self.root / "emby_stage_guard"
        stage.mkdir()
        (stage / "movie.nfo").write_text("<movie/>", encoding="utf-8")
        vid = stage / "unexpected-video.mkv"
        vid.write_bytes(b"unique-video-in-staging")
        ok = organizer._safe_remove_staging(stage)
        self.assertFalse(ok)
        self.assertTrue(vid.is_file(), "暂存目录含视频时禁止清理")
        self.assertEqual(vid.read_bytes(), b"unique-video-in-staging")

    def test_no_unguarded_video_destructive_calls(self):
        """静态扫描全仓文件系统破坏性调用，必须位于白名单（见计划 2.0.2）。"""
        allowed = {
            ("cache.py", "_remove", "unlink"),
            ("cache.py", "clear", "unlink"),
            ("cache.py", "set", "replace"),
            ("config.py", "save", "replace"),
            ("images.py", "save_jpeg", "replace"),
            ("nfo.py", "write_nfo", "replace"),
            ("nfo.py", "update_nfo", "replace"),
            ("nfo.py", "merge_probe_into_nfo", "replace"),
            # 旧 NFO 标题番号批量修复：只改写 title/sorttitle 并原子替换 .nfo
            ("nfo.py", "repair_legacy_nfo_titles", "replace"),
            ("operations.py", "_unlink_asset", "unlink"),
            ("operations.py", "discard_part", "unlink"),
            ("report.py", "export_failures_csv", "replace"),
            ("providers/loader.py", "import_plugin_file", "copy2"),
            # 只读复制浏览器 Cookie 数据库副本到临时目录，不修改浏览器或媒体文件
            ("browser_cookies.py", "_read_cookie_file", "copy2"),
            # 仅清理模型下载失败时残留的 .part 临时文件，不触碰影片或媒体文件
            ("translator.py", "download_model", "unlink"),
            # 中文路径下 sentencepiece 打不开词表，只读复制一份到 ASCII 临时目录
            ("translator.py", "_sp_model_path", "copy2"),
            ("organizer.py", "_fast_rename", "replace"),
            ("organizer.py", "_move_file", "replace"),
            ("organizer.py", "_move_file", "unlink"),
            ("organizer.py", "_discard_tmp", "unlink"),
            ("organizer.py", "_safe_unlink_source", "unlink"),
            ("organizer.py", "_safe_cleanup_target", "rmtree"),
            ("organizer.py", "_safe_remove_staging", "rmtree"),
            ("organizer.py", "_backup_existing", "replace"),
            ("organizer.py", "restore_backup", "replace"),
            ("organizer.py", "organize_video", "move"),
            ("organizer.py", "organize_video", "rmtree"),
            # 手工裁切区域持久化：仅原子替换 data/poster_crops.json，不触碰影片
            ("poster_crops.py", "_save", "replace"),
            # 手工裁切覆盖旧 poster.jpg 前先备份到 data/poster_backups，不触碰影片
            ("gui.py", "_write_cropped_poster_to_library", "copy2"),
            # 源目录关键词清理：仅在整理成功后把匹配杂项移入 data/auto_deleted 回收站（可恢复），跳过视频/字幕/NFO/海报
            ("source_cleanup.py", "quarantine_files", "move"),
        }
        dangerous = {"unlink", "rmtree", "remove", "rename", "move", "copy", "copy2", "copytree"}
        root = BASE / "scrapercraft"
        offenders = []
        for path in sorted(root.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            rel = path.relative_to(root).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            stack = []

            class Visitor(ast.NodeVisitor):
                def visit_FunctionDef(self, node):  # noqa: N802
                    stack.append(node.name)
                    self.generic_visit(node)
                    stack.pop()

                visit_AsyncFunctionDef = visit_FunctionDef

                def visit_Call(self, node):  # noqa: N802
                    func = node.func
                    attr = None
                    if isinstance(func, ast.Attribute):
                        attr = func.attr
                        receiver = func.value
                        receiver_name = receiver.id if isinstance(receiver, ast.Name) else None
                        if attr == "replace":
                            # 仅 os.replace 视为危险 replace（避免 str.replace 误报）
                            attr = "replace" if receiver_name == "os" else None
                        elif attr in {"unlink", "rmtree"}:
                            pass  # 任何对象的 unlink/rmtree 都登记
                        elif attr in {"move", "copy", "copy2", "copytree", "remove", "rename"}:
                            # 仅 os/shutil 模块调用视为文件系统操作（排除 list.remove / Image.copy 等）
                            if receiver_name not in ("os", "shutil"):
                                attr = None
                    if attr in dangerous:
                        enclosing = stack[-1] if stack else "<module>"
                        key = (rel, enclosing, attr)
                        if key not in allowed:
                            offenders.append("%s:%d in %s(): %s" % (rel, node.lineno, enclosing, attr))
                    elif attr == "replace":
                        enclosing = stack[-1] if stack else "<module>"
                        key = (rel, enclosing, "replace")
                        if key not in allowed:
                            offenders.append("%s:%d in %s(): replace" % (rel, node.lineno, enclosing))
                    self.generic_visit(node)

            Visitor().visit(tree)
        self.assertEqual(offenders, [], "发现未登记的破坏性文件操作：\n" + "\n".join(offenders))


if __name__ == "__main__":
    unittest.main()
