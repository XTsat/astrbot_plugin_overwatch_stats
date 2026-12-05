"""英雄资料类指令逻辑：英雄对比。"""
from astrbot.api.event import AstrMessageEvent


async def ow_hero_compare(
    plugin, event: AstrMessageEvent,
    arg1: str = '', arg2: str = '', arg3: str = '', arg4: str = '', arg5: str = '',
):
    """英雄对比：比较两名玩家指定英雄（缺省则各自时长前三）的核心指标。

    参数（可无序）: 玩家1 玩家2 [英雄] [快速/竞技] [赛季号]
    只给一个玩家时，另一位用当前绑定账号补位。
    """
    at_bids, at_err = await plugin._resolve_at_targets(event, '对比')
    if at_err:
        yield plugin._plain_error_result(event, at_err)
        return
    raw_args = plugin._fill_at_bids([arg1, arg2, arg3, arg4, arg5], at_bids)
    positional, kw = plugin._extract_keywords(raw_args)
    mode = kw.get('game_mode', 'quick')
    players: list[str] = []
    hero = ''
    season = None
    for item in positional:
        if item.isdigit() and season is None:
            season = int(item)
        elif '#' in item or '＃' in item:
            if len(players) < 2:
                players.append(item)
        elif not hero:
            hero = item

    if len(players) == 1:
        bound_id = await plugin._get_self_bnet_id(event) or ''
        if bound_id:
            players = [bound_id, players[0]]

    if len(players) < 2:
        _gate = await plugin._maintenance_gate(event)
        if _gate:
            yield _gate
            return
        yield plugin._plain_error_result(
            event,
            '❌ 请输入两名玩家的战网ID，如：英雄对比 PlayerA#1234 PlayerB#5678 安娜\n'
            '第二个ID省略时默认与自己（需先绑定）对比；可选附加 英雄名 / 快速·竞技 / 赛季号',
        )
        return

    payload = {'player1': players[0], 'player2': players[1], 'mode': mode}
    if hero:
        payload['hero'] = hero
    if season is not None:
        payload['season'] = season

    mode_label = '快速' if mode == 'quick' else '竞技'
    detail = f'【{hero}】' if hero else '（双方时长前三英雄）'
    extra_hint = f'，赛季 S{season}' if season is not None else ''
    status_text, prompt_token, _maintenance_stop = await plugin._prepare_business_status_prompt(
        event,
        f'⚖️ 正在对比 {players[0]} 与 {players[1]} 的{detail}{mode_label}英雄数据{extra_hint}，'
        f'可用参数：玩家1 玩家2 英雄 模式 赛季',
    )
    if status_text:
        yield event.plain_result(status_text)
    if _maintenance_stop:
        return
    success = False
    err_code = ''
    try:
        img_bytes, error_data, err_code = await plugin._fetch_image('/dashen-hero-compare/image', payload)
        if img_bytes:
            success = True
            async for r in plugin._send_image_result(event, img_bytes, '英雄对比'):
                yield r
        else:
            err_msg = error_data.get('message') if error_data else '无法获取英雄对比数据，请检查两个ID是否输入正确。'
            if err_msg and 'Could not resolve customerToken' in err_msg:
                yield plugin._plain_error_result(event, plugin._id_resolve_err('英雄对比失败'))
            else:
                yield plugin._plain_error_result(event, f'❌ {err_msg}')
    finally:
        await plugin._finalize_business_status_prompt(prompt_token, success, cmd_name='英雄对比', error_code=err_code)


async def ow_hero_wiki(plugin, event: AstrMessageEvent, hero: str = '', question: str = ''):
    """英雄维基：查询英雄的机制/玩法资料图，可附带一个具体问题。

    上游 `ow-hero-wiki` 需要英雄名（中文/英文均可）；question 可选，给了就让
    后端针对该问题组织答案，不给则出通用资料卡。
    """
    hero = (hero or '').strip()
    question = (question or '').strip()
    if not hero:
        _gate = await plugin._maintenance_gate(event)
        if _gate:
            yield _gate
            return
        yield plugin._plain_error_result(
            event,
            '❌ 请输入英雄名称，如：ow 百科 安娜\n也可以再带一个问题，如：ow 百科 安娜 怎么玩',
        )
        return

    status_text, prompt_token, _maintenance_stop = await plugin._prepare_business_status_prompt(
        event, f'📖 正在查询 {hero} 的英雄资料{"：" + question if question else ""}'
    )
    if status_text:
        yield event.plain_result(status_text)
    if _maintenance_stop:
        return
    payload = {'hero': hero}
    if question:
        payload['question'] = question
    success = False
    err_code = ''
    try:
        img_bytes, error_data, err_code = await plugin._fetch_image('/ow-hero-wiki/image', payload)
        if img_bytes:
            success = True
            async for r in plugin._send_image_result(event, img_bytes, '英雄百科'):
                yield r
        else:
            err_msg = error_data.get('message') if error_data else f'未能找到英雄【{hero}】的资料。'
            yield plugin._plain_error_result(event, f'❌ {err_msg}')
    finally:
        await plugin._finalize_business_status_prompt(prompt_token, success, cmd_name='英雄百科', error_code=err_code)
