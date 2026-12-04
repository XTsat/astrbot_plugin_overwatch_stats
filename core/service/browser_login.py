"""服务端浏览器扫码：在插件自己的无头 Chromium 里完成「扫码 → 登录 → 换 token」。

流程：起无头 Chromium → 打开 ds.163.com → 点登录抓二维码 → 后台轮询扫码状态 →
用户确认后按站点自己的顺序换登录态（authstatus → qrcodeauth → qrcodeSetCookie）→
网页登录初始化（`inf.ds.163.com/v1/web/base/login`）→ 读取战网账号 → 换 token。

**扫码接口必须走页面 JSONP**：`q.reg.163.com` 没有 CORS 放行，页面里 `fetch` 只会
得到 "Failed to fetch"；而 `context.request` 又**不会**把 Set-Cookie 写回浏览器
（实测两边 cookie 不互通），登录 cookie 会丢在请求上下文里。所以这几个接口用
`<script>` 标签的 JSONP 调——既绕过同源策略，Set-Cookie 也落进浏览器。

**role_id / token 用 `inf.ds.163.com` 的网页接口**（参考 astrbot_plugin_owstats777
的成熟做法）：确认后先 `web/base/login` 初始化登录态，再 `getRoleBindingListByAppKey`
读账号、`getReportToken` 换 token。签名是 `sha1(body + csrf)`，直接 `hashlib` 算，
不需要页面里的 WASM。

**必须伪装自动化标志**：大神页面的签名 WASM 有反自动化分支，`navigator.webdriver`
为 true 时 `gen_sign` 直接返回固定值（与 body/csrf 无关），token 永远换不出来。
所以启动时要抹掉 `navigator.webdriver`、并把 UA 里的 `Headless` 换成普通桌面 Chrome。

**登录态怎么留住**：用 `launch_persistent_context` 把 profile 落在插件数据目录，
登录 cookie 与设备指纹都留着。用户第一次扫码后，后续再扫码不用重新登录。

**浏览器从哪来**：不写进程级 `PLAYWRIGHT_BROWSERS_PATH`——同一进程里还有别的插件
在跑 playwright，改了会一起带偏。安装器会把找到的 Chromium 可执行文件交过来，
这里直接以 `executable_path` 启动；没有现成浏览器时才按 playwright 默认路径找。

依赖缺失（没装浏览器）时抛 `BrowserUnavailable`，由上层提示去装；本模块不自动
下载——装浏览器是用户显式发指令才做的事。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from astrbot.api import logger

if TYPE_CHECKING:  # 只为类型标注，运行期不 import（没装 playwright 时也能加载本模块）
    from collections.abc import Callable

    from playwright.async_api import BrowserContext, Page, PlaywrightContextManager

DS_HOME = "https://ds.163.com/"
# 网页接口根域名（role_id / token 都在这上面）
INFO_API = "https://inf.ds.163.com"
# 与站点自己的前端保持一致：守望先锋战报接口的 appKey 是 bn
REPORT_APP_KEY = "bn"

# 伪装成普通桌面 Chrome：UA 里的 `Headless` 是最好认的破绽
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
# 抹掉自动化标志。webdriver 必须变成 undefined/null，不能留 true——
# 签名 WASM 看到 true 会直接返回固定值，token 永远拿不到。
_STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['zh-CN', 'zh']});
Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
window.chrome = window.chrome || {runtime: {}};
"""

# 打开登录面板并等二维码 img 出现
_GRAB_QR_JS = """async () => {
  const find = () => Array.from(document.querySelectorAll('img'))
    .map(e => e.src).find(s => s && s.includes('getGeneralUrlQrcode'));
  for (let i = 0; i < 40; i++) {
    const u = find();
    if (u) return u;
    await new Promise(r => setTimeout(r, 250));
  }
  return '';
}"""

# 扫码接口（q.reg.163.com）：用 <script> JSONP 调，绕开 CORS 且让 cookie 落进浏览器。
_QR_STATUS_URL = (
    "https://q.reg.163.com/qrcode/qrcodeauthstatus?product=godlike_web&uuid={uuid}"
)
_QR_AUTH_URL = (
    "https://q.reg.163.com/qrcode/qrcodeauth?product=godlike_web&uuid={uuid}&newQrCode=1"
)
_QR_COOKIE_URL = (
    "https://q.reg.163.com/qrcode/qrcodeSetCookie?product=godlike_web&uuid={uuid}"
    "&url=https://ds.163.com&url2=https://ds.163.com"
)

# 网页接口：初始化登录态 / 校验 / 战网账号列表 / 换 token
_WEB_LOGIN_URL = INFO_API + "/v1/web/base/login?csv={version}"
_USER_INFO_URL = INFO_API + "/v1/web/base/mine/userInfo"
_ROLE_LIST_URL = INFO_API + "/v1/web/role-web/list/getRoleBindingListByAppKey"
_TOKEN_URL = INFO_API + "/v1/web/game/report/getReportToken"

# 页面内 JSONP 加载器（回调名由 Python 传进来，避免并发会话撞车）
_JSONP_JS = """async ({url, cb}) => await new Promise((resolve, reject) => {
  const script = document.createElement('script');
  const finish = (ok, value) => {
    clearTimeout(timer);
    try { delete window[cb]; } catch (e) {}
    script.remove();
    if (ok) resolve(value); else reject(new Error(String(value)));
  };
  const timer = setTimeout(() => finish(false, 'timeout'), 15000);
  window[cb] = (data) => finish(true, data);
  script.onerror = () => finish(false, 'script error');
  script.src = url + '&callback=' + cb;
  document.head.appendChild(script);
})"""

# 页面内 fetch（ds.163.com → inf.ds.163.com 有 CORS 放行；自动带上浏览器 cookie）
_FETCH_JS = """async ({url, method, body, headers}) => {
  const init = {method: method || 'GET', credentials: 'include'};
  if (headers) init.headers = headers;
  if (body !== null && body !== undefined) init.body = body;
  const resp = await fetch(url, init);
  const text = await resp.text();
  return {status: resp.status, text: text.slice(0, 4000)};
}"""

_DEVICE_ID_JS = (
    "() => localStorage.getItem('ns-client-id') "
    "|| localStorage.getItem('ds-website-uuid') || ''"
)
_SIGNER_VERSION_JS = (
    "async () => { try { return String((await window.sig.default()).get_version()); }"
    " catch (e) { return '1'; } }"
)


class BrowserUnavailable(Exception):
    """没装浏览器（playwright 或 Chromium 缺失）。文案可直接回给用户。"""


class BrowserLoginFailed(Exception):
    """浏览器在，但这次登录没成功（超时 / 上游拒绝）。"""


@dataclass
class BrowserQrSession:
    """一次浏览器扫码会话。状态由后台协程更新。"""

    user_key: str
    uuid: str = ""
    qr_bytes: bytes = b""
    status: str = "waiting"          # waiting / scanned / done / failed / expired
    message: str = "请用大神 App 扫码"
    role_id: int = 0
    token: str = ""
    created_at: float = field(default_factory=time.time)
    # 浏览器内部的轮询任务。指令层取消它自己的监听任务时，必须把这个也取消，
    # 否则浏览器进程会一直开到 3 分钟超时才退——插件卸载/重发时会泄漏进程。
    task: "asyncio.Task[None] | None" = field(default=None, repr=False)

    @property
    def finished(self) -> bool:
        return self.status in ("done", "failed", "expired")

    def snapshot(self) -> dict[str, object]:
        return {
            "status": self.status,
            "message": self.message,
            "role_id": self.role_id,
        }


def _json_dict(text: str) -> dict[str, object]:
    """把上游返回的 JSON 文本转成 dict（解析失败给空 dict）。"""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _code(payload: dict[str, object]) -> int:
    try:
        return int(payload.get("code") or 0)
    except (TypeError, ValueError):
        return 0


def _extract_uuid(url: str) -> str:
    match = re.search(r"uuid=([0-9a-f]+)", url or "")
    return match.group(1) if match else ""


class BrowserQrLogin:
    """服务端浏览器扫码（一个插件实例一份，内部串行）。"""

    def __init__(self, installer):
        # installer 提供 venv 路径、浏览器目录与「是否已装」的判断
        self._installer = installer
        self._lock = asyncio.Lock()

    def available(self) -> bool:
        """浏览器是否就绪（不发网络请求）。"""
        return bool(self._installer and self._installer.is_ready)

    def _executable(self) -> str | None:
        """安装器定位到的 Chromium 可执行文件（没有时返回 None，走默认路径）。"""
        resolver = getattr(self._installer, "chromium_executable", None)
        if not callable(resolver):
            return None
        try:
            path = resolver()
        except Exception as exc:
            logger.warning(f"[astrbot_plugin_overwatch_stats] 定位浏览器失败: {exc}")
            return None
        return str(path) if path else None

    def _load_playwright(self) -> "Callable[[], PlaywrightContextManager]":
        """优先用宿主的 playwright；宿主没有时把专用 venv 的包目录接进来再试。

        安装器在宿主已有 playwright 时不会再建 venv，所以这两条路刚好互补：
        宿主有就直接 import，宿主没有才退回插件自己的 venv。
        """
        try:
            from playwright.async_api import async_playwright
            return async_playwright
        except ImportError:
            site = getattr(self._installer, "venv_site_packages", None)
            site_path = site() if callable(site) else None
            if site_path is None:
                raise
            if str(site_path) not in sys.path:
                sys.path.insert(0, str(site_path))
            from playwright.async_api import async_playwright
            return async_playwright

    # ── 内部：页面上的小工具 ─────────────────────────────────

    async def _jsonp(self, page: "Page", url: str) -> dict[str, object]:
        """在页面里用 <script> 发一次 JSONP；失败返回 retCode=ERR。"""
        cb = f"__ow_cb_{os.urandom(4).hex()}"
        try:
            data = await page.evaluate(_JSONP_JS, {"url": url, "cb": cb})
        except Exception as exc:
            logger.debug(f"[astrbot_plugin_overwatch_stats] JSONP 请求失败: {exc}")
            return {"retCode": "ERR"}
        return data if isinstance(data, dict) else {"retCode": "ERR"}

    async def _fetch(
        self,
        page: "Page",
        url: str,
        *,
        method: str = "GET",
        body: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str]:
        """在页面里 fetch 一次（同源/放行的跨域），返回 (HTTP 状态, 文本)。"""
        try:
            result = await page.evaluate(
                _FETCH_JS,
                {"url": url, "method": method, "body": body, "headers": headers},
            )
        except Exception as exc:
            logger.debug(f"[astrbot_plugin_overwatch_stats] 页面请求失败: {exc}")
            return 0, ""
        if not isinstance(result, dict):
            return 0, ""
        return int(result.get("status") or 0), str(result.get("text") or "")

    async def _cookies(self, context: "BrowserContext") -> dict[str, str]:
        try:
            items = await context.cookies(DS_HOME)
        except Exception as exc:
            logger.debug(f"[astrbot_plugin_overwatch_stats] 读取 cookie 失败: {exc}")
            return {}
        return {str(c.get("name")): str(c.get("value")) for c in items}

    async def _device_id(self, page: "Page") -> str:
        try:
            return str(await page.evaluate(_DEVICE_ID_JS) or "")
        except Exception:
            return ""

    async def _signer_version(self, page: "Page") -> str:
        try:
            return str(await page.evaluate(_SIGNER_VERSION_JS) or "1")
        except Exception:
            return "1"

    @staticmethod
    def _base_headers(cookies: dict[str, str], device_id: str) -> dict[str, str]:
        """网页接口公共请求头（Origin/Referer 由浏览器自动带，JS 不能设）。"""
        return {
            "Accept": "application/json, text/plain, */*",
            "GL-ClientType": "61",
            "GL-DeviceId": device_id,
            "GL-Uid": cookies.get("GOD_UUID", ""),
            "GL-X-XSRF-TOKEN": cookies.get("GL-XSRF-TOKEN", ""),
        }

    @classmethod
    def _signed_headers(
        cls,
        cookies: dict[str, str],
        device_id: str,
        body: str,
    ) -> dict[str, str]:
        """带 GL-CheckSum 的请求头：签名就是 sha1(body + csrf)，纯本地算。"""
        csrf = cookies.get("GL-XSRF-TOKEN", "")
        headers = cls._base_headers(cookies, device_id)
        headers["Content-Type"] = "application/json;charset=UTF-8"
        headers["GL-CheckSum"] = hashlib.sha1((body + csrf).encode("utf-8")).hexdigest()
        headers["GL-Nonce"] = str(int(time.time() * 1000))
        return headers

    # ── 内部：登录态与凭据 ───────────────────────────────────

    async def _ensure_web_login(self, page: "Page", context: "BrowserContext") -> tuple[bool, str]:
        """确认扫码后把网页登录态建起来（userInfo 200 就算成功）。"""
        cookies = await self._cookies(context)
        device_id = await self._device_id(page)
        status, text = await self._fetch(
            page, _USER_INFO_URL, headers=self._base_headers(cookies, device_id)
        )
        if _code(_json_dict(text)) == 200:
            return True, ""

        csrf = cookies.get("GL-XSRF-TOKEN", "")
        if not csrf:
            return False, "浏览器里没有 csrf cookie"
        body = "null"
        version = await self._signer_version(page)
        status, text = await self._fetch(
            page,
            _WEB_LOGIN_URL.format(version=version),
            method="POST",
            body=body,
            headers=self._signed_headers(cookies, device_id, body),
        )
        payload = _json_dict(text)
        code = _code(payload)
        if code != 200:
            message = str(payload.get("errmsg") or payload.get("message") or "")[:120]
            logger.warning(
                f"[astrbot_plugin_overwatch_stats] 网页登录初始化失败 code={code} msg={message}"
            )
            return False, f"{message}（{code}）" if message else f"网页登录初始化失败（{code or '无响应'}）"

        result = payload.get("result")
        result = result if isinstance(result, dict) else {}
        cst = str(result.get("cst") or "")
        try:
            server_ts = int(result.get("timestamp") or 0)
        except (TypeError, ValueError):
            server_ts = 0
        if cst and server_ts > 0:
            try:
                await context.add_cookies(
                    [
                        {"name": "cst", "value": cst, "domain": ".ds.163.com", "path": "/"},
                        {
                            "name": "time_diff",
                            "value": str(int(time.time() * 1000) - server_ts),
                            "domain": ".ds.163.com",
                            "path": "/",
                        },
                    ]
                )
            except Exception as exc:
                logger.debug(f"[astrbot_plugin_overwatch_stats] 写 cst 失败: {exc}")
        logger.info("[astrbot_plugin_overwatch_stats] 网页登录态初始化成功")
        return True, ""

    async def _fetch_roles(
        self,
        page: "Page",
        context: "BrowserContext",
    ) -> tuple[list[tuple[int, str]], str]:
        """读这个账号绑定的战网角色（appRoleDto.roleId）。"""
        cookies = await self._cookies(context)
        device_id = await self._device_id(page)
        body = json.dumps({"appKey": REPORT_APP_KEY}, separators=(",", ":"))
        status, text = await self._fetch(
            page,
            _ROLE_LIST_URL,
            method="POST",
            body=body,
            headers=self._signed_headers(cookies, device_id, body),
        )
        payload = _json_dict(text)
        code = _code(payload)
        if code != 200:
            message = str(payload.get("errmsg") or payload.get("message") or "")[:120]
            logger.warning(
                f"[astrbot_plugin_overwatch_stats] 读取战网账号失败 code={code} msg={message}"
            )
            return [], message or f"读取战网账号失败（{code or '无响应'}）"

        raw_roles = payload.get("result")
        roles: list[tuple[int, str]] = []
        if isinstance(raw_roles, list):
            for raw in raw_roles[:30]:
                if not isinstance(raw, dict):
                    continue
                app = raw.get("appRoleDto")
                app = app if isinstance(app, dict) else raw
                role_text = str(app.get("roleId") or app.get("role_id") or "").strip()
                if not re.fullmatch(r"[0-9]{1,20}", role_text) or int(role_text) <= 0:
                    continue
                if any(role_text == str(existing) for existing, _name in roles):
                    continue
                name = str(
                    app.get("nick") or app.get("name") or app.get("roleName") or "战网账号"
                ).strip()[:40]
                roles.append((int(role_text), name or "战网账号"))
        return roles, ""

    async def _fetch_token(
        self,
        page: "Page",
        context: "BrowserContext",
        role_id: int,
    ) -> tuple[str, str]:
        """用网页登录态换 report token；返回 (token, 上游原文)。"""
        cookies = await self._cookies(context)
        device_id = await self._device_id(page)
        body = json.dumps(
            {
                "appKey": REPORT_APP_KEY,
                "roleId": str(role_id),
                "server": "1",
                "source": 1,
                "type": "yearly",
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        status, text = await self._fetch(
            page,
            _TOKEN_URL,
            method="POST",
            body=body,
            headers=self._signed_headers(cookies, device_id, body),
        )
        payload = _json_dict(text)
        result = payload.get("result")
        result = result if isinstance(result, dict) else {}
        return str(result.get("token") or ""), text[:200]

    # ── 内部：在浏览器里跑完整流程 ────────────────────────────

    async def start(self, user_key: str) -> BrowserQrSession:
        """起一次扫码：打开页面、抓到二维码、启动后台等待。

        浏览器不可用时抛 `BrowserUnavailable`；出码失败抛 `BrowserLoginFailed`。
        """
        if not self.available():
            raise BrowserUnavailable("没装浏览器，扫码换 token 需要它")

        try:
            async_playwright = self._load_playwright()
        except ImportError as exc:  # 宿主与专用 venv 里都没有 playwright
            raise BrowserUnavailable("playwright 未安装") from exc

        # 现成的 Chromium 直接指给 playwright（可能是别的插件装的）。
        # 不用 PLAYWRIGHT_BROWSERS_PATH：那是进程级环境变量，会连累同进程的其他插件。
        executable = self._executable()

        session = BrowserQrSession(user_key=user_key)
        profile_dir = self._installer.browsers_dir.parent / "browser_profile"
        profile_dir.mkdir(parents=True, exist_ok=True)

        async with self._lock:
            pw = await async_playwright().start()
            context = None
            try:
                context = await pw.chromium.launch_persistent_context(
                    str(profile_dir),
                    executable_path=executable,
                    headless=True,
                    viewport={"width": 1280, "height": 900},
                    user_agent=_UA,
                    args=[
                        "--no-sandbox",
                        "--disable-dev-shm-usage",
                        "--disable-blink-features=AutomationControlled",
                    ],
                )
                await context.add_init_script(_STEALTH_JS)
                page = context.pages[0] if context.pages else await context.new_page()
                await page.goto(DS_HOME, wait_until="domcontentloaded", timeout=60000)

                # 打开登录面板
                for selector in ("text=登录", "text=登录/注册"):
                    try:
                        await page.locator(selector).first.click(timeout=4000)
                        break
                    except Exception:  # 选择器随页面版本变，找不到就跳过
                        continue

                qr_url = await page.evaluate(_GRAB_QR_JS)
                if not qr_url:
                    raise BrowserLoginFailed("页面上没找到登录二维码")
                uuid = _extract_uuid(qr_url)
                if not uuid:
                    raise BrowserLoginFailed("二维码地址里没有 uuid")

                resp = await context.request.get(qr_url)
                if resp.status != 200:
                    raise BrowserLoginFailed(f"下载二维码失败 HTTP {resp.status}")
                session.uuid = uuid
                session.qr_bytes = await resp.body()
                if not session.qr_bytes:
                    raise BrowserLoginFailed("二维码图片是空的")

                # 后台任务负责轮询与换 token，指令层只拿二维码。
                session.task = asyncio.create_task(self._watch(page, context, session, pw))
                return session
            except BrowserLoginFailed:
                await self._close(context, pw)
                raise
            except Exception as exc:
                await self._close(context, pw)
                raise BrowserLoginFailed(f"打开浏览器失败：{exc}") from exc

    async def _close(self, context: "BrowserContext | None", pw) -> None:
        """关浏览器与 playwright（失败也不往外抛）。"""
        if context is not None:
            try:
                await context.close()
            except Exception:
                pass
        try:
            await pw.stop()
        except Exception:
            pass

    async def _wait_auth(self, page: "Page", uuid: str, deadline: float) -> dict[str, object]:
        """确认后走 qrcodeauth——这一步才会真正下发登录 cookie。"""
        last: dict[str, object] = {"retCode": "TIMEOUT"}
        while time.time() < deadline:
            state = await self._jsonp(page, _QR_AUTH_URL.format(uuid=uuid))
            last = state
            if str(state.get("retCode") or "") not in ("408", "409"):
                return state
            await asyncio.sleep(2)
        return last

    async def _watch(self, page: "Page", context, session: BrowserQrSession, pw) -> None:
        """轮询扫码状态；确认后在同一个浏览器里换 token。"""
        deadline = time.time() + 180
        try:
            auth: dict[str, object] | None = None
            while time.time() < deadline:
                await asyncio.sleep(2)
                state = await self._jsonp(page, _QR_STATUS_URL.format(uuid=session.uuid))
                code = str(state.get("retCode") or "")
                if code == "200":
                    break
                if code in ("403", "404", "410"):
                    session.status = "expired"
                    session.message = "二维码已失效，请重新发送「ow 扫码」"
                    return
                if code in ("400", "409"):
                    if session.status == "waiting":
                        session.status = "scanned"
                        session.message = "已扫码，请在手机上确认登录"
                        logger.info("[astrbot_plugin_overwatch_stats] 二维码已被扫描")
                    # 确认后 authstatus 有时停在 409：顺带探一次 qrcodeauth，
                    # 它回 200 就说明登录态可以换了，不必死等。
                    probe = await self._jsonp(page, _QR_AUTH_URL.format(uuid=session.uuid))
                    if str(probe.get("retCode") or "") == "200":
                        auth = probe
                        break
            else:
                session.status = "expired"
                session.message = "等待扫码超时，请重新发送「ow 扫码」"
                return

            # ── 已确认：按站点自己的顺序换登录态 ──
            session.message = "已确认，正在换登录态…"
            if auth is None:
                auth = await self._wait_auth(page, session.uuid, max(deadline, time.time() + 30))
            if str(auth.get("retCode") or "") != "200":
                code = str(auth.get("retCode") or "TIMEOUT")
                shown = "等待超时" if code in ("", "ERR", "TIMEOUT") else code
                logger.warning(f"[astrbot_plugin_overwatch_stats] qrcodeauth 返回 {auth}")
                session.status = "failed"
                session.message = f"扫码确认了，但换登录态失败（{shown}）。重发「ow 扫码」再试一次"
                return

            logger.info(
                f"[astrbot_plugin_overwatch_stats] qrcodeauth 通过，返回字段："
                f"{','.join(sorted(str(k) for k in auth.keys()))[:200]}"
            )
            cookie_state = await self._jsonp(page, _QR_COOKIE_URL.format(uuid=session.uuid))
            logger.info(
                f"[astrbot_plugin_overwatch_stats] 登录态已换："
                f"qrcodeSetCookie={cookie_state.get('retCode') or '无响应'}"
            )

            # 站点自己也是 SetCookie 成功后整页重载，让登录 cookie 生效
            try:
                await page.goto(DS_HOME, wait_until="domcontentloaded", timeout=45000)
            except Exception as exc:
                logger.debug(f"[astrbot_plugin_overwatch_stats] 重载页面失败: {exc}")

            ok, error = await self._ensure_web_login(page, context)
            if not ok:
                session.status = "failed"
                session.message = (
                    f"扫码确认了，但登录态没建立起来：{error}。重发「ow 扫码」再试一次"
                )
                return

            roles, error = await self._fetch_roles(page, context)
            if not roles:
                session.status = "failed"
                session.message = error or "这个账号还没绑定战网角色，先到大神里绑一下"
                return

            last_raw = ""
            for role_id, _name in roles:
                token, last_raw = await self._fetch_token(page, context, role_id)
                if token:
                    session.token = token
                    session.role_id = role_id
                    session.status = "done"
                    session.message = "登录成功"
                    logger.info(
                        f"[astrbot_plugin_overwatch_stats] 浏览器扫码换到 token: role_id={role_id}"
                    )
                    return

            session.role_id = roles[0][0]
            session.status = "failed"
            session.message = f"换 token 失败，上游返回：{last_raw or '（无响应）'}"
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(f"[astrbot_plugin_overwatch_stats] 浏览器扫码异常: {exc}")
            session.status = "failed"
            session.message = f"扫码流程出错：{exc}"
        finally:
            await self._close(context, pw)

    async def cancel(self, session: BrowserQrSession) -> None:
        """取消某个会话的内部任务（浏览器由 _watch 的 finally 关掉）。"""
        task = session.task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
