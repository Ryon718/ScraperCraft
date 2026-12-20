# -*- coding: utf-8 -*-
"""视频信息提取（v0.9.0）：ffprobe 为可选依赖，缺失或失败绝不让刮削/整理失败。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Any, Dict, Optional


@dataclass
class ProbeResult:
    ok: bool = False
    reason: str = ""
    width: int = 0
    height: int = 0
    duration: float = 0.0
    video_codec: str = ""
    audio_codec: str = ""
    container: str = ""
    bit_rate: int = 0
    raw: Dict[str, Any] = field(default_factory=dict)


def find_ffprobe() -> Optional[str]:
    """查找 ffprobe（PATH 或环境变量 FFPROBE_PATH）。未安装返回 None。"""
    configured = str(os.environ.get("FFPROBE_PATH") or "").strip()
    if configured and os.path.isfile(configured):
        return configured
    return shutil.which("ffprobe")


def probe_video(path: Any, timeout: float = 15.0,
                ffprobe_path: Optional[str] = None,
                runner: Any = None) -> ProbeResult:
    """调用 ffprobe 读取视频信息；任何异常/缺失只返回 ok=False 与原因。"""
    target = str(path or "")
    if not target or not os.path.isfile(target):
        return ProbeResult(ok=False, reason="视频文件不存在")
    exe = ffprobe_path or find_ffprobe()
    if not exe:
        return ProbeResult(ok=False, reason="未找到 ffprobe（可选依赖，不影响刮削）")
    cmd = [str(exe), "-v", "error", "-print_format", "json",
           "-show_format", "-show_streams", target]
    run = runner or subprocess.run
    try:
        proc = run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                   timeout=float(timeout or 15.0))
    except subprocess.TimeoutExpired:
        return ProbeResult(ok=False, reason="ffprobe 超时（%.1fs）" % float(timeout or 15.0))
    except Exception as exc:  # noqa: BLE001
        return ProbeResult(ok=False, reason="ffprobe 执行失败：%s" % exc)
    if int(getattr(proc, "returncode", 0) or 0) != 0:
        detail = (getattr(proc, "stderr", "") or "").strip().splitlines()
        return ProbeResult(ok=False, reason="ffprobe 返回错误：%s" % (detail[-1] if detail else "unknown"))
    try:
        data = json.loads(getattr(proc, "stdout", "") or "{}")
    except (TypeError, ValueError):
        return ProbeResult(ok=False, reason="ffprobe 输出不是合法 JSON")
    if not isinstance(data, dict):
        return ProbeResult(ok=False, reason="ffprobe 输出格式异常")
    streams = data.get("streams") if isinstance(data.get("streams"), list) else []
    fmt = data.get("format") if isinstance(data.get("format"), dict) else {}
    video = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if isinstance(s, dict) and s.get("codec_type") == "audio"), {})
    try:
        duration = float(fmt.get("duration") or video.get("duration") or audio.get("duration") or 0.0)
    except (TypeError, ValueError):
        duration = 0.0
    try:
        bit_rate = int(float(fmt.get("bit_rate") or video.get("bit_rate") or 0))
    except (TypeError, ValueError):
        bit_rate = 0
    container = str(fmt.get("format_name") or "").split(",")[0]
    return ProbeResult(
        ok=True,
        width=int(video.get("width") or 0),
        height=int(video.get("height") or 0),
        duration=duration,
        video_codec=str(video.get("codec_name") or ""),
        audio_codec=str(audio.get("codec_name") or ""),
        container=container,
        bit_rate=bit_rate,
        raw={"format": fmt, "streams": streams[:6]},
    )


def update_media_probe(store: Any, file_id: str, result: ProbeResult) -> bool:
    """把探测结果写入 media_files（仅 ok 时写入；失败不影响刮削）。"""
    if not result.ok or not file_id:
        return False
    try:
        store.execute(
            "UPDATE media_files SET width=?, height=?, duration=?, video_codec=?, audio_codec=?, "
            "container=?, bit_rate=?, probe_json=?, updated_at=datetime('now','localtime') "
            "WHERE file_id=?",
            (int(result.width), int(result.height), float(result.duration), result.video_codec,
             result.audio_codec, result.container, int(result.bit_rate),
             json.dumps(result.raw, ensure_ascii=False)[:4000], str(file_id)),
        )
        return True
    except Exception:  # noqa: BLE001
        return False
