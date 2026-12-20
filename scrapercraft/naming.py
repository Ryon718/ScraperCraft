# -*- coding: utf-8 -*-
"""文件名 / 标题解析与清洗（纯函数，便于单元测试）。"""

from __future__ import annotations

import re
import unicodedata
from typing import Optional, Tuple

_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_ZERO_WIDTH = re.compile(r'[\u200b-\u200f\u202a-\u202e\ufeff]')
_RESERVED = (
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)

# 发布/技术标签：ASCII 部分要求单词边界，避免误伤正常片名
_ASCII_TAGS = [
    r"2160p", r"1080p", r"1080i", r"720p", r"480p", r"4k", r"8k", r"uhd",
    r"hdr10\+?", r"hdr", r"dv", r"dovi", r"dolby\s*vision",
    r"web-?dl", r"web-?rip", r"blu-?ray", r"bluray", r"bdrip", r"brrip",
    r"hdtv", r"dvdrip", r"remux", r"h\.?264", r"h\.?265", r"x\.?264", r"x\.?265",
    r"hevc", r"avc", r"av1", r"10bit", r"8bit", r"aac", r"ac3", r"eac3",
    r"dts(?:-hd)?", r"ddp?\s*5\.?1", r"truehd", r"atmos", r"flac",
    r"5\.1", r"7\.1", r"chs", r"cht", r"big5", r"mp4", r"mkv", r"avi", r"rmvb",
    r"tc", r"ts", r"cam", r"hd", r"sd",
]
_CJK_TAGS = [
    r"中文字幕", r"中字", r"双语", r"国语", r"粤语", r"简繁", r"简体", r"繁体",
    r"内封", r"内嵌", r"外挂", r"字幕", r"高清", r"超清", r"蓝光", r"原盘",
    r"未删减版?", r"导演剪辑版", r"加长版", r"抢先版", r"枪版", r"全集",
]
_ASCII_TAG_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:" + "|".join(_ASCII_TAGS) + r")(?![A-Za-z0-9])", re.I
)
_CJK_TAG_RE = re.compile("|".join(_CJK_TAGS))

_YEAR_RE = re.compile(r"(?<![\dA-Za-z\u4e00-\u9fff])(19\d{2}|20\d{2})(?![\dA-Za-z\u4e00-\u9fff])")

# 剧集标记
_EP_SXXEXX = re.compile(r"(?i)(?<![A-Za-z0-9])S(\d{1,2})[\s._-]*E(\d{1,3})(?![A-Za-z0-9])")
_EP_CN = re.compile(r"第\s*(\d{1,3})\s*[集话期]")
_EP_EP = re.compile(r"(?i)(?<![A-Za-z0-9])EP?[\s._-]?(\d{1,3})(?![A-Za-z0-9])")

# 番号（用于记录与展示；豆瓣不按番号索引，检索仍以清洗后的标题为准）
_CODE_FULL_RE = re.compile(
    r"(?i)(?<![A-Z0-9])(FC2)[-_ ]?(?:PPV)?[-_ ]?(\d{5,8})(?![A-Z0-9])"
)
_CODE_RE = re.compile(r"(?<![A-Z0-9])([A-Z]{2,6})[-_ ]?(\d{2,5})(?![A-Z0-9])")
_TECH_CODE_PREFIX = {
    "HDR", "DTS", "DD", "DDP", "AAC", "AC", "EAC", "DVD", "BD", "CD", "DISC",
    "PART", "VOL", "EP", "MP", "WEB", "HD", "UHD", "SDR", "BT",
}
_TECH_CODES = {
    "HDR10", "HDR12", "DVD5", "DVD9", "BD25", "BD50", "DTS5", "DTS7", "AAC20",
    "AAC51", "DD51", "DDP51", "DDP20", "MP4", "MKV", "X264", "X265", "H264",
    "H265", "HDTV", "WEB2", "WEB3", "SDR10", "BT709", "BT2020", "DD20", "AC3",
    "EAC3", "DVD1", "DVD2",
}


def _has_meaningful(text: str) -> bool:
    """是否包含中文或至少两个连续英文字母（用于判断“还有真正的片名”）。"""
    return bool(re.search(r"[\u4e00-\u9fff]|[A-Za-z]{2,}", text or ""))


def sanitize_filename(name: str, max_length: int = 100, fallback: str = "未命名") -> str:
    """清理 Windows 文件名中的非法字符、保留名、首尾空格/点。"""
    s = unicodedata.normalize("NFC", str(name or ""))
    s = _ZERO_WIDTH.sub("", s)
    s = _ILLEGAL.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" .")
    if not s:
        s = fallback
    if s.upper() in _RESERVED:
        s = "_" + s
    if len(s) > max_length:
        s = s[:max_length].rstrip(" .")
    return s or fallback


def extract_code(text: str) -> str:
    """从文件名中提取常见番号（如 ABC-123 / FC2-PPV-1234567）。"""
    s = unicodedata.normalize("NFKC", text or "").upper()
    m = _CODE_FULL_RE.search(s)
    if m:
        return "FC2-PPV-%s" % m.group(2)
    for m in _CODE_RE.finditer(s):
        letters, digits = m.group(1), m.group(2)
        token = letters + digits
        if letters in _TECH_CODE_PREFIX or token in _TECH_CODES:
            continue
        return "%s-%s" % (letters, digits)
    return ""


def guess_year(text: str) -> str:
    """从文件名中猜测年份（取最后一个 19xx/20xx）。"""
    s = unicodedata.normalize("NFKC", text or "")
    years = _YEAR_RE.findall(s)
    return years[-1] if years else ""


def parse_episode(name: str) -> Optional[Tuple[int, int]]:
    """解析季/集编号，返回 (season, episode) 或 None。"""
    s = unicodedata.normalize("NFKC", name or "")
    m = _EP_SXXEXX.search(s)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = _EP_CN.search(s)
    if m:
        return 1, int(m.group(1))
    m = _EP_EP.search(s)
    if m:
        return 1, int(m.group(1))
    return None


def derive_query(stem: str) -> Tuple[str, str, str]:
    """由文件名生成豆瓣搜索关键词。

    返回 (query, code, guessed_year)。
    query 已去掉括号标签、分辨率/编码/字幕等发布标记、集数标记、番号及年份。
    """
    raw = unicodedata.normalize("NFKC", str(stem or "")).strip()
    code = extract_code(raw)
    year = guess_year(raw)

    s = raw
    # 1) 去掉括号块：[组名]、【标签】、（年份）等
    s = re.sub(r"[\[【(（][^\]】)）]*[\]】)）]", " ", s)
    # 2) 去掉网址 / 域名
    s = re.sub(
        r"(?i)(?:www\.)?[a-z0-9-]+\.(?:com|net|org|cn|tv|cc|me|xyz|top|vip|io)\b",
        " ",
        s,
    )
    # 3) 去掉剧集标记
    s = _EP_SXXEXX.sub(" ", s)
    s = re.sub(r"(?i)(?<![A-Za-z0-9])S\d{1,2}(?![A-Za-z0-9])", " ", s)
    s = _EP_EP.sub(" ", s)
    s = _EP_CN.sub(" ", s)
    s = re.sub(r"全\s*\d+\s*集", " ", s)
    s = re.sub(r"更新至?\s*\d+\s*集?", " ", s)
    # 4) 去掉发布标签
    s = _ASCII_TAG_RE.sub(" ", s)
    s = _CJK_TAG_RE.sub(" ", s)
    # 5) 去掉末尾的发布组 -GROUP / @GROUP
    s = re.sub(r"(?<![A-Za-z0-9])[-@]\s*[A-Za-z0-9]{2,16}\s*$", " ", s)
    # 6) 去掉番号（仅当还存在其他有意义的文本）
    if code:
        comps = code.split("-")
        code_pat = re.compile(
            r"(?<![A-Za-z0-9])"
            + r"[-_ ]?".join(re.escape(c) for c in comps)
            + r"(?![A-Za-z0-9])",
            re.I,
        )
        s2 = code_pat.sub(" ", s)
        if _has_meaningful(s2):
            s = s2
    # 7) 分隔符统一为空格
    s = re.sub(r"[._\-]+", " ", s)
    s = re.sub(r"[~`!@#$%^&*=+|\\/<>?:\"']", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" ,;:-_.")
    # 8) 年份：仅当去掉后还有内容时才去掉（避免片名就是年份时被清空）
    if year:
        matches = list(_YEAR_RE.finditer(s))
        if matches and matches[-1].group(0) == year:
            m = matches[-1]
            candidate = (s[: m.start()] + " " + s[m.end():]).strip(" ,;:-_.")
            candidate = re.sub(r"\s+", " ", candidate)
            if _has_meaningful(candidate) or re.fullmatch(r"(?:19|20)\d{2}", candidate or ""):
                s = candidate
    # 9) 保底
    if code and re.sub(r"[^A-Za-z0-9]", "", s).upper() == re.sub(r"[^A-Za-z0-9]", "", code).upper():
        s = code
    if code and not _has_meaningful(s):
        s = code
    if not s:
        s = re.sub(r"[._]+", " ", raw).strip()
        s = re.sub(r"\s+", " ", s)
    return s[:80].strip(), code, year
