"""绑定相关指令逻辑。"""
import asyncio

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent


def _bind_context(plugin, event: AstrMessageEvent) -> dict:
    """绑定发生时顺手记下的上下文：谁（昵称）、在哪个群、哪个平台。

    只用于面板展示与运维排查，取不到就留空——不能因为拿不到昵称就让绑定失败。
    """
    sender_name = ''
    try:
        sender_name = str(event.get_sender_name() or '')
    except Exception as e:
        logger.warning(f'[astrbot_plugin_overwatch_stats] 读取发送者昵称失败: {e}')
    group_id = ''
    try:
        group_id = str(plugin._get_group_id(event) or '')
    except Exception as e:
        logger.warning(f'[astrbot_plugin_overwatch_stats] 读取群号失败: {e}')
    platform = ''
    try:
        platform = str(event.get_platform_name() or '')
    except Exception as e:
        logger.warning(f'[astrbot_plugin_overwatch_stats] 读取平台名失败: {e}')
    return {'sender_name': sender_name, 'group_id': group_id, 'platform': platform}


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
    old_bind_id = await plugin._get_user_bind_id(user_id)
    await plugin._set_user_bind_id(user_id, new_bind_id, **_bind_context(plugin, event))
    if plugin.monitor:
        asyncio.ensure_future(plugin.monitor.record_command(CMD, True))
    if not old_bind_id:
        yield event.plain_result(f'✅ 绑定成功！关联战网账号【{new_bind_id}】')
    else:
        yield event.plain_result(f'✅ 更新绑定成功！已将您的战网账号从【{old_bind_id}】更新为【{new_bind_id}】')
