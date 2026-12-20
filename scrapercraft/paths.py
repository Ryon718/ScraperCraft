# -*- coding: utf-8 -*-
"""应用路径解析：源码运行与 PyInstaller 打包后均指向 exe / 项目所在目录。"""

from __future__ import annotations

import sys
from pathlib import Path


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def logs_dir() -> Path:
    return app_dir() / "logs"


def config_path() -> Path:
    return app_dir() / "config.json"


def data_dir() -> Path:
    return app_dir() / "data"


def db_path() -> Path:
    """SQLite 任务数据库路径（关闭程序后记录不丢失）。"""
    return data_dir() / "tasks.db"


def cache_dir() -> Path:
    """搜索 / 影片详情本地缓存目录（data\\cache）。"""
    return data_dir() / "cache"


def backups_dir() -> Path:
    """数据库自动备份目录（data\\backups）。"""
    return data_dir() / "backups"


def lock_file() -> Path:
    """单实例锁文件（data\\app.lock）。"""
    return data_dir() / "app.lock"


def plugins_dir() -> Path:
    """外部数据源插件目录：程序目录（源码根目录 / EXE 所在目录）下的 providers\。

    用户只需把数据源 .py 文件放进该目录，重启或点击“刷新数据源”即可生效。
    """
    return app_dir() / "providers"
