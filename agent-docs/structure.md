# 目录结构与架构

> 本文件是 [`../AGENTS.md`](../AGENTS.md) 的细则页：核心文件清单、标准目录树、两种架构风格与各层职责。
> 不在自动注入范围内，需要时用 `read` 打开。

---

## 核心文件清单

| 文件 | 必选 | 职责 |
|------|------|------|
| `main.py` | ✅ | 插件主体，全部后端逻辑 |
| `metadata.yaml` | ✅ | 插件元数据（字段规则见 [`metadata.md`](metadata.md)） |
| `_conf_schema.json` | ✅ | WebUI 配置 Schema（见 [`config.md`](config.md)） |
| `README.md` | ✅ | 中文文档 |
| `CHANGELOG.md` | ✅ | 变更日志 |
| `logo.png` | ✅ | 插件图标（1:1，推荐 256×256） |
| `LICENSE` | 可选 | 仅在用户明确指定许可证时创建 |
| `requirements.txt` | 可选 | 运行时依赖 |
| `.gitignore` | 可选 | Git 忽略规则 |
| `.astrbot-plugin/` | 可选 | i18n 目录（`i18n/<locale>.json`） |
| `views/` | 可选 | WebUI 视图（原生 JS + bridge，见 [`views.md`](views.md)） |
| `agent-docs/` | ✅ | **模板细则页**（随模板复制而来，不是项目文档）；项目自己的额外文档另放 `docs/` |

## 项目结构

插件以目录形式存放于 AstrBot 的 `data/plugins/` 目录下，目录名即插件名（AstrBot 4.x；`addons/` 是 3.x 旧路径，已废弃）。

```
astrbot_plugin_xxx/
├── main.py                 # 全部后端逻辑（单文件优先，复杂项目可拆分为多文件）
├── metadata.yaml           # 插件元数据
├── _conf_schema.json       # 插件配置 Schema
├── CHANGELOG.md            # 变更日志
├── README.md               # 中文文档
├── LICENSE                 # 许可证（可选，用户明确指定时才创建）
├── logo.png                # 插件图标
├── requirements.txt        # 运行时依赖
├── .gitignore
├── .astrbot-plugin/i18n/   # 可选：插件 i18n（zh-CN.json / en-US.json：metadata / config / views）
└── views/<view>/           # 可选：WebUI 可视化视图（原生 JS + bridge，零构建）
    ├── index.html          # 唯一入口（AstrBot 只认这个文件名）
    ├── app.js              # 外部 type="module" 脚本（不用内联脚本）
    ├── style.css           # 主题变量 + 组件样式
    └── assets/             # 相对路径引用的静态资源
```

## 架构倾向

AstrBot 插件有两种主流架构风格，**新建项目时二选一，全程保持一致**：

| 风格 | 适用场景 |
|---|---|
| **单文件** | 逻辑简单（< 1500 行） |
| **分层多文件** | 逻辑复杂，需模块化 |

**单文件风格**：

- 所有逻辑在 `main.py` 一个文件中，通过注释分隔条组织：`# 内部工具方法 → # Web API → # 数据持久化 → # 执行与调度 → # 聊天命令 → # 生命周期`
- 新增方法按职责放入对应分区

**分层多文件风格**：

- 依赖方向严格单向：`main.py → core → utils / domain`；`utils → domain`；`domain` 不依赖任何人
- `domain/`：数据定义层（constants、config、schemas），最底层，无内部依赖
- `utils/`：通用工具层（font、image、hash 等），禁止 import core/ 或 main
- `core/`：核心业务层（analyzer、renderer、worker），纯 Python 逻辑
- 新增常量 → 放 `domain/constants.py`，禁止散落硬编码
- 新增配置项 → 改 `domain/config.py` 的 dataclass 字段 + 兜底逻辑 + `_conf_schema.json`

---

## 本项目实际结构（astrbot_plugin_overwatch_stats）

本仓库是**分层多文件**风格（`main.py` 已超 200 KB，不适用单文件风格）。真实目录：

```
astrbot_plugin_overwatch_stats/
├── main.py                  # Star 子类本体：全部 @filter.command 注册、事件监听、生命周期、消息派发
├── core/                    # 分层内核
│   ├── domain/              #   纯策略与数据定义：并发策略、槽位、枚举、通知文案、图片缓存模型、配置拍平（无内部依赖）
│   ├── service/             #   编排层：指令并发、图片缓存、对局英雄上下文、回复提示
│   └── platform/            #   平台适配：astrbot 适配器、媒体 URL 服务、QQ URL 发图
├── features/                # 各功能 handler 实现（players / charts / summary / court / guess / wiki /
│                            #   binding / config / info / admin），由 main.py 的指令调用
├── deploy/                  # 一键部署子系统（独立于 main.py）
│   ├── ops/                 #   venv、git、进程、卸载、配置写入、部署总控
│   └── ow/                  #   数据监控、后端指标、时区与球场数据
├── views/dashboard/         # 唯一的 WebUI 页面：总览 + 战网绑定两个 tab（index.html / app.js / style.css）
├── _conf_schema.json        # WebUI 配置 Schema
├── metadata.yaml            # 插件元数据（版本号唯一来源）
├── CHANGELOG.md
├── README.md
├── LICENSE
├── logo.png
├── AGENTS.md                # 本规范入口
├── agent-docs/              # 模板细则页（随模板复制而来，不是项目文档）
└── docs/                    # 项目自己的文档（当前只有 Faststart.md：怎么拿 role_id 和 token）
```

与模板标准形态的差异：

- **只有一个 WebUI 页面**：`views/dashboard/`（「守望先锋数据查询」）里用 `.nav-tab` + `.page` 做 tab 切换，新功能加成 tab、复用同一套 `app.js` / `style.css` 与 bridge，不要为每个功能另开页面目录。**不要再新建 `pages/`**——宿主发现页面时 `views/` 优先且只看一个根目录，两个目录同时存在时 `pages/` 下的页面会静默不显示。没有 `.astrbot-plugin/i18n/`（页面标题走 `metadata.yaml` 的 `views` 声明），也没有 `requirements.txt`（依赖由 AstrBot 宿主提供）。
- **多了 `features/` 与 `deploy/` 两层**：模板的 `core / utils / domain` 是通用三层，本项目把「指令 handler」独立成 `features/`，把部署子系统独立成 `deploy/`，二者都不属于 `core`。
- **导入方向**：`main.py → features / core`；`core.service → core.domain`、`core.platform`；`core.domain` 不依赖任何内部模块；`deploy/*` 不 import `main`。
- **跨包导入必须双分支**（相对导入 + 顶层兜底），见 [`../AGENTS.md`](../AGENTS.md) 第 10 节。
