# -*- coding: utf-8 -*-
"""Tkinter 图形界面 v1.1.0。

页签：工作台 / 批量刮削 / 演员管理 / 失败任务 / 手动搜索 / 数据源管理 / 设置。
功能：自动扫描整理（第一主演目录 + 独立影片目录 + 安全移动）、人工确认、失败任务补刮
（重新搜索 / 手动番号 / 人工选候选 / 按网址刮削 / 切换数据源 / 批量重试）、断点恢复。
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from PIL import ImageTk

from . import nfo_filters, pipeline, poster_crops, poster_watermarks, ui_theme, workstore
from .browser_cookies import load_browser_cookies
from .cache import ResultCache, wrap_provider
from .config import (
    APP_DISPLAY_NAME,
    APP_NAME,
    APP_VERSION,
    DEFAULT_INTERVAL,
    DEFAULT_MATCH_WEIGHTS,
    DEFAULT_PROVIDER,
    DEFAULT_TIMEOUT,
    DEFAULT_TRANSLATOR_API_URL,
    AppConfig,
    CacheSettings,
    ConfigProfiles,
    EmbySettings,
    LibrarySettings,
    MultiSourceSettings,
    NetworkSettings,
    TRANSLATION_FIELDS,
    TranslationSettings,
)
from .engine import existing_assets, fetch_meta, plan_outputs, write_assets
from .errors import UnsupportedUrlError
from .images import (
    apply_poster_watermark,
    crop_poster_by_box,
    decode_image,
    load_image_file,
    save_jpeg,
    save_poster_with_watermark,
    watermark_original_path,
)
from .models import SearchResult
from .poster_crop_dialog import PosterCropDialog
from .nfo import (
    build_nfo_bytes,
    manual_fields_from_metadata,
    manual_fields_from_nfo,
    nfo_path_for_video,
    parse_nfo,
    write_manual_nfo,
)
from .paths import cache_dir, config_path, db_path, logs_dir
from .providers import (
    create_provider,
    ensure_plugin_dir,
    get_provider_class,
    import_plugin_file,
    last_report,
    plugin_dir,
    provider_choices,
    provider_infos,
    provider_source,
    reload_plugins,
)
from .providers.base import (
    BaseProvider,
    call_download_image,
    normalize_options_schema,
)
from .providers.scheduler import ProviderPool, ProviderRef
from .report import export_failures_csv as export_failures_csv_file
from .taskstore import (
    FAIL_NETWORK,
    STATUS_COLORS,
    STATUS_CONFIRM,
    STATUS_FAILED,
    STATUS_LABELS,
    STATUS_PENDING,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    STATUS_UNMATCHED,
    TaskStore,
)

LOG_DIR = logs_dir()

# 支持“从浏览器读取 Cookie”的数据源 -> 目标 Cookie 域名
BROWSER_COOKIE_DOMAINS = {
    "javlibrary": "javlibrary.com",
}
TR_ENGINE_LOCAL = "本地离线小模型（NLLB-600M）"
TR_ENGINE_LLM = "LLM 翻译"
TR_ENGINE_API = "本地翻译 API"
TR_SOURCE_LANG_OPTIONS = (("自动识别 (auto)", "auto"), ("日语 (ja)", "ja"), ("英语 (en)", "en"))
TR_SCOPE_OPTIONS = (("标题和简介", "title_overview"), ("仅翻译标题", "title"))
TR_FIELD_LABELS = {
    "title": "标题", "plot": "简介", "genre": "类别", "tag": "标签", "series": "系列",
}


def open_in_explorer(path) -> None:
    """在资源管理器中定位文件 / 打开目录。"""
    p = Path(str(path))
    if not p.exists():
        messagebox.showwarning("提示", "路径不存在：%s" % p)
        return
    try:
        if p.is_file():
            if sys.platform == "win32":
                subprocess.Popen(["explorer", "/select,", str(p)])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "-R", str(p)])
            else:
                webbrowser.open(p.parent.as_uri())
        else:
            if sys.platform == "win32":
                os.startfile(str(p))  # type: ignore[attr-defined]
            else:
                webbrowser.open(p.as_uri())
    except Exception as exc:  # noqa: BLE001
        messagebox.showwarning("提示", "无法打开：%s" % exc)


def task_explorer_target(task: Dict[str, Any]) -> Optional[Path]:
    """“打开文件所在目录”的定位目标：已整理任务优先目标文件，未整理回退源视频。"""
    for raw in (task.get("output_path") or "", task.get("video_path") or ""):
        raw = str(raw).strip()
        if not raw:
            continue
        path = Path(raw)
        if path.exists():
            return path
        if path.parent.exists():
            return path.parent
    return None


def fmt_size(size) -> str:
    """把字节数格式化为易读文本。"""
    try:
        value = float(size)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return ("%d %s" % (value, unit)) if unit == "B" else ("%.1f %s" % (value, unit))
        value /= 1024.0
    return "?"


class ConflictDialog(tk.Toplevel):
    """覆盖 / 保留 / 取消 三选一对话框（手动单条刮削用）。"""

    def __init__(self, parent, files: List[str], allow_remember: bool = True) -> None:
        super().__init__(parent)
        self.title("目标文件已存在")
        self.resizable(False, False)
        self.transient(parent)
        self.choice = "cancel"
        self.remember = False

        frame = ttk.Frame(self, padding=14)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="以下文件已存在：", font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w")
        shown = [Path(f).name for f in files[:12]]
        if len(files) > 12:
            shown.append("…… 另有 %d 个文件" % (len(files) - 12))
        box = tk.Listbox(frame, width=64, height=min(8, max(2, len(shown))), activestyle="none")
        for name in shown:
            box.insert("end", name)
        box.configure(state="disabled")
        box.pack(fill="x", pady=6)
        ttk.Label(
            frame,
            text="覆盖：用新数据替换同名文件    保留：保留已有文件，不写入    取消：放弃本次写入",
            foreground="#555",
        ).pack(anchor="w")
        self.var_remember = tk.BooleanVar(value=False)
        if allow_remember:
            ttk.Checkbutton(frame, text="本批次后续同样处理（不再询问）", variable=self.var_remember).pack(anchor="w", pady=(6, 0))
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(10, 0))
        ttk.Button(buttons, text="保留已存在", command=lambda: self._done("keep")).pack(side="left")
        ttk.Button(buttons, text="取消", command=lambda: self._done("cancel")).pack(side="right")
        ttk.Button(buttons, text="覆盖写入", command=lambda: self._done("overwrite")).pack(side="right", padx=6)
        self.protocol("WM_DELETE_WINDOW", lambda: self._done("cancel"))
        self.update_idletasks()
        try:
            px, py = parent.winfo_rootx(), parent.winfo_rooty()
            pw, ph = parent.winfo_width(), parent.winfo_height()
            w, h = self.winfo_width(), self.winfo_height()
            self.geometry("+%d+%d" % (px + max(0, (pw - w) // 2), py + max(0, (ph - h) // 3)))
        except tk.TclError:
            pass
        self.grab_set()
        self.wait_window(self)

    def _done(self, choice: str) -> None:
        self.choice = choice
        self.remember = bool(self.var_remember.get())
        self.destroy()


# =========================================================================== 目标目录冲突对话框
class DirConflictDialog(tk.Toplevel):
    """整理目标目录已存在时的处理对话框：展示已有目录内容，由用户决定处理方式。"""

    def __init__(self, parent, info: Dict[str, Any]) -> None:
        super().__init__(parent)
        self.title("目标目录已存在 - 选择处理方式")
        self.resizable(True, True)
        self.transient(parent)
        self.decision = "fail"

        frame = ttk.Frame(self, padding=12)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="目标影片目录已存在：", font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w")
        ttk.Label(frame, text=str(info.get("target_dir") or ""), wraplength=720, foreground="#b00020").pack(anchor="w", pady=(2, 8))

        existing = info.get("existing_files") or []
        ex_box = ttk.LabelFrame(
            frame,
            text="已有目录内容：%d 个文件，共 %s" % (len(existing), fmt_size(info.get("existing_total_size") or 0)),
            padding=(8, 6),
        )
        ex_box.pack(fill="both", expand=True)
        cols = ("name", "kind", "size")
        tree = ttk.Treeview(ex_box, columns=cols, show="headings", height=9)
        for col, text, width, stretch in (("name", "名称", 440, True), ("kind", "类型", 90, False), ("size", "大小", 110, False)):
            tree.heading(col, text=text)
            tree.column(col, width=width, stretch=stretch, anchor="center" if col in ("kind", "size") else "w")
        for entry in existing:
            kind = "文件夹" if entry.get("is_dir") else "文件"
            size = "" if entry.get("is_dir") else fmt_size(entry.get("size") or 0)
            tree.insert("", "end", values=(entry.get("name") or "", kind, size))
        scroll = ttk.Scrollbar(ex_box, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        if not existing:
            ttk.Label(ex_box, text="（已有目录为空）", foreground="#777").pack(anchor="w")

        incoming = ttk.LabelFrame(frame, text="待整理的新影片（源文件仍在原位置，尚未移动）", padding=(8, 6))
        incoming.pack(fill="x", pady=(8, 0))
        ttk.Label(
            incoming,
            text="视频文件：%s（%s）    第一主演目录：%s    影片目录：%s" % (
                info.get("video_name") or "", fmt_size(info.get("video_size") or 0),
                info.get("actor") or "", info.get("movie_title") or "",
            ),
            wraplength=700, justify="left",
        ).pack(anchor="w")

        ttk.Label(
            frame,
            text=(
                "请选择处理方式：\n"
                "· 覆盖已有目录：先把旧目录改名为备份，新影片整理成功后再删除备份；失败会自动恢复旧目录。\n"
                "· 移到新目录：保留旧目录，新影片放到同一演员下的新影片目录（番号 演员名 (2)）。\n"
                "· 跳过此影片：不移动、不覆盖，源文件保留在原位置，任务记为已跳过。\n"
                "· 暂不处理：保留为失败任务（目标目录重名冲突），之后可在失败任务页重试。"
            ),
            foreground="#555", justify="left",
        ).pack(anchor="w", pady=(8, 0))

        btns = ttk.Frame(frame)
        btns.pack(fill="x", pady=(10, 0))
        ttk.Button(btns, text="覆盖已有目录（先备份）", command=lambda: self._done("overwrite")).pack(side="left")
        ttk.Button(
            btns, text="移到新目录：%s" % (info.get("suggested_title") or "番号 演员名 (2)"),
            command=lambda: self._done("suffix"),
        ).pack(side="left", padx=(6, 0))
        ttk.Button(btns, text="跳过此影片（保留源文件）", command=lambda: self._done("skip")).pack(side="left", padx=(6, 0))
        ttk.Button(btns, text="打开已有目录", command=lambda: open_in_explorer(info.get("target_dir") or "")).pack(
            side="right", padx=(6, 0))
        ttk.Button(btns, text="暂不处理（稍后重试）", command=lambda: self._done("fail")).pack(side="right")

        self.protocol("WM_DELETE_WINDOW", lambda: self._done("fail"))
        self.update_idletasks()
        try:
            px, py = parent.winfo_rootx(), parent.winfo_rooty()
            pw, ph = parent.winfo_width(), parent.winfo_height()
            w, h = self.winfo_width(), self.winfo_height()
            self.geometry("+%d+%d" % (px + max(0, (pw - w) // 2), py + max(0, (ph - h) // 3)))
        except tk.TclError:
            pass
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self.wait_window(self)

    def _done(self, decision: str) -> None:
        self.decision = decision
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()


# =========================================================================== 演员别名映射对话框
class ActorAliasDialog(tk.Toplevel):
    """维护“演员原始名 -> 标准目录名”的映射，整理时按映射决定演员目录。"""

    def __init__(self, app: "ScraperApp") -> None:
        super().__init__(app)
        self.app = app
        self.title("演员别名映射")
        self.geometry("640x460")
        self.minsize(560, 380)
        self.transient(app)

        frame = ttk.Frame(self, padding=10)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame,
            text="规则：整理影片时，第一位演员若命中下表“原始名”，就归入对应的“标准目录名”。\n仅影响之后整理的影片，已整理好的目录不会自动改名。",
            justify="left", foreground="#555",
        ).pack(anchor="w", pady=(0, 6))

        tree_wrap = ttk.Frame(frame)
        tree_wrap.pack(fill="both", expand=True)
        self.alias_tree = ttk.Treeview(tree_wrap, columns=("raw", "alias"), show="headings", height=9)
        for col, text, width in (("raw", "原始演员名（刮削数据）", 250), ("alias", "标准演员目录名", 250)):
            self.alias_tree.heading(col, text=text)
            self.alias_tree.column(col, width=width, stretch=True, anchor="w")
        scroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.alias_tree.yview)
        self.alias_tree.configure(yscrollcommand=scroll.set)
        self.alias_tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.alias_tree.bind("<<TreeviewSelect>>", self._on_select)

        form = ttk.Frame(frame)
        form.pack(fill="x", pady=(8, 0))
        ttk.Label(form, text="原始演员名").pack(side="left")
        self.var_raw = tk.StringVar()
        ttk.Entry(form, textvariable=self.var_raw, width=22).pack(side="left", padx=(4, 10))
        ttk.Label(form, text="标准目录名").pack(side="left")
        self.var_alias = tk.StringVar()
        ttk.Entry(form, textvariable=self.var_alias, width=22).pack(side="left", padx=(4, 0))

        btns = ttk.Frame(frame)
        btns.pack(fill="x", pady=(8, 0))
        ttk.Button(btns, text="添加 / 更新映射", command=self.add_or_update).pack(side="left")
        ttk.Button(btns, text="删除选中", command=self.delete_selected).pack(side="left", padx=(6, 0))
        ttk.Button(btns, text="关闭", command=self.destroy).pack(side="right")
        self.var_msg = tk.StringVar(value="")
        ttk.Label(frame, textvariable=self.var_msg, foreground="#666").pack(anchor="w", pady=(6, 0))
        self.refresh()

    def refresh(self) -> None:
        try:
            self.alias_tree.delete(*self.alias_tree.get_children())
            for raw, alias in sorted(self.app.app_config.actor_aliases.items(), key=lambda kv: kv[0].lower()):
                self.alias_tree.insert("", "end", iid=raw, values=(raw, alias))
        except tk.TclError:
            pass

    def _on_select(self, _event=None) -> None:
        sel = self.alias_tree.selection()
        if not sel:
            return
        try:
            values = self.alias_tree.item(sel[0], "values")
            self.var_raw.set(values[0])
            self.var_alias.set(values[1])
        except tk.TclError:
            pass

    def add_or_update(self) -> None:
        try:
            self.app.set_actor_alias(self.var_raw.get(), self.var_alias.get())
        except ValueError as exc:
            self.var_msg.set(str(exc))
            return
        self.var_msg.set("已保存映射：%s → %s" % (self.var_raw.get().strip(), self.var_alias.get().strip()))
        self.refresh()

    def delete_selected(self) -> None:
        sel = self.alias_tree.selection()
        if not sel:
            self.var_msg.set("请先在上表选择一条映射")
            return
        self.app.remove_actor_alias(sel[0])
        self.var_msg.set("已删除映射：%s" % sel[0])
        self.refresh()


# =========================================================================== 失败任务补刮对话框
class RetryDialog(tk.Toplevel):
    """失败任务人工补刮窗口。

    支持：自动重新搜索、手动输入番号/关键词搜索、人工选择候选（预览演员/发行日期/封面）、
          按网址刮削（仅支持当前数据源可解析的链接）、选择数据源、确认后整理移动。
    """

    def __init__(self, app: "ScraperApp", task: Dict[str, Any], mode: str = "search") -> None:
        super().__init__(app)
        self.app = app
        self.task = dict(task)
        self._q: "queue.Queue" = queue.Queue()
        self._closed = False
        self._busy = False
        self._results: List[SearchResult] = []
        self._selected_candidate: Optional[SearchResult] = None
        self._selected_meta = None
        self._mode: Optional[str] = None          # "candidate" | "url"
        self._url_meta = None
        self._url_sid = ""
        self._url_provider_key = ""
        self._preview_photo = None
        self._preview_source_image = None
        self._preview_source_url = ""
        self._last_wrap_inner = -1
        self._last_right_wrap = -1

        self._provider_choices = provider_choices()
        self._display_to_key = {name: key for key, name in self._provider_choices}
        self._key_to_display = {key: name for key, name in self._provider_choices}
        default_key = self.task.get("provider") or app.current_provider_key()
        if default_key not in self._key_to_display:
            default_key = app.current_provider_key()
        if default_key not in self._key_to_display and self._provider_choices:
            default_key = self._provider_choices[0][0]

        self.title("失败任务补刮 - %s" % Path(self.task["video_path"]).name)
        self.transient(app)

        self.var_provider = tk.StringVar(value=self._key_to_display.get(default_key, default_key))
        prefill = (self.task.get("code") or self.task.get("query") or Path(self.task["video_path"]).stem)
        self.var_keyword = tk.StringVar(value=prefill)
        self.var_url = tk.StringVar()
        self.var_preview_info = tk.StringVar(value="搜索后选择候选影片查看详情；或粘贴详情页网址按网址刮削。")
        self.var_status = tk.StringVar(value="就绪")

        self._build_ui()
        self._apply_initial_geometry()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._poll)
        if self.task.get("video_path") and not Path(self.task["video_path"]).exists():
            self._set_status("注意：原始视频文件已不存在（可能已被移动）", "#c62828")
        if mode == "url":
            try:
                self.ent_url.focus_set()
            except tk.TclError:
                pass
        app._dialogs.append(self)

    def _apply_initial_geometry(self) -> None:
        """按屏幕可用区域与内容需求设置初始大小并居中，避免窗口化时裁掉底部按钮。"""
        try:
            self.update_idletasks()
            sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
            req_w = max(self.winfo_reqwidth(), 960)
            width = min(max(req_w + 16, 980), max(900, sw - 80))
            height = min(900, max(620, sh - 130))
            x = max(0, (sw - width) // 2)
            y = max(0, (sh - height) // 2 - 20)
            self.geometry("%dx%d+%d+%d" % (width, height, x, y))
            self.minsize(min(900, width), min(560, height))
        except tk.TclError:
            self.geometry("1000x880")
            self.minsize(900, 560)

    def _on_dialog_configure(self, event) -> None:
        """窗口宽度变化时同步顶部说明文字换行宽度，防止窗口化后右侧文字被裁。"""
        if event.widget is not self:
            return
        try:
            inner = max(300, int(event.width) - 40)
            if inner == self._last_wrap_inner:
                return
            self._last_wrap_inner = inner
            for label in (getattr(self, "lbl_task_info", None), getattr(self, "lbl_url_tip", None)):
                if label is not None:
                    label.configure(wraplength=inner)
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = ttk.Frame(self, padding=10)
        root.pack(fill="both", expand=True)

        info = ttk.LabelFrame(root, text="失败任务信息", padding=8)
        info.pack(fill="x")
        t = self.task
        text = (
            "文件：%s\n原始路径：%s\n番号：%s    状态：%s    数据源：%s\n失败原因：%s    失败时间：%s\n错误详情：%s" % (
                Path(t["video_path"]).name,
                t["video_path"],
                t.get("code") or "（无）",
                STATUS_LABELS.get(t.get("status") or "", t.get("status") or ""),
                t.get("provider") or "（无）",
                t.get("failure_reason") or "（无）",
                t.get("updated_at") or "",
                t.get("error_detail") or "（无）",
            )
        )
        self.lbl_task_info = ttk.Label(info, text=text, justify="left", wraplength=940)
        self.lbl_task_info.pack(anchor="w", fill="x")

        source_row = ttk.Frame(root)
        source_row.pack(fill="x", pady=(8, 2))
        ttk.Label(source_row, text="数据源").pack(side="left")
        self.provider_box = ttk.Combobox(
            source_row, textvariable=self.var_provider, state="readonly", width=16,
            values=[name for _, name in self._provider_choices],
        )
        self.provider_box.pack(side="left", padx=(6, 12))
        ttk.Label(
            source_row,
            text="切换数据源只影响本次搜索/刮削；当前已实现的数据源会显示在上方下拉框中。",
            foreground="#666",
        ).pack(side="left")

        search_row = ttk.Frame(root)
        search_row.pack(fill="x", pady=(6, 2))
        ttk.Label(search_row, text="番号 / 关键词").pack(side="left")
        self.ent_keyword = ttk.Entry(search_row, textvariable=self.var_keyword, width=34)
        self.ent_keyword.pack(side="left", padx=6)
        self.ent_keyword.bind("<Return>", lambda _e: self.do_search())
        self.btn_search = ttk.Button(search_row, text="搜索", command=self.do_search)
        self.btn_search.pack(side="left")
        self.btn_auto_search = ttk.Button(search_row, text="自动重新搜索", command=self.do_auto_search)
        self.btn_auto_search.pack(side="left", padx=(6, 0))
        ttk.Label(search_row, text="可手动修改/补充番号或片名后重新搜索", foreground="#666").pack(side="left", padx=(10, 0))

        url_row = ttk.Frame(root)
        url_row.pack(fill="x", pady=(6, 8))
        ttk.Label(url_row, text="详情页网址").pack(side="left")
        self.ent_url = ttk.Entry(url_row, textvariable=self.var_url, width=62)
        self.ent_url.pack(side="left", padx=6, fill="x", expand=True)
        self.ent_url.bind("<Return>", lambda _e: self.do_url_preview())
        self.btn_url = ttk.Button(url_row, text="解析网址", command=self.do_url_preview)
        self.btn_url.pack(side="left")
        self.lbl_url_tip = ttk.Label(
            root,
            text="按网址刮削：仅支持当前数据源可直接解析的影片详情页链接（豆瓣示例：https://movie.douban.com/subject/35267208/）；不支持的网址会明确提示，不会伪造成功。",
            foreground="#666",
            wraplength=960,
            justify="left",
        )
        self.lbl_url_tip.pack(anchor="w", pady=(0, 6))

        body = ttk.PanedWindow(root, orient="horizontal")
        body.pack(fill="both", expand=True)
        left = ttk.LabelFrame(body, text="候选结果（人工选择）", padding=4)
        right_panel = ttk.LabelFrame(body, text="影片信息与封面", padding=6)
        body.add(left, weight=5)
        body.add(right_panel, weight=4)
        # 右侧信息与操作区可垂直滚动：窗口高度不足时仍可滚动到“确认刮削并整理”等底部按钮
        right_wrap = ttk.Frame(right_panel)
        right_wrap.pack(fill="both", expand=True)
        self.right_scroller = ui_theme.ScrollableFrame(right_wrap, bg=ui_theme.BG)
        self.right_scroller.pack(fill="both", expand=True)
        right = self.right_scroller.body

        self.cand_tree = ttk.Treeview(
            left, columns=("title", "year", "kind", "sub", "source", "score"),
            show="headings", selectmode="browse", height=10,
        )
        for col, text, width, stretch in (
            ("title", "标题", 210, True),
            ("year", "年份", 56, False),
            ("kind", "类型", 54, False),
            ("sub", "副标题 / 别名", 140, True),
            ("source", "来源", 70, False),
            ("score", "评分", 56, False),
        ):
            self.cand_tree.heading(col, text=text)
            self.cand_tree.column(col, width=width, stretch=stretch, anchor="center" if col in ("year", "kind") else "w")
        cand_scroll = ttk.Scrollbar(left, orient="vertical", command=self.cand_tree.yview)
        self.cand_tree.configure(yscrollcommand=cand_scroll.set)
        self.cand_tree.pack(side="left", fill="both", expand=True)
        cand_scroll.pack(side="right", fill="y")
        self.cand_tree.bind("<<TreeviewSelect>>", self._on_cand_select)
        self.cand_tree.bind("<Double-1>", lambda _e: self._open_selected_candidate())

        cover_box = tk.Frame(right, width=200, height=280, bg="#f2f2f2", highlightbackground="#d0d0d0", highlightthickness=1)
        cover_box.pack(pady=(0, 8))
        cover_box.pack_propagate(False)
        self.lbl_cover = tk.Label(cover_box, text="封面预览", bg="#f2f2f2", fg="#888",
                                  cursor="hand2")
        self.lbl_cover.pack(expand=True)
        self.lbl_cover.bind("<Button-1>", lambda _e: self._open_poster_crop_dialog())

        self.lbl_preview_info = ttk.Label(right, textvariable=self.var_preview_info, justify="left", wraplength=360)
        self.lbl_preview_info.pack(anchor="w", fill="x")
        self.btn_open_page = ttk.Button(right, text="打开详情页", command=self._open_selected_candidate, state="disabled")
        self.btn_open_page.pack(fill="x", pady=(8, 0))
        # 窄宽度下把“NFO 预览 / 编辑 NFO”单独放一行，避免右侧面板变窄时第三个按钮被挤出
        nfo_row = ttk.Frame(right)
        nfo_row.pack(fill="x", pady=(4, 0))
        self.btn_nfo_preview = ttk.Button(nfo_row, text="NFO 预览", command=self.show_nfo_preview)
        self.btn_nfo_preview.pack(side="left", expand=True, fill="x")
        self.btn_nfo_edit = ttk.Button(nfo_row, text="编辑 NFO", command=self.open_nfo_editor)
        self.btn_nfo_edit.pack(side="left", expand=True, fill="x", padx=(6, 0))
        self.btn_confirm = ttk.Button(right, text="确认刮削并整理", command=self.do_confirm, state="disabled")
        self.btn_confirm.pack(fill="x", pady=(6, 0))
        self.lbl_confirm_note = ttk.Label(
            right,
            text="确认后：生成 movie.nfo、poster.jpg、fanart.jpg、thumb.jpg，按第一主演建目录并移动原视频（保留原文件名）。",
            foreground="#666", wraplength=360, justify="left",
        )
        self.lbl_confirm_note.pack(anchor="w", pady=(8, 0))

        def _resize_right_labels(event) -> None:
            if event.widget is not right:
                return
            try:
                wrap = max(180, int(event.width) - 12)
                if wrap == self._last_right_wrap:
                    return
                self._last_right_wrap = wrap
                self.lbl_preview_info.configure(wraplength=wrap)
                self.lbl_confirm_note.configure(wraplength=wrap)
            except tk.TclError:
                pass
        right.bind("<Configure>", _resize_right_labels, add="+")
        self.bind("<Configure>", self._on_dialog_configure, add="+")

        ttk.Label(root, textvariable=self.var_status, relief="sunken", anchor="w", padding=(6, 3)).pack(fill="x", pady=(8, 0))

    # ------------------------------------------------------------------ 队列 / 线程
    def _poll(self) -> None:
        if self._closed:
            return
        try:
            while True:
                kind, payload = self._q.get_nowait()
                handler = getattr(self, "_handle_" + kind, None)
                if handler is not None:
                    handler(payload)
        except queue.Empty:
            pass
        except Exception:  # noqa: BLE001
            self._append_log("补刮窗口异常：" + traceback.format_exc().strip().splitlines()[-1])
        if not self._closed:
            self.after(100, self._poll)

    def _append_log(self, msg: str) -> None:
        try:
            self.app.q.put(("log", msg))
        except Exception:  # noqa: BLE001
            pass

    def _set_status(self, text: str, color: str = "") -> None:
        self.var_status.set(text)
        try:
            self.var_preview_info.set(self.var_preview_info.get())  # no-op, keep
        except tk.TclError:
            pass

    def _set_busy(self, busy: bool, text: str = "") -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"
        self.btn_search.configure(state=state)
        self.btn_auto_search.configure(state=state)
        self.btn_url.configure(state=state)
        self.btn_nfo_edit.configure(state=state)
        self.provider_box.configure(state="disabled" if busy else "readonly")
        self._update_confirm_state()
        if text:
            self.var_status.set(text)

    def _update_confirm_state(self) -> None:
        ready = False
        if not self._busy:
            if self._mode == "url" and self._url_meta is not None:
                ready = True
            elif self._mode == "candidate" and self._selected_candidate is not None and self._selected_meta is not None:
                ready = True
        self.btn_confirm.configure(state="normal" if ready else "disabled")
        page_ok = self._selected_candidate is not None and self._mode == "candidate"
        self.btn_open_page.configure(state="normal" if page_ok else "disabled")

    # ------------------------------------------------------------------ 数据源
    def refresh_providers(self, choices) -> None:
        """主窗口刷新插件后同步更新本窗口的数据源下拉框。"""
        prev_key = self._provider_key()
        self._provider_choices = list(choices)
        self._display_to_key = {name: key for key, name in self._provider_choices}
        self._key_to_display = {key: name for key, name in self._provider_choices}
        self.provider_box.configure(values=[name for _, name in self._provider_choices])
        if prev_key not in self._key_to_display:
            prev_key = self.app.current_provider_key()
        self.var_provider.set(self._key_to_display.get(prev_key, prev_key or ""))

    def _provider_key(self) -> str:
        key = self._display_to_key.get(self.var_provider.get().strip())
        return key or self.app.current_provider_key()

    def _make_provider(self) -> Any:
        """多源启用时返回数据源池（并行搜索/合并详情）；否则返回对话框中选中的单源。"""
        try:
            if self.app.multi_enabled():
                return self.app.make_pool()
        except Exception:  # noqa: BLE001
            pass
        return self.app.make_provider(self._provider_key())

    def _worker_provider(self, key: Optional[str] = None) -> Any:
        try:
            if self.app.multi_enabled():
                return self.app.make_pool()
        except Exception:  # noqa: BLE001
            pass
        return self.app.make_provider(key or self._provider_key())

    # ------------------------------------------------------------------ 搜索
    def do_auto_search(self) -> None:
        original = (self.task.get("code") or self.task.get("query") or Path(self.task["video_path"]).stem)
        self.var_keyword.set(original)
        self.do_search()

    def do_search(self) -> None:
        if self._busy:
            return
        keyword = self.var_keyword.get().strip()
        if not keyword:
            messagebox.showinfo("提示", "请输入番号、片名或关键词", parent=self)
            return
        try:
            provider = self._make_provider()
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("数据源不可用", str(exc), parent=self)
            return
        self._mode = None
        self._url_meta = None
        self._selected_candidate = None
        self._selected_meta = None
        self.var_preview_info.set("正在搜索…")
        self._refresh_cover(None, "封面预览")
        self.cand_tree.delete(*self.cand_tree.get_children())
        self._results = []
        self._set_busy(True, "正在使用 %s 搜索“%s”…" % (provider.display_name or provider.key, keyword))

        def worker():
            try:
                if isinstance(provider, ProviderPool) and len(provider.providers) > 1:
                    batch = provider.search_all(keyword)
                    for a in batch.attempts:
                        self._append_log("来源 %s：%s（%s）" % (
                            a.provider, ("%d 条" % a.count) if a.ok else ("失败 " + a.error_type),
                            "%.2fs" % a.elapsed))
                    results = list(batch.candidates)
                    from .matching import query_info_from_text, score_candidate
                    qinfo = query_info_from_text(keyword)
                    thresholds = {"auto": provider.settings.auto_threshold,
                                  "confirm": provider.settings.confirm_threshold, "min_evidence": 70.0}
                    for item in results:
                        d = score_candidate(qinfo, item, weights=provider.settings.weights,
                                            thresholds=thresholds)
                        if isinstance(item.extra, dict):
                            item.extra["_match_score"] = round(float(d.score), 1)
                            item.extra["_match_decision"] = d.decision
                            item.extra["_match_conflict"] = d.veto_reason or (
                                "证据不足" if d.decision == "insufficient_evidence" else "")
                else:
                    results = provider.search(keyword)
                self._q.put(("search_done", (keyword, list(results or []), None)))
            except Exception as exc:  # noqa: BLE001
                self._q.put(("search_done", (keyword, [], str(exc))))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_search_done(self, payload) -> None:
        keyword, results, error = payload
        self._set_busy(False)
        if error:
            self.var_preview_info.set("搜索失败：%s" % error)
            self.var_status.set("搜索失败")
            self._append_log("补刮搜索失败：%s" % error)
            return
        self._results = results
        for i, item in enumerate(results):
            extra = item.extra if isinstance(getattr(item, "extra", None), dict) else {}
            self.cand_tree.insert(
                "", "end", iid=str(i), tags=(str(i),),
                values=(item.title, item.year, item.kind_label, item.sub_title,
                        item.provider or "", extra.get("_match_score", "")),
            )
        self._append_log("补刮搜索“%s”：%d 条候选（需人工选择）" % (keyword, len(results)))
        if results:
            self.var_preview_info.set("搜索“%s”得到 %d 条候选，请选择一条查看演员、发行日期和封面。" % (keyword, len(results)))
            self.var_status.set("搜索完成，请选择候选")
        else:
            self.var_preview_info.set("未搜索到“%s”的结果。可修改番号/关键词重新搜索，或改用网址刮削。" % keyword)
            self.var_status.set("没有搜索结果")
        self._update_confirm_state()

    # ------------------------------------------------------------------ 候选选择 / 详情预览
    def _on_cand_select(self, _event=None) -> None:
        sel = self.cand_tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if not (0 <= idx < len(self._results)):
            return
        item = self._results[idx]
        self._mode = "candidate"
        self._url_meta = None
        self._selected_candidate = item
        self._selected_meta = None
        self.var_preview_info.set("正在加载《%s》的详情…" % item.title)
        self._refresh_cover(None, "加载中…")
        self._update_confirm_state()
        try:
            provider = self._make_provider()
        except Exception as exc:  # noqa: BLE001
            self.var_preview_info.set("数据源不可用：%s" % exc)
            return
        sid = str(item.id)

        def worker():
            meta = None
            image = None
            err = None
            try:
                meta = provider.fetch_metadata(sid)
                if meta is not None and meta.poster_urls:
                    try:
                        image = decode_image(provider.download_image(meta.poster_urls[0]))
                    except Exception:  # noqa: BLE001
                        image = None
            except Exception as exc:  # noqa: BLE001
                err = str(exc)
            self._q.put(("detail_loaded", (sid, meta, image, err)))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_detail_loaded(self, payload) -> None:
        sid, meta, image, error = payload
        if self._mode != "candidate" or self._selected_candidate is None:
            return
        if str(self._selected_candidate.id) != str(sid):
            return
        if error or meta is None:
            self.var_preview_info.set("加载详情失败：%s" % (error or "无数据"))
            self._update_confirm_state()
            return
        self._selected_meta = meta
        self._show_preview(meta, image)
        self.var_status.set("详情已加载，确认后点击【确认刮削并整理】")
        self._update_confirm_state()

    def _show_preview(self, meta, image, extra: str = "") -> None:
        nfo_filter = self.app.current_nfo_filter()
        view_meta = nfo_filters.apply_to_metadata(meta, nfo_filter)
        lines = ["标题：%s" % (view_meta.title or "（无）")]
        if view_meta.original_title and view_meta.original_title != view_meta.title:
            lines.append("原名：%s" % view_meta.original_title)
        if view_meta.year:
            lines.append("年份：%s" % view_meta.year)
        lines.append("类型：%s" % ("剧集" if (view_meta.is_tv or view_meta.kind == "tv") else "电影"))
        actors = "、".join([str(a) for a in (view_meta.actors or [])[:8]])
        lines.append("演员：%s" % (actors or "（无演员信息）"))
        if view_meta.premiered:
            lines.append("发行日期：%s" % view_meta.premiered)
        elif view_meta.year:
            lines.append("发行日期：%s" % view_meta.year)
        if view_meta.detail_url:
            lines.append("详情页：%s" % view_meta.detail_url)
        if nfo_filters.is_active(nfo_filter):
            filtered_parts = []
            if nfo_filter.get("filter_directors"):
                filtered_parts.append("导演")
            if nfo_filter.get("filter_male_actors"):
                filtered_parts.append("男演员")
            lines.append("NFO 过滤：已开启（不写入 %s）" % "、".join(filtered_parts))
        if extra:
            lines.append(extra)
        self.var_preview_info.set("\n".join(lines))
        try:
            src = (getattr(meta, "poster_urls", None) or [""])[0]
            if not src:
                cands = getattr(meta, "fanart_candidates", None) or []
                first = cands[0] if cands else None
                src = (getattr(first, "url", None)
                       or (first.get("url", "") if isinstance(first, dict) else str(first or "")))
            self._preview_source_url = str(src or "")
        except Exception:  # noqa: BLE001
            self._preview_source_url = ""
        self._refresh_cover(image, "无封面")

    def show_nfo_preview(self) -> None:
        meta = self._url_meta if self._mode == "url" else self._selected_meta
        if meta is None:
            messagebox.showinfo("NFO 预览", "请先选择候选影片或解析详情页网址，再预览 NFO。", parent=self)
            return
        try:
            nfo_meta = nfo_filters.apply_to_metadata(meta, self.app.current_nfo_filter())
            content = build_nfo_bytes(
                nfo_meta, lockdata=bool(self.app.var_lock_nfo.get())
            ).decode("utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("NFO 预览失败", str(exc), parent=self)
            return
        dlg = NfoPreviewDialog(
            self, "NFO 预览 - %s" % (meta.title or ""), content,
            subtitle="按当前元数据生成的 Emby NFO 预览（尚未写入磁盘）；确认整理后才会实际写入 movie.nfo。",
            on_edit=self.open_nfo_editor,
        )
        dlg.focus_set()

    def open_nfo_editor(self):
        """补刮窗口中手动编辑元数据并写入 NFO（预设填空题）。"""
        if self._busy:
            messagebox.showinfo("提示", "当前正在处理，请稍后再编辑 NFO", parent=self)
            return None
        meta = self._url_meta if self._mode == "url" else self._selected_meta
        dlg = self.app.open_manual_nfo_editor(self.task, meta)
        if dlg is not None:
            try:
                dlg.focus_set()
            except tk.TclError:
                pass
        return dlg

    def _refresh_cover(self, image, placeholder: str = "封面预览") -> None:
        self._preview_source_image = image
        try:
            if image is None:
                self._preview_photo = None
                self.lbl_cover.configure(image="", text=placeholder, cursor="arrow")
                return
            thumb = image.copy()
            thumb.thumbnail((190, 270))
            photo = ImageTk.PhotoImage(thumb)
            self._preview_photo = photo
            self.lbl_cover.configure(image=photo, text="", cursor="hand2")
        except tk.TclError:
            pass

    def _open_poster_crop_dialog(self) -> None:
        """点击封面预览打开原图裁切编辑器，保存后自动生成最终 Poster。"""
        image = self._preview_source_image
        if image is None:
            messagebox.showinfo("提示", "当前没有可裁切的封面原图。", parent=self)
            return
        from .images import crop_poster_by_box
        saved = poster_crops.get_manual_crop(self._preview_source_url) if self._preview_source_url else None
        initial_box = saved["box"] if saved else None
        aspect = saved["aspect"] if saved else ""  # 无记录时由裁切弹窗按竖版海报/宽图决定默认比例
        video_path = str(self.task.get("video_path") or "")
        initial_watermark = (saved.get("watermark") if saved else None) or \
            self.app._poster_crop_default_watermark(video_path)

        def on_save(box, aspect_label, watermark):
            if self._preview_source_url:
                poster_crops.save_manual_crop(self._preview_source_url, box, aspect_label,
                                              watermark=watermark)
            cropped = crop_poster_by_box(image, box)
            if cropped is not None:
                wm = poster_crops.normalize_watermark(watermark)
                res_text = self.app._poster_watermark_resolution_text(video_path) \
                    if wm["resolution"] else ""
                custom_list = poster_watermarks.parse_custom_labels(wm["custom_text"])
                preview = apply_poster_watermark(cropped, wm["quick_labels"],
                                                 resolution=res_text, custom_text=custom_list)
                self._refresh_cover(preview, "无封面")
                shown = wm["quick_labels"] + custom_list + ([res_text] if res_text else [])
                self.var_status.set("已保存手工裁切与自定义水印，确认整理时将自动生成最终 Poster")
                self._append_log("已保存 Poster 手工裁切区域（比例：%s；水印：%s）" % (
                    aspect_label, " + ".join(shown) or "无"))

        def on_reset():
            if self._preview_source_url:
                poster_crops.delete_manual_crop(self._preview_source_url)
            self._refresh_cover(image, "无封面")
            self.var_status.set("已恢复原始封面，整理时不裁切、无自定义水印")
            self._append_log("已清除 Poster 手工裁切区域与自定义水印，恢复数据源原图")

        PosterCropDialog(self, image, initial_box=initial_box, aspect=aspect,
                         watermark=initial_watermark, source_url=self._preview_source_url,
                         on_save=on_save, on_reset=on_reset)

    def _open_selected_candidate(self) -> None:
        if self._selected_candidate is None:
            return
        url = self._selected_candidate.url or ""
        if url:
            webbrowser.open(url)

    # ------------------------------------------------------------------ 按网址刮削
    def do_url_preview(self) -> None:
        if self._busy:
            return
        url = self.var_url.get().strip()
        if not url:
            messagebox.showinfo("提示", "请粘贴影片详情页网址", parent=self)
            return
        try:
            provider = self._make_provider()
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("数据源不可用", str(exc), parent=self)
            return
        provider_key = provider.key
        self._mode = None
        self._url_meta = None
        self._selected_candidate = None
        self._selected_meta = None
        self.cand_tree.selection_remove(*self.cand_tree.selection())
        self.var_preview_info.set("正在解析网址…")
        self._refresh_cover(None, "解析中…")
        self._set_busy(True, "正在解析网址：%s" % url)

        def worker():
            try:
                sid, meta = pipeline.preview_url(provider, url)
                image = None
                if meta.poster_urls:
                    try:
                        image = decode_image(provider.download_image(meta.poster_urls[0]))
                    except Exception:  # noqa: BLE001
                        image = None
                self._q.put(("url_loaded", (url, provider_key, sid, meta, image, None)))
            except UnsupportedUrlError as exc:
                self._q.put(("url_loaded", (url, provider_key, None, None, None, str(exc))))
            except Exception as exc:  # noqa: BLE001
                self._q.put(("url_loaded", (url, provider_key, None, None, None, str(exc))))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_url_loaded(self, payload) -> None:
        url, provider_key, sid, meta, image, error = payload
        self._set_busy(False)
        if error or meta is None:
            self._mode = None
            self._url_meta = None
            self.var_preview_info.set("无法按该网址刮削：%s" % (error or "未知错误"))
            self.var_status.set("网址解析失败")
            self._refresh_cover(None, "无法解析")
            self._append_log("按网址刮削失败：%s" % error)
            messagebox.showwarning("按网址刮削", error or "无法解析该网址", parent=self)
            self._update_confirm_state()
            return
        self._mode = "url"
        self._url_meta = meta
        self._url_sid = str(sid)
        self._url_provider_key = provider_key
        self._selected_candidate = None
        self._selected_meta = meta
        self._show_preview(meta, image, extra="来源：网址解析成功")
        self.var_status.set("网址解析成功，确认后点击【确认刮削并整理】")
        self._append_log("网址解析成功：%s" % meta.title)
        self._update_confirm_state()

    # ------------------------------------------------------------------ 确认刮削并整理
    def do_confirm(self) -> None:
        if self._busy:
            return
        out = self.app.current_output_dir()
        if not out:
            messagebox.showwarning("提示", "请先在主界面“设置”页设置整理输出目录", parent=self)
            return
        task_id = int(self.task["id"])
        lock_nfo = bool(self.app.var_lock_nfo.get())
        crop_poster_from_fanart = bool(self.app.var_crop_from_fanart.get())
        poster_watermark = self.app.app_config.library
        actor_aliases = dict(self.app.app_config.actor_aliases)
        nfo_filter = self.app.current_nfo_filter()
        if self._mode == "url" and self._url_meta is not None:
            try:
                provider = self._worker_provider(self._url_provider_key)
            except Exception as exc:  # noqa: BLE001
                messagebox.showwarning("数据源不可用", str(exc), parent=self)
                return
            meta = self._url_meta
            sid = self._url_sid
            self._set_busy(True, "正在按网址刮削并整理…")

            def worker():
                try:
                    res = pipeline.scrape_subject(
                        self.app.store, provider, task_id, sid, out,
                        on_event=self.app._pipeline_event, meta=meta,
                        conflict_resolver=self.app._resolve_conflict,
                        actor_aliases=actor_aliases,
                        lock_nfo=lock_nfo,
                        crop_poster_from_fanart=crop_poster_from_fanart, poster_watermark=poster_watermark,
                        translation=self.app.app_config.translation,
                        nfo_filter=nfo_filter,
                    )
                except Exception as exc:  # noqa: BLE001
                    res = {"ok": False, "error": str(exc)}
                self._q.put(("scrape_done", res))

            threading.Thread(target=worker, daemon=True).start()
            return

        if self._mode == "candidate" and self._selected_candidate is not None and self._selected_meta is not None:
            try:
                provider = self._make_provider()
            except Exception as exc:  # noqa: BLE001
                messagebox.showwarning("数据源不可用", str(exc), parent=self)
                return
            candidate = self._selected_candidate
            self._set_busy(True, "正在刮削《%s》并整理…" % candidate.title)

            def worker2():
                try:
                    res = pipeline.scrape_candidate(
                        self.app.store, provider, task_id, candidate, out,
                        on_event=self.app._pipeline_event,
                        conflict_resolver=self.app._resolve_conflict,
                        actor_aliases=actor_aliases,
                        lock_nfo=lock_nfo,
                        crop_poster_from_fanart=crop_poster_from_fanart, poster_watermark=poster_watermark,
                        translation=self.app.app_config.translation,
                        nfo_filter=nfo_filter,
                    )
                except Exception as exc:  # noqa: BLE001
                    res = {"ok": False, "error": str(exc)}
                self._q.put(("scrape_done", res))

            threading.Thread(target=worker2, daemon=True).start()
            return
        messagebox.showinfo("提示", "请先选择一条候选影片（并等待详情加载完成），或先解析网址", parent=self)

    def _handle_scrape_done(self, res: Dict[str, Any]) -> None:
        self._set_busy(False)
        self.app.q.put(("refresh_all", None))
        if res.get("ok"):
            task = res.get("task") or {}
            target = task.get("output_path") or ""
            self.var_status.set("整理成功")
            self.var_preview_info.set("整理成功，已移动到：\n%s" % target)
            self._append_log("补刮成功：%s → %s" % (Path(self.task["video_path"]).name, target))
            self.after(700, self._close_after_success)
        elif res.get("skipped"):
            self.var_status.set("已跳过")
            self.var_preview_info.set("目标目录已存在，已按选择跳过此影片（源文件保留在原始位置）。")
            self._append_log("已跳过：%s" % (res.get("error") or "目标目录冲突"))
            self._update_confirm_state()
        else:
            msg = res.get("error") or "未知错误"
            self.var_status.set("整理失败")
            self.var_preview_info.set("整理失败：%s" % msg)
            self._append_log("补刮失败：%s" % msg)
            messagebox.showwarning("刮削失败", msg, parent=self)
            self._update_confirm_state()

    def _close_after_success(self) -> None:
        if not self._closed:
            self._on_close()

    def _on_close(self) -> None:
        self._closed = True
        try:
            if self in self.app._dialogs:
                self.app._dialogs.remove(self)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.destroy()
        except tk.TclError:
            pass


class NfoPreviewDialog(tk.Toplevel):
    """只读 NFO 预览窗口：优先展示已写入的 movie.nfo，未落盘时展示按当前元数据生成的 XML。"""

    def __init__(self, parent, title: str, content: str, subtitle: str = "",
                 on_edit=None) -> None:
        super().__init__(parent)
        self._on_edit = on_edit
        self.title(title)
        self.geometry("840x640")
        self.minsize(580, 420)
        self.transient(parent)

        root = ttk.Frame(self, padding=10)
        root.pack(fill="both", expand=True)
        if subtitle:
            ttk.Label(root, text=subtitle, justify="left", wraplength=800).pack(anchor="w", pady=(0, 6))

        body = ttk.Frame(root)
        body.pack(fill="both", expand=True)
        self.text = tk.Text(
            body, wrap="none", font=("Consolas", 10), bg="#fbfbfb", fg="#222",
            insertbackground="#222", relief="solid", borderwidth=1,
        )
        ys = ttk.Scrollbar(body, orient="vertical", command=self.text.yview)
        xs = ttk.Scrollbar(body, orient="horizontal", command=self.text.xview)
        self.text.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.text.insert("1.0", content)
        self.text.configure(state="disabled")
        self.text.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)

        btns = ttk.Frame(root)
        btns.pack(fill="x", pady=(8, 0))
        if on_edit is not None:
            ttk.Button(btns, text="编辑 NFO", command=self._edit).pack(side="left", padx=(0, 6))
        ttk.Button(btns, text="复制 NFO 文本", command=self._copy).pack(side="left")
        ttk.Button(btns, text="关闭", command=self.destroy).pack(side="right")
        self._status = tk.StringVar(value="")
        ttk.Label(btns, textvariable=self._status, foreground="#666").pack(side="left", padx=(10, 0))
        self.bind("<Escape>", lambda _e: self.destroy())

    def _edit(self) -> None:
        callback = self._on_edit
        try:
            self.destroy()
        except tk.TclError:
            pass
        if callable(callback):
            callback()

    def _copy(self) -> None:
        try:
            self.clipboard_clear()
            self.clipboard_append(self.text.get("1.0", "end-1c"))
            self.update_idletasks()
            self._status.set("已复制到剪贴板")
        except tk.TclError:
            self._status.set("复制失败")


class ManualNfoDialog(tk.Toplevel):
    """编辑 NFO（预设填空题）：按表单填写元数据，保存后生成/覆盖对应 NFO 文件。"""

    def __init__(self, parent, *, task=None, video_path: str = "", nfo_path=None,
                 fields=None, base_meta=None, lock_nfo: bool = True,
                 on_saved=None, nfo_filter=None) -> None:
        super().__init__(parent)
        self._task = dict(task or {})
        self._video_path = str(video_path or self._task.get("video_path") or "")
        self._nfo_path = Path(nfo_path) if nfo_path else None
        self._base_meta = base_meta
        self._on_saved = on_saved
        self._nfo_filter = nfo_filters.normalize_settings(nfo_filter)
        self._initial = {
            str(k): "" if v is None else str(v) for k, v in dict(fields or {}).items()
        }
        self.var_lock = tk.BooleanVar(value=bool(lock_nfo))
        self.var_status = tk.StringVar(value="")
        self._vars: Dict[str, tk.StringVar] = {}
        self._texts: Dict[str, tk.Text] = {}

        self.title("编辑 NFO")
        self.geometry("920x760")
        self.minsize(760, 600)
        self.transient(parent)
        self._build_ui()
        self.bind("<Escape>", lambda _e: self.destroy())

    def _build_ui(self) -> None:
        outer = ttk.Frame(self, padding=10)
        outer.pack(fill="both", expand=True)
        file_text = "文件：%s" % (self._video_path or "（无）")
        if self._nfo_path is not None:
            file_text += "\nNFO 保存位置：%s" % self._nfo_path
        ttk.Label(outer, text=file_text, justify="left", wraplength=870).pack(anchor="w", pady=(0, 4))
        ttk.Label(
            outer,
            text="预设字段填空题：按需填写，留空即不写入；点击“保存”自动生成对应 NFO。",
            foreground="#666",
        ).pack(anchor="w", pady=(0, 6))
        if nfo_filters.is_active(self._nfo_filter):
            filter_parts = []
            if self._nfo_filter.get("filter_directors"):
                filter_parts.append("导演")
            if self._nfo_filter.get("filter_male_actors"):
                filter_parts.append("男演员")
            ttk.Label(
                outer,
                text="当前设置已开启 NFO 内容过滤：保存时不会写入 %s（表单中留空或填写该字段也会被过滤）。" % "、".join(filter_parts),
                foreground="#b26a00",
            ).pack(anchor="w", pady=(0, 6))

        body = ttk.Frame(outer)
        body.pack(fill="both", expand=True)
        canvas = tk.Canvas(body, highlightthickness=0)
        vsb = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        form = ttk.Frame(canvas, padding=(4, 2, 10, 4))
        window_id = canvas.create_window((0, 0), window=form, anchor="nw")
        form.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(window_id, width=max(1, e.width)))
        self._canvas = canvas

        def make_var(key: str) -> tk.StringVar:
            value = tk.StringVar(value=self._initial.get(key, ""))
            self._vars[key] = value
            return value

        def pair_row(label1: str, key1: str, label2: str, key2: str) -> None:
            row = ttk.Frame(form)
            row.pack(fill="x", pady=3)
            left = ttk.Frame(row)
            left.pack(side="left", fill="x", expand=True, padx=(0, 8))
            ttk.Label(left, text=label1, width=10, anchor="e").pack(side="left", padx=(0, 6))
            ttk.Entry(left, textvariable=make_var(key1)).pack(side="left", fill="x", expand=True)
            right = ttk.Frame(row)
            right.pack(side="left", fill="x", expand=True)
            ttk.Label(right, text=label2, width=10, anchor="e").pack(side="left", padx=(0, 6))
            ttk.Entry(right, textvariable=make_var(key2)).pack(side="left", fill="x", expand=True)

        def full_row(label: str, key: str) -> None:
            row = ttk.Frame(form)
            row.pack(fill="x", pady=3)
            ttk.Label(row, text=label, width=10, anchor="e").pack(side="left", padx=(0, 6))
            ttk.Entry(row, textvariable=make_var(key)).pack(side="left", fill="x", expand=True)

        def text_row(label: str, key: str, height: int) -> None:
            row = ttk.Frame(form)
            row.pack(fill="x", pady=3)
            ttk.Label(row, text=label, width=10, anchor="ne").pack(side="left", padx=(0, 6))
            box = tk.Text(row, height=height, wrap="word", relief="solid", borderwidth=1)
            box.pack(side="left", fill="x", expand=True)
            box.insert("1.0", self._initial.get(key, ""))
            self._texts[key] = box

        # 番号 / 国家 / 年代（一行三列）
        top_row = ttk.Frame(form)
        top_row.pack(fill="x", pady=3)
        for label, key in (("番号", "number"), ("国家", "countries"), ("年代", "year")):
            cell = ttk.Frame(top_row)
            cell.pack(side="left", fill="x", expand=True, padx=(0, 8))
            ttk.Label(cell, text=label, width=6, anchor="e").pack(side="left", padx=(0, 4))
            ttk.Entry(cell, textvariable=make_var(key)).pack(side="left", fill="x", expand=True)

        full_row("演员", "actors")
        ttk.Label(form, text="多个以逗号、顿号或换行隔开", foreground="#1f7a8c").pack(
            anchor="w", padx=(86, 0), pady=(0, 2))
        full_row("标题", "title")
        full_row("原标题", "original_title")
        text_row("简介", "plot", 4)
        text_row("原简介", "outline", 3)
        ttk.Label(form, text="原简介仅在上方填写时写入 NFO，不会自动从简介截取", foreground="#1f7a8c").pack(
            anchor="w", padx=(86, 0), pady=(0, 2))
        full_row("类别", "genres")
        ttk.Label(form, text="多个以逗号、顿号或换行隔开", foreground="#1f7a8c").pack(
            anchor="w", padx=(86, 0), pady=(0, 2))
        full_row("标签", "tags")
        ttk.Label(form, text="多个以逗号隔开", foreground="#1f7a8c").pack(
            anchor="w", padx=(86, 0), pady=(0, 2))
        pair_row("发行日期", "premiered", "时长", "runtime")
        pair_row("评分", "rating", "想看人数", "want_count")
        pair_row("导演", "directors", "系列", "series")
        full_row("系列简介", "series_overview")
        pair_row("制作商", "studio", "发行商", "publisher")
        full_row("封面图地址", "poster_url")
        full_row("背景图地址", "fanart_url")
        full_row("预告片地址", "trailer")
        ttk.Label(
            form,
            text="提示：时长填整数分钟；评分 0–10；图片/预告片地址每行一个；保存后自动写入 NFO（不会移动或修改视频）。",
            foreground="#666",
            wraplength=820,
            justify="left",
        ).pack(anchor="w", pady=(4, 2))
        lock_row = ttk.Frame(form)
        lock_row.pack(fill="x", pady=(4, 0))
        ttk.Checkbutton(
            lock_row, text="锁定 NFO（lockdata=true，防止 Emby 在线覆盖手动内容）",
            variable=self.var_lock,
        ).pack(side="left")

        bottom = ttk.Frame(outer)
        bottom.pack(fill="x", pady=(8, 0))
        ttk.Label(bottom, textvariable=self.var_status, foreground="#c62828").pack(side="left")
        ttk.Button(bottom, text="关闭", command=self.destroy).pack(side="right")
        self.btn_save = ttk.Button(bottom, text="保存", command=self.save)
        self.btn_save.pack(side="right", padx=(0, 8))

    def _collect_fields(self) -> Dict[str, str]:
        fields = {key: var.get().strip() for key, var in self._vars.items()}
        for key, box in self._texts.items():
            fields[key] = box.get("1.0", "end-1c").strip()
        return fields

    def save(self) -> None:
        if self._nfo_path is None:
            messagebox.showwarning("无法保存", "未确定 NFO 保存位置", parent=self)
            return
        fields = self._collect_fields()
        try:
            result = write_manual_nfo(
                self._nfo_path, fields, base=self._base_meta,
                video_path=self._video_path, lockdata=bool(self.var_lock.get()),
                nfo_filter=self._nfo_filter,
            )
        except ValueError as exc:
            self.var_status.set(str(exc))
            messagebox.showwarning("无法保存", str(exc), parent=self)
            return
        except Exception as exc:  # noqa: BLE001
            self.var_status.set("保存失败：%s" % exc)
            messagebox.showwarning("保存失败", str(exc), parent=self)
            return
        if callable(self._on_saved):
            try:
                self._on_saved(result)
            except Exception:  # noqa: BLE001
                pass
        msg = "NFO 已保存：\n%s" % result["path"]
        if result.get("changed"):
            if result.get("backup"):
                msg += "\n旧 NFO 已备份到（程序数据目录，不占用影片目录）：%s" % result["backup"]
        else:
            msg += "\n内容未变化，未重写文件。"
        messagebox.showinfo("编辑 NFO", msg, parent=self)
        self.destroy()


# =========================================================================== 主窗口
class ScraperApp(tk.Tk):
    def __init__(self, config_file=None, store: Optional[TaskStore] = None) -> None:
        super().__init__()
        self.title("%s v%s - %s" % (APP_NAME, APP_VERSION, APP_DISPLAY_NAME))
        # 初始窗口按屏幕可用区域自适应并居中（常见 1920×1080 下为 1500×940），
        # 最小尺寸限制为 1280×820，避免窗口化缩得过小时把按钮/表格裁出可视区。
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        win_w = min(1500, max(1024, sw - 80))
        win_h = min(940, max(660, sh - 130))
        pos_x = max(0, (sw - win_w) // 2)
        pos_y = max(0, (sh - win_h) // 2 - 10)
        self.geometry("%dx%d+%d+%d" % (win_w, win_h, pos_x, pos_y))
        self.minsize(min(1280, win_w), min(820, win_h))

        self._config_file = Path(config_file) if config_file else config_path()
        self._profiles = ConfigProfiles(self._config_file)
        self._profile_name, self.app_config = self._profiles.load_startup()
        self.store = store or TaskStore(db_path())
        self._recovered = self.store.recover_stale()
        try:
            self._recovery_summary = pipeline.recover_on_startup(self.store)
        except Exception:  # noqa: BLE001 - 恢复异常不阻塞启动
            self._recovery_summary = {}

        self._provider_choices = provider_choices()
        self._display_to_key = {name: key for key, name in self._provider_choices}
        self._key_to_display = {key: name for key, name in self._provider_choices}
        configured_key = self.app_config.provider if self.app_config.provider in self._key_to_display else ""
        self._config_warning = ""
        if not configured_key and self._provider_choices:
            configured_key = self._provider_choices[0][0]
            if self.app_config.provider:
                self._config_warning = "配置的数据源 %s 不可用，已切换到 %s" % (self.app_config.provider, configured_key)
        if not configured_key:
            configured_key = DEFAULT_PROVIDER
        network = self.app_config.network
        lib = self.app_config.library
        cache_cfg = self.app_config.cache
        self._source_dirs: List[str] = list(lib.source_dirs)
        self._exclude_dirs: List[str] = list(lib.exclude_dirs)

        self.q: "queue.Queue" = queue.Queue()
        self._busy = False
        self._batch_running = False
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._task_cache: Dict[int, Dict[str, Any]] = {}
        self._candidate_cache: Dict[int, List[SearchResult]] = {}
        self._candidate_loading: set = set()
        self._selected_task_id: Optional[int] = None
        self._selected_actor: str = ""
        self._failure_tasks: List[Dict[str, Any]] = []
        self._fail_filter_reason: str = ""
        self._fail_counts: Dict[str, int] = {}
        self._dialogs: List[RetryDialog] = []
        self._pending_conflicts: List[Any] = []
        self._options_provider_key: str = ""
        self._option_vars: Dict[str, Any] = {}
        self._progress_total = 0
        self._progress_done = 0
        self._current_stage = ""
        self._last_summary: Optional[Dict[str, Any]] = None

        self._tab1_results: List[SearchResult] = []
        self._cand_items: List[SearchResult] = []
        self._batch_meta = None
        self._batch_preview_token = ""
        self._batch_preview_final_id = ""
        self._nfo_dialog = None
        self._nfo_edit_dialog = None
        self._search_seq = 0
        self._last_kw = ""
        self._conflict_remember: Optional[str] = None
        self._image_cache: Dict[str, Any] = {}
        self._preview_ctx: Dict[str, Optional[str]] = {"tab1": None, "batch": None}
        self._preview_photos: Dict[str, Any] = {}
        self._preview_sources: Dict[str, Dict[str, Any]] = {}
        # 界面流畅度优化：事件批量处理 + 刷新合并/节流 + 本地封面解码缓存 + 分辨率探测缓存
        self._poll_batch = False
        self._pending_logs: List[str] = []
        self._dashboard_dirty = False
        self._failures_dirty = False
        self._actors_dirty = False
        self._last_failures_refresh = 0.0
        self._last_actors_refresh = 0.0
        self._last_dashboard_stats = 0.0
        self._dashboard_stats_cache: Optional[Dict[str, int]] = None
        self._cover_image_cache: Dict[Any, Any] = {}
        self._resolution_text_cache: Dict[Any, str] = {}
        self._LOG_TEXT_MAX_LINES = 3000

        self.var_provider = tk.StringVar(value=self._key_to_display.get(configured_key, configured_key))
        self.var_profile = tk.StringVar(value=self._profile_name)
        self.var_profile_info = tk.StringVar(value="")
        self.var_profile_info_view = tk.StringVar(value="")
        self.var_proxy = tk.StringVar(value=network.proxy)
        self.var_interval = tk.StringVar(value=str(network.interval))
        self.var_timeout = tk.StringVar(value=str(network.timeout))
        self.var_cookie = tk.StringVar(value=network.cookie)
        self.var_output = tk.StringVar(value=lib.output_dir)
        self.var_recursive = tk.BooleanVar(value=bool(lib.recursive))
        self.var_skip_nfo = tk.BooleanVar(value=bool(lib.skip_if_nfo))
        self.var_lock_nfo = tk.BooleanVar(value=bool(lib.lock_nfo))
        self.var_nfo_filter_directors = tk.BooleanVar(value=bool(lib.nfo_filter_directors))
        self.var_nfo_filter_male_actors = tk.BooleanVar(value=bool(lib.nfo_filter_male_actors))
        self.var_nfo_filter_male_names = tk.StringVar(
            value=", ".join(nfo_filters.parse_male_names(lib.nfo_filter_male_names)))
        self.var_crop_from_fanart = tk.BooleanVar(value=bool(lib.poster_crop_from_fanart))
        self.var_watermark_resolution = tk.BooleanVar(value=bool(lib.poster_watermark_resolution))
        self.var_wm_ltx_keywords = tk.StringVar(
            value=poster_watermarks.format_keywords(lib.poster_watermark_ltx_keywords))
        self.var_wm_crack_keywords = tk.StringVar(
            value=poster_watermarks.format_keywords(lib.poster_watermark_crack_keywords))
        self.var_wm_subtitle_keywords = tk.StringVar(
            value=poster_watermarks.format_keywords(lib.poster_watermark_subtitle_keywords))
        self.var_rename_by_number = tk.BooleanVar(value=bool(lib.organizer_rename_by_number))
        self.var_source_cleanup = tk.BooleanVar(value=bool(lib.source_cleanup_enabled))
        self.var_source_cleanup_keywords = tk.StringVar(
            value=poster_watermarks.format_keywords(lib.source_cleanup_keywords))
        self.var_source_cleanup_include_videos = tk.BooleanVar(
            value=bool(lib.source_cleanup_include_videos))
        self.var_cache_enabled = tk.BooleanVar(value=bool(cache_cfg.enabled))
        self.var_cache_ttl = tk.StringVar(value=str(cache_cfg.ttl_hours))
        self.var_cache_info = tk.StringVar(value="")
        multi_cfg = self.app_config.multi.normalized()
        self.var_multi_enabled = tk.BooleanVar(value=bool(multi_cfg.enabled))
        self.var_multi_concurrency = tk.StringVar(value=str(multi_cfg.concurrency))
        self.var_multi_timeout = tk.StringVar(value=str(multi_cfg.timeout))
        self.var_multi_retries = tk.StringVar(value=str(multi_cfg.retries))
        self.var_match_auto = tk.StringVar(value=str(int(multi_cfg.auto_threshold)))
        self.var_match_confirm = tk.StringVar(value=str(int(multi_cfg.confirm_threshold)))
        self.var_match_weights = {
            k: tk.StringVar(value=str(round(float(v), 2))) for k, v in multi_cfg.weights.items()
        }
        self._multi_priority: List[str] = list(multi_cfg.providers)
        known_multi = [k for k, _ in (self._provider_choices or provider_choices())]
        self._multi_checked: set = (
            set(k for k in multi_cfg.providers if k in known_multi)
            if multi_cfg.providers else set(known_multi)
        )
        self.var_provider_health = tk.StringVar(value="尚未检查数据源连接")
        emby_cfg = self.app_config.emby.normalized()
        self.var_emby_enabled = tk.BooleanVar(value=bool(emby_cfg.enabled))
        self.var_emby_url = tk.StringVar(value=emby_cfg.url)
        self.var_emby_key = tk.StringVar(value=emby_cfg.api_key)
        self.var_emby_refresh = tk.BooleanVar(value=bool(emby_cfg.refresh_on_success))
        self.var_emby_timeout = tk.StringVar(value=str(emby_cfg.timeout))
        self.var_backup_info = tk.StringVar(value="备份目录：data\\backups（默认保留最近 10 份）")
        self.var_emby_info = tk.StringVar(value="可选 Emby 联动：仅调用 HTTP API 刷新，不访问 Emby 数据库，默认关闭。")
        tr_cfg = self.app_config.translation.normalized()
        if tr_cfg.scope == "title" and "plot" in tr_cfg.fields:
            # 启动自愈：历史配置勾选了「简介」翻译字段但 API 翻译范围为「仅翻译标题」时，
            # 以简介字段为准对齐为「标题和简介」（否则勾了简介也不会翻译简介）。
            tr_cfg.scope = "title_overview"
        engine_label = {
            "local": TR_ENGINE_LOCAL, "llm": TR_ENGINE_LLM, "api": TR_ENGINE_API,
        }.get(tr_cfg.engine, TR_ENGINE_LOCAL)
        self.var_tr_enabled = tk.BooleanVar(value=bool(tr_cfg.enabled))
        self.var_tr_engine = tk.StringVar(value=engine_label)
        self.var_tr_target = tk.StringVar(value=tr_cfg.target_language)
        self.var_tr_fields = {f: tk.BooleanVar(value=f in tr_cfg.fields) for f in TRANSLATION_FIELDS}
        self.var_tr_prompt = tk.StringVar(value=tr_cfg.prompt)
        self.var_tr_api_url = tk.StringVar(
            value=tr_cfg.api_url or (DEFAULT_TRANSLATOR_API_URL if tr_cfg.engine == "api" else ""))
        self.var_tr_api_key = tk.StringVar(value=tr_cfg.api_key)
        self.var_tr_model = tk.StringVar(value=tr_cfg.model)
        self.var_tr_source_lang = tk.StringVar(value=dict(
            (v, k) for k, v in TR_SOURCE_LANG_OPTIONS).get(tr_cfg.source_language, "自动识别 (auto)"))
        self.var_tr_jav = tk.BooleanVar(value=bool(tr_cfg.translate_jav))
        self.var_tr_western = tk.BooleanVar(value=bool(tr_cfg.translate_western))
        self.var_tr_scope = tk.StringVar(value=dict(
            (v, k) for k, v in TR_SCOPE_OPTIONS).get(tr_cfg.scope, "标题和简介"))
        self.var_tr_force = tk.BooleanVar(value=bool(tr_cfg.force_retranslate))
        self.var_tr_timeout = tk.StringVar(value=str(tr_cfg.timeout))
        from . import translator as _translator
        self.var_tr_status = tk.StringVar(value=_translator.model_status_text(self.app_config.translation))
        self.var_library_info = tk.StringVar(value="增量扫描 / 重复检测 / 多版本 / 字幕状态（全部只读，不删除任何文件）")
        self.var_img_info = tk.StringVar(value="输入 Work ID 加载图片候选；支持校验、选中、替换、锁定、独立重试。")
        self.var_dash_recovery = tk.StringVar(value="启动恢复：无异常批次")
        self.var_query = tk.StringVar()
        self.var_info1 = tk.StringVar(value="在左侧选择一条搜索结果查看详情。")
        self.var_info2 = tk.StringVar(value="选择批量任务后，这里显示候选结果与影片信息。")
        self.var_stats = tk.StringVar(value="任务进度 0/0   成功：0   失败：0   未匹配：0   待确认：0   跳过：0")
        self.var_status = tk.StringVar(value="就绪")
        self.var_scan_summary = tk.StringVar(value="")
        self.var_out_summary = tk.StringVar(value="")
        self.var_fail_info = tk.StringVar(value="暂无失败任务。")
        self.var_actor_info = tk.StringVar(value="选择左侧演员查看其影片。")
        self.var_dash_progress = tk.StringVar(value="当前无任务")
        self.var_dash = {
            "total": tk.StringVar(value="0"),
            "waiting": tk.StringVar(value="0"),
            "processing": tk.StringVar(value="0"),
            "success": tk.StringVar(value="0"),
            "failed": tk.StringVar(value="0"),
            "today": tk.StringVar(value="0"),
        }

        self._build_ui()
        self._refresh_profile_ui()
        self._refresh_multi_priority_list()
        self._refresh_path_widgets()
        self._update_path_summaries()
        self._refresh_cache_info()
        self.refresh_all()
        self._update_action_state()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(120, self._poll)
        if self._config_warning:
            self._log(self._config_warning)
        if self._recovered:
            self._log("检测到上次未完成的任务 %d 个，已恢复为待处理，可点击“开始扫描并自动整理”继续。" % self._recovered)

    # ------------------------------------------------------------------ 顶部 UI 构建
    def _build_ui(self) -> None:
        ui_theme.apply_theme(self)
        ui_theme.apply_window_icon(self)
        try:
            style = ttk.Style(self)
            style.configure("Treeview", rowheight=28)
            style.configure("Card.TLabel", font=(ui_theme.FONT, 20, "bold"))
        except tk.TclError:
            pass
        try:
            self.configure(bg=ui_theme.BG)
        except tk.TclError:
            pass

        # 侧边栏导航（兼容原 ttk.Notebook 接口：add / tabs / tab / select）
        self.notebook = ui_theme.SidebarNotebook(self, brand=APP_DISPLAY_NAME)
        self.tab_dash = ttk.Frame(self.notebook, padding=(4, 2, 4, 4))
        self.tab_batch = ttk.Frame(self.notebook, padding=8)
        self.tab_actors = ttk.Frame(self.notebook, padding=8)
        self.tab_failures = ttk.Frame(self.notebook, padding=8)
        self.tab_search = ttk.Frame(self.notebook, padding=6)
        self.tab_providers = ttk.Frame(self.notebook, padding=10)
        self.tab_settings = ttk.Frame(self.notebook, padding=10)
        self.tab_images = ttk.Frame(self.notebook, padding=8)
        self.tab_library = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(self.tab_dash, text="工作台")
        self.notebook.add(self.tab_batch, text="智能刮削")
        self.notebook.add(self.tab_actors, text="演员库")
        self.notebook.add(self.tab_failures, text="任务中心")
        self.notebook.add(self.tab_search, text="手动搜索")
        self.notebook.add(self.tab_providers, text="数据源中心")
        self.notebook.add(self.tab_images, text="图片中心")
        self.notebook.add(self.tab_library, text="媒体库管理")
        self.notebook.add(self.tab_settings, text="设置")
        self._build_profile_bar()
        self.notebook.pack(fill="both", expand=True)

        self._build_dashboard_tab()
        self._build_batch_tab()
        self._build_actors_tab()
        self._build_failures_tab()
        self._build_search_tab()
        self._build_providers_tab()
        self._build_images_tab()
        self._build_library_tab()
        self._build_settings_tab()

        # 底部日志默认折叠，保留原 log_text 控件及全部写入逻辑。
        self._log_expanded = False
        self.var_log_toggle = tk.StringVar(value="运行日志　展开")
        log_frame = tk.Frame(self, bg=ui_theme.BG, highlightthickness=1,
                             highlightbackground=ui_theme.CARD_BORDER, bd=0)
        log_frame.pack(side="bottom", fill="x")
        log_header = ttk.Frame(log_frame, style="Chrome.TFrame", padding=(12, 6))
        log_header.pack(fill="x")
        self.btn_log_toggle = ttk.Button(
            log_header, textvariable=self.var_log_toggle, command=self.toggle_log, width=16)
        self.btn_log_toggle.pack(side="left")
        ttk.Label(log_header, textvariable=self.var_status, style="Muted.TLabel",
                  anchor="w").pack(side="left", fill="x", expand=True, padx=(12, 0))
        self.log_body = ttk.Frame(log_frame, padding=(12, 0, 12, 10))
        self.log_text = tk.Text(
            self.log_body, height=7, wrap="word", state="disabled", font=("Consolas", 9),
            bg=ui_theme.SURFACE, fg=ui_theme.MUTED, relief="flat", bd=0, highlightthickness=1,
            highlightbackground=ui_theme.BORDER, padx=10, pady=8,
        )
        log_scroll = ttk.Scrollbar(self.log_body, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")

    # ------------------------------------------------------------------ 配置方案（顶部切换栏）
    def _profile_display_names(self) -> List[str]:
        if self._profiles.initialized and self._profiles.profiles:
            names = list(self._profiles.profiles.keys())
            if self._profiles.active in names:
                names.remove(self._profiles.active)
                names.insert(0, self._profiles.active)
            return names
        return [self._profiles.DEFAULT_NAME]

    def _build_profile_bar(self) -> None:
        bar = ttk.Frame(self.notebook.topbar, padding=(4, 10, 6, 4))
        bar.pack(fill="x")
        ttk.Label(bar, text="配置方案：", style="Muted.TLabel").pack(side="left")
        self.profile_box = ttk.Combobox(
            bar, textvariable=self.var_profile, state="readonly", width=22,
            values=self._profile_display_names(),
        )
        self.profile_box.pack(side="left", padx=(4, 6))
        self.profile_box.bind("<<ComboboxSelected>>", self._on_profile_selected)
        self.btn_profile_switch = ttk.Button(bar, text="切换", command=self.switch_profile)
        self.btn_profile_switch.pack(side="left")
        self.btn_profile_new = ttk.Button(bar, text="新建/另存为…", command=self.create_profile)
        self.btn_profile_new.pack(side="left", padx=(6, 0))
        self.btn_profile_rename = ttk.Button(bar, text="重命名…", command=self.rename_profile)
        self.btn_profile_rename.pack(side="left", padx=(6, 0))
        self.btn_profile_delete = ttk.Button(bar, text="删除…", command=self.delete_profile)
        self.btn_profile_delete.pack(side="left", padx=(6, 0))
        ttk.Label(bar, textvariable=self.var_profile_info_view, style="Muted.TLabel", anchor="w").pack(
            side="left", padx=(10, 0))
        ttk.Button(bar, text="打开配置目录", command=self.open_profile_dir).pack(side="right")

    def _refresh_profile_ui(self) -> None:
        names = self._profile_display_names()
        try:
            self.profile_box.configure(values=names)
        except (tk.TclError, AttributeError):
            pass
        if self._profile_name not in names and names:
            self._profile_name = names[0]
        self.var_profile.set(self._profile_name)
        directory = self._profiles.dir if self._profiles.initialized else self._config_file.parent
        if self._profiles.initialized:
            self.var_profile_info.set(
                "当前配置：[%s]    存储：%s" % (self._profile_name, directory))
            self.var_profile_info_view.set("当前配置：[%s]" % self._profile_name)
        else:
            self.var_profile_info.set(
                "当前为默认 config.json；新建/重命名/切换配置后，配置方案保存在：%s" % directory)
            self.var_profile_info_view.set("当前为默认配置 config.json")

    def _on_profile_selected(self, _event=None) -> None:
        target = self.var_profile.get().strip()
        if target and target != self._profile_name:
            self._switch_profile_to(target)

    def _profile_busy_guard(self) -> bool:
        if self._busy or self._batch_running:
            messagebox.showinfo("提示", "当前有任务正在运行，请等待完成或停止后再切换/管理配置方案。", parent=self)
            self._refresh_profile_ui()
            return True
        return False

    def _validate_profile_name(self, name: str) -> str:
        text = str(name or "").strip()
        if not text:
            return "配置名称不能为空"
        if len(text) > 40:
            return "配置名称不能超过 40 个字符"
        if any(ch in text for ch in '\\/:*?"<>|') or any(ord(ch) < 32 for ch in text):
            return '配置名称不能包含 \\ / : * ? " < > | 或控制字符'
        return ""

    def open_profile_dir(self) -> None:
        try:
            self._profiles.dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showwarning("提示", "无法创建配置目录：%s" % exc, parent=self)
            return
        open_in_explorer(self._profiles.dir)

    def _apply_config_to_ui(self, cfg: AppConfig) -> None:
        """把指定配置方案（完整 AppConfig）应用到界面控件，不写盘。"""
        self.app_config = cfg
        network = cfg.network.normalized()
        lib = cfg.library.normalized()
        cache_cfg = cfg.cache.normalized()
        multi_cfg = cfg.multi.normalized()
        emby_cfg = cfg.emby.normalized()

        provider_key = cfg.provider if cfg.provider in self._key_to_display else ""
        if not provider_key and self._provider_choices:
            provider_key = self._provider_choices[0][0]
        if not provider_key:
            provider_key = DEFAULT_PROVIDER
        self.var_provider.set(self._key_to_display.get(provider_key, provider_key))
        self.var_proxy.set(network.proxy)
        self.var_interval.set(str(network.interval))
        self.var_timeout.set(str(network.timeout))
        self.var_cookie.set(network.cookie)
        self._source_dirs = list(lib.source_dirs)
        self._exclude_dirs = list(lib.exclude_dirs)
        self.var_output.set(lib.output_dir)
        self.var_recursive.set(bool(lib.recursive))
        self.var_skip_nfo.set(bool(lib.skip_if_nfo))
        self.var_lock_nfo.set(bool(lib.lock_nfo))
        self.var_nfo_filter_directors.set(bool(lib.nfo_filter_directors))
        self.var_nfo_filter_male_actors.set(bool(lib.nfo_filter_male_actors))
        self.var_nfo_filter_male_names.set(", ".join(lib.nfo_filter_male_names))
        self.var_crop_from_fanart.set(bool(lib.poster_crop_from_fanart))
        self.var_watermark_resolution.set(bool(lib.poster_watermark_resolution))
        self.var_wm_ltx_keywords.set(
            poster_watermarks.format_keywords(lib.poster_watermark_ltx_keywords))
        self.var_wm_crack_keywords.set(
            poster_watermarks.format_keywords(lib.poster_watermark_crack_keywords))
        self.var_wm_subtitle_keywords.set(
            poster_watermarks.format_keywords(lib.poster_watermark_subtitle_keywords))
        self.var_rename_by_number.set(bool(lib.organizer_rename_by_number))
        self.var_source_cleanup.set(bool(lib.source_cleanup_enabled))
        self.var_source_cleanup_keywords.set(
            poster_watermarks.format_keywords(lib.source_cleanup_keywords))
        self.var_source_cleanup_include_videos.set(
            bool(lib.source_cleanup_include_videos))
        self.var_cache_enabled.set(bool(cache_cfg.enabled))
        self.var_cache_ttl.set(str(cache_cfg.ttl_hours))
        self.var_multi_enabled.set(bool(multi_cfg.enabled))
        self.var_multi_concurrency.set(str(multi_cfg.concurrency))
        self.var_multi_timeout.set(str(multi_cfg.timeout))
        self.var_multi_retries.set(str(multi_cfg.retries))
        self.var_match_auto.set(str(int(multi_cfg.auto_threshold)))
        self.var_match_confirm.set(str(int(multi_cfg.confirm_threshold)))
        for key, default in DEFAULT_MATCH_WEIGHTS.items():
            var = self.var_match_weights.get(key)
            if var is not None:
                var.set(str(round(float(multi_cfg.weights.get(key, default)), 2)))
        self._multi_priority = list(multi_cfg.providers)
        known_multi = [k for k, _ in (self._provider_choices or provider_choices())]
        self._multi_checked = (
            set(k for k in multi_cfg.providers if k in known_multi)
            if multi_cfg.providers else set(known_multi)
        )
        self.var_emby_enabled.set(bool(emby_cfg.enabled))
        self.var_emby_url.set(emby_cfg.url)
        self.var_emby_key.set(emby_cfg.api_key)
        self.var_emby_refresh.set(bool(emby_cfg.refresh_on_success))
        self.var_emby_timeout.set(str(emby_cfg.timeout))
        self.var_provider_health.set("尚未检查数据源连接")
        self._apply_translation_config_to_vars(cfg.translation)

        self._refresh_path_widgets()
        self._update_path_summaries()
        self._refresh_multi_priority_list()
        self._build_provider_options_form()
        self._refresh_cache_info()
        for dlg in list(self._dialogs):
            try:
                dlg.refresh_providers(self._provider_choices)
            except Exception:  # noqa: BLE001
                pass
        self.refresh_all()

    def _switch_profile_to(self, target: str) -> None:
        if self._profile_busy_guard():
            return
        target = str(target or "").strip()
        names = self._profile_display_names()
        if target not in names:
            messagebox.showwarning("切换配置", "配置方案不存在：%s" % target, parent=self)
            self._refresh_profile_ui()
            return
        if target == self._profile_name:
            self._save_config()
            self.var_status.set("已保存当前配置方案：%s" % target)
            self._refresh_profile_ui()
            return
        # 先保存当前界面设置到当前配置方案，再加载目标方案
        self._save_config()
        path = self._profiles.path_for(target)
        if not path.is_file():
            messagebox.showwarning("切换配置", "配置方案文件不存在：\n%s" % path, parent=self)
            self._refresh_profile_ui()
            return
        cfg = AppConfig.load(path)
        self._profiles.active = target
        self._profile_name = target
        self._apply_config_to_ui(cfg)
        self._save_config()
        self._refresh_profile_ui()
        self._log("已切换配置方案：%s（%s）" % (target, path))
        self.var_status.set("已切换配置方案：%s" % target)

    def switch_profile(self) -> None:
        self._switch_profile_to(self.var_profile.get())

    def create_profile(self) -> None:
        if self._profile_busy_guard():
            return
        default_name = "配置%d" % (len(self._profile_display_names()) + 1)
        name = simpledialog.askstring(
            "新建 / 另存为配置方案",
            "输入新配置名称（将保存当前目录设置与数据源设置）：",
            initialvalue=default_name, parent=self,
        )
        if name is None:
            return
        name = str(name).strip()
        error = self._validate_profile_name(name)
        if error:
            messagebox.showwarning("配置名称无效", error, parent=self)
            return
        if name in self._profile_display_names():
            messagebox.showwarning("配置名称已存在", "已存在同名配置方案：%s\n请换一个名称。" % name, parent=self)
            return
        cfg = self._sync_config_from_ui()
        if not self._profiles.ensure_initialized(cfg):
            messagebox.showerror("保存失败", "无法创建配置方案目录或写入默认配置。", parent=self)
            return
        if not self._profiles.add(name, cfg):
            messagebox.showerror("保存失败", "无法保存配置方案：%s" % name, parent=self)
            return
        self._profile_name = name
        self._profiles.active = name
        self._save_config()
        self._refresh_profile_ui()
        self._log("已新建配置方案：%s（%s）" % (name, self._profiles.path_for(name)))
        self.var_status.set("已新建并切换到配置方案：%s" % name)

    def rename_profile(self) -> None:
        if self._profile_busy_guard():
            return
        old = self._profile_name
        name = simpledialog.askstring(
            "重命名配置方案", "新的配置名称：", initialvalue=old, parent=self,
        )
        if name is None:
            return
        name = str(name).strip()
        if name == old:
            return
        error = self._validate_profile_name(name)
        if error:
            messagebox.showwarning("配置名称无效", error, parent=self)
            return
        if name in self._profile_display_names():
            messagebox.showwarning("配置名称已存在", "已存在同名配置方案：%s" % name, parent=self)
            return
        cfg = self._sync_config_from_ui()
        if not self._profiles.initialized and not self._profiles.ensure_initialized(cfg):
            messagebox.showerror("重命名失败", "无法初始化配置方案目录。", parent=self)
            return
        if not self._profiles.rename(old, name):
            messagebox.showerror("重命名失败", "无法重命名配置方案：%s → %s" % (old, name), parent=self)
            return
        self._profile_name = name
        self._profiles.active = name
        self._save_config()
        self._refresh_profile_ui()
        self._log("配置方案已重命名：%s → %s" % (old, name))
        self.var_status.set("配置方案已重命名为：%s" % name)

    def delete_profile(self) -> None:
        if self._profile_busy_guard():
            return
        target = self._profile_name
        names = self._profile_display_names()
        if not self._profiles.initialized or target not in self._profiles.profiles:
            messagebox.showinfo("删除配置", "当前只有默认 config.json，没有可删除的配置方案。", parent=self)
            return
        if len(self._profiles.profiles) <= 1:
            messagebox.showwarning("删除配置", "至少需要保留一个配置方案，不能删除最后一个。", parent=self)
            return
        if not messagebox.askyesno(
                "删除配置方案",
                "确定删除配置方案 [%s] 吗？\n\n"
                "· 只删除该配置方案文件（会移动到 configs\\deleted 备份），不删除任何视频、NFO、图片或任务数据库；\n"
                "· 不会删除该方案曾经设置的源目录/输出目录中的文件。\n\n是否继续？" % target,
                parent=self):
            return
        removing_active = (target == self._profile_name)
        if not self._profiles.remove(target):
            messagebox.showerror("删除失败", "无法删除配置方案：%s" % target, parent=self)
            return
        if removing_active:
            next_name = self._profiles.active
            path = self._profiles.path_for(next_name)
            cfg = AppConfig.load(path) if path.is_file() else AppConfig.load(self._config_file)
            self._profile_name = next_name
            self._apply_config_to_ui(cfg)
            self._save_config()
        self._refresh_profile_ui()
        self._log("已删除配置方案：%s（文件已移动到 configs\\deleted 备份）" % target)
        self.var_status.set("已删除配置方案：%s" % target)

    # ------------------------------------------------------------------ 工作台
    def _build_dashboard_tab(self) -> None:
        tab = self.tab_dash
        bg, card_bg, dark_bg = ui_theme.BG, ui_theme.CARD_BG, ui_theme.DARK_BG

        # ---------------- 顶部两张卡：黑色主卡「开始刮削」 + 浅灰「维护」
        top = tk.Frame(tab, bg=bg)
        top.pack(fill="x")
        top.columnconfigure(0, weight=3)
        top.columnconfigure(1, weight=1, minsize=290)

        hero = ui_theme.RoundedCard(top, bg=dark_bg, radius=24, padx=28, pady=22, outer_bg=bg)
        hero.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        hb = hero.body
        hero_head = tk.Frame(hb, bg=dark_bg)
        hero_head.pack(fill="x")
        tk.Label(hero_head, text="开始刮削", font=(ui_theme.FONT, 26, "bold"),
                 bg=dark_bg, fg=ui_theme.TEXT_ON_DARK).pack(side="left")
        tk.Label(hero_head, text="✂", font=(ui_theme.FONT, 14),
                 bg=dark_bg, fg=ui_theme.MUTED_ON_DARK).pack(side="right")
        tk.Label(
            hb,
            text="进入工作台执行元数据提取、识别与整理；扫描与输出概览会在完成刮削后保持更新。",
            font=(ui_theme.FONT, 11), bg=dark_bg, fg=ui_theme.MUTED_ON_DARK,
            justify="left", wraplength=660, anchor="w",
        ).pack(anchor="w", pady=(10, 22))

        hero_bottom = tk.Frame(hb, bg=dark_bg)
        hero_bottom.pack(fill="x")
        metrics = tk.Frame(hero_bottom, bg=dark_bg)
        metrics.pack(side="left")
        for key, label in (("total", "影片总数"), ("success", "已入库")):
            cell = tk.Frame(metrics, bg=dark_bg)
            cell.pack(side="left", padx=(0, 36))
            tk.Label(cell, text=label, font=(ui_theme.FONT, 9), bg=dark_bg,
                     fg=ui_theme.MUTED_ON_DARK).pack(anchor="w")
            tk.Label(cell, textvariable=self.var_dash[key], font=(ui_theme.FONT, 20, "bold"),
                     bg=dark_bg, fg=ui_theme.TEXT_ON_DARK).pack(anchor="w")
        ttk.Button(
            hero_bottom, text="▶  前往工作台", style="HeroWhite.TButton",
            command=lambda: self.notebook.select(self.tab_batch),
        ).pack(side="right", anchor="s")

        maint = ui_theme.RoundedCard(top, bg=card_bg, radius=24, padx=24, pady=22, outer_bg=bg)
        maint.grid(row=0, column=1, sticky="nsew")
        mb = maint.body
        maint_head = tk.Frame(mb, bg=card_bg)
        maint_head.pack(fill="x")
        tk.Label(maint_head, text="维护", font=(ui_theme.FONT, 15, "bold"),
                 bg=card_bg, fg=ui_theme.TEXT).pack(side="left")
        tk.Label(maint_head, text="✚", font=(ui_theme.FONT, 12),
                 bg=card_bg, fg=ui_theme.MUTED).pack(side="right")
        tk.Label(
            mb, text="预览目录变更、修复元数据并处理批量重写。",
            font=(ui_theme.FONT, 10), bg=card_bg, fg=ui_theme.MUTED,
            justify="left", wraplength=230, anchor="w",
        ).pack(anchor="w", pady=(10, 20))
        ttk.Button(
            mb, text="去任务中心", style="Primary.TButton",
            command=lambda: self.notebook.select(self.tab_failures),
        ).pack(fill="x")

        # ---------------- 统计卡片行
        stats_row = tk.Frame(tab, bg=bg)
        stats_row.pack(fill="x", pady=(14, 0))
        specs = [
            ("total", "扫描影片总数"),
            ("waiting", "等待处理"),
            ("processing", "正在刮削"),
            ("success", "成功"),
            ("failed", "失败"),
            ("today", "今日整理数量"),
        ]
        self._dash_cards = {}
        for idx, (key, label) in enumerate(specs):
            card = ui_theme.RoundedCard(stats_row, bg=card_bg, radius=16, padx=16, pady=12, outer_bg=bg)
            card.grid(row=0, column=idx, sticky="nsew", padx=(0 if idx == 0 else 10, 0))
            stats_row.columnconfigure(idx, weight=1)
            tk.Label(card.body, text=label, font=(ui_theme.FONT, 9),
                     bg=card_bg, fg=ui_theme.MUTED).pack(anchor="w")
            lbl = tk.Label(card.body, textvariable=self.var_dash[key], font=(ui_theme.FONT, 19, "bold"),
                           bg=card_bg, fg=ui_theme.TEXT)
            lbl.pack(anchor="w", pady=(2, 0))
            self._dash_cards[key] = lbl

        # ---------------- 进度卡片
        prog = ui_theme.RoundedCard(tab, bg=card_bg, radius=18, padx=18, pady=14, outer_bg=bg)
        prog.pack(fill="x", pady=(14, 0))
        pb = prog.body
        tk.Label(pb, text="当前任务进度", font=(ui_theme.FONT, 10, "bold"),
                 bg=card_bg, fg=ui_theme.TEXT).pack(anchor="w")
        self.dash_bar = ttk.Progressbar(pb, mode="determinate", maximum=100)
        self.dash_bar.pack(fill="x", pady=(8, 0))
        tk.Label(pb, textvariable=self.var_dash_progress, font=(ui_theme.FONT, 10),
                 bg=card_bg, fg=ui_theme.MUTED).pack(anchor="w", pady=(6, 0))

        # ---------------- 操作按钮行
        actions = tk.Frame(tab, bg=bg)
        actions.pack(fill="x", pady=(14, 0))
        ttk.Button(actions, text="前往批量刮削",
                   command=lambda: self.notebook.select(self.tab_batch)).pack(side="left")
        ttk.Button(actions, text="前往失败任务",
                   command=lambda: self.notebook.select(self.tab_failures)).pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="打开整理输出目录", command=self.open_output_dir).pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="刷新数据", command=self.refresh_all).pack(side="left", padx=(8, 0))

        # ---------------- 说明卡片
        tips = ui_theme.RoundedCard(tab, bg=card_bg, radius=18, padx=18, pady=14, outer_bg=bg)
        tips.pack(fill="x", pady=(14, 0))
        tb = tips.body
        tk.Label(tb, text="说明", font=(ui_theme.FONT, 10, "bold"),
                 bg=card_bg, fg=ui_theme.TEXT).pack(anchor="w")
        tk.Label(
            tb,
            text=(
                "· 工作台数据来自本地任务数据库（data/tasks.db），关闭程序后记录不丢失，重启自动恢复未完成任务。\n"
                "· “等待处理”包含待处理与待人工确认的影片；“失败”包含失败与未匹配影片。\n"
                "· 只有唯一可靠匹配才会自动刮削，多候选/无法确定的影片进入“失败任务”页由人工补刮。\n"
                "· 原视频文件永远不会被改名或删除；仅整理成功后移动到输出目录，移动失败会保留/还原源文件。"
            ),
            justify="left", font=(ui_theme.FONT, 10), bg=card_bg, fg=ui_theme.MUTED, wraplength=1100,
        ).pack(anchor="w", pady=(4, 0))
        tk.Label(tb, textvariable=self.var_dash_recovery, font=(ui_theme.FONT, 10),
                 bg=card_bg, fg=ui_theme.MUTED).pack(anchor="w", pady=(4, 0))

    def _card_bg(self) -> str:
        try:
            return ttk.Style(self).lookup("TFrame", "background") or "#f0f0f0"
        except tk.TclError:
            return "#f0f0f0"

    def _refresh_dashboard(self) -> None:
        now = time.monotonic()
        st = self._dashboard_stats_cache
        if st is None or not self._batch_running or (now - self._last_dashboard_stats >= 0.5):
            st = self.store.stats()
            self._dashboard_stats_cache = st
            self._last_dashboard_stats = now
        self.var_dash["total"].set(str(st["total"]))
        self.var_dash["waiting"].set(str(st["waiting"]))
        self.var_dash["processing"].set(str(st["processing"]))
        self.var_dash["success"].set(str(st["success"]))
        self.var_dash["failed"].set(str(st["failed_total"]))
        self.var_dash["today"].set(str(st["today_success"]))
        if self._batch_running and self._progress_total:
            pct = self._progress_done * 100.0 / max(1, self._progress_total)
            self.dash_bar["value"] = min(100.0, pct)
            stage = (" ｜ 当前：%s" % self._current_stage) if self._current_stage else ""
            self.var_dash_progress.set("正在处理 %d / %d%s" % (self._progress_done, self._progress_total, stage))
        elif self._last_summary is not None:
            s = self._last_summary
            self.dash_bar["value"] = 100.0 if (s.get("total") and s.get("done", 0) >= s.get("total", 0)) else (
                (s.get("done", 0) * 100.0 / max(1, s.get("total", 1))))
            self.var_dash_progress.set(
                "上次批量：%d / %d ｜ 成功 %d，未匹配 %d，待确认 %d，失败 %d，跳过 %d%s" % (
                    s.get("done", 0), s.get("total", 0), s.get("success", 0), s.get("unmatched", 0),
                    s.get("confirm", 0), s.get("failed", 0), s.get("skipped", 0),
                    "（已停止）" if s.get("stopped") else "",
                )
            )
        else:
            self.dash_bar["value"] = 0
            self.var_dash_progress.set("当前无任务")
        try:
            summary = getattr(self, "_recovery_summary", {}) or {}
            batches = summary.get("batches") or []
            if batches:
                self.var_dash_recovery.set("启动恢复：处理 %d 个未完成批次（%s）" % (
                    len(batches), "、".join(sorted({str(b.get("new_status", "")) for b in batches}))))
            else:
                self.var_dash_recovery.set("启动恢复：无异常批次")
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 批量刮削
    def _build_batch_tab(self) -> None:
        tab = self.tab_batch
        path_frame = ttk.LabelFrame(tab, text="路径摘要（在“设置”页修改源目录 / 排除目录 / 输出目录）", padding=(8, 4))
        path_frame.pack(fill="x")
        path_frame.columnconfigure(1, weight=1)
        ttk.Label(path_frame, text="扫描目录：").grid(row=0, column=0, sticky="nw")
        ttk.Label(path_frame, textvariable=self.var_scan_summary, wraplength=760, justify="left").grid(
            row=0, column=1, sticky="w", columnspan=2)
        ttk.Label(path_frame, text="输出目录：").grid(row=1, column=0, sticky="nw", pady=(2, 0))
        ttk.Label(path_frame, textvariable=self.var_out_summary, wraplength=760, justify="left").grid(
            row=1, column=1, sticky="w", columnspan=2, pady=(2, 0))
        ttk.Button(path_frame, text="修改路径设置…", command=lambda: self.notebook.select(self.tab_settings)).grid(
            row=0, column=2, rowspan=2, sticky="e", padx=(8, 0))

        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(6, 4))
        self.btn_start = ttk.Button(bar, text="开始扫描并自动整理", command=self.start_batch)
        self.btn_start.pack(side="left")
        self.btn_stop = ttk.Button(bar, text="停止", command=self.stop_batch, state="disabled")
        self.btn_stop.pack(side="left", padx=6)
        self.btn_pause = ttk.Button(bar, text="暂停", command=self.toggle_pause_batch, state="disabled")
        self.btn_pause.pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="刷新列表", command=self.refresh_all).pack(side="left", padx=6)
        self.btn_clear_tasks = ttk.Button(bar, text="清空列表", command=self.clear_task_list)
        self.btn_clear_tasks.pack(side="left", padx=(0, 6))
        ttk.Label(
            bar,
            text="扫描 → 识别 → 搜索 → 刮削 → 整理（可暂停 / 继续）",
            foreground="#6E6E73",
        ).pack(side="left", padx=(10, 0))

        self.progress = ttk.Progressbar(tab, mode="determinate", maximum=100)
        self.progress.pack(fill="x")
        ttk.Label(tab, textvariable=self.var_stats).pack(anchor="w", pady=(4, 6))

        body = ttk.PanedWindow(tab, orient="horizontal")
        body.pack(fill="both", expand=True)
        left = ttk.LabelFrame(body, text="任务列表（全部任务 / 历史记录；选中“待确认”任务可在右侧人工确认）", padding=4)
        right = ttk.LabelFrame(body, text="候选匹配（人工选择后确认，不会自动选中第一条）", padding=4)
        body.add(left, weight=3)
        body.add(right, weight=4)

        self.task_tree = ttk.Treeview(
            left, columns=("file", "code", "title", "stage", "result"), show="headings", selectmode="browse",
        )
        for col, text, width, stretch in (
            ("file", "文件名", 210, True),
            ("code", "番号", 80, False),
            ("title", "影片名称", 150, True),
            ("stage", "当前阶段", 90, False),
            ("result", "处理结果", 250, True),
        ):
            self.task_tree.heading(col, text=text)
            self.task_tree.column(col, width=width, stretch=stretch,
                                  anchor="center" if col in ("code", "stage") else "w")
        task_scroll = ttk.Scrollbar(left, orient="vertical", command=self.task_tree.yview)
        self.task_tree.configure(yscrollcommand=task_scroll.set)
        self.task_tree.pack(side="left", fill="both", expand=True)
        task_scroll.pack(side="right", fill="y")
        self.task_tree.bind("<<TreeviewSelect>>", self._on_task_select)
        for color in set(STATUS_COLORS.values()):
            self.task_tree.tag_configure(color, foreground=color)

        cand_wrap = ttk.Frame(right)
        cand_wrap.pack(side="top", fill="both", expand=True)
        self.cand_tree = ttk.Treeview(
            cand_wrap, columns=("title", "year", "kind", "sub", "source", "score", "conflict"),
            show="headings", selectmode="browse", height=8,
        )
        for col, text, width, stretch in (
            ("title", "标题", 230, True),
            ("year", "年份", 56, False),
            ("kind", "类型", 54, False),
            ("sub", "副标题 / 别名", 150, True),
            ("source", "来源", 70, False),
            ("score", "评分", 56, False),
            ("conflict", "冲突 / 状态", 110, False),
        ):
            self.cand_tree.heading(col, text=text)
            self.cand_tree.column(col, width=width, stretch=stretch,
                                  anchor="center" if col in ("year", "kind", "source", "score") else "w")
        cand_scroll = ttk.Scrollbar(cand_wrap, orient="vertical", command=self.cand_tree.yview)
        self.cand_tree.configure(yscrollcommand=cand_scroll.set)
        self.cand_tree.pack(side="left", fill="both", expand=True)
        cand_scroll.pack(side="right", fill="y")
        self.cand_tree.bind("<<TreeviewSelect>>", self._on_cand_select)
        self.cand_tree.bind("<Double-1>", lambda _e: self._open_selected(self.cand_tree, self._cand_items))

        bottom = ttk.Frame(right)
        bottom.pack(fill="x", pady=(8, 0))
        box = tk.Frame(bottom, width=150, height=210, bg="#f2f2f2", highlightbackground="#d0d0d0", highlightthickness=1)
        box.pack(side="left", padx=(0, 10))
        box.pack_propagate(False)
        self.lbl_cover2 = tk.Label(box, text="封面预览", bg="#f2f2f2", fg="#888",
                                   cursor="hand2")
        self.lbl_cover2.pack(expand=True)
        self.lbl_cover2.bind("<Button-1>", lambda _e: self._open_poster_crop_dialog("batch"))

        side = ttk.Frame(bottom)
        side.pack(side="left", fill="both", expand=True)
        ttk.Label(side, textvariable=self.var_info2, wraplength=400, justify="left").pack(anchor="w", fill="x")
        page_row = ttk.Frame(side)
        page_row.pack(fill="x", pady=(6, 0))
        ttk.Button(page_row, text="打开详情页", command=lambda: self._open_selected(self.cand_tree, self._cand_items)).pack(
            side="left", expand=True, fill="x")
        self.btn_nfo_preview = ttk.Button(page_row, text="NFO 预览", command=self.show_nfo_preview)
        self.btn_nfo_preview.pack(side="left", expand=True, fill="x", padx=(6, 0))
        self.btn_nfo_edit = ttk.Button(page_row, text="编辑 NFO", command=self.open_manual_nfo_editor)
        self.btn_nfo_edit.pack(side="left", expand=True, fill="x", padx=(6, 0))
        loc_row = ttk.Frame(side)
        loc_row.pack(fill="x", pady=(4, 0))
        self.btn_open_detail_dir = ttk.Button(loc_row, text="打开文件所在目录",
                                              command=self.open_selected_source_dir, state="disabled")
        self.btn_open_detail_dir.pack(fill="x")
        self.btn_field_sources = ttk.Button(loc_row, text="字段来源与冲突（只读）",
                                            command=self.show_field_sources, state="disabled")
        self.btn_field_sources.pack(fill="x", pady=(4, 0))
        self.btn_confirm = ttk.Button(side, text="确认刮削并整理", command=self.confirm_batch_scrape, state="disabled")
        self.btn_confirm.pack(fill="x", pady=(4, 0))
        self.btn_skip = ttk.Button(side, text="跳过此影片", command=self.skip_task, state="disabled")
        self.btn_skip.pack(fill="x", pady=(4, 0))

    # ------------------------------------------------------------------ 演员管理
    def _build_actors_tab(self) -> None:
        tab = self.tab_actors
        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Button(bar, text="刷新", command=self.refresh_actors).pack(side="left")
        ttk.Button(bar, text="打开演员目录", command=self.open_actor_dir).pack(side="left", padx=6)
        ttk.Button(bar, text="打开所选影片目录", command=self.open_actor_movie_dir).pack(side="left", padx=6)
        ttk.Button(bar, text="演员别名映射…", command=self.open_actor_alias_dialog).pack(side="left", padx=6)
        self.lbl_actor_rule = ttk.Label(
            tab,
            text="规则：按刮削数据中演员原始顺序取第一位作为演员目录；只建一个目录，不复制影片；可用别名映射统一目录名。",
            foreground="#666", justify="left", wraplength=1040,
        )
        self.lbl_actor_rule.pack(anchor="w", pady=(0, 6))

        def _resize_actor_rule(event) -> None:
            try:
                wrap = max(300, int(event.width) - 4)
                if wrap == self._actor_rule_wrap:
                    return
                self._actor_rule_wrap = wrap
                self.lbl_actor_rule.configure(wraplength=wrap)
            except tk.TclError:
                pass
        self._actor_rule_wrap = -1
        tab.bind("<Configure>", _resize_actor_rule, add="+")

        body = ttk.PanedWindow(tab, orient="horizontal")
        body.pack(fill="both", expand=True)
        left = ttk.LabelFrame(body, text="演员（来自已成功整理的影片）", padding=4)
        right = ttk.LabelFrame(body, text="该演员的影片", padding=4)
        body.add(left, weight=2)
        body.add(right, weight=5)

        self.actor_tree = ttk.Treeview(left, columns=("actor", "count", "updated"), show="headings", selectmode="browse")
        for col, text, width, stretch in (("actor", "演员", 150, True), ("count", "影片数", 60, False), ("updated", "最近更新", 140, False)):
            self.actor_tree.heading(col, text=text)
            self.actor_tree.column(col, width=width, stretch=stretch, anchor="center" if col == "count" else "w")
        actor_scroll = ttk.Scrollbar(left, orient="vertical", command=self.actor_tree.yview)
        self.actor_tree.configure(yscrollcommand=actor_scroll.set)
        self.actor_tree.pack(side="left", fill="both", expand=True)
        actor_scroll.pack(side="right", fill="y")
        self.actor_tree.bind("<<TreeviewSelect>>", self._on_actor_select)

        self.actor_movie_tree = ttk.Treeview(
            right, columns=("title", "code", "output", "updated"), show="headings", selectmode="browse",
        )
        for col, text, width, stretch in (
            ("title", "影片标题", 200, True), ("code", "番号", 80, False),
            ("output", "输出路径", 420, True), ("updated", "整理时间", 140, False),
        ):
            self.actor_movie_tree.heading(col, text=text)
            self.actor_movie_tree.column(col, width=width, stretch=stretch, anchor="center" if col == "code" else "w")
        movie_scroll = ttk.Scrollbar(right, orient="vertical", command=self.actor_movie_tree.yview)
        self.actor_movie_tree.configure(yscrollcommand=movie_scroll.set)
        self.actor_movie_tree.pack(side="left", fill="both", expand=True)
        movie_scroll.pack(side="right", fill="y")
        self.actor_movie_tree.bind("<Double-1>", lambda _e: self.open_actor_movie_dir())
        ttk.Label(tab, textvariable=self.var_actor_info).pack(anchor="w", pady=(6, 0))

    def set_actor_alias(self, raw: str, alias: str) -> None:
        """保存一条演员别名映射：原始演员名 -> 标准目录名。"""
        src = str(raw or "").strip()
        dst = str(alias or "").strip()
        if not src or not dst:
            raise ValueError("原始演员名和标准目录名都不能为空")
        self.app_config.actor_aliases[src] = dst
        self._save_config()
        self._log("已保存演员别名映射：%s → %s（仅影响之后整理的影片）" % (src, dst))

    def remove_actor_alias(self, raw: str) -> None:
        src = str(raw or "").strip()
        if src in self.app_config.actor_aliases:
            del self.app_config.actor_aliases[src]
            self._save_config()
            self._log("已删除演员别名映射：%s" % src)

    def open_actor_alias_dialog(self) -> None:
        try:
            ActorAliasDialog(self)
        except tk.TclError as exc:
            messagebox.showwarning("提示", "无法打开演员别名窗口：%s" % exc)

    # ------------------------------------------------------------------ 失败任务
    def _build_failures_tab(self) -> None:
        tab = self.tab_failures
        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Button(bar, text="刷新", command=self.refresh_failures).pack(side="left")
        self.btn_retry_selected = ttk.Button(bar, text="自动重试选中", command=self.retry_selected_failures)
        self.btn_retry_selected.pack(side="left", padx=6)
        self.btn_manual_retry = ttk.Button(bar, text="补刮 / 选择候选…", command=lambda: self.open_retry_dialog("search"))
        self.btn_manual_retry.pack(side="left", padx=6)
        self.btn_manual_nfo = ttk.Button(bar, text="编辑元数据 / NFO…", command=self.open_manual_nfo_for_failure)
        self.btn_manual_nfo.pack(side="left", padx=6)
        self.btn_url_retry = ttk.Button(bar, text="按网址刮削…", command=lambda: self.open_retry_dialog("url"))
        self.btn_url_retry.pack(side="left", padx=6)
        self.btn_open_src = ttk.Button(bar, text="打开原文件目录", command=self.open_failure_source_dir)
        self.btn_open_src.pack(side="left", padx=6)
        self.btn_error_detail = ttk.Button(bar, text="查看错误详情", command=self.show_failure_detail)
        self.btn_error_detail.pack(side="left", padx=6)

        bar2 = ttk.Frame(tab)
        bar2.pack(fill="x", pady=(0, 4))
        ttk.Label(bar2, text="按失败原因筛选：").pack(side="left")
        self.var_fail_filter = tk.StringVar(value="全部")
        self.fail_filter_box = ttk.Combobox(
            bar2, textvariable=self.var_fail_filter, state="readonly", width=32, values=["全部"],
        )
        self.fail_filter_box.pack(side="left", padx=(0, 8))
        self.fail_filter_box.bind("<<ComboboxSelected>>", self._on_fail_filter_change)
        self.btn_retry_network = ttk.Button(bar2, text="全部重试网络类失败", command=self.retry_network_failures)
        self.btn_retry_network.pack(side="left", padx=(0, 6))
        self.btn_export_csv = ttk.Button(bar2, text="导出 CSV…", command=self.export_failures_csv)
        self.btn_export_csv.pack(side="left")
        self.btn_clear_failures = ttk.Button(
            bar2, text="清空失败列表", command=self.clear_failure_list)
        self.btn_clear_failures.pack(side="left", padx=(8, 0))

        ttk.Label(
            tab,
            text="失败/待确认影片严格保留在原目录，不移动、不复制、不删除。双击某行打开补刮窗口；按住 Ctrl/Shift 可多选后批量重试；右键可复制错误详情、打开原目录或清除选中失败任务。"
                 "清空失败列表只删除任务记录（清空前自动备份），不删除任何视频、NFO、图片或文件夹；清除后不再显示在任务中心与批量刮削任务列表。",
            foreground="#666", wraplength=1180, justify="left",
        ).pack(anchor="w", pady=(0, 4))

        cols = ("file", "path", "code", "reason", "time", "status", "provider")
        wrap = ttk.Frame(tab)
        wrap.pack(fill="both", expand=True)
        self.fail_tree = ttk.Treeview(wrap, columns=cols, show="headings", selectmode="extended")
        for col, text, width, stretch in (
            ("file", "原始视频文件名", 200, True),
            ("path", "原始文件路径", 300, True),
            ("code", "识别番号", 80, False),
            ("reason", "失败原因", 140, False),
            ("time", "失败时间", 140, False),
            ("status", "当前状态", 80, False),
            ("provider", "最近数据源", 90, False),
        ):
            self.fail_tree.heading(col, text=text)
            self.fail_tree.column(col, width=width, stretch=stretch,
                                  anchor="center" if col in ("code", "status", "provider") else "w")
        fscroll = ttk.Scrollbar(wrap, orient="vertical", command=self.fail_tree.yview)
        self.fail_tree.configure(yscrollcommand=fscroll.set)
        self.fail_tree.pack(side="left", fill="both", expand=True)
        fscroll.pack(side="right", fill="y")
        self.fail_tree.bind("<Double-1>", self._on_fail_double_click)
        self.fail_tree.bind("<<TreeviewSelect>>", lambda _e: self._update_action_state())
        self.fail_tree.bind("<Button-3>", self._on_fail_context_menu)
        for color in set(STATUS_COLORS.values()):
            self.fail_tree.tag_configure(color, foreground=color)

        self.fail_menu = tk.Menu(self, tearoff=0)
        self.fail_menu.add_command(label="补刮 / 选择候选…", command=lambda: self.open_retry_dialog("search"))
        self.fail_menu.add_command(label="手动编辑元数据 / 编辑 NFO…", command=self.open_manual_nfo_for_failure)
        self.fail_menu.add_command(label="按网址刮削…", command=lambda: self.open_retry_dialog("url"))
        self.fail_menu.add_separator()
        self.fail_menu.add_command(label="自动重试选中", command=self.retry_selected_failures)
        self.fail_menu.add_separator()
        self.fail_menu.add_command(label="清除选中失败任务…", command=self.clear_selected_failures)
        self.fail_menu.add_separator()
        self.fail_menu.add_command(label="打开原文件目录", command=self.open_failure_source_dir)
        self.fail_menu.add_command(label="查看错误详情", command=self.show_failure_detail)
        self.fail_menu.add_command(label="复制错误详情", command=self.copy_failure_detail)

        ttk.Label(tab, textvariable=self.var_fail_info).pack(anchor="w", pady=(6, 0))

    # ------------------------------------------------------------------ 手动搜索（单条刮削，保留 v0.2.0 能力）
    def _build_search_tab(self) -> None:
        top = ttk.Frame(self.tab_search)
        top.pack(fill="x", pady=(0, 6))
        ttk.Label(top, text="关键词").pack(side="left")
        entry = ttk.Entry(top, textvariable=self.var_query, width=44)
        entry.pack(side="left", padx=6)
        entry.bind("<Return>", lambda _e: self.do_search1())
        self.btn_search1 = ttk.Button(top, text="搜索", command=self.do_search1)
        self.btn_search1.pack(side="left")
        ttk.Label(
            top,
            text="手动搜索：按标题前缀写入指定目录（不移动原视频）；批量整理请使用“批量刮削”页。结果不会自动选中第一条。",
            foreground="#666",
        ).pack(side="left", padx=10)

        body = ttk.PanedWindow(self.tab_search, orient="horizontal")
        body.pack(fill="both", expand=True)
        left = ttk.Frame(body)
        right = ttk.Frame(body, padding=(8, 0, 0, 0))
        body.add(left, weight=4)
        body.add(right, weight=1)

        columns = ("title", "year", "kind", "sub", "url")
        self.tree1 = ttk.Treeview(left, columns=columns, show="headings", selectmode="browse")
        for col, text, width, stretch in (
            ("title", "标题", 240, True), ("year", "年份", 60, False), ("kind", "类型", 60, False),
            ("sub", "副标题 / 别名", 170, True), ("url", "详情页", 220, True),
        ):
            self.tree1.heading(col, text=text)
            self.tree1.column(col, width=width, stretch=stretch, anchor="center" if col in ("year", "kind") else "w")
        scroll1 = ttk.Scrollbar(left, orient="vertical", command=self.tree1.yview)
        self.tree1.configure(yscrollcommand=scroll1.set)
        self.tree1.pack(side="left", fill="both", expand=True)
        scroll1.pack(side="right", fill="y")
        self.tree1.bind("<<TreeviewSelect>>", self._on_tree1_select)
        self.tree1.bind("<Double-1>", lambda _e: self._open_selected(self.tree1, self._tab1_results))

        box = tk.Frame(right, width=240, height=330, bg="#f2f2f2", highlightbackground="#d0d0d0", highlightthickness=1)
        box.pack(pady=(0, 6))
        box.pack_propagate(False)
        self.lbl_cover1 = tk.Label(box, text="封面预览", bg="#f2f2f2", fg="#888",
                                   cursor="hand2")
        self.lbl_cover1.pack(expand=True)
        self.lbl_cover1.bind("<Button-1>", lambda _e: self._open_poster_crop_dialog("tab1"))

        ttk.Label(right, textvariable=self.var_info1, wraplength=270, justify="left").pack(anchor="w", fill="x")
        self.btn_detail1 = ttk.Button(right, text="打开详情页", command=lambda: self._open_selected(self.tree1, self._tab1_results))
        self.btn_detail1.pack(fill="x", pady=(10, 0))
        self.btn_scrape1 = ttk.Button(right, text="刮削选中结果…", command=self.scrape_tab1)
        self.btn_scrape1.pack(fill="x", pady=(6, 0))

    # ------------------------------------------------------------------ 数据源管理
    def _build_providers_tab(self) -> None:
        tab = self.tab_providers
        top = ttk.Frame(tab)
        top.pack(fill="x", pady=(0, 6))
        ttk.Label(top, text="默认数据源").pack(side="left")
        self.provider_box = ttk.Combobox(
            top, textvariable=self.var_provider, state="readonly", width=18,
            values=[name for _, name in self._provider_choices],
        )
        self.provider_box.pack(side="left", padx=6)
        self.provider_box.bind("<<ComboboxSelected>>", self._on_provider_changed)
        ttk.Label(top, text="切换后保存到配置文件，用于后续批量刮削与补刮的默认数据源；任务库按数据源记录 provider。",
                  foreground="#666").pack(side="left", padx=(10, 0))

        btns = ttk.Frame(tab)
        btns.pack(fill="x", pady=(0, 4))
        ttk.Button(btns, text="刷新数据源", command=self.refresh_provider_plugins).pack(side="left")
        ttk.Button(btns, text="打开插件目录", command=self.open_provider_plugin_dir).pack(side="left", padx=(6, 0))
        ttk.Button(btns, text="导入数据源文件…", command=self.import_provider_plugin).pack(side="left", padx=(6, 0))
        self.btn_test_provider = ttk.Button(btns, text="检查数据源连接", command=self.test_providers)
        self.btn_test_provider.pack(side="left", padx=(6, 0))
        self.lbl_plugin_dir = ttk.Label(
            tab,
            text="插件目录：%s（把数据源 .py 文件放进去，点击“刷新数据源”即可生效，无需重新打包）" % plugin_dir(),
            foreground="#666", justify="left", wraplength=1040,
        )
        self.lbl_plugin_dir.pack(anchor="w", pady=(0, 8))

        def _resize_plugin_hint(event) -> None:
            try:
                wrap = max(300, int(event.width) - 20)
                if wrap == self._plugin_hint_wrap:
                    return
                self._plugin_hint_wrap = wrap
                self.lbl_plugin_dir.configure(wraplength=wrap)
            except tk.TclError:
                pass
        self._plugin_hint_wrap = -1
        tab.bind("<Configure>", _resize_plugin_hint, add="+")
        self.prov_tree = ttk.Treeview(
            tab, columns=("key", "name", "url", "origin", "desc", "caps", "health"),
            show="headings", height=6,
        )
        for col, text, width, stretch in (
            ("key", "标识", 80, False), ("name", "名称", 110, False),
            ("url", "按网址刮削", 80, False), ("origin", "来源", 160, False),
            ("desc", "说明", 360, True), ("caps", "能力", 170, False),
            ("health", "最近健康状态", 130, False),
        ):
            self.prov_tree.heading(col, text=text)
            self.prov_tree.column(col, width=width, stretch=stretch,
                                  anchor="center" if col in ("key", "url", "health") else "w")
        self.prov_tree.pack(fill="x")
        ttk.Label(tab, textvariable=self.var_provider_health, foreground="#555").pack(anchor="w", pady=(4, 0))

        opt_box = ttk.LabelFrame(tab, text="数据源参数（当前默认数据源；保存到 config.json 的 provider_options）", padding=(10, 6))
        opt_box.pack(fill="x", pady=(10, 0))
        self.opt_inner = ttk.Frame(opt_box)
        self.opt_inner.pack(fill="x")
        opt_btns = ttk.Frame(opt_box)
        opt_btns.pack(fill="x", pady=(6, 0))
        ttk.Button(opt_btns, text="保存数据源参数", command=self.save_provider_options).pack(side="left")
        self.var_opt_hint = tk.StringVar(
            value="插件可用 options_schema 声明参数（text/password/textarea/number/bool/choice），此处自动生成表单；保存后传给 Provider 的 self.options。"
        )
        ttk.Label(opt_btns, textvariable=self.var_opt_hint, foreground="#666").pack(side="left", padx=(10, 0))

        err_frame = ttk.LabelFrame(tab, text="插件加载错误（不影响内置数据源使用）", padding=(10, 6))
        err_frame.pack(fill="x", pady=(10, 0))
        self.prov_errors_text = tk.Text(err_frame, height=4, wrap="word", relief="flat",
                                        background=self.cget("background"), foreground="#b00020")
        self.prov_errors_text.pack(fill="x")

        note = ttk.LabelFrame(tab, text="扩展说明（数据源即插即用）", padding=(10, 8))
        note.pack(fill="x", pady=(10, 0))
        ttk.Label(
            note,
            text=(
                "· 本软件只是框架：核心引擎、NFO、图片与整理移动均不包含任何站点逻辑，数据源通过 BaseProvider 接口接入。\n"
                "· 增加新数据源：复制插件目录里的 _数据源模板.py，改名为 xxx.py 后放进 %s，\n"
                "  重启程序或点击“刷新数据源”，新数据源会自动出现在“默认数据源”下拉框与失败任务补刮窗口中。\n"
                "· 每个插件实现 search / fetch_metadata / download_image 三个方法；如需“按网址刮削”，再实现 parse_url "
                "并设置 supports_direct_url = True。\n"
                "· 插件文件名以 _ 开头会被忽略；单文件加载失败只会在上方列出错误，不会影响其他数据源。\n"
                "· 当前内置数据源：豆瓣电影（支持 movie.douban.com/subject/… 与 m.douban.com/movie/subject/… 详情页）。"
            ) % plugin_dir(),
            justify="left", foreground="#555", wraplength=1150,
        ).pack(anchor="w")

        self._populate_provider_tab()
        self._build_provider_options_form()

    def _build_provider_options_form(self) -> None:
        """按当前默认数据源的 options_schema 生成参数表单。"""
        frame = getattr(self, "opt_inner", None)
        if frame is None:
            return
        for child in frame.winfo_children():
            child.destroy()
        self._option_vars = {}
        key = self.current_provider_key()
        self._options_provider_key = key
        try:
            cls = get_provider_class(key)
        except Exception as exc:  # noqa: BLE001
            ttk.Label(frame, text="数据源不可用：%s" % exc, foreground="#777").pack(anchor="w")
            return
        schema = normalize_options_schema(getattr(cls, "options_schema", []))
        if not schema:
            ttk.Label(frame, text="当前数据源（%s）没有可配置参数。" % key, foreground="#666").pack(anchor="w")
            return
        saved = dict(self.app_config.provider_options.get(key, {}) or {})
        for row, item in enumerate(schema):
            name = item["name"]
            kind = item["type"]
            value = saved.get(name, item.get("default"))
            ttk.Label(frame, text=item["label"] + "：").grid(row=row * 2, column=0, sticky="w", pady=(2, 0), padx=(0, 8))
            if kind == "bool":
                var: Any = tk.BooleanVar(value=bool(value))
                ttk.Checkbutton(frame, variable=var).grid(row=row * 2, column=1, sticky="w")
                self._option_vars[name] = ("bool", var)
            elif kind == "choice":
                choices = item.get("choices") or []
                current = "" if value is None else str(value)
                if current not in choices:
                    current = choices[0] if choices else current
                var = tk.StringVar(value=current)
                ttk.Combobox(frame, textvariable=var, state="readonly", values=choices, width=28).grid(
                    row=row * 2, column=1, sticky="w")
                self._option_vars[name] = ("choice", var)
            elif kind == "textarea":
                txt = tk.Text(frame, height=3, width=60, wrap="word")
                txt.insert("1.0", "" if value is None else str(value))
                txt.grid(row=row * 2, column=1, sticky="w")
                self._option_vars[name] = ("textarea", txt)
            elif kind == "number":
                var = tk.StringVar(value="" if value in (None, "") else str(value))
                ttk.Entry(frame, textvariable=var, width=16).grid(row=row * 2, column=1, sticky="w")
                self._option_vars[name] = ("number", var)
            elif kind == "password":
                var = tk.StringVar(value="" if value is None else str(value))
                ttk.Entry(frame, textvariable=var, width=40, show="*").grid(row=row * 2, column=1, sticky="w")
                self._option_vars[name] = ("password", var)
                if name == "cookie" and key in BROWSER_COOKIE_DOMAINS:
                    ttk.Button(frame, text="从浏览器读取", command=self.import_browser_cookies).grid(
                        row=row * 2, column=2, sticky="w", padx=(8, 0)
                    )
            else:
                var = tk.StringVar(value="" if value is None else str(value))
                ttk.Entry(frame, textvariable=var, width=40).grid(row=row * 2, column=1, sticky="w")
                self._option_vars[name] = ("text", var)
            if item.get("help"):
                ttk.Label(frame, text=item["help"], foreground="#777").grid(
                    row=row * 2 + 1, column=1, sticky="w")

    def _collect_provider_options(self) -> None:
        """把当前表单内容写回 app_config.provider_options（不落盘）。"""
        key = getattr(self, "_options_provider_key", "")
        option_vars = getattr(self, "_option_vars", None)
        if not key or not option_vars:
            return
        values: Dict[str, Any] = {}
        for name, (kind, obj) in option_vars.items():
            try:
                if kind == "bool":
                    val: Any = bool(obj.get())
                elif kind == "textarea":
                    val = obj.get("1.0", "end").strip()
                elif kind == "number":
                    raw = str(obj.get()).strip()
                    if raw == "":
                        val = ""
                    else:
                        try:
                            val = int(raw)
                        except ValueError:
                            try:
                                val = float(raw)
                            except ValueError:
                                val = raw
                elif kind == "password":
                    val = str(obj.get())
                else:
                    val = str(obj.get()).strip()
            except tk.TclError:
                continue
            values[name] = val
        self.app_config.provider_options[key] = values

    def save_provider_options(self) -> None:
        if self._busy:
            messagebox.showinfo("提示", "当前有任务在运行，请等待结束后再保存数据源参数。")
            return
        self._collect_provider_options()
        self._save_config()
        key = self._options_provider_key or self.current_provider_key()
        self._log("已保存数据源参数（%s）：%s" % (key, list(self.app_config.provider_options.get(key, {}).keys()) or "无"))
        self.var_status.set("数据源参数已保存")

    def import_browser_cookies(self) -> None:
        """从本机 Edge/Chrome 读取当前数据源所需 Cookie，并自动匹配 User-Agent。"""
        key = getattr(self, "_options_provider_key", "")
        domain = BROWSER_COOKIE_DOMAINS.get(key)
        if not domain:
            return
        try:
            bundle = load_browser_cookies(domain)
        except Exception as exc:  # noqa: BLE001
            self.var_opt_hint.set("从浏览器读取 Cookie 失败：%s" % exc)
            messagebox.showwarning("从浏览器读取 Cookie", str(exc))
            return

        option_vars = getattr(self, "_option_vars", {})
        if "cookie" in option_vars:
            option_vars["cookie"][1].set(bundle.cookie_header)
        if "user_agent" in option_vars:
            option_vars["user_agent"][1].set(bundle.user_agent)
        self._collect_provider_options()

        key_names = "、".join(bundle.names)
        detail = (
            "已从 %s（%s）读取 %d 个 Cookie（%s），并自动匹配 User-Agent。"
            % (bundle.browser, bundle.profile, bundle.count, key_names)
        )
        if self._busy:
            self.var_opt_hint.set(detail + " 任务运行中，请结束后点击“保存数据源参数”。")
            messagebox.showinfo("从浏览器读取 Cookie", detail + " 请任务结束后点击“保存数据源参数”。")
            return
        self._save_config()
        self.var_opt_hint.set(detail + " 参数已保存，可直接重试刮削。")
        self._log("已从浏览器导入 Cookie（%s / %s / %s）" % (bundle.browser, bundle.profile, key))
        self.var_status.set("浏览器 Cookie 已导入并保存")

    def _populate_provider_tab(self) -> None:
        """按当前注册表刷新数据源列表、能力、健康状态与插件加载错误。"""
        for iid in self.prov_tree.get_children():
            self.prov_tree.delete(iid)
        caps_map: Dict[str, Any] = {}
        try:
            caps_map = {str(i.get("key")): i for i in provider_infos()}
        except Exception:  # noqa: BLE001
            caps_map = {}
        health_map: Dict[str, Any] = {}
        try:
            health_map = self.store.provider_health() if self.store is not None else {}
        except Exception:  # noqa: BLE001
            health_map = {}
        for key, name in provider_choices():
            try:
                cls = get_provider_class(key)
            except Exception:  # noqa: BLE001
                continue
            src = provider_source(key)
            origin = "内置" if src.get("origin") == "builtin" else "插件：%s" % Path(src.get("path", "")).name
            caps = (caps_map.get(key) or {}).get("capabilities") or {}
            bits = []
            if caps:
                bits.append("按网址" if caps.get("direct_url") else "仅搜索")
                roles = caps.get("image_roles") or []
                if roles:
                    bits.append("图:" + "/".join(str(x) for x in roles))
                if caps.get("auth_required"):
                    bits.append("密钥:" + ("已配" if caps.get("configured") else "未配"))
            health = health_map.get(key) or {}
            h_text = str(health.get("status") or "未检查")
            if h_text == "error" and health.get("consecutive_failures"):
                h_text += "×%s" % health.get("consecutive_failures")
            self.prov_tree.insert(
                "", "end",
                values=(key, name, "支持" if getattr(cls, "supports_direct_url", False) else "不支持",
                        origin, getattr(cls, "description", ""), "；".join(bits) or "-", h_text),
            )
        report = last_report()
        lines = ["%s → %s" % (err.file, err.detail) for err in report.errors]
        self.prov_errors_text.configure(state="normal")
        self.prov_errors_text.delete("1.0", "end")
        self.prov_errors_text.insert("1.0", "\n".join(lines) if lines else "无")
        self.prov_errors_text.configure(state="disabled")

    def _refresh_provider_choices(self) -> None:
        """重新读取注册表，更新主窗口与所有打开中的补刮对话框的数据源下拉框。"""
        self._collect_provider_options()
        prev_key = self.current_provider_key()
        self._provider_choices = provider_choices()
        self._display_to_key = {name: key for key, name in self._provider_choices}
        self._key_to_display = {key: name for key, name in self._provider_choices}
        names = [name for _, name in self._provider_choices]
        self.provider_box.configure(values=names)
        if prev_key in self._key_to_display:
            target = prev_key
        elif self.app_config.provider in self._key_to_display:
            target = self.app_config.provider
        elif self._provider_choices:
            target = self._provider_choices[0][0]
        else:
            target = DEFAULT_PROVIDER
        self.var_provider.set(self._key_to_display.get(target, target))
        if target != self.app_config.provider and self._provider_choices:
            try:
                self._save_config()
            except Exception:  # noqa: BLE001
                pass
        for dlg in list(self._dialogs):
            try:
                dlg.refresh_providers(self._provider_choices)
            except Exception:  # noqa: BLE001
                pass
        self._refresh_multi_priority_list()
        self._build_provider_options_form()

    def refresh_provider_plugins(self) -> None:
        """重新扫描插件目录并刷新界面（不重启即可加载新增/修改/删除的插件）。"""
        if self._busy:
            messagebox.showinfo("提示", "当前有任务在运行，请等待结束后再刷新数据源。")
            return
        report = reload_plugins()
        self._populate_provider_tab()
        self._refresh_provider_choices()
        self._log("数据源已刷新：" + report.summary())
        for err in report.errors:
            self._log("插件加载失败：%s → %s" % (err.file, err.error))
        if not self._provider_choices:
            messagebox.showwarning("提示", "刷新后没有任何可用数据源，请检查插件文件。")

    def open_provider_plugin_dir(self) -> None:
        ensure_plugin_dir()
        open_in_explorer(plugin_dir())

    def import_provider_plugin(self) -> None:
        if self._busy:
            messagebox.showinfo("提示", "当前有任务在运行，请等待结束后再导入数据源文件。")
            return
        path = filedialog.askopenfilename(
            title="选择数据源插件文件（.py）",
            filetypes=[("Python 数据源文件", "*.py"), ("所有文件", "*.*")],
        )
        if not path:
            return
        dst = Path(plugin_dir()) / Path(path).name
        if dst.exists() and str(Path(path).resolve()) != str(dst.resolve()):
            if not messagebox.askyesno("覆盖确认", "插件目录中已存在同名文件：\n%s\n\n是否覆盖？" % dst.name):
                return
        try:
            target = import_plugin_file(path)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("导入失败", str(exc))
            return
        self._log("已导入数据源插件：%s" % target)
        self.refresh_provider_plugins()

    # ------------------------------------------------------------------ 设置
    # ------------------------------------------------------------------ 图片中心（v0.9.5）
    def _build_images_tab(self) -> None:
        tab = self.tab_images
        bar = ttk.Frame(tab)
        bar.pack(fill="x")
        ttk.Label(bar, text="Work ID：").pack(side="left")
        self.var_img_work = tk.StringVar(value="")
        ttk.Entry(bar, textvariable=self.var_img_work, width=26).pack(side="left", padx=(4, 6))
        ttk.Button(bar, text="加载图片候选", command=self.load_image_candidates).pack(side="left")
        self.btn_img_download = ttk.Button(bar, text="下载/校验选中", command=self.download_selected_image)
        self.btn_img_download.pack(side="left", padx=6)
        self.btn_img_select = ttk.Button(bar, text="选中", command=self.select_images_selected)
        self.btn_img_select.pack(side="left", padx=(0, 6))
        self.btn_img_replace = ttk.Button(bar, text="替换", command=self.replace_selected_image)
        self.btn_img_replace.pack(side="left", padx=(0, 6))
        self.btn_img_lock = ttk.Button(bar, text="锁定/解锁", command=self.toggle_lock_image)
        self.btn_img_lock.pack(side="left", padx=(0, 6))
        self.btn_img_retry = ttk.Button(bar, text="独立重试", command=self.retry_selected_image)
        self.btn_img_retry.pack(side="left")
        ttk.Label(tab, textvariable=self.var_img_info, foreground="#555", wraplength=1100,
                  justify="left").pack(anchor="w", pady=(6, 4))
        wrap = ttk.Frame(tab)
        wrap.pack(fill="both", expand=True)
        cols = ("asset_id", "role", "provider", "status", "size", "locked", "selected", "source_url")
        self.img_tree = ttk.Treeview(wrap, columns=cols, show="headings", selectmode="browse", height=14)
        for col, text, width in zip(cols, ("资产ID", "角色", "来源", "状态", "尺寸", "锁定", "选中", "URL"),
                                    (180, 60, 70, 80, 90, 50, 50, 460)):
            self.img_tree.heading(col, text=text)
            self.img_tree.column(col, width=width, anchor="w", stretch=(col == "source_url"))
        ys = ttk.Scrollbar(wrap, orient="vertical", command=self.img_tree.yview)
        self.img_tree.configure(yscrollcommand=ys.set)
        self.img_tree.pack(side="left", fill="both", expand=True)
        ys.pack(side="right", fill="y")
        self._img_assets: Dict[str, Any] = {}

    def _reload_image_tree(self) -> None:
        work_id = self.var_img_work.get().strip()
        try:
            from .image_assets import ImageManager
            assets = ImageManager(self.store).list_assets(work_id or None)
        except Exception as exc:  # noqa: BLE001
            self.var_img_info.set("加载图片候选失败：%s" % exc)
            return
        self._img_assets = {a.asset_id: a for a in assets}
        if hasattr(self, "img_tree"):
            try:
                for iid in self.img_tree.get_children():
                    self.img_tree.delete(iid)
                for a in assets:
                    self.img_tree.insert("", "end", iid=a.asset_id, values=(
                        a.asset_id, a.role, a.provider, a.status,
                        "%dx%d" % (a.width, a.height) if a.width else "-",
                        "是" if a.locked else "", "是" if a.selected else "", a.source_url))
            except tk.TclError:
                pass
        if assets:
            self.var_img_info.set("共 %d 个图片资产（%s）" % (
                len(assets), "、".join(sorted({a.status for a in assets}))))
        elif work_id:
            self.var_img_info.set("该 Work 暂无图片候选（可先在刮削/合并后收集，或人工添加）。")

    def load_image_candidates(self) -> None:
        self._reload_image_tree()

    def _selected_img_asset_id(self) -> str:
        if not hasattr(self, "img_tree"):
            return ""
        try:
            sel = self.img_tree.selection()
        except tk.TclError:
            sel = ()
        return str(sel[0]) if sel else ""

    def _image_asset_job(self, action: str) -> None:
        aid = self._selected_img_asset_id()
        if not aid:
            self.var_img_info.set("请先在图片中心选择一条资产。")
            return
        work_id = self.var_img_work.get().strip()
        if action in ("download", "retry"):
            try:
                provider = self.make_worker_provider()
            except Exception as exc:  # noqa: BLE001
                self.var_img_info.set("创建数据源失败：%s" % exc)
                return
            self.var_img_info.set("正在下载/校验图片（后台线程）：%s" % aid[:12])
            self._log("图片中心：开始下载/校验资产 %s" % aid[:12])

            def worker() -> None:
                try:
                    from .image_assets import ImageManager
                    mgr = ImageManager(self.store)
                    asset = mgr.retry_asset(aid, provider) if action == "retry" else mgr.download_and_validate(aid, provider)
                    self.q.put(("image_assets_done", {
                        "ok": bool(asset and asset.status == "validated"),
                        "asset_id": aid, "status": asset.status if asset else "missing",
                        "error": (asset.error if asset else ""), "work_id": work_id,
                    }))
                except Exception as exc:  # noqa: BLE001
                    self.q.put(("image_assets_done", {"ok": False, "asset_id": aid,
                                                      "status": "error", "error": str(exc),
                                                      "work_id": work_id}))

            threading.Thread(target=worker, daemon=True).start()
            return
        try:
            from .image_assets import ImageManager
            mgr = ImageManager(self.store)
            asset = mgr.get(aid)
            if asset is None:
                self.var_img_info.set("资产不存在：%s" % aid[:12])
                return
            if action == "select":
                mgr.select(aid)
                self.var_img_info.set("已选中资产 %s（%s）" % (aid[:12], asset.role))
            elif action == "replace":
                mgr.replace(asset.work_id, asset.role, aid)
                self.var_img_info.set("已替换并锁定 %s 的 %s 图片" % (asset.work_id, asset.role))
            elif action == "lock":
                mgr.lock(aid, not asset.locked)
                self.var_img_info.set("资产 %s 已%s" % (aid[:12], "解锁" if asset.locked else "锁定"))
            self.var_img_work.set(asset.work_id)
        except Exception as exc:  # noqa: BLE001
            self.var_img_info.set("操作失败：%s" % exc)
        self._reload_image_tree()

    def download_selected_image(self) -> None:
        self._image_asset_job("download")

    def retry_selected_image(self) -> None:
        self._image_asset_job("retry")

    def select_images_selected(self) -> None:
        self._image_asset_job("select")

    def replace_selected_image(self) -> None:
        self._image_asset_job("replace")

    def toggle_lock_image(self) -> None:
        self._image_asset_job("lock")

    def _handle_image_assets_done(self, payload: Dict[str, Any]) -> None:
        if payload.get("ok"):
            self._log("图片中心：资产 %s 校验通过" % str(payload.get("asset_id", ""))[:12])
        else:
            self._log("图片中心：资产 %s 失败（%s）：%s" % (
                str(payload.get("asset_id", ""))[:12], payload.get("status"),
                payload.get("error") or ""))
        if payload.get("work_id"):
            self.var_img_work.set(str(payload.get("work_id")))
        self._reload_image_tree()

    # ------------------------------------------------------------------ 媒体库管理（v0.9.5）
    def _build_library_tab(self) -> None:
        tab = self.tab_library
        bar = ttk.Frame(tab)
        bar.pack(fill="x")
        self.btn_lib_scan = ttk.Button(bar, text="增量扫描（只读）", command=self.run_library_scan)
        self.btn_lib_scan.pack(side="left")
        self.btn_lib_dup = ttk.Button(bar, text="重复文件报告（只读）", command=self.run_duplicate_report)
        self.btn_lib_dup.pack(side="left", padx=6)
        self.btn_lib_versions = ttk.Button(bar, text="同作品多版本", command=self.show_work_versions)
        self.btn_lib_versions.pack(side="left", padx=(0, 6))
        self.btn_lib_undo = ttk.Button(bar, text="批次撤销预览/执行…", command=self.preview_undo_latest_batch)
        self.btn_lib_undo.pack(side="left")
        ttk.Label(tab, textvariable=self.var_library_info, foreground="#555",
                  wraplength=1100, justify="left").pack(anchor="w", pady=(6, 4))
        wrap = ttk.Frame(tab)
        wrap.pack(fill="both", expand=True)
        self.library_text = tk.Text(wrap, height=14, wrap="word", state="disabled", font=("Consolas", 9))
        ys = ttk.Scrollbar(wrap, orient="vertical", command=self.library_text.yview)
        self.library_text.configure(yscrollcommand=ys.set)
        self.library_text.pack(side="left", fill="both", expand=True)
        ys.pack(side="right", fill="y")

    def _set_library_text(self, text: str) -> None:
        try:
            self.library_text.configure(state="normal")
            self.library_text.delete("1.0", "end")
            self.library_text.insert("1.0", text)
            self.library_text.configure(state="disabled")
        except tk.TclError:
            pass

    def run_library_scan(self) -> None:
        sources = list(self._source_dirs)
        excludes = list(self._exclude_dirs)
        out_dir = self.var_output.get().strip()
        recursive = bool(self.var_recursive.get())
        self.var_library_info.set("正在只读增量扫描（后台线程）…")

        def worker() -> None:
            try:
                from .media_library import scan_incremental
                report = scan_incremental(self.store, sources, excludes, out_dir,
                                          recursive=recursive)
                self.q.put(("library_scan_done", report.to_dict()))
            except Exception as exc:  # noqa: BLE001
                self.q.put(("library_scan_done", {"error": str(exc)}))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_library_scan_done(self, payload: Dict[str, Any]) -> None:
        if payload.get("error"):
            self.var_library_info.set("扫描失败：%s" % payload.get("error"))
            return
        c = payload.get("counts", {})
        self.var_library_info.set("增量扫描完成：新 %d，变化 %d，待处理 %d，未变 %d，缺失 %d" % (
            c.get("new", 0), c.get("changed", 0), c.get("pending", 0),
            c.get("unchanged", 0), c.get("missing", 0)))
        lines = ["增量扫描报告（只读，不删除任何文件）", ""]
        for key, label in (("new", "新文件"), ("changed", "文件变化"), ("pending", "待处理"),
                           ("unchanged", "已完成未变化"), ("missing_files", "已登记但缺失")):
            items = payload.get(key) or []
            lines.append("%s（%d）：" % (label, len(items)))
            lines.extend("  " + str(x) for x in items[:200])
            if len(items) > 200:
                lines.append("  …（其余 %d 项省略）" % (len(items) - 200))
            lines.append("")
        self._set_library_text("\n".join(lines))
        self._log("媒体库管理：%s" % self.var_library_info.get())

    def run_duplicate_report(self) -> None:
        root = self._source_dirs[0] if self._source_dirs else self.var_output.get().strip()
        if not root:
            self.var_library_info.set("请先设置源目录或输出目录，再生成只读重复报告。")
            return
        self.var_library_info.set("正在生成只读重复报告（后台线程，不删除文件）…")

        def worker() -> None:
            try:
                from .duplicates import build_duplicate_report
                report = build_duplicate_report(self.store, root=root)
                self.q.put(("library_report_done", report))
            except Exception as exc:  # noqa: BLE001
                self.q.put(("library_report_done", {"error": str(exc)}))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_library_report_done(self, payload: Dict[str, Any]) -> None:
        if payload.get("error"):
            self.var_library_info.set("重复报告失败：%s" % payload.get("error"))
            return
        dups = payload.get("exact_duplicates") or []
        versions = payload.get("work_versions") or {}
        self.var_library_info.set("只读报告：扫描 %d 个视频，完全重复 %d 组，同作品多版本 %d 个 Work（未删除任何文件）" % (
            payload.get("scanned", 0), len(dups), len(versions)))
        lines = ["重复文件与多版本报告（只读，不删除任何文件）", "",
                 "扫描视频数：%d" % payload.get("scanned", 0), ""]
        lines.append("完全重复文件组（%d）：" % len(dups))
        for i, group in enumerate(dups, 1):
            lines.append("  组 %d：" % i)
            lines.extend("    " + str(p) for p in group)
        lines.append("")
        lines.append("同作品多版本（%d）：" % len(versions))
        for wid, rows in versions.items():
            lines.append("  Work %s：" % wid)
            for r in rows:
                lines.append("    %s（%s，%sx%s，%s）" % (
                    r.get("path"), r.get("role"), r.get("width") or "?",
                    r.get("height") or "?", r.get("video_codec") or "-"))
        self._set_library_text("\n".join(lines))
        self._log("媒体库管理：%s" % self.var_library_info.get())

    def show_work_versions(self) -> None:
        try:
            from .duplicates import build_duplicate_report
            report = build_duplicate_report(self.store)
        except Exception as exc:  # noqa: BLE001
            self.var_library_info.set("读取同作品多版本失败：%s" % exc)
            return
        versions = report.get("work_versions") or {}
        self.var_library_info.set("同作品多版本：%d 个 Work" % len(versions))
        lines = ["同作品多版本（只读）", ""]
        for wid, rows in versions.items():
            lines.append("Work %s：" % wid)
            for r in rows:
                lines.append("  %s（%s，%sx%s，%s，%s）" % (
                    r.get("path"), r.get("role"), r.get("width") or "?",
                    r.get("height") or "?", r.get("video_codec") or "-", r.get("container") or "-"))
            lines.append("")
        self._set_library_text("\n".join(lines) or "暂无同作品多文件/多版本记录。")

    def preview_undo_latest_batch(self) -> None:
        """先只读预览最近 finished 批次，确认后才执行撤销（不提供跳过校验的强制模式）。"""
        try:
            from .operations import OperationJournal, undo_batch
            batches = [b for b in OperationJournal(self.store).list_batches(30)
                       if str(b.get("status") or "") == "finished"]
            if not batches:
                self.var_library_info.set("没有可撤销的已完成批次（status=finished）。")
                return
            batch_id = str(batches[0]["batch_id"])
            preview = undo_batch(self.store, batch_id, dry_run=True)
            blocked = preview.get("blocked") or []
            ready = preview.get("ready") or []
            self.var_library_info.set("批次 %s 预览：可撤销 %d，被阻止 %d" % (
                batch_id[:12], len(ready), len(blocked)))
            lines = ["批次撤销预览（只读）：%s" % batch_id, "",
                     "可撤销任务（%d）：" % len(ready)]
            for r in ready:
                lines.append("  %s → %s" % (r.get("dst"), r.get("src")))
            lines.append("")
            lines.append("被阻止任务（%d）：" % len(blocked))
            for b in blocked:
                lines.append("  %s" % b.get("dst"))
                for reason in b.get("reasons") or []:
                    lines.append("    - %s" % reason)
            self._set_library_text("\n".join(lines))
            if not ready or blocked:
                self._log("批次撤销预览：%s" % self.var_library_info.get())
                return
            if not messagebox.askyesno("确认撤销批次", "预览显示 %d 个任务全部通过校验。\n是否执行撤销（视频移回源位置并清理本批次资源）？" % len(ready)):
                return
            result = undo_batch(self.store, batch_id, only_ready=False)
            self.var_library_info.set("批次撤销结果：成功 %d，失败 %d%s" % (
                len(result.get("undone") or []), len(result.get("failed") or []),
                ("，错误：" + result.get("error", "")) if result.get("error") else ""))
            self._log("批次撤销：%s" % self.var_library_info.get())
            self.refresh_all()
        except Exception as exc:  # noqa: BLE001
            self.var_library_info.set("批次撤销失败：%s" % exc)

    # ------------------------------------------------------------------ 设置
    def _select_settings_category(self, key: str) -> None:
        """切换设置分类，只控制页面可见性并回到顶部。"""
        pages = getattr(self, "_settings_pages", {})
        page = pages.get(key)
        if page is None:
            return
        for other in pages.values():
            if other is not page:
                other.pack_forget()
        page.pack(fill="both", expand=True)
        try:
            self.settings_scroller.canvas.yview_moveto(0.0)
            self.settings_scroller.canvas.configure(scrollregion=(0, 0, 1, 1))
            self.update_idletasks()
        except (tk.TclError, AttributeError):
            pass

    def _build_settings_tab(self) -> None:
        outer = tk.Frame(self.tab_settings, bg=ui_theme.PAGE_BG, highlightthickness=0, bd=0)
        outer.pack(fill="both", expand=True)

        bottom = ttk.Frame(outer, style="Chrome.TFrame", padding=(20, 10))
        bottom.pack(side="bottom", fill="x")
        ttk.Label(
            bottom, text="设置保存在当前配置方案中 · 任务数据库：data\\tasks.db",
            style="Muted.TLabel",
        ).pack(side="left")
        self.btn_save_settings = ttk.Button(
            bottom, text="保存设置", command=self.save_settings, style="Primary.TButton")
        self.btn_save_settings.pack(side="right")

        header = tk.Frame(outer, bg=ui_theme.PAGE_BG)
        header.pack(fill="x", padx=22, pady=(16, 10))
        tk.Label(header, text="设置", bg=ui_theme.PAGE_BG, fg=ui_theme.TEXT,
                 font=(ui_theme.FONT, 20, "bold")).pack(anchor="w")
        tk.Label(header, text="集中管理 ScraperCraft 的目录、翻译和整理规则",
                 bg=ui_theme.PAGE_BG, fg=ui_theme.MUTED,
                 font=(ui_theme.FONT, 10)).pack(anchor="w", pady=(2, 0))

        body = tk.Frame(outer, bg=ui_theme.PAGE_BG)
        body.pack(fill="both", expand=True, padx=22, pady=(0, 12))
        nav_card = ui_theme.RoundedCard(
            body, bg=ui_theme.SURFACE, radius=12, padx=8, pady=10,
            outer_bg=ui_theme.PAGE_BG, border=ui_theme.CARD_BORDER)
        nav_card.configure(width=218)
        nav_card.pack_propagate(False)
        nav_card.pack(side="left", fill="y")
        self.settings_nav = ui_theme.SettingsNavigation(
            nav_card.body, command=self._select_settings_category)
        self.settings_nav.pack(fill="both", expand=True)

        content = tk.Frame(body, bg=ui_theme.PAGE_BG)
        content.pack(side="left", fill="both", expand=True, padx=(16, 0))
        self.settings_scroller = ui_theme.ScrollableFrame(content, bg=ui_theme.PAGE_BG)
        self.settings_scroller.pack(fill="both", expand=True)
        self._settings_pages: Dict[str, tk.Frame] = {}

        categories = (
            ("library", "资料库与扫描", "扫描目录、输出位置与跳过规则", "\uE8B7"),
            ("translation", "翻译与模型", "翻译引擎、模型、API 与验证", "\uE8D4"),
            ("nfo", "NFO 与命名", "NFO 内容过滤、视频命名与源目录清理", "\uE8A5"),
            ("poster", "Poster 与水印", "海报裁切、分辨率角标与关键词水印", "\uEB9F"),
            ("network", "网络与缓存", "代理、请求节奏、Cookie 与本地缓存", "\uE774"),
            ("multi", "多数据源", "并行搜索、字段合并、匹配评分与优先级", "\uE8FD"),
            ("emby", "Emby 与备份", "Emby 联动、数据库备份与恢复", "\uE80F"),
        )
        for key, title, subtitle, glyph in categories:
            self.settings_nav.add_item(key, title, glyph)
            page = tk.Frame(self.settings_scroller.body, bg=ui_theme.PAGE_BG)
            self._settings_pages[key] = page
            tk.Label(page, text=title, bg=ui_theme.PAGE_BG, fg=ui_theme.TEXT,
                     font=(ui_theme.FONT, 15, "bold")).pack(anchor="w", pady=(2, 0))
            tk.Label(page, text=subtitle, bg=ui_theme.PAGE_BG, fg=ui_theme.MUTED,
                     font=(ui_theme.FONT, 10)).pack(anchor="w", pady=(2, 12))

        def make_card(parent, title):
            card = ui_theme.RoundedCard(
                parent, bg=ui_theme.SURFACE, radius=12, padx=17, pady=14,
                outer_bg=ui_theme.PAGE_BG, border=ui_theme.CARD_BORDER)
            card.pack(fill="x", pady=(0, 12))
            tk.Label(card.body, text=title, bg=ui_theme.SURFACE, fg=ui_theme.TEXT,
                     font=(ui_theme.FONT, 11, "bold"), justify="left",
                     wraplength=520).pack(anchor="w", pady=(0, 10))
            frame = ttk.Frame(card.body, style="Surface.TFrame")
            frame.pack(fill="both", expand=True)
            return frame

        def check_row(parent, text, variable, description=""):
            frame = ttk.Frame(parent, style="Surface.TFrame")
            ui_theme.FluentCheckbutton(frame, text=text, variable=variable,
                            style="Surface.TCheckbutton").pack(anchor="w")
            if description:
                tk.Label(frame, text=description, bg=ui_theme.SURFACE, fg=ui_theme.MUTED,
                         font=(ui_theme.FONT, 9), justify="left", wraplength=500).pack(
                             anchor="w", padx=(23, 0), pady=(0, 2))
            return frame

        self.settings_nav.select("library")

        tab = self._settings_pages["translation"]
        tr_frame = make_card(
            tab, "翻译服务（默认关闭；API 引擎不翻译演员名、番号与文件名）")
        tr_frame.columnconfigure(1, weight=1)
        tr_frame.columnconfigure(3, weight=1)
        ui_theme.FluentCheckbutton(tr_frame, text="启用内容翻译", variable=self.var_tr_enabled,
                        style="Surface.TCheckbutton").grid(
            row=0, column=0, columnspan=4, sticky="w", pady=(0, 4))
        ttk.Label(tr_frame, text="翻译引擎").grid(row=1, column=0, sticky="e", pady=5)
        self.cmb_tr_engine = ttk.Combobox(
            tr_frame, textvariable=self.var_tr_engine, state="readonly",
            values=(TR_ENGINE_LOCAL, TR_ENGINE_LLM, TR_ENGINE_API), width=18)
        self.cmb_tr_engine.grid(row=1, column=1, sticky="ew", padx=(8, 18), pady=5)
        self.cmb_tr_engine.bind("<<ComboboxSelected>>", self._on_tr_engine_changed)
        ttk.Label(tr_frame, text="目标语言").grid(row=1, column=2, sticky="e", pady=5)
        self.cmb_tr_target = ttk.Combobox(
            tr_frame, textvariable=self.var_tr_target, state="readonly",
            values=("zh-CN", "zh-TW", "ja", "en"), width=10)
        self.cmb_tr_target.grid(row=1, column=3, sticky="ew", padx=(8, 0), pady=5)

        ttk.Label(tr_frame, text="翻译字段（离线 / LLM）").grid(
            row=2, column=0, sticky="e", pady=5)
        field_wrap = ttk.Frame(tr_frame, style="Surface.TFrame")
        field_wrap.grid(row=2, column=1, columnspan=3, sticky="w", padx=(8, 0), pady=5)
        for field_name in TRANSLATION_FIELDS:
            ui_theme.FluentCheckbutton(
                field_wrap, text=TR_FIELD_LABELS[field_name],
                variable=self.var_tr_fields[field_name],
                command=(self._on_tr_plot_field_toggled if field_name == "plot" else None),
                style="Surface.TCheckbutton").pack(side="left", padx=(0, 12))

        ttk.Label(tr_frame, text="提示词（仅 LLM）").grid(row=3, column=0, sticky="ne", pady=5)
        self.txt_tr_prompt = tk.Text(tr_frame, height=3, width=36, wrap="word",
                                     font=(ui_theme.FONT, 10))
        ui_theme.style_text(self.txt_tr_prompt)
        self.txt_tr_prompt.insert("1.0", self.var_tr_prompt.get())
        self.txt_tr_prompt.grid(row=3, column=1, columnspan=3, sticky="ew", padx=(8, 0), pady=5)

        ttk.Label(tr_frame, text="API 地址").grid(row=4, column=0, sticky="e", pady=5)
        ttk.Entry(tr_frame, textvariable=self.var_tr_api_url, width=12).grid(
            row=4, column=1, sticky="ew", padx=(8, 18), pady=5)
        ttk.Label(tr_frame, text="API Key").grid(row=4, column=2, sticky="e", pady=5)
        ttk.Entry(tr_frame, textvariable=self.var_tr_api_key, width=12, show="*").grid(
            row=4, column=3, sticky="ew", padx=(8, 0), pady=5)

        ttk.Label(tr_frame, text="模型名（LLM）").grid(row=5, column=0, sticky="e", pady=5)
        ttk.Entry(tr_frame, textvariable=self.var_tr_model, width=12).grid(
            row=5, column=1, sticky="ew", padx=(8, 18), pady=5)
        ttk.Label(tr_frame, text="源语言（API）").grid(row=5, column=2, sticky="e", pady=5)
        self.cmb_tr_source_lang = ttk.Combobox(
            tr_frame, textvariable=self.var_tr_source_lang, state="readonly",
            values=tuple(k for k, _ in TR_SOURCE_LANG_OPTIONS), width=12)
        self.cmb_tr_source_lang.grid(row=5, column=3, sticky="ew", padx=(8, 0), pady=5)

        ttk.Label(tr_frame, text="翻译范围（API）").grid(row=6, column=0, sticky="e", pady=5)
        self.cmb_tr_scope = ttk.Combobox(
            tr_frame, textvariable=self.var_tr_scope, state="readonly",
            values=tuple(k for k, _ in TR_SCOPE_OPTIONS), width=12)
        self.cmb_tr_scope.grid(row=6, column=1, sticky="ew", padx=(8, 18), pady=5)
        self.cmb_tr_scope.bind("<<ComboboxSelected>>", self._on_tr_scope_changed)
        ttk.Label(tr_frame, text="API 超时（秒）").grid(row=6, column=2, sticky="e", pady=5)
        ttk.Entry(tr_frame, textvariable=self.var_tr_timeout, width=12).grid(
            row=6, column=3, sticky="ew", padx=(8, 0), pady=5)

        api_wrap = ttk.Frame(tr_frame, style="Surface.TFrame")
        api_wrap.grid(row=7, column=0, columnspan=4, sticky="w", pady=(6, 2))
        ui_theme.FluentCheckbutton(api_wrap, text="日本 JAV 翻译", variable=self.var_tr_jav,
                        style="Surface.TCheckbutton").pack(side="left")
        ui_theme.FluentCheckbutton(api_wrap, text="欧美成人影片翻译", variable=self.var_tr_western,
                        style="Surface.TCheckbutton").pack(side="left", padx=(16, 0))
        ui_theme.FluentCheckbutton(api_wrap, text="强制重新翻译", variable=self.var_tr_force,
                        style="Surface.TCheckbutton").pack(side="left", padx=(16, 0))

        tr_actions = ttk.Frame(tr_frame, style="Surface.TFrame")
        tr_actions.grid(row=8, column=0, columnspan=4, sticky="ew", pady=(8, 4))
        self.btn_tr_download = ttk.Button(tr_actions, text="下载离线翻译模型", command=self.download_translation_model)
        self.btn_tr_download.pack(side="left")
        ttk.Button(tr_actions, text="验证元数据翻译", command=self.verify_translation).pack(side="left", padx=(8, 0))
        ttk.Label(tr_frame, textvariable=self.var_tr_status, foreground=ui_theme.MUTED,
                  wraplength=520, justify="left").grid(
            row=9, column=0, columnspan=4, sticky="w", pady=(0, 3))
        ttk.Label(
            tr_frame,
            text="本地翻译 API：译文写入独立字段（title_cn / overview_cn），原始标题与简介保留；"
                 "演员名、别名、番号、片商原样保留；失败自动回退原文，不阻塞刮削。离线 / LLM 引擎行为不变。\n"
                 "「翻译范围（API）」与上方「简介」字段联动：勾选「简介」= 标题和简介（勾选即翻译简介）；"
                 "取消「简介」= 仅翻译标题。",
            foreground=ui_theme.MUTED, wraplength=520, justify="left",
        ).grid(row=10, column=0, columnspan=4, sticky="w", pady=(4, 0))
        ttk.Label(
            tr_frame,
            text="API 地址默认 %s；API Key 仅保存到本机 config.json" % DEFAULT_TRANSLATOR_API_URL,
            foreground=ui_theme.MUTED, wraplength=520, justify="left",
        ).grid(row=11, column=0, columnspan=4, sticky="w", pady=(3, 0))

        tab = self._settings_pages["library"]
        lib_frame = make_card(tab, "资料库与扫描路径")
        lib_frame.columnconfigure(1, weight=1)

        ttk.Label(lib_frame, text="待扫描源目录（可添加多个）").grid(row=0, column=0, sticky="nw", pady=(0, 2))
        src_wrap = ttk.Frame(lib_frame)
        src_wrap.grid(row=0, column=1, sticky="ew", pady=(0, 6))
        self.lb_sources = tk.Listbox(src_wrap, height=4, selectmode="extended")
        ui_theme.style_listbox(self.lb_sources)
        src_scroll = ttk.Scrollbar(src_wrap, orient="vertical", command=self.lb_sources.yview)
        self.lb_sources.configure(yscrollcommand=src_scroll.set)
        self.lb_sources.pack(side="left", fill="both", expand=True)
        src_scroll.pack(side="right", fill="y")
        src_btns = ttk.Frame(lib_frame)
        src_btns.grid(row=0, column=2, sticky="nw", padx=(8, 0))
        ttk.Button(src_btns, text="添加目录…", command=self.add_source_dir).pack(fill="x")
        ttk.Button(src_btns, text="移除选中", command=self.remove_source_dir).pack(fill="x", pady=(4, 0))

        ttk.Label(lib_frame, text="排除目录（不扫描）").grid(row=1, column=0, sticky="nw", pady=(4, 2))
        ex_wrap = ttk.Frame(lib_frame)
        ex_wrap.grid(row=1, column=1, sticky="ew", pady=(4, 6))
        self.lb_excludes = tk.Listbox(ex_wrap, height=3, selectmode="extended")
        ui_theme.style_listbox(self.lb_excludes)
        ex_scroll = ttk.Scrollbar(ex_wrap, orient="vertical", command=self.lb_excludes.yview)
        self.lb_excludes.configure(yscrollcommand=ex_scroll.set)
        self.lb_excludes.pack(side="left", fill="both", expand=True)
        ex_scroll.pack(side="right", fill="y")
        ex_btns = ttk.Frame(lib_frame)
        ex_btns.grid(row=1, column=2, sticky="nw", padx=(8, 0))
        ttk.Button(ex_btns, text="添加目录…", command=self.add_exclude_dir).pack(fill="x")
        ttk.Button(ex_btns, text="移除选中", command=self.remove_exclude_dir).pack(fill="x", pady=(4, 0))

        ttk.Label(lib_frame, text="Emby 整理输出目录").grid(row=2, column=0, sticky="w", pady=(6, 2))
        out_wrap = ttk.Frame(lib_frame)
        out_wrap.grid(row=2, column=1, sticky="ew", pady=(6, 2))
        out_wrap.columnconfigure(0, weight=1)
        self.ent_output = ttk.Entry(out_wrap, textvariable=self.var_output, width=12)
        self.ent_output.grid(row=0, column=0, sticky="ew")
        ttk.Button(out_wrap, text="浏览…", command=self.choose_output_dir).grid(row=0, column=1, padx=(6, 0))

        check_row(lib_frame, "递归扫描子目录", self.var_recursive).grid(
            row=3, column=1, sticky="w", pady=(5, 2))
        check_row(
            lib_frame, "源目录中已有 NFO 时自动跳过", self.var_skip_nfo,
            "取消勾选后仅按任务库判断是否跳过。",
        ).grid(row=4, column=1, sticky="w", pady=2)
        check_row(
            lib_frame, "写入 NFO 时锁定元数据", self.var_lock_nfo,
            "锁定 NFO，防止 Emby 覆盖本地元数据。",
        ).grid(row=5, column=1, sticky="w", pady=2)
        ttk.Label(
            lib_frame,
            text="支持格式：MKV / MP4 / AVI / WMV / MOV / TS / M4V 等。目录结构：<输出目录>\\<第一主演>\\<番号 演员名>\\<番号 + 水印后缀 + movie.nfo + poster.jpg + fanart.jpg + thumb.jpg>。",
            foreground=ui_theme.MUTED, wraplength=520, justify="left",
        ).grid(row=6, column=0, columnspan=3, sticky="w", pady=(4, 0))

        tab = self._settings_pages["nfo"]
        nfo_frame = make_card(tab, "NFO 内容过滤（开启后不写入 movie.nfo；默认关闭）")
        nfo_frame.columnconfigure(1, weight=1)
        check_row(
            nfo_frame, "不写入导演 <director>", self.var_nfo_filter_directors,
            "剧情片 / 影视资料库请保持关闭；开启后 NFO 不写入导演字段。",
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 2))
        check_row(
            nfo_frame, "不写入男演员", self.var_nfo_filter_male_actors,
            "依据数据源返回的性别信息（ThePornDB / JavDB / JavBus 等）排除男性演员；无性别信息者保守保留。",
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(2, 2))
        ttk.Label(nfo_frame, text="补充男演员名单（可选）", width=18, anchor="e").grid(
            row=2, column=0, sticky="e", pady=(2, 0))
        ttk.Entry(nfo_frame, textvariable=self.var_nfo_filter_male_names, width=28).grid(
            row=2, column=1, sticky="ew", pady=(2, 0))
        ttk.Label(
            nfo_frame,
            text="补充名单用逗号 / 分号 / 换行分隔（如 Cash, Mick Blue），用于数据源未提供性别信息或旧片补刮；"
                 "过滤同时作用于 NFO 预览、手动编辑 NFO、整理目录命名（不会把男演员当作第一主演）与作品库。\n"
                 "已写入磁盘的旧 movie.nfo 不会自动改写：需重新刮削或手动编辑保存后生效。",
            foreground=ui_theme.MUTED, wraplength=520, justify="left",
        ).grid(row=3, column=0, columnspan=3, sticky="w", pady=(4, 0))

        rename_frame = make_card(tab, "整理命名与源目录清理（重命名默认开启；自动清理默认关闭）")
        rename_frame.columnconfigure(1, weight=1)
        check_row(
            rename_frame, "整理时按番号重命名视频", self.var_rename_by_number,
            "去掉番号前的前缀（如 www.98***.com@），番号后追加水印后缀：破解 -U、中文字幕 -C、LTX -LTX；同时命中为 -U-C-LTX。",
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 2))
        check_row(
            rename_frame, "整理成功后清理源目录中的杂项文件", self.var_source_cleanup,
            "匹配关键词的文件移入程序回收站 data\\auto_deleted\\<时间>\\（可恢复）；默认跳过视频，字幕 / NFO / poster.jpg / fanart.jpg / thumb.jpg 始终跳过。",
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(2, 2))
        check_row(
            rename_frame, "同时清理匹配关键词的视频文件", self.var_source_cleanup_include_videos,
            "默认关闭；开启后命中关键词的视频才移入回收站，当前整理影片、同名字幕与同批次其他待整理影片始终保护。",
        ).grid(row=2, column=0, columnspan=3, sticky="w", padx=(24, 0), pady=(0, 2))
        ttk.Label(rename_frame, text="清理关键词", width=14, anchor="e").grid(
            row=3, column=0, sticky="e", pady=(2, 0))
        ttk.Entry(rename_frame, textvariable=self.var_source_cleanup_keywords, width=28).grid(
            row=3, column=1, sticky="ew", pady=(2, 0))
        ttk.Label(
            rename_frame,
            text="清理关键词用逗号 / 分号 / 换行分隔，文件名包含任一关键词即匹配（不区分大小写）；仅在影片整理成功后扫描该影片所在源目录的顶层文件；"
                 "失败 / 跳过 / 取消的任务不删除也不移动任何源文件；同名字幕随视频重命名（如 ABC-123.zh.ass → ABC-123-U-C.zh.ass）。\n"
                 "开启「同时清理匹配关键词的视频文件」后，只有文件名命中关键词的视频才会移入回收站，未命中关键词的视频不受影响；未开启时视频一律跳过（仅清理广告、文本、种子、网址等杂项）。",
            foreground=ui_theme.MUTED, wraplength=520, justify="left",
        ).grid(row=4, column=0, columnspan=3, sticky="w", pady=(4, 0))

        tab = self._settings_pages["poster"]
        wm_frame = make_card(tab, "Poster 裁切与水印")
        wm_frame.columnconfigure(1, weight=1)

        check_row(
            wm_frame, "自动从海报右侧按 2:3 裁切", self.var_crop_from_fanart,
            "默认关闭并保留原图；开启后生成 poster.jpg，不修改 fanart.jpg。",
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 2))
        check_row(
            wm_frame, "右下角显示分辨率角标", self.var_watermark_resolution,
            "按影片实际分辨率添加 4K / 1080P / 720P / 480P，默认关闭；依赖可选 ffprobe。",
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(2, 2))
        for row_idx, (label_text, var) in enumerate((
            ("LTX 关键词", self.var_wm_ltx_keywords),
            ("破解关键词", self.var_wm_crack_keywords),
            ("中字关键词", self.var_wm_subtitle_keywords),
        ), start=2):
            ttk.Label(wm_frame, text=label_text, width=14, anchor="e").grid(
                row=row_idx, column=0, sticky="e", pady=(2, 0))
            ttk.Entry(wm_frame, textvariable=var, width=28).grid(
                row=row_idx, column=1, sticky="ew", pady=(2, 0))
        ttk.Label(
            wm_frame,
            text="关键词用逗号 / 分号 / 换行分隔，命中文件名则在海报右上角添加对应水印（LTX / 破解 / 中文字幕）；"
                 "与现有文件名标记、同名字幕检测叠加兼容，留空则该组不新增标签。\n"
                 "Poster 默认使用数据源原始海报；自动效果不理想时可在封面预览区点击图片，拖动裁切框并选择比例，"
                 "保存后自动生成最终 Poster（手工裁切优先于自动裁切，水印按最终裁切结果重绘不叠加）。",
            foreground=ui_theme.MUTED, wraplength=520, justify="left",
        ).grid(row=5, column=0, columnspan=3, sticky="w", pady=(4, 0))

        tab = self._settings_pages["network"]
        net_frame = make_card(tab, "网络与数据源设置（所有数据源共用）")
        net_frame.columnconfigure(1, weight=1)
        net_frame.columnconfigure(3, weight=1)
        ttk.Label(net_frame, text="代理（可选）").grid(row=0, column=0, sticky="e", pady=5)
        ttk.Entry(net_frame, textvariable=self.var_proxy).grid(
            row=0, column=1, padx=(8, 18), pady=5, sticky="ew")
        ttk.Label(net_frame, text="请求间隔（秒）").grid(row=0, column=2, sticky="e", pady=5)
        ttk.Entry(net_frame, textvariable=self.var_interval).grid(
            row=0, column=3, padx=(8, 0), pady=5, sticky="ew")
        ttk.Label(net_frame, text="超时（秒）").grid(row=1, column=0, sticky="e", pady=5)
        ttk.Entry(net_frame, textvariable=self.var_timeout).grid(
            row=1, column=1, padx=(8, 18), pady=5, sticky="ew")
        ttk.Label(net_frame, text="Cookie（可选）").grid(row=1, column=2, sticky="e", pady=5)
        ttk.Entry(net_frame, textvariable=self.var_cookie).grid(
            row=1, column=3, padx=(8, 0), pady=5, sticky="ew")
        ttk.Label(
            net_frame,
            text="遇到访问受限 / 验证码时：请稍后再试、调大请求间隔或配置代理 / Cookie；程序不会绕过验证。",
            foreground=ui_theme.MUTED, wraplength=520, justify="left",
        ).grid(row=2, column=0, columnspan=4, sticky="w", pady=(5, 0))

        cache_frame = make_card(tab, "搜索 / 详情缓存（减少重复请求，降低触发网站限流的概率）")
        ui_theme.FluentCheckbutton(cache_frame, text="启用本地缓存（搜索结果与影片详情）",
                        variable=self.var_cache_enabled, style="Surface.TCheckbutton").grid(
                            row=0, column=0, columnspan=4, sticky="w")
        ttk.Label(cache_frame, text="有效期（小时）").grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(cache_frame, textvariable=self.var_cache_ttl, width=8).grid(
            row=1, column=1, padx=(6, 12), pady=(6, 0), sticky="w")
        ttk.Button(cache_frame, text="清空缓存", command=self.clear_result_cache).grid(
            row=1, column=2, sticky="w", pady=(6, 0))
        ttk.Label(cache_frame, textvariable=self.var_cache_info, foreground=ui_theme.MUTED,
                  wraplength=500, justify="left").grid(
            row=2, column=0, columnspan=4, sticky="w", pady=(5, 0))
        ttk.Label(
            cache_frame,
            text="缓存位于 data\\cache：同一片名在扫描、重试、预览时不再重复请求数据源；修改后点击“保存设置”生效。",
            foreground=ui_theme.MUTED, wraplength=520, justify="left",
        ).grid(row=3, column=0, columnspan=4, sticky="w", pady=(4, 0))

        tab = self._settings_pages["multi"]
        multi_frame = make_card(tab, "多数据源与匹配评分（默认关闭，关闭时行为与单源版本一致）")
        multi_frame.columnconfigure(1, weight=1)
        multi_frame.columnconfigure(3, weight=1)
        check_row(
            multi_frame, "启用多源并行搜索、字段级合并与匹配评分", self.var_multi_enabled,
            "未配置密钥的数据源会明确失败并被隔离，不影响其他数据源。",
        ).grid(row=0, column=0, columnspan=4, sticky="w")
        ttk.Label(multi_frame, text="并发上限").grid(row=1, column=0, sticky="e", pady=5)
        ttk.Entry(multi_frame, textvariable=self.var_multi_concurrency).grid(
            row=1, column=1, sticky="ew", padx=(8, 18), pady=5)
        ttk.Label(multi_frame, text="单源超时（秒）").grid(row=1, column=2, sticky="e", pady=5)
        ttk.Entry(multi_frame, textvariable=self.var_multi_timeout).grid(
            row=1, column=3, sticky="ew", padx=(8, 0), pady=5)
        ttk.Label(multi_frame, text="重试次数").grid(row=2, column=0, sticky="e", pady=5)
        ttk.Entry(multi_frame, textvariable=self.var_multi_retries).grid(
            row=2, column=1, sticky="ew", padx=(8, 18), pady=5)
        ttk.Label(multi_frame, text="自动确认阈值").grid(row=2, column=2, sticky="e", pady=5)
        self.ent_match_auto = ttk.Entry(multi_frame, textvariable=self.var_match_auto)
        self.ent_match_auto.grid(row=2, column=3, sticky="ew", padx=(8, 0), pady=5)
        ttk.Label(multi_frame, text="人工确认阈值").grid(row=3, column=0, sticky="e", pady=5)
        self.ent_match_confirm = ttk.Entry(multi_frame, textvariable=self.var_match_confirm)
        self.ent_match_confirm.grid(row=3, column=1, sticky="ew", padx=(8, 18), pady=5)

        ttk.Label(multi_frame, text="评分权重").grid(row=4, column=0, sticky="w", pady=(8, 0))
        weight_wrap = ttk.Frame(multi_frame, style="Surface.TFrame")
        weight_wrap.grid(row=4, column=1, columnspan=3, sticky="w", pady=(8, 0))
        self._weight_widgets: Dict[str, Any] = {}
        for wname, wlabel in (
                ("number", "番号"), ("title", "标题"), ("release_date", "日期"),
                ("actors", "演员"), ("studio", "片商"), ("runtime", "时长")):
            cell = ttk.Frame(weight_wrap, style="Surface.TFrame")
            cell.pack(side="left", padx=(0, 4))
            ttk.Label(cell, text=wlabel).pack(side="left")
            ent = ttk.Entry(cell, textvariable=self.var_match_weights[wname], width=3)
            ent.pack(side="left", padx=(3, 0))
            self._weight_widgets[wname] = ent
        ttk.Label(
            multi_frame,
            text="默认权重 55/15/10/10/5/5，阈值 90/70；番号完全一致视为强身份匹配会自动采用并跨源互补（不要求高权重）；其余情况证据不足或番号冲突进入人工确认。",
            foreground=ui_theme.MUTED, wraplength=520, justify="left",
        ).grid(row=5, column=0, columnspan=4, sticky="w", pady=(4, 0))

        prio_wrap = ttk.Frame(multi_frame, style="Surface.TFrame")
        prio_wrap.grid(row=6, column=0, columnspan=4, sticky="ew", pady=(10, 0))
        prio_wrap.columnconfigure(0, weight=1)
        ttk.Label(prio_wrap, text="参与多源的数据源（勾选启用，顺序为互补优先级）").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 5))
        self.lb_multi_priority = tk.Listbox(prio_wrap, height=4, width=24, exportselection=False)
        ui_theme.style_listbox(self.lb_multi_priority)
        self.lb_multi_priority.grid(row=1, column=0, sticky="ew")
        pbtn = ttk.Frame(prio_wrap, style="Surface.TFrame")
        pbtn.grid(row=1, column=1, sticky="n", padx=(8, 0))
        ttk.Button(pbtn, text="启用/停用", width=10, command=self._toggle_multi_priority).pack(fill="x")
        ttk.Button(pbtn, text="上移", width=10, command=lambda: self._move_multi_priority(-1)).pack(fill="x", pady=(3, 0))
        ttk.Button(pbtn, text="下移", width=10, command=lambda: self._move_multi_priority(1)).pack(fill="x", pady=(3, 0))
        ttk.Label(prio_wrap, text="☑ 参与搜索与字段互补合并（靠前优先，缺字段向后找）；☐ 不请求也不参与合并。",
                  foreground=ui_theme.MUTED, justify="left", wraplength=500).grid(
                      row=2, column=0, columnspan=2, sticky="w", pady=(5, 0))

        tab = self._settings_pages["emby"]
        db_frame = make_card(tab, "数据库备份与恢复（迁移 / 恢复前自动备份）")
        db_actions = ttk.Frame(db_frame, style="Surface.TFrame")
        db_actions.pack(anchor="w")
        self.btn_backup_now = ttk.Button(db_actions, text="立即备份", command=self.backup_database_now)
        self.btn_backup_now.pack(side="left")
        self.btn_restore_backup = ttk.Button(db_actions, text="从备份恢复…", command=self.restore_database_from_backup)
        self.btn_restore_backup.pack(side="left", padx=(8, 0))
        ttk.Label(db_frame, textvariable=self.var_backup_info, foreground=ui_theme.MUTED,
                  wraplength=520, justify="left").pack(anchor="w", pady=(6, 0))

        emby_frame = make_card(tab, "可选 Emby 联动（仅 HTTP API 刷新，不访问 Emby 数据库；默认关闭）")
        emby_frame.columnconfigure(1, weight=1)
        emby_frame.columnconfigure(3, weight=1)
        ui_theme.FluentCheckbutton(emby_frame, text="启用 Emby 联动", variable=self.var_emby_enabled).grid(row=0, column=0, sticky="w")
        ui_theme.FluentCheckbutton(emby_frame, text="整理成功后刷新媒体库", variable=self.var_emby_refresh).grid(row=0, column=1, columnspan=3, sticky="w", padx=(12, 0))
        ttk.Label(emby_frame, text="地址").grid(row=1, column=0, sticky="e", pady=5)
        self.ent_emby_url = ttk.Entry(emby_frame, textvariable=self.var_emby_url)
        self.ent_emby_url.grid(row=1, column=1, sticky="ew", padx=(8, 18), pady=5)
        ttk.Label(emby_frame, text="API Key").grid(row=1, column=2, sticky="e", pady=5)
        self.ent_emby_key = ttk.Entry(emby_frame, textvariable=self.var_emby_key, show="*")
        self.ent_emby_key.grid(row=1, column=3, sticky="ew", padx=(8, 0), pady=5)
        ttk.Label(emby_frame, text="超时（秒）").grid(row=2, column=0, sticky="e", pady=5)
        self.ent_emby_timeout = ttk.Entry(emby_frame, textvariable=self.var_emby_timeout)
        self.ent_emby_timeout.grid(row=2, column=1, sticky="ew", padx=(8, 18), pady=5)
        self.btn_test_emby = ttk.Button(emby_frame, text="测试连接", command=self.test_emby_connection)
        self.btn_test_emby.grid(row=2, column=2, columnspan=2, sticky="w", pady=5)
        ttk.Label(emby_frame, textvariable=self.var_emby_info, foreground=ui_theme.MUTED,
                  wraplength=520, justify="left").grid(
            row=3, column=0, columnspan=4, sticky="w", pady=(4, 0))

    # ------------------------------------------------------------------ 配置读写
    def current_provider_key(self) -> str:
        key = self._display_to_key.get(self.var_provider.get().strip())
        if key:
            return key
        if self._provider_choices:
            return self._provider_choices[0][0]
        return DEFAULT_PROVIDER

    def current_output_dir(self) -> str:
        return self.var_output.get().strip()

    def _sync_config_from_ui(self) -> AppConfig:
        if getattr(self, "_option_vars", None) and getattr(self, "_options_provider_key", "") == self.current_provider_key():
            self._collect_provider_options()
        try:
            interval = float(self.var_interval.get() or DEFAULT_INTERVAL)
        except ValueError:
            interval = DEFAULT_INTERVAL
        try:
            timeout = float(self.var_timeout.get() or DEFAULT_TIMEOUT)
        except ValueError:
            timeout = DEFAULT_TIMEOUT
        cfg = self.app_config if isinstance(self.app_config, AppConfig) else AppConfig()
        cfg.provider = self.current_provider_key()
        cfg.network = NetworkSettings(
            proxy=self.var_proxy.get().strip(), interval=interval,
            timeout=timeout, cookie=self.var_cookie.get().strip(),
        ).normalized()
        cfg.library = LibrarySettings(
            source_dirs=list(self._source_dirs), exclude_dirs=list(self._exclude_dirs),
            output_dir=self.var_output.get().strip(), recursive=bool(self.var_recursive.get()),
            skip_if_nfo=bool(self.var_skip_nfo.get()), lock_nfo=bool(self.var_lock_nfo.get()),
            nfo_filter_directors=bool(self.var_nfo_filter_directors.get()),
            nfo_filter_male_actors=bool(self.var_nfo_filter_male_actors.get()),
            nfo_filter_male_names=nfo_filters.parse_male_names(
                self.var_nfo_filter_male_names.get()),
            poster_auto_crop_right=bool(self.var_crop_from_fanart.get()),
            poster_watermark_ltx_keywords=poster_watermarks.parse_keywords(
                self.var_wm_ltx_keywords.get()),
            poster_watermark_crack_keywords=poster_watermarks.parse_keywords(
                self.var_wm_crack_keywords.get()),
            poster_watermark_subtitle_keywords=poster_watermarks.parse_keywords(
                self.var_wm_subtitle_keywords.get()),
            poster_watermark_resolution=bool(self.var_watermark_resolution.get()),
            organizer_rename_by_number=bool(self.var_rename_by_number.get()),
            source_cleanup_enabled=bool(self.var_source_cleanup.get()),
            source_cleanup_keywords=poster_watermarks.parse_keywords(
                self.var_source_cleanup_keywords.get()),
            source_cleanup_include_videos=bool(
                self.var_source_cleanup_include_videos.get()),
        ).normalized()
        try:
            cache_ttl = int(float(self.var_cache_ttl.get() or 24))
        except (TypeError, ValueError):
            cache_ttl = 24
        cfg.cache = CacheSettings(
            enabled=bool(self.var_cache_enabled.get()), ttl_hours=cache_ttl,
        ).normalized()
        try:
            concurrency = int(float(self.var_multi_concurrency.get() or 3))
        except (TypeError, ValueError):
            concurrency = 3
        try:
            multi_timeout = float(self.var_multi_timeout.get() or 15)
        except (TypeError, ValueError):
            multi_timeout = 15.0
        try:
            multi_retries = int(float(self.var_multi_retries.get() or 2))
        except (TypeError, ValueError):
            multi_retries = 2
        try:
            auto_th = float(self.var_match_auto.get() or 90)
        except (TypeError, ValueError):
            auto_th = 90.0
        try:
            confirm_th = float(self.var_match_confirm.get() or 70)
        except (TypeError, ValueError):
            confirm_th = 70.0
        weights: Dict[str, float] = {}
        for k, default in DEFAULT_MATCH_WEIGHTS.items():
            var = (getattr(self, "var_match_weights", {}) or {}).get(k)
            try:
                weights[k] = float(var.get()) if var is not None else float(default)
            except (TypeError, ValueError):
                weights[k] = float(default)
        known_keys = [k for k, _ in (self._provider_choices or provider_choices())]
        checked = getattr(self, "_multi_checked", None)
        if checked is None:
            checked = set(known_keys)
        priorities = [k for k in getattr(self, "_multi_priority", [])
                      if k in known_keys and k in checked]
        if not priorities:
            # 一个都不勾选时退回当前主数据源，避免“空列表 = 全部源”的歧义
            current = self.current_provider_key()
            priorities = [current] if current in known_keys else known_keys[:1]
        cfg.multi = MultiSourceSettings(
            enabled=bool(self.var_multi_enabled.get()), providers=priorities,
            concurrency=concurrency, timeout=multi_timeout, retries=multi_retries,
            auto_threshold=auto_th, confirm_threshold=confirm_th, weights=weights,
        ).normalized()
        try:
            emby_timeout = float(self.var_emby_timeout.get() or 5)
        except (TypeError, ValueError):
            emby_timeout = 5.0
        if hasattr(self, "var_emby_enabled"):
            cfg.emby = EmbySettings(
                enabled=bool(self.var_emby_enabled.get()), url=self.var_emby_url.get().strip(),
                api_key=self.var_emby_key.get().strip(),
                refresh_on_success=bool(self.var_emby_refresh.get()),
                timeout=emby_timeout,
            ).normalized()
        if hasattr(self, "var_tr_enabled"):
            cfg.translation = self._translation_settings_from_ui()
        self.app_config = cfg
        return cfg

    def _apply_translation_config_to_vars(self, tr_cfg: TranslationSettings) -> None:
        """把翻译配置写入设置页变量（启动初始化 / 切换配置方案后刷新）。"""
        if not hasattr(self, "var_tr_enabled"):
            return
        cfg = tr_cfg.normalized()
        if cfg.scope == "title" and "plot" in cfg.fields:
            # 设置自愈：已勾选「简介」翻译字段但 API 范围为「仅翻译标题」（历史配置常见）时，
            # 以简介字段为准对齐为「标题和简介」，避免勾了简介却始终不翻译简介。
            cfg.scope = "title_overview"
        from . import translator

        self.var_tr_enabled.set(bool(cfg.enabled))
        self.var_tr_engine.set({
            "local": TR_ENGINE_LOCAL, "llm": TR_ENGINE_LLM, "api": TR_ENGINE_API,
        }.get(cfg.engine, TR_ENGINE_LOCAL))
        self.var_tr_target.set(cfg.target_language)
        for field_name, var in self.var_tr_fields.items():
            var.set(field_name in cfg.fields)
        self.var_tr_prompt.set(cfg.prompt)
        if hasattr(self, "txt_tr_prompt"):
            try:
                self.txt_tr_prompt.delete("1.0", "end")
                self.txt_tr_prompt.insert("1.0", cfg.prompt)
            except tk.TclError:
                pass
        self.var_tr_api_url.set(cfg.api_url or (DEFAULT_TRANSLATOR_API_URL if cfg.engine == "api" else ""))
        self.var_tr_api_key.set(cfg.api_key)
        self.var_tr_model.set(cfg.model)
        source_label = {v: k for k, v in TR_SOURCE_LANG_OPTIONS}.get(cfg.source_language, "自动识别 (auto)")
        self.var_tr_source_lang.set(source_label)
        self.var_tr_jav.set(bool(cfg.translate_jav))
        self.var_tr_western.set(bool(cfg.translate_western))
        scope_label = {v: k for k, v in TR_SCOPE_OPTIONS}.get(cfg.scope, "标题和简介")
        self.var_tr_scope.set(scope_label)
        self.var_tr_force.set(bool(cfg.force_retranslate))
        self.var_tr_timeout.set(str(cfg.timeout))
        self.var_tr_status.set(translator.model_status_text(cfg))
        if hasattr(self, "btn_tr_download"):
            self.btn_tr_download.configure(state="disabled" if cfg.engine == "api" else "normal")

    def _on_tr_plot_field_toggled(self) -> None:
        """翻译字段「简介」与 API 翻译范围联动：勾选简介 → 标题和简介；取消 → 仅翻译标题。"""
        var = self.var_tr_fields.get("plot")
        want_plot = bool(var is not None and var.get())
        scope_label = "标题和简介" if want_plot else "仅翻译标题"
        if self.var_tr_scope.get() != scope_label:
            self.var_tr_scope.set(scope_label)

    def _on_tr_scope_changed(self, _event=None) -> None:
        """API 翻译范围与翻译字段「简介」联动，保证两者一致（勾选简介时简介一定被翻译）。"""
        var = self.var_tr_fields.get("plot")
        if var is None:
            return
        want_plot = self.var_tr_scope.get() == "标题和简介"
        if bool(var.get()) != want_plot:
            var.set(want_plot)

    def _on_tr_engine_changed(self, _event=None) -> None:
        """切换翻译引擎时的界面联动：API 引擎补默认地址并禁用离线模型下载。"""
        from . import translator

        engine = {
            TR_ENGINE_LOCAL: "local", TR_ENGINE_LLM: "llm", TR_ENGINE_API: "api",
        }.get(self.var_tr_engine.get(), "local")
        if engine == "api" and not self.var_tr_api_url.get().strip():
            self.var_tr_api_url.set(DEFAULT_TRANSLATOR_API_URL)
        if hasattr(self, "btn_tr_download"):
            self.btn_tr_download.configure(state="disabled" if engine == "api" else "normal")
        if hasattr(self, "var_tr_status"):
            self.var_tr_status.set(translator.model_status_text(self._translation_settings_from_ui()))

    def _translation_settings_from_ui(self) -> TranslationSettings:
        """从设置页控件读取翻译配置（未构建控件时返回默认值）。"""
        if not hasattr(self, "var_tr_enabled"):
            return TranslationSettings()
        try:
            prompt = self.txt_tr_prompt.get("1.0", "end").strip()
        except (AttributeError, tk.TclError):
            prompt = self.var_tr_prompt.get()
        engine_label = self.var_tr_engine.get() if hasattr(self, "var_tr_engine") else TR_ENGINE_LOCAL
        engine = "api" if engine_label == TR_ENGINE_API else (
            "local" if engine_label == TR_ENGINE_LOCAL else "llm")
        source_lang = {k: v for k, v in TR_SOURCE_LANG_OPTIONS}.get(
            self.var_tr_source_lang.get() if hasattr(self, "var_tr_source_lang") else "",
            "auto",
        )
        scope = {k: v for k, v in TR_SCOPE_OPTIONS}.get(
            self.var_tr_scope.get() if hasattr(self, "var_tr_scope") else "",
            "title_overview",
        )
        try:
            timeout = float(self.var_tr_timeout.get()) if hasattr(self, "var_tr_timeout") else 120.0
        except (TypeError, ValueError, tk.TclError):
            timeout = 120.0
        return TranslationSettings(
            enabled=bool(self.var_tr_enabled.get()),
            engine=engine,
            target_language=self.var_tr_target.get().strip() or "zh-CN",
            fields=[f for f in TRANSLATION_FIELDS
                    if self.var_tr_fields.get(f) is not None and self.var_tr_fields[f].get()],
            prompt=prompt,
            api_url=self.var_tr_api_url.get().strip(),
            api_key=self.var_tr_api_key.get().strip(),
            model=self.var_tr_model.get().strip(),
            source_language=source_lang,
            translate_jav=bool(self.var_tr_jav.get()) if hasattr(self, "var_tr_jav") else True,
            translate_western=bool(self.var_tr_western.get()) if hasattr(self, "var_tr_western") else True,
            scope=scope,
            force_retranslate=bool(self.var_tr_force.get()) if hasattr(self, "var_tr_force") else False,
            timeout=timeout,
        ).normalized()

    def download_translation_model(self) -> None:
        """后台下载离线翻译模型（约 600 MB），不阻塞界面。"""
        from . import translator

        settings = self._translation_settings_from_ui()
        if settings.engine == "api":
            messagebox.showinfo("离线翻译模型", "当前翻译引擎是本地翻译 API，无需下载离线模型。")
            return
        if translator.model_ready(settings):
            self.var_tr_status.set("离线模型已就绪，无需重复下载")
            return
        self.btn_tr_download.configure(state="disabled")
        self.var_tr_status.set("开始下载离线模型（约 600 MB）…")
        self._log("开始下载离线翻译模型：%s" % translator.model_dir(settings))

        def worker():
            last_pct: Dict[str, int] = {}
            done_prev: Dict[str, int] = {n: 0 for n, _, _ in translator.MODEL_FILES}
            total_all = sum(size for _, size, _ in translator.MODEL_FILES)
            current = [""]

            def progress(name, done, total):
                if name != current[0]:
                    current[0] = name
                    last_pct[name] = -1
                    self.after(0, lambda n=name: self.var_tr_status.set("下载 %s：连接中…" % n))
                pct = int(done * 100 / total) if total else 0
                if pct >= last_pct.get(name, -1) + 2 or pct == 100:
                    last_pct[name] = pct
                    total_done = done + sum(v for k, v in done_prev.items() if k != name)
                    overall = int(total_done * 100 / total_all) if total_all else 0
                    self.after(0, lambda n=name, p=pct, d=done, t=total, o=overall: self.var_tr_status.set(
                        "下载 %s：%d%%（%.0f/%.0f MB）· 总进度 %d%%" % (
                            n, p, d / 1048576.0, t / 1048576.0, o)))
                done_prev[name] = done

            try:
                path = translator.download_model(settings, progress=progress)
                self.after(0, lambda: self.var_tr_status.set("离线模型已就绪：%s" % path))
                self.after(0, lambda: self._log("离线翻译模型下载完成：%s" % path))
            except Exception as exc:  # noqa: BLE001
                self.after(0, lambda e=exc: (
                    self.var_tr_status.set("下载失败：%s" % str(e)[:120]),
                    self._log("离线翻译模型下载失败：%s" % e),
                    messagebox.showerror("下载失败", "离线模型下载失败：%s" % str(e)[:300]),
                ))
            finally:
                self.after(0, lambda: self.btn_tr_download.configure(state="normal"))

        threading.Thread(target=worker, daemon=True).start()

    def verify_translation(self) -> None:
        """用一条样例元数据验证当前翻译引擎。"""
        from . import translator

        settings = self._translation_settings_from_ui()
        sample = "HALT-097 【個撮】 フェラなら撮らしてくれた！14 あ～んぐり口内射精9人"
        if settings.engine == "api":
            if not settings.api_key:
                messagebox.showinfo("验证本地翻译 API", "请先填写 API Key。")
                return
            from . import local_translator_api

            self.var_tr_status.set("正在验证本地翻译 API…")
            self._log("验证元数据翻译：引擎=api，目标=%s，地址=%s" % (settings.target_language, settings.api_url))

            def api_worker():
                try:
                    info = local_translator_api.verify_sample(settings)
                    status = str(info.get("status") or "unknown")
                    title = str(info.get("title") or "")
                    overview = str(info.get("overview") or "")
                    self.after(0, lambda: (
                        self.var_tr_status.set("本地翻译 API 验证完成（status=%s）" % status),
                        messagebox.showinfo(
                            "翻译验证（本地翻译 API）",
                            "状态：%s\n\n标题：\n%s\n\n简介：\n%s" % (status, title, overview[:600]),
                        ),
                    ))
                except Exception as exc:  # noqa: BLE001
                    safe = str(exc)[:300]
                    self.after(0, lambda s=safe: (
                        self.var_tr_status.set("验证失败：%s" % s[:100]),
                        messagebox.showwarning("翻译验证失败", s),
                    ))

            threading.Thread(target=api_worker, daemon=True).start()
            return
        if settings.engine == "local" and not translator.model_ready(settings):
            messagebox.showinfo("验证元数据翻译", "离线翻译模型尚未下载，请先点击“下载离线翻译模型”。")
            return
        self.var_tr_status.set("正在验证翻译…")
        self._log("验证元数据翻译：引擎=%s，目标=%s" % (settings.engine, settings.target_language))

        def worker():
            try:
                result = translator.translate_sample(sample, settings)
                self.after(0, lambda: (
                    self.var_tr_status.set("验证完成"),
                    messagebox.showinfo("翻译验证", "原文：%s\n\n译文：%s" % (sample, result)),
                ))
            except Exception as exc:  # noqa: BLE001
                self.after(0, lambda e=exc: (
                    self.var_tr_status.set("验证失败：%s" % str(e)[:100]),
                    messagebox.showwarning("翻译验证失败", str(e)[:300]),
                ))

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------ 备份恢复 / Emby（v0.9.5）
    def backup_database_now(self) -> None:
        try:
            from .operations import prune_backups
            from .paths import backups_dir
            bdir = self.store.backup_now("manual")
            removed = prune_backups(backups_dir(), keep=int(self.app_config.backup.normalized().keep))
            self.var_backup_info.set("已备份：%s（清理旧备份 %d 个）" % (bdir, removed))
            self._log("数据库已备份：%s" % bdir)
        except Exception as exc:  # noqa: BLE001
            self.var_backup_info.set("备份失败：%s" % exc)
            self._log("数据库备份失败：%s" % exc)

    def restore_database_from_backup(self) -> None:
        from .paths import backups_dir, db_path
        try:
            initial = str(backups_dir()) if backups_dir().is_dir() else str(Path(db_path()).parent)
            selected = filedialog.askdirectory(title="选择要恢复的备份目录（需包含 tasks.db）", initialdir=initial)
            if not selected:
                return
            if not (Path(selected) / "tasks.db").is_file():
                messagebox.showerror("无法恢复", "所选目录中没有 tasks.db：\n%s" % selected)
                return
            if not messagebox.askyesno(
                    "确认从备份恢复数据库",
                    "将先自动备份当前数据库（pre_restore_*），再从以下备份恢复：\n%s\n\n"
                    "恢复只替换 tasks.db，不会删除任何视频/图片文件。是否继续？" % selected):
                return
            from . import database
            dbp = Path(getattr(self.store, "path", "") or db_path())
            try:
                self.store.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                database.restore_database(selected, dbp)
            finally:
                self.store = TaskStore(dbp)
            self.refresh_all()
            self.var_backup_info.set("已从备份恢复：%s（当前库恢复前已自动备份）" % selected)
            self._log("数据库已从备份恢复：%s" % selected)
            messagebox.showinfo("恢复完成", "数据库已恢复。建议重启程序以确保所有页面状态一致。")
        except Exception as exc:  # noqa: BLE001
            try:
                self.store = TaskStore(db_path())
            except Exception:  # noqa: BLE001
                pass
            messagebox.showerror("恢复失败", "数据库恢复失败（原库已保留）：%s" % exc)

    def test_emby_connection(self) -> None:
        snapshot = EmbySettings(
            enabled=True, url=self.var_emby_url.get().strip(),
            api_key=self.var_emby_key.get().strip(), timeout=self.var_emby_timeout.get() or 5,
        ).normalized()
        if not snapshot.url:
            self.var_emby_info.set("请先填写 Emby 地址")
            return
        self.var_emby_info.set("正在测试 Emby 连接（后台线程）…")

        def worker() -> None:
            try:
                from .integrations.emby import EmbyClient
                result = EmbyClient(snapshot).check_connection()
            except Exception as exc:  # noqa: BLE001
                result = {"ok": False, "detail": str(exc), "elapsed_ms": 0}
            self.q.put(("emby_test_done", result))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_emby_test_done(self, result: Dict[str, Any]) -> None:
        from .log_utils import redact
        if result.get("ok"):
            self.var_emby_info.set("Emby 连接成功（%d ms）" % result.get("elapsed_ms", 0))
        else:
            self.var_emby_info.set("Emby 连接失败：%s" % redact(result.get("detail", "")))
        self._log("Emby 测试：%s" % self.var_emby_info.get())

    def _save_config(self) -> None:
        try:
            cfg = self._sync_config_from_ui()
            ok = cfg.save(self._config_file)
            if self._profiles.initialized and self._profile_name in self._profiles.profiles:
                if not self._profiles.save_profile(self._profile_name, cfg):
                    ok = False
            if not ok:
                self._log("保存配置失败：无法写入 %s" % self._config_file)
        except Exception as exc:  # noqa: BLE001
            self._log("保存配置失败：%s" % exc)

    def make_provider(self, key: Optional[str] = None) -> Any:
        """创建数据源实例；按配置包装本地缓存（搜索 / 详情 24h 缓存，减少重复请求）。"""
        cfg = self._sync_config_from_ui()
        target = key or cfg.provider
        options = cfg.provider_options.get(target, {})
        provider = create_provider(target, cfg.network, options)
        cache = ResultCache(cache_dir(), ttl_seconds=int(cfg.cache.ttl_hours) * 3600,
                            enabled=bool(cfg.cache.enabled))
        return wrap_provider(provider, cache)

    # ------------------------------------------------------------------ 多源（v0.8.0）
    def multi_enabled(self) -> bool:
        try:
            return bool(self._sync_config_from_ui().multi.enabled)
        except Exception:  # noqa: BLE001
            return False

    def make_pool(self) -> ProviderPool:
        """按配置构建多源池（含缓存包装、优先级排序）；单个源失败在调度层隔离。"""
        cfg = self._sync_config_from_ui()
        settings = cfg.multi.normalized()
        keys = list(settings.providers) or [k for k, _ in provider_choices()]
        if not keys:
            keys = [cfg.provider]
        cache = ResultCache(cache_dir(), ttl_seconds=int(cfg.cache.ttl_hours) * 3600,
                            enabled=bool(cfg.cache.enabled))
        providers: List[Any] = []
        for key in keys:
            try:
                p = create_provider(key, cfg.network, cfg.provider_options.get(key, {}))
            except Exception as exc:  # noqa: BLE001
                self._log("多源初始化失败：%s（%s）" % (key, exc))
                continue
            providers.append(wrap_provider(p, cache))
        if not providers:
            providers = [self.make_provider(cfg.provider)]
        return ProviderPool(providers, settings, store=self.store)

    def make_worker_provider(self) -> Any:
        """GUI 批量 / 补刮入口：多源启用时返回 ProviderPool，否则单源（兼容旧行为）。"""
        try:
            if self.multi_enabled():
                return self.make_pool()
        except Exception:  # noqa: BLE001
            pass
        return self.make_provider()

    def _refresh_multi_priority_list(self) -> None:
        try:
            self.lb_multi_priority.delete(0, "end")
            known = [k for k, _ in (self._provider_choices or provider_choices())]
            items = [k for k in self._multi_priority if k in known]
            for k in known:
                if k not in items:
                    items.append(k)
            self._multi_priority = items
            checked = getattr(self, "_multi_checked", None)
            if checked is None:
                checked = set(items)
            self._multi_checked = set(checked) & set(items)
            for k in items:
                mark = "☑" if k in self._multi_checked else "☐"
                self.lb_multi_priority.insert("end", "%s %s" % (mark, k))
        except (tk.TclError, AttributeError):
            pass

    def _toggle_multi_priority(self) -> None:
        """切换当前选中数据源是否参与多源搜索与字段互补合并。"""
        try:
            sel = list(self.lb_multi_priority.curselection())
        except (tk.TclError, AttributeError):
            return
        if not sel:
            return
        idx = sel[0]
        if not (0 <= idx < len(self._multi_priority)):
            return
        key = self._multi_priority[idx]
        checked = set(getattr(self, "_multi_checked", set()))
        if key in checked:
            checked.discard(key)
        else:
            checked.add(key)
        self._multi_checked = checked
        self._refresh_multi_priority_list()
        try:
            self.lb_multi_priority.selection_set(idx)
        except tk.TclError:
            pass

    def _move_multi_priority(self, delta: int) -> None:
        try:
            sel = list(self.lb_multi_priority.curselection())
        except (tk.TclError, AttributeError):
            return
        if not sel:
            return
        idx = sel[0]
        new_idx = idx + int(delta)
        if not (0 <= new_idx < len(self._multi_priority)):
            return
        items = list(self._multi_priority)
        items[idx], items[new_idx] = items[new_idx], items[idx]
        self._multi_priority = items
        self._refresh_multi_priority_list()
        try:
            self.lb_multi_priority.selection_set(new_idx)
        except tk.TclError:
            pass

    def test_providers(self) -> None:
        """后台线程执行数据源连接/健康检查（不阻塞界面），结果经队列回主线程显示。"""
        try:
            pool = self.make_pool()
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("数据源不可用", str(exc))
            return
        self.var_provider_health.set("正在检查数据源连接（后台）…")

        def worker():
            try:
                report = pool.run_health_checks()
            except Exception as exc:  # noqa: BLE001
                report = {"_error": {"ok": False, "status": "error", "detail": str(exc)}}
            self.q.put(("provider_health_done", report))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_provider_health_done(self, report: Dict[str, Any]) -> None:
        parts = []
        for key, info in (report or {}).items():
            parts.append("%s：%s（%s）" % (
                key, "正常" if info.get("ok") else "失败", info.get("status") or "?"))
        text = "；".join(parts) or "无数据源"
        self.var_provider_health.set("健康检查结果：" + text)
        self._log("数据源健康检查：" + text)
        self._populate_provider_tab()

    def _refresh_cache_info(self) -> None:
        try:
            st = ResultCache(cache_dir()).stats()
            self.var_cache_info.set("当前缓存：%d 个文件，共 %s" % (st["files"], fmt_size(st["bytes"])))
        except tk.TclError:
            pass

    def clear_result_cache(self) -> None:
        """清空搜索 / 详情本地缓存（任务库不受影响）。"""
        if self._busy:
            messagebox.showinfo("提示", "当前有任务在运行，请等待结束后再清空缓存")
            return
        removed = ResultCache(cache_dir()).clear()
        self._log("已清空搜索/详情缓存：删除 %d 个缓存文件" % removed)
        self.var_status.set("已清空缓存（删除 %d 个文件）" % removed)
        self._refresh_cache_info()

    def clear_task_list(self) -> None:
        """清空智能刮削任务列表（仅删除任务记录，不删除任何视频/NFO/图片文件）。"""
        if self._busy or self._batch_running:
            messagebox.showinfo("提示", "当前有任务正在运行，请先停止或等待完成后再清空列表。", parent=self)
            return
        try:
            total = int(self.store.stats().get("total") or 0)
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("清空列表", "读取任务列表失败：%s" % exc, parent=self)
            return
        if total <= 0:
            self.var_status.set("任务列表已经是空的")
            messagebox.showinfo("清空列表", "当前任务列表已经是空的。", parent=self)
            return
        if not messagebox.askyesno(
                "清空任务列表",
                "确定清空任务列表中的全部 %d 条记录吗？\n\n"
                "· 只删除任务列表 / 历史记录，不删除任何视频、NFO、图片或文件夹；\n"
                "· 演员库按任务列表生成，清空后演员库会变为空；\n"
                "· 媒体库、图片中心等其它页面的数据不会被删除；\n"
                "· 清空前会自动备份一次任务数据库（data\\backups）。\n\n是否继续？" % total,
                parent=self):
            return
        backup_path = ""
        try:
            backup_path = str(self.store.backup_now("clear_tasks"))
        except Exception as exc:  # noqa: BLE001
            self._log("清空列表前自动备份失败（继续清空）：%s" % exc)
        try:
            removed = self.store.clear_tasks()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("清空列表失败", "清空任务列表失败：%s" % exc, parent=self)
            return
        self._candidate_cache.clear()
        self._candidate_loading.clear()
        self._selected_task_id = None
        self._selected_actor = ""
        self._batch_meta = None
        self._batch_preview_token = ""
        self._batch_preview_final_id = ""
        self._last_summary = None
        self._preview_ctx = {"tab1": None, "batch": None}
        self._preview_photos.clear()
        self._preview_sources.clear()
        self._log("已清空任务列表：%d 条记录（未删除任何媒体文件；备份：%s）" % (
            removed, backup_path or "无"))
        self.refresh_all()
        self.var_status.set("已清空任务列表（%d 条），未删除任何媒体文件" % removed)

    def clear_failure_list(self) -> None:
        """任务中心：清空全部失败 / 未匹配 / 待确认任务记录（不删除任何媒体文件）。"""
        self._clear_failure_tasks(None)

    def clear_selected_failures(self) -> None:
        """任务中心：清除选中的失败任务记录（不删除任何媒体文件）。"""
        try:
            ids = [int(iid) for iid in self.fail_tree.selection()]
        except (ValueError, tk.TclError):
            ids = []
        if not ids:
            messagebox.showinfo("提示", "请先在任务中心选中要清除的失败任务。", parent=self)
            return
        self._clear_failure_tasks(ids)

    def _clear_failure_tasks(self, task_ids: Optional[List[int]] = None) -> None:
        """清除失败/未匹配/待确认任务记录：只删任务记录（清空前自动备份），不删媒体文件。

        清除后记录从 tasks 表移除，因此不再显示在任务中心与批量刮削任务列表；
        已成功整理的历史记录、演员库、媒体库不受影响。task_ids 为 None 表示清空全部失败任务。
        """
        if self._busy or self._batch_running:
            messagebox.showinfo("提示", "当前有任务正在运行，请先停止或等待完成后再清除失败任务。",
                                parent=self)
            return
        try:
            if task_ids is None:
                total = int(sum(self.store.failure_counts().values()))
            else:
                # 仅统计仍处于失败 / 未匹配 / 待确认状态的选中任务
                failure_ids = {int(t["id"]) for t in self.store.failure_tasks()}
                target_ids = [int(x) for x in task_ids if int(x) in failure_ids]
                total = len(target_ids)
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("清除失败任务", "读取失败任务列表失败：%s" % exc, parent=self)
            return
        if total <= 0:
            self.var_status.set("没有可清除的失败任务")
            messagebox.showinfo("清除失败任务", "当前没有可清除的失败 / 未匹配 / 待确认任务。",
                                parent=self)
            return
        scope = "全部" if task_ids is None else "选中的"
        if not messagebox.askyesno(
                "清除失败任务",
                "确定清除%s %d 条失败 / 未匹配 / 待确认任务记录吗？\n\n"
                "· 只删除这些任务记录，不删除任何视频、NFO、图片或文件夹；\n"
                "· 清除后这些影片不再显示在任务中心与批量刮削任务列表；\n"
                "· 已成功整理的历史记录、演员库、媒体库不受影响；\n"
                "· 若日后重新扫描源目录，命中该文件的影片会重新建立任务并再次尝试刮削；\n"
                "· 清除前会自动备份一次任务数据库（data\\backups）。\n\n是否继续？" % (scope, total),
                parent=self):
            return
        backup_path = ""
        try:
            backup_path = str(self.store.backup_now("clear_failures"))
        except Exception as exc:  # noqa: BLE001
            self._log("清除失败任务前自动备份失败（继续清除）：%s" % exc)
        try:
            removed = self.store.clear_failures(
                task_ids=None if task_ids is None else target_ids)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("清除失败任务失败", "清除失败任务失败：%s" % exc, parent=self)
            return
        if removed <= 0:
            self.var_status.set("没有可清除的失败任务")
            self.refresh_all()
            return
        if task_ids is None:
            self._candidate_cache.clear()
            self._candidate_loading.clear()
        else:
            for tid in target_ids:
                self._candidate_cache.pop(tid, None)
                self._candidate_loading.discard(tid)
                self._task_cache.pop(tid, None)
        # 当前选中的任务已被清除时，重置右侧面板与预览（避免残留已删除任务信息）
        selected = self._selected_task_id
        if selected is not None and self.store.get(selected) is None:
            self._selected_task_id = None
            self._batch_meta = None
            self._batch_preview_token = ""
            self._batch_preview_final_id = ""
            self._cand_items = []
            try:
                self.var_info2.set("")
                self.cand_tree.delete(*self.cand_tree.get_children())
            except (AttributeError, tk.TclError):
                pass
            self._clear_preview("batch")
        self._log("已清除失败任务记录：%d 条（未删除任何媒体文件；备份：%s）" % (
            removed, backup_path or "无"))
        self.refresh_all()
        self.var_status.set("已清除 %d 条失败任务记录，相关影片不再显示在刮削列表与任务中心" % removed)

    def save_settings(self) -> None:
        self._refresh_source_state()
        self._save_config()
        self._update_path_summaries()
        self._log("设置已保存：扫描目录 %d 个，排除目录 %d 个，输出目录 %s，递归=%s" % (
            len(self._source_dirs), len(self._exclude_dirs),
            self.var_output.get().strip() or "未设置", "是" if self.var_recursive.get() else "否"))
        self.var_status.set("设置已保存")

    def current_nfo_filter(self) -> Dict[str, Any]:
        """当前界面上的 NFO 内容过滤设置（主线程读取 Tk 变量，供预览/保存/工作线程快照使用）。"""
        try:
            return nfo_filters.normalize_settings({
                "filter_directors": bool(self.var_nfo_filter_directors.get()),
                "filter_male_actors": bool(self.var_nfo_filter_male_actors.get()),
                "male_names": self.var_nfo_filter_male_names.get(),
            })
        except (AttributeError, tk.TclError):
            return nfo_filters.settings_from_library(self.app_config.library)

    def _refresh_source_state(self) -> None:
        """从控件同步列表（防止直接操作 Listbox 的情况）。"""
        self._source_dirs = [str(s) for s in self._source_dirs]
        self._exclude_dirs = [str(s) for s in self._exclude_dirs]

    # ------------------------------------------------------------------ 路径设置控件
    def _refresh_path_widgets(self) -> None:
        try:
            self.lb_sources.delete(0, "end")
            for item in self._source_dirs:
                self.lb_sources.insert("end", item)
            self.lb_excludes.delete(0, "end")
            for item in self._exclude_dirs:
                self.lb_excludes.insert("end", item)
        except (tk.TclError, AttributeError):
            pass

    def _update_path_summaries(self) -> None:
        if self._source_dirs:
            scan = "；".join(self._source_dirs)
            scan += "（%s）" % ("递归扫描子目录" if self.var_recursive.get() else "仅扫描顶层")
            if self._exclude_dirs:
                scan += " ｜ 排除：" + "；".join(self._exclude_dirs)
        else:
            scan = "未设置（请到“设置”页添加源目录）"
        self.var_scan_summary.set(scan)
        out = self.var_output.get().strip()
        self.var_out_summary.set(out or "未设置（请到“设置”页选择输出目录）")

    def add_source_dir(self) -> None:
        path = filedialog.askdirectory(title="选择待扫描的影片目录")
        if path and path not in self._source_dirs:
            self._source_dirs.append(path)
            self._refresh_path_widgets()
            self._update_path_summaries()

    def remove_source_dir(self) -> None:
        selected = list(self.lb_sources.curselection())
        for idx in reversed(selected):
            if 0 <= idx < len(self._source_dirs):
                del self._source_dirs[idx]
        self._refresh_path_widgets()
        self._update_path_summaries()

    def add_exclude_dir(self) -> None:
        path = filedialog.askdirectory(title="选择要排除的目录")
        if path and path not in self._exclude_dirs:
            self._exclude_dirs.append(path)
            self._refresh_path_widgets()
            self._update_path_summaries()

    def remove_exclude_dir(self) -> None:
        selected = list(self.lb_excludes.curselection())
        for idx in reversed(selected):
            if 0 <= idx < len(self._exclude_dirs):
                del self._exclude_dirs[idx]
        self._refresh_path_widgets()
        self._update_path_summaries()

    def choose_output_dir(self) -> None:
        path = filedialog.askdirectory(title="选择 Emby 整理输出目录（资料库根目录）")
        if path:
            self.var_output.set(path)
            self._update_path_summaries()

    # ------------------------------------------------------------------ 日志 / 队列
    def toggle_log(self) -> None:
        """展开或收起日志；只改变可见性，不清空日志内容。"""
        self._log_expanded = not bool(getattr(self, "_log_expanded", False))
        if self._log_expanded:
            self.log_body.pack(fill="both", expand=True)
            self.var_log_toggle.set("运行日志　收起")
            self.log_text.see("end")
        else:
            self.log_body.pack_forget()
            self.var_log_toggle.set("运行日志　展开")

    def _emit_log(self, msg: str) -> None:
        self.q.put(("log", msg))

    def _log(self, msg: str) -> None:
        self._append_log_lines([msg])

    def _append_log_lines(self, messages: List[str]) -> None:
        """批量写入日志文本框（一次插入 + 一次滚动）并限制最大行数，同时写入脱敏日志文件。"""
        if not messages:
            return
        stamp = datetime.now().strftime("%H:%M:%S")
        text = "\n".join("[%s] %s" % (stamp, msg) for msg in messages) + "\n"
        try:
            self.log_text.configure(state="normal")
            self.log_text.insert("end", text)
            try:
                total_lines = int(str(self.log_text.index("end-1c")).split(".")[0])
                max_lines = int(getattr(self, "_LOG_TEXT_MAX_LINES", 3000))
                if total_lines > max_lines:
                    self.log_text.delete("1.0", "%d.0" % (total_lines - max_lines + 1))
            except (ValueError, tk.TclError):
                pass
            self.log_text.see("end")
            self.log_text.configure(state="disabled")
        except tk.TclError:
            pass
        try:
            from .log_utils import log_line
        except Exception:  # noqa: BLE001 - 日志文件写入失败不影响界面
            return
        for msg in messages:
            try:
                log_line("INFO", msg)
            except Exception:  # noqa: BLE001
                pass

    def _poll(self) -> None:
        self._poll_batch = True
        try:
            while True:
                try:
                    kind, payload = self.q.get_nowait()
                except queue.Empty:
                    break
                handler = getattr(self, "_handle_" + kind, None)
                if handler is not None:
                    handler(payload)
        except Exception:  # noqa: BLE001
            try:
                self._log("界面消息处理异常：" + traceback.format_exc().strip().splitlines()[-1])
            except Exception:  # noqa: BLE001
                pass
        finally:
            self._poll_batch = False
        try:
            self._flush_pending_ui()
        except Exception:  # noqa: BLE001 - 界面刷新异常不得中断轮询
            pass
        self.after(120, self._poll)

    def _flush_pending_ui(self) -> None:
        """一轮事件处理结束后统一刷新：日志合并插入、仪表盘合并刷新、失败/演员列表节流刷新。"""
        if self._pending_logs:
            logs, self._pending_logs = self._pending_logs, []
            self._append_log_lines(logs)
        if self._dashboard_dirty:
            self._dashboard_dirty = False
            self._refresh_dashboard()
        now = time.monotonic()
        interval = 1.0 if self._batch_running else 0.0
        if self._failures_dirty and (now - self._last_failures_refresh >= interval):
            self._failures_dirty = False
            self._last_failures_refresh = now
            self.refresh_failures()
        if self._actors_dirty and (now - self._last_actors_refresh >= interval):
            self._actors_dirty = False
            self._last_actors_refresh = now
            self.refresh_actors()

    def _request_dashboard_refresh(self) -> None:
        if self._poll_batch:
            self._dashboard_dirty = True
        else:
            self._refresh_dashboard()

    def _request_failures_refresh(self) -> None:
        if self._poll_batch:
            self._failures_dirty = True
        else:
            self.refresh_failures()

    def _request_actors_refresh(self) -> None:
        if self._poll_batch:
            self._actors_dirty = True
        else:
            self.refresh_actors()

    def _pipeline_event(self, event: Dict[str, Any]) -> None:
        """流水线事件回调（工作线程调用，只投递队列）。"""
        self.q.put(("task_event", event))

    def _handle_log(self, msg: str) -> None:
        if getattr(self, "_poll_batch", False):
            self._pending_logs.append(msg)
        else:
            self._log(msg)

    def _handle_status(self, msg: str) -> None:
        self.var_status.set(msg)

    def _handle_error(self, msg: str) -> None:
        messagebox.showwarning("提示", msg)

    def _handle_refresh_all(self, _payload=None) -> None:
        self.refresh_all()

    # ------------------------------------------------------------------ 任务事件
    def _handle_task_event(self, event: Dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "log":
            self._handle_log(event.get("message") or "")
        elif kind == "task":
            task = event.get("task")
            if task:
                self._upsert_task_row(task)
                if task.get("status") in (STATUS_SUCCESS, STATUS_FAILED, STATUS_UNMATCHED, STATUS_CONFIRM):
                    self._request_failures_refresh()
                    self._request_actors_refresh()
                if self._selected_task_id == task.get("id"):
                    self._refresh_task_panel(task)
        elif kind == "move_progress":
            pct = int(event.get("percent") or 0)
            name = event.get("video_name") or ""
            self.var_status.set("正在移动文件：%s  %d%%" % (name, pct))
            tid = event.get("task_id")
            if tid is not None and self.task_tree.exists(str(tid)):
                try:
                    self.task_tree.set(str(tid), "stage", "移动中 %d%%" % pct)
                except tk.TclError:
                    pass
        elif kind == "paused":
            if event.get("paused"):
                if self._batch_running and self._pause_event.is_set():
                    self.var_status.set("批量任务已暂停（点击“继续”恢复，或“停止”结束）")
            else:
                if self._batch_running:
                    self.var_status.set("已继续批量任务…")
        elif kind == "progress":
            self._progress_total = int(event.get("total") or 0)
            self._progress_done = int(event.get("done") or 0)
            self._update_progress_widgets(event)
        self._request_dashboard_refresh()

    def _update_progress_widgets(self, s: Dict[str, Any]) -> None:
        total = int(s.get("total") or 0)
        done = int(s.get("done") or 0)
        pct = (done * 100.0 / total) if total else 0.0
        self.progress["value"] = min(100.0, pct)
        self.var_stats.set(
            "任务进度 %d/%d   成功：%d   失败：%d   未匹配：%d   待确认：%d   跳过：%d" % (
                done, total, s.get("success", 0), s.get("failed", 0), s.get("unmatched", 0),
                s.get("confirm", 0), s.get("skipped", 0))
        )
        self.var_status.set("批量处理中：%d / %d" % (done, total))

    def _handle_batch_scanned(self, total: int) -> None:
        self._progress_total = int(total or 0)
        self._progress_done = 0
        self.progress["value"] = 0
        self._log("扫描完成：共找到 %d 个视频文件" % self._progress_total)
        if self._progress_total == 0:
            self.var_status.set("未找到视频文件")
        else:
            self.var_status.set("开始自动处理：共 %d 个视频文件" % self._progress_total)

    def _reset_pause_state(self) -> None:
        self._pause_event.clear()
        try:
            self.btn_pause.configure(text="暂停")
        except (tk.TclError, AttributeError):
            pass

    def _handle_batch_done(self, summary: Dict[str, Any]) -> None:
        self._busy = False
        self._batch_running = False
        self._reset_pause_state()
        self._last_summary = dict(summary or {})
        self._progress_done = int(summary.get("done") or 0)
        self._progress_total = int(summary.get("total") or 0)
        self._current_stage = ""
        self.var_stats.set(
            "本次批量：%d/%d   成功：%d   失败：%d   未匹配：%d   待确认：%d   跳过：%d" % (
                summary.get("done", 0), summary.get("total", 0), summary.get("success", 0),
                summary.get("failed", 0), summary.get("unmatched", 0), summary.get("confirm", 0),
                summary.get("skipped", 0))
        )
        self._log("批量整理结束：共 %d，成功 %d，失败 %d，未匹配 %d，待确认 %d，跳过 %d%s" % (
            summary.get("total", 0), summary.get("success", 0), summary.get("failed", 0),
            summary.get("unmatched", 0), summary.get("confirm", 0), summary.get("skipped", 0),
            "（已手动停止）" if summary.get("stopped") else ""))
        self.var_status.set("批量整理完成" if not summary.get("stopped") else "批量整理已停止")
        self.refresh_all()
        if summary.get("confirm"):
            self._log("有 %d 部影片存在多个候选，已进入“失败任务”页等待人工确认。" % summary.get("confirm"))
        if summary.get("unmatched") or summary.get("failed"):
            msg = "成功 %d，失败/未匹配 %d，待确认 %d。\n失败与待确认影片保留在原位置，可在“失败任务”页补刮。" % (
                summary.get("success", 0), summary.get("failed", 0) + summary.get("unmatched", 0),
                summary.get("confirm", 0))
            messagebox.showinfo("批量整理结束", msg)

    def _handle_batch_error(self, msg: str) -> None:
        self._busy = False
        self._batch_running = False
        self._reset_pause_state()
        self.var_status.set("批量任务异常")
        self._log("批量任务异常：%s" % msg)
        messagebox.showerror("批量任务异常", msg)
        self.refresh_all()

    def _handle_retry_done(self, summary: Dict[str, Any]) -> None:
        self._busy = False
        self._batch_running = False
        self._reset_pause_state()
        self._last_summary = None
        self._log("批量重试结束：共 %d，成功 %d，失败 %d，未匹配 %d，待确认 %d" % (
            summary.get("total", 0), summary.get("success", 0), summary.get("failed", 0),
            summary.get("unmatched", 0), summary.get("confirm", 0)))
        self.var_status.set("批量重试完成")
        self.refresh_all()

    # ------------------------------------------------------------------ 批量任务列表
    def _row_values(self, task: Dict[str, Any]) -> tuple:
        status = task.get("status") or ""
        stage = task.get("stage") or STATUS_LABELS.get(status, status)
        return (
            Path(task["video_path"]).name,
            task.get("code") or "",
            task.get("movie_title") or task.get("matched_title") or "",
            stage,
            self._result_text(task),
        )

    def _result_text(self, task: Dict[str, Any]) -> str:
        status = task.get("status") or ""
        if status == STATUS_SUCCESS:
            return "已整理 → %s" % (task.get("output_path") or "")
        if status == STATUS_FAILED or status == STATUS_UNMATCHED:
            reason = task.get("failure_reason") or "失败"
            detail = (task.get("error_detail") or "").strip()
            return ("%s：%s" % (reason, detail))[:160]
        if status == STATUS_CONFIRM:
            return task.get("failure_reason") or "待人工确认"
        if status == STATUS_SKIPPED:
            return "已跳过"
        return task.get("failure_reason") or ""

    def _upsert_task_row(self, task: Dict[str, Any]) -> None:
        task_id = int(task["id"])
        self._task_cache[task_id] = task
        iid = str(task_id)
        color = STATUS_COLORS.get(task.get("status") or "", "#333333")
        values = self._row_values(task)
        try:
            if self.task_tree.exists(iid):
                self.task_tree.item(iid, values=values, tags=(color,))
            else:
                self.task_tree.insert("", "end", iid=iid, values=values, tags=(color,))
        except tk.TclError:
            pass

    def refresh_batch_tree(self) -> None:
        try:
            selected = self.task_tree.selection()
            tasks = self.store.list_tasks(limit=500)
            self._task_cache = {}
            self.task_tree.delete(*self.task_tree.get_children())
            for task in tasks:
                self._upsert_task_row(task)
            for iid in selected:
                if self.task_tree.exists(iid):
                    self.task_tree.selection_add(iid)
                    break
        except tk.TclError:
            pass
        self._update_all_tasks_stats()

    def _update_all_tasks_stats(self) -> None:
        if self._batch_running:
            return
        st = self.store.stats()
        self.progress["value"] = 100.0 if (st["total"] and st["success"] + st["failed"] + st["unmatched"] + st["skipped"] >= st["total"]) else 0
        self.var_stats.set(
            "任务库合计 %d   成功：%d   失败：%d   未匹配：%d   待确认：%d   待处理：%d   跳过：%d" % (
                st["total"], st["success"], st["failed_total"], st["unmatched"], st["confirm"],
                st["pending"], st["skipped"])
        )

    def _selected_task(self) -> Optional[Dict[str, Any]]:
        if self._selected_task_id is None:
            return None
        task = self.store.get(self._selected_task_id)
        if task is None:
            task = self._task_cache.get(self._selected_task_id)
        return task

    def _on_task_select(self, _event=None) -> None:
        sel = self.task_tree.selection()
        if not sel:
            self._selected_task_id = None
            self._batch_meta = None
            self._batch_preview_token = ""
            self._clear_preview("batch")
            self._update_action_state()
            return
        try:
            task_id = int(sel[0])
        except ValueError:
            return
        self._selected_task_id = task_id
        task = self.store.get(task_id)
        if task is None:
            self._update_action_state()
            return
        self._refresh_task_panel(task)
        if task.get("status") == STATUS_CONFIRM:
            self._ensure_candidates(task)
        self._update_action_state()

    def _refresh_task_panel(self, task: Dict[str, Any]) -> None:
        self._batch_meta = None
        self._batch_preview_token = ""
        self._batch_preview_final_id = ""
        self._clear_preview("batch")
        self.var_info2.set(self._task_info_text(task))
        if task.get("status") == STATUS_CONFIRM:
            cached = self._candidate_cache.get(int(task["id"]))
            if cached:
                self._show_candidates(cached)
            elif int(task["id"]) not in self._candidate_loading:
                self._ensure_candidates(task)
                self._set_preview_image("batch", None, "封面加载中…")
            else:
                self._set_preview_image("batch", None, "封面加载中…")
        else:
            self._cand_items = []
            try:
                self.cand_tree.delete(*self.cand_tree.get_children())
            except tk.TclError:
                pass
            self._clear_preview("batch")
            self._show_task_cover(task)

    def _task_info_text(self, task: Dict[str, Any]) -> str:
        lines = [
            "文件：%s" % Path(task["video_path"]).name,
            "原始目录：%s" % Path(task["video_path"]).parent,
            "搜索关键词：%s%s" % (task.get("query") or "（无）", ("    番号：%s" % task["code"]) if task.get("code") else ""),
        ]
        if task.get("movie_title") or task.get("matched_title"):
            lines.append("影片名称：%s" % (task.get("movie_title") or task.get("matched_title")))
        if task.get("actor"):
            lines.append("第一主演：%s" % task.get("actor"))
        lines.append("状态：%s   阶段：%s" % (STATUS_LABELS.get(task.get("status") or "", task.get("status") or ""), task.get("stage") or ""))
        if task.get("provider"):
            lines.append("数据源：%s" % task.get("provider"))
        if task.get("failure_reason"):
            lines.append("失败原因：%s" % task.get("failure_reason"))
        if task.get("error_detail"):
            lines.append("详情：%s" % task.get("error_detail"))
        if task.get("output_path"):
            lines.append("输出：%s" % task.get("output_path"))
        if task.get("status") == STATUS_CONFIRM:
            lines.append("\n请在右侧候选列表中人工选择一条，然后点击【确认刮削并整理】。")
        return "\n".join(lines)

    def _ensure_candidates(self, task: Dict[str, Any]) -> None:
        task_id = int(task["id"])
        if task_id in self._candidate_cache or task_id in self._candidate_loading:
            return
        keyword = (task.get("query") or task.get("code") or "").strip()
        if not keyword:
            return
        self._candidate_loading.add(task_id)
        provider_key = task.get("provider") or None
        multi_mode = False
        try:
            if self.multi_enabled():
                provider = self.make_pool()
                multi_mode = len(provider.providers) > 1
            else:
                provider = self.make_provider(provider_key)
        except Exception as exc:  # noqa: BLE001
            self._candidate_loading.discard(task_id)
            self._log("加载候选失败：%s" % exc)
            return
        self.var_info2.set("正在重新搜索候选影片…")
        code = str(task.get("code") or "")

        def worker():
            try:
                if multi_mode:
                    from .matching import query_info_from_text, score_candidate
                    batch = provider.search_all(keyword)
                    results = list(batch.candidates)
                    qinfo = query_info_from_text(keyword, code)
                    thresholds = {"auto": provider.settings.auto_threshold,
                                  "confirm": provider.settings.confirm_threshold,
                                  "min_evidence": 70.0}
                    for item in results:
                        d = score_candidate(qinfo, item, weights=provider.settings.weights,
                                            thresholds=thresholds)
                        if isinstance(item.extra, dict):
                            item.extra["_match_score"] = round(float(d.score), 1)
                            item.extra["_match_decision"] = d.decision
                            item.extra["_match_conflict"] = d.veto_reason or (
                                "证据不足" if d.decision == "insufficient_evidence" else "")
                else:
                    results = provider.search(keyword)
                self.q.put(("candidates_loaded", (task_id, list(results or []), None)))
            except Exception as exc:  # noqa: BLE001
                self.q.put(("candidates_loaded", (task_id, [], str(exc))))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_candidates_loaded(self, payload) -> None:
        task_id, results, error = payload
        self._candidate_loading.discard(task_id)
        if error:
            self._log("加载候选失败：%s" % error)
            if self._selected_task_id == task_id:
                self.var_info2.set("加载候选失败：%s" % error)
                self._set_preview_image("batch", None, "无封面")
            return
        self._candidate_cache[task_id] = results
        if self._selected_task_id == task_id:
            task = self.store.get(task_id)
            if task:
                self.var_info2.set(self._task_info_text(task))
            self._show_candidates(results)
            self._update_action_state()

    def _show_candidates(self, candidates: List[SearchResult]) -> None:
        self._cand_items = list(candidates or [])
        self._batch_meta = None
        self._batch_preview_final_id = ""
        try:
            self.cand_tree.delete(*self.cand_tree.get_children())
            for i, item in enumerate(self._cand_items):
                extra = item.extra if isinstance(getattr(item, "extra", None), dict) else {}
                score = extra.get("_match_score", "")
                conflict = str(extra.get("_match_conflict") or extra.get("_match_decision") or "")
                self.cand_tree.insert(
                    "", "end", iid=str(i), tags=(str(i),),
                    values=(item.title, item.year, item.kind_label, item.sub_title,
                            item.provider or "", score, conflict),
                )
        except tk.TclError:
            pass
        self._clear_preview("batch")
        # 任务选中后先展示第一条候选的封面缩略图（不自动选中候选）；点击候选后再加载高清主图与 NFO 元数据。
        if self._cand_items and self._cand_items[0].image:
            self._start_preview(self._cand_items[0], "batch")
        else:
            self._set_preview_image("batch", None, "无封面")
        self._update_action_state()

    def _on_cand_select(self, _event=None) -> None:
        selection = self.cand_tree.selection()
        if not selection:
            self._update_action_state()
            return
        try:
            idx = int(selection[0])
        except ValueError:
            return
        if not (0 <= idx < len(self._cand_items)):
            return
        item = self._cand_items[idx]
        self.var_info2.set(self._candidate_info(item))
        self._batch_meta = None
        self._batch_preview_final_id = ""
        self._set_preview_image("batch", None, "封面加载中…")
        self._load_candidate_preview(item)
        self._update_action_state()

    # ------------------------------------------------------------------ 批量面板：封面 / NFO 预览
    def _batch_token(self, suffix: str = "") -> str:
        self._batch_seq = int(getattr(self, "_batch_seq", 0)) + 1
        return "%s|%s|%s" % (self._selected_task_id, self._batch_seq, suffix)

    def _task_nfo_path(self, task: Dict[str, Any]) -> Optional[Path]:
        candidates: List[Path] = []
        out = str(task.get("output_path") or "").strip()
        if out:
            p = Path(out)
            candidates.append((p / "movie.nfo") if p.is_dir() else (p.parent / "movie.nfo"))
        if task.get("status") == STATUS_SUCCESS:
            video = str(task.get("video_path") or "").strip()
            if video:
                vp = Path(video)
                candidates.append(vp.parent / "movie.nfo")
                candidates.append(vp.with_suffix(".nfo"))
        for path in candidates:
            try:
                if path.is_file():
                    return path
            except OSError:
                continue
        return None

    def _task_local_cover(self, task: Dict[str, Any]) -> Optional[Path]:
        candidates: List[Path] = []
        out = str(task.get("output_path") or "").strip()
        video = str(task.get("video_path") or "").strip()
        bases: List[Path] = []
        if out:
            p = Path(out)
            bases.append(p if p.is_dir() else p.parent)
        if video:
            bases.append(Path(video).parent)
        for base in bases:
            for name in ("poster.jpg", "fanart.jpg", "thumb.jpg"):
                candidates.append(base / name)
        for path in candidates:
            try:
                if path.is_file() and path.stat().st_size > 0:
                    return path
            except OSError:
                continue
        return None

    def _load_local_cover_cached(self, path: Path):
        """本地封面解码 + 小内存缓存（最多 6 张、像素 ≤ 4MP）；文件变化自动失效。"""
        try:
            st = path.stat()
        except OSError:
            return None
        key = (str(path), int(st.st_mtime_ns), int(st.st_size))
        cache = self._cover_image_cache
        image = cache.get(key)
        if image is not None:
            cache.pop(key, None)
            cache[key] = image  # 命中后移到末尾（最近使用）
            return image
        try:
            image = decode_image(path.read_bytes())
        except Exception:  # noqa: BLE001
            image = None
        if image is not None:
            try:
                pixels = int(image.width) * int(image.height)
            except Exception:  # noqa: BLE001
                pixels = 0
            if pixels <= 4_000_000:
                cache[key] = image
                while len(cache) > 6:
                    cache.pop(next(iter(cache)))
        return image

    def _show_task_cover(self, task: Dict[str, Any]) -> None:
        local = self._task_local_cover(task)
        if local is not None:
            image = self._load_local_cover_cached(local)
            if image is not None:
                self._set_preview_image("batch", image)
                poster_path = str(local) if local.name.lower() == "poster.jpg" else ""
                self._set_preview_source("batch", poster_path=poster_path, task=task)
                return
        matched_id = str(task.get("matched_id") or "").strip()
        if matched_id:
            task_id = int(task.get("id") or 0)
            token = self._batch_token("task")
            self._batch_preview_token = token
            self._set_preview_source("batch", task=task)
            self._set_preview_image("batch", None, "封面加载中…")
            try:
                provider = self.make_provider(task.get("provider") or None)
            except Exception:  # noqa: BLE001
                self._set_preview_image("batch", None, "无封面")
                return

            def worker():
                image = None
                try:
                    meta = provider.fetch_metadata(matched_id)
                    if meta is not None and meta.poster_urls:
                        raw = call_download_image(provider, meta.poster_urls[0], referer=meta.detail_url)
                        image = decode_image(raw)
                except Exception:  # noqa: BLE001
                    image = None
                self.q.put(("task_cover", (task_id, token, image)))

            threading.Thread(target=worker, daemon=True).start()
            return
        self._set_preview_image("batch", None, "无封面")

    def _handle_task_cover(self, payload) -> None:
        task_id, token, image = payload
        if self._selected_task_id != task_id or self._batch_preview_token != token:
            return
        if image is not None:
            self._set_preview_image("batch", image)
        else:
            self._set_preview_image("batch", None, "无封面")

    def _load_candidate_preview(self, item: SearchResult) -> None:
        task_id = self._selected_task_id
        token = self._batch_token("detail")
        self._batch_preview_token = token
        item_id = str(item.id)
        try:
            provider = self.make_provider(item.provider or None)
        except Exception:  # noqa: BLE001
            provider = None

        def worker():
            meta = None
            image = None
            try:
                if provider is not None:
                    meta = provider.fetch_metadata(item_id)
                    if meta is not None and meta.poster_urls:
                        try:
                            raw = call_download_image(provider, meta.poster_urls[0],
                                                      referer=meta.detail_url)
                            image = decode_image(raw)
                        except Exception:  # noqa: BLE001
                            image = None
                if image is None and item.image:
                    try:
                        raw = call_download_image(provider, item.image) if provider is not None else b""
                        image = decode_image(raw) if raw else None
                    except Exception:  # noqa: BLE001
                        image = None
            except Exception:  # noqa: BLE001
                pass
            self.q.put(("batch_detail_preview", (task_id, token, item_id, meta, image)))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_batch_detail_preview(self, payload) -> None:
        task_id, token, item_id, meta, image = payload
        if self._selected_task_id != task_id or self._batch_preview_token != token:
            return
        selection = self.cand_tree.selection()
        if not selection:
            return
        try:
            idx = int(selection[0])
            current = self._cand_items[idx]
        except (ValueError, IndexError):
            return
        if str(current.id) != str(item_id):
            return
        self._batch_preview_final_id = str(item_id)
        src_url = ""
        if meta is not None:
            src_url = str((getattr(meta, "poster_urls", None) or [""])[0] or "")
            if not src_url:
                cands = getattr(meta, "fanart_candidates", None) or []
                first = cands[0] if cands else None
                src_url = str(getattr(first, "url", None)
                              or (first.get("url", "") if isinstance(first, dict) else str(first or "")))
        if not src_url:
            src_url = str(getattr(current, "image", "") or "")
        self._set_preview_source("batch", source_url=src_url, task=self._selected_task())
        if meta is not None:
            self._batch_meta = meta
        if image is not None:
            self._set_preview_image("batch", image)
        elif meta is not None and getattr(meta, "poster_urls", None):
            self._set_preview_image("batch", None, "封面加载失败")
        else:
            self._set_preview_image("batch", None, "无封面")

    # ------------------------------------------------------------------ 批量面板：手动编辑元数据 / NFO
    def _manual_nfo_target(self, task: Dict[str, Any]) -> Optional[Path]:
        """手动编辑 NFO 的写入位置。

        - 已整理任务：输出目录 movie.nfo（或已有 NFO）；
        - 失败 / 未匹配 / 待确认任务：原视频同目录同名 .nfo（如 xxx.mp4 → xxx.nfo）。
        """
        existing = self._task_nfo_path(task)
        if existing is not None:
            return existing
        out = str(task.get("output_path") or "").strip()
        if task.get("status") == STATUS_SUCCESS and out:
            p = Path(out)
            return (p / "movie.nfo") if p.is_dir() else (p.parent / "movie.nfo")
        video = str(task.get("video_path") or "").strip()
        if video:
            return nfo_path_for_video(video)
        if out:
            p = Path(out)
            return (p / "movie.nfo") if p.is_dir() else (p.parent / "movie.nfo")
        return None

    def _manual_nfo_prefill(self, task: Dict[str, Any], meta, nfo_path: Path):
        """构造编辑表单初始值：已有 NFO 优先，其次选中候选元数据，最后按任务/文件名预填。"""
        has_nfo = bool(nfo_path is not None and nfo_path.is_file())
        fields: Dict[str, str] = {}
        if has_nfo:
            try:
                fields = manual_fields_from_nfo(parse_nfo(nfo_path))
            except Exception:  # noqa: BLE001
                fields = {}
            if not any(str(v).strip() for v in fields.values()):
                fields = {}
        if not fields:
            if meta is not None:
                fields = manual_fields_from_metadata(meta)
                fields = {**manual_fields_from_nfo({}), **fields}
                for key, value in (
                    ("number", str(task.get("code") or "")),
                    ("title", str(task.get("movie_title") or task.get("matched_title") or "")),
                    ("actors", str(task.get("actor") or "")),
                ):
                    if value and not str(fields.get(key) or "").strip():
                        fields[key] = value
            else:
                video = str(task.get("video_path") or "")
                stem = Path(video).stem if video else ""
                fields = manual_fields_from_nfo({})
                fields.update({
                    "number": str(task.get("code") or ""),
                    "title": str(task.get("movie_title") or task.get("matched_title") or stem),
                    "actors": str(task.get("actor") or ""),
                })
        nfo_filter = self.current_nfo_filter()
        base_meta = meta if meta is not None else None
        fields = nfo_filters.filter_manual_fields(fields, base_meta, nfo_filter)
        if base_meta is not None:
            base_meta = nfo_filters.apply_to_metadata(base_meta, nfo_filter)
        return fields, base_meta

    def open_manual_nfo_editor(self, task: Optional[Dict[str, Any]] = None,
                               meta=None) -> Optional[ManualNfoDialog]:
        """打开“编辑 NFO”预设填空题窗口（批量页 / NFO 预览 / 补刮窗口共用）。"""
        if self._busy or self._batch_running:
            messagebox.showinfo("提示", "当前有任务在运行，请等待结束后再编辑 NFO")
            return None
        if task is None:
            task = self._selected_task()
        if task is None:
            messagebox.showinfo("提示", "请先选中一部影片，再编辑元数据 / NFO")
            return None
        target = self._manual_nfo_target(task)
        if target is None:
            messagebox.showwarning("编辑 NFO", "无法确定该任务的 NFO 保存位置")
            return None
        fields, base_meta = self._manual_nfo_prefill(task, meta, target)
        lock_nfo = bool(self.var_lock_nfo.get())
        if target.is_file():
            try:
                parsed = parse_nfo(target)
                raw_lock = str(parsed.get("lockdata") or "").strip().lower()
                if raw_lock in ("true", "false"):
                    lock_nfo = raw_lock == "true"
            except Exception:  # noqa: BLE001
                pass
        dialog = ManualNfoDialog(
            self,
            task=task,
            video_path=str(task.get("video_path") or ""),
            nfo_path=target,
            fields=fields,
            base_meta=base_meta,
            lock_nfo=lock_nfo,
            on_saved=lambda result, t=dict(task): self._on_manual_nfo_saved(t, result),
            nfo_filter=self.current_nfo_filter(),
        )
        self._nfo_edit_dialog = dialog
        try:
            dialog.focus_set()
        except tk.TclError:
            pass
        return dialog

    def open_manual_nfo_for_failure(self) -> Optional[ManualNfoDialog]:
        task = self._selected_failure_task()
        if task is None:
            messagebox.showinfo("提示", "请先在失败任务列表中选中一部影片")
            return None
        return self.open_manual_nfo_editor(task)

    def _on_manual_nfo_saved(self, task: Dict[str, Any], result: Dict[str, Any]) -> None:
        meta = result.get("meta")
        if meta is not None and task is not None:
            try:
                actors = list(getattr(meta, "actors", None) or [])
                self.store.update_task(
                    int(task["id"]),
                    code=str(getattr(meta, "number", "") or ""),
                    matched_title=str(getattr(meta, "title", "") or ""),
                    actor=str(actors[0] if actors else (task.get("actor") or "")),
                )
            except Exception:  # noqa: BLE001
                pass
        path = str(result.get("path") or "")
        self._log("已手动编辑并写入 NFO：%s（%s）" % (
            path, "已更新" if result.get("changed") else "内容未变化"))
        for line in nfo_filters.report_lines(result.get("filter_report")):
            self._log(line)
        try:
            self.var_status.set("已手动写入 NFO：%s" % path)
        except tk.TclError:
            pass
        try:
            self.refresh_all()
        except Exception:  # noqa: BLE001
            pass

    def show_nfo_preview(self) -> None:
        task = self._selected_task()
        content: Optional[str] = None
        title = "NFO 预览"
        subtitle = ""
        if task is not None:
            nfo_path = self._task_nfo_path(task)
            if nfo_path is not None:
                try:
                    content = nfo_path.read_text(encoding="utf-8", errors="replace")
                except OSError as exc:
                    messagebox.showwarning("NFO 预览", "读取 NFO 失败：%s" % exc, parent=self)
                    return
                title = "NFO 预览 - %s" % nfo_path.name
                subtitle = "来源：已写入的 NFO 文件  %s" % nfo_path
        if content is None and self._batch_meta is not None:
            try:
                nfo_meta = nfo_filters.apply_to_metadata(
                    self._batch_meta, self.current_nfo_filter())
                content = build_nfo_bytes(
                    nfo_meta, lockdata=bool(self.var_lock_nfo.get())
                ).decode("utf-8", errors="replace")
            except Exception as exc:  # noqa: BLE001
                messagebox.showwarning("NFO 预览失败", str(exc), parent=self)
                return
            title = "NFO 预览 - %s" % (self._batch_meta.title or "当前候选")
            subtitle = "来源：按当前选中候选元数据生成的 Emby NFO（尚未写入磁盘；确认整理后才会写入 movie.nfo）。"
        if content is None:
            if task is None:
                msg = "请先在左侧任务列表中选中一部影片，再预览 NFO。"
            elif task.get("status") == STATUS_CONFIRM:
                msg = "请先在右侧候选列表中选择一条影片，等待详情加载完成后再预览 NFO。"
            else:
                msg = "当前任务暂无可预览的 NFO：可在补刮窗口选择候选/解析网址后预览，或等待整理完成生成 movie.nfo。"
            messagebox.showinfo("NFO 预览", msg, parent=self)
            return
        if self._nfo_dialog is not None:
            try:
                self._nfo_dialog.destroy()
            except tk.TclError:
                pass
        self._nfo_dialog = NfoPreviewDialog(
            self, title, content, subtitle=subtitle,
            on_edit=(lambda: self.open_manual_nfo_editor(self._selected_task(), self._batch_meta))
            if task is not None else None,
        )
        self._nfo_dialog.focus_set()

    # ------------------------------------------------------------------ 启动批量
    def start_batch(self) -> None:
        if self._busy:
            return
        sources = [s for s in self._source_dirs if str(s).strip()]
        if not sources:
            messagebox.showwarning("提示", "请先在“设置”页添加至少一个待扫描的源目录")
            self.notebook.select(self.tab_settings)
            return
        invalid = [s for s in sources if not Path(s).is_dir()]
        if invalid:
            messagebox.showwarning("提示", "以下源目录不存在：\n" + "\n".join(invalid))
            return
        out = self.var_output.get().strip()
        if not out:
            messagebox.showwarning("提示", "请先在“设置”页设置整理输出目录")
            self.notebook.select(self.tab_settings)
            return
        try:
            Path(out).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("输出目录不可用", "无法创建输出目录：%s" % exc)
            return
        try:
            provider = self.make_worker_provider()
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("数据源不可用", str(exc))
            return

        self._save_config()
        excludes = list(self._exclude_dirs)
        recursive = bool(self.var_recursive.get())
        self._busy = True
        self._batch_running = True
        self._last_dashboard_stats = 0.0
        self._stop_event.clear()
        self._pause_event.clear()
        try:
            self.btn_pause.configure(text="暂停")
        except (tk.TclError, AttributeError):
            pass
        self._candidate_cache.clear()
        self._candidate_loading.clear()
        self._progress_total = 0
        self._progress_done = 0
        self._current_stage = ""
        self._last_summary = None
        self.var_status.set("正在扫描目录…")
        self._update_action_state()
        self._log("开始批量整理：源目录 %d 个；输出目录：%s；数据源：%s；递归=%s" % (
            len(sources), out, provider.display_name or provider.key, "是" if recursive else "否"))
        # Tk 变量只能在主线程读取：在启动工作线程前取快照
        lock_nfo = bool(self.var_lock_nfo.get())
        skip_if_nfo = bool(self.var_skip_nfo.get())
        crop_poster_from_fanart = bool(self.var_crop_from_fanart.get())
        poster_watermark = self.app_config.library
        actor_aliases = dict(self.app_config.actor_aliases)
        nfo_filter = self.current_nfo_filter()

        def worker():
            try:
                videos = pipeline.collect_videos(sources, excludes, out, recursive)
                self.q.put(("batch_scanned", len(videos)))
                try:
                    from .operations import OperationJournal
                    journal = OperationJournal(self.store)
                except Exception:  # noqa: BLE001
                    journal = None
                summary = pipeline.process_batch(
                    self.store, provider, videos, out,
                    stop_event=self._stop_event, on_event=self._pipeline_event,
                    conflict_resolver=self._resolve_conflict,
                    actor_aliases=actor_aliases,
                    lock_nfo=lock_nfo,
                    skip_if_nfo=skip_if_nfo,
                    crop_poster_from_fanart=crop_poster_from_fanart, poster_watermark=poster_watermark,
                    pause=self._pause_event,
                    journal=journal,
                    translation=self.app_config.translation,
                    nfo_filter=nfo_filter,
                )
                self.q.put(("batch_done", summary))
            except Exception as exc:  # noqa: BLE001
                self.q.put(("batch_error", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def stop_batch(self) -> None:
        if self._batch_running:
            self._stop_event.set()
            self._pause_event.clear()
            try:
                self.btn_pause.configure(text="暂停")
            except (tk.TclError, AttributeError):
                pass
            self.var_status.set("正在停止（当前影片立即停止；正在移动的大文件会取消并保留源文件）…")
            self._log("已请求停止批量任务：当前影片立即中止，移动中的文件会取消复制并保留源文件…")

    def toggle_pause_batch(self) -> None:
        """批量任务暂停 / 继续：在每部影片之间与跨盘复制分块之间生效，不丢失进度。"""
        if not (self._busy and self._batch_running):
            return
        if self._pause_event.is_set():
            self._pause_event.clear()
            try:
                self.btn_pause.configure(text="暂停")
            except tk.TclError:
                pass
            self.var_status.set("已继续批量任务…")
            self._log("已继续批量任务")
        else:
            self._pause_event.set()
            try:
                self.btn_pause.configure(text="继续")
            except tk.TclError:
                pass
            self.var_status.set("批量任务已暂停（当前影片到安全点后暂停；移动中的文件在分块间暂停）")
            self._log("已暂停批量任务：当前影片处理到安全点后暂停，移动中的文件在分块间暂停；点击“继续”恢复")

    # ------------------------------------------------------------------ 批量页人工确认
    def confirm_batch_scrape(self) -> None:
        if self._busy or self._batch_running:
            return
        task = self._selected_task()
        if task is None:
            messagebox.showinfo("提示", "请先在左侧任务列表中选中一个待确认的影片")
            return
        if task.get("status") != STATUS_CONFIRM:
            messagebox.showinfo("提示", "该影片当前状态为“%s”，无需在此确认" % STATUS_LABELS.get(task.get("status") or "", task.get("status") or ""))
            return
        selection = self.cand_tree.selection()
        if not selection:
            messagebox.showinfo("提示", "请先在右侧候选中选中一条匹配结果")
            return
        try:
            idx = int(selection[0])
            candidate = self._cand_items[idx]
        except (ValueError, IndexError):
            return
        out = self.current_output_dir()
        if not out:
            messagebox.showwarning("提示", "请先在“设置”页设置整理输出目录")
            return
        try:
            provider = self.make_worker_provider()
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("数据源不可用", str(exc))
            return
        task_id = int(task["id"])
        lock_nfo = bool(self.var_lock_nfo.get())
        crop_poster_from_fanart = bool(self.var_crop_from_fanart.get())
        poster_watermark = self.app_config.library
        actor_aliases = dict(self.app_config.actor_aliases)
        nfo_filter = self.current_nfo_filter()
        self._busy = True
        self.var_status.set("正在刮削并整理：%s …" % candidate.title)
        self._update_action_state()

        def worker():
            try:
                res = pipeline.scrape_candidate(
                    self.store, provider, task_id, candidate, out,
                    on_event=self._pipeline_event,
                    conflict_resolver=self._resolve_conflict,
                    actor_aliases=actor_aliases,
                    lock_nfo=lock_nfo,
                    crop_poster_from_fanart=crop_poster_from_fanart, poster_watermark=poster_watermark,
                    translation=self.app_config.translation,
                    nfo_filter=nfo_filter,
                )
            except Exception as exc:  # noqa: BLE001
                res = {"ok": False, "error": str(exc)}
            self.q.put(("batch_confirm_done", res))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_batch_confirm_done(self, res: Dict[str, Any]) -> None:
        self._busy = False
        if res.get("ok"):
            task = res.get("task") or {}
            self._log("人工确认刮削成功：%s → %s" % (Path(task.get("video_path") or "").name, task.get("output_path") or ""))
            self.var_status.set("整理成功")
        elif res.get("skipped"):
            self._log("人工确认刮削：目标目录已存在，已跳过该影片（源文件保留）")
            self.var_status.set("已跳过")
        else:
            err = res.get("error") or "未知错误"
            self._log("人工确认刮削失败：%s" % err)
            self.var_status.set("整理失败")
            messagebox.showwarning("刮削失败", err)
        self._candidate_cache.pop(self._selected_task_id, None)
        self.refresh_all()
        self._update_action_state()

    def skip_task(self) -> None:
        if self._busy or self._batch_running:
            return
        task = self._selected_task()
        if task is None or task.get("status") != STATUS_CONFIRM:
            return
        self.store.update_task(int(task["id"]), status=STATUS_SKIPPED, stage="已跳过",
                               failure_reason="", error_detail="")
        self._candidate_cache.pop(int(task["id"]), None)
        self._log("已跳过［%s］" % Path(task["video_path"]).name)
        self.refresh_all()

    # ------------------------------------------------------------------ 演员页
    def refresh_actors(self) -> None:
        try:
            selected = self.actor_tree.selection()
            keep = selected[0] if selected else self._selected_actor
            actors = self.store.actors()
            self.actor_tree.delete(*self.actor_tree.get_children())
            for a in actors:
                self.actor_tree.insert("", "end", iid=str(a["actor"]),
                                       values=(a["actor"], a["count"], a.get("latest") or ""))
            if keep and self.actor_tree.exists(str(keep)):
                self.actor_tree.selection_set(str(keep))
                self._selected_actor = str(keep)
                self._refresh_actor_movies(str(keep))
            else:
                self._selected_actor = ""
                self.actor_movie_tree.delete(*self.actor_movie_tree.get_children())
                self.var_actor_info.set("共 %d 位演员。选择左侧演员查看其影片。" % len(actors))
        except tk.TclError:
            pass

    def _on_actor_select(self, _event=None) -> None:
        sel = self.actor_tree.selection()
        if not sel:
            return
        self._selected_actor = sel[0]
        self._refresh_actor_movies(self._selected_actor)

    def _refresh_actor_movies(self, actor: str) -> None:
        try:
            self.actor_movie_tree.delete(*self.actor_movie_tree.get_children())
            rows = self.store.movies_by_actor(actor)
            for i, row in enumerate(rows):
                self.actor_movie_tree.insert(
                    "", "end", iid=str(i),
                    values=(row.get("movie_title") or row.get("matched_title") or "",
                            row.get("code") or "", row.get("output_path") or "", row.get("updated_at") or ""),
                )
            actor_dir = Path(self.current_output_dir()) / actor if self.current_output_dir() else None
            self.var_actor_info.set("演员：%s ｜ 影片 %d 部 ｜ 目录：%s" % (
                actor, len(rows), actor_dir if actor_dir else "（未设置输出目录）"))
        except tk.TclError:
            pass

    def open_actor_dir(self) -> None:
        if not self._selected_actor:
            messagebox.showinfo("提示", "请先选择一位演员")
            return
        out = self.current_output_dir()
        if not out:
            messagebox.showinfo("提示", "尚未设置输出目录")
            return
        open_in_explorer(Path(out) / self._selected_actor)

    def open_actor_movie_dir(self) -> None:
        sel = self.actor_movie_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选择一部影片")
            return
        row = self.store.movies_by_actor(self._selected_actor)[int(sel[0])]
        output = row.get("output_path") or ""
        if output:
            open_in_explorer(Path(output).parent)
        else:
            messagebox.showinfo("提示", "该影片没有记录输出路径")

    # ------------------------------------------------------------------ 失败任务页
    def _on_fail_filter_change(self, _event=None) -> None:
        """失败原因筛选下拉框变化：全部（N）或 “原因（n）”。"""
        text = str(self.var_fail_filter.get() or "").strip()
        if text.startswith("全部"):
            self._fail_filter_reason = ""
        else:
            self._fail_filter_reason = text.rsplit("（", 1)[0].strip()
        self.refresh_failures()

    def refresh_failures(self) -> None:
        try:
            keep = set(self.fail_tree.selection())
            counts = self.store.failure_counts()
            self._fail_counts = counts
            total = sum(counts.values())
            if self._fail_filter_reason and self._fail_filter_reason not in counts:
                self._fail_filter_reason = ""
            values = ["全部（%d）" % total] + ["%s（%d）" % (r, n) for r, n in counts.items()]
            self.fail_filter_box.configure(values=values)
            if self._fail_filter_reason:
                self.var_fail_filter.set("%s（%d）" % (
                    self._fail_filter_reason, counts.get(self._fail_filter_reason, 0)))
            else:
                self.var_fail_filter.set("全部（%d）" % total)
            rows_all = self.store.failure_tasks()
            if self._fail_filter_reason:
                rows = [t for t in rows_all
                        if (t.get("failure_reason") or "未分类") == self._fail_filter_reason]
            else:
                rows = rows_all
            self._failure_tasks = rows
            self.fail_tree.delete(*self.fail_tree.get_children())
            for t in rows:
                iid = str(t["id"])
                color = STATUS_COLORS.get(t.get("status") or "", "#333333")
                self.fail_tree.insert(
                    "", "end", iid=iid, tags=(color,),
                    values=(
                        Path(t["video_path"]).name,
                        t.get("video_path") or "",
                        t.get("code") or "",
                        t.get("failure_reason") or "",
                        t.get("updated_at") or "",
                        STATUS_LABELS.get(t.get("status") or "", t.get("status") or ""),
                        t.get("provider") or "",
                    ),
                )
            for iid in keep:
                if self.fail_tree.exists(iid):
                    self.fail_tree.selection_add(iid)
            if not rows_all:
                self.var_fail_info.set("暂无失败任务。")
            elif not rows:
                self.var_fail_info.set("当前筛选（%s）下没有任务；共 %d 个失败 / 未匹配 / 待确认任务。" % (
                    self._fail_filter_reason, total))
            else:
                groups = "，".join("%s %d" % (r, n) for r, n in counts.items())
                self.var_fail_info.set(
                    "显示 %d / 共 %d 个失败 / 未匹配 / 待确认任务。按原因分组：%s。"
                    "失败影片保留在原位置；双击打开补刮窗口，右键可复制详情。" % (len(rows), total, groups))
        except tk.TclError:
            pass
        self._update_action_state()

    def _selected_failure_ids(self) -> List[int]:
        ids: List[int] = []
        for iid in self.fail_tree.selection():
            try:
                ids.append(int(iid))
            except ValueError:
                pass
        return ids

    def _selected_failure_task(self) -> Optional[Dict[str, Any]]:
        ids = self._selected_failure_ids()
        if not ids:
            return None
        return self.store.get(ids[0])

    def _on_fail_double_click(self, event=None) -> None:
        self.open_retry_dialog("search")

    def open_retry_dialog(self, mode: str = "search") -> Optional[RetryDialog]:
        task = self._selected_failure_task()
        if task is None:
            messagebox.showinfo("提示", "请先在失败任务列表中选中一部影片")
            return None
        dialog = RetryDialog(self, task, mode=mode)
        try:
            dialog.focus_set()
        except tk.TclError:
            pass
        return dialog

    def retry_selected_failures(self) -> None:
        if self._busy or self._batch_running:
            return
        ids = self._selected_failure_ids()
        if not ids:
            messagebox.showinfo("提示", "请先在失败任务列表中选中要重试的影片（按住 Ctrl/Shift 可多选）")
            return
        self._start_retry_ids(ids)

    def retry_network_failures(self) -> None:
        """一键重试全部“网络连接失败”的任务（不影响其它失败原因的影片）。"""
        if self._busy or self._batch_running:
            return
        ids = [int(t["id"]) for t in self.store.failure_tasks()
               if t.get("failure_reason") == FAIL_NETWORK]
        if not ids:
            messagebox.showinfo("提示", "当前没有“%s”的任务。" % FAIL_NETWORK)
            return
        self._log("重试全部网络类失败任务：共 %d 个" % len(ids))
        self._start_retry_ids(ids)

    def _start_retry_ids(self, ids: List[int]) -> None:
        out = self.current_output_dir()
        if not out:
            messagebox.showwarning("提示", "请先在“设置”页设置整理输出目录")
            return
        try:
            provider = self.make_provider()
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("数据源不可用", str(exc))
            return
        self._busy = True
        self._batch_running = True
        self._last_dashboard_stats = 0.0
        self._stop_event.clear()
        self._pause_event.clear()
        try:
            self.btn_pause.configure(text="暂停")
        except (tk.TclError, AttributeError):
            pass
        self._last_summary = None
        self.var_status.set("正在批量重试 %d 个任务…" % len(ids))
        self._update_action_state()
        self._log("开始批量重试 %d 个失败/待确认任务（数据源：%s）" % (len(ids), provider.display_name or provider.key))
        lock_nfo = bool(self.var_lock_nfo.get())
        crop_poster_from_fanart = bool(self.var_crop_from_fanart.get())
        poster_watermark = self.app_config.library
        actor_aliases = dict(self.app_config.actor_aliases)
        nfo_filter = self.current_nfo_filter()

        def worker():
            try:
                try:
                    from .operations import OperationJournal
                    journal = OperationJournal(self.store)
                except Exception:  # noqa: BLE001
                    journal = None
                summary = pipeline.process_task_ids(
                    self.store, provider, ids, out,
                    stop_event=self._stop_event, on_event=self._pipeline_event,
                    conflict_resolver=self._resolve_conflict,
                    actor_aliases=actor_aliases,
                    lock_nfo=lock_nfo,
                    crop_poster_from_fanart=crop_poster_from_fanart, poster_watermark=poster_watermark,
                    pause=self._pause_event,
                    journal=journal,
                    translation=self.app_config.translation,
                    nfo_filter=nfo_filter,
                )
                self.q.put(("retry_done", summary))
            except Exception as exc:  # noqa: BLE001
                self.q.put(("batch_error", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def open_failure_source_dir(self) -> None:
        task = self._selected_failure_task()
        if task is None:
            messagebox.showinfo("提示", "请先在失败任务列表中选中一部影片")
            return
        path = Path(task["video_path"])
        open_in_explorer(path if path.exists() else path.parent)

    def open_selected_source_dir(self) -> None:
        """定位当前选中任务的影片目录：已整理优先打开目标目录，否则打开源视频所在目录。"""
        task = self._selected_task()
        if task is None:
            messagebox.showinfo("提示", "请先在任务列表中选中一部影片")
            return
        target = task_explorer_target(task)
        if target is None:
            messagebox.showwarning("提示", "未找到该影片的文件或所在目录：%s" % (task.get("video_path") or ""))
            return
        open_in_explorer(target)

    def show_field_sources(self) -> None:
        """只读查看选中任务关联作品的字段来源、采用值、采用原因与冲突。"""
        task = self._selected_task()
        if task is None:
            messagebox.showinfo("提示", "请先在任务列表中选中一部影片")
            return
        wid = str(task.get("work_id") or "").strip()
        if not wid:
            messagebox.showinfo("提示", "该任务尚未关联作品，暂无字段来源记录")
            return
        try:
            work = workstore.load_work(self.store, wid)
        except Exception as exc:  # noqa: BLE001 - 只读查看失败不改动任何数据
            messagebox.showwarning("提示", "读取字段来源失败：%s" % exc)
            return
        if work is None:
            messagebox.showinfo("提示", "未找到作品记录：%s" % wid)
            return

        report = work.merge_report or {}
        fields = report.get("fields") or {}
        conflicts = report.get("conflicts") or {}
        lines: List[str] = [
            "作品：%s" % (work.title or "（无标题）"),
            "work_id：%s" % wid,
            "番号：%s    数据源：%s" % (work.number or "（无）", "、".join(report.get("providers") or []) or "（无）"),
            "规则摘要：%s" % (report.get("rules_digest") or "（无）"),
            "",
            "== 最终采用值与采用原因 ==",
        ]
        if fields:
            for fld in sorted(fields):
                item = fields.get(fld) or {}
                lines.append("[%s] 采用=%s  来源=%s  原因=%s" % (
                    fld, item.get("selected"), item.get("selected_provider") or "（无）",
                    item.get("reason") or "（未记录）"))
                for src in item.get("sources") or []:
                    lines.append("    · %s(p%s)：%s%s" % (
                        src.get("provider"), src.get("priority"), src.get("value"),
                        "  ← 采用" if src.get("selected") else ""))
        else:
            lines.append("（无合并报告，单源任务可在下方查看原始字段来源）")
        lines.extend(["", "== 冲突记录 =="])
        if conflicts:
            for fld, values in conflicts.items():
                lines.append("%s：%s" % (fld, values))
        else:
            lines.append("（无冲突）")
        lines.extend(["", "== 各源原始值（field_sources） =="])
        for fld in sorted(work.field_sources):
            lines.append("[%s]" % fld)
            for src in work.field_sources[fld]:
                lines.append("    · %s(p%s)：%s" % (src.provider, src.priority, src.value))
        if not work.field_sources:
            lines.append("（无）")

        win = tk.Toplevel(self)
        win.title("字段来源与冲突（只读）")
        win.geometry("860x620")
        text = tk.Text(win, wrap="none")
        scroll = ttk.Scrollbar(win, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        text.insert("1.0", "\n".join(lines))
        text.configure(state="disabled")
        ttk.Button(win, text="关闭", command=win.destroy).pack(fill="x", pady=6)

    def _failure_detail_text(self, task: Dict[str, Any]) -> str:
        return (
            "原始视频文件名：%s\n原始文件路径：%s\n识别番号：%s\n失败原因：%s\n当前状态：%s\n"
            "失败时间：%s\n最近数据源：%s\n搜索关键词：%s\n匹配影片：%s\n错误详情：%s" % (
                Path(task["video_path"]).name, task["video_path"], task.get("code") or "（无）",
                task.get("failure_reason") or "（无）",
                STATUS_LABELS.get(task.get("status") or "", task.get("status") or ""),
                task.get("updated_at") or "", task.get("provider") or "（无）",
                task.get("query") or "（无）", task.get("matched_title") or "（无）",
                task.get("error_detail") or "（无）",
            )
        )

    def show_failure_detail(self) -> None:
        task = self._selected_failure_task()
        if task is None:
            messagebox.showinfo("提示", "请先在失败任务列表中选中一部影片")
            return
        messagebox.showinfo("错误详情", self._failure_detail_text(task))

    def copy_failure_detail(self) -> None:
        """复制选中失败任务的错误详情到剪贴板。"""
        task = self._selected_failure_task()
        if task is None:
            messagebox.showinfo("提示", "请先在失败任务列表中选中一部影片")
            return
        text = self._failure_detail_text(task)
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
            self.update_idletasks()
        except tk.TclError as exc:
            messagebox.showwarning("提示", "复制失败：%s" % exc)
            return
        self.var_status.set("已复制错误详情：%s" % Path(task["video_path"]).name)
        self._log("已复制错误详情：%s" % Path(task["video_path"]).name)

    def _on_fail_context_menu(self, event) -> None:
        try:
            iid = self.fail_tree.identify_row(event.y)
        except tk.TclError:
            iid = ""
        if not iid:
            return
        if iid not in self.fail_tree.selection():
            self.fail_tree.selection_set(iid)
            self.fail_tree.focus(iid)
        self._update_action_state()
        try:
            self.fail_menu.tk_popup(int(event.x_root), int(event.y_root))
        finally:
            try:
                self.fail_menu.grab_release()
            except tk.TclError:
                pass

    def export_failures_csv(self) -> None:
        """把当前（筛选后）失败任务列表导出为 CSV（UTF-8 BOM，Excel 直接打开不乱码）。"""
        rows = list(self._failure_tasks)
        if not rows:
            messagebox.showinfo("提示", "当前列表没有可导出的失败任务")
            return
        default_name = "失败任务_%s.csv" % datetime.now().strftime("%Y%m%d_%H%M%S")
        initial = str(self.current_output_dir() or "")
        path = filedialog.asksaveasfilename(
            title="导出失败任务 CSV", defaultextension=".csv", initialfile=default_name,
            initialdir=initial if (initial and Path(initial).is_dir()) else None,
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            count = export_failures_csv_file(path, rows)
        except OSError as exc:
            messagebox.showerror("导出失败", "无法写入文件：%s" % exc)
            return
        scope = ("原因=%s" % self._fail_filter_reason) if self._fail_filter_reason else "全部"
        self._log("已导出失败任务 %d 条（%s）到：%s" % (count, scope, path))
        self.var_status.set("已导出 %d 条失败任务到 %s" % (count, Path(path).name))

    # ------------------------------------------------------------------ 手动搜索（旧版能力）
    def _start_preview(self, item: SearchResult, ctx: str) -> None:
        url = item.image or ""
        self._preview_ctx[ctx] = item.id
        self._set_preview_source(ctx, source_url=url,
                                 task=self._selected_task() if ctx == "batch" else None)
        if not url:
            self._set_preview_image(ctx, None, "无封面" if ctx == "batch" else "封面预览")
            return
        cached = self._image_cache.get(url)
        if cached is not None:
            self._set_preview_image(ctx, cached)
            return
        self._set_preview_image(ctx, None, text="封面加载中…")
        try:
            provider = self.make_provider(item.provider or None)
        except Exception:  # noqa: BLE001
            return

        def worker():
            try:
                raw = provider.download_image(url)
                image = decode_image(raw)
                if image is not None:
                    self.q.put(("preview", (ctx, item.id, url, image)))
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _handle_preview(self, payload) -> None:
        ctx, item_id, url, image = payload
        self._image_cache[url] = image
        if ctx == "batch" and self._batch_preview_final_id == str(item_id):
            return
        if self._preview_ctx.get(ctx) == item_id:
            self._set_preview_image(ctx, image)

    def _set_preview_image(self, ctx: str, image, text: str = "封面预览") -> None:
        label = self.lbl_cover1 if ctx == "tab1" else self.lbl_cover2
        sources = getattr(self, "_preview_sources", None)
        if sources is None:
            sources = self._preview_sources = {}
        info = sources.setdefault(ctx, {})
        info["image"] = image
        try:
            if image is None:
                label.configure(image="", text=text, cursor="arrow")
                self._preview_photos.pop(ctx, None)
                return
            max_w, max_h = (220, 310) if ctx == "tab1" else (140, 200)
            thumb = image.copy()
            thumb.thumbnail((max_w, max_h))
            photo = ImageTk.PhotoImage(thumb)
            self._preview_photos[ctx] = photo
            label.configure(image=photo, text="", cursor="hand2")
        except tk.TclError:
            pass

    def _set_preview_source(self, ctx: str, *, source_url: str = "",
                            poster_path: str = "", task=None) -> None:
        info = self._preview_sources.setdefault(ctx, {})
        info["source_url"] = str(source_url or "")
        info["poster_path"] = str(poster_path or "")
        info["task"] = task

    def _clear_preview(self, ctx: str) -> None:
        self._preview_ctx[ctx] = None
        self._preview_sources.pop(ctx, None)
        self._set_preview_image(ctx, None)

    # ------------------------------------------------------------------ Poster 手工裁切
    def _poster_crop_source_image(self, info: Dict[str, Any]):
        """手工裁切原图：已整理影片优先取无水印、未裁切的干净底图。"""
        poster_path = str(info.get("poster_path") or "")
        if poster_path:
            try:
                clean = watermark_original_path(poster_path)
                if clean.is_file():
                    orig = load_image_file(clean)
                    if orig is not None:
                        return orig
            except OSError:
                pass
        return info.get("image")

    def _poster_target_info(self, ctx: str):
        """返回当前预览对应的 (poster_path, video_path, source_url)。"""
        info = self._preview_sources.get(ctx, {})
        poster_path = str(info.get("poster_path") or "")
        task = info.get("task") or self._selected_task()
        if not poster_path and task:
            out = str(task.get("output_path") or "")
            if out:
                base = Path(out)
                base = base if base.is_dir() else base.parent
                candidate = base / "poster.jpg"
                if candidate.is_file():
                    poster_path = str(candidate)
        video_path = str((task or {}).get("video_path") or "")
        source_url = str(info.get("source_url") or "")
        if not source_url and poster_path:
            source_url = "derived:local:" + poster_path
        return poster_path, video_path, source_url

    def _poster_watermark_resolution_text(self, probe_source: str) -> str:
        """获取用于右下角分辨率角标的简短规格（优先复用已登记媒体宽高）。"""
        if not probe_source:
            return ""
        try:
            st = Path(probe_source).stat()
            cache_key = (str(probe_source), int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            cache_key = (str(probe_source), 0, 0)
        cached_text = self._resolution_text_cache.get(cache_key)
        if cached_text:
            return cached_text
        text = ""
        try:
            row = None
            try:
                row = self.store.query_one(
                    "SELECT width, height FROM media_files WHERE path=?", (str(probe_source),)
                )
            except Exception:  # noqa: BLE001
                row = None
            if row and int(row.get("width") or 0) > 0 and int(row.get("height") or 0) > 0:
                text = poster_watermarks.resolution_label(row["width"], row["height"])
            else:
                from .media_info import probe_video
                probe = probe_video(probe_source, timeout=5.0)
                if probe.ok:
                    text = poster_watermarks.resolution_label(probe.width, probe.height)
        except Exception:  # noqa: BLE001
            text = ""
        if text:
            cache = self._resolution_text_cache
            cache[cache_key] = text
            while len(cache) > 64:
                cache.pop(next(iter(cache)))
        return text

    def _poster_crop_default_watermark(self, probe_source: str = "") -> dict:
        """弹窗打开时预填当前设置页应有的水印状态（便于直接勾选/取消覆盖）。"""
        wm_cfg = poster_watermarks.poster_watermark_from_settings(self.app_config.library)
        base_labels = None
        try:
            if probe_source:
                from .video_attributes import attributes_for_video
                base_labels = attributes_for_video(probe_source).watermark_labels
        except Exception:  # noqa: BLE001
            base_labels = None
        quick = poster_watermarks.resolve_watermark_labels(
            Path(probe_source or "").stem, wm_cfg, base_labels=base_labels
        )
        return {
            "custom_text": "",
            "quick_labels": quick,
            "resolution": bool(wm_cfg.get("resolution")),
        }

    def _write_cropped_poster_to_library(self, poster_path: str, final_img,
                                         video_path: str = "",
                                         watermark_override: Optional[dict] = None) -> None:
        """手工裁切后立即更新已整理影片的 poster.jpg；旧文件备份，干净底图保留原图。"""
        target = Path(poster_path)
        try:
            try:
                backup_dir = cache_dir() / "poster_backups"
                if target.is_file():
                    backup_dir.mkdir(parents=True, exist_ok=True)
                    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                    shutil.copy2(target, backup_dir / ("%s_%s.jpg" % (target.stem, stamp)))
            except OSError as exc:  # noqa: BLE001
                self._log("备份旧 Poster 失败（仍继续写入）：%s" % exc)
            clean_path = watermark_original_path(target)
            orig_clean = load_image_file(clean_path) if clean_path.is_file() else None
            probe_source = video_path or str(target)
            if watermark_override is not None:
                wm = poster_crops.normalize_watermark(watermark_override)
                labels = wm["quick_labels"]
                custom_text = wm["custom_text"]
                want_resolution = wm["resolution"]
            else:
                labels = []
                try:
                    from .video_attributes import attributes_for_video
                    base = attributes_for_video(probe_source)
                    labels = poster_watermarks.resolve_watermark_labels(
                        Path(probe_source).stem,
                        poster_watermarks.poster_watermark_from_settings(self.app_config.library),
                        base_labels=base.watermark_labels,
                    )
                except Exception:  # noqa: BLE001
                    labels = []
                custom_text = ""
                want_resolution = bool(
                    getattr(self.app_config.library, "poster_watermark_resolution", False)
                )
            res_text = self._poster_watermark_resolution_text(probe_source) if want_resolution else ""
            custom_list = poster_watermarks.parse_custom_labels(custom_text)
            save_poster_with_watermark(final_img, target, labels, resolution=res_text,
                                       custom_text=custom_list)
            if orig_clean is not None:
                save_jpeg(orig_clean, clean_path)
            shown = labels + custom_list + ([res_text] if res_text else [])
            self._log("已按手工裁切重新生成最终 Poster：%s（水印：%s）" % (
                target.name, " + ".join(shown) or "无"))
        except Exception as exc:  # noqa: BLE001
            self._log("手工裁切写入 Poster 失败（旧文件保留）：%s" % exc)
            messagebox.showwarning("写入失败", "无法更新 Poster：%s" % exc, parent=self)

    def _open_poster_crop_dialog(self, ctx: str) -> None:
        """点击封面预览打开原图裁切编辑器；保存后自动生成最终 Poster。"""
        info = self._preview_sources.get(ctx, {})
        image = self._poster_crop_source_image(info)
        if image is None:
            messagebox.showinfo("提示", "当前没有可裁切的封面原图，请等待封面加载完成。", parent=self)
            return
        poster_path, video_path, source_url = self._poster_target_info(ctx)
        saved = poster_crops.get_manual_crop(source_url) if source_url else None
        initial_box = saved["box"] if saved else None
        aspect = saved["aspect"] if saved else ""  # 无记录时由裁切弹窗按竖版海报/宽图决定默认比例
        initial_watermark = (saved.get("watermark") if saved else None) or \
            self._poster_crop_default_watermark(video_path or poster_path or source_url)

        def on_save(box, aspect_label, watermark):
            if source_url:
                poster_crops.save_manual_crop(source_url, box, aspect_label,
                                              watermark=watermark)
            cropped = crop_poster_by_box(image, box)
            if cropped is None:
                return
            wm = poster_crops.normalize_watermark(watermark)
            res_text = self._poster_watermark_resolution_text(
                video_path or poster_path or ""
            ) if wm["resolution"] else ""
            custom_list = poster_watermarks.parse_custom_labels(wm["custom_text"])
            preview = apply_poster_watermark(cropped, wm["quick_labels"],
                                             resolution=res_text, custom_text=custom_list)
            self._set_preview_image(ctx, preview)
            if poster_path:
                self._write_cropped_poster_to_library(poster_path, cropped, video_path,
                                                      watermark_override=wm)
            shown = wm["quick_labels"] + custom_list + ([res_text] if res_text else [])
            self.var_status.set("已保存手工裁切与自定义水印，最终 Poster 已生成")
            self._log("已保存 Poster 手工裁切区域（比例：%s；水印：%s；原图未修改）" % (
                aspect_label, " + ".join(shown) or "无"))

        def on_reset():
            if source_url:
                poster_crops.delete_manual_crop(source_url)
            self._set_preview_image(ctx, image)
            if poster_path:
                try:
                    clean = watermark_original_path(Path(poster_path))
                    base = load_image_file(clean) if clean.is_file() else image
                except OSError:
                    base = image
                self._write_cropped_poster_to_library(poster_path, base, video_path)
            self.var_status.set("已恢复原始 Poster（不裁切）")
            self._log("已清除 Poster 手工裁切区域与自定义水印，恢复数据源原图")

        PosterCropDialog(self, image, initial_box=initial_box, aspect=aspect,
                         watermark=initial_watermark, source_url=source_url,
                         on_save=on_save, on_reset=on_reset)

    def do_search1(self) -> None:
        if self._busy:
            return
        kw = self.var_query.get().strip()
        if not kw:
            messagebox.showinfo("提示", "请输入片名 / 导演 / 演员等关键词")
            return
        self._last_kw = kw
        self._search_seq += 1
        seq = self._search_seq
        try:
            provider = self.make_provider()
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("数据源不可用", str(exc))
            return
        self.tree1.delete(*self.tree1.get_children())
        self._tab1_results = []
        self._clear_preview("tab1")
        self.var_info1.set("正在搜索…")
        self._busy = True
        self.var_status.set("正在搜索（%s）：%s …" % (provider.display_name or provider.key, kw))
        self._update_action_state()

        def worker():
            try:
                results = provider.search(kw)
                self.q.put(("search1_done", (seq, results, None)))
            except Exception as exc:  # noqa: BLE001
                self.q.put(("search1_done", (seq, [], str(exc))))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_search1_done(self, payload) -> None:
        seq, results, error = payload
        if seq != self._search_seq:
            return
        self._busy = False
        if error:
            self._log("搜索失败：" + error)
            self.var_info1.set("搜索失败：" + error)
            messagebox.showwarning("搜索失败", error)
        else:
            self._tab1_results = results
            for i, item in enumerate(results):
                self.tree1.insert(
                    "", "end", tags=(str(i),),
                    values=(item.title, item.year, item.kind_label, item.sub_title, item.url),
                )
            self._log("搜索“%s”完成：%d 条结果（需人工选择）" % (self._last_kw, len(results)))
            if results:
                self.var_info1.set("共 %d 条结果，请在左侧列表中人工选择一条。" % len(results))
            else:
                self.var_info1.set("未搜索到结果，请尝试更换关键词。")
        self.var_status.set("就绪")
        self._update_action_state()

    def _on_tree1_select(self, _event=None) -> None:
        selection = self.tree1.selection()
        if not selection:
            self._update_action_state()
            return
        idx = int(self.tree1.item(selection[0], "tags")[0])
        item = self._tab1_results[idx]
        self.var_info1.set(self._candidate_info(item))
        self._start_preview(item, "tab1")
        self._update_action_state()

    def _candidate_info(self, item: SearchResult) -> str:
        lines = ["标题：%s" % item.title]
        if item.year:
            lines.append("年份：%s" % item.year)
        lines.append("类型：%s" % item.kind_label)
        if item.sub_title and item.sub_title != item.title:
            lines.append("副标题：%s" % item.sub_title)
        if item.episode:
            lines.append("集数：%s" % item.episode)
        extra = item.extra if isinstance(getattr(item, "extra", None), dict) else {}
        if item.provider:
            lines.append("来源：%s（%s）" % (item.provider, item.provider_display or item.provider))
        if "_match_score" in extra:
            lines.append("匹配评分：%s（%s）%s" % (
                extra.get("_match_score"), extra.get("_match_decision") or "",
                ("；冲突：" + str(extra.get("_match_conflict"))) if extra.get("_match_conflict") else ""))
        lines.append("详情页：%s" % item.url)
        return "\n".join(lines)

    def _open_selected(self, tree: "ttk.Treeview", items: List[SearchResult]) -> None:
        selection = tree.selection()
        if not selection:
            return
        try:
            idx = int(tree.item(selection[0], "tags")[0])
            url = items[idx].url or ""
        except (ValueError, IndexError):
            return
        if url:
            webbrowser.open(url)

    def scrape_tab1(self) -> None:
        if self._busy:
            return
        selection = self.tree1.selection()
        if not selection:
            messagebox.showinfo("提示", "请先在搜索结果中选中一条")
            return
        item = self._tab1_results[int(self.tree1.item(selection[0], "tags")[0])]
        initial = self.current_output_dir() or None
        folder = filedialog.askdirectory(title="选择输出目录（NFO 和图片将写入该目录）", initialdir=initial)
        if not folder:
            return
        try:
            provider = self.make_provider()
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("数据源不可用", str(exc))
            return
        self._busy = True
        self.var_status.set("正在抓取详情并写入：%s …" % item.title)
        self._update_action_state()
        crop_poster_from_fanart = bool(self.var_crop_from_fanart.get())
        nfo_filter = self.current_nfo_filter()

        def worker():
            try:
                meta = fetch_meta(provider, item.id)
                plan = plan_outputs(folder, meta.display_title())
                existing = existing_assets(plan)
                overwrite = False
                if existing:
                    mode = self._ask_conflict(existing, allow_remember=False)
                    if mode == "cancel":
                        self.q.put(("log", "已取消写入"))
                        return
                    overwrite = (mode == "overwrite")
                result = write_assets(provider, meta, folder, overwrite=overwrite,
                                      log=self._emit_log,
                                      crop_poster_from_fanart=crop_poster_from_fanart,
                                      nfo_filter=nfo_filter)
                self.q.put(("log", "刮削完成：%s → %s（写入 %d，保留 %d，缺失 %d）" % (
                    result.plan.base_name, folder, len(result.written), len(result.skipped), len(result.missing))))
            except Exception as exc:  # noqa: BLE001
                self.q.put(("log", "刮削失败：" + str(exc)))
                self.q.put(("error", "刮削失败：" + str(exc)))
            finally:
                self.q.put(("op_done", None))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_op_done(self, _payload) -> None:
        self._busy = False
        self.var_status.set("就绪")
        self._update_action_state()

    def _handle_conflict(self, payload) -> None:
        files, allow_remember, event, holder = payload
        try:
            dialog = ConflictDialog(self, files, allow_remember)
            holder["choice"] = dialog.choice
            holder["remember"] = dialog.remember
        finally:
            event.set()

    def _ask_conflict(self, files: List[Path], allow_remember: bool) -> str:
        if allow_remember and self._conflict_remember:
            return self._conflict_remember
        event = threading.Event()
        holder: Dict[str, Any] = {}
        self.q.put(("conflict", ([str(f) for f in files], allow_remember, event, holder)))
        event.wait()
        if allow_remember and holder.get("remember"):
            self._conflict_remember = holder.get("choice")
        return holder.get("choice") or "cancel"

    # ------------------------------------------------------------------ 整理目标目录冲突（工作线程 -> 主线程弹窗）
    def _resolve_dir_conflict_dialog(self, info: Dict[str, Any]) -> str:
        """在工作线程等待期间由主线程弹出目录冲突对话框，返回 overwrite/suffix/skip/fail。"""
        dialog = DirConflictDialog(self, info)
        return dialog.decision or "fail"

    def _resolve_conflict(self, info: Dict[str, Any]) -> str:
        """流水线冲突回调（可能运行在工作线程）：投递到主线程弹窗并等待用户选择。"""
        event = threading.Event()
        holder: Dict[str, Any] = {}
        pending = (info, event, holder)
        self._pending_conflicts.append(pending)
        try:
            self.q.put(("dir_conflict", pending))
            event.wait()
        finally:
            try:
                self._pending_conflicts.remove(pending)
            except ValueError:
                pass
        return str(holder.get("decision") or "fail")

    def _handle_dir_conflict(self, payload) -> None:
        _info, event, holder = payload
        decision = "fail"
        try:
            decision = self._resolve_dir_conflict_dialog(_info)
        except Exception as exc:  # noqa: BLE001
            self._log("目标目录冲突选择异常，按暂不处理：%s" % exc)
            decision = "fail"
        finally:
            holder["decision"] = decision
            event.set()

    def _release_pending_conflicts(self) -> None:
        for _info, event, holder in list(self._pending_conflicts):
            holder.setdefault("decision", "fail")
            event.set()
        self._pending_conflicts.clear()

    # ------------------------------------------------------------------ 数据源切换
    def _on_provider_changed(self, _event=None) -> None:
        if self._busy:
            old = self._key_to_display.get(self.app_config.provider, self.app_config.provider)
            self.var_provider.set(old)
            messagebox.showinfo("提示", "当前有任务在运行，请等待结束后再切换数据源")
            return
        # 先收集切换前（表单上的 _options_provider_key 仍是旧数据源）的参数，再保存
        self._collect_provider_options()
        key = self.current_provider_key()
        self._save_config()
        try:
            cls = get_provider_class(key)
            self._log("默认数据源已切换为：%s (%s)" % (cls.display_name or key, key))
        except Exception as exc:  # noqa: BLE001
            self._log("切换数据源失败：%s" % exc)
        self._build_provider_options_form()

    # ------------------------------------------------------------------ 刷新 / 状态
    def open_output_dir(self) -> None:
        out = self.current_output_dir()
        if not out:
            messagebox.showinfo("提示", "尚未设置输出目录，请先到“设置”页设置")
            self.notebook.select(self.tab_settings)
            return
        Path(out).mkdir(parents=True, exist_ok=True)
        open_in_explorer(out)

    def refresh_all(self) -> None:
        self._dashboard_dirty = False
        self._failures_dirty = False
        self._actors_dirty = False
        self._refresh_dashboard()
        self._last_failures_refresh = time.monotonic()
        self._last_actors_refresh = self._last_failures_refresh
        self.refresh_batch_tree()
        self.refresh_failures()
        self.refresh_actors()
        self._update_path_summaries()
        self._refresh_cache_info()
        self._update_action_state()

    def _update_action_state(self) -> None:
        busy = self._busy
        try:
            self.btn_start.configure(state="disabled" if busy else "normal")
            self.btn_stop.configure(state="normal" if (busy and self._batch_running) else "disabled")
            self.btn_pause.configure(state="normal" if (busy and self._batch_running) else "disabled")
            self.btn_clear_tasks.configure(state="disabled" if busy else "normal")
            profile_state = "disabled" if busy else "normal"
            for btn in (getattr(self, "btn_profile_switch", None), getattr(self, "btn_profile_new", None),
                        getattr(self, "btn_profile_rename", None), getattr(self, "btn_profile_delete", None)):
                if btn is not None:
                    btn.configure(state=profile_state)
            if hasattr(self, "profile_box"):
                self.profile_box.configure(state="disabled" if busy else "readonly")
            self.btn_retry_network.configure(state="disabled" if busy else "normal")
            self.btn_export_csv.configure(state="disabled" if busy else "normal")
            btn_clear_failures = getattr(self, "btn_clear_failures", None)
            if btn_clear_failures is not None:
                btn_clear_failures.configure(state="disabled" if busy else "normal")
            self.provider_box.configure(state="disabled" if busy else "readonly")
            self.btn_search1.configure(state="disabled" if busy else "normal")
            self.btn_scrape1.configure(state="normal" if (not busy and self.tree1.selection()) else "disabled")
            self.btn_detail1.configure(state="normal" if self.tree1.selection() else "disabled")
            has_fail_sel = bool(self.fail_tree.selection())
            state = "normal" if (not busy and has_fail_sel) else "disabled"
            self.btn_retry_selected.configure(state=state)
            self.btn_manual_retry.configure(state=state)
            self.btn_manual_nfo.configure(state=state)
            self.btn_url_retry.configure(state=state)
            self.btn_open_src.configure(state="normal" if has_fail_sel else "disabled")
            self.btn_error_detail.configure(state="normal" if has_fail_sel else "disabled")
            task = self._selected_task()
            task_confirm = task is not None and task.get("status") == STATUS_CONFIRM
            self.btn_open_detail_dir.configure(state="normal" if task is not None else "disabled")
            if hasattr(self, "btn_field_sources"):
                self.btn_field_sources.configure(state="normal" if task is not None else "disabled")
            self.btn_nfo_edit.configure(state="disabled" if busy else "normal")
            self.btn_skip.configure(state="normal" if (not busy and not self._batch_running and task_confirm) else "disabled")
            self.btn_confirm.configure(state="normal" if (
                not busy and not self._batch_running and task_confirm and bool(self.cand_tree.selection())
            ) else "disabled")
            self.btn_save_settings.configure(state="disabled" if busy else "normal")
        except (tk.TclError, AttributeError):
            pass

    # ------------------------------------------------------------------ 关闭
    def _on_close(self) -> None:
        if self._busy and not messagebox.askyesno("退出", "仍有任务在运行，确定退出吗？"):
            return
        self._save_config()
        self._stop_event.set()
        self._release_pending_conflicts()
        for dlg in list(self._dialogs):
            try:
                dlg._on_close()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.destroy()
        except tk.TclError:
            pass
        try:
            self.store.close()
        except Exception:  # noqa: BLE001
            pass


def run_gui() -> None:
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            pass
    app = ScraperApp()
    app.mainloop()
