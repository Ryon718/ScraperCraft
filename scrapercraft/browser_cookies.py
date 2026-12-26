# -*- coding: utf-8 -*-
"""从本机 Chromium 系浏览器读取指定站点的 Cookie 与匹配的 User-Agent。

用途：JAVLibrary 等站点启用 Cloudflare 托管挑战，需要浏览器通过验证后下发的
Cookie（clearv2 / cf_clearance）才能访问。本模块只读取当前用户浏览器配置目录中的
Cookie 数据库副本，不修改浏览器文件，不保存密码，也不读取其他站点的 Cookie。

实现仅依赖 Python 标准库 + Windows 系统 API（crypt32.dll DPAPI、bcrypt.dll AES-GCM），
无需 pywin32 / cryptography 等第三方包，PyInstaller 打包零额外依赖。
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Chrome/Edge 的 Cookie 时间戳以 1601-01-01 为原点的微秒计
_CHROME_EPOCH_OFFSET = 11644473600


@dataclass
class BrowserCookieBundle:
    """一次成功读取的结果。"""

    browser: str
    profile: str
    domain: str
    cookie_header: str
    user_agent: str
    names: List[str] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.names)


# ------------------------------------------------------------
# Windows DPAPI / CNG AES-GCM（仅标准库 ctypes）
# ------------------------------------------------------------

class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_ulong),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


class _BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("dwInfoVersion", ctypes.c_ulong),
        ("pbNonce", ctypes.c_void_p),
        ("cbNonce", ctypes.c_ulong),
        ("pbAuthData", ctypes.c_void_p),
        ("cbAuthData", ctypes.c_ulong),
        ("pbTag", ctypes.c_void_p),
        ("cbTag", ctypes.c_ulong),
        ("pbMacContext", ctypes.c_void_p),
        ("cbMacContext", ctypes.c_ulong),
        ("cbAAD", ctypes.c_ulong),
        ("cbData", ctypes.c_ulonglong),
        ("dwFlags", ctypes.c_ulong),
    ]


def _dpapi_unprotect(data: bytes) -> bytes:
    """调用 CryptUnprotectData 解密当前用户作用域的数据。"""
    if not data:
        return b""
    crypt32 = ctypes.WinDLL("crypt32.dll")
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = ctypes.c_int

    src_buf = ctypes.create_string_buffer(data)
    src = _DATA_BLOB(len(data), ctypes.cast(src_buf, ctypes.POINTER(ctypes.c_ubyte)))
    dst = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(src), None, None, None, None, 0, ctypes.byref(dst)
    )
    if not ok:
        raise OSError("DPAPI 解密失败")
    try:
        return ctypes.string_at(dst.pbData, dst.cbData)
    finally:
        kernel32 = ctypes.WinDLL("kernel32.dll")
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        kernel32.LocalFree(dst.pbData)


def _cng_aes_gcm_decrypt(key: bytes, blob: bytes) -> bytes:
    """用 Windows CNG (bcrypt.dll) 解密 Chromium v10/v11 Cookie 值。"""
    if len(key) != 32 or len(blob) < 3 + 12 + 16:
        raise ValueError("无效的 AES-GCM 参数")
    nonce = blob[3:15]
    tag = blob[-16:]
    cipher = blob[15:-16]

    bcrypt = ctypes.WinDLL("bcrypt.dll")
    h_alg = ctypes.c_void_p()
    h_key = ctypes.c_void_p()

    bcrypt.BCryptOpenAlgorithmProvider.argtypes = [
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_ulong,
    ]
    bcrypt.BCryptOpenAlgorithmProvider.restype = ctypes.c_int
    rc = bcrypt.BCryptOpenAlgorithmProvider(
        ctypes.byref(h_alg), "AES", None, 0
    )
    if rc != 0:
        raise OSError("BCryptOpenAlgorithmProvider 失败：%s" % rc)

    try:
        chaining = ctypes.c_wchar_p("ChainingModeGCM")
        bcrypt.BCryptSetProperty.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
        ]
        bcrypt.BCryptSetProperty.restype = ctypes.c_int
        rc = bcrypt.BCryptSetProperty(
            h_alg,
            "ChainingMode",
            ctypes.cast(chaining, ctypes.c_void_p),
            (len("ChainingModeGCM") + 1) * ctypes.sizeof(ctypes.c_wchar),
            0,
        )
        if rc != 0:
            raise OSError("BCryptSetProperty(ChainingMode) 失败：%s" % rc)

        bcrypt.BCryptGenerateSymmetricKey.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_ulong,
        ]
        bcrypt.BCryptGenerateSymmetricKey.restype = ctypes.c_int
        key_buf = ctypes.create_string_buffer(key)
        rc = bcrypt.BCryptGenerateSymmetricKey(
            h_alg, ctypes.byref(h_key), None, 0,
            ctypes.cast(key_buf, ctypes.c_void_p), len(key), 0,
        )
        if rc != 0:
            raise OSError("BCryptGenerateSymmetricKey 失败：%s" % rc)

        try:
            info = _BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO()
            info.cbSize = ctypes.sizeof(info)
            info.dwInfoVersion = 1
            info.pbNonce = ctypes.cast(ctypes.c_char_p(nonce), ctypes.c_void_p)
            info.cbNonce = len(nonce)
            info.pbTag = ctypes.cast(ctypes.c_char_p(tag), ctypes.c_void_p)
            info.cbTag = len(tag)
            info.cbData = len(cipher)

            out = ctypes.create_string_buffer(max(1, len(cipher)))
            done = ctypes.c_ulong()
            bcrypt.BCryptDecrypt.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.POINTER(ctypes.c_ulong),
                ctypes.c_ulong,
            ]
            bcrypt.BCryptDecrypt.restype = ctypes.c_int
            rc = bcrypt.BCryptDecrypt(
                h_key,
                ctypes.cast(ctypes.c_char_p(cipher), ctypes.c_void_p),
                len(cipher),
                ctypes.byref(info),
                None,
                0,
                out,
                len(out),
                ctypes.byref(done),
                0,
            )
            if rc != 0:
                raise OSError("BCryptDecrypt 失败：%s" % rc)
            return out.raw[:done.value]
        finally:
            bcrypt.BCryptDestroyKey.argtypes = [ctypes.c_void_p]
            bcrypt.BCryptDestroyKey.restype = ctypes.c_int
            bcrypt.BCryptDestroyKey(h_key)
    finally:
        bcrypt.BCryptCloseAlgorithmProvider.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        bcrypt.BCryptCloseAlgorithmProvider.restype = ctypes.c_int
        bcrypt.BCryptCloseAlgorithmProvider(h_alg, 0)


def _load_aes_key(user_data_dir: Path) -> Optional[bytes]:
    """从 Local State 中读取并解密 Chromium 的 os_crypt.encrypted_key。"""
    state = user_data_dir / "Local State"
    if not state.is_file():
        return None
    try:
        raw = json.loads(state.read_text(encoding="utf-8", errors="replace"))
        encoded = (raw.get("os_crypt") or {}).get("encrypted_key") or ""
        if not encoded:
            return None
        blob = base64.b64decode(encoded)
        if blob.startswith(b"DPAPI"):
            blob = blob[5:]
        return _dpapi_unprotect(blob) or None
    except Exception:  # noqa: BLE001
        return None


def _decrypt_cookie_value(encrypted: bytes, value: str, aes_key: Optional[bytes]) -> str:
    """解密单条 Cookie 值；无法解密时返回空串，不猜测。"""
    if not encrypted:
        return str(value or "")
    try:
        if encrypted[:3] in (b"v10", b"v11"):
            if aes_key is None:
                return ""
            plain = _cng_aes_gcm_decrypt(aes_key, encrypted)
        else:
            plain = _dpapi_unprotect(encrypted)
        return plain.decode("utf-8", errors="replace").strip("\x00")
    except Exception:  # noqa: BLE001
        return ""


# ------------------------------------------------------------
# User-Agent 推断
# ------------------------------------------------------------

def _file_version(path: Path) -> str:
    """读取 Windows 可执行文件的文件版本号。"""
    if sys.platform != "win32" or not path.is_file():
        return ""
    try:
        version = ctypes.windll.version
        size = version.GetFileVersionInfoSizeW(str(path), None)
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not version.GetFileVersionInfoW(str(path), 0, size, buf):
            return ""
        ptr = ctypes.c_void_p()
        length = ctypes.c_uint()
        if not version.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)):
            return ""
        vals = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_uint32))
        ms, ls = vals[2], vals[3]
        return "%d.%d.%d.%d" % (
            (ms >> 16) & 0xFFFF, ms & 0xFFFF,
            (ls >> 16) & 0xFFFF, ls & 0xFFFF,
        )
    except Exception:  # noqa: BLE001
        return ""


def _build_user_agent(browser: str, user_data_dir: Path) -> str:
    exe_names = {
        "Edge": "msedge.exe",
        "Chrome": "chrome.exe",
        "Chrome Beta": "chrome.exe",
        "Chromium": "chrome.exe",
    }
    version = _file_version(user_data_dir.parent / exe_names.get(browser, "chrome.exe"))
    if not version:
        version = _file_version(user_data_dir / exe_names.get(browser, "chrome.exe"))
    major = version.split(".")[0] if version else ""
    base = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/%s Safari/537.36"
    )
    if browser == "Edge":
        return (base % ("%s.0.0.0" % major if major else "131.0.0.0")) + (
            " Edg/%s" % version if version else " Edg/131.0.0.0"
        )
    return base % (version if version else "131.0.0.0")


# ------------------------------------------------------------
# Cookie 数据库读取
# ------------------------------------------------------------

def _browser_dirs() -> List[Tuple[str, Path]]:
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    root = Path(local)
    return [
        ("Edge", root / "Microsoft" / "Edge" / "User Data"),
        ("Chrome", root / "Google" / "Chrome" / "User Data"),
        ("Chrome Beta", root / "Google" / "Chrome Beta" / "User Data"),
        ("Chromium", root / "Chromium" / "User Data"),
    ]


def _profile_dirs(user_data_dir: Path) -> List[Path]:
    if not user_data_dir.is_dir():
        return []
    profiles = []
    for child in user_data_dir.iterdir():
        if not child.is_dir():
            continue
        if child.name == "Default" or child.name.startswith("Profile "):
            profiles.append(child)
    return profiles


def _read_cookie_file(cookie_db: Path, domain: str, aes_key: Optional[bytes]) -> Dict[str, str]:
    """复制 Cookies 数据库（含 WAL）到临时目录只读查询，避免锁住浏览器文件。"""
    with tempfile.TemporaryDirectory(prefix="sc_cookies_") as tmp:
        tmp_dir = Path(tmp)
        target = tmp_dir / "Cookies"
        shutil.copy2(cookie_db, target)
        for suffix in ("-wal", "-shm"):
            side = Path(str(cookie_db) + suffix)
            if side.is_file():
                try:
                    shutil.copy2(side, Path(str(target) + suffix))
                except OSError:
                    pass
        conn = sqlite3.connect(str(target))
        try:
            rows = conn.execute(
                "SELECT host_key, name, value, encrypted_value, expires_utc "
                "FROM cookies WHERE host_key LIKE ?",
                ("%" + domain.lstrip("."),),
            ).fetchall()
        finally:
            conn.close()

    now_chrome = int((time.time() + _CHROME_EPOCH_OFFSET) * 1_000_000)
    result: Dict[str, str] = {}
    for host, name, value, encrypted, expires in rows:
        if not name:
            continue
        if expires and int(expires) < now_chrome:
            continue
        plain = _decrypt_cookie_value(encrypted or b"", value or "", aes_key)
        if plain:
            result[str(name)] = plain
    return result


def load_browser_cookies(
    domain: str = "javlibrary.com",
    browser: Optional[str] = None,
) -> BrowserCookieBundle:
    """读取 Edge/Chrome 中指定域名已通过验证的 Cookie，并给出匹配的 UA。

    未找到时抛出 RuntimeError，附带可操作的中文指引。
    """
    if sys.platform != "win32":
        raise RuntimeError("一键读取浏览器 Cookie 仅支持 Windows 系统。")

    domain = (domain or "").strip().lower().lstrip(".")
    if not domain:
        raise ValueError("domain 不能为空")

    candidates = _browser_dirs()
    if browser:
        candidates = [(name, path) for name, path in candidates if name.lower() == browser.lower()]
    if not candidates:
        raise RuntimeError("未找到支持的浏览器配置（Edge / Chrome）。")

    best: Optional[BrowserCookieBundle] = None
    best_score = -1
    locked: List[str] = []

    for browser_name, user_data_dir in candidates:
        if not user_data_dir.is_dir():
            continue
        aes_key = _load_aes_key(user_data_dir)
        ua = _build_user_agent(browser_name, user_data_dir)
        for profile in _profile_dirs(user_data_dir):
            cookie_db = profile / "Network" / "Cookies"
            if not cookie_db.is_file():
                cookie_db = profile / "Cookies"
            if not cookie_db.is_file():
                continue
            try:
                cookies = _read_cookie_file(cookie_db, domain, aes_key)
            except PermissionError as exc:  # noqa: BLE001
                # Chrome 运行时会独占锁定 Cookies 文件（ERROR_SHARING_VIOLATION）
                if browser_name not in locked:
                    locked.append(browser_name)
                continue
            except Exception:  # noqa: BLE001
                continue
            if not cookies:
                continue
            # 关键验证 Cookie 权重更高，便于优先选中真正完成过验证的 Profile
            score = len(cookies)
            for key_name in ("clearv2", "cf_clearance", "__cf_bm"):
                if key_name in cookies:
                    score += 10
            if score <= best_score:
                continue
            names = sorted(cookies.keys())
            header = "; ".join("%s=%s" % (k, cookies[k]) for k in names)
            best = BrowserCookieBundle(
                browser=browser_name,
                profile=profile.name,
                domain=domain,
                cookie_header=header,
                user_agent=ua,
                names=names,
            )
            best_score = score

    if best is None:
        msg = (
            "未在 Edge/Chrome 中找到 %s 的有效 Cookie。"
            "请先用浏览器打开 https://www.%s 并通过 Cloudflare 验证，再点此按钮。"
            % (domain, domain)
        )
        if locked:
            msg += (
                " 注意：%s 正在运行并锁定了 Cookie 数据库，"
                "请先关闭对应浏览器后重试（或改用 Edge 完成验证）。"
                % "、".join(locked)
            )
        raise RuntimeError(msg)
    return best
