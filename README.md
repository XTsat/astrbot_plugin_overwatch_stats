<div align="center">
<img src="logo.png" alt="守望先锋国服数据查询" width="160" />
<h1>守望先锋国服数据查询</h1>
<p><strong>查询守望先锋国服战绩：绑定战网账号后，群内即可查战绩总结、单局详情、开黑胜率、强度指数、英雄云图、省榜与绝活榜，结果直接生成图片。</strong></p>
<p><sub>战绩 &nbsp;&nbsp; 数据图表 &nbsp;&nbsp; 英雄资料 &nbsp;&nbsp; 天梯排行 &nbsp;&nbsp; AI 趣味 &nbsp;&nbsp; 一键部署</sub></p>
</div>

用一条 `/ow` 指令查守望先锋国服战绩：绑定战网账号后，战绩总结、单局详情、强度指数、英雄云图、省榜绝活榜都直接生成图片发进群里。数据由 [Overstats](https://github.com/AddOneSecondL/Overstats) 后端提供，插件负责指令、渲染与后端运维。

## 一、功能

| 场景 | 拿到什么 |
| :--- | :--- |
| 战绩总结 | 今日 / 昨日 / 本周大数据卡片，没对局时自动回退上一档 |
| 对局复盘 | 最近 20 局列表、单局多图详情（拉过列表后群内直发 `1~20` 即可） |
| 玩家评估 | 详情卡片、历史段位、快速 / 竞技强度指数、两人开黑胜率 |
| 数据图表 | 英雄使用率云图（矩形树图）、全服段位与英雄分布 |
| 天梯排行 | 省份 + 位置的省榜，单英雄专精绝活榜 |
| 英雄资料 | 威能数据图、Pick 率走势、百科卡（可追问）、双人英雄指标对比 |
| 游戏资讯 | 精选商店、皮肤搜索、赛事赛程、限时活动、外服更新日志、Ban/Pick 与地图池 |
| AI 玩法 | 「是区吗」坑货判定、「开庭」法庭式复盘，判定书可反复取图；单局详情可自动附锐评（按日限次） |
| 群聊体验 | 可视化菜单、QQ 官方机器人按钮、按群独立的「直接发指令也能触发」模式 |
| 运维 | 后端一键部署 / 更新 / 停止 / 重启 / 卸载、日志、连通测试、维护模式、违规封禁 |
| 监控面板 | AstrBot WebUI 插件详情页里的运行总览、指令统计、调用趋势、后端延迟、错误日志 |

### 两种接入方式

| 方式 | 适合谁 | 要准备什么 |
| :--- | :--- | :--- |
| `manual` 独立链接（默认） | 已有 Overstats 后端 | 后端 API 地址（默认 `http://127.0.0.1:18080/api/v2`），端口要能被 AstrBot 所在机器访问 |
| `auto` 一键托管 | 不想自己搭后端 | 服务器装 `git`，填大神账号的 `role_id` + `token`，然后群里发 `/ow 管理 部署` |

装好插件后在配置面板选定方式，群里发 `/ow 菜单` 即可；管理员先发 `/ow 管理 菜单` 熟悉运维入口。

## 二、指令

全部指令挂在 `ow` 指令集下，**没有裸指令、也没有别称**，因此不会和别的插件撞名。只发 `/ow` 会打印指令树；`/ow 菜单` 是交互菜单，`/ow 全部` 是纯文本清单，`/ow 速查` 是常用几条。

日常九成场景只用五条：`/ow 绑定` → `/ow 今日` → `/ow 对局` → `/ow 单局` → `/ow 省榜`。下面按类排列（10 类 / 61 条），每行标了权限；只有管理员那张长表默认收起。

基础 5 · 战绩总结 3 · 对局与玩家 5 · 强度与图表 5 · 天梯排行 2 · 英雄资料 5 · 游戏资讯 7 · AI 玩法 5 · 群配置 4 · 管理员运维 20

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
| `/ow 百科 [英雄名] [追问]` | 所有人 | 英雄百科卡，追加问题生成问答卡 |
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

### AI 玩法

| 指令 | 权限 | 说明 |
| :--- | :--- | :--- |
| `/ow 是区吗 [战网ID] [局数 1~25]` | 所有人 | AI 坑货判定；5 分钟内重发视为确认、开新一次判定 |
| `/ow 是区吗结果` | 所有人 | 取回上一次的判定书图片 |
| `/ow 开庭 [战网ID]` | 白名单 / 管理员 | 电竞法庭式单局复盘（白名单/管理员，测试阶段） |
| `/ow 开庭结果` | 所有人 | 取回上一次的判决书图片 |
| `/ow 检测` | 所有人 | 检测判定所用的 LLM 接口是否连通 |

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

入口是 AstrBot WebUI → 插件详情页 → 设置，改完即时生效（`deploy_mode` 除外，要重载插件）。面板分组与下表一致：**基础 / 输出 / 数据 / 高级**。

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
| 后端仓库地址（`backend_repo_url`） | string | — | 后端代码仓库地址（git clone / pull 用） |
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
| SQLite 数据库路径（是区吗/开庭日志 & 性能监控用）（`sqlite_db_path`） | string | — | 统计与判定记录用的数据库位置，留空自动选 |
| 数据库写入（`enable_database_write`） | bool | `true` | 允许写入数据库 |

</details>

### 高级

<details>
<summary>多后端与白名单（6 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 是区吗走专属后端地址（`shiqu_dedicated_address_enabled`） | bool | `false` | 判定类指令走专属后端，避免占用主节点 |
| 是区吗专属地址选择（`shiqu_dedicated_address`） | string | `second` | 专属后端选 `second` / `third` / `main` |
| 特权独立后端地址开关（`privileged_backend_enabled`） | bool | `false` | 白名单与管理员走独立后端，与普通流量隔离 |
| 特权独立后端地址（`privileged_backend_url`） | string | — | 上面那个独立后端的地址，留空回退主地址 |
| 群白名单（`group_whitelist`） | list | `[]` | 白名单群：跳过拦截、免二次确认；QQ 官方机器人填群 openid |
| 个人白名单（`user_whitelist`） | list | `[]` | 白名单用户 ID 列表 |

</details>

<details>
<summary>是区吗与开庭（7 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 是区吗分级配置（JSON）（`shiqu_cd_map`） | text | — | 判定冷却与默认局数（JSON）：`normal`/`whitelist`/`admin` 秒数、`match_count`、`normal_enabled` |
| 是区吗 LLM API Base URL（`shiqu_llm_api_base`） | string | — | 判定所用 LLM 的接口地址 |
| 是区吗 LLM API Key（`shiqu_llm_api_key`） | string | — | LLM API Key |
| 是区吗 LLM 模型名（`shiqu_llm_model`） | string | — | LLM 模型名 |
| 是区吗 LLM 流式传输（`shiqu_llm_stream`） | bool | `true` | 使用流式请求 |
| 是区吗 LLM 单次请求超时（秒）（`shiqu_llm_timeout_seconds`） | int | `300` | 单次请求超时（秒） |
| 是区吗 LLM 失败重试次数（`shiqu_llm_retry`） | int | `0` | 失败重试次数 |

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

- **数据不来自插件本身**：后端挂了就只能报错，先发 `/ow 管理 连通` 看后端活没活。
- **改配置要重启后端**：auto 模式下动端口、账号、AI 参数后执行 `/ow 管理 重启后端`，否则不生效。
- **卸载顺序**：`/ow 管理 卸载`（预览）→ `/ow 管理 卸载确认`（删后端）→ 再去管理面板卸插件。直接卸插件会把后端代码、虚拟环境、临时图片、群配置一并删掉，且不可恢复。
- **图片只存 24 小时**：群聊回复超时没收到图，发 `/ow 取图` 补发最近一张。
- **本周总结慢**：单条指令要打完整后端聚合，通常 30–60 秒，急就看「今日」。
- **全量适配的前提**：群主需在「机器人设置 → 机器人可获取消息范围」开启「获取群内全部消息」，否则 `/ow 群 适配开` 不生效。
- **自测指令**：`/ow 管理 测试多图`、`测试多图2`、`测试单图` 只用于部署后验证图片链路。
- **本插件非官方项目，图标为社区素材**；《守望先锋》相关名称与商标归暴雪娱乐所有，本项目与其无隶属或授权关系。
- 主要代码由 AI 协作完成，遇到异常欢迎提 Issue。
- 后端：[AddOneSecondL/Overstats](https://github.com/AddOneSecondL/Overstats)，配套优化版 [Zzzzzzouhang/Overstats](https://github.com/Zzzzzzouhang/Overstats)；运行框架：[AstrBot](https://github.com/AstrBotDevs/AstrBot)。
