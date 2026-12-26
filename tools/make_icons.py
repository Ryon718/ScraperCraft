# -*- coding: utf-8 -*-
"""生成 ScraperCraft 应用图标与侧边栏导航图标（方案 3「S 字标」+ 自绘线性导航图标）。

输出（assets/icons）：
  - app.ico（16/24/32/48/64/128/256 多尺寸，用于 EXE 与窗口图标）
  - app_24.png / app_32.png / app_48.png / app_64.png / app_128.png / app_256.png
  - nav/<key>.png（未选中灰）与 nav/<key>_active.png（选中黑）

可重复运行：python tools/make_icons.py
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets" / "icons"
NAV_OUT = OUT / "nav"

DARK = (20, 20, 22, 255)
WHITE = (255, 255, 255, 255)
NAV_MUTED = (110, 110, 115, 255)
NAV_ACTIVE = (17, 17, 17, 255)

SS = 4  # 超采样倍数
UNIT = 48  # 设计坐标系（48x48）


def _canvas(scale: int, size_units: float = UNIT) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    px = int(round(size_units * scale))
    img = Image.new("RGBA", (px, px), (0, 0, 0, 0))
    return img, ImageDraw.Draw(img)


def draw_app(scale: int) -> Image.Image:
    """方案 3：黑色圆角方块 + 白色粗线条 S。"""
    img, d = _canvas(scale)
    size = 48 * scale
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=12 * scale, fill=DARK)
    w = max(1, round(4.6 * scale))
    r = 6.25 * scale
    # 顶部横线
    d.line([(33 * scale, 12 * scale), (22 * scale, 12 * scale)], fill=WHITE, width=w)
    # 左半圆（上 -> 下，向左鼓）
    cx, cy = 22 * scale, 18.25 * scale
    d.arc([cx - r, cy - r, cx + r, cy + r], start=90, end=270, fill=WHITE, width=w)
    # 中间横线
    d.line([(22 * scale, 24.5 * scale), (27.5 * scale, 24.5 * scale)], fill=WHITE, width=w)
    # 右半圆（上 -> 下，向右鼓）
    cx2, cy2 = 27.5 * scale, 30.75 * scale
    d.arc([cx2 - r, cy2 - r, cx2 + r, cy2 + r], start=270, end=90, fill=WHITE, width=w)
    # 底部横线
    d.line([(27.5 * scale, 37 * scale), (13 * scale, 37 * scale)], fill=WHITE, width=w)
    # 圆头端点
    rr = w / 2
    for px, py in ((33 * scale, 12 * scale), (13 * scale, 37 * scale)):
        d.ellipse([px - rr, py - rr, px + rr, py + rr], fill=WHITE)
    return img


def _line(d: ImageDraw.ImageDraw, points, color, w: int) -> None:
    d.line(points, fill=color, width=w, joint="curve")


def draw_nav(key: str, color: tuple[int, int, int, int], scale: int) -> Image.Image:
    img, d = _canvas(scale)
    w = max(1, round(3.0 * scale))

    def s(v: float) -> float:
        return v * scale

    if key == "work":
        for x1, y1, x2, y2 in ((9, 9, 21, 21), (27, 9, 39, 21), (9, 27, 21, 39), (27, 27, 39, 39)):
            d.rounded_rectangle([s(x1), s(y1), s(x2), s(y2)], radius=s(3.6), outline=color, width=w)
    elif key == "scrape":
        pts = [(12, 31), (20, 31), (36, 13), (28, 13)]
        _line(d, [(s(x), s(y)) for x, y in pts + [pts[0]]], color, w)
        _line(d, [(s(12), s(37)), (s(27), s(37))], color, w)
    elif key == "actors":
        d.ellipse([s(17), s(11), s(31), s(25)], outline=color, width=w)
        d.arc([s(10), s(27), s(38), s(49)], start=180, end=360, fill=color, width=w)
    elif key == "tasks":
        for y in (14, 24, 34):
            d.ellipse([s(10.6), s(y - 1.7), s(14.0), s(y + 1.7)], fill=color)
            _line(d, [(s(18), s(y)), (s(38), s(y))], color, w)
    elif key == "search":
        d.ellipse([s(10), s(10), s(30), s(30)], outline=color, width=w)
        _line(d, [(s(27.5), s(27.5)), (s(38), s(38))], color, w)
    elif key == "providers":
        d.ellipse([s(10), s(10), s(38), s(38)], outline=color, width=w)
        _line(d, [(s(10), s(24)), (s(38), s(24))], color, w)
        d.ellipse([s(17), s(10), s(31), s(38)], outline=color, width=w)
    elif key == "images":
        d.rounded_rectangle([s(9), s(12), s(39), s(36)], radius=s(4), outline=color, width=w)
        _line(d, [(s(12), s(32)), (s(19), s(23)), (s(25), s(30)), (s(29.5), s(25)), (s(36), s(32))], color, w)
        d.ellipse([s(28.5), s(16.0), s(33.0), s(20.5)], fill=color)
    elif key == "library":
        pts = [(9, 35), (9, 14), (19, 14), (22, 18), (39, 18), (39, 35)]
        _line(d, [(s(x), s(y)) for x, y in pts + [pts[0]]], color, w)
    elif key == "settings":
        _line(d, [(s(9), s(15)), (s(18), s(15))], color, w)
        _line(d, [(s(30), s(15)), (s(39), s(15))], color, w)
        d.ellipse([s(19), s(10), s(29), s(20)], outline=color, width=w)
        _line(d, [(s(9), s(33)), (s(22), s(33))], color, w)
        _line(d, [(s(34), s(33)), (s(39), s(33))], color, w)
        d.ellipse([s(23), s(28), s(33), s(38)], outline=color, width=w)
    else:
        raise ValueError("unknown nav icon: %s" % key)
    return img


def _downsample(img: Image.Image, target: int) -> Image.Image:
    return img.resize((target, target), Image.LANCZOS)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    NAV_OUT.mkdir(parents=True, exist_ok=True)

    master = draw_app(SS * 8)  # 384 单位画布 -> 1536px 高精度
    master256 = _downsample(master, 256)
    master256.save(OUT / "app.ico", format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    for size in (24, 32, 48, 64, 128, 256):
        _downsample(master, size).save(OUT / ("app_%d.png" % size), format="PNG")

    nav_keys = ("work", "scrape", "actors", "tasks", "search", "providers", "images", "library", "settings")
    for key in nav_keys:
        for suffix, color in (("", NAV_MUTED), ("_active", NAV_ACTIVE)):
            img = draw_nav(key, color, SS * 2)  # 96 单位画布 -> 384px
            _downsample(img, 48).save(NAV_OUT / ("%s%s.png" % (key, suffix)), format="PNG")
    print("icons written to", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
