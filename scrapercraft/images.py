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

import hashlib
import os
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Optional, Sequence

from PIL import Image, ImageDraw, ImageFont

from .config import VIDEO_EXTS
from .paths import cache_dir as default_cache_dir

try:  # Pillow >= 9.1
    _LANCZOS = Image.Resampling.LANCZOS
    _BICUBIC = Image.Resampling.BICUBIC
except AttributeError:  # pragma: no cover - 旧版 Pillow
    _LANCZOS = Image.LANCZOS
    _BICUBIC = Image.BICUBIC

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


# ------------------------------------------------------------------ Poster 水印（最终输出阶段）


def _watermark_labels(labels: Optional[Sequence[Any]]) -> list:
    """归一化水印标签：只保留三项，固定顺序「中文字幕 + 破解 + LTX」。"""
    values = {str(x).strip() for x in (labels or []) if str(x or "").strip()}
    return [name for name in ("中文字幕", "破解", "LTX") if name in values]


_WATERMARK_COLORS = {
    "中文字幕": (30, 100, 210, 190),
    "破解": (198, 40, 40, 190),
    "LTX": (128, 62, 178, 190),
}
_CUSTOM_WATERMARK_COLORS = (
    (20, 145, 140, 190),   # 青绿
    (215, 120, 30, 190),   # 橙
    (105, 85, 185, 190),   # 紫
)


def _watermark_font(size: int):
    """优先使用系统中文字体（加粗），找不到时回退默认字体，绝不因字体缺失失败。"""
    candidates = [
        str(os.environ.get("SCRAPERCRAFT_WATERMARK_FONT") or ""),
        "C:/Windows/Fonts/msyhbd.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/msyh.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    ]
    for path in candidates:
        if not path or not os.path.isfile(path):
            continue
        try:
            return ImageFont.truetype(path, size)
        except Exception:  # noqa: BLE001 - 字体损坏则尝试下一个
            continue
    return ImageFont.load_default()


def apply_resolution_badge(im: Image.Image, label: str) -> Image.Image:
    """在海报右下角绘制深色半透明分辨率角标（如 1080P / 4K），返回同尺寸新图。"""
    rgb = to_jpeg_rgb(im)
    text = str(label or "").strip().upper()
    if not text:
        return rgb.copy()
    width, height = rgb.size
    font_size = max(12, min(34, min(width, height) // 16))
    font = _watermark_font(font_size)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1), (0, 0, 0, 0)))
    box = probe.textbbox((0, 0), text, font=font)
    text_w = max(1, box[2] - box[0])
    text_h = max(1, box[3] - box[1])
    pad_x = max(6, font_size // 2)
    pad_y = max(3, font_size // 5)
    margin = max(4, min(width, height) // 50)
    badge_w = text_w + 2 * pad_x
    badge_h = text_h + 2 * pad_y
    badge = Image.new("RGBA", (badge_w, badge_h), (0, 0, 0, 0))
    ImageDraw.Draw(badge).rounded_rectangle(
        (0, 0, badge_w - 1, badge_h - 1), radius=max(3, font_size // 5),
        fill=(0, 0, 0, 165),
    )
    ImageDraw.Draw(badge).text(
        (pad_x - box[0], pad_y - box[1]), text, font=font, fill=(255, 255, 255, 255)
    )
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    x = max(0, width - badge_w - margin)
    y = max(0, height - badge_h - margin)
    layer.alpha_composite(badge, (int(x), int(y)))
    return Image.alpha_composite(rgb.convert("RGBA"), layer).convert("RGB")


def apply_custom_watermark_badges(im: Image.Image, custom_text: Optional[Any]) -> Image.Image:
    """在海报左上角绘制自定义文字横向半透明胶囊标签（最多 3 组，按青绿/橙/紫着色）。

    与右上角斜角快捷标签、右下角分辨率角标分区显示，长文字自动缩小字号并限制宽度，
    不会沿对角线漂移到画面中部或遮挡封面主体。
    """
    from .poster_watermarks import parse_custom_labels
    words = parse_custom_labels(custom_text)
    rgb = to_jpeg_rgb(im)
    if not words:
        return rgb.copy()
    width, height = rgb.size
    base_size = max(12, min(36, min(width, height) // 18))
    margin = max(4, min(width, height) // 50)
    gap = max(2, margin // 2)
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1), (0, 0, 0, 0)))
    y = margin
    for idx, text in enumerate(words):
        size = max(12, min(base_size, int(width * 0.85 / max(1, len(text)))))
        font = _watermark_font(size)
        box = probe.textbbox((0, 0), text, font=font)
        text_w = max(1, box[2] - box[0])
        text_h = max(1, box[3] - box[1])
        pad_x = max(6, size // 2)
        pad_y = max(3, size // 5)
        badge_w = min(max(1, width - 2 * margin), text_w + 2 * pad_x)
        badge_h = text_h + 2 * pad_y
        if y + badge_h > height - margin:
            break
        badge = Image.new("RGBA", (badge_w, badge_h), (0, 0, 0, 0))
        drawer = ImageDraw.Draw(badge)
        color = _CUSTOM_WATERMARK_COLORS[idx % len(_CUSTOM_WATERMARK_COLORS)]
        drawer.rounded_rectangle(
            (0, 0, badge_w - 1, badge_h - 1), radius=max(3, size // 5), fill=color
        )
        drawer.text((pad_x - box[0], pad_y - box[1]), text, font=font,
                    fill=(255, 255, 255, 255))
        layer.alpha_composite(badge, (int(margin), int(y)))
        y += badge_h + gap
    return Image.alpha_composite(rgb.convert("RGBA"), layer).convert("RGB")


def apply_poster_watermark(im: Image.Image, labels: Optional[Sequence[Any]],
                           *, resolution: Optional[str] = None,
                           custom_text: Optional[Any] = None) -> Image.Image:
    """在海报右上角绘制斜角半透明标签、左上角绘制自定义文字胶囊、右下角绘制分辨率角标。

    破解 = 红色半透明；中文字幕 = 蓝色半透明；LTX = 紫色半透明；
    自定义文字按青绿 / 橙 / 紫依次着色，字长时自动缩小字号。
    斜角标签沿右上角对角线错开，最多 3 项，只占右上角边缘区域，不遮挡海报主体。
    无标签且无分辨率时原样返回副本（不缩放、不裁切原图）。
    """
    from .poster_watermarks import parse_custom_labels
    values = _watermark_labels(labels)
    custom = parse_custom_labels(custom_text)
    res_text = str(resolution or "").strip()
    rgb = to_jpeg_rgb(im)
    if not values and not custom and not res_text:
        return rgb.copy()
    width, height = rgb.size
    font_size = max(12, min(56, min(width, height) // 12))
    margin = max(2, min(width, height) // 60)
    gap = max(2, margin // 2)
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1), (0, 0, 0, 0)))
    font = _watermark_font(font_size)
    padding = max(3, font_size // 4)
    for index, label in enumerate(values[:3]):
        color = _WATERMARK_COLORS.get(label, (30, 100, 210, 190))
        box = probe.textbbox((0, 0), label, font=font)
        text_w = max(1, box[2] - box[0])
        text_h = max(1, box[3] - box[1])
        band = Image.new("RGBA", (text_w + 2 * padding, text_h + 2 * padding), color)
        drawer = ImageDraw.Draw(band)
        drawer.text((padding - box[0], padding - box[1]), label, font=font,
                    fill=(255, 255, 255, 255))
        rotated = band.rotate(45, expand=True, resample=_BICUBIC)
        step = rotated.height + gap
        x = width - rotated.width - margin - index * step
        y = margin + index * step
        x = max(0, min(x, max(0, width - rotated.width)))
        y = max(0, min(y, max(0, height - rotated.height)))
        layer.alpha_composite(rotated, (int(x), int(y)))
    out = Image.alpha_composite(rgb.convert("RGBA"), layer).convert("RGB")
    if custom:
        out = apply_custom_watermark_badges(out, custom)
    if res_text:
        out = apply_resolution_badge(out, res_text)
    return out


def watermark_original_path(target, cache_root=None) -> Path:
    """干净底图（无水印 Poster）的缓存路径：按目标绝对路径生成稳定 key。"""
    root = (Path(cache_root) if cache_root else default_cache_dir()) / "watermark_original"
    key = hashlib.sha1(os.path.normcase(os.path.abspath(str(target))).encode("utf-8")).hexdigest()
    return root / (key + ".jpg")


def save_poster_with_watermark(im: Image.Image, target, labels: Optional[Sequence[Any]] = None,
                               *, cache_root=None, quality: int = 92,
                               resolution: Optional[str] = None,
                               custom_text: Optional[Any] = None) -> Path:
    """最终 Poster 输出统一入口：先留干净底图，再按属性写带水印海报。

    每次都从传入的干净图像重新绘制，不存在重复叠加；无属性时直接写原图。
    ``resolution`` 为简短规格（如 1080P / 4K），传入时在右下角绘制角标；
    ``custom_text`` 为手动裁切弹窗填写的任意自定义水印文字。
    """
    target = Path(target)
    clean = to_jpeg_rgb(im)
    save_jpeg(clean, watermark_original_path(target, cache_root), quality=quality)
    save_jpeg(apply_poster_watermark(clean, labels, resolution=resolution,
                                     custom_text=custom_text),
              target, quality=quality)
    return target


def regenerate_unwatermarked_poster(target, cache_root=None) -> bool:
    """从缓存的干净底图重新生成无水印 Poster（供人工恢复 / 重新生成）。"""
    clean = watermark_original_path(target, cache_root)
    image = load_image_file(clean)
    if image is None:
        return False
    save_jpeg(image, target)
    return True


def make_thumbnail(im: Image.Image, max_width: int = 400) -> Image.Image:
    """旧接口：按最大宽度等比缩放（标题前缀模式继续使用）。"""
    w, h = im.size
    if w <= max_width:
        return im.copy()
    ratio = max_width / float(w)
    return im.resize((max_width, max(1, int(round(h * ratio)))), _LANCZOS)


POSTER_CROP_ASPECT = 2.0 / 3.0
POSTER_CROP_MIN_SIDE = 150


def crop_fanart_to_poster(im: Image.Image, anchor: str = "center",
                          aspect: float = POSTER_CROP_ASPECT,
                          min_side: int = POSTER_CROP_MIN_SIDE) -> Optional[Image.Image]:
    """从横版 Fanart 裁出竖版 Poster（仅作无合格竖版海报时的兜底，不修改原图）。

    - 仅接受横版输入（宽 > 高），以整幅高度为基准按 aspect（默认 2:3）裁切；
    - anchor: center（居中）/ left（左对齐）/ right（右对齐）；
    - 裁切后短边不足 min_side 时返回 None，不伪造低分辨率 Poster；
    - 返回新的 RGB 图像，原 Fanart 对象与文件保持不变。
    """
    if im is None:
        return None
    rgb = to_jpeg_rgb(im)
    width, height = rgb.size
    if width <= 0 or height <= 0 or width <= height:
        return None
    try:
        ratio = float(aspect)
    except (TypeError, ValueError):
        ratio = POSTER_CROP_ASPECT
    if ratio <= 0:
        ratio = POSTER_CROP_ASPECT
    target_w = min(width, int(round(height * ratio)))
    if target_w < int(min_side) or height < int(min_side):
        return None
    key = str(anchor or "center").strip().lower()
    if key == "right":
        left = width - target_w
    elif key == "left":
        left = 0
    else:
        left = (width - target_w) // 2
    return rgb.crop((left, 0, left + target_w, height))


def crop_poster_right(im: Image.Image, aspect: float = POSTER_CROP_ASPECT,
                      min_side: int = POSTER_CROP_MIN_SIDE) -> Optional[Image.Image]:
    """“自动裁切右边”开关的实现：仅当原图比目标海报比例更宽时，从右侧裁出目标比例。

    - 原图已是竖版海报比例或更窄时原样返回副本，不主动改变比例；
    - 裁切后短边不足 min_side 时返回 None（不伪造低分辨率 Poster）；
    - 返回新 RGB 图像，传入的原图对象与磁盘文件保持不变。
    """
    if im is None:
        return None
    rgb = to_jpeg_rgb(im)
    width, height = rgb.size
    if width <= 0 or height <= 0:
        return None
    try:
        ratio = float(aspect)
    except (TypeError, ValueError):
        ratio = POSTER_CROP_ASPECT
    if ratio <= 0:
        ratio = POSTER_CROP_ASPECT
    if width / float(height) <= ratio + 1e-6:
        return rgb.copy()
    target_w = min(width, int(round(height * ratio)))
    if target_w < int(min_side) or height < int(min_side):
        return None
    return rgb.crop((width - target_w, 0, width, height))


def crop_poster_by_box(im: Image.Image, box,
                       min_side: int = POSTER_CROP_MIN_SIDE) -> Optional[Image.Image]:
    """按归一化裁切框 (x0, y0, x1, y1) 从原图裁出最终 Poster（不改原图）。"""
    from .poster_crops import normalize_box
    norm = normalize_box(box or ())
    if norm is None or im is None:
        return None
    rgb = to_jpeg_rgb(im)
    width, height = rgb.size
    if width <= 0 or height <= 0:
        return None
    x0, y0, x1, y1 = norm
    left = max(0, int(round(x0 * width)))
    top = max(0, int(round(y0 * height)))
    right = min(width, max(left + 1, int(round(x1 * width))))
    bottom = min(height, max(top + 1, int(round(y1 * height))))
    if right - left < int(min_side) or bottom - top < int(min_side):
        return None
    return rgb.crop((left, top, right, bottom))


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
