# -*- coding: utf-8 -*-
"""Poster 原图手动裁切编辑器（Tkinter Canvas）。

用户在预览页点击封面后打开本窗口，展示数据源原始海报；可拖动裁切框（移动 /
八方向缩放 / 框外重新拉框）、选择比例（原图比例 / 2:3 / 3:4 / 4:5 / 1:1 / 自由），
并可设置自定义水印文字、LTX / 破解 / 中文字幕快捷标签与右下角分辨率角标；
保存时返回归一化裁切框与水印配置，由调用方生成最终 Poster。

默认比例规则：
- 竖版海报（宽/高 ≤ 0.75，如 458×651、379×538、600×900）默认使用「原图比例」，
  初始裁切框为整张原图，不再被 2:3 额外裁掉左右约 5%；
- 横版/超宽底图（如 JAVDB DVD 封面 1200×600）默认仍用 2:3 并取右侧正面区域；
- 可随时在比例下拉框中手动切换，保存时记录所选标签。
"""

from __future__ import annotations

import inspect
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable, Dict, Mapping, Optional, Sequence, Tuple

from PIL import ImageTk

from . import poster_crops, poster_sources, poster_watermarks
from .images import crop_poster_by_box

QUICK_WATERMARK_LABELS = ("中文字幕", "破解", "LTX")

ORIGINAL_ASPECT_LABEL = "原图比例"
ASPECT_CHOICES = (
    (ORIGINAL_ASPECT_LABEL, 0.0),
    ("2:3（海报）", 2.0 / 3.0),
    ("3:4", 3.0 / 4.0),
    ("4:5", 4.0 / 5.0),
    ("1:1", 1.0),
    ("自由比例", 0.0),
)
_ASPECT_BY_LABEL = dict(ASPECT_CHOICES)
_ORIGINAL_DEFAULT_ASPECT = "2:3（海报）"
_PORTRAIT_MAX_RATIO = 0.75
_HANDLE = 4
_TOL = 10


def default_aspect_label(image) -> str:
    """无已保存手工裁切时的默认比例：竖版海报用原图比例（整图不裁），宽图仍用 2:3 取右侧。"""
    try:
        w, h = int(image.width), int(image.height)
    except (AttributeError, TypeError, ValueError):
        return _ORIGINAL_DEFAULT_ASPECT
    if w > 0 and h > 0 and (float(w) / float(h)) <= _PORTRAIT_MAX_RATIO:
        return ORIGINAL_ASPECT_LABEL
    return _ORIGINAL_DEFAULT_ASPECT


def aspect_ratio_for(label: str, image_w: int, image_h: int) -> float:
    """把比例标签转换为像素宽/高比；原图比例按当前原图尺寸计算。"""
    if label == ORIGINAL_ASPECT_LABEL:
        return (float(image_w) / float(image_h)) if image_w > 0 and image_h > 0 else 0.0
    return float(_ASPECT_BY_LABEL.get(label, 0.0))


class PosterCropDialog(tk.Toplevel):
    """原图裁切编辑器：保存回调 ``on_save(box, aspect_label, watermark)``，恢复回调 ``on_reset()``。"""

    def __init__(self, parent, image, *, initial_box: Optional[Sequence[float]] = None,
                 aspect: str = "", on_save: Optional[Callable] = None,
                 on_reset: Optional[Callable] = None,
                 watermark: Optional[Mapping[str, Any]] = None,
                 source_url: str = "") -> None:
        super().__init__(parent)
        self._image = image
        self._source_url = str(source_url or "")
        self._orig_w, self._orig_h = int(image.width), int(image.height)
        self._on_save = on_save
        self._on_reset = on_reset
        if not (isinstance(aspect, str) and aspect in _ASPECT_BY_LABEL):
            aspect = default_aspect_label(image)
        self._aspect_label = aspect
        self._ratio = aspect_ratio_for(aspect, self._orig_w, self._orig_h)
        self._box = poster_crops.default_right_box(self._orig_w, self._orig_h, self._ratio)
        if initial_box:
            norm = poster_crops.normalize_box(initial_box)
            if norm is not None:
                self._box = norm
        self._drag_mode = ""
        self._drag_start = (0.0, 0.0)
        self._drag_box = (0.0, 0.0, 1.0, 1.0)
        self._initial_watermark = poster_crops.normalize_watermark(watermark or {})

        scale = min(1.0, 760.0 / max(1, self._orig_w), 620.0 / max(1, self._orig_h))
        self._disp_w = max(1, int(round(self._orig_w * scale)))
        self._disp_h = max(1, int(round(self._orig_h * scale)))
        self._photo = ImageTk.PhotoImage(
            image.resize((self._disp_w, self._disp_h)) if scale < 1.0 else image
        )

        self.title("手动选择 Poster 裁切区域")
        self.transient(parent)
        self.resizable(False, False)
        self._build_ui()
        self.bind("<Escape>", lambda _e: self.destroy())
        try:
            self.update_idletasks()
            self.lift()
            self.grab_set()
            self.focus_force()
        except tk.TclError:
            pass

    def _build_ui(self) -> None:
        root = ttk.Frame(self, padding=10)
        root.pack(fill="both", expand=True)
        ttk.Label(
            root,
            text="拖动黄色裁切框或四角手柄选择区域，也可在框外重新拉框；竖版海报默认按“原图比例”保留整图（2:3 会裁掉左右边缘），保存后自动生成最终 Poster。",
            wraplength=760, justify="left",
        ).pack(anchor="w", pady=(0, 6))
        if poster_sources.is_watermarked_cover(self._source_url):
            ttk.Label(
                root,
                text="当前底图来自 JAVDB 封面：整张 DVD 封面（封底 + 书脊 + 正面），部分叠有 javdb.com 站名水印；"
                     "默认裁切框已取右侧正面区域，可微调后保存。",
                foreground="#b45309", wraplength=760, justify="left",
            ).pack(anchor="w", pady=(0, 6))

        bar = ttk.Frame(root)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Label(bar, text="裁切比例：").pack(side="left")
        self._aspect_var = tk.StringVar(value=self._aspect_label)
        combo = ttk.Combobox(bar, textvariable=self._aspect_var,
                             values=[name for name, _ in ASPECT_CHOICES],
                             state="readonly", width=14)
        combo.pack(side="left")
        combo.bind("<<ComboboxSelected>>", self._on_aspect_change)
        self._status_var = tk.StringVar(value="")
        ttk.Label(bar, textvariable=self._status_var, foreground="#555").pack(side="left", padx=(12, 0))

        canvas_wrap = tk.Frame(root, bg="#202020", highlightthickness=0)
        canvas_wrap.pack(pady=(2, 6))
        self.canvas = tk.Canvas(canvas_wrap, width=self._disp_w, height=self._disp_h,
                                bg="#202020", highlightthickness=0, cursor="crosshair")
        self.canvas.pack()
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)

        wm_frame = ttk.LabelFrame(root, text="自定义水印（随本张封面保存，后续整理沿用）", padding=6)
        wm_frame.pack(fill="x", pady=(0, 6))
        wm_row1 = ttk.Frame(wm_frame)
        wm_row1.pack(fill="x")
        ttk.Label(wm_row1, text="自定义文字：").pack(side="left")
        self._wm_custom_var = tk.StringVar(value=self._initial_watermark["custom_text"])
        ttk.Entry(wm_row1, textvariable=self._wm_custom_var, width=40).pack(side="left", padx=(0, 6))
        ttk.Label(wm_row1, text="逗号分隔，最多 3 组、每组 12 字", foreground="#666").pack(side="left")
        wm_row2 = ttk.Frame(wm_frame)
        wm_row2.pack(fill="x", pady=(4, 0))
        ttk.Label(wm_row2, text="快捷标签：").pack(side="left")
        self._wm_quick_vars = {}
        for name in QUICK_WATERMARK_LABELS:
            var = tk.BooleanVar(value=name in self._initial_watermark["quick_labels"])
            ttk.Checkbutton(wm_row2, text=name, variable=var).pack(side="left", padx=(0, 8))
            self._wm_quick_vars[name] = var
        self._wm_res_var = tk.BooleanVar(value=bool(self._initial_watermark["resolution"]))
        ttk.Checkbutton(wm_row2, text="右下角分辨率角标",
                        variable=self._wm_res_var).pack(side="left")
        ttk.Button(wm_row2, text="清空水印", command=self._clear_watermark).pack(side="right")

        btns = ttk.Frame(root)
        btns.pack(fill="x")
        ttk.Button(btns, text="保存并生成 Poster", command=self._save).pack(side="right")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=(0, 6))
        if self._on_reset is not None:
            ttk.Button(btns, text="恢复原图（清除裁切）", command=self._reset).pack(side="left")
        ttk.Label(btns, text="原图 %dx%d" % (self._orig_w, self._orig_h),
                  foreground="#666").pack(side="left", padx=(0, 12))
        self._redraw()

    # ------------------------------------------------------------------ 绘制
    def _box_px(self) -> Tuple[float, float, float, float]:
        x0, y0, x1, y1 = self._box
        return (x0 * self._disp_w, y0 * self._disp_h,
                x1 * self._disp_w, y1 * self._disp_h)

    def _redraw(self) -> None:
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, anchor="nw", image=self._photo)
        x0, y0, x1, y1 = self._box_px()
        dw, dh = self._disp_w, self._disp_h
        # 框外暗化（不使用 alpha，兼容所有 Tk 主题）
        for rect in ((0, 0, dw, y0), (0, y1, dw, dh),
                     (0, y0, x0, y1), (x1, y0, dw, y1)):
            if rect[2] - rect[0] > 0.5 and rect[3] - rect[1] > 0.5:
                self.canvas.create_rectangle(*rect, fill="#000000", stipple="gray50",
                                              outline="", tags="shade")
        self.canvas.create_rectangle(x0, y0, x1, y1, outline="#ffcc00", width=2, tags="crop")
        for frac in (1.0 / 3.0, 2.0 / 3.0):
            self.canvas.create_line(x0 + (x1 - x0) * frac, y0,
                                    x0 + (x1 - x0) * frac, y1,
                                    fill="#ffcc00", dash=(2, 4), tags="grid")
            self.canvas.create_line(x0, y0 + (y1 - y0) * frac,
                                    x1, y0 + (y1 - y0) * frac,
                                    fill="#ffcc00", dash=(2, 4), tags="grid")
        for hx, hy in ((x0, y0), (x1, y0), (x0, y1), (x1, y1),
                       ((x0 + x1) / 2, y0), ((x0 + x1) / 2, y1),
                       (x0, (y0 + y1) / 2), (x1, (y0 + y1) / 2)):
            self.canvas.create_rectangle(hx - _HANDLE, hy - _HANDLE,
                                         hx + _HANDLE, hy + _HANDLE,
                                         fill="#ffffff", outline="#e69400", width=1,
                                         tags="handle")
        px_w = max(1, int(round((x1 - x0) / dw * self._orig_w)))
        px_h = max(1, int(round((y1 - y0) / dh * self._orig_h)))
        self._status_var.set("裁切区域：%dx%d 像素（比例 %.2f）" % (px_w, px_h, px_w / float(px_h)))

    # ------------------------------------------------------------------ 交互
    def _hit_test(self, px: float, py: float) -> str:
        x0, y0, x1, y1 = self._box_px()
        for name, cx, cy in (("nw", x0, y0), ("ne", x1, y0),
                             ("sw", x0, y1), ("se", x1, y1)):
            if abs(px - cx) <= _TOL and abs(py - cy) <= _TOL:
                return name
        if x0 <= px <= x1 and abs(py - y0) <= _TOL:
            return "n"
        if x0 <= px <= x1 and abs(py - y1) <= _TOL:
            return "s"
        if y0 <= py <= y1 and abs(px - x0) <= _TOL:
            return "w"
        if y0 <= py <= y1 and abs(px - x1) <= _TOL:
            return "e"
        if x0 <= px <= x1 and y0 <= py <= y1:
            return "move"
        return "new"

    def _on_press(self, event) -> None:
        px = self.canvas.canvasx(event.x)
        py = self.canvas.canvasy(event.y)
        self._drag_mode = self._hit_test(px, py)
        self._drag_start = (px, py)
        self._drag_box = self._box
        self.canvas.configure(cursor="crosshair" if self._drag_mode == "new" else "fleur")

    def _on_drag(self, event) -> None:
        if not self._drag_mode:
            return
        px = self.canvas.canvasx(event.x)
        py = self.canvas.canvasy(event.y)
        dx = (px - self._drag_start[0]) / float(self._disp_w)
        dy = (py - self._drag_start[1]) / float(self._disp_h)
        x0, y0, x1, y1 = self._drag_box
        mode = self._drag_mode
        if mode == "move":
            box = (x0 + dx, y0 + dy, x1 + dx, y1 + dy)
        elif mode == "new":
            ax = self._drag_start[0] / float(self._disp_w)
            ay = self._drag_start[1] / float(self._disp_h)
            bx = px / float(self._disp_w)
            by = py / float(self._disp_h)
            box = (min(ax, bx), min(ay, by), max(ax, bx), max(ay, by))
        else:
            if "w" in mode:
                x0 = min(x1 - poster_crops.MIN_BOX_SIDE, x0 + dx)
            if "e" in mode:
                x1 = max(x0 + poster_crops.MIN_BOX_SIDE, x1 + dx)
            if "n" in mode:
                y0 = min(y1 - poster_crops.MIN_BOX_SIDE, y0 + dy)
            if "s" in mode:
                y1 = max(y0 + poster_crops.MIN_BOX_SIDE, y1 + dy)
            box = (x0, y0, x1, y1)
        box = poster_crops.clamp_box(box)
        if self._ratio > 0:
            box = poster_crops.fit_aspect_box(box, self._ratio, self._orig_w, self._orig_h)
        self._box = box
        self._redraw()

    def _on_release(self, _event=None) -> None:
        self._drag_mode = ""
        self.canvas.configure(cursor="crosshair")

    def _on_aspect_change(self, _event=None) -> None:
        label = self._aspect_var.get()
        self._aspect_label = label
        self._ratio = aspect_ratio_for(label, self._orig_w, self._orig_h)
        if label == ORIGINAL_ASPECT_LABEL:
            # 选择“原图比例”即恢复整张原图（不裁掉任何边缘）
            self._box = (0.0, 0.0, 1.0, 1.0)
        elif self._ratio > 0:
            self._box = poster_crops.fit_aspect_box(
                self._box, self._ratio, self._orig_w, self._orig_h
            )
        self._redraw()

    def _clear_watermark(self) -> None:
        self._wm_custom_var.set("")
        for var in self._wm_quick_vars.values():
            var.set(False)
        self._wm_res_var.set(False)

    def _collect_watermark(self) -> Dict[str, Any]:
        return {
            "custom_text": ", ".join(poster_watermarks.parse_custom_labels(self._wm_custom_var.get())),
            "quick_labels": [name for name in QUICK_WATERMARK_LABELS
                             if self._wm_quick_vars[name].get()],
            "resolution": bool(self._wm_res_var.get()),
        }

    def _save(self) -> None:
        if crop_poster_by_box(self._image, self._box) is None:
            messagebox.showwarning(
                "裁切区域过小", "所选区域裁切后尺寸过小（短边需 ≥ 150 像素），请扩大裁切框后再保存。",
                parent=self,
            )
            return
        watermark = self._collect_watermark()
        try:
            self.destroy()
        except tk.TclError:
            pass
        if callable(self._on_save):
            try:
                sig = inspect.signature(self._on_save)
                params = list(sig.parameters.values())
                accepts_third = len(params) >= 3 or any(
                    p.kind == inspect.Parameter.VAR_POSITIONAL for p in params
                )
            except (TypeError, ValueError):
                accepts_third = True
            if accepts_third:
                self._on_save(self._box, self._aspect_label, watermark)
            else:
                self._on_save(self._box, self._aspect_label)

    def _reset(self) -> None:
        try:
            self.destroy()
        except tk.TclError:
            pass
        if callable(self._on_reset):
            self._on_reset()
