# AGENTS.md — astrbot_plugin_overwatch_stats

> 本文件是任何 AI 编码代理（agent）进入 **AstrBot 插件项目** 时的**必读入口**：身份、必须遵守的硬规则、细则索引。规范正文按主题外置在 `agent-docs/`，**动手前按索引读对应页**（不在自动注入范围内，`read` 打开）。
> 适用项目：本仓库 `astrbot_plugin_overwatch_stats`（插件标识 `XTsat/astrbot_plugin_overwatch_stats`，显示名「守望先锋国服数据查询」）——守望先锋国服战绩查询插件。
>
> **模板版本**：v0.4.2（2026-12-04） —— 本行标记本文件对应的 `astrbot-plugin` 模板版本。回填项目内容时**不要改动本行**；只有从上游合并到新版本时才把它更新为合并到的版本。
> **来源**：本文件是 [agent-templates](https://github.com/XTsat/agent-templates) 的 `templates/astrbot-plugin/AGENTS.md` 副本，最新版见该仓库 `main` 分支。
> 用户说「更新 AGENTS」时：拉取来源模板最新版 → 跑上游 `tools/sync-check.sh <本项目路径>` 拿缺失清单（版本号一致 ≠ 正文齐全，核对同目录 `check-anchors.txt`）→ 与本地逐节比对（**含 `agent-docs/` 各细则页**）→ 合并（保留本项目已回填的插件名、命令前缀、目录结构与项目特有约定）→ 展示 diff 与改动清单，等用户确认后落盘，并把头部「模板版本」改为合并到的版本。**`agent-docs/` 必须整个带走**——缺页 = 那一类规则静默失效。**禁止整文件覆盖**。

---

## 1. 项目概览

AstrBot 插件是 `Star` 子类 + 装饰器（指令组、事件监听、过滤器）；新建项目优先单文件，复杂再分层。文件清单与目录树见 [`agent-docs/structure.md`](agent-docs/structure.md)。

**本项目**：`astrbot_plugin_overwatch_stats`（显示名「守望先锋国服数据查询」），守望先锋国服数据查询插件——把战绩查询结果渲染成图片，并附带一套一键部署子系统。版本号唯一来源是 `metadata.yaml` 的 `version`。本仓库是上游 [`Zzzzzzouhang/astrbot_plugin_overstats`](https://github.com/Zzzzzzouhang/astrbot_plugin_overstats) 的 fork，上游同步与本地改动并存时以本文件第 10 节为准。

## 2. 目录结构与架构

两种架构风格的取舍、各层职责、新增常量与配置项的落点见 [`agent-docs/structure.md`](agent-docs/structure.md)。硬约束：依赖方向单向（`main.py → core → utils / domain`），`domain` 不依赖任何人。

**本项目实际分层**（多文件风格，真实目录树见 [`agent-docs/structure.md`](agent-docs/structure.md) 的「本项目实际结构」）：

- `main.py` —— `Star` 子类本体：全部 `@filter.command` 注册、事件监听、生命周期与消息派发
- `core/` —— `domain/`（纯策略与数据定义，无内部依赖）、`service/`（编排：并发槽位、图片缓存、对局上下文、回复提示）、`platform/`（AstrBot / QQ / 媒体 URL 适配）
- `features/` —— 各功能 handler 的具体实现（players、charts、summary、court、guess、wiki、binding、config、info、admin），由 `main.py` 的指令调用
- `deploy/` —— 一键部署子系统：`ops/`（venv、git、进程、卸载、配置写入）、`ow/`（数据监控、后端指标、时区与球场数据）
- `views/dashboard/` —— 唯一的 WebUI 页面「守望先锋数据查询」：`总览` / `战网绑定` 两个 tab 共用一套导航、配色与 bridge（页面从旧的 `pages/dashboard/` 整目录迁来；**`views/` 存在时宿主只认 `views/`，两处各留一份会让旧页面静默消失**）

依赖方向：`main.py → features / core`，`core.platform` 只被 `core.service` 与 `main.py` 使用，`core.domain` 不依赖任何内部模块；`deploy/` 自成子系统，**禁止反向 import `main`**。

## 3. 技术栈与依赖

Python **3.12+**（AstrBot ≥ v4.14.7 的运行要求）。依赖只进 `requirements.txt`、复杂依赖惰性 import；禁止无关依赖，禁止把日志库写进 `requirements.txt`。细则见 [`agent-docs/code.md`](agent-docs/code.md)。

## 4. 核心代码规范

硬规则（不可让步，细则见 [`agent-docs/code.md`](agent-docs/code.md)）：

- **日志唯一来源** `from astrbot.api import logger`：禁止 `import logging` / `logging.getLogger(...)`（含「SDK 缺失时退回标准库」这类降级分支），禁止 `loguru` 等第三方日志库；**禁止给宿主 logger 挂/摘 Handler**（`addHandler` / `removeHandler`，含 `logging.Handler` 子类）——要拿日志做统计只能在自己上报点显式调用监控接口。日志必须带 `[astrbot_plugin_overwatch_stats]` 前缀。**存量代码同样受检**：不因「历史遗留 / fork 带进来的旧写法」豁免，跑 `tools/sync-check.sh <项目路径>` 的「代码」栏，`❗日志存量` 即不合格。
- **类型**：函数签名全量注解；禁止 `Any`；禁止 `# type: ignore`。
- **并发**：禁止阻塞事件循环；渲染/计算重活走 `asyncio.to_thread` 或子进程。
- **视图**：页面对后端只走 bridge，禁止裸 `fetch` / `new EventSource`（沙箱 iframe 里必然 401）。
- **错误**：外部 IO 必须 try/except 并记录日志；禁止静默吞异常、禁止空 `except: pass`。
- **模型调用**：取 Provider 走「异步优先、同步回退」；`text_chat` 失败（超时 / 取不到模型 / 不支持图像）**禁止静默当作成功或放行**，必须显式报错或按配置降级；独立问答要隔离会话（`contexts=[]`）。细则见 [`agent-docs/llm.md`](agent-docs/llm.md)。

> ✅ **存量已清零**：`main.py`、`features/*`、`core/*`、`deploy/*` 全部已迁移到 `from astrbot.api import logger`，仓库里不再有 `import logging` / `logging.getLogger` / `logging.Handler`。上架安全检查把这条当硬性规则卡（不是建议），新代码与改动照上面写，别再引入标准库 logging。

命名、类型细节、注释、错误处理与降级、并发写法、回复消息、权限、指令注册示例、配置读取模式：见 [`agent-docs/code.md`](agent-docs/code.md)；PR 描述另见 [`agent-docs/notes.md`](agent-docs/notes.md)。

## 5. 配置与数据文件

- `metadata.yaml` 的字段、`category` 市场分类、改动后的同步动作：见 [`agent-docs/metadata.md`](agent-docs/metadata.md)。
- `_conf_schema.json` 的字段格式、分组与折叠、默认值：见 [`agent-docs/config.md`](agent-docs/config.md)。
- **schema 是扁平字典**：顶层 key 即配置项 key，禁止 `fields`/`schemaVersion` 之类自造外壳——套错外壳 = 一个配置项都不生成，也不报错。
- **本项目 schema 用 `object` 分组**：顶层四组 `基础` / `输出` / `数据` / `高级`（`数据`、`高级` 下各再分小节），只为 WebUI 面板可读；分组不是外壳，不要用 `fields` 之类的自造结构。插件初始化时由 `core/domain/config.py` 的 `flatten_config()` 拍平成叶子 key，业务代码一律 `self.config.get('<叶子 key>', 默认值)`——新增配置项只需放进对应分组，读取方式不变。
- **用户数据只能落插件数据目录** `astrbot/data/plugin_data/<插件名>/`（`StarTools.get_data_dir()`）；**禁止写进插件自身目录**——更新/重装会覆盖插件目录，数据直接丢。
- 新增或修改配置项必须**三处同步**：`_conf_schema.json` + 代码读取 + README 配置表。
- 让用户选模型用 `_special: "select_provider"`，**留空 = 当前会话的对话模型**；解析见 [`agent-docs/llm.md`](agent-docs/llm.md)。
- 依赖新版才有的字段或能力（如 `views` 的 ChatUI target）时，必须在 `metadata.yaml` 的 `astrbot_version` 写下限——旧版对未知字段**静默忽略**，填了不生效且不报错。
- **页面显示名**：独立插件页的侧边栏 / 悬停卡片 / 详情页标题只认 `metadata.yaml` 的 `views[].title`，**不声明就回落成页面目录名**；目录名不像给人看的名词时声明一条最小 `views`（`name` 必须等于目录名）。`views` 自 AstrBot 4.30.0 起才被读取，更早版本静默回落、页面与功能照常，属纯显示降级，不必因此抬高 `astrbot_version`。细则见 [`agent-docs/metadata.md`](agent-docs/metadata.md)。

## 6. 指令注册与命令清单

指令组 / 子命令 / 事件监听的注册示例、README 命令表格式：见 [`agent-docs/code.md`](agent-docs/code.md)。硬约束：**管理类命令必须加** `@filter.permission_type(filter.PermissionType.ADMIN)`。**LLM 工具不继承命令权限**：把功能注册成 `@filter.llm_tool` 时，写操作必须在函数体内自己 `event.is_admin()` 判权，细则见 [`agent-docs/llm-tools.md`](agent-docs/llm-tools.md)。

- **本项目禁写裸指令**：所有指令挂在 `ow` 指令集下（`@filter.command_group("ow")` → `@ow_root.command(...)`；管理走 `@ow_admin.command(...)`，群配置走 `@ow_group.command(...)`），**不注册别名**——裸指令与别称是与其它插件撞车的唯一来源。新增指令 = 在对应组里加一个子指令，并同步 `_ensure_full_cmd_map` / `_ADMIN_CMD_NAMES` 与 README 指令表。

## 7. 文档维护规范（强制）

**未同步 `README.md` 与 `CHANGELOG.md` = 任务未完成。** 细则按主题外置，动手前读对应页：

| 你要做的事 | 先读 |
|---|---|
| 写 / 改 `CHANGELOG.md`（流程、写作硬标准、版本号时机） | [`agent-docs/changelog.md`](agent-docs/changelog.md) |
| CHANGELOG 分组格式、加粗、破坏性标记、老版本折叠 | [`agent-docs/changelog-format.md`](agent-docs/changelog-format.md) |
| 写 / 改 `README.md`（写作视角、表头与四大板块、双语） | [`agent-docs/readme.md`](agent-docs/readme.md) |
| 写 / 改 `metadata.yaml`（`category` 分类等） | [`agent-docs/metadata.md`](agent-docs/metadata.md) |
| 写 / 改 `_conf_schema.json`（字段、分组折叠） | [`agent-docs/config.md`](agent-docs/config.md) |
| 写 / 改 `views/`（bridge、沙箱、配色、i18n） | [`agent-docs/views.md`](agent-docs/views.md) |
| 写代码（命名、日志、并发、指令、配置读取） | [`agent-docs/code.md`](agent-docs/code.md) |
| 调用大模型 / Provider（取模型、text_chat、流式、多模态、失败语义） | [`agent-docs/llm.md`](agent-docs/llm.md) |
| 让模型调用插件功能（`@filter.llm_tool`、工具描述、权限、命名冲突） | [`agent-docs/llm-tools.md`](agent-docs/llm-tools.md) |
| 定目录结构、分层、新文件放哪 | [`agent-docs/structure.md`](agent-docs/structure.md) |
| 写 PR 描述 | [`agent-docs/notes.md`](agent-docs/notes.md) |
| 提交信息（type / scope / subject / 正文 / 粒度）、版本号与验证 | [`agent-docs/commit.md`](agent-docs/commit.md) |
| 收尾自查（每次改动 / 提交前 / 按需） | [`agent-docs/checklist.md`](agent-docs/checklist.md) |

> **CHANGELOG 硬标准（写在这里，不必翻页）**：每条必须能回答「使用者手上的版本到这个版本，他**感知到**什么不同」。出现类名/函数名/模块名、文件路径、源码后缀、缓存与并发策略、日志埋点、重构或依赖升级 = **不合规——格式再对也不合规**。纯内部改动不记入。逐条判据、正反例与 30 秒自检见 [`agent-docs/changelog.md`](agent-docs/changelog.md) 的「写作硬标准」。

**多会话并行**：改 `CHANGELOG.md` / `README.md` 这类共享文件前必须先读取当前内容，只做定位式追加，**严禁整文件覆盖**（会盖掉他人条目）。完整协议见 [`agent-docs/changelog.md`](agent-docs/changelog.md) 的「多会话并行开发」节——**该文件缺失时本句只是残缺提醒，协议本身失效**（上表任一文件缺失同理，`agent-docs/` 须整个带走）。

## 8. 提交与发布流程

- **功能完整做完就主动展示提交方案**：任务目标全部达成、验证命令跑通、README / CHANGELOG 已同步、改动可单独描述与回滚时，**不等用户先开口**：待提交文件清单 + `git diff --stat` + **2–3 个候选提交标题**（注明侧重并标出推荐项）。
- **功能未完整就不提提交**：中间态、验证未过、有未完成子项或待用户拍板取舍时，只汇报进度与下一步，不提示提交、也不问「要不要提交」；禁止用「需要提交的话告诉我，我给候选提交标题」被动等待。判定口径见 [`agent-docs/commit.md`](agent-docs/commit.md)「何时展示提交方案」。
- **用户选定标题（或自拟并确认）后才 commit**；**禁止自动推送**：commit 后停手汇报，不得顺势 push；推送须复述用户本轮原话、展示待推提交（hash + 标题）与目标分支/tag，取得本轮确认后才推；授权一次性，不延续（确认 commit ≠ 授权 push）。
- **版本号只在准备发布时递增**：日常提交不碰 `metadata.yaml` 的 `version`；一次发版汇总多个提交后才确认版本号，并把 README 徽章、i18n 等辅助位置同步到同一新号。
- **测试默认不写**：不主动新建测试文件、不为每次改动补测试、不把测试当提交门槛——只有用户明确要求「写测试 / 加单测」时才写。**禁止为「防止某实现被改回去」写测试**锁死内部细节（函数名、日志字符串、私有结构），那会让正常重构变红；验证靠 `python -c "import main"` 与格式检查跑通，不靠断言实现。
- 提交信息的内容标准（各 type 用法、scope、subject 长度、正文与 footer、提交粒度、正反例）、SemVer 档位与提交前验证命令见 [`agent-docs/commit.md`](agent-docs/commit.md)。

## 9. 最终检查清单

三档清单（每次改动完成时 / 提交前 / 按需）见 [`agent-docs/checklist.md`](agent-docs/checklist.md)。每次收尾至少自查三条：日志来源只有 `astrbot.api`、README 与 CHANGELOG 已同步、`python -c "import main"` 无语法错误。

## 10. 本项目特有约定

以下几处是本仓库与模板标准形态的差异，改动时以本节为准（本节由回填产生，追加在末尾，不改动上游章节编号）。

- **`agent-docs/` 是规范，`docs/` 是项目文档**：模板细则页全部在 `agent-docs/`（随模板合并而来，不要往里写项目内容）；`docs/` 只放本项目自己的说明文档（当前只有 `Faststart.md`——怎么拿 `role_id` 和 `token`，被 README、`features/login.py`、`_conf_schema.json` 的 hint 引用，**移动或改名要三处同步**）。
- **并发槽位异常必须同模块树导入**：`SlotRejected` 与 `CommandConcurrencyService` 必须从同一模块树（`.core.domain` / `.core.service`）导入，**禁止经 `deploy/ops` 等门面中转**——经顶层 `core.` 绝对导入会得到另一份模块树的同名类，`except SlotRejected` 永远匹配不到，拒绝异常会逃逸到 AstrBot（表现为回复 `:(`）。
- **双分支导入兜底**：所有跨包导入保留 `try: from .x import ...` / `except ImportError: from x import ...` 两套分支，插件可能以顶层模块形式被加载；新增跨包 import 时照此写，不要只留相对导入。
- **`deploy/` 自成一界**：一键部署子系统只接受「插件数据目录 + config + context」三样输入，**禁止 import `main`**，也不要让 `main.py` 反向依赖 `deploy` 的内部实现（只通过 `DeployManager` 门面）。
- **数据落盘位置**：统一 `get_astrbot_data_path()/plugin_data/<plugin_name>/`（见 `main.py` 的 `plugin_data_dir`），临时图片在该目录下的 `temp/`；禁止写插件自身目录。
- **本仓库没有 `requirements.txt`**：运行时依赖由 AstrBot 宿主环境提供（`aiohttp`、`astrbot.api` 等），新增第三方依赖前先确认宿主已装，确认要引入再补 `requirements.txt`。
- **`metadata.yaml` 口径**：`name` 必须与仓库目录同名（`astrbot_plugin_overwatch_stats`），`author` 为本仓库作者（`XTsat`），市场身份是 `XTsat/astrbot_plugin_overwatch_stats`——改 `author` / `name` 等于换插件身份，老用户更新会断、用户数据目录也会变，非发版不要动。`category` 固定 `game`，`tags` 走全量单概念口径；`astrbot_version` 与 `support_platforms` **暂不声明**（未经逐版本实测，填错会把用户拦在加载前），不要为了字段齐全去估填。
- **插件 Web API 的方法列表一旦发布就别改**：`ctx.register_web_api(route, handler, methods, desc)` 按「路由 + 方法列表」去重，只有完全相同的 `methods` 才会原地替换；把 `['GET']` 改成 `['GET','POST']` 会变成**新增一条**，而匹配时先命中旧条目——旧实例的处理器会一直挡在新实现前面（表现为热重载后「改了没生效」），只有进程重启才清空。新增写操作请**开新路由**（如 `binding/import`），不要往既有路由上加方法。
- **监控面板的错误日志靠显式上报，不靠抓日志**：`deploy/ow/monitor.py` 的 `MonitorCollector.record_error()` 是写入入口，由 `main.py` 的 `_report_monitor_error()`（后端请求失败、指令执行异常）与 `features/players.py`、`features/guess.py` 的失败出口调用。不要为了「自动收集错误」再给 astrbot logger 挂钩子——上架规则禁止，且会污染宿主的日志链路。
- **上游是第三方仓库**：本仓库 fork 自 `Zzzzzzouhang/astrbot_plugin_overstats`，合并上游时保留本节约定，不要把上游写法当成新规范来源。
