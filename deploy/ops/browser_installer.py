"""扫码登录用的本地浏览器：检测、安装与状态。

**为什么需要这一层**：`/ow 扫码` 出码与轮询是纯 HTTP，不需要浏览器；但要在
**服务端**把 token 也换出来，就必须跑一段大神页面里的签名逻辑——那需要真的
浏览器。所以这里提供一个「按需安装」的 Chromium：默认不装，用户发指令才装，
不装也完全不影响现有功能。

**装到哪儿**：插件自己的数据目录（`plugin_data/<插件名>/ms-playwright/`），
通过 `PLAYWRIGHT_BROWSERS_PATH` 指过去。不写 `~/.cache`——那在容器/无 HOME
的部署里经常没权限（实测容器里 `~/.cache` 会 EACCES）。

**为什么用独立 venv**：`playwright` 是纯 Python 包（约 52 MB），装进宿主
环境会污染 AstrBot 的解释器，且卸载不干净。这里复用后端那套 venv 手法，
单独建一个，插件退出时不需要它也能正常跑。

**体积**：Chromium + headless shell + ffmpeg 实测约 700 MB，`playwright`
包约 52 MB。这是「扫码自动拿 token」的全部代价，所以做成显式安装而不是默认。
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from astrbot.api import logger

from . import venv_ops

# 安装阶段的进度文案：安装要几分钟，用户在群里等着，得让他知道走到哪了
STAGE_CHECKING = "checking"
STAGE_PIP = "pip"
STAGE_BROWSER = "browser"
STAGE_DONE = "done"
STAGE_FAILED = "failed"

# 浏览器下载体积（实测值），用于提示用户要等多久
BROWSER_SIZE_HINT = "约 700 MB"
PLAYWRIGHT_PKG_HINT = "约 52 MB"

# 官方 CDN 在国内实测只有 ~90 KB/s（131 MB 要下二十多分钟），npmmirror 镜像实测
# 8.5 MB/s，差 90 倍。所以默认走镜像，失败再回落官方（playwright 自己会回落）。
# 可用环境变量 PLAYWRIGHT_DOWNLOAD_HOST 覆盖，给有自建源的部署留口子。
_DEFAULT_MIRROR = "https://registry.npmmirror.com/-/binary/playwright"

# pip 源与这边后端子系统的口径保持一致（阿里云），避免两套安装走不同源
_DEFAULT_PYPI_INDEX = "https://mirrors.aliyun.com/pypi/simple/"


def _creationflags() -> int:
    return 0x08000000 if sys.platform == "win32" else 0


class BrowserInstaller:
    """扫码用的 Chromium 的检测与安装（一次只跑一个安装任务）。"""

    def __init__(self, data_dir: str | Path):
        self._data_dir = Path(data_dir)
        self._venv_dir = self._data_dir / "browser_venv"
        self._browsers_dir = self._data_dir / "ms-playwright"
        self._lock = asyncio.Lock()
        # 最近一次安装的进度，供「安装浏览器」指令轮询展示
        self._stage = STAGE_CHECKING
        self._stage_message = ""
        self._last_error = ""

    # ── 状态查询（不发网络请求，纯本地判断）───────────────────

    @property
    def venv_dir(self) -> Path:
        return self._venv_dir

    @property
    def browsers_dir(self) -> Path:
        return self._browsers_dir

    @property
    def stage(self) -> str:
        return self._stage

    @property
    def stage_message(self) -> str:
        return self._stage_message

    @property
    def last_error(self) -> str:
        return self._last_error

    def _venv_python(self) -> Path:
        return venv_ops.get_venv_python(self._venv_dir)

    def has_playwright(self) -> bool:
        """playwright 包是否已装进专用 venv（只看文件，不 import）。"""
        python = self._venv_python()
        if not python.exists():
            return False
        # 用目录存在性判断，避免为了探测去跑子进程（慢且可能有副作用）
        for candidate in python.parent.parent.glob("lib/python*/site-packages/playwright"):
            return True
        if sys.platform == "win32":
            return (python.parent / "Lib" / "site-packages" / "playwright").exists()
        return False

    def has_chromium(self) -> bool:
        """Chromium 是否已下载到插件数据目录。"""
        if not self._browsers_dir.exists():
            return False
        # playwright 的目录名形如 chromium-1255 / chromium_headless_shell-1255
        return any(
            child.is_dir() and child.name.startswith("chromium")
            for child in self._browsers_dir.iterdir()
        )

    @property
    def is_ready(self) -> bool:
        """装完且能用的最小判据：包在、浏览器也在。"""
        return self.has_playwright() and self.has_chromium()

    def status_text(self) -> str:
        """给用户看的一行状态。"""
        if self.is_ready:
            return "✅ 已安装（扫码可以自动换 token）"
        if not self.has_playwright() and not self.has_chromium():
            return "❌ 未安装"
        if not self.has_playwright():
            return "⚠️ 缺 playwright 包（重发「ow 安装浏览器」可修复）"
        return "⚠️ 缺 Chromium（重发「ow 安装浏览器」可修复）"

    def browser_env(self) -> dict[str, str]:
        """跑 playwright 时要带的环境变量：浏览器目录 + 下载镜像。

        `PLAYWRIGHT_BROWSERS_PATH` 指到插件数据目录（`~/.cache` 在容器里常无权限）；
        `PLAYWRIGHT_DOWNLOAD_HOST` 默认用国内镜像——官方 CDN 实测约 90 KB/s，
        131 MB 的 Chromium 要下二十多分钟，镜像 8.5 MB/s。已设置过就不覆盖，
        方便有自建源的部署自己指定。
        """
        env = dict(os.environ)
        env["PLAYWRIGHT_BROWSERS_PATH"] = str(self._browsers_dir)
        env.setdefault("PLAYWRIGHT_DOWNLOAD_HOST", _DEFAULT_MIRROR)
        return env

    # ── 安装 ─────────────────────────────────────────────────

    async def _run(
        self,
        cmd: list[str],
        *,
        timeout: float,
        env: dict[str, str] | None = None,
    ) -> tuple[int, str, str]:
        """跑一条安装命令，返回 (returncode, stdout, stderr)。"""
        logger.debug(f"[astrbot_plugin_overwatch_stats] 浏览器安装 exec: {' '.join(cmd)}")
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                creationflags=_creationflags(),
            )
        except FileNotFoundError:
            return 127, "", f"命令不存在: {cmd[0]}"
        except Exception as exc:
            return 1, "", str(exc)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except Exception:
                pass
            return 124, "", f"超时（{int(timeout)}s）"
        return (
            proc.returncode if proc.returncode is not None else 1,
            out.decode("utf-8", errors="replace").strip(),
            err.decode("utf-8", errors="replace").strip(),
        )

    def _set_stage(self, stage: str, message: str) -> None:
        self._stage = stage
        self._stage_message = message
        logger.info(f"[astrbot_plugin_overwatch_stats] 浏览器安装：{message}")

    async def install(
        self,
        *,
        index_url: str | None = None,
        extra_args: str | None = None,
    ) -> tuple[bool, str]:
        """完整安装流程：建 venv → 装 playwright → 下载 Chromium。

        已就绪时直接返回成功（幂等）；中途失败会把阶段与原因记下来，
        下次重发指令可以续着装（venv 与已下载的浏览器都会复用）。
        """
        async with self._lock:
            if self.is_ready:
                self._set_stage(STAGE_DONE, "浏览器已就绪，无需重装")
                return True, "浏览器已就绪，无需重装"

            self._last_error = ""
            self._data_dir.mkdir(parents=True, exist_ok=True)
            self._browsers_dir.mkdir(parents=True, exist_ok=True)

            # 1) venv
            self._set_stage(STAGE_CHECKING, "准备运行环境…")
            ok, msg = await venv_ops.create(self._venv_dir)
            if not ok:
                return self._fail(f"创建环境失败：{msg}")

            # 2) playwright 包
            self._set_stage(STAGE_PIP, f"安装 playwright（{PLAYWRIGHT_PKG_HINT}）…")
            python = self._venv_python()
            cmd = [str(python), "-m", "pip", "install", "--upgrade", "playwright"]
            cmd.extend(["-i", index_url or _DEFAULT_PYPI_INDEX])
            if extra_args:
                cmd.extend(extra_args.split())
            rc, out, err = await self._run(cmd, timeout=900.0)
            if rc != 0:
                tail = (err or out)[-500:] or f"退出码 {rc}"
                return self._fail(f"安装 playwright 失败：{tail}")
            if not self.has_playwright():
                return self._fail("playwright 装完了但没找到包目录，请查看插件日志")

            # 3) Chromium
            self._set_stage(STAGE_BROWSER, f"下载 Chromium（{BROWSER_SIZE_HINT}，需要几分钟）…")
            env = self.browser_env()
            rc, out, err = await self._run(
                [str(python), "-m", "playwright", "install", "chromium"],
                timeout=1800.0,
                env=env,
            )
            if rc != 0:
                tail = (err or out)[-500:] or f"退出码 {rc}"
                return self._fail(f"下载 Chromium 失败：{tail}")
            if not self.has_chromium():
                return self._fail("Chromium 下载完成但没找到浏览器目录，请查看插件日志")

            self._set_stage(STAGE_DONE, "浏览器已就绪")
            return True, "浏览器安装完成，现在扫码可以直接换 token 了"

    def _fail(self, message: str) -> tuple[bool, str]:
        self._last_error = message
        self._set_stage(STAGE_FAILED, message)
        logger.warning(f"[astrbot_plugin_overwatch_stats] {message}")
        return False, message
