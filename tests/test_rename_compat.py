# -*- coding: utf-8 -*-
"""ScraperCraft（刮削工坊）更名与旧包名 emby_scraper 兼容层测试。

覆盖：
- 应用名/副标题/版本常量已改为 ScraperCraft / 刮削工坊；
- ``emby_scraper`` 与 ``emby_scraper.*`` 导入返回 ``scrapercraft`` 的同一模块对象
  （类对象、注册表、配置类均一致，不会二次加载 Provider）；
- 用旧导入路径编写的外置插件可正常加载并注册到同一注册表；
- 全新子进程先 ``import emby_scraper`` 也能正确建立别名。
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import scrapercraft  # noqa: E402
from scrapercraft import config as cv_config  # noqa: E402
from scrapercraft.providers import (  # noqa: E402
    BaseProvider,
    create_provider,
    load_plugins,
    provider_source,
)
from scrapercraft.providers import loader  # noqa: E402
from scrapercraft.providers import registry as provider_registry  # noqa: E402

LEGACY_PLUGIN_KEY = "legacy_alias_probe"
LEGACY_PLUGIN_SOURCE = '''# -*- coding: utf-8 -*-
"""使用旧包名 emby_scraper 导入路径编写的外置插件（兼容层测试）。"""

from emby_scraper.providers import BaseProvider, register_provider


@register_provider
class LegacyAliasProbe(BaseProvider):
    key = "legacy_alias_probe"
    display_name = "旧包名兼容探针"
    description = "以 emby_scraper 旧路径导入的测试数据源"

    def search(self, keyword, limit=20):
        return []

    def fetch_metadata(self, subject_id):
        raise NotImplementedError

    def download_image(self, url):
        raise NotImplementedError
'''


class RenameCompatTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="scrapercraft_compat_")
        self.dir = Path(self._tmp.name) / "providers"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._cleanup_registry()

    def tearDown(self) -> None:
        self._cleanup_registry()
        self._tmp.cleanup()

    @staticmethod
    def _cleanup_registry() -> None:
        provider_registry.unregister_provider(LEGACY_PLUGIN_KEY)
        provider_registry.unregister_plugin_providers()
        for name in list(sys.modules):
            if name.startswith(loader.PLUGIN_MODULE_PREFIX):
                sys.modules.pop(name, None)

    # ------------------------------------------------------------------ 应用身份
    def test_app_identity(self):
        self.assertEqual(cv_config.APP_NAME, "ScraperCraft")
        self.assertEqual(cv_config.APP_DISPLAY_NAME, "刮削工坊")
        self.assertEqual(cv_config.APP_VERSION, "1.0.0")
        self.assertEqual(scrapercraft.APP_NAME, "ScraperCraft")
        self.assertEqual(scrapercraft.APP_DISPLAY_NAME, "刮削工坊")

    # ------------------------------------------------------------------ 模块别名
    def test_legacy_module_aliases_are_same_objects(self):
        import emby_scraper
        from emby_scraper.config import AppConfig as LegacyConfig
        from emby_scraper.http_client import HttpClient as LegacyHttpClient
        from emby_scraper.models import Metadata as LegacyMetadata
        from emby_scraper.providers import BaseProvider as LegacyBase
        from emby_scraper.providers import registry as legacy_registry
        from emby_scraper.providers.base import BaseProvider as LegacyBaseDeep
        from emby_scraper.providers.madouqu import MadouQuProvider as LegacyMadouQu

        from scrapercraft.config import AppConfig
        from scrapercraft.http_client import HttpClient
        from scrapercraft.models import Metadata
        from scrapercraft.providers.madouqu import MadouQuProvider

        self.assertIs(emby_scraper, scrapercraft)
        self.assertIs(sys.modules["emby_scraper"], scrapercraft)
        self.assertIs(LegacyBase, BaseProvider)
        self.assertIs(LegacyBaseDeep, BaseProvider)
        self.assertIs(legacy_registry, provider_registry)
        self.assertIs(legacy_registry._REGISTRY, provider_registry._REGISTRY)
        self.assertIs(LegacyMetadata, Metadata)
        self.assertIs(LegacyHttpClient, HttpClient)
        self.assertIs(LegacyConfig, AppConfig)
        self.assertIs(LegacyMadouQu, MadouQuProvider)
        self.assertEqual(BaseProvider.__module__, "scrapercraft.providers.base")
        # 子模块别名必须指向 scrapercraft 下已加载的同一模块对象，不能二次执行模块代码
        self.assertIs(sys.modules["emby_scraper.providers"], sys.modules["scrapercraft.providers"])
        self.assertIs(sys.modules["emby_scraper.providers.base"], sys.modules["scrapercraft.providers.base"])
        # 完整路径导入时也必须映射到同一模块对象
        import importlib
        legacy_registry_module = importlib.import_module("emby_scraper.providers.registry")
        self.assertIs(legacy_registry_module, provider_registry)
        self.assertIs(sys.modules["emby_scraper.providers.registry"], sys.modules["scrapercraft.providers.registry"])

    # ------------------------------------------------------------------ 旧导入插件
    def test_legacy_plugin_registers_into_shared_registry(self):
        plugin_path = self.dir / "legacy_alias.py"
        plugin_path.write_text(LEGACY_PLUGIN_SOURCE, encoding="utf-8")
        report = load_plugins(self.dir)
        self.assertEqual(report.errors, [])
        self.assertEqual(report.loaded, [LEGACY_PLUGIN_KEY])
        cls = provider_registry.get_provider_class(LEGACY_PLUGIN_KEY)
        self.assertTrue(issubclass(cls, BaseProvider))
        self.assertEqual(provider_source(LEGACY_PLUGIN_KEY)["origin"], "plugin")
        self.assertEqual(provider_source(LEGACY_PLUGIN_KEY)["path"], str(plugin_path))
        self.assertIn(LEGACY_PLUGIN_KEY, provider_registry.available_providers())
        instance = create_provider(LEGACY_PLUGIN_KEY)
        self.assertEqual(instance.key, LEGACY_PLUGIN_KEY)
        self.assertEqual(instance.display_name, "旧包名兼容探针")

    # ------------------------------------------------------------------ 全新进程
    def test_legacy_import_in_fresh_process(self):
        code = textwrap.dedent(
            """
            import sys
            import emby_scraper
            import scrapercraft

            assert emby_scraper is scrapercraft, "import emby_scraper 未指向同一模块对象"
            from emby_scraper.providers import BaseProvider, register_provider
            from emby_scraper.providers.base import BaseProvider as BaseDeep
            from emby_scraper.models import Metadata
            from emby_scraper.http_client import HttpClient
            from emby_scraper.config import AppConfig
            from scrapercraft.providers import BaseProvider as NewBase

            assert BaseProvider is BaseDeep is NewBase
            assert BaseProvider.__module__ == "scrapercraft.providers.base"
            assert emby_scraper.APP_NAME == "ScraperCraft"
            assert sys.modules["emby_scraper.providers"] is sys.modules["scrapercraft.providers"]
            assert sys.modules["emby_scraper.providers.base"] is sys.modules["scrapercraft.providers.base"]
            import importlib
            reg = importlib.import_module("emby_scraper.providers.registry")
            assert reg is sys.modules["scrapercraft.providers.registry"]
            assert sys.modules["emby_scraper.providers.registry"] is sys.modules["scrapercraft.providers.registry"]
            print("LEGACY_IMPORT_OK")
            """
        )
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", code],
            cwd=str(BASE),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, (proc.stdout or "") + "\n" + (proc.stderr or ""))
        self.assertIn("LEGACY_IMPORT_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
