"""hooks 的 source_id 兜底：goal / 后台轮次也要能把事件送进卡片。

背景：goal 自动继续这类轮次没有入站消息，`HERMES_SESSION_MESSAGE_ID` 为空。
`adapter.send_stream_frame` 建卡时用 `message_id or reply_to or turn_id` 兜底，
hook 若在这里直接 return，就会出现"卡片建得出来、answer 也在流，工具/思考面板
却永远填不进去"——实测 mini-wiki 的 goal 轮次整轮工具调用，卡片停在 seq=4。
"""

from __future__ import annotations

import sys
import types

import pytest


def _stub_env(monkeypatch, *, platform: str, message_id: str) -> None:
    """把 get_session_env 换成受控实现。

    只替换 `gateway.session_context` 这一个子模块——连 `gateway` 包一起覆盖会把
    `gateway.config` 等真实子模块弄坏（adapter.py 顶层就要 import 它）。
    """
    env = {
        "HERMES_SESSION_PLATFORM": platform,
        "HERMES_SESSION_MESSAGE_ID": message_id,
    }

    import gateway.session_context as real_context

    monkeypatch.setattr(real_context, "get_session_env", lambda key, default="": env.get(key, default))

    import hermes_constants as real_constants

    monkeypatch.setattr(real_constants, "get_hermes_home", lambda: __import__("pathlib").Path("/tmp"))


class _FakeCards:
    def __init__(self, captured, home):
        # _dispatch 会拿 get_hermes_home().resolve() 与 adapter.cards._cfg._home 比对，
        # 所以这里必须用同一个已 resolve 的路径（macOS 上 /tmp -> /private/tmp）。
        self._cfg = types.SimpleNamespace(_home=home)
        self._captured = captured

    async def observe(self, source_id, kind, payload):
        self._captured.append((source_id, kind))


def test_dispatch_uses_session_id_when_there_is_no_inbound_message(monkeypatch):
    """没有 message id 时，用 payload 的 session_id 兜底（不是 turn_id）。

    Hermes 1.0 的 turn_id 是 `<session>:<iteration>`，与建卡用的 stream consumer uuid4()
    不同源，拿它匹配永远失败；session_id 才是能反查回合的桥。
    """
    import asyncio

    captured: list = []
    _stub_env(monkeypatch, platform="feishu", message_id="")

    from hermes_lark_streaming import hooks as hooks_mod
    from hermes_lark_streaming import plugin as plugin_mod

    # ACTIVE 是个 set，放一个可 hash 的假适配器；_dispatch 只会调它的 cards.observe
    class _FakeAdapter:
        def __init__(self, cards, loop):
            self.cards = cards
            self._card_loop = loop

    from pathlib import Path

    loop = asyncio.new_event_loop()
    fake = _FakeAdapter(_FakeCards(captured, Path("/tmp").resolve()), loop)
    monkeypatch.setattr("hermes_lark_streaming.adapter.ACTIVE", {fake})
    monkeypatch.setattr(plugin_mod, "PLATFORM", "feishu", raising=False)

    hooks_mod._dispatch("tool_start", {"session_id": "sess-abc", "tool_call_id": "c1"})
    loop.run_until_complete(asyncio.sleep(0.05))
    loop.close()

    assert captured, "goal 轮次的事件不应被丢弃"
    assert captured[0][0] == "sess-abc", captured
    assert captured[0][1] == "tool_start"


def test_dispatch_still_drops_events_without_any_identity(monkeypatch):
    """连 session_id / session_key 都没有时才放弃，避免猜错回合."""
    captured: list = []
    _stub_env(monkeypatch, platform="feishu", message_id="")

    from hermes_lark_streaming import hooks as hooks_mod

    hooks_mod._dispatch("tool_start", {})
    assert captured == []


def test_dispatch_ignores_other_platforms(monkeypatch):
    """非飞书平台的事件照旧不进卡片."""
    captured: list = []
    _stub_env(monkeypatch, platform="telegram", message_id="om_x")

    from hermes_lark_streaming import hooks as hooks_mod

    hooks_mod._dispatch("tool_start", {})
    assert captured == []
