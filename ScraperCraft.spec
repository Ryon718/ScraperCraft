# -*- mode: python ; coding: utf-8 -*-

from PyInstaller.utils.hooks import collect_dynamic_libs
import importlib.util
from pathlib import Path


def collect_wheel_libs(package_name):
    """收集 auditwheel/delocate 风格 <package>.libs 目录中的 DLL。"""
    spec = importlib.util.find_spec(package_name)
    if not spec or not spec.origin:
        return []
    pkg_dir = Path(spec.origin).parent
    libs_dir = pkg_dir.parent / (pkg_dir.name + ".libs")
    if not libs_dir.is_dir():
        return []
    return [(str(p), ".") for p in sorted(libs_dir.glob("*.dll"))]


# sentencepiece 的 wheel 依赖 DLL（msvcp140 / vcomp140）位于 sentencepiece.libs，
# collect_dynamic_libs 不会扫描该目录，必须显式收集，否则 EXE 内报 DLL load failed。
offline_translator_binaries = (
    collect_dynamic_libs('sentencepiece')
    + collect_dynamic_libs('ctranslate2')
    + collect_wheel_libs('sentencepiece')
    + collect_wheel_libs('numpy')
)

# 标准库：外置插件在运行时动态导入，PyInstaller 静态分析看不到这些依赖，
# 必须在 hiddenimports 中显式声明，否则 EXE 内会报 ModuleNotFoundError。
standard_hiddenimports = [
    'difflib',
    'html',
    'html.parser',
    'html.entities',
    'urllib',
    'urllib.parse',
    'urllib.request',
    'urllib.error',
]
business_hiddenimports = [
    'scrapercraft.providers.douban',
    'scrapercraft.providers.tmdb',
    'scrapercraft.providers.bangumi',
    'scrapercraft.providers.madouqu',
    'scrapercraft.providers.scheduler',
    'scrapercraft.providers.merger',
    'scrapercraft.http_client',
    'scrapercraft.browser_cookies',
    'scrapercraft.flaresolverr',
    'scrapercraft.translator',
    'scrapercraft.local_translator_api',
    'scrapercraft.title_prefix',
    'scrapercraft.ui_theme',
    'scrapercraft.database',
    'scrapercraft.entities',
    'scrapercraft.workstore',
    'scrapercraft.images',
    'scrapercraft.image_assets',
    'scrapercraft.poster_crops',
    'scrapercraft.poster_crop_dialog',
    'scrapercraft.poster_watermarks',
    'scrapercraft.poster_sources',
    'scrapercraft.nfo_filters',
    'scrapercraft.source_cleanup',
    'scrapercraft.people',
    'scrapercraft.media_info',
    'scrapercraft.subtitles',
    'scrapercraft.video_attributes',
    'scrapercraft.taxonomy',
    'scrapercraft.duplicates',
    'scrapercraft.media_library',
    'scrapercraft.operations',
    'scrapercraft.log_utils',
    'scrapercraft.integrations.emby',
    'scrapercraft.integrations',
]
# 旧包名兼容层：部分独立脚本/旧插件可能直接 import emby_scraper（运行时别名包）
legacy_compat_hiddenimports = [
    'emby_scraper',
]
a = Analysis(
    ['main.py'],
    pathex=['.'],
    binaries=offline_translator_binaries,
    datas=[('assets', 'assets')],
    hiddenimports=standard_hiddenimports + business_hiddenimports + legacy_compat_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='ScraperCraft',
    icon='assets/icons/app.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
