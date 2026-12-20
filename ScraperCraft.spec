# -*- mode: python ; coding: utf-8 -*-

# 标准库：外置插件在运行时动态导入，PyInstaller 静态分析看不到这些依赖，
# 必须在 hiddenimports 中显式声明，否则 EXE 内会报 ModuleNotFoundError。
standard_hiddenimports = [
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
    'scrapercraft.database',
    'scrapercraft.entities',
    'scrapercraft.workstore',
    'scrapercraft.images',
    'scrapercraft.image_assets',
    'scrapercraft.people',
    'scrapercraft.media_info',
    'scrapercraft.subtitles',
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
    binaries=[],
    datas=[],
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
