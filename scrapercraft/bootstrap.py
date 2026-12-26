# -*- coding: utf-8 -*-
"""依赖自检与自动安装。

本模块只使用标准库，必须在导入 requests / PIL 之前调用。
打包为 EXE 后（sys.frozen）依赖已内置，直接跳过。
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from typing import Callable, List

# (import 名, pip 包名)
REQUIRED = [
    ("requests", "requests>=2.32.0"),
    ("PIL", "Pillow>=10.4.0"),
]


def missing_dependencies() -> List[str]:
    out = []
    for module, spec in REQUIRED:
        if importlib.util.find_spec(module) is None:
            out.append(spec)
    return out


def ensure_dependencies(log: Callable[[str], None] = print) -> bool:
    """检测缺失依赖并尝试通过 pip 自动安装。"""
    if getattr(sys, "frozen", False):
        return True

    missing = missing_dependencies()
    if not missing:
        return True

    log("检测到缺失依赖：" + ", ".join(missing))
    log("正在尝试自动安装（需要联网，请稍候）...")
    cmd = [sys.executable, "-m", "pip", "install", *missing]
    flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0) if os.name == "nt" else 0
    try:
        subprocess.check_call(cmd, **({"creationflags": flags} if flags else {}))
    except Exception as exc:  # noqa: BLE001
        log("自动安装失败：%s" % exc)
        log("请手动执行：%s -m pip install %s" % (sys.executable, " ".join(missing)))
        return False

    # 安装完成后确认模块可导入
    still_missing = missing_dependencies()
    if still_missing:
        log("依赖仍缺失：" + ", ".join(still_missing))
        log("请关闭程序后手动执行：%s -m pip install %s" % (sys.executable, " ".join(still_missing)))
        return False

    log("依赖安装完成。")
    return True
