"""部署管理器：编排 Overstats 后端一键部署全流程。

整合 git_ops / venv_ops / config_writer / process_runner，提供
deploy / start / stop / restart / update / status 等高层接口，
供 main.py 调用。所有逻辑独立于 main.py。
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from astrbot.api import logger

from . import config_writer, git_ops, process_runner, uninstaller, venv_ops

# 部署状态常量
STATE_IDLE = "idle"                # 未部署
STATE_DEPLOYING = "deploying"      # 部署中
STATE_RUNNING = "running"          # 后端运行中
STATE_STOPPED = "stopped"          # 已手动停止
STATE_FAILED = "failed"            # 部署或运行失败

# 配置页「后端状态」字段的展示文案：AstrBot 配置页没有按钮与只读文本控件，
# 「立即下载」只能做成一次性 bool 开关、结果只能写进插件自己维护的字符串字段。
UI_STATE_UNDEPLOYED = "未部署"
UI_STATE_STOPPED = "已停止"
UI_STATE_DEPLOYING = "部署中…"
UI_STATE_READY = "已就绪"
UI_STATE_READY_NO_ACCOUNT = "已就绪（未填大神账号）"
UI_STATE_FAILED_PREFIX = "部署失败："
_UI_STATE_REASON_MAX = 120

# AstrBot 默认 PyPI 镜像源
_DEFAULT_PYPI_INDEX = "https://mirrors.aliyun.com/pypi/simple/"

# 读取文件尾部时单次最多读取的字节数（避免大日志文件整体载入内存）
_TAIL_READ_BYTES = 256 * 1024


def _clip_reason(text: str, limit: int = _UI_STATE_REASON_MAX) -> str:
    """把失败原因压成一行短文案，塞进配置页的「后端状态」字段。

    完整原因仍在日志里；配置页一行字段只放得下这么多，换行会把输入框撑开。
    """
    compact = " ".join(str(text).split())
    return compact if len(compact) <= limit else compact[:limit] + "…"


def _read_tail_lines(path: Path, lines: int) -> list[str]:
    """从文件末尾读取最后 N 行。

    Args:
        path: 文件路径
        lines: 行数，<=0 表示返回可见范围内的全部行

    Returns:
        行列表（最旧在前），文件不存在或读取失败时返回空列表。
    """
    try:
        if not path.is_file():
            return []
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            read_size = min(size, _TAIL_READ_BYTES)
            f.seek(size - read_size)
            data = f.read(read_size)
    except OSError as e:
        logger.debug(f"[astrbot_plugin_overwatch_stats] 读取日志文件失败 {path}: {e}")
        return []

    text = data.decode("utf-8", errors="replace")
    result = text.splitlines()
    if read_size < size and result:
        # 从字节中间截断，首行可能不完整，丢弃
        result = result[1:]
    if lines <= 0:
        return result
    return result[-lines:]


@dataclass
class DeployResult:
    """部署/更新操作的结果。"""
    success: bool
    message: str
    logs: list[str] = field(default_factory=list)
    elapsed: float = 0.0


@dataclass
class DeployStatus:
    """当前部署状态快照。"""
    state: str = STATE_IDLE
    mode: str = "manual"
    backend_dir: str = ""
    venv_dir: str = ""
    backend_port: int = 18081
    backend_host: str = "127.0.0.1"
    git_commit: str = "unknown"
    process_alive: bool = False
    process_pid: Optional[int] = None
    last_deploy_time: float = 0.0
    last_error: str = ""


class DeployManager:
    """Overstats 后端部署管理器。

    负责编排 git clone / venv 创建 / 依赖安装 / 配置生成 / 子进程启动 全流程，
    并提供生命周期管理与状态查询接口。
    """

    # KV 存储 key：持久化部署状态
    _KV_STATE_KEY = "overstats_deploy_state"

    def __init__(
        self,
        plugin_data_dir: str | Path,
        config: dict,
        context=None,
        raw_config: Mapping[str, object] | None = None,
    ):
        """
        Args:
            plugin_data_dir: 插件数据目录（data/plugin_data/<插件标识>/）
            config: 拍平后的插件配置字典（叶子 key → 值）
            context: AstrBot Context 对象（用于读取全局 pypi 镜像源配置与 KV 存储）
            raw_config: 未拍平的 AstrBotConfig，用于把「立即下载」开关与后端状态
                回写到配置页；缺失时（离线脚本）回写自动跳过
        """
        self._data_dir = Path(plugin_data_dir)
        self._config = config
        self._context = context
        self._raw_config = raw_config
        # 回写配置与部署共用事件循环，单独一把锁避免两次回写互相覆盖
        self._config_write_lock = asyncio.Lock()
        # 「后端状态」字段的当前值（初值来自上次回写的配置）
        self._ui_state = str(self._config.get("backend_state", "") or "").strip()
        # 配置页「立即下载并部署后端」开关在本次加载时是否被打开
        self._install_requested = bool(self._config.get("backend_install_now", False))

        # 部署目录：data/plugin_data/<插件标识>/overstats_backend/
        self._backend_dir = self._data_dir / "overstats_backend"
        self._venv_dir = self._data_dir / "overstats_backend_venv"
        self._requirements_file = self._backend_dir / "requirements.txt"

        # 持久化日志文件路径：data/plugin_data/<插件标识>/overstats_backend.log
        self._log_file = self._data_dir / "overstats_backend.log"

        # 子进程运行器（内存缓冲 300 行 + 持久化文件 300 行）
        self._runner = process_runner.ProcessRunner(
            max_log_lines=300,
            log_file_path=self._log_file,
            max_file_log_lines=300,
        )

        # 运行时状态（内存）
        self._state: str = STATE_IDLE
        self._last_deploy_time: float = 0.0
        self._last_error: str = ""
        self._git_commit: str = "unknown"
        self._deploy_lock = asyncio.Lock()
        self._auto_started = False

    # ------------------------------------------------------------------ #
    # 配置访问
    # ------------------------------------------------------------------ #

    @property
    def mode(self) -> str:
        """当前部署模式：auto（一键托管，默认）或 manual（独立链接）。"""
        return str(self._config.get("deploy_mode", "auto")).lower()

    @property
    def is_auto_mode(self) -> bool:
        return self.mode == "auto"

    @property
    def backend_host(self) -> str:
        return str(self._config.get("backend_host", "127.0.0.1") or "127.0.0.1")

    @property
    def backend_port(self) -> int:
        try:
            return int(self._config.get("backend_port", 18081) or 18081)
        except (TypeError, ValueError):
            return 18081

    @property
    def backend_dir(self) -> Path:
        return self._backend_dir

    @property
    def repo_url(self) -> str:
        return str(self._config.get("backend_repo_url", "https://github.com/AddOneSecondL/Overstats.git"))

    @property
    def has_dashen_accounts(self) -> bool:
        """是否填了真实可用的大神账号（占位账号不算）。"""
        return config_writer.has_valid_accounts(self._config)

    @property
    def dashen_accounts(self) -> list[dict]:
        """合并后的大神账号列表（面板列表 + 批量导入，按 role_id 去重）。

        业务层按玩家 role_id 找 token 时用（赛季总结接口的 token 与 roleId 必须
        同属一个账号），所以这里必须与写进后端 config.py 的账号完全一致。
        """
        return config_writer.collect_accounts(self._config)

    async def save_dashen_account(self, role_id: int, token: str, name: str = "") -> bool:
        """把扫码拿到的大神账号写回配置（同 role_id 覆盖）。

        扫码成功后自动落盘，聊天里就不用再把 token 发给用户。
        """
        try:
            role = int(role_id)
        except (TypeError, ValueError):
            return False
        secret = str(token or "").strip()
        if role <= 0 or not secret:
            return False

        accounts = [
            dict(acc) for acc in (self._config.get("dashen_accounts") or []) if isinstance(acc, dict)
        ]
        label = str(name or "").strip() or f"账号{role}"
        replaced = False
        for acc in accounts:
            try:
                same = int(acc.get("role_id", 0)) == role
            except (TypeError, ValueError):
                same = False
            if same:
                acc["role_id"] = role
                acc["token"] = secret
                acc["name"] = str(acc.get("name") or label)
                replaced = True
                break
        if not replaced:
            accounts.append({"name": label, "role_id": role, "token": secret})

        group = self._config_group_for("dashen_accounts")
        target = group if isinstance(group, dict) else self._raw_config
        if not isinstance(target, dict):
            return False
        target["dashen_accounts"] = accounts
        self._config["dashen_accounts"] = accounts

        raw = self._raw_config
        saver_async = getattr(raw, "save_config_async", None)
        saver_sync = getattr(raw, "save_config", None)
        async with self._config_write_lock:
            try:
                if callable(saver_async):
                    await saver_async()
                elif callable(saver_sync):
                    saver_sync()
                else:
                    return False
            except (OSError, TypeError, ValueError) as e:
                logger.warning(f"[astrbot_plugin_overwatch_stats] 保存大神账号失败: {e}")
                return False
        logger.info(
            f"[astrbot_plugin_overwatch_stats] 大神账号已写入配置: role_id={role} "
            f"{'（覆盖）' if replaced else '（新增）'}"
        )
        return True

    @property
    def is_backend_ready(self) -> bool:
        """auto 模式下后端是否已安装并正在运行（轻量检查，不发起 git/HTTP）。"""
        return (
            (self._backend_dir / "run.py").exists()
            and venv_ops.exists(self._venv_dir)
            and self._runner.is_alive
        )

    # ------------------------------------------------------------------ #
    # 配置页回写（一次性开关 + 状态字段）
    # ------------------------------------------------------------------ #

    def _is_deployed(self) -> bool:
        """后端代码与虚拟环境是否都已就位（不检查进程）。"""
        return (self._backend_dir / "run.py").exists() and venv_ops.exists(self._venv_dir)

    def _config_group_for(self, key: str) -> dict | None:
        """找到包含 ``key`` 的配置组，回写装在该组里。

        schema 是「顶层组 → 子组 → 叶子项」最多两层，这里按这个深度找；找不到时
        退回顶层（离线脚本/测试桩传拍平结构）。非 dict（未注入）返回 None。
        """
        raw = self._raw_config
        if not isinstance(raw, dict):
            return None
        if key in raw:
            return raw
        for group in raw.values():
            if not isinstance(group, dict):
                continue
            if key in group:
                return group
            for sub in group.values():
                if isinstance(sub, dict) and key in sub:
                    return sub
        return None

    def _ui_state_for_runtime(self, *, keep_failure: bool) -> str:
        """按运行状态推出配置页该显示的后端状态。

        ``keep_failure`` 为真时保留上次自动安装写下的失败原因：本实例还没跑过
        部署，不能把「部署失败」洗成「未部署」，否则用户看不到原因、也会触发
        每次保存配置都重跑一遍下载。
        """
        if self._state == STATE_FAILED and self._last_error:
            return UI_STATE_FAILED_PREFIX + _clip_reason(self._last_error)
        if self._state == STATE_DEPLOYING:
            return UI_STATE_DEPLOYING
        if self.is_backend_ready:
            if not config_writer.has_valid_accounts(self._config):
                return UI_STATE_READY_NO_ACCOUNT
            return UI_STATE_READY
        if self._is_deployed():
            return UI_STATE_STOPPED
        if keep_failure and self._ui_state.startswith(UI_STATE_FAILED_PREFIX):
            return self._ui_state
        return UI_STATE_UNDEPLOYED

    async def _write_back_config(
        self,
        *,
        install_now: bool | None = None,
        state: str | None = None,
        values: dict[str, object] | None = None,
    ) -> None:
        """把插件维护的字段写回配置页（值未变化时不落盘）。

        配置页保存配置会热重载插件，所以「立即下载」只能做成「打开开关 + 保存」
        再由插件在加载时读到 True 后自己关掉；结果写进 ``backend_state`` 与赛季
        相关字段，供用户在同一个页面看到，不用去翻日志。
        """
        changed = False
        if state is not None and state != self._ui_state:
            group = self._config_group_for("backend_state")
            if group is not None:
                group["backend_state"] = state
                self._config["backend_state"] = state
                self._ui_state = state
                changed = True
        if install_now is not None:
            group = self._config_group_for("backend_install_now")
            if group is not None and bool(group.get("backend_install_now", False)) != install_now:
                group["backend_install_now"] = install_now
                self._config["backend_install_now"] = install_now
                changed = True
        for key, value in (values or {}).items():
            group = self._config_group_for(key)
            if group is None or group.get(key) == value:
                continue
            group[key] = value
            self._config[key] = value
            changed = True
        if not changed:
            return

        raw = self._raw_config
        saver_async = getattr(raw, "save_config_async", None)
        saver_sync = getattr(raw, "save_config", None)
        async with self._config_write_lock:
            try:
                if callable(saver_async):
                    await saver_async()
                elif callable(saver_sync):
                    saver_sync()
                else:
                    # 裸 dict（离线脚本/测试桩）：没有持久化入口，跳过即可
                    return
            except (OSError, TypeError, ValueError) as e:
                logger.warning(f"[astrbot_plugin_overwatch_stats] 回写插件配置失败: {e}")

    async def _sync_ui_state(self, *, keep_failure: bool = False) -> None:
        """把当前后端状态与自动推出的赛季/年份回显到配置页。"""
        await self._write_back_config(
            state=self._ui_state_for_runtime(keep_failure=keep_failure),
            values=self._auto_follow_values(),
        )

    def _auto_follow_values(self) -> dict[str, object]:
        """按「自动跟随」开关算出配置页该显示的赛季与赛事年份。

        开关关闭时返回配置里现有的值（等于不回写）；资源还没下载好时同样原样返回。
        """
        return {
            "dashen_current_season": config_writer.resolve_effective_season(self._backend_dir, self._config),
            "dashen_dts": config_writer.resolve_effective_dts(self._backend_dir, self._config),
        }

    def resolve_base_url(self) -> str:
        """根据部署模式返回插件应使用的 base_url。

        - auto 模式：指向本地托管的后端
        - manual 模式：使用用户配置的 overstats_api_url
        """
        if self.is_auto_mode:
            return f"http://{self.backend_host}:{self.backend_port}/api/v2"
        return str(self._config.get("overstats_api_url", "http://127.0.0.1:18080/api/v2"))

    def _get_pypi_index(self) -> str:
        """获取 PyPI 镜像源地址，优先使用 AstrBot 全局配置。"""
        try:
            if self._context and hasattr(self._context, "get_config"):
                cfg = self._context.get_config()
                url = getattr(cfg, "pypi_index_url", "") if cfg else ""
                if url:
                    return str(url)
        except Exception:
            pass
        return _DEFAULT_PYPI_INDEX

    def _get_pip_extra_args(self) -> str:
        """获取 AstrBot 配置的额外 pip 参数。"""
        try:
            if self._context and hasattr(self._context, "get_config"):
                cfg = self._context.get_config()
                arg = getattr(cfg, "pip_install_arg", "") if cfg else ""
                if arg:
                    return str(arg)
        except Exception:
            pass
        return ""

    def _get_proxy_config(self) -> dict:
        """获取 GitHub 加速代理配置字典，传递给 git_ops。"""
        return {
            "github_proxy_enabled": bool(self._config.get("github_proxy_enabled", False)),
            "github_proxy_primary": str(self._config.get("github_proxy_primary", git_ops.DEFAULT_PROXY_PRIMARY) or git_ops.DEFAULT_PROXY_PRIMARY),
            "github_proxy_fallback": str(self._config.get("github_proxy_fallback", git_ops.DEFAULT_PROXY_FALLBACK) or git_ops.DEFAULT_PROXY_FALLBACK),
            "github_proxy_custom": str(self._config.get("github_proxy_custom", "") or ""),
        }

    async def _select_analysis_provider(self):
        """选出 AI 锐评要用的模型。

        优先用配置里指定的 Provider；没指定（或找不到）就用 AstrBot
        当前的对话模型——所以「模型不填」也能自动跑起来。
        """
        if self._context is None:
            return None
        provider_id = str(self._config.get("analysis_provider_id", "") or "").strip()
        if provider_id:
            get_all = getattr(self._context, "get_all_providers", None)
            if callable(get_all):
                try:
                    for provider in get_all() or []:
                        provider_config = getattr(provider, "provider_config", None) or {}
                        if str(provider_config.get("id", "")) == provider_id:
                            return provider
                except Exception as e:
                    logger.warning(f"[astrbot_plugin_overwatch_stats] 读取 AstrBot 模型列表失败: {e}")
            logger.warning(
                f"[astrbot_plugin_overwatch_stats] 找不到配置的 AI 锐评模型 {provider_id}，改用当前对话模型"
            )

        getter = getattr(self._context, "get_using_provider_async", None)
        if callable(getter):
            try:
                provider = await getter()
                if provider is not None:
                    return provider
            except Exception as e:
                logger.warning(f"[astrbot_plugin_overwatch_stats] 读取当前对话模型失败: {e}")
        getter = getattr(self._context, "get_using_provider", None)
        if callable(getter):
            try:
                provider = getter()
                if provider is not None:
                    return provider
            except Exception as e:
                logger.warning(f"[astrbot_plugin_overwatch_stats] 读取当前对话模型失败: {e}")
        return None

    async def _resolve_analysis_credentials(self) -> dict:
        """把选中的 AstrBot Provider 解析成后端需要的接口地址 / Key / 模型名。

        用户已经填了完整的「自定义接口」时不动他们填的值；否则用 Provider
        的原生配置覆盖，避免让用户把同一套凭据再抄一遍。
        """
        provider_id = str(self._config.get("analysis_provider_id", "") or "").strip()
        custom_fields = ("analysis_base_url", "analysis_api_key", "analysis_model")
        custom_complete = all(str(self._config.get(key, "") or "").strip() for key in custom_fields)
        if not provider_id and custom_complete:
            return {}

        provider = await self._select_analysis_provider()
        if provider is None:
            logger.warning("[astrbot_plugin_overwatch_stats] 没有可用的 AstrBot 模型，AI 锐评暂不启用")
            return {}

        provider_config = getattr(provider, "provider_config", None) or {}
        api_base = str(provider_config.get("api_base", "") or "").strip()
        raw_keys = provider_config.get("key", "")
        if isinstance(raw_keys, (list, tuple)):
            api_key = str(raw_keys[0]).strip() if raw_keys else ""
        else:
            api_key = str(raw_keys or "").strip()
        model = ""
        get_model = getattr(provider, "get_model", None)
        if callable(get_model):
            model = str(get_model() or "").strip()
        model = model or str(provider_config.get("model", "") or "").strip()
        if not (api_base and api_key and model):
            logger.warning(
                f"[astrbot_plugin_overwatch_stats] 模型 {provider_config.get('id', '?')} 缺少接口地址/Key/模型名，"
                "AI 锐评暂不启用（可在「高级 → AI 锐评」里手动填自定义接口）"
            )
            return {}
        logger.info(
            f"[astrbot_plugin_overwatch_stats] AI 锐评使用模型 {provider_config.get('id', '?')} / {model}"
        )
        return {
            "analysis_base_url": api_base,
            "analysis_api_key": api_key,
            "analysis_model": model,
        }

    async def backend_config(self) -> dict:
        """生成写入后端用的配置：用 AstrBot 模型凭据覆盖 AI 锐评三元组。"""
        config = dict(self._config)
        credentials = await self._resolve_analysis_credentials()
        if credentials:
            config.update(credentials)
        return config

    # ------------------------------------------------------------------ #
    # 状态查询
    # ------------------------------------------------------------------ #

    async def get_status(self) -> DeployStatus:
        """获取当前部署状态快照。"""
        # 顺手把状态同步到配置页字段：管理员/面板查状态时，页面上的「后端状态」
        # 不会停在上一轮加载的旧值（值没变时不落盘）。
        await self._sync_ui_state(keep_failure=True)
        # 尝试获取最新 commit hash
        commit = self._git_commit
        if self._backend_dir.exists() and (self._backend_dir / ".git").exists():
            try:
                commit = await git_ops.get_commit_hash(self._backend_dir)
                self._git_commit = commit
            except Exception:
                pass

        return DeployStatus(
            state=self._state,
            mode=self.mode,
            backend_dir=str(self._backend_dir) if self._backend_dir.exists() else "",
            venv_dir=str(self._venv_dir) if venv_ops.exists(self._venv_dir) else "",
            backend_port=self.backend_port,
            backend_host=self.backend_host,
            git_commit=commit,
            process_alive=self._runner.is_alive,
            process_pid=self._runner._process.pid if (self._runner._process and self._runner._process.returncode is None) else None,
            last_deploy_time=self._last_deploy_time,
            last_error=self._last_error,
        )

    def get_logs(self, lines: int = 50) -> list[str]:
        """获取最近的后端运行日志（内存缓冲）。"""
        return self._runner.get_recent_logs(lines)

    def get_backend_logs(self, lines: int = 10) -> list[str]:
        """从持久化日志文件中获取最新的 N 行后端日志。

        与 get_logs 不同，此方法读取专用日志文件，
        日志跨后端重启保留，容量上限 300 条。
        """
        return self._runner.get_file_logs(lines)

    @property
    def log_file_path(self) -> Path:
        """持久化日志文件路径。"""
        return self._log_file

    @property
    def extra_log_file_path(self) -> Optional[Path]:
        """配置项 backend_log_extra_file 指定的额外日志文件路径。

        未配置时返回 None；相对路径按后端代码目录解析。
        """
        raw = str(self._config.get("backend_log_extra_file", "") or "").strip()
        if not raw:
            return None
        try:
            path = Path(raw).expanduser()
        except (OSError, ValueError):
            return None
        if not path.is_absolute():
            path = self._backend_dir / path
        return path

    def get_extra_log_lines(self, lines: int = 10) -> list[str]:
        """读取配置项指定日志文件的最后 N 行。

        未配置或文件不可读时返回空列表。
        """
        path = self.extra_log_file_path
        if path is None:
            return []
        return _read_tail_lines(path, lines)

    def _set_state(self, state: str, error: str = ""):
        self._state = state
        if error:
            self._last_error = error
        elif state in (STATE_RUNNING, STATE_IDLE):
            self._last_error = ""

    # ------------------------------------------------------------------ #
    # 全流程部署
    # ------------------------------------------------------------------ #

    async def deploy(self) -> DeployResult:
        """执行完整部署流程：git clone/pull → venv → install → config → start → health check。

        Returns:
            DeployResult
        """
        start_time = time.time()
        async with self._deploy_lock:
            self._set_state(STATE_DEPLOYING)
            logs: list[str] = []

            try:
                # 1. 校验账号配置（缺账号不阻止部署：后端会先用占位账号启动，
                #    查询时再提示去填；这样用户可以先装环境、后补账号）
                ok, msg = config_writer.validate_accounts(self._config)
                if ok:
                    logs.append(f"[1/6] 账号校验: {msg}")
                else:
                    logs.append(f"[1/6] 账号校验: {msg}（先部署，填好账号后 /ow 管理 重启后端 生效）")

                # 2. 检测 git
                git_ok = await git_ops.check_git_available()
                if not git_ok:
                    msg = "未检测到 git 命令，请先安装 git 并确保在 PATH 中可用。"
                    self._set_state(STATE_FAILED, msg)
                    return DeployResult(False, msg, logs, time.time() - start_time)
                logs.append("[2/6] git 可用性检测: 通过")

                # 3. clone 或 pull
                proxy_config = self._get_proxy_config()
                if self._backend_dir.exists() and (self._backend_dir / ".git").exists():
                    logs.append("[3/6] 检测到已有后端代码，执行 git pull 更新...")
                    ok, msg = await git_ops.pull(self._backend_dir, proxy_config=proxy_config)
                    if not ok:
                        # pull 失败尝试强制重置
                        logs.append(f"[3/6] git pull 失败: {msg}，尝试强制重置...")
                        ok, msg = await git_ops.fetch_and_reset(self._backend_dir, proxy_config=proxy_config)
                        if not ok:
                            self._set_state(STATE_FAILED, msg)
                            return DeployResult(False, f"代码更新失败: {msg}", logs, time.time() - start_time)
                    logs.append(f"[3/6] 代码更新: {msg}")
                else:
                    logs.append(f"[3/6] 首次部署，正在克隆仓库: {self.repo_url}")
                    ok, msg = await git_ops.clone(self.repo_url, self._backend_dir, proxy_config=proxy_config)
                    if not ok:
                        self._set_state(STATE_FAILED, msg)
                        return DeployResult(False, msg, logs, time.time() - start_time)
                    logs.append(f"[3/6] 代码克隆: {msg}")

                self._git_commit = await git_ops.get_commit_hash(self._backend_dir)
                logs.append(f"[3/6] 当前 commit: {self._git_commit}")

                # 4. 创建/复用 venv
                logs.append("[4/6] 准备虚拟环境...")
                ok, msg = await venv_ops.create(self._venv_dir)
                if not ok:
                    self._set_state(STATE_FAILED, msg)
                    return DeployResult(False, msg, logs, time.time() - start_time)
                logs.append(f"[4/6] 虚拟环境: {msg}")

                # 5. 安装依赖
                logs.append("[5/6] 安装依赖（可能需要 1-3 分钟，请耐心等待）...")
                index_url = self._get_pypi_index()
                extra_args = self._get_pip_extra_args()
                ok, msg = await venv_ops.install_requirements(
                    self._venv_dir,
                    self._requirements_file,
                    index_url=index_url,
                    extra_args=extra_args,
                )
                if not ok:
                    self._set_state(STATE_FAILED, msg)
                    return DeployResult(False, f"依赖安装失败: {msg}", logs, time.time() - start_time)
                logs.append(f"[5/6] 依赖安装: {msg}")

                # 6. 生成配置并启动
                logs.append("[6/6] 生成配置文件并启动后端...")
                ok, msg = config_writer.write_config(self._backend_dir, await self.backend_config())
                if not ok:
                    self._set_state(STATE_FAILED, msg)
                    return DeployResult(False, msg, logs, time.time() - start_time)
                logs.append(f"[6/6] 配置生成: {msg}")

                # 启动进程
                venv_python = venv_ops.get_venv_python(self._venv_dir)
                ok, msg = await self._runner.start(self._backend_dir, venv_python, self.backend_host, self.backend_port)
                if not ok:
                    self._set_state(STATE_FAILED, msg)
                    return DeployResult(False, msg, logs, time.time() - start_time)
                logs.append(f"[6/6] 进程启动: {msg}")

                # 健康检查
                ok, msg = await self._runner.wait_for_health(self.backend_host, self.backend_port, timeout=40.0)
                # 无论健康检查结果如何，把运行日志带上
                logs.extend(self._runner.get_recent_logs(30))
                if not ok:
                    self._set_state(STATE_FAILED, msg)
                    return DeployResult(False, msg, logs, time.time() - start_time)

                self._last_deploy_time = time.time()
                self._set_state(STATE_RUNNING)
                logs.append(f"[完成] 部署成功，后端服务已就绪: http://{self.backend_host}:{self.backend_port}")
                return DeployResult(True, msg, logs, time.time() - start_time)

            except Exception as e:
                err = f"部署过程中发生未预期异常: {e}"
                logger.exception("[astrbot_plugin_overwatch_stats] deploy 异常")
                self._set_state(STATE_FAILED, err)
                logs.append(f"[异常] {err}")
                return DeployResult(False, err, logs, time.time() - start_time)

    # ------------------------------------------------------------------ #
    # 生命周期管理
    # ------------------------------------------------------------------ #

    async def start(self) -> DeployResult:
        """启动已部署的后端（不重新部署）。"""
        start_time = time.time()
        async with self._deploy_lock:
            if self._runner.is_alive:
                return DeployResult(True, "后端进程已在运行", [], 0.0)

            if not (self._backend_dir / "run.py").exists():
                return DeployResult(False, "后端代码未部署，请先执行 /ow 管理 部署", [], 0.0)

            if not venv_ops.exists(self._venv_dir):
                return DeployResult(False, "虚拟环境未创建，请先执行 /ow 管理 部署", [], 0.0)

            # 确保配置文件是最新的
            ok, msg = config_writer.write_config(self._backend_dir, await self.backend_config())
            if not ok:
                return DeployResult(False, msg, [], time.time() - start_time)

            venv_python = venv_ops.get_venv_python(self._venv_dir)
            ok, msg = await self._runner.start(self._backend_dir, venv_python, self.backend_host, self.backend_port)
            if not ok:
                self._set_state(STATE_FAILED, msg)
                return DeployResult(False, msg, [], time.time() - start_time)

            ok, msg = await self._runner.wait_for_health(self.backend_host, self.backend_port, timeout=40.0)
            logs = self._runner.get_recent_logs(30)
            if not ok:
                self._set_state(STATE_FAILED, msg)
                return DeployResult(False, msg, logs, time.time() - start_time)

            self._set_state(STATE_RUNNING)
            return DeployResult(True, msg, logs, time.time() - start_time)

    async def stop(self) -> DeployResult:
        """停止后端进程。"""
        ok, msg = await self._runner.stop()
        if ok:
            self._set_state(STATE_STOPPED)
        return DeployResult(ok, msg, [], 0.0)

    async def restart(self) -> DeployResult:
        """重启后端：先停止再启动。"""
        await self.stop()
        await asyncio.sleep(1.0)
        return await self.start()

    async def update(self) -> DeployResult:
        """更新后端：git pull + 重新安装依赖 + 重新生成配置 + 重启。"""
        start_time = time.time()
        async with self._deploy_lock:
            logs: list[str] = []

            if not (self._backend_dir / ".git").exists():
                return DeployResult(False, "后端代码未部署，无法更新，请先执行 /ow 管理 部署", logs, time.time() - start_time)

            self._set_state(STATE_DEPLOYING)
            try:
                # 1. 停止运行中的进程
                if self._runner.is_alive:
                    logs.append("[1/5] 停止运行中的后端进程...")
                    await self._runner.stop()
                    logs.append("[1/5] 已停止")

                # 2. git pull
                logs.append("[2/5] 拉取最新代码...")
                proxy_config = self._get_proxy_config()
                ok, msg = await git_ops.pull(self._backend_dir, proxy_config=proxy_config)
                if not ok:
                    logs.append(f"[2/5] git pull 失败: {msg}，尝试强制重置...")
                    ok, msg = await git_ops.fetch_and_reset(self._backend_dir, proxy_config=proxy_config)
                    if not ok:
                        self._set_state(STATE_FAILED, msg)
                        return DeployResult(False, f"代码更新失败: {msg}", logs, time.time() - start_time)
                logs.append(f"[2/5] {msg}")

                self._git_commit = await git_ops.get_commit_hash(self._backend_dir)
                logs.append(f"[2/5] 当前 commit: {self._git_commit}")

                # 3. 重新安装依赖（处理依赖变更）
                logs.append("[3/5] 检查并安装依赖...")
                index_url = self._get_pypi_index()
                extra_args = self._get_pip_extra_args()
                ok, msg = await venv_ops.install_requirements(
                    self._venv_dir,
                    self._requirements_file,
                    index_url=index_url,
                    extra_args=extra_args,
                )
                if not ok:
                    self._set_state(STATE_FAILED, msg)
                    return DeployResult(False, f"依赖安装失败: {msg}", logs, time.time() - start_time)
                logs.append(f"[3/5] {msg}")

                # 4. 重新生成配置
                logs.append("[4/5] 重新生成配置文件...")
                ok, msg = config_writer.write_config(self._backend_dir, await self.backend_config())
                if not ok:
                    self._set_state(STATE_FAILED, msg)
                    return DeployResult(False, msg, logs, time.time() - start_time)
                logs.append(f"[4/5] {msg}")

                # 5. 启动
                logs.append("[5/5] 启动后端...")
                venv_python = venv_ops.get_venv_python(self._venv_dir)
                ok, msg = await self._runner.start(self._backend_dir, venv_python, self.backend_host, self.backend_port)
                if not ok:
                    self._set_state(STATE_FAILED, msg)
                    return DeployResult(False, msg, logs, time.time() - start_time)
                logs.append(f"[5/5] {msg}")

                ok, msg = await self._runner.wait_for_health(self.backend_host, self.backend_port, timeout=40.0)
                logs.extend(self._runner.get_recent_logs(30))
                if not ok:
                    self._set_state(STATE_FAILED, msg)
                    return DeployResult(False, msg, logs, time.time() - start_time)

                self._last_deploy_time = time.time()
                self._set_state(STATE_RUNNING)
                logs.append(f"[完成] 更新成功，commit={self._git_commit}")
                return DeployResult(True, msg, logs, time.time() - start_time)

            except Exception as e:
                err = f"更新过程中发生未预期异常: {e}"
                logger.exception("[astrbot_plugin_overwatch_stats] update 异常")
                self._set_state(STATE_FAILED, err)
                logs.append(f"[异常] {err}")
                return DeployResult(False, err, logs, time.time() - start_time)

    # ------------------------------------------------------------------ #
    # 自动启动 & 清理
    # ------------------------------------------------------------------ #

    async def maybe_auto_start(self) -> None:
        """插件加载时按配置页开关准备后端。

        - 「立即下载并部署后端」被打开：跑一次显式部署（已部署则只启动），
          结束后关掉开关并写回结果（见 ``_handle_install_request``）；
        - 否则按「启动时自动准备后端」：未部署则完整部署，已部署只启动；
        - 上次自动安装失败过就不再自动重试，等用户在配置页点「立即下载」——
          否则每次保存配置（= 热重载插件）都会重跑一遍耗时数分钟的下载。

        仅执行一次；manual 模式什么都不做，由用户自己维护后端。
        """
        if self._auto_started:
            return
        self._auto_started = True

        if not self.is_auto_mode:
            if self._install_requested:
                logger.info(
                    "[astrbot_plugin_overwatch_stats] 当前是 manual 模式，「立即下载并部署后端」不执行（开关已关闭）"
                )
                await self._write_back_config(install_now=False)
            return

        if self._install_requested:
            await self._handle_install_request()
            return

        last_failed = self._ui_state.startswith(UI_STATE_FAILED_PREFIX)
        await self._sync_ui_state(keep_failure=True)
        if not bool(self._config.get("auto_install", True)):
            return
        if last_failed and not self._is_deployed():
            logger.info(
                "[astrbot_plugin_overwatch_stats] 上次自动安装失败，跳过自动重试"
                "（在配置页点「立即下载并部署后端」可重试，详情看 /ow 管理 部署日志）"
            )
            return

        if not self._is_deployed():
            logger.info("[astrbot_plugin_overwatch_stats] 自动安装已开启，开始首次部署后端（耗时数分钟）...")
            if not config_writer.has_valid_accounts(self._config):
                logger.warning(
                    "[astrbot_plugin_overwatch_stats] 大神账号还没填，后端会先用占位账号启动；"
                    "填好账号后执行 /ow 管理 重启后端 才会真正生效"
                )
            try:
                result = await self.deploy()
            except Exception as e:
                logger.warning(f"[astrbot_plugin_overwatch_stats] 自动安装异常: {e}（可手动执行 /ow 管理 部署）")
                await self._sync_ui_state(keep_failure=True)
                return
            if result.success:
                logger.info(f"[astrbot_plugin_overwatch_stats] 自动安装成功: {result.message}")
            else:
                logger.warning(
                    f"[astrbot_plugin_overwatch_stats] 自动安装失败: {result.message}"
                    "（可在配置页点「立即下载并部署后端」重试，详情看 /ow 管理 部署日志）"
                )
            await self._sync_ui_state(keep_failure=True)
            return

        logger.info("[astrbot_plugin_overwatch_stats] 自动安装已开启，后端已就绪，自动启动...")
        try:
            result = await self.start()
        except Exception as e:
            logger.warning(f"[astrbot_plugin_overwatch_stats] 自动启动异常: {e}（可手动执行 /ow 管理 部署）")
            await self._sync_ui_state(keep_failure=True)
            return
        if result.success:
            logger.info(f"[astrbot_plugin_overwatch_stats] 自动启动成功: {result.message}")
        else:
            logger.warning(f"[astrbot_plugin_overwatch_stats] 自动启动失败: {result.message}（可手动执行 /ow 管理 部署）")
        await self._sync_ui_state(keep_failure=True)

    async def _handle_install_request(self) -> None:
        """执行配置页「立即下载并部署后端」开关（一次性按钮语义）。

        保存配置会热重载插件，配置页又没有按钮，所以把这个开关当按钮用：读到
        True 就跑一次——已就绪只关开关，已部署只启动，否则完整部署。没填大神账号
        也照跑（后端用占位账号起来，查询侧再提示补账号）。跑完无论成败都写回 False
        与结果，失败原因压成一行写进「后端状态」，用户不用去翻日志。
        """
        try:
            if self.is_backend_ready:
                logger.info("[astrbot_plugin_overwatch_stats] 立即部署：后端已在运行，只关闭开关")
                await self._write_back_config(
                    install_now=False,
                    state=self._ui_state_for_runtime(keep_failure=True),
                )
                return

            await self._write_back_config(state=UI_STATE_DEPLOYING)
            if self._is_deployed():
                logger.info("[astrbot_plugin_overwatch_stats] 立即部署：代码与虚拟环境已就绪，只启动后端")
                result = await self.start()
            else:
                if not config_writer.has_valid_accounts(self._config):
                    logger.warning(
                        "[astrbot_plugin_overwatch_stats] 大神账号还没填，后端会先用占位账号启动；"
                        "填好账号后执行 /ow 管理 重启后端 才会真正生效"
                    )
                logger.info("[astrbot_plugin_overwatch_stats] 立即部署：开始克隆代码并安装依赖（耗时数分钟）...")
                result = await self.deploy()

            if result.success:
                logger.info(f"[astrbot_plugin_overwatch_stats] 立即部署完成：{result.message}")
                await self._write_back_config(
                    install_now=False,
                    state=self._ui_state_for_runtime(keep_failure=True),
                )
            else:
                logger.warning(f"[astrbot_plugin_overwatch_stats] 立即部署失败：{result.message}")
                await self._write_back_config(
                    install_now=False,
                    state=UI_STATE_FAILED_PREFIX + _clip_reason(result.message),
                )
        except asyncio.CancelledError:
            # 部署途中又被保存配置触发了热重载：当前实例正在被终止，这里不 await
            # 回写；开关保持 True，下次加载接着装（已 clone 的部分 deploy 会复用）。
            raise
        except Exception as e:
            logger.warning(f"[astrbot_plugin_overwatch_stats] 立即部署异常：{e}")
            await self._write_back_config(
                install_now=False,
                state=UI_STATE_FAILED_PREFIX + _clip_reason(str(e)),
            )

    async def cleanup(self):
        """插件卸载/停用时调用，停止后端进程。"""
        try:
            await self._runner.cleanup()
        except Exception as e:
            logger.warning(f"[astrbot_plugin_overwatch_stats] cleanup 异常: {e}")

    # ------------------------------------------------------------------ #
    # 后端卸载（独立于插件卸载，实现安全隔离）
    # ------------------------------------------------------------------ #

    def get_uninstaller(self) -> uninstaller.BackendUninstaller:
        """获取后端卸载器实例。"""
        return uninstaller.BackendUninstaller(
            backend_dir=self._backend_dir,
            venv_dir=self._venv_dir,
            process_runner=self._runner,
        )

    async def uninstall_backend(
        self,
        delete_code: bool = True,
        delete_venv: bool = True,
        force: bool = False,
    ) -> uninstaller.UninstallResult:
        """卸载后端资源（代码 + venv），与插件卸载逻辑隔离。

        严格按照「停止进程 → 删除文件」顺序，确保数据库安全。
        卸载后重置内部状态。

        Args:
            delete_code: 是否删除后端代码目录（含数据库）
            delete_venv: 是否删除虚拟环境
            force: 是否强制卸载（进程停止失败时仍继续删除文件）
        """
        uni = self.get_uninstaller()
        result = await uni.uninstall(
            delete_code=delete_code,
            delete_venv=delete_venv,
            force=force,
        )

        # 卸载后重置状态
        if result.success or force:
            self._set_state(STATE_IDLE)
            self._git_commit = "unknown"
            self._last_deploy_time = 0.0
            self._auto_started = False
            # 清空日志缓冲
            self._runner.clear_logs()

        return result

    def get_uninstall_preview(self) -> dict:
        """获取卸载预览信息（不实际执行删除）。"""
        return self.get_uninstaller().preview()
