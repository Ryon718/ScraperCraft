# ScraperCraft（刮削工坊）v1.0.0

ScraperCraft（刮削工坊）— 面向私人影视收藏的元数据刮削与整理工具（Windows 本地运行，多源数据由插件化 Provider 提供，兼容 Emby / Kodi 的 NFO 与图片约定，独立于 Emby 服务与数据库）。v0.4.0 起具备自动批量整理、第一主演目录、失败任务中心、人工补刮与 SQLite 任务库；v0.5 起数据源完全插件化；v0.6 补齐跨盘移动、冲突处理、演员别名、插件参数表单与 `probe`；v0.7 加入单实例锁、NFO 防覆盖字段、本地缓存、批量暂停与失败中心增强。**v0.8.0 → v1.0.0** 完成框架化升级（2026-12-20 定档并更名为 ScraperCraft / 刮削工坊：新增配置方案、封面/NFO 预览、NFO 编辑与失败任务手动元数据填空、麻豆趣详情页解析与 `.strm` 扫描修复；仓库：`https://github.com/Ryon718/ScraperCraft`）：多数据源并行调度（超时/重试/健康状态/失败隔离）、字段级合并、可解释匹配评分（缺失字段/证据不足/番号否决）、TMDB 与 Bangumi 内置源（不配置密钥的源会明确失败并被隔离）、**数据库自动备份 + 结构/数据校验的 M1→M4 迁移框架**、演员资料库（禁止相似姓名自动合并）、图片严格校验与图片资产管理、ffprobe 可选探测、字幕关联、只读重复检测、增量扫描、NFO 多 `uniqueid`/差异/保护式增量更新、操作审计 / 崩溃恢复状态机 / 批次撤销（完整性+修改状态校验、无强制跳过）、日志轮转与全链路脱敏、可选 Emby HTTP 刷新联动、数据库备份恢复、9 页签图形界面。

> **数据源说明**：内置豆瓣电影（`douban`）、Bangumi（`bangumi`，免 Key）、TMDB（`tmdb`，需配置 `TMDB_API_KEY` / `TMDB_ACCESS_TOKEN`，未配置时明确失败且不发起请求/不影响其他源）、麻豆趣（`madouqu`，自 v1.0.0 后续修订起内置，经 Cloudflare 需浏览器常规 `Accept`/`Accept-Language` 请求头）。**框架保持开放**：新增网站仍通过 `providers\*.py` 插件接入，无需改动核心代码或重新打包；`providers\` 目录仅保留模板与说明供第三方外置插件使用，`dist\providers\` 不再分发麻豆趣外置副本。

> **更名与兼容（2026-12-20）**：项目原名 MadouEmbyScraper，现更名为 **ScraperCraft（刮削工坊）**；Python 核心包由 `emby_scraper` 更名为 `scrapercraft`，EXE 为 `ScraperCraft.exe`，GitHub 仓库为 `Ryon718/ScraperCraft`；插件目录为 `providers\`，插件体系称 Multi-Source Provider。为兼容既有外置插件与脚本，内置 `emby_scraper` 别名层：`from emby_scraper.providers import BaseProvider` 等旧导入仍然可用，并与 `scrapercraft` 共享同一模块对象与 Provider 注册表；新插件推荐 `from scrapercraft...`。`config.json`、`configs\`、`data\`、`providers\` 位置不变，无需迁移数据。

---

## 一、快速开始

1. 运行 `dist\ScraperCraft.exe`（单文件 EXE，约 22MB），或 `运行程序.bat` / `python main.py`；命令行安装依赖可选 `一键安装依赖.bat`。
2. 打开 **设置** 页：
   - **待扫描源目录**：可添加多个目录；
   - **排除目录**：不扫描的子目录（绝对路径按路径前缀排除；只填目录名则排除任意层级的同名目录）；
   - **Emby 整理输出目录**：资料库根目录，例如 `E:\EmbyLibrary`；
   - **递归扫描子目录**：默认勾选；
   - 点击 **保存设置**（写入程序目录 `config.json`，下次启动自动读取）。
3. 打开 **批量刮削** 页，点击 **开始扫描并自动整理**。
4. 工作台查看总数/等待/处理中/成功/失败/今日整理与进度；需要人工处理的影片在 **失败任务** 页补刮。
5. **手动搜索** 页保留 v0.2.0 的单条搜索能力：选中结果后可按 `<标题>.nfo / <标题>-poster.jpg / -fanart.jpg / -thumb.jpg` 写入指定目录（不移动原视频）。

命令行自动整理（与 GUI 同一套流水线）：

```bat
python main.py --cli organize --source D:\待整理 --source E:\待整理2 --exclude D:\待整理\花絮 --out E:\EmbyLibrary
python main.py --list-providers
```

---

## 二、整理后的目录结构

```
E:\EmbyLibrary
├── 吴京
│   └── 流浪地球2
│       ├── 流浪地球2.2023.1080p.mkv     ← 原视频文件名保持不变
│       ├── movie.nfo
│       ├── poster.jpg
│       ├── fanart.jpg
│       └── thumb.jpg
├── 胡歌
│   └── 繁花
│       ├── 繁花.2024.1080p.mp4
│       ├── movie.nfo
│       ├── poster.jpg
│       ├── fanart.jpg
│       └── thumb.jpg
└── 未知演员
    └── 未命名影片
```

命名与归类规则：

| 项目 | 规则 |
|---|---|
| 演员目录 | 取刮削元数据中**演员原始顺序的第一位**；只建一个目录，不复制、不硬链接、不为其他演员建副本 |
| 空演员 / 未知演员 | 统一归入 `未知演员` |
| 演员重名 / 清理后同名 | 同一清理后的演员名共用一个目录（不会重复建目录） |
| 演员名清理 | 清理 Windows 非法字符 `\ / : * ? " < > \|`、首尾空格/点、保留名（如 `CON` → `_CON`）、超长截断到 60 字符 |
| 影片目录 | 优先使用统一元数据中的**影片标题**；无标题时退回原名；清理非法字符并截断到 80 字符 |
| 视频文件 | **保留原始文件名，绝不修改、绝不删除视频内容**（成功后移动，失败保留或回滚） |
| NFO | `movie.nfo`（Emby/Kodi 兼容 XML，UTF-8） |
| 图片 | `poster.jpg`（海报）、`fanart.jpg`（横版背景图）、`thumb.jpg`（缩略图，由海报/背景图缩放生成）；不伪造缺失图片 |

### 固定文件名 Emby 能否正确识别？

能。`movie.nfo`、`poster.jpg`、`fanart.jpg`、`thumb.jpg` 是 Emby / Kodi 的**标准电影文件夹命名约定**，识别不依赖它们与视频同名：

- Emby 把一个只含单个视频的文件夹当作一部电影；显示标题优先取 `movie.nfo` 里的 `<title>`，没有 NFO 时取文件夹名（本项目影片目录名就是豆瓣标题）。
- 图片按固定名查找：`poster.jpg`（竖版海报）、`fanart.jpg`（横版背景）、`thumb.jpg`（缩略图）；视频文件保留原名（如 `流浪地球.mp4`）不受影响，原始视频文件名也永远不会被修改。
- 使用要点：把 **Emby 整理输出目录**（例如 `E://EmbyLibrary`）映射为 Emby 的电影媒体库，扫描即可；`演员\影片标题\` 这种嵌套结构 Emby 会递归扫描识别，演员文件夹在 Emby 的“文件夹”视图里可见，而演员信息本身来自 NFO 的 `<actor>` 字段。
- 注意：同一影片文件夹内应只放一个视频文件；不要手动把 `movie.nfo` 改成别的名字，也不要把视频移出该文件夹。

---

## 三、自动批量整理流程

```
扫描（多源目录 / 排除目录 / 递归 / 7 种视频格式）
  → 识别番号（记录展示）
  → 检查已有 NFO / 任务库已完成且未变化 → 跳过
  → 以清洗后的中文/英文片名作搜索关键词（无番号同样可搜）
  → 调用当前 Provider（豆瓣）搜索
      ├─ 0 条结果           → 未匹配（失败任务）
      ├─ 唯一可靠匹配        → 自动刮削并整理
      └─ 多个/不确定候选     → 待确认（失败任务，可人工确认）
  → 抓取详情 / 剧照 → 暂存目录写入并校验 movie.nfo + 三图
  → 目标目录冲突检查 → 创建 <输出>/<第一主演>/<影片标题>
  → 移动资源 → 移动视频 → 目标完整性校验（大小 + NFO 可解析）
  → 成功：状态=已完成，记录输出路径；失败：保留原文件并登记失败原因
```

**唯一可靠匹配规则**（`scrapercraft/matching.py`，只有以下情况才自动刮削，其余进入人工确认）：

1. 标题或副标题规范化（全半角、大小写、标点空格）后与搜索关键词**完全相同，且只有一条**；
2. 提取到番号且只有一条候选的标题/副标题包含该番号；
3. 只有一条候选，且标题/副标题与关键词互相包含（至少 2 个有效字符）。

**支持的视频格式**：MKV、MP4、AVI、WMV、MOV、TS、M4V、STRM（Emby 链接文件；另兼容 `m2ts/webm/flv/mpg/mpeg/rmvb/rm`）。跳过隐藏文件/隐藏目录（`.` 或 `._` 开头）与非视频文件。

**跳过与重检规则**：

- 源目录中已存在有效 NFO（同名 `.nfo` 或 `movie.nfo`）的影片：视为已完成，跳过并在任务库记为“已跳过（已存在 NFO）”；
- 任务库中已完成、且文件大小与修改时间未变化、输出文件仍存在：跳过，不重复搜索/刮削；
- 任务库中已完成但源文件发生变化（大小/mtime 改变）或输出丢失：重新检测处理；
- 之前失败/未匹配/待确认/已跳过的任务：自动扫描不覆盖，保留在失败任务中心等待人工处理；如果文件内容发生变化，则重新进入自动检测；
- 输出目录自动加入排除列表，避免把已整理影片再次扫描。

---

## 四、图形界面（9 个页签）

> v0.9.5 起页签名称为：工作台 / 智能刮削 / 演员库 / 任务中心 / 手动搜索 / 数据源中心 / **图片中心** / **媒体库管理** / 设置；原有控件属性名、方法名与事件处理全部保留（`gui_smoke.py` 回归）。

| 页签 | 功能 |
|---|---|
| **工作台** | 扫描影片总数、等待处理、正在刮削、成功、失败、今日整理数量、当前任务进度条；**启动恢复摘要（最近未完成批次/恢复状态）**；快捷前往批量/失败页、打开输出目录、刷新 |
| **智能刮削**（原批量刮削） | 扫描路径/输出路径摘要；开始扫描并自动整理 / 停止 / 暂停 / 继续 / 刷新；进度条与计数；任务列表；候选表展示**来源 / 匹配评分 / 冲突**；人工确认可查看评分构成与锁定提示 |
| **演员库**（原演员管理） | 保留旧演员聚合列表与影片列表；“原名→标准目录名”别名映射（`ActorAliasDialog`）；底层 `PeopleManager` 支持精确姓名/别名/外部 ID、人工合并（快照+可撤销）、拆分、头像、合并历史与目录映射（相似姓名绝不自动合并） |
| **任务中心**（原失败任务） | 失败/未匹配/待确认任务列表；自动重试选中、补刮/选择候选、按网址刮削、打开目录、错误详情、筛选分组、导出 CSV、右键复制；底层记录操作审计与批次撤销数据 |
| **手动搜索** | 关键词搜索 → 预览 → 按标题前缀写入（不移动原视频，覆盖前询问；覆盖已有 NFO 时保护人工内容） |
| **数据源中心**（原数据源管理） | 数据源列表（内置 + 外部插件）、能力说明（网址/图片/密钥/内置重试）、最近健康状态、默认数据源与多源优先级、健康检查按钮、插件刷新 |
| **图片中心**（新增） | 按 Work 查看图片候选（资产 ID / 角色 / 来源 / 状态 / 尺寸 / 锁定 / 选中 / URL）；下载校验、选中、替换、锁定/解锁、独立重试（后台线程 + 队列回主线程）；复用 `ImageManager` 与严格图片校验 |
| **媒体库管理**（新增） | 只读增量扫描报告（新/变化/待处理/未变/缺失）、只读重复文件报告（不删除）、同作品多版本视图、批次撤销预览/确认（列出 blocked 原因；执行前二次确认） |
| **设置** | 源目录/排除目录/输出目录/递归/NFO 开关；网络设置（代理、间隔、超时、Cookie）；缓存；多源与匹配评分；**数据库立即备份 / 从备份恢复（自动 pre_restore 备份，仅作用于当前数据库）**；**可选 Emby 联动（默认关闭，API Key 掩码，仅 HTTP API）**；保存设置 |

> **v1.0.0 定档追加（2026-12-20）**：
> - **配置方案**：顶部“配置方案”栏可新建（自定义名称）/切换/重命名/删除多套配置；每套独立保存源目录、输出目录、数据源等设置，文件位于程序目录 `configs\`（删除时移入 `configs\deleted\` 备份）。
> - **封面预览 / NFO 预览**：任务列表选中任务即可预览封面（成功任务读本地图片，待确认先缩略图后详情主图，失败任务按匹配 ID 尝试）与 NFO 内容；预览窗口可直接进入 **编辑 NFO**。
> - **清空列表**：批量刮削页新增“清空列表”（清空前自动备份任务库），便于重新扫描。
> - **编辑 NFO / 手动元数据**：任务中心、补刮窗口、NFO 预览、批量页均有“编辑 NFO”入口；整理失败或未匹配的视频可右键 **编辑元数据 / NFO…**，按预设字段填空（番号、国家、年代、演员、标题、原标题、简介、原简介、标签、发行日期、时长、评分、想看人数、导演、系列、制作商、发行商、封面、背景、预告片 + 锁定 NFO），保存即生成配套 NFO（覆写前自动 `.bak` 备份；保留 `dateadded` 与非手动 `uniqueid`；不移动视频、不改任务状态）。

### 失败任务补刮窗口

点击/双击失败任务打开（可带模式“按网址刮削”）：

- 顶部显示：文件、原始路径、番号、状态、最近数据源、失败原因、失败时间、错误详情；
- **数据源下拉框**：选择当前已实现的数据源（目前仅豆瓣电影；后续新增自动出现）；
- **自动重新搜索** / 手动修改或补充番号、关键词后 **搜索**；
- 候选列表（标题、年份、类型、副标题），选中候选后自动加载详情：**标题、原名、年份、类型、演员、发行日期、详情页、封面**；确认按钮在详情加载完成后可用；
- **按网址刮削**：粘贴详情页 URL → 解析预览（同一预览区显示演员/发行日期/封面）→ 确认整理。豆瓣 Provider 当前支持：
  - `https://movie.douban.com/subject/<数字ID>/`
  - `https://m.douban.com/movie/subject/<数字ID>/`
  - 允许 `http/https`、末尾无斜杠、带查询参数；
  - 其它豆瓣域名（读书/音乐等）或第三方网址会**明确提示“不支持解析该网址”**，不修改任务状态，不伪造成功；
- **确认刮削并整理**：走与自动批处理相同的刮削 → 校验 → 第一主演目录 → 移动流程，成功后更新任务状态为已完成、移出失败列表并写入操作日志。

失败原因分类（8 类必需 + 2 类细分）：

| 失败原因 | 触发场景 |
|---|---|
| 无法识别番号 | 文件名无法提取番号，且清洗后也没有可用搜索关键词 |
| 没有搜索结果 | 数据源搜索返回 0 条 |
| 多个候选结果无法确定 | 多条候选或单条但不可靠匹配，进入待确认 |
| 网络连接失败 | 超时、连接失败、5xx、403/418/429、安全验证跳转 |
| 图片下载失败 | poster / fanart / thumb 任一缺失或无效（不伪造） |
| NFO 生成失败 | NFO 写入或解析异常 |
| 文件移动失败 | 目标目录创建失败、视频移动失败、移动后校验失败（已回滚并保留源文件） |
| 数据源解析失败 | 返回非 JSON/结构异常/HTTP 4xx/条目不存在/详情抓取失败 |
| 目标目录重名冲突 | `<输出>/<演员>/<标题>` 已存在，停止移动，不覆盖已有影片 |
| 网址不受当前数据源支持 | 按网址刮削时数据源无法解析该 URL（提示后不修改任务） |

**失败/未匹配/待确认影片严格保留在原目录：只登记任务，不移动、不复制、不删除原视频。**

---

## 五、SQLite 任务库与断点续刮

- 数据库：`data\tasks.db`（随程序目录/EXE 所在目录），WAL 模式，单连接 + 可重入锁，GUI 线程与工作线程共用。
- 字段：`video_path`（原始路径）、`source_dir`、`file_size`、`file_mtime`、`code`、`query`、`provider`、`matched_id`、`matched_url`、`matched_title`、`actor`、`movie_title`、`status`、`stage`（当前阶段）、`failure_reason`、`error_detail`、`output_path`、`moved`、`attempts`、`created_at`、`updated_at`。
- 状态：`pending / searching / confirm / scraping / moving / success / failed / unmatched / skipped`。
- 行为：
  - 关闭程序后任务记录不丢失，重启自动加载；上次异常退出遗留的 `searching/scraping/moving` 任务会恢复为“待处理（上次未完成）”；
  - 已完成且未变化的不重复刮削；文件变化允许重新检测；
  - 支持单任务重试、多选批量重试；
  - 批量刮削页显示全部任务与历史记录；演员页/失败页均来自任务库；
  - 随程序 `logs\scraper_YYYYMMDD.log` 记录完整操作日志。

---

## 六、安全机制对照

| 要求 | 实现 |
|---|---|
| 禁止修改原始视频文件名 | 移动时目标文件名 = 源文件名，不做任何重命名 |
| 禁止删除原始视频 | 只有完整校验成功后源文件才因“移动”离开；失败/冲突/校验不通过时保留或回滚源文件 |
| 失败影片不移动 | 任何一步失败都不会执行视频移动；测试逐一验证 8 类失败后源文件仍在原位置 |
| 成功移动前确认元数据与图片写入完成 | 先写暂存目录并校验 `movie.nfo` 可解析、`poster.jpg`/`fanart.jpg`/`thumb.jpg` 存在且非空，缺一不可 |
| 目标重名冲突停止移动 | 目标目录存在即判冲突（预检 + 创建时 `exist_ok=False` 二次保护），不覆盖、不清空已有内容 |
| 移动失败保留原文件 | 同盘原子替换；跨盘复制到 `.part` → 校验大小 → 替换 → 删源，任一步失败清理临时文件并保留源；移动后校验失败自动把视频移回并清理目标目录 |
| 避免重复扫描/重复整理 | 任务库记录 + 大小/mtime 判断 + 输出目录自动排除 + 已有 NFO 跳过 |
| 特殊字符/超长/保留名 | `sanitize_filename`：NFKC、去零宽字符、替换非法字符、去首尾空格点、保留名加 `_`、限制长度（演员 60 / 标题 80） |
| 演员重名/空演员/未知演员 | 空或缺失 → `未知演员`；清理后同名共用同一演员目录；保留名加 `_` |
| NFO/图片失败不误判成功 | 任一必需资源缺失即失败并登记失败原因，视频不移动 |

---

## 七、Provider 架构与插件扩展（数据源即插即用）

软件本身只是框架：`engine.py / nfo.py / images.py / organizer.py / pipeline.py / taskstore.py / gui.py` 中**不包含任何站点解析逻辑**，所有站点能力都封装在 Provider 里。

### 1. 外部插件：放一个 .py 文件就多一个数据源

- 插件目录：**`providers\`**（源码运行 = 项目根目录下的 `providers\`；EXE = `dist\providers\`，即 EXE 同目录的 `providers\`；EXE 首次启动也会自动创建）。
- 目录内已附带：`_数据源模板.py`（可运行骨架，复制改名后改几处即可）与 `使用说明.txt`。
- 使用步骤：
  1. 复制 `_数据源模板.py` → 改名为例如 `my_source.py`（**文件名不要以 `_` 开头**，下划线开头会被当作草稿忽略）；
  2. 修改 `key / display_name / description` 与 `search / fetch_metadata / download_image`（需要按网址刮削时再实现 `parse_url` 并设 `supports_direct_url = True`）；
  3. 把文件放进 `providers\`，重启程序，或在界面 **数据源管理 → 刷新数据源** 立即生效；也可用 **导入数据源文件…** 按钮选择 `.py` 复制进去；
  4. 新数据源自动出现在“默认数据源”下拉框、手动搜索页与失败任务补刮窗口，无需改任何核心代码或重新打包 EXE。
- 安全与隔离：
  - 单个插件加载失败（语法错误、抛异常、没有注册任何数据源）**不会影响程序启动和其他数据源**，错误显示在“数据源管理”页的“插件加载错误”区域并写入日志，`--list-providers` 也会列出错误；
  - 插件不允许覆盖内置数据源的 `key`（例如 `douban`），冲突时加载失败并提示；
  - 插件只能用绝对导入（`from scrapercraft.providers import BaseProvider, register_provider` 等），不支持相对导入；
  - 修改或删除插件文件后点击“刷新数据源”，插件注册会被卸载重载，内置数据源不受影响。
- 已实测：在打包后的 EXE 中放入外部插件 `dist\providers\plugdemo.py`，`--list-providers` 能列出该数据源，`--cli organize --provider plugdemo` 成功完成扫描→搜索→元数据→图片→`movie.nfo`→第一主演目录→移动全流程；同时放入的坏插件被隔离并记录错误。

### 2. 插件接口（`scrapercraft/providers/base.py`）

- `key`（唯一标识，英文小写）、`display_name`、`description`、`supports_direct_url`
- 必须实现：
  - `search(keyword, limit=20) -> List[SearchResult]`
  - `fetch_metadata(subject_id) -> Metadata`
  - `download_image(url) -> bytes`
- 可选实现：`parse_url(url) -> Optional[str]`（按网址刮削；无法解析返回 `None`，不伪造成功）
- 统一模型（`models.py`）：`SearchResult`、`ImageCandidate`、`Metadata`；不同数据源的原始数据先转换成统一结构，再由 `nfo.py` 生成 Emby 兼容 NFO、由 `organizer.py` 统一落盘与移动，因此**更换/新增数据源不影响 Emby 识别**。

### 3. 内置数据源

- `scrapercraft/providers/douban.py`：豆瓣电影（`douban`），`parse_url` 支持 `movie.douban.com/subject/<id>/` 与 `m.douban.com/movie/subject/<id>/`。
- `scrapercraft/providers/madouqu.py`：麻豆趣（`madouqu`），WordPress REST 搜索优先、公开搜索页 HTML 解析回退；`fetch_metadata` 接受数字 ID / slug / 详情页 URL，`parse_url` 支持 `madouqu.com` 的 `movie/post/数字.html`、`archives/数字` 与 `/video/<slug>/`（排除 `/video/tag/`）。详情页解析主文章：标题、演员（`post-tag-label` / “麻豆女郎”段落）、发布日期（`time[datetime]` / JSON-LD `datePublished`）、主图（`og:image` → `twitter:image` → `img.mdqn-article-lead`）；WordPress 文章 ID（如 100608）与影片编号（如 tx6085）分开保存，空 plot 不写空简介。请求经项目 `HttpClient`（SSRF/超时/大小限制）；缺少浏览器常规请求头时站点/Cloudflare 会返回 HTTP 520，程序明确报错且不当成无结果。图片侧通过 Provider 级策略（`image_role_rules` / `optional_image_roles` / `image_role_aliases`）把横版主图作为 poster，并由 `engine` 按字节复制为 `fanart.jpg` / `thumb.jpg`（与 `poster.jpg` 完全一致，不缩放、不压缩）；下载 Referer 优先任务详情页并保证并发安全。外置同名 `providers\madouqu.py` 不再需要，若遗留也不会重复注册或覆盖内置源。
- 其他第三方站点：由使用者按 `providers\_数据源模板.py` 编写外置插件放入 `providers\`（源码）或 `dist\providers\`（EXE）。

---

## 八、命令行

| 命令 | 说明 |
|---|---|
| `python main.py` | 启动图形界面 |
| `python main.py --list-providers` | 查看已注册数据源（内置/插件来源 + 插件加载错误） |
| `python main.py --cli probe --provider douban 流浪地球2` | 调试数据源/插件：打印搜索结果与全部统一元数据字段（也支持传详情页 URL；`--pick N` 选第 N 条） |
| `python main.py --cli search 关键词` | 搜索候选 |
| `python main.py --cli scrape 关键词 [--out 目录] [--pick N]` | 搜索并交互选择后按标题前缀写入（不移动视频） |
| `python main.py --cli batch --folder 目录` | 旧版交互式批量（原地按标题前缀写入） |
| `python main.py --cli organize --source 源目录 [--source ...] [--exclude ...] [--no-recursive] --out 输出目录 [--db 路径] [--conflict fail\|suffix\|overwrite\|skip] [--ignore-existing-nfo] [--no-cache]` | 自动整理（唯一可靠自动刮削、第一主演目录、移动、失败登记）；`--conflict` 指定目标目录已存在时的处理方式，默认 `fail`；`--ignore-existing-nfo` 忽略源目录已有 NFO 强制重新处理；`--no-cache` 本次不读写搜索/详情缓存（CLI 默认按 config.json 启用缓存） |

---

## 九、项目结构与交付物

```
ScraperCraft\
├── main.py                    入口（GUI / CLI / --self-check / --list-providers）
├── ScraperCraft.spec         PyInstaller 单文件打包配置（console=False，显式声明标准库/兼容包 hiddenimports）
├── requirements.txt / requirements-build.txt
├── 一键安装依赖.bat / 运行程序.bat / 打包EXE.bat    统一固定 Python 3.13（GBK / CRLF）
├── .gitignore                 忽略本地配置与密钥、任务库、日志、缓存、dist\ 与用户外置插件
├── providers\                 外部数据源插件目录（放 .py 即生效）
│   ├── _数据源模板.py         可复制的插件骨架（下划线开头不加载，含 options_schema 示例）
│   └── 使用说明.txt
├── scrapercraft\              Python 核心包（原 emby_scraper）
│   ├── _compat.py             旧包名 emby_scraper → scrapercraft 内存别名层（同一模块对象与注册表）
│   ├── providers\             内置数据源 douban / bangumi / tmdb / madouqu，及 base / registry / loader / merger / scheduler
│   ├── engine.py              NFO/图片写入（标题前缀模式 + 资料库固定命名模式）、Provider 图片策略、URL 解析入口
│   ├── nfo.py                 Emby/Kodi NFO 生成、解析、保护式更新与手动元数据 NFO
│   ├── organizer.py           第一主演目录、固定资源命名、安全移动与回滚
│   ├── pipeline.py            扫描 / 自动匹配 / 刮削 / 失败登记 / 人工补刮 / 按网址刮削 / 批量
│   ├── gui.py                 9 页签界面、配置方案栏、封面/NFO 预览、NFO 编辑与手动元数据对话框
│   ├── config.py / taskstore.py / images.py / matching.py / cache.py
│   ├── database.py / operations.py / media_library.py / people.py / image_assets.py
│   ├── http_client.py / duplicates.py / media_info.py / subtitles.py / report.py / workstore.py
│   └── naming.py / models.py / entities.py / errors.py / paths.py / bootstrap.py / batch.py / cli.py / single_instance.py / log_utils.py
├── emby_scraper\
│   └── __init__.py            旧包名兼容别名包（仅此文件；旧插件/脚本 import emby_scraper 仍可用）
├── scripts\
│   └── calibrate_matching.py  匹配评分校准脚本
├── tests\
│   ├── test_*.py              单元与回归测试（549 项：核心、v0.4–v0.9、多源合并、迁移、安全、麻豆趣固定样本、手动 NFO、配置方案）
│   ├── gui_smoke.py           GUI 冒烟测试（离线假数据源，含插件/表单/冲突/预览/编辑）
│   ├── fixtures\              豆瓣 / Bangumi / TMDB 接口样例与麻豆趣详情页固定快照
│   └── integration\           可选真实数据源 / 真实媒体库结构集成脚本（不混入离线单测）
├── config.json                本地配置（首次运行生成；可含密钥，不入库）
├── configs\                   多配置方案（本地，不入库）
├── data\ / logs\              运行时生成：tasks.db、缓存、备份、日志（不入库）
├── dist\ScraperCraft.exe      打包后的单文件 EXE（随 GitHub Release 分发，不入库）
├── README.md
└── CHANGELOG.md               版本更新日志
```

---

## 十、v0.6.0 新功能说明

### 1. 跨盘移动优化（`organizer.py`）
- 同盘：`os.replace` 原子重命名，瞬时完成；
- 跨盘：先检查目标盘剩余空间（至少 文件大小 + 32MB 余量），再按 **4MB 分块**复制到 `.part` 临时文件：
  - 复制过程回调进度（`move_progress` 事件），界面状态栏与批量任务列表实时显示“移动中 xx%”；
  - 点击“停止”可立即取消正在进行的复制，清理 `.part`、回滚目标目录、源文件保留在原位；
  - 复制完成后做 `fsync`、大小校验与**快速指纹校验**（大小 + 首/中/尾各 1MB 的 SHA1，避免整文件重读），再原子替换并删除源文件；
  - 任一步失败都会清理临时文件并保留源文件；删除源失败时撤销目标副本。
- 输出目录不可写 / 空间不足在写入前即报错，不会产生半成品。

### 2. 目标目录冲突弹窗（GUI）与策略（CLI）
目标目录已存在时，批量整理 / 人工确认 / 补刮过程中会弹出对话框，展示**已有目录的文件列表与大小**、待整理视频信息，并给出四种选择：
| 选择 | 行为 |
|---|---|
| 覆盖已有目录（先备份） | 先把旧目录改名为同盘隐藏备份，新影片成功落地后删除备份；新影片任一环节失败会自动恢复旧目录 |
| 移到新目录 | 旧目录原样保留，新影片放到同一演员下的 `片名 (2)`（已存在则顺延 `(3)`…） |
| 跳过此影片 | 不移动不覆盖，源文件保留原位，任务记为“已跳过”（不计入失败任务） |
| 暂不处理 | 保留为“目标目录重名冲突”失败任务，稍后在失败任务页重试 |

命令行用 `--conflict fail|suffix|overwrite|skip` 指定，默认 `fail`（与原行为一致）。对话框若异常或关闭，按“暂不处理”处理，保证不覆盖已有影片。

### 4. 演员别名映射
- 配置 `config.json` 新增 `actor_aliases`（原始演员名 → 标准目录名），界面 **演员管理 → 演员别名映射…** 可视化维护；
- 整理时只按第一位演员归类，并先做别名映射（精确匹配优先，其次忽略大小写），再做 Windows 目录名清洗；
- 仅影响之后整理的影片，已有目录不会自动改名；空演员仍归入“未知演员”。

### 5. 插件参数图形化表单
- `BaseProvider.options_schema` 声明参数（`text / password / textarea / number / bool / choice`，含 label/default/choices/help）；
- 界面 **数据源管理 → 数据源参数** 会按当前默认数据源自动生成表单，保存到 `config.json` 的 `provider_options[key]`，并在创建 Provider 时通过 `self.options` 传入；
- `providers\_数据源模板.py` 已带 `options_schema` 完整示例；没有声明 schema 的数据源显示“没有可配置参数”。

### 6. `probe` 调试命令
`python main.py --cli probe --provider <key> "关键词或详情页URL"`：打印搜索结果（含条目 ID），并逐项打印规范化后的 `Metadata` 字段（含 poster/fanart 候选与尺寸），方便编写 / 排查数据源插件。

### 8. `thumb.jpg` 改用横版剧照
- 资料库模式与标题前缀模式都优先用 16:9 横版 `fanart` 生成 `thumb.jpg`（1600×900 → 400×225），更贴合 Emby 的 Thumb 图类型；
- 没有横版剧照时才退回海报比例（600×900 → 400×600）。

---

## 十一、v0.7.0 新功能说明

### 1. 单实例锁（`single_instance.py` + `main.py`）
- 图形界面启动前对 `data\app.lock` 加操作系统级文件锁（Windows `msvcrt.locking` / POSIX `flock`），进程退出或崩溃由系统自动释放；
- 已有实例运行时再次启动：弹出“ScraperCraft 已在运行中（PID …，启动于 …），请切换到已打开的窗口”，第二个实例直接退出，不会打开第二个窗口；
- 仅 GUI 模式加锁；`--cli ...` 命令行模式不加锁，便于脚本与测试使用。

### 2. NFO 防覆盖字段（`nfo.py` / `engine.py` / `organizer.py`）
- `<lockdata>true</lockdata>`：默认写入，Emby 读取后会锁定该影片元数据，不再用 TMDB 等在线数据覆盖本地抓取的标题/简介/图片；可在 **设置** 页或 `config.json` 的 `library.lock_nfo` 关闭；
- `<dateadded>YYYY-MM-DD HH:MM:SS</dateadded>`：加入媒体库时间（默认写入当时本地时间）；
- `<actor>` 按元数据原始顺序写入 `<order>0,1,2…</order>`（空演员名自动跳过），Emby/Kodi 据此排序演员；
- `<set>`：数据源在 `Metadata.extra["set"]` 提供合集名（字符串或 `{"name","overview"}`）时写入合集节点（豆瓣当前不提供，插件可用）；
- 设置页新增开关“写入 NFO 时附带 `<lockdata>true</lockdata>`”。

### 3. 源目录 NFO 跳过开关（`pipeline.prepare_task`）
- 设置页新增开关（`library.skip_if_nfo`，默认开启）：“源目录中已有 NFO 的影片自动跳过（视为已完成）”；
- 关闭后（GUI 取消勾选，或 CLI 加 `--ignore-existing-nfo`）：忽略源目录遗留的 NFO，仅按任务库判断是否跳过；**之前因源目录 NFO 被自动跳过的任务会自动重新处理**，人工跳过的任务（“已跳过”状态）仍保持跳过，不会被自动重试；
- 默认行为与 v0.6 完全一致（旧配置文件缺少该字段时按开启处理）。

### 4. 搜索 / 详情本地缓存（`cache.py`）
- `data\cache` 下保存 JSON 缓存：搜索按 `(数据源, 关键词, 条数)`、详情按 `(数据源, 条目 ID)` 建键，默认 24 小时过期（`config.json` 的 `cache.enabled` / `cache.ttl_hours`，界面 **设置 → 搜索/详情缓存** 可开关、改有效期、查看占用并“清空缓存”）；
- 通过 `CachedProvider` 包装任意 Provider（包括插件）：`search` / `fetch_metadata` 成功结果写缓存，异常不缓存；其余属性与方法（`key`、`parse_url`、`supports_direct_url`、`options` 等）原样转发；GUI 的 `make_provider` 与 CLI 的 `build_provider` 自动包装，`--no-cache` 可临时关闭；
- 仅缓存搜索与详情，**不缓存图片**；缓存文件损坏或过期会自动删除并按未命中处理；清空缓存不影响任务库。

### 5. 批量暂停 / 继续（`pipeline.py` / `organizer.py` / GUI）
- 批量刮削页新增 **暂停 / 继续** 按钮（与“停止”并列）：在每部影片开始前以及跨盘复制分块之间检查暂停标志，暂停不丢失进度，继续后从当前位置接着处理；
- 暂停期间点击“停止”仍会立即结束：等待中的影片不再开始，正在复制的 `.part` 被清理、目标目录回滚、源文件保留；
- 暂停同样作用于失败任务的“批量重试”（含“全部重试网络类失败”）；仅对整批操作有效，单条补刮不受影响。

### 6. 失败任务中心增强
- **按失败原因筛选与分组统计**：下拉框显示“全部（N）”及每个原因的数量（按数量降序）；信息行显示“显示 x / 共 y 个…按原因分组：原因A n，原因B m…”；筛选中的原因消失后自动回到“全部”；
- **全部重试网络类失败**：一键重试所有失败原因为“网络连接失败”的任务，不影响其他原因的影片；
- **导出 CSV**：把当前（筛选后的）列表导出为 UTF-8 BOM 的 CSV（Excel 直接打开不乱码），列含 ID、原始视频文件名、原始路径、番号、搜索词、失败原因、错误详情、状态、失败时间、最近数据源、匹配影片、输出路径、尝试次数、创建时间；特殊字符按 CSV 规范转义，原子写入；
- **右键菜单**：补刮/选择候选、按网址刮削、自动重试选中、打开原文件目录、查看错误详情、**复制错误详情**（到剪贴板）。

---

## 十二、v0.8.0 → v1.0.0 框架增强（简要）

1. **多源调度与合并（v0.8）**：`ProviderPool` 线程池并行、单源超时/重试、异常隔离、健康状态入库（`provider_health`）；`merger.py` 字段级合并（优先级 + 并集 + 冲突标记，保留每字段来源）；`matching.py` 可解释评分（番号 55 / 标题 15 / 日期 10 / 演员 10 / 片商 5 / 时长 5，默认自动 90 / 人工 70 / 最低证据 70；缺失字段不计分，证据不足、番号冲突一律不自动确认；人工确认记忆）。多源默认关闭，旧单源行为不变。
2. **TMDB / Bangumi**：`tmdb` 需 `api_key` 或 `access_token`（仅经配置/环境变量注入，日志脱敏，未配置时不发请求）；`bangumi` 免 Key（仅海报无横版 fanart）；豆瓣搜索增加词典接口回退并加 `image_hosts`。
3. **M1→M4 迁移框架（C2）**：M1 基线 → M2 核心实体（works/media_files/field_sources/field_overrides/match_decisions…）→ M3 图片资产/演员库/字幕/探测列 → M4 批次/操作日志/恢复记录。每次迁移前自动备份（`data\backups\pre_migration_vN_时间`），迁移后校验结构+旧数据哈希，失败整事务回滚；`tests/test_v08_migration.py`、`test_v09_migration_v3.py`、`test_v095_migration_v4.py` 均做**实际从备份恢复并比对快照后再迁移**。
4. **v0.9.0 能力**：图片严格校验（魔数+Pillow，仅 JPEG/PNG/WebP；按角色宽高比；透明图合成白底；`thumb.jpg` 统一 400×225；拒绝视频扩展名写出）与 `ImageManager`（候选/校验/缓存/选中/锁定/替换/独立重试/去重/写出）；`PeopleManager` 演员库（精确姓名/别名/外部 ID；禁止相似名自动合并；人工合并快照/撤销/拆分；旧 `actor_aliases` 导入）；ffprobe 可选探测（失败不影响刮削）；字幕 sidecar 关联（幂等、只登记）；重复检测只报告不删除；同 Works 多文件/多版本视图；增量扫描（只读，缺失仅标记）；NFO 多 `uniqueid`（仅一个 `default=true`）/解析/差异/保护式更新（`merge` 只补缺失，损坏 NFO 不覆盖，引擎导出 `overwrite=True` 也改走受保护增量补充）。
5. **v0.9.5 能力**：操作审计 `OperationJournal`（planned→执行→done 写入顺序）与恢复状态机（移动 5 状态、目录安全清理、暂存目录 >24h 无视频才清理、`recovery_runs`）；批次撤销（仅 finished 且全部 done；逐文件校验大小/mtime±2s/指纹/全量 SHA1、资源完整性、源占用、未登记文件、符号链接；blocked 默认整批中止，`--only-ready` 仅撤销全部通过子集；中途失败即停；**无 force**）；`plan_organization` 只读预览与 `--cli organize-preview`；日志轮转（`logs\scraper.log`，默认 5MB×7 份）与脱敏；豆瓣 `safe_url` SSRF 加固；数据库备份/恢复（保留最近 N 份，仅清理自身备份目录且拒绝含视频目录）；可选 Emby 联动（仅 `X-Emby-Token` 请求头，绝不访问 Emby 数据库）。
6. **CLI 新增**：`--cli organize-preview 关键词 --out 目录 [--pick N]`（只读预览目标目录/冲突/空间/NFO 差异）；`organize` 启动时执行恢复状态机并记录审计批次。
7. **定档前修订（2026-12-20）**：配置方案（多套目录/数据源设置，自定义名称，存于 `configs\`，删除进 `configs\deleted\`）；封面预览 / NFO 预览 / 清空列表；任务中心、补刮窗口、NFO 预览、批量页的“编辑 NFO”，以及失败任务手动元数据填空生成 NFO（`.bak` 备份、不改任务状态）；麻豆趣详情页解析修复（`/video/<slug>/`、WordPress ID 与影片编号分离、主图/演员/日期）与横版主图入库（`fanart.jpg` / `thumb.jpg` 与 `poster.jpg` 字节一致、不压缩）；`.strm` 加入扫描格式，修复源目录=输出目录或源目录位于输出目录内时被自动排除导致“开始扫描没反应”的问题；插件加载失败回滚注册并脱敏 traceback，`main.py --self-check` 自检打包模块。全量 549 项单元测试 + GUI 冒烟通过。

---

## 十三、已知限制与未开发项（如实说明）

1. **麻豆趣（`madouqu`）为真实站点 Provider（v1.0.0 后续修订起内置）**，其可用性取决于站点/Cloudflare 响应；缺少浏览器常规 `Accept`/`Accept-Language` 请求头时站点会返回 HTTP 520 错误页，程序会明确报错而不会当成“无结果”。详情页无简介（plot 为空）时 NFO 不写 `<plot>`；横版主图同时用作 poster / fanart / thumb。其他第三方站点插件需由使用者按模板自行编写（绝对导入、不得占用内置 key），可用性取决于插件本身与数据源可访问性。
2. 豆瓣接口为公开的非官方 JSON 接口，可能限流、返回 403 或安全验证（`sec.douban.com`）；程序会把它归类为“网络连接失败”并保留原文件，不做验证码绕过。可调大请求间隔或配置代理/Cookie 后重试。
3. 图片必需项为 `poster.jpg / fanart.jpg / thumb.jpg` 三张；如果豆瓣条目缺少横版剧照（fanart），该片会登记为“图片下载失败”而不会伪造背景图。麻豆趣为 Provider 级例外：仅 poster 必需，fanart / thumb 由主图按字节复制生成（不缩放、不压缩），不改变全局图片校验规则。
4. 源目录里已有有效 NFO 的影片默认跳过（视为已完成）；若希望重新刮削整理，可在 **设置** 页取消“源目录中已有 NFO 的影片自动跳过”，命令行加 `--ignore-existing-nfo`，或移除该 NFO 后重新扫描。
5. 同名影片目录已存在时按需求“停止移动，交给用户处理”：任务登记为“目标目录重名冲突”，不会覆盖、不会自动改名；请人工确认后移走旧目录再重试。
6. 未在真实群晖 Docker Emby 实例中执行端到端验证；输出遵循 Emby 电影目录约定（`movie.nfo` + 同目录 `poster.jpg` / `fanart.jpg`），把输出目录映射为 Emby 媒体库即可识别。不连接、不修改 Emby 数据库。
7. 未开发：多数据源自动优先级、在线演员图片数据库、按演员批量建合集/NFO、日志轮转与界面日志查看、任务列表按关键词筛选、跨盘移动的断点续传。
8. v0.6 说明：快速指纹校验只抽样首/中/尾各 1MB + 大小，不是逐字节全量哈希（兼顾大文件速度）；需要逐字节校验可后续增加“严格校验”开关。覆盖模式的旧目录备份为同一演员目录下的 `.<片名>.bak-时间-序号` 隐藏命名，成功即删除。冲突弹窗仅在图形界面出现；命令行按 `--conflict` 策略静默处理。演员别名规则只改新整理的目录归属，不重命名已有文件夹。
9. v0.7 说明：
   - `<lockdata>` 是否生效取决于 Emby 的 NFO 读取器版本与媒体库“元数据读取器”设置（需启用 Nfo 读取）；若不希望锁定，可在设置页关闭该开关。`<set>` 仅当数据源在 `Metadata.extra["set"]` 中提供合集信息时写入，豆瓣当前不提供。
   - 缓存只覆盖搜索与详情（不含图片）；开启缓存后，24 小时内对同一关键词/条目不会重新请求数据源（包括“之前无结果”的结果），需要最新数据请点“清空缓存”或调小有效期/关闭缓存。缓存按文件存放，多进程同时读写时以最后一次原子写入为准（可能出现重复请求一次，不影响正确性）。
   - 单实例锁只针对图形界面；命令行模式可并发运行（与 v0.6 行为一致），请自行避免同时对同一任务库/同一批影片执行多个 `organize`。
   - 暂停在“每部影片开始前”与“跨盘复制分块之间”生效：单次搜索/详情请求（几秒）与同盘瞬时移动不会被打断，暂停响应最迟在当前网络请求或 4MB 分块完成时生效。

10. v0.8–v1.0 说明：
    - **TMDB 实时验收未完成**：本机未提供 `TMDB_API_KEY` / `TMDB_ACCESS_TOKEN`，TMDB 仅通过离线夹具与单元测试（请求头/鉴权/错误映射/规范化），真实集成脚本将其标记为 `SKIPPED`，不以夹具结果冒充实时验证。
    - **Emby 真实实例未验证**：可选联动只做 HTTP API（`GET /System/Info`、`POST /Library/Refresh`）且默认关闭，绝不访问 Emby 数据库；未连接真实 Emby 实例进行媒体库扫描识别验收，仅按 Emby 目录/NFO 约定与真实媒体库结构脚本验证输出。真实媒体库识别情况以你的 Emby 版本/元数据读取器设置为准（需启用 NFO 读取）。
    - **匹配评分校准的边界**：校准样本有限（由 `scripts/calibrate_matching.py` 生成，属开发期资料，未随仓库分发），默认权重/阈值下样本中未出现自动确认（证据不足或需人工确认），因此只能声明“样本内自动误判为 0”，不能宣称大规模召回率/准确率；可解释评分明细保存在 `match_decisions`，人工确认优先于阈值。
    - **配置明文风险**：`config.json` 为本地明文，可能包含 Provider 选项与 Emby API Key；程序只保证日志/错误提示脱敏，不声称加密配置文件，请自行限制文件权限，不要把配置提交到公开仓库。
    - **GUI 图片中心/媒体库管理为最小可用实现**：候选表、选中/替换/锁定/独立重试、只读扫描/重复/多版本/撤销预览均在后台线程执行并经队列回主线程；未做缩略图网格渲染。
    - **备份清理边界**：自动/手动备份保留最近 `backup.keep`（默认 10）份，只清理 `data\backups` 下 `backup_*` 与 `pre_migration_*` 自身目录，且目录内含任何视频扩展名时拒绝清理；其他目录永不触碰。
