"""账号管理：一个用户可绑多个战网账号，手动切换当前使用哪个。

存储形态见 `main.py` 的 `_bind_accounts()`：`{user_id: {accounts: [...], active: "昵称#12345"}}`，
旧格式（纯字符串 / 单账号字典）读路径全兼容，第一次写回时自动升级成列表。

只做「一人多号、手动切换」，不做「一号多人共用」——后者要改主键语义，牵动 20 处读点。
"""
import asyncio

from astrbot.api.event import AstrMessageEvent

_CMD = '账号'
_DELETE_WORDS = ('删', '删除', '解绑')


def _format_accounts(plugin, accounts: list[dict]) -> str:
    """账号列表文案：序号 + 战网 ID + 当前标记 + 首次绑定时间。"""
    if not accounts:
        return ('你还没有绑定战网账号。\n'
                '绑定：ow 绑定 昵称#12345（严格区分大小写）\n'
                '绑定后可以再绑第二个，用「ow 账号 2」切换。')
    lines = ['🗂 我的账号']
    for index, account in enumerate(accounts, 1):
        mark = ' ← 当前' if account.get('is_active') else ''
        dashen = '　🎮大神已登录' if str(account.get('role_id') or '').strip() else ''
        lines.append(f'  {index}. {account["bnet_id"]}{mark}{dashen}')
        bound_at = str(account.get('bound_at') or '')
        if bound_at:
            lines.append(f'       └ 绑定于 {bound_at[:16].replace("T", " ")}')
    lines.append('')
    lines.append(f'切换：ow {_CMD} 序号　删除：ow {_CMD} 删 序号　新增：ow 绑定 昵称#12345')
    limit = int(getattr(plugin, 'MAX_BIND_ACCOUNTS', 5) or 5)
    if len(accounts) < limit:
        lines.append(f'最多可绑 {limit} 个，已绑 {len(accounts)} 个。')
    else:
        lines.append(f'已达上限 {limit} 个，新增前先删一个。')
    return '\n'.join(lines)


async def dashen_account(plugin, event: AstrMessageEvent, args: str = ''):
    """账号列表 / 切换 / 删除，格式：ow 账号 [序号 | 删 序号]。"""
    user_id = str(event.get_sender_id())
    raw = (args or '').strip()

    if not raw:
        accounts = await plugin._user_accounts(user_id)
        if plugin.monitor:
            asyncio.ensure_future(plugin.monitor.record_command(_CMD, True))
        yield event.plain_result(_format_accounts(plugin, accounts))
        return

    parts = raw.split()
    want_delete = bool(parts) and parts[0] in _DELETE_WORDS
    selector = parts[-1] if parts else ''

    if want_delete:
        removed, error = await plugin._remove_user_account(user_id, selector)
        if plugin.monitor:
            asyncio.ensure_future(plugin.monitor.record_command(_CMD, not error))
        if error:
            yield plugin._plain_error_result(event, error if error.startswith('❌') else f'❌ {error}')
            return
        left = await plugin._user_accounts(user_id)
        current = next((a['bnet_id'] for a in left if a.get('is_active')), '')
        tail = f'\n当前账号：{current}' if current else '\n已没有绑定账号。'
        yield event.plain_result(f'✅ 已删除账号【{removed["bnet_id"]}】{tail}')
        return

    switched, error = await plugin._switch_user_account(user_id, selector)
    if plugin.monitor:
        asyncio.ensure_future(plugin.monitor.record_command(_CMD, not error))
    if error:
        yield plugin._plain_error_result(event, error if error.startswith('❌') else f'❌ {error}')
        return
    yield event.plain_result(f'✅ 已切换到【{switched["bnet_id"]}】，后续查询默认用它')
