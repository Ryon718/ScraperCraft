# -*- coding: utf-8 -*-
"""Emby 标题统一编号前缀（JAV / 欧美成人影片）测试。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft import nfo  # noqa: E402
from scrapercraft.models import Metadata  # noqa: E402
from scrapercraft.title_prefix import (  # noqa: E402
    compose_emby_titles,
    normalize_jav_number,
    resolve_title_code,
    resolve_western_code,
)


def make_meta(**kw):
    base = dict(
        provider="fanza", id="snos00469", title="朝、何食わぬ顔で旦那を見送ったあと",
        original_title="朝、何食わぬ顔で旦那を見送ったあと", kind="movie", is_tv=False,
        number="SNOS-469", year="2026", premiered="2026-11-20",
        plot="みなみ羽琉。既婚。爆乳。ドM。",
        actors=["みなみ羽琉"], studio="エスワン ナンバーワンスタイル",
        countries=["日本"], languages=["ja"],
    )
    base.update(kw)
    return Metadata(**base)


class JavTitlePrefixTests(unittest.TestCase):
    def test_jav_with_number_uses_standard_number_prefix(self):
        meta = make_meta(title_cn="早晨，若无其事地送走丈夫后",
                         overview_cn="已结婚。爆乳。超级M。")
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("title"), "SNOS-469 早晨，若无其事地送走丈夫后")
        self.assertEqual(root.findtext("originaltitle"), "朝、何食わぬ顔で旦那を見送ったあと")
        self.assertEqual(root.findtext("sorttitle"), "SNOS-469")
        self.assertEqual(root.findtext("num"), "SNOS-469")
        self.assertEqual(root.findtext("plot"), "已结婚。爆乳。超级M。")
        self.assertNotIn("SNOS-469", root.findtext("plot"))

    def test_jav_without_number_keeps_original_title(self):
        meta = make_meta(number="", title_cn="", title="番号のない作品",
                         original_title="番号のない作品")
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("title"), "番号のない作品")
        self.assertEqual(root.findtext("originaltitle"), "番号のない作品")
        self.assertEqual(root.findtext("sorttitle"), "番号のない作品")
        self.assertEqual(resolve_title_code(meta), "", "不得凭空生成编号")

    def test_jav_existing_prefix_not_duplicated(self):
        meta = make_meta(title="SNOS-469 朝、何食わぬ顔で旦那を見送ったあと",
                         original_title="SNOS-469 朝、何食わぬ顔で旦那を見送ったあと",
                         title_cn="SNOS-469 早晨，若无其事地送走丈夫后")
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("title"), "SNOS-469 早晨，若无其事地送走丈夫后")
        self.assertEqual(root.findtext("sorttitle"), "SNOS-469")

    def test_jav_zero_variant_prefix_not_duplicated(self):
        meta = make_meta(provider="javbus", number="BHG-059",
                         title="BHG-059 逆エステにハマっちゃう", original_title="BHG-059 逆エステにハマっちゃう")
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("title"), "BHG-059 逆エステにハマっちゃう")
        self.assertEqual(root.findtext("sorttitle"), "BHG-059")

    def test_jav_chinese_title_missing_falls_back_to_original_without_trailing_space(self):
        meta = make_meta(title="朝、何食わぬ顔で旦那を見送ったあと", title_cn="")
        title, original, sorttitle = compose_emby_titles(
            meta, meta.title, meta.original_title, manual=False)
        self.assertEqual(title, "SNOS-469 朝、何食わぬ顔で旦那を見送ったあと")
        self.assertEqual(original, "朝、何食わぬ顔で旦那を見送ったあと")
        self.assertEqual(sorttitle, "SNOS-469")
        # 原文也为空时只保留编号，不产生尾随空格
        bare = make_meta(title="", original_title="", number="SNOS-469")
        self.assertEqual(compose_emby_titles(bare, "", "", manual=False)[0], "SNOS-469")

    def test_jav_original_title_with_other_numbers_and_year_preserved(self):
        raw = "2024 20周年記念 第2弾 作品"
        meta = make_meta(title="2024 20周年記念 第2弾 作品", original_title=raw,
                         title_cn="2024年20周年纪念 第2弹 作品")
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("title"), "SNOS-469 2024年20周年纪念 第2弹 作品")
        self.assertEqual(root.findtext("originaltitle"), raw, "原始标题中的年份与其他数字不得被改写")
        self.assertEqual(root.findtext("sorttitle"), "SNOS-469")

    def test_jav_standard_number_forms(self):
        for raw, expected in (("ipx-123", "IPX-123"), ("SNOS-469", "SNOS-469"),
                              ("SSIS-001", "SSIS-001"), ("ABP-123", "ABP-123"),
                              ("T28-123", "T28-123"), ("200GANA-1234", "200GANA-1234"),
                              ("FC2-PPV-1234567", "FC2-PPV-1234567")):
            self.assertEqual(normalize_jav_number(raw), expected, raw)
        for bad in ("", "2024", "2026-11-20", "BrazzersExxtra.25.08.26", "tx6085", "tt1234567"):
            self.assertEqual(normalize_jav_number(bad), "", bad)

    def test_madouqu_and_normal_movie_not_prefixed(self):
        madouqu = make_meta(provider="madouqu", number="tx6085", title="情深叉喔",
                            original_title="情深叉喔", countries=["中国"])
        self.assertEqual(resolve_title_code(madouqu), "")
        douban = make_meta(provider="douban", id="1291561", number="",
                           title="千与千寻", original_title="千与千寻",
                           external_ids=[{"provider": "imdb", "id": "tt0119698"}],
                           countries=["日本"])
        self.assertEqual(nfo.build_nfo(douban).findtext("title"), "千与千寻")


class WesternTitlePrefixTests(unittest.TestCase):
    def _western(self, **kw):
        base = dict(
            provider="theporndb_ext", id="568bc77f", number="BrazzersExxtra.25.08.26",
            title="Perfect Housewife's Grimy Threeway",
            original_title="Perfect Housewife's Grimy Threeway",
            title_cn="完美主妇的三人行", actors=["Melissa Stratton"],
            studio="Brazzers Exxtra", countries=["US"], languages=["en"],
            extra={"source": "theporndb_api", "sku": "", "site": {"name": "Brazzers Exxtra"}},
        )
        base.update(kw)
        return Metadata(**base)

    def test_western_with_imdb_id_prefers_imdb(self):
        meta = self._western(
            external_ids=[
                {"provider": "theporndb_ext", "id": "568bc77f"},
                {"provider": "imdb", "id": "tt1234567"},
                {"provider": "tmdb", "id": "99999"},
            ])
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("title"), "tt1234567 完美主妇的三人行")
        self.assertEqual(root.findtext("sorttitle"), "tt1234567")
        self.assertEqual(root.findtext("originaltitle"), "Perfect Housewife's Grimy Threeway")
        # provider_ids / uniqueid 保留原有全部数据源 ID，不被编号前缀改写
        uids = [(u.get("type"), u.text) for u in root.findall("uniqueid")]
        self.assertEqual(uids, [
            ("theporndb_ext", "568bc77f"), ("imdb", "tt1234567"), ("tmdb", "99999"),
        ])

    def test_western_only_theporndb_id_uses_stable_work_id(self):
        meta = self._western(number="BrazzersExxtra.25.08.26",
                             extra={"source": "theporndb_api", "sku": "", "actor_id": "actor-999",
                                    "site": {"name": "Brazzers Exxtra", "id": "site-123"}})
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("title"), "568bc77f 完美主妇的三人行")
        self.assertEqual(root.findtext("sorttitle"), "568bc77f")
        self.assertNotIn("BrazzersExxtra.25.08.26", root.findtext("title"))
        self.assertNotIn("actor-999", root.findtext("title"))
        self.assertNotIn("site-123", root.findtext("title"))

    def test_western_multiple_source_ids_choose_single_verified_id(self):
        # 不同数据源不同类型的 ID：优先 IMDb，不拼接、不混用
        meta = self._western(
            provider="theporndb_ext", id="abcd1234",
            external_ids=[
                {"provider": "theporndb_ext", "id": "abcd1234"},
                {"provider": "javbus", "id": "OTHER-999"},
                {"provider": "imdb", "id": "tt7654321"},
            ])
        self.assertEqual(resolve_western_code(meta), "tt7654321")
        # 无 IMDb 时使用 ThePornDB 主 ID，而不是其他源 ID
        meta2 = self._western(
            provider="theporndb_ext", id="abcd1234",
            external_ids=[
                {"provider": "othersite", "id": "XYZ-777"},
                {"provider": "theporndb_ext", "id": "abcd1234"},
            ])
        self.assertEqual(resolve_western_code(meta2), "abcd1234")
        # 无效 IMDb（tt 后缀不足）不采用，回退 ThePornDB ID
        meta3 = self._western(external_ids=[{"provider": "imdb", "id": "tt123"}])
        self.assertEqual(resolve_western_code(meta3), "568bc77f")

    def test_western_existing_prefix_not_duplicated(self):
        meta = self._western(
            external_ids=[{"provider": "imdb", "id": "tt1234567"}],
            title="tt1234567 Perfect Housewife", title_cn="tt1234567 完美主妇的三人行")
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("title"), "tt1234567 完美主妇的三人行")

    def test_western_chinese_title_missing_falls_back_to_original(self):
        meta = self._western(
            external_ids=[{"provider": "imdb", "id": "tt1234567"}], title_cn="")
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("title"), "tt1234567 Perfect Housewife's Grimy Threeway")
        self.assertEqual(root.findtext("originaltitle"), "Perfect Housewife's Grimy Threeway")

    def test_western_no_reliable_id_keeps_title(self):
        meta = self._western(
            provider="theporndb_ext", id="", number="",
            external_ids=[{"provider": "imdb", "id": "bad-id"}], title_cn="中文标题")
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("title"), "中文标题")
        self.assertEqual(root.findtext("sorttitle"), "中文标题")
        self.assertEqual(resolve_western_code(meta), "", "既无有效 ID 也无 number 时不生成编号")

    def test_western_uuid_provider_id_not_used_as_title_code(self):
        uid = "eb33a879-75d0-44d6-9a36-7f041eda31e9"
        meta = self._western(
            provider="theporndb_ext", id=uid, number="Vixen.26.12.18",
            title="Cute Tight Pussy Audition", original_title="Cute Tight Pussy Audition",
            title_cn="可爱紧致小穴试镜",
            external_ids=[{"provider": "theporndb_ext", "id": uid}],
            extra={"source": "theporndb_api", "sku": "", "site": {"name": "Vixen"}},
        )
        self.assertEqual(resolve_western_code(meta), "Vixen.26.12.18",
                         "UUID 内部主键不得作为编号前缀，改用可读的 number 番号")
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("title"), "Vixen.26.12.18 可爱紧致小穴试镜")
        self.assertNotIn("eb33a879", root.findtext("title"))
        self.assertEqual(root.findtext("sorttitle"), "Vixen.26.12.18")
        self.assertEqual(root.findtext("num"), "Vixen.26.12.18")
        self.assertEqual(root.findtext("originaltitle"), "Cute Tight Pussy Audition")
        # uniqueid 仍保留数据源原始作品 ID（不参与标题编号）
        uids = [(u.get("type"), u.text) for u in root.findall("uniqueid")]
        self.assertIn(("theporndb_ext", uid), uids)
        # 有 IMDb ID 时仍优先使用 IMDb（大写/合法 tt 编号），不受 UUID 影响
        meta_imdb = self._western(
            provider="theporndb_ext", id=uid, number="Vixen.26.12.18",
            title="Cute Tight Pussy Audition", original_title="Cute Tight Pussy Audition",
            title_cn="可爱紧致小穴试镜",
            external_ids=[{"provider": "theporndb_ext", "id": uid},
                          {"provider": "imdb", "id": "tt1234567"}],
            extra={"source": "theporndb_api", "sku": "", "site": {"name": "Vixen"}},
        )
        self.assertEqual(resolve_western_code(meta_imdb), "tt1234567")
        self.assertEqual(nfo.build_nfo(meta_imdb).findtext("title"), "tt1234567 可爱紧致小穴试镜")

    def test_western_agatha_derived_number_prefix_preserved_case(self):
        uid = "aed2e212-ec79-45dc-b321-78cab341f176"
        meta = self._western(
            provider="theporndb_ext", id=uid, number="Vixen.26.12.23",
            title="The Angel Anthology: Agatha And Valentina",
            original_title="The Angel Anthology: Agatha And Valentina",
            title_cn="天使选集：阿加莎与瓦伦蒂娜",
            external_ids=[{"provider": "theporndb_ext", "id": uid}],
            extra={"source": "theporndb_api", "sku": "", "site": {"name": "Vixen"}},
        )
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("title"), "Vixen.26.12.23 天使选集：阿加莎与瓦伦蒂娜")
        self.assertEqual(root.findtext("sorttitle"), "Vixen.26.12.23")
        self.assertEqual(root.findtext("num"), "Vixen.26.12.23")
        self.assertEqual(root.findtext("originaltitle"), "The Angel Anthology: Agatha And Valentina")
        # 中文标题已带相同编号前缀时不重复添加
        dup = self._western(
            provider="theporndb_ext", id=uid, number="Vixen.26.12.23",
            title="The Angel Anthology: Agatha And Valentina",
            original_title="The Angel Anthology: Agatha And Valentina",
            title_cn="Vixen.26.12.23 天使选集：阿加莎与瓦伦蒂娜",
            external_ids=[{"provider": "theporndb_ext", "id": uid}],
            extra={"source": "theporndb_api", "sku": "", "site": {"name": "Vixen"}},
        )
        self.assertEqual(nfo.build_nfo(dup).findtext("title"),
                         "Vixen.26.12.23 天使选集：阿加莎与瓦伦蒂娜")

    def test_western_other_verified_sku_used_when_no_imdb_or_provider_id(self):
        meta = self._western(
            provider="otherwestern", id="", number="BrazzersExxtra.25.08.26",
            external_ids=[], extra={"source": "other_adult_api", "sku": "CUSTOM-001"})
        # 非 ThePornDB 且不在欧美成人源清单时不做前缀（范围保护）
        self.assertEqual(resolve_title_code(meta), "")
        # 明确走欧美解析时，只有经过校验的 sku 可作为第三优先级编号
        meta.extra["provider_ids"] = {"theporndb": ""}
        # 将数据源标记为 ThePornDB 外部源并仅保留 sku
        meta2 = self._western(
            provider="theporndb_ext", id="", number="BrazzersExxtra.25.08.26",
            external_ids=[], extra={"source": "theporndb_api", "sku": "CUSTOM-001"})
        self.assertEqual(resolve_western_code(meta2), "CUSTOM-001")
        root = nfo.build_nfo(meta2)
        self.assertEqual(root.findtext("title"), "CUSTOM-001 完美主妇的三人行")

    def test_western_original_title_with_digits_and_year_preserved(self):
        raw = "Brazzers 2024 25.08.26 20th Anniversary"
        meta = self._western(
            external_ids=[{"provider": "imdb", "id": "tt1234567"}],
            title=raw, original_title=raw, title_cn="Brazzers 2024 25.08.26 20周年纪念")
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("title"), "tt1234567 Brazzers 2024 25.08.26 20周年纪念")
        self.assertEqual(root.findtext("originaltitle"), raw)
        self.assertEqual(root.findtext("sorttitle"), "tt1234567")

    def test_western_overview_and_plot_untouched(self):
        meta = self._western(
            external_ids=[{"provider": "imdb", "id": "tt1234567"}],
            plot="Ava Addams is a horny housewife.",
            overview_cn="Ava Addams 是一位好色的家庭主妇。")
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("plot"), "Ava Addams 是一位好色的家庭主妇。")
        self.assertIsNone(root.find("outline"), "无独立 outline 时不自动复制英文剧情")
        self.assertNotIn("tt1234567", root.findtext("plot"))

    def test_metadata_extra_imdb_id_supported(self):
        meta = self._western(extra={"imdb_id": "tt8888888"})
        self.assertEqual(resolve_western_code(meta), "tt8888888")


class ManualTitleTests(unittest.TestCase):
    def test_manual_nfo_preserves_user_title_without_prefix(self):
        meta = make_meta(title="手填标题", original_title="手填原标题",
                         extra={"manual": True})
        root = nfo.build_nfo(meta)
        self.assertEqual(root.findtext("title"), "手填标题")
        self.assertEqual(root.findtext("originaltitle"), "手填原标题")
        self.assertEqual(root.findtext("sorttitle"), "手填标题")


if __name__ == "__main__":
    unittest.main()
