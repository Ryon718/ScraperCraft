# 更新日志（CHANGELOG）

## 修复：ThePornDB 外置插件海报方向（2026-12-21）

- **根因**：元数据缓存（TTL 24h）固化了旧插件抓取的竖版 `poster_urls`（`thumb.theporndb.net/.../800x1200`），插件改用横版背景图后仍命中旧缓存；核心引擎的 `image_role_aliases` 又把竖版 poster 复制给 fanart / thumb，导致三张全变竖版。
- **插件**：`dist/providers/theporndb3.py` 补齐 `image_role_rules={"poster":(0.4,4.0,False)}` 与 `image_role_aliases={"fanart":"poster","thumb":"poster"}`，横版背景图可作海报、三图同字节不裁切。
- **缓存（软件本体）**：`_CACHE_VERSION` 2→3 让历史缓存自动失效；新增 `provider_fingerprint()` 把图片策略纳入缓存键，插件选图逻辑变化即自动失效，不再需要手动清缓存。
- **验证**：新增 4 项缓存失效回归测试；全量 553 项单元测试 + GUI 冒烟通过；真实 API 端到端产出横版 1499×944 三图同字节；新 EXE `--self-check` / `--list-providers` 正常。

## 项目更名：ScraperCraft（刮削工坊）（2026-12-20）

- 项目由 MadouEmbyScraper 更名为 **ScraperCraft（刮削工坊）**，定位“私人影视收藏的元数据刮削与整理工坊”（兼容 Emby / Kodi NFO 与图片约定；主打多源插件化刮削）；EXE 改为 `ScraperCraft.exe`（`ScraperCraft.spec`），GitHub 仓库改为 `Ryon718/ScraperCraft`，插件体系称 Multi-Source Provider（沿用 `providers\` 目录与 `BaseProvider` / `register_provider` API）。
- Python 核心包由 `emby_scraper` 更名为 `scrapercraft`；新增 `emby_scraper` 兼容层（`scrapercraft/_compat.py` + `emby_scraper/__init__.py` 导入别名）：旧脚本与既有外置插件（如 `from emby_scraper.providers import BaseProvider`）无需修改，别名与 `scrapercraft` 共享同一模块对象和同一 Provider 注册表；新插件模板/示例统一使用 `from scrapercraft...`。
- 用户数据无需迁移：`config.json`、`configs\`、`data\tasks.db`、`logs\`、`providers\` 仍位于程序目录，路径不变；`.gitignore` 更新为忽略 `dist/ScraperCraft.exe`（整个 `dist\` 已忽略）。

## v1.0.0 定档（2026-12-20）

- 界面与配置：顶部“配置方案”多配置切换（自定义名称、各自独立的目录与数据源等设置，保存在 `configs\`，删除移入 `configs\deleted\` 备份，`config.json` 保持镜像兼容）；批量页“清空列表”（清空前自动备份任务库）；任务列表封面预览与 NFO 预览。
- NFO 编辑：新增“编辑 NFO”入口（任务中心、NFO 预览、补刮窗口、批量页）；整理失败/未匹配视频支持“编辑元数据 / NFO…”，按预设字段（番号、国家、年代、演员、标题、原标题、简介、原简介、标签、发行日期、时长、评分、想看人数、导演、系列、制作商、发行商、封面、背景、预告片 + 锁定 NFO）填空生成 Emby NFO；覆写前 `.bak` 备份，保留 `dateadded` 与非手动 `uniqueid`，不移动视频、不改任务状态。
- 麻豆趣：详情页解析修复（`/video/<slug>/`、WordPress ID 与影片编号区分、标题/演员/发行日期/主图/空 plot 处理）；主图按 Provider 级策略入库，`fanart.jpg` / `thumb.jpg` 与 `poster.jpg` 字节一致（按字节复制、不缩放、不压缩）；Provider 级必填图/别名策略不改全局图片规则；图片下载 Referer 按任务详情页并保证并发安全。
- 扫描与插件：`.strm` 加入视频扩展名；修复源目录=输出目录或源目录位于输出目录内时被自动排除导致“开始扫描没反应”的问题；插件加载失败回滚注册并脱敏 traceback；`main.py --self-check` 自检打包模块。
- 测试：全量 549 项单元测试（含更名兼容层专项）通过，GUI 冒烟 `GUI_SMOKE_V4_OK`。
- 发布：重新打包 `dist\ScraperCraft.exe`（Python 3.13.5，PyInstaller 6.22.3，console=False）；推送至 GitHub 公开仓库 `https://github.com/Ryon718/ScraperCraft`，并以 `v1.0.0` Release 提供 EXE；`.gitignore` 追加忽略整个 `dist\` 与 `tests/integration/last_real_*.json`；开发过程报告/诊断/校准样本归档到项目外，不随仓库分发。

## v1.0.0 后续修订：麻豆趣搜索修复与内置化（2026-12-20）

- 麻豆趣 Provider 搜索修复：补齐浏览器常规 `Accept` / `Accept-Language` 与 Chrome UA，解决站点/Cloudflare 返回 HTTP 520 错误页的问题（根因不是 URL 编码）；搜索页 URL 改用 `urllib.parse.urlencode` 单次编码；REST 返回 429/5xx（含 520）时明确报错且不再继续请求搜索页；支持新版 `article.resource-card.post-<ID>` + `/video/<slug>/` 结果卡片解析，并保留旧版链接回退。
- 麻豆趣内置化：新增 `emby_scraper/providers/madouqu.py`（由外置 `providers/madouqu.py` 迁入，逻辑与修复保留）；`emby_scraper/providers/__init__.py` 显式导入并跳过自动发现重复导入；`MadouEmbyScraper.spec` 显式收集 `emby_scraper.providers.madouqu`；`打包EXE.bat` 删除历史遗留的 `dist\providers\madouqu.py`，不再分发外置副本（`providers\` 仅保留模板与说明供第三方插件使用）。注册表仍禁止外置插件覆盖/重复注册内置 key，遗留的同名外置 `madouqu.py` 不会重复注册。
- 数据源 520/错误语义排查：豆瓣移动端搜索回退不再吞掉 HTTP 403/429/5xx（含 520）与网络错误，改为向上抛出（正常 200 空结果仍返回空列表）；TMDB、Bangumi 走统一 `HttpClient`（520 不在可重试状态列表，明确报 `NetworkError` 而非空结果），保留各自 API 的请求头（`Accept: application/json`、官方 UA/语言参数），不复制麻豆趣浏览器头。
- 测试：新增数据源请求头/403/429/520 语义测试、麻豆趣内置注册与外置同名插件冲突保护测试；全量 508 项单元测试通过。

## v1.0.0 打包修订（2026-12-20）

- `MadouEmbyScraper.spec`：显式声明外置插件运行期可能用到的标准库 `hiddenimports`（`html` / `html.parser` / `html.entities` / `urllib` / `urllib.parse` / `urllib.request` / `urllib.error`）。旧 EXE 归档缺少 `html.parser`，外置插件使用 `from html.parser import HTMLParser` 时会报 `ModuleNotFoundError`（根因是插件运行时才动态导入，PyInstaller 静态分析看不到）。
- `providers/loader.py`：插件加载失败保留完整 traceback（脱敏后保存为 `PluginError.traceback`，`PluginError.detail` 返回摘要+traceback）；已配置文件日志时同步写入 `logs\scraper.log`。GUI 数据源页与 `--list-providers` 显示完整 traceback，可区分缺依赖 / 导入路径错误 / 插件代码异常。
- `main.py` 新增 `--self-check`：在 EXE 内检查 `html` / `html.parser` / `html.entities` / `urllib*` 是否已打包（输出 `OK/MISSING` 与 `frozen` 状态）。
- 重新打包 `dist\MadouEmbyScraper.exe`（22,566,663 字节，sha256 `df8db7ff08d93833e07984c3c4ef2ca2659b82e4dd10fa124f6de18c881ed3a1`）并验证：归档已含 `html.parser`；冻结环境 `--self-check` 全部 OK（`frozen=True`）；外置插件加载成功且无错误；GUI 启动正常；全量 484 项测试通过。

## v1.0.0（2026-12-19）

- 框架定版：不再新增内置数据源，保持“核心引擎 + Provider 接口 + 外部插件（`providers\*.py`）”的可扩展框架。
- 完成 M1→M4 数据库迁移框架：每次迁移前自动备份到 `data\backups\pre_migration_vN_*`，迁移后结构+数据校验，失败整事务回滚；所有迁移均有“实际从备份恢复并比对迁移前快照再迁移”的自动化演练。
- NFO：多 `<uniqueid>`（主源 `default="true"`，其余 `false`，兼容旧单 uniqueid）、`<lockdata>true</lockdata>`、`<dateadded>`、演员 `<order>`、`<set>`；`parse_nfo` / `diff_nfo` / `update_nfo` 保护式增量更新（`merge` 只补缺失、损坏文件不覆盖、拒绝视频扩展名）；整理/导出遇到人工 NFO 不再自动覆盖。
- 图片：严格内容校验（仅 JPEG/PNG/WebP，拒绝 HTML/JSON/SVG/GIF/截断/损坏；按角色宽高比；尺寸/大小/像素上限；透明图合成白底）；`thumb.jpg` 统一 400×225（cover+中心裁剪，不改原图）；`ImageManager` 候选收集/校验缓存/选中/替换/锁定/独立重试/去重/写出。
- 演员资料库：仅精确姓名/已登记别名/精确外部 ID 自动关联，相似姓名不自动合并；人工合并（快照+可撤销）、拆分、外部 ID 冲突提示、头像、目录映射、旧 `actor_aliases` 导入。
- 媒体库：ffprobe 可选探测（失败不影响刮削）、外挂字幕关联（幂等登记）、重复文件只读检测（绝不删除）、同作品多文件/多版本视图、只读增量扫描（缺失仅标记 `missing`）。
- 操作审计与恢复：`batches` / `operation_logs` / `recovery_runs`；`planned → 执行 → done` 写入顺序；启动恢复状态机处理移动中断 5 种状态并保留任何可能为唯一副本的文件；仅超 24 小时且无视频的暂存目录才清理。
- 批次撤销：仅允许已完成的整理批次；逐文件校验视频/资源大小、mtime(±2s)、指纹（可选全量 SHA1）、源路径占用、未登记文件、符号链接；任一项不确定即 blocked（默认整批中止；`--only-ready` 仅撤销全部通过子集）；不存在跳过校验的强制删除。
- 整理预览：`plan_organization` 只读计算目标目录/冲突/建议目录/可用空间/同盘跨盘/NFO 差异；CLI 新增 `--cli organize-preview`。
- 日志与安全：`logs\scraper.log` 按大小轮转（默认 5MB × 7 份）；日志/错误全链路脱敏（Cookie、Authorization、Bearer、api_key、access_token、token、password、secret、X-Emby-Token）；豆瓣请求入口与重定向接入 `safe_url` SSRF 校验。
- 数据库备份/恢复：GUI 设置页“立即备份 / 从备份恢复”（恢复前自动 `pre_restore_*` 备份、仅作用于当前数据库、失败保留原库）；仅清理 `backup_*` / `pre_migration_*` 旧备份且拒绝清理含视频目录。
- 可选 Emby 联动（默认关闭）：仅 HTTP API（`GET /System/Info`、`POST /Library/Refresh`），API Key 仅在 `X-Emby-Token` 请求头，绝不访问 Emby 数据库；失败完全隔离。
- GUI：9 页签（工作台 / 智能刮削 / 演员库 / 任务中心 / 手动搜索 / 数据源中心 / 图片中心 / 媒体库管理 / 设置）；启动恢复摘要；耗时操作后台线程 + 队列回主线程。
- CLI：新增 `organize-preview`；`organize` 启动执行恢复状态机并记录操作审计批次；日志初始化。
- 文档与交付：README / TEST_REPORT / CHANGELOG 更新；`MadouEmbyScraper.spec` 显式列出全部模块；使用 PyInstaller 6.22.3 重建 `dist\MadouEmbyScraper.exe`（22,553,241 字节）并在含中文/空格路径的独立目录验证启动、外部插件加载与旧库自动迁移。
- 测试：全量 483 项单元测试通过（含 155 项基线）；GUI 冒烟通过（`GUI_SMOKE_V4_OK`）；真实数据源（豆瓣 + Bangumi 双源合并）与真实媒体库结构验证通过；TMDB 因未配置 Key 标记 SKIPPED；Emby 真实实例未验证（如实标注）。

## v0.9.5（2026-12-19）

- M4 迁移 `v0.9.5_operations_and_recovery`（batches / operation_logs / recovery_runs + 索引）。
- 操作审计 `OperationJournal`、崩溃恢复状态机、批次撤销、`prune_backups`、`plan_organization`、`organize-preview`。
- 日志轮转/脱敏 `log_utils.py`；豆瓣 `safe_url` 加固；可选 Emby 联动 `integrations/emby.py`。
- GUI 新增图片中心、媒体库管理，设置页数据库备份/恢复与 Emby 配置；页签重命名，保留旧控件/方法兼容。
- 新增 38 项测试（operations 13 / migration_v4 4 / logging_security 10 / emby 7 / v0.9 补充）+ GUI 冒烟扩展；全量 483 项通过。

## v0.9.0（2026-12-19）

- M3 迁移（image_assets / people / person_aliases / person_external_ids / person_merges / work_people / subtitles / media_files 探测列）。
- 图片严格校验（`images.py`）、`ImageManager`、`PeopleManager`、可选 ffprobe（`media_info.py`）、字幕（`subtitles.py`）、重复检测（`duplicates.py`）、增量扫描与后处理（`media_library.py`）。
- NFO 多 uniqueid / parse / diff / 保护式 update；引擎导出/整理保护人工 NFO。
- 新增 46 项测试（images 18 / people 13 / media 14 / nfo 17 / migration_v3 7，含重算）；全量 449 项通过。

## v0.8.0（2026-12-19）

- U3 `ProviderPool` 并行调度（线程池、单源超时/重试、异常隔离、健康状态入库）；
- U4 字段级合并（优先级、并集、冲突标记、每字段来源）；
- U5 可解释匹配评分（55/15/10/10/5/5，默认阈值 90/70/70；缺失字段、证据不足、番号冲突处理；人工确认记忆）；
- U6 TMDB Provider（Key 仅配置/环境变量注入、脱敏、未配置明确失败不发请求）与免 Key 的 Bangumi Provider；
- 豆瓣搜索回退接口与 `image_hosts`；CLI `provider-test` / `--multi` / `--providers` / `--list-providers` 健康状态；GUI 多源设置、优先级、健康检查、候选来源/评分/冲突列；
- M1/M2 迁移框架（自动备份、校验、备份恢复、失败回滚）；新增 P0 安全测试、U1/U2 测试；全量 380 项通过。
- 校准：`scripts/calibrate_matching.py` 与 `tests/calibration/`（真实豆瓣样本 + 评估报告；样本有限，默认阈值下无自动确认，详见 TEST_REPORT）。

## v0.7.0 及更早

- v0.7.0：单实例锁、NFO `lockdata`/`dateadded`/演员 `order`/`set`、源目录已有 NFO 跳过开关、搜索/详情 24h 本地缓存、批量暂停/继续、失败任务筛选分组/网络重试/CSV 导出/复制详情。
- v0.6.0：跨盘分块移动（进度/取消/空间预检/指纹校验）、冲突策略与弹窗、演员别名映射、插件参数表单、`probe` 调试、`thumb.jpg` 横版剧照。
- v0.5.0：数据源插件化（`providers\*.py` 外部插件、模板与使用说明、安全加载与错误隔离）。
- v0.4.0 及以前：核心刮削引擎、SQLite 任务库与断点续刮、批量整理、第一主演目录、失败任务人工补刮、按网址刮削、基础 GUI 与 CLI。
