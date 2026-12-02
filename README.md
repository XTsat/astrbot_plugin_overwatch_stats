<div align="center">
<img src="logo.png" alt="overstats" width="160" />
<h1>overstats</h1>
<p><strong>守望先锋国服数据查询插件：查战绩、出图、带一键部署</strong></p>
<p><sub>战绩查询 &nbsp;&nbsp; 数据图表 &nbsp;&nbsp; 赛事资讯 &nbsp;&nbsp; 天梯排行 &nbsp;&nbsp; AI 锐评 &nbsp;&nbsp; 一键部署</sub></p>
</div>

> 不想自己部署？直接体验：QQ 机器人 `4016916181`

## 一、功能

- **账号绑定**：群内直接发送战网 ID（如 `Player#12345`）自动绑定，也可用 `/绑定`。
- **战绩查询**：今日 / 昨日 / 周度大数据总结卡片、最近 20 局列表、单局多图详情（拉过对局后群内直发 `1~20` 即可）、两人开黑胜率、历史段位、快速 / 竞技强度指数、英雄使用率云图。
- **游戏生态与资讯**：全服段位分布、Ban/Pick 排行、精选商店与皮肤搜索、赛季地图池、职业赛事赛程、限时活动、外服更新日志、英雄威能、英雄 Pick 走势、英雄百科与英雄对比。
- **天梯排行榜**：按省份 + 位置查省榜，单英雄专精绝活榜。
- **AI 趣味**：「是区吗」判定坑货、「开庭」电竞法庭式单局审理，判定书可反复取图；「单局详细」可自动附加 AI 锐评（按日限次）。
- **群聊体验**：`/owhelp` 可视化菜单、QQ 官方机器人的 Markdown 按钮交互（其它平台自动转纯文本）、按群独立的全量消息适配（@昵称模式 / 直接匹配模式）、群级提示开关。
- **运维与部署**：一键部署 / 更新 / 停止 / 重启 / 卸载 Overstats 后端，部署状态与日志查看、连通测试、维护模式、违规封禁。
- **Web 监控面板**：在 AstrBot WebUI 的插件详情页查看运行总览、指令分析、调用趋势、后端延迟排行、上游接口统计与错误日志。

## 二、指令

群聊发 `/owhelp`（`/ow菜单`、`/help`）看可视化菜单，`/所有指令` 列出全部指令与别称。管理员可发 `/管理` 打开统一维护菜单（维护、封禁、群配置、部署与卸载入口）。

### 基础与绑定

| 指令（别称） | 权限 | 说明 |
| :--- | :--- | :--- |
| `/大神绑定 [战网ID]`（`/绑定`） | 所有人 | 绑定战网账号；群内直接发 `Player#12345` 也会自动识别绑定 |
| `/owhelp`（`/ow菜单`、`/ow帮助`、`/OW帮助`、`/help`） | 所有人 | 可视化指令菜单 |
| `/快速指南`（`/快捷指令`） | 所有人 | 常用指令速查 |
| `/所有指令`（`/别称`） | 所有人 | 列出全部指令与别称 |

### 数据与战绩

| 指令（别称） | 权限 | 说明 |
| :--- | :--- | :--- |
| `/今日总结`（`/今日`、`/今日数据`） | 所有人 | 近 24 小时对局总结；无对局时自动改查昨日 |
| `/昨日总结`（`/昨日`、`/昨日数据`、`/昨天数据`） | 所有人 | 昨日战绩卡片 |
| `/周度总结`（`/本周总结`、`/本周数据`、`/本周`） | 所有人 | 本周总结，耗时约 30–60 秒 |
| `/大神数据 [战网ID/模式]`（`/详情卡片`、`/战绩查询`、`/数据`） | 所有人 | 玩家详情卡片，模式支持 快速 / 竞技 |
| `/大神对局 [战网ID]`（`/最近对局`、`/战绩`、`/对局`） | 所有人 | 最近 20 局对局列表 |
| `/单局详细 [序号] [战网ID]`（`/单局`、`/单局详情`） | 所有人 | 单局多图详情；拉过对局后群内直发 `1~20` 也能触发 |
| `/同玩查询 [战网ID1] [战网ID2]`（`/开黑胜率`） | 所有人 | 两名玩家开黑战绩与胜率分析 |
| `/历史段位`（`/历届段位`） | 所有人 | 历史天梯段位记录 |
| `/快速强度`（`/快速强度指数`）、`/竞技强度`（`/竞技强度指数`） | 所有人 | 对应模式的强度指数评估 |
| `/快速英雄云图`（`/快速云图`）、`/竞技英雄云图`（`/竞技云图`） | 所有人 | 指定赛季英雄使用率云图 |
| `/获取图片`（`/取图`、`/ow取图`、`/ow获取图片`） | 所有人 | 补发因超时未送达的最近一张图片 |

### 生态资讯

| 指令（别称） | 权限 | 说明 |
| :--- | :--- | :--- |
| `/获取段位分布` | 所有人 | 全服段位与英雄数据分布 |
| `/banpick`（`/全英雄排行`） | 所有人 | 本周英雄选禁排行 |
| `/mappick` | 所有人 | 当前赛季地图池与轮换 |
| `/商店`（`/ow商店`） | 所有人 | 今日精选商店在售皮肤 |
| `/皮肤搜索 [关键词]` | 所有人 | 按关键词搜索上架皮肤 |
| `/ow赛事`（`/赛事`） | 所有人 | 职业赛事对阵与赛程 |
| `/ow活动`（`/活动`） | 所有人 | 限时活动公告 |
| `/ow更新 [latest/small/big]`（`/版本更新`） | 所有人 | 外服更新日志 |
| `/威能 [英雄名]` | 所有人 | 英雄威能数据图 |
| `/ow英雄 [英雄名]` | 所有人 | 英雄 Pick 率历史走势 |
| `/ow百科 [英雄名]`（`/英雄百科`、`/ow英雄百科`、`/百科`） | 所有人 | 英雄百科卡，追加问题生成问答卡 |
| `/英雄对比 [战网ID1] [战网ID2] [英雄]`（`/ow英雄对比`） | 所有人 | 两名玩家指定英雄核心指标对比 |

### 排行榜

| 指令（别称） | 权限 | 说明 |
| :--- | :--- | :--- |
| `/省榜 [省份] [位置]`（`/排行`） | 所有人 | 位置支持 `tank` / `dps` / `healer` / `open` |
| `/绝活榜 [省份] [英雄]`（`/英雄省榜`） | 所有人 | 指定地区单英雄专精榜 |

### AI 趣味

| 指令（别称） | 权限 | 说明 |
| :--- | :--- | :--- |
| `/ow是区吗 [战网ID] [局数1~25]`（`/是区吗`） | 所有人 | 判定是不是「区」；自定义局数仅白名单/管理员，白名单免二次确认。分级冷却默认关闭，可在配置开启 |
| `/ow是区吗结果`（`/是区吗结果`） | 所有人 | 取回上次判定书图片 |
| `/ow开庭`（`/开庭`） | 白名单 / 管理员 | 电竞法庭式单局审理（测试阶段） |
| `/ow开庭结果`（`/开庭结果`） | 所有人 | 取回上次判决书图片 |
| `/ow猜猜`（`/猜猜`、`/ow猜`） | 所有人 | 猜猜题，题面逐张放出后揭晓答案 |
| `/owAI检测`（`/AI检测`） | 所有人 | 检测「是区吗」所用 LLM 接口是否连通 |

### 群组管理

| 指令 | 权限 | 说明 |
| :--- | :--- | :--- |
| `/群设置` | 所有人 | 查看本群功能配置状态 |
| `/群设置 提示 开\|关` | 群主 / 群管理员 | 每用户每日首次指令显示等待提示，后续直接出结果 |
| `/群设置 追加提示 开\|关` | 群主 / 群管理员 | 错误消息追加「请手动@机器人或点击快捷指令」，默认开启 |
| `/全量适配开 [昵称]` | 群主 / 群管理员 | 开启 @昵称模式：`@机器人昵称 指令` 触发 |
| `/全量适配开完全匹配` | 群主 / 群管理员 | 开启直接匹配模式：直接发指令触发，无需 @ |
| `/全量适配关` | 群主 / 群管理员 | 关闭本群全量适配 |

### 管理员

| 指令 | 权限 | 说明 |
| :--- | :--- | :--- |
| `/维护 [内容]`、`/维护 取消` | Bot 管理员 | 开启后数据查询指令统一返回指定内容（`/owhelp`、`/绑定`、`/群设置` 不受影响） |
| `/ow违禁封禁 [用户ID] [指令名]`、`/ow违禁解封 [用户ID] [指令名]` | Bot 管理员 | 封禁/解封某用户指定指令 12 小时；违规图片被平台拦截时会自动触发封禁 |
| `/ow连接测试` | Bot 管理员 | 测试后端连通性，返回 `/healthz` 原始响应 |
| `/ow部署状态` | Bot 管理员 | 查看接入模式、运行状态、监听地址、后端目录、git 版本、进程状态 |

<details>
<summary>一键部署与后端运维（仅 auto 模式，6 项）</summary>

| 指令 | 说明 |
| :--- | :--- |
| `/ow部署` | 一键部署后端：代码获取 → 建虚拟环境 → 装依赖 → 生成配置 → 启动 → 健康检查。首次必执行 |
| `/ow更新后端` | 拉取最新后端代码并重启，用于跟进上游 Overstats 更新 |
| `/ow停止后端`、`/ow重启后端` | 停止 / 重启后端进程；改完后端配置需重启才生效 |
| `/ow部署日志` | 最近 50 行后端实时输出 |
| `/ow后端日志` | auto：持久化日志最新 30 条；manual：读取「后端日志文件路径」配置项所指定文件的最后 10 行 |

</details>

<details>
<summary>后端卸载（仅 auto 模式，5 项）</summary>

| 指令 | 说明 |
| :--- | :--- |
| `/ow卸载后端` | 预览卸载影响：目录、磁盘占用、运行中进程、将被删除的数据库文件 |
| `/ow卸载后端执行确认` | 删除后端代码目录（含数据库）与虚拟环境 |
| `/ow卸载后端执行仅代码` | 仅删代码目录（含数据库），保留虚拟环境 |
| `/ow卸载后端执行仅venv` | 仅删虚拟环境，保留代码 |
| `/ow卸载后端执行强制` | 进程停不掉时强制杀进程后再删除 |

</details>

## 三、配置

在 AstrBot WebUI 的插件详情页 → 设置里修改，除「后端接入模式」外均即时生效。两种接入模式二选一：

- **独立链接（manual，默认）**：自己部署 Overstats 后端，插件通过 API 地址接入。需要后端端口（默认 `18080`）对 AstrBot 所在服务器可访问；要让其它机器访问，需把后端配置里的监听地址改为 `0.0.0.0` 并放行防火墙端口。
- **一键托管（auto）**：插件自动部署并管理后端，无需自己搭环境。需要服务器已安装 `git` 并在 PATH 中；先在配置里填好「大神账号配置」的 `role_id` 与 `token`（获取方式见 [Overstats Faststart.md](https://github.com/Zzzzzzouhang/Overstats/blob/main/Faststart.md)），再到群里执行 `/ow部署`。

> auto 模式下改完后端相关配置（端口、账号、AI 等）需执行 `/ow重启后端` 或 `/ow部署` 才会生效。

### 基础（4 项）

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 后端接入模式（`deploy_mode`） | string | `manual` | `manual`=独立链接（自行部署后端），`auto`=一键托管（插件自动部署并管理）。切换后需重载插件。 |
| Overstats API 地址（manual 模式使用）（`overstats_api_url`） | string | `http://127.0.0.1:18080/api/v2` | manual 模式的后端 API 地址；未开启专属地址分流时所有指令都走这里。 |
| Overstats API 地址 2（manual 模式可选）（`overstats_api_url_2`） | string | — | 第二个后端地址（可选），可作「是区吗」专属节点。 |
| Overstats API 地址 3（manual 模式可选）（`overstats_api_url_3`） | string | — | 第三个后端地址（可选）。 |

<details>
<summary>多后端分流与白名单（6 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 是区吗走专属后端地址（`shiqu_dedicated_address_enabled`） | bool | `false` | 开启后所有「是区吗」指令只发往专属地址，其余指令仍走主地址（仅 manual）。 |
| 是区吗专属地址选择（`shiqu_dedicated_address`） | string | `second` | 专属地址选择：`second` / `third` / `main`。 |
| 特权独立后端地址开关（`privileged_backend_enabled`） | bool | `false` | 开启后白名单群/个人与 Bot 管理员的指令发往独立后端，与普通用户流量隔离（仅 manual）。 |
| 特权独立后端地址（`privileged_backend_url`） | string | — | 特权独立后端地址；留空回退主地址。 |
| 群白名单（`group_whitelist`） | list | `[]` | 白名单群：跳过权限拦截、免「是区吗」二次确认、可自定义局数。QQ 官方机器人需填群 openid 而非群号。 |
| 个人白名单（`user_whitelist`） | list | `[]` | 白名单用户 ID 列表，待遇同上。 |

</details>

<details>
<summary>指令行为与限流（5 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 直接消息处理（`direct_message_handling_enabled`） | bool | `true` | 是否识别群内直接发送的内容（真实 @机器人 时的战网 ID、单局数字等；私聊直接识别）。 |
| 未匹配指令返回快速指南（`unmatched_cmd_guide_enabled`） | bool | `false` | 未匹配到指令时回复一条快速指南。 |
| 全量适配昵称兜底（`full_adaptation_nickname`） | string | — | @昵称模式的昵称兜底值；留空则需先真实 @一次机器人以自动获取。 |
| 指令并发控制（`cmd_concurrency`） | text | 见说明 | 指令并发控制（JSON）：`per_user_max` 单用户上限、`light_max` 轻指令全局容量、`heavy_max` 重指令（是区吗/开庭）容量，容量 `0`=不限。默认 `per_user_max`=2、`light_max`=0、`heavy_max`=10。超出即拒绝、不排队；改完热生效。 |
| 后端日志文件路径（/ow后端日志 输出该文件最后 10 行）（`backend_log_extra_file`） | string | — | manual 模式下 `/ow后端日志` 读取的日志文件路径（输出最后 10 行），建议绝对路径。 |

</details>

<details>
<summary>图片发送（6 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 图片是否保存本地后再发送（`save_image_locally`） | bool | `false` | 生成的图片先落本地再发送（关闭则直接投递）。 |
| 图片走 URL 直传（实验功能）（`image_url_upload_enabled`） | bool | `false` | 图片改用 URL 直传（实验功能，需配好下方直传服务）。 |
| 图片直传服务监听地址（`media_url_server_host`） | string | `0.0.0.0` | 直传服务监听地址。 |
| 图片直传服务端口（`media_url_server_port`） | int | `18357` | 直传服务端口。 |
| 图片直传服务公网地址（`media_public_base_url`） | string | — | 直传服务的公网地址，外网访问时必填。 |
| 图片直传链接有效期（秒）（`media_url_ttl`） | int | `900` | 直传链接有效期（秒），过期后图片失效。 |

</details>

<details>
<summary>AI 趣味：是区吗 / 开庭（7 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 是区吗分级配置（JSON）（`shiqu_cd_map`） | text | 见说明 | 分级冷却与默认局数（JSON）：`normal` / `whitelist` / `admin` 冷却秒数、`match_count` 默认局数、`normal_enabled` 是否对普通用户启用冷却（默认关闭）。 |
| 是区吗 LLM API Base URL（`shiqu_llm_api_base`） | string | — | 是区吗/开庭所用 LLM 的 API Base URL。 |
| 是区吗 LLM API Key（`shiqu_llm_api_key`） | string | — | LLM API Key。 |
| 是区吗 LLM 模型名（`shiqu_llm_model`） | string | — | LLM 模型名。 |
| 是区吗 LLM 流式传输（`shiqu_llm_stream`） | bool | `true` | 是否使用流式请求。 |
| 是区吗 LLM 单次请求超时（秒）（`shiqu_llm_timeout_seconds`） | int | `300` | 单次请求超时（秒）。 |
| 是区吗 LLM 失败重试次数（`shiqu_llm_retry`） | int | `0` | 失败重试次数。 |

</details>

<details>
<summary>AI 锐评（5 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| AI 分析 Base URL（`analysis_base_url`） | string | — | 锐评接口 Base URL。 |
| AI 分析 API Key（`analysis_api_key`） | string | — | 锐评接口 API Key。 |
| AI 分析模型名（`analysis_model`） | string | — | 锐评模型名。 |
| AI 锐评人设提示词（`analysis_persona_prompt`） | text | 见说明 | 锐评人设提示词，决定点评口吻；默认已内置一套人设。 |
| AI 分析代理（`analysis_proxy`） | string | — | 访问锐评接口所用代理。 |

</details>

<details>
<summary>单局详细 AI 锐评（4 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 自动 AI 锐评开关（`ai_review_auto_enabled`） | bool | `false` | 「单局详细」自动附加 AI 锐评。 |
| AI 锐评每日限次开关（`ai_review_limit_enabled`） | bool | `true` | 是否限制每人每日锐评次数。 |
| AI 锐评每日重置时刻（`ai_review_reset_hour`） | int | `4` | 每日限次的重置时刻（0–23 时）。 |
| AI 锐评每日上限次数（`ai_review_daily_limit`） | int | `3` | 每日上限次数。 |

</details>

<details>
<summary>【AUTO】后端服务（5 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 后端仓库地址（`backend_repo_url`） | string | `https://github.com/Zzzzzzouhang/Overstats.git` | 后端仓库地址，部署/更新时用于 git clone 与 git pull。 |
| 后端监听地址（`backend_host`） | string | `127.0.0.1` | 后端监听地址；外网访问需改为 `0.0.0.0`。 |
| 后端监听端口（`backend_port`） | int | `18081` | 后端监听端口。 |
| 插件加载时自动启动后端（`auto_start_on_boot`） | bool | `false` | 插件加载时自动启动后端（首次部署仍需执行 `/ow部署`）。 |
| 流式响应（`use_stream_response`） | bool | `true` | 后端是否使用流式响应。 |

</details>

<details>
<summary>【AUTO】大神账号与限流（11 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 大神账号配置（`dashen_accounts`） | template_list | — | 大神账号列表（每项 `name` / `role_id` / `token`），auto 模式必填至少一个。 |
| 批量账号配置（文本）（`dashen_accounts_bulk`） | text | — | 批量账号配置（文本），账号较多时用它替代逐条添加。 |
| 大神 DTS 年份（`dashen_dts`） | int | `2026` | 大神接口 DTS 年份。 |
| 大神 server（`dashen_server`） | int | `1` | 大神服务区服编号。 |
| 当前赛季（`dashen_current_season`） | int | `24` | 当前赛季编号。 |
| 历史起始赛季（`dashen_history_start_season`） | int | `15` | 历史数据查询起始赛季。 |
| 国服英雄榜单赛季（`ow_hero_leaderboard_cn_season`） | int | `4` | 国服英雄榜单赛季。 |
| 单账号每秒最大请求数（`dashen_account_max_requests_per_second`） | int | `5` | 单账号每秒最大请求数。 |
| 限流窗口（秒）（`dashen_account_rate_limit_window_seconds`） | float | `1.0` | 限流统计窗口（秒）。 |
| 账号失败冷却（秒）（`dashen_account_failure_cooldown_seconds`） | int | `60` | 账号失败后的冷却时间（秒）。 |
| 最大并发请求数（`dashen_max_concurrent_requests`） | int | `2` | 全局最大并发请求数。 |

</details>

<details>
<summary>【AUTO】代理与资源（5 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 网易大神国际代理（`dashen_international_proxy`） | string | — | 大神接口国际代理地址。 |
| 补丁说明使用国际代理（`patch_notes_use_international_proxy`） | bool | `false` | 拉取外服补丁说明时是否走国际代理。 |
| 补丁说明国际代理地址（`patch_notes_international_proxy`） | string | — | 补丁说明专用代理地址。 |
| OW 赛事 API Key（`ow_esports_api_key`） | string | — | PandaScore 赛事接口 Key，赛事类指令需要。 |
| OW 猜测资源目录（`ow_guess_asset_root`） | string | `ow_guess_assets` | 「ow猜猜」题面资源目录。 |

</details>

<details>
<summary>GitHub 加速（4 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| 是否启用 GitHub 加速（`github_proxy_enabled`） | bool | `false` | 克隆/更新后端时是否走 GitHub 加速。 |
| 自定义 GitHub 加速地址（`github_proxy_custom`） | string | — | 自定义加速地址，填写后优先使用。 |
| GitHub 主加速地址（`github_proxy_primary`） | string | `https://gh.llkk.cc/` | 主加速地址。 |
| GitHub 备加速地址（`github_proxy_fallback`） | string | `https://gh-proxy.com/` | 备用加速地址，主地址失败时使用。 |

</details>

<details>
<summary>数据存储（2 项）</summary>

| 配置项 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| SQLite 数据库路径（是区吗/开庭日志 & 性能监控用）（`sqlite_db_path`） | string | — | 留空自动选择位置。 |
| 数据库写入（`enable_database_write`） | bool | `true` | 是否允许写入数据库。 |

</details>

## 四、其它

- 后端不是本插件：查询能力由 [Overstats](https://github.com/AddOneSecondL/Overstats) 提供，本仓库配套的是 [Zzzzzzouhang/Overstats](https://github.com/Zzzzzzouhang/Overstats) 优化版（查询更快、渲染更全）。
- **别卸载错东西**：AstrBot 插件卸载会删掉整个插件数据目录（后端代码、虚拟环境、临时图片、群组配置全没）；`/ow卸载后端` 只删后端资源，插件其余功能与数据保留。推荐流程：`/ow卸载后端` 预览 → `/ow卸载后端执行确认` → 再到管理面板卸载插件。卸载不可逆，数据库删了无法恢复。
- 自测指令 `/多图测试`、`/单图测试` 等用于部署后验证图片渲染链路，日常无需使用。
- 本插件主要代码由 AI 协作完成，遇到异常欢迎提 Issue。
- 鸣谢：[AddOneSecondL/Overstats](https://github.com/AddOneSecondL/Overstats) 提供后端服务，[AstrBot](https://github.com/AstrBotDevs/AstrBot) 提供机器人开发生态。
