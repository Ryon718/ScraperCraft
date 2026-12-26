# -*- coding: utf-8 -*-
"""GUI 冒烟测试（v0.4.0，离线，使用假数据源）。

覆盖：七页签构建、设置保存与读取、批量自动整理（成功移动 / 未匹配 / 多候选待确认）、
      工作台统计、批量页人工确认候选、演员页、失败任务补刮窗口（搜索+详情预览+整理）、
      按网址刮削（不支持网址明确提示 + 支持网址成功）、关闭后重启恢复任务与配置。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for p in (str(BASE), str(TESTS)):
    if p not in sys.path:
        sys.path.insert(0, p)

from tkinter import messagebox  # noqa: E402

import scrapercraft.gui as gui_module  # noqa: E402
from scrapercraft import pipeline  # noqa: E402
from scrapercraft.cache import CachedProvider, ResultCache  # noqa: E402
from scrapercraft.config import AppConfig  # noqa: E402
from scrapercraft.gui import RetryDialog, ScraperApp  # noqa: E402
from scrapercraft.taskstore import (  # noqa: E402
    FAIL_AMBIGUOUS,
    FAIL_IMAGE,
    FAIL_NETWORK,
    FAIL_NO_RESULT,
    STATUS_CONFIRM,
    STATUS_FAILED,
    STATUS_SUCCESS,
    STATUS_UNMATCHED,
    TaskStore,
)
from test_v04 import FakeProvider, make_meta, sr  # noqa: E402

WARNINGS = []
messagebox.showwarning = lambda *a, **k: WARNINGS.append(a[:2])
messagebox.showinfo = lambda *a, **k: None
messagebox.showerror = lambda *a, **k: WARNINGS.append(a[:2])
messagebox.askyesno = lambda *a, **k: True


def pump(app, seconds: float, until=None) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        try:
            app.update()
        except Exception:  # noqa: BLE001
            break
        if until is not None and until():
            return True
        time.sleep(0.02)
    return bool(until is not None and until())


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="emby_gui_v4_"))
    src = tmp / "src"
    out = tmp / "out"
    src.mkdir()
    out.mkdir()
    store = TaskStore(tmp / "tasks.db")
    app = ScraperApp(config_file=tmp / "config.json", store=store)
    app.withdraw()

    provider = FakeProvider(
        search_map={
            "流浪地球2": [sr("1", "流浪地球2"), sr("9", "流浪地球")],
            "无结果影片": [],
            "多个候选": [sr("2", "候选甲"), sr("3", "候选乙")],
            "网址影片": [],
        },
        meta_map={
            "1": make_meta(title="流浪地球2", actors=["吴京", "刘德华"], mid="1"),
            "3": make_meta(title="候选乙", actors=["演员C"], mid="3"),
            "7": make_meta(title="无结果影片", actors=["演员R"], mid="7"),
            "777": make_meta(title="网址影片", actors=["演员U"], mid="777"),
        },
    )
    app.make_provider = lambda key=None: provider  # type: ignore[method-assign]

    try:
        # 0) 页签与数据源管理
        texts = [app.notebook.tab(t, "text").strip() for t in app.notebook.tabs()]
        print("页签:", texts)
        for name in ("工作台", "智能刮削", "数据源中心", "图片中心", "演员库", "任务中心", "媒体库管理", "设置"):
            assert name in texts, name
        assert hasattr(app, "profile_box") and list(app.profile_box.cget("values")) == ["默认"]
        assert app.btn_clear_tasks.cget("text") == "清空列表"
        assert app.btn_clear_failures.cget("text") == "清空失败列表"
        assert app.btn_manual_nfo.cget("text") == "编辑元数据 / NFO…"
        assert app.btn_nfo_edit.cget("text") == "编辑 NFO"
        assert "配置方案" in app.var_profile_info.get() or "config.json" in app.var_profile_info.get()
        assert "豆瓣电影" in list(app.provider_box.cget("values"))
        prov_rows = app.prov_tree.get_children()
        assert prov_rows, "数据源列表为空"
        assert app.prov_tree.item(prov_rows[0], "values")[0] == "douban"
        print("数据源列表:", [app.prov_tree.item(i, "values")[:3] for i in prov_rows])

        # 0.1) 外部数据源插件：放入 .py 文件 → 点击“刷新数据源”即生效（含错误隔离与移除）
        from scrapercraft.providers import loader as plugin_loader, reload_plugins
        from test_plugins import PLUGIN_SOURCE

        plugin_dir = tmp / "providers"
        plugin_dir.mkdir()
        (plugin_dir / "demo_source.py").write_text(PLUGIN_SOURCE, encoding="utf-8")
        (plugin_dir / "bad_plugin.py").write_text("raise RuntimeError('bad plugin')\n", encoding="utf-8")
        orig_plugin_dir = plugin_loader.plugin_dir
        plugin_loader.plugin_dir = lambda: plugin_dir  # type: ignore[assignment]
        try:
            app.refresh_provider_plugins()
            names = list(app.provider_box.cget("values"))
            assert "插件示例源" in names, names
            rows = [app.prov_tree.item(i, "values") for i in app.prov_tree.get_children()]
            plugin_rows = [r for r in rows if r[0] == "plugdemo"]
            assert plugin_rows and "插件" in plugin_rows[0][3], rows
            err_text = app.prov_errors_text.get("1.0", "end").strip()
            assert "bad_plugin.py" in err_text, err_text
            print("插件加载成功:", plugin_rows[0][:4], "| 错误隔离:", err_text.splitlines()[0])

            # 插件参数表单：选择插件为默认数据源 → 表单自动生成 → 保存到 config.json
            app.var_provider.set("插件示例源")
            app._on_provider_changed()
            assert app._options_provider_key == "plugdemo", app._options_provider_key
            assert set(app._option_vars) == {"api_key", "use_cache", "mode", "timeout_override"}, app._option_vars
            app._option_vars["api_key"][1].set("test-key")
            app._option_vars["use_cache"][1].set(False)
            app._option_vars["mode"][1].set("full")
            app._option_vars["timeout_override"][1].set("25")
            app.save_provider_options()
            saved_cfg = AppConfig.load(tmp / "config.json")
            assert saved_cfg.provider_options.get("plugdemo") == {
                "api_key": "test-key", "use_cache": False, "mode": "full", "timeout_override": 25,
            }, saved_cfg.provider_options
            print("插件参数表单:", saved_cfg.provider_options["plugdemo"])
            app.var_provider.set("豆瓣电影")
            app._on_provider_changed()
            assert app._options_provider_key == "douban"
            assert AppConfig.load(tmp / "config.json").provider == "douban"

            (plugin_dir / "demo_source.py").unlink()
            (plugin_dir / "bad_plugin.py").unlink()
            app.refresh_provider_plugins()
            assert "插件示例源" not in list(app.provider_box.cget("values"))
            assert app.prov_errors_text.get("1.0", "end").strip() == "无"
        finally:
            plugin_loader.plugin_dir = orig_plugin_dir  # type: ignore[assignment]
            reload_plugins()
            app._populate_provider_tab()
            app._refresh_provider_choices()
        assert "豆瓣电影" in list(app.provider_box.cget("values"))

        # 1) 设置页：源目录 / 输出目录 / 递归 + 保存
        (src / "sub").mkdir()
        app._source_dirs.append(str(src))
        app._refresh_path_widgets()
        app.var_output.set(str(out))
        app.var_recursive.set(True)
        app.save_settings()
        cfg = AppConfig.load(tmp / "config.json")
        assert cfg.library.source_dirs == [str(src)]
        assert cfg.library.output_dir == str(out)
        assert cfg.library.recursive is True
        assert str(src) in app.var_scan_summary.get() and str(out) in app.var_out_summary.get()
        print("配置已保存:", cfg.library.to_dict())

        # 2) 批量自动整理：3 个视频 → 1 成功 / 1 未匹配 / 1 待确认
        v1 = src / "流浪地球2.2023.1080p.mkv"
        v2 = src / "无结果影片.mkv"
        v3 = src / "多个候选.mkv"
        v1.write_bytes(b"v1-bytes")
        v2.write_bytes(b"v2-bytes")
        v3.write_bytes(b"v3-bytes")
        app.start_batch()
        assert pump(app, 30, lambda: not app._busy and not app._batch_running), "批量整理超时"
        st = store.stats()
        print("批量后统计:", st)
        assert (st["total"], st["success"], st["unmatched"], st["confirm"]) == (3, 1, 1, 1), st

        t1 = out / "吴京" / "流浪地球2"
        assert t1.is_dir(), "未按第一主演建立目录"
        assert sorted(p.name for p in t1.iterdir()) == sorted(
            ["流浪地球2.2023.1080p.mkv", "movie.nfo", "poster.jpg", "fanart.jpg", "thumb.jpg"]
        ), sorted(p.name for p in t1.iterdir())
        assert not v1.exists(), "成功影片应已移动"
        assert v2.exists() and v3.exists(), "失败/待确认影片必须保留在原位置"
        assert not (out / "刘德华").exists(), "不应为第二主演创建副本"
        print("整理结果目录:", sorted(str(p.relative_to(out)) for p in out.rglob("*") if p.is_file()))

        # 3) 工作台统计与批量任务列表
        dash = {k: v.get() for k, v in app.var_dash.items()}
        print("工作台:", dash, "|", app.var_dash_progress.get())
        assert dash == {"total": "3", "waiting": "1", "processing": "0", "success": "1", "failed": "1", "today": "1"}, dash
        assert len(app.task_tree.get_children()) == 3
        assert not app.task_tree.selection(), "批量任务不应自动选中"
        assert len(app.fail_tree.get_children()) == 2, "失败任务页应显示 未匹配 + 待确认"
        fail_texts = [app.fail_tree.item(i, "values") for i in app.fail_tree.get_children()]
        print("失败任务列表:", [(r[0], r[3], r[5]) for r in fail_texts])

        # 4) 批量页人工确认候选 → 成功整理
        tid3 = store.get_by_path(str(v3))["id"]
        app.notebook.select(app.tab_batch)
        app.task_tree.selection_set(str(tid3))
        app._on_task_select()
        assert pump(app, 10, lambda: len(app.cand_tree.get_children()) == 2), "候选未加载"
        assert not app.cand_tree.selection(), "候选不应自动选中第一条"
        app.cand_tree.selection_set(app.cand_tree.get_children()[1])
        app._on_cand_select()
        pump(app, 0.3)
        assert "候选乙" in app.var_info2.get()
        assert pump(app, 10, lambda: app._batch_meta is not None and app._batch_meta.title == "候选乙"), "批量候选详情未加载"
        assert app.lbl_cover2.cget("image"), "批量候选应显示封面预览"
        app.show_nfo_preview()
        app.update()
        assert app._nfo_dialog is not None, "应打开 NFO 预览窗口"
        assert "<title>候选乙</title>" in app._nfo_dialog.text.get("1.0", "end")
        app._nfo_dialog.destroy()
        app._nfo_dialog = None
        app.confirm_batch_scrape()
        assert pump(app, 15, lambda: store.get(tid3)["status"] == STATUS_SUCCESS and not app._busy), "人工确认刮削超时"
        t3 = out / "演员C" / "候选乙"
        assert (t3 / "多个候选.mkv").exists() and (t3 / "movie.nfo").exists()
        assert (t3 / "poster.jpg").exists() and not v3.exists()
        print("人工确认整理成功:", t3)

        # 5) 演员管理页
        app.refresh_all()
        actors = {app.actor_tree.item(i, "values")[0]: app.actor_tree.item(i, "values")[1]
                  for i in app.actor_tree.get_children()}
        print("演员管理:", actors)
        assert actors == {"吴京": "1", "演员C": "1"}, actors
        app.actor_tree.selection_set("吴京")
        app._on_actor_select()
        pump(app, 0.2)
        assert len(app.actor_movie_tree.get_children()) == 1
        assert "流浪地球2" in app.actor_movie_tree.item(app.actor_movie_tree.get_children()[0], "values")[0]
        assert len(store.failure_tasks()) == 1

        # 6) 失败任务补刮窗口：重新搜索 → 选候选（预览演员/发行日期/封面）→ 整理
        tid2 = store.get_by_path(str(v2))["id"]
        app.refresh_all()
        app.fail_tree.selection_set(str(tid2))
        app._update_action_state()
        dlg = app.open_retry_dialog("search")
        assert isinstance(dlg, RetryDialog)
        assert dlg.btn_nfo_preview.cget("text") == "NFO 预览"
        assert dlg.btn_nfo_edit.cget("text") == "编辑 NFO"
        assert dlg.var_keyword.get() == "无结果影片"
        provider.search_map["无结果影片"] = [sr("7", "无结果影片")]
        dlg.do_search()
        assert pump(app, 10, lambda: len(dlg.cand_tree.get_children()) == 1), "补刮搜索超时"
        dlg.cand_tree.selection_set(dlg.cand_tree.get_children()[0])
        dlg._on_cand_select()
        assert pump(app, 10, lambda: dlg._selected_meta is not None), "补刮详情加载超时"
        info = dlg.var_preview_info.get()
        print("补刮预览:", info.replace("\n", " | "))
        assert "演员R" in info and "发行日期：2024-05-01" in info and "演员" in info
        assert dlg.lbl_cover.cget("image"), "应显示封面预览"
        dlg.do_confirm()
        assert pump(app, 15, lambda: store.get(tid2)["status"] == STATUS_SUCCESS and not dlg._busy), "补刮整理超时"
        assert (out / "演员R" / "无结果影片" / "无结果影片.mkv").exists()
        assert (out / "演员R" / "无结果影片" / "movie.nfo").exists()
        assert not v2.exists()
        pump(app, 1.0)
        assert store.get(tid2)["failure_reason"] == ""

        # 7) 新增一部未匹配影片，测试按网址刮削
        v4 = src / "网址影片.mkv"
        v4.write_bytes(b"v4-bytes")
        res = pipeline.process_video(store, provider, v4, out)
        assert res["task"]["status"] == STATUS_UNMATCHED, res
        tid4 = res["task"]["id"]
        app.refresh_all()
        app.fail_tree.selection_set(str(tid4))
        app._update_action_state()
        dlg2 = app.open_retry_dialog("url")

        # 7a) 不支持的网址：明确提示，不改任务状态，不伪造成功
        dlg2.var_url.set("https://unsupported.example/movie/1")
        dlg2.do_url_preview()
        assert pump(app, 10, lambda: not dlg2._busy and "不支持" in dlg2.var_preview_info.get()), dlg2.var_preview_info.get()
        assert "无法按该网址刮削" in dlg2.var_preview_info.get()
        assert store.get(tid4)["status"] == STATUS_UNMATCHED
        assert dlg2._url_meta is None
        print("不支持网址提示:", dlg2.var_preview_info.get())

        # 7b) 支持的详情页网址：解析预览 → 确认整理
        dlg2.var_url.set("fake://777")
        dlg2.do_url_preview()
        assert pump(app, 10, lambda: dlg2._mode == "url" and dlg2._url_meta is not None), "网址解析超时"
        info2 = dlg2.var_preview_info.get()
        print("网址预览:", info2.replace("\n", " | "))
        assert "演员U" in info2 and "发行日期：2024-05-01" in info2 and "网址解析成功" in info2
        dlg2.do_confirm()
        ok4 = pump(app, 15, lambda: store.get(tid4)["status"] == STATUS_SUCCESS and not dlg2._busy)
        if not ok4:
            print("DEBUG url scrape:", store.get(tid4))
            print("DEBUG dlg2:", dlg2._busy, dlg2._closed, dlg2._mode, dlg2.var_status.get(), "|", dlg2.var_preview_info.get())
            print("DEBUG warnings:", WARNINGS)
        assert ok4, "网址刮削超时"
        t4 = out / "演员U" / "网址影片"
        assert (t4 / "网址影片.mkv").exists() and (t4 / "movie.nfo").exists() and not v4.exists()
        print("网址刮削整理成功:", t4)

        # 7c) GUI 批量重试：多选两个失败任务 → 批量重新搜索并整理
        v5 = src / "批量重试甲.mkv"
        v6 = src / "批量重试乙.mkv"
        v5.write_bytes(b"v5-bytes")
        v6.write_bytes(b"v6-bytes")
        provider.search_map["批量重试甲"] = []
        provider.search_map["批量重试乙"] = []
        res5 = pipeline.process_video(store, provider, v5, out)
        res6 = pipeline.process_video(store, provider, v6, out)
        assert res5["task"]["status"] == STATUS_UNMATCHED and res6["task"]["status"] == STATUS_UNMATCHED
        tid5, tid6 = res5["task"]["id"], res6["task"]["id"]
        app.refresh_all()
        app.notebook.select(app.tab_failures)
        app.fail_tree.selection_set(str(tid5), str(tid6))
        app._update_action_state()
        assert str(app.btn_retry_selected.cget("state")) == "normal", app.btn_retry_selected.cget("state")
        provider.search_map["批量重试甲"] = [sr("51", "批量重试甲")]
        provider.search_map["批量重试乙"] = [sr("52", "批量重试乙")]
        provider.meta_map["51"] = make_meta(title="批量重试甲", actors=["演员V"], mid="51")
        provider.meta_map["52"] = make_meta(title="批量重试乙", actors=["演员W"], mid="52")
        app.retry_selected_failures()
        assert pump(app, 20, lambda: (
            not app._busy and not app._batch_running
            and store.get(tid5)["status"] == STATUS_SUCCESS
            and store.get(tid6)["status"] == STATUS_SUCCESS
        )), "GUI 批量重试超时"
        assert (out / "演员V" / "批量重试甲" / "批量重试甲.mkv").exists()
        assert (out / "演员W" / "批量重试乙" / "批量重试乙.mkv").exists()
        assert not v5.exists() and not v6.exists()
        print("GUI 批量重试成功: 演员V/批量重试甲, 演员W/批量重试乙")

        # 8) 最终统计 + 关闭重启恢复
        st2 = store.stats()
        print("最终统计:", st2)
        assert st2["total"] == 6 and st2["success"] == 6 and st2["today_success"] == 6
        assert store.failure_tasks() == []
        app.refresh_all()
        assert app.var_dash["success"].get() == "6"
        assert app.var_dash["failed"].get() == "0"
        app._on_close()

        app2 = ScraperApp(config_file=tmp / "config.json", store=TaskStore(tmp / "tasks.db"))
        app2.withdraw()
        try:
            assert app2.var_dash["total"].get() == "6"
            assert app2.var_dash["success"].get() == "6"
            assert len(app2.actor_tree.get_children()) == 6, "重启后演员目录应恢复"
            assert app2._source_dirs == [str(src)]
            assert app2.var_output.get() == str(out)
            print("重启恢复:", {k: v.get() for k, v in app2.var_dash.items()})
        finally:
            app2._on_close()

        # 9) v0.6：演员别名映射、目标目录冲突弹窗回调（suffix）、冲突对话框与别名对话框
        base = tmp / "v6"
        src3 = base / "src"
        out3 = base / "out"
        src3.mkdir(parents=True)
        out3.mkdir(parents=True)
        store3 = TaskStore(base / "tasks.db")
        app3 = ScraperApp(config_file=base / "config.json", store=store3)
        app3.withdraw()
        try:
            app3._source_dirs.append(str(src3))
            app3._refresh_path_widgets()
            app3.var_output.set(str(out3))
            app3.var_recursive.set(True)
            p3 = FakeProvider(
                search_map={"别名影片": [sr("11", "别名影片")], "冲突影片": [sr("12", "冲突影片")]},
                meta_map={
                    "11": make_meta(title="别名影片", actors=["原名演员", "演员乙"], mid="11"),
                    "12": make_meta(title="冲突影片", actors=["原名演员"], mid="12"),
                },
            )
            app3.make_provider = lambda key=None: p3  # type: ignore[method-assign]
            conflicts_seen = []

            def resolver(info):
                conflicts_seen.append(info)
                return "suffix"

            app3._resolve_dir_conflict_dialog = resolver  # type: ignore[method-assign]
            app3.set_actor_alias("原名演员", "标准演员")
            assert AppConfig.load(base / "config.json").actor_aliases == {"原名演员": "标准演员"}

            (src3 / "别名影片.mkv").write_bytes(b"alias-video")
            conflict_dir = out3 / "标准演员" / "冲突影片"
            conflict_dir.mkdir(parents=True)
            (conflict_dir / "old.txt").write_bytes(b"old")
            (src3 / "冲突影片.mkv").write_bytes(b"conflict-video")

            app3.start_batch()
            assert pump(app3, 30, lambda: not app3._busy and not app3._batch_running), "v0.6 批量超时"
            assert len(conflicts_seen) == 1, conflicts_seen
            info = conflicts_seen[0]
            assert info["movie_title"] == "冲突影片" and info["actor"] == "标准演员", info
            assert [e["name"] for e in info["existing_files"]] == ["old.txt"], info["existing_files"]
            assert info["suggested_title"] == "冲突影片 (2)", info
            assert (out3 / "标准演员" / "别名影片" / "别名影片.mkv").exists(), "别名映射应决定演员目录"
            assert not (out3 / "原名演员").exists(), "不应生成未映射的演员目录"
            assert (out3 / "标准演员" / "冲突影片 (2)" / "冲突影片.mkv").exists(), "冲突选择 suffix 应移到新目录"
            assert (out3 / "标准演员" / "冲突影片" / "old.txt").exists(), "旧目录必须保持原样"
            print("v0.6 别名+冲突:", sorted(p.name for p in (out3 / "标准演员").iterdir()))

            # 真实 DirConflictDialog：自动点击“跳过此影片”，验证返回决策
            from scrapercraft.gui import ActorAliasDialog, DirConflictDialog

            def click_skip():
                for child in app3.winfo_children():
                    if isinstance(child, DirConflictDialog):
                        child._done("skip")

            app3.after(120, click_skip)
            dlg_test = DirConflictDialog(app3, info)
            assert dlg_test.decision == "skip", dlg_test.decision
            print("DirConflictDialog 按钮决策:", dlg_test.decision)

            # 真实 ActorAliasDialog：显示已有映射、添加新映射并持久化
            alias_dlg = ActorAliasDialog(app3)
            app3.update()
            assert alias_dlg.alias_tree.exists("原名演员"), "别名对话框应显示已有映射"
            alias_dlg.var_raw.set("英文名")
            alias_dlg.var_alias.set("标准英文名")
            alias_dlg.add_or_update()
            assert AppConfig.load(base / "config.json").actor_aliases.get("英文名") == "标准英文名"
            alias_dlg.destroy()
            print("ActorAliasDialog 映射:", AppConfig.load(base / "config.json").actor_aliases)
        finally:
            app3._on_close()

        # 10) v0.7：设置页新选项、缓存包装、暂停/继续按钮、失败中心筛选/分组/导出/右键/网络重试
        base7 = tmp / "v7"
        src7 = base7 / "src"
        out7 = base7 / "out"
        src7.mkdir(parents=True)
        out7.mkdir(parents=True)
        # 准备缓存目录中的占位文件，验证“清空缓存”
        cache_dir7 = gui_module.cache_dir()
        cache_dir7.mkdir(parents=True, exist_ok=True)
        ResultCache(cache_dir7).set("smoke", "k", {"x": 1})
        store4 = TaskStore(base7 / "tasks.db")
        app4 = ScraperApp(config_file=base7 / "config.json", store=store4)
        app4.withdraw()
        try:
            # 10.1 设置页：新开关与缓存设置持久化
            app4._source_dirs.append(str(src7))
            app4._refresh_path_widgets()
            app4.var_output.set(str(out7))
            assert app4.var_skip_nfo.get() is True and app4.var_lock_nfo.get() is True
            assert app4.var_cache_enabled.get() is True and app4.var_cache_ttl.get() == "24"
            app4.var_skip_nfo.set(False)
            app4.var_lock_nfo.set(False)
            app4.var_cache_enabled.set(False)
            app4.var_cache_ttl.set("12")
            app4.save_settings()
            saved7 = AppConfig.load(base7 / "config.json")
            assert saved7.library.skip_if_nfo is False and saved7.library.lock_nfo is False
            assert saved7.cache.enabled is False and saved7.cache.ttl_hours == 12
            app4.var_skip_nfo.set(True)
            app4.var_lock_nfo.set(True)
            app4.var_cache_enabled.set(True)
            app4.var_cache_ttl.set("24")
            app4.save_settings()
            print("v0.7 设置保存:", AppConfig.load(base7 / "config.json").library.to_dict(),
                  AppConfig.load(base7 / "config.json").cache.to_dict())

            # 10.2 make_provider 按配置包装本地缓存
            wrapped = app4.make_provider("douban")
            assert isinstance(wrapped, CachedProvider), type(wrapped)
            assert wrapped.key == "douban"
            assert wrapped.supports_direct_url is True
            app4.var_cache_enabled.set(False)
            raw_provider = app4.make_provider("douban")
            assert not isinstance(raw_provider, CachedProvider), "关闭缓存后不应包装"
            app4.var_cache_enabled.set(True)
            print("v0.7 缓存包装:", type(wrapped).__name__, "| 关闭后:", type(raw_provider).__name__)

            # 10.3 清空缓存
            assert ResultCache(cache_dir7).stats()["files"] >= 1
            app4.clear_result_cache()
            assert ResultCache(cache_dir7).stats()["files"] == 0
            assert "0 个文件" in app4.var_cache_info.get(), app4.var_cache_info.get()
            print("v0.7 清空缓存:", app4.var_cache_info.get())

            # 10.4 批量暂停 / 继续按钮状态与事件
            app4._busy = True
            app4._batch_running = True
            app4._stop_event.clear()
            app4._pause_event.clear()
            app4._update_action_state()
            assert str(app4.btn_pause.cget("state")) == "normal", app4.btn_pause.cget("state")
            assert str(app4.btn_stop.cget("state")) == "normal"
            app4.toggle_pause_batch()
            assert app4._pause_event.is_set()
            assert app4.btn_pause.cget("text") == "继续"
            assert "暂停" in app4.var_status.get()
            app4._handle_task_event({"type": "paused", "paused": True})
            assert "已暂停" in app4.var_status.get(), app4.var_status.get()
            app4.toggle_pause_batch()
            assert not app4._pause_event.is_set()
            assert app4.btn_pause.cget("text") == "暂停"
            assert "继续" in app4.var_status.get()
            app4._handle_task_event({"type": "paused", "paused": False})
            app4._reset_pause_state()
            app4._busy = False
            app4._batch_running = False
            app4._update_action_state()
            assert str(app4.btn_pause.cget("state")) == "disabled"
            assert str(app4.btn_stop.cget("state")) == "disabled"
            print("v0.7 暂停按钮: 正常切换 暂停 ⇄ 继续 并联动状态栏")

            # 10.5 失败任务页：准备 5 条不同失败原因的任务
            def add_fail(name, status, reason, detail="", query="", code=""):
                video = src7 / name
                video.write_bytes(b"fail-video")
                tid = store4.insert_task(str(video), source_dir=str(src7), code=code, query=query,
                                         provider="fake", status=status, stage="失败")
                store4.update_task(tid, status=status, failure_reason=reason, error_detail=detail)
                return tid

            t_nr1 = add_fail("无结果甲.mkv", STATUS_UNMATCHED, FAIL_NO_RESULT, "未搜到")
            t_nr2 = add_fail("无结果乙.mkv", STATUS_UNMATCHED, FAIL_NO_RESULT, "未搜到")
            t_nw = add_fail("网络失败影片.mkv", STATUS_FAILED, FAIL_NETWORK, "请求超时", query="网络失败影片")
            t_img = add_fail("图片失败.mkv", STATUS_FAILED, FAIL_IMAGE, "图片下载失败")
            t_amb = add_fail("待确认影片.mkv", STATUS_CONFIRM, FAIL_AMBIGUOUS, "多个候选")
            app4.refresh_failures()
            assert app4._fail_counts == {FAIL_NO_RESULT: 2, FAIL_NETWORK: 1, FAIL_IMAGE: 1, FAIL_AMBIGUOUS: 1}, app4._fail_counts
            values = list(app4.fail_filter_box.cget("values"))
            assert values[0] == "全部（5）", values
            assert "没有搜索结果（2）" in values and "网络连接失败（1）" in values, values
            assert len(app4.fail_tree.get_children()) == 5
            assert "按原因分组" in app4.var_fail_info.get()
            print("v0.7 失败原因分组:", values)

            # 10.6 按原因筛选
            app4.var_fail_filter.set("没有搜索结果（2）")
            app4._on_fail_filter_change()
            assert len(app4.fail_tree.get_children()) == 2
            assert set(app4.fail_tree.get_children()) == {str(t_nr1), str(t_nr2)}
            assert "显示 2 / 共 5" in app4.var_fail_info.get(), app4.var_fail_info.get()
            app4.var_fail_filter.set("全部（5）")
            app4._on_fail_filter_change()
            assert len(app4.fail_tree.get_children()) == 5
            assert app4._fail_filter_reason == ""
            print("v0.7 筛选:", app4.var_fail_info.get()[:60])

            # 10.7 导出 CSV（全部 / 当前筛选）
            csv_all = base7 / "失败任务_全部.csv"
            csv_one = base7 / "失败任务_网络.csv"
            orig_asksave = gui_module.filedialog.asksaveasfilename
            try:
                gui_module.filedialog.asksaveasfilename = lambda **kw: str(csv_all)
                app4.export_failures_csv()
                app4.var_fail_filter.set("网络连接失败（1）")
                app4._on_fail_filter_change()
                gui_module.filedialog.asksaveasfilename = lambda **kw: str(csv_one)
                app4.export_failures_csv()
            finally:
                gui_module.filedialog.asksaveasfilename = orig_asksave
            assert csv_all.is_file() and csv_one.is_file()
            assert csv_all.read_bytes().startswith(b"\xef\xbb\xbf")
            lines_all = [ln for ln in csv_all.read_text(encoding="utf-8-sig").splitlines() if ln.strip()]
            lines_one = [ln for ln in csv_one.read_text(encoding="utf-8-sig").splitlines() if ln.strip()]
            assert len(lines_all) == 6 and "网络失败影片.mkv" in csv_all.read_text(encoding="utf-8-sig"), len(lines_all)
            assert len(lines_one) == 2 and "网络失败影片.mkv" in csv_one.read_text(encoding="utf-8-sig"), lines_one
            print("v0.7 导出 CSV: 全部 %d 行（含表头），筛选后 %d 行" % (len(lines_all), len(lines_one)))

            # 10.8 右键菜单项与“复制错误详情”
            labels = []
            for idx in range(app4.fail_menu.index("end") + 1):
                if app4.fail_menu.type(idx) == "command":
                    labels.append(app4.fail_menu.entrycget(idx, "label"))
            assert "复制错误详情" in labels and "打开原文件目录" in labels and "按网址刮削…" in labels, labels
            assert "清除选中失败任务…" in labels, labels
            app4.fail_tree.selection_set(str(t_nw))
            app4._update_action_state()
            app4.copy_failure_detail()
            clip = app4.clipboard_get()
            assert "网络失败影片.mkv" in clip and FAIL_NETWORK in clip and "请求超时" in clip, clip
            print("v0.7 右键菜单:", labels)

            # 10.9 全部重试网络类失败（只重试网络失败，不影响其它原因；筛选随原因消失自动回到全部）
            provider4 = FakeProvider(
                search_map={"网络失败影片": [sr("91", "网络失败影片")]},
                meta_map={"91": make_meta(title="网络失败影片", actors=["演员NW"], mid="91")},
            )
            app4.make_provider = lambda key=None: provider4  # type: ignore[method-assign]
            assert app4._fail_filter_reason == FAIL_NETWORK
            app4.retry_network_failures()
            assert pump(app4, 20, lambda: not app4._busy and not app4._batch_running), "v0.7 网络重试超时"
            assert provider4.search_calls == ["网络失败影片"], provider4.search_calls
            assert store4.get(t_nw)["status"] == STATUS_SUCCESS
            assert store4.get(t_img)["status"] == STATUS_FAILED
            assert store4.get(t_nr1)["status"] == STATUS_UNMATCHED
            assert (out7 / "演员NW" / "网络失败影片" / "网络失败影片.mkv").exists()
            assert app4._fail_filter_reason == "", "网络失败原因消失后筛选应自动回到全部"
            assert app4._fail_counts.get(FAIL_NETWORK) is None and sum(app4._fail_counts.values()) == 4
            assert len(app4.fail_tree.get_children()) == 4
            assert "失败任务" in values[0] or app4.var_fail_filter.get().startswith("全部（4）"), app4.var_fail_filter.get()
            print("v0.7 网络类失败重试: 仅网络失败影片整理成功 ->", store4.get(t_nw)["output_path"])
        finally:
            app4._on_close()

        # 11) v0.8.0：多源设置 / 数据源能力与健康 / 候选评分展示 / 后台健康检查
        base8 = tmp / "v8"
        base8.mkdir()
        store8 = TaskStore(base8 / "tasks.db")
        app8 = ScraperApp(config_file=base8 / "config.json", store=store8)
        app8.withdraw()
        try:
            from scrapercraft.config import MultiSourceSettings
            from scrapercraft.models import SearchResult as _SR
            from scrapercraft.providers.scheduler import ProviderPool as _Pool
            assert hasattr(app8, "var_multi_enabled") and hasattr(app8, "lb_multi_priority")
            assert bool(app8.var_multi_enabled.get()) is False, "多源默认关闭"
            rows8 = [app8.prov_tree.item(i, "values") for i in app8.prov_tree.get_children()]
            keys8 = [r[0] for r in rows8]
            assert "douban" in keys8 and "tmdb" in keys8, keys8
            tmdb_row = [r for r in rows8 if r[0] == "tmdb"][0]
            assert "密钥" in tmdb_row[5], tmdb_row
            assert hasattr(app8, "btn_test_provider")
            # 设置保存 / 读回
            app8.var_multi_enabled.set(True)
            app8.var_multi_concurrency.set("2")
            app8.var_multi_timeout.set("8")
            app8.var_multi_retries.set("1")
            app8.var_match_auto.set("92")
            app8.var_match_confirm.set("72")
            app8.var_match_weights["number"].set("60")
            while app8._multi_priority.index("tmdb") > 0:
                app8.lb_multi_priority.selection_clear(0, "end")
                app8.lb_multi_priority.selection_set(app8._multi_priority.index("tmdb"))
                app8._move_multi_priority(-1)
            app8.save_settings()
            cfg8 = AppConfig.load(base8 / "config.json")
            assert cfg8.multi.enabled is True and cfg8.multi.concurrency == 2
            assert cfg8.multi.timeout == 8.0 and cfg8.multi.retries == 1
            assert cfg8.multi.auto_threshold == 92 and cfg8.multi.confirm_threshold == 72
            assert cfg8.multi.weights["number"] == 60
            assert cfg8.multi.providers[0] == "tmdb", cfg8.multi.providers
            # 候选评分 / 来源 / 冲突展示
            item8 = _SR(provider="tmdb", id="movie:1", title="多源候选", year="2024")
            item8.extra.update({"_match_score": 87.5, "_match_decision": "confirm",
                                "_match_conflict": "number_conflict"})
            app8._show_candidates([item8])
            vals8 = app8.cand_tree.item(app8.cand_tree.get_children()[0], "values")
            assert vals8[4] == "tmdb" and vals8[5] == "87.5" and "number_conflict" in vals8[6], vals8
            info8 = app8._candidate_info(item8)
            assert "来源：tmdb" in info8 and "匹配评分" in info8, info8

            class HProv(FakeProvider):
                def __init__(self, key):
                    super().__init__()
                    self.key = key
                    self.display_name = key

                def health_check(self):
                    return {"ok": True, "status": "ok", "detail": "连接正常"}

            pool8 = _Pool([HProv("h1"), HProv("h2")], MultiSourceSettings(enabled=True, concurrency=2),
                          store=store8)
            orig_make_pool = app8.make_pool
            app8.make_pool = lambda: pool8  # type: ignore[method-assign]
            try:
                worker_prov = app8.make_worker_provider()
                assert isinstance(worker_prov, _Pool) and len(worker_prov.providers) == 2
                app8.test_providers()
                assert pump(app8, 10, lambda: "正常" in app8.var_provider_health.get()), app8.var_provider_health.get()
                assert "h1：正常" in app8.var_provider_health.get()
            finally:
                app8.make_pool = orig_make_pool  # type: ignore[method-assign]
            print("v0.8 多源设置:", cfg8.multi.to_dict())
            print("v0.8 健康检查:", app8.var_provider_health.get())
        finally:
            app8._on_close()
            store8.close()

        # 12) v0.9.5：新页签（图片中心 / 媒体库管理）/ 设置页备份恢复与 Emby 联动 / 后台线程 / 撤销预览
        base95 = tmp / "v95"
        base95.mkdir()
        store95 = TaskStore(base95 / "tasks.db")
        app95 = ScraperApp(config_file=base95 / "config.json", store=store95)
        app95.withdraw()
        try:
            from scrapercraft.config import EmbySettings as _ES
            from scrapercraft.image_assets import ImageManager as _IM
            from scrapercraft import operations as _ops
            for attr in ("btn_backup_now", "btn_restore_backup", "btn_test_emby", "ent_emby_url",
                         "img_tree", "btn_img_download", "btn_img_retry", "library_text",
                         "btn_lib_scan", "btn_lib_report" if hasattr(app95, "btn_lib_report") else "btn_lib_dup",
                         "btn_lib_undo", "var_dash_recovery"):
                assert hasattr(app95, attr), attr
            texts95 = [app95.notebook.tab(t, "text").strip() for t in app95.notebook.tabs()]
            assert "图片中心" in texts95 and "媒体库管理" in texts95, texts95

            # 12.1 设置页 Emby 配置保存（敏感项本地明文，界面掩码显示）
            app95.var_emby_enabled.set(True)
            app95.var_emby_url.set("http://192.168.1.9:8096/")
            app95.var_emby_key.set("K-SMOKE-95")
            app95.var_emby_refresh.set(True)
            app95.var_emby_timeout.set("4")
            app95.save_settings()
            cfg95 = AppConfig.load(base95 / "config.json")
            assert cfg95.emby.enabled is True and cfg95.emby.url == "http://192.168.1.9:8096"
            assert cfg95.emby.api_key == "K-SMOKE-95" and cfg95.emby.refresh_on_success is True
            assert cfg95.emby.timeout == 4.0
            assert app95.ent_emby_key.cget("show") == "*", "API Key 输入框应掩码显示"

            # 12.2 Emby 测试连接：后台线程 + 队列回主线程（不阻塞事件循环）
            orig_check = _ES  # 保留引用防误删
            from scrapercraft.integrations.emby import EmbyClient as _EC
            with mock.patch.object(_EC, "check_connection", return_value={"ok": True, "status": 200,
                                                                          "detail": "成功", "elapsed_ms": 5}):
                app95.test_emby_connection()
                assert pump(app95, 10, lambda: "成功" in app95.var_emby_info.get()), app95.var_emby_info.get()
            app95.q.put(("emby_test_done", {"ok": False, "detail": "HTTP 500 api_key=K-SMOKE-95"}))
            assert pump(app95, 2, lambda: "失败" in app95.var_emby_info.get()), app95.var_emby_info.get()
            assert "K-SMOKE-95" not in app95.var_emby_info.get(), "Emby 测试日志不得泄漏 Key"

            # 12.3 立即备份 + 从备份恢复（二次确认、恢复前自动备份）
            store95.insert_task(str(base95 / "src.mp4"), code="SMOKE-1")
            app95.backup_database_now()
            assert "已备份" in app95.var_backup_info.get(), app95.var_backup_info.get()
            backups95 = base95 / "backups"
            bdirs95 = [p for p in backups95.iterdir() if p.is_dir() and p.name.startswith("backup_manual_")]
            assert bdirs95 and (bdirs95[0] / "tasks.db").is_file(), list(backups95.iterdir())
            orig_askdir = gui_module.filedialog.askdirectory
            gui_module.filedialog.askdirectory = lambda **kw: str(bdirs95[0])
            try:
                store95.insert_task(str(base95 / "after.mp4"), code="SMOKE-2")
                app95.restore_database_from_backup()
            finally:
                gui_module.filedialog.askdirectory = orig_askdir
            assert "已从备份恢复" in app95.var_backup_info.get(), app95.var_backup_info.get()
            assert [t["code"] for t in app95.store.list_tasks(order="id")] == ["SMOKE-1"]
            assert len([p for p in backups95.iterdir() if p.is_dir() and p.name.startswith("pre_restore_")]) == 1
            assert not (BASE / "data" / "backups").exists() or not any(
                p.name.startswith("pre_restore_") for p in (BASE / "data" / "backups").iterdir()), \
                "恢复应备份到当前 store 所在目录，不应写入项目 data 目录"

            # 12.4 图片中心：模拟候选数据 + 选中 / 锁定 / 后台队列刷新
            mgr95 = _IM(app95.store, cache_dir=base95 / "img_cache")
            aid_a = mgr95.add_candidate("w_smoke", "poster", "douban", "https://img.test/a.jpg")
            aid_b = mgr95.add_candidate("w_smoke", "poster", "douban", "https://img.test/b.jpg")
            app95.store.execute(
                "UPDATE image_assets SET status='validated', width=600, height=900, format='JPEG' "
                "WHERE asset_id IN (?,?)", (aid_a, aid_b))
            mgr95.select(aid_a)
            app95.var_img_work.set("w_smoke")
            app95._reload_image_tree()
            rows95 = app95.img_tree.get_children()
            assert len(rows95) == 2, rows95
            app95.img_tree.selection_set(aid_b)
            app95.select_images_selected()
            assert mgr95.get(aid_b).selected, "图片中心“选中”应生效"
            app95.img_tree.selection_set(aid_b)
            app95.toggle_lock_image()
            assert mgr95.get(aid_b).locked, "图片中心“锁定”应生效"
            app95.q.put(("image_assets_done", {"ok": False, "asset_id": aid_b, "status": "failed",
                                               "error": "模拟校验失败", "work_id": "w_smoke"}))
            assert pump(app95, 2, lambda: "图片中心：" in app95.log_text.get("1.0", "end")), "图片中心后台结果应写日志"
            print("v0.9.5 图片中心行数:", len(app95.img_tree.get_children()))

            # 12.5 媒体库管理：增量扫描（后台线程）+ 只读重复报告 + 同作品多版本
            src95 = base95 / "src"
            src95.mkdir()
            (src95 / "新影片.mp4").write_bytes(b"new-video-bytes-95")
            app95._source_dirs = [str(src95)]
            out95 = base95 / "out"
            out95.mkdir()
            app95.var_output.set(str(out95))
            app95.notebook.select(app95.tab_library)
            app95.run_library_scan()
            assert pump(app95, 15, lambda: "增量扫描完成" in app95.var_library_info.get()), app95.var_library_info.get()
            assert "新文件" in app95.library_text.get("1.0", "end")
            assert (src95 / "新影片.mp4").is_file(), "只读扫描不得删除文件"
            app95.run_duplicate_report()
            assert pump(app95, 15, lambda: "只读报告" in app95.var_library_info.get()), app95.var_library_info.get()
            assert "未删除任何文件" in app95.var_library_info.get()
            app95.show_work_versions()
            assert "同作品多版本" in app95.var_library_info.get()

            # 12.6 批次撤销预览：被阻止任务列出原因且不修改任何文件
            j95 = _ops.OperationJournal(app95.store)
            bid95 = j95.new_batch("scrape", output_root=str(out95))
            miss_dst = base95 / "not_moved" / "missing.mp4"
            miss_src = base95 / "not_moved_src" / "missing.mp4"
            t95 = app95.store.insert_task(str(miss_src), status="success")
            op95 = j95.begin_op(bid95, task_id=t95, action="move_video", src=str(miss_src),
                                dst=str(miss_dst), size=10, fingerprint="fp")
            j95.finish_op(op95, "done", "已移动")
            j95.finish_batch(bid95, "finished", summary={"success": 1})
            app95.preview_undo_latest_batch()  # askyesno 被 stub 为 True，但 blocked 时不会执行撤销
            assert "被阻止 1" in app95.var_library_info.get(), app95.var_library_info.get()
            assert "blocked_modified" in app95.library_text.get("1.0", "end")
            assert app95.store.get(t95)["status"] == "success", "blocked 任务不应被修改状态"
            print("v0.9.5 撤销预览:", app95.var_library_info.get())
            print("v0.9.5 备份信息:", app95.var_backup_info.get())
            print("v0.9.5 Emby:", cfg95.emby.to_dict()["url"], "| 密钥掩码:", cfg95.emby.to_dict()["api_key"])

            # 13. Poster 新逻辑：封面预览点击入口 + 手工裁切编辑器 + 已整理影片 Poster 重写
            from PIL import Image as PILImage
            from scrapercraft import poster_crops
            from scrapercraft.images import save_jpeg, watermark_original_path
            from scrapercraft.poster_crop_dialog import PosterCropDialog
            assert app95.lbl_cover2.cget("cursor") == "hand2"
            assert app95.lbl_cover1.cget("cursor") == "hand2"
            assert app95.lbl_cover2.bind("<Button-1>"), "智能刮削封面预览应绑定点击裁切"
            assert app95.var_crop_from_fanart.get() is False, "自动裁切右边默认关闭"
            src_img = PILImage.new("RGB", (1200, 600), (0, 200, 0))
            src_img.paste(PILImage.new("RGB", (400, 600), (20, 20, 220)), (800, 0))
            saved_boxes = []
            dlg = PosterCropDialog(
                app95, src_img,
                source_url="https://c0.jdbstatic.com/covers/5n/5nDV68.jpg",
                on_save=lambda box, aspect, wm: saved_boxes.append((box, aspect, wm)),
            )
            assert dlg._box[0] > 0.6, "默认裁切框与自动裁切右边一致"
            dlg._wm_custom_var.set("专属字样")
            dlg._wm_quick_vars["LTX"].set(True)
            dlg._wm_res_var.set(True)
            dlg._save()
            assert saved_boxes and len(saved_boxes[0][0]) == 4
            assert saved_boxes[0][1] == "2:3（海报）"
            assert saved_boxes[0][2] == {
                "custom_text": "专属字样", "quick_labels": ["LTX"], "resolution": True,
            }
            crop_file = tmp / "poster_crops.json"
            with mock.patch("scrapercraft.poster_crops._store_path", return_value=crop_file):
                assert poster_crops.save_manual_crop(
                    "https://smoke.example.test/p.jpg", saved_boxes[0][0],
                    watermark=saved_boxes[0][2],
                )
                rec = poster_crops.get_manual_crop("https://smoke.example.test/p.jpg")
                assert rec and rec["watermark"]["custom_text"] == "专属字样"
            lib_dir = tmp / "poster_lib"
            lib_dir.mkdir()
            target = lib_dir / "poster.jpg"
            save_jpeg(src_img, target)
            clean = watermark_original_path(target, tmp / "cache")
            save_jpeg(src_img, clean)
            with mock.patch("scrapercraft.images.default_cache_dir", return_value=tmp / "cache"):
                assert clean.is_file()
                app95._write_cropped_poster_to_library(
                    str(target), src_img.crop((800, 0, 1200, 600)),
                    watermark_override=saved_boxes[0][2],
                )
            with PILImage.open(target) as out_img:
                assert out_img.size == (400, 600), out_img.size
                assert any(
                    out_img.convert("RGB").getpixel((x, y)) != (20, 20, 220)
                    for x in range(200, 400, 4) for y in range(0, 220, 4)
                ), "弹窗自定义水印应写入最终 Poster"
            with PILImage.open(clean) as clean_img:
                assert clean_img.size == (1200, 600), "干净底图应保留原始海报"
            print("Poster 手工裁切 + 自定义水印:", saved_boxes[0][1],
                  saved_boxes[0][2]["custom_text"], "-> 400x600")

            # 14. Poster 关键词水印与右下角分辨率水印设置
            assert app95.var_watermark_resolution.get() is False, "分辨率水印默认关闭"
            assert app95.var_wm_ltx_keywords.get() == "LTX"
            app95.var_wm_ltx_keywords.set("LEAK, LTX")
            app95.var_wm_crack_keywords.set("破解, FIX")
            app95.var_wm_subtitle_keywords.set("中字")
            app95.var_watermark_resolution.set(True)
            app95.save_provider_options()
            saved_cfg = AppConfig.load(base95 / "config.json").library
            assert saved_cfg.poster_watermark_ltx_keywords == ["LEAK", "LTX"]
            assert saved_cfg.poster_watermark_crack_keywords == ["破解", "FIX"]
            assert saved_cfg.poster_watermark_subtitle_keywords == ["中字"]
            assert saved_cfg.poster_watermark_resolution is True
            wm_target = lib_dir / "poster_wm.jpg"
            save_jpeg(src_img, wm_target)
            save_jpeg(src_img, watermark_original_path(wm_target, tmp / "cache"))
            probe_stub = mock.Mock(ok=True, width=1920, height=1080, reason="")
            with mock.patch("scrapercraft.images.default_cache_dir", return_value=tmp / "cache"), \
                 mock.patch("scrapercraft.media_info.probe_video", return_value=probe_stub):
                app95._write_cropped_poster_to_library(
                    str(wm_target), src_img.crop((800, 0, 1200, 600)),
                    str(lib_dir / "SNOS-469-LEAK-FIX-中字.mp4"),
                )
            with PILImage.open(wm_target) as wm_img:
                rgb = wm_img.convert("RGB")
                assert rgb.size == (400, 600)
                assert any(
                    rgb.getpixel((x, y)) != (0, 200, 0)
                    for x in range(280, 400, 4) for y in range(540, 600, 4)
                ), "手工裁切回写应带右下角 1080P 角标"
            print("Poster 水印设置:", saved_cfg.poster_watermark_ltx_keywords,
                  "| 分辨率角标: 1080P")

            # 15. NFO 内容过滤（不写入导演 / 男演员）
            assert app95.var_nfo_filter_directors.get() is False, "导演过滤默认关闭"
            assert app95.var_nfo_filter_male_actors.get() is False, "男演员过滤默认关闭"
            app95.var_nfo_filter_directors.set(True)
            app95.var_nfo_filter_male_actors.set(True)
            app95.var_nfo_filter_male_names.set("Cash, Mick Blue")
            cur_filter = app95.current_nfo_filter()
            assert cur_filter["filter_directors"] is True
            assert cur_filter["filter_male_actors"] is True
            assert cur_filter["male_names"] == ["Cash", "Mick Blue"]
            app95.save_provider_options()
            saved_cfg2 = AppConfig.load(base95 / "config.json").library
            assert saved_cfg2.nfo_filter_directors is True
            assert saved_cfg2.nfo_filter_male_actors is True
            assert saved_cfg2.nfo_filter_male_names == ["Cash", "Mick Blue"]
            print("NFO 过滤设置:", saved_cfg2.nfo_filter_directors,
                  saved_cfg2.nfo_filter_male_actors, saved_cfg2.nfo_filter_male_names)

            # 16. 整理重命名与源目录清理设置
            assert app95.var_rename_by_number.get() is True, "整理按番号重命名默认开启"
            assert app95.var_source_cleanup.get() is False, "源目录自动清理默认关闭"
            assert app95.var_source_cleanup_include_videos.get() is False, "同时清理视频默认关闭"
            app95.var_rename_by_number.set(False)
            app95.var_source_cleanup.set(True)
            app95.var_source_cleanup_keywords.set("www.98t.com, 广告")
            app95.var_source_cleanup_include_videos.set(True)
            app95.save_provider_options()
            saved_cfg3 = AppConfig.load(base95 / "config.json").library
            assert saved_cfg3.organizer_rename_by_number is False
            assert saved_cfg3.source_cleanup_enabled is True
            assert saved_cfg3.source_cleanup_keywords == ["www.98t.com", "广告"]
            assert saved_cfg3.source_cleanup_include_videos is True
            print("整理命名与清理设置:", saved_cfg3.organizer_rename_by_number,
                  saved_cfg3.source_cleanup_enabled, saved_cfg3.source_cleanup_keywords,
                  saved_cfg3.source_cleanup_include_videos)
        finally:
            app95._on_close()
            store95.close()

        print("GUI_SMOKE_V4_OK")
        return 0
    finally:
        tmp_path = tmp
        try:
            if app.winfo_exists():
                app._on_close()
        except Exception:  # noqa: BLE001
            pass
        shutil.rmtree(tmp_path, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
