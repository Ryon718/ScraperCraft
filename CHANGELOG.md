# 更新日志（CHANGELOG）

## v1.1.0（2026-12-26）

ScraperCraft（刮削工坊）v1.1.0 正式发布，汇总自 v1.0.0 以来的增量更新。

### 数据质量与 NFO
- **Genre / Tag / Series 独立规范**：类别与标签分离写入，独立 Tag 优先、无独立 Tag 时由最终 Genre 回退生成，内容相同也分别写入 `<genre>` / `<tag>`；系列写入 `<set><name>/<overview>`，无可信系列不生成空 `<set>`（详见第十三、十四节）。
- **多源字段级仲裁**：标题/日期/时长/片商/发行商各按证据优先级取值，冲突与来源写入 `works.merge_report_json` 并在界面「字段来源与冲突」可查；演员展示名按证据规则解析；缓存版本升级自动失效（v1.1 数据质量整改）。
- **NFO 字段完整性**：基础字段按“有数据才写入”；ThePornDB 补全类别、发行商（`site.network.name`）与导演；`update_nfo` 增量补 `num / studio / publisher`；手动编辑新增「类别」；`<outline>` 仅在独立短简介或手动填写时写入，不再自动复制/截取 plot；保留 `uniqueid / website / lockdata / streamdetails`。
- **Emby 标题统一编号前缀**：JAV 使用番号前缀；欧美按 IMDb → 稳定短作品 ID → SKU → 可读番号（如 `Vixen.26.12.18`）回退，拒绝把 UUID 作为标题前缀；旧 NFO 标题番号一次性批量修复；手动 NFO 保持人工内容。
- **NFO 内容过滤**：设置页可开启「不写入导演」「不写入男演员」（含补充名单），流水线统一过滤并作用于 NFO、目录命名、预览与作品库。
- **ThePornDB 修复**：类别缺失、UUID 标题前缀、简介翻译范围与「简介」字段双向联动并自动纠正历史矛盾配置。

### Poster、水印与翻译
- **Poster 原图优先**：默认保留数据源原海报不裁切；设置页「Poster 裁切与水印」提供自动裁切右边开关；预览页点击封面进入手动裁切编辑器（新增「原图比例」预设并作为竖版海报默认、2:3 / 3:4 / 4:5 / 1:1 / 自由比例、快捷标签与自定义文字水印、分辨率角标），按封面持久化到 `data\poster_crops.json`，干净底图保留可重新生成。
- **水印与来源优化**：三组自定义关键词映射斜角标签（LTX / 破解 / 中字）与右下角分辨率角标；JAVDB `/covers/` 整图降权，DMM / FANZA 等干净原图优先并在多源间补全。
- **本地翻译 API**：支持本地 JAV & Movie Translator API（标题/简介范围联动），译文写入独立字段，失败回退原文不阻塞刮削；离线 NLLB / LLM 引擎保留。

### 整理、清理与字幕
- **整理重命名**：整理时去掉番号前的站点/发布前缀，目标视频命名为 `<番号><水印后缀><扩展名>`（破解 `-U`、中文字幕 `-C`、LTX `-LTX`，顺序 `-U-C-LTX`）；支持日本番号与欧美「厂牌.年.月.日」番号；无可靠番号保留原名。
- **同名字幕随影片移动并同步改名**：视频与必需资源落地校验后移动同名字幕，保留语言后缀。
- **源目录关键词自动清理**：仅整理成功后把匹配关键词的顶层杂项移入程序回收站 `data\auto_deleted\<时间>\`（可恢复、不覆盖），可选「同时清理匹配关键词的视频文件」（默认关闭，始终保护当前影片、字幕、NFO、海报与同批次待整理影片）。
- **任务中心清空失败任务**：「清空失败列表」按钮与右键「清除选中失败任务…」，二次确认并自动备份任务库，只删任务记录不删媒体文件，清除后不再显示在刮削列表与任务中心。

### 界面、性能与稳定性
- **Fluent 风格重构**：设置页分类导航、卡片布局、应用/导航图标、可折叠日志区。
- **窗口尺寸自适应与防裁切**：主窗口按屏幕自适应并居中（1920×1080 下 `1500×940`，最小 `1280×820`）；按网址刮削弹窗按内容计算初始尺寸并支持右侧滚动；长说明自动换行，按钮不再被挤出窗口。
- **消除 CMD 黑框**：`ffprobe` 与源码模式 `pip` 子进程在 Windows 下使用 `CREATE_NO_WINDOW`。
- **流畅度**：事件批处理、日志合并与 3000 行上限、批量时仪表盘/失败列表/演员库刷新节流、封面解码缓存与分辨率探测缓存。

### 验证与发布
- 测试：全量 **931 项**单元测试通过；GUI 冒烟 `GUI_SMOKE_V4_OK`；源码与 EXE `--self-check` 通过（`frozen=True`）。
- 构建：`ScraperCraft.exe`（66,768,934 字节，SHA256 `accf6fefd652e83cb002d97fecbf2ebd19690cdcea5dda76dcff44dac4d35333`，Python 3.13 / PyInstaller，`console=False`）。
- 发布：Git 标签 `v1.1.0`，GitHub Release `v1.1.0` 提供 `ScraperCraft.exe` 与 `SHA256SUMS.txt`。

## 优化：Poster 手动裁切默认按原图比例（2026-12-26）

- **问题**：竖版海报（458×651、379×538 等约 0.70 比例）在手动裁切中默认套用 2:3，左右被裁约 5%。
- **修复**：`PosterCropDialog` 新增「原图比例」预设；无保存记录时竖版海报默认按原图比例并显示整图，宽图/JAVDB DVD 封面仍默认 2:3 取右侧；选择「原图比例」恢复整图；保存记录 `aspect="原图比例"`。
- **测试**：`tests/test_poster_crop_gui.py` 新增竖版整图默认与比例切换测试；全量 931 项通过、`GUI_SMOKE_V4_OK`。

## 优化：窗口尺寸自适应与内容防裁切（2026-12-26）

- **主窗口**：初始尺寸按屏幕自适应并居中（1920×1080 下 `1500×940`），最小尺寸调整为 `1280×820`，窗口化缩小后按钮/表格不再被裁切。
- **按网址刮削弹窗**：初始尺寸按内容计算（`1064×900`），修复原先固定 `1000×700` 时右侧操作按钮与提示不可见；右侧信息区支持垂直滚动，按钮行拆分为两行，说明文字随宽度换行。
- **数据源中心 / 演员库**：长说明文字单独成行并按宽度换行，「检查数据源连接」按钮不再被挤出窗口。
- **测试**：新增 `tests/test_window_layout.py` 7 项；全量 930 项通过、`GUI_SMOKE_V4_OK`。

## 修复：整理重命名支持欧美「厂牌.日期」番号（2026-12-26）

- **问题**：ThePornDB 欧美影片（如 `Vixen.26.10.14`）整理后未去掉广告前缀与 `-C` 后缀，仍保留原文件名；设置「整理时按番号重命名视频」实际已开启。
- **修复**：`scrapercraft/organizer.py` 的 `clean_output_number()` 接受 `厂牌.年.月.日` 形式（保留大小写，拒绝域名/普通年份/非法月日）；`output_base_number()` 在元数据番号与 JAV 番号回退之后，从原文件名提取欧美「厂牌.日期」番号；整理时视频与同名字幕按现有水印标签规则重命名（`489155.com@[中文字幕]Vixen.26.10.14.Kloe.Love-C.mp4` → `Vixen.26.10.14-C.mp4`）。
- **测试**：`tests/test_rename_and_cleanup.py` 新增 3 项（欧美番号纯函数、非法/域名拒绝、整理端到端含字幕）；全量 923 项通过。

## 修复：欧美影片 `<title>` 缺少可读番号前缀（2026-12-25）

- **问题**：拒绝 ThePornDB UUID 作为标题编号后，无 IMDb / 稳定短 ID / SKU 的欧美影片 `<title>` 缺少番号。
- **修复**：`scrapercraft/title_prefix.py` 的 `resolve_western_code()` 在 IMDb → 稳定短作品 ID → SKU 之后，回退使用 `Metadata.number` 的可读番号（`Vixen.26.12.18`、`AnalIntroductions.26.10.26` 等，含站点+日期派生番号，保留原始大小写）；标准 UUID 仍不作前缀且保留在 `<uniqueid>`；已有相同前缀不重复；`<sorttitle>` 使用番号。
- **测试**：更新 `tests/test_title_number_prefix.py`（UUID 改用 number、日期派生番号保留大小写、前缀去重）与 `tests/test_nfo_field_completeness.py`（真实 ThePornDB 样本标题带番号）；真实样本 Marica / Lula 重建 NFO 标题分别为 `AnalIntroductions.26.10.26 Marica Chanelle 希望她的双手按摩总是以 DP 三人行收场`、`Vixen.26.12.18 可爱紧致小穴试镜`。

## 完善：NFO 元数据字段完整性检查与补全（2026-12-25）

- **基础字段核对**：`title / originaltitle / sorttitle / num / year / premiered / releasedate / plot / outline / runtime / country / studio / publisher / director / actor` 均按“有数据才写入”输出；`rating` 既有映射保持。`tagline / criticrating / mpaa / producer` 当前数据模型、Provider 与 NFO 模块均无对应字段，本次仅报告缺口与最小方案，不强行新增架构。
- **ThePornDB 发行商 / 导演**：`providers/theporndb.py` 与 `dist/providers/theporndb.py` 从嵌套 `site.network.name` 读取 `publisher`（`raw.publisher` 优先、顶层 `network` 兼容）；从 `raw.directors` 映射 `directors`（无字段保持为空）。数据源无 tags/categories 时不编造类别/标签；`raw.movies` 不自动当作 Series。
- **outline 收紧**：`scrapercraft/nfo.py` 只有独立 `extra["outline"]` 才写 `<outline>`（位于 `<plot>` 前），翻译模式不再自动把原文简介复制到 outline，也不从 plot 截取；`<plot>` 始终完整保留，不截断。
- **NFO 增量补字段**：`update_nfo(mode="merge")` 补充缺失的 `num / studio / publisher`（已有非空内容继续保护）。
- **手动编辑**：`ManualNfoDialog` 增加「类别（genres）」字段并预填/保存；未提供 genres 键的旧调用保留原类别；原简介标注仅手动填写才写入。
- **测试与证据**：新增 `tests/test_nfo_field_completeness.py` 11 项；更新 `test_manual_nfo.py`、`test_theporndb_plugin.py`、`test_local_translator_api.py`、`test_title_number_prefix.py`；全量 912 项通过、`GUI_SMOKE_V4_OK`、`--self-check` 通过；真实 ThePornDB 样本前后对比见交付报告与工作区 `nfo_completeness_evidence/`。

## 修复：ThePornDB 类别缺失、UUID 标题前缀与简介翻译范围联动（2026-12-25）

- **ThePornDB 类别字段**：`providers/theporndb.py` 与 `dist/providers/theporndb.py` 新增 `genres` 解析：优先 `categories` / `genres`，缺失时以 `tags` 兜底；NFO `<genre>` 与作品库 `genres_json` 不再为空（`tags` 保持原样）。
- **UUID 不再作为标题编号前缀**：`scrapercraft/title_prefix.py` 的 `_valid_tpdb_id()` 拒绝标准 UUID（8-4-4-4-12 十六进制内部主键）；ThePornDB 无 IMDb / SKU 时标题不再出现 `eb33a879-…` 前缀，`<uniqueid>` 仍保留数据源 UUID，有 IMDb 时仍优先 `tt…`。
- **翻译范围与简介字段联动 / 自愈**：`scrapercraft/gui.py` 中翻译字段「简介」复选框与「翻译范围（API）」下拉双向联动（勾简介 ↔ 标题和简介；取消 ↔ 仅翻译标题）；加载配置（启动 / 切换配置方案）时若 `scope=title` 且字段包含 `plot`（历史矛盾配置，如当前「欧美」方案）自动对齐为 `title_overview`，并在保存/开始刮削时写回配置，解决 ThePornDB 刮削简介未翻译（JAV 方案原本即 `title_overview` 所以正常）；设置页说明文案补充联动说明。
- **测试**：`tests/test_theporndb_plugin.py` 增加类别断言与新测试；`tests/test_title_number_prefix.py` 增加 UUID 拒绝测试；新增 `tests/test_translation_scope_ui.py`（4 项）；全量 899 项测试、GUI 冒烟与 `--self-check` 均通过。

## 新增：任务中心清空失败任务（2026-12-25）

- **任务库**：`TaskStore.clear_failures(task_ids=None)` 删除 `tasks` 表中 `failed / unmatched / confirm` 记录（`task_ids=None` 清全部；传 id 只删其中仍处于失败状态的选中任务，成功 / 跳过 / 待处理不受影响）；仅删任务记录，不删媒体文件或其它表数据。
- **任务中心**：新增「清空失败列表」按钮与右键菜单「清除选中失败任务…」；二次确认 + 自动备份任务数据库（`backup_now("clear_failures")`）后删除记录，并刷新任务中心、批量刮削任务列表、工作台统计与演员库；被清除的当前选中任务会重置右侧详情与封面预览；运行中禁止清除；清空计数取全量失败统计，不受 500 条列表显示上限影响。
- **展示**：清除后对应影片不再显示在任务中心与批量刮削任务列表；失败影片源文件仍保留在原位置；日后重新扫描源目录会重新建立任务并再次尝试刮削。
- **测试**：`tests/test_profiles.py` 新增 2 项，新增 `tests/test_failures_clear_gui.py` 5 项，`tests/gui_smoke.py` 增加按钮与右键菜单断言；全量 888 项通过、`GUI_SMOKE_V4_OK`、`--self-check` 通过。

## 优化：消除整理时闪现的 CMD 黑框与界面流畅度（2026-12-25）

- **消除黑框**：`media_info.hidden_process_kwargs()` 在 Windows 下为 `ffprobe` 子进程加 `CREATE_NO_WINDOW`（`probe_video` 默认生效，捕获输出与超时逻辑不变）；`bootstrap.py` 源码模式 pip 安装同样隐藏窗口。整理时分辨率水印探测、整理成功后媒体库 ffprobe 登记、手动裁切弹窗分辨率角标查询不再弹出控制台黑窗。
- **事件批处理与刷新节流**：`gui._poll` 批量消费队列后统一 `_flush_pending_ui()`：日志合并一次插入 + 一次滚动并限制 3000 行；仪表盘每轮最多刷新一次、批量运行中 `store.stats()` 最多每 0.5s 查询一次；任务终态的失败列表 / 演员列表刷新在批量运行中最多每 1.0s 重建一次（批次结束 `refresh_all()` 强制全量刷新）；直接调用事件处理方法时仍保持同步刷新语义。
- **封面与分辨率缓存**：本地封面解码按 `(路径, mtime, 大小)` 缓存（≤6 张、≤4MP，原图尺寸不变，手动裁切底图不受影响）；`_poster_watermark_resolution_text` 结果内存缓存（≤64 条），避免重复启动 ffprobe。
- **测试**：新增 `tests/test_ui_smoothness.py` 8 项；`tests/test_v09_media.py` 新增 ffprobe `CREATE_NO_WINDOW` 断言；全量 881 项通过、`GUI_SMOKE_V4_OK`、`--self-check` 通过。

## 新增：源目录清理支持同时清理匹配关键词的视频文件（2026-12-25）

- **配置**：`library.source_cleanup_include_videos`（默认 `False`，旧配置缺字段保持关闭）；设置页「整理命名与源目录清理」新增子选项「同时清理匹配关键词的视频文件（默认关闭）」。
- **清理范围**：`source_cleanup.is_protected_file(path, include_videos=...)` 与 `find_matching_files(..., include_videos=...)` 支持放开视频保护：开启后只有文件名命中清理关键词的视频才进入清理候选；字幕、`.nfo`、`poster.jpg / fanart.jpg / thumb.jpg` 始终跳过；未开启时行为与旧版完全一致（视频一律跳过）。
- **安全保护**：当前整理影片、其目标路径与同名字幕始终排除；`organize_video` 新增可选参数 `protected_paths`；`pipeline.process_batch` / `process_task_ids` 通过上下文将同批次其他待整理源视频路径传入清理排除列表，避免前一部影片成功后把后一部命中关键词（如站点前缀）的影片误移入回收站；关键词匹配路径比较改为 Windows 大小写不敏感。
- **日志**：清理候选包含视频时额外输出“其中视频文件 N 个（当前影片与同批次待整理影片已保护）”；清理仍为移入程序回收站可恢复，清理异常不影响整理结果。
- **测试**：`tests/test_rename_and_cleanup.py` 新增 6 项（视频保护开关、include_videos 匹配与排除、开启后仅清理命中关键词的视频且保护字幕/NFO/海报、默认关闭保留匹配视频、同批待整理影片保护、批量流水线端到端保护 + 配置序列化断言）；`tests/gui_smoke.py` 增加该开关默认关闭与保存断言。

## 新增：整理按番号 + 水印后缀重命名，及源目录关键词自动清理（2026-12-25）

- **整理重命名**：`organizer.output_video_name()` 在整理时去掉番号前的前缀（如 `www.98***.com@`），按 `<番号><水印后缀><原扩展名>` 命名目标视频；番号优先 `Metadata.number`，缺失时从原文件名识别，无可靠番号或非标准编号保留原名。水印后缀映射新增 `poster_watermarks.filename_suffix()`：破解 `-U`、中文字幕 `-C`、LTX `-LTX`，多个按 `-U-C-LTX` 拼接。开关 `library.organizer_rename_by_number` 默认开启。
- **同名字幕同步改名**：`organizer.subtitle_target_name()` 把随影片移动的字幕改为新视频主名并保留语言后缀；`OrganizeOutcome` 字幕路径仍写入 `subtitles` / `written`。
- **源目录关键词清理**：新增 `scrapercraft/source_cleanup.py`；设置页新增「整理命名与源目录清理」板块（`library.source_cleanup_enabled` 默认关闭、`source_cleanup_keywords`）。仅整理成功且校验通过后扫描源目录顶层文件，跳过视频/字幕/NFO/poster/fanart/thumb 与当前影片，将匹配关键词的杂项移入程序回收站 `data\auto_deleted\<时间戳>\`（可恢复、同名追加序号不覆盖）；失败/跳过/取消不清理；结果记录 `OrganizeOutcome.cleaned_files`；清理异常不影响整理。CLI `organize` 透传 `cfg.library`。
- **测试**：新增 `tests/test_rename_and_cleanup.py`（14 项）；更新 `tests/test_organizer_subtitles.py`、`tests/test_v08_pipeline_multi.py`、`tests/test_madouqu_provider.py` 与 `tests/gui_smoke.py` 适配新命名规则；`main.py --self-check` 与 `ScraperCraft.spec` 加入 `scrapercraft.source_cleanup`；配置文件补充新字段；README 第二、十三、二十节更新。

## 修复：整理时携带同名字幕（2026-12-25）

- **问题**：源目录中与影片同主名的外挂字幕（`.srt` / `.ass` / `.ssa` / `.vtt` / `.sub` / `.idx`，含 `.zh` / `.chs` / `.en` 等语言后缀）在整理移动视频时被留在源目录，目标目录缺少字幕。
- **改动**：`scrapercraft/organizer.py` 的 `organize_video` 在源视频可读后调用 `subtitles.find_sidecar_subtitles()` 记录同名字幕；等视频与必需资源全部落地并通过完整性校验后，将字幕按原文件名移动到目标影片目录（与目标视频同主名），日志输出“发现同名字幕 N 个 / 已随影片移动同名字幕”。`OrganizeOutcome` 新增 `subtitles` 字段，字幕路径同步写入 `written`；单个字幕失败只记日志并保留源字幕，不影响影片整理成功；视频移动失败/回滚时不触碰源字幕。仅按同主名匹配（`ABC-123.srt`、`ABC-123.zh.ass`），不会误移 `Other.srt`、`ABC-1235.srt` 等文件。
- **测试**：新增 `tests/test_organizer_subtitles.py`（3 项：同名/语言后缀字幕随影片移动并保持匹配、视频移动失败保留源字幕、单个字幕移动失败容错）。

## 优化：JAVDB 水印封面不作为优先 Poster（2026-12-25）

- **问题**：JAVDB 详情页 `covers/*.jpg` 是 800×538 的整张 DVD 封面（封底 + 书脊 + 正面），部分叠有 `javdb.com` 站名水印；新版 Poster 放宽比例校验后，这类封面可能在 JAVDB 排第一或仅 JAVDB 有结果的场景下直接成为 `poster.jpg`。
- **新增模块**：`scrapercraft/poster_sources.py`：`is_watermarked_cover()` 识别 JAVDB `/covers/` 封面、`order_poster_candidates()` 保序去重并把水印封面排到最后、`supplement_clean_poster()` 仅在候选只有水印封面/为空时用同一番号从已启用的 JavBus / FANZA / JAVLibrary 补充官方无水印竖版海报（番号核验、失败静默跳过）。
- **接入**：`scrapercraft/providers/merger.py` 的 `poster_urls` 并集排序；`scrapercraft/engine.py` 的 `_fetch_poster_source` 取图顺序与 JAVDB 兜底来源提示；`scrapercraft/pipeline.py` 的 `scrape_subject` 统一补充入口；`poster_crop_dialog.py` 支持传入底图来源 URL，对 JAVDB 封面显示提示（默认裁切框已取右侧正面）；`main.py --self-check` 与 `ScraperCraft.spec` 纳入新模块。
- **测试**：新增 `tests/test_poster_sources.py`（11 项：识别、排序、合并、引擎选图、补充与异常跳过）；`tests/gui_smoke.py` 裁切弹窗传入 JAVDB 来源 URL 覆盖提示渲染路径。

## 新增：NFO 内容过滤（不写入导演 / 男演员）（2026-12-25）

- **设置项**：`LibrarySettings` 新增 `nfo_filter_directors` / `nfo_filter_male_actors`（默认均关闭）与 `nfo_filter_male_names`（补充男演员名单）；旧配置缺字段时默认关闭。设置页新增「NFO 内容过滤」板块：不写入导演、不写入男演员、补充男演员名单。
- **过滤模块**：新增 `scrapercraft/nfo_filters.py`，统一解析设置并从 `Metadata.extra`（`male_actors` / `actor_genders` / `performers`）与补充名单识别男性演员；返回过滤副本与移除报告，不改传入元数据；关闭时原样返回。男演员只依据可靠性别证据判断，无证据保守保留。
- **全链路生效**：`pipeline.py` 所有入口（`process_video` / `scrape_subject` / `scrape_candidate` / `scrape_url` / `retry_task` / `process_batch` / `process_task_ids`）透传 `nfo_filter` 并在合并/覆盖后统一过滤；`organizer.py`、`engine.py`（`write_assets` / `write_library_assets`）、`nfo.py`（`write_manual_nfo`）与 `cli.py` 同步支持；目录命名、NFO、预览、手动编辑、作品库使用同一份过滤结果。
- **数据源性别证据**：ThePornDB 插件把全部演员性别写入 `extra["actor_genders"]` / `extra["male_actors"]`（仍只保留女演员、`directors=[]`）；JavDB 记录 `男優` 行与 `actor-male` 链接并从演员列表排除明确男性；JavBus 解析女优/男优头像路径与「男優」标签写入 `extra`。根 `providers/` 同步更新。
- **GUI 接入**：智能刮削 / 任务中心 / 失败任务补刮 / 手动编辑 NFO 均快照并传递过滤设置；预览信息与 NFO 预览按过滤后元数据展示并提示“NFO 过滤：已开启”；设置页新增变量读写与配置持久化。
- **测试与打包**：新增 `tests/test_nfo_filters.py`（15 项），扩展 `tests/gui_smoke.py`（配置保存与 `current_nfo_filter` 校验）；`main.py --self-check` 与 `ScraperCraft.spec` 纳入 `nfo_filters`。

## 新增：手动裁切弹窗自定义水印（2026-12-25）

- **弹窗选项**：预览页点击封面进入的「手动选择 Poster 裁切区域」窗口新增「自定义水印」区域：任意自定义文字（逗号 / 分号 / 换行分隔，最多 3 组、每组 12 字，左上角青绿 / 橙 / 紫横向半透明胶囊标签，长文本自动缩小字号、不遮挡画面主体）、中文字幕 / 破解 / LTX 快捷标签、右下角分辨率角标复选框，并提供“清空水印”按钮；打开时预填当前设置页或已保存的水印状态。
- **按封面持久化**：`poster_crops.py` 的 `save_manual_crop` / `get_manual_crop` 增加 `watermark` 字段并与裁切框一起保存在 `data/poster_crops.json`；只更新裁切框时保留已有水印，旧记录无 `watermark` 时沿用设置页规则。
- **链路生效**：`images.py` 的 `apply_poster_watermark` / `save_poster_with_watermark` 支持 `custom_text`；`engine.py` 透传 `watermark_custom_text`；`organizer.py` 在正式整理时应用已保存弹窗水印（覆盖设置页关键词与分辨率开关）；GUI 两个预览入口保存后立即生成带水印的最终 Poster，且“恢复原图”会一并清除自定义水印。
- **兼容与测试**：`PosterCropDialog` 的保存回调兼容旧两参数调用；新增 `tests/test_poster_crop_dialog_watermark.py`（9 项），扩展 `tests/gui_smoke.py`；全量测试与 `GUI_SMOKE_V4_OK` 通过。

## 新增：Poster 自定义关键词水印与右下角分辨率水印（2026-12-25）

- **设置合并**：设置页新增「Poster 裁切与水印」板块，把原“自动裁切右边”开关与水印配置放在一起，不影响原有设置项与配置兼容。
- **自定义关键词水印**：三组可编辑关键词（LTX / 破解 / 中字，逗号 / 分号 / 换行分隔，NFKC + 大小写不敏感），命中文件名则在海报右上角绘制对应斜角标签（LTX 紫 / 破解 红 / 中文字幕 蓝，固定顺序「中文字幕 + 破解 + LTX」）；与现有文件名标记、同名字幕检测**叠加兼容**，留空则该组不新增标签。配置：`library.poster_watermark_ltx_keywords`、`poster_watermark_crack_keywords`、`poster_watermark_subtitle_keywords`。
- **右下角分辨率水印**：`library.poster_watermark_resolution`（默认关闭）开启后，整理写入前用可选 `ffprobe` 读取影片宽高，右下角绘制深色半透明简短规格角标（8K / 4K / 1080P / 720P / 480P）；探测失败或缺失不阻塞整理。手工裁切回写优先复用 `media_files` 已登记宽高。
- **链路打通**：新增 `scrapercraft/poster_watermarks.py`；`images.py` 支持三标签与分辨率角标；`engine.py` 透传 `watermark_resolution`；`organizer.py` 合并关键词标签、探测分辨率并应用已保存手工裁切区域；`pipeline.py` / `gui.py` 透传 `library` 设置；`ScraperCraft.spec` 与 `--self-check` 纳入新模块。fanart / thumb / NFO 与干净底图规则不变。
- **测试**：新增 `tests/test_poster_watermarks.py`（10 项），扩展 `tests/gui_smoke.py`；全量 814 项测试通过、`GUI_SMOKE_V4_OK`、`--self-check` 通过。

## 新增：Poster 原图、自动裁切右边与预览页手动选区裁切（2026-12-25）

- **默认行为**：Poster 优先取数据源提供的海报原图（`poster_urls`），无竖版海报时取数据源主图/大图（如 JavBus `bigImage`）原图；不主动改变图片比例、不自动裁切。仍按真实格式/尺寸/像素上限严格校验，不伪造低分辨率海报。
- **自动裁切右边开关**：设置页“资料库与扫描路径”新增“自动裁切右边”（`library.poster_auto_crop_right`，默认关闭；旧字段 `poster_crop_from_fanart` 保留为兼容别名，不继承历史开启值）。开启后仅当原图比 2:3 更宽时从右侧裁出 2:3；已是竖版或裁切后短边不足 150 像素时保留原图。`fanart.jpg` 始终基于未裁切原图，不受裁切影响。
- **预览页手动裁切**：智能刮削 / 任务中心 / 失败任务补刮窗口的封面预览区支持点击打开原图编辑器（`scrapercraft/poster_crop_dialog.py`）：拖动裁切框（移动、八方向缩放、框外重拉）、选择比例（2:3 / 3:4 / 4:5 / 1:1 / 自由）、保存并生成最终 Poster 或恢复原图。手工裁切区域按原图 URL 持久化到 `data/poster_crops.json`（`scrapercraft/poster_crops.py`），优先级高于自动裁切开关；已整理影片保存时旧 `poster.jpg` 先备份到 `data/cache/poster_backups/`，干净底图保留为最初原图，属性水印按最终海报重绘不叠加。
- **引擎与兼容**：`engine.write_library_assets` / `write_assets` 统一走 `_fetch_poster_source` + `_resolve_final_poster`，保留 `crop_poster_from_fanart` 参数名兼容既有调用链；`config.json` 改为默认关闭自动裁切；`ScraperCraft.spec` 与 `--self-check` 纳入新模块。
- **测试**：新增 `tests/test_poster_crop_redesign.py`、`tests/test_poster_crop_gui.py`，更新旧裁切测试及水印/安全白名单测试；全量 804 项测试通过，`GUI_SMOKE_V4_OK`，`--self-check` 通过。

## 新增：Emby 标题统一编号前缀（日本 JAV + 欧美成人影片）（2026-12-25）

- **规则**：自动生成 NFO 时 `<title>` = `可靠编号 + 空格 + 中文标题`（中文缺失回退原标题，标题与译文均空时仅编号）；`<originaltitle>` 原样保留原始标题；`<sorttitle>` 存在可靠编号时直接使用编号；`<plot>/<outline>`、图片文件名与内容、`<num>`、`<uniqueid>`（provider IDs）不受影响。此前自动模式“剥离标题开头番号前缀”的规则被本规则替代（手动编辑 NFO 仍保持原样）。
- **新增模块 `scrapercraft/title_prefix.py`**：
  - 日本 JAV：校验 `Metadata.number` 标准番号（`SNOS-469 / IPX-123 / SSIS-001 / ABP-123 / FC2-PPV-1234567 / T28-123 / 200GANA-1234`，要求显式连字符或 FC2 形态；非标准/年份/纯数字不采用；麻豆趣与豆瓣等普通影视不套用）。
  - 欧美成人影片（ThePornDB 等）：① IMDb ID（`tt\d{7,10}`，任意数据源/extra 提供均可）→ ② ThePornDB/主数据源稳定作品 ID → ③ 经校验的显式作品编号（如 `sku`，排除自动拼出的 `厂牌.日期` 与无效/纯数字 ID）；不读取演员/片商/站点 ID、任务 ID，不拼接混用多源 ID。
  - 去重：标题/中文标题已带同一编号前缀（含大小写、前导零、重复多次）不重复添加；无可靠编号保留原标题、不生成虚假编号；LLM 不参与编号生成；不生成尾随空格。
- **ThePornDB 外置插件 `dist/providers/theporndb.py`**：`external_ids` 输出自身作品 ID（`theporndb_ext`）+ 响应中有效 IMDb ID（兼容 `imdb_id / imdb / imdbid / external_ids` 等字段，仅有效 `tt` 编号）；`<uniqueid>` 原样保留全部 provider IDs，多源合并由 merger 并集保留。
- **NFO 集成**：`nfo.build_nfo()` 改为调用 `compose_emby_titles()`；`Metadata.title/original_title/overview/plot`、整理目录命名、翻译链路与 provider 采集逻辑未改动。
- **测试**：新增 `tests/test_title_number_prefix.py` 19 项（JAV 有番号/无番号/已有前缀/前导零/中文缺失/原始标题年份数字/标准号形态；欧美 IMDb/仅 ThePornDB ID/多源 ID/已有前缀/中文缺失/无可靠 ID/SKU/年份数字/overview 不变；手动 NFO）；`tests/test_theporndb_plugin.py` 增加 2 项；同步更新 2 个旧测试模块中与新规则冲突的标题断言。全量 **789** 项测试通过，`GUI_SMOKE_V4_OK`。
- **文档**：README 新增第十七节并修正旧“不改 NFO 展示标题”表述。

## 新增：接入本地 JAV & Movie Translator 翻译 API（2026-12-25）

- **接入对象**：`http://192.168.3.101:8088`（`POST /translate/metadata`、`POST /translate/batch`、`POST/GET /glossary`、`GET /health`），鉴权 `X-API-Key`；Key 仅持久化到被 `.gitignore` 忽略的本机 `config.json / dist/config.json`，源码、测试、日志、报告与 EXE 内均无 Key。分析报告与交付报告位于工作区。
- **新增模块**：`scrapercraft/local_translator_api.py`，实现 API 客户端、字幕式字段解析（`title_original/title_cn/overview_original/overview_cn/actors/studio/status/title_status/overview_status/error`）、媒体类型判定（`jav`/`western`）、演员保护词组集合、术语表 `keep_original` 同步、SQLite 本地缓存、强制重译（batch `force=true` 轮询）、本地/内网地址禁用系统代理（`trust_env=False`）与错误脱敏。
- **元数据与 NFO**：`Metadata` 新增 `title_cn / overview_cn / actor_protect_terms`；原始 `title/original_title/plot/actors/studio/number` 永不覆盖。NFO 中 `<title>/<plot>` 放中文展示，`<originaltitle>` 放原文标题，`<outline>`（`<plot>` 之前）完整保留原始简介；演员、番号、片商、图片、日期不变。自动模式标题仍剥离番号前缀。
- **配置 / GUI**：`TranslationSettings` 新增 `engine="api"`、`api_url`（默认上述地址）、`api_key`、`source_language`、`translate_jav`、`translate_western`、`scope`、`force_retranslate`、`timeout`（默认 120s）；设置页新增本地翻译 API 引擎与全部控件、验证按钮；`config.json` 保存后重启保留。
- **演员别名保护**：`actor_aliases_from_store()` 从演员资料库 `people / person_aliases` 提取同组别名并入配置别名（不写死姓名），仅用于翻译保护，不改变整理命名与归并规则；别名简称写入服务端术语表 `keep_original=true`。
- **真实 API 联调**（`tools/real_translator_api_check.py`，产物在工作区 `translator_api_evidence/`）：**18/18 项通过**——SNOS-469 日文标题/简介、英文欧美样本（Brazzers/Ava Addams）标题/简介、演员/番号/片商保护与术语表 keep_original、API 不可用（127.0.0.1:9）2.06s 回退原文、开关关闭 0 次请求、已有译文 0 次请求、本地缓存命中 0 次联网、强制重译走 `/translate/batch` 覆盖旧缓存、NFO 双语言输出、真实流水线全链路（整理为 `みなみ羽琉\SNOS-469 みなみ羽琉\movie.nfo`）。服务模型 `PLaMo 3 Translate 8B GGUF Q4_K_M`，单次约 1.4s。
- **测试与打包**：新增 `tests/test_local_translator_api.py` 35 项；全量 **768** 项测试通过，`GUI_SMOKE_V4_OK`。`main.py --self-check` 增加 `translator/local_translator_api` 导入检查；`ScraperCraft.spec` 已加入隐藏导入。新 EXE：66,662,857 字节，SHA256 `f8ef93e426c2e579a3515a25dd2b6490b38976fa68e8cec42ff26675a9649036`，`--self-check` 退出码 0（translator / local_translator_api OK，frozen=True）；旧版备份 `dist\ScraperCraft.exe.bak_before_local_translator_api`。

## 变更：整理输出影片目录改为「番号 演员名」命名（2026-12-24）

- **需求**：整理输出目录原本以片名（`<title>`）命名，改为 `番号 演员名`（只取第一主演，命中演员别名映射时使用标准名）。
- **实现**：`organizer.movie_folder_name()` 优先返回 `"<番号> <演员名>"`（演员为空时仅番号）；无番号时回退影片标题，再回退原文件名；继续做 Windows 非法字符清理与 80 字符截断。`plan_organization()` / `organize_video()` / `pipeline.process_video()` 统一传入 `actor_aliases`，预览、自动整理、补刮、按网址刮削与多源流程保持一致。目标目录冲突时的新目录建议同步变为 `番号 演员名 (2)`。
- **范围**：只影响之后新整理的影片，已整理好的旧目录不会自动重命名；目录层级仍为 `<输出目录>/<第一主演>/<番号 演员名>/`。
- **文案同步**：GUI 冲突弹窗说明与设置页目录结构说明、`organizer.py` 模块注释、README 目录结构与命名规则表全部更新。
- **测试**：更新 2 项旧断言（`test_madouqu_provider` 期望 `tx6085 情深叉喔`、`test_v08_pipeline_multi` 期望 `T-100 演员甲`），新增 `test_organize_uses_number_actor_folder_with_alias`；全量 **733** 项测试通过，`GUI_SMOKE_V4_OK`。
- **交付**：正式 EXE 66,631,446 字节，SHA256 `7174dc32a4b45c442cf671b22fc5de06be7b593652ffb406c4525f2a95e1ae23`，`--self-check` 退出码 0；旧版备份 `dist\ScraperCraft.exe.bak_before_folder_naming`。

## 修复：本地 Ollama 请求被系统代理转发导致 HTTP 502（2026-12-24）

- **根因**：用户级环境变量 `HTTP_PROXY / HTTPS_PROXY = http://192.168.3.2:7890` 且 `NO_PROXY` 为空；requests 将发往 `127.0.0.1:11434` 的本地 Ollama 请求也交给代理，代理返回 502。在源码运行环境因 `NO_PROXY=127.0.0.1` 未暴露，桌面启动的 EXE 会复现。
- **修复**：`translator.py` 新增 `_is_local_endpoint()`（localhost / 127.0.0.1 / 私有 IP）；`LlmEngine` 对本机或内网 LLM 地址设置 `session.trust_env = False` 强制直连，云端公网接口仍保持读取系统代理。Ollama `think:false` 逻辑不变。
- **验证**：用相同坏代理环境变量复现原 502，修复后同环境成功返回译文（9.8 秒）；新增 1 项测试；全量 **726** 项测试通过，`GUI_SMOKE_V4_OK`。
- **交付**：正式 EXE 66,427,712 字节，SHA256 `16465dbfc58aa26882734c293441beb5df456fb89c65c92c99f9ae3555654664`，旧版备份 `dist\ScraperCraft.exe.bak_before_proxy_bypass`；`dist\config.json` 翻译配置已是 `llm / http://127.0.0.1:11434/v1 / qwen3:8b`。

## 迁移：翻译引擎切换为本地 Ollama `qwen3:8b`（2026-12-24）

- **环境**：安装 Ollama 0.40.25 到本机，拉取 `qwen3:8b`（约 5.2 GB）；`dist\config.json` 翻译引擎已切为 `llm`，接口 `http://127.0.0.1:11434/v1`，模型 `qwen3:8b`，提示词使用新版默认 JSON 提示词。
- **代码**：`translator.LlmEngine` 对 Ollama 端点（端口 11434 或主机名含 ollama）自动附加 `"think": false`，避免 Qwen3 默认思考模式拖慢速度；对其它 OpenAI 兼容服务不发送该字段。
- **实测**（真实 BHG-059 多源合并 → 翻译 → NFO，控制台流程 29.4 秒）：标题「逆向美容院沉迷、不擅长的巨乳O杯妻子 城ヶ崎百瀬」、简介完整成句并保留原有 12 行换行；明显比 NLLB-600M 自然。`qwen3:8b` 仍偶有直译语序（如「逆向美容院沉迷」），追加口语化提示词测试反而更差，未采用。
- **验证**：`tests/test_translator.py` 增至 15 项（新增 Ollama `think:false` 与非 Ollama 不带该字段）；全量 **725** 项测试通过，`GUI_SMOKE_V4_OK`。
- **交付**：正式 EXE 66,426,657 字节，SHA256 `5a66912658ffd175aeda5cfa7c813fa599e8bf5e597f63a4934432862622bb2b`，旧版备份 `dist\ScraperCraft.exe.bak_before_ollama`。

## 优化：翻译提示词与超时 + 离线 NLLB 分句与解码（2026-12-24）

- **默认提示词**：改为要求自然通顺、保留段落、专有名词不硬译，并明确「只输出键名一致的 JSON 对象」；旧配置中若保存的是旧默认提示词（含硬编码「中文」版本），加载时自动迁移为新默认，用户自定义提示词保持不变。
- **提示词渲染**：`.format()` 改为 `{lang}` / `{content}` 字符串替换，提示词内可直接写 JSON 示例花括号而不报错。
- **LLM 超时**：`LLM_TIMEOUT_SECONDS = 180`（原 60 秒），本地 CPU/长简介不易超时。
- **离线 NLLB 优化**：`LocalNllbEngine.translate()` 改为按行保留段落 → 按句切分（`。！？!?…`，含括号闭合；超长句按逗号顿号切分，仍超长再硬切）→ 批量翻译 → 按目标语言拼接；解码参数 `beam_size=4`、`no_repeat_ngram_size=3`；本地引擎缓存键版本升为 `local-v2`，旧缓存译文不再复用。
- **验证**：`tests/test_translator.py` 新增 3 项（提示词迁移、LLM 花括号与超时、NLLB 分句与批量参数）；全量 **724** 项测试通过，`GUI_SMOKE_V4_OK`；本机模型实测多句简介 1.62 秒译完。
- **交付**：正式 EXE 66,427,143 字节，SHA256 `6b15566c0c9c3fd80eeb888a86f56a12ead1b8a81bfb9f6faec45d0db2d5cf5b`，`--self-check` 通过；旧版备份 `dist\ScraperCraft.exe.bak_before_translation_polish`。

## 修复：画质写法归一（高畫質 / 高画质 / ハイビジョン → 高画质，2026-12-24）

- `configs/genre_aliases.json`（及 `dist/configs/`）新增确认组 `hd_quality`：`高画质` / `高畫質` / `ハイビジョン` 归一显示为 `高画质`；`4K` 仍独立不合并，`高清` / `HD` 保持未确认不联动。
- `translator.GENRE_ZH_MAP` 增补 `高畫質 → 高画质`，翻译阶段先归一再去重，不会再出现 `高畫質` 与 `高画质` 并存；Provider 原始写法仍保留在 `field_sources` / 合并报告。
- 相关断言同步更新（`test_taxonomy` / `test_genre_tag_series` / `test_snos469_quality` / `test_translator`）；全量 **721** 项测试通过，`GUI_SMOKE_V4_OK`。SNOS-469 现在为 8 个 genre/tag（含 `4K`、`高画质`）。
- 正式 EXE 66,424,177 字节，SHA256 `3f35372c8c41cd70726bacf3e7c1c61a6b2fa0a3ff8d363d4ab5da92cd7f6a6b`；旧版备份 `dist\ScraperCraft.exe.bak_before_quality_merge`、规则备份 `configs\genre_aliases.json.bak_before_quality_merge`。

## 修复：多源简介缺失 / 标题含番号 / 多源翻译未生效（2026-12-24）

- **简介缺失根因**：FANZA 返回番号 `BHG-59`，而查询/文件名是 `BHG-059`，前导零差异被当成不同番号——分组、成员校验、合并冲突判定与匹配评分都按字面比较，FANZA（唯一提供简介的源）被剔除。新增 `naming.canonical_number()`（数字段去前导零，仅用于比较），接入 `merger.group_candidates` / `merge_metadata`、`matching._norm_number`、`scheduler.fetch_merged` 成员校验、`pipeline._code_variants`；合并后若番号写法不同但等价，`<num>` 统一采用查询/文件名原始写法（如 `BHG-059`）。
- **标题字段去番号**：`nfo.build_nfo()` 自动刮削时对 `<title>` / `<originaltitle>` / `<sorttitle>` 剥离标题开头的番号前缀（番号由 `<num>` 单独承载，手动编辑的 NFO 保持原样）；`naming.strip_number_prefix()` 移到 naming 并兼容前导零差异（`merger` 保留同名导出兼容旧引用）。
- **多源翻译未生效根因**：`process_video` 多源分支调用 `_process_multi_search` 时未透传 `translation`，其内部两处 `scrape_subject`、`scrape_candidate`、`scrape_url` 及补刮对话框 URL/候选模式也未传；已全部补齐 `translation` 透传。
- **验证**：新增 `tests/test_number_variant_and_translation.py` 11 项；全量 **720** 项测试通过，`GUI_SMOKE_V4_OK`；真实网络 + 本地 NLLB 模型端到端复测 BHG-059：FANZA 简介并入合并、标题译为中文且无番号、`<originaltitle>` 保留日文原名、`<num>BHG-059</num>`。
- **交付**：正式 EXE 66,424,238 字节，SHA256 `297cdea57f137f12cdda58034e7f4ccf847547e559324098a1b084cb3beb08a4`，`--self-check` 通过；旧版备份 `dist\ScraperCraft.exe.bak_before_plot_title_fix`。

## 图标改版：S 字标应用图标 + 自绘线性导航图标（2026-12-24）

- **应用图标（方案 3）**：新增 `tools/make_icons.py`（PIL 超采样绘制，可重复运行），生成 `assets/icons/app.ico`（16/24/32/48/64/128/256）与 `app_24..256.png`；`ScraperCraft.spec` 的 `EXE(icon=...)` 与 `datas=[('assets', 'assets')]` 接入，EXE 文件图标与窗口/任务栏图标均换新。
- **窗口图标**：`ui_theme.apply_window_icon()` 优先 `iconbitmap(.ico)`，兜底 `iconphoto`；`_build_ui` 调用。
- **侧边栏品牌**：左上角 `◼ 刮削工坊` 换成 S 字标小图标（`assets/icons/app_64.png` 缩放 26px）；`ui_theme.assets_dir()` 兼容 PyInstaller `_MEIPASS` 与源码运行。
- **导航图标**：9 个导航项改用同风格自绘线性 PNG（`assets/icons/nav/<key>.png` 灰色 / `<key>_active.png` 黑色，48px 源图缩放 20px 显示），选中态自动切黑色图标；图标缺失时自动回退到原系统字体字符。
- **顶部配置方案条**：新增 `var_profile_info_view` 短文本用于界面显示（`var_profile_info` 完整信息保留），不再被截断。
- **验证**：新增 `tests/test_icons.py` 6 项；全量 **709** 项测试通过，`GUI_SMOKE_V4_OK`；成品 EXE 启动截图确认图标资源加载、窗口图标句柄非空。
- **交付**：正式 EXE 66,421,192 字节，SHA256 `e98cd59f5eeb1832167de6c9c7a62176a14b38d5afa9d88554c18c72917ba3fc`，`--self-check` 通过；旧版备份 `dist\ScraperCraft.exe.bak_before_icons`。

## 界面改版：侧边栏导航 + 卡片式黑白极简主题（2026-12-24）

- **只动外壳，不动核心**：新增 `scrapercraft/ui_theme.py`（配色常量、`apply_theme()` 统一样式、`SidebarNotebook` 侧边栏导航容器、`RoundedCard` Canvas 圆角卡片）；`pipeline` / 存储 / 配置 / 翻译 / 数据源与所有 `_handle_*`、`do_*` 回调零改动。
- **侧边栏导航**：原 `ttk.Notebook` 九个标签页改为左侧边栏（图标 + 文字、当前页高亮条），`SidebarNotebook` 实现 `add / tabs / tab / select` 最小兼容接口，原 `notebook.select(...)` 调用与 GUI 冒烟断言无需修改；无 Windows 图标字体时自动回退为符号字符。
- **全局主题**：`clam` 主题重定义配色（白底 `#FFFFFF`、浅灰卡片 `#F5F5F7`、黑色主按钮 `#111111`、细边框输入框/下拉框/扁平表格与进度条）。
- **概览页精修**：按 MDCz 风格重排为「黑色主卡（开始刮削 + 影片总数/已入库 + 白色胶囊按钮）+ 浅灰维护卡」、6 张统计小卡、进度卡、操作按钮行、说明卡；`var_dash` / `dash_bar` / `var_dash_progress` / `var_dash_recovery` 变量与刷新逻辑不变。
- **其他页面**：统一套用主题样式，仅微调批量页路径摘要换行宽度与说明文案，避免侧边栏占宽后截断。
- **设置页滚动修复**：设置页内容较长（翻译服务 / 资料库 / 网络 / 缓存 / 多源 / 备份 / Emby），原无滚动容器导致底部整块看不到；新增 `ui_theme.ScrollableFrame`（Canvas + 滚动条 + 鼠标滚轮，内部 Listbox/Text/Treeview 保留自身滚动），设置页接入，且「保存设置」按钮固定在页面底部始终可见；资料库「支持格式」与多源优先级两处说明文字调整换行避免截断。
- **验证**：全量 **703** 项测试通过，`GUI_SMOKE_V4_OK`；分别截取九个页面及成品 EXE 实际窗口确认渲染正常。`ScraperCraft.spec` 增加 `scrapercraft.ui_theme` 隐藏导入。
- **交付**：正式 EXE 66,394,742 字节，SHA256 `27bb88b933f87c454cb3cf16e8f787ad38b15ad6079651ce777fee5503c19d54`，`--self-check` 通过；旧版备份 `dist\ScraperCraft.exe.bak_before_ui_theme`（`gui.py` 备份 `gui.py.bak_before_ui_theme`）。

## 新增：元数据翻译服务（离线 NLLB 小模型 / LLM 二选一，2026-12-24）

- **架构**：翻译层插在字段仲裁与 `taxonomy` 归一之后、写 NFO 之前，只作用于展示用 `Metadata` 副本；`raw_meta` / `merged` 原文快照与 `field_sources` 不参与翻译，不污染合并报告。
- **新模块**（`scrapercraft/translator.py`）：
  - 本地引擎 `LocalNllbEngine`：CTranslate2 int8 + sentencepiece，NLLB-200 distilled 600M，原生 `jpn_Jpan → zho_Hans` 直翻，完全离线免费；`download_model()` 支持多源（hf-mirror / huggingface）、SHA256 与大小校验、Range 断点续传、进度回调，模型按需下载到 `models\translator`（不打包进 EXE）。
  - LLM 引擎 `LlmEngine`：OpenAI 兼容 `/chat/completions`，支持本地 Ollama / LM Studio 或云端 API，字段打包单次请求、可编辑提示词、密钥日志脱敏。
  - `TranslationCache`：SQLite 译文缓存，按原文 + 引擎 + 目标语言 + 提示词指纹去重；任意失败降级保留原文，不阻塞刮削。
  - 受控类别映射 `GENRE_ZH_MAP`：先按 `taxonomy.normalize_genres` 归一，再查受控中文词表，未收录保留原文，避免自由翻译打散跨语言归一；演员名、番号、日期、厂牌、评分、时长、`external_ids` 与文件名一律不翻；原文保留在 `<originaltitle>` / `extra.original_plot`。
- **配置与界面**：`config.py` 新增 `TranslationSettings`（默认关闭）；设置页新增「翻译服务」分区：开关、引擎、目标语言、字段多选、提示词、LLM 接口参数、模型状态与一键下载、验证元数据翻译；`pipeline.py` 全链路可选透传 `translation`。
- **验证与排障**：新增 `tests/test_translator.py` 10 项，P0 安全白名单登记 `.part` 清理与中文路径词表临时副本；全量 **703** 项测试通过，`GUI_SMOKE_V4_OK`；`ScraperCraft.spec` 增加 `scrapercraft.translator` 隐藏导入，并通过 `collect_wheel_libs()` 收集 `sentencepiece.libs` 中的 `msvcp140` / `vcomp140` DLL（否则 EXE 内报 `DLL load failed while importing _sentencepiece`）。
- **实机修复记录**：模型清单补入 `shared_vocabulary.json`（CTranslate2 加载 NLLB 必需的目标词表）；`LocalNllbEngine` 修正为 HF NLLB 模板调用（源序列末尾追加 `</s>` + 目标语言 token、配 `target_prefix`），解决输出重复乱码；中文路径下 sentencepiece C++ 层打不开词表，改为只读复制到 ASCII 临时路径加载。`main.py --self-check` 增补 `ctranslate2` / `sentencepiece` 诊断。
- **交付**：正式 EXE 66,376,427 字节，SHA256 `de81691b75241800d182aa973ad13705869e0d1ce1d9a436be254064d9b928bb`，`--self-check` 通过；「翻译服务」已移至设置页最顶部，旧版备份 `dist\ScraperCraft.exe.bak_before_translator`。

## 修复：JAVDB 外置数据源解析与登录 Cookie 支持（2026-12-24）

- **背景**：用户新放入 `dist/providers/javdb.py` 后插件可加载但不可用；JAVDB 直连可达（首页/部分详情 200），搜索页存在间歇性登录墙，且插件解析与新页面结构不匹配。
- **修复**（`dist/providers/javdb.py`，最小增量，旧版备份 `javdb.py.bak_before_fix`）：
  1. `_is_challenge` 收紧判据：正常页含 `/cdn-cgi/challenge-platform/scripts/jsd/main.js`，去掉泛匹配，改按挑战页标题与 `cf-chl-` / `challenge-form` / `cf-turnstile` 识别。
  2. `_extract_title_number` 只剥离第一个 `<strong>`（番号），保留 `<strong class="current-title">` 中的标题正文，并加 `<title>` 兜底。
  3. `_extract_blocks` 兼容 `<nav class="panel movie-panel-info">` 与单 `</div>` 的 `panel-block`，用前瞻切块；`span.value` 取到块末尾以支持嵌套 `score-stars` 评分（9 块字段全部解析）。
  4. `_flare_get` 改用独立 `HttpClient(allow_private=True)`，允许连接本机/内网 FlareSolverr，主请求仍保持默认 SSRF 基线；顺带启用 `supports_direct_url = True`（`parse_url` 已实现）。
  5. `options_schema` 新增 `cookie`（password 类型），页面/图片请求自动带 Cookie 头，并在 `HttpClient` 中登记脱敏；搜索/详情遇登录页时明确提示填写 Cookie 而非静默返回空结果。
- **验证**：新增 `tests/test_javdb_plugin.py` 8 项；全量 **693** 项测试通过，`GUI_SMOKE_V4_OK`。真实联网复测 `health_check=True`、ABP-031 搜索命中 `vD06n`、详情解析出番号/日期/演员/5 个 genre/封面；SNOS/HALT 详情页 9 块字段与评分 8.0 正确。外置插件免重打包，界面点“刷新数据源”即可生效。

## 新增：JAVLibrary 接入 FlareSolverr（真实浏览器代发请求，2026-12-23）

- **背景**：仅把浏览器 Cookie 注入本地 requests 仍会因 TLS 指纹 / UA 与浏览器不一致被 Cloudflare 拦截；FlareSolverr 由真实浏览器执行 JS / Turnstile 挑战并返回页面 HTML，让 FlareSolverr 直接代发页面请求才能保持指纹、UA、Cookie 全程一致。
- **新模块**（`scrapercraft/flaresolverr.py`）：`FlareSolverrClient` 封装 `/v1` 的 `request.get` / `sessions.create` / `sessions.destroy` / `sessions.list`；端点默认 `http://127.0.0.1:8191/v1`，`localhost` 自动规范化为 `127.0.0.1`（HttpClient 的 SSRF 基线拒绝 localhost 域名），仅允许本机/内网端点，拒绝公网；挑战页识别与连接失败均给出可操作提示。
- **插件接入**（`dist/providers/javlibrary.py`）：`options_schema` 新增 `flaresolverr_url`（默认空）；填写后 `_request()` 走 `_request_via_flaresolverr()`，复用 FlareSolverr 会话（失效自动重建），同步 `solution.userAgent` 与 `solution.cookies` 到本地 Session 供图片下载复用；未通过挑战或 HTTP 403 明确提示升级 FlareSolverr / 检查 IP，或改用 JavBus + FANZA。留空则维持原有直连与手动/一键 Cookie 流程。
- **测试与交付**：新增 `tests/test_flaresolverr.py` 8 项（端点校验、solution 解析、挑战检测、连接失败提示、插件代发/UA Cookie 同步/挑战报错）；`ScraperCraft.spec` 增加 `scrapercraft.flaresolverr` 隐藏导入。全量 **685** 项测试通过，GUI 冒烟 `GUI_SMOKE_V4_OK`。新版 `dist\ScraperCraft.exe` 23,831,017 字节，SHA256 `9ec27cd4832e403dcb6971c79d78051b18f5881ffa94213b8bc0e2e4e8e347a4`，旧版备份 `dist\ScraperCraft.exe.bak_before_flaresolverr`；插件旧版备份 `dist\providers\javlibrary.py.bak_before_flaresolverr`。
- **部署说明**：FlareSolverr 是独立服务，需用户另行启动（Windows x64 预编译版或 Docker `ghcr.io/flaresolverr/flaresolverr:latest`）。能否通过取决于站点当前挑战类型、FlareSolverr 版本与本机 IP 信誉，不能保证 100% 成功。

## 新增：JAVLibrary 一键从本机浏览器读取 Cookie（2026-12-23）

- **背景**：JAVLibrary 全站由 Cloudflare 托管挑战拦截（HTTP 403 `Just a moment...`），需要在浏览器通过验证后下发的 Cookie（现要求 `clearv2`，旧为 `cf_clearance`）与匹配的 User-Agent；空 Cookie 必然搜索失败。
- **新模块**（`scrapercraft/browser_cookies.py`）：仅用 Python 标准库 + Windows 系统 API（`crypt32.dll` DPAPI、`bcrypt.dll` CNG AES-GCM），零第三方依赖；只读复制 Edge/Chrome 的 Cookie 数据库副本到临时目录，按域名过滤未过期条目，解密后组装 Cookie 请求头，并从浏览器可执行文件版本推断匹配的 User-Agent；不修改浏览器数据、不保存密码、不读取其他站点 Cookie。
- **GUI**（`scrapercraft/gui.py`）：JAVLibrary 数据源参数中“浏览器 Cookie”右侧新增“从浏览器读取”按钮，一键回填 Cookie 与 User-Agent 并自动保存；Chrome 运行时独占锁定 Cookie 数据库会给出明确提示（先关闭浏览器重试或改用 Edge）；按钮仅在支持域名映射的数据源出现。
- **插件提示**（`dist/providers/javlibrary.py`）：403 / 挑战页 / 图片 403 与参数说明同步为 `clearv2 / cf_clearance` 并提示一键导入；`ScraperCraft.spec` 增加 `scrapercraft.browser_cookies` 隐藏导入。
- **测试与交付**：新增 `tests/test_browser_cookies.py` 9 项（NIST AES-256-GCM 向量、明文/损坏值容错、域名与过期过滤、最佳 Profile 选择、锁定浏览器提示、空结果指引），并修复 `tests/test_javlibrary_plugin.py` 独立运行的导入路径；`tests/test_v08_p0_safety.py` 登记只读 `copy2` 白名单。全量 **677** 项测试通过，GUI 冒烟 `GUI_SMOKE_V4_OK`；新版 `dist\ScraperCraft.exe` 23,826,019 字节，SHA256 `ddaa89915fe49c46a25ed5224c4e2d034adef0f5ef74f79898f15ca794037535`，旧版备份 `dist\ScraperCraft.exe.bak_before_browser_cookie`。
- **说明**：Cloudflare 验证 Cookie 与浏览器 UA（及 TLS 指纹/IP）绑定，有效期有限；若一键导入后仍 403，请确认已在浏览器打开 `https://www.javlibrary.com` 完成验证，或改用 JavBus + FANZA 互补。

## 新增：无竖版海报时从横版 Fanart 裁切 Poster（开关可控，2026-12-22）

- **背景**：老片（如 JavBus 的 `ABP-031`）站点只有 800×539 横版 `bigImage` 和 147×200 过小的 DMM 竖版图，无合格竖版海报导致整理失败。
- **规则**：新增设置项 `library.poster_crop_from_fanart`（默认开启，设置页“资料库与扫描路径”增加开关）；仅当**没有合格竖版 Poster**且横版 Fanart 已通过校验时，才以整幅高度为基准按 2:3 裁出竖版 `poster.jpg`；已有合格竖版海报、开关关闭、Fanart 为竖版或裁切后短边 <150 时永不裁切/伪造。原始 `fanart.jpg` 保持横版完整不修改；裁出的 Poster 照常应用水印并生成 `thumb.jpg`。
- **锚点**：Provider 可声明 `poster_crop_anchor`（`center` 默认 / `left` / `right`）；JavBus `bigImage` 是整张 DVD 封面（封底+书脊+正面），声明 `right` 取右侧正面封面。
- **改动**：`scrapercraft/images.py` 新增 `crop_fanart_to_poster()`；`engine.py` 在 `write_assets` / `write_library_assets` 增加 `crop_poster_from_fanart` 兜底并返回 `poster_cropped`；`config.py`、`gui.py` 增加配置字段与复选框；`organizer.py`、`pipeline.py`、`cli.py` 逐层传递开关；`providers/base.py` 增加 `poster_crop_anchor` 声明；`dist/providers/jav.py` 声明 `right`。
- **测试**：新增 `tests/test_poster_crop.py` 13 项（2:3 尺寸与三色锚点、竖版/过小输入拒绝、开关开/关、竖版 Poster 优先、过小 Fanart 拒绝、水印仅作用于裁切 Poster、标题前缀模式、配置默认/往返、流水线/整理器传参、JavBus 锚点声明）。全量 **668** 项测试通过，GUI 冒烟 `GUI_SMOKE_V4_OK`；ABP-031 真实流程已生成 359×539 裁切海报（`锚点=right`，带“破解”水印）并通过暂存校验（本机沙箱对 X 盘无写权限，最终移动由正常 GUI/EXE 执行）。

## 修复：有番号时搜索无结果（ABP-031 案例，2026-12-22）

- **现象**：文件 `abp-031泷泽萝拉LTX_restored.mp4` 已识别番号 `ABP-031`，但扫描任务只用派生出的标题关键词 `泷泽萝拉LTX` 搜索，JavBus 返回 404、JAVLibrary 403，最终未匹配；JavBus 用 `ABP-031` 实际有结果。
- **修复**（`scrapercraft/pipeline.py`）：新增 `_search_terms()` 与 `_search_pool_with_code_fallback()` / `_search_single_with_code_fallback()`；多源/单源搜索均**先用番号**，无结果（或单源该词报错）再回退标题关键词；未匹配错误中记录已尝试词。标题派生逻辑与 Provider 请求方式不变。
- **测试**：新增 `tests/test_pipeline_search_fallback.py` 6 项；全量 **655** 项测试通过；JavBus 实测 `ABP-031` 返回结果且 `auto_pick` 选中 `ABP-031`。

## 整改：Genre / Tag / Series 三字段完整支持（2026-12-22）

- **Tag 规则修正**（`scrapercraft/taxonomy.py`、`providers/merger.py`）：不再因 Tag 与 Genre 同键而删除 Tag；有独立 Tag 时只归一独立值（原 `tags=list(genres)` 视为非独立），无独立 Tag 时由**最终归一化 Genre** 回退生成；Tag 独立去重、归一与保存，内容相同也分别写入 NFO。合并报告 `cleaned.tags.source` 区分 `independent` / `genre_fallback`，原始 Provider 值与 `field_sources` 不变。SNOS-469 实测：9 genre / 9 tag（genre_fallback）。
- **Series**（`scrapercraft/nfo.py`、`providers/merger.py`）：复用已有 `Metadata.series` 与数据库 `series` 列，不新增字段；NFO 统一输出标准电影集合 `<set><name>/<overview></set>`，无系列时不生成空 `<set>`，不写普通 `<series>`；Series 走字段级仲裁，多源差异保留来源/采用值/理由，不把 Studio、Publisher、演员或番号推定成系列。
- **NFO 编辑器**（`scrapercraft/nfo.py`、`gui.py`）：新增“系列简介”输入并纳入 `MANUAL_NFO_FIELDS`；`parse_nfo` 读取 `<set><overview>` 并回填编辑器；保存时分别写入 `<set><name>` 与 `<set><overview>`。手动保存重建 NFO 时保留原 NFO 中非本函数生成的节点（如 `streamdetails`）与**全部** `uniqueid`，避免编辑器保存丢元数据。
- **测试**：新增 `tests/test_genre_tag_series.py` 9 项（多源 Genre、独立 Tag 优先/Genre 回退/去重/空值、Series set/overview/冲突/不误判、NFO 读取回填与往返保真）。按新规则改写 3 处旧断言（Tag 不再剔除同键项）并说明原因。全量 **649** 项测试通过，GUI 冒烟 `GUI_SMOKE_V4_OK`。

## 修复：演员最终展示名规则（2026-12-22）

- **问题**：SNOS-469 三源合并后 NFO 输出 FANZA 主源署名 `みなみ羽琉（みなと羽琉）`，而 JavBus/JAVLibrary 均提供独立署名 `みなと羽琉`；用户要求最终 NFO 只输出独立署名，且不输出括号拼接形式。
- **窄规则**（`scrapercraft/providers/merger.py` 新增 `resolve_actor_display_names`）：仅当某来源给出“主名称（括号内别名）”，且**另一个来源**给出与该括号内内容**完全相等**的独立署名（自身不带括号）时，该条最终展示名采用独立署名。嵌套/多组括号、中途括号、无他源证据、别名已作为独立演员存在（歧义）一律原样保留；不扩大为任意括号替换，不改其它演员，不做身份归并。
- **数据可追溯**：`sources`/`field_sources` 仍保存三源原始署名；合并报告新增 `actor_display` 证据（采用值、原始值、证据来源、规则），actors 字段的“最终采用值/原因”同步显示展示名与证据，原始来源列表不变。
- **未改动**：`nfo.py` 仍按 `meta.actors` 原样输出；Provider 插件、Organizer、图片/水印、人工覆盖、演员库均未改。
- **测试**：`tests/test_snos469_quality.py` 新增 6 项窄规则测试；旧断言 `test_actor_uses_primary_source_only_and_conflict_recorded` 按新规则改名并改写（原因：括号内别名现已获 JavBus 独立署名背书）。全量 **640** 项测试通过，GUI 冒烟 `GUI_SMOKE_V4_OK`；真实缓存三源回放 NFO：`<name>みなと羽琉</name><type>Actor</type><order>0</order>`。

## 改进：多源元数据合并与 NFO 数据质量专项整改（2026-12-22）

- **规则确认**：按 Q1–Q9 实施。Genre/Tag 分开处理、字段级优先级（官方源优先，勾选顺序回退）、演员包含链、日期/评分/时长仲裁、标题前缀仅用于匹配、弱分组删除、冲突报告持久化与只读入口。
- **标签归一**（`scrapercraft/taxonomy.py` + `configs/genre_aliases.json`）：同义组与 `never_merge` 外部 JSON 规则；`単体作品/單體作品/单体作品`、`人妻・主婦/已婚婦女/已婚妇女`、`独占配信/DMM独家/DMM獨家` 合并；`4K`/`ハイビジョン`/`高畫質` 互不合并；未知标签原样保留。原始 Provider 值继续留在 `field_sources`，归一结果进入合并报告。SNOS-469 实测：14 genre/14 tag → **9 genre/0 tag**。
- **演员**（`scrapercraft/providers/merger.py`）：只有各源名单构成精确包含链才取最大集合，否则只用演员主源；差异写入冲突记录，不做身份归并、不拼接别名。SNOS-469 只保留 FANZA 署名 `みなみ羽琉（みなと羽琉）`。
- **字段仲裁**：`premiered` 取合法最高优先级日期，`year` 与之联动；`rating<=0` 视为无效；`runtime` 单位分钟、差值 >3 分钟才记冲突；`studio`/`publisher` 独立保留、不翻译、不互相填充；148/149/150 分钟与 2026-11-24 日期差异均可追溯。
- **作品身份**（`scrapercraft/providers/merger.py`、`pipeline.py`、`scheduler.py`）：删除“标题互相包含 + 同年”弱分组；只保留番号一致或双方同年且标题精确相同；`fetch_merged` 逐成员校验自身番号，不合格来源剔除并记冲突；`_strong_identity_match` 不再拿合并后的番号反证身份。
- **NFO**（`scrapercraft/nfo.py`）：自动模式不再输出机械截断的 `<outline>`（仅显式摘要/手动编辑才输出）；`external_ids` 兼容 dict/list，`dmm` 不再丢失；`rating<=0` 不输出。
- **缓存**（`scrapercraft/cache.py`）：修复 dict `external_ids` 被序列化成 `[]` 的根因；统一缓存为 `list[dict]`；`_CACHE_VERSION` 4→5 使旧缓存自动失效。
- **持久化/界面**（`taskstore.py`、`workstore.py`、`entities.py`、`gui.py`）：幂等新增 `works.merge_report_json`（不升 schema 版本）；GUI 批量页新增“字段来源与冲突（只读）”入口，可查看采用值、各源原始值、采用原因与冲突；合并摘要写入运行日志。
- **测试与验证**：新增 `tests/test_taxonomy.py`（7 项）与 `tests/test_snos469_quality.py`（18 项）；按新规则改写 2 处旧断言（弱分组、outline）并说明原因；全量 **634** 项测试通过，GUI 冒烟 `GUI_SMOKE_V4_OK`；真实缓存三源回放结果：9 genre/0 tag/1 actor/无 outline/rating 6.0/149 分钟/含 dmm uniqueid。锁定覆盖在清洗之后应用，不会被归一规则改写。

## 改进：多源刮削改为"手动勾选参与源 + 字段互补自动采用"（2026-12-22）

- **问题**：开启多源后会把所有数据源都请求一遍、且候选常停在人工选择；用户需要的是"指定参与源 + 字段互补"（A 没有的字段从 B 找、B 没有从 C 找），不是把所有源都列出来让人挑。
- **参与源手动指定**（`scrapercraft/gui.py`）：设置页多源列表改为 `☑/☐` 勾选 + 优先级排序（启用/停用、上移、下移），只请求已勾选的源；保存时 `multi.providers` 仅保留勾选的源（按优先级）；一个都不勾选时退回当前主数据源，避免"空列表=全部源"的歧义。
- **仅番号也可自动采用并互补**（`scrapercraft/pipeline.py`）：新增 `_strong_identity_match()`——文件名只有番号时（如 `SNOS-469.mp4`），原评分因证据权重 55 < 70 会停在人工确认；现在查询番号与候选/元数据番号完全一致且无否决/无合并冲突时，直接自动采用，并继续用各源详情做字段级合并（缺失字段向后补齐）。
- **人工确认后也跨源互补**：新增 `_candidate_refs()`，人工选定候选后按其番号在其他**已勾选**源检索同一作品，以所选候选来源为最高优先级，再把其他源详情一并 `fetch_merged`；其他源失败不影响已选候选。
- **阈值文案**同步说明（番号完全一致视为强身份匹配；其余证据不足或番号冲突仍进入人工确认）。
- **验证**：新增 `tests/test_multi_complement.py` 4 项（仅番号自动采用并补字段、番号冲突仍需人工、人工确认后跨源互补、GUI 勾选子集保存）；真实 `fanza + javbus` 端到端：`SNOS-469.mp4` 自动成功，NFO 含 FANZA 标题/简介/日文类型 + JavBus 中文标签、番号 `SNOS-469`、国家 `JP`。全量 **609** 项测试通过，GUI 冒烟 `GUI_SMOKE_V4_OK`。

## 新增：JAVLibrary 插件支持浏览器 Cookie 与 User-Agent（2026-12-22）

- **背景**：JAVLibrary 全站被 Cloudflare 托管挑战拦截（HTTP 403，`Just a moment...`），普通 HTTP 请求无法通过。
- **插件**（`dist/providers/javlibrary.py`）：`options_schema` 新增 `cookie`（password，填浏览器 Cookie 请求头，须含 `cf_clearance`）与 `user_agent`（可选，默认内置 Chrome UA）；`_apply_cookie()` 将 Cookie 写入 HttpClient 的 Session（自动忽略 `path/domain/expires/...` 等属性，支持带 `Cookie:` 前缀）；搜索与图片下载均使用配置的 User-Agent。
- **错误提示**：先识别挑战页再检查状态码；HttpClient 抛出的 HTTP 403 也转成明确提示（说明需填 `cf_clearance` 与匹配的 User-Agent）。
- **测试**：新增 `tests/test_javlibrary_plugin.py` 8 项（Cookie 注入/Session 实际发送、前缀与属性容错、UA 覆盖、挑战页/403 提示等）；全量 **605** 项通过。外置插件，重启程序/刷新数据源即生效，无需重打包 EXE。

## 修复：FANZA / DMM 插件改用 GraphQL 新接口（2026-12-22）

- **问题**：旧版 `fanza.py` 抓取旧 DMM 商品页，DMM 已改版为 `video.dmm.co.jp`（Next.js 新站）并启用年龄验证，搜索 URL 404、详情页 301 到新站，插件整体不可用。
- **重写**：改为调用公开 GraphQL 接口 `POST https://api.video.dmm.co.jp/graphql`：
  - 搜索：`ppvContentSearch(keyword, pagination, sort)`；无结果时按「字母前缀 + 数字补零到 5 位」推导 cid（如 SNOS-469 → snos00469）再查 `ppvContent` 兜底。
  - 详情：`ppvContent(id)` 获取日文标题、简介、发行日期（UTC 转 JST）、时长、片商/厂牌/系列、女优、类型、封面/样图；`integer` 番号由 cid 还原为 `SNOS-469` 形式。
  - 图片：poster 候选 `ps.jpg`（竖版高分辨率）→ `pl.jpg`（横版兜底）；fanart 使用 `pl.jpg` 横版原图；下载带 Referer。
- **实测**：`SNOS-469` 搜索/详情/图片/端到端整理成功（NFO 含标题、简介、发行日期 2026-11-20、时长 149、女优、类型、`<num>SNOS-469</num>`、`<country>JP</country>`）；`SSIS-00123`、`IPX-123` 也可搜索到。新增 `tests/test_fanza_plugin.py` 4 项，全量 **597** 项测试通过。
- **JAVLibrary**：当前站点被 Cloudflare 拦截（HTTP 403，页面 `Just a moment...`），普通 HTTP 请求无法通过，插件未能使用；需浏览器 Cookie / 验证绕过，暂不作为多源合并主力。
- **多源互补验证**：`fanza`（高优先）+ `javbus` 可合并为同一作品：FANZA 提供简介/日文类型/高清封面横图，JavBus 提供中文标签与备用图片；纯番号文件名在多源模式下仍按“证据不足”进入人工确认（确认一次后可记住）。外置插件改动无需重新打包 EXE。

## 修复：插件升级缓存失效 + NFO 编辑不再污染影片目录（2026-12-21）

- **元数据缓存按插件源码失效**：此前 `provider_fingerprint` 只包含图片策略，ThePornDB 插件改了番号/国家/演员过滤后，24h 旧缓存（`blacked:...` 番号、空国家、含导演/男演员）仍被命中。现指纹加入插件源码 SHA-1 摘要并把缓存版本升到 **4**，插件任何逻辑改动都会自动换键，旧缓存全部失效。
- **演员性别核对增强**：Some TPDB 详情 `extra.gender` 缺失或错标，`/performers?q=` 结果名字可能有词序或拼写差异（Dimitri Shadow ↔ Shadow Dimitri、Terry Banks ↔ Terry Bangz）；`_resolved_gender` 改为按相似度（共享词 + 序列相似度 ≥0.78）匹配并缓存，男演员（Dimitri Shadow、Terry Banks、Mick Blue 等）均被排除。实测 Blacked 场景 `actors=['Angie Lynx']`、`number='Blacked.26.12.14'`、`countries=['US']`、`directors=[]`。
- **手动编辑 NFO 不再生成 `.bak` 到影片目录**：旧 NFO 改为备份到程序数据目录 `data\nfo_backups\<名称>_<哈希>_<时间>.bak`，影片文件夹保持干净；保存提示同步说明备份位置。
- **测试**：`tests/test_cache_invalidation.py` 增加“插件源码变化 → 指纹变化”用例，更新 `tests/test_manual_nfo.py` 断言，新增演员名相似度用例；全量 **593** 项测试通过。`ScraperCraft.spec` 增加 `difflib` 隐藏导入（冻结 EXE 内加载插件需要）。备份 `cache.py.bak_nfocache` / `nfo.py.bak_nobak` / `theporndb.py.bak`（根 providers 同步更新）。

## 修复：ThePornDB 番号 / 国家 / 搜索回退 / 仅女演员（2026-12-21）

- **番号（num）**：ThePornDB 详情 `sku` 为空导致 `<num>` 缺失。现按顺序推导：`sku` → JAV 用 `external_id` / 标题番号（大写，如 `SNOS-469`）→ Scenes/Movies 用「厂牌+日期」（如 `BrazzersExxtra.25.08.26`）。任务库在文件名识别不出番号时，成功刮削后回填该番号到任务 `code`（界面“番号”列同步显示）。
- **国家**：ThePornDB API 详情不返回 country/countries；现优先读取接口返回的 `country/countries`，缺省按类型回退（JAV → `JP`，Scenes/Movies → `US`），NFO 输出 `<country>`。
- **搜索失败修复**：`BrazzersExxtra.25.08.26.Melissa.Stratton...PRT` 等长文件名查询因截断残留单字母/发布组导致 API 返回 0 条。插件 `search()` 增加查询回退：先去噪（单字母、XXX 等），再无结果时逐级缩短尾部前缀；同时修正核心 `derive_query` 的 80 字符截断改为按词边界截断。
- **仅女演员、不抓导演**：`performers` 过滤为女性（排除 Male；无性别信息保守保留）；由于 TPDB 详情 `extra.gender` 偶有错标（如 Mick Blue 标成 Female），对保留的演员用 `/performers?q=` 精确同名结果的 `extras.gender` 二次核对并内存缓存；`directors` 固定为空。
- **验证**：真实 API 实测该文件名搜索返回唯一场景并自动匹配整理成功，NFO 含 `<num>BrazzersExxtra.25.08.26</num>`、`<country>US</country>`、仅女演员、无导演；新增 `tests/test_theporndb_plugin.py`（7 项）与回填/目录测试，全量 **591** 项测试通过。备份 `theporndb.py.bak_before_fix` / `pipeline.py.bak_number` / `naming.py.bak_query_trunc`。已重新打包 EXE。

## 修复：再次扫描自动重试失败任务 + 详情区“打开文件所在目录”（2026-12-21）

- **失败任务自动重试**：`pipeline.prepare_task` 原先对失败（`failed`）/ 未匹配（`unmatched`）任务也返回 `skip_manual`，导致再次点击“开始扫描并自动整理”时直接跳过。现在这两类任务在再次扫描时会重置为待处理并重新搜索刮削；待确认（`confirm`）与人工跳过（`skipped`）仍保留给人工处理，不会自动覆盖。
- **打开文件所在目录**：批量刮削页任务详情面板新增“打开文件所在目录”按钮（`open_selected_source_dir`），已整理成功任务优先定位目标目录（`output_path`），未整理/失败任务定位源视频所在目录；文件缺失时回退到其所在目录。
- **测试**：新增 `tests/test_rescan_retry.py`（5 项：失败重试、未匹配重试、待确认保留、人工跳过保留、打开目录优先目标目录）；全量 **583** 项单元测试通过，GUI 冒烟 `GUI_SMOKE_V4_OK`。重新打包 EXE。

## 修复：JavBus 元数据补全（国家/标签/图片策略，2026-12-21）

- **国家 JP**：`fetch_metadata` 的 `countries` 由空改为 `["JP"]`，NFO 输出 `<country>JP</country>`。
- **标签修复**：`_extract_genres` 旧正则只找 `<p>類別:...</p>`，但 JavBus 现行页面把类别放在独立的 `<span class="genre"><a href=".../genre/xx">类别名</a>` 里 → 一直抓不到。改为按 genre 块提取（SNOS-469 实测抓到 8 个类别），并同步到 `tags`。
- **图片策略修正**：`image_role_rules` 旧的字符串列表格式 `["portrait",...]` 被核心（要求 `(min,max,landscape)` 三元组）整体丢弃，改为合法三元组（poster 0.4-4.0 允许竖版 / fanart 1.3-4.0 横版）。
- **fanart 改为必需**：移除 `optional_image_roles=["fanart"]`，让 fanart 成为必需资源；此前声明可选时下载失败会静默跳过，可能表现为"输出目录没有 fanart.jpg"。现在失败会明确报错。
- **简介**：JavBus 无简介文本，保持 `plot=""`；多源合并（`merger.merge_metadata`）按"取优先级最高的第一个非空"填充，配置了有简介的数据源即可自动补上，无需改代码。
- **预告片**：JavBus 页面无 mp4/m3u8/iframe/播放器，数据源不提供预告片，无法抓取，Emby 亦无法体现。
- **验证**：图片策略解析、countries/genres/tags、端到端 NFO（8 genre + 8 tag + country JP + 四图齐全）、全量 578 项测试通过。备份 `jav.py.bak_before_meta`。外置插件无需重打包 EXE。

## 修复：JavBus 年龄验证自动通过（2026-12-21）

- **真正根因**：JavBus 对部分地区 IP 启用「地区年龄检测」——随机抽 5 道中国驾考题，全答对才放行；与 Cookie / Cloudflare 均无关。此前报错「年龄验证仍未通过」是因为插件用 POST 的 `final_url`（本身就是 driver-verify）判定成败，永远为真，且提交后又重新 GET 导致再次被拦。
- **自动答题**：新增 `AGE_QUIZ_ANSWERS` 内置题库（20 题，题号固定→答案固定），`_pass_age_verification()` 完成「确认页提交 → 解析随机问卷 → 按题库作答 → 回原页」全流程。站点若启用题库外新题，保守报错、不瞎答。
- **实测**：题库答案 12/12 轮全对；插件冷启动 `_get_page` 6/6 通过；真实 `search('SNOS-469')` 与 `fetch_metadata` 均成功拿到标题/演员/8 poster/3 fanart。全量 578 项测试通过。
- **说明**：外置插件改动无需重打包 EXE，重启程序即生效。备份 `jav.py.bak_before_quiz`。

## 修复：JavBus 外置插件移除多余 Cookie 逻辑（2026-12-21）

- **删除 Cookie 配置**：移除 `options_schema` 的 `cookie` 选项、`_apply_cookie()` 方法、`__init__` 内的 Cookie 读取；报错文案不再提示填写 Cookie。
- **修正误判**：`_is_block_page()` 不再把 JavBus 自身的年龄验证跳转 `/doc/driver-verify` 误判为 Cloudflare 拦截——此前该误判导致年龄验证表单提交流程永远走不到，并抛出误导性的「Cloudflare 挑战页面，请检查 Cookie」错误。真正的 Cloudflare 特征检测保留。
- **说明**：JavBus 年龄验证由表单自动提交流程处理，无需用户配置 Cookie；实测年龄验证页表单可自动填写（`Submit=確認`）。返回真实页面仍受站点/网络环境影响，属站点侧限制。
- **验证**：语法检查、插件加载、选项 schema（仅剩 `language`/`uncensored`）、全量 **578** 项测试通过；EXE 正常加载该外置插件。备份 `dist/providers/jav.py.bak`。外置插件改动无需重打包 EXE。

## 新增：NFO 技术信息回填（v1.1.0，2026-12-21，方案 B）

- **ffprobe 零体积接入**：`media_info.find_ffprobe()` 扩展为按「环境变量 `FFPROBE_PATH`（文件或目录）→ 应用目录 / EXE 同目录 → 常见安装目录（`C:\ffmpeg\bin` 等）→ PATH」顺序自动探测，不随 EXE 分发 ffprobe（约 100MB），本机已装即可用。
- **NFO streamdetails**：探测成功后（NFO 已写入之后）以纯增量方式把分辨率 / 时长 / 视频编码 / 音频编码 / 声道数回填到影片旁 NFO 的 `<streamdetails>` 节点；只操作该节点，不触碰标题、演员、海报等任何既有字段。
- **安全保护**：默认不覆盖已有 `<streamdetails>`（保护人工编辑）；重复回填幂等无重复节点；NFO 损坏或探测失败时保守跳过，绝不影响刮削 / 整理结果；原子写入 `.tmp` + `os.replace`。
- **定位规则**：优先同目录 `movie.nfo`，其次同名 `.nfo`。已有影片可对新版重新整理或用回填脚本补齐。
- **验证**：新增 `tests/test_tech_info.py`（16 项：探测路径 / 元素构造 / 增量回填 / 不覆盖 / 幂等 / 强制重建 / 损坏保护 / 定位 / 端到端真实探测回填）。

## 新增：影片属性识别与 Poster 自动水印（2026-12-21，增量开发）

- 属性识别：新增 `scrapercraft/video_attributes.py`，从文件名识别 `-restored` / `-U` / `-破解` / `-无码破解`（破解）与 `-C` / `-中文字幕` / `-中字`（中文字幕），`-UC` 作为组合标记优先识别，不拆分、不漏识别；大小写不敏感。
- 同名字幕：只认与影片**同主文件名**的 `.srt/.ass/.ssa/.vtt/.sub/.idx`；`.idx` 必须存在同名 `.sub` 才算有效；文件名标记与同名字幕结果合并为 `subtitle_source = filename / sidecar / both / none`。
- 搜索关键词：在 `naming.derive_query` 中先剔除上述标记再提取番号；`SNOS-469.restored.mp4` → 番号与搜索关键词均为 `SNOS-469`，JavBus 外置插件实际收到的关键词已通过测试验证。`extract_code` 原有规则不变。
- Poster 水印：在 `engine.write_assets` / `write_library_assets` 的**最终输出阶段**统一处理，仅在 `poster.jpg` 右上角绘制斜角半透明标签（破解=红、中文字幕=蓝、白色加粗字）；fanart / thumb / 剧照与数据源下载原图均无水印；每次从干净底图重绘，重复刮削不叠加；干净底图缓存于 `data\cache\watermark_original\`，可重新生成无水印版本；不缩放、不裁切、不改变命名与 NFO 关联。
- 属性保存：新增 `video_attributes` 表，采用 `CREATE TABLE IF NOT EXISTS` 兼容补齐（不升级 schema 版本、旧库直接可用），保存 `is_cracked` / `has_chinese_subtitle` / `subtitle_source` / `watermark_labels` 等结构化字段；刮削成功后幂等写入。
- 验证：新增 `tests/test_video_attributes.py`（12 个验收样本 + JavBus 关键词 + 水印/不叠加/旧库兼容/保留已有海报）；全量 **562** 项单元测试通过，GUI 冒烟 `GUI_SMOKE_V4_OK`。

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
