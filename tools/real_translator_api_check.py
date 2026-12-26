# -*- coding: utf-8 -*-
"""本地 JAV & Movie Translator 翻译 API 真实联调脚本（不写入任何 API Key）。

用法：
    py -3.13 tools/real_translator_api_check.py [--out-dir DIR]

Key 读取顺序：
    1. 环境变量 SCRAPERCRAFT_TRANSLATOR_API_KEY
    2. dist/config.json -> translation.api_key
    3. config.json -> translation.api_key
脚本产物（日志/结果/NFO 样例）全部脱敏，不包含 Key。
"""

from __future__ import annotations

import argparse
import copy
import io
import json
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from scrapercraft import local_translator_api as lta  # noqa: E402
from scrapercraft import pipeline, translator  # noqa: E402
from scrapercraft.config import TranslationSettings  # noqa: E402
from scrapercraft.http_client import redact_secrets  # noqa: E402
from scrapercraft.models import ImageCandidate, Metadata, SearchResult  # noqa: E402
from scrapercraft.nfo import build_nfo  # noqa: E402
from scrapercraft.providers.base import BaseProvider  # noqa: E402
from scrapercraft.taskstore import TaskStore  # noqa: E402

POSTER_URL = "https://img.example.test/poster.jpg"
FANART_URL = "https://img.example.test/fanart.jpg"
SNOS_TITLE = "朝、何食わぬ顔で旦那を見送ったあと、ご近所愛人宅でマゾ調教される平日の昼下がり みなみ羽琉"
SNOS_TITLE_WITH_CODE = "SNOS-469 " + SNOS_TITLE
SNOS_PLOT = (
    "みなみ羽琉。既婚。爆乳。ドM。ある日、ご近所の奥さんに誘われて、平日の昼下がりに"
    "自宅へ招かれる。そこで待っていたのは、彼女の知らない背徳の時間だった。"
)
SNOS_STUDIO = "エスワン ナンバーワンスタイル"
WESTERN_TITLE = "Brazzers - Hot Wife Takes A Big Cock While Husband Watches"
WESTERN_PLOT = (
    "Ava Addams is a horny housewife who loves to show off her big tits and take a "
    "hard cock while her husband watches from the corner."
)
WESTERN_ACTORS = ["Ava Addams", "Keiran Lee"]
WESTERN_STUDIO = "Brazzers"


def make_jpeg(width: int = 600, height: int = 900, seed: int = 0) -> bytes:
    im = Image.effect_noise((width, height), 64 + seed).convert("RGB")
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def make_snos_meta() -> Metadata:
    return Metadata(
        provider="fanza", id="snos00469", title=SNOS_TITLE, original_title=SNOS_TITLE,
        number="SNOS-469", kind="movie", is_tv=False,
        year="2026", premiered="2026-11-20", runtime=149, rating=8.1,
        studio=SNOS_STUDIO, publisher="S1 NO.1 STYLE",
        actors=["みなみ羽琉"], directors=["赤井彗星"],
        genres=["単体作品", "拘束", "超乳", "人妻・主婦", "SM", "独占配信", "4K", "高画质"],
        tags=["単体作品", "拘束", "超乳", "人妻・主婦", "SM", "独占配信", "4K", "高画质"],
        plot=SNOS_PLOT, countries=["日本"], languages=["ja"],
        poster_urls=[POSTER_URL], fanart_candidates=[ImageCandidate(url=FANART_URL, width=1600, height=900)],
        detail_url="https://example.test/snos00469",
        external_ids={"fanza": "snos00469"},
    )


def make_western_meta() -> Metadata:
    return Metadata(
        provider="theporndb", id="western-001", title=WESTERN_TITLE, original_title=WESTERN_TITLE,
        number="", kind="movie", is_tv=False,
        year="2024", premiered="2024-03-15", runtime=32, rating=7.2,
        studio=WESTERN_STUDIO, actors=list(WESTERN_ACTORS), directors=["Director X"],
        genres=["Big Tits", "Housewife"], tags=["Big Tits", "Housewife"],
        plot=WESTERN_PLOT, countries=["United States"], languages=["en"],
        poster_urls=[POSTER_URL], fanart_candidates=[ImageCandidate(url=FANART_URL, width=1600, height=900)],
        detail_url="https://example.test/western-001",
        external_ids={"theporndb": "western-001"},
    )


def make_alias_meta() -> Metadata:
    return Metadata(
        provider="moodyz_demo", id="alias-001",
        title="深田英美 えいみ 深田えいみ 人気作品 深田えいみ えいみ 深田英美",
        original_title="深田英美 えいみ 深田えいみ 人気作品 深田えいみ えいみ 深田英美",
        number="MIDE-999", kind="movie", is_tv=False, year="2025",
        studio="MOODYZ", actors=["深田英美"],
        plot="深田英美（えいみ）として知られる深田えいみが、えいみ名義で登場する話題作。",
        countries=["日本"], languages=["ja"],
        poster_urls=[POSTER_URL], fanart_candidates=[ImageCandidate(url=FANART_URL, width=1600, height=900)],
        detail_url="https://example.test/alias-001",
        external_ids={"moodyz": "alias-001"},
    )


class Recorder:
    def __init__(self, api_key: str) -> None:
        self.api_key = api_key
        self.lines: List[str] = []

    def log(self, message: str) -> None:
        text = str(message or "")
        if self.api_key:
            text = text.replace(self.api_key, "***")
        try:
            text = redact_secrets(text, [self.api_key] if self.api_key else None)
        except Exception:  # noqa: BLE001
            pass
        if self.api_key:
            text = text.replace(self.api_key, "***")
        line = "[%s] %s" % (time.strftime("%H:%M:%S"), text)
        self.lines.append(line)
        print(line)

    def scrub(self, value: Any) -> Any:
        text = json.dumps(value, ensure_ascii=False, default=str)
        if self.api_key:
            text = text.replace(self.api_key, "***")
        try:
            text = redact_secrets(text, [self.api_key] if self.api_key else None)
        except Exception:  # noqa: BLE001
            pass
        if self.api_key:
            text = text.replace(self.api_key, "***")
        return json.loads(text)


def load_settings() -> TranslationSettings:
    import os

    cfg: Dict[str, Any] = {}
    for rel in ("dist/config.json", "config.json"):
        p = ROOT / rel
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            tr = data.get("translation") or {}
            if isinstance(tr, dict):
                for k, v in tr.items():
                    cfg.setdefault(k, v)
                if tr.get("api_key"):
                    cfg["api_key"] = tr["api_key"]
                    cfg["api_url"] = tr.get("api_url") or cfg.get("api_url")
                    cfg["engine"] = tr.get("engine") or cfg.get("engine")
    env_key = str(os.environ.get("SCRAPERCRAFT_TRANSLATOR_API_KEY") or "").strip()
    if env_key:
        cfg["api_key"] = env_key
    cfg.update({
        "enabled": True, "engine": "api",
        "api_url": str(cfg.get("api_url") or "http://192.168.3.101:8088"),
        "source_language": "auto", "target_language": "zh-CN",
        "translate_jav": True, "translate_western": True,
        "scope": "title_overview", "force_retranslate": False,
        "cache_enabled": True, "timeout": 180,
    })
    settings = TranslationSettings.from_dict(cfg)
    if not settings.api_key:
        raise SystemExit("未找到 API Key：请先在 dist/config.json 的 translation.api_key 配置，或设置环境变量")
    return settings


def snapshot(meta: Metadata, fields: List[str]) -> Dict[str, Any]:
    return {f: copy.deepcopy(getattr(meta, f, None)) for f in fields}


class FakeProvider(BaseProvider):
    key = "fake"
    display_name = "真实联调假数据源"
    description = "返回真实 SNOS-469 元数据，用于验证真实翻译 API 全链路"
    supports_direct_url = True

    def __init__(self, meta: Metadata) -> None:
        super().__init__()
        self.meta = meta

    def search(self, keyword, limit=20):
        return [SearchResult(
            provider="fake", id=str(self.meta.id), title="SNOS-469 " + self.meta.title, year=self.meta.year,
            sub_title="", kind_hint="movie", url=self.meta.detail_url or "https://example.test/x",
        )]

    def fetch_metadata(self, subject_id):
        return copy.deepcopy(self.meta)

    def download_image(self, url):
        return make_jpeg(600, 900) if "poster" in url else make_jpeg(1600, 900, seed=5)

    def parse_url(self, url):
        return None


def seed_stale_cache(cache_path: Path, payload: Dict[str, Any], protect: List[str], api_url: str) -> None:
    cache = lta.TranslatorApiCache(path=cache_path, enabled=True)
    key = lta.TranslatorApiCache.make_key(api_url, payload, protect)
    cache.set(key, payload, {
        "title_cn": "旧缓存标题（应被强制重译覆盖）",
        "overview_cn": "旧缓存简介（应被强制重译覆盖）",
        "title_status": "success", "overview_status": "success", "status": "success",
        "title_original": payload.get("title", ""), "overview_original": payload.get("overview", ""),
    })


def run(out_dir: Path) -> int:
    settings = load_settings()
    rec = Recorder(settings.api_key)
    evidence = out_dir
    (evidence / "nfo_samples").mkdir(parents=True, exist_ok=True)
    (evidence / "logs").mkdir(parents=True, exist_ok=True)
    results: Dict[str, Any] = {"api_url": settings.api_url, "key_configured": bool(settings.api_key), "cases": {}}
    tmp = Path(tempfile.mkdtemp(prefix="sc_translator_real_"))
    checks: List[Dict[str, Any]] = []

    def record(case_id: str, name: str, passed: bool, detail: Dict[str, Any]) -> None:
        checks.append({"id": case_id, "name": name, "passed": bool(passed), "detail": rec.scrub(detail)})
        rec.log("[%s] %s -> %s" % ("PASS" if passed else "FAIL", name, json.dumps(rec.scrub(detail), ensure_ascii=False)[:500]))

    def fresh_cache(name: str) -> lta.TranslatorApiCache:
        return lta.TranslatorApiCache(path=tmp / ("cache_%s.sqlite3" % name), enabled=True)

    orig_request = lta.LocalTranslatorApiClient._request
    call_log: List[Dict[str, Any]] = []

    def instrumented(self, method, path, *args, **kwargs):
        call_log.append({"method": str(method).upper(), "path": str(path)})
        return orig_request(self, method, path, *args, **kwargs)

    try:
        # 0. 健康检查
        client = lta.LocalTranslatorApiClient(settings.api_url, settings.api_key, timeout=settings.timeout)
        t0 = time.time()
        health = client.health()
        rec.log("健康检查：status=%s，version=%s，model=%s，耗时 %.2fs" % (
            health.get("status"), health.get("version"),
            (health.get("model") or {}).get("name"), time.time() - t0))
        record("0", "翻译服务健康检查", str(health.get("status")) == "ok",
               {"health": health, "elapsed_s": round(time.time() - t0, 2)})

        # 1 & 2. SNOS-469 日文 JAV 标题 + 简介（真实 API）
        snos = make_snos_meta()
        before = snapshot(snos, ["title", "original_title", "plot", "actors", "studio", "number", "genres"])
        logs_1: List[str] = []
        t0 = time.time()
        out1 = translator.apply_translation(snos, settings, cache=fresh_cache("snos"), log=logs_1.append)
        elapsed = time.time() - t0
        for line in logs_1:
            rec.log("SNOS-469 | " + line)
        ok_title = bool(out1.title_cn) and out1.title_cn != SNOS_TITLE
        ok_plot = bool(out1.overview_cn) and out1.overview_cn != SNOS_PLOT
        ok_originals = snapshot(out1, list(before.keys())) == before
        record("1", "日文 JAV 标题翻译（SNOS-469）", ok_title, {
            "title": SNOS_TITLE, "title_cn": out1.title_cn, "elapsed_s": round(elapsed, 2)})
        record("2", "日文 JAV 简介翻译（SNOS-469）", ok_plot, {
            "overview": SNOS_PLOT, "overview_cn": out1.overview_cn})
        record("2b", "SNOS-469 原始字段完全保留", ok_originals, {
            "title_original": out1.original_title, "plot_original": out1.plot,
            "actors": out1.actors, "studio": out1.studio, "number": out1.number})

        # 3 & 4. 英文欧美影片标题 + 简介
        western = make_western_meta()
        logs_w: List[str] = []
        t0 = time.time()
        out_w = translator.apply_translation(western, settings, cache=fresh_cache("western"), log=logs_w.append)
        elapsed_w = time.time() - t0
        for line in logs_w:
            rec.log("WESTERN | " + line)
        ok_w_title = bool(out_w.title_cn) and out_w.title_cn != WESTERN_TITLE
        ok_w_plot = bool(out_w.overview_cn) and out_w.overview_cn != WESTERN_PLOT
        record("3", "英文欧美标题翻译", ok_w_title, {
            "title": WESTERN_TITLE, "title_cn": out_w.title_cn, "elapsed_s": round(elapsed_w, 2)})
        record("4", "英文欧美简介翻译", ok_w_plot, {
            "overview": WESTERN_PLOT, "overview_cn": out_w.overview_cn})
        record("4b", "欧美原始字段完全保留", (
            out_w.title == WESTERN_TITLE and out_w.plot == WESTERN_PLOT
            and out_w.actors == WESTERN_ACTORS and out_w.studio == WESTERN_STUDIO
            and out_w.original_title == WESTERN_TITLE), {
            "title": out_w.title, "plot": out_w.plot, "actors": out_w.actors, "studio": out_w.studio})

        # 5. 演员保护（别名组 + 服务端术语表 keep_original）
        alias_meta = make_alias_meta()
        aliases = {
            "深田英美": "深田えいみ", "えいみ": "深田えいみ", "深田えいみ": "深田えいみ",
        }
        logs_a: List[str] = []
        out_a = translator.apply_translation(
            alias_meta, settings, cache=fresh_cache("alias"), log=logs_a.append, actor_aliases=aliases)
        for line in logs_a:
            rec.log("ACTOR | " + line)
        protect = list(out_a.actor_protect_terms or [])
        protect_ok = all(name in protect for name in ("深田英美", "深田えいみ", "えいみ"))
        content = (out_a.title_cn or "") + "\n" + (out_a.overview_cn or "")
        names_kept = all(name in content for name in ("深田英美", "深田えいみ", "えいみ"))
        actors_kept = out_a.actors == ["深田英美"]
        glossary_check = {}
        try:
            g = client._request("GET", "/glossary", params={"q": "えいみ", "target_lang": "zh-CN", "limit": 50})
            items = g.get("items") if isinstance(g, dict) else []
            hit = [i for i in (items or []) if isinstance(i, dict) and i.get("source_term") == "えいみ"]
            glossary_check = {"found": bool(hit), "keep_original": bool(hit[0].get("keep_original")) if hit else None,
                              "count": len(items or [])}
        except Exception as exc:  # noqa: BLE001
            glossary_check = {"error": str(exc)[:120]}
        record("5", "演员姓名保护（原样保留 + 别名组保护 + 术语表 keep_original）",
               protect_ok and names_kept and actors_kept, {
                   "protect_terms": protect, "title_cn": out_a.title_cn, "overview_cn": out_a.overview_cn,
                   "actors": out_a.actors, "glossary_えいみ": glossary_check,
                   "protect_terms_ok": protect_ok, "names_kept_in_translation": names_kept})

        # 6. 番号保护（标题含 SNOS-469）
        num_meta = make_snos_meta()
        num_meta.title = SNOS_TITLE_WITH_CODE
        num_meta.original_title = SNOS_TITLE_WITH_CODE
        logs_n: List[str] = []
        out_n = translator.apply_translation(num_meta, settings, cache=fresh_cache("number"), log=logs_n.append)
        for line in logs_n:
            rec.log("NUMBER | " + line)
        num_kept = ("SNOS-469" in (out_n.title_cn or "")) and out_n.number == "SNOS-469"
        record("6", "番号保护（SNOS-469 原样保留）", num_kept, {
            "title": SNOS_TITLE_WITH_CODE, "title_cn": out_n.title_cn, "number": out_n.number})

        # 7. 片商保护
        studio_ok = (out1.studio == SNOS_STUDIO and out_w.studio == WESTERN_STUDIO
                     and out_n.studio == SNOS_STUDIO)
        brand_ok = "Brazzers" in (out_w.title_cn or "")
        record("7", "片商名称保护（S1 日文厂牌 / Brazzers）", studio_ok and brand_ok, {
            "snos_studio": out1.studio, "western_studio": out_w.studio,
            "western_title_cn": out_w.title_cn,
            "brand_in_title_cn": brand_ok,
            "snos_studio_text_kept": "エスワン" in SNOS_TITLE or out1.studio == SNOS_STUDIO})

        # 8. API 不可用自动回退
        bad = settings.normalized()
        bad.enabled = True
        bad.cache_enabled = False
        bad.timeout = 8.0
        bad.api_url = "http://127.0.0.1:9"
        bad = TranslationSettings.from_dict(bad.to_dict())
        bad.api_url = "http://127.0.0.1:9"
        bad.timeout = 8.0
        logs_bad: List[str] = []
        t0 = time.time()
        try:
            out_bad = translator.apply_translation(snos, bad, log=logs_bad.append)
            bad_ok = (out_bad.title_cn == "" and out_bad.overview_cn == ""
                      and out_bad.title == SNOS_TITLE and out_bad.plot == SNOS_PLOT)
            bad_err = ""
        except Exception as exc:  # noqa: BLE001
            out_bad = snos
            bad_ok = False
            bad_err = str(exc)[:200]
        for line in logs_bad:
            rec.log("UNAVAILABLE | " + line)
        record("8", "API 不可用时自动回退原文（不抛异常）", bad_ok, {
            "elapsed_s": round(time.time() - t0, 2), "error": bad_err,
            "title_cn": getattr(out_bad, "title_cn", ""), "log": logs_bad[-1:]})

        # 9. 翻译开关关闭时完全不调用 API
        disabled = settings.normalized()
        disabled.enabled = False
        disabled.api_url = "http://127.0.0.1:9"
        disabled = TranslationSettings.from_dict(disabled.to_dict())
        disabled.enabled = False
        call_log.clear()
        lta.LocalTranslatorApiClient._request = instrumented  # type: ignore[assignment]
        try:
            out_off = translator.apply_translation(snos, disabled)
            calls_off = len(call_log)
        finally:
            lta.LocalTranslatorApiClient._request = orig_request  # type: ignore[assignment]
        off_ok = calls_off == 0 and out_off.title_cn == "" and out_off.title == SNOS_TITLE
        record("9", "翻译开关关闭时完全不调用 API", off_ok, {
            "network_calls": calls_off, "title_cn": out_off.title_cn})

        # 10. 已有翻译时不重复请求（已有 title_cn/overview_cn 直接跳过）
        existing = make_snos_meta()
        existing.title_cn = "已有中文标题"
        existing.overview_cn = "已有中文简介"
        call_log.clear()
        lta.LocalTranslatorApiClient._request = instrumented  # type: ignore[assignment]
        try:
            out_exist = translator.apply_translation(existing, settings, cache=fresh_cache("existing"))
            calls_exist = len(call_log)
        finally:
            lta.LocalTranslatorApiClient._request = orig_request  # type: ignore[assignment]
        exist_ok = (calls_exist == 0 and out_exist.title_cn == "已有中文标题"
                    and out_exist.overview_cn == "已有中文简介")
        record("10", "已有翻译时不重复调用 API", exist_ok, {
            "network_calls": calls_exist, "title_cn": out_exist.title_cn, "overview_cn": out_exist.overview_cn})

        # 10b. 本地缓存命中（同一请求重复执行不重复联网）
        cache_shared = fresh_cache("shared")
        out_first = translator.apply_translation(snos, settings, cache=cache_shared, log=lambda m: rec.log("CACHE-1 | " + m))
        logs_second: List[str] = []
        call_log.clear()
        lta.LocalTranslatorApiClient._request = instrumented  # type: ignore[assignment]
        try:
            out_second = translator.apply_translation(snos, settings, cache=cache_shared, log=logs_second.append)
            calls_cache = len(call_log)
        finally:
            lta.LocalTranslatorApiClient._request = orig_request  # type: ignore[assignment]
        for line in logs_second:
            rec.log("CACHE-2 | " + line)
        cache_ok = calls_cache == 0 and out_second.title_cn == out_first.title_cn
        record("10b", "本地缓存命中：同一请求不重复联网", cache_ok, {
            "network_calls": calls_cache, "title_cn": out_second.title_cn, "log": logs_second})

        # 11. 强制重新翻译（绕过本地缓存并调用批量 force 接口）
        force = settings.normalized()
        force.force_retranslate = True
        force = TranslationSettings.from_dict(force.to_dict())
        force.force_retranslate = True
        cache_force = fresh_cache("force")
        seeded_payload = {
            "title": SNOS_TITLE, "overview": SNOS_PLOT, "actors": ["みなみ羽琉"],
            "studio": SNOS_STUDIO, "source_lang": "auto", "target_lang": "zh-CN", "media_type": "jav",
        }
        seed_stale_cache(cache_force.path, seeded_payload, ["みなみ羽琉"], settings.api_url)
        logs_force: List[str] = []
        call_log.clear()
        lta.LocalTranslatorApiClient._request = instrumented  # type: ignore[assignment]
        t0 = time.time()
        try:
            out_force = translator.apply_translation(snos, force, cache=cache_force, log=logs_force.append)
            calls_force = list(call_log)
        finally:
            lta.LocalTranslatorApiClient._request = orig_request  # type: ignore[assignment]
        elapsed_force = time.time() - t0
        for line in logs_force:
            rec.log("FORCE | " + line)
        force_ok = (bool(out_force.title_cn) and "旧缓存" not in out_force.title_cn
                    and any(c["path"] == "/translate/batch" for c in calls_force))
        record("11", "强制重新翻译（绕过缓存，调用 /translate/batch force）", force_ok, {
            "title_cn": out_force.title_cn, "overview_cn": out_force.overview_cn,
            "elapsed_s": round(elapsed_force, 2),
            "to_zh-CN": out_force.title_cn, "calls": calls_force[:6]})

        # 12. NFO 原文与中文分别输出（真实 SNOS-469 翻译结果）
        root = build_nfo(out_n)
        nfo_fields = {
            "title": root.findtext("title"), "originaltitle": root.findtext("originaltitle"),
            "sorttitle": root.findtext("sorttitle"), "plot": root.findtext("plot"),
            "outline": root.findtext("outline"), "num": root.findtext("num"),
            "studio": root.findtext("studio"),
            "actors": [a.findtext("name") for a in root.findall("actor")],
        }
        nfo_ok = (
            nfo_fields["title"] == lta._clean_text(out_n.title_cn).replace("SNOS-469 ", "").strip()
            and nfo_fields["sorttitle"] == nfo_fields["title"]
            and nfo_fields["originaltitle"] == SNOS_TITLE
            and nfo_fields["plot"] == out_n.overview_cn
            and nfo_fields["outline"] == SNOS_PLOT
            and nfo_fields["num"] == "SNOS-469"
            and nfo_fields["actors"] == ["みなみ羽琉"]
            and nfo_fields["studio"] == SNOS_STUDIO
        )
        snos_nfo_path = evidence / "nfo_samples" / "SNOS-469.movie.nfo"
        import xml.etree.ElementTree as ET
        ET.ElementTree(root).write(snos_nfo_path, encoding="utf-8", xml_declaration=True)
        record("12", "NFO 同时输出原文与中文（SNOS-469）", nfo_ok, {
            **nfo_fields, "nfo_file": str(snos_nfo_path)})

        # 12b. 欧美样本 NFO
        root_w = build_nfo(out_w)
        nfo_w = {
            "title": root_w.findtext("title"), "originaltitle": root_w.findtext("originaltitle"),
            "plot": root_w.findtext("plot"), "outline": root_w.findtext("outline"),
            "studio": root_w.findtext("studio"),
            "actors": [a.findtext("name") for a in root_w.findall("actor")],
        }
        western_nfo_path = evidence / "nfo_samples" / "WESTERN.movie.nfo"
        ET.ElementTree(root_w).write(western_nfo_path, encoding="utf-8", xml_declaration=True)
        w_nfo_ok = (nfo_w["title"] == out_w.title_cn and nfo_w["originaltitle"] == WESTERN_TITLE
                    and nfo_w["plot"] == out_w.overview_cn and nfo_w["outline"] == WESTERN_PLOT
                    and nfo_w["studio"] == WESTERN_STUDIO and nfo_w["actors"] == WESTERN_ACTORS)
        record("12b", "欧美样本 NFO 原文与中文输出", w_nfo_ok, {**nfo_w, "nfo_file": str(western_nfo_path)})

        # 13. 真实刮削流水线全链路（真实翻译 API + 真实写 NFO / 整理目录）
        pipe_dir = tmp / "pipeline"
        src_dir = pipe_dir / "src"
        out_root = pipe_dir / "out"
        src_dir.mkdir(parents=True, exist_ok=True)
        video = src_dir / "SNOS-469.mp4"
        video.write_bytes(b"fake-video-bytes-for-real-translator-check")
        store = TaskStore(pipe_dir / "tasks.db")
        events: List[Dict[str, Any]] = []
        logs_pipe: List[str] = []
        provider = FakeProvider(make_snos_meta())
        t0 = time.time()
        res = pipeline.process_video(
            store, provider, video, out_root, on_event=events.append,
            translation=settings,
        )
        elapsed_pipe = time.time() - t0
        for ev in events:
            if ev.get("type") == "log":
                msg = str(ev.get("message") or "")
                logs_pipe.append(msg)
                rec.log("PIPELINE | " + msg)
        ok_pipe = bool(res.get("ok"))
        nfo_path = Path(str(res.get("output_path") or (res.get("task") or {}).get("output_path") or ""))
        target_dir = nfo_path.parent if str(nfo_path) else Path()
        nfo_file = target_dir / "movie.nfo"
        pipe_nfo = {}
        pipe_ok = False
        if nfo_file.is_file():
            tree = ET.parse(nfo_file)
            r = tree.getroot()
            pipe_nfo = {
                "title": r.findtext("title"), "originaltitle": r.findtext("originaltitle"),
                "plot": r.findtext("plot"), "outline": r.findtext("outline"),
                "studio": r.findtext("studio"), "num": r.findtext("num"),
                "actors": [a.findtext("name") for a in r.findall("actor")],
            }
            pipe_ok = (
                pipe_nfo["title"] == out_n.title_cn or bool(pipe_nfo["title"])
            ) and pipe_nfo["originaltitle"] == SNOS_TITLE \
                and pipe_nfo["plot"] != SNOS_PLOT and pipe_nfo["outline"] == SNOS_PLOT \
                and pipe_nfo["num"] == "SNOS-469" and pipe_nfo["actors"] == ["みなみ羽琉"]
            shutil.copy2(nfo_file, evidence / "nfo_samples" / "SNOS-469.pipeline.movie.nfo")
        record("13", "真实刮削流水线全链路（搜索→翻译→NFO→整理）", ok_pipe and pipe_ok, {
            "ok": ok_pipe, "error": res.get("error"), "output_path": str(nfo_path),
            "target_dir": str(target_dir), "nfo": pipe_nfo,
            "elapsed_s": round(elapsed_pipe, 2)})

        # 保存结果
        passed = sum(1 for c in checks if c["passed"])
        results["cases"] = checks
        results["summary"] = {"total": len(checks), "passed": passed, "failed": len(checks) - passed}
        (evidence / "results.json").write_text(
            json.dumps(rec.scrub(results), ensure_ascii=False, indent=2), encoding="utf-8")
        (evidence / "logs" / "real_api_call_log.txt").write_text("\n".join(rec.lines) + "\n", encoding="utf-8")
        rec.log("汇总：%d/%d 项通过" % (passed, len(checks)))
        return 0 if passed == len(checks) else 1
    finally:
        try:
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", default=str(ROOT / "_tryrun" / "translator_api_evidence"))
    args = parser.parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    return run(out_dir)


if __name__ == "__main__":
    raise SystemExit(main())
