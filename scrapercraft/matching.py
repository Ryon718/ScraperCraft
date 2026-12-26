# -*- coding: utf-8 -*-
"""搜索结果与文件名的匹配规则（纯函数）。

只有“唯一可靠”的匹配才自动刮削；其余进入人工确认。
规则：
1. 标题 / 副标题与搜索关键词规范化后完全相同，且只有一条 → 自动匹配；
2. 若提取到番号，且只有一条候选的标题/副标题包含该番号 → 自动匹配；
3. 只有一条候选，且标题/副标题与关键词互相包含（至少 2 个有效字符）→ 自动匹配；
4. 其余情况（多个候选、完全不相关）→ 返回 None，进入人工确认。
"""

from __future__ import annotations

import re
import unicodedata
from typing import List, Optional, Sequence

from .models import SearchResult

_NON_WORD = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")


def normalize_title(text: object) -> str:
    """规范化用于比较的标题：全角转半角、小写、去掉标点空格。"""
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    return _NON_WORD.sub("", s)


def auto_pick(query: str, results: Sequence[SearchResult], code: str = "") -> Optional[SearchResult]:
    """返回唯一可靠匹配；无法确定时返回 None（交给人工确认）。"""
    items: List[SearchResult] = list(results or [])
    if not items:
        return None
    q = normalize_title(query)
    code_norm = normalize_title(code)

    exact: List[SearchResult] = []
    if q:
        for item in items:
            if normalize_title(item.title) == q or (
                item.sub_title and normalize_title(item.sub_title) == q
            ):
                exact.append(item)
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        return None

    if code_norm:
        hits = [
            item for item in items
            if code_norm in normalize_title(item.title + " " + item.sub_title)
        ]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            return None

    if len(items) == 1:
        item = items[0]
        title = normalize_title(item.title)
        sub = normalize_title(item.sub_title)
        if q and title and min(len(q), len(title)) >= 2 and (q in title or title in q):
            return item
        if q and sub and min(len(q), len(sub)) >= 2 and (q in sub or sub in q):
            return item
    return None


# ====================================================================== v0.8.0 U5：可解释匹配评分
# 设计要点（对应实施计划 3.6.4 / C4）：
# - 初始权重：number 55 / title 15 / release_date 10 / actors 10 / studio 5 / runtime 5；
# - 缺失字段：任一方缺失该维度即“不可评估”，贡献 0 且不计入证据权重，不否决；
# - 证据不足：可评估维度权重之和 < min_evidence(默认 70) → insufficient_evidence（不自动确认）；
# - 番号冲突：双方番号都存在且不一致（既非完全一致也非互相包含）→ veto，强制人工确认；
# - 可解释：每一项输出 field / raw / max / ratio / status / matched / reason，
#   并写入 match_decisions（score/evidence_weight/missing_fields/veto/breakdown_json）。
# 旧函数 normalize_title / auto_pick 保持不变。

import hashlib as _hashlib
import os as _os
from dataclasses import dataclass as _dataclass, field as _field
from typing import Any as _Any, Dict as _Dict, List as _List, Optional as _Optional, Tuple as _Tuple

from .config import DEFAULT_MATCH_WEIGHTS as _DEFAULT_WEIGHTS
from .naming import canonical_number as _canonical_number, extract_code as _extract_code, guess_year as _guess_year

_DEFAULT_THRESHOLDS = {"auto": 90.0, "confirm": 70.0, "min_evidence": 70.0}
_DIMENSIONS = ("number", "title", "release_date", "actors", "studio", "runtime")
_TITLE_DIM_FIELDS = ("number", "title", "release_date", "actors", "studio", "runtime")


@_dataclass
class MatchBreakdown:
    """单个评分维度的可解释结果。"""

    field: str
    weight: float = 0.0
    ratio: float = 0.0
    raw: float = 0.0
    max: float = 0.0
    status: str = "scored"       # scored | missing | veto
    matched: _Optional[bool] = None
    reason: str = ""

    def to_dict(self) -> _Dict[str, _Any]:
        return {
            "field": self.field, "weight": round(float(self.weight), 3),
            "ratio": round(float(self.ratio), 4), "raw": round(float(self.raw), 3),
            "max": round(float(self.max), 3), "status": self.status,
            "matched": self.matched, "reason": self.reason,
        }


@_dataclass
class MatchDecision:
    """评分结论（decision: auto | confirm | reject | insufficient_evidence）。"""

    decision: str = "reject"
    score: float = 0.0
    evidence_weight: float = 0.0
    breakdown: _List[MatchBreakdown] = _field(default_factory=list)
    missing_fields: _List[str] = _field(default_factory=list)
    veto: bool = False
    veto_reason: str = ""
    conflicts: _Dict[str, _Any] = _field(default_factory=dict)
    thresholds: _Dict[str, float] = _field(default_factory=dict)
    weights: _Dict[str, float] = _field(default_factory=dict)
    summary: str = ""

    @property
    def auto_allowed(self) -> bool:
        return self.decision == "auto" and not self.veto

    def to_dict(self) -> _Dict[str, _Any]:
        return {
            "decision": self.decision,
            "score": round(float(self.score), 3),
            "evidence_weight": round(float(self.evidence_weight), 3),
            "breakdown": [b.to_dict() for b in self.breakdown],
            "missing_fields": list(self.missing_fields),
            "veto": bool(self.veto),
            "veto_reason": self.veto_reason,
            "conflicts": dict(self.conflicts),
            "thresholds": dict(self.thresholds),
            "weights": dict(self.weights),
            "summary": self.summary,
        }

    def conflict_summary(self) -> _Dict[str, _Any]:
        """冲突摘要（字典为 {字段: [值...]} 或描述文本）。"""
        if not self.conflicts:
            return {}
        return {k: v for k, v in self.conflicts.items()}

    def explain_lines(self) -> _List[str]:
        """供 GUI / 日志展示的逐项解释。"""
        lines = []
        for b in self.breakdown:
            if b.status == "missing":
                lines.append("%s: 缺失（不计分） - %s" % (b.field, b.reason))
            elif b.status == "veto":
                lines.append("%s: 否决 - %s" % (b.field, b.reason))
            else:
                lines.append("%s: %.1f / %.0f - %s" % (b.field, b.raw, b.max, b.reason))
        lines.append("总分 %.1f / 证据权重 %.0f → %s%s" % (
            self.score, self.evidence_weight, self.decision,
            "（否决：%s）" % self.veto_reason if self.veto else ""))
        return lines

    def to_record(self) -> _Dict[str, _Any]:
        """给 TaskStore.save_match_decision 使用的字段集合。"""
        return {
            "score": float(self.score),
            "decision": self.decision,
            "conflict": self.veto_reason or "",
            "breakdown": self.to_dict(),
            "evidence_weight": int(round(self.evidence_weight)),
            "missing_fields": list(self.missing_fields),
            "veto": bool(self.veto),
        }


def resolve_weights(weights: _Optional[_Dict[str, _Any]] = None) -> _Dict[str, float]:
    out: _Dict[str, float] = {}
    raw = weights if isinstance(weights, dict) else {}
    for key, default in _DEFAULT_WEIGHTS.items():
        try:
            value = float(raw.get(key, default))
        except (TypeError, ValueError):
            value = float(default)
        out[key] = max(0.0, value)
    return out


def resolve_thresholds(thresholds: _Optional[_Any] = None) -> _Dict[str, float]:
    out = dict(_DEFAULT_THRESHOLDS)
    if isinstance(thresholds, dict):
        for key in ("auto", "confirm", "min_evidence"):
            if thresholds.get(key) is not None:
                try:
                    out[key] = float(thresholds[key])
                except (TypeError, ValueError):
                    pass
        # 兼容 auto_threshold / confirm_threshold 命名
        for src, dst in (("auto_threshold", "auto"), ("confirm_threshold", "confirm")):
            if thresholds.get(src) is not None:
                try:
                    out[dst] = float(thresholds[src])
                except (TypeError, ValueError):
                    pass
    elif isinstance(thresholds, (tuple, list)) and len(thresholds) >= 2:
        out["auto"], out["confirm"] = float(thresholds[0]), float(thresholds[1])
    out["auto"] = max(0.0, min(100.0, out["auto"]))
    out["confirm"] = max(0.0, min(out["auto"], out["confirm"]))
    out["min_evidence"] = max(0.0, min(100.0, out["min_evidence"]))
    return out


def _get(info: _Any, *names: str, default: _Any = "") -> _Any:
    if info is None:
        return default
    if isinstance(info, dict):
        for n in names:
            if info.get(n) not in (None, ""):
                return info.get(n)
        return default
    for n in names:
        val = getattr(info, n, None)
        if val not in (None, ""):
            return val
    return default


def _norm_number(value: _Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    code = _extract_code(text) or text.upper()
    return _canonical_number(code) or code.upper()


def _coerce_query(query_info: _Any) -> _Dict[str, _Any]:
    if isinstance(query_info, str):
        return {"keyword": query_info, "title": query_info}
    if isinstance(query_info, dict):
        return dict(query_info)
    out: _Dict[str, _Any] = {}
    for name in ("code", "number", "keyword", "title", "year", "premiered", "actors",
                 "studio", "runtime"):
        val = getattr(query_info, name, None)
        if val not in (None, "", [], 0):
            out[name] = val
    return out


def _coerce_candidate(candidate: _Any) -> _Dict[str, _Any]:
    """把 SearchResult / Metadata / dict 转成评分所需字段。"""
    if isinstance(candidate, dict):
        return dict(candidate)
    # Metadata 有 kind/is_tv/actors 等属性；SearchResult 有 sub_title/extra/kind_hint
    title = str(getattr(candidate, "title", "") or "")
    sub_title = str(getattr(candidate, "sub_title", "") or "")
    extra = getattr(candidate, "extra", None)
    number = getattr(candidate, "number", None)
    if number in (None, "") and isinstance(extra, dict):
        number = extra.get("number") or extra.get("code") or ""
    if not number:
        number = _extract_code(title + " " + sub_title)
    premiered = str(getattr(candidate, "premiered", "") or "")
    year = str(getattr(candidate, "year", "") or "")
    if not year and premiered:
        year = premiered[:4]
    if not year:
        year = _guess_year(title + " " + sub_title)
    actors = [str(x) for x in (getattr(candidate, "actors", None) or [])]
    studio = str(getattr(candidate, "studio", "") or "")
    try:
        runtime = int(getattr(candidate, "runtime", 0) or 0)
    except (TypeError, ValueError):
        runtime = 0
    return {
        "title": title, "sub_title": sub_title, "number": str(number or ""),
        "year": year, "premiered": premiered, "actors": actors,
        "studio": studio, "runtime": runtime,
    }


def _date_info(value: _Any, year_hint: str = "") -> _Tuple[str, str]:
    """返回 (year, full_date)。full_date 仅当至少有 YYYY-MM-DD 时非空。"""
    text = str(value or "").strip()
    year = str(year_hint or "").strip()
    full = ""
    if len(text) >= 10 and text[4] in "-/." and text[7] in "-/.":
        full = text[:10].replace("/", "-").replace(".", "-")
        if not year:
            year = full[:4]
    elif len(text) >= 4 and text[:4].isdigit():
        if not year:
            year = text[:4]
    return year, full


def _title_ratio(a: _Any, b: _Any) -> float:
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if min(len(na), len(nb)) >= 2 and (na in nb or nb in na):
        return 0.6
    return 0.0


def _norm_names(values: _Any) -> _List[str]:
    out: _List[str] = []
    for v in (values or []):
        key = normalize_title(v)
        if key and key not in out:
            out.append(key)
    return out


def score_candidate(query_info: _Any, candidate: _Any, *,
                    weights: _Optional[_Dict[str, _Any]] = None,
                    thresholds: _Optional[_Any] = None,
                    min_evidence_weight: _Optional[float] = None) -> MatchDecision:
    """对单个候选做可解释评分（不抛异常，缺失/冲突均在结果中体现）。"""
    w = resolve_weights(weights)
    th = resolve_thresholds(thresholds)
    if min_evidence_weight is not None:
        try:
            th["min_evidence"] = max(0.0, min(100.0, float(min_evidence_weight)))
        except (TypeError, ValueError):
            pass
    q = _coerce_query(query_info)
    c = _coerce_candidate(candidate)

    q_keyword = str(q.get("keyword") or q.get("title") or "")
    q_title = str(q.get("title") or q_keyword or "")
    q_number = _norm_number(q.get("code") or q.get("number") or "") or _extract_code(q_title or q_keyword)
    q_year, q_full = _date_info(q.get("premiered") or q.get("release_date"), str(q.get("year") or ""))
    if not q_year:
        q_year = _guess_year(q_title or q_keyword)
    if not q_full:
        _, q_full = _date_info(q.get("release_date") or q.get("premiered") or "", "")
    q_actors = _norm_names(q.get("actors"))
    q_studio = normalize_title(q.get("studio"))
    try:
        q_runtime = int(q.get("runtime") or 0)
    except (TypeError, ValueError):
        q_runtime = 0

    c_number = _norm_number(c.get("number") or "") or _extract_code(c.get("title"))
    c_title = str(c.get("title") or "")
    c_sub = str(c.get("sub_title") or "")
    c_year, c_full = _date_info(c.get("premiered"), str(c.get("year") or ""))
    if not c_year:
        c_year = _guess_year(c_title)
    if not c_full:
        _, c_full = _date_info(c.get("premiered") or "", "")
    c_actors = _norm_names(c.get("actors"))
    c_studio = normalize_title(c.get("studio"))
    try:
        c_runtime = int(c.get("runtime") or 0)
    except (TypeError, ValueError):
        c_runtime = 0

    breakdown: _List[MatchBreakdown] = []
    missing: _List[str] = []
    conflicts: _Dict[str, _Any] = {}
    veto = False
    veto_reason = ""
    evidence = 0.0
    total = 0.0

    # ---- number（番号，强标识）
    wt = w["number"]
    if not q_number or not c_number:
        item = MatchBreakdown(field="number", weight=wt, max=wt, status="missing",
                              reason="一方缺少番号，不可评估")
        missing.append("number")
    elif q_number == c_number:
        item = MatchBreakdown(field="number", weight=wt, ratio=1.0, raw=wt, max=wt,
                              status="scored", matched=True, reason="番号完全一致")
        evidence += wt
        total += wt
    elif q_number in c_number or c_number in q_number:
        ratio = 0.6
        item = MatchBreakdown(field="number", weight=wt, ratio=ratio, raw=wt * ratio, max=wt,
                              status="scored", matched=True, reason="番号互相包含（%s ≈ %s）" % (q_number, c_number))
        evidence += wt
        total += wt * ratio
    else:
        item = MatchBreakdown(field="number", weight=wt, ratio=0.0, raw=0.0, max=wt,
                              status="veto", matched=False,
                              reason="番号冲突：%s ≠ %s" % (q_number, c_number))
        evidence += wt
        veto = True
        veto_reason = "number_conflict: %s != %s" % (q_number, c_number)
        conflicts["number"] = [q_number, c_number]
    breakdown.append(item)

    # ---- title（标题）
    wt = w["title"]
    if not normalize_title(q_title) or not (normalize_title(c_title) or normalize_title(c_sub)):
        item = MatchBreakdown(field="title", weight=wt, max=wt, status="missing",
                              reason="一方缺少标题，不可评估")
        missing.append("title")
    else:
        ratio = max(_title_ratio(q_title, c_title), _title_ratio(q_title, c_sub))
        if ratio >= 1.0:
            reason = "标题完全一致"
        elif ratio > 0:
            reason = "标题互相包含"
        else:
            reason = "标题不一致（%s vs %s）" % (q_title, c_title)
        item = MatchBreakdown(field="title", weight=wt, ratio=ratio, raw=wt * ratio, max=wt,
                              status="scored", matched=ratio > 0, reason=reason)
        evidence += wt
        total += wt * ratio
    breakdown.append(item)

    # ---- release_date（发行日期）
    wt = w["release_date"]
    if not q_year or not c_year:
        item = MatchBreakdown(field="release_date", weight=wt, max=wt, status="missing",
                              reason="一方缺少年份/日期，不可评估")
        missing.append("release_date")
    else:
        if q_full and c_full:
            ratio = 1.0 if q_full == c_full else (0.7 if q_full[:4] == c_full[:4] else 0.0)
            reason = "完整日期一致" if ratio == 1.0 else (
                "仅年份一致" if ratio == 0.7 else "日期不一致（%s vs %s）" % (q_full, c_full))
        else:
            ratio = 0.7 if q_year == c_year else 0.0
            reason = "年份一致（仅年份可比较）" if ratio else "年份不一致（%s vs %s）" % (q_year, c_year)
        item = MatchBreakdown(field="release_date", weight=wt, ratio=ratio, raw=wt * ratio, max=wt,
                              status="scored", matched=ratio > 0, reason=reason)
        evidence += wt
        total += wt * ratio
    breakdown.append(item)

    # ---- actors（演员）
    wt = w["actors"]
    if not q_actors or not c_actors:
        item = MatchBreakdown(field="actors", weight=wt, max=wt, status="missing",
                              reason="一方缺少演员信息，不可评估")
        missing.append("actors")
    else:
        inter = [x for x in q_actors if x in c_actors]
        ratio = len(inter) / float(min(len(q_actors), len(c_actors))) if inter else 0.0
        ratio = max(0.0, min(1.0, ratio))
        reason = ("演员交集 %d 人" % len(inter)) if inter else "演员无交集"
        item = MatchBreakdown(field="actors", weight=wt, ratio=ratio, raw=wt * ratio, max=wt,
                              status="scored", matched=bool(inter), reason=reason)
        evidence += wt
        total += wt * ratio
    breakdown.append(item)

    # ---- studio（片商）
    wt = w["studio"]
    if not q_studio or not c_studio:
        item = MatchBreakdown(field="studio", weight=wt, max=wt, status="missing",
                              reason="一方缺少片商，不可评估")
        missing.append("studio")
    else:
        same = q_studio == c_studio
        item = MatchBreakdown(field="studio", weight=wt, ratio=1.0 if same else 0.0,
                              raw=wt if same else 0.0, max=wt, status="scored",
                              matched=same, reason="片商一致" if same else "片商不一致")
        evidence += wt
        total += wt if same else 0.0
    breakdown.append(item)

    # ---- runtime（时长）
    wt = w["runtime"]
    if q_runtime <= 0 or c_runtime <= 0:
        item = MatchBreakdown(field="runtime", weight=wt, max=wt, status="missing",
                              reason="一方缺少时长，不可评估")
        missing.append("runtime")
    else:
        diff = abs(q_runtime - c_runtime)
        ratio = 1.0 if diff <= 3 else (0.5 if diff <= 10 else 0.0)
        reason = "时长差 %d 分钟" % diff
        item = MatchBreakdown(field="runtime", weight=wt, ratio=ratio, raw=wt * ratio, max=wt,
                              status="scored", matched=ratio > 0, reason=reason)
        evidence += wt
        total += wt * ratio
    breakdown.append(item)

    # ---- 决策
    if veto:
        decision = "confirm"
    elif evidence < th["min_evidence"]:
        decision = "insufficient_evidence"
    elif total >= th["auto"]:
        decision = "auto"
    elif total >= th["confirm"]:
        decision = "confirm"
    else:
        decision = "reject"

    decision_obj = MatchDecision(
        decision=decision, score=round(total, 3), evidence_weight=round(evidence, 3),
        breakdown=breakdown, missing_fields=missing, veto=veto, veto_reason=veto_reason,
        conflicts=conflicts, thresholds=th, weights=w,
    )
    decision_obj.summary = "；".join(decision_obj.explain_lines())
    return decision_obj


def verify_metadata_match(query_info: _Any, meta: _Any, *,
                          weights: _Optional[_Dict[str, _Any]] = None,
                          thresholds: _Optional[_Any] = None,
                          min_evidence_weight: _Optional[float] = None) -> MatchDecision:
    """详情抓取后的二次评分：用 Metadata 的演员/片商/时长/完整日期做最终自动确认判断。"""
    return score_candidate(query_info, meta, weights=weights, thresholds=thresholds,
                           min_evidence_weight=min_evidence_weight)


def query_info_from_text(query: str, code: str = "", year: str = "",
                         title: str = "") -> _Dict[str, _Any]:
    """从文件名/关键词构造评分输入（code/title/year）。"""
    text = str(query or "").strip()
    code_val = _norm_number(code) or _extract_code(text)
    title_val = str(title or "").strip() or text
    year_val = str(year or "").strip() or _guess_year(text)
    return {"keyword": text, "title": title_val, "code": code_val,
            "raw_code": str(code or "").strip(), "year": year_val}


def make_file_key(video_path: _Any) -> str:
    """人工确认记忆的键：规范化绝对路径（Windows 忽略大小写）的 SHA-1。"""
    text = _os.path.normcase(_os.path.abspath(str(video_path or "")))
    return _hashlib.sha1(text.encode("utf-8")).hexdigest()


def manual_decision_for(store: _Any, video_path: _Any, provider: str,
                        external_id: str) -> _Optional[dict]:
    """若该文件对该候选已有 effective 的人工确认记录则返回该记录。"""
    if store is None:
        return None
    getter = getattr(store, "get_manual_decision", None)
    if not callable(getter):
        return None
    try:
        return getter(make_file_key(video_path), str(provider or ""), str(external_id or ""))
    except Exception:  # noqa: BLE001
        return None
