"""AstrBot 平台适配器：PlatformPort 的 AstrBot 实现。

这是唯一允许依赖 astrbot 的 core 子模块（适配器职责），
domain / service 层均不直接依赖框架。
"""

from __future__ import annotations

import asyncio
import re
import urllib.parse
from typing import Any

import astrbot.api.message_components as Comp
from astrbot.api import logger
from astrbot.api.all import MessageChain

from .port import PlatformPort

_TAG_INPUT = re.compile(
    r'<qqbot-cmd-input\s+text="([^"]+)"\s+show="([^"]+)"\s+reference="false"\s*/>'
)
_TAG_ENTER = re.compile(r'<qqbot-cmd-enter\s+text="([^"]+)"\s*/>')

# 进度表情：set_msg_emoji_like 目前只有 OneBot(CQHTTP) 协议端提供。
# 开始贴 👍，完成换 OK，失败换敲打——一次点击反馈替代整段文字，不刷屏。
_ONEBOT_PLATFORMS = frozenset({'aiocqhttp'})
_REACTION_TIMEOUT = 5.0
_PROGRESS_REACTIONS = {
    'start': ('76', '1'),
    'done': ('124', '1'),
    'fail': ('38', '1'),
}


class AstrBotPlatformAdapter:
    """把 AstrBot 事件与消息链封装为统一的平台能力。"""

    # ── 场景判定 ──────────────────────────────────────────────

    def is_group_message(self, event: Any) -> bool:
        try:
            if getattr(event, "message_obj", None) and getattr(event.message_obj, "group_id", ""):
                return True
        except Exception:
            pass
        return "GROUP_MESSAGE" in str(getattr(event, "unified_msg_origin", "")).upper()

    def is_qq_official(self, event: Any) -> bool:
        try:
            pn = event.get_platform_name()
            if pn and "qq_official" in str(pn).lower():
                return True
        except Exception:
            pass
        umo = str(getattr(event, "unified_msg_origin", "")).lower()
        if "qq_official" in umo or "qqofficial" in umo:
            return True
        try:
            if getattr(event, "message_obj", None):
                s = str(event.message_obj).lower()
                if "qq_official" in s or "qqofficial" in s:
                    return True
        except Exception:
            pass
        return False

    def is_qq_group_message(self, event: Any) -> bool:
        if not self.is_group_message(event):
            return False
        try:
            platform_name = event.get_platform_name()
            if "qq" in str(platform_name).lower():
                return True
        except Exception:
            pass
        return "qq" in str(getattr(event, "unified_msg_origin", "")).lower()

    def sender_id(self, event: Any) -> str:
        try:
            return str(event.get_sender_id())
        except Exception:
            return ""

    # ── 进度反馈 ──────────────────────────────────────────────

    async def set_progress_reaction(self, event: Any, status: str) -> bool:
        """在触发命令的消息上贴进度表情（start / done / fail）。

        只有 OneBot(CQHTTP) 群聊支持表情回应；私聊、QQ 官方与其它协议端一律返回
        False，由调用方退回文字或按钮提示。贴表情失败不影响业务本身。
        """
        try:
            if str(event.get_platform_name()) not in _ONEBOT_PLATFORMS:
                return False
            if event.is_private_chat():
                return False
        except Exception:
            return False

        reaction = _PROGRESS_REACTIONS.get(status)
        message_id = getattr(getattr(event, 'message_obj', None), 'message_id', None)
        if reaction is None or message_id is None:
            return False
        bot = getattr(event, 'bot', None)
        call_action = getattr(bot, 'call_action', None) or getattr(
            getattr(bot, 'api', None), 'call_action', None
        )
        if not callable(call_action):
            return False

        emoji_id, emoji_type = reaction
        try:
            resp = await asyncio.wait_for(
                call_action(
                    'set_msg_emoji_like',
                    message_id=int(message_id),
                    emoji_id=emoji_id,
                    emoji_type=emoji_type,
                    set=True,
                ),
                timeout=_REACTION_TIMEOUT,
            )
        except Exception as exc:  # 贴表情只是锦上添花
            logger.warning(f'[astrbot_plugin_overwatch_stats] 进度贴表情失败，本次改用文字提示: {exc}')
            return False

        # 部分协议端不抛异常，只在响应里标 failed
        if isinstance(resp, dict) and resp.get('status') == 'failed':
            logger.warning(f'[astrbot_plugin_overwatch_stats] 进度贴表情失败，本次改用文字提示: {resp.get("wording") or resp.get("retcode")}')
            return False
        return True

    # ── 文本格式化 ────────────────────────────────────────────

    def format_text(self, event: Any, text: str, wake_prefix: str = "") -> str:
        """QQ 官方保留并对标签 urlencode；其他平台剥离标签转为纯文本。

        唤醒前缀只补在 QQ 官方标签的 `text` 上：它是用户点击按钮后插进输入框的原文，
        没有前缀发出去就是一条普通消息，AstrBot 不会当指令派发（群里更是毫无反应）。
        `show` 只是展示文案，保持原样。
        """
        if self.is_qq_official(event):
            prefix = (wake_prefix or "").strip()

            def _wake(cmd: str) -> str:
                """给指令文本补唤醒前缀；已带前缀、或纯占位（空白）的保持原样。"""
                if not prefix or not cmd.strip():
                    return cmd
                stripped = cmd.lstrip()
                if stripped.startswith(prefix):
                    return cmd
                return cmd[: len(cmd) - len(stripped)] + prefix + stripped

            text = _TAG_INPUT.sub(
                lambda m: f'<qqbot-cmd-input text="{urllib.parse.quote(_wake(m.group(1)))}" '
                          f'show="{urllib.parse.quote(m.group(2))}" reference="false" />',
                text,
            )
            text = _TAG_ENTER.sub(
                lambda m: f'<qqbot-cmd-enter text="{urllib.parse.quote(_wake(m.group(1)))}" />', text
            )
            return text

        text = _TAG_INPUT.sub(lambda m: m.group(1).strip(), text)
        text = _TAG_ENTER.sub(lambda m: m.group(1).strip(), text)
        return text

    # ── 发送 ──────────────────────────────────────────────────

    def build_at_chain(self, event: Any, text: str) -> MessageChain:
        """构造 @发送者 + 提示文本的消息链。

        QQ 官方机器人需以 markdown 消息类型发送，方能渲染 **加粗** 与可点击指令标签；
        其他平台（onebot/QQNT 等）无 markdown 消息类型，仍用 Plain 发送（标签已被剥离）。

        注意：本方法仅用于「纯文本提示」。按 QQ 官方接口文档，富媒体消息
        （图片等，msg_type=7）不支持 @，故发送图片时不得使用 @ 组件
        ——否则会原样显示为 at 标签文本。
        """
        user_id = self.sender_id(event)
        if self.is_qq_official(event) and hasattr(Comp, "Markdown"):
            return MessageChain([Comp.At(qq=user_id), Comp.Markdown(text)])
        return MessageChain([Comp.At(qq=user_id), Comp.Plain(text)])

    async def send_notice(self, event: Any, text: str, *, timeout: float = 15.0) -> None:
        """以「被动回复」方式 @ 发送者发送提示。

        event.send 以原消息 msg_id 作回复目标，规避群内主动消息所需的 admin 权限；
        包一层超时，避免平台发送阻塞导致后台任务（及其捕获的 event）被长期持有。
        """
        await asyncio.wait_for(event.send(self.build_at_chain(event, text)), timeout=timeout)


# AstrBotPlatformAdapter 实现 PlatformPort 协议（无需继承，避免与 Protocol 的元类冲突）
