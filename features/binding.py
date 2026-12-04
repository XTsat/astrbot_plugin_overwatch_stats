"""绑定相关指令逻辑。"""
import asyncio

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent


def _split_umo(umo: str) -> tuple[str, str, str]:
    """拆 AstrBot 的会话标识 `<机器人>:<会话类型>:<会话ID>`，例如 default:GroupMessage:2841601093。

    机器人渠道（第一段）是「这条绑定从哪个机器人/适配实例来的」，会话类型用来说明是群还是私聊。
    """
    parts = str(umo or '').split(':', 2)
    bot_id = parts[0].strip() if parts else ''
    session_type = parts[1].strip() if len(parts) > 1 else ''
    session_id = parts[2].strip() if len(parts) > 2 else ''
    return bot_id, session_type, session_id


def _clean_group_id(raw: str) -> str:
    """群号只留纯 ID：个别适配器会把整个会话标识塞进 group_id，那种值不能直接进绑定表。"""
    value = str(raw or '').strip()
    if ':' in value:
        value = value.split(':')[-1].strip()
    return value


def _bind_context(plugin, event: AstrMessageEvent) -> dict:
    """绑定发生时顺手记下的上下文：谁（昵称）、在哪个群、哪个平台、哪个机器人渠道。

    只用于面板展示与运维排查，取不到就留空——不能因为拿不到昵称就让绑定失败。
    """
    sender_name = ''
    try:
        sender_name = str(event.get_sender_name() or '')
    except Exception as e:
        logger.warning(f'[astrbot_plugin_overwatch_stats] 读取发送者昵称失败: {e}')
    platform = ''
    try:
        platform = str(event.get_platform_name() or '')
    except Exception as e:
        logger.warning(f'[astrbot_plugin_overwatch_stats] 读取平台名失败: {e}')
    session = ''
    try:
        session = str(getattr(event, 'unified_msg_origin', '') or '')
    except Exception as e:
        logger.warning(f'[astrbot_plugin_overwatch_stats] 读取会话标识失败: {e}')
    bot_id, session_type, session_id = _split_umo(session)
    group_id = ''
    try:
        group_id = _clean_group_id(str(plugin._get_group_id(event) or ''))
    except Exception as e:
        logger.warning(f'[astrbot_plugin_overwatch_stats] 读取群号失败: {e}')
    if not group_id and session_type.lower().startswith('group'):
        group_id = session_id
    return {
        'sender_name': sender_name,
        'group_id': group_id,
        'platform': platform,
        'bot_id': bot_id,
        'session': session,
    }


async def dashen_bind(plugin, event: AstrMessageEvent, bnet_id: str):
    """绑定战网账号，格式：ow 绑定 Player#12345。"""
    CMD = '绑定'
    user_id = event.get_sender_id()
    new_bind_id = bnet_id.strip().lstrip('@')
    nickname = plugin._get_bot_nickname(event)
    if nickname and new_bind_id.lower().startswith(nickname.lower()):
        new_bind_id = new_bind_id[len(nickname):]
    if not new_bind_id or ('#' not in new_bind_id and '＃' not in new_bind_id):
        yield plugin._plain_error_result(event, '❌ 绑定失败！请输入规范战网 ID，严格区分大小写\n格式：ow 绑定 战网ID，示例：ow 绑定 Player#12345')
        if plugin.monitor:
            asyncio.ensure_future(plugin.monitor.record_command(CMD, False))
        return
    existing = [a['bnet_id'] for a in await plugin._user_accounts(user_id)]
    limit = int(getattr(plugin, 'MAX_BIND_ACCOUNTS', 5) or 5)
    already = new_bind_id in existing
    if not already and len(existing) >= limit:
        yield plugin._plain_error_result(
            event,
            f'❌ 账号已达上限 {limit} 个。\n'
            f'先发「ow 账号 删 序号」删掉一个，再绑新的；「ow 账号」可看当前列表。',
        )
        if plugin.monitor:
            asyncio.ensure_future(plugin.monitor.record_command(CMD, False))
        return

    await plugin._set_user_bind_id(user_id, new_bind_id, **_bind_context(plugin, event))
    if plugin.monitor:
        asyncio.ensure_future(plugin.monitor.record_command(CMD, True))
    total = len(existing) + (0 if already else 1)
    if not existing:
        yield event.plain_result(f'✅ 绑定成功！关联战网账号【{new_bind_id}】')
    elif already:
        yield event.plain_result(f'✅ 已切换到【{new_bind_id}】（你绑过的账号，共 {total} 个）')
    else:
        yield event.plain_result(
            f'✅ 已新增并切换到【{new_bind_id}】（共 {total} 个账号）\n'
            f'切换用「ow 账号 序号」，列表用「ow 账号」。'
        )
