# -*- coding: utf-8 -*-
"""Fluent 浅色界面主题与外壳组件。

只负责外观与布局，不包含任何业务逻辑：
  - apply_theme(root)：统一字体、配色、控件和交互状态；
  - SidebarNotebook：主导航容器，兼容 ttk.Notebook 的最小接口；
  - SettingsNavigation：设置页二级分类导航；
  - RoundedCard / ScrollableFrame：卡片与滚动容器。
"""

from __future__ import annotations

import sys
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import ttk
from typing import Dict, List, Optional, Tuple

# ---------------------------------------------------------------- Fluent 浅色设计变量
BG = "#FFFFFF"                 # 窗口与卡片主表面
SURFACE = "#FFFFFF"
PAGE_BG = "#F4F6F9"            # 设置页等内容区底色
SIDEBAR_BG = "#F8FAFC"
CARD_BG = "#F7F8FA"
CARD_BORDER = "#E6EAF0"
DARK_BG = "#172033"
TEXT = "#1F2329"
TEXT_ON_DARK = "#FFFFFF"
MUTED = "#646A73"
MUTED_ON_DARK = "#C4CCDA"
HOVER_BG = "#F0F3F7"
SELECT_BG = "#E8EFFF"
ACCENT = "#2F6BFF"
ACCENT_HOVER = "#2559D9"
SUCCESS = "#16865B"
BORDER = "#D9E0E9"
FONT = "Microsoft YaHei UI"

# 页面名称 -> 自绘导航图标文件名（assets/icons/nav/<key>.png 与 <key>_active.png）
NAV_ICON_FILES = {
    "工作台": "work",
    "智能刮削": "scrape",
    "演员库": "actors",
    "任务中心": "tasks",
    "手动搜索": "search",
    "数据源中心": "providers",
    "图片中心": "images",
    "媒体库管理": "library",
    "设置": "settings",
}

# 页面名称 -> (Segoe MDL2/Fluent 图标字符, 无图标字体时的回退字符)：图标文件缺失时的兜底
NAV_ICONS = {
    "工作台": ("\uE80F", "◈"),
    "智能刮削": ("\uE768", "▶"),
    "演员库": ("\uE77B", "◎"),
    "任务中心": ("\uE9D5", "☰"),
    "手动搜索": ("\uE721", "⌕"),
    "数据源中心": ("\uE774", "◍"),
    "图片中心": ("\uEB9F", "▣"),
    "媒体库管理": ("\uE8B7", "▤"),
    "设置": ("\uE713", "⚙"),
}


def assets_dir() -> Path:
    """图标等静态资源目录：打包后优先 PyInstaller 解包目录，其次项目根目录 assets。"""
    candidates: List[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "assets")
    candidates.append(Path(__file__).resolve().parent.parent / "assets")
    for path in candidates:
        if path.is_dir():
            return path
    return candidates[-1]


def apply_window_icon(root) -> None:
    """设置窗口与任务栏图标（.ico 优先，兜底 iconphoto），失败时静默跳过。"""
    icons = assets_dir() / "icons"
    ico = icons / "app.ico"
    try:
        if sys.platform.startswith("win") and ico.is_file():
            root.iconbitmap(default=str(ico))
            return
    except tk.TclError:
        pass
    png = icons / "app_64.png"
    if png.is_file():
        try:
            from PIL import Image, ImageTk

            img = ImageTk.PhotoImage(Image.open(png), master=root)
            root.iconphoto(True, img)
            root._icon_photo_ref = img  # 防止被回收
        except Exception:  # noqa: BLE001
            pass


def apply_theme(root) -> None:
    """统一 ttk 控件样式。只改外观，不改变任何控件的行为与变量。"""
    try:
        style = ttk.Style(root)
        style.theme_use("clam")
    except tk.TclError:
        return
    base = (FONT, 10)
    try:
        style.configure(".", background=BG, foreground=TEXT, font=base, borderwidth=0, focusthickness=0)
        style.configure("TFrame", background=BG)
        style.configure("Surface.TFrame", background=SURFACE)
        style.configure("Page.TFrame", background=PAGE_BG)
        style.configure("Chrome.TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=TEXT, font=base)
        style.configure("Muted.TLabel", background=BG, foreground=MUTED)
        style.configure("Surface.TLabel", background=SURFACE, foreground=TEXT)
        style.configure("SurfaceMuted.TLabel", background=SURFACE, foreground=MUTED)
        style.configure("PageTitle.TLabel", background=PAGE_BG, foreground=TEXT, font=(FONT, 20, "bold"))
        style.configure("PageSubtitle.TLabel", background=PAGE_BG, foreground=MUTED, font=(FONT, 10))
        style.configure("SectionTitle.TLabel", background=PAGE_BG, foreground=TEXT, font=(FONT, 15, "bold"))
        style.configure("Card.TLabel", background=BG, foreground=TEXT, font=(FONT, 20, "bold"))
        style.configure(
            "TLabelframe", background=BG, bordercolor=CARD_BORDER, lightcolor=BG, darkcolor=BG,
            relief="solid", borderwidth=1,
        )
        style.configure("TLabelframe.Label", background=BG, foreground=TEXT, font=(FONT, 10, "bold"))

        # 普通按钮：白底、细边框、统一高度与清晰的交互态
        style.configure(
            "TButton", background=BG, foreground=TEXT, bordercolor=BORDER,
            lightcolor=BG, darkcolor=BG, relief="solid", borderwidth=1,
            padding=(12, 7), font=(FONT, 10),
        )
        style.map(
            "TButton",
            background=[("disabled", CARD_BG), ("pressed", SELECT_BG), ("active", HOVER_BG)],
            foreground=[("disabled", "#A9A9B0")],
            bordercolor=[("active", "#C9C9D0"), ("disabled", CARD_BORDER)],
            lightcolor=[("active", HOVER_BG), ("pressed", SELECT_BG)],
            darkcolor=[("active", HOVER_BG), ("pressed", SELECT_BG)],
        )
        # 主按钮：Fluent 蓝，仅用于当前区域的主要动作
        style.configure(
            "Primary.TButton", background=ACCENT, foreground="#FFFFFF", bordercolor=ACCENT,
            lightcolor=ACCENT, darkcolor=ACCENT, relief="flat", padding=(18, 8), font=(FONT, 10, "bold"),
        )
        style.map(
            "Primary.TButton",
            background=[("disabled", "#C9D3E5"), ("pressed", "#1F4FCC"), ("active", ACCENT_HOVER)],
            foreground=[("disabled", "#FFFFFF")],
            bordercolor=[("disabled", "#C9D3E5"), ("active", ACCENT_HOVER)],
            lightcolor=[("pressed", "#1F4FCC"), ("active", ACCENT_HOVER)],
            darkcolor=[("pressed", "#1F4FCC"), ("active", ACCENT_HOVER)],
        )
        # 深色卡片上的白色胶囊按钮
        style.configure(
            "HeroWhite.TButton", background="#FFFFFF", foreground=ACCENT, bordercolor="#FFFFFF",
            lightcolor="#FFFFFF", darkcolor="#FFFFFF", relief="flat", padding=(18, 9),
            font=(FONT, 10, "bold"),
        )
        style.map(
            "HeroWhite.TButton",
            background=[("pressed", "#E3E3E6"), ("active", "#EFEFF2")],
            lightcolor=[("pressed", "#E3E3E6"), ("active", "#EFEFF2")],
            darkcolor=[("pressed", "#E3E3E6"), ("active", "#EFEFF2")],
        )

        style.configure("TCheckbutton", background=BG, foreground=TEXT, font=base, padding=(0, 3))
        style.map("TCheckbutton", background=[("active", BG)], foreground=[("disabled", "#A9AFBB")])
        style.configure("Surface.TCheckbutton", background=SURFACE, foreground=TEXT, font=base, padding=(0, 3))
        style.map("Surface.TCheckbutton", background=[("active", SURFACE)], foreground=[("disabled", "#A9AFBB")])

        style.configure(
            "TEntry", fieldbackground=SURFACE, background=SURFACE, foreground=TEXT,
            bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
            insertcolor=TEXT, padding=(9, 7), relief="solid", borderwidth=1,
        )
        style.map(
            "TEntry",
            fieldbackground=[("disabled", CARD_BG)],
            bordercolor=[("focus", ACCENT)],
            lightcolor=[("focus", ACCENT), ("!focus", BORDER)],
            darkcolor=[("focus", ACCENT), ("!focus", BORDER)],
        )
        style.configure(
            "TCombobox", fieldbackground=SURFACE, background=SURFACE, foreground=TEXT, arrowcolor=MUTED,
            bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
            padding=(9, 6), relief="solid", borderwidth=1,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", BG)],
            selectbackground=[("readonly", BG)],
            selectforeground=[("readonly", TEXT)],
            bordercolor=[("focus", ACCENT)],
            lightcolor=[("focus", ACCENT), ("!focus", BORDER)],
            darkcolor=[("focus", ACCENT), ("!focus", BORDER)],
        )

        style.configure(
            "Treeview", background=BG, fieldbackground=BG, foreground=TEXT,
            rowheight=32, borderwidth=0, relief="flat", font=(FONT, 10),
        )
        style.map("Treeview", background=[("selected", SELECT_BG)], foreground=[("selected", TEXT)])
        style.configure(
            "Treeview.Heading", background=PAGE_BG, foreground=MUTED, relief="flat",
            borderwidth=0, padding=(8, 8), font=(FONT, 9, "bold"),
        )
        style.map("Treeview.Heading", background=[("active", SELECT_BG)], foreground=[("active", TEXT)])

        style.configure(
            "Horizontal.TProgressbar", background=ACCENT, troughcolor="#E2E2E7",
            bordercolor="#E2E2E7", lightcolor=ACCENT, darkcolor=ACCENT, thickness=8,
        )
        for name in ("Vertical.TScrollbar", "Horizontal.TScrollbar"):
            style.configure(
                name, background=CARD_BG, troughcolor=BG, bordercolor=BG,
                arrowcolor=MUTED, lightcolor=CARD_BG, darkcolor=CARD_BG,
                relief="flat", borderwidth=0,
            )
        style.configure("TPanedwindow", background=BG)
        style.configure("TNotebook", background=BG, borderwidth=0)
    except tk.TclError:
        pass


def _round_rect_points(x1: float, y1: float, x2: float, y2: float, r: float) -> List[float]:
    r = max(0.0, min(float(r), (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    return [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
        x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]


class ScrollableFrame(tk.Frame):
    """垂直滚动容器：内部 body 为普通 Frame；内容超出可视高度时可用滚轮/滚动条查看。"""

    def __init__(self, parent, *, bg: str = BG):
        super().__init__(parent, bg=bg, highlightthickness=0, bd=0)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self.vbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.vbar.pack(side="right", fill="y")
        self.body = tk.Frame(self.canvas, bg=bg, highlightthickness=0, bd=0)
        self._win = self.canvas.create_window(0, 0, window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._on_body_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        try:
            self.bind_all("<MouseWheel>", self._on_mousewheel, add="+")
        except tk.TclError:
            pass

    def _on_body_configure(self, _event=None) -> None:
        try:
            width = max(self.canvas.winfo_width(), self.body.winfo_reqwidth())
            self.canvas.configure(scrollregion=(0, 0, width, self.body.winfo_reqheight()))
        except tk.TclError:
            pass

    def _on_canvas_configure(self, event) -> None:
        try:
            self.canvas.itemconfigure(self._win, width=max(1, event.width))
        except tk.TclError:
            pass

    def _pointer_inside(self):
        try:
            widget = self.winfo_containing(*self.winfo_pointerxy())
        except (tk.TclError, KeyError):
            return None
        while widget is not None:
            if widget is self:
                return widget
            widget = getattr(widget, "master", None)
        return None

    def _on_mousewheel(self, event) -> None:
        try:
            if not self.winfo_exists() or self._pointer_inside() is None:
                return
            under = self.winfo_containing(*self.winfo_pointerxy())
        except (tk.TclError, KeyError):
            return
        # 内部自带滚动的控件（列表框 / 文本框 / 表格）优先保留自身滚动
        if under is not None and under.winfo_class() in ("Listbox", "Text", "Treeview"):
            return
        step = -1 if event.delta > 0 else 1
        self.canvas.yview_scroll(step * 3, "units")


class RoundedCard(tk.Frame):
    """圆角卡片：Canvas 作为底层背景（place 铺满），body 撑开实际高度。"""

    def __init__(self, parent, *, bg: str = CARD_BG, radius: int = 18,
                 padx: int = 16, pady: int = 14, outer_bg: str = BG, border: str = ""):
        super().__init__(parent, bg=outer_bg, highlightthickness=0, bd=0)
        self._bg = bg
        self._radius = radius
        self._border = border or bg
        self._shape: Optional[int] = None
        self.canvas = tk.Canvas(self, bg=outer_bg, highlightthickness=0, bd=0)
        self.canvas.place(x=0, y=0, relwidth=1, relheight=1)
        self.body = tk.Frame(self, bg=bg, highlightthickness=0, bd=0)
        self.body.pack(fill="both", expand=True, padx=padx, pady=pady)
        try:
            self.canvas.lower()
        except tk.TclError:
            pass
        self.canvas.bind("<Configure>", self._on_canvas_configure)

    def _on_canvas_configure(self, event) -> None:
        w, h = max(1, event.width), max(1, event.height)
        points = _round_rect_points(0, 0, w - 1, h - 1, self._radius)
        try:
            if self._shape is None:
                self._shape = self.canvas.create_polygon(
                    points, smooth=True, splinesteps=36, fill=self._bg, outline=self._border, width=1)
                self.canvas.tag_lower(self._shape)
            else:
                self.canvas.coords(self._shape, *points)
                self.canvas.itemconfigure(self._shape, fill=self._bg, outline=self._border)
        except tk.TclError:
            pass


class SidebarNotebook(tk.Frame):
    """左侧边栏 + 右侧内容区；兼容 ttk.Notebook 的 add / tabs / tab / select。"""

    def __init__(self, parent, *, brand: str = "ScraperCraft", **kwargs):
        super().__init__(parent, bg=BG, highlightthickness=0, bd=0, **kwargs)
        self._pages: List[tk.Frame] = []
        self._texts: Dict[tk.Frame, str] = {}
        self._items: Dict[tk.Frame, Dict[str, object]] = {}
        self._current: Optional[tk.Frame] = None
        self._image_cache: Dict[Tuple[str, int], object] = {}

        families = set(tkfont.families())
        self._icon_family = next(
            (f for f in ("Segoe Fluent Icons", "Segoe MDL2 Assets") if f in families), None)

        self.sidebar = tk.Frame(self, bg=SIDEBAR_BG, width=212)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        self._build_brand(brand)
        self._nav = tk.Frame(self.sidebar, bg=SIDEBAR_BG)
        self._nav.pack(fill="both", expand=True, padx=12, pady=(8, 0))

        self.right = tk.Frame(self, bg=BG)
        self.right.pack(side="left", fill="both", expand=True)
        self.topbar = tk.Frame(self.right, bg=BG, highlightthickness=0, bd=0)
        self.topbar.pack(fill="x")
        self.page_host = tk.Frame(self.right, bg=BG)
        self.page_host.pack(fill="both", expand=True)

    def _load_image(self, path: Path, size: int):
        """加载并等比缩放到 size 像素的 PhotoImage（失败返回 None，调用方回退文字字符）。"""
        key = (str(path), size)
        cached = self._image_cache.get(key)
        if cached is not None:
            return cached
        if not path.is_file():
            return None
        try:
            from PIL import Image, ImageTk

            img = Image.open(path)
            img = img.resize((size, size), Image.LANCZOS)
            photo = ImageTk.PhotoImage(img, master=self)
        except Exception:  # noqa: BLE001
            return None
        self._image_cache[key] = photo
        return photo

    def _nav_icon_image(self, text: str, *, active: bool):
        name = NAV_ICON_FILES.get(text)
        if not name:
            return None
        filename = name + ("_active.png" if active else ".png")
        return self._load_image(assets_dir() / "icons" / "nav" / filename, 20)

    def _build_brand(self, brand: str) -> None:
        head = tk.Frame(self.sidebar, bg=SIDEBAR_BG)
        head.pack(fill="x", padx=18, pady=(20, 18))
        brand_img = self._load_image(assets_dir() / "icons" / "app_64.png", 30)
        if brand_img is not None:
            tk.Label(head, image=brand_img, bg=SIDEBAR_BG, bd=0).pack(side="left")
        else:
            tk.Label(head, text="◼", font=(FONT, 15), bg=SIDEBAR_BG, fg=ACCENT).pack(side="left")
        tk.Label(head, text=brand, font=(FONT, 14, "bold"), bg=SIDEBAR_BG, fg=TEXT).pack(side="left", padx=(10, 0))

    def _icon_text(self, text: str) -> str:
        glyph, fallback = NAV_ICONS.get(text, ("", "•"))
        if self._icon_family and glyph:
            return glyph
        return fallback

    def _make_item(self, frame: tk.Frame, text: str) -> None:
        item = tk.Frame(self._nav, bg=SIDEBAR_BG, cursor="hand2")
        item.pack(fill="x", pady=2)
        bar = tk.Frame(item, bg=SIDEBAR_BG, width=3)
        bar.pack(side="left", fill="y")
        inner = tk.Frame(item, bg=SIDEBAR_BG)
        inner.pack(side="left", fill="x", expand=True, padx=(10, 8), pady=9)
        inactive = self._nav_icon_image(text, active=False)
        active = self._nav_icon_image(text, active=True)
        if inactive is not None:
            icon = tk.Label(inner, image=inactive, bg=SIDEBAR_BG, bd=0)
        else:
            icon = tk.Label(inner, text=self._icon_text(text), bg=SIDEBAR_BG, fg=MUTED)
            icon.configure(font=(self._icon_family or FONT, 11))
        icon.pack(side="left")
        label = tk.Label(inner, text=text, bg=SIDEBAR_BG, fg=TEXT, font=(FONT, 10))
        label.pack(side="left", padx=(10, 0))
        self._items[frame] = {
            "item": item, "bar": bar, "inner": inner, "icon": icon, "label": label,
            "icon_inactive": inactive, "icon_active": active, "has_image": inactive is not None,
        }
        for widget in (item, inner, icon, label):
            widget.bind("<Button-1>", lambda _e, f=frame: self.select(f))
            widget.bind("<Enter>", lambda _e, f=frame: self._hover(f, True))
            widget.bind("<Leave>", lambda _e, f=frame: self._hover(f, False))

    def _paint_item(self, frame: tk.Frame, *, active: bool, hover: bool = False) -> None:
        widgets = self._items.get(frame)
        if not widgets:
            return
        bg = SELECT_BG if active else (HOVER_BG if hover else SIDEBAR_BG)
        fg = ACCENT if active else TEXT
        icon_fg = ACCENT if active else MUTED
        widgets["item"].configure(bg=bg)  # type: ignore[union-attr]
        widgets["bar"].configure(bg=ACCENT if active else bg)  # type: ignore[union-attr]
        widgets["inner"].configure(bg=bg)  # type: ignore[union-attr]
        if widgets.get("has_image"):
            image = widgets["icon_active"] if active else widgets["icon_inactive"]
            if image is not None:
                widgets["icon"].configure(image=image, bg=bg)  # type: ignore[union-attr]
        else:
            widgets["icon"].configure(bg=bg, fg=icon_fg)  # type: ignore[union-attr]
        widgets["label"].configure(  # type: ignore[union-attr]
            bg=bg, fg=fg, font=(FONT, 10, "bold" if active else "normal"))

    def _hover(self, frame: tk.Frame, inside: bool) -> None:
        if frame is self._current:
            return
        self._paint_item(frame, active=False, hover=inside)

    # ---- ttk.Notebook 兼容接口 ----
    def add(self, child: tk.Frame, text: str = "") -> None:
        clean = str(text or "").strip()
        self._pages.append(child)
        self._texts[child] = clean
        self._make_item(child, clean)
        if self._current is None:
            self.select(child)

    def tabs(self) -> List[tk.Frame]:
        return list(self._pages)

    def tab(self, frame: tk.Frame, option: str = "") -> str:
        if option in ("text", ""):
            return self._texts.get(frame, "")
        return ""

    def select(self, target: Optional[tk.Frame] = None) -> None:
        if target is None:
            target = self._pages[0] if self._pages else None
        if target is None or target not in self._texts:
            return
        if target is self._current:
            return
        for page in self._pages:
            if page is not target:
                try:
                    page.pack_forget()
                except tk.TclError:
                    pass
        target.pack(in_=self.page_host, fill="both", expand=True)
        self._current = target
        for page in self._pages:
            self._paint_item(page, active=(page is target))

    def current_page(self) -> Optional[tk.Frame]:
        return self._current


class FluentCheckbutton(tk.Frame):
    """轻量 Fluent 复选框，直接绑定原 BooleanVar，不复制配置状态。"""

    def __init__(self, parent, *, text: str, variable: tk.Variable,
                 command=None, style: str = "", **_kwargs):
        super().__init__(parent, bg=SURFACE, cursor="hand2", takefocus=1,
                         highlightthickness=1, highlightbackground=SURFACE,
                         highlightcolor=ACCENT, bd=0)
        self.variable = variable
        self.command = command
        self.box = tk.Canvas(self, width=18, height=18, bg=SURFACE,
                             highlightthickness=0, bd=0, cursor="hand2")
        self.box.pack(side="left", anchor="center")
        self.label = tk.Label(self, text=text, bg=SURFACE, fg=TEXT,
                              font=(FONT, 10), cursor="hand2")
        self.label.pack(side="left", padx=(7, 0))
        self._trace = self.variable.trace_add("write", lambda *_: self._render())
        self.bind("<Destroy>", self._remove_trace, add="+")
        for widget in (self, self.box, self.label):
            widget.bind("<Button-1>", lambda _e: self.invoke())
            widget.bind("<Enter>", lambda _e: self._render(hover=True))
            widget.bind("<Leave>", lambda _e: self._render())
        self.bind("<space>", lambda _e: self.invoke())
        self.bind("<FocusIn>", lambda _e: self._render(hover=True))
        self.bind("<FocusOut>", lambda _e: self._render())
        self._render()

    def _remove_trace(self, event=None) -> None:
        if event is not None and event.widget is not self:
            return
        try:
            self.variable.trace_remove("write", self._trace)
        except (tk.TclError, AttributeError):
            pass

    def _render(self, *, hover: bool = False) -> None:
        try:
            checked = bool(self.variable.get())
            self.box.delete("all")
            outline = ACCENT if checked or hover else "#7D8899"
            fill = ACCENT if checked else SURFACE
            self.box.create_rectangle(1, 1, 17, 17, fill=fill, outline=outline, width=1)
            if checked:
                self.box.create_text(9, 9, text="✓", fill="#FFFFFF",
                                     font=("Segoe UI", 11, "bold"))
        except tk.TclError:
            pass

    def invoke(self):
        try:
            self.variable.set(not bool(self.variable.get()))
            self.focus_set()
            if self.command is not None:
                return self.command()
        except tk.TclError:
            return None
        return None


class SettingsNavigation(tk.Frame):
    """设置页二级导航：只负责分类选择与视觉状态，不持有任何配置数据。"""

    def __init__(self, parent, *, command, bg: str = SURFACE):
        super().__init__(parent, bg=bg, highlightthickness=0, bd=0)
        self._command = command
        self._bg = bg
        self._items: Dict[str, Dict[str, object]] = {}
        self._current = ""
        families = set(tkfont.families())
        self._icon_family = next(
            (f for f in ("Segoe Fluent Icons", "Segoe MDL2 Assets") if f in families), FONT)

    def add_item(self, key: str, text: str, glyph: str = "\uE713") -> None:
        item = tk.Frame(self, bg=self._bg, cursor="hand2")
        item.pack(fill="x", pady=2)
        bar = tk.Frame(item, bg=self._bg, width=3)
        bar.pack(side="left", fill="y")
        inner = tk.Frame(item, bg=self._bg)
        inner.pack(side="left", fill="x", expand=True, padx=(10, 8), pady=10)
        icon = tk.Label(inner, text=glyph, bg=self._bg, fg=MUTED,
                        font=(self._icon_family, 11))
        icon.pack(side="left")
        label = tk.Label(inner, text=text, bg=self._bg, fg=TEXT, font=(FONT, 10))
        label.pack(side="left", padx=(10, 0))
        self._items[key] = {"item": item, "bar": bar, "inner": inner,
                            "icon": icon, "label": label}
        for widget in (item, inner, icon, label):
            widget.bind("<Button-1>", lambda _e, k=key: self.select(k))
            widget.bind("<Enter>", lambda _e, k=key: self._paint(k, hover=True))
            widget.bind("<Leave>", lambda _e, k=key: self._paint(k, hover=False))

    def _paint(self, key: str, *, hover: bool = False) -> None:
        widgets = self._items.get(key)
        if not widgets:
            return
        active = key == self._current
        bg = SELECT_BG if active else (HOVER_BG if hover else self._bg)
        fg = ACCENT if active else TEXT
        for name in ("item", "inner", "icon", "label"):
            widgets[name].configure(bg=bg)  # type: ignore[union-attr]
        widgets["bar"].configure(bg=ACCENT if active else bg)  # type: ignore[union-attr]
        widgets["icon"].configure(fg=fg)  # type: ignore[union-attr]
        widgets["label"].configure(
            fg=fg, font=(FONT, 10, "bold" if active else "normal"))  # type: ignore[union-attr]

    def select(self, key: str) -> None:
        if key not in self._items:
            return
        changed = key != self._current
        self._current = key
        for name in self._items:
            self._paint(name)
        if changed:
            self._command(key)


def style_listbox(widget: tk.Listbox) -> None:
    """统一目录与优先级列表外观，保留 Listbox 原选择模式和全部事件。"""
    widget.configure(
        bg=SURFACE, fg=TEXT, font=(FONT, 10), bd=0, relief="flat",
        highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT,
        selectbackground=SELECT_BG, selectforeground=TEXT, activestyle="none",
    )


def style_text(widget: tk.Text, *, muted: bool = False) -> None:
    """统一设置页文本框外观，不改变文本内容或状态。"""
    widget.configure(
        bg=SURFACE, fg=MUTED if muted else TEXT, bd=0, relief="flat",
        highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT,
        insertbackground=TEXT, padx=10, pady=8,
    )
