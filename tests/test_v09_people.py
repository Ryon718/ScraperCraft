# -*- coding: utf-8 -*-
"""v0.9.0 演员资料库测试（C5：禁止相似姓名自动合并，人工合并/撤销/拆分）。"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from scrapercraft.people import PeopleManager  # noqa: E402
from scrapercraft.taskstore import TaskStore  # noqa: E402

NOW = "2026-01-01 00:00:00"


class PeopleBase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="mdc_v09_people_"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.store = TaskStore(self.root / "tasks.db")
        self.addCleanup(self.store.close)
        self.pm = PeopleManager(self.store)

    def add_work(self, wid, title="影片", number=""):
        self.store.execute(
            "INSERT INTO works (work_id, number, title, created_at, updated_at) VALUES (?,?,?,?,?)",
            (wid, number, title, NOW, NOW),
        )
        return wid


class PeopleIdentityTests(PeopleBase):
    def test_exact_name_reused_and_normalized(self):
        a = self.pm.get_or_create("张伟")
        self.assertEqual(self.pm.get_or_create("张伟"), a)
        self.assertEqual(self.pm.get_or_create("  张伟 "), a)
        self.assertEqual(self.pm.get_or_create(" 张 伟 "), self.pm.get_or_create("张 伟"))
        self.assertEqual(len(self.pm.list_people()), 2)

    def test_similar_names_never_auto_merged(self):
        names = ["张伟", "张玮", "张伟2", "张薇", "张伟 ", "伟张", "Zhang Wei", "zhang wei"]
        ids = {}
        for n in names:
            clean = n.strip()
            ids[clean] = self.pm.get_or_create(n)
        # 仅“张伟”带首尾空白视为同一人
        self.assertEqual(ids["张伟"], ids["张伟"])
        distinct = {ids[k] for k in ("张伟", "张玮", "张伟2", "张薇", "伟张", "Zhang Wei")}
        self.assertEqual(len(distinct), 6, "相似姓名/拼音近似/包含关系绝不能自动合并")
        self.assertEqual(len(self.pm.list_people()), 6, "英文名大小写视为同一精确名，其余不自动合并")
        self.assertEqual(self.pm.get_or_create("zhang wei"), ids["Zhang Wei"])
        for i in distinct:
            self.assertEqual(self.pm.get(i)["status"], "active")

    def test_empty_name_rejected(self):
        with self.assertRaises(ValueError):
            self.pm.get_or_create("   ")

    def test_alias_exact_match_links_person(self):
        pid = self.pm.get_or_create("张国荣")
        self.assertTrue(self.pm.add_alias(pid, "哥哥", source="manual"))
        self.assertEqual(self.pm.find_by_alias("哥哥"), pid)
        self.assertEqual(self.pm.get_or_create("哥哥"), pid)
        self.assertEqual(self.pm.get_or_create(" 哥哥 "), pid)
        # 别名不会让相似名误合并
        other = self.pm.get_or_create("张国容")
        self.assertNotEqual(other, pid)
        self.assertTrue(self.pm.remove_alias(pid, "哥哥"))
        self.assertIsNone(self.pm.find_by_alias("哥哥"))
        self.assertNotEqual(self.pm.get_or_create("哥哥"), pid)

    def test_external_id_conflict_requires_manual(self):
        a = self.pm.get_or_create("演员甲")
        b = self.pm.get_or_create("演员乙")
        self.assertTrue(self.pm.add_external_id(a, "douban", "1001", "https://x/1001"))
        self.assertEqual(self.pm.find_by_external_id("douban", "1001"), a)
        with self.assertRaises(ValueError) as ctx:
            self.pm.add_external_id(b, "douban", "1001")
        self.assertIn("已归属其他人物", str(ctx.exception))
        self.assertEqual(self.pm.find_by_external_id("douban", "1001"), a)
        # 重复登记给同一人幂等
        self.assertTrue(self.pm.add_external_id(a, "douban", "1001"))
        self.assertEqual(len(self.pm.list_external_ids(a)), 1)
        with self.assertRaises(ValueError):
            self.pm.add_external_id(a, "", "")
        self.assertEqual([e["provider"] for e in self.pm.list_external_ids(a)], ["douban"])
        self.assertTrue(self.pm.remove_external_id(a, "douban", "1001"))
        self.assertIsNone(self.pm.find_by_external_id("douban", "1001"))

    def test_avatar_set(self):
        pid = self.pm.get_or_create("头像演员")
        self.pm.set_avatar(pid, "asset-1")
        self.assertEqual(self.pm.get(pid)["avatar_asset_id"], "asset-1")

    def test_import_legacy_aliases_and_directory_mapping(self):
        stats = self.pm.import_legacy_aliases({"成龙": "成龙", "Jackie Chan": "成龙", "星爷": "周星驰"})
        self.assertEqual(stats["persons"], 2)
        self.assertEqual(stats["aliases_added"], 3)
        self.assertEqual(stats["aliases_added"], 3)
        cheng = self.pm.find_exact("成龙")
        self.assertEqual(self.pm.find_by_alias("星爷"), self.pm.find_exact("周星驰"))
        # 重复导入幂等
        again = self.pm.import_legacy_aliases({"成龙": "成龙", "Jackie Chan": "成龙"})
        self.assertEqual(again["aliases_added"], 0)
        mapping = self.pm.directory_mapping()
        self.assertEqual(mapping[cheng], "成龙")
        fav = self.pm.directory_mapping({"Jackie Chan": "陈港生"})
        self.assertEqual(fav[cheng], "陈港生", "人工别名优先作为目录名")
        # 别名含非法路径字符时按 sanitize_filename 清理
        pid2 = self.pm.get_or_create("a/b:c")
        flagged = self.pm.directory_mapping({"a/b:c": "x/y:z"})
        self.assertNotIn("/", flagged[pid2])
        self.assertNotIn(":", flagged[pid2])


class PeopleWorkAndMergeTests(PeopleBase):
    def test_link_work_and_list_works(self):
        p = self.pm.get_or_create("演员丙")
        w1, w2 = self.add_work("w1", "影片一"), self.add_work("w2", "影片二")
        self.pm.link_work(w1, p, "actor", 0)
        self.pm.link_work(w1, p, "actor", 0)  # 幂等
        self.pm.link_work(w2, p, "director", 0)
        works = self.pm.list_works(p)
        self.assertEqual([(r["work_id"], r["role"]) for r in works], [("w1", "actor"), ("w2", "director")])

    def test_merge_persons_moves_and_snapshots(self):
        target = self.pm.get_or_create("李小龙")
        source = self.pm.get_or_create("Bruce Lee")
        self.pm.add_alias(source, "李振藩")
        self.pm.add_external_id(source, "douban", "9999")
        self.pm.add_external_id(target, "tmdb", "111")
        w1, w2 = self.add_work("w1", "精武门"), self.add_work("w2", "猛龙过江")
        self.pm.link_work(w1, source, "actor", 0)
        self.pm.link_work(w2, source, "director", 0)
        self.pm.link_work(w1, target, "actor", 0)
        target_snap_before = self.pm.get(target)["name"]

        merge_id = self.pm.merge_persons(target, source, reason="同一人", operator="tester")
        self.assertGreater(merge_id, 0)
        src_row = self.pm.get(source)
        self.assertEqual(src_row["status"], "merged")
        self.assertEqual(src_row["merged_into"], target)
        # 作品重绑
        t_works = {(r["work_id"], r["role"]): r for r in self.pm.list_works(target)}
        self.assertIn(("w1", "actor"), t_works)
        self.assertIn(("w2", "director"), t_works)
        self.assertEqual(self.pm.list_works(source), [])
        # 别名与外部 ID 迁移
        aliases = self.pm.list_aliases(target)
        self.assertIn("李振藩", [a["alias"] for a in aliases])
        moved_alias = [a for a in aliases if a["alias"] == "李振藩"][0]
        self.assertEqual(moved_alias["source"], "merged:%d" % merge_id)
        ext = self.pm.list_external_ids(target)
        self.assertIn(("douban", "9999"), [(e["provider"], e["external_id"]) for e in ext])
        self.assertEqual(self.pm.list_external_ids(source), [])
        # 合并记录带快照
        merges = self.pm.list_merges(target)
        self.assertEqual(merges[0]["merge_id"], merge_id)
        snap = json.loads(merges[0]["source_person_snapshot_json"])
        self.assertEqual(snap["name"], "Bruce Lee")
        self.assertEqual(snap["aliases"][0]["alias"], "李振藩")
        self.assertEqual(len(snap["works"]), 2)
        json.loads(merges[0]["snapshot_json"])
        self.assertEqual(self.pm.get(target)["name"], target_snap_before)

    def test_merge_rejects_invalid_and_non_active(self):
        a, b = self.pm.get_or_create("甲"), self.pm.get_or_create("乙")
        with self.assertRaises(ValueError):
            self.pm.merge_persons(a, a)
        with self.assertRaises(ValueError):
            self.pm.merge_persons(a, "not-exist")
        self.pm.merge_persons(a, b)
        with self.assertRaises(ValueError):
            self.pm.merge_persons(a, b)

    def test_undo_merge_restores_snapshot(self):
        target = self.pm.get_or_create("周星驰")
        source = self.pm.get_or_create("Stephen Chow")
        self.pm.add_alias(source, "星爷")
        self.pm.add_external_id(source, "douban", "8888")
        w = self.add_work("w1", "功夫")
        self.pm.link_work(w, source, "actor", 0)
        merge_id = self.pm.merge_persons(target, source)
        self.assertTrue(self.pm.undo_merge(merge_id, operator="tester"))

        src = self.pm.get(source)
        self.assertEqual(src["status"], "active")
        self.assertEqual(src["merged_into"], "")
        self.assertEqual([a["alias"] for a in self.pm.list_aliases(source)], ["星爷"])
        self.assertEqual([(e["provider"], e["external_id"]) for e in self.pm.list_external_ids(source)],
                         [("douban", "8888")])
        self.assertEqual([r["work_id"] for r in self.pm.list_works(source)], ["w1"])
        # target 上迁移来的别名/作品在源上没有重复
        self.assertNotIn("星爷", [a["alias"] for a in self.pm.list_aliases(target)])
        merge_row = [m for m in self.pm.list_merges() if m["merge_id"] == merge_id][0]
        self.assertTrue(merge_row["undone_at"])
        self.assertEqual(merge_row["undone_by"], "tester")
        # 不能重复撤销
        self.assertFalse(self.pm.undo_merge(merge_id))
        self.assertFalse(self.pm.undo_merge(999999))

    def test_split_person_alias_external_id_work(self):
        pid = self.pm.get_or_create("同名演员")
        self.pm.add_alias(pid, "别名A")
        self.pm.add_external_id(pid, "douban", "7777")
        w = self.add_work("w1", "作品一")
        self.pm.link_work(w, pid, "actor", 0)

        new1 = self.pm.split_person(pid, "别名A", operator="tester")
        self.assertNotEqual(new1, pid)
        self.assertEqual(self.pm.get(new1)["name"], "别名A")
        self.assertEqual([a["alias"] for a in self.pm.list_aliases(new1)], ["别名A"])
        self.assertNotIn("别名A", [a["alias"] for a in self.pm.list_aliases(pid)])

        new2 = self.pm.split_person(pid, "", provider="douban", external_id="7777",
                                    work_ids=["w1"], operator="tester")
        self.assertEqual(self.pm.find_by_external_id("douban", "7777"), new2)
        self.assertEqual(self.pm.list_external_ids(pid), [])
        self.assertEqual(self.pm.list_works(new2)[0]["work_id"], "w1")
        self.assertEqual(self.pm.list_works(pid), [])
        reasons = [m["reason"] for m in self.pm.list_merges(new2)]
        self.assertTrue(any(str(r).startswith("split:") for r in reasons))
        # 非 active 或不存在不可拆分
        self.pm.merge_persons(pid, new1)
        with self.assertRaises(ValueError):
            self.pm.split_person(new1, "x")
        with self.assertRaises(ValueError):
            self.pm.split_person("not-exist", "x")

    def test_directory_mapping_uses_aliases_and_sanitizes(self):
        pid = self.pm.get_or_create("原名")
        self.pm.add_alias(pid, "旧名")
        mapping = self.pm.directory_mapping({"旧名": "标准目录名"})
        self.assertEqual(mapping[pid], "标准目录名")
        mapping2 = self.pm.directory_mapping()
        self.assertEqual(mapping2[pid], "原名")


if __name__ == "__main__":
    unittest.main()
