"""bounded hook 的事件（用量/模型）必须仍能定位回所属回合。

Hermes 把 ``post_api_request`` / ``post_tool_call`` 这类钩子放进
``_HOOK_TIMEOUT_BOUNDED_HOOKS``，回调跑在超时保护的工作线程上；在那里读到的会话
contextvars 会退化，hook 取到的 source_id 变成 payload 的 ``turn_id``，而建卡用的是
message id。两者对不上时，完成态卡片的页脚会整块缺数据——实测只剩本地计算的
status / elapsed，model / context / tokens 三个字段全空。
"""

from __future__ import annotations

import pytest


class _StubClient:
    def __init__(self) -> None:
        self.created: list = []

    async def create_card(self, *args, **kwargs):
        self.created.append((args, kwargs))
        return "card_1"

    async def update_card(self, *args, **kwargs):
        return None


def _controller():
    from hermes_lark_streaming.config import Config
    from hermes_lark_streaming.controller import StreamCardController

    return StreamCardController(Config(__import__("pathlib").Path("/tmp")), _StubClient())


def _add_turn(ctrl, key: str, chat_id: str, source_id: str):
    """直接建一个回合；frame() 是 async 且会真的建卡，这里只需要状态。"""
    import asyncio

    from hermes_lark_streaming.controller import Turn
    from hermes_lark_streaming.streaming.session import CardSession

    session = CardSession(source_id, chat_id, asyncio.new_event_loop())
    turn = Turn(session, source_id)
    ctrl.turns[key] = turn
    return turn


def test_find_source_falls_back_to_observer_turn_id():
    """精确匹配失败时，用同步钩子记下的 observer_turn_id 回连同一回合。"""
    ctrl = _controller()
    key = "chat_1"
    turn = _add_turn(ctrl, key, "chat_1", "om_message_id")
    turn.observer_turn_id = "turn-abc"

    # 正常工作线程的 source_id：与建卡值不同，必须仍能命中
    matched = ctrl.find_source("turn-abc")
    assert [k for k, _ in matched] == [key]

    # 精确匹配优先，且无关 id 不会误命中
    assert [k for k, _ in ctrl.find_source("om_message_id")] == [key]
    assert ctrl.find_source("turn-unknown") == []


def test_find_source_does_not_match_empty_turn_id():
    """observer_turn_id 为空时不能乱匹配，否则内容会写进别的回合。"""
    ctrl = _controller()
    _add_turn(ctrl, "chat_1", "chat_1", "om_1")
    assert ctrl.find_source("") == []


def test_dispatch_prefers_payload_platform(monkeypatch):
    """工作线程读不到 contextvars 时，用 payload 里的 platform 判断平台。"""
    captured: list = []

    class _FakeCards:
        def __init__(self, home):
            self._cfg = type("C", (), {"_home": home})()

        async def observe(self, source_id, kind, payload):
            captured.append((source_id, kind))

    class _FakeAdapter:
        def __init__(self, home, loop):
            self.cards = _FakeCards(home)
            self._card_loop = loop

    import asyncio
    from pathlib import Path

    import gateway.session_context as real_context
    import hermes_constants as real_constants

    monkeypatch.setattr(real_context, "get_session_env", lambda name, default="": "")
    monkeypatch.setattr(real_constants, "get_hermes_home", lambda: Path("/tmp").resolve())

    loop = asyncio.new_event_loop()
    monkeypatch.setattr("hermes_lark_streaming.adapter.ACTIVE", {_FakeAdapter(Path("/tmp").resolve(), loop)})

    from hermes_lark_streaming import hooks as hooks_mod

    hooks_mod.observe_usage(platform="feishu", session_id="sess-abc")
    loop.run_until_complete(asyncio.sleep(0.05))
    loop.close()

    assert captured == [("sess-abc", "usage")], captured


def test_dispatch_ignores_other_platform_from_payload(monkeypatch):
    """payload 里的 platform 不是飞书时不进卡片。"""
    captured: list = []
    import gateway.session_context as real_context

    monkeypatch.setattr(real_context, "get_session_env", lambda name, default="": "")
    from hermes_lark_streaming import hooks as hooks_mod

    hooks_mod.observe_usage(platform="telegram", session_id="sess-abc")
    assert captured == []


def test_lookup_by_session_bridges_hook_to_card_turn():
    """1.0 上 hook 的 turn_id 与建卡 uuid 不同源，必须靠 session_key 反查。

    实测对照：hook source_id='20261117_020016_228e7968:202'，
    卡片 turn id='66c474e9-3a03-494e-9de2-…'——两者永远匹配不上。
    """
    ctrl = _controller()
    turn = _add_turn(ctrl, "chat_1", "chat_1", "66c474e9-3a03-494e-9de2-deadbeef0001")
    turn.session.session_key = "agent:main:feishu:dm:oc_abc"

    # payload.session_id 是裸 session id，能反查到建卡用的 source_id
    assert ctrl.lookup_by_session("agent:main:feishu:dm:oc_abc") == turn.source_id
    # 完全不相关的不猜
    assert ctrl.lookup_by_session("agent:main:feishu:dm:oc_other") == ""
    assert ctrl.lookup_by_session("") == ""


def test_lookup_by_session_ignores_closing_turns():
    """正在收尾的回合不能再接事件，否则内容会写进已定稿的卡片。"""
    ctrl = _controller()
    turn = _add_turn(ctrl, "chat_1", "chat_1", "uuid-1")
    turn.session.session_key = "sess-x"
    turn.closing = True
    assert ctrl.lookup_by_session("sess-x") == ""
