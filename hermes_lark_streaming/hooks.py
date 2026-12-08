"""原生观察 Hook：只补充数据，不接管正文投递或 Gateway 控制流."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

_logger = logging.getLogger(__name__)


def _dispatch(kind: str, payload: dict[str, Any]) -> None:
    from gateway.session_context import get_session_env
    from hermes_constants import get_hermes_home

    from .adapter import ACTIVE
    from .plugin import PLATFORM

    # bounded hook（post_api_request / post_tool_call）跑在超时保护的工作线程上，那里可能
    # 读不到会话 contextvars（见 plugins_dispatch._HOOK_TIMEOUT_BOUNDED_HOOKS）。这类事件的
    # payload 自带 platform，优先用它；同步钩子没有该字段时再回落到环境变量。
    platform = str(payload.get("platform") or "") or get_session_env("HERMES_SESSION_PLATFORM")
    if platform != PLATFORM:
        return
    # 入站 ID 由官方 contextvars 随观察事件传递，不使用模型 turn_id 匹配 Gateway UUID
    source_id = get_session_env("HERMES_SESSION_MESSAGE_ID")
    if not source_id:
        # goal 自动继续、后台轮次、计划任务没有入站消息，所以取不到 message id。
        # 但 adapter.send_stream_frame 建卡时用的是 `message_id or reply_to or turn_id`——
        # 这里必须用同一套兜底，否则会出现"卡片建得出来、answer 也在流，工具/思考面板
        # 却永远填不进去"：实测 mini-wiki 的 goal 轮次整轮工具调用，卡片停在 seq=4。
        source_id = str(payload.get("turn_id") or "")
    if not source_id:
        return
    home = get_hermes_home().resolve()
    for adapter in list(ACTIVE):
        if adapter.cards._cfg._home != home:
            continue
        loop = adapter._card_loop
        if loop is None or loop.is_closed():
            continue

        def schedule(target: Any = adapter) -> None:
            task = asyncio.create_task(target.cards.observe(source_id, kind, payload))
            task.add_done_callback(_report)

        loop.call_soon_threadsafe(schedule)


def _report(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception():
        _logger.error("Card observer failed", exc_info=task.exception())


def observe_start(**kwargs: Any) -> None:
    _dispatch("start", kwargs)


def observe_reasoning(**kwargs: Any) -> None:
    if kwargs.get("kind") == "reasoning":
        _dispatch("reasoning", kwargs)


def observe_tool_start(**kwargs: Any) -> None:
    _dispatch("tool_start", kwargs)


def observe_tool_end(**kwargs: Any) -> None:
    _dispatch("tool_end", kwargs)


def observe_usage(**kwargs: Any) -> None:
    _dispatch("usage", kwargs)


def observe_end(**kwargs: Any) -> None:
    _dispatch("end", kwargs)
