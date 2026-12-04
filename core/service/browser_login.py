"""服务端浏览器扫码：在插件自己的无头 Chromium 里完成「扫码 → 登录 → 换 token」。

流程：起无头 Chromium → 打开 ds.163.com → 点登录抓二维码 → 后台轮询扫码状态 →
用户确认后在同一个浏览器里换出登录态、识别 role_id、换 token。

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

# 轮询扫码状态（用 fetch；同源请求，页面里没有 CORS 问题）
_POLL_JS = """async (uuid) => {
  const r = await fetch('https://q.reg.163.com/qrcode/qrcodeauthstatus?product=godlike_web&uuid='
    + encodeURIComponent(uuid) + '&callback=cb');
  const t = await r.text();
  const m = t.match(/^[^(]*\\((.*)\\)\\s*$/s);
  try { return JSON.parse(m ? m[1] : t); } catch (e) { return {retCode: 'ERR'}; }
}"""

# 确认后用同一浏览器换登录态
_SET_COOKIE_JS = """async (uuid) => {
  const r = await fetch('https://q.reg.163.com/qrcode/qrcodeSetCookie?product=godlike_web&uuid='
    + encodeURIComponent(uuid) + '&url=https://ds.163.com&url2=https://ds.163.com&callback=cb');
  const t = await r.text();
  const m = t.match(/^[^(]*\\((.*)\\)\\s*$/s);
  try { return JSON.parse(m ? m[1] : t); } catch (e) { return {retCode: 'ERR'}; }
}"""

# 等登录态落到 cookie（GOD_UUID），最多等 20 秒
_WAIT_LOGIN_JS = """async () => {
  const ck = n => (document.cookie.split('; ').find(c => c.startsWith(n + '=')) || '')
    .split('=').slice(1).join('=');
  for (let i = 0; i < 40; i++) {
    if (ck('GOD_UUID')) return {ok: true, uid: ck('GOD_UUID')};
    await new Promise(r => setTimeout(r, 500));
  }
  return {ok: false, uid: ''};
}"""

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
  for (const g of ['ld5','bn']) {
    for (const p of ['channel-role-binding/query','role_list']) {
      try {
        const r = await fetch('https://pay-api.ds.163.com/api/self-charge/' + p + '?game_code=' + g,
                              {credentials: 'include'});
        const found = pick(await r.json(), 0, []);
        if (found.length) return {ids: found};
      } catch (e) {}
    }
  }
  return {ids: []};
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

    async def _watch(self, page: "Page", context, session: BrowserQrSession, pw) -> None:
        """轮询扫码状态；确认后在同一个浏览器里换 token。"""
        deadline = time.time() + 180
        try:
            while time.time() < deadline:
                await asyncio.sleep(2)
                try:
                    state = await page.evaluate(_POLL_JS, session.uuid)
                except Exception as exc:
                    # 扫码确认后页面常会跳转，evaluate 报上下文销毁——这其实是好消息
                    if "context was destroyed" in str(exc).lower() or "navigation" in str(exc).lower():
                        logger.info("[astrbot_plugin_overwatch_stats] 页面跳转，判定为已登录")
                        break
                    logger.debug(f"[astrbot_plugin_overwatch_stats] 轮询异常，继续等: {exc}")
                    continue

                code = str(state.get("retCode") or "")
                if code == "200":
                    break
                if code in ("403", "404", "410"):
                    session.status = "expired"
                    session.message = "二维码已失效，请重新发送「ow 扫码」"
                    return
                if code in ("400", "409") and session.status == "waiting":
                    session.status = "scanned"
                    session.message = "已扫码，请在手机上确认登录"
                    logger.info("[astrbot_plugin_overwatch_stats] 二维码已被扫描")
            else:
                session.status = "expired"
                session.message = "等待扫码超时，请重新发送「ow 扫码」"
                return

            # ── 已确认：换登录态 ──
            session.message = "已确认，正在换登录态…"
            # 先等登录态落到 cookie；等不到就重新加载页面（cookie 已写入时能续上）
            login = await self._wait_login(page)
            if not login.get("ok"):
                for _ in range(3):
                    try:
                        await page.goto(DS_HOME, wait_until="domcontentloaded", timeout=45000)
                        login = await page.evaluate(_WAIT_LOGIN_JS)
                    except Exception:
                        login = {"ok": False}
                    if login.get("ok"):
                        break
                    await page.wait_for_timeout(2000)

            try:
                await page.evaluate(_SET_COOKIE_JS, session.uuid)
            except Exception as exc:
                logger.debug(f"[astrbot_plugin_overwatch_stats] 换登录态失败（继续尝试换 token）: {exc}")

            # 识别 role_id
            candidates: list[int] = []
            try:
                resolved = await page.evaluate(_RESOLVE_ROLE_JS)
                for item in resolved.get("ids") or []:
                    try:
                        value = int(str(item))
                    except (TypeError, ValueError):
                        continue
                    if value > 0 and value not in candidates:
                        candidates.append(value)
            except Exception as exc:
                logger.debug(f"[astrbot_plugin_overwatch_stats] 识别 role_id 异常: {exc}")

            if not candidates:
                session.status = "failed"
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

    async def _wait_login(self, page: "Page") -> dict[str, object]:
        """等登录态写入 cookie；原页等不到就靠调用方重载页面再试。"""
        try:
            await page.wait_for_timeout(2000)
            return await page.evaluate(_WAIT_LOGIN_JS)
        except Exception as exc:
            logger.debug(f"[astrbot_plugin_overwatch_stats] 等待登录态失败: {exc}")
            return {"ok": False}
