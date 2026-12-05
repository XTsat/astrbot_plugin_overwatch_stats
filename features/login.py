"""登录类指令：`ow 扫码` 用无头浏览器扫码取凭据，`ow 安装浏览器` 装它。

三条指令各做一件事：

- `ow 安装浏览器`：在插件数据目录装一套自己的 playwright + Chromium（一次性）；
  扫码时本来就会先复用现成的，装它只在这套被判定不可用、或用户想要自己的一套时
- `ow 浏览器状态`：看装没装、装到哪一步
- `ow 扫码`：出码 → 用户扫码 → 在同一个浏览器里换出 `role_id` + `token`

没装浏览器时 `ow 扫码` 会直接引导去装。扫码成功后账号直接写进「基础 → 大神账号」
配置，聊天里只回一句「登录成功」——凭据不出现在会话里。
"""

from __future__ import annotations

import asyncio

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent

try:  # 插件可能以顶层模块形式被加载，两套导入都要留
    from ..core.service import BrowserLoginFailed, BrowserUnavailable
except ImportError:  # pragma: no cover - 顶层加载兜底
    from core.service import (  # type: ignore[no-redef]
        BrowserLoginFailed,
        BrowserUnavailable,
    )

# 轮询间隔：2 秒与网易前端一致；用户扫完到看到提示最多等这么久。
POLL_INTERVAL = 2.0
# 单条回复长度上限（与仓库其它指令保持一致的保守值）。
_MAX_REPLY_CHARS = 3500

_INSTALLING_HINT = (
    "⏳ 正在准备扫码用的浏览器（需要下载时约 750 MB，要几分钟）…\n"
    "装完我会在这里告诉你结果。期间其它指令照常可用。"
)


def _text(plugin, event: AstrMessageEvent, text: str) -> str:
    """按平台格式化文本，并兜一层长度保护。"""
    formatted = plugin._format_markdown_by_platform(event, text)
    if len(formatted) <= _MAX_REPLY_CHARS:
        return formatted
    return (
        "⚠️ 这段内容太长，整条发出来会被平台截断。\n"
        "请改用插件文档里的同一份说明：docs/Faststart.md。"
    )


def _login_tasks(plugin) -> dict:
    """该插件的「用户 → 扫码监听任务」表（懒建，插件重载后自然清空）。"""
    tasks = getattr(plugin, "_login_tasks", None)
    if tasks is None:
        tasks = {}
        plugin._login_tasks = tasks
    return tasks


def _hold_task(plugin, user_key: str, task: "asyncio.Task[None]") -> None:
    """登记后台任务：既持有强引用（避免被 GC 回收后静默消失），也便于重发时取消。"""
    tasks = _login_tasks(plugin)
    tasks[user_key] = task

    def _forget(done_task: "asyncio.Task[None]") -> None:
        if tasks.get(user_key) is done_task:
            tasks.pop(user_key, None)

    task.add_done_callback(_forget)


async def _push(plugin, event: AstrMessageEvent, text: str) -> None:
    """后台推送：扫码结果不能只靠指令的返回值，用户可能早就发下一条了。"""
    try:
        await plugin._send_at_notice(event, text)
    except Exception as exc:  # 推送失败只记日志，不能把后台任务带崩
        logger.warning(f"[astrbot_plugin_overwatch_stats] 扫码结果推送失败: {exc}")


async def _save_scan_account(plugin, event, session) -> bool:
    """扫码拿到的账号：写进「大神账号」全局池，同时挂到该用户当前的战网账号上。"""
    manager = getattr(plugin, "deploy_manager", None)
    saver = getattr(manager, "save_dashen_account", None)
    saved_pool = False
    if callable(saver):
        try:
            saved_pool = bool(await saver(session.role_id, session.token))
        except Exception as exc:
            logger.warning(f"[astrbot_plugin_overwatch_stats] 扫码账号写配置失败: {exc}")
    attached = False
    attacher = getattr(plugin, "_attach_dashen_to_user", None)
    if callable(attacher):
        try:
            attached = bool(await attacher(event, session.role_id, session.token))
        except Exception as exc:
            logger.warning(f"[astrbot_plugin_overwatch_stats] 扫码账号挂到战网失败: {exc}")
    return saved_pool or attached


async def _bind_hint(plugin, event: AstrMessageEvent) -> str:
    """扫码成功后的补充提示：还没绑战网 ID 时，提醒用户绑一次。"""
    try:
        user_id = event.get_sender_id()
        bound = await plugin._get_user_bind_id(user_id)
    except Exception as exc:  # 读绑定失败只是少一句提示，不能影响登录结果
        logger.debug(f"[astrbot_plugin_overwatch_stats] 读取战网绑定失败: {exc}")
        return ""
    if bound:
        return ""
    return "\n还没绑战网 ID：发「ow 绑定 昵称#12345」即可（绑定时会自动把这次登录的大神凭据并到这个账号上）。"


async def _watch_browser(plugin, event: AstrMessageEvent, browser, session) -> None:
    """盯浏览器扫码会话，把状态推进与最终结果推给用户。"""
    try:
        last_rank = -1
        while not session.finished:
            await asyncio.sleep(POLL_INTERVAL)
            # 「已扫码」只在观察到 scanned 时补一次：用阶段判断而不是状态相等，
            # 避免扫码与确认落在同一个轮询窗口时漏发。
            rank = {"waiting": 0, "scanned": 1}.get(session.status, 2)
            if rank == 1 and last_rank < 1:
                await _push(plugin, event, "已扫码，请在手机上点「确认登录」")
            last_rank = max(last_rank, rank)

        if session.status == "done" and session.token:
            # 凭据直接写进配置，聊天里只回「登录成功」，不把 token 发出来。
            saved = await _save_scan_account(plugin, event, session)
            if saved:
                hint = await _bind_hint(plugin, event)
                await _push(plugin, event, f"✅ 登录成功！{hint}")
            else:
                await _push(
                    plugin,
                    event,
                    "❌ 拿到 role_id 了，但写入配置失败，请查看插件日志或到「基础 → 大神账号」检查",
                )
        elif session.status == "expired":
            await _push(plugin, event, f"⌛ {session.message}")
        elif session.status == "failed" and session.role_id > 0:
            await _push(
                plugin,
                event,
                f"⚠️ 已识别到你的 role_id {session.role_id}，但没拿到 token：{session.message}\n"
                "重发「ow 扫码」再试一次即可。",
            )
        else:
            await _push(
                plugin,
                event,
                f"❌ {session.message}\n重发「ow 扫码」再试一次。",
            )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.error(f"[astrbot_plugin_overwatch_stats] 扫码监听异常: {exc}")
        await _push(plugin, event, f"❌ 扫码流程出错：{exc}\n可重发「ow 扫码」再试一次")
    finally:
        # 用户重发 / 插件卸载时这个任务会被取消，必须把浏览器那边的任务也收掉，
        # 否则 Chromium 进程要等自己的 3 分钟超时才退出。
        await browser.cancel(session)


async def dashen_install_browser(plugin, event: AstrMessageEvent):
    """`ow 安装浏览器`：真正装一套插件自己的 playwright + Chromium（复用别人的不算装好）。"""
    installer = getattr(plugin, "browser_installer", None)
    if installer is None:
        yield event.plain_result("❌ 浏览器安装器未初始化，请重载插件后再试")
        return
    if installer.own_ready:
        yield event.plain_result(
            "✅ 插件自己的浏览器已经装好，不用重复装。\n"
            f"状态：{installer.status_text()}\n"
            "直接发「ow 扫码」就能取回凭据。"
        )
        return

    yield event.plain_result(_INSTALLING_HINT)
    ok, message = await installer.install()
    if ok:
        yield event.plain_result(
            f"✅ {message}\n现在发「ow 扫码」，扫完我就能把 role_id 和 token 都给你。"
        )
    else:
        yield event.plain_result(
            f"❌ 安装失败：{message}\n"
            "可以重发「ow 安装浏览器」续装（已下载的部分会复用）。"
        )


async def dashen_browser_status(plugin, event: AstrMessageEvent):
    """`ow 浏览器状态`：看一眼装没装、装到哪一步。"""
    installer = getattr(plugin, "browser_installer", None)
    if installer is None:
        yield event.plain_result("❌ 浏览器安装器未初始化，请重载插件后再试")
        return
    lines = [f"🌐 扫码用浏览器：{installer.status_text()}"]
    if installer.stage == "failed" and installer.last_error:
        lines.append(f"上次失败原因：{installer.last_error[:200]}")
    if not installer.is_ready:
        lines.append("现在没有可用的浏览器：发「ow 安装浏览器」（约 750 MB，需要几分钟）")
    elif not installer.own_ready:
        lines.append("现在用的是现成浏览器；想要插件自己的一套，发「ow 安装浏览器」")
    yield event.plain_result(_text(plugin, event, "\n".join(lines)))


async def dashen_scan(plugin, event: AstrMessageEvent):
    """`ow 扫码`：出码 → 扫码 → 服务端浏览器里换出 role_id 与 token。"""
    user_key = plugin._user_key(event)
    browser = getattr(plugin, "browser_login", None)
    installer = getattr(plugin, "browser_installer", None)

    if browser is None:
        yield event.plain_result("❌ 扫码登录启动失败：登录服务未初始化，请重载插件后再试")
        return
    if installer is not None and not installer.is_ready:
        yield event.plain_result(
            "❌ 扫码登录启动失败：现在没有可用的浏览器，扫码换 token 需要它。\n"
            "发「ow 安装浏览器」准备一个（有现成的会复用，没有才下载约 750 MB）。\n"
            f"当前状态：{installer.status_text()}"
        )
        return

    # 同一用户重发：只取消他自己上一次的监听（别人的扫码不能受影响）
    old_task = _login_tasks(plugin).get(user_key)
    if old_task is not None and not old_task.done():
        old_task.cancel()

    try:
        session = await browser.start(user_key)
    except BrowserUnavailable as exc:
        yield event.plain_result(
            f"❌ 扫码登录启动失败：{exc}\n发「ow 安装浏览器」装一下（约 750 MB），装完再扫码。"
        )
        return
    except BrowserLoginFailed as exc:
        logger.warning(f"[astrbot_plugin_overwatch_stats] 浏览器扫码失败: {exc}")
        lines = [f"❌ 扫码登录启动失败：{exc}"]
        if installer is not None and not installer.own_ready:
            lines.append(
                "现在用的是现成浏览器，可能和 playwright 的版本对不上；"
                "要是反复失败，发「ow 安装浏览器」装一套自己的再试。"
            )
        lines.append("也可以重发「ow 扫码」再试。")
        yield event.plain_result("\n".join(lines))
        return

    if session.qr_bytes:
        # 复用统一的图片发送出口：QQ 官方「图片改用链接发送」等平台差异都已处理。
        async for r in plugin._send_image_result(event, session.qr_bytes, '扫码'):
            yield r
    yield event.plain_result(
        _text(
            plugin,
            event,
            "用网易大神 App 扫码登录",
        )
    )
    task = asyncio.create_task(_watch_browser(plugin, event, browser, session))
    _hold_task(plugin, user_key, task)
