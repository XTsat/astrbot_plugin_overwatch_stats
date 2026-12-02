<div align="center">
<img src="logo.png" alt="守望先锋国服数据查询" width="160" />
<h1>守望先锋国服数据查询</h1>
<p><strong>查询守望先锋国服战绩：绑定战网账号后，群内即可查战绩总结、单局详情、开黑胜率、强度指数、英雄云图、省榜与绝活榜，结果直接生成图片。</strong></p>
<p><sub>战绩 &nbsp;&nbsp; 数据图表 &nbsp;&nbsp; 英雄资料 &nbsp;&nbsp; 天梯排行 &nbsp;&nbsp; AI 趣味 &nbsp;&nbsp; 一键部署</sub></p>
</div>

用一条 `/ow` 指令查守望先锋国服战绩：绑定战网账号后，战绩总结、单局详情、强度指数、英雄云图、省榜绝活榜都直接生成图片发进群里。

## 一、功能

链路：群消息 → `/ow` 指令 → Overstats 后端 → 网易大神接口 → 渲染成图 → 群聊收图。后端负责取数，插件负责解析、并发缓存、图片投递与运维。

### 能力清单

| 场景 | 结果 |
| :--- | :--- |
| 账号 | 战网 ID 一次绑定，后续指令默认可省 ID |
| 战绩总结 | 今日 / 昨日 / 本周三档卡片，今日无对局自动改查昨日 |
| 对局 | 最近 20 局列表；拉过列表后群内直发数字 `1~20` 出单局详情 |
| 玩家 | 详情卡片、历史段位、快速与竞技强度指数、双人开黑胜率 |
| 图表与排行 | 英雄使用率云图（矩形树图）、全服段位分布、省榜、绝活榜 |
| 英雄资料 | 威能数据图、Pick 率走势、双人英雄对比 |
| 资讯 | 商店、皮肤搜索、赛事赛程、限时活动、外服更新日志、Ban/Pick、地图池 |
| AI 玩法 | 单局详情可附 AI 锐评（按日限次，可关） |
| 群内体验 | 交互菜单、QQ 官方机器人可点按钮、按群开关的「直接发指令触发」 |
| 运维 | 后端部署 / 更新 / 停止 / 重启 / 卸载、日志、连通测试、维护模式、违规封禁 |
| 监控 | WebUI 插件详情页看运行总览、指令统计、趋势、后端延迟、错误流 |

### 两种后端接入

| 方式 | 适合谁 | 前置条件 |
| :--- | :--- | :--- |
| `manual` 独立链接（默认） | 已有 Overstats 后端 | 后端 API 地址可达（默认端口 `18080`）；后端监听 `0.0.0.0` 才能跨机访问 |
| `auto` 一键托管 | 不想自己搭后端 | 服务器有 `git`；填好大神账号 `role_id` + `token`；发 `/ow 管理 部署` |

## 二、指令

全部指令挂在 `ow` 指令集下，**没有裸指令、也没有别称**，因此不会和别的插件撞名。只发 `/ow` 会打印指令树；`/ow 菜单` 是交互菜单，`/ow 全部` 是纯文本清单，`/ow 速查` 是常用几条。

日常九成场景只用五条：`/ow 绑定` → `/ow 今日` → `/ow 对局` → `/ow 单局` → `/ow 省榜`。下面按类排列（9 类 / 55 条），每行标了权限；只有管理员那张长表默认收起。

基础 5 · 战绩总结 3 · 对局与玩家 5 · 强度与图表 5 · 天梯排行 2 · 英雄资料 4 · 游戏资讯 7 · 群配置 4 · 管理员运维 20

### 基础

| 指令 | 权限 | 说明 |
| :--- | :--- | :--- |
| `/ow 绑定 [战网ID]` | 所有人 | 绑定战网账号；群里直接发 `Player#12345` 也能自动绑定 |
| `/ow 菜单` | 所有人 | 交互式指令菜单（QQ 官方机器人带可点按钮） |
| `/ow 全部` | 所有人 | 纯文本的完整指令清单 |
| `/ow 速查` | 所有人 | 最常用的几条指令速查 |
| `/ow 取图` | 所有人 | 补发因群聊回复超时没送达的最近一张图片 |

### 战绩总结

| 指令 | 权限 | 说明 |
| :--- | :--- | :--- |
| `/ow 今日` | 所有人 | 近 24 小时战绩总结；无对局时自动改查昨日 |
| `/ow 昨日` | 所有人 | 昨日战绩总结 |
| `/ow 本周` | 所有人 | 本周战绩总结，约 30–60 秒 |

### 对局与玩家

| 指令 | 权限 | 说明 |
| :--- | :--- | :--- |
| `/ow 数据 [战网ID] [快速\|竞技]` | 所有人 | 玩家详情卡片 |
| `/ow 对局 [战网ID] [英雄]` | 所有人 | 最近 20 局列表；带序号可直接出该局详情 |
| `/ow 单局 [序号] [战网ID] [锐评开\|锐评关\|全员关]` | 所有人 | 单局多图详情 |
| `/ow 同玩 [ID1] [ID2]` | 所有人 | 两人开黑战绩与胜率 |
| `/ow 段位 [战网ID] [赛季]` | 所有人 | 历史天梯段位记录 |

### 强度与图表

| 指令 | 权限 | 说明 |
| :--- | :--- | :--- |
| `/ow 快速强度 [战网ID] [局数 3-12]` | 所有人 | 快速模式强度指数 |
| `/ow 竞技强度 [战网ID] [局数 3-12]` | 所有人 | 竞技模式强度指数 |
| `/ow 快速云图 [赛季]` | 所有人 | 快速模式英雄使用率云图 |
| `/ow 竞技云图 [赛季]` | 所有人 | 竞技模式英雄使用率云图 |
| `/ow 分布 [快速\|竞技] [段位]` | 所有人 | 全服段位分布与英雄环境数据 |

### 天梯排行

| 指令 | 权限 | 说明 |
| :--- | :--- | :--- |
| `/ow 省榜 [省份] [tank\|dps\|healer\|open]` | 所有人 | 大神天梯省榜 |
| `/ow 绝活榜 [省份] [英雄]` | 所有人 | 单英雄专精榜 |

### 英雄资料

| 指令 | 权限 | 说明 |
| :--- | :--- | :--- |
| `/ow 威能 [英雄名]` | 所有人 | 英雄威能数据图 |
| `/ow 英雄 [英雄名] [快速\|竞技] [段位]` | 所有人 | 英雄 Pick 率历史走势 |
| `/ow 对比 [ID1] [ID2] [英雄]` | 所有人 | 两名玩家的英雄核心指标对比 |
| `/ow 猜猜 [题型]` | 所有人 | 猜猜题，题面逐步放出后揭晓 |

### 游戏资讯

| 指令 | 权限 | 说明 |
| :--- | :--- | :--- |
| `/ow banpick [快速\|竞技] [段位]` | 所有人 | 本周英雄选禁排行 |
| `/ow mappick` | 所有人 | 当前赛季地图池与轮换 |
| `/ow 商店` | 所有人 | 今日精选商店在售皮肤 |
| `/ow 皮肤 [关键词]` | 所有人 | 按关键词搜索上架皮肤 |
| `/ow 赛事` | 所有人 | 职业赛事对阵与赛程 |
| `/ow 活动` | 所有人 | 当前限时活动公告 |
| `/ow 更新 [latest\|small\|big]` | 所有人 | 外服更新日志 |

### 群配置

| 指令 | 权限 | 说明 |
| :--- | :--- | :--- |
| `/ow 群 配置` | 群主 / 群管理员 | 查看/切换本群功能（首次提示、追加交互提示） |
| `/ow 群 适配开 [昵称]` | 群主 / 群管理员 | 开启 @昵称 触发模式：`@机器人昵称 指令` |
| `/ow 群 适配精确` | 群主 / 群管理员 | 开启直接匹配模式：群里直接发指令即可触发 |
| `/ow 群 适配关` | 群主 / 群管理员 | 关闭本群的全量消息适配 |

<details>
<summary>管理员运维（20 条）</summary>

| 指令 | 权限 | 说明 |
| :--- | :--- | :--- |
| `/ow 管理 菜单` | Bot 管理员或群管理 | 管理员菜单入口（Bot 管理员或群管理可用） |
| `/ow 管理 维护 [内容] / 维护 取消` | Bot 管理员 | 开启或关闭维护模式，期间查询类指令统一返回指定内容 |
| `/ow 管理 封禁 [用户ID] [指令名]` | Bot 管理员 | 封禁某用户某条指令 12 小时 |
| `/ow 管理 解封 [用户ID] [指令名]` | Bot 管理员 | 解除上述封禁 |
| `/ow 管理 连通` | Bot 管理员 | 测试后端连通性，返回后端 `/healthz` 原始响应 |
| `/ow 管理 状态` | Bot 管理员 | 查看接入模式、运行状态、监听地址、git 版本与进程 |
| `/ow 管理 部署` | Bot 管理员（auto） | 一键部署后端（auto） |
| `/ow 管理 更新后端` | Bot 管理员（auto） | 拉取最新后端代码并重启（auto） |
| `/ow 管理 停止后端` | Bot 管理员（auto） | 停止后端进程（auto） |
| `/ow 管理 重启后端` | Bot 管理员（auto） | 重启后端进程（auto，改配置后必做） |
| `/ow 管理 部署日志` | Bot 管理员（auto） | 最近 50 行后端实时输出（auto） |
| `/ow 管理 后端日志` | Bot 管理员 | auto 读持久化日志；manual 读配置指定文件的最后 10 行 |
| `/ow 管理 卸载` | Bot 管理员（auto） | 预览卸载影响（auto） |
| `/ow 管理 卸载确认` | Bot 管理员（auto） | 删除后端代码、虚拟环境与数据库（auto） |
| `/ow 管理 卸载仅代码` | Bot 管理员（auto） | 只删代码目录，保留虚拟环境（auto） |
| `/ow 管理 卸载仅venv` | Bot 管理员（auto） | 只删虚拟环境，保留代码（auto） |
| `/ow 管理 卸载强制` | Bot 管理员（auto） | 进程停不掉时强杀再删除（auto） |
| `/ow 管理 测试多图` | Bot 管理员 | 自测：多图发送链路 |
| `/ow 管理 测试多图2` | Bot 管理员 | 自测：URL 直传链路 |
| `/ow 管理 测试单图` | Bot 管理员 | 自测：单图发送链路 |

</details>

## 三、配置

入口：AstrBot WebUI → 插件详情页 → 设置。**生效规则**：插件侧配置（基础 / 输出 / 高级）改完即时生效；切换 `deploy_mode` 要重载插件；`auto` 模式的后端参数改完要 `/ow 管理 重启后端`（插件会重新生成后端的 `config.py`）。

### 基础

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 后端接入模式（`deploy_mode`） | string | `manual` | 选后端接入方式：`manual` 自己部署、`auto` 插件托管，切完需重载插件 |
| Overstats API 地址（manual 模式使用）（`overstats_api_url`） | string | `http://127.0.0.1:18080/api/v2` | manual 模式的主后端地址 |
| Overstats API 地址 2（manual 模式可选）（`overstats_api_url_2`） | string | — | 第二个后端地址（manual，可选） |
| Overstats API 地址 3（manual 模式可选）（`overstats_api_url_3`） | string | — | 第三个后端地址（manual，可选） |
| 直接消息处理（`direct_message_handling_enabled`） | bool | `true` | 识别群内直接发出的战网 ID、局号等裸文本 |
| 未匹配指令返回快速指南（`unmatched_cmd_guide_enabled`） | bool | `false` | 收到识别不了的指令时回一份快速指南 |
| 全量适配昵称兜底（`full_adaptation_nickname`） | string | — | @昵称模式的昵称兜底值，留空则自动探测 |
| 指令并发控制（`cmd_concurrency`） | text | — | 并发上限（JSON）：单用户上限、轻/重指令全局容量，超出即拒绝 |
| 后端日志文件路径（/ow 管理 后端日志 输出该文件最后 10 行）（`backend_log_extra_file`） | string | — | manual 模式下后端日志文件路径，供打开后端日志 |

### 输出

<details>
<summary>图片与直传（6 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 图片是否保存本地后再发送（`save_image_locally`） | bool | `false` | 图片先落本地再发送，取图功能依赖它 |
| 图片走 URL 直传（实验功能）（`image_url_upload_enabled`） | bool | `false` | 改用 URL 直传图片，需配好下面三项 |
| 图片直传服务监听地址（`media_url_server_host`） | string | `0.0.0.0` | 直传服务监听地址 |
| 图片直传服务端口（`media_url_server_port`） | int | `18357` | 直传服务端口，需对外放行 |
| 图片直传服务公网地址（`media_public_base_url`） | string | — | 直传服务公网地址，外网访问时必填 |
| 图片直传链接有效期（秒）（`media_url_ttl`） | int | `900` | 直传链接有效期（秒） |

</details>

### 数据

仅 auto 托管模式生效。

<details>
<summary>后端服务（5 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 后端仓库地址（`backend_repo_url`） | string | `https://github.com/AddOneSecondL/Overstats.git` | 后端代码仓库地址（git clone / pull 用），默认最上游 |
| 后端监听地址（`backend_host`） | string | `127.0.0.1` | 后端监听地址，外网访问改成 `0.0.0.0` |
| 后端监听端口（`backend_port`） | int | `18081` | 后端监听端口 |
| 插件加载时自动启动后端（`auto_start_on_boot`） | bool | `false` | 插件加载时自动拉起后端 |
| 流式响应（`use_stream_response`） | bool | `true` | 后端使用流式响应 |

</details>

<details>
<summary>大神账号（8 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 大神账号配置（`dashen_accounts`） | template_list | — | 大神账号列表（`name`/`role_id`/`token`），至少填一个 |
| 批量账号配置（文本）（`dashen_accounts_bulk`） | text | — | 账号较多时用文本批量导入 |
| 大神 DTS 年份（`dashen_dts`） | int | `2026` | DTS 年份 |
| 大神 server（`dashen_server`） | int | `1` | 区服编号 |
| 当前赛季（`dashen_current_season`） | int | `24` | 当前赛季编号 |
| 历史起始赛季（`dashen_history_start_season`） | int | `15` | 历史数据起始赛季 |
| 国服英雄榜单赛季（`ow_hero_leaderboard_cn_season`） | int | `4` | 国服英雄榜单赛季 |
| OW 猜测资源目录（`ow_guess_asset_root`） | string | `ow_guess_assets` | 猜猜题面资源目录 |

</details>

<details>
<summary>接口限流（4 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 单账号每秒最大请求数（`dashen_account_max_requests_per_second`） | int | `5` | 单账号每秒请求上限 |
| 限流窗口（秒）（`dashen_account_rate_limit_window_seconds`） | float | `1.0` | 限流统计窗口（秒） |
| 账号失败冷却（秒）（`dashen_account_failure_cooldown_seconds`） | int | `60` | 账号失败后的冷却时间（秒） |
| 最大并发请求数（`dashen_max_concurrent_requests`） | int | `2` | 全局并发请求上限 |

</details>

<details>
<summary>存储（2 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| SQLite 数据库路径（性能监控与调用记录用）（`sqlite_db_path`） | string | — | 统计记录用的数据库位置，留空自动选 |
| 数据库写入（`enable_database_write`） | bool | `true` | 允许写入数据库 |

</details>

### 高级

<details>
<summary>多后端与白名单（4 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 特权独立后端地址开关（`privileged_backend_enabled`） | bool | `false` | 白名单与管理员走独立后端，与普通流量隔离 |
| 特权独立后端地址（`privileged_backend_url`） | string | — | 上面那个独立后端的地址，留空回退主地址 |
| 群白名单（`group_whitelist`） | list | `[]` | 白名单群：跳过拦截；QQ 官方机器人填群 openid |
| 个人白名单（`user_whitelist`） | list | `[]` | 白名单用户 ID 列表 |

</details>

<details>
<summary>AI 锐评（9 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| AI 分析 Base URL（`analysis_base_url`） | string | — | 锐评接口地址 |
| AI 分析 API Key（`analysis_api_key`） | string | — | 锐评接口 Key |
| AI 分析模型名（`analysis_model`） | string | — | 锐评模型名 |
| AI 锐评人设提示词（`analysis_persona_prompt`） | text | — | 锐评人设提示词，决定点评口吻 |
| AI 分析代理（`analysis_proxy`） | string | — | 访问锐评接口所用代理 |
| 自动 AI 锐评开关（`ai_review_auto_enabled`） | bool | `false` | 单局详情自动附加 AI 锐评 |
| AI 锐评每日限次开关（`ai_review_limit_enabled`） | bool | `true` | 限制每人每日锐评次数 |
| AI 锐评每日重置时刻（`ai_review_reset_hour`） | int | `4` | 每日额度重置时刻（0–23 时） |
| AI 锐评每日上限次数（`ai_review_daily_limit`） | int | `3` | 每日上限次数 |

</details>

<details>
<summary>代理与加速（8 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 网易大神国际代理（`dashen_international_proxy`） | string | — | 访问大神接口所用国际代理 |
| 补丁说明使用国际代理（`patch_notes_use_international_proxy`） | bool | `false` | 拉取外服补丁说明时走代理 |
| 补丁说明国际代理地址（`patch_notes_international_proxy`） | string | — | 补丁说明专用代理地址 |
| 是否启用 GitHub 加速（`github_proxy_enabled`） | bool | `false` | 克隆/更新后端时走 GitHub 加速 |
| 自定义 GitHub 加速地址（`github_proxy_custom`） | string | — | 自定义加速地址，填了优先用 |
| GitHub 主加速地址（`github_proxy_primary`） | string | `https://gh.llkk.cc/` | 主加速地址 |
| GitHub 备加速地址（`github_proxy_fallback`） | string | `https://gh-proxy.com/` | 备用加速地址，主地址失败时用 |
| OW 赛事 API Key（`ow_esports_api_key`） | string | — | PandaScore 赛事接口 Key，赛事指令需要 |

</details>

## 四、其它

- **查询靠后端**：数据由 Overstats 后端提供，后端不通插件只会报错；排障按「连通 → 状态 → 部署日志 / 后端日志」四步往下看。
- **两类配置生效方式不同**：插件侧（基础 / 输出 / 高级）改完即时生效；切换 `deploy_mode` 要重载插件；`auto` 模式的后端参数改完要 `/ow 管理 重启后端`。
- **出图只在本地留 24 小时**：发送成功立刻删，失败才留在缓存（单用户最多 5 张）；群聊回复超时没收到图，用 `/ow 取图` 补发，单条最多补 4 张。
- **并发满了直接拒，不排队**：单用户 2 条，全局容量按「轻 / 重」两池配置。
- **锐评按日限次**：默认每人每日 3 次、凌晨 4 点重置，可在「高级 → AI 锐评」调整。
- **本周总结慢**：单条要打完整后端聚合，并发上限 2，通常几十秒；急就看「今日」。
- **卸载先删后端再删插件**：`/ow 管理 卸载` 预览 → `/ow 管理 卸载确认` 执行（内部先停进程再删文件，避免 SQLite 损坏）；最后才去 AstrBot 面板卸插件，那一步会清空整个插件数据目录。
- **全量触发要放开消息范围**：群主需在机器人设置里允许接收群内全部消息，否则 `/ow 群 适配开` 不生效。
- **本插件非官方项目，图标为社区素材**；《守望先锋》相关名称与商标归暴雪娱乐所有，本项目与其无隶属或授权关系。
