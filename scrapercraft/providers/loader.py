# -*- coding: utf-8 -*-
"""外部数据源插件加载器。

插件目录：程序所在目录下的 providers\\（源码运行 = 项目根目录\\providers，EXE = EXE 同目录\\providers）。
用户把任意 .py 数据源文件放进该目录即可，无需修改任何核心代码或重新打包：
- 文件名以 _ 开头视为模板 / 草稿，不会被加载；
- 文件内用 @register_provider 注册 BaseProvider 子类即可；
- 加载失败的插件不会影响程序启动，错误记录在 last_report() 中，界面“数据源管理”页可查看；
- 修改 / 新增 / 删除插件文件后，在界面点击“刷新数据源”或重启程序即可生效。
"""

from __future__ import annotations

import hashlib
import importlib.util
import logging
import shutil
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from ..log_utils import LOGGER_NAME, log_line, redact
from ..paths import plugins_dir
from .registry import (
    provider_source,
    registration_scope,
    unregister_plugin_providers,
    unregister_provider,
)

PLUGIN_MODULE_PREFIX = "scrapercraft_plugin_"
MAX_PLUGIN_FILE_BYTES = 2 * 1024 * 1024  # 单个插件文件大小上限（2MB）
PLUGIN_README = """ScraperCraft 数据源插件目录
================================

1. 把数据源 .py 文件直接放进本目录（参考本目录下的 _数据源模板.py）。
2. 文件名以 _ 开头的是模板/草稿，不会被加载；正式文件请改成普通名字，例如 my_source.py。
3. 重启程序，或在界面“数据源管理”页点击“刷新数据源”，新数据源会出现在默认数据源下拉框。
4. 修改/删除插件文件后同样点击“刷新数据源”即可重新加载。

插件文件要求：
- 使用绝对导入（推荐新包名 scrapercraft）：
    from scrapercraft.providers import BaseProvider, register_provider
    from scrapercraft.models import Metadata, SearchResult, ImageCandidate
- 旧包名兼容：from emby_scraper.providers import ... 等导入仍然有效（内存别名指向同一模块对象与注册表），旧插件无需修改；
- 用 @register_provider 装饰 BaseProvider 子类，并设置 key / display_name / description；
- 实现 search / fetch_metadata / download_image（必需）；需要“按网址刮削”时再实现 parse_url 并设置
  supports_direct_url = True；
- 可选扩展接口（带默认实现，不实现也能运行）：get_detail / get_images / health_check /
  get_capabilities / download_image_info / close；可选声明 plugin_api = 1（v0.8 插件接口版本）；
- 不要使用相对导入（from .xxx import），不要覆盖内置数据源的 key（例如 douban）；
- 单文件大小上限 2MB；建议使用 scrapercraft.http_client.HttpClient 做网络请求（内置 SSRF 防护与
  超时/重试），直接使用 requests 不受该安全基线约束。

安全提示：插件代码与主程序运行在同一进程、拥有同等权限，不是沙箱；只加载你信任的插件文件。
加载失败不会影响程序启动：具体错误会在“数据源管理”页的“加载错误”区域显示。
"""


@dataclass
class PluginError:
    file: str
    error: str
    traceback: str = ""     # 完整调用栈（脱敏后），用于区分缺依赖 / 路径错误 / 插件代码异常

    @property
    def detail(self) -> str:
        """错误摘要 + 完整 traceback（用于日志与界面诊断）。"""
        if self.traceback:
            return "%s\n%s" % (self.error, self.traceback.rstrip())
        return self.error


@dataclass
class PluginReport:
    directory: str = ""
    files: List[str] = field(default_factory=list)       # 扫描到的插件文件
    loaded: List[str] = field(default_factory=list)      # 成功注册的 Provider key
    errors: List[PluginError] = field(default_factory=list)
    api_versions: Dict[str, int] = field(default_factory=dict)  # Provider key -> plugin_api 版本

    def summary(self) -> str:
        return "目录 %s：扫描 %d 个文件，成功加载 %d 个数据源（%s），失败 %d 个" % (
            self.directory,
            len(self.files),
            len(self.loaded),
            "、".join(self.loaded) or "无",
            len(self.errors),
        )


_LAST_REPORT = PluginReport()


def plugin_dir() -> Path:
    return plugins_dir()


def ensure_plugin_dir(directory=None) -> Path:
    """确保插件目录存在，并在首次创建时写入说明文件。"""
    target = Path(directory) if directory else plugin_dir()
    target.mkdir(parents=True, exist_ok=True)
    readme = target / "使用说明.txt"
    if not readme.exists():
        try:
            readme.write_text(PLUGIN_README, encoding="utf-8")
        except OSError:
            pass
    return target


def last_report() -> PluginReport:
    return _LAST_REPORT


def _module_name(path: Path) -> str:
    digest = hashlib.sha1(str(path.resolve()).lower().encode("utf-8")).hexdigest()[:12]
    stem = "".join(ch if ch.isalnum() else "_" for ch in path.stem)[:40] or "plugin"
    return "%s%s_%s" % (PLUGIN_MODULE_PREFIX, stem, digest)


def load_plugins(directory=None) -> PluginReport:
    """加载插件目录中的全部 .py 数据源，返回本次加载报告（不抛出异常）。"""
    global _LAST_REPORT
    target = ensure_plugin_dir(directory)
    report = PluginReport(directory=str(target))

    try:
        candidates = sorted(
            p for p in target.iterdir()
            if p.is_file() and p.suffix.lower() == ".py" and not p.name.startswith("_")
        )
    except OSError as exc:
        report.errors.append(PluginError(file=str(target), error="无法读取插件目录：%s" % exc))
        _LAST_REPORT = report
        return report

    for path in candidates:
        report.files.append(path.name)
        mod_name = _module_name(path)
        try:
            size = path.stat().st_size
            if size > MAX_PLUGIN_FILE_BYTES:
                raise ValueError(
                    "插件文件过大（%d 字节，上限 %d 字节）" % (size, MAX_PLUGIN_FILE_BYTES)
                )
            # 语法预检：先把语法错误隔离在加载阶段（不执行任何代码）
            source_text = path.read_text(encoding="utf-8-sig")
            compile(source_text, str(path), "exec")
            spec = importlib.util.spec_from_file_location(mod_name, str(path))
            if spec is None or spec.loader is None:
                raise RuntimeError("无法创建模块加载器")
            module = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = module
            keys: List[str] = []
            try:
                with registration_scope("plugin", str(path)) as keys:
                    spec.loader.exec_module(module)
            except Exception:
                # 隔离失败插件的副作用：撤销本次已注册的 Provider，避免“半注册”残留污染注册表
                for key in list(keys):
                    try:
                        src = provider_source(key)
                        if src.get("origin") == "plugin" and src.get("path") == str(path):
                            unregister_provider(key)
                    except Exception:  # noqa: BLE001
                        pass
                sys.modules.pop(mod_name, None)
                raise
            if not keys:
                report.errors.append(PluginError(
                    file=path.name,
                    error="文件已执行，但没有注册任何数据源（需用 @register_provider 装饰 BaseProvider 子类）",
                ))
                continue
            # 可选插件接口版本：missing 视为 1（兼容 v0.5 风格插件）
            raw_api = getattr(module, "plugin_api", getattr(module, "PLUGIN_API", 1))
            api_version = 1
            if isinstance(raw_api, int) and not isinstance(raw_api, bool) and 1 <= raw_api <= 99:
                api_version = raw_api
            for key in keys:
                report.api_versions[key] = api_version
                if key not in report.loaded:
                    report.loaded.append(key)
        except Exception as exc:  # noqa: BLE001
            tb = redact(traceback.format_exc())
            try:
                # 仅在已配置文件日志（轮转写 logs/scraper.log）时写入，避免测试/CLI 污染 stderr
                if logging.getLogger(LOGGER_NAME).handlers:
                    log_line("ERROR", "插件加载失败：%s\n%s" % (path.name, tb))
            except Exception:  # noqa: BLE001 - 日志失败不影响加载流程
                pass
            report.errors.append(PluginError(
                file=path.name,
                error=redact("%s: %s" % (type(exc).__name__, exc)),
                traceback=tb,
            ))

    _LAST_REPORT = report
    return report


def reload_plugins(directory=None) -> PluginReport:
    """卸载已加载的外部插件后重新扫描加载（内置数据源不受影响）。"""
    unregister_plugin_providers()
    for name in list(sys.modules):
        if name.startswith(PLUGIN_MODULE_PREFIX):
            sys.modules.pop(name, None)
    return load_plugins(directory)


def import_plugin_file(source, directory=None) -> Path:
    """把用户选择的 .py 复制到插件目录，返回目标路径（同名覆盖前由界面确认）。"""
    src = Path(source)
    if not src.is_file():
        raise FileNotFoundError("找不到文件：%s" % src)
    if src.suffix.lower() != ".py":
        raise ValueError("只能导入 .py 数据源文件")
    if src.name.startswith("_"):
        raise ValueError("文件名不能以 _ 开头（下划线开头会被当作模板忽略），请重命名后再导入")
    target_dir = ensure_plugin_dir(directory)
    dst = target_dir / src.name
    if src.resolve() != dst.resolve():
        shutil.copy2(str(src), str(dst))
    return dst
