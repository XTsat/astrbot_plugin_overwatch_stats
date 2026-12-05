"""对局上下文：记住「该用户刚拉过最近对局」（列表或某一局的详情）。

用途：群里 @机器人 后直接发数字 `1~20` 出单局详情——这是一条**快捷方式**，
不是无条件的数字劫持：只有 5 分钟内真的拉过对局，数字才会被当成序号。
理由：`@机器人` 之后回一个数字，既可能是别的插件抛出的选项（「回复 1/2/3」）、
也可能是宿主大模型的对话，本插件没有上下文时插进去回一张战绩图是纯噪声，
还会把事件停下来让别的插件收不到这条消息。

内存约束（长期运行不能无限堆积）：
- 纯内存 + TTL，不落盘；
- 条目数上限，达到上限先清过期、再淘汰最早到期的一条；
- 使用 monotonic 时钟，避免系统时间被调整导致条目提前/延后失效；
- 插件卸载时由调用方 clear()。
"""

from __future__ import annotations

import time
from typing import Callable

DEFAULT_TTL_SECONDS = 300.0
DEFAULT_MAX_ENTRIES = 512


class MatchContextService:
    """按用户记录「最近一次拉对局」的时刻，带 TTL 与容量上限。"""

    def __init__(
        self,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._ttl = max(1.0, float(ttl_seconds))
        self._max_entries = max(1, int(max_entries))
        self._clock = clock or time.monotonic
        self._entries: dict[str, float] = {}

    def __len__(self) -> int:
        return len(self._entries)

    def remember(self, key: str) -> None:
        """记录（或刷新）该用户刚拉过对局，TTL 从现在开始重新计时。"""
        if not key:
            return
        now = self._clock()
        if key not in self._entries and len(self._entries) >= self._max_entries:
            self._prune(now)
            if len(self._entries) >= self._max_entries:
                self._evict_soonest()
        self._entries[key] = now + self._ttl

    def is_active(self, key: str) -> bool:
        """该用户在 TTL 内是否拉过对局（过期条目顺手删除）。"""
        if not key:
            return False
        deadline = self._entries.get(key)
        if deadline is None:
            return False
        if deadline <= self._clock():
            self._entries.pop(key, None)
            return False
        return True

    def forget(self, key: str) -> None:
        """清除该用户的对局上下文。"""
        if key:
            self._entries.pop(key, None)

    def clear(self) -> None:
        """清空全部条目（插件卸载时调用，释放内存）。"""
        self._entries.clear()

    def prune(self) -> int:
        """主动清理过期条目，返回清理数量。"""
        return self._prune(self._clock())

    def _prune(self, now: float) -> int:
        expired = [k for k, deadline in self._entries.items() if deadline <= now]
        for k in expired:
            self._entries.pop(k, None)
        return len(expired)

    def _evict_soonest(self) -> None:
        if not self._entries:
            return
        soonest = min(self._entries, key=lambda k: self._entries[k])
        self._entries.pop(soonest, None)
