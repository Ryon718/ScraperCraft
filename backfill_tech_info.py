# -*- coding: utf-8 -*-
"""一次性回填：给已登记影片补采技术信息（分辨率/时长/编码）并写入 NFO。

用法（在项目根目录执行）：
    py -3.13 backfill_tech_info.py --dry-run     # 只看会处理哪些影片，不改任何文件
    py -3.13 backfill_tech_info.py               # 实际回填（只改本机存在的影片）

安全说明：
- 只处理 media_files 中已登记且**本机实际存在**的视频；缺失文件自动跳过；
- 只更新 media_files 的技术字段 + 影片旁 NFO 的 <streamdetails>；
- 不删除、不移动、不改名任何视频；不覆盖 NFO 里已有的 <streamdetails>（除非 --overwrite）。
"""

import argparse
import sqlite3
import sys

from scrapercraft.media_info import find_ffprobe, probe_video, update_media_probe
from scrapercraft.media_library import backfill_tech_info
from scrapercraft.paths import db_path


def main():
    parser = argparse.ArgumentParser(description="回填已登记影片的技术信息到数据库与 NFO")
    parser.add_argument("--dry-run", action="store_true", help="只列出待处理影片，不写入")
    parser.add_argument("--overwrite", action="store_true", help="强制覆盖已有 streamdetails（默认保护）")
    args = parser.parse_args()

    exe = find_ffprobe()
    if not exe:
        print("未找到 ffprobe，请先安装或设置 FFPROBE_PATH。")
        return 1
    print("ffprobe:", exe)
    print("数据库:", db_path())
    print("模式:", "dry-run（不写入）" if args.dry_run else "实际回填")

    conn = sqlite3.connect(str(db_path()))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT file_id, path FROM media_files WHERE status='active' OR status IS NULL"
    ).fetchall()
    import os
    targets = [r for r in rows if r["path"] and os.path.isfile(r["path"])]
    missing = len(rows) - len(targets)
    print("已登记:", len(rows), "| 本机存在:", len(targets), "| 缺失跳过:", missing)

    done = 0
    failed = 0
    for row in targets:
        path = row["path"]
        fid = row["file_id"]
        if args.dry_run:
            print("  [dry-run]", path)
            continue
        result = probe_video(path)
        if not result.ok:
            print("  探测失败:", path, "|", result.reason)
            failed += 1
            continue
        class _Store:
            def execute(self, sql, params):
                conn.execute(sql, params)
        update_media_probe(_Store(), fid, result)
        nfo_out = backfill_tech_info(path, result)
        print("  完成:", os.path.basename(path),
              "| %dx%d" % (result.width, result.height),
              "| %s %.0fs" % (result.video_codec, result.duration),
              "| NFO:", "已写入" if nfo_out.get("updated") else nfo_out.get("reason", "未改"))
        done += 1
    conn.commit()
    conn.close()
    print("完成: 成功 %d, 失败 %d" % (done, failed))
    return 0


if __name__ == "__main__":
    sys.exit(main())
