# -*- coding: utf-8 -*-
"""ScraperCraft（刮削工坊）v1.1.0 - 私人影视收藏的元数据刮削与整理工具（多源插件化 Provider，兼容 Emby / Kodi NFO 约定）入口。

用法：
    双击 / python main.py                     启动图形界面（工作台/批量刮削/演员管理/失败任务/数据源管理/设置）
    python main.py --cli search 关键词
    python main.py --cli scrape 关键词 --out 输出目录
    python main.py --cli batch --folder 影片目录
    python main.py --cli organize --source 源目录 --out Emby资料库目录
    python main.py --cli organize-preview 关键词 --out Emby资料库目录   # 只读整理预览（不创建/不移动）
    python main.py --cli probe --provider douban 流浪地球2   # 数据源调试：查看搜索与元数据字段
    python main.py --cli provider-test --provider tmdb       # 数据源连接测试（不打印密钥）
    python main.py --cli organize --source 源目录 --out 输出目录 --multi --providers douban,tmdb
    python main.py --list-providers           查看已注册的数据源（能力与最近健康状态）
"""

from __future__ import annotations

import argparse
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

# 打包为 --windowed EXE 时没有控制台，标准输出可能为 None；重定向到空设备避免命令行模式崩溃
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

from scrapercraft.bootstrap import ensure_dependencies  # noqa: E402  (仅依赖标准库)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ScraperCraft",
        description="ScraperCraft（刮削工坊）v1.1.0：私人影视收藏的元数据刮削与整理工具（多源插件化 Provider，兼容 Emby / Kodi NFO 约定）——多数据源并行搜索/字段级合并/可解释匹配评分（豆瓣+麻豆趣+TMDB+Bangumi+外置插件）；自动扫描、NFO/封面生成、第一主演整理移动；单实例锁、NFO 防覆盖锁定、结果缓存、批量暂停、失败中心筛选/导出。",
    )
    parser.add_argument("--cli", choices=["search", "scrape", "batch", "organize", "probe", "provider-test", "organize-preview"],
                        help="命令行模式：search / scrape / batch / organize / organize-preview（只读预览）/ probe / provider-test；不带此参数则启动图形界面")
    parser.add_argument("keyword", nargs="?", default="", help="search / scrape 的搜索关键词")
    parser.add_argument("--out", default="", help="scrape / organize 的输出目录")
    parser.add_argument("--pick", type=int, default=None, help="直接选择第 N 条搜索结果（1 起）；不填则交互选择")
    parser.add_argument("--folder", default="", help="batch 的影片目录；organize 也可作为单个源目录")
    parser.add_argument("--source", action="append", default=[], help="organize 的源目录（可多次指定）")
    parser.add_argument("--exclude", action="append", default=[], help="organize 的排除目录（可多次指定）")
    parser.add_argument("--no-recursive", action="store_true", help="organize 仅扫描源目录顶层（不递归）")
    parser.add_argument("--conflict", choices=["fail", "suffix", "overwrite", "skip"], default="fail",
                        help="organize 遇到目标目录已存在时：fail=记为失败(默认) / suffix=改用“片名 (2)” / overwrite=备份旧目录后覆盖 / skip=跳过该片")
    parser.add_argument("--db", default="", help="organize 使用的 SQLite 任务库路径（默认 data/tasks.db）")
    parser.add_argument("--ignore-existing-nfo", action="store_true",
                        help="organize 忽略源目录已有的 NFO（默认按配置：源目录已有 NFO 视为已完成并跳过）")
    parser.add_argument("--no-cache", action="store_true",
                        help="本次运行不读写搜索/详情本地缓存（默认按配置启用，24 小时过期）")
    parser.add_argument("--overwrite", action="store_true", help="已存在同名文件时覆盖")
    parser.add_argument("--keep", action="store_true", help="已存在同名文件时保留（默认行为）")
    parser.add_argument("--provider", default=None, help="数据源 key（默认读取 config.json，例如 douban / tmdb）")
    parser.add_argument("--providers", default="", help="多源优先级列表（逗号分隔，如 douban,tmdb）；同时启用多源")
    parser.add_argument("--multi", action="store_true", help="本次启用多源并行搜索/字段合并（临时覆盖配置）")
    parser.add_argument("--no-multi", action="store_true", help="本次强制单源（临时覆盖配置）")
    parser.add_argument("--list-providers", action="store_true", help="列出已注册的数据源并退出")
    parser.add_argument("--self-check", action="store_true",
                        help="自检运行环境（标准库依赖是否完整打包）并退出，用于 EXE 打包验证")
    parser.add_argument("--config", default="", help="配置文件路径（默认程序目录下 config.json）")
    parser.add_argument("--proxy", default=None, help="HTTP/HTTPS 代理，例如 http://127.0.0.1:7890")
    parser.add_argument("--interval", type=float, default=None,
                        help="请求最小间隔秒数（默认读取 config.json，初始 1.2）")
    parser.add_argument("--timeout", type=float, default=None,
                        help="单次请求超时秒数（默认读取 config.json，初始 20）")
    parser.add_argument("--cookie", default=None, help="可选：浏览器中的 Cookie")
    parser.add_argument("--limit", type=int, default=20, help="搜索结果最多返回条数（默认 20）")
    return parser


SELF_CHECK_MODULES = (
    "html",
    "html.parser",
    "html.entities",
    "urllib",
    "urllib.parse",
    "urllib.request",
    "urllib.error",
)


def run_self_check() -> int:
    """自检运行环境：确认外置插件可能用到的标准库已随 EXE 打包（仅用标准库）。"""
    import importlib.util
    missing = []
    for name in SELF_CHECK_MODULES:
        try:
            spec = importlib.util.find_spec(name)
        except Exception as exc:  # noqa: BLE001
            print("%-16s ERROR %r" % (name, exc))
            missing.append(name)
        else:
            if spec is None:
                print("%-16s MISSING" % name)
                missing.append(name)
            else:
                print("%-16s OK" % name)
    for name in ("ctranslate2", "sentencepiece"):
        try:
            mod = __import__(name)
            print("%-16s OK %s" % (name, getattr(mod, "__version__", "")))
        except Exception as exc:  # noqa: BLE001
            print("%-16s ERROR %r" % (name, exc))
            missing.append(name)
    # 翻译服务模块（离线小模型 / LLM / 本地翻译 API）与标题编号前缀必须随 EXE 打包
    for name in ("scrapercraft.translator", "scrapercraft.local_translator_api",
                 "scrapercraft.title_prefix", "scrapercraft.poster_crops",
                 "scrapercraft.poster_crop_dialog", "scrapercraft.poster_watermarks",
                 "scrapercraft.poster_sources", "scrapercraft.nfo_filters",
                 "scrapercraft.source_cleanup"):
        try:
            __import__(name)
            print("%-16s OK" % name.rsplit(".", 1)[-1])
        except Exception as exc:  # noqa: BLE001
            print("%-16s ERROR %r" % (name.rsplit(".", 1)[-1], exc))
            missing.append(name)
    print("frozen=%s" % bool(getattr(sys, "frozen", False)))
    if missing:
        print("自检失败：缺少模块 %s" % ", ".join(missing))
        return 1
    print("自检通过：标准库与离线翻译依赖完整")
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    # 0) 运行环境自检（仅依赖标准库，先于第三方依赖检查执行）
    if getattr(args, "self_check", False):
        return run_self_check()

    # 1) 依赖自检与自动安装（必须在导入第三方库之前）
    if not ensure_dependencies(log=print):
        if args.cli is None and not args.list_providers:
            try:
                import tkinter as tk
                from tkinter import messagebox
                root = tk.Tk()
                root.withdraw()
                messagebox.showerror(
                    "依赖安装失败",
                    "缺少依赖且自动安装失败。\n请先手动执行：\n\npip install requests Pillow",
                )
                root.destroy()
            except Exception:  # noqa: BLE001
                pass
        return 1

    # 2) 查看数据源列表
    if args.list_providers:
        from scrapercraft.providers import (
            get_provider_class,
            last_report,
            plugin_dir,
            provider_choices,
            provider_source,
        )
        choices = provider_choices()
        if not choices:
            print("当前没有已注册的数据源。")
            return 1
        health_map = {}
        try:
            from scrapercraft.paths import db_path
            dbp = db_path()
            if dbp.is_file():
                import sqlite3
                con = sqlite3.connect("file:%s?mode=ro" % dbp.as_posix(), uri=True, timeout=1)
                try:
                    for row in con.execute("SELECT provider_key, status, consecutive_failures, last_error FROM provider_health"):
                        health_map[str(row[0])] = {"status": row[1], "fails": row[2], "error": row[3] or ""}
                except sqlite3.Error:
                    health_map = {}
                finally:
                    con.close()
        except Exception:  # noqa: BLE001
            health_map = {}
        for key, name in choices:
            src = provider_source(key)
            tag = "内置" if src["origin"] == "builtin" else "插件 %s" % src["path"]
            print("%-12s %-14s [%s]" % (key, name, tag))
            desc = get_provider_class(key).description
            if desc:
                print("             %s" % desc)
            try:
                inst = get_provider_class(key)(options={})
                try:
                    caps = inst.get_capabilities()
                finally:
                    close = getattr(inst, "close", None)
                    if callable(close):
                        try:
                            close()
                        except Exception:  # noqa: BLE001
                            pass
                if isinstance(caps, dict):
                    bits = []
                    bits.append("按网址=%s" % ("支持" if caps.get("direct_url") else "不支持"))
                    if caps.get("image_roles"):
                        bits.append("图片=%s" % "/".join(str(x) for x in caps["image_roles"]))
                    if caps.get("auth_required"):
                        bits.append("已配置密钥=%s" % ("是" if caps.get("configured") else "否"))
                    if caps.get("internal_retries"):
                        bits.append("内置重试")
                    print("             能力：%s" % "；".join(bits))
            except Exception as exc:  # noqa: BLE001
                print("             能力读取失败：%s" % exc)
            h = health_map.get(key)
            if h:
                print("             最近健康：%s（连续失败 %s）%s" % (
                    h.get("status") or "unknown", h.get("fails") or 0,
                    (" " + str(h.get("error"))[:80]) if h.get("error") else ""))
        report = last_report()
        if report.errors:
            print("\n插件加载错误（目录 %s）：" % plugin_dir())
            for err in report.errors:
                print("  %s -> %s" % (err.file, err.error))
                if err.traceback:
                    for line in err.traceback.rstrip().splitlines():
                        print("      " + line)
        return 0

    # 3) 命令行模式
    if args.cli:
        from scrapercraft.cli import run_cli
        return run_cli(args)

    # 4) 图形界面模式
    try:
        import tkinter  # noqa: F401
    except Exception:  # noqa: BLE001
        print("当前 Python 环境缺少 tkinter，无法启动图形界面。")
        print("请改用命令行模式（--cli），或安装官方 Python（自带 tkinter）。")
        return 1
    # 单实例锁：防止两个图形界面实例同时写任务库 / 移动同一批影片（CLI 模式不加锁）
    from scrapercraft.paths import lock_file
    from scrapercraft.single_instance import acquire_instance_lock, release_instance_lock
    lock = acquire_instance_lock(lock_file())
    if lock is None:
        from scrapercraft.single_instance import InstanceLock
        holder = InstanceLock(lock_file()).holder_text()
        msg = "ScraperCraft 已在运行中%s，请切换到已打开的窗口，勿重复启动。" % (
            "（%s）" % holder if holder else "")
        print(msg)
        try:
            import tkinter as tk
            from tkinter import messagebox as _mb
            _root = tk.Tk()
            _root.withdraw()
            _mb.showinfo("ScraperCraft", msg)
            _root.destroy()
        except Exception:  # noqa: BLE001
            pass
        return 0
    try:
        from scrapercraft.gui import run_gui
        run_gui()
    finally:
        release_instance_lock()
    return 0


if __name__ == "__main__":
    sys.exit(main())
