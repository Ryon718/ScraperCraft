# -*- coding: utf-8 -*-
"""单实例锁：防止两个图形界面实例同时操作同一任务库 / 移动同一批影片。

实现方式（跨平台、进程退出自动释放）：
- Windows：msvcrt.locking 对锁文件第 0 字节加非阻塞独占锁（按文件句柄生效，
  即使在同一进程内第二次打开也会失败，便于单元测试）；
- POSIX：fcntl.flock(LOCK_EX | LOCK_NB)。

锁文件内容仅用于提示“哪个进程正在运行”，不依赖内容判断是否加锁；
进程异常退出时操作系统会自动释放文件锁，残留文件不会阻塞下次启动。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional


class InstanceLock:
    """基于文件锁的单实例锁。请在程序退出时调用 release()（或使用 with 语句）。"""

    def __init__(self, path) -> None:
        self.path = Path(path)
        self._fh = None

    @property
    def locked(self) -> bool:
        return self._fh is not None

    def _acquire_os_lock(self, fh) -> bool:
        try:
            fh.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _release_os_lock(self, fh) -> None:
        try:
            fh.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass

    def acquire(self) -> bool:
        """尝试获取锁；成功返回 True，已被其它实例占用返回 False。"""
        if self._fh is not None:
            return True
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(str(self.path), "a+b")
        except OSError:
            # 锁文件无法创建（只读目录等）时不阻塞启动，仅放弃单实例保护
            return True
        try:
            # 保证锁区域（第 0 字节）存在
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b" ")
                fh.flush()
        except OSError:
            pass
        if not self._acquire_os_lock(fh):
            try:
                fh.close()
            except OSError:
                pass
            return False
        # 写入持有者信息（保留第 0 字节占位，锁区域不变）
        try:
            info = json.dumps({
                "pid": os.getpid(),
                "started": __import__("time").strftime("%Y-%m-%d %H:%M:%S"),
            }, ensure_ascii=False)
            fh.seek(1)
            fh.truncate(1)
            fh.write(info.encode("utf-8"))
            fh.flush()
        except OSError:
            pass
        self._fh = fh
        return True

    def holder_text(self) -> str:
        """读取锁文件中记录的持有者信息（失败或为空返回空字符串）。

        注意：第 0 字节是被锁定的区域，Windows 下其它句柄不能读取它，
        因此从偏移 1 开始读取（不会触发锁冲突）。
        """
        try:
            with open(str(self.path), "rb") as fh:
                fh.seek(1)
                raw = fh.read()
        except OSError:
            return ""
        text = raw.decode("utf-8", errors="ignore").strip()
        if not text:
            return ""
        try:
            data = json.loads(text)
        except ValueError:
            return text
        pid = data.get("pid")
        started = data.get("started") or ""
        if pid and started:
            return "PID %s，启动于 %s" % (pid, started)
        return str(pid or started or "")

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        self._release_os_lock(fh)
        try:
            fh.close()
        except OSError:
            pass

    def __enter__(self) -> "InstanceLock":
        self.acquire()
        return self

    def __exit__(self, *_exc) -> None:
        self.release()


_instance_lock: Optional[InstanceLock] = None


def acquire_instance_lock(path) -> Optional[InstanceLock]:
    """获取（并在成功时记录）进程级单实例锁；已被占用返回 None。"""
    global _instance_lock
    lock = InstanceLock(path)
    if not lock.acquire():
        return None
    _instance_lock = lock
    return lock


def release_instance_lock() -> None:
    global _instance_lock
    if _instance_lock is not None:
        _instance_lock.release()
        _instance_lock = None
