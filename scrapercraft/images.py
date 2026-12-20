# -*- coding: utf-8 -*-
"""图片解码、格式检测、严格校验与 JPEG 保存（v0.9.0）。

- ``detect_format`` / ``validate_image_bytes``：不信任 URL 后缀，按真实内容（魔数 + Pillow
  解码）判断；仅接受 JPEG / PNG / WebP；拒绝 HTML/JSON/SVG/GIF/损坏/截断文件；
- 按角色校验宽高比（poster / fanart / still / avatar），不强制裁切原图；
- ``to_jpeg_rgb``：透明 PNG/WebP 合成白底再转 RGB；
- ``make_thumb``：统一生成 400×225（cover + 中心裁剪，仅用于派生 thumb.jpg）；
- 旧 ``decode_image`` / ``make_thumbnail`` 保留兼容（预览与旧标题前缀模式）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Optional

from PIL import Image

from .config import VIDEO_EXTS

try:  # Pillow >= 9.1
    _LANCZOS = Image.Resampling.LANCZOS
except AttributeError:  # pragma: no cover - 旧版 Pillow
    _LANCZOS = Image.LANCZOS

MAX_IMAGE_BYTES = 30 * 1024 * 1024
MAX_IMAGE_PIXELS = 80_000_000
ALLOWED_FORMATS = ("JPEG", "PNG", "WEBP")
# 角色 -> (最小宽高比, 最大宽高比, 是否要求横版)
_ROLE_RULES = {
    "poster": (0.4, 1.0, False),
    "fanart": (1.3, 4.0, True),
    "still": (1.3, 4.0, True),
    "avatar": (0.5, 1.2, False),
    "thumb": (1.2, 2.4, True),
}


def _magic_format(raw: bytes) -> str:
    if len(raw) >= 3 and raw[:3] == b"\xff\xd8\xff":
        return "JPEG"
    if len(raw) >= 8 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "PNG"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "WEBP"
    return ""


def detect_format(raw: bytes) -> str:
    """检测图片真实格式（魔数 + Pillow）：返回 JPEG/PNG/WEBP，其他/非图片返回空字符串。"""
    if not raw or not isinstance(raw, (bytes, bytearray)):
        return ""
    data = bytes(raw)
    magic = _magic_format(data)
    if not magic:
        return ""
    try:
        with Image.open(BytesIO(data)) as probe:
            fmt = str(probe.format or "").upper()
            probe.verify()
    except Exception:  # noqa: BLE001
        return ""
    if fmt not in ALLOWED_FORMATS:
        return ""
    # 魔数与解码格式必须一致（防止拼接/伪装文件）
    if magic != fmt:
        return ""
    return fmt


def to_jpeg_rgb(im: Image.Image) -> Image.Image:
    """转 RGB：带透明通道的 PNG/WebP 先合成到白底，避免透明区域变黑。"""
    mode = im.mode
    if mode in ("RGBA", "LA") or (mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[-1])
        return background
    return im.convert("RGB")


@dataclass
class ImageValidation:
    ok: bool
    reason: str = ""
    format: str = ""
    width: int = 0
    height: int = 0
    image: Optional[Image.Image] = None


def validate_image_bytes(raw: bytes, role: str = "poster", *,
                         min_side: int = 150, max_side: int = 8000,
                         max_bytes: int = MAX_IMAGE_BYTES,
                         max_pixels: int = MAX_IMAGE_PIXELS,
                         role_rules: Optional[dict] = None) -> ImageValidation:
    """严格校验图片字节：真实格式、可解码、尺寸、像素上限与角色宽高比。

    role_rules 可选：调用方（如特定 Provider 的图片角色策略）传入受控的角色规则覆盖，
    只影响本次校验，不修改全局 ``_ROLE_RULES``；默认行为对所有数据源保持不变。
    """
    if not raw or not isinstance(raw, (bytes, bytearray)):
        return ImageValidation(ok=False, reason="空图片数据")
    data = bytes(raw)
    if len(data) > int(max_bytes):
        return ImageValidation(ok=False, reason="图片超过大小上限（%d 字节）" % int(max_bytes))
    fmt = detect_format(data)
    if not fmt:
        return ImageValidation(ok=False, reason="不是受支持的图片格式（仅 JPEG/PNG/WebP，拒绝 HTML/损坏文件）")
    try:
        with Image.open(BytesIO(data)) as probe:
            probe.verify()
        with Image.open(BytesIO(data)) as im:
            im.load()
            width, height = int(im.width), int(im.height)
            if width <= 0 or height <= 0:
                return ImageValidation(ok=False, reason="图片尺寸无效", format=fmt)
            if width * height > int(max_pixels):
                return ImageValidation(ok=False, reason="图片像素数过大（疑似解压炸弹）", format=fmt,
                                       width=width, height=height)
            if min(width, height) < int(min_side):
                return ImageValidation(ok=False, reason="图片尺寸过小（短边 %d < %d）" % (
                    min(width, height), int(min_side)), format=fmt, width=width, height=height)
            if max(width, height) > int(max_side):
                return ImageValidation(ok=False, reason="图片尺寸过大（长边 %d > %d）" % (
                    max(width, height), int(max_side)), format=fmt, width=width, height=height)
            rules = _ROLE_RULES
            if role_rules:
                merged = dict(_ROLE_RULES)
                for key, value in role_rules.items():
                    try:
                        lo, hi, landscape = value
                        merged[str(key).strip().lower()] = (float(lo), float(hi), bool(landscape))
                    except (TypeError, ValueError):
                        continue
                rules = merged
            rule = rules.get(str(role or "poster").lower())
            if rule:
                lo, hi, must_landscape = rule
                ratio = width / float(height)
                if must_landscape and width <= height:
                    return ImageValidation(ok=False, reason="%s 需要横版图片" % role,
                                           format=fmt, width=width, height=height)
                if ratio < lo or ratio > hi:
                    return ImageValidation(ok=False, reason="%s 宽高比 %.3f 超出允许范围（%.1f–%.1f）" % (
                        role, ratio, lo, hi), format=fmt, width=width, height=height)
            rgb = to_jpeg_rgb(im)
            return ImageValidation(ok=True, reason="", format=fmt, width=width, height=height, image=rgb)
    except Exception:  # noqa: BLE001 - 损坏/截断文件
        return ImageValidation(ok=False, reason="图片无法解码（损坏或截断）", format=fmt)


def decode_image(raw: bytes) -> Optional[Image.Image]:
    """把下载到的字节解码为 RGB 图像；损坏 / 非图片返回 None（用于预览，宽松）。"""
    if not raw:
        return None
    try:
        with Image.open(BytesIO(raw)) as probe:
            probe.verify()
        with Image.open(BytesIO(raw)) as im:
            im.load()
            return to_jpeg_rgb(im)
    except Exception:  # noqa: BLE001 - 任何解析异常都视为无效图片
        return None


def load_image_file(path) -> Optional[Image.Image]:
    try:
        with Image.open(path) as im:
            im.load()
            return to_jpeg_rgb(im)
    except Exception:  # noqa: BLE001
        return None


def save_jpeg(im: Image.Image, path, quality: int = 92) -> None:
    """原子写入 JPEG：先写 .tmp 再替换，避免留下半个文件；透明图合成白底。"""
    path = Path(path)
    if path.suffix.lower() in VIDEO_EXTS:
        raise ValueError("拒绝写入视频文件扩展名：%s" % path.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    rgb = to_jpeg_rgb(im)
    rgb.save(tmp, "JPEG", quality=quality, optimize=True)
    os.replace(tmp, path)


def make_thumbnail(im: Image.Image, max_width: int = 400) -> Image.Image:
    """旧接口：按最大宽度等比缩放（标题前缀模式继续使用）。"""
    w, h = im.size
    if w <= max_width:
        return im.copy()
    ratio = max_width / float(w)
    return im.resize((max_width, max(1, int(round(h * ratio)))), _LANCZOS)


def make_thumb(im: Image.Image, size=(400, 225)) -> Image.Image:
    """生成统一 400×225 缩略图：按 cover 缩放后中心裁剪（仅用于 thumb.jpg，不改原图）。"""
    target_w, target_h = int(size[0]), int(size[1])
    rgb = to_jpeg_rgb(im)
    w, h = rgb.size
    if w <= 0 or h <= 0:
        return Image.new("RGB", (target_w, target_h), (255, 255, 255))
    scale = max(target_w / float(w), target_h / float(h))
    new_w = max(target_w, int(round(w * scale)))
    new_h = max(target_h, int(round(h * scale)))
    resized = rgb.resize((new_w, new_h), _LANCZOS)
    left = max(0, (new_w - target_w) // 2)
    top = max(0, (new_h - target_h) // 2)
    return resized.crop((left, top, left + target_w, top + target_h))
