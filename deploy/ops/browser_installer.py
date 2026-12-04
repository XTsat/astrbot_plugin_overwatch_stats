"""扫码登录用的本地浏览器：检测、安装与状态。

**为什么需要这一层**：`/ow 扫码` 出码与轮询是纯 HTTP，不需要浏览器；但要在
**服务端**把 token 也换出来，就必须跑一段大神页面里的签名逻辑——那需要真的
浏览器。所以这里提供一个「按需安装」的 Chromium：默认不装，用户发指令才装，
不装也完全不影响现有功能。

**先找现成的，再谈下载**：容器里往往已经有别的插件（例如 t2i）装好一套
Chromium，或者系统缓存（`~/.cache/ms-playwright`）里放着一份。这里会按
**当前进程里 playwright 认的版本号**去这些目录里找：命中就直接复用，不再下
700 MB；找不到、或版本对不上，才走安装流程。版本号必须对上——playwright 只认
自己那版 Chromium，差一个 revision 就当作没装。

**装到哪儿**：插件自己的数据目录（`plugin_data/<插件名>/ms-playwright/`），
通过 `PLAYWRIGHT_BROWSERS_PATH` 指过去。不写 `~/.cache`——那在容器/无 HOME
的部署里经常没权限（实测容器里 `~/.cache` 会 EACCES）。

**运行时怎么用**：不改进程级的 `PLAYWRIGHT_BROWSERS_PATH`——同一个 Python 进程
里还跑着别的插件，改了会把它们也带偏。启动时直接把找到的 Chromium 可执行文件
交给 `executable_path`，各用各的，互不干扰。

**为什么用独立 venv**：宿主环境里已经有 playwright 时直接用它，不再建 venv；
只有宿主没有才建一个专用 venv（`playwright` 是纯 Python 包，约 52 MB），
避免污染 AstrBot 的解释器，卸载也不留垃圾。

**体积**：Chromium + headless shell + ffmpeg 实测约 700 MB，`playwright`
包约 52 MB。这是「扫码自动拿 token」的全部代价，所以做成显式安装而不是默认。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from astrbot.api import logger

from . import venv_ops

# 安装阶段的进度文案：安装要几分钟，用户在群里等着，得让他知道走到哪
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

# playwright 的浏览器目录名形如 chromium-1255 / chromium_headless_shell-1255；
# 数字是 revision，playwright 只认自己那版，所以复用时必须比对。
_CHROMIUM_DIR_RE = re.compile(r"^chromium(_headless_shell)?-(\d+)$")

# 各版本/各平台的目录布局不一样，按常见几种找可执行文件
_FULL_CHROME_LAYOUTS: tuple[tuple[str, ...], ...] = (
    ("chrome-linux64", "chrome"),
    ("chrome-linux", "chrome"),
    ("chrome-win", "chrome.exe"),
    ("chrome-mac", "Chromium.app", "Contents", "MacOS", "Chromium"),
)
_HEADLESS_SHELL_LAYOUTS: tuple[tuple[str, ...], ...] = (
    ("chrome-linux64", "headless_shell"),
    ("chrome-linux", "headless_shell"),
    ("chrome-win", "headless_shell.exe"),
)


def _creationflags() -> int:
    return 0x08000000 if sys.platform == "win32" else 0


def _browser_of(browser_dir: Path) -> Path | None:
    """在一个 `chromium-<rev>` 目录里找可执行文件。"""
    layouts = _HEADLESS_SHELL_LAYOUTS if "headless_shell" in browser_dir.name else _FULL_CHROME_LAYOUTS
    for layout in layouts:
        candidate = browser_dir.joinpath(*layout)
        if candidate.is_file():
            return candidate
    return None


@dataclass(frozen=True)
class BrowserChoice:
    """一次浏览器定位的结果：可执行文件 + 来源 + 版本是否对得上。"""

    executable: Path
    source: str
    revision: int
    expected: int | None

    @property
    def exact(self) -> bool:
        """revision 是否和 playwright 要的一致（读不到 playwright 版本时按可用处理）。"""
        return self.expected is None or self.revision == self.expected


def _read_chromium_revision(package_dir: Path) -> int | None:
    """读 playwright 包自带的 browsers.json，得到它认的 Chromium revision。"""
    manifest = package_dir / "driver" / "package" / "browsers.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    browsers = data.get("browsers")
    if not isinstance(browsers, list):
        return None
    for item in browsers:
        if not isinstance(item, dict) or item.get("name") != "chromium":
            continue
        try:
            return int(item.get("revision", ""))
        except (TypeError, ValueError):
            return None
    return None


class BrowserInstaller:
    """扫码用的 Chromium 的检测与安装（一次只跑一个安装任务）。"""

    def __init__(self, data_dir: str | Path):
        self._data_dir = Path(data_dir)
        self._plugin_data_root = self._data_dir.parent
        self._venv_dir = self._data_dir / "browser_venv"
        self._browsers_dir = self._data_dir / "ms-playwright"
        self._lock = asyncio.Lock()
        # 最近一次安装的进度，供「安装浏览器」指令轮询展示
        self._stage = STAGE_CHECKING
        self._stage_message = ""
        self._last_error = ""
        # 上一次定位的 (来源, revision)：来源/版本没变就不重复写日志
        self._last_choice_key: tuple[str, int] | None = None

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

    def venv_site_packages(self) -> Path | None:
        """专用 venv 的 site-packages（没建 venv 时返回 None）。"""
        if not self._venv_dir.is_dir():
            return None
        matches = sorted(self._venv_dir.glob("lib/python*/site-packages"))
        if matches:
            return matches[-1]
        windows = self._venv_dir / "Lib" / "site-packages"
        return windows if windows.is_dir() else None

    def playwright_package_dir(self) -> Path | None:
        """当前进程能 import 到的 playwright 包目录（宿主优先，venv 兜底）。

        运行期是在插件进程里 `import playwright`，所以这里必须和运行期一致：
        先看宿主解释器，宿主没有才看专用 venv（`browser_login` 会兜底把 venv 的
        site-packages 加进 `sys.path`）。
        """
        try:
            spec = importlib.util.find_spec("playwright")
        except (ImportError, ValueError):
            spec = None
        if spec is not None and spec.submodule_search_locations:
            return Path(next(iter(spec.submodule_search_locations)))
        site = self.venv_site_packages()
        if site is not None:
            candidate = site / "playwright"
            if candidate.is_dir():
                return candidate
        return None

    def expected_chromium_revision(self) -> int | None:
        """playwright 认的 Chromium revision（读不到时返回 None）。"""
        package = self.playwright_package_dir()
        if package is None:
            return None
        return _read_chromium_revision(package)

    def has_playwright(self) -> bool:
        """playwright 包是否可用（宿主或专用 venv，只看文件，不 import）。"""
        return self.playwright_package_dir() is not None

    def _iter_chromium(self, root: Path) -> list[tuple[int, Path]]:
        """列出一个浏览器根目录下的 (revision, 可执行文件)。"""
        if not root.is_dir():
            return []
        try:
            children = sorted(root.iterdir())
        except OSError:
            return []
        found: list[tuple[int, Path]] = []
        for child in children:
            match = _CHROMIUM_DIR_RE.match(child.name)
            if match is None or not child.is_dir():
                continue
            binary = _browser_of(child)
            if binary is not None:
                found.append((int(match.group(2)), binary))
        return found

    def has_chromium(self) -> bool:
        """插件自己的数据目录里有没有 Chromium（任意版本）。"""
        return bool(self._iter_chromium(self._browsers_dir))

    def _search_roots(self) -> list[tuple[Path, str]]:
        """除插件自己的目录外，还去哪儿找现成的浏览器（按优先级）。"""
        roots: list[tuple[Path, str]] = []
        env_dir = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
        # "0" 是 playwright 的「跟包走」哨兵值，不是目录
        if env_dir and env_dir != "0":
            roots.append((Path(env_dir), "环境变量 PLAYWRIGHT_BROWSERS_PATH"))
        roots.extend(self._sibling_roots())
        try:
            home = Path.home()
        except RuntimeError:  # 容器里没有 HOME 时 Path.home() 会抛
            home = None
        if home is not None:
            roots.append((home / ".cache" / "ms-playwright", "Playwright 默认缓存"))
        return roots

    def _sibling_roots(self) -> list[tuple[Path, str]]:
        """同一 AstrBot 里别的插件装的浏览器（t2i 这类插件会装在 plugin_data 下）。"""
        roots: list[tuple[Path, str]] = []
        try:
            children = sorted(p for p in self._plugin_data_root.iterdir() if p.is_dir())
        except OSError:
            return roots
        for child in children:
            if child == self._data_dir:
                continue
            for parts in (("browsers",), ("ms-playwright",), (".cache", "ms-playwright")):
                candidate = child.joinpath(*parts)
                if candidate.is_dir():
                    roots.append((candidate, child.name))
        return roots

    def resolve(self) -> BrowserChoice | None:
        """定位本次扫码要用的 Chromium（没有可用的返回 None）。

        优先级：版本一致的（自己的 → 别人的）> 版本不一致的（自己的 → 别人的）。
        playwright 只认自己那版浏览器，所以版本不一致时不强行拦截——先拿它试，
        真起不来再让用户装一套匹配的。
        """
        expected = self.expected_chromium_revision()
        own = self._iter_chromium(self._browsers_dir)
        external: list[tuple[str, int, Path]] = []
        for root, label in self._search_roots():
            for revision, binary in self._iter_chromium(root):
                external.append((f"{label} 的浏览器", revision, binary))

        for revision, binary in own:
            if expected is None or revision == expected:
                return self._remember(BrowserChoice(binary, "插件自己的浏览器目录", revision, expected))
        for source, revision, binary in external:
            if expected is None or revision == expected:
                return self._remember(BrowserChoice(binary, source, revision, expected))

        # 没有版本一致的：拿现成的试一把（失败由上层引导重新安装）
        for revision, binary in own:
            return self._remember(BrowserChoice(binary, "插件自己的浏览器目录", revision, expected))
        for source, revision, binary in external:
            return self._remember(BrowserChoice(binary, source, revision, expected))
        return None

    def _remember(self, choice: BrowserChoice) -> BrowserChoice:
        """记下这次的选择；来源/版本没变就不重复写日志。"""
        key = (choice.source, choice.revision)
        if key != self._last_choice_key:
            self._last_choice_key = key
            if not choice.exact:
                logger.warning(
                    f"[astrbot_plugin_overwatch_stats] 浏览器版本不一致，先拿现成的试："
                    f"{choice.executable}（rev {choice.revision}，playwright 要 {choice.expected}）"
                )
            elif choice.source != "插件自己的浏览器目录":
                logger.info(
                    f"[astrbot_plugin_overwatch_stats] 复用已有 Chromium：{choice.executable}"
                )
        return choice

    def _own_choice(self) -> BrowserChoice | None:
        """插件自己目录里版本对得上的那一套（没有时 None）。"""
        expected = self.expected_chromium_revision()
        for revision, binary in self._iter_chromium(self._browsers_dir):
            if expected is None or revision == expected:
                return BrowserChoice(binary, "插件自己的浏览器目录", revision, expected)
        return None

    def chromium_executable(self) -> Path | None:
        """本次扫码要启动的 Chromium 可执行文件（没有可用浏览器时 None）。"""
        choice = self.resolve()
        return choice.executable if choice is not None else None

    @property
    def is_ready(self) -> bool:
        """能不能试着扫码：playwright 可用 + 找得到浏览器（版本不一致也算）。"""
        return self.has_playwright() and self.chromium_executable() is not None

    @property
    def own_ready(self) -> bool:
        """插件自己的浏览器是否已装好且版本匹配（决定「安装」要不要干活）。"""
        return self.has_playwright() and self._own_choice() is not None

    def status_text(self) -> str:
        """给用户看的一行状态。"""
        choice = self.resolve()
        if choice is not None:
            if not self.has_playwright():
                return f"⚠️ 有浏览器（{choice.source}）但缺 playwright 包（发「ow 安装浏览器」可修复）"
            if choice.exact:
                return f"✅ 已就绪（{choice.source}，扫码可以自动换 token）"
            return (
                f"⚠️ 先拿 {choice.source}试（rev {choice.revision}，"
                f"playwright 要 {choice.expected}）；起不来就发「ow 安装浏览器」装一套匹配的"
            )
        if not self.has_playwright():
            return "❌ 未安装（也没有可复用的浏览器）"
        return "⚠️ 缺 Chromium（发「ow 安装浏览器」可修复）"

    def browser_env(self) -> dict[str, str]:
        """装浏览器时要带的环境变量：只作用于安装子进程，不改进程本身。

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

    async def _ensure_playwright(
        self,
        *,
        index_url: str | None = None,
        extra_args: str | None = None,
    ) -> tuple[Path, str]:
        """返回跑 playwright 用的解释器，并保证它能 import playwright。

        宿主已经有 playwright 就直接用宿主（运行期也是在宿主里 import 的），
        不再建 venv；只有宿主没有时才建专用 venv 并装包。这样「下载的版本」
        和「运行期认的版本」永远是同一个，不会出现装完仍对不上的死循环。
        """
        package = self.playwright_package_dir()
        if package is not None:
            site = self.venv_site_packages()
            if site is not None and package == site / "playwright":
                return self._venv_python(), ""
            return Path(sys.executable), ""

        self._set_stage(STAGE_CHECKING, "准备运行环境…")
        ok, msg = await venv_ops.create(self._venv_dir)
        if not ok:
            return Path(), f"创建环境失败：{msg}"

        self._set_stage(STAGE_PIP, f"安装 playwright（{PLAYWRIGHT_PKG_HINT}）…")
        python = self._venv_python()
        cmd = [str(python), "-m", "pip", "install", "--upgrade", "playwright"]
        cmd.extend(["-i", index_url or _DEFAULT_PYPI_INDEX])
        if extra_args:
            cmd.extend(extra_args.split())
        rc, out, err = await self._run(cmd, timeout=900.0)
        if rc != 0:
            tail = (err or out)[-500:] or f"退出码 {rc}"
            return Path(), f"安装 playwright 失败：{tail}"
        if not self.has_playwright():
            return Path(), "playwright 装完了但没找到包目录，请查看插件日志"
        return python, ""

    async def install(
        self,
        *,
        index_url: str | None = None,
        extra_args: str | None = None,
    ) -> tuple[bool, str]:
        """完整安装流程：确保 playwright → 下载 Chromium。

        只认「插件自己的浏览器」。复用别人的浏览器不算数——那套可能版本不对、
        随时会被删，不能因为它拦着真正的下载。已经装好自己的就直接返回成功；
        中途失败会把阶段与原因记下来，下次重发指令可以续着装。
        """
        async with self._lock:
            if self.own_ready:
                message = "插件自己的浏览器已就绪，无需重装"
                self._set_stage(STAGE_DONE, message)
                return True, message

            self._last_error = ""
            self._data_dir.mkdir(parents=True, exist_ok=True)
            self._browsers_dir.mkdir(parents=True, exist_ok=True)

            python, error = await self._ensure_playwright(
                index_url=index_url,
                extra_args=extra_args,
            )
            if error:
                return self._fail(error)

            # Chromium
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
            if self._own_choice() is None:
                return self._fail("Chromium 下载完成，但和当前 playwright 的版本对不上")

            self._set_stage(STAGE_DONE, "浏览器已就绪")
            return True, "浏览器安装完成，现在扫码可以直接换 token 了"

    def _fail(self, message: str) -> tuple[bool, str]:
        self._last_error = message
        self._set_stage(STAGE_FAILED, message)
        logger.warning(f"[astrbot_plugin_overwatch_stats] {message}")
        return False, message