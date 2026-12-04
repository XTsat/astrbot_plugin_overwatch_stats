"""服务端浏览器扫码：在插件自己的无头 Chromium 里完成「扫码 → 登录 → 换 token」。

流程：起无头 Chromium → 打开 ds.163.com → 点登录抓二维码 → 后台轮询扫码状态 →
用户确认后按站点自己的顺序换登录态（authstatus → qrcodeauth → qrcodeSetCookie →
整页重载）→ 识别 role_id → 换 token。

**q.reg.163.com 的接口不能走页面 fetch**：那几个扫码接口没有 CORS 放行，页面里调
只会得到 "Failed to fetch"。这里统一走 `context.request`（与浏览器共享 cookie、
不受同源策略约束）。少了 qrcodeauth 那一步，后面对 pay-api / token 的请求一律回
「用户未登录」——扫码看着成功，实际没登录。

**必须伪装自动化标志**：大神页面的签名 WASM 有反自动化分支，`navigator.webdriver`
为 true 时 `gen_sign` 直接返回固定值（与 body/csrf 无关），token 永远换不出来。
所以启动时要抹掉 `navigator.webdriver`、并把 UA 里的 `Headless` 换成普通桌面 Chrome。
伪装后签名才等于 `sha1(body + csrf)`。

**登录态怎么留住**：用 `launch_persistent_context` 把 profile 落在插件数据目录，
登录 cookie 与设备指纹都留着。用户第一次扫码后，后续再扫码不用重新登录，
也降低被当成陌生设备而弹验证的概率。

**浏览器从哪来**：不写进程级 `PLAYWRIGHT_BROWSERS_PATH`——同一进程里还有别的插件
在跑 playwright，改了会一起带偏。安装器会把找到的 Chromium 可执行文件交过来，
这里直接以 `executable_path` 启动；没有现成浏览器时才按 playwright 默认路径找。

依赖缺失（没装浏览器）时抛 `BrowserUnavailable`，由上层提示去装；本模块不自动
下载——装浏览器是用户显式发指令才做的事。
"""

from __future__ import annotations

import asyncio
import json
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

# 扫码状态与换登录态两个接口都在 q.reg.163.com：页面里 fetch 会被 CORS 拦掉
# （实测 "Failed to fetch"），所以改走 playwright 的 APIRequestContext——它和
# 浏览器共享 cookie，但没有跨域限制。
_QR_STATUS_URL = (
    "https://q.reg.163.com/qrcode/qrcodeauthstatus?product=godlike_web"
    "&uuid={uuid}&callback=cb"
)
_QR_AUTH_URL = (
    "https://q.reg.163.com/qrcode/qrcodeauth?product=godlike_web"
    "&uuid={uuid}&newQrCode=1&callback=cb"
)
_QR_COOKIE_URL = (
    "https://q.reg.163.com/qrcode/qrcodeSetCookie?product=godlike_web"
    "&uuid={uuid}&url=https://ds.163.com&url2=https://ds.163.com&callback=cb"
)

# 识别 role_id：充值中心的角色列表（同源页面上 fetch）
_RESOLVE_ROLE_JS = """async () => {
  const KEYS = ['role_id','roleId','bind_role_id','appRoleId','roleid'];
  const pick = (n, d, acc) => {
    if (!n || d > 6) return acc;
    if (Array.isArray(n)) { for (const i of n) pick(i, d+1, acc); return acc; }
    if (typeof n !== 'object') return acc;
    for (const k of KEYS) {
      const v = n[k];
      if (v != null && /^\\d{4,}$/.test(String(v).trim()) && !acc.includes(String(v).trim())) {
        acc.push(String(v).trim());
      }
    }
    for (const v of Object.values(n)) if (v && typeof v === 'object') pick(v, d+1, acc);
    return acc;
  };
  let lastRaw = '';
  for (const g of ['ld5','bn']) {
    for (const p of ['channel-role-binding/query','role_list']) {
      try {
        const r = await fetch('https://pay-api.ds.163.com/api/self-charge/' + p + '?game_code=' + g,
                              {credentials: 'include'});
        const text = await r.text();
        lastRaw = text.slice(0, 200);
        let data; try { data = JSON.parse(text); } catch (e) { continue; }
        const found = pick(data, 0, []);
        if (found.length) return {ids: found, raw: lastRaw};
      } catch (e) { lastRaw = 'EXC: ' + e; }
    }
  }
  return {ids: [], raw: lastRaw};
}"""

# 逐个候选换 token：错误 role_id 会被上游拒，只有真换出 token 的才算数
_FETCH_TOKEN_JS = """async (roleId) => {
  const ck = n => (document.cookie.split('; ').find(c => c.startsWith(n + '=')) || '')
    .split('=').slice(1).join('=');
  if (!ck('GOD_UUID')) return {token: '', roleId: '', raw: 'NOT_LOGGED_IN'};
  if (!window.sig) return {token: '', roleId: '', raw: 'NO_SIG'};
  const body = JSON.stringify({appKey: 'bn', roleId: String(roleId), server: '1', source: 1, type: 'yearly'});
  let s;
  try { s = JSON.parse((await window.sig.default()).gen_sign(body)); }
  catch (e) { return {token: '', roleId: '', raw: 'SIGN_FAIL: ' + e}; }
  const r = await fetch('https://inf.ds.163.com/v1/web/game/report/getReportToken', {
    method: 'POST', credentials: 'include',
    headers: {
      'Content-Type': 'application/json;charset=UTF-8',
      'GL-ClientType': '61',
      'GL-DeviceId': localStorage.getItem('ns-client-id')
        || localStorage.getItem('ds-website-uuid') || '',
      'GL-Uid': ck('GOD_UUID'),
      'GL-X-XSRF-TOKEN': ck('GL-XSRF-TOKEN'),
      'GL-CheckSum': s.sign,
      'GL-Nonce': String(s.timestamp),
    },
    body,
  });
  const text = await r.text();
  try {
    const j = JSON.parse(text);
    return {token: (j.result || {}).token || '', roleId: (j.result || {}).roleId || '', raw: text.slice(0, 200)};
  } catch (e) {
    return {token: '', roleId: '', raw: text.slice(0, 200)};
  }
}"""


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


def _parse_jsonp(text: str) -> dict[str, object]:
    """解析 `cb({...})` 形式的 JSONP；不是 JSONP 就当纯 JSON 再试一次。"""
    match = re.match(r"^[^(]*\((.*)\)\s*$", text or "", re.S)
    payload = match.group(1) if match else (text or "")
    try:
        data = json.loads(payload)
    except ValueError:
        return {"retCode": "ERR"}
    return data if isinstance(data, dict) else {"retCode": "ERR"}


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
                # 存进会话，便于上层取消时一并收掉（否则浏览器进程要等 3 分钟超时）。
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

    async def _request_jsonp(
        self,
        context: "BrowserContext",
        template: str,
        uuid: str,
        *,
        timeout: float,
        what: str,
    ) -> dict[str, object]:
        """发一次 JSONP 请求；网络错误一律当「没结果」，由调用方决定还要不要等。"""
        try:
            resp = await context.request.get(template.format(uuid=uuid), timeout=timeout)
            if resp.status != 200:
                return {"retCode": "ERR"}
            return _parse_jsonp(await resp.text())
        except Exception as exc:
            logger.debug(f"[astrbot_plugin_overwatch_stats] {what}失败: {exc}")
            return {"retCode": "ERR"}

    async def _poll_status(self, context: "BrowserContext", uuid: str) -> dict[str, object]:
        """问一次扫码状态（408 未扫 / 400、409 已扫 / 200 已确认）。"""
        return await self._request_jsonp(
            context, _QR_STATUS_URL, uuid, timeout=15000, what="轮询扫码状态"
        )

    async def _wait_auth(
        self,
        context: "BrowserContext",
        uuid: str,
        deadline: float,
    ) -> dict[str, object]:
        """确认后走 qrcodeauth——站点自己的前端也是这步才真正下发登录 cookie。

        少了它，qrcodeSetCookie 之后接口仍然回「用户未登录」，role_id 自然找不到。
        408 / 409 表示还在等确认，其它返回码直接交给调用方判定。
        """
        last: dict[str, object] = {"retCode": "TIMEOUT"}
        while time.time() < deadline:
            state = await self._request_jsonp(
                context, _QR_AUTH_URL, uuid, timeout=15000, what="换取登录态"
            )
            last = state
            if str(state.get("retCode") or "") not in ("408", "409"):
                return state
            await asyncio.sleep(2)
        return last

    async def _set_login_cookie(self, context: "BrowserContext", uuid: str) -> dict[str, object]:
        """确认后写登录 cookie：返回的 Set-Cookie 会进浏览器共享的 cookie 库。"""
        return await self._request_jsonp(
            context, _QR_COOKIE_URL, uuid, timeout=20000, what="写入登录态"
        )

    async def _watch(self, page: "Page", context, session: BrowserQrSession, pw) -> None:
        """轮询扫码状态；确认后在同一个浏览器里换 token。"""
        deadline = time.time() + 180
        try:
            while time.time() < deadline:
                await asyncio.sleep(2)
                state = await self._poll_status(context, session.uuid)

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
                    # 站点前端确认后也可能只停在 409：顺带探一次 qrcodeauth，
                    # 它回 200 就说明登录态已经能换了，别再死等 authstatus 的 200。
                    auth_probe = await self._request_jsonp(
                        context, _QR_AUTH_URL, session.uuid,
                        timeout=10000, what="试探登录态",
                    )
                    if str(auth_probe.get("retCode") or "") == "200":
                        break
            else:
                session.status = "expired"
                session.message = "等待扫码超时，请重新发送「ow 扫码」"
                return

            # ── 已确认：按站点自己的顺序换登录态 ──
            # authstatus(200) → qrcodeauth(200) → qrcodeSetCookie(200) → 整页重载。
            session.message = "已确认，正在换登录态…"
            auth_deadline = max(deadline, time.time() + 30)
            auth = await self._wait_auth(context, session.uuid, auth_deadline)
            auth_code = str(auth.get("retCode") or "")
            if auth_code != "200":
                logger.warning(
                    f"[astrbot_plugin_overwatch_stats] qrcodeauth 返回 {auth}"
                )
                shown = "等待超时" if auth_code in ("", "ERR", "TIMEOUT") else auth_code
                session.status = "failed"
                session.message = (
                    f"扫码确认了，但换登录态失败（{shown}）。重发「ow 扫码」再试一次"
                )
                return

            cookie_state = await self._set_login_cookie(context, session.uuid)
            logger.info(
                f"[astrbot_plugin_overwatch_stats] 登录态已换："
                f"qrcodeSetCookie={cookie_state.get('retCode') or '无响应'}"
            )

            # 站点自己也是 SetCookie 成功后整页重载，让登录 cookie 生效
            try:
                await page.goto(DS_HOME, wait_until="domcontentloaded", timeout=45000)
            except Exception as exc:
                logger.debug(f"[astrbot_plugin_overwatch_stats] 重载页面失败: {exc}")

            # 识别 role_id：登录态生效可能慢半拍，给三次机会
            candidates: list[int] = []
            last_raw = ""
            for attempt in range(3):
                try:
                    resolved = await page.evaluate(_RESOLVE_ROLE_JS)
                except Exception as exc:
                    logger.debug(f"[astrbot_plugin_overwatch_stats] 识别 role_id 异常: {exc}")
                    resolved = {}
                last_raw = str(resolved.get("raw") or "")
                for item in resolved.get("ids") or []:
                    try:
                        value = int(str(item))
                    except (TypeError, ValueError):
                        continue
                    if value > 0 and value not in candidates:
                        candidates.append(value)
                if candidates:
                    break
                if attempt < 2:
                    await page.wait_for_timeout(2000)

            if not candidates:
                session.status = "failed"
                if "未登录" in last_raw or '"code":410' in last_raw or '"code": 410' in last_raw:
                    session.message = (
                        "扫码确认了，但浏览器里的登录态没建立起来（接口回「用户未登录」）。"
                        "重发「ow 扫码」再试一次"
                    )
                else:
                    session.message = (
                        "扫码成功但没能识别到 role_id。可能没绑定战网，"
                        "或者登录态没建立起来——重发「ow 扫码」再试一次"
                    )
                return

            # 逐个候选换 token
            last_raw = ""
            for candidate in candidates:
                try:
                    result = await page.evaluate(_FETCH_TOKEN_JS, candidate)
                except Exception as exc:
                    last_raw = f"EXCEPTION: {exc}"
                    continue
                token = str(result.get("token") or "")
                last_raw = str(result.get("raw") or "")
                if token:
                    session.token = token
                    try:
                        session.role_id = int(str(result.get("roleId") or candidate))
                    except (TypeError, ValueError):
                        session.role_id = candidate
                    session.status = "done"
                    session.message = "登录成功"
                    logger.info(
                        f"[astrbot_plugin_overwatch_stats] 浏览器扫码换到 token: role_id={session.role_id}"
                    )
                    return

            session.role_id = candidates[0]
            session.status = "failed"
            if "NOT_LOGGED_IN" in last_raw:
                session.message = "扫码确认了但登录态没建立起来，请重发「ow 扫码」再试"
            elif "NO_SIG" in last_raw:
                session.message = "页面里没有签名模块，请重发「ow 扫码」再试"
            else:
                session.message = f"换 token 失败，上游返回：{last_raw[:120] or '（无响应）'}"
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

