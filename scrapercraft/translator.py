# -*- coding: utf-8 -*-
"""元数据展示字段翻译（默认关闭）。

设计要点：
- 翻译层只作用于最终展示用的 Metadata 副本，位于字段仲裁与 taxonomy 归一之后、
  写 NFO 之前；raw_meta / merged 原文快照与 field_sources 不参与翻译；
- 引擎二选一：本地离线 NLLB-200 distilled 600M int8（CTranslate2，模型按需一键下载）
  或 OpenAI 兼容 chat/completions 接口；
- 演员名、番号、日期、厂牌、评分、时长、external_ids 与文件名一律不翻译；
  原文保存在 originaltitle / extra，类别只走受控中文词表，不破坏跨语言归一；
- 任意失败都降级保留原文，不阻塞刮削。
"""

from __future__ import annotations

import copy
import hashlib
import ipaddress
import json
import re
import sqlite3
import time
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

from .config import DEFAULT_TRANSLATION_PROMPT, DEFAULT_TRANSLATOR_API_URL, TranslationSettings
from .http_client import HttpClient
from .paths import app_dir

MODEL_REPO = "Younicorn/nllb-200-distilled-600M-CT2"
MODEL_SUBDIR = "int8_float16"
# (文件名, 字节数, sha256 或空)
MODEL_FILES: Tuple[Tuple[str, int, str], ...] = (
    ("config.json", 233, ""),
    ("model.bin", 619704329, "2dd4860e679616ff223f46b7d8262d816996a7f25aea0adc39836131b1ef8558"),
    ("sentencepiece.bpe.model", 4852054, "14bb8dfb35c0ffdea7bc01e56cea38b9e3d5efcdcb9c251d6b40538e1aab555a"),
    # CTranslate2 加载 NLLB 时必须读取目标词表，缺失会报 Cannot load the target vocabulary
    ("shared_vocabulary.json", 6177383, ""),
)
MODEL_SOURCES: Tuple[str, ...] = (
    "https://hf-mirror.com/{repo}/resolve/main/{subdir}",
    "https://huggingface.co/{repo}/resolve/main/{subdir}",
)
USER_AGENT = "Mozilla/5.0 (compatible; ScraperCraft/1.1; offline-translator)"
# LLM 翻译可能较慢（本地 CPU/显卡或长简介），超时放宽到 3 分钟
LLM_TIMEOUT_SECONDS = 180
# NLLB 解码参数：更长集束 + 抑制重复片段，减少漏译和循环重复
NLLB_BEAM_SIZE = 4
NLLB_NO_REPEAT_NGRAM_SIZE = 3
NLLB_MAX_SENTENCE_CHARS = 200
# 本地引擎缓存键版本：调整分句/解码参数后自增，避免继续命中旧译文
LOCAL_ENGINE_CACHE_TAG = "local-v2"
# LLM 引擎缓存键版本：改为逐字段纯文本翻译并加入译文校验后自增，隔离旧版脏缓存
LLM_ENGINE_CACHE_TAG = "llm-v2"
# LLM 单次翻译块上限：过长简介分段发送，避免小模型偷懒只翻首句或照抄原文
LLM_CHUNK_CHARS = 600

NLLB_TARGETS = {
    "zh-CN": "zho_Hans", "zh-Hans": "zho_Hans", "zh": "zho_Hans",
    "zh-TW": "zho_Hant", "zh-Hant": "zho_Hant", "ja": "jpn_Jpan",
    "en": "eng_Latn",
}
NLLB_SOURCE = "jpn_Jpan"

# 受控中文类别映射：先按 taxonomy.normalize_genres 归一为日文规范名，再查此表。
# 未收录的类别一律保留原文，绝不让模型自由造词打散跨语言归一。
GENRE_ZH_MAP: Dict[str, str] = {
    "単体作品": "单体作品",
    "人妻・主婦": "人妻/主妇",
    "独占配信": "独家配信",
    "企画": "企划",
    "ドラマ": "剧情",
    "素人": "素人",
    "フェラ": "口交",
    "手淫": "手淫",
    "挿入": "插入",
    "セックス": "性交",
    "中出し": "中出",
    "外出し": "外射",
    "顔射": "颜射",
    "アナル": "肛交",
    "レズ": "女同",
    "バイセクシャル": "双性",
    "乱交": "群交",
    "3P・4P": "3P/4P",
    "巨乳": "巨乳",
    "熟女": "熟女",
    "温泉": "温泉",
    "制服": "制服",
    "コスプレ": "Cosplay",
    " OL ": "OL",
    "オナニー": "自慰",
    "濃厚": "浓密",
    "ハイビジョン": "高画质",
    "高畫質": "高画质",
    "字幕": "字幕",
    "無修正": "无码",
    "中文字幕": "中文字幕",
}

_KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.I | re.S)


def model_dir(settings: Optional[TranslationSettings] = None) -> Path:
    custom = str((settings or TranslationSettings()).model_dir or "").strip()
    return Path(custom) if custom else app_dir() / "models" / "translator"


def model_ready(settings: Optional[TranslationSettings] = None) -> bool:
    base = model_dir(settings)
    return all((base / name).is_file() and (base / name).stat().st_size == size
               for name, size, _ in MODEL_FILES)


def model_status_text(settings: Optional[TranslationSettings] = None) -> str:
    norm = (settings or TranslationSettings()).normalized()
    if norm.engine == "api":
        url = norm.api_url or DEFAULT_TRANSLATOR_API_URL
        key_state = "API Key 已配置" if norm.api_key else "API Key 未配置"
        return "本地翻译 API：%s（%s）" % (url, key_state)
    base = model_dir(settings)
    if model_ready(settings):
        return "离线模型已就绪：%s" % base
    missing = [name for name, _, _ in MODEL_FILES
               if not (base / name).is_file() or (base / name).stat().st_size == 0]
    return "离线模型未下载（缺 %d 个文件，约 600 MB）" % len(missing)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_file(path: Path, size: int, sha256: str, *, strict_hash: bool = True) -> bool:
    try:
        if path.stat().st_size != size:
            return False
        if sha256 and strict_hash and _sha256_file(path).lower() != sha256.lower():
            return False
        return True
    except OSError:
        return False


def download_model(
    settings: Optional[TranslationSettings] = None,
    progress: Optional[Callable[[str, int, int], None]] = None,
    sources: Optional[Iterable[str]] = None,
) -> Path:
    """下载 NLLB-600M int8 核心文件到模型目录；已存在且校验通过的文件跳过。"""
    base = model_dir(settings)
    base.mkdir(parents=True, exist_ok=True)
    base_sources = list(sources or [s.format(repo=MODEL_REPO, subdir=MODEL_SUBDIR) for s in MODEL_SOURCES])
    errors: List[str] = []
    for name, size, sha256 in MODEL_FILES:
        target = base / name
        if _verify_file(target, size, sha256, strict_hash=bool(sha256)):
            continue
        part = base / (name + ".part")
        ok = False
        for source in base_sources:
            url = source.rstrip("/") + "/" + name
            try:
                start = part.stat().st_size if part.is_file() else 0
                if start > size:
                    start = 0
                headers = {"User-Agent": USER_AGENT}
                if start:
                    headers["Range"] = "bytes=%d-" % start
                req = Request(url, headers=headers)
                with urlopen(req, timeout=30) as resp:
                    status = getattr(resp, "status", 200)
                    if start and status != 206:
                        start = 0
                    expected = int(resp.headers.get("Content-Length") or 0) + start
                    total = expected or size
                    mode = "ab" if start else "wb"
                    with part.open(mode) as out:
                        done = start
                        while True:
                            chunk = resp.read(256 * 1024)
                            if not chunk:
                                break
                            out.write(chunk)
                            done += len(chunk)
                            if progress:
                                progress(name, done, total)
                if _verify_file(part, size, sha256, strict_hash=bool(sha256)):
                    part.replace(target)
                    ok = True
                    break
                errors.append("%s：大小或 SHA256 校验失败（%s）" % (url, part.stat().st_size))
                part.unlink(missing_ok=True)
            except (HTTPError, URLError, OSError, ValueError) as exc:
                errors.append("%s：%s" % (url, exc))
                continue
        if not ok:
            raise RuntimeError("离线模型下载失败：%s" % "；".join(errors[-4:]))
    return base


class TranslationCache:
    """轻量 SQLite 译文缓存，按原文 + 引擎 + 目标语言 + 提示词指纹去重。"""

    def __init__(self, path: Optional[Any] = None, enabled: bool = True) -> None:
        self.path = Path(path) if path is not None else (app_dir() / "data" / "translation_cache.sqlite3")
        self.enabled = bool(enabled)

    def _connect(self) -> Optional[sqlite3.Connection]:
        if not self.enabled:
            return None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.path), timeout=5)
            conn.execute(
                "CREATE TABLE IF NOT EXISTS translations "
                "(key TEXT PRIMARY KEY, source TEXT, target TEXT, engine TEXT, "
                " translated TEXT, updated_at INTEGER)"
            )
            conn.commit()
            return conn
        except (OSError, sqlite3.Error):
            return None

    @staticmethod
    def make_key(source: str, target: str, engine: str, prompt: str = "") -> str:
        payload = "\x1f".join([source or "", target or "", engine or "", prompt or ""])
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def get(self, key: str) -> Optional[str]:
        conn = self._connect()
        if conn is None:
            return None
        try:
            row = conn.execute("SELECT translated FROM translations WHERE key=?", (key,)).fetchone()
            return str(row[0]) if row and row[0] is not None else None
        except sqlite3.Error:
            return None
        finally:
            conn.close()

    def set(self, key: str, source: str, target: str, engine: str, translated: str) -> None:
        conn = self._connect()
        if conn is None:
            return
        try:
            conn.execute(
                "INSERT OR REPLACE INTO translations (key, source, target, engine, translated, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (key, source, target, engine, translated, int(time.time())),
            )
            conn.commit()
        except sqlite3.Error:
            pass
        finally:
            conn.close()


class LocalNllbEngine:
    """CTranslate2 + sentencepiece 离线 NLLB-200 翻译引擎（延迟加载，模型就绪才可用）。"""

    def __init__(self, model_path: Optional[Any] = None) -> None:
        self.model_path = Path(model_path) if model_path is not None else model_dir()
        self._translator: Any = None
        self._sp: Any = None

    @property
    def ready(self) -> bool:
        return all((self.model_path / name).is_file() for name, _, _ in MODEL_FILES)

    def _sp_model_path(self) -> str:
        """sentencepiece 的 C++ 层在 Windows 下打不开中文路径，复制到 ASCII 临时路径加载。"""
        import os
        import shutil
        import tempfile

        target = self.model_path / "sentencepiece.bpe.model"
        raw = str(target)
        if raw.isascii():
            return raw
        tmp_root = Path(tempfile.gettempdir())
        if not str(tmp_root).isascii():
            tmp_root = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Temp"
        cached = tmp_root / ("scrapercraft_sp_%s.bpe.model" % hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16])
        if not cached.is_file() or cached.stat().st_size != target.stat().st_size:
            shutil.copy2(target, cached)
        return str(cached)

    def _load(self) -> None:
        if self._translator is not None and self._sp is not None:
            return
        if not self.ready:
            raise RuntimeError("离线翻译模型尚未下载，请在设置页点击“下载离线翻译模型”")
        try:
            import ctranslate2  # type: ignore
            import sentencepiece  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "离线推理依赖加载失败（%s）；如为源码运行请执行 pip install ctranslate2 sentencepiece"
                % exc
            ) from exc
        self._translator = ctranslate2.Translator(
            str(self.model_path), device="cpu", compute_type="int8"
        )
        self._sp = sentencepiece.SentencePieceProcessor(model_file=self._sp_model_path())

    def translate(self, text: str, target: str = "zh-CN", *, max_chars: int = 400) -> str:
        source = str(text or "").strip()
        if not source:
            return ""
        tgt = NLLB_TARGETS.get(target or "zh-CN", "zho_Hans")
        self._load()
        # 按行保留段落结构；每行先切句，再以句子为单位批量翻译。
        # NLLB 对长句/整段输入容易漏译或语义漂移，短句+集束搜索明显更稳定。
        raw_lines = source.splitlines() or [source]
        lines_segments: List[List[int]] = []
        segments: List[str] = []
        for raw_line in raw_lines:
            line = raw_line.strip()
            if not line:
                lines_segments.append([])
                continue
            sentences = _split_sentences(line, max_chars=NLLB_MAX_SENTENCE_CHARS) or [line]
            idxs: List[int] = []
            for sentence in sentences:
                idxs.append(len(segments))
                segments.append(sentence)
            lines_segments.append(idxs)
        if not segments:
            return source
        # NLLB 遵循 HF tokenizer 模板：源序列末尾追加 </s> 与目标语言 token，
        # 同时用 target_prefix 指定目标语言；缺少这两项会导致模型输出重复乱码。
        tokenized = [self._sp.encode(seg, out_type=str) + ["</s>", tgt] for seg in segments]
        results = self._translator.translate_batch(
            tokenized,
            target_prefix=[[tgt] for _ in segments],
            beam_size=NLLB_BEAM_SIZE,
            no_repeat_ngram_size=NLLB_NO_REPEAT_NGRAM_SIZE,
            max_decoding_length=min(512, max(64, max(len(seg) for seg in segments) * 3)),
        )
        translated = [
            _decode_nllb_tokens(res.hypotheses[0]) or seg
            for res, seg in zip(results, segments)
        ]
        joiner = " " if tgt == "eng_Latn" else ""
        out_lines: List[str] = []
        for idxs in lines_segments:
            if not idxs:
                out_lines.append("")
            else:
                out_lines.append(joiner.join(translated[i] for i in idxs if translated[i]))
        while out_lines and not out_lines[0]:
            out_lines.pop(0)
        while out_lines and not out_lines[-1]:
            out_lines.pop()
        return "\n".join(out_lines).strip() or source


_OLLAMA_PORT = 11434


def _is_local_endpoint(url: str) -> bool:
    """本机或内网 LLM 地址（localhost / 127.0.0.1 / 私有 IP）。"""
    try:
        host = (urlparse(str(url or "")).hostname or "").strip().lower()
    except ValueError:
        return False
    if not host:
        return False
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_private or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_ollama_endpoint(url: str) -> bool:
    """判断是否为 Ollama 端点（默认端口 11434 或主机名含 ollama）。"""
    try:
        parsed = urlparse(str(url or ""))
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError:
        port = None
    return port == _OLLAMA_PORT or "ollama" in host or ":11434" in (parsed.netloc or "")


_LANGUAGE_LABELS = {
    "zh-cn": "简体中文", "zh-hans": "简体中文", "zh": "简体中文",
    "zh-tw": "繁体中文", "zh-hant": "繁体中文",
    "ja": "日语", "en": "英语",
}


def _language_label(target: str) -> str:
    """把目标语言代码转成提示词里的自然语言名称（zh-CN -> 简体中文）。"""
    key = str(target or "").strip().lower()
    return _LANGUAGE_LABELS.get(key, str(target or "").strip() or "简体中文")


def _clean_llm_text(content: Any) -> str:
    """清理 LLM 译文常见包装：代码围栏、整段引号、“译文：”前缀。"""
    text = str(content or "").strip()
    fenced = _JSON_FENCE_RE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    if len(text) >= 2 and text[0] in "\"'“”" and text[-1] in "\"'“”":
        text = text[1:-1].strip()
    text = re.sub(r"^(?:译文|翻译结果|翻译|Translation)\s*[：:]\s*", "", text, flags=re.I)
    return text.strip()


def _translation_acceptable(source: Any, translated: Any) -> bool:
    """校验译文是否真的完成翻译：非空、不等于原文、日文假名显著减少、目标为中文时含汉字。

    小模型翻译偶发“照抄原文/只翻首句/键值错位”，这些结果不得写入缓存或 NFO。
    """
    src = str(source or "").strip()
    dst = str(translated or "").strip()
    if not dst or dst == src:
        return False
    nsrc = re.sub(r"\s+", "", src)
    ndst = re.sub(r"\s+", "", dst)
    if not ndst:
        return False
    src_kana = len(_KANA_RE.findall(nsrc))
    dst_kana = len(_KANA_RE.findall(ndst))
    if src_kana >= 3:
        # 日文源：译文假名应大幅减少，否则说明照抄原文或只翻了一部分
        if dst_kana > max(3, int(src_kana * 0.35)):
            return False
        return bool(_CJK_RE.search(ndst))
    if not _CJK_RE.search(nsrc) and _LATIN_RE.search(nsrc):
        # 纯拉丁文源：译文应出现中文，且不能与原文几乎一致
        if not _CJK_RE.search(ndst):
            return False
        return SequenceMatcher(None, nsrc.lower(), ndst.lower()).ratio() < 0.85
    # 源本身含中文（中英/中日混排）：至少应有变化
    return SequenceMatcher(None, nsrc, ndst).ratio() < 0.98


class LlmEngine:
    """OpenAI 兼容 chat/completions 翻译引擎（支持本地 Ollama / LM Studio 与云端 API）。"""

    def __init__(self, settings: TranslationSettings, http: Optional[HttpClient] = None) -> None:
        self.settings = settings.normalized()
        self.http = http or HttpClient(
            timeout=LLM_TIMEOUT_SECONDS, retries=0, allow_private=True,
            secrets=(self.settings.api_key,) if self.settings.api_key else (),
        )
        # 本机/内网 LLM 请求必须直连：系统级 HTTP_PROXY 会把 127.0.0.1 交给代理导致 502。
        if http is None and _is_local_endpoint(self.settings.api_url):
            try:
                self.http.session.trust_env = False
            except Exception:  # noqa: BLE001
                pass

    def _build_prompt(self, content: str, *, retry: bool = False) -> str:
        lang = _language_label(self.settings.target_language)
        # 用 replace 而非 str.format：提示词里可能出现 JSON 示例的花括号
        prompt = (
            self.settings.prompt
            .replace("{lang}", lang)
            .replace("{content}", str(content))
        )
        if retry:
            prompt += (
                "\n\n注意：上一次输出未完成翻译（照抄原文/只翻了一部分/语言不符）。"
                "请务必完整翻译为%s，不要保留原文句子，只输出译文。" % lang
            )
        return prompt

    def _request_text(self, prompt: str) -> str:
        base = self.settings.api_url.strip()
        if not base:
            raise RuntimeError("未配置 LLM 接口地址")
        url = base if base.rstrip("/").endswith("/chat/completions") else urljoin(base.rstrip("/") + "/", "chat/completions")
        headers = {"Content-Type": "application/json"}
        if self.settings.api_key:
            headers["Authorization"] = "Bearer " + self.settings.api_key
        body = {
            "model": self.settings.model or "default",
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2,
        }
        # Ollama 上的 Qwen3 等思考模型默认会先生成大量 reasoning，拖慢速度；
        # 仅对 Ollama 端点显式关闭思考，避免其它 OpenAI 兼容服务拒绝未知字段。
        if _is_ollama_endpoint(base):
            body["think"] = False
        status, _resp_headers, raw, _final = self.http.request(
            "POST", url, headers=headers, json_body=body,
            timeout=LLM_TIMEOUT_SECONDS, max_bytes=4 * 1024 * 1024, allow_private=True,
        )
        if status < 200 or status >= 300:
            raise RuntimeError("LLM 翻译接口返回 HTTP %s" % status)
        data = json.loads(raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw))
        try:
            content = str(data["choices"][0]["message"]["content"] or "")
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError("LLM 翻译响应缺少 choices[0].message.content") from exc
        return _clean_llm_text(content)

    def translate(self, text: str) -> str:
        """逐字段/分块翻译纯文本；校验不通过时重试一次，仍失败则抛错由上层保留原文。"""
        source = str(text or "").strip()
        if not source:
            return ""
        pieces = _split_chunks(source, LLM_CHUNK_CHARS)
        translated_parts: List[str] = []
        for piece in pieces:
            result = self._request_text(self._build_prompt(piece))
            if not _translation_acceptable(piece, result):
                result = self._request_text(self._build_prompt(piece, retry=True))
            if not _translation_acceptable(piece, result):
                raise RuntimeError("LLM 译文校验未通过（疑似未翻译或照抄原文）")
            translated_parts.append(result)
        joiner = "\n" if "\n" in source else ""
        return joiner.join(translated_parts).strip()

    def translate_fields(self, payload: Dict[str, str]) -> Dict[str, str]:
        """旧接口：把多个字段打包成 JSON 一次翻译（保留兼容；主流程已改用逐字段 translate）。"""
        content_json = json.dumps(payload, ensure_ascii=False, indent=2)
        content = self._request_text(self._build_prompt(content_json))
        parsed = _parse_json_object(content)
        if not isinstance(parsed, dict):
            raise RuntimeError("LLM 未返回可解析的 JSON 字段映射")
        return {str(k): str(v or "") for k, v in parsed.items() if str(k) in payload}


_NLLB_LANG_TOKEN_RE = re.compile(r"^[a-z]{3}_[A-Za-z]{4}$")


def _decode_nllb_tokens(tokens: Iterable[Any]) -> str:
    """把 NLLB 输出的 sentencepiece token 还原为文本，剔除语言/特殊 token。"""
    parts: List[str] = []
    for tok in tokens or []:
        text = str(tok or "")
        if not text or text in ("<s>", "</s>", "<pad>", "<unk>"):
            continue
        if _NLLB_LANG_TOKEN_RE.match(text):
            continue
        parts.append(text.replace("▁", " "))
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def _split_sentences(line: str, max_chars: int = NLLB_MAX_SENTENCE_CHARS) -> List[str]:
    """按日/英文句末标点切句；单句过长时再按逗号顿号切分，仍过长按字符硬切。"""
    text = str(line or "").strip()
    if not text:
        return []
    closers = "」』）)】》\"'"
    sentences: List[str] = []
    start = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in "。！？!?…":
            j = i + 1
            while j < n and (text[j] in "。！？!?…" or text[j] in closers):
                j += 1
            segment = text[start:j].strip()
            if segment:
                sentences.append(segment)
            start = j
            i = j
        else:
            i += 1
    tail = text[start:].strip()
    if tail:
        sentences.append(tail)

    out: List[str] = []
    for sentence in sentences:
        if len(sentence) <= max_chars:
            out.append(sentence)
            continue
        pieces = [p for p in re.split(r"(?<=[、，,；;：:])", sentence) if p]
        current = ""
        for piece in pieces:
            if current and len(current) + len(piece) > max_chars:
                out.append(current.strip())
                current = piece
            else:
                current += piece
        if current.strip():
            rest = current.strip()
            while len(rest) > max_chars:
                out.append(rest[:max_chars])
                rest = rest[max_chars:]
            if rest:
                out.append(rest)
    return [s for s in (item.strip() for item in out) if s]


def _split_chunks(text: str, max_chars: int) -> List[str]:
    lines = str(text or "").splitlines()
    chunks: List[str] = []
    current: List[str] = []
    size = 0
    for line in lines:
        if current and size + len(line) > max_chars:
            chunks.append("\n".join(current))
            current, size = [], 0
        # 单行过长时按句号/逗号硬切
        while len(line) > max_chars:
            cut = max(line.rfind("。", 0, max_chars), line.rfind("！", 0, max_chars),
                      line.rfind("、", 0, max_chars), line.rfind(",", 0, max_chars))
            if cut < max_chars // 2:
                cut = max_chars
            else:
                cut += 1
            chunks.append(line[:cut])
            line = line[cut:]
        current.append(line)
        size += len(line) + 1
    if current:
        chunks.append("\n".join(current))
    return chunks or ([text] if text else [])


def _parse_json_object(content: str) -> Any:
    text = str(content or "").strip()
    fenced = _JSON_FENCE_RE.match(text)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return json.loads(text)
    except ValueError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except ValueError:
                return None
        return None


def should_translate(text: Any) -> bool:
    """已是纯中文（无假名/拉丁）或纯数字标点时跳过，避免无谓翻译。"""
    value = str(text or "").strip()
    if not value or len(value) < 2:
        return False
    if not _CJK_RE.search(value) and not _KANA_RE.search(value) and not _LATIN_RE.search(value):
        return False
    if _CJK_RE.search(value) and not _KANA_RE.search(value) and not _LATIN_RE.search(value):
        return False
    return True


def translate_taxonomy(values: Iterable[Any], rules: Optional[Dict[str, Any]] = None) -> List[str]:
    """类别受控中文翻译：先归一为规范名，再查受控词表；未收录保留原文。"""
    from . import taxonomy

    normalized = taxonomy.normalize_genres(values, rules)
    mapping = {taxonomy.normalize_key(k): v for k, v in GENRE_ZH_MAP.items() if k.strip()}
    out: List[str] = []
    seen = set()
    for item in normalized:
        mapped = mapping.get(taxonomy.normalize_key(item)) or item
        key = taxonomy.normalize_key(mapped)
        if key and key not in seen:
            seen.add(key)
            out.append(mapped)
    return out


def apply_translation(
    meta: Any,
    settings: TranslationSettings,
    cache: Optional[TranslationCache] = None,
    log: Optional[Callable[[str], None]] = None,
    actor_aliases: Optional[Dict[str, str]] = None,
) -> Any:
    """返回翻译后的新 Metadata 副本；任何异常均降级保留原文，不修改入参。"""
    from .models import Metadata

    norm = settings.normalized()
    if not norm.enabled or not isinstance(meta, Metadata):
        return meta
    if norm.engine == "api":
        # 本地 JAV & Movie Translator API：译文写 title_cn/overview_cn，原始字段永不覆盖
        from .local_translator_api import TranslatorApiCache, apply_local_api_translation

        api_cache = cache if isinstance(cache, TranslatorApiCache) else None
        return apply_local_api_translation(
            meta, norm, actor_aliases=actor_aliases, log=log, cache=api_cache,
        )
    cache = cache if cache is not None else TranslationCache(enabled=norm.cache_enabled)
    new = Metadata(**{f: copy.deepcopy(getattr(meta, f)) for f in Metadata.__dataclass_fields__})
    fields = set(norm.fields)
    engine_name = "local" if norm.engine == "local" else "llm"
    cache_engine = LOCAL_ENGINE_CACHE_TAG if engine_name == "local" else LLM_ENGINE_CACHE_TAG
    prompt_sig = hashlib.sha256(norm.prompt.encode("utf-8")).hexdigest()[:12] if engine_name == "llm" else ""

    def emit(msg: str) -> None:
        if log:
            log(msg)

    # 类别 / 标签：严格受控映射，不调用引擎，避免破坏 taxonomy 归一
    for field_name, attr_name in (("genre", "genres"), ("tag", "tags")):
        if field_name not in fields:
            continue
        try:
            translated = translate_taxonomy(getattr(meta, attr_name, []) or [])
            setattr(new, attr_name, translated)
        except Exception as exc:  # noqa: BLE001
            emit("翻译类别降级保留原文：%s" % exc)

    # 自由文本字段：标题、简介、系列
    text_fields = [f for f in ("title", "plot", "series") if f in fields]
    pending: Dict[str, str] = {}   # 待调用引擎的 {field: 原文}
    resolved: Dict[str, str] = {}  # 已确定的译文（含缓存命中）
    for field_name in text_fields:
        value = str(getattr(meta, field_name, "") or "")
        if not should_translate(value):
            continue
        key = TranslationCache.make_key(value, norm.target_language, cache_engine, prompt_sig)
        cached = cache.get(key) if norm.cache_enabled else None
        if cached:
            resolved[field_name] = cached
        else:
            pending[field_name] = value

    if pending:
        try:
            if engine_name == "local":
                engine = LocalNllbEngine(model_dir(norm))
                results = {
                    name: translated
                    for name, value in pending.items()
                    for translated in [engine.translate(value, norm.target_language)]
                    if str(translated or "").strip()
                }
            else:
                # LLM 改为逐字段纯文本翻译 + 校验重试：避免小模型把多字段 JSON
                # 键值对调、只翻首句或照抄原文；不合格结果绝不写缓存、保留原文。
                llm_engine = LlmEngine(norm)
                results = {}
                for name, value in pending.items():
                    try:
                        translated = llm_engine.translate(value)
                    except Exception as exc:  # noqa: BLE001
                        emit("翻译失败，保留原文（%s）：%s" % (name, exc))
                        continue
                    if not _translation_acceptable(value, translated):
                        emit("译文未通过校验，保留原文（%s）" % name)
                        continue
                    results[name] = translated
            for field_name, translated in results.items():
                translated = str(translated or "").strip()
                if not translated:
                    continue
                resolved[field_name] = translated
                if norm.cache_enabled:
                    key = TranslationCache.make_key(
                        pending[field_name], norm.target_language, cache_engine, prompt_sig
                    )
                    cache.set(key, pending[field_name], norm.target_language, cache_engine, translated)
        except Exception as exc:  # noqa: BLE001
            emit("翻译失败，保留原文：%s" % exc)

    if "title" in resolved and resolved["title"]:
        new.original_title = meta.original_title or meta.title
        new.title = resolved["title"]
    if "plot" in resolved and resolved["plot"]:
        new.extra = dict(new.extra or {})
        new.extra.setdefault("original_plot", meta.plot)
        new.plot = resolved["plot"]
    if "series" in resolved and resolved["series"]:
        new.extra = dict(new.extra or {})
        new.extra.setdefault("original_series", meta.series)
        new.series = resolved["series"]
    return new


def translate_sample(sample: str, settings: TranslationSettings) -> str:
    """设置页“验证元数据翻译”按钮使用：翻一条样例文本。"""
    norm = settings.normalized()
    text = str(sample or "").strip()
    if not text:
        return ""
    if norm.engine == "api":
        from .local_translator_api import verify_sample

        info = verify_sample(norm, title=text, overview="")
        return str(info.get("title") or text)
    if norm.engine == "local":
        return LocalNllbEngine(model_dir(norm)).translate(text, norm.target_language)
    return LlmEngine(norm).translate(text)
