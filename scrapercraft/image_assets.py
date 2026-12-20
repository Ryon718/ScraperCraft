# -*- coding: utf-8 -*-
"""图片资产管理（v0.9.0）：候选收集 / 严格校验 / 缓存 / 锁定 / 替换 / 独立重试 / 写出。

所有落盘图片必须通过 ``images.validate_image_bytes``（真实格式、可解码、尺寸、角色宽高比），
不信任 URL 后缀；失败只影响该资产（可单独 retry），不影响其他图片或 NFO。
"""

from __future__ import annotations

import hashlib
import os
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from PIL import Image

from . import images as image_utils
from .paths import cache_dir as default_cache_dir
from .models import ImageCandidate, ImageDownload, Metadata
from .providers.base import provider_image_role_rules


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class ImageAsset:
    asset_id: str
    work_id: str = ""
    role: str = "poster"
    provider: str = ""
    source_url: str = ""
    cache_path: str = ""
    sha1: str = ""
    format: str = ""
    width: int = 0
    height: int = 0
    status: str = "candidate"   # candidate | validated | failed
    locked: bool = False
    source_asset_id: str = ""
    error: str = ""
    created_at: str = ""
    selected_at: str = ""

    @property
    def selected(self) -> bool:
        return bool(self.selected_at)


_ROLE_FILES = {"poster": "poster.jpg", "fanart": "fanart.jpg", "thumb": "thumb.jpg"}


class ImageManager:
    """基于 image_assets 表的图片资产管理（不自动删除任何用户文件）。"""

    def __init__(self, store: Any, cache_dir: Optional[Any] = None) -> None:
        self.store = store
        self.cache_root = Path(cache_dir) if cache_dir else (Path(default_cache_dir()) / "images")

    @staticmethod
    def _to_asset(row: Dict[str, Any]) -> ImageAsset:
        return ImageAsset(
            asset_id=str(row["asset_id"]), work_id=str(row.get("work_id") or ""),
            role=str(row.get("role") or "poster"), provider=str(row.get("provider") or ""),
            source_url=str(row.get("source_url") or ""), cache_path=str(row.get("cache_path") or ""),
            sha1=str(row.get("sha1") or ""), format=str(row.get("format") or ""),
            width=int(row.get("width") or 0), height=int(row.get("height") or 0),
            status=str(row.get("status") or "candidate"), locked=bool(row.get("locked")),
            source_asset_id=str(row.get("source_asset_id") or ""),
            error=str(row.get("error") or ""), created_at=str(row.get("created_at") or ""),
            selected_at=str(row.get("selected_at") or ""),
        )

    # ------------------------------------------------------------------ 候选
    def add_candidate(self, work_id: str, role: str, provider: str, source_url: str,
                      width: int = 0, height: int = 0) -> Optional[str]:
        url = str(source_url or "").strip()
        if not url:
            return None
        role = str(role or "poster").strip().lower()
        wid = str(work_id or "")
        existing = self.store.query_one(
            "SELECT asset_id FROM image_assets WHERE work_id=? AND role=? AND source_url=?",
            (wid, role, url),
        )
        if existing:
            return str(existing["asset_id"])
        aid = uuid.uuid4().hex
        try:
            self.store.execute(
                "INSERT INTO image_assets (asset_id, work_id, role, provider, source_url, width, "
                "height, status, locked, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (aid, wid, role, str(provider or ""), url, int(width or 0), int(height or 0),
                 "candidate", 0, _now()),
            )
            return aid
        except Exception:  # noqa: BLE001
            return None

    def collect_candidates(self, work_id: str, meta_sources: Sequence[Any]) -> List[ImageAsset]:
        """从 [(provider, Metadata) 或 MergedEntry] 收集 poster / fanart 候选并入库。"""
        ids: List[str] = []
        for item in meta_sources or []:
            if isinstance(item, (tuple, list)) and len(item) >= 2:
                provider, meta = str(item[0]), item[1]
            else:
                provider, meta = str(getattr(item, "provider", "") or ""), getattr(item, "metadata", item)
            if not isinstance(meta, Metadata):
                continue
            for url in list(meta.poster_urls or []):
                aid = self.add_candidate(work_id, "poster", provider, str(url))
                if aid and aid not in ids:
                    ids.append(aid)
            for cand in list(meta.fanart_candidates or []):
                if isinstance(cand, ImageCandidate):
                    aid = self.add_candidate(work_id, "fanart", provider, cand.url,
                                             cand.width, cand.height)
                elif isinstance(cand, dict):
                    aid = self.add_candidate(work_id, "fanart", provider,
                                             str(cand.get("url") or ""),
                                             int(cand.get("width") or 0), int(cand.get("height") or 0))
                else:
                    aid = self.add_candidate(work_id, "fanart", provider, str(cand or ""))
                if aid and aid not in ids:
                    ids.append(aid)
        return [a for a in (self.get(i) for i in ids) if a is not None]

    def get(self, asset_id: str) -> Optional[ImageAsset]:
        row = self.store.query_one("SELECT * FROM image_assets WHERE asset_id=?", (str(asset_id),))
        return self._to_asset(row) if row else None

    def list_assets(self, work_id: Optional[str] = None, role: Optional[str] = None,
                    status: Optional[str] = None) -> List[ImageAsset]:
        sql = "SELECT * FROM image_assets WHERE 1=1"
        params: List[Any] = []
        if work_id is not None:
            sql += " AND work_id=?"
            params.append(str(work_id))
        if role:
            sql += " AND role=?"
            params.append(str(role))
        if status:
            sql += " AND status=?"
            params.append(str(status))
        sql += " ORDER BY created_at, asset_id"
        return [self._to_asset(r) for r in self.store.query(sql, tuple(params))]

    # ------------------------------------------------------------------ 下载 / 校验 / 独立重试
    def _fetch(self, downloader: Any, url: str) -> ImageDownload:
        info = getattr(downloader, "download_image_info", None)
        if callable(info):
            res = info(url)
            if isinstance(res, ImageDownload):
                return res
        if hasattr(downloader, "download_image_info") and not callable(info):
            res = downloader.download_image_info(url)
            if isinstance(res, ImageDownload):
                return res
        if callable(downloader):
            res = downloader(url)
            if isinstance(res, ImageDownload):
                return res
            return ImageDownload(status=200, content_type="", data=bytes(res or b""), url=url, final_url=url)
        raw = downloader.download_image(url)
        return ImageDownload(status=200, content_type="", data=bytes(raw or b""), url=url, final_url=url)

    def _mark_failed(self, asset_id: str, error: str) -> ImageAsset:
        self.store.execute(
            "UPDATE image_assets SET status='failed', error=? WHERE asset_id=?",
            (str(error or "未知错误")[:300], str(asset_id)),
        )
        return self.get(asset_id)

    def download_and_validate(self, asset_id: str, downloader: Any) -> Optional[ImageAsset]:
        """下载并严格校验单个资产；失败记录原因（不抛异常），成功缓存为 JPEG 预览。"""
        asset = self.get(asset_id)
        if asset is None:
            return None
        try:
            dl = self._fetch(downloader, asset.source_url)
        except Exception as exc:  # noqa: BLE001
            return self._mark_failed(asset_id, "下载失败：%s" % exc)
        status = int(getattr(dl, "status", 0) or 0)
        if status < 200 or status >= 300:
            return self._mark_failed(asset_id, "下载失败：HTTP %s" % status)
        ctype = str(getattr(dl, "content_type", "") or "").lower()
        if "html" in ctype or "json" in ctype or "xml" in ctype:
            return self._mark_failed(asset_id, "响应不是图片（Content-Type=%s）" % ctype)
        data = bytes(getattr(dl, "data", b"") or b"")
        role_rules = provider_image_role_rules(downloader, provider_key=asset.provider)
        checked = image_utils.validate_image_bytes(data, asset.role, role_rules=role_rules)
        if not checked.ok:
            return self._mark_failed(asset_id, checked.reason)
        sha1 = hashlib.sha1(data).hexdigest()
        self.cache_root.mkdir(parents=True, exist_ok=True)
        cache_path = self.cache_root / ("%s.jpg" % sha1)
        try:
            image_utils.save_jpeg(checked.image, cache_path, quality=90)
        except Exception as exc:  # noqa: BLE001
            return self._mark_failed(asset_id, "缓存写入失败：%s" % exc)
        self.store.execute(
            "UPDATE image_assets SET cache_path=?, sha1=?, format=?, width=?, height=?, "
            "status='validated', error='' WHERE asset_id=?",
            (str(cache_path), sha1, checked.format, int(checked.width), int(checked.height),
             str(asset_id)),
        )
        return self.get(asset_id)

    def retry_asset(self, asset_id: str, downloader: Any) -> Optional[ImageAsset]:
        """独立重试单个资产（只重新下载/校验该图片，不影响其他资产或 NFO）。"""
        return self.download_and_validate(asset_id, downloader)

    # ------------------------------------------------------------------ 选择 / 锁定 / 替换 / 去重
    def select(self, asset_id: str, locked: bool = False) -> Optional[ImageAsset]:
        asset = self.get(asset_id)
        if asset is None or asset.status != "validated":
            return asset
        now = _now()
        self.store.execute(
            "UPDATE image_assets SET selected_at='' WHERE work_id=? AND role=? AND asset_id<>? AND locked=0",
            (asset.work_id, asset.role, asset.asset_id),
        )
        self.store.execute(
            "UPDATE image_assets SET selected_at=?, locked=CASE WHEN ? THEN 1 ELSE locked END "
            "WHERE asset_id=?",
            (now, 1 if locked else 0, asset.asset_id),
        )
        return self.get(asset_id)

    def lock(self, asset_id: str, locked: bool = True) -> Optional[ImageAsset]:
        self.store.execute("UPDATE image_assets SET locked=? WHERE asset_id=?",
                           (1 if locked else 0, str(asset_id)))
        return self.get(asset_id)

    def replace(self, work_id: str, role: str, asset_id: str) -> Optional[ImageAsset]:
        """人工替换某作品某角色的选中图片（旧锁定资产解锁，新资产锁定）。"""
        asset = self.get(asset_id)
        if asset is None or asset.status != "validated":
            return asset
        if asset.work_id != str(work_id) or asset.role != str(role):
            return None
        with self.store._connect() as conn:  # noqa: SLF001
            conn.execute(
                "UPDATE image_assets SET selected_at='', locked=0 WHERE work_id=? AND role=?",
                (str(work_id), str(role)),
            )
            conn.execute(
                "UPDATE image_assets SET selected_at=?, locked=1 WHERE asset_id=?",
                (_now(), asset.asset_id),
            )
        return self.get(asset_id)

    def selected_asset(self, work_id: str, role: str) -> Optional[ImageAsset]:
        """当前选中资产：优先已锁定的选中项，其次最近选中项，再退回最早已校验项。"""
        rows = self.store.query(
            "SELECT * FROM image_assets WHERE work_id=? AND role=? AND status='validated' "
            "ORDER BY (selected_at<>'') DESC, locked DESC, selected_at DESC, created_at ASC",
            (str(work_id), str(role)),
        )
        return self._to_asset(rows[0]) if rows else None

    def dedupe(self, work_id: str) -> int:
        """同 work+role 相同 sha1 的重复资产去重（保留锁定/已选中优先），返回删除行数。"""
        rows = self.store.query(
            "SELECT * FROM image_assets WHERE work_id=? AND sha1<>'' "
            "ORDER BY locked DESC, (selected_at<>'') DESC, created_at ASC", (str(work_id),),
        )
        seen = set()
        removed = 0
        with self.store._connect() as conn:  # noqa: SLF001
            for r in rows:
                key = (str(r["role"]), str(r["sha1"]))
                if key in seen:
                    conn.execute("DELETE FROM image_assets WHERE asset_id=?", (str(r["asset_id"]),))
                    removed += 1
                else:
                    seen.add(key)
        return removed

    # ------------------------------------------------------------------ 写出到资料库目录
    def write_role_file(self, work_id: str, role: str, directory: Any,
                        filename: Optional[str] = None) -> Optional[Path]:
        """把选中的 poster/fanart 或由 fanart/poster 派生的 thumb（400×225）原子写出。"""
        role = str(role or "poster").lower()
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / (filename or _ROLE_FILES.get(role, role + ".jpg"))
        if role == "thumb":
            source = self.selected_asset(work_id, "fanart") or self.selected_asset(work_id, "poster")
            if source is None or not Path(source.cache_path).is_file():
                return None
            try:
                with Image.open(source.cache_path) as im:
                    im.load()
                    thumb = image_utils.make_thumb(im, (400, 225))
                image_utils.save_jpeg(thumb, target, quality=88)
            except Exception:  # noqa: BLE001
                return None
            # 记录派生 thumb 资产（不参与候选锁定的自动替换判断）
            derived_url = "derived:%s:%s" % (work_id, source.asset_id)
            existing = self.store.query_one(
                "SELECT asset_id FROM image_assets WHERE work_id=? AND role='thumb' AND source_url=?",
                (str(work_id), derived_url),
            )
            try:
                data_sha = hashlib.sha1(target.read_bytes()).hexdigest()
            except OSError:
                data_sha = ""
            now = _now()
            with self.store._connect() as conn:  # noqa: SLF001
                conn.execute(
                    "INSERT OR REPLACE INTO image_assets (asset_id, work_id, role, provider, "
                    "source_url, cache_path, sha1, format, width, height, status, locked, "
                    "source_asset_id, error, created_at, selected_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (existing["asset_id"] if existing else uuid.uuid4().hex, str(work_id), "thumb",
                     "derived", derived_url, str(target), data_sha, "JPEG", 400, 225, "validated",
                     1, source.asset_id, "", now, now),
                )
            return target
        asset = self.selected_asset(work_id, role)
        if asset is None or not asset.cache_path or not Path(asset.cache_path).is_file():
            return None
        try:
            with Image.open(asset.cache_path) as im:
                im.load()
                image_utils.save_jpeg(im, target, quality=92)
        except Exception:  # noqa: BLE001
            return None
        return target
