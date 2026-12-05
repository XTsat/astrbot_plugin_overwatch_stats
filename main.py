import os
import aiohttp
import tempfile
import traceback
import asyncio
import re
import csv
import io
import hashlib
import json
import threading
import time
import inspect
from collections.abc import AsyncIterator, Callable
from contextvars import ContextVar
from datetime import datetime, timedelta, time as dt_time
from pathlib import Path
from astrbot.api.all import *
import astrbot.api.message_components as Comp
from astrbot.core.utils.astrbot_path import get_astrbot_data_path
from astrbot.core.config.astrbot_config import AstrBotConfig
from astrbot.api.event import filter, AstrMessageEvent  # 引入原生消息与事件过滤模块
# 日志唯一来源：插件日志走 astrbot 的按插件隔离 logger（astrbot.plugin.<插件名>），
# 不用标准库 logging —— 上架规则硬性要求，且这样插件详情页的日志等级/筛选才生效。
from astrbot.api import logger  # 须在 astrbot.api.all 之后，否则被其同名 logger 覆盖

# 一键部署模块（独立于 main.py，避免主文件臃肿）
try:
    from .deploy import DeployManager
except ImportError:
    # 兜底：插件作为顶层模块加载时相对导入可能失败
    from deploy import DeployManager  # type: ignore[no-redef]

# 指令并发与提示的分层架构：domain（纯策略）/ service（编排）/ platform（平台适配）
# 注意：SlotRejected 必须与 CommandConcurrencyService 从同一模块树导入（.core.domain /
# .core.service）——SlotRejected 正是 acquire() 抛出、_run_with_cmd_slot 需要 except 的
# 异常类。切勿经过 deploy/ops 下的门面中转：那会按顶层 `core.` 绝对导入得到另一个模块树
# 的同名类，导致 except SlotRejected 永远匹配不到、拒绝异常逃逸到 AstrBot（表现为回复":("）。
try:
    from .core.domain import (
        GET_IMAGE_TAG,
        ConcurrencyThresholds,
        ImageCacheEntry,
        RejectReason,
        ReplyWindow,
        SlotRejected,
        SlotTicket,
        build_cmd_tag,
        extract_bnet_id,
        flatten_config,
        is_alive,
        is_valid_image_head,
        should_skip_status_prompt,
    )
    from .core.service import (
        BrowserQrLogin,
        CommandConcurrencyService,
        ImageCacheService,
        MatchContextService,
        MatchHeroContextService,
        ReplyNoticeService,
    )
    from .core.platform.astrbot import AstrBotPlatformAdapter
    from .core.platform.media_url import MediaURLServer
    from .core.platform.qq_url_sender import UrlSendResult, send_images_by_url
except ImportError:  # 插件作为顶层模块加载时
    from core.domain import (  # type: ignore[no-redef]
        GET_IMAGE_TAG,
        ConcurrencyThresholds,
        ImageCacheEntry,
        RejectReason,
        ReplyWindow,
        SlotRejected,
        SlotTicket,
        build_cmd_tag,
        extract_bnet_id,
        flatten_config,
        is_alive,
        is_valid_image_head,
        should_skip_status_prompt,
    )
    from core.service import (  # type: ignore[no-redef]
        BrowserQrLogin,
        CommandConcurrencyService,
        ImageCacheService,
        MatchContextService,
        MatchHeroContextService,
        ReplyNoticeService,
    )
    from core.platform.astrbot import AstrBotPlatformAdapter  # type: ignore[no-redef]
    from core.platform.media_url import MediaURLServer  # type: ignore[no-redef]
    from core.platform.qq_url_sender import UrlSendResult, send_images_by_url  # type: ignore[no-redef]

# 监控模块
try:
    from .deploy import BrowserInstaller, MonitorCollector, MonitorSSEQueue, BackendMetricsReader
except ImportError:
    from deploy import BrowserInstaller, MonitorCollector, MonitorSSEQueue, BackendMetricsReader  # type: ignore[no-redef]

# Web API helpers
from astrbot.api.web import request, json_response, error_response, file_response, stream_response

# 拆分后的指令业务逻辑模块（handler 仅作薄封装，具体实现见 features/）
try:
    from .features import binding as features_binding
    from .features import account as features_account
    from .features import summary as features_summary
    from .features import players as features_players
    from .features import charts as features_charts
    from .features import info as features_info
    from .features import admin as features_admin
    from .features import config as features_config
    from .features import wiki as features_wiki
    from .features import guess as features_guess
    from .features import login as features_login
except ImportError:  # 插件作为顶层模块加载时
    from features import binding as features_binding  # type: ignore[no-redef]
    from features import account as features_account  # type: ignore[no-redef]
    from features import summary as features_summary  # type: ignore[no-redef]
    from features import players as features_players  # type: ignore[no-redef]
    from features import charts as features_charts  # type: ignore[no-redef]
    from features import info as features_info  # type: ignore[no-redef]
    from features import admin as features_admin  # type: ignore[no-redef]
    from features import config as features_config  # type: ignore[no-redef]
    from features import wiki as features_wiki  # type: ignore[no-redef]
    from features import guess as features_guess  # type: ignore[no-redef]
    from features import login as features_login  # type: ignore[no-redef]

# 后端地址上下文：特权独立后端地址开启时，由 handler 入口（_run_with_cmd_slot /
# 结果类指令）按指令身份写入，同任务内的 _fetch_image 经 _resolve_backend_url() 读取。
# 选型依据：异步生成器链与 await 协程共享所在任务的任务上下文（已实测：
# agen 内 set 后，嵌套 coro_factory / _fetch_image 均能读到），
# 且每条指令由 AstrBot 以独立任务驱动，天然按指令隔离，无需在 30 个
# features 调用点逐个透传 event/base_url。
_ACTIVE_BACKEND_URL: ContextVar[str | None] = ContextVar('overstats_active_backend_url', default=None)

# 在途指令上下文：_run_with_cmd_slot 为每条指令写入 job_id/用户/会话/指令/开始时间，
# _fetch_image 读取后把「已发出但尚未返回」的图片请求登记到插件实例。
# 插件重载/进程退出时由 terminate() 落盘，新实例启动后自动重放，避免在途请求被直接抛弃。
_ACTIVE_JOB: ContextVar[dict | None] = ContextVar('overstats_active_job', default=None)

# QQ 富媒体图片上传前的数据校验：只放行真实图片字节。
# 背景：曾出现后端 200 + 空 body / 200 + JSON 错误体被当作 .png 写入并上传 QQ，
# 富媒体上传接口返回 None，触发 AstrBot 5 次×30s 重试，长时间占用事件循环。
# 魔数口径与 core/domain/image_cache.is_valid_image_head 共用（单一数据源）。
_IMAGE_MAX_BYTES = 20 * 1024 * 1024  # QQ 富媒体图片软限制 20MB，超过会被降级为文件卡片

# 面向用户的插件名，必须与 metadata.yaml 的 display_name 一致。
# 帮助/速查/完整清单三处标题都用它，避免改名时漏掉某一处。
_PLUGIN_DISPLAY_NAME = '守望先锋国服数据查询'

# 后端错误码 -> 面向用户的中文文案。
# 后端（Overstats）部分错误的 message 是英文技术描述（如 hero_treemap_empty），
# 直接透出到 QQ 对用户不友好，在 _fetch_image 统一改写，业务层无需逐个适配。
# {mode} 会被替换为中文模式名（竞技/快速），无 details.mode 时回退为「该」。
_MODE_LABELS = {'competitive': '竞技', 'quick': '快速'}

_FRIENDLY_UPSTREAM_ERRORS = {
    # 英雄云图无数据：该模式对局太少或数据未更新
    'hero_treemap_empty': '暂无{mode}模式的英雄使用数据：可能该账号此模式对局较少或数据尚未更新。'
                          '可尝试另一模式（/快速英雄云图、/竞技英雄云图）或指定其他赛季（如 24）后重试',
}


def _ensure_backend_base(url: str) -> str:
    """把后端地址归一化为「含 /api/v2 的 base」；空串原样返回。

    仅当 URL 没有路径（scheme://host:port）时自动补 /api/v2——面板漏填
    /api/v2 会让该地址上的所有请求 404（特权白名单地址 / 分流地址最易漏填）。
    带自定义路径的地址（反代前缀）保持原样，不猜测用户的反代规则。
    """
    text = str(url or '').strip().rstrip('/')
    if not text:
        return ''
    try:
        from urllib.parse import urlsplit
        if '://' in text and urlsplit(text).path in ('', '/'):
            return f'{text}/api/v2'
    except ValueError:
        return text
    return text


def _as_id_list(value) -> list[str]:
    """白名单配置归一化：列表原样取串；字符串按逗号/中文逗号/空白拆分。

    面板字段为 list，但手改配置时可能存成 "id1,id2"，直接 `in` 判断会退化成
    子串匹配（误判/漏判），这里统一拆成 ID 列表。
    """
    if isinstance(value, (list, tuple, set)):
        return [str(v).strip() for v in value if str(v).strip()]
    text = str(value or '').strip()
    if not text:
        return []
    return [part for part in re.split(r'[,，\s]+', text) if part]


def _validate_image_bytes(body: bytes) -> str:
    """校验 bytes 是否为可上传 QQ 的图片数据；返回空字符串表示通过，否则为原因。"""
    if not body:
        return '空响应体'
    if not is_valid_image_head(body[:16]):
        return f'非图片格式数据(前16字节: {body[:16]!r})'
    if len(body) > _IMAGE_MAX_BYTES:
        return f'图片超过 20MB 软限制，QQ 会降级为文件卡片'
    return ''


def _llm_tool(name: str) -> Callable:
    """AI 工具装饰器：新版用 filter.llm_tool，旧版没有该能力时退化为原函数。

    docstring 仍是工具说明的唯一来源；这层包一层只做版本兼容，避免旧版 AstrBot
    缺少 `filter.llm_tool` 时整个插件 import 失败。
    """
    decorator = getattr(filter, 'llm_tool', None)
    if callable(decorator):
        return decorator(name)

    def _noop(awaitable: Callable) -> Callable:
        return awaitable

    return _noop


def _is_valid_cached_image_file(path: str) -> bool:
    """本地缓存图片发送前的最终校验：存在、非空、文件头为合法图片格式。

    与 domain 的 _default_exists 同口径（后者已在 list_alive / prune 阶段过滤），
    此处作为发送边界（botpy 实读之前）的最后一道防线，覆盖「列出后、发送前」
    文件被替换/损坏的极端窗口。历史 bug（200+空 body / 200+JSON 错误体直接
    落盘、同名路径并发覆盖）可能已在缓存索引里留下损坏文件；合并消息场景下
    一张坏图会拖垮整条上传，故逐一拦截。
    """
    if not path:
        return False
    try:
        cached = Path(path)
        if not cached.is_file() or cached.stat().st_size <= 0:
            return False
        with open(cached, 'rb') as f:
            head = f.read(16)
    except OSError:
        return False
    return is_valid_image_head(head)


class _BareOwGroupFilter(filter.CustomFilter):
    """`ow` 指令组的自定义过滤器：只拦「裸 ow」（指令组名单独出现）。

    返回 False 让 AstrBot 核心跳过它自己的「参数不足 → 打印整棵指令树」分支
    （CommandGroupFilter.filter 在组名精确命中时会抛 ValueError，把每条子指令的
    docstring 全打给用户，太长），改由插件的 bare_ow_command 处理；
    其它任何消息一律返回 True，行为与不加此过滤器时完全一致。
    """

    def filter(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool:
        text = re.sub(r'\s+', ' ', getattr(event, 'message_str', '') or '').strip()
        text = text.strip('/').strip()
        return text.lower() != 'ow'


@register("astrbot_plugin_overwatch_stats", "XTsat", "守望先锋国服战绩查询插件", "3.4.2")
class OverstatsPlugin(Star):
    """Overstats 全指令插件。

    本文件中仅保留：
    - 所有指令注册（@filter.command）与事件监听器（@filter.event_message_type 等）；
    - 通用辅助方法、类级常量与初始化逻辑。

    各指令的具体业务逻辑已拆分至 features/ 包下对应模块，
    handler 方法作为薄封装委托 features 中的函数执行（函数签名统一为
    ``func(self, event, *args)``，内部通过 plugin 访问本类辅助方法）。
    """

    # ===== 类级常量（从原 deploy/plugin_modules/plugin_core.py 恢复）=====
    _GROUP_CONFIG_KV_KEY = "group_feature_config"
    _MAINTENANCE_KV_KEY = "maintenance_state"
    _RATE_LIMIT_USER_REJECT_MSG = '⏳ 你已有指令正在执行，请等待其返回结果后再发起新的指令'
    # 全局并发已满拒绝文案（轻/重指令池超限即拒，不排队）：
    # v3 重构取消等待队列后不再有「拥堵暂停 + 预计等待」概念——获得不到槽位直接失败，
    # 让用户稍后重试，而不是进队列干等把 QQ 回复窗口耗光。
    _CONCURRENCY_FULL_MSG = '⚠️ 当前使用人数过多（并发已满），请稍后再试。'
    # 重指令池并发已满的拒绝文案：单独措辞，便于用户理解是高成本指令池满。
    _HEAVY_FULL_MSG = '⚠️ 当前使用人数过多（并发已满），请稍后再试。'
    # 运行槽位兜底回收阈值（秒）：任何槽位占用超过该时长即视为异常，由 _slot_reclaim_loop
    # 周期调用 expire_all() 回收。回收是幂等的——对应指令日后真正结束时其 release 只抵扣、
    # 不重复递减，因此不会让并发计数永久偏低。
    # 取值 3600（60 分钟）是刻意决策：正常重指令最坏持槽 ≈ HTTP 超时
    # （630/900s）+ 发送开销 ≈ 16 分钟，低于该阈值——正常路径永不触发回收，capacity 因此
    # 成为可承诺的硬约束（同时最多 N 条重指令在整个后端管线里，不随时间稀释）。回收器只兜
    # 真正的泄漏：非 HTTP 阶段挂起（战网 ID 解析 / 图片上传）或生成器被丢弃未走 finally。
    # 历史取值 600 会让跑超 10 分钟的正常指令被静默回收名额（指令继续执行、容量被稀释），
    # 该语义已按上述硬约束决策废弃。
    _CMD_SLOT_AUTO_RELEASE_SECONDS = 3600
    _SLOT_RECLAIM_INTERVAL = 60  # 运行槽位兜底回收的检查间隔（秒）
    _VIOLATION_BAN_SECONDS = 43200  # 12 小时
    _VIOLATION_BAN_FILE = "violation_bans.json"
    _VIOLATION_BAN_MSG = "⛔ 【极少数情况】您之前【{command}】查询返回的图片包含违规内容（来自qq官方接口返回提示，可能：违规id，等），该指令已被自动禁用{remain}。请勿再试，如有疑问请联系管理员：2338127903。"
    _KEYWORD_MAP = {
        # 模式（pick率、强度图、段位分布）
        "快速": {"game_mode": "quick"},
        "竞技": {"game_mode": "competitive"},
        # 段位（mmr）
        "青铜": {"mmr": "Bronze"},
        "白银": {"mmr": "Silver"},
        "黄金": {"mmr": "Gold"},
        "白金": {"mmr": "Platinum"},
        "钻石": {"mmr": "Diamond"},
        "大师": {"mmr": "Master"},
        "宗师": {"mmr": "Grandmaster"},
        "英杰": {"mmr": "Champion"},
        # 绝活榜模式
        "开放": {"lb_mode": "open"},
        "预设": {"lb_mode": "preset"},
        # 单局详细开关
        "锐评": {"analyze": True},
        "锐评开": {"analyze": True},
        "锐评关": {"analyze": False},
        "全员关": {"show_all_heroes": False},
        # 单局详细：只要主战绩图（走 detail/image，省流量、出图更快）
        "简": {"panel_only": True},
        "简略": {"panel_only": True},
        "只看面板": {"panel_only": True},
    }
    # 真能按模式筛选的只有「数据 / 分布 / 选禁榜 / 英雄 / 强度 / 云图」这一批（后端接口
    # 有 game_mode 参数）。今日/昨日/本周/赛季/对局/单局 走的是后端按时间范围聚合的图，
    # 那批接口（见上游 OVERSTATS_API.md 的 dashen_summary / dashen-match 两节）没有
    # 模式参数——快速和竞技混在同一段时间里。这些指令必须把模式关键词显式拦下来：
    # 否则「/ow 本周 竞技」里的「竞技」不含 #，会被 _get_bnet_id 当作非法战网 ID 静默
    # 吞掉、回落到本人账号，用户拿到全模式混算的总结还以为是筛过的。
    _MODE_FILTER_KEYWORDS = frozenset({'快速', '竞技', 'quick', 'competitive'})
    _MODE_FILTER_HINT = (
        '要只看某一模式，请用这些指令：\n'
        '• 强度：/ow 竞技强度 · /ow 快速强度\n'
        '• 英雄：/ow 选禁榜 竞技 · /ow 竞技云图\n'
        '• 玩家卡片：/ow 数据 竞技'
    )

    # 群聊回复超时预警与图片缓存（QQ 回复消息 msg_id 5 分钟过期防护）
    _REPLY_MSG_ID_TTL = 300                       # QQ 回复消息 msg_id 过期时间（秒）
    _TIMEOUT_WARN_BEFORE = 290                    # 4分50秒：仍未返回则主动预警
    _IMAGE_CACHE_TTL = 86400                       # 发送失败图片的本地保留时长（24 小时）；发送成功即删
    # 本轮没有需要跨指令复用的图片，集合留空但保留扩展点。
    _IMAGE_CACHE_KEEP_COMMANDS: frozenset[str] = frozenset()
    # 发送探针（见 _install_send_probe）：AstrBot 的 RespondStage 对 event.send() 的异常
    # 只 logger.error 不重抛，插件侧 try/except 收不到失败信号，会把「其实没发出去」的图
    # 当成功删掉。故在 event 实例上包一层 send，失败时先记 extra 再原样重抛。
    # 注意 after_message_sent 钩子不能替代：发送失败被吞后它同样会触发。
    _SEND_PROBE_FLAG = '_ow_send_probe_installed'
    _SEND_FAILED_EXTRA = '_ow_send_failed'
    # 「大神对局 英雄」筛选的上下文有效期：5 分钟内直接发数字按该英雄定位，
    # 超时或重新发不带英雄的「大神对局」即失效。纯内存 + TTL，不落盘。
    _MATCH_HERO_CONTEXT_TTL = 300
    _MATCH_HERO_CONTEXT_MAX_ENTRIES = 512          # 条目上限，超出按最早到期淘汰
    _CONGESTION_RUNNING_THRESHOLD = 3              # 在执行指令数达到此值视为服务繁忙
    # 获取图片单次补发上限：单聊每条消息最多回复 4 张、群聊最多 5 张，
    # 规避 QQ 被动回复次数超限；超出部分仍保留 24 小时，可再次获取图片取回。
    # 「获取图片」补发上限：最多 4 张合并为一条富媒体消息（与「单局详细」一致）。
    # 逐张单独发 = 每条消息各一次上传+发送，失败面与重试风暴都被放大；合并后由
    # AstrBot 框架统一处理，上传/发送次数降到最低。超出部分保留 24 小时可再次取回。
    _GET_IMAGE_MAX_PER_MESSAGE = 4
    _IMAGE_CACHE_INDEX_FILE = "image_cache_index.json"
    # 重载保护：在途图片请求落盘后，新实例最多重放多久内的请求（秒）与并发数
    _PENDING_REQUESTS_FILE = "pending_requests.json"
    _RESUME_MAX_AGE = 900                         # 超过 15 分钟的旧请求不再重放
    _RESUME_CONCURRENCY = 2                       # 启动恢复时的后端并发，避免打满
    _RESUME_START_DELAY = 3.0                     # 等插件/图片缓存服务初始化完成再开始
    # 重载窗口标记：新实例启动时写入，旧实例据此把「连接被断开」视为重载而非业务失败，
    # 静默中断并交给新实例重放，避免向用户推送 ❌ 提示。TTL 覆盖 __init__ 的同步阻塞时长。
    _RELOAD_MARKER_FILE = "reload_marker.json"
    _RELOAD_MARKER_TTL = 180

    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        # schema 用 object 分组（基础 / 输出 / 数据 / 高级）只为 WebUI 可读；运行期拍平一次，
        # 之后所有读取点一律按叶子 key 取值，不关心分组层级（见 core/domain/config.py）。
        self.config = flatten_config(config)
        self.file_lock = asyncio.Lock()
        # 内存缓存：binds / violation_bans 原为每条指令持 file_lock 同步读盘（高峰期全局串行 + 阻塞事件循环），
        # 现改为惰性加载一次后常驻内存，读路径零 IO 零锁；写路径更新内存并落盘（见 _binds_cache_get_all 等）。
        self._binds_mem: dict | None = None
        self._violation_bans_mem: dict | None = None
        # 指令并发控制服务（service 层）：轻/重独立全局槽位 + 按用户并发 + 超时自动释放，
        # 准入判定委托 domain 纯函数。此处默认值仅作占位，随后由 _load_concurrency_config()
        # 按 cmd_concurrency 配置热加载（默认：轻 0 不限 / 重 10 / 单用户 2）。
        self._cmd_concurrency = CommandConcurrencyService(
            per_user_max=2,
            light_max=0,
            heavy_max=10,
            thresholds=ConcurrencyThresholds(
                slot_auto_release=self._CMD_SLOT_AUTO_RELEASE_SECONDS,
            ),
        )
        # 平台适配器：收敛 QQ 官方 markdown / @ 消息链 / 被动回复等平台差异
        self._platform = AstrBotPlatformAdapter()
        self._load_concurrency_config()
        self._concurrency_reset_task = asyncio.create_task(self._daily_concurrency_reset_loop())
        # 运行槽位兜底回收：正常释放走 _run_with_cmd_slot 的 finally，本循环只兜「异常泄漏」
        self._slot_reclaim_task = asyncio.create_task(self._slot_reclaim_loop())
        self.daily_group_prompt_suffix = '[今日已提示，群内后续指令不再提示将直接返回结果]'
        self.daily_group_prompt_notice = '群内使用请手动<qqbot-cmd-input text=" " show="@机器人" reference="false"/>或点击<qqbot-cmd-input text="快捷指令" show="快捷指令" reference="false"/>按钮，纯文本无法识别。'
        self.error_append_notice = '如需重新发起指令，请手动<qqbot-cmd-input text=" " show="@机器人" reference="false"/>或点击<qqbot-cmd-input text="快捷指令" show="快捷指令" reference="false"/>按钮，纯文本无法识别。'
        self.daily_prompt_pending_users: set[str] = set()
        # 指令级提示状态：event id -> (指令到达时刻, 已推送提示标记)，
        # 供业务层判定「正在计算…」状态提示是否已注定过期（避免发送必然失败的消息）
        self._cmd_notice_state: dict[int, tuple[float, asyncio.Event]] = {}
        self.id_resolve_error_hint = '未查询到id或者id错误，id严格区分大小写'
        self._save_image_locally = bool(self.config.get('save_image_locally', True))
        # 中间步骤的回复样式：emoji=贴表情（默认）/ text=文字 / button=按钮 / none=不回复
        self._progress_style = str(self.config.get('progress_style', 'emoji') or 'emoji').strip().lower()
        if self._progress_style not in ('emoji', 'text', 'button', 'none'):
            self._progress_style = 'emoji'
        try:
            plugin_name = getattr(self, 'name', '') or 'astrbot_plugin_overwatch_stats'
            self.plugin_data_dir = Path(get_astrbot_data_path()) / 'plugin_data' / plugin_name
            self.plugin_data_dir.mkdir(parents=True, exist_ok=True)
            if self._save_image_locally:
                self.temp_image_dir = self.plugin_data_dir / 'temp'
                self.temp_image_dir.mkdir(parents=True, exist_ok=True)
            else:
                self.temp_image_dir = None
        except Exception as e:
            logger.warning(f'初始化插件专属数据目录失败: {e}')
            self.plugin_data_dir = Path(tempfile.gettempdir())
            if self._save_image_locally:
                self.temp_image_dir = self.plugin_data_dir / 'temp'
                self.temp_image_dir.mkdir(parents=True, exist_ok=True)
            else:
                self.temp_image_dir = None
        self.deploy_manager = DeployManager(plugin_data_dir=self.plugin_data_dir, config=self.config, context=context, raw_config=config)
        self.base_url = self.deploy_manager.resolve_base_url()
        logger.info(f'[astrbot_plugin_overwatch_stats] 接入模式: {self.deploy_manager.mode}, base_url={self.base_url}')
        self.daily_prompt_state_file = self.plugin_data_dir / 'daily_group_prompt_state.json'
        self.daily_prompt_state = self._load_daily_prompt_state()
        self.daily_prompt_reset_task = asyncio.create_task(self._daily_prompt_reset_loop())
        self._http_session: aiohttp.ClientSession | None = None
        # 周度总结专属后端并发上限（单条指令会打一次后端，故等价于同时最多 2 条周度总结在跑）
        self._weekly_summary_semaphore = asyncio.Semaphore(2)
        # 高峰排队提示：群聊业务指令无法立即获得全局槽位（等待队列非空 / 运行槽位已满）时，
        # 入队前即以后台任务推送「排队中」提示（含排队人数与「回复即将超时，请稍后点 获取图片」），
        # 不再等到 4:50 超时预警才告知；提示推送成功后，4:50 的超时预警不再重复发送。管理员/白名单不受限。
        if self._save_image_locally:
            self._cleanup_task = asyncio.create_task(self._periodic_cleanup_loop())
        else:
            self._cleanup_task = None
        self.group_config: dict | None = None
        self._maintenance_state: dict | None = None
        self.full_adapt_config_file = self.plugin_data_dir / 'full_adaptation_config.json'
        self.full_adapt_config: dict | None = None
        self._bot_nickname_cache: str | None = None
        self._full_adapt_map: dict | None = None
        self._full_cmd_map: dict | None = None

        # 图片缓存索引（本地保留 24 小时，供群聊回复超时后 @机器人 取回）
        self._image_cache_index_path = self.plugin_data_dir / self._IMAGE_CACHE_INDEX_FILE
        # 图片缓存服务（service 层）：内存权威 + 合并落盘，省去每条指令的全量 JSON 读写
        # （锁由服务内部持有，替代原先 main.py 的 _cache_lock）
        self._image_cache_service = ImageCacheService(
            self._image_cache_index_path,
            ttl=self._IMAGE_CACHE_TTL,
        )
        # 对局英雄上下文（service 层）：记住「大神对局 <英雄>」的筛选，
        # 5 分钟内用户直接发数字时按该英雄定位单局。带 TTL 与容量上限。
        self._match_hero_context = MatchHeroContextService(
            ttl_seconds=self._MATCH_HERO_CONTEXT_TTL,
            max_entries=self._MATCH_HERO_CONTEXT_MAX_ENTRIES,
        )
        # 对局上下文（service 层）：记住「该用户刚拉过对局」。群内 @机器人 后直发数字
        # 出单局详情是快捷方式，不是无条件劫持数字——没有这份上下文就一律不响应，
        # 也不 stop_event，把这条消息留给别的插件 / 宿主大模型。
        self._match_context = MatchContextService(
            ttl_seconds=self._MATCH_HERO_CONTEXT_TTL,
            max_entries=self._MATCH_HERO_CONTEXT_MAX_ENTRIES,
        )
        # 重载保护：登记「已发往后端、尚未返回」的图片请求；terminate 时落盘，
        # 新实例启动后重放并写入图片缓存，用户点「获取图片」即可取回。
        self._pending_requests_path = self.plugin_data_dir / self._PENDING_REQUESTS_FILE
        self._reload_marker_path = self.plugin_data_dir / self._RELOAD_MARKER_FILE
        self._inflight_requests: dict[str, dict] = {}
        self._shutting_down = False
        self._resume_task: asyncio.Task | None = None
        # 尽早写重载标记：__init__ 含同步 IO，旧实例的请求可能在此期间超时断开，
        # 标记要先于这些耗时操作落盘，旧实例才能识别为「重载中断」。
        self._mark_reload_window()
        # 本地浏览器（可选）：扫码要自动换 token 才需要它。默认不装，
        # 由「ow 安装浏览器」显式触发；扫码必须用它，没装时指令会提示去装。
        try:
            self.browser_installer = BrowserInstaller(self.plugin_data_dir)
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 浏览器安装器初始化失败: {e}')
            self.browser_installer = None
        self.browser_login = BrowserQrLogin(self.browser_installer)
        # 扫码监听后台任务：user_key → task（既持强引用避免被 GC 回收后静默消失，
        # 也让同一用户重发指令时能取消上一次的轮询）
        self._login_tasks: dict[str, asyncio.Task] = {}
        # 提示服务（service 层）：排队提示 / 超时预警的编排与去重
        self._notice_service = ReplyNoticeService(
            self._platform,
            window=ReplyWindow(ttl=self._REPLY_MSG_ID_TTL, warn_before=self._TIMEOUT_WARN_BEFORE),
            bnet_resolver=self._get_user_bind_id,
            running_provider=self._cmd_concurrency.snapshot,
            congestion_threshold=self._CONGESTION_RUNNING_THRESHOLD,
        )
        # 图片直传静态服务（懒启动）：把图片暴露成公网 URL，供 QQ 开放接口自行拉取，
        # 绕开 AstrBot 图片分支写死的 base64 上传（详见 core/platform/media_url.py）。
        self._media_url_server: MediaURLServer | None = None
        self._register_monitor_apis()
        self._register_binding_apis()
        try:
            _monitor_db = self.plugin_data_dir / 'monitor_stats.sqlite3'
            self.monitor = MonitorCollector(_monitor_db)
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] MonitorCollector 初始化失败: {e}')
            self.monitor = None
        # 错误推送队列：错误由插件在自己出错的地方调用 _report_monitor_error 显式上报，
        # 不再挂 Handler 到 astrbot logger 上抓日志（上架规则禁止插件操作 logging）。
        try:
            self.monitor_sse = MonitorSSEQueue(maxsize=50)
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] MonitorSSEQueue 初始化失败: {e}')
            self.monitor_sse = None
        try:
            _sqlite_cfg = str(self.config.get('sqlite_db_path', '') or '')
            self._backend_metrics_reader = BackendMetricsReader()
            self._req_metrics_db_path = BackendMetricsReader.resolve_db_path(self.plugin_data_dir, self.deploy_manager.mode, _sqlite_cfg)
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] BackendMetricsReader 初始化失败: {e}')
            self._backend_metrics_reader = None
            self._req_metrics_db_path = None
        if self.monitor:
            logger.info(f'[astrbot_plugin_overwatch_stats] 监控模块初始化完成')
        else:
            logger.warning('[astrbot_plugin_overwatch_stats] 监控采集器未就绪，Web 面板将显示空数据')
        self._auto_start_task = asyncio.create_task(self.deploy_manager.maybe_auto_start())
        # 图片缓存索引：启动即加载，并开启后台合并落盘
        try:
            self._image_cache_service.load()
            self._image_cache_flush_task = asyncio.create_task(self._image_cache_service.start())
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 图片缓存服务启动失败: {e}')
        # 重载/重启前落盘的在途请求：等初始化稳定后由后台重放
        try:
            self._resume_task = asyncio.create_task(self._resume_pending_requests())
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 启动重载恢复任务失败: {e}')

    def _current_prompt_cycle_date(self, now: datetime | None=None) -> str:
        now = now or datetime.now()
        if now.time() < dt_time(hour=4):
            now -= timedelta(days=1)
        return now.date().isoformat()

    def _seconds_until_next_prompt_reset(self, now: datetime | None=None) -> float:
        now = now or datetime.now()
        next_reset = datetime.combine(now.date(), dt_time(hour=4))
        if now >= next_reset:
            next_reset += timedelta(days=1)
        return max((next_reset - now).total_seconds(), 1.0)

    def _build_empty_daily_prompt_state(self, cycle_date: str | None=None) -> dict:
        return {'cycle_date': cycle_date or self._current_prompt_cycle_date(), 'prompted_users': {}}

    def _load_daily_prompt_state(self) -> dict:
        default_state = self._build_empty_daily_prompt_state()
        try:
            if self.daily_prompt_state_file.exists():
                with open(self.daily_prompt_state_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if isinstance(data, dict) and isinstance(data.get('prompted_users'), dict):
                    data.setdefault('cycle_date', default_state['cycle_date'])
                    return data
        except Exception as e:
            logger.error(f'读取每日首次提示状态失败: {e}')
        self._save_daily_prompt_state(default_state)
        return default_state

    def _save_daily_prompt_state(self, data: dict | None=None):
        payload = data or self.daily_prompt_state
        try:
            with open(self.daily_prompt_state_file, 'w', encoding='utf-8') as f:
                json.dump(payload, f, ensure_ascii=False, indent=4)
        except Exception as e:
            logger.error(f'保存每日首次提示状态失败: {e}')

    def _ensure_daily_prompt_state_current_unlocked(self):
        current_cycle_date = self._current_prompt_cycle_date()
        if self.daily_prompt_state.get('cycle_date') != current_cycle_date:
            self.daily_prompt_state = self._build_empty_daily_prompt_state(current_cycle_date)
            self._save_daily_prompt_state()
            self.daily_prompt_pending_users.clear()

    def _reset_daily_prompt_state_unlocked(self):
        self.daily_prompt_state = self._build_empty_daily_prompt_state()
        self._save_daily_prompt_state()
        self.daily_prompt_pending_users.clear()
        logger.info('已重置群聊每日首次提示状态')

    async def _daily_prompt_reset_loop(self):
        try:
            while True:
                await asyncio.sleep(self._seconds_until_next_prompt_reset())
                async with self.file_lock:
                    self._reset_daily_prompt_state_unlocked()
        except asyncio.CancelledError:
            logger.info('群聊每日首次提示重置任务已停止')
        except Exception as e:
            logger.error(f'群聊每日首次提示重置任务异常: {e}')

    async def _daily_concurrency_reset_loop(self):
        """每日凌晨 4 点重置指令并发计数器，防止槽位泄漏累积。"""
        try:
            while True:
                now = datetime.now()
                next4 = now.replace(hour=4, minute=0, second=0, microsecond=0)
                if now >= next4:
                    next4 += timedelta(days=1)
                wait_sec = max(1, (next4 - now).total_seconds())
                await asyncio.sleep(wait_sec)
                await self._cmd_concurrency.clear()
                logger.info('[astrbot_plugin_overwatch_stats] 每日 4 点已重置指令并发计数器')
        except asyncio.CancelledError:
            logger.info('指令并发每日重置任务已停止')
        except Exception as e:
            logger.error(f'指令并发每日重置任务异常: {e}')

    async def _slot_reclaim_loop(self):
        """周期回收运行超时的指令槽位（兜底）。

        正常路径下槽位由 `_run_with_cmd_slot` 的 try/finally 释放；本循环只针对
        「生成器被丢弃 / 异常未走 finally / 非 HTTP 阶段挂起」等极端泄漏，避免容量被占满
        直到次日 4 点 clear()。回收阈值 `_CMD_SLOT_AUTO_RELEASE_SECONDS`（默认 3600s）：
        占用超过即视为异常并回收，且回收幂等（对应指令后续 release 只抵扣、不重复递减计数）。
        阈值高于正常指令最坏持槽时间（≈ HTTP 超时 + 发送开销 ≈ 16 分钟），故正常指令不会被
        提前回收、capacity 保持硬约束语义；只有真正泄漏的槽位才会在 60 分钟时被清出。
        """
        try:
            while True:
                await asyncio.sleep(self._SLOT_RECLAIM_INTERVAL)
                try:
                    removed = await self._cmd_concurrency.expire_all()
                except Exception as e:
                    logger.warning(f'[astrbot_plugin_overwatch_stats] 运行槽位兜底回收异常: {e}')
                    continue
                if removed:
                    logger.warning(
                        f'[astrbot_plugin_overwatch_stats] 兜底回收了 {removed} 个超时运行槽位（疑似存在未正常释放的指令）'
                    )
        except asyncio.CancelledError:
            logger.info('指令槽位兜底回收任务已停止')
        except Exception as e:
            logger.error(f'指令槽位兜底回收任务异常: {e}')

    async def _ensure_group_config_loaded(self):
        """确保群组配置已从 KV 存储加载到内存（惰性加载，仅在首次调用时读取）"""
        if self.group_config is not None:
            return
        try:
            data = await self.get_kv_data(self._GROUP_CONFIG_KV_KEY, None)
            if isinstance(data, dict):
                self.group_config = data
            else:
                self.group_config = {}
        except Exception as e:
            logger.error(f'从 KV 读取群组功能配置失败: {e}')
            self.group_config = {}

    async def _save_group_config(self):
        """将内存中的群组配置持久化到 KV 存储"""
        try:
            await self.put_kv_data(self._GROUP_CONFIG_KV_KEY, self.group_config)
        except Exception as e:
            logger.error(f'保存群组功能配置到 KV 失败: {e}')

    def _get_group_id(self, event: AstrMessageEvent) -> str | None:
        """从事件中获取群组ID"""
        try:
            if getattr(event, 'message_obj', None) and getattr(event.message_obj, 'group_id', ''):
                return str(event.message_obj.group_id)
        except Exception:
            pass
        return None

    def _is_astrbot_admin(self, event: AstrMessageEvent) -> bool:
        """检查发送者是否为 AstrBot 系统管理员（配置面板中的 admins_id）。

            与 _is_group_admin 不同，此方法仅检查 AstrBot 全局管理员列表，
            不包含群主/群管理员。用于维护模式等需要系统管理员权限的场景。
            """
        try:
            sender_id = str(event.get_sender_id())
            admin_ids = []
            if hasattr(self.context, 'get_config'):
                cfg = self.context.get_config()
                admin_ids = [str(uid) for uid in getattr(cfg, 'admins_id', [])]
            if sender_id in admin_ids:
                return True
        except Exception:
            pass
        try:
            if event.is_admin():
                return True
        except Exception:
            pass
        return False

    def _is_group_admin(self, event: AstrMessageEvent) -> bool:
        """检查发送者是否为群管理员/群主 或 AstrBot 管理员"""
        sender_id = ''
        try:
            sender_id = str(event.get_sender_id())
            admin_ids = []
            if hasattr(self.context, 'get_config'):
                cfg = self.context.get_config()
                admin_ids = [str(uid) for uid in getattr(cfg, 'admins_id', [])]
            if sender_id in admin_ids:
                return True
        except Exception:
            pass
        try:
            raw = getattr(getattr(event, 'message_obj', None), 'raw_message', None)
            if raw:
                if isinstance(raw, dict):
                    sender_data = raw.get('sender', {})
                    role = str(sender_data.get('role', '')).lower()
                    logger.debug(f'群管理员检查(OneBot dict): sender_id={sender_id}, role={role}')
                    if role in ('owner', 'admin'):
                        return True
                elif hasattr(raw, 'sender'):
                    role = str(getattr(raw.sender, 'role', '')).lower()
                    logger.debug(f'群管理员检查(raw.sender): role={role}')
                    if role in ('owner', 'admin', '群主', '管理员'):
                        return True
                else:
                    logger.debug(f'群管理员检查: raw_message 类型={type(raw).__name__}, 无法提取角色')
        except Exception as e:
            logger.debug(f'群管理员检查 raw_message 异常: {e}')
        try:
            if event.is_admin():
                return True
        except Exception:
            pass
        return False

    def _get_group_feature_config(self, group_id: str) -> dict:
        """获取指定群组的功能配置（从内存缓存读取），未配置时返回默认值"""
        if self.group_config is None:
            return {'daily_prompt_skip': False, 'append_notice': True}
        return self.group_config.get(str(group_id), {'daily_prompt_skip': False, 'append_notice': True})

    async def _set_group_feature_config(self, group_id: str, feature: str, enabled: bool):
        """设置指定群组的某个功能开关并持久化"""
        await self._ensure_group_config_loaded()
        gid = str(group_id)
        if gid not in self.group_config:
            self.group_config[gid] = {'daily_prompt_skip': False, 'append_notice': True}
        self.group_config[gid][feature] = enabled
        await self._save_group_config()

    def _load_full_adapt_config(self) -> dict:
        """从 JSON 文件加载全量适配配置（惰性，带内存缓存）"""
        if self.full_adapt_config is not None:
            return self.full_adapt_config
        try:
            if self.full_adapt_config_file.exists():
                with open(self.full_adapt_config_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                self.full_adapt_config = data if isinstance(data, dict) else {}
            else:
                self.full_adapt_config = {}
        except Exception as e:
            logger.error(f'读取全量适配配置失败: {e}')
            self.full_adapt_config = {}
        return self.full_adapt_config

    def _save_full_adapt_config(self):
        try:
            with open(self.full_adapt_config_file, 'w', encoding='utf-8') as f:
                json.dump(self.full_adapt_config, f, ensure_ascii=False, indent=4)
        except Exception as e:
            logger.error(f'保存全量适配配置失败: {e}')

    def _get_full_adapt(self, group_id: str) -> dict:
        """获取指定群的全量适配配置"""
        cfg = self._load_full_adapt_config().get(str(group_id), {'enabled': False, 'nickname': '', 'mode': 'nickname'})
        cfg.setdefault('mode', 'nickname')
        return cfg

    def _set_full_adapt(self, group_id: str, enabled: bool, nickname: str | None=None, mode: str | None=None):
        """设置指定群的ow 群 适配开关（可选更新昵称/模式）并持久化到 JSON"""
        cfg = self._load_full_adapt_config()
        gid = str(group_id)
        cur = cfg.get(gid, {'enabled': False, 'nickname': '', 'mode': 'nickname'})
        cur.setdefault('mode', 'nickname')
        cur['enabled'] = enabled
        if nickname is not None and nickname.strip():
            cur['nickname'] = nickname.strip()
        cur.setdefault('nickname', '')
        if mode is not None:
            cur['mode'] = mode
        cfg[gid] = cur
        self._save_full_adapt_config()

    def _is_real_at_bot(self, event: AstrMessageEvent) -> bool:
        """检测消息是否真实@了机器人（排除 QQ 官方占位@）。

            QQ 官方在「被动消息/全量推送」开启时，未真实@机器人的群消息也会带占位 At，
            此时 self_id 为 "qq_official"/"unknown_selfid"；真实@时 self_id 为机器人真实 ID
            （如 76092C918FC3D8D6204C848C07AC3E31，即机器人的 openid/标识）。
            普通机器人（aiocqhttp）self_id 为机器人 QQ 号，真实@时 At.qq 与之一致。
            """
        try:
            self_id = str(event.get_self_id())
        except Exception:
            return False
        if not self_id or self_id in ('qq_official', 'unknown_selfid'):
            return False
        try:
            for comp in event.get_messages():
                if isinstance(comp, Comp.At) and str(getattr(comp, 'qq', '')) == self_id:
                    return True
        except Exception:
            pass
        return False

    def _get_bot_nickname(self, event: AstrMessageEvent, adapt_cfg: dict | None=None) -> str:
        """解析机器人昵称：群独立配置 > 自动探测(真实@时的 At.name) > 全局配置兜底"""
        if adapt_cfg and adapt_cfg.get('nickname'):
            return adapt_cfg['nickname']
        try:
            self_id = str(event.get_self_id())
            if self_id and self_id not in ('qq_official', 'unknown_selfid'):
                for comp in event.get_messages():
                    if isinstance(comp, Comp.At) and str(getattr(comp, 'qq', '')) == self_id:
                        name = (getattr(comp, 'name', '') or '').strip()
                        if name:
                            self._bot_nickname_cache = name
                            return name
        except Exception:
            pass
        if self._bot_nickname_cache:
            return self._bot_nickname_cache
        return (self.config.get('full_adaptation_nickname', '') or '').strip()

    async def _ensure_maintenance_loaded(self):
        """确保维护模式状态已从 KV 加载到内存"""
        if self._maintenance_state is not None:
            return
        try:
            data = await self.get_kv_data(self._MAINTENANCE_KV_KEY, None)
            if isinstance(data, dict):
                self._maintenance_state = data
            else:
                self._maintenance_state = {'enabled': False, 'content': ''}
        except Exception as e:
            logger.error(f'读取维护模式状态失败: {e}')
            self._maintenance_state = {'enabled': False, 'content': ''}

    async def _set_maintenance(self, enabled: bool, content: str=''):
        """设置或取消维护模式并持久化"""
        await self._ensure_maintenance_loaded()
        self._maintenance_state['enabled'] = enabled
        self._maintenance_state['content'] = content if enabled else ''
        try:
            await self.put_kv_data(self._MAINTENANCE_KV_KEY, self._maintenance_state)
        except Exception as e:
            logger.error(f'保存维护模式状态失败: {e}')

    async def _check_maintenance(self, event: AstrMessageEvent) -> str | None:
        """集中维护模式检查，返回维护提示文本或 None（放行）。

            若维护模式启用且发送者非 AstrBot 管理员且不在白名单内，返回维护内容；
            否则返回 None，允许正常执行业务逻辑。
            调用方应在 yield 维护文本后 return，不再继续执行业务。
            """
        await self._ensure_maintenance_loaded()
        if self._maintenance_state and self._maintenance_state.get('enabled'):
            if not self._is_astrbot_admin(event) and (not self._is_whitelisted(event)):
                return self._maintenance_state.get('content', '系统维护中')
        return None

    def _is_whitelisted(self, event: AstrMessageEvent) -> bool:
        """检查当前消息的群聊或发送者是否在白名单中。"""
        group_whitelist = _as_id_list(self.config.get('group_whitelist', []))
        user_whitelist = _as_id_list(self.config.get('user_whitelist', []))
        if not group_whitelist and (not user_whitelist):
            return False
        if group_whitelist:
            group_id = self._get_group_id(event)
            if group_id and group_id in group_whitelist:
                return True
        if user_whitelist:
            try:
                sender_id = str(event.get_sender_id())
                if sender_id in user_whitelist:
                    return True
            except Exception:
                pass
        return False

    def _load_concurrency_config(self):
        """读取指令并发配置 cmd_concurrency（支持热生效：配置内容变化时自动重载）。

        cmd_concurrency 为 JSON 字符串，字段（0 均表示不限制）：
          enabled:      总开关。严格布尔解析，`"false"/"0"/"off"/空` 一律视为关闭，
                        避免 `bool("false") == True` 导致并发控制被意外开启。
                        关闭后所有人视为特权（不受单用户上限约束），
                        但轻/重全局槽位容量仍然生效。
          per_user_max: 同一用户并发上限（默认 2，轻/重合并单一计数；
                        特权用户不受约束）。
          light_max:    轻指令（除重指令外的全部业务指令）全局并发容量，
                        默认 0 = 不限制，即无限直连后端、由后端自行调度。
          heavy_max:    重指令全局并发容量（当前业务指令都走轻指令池），默认 10；
                        超出即拒绝并返回文案，不排队。轻/重两池相互独立。
                        白名单群/人、管理员豁免该池（池满仍准入，允许超发）；
                        并发总开关关闭不取消该容量（重池池满仍拒普通用户）。
        """
        raw = str(self.config.get('cmd_concurrency', '{}') or '{}').strip()
        if getattr(self, '_concurrency_cfg_raw', None) == raw:
            return
        self._concurrency_cfg_raw = raw
        try:
            cfg = json.loads(raw) if raw else {}
            if not isinstance(cfg, dict):
                cfg = {}
        except Exception:
            cfg = {}
        self._concurrency_enabled = self._strict_bool(cfg.get('enabled'), False)

        def _int_field(key: str, default: int) -> int:
            # 安全的整型读取：0 是合法值（表示不限制），不能用 `or` 覆盖
            try:
                return max(0, int(cfg.get(key, default)))
            except (TypeError, ValueError):
                return default

        per_user = _int_field('per_user_max', 2)
        light_max = _int_field('light_max', 0)
        heavy_max = _int_field('heavy_max', 10)
        self._concurrency_per_user = per_user
        self._concurrency_light_max = light_max
        self._concurrency_heavy_max = heavy_max
        if getattr(self, '_cmd_concurrency', None) is not None:
            self._cmd_concurrency.update_config(
                enabled=self._concurrency_enabled,
                per_user_max=per_user,
                light_max=light_max,
                heavy_max=heavy_max,
                slot_auto_release=self._CMD_SLOT_AUTO_RELEASE_SECONDS,
            )
        logger.info(
            f'[astrbot_plugin_overwatch_stats] 指令并发配置生效: enabled={self._concurrency_enabled} '
            f'per_user_max={per_user} light_max={light_max} heavy_max={heavy_max}'
        )

    @staticmethod
    def _strict_bool(value, default: bool = False) -> bool:
        """严格布尔解析：bool 原样返回；数字按非零判断；字符串仅白名单视为 True。"""
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return value != 0
        s = str(value).strip().lower()
        if s in ('1', 'true', 'yes', 'on', '开', '开启'):
            return True
        if s in ('0', 'false', 'no', 'off', '关', '关闭', ''):
            return False
        return default

    def _is_privileged(self, event: AstrMessageEvent) -> bool:
        """白名单群/用户 或 AstrBot 管理员不受单用户并发上限约束。并发关闭时所有人视为特权。"""
        self._load_concurrency_config()  # 热生效：面板修改配置后无需重启
        return not self._concurrency_enabled or self._is_whitelisted(event) or self._is_astrbot_admin(event)

    @staticmethod
    def _cmd_user_key(event: AstrMessageEvent | None) -> str | None:
        """从事件提取并发计数用户键；event 为空或取 ID 失败时返回 None（不限制、不计数）。"""
        if event is None:
            return None
        try:
            return str(event.get_sender_id())
        except Exception:
            return None

    async def _try_acquire_cmd_slot(self, event: AstrMessageEvent | None = None, *, privileged: bool = False, heavy: bool = False, bypass_heavy_pool: bool = False) -> SlotTicket:
        """获取指令并发槽位（轻/重独立池，超限即拒）。

        成功返回槽位凭证；被拒绝抛 SlotRejected（个人并发已满 / 轻或重全局槽位已满）。
        heavy：重指令标记，进入独立的重指令池（当前业务指令都为轻指令）。
        bypass_heavy_pool：白名单群/人、管理员在重池满时仍准入（允许超发）。
        与 privileged 解耦——并发总开关关闭时所有人 privileged，但重池容量仍生效。
        """
        self._load_concurrency_config()
        return await self._cmd_concurrency.acquire(
            self._cmd_user_key(event),
            privileged=privileged,
            heavy=heavy,
            bypass_heavy_pool=bypass_heavy_pool,
        )

    async def _release_cmd_slot(self, event: AstrMessageEvent | None = None, slot_id: int = 0) -> None:
        """释放该用户的指令并发槽位。

        传入 slot_id（>0）时精确释放该槽位；否则按用户 FIFO 释放其最早占用的槽位。
        """
        await self._cmd_concurrency.release(self._cmd_user_key(event), slot_id)

    # ── 后端地址路由（主地址 / 第二、第三地址 / 特权独立地址）──



    @property
    def privileged_base_url(self) -> str:
        """特权用户（白名单群/个人、AstrBot 管理员）的独立后端地址。

        开关开启且填写地址后生效；仅 manual（独立链接）模式支持——
        auto 模式只有一个本地托管后端，自动忽略。留空或未开启时返回空串，
        由 _fetch_image 回退主地址。
        """
        if not self._strict_bool(self.config.get('privileged_backend_enabled'), False):
            return ''
        if getattr(self, 'deploy_manager', None) is not None and self.deploy_manager.is_auto_mode:
            return ''
        return _ensure_backend_base(str(self.config.get('privileged_backend_url', '') or '').strip())

    def _active_backend_url_for(self, privileged: bool) -> str | None:
        """按指令特权身份解析本次命令的后端地址覆盖（None = 走默认解析链）。

        在 handler 入口写入上下文变量；同任务内的 _fetch_image 自动读取
        （异步生成器链共享任务上下文，已实测验证）。
        """
        if privileged:
            return self.privileged_base_url or None
        return None

    def _resolve_backend_url(self) -> str:
        """_fetch_image 用：上下文地址（特权分流）优先，其次主地址。"""
        return _ACTIVE_BACKEND_URL.get() or self.base_url

    def _extra_backend_urls(self) -> list[str]:
        """manual 模式配置的备用后端地址（每行一个，最多 2 个）。

        auto 模式只有一个本地托管后端，备用地址整组忽略；地址同样按
        「无路径则补 /api/v2」归一化，避免面板漏填路径导致 404。
        """
        if getattr(self, 'deploy_manager', None) is not None and self.deploy_manager.is_auto_mode:
            return []
        raw = str(self.config.get('overstats_api_extra_urls', '') or '')
        urls: list[str] = []
        for line in re.split(r'[\r\n,，;；]+', raw):
            url = _ensure_backend_base(line.strip())
            if url and url not in urls:
                urls.append(url)
        return urls[:2]

    def _candidate_backend_urls(self, override: str | None=None) -> list[str]:
        """本次请求的地址尝试顺序：显式地址 / 特权地址 → 主地址 → 备用地址。"""
        urls = [override or self._resolve_backend_url()]
        for url in self._extra_backend_urls():
            if url not in urls:
                urls.append(url)
        return urls

    def _concurrency_reject_text(self, reason, heavy: bool = False) -> str:
        """并发拒绝文案：按拒绝原因区分个人上限 / 全局槽位已满。"""
        if reason == RejectReason.PER_USER_FULL:
            return self._RATE_LIMIT_USER_REJECT_MSG
        if heavy or reason == RejectReason.HEAVY_FULL:
            return self._HEAVY_FULL_MSG
        return self._CONCURRENCY_FULL_MSG

    async def _run_with_cmd_slot(self, event: AstrMessageEvent, coro_factory, *, heavy: bool = False):
        """业务指令并发控制包装器：在 main.py handler 层统一获取/释放全局槽位。

        - 仅"需要访问后端且触发 LLM 生成"的业务指令使用本包装；绑定/帮助/管理/测试类指令、
          结果读取类（本地缓存直发，不触发后端生成）以及
          「获取图片」（读本地缓存）均不经过并发控制。
        - 轻/重指令全局槽位相互独立（heavy=False / True）：
          轻指令池默认 0 = 不限制，即无限直连后端、由后端自行调度并发；
          重指令池默认 10（当前无重指令使用）。
        - 超限即拒：获得不到槽位立即返回拒绝文案，不排队、不干等——
          排队等待正是 QQ 群聊「msg_id 已过期」与后端被瞬时打满的主要来源。
        - 单用户并发上限（per_user_max，默认 2）跨轻/重单一计数；
          特权（白名单群/人/管理员/并发关闭）不受约束。
        - 重指令池容量（heavy_max）对普通用户硬限制；白名单群/人、管理员豁免该池
          （池满仍准入，允许超发）。bypass 与 privileged 解耦：并发总开关关闭时
          所有人 privileged，但重池容量仍按配置生效。
        - 槽位覆盖整个生成器生命周期，try/finally 保证任何中断（含 astrbot 取消）都会释放；
          另有 _slot_reclaim_loop 每 60s 兜底回收占用超 1 小时的泄漏槽位。
        - 超时预警计时起点为「收到用户指令」的时刻（本方法入口，早于后续所有 await），
          与 QQ 群聊被动回复 msg_id 的 5 分钟交互窗口对齐（4:50 发送）。
        - 特权独立后端地址：开启后按指令身份写入地址上下文，同任务内的
          _fetch_image 自动读到（普通用户不受影响，仍走主地址）。
        - coro_factory：无参可调用，返回 async generator。
        """
        # 计时起点：收到用户指令即开始，使 4:50 超时预警在 msg_id 的 5 分钟交互窗口内发出。
        started_at = time.monotonic()
        group_qq = bool(self._save_image_locally and self._is_qq_group_message(event))
        cmd_text = (getattr(event, 'message_str', '') or '').strip()[:60] if group_qq else ''
        done_event = asyncio.Event()
        if group_qq:
            # 后台注册超时预警：指令文本随注册传入，战网 ID 延迟到真正发送时才解析，
            # 避免解析耗时把 4:50 的计时起点往后推。
            self._notice_service.schedule_timeout_warning(
                event=event, command_text=cmd_text, started_at=started_at, done_event=done_event
            )
        self._mark_cmd_notice_state(event, started_at, done_event)
        _backend_token = None
        _job_token = None
        try:
            privileged = self._is_privileged(event)
            # 白名单群/人、管理员：重指令池满时仍准入，避免高峰期被「并发已满」挡住。
            # 不含「并发总开关关闭」——该情形下重池容量仍按配置生效。
            bypass_heavy_pool = heavy and (
                self._is_whitelisted(event) or self._is_astrbot_admin(event)
            )
            # 后端地址上下文：特权分流开启时指向独立地址，否则显式置 None（主地址），
            # 避免同一任务内上一条特权指令的地址残留影响到本条普通指令。
            _backend_token = _ACTIVE_BACKEND_URL.set(self._active_backend_url_for(privileged))
            ticket: SlotTicket | None = None
            try:
                ticket = await self._try_acquire_cmd_slot(
                    event, privileged=privileged, heavy=heavy, bypass_heavy_pool=bypass_heavy_pool,
                )
            except SlotRejected as rej:
                # 超限即拒：个人并发已满 / 轻或重全局槽位已满，直接返回对应文案。
                # 诊断日志：白名单命中情况在此暴露——填的是 QQ 号而非 openid 时
                # 会出现 privileged=False whitelist=False，可直接定位白名单失效原因。
                try:
                    uid = str(event.get_sender_id())
                except Exception:
                    uid = ''
                logger.warning(
                    f'[astrbot_plugin_overwatch_stats] 指令并发拒绝: cmd={cmd_text or "-"} reason={getattr(rej, "reason", "-")} '
                    f'user={uid or "-"} group={self._get_group_id(event) or "-"} '
                    f'privileged={privileged} bypass_pool={bypass_heavy_pool} '
                    f'whitelist={self._is_whitelisted(event)} '
                    f'admin={self._is_astrbot_admin(event)}'
                )
                yield event.plain_result(self._concurrency_reject_text(getattr(rej, 'reason', None), heavy))
                if self.monitor:
                    asyncio.ensure_future(self.monitor.record_rate_limit('cmd', uid))
                return
            # 在途指令上下文：_fetch_image 读取它登记「已发出、未返回」的图片请求。
            # started_at 用 wall time（落盘后新实例要判断请求年龄）。
            _job_token = _ACTIVE_JOB.set({
                'job_id': f'{time.time_ns()}-{id(event)}',
                'user_key': self._user_key(event),
                'session_id': str(getattr(event, 'unified_msg_origin', '') or ''),
                'command': (getattr(event, 'message_str', '') or '').strip()[:60],
                'started_at': time.time(),
            })
            try:
                async for r in coro_factory():
                    yield r
            except Exception as e:
                # 指令执行期异常：AstrBot 只会给用户回「:(」，这里留一份带指令上下文的
                # 错误给监控面板，方便定位是哪条指令炸的。异常照旧向上抛，不改框架行为。
                self._report_monitor_error(f'指令执行异常: {e}', exc=e)
                raise
            finally:
                # 精确释放本指令占用的槽位（ticket 缺失时退回按用户 FIFO 释放）
                await self._release_cmd_slot(event, getattr(ticket, 'slot_id', 0) or 0)
        finally:
            # 指令结束（含各提前 return 分支）：恢复地址上下文，取消超时预警后台任务
            if _backend_token is not None:
                try:
                    _ACTIVE_BACKEND_URL.reset(_backend_token)
                except ValueError:
                    # 跨上下文消费兜底：reset 只在 set 所在上下文有效，异常不阻断收尾
                    pass
            if _job_token is not None:
                try:
                    _ACTIVE_JOB.reset(_job_token)
                except ValueError:
                    pass
            done_event.set()
            self._clear_cmd_notice_state(event)

    # ── 群聊提示与图片缓存（委托 core 分层服务）────────────────
    def _extract_bnet_id(self, event: AstrMessageEvent) -> str:
        """从用户消息文本中提取战网 ID（Name#12345 形式）——委托 domain 纯函数。"""
        try:
            msg = event.message_str or ''
        except Exception:
            return ''
        return extract_bnet_id(msg)

    @staticmethod
    def _cmd_tags(command_text: str) -> tuple[str, str]:
        """把指令文本与「获取图片」转为 QQ 官方可点击指令标签——委托 domain 纯函数。"""
        return build_cmd_tag(command_text), GET_IMAGE_TAG

    async def _send_at_notice(self, event: AstrMessageEvent, text: str) -> None:
        """以「被动回复」方式 @ 发送者发送提示——委托 platform 适配器。

        event.send 以原消息 msg_id 作回复目标，规避群内主动消息所需的 admin 权限
        （v4.28.2 报错「主动消息失败, 无权限」）；4:50 超时预警在 5 分钟
        交互窗口内，被动回复不受主动消息权限限制。
        包一层超时：避免平台发送阻塞导致后台任务（及捕获的 event）被长期持有 → 内存泄漏。
        """
        await self._platform.send_notice(event, self._platform.format_text(event, text))

    async def _resolve_notice_bnet_id(self, event: AstrMessageEvent) -> str:
        """提示文案用的战网 ID：优先取指令文本中的（Name#12345），缺失时回退该用户的绑定 ID。

        战网 ID 解析带短 TTL 缓存（提示服务内），高峰期避免每条提示都抢文件锁读绑定表。
        """
        try:
            msg = getattr(event, 'message_str', '') or ''
        except Exception:
            msg = ''
        return await self._notice_service.resolve_bnet_id(event, msg)

    def _mark_cmd_notice_state(self, event: AstrMessageEvent, started_at: float, done_event: asyncio.Event) -> None:
        """登记该指令的提示状态，供业务层判定状态提示是否已注定过期。

        一并保存 event 引用：读取时校验身份，避免 id() 被回收复用后误判到别的指令上。
        """
        try:
            self._cmd_notice_state[id(event)] = (event, started_at, done_event)
        except Exception:
            pass

    def _clear_cmd_notice_state(self, event: AstrMessageEvent) -> None:
        """指令结束（含各提前 return 分支）时清理登记，避免 event 引用被长期持有。"""
        try:
            self._cmd_notice_state.pop(id(event), None)
        except Exception:
            pass

    def _should_skip_status_prompt_for(self, event: AstrMessageEvent) -> bool:
        """业务层「正在计算…」类状态提示是否应跳过。

        已推送过「排队中」提示且 msg_id 窗口已过期时，该状态提示注定被动回复失败
        ——线上高峰期大量「msg_id 已过期」失败正来自此类消息。跳过它可以减少一次
        必然失败的平台调用与平台限流压力；用户此时已持有取回方式（@机器人 获取图片）。
        """
        state = self._cmd_notice_state.get(id(event))
        if not state:
            return False
        owner, started_at, done_event = state
        if owner is not event:
            return False  # id 被回收复用且指向另一条指令
        return should_skip_status_prompt(
            elapsed=time.monotonic() - started_at,
            window=self._notice_service.window(),
            already_notified=done_event.is_set(),
        )

    # 说明：「排队中」提示与 4:50 超时预警的编排已迁至
    # core/service/reply_notice.py（ReplyNoticeService），文案构造在
    # core/domain/notice_text.py，时机判定在 core/domain/notice.py。

    # 说明：图片缓存索引的读写与清理已迁至 core/service/image_cache.py（ImageCacheService），
    # 条目存活 / 裁剪判定在 core/domain/image_cache.py。

    def _record_image_cache_sync(self, user_key: str, path: str, command: str = '') -> None:
        """记录用户最近生成的图片到本地缓存索引（保留 24 小时，最多保留 5 张）。"""
        self._image_cache_service.record(user_key, str(path), command)

    @staticmethod
    def _cache_entry_alive(entry: dict, now: float, ttl: float) -> bool:
        """判断缓存索引条目是否有效：path 非空且指向真实文件、且在保留期内——委托 domain。

        用 is_file() 而非 exists()：畸形条目的 path 为空/为目录时，exists() 恒为真
        （Path('') 解析为当前目录），会导致这类条目既无法被清理、又被当成有效条目。
        """
        return is_alive(ImageCacheEntry.from_dict(entry), now, ttl)

    def _get_user_all_images(self, user_key: str) -> list:
        """取回用户全部仍在 24 小时保留期内且文件存在的图片记录（按生成时间升序）。

        用于「获取图片」补发：群聊回复超时未送达的图片，可能来自多条不同指令，
        需一次性全部取回（最多受缓存上限约束，默认 5 张）。
        """
        return [e.to_dict() for e in self._image_cache_service.list_alive(user_key)]

    def _prune_user_cache(self, user_key: str) -> None:
        """清理某用户过期的图片缓存索引条目。"""
        self._image_cache_service.prune_user(user_key)

    def _prune_image_cache_index_sync(self, now_ts: float | None = None) -> None:
        """清理全局图片缓存索引中过期或文件已缺失的条目（每日定时调用）。"""
        self._image_cache_service.prune_all(now_ts)

    @classmethod
    def _install_send_probe(cls, event: AstrMessageEvent) -> None:
        """给 event.send 装失败探针（幂等，同一次事件只装一次）。

        框架侧事实：RespondStage 对每个 event.send() 都 `try/except Exception` + 只记日志，
        handler 里的 `except Exception` 永远收不到发送失败；after_message_sent 钩子也在
        失败后照常触发，同样不能当成功信号。因此只能自己包一层拿回执：失败写 extra 后
        原样重抛，不影响框架的既有行为（它照样吞掉并继续下一个阶段）。

        安装失败（实例不允许赋值等）时静默回退，退化为「按发送流程结束即视为成功」。
        """
        try:
            if event.get_extra(cls._SEND_PROBE_FLAG):
                return
            original = event.send
        except Exception:
            return

        async def _probed(*args, **kwargs):
            try:
                return await original(*args, **kwargs)
            except BaseException as exc:
                try:
                    event.set_extra(cls._SEND_FAILED_EXTRA, f'{type(exc).__name__}: {exc}')
                except Exception:
                    pass
                raise

        try:
            event.send = _probed  # type: ignore[method-assign]
            event.set_extra(cls._SEND_PROBE_FLAG, True)
        except Exception as e:
            logger.debug(f'[astrbot_plugin_overwatch_stats] 发送探针安装失败，回退默认判定: {e}')

    @classmethod
    def _send_failure(cls, event: AstrMessageEvent) -> str:
        """本事件内是否发生过发送失败；返回失败原因，空串表示没有失败记录。"""
        try:
            return str(event.get_extra(cls._SEND_FAILED_EXTRA) or '')
        except Exception:
            return ''

    async def _discard_after_send(self, event: AstrMessageEvent, paths, command: str = '') -> None:
        """发送流程结束后清理本地图片：探针记录过失败就不删，保留给「获取图片」取回。"""
        reason = self._send_failure(event)
        if reason:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 图片未成功送达，已保留本地缓存供「获取图片」取回: {reason}')
            return
        await self._discard_sent_images(self._user_key(event), paths, command)

    async def _discard_sent_images(self, user_key: str, paths, command: str = '') -> None:
        """图片已成功投递：立即删除本地文件并移除缓存索引，不再保留。

        正常路径经 _discard_after_send 调用（先确认送达再落到这里，未送达则整批保留）。
        本地缓存由此从「保存 24 小时」变为「仅留存发送失败的」，磁盘不再随指令量累积。

        command 命中 _IMAGE_CACHE_KEEP_COMMANDS 时豁免：该类图片还要被「结果」类指令
        反复复用，删掉会把每次取图都变成一次后端重渲染。
        """
        if command in self._IMAGE_CACHE_KEEP_COMMANDS:
            return
        targets = [str(p) for p in paths if p]
        if not targets:
            return
        try:
            self._image_cache_service.remove(user_key, targets)
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 清理已发送图片索引失败: {e}')

        def _unlink() -> None:
            for p in targets:
                try:
                    Path(p).unlink(missing_ok=True)
                except OSError as e:
                    logger.debug(f'[astrbot_plugin_overwatch_stats] 删除已发送图片失败: {p} ({e})')

        try:
            await asyncio.to_thread(_unlink)
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 删除已发送图片文件失败: {e}')

    def _violation_ban_path(self) -> Path:
        return self.plugin_data_dir / self._VIOLATION_BAN_FILE

    def _load_violation_bans(self) -> dict:
        """加载违规封禁记录 JSON，结构 { "平台:ID|指令名": 封禁时间戳 }。

        带内存缓存：首次从磁盘惰性加载后常驻内存，避免每条指令入口（_check_violation_ban）
        都同步 read_text + json.loads 阻塞事件循环；写路径经 _save_violation_bans 同步刷新。
        """
        mem = self._violation_bans_mem
        if mem is not None:
            return mem
        path = self._violation_ban_path()
        if not path.exists():
            self._violation_bans_mem = {}
            return self._violation_bans_mem
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
            self._violation_bans_mem = data if isinstance(data, dict) else {}
        except Exception:
            self._violation_bans_mem = {}
        return self._violation_bans_mem

    def _save_violation_bans(self, bans: dict) -> None:
        """原子写入 JSON，并刷新内存缓存保持「内存即权威」。"""
        self._violation_bans_mem = bans
        path = self._violation_ban_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f'{path.name}.tmp')
        tmp.write_text(json.dumps(bans, ensure_ascii=False, indent=2), encoding='utf-8')
        tmp.replace(path)

    def _user_key(self, event: AstrMessageEvent) -> str:
        """获取用户唯一标识（平台:ID）。"""
        try:
            return f'{event.get_platform_name()}:{event.get_sender_id()}'
        except Exception:
            return str(event.get_sender_id())

    def _match_hero_key(self, event: AstrMessageEvent) -> str:
        """对局英雄上下文的键：群聊按「群 + 用户」隔离，私聊按用户，避免跨群串味。"""
        base = self._user_key(event)
        group_id = self._get_group_id(event)
        return f'{group_id}:{base}' if group_id else base

    def _remember_match_hero(self, key: str, hero: str) -> None:
        """记住该用户最近一次「大神对局 <英雄>」的筛选（TTL 内有效）。"""
        try:
            self._match_hero_context.remember(key, hero)
        except Exception as e:
            logger.warning(f'记录对局英雄上下文失败: {e}')

    def _get_match_hero(self, key: str) -> str:
        """取 TTL 内记住的英雄；过期或不存在返回空串。"""
        try:
            return self._match_hero_context.get(key)
        except Exception:
            return ''

    def _forget_match_hero(self, key: str) -> None:
        """解除该用户的英雄筛选（发不带英雄的「大神对局」时调用）。"""
        try:
            self._match_hero_context.forget(key)
        except Exception:
            pass

    def _remember_match_context(self, event: AstrMessageEvent) -> None:
        """记住该用户刚成功拉过对局（列表或单局详情），供裸发数字出单局用。"""
        try:
            self._match_context.remember(self._match_hero_key(event))
        except Exception as e:
            logger.warning(f'记录对局上下文失败: {e}')

    def _has_match_context(self, event: AstrMessageEvent) -> bool:
        """该用户 5 分钟内是否真的拉过对局；没有时数字不归本插件管。"""
        try:
            return self._match_context.is_active(self._match_hero_key(event))
        except Exception:
            return False

    @staticmethod
    def _get_today_reset_ts(reset_hour: int = 4) -> int:
        """返回最近一次某整点（本地时间）的 Unix 时间戳，用于每日计数重置。

        参考每日重置逻辑：重置时刻可配置（默认 4 点）。
        若当前时间早于今日该整点，则返回昨日该整点（即当前所处计日周期起点）。
        """
        reset_hour = max(0, min(23, int(reset_hour)))
        now = time.time()
        local = time.localtime(now)
        reset_ts = time.mktime((local.tm_year, local.tm_mon, local.tm_mday, reset_hour, 0, 0, local.tm_wday, local.tm_yday, local.tm_isdst))
        if now < reset_ts:
            reset_ts -= 86400
        return int(reset_ts)

    async def _ai_review_limit_check(self, event: AstrMessageEvent, want_analyze: bool) -> tuple[bool, int, bool, int]:
        """单局详细 AI 锐评每日限次检查（每日重置 + 分级豁免）。

        返回 (allow_analyze, used_count, blocked, limit):
          - allow_analyze: 本次是否应执行 AI 锐评
          - used_count:    今日已用次数（-1 表示豁免 / 不限制）
          - blocked:       是否因超过每日上限而被强制关闭
          - limit:         当日上限（豁免时为 -1）

        规则：
          - AstrBot 管理员 / 白名单用户不受限；
          - ai_review_limit_enabled 关闭或上限 <=0 时不限制；
          - 每日计数存于 KV（键 ow_ai_review_daily:<用户>，值 {day, count}），
            在 ai_review_reset_hour 指定的本地整点重置（默认 4 点）；
          - 用户主动关闭锐评（锐评关）不计入次数。
        """
        # 管理员 / 白名单 不限制
        if self._is_astrbot_admin(event) or self._is_whitelisted(event):
            return (want_analyze, -1, False, -1)
        if not bool(self.config.get('ai_review_limit_enabled', True)):
            return (want_analyze, -1, False, -1)
        # 安全的整型配置读取：仅缺失/空时回退默认值；0 是合法值
        # （daily_limit=0 视为不限，reset_hour=0 视为凌晨 0 点），不能用 `or` 覆盖。
        raw_limit = self.config.get('ai_review_daily_limit', 3)
        try:
            limit = max(0, int(raw_limit))
        except (TypeError, ValueError):
            limit = 3
        if limit <= 0:
            return (want_analyze, -1, False, -1)
        raw_reset = self.config.get('ai_review_reset_hour', 4)
        try:
            reset_hour = max(0, min(23, int(raw_reset)))
        except (TypeError, ValueError):
            reset_hour = 4
        today_reset = self._get_today_reset_ts(reset_hour)
        user_key = self._user_key(event)
        kv_key = f'ow_ai_review_daily:{user_key}'
        data = await self.get_kv_data(kv_key, None)
        # KV 可能返回 dict 或 JSON 字符串，做兼容解析，避免静默失效
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except Exception:
                data = None
        day = 0
        count = 0
        if isinstance(data, dict):
            day = int(data.get('day', 0) or 0)
            count = int(data.get('count', 0) or 0)
        if day != today_reset:
            # 跨过重置时刻，开启新的计日周期
            day = today_reset
            count = 0
        if not want_analyze:
            # 用户主动关闭（锐评关），不计入次数
            return (False, count, False, limit)
        if count >= limit:
            # 已达上限，强制关闭 AI 评价（调用 API 时不再请求锐评）
            return (False, count, True, limit)
        count += 1
        try:
            await self.put_kv_data(kv_key, {'day': day, 'count': count})
        except Exception:
            pass
        return (True, count, False, limit)

    @staticmethod
    def _violation_ban_key(user_key: str, command: str) -> str:
        """生成封禁 JSON key：用户|指令名。"""
        return f'{user_key}|{command}'

    async def _check_violation_ban(self, event: AstrMessageEvent, command: str) -> tuple[bool, int]:
        """检查 用户+指令 是否被封。返回 (is_banned, remaining_seconds)。过期自动清除。"""
        try:
            user_key = self._user_key(event)
            ban_key = self._violation_ban_key(user_key, command)
            bans = self._load_violation_bans()
            ban_ts = bans.get(ban_key, 0)
            if not ban_ts:
                return (False, 0)
            elapsed = int(time.time()) - int(ban_ts)
            if elapsed >= self._VIOLATION_BAN_SECONDS:
                bans.pop(ban_key, None)
                self._save_violation_bans(bans)
                return (False, 0)
            return (True, self._VIOLATION_BAN_SECONDS - elapsed)
        except Exception:
            return (False, 0)

    async def _set_violation_ban(self, event: AstrMessageEvent, command: str) -> None:
        """封禁 用户+指令 12小时。"""
        try:
            user_key = self._user_key(event)
            ban_key = self._violation_ban_key(user_key, command)
            bans = self._load_violation_bans()
            bans[ban_key] = int(time.time())
            self._save_violation_bans(bans)
            logger.warning(f'[ViolationBan] 封禁 {ban_key}（12小时）')
        except Exception as e:
            logger.error(f'[ViolationBan] 设置封禁失败: {e}')

    async def _clear_violation_ban(self, event: AstrMessageEvent, command: str) -> None:
        """解除 用户+指令 封禁。"""
        try:
            user_key = self._user_key(event)
            ban_key = self._violation_ban_key(user_key, command)
            bans = self._load_violation_bans()
            bans.pop(ban_key, None)
            self._save_violation_bans(bans)
            logger.info(f'[ViolationBan] 解封 {ban_key}')
        except Exception as e:
            logger.error(f'[ViolationBan] 解封失败: {e}')

    @staticmethod
    def _violation_ban_remain_str(seconds: int) -> str:
        h, remainder = divmod(seconds, 3600)
        m, s = divmod(remainder, 60)
        if h > 0:
            return f'{int(h)}小时{int(m)}分钟'
        return f'{int(m)}分钟{int(s)}秒'

    def _is_group_message(self, event: AstrMessageEvent) -> bool:
        try:
            if getattr(event, 'message_obj', None) and getattr(event.message_obj, 'group_id', ''):
                return True
        except Exception:
            pass
        return 'GROUP_MESSAGE' in str(getattr(event, 'unified_msg_origin', '')).upper()

    def _is_qq_group_message(self, event: AstrMessageEvent) -> bool:
        """是否 QQ 平台群聊消息——委托 platform 适配器（判定逻辑在 core/platform）。"""
        return self._platform.is_qq_group_message(event)

    def _append_group_interaction_notice(self, event: AstrMessageEvent, text: str) -> str:
        if not self._is_qq_group_message(event):
            return text
        group_id = self._get_group_id(event)
        if group_id and self.group_config is not None:
            cfg = self._get_group_feature_config(group_id)
            if not cfg.get('append_notice', True):
                return text
        notice = self._format_markdown_by_platform(event, self.error_append_notice)
        if notice in text:
            return text
        return f'{text}\n💡 {notice}'

    def _plain_error_result(self, event: AstrMessageEvent, text: str):
        return event.plain_result(self._append_group_interaction_notice(event, text))

    def _id_resolve_err(self, prefix: str) -> str:
        """统一的 ID 解析失败提示文案，修改 id_resolve_error_hint 即可全局生效"""
        return f'❌ {prefix}：{self.id_resolve_error_hint}'

    def _dashen_accounts(self) -> list[dict]:
        """插件掌握的大神账号（name / role_id / token，已按 role_id 去重）。

        来源三处：DeployManager 合并后的面板/批量账号、以及每个用户绑定记录里
        扫码登录后挂上去的凭据。后者保证「谁扫的号归谁」，也保证扫码后即使配置
        写盘失败，赛季解析仍能按 role_id 找到对应 token。
        """
        manager = getattr(self, 'deploy_manager', None)
        merged = getattr(manager, 'dashen_accounts', None)
        accounts: list[dict] = []
        if isinstance(merged, list) and merged:
            accounts = [dict(acc) for acc in merged]
        else:
            for acc in self.config.get('dashen_accounts', []) or []:
                if not isinstance(acc, dict):
                    continue
                try:
                    role_id = int(acc.get('role_id', 0))
                except (TypeError, ValueError):
                    continue
                token = str(acc.get('token') or '').strip()
                if role_id > 0 and token:
                    accounts.append({'name': str(acc.get('name') or role_id), 'role_id': role_id, 'token': token})

        # 并入绑定记录里的大神凭据：配置里已有的以配置为准，只补缺
        seen = {str(a.get('role_id')) for a in accounts if str(a.get('role_id') or '').strip()}
        try:
            bind_items = list(self._binds_cache_get_all().items())
        except Exception:
            bind_items = []
        for _uid, raw in bind_items:
            candidates: list[dict] = []
            if isinstance(raw, dict) and isinstance(raw.get('pending_dashen'), dict):
                candidates.append(raw['pending_dashen'])
            candidates.extend(self._bind_accounts(raw))
            for acc in candidates:
                role_id = str(acc.get('role_id') or '').strip()
                token = str(acc.get('token') or '').strip()
                if role_id.isdigit() and token and role_id not in seen:
                    seen.add(role_id)
                    accounts.append({
                        'name': str(acc.get('dashen_name') or acc.get('name') or f'账号{role_id}'),
                        'role_id': int(role_id),
                        'token': token,
                    })
        return accounts

    async def _attach_dashen_to_user(self, event: AstrMessageEvent, role_id: object, token: str, name: str = '') -> bool:
        """把扫码拿到的 role_id/token 挂到发送者当前的战网账号上（战网绑定对齐）。

        - 已绑战网：写进当前选中的那条账号记录（role_id / token / dashen_at）；
        - 还没绑战网：先暂存在该用户记录级 `pending_dashen`，等发「ow 绑定」时并入。
        """
        try:
            role = int(role_id)
        except (TypeError, ValueError):
            return False
        secret = str(token or '').strip()
        if role <= 0 or not secret:
            return False
        try:
            user_id = str(event.get_sender_id())
        except Exception:
            return False
        if not user_id:
            return False
        label = str(name or '').strip() or f'账号{role}'
        now = datetime.now().astimezone().isoformat(timespec='seconds')
        async with self.file_lock:
            binds = self._binds_cache_get_all()
            raw = binds.get(user_id)
            prev = raw if isinstance(raw, dict) else {}
            accounts = [dict(acc) for acc in self._bind_accounts(raw)]
            active_id = self._bind_record_bnet_id(raw)
            target = None
            if accounts:
                target = next((a for a in accounts if a['bnet_id'] == active_id), accounts[0])
            record = {
                'accounts': accounts,
                'active': active_id or (target['bnet_id'] if target else ''),
                'sender_name': str(prev.get('sender_name') or ''),
                'platform': str(prev.get('platform') or ''),
                'bot_id': str(prev.get('bot_id') or ''),
                'group_id': str(prev.get('group_id') or ''),
                'session': str(prev.get('session') or ''),
                'updated_at': now,
            }
            if target is not None:
                target['role_id'] = str(role)
                target['token'] = secret
                target['dashen_name'] = label
                target['dashen_at'] = now
            else:
                record['pending_dashen'] = {
                    'role_id': str(role), 'token': secret, 'name': label, 'dashen_at': now,
                }
            binds[user_id] = record
            self._save_binds(binds)
        return True

    def _bnet_err(self, cmd: str, event: AstrMessageEvent | None = None) -> str:
        """ponytail: 10 处重复的战网ID必填错误提示，统一收敛到此"""
        at_qq = event.get_extra('overstats_at_unbound') if event is not None else None
        if at_qq:
            return (
                f'❌ 你 @ 的这位还没有绑定战网ID，没法替他查。\n'
                f'让他先发「ow 绑定 战网ID」绑定一次，或者直接带上 ID：{cmd} Player#12345'
            )
        return f'❌ 请输入战网ID，如：{cmd} Player#12345\n或先使用 绑定 战网ID，示例：绑定 Player#12345'

    async def _maintenance_gate(self, event: AstrMessageEvent):
        """维护模式前置拦截（管理员/白名单豁免）：命中返回可直接 yield 的维护文案结果，否则 None。

        供业务指令的「参数缺失」分支调用，确保维护开启时参数缺失场景也先被拦截——
        此前只有 _prepare_business_status_prompt 会查维护，参数缺失时根本走不到那里。
        """
        m = await self._check_maintenance(event)
        return event.plain_result(m) if m else None

    async def _gate_bnet_id(self, event: AstrMessageEvent, input_id: str, cmd: str, extra_hint: str = ''):
        """解析战网ID + 维护模式前置拦截。返回 (target_id, gate_result)：
          - target_id 非空：正常放行，gate_result 为 None；
          - target_id 为空：gate_result 为可直接 yield 的拦截结果——优先维护文案
            （管理员/白名单豁免），否则战网ID缺失提示（可附 extra_hint 附加说明）。
            调用方应 `if gate_result: yield gate_result; return`。
        """
        target_id = await self._get_bnet_id(event, input_id)
        if target_id:
            return target_id, None
        m = await self._check_maintenance(event)
        if m:
            return '', event.plain_result(m)
        err = self._bnet_err(cmd, event) + (f'\n{extra_hint}' if extra_hint else '')
        return '', self._plain_error_result(event, err)

    async def _prepare_business_status_prompt(self, event: AstrMessageEvent, base_text: str) -> tuple[str | None, str | None, bool]:
        """准备业务状态提示。返回 (提示文本, 跟踪token, 是否应提前终止)。

            当 should_stop=True 时（维护模式），调用方应 yield 文本后 return，不再执行业务逻辑。
            AstrBot 管理员不受维护模式限制，可正常使用数据查询指令。
            注意：指令并发限流槽位已上移至 main.py handler 层（_run_with_cmd_slot）统一管理，
            本方法不再获取/释放槽位，仅负责维护模式与每日首次提示。

            中间步骤样式由 progress_style 决定：
            emoji=在命令消息上贴表情（贴不上退回文字）/ text=文字 / button=文字+取图按钮 / none=不回复。
            拥堵场景优化：若该指令已推送过含取图指引的提示且 msg_id 窗口已过期，
            则状态提示注定被动回复失败，此时返回 None 静默跳过。
            """
        await self._ensure_maintenance_loaded()
        if self._maintenance_state and self._maintenance_state.get('enabled'):
            if self._is_astrbot_admin(event) or self._is_whitelisted(event):
                pass
            else:
                return (self._maintenance_state.get('content', '系统维护中'), None, True)
        # 即使不发中间提示，也要把发送者 ID 带回去：监控的「查询次数/最近活跃」靠它归属到人。
        if self._progress_style == 'none' or self._should_skip_status_prompt_for(event):
            sender_id = await self._event_sender_id(event)
            return (None, (None, False, None, False, sender_id), False)
        need_release = False
        if not self._is_group_message(event):
            text = self._button_status_prompt() if self._progress_style == 'button' else base_text
            return (self._format_markdown_by_platform(event, text), (None, need_release, None, False, await self._event_sender_id(event)), False)

        # 贴表情：先在命令消息上贴「开始」，成功后不再发文字；贴不上就退回文字。
        if self._progress_style == 'emoji':
            if await self._platform.set_progress_reaction(event, 'start'):
                return (None, (None, need_release, event, True, await self._event_sender_id(event)), False)

        await self._ensure_group_config_loaded()
        group_id = self._get_group_id(event)
        cfg = self._get_group_feature_config(group_id) if group_id else {'daily_prompt_skip': False, 'append_notice': True}
        daily_prompt_enabled = cfg.get('daily_prompt_skip', False)
        append_notice_enabled = cfg.get('append_notice', True)
        user_id = None
        if daily_prompt_enabled:
            user_id = str(event.get_sender_id())
            async with self.file_lock:
                self._ensure_daily_prompt_state_current_unlocked()
                prompted_users = self.daily_prompt_state.setdefault('prompted_users', {})
                if prompted_users.get(user_id) or user_id in self.daily_prompt_pending_users:
                    return (None, (None, need_release, None, False, await self._event_sender_id(event)), False)
                else:
                    self.daily_prompt_pending_users.add(user_id)
        # 状态提示里的 <qqbot-cmd-input> 只在 QQ 官方有意义；其他平台必须先剥成纯文本，
        # 否则群里会直接看到原始标签。notice 单独格式化，避免同一条文本被二次 urlencode。
        if self._progress_style == 'button':
            prompt_text = self._format_markdown_by_platform(event, self._button_status_prompt())
        else:
            prompt_text = self._format_markdown_by_platform(event, base_text)
        if daily_prompt_enabled and user_id:
            prompt_text = f'{prompt_text}\n{self.daily_group_prompt_suffix}'
        if append_notice_enabled and self._is_qq_group_message(event):
            notice = self._format_markdown_by_platform(event, self.daily_group_prompt_notice)
            if notice not in prompt_text:
                prompt_text = f'{prompt_text}\n💡 {notice}'
        # 第 5 位是发送者 ID：只给监控统计用（面板的查询次数/最近活跃），与每日提示的 user_id 分开，
        # 因为后者只在开启群每日提示时才有值。
        prompt_token = (user_id if daily_prompt_enabled and user_id else None, need_release, None, False,
                        await self._event_sender_id(event))
        return (prompt_text, prompt_token, False)

    @staticmethod
    def _button_status_prompt() -> str:
        """按钮模式的中间提示：一句短话 + 可点的「获取图片」按钮（调用方负责按平台格式化）。"""
        return f'⏳ 正在查询…超时后可发 {GET_IMAGE_TAG} 补发'

    async def _event_sender_id(self, event: AstrMessageEvent | None) -> str:
        """取发送者 ID 用于监控统计；取不到返回空串（统计缺一列，不影响业务）。"""
        if event is None:
            return ''
        try:
            return str(event.get_sender_id() or '')
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 读取发送者 ID 失败: {e}')
            return ''

    async def _finalize_business_status_prompt(self, reservation_user_id, success: bool, cmd_name: str='', error_code: str=''):
        """释放每日提示预留并记录指令统计。

            reservation_user_id 可以是 str|None 或 (str|None, bool[, event, used_reaction])（兼容旧调用方）。
            cmd_name 可选，传入后将自动记录到监控采集器。
            注意：限流槽位释放已上移至 handler 层（_run_with_cmd_slot），此处不再处理。
            """
        daily_user_id: str | None = None
        reaction_event = None
        used_reaction = False
        stats_user_id = ''
        if isinstance(reservation_user_id, tuple):
            daily_user_id = reservation_user_id[0] if reservation_user_id else None
            if len(reservation_user_id) > 3:
                reaction_event = reservation_user_id[2]
                used_reaction = bool(reservation_user_id[3])
            if len(reservation_user_id) > 4:
                stats_user_id = str(reservation_user_id[4] or '')
        else:
            daily_user_id = reservation_user_id
        if cmd_name and self.monitor:
            # user_id 供绑定面板按人对齐活跃度；旧调用方没有第 5 位时退回每日提示的 user_id
            asyncio.ensure_future(self.monitor.record_command(
                cmd_name, success, user_id=stats_user_id or (daily_user_id or ''), error_code=error_code,
            ))
        # 贴表情模式：把「开始」换成完成/失败反馈；贴不上也不影响业务结果
        if used_reaction and reaction_event is not None:
            await self._platform.set_progress_reaction(reaction_event, 'done' if success else 'fail')
        if not daily_user_id:
            return
        async with self.file_lock:
            self._ensure_daily_prompt_state_current_unlocked()
            self.daily_prompt_pending_users.discard(daily_user_id)
            if success:
                prompted_users = self.daily_prompt_state.setdefault('prompted_users', {})
                prompted_users[daily_user_id] = True
                self._save_daily_prompt_state()

    async def _get_http_session(self) -> aiohttp.ClientSession:
        """获取复用的 aiohttp.ClientSession（懒加载，自动重建已关闭的会话）"""
        if self._http_session is None or self._http_session.closed:
            self._http_session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=600), connector=aiohttp.TCPConnector(limit=0, ttl_dns_cache=300))
        return self._http_session

    async def terminate(self):
        """插件卸载/停用时清理资源（AstrBot 生命周期方法）。

        顺序原则：先释放监听端口（图片直传服务），再做可能耗时/阻塞的清理
        （停后端进程、落盘缓存）。否则热重载时端口迟迟不释放，新实例抢不到。
        """
        logger.info('[astrbot_plugin_overwatch_stats] 插件卸载中：开始清理资源')
        self._shutting_down = True
        # 对局英雄上下文是纯内存态：显式清空，热重载后不残留旧筛选
        try:
            self._match_hero_context.clear()
        except Exception:
            pass
        # 对局上下文同为纯内存态：清空后重载不会残留「刚拉过对局」的快捷通道
        try:
            self._match_context.clear()
        except Exception:
            pass
        # 重载保护：先把「已发出、未返回」的图片请求落盘，新实例启动后会重放并写入
        # 图片缓存（用户点「获取图片」可取）。必须在关闭 http session / 停后端之前执行。
        self._persist_inflight_requests()
        # 本实例的恢复任务随实例退出；未完成的恢复请求仍留在 pending 文件中由下次接手
        resume_task = getattr(self, '_resume_task', None)
        if resume_task and (not resume_task.done()):
            resume_task.cancel()
            try:
                await resume_task
            except asyncio.CancelledError:
                pass
        # 1) 最先释放端口：热重载后新实例可能立刻启动并争抢同一端口
        try:
            _media_server = getattr(self, '_media_url_server', None)
            if _media_server is not None:
                await _media_server.stop()
            self._media_url_server = None
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 停止图片直传服务异常: {e}')
        auto_task = getattr(self, '_auto_start_task', None)
        if auto_task and (not auto_task.done()):
            auto_task.cancel()
            try:
                await auto_task
            except (asyncio.CancelledError, Exception):
                pass
        try:
            if hasattr(self, 'deploy_manager'):
                await self.deploy_manager.cleanup()
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 停止后端进程异常: {e}')
        # 图片缓存索引：停刷前最后一次落盘，避免丢失尚未写入的条目
        try:
            if getattr(self, '_image_cache_service', None) is not None:
                self._image_cache_service.stop()
                self._image_cache_service.flush()
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 停止图片缓存服务异常: {e}')
        # 扫码监听任务：插件要卸载了，轮询没有必要继续（用户重发指令会起新的）
        login_tasks = dict(getattr(self, '_login_tasks', None) or {})
        for login_task in login_tasks.values():
            if not login_task.done():
                login_task.cancel()
        for login_task in login_tasks.values():
            try:
                await login_task
            except (asyncio.CancelledError, Exception):
                pass
        for task_attr in ('daily_prompt_reset_task', '_cleanup_task', '_concurrency_reset_task',
                          '_slot_reclaim_task', '_image_cache_flush_task'):
            task = getattr(self, task_attr, None)
            if task and (not task.done()):
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        if self._http_session and (not self._http_session.closed):
            await self._http_session.close()
        logger.info('[astrbot_plugin_overwatch_stats] 插件卸载完成：资源清理结束')

    # ── 重载保护：在途请求登记 / 落盘 / 启动重放 ──────────────

    def _mark_reload_window(self) -> None:
        """写入重载窗口标记（新实例初始化时调用）。"""
        try:
            self._reload_marker_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._reload_marker_path.with_name(self._reload_marker_path.name + '.tmp')
            tmp.write_text(json.dumps({'at': time.time()}), encoding='utf-8')
            tmp.replace(self._reload_marker_path)
        except Exception as e:
            logger.debug(f'[astrbot_plugin_overwatch_stats] 写入重载标记失败: {e}')

    def _is_reload_window(self) -> bool:
        """是否处于重载窗口：本实例已开始卸载，或刚被新实例接管。"""
        if getattr(self, '_shutting_down', False):
            return True
        try:
            data = json.loads(self._reload_marker_path.read_text(encoding='utf-8'))
            at = float(data.get('at') or 0)
            return at > 0 and (time.time() - at) <= self._RELOAD_MARKER_TTL
        except Exception:
            return False

    @staticmethod
    def _is_resumable_endpoint(endpoint: str) -> bool:
        """只重放普通图片接口，跳过对成本敏感的重接口，避免重复生成。"""
        if not endpoint or not endpoint.endswith('/image'):
            return False
        return True

    @staticmethod
    def _sanitize_inflight_payload(payload: dict) -> dict:
        """落盘前剔除 token 类字段，只保留重放必需的查询参数。"""
        if not isinstance(payload, dict):
            return {}
        blocked = {'token', 'customer_token', 'customertoken', 'xcxtoken'}
        return {k: v for k, v in payload.items() if str(k).lower() not in blocked}

    def _register_inflight_request(self, endpoint: str, payload: dict, base_url: str | None) -> str | None:
        """登记一条在途图片请求；返回清理用的 key（不可恢复的端点返回 None）。"""
        job = _ACTIVE_JOB.get()
        if not job or not self._is_resumable_endpoint(endpoint):
            return None
        key = str(job.get('job_id') or '')
        if not key:
            return None
        self._inflight_requests[key] = {
            'job_id': key,
            'user_key': str(job.get('user_key') or ''),
            'session_id': str(job.get('session_id') or ''),
            'command': str(job.get('command') or ''),
            'started_at': float(job.get('started_at') or time.time()),
            'endpoint': str(endpoint),
            'payload': self._sanitize_inflight_payload(payload),
            'base_url': str(base_url or ''),
        }
        return key

    def _clear_inflight_request(self, key: str | None) -> None:
        if key:
            self._inflight_requests.pop(key, None)

    def _persist_inflight_requests(self) -> None:
        """把未完成的在途请求写入 pending_requests.json，供新实例重放。

        与磁盘上已有条目合并：连续重载时，前一次尚未重放的请求不会被后一次覆盖。
        """
        try:
            existing: list = []
            if self._pending_requests_path.exists():
                try:
                    raw = json.loads(self._pending_requests_path.read_text(encoding='utf-8'))
                    if isinstance(raw, dict) and isinstance(raw.get('requests'), list):
                        existing = raw['requests']
                except Exception:
                    existing = []
            merged: dict[str, dict] = {}
            for item in existing + list(self._inflight_requests.values()):
                if not isinstance(item, dict):
                    continue
                key = f"{item.get('job_id') or ''}::{item.get('endpoint') or ''}"
                merged[key] = item
            if not merged:
                return
            self._pending_requests_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._pending_requests_path.with_name(self._pending_requests_path.name + '.tmp')
            tmp.write_text(
                json.dumps({'saved_at': time.time(), 'requests': list(merged.values())}, ensure_ascii=False),
                encoding='utf-8',
            )
            tmp.replace(self._pending_requests_path)
            logger.info(f'[astrbot_plugin_overwatch_stats] 已保存在途请求 {len(merged)} 条，等待新实例恢复')
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 保存在途请求失败: {e}')

    async def _resume_pending_requests(self) -> None:
        """新实例启动后重放重载前未完成的图片请求，成功后写入图片缓存供「获取图片」取回。"""
        await asyncio.sleep(self._RESUME_START_DELAY)
        try:
            # 本实例已接管，清除重载标记，恢复请求的连接错误按正常业务处理
            self._reload_marker_path.unlink(missing_ok=True)
        except Exception:
            pass
        path = self._pending_requests_path
        if not path.exists():
            return
        processing = path.with_name(path.name + '.processing')
        try:
            path.replace(processing)
        except Exception:
            processing = path
        try:
            raw = json.loads(processing.read_text(encoding='utf-8'))
            requests = raw.get('requests') if isinstance(raw, dict) else []
            if not isinstance(requests, list):
                requests = []
            now = time.time()
            jobs = [
                item for item in requests
                if isinstance(item, dict)
                and now - float(item.get('started_at') or 0) <= self._RESUME_MAX_AGE
                and self._is_resumable_endpoint(str(item.get('endpoint') or ''))
            ]
            if not jobs:
                return
            logger.info(f'[astrbot_plugin_overwatch_stats] 检测到 {len(jobs)} 条重载前未完成请求，开始恢复')
            sem = asyncio.Semaphore(self._RESUME_CONCURRENCY)

            async def _one(item: dict) -> None:
                async with sem:
                    if self._shutting_down:
                        return
                    endpoint = str(item.get('endpoint') or '')
                    payload = item.get('payload') if isinstance(item.get('payload'), dict) else {}
                    base_url = str(item.get('base_url') or '') or None
                    image, error, _ = await self._fetch_image(
                        endpoint, payload, timeout=300, retry=False, base_url=base_url
                    )
                    if not image:
                        logger.warning(f'[astrbot_plugin_overwatch_stats] 恢复请求失败: {endpoint} {error}')
                        return
                    user_key = str(item.get('user_key') or '')
                    command = str(item.get('command') or '')
                    if self._save_image_locally and self.temp_image_dir:
                        digest = hashlib.sha1(image).hexdigest()[:16]
                        img_path = self.temp_image_dir / f'{digest}_{time.time_ns()}.png'
                        await self._write_image_atomic(img_path, image)
                        if user_key:
                            self._record_image_cache_sync(user_key, str(img_path), command)
                    logger.info(
                        f'[astrbot_plugin_overwatch_stats] 已恢复重载前请求: {command or endpoint} user={user_key or "-"}'
                    )

            await asyncio.gather(*(_one(item) for item in jobs), return_exceptions=True)
            try:
                self._image_cache_service.flush()
            except Exception:
                pass
            logger.info(f'[astrbot_plugin_overwatch_stats] 重载前请求恢复完成: {len(jobs)} 条')
        except asyncio.CancelledError:
            # 恢复过程被再次重载打断：把未处理文件还原，交给下次启动继续
            try:
                if processing != path and processing.exists() and not path.exists():
                    processing.replace(path)
            except Exception:
                pass
            raise
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 恢复重载前请求异常: {e}')
        finally:
            if processing != path:
                try:
                    processing.unlink(missing_ok=True)
                except Exception:
                    pass

    def _is_qq_official(self, event: AstrMessageEvent) -> bool:
        """判断当前消息是否来自 QQ 官方机器人平台——委托 platform 适配器。"""
        return self._platform.is_qq_official(event)

    def _ensure_media_url_server(self) -> MediaURLServer:
        """懒创建插件侧图片静态服务（供 QQ URL 直传使用）。

        配置项填错（端口非整数等）时回退默认值，不抛异常打断指令。
        """
        if self._media_url_server is not None:
            return self._media_url_server

        def _as_int(key: str, default: int) -> int:
            try:
                return int(self.config.get(key, default) or default)
            except (TypeError, ValueError):
                logger.warning(f'[astrbot_plugin_overwatch_stats] 配置项 {key} 不是合法整数，回退默认值 {default}')
                return default

        self._media_url_server = MediaURLServer(
            self.plugin_data_dir / 'media_url',
            host=str(self.config.get('media_url_server_host', '0.0.0.0') or '0.0.0.0'),
            port=_as_int('media_url_server_port', 18357),
            public_base=str(self.config.get('media_public_base_url', '') or ''),
            ttl=_as_int('media_url_ttl', 900),
        )
        return self._media_url_server

    def _image_url_upload_enabled(self) -> bool:
        """图片 URL 直传总开关（配置项，默认关闭）。"""
        try:
            return bool(self.config.get('image_url_upload_enabled', False))
        except Exception:
            return False

    @staticmethod
    def _event_age_seconds(event: AstrMessageEvent) -> float:
        """当前事件距现在多少秒，用于判断被动回复的 msg_id 是否已过期。"""
        try:
            ts = float(getattr(getattr(event, 'message_obj', None), 'timestamp', 0) or 0)
        except (TypeError, ValueError):
            return 0.0
        return max(0.0, time.time() - ts) if ts > 0 else 0.0

    async def _try_send_images_by_url(
        self,
        event: AstrMessageEvent,
        imgs: list[bytes],
        command: str,
        *,
        force: bool = False,
    ) -> UrlSendResult | None:
        """尝试以 URL 直传发送图片；返回投递结果，None 表示调用方仍需走原生链路。

        返回 None 的任一情形（调用方据此回退 base64）：开关未开、非 QQ 官方平台、
        静态服务未就绪、全部上传失败。部分成功也返回结果（sent>0），避免重复发送；
        调用方可用 result.ok 判断是否整批送达。

        注意：面向用户的文案/异常一律不带图片直链，避免暴露服务器公网地址。

        超时语义：距原始消息超过被动回复窗口（msg_id 约 5 分钟过期）时改走
        srv_send_msg=True 的主动消息——被动回复此时注定失败，与「超时后补发」
        的既有策略一致。
        """
        if not (force or self._image_url_upload_enabled()):
            return None
        if not self._is_qq_official(event):
            return None
        payload = [data for data in imgs if data]
        if not payload:
            return None
        server = self._ensure_media_url_server()
        try:
            public_base = await server.start()
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 图片直传服务启动失败，回退原生发送: {e}')
            return None
        if not public_base:
            logger.warning('[astrbot_plugin_overwatch_stats] 图片直传服务缺少公网地址，回退原生发送')
            return None
        urls: list[str] = []
        for data in payload:
            url = await server.publish(data)
            if not url:
                logger.warning('[astrbot_plugin_overwatch_stats] 图片落盘为公网链接失败，回退原生发送')
                return None
            urls.append(url)
        stale = self._event_age_seconds(event) >= self._TIMEOUT_WARN_BEFORE
        # label 带上「主动」标记：超时场景走 srv_send_msg=True 直发
        result = await send_images_by_url(
            event,
            urls,
            concurrency=1,
            srv_send_msg=stale,
            label=f"{command}/主动" if stale else command,
            user=self._user_key(event),
        )
        # 成功与失败的明细均由 send_images_by_url 汇总成一条日志，此处只在回退时补记动作
        if result.sent <= 0:
            logger.debug(f'[astrbot_plugin_overwatch_stats] URL 直传不可用[{command}]，回退原生发送')
            for url in urls:
                await server.discard(url)
            return None
        # 已送达的图片立即删除静态服务上的副本（QQ 在 files 接口内已下载完成）；
        # 失败的那几张留给 TTL 清理，避免误删平台仍可能重试拉取的文件。
        for index, url in enumerate(urls, start=1):
            if index not in result.failed:
                await server.discard(url)
        # 直传成功不落本地缓存：图片已送达，无需为「获取图片」保留副本。
        return result

    @staticmethod
    async def _read_image_files(paths) -> list[bytes]:
        """批量读取本地图片（图片直传需要 bytes）；读失败的文件跳过。"""
        def _read() -> list[bytes]:
            out: list[bytes] = []
            for path in paths:
                try:
                    data = Path(path).read_bytes()
                except OSError:
                    continue
                if data:
                    out.append(data)
            return out

        return await asyncio.to_thread(_read)

    @staticmethod
    def _normalize_wake_prefix(raw) -> str:
        """把 `wake_prefix` 配置拍成一个前缀字符串（列表取第一个非空项）。"""
        if isinstance(raw, (list, tuple)):
            for item in raw:
                text = str(item or '').strip()
                if text:
                    return text
            return ''
        return str(raw or '').strip()

    def _wake_prefix(self, event: AstrMessageEvent | None = None) -> str:
        """AstrBot 当前的唤醒前缀（`wake_prefix`，默认 `/`），点击按钮插入的文本要带上它。

            群里的按钮只是把文本塞进输入框，用户回车发出去时既没有真实 @、也没有唤醒
            前缀，AstrBot 不会当指令派发（实测「ow 绑定」发出去毫无反应，必须写成
            「/ow 绑定」）。

            前缀一律现读 AstrBot 配置，不写死：有人把唤醒词改成 `!`、`。`、`ow` 之类
            也能跟上。优先取该会话生效的配置档案（umo 维度），读不到（或旧版没有这个
            参数）再退回全局配置；两层都读不到时返回空串，保持原样不硬塞。
            """
        config = None
        if event is not None:
            try:
                config = self.context.get_config(event.unified_msg_origin)
            except Exception as exc:
                logger.debug(f'[astrbot_plugin_overwatch_stats] 读取会话配置失败，改用全局配置: {exc}')
                config = None
        if config is None:
            try:
                config = self.context.get_config()
            except Exception as exc:
                logger.debug(f'[astrbot_plugin_overwatch_stats] 读取唤醒前缀失败，按钮文本不带前缀: {exc}')
                return ''
        try:
            raw = config.get('wake_prefix', '/')
        except Exception as exc:
            logger.debug(f'[astrbot_plugin_overwatch_stats] 读取唤醒前缀失败，按钮文本不带前缀: {exc}')
            return ''
        return self._normalize_wake_prefix(raw)

    def _format_markdown_by_platform(self, event: AstrMessageEvent, text: str) -> str:
        """
            根据平台环境动态处理文本：
            如果是 QQ 官方机器人：保留标签并对 text 和 show 属性进行 urlencode，
                并给标签 text 补上唤醒前缀（wake_prefix），否则点按钮发出去的只是普通消息
            如果是其他机器人：剥离 <qqbot-cmd-input> 和 <qqbot-cmd-enter> 标签，将其转化为普通文本格式
            ——具体实现见 core/platform/astrbot.py
            """
        return self._platform.format_text(event, text, wake_prefix=self._wake_prefix(event))

    @staticmethod
    def _is_retryable_backend_error(status: int, error_data) -> bool:
        """判断后端返回的错误是否属于可自动重试的瞬时错误。

        判定规则：
        - 软业务错误（bnet_not_found / summary_empty）不重试，直接按业务逻辑处理；
        - 上游限流（429 / too many requests）不重试，有专门提示；
        - 5xx（含 internal_error 包装的 ConnectTimeout 等）视为瞬时错误，自动重试；
        - 其他状态但 message/details 含超时/连接类关键词时也兜底重试。
        """
        if not isinstance(error_data, dict):
            return False
        if error_data.get('error') in ('bnet_not_found', 'summary_empty'):
            return False
        if status == 429 or 'too many requests' in str(error_data.get('message', '')).lower():
            return False
        if status >= 500:
            return True
        text = f"{error_data.get('details', '')} {error_data.get('message', '')}".lower()
        _kw = ('connecttimeout', 'readtimeout', 'writetimeout', 'timeouterror', 'timed out', 'timeout',
               'connectionreset', 'connectionrefused', 'remotedisconnected', 'econnreset', 'econnrefused')
        return any(k in text for k in _kw)

    def _log_backend_send(self, endpoint: str, payload: dict, attempt: int = 1) -> None:
        """向后端发请求时打一行 [SEND]（与后端 [RECV] 行毫秒级对齐，测量链路耗时）。

        at= 字段含毫秒，与后端 [RECV] 行的 at= 直接相减即得 插件→后端 的传输开销
        （同机部署时两端时钟一致，可直接对比）。
        """
        bnet = str(payload.get('bnet_id') or payload.get('bnetId') or payload.get('player1_bnet_id') or '-')
        at = datetime.now().strftime('%H:%M:%S.%f')[:-3]
        # base= 打实际目标地址（特权分流失效/地址漏填 /api/v2 时可直接看出打错节点）
        logger.info(
            f'[astrbot_plugin_overwatch_stats][SEND] {endpoint} bnet={bnet} attempt={attempt} '
            f'base={self._resolve_backend_url()} at={at}'
        )

    async def _resolve_player_role_id(self, bnet_id: str) -> str:
        """把战网 ID 解析成大神的数字 roleId（赛季总结接口只认数字 roleId）。

        走 `/dashen-profile` 的 JSON 接口，它内部已经做了名称→customerToken→bnetId
        的解析；这里只取解析结果，不渲染图片，开销很小。地址按主/备顺序尝试，与
        图片请求一致；全部失败返回空串，由调用方给用户可执行的提示，而不是拿错的
        值去请求赛季报告。
        """
        target = str(bnet_id or '').strip()
        if not target:
            return ''
        if target.isdigit():
            return target
        for base_url in self._candidate_backend_urls():
            try:
                session = await self._get_http_session()
                async with session.post(
                    f'{base_url}/dashen-profile', json={'bnet_id': target},
                    timeout=aiohttp.ClientTimeout(total=60),
                ) as resp:
                    if resp.status != 200:
                        logger.warning(f'解析 roleId 失败（HTTP {resp.status}）: {target} @ {base_url}')
                        continue
                    data = await resp.json()
            except Exception as e:
                logger.warning(f'解析 roleId 异常: {target} @ {base_url} | {e}')
                continue
            resolved = data.get('resolved') if isinstance(data, dict) else None
            role_id = str((resolved or {}).get('bnet_id') or '').strip() if isinstance(resolved, dict) else ''
            if role_id.isdigit():
                return role_id
        return ''

    def _dashen_account_for_role(self, role_id: str) -> dict | None:
        """找出 roleId 对应的那条大神账号（token 与 roleId 必须同属一个账号）。

        上游赛季报告接口用 token 鉴权、再用 roleId 取数据，两者不是同一个账号时
        直接 401——所以「拿谁的战绩」和「用谁的 token」必须成对，不能借用别人的
        账号 token 去查另一个玩家，否则只会报鉴权失败。
        """
        target = str(role_id or '').strip()
        for acc in self._dashen_accounts():
            if str(acc.get('role_id', '')) == target:
                return acc
        return None

    async def _fetch_image(self, endpoint: str, payload: dict=None, timeout: int=600, retry: bool=True, base_url: str | None=None) -> tuple[bytes | None, dict | None, str]:
        """请求后端图片接口，按「首选地址 → 备用地址」顺序容错。

        只配置了主地址时行为与单地址一致（含 5xx 自动重试）；配置了
        「备用后端地址」后，主地址连接失败立即切换下一个地址，每个地址只试
        一次，避免用户等待多轮 10 秒重试。业务错误（如 bnet_not_found）不切换。
        """
        candidates = self._candidate_backend_urls(base_url)
        if len(candidates) == 1:
            return await self._fetch_image_once(endpoint, payload, timeout, retry, candidates[0])
        last_result: tuple[bytes | None, dict | None, str] = (
            None, {'error': 'network_error', 'message': '后端不可达'}, 'network_error'
        )
        for index, candidate in enumerate(candidates):
            result = await self._fetch_image_once(endpoint, payload, timeout, False, candidate)
            if result[2] != 'network_error':
                return result
            last_result = result
            if index + 1 < len(candidates):
                logger.warning(f'后端地址不可达，切换备用地址重试: {candidate} → {candidates[index + 1]}')
        return last_result

    async def _fetch_image_once(self, endpoint: str, payload: dict=None, timeout: int=600, retry: bool=True, base_url: str | None=None) -> tuple[bytes | None, dict | None, str]:
        """向单个后端地址发一次图片请求（重试策略见 _fetch_image）。"""
        # auto 模式后端由插件自己托管：还没装好/没起来时给明确提示，而不是一句网络错误
        _manager = getattr(self, 'deploy_manager', None)
        if _manager is not None and _manager.is_auto_mode and not _manager.is_backend_ready:
            logger.warning(f'后端尚未就绪，跳过请求: {endpoint}')
            return (
                None,
                {'error': 'backend_not_ready', 'message': '后端尚未就绪：首次自动安装/启动需要几分钟；进度见 /ow 管理 状态、/ow 管理 部署日志'},
                'backend_not_ready',
            )
        # 后端起来了但还没填大神账号：占位账号取不到战绩数据，直接给可执行的提示。
        # 只拦走大神接口的端点；商店、补丁说明、英雄资料这类不依赖账号的照常放行。
        if (
            _manager is not None
            and _manager.is_auto_mode
            and endpoint.startswith('/dashen-')
            and not _manager.has_dashen_accounts
        ):
            logger.warning(f'未配置大神账号，跳过请求: {endpoint}')
            return (
                None,
                {'error': 'dashen_account_missing', 'message': '还没填大神账号：后端已装好，但要在「基础 → 大神账号」填 role_id 和 token 才能查战绩（填完保存即生效）'},
                'dashen_account_missing',
            )
        url = f'{base_url or self._resolve_backend_url()}{endpoint}'
        payload = payload or {}
        for attempt in ((1, 2) if retry else (1,)):  # 最多 2 次尝试（1 次自动重试），间隔 10 秒
            start_ts = time.time()
            self._log_backend_send(endpoint, payload, attempt)
            # 登记在途请求：正常返回/失败会清除；被取消（重载）时保留，由 terminate 落盘。
            req_key = self._register_inflight_request(endpoint, payload, base_url)
            request_cancelled = False
            try:
                session = await self._get_http_session()
                req_timeout = aiohttp.ClientTimeout(total=timeout) if timeout != 600 else None
                async with session.post(url, json=payload, timeout=req_timeout) as resp:
                    if resp.status == 200:
                        body = await resp.read()
                        # 200 不代表一定是图片：空 body / JSON 错误体一律按错误处理，
                        # 避免把无效数据当 .png 上传 QQ（富媒体上传返回 None → 重试风暴）。
                        # 先校验再记监控：无效响应不应计入成功 API 调用。
                        invalid_reason = _validate_image_bytes(body)
                        if invalid_reason:
                            logger.error(
                                f'Overstats API 返回无效图片数据(content_type={resp.content_type}, '
                                f'{invalid_reason}): {endpoint}'
                            )
                            self._report_monitor_error(f'后端返回无效图片数据({invalid_reason}): {endpoint}')
                            return (
                                None,
                                {'error': 'invalid_image', 'message': f'后端返回的图片数据无效（{invalid_reason}），请稍后重试'},
                                'invalid_image',
                            )
                        if self.monitor:
                            elapsed = int((time.time() - start_ts) * 1000)
                            asyncio.ensure_future(self.monitor.record_api(endpoint, True, elapsed))
                        return (body, None, '')
                    else:
                        try:
                            error_data = await resp.json()
                        except Exception:
                            if self.monitor:
                                elapsed = int((time.time() - start_ts) * 1000)
                                asyncio.ensure_future(self.monitor.record_api(endpoint, False, elapsed))
                            logger.error(f'Overstats API 返回了非 JSON 错误: {resp.status}')
                            self._report_monitor_error(f'后端返回非 JSON 错误: HTTP {resp.status} | {endpoint}')
                            return (None, {'error': 'non_json_error', 'message': 'API返回非JSON格式错误'}, 'non_json_error')
                        _soft_errors = {'bnet_not_found', 'summary_empty'}
                        _is_soft = isinstance(error_data, dict) and error_data.get('error') in _soft_errors
                        _retryable = retry and self._is_retryable_backend_error(resp.status, error_data)
                        if _retryable and attempt < 2:
                            if self.monitor:
                                elapsed = int((time.time() - start_ts) * 1000)
                                asyncio.ensure_future(self.monitor.record_api(endpoint, True, elapsed))
                            logger.warning(f'Overstats API 瞬时错误({resp.status})，10秒后自动重试（第2/2次）: {endpoint}')
                            await asyncio.sleep(10)
                            continue
                        if self.monitor:
                            elapsed = int((time.time() - start_ts) * 1000)
                            asyncio.ensure_future(self.monitor.record_api(endpoint, _is_soft, elapsed))
                        logger.error(f'Overstats API 错误: {resp.status} - {error_data}')
                        self._report_monitor_error(f'后端接口错误: HTTP {resp.status} | {endpoint} | {error_data}')
                        if isinstance(error_data, dict):
                            if error_data.get('error') == 'internal_error':
                                orig_msg = error_data.get('message', '')
                                error_data['message'] = f'{orig_msg}，网络波动，请重试'
                            if resp.status == 429 or 'too many requests' in str(error_data.get('message', '')).lower():
                                orig_msg = error_data.get('message', '')
                                error_data['message'] = f'{orig_msg}。使用人数过多，请稍后再试或尝试自部署 Overstats 或改用其它查询方式'
                            _friendly = _FRIENDLY_UPSTREAM_ERRORS.get(str(error_data.get('error') or ''))
                            if _friendly:
                                _details = error_data.get('details')
                                _mode = str(_details.get('mode') or '') if isinstance(_details, dict) else ''
                                error_data['message'] = _friendly.format(mode=_MODE_LABELS.get(_mode, '该'))
                        return (None, error_data, error_data.get('error', '') if isinstance(error_data, dict) else '')
            except asyncio.CancelledError:
                # 任务被取消（重载/卸载）：保留 inflight，由 terminate 落盘给新实例重放
                request_cancelled = True
                raise
            except Exception as e:
                # 重载窗口内的连接断开（Server disconnected / ClientConnectionError）：
                # 视为重载中断，静默取消而不是向用户推送 ❌；请求保留在 inflight 中等待重放。
                if self._is_reload_window() and isinstance(e, aiohttp.ClientConnectionError):
                    logger.warning(f'[astrbot_plugin_overwatch_stats] 重载窗口内连接断开，静默交给新实例恢复: {endpoint}')
                    request_cancelled = True
                    raise asyncio.CancelledError() from e
                if retry and attempt < 2:
                    logger.warning(f'网络请求异常，10秒后自动重试（第2/2次）: {e}')
                    await asyncio.sleep(10)
                    continue
                if self.monitor:
                    elapsed = int((time.time() - start_ts) * 1000)
                    asyncio.ensure_future(self.monitor.record_api(endpoint, False, elapsed))
                logger.error(f'网络请求异常: {e}')
                self._report_monitor_error(f'后端请求异常: {endpoint} | {e}', exc=e)
                return (None, {'error': 'network_error', 'message': str(e)}, 'network_error')
            finally:
                if not request_cancelled:
                    self._clear_inflight_request(req_key)
        return (None, {'error': 'retry_exhausted', 'message': '重试耗尽'}, 'retry_exhausted')

    async def _periodic_cleanup_loop(self):
        """每日凌晨 4 点兜底清理临时图片目录，并清理过期缓存索引。

        正常路径下图片在发送成功时已被 _discard_sent_images 立即删除，这里只清理
        发送失败/异常中断留下的残留（仍按 _IMAGE_CACHE_TTL 保留，供「获取图片」取回）。
        """
        try:
            while True:
                now = datetime.now()
                next4 = now.replace(hour=4, minute=0, second=0, microsecond=0)
                if now >= next4:
                    next4 += timedelta(days=1)
                wait_sec = max(1, (next4 - now).total_seconds())
                await asyncio.sleep(wait_sec)
                try:
                    now_ts = time.time()
                    count = 0
                    kept = 0
                    if self.temp_image_dir and self.temp_image_dir.exists():
                        for f in self.temp_image_dir.iterdir():
                            if not f.is_file():
                                continue
                            try:
                                if now_ts - f.stat().st_mtime > self._IMAGE_CACHE_TTL:
                                    f.unlink()
                                    count += 1
                                else:
                                    kept += 1
                            except Exception:
                                pass
                    self._prune_image_cache_index_sync(now_ts)
                    logger.info(f'[astrbot_plugin_overwatch_stats] 每日 4 点已清理 {count} 个临时图片文件，保留近 24 小时内 {kept} 个')
                except Exception as e:
                    logger.error(f'临时文件清理异常: {e}')
        except asyncio.CancelledError:
            pass

    @staticmethod
    async def _write_image_atomic(img_path: Path, data: bytes) -> None:
        """先写临时文件再 os.replace 原子替换，落盘走 executor。

        双保险杜绝「空文件 / 半截文件」被上传 QQ：
        1) 直接 write_bytes 到目标路径会先截断为 0 字节再写入，并发场景下
           上传方（botpy 读文件）可能正好读到 0 字节窗口 → QQ 富媒体上传
           返回 None → AstrBot 5×30s 重试风暴；
        2) os.replace 在同一文件系统内是原子操作，任何时刻路径上的文件完整。
        Windows 上目标文件恰被读取方占用时 replace 可能抛 PermissionError，
        短暂重试后兜底直写目标路径（部署环境为 Linux，rename 无此限制）。
        """
        tmp_path = img_path.with_name(f'{img_path.name}.{threading.get_ident()}.tmp')
        loop = asyncio.get_running_loop()

        def _write() -> None:
            tmp_path.write_bytes(data)
            for attempt in range(3):
                try:
                    os.replace(tmp_path, img_path)
                    return
                except PermissionError:
                    if attempt == 2:
                        break
                    time.sleep(0.05)
            img_path.write_bytes(data)
            try:
                tmp_path.unlink()
            except OSError:
                pass

        await loop.run_in_executor(None, _write)

    async def _build_image_chain(self, event: AstrMessageEvent, img_bytes: bytes, fallback_text: str='', command: str=''):
        """构建图片消息链（不含违规检测），返回 (消息结果, 本地落盘路径或 None)。

        落盘改走 executor，避免同步 write_bytes 阻塞事件循环。返回路径供调用方在
        发送成功后立即删除（见 _discard_sent_images）；发送失败则保留供「获取图片」取回。
        """
        if not img_bytes:
            return self._plain_error_result(event, fallback_text or '❌ 图片生成失败'), None
        try:
            img_path = None
            if self._save_image_locally:
                # 唯一文件名 + 原子写入：
                # - sha1 前缀保留内容可读性，time_ns 后缀保证不同请求即使内容相同
                #   也各自落盘，消除旧实现 hash(img_bytes) 同名路径的并发覆盖竞态；
                # - 临时文件 + replace 保证上传方读到的永远是完整文件。
                digest = hashlib.sha1(img_bytes).hexdigest()[:16]
                img_path = self.temp_image_dir / f'{digest}_{time.time_ns()}.png'
                await self._write_image_atomic(img_path, img_bytes)
                self._record_image_cache_sync(self._user_key(event), str(img_path), command)
                image_comp = Comp.Image.fromFileSystem(str(img_path))
            else:
                image_comp = Comp.Image.fromBytes(img_bytes)
            # 富媒体消息（图片，msg_type=7）不支持 @：按 QQ 官方接口文档，
            # @ 组件在此类消息中不会被渲染，只会原样显示为 at 标签文本，故不带 @。
            chain = [Comp.Plain('\n' if not fallback_text else f'\n{fallback_text}\n'), image_comp]
            return event.chain_result(chain), (str(img_path) if img_path else None)
        except Exception as e:
            logger.error(f'构建图片消息链时发生错误: {e}')
            return self._plain_error_result(event, fallback_text or '❌ 机器人构建图片组件失败'), None

    async def _send_image_result(self, event: AstrMessageEvent, img_bytes: bytes, command: str, fallback_text: str=''):
        """发送单张图片，自动捕获违规异常并封禁该指令。

        投递结果由发送探针判定（框架会吞掉 event.send 的异常，见 _install_send_probe）：
        确认送达才删除本地文件与缓存索引，未送达则保留给「获取图片」补发。
        命中 _IMAGE_CACHE_KEEP_COMMANDS 的指令不删，仍按 24 小时保留（当前集合为空）。
        """
        if await self._try_send_images_by_url(event, [img_bytes], command) is not None:
            return
        result, img_path = await self._build_image_chain(event, img_bytes, fallback_text, command)
        self._install_send_probe(event)
        try:
            yield result
        except Exception as exc:
            err_msg = str(exc)
            logger.error(f'发送图片消息失败[{command}]: {err_msg}')
            if '违规' in err_msg or 'violation' in err_msg.lower():
                await self._set_violation_ban(event, command)
                yield event.plain_result(self._VIOLATION_BAN_MSG.format(command=command, remain='12小时'))
            else:
                yield event.plain_result('❌ 发送图片失败，请稍后重试。')
        else:
            await self._discard_after_send(event, [img_path] if img_path else [], command)

    async def _send_cached_image_result(self, event: AstrMessageEvent, path: str, command: str):
        """补发「获取图片」单张：直接复用本地已缓存文件发送，只读不发写。

        与 _send_image_result（面向新生成图片，会经 _build_image_chain 落盘并登记索引）不同：
        补发的图片早已落盘并登记，此处只读文件发送，避免把同一图片反复 write_bytes + record，
        防止索引被重复追加、占满每用户配额（见 domain/image_cache.append_entry 不去重）。

        单张走本路径（与普通指令的单图消息结构一致：Plain('\\n') + 一张 Image.fromFileSystem）；
        两张及以上才合并为一条富媒体消息（见 _send_cached_images_result）。
        调用方需确保 path 已通过 _is_valid_cached_image_file 校验。
        补发确认送达后同样立即删除该文件（与「发出即删」一致），未送达则保留可再次取回；
        command 命中 _IMAGE_CACHE_KEEP_COMMANDS 时豁免（当前集合为空，等价于不豁免）。
        """
        self._install_send_probe(event)
        try:
            cached_bytes = await self._read_image_files([path])
            if cached_bytes and await self._try_send_images_by_url(event, cached_bytes, command) is not None:
                await self._discard_after_send(event, [path], command)
                return
            # 富媒体消息（图片，msg_type=7）不支持 @，故不带 @（同 _build_image_chain）。
            chain = [Comp.Plain('\n'), Comp.Image.fromFileSystem(path)]
            yield event.chain_result(chain)
        except Exception as exc:
            err_msg = str(exc)
            logger.error(f'发送缓存图片失败[{command}]: {path} | {err_msg}')
            if '违规' in err_msg or 'violation' in err_msg.lower():
                await self._set_violation_ban(event, command)
                yield event.plain_result(self._VIOLATION_BAN_MSG.format(command=command, remain='12小时'))
            else:
                yield event.plain_result('❌ 发送图片失败，请稍后重试。')
        else:
            await self._discard_after_send(event, [path], command)

    async def _send_cached_images_result(self, event: AstrMessageEvent, paths: list[str], command: str):
        """补发「获取图片」多张（≥2）：把本地缓存文件合并为一条富媒体消息发送。

        区别于 _send_image_result（面向新生成图片，会经 _build_image_chain 落盘并登记缓存索引）：
        补发的图片早已落盘并登记，此处只读文件发送，避免把同一图片反复 write_bytes + record，
        防止索引被重复追加、占满每用户配额（见 domain/image_cache.append_entry 不去重）。

        区别于旧的逐张发送（每条消息各一次上传+发送）：现在与「单局详细」一致，
        最多 4 张合并为一条 MessageChain，由 AstrBot 框架统一上传与投递——
        上传/发送调用次数从 N 次降到 1 次，显著缩小「上传图片API返回None」的
        触发面与 5×30s 重试风暴的影响范围。单张请走 _send_cached_image_result。
        调用方需确保 paths 均通过 _is_valid_cached_image_file 校验。
        补发确认送达后立即删除这批文件（与「发出即删」一致），未送达则保留可再次取回；
        command 命中 _IMAGE_CACHE_KEEP_COMMANDS 时豁免（当前集合为空，等价于不豁免）。
        """
        self._install_send_probe(event)
        try:
            cached_bytes = await self._read_image_files(paths)
            url_result = await self._try_send_images_by_url(event, cached_bytes, command) if cached_bytes else None
            if url_result is not None:
                # 整批送达才删除；部分失败时整批保留，避免丢掉未送达的那几张
                if url_result.ok:
                    await self._discard_after_send(event, paths, command)
                return
            # 富媒体消息（图片，msg_type=7）不支持 @，故不带 @（同 _build_image_chain）。
            chain = [Comp.Plain('\n')]
            for path in paths:
                chain.append(Comp.Image.fromFileSystem(path))
            yield event.chain_result(chain)
        except Exception as exc:
            err_msg = str(exc)
            logger.error(f'发送缓存图片失败[{command}] 共{len(paths)}张: {err_msg}')
            if '违规' in err_msg or 'violation' in err_msg.lower():
                await self._set_violation_ban(event, command)
                yield event.plain_result(self._VIOLATION_BAN_MSG.format(command=command, remain='12小时'))
            else:
                yield event.plain_result('❌ 发送图片失败，请稍后重试。')
        else:
            await self._discard_after_send(event, paths, command)

    async def _send_multiple_images_result(
        self, event: AstrMessageEvent, imgs_list: list[bytes], command: str, *, use_url: bool = True
    ):
        if use_url and imgs_list and await self._try_send_images_by_url(event, imgs_list, command) is not None:
            return
        saved_paths: list[str] = []
        self._install_send_probe(event)
        try:
            valid_images = [img for img in imgs_list if img]
            if not valid_images:
                yield self._plain_error_result(event, '❌ 未能获取到有效的图片数据')
                return
            # 同 _build_image_chain：富媒体消息不带 @（不会被渲染，只会显示成标签文本）
            chain = [Comp.Plain('\n')]
            for img_bytes in valid_images:
                if self._save_image_locally:
                    digest = hashlib.sha1(img_bytes).hexdigest()[:16]
                    img_path = self.temp_image_dir / f'{digest}_{time.time_ns()}.png'
                    # 同 _build_image_chain：唯一文件名 + 原子写，避免并发覆盖竞态与半截文件
                    await self._write_image_atomic(img_path, img_bytes)
                    self._record_image_cache_sync(self._user_key(event), str(img_path), command)
                    saved_paths.append(str(img_path))
                    chain.append(Comp.Image.fromFileSystem(str(img_path)))
                else:
                    chain.append(Comp.Image.fromBytes(img_bytes))
            try:
                yield event.chain_result(chain)
            except Exception as send_exc:
                err_msg = str(send_exc)
                logger.error(f'发送多图消息失败[{command}]: {err_msg}')
                if '违规' in err_msg or 'violation' in err_msg.lower():
                    await self._set_violation_ban(event, command)
                    yield event.plain_result(self._VIOLATION_BAN_MSG.format(command=command, remain='12小时'))
                else:
                    yield self._plain_error_result(event, '❌ 发送图片失败')
            else:
                # 发送成功：立即删除本批本地文件与索引（不再保留 24 小时；豁免指令除外）
                await self._discard_after_send(event, saved_paths, command)
        except Exception as e:
            logger.error(f'多图发送逻辑错误: {e}')
            yield self._plain_error_result(event, '❌ 多图发送失败')

    def _ensure_full_adapt_map(self) -> dict:
        """懒构建全量适配指令分发表：指令名/别名 -> 方法引用。

            仅收录业务查询指令；管理/部署类指令需真实@机器人触发（避免权限绕过）。
            表与 @filter.command 声明保持同步，新增业务指令时在此追加一行即可。
            注意：高成本 AI 指令不得加入此表，
            必须通过 @机器人显式触发。
            """
        if self._full_adapt_map is not None:
            return self._full_adapt_map
        table = [
            (['ow 帮助'], self.ow_help),
            (['ow 速查'], self.quick_guide_command),
            (['ow 绑定'], self.dashen_bind),
            (['ow 账号'], self.dashen_account),
            (['ow 扫码'], self.dashen_scan),
            (['ow 安装浏览器'], self.dashen_install_browser),
            (['ow 浏览器状态'], self.dashen_browser_status),
            (['ow 今日'], self.dashen_today),
            (['ow 昨日'], self.dashen_yesterday),
            (['ow 本周'], self.dashen_week),
            (['ow 赛季'], self.dashen_season_report),
            (['ow 数据'], self.dashen_profile),
            (['ow 对局'], self.dashen_match),
            (['ow 单局', 'ow 本局'], self.dashen_match_detail),
            (['ow 段位'], self.dashen_rank_history),
            (['ow 同玩'], self.dashen_sameplay),
            (['ow 快速强度'], self.quick_strength),
            (['ow 竞技强度'], self.competitive_strength),
            (['ow 快速云图'], self.quick_hero_treemap),
            (['ow 竞技云图'], self.competitive_hero_treemap),
            (['ow 地图云图'], self.map_treemap),
            (['ow 威能'], self.ow_hero_perk),
            (['ow 百科'], self.ow_hero_wiki),
            (['ow 英雄'], self.ow_hero_pick),
            (['ow 商店'], self.ow_shop),
            (['ow 赛事'], self.ow_esports),
            (['ow 分布'], self.get_rank_distribution),
            (['ow 活动'], self.ow_activities),
            (['ow 更新'], self.ow_patch_notes),
            (['ow 选禁榜'], self.ban_pick_stats),
            (['ow 省榜'], self.ow_rank_leaderboard),
            (['ow 绝活榜'], self.ow_hero_leaderboard),
            (['ow 对比'], self.ow_hero_compare),
            (['ow 猜猜'], self.ow_guess),
        ]
        m = {}
        for names, method in table:
            for n in names:
                m[n] = method
        self._full_adapt_map = m
        return m

    # 需要管理员权限的指令：无空格自动派发会绕过 @filter.permission_type 权限过滤，
    # 故仅收录进完整映射用于「防止误绑定」判断，不参与无空格自动派发。
    _ADMIN_CMD_NAMES = {
        'ow 管理 维护', 'ow 管理 封禁', 'ow 管理 解封', 'ow 管理 连通', 'ow 管理 状态',
        'ow 管理 部署', 'ow 管理 更新后端', 'ow 管理 停止后端', 'ow 管理 重启后端',
        'ow 管理 部署日志', 'ow 管理 后端日志', 'ow 管理 卸载', 'ow 管理 卸载确认',
        'ow 管理 卸载仅代码', 'ow 管理 卸载仅venv', 'ow 管理 卸载强制',
        'ow 管理 测试多图', 'ow 管理 测试多图2', 'ow 管理 测试单图',
    }

    def _ensure_full_cmd_map(self) -> dict:
        """完整指令名(含别称) -> 处理方法 映射，覆盖业务与 AI/管理类指令。

        用于「指令与参数之间不加空格」时也能正确识别（避免被误判为绑定战网账号）。
        管理类(ADMIN)指令不进入自动无空格派发，仅用于防止误绑定。
        """
        if self._full_cmd_map is not None:
            return self._full_cmd_map
        m = dict(self._ensure_full_adapt_map())
        extra = [
            (['ow 管理 帮助'], self.admin_menu),
            (['ow 管理 测试多图'], self.multi_image_test),
            (['ow 管理 测试多图2'], self.multi_image_test_by_url),
            (['ow 管理 测试单图'], self.single_image_test),
            (['ow 群 配置'], self.group_config_cmd),
            (['ow 群 适配开'], self.full_adapt_enable),
            (['ow 群 适配精确'], self.full_adapt_enable_direct),
            (['ow 群 适配关'], self.full_adapt_disable),
            # 以下为 ADMIN 权限指令：仅收录用于防止误绑定，不自动派发
            (['ow 管理 维护'], self.maintenance_cmd),
            (['ow 管理 封禁'], self.violation_ban_cmd),
            (['ow 管理 解封'], self.violation_unban_cmd),
            (['ow 管理 连通'], self.connection_test_cmd),
            (['ow 管理 状态'], self.ow_deploy_status_cmd),
            (['ow 管理 部署'], self.ow_deploy_cmd),
            (['ow 管理 更新后端'], self.ow_update_backend_cmd),
            (['ow 管理 停止后端'], self.ow_stop_backend_cmd),
            (['ow 管理 重启后端'], self.ow_restart_backend_cmd),
            (['ow 管理 部署日志'], self.ow_deploy_logs_cmd),
            (['ow 管理 后端日志'], self.ow_backend_logs_cmd),
            (['ow 管理 卸载'], self.ow_uninstall_backend_cmd),
            (['ow 管理 卸载确认'], self.ow_uninstall_backend_confirm),
            (['ow 管理 卸载仅代码'], self.ow_uninstall_backend_code_only),
            (['ow 管理 卸载仅venv'], self.ow_uninstall_backend_venv_only),
            (['ow 管理 卸载强制'], self.ow_uninstall_backend_force),
        ]
        for names, method in extra:
            for n in names:
                m[n] = method
        self._full_cmd_map = m
        return m

    def _match_known_command(self, text: str) -> str | None:
        """返回 text 命中的已注册指令全名（最长匹配优先），未命中返回 None。

        指令统一在 /ow 下，形如「ow 今日」「ow 管理 部署」，因此不能再按首个空格分词判断，
        必须整串前缀匹配，否则 'ow' 永远命不中任何具体指令。
        """
        t = re.sub(r'\s+', ' ', (text or '').strip().lstrip('/'))
        if not t:
            return None
        for cmd in sorted(self._ensure_full_cmd_map().keys(), key=len, reverse=True):
            if t == cmd or t.startswith(cmd + ' '):
                return cmd
        return None

    # 裸 `ow` 没配默认指令（或配了非法值）时的提示：一句话说清下一步，
    # 不用 AstrBot 核心那棵「每条子指令 + 整篇 docstring」的长树。
    _BARE_OW_HINT = '📖 参数不足：发送 /ow 帮助 查看指令导航，或 /ow 绑定 战网ID 开始查询。'

    def _resolve_bare_ow_command(self) -> str:
        """裸 `ow` 要执行的指令全名（取自「裸 ow 默认指令」）；未配置或非法时返回空串。

            只认业务指令（`_ensure_full_adapt_map` 里的键）：管理/部署类指令不在其中，
            保证裸 `ow` 不会变成绕过管理员权限的入口。配置值可写成 `今日` / `ow 今日` / `/ow 今日`。
            """
        raw = str(self.config.get('bare_ow_default_command', '') or '').strip()
        if not raw:
            return ''
        name = raw.lstrip('/').strip()
        if name.lower().startswith('ow'):
            name = name[2:].strip()
        name = re.sub(r'\s+', ' ', name)
        if not name:
            return ''
        full = f'ow {name}'
        return full if full in self._ensure_full_adapt_map() else ''

    @staticmethod
    def _parse_ow_digit_index(text: str) -> int | None:
        """把「ow 2」「/ow 2」这类带指令名的序号解析成 1~20 的整数，不符合返回 None。

            与裸数字的区别：带了 `ow` 就是明确表意（我知道自己在查战绩），
            所以不要求 5 分钟内的对局上下文；裸 `2` 才需要上下文。
            要求 `ow` 与数字之间有空白：「ow2」常是《守望先锋 2》这个游戏名的口语写法，
            不能当成「第 2 局」。
            """
        m = re.match(r'^/?[oO][wW][\s\u3000]+(\d{1,2})$', str(text or '').strip())
        if not m:
            return None
        num = int(m.group(1))
        return num if 0 < num <= 20 else None

    def _starts_with_known_command(self, text: str) -> bool:
        """判断文本(已去除前导斜杠)是否以某个已注册指令名开头，用于避免把指令误判为战网ID绑定。"""
        t = text.strip()
        if t.startswith('/'):
            t = t[1:].strip()
        if not t:
            return False
        for cmd in sorted(self._ensure_full_cmd_map().keys(), key=len, reverse=True):
            if t == cmd:
                return True
            if len(t) > len(cmd) and t.startswith(cmd) and not t[len(cmd)].isspace():
                return True
        return False

    @staticmethod
    def _get_cmd_param_names(method) -> list:
        try:
            return [p.name for p in inspect.signature(method).parameters.values()
                    if p.name not in ('self', 'event')]
        except Exception:
            return []

    async def _try_dispatch_no_space(self, event: AstrMessageEvent, text: str):
        """无空格指令派发：当消息形如「指令名+参数(无空格)」时，正确识别为对应指令并派发。

        返回 (已派发: bool, 结果列表: list)。
        ADMIN 权限指令不参与自动派发（防止绕过权限），交由原生 /指令 空格形式处理。
        """
        t = text.strip()
        if t.startswith('/'):
            t = t[1:].strip()
        if not t:
            return False, []
        cmd_map = self._ensure_full_cmd_map()
        # 关键：文本本身就是某个已注册指令名/别称时（如「今日总结」），禁止走无空格派发。
        # 否则会被更短的别称抢占（「今日」+ 后缀「总结」），把指令名后半截当作战网ID参数，
        # 导致已绑定用户也被提示"请输入战网ID"——「ow 今日/ow 昨日/ow 本周/ow 单局/
        # 长指令名以短名称为前缀」的指令会全部失效。
        # 此处返回 False，交由原生 @filter.command 或分词派发处理（参数为空 → 正常回落绑定账号）。
        if t in cmd_map:
            return False, []
        for cmd in sorted(cmd_map.keys(), key=len, reverse=True):
            if cmd in self._ADMIN_CMD_NAMES:
                continue
            if len(t) > len(cmd) and t.startswith(cmd):
                nxt = t[len(cmd)]
                if nxt.isspace():
                    # 正常带空格参数（原生/分词派发已覆盖，这里兜底）
                    rest = t[len(cmd):].strip()
                    method = cmd_map[cmd]
                    params = self._get_cmd_param_names(method)
                    parts = rest.split()
                    args = parts[:len(params)] + [''] * (len(params) - min(len(parts), len(params)))
                else:
                    # 无空格拼接：剩余部分作为第一个参数
                    rest = t[len(cmd):]
                    method = cmd_map[cmd]
                    params = self._get_cmd_param_names(method)
                    if not params:
                        continue
                    args = [rest] + [''] * (len(params) - 1)
                try:
                    results = []
                    async for r in method(event, *args[:len(params)]):
                        results.append(r)
                    event.stop_event()
                    return True, results
                except Exception as e:
                    logger.debug(f'无空格指令派发失败（{cmd}）: {e}')
                    return True, []
        return False, []

    def _get_quick_guide(self, event: AstrMessageEvent, unmatched_cmd: str | None = None) -> str:
        """根据平台返回快速指南，可附带未匹配指令提示"""
        header = ""
        if unmatched_cmd:
            cmd_display = unmatched_cmd[:50] + ("..." if len(unmatched_cmd) > 50 else "")
            header = f"❌ `{cmd_display}` 暂时未匹配到指令\n\n"
        text = header + f"""📌 {_PLUGIN_DISPLAY_NAME} · 快速指南

🔗 ➤ <qqbot-cmd-input text="ow 绑定 " show="绑定" reference="false" />示例：ow 绑定 Player#12345
📷 ➤ <qqbot-cmd-input text="ow 扫码 " show="扫码" reference="false" />扫码取大神凭据（查赛季总结用）➤ <qqbot-cmd-input text="ow 安装浏览器 " show="安装浏览器" reference="false" />首次使用先装浏览器
📊 ➤ <qqbot-cmd-input text="ow 今日 " show="今日" reference="false" /> ➤ <qqbot-cmd-input text="ow 昨日 " show="昨日" reference="false" /> ➤ <qqbot-cmd-input text="ow 本周 " show="本周" reference="false" />
📈 ➤ <qqbot-cmd-input text="ow 数据 " show="数据" reference="false" /> ➤ <qqbot-cmd-input text="ow 对局 " show="对局" reference="false" /> ➤ <qqbot-cmd-input text="ow 单局 " show="单局" reference="false" />
💪 ➤ <qqbot-cmd-input text="ow 快速强度 " show="快速强度" reference="false" /> ➤ <qqbot-cmd-input text="ow 竞技强度 " show="竞技强度" reference="false" />
☁️ ➤ <qqbot-cmd-input text="ow 快速云图 " show="快速云图" reference="false" /> ➤ <qqbot-cmd-input text="ow 竞技云图 " show="竞技云图" reference="false" /> ➤ <qqbot-cmd-input text="ow 地图云图 " show="地图云图" reference="false" />
📖 ➤ <qqbot-cmd-input text="ow 百科 " show="百科" reference="false" />英雄名 可选问题 ➤ <qqbot-cmd-input text="ow 威能 " show="威能" reference="false" />英雄名
📋 全部功能 <qqbot-cmd-input text="ow 帮助 " show="ow 帮助" reference="false" />
💡 必须<qqbot-cmd-input text=" " show="@机器人" reference="false"/>，不能复制纯文本识别不到
💡 大部分指令都可以带 战网id 参数，查询对应的数据，无需重新绑定
"""
        return self._format_markdown_by_platform(event, text)


    def _get_binds_file_path(self) -> Path:
        bot_id = 'default'
        try:
            if hasattr(self.context, 'get_config'):
                bot_identity = self.context.get_config().active_bot_identity
                if bot_identity:
                    bot_id = str(bot_identity)
        except Exception:
            pass
        file_path = self.plugin_data_dir / f'binds_{bot_id}.json'
        if not file_path.exists():
            try:
                with open(file_path, 'w', encoding='utf-8') as f:
                    json.dump({}, f, ensure_ascii=False, indent=4)
            except Exception as e:
                logger.error(f'创建机器人 [{bot_id}] 的绑定文件失败: {e}')
        return file_path

    def _load_binds(self) -> dict:
        try:
            file_path = self._get_binds_file_path()
            if file_path.exists():
                with open(file_path, 'r', encoding='utf-8') as f:
                    return json.load(f)
        except Exception as e:
            logger.error(f'读取绑定明文文件失败: {e}')
        return {}

    def _binds_cache_get_all(self) -> dict:
        """绑定表内存缓存：首次从磁盘惰性加载，之后常驻内存；写路径经 _save_binds 同步刷新。

        读路径（_get_user_bind_id）直接走此字典，不再每条指令持 file_lock 同步读盘——
        消除高峰期全局锁串行与事件循环阻塞（CPython 下 dict.get 原子，读无需加锁）。
        """
        mem = self._binds_mem
        if mem is None:
            loaded = self._load_binds()
            # 仅当仍为 None 时才落地，避免首次「并发读 + 并发写」互相覆盖
            # （后者可能已含刚写入的绑定，被前者的旧快照覆盖会短暂丢失该绑定）。
            if self._binds_mem is None:
                self._binds_mem = loaded
            mem = self._binds_mem
        return mem

    def _save_binds(self, data: dict):
        # 落盘同时刷新内存缓存，保持「内存即权威、磁盘为持久化」
        self._binds_mem = data
        try:
            file_path = self._get_binds_file_path()
            with open(file_path, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=4)
        except Exception as e:
            logger.error(f'保存绑定明文文件失败: {e}')

    async def _get_user_bind_id(self, user_id: str) -> str | None:
        user_key = str(user_id)
        binds = self._binds_cache_get_all()
        cached = binds.get(user_key)
        if cached is not None:
            return self._bind_record_bnet_id(cached) or None
        # 内存未命中：兼容旧 KV 存储，仅查一次；命中后迁入内存缓存并落盘
        try:
            old_kv_key = f'bind_{user_id}'
            old_bnet_id = await self.get_kv_data(old_kv_key, None)
            if old_bnet_id:
                async with self.file_lock:
                    binds[user_key] = self._build_bind_record(str(old_bnet_id))
                    self._save_binds(binds)
                return str(old_bnet_id)
        except Exception as e:
            logger.error(f'[astrbot_plugin_overwatch_stats] 迁移数据失败: {e}')
        return None

    # 一人最多几个账号：防误用，也避免 /ow 账号 列表刷屏（与 GsCore 端保持同一上限）
    MAX_BIND_ACCOUNTS = 5

    @staticmethod
    def _bind_accounts(raw: object) -> list[dict]:
        """把任意历史形态的绑定记录归一成账号列表 `[{bnet_id, bound_at, note}]`。

        支持三种形态：纯字符串（最早）、`{bnet_id, bound_at}`（单人版）、
        `{accounts: [...], active: "昵称#12345"}`（多账号版）。读路径只归一、不改盘。
        """
        if isinstance(raw, str):
            bnet = raw.strip()
            return [{'bnet_id': bnet, 'bound_at': '', 'note': ''}] if bnet else []
        if not isinstance(raw, dict):
            return []
        accs = raw.get('accounts')
        if isinstance(accs, list):
            out: list[dict] = []
            for item in accs:
                if isinstance(item, str):
                    bnet = item.strip()
                    if bnet:
                        out.append({'bnet_id': bnet, 'bound_at': '', 'note': ''})
                elif isinstance(item, dict):
                    bnet = str(item.get('bnet_id') or '').strip()
                    if bnet:
                        # 保留 role_id / token / dashen_at 等扩展字段，只归一战网相关的三项
                        entry = dict(item)
                        entry['bnet_id'] = bnet
                        entry['bound_at'] = str(item.get('bound_at') or '')
                        entry['note'] = str(item.get('note') or '')
                        out.append(entry)
            if out:
                return out
        bnet = str(raw.get('bnet_id') or '').strip()
        if not bnet:
            return []
        return [{'bnet_id': bnet, 'bound_at': str(raw.get('bound_at') or ''), 'note': ''}]

    @classmethod
    def _bind_active_account(cls, raw: object) -> dict:
        """当前使用的账号：`active` 指向的那条，找不到就退回第一条（与 GsCore 一致）。"""
        accounts = cls._bind_accounts(raw)
        if not accounts:
            return {'bnet_id': '', 'bound_at': '', 'note': ''}
        active = str(raw.get('active') or '').strip() if isinstance(raw, dict) else ''
        if active:
            for account in accounts:
                if account['bnet_id'] == active:
                    return account
        return accounts[0]

    @classmethod
    def _bind_record_bnet_id(cls, raw: object) -> str:
        """从绑定记录取**当前**战网 ID；兼容旧格式（纯字符串）与单账号字典。"""
        return str(cls._bind_active_account(raw).get('bnet_id') or '').strip()

    @classmethod
    def _bind_record_view(cls, user_id: str, raw: object) -> dict:
        """把一条绑定记录拍平成面板用的行：旧格式缺的字段留空，不报错、不改盘。"""
        rec = raw if isinstance(raw, dict) else {}
        accounts = cls._bind_accounts(raw)
        active = cls._bind_active_account(raw)
        return {
            'user_id': str(user_id),
            'bnet_id': active['bnet_id'],
            'role_id': str(active.get('role_id') or ''),
            'dashen_logged': bool(str(active.get('role_id') or '').strip() and str(active.get('token') or '').strip()),
            'sender_name': str(rec.get('sender_name') or ''),
            'platform': str(rec.get('platform') or ''),
            'bot_id': str(rec.get('bot_id') or ''),
            'group_id': str(rec.get('group_id') or ''),
            'session': str(rec.get('session') or ''),
            'bound_at': active['bound_at'],
            'updated_at': str(rec.get('updated_at') or ''),
            'accounts': [
                {**account, 'is_active': account['bnet_id'] == active['bnet_id']}
                for account in accounts
            ],
        }

    @classmethod
    def _build_bind_record(
        cls,
        bnet_id: str,
        *,
        sender_name: str = '',
        platform: str = '',
        bot_id: str = '',
        group_id: str = '',
        session: str = '',
        bound_at: str = '',
        previous: object = None,
        stamp_first_bind: bool = False,
    ) -> dict:
        """构造绑定记录：把 `bnet_id` 并进该用户的账号列表并设为当前。

        只增不删——已有账号保持原样（含各自的首次绑定时间），新账号追加并激活；
        `bound_at` 只在「这条账号还没有时间」时写入，用户当下真的发指令绑定才盖上此刻
        （`stamp_first_bind=True`），导入/拉取资料没有真实时间就留空，不编造。
        """
        now = datetime.now().astimezone().isoformat(timespec='seconds')
        prev = previous if isinstance(previous, dict) else {}
        accounts = [dict(account) for account in cls._bind_accounts(previous)]
        target = next((a for a in accounts if a['bnet_id'] == bnet_id), None)
        if target is None:
            target = {'bnet_id': bnet_id, 'bound_at': '', 'note': ''}
            accounts.append(target)
        given_bound_at = str(bound_at or '').strip()
        if given_bound_at:
            target['bound_at'] = given_bound_at
        elif not target['bound_at'] and stamp_first_bind:
            target['bound_at'] = now
        # 扫码时还没绑战网、先暂存在记录上的大神凭据，绑定成功后并入这条账号
        pending = prev.get('pending_dashen') if isinstance(prev.get('pending_dashen'), dict) else None
        if pending and not target.get('role_id'):
            target['role_id'] = str(pending.get('role_id') or '')
            target['token'] = str(pending.get('token') or '')
            target['dashen_name'] = str(pending.get('name') or '')
            target['dashen_at'] = str(pending.get('dashen_at') or '')
            pending = None
        record = {
            'accounts': accounts,
            'active': bnet_id,
            'sender_name': sender_name or str(prev.get('sender_name') or ''),
            'platform': platform or str(prev.get('platform') or ''),
            'bot_id': bot_id or str(prev.get('bot_id') or ''),
            'group_id': group_id or str(prev.get('group_id') or ''),
            'session': session or str(prev.get('session') or ''),
            'updated_at': now,
        }
        if pending:
            record['pending_dashen'] = pending
        return record

    async def _set_user_bind_id(
        self,
        user_id: str,
        bnet_id: str,
        *,
        sender_name: str = '',
        group_id: str = '',
        platform: str = '',
        bot_id: str = '',
        session: str = '',
        bound_at: str = '',
        stamp_first_bind: bool = True,
    ):
        async with self.file_lock:
            binds = self._binds_cache_get_all()
            key = str(user_id)
            binds[key] = self._build_bind_record(
                bnet_id,
                sender_name=sender_name,
                platform=platform,
                bot_id=bot_id,
                group_id=group_id,
                session=session,
                bound_at=bound_at,
                previous=binds.get(key),
                stamp_first_bind=stamp_first_bind,
            )
            self._save_binds(binds)
        # 绑定变更后立即使提示服务的战网 ID 缓存失效，避免使用旧 ID 生成提示文案
        try:
            self._notice_service.invalidate_bind_cache(str(user_id))
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 绑定缓存失效失败: {e}')
        # 磁盘绑定表已是权威存储，旧 KV 同名 key 不再有读取路径，顺手清掉避免长期残留
        try:
            await self.delete_kv_data(f'bind_{user_id}')
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 清理旧绑定 KV 失败: {e}')

    async def _switch_user_account(self, user_id: str, selector: str) -> tuple[dict | None, str]:
        """切换当前账号：`selector` 可以是 1 起的序号，也可以是战网 ID。返回 (账号, 错误文案)。"""
        key = str(user_id)
        async with self.file_lock:
            binds = self._binds_cache_get_all()
            raw = binds.get(key)
            accounts = self._bind_accounts(raw)
            if not accounts:
                return None, '你还没有绑定战网账号，先发「ow 绑定 昵称#12345」'
            selector = str(selector or '').strip()
            target = None
            if selector.isdigit():
                index = int(selector)
                if 1 <= index <= len(accounts):
                    target = accounts[index - 1]
                else:
                    return None, f'❌ 序号超出范围：你当前有 {len(accounts)} 个账号'
            else:
                target = next((a for a in accounts if a['bnet_id'] == selector), None)
            if target is None:
                return None, f'❌ 没有这个账号：{selector}'
            rec = raw if isinstance(raw, dict) else {}
            binds[key] = {
                'accounts': accounts,
                'active': target['bnet_id'],
                'sender_name': str(rec.get('sender_name') or ''),
                'platform': str(rec.get('platform') or ''),
                'bot_id': str(rec.get('bot_id') or ''),
                'group_id': str(rec.get('group_id') or ''),
                'session': str(rec.get('session') or ''),
                'updated_at': datetime.now().astimezone().isoformat(timespec='seconds'),
                **({'pending_dashen': rec['pending_dashen']} if isinstance(rec.get('pending_dashen'), dict) else {}),
            }
            self._save_binds(binds)
        try:
            self._notice_service.invalidate_bind_cache(key)
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 切换账号后清理提示缓存失败: {e}')
        return dict(target), ''

    async def _remove_user_account(self, user_id: str, selector: str = '') -> tuple[dict | None, str]:
        """删掉一个账号（不给 selector 就是当前账号）；删的是当前账号时把剩下的第一个顶上。"""
        key = str(user_id)
        async with self.file_lock:
            binds = self._binds_cache_get_all()
            raw = binds.get(key)
            accounts = self._bind_accounts(raw)
            if not accounts:
                return None, '你还没有绑定战网账号'
            selector = str(selector or '').strip()
            if not selector:
                target = self._bind_active_account(raw)
            elif selector.isdigit():
                index = int(selector)
                if not 1 <= index <= len(accounts):
                    return None, f'❌ 序号超出范围：你当前有 {len(accounts)} 个账号'
                target = accounts[index - 1]
            else:
                target = next((a for a in accounts if a['bnet_id'] == selector), None)
            if target is None:
                return None, f'❌ 没有这个账号：{selector}'
            rest = [a for a in accounts if a['bnet_id'] != target['bnet_id']]
            if not rest:
                binds.pop(key, None)
            else:
                rec = raw if isinstance(raw, dict) else {}
                active = self._bind_active_account(raw)['bnet_id']
                binds[key] = {
                    'accounts': rest,
                    'active': active if active != target['bnet_id'] else rest[0]['bnet_id'],
                    'sender_name': str(rec.get('sender_name') or ''),
                    'platform': str(rec.get('platform') or ''),
                    'bot_id': str(rec.get('bot_id') or ''),
                    'group_id': str(rec.get('group_id') or ''),
                    'session': str(rec.get('session') or ''),
                    'updated_at': datetime.now().astimezone().isoformat(timespec='seconds'),
                    **({'pending_dashen': rec['pending_dashen']} if isinstance(rec.get('pending_dashen'), dict) else {}),
                }
            self._save_binds(binds)
        try:
            self._notice_service.invalidate_bind_cache(key)
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 删除账号后清理提示缓存失败: {e}')
        return dict(target), ''

    async def _user_accounts(self, user_id: str) -> list[dict]:
        """该用户全部账号（带 is_active 标记），按绑定顺序。"""
        raw = self._binds_cache_get_all().get(str(user_id))
        active = self._bind_active_account(raw)['bnet_id']
        return [
            {**account, 'is_active': account['bnet_id'] == active}
            for account in self._bind_accounts(raw)
        ]

    async def _resolve_at_target(self, event: AstrMessageEvent, at_qq: str) -> str:
        """把「被 @ 者的 ID」换成其绑定的战网 ID；没绑定则打标记并返回空串。"""
        target_id = await self._get_user_bind_id(at_qq)
        if target_id:
            return target_id
        # 记在事件上而不是实例上：同一实例会并发处理多条消息
        event.set_extra('overstats_at_unbound', at_qq)
        return ''

    def _extract_all_at_from_components(self, event: AstrMessageEvent) -> list[str]:
        """按出现顺序取消息 At 组件里的全部被 @ 者 ID（去重，结构化，不依赖 message_str）。

        某些 aiocqhttp 协议端取群成员信息失败时，适配器会把 @ 从 message_str 丢掉，
        只在 message 组件链里留下 At；此时文本解析必然失败，这里补一条结构化兜底。
        排除机器人自己、@全体 与 QQ 官方占位。
        """
        try:
            self_id = str(event.get_self_id())
        except Exception:
            self_id = ''
        skip = {self_id, 'qq_official', 'unknown_selfid', 'all'}
        found: list[str] = []
        try:
            for comp in event.get_messages():
                if not isinstance(comp, Comp.At):
                    continue
                qq = str(getattr(comp, 'qq', '') or '')
                if qq and qq not in skip and qq not in found:
                    found.append(qq)
        except Exception as e:
            logger.debug(f'[astrbot_plugin_overwatch_stats] 解析 At 组件失败: {e}')
        return found

    def _extract_at_from_components(self, event: AstrMessageEvent) -> str:
        """从消息的 At 组件里取第一个被 @ 的目标 ID（单人指令用）。"""
        found = self._extract_all_at_from_components(event)
        return found[0] if found else ''

    @staticmethod
    def _extract_all_at_qq(text: str) -> list[str]:
        """按出现顺序取出文本里所有 @ 目标的 ID（去重）。

        兼容 aiocqhttp 的 `@昵称(QQ号)`（昵称可带空格）与 QQ 官方的
        `<@!openid>` / `<qqbot-at-user id="openid"/>` 两种写法。
        """
        t = str(text or '')
        found: list[str] = []
        for match in re.finditer(r'@[^@()\n]*\((\d{4,})\)', t):
            found.append(match.group(1))
        for match in re.finditer(r'<qqbot-at-user\s+id="([^"]+)"', t):
            found.append(match.group(1))
        for match in re.finditer(r'<@!?([^>\s]+)>', t):
            found.append(match.group(1))
        out: list[str] = []
        for qq in found:
            if qq not in out:
                out.append(qq)
        return out

    async def _get_self_bnet_id(self, event: AstrMessageEvent) -> str:
        """取发送者自己的绑定战网 ID（不把消息里 @ 的人当成自己）。"""
        try:
            user_id = str(event.get_sender_id())
        except Exception:
            return ''
        return await self._get_user_bind_id(user_id) or ''

    async def _resolve_at_targets(self, event: AstrMessageEvent, cmd: str) -> tuple[list[str], str | None]:
        """把本条消息里 @ 的所有目标按顺序解析成对方绑定的战网 ID。

        文本里取不到时回落到 At 组件。任何一个未绑定都直接返回错误文案（不出图）。
        """
        at_ids = self._extract_all_at_qq(getattr(event, 'message_str', '') or '')
        # 文本可能只带上了部分 @（适配器丢 @ 时），用 At 组件补齐缺失的目标
        for qq in self._extract_all_at_from_components(event):
            if qq not in at_ids:
                at_ids.append(qq)
        resolved: list[str] = []
        unbound: list[str] = []
        for at_qq in at_ids:
            bind_id = await self._get_user_bind_id(at_qq)
            if bind_id:
                resolved.append(bind_id)
            else:
                unbound.append(at_qq)
        if unbound:
            event.set_extra('overstats_at_unbound', unbound[0])
            return [], self._bnet_err(cmd, event)
        return resolved, None

    def _fill_at_bids(self, args: list[str], at_bids: list[str]) -> list[str]:
        """把参数里出现的 @ 按顺序替换成已解析的战网 ID；文本丢了 @ 时补进空位。

        只替换「本身是一个 @ 参数」的位置，不动显式战网 ID、英雄名等普通参数。
        """
        out = list(args)
        idx = 0
        for i, arg in enumerate(out):
            if idx >= len(at_bids):
                break
            if arg and self._extract_at_qq(arg):
                out[i] = at_bids[idx]
                idx += 1
        rest = at_bids[idx:]
        if rest:
            j = 0
            for i, arg in enumerate(out):
                if j >= len(rest):
                    break
                if not str(arg or '').strip():
                    out[i] = rest[j]
                    j += 1
        return out

    async def _get_bnet_id(self, event: AstrMessageEvent, input_id: str='') -> str:
        if input_id and input_id.strip():
            at_qq = self._extract_at_qq(input_id)
            if at_qq:
                # @某人：查对方绑定的战网ID，不再回落到发送者自己的账号
                return await self._resolve_at_target(event, at_qq)

            clean_id = input_id.strip().lstrip('@')
            nickname = self._get_bot_nickname(event)
            if nickname and clean_id.lower().startswith(nickname.lower()):
                clean_id = clean_id[len(nickname):]
            if '#' in clean_id or '＃' in clean_id:
                return clean_id
            # 传入了非法战网ID（如派发误伤把指令名后半截串成参数）时，不当作"显式指定别人"，
            # 回落到发送者的绑定账号，避免已绑定用户收到"请输入战网ID"。

        # 文本里没拿到目标：可能是 @ 被适配器从 message_str 丢了，用 At 组件再补一次
        component_qq = self._extract_at_from_components(event)
        if component_qq:
            return await self._resolve_at_target(event, component_qq)

        user_id = event.get_sender_id()
        bind_id = await self._get_user_bind_id(user_id)
        return bind_id

    def _extract_at_qq(self, text: str) -> str:
        """从 AstrBot 的 @ 文本里取出第一个被 @ 的目标 ID。

        兼容 aiocqhttp 的 `@昵称(QQ号)`（昵称可带空格）与 QQ 官方的
        `<@!openid>` / `<qqbot-at-user id="openid"/>` 两种写法。
        返回空串表示不是可识别的 @ 形式。
        """
        found = self._extract_all_at_qq(text)
        return found[0] if found else ''

    def _parse_treemap_args(self, arg1: str='', arg2: str='') -> tuple[str | None, str | None]:
        bnet_id = None
        season = None
        if arg1 and arg2:
            bnet_id = arg1
            season = arg2
        elif arg1:
            if arg1.isdigit():
                season = arg1
            else:
                bnet_id = arg1
        return (bnet_id, season)

    def _parse_profile_args(self, arg1: str='', arg2: str='') -> tuple[str | None, str]:
        bnet_id = None
        mode = 'quick'
        for arg in [arg1, arg2]:
            if not arg:
                continue
            if arg in ['快速', 'quick']:
                mode = 'quick'
            elif arg in ['竞技', 'competitive']:
                mode = 'competitive'
            else:
                bnet_id = arg
        return (bnet_id, mode)

    def _extract_keywords(self, args) -> tuple[list[str], dict]:
        """从位置参数中识别中文关键词，返回 (剩下的位置参数, 命中的字段字典)。
            关键词可无序、可省略、可混用；非关键词一律保留为位置参数。"""
        positional, fields = ([], {})
        for a in args:
            if a is None:
                continue
            a = str(a).strip()
            if not a:
                continue
            hit = self._KEYWORD_MAP.get(a)
            if hit:
                fields.update(hit)
            else:
                positional.append(a)
        return (positional, fields)

    def _mode_filter_gate(self, event: AstrMessageEvent, args: list[str | None], cmd: str, reason: str) -> MessageEventResult | None:
        """参数里出现「快速/竞技」时返回可直接 yield 的说明结果，否则返回 None。

        只给不支持模式筛选的指令用（今日/昨日/本周/赛季/对局/单局）。这些指令的模式
        关键词以前会被静默吞掉——用户以为筛过了，实际拿到的是全模式混算的结果。
        """
        for arg in args:
            token = str(arg or '').strip()
            if token.lower() in self._MODE_FILTER_KEYWORDS:
                return self._plain_error_result(
                    event,
                    f'⚠️ {cmd}不支持按模式筛选：{reason}\n{self._MODE_FILTER_HINT}',
                )
        return None

    # ===================== 事件监听器（必须保留在 main.py） =====================

    @filter.on_decorating_result()
    async def keep_cmd_tags_out_of_t2i(self, event: AstrMessageEvent) -> None:
        """带 QQ 指令标签的回复不走「文本转图片」，否则按钮永远是纯文本。

            AstrBot 的全局 t2i（`t2i` + `t2i_word_threshold`）会把超过阈值的纯文本
            回复整段渲染成图片；图片里的 `<qqbot-cmd-input>` 只会原样显示成标签
            （还带 urlencode 出来的 `%E7%BB%91%E5%AE%9A`），QQ 客户端不会把它变成
            可点按钮——帮助、速查这类长回复因此全军覆没。

            这里在落图前把这类回复的 t2i 关掉，让它继续以 markdown 消息发出，
            指令标签才能被 QQ 渲染成按钮。其他平台在 `format_text` 阶段已把标签
            剥成纯文本，正文里不再有标签，因此不受影响（长文本仍可照常出图）。
            """
        try:
            result = event.get_result()
        except Exception as exc:  # 钩子异常不能打断发送流程
            logger.debug(f'[astrbot_plugin_overwatch_stats] 读取待发送结果失败: {exc}')
            return
        if result is None:
            return
        chain = getattr(result, 'chain', None) or []
        text = ''.join(str(getattr(comp, 'text', '') or '') for comp in chain)
        if '<qqbot-cmd-input' not in text and '<qqbot-cmd-enter' not in text:
            return
        disable_t2i = getattr(result, 'use_t2i', None)
        if callable(disable_t2i):
            disable_t2i(False)

    # ---------------- 指令集：全部指令统一挂在 /ow 下，避免与其它插件的裸指令冲突 ----------------
    @filter.command_group("ow")
    def ow_root(self):
        """守望先锋国服数据查询（/ow 帮助 查看全部指令）"""
        pass

    # 裸 `ow`（指令组名单独出现）不走 AstrBot 核心的「参数不足 → 打印整棵指令树」：
    # 那条提示会把每条子指令的整篇 docstring 都打出来，长到没法看，而且用户想要的多半
    # 只是某条常用指令。这里给 ow 指令组挂一个自定义过滤器，拦下裸 `ow`，改由
    # bare_ow_command 处理（执行「裸 ow 默认指令」配置，没配就回一句短提示）。
    if hasattr(ow_root, 'parent_group') and hasattr(ow_root.parent_group, 'add_custom_filter'):
        ow_root.parent_group.add_custom_filter(_BareOwGroupFilter(False))

    @filter.regex(r'^/?[oO][wW]\s*$')
    async def bare_ow_command(self, event: AstrMessageEvent):
        """裸 `ow`（不带子指令）：执行配置的默认指令，未配置时回一句短提示。

            默认指令由「基础 → 裸 ow 默认指令」决定（如 今日 / 本局 / 对局），只认业务指令：
            管理类指令不在白名单内，避免裸 `ow` 绕过管理员权限。
            """
        if not event.is_at_or_wake_command:
            return
        target = self._resolve_bare_ow_command()
        method = self._ensure_full_adapt_map().get(target) if target else None
        if method is None:
            yield event.plain_result(self._BARE_OW_HINT)
            event.stop_event()
            return
        arg_names = self._get_cmd_param_names(method)
        try:
            async for r in method(event, *([''] * len(arg_names))):
                yield r
        except Exception as e:
            logger.error(f'裸 ow 默认指令执行异常（{target}）: {e}')
            yield self._plain_error_result(event, f'❌ 指令执行异常：{e}')
        event.stop_event()

    @ow_root.group("管理")
    def ow_admin(self):
        """管理员指令：部署、后端运维、维护模式、封禁（部分需 Bot 管理员）"""
        pass

    @ow_root.group("群")
    def ow_group(self):
        """群内配置：提示开关与全量消息适配（需群主/群管理员）"""
        pass

    @ow_root.command('账号')
    async def dashen_account(self, event: AstrMessageEvent, args: str = ''):
        """账号列表 / 切换 / 删除，格式：ow 账号 [序号 | 删 序号]。"""
        async for r in features_account.dashen_account(self, event, args):
            yield r

    @ow_root.command('绑定')
    async def dashen_bind(self, event: AstrMessageEvent, bnet_id: str = ''):
        """绑定战网账号，格式：ow 绑定 Player#12345。"""
        # bnet_id 必须带默认值：否则用户发送「ow 绑定」不带参数时，
        # AstrBot 核心会直接回复技术化的「必要参数缺失。该指令完整参数: bnet_id(str)」，
        # 插件自身的友好提示（features/binding.dashen_bind）反而没有机会执行。
        async for r in features_binding.dashen_bind(self, event, bnet_id):
            yield r

    @ow_root.command('扫码')
    async def dashen_scan(self, event: AstrMessageEvent):
        """扫码登录：出二维码，扫完服务端直接识别 role_id（token 仍需脚本）。"""
        async for r in features_login.dashen_scan(self, event):
            yield r

    @ow_root.command('安装浏览器')
    async def dashen_install_browser(self, event: AstrMessageEvent):
        """装一套插件自己的扫码浏览器（约 750 MB）；扫码时本来就会先复用现成的。"""
        async for r in features_login.dashen_install_browser(self, event):
            yield r

    @ow_root.command('浏览器状态')
    async def dashen_browser_status(self, event: AstrMessageEvent):
        """查看扫码用浏览器装没装、装到哪一步。"""
        async for r in features_login.dashen_browser_status(self, event):
            yield r

    @filter.platform_adapter_type(filter.PlatformAdapterType.QQOFFICIAL | filter.PlatformAdapterType.QQOFFICIAL_WEBHOOK | filter.PlatformAdapterType.AIOCQHTTP)
    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE | filter.EventMessageType.GROUP_MESSAGE)
    async def handle_direct_text_events(self, event: AstrMessageEvent):
        """处理直接发送的战网 ID、单局数字、绑定指令；纯 @（含引用/图片 + @）不响应，只认指令。

            兼容 QQ 官方机器人（qq_official / qq_official_webhook）与普通 QQ 机器人（aiocqhttp）。
            群聊中必须真实@机器人才会响应（排除 QQ 官方占位@[At:qq_official]，防止误触发），私聊放行。
            需在配置面板开启「是否开启直接消息处理」开关后生效。
            """
        if not bool(self.config.get('direct_message_handling_enabled', False)):
            return
        platform_name = ''
        try:
            platform_name = event.get_platform_name() or ''
        except Exception:
            pass
        if platform_name not in ('qq_official', 'qq_official_webhook', 'aiocqhttp'):
            return
        msg = event.message_str.strip() if event.message_str else ''
        is_group = self._is_group_message(event)
        if is_group and (not self._is_real_at_bot(event)):
            if not (hasattr(event, 'is_at_or_wake_command') and event.is_at_or_wake_command):
                return
        if is_group:
            await self._ensure_group_config_loaded()
        # 空正文一律不响应：纯 @机器人、只发唤醒词、引用+@、图片+@ 的 message_str 都是空串，
        # 插件只对明确的指令动作响应，这些交给机器人自己的对话流程，不再回快速指南
        if not msg:
            return
        # ponytail: 原生 @filter.command 已匹配该事件（斜杠指令），交给原生处理器，避免重复响应
        if event.get_extra("handlers_parsed_params"):
            return
        # 明确写法「ow 2」等同「ow 单局 2」：带指令名就不吃对局上下文，随时可查
        ow_index = self._parse_ow_digit_index(msg)
        if ow_index is not None and not features_guess.is_answering(event):
            async for result in self.dashen_match_detail(event, arg1=str(ow_index)):
                yield result
            event.stop_event()
            return
        # 纯数字是「刚拉过对局 → 直发序号出单局」的快捷方式，必须先有对局上下文：
        # @机器人 之后回一个数字在聊天里太常见（别的插件抛的选项、宿主大模型的追问），
        # 没有上下文时一律不响应、也不 stop_event，把消息留给别的插件与大模型。
        if msg.isdigit():
            if not features_guess.is_answering(event):
                num = int(msg)
                if 0 < num <= 20 and self._has_match_context(event):
                    async for result in self.dashen_match_detail(event, arg1=str(num)):
                        yield result
                    event.stop_event()
                    return
            return
        # 无空格指令派发：指令名与参数未用空格分隔时也能正确识别（如 /ow绑定OXO#52252）
        dispatched, results = await self._try_dispatch_no_space(event, msg)
        if dispatched:
            for r in results:
                yield r
            return
        if not msg.startswith('/'):
            # 带斜杠的命令形式（ow 绑定）由框架原生 command 派发处理；此处仅兜底无斜杠的“直接粘贴战网ID”等场景，避免重复响应
            # 关键：若整条消息以某个已注册指令名开头，绝不当作战网ID绑定，避免误绑定
            if not self._starts_with_known_command(msg):
                bind_match = re.match('^(?:/?(?:大神)?绑定\\s+)?(?:/?(?:大神)?绑定)?\\s*([^#＃\\s]+[#＃]\\d+)$', msg)
                if bind_match:
                    clean_bnet_id = bind_match.group(1)
                    async for result in self.dashen_bind(event, bnet_id=clean_bnet_id):
                        yield result
                    event.stop_event()
                    return
        if hasattr(event, 'is_at_or_wake_command') and event.is_at_or_wake_command and self.config.get('unmatched_cmd_guide_enabled', False):
            if not is_group or self._is_real_at_bot(event):
                if self._match_known_command(msg) is None:
                    # 猜猜答题窗口内：该用户的自由文本是答案，不是未识别指令，静默放行
                    if features_guess.is_answering(event):
                        return
                    yield event.plain_result(self._get_quick_guide(event, unmatched_cmd=msg))
                    event.stop_event()

    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE)
    async def unmatched_command_guide(self, event: AstrMessageEvent):
        """未匹配指令兜底：非 QQ 平台群聊中 @机器人 发送了未识别的用户指令时，返回快速指南。

            QQ 平台已由 handle_direct_text_events / full_adaptation_interceptor 专门处理，
            此处仅覆盖其他平台（如 Telegram、Discord 等）的 @唤醒未匹配场景。
            """
        if not self.config.get('unmatched_cmd_guide_enabled', False):
            return
        if not hasattr(event, 'is_at_or_wake_command') or not event.is_at_or_wake_command:
            return
        platform_name = ''
        try:
            platform_name = event.get_platform_name() or ''
        except Exception:
            pass
        if platform_name in ('qq_official', 'qq_official_webhook', 'aiocqhttp'):
            return
        msg = event.message_str.strip() if event.message_str else ''
        if not msg:
            return
        known_cmd = self._match_known_command(msg)
        if known_cmd is not None:
            return
        cmd_first_token = msg.split()[0].lstrip('/')
        if cmd_first_token.isdigit() and 0 < int(cmd_first_token) <= 20:
            return
        if features_guess.is_answering(event):
            return
        yield event.plain_result(self._get_quick_guide(event, unmatched_cmd=msg))
        event.stop_event()

    @filter.platform_adapter_type(filter.PlatformAdapterType.QQOFFICIAL | filter.PlatformAdapterType.QQOFFICIAL_WEBHOOK | filter.PlatformAdapterType.AIOCQHTTP)
    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE, priority=10)
    async def full_adaptation_interceptor(self, event: AstrMessageEvent):
        """全量消息适配拦截器：群聊中直接发送 table 指令或"@机器人昵称 指令"格式触发对应命令。

            默认关闭，需群管理员通过 /ow 群 适配开（@昵称模式）或 /ow 群 适配精确（直接匹配模式）开启。
            按群独立配置，持久化到 JSON。
            支持两种模式：
            - 直接匹配模式：消息与 table 中收录的指令名完全匹配即触发，无需 @机器人昵称
            - @昵称模式：需以 "@机器人昵称 指令" 格式发送纯文本消息

            仅处理纯文本（非真实@提及）；真实@仍走框架原生指令派发，避免重复响应。
            兼容 QQ 官方（含 [At:qq_official] 占位与 [At:<openid>] 真实@两种格式）与普通机器人。
            """
        if not self._is_group_message(event):
            return
        group_id = self._get_group_id(event)
        if not group_id:
            return
        adapt_cfg = self._get_full_adapt(group_id)
        if not adapt_cfg.get('enabled', False):
            return
        if self._is_real_at_bot(event):
            return
        msg = (event.message_str or '').strip()
        # ponytail: 原生 @filter.command 已匹配该事件，交给原生处理器，避免重复响应
        if event.get_extra("handlers_parsed_params"):
            return
        direct_mode = adapt_cfg.get('mode', 'nickname') == 'direct'
        if direct_mode:
            if not msg or msg.isdigit():
                return
            cmd_text = msg
            nickname = self._get_bot_nickname(event, adapt_cfg)
            if nickname:
                prefix = f'@{nickname}'
                if cmd_text.startswith(prefix + ' ') or cmd_text.startswith(prefix + '\u3000'):
                    cmd_text = cmd_text[len(prefix):].strip()
                elif cmd_text.startswith(prefix):
                    cmd_text = cmd_text[len(prefix):]
        else:
            nickname = self._get_bot_nickname(event, adapt_cfg)
            if not nickname:
                return
            prefix = f'@{nickname}'
            if not (msg == prefix or msg.startswith(prefix + ' ') or msg.startswith(prefix + '\u3000')):
                return
            cmd_text = msg[len(prefix):].strip()
            if not cmd_text:
                # 只有「@昵称」而没有指令内容：不响应，插件只对指令动作触发
                return
        # 明确写法「ow 2」等同「ow 单局 2」：带指令名就不吃对局上下文，随时可查
        ow_index = self._parse_ow_digit_index(cmd_text)
        if ow_index is not None and not features_guess.is_answering(event):
            async for r in self.dashen_match_detail(event, arg1=str(ow_index)):
                yield r
            event.stop_event()
            return
        if cmd_text.isdigit():
            # 与 handle_direct_text_events 同一口径：没有对局上下文就不认这个数字，
            # 静默放行给别的插件 / 宿主大模型，避免抢走它们的选项回复。
            num = int(cmd_text)
            if 0 < num <= 20 and self._has_match_context(event) and not features_guess.is_answering(event):
                async for r in self.dashen_match_detail(event, arg1=str(num)):
                    yield r
                event.stop_event()
                return
            return
        # 无空格指令派发：指令名与参数未用空格分隔时也能正确识别（如 /ow绑定OXO#52252）
        dispatched, results = await self._try_dispatch_no_space(event, cmd_text)
        if dispatched:
            for r in results:
                yield r
            return
        if not cmd_text.startswith('/'):
            # 带斜杠的命令形式（ow 绑定）由框架原生 command 派发处理；此处仅兜底无斜杠场景，避免重复响应
            # 关键：若整条消息以某个已注册指令名开头，绝不当作战网ID绑定，避免误绑定
            if not self._starts_with_known_command(cmd_text):
                bind_m = re.match('^(?:/?(?:大神)?绑定\\s+)?(?:/?(?:大神)?绑定)?\\s*([^#＃\\s]+[#＃]\\d+)$', cmd_text)
                if bind_m:
                    async for r in self.dashen_bind(event, bnet_id=bind_m.group(1)):
                        yield r
                    event.stop_event()
                    return
        # 指令已统一为「ow <子指令>」两段（管理类三段），不能再按首个空格分词取指令名：
        # 这里按最长前缀匹配出完整指令名，剩余部分才是参数。
        adapt_map = self._ensure_full_adapt_map()
        match_text = cmd_text[1:].lstrip() if cmd_text.startswith('/') else cmd_text
        cmd = ''
        for candidate in sorted(adapt_map, key=len, reverse=True):
            if match_text == candidate or match_text.startswith(candidate + ' '):
                cmd = candidate
                break
        rest = match_text[len(cmd):].split() if cmd else []
        method = adapt_map.get(cmd)
        if not method:
            if not direct_mode and self.config.get('unmatched_cmd_guide_enabled', False):
                yield event.plain_result(self._get_quick_guide(event, unmatched_cmd=cmd_text))
                event.stop_event()
            return
        try:
            params = [p for p in inspect.signature(method).parameters.values() if p.name not in ('self', 'event')]
        except Exception:
            params = []
        n_max = len(params)
        args = rest[:n_max]
        args += [''] * (n_max - len(args))
        try:
            async for r in method(event, *args):
                yield r
            event.stop_event()
        except TypeError as e:
            yield self._plain_error_result(event, f'❌ 指令参数不匹配：{e}\n请检查指令用法，可发送 @机器人昵称 获取快速指南。')
            event.stop_event()
        except Exception as e:
            logger.error(f'全量适配派发异常（{cmd}）: {e}')
            yield self._plain_error_result(event, f'❌ 指令执行异常：{e}')
            event.stop_event()

    # ===================== 纯文本 / 轻量指令（保留在 main.py） =====================

    @ow_root.command('速查')
    async def quick_guide_command(self, event: AstrMessageEvent):
        """独立快速指南指令"""
        quick_guide = self._get_quick_guide(event)
        yield event.plain_result(quick_guide)

    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('测试多图')
    async def multi_image_test(self, event: AstrMessageEvent):
        """多图测试：发送多张测试图片。"""
        imgs_list = []
        for img_name in ['test1.png', 'test2.png', 'test3.png']:
            img_path = self.plugin_data_dir / img_name
            if img_path.exists():
                try:
                    with open(img_path, 'rb') as f:
                        imgs_list.append(f.read())
                except Exception as e:
                    logger.error(f'读取测试图片 {img_name} 失败: {e}')
        if not imgs_list:
            yield self._plain_error_result(event, '❌ 未能读取到测试图片。')
            return
        async for r in self._send_multiple_images_result(event, imgs_list, '多图测试'):
            yield r

    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('测试多图2')
    async def multi_image_test_by_url(self, event: AstrMessageEvent):
        """多图测试2：走「URL 直传」发送测试图片（不受图片链接发送开关限制）。"""
        # 与「多图测试」的区别：本指令不经过 AstrBot 的图片发送分支（该分支固定以
        # file_data(base64) 上传），而是把图片落盘为插件侧静态服务链接，再直接调
        # QQ 开放接口 /v2/{groups|users}/.../files 以 url 上传，最后由 botpy 用原消息
        # msg_id 做被动回复。链路失败时自动回退到原有的 base64 发送。
        # 多图固定串行；结果文案不含图片直链，避免向用户暴露服务器公网地址。
        # 注意：这段说明只是注释，不写回 docstring——docstring 会进 AstrBot 的
        # 指令树/帮助输出，多行长文会把提示撑得很长。
        if not self._is_qq_official(event):
            yield self._plain_error_result(event, '❌ 多图测试2 仅支持 QQ 官方机器人（需直连 QQ 开放接口）')
            return
        imgs: list[tuple[str, bytes]] = []
        for img_name in ['test1.png', 'test2.png', 'test3.png']:
            img_path = self.plugin_data_dir / img_name
            if not img_path.exists():
                continue
            try:
                imgs.append((img_name, img_path.read_bytes()))
            except Exception as e:
                logger.error(f'读取测试图片 {img_name} 失败: {e}')
        if not imgs:
            yield self._plain_error_result(event, '❌ 未能读取到测试图片（需 test1.png/test2.png/test3.png）。')
            return
        # QQ 对同一 msg_id 的被动回复有 5 条上限：最多 4 张图 + 1 条结果文本
        imgs = imgs[:4]
        payload = [data for _name, data in imgs]
        # 测试指令不受开关限制，强制走 URL 直传；结果文案不回显图片直链（避免暴露公网地址）
        if await self._try_send_images_by_url(event, payload, '多图测试2', force=True) is not None:
            yield event.plain_result(f'✅ URL 直传完成（{len(payload)} 张，串行）')
            return
        yield event.plain_result('❌ URL 直传不可用，已回退原生发送（详细原因见日志）。')
        async for r in self._send_multiple_images_result(event, payload, '多图测试2', use_url=False):
            yield r

    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('测试单图')
    async def single_image_test(self, event: AstrMessageEvent):
        """单图测试：发送单张 test1.png 测试图片。"""
        img_path = self.plugin_data_dir / 'test1.png'
        if not img_path.exists():
            yield self._plain_error_result(event, '❌ 未能读取到测试图片 test1.png。')
            return
        try:
            with open(img_path, 'rb') as f:
                img_bytes = f.read()
        except Exception as e:
            logger.error(f'读取测试图片 test1.png 失败: {e}')
            yield self._plain_error_result(event, '❌ 读取测试图片失败。')
            return
        async for r in self._send_image_result(event, img_bytes, '单图测试'):
            yield r

    @ow_root.command('帮助')
    async def ow_help(self, event: AstrMessageEvent):
        """显示本插件的分类指令导航（帮助），列出所有常用指令入口。"""
        help_text = f"""📌 {_PLUGIN_DISPLAY_NAME} · 帮助（所有指令都以 ow 开头；多数可再带一个「战网ID」查别人，不用重新绑定）

【绑定与登录】
🔗 <qqbot-cmd-input text="ow 绑定 " show="绑定" reference="false" /> 战网ID，例：ow 绑定 昵称#12345（可绑多个）
👤 <qqbot-cmd-input text="ow 账号 " show="账号" reference="false" /> 列出 / 切换 / 删除：ow 账号 2 · ow 账号 删 2
📷 <qqbot-cmd-input text="ow 扫码 " show="扫码" reference="false" /> 出二维码，扫完自动写入大神账号（查赛季用）
🌐 <qqbot-cmd-input text="ow 安装浏览器 " show="安装浏览器" reference="false" /> · <qqbot-cmd-input text="ow 浏览器状态 " show="浏览器状态" reference="false" /> 首次扫码用，约 750MB（有现成的会先复用）

【战绩总结】（时间范围内全部模式合计）
📋 <qqbot-cmd-input text="ow 今日 " show="今日" reference="false" /> <qqbot-cmd-input text="ow 昨日 " show="昨日" reference="false" /> <qqbot-cmd-input text="ow 本周 " show="本周" reference="false" /> <qqbot-cmd-input text="ow 赛季 " show="赛季" reference="false" /> 赛季可带赛季号，约 1-2 分钟

【玩家与对局】
📊 <qqbot-cmd-input text="ow 数据 " show="数据" reference="false" /> 可选 快速/竞技 · <qqbot-cmd-input text="ow 对局 " show="对局" reference="false" /> 可选序号、英雄 · <qqbot-cmd-input text="ow 单局 " show="单局" reference="false" /> 序号 可选英雄名 锐评开/锐评关/全员关/简（也可写 ow 本局）
🏅 <qqbot-cmd-input text="ow 段位 " show="段位" reference="false" /> 可选起始赛季、结束赛季

【强度与图表】
💪 <qqbot-cmd-input text="ow 快速强度 " show="快速强度" reference="false" /> <qqbot-cmd-input text="ow 竞技强度 " show="竞技强度" reference="false" /> 可选对局数 3-12
☁️ <qqbot-cmd-input text="ow 快速云图 " show="快速云图" reference="false" /> <qqbot-cmd-input text="ow 竞技云图 " show="竞技云图" reference="false" /> 可选赛季 · <qqbot-cmd-input text="ow 地图云图 " show="地图云图" reference="false" /> 可选战网ID
📈 <qqbot-cmd-input text="ow 分布 " show="分布" reference="false" /> 可选 快速/竞技 段位

【英雄】
⚔️ <qqbot-cmd-input text="ow 百科 " show="百科" reference="false" /> 英雄名 可选问题 · <qqbot-cmd-input text="ow 威能 " show="威能" reference="false" /> 英雄名 · <qqbot-cmd-input text="ow 英雄 " show="英雄" reference="false" /> 英雄名 快速/竞技 段位

【对比与同玩】
🤝 <qqbot-cmd-input text="ow 同玩 " show="同玩" reference="false" /> 战网A 战网B 开黑胜率
📚 <qqbot-cmd-input text="ow 对比 " show="对比" reference="false" /> 战网A 战网B 可选英雄、模式、赛季

【天梯榜单】
🏆 <qqbot-cmd-input text="ow 省榜 " show="省榜" reference="false" /> 省份 tank/dps/healer/open · <qqbot-cmd-input text="ow 绝活榜 " show="绝活榜" reference="false" /> 省份 英雄名 可选 开放
🚫 <qqbot-cmd-input text="ow 选禁榜 " show="选禁榜" reference="false" /> 可选 快速/竞技 段位

【资讯与娱乐】
🛍️ <qqbot-cmd-input text="ow 商店 " show="商店" reference="false" /> <qqbot-cmd-input text="ow 赛事 " show="赛事" reference="false" /> <qqbot-cmd-input text="ow 活动 " show="活动" reference="false" /> · 📰 <qqbot-cmd-input text="ow 更新 " show="更新" reference="false" /> latest/small/big · 🎲 <qqbot-cmd-input text="ow 猜猜 " show="猜猜" reference="false" /> 可选题型

【群与自助】
⚙️ <qqbot-cmd-input text="ow 群 配置 " show="群 配置" reference="false" /> / 适配开 [昵称] / 适配精确 / 适配关（群主或群管理员）
🖼️ <qqbot-cmd-input text="ow 取图 " show="取图" reference="false" /> 补发 24 小时内因超时没送达的图
🛠️ <qqbot-cmd-input text="ow 管理 帮助 " show="管理帮助" reference="false" /> 管理员入口：部署 / 运维 / 维护 / 封禁

💡 段位参数写：青铜 / 白银 / 黄金 / 白金 / 钻石 / 大师 / 宗师 / 英杰"""

        yield event.plain_result(self._format_markdown_by_platform(event, help_text))


    @ow_root.command('取图')
    async def get_cached_image(self, event: AstrMessageEvent):
        """补发本地缓存中未过期图片（群聊回复超时未收到时使用）。"""
        # 群聊回复 msg_id 过期会导致图片投递失败，但图片已在本地生成并缓存；用户稍后 @机器人
        # 发送「取图」即可取回此前因超时未送达的最近一张图片。
        # 注意：发送成功的图片会被立即删除（见 _discard_sent_images），因此缓存里实际只留存
        # 发送失败的图片，「取图」可补发。
        # 补发只读已存文件（_send_cached_image_result），不重复落盘、不重复登记索引，
        # 故不会因反复补发把同一图片追加进索引、占满每用户配额。
        user_key = self._user_key(event)
        # list_alive 已按「保留期内 + 文件真实存在」过滤；这里直接取，无需在同一时刻再 stat 一遍
        cached = self._get_user_all_images(user_key)
        if not cached:
            text = """🖼️ **获取图片**
• 暂无可获取的图片
💡 图片仅在本地保留 24 小时，超时后自动清理"""
            yield event.plain_result(self._format_markdown_by_platform(event, text))
            return
        # cached 按生成时间升序（旧→新）。发送前逐一校验：存在 + 非空 + 文件头合法。
        # 历史 bug 可能已在索引里留下 0 字节 / JSON 错误体落盘的损坏文件（且往往正是
        # 最新的条目），必须在此拦下。
        valid_paths: list[str] = []
        vanished = 0
        for entry in cached:
            path = str(entry.get('path', '') or '')
            if path and _is_valid_cached_image_file(path):
                valid_paths.append(path)
            else:
                vanished += 1
                logger.warning(f'跳过无效缓存图片[获取图片]: {path!r}（不存在/为空/文件头非法）')
        if vanished:
            # 顺手清理已失效（文件缺失 / 损坏 / path 畸形）的索引条目
            self._prune_user_cache(user_key)
        if not valid_paths:
            # 兜底：list_alive 之后文件被全部清理或全部损坏时的提示
            text = """🖼️ **获取图片**
• 缓存图片均已过期、被清理或已损坏
💡 图片仅在本地保留 24 小时，请重新发起指令"""
            yield event.plain_result(self._format_markdown_by_platform(event, text))
            return
        to_send = list(dict.fromkeys(valid_paths))[-1:]
        text = """🖼️ **正在补发最近 1 张图片**
• 来自此前因回复超时未送达的指令
💡 本地保留 24 小时"""
        yield event.plain_result(self._format_markdown_by_platform(event, text))
        async for r in self._send_cached_image_result(event, to_send[0], '获取图片'):
            yield r

    @ow_root.command('今日')
    async def dashen_today(self, event: AstrMessageEvent, bnet_id: str = ''):
        """生成过去 24 小时内的对局大数据总结卡片。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_summary.dashen_today(self, event, bnet_id)):
            yield r

    @ow_root.command('昨日')
    async def dashen_yesterday(self, event: AstrMessageEvent, bnet_id: str = '', _skip_status_prompt: bool = False):
        """统计并生成昨日战绩数据卡片。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_summary.dashen_yesterday(self, event, bnet_id, _skip_status_prompt)):
            yield r

    @ow_root.command('本周')
    async def dashen_week(self, event: AstrMessageEvent, bnet_id: str = ''):
        """统计本周战绩大数据总结，耗时较长（约 30-60 秒）。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_summary.dashen_week(self, event, bnet_id)):
            yield r

    @ow_root.command('赛季')
    async def dashen_season_report(self, event: AstrMessageEvent, arg1: str = '', arg2: str = ''):
        """生成整赛季的总结长图（战绩、英雄、段位变化），所有人可用但要先确认身份。

        赛季报告接口的 token 与 roleId 必须同属一个账号，所以「查谁」必须能被解析
        成一个确定的人：要么自己的绑定账号，要么显式带上战网ID / @已绑定的人。
        解析出的玩家在「基础 → 大神账号」里没有配套 token 时直接报错，绝不回落到
        别的账号出图（那会让人把别人的赛季报告当成自己的）。
        """
        async for r in self._run_with_cmd_slot(event, lambda: features_summary.dashen_season_report(self, event, arg1, arg2)):
            yield r

    @ow_root.command('数据')
    async def dashen_profile(self, event: AstrMessageEvent, arg1: str = '', arg2: str = ''):
        """查看玩家详情卡片（支持 快速/竞技 模式）。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_players.dashen_profile(self, event, arg1, arg2)):
            yield r

    @ow_root.command('对局')
    async def dashen_match(self, event: AstrMessageEvent, arg1: str = '', arg2: str = '', arg3: str = ''):
        """查看最近对局列表；带序号时直接出该场单局详情（可与英雄名叠加）。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_players.dashen_match(self, event, arg1, arg2, arg3)):
            yield r

    @ow_root.command('单局', alias={'本局'})
    async def dashen_match_detail(self, event: AstrMessageEvent, arg1: str = '', arg2: str = '', arg3: str = ''):
        """查看指定序号的单局多图详细战绩（可加 锐评开/锐评关/全员关 控制开关；别名 本局）。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_players.dashen_match_detail(self, event, arg1, arg2, arg3)):
            yield r

    @ow_root.command('段位')
    async def dashen_rank_history(self, event: AstrMessageEvent, arg1: str = '', arg2: str = ''):
        """追溯玩家的历史天梯段位记录（可选赛季范围）。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_players.dashen_rank_history(self, event, arg1, arg2)):
            yield r

    @ow_root.command('同玩')
    async def dashen_sameplay(self, event: AstrMessageEvent, p1: str = '', p2: str = ''):
        """深度分析两位玩家一同游玩开黑时的战绩与胜率。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_players.dashen_sameplay(self, event, p1, p2)):
            yield r

    @ow_root.command('快速强度')
    async def quick_strength(self, event: AstrMessageEvent, arg1: str = '', arg2: str = ''):
        """评估玩家快速模式下的强度指数（可选对局数 3-12）。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_charts.quick_strength(self, event, arg1, arg2)):
            yield r

    @ow_root.command('竞技强度')
    async def competitive_strength(self, event: AstrMessageEvent, arg1: str = '', arg2: str = ''):
        """评估玩家竞技天梯模式下的强度指数（可选对局数 3-12）。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_charts.competitive_strength(self, event, arg1, arg2)):
            yield r

    @ow_root.command('快速云图')
    async def quick_hero_treemap(self, event: AstrMessageEvent, arg1: str = '', arg2: str = ''):
        """获取快速模式英雄使用率矩形树图（可选赛季）。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_charts.quick_hero_treemap(self, event, arg1, arg2)):
            yield r

    @ow_root.command('竞技云图')
    async def competitive_hero_treemap(self, event: AstrMessageEvent, arg1: str = '', arg2: str = ''):
        """获取竞技模式英雄使用率矩形树图（可选赛季）。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_charts.competitive_hero_treemap(self, event, arg1, arg2)):
            yield r

    @ow_root.command('地图云图')
    async def map_treemap(self, event: AstrMessageEvent, arg1: str = '', arg2: str = ''):
        """统计本赛季打过的地图，按场次占比生成矩形树图。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_charts.map_treemap(self, event, arg1, arg2)):
            yield r

    # 参数一律给默认值（见下方的原因），缺参数时由 handler 给出人话提示。
    @ow_root.command('威能')
    async def ow_hero_perk(self, event: AstrMessageEvent, hero_name: str = ''):
        """提取指定英雄的核心威能、机制数据图。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_charts.ow_hero_perk(self, event, hero_name)):
            yield r

    @ow_root.command('百科')
    async def ow_hero_wiki(self, event: AstrMessageEvent, arg1: str = '', arg2: str = ''):
        """查询英雄机制/玩法资料图，可再带一个问题。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_wiki.ow_hero_wiki(self, event, arg1, arg2)):
            yield r

    @ow_root.command('英雄')
    async def ow_hero_pick(self, event: AstrMessageEvent, arg1: str = '', arg2: str = '', arg3: str = ''):
        """读取指定英雄在当前天梯的 Pick 率历史走势图（可选模式/段位）。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_charts.ow_hero_pick(self, event, arg1, arg2, arg3)):
            yield r

    # 参数一律给默认值：框架对「必填参数缺失」会直接抛「必要参数缺失。该指令完整参数: …」，
    # 用户看到的是框架原文而不是插件给的用法提示——点帮助里的按钮只会插进指令名本身，必踩。
    @ow_root.command('省榜')
    async def ow_rank_leaderboard(self, event: AstrMessageEvent, province: str = '', role: str = ''):
        """获取指定地区的大神天梯省榜（位置：tank / dps / healer / open）。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_info.ow_rank_leaderboard(self, event, province, role)):
            yield r

    @ow_root.command('绝活榜')
    async def ow_hero_leaderboard(self, event: AstrMessageEvent, province: str = '', hero: str = '', arg3: str = ''):
        """获取指定地区特定英雄的大神专精绝活榜（可选开放队列模式）。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_info.ow_hero_leaderboard(self, event, province, hero, arg3)):
            yield r


    @ow_root.command('对比')
    async def ow_hero_compare(self, event: AstrMessageEvent, arg1: str = '', arg2: str = '', arg3: str = '', arg4: str = '', arg5: str = ''):
        """对比两名玩家指定英雄（缺省为双方时长前三）的核心指标。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_wiki.ow_hero_compare(self, event, arg1, arg2, arg3, arg4, arg5)):
            yield r

    @ow_root.command('猜猜')
    async def ow_guess(self, event: AstrMessageEvent, arg1: str = '', arg2: str = ''):
        """发一道 OW 猜猜题：题面每 15 秒放出一张，最后揭晓答案。

        不经过并发槽位：整条指令含 45 秒等待期，占用轻指令槽位会平白挤掉同用户其它查询，
        且本指令只打一次后端、无持续资源占用。
        """
        async for r in features_guess.ow_guess(self, event, arg1, arg2):
            yield r

    @ow_root.command('商店')
    async def ow_shop(self, event: AstrMessageEvent):
        """拉取今日精选商店在售皮肤商品。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_info.ow_shop(self, event)):
            yield r

    @ow_root.command('赛事')
    async def ow_esports(self, event: AstrMessageEvent):
        """获取实时职业赛事对阵及赛程信息。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_info.ow_esports(self, event)):
            yield r

    @ow_root.command('分布')
    async def get_rank_distribution(self, event: AstrMessageEvent, arg1: str = '', arg2: str = ''):
        """统计天梯全服大盘全英雄数据排行与天梯环境分布（可选模式/段位）。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_charts.get_rank_distribution(self, event, arg1, arg2)):
            yield r

    @ow_root.command('活动')
    async def ow_activities(self, event: AstrMessageEvent):
        """拉取当前版本限时节日或赛季大活动公告卡片。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_info.ow_activities(self, event)):
            yield r

    @ow_root.command('更新')
    async def ow_patch_notes(self, event: AstrMessageEvent, kind: str = 'latest'):
        """拉取外服更新日志卡片（参数：latest / small / big）。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_info.ow_patch_notes(self, event, kind)):
            yield r

    @ow_root.command('选禁榜')
    async def ban_pick_stats(self, event: AstrMessageEvent, arg1: str = '', arg2: str = ''):
        """获取本周天梯英雄大盘的选禁用排行（可选模式/段位）。"""
        async for r in self._run_with_cmd_slot(event, lambda: features_info.ban_pick_stats(self, event, arg1, arg2)):
            yield r






    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('维护')
    async def maintenance_cmd(self, event: AstrMessageEvent, action: str = ''):
        """设置或取消维护模式（仅 AstrBot 管理员可用）"""
        async for r in features_admin.maintenance_cmd(self, event, action):
            yield r

    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('封禁')
    async def violation_ban_cmd(self, event: AstrMessageEvent, arg1: str = '', arg2: str = ''):
        """管理员封禁 用户+指令（12小时）。用法：/ow 管理 封禁 <用户ID> <指令名>"""
        async for r in features_admin.violation_ban_cmd(self, event, arg1, arg2):
            yield r

    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('解封')
    async def violation_unban_cmd(self, event: AstrMessageEvent, arg1: str = '', arg2: str = ''):
        """管理员解除 用户+指令 封禁。用法：/ow 管理 解封 <用户ID> <指令名>"""
        async for r in features_admin.violation_unban_cmd(self, event, arg1, arg2):
            yield r

    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('连通')
    async def connection_test_cmd(self, event: AstrMessageEvent):
        """测试 Overstats 后端连接（仅 AstrBot 管理员可用）"""
        async for r in features_admin.connection_test_cmd(self, event):
            yield r

    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('部署')
    async def ow_deploy_cmd(self, event: AstrMessageEvent):
        """一键部署 Overstats 后端（仅 AstrBot 管理员可用，auto 模式生效）"""
        async for r in features_admin.ow_deploy_cmd(self, event):
            yield r

    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('状态')
    async def ow_deploy_status_cmd(self, event: AstrMessageEvent):
        """查看后端部署状态（仅 AstrBot 管理员可用）"""
        async for r in features_admin.ow_deploy_status_cmd(self, event):
            yield r

    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('更新后端')
    async def ow_update_backend_cmd(self, event: AstrMessageEvent):
        """更新后端代码并重启（仅 AstrBot 管理员可用，auto 模式生效）"""
        async for r in features_admin.ow_update_backend_cmd(self, event):
            yield r

    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('停止后端')
    async def ow_stop_backend_cmd(self, event: AstrMessageEvent):
        """停止后端进程（仅 AstrBot 管理员可用，auto 模式生效）"""
        async for r in features_admin.ow_stop_backend_cmd(self, event):
            yield r

    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('重启后端')
    async def ow_restart_backend_cmd(self, event: AstrMessageEvent):
        """重启后端进程（仅 AstrBot 管理员可用，auto 模式生效）"""
        async for r in features_admin.ow_restart_backend_cmd(self, event):
            yield r

    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('部署日志')
    async def ow_deploy_logs_cmd(self, event: AstrMessageEvent):
        """查看后端运行日志（仅 AstrBot 管理员可用，auto 模式生效）"""
        async for r in features_admin.ow_deploy_logs_cmd(self, event):
            yield r

    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('后端日志')
    async def ow_backend_logs_cmd(self, event: AstrMessageEvent):
        """查看后端日志（仅 AstrBot 管理员可用）：auto 读持久化日志，manual 读配置指定的日志文件。"""
        async for r in features_admin.ow_backend_logs_cmd(self, event):
            yield r

    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('卸载')
    async def ow_uninstall_backend_cmd(self, event: AstrMessageEvent):
        """卸载 Overstats 后端（仅 AstrBot 管理员可用，auto 模式生效）。"""
        async for r in features_admin.ow_uninstall_backend_cmd(self, event):
            yield r

    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('卸载确认')
    async def ow_uninstall_backend_confirm(self, event: AstrMessageEvent):
        """删除全部后端资源（代码+venv+数据库）。"""
        async for r in features_admin.uninstall_exec(self, event, delete_code=True, delete_venv=True, force=False):
            yield r

    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('卸载仅代码')
    async def ow_uninstall_backend_code_only(self, event: AstrMessageEvent):
        """仅删除后端代码目录（含数据库），保留虚拟环境。"""
        async for r in features_admin.uninstall_exec(self, event, delete_code=True, delete_venv=False, force=False):
            yield r

    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('卸载仅venv')
    async def ow_uninstall_backend_venv_only(self, event: AstrMessageEvent):
        """仅删除虚拟环境，保留后端代码。"""
        async for r in features_admin.uninstall_exec(self, event, delete_code=False, delete_venv=True, force=False):
            yield r

    @filter.permission_type(filter.PermissionType.ADMIN)
    @ow_admin.command('卸载强制')
    async def ow_uninstall_backend_force(self, event: AstrMessageEvent):
        """强制删除全部后端资源（进程无法正常停止时使用）。"""
        async for r in features_admin.uninstall_exec(self, event, delete_code=True, delete_venv=True, force=True):
            yield r

    @ow_group.command('配置')
    async def group_config_cmd(self, event: AstrMessageEvent, action: str = '', value: str = ''):
        """查看/切换群组功能配置。"""
        async for r in features_config.group_config_cmd(self, event, action, value):
            yield r

    @ow_group.command('适配开')
    async def full_adapt_enable(self, event: AstrMessageEvent, nickname: str = ''):
        """开启本群的全量消息适配 — @昵称模式（群管理员专属）。"""
        async for r in features_config.full_adapt_enable(self, event, nickname):
            yield r

    @ow_group.command('适配精确')
    async def full_adapt_enable_direct(self, event: AstrMessageEvent):
        """开启本群的全量消息适配 — 直接匹配模式（群管理员专属）。"""
        async for r in features_config.full_adapt_enable_direct(self, event):
            yield r

    @ow_group.command('适配关')
    async def full_adapt_disable(self, event: AstrMessageEvent):
        """关闭本群的全量消息适配（群管理员专属）。"""
        async for r in features_config.full_adapt_disable(self, event):
            yield r

    @ow_admin.command('帮助')
    async def admin_menu(self, event: AstrMessageEvent):
        """管理员维护指令菜单（仅 Bot 管理员或群主/群管理员可用）"""
        if not self._is_group_admin(event):
            yield event.plain_result("⚠️ 此命令仅限 Bot 管理员或群主/群管理员使用")
            return

        text = f"""🛠️ {_PLUGIN_DISPLAY_NAME} · 管理员帮助（统一以 ow 管理 开头）

🔧 **维护管理：**
• <qqbot-cmd-input text="ow 管理 维护 " show="维护 内容" reference="false" /> 开启维护模式（如：ow 管理 维护 服务升级中，暂停服务）
• <qqbot-cmd-input text="ow 管理 维护 取消 " show="维护 取消" reference="false" /> 关闭维护模式

⛔ **违规封禁管理：**
• <qqbot-cmd-input text="ow 管理 封禁 " show="封禁 用户ID 指令名" reference="false" /> 封禁用户指定指令12h（如：ow 管理 封禁 qqofficial:1170599013 ow 单局）
• <qqbot-cmd-input text="ow 管理 解封 " show="解封 用户ID 指令名" reference="false" /> 解除用户指定指令封禁

⚙️ **群组配置（也可以让群主直接用 ow 群 系列）：**
• <qqbot-cmd-input text="ow 群 配置 " show="群配置" reference="false" /> 查看当前群组功能配置
• <qqbot-cmd-input text="ow 群 适配开 " show="适配开" reference="false" /> [昵称] / <qqbot-cmd-input text="ow 群 适配精确 " show="适配精确" reference="false" /> / <qqbot-cmd-input text="ow 群 适配关 " show="适配关" reference="false" /> 全量适配（@昵称/直接匹配/关闭，按群独立）

🔌 **系统诊断（所有模式通用）：**
• <qqbot-cmd-input text="ow 管理 连通 " show="连通测试" reference="false" /> 测试 Overstats 后端连接状态
• <qqbot-cmd-input text="ow 管理 状态 " show="部署状态" reference="false" /> 查看后端接入模式与运行状态

📊 **数据查询：** `/ow 赛季` 对所有绑定用户开放（见公共帮助），不在管理员菜单内

🚀 **一键部署（仅 auto 托管模式）：**
• <qqbot-cmd-input text="ow 管理 部署 " show="部署" reference="false" /> 一键部署后端（首次使用必执行）
• <qqbot-cmd-input text="ow 管理 更新后端 " show="更新后端" reference="false" /> 拉取最新后端代码并重启
• <qqbot-cmd-input text="ow 管理 停止后端 " show="停止后端" reference="false" /> 停止后端进程
• <qqbot-cmd-input text="ow 管理 重启后端 " show="重启后端" reference="false" /> 重启后端（修改配置后需执行）
• <qqbot-cmd-input text="ow 管理 部署日志 " show="部署日志" reference="false" /> 查看后端运行日志（内存，最近50行）
• <qqbot-cmd-input text="ow 管理 后端日志 " show="后端日志" reference="false" /> 查看后端日志（auto: 持久化日志最新30条；manual: 指定文件最后10行）

🗑️ **后端卸载（仅 auto 托管模式）：**
• <qqbot-cmd-input text="ow 管理 卸载 " show="卸载" reference="false" /> 预览卸载影响（空间/数据库/进程）
• <qqbot-cmd-input text="ow 管理 卸载确认 " show="卸载确认" reference="false" /> 删除全部后端资源（代码+venv+数据库）
• <qqbot-cmd-input text="ow 管理 卸载仅代码 " show="卸载仅代码" reference="false" /> 仅删除后端代码（保留venv）
• <qqbot-cmd-input text="ow 管理 卸载仅venv " show="卸载仅venv" reference="false" /> 仅删除虚拟环境（保留代码）
• <qqbot-cmd-input text="ow 管理 卸载强制 " show="卸载强制" reference="false" /> 强制删除全部（进程无法停止时使用）
"""
        yield event.plain_result(self._format_markdown_by_platform(event, text))


    # ==================== LLM 工具：AI 自然语言查询 ====================
    # 设计原则：AI 是既有指令的第二入口，不另写一套取数/渲染/维护/限流逻辑。
    # 每个工具只负责把自然语言参数翻译成既有 handler 的位置参数，再复用 handler 的
    # 产出直接投递到当前会话；工具本身只回给模型一句结论，不把图片转 base64 塞上下文。
    # 只开放只读查询与战网绑定；扫码登录、管理员运维、猜猜、群配置等一律不挂工具。
    _AI_TOOL_TIMEOUTS = {
        'ow_help': 30,
        'ow_query_summary': 300,
        'ow_query_player': 300,
        'ow_query_strength': 180,
        'ow_query_treemap': 180,
        'ow_query_hero': 180,
        'ow_query_meta': 180,
        'ow_query_leaderboard': 180,
        'ow_query_news': 180,
        'ow_account_status': 30,
        'ow_bind_account': 30,
    }
    _AI_RANK_MAP = {
        'bronze': '青铜', 'silver': '白银', 'gold': '黄金', 'platinum': '白金',
        'diamond': '钻石', 'master': '大师', 'grandmaster': '宗师', 'champion': '英杰',
    }
    _AI_ROLE_MAP = {
        'tank': 'tank', '坦克': 'tank', '重装': 'tank',
        'dps': 'dps', '输出': 'dps', '伤害': 'dps',
        'healer': 'healer', '辅助': 'healer', '治疗': 'healer',
        'open': 'open', '开放': 'open',
    }

    def _ai_enabled(self) -> bool:
        return bool(self.config.get('ai_tools_enabled', True))

    @staticmethod
    def _ai_disabled_text() -> str:
        return (
            '⚠️ AI 自然语言查询未启用：请在插件配置「高级 → AI 自然语言查询」里打开'
            '「启用 AI 自然语言查询」，或改用 /ow 指令。'
        )

    @staticmethod
    def _ai_norm_mode(mode: str) -> str:
        value = (mode or '').strip().lower()
        if value in ('快速', 'quick'):
            return '快速'
        if value in ('竞技', 'competitive'):
            return '竞技'
        return ''

    @classmethod
    def _ai_norm_rank(cls, rank: str) -> str:
        value = (rank or '').strip()
        return cls._AI_RANK_MAP.get(value.lower(), value)

    @classmethod
    def _ai_norm_role(cls, role: str) -> str:
        value = (role or '').strip().lower()
        return cls._AI_ROLE_MAP.get(value, value)

    @staticmethod
    def _ai_result_has_image(result: object) -> bool:
        chain = getattr(result, 'chain', None) or []
        return any(isinstance(comp, Comp.Image) for comp in chain)

    @staticmethod
    def _ai_result_text(result: object) -> str:
        chain = getattr(result, 'chain', None) or []
        return ''.join(str(getattr(comp, 'text', '') or '') for comp in chain)

    async def _ai_run_query(self, event: AstrMessageEvent, agen: AsyncIterator, label: str) -> str:
        """把既有指令 handler 的产出直接发给用户，并回给模型一句可转述的结论。

        图片结果走 event.send 投递到当前会话；文本结果（维护提示、未绑定、参数错误、
        使用说明等）收集后交给模型转述，避免模型看不到错误原因只能凭空猜测。
        """
        if not self._ai_enabled():
            return self._ai_disabled_text()
        image_sent = False
        text_chunks: list[str] = []
        try:
            async for result in agen:
                if result is None:
                    continue
                text = self._ai_result_text(result)
                if text:
                    text_chunks.append(text)
                if not self._ai_result_has_image(result):
                    continue
                try:
                    await event.send(result)
                    image_sent = True
                except Exception as exc:
                    logger.error(f'[astrbot_plugin_overwatch_stats] AI 查询发送图片失败（{label}）: {exc}')
                    return f'❌ {label}结果发送失败：{exc}'
        except Exception as exc:
            logger.error(f'[astrbot_plugin_overwatch_stats] AI 查询执行失败（{label}）: {exc}')
            return f'❌ {label}查询失败：{exc}'
        if image_sent:
            return f'✅ 已发送{label}结果图片。请用一两句话告知用户已发送，不要凭空编造图片里的数据。'
        if text_chunks:
            return '\n'.join(text_chunks[-3:])[:1500]
        return f'✅ 已执行{label}查询。若用户没收到图片，可稍后重试或发 /ow 取图 补发。'

    async def initialize(self) -> None:
        """插件加载完成后配置 AI 工具：按开关启用，并放宽出图工具的默认 120s 超时。"""
        try:
            enabled = self._ai_enabled()
            manager = (
                self.context.get_llm_tool_manager()
                if hasattr(self.context, 'get_llm_tool_manager')
                else None
            )
            if manager is None:
                return
            for name, timeout in self._AI_TOOL_TIMEOUTS.items():
                tool = manager.get_func(name)
                if tool is None:
                    continue
                tool.execution_timeout = float(timeout)
                tool.active = enabled
            logger.info(
                f'[astrbot_plugin_overwatch_stats] AI 自然语言查询已'
                f'{"启用" if enabled else "关闭"}（{len(self._AI_TOOL_TIMEOUTS)} 个工具）'
            )
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 配置 AI 自然语言查询工具失败: {e}')

    @staticmethod
    def _ai_command_reference(topic: str = '') -> str:
        text = (
            '📖 守望先锋国服战绩查询 · AI 可用能力\n'
            '查询类（结果直接发图片）：\n'
            '• 战绩总结：今日 / 昨日 / 本周 / 赛季（赛季需要「基础 → 大神账号」里有该账号的凭据）\n'
            '• 玩家：数据卡片、最近对局、单局详情、历史段位、同玩胜率、双人英雄对比\n'
            '• 强度与云图：快速/竞技强度、快速/竞技英雄云图、地图云图\n'
            '• 英雄：百科（可带问题）、威能、Pick 率走势\n'
            '• 天梯：省榜、绝活榜、全服分布、选禁榜\n'
            '• 资讯：商店、赛事、活动、更新日志\n'
            '绑定：首次使用先绑定战网 ID（昵称#12345，严格区分大小写）；可换绑，不会删除记录。\n'
            '说明：今日/昨日/本周/对局/单局不支持按快速/竞技筛选；扫码登录、管理员运维、猜猜等不开放给 AI。\n'
            '用户也可以直接发 /ow 帮助 查看完整指令。'
        )
        topic = (topic or '').strip()
        if topic and topic not in text:
            text += f'\n（没有找到「{topic}」的专门说明，以上是全部 AI 可用能力。）'
        return text

    @_llm_tool('ow_help')
    async def ai_ow_help(self, event: AstrMessageEvent, topic: str = '') -> str:
        """查询本插件（守望先锋国服战绩查询）的指令用法与能力清单。

【触发准则】用户问「你能查什么」「怎么查战绩」「指令怎么用」「怎么绑定」时调用；不带参数就返回完整清单。
【负向禁令】不要用它查询实际战绩数据；要查战绩请调用对应的查询工具。

Args:
    topic (string): 可选，想看的具体主题，如 '绑定'、'赛季'、'单局'、'省榜'；留空返回全部。
        """
        if not self._ai_enabled():
            return self._ai_disabled_text()
        return self._ai_command_reference(topic)

    @_llm_tool('ow_query_summary')
    async def ai_ow_query_summary(
        self, event: AstrMessageEvent, period: str = '今日', bnet_id: str = '', season: str = ''
    ) -> str:
        """查询某个战网账号在指定时间范围内的守望先锋战绩总结图（直接发图片到聊天）。

【触发准则】用户说「今天打得怎么样」「昨天战绩」「本周战绩」「赛季总结」「今天赢了几把」等时间范围汇总时调用。
【交互原则】用户没说战网 ID 时留空 bnet_id，工具会自动查说话人自己绑定的账号，不要反问。
【负向禁令】不要用于单局详情（用 ow_query_player 的 单局）；今日/昨日/本周不支持按快速/竞技筛选。

Args:
    period (string): 时间范围，必须是 '今日'、'昨日'、'本周'、'赛季' 之一，默认 '今日'。
    bnet_id (string): 战网 ID，形如 '昵称#12345'；留空查说话人自己绑定的账号。
    season (string): 仅 period='赛季' 时使用，赛季号，如 '24'；留空为当前赛季。
        """
        if not self._ai_enabled():
            return self._ai_disabled_text()
        value = (period or '今日').strip()
        bnet = (bnet_id or '').strip()
        season_text = (season or '').strip()
        if value == '今日':
            return await self._ai_run_query(event, self.dashen_today(event, bnet), '今日战绩总结')
        if value == '昨日':
            return await self._ai_run_query(event, self.dashen_yesterday(event, bnet), '昨日战绩总结')
        if value == '本周':
            return await self._ai_run_query(event, self.dashen_week(event, bnet), '本周战绩总结')
        if value == '赛季':
            return await self._ai_run_query(
                event, self.dashen_season_report(event, bnet, season_text), '赛季总结'
            )
        return '❌ period 只支持 今日 / 昨日 / 本周 / 赛季。'

    @_llm_tool('ow_query_player')
    async def ai_ow_query_player(
        self, event: AstrMessageEvent, section: str = '数据', bnet_id: str = '',
        mode: str = '', hero: str = '', index: str = '', player2: str = '', season: str = '',
    ) -> str:
        """查询玩家维度的守望先锋数据图：详情卡片、最近对局、单局详情、历史段位、同玩胜率、双人英雄对比（直接发图片）。

【触发准则】用户问「查一下某人战绩」「这个人什么水平」「最近打了哪些局」「第 3 局详情」「和谁开黑胜率」「对比两个号」时调用。
【交互原则】用户没说战网 ID 时留空 bnet_id，自动查说话人自己的绑定账号，不要反问。
【负向禁令】对局与单局不支持按快速/竞技筛选；查赛季总结请用 ow_query_summary。

Args:
    section (string): 查询类型，必须是 '数据'、'对局'、'单局'、'段位'、'同玩'、'对比' 之一。
    bnet_id (string): 玩家一战网 ID，形如 '昵称#12345'；留空查说话人自己。
    mode (string): 模式，'快速' 或 '竞技'；仅 数据 / 对比 支持。
    hero (string): 英雄名，如 '安娜'；用于 对局 的按英雄筛选、单局 定位或 对比。
    index (string): 单局序号（1-20），如 '3'；仅 单局 使用，可配合 hero 定位英雄的第 N 局。
    player2 (string): 玩家二战网 ID；同玩 与 对比 必填，对比时如果只给一个可用说话人补位。
    season (string): 赛季号，如 '24'；仅 段位 / 对比 使用。
        """
        if not self._ai_enabled():
            return self._ai_disabled_text()
        value = (section or '数据').strip()
        bnet = (bnet_id or '').strip()
        mode_cn = self._ai_norm_mode(mode)
        hero_name = (hero or '').strip()
        index_text = (index or '').strip()
        second = (player2 or '').strip()
        season_text = (season or '').strip()
        if value == '数据':
            return await self._ai_run_query(event, self.dashen_profile(event, bnet, mode_cn), '玩家数据')
        if value == '对局':
            return await self._ai_run_query(
                event, self.dashen_match(event, bnet, hero_name, index_text), '最近对局'
            )
        if value == '单局':
            return await self._ai_run_query(
                event, self.dashen_match_detail(event, index_text, bnet, hero_name), '单局详情'
            )
        if value == '段位':
            return await self._ai_run_query(
                event, self.dashen_rank_history(event, bnet, season_text), '历史段位'
            )
        if value == '同玩':
            return await self._ai_run_query(
                event, self.dashen_sameplay(event, bnet, second), '同玩战绩'
            )
        if value == '对比':
            return await self._ai_run_query(
                event, self.ow_hero_compare(event, bnet, second, hero_name, mode_cn, season_text), '英雄对比'
            )
        return '❌ section 只支持 数据 / 对局 / 单局 / 段位 / 同玩 / 对比。'

    @_llm_tool('ow_query_strength')
    async def ai_ow_query_strength(
        self, event: AstrMessageEvent, mode: str = '竞技', bnet_id: str = '', matches: int = 0
    ) -> str:
        """评估某个战网账号在快速或竞技模式下的强度指数（直接发图片）。

【触发准则】用户说「我强度多少」「快速强度」「竞技强度」「最近几局打得怎么样（强度）」时调用。
【交互原则】没说战网 ID 就留空 bnet_id，自动查说话人自己绑定的账号。

Args:
    mode (string): '快速' 或 '竞技'，默认 '竞技'。
    bnet_id (string): 战网 ID，形如 '昵称#12345'；留空查说话人自己。
    matches (number): 参考对局数，3-12；不填按后端默认。
        """
        if not self._ai_enabled():
            return self._ai_disabled_text()
        bnet = (bnet_id or '').strip()
        matches_text = str(matches).strip()
        limit = matches_text if matches_text.isdigit() and int(matches_text) > 0 else ''
        if (mode or '').strip().lower() in ('快速', 'quick'):
            return await self._ai_run_query(event, self.quick_strength(event, bnet, limit), '快速强度')
        return await self._ai_run_query(event, self.competitive_strength(event, bnet, limit), '竞技强度')

    @_llm_tool('ow_query_treemap')
    async def ai_ow_query_treemap(
        self, event: AstrMessageEvent, view: str = '快速英雄', bnet_id: str = '', season: str = ''
    ) -> str:
        """查询快速/竞技模式的英雄使用率云图，或当前赛季的地图使用率云图（直接发图片）。

【触发准则】用户说「英雄云图」「快速云图」「竞技云图」「地图云图」「哪个英雄玩得多」「哪张地图打得多」时调用。
【交互原则】bnet_id 留空则查说话人自己绑定的账号。

Args:
    view (string): '快速英雄'、'竞技英雄' 或 '地图'，默认 '快速英雄'。
    bnet_id (string): 战网 ID；留空查说话人自己。
    season (string): 赛季号，如 '24'；仅英雄云图可用，留空为当前赛季。
        """
        if not self._ai_enabled():
            return self._ai_disabled_text()
        value = (view or '快速英雄').strip()
        bnet = (bnet_id or '').strip()
        season_text = (season or '').strip()
        if value in ('快速英雄', '快速', '快速云图'):
            return await self._ai_run_query(
                event, self.quick_hero_treemap(event, bnet, season_text), '快速英雄云图'
            )
        if value in ('竞技英雄', '竞技', '竞技云图'):
            return await self._ai_run_query(
                event, self.competitive_hero_treemap(event, bnet, season_text), '竞技英雄云图'
            )
        if value in ('地图', '地图云图'):
            return await self._ai_run_query(event, self.map_treemap(event, bnet, ''), '地图云图')
        return '❌ view 只支持 快速英雄 / 竞技英雄 / 地图。'

    @_llm_tool('ow_query_hero')
    async def ai_ow_query_hero(
        self, event: AstrMessageEvent, kind: str = '百科', hero: str = '',
        question: str = '', mode: str = '', rank: str = '',
    ) -> str:
        """查询单个英雄的资料图：百科（可带问题）、威能数据、Pick 率走势（直接发图片）。

【触发准则】用户问「安娜怎么玩」「某个英雄的威能」「这个英雄出场率/强度走势」时调用。

Args:
    kind (string): '百科'、'威能' 或 '走势'，默认 '百科'。
    hero (string): 英雄名称，如 '安娜'。
    question (string): 仅 百科 使用，可附加一个具体问题，如 '怎么对线'。
    mode (string): '快速' 或 '竞技'，仅 走势 使用。
    rank (string): 段位，如 '大师'，仅 走势 使用。
        """
        if not self._ai_enabled():
            return self._ai_disabled_text()
        value = (kind or '百科').strip()
        hero_name = (hero or '').strip()
        if value == '百科':
            return await self._ai_run_query(
                event, self.ow_hero_wiki(event, hero_name, (question or '').strip()), '英雄百科'
            )
        if value == '威能':
            return await self._ai_run_query(event, self.ow_hero_perk(event, hero_name), '英雄威能')
        if value in ('走势', 'Pick率', 'pick'):
            return await self._ai_run_query(
                event,
                self.ow_hero_pick(event, hero_name, self._ai_norm_mode(mode), self._ai_norm_rank(rank)),
                '英雄 Pick 率走势',
            )
        return '❌ kind 只支持 百科 / 威能 / 走势。'

    @_llm_tool('ow_query_meta')
    async def ai_ow_query_meta(
        self, event: AstrMessageEvent, kind: str = '分布', mode: str = '', rank: str = ''
    ) -> str:
        """查询天梯大盘环境：全英雄分布概览，或本周选禁排行（直接发图片）。

【触发准则】用户问「天梯环境怎么样」「现在什么英雄强势/被禁用」「选禁榜」「段位分布」时调用。

Args:
    kind (string): '分布' 或 '选禁榜'，默认 '分布'。
    mode (string): '快速' 或 '竞技'，默认竞技。
    rank (string): 段位，如 '大师'；不填为全部段位。
        """
        if not self._ai_enabled():
            return self._ai_disabled_text()
        value = (kind or '分布').strip()
        mode_cn = self._ai_norm_mode(mode)
        rank_cn = self._ai_norm_rank(rank)
        if value == '分布':
            return await self._ai_run_query(
                event, self.get_rank_distribution(event, mode_cn, rank_cn), '天梯环境分布'
            )
        if value in ('选禁榜', 'banpick', '选禁用'):
            return await self._ai_run_query(
                event, self.ban_pick_stats(event, mode_cn, rank_cn), '选禁榜'
            )
        return '❌ kind 只支持 分布 / 选禁榜。'

    @_llm_tool('ow_query_leaderboard')
    async def ai_ow_query_leaderboard(
        self, event: AstrMessageEvent, kind: str = '省榜', province: str = '',
        role: str = '', hero: str = '', open_queue: bool = False,
    ) -> str:
        """查询大神天梯省榜，或某个英雄的专精绝活榜（直接发图片）。

【触发准则】用户问「省榜」「北京坦克榜」「某英雄的绝活榜/专精榜」时调用。

Args:
    kind (string): '省榜' 或 '绝活榜'，默认 '省榜'。
    province (string): 省份名称，如 '北京'。
    role (string): 仅 省榜 使用，职责位置：'tank'、'dps'、'healer' 或 'open'。
    hero (string): 仅 绝活榜 使用，英雄名称，如 '猎空'。
    open_queue (boolean): 仅 绝活榜 使用，true 为开放队列，默认 false（预设）。
        """
        if not self._ai_enabled():
            return self._ai_disabled_text()
        value = (kind or '省榜').strip()
        province_text = (province or '').strip()
        if value == '省榜':
            return await self._ai_run_query(
                event,
                self.ow_rank_leaderboard(event, province_text, self._ai_norm_role(role)),
                '天梯省榜',
            )
        if value == '绝活榜':
            return await self._ai_run_query(
                event,
                self.ow_hero_leaderboard(
                    event, province_text, (hero or '').strip(), '开放' if open_queue else ''
                ),
                '英雄绝活榜',
            )
        return '❌ kind 只支持 省榜 / 绝活榜。'

    @_llm_tool('ow_query_news')
    async def ai_ow_query_news(
        self, event: AstrMessageEvent, kind: str = '商店', patch_kind: str = ''
    ) -> str:
        """查询游戏资讯：今日商店、职业赛事、版本活动公告、外服更新日志（直接发图片）。

【触发准则】用户问「今天商店刷了什么」「最近有什么比赛」「活动公告」「更新/补丁内容」时调用。

Args:
    kind (string): '商店'、'赛事'、'活动' 或 '更新'，默认 '商店'。
    patch_kind (string): 仅 更新 使用，'latest'（最新）、'small'（小补丁）、'big'（大补丁）；默认 latest。
        """
        if not self._ai_enabled():
            return self._ai_disabled_text()
        value = (kind or '商店').strip()
        if value == '商店':
            return await self._ai_run_query(event, self.ow_shop(event), '今日商店')
        if value == '赛事':
            return await self._ai_run_query(event, self.ow_esports(event), '赛事赛程')
        if value == '活动':
            return await self._ai_run_query(event, self.ow_activities(event), '版本活动')
        if value == '更新':
            patch = (patch_kind or 'latest').strip()
            if patch not in ('latest', 'small', 'big'):
                patch = 'latest'
            return await self._ai_run_query(event, self.ow_patch_notes(event, patch), '外服更新日志')
        return '❌ kind 只支持 商店 / 赛事 / 活动 / 更新。'

    @_llm_tool('ow_account_status')
    async def ai_ow_account_status(self, event: AstrMessageEvent) -> str:
        """查看当前用户绑定的战网账号（纯文本，不发图）。

【触发准则】用户问「我绑了哪个号」「当前是哪个战网」「我绑定了吗」时调用。只读，不会改绑定。
        """
        if not self._ai_enabled():
            return self._ai_disabled_text()
        user_key = str(event.get_sender_id())
        bound = await self._get_user_bind_id(user_key)
        if bound:
            accounts = await self._user_accounts(user_key)
            if len(accounts) > 1:
                others = '、'.join(a['bnet_id'] for a in accounts if not a.get('is_active'))
                return (f'当前绑定的战网账号是【{bound}】，另有 {others}（共 {len(accounts)} 个）。'
                        f'可以直接让我查当前号的战绩；要换号让用户发「ow 账号 序号」。')
            return f'当前绑定的战网账号是【{bound}】。可以直接让我查这个号的战绩。'
        return '当前还没有绑定战网账号。要查战绩请先绑定，例如「绑定 玩家#12345」。'

    @_llm_tool('ow_bind_account')
    async def ai_ow_bind_account(
        self, event: AstrMessageEvent, bnet_id: str, confirm: bool = False
    ) -> str:
        """绑定或更换当前用户的战网账号（二次确认；不会解绑、删号，也不碰大神凭据）。

【触发准则】用户说「绑定 昵称#12345」「帮我绑这个号」「我换号了」时调用。
【交互原则】第一次调用只返回确认提示，**不会**写库；用户明确同意后，再调用一次并传 confirm=true。
【负向禁令】不要代为提交 token、不要发起扫码登录；解绑/删号不开放。

Args:
    bnet_id (string): 战网 ID，形如 '昵称#12345'，严格区分大小写（全角 ＃ 会自动转半角）。
    confirm (boolean): 用户明确同意后才传 true；否则保持 false。
        """
        if not self._ai_enabled():
            return self._ai_disabled_text()
        target = (bnet_id or '').strip().lstrip('@')
        if not target or ('#' not in target and '＃' not in target):
            return '❌ 战网 ID 格式不对，应为「昵称#数字」，例如 玩家#12345（严格区分大小写）。'
        if not confirm:
            current = await self._get_user_bind_id(str(event.get_sender_id()))
            now = f'当前为【{current}】' if current else '当前未绑定'
            return (
                f'⚠️ 准备把当前战网账号设为【{target}】（{now}）。'
                '这一步只新增或更换绑定，不会删除其它账号、不会动大神凭据。'
                '请先向用户确认；用户明确同意后，再调用一次并把 confirm 设为 true。'
            )
        chunks: list[str] = []
        async for result in features_binding.dashen_bind(self, event, target):
            text = self._ai_result_text(result)
            if text:
                chunks.append(text)
        return '\n'.join(chunks) or '✅ 已更新绑定。'

    def _report_monitor_error(self, message: str, command: str = '', exc: BaseException | None = None) -> None:
        """把插件自身的一次错误写入监控（error_log + SSE 推送）。

        取代原先「给 astrbot logger 挂 Handler 抓 ERROR 日志」的写法：上架规则要求
        日志只能来自 `astrbot.api` 的 logger，插件不得使用标准库 logging、也不得
        改写宿主的 logger。所以这里不做日志拦截，改为在真正的出错点显式上报一份。

        上报失败一律静默——监控不能反过来影响主流程。
        """
        monitor = getattr(self, 'monitor', None)
        if monitor is None:
            return
        if not command:
            job = _ACTIVE_JOB.get()
            if job:
                command = str(job.get('command') or '')
        tb_text = ''
        if exc is not None:
            tb_text = ''.join(traceback.format_exception(type(exc), exc, exc.__traceback__))[:2000]
        event = {
            'level': 'ERROR',
            'message': str(message)[:500],
            'command': str(command or ''),
            'traceback': tb_text,
            'recorded_at': datetime.utcnow().isoformat(),
        }
        try:
            _sse = getattr(self, 'monitor_sse', None)
            if _sse is not None:
                _sse.publish(event)
            asyncio.ensure_future(monitor.record_error(
                event['level'], event['message'], event['command'], tb_text,
            ))
        except Exception:
            pass  # 监控不应影响主流程

    def _register_monitor_apis(self):
        """注册监控面板的 10 个 Web API 端点。"""
        # 前缀必须与 metadata.yaml 的 name 一致：插件页 bridge 按插件标识拼 /api/<name>/<route>，
        # 写死会在改名后静默 404（面板白屏但不报错）。
        P = getattr(self, 'name', '') or 'astrbot_plugin_overwatch_stats'
        ctx = self.context
        ctx.register_web_api(f'/{P}/monitor/overview', self._api_monitor_overview, ['GET'], '监控总览')
        ctx.register_web_api(f'/{P}/monitor/commands', self._api_monitor_commands, ['GET'], '指令统计')
        ctx.register_web_api(f'/{P}/monitor/commands/failures', self._api_monitor_cmd_failures, ['GET'], '指令失败原因')
        ctx.register_web_api(f'/{P}/monitor/trend', self._api_monitor_trend, ['GET'], '日趋势')
        ctx.register_web_api(f'/{P}/monitor/hourly', self._api_monitor_hourly, ['GET'], '时段分布')
        ctx.register_web_api(f'/{P}/monitor/errors', self._api_monitor_errors, ['GET'], '错误日志')
        ctx.register_web_api(f'/{P}/monitor/deploy', self._api_monitor_deploy, ['GET'], '部署状态')
        ctx.register_web_api(f'/{P}/monitor/errors/stream', self._api_monitor_errors_stream, ['GET'], 'SSE 错误流')
        ctx.register_web_api(f'/{P}/monitor/backend/perf', self._api_monitor_backend_perf, ['GET'], '后端性能')
        ctx.register_web_api(f'/{P}/monitor/backend/upstream', self._api_monitor_backend_upstream, ['GET'], '上游统计')
        ctx.register_web_api(f'/{P}/monitor/rate_limit', self._api_monitor_rate_limit, ['GET'], '限流统计')
        ctx.register_web_api(f'/{P}/monitor/clear', self._api_monitor_clear, ['POST'], '清空统计')

    def _register_binding_apis(self):
        """注册战网绑定的 Web API：GET 读列表（format=csv 时下载 CSV），POST 写（导入 / 回填）。"""
        P = getattr(self, 'name', '') or 'astrbot_plugin_overwatch_stats'
        # 读写用两条路由，且**方法列表一旦发布就不要再改**：宿主注册表按「路由 + 方法列表」去重，
        # 方法列表变了就从「原地替换」退化成「新增一条」，而匹配时先命中旧条目——热重载后旧实例的
        # 处理器会一直挡在新实现前面（表现为「改了没生效」）。旧条目只有进程重启才会清空。
        self.context.register_web_api(
            f'/{P}/binding/list', self._api_binding_list, ['GET'], '战网绑定列表 / CSV 导出',
        )
        self.context.register_web_api(
            f'/{P}/binding/import', self._api_binding_import, ['POST'], '导入战网绑定 CSV / 从 QQ 拉取资料',
        )

    def _binding_rows(self) -> list[dict]:
        """把绑定表拍平成面板行：跳过没有战网 ID 的脏记录，按绑定时间倒序。"""
        rows = []
        for user_id, raw in self._binds_cache_get_all().items():
            row = self._bind_record_view(user_id, raw)
            if not row['bnet_id']:
                continue
            rows.append(row)
        # 没有绑定时间的旧记录排在最后（'0000' 比任何 ISO 时间都小）
        rows.sort(key=lambda r: (r['bound_at'] or '0000', r['user_id']), reverse=True)
        return rows

    @staticmethod
    def _binding_filter(rows: list[dict], q: str = '', group_id: str = '') -> list[dict]:
        keyword = (q or '').strip().lower()
        group_want = (group_id or '').strip()
        if not keyword and not group_want:
            return rows
        out = []
        for row in rows:
            if group_want and row['group_id'] != group_want:
                continue
            if keyword:
                haystack = ' '.join((row['bnet_id'], str(row.get('role_id') or ''), row['sender_name'], row['user_id'], row['group_id'])).lower()
                if keyword not in haystack:
                    continue
            out.append(row)
        return out

    def _binding_group_options(self) -> list[dict]:
        """有绑定用户的分组（群）清单，按人数倒序，供面板筛选用。"""
        counts: dict[str, int] = {}
        for user_id, raw in self._binds_cache_get_all().items():
            row = self._bind_record_view(user_id, raw)
            if row['bnet_id'] and row['group_id']:
                counts[row['group_id']] = counts.get(row['group_id'], 0) + 1
        return [
            {'group_id': gid, 'count': count}
            for gid, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

    async def _binding_activity_map(self) -> dict[str, dict]:
        """每个用户的指令活跃度（累计次数 + 最近一次时间），监控未初始化时为空表。"""
        monitor = getattr(self, 'monitor', None)
        if monitor is None:
            return {}
        try:
            return await monitor.get_user_activity()
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 读取用户活跃度失败: {e}')
            return {}

    def _binding_summary(self, rows: list[dict], activity: dict[str, dict]) -> dict:
        today = datetime.now().strftime('%Y-%m-%d')
        # 监控库的 recorded_at 存 UTC 的裸 ISO 串（datetime.utcnow），这里按 UTC 比才不错位
        week_ago = (datetime.utcnow() - timedelta(days=7)).isoformat(timespec='seconds')
        return {
            'total': len(rows),
            # with_group / with_name 面板不再单独展示（新绑定都会带），保留给「还缺哪些资料」的判断
            'with_group': sum(1 for r in rows if r['group_id']),
            'with_name': sum(1 for r in rows if r['sender_name']),
            'bound_today': sum(1 for r in rows if r['bound_at'].startswith(today)),
            'active_7d': sum(
                1 for r in rows
                if str((activity.get(r['user_id']) or {}).get('last_active_at') or '') >= week_ago
            ),
            'groups': len({r['group_id'] for r in rows if r['group_id']}),
        }

    @staticmethod
    def _query_str(key: str, default: str = '') -> str:
        value = request.query.get(key, default)
        return str(value if value is not None else default)

    @classmethod
    def _query_int(cls, key: str, default: int, low: int, high: int) -> int:
        try:
            value = int(cls._query_str(key, str(default)) or default)
        except (TypeError, ValueError):
            value = default
        return max(low, min(value, high))

    async def _api_binding_list(self):
        """绑定列表：默认回 JSON；`format=csv` 时按同一筛选条件回 CSV 文件。

        一条路由两种呈现，视图侧 `apiGet('binding/list')` 与 `download('binding/list', {format:'csv'})` 共用。
        """
        try:
            q = self._query_str('q')
            group_id = self._query_str('group')
            rows = self._binding_filter(self._binding_rows(), q, group_id)
            activity = await self._binding_activity_map()
            if self._query_str('format').strip().lower() == 'csv':
                path = await asyncio.to_thread(self._write_binding_export, rows, activity)
                return file_response(str(path), filename='bindings.csv', content_type='text/csv; charset=utf-8')
            page = self._query_int('page', 1, 1, 100000)
            page_size = self._query_int('page_size', 50, 1, 500)
            start = (page - 1) * page_size
            items = rows[start:start + page_size]
            for row in items:
                act = activity.get(row['user_id']) or {}
                row['cmd_count'] = int(act.get('cmd_count') or 0)
                row['last_active_at'] = str(act.get('last_active_at') or '')
            return json_response({
                'total': len(rows),
                'page': page,
                'page_size': page_size,
                'summary': self._binding_summary(rows, activity),
                'groups': self._binding_group_options(),
                'items': items,
            })
        except Exception as e:
            logger.error(f'[astrbot_plugin_overwatch_stats] 读取绑定列表失败: {e}')
            return error_response('读取绑定列表失败', status_code=500)

    _BACKFILL_MAX_USERS = 200
    _BACKFILL_MAX_GROUPS = 20
    _BACKFILL_DELAY = 0.3

    def _iter_onebot_clients(self) -> list[tuple[str, object]]:
        """列出可用的 OneBot（aiocqhttp）客户端：[(平台实例名, client)]。

        回填走的是协议端 `call_action`（get_stranger_info / get_group_member_info）——
        只有 OneBot 系有这类接口，QQ 官方（openid）拿不到资料，只能等用户下次发消息。
        """
        out: list[tuple[str, object]] = []
        try:
            insts = list(self.context.platform_manager.platform_insts)
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 读取平台实例失败: {e}')
            return out
        for inst in insts:
            name = ''
            try:
                name = str(getattr(inst.meta(), 'name', '') or '')
            except Exception as e:
                logger.warning(f'[astrbot_plugin_overwatch_stats] 读取平台实例名失败: {e}')
            get_client = getattr(inst, 'get_client', None)
            if not callable(get_client):
                continue
            try:
                client = get_client()
            except Exception as e:
                logger.warning(f'[astrbot_plugin_overwatch_stats] 取 [{name or "?"}] 客户端失败: {e}')
                continue
            if client is None or not callable(getattr(client, 'call_action', None)):
                continue
            # 只要 OneBot 系客户端：QQ 官方/微信那些实例也有 call_action，但动作名与参数完全不同
            # （get_group_list 会报 Unknown or unsupported OneBot action），混进来只会白跑一轮。
            client_cls = type(client).__name__.lower()
            client_mod = type(client).__module__.lower()
            if not any(k in client_cls or k in client_mod for k in ('cqhttp', 'onebot', 'aiocqhttp')):
                continue
            out.append((name, client))
        return out

    @staticmethod
    async def _call_action_safe(client: object, action: str, **kwargs) -> object:
        """调一次协议端接口；失败只记日志并回 None（回填是尽力而为，不能拖垮面板）。"""
        try:
            resp = await asyncio.wait_for(client.call_action(action, **kwargs), timeout=10)
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 回填调用 {action} 失败: {e}')
            return None
        if isinstance(resp, dict) and str(resp.get('status') or '') == 'failed':
            logger.warning(f'[astrbot_plugin_overwatch_stats] 回填调用 {action} 返回失败: {resp.get("wording") or resp.get("retcode")}')
            return None
        return resp

    async def _pull_binding_profiles(self) -> dict:
        """把绑定表里缺昵称（可顺带补群）的记录，从 QQ 协议端拉一遍并写回（面板「Ctrl+刷新」）。

        - 昵称：`get_stranger_info`，一人一次
        - 群：先用 `get_group_list` 取群列表，再逐个 `get_group_member_info` 试命中，
          群数超过 `_BACKFILL_MAX_GROUPS` 就只补昵称，避免把协议端打到风控
        - 只补空字段，不覆盖已有值；只在最后统一落盘一次
        """
        result = {'updated': 0, 'skipped': 0, 'failed': 0, 'errors': []}
        clients = self._iter_onebot_clients()
        if not clients:
            result['errors'].append('没有可用的 OneBot(QQ) 机器人实例，无法拉取资料（QQ 官方 openid 拿不到资料）')
            return result
        inst_name, client = clients[0]

        binds = self._binds_cache_get_all()
        pending = []
        for user_id, raw in binds.items():
            row = self._bind_record_view(user_id, raw)
            if not row['sender_name'] or not row['group_id']:
                pending.append(row)
        pending = pending[:self._BACKFILL_MAX_USERS]
        if not pending:
            result['errors'].append('没有需要拉取资料的记录')
            return result

        groups: list[str] = []
        resp_groups = await self._call_action_safe(client, 'get_group_list')
        if isinstance(resp_groups, list):
            groups = [str(g.get('group_id')) for g in resp_groups if isinstance(g, dict) and g.get('group_id')]
        elif resp_groups is not None:
            logger.warning('[astrbot_plugin_overwatch_stats] get_group_list 返回结构异常，跳过补群')
        may_probe_groups = bool(groups) and len(groups) <= self._BACKFILL_MAX_GROUPS
        if groups and not may_probe_groups:
            result['errors'].append(f'群数 {len(groups)} 超过 {self._BACKFILL_MAX_GROUPS}，本次只拉取昵称')

        patches: dict[str, dict] = {}
        for row in pending:
            user_id = row['user_id']
            patch: dict[str, str] = {}
            if not user_id.isdigit():
                result['skipped'] += 1
                result['errors'].append(f'{user_id}：不是 QQ 号（QQ 官方 openid），协议端查不到资料')
                continue
            info = await self._call_action_safe(client, 'get_stranger_info', user_id=int(user_id), no_cache=True)
            if isinstance(info, dict):
                nickname = str(info.get('nickname') or info.get('card') or '').strip()
                if nickname and not row['sender_name']:
                    patch['sender_name'] = nickname
                else:
                    result['errors'].append(f'{user_id}：协议端没返回昵称（{str(info)[:80]}）')
            if may_probe_groups and not row['group_id']:
                for group_id in groups:
                    member = await self._call_action_safe(
                        client, 'get_group_member_info', group_id=int(group_id) if group_id.isdigit() else group_id,
                        user_id=int(user_id), no_cache=True,
                    )
                    await asyncio.sleep(self._BACKFILL_DELAY)
                    if isinstance(member, dict) and str(member.get('user_id') or '') == user_id:
                        patch['group_id'] = group_id
                        break
            if patch:
                patches[user_id] = patch
                result['updated'] += 1
            else:
                result['failed'] += 1
            await asyncio.sleep(self._BACKFILL_DELAY)

        if patches:
            async with self.file_lock:
                current = self._binds_cache_get_all()
                for user_id, patch in patches.items():
                    raw = current.get(user_id)
                    if raw is None:
                        continue
                    view = self._bind_record_view(user_id, raw)
                    # 只补当前账号的时间，不动账号列表结构
                    accounts = self._bind_accounts(raw)
                    active = view['bnet_id']
                    for account in accounts:
                        if account['bnet_id'] == active and patch.get('bound_at'):
                            account['bound_at'] = patch['bound_at']
                    rebuilt = self._build_bind_record(
                        active,
                        sender_name=patch.get('sender_name', ''),
                        platform=view['platform'] or inst_name,
                        bot_id=view['bot_id'],
                        group_id=patch.get('group_id', ''),
                        session=view['session'],
                        bound_at=view['bound_at'],
                        previous={**raw, 'accounts': accounts} if isinstance(raw, dict) else raw,
                        stamp_first_bind=False,
                    )
                    # 拉取资料只是补字段，不算「绑定更新」：保留原 updated_at
                    rebuilt['updated_at'] = view['updated_at'] or rebuilt['updated_at']
                    current[user_id] = rebuilt
                self._save_binds(current)
            try:
                self._notice_service.invalidate_bind_cache('')
            except Exception as e:
                logger.warning(f'[astrbot_plugin_overwatch_stats] 回填后清理提示缓存失败: {e}')
        logger.info(
            f'[astrbot_plugin_overwatch_stats] 绑定资料拉取完成（{inst_name or "onebot"}）：'
            f'补到 {result["updated"]} 条、未取到 {result["failed"]} 条、跳过 {result["skipped"]} 条'
        )
        return result

    async def _api_binding_import(self):
        """POST：`{"action":"pull"}` 从 QQ 拉取缺失的昵称/群；否则按字段名 `file` 的 CSV 导入。"""
        try:
            # 回填走 JSON 体（bridge.apiPost）；CSV 导入走 multipart。先按 content-type 分流，
            # 读原始 body 再自己解析——宿主这层的 request.json() 在扩展路由上拿不到已解析的对象。
            action = ''
            content_type = str(getattr(request, 'content_type', '') or '').lower()
            if 'json' in content_type:
                raw_body = await request.body()
                if raw_body:
                    try:
                        payload = json.loads(raw_body)
                        if isinstance(payload, dict):
                            action = str(payload.get('action') or '').strip().lower()
                    except ValueError as e:
                        logger.warning(f'[astrbot_plugin_overwatch_stats] 绑定路由的 JSON 体解析失败: {e}')
            action = action or self._query_str('action').strip().lower()
            if action in ('pull', 'backfill'):  # backfill 是旧名，保留一版兼容
                return json_response(await self._pull_binding_profiles())
            files = await request.files()
            upload = files.get('file')
            if upload is None:
                return error_response('缺少 CSV 文件（上传字段名必须是 file）', status_code=400)
            if upload.content_length and upload.content_length > self._BIND_IMPORT_MAX_BYTES:
                return error_response('CSV 超过 2 MB 上限，请拆分后再导入', status_code=400)
            raw = await upload.read()
            if len(raw) > self._BIND_IMPORT_MAX_BYTES:
                return error_response('CSV 超过 2 MB 上限，请拆分后再导入', status_code=400)
            try:
                text = raw.decode('utf-8-sig')
            except UnicodeDecodeError:
                # Excel 另存的 GBK CSV 也接住，别让用户为编码重做文件
                text = raw.decode('gbk', errors='replace')
            result = await self._import_bindings(text)
            return json_response(result)
        except Exception as e:
            logger.error(f'[astrbot_plugin_overwatch_stats] 导入绑定 CSV 失败: {e}')
            return error_response('导入失败', status_code=500)

    _BIND_IMPORT_MAX_BYTES = 2 * 1024 * 1024
    _BIND_IMPORT_MAX_ROWS = 5000
    _BIND_IMPORT_HEADER_ALIASES = {
        '用户sid': 'user_id', 'user_id': 'user_id', 'userid': 'user_id', 'qq': 'user_id', '用户': 'user_id',
        '昵称': 'sender_name', 'sender_name': 'sender_name', 'nickname': 'sender_name',
        '战网id': 'bnet_id', 'bnet_id': 'bnet_id', 'battletag': 'bnet_id', '战网': 'bnet_id',
        '机器人渠道': 'bot_id', 'bot_id': 'bot_id', '渠道': 'bot_id',
        '绑定群': 'group_id', 'group_id': 'group_id', '群号': 'group_id',
        '平台': 'platform', 'platform': 'platform',
        '首次绑定': 'bound_at', 'bound_at': 'bound_at',
        '最近更新': 'updated_at', 'updated_at': 'updated_at',
        '会话': 'session', 'session': 'session', 'umo': 'session',
    }

    @classmethod
    def _bind_import_header_map(cls, header: list[str]) -> dict[int, str]:
        """把 CSV 表头映射成字段名：认中文（导出的原样表头）也认英文 key，未知列忽略。"""
        mapping: dict[int, str] = {}
        for idx, name in enumerate(header):
            field = cls._BIND_IMPORT_HEADER_ALIASES.get(str(name).strip().lstrip('\ufeff').strip().lower())
            if field:
                mapping[idx] = field
        return mapping

    async def _import_bindings(self, text: str) -> dict:
        """把 CSV 合并进绑定表：以「用户SID」为主键新增或更新，返回计数与逐行错误。

        规则：表头认中文/英文两套写法；没有战网ID的行跳过；首次绑定时间只认 CSV 里给的，
        没给就留空（面板显示「旧记录」），不凭空补一个假时间。
        """
        result = {'added': 0, 'updated': 0, 'skipped': 0, 'errors': []}
        rows = list(csv.reader(io.StringIO(text)))
        if not rows:
            result['errors'].append('CSV 是空的')
            return result
        header_map = self._bind_import_header_map(rows[0])
        fields = set(header_map.values())
        if not {'user_id', 'bnet_id'} <= fields:
            result['errors'].append('表头里必须同时有「用户SID」与「战网ID」（可直接用导出的 CSV 改）')
            return result
        body = rows[1:]
        if len(body) > self._BIND_IMPORT_MAX_ROWS:
            result['errors'].append(f'行数超过上限 {self._BIND_IMPORT_MAX_ROWS}，请拆分后再导入')
            return result

        async with self.file_lock:
            binds = self._binds_cache_get_all()
            for line_no, row in enumerate(body, start=2):
                values = {field: (row[idx].strip() if idx < len(row) else '') for idx, field in header_map.items()}
                user_id = values.get('user_id', '')
                bnet_id = values.get('bnet_id', '')
                if not user_id and not bnet_id:
                    continue  # 空行
                if not user_id:
                    result['skipped'] += 1
                    result['errors'].append(f'第 {line_no} 行缺用户SID')
                    continue
                if not bnet_id or ('#' not in bnet_id and '＃' not in bnet_id):
                    result['skipped'] += 1
                    result['errors'].append(f'第 {line_no} 行战网ID不合法：{bnet_id or "（空）"}')
                    continue
                existed = user_id in binds
                # 并入而不是覆盖：CSV 一行 = 该用户的一个账号，原有账号保留，这一行成为当前
                binds[user_id] = self._build_bind_record(
                    bnet_id,
                    sender_name=values.get('sender_name', ''),
                    platform=values.get('platform', ''),
                    bot_id=values.get('bot_id', ''),
                    group_id=values.get('group_id', ''),
                    session=values.get('session', ''),
                    bound_at=values.get('bound_at', ''),
                    previous=binds.get(user_id),
                    stamp_first_bind=False,
                )
                if existed:
                    result['updated'] += 1
                else:
                    result['added'] += 1
            self._save_binds(binds)
        # 绑定表整体变了：让提示服务的战网 ID 缓存整体失效
        try:
            self._notice_service.invalidate_bind_cache('')
        except Exception as e:
            logger.warning(f'[astrbot_plugin_overwatch_stats] 导入后清理提示缓存失败: {e}')
        logger.info(
            f'[astrbot_plugin_overwatch_stats] 绑定 CSV 导入完成：新增 {result["added"]}、'
            f'更新 {result["updated"]}、跳过 {result["skipped"]}'
        )
        return result

    @staticmethod
    def _csv_cell(value: object) -> str:
        text = str(value or '')
        if any(ch in text for ch in (',', '"', '\n', '\r')):
            return '"' + text.replace('"', '""') + '"'
        return text

    def _write_binding_export(self, rows: list[dict], activity: dict[str, dict]) -> Path:
        """把绑定行写成 CSV（UTF-8 BOM，Excel 直接打开不乱码）；顺带清理 1 小时前的旧导出。"""
        temp_dir = self.plugin_data_dir / 'temp'
        temp_dir.mkdir(parents=True, exist_ok=True)
        cutoff = time.time() - 3600
        for old in temp_dir.glob('bindings_export_*.csv'):
            try:
                if old.stat().st_mtime < cutoff:
                    old.unlink()
            except OSError:
                pass
        header = ['用户SID', '昵称', '战网ID', '机器人渠道', '绑定群', '平台', '首次绑定', '最近更新',
                  '会话', '查询次数', '最近活跃']
        lines = [','.join(header)]
        for row in rows:
            act = activity.get(row['user_id']) or {}
            lines.append(','.join(self._csv_cell(v) for v in (
                row['user_id'], row['sender_name'], row['bnet_id'], row['bot_id'], row['group_id'],
                row['platform'], row['bound_at'], row['updated_at'], row['session'],
                act.get('cmd_count') or 0, act.get('last_active_at') or '',
            )))
        path = temp_dir / f'bindings_export_{datetime.now().strftime("%Y%m%d%H%M%S%f")}.csv'
        path.write_text('\r\n'.join(lines) + '\r\n', encoding='utf-8-sig')
        return path


    async def _api_monitor_overview(self):
        if not self.monitor:
            return json_response({'error': '监控未初始化'})
        start = request.query.get('start', '', type=str)
        end = request.query.get('end', '', type=str)
        data = await self.monitor.get_overview(start=start or None, end=end or None)
        dm = self.deploy_manager
        try:
            status = dm.status()
        except Exception:
            status = None
        data['deploy'] = {'mode': dm.mode, 'state': status.state if status else 'unknown', 'process_alive': status.process_alive if status else False, 'backend_port': status.backend_port if status else 0, 'pid': status.process_pid if status else None, 'git_commit': status.git_commit if status else 'unknown', 'last_deploy_time': status.last_deploy_time if status else 0, 'last_error': status.last_error if status else ''} if status else {'mode': dm.mode, 'state': 'unknown'}
        rl_stats = await self.monitor.get_rate_limit_stats()
        data['rate_limit'] = rl_stats
        data['rate_limit_config'] = {
            'cmd_enabled': getattr(self, '_concurrency_enabled', False),
            'cmd_per_user_max': getattr(self, '_concurrency_per_user', 2),
            'cmd_light_max': getattr(self, '_concurrency_light_max', 0),
            'cmd_heavy_max': getattr(self, '_concurrency_heavy_max', 10),
            'privileged_backend_enabled': bool(self.privileged_base_url),
        }
        return json_response(data)

    async def _api_monitor_commands(self):
        if not self.monitor:
            return json_response({'error': '监控未初始化'})
        category = request.query.get('category', '', type=str)
        search = request.query.get('search', '', type=str)
        start = request.query.get('start', '', type=str)
        end = request.query.get('end', '', type=str)
        data = await self.monitor.get_cmd_stats(category=category, search=search, start=start or None, end=end or None)
        return json_response(data)

    async def _api_monitor_cmd_failures(self):
        if not self.monitor:
            return json_response({'error': '监控未初始化'})
        cmd = request.query.get('cmd', '', type=str)
        start = request.query.get('start', '', type=str)
        end = request.query.get('end', '', type=str)
        if not cmd:
            return json_response({'error': '缺少 cmd 参数'})
        reasons = await self.monitor.get_cmd_failure_reasons(cmd, start=start or None, end=end or None)
        return json_response({'cmd': cmd, 'reasons': reasons})

    async def _api_monitor_trend(self):
        if not self.monitor:
            return json_response({'error': '监控未初始化'})
        cmd = request.query.get('cmd', '', type=str)
        days = request.query.get('days', 7, type=int)
        data = await self.monitor.get_cmd_trend(cmd_name=cmd, days=max(1, min(90, days)))
        return json_response(data)

    async def _api_monitor_hourly(self):
        if not self.monitor:
            return json_response({'error': '监控未初始化'})
        date = request.query.get('date', '', type=str)
        data = await self.monitor.get_hourly_distribution(date=date)
        return json_response(data)

    async def _api_monitor_errors(self):
        if not self.monitor:
            return json_response({'error': '监控未初始化'})
        limit = request.query.get('limit', 50, type=int)
        offset = request.query.get('offset', 0, type=int)
        level = request.query.get('level', '', type=str)
        rows, total = await self.monitor.get_errors(limit=min(limit, 200), offset=offset, level=level)
        return json_response({'rows': rows, 'total': total})

    async def _api_monitor_deploy(self):
        dm = self.deploy_manager
        try:
            status = dm.status()
        except Exception:
            return json_response({'error': '获取部署状态失败'})
        return json_response({'mode': dm.mode, 'state': status.state, 'backend_dir': str(status.backend_dir) if status.backend_dir else '', 'backend_port': status.backend_port, 'backend_host': status.backend_host, 'git_commit': status.git_commit, 'process_alive': status.process_alive, 'process_pid': status.process_pid, 'last_deploy_time': status.last_deploy_time, 'last_error': status.last_error})

    async def _api_monitor_errors_stream(self):
        if not self.monitor_sse:
            return error_response('监控未初始化', status_code=503)

        async def stream():
            if self.monitor:
                existing = await self.monitor.get_all_errors()
                import json as _json
                yield f'event: init\ndata: {_json.dumps(existing[-100:], ensure_ascii=False)}\n\n'
            async for event in self.monitor_sse.subscribe(poll_timeout=5.0):
                import json as _json
                if event.get('_heartbeat'):
                    yield ': heartbeat\n\n'
                else:
                    yield f'data: {_json.dumps(event, ensure_ascii=False)}\n\n'
        return stream_response(stream())

    async def _api_monitor_backend_perf(self):
        db_path = getattr(self, '_req_metrics_db_path', None)
        if not db_path or not str(db_path):
            hint = '未配置 sqlite_db_path' if self.deploy_manager.mode == 'manual' else 'auto 模式未找到 overstats_backend'
            expected = str(self.plugin_data_dir / 'overstats_backend' / 'src' / 'db' / 'request_metrics.sqlite3')
            return json_response({'available': False, 'data': [], 'hint': hint, 'expected_path': expected})
        endpoint = request.query.get('endpoint', '', type=str)
        hours = request.query.get('hours', 24, type=int)
        reader = getattr(self, '_backend_metrics_reader', None) or BackendMetricsReader()
        perf = reader.get_endpoint_perf_stats(str(db_path), endpoint=endpoint, time_range_hours=hours)
        slow = reader.get_slow_endpoints(str(db_path), time_range_hours=hours)
        info = reader.get_db_info(str(db_path))
        return json_response({'available': True, 'perf': perf, 'slow': slow, 'db_info': info})

    async def _api_monitor_backend_upstream(self):
        db_path = getattr(self, '_req_metrics_db_path', None)
        if not db_path or not str(db_path):
            return json_response({'available': False, 'data': [], 'table_exists': False})
        limit = request.query.get('limit', 30, type=int)
        reader = getattr(self, '_backend_metrics_reader', None) or BackendMetricsReader()
        result = reader.get_upstream_stats(str(db_path), limit=limit)
        return json_response({'available': True, **result})

    async def _api_monitor_rate_limit(self):
        if not self.monitor:
            return json_response({'error': '监控未初始化'})
        stats = await self.monitor.get_rate_limit_stats()
        return json_response({'stats': stats, 'config': {
            'cmd_enabled': getattr(self, '_concurrency_enabled', False),
            'cmd_per_user_max': getattr(self, '_concurrency_per_user', 2),
            'cmd_light_max': getattr(self, '_concurrency_light_max', 0),
            'cmd_heavy_max': getattr(self, '_concurrency_heavy_max', 10),
            'privileged_backend_enabled': bool(self.privileged_base_url),
        }})

    async def _api_monitor_clear(self):
        if not self.monitor:
            return json_response({'error': '监控未初始化'})
        deleted = await self.monitor.clear_all_stats()
        if self.monitor_sse:
            pass
        return json_response({'deleted': deleted, 'message': f'已清空 {deleted} 条记录'})




