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
    # 入站 ID 由官方 contextvars 随观察事件传递
    source_id = get_session_env("HERMES_SESSION_MESSAGE_ID")
    if not source_id:
        # goal 自动继续、后台轮次、计划任务没有入站消息，取不到 message id。
        #
        # 注意：**不能**用 payload 的 `turn_id` 兜底。Hermes 1.0 里它形如
        # `20261117_020016_228e7968:202`（session_id:iteration，见
        # agent/stream_delivery.py::_stream_hook_base_payload），而建卡用的是 stream consumer
        # 自己的 `uuid4()`（gateway/stream_consumer.py）。两者是不同的命名空间，实测对照：
        #   hook  source_id = '20261117_020016_228e7968:202'
        #   卡片  turn id    = '66c474e9-3a03-494e-9de2-...'
        # 所以靠它永远匹配不上——现象就是"卡片在、正文在流，工具/思考面板全无、页脚缺
        # model/context/tokens"。真正的桥是 session_key：建卡时记下 turn id，这里用
        # session_id 反查（controller.lookup_by_session）。
        source_id = str(payload.get("session_id") or "") or get_session_env("HERMES_SESSION_KEY")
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
