# -*- coding: utf-8 -*-
"""Poster 手工裁切区域持久化与几何计算。

- 按数据源原图 URL 的 SHA1 作为键保存归一化裁切框 ``(x0, y0, x1, y1)``，
  只影响同一张原图对应的影片，不改动任何已有图片或配置方案；
- 存储位置 ``data/poster_crops.json``（原子写入，损坏时静默回退为空）；
- 提供纯函数几何工具，供 GUI 原图裁切编辑器与离线测试共用。
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

from .paths import cache_dir as default_cache_dir

FILENAME = "poster_crops.json"
MIN_BOX_SIDE = 0.02  # 归一化最小边长（2%）


def _store_path(cache_root=None) -> Path:
    root = Path(cache_root) if cache_root else Path(default_cache_dir())
    return root / FILENAME


def _url_key(source_url: str) -> str:
    return hashlib.sha1(str(source_url or "").strip().encode("utf-8")).hexdigest()


def _load(path: Path) -> Dict[str, Any]:
    try:
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def normalize_box(box: Sequence[Any]) -> Optional[Tuple[float, float, float, float]]:
    """把裁切框归一化为 [0,1] 内的 (x0, y0, x1, y1)，无效返回 None。"""
    try:
        vals = [float(x) for x in box]
    except (TypeError, ValueError):
        return None
    if len(vals) != 4:
        return None
    vals = [min(1.0, max(0.0, v)) for v in vals]
    x0, y0, x1, y1 = vals
    if x1 - x0 < MIN_BOX_SIDE or y1 - y0 < MIN_BOX_SIDE:
        return None
    return (x0, y0, x1, y1)


def clamp_box(box: Sequence[float]) -> Tuple[float, float, float, float]:
    """约束裁切框在画布内且保持最小边长。"""
    try:
        x0, y0, x1, y1 = (float(v) for v in box)
    except (TypeError, ValueError):
        return (0.0, 0.0, 1.0, 1.0)
    x0, x1 = min(x0, x1), max(x0, x1)
    y0, y1 = min(y0, y1), max(y0, y1)
    x0, y0 = min(1.0, max(0.0, x0)), min(1.0, max(0.0, y0))
    x1, y1 = min(1.0, max(0.0, x1)), min(1.0, max(0.0, y1))
    if x1 - x0 < MIN_BOX_SIDE:
        x1 = min(1.0, x0 + MIN_BOX_SIDE)
        x0 = max(0.0, x1 - MIN_BOX_SIDE)
    if y1 - y0 < MIN_BOX_SIDE:
        y1 = min(1.0, y0 + MIN_BOX_SIDE)
        y0 = max(0.0, y1 - MIN_BOX_SIDE)
    return (x0, y0, x1, y1)


def fit_aspect_box(box: Sequence[float], aspect: float,
                   image_w: int = 1, image_h: int = 1) -> Tuple[float, float, float, float]:
    """按目标宽高比调整裁切框（保持中心，超出画布时收缩），返回归一化框。

    aspect 为像素宽/高比；None 或 <=0 时保持原框。
    """
    x0, y0, x1, y1 = clamp_box(box)
    try:
        ratio = float(aspect)
    except (TypeError, ValueError):
        return (x0, y0, x1, y1)
    if ratio <= 0 or image_w <= 0 or image_h <= 0:
        return (x0, y0, x1, y1)
    # 归一化坐标下的宽高比 = pixel_ratio * (image_h / image_w)
    norm_ratio = ratio * (float(image_h) / float(image_w))
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    w, h = x1 - x0, y1 - y0
    if w / h > norm_ratio:
        w = h * norm_ratio
    else:
        h = w / norm_ratio
    if w > 1.0:
        w, h = 1.0, 1.0 / norm_ratio
    if h > 1.0:
        h, w = 1.0, norm_ratio
    x0 = min(1.0 - w, max(0.0, cx - w / 2.0))
    y0 = min(1.0 - h, max(0.0, cy - h / 2.0))
    return clamp_box((x0, y0, x0 + w, y0 + h))


def default_right_box(image_w: int, image_h: int, aspect: float = 2.0 / 3.0):
    """与“自动裁切右边”一致的默认框：从右侧取 2:3；已是竖版则取整图。"""
    if image_w <= 0 or image_h <= 0:
        return (0.0, 0.0, 1.0, 1.0)
    current = image_w / float(image_h)
    if current <= aspect:
        return (0.0, 0.0, 1.0, 1.0)
    width_frac = aspect / current
    return clamp_box((1.0 - width_frac, 0.0, 1.0, 1.0))


def normalize_watermark(value: Any) -> Dict[str, Any]:
    """归一化手工裁切弹窗的自定义水印配置。

    - ``custom_text``：任意自定义文字，逗号/分号/换行等分隔，最多 3 项、每项 12 字；
    - ``quick_labels``：仅保留 LTX / 破解 / 中文字幕，固定顺序去重；
    - ``resolution``：是否绘制右下角分辨率角标。
    """
    from . import poster_watermarks
    if not isinstance(value, Mapping):
        return {"custom_text": "", "quick_labels": [], "resolution": False}
    words = poster_watermarks.parse_custom_labels(value.get("custom_text"))
    return {
        "custom_text": ", ".join(words),
        "quick_labels": list(poster_watermarks.normalize_labels(value.get("quick_labels") or ())),
        "resolution": bool(value.get("resolution", False)),
    }


def get_manual_crop(source_url: str, *, cache_root=None) -> Optional[Dict[str, Any]]:
    """按原图 URL 读取已保存的手工裁切区域；无记录或记录损坏返回 None。

    旧记录没有 ``watermark`` 键时返回 ``None``（沿用设置页默认水印规则）；
    新记录返回归一化后的 ``watermark`` 字典，供整理链路与手工回写沿用。
    """
    if not str(source_url or "").strip():
        return None
    entry = _load(_store_path(cache_root)).get(_url_key(source_url))
    if not isinstance(entry, dict):
        return None
    box = normalize_box(entry.get("box") or ())
    if box is None:
        return None
    wm_entry = entry.get("watermark")
    return {
        "box": list(box), "aspect": str(entry.get("aspect") or "free"),
        "source_url": str(entry.get("source_url") or source_url),
        "updated_at": str(entry.get("updated_at") or ""),
        "watermark": normalize_watermark(wm_entry) if isinstance(wm_entry, Mapping) else None,
    }


def save_manual_crop(source_url: str, box: Sequence[Any], aspect: str = "free",
                     *, cache_root=None, watermark: Any = None) -> Optional[Dict[str, Any]]:
    """保存手工裁切区域及可选自定义水印；返回保存后的记录，无效输入返回 None。

    ``watermark=None`` 时保留已有记录中的水印配置，不破坏先前设置。
    """
    norm = normalize_box(box)
    if norm is None or not str(source_url or "").strip():
        return None
    path = _store_path(cache_root)
    data = _load(path)
    key = _url_key(source_url)
    if watermark is None:
        old = data.get(key)
        wm = old.get("watermark") if isinstance(old, dict) else None
        wm = normalize_watermark(wm) if isinstance(wm, Mapping) else None
    else:
        wm = normalize_watermark(watermark)
    entry = {"source_url": str(source_url), "box": list(norm),
             "aspect": str(aspect or "free"),
             "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    if wm is not None:
        entry["watermark"] = wm
    data[key] = entry
    _save(path, data)
    return entry


def delete_manual_crop(source_url: str, *, cache_root=None) -> bool:
    """删除某原图 URL 的手工裁切区域；返回是否确实删除了记录。"""
    if not str(source_url or "").strip():
        return False
    path = _store_path(cache_root)
    data = _load(path)
    key = _url_key(source_url)
    if key not in data:
        return False
    data.pop(key, None)
    _save(path, data)
    return True
