"""adapter.send / send_or_update_status 的回退路径：不允许退回官方纯文本。

背景：goal 自动继续、后台轮次、计划任务这类轮次**没有入站消息**，
`HERMES_SESSION_MESSAGE_ID` 为空，`cards.interim()` 找不到可关联的卡片。
此前这两条路径直接 `super().send()`，于是消息在聊天里是普通 text，
和插件其余输出长得不一样——用户据此判断"插件没生效"。
（实测 mini-wiki 的 goal 模式：8 条 text 消息全部出自这两条回退。）
"""

from __future__ import annotations

import sys
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

# 测试环境里没有 Hermes 的插件命名空间，而 adapter.py 顶层要
# `from hermes_plugins.feishu import adapter as builtin`（Hermes >= 0.23.6 的路径，
# 旧版回退到 plugins.platforms.feishu）。注入最小 stub，让 send() 的分支逻辑可测；
# 真实运行时由网关提供该模块。
if "hermes_plugins" not in sys.modules:
    _pkg = types.ModuleType("hermes_plugins")
    _feishu = types.ModuleType("hermes_plugins.feishu")
    _adapter = types.ModuleType("hermes_plugins.feishu.adapter")
    class _StubFeishuAdapter:
        """最小替身：adapter.py 会 super().__init__(config)，并可能回落到 super().send()。"""

        def __init__(self, config) -> None:
            self.config = config
            # 真实基类的 __init__ 会从 config 解出这些；adapter 在 super() 之后读它们。
            self._app_id = "stub-app"
            self._app_secret = "stub-secret"
            self._domain_name = "feishu"

        async def send(self, *args, **kwargs):
            from gateway.platforms.base import SendResult

            return SendResult(success=True, message_id="om_plain")

    _adapter.FeishuAdapter = _StubFeishuAdapter
    _adapter.feishu_deps_present = lambda: True
    _adapter.check_feishu_requirements = lambda: True
    _adapter.interactive_setup = lambda *a, **k: None
    _adapter._apply_yaml_config = lambda cfg: cfg
    _feishu.adapter = _adapter
    _pkg.feishu = _feishu
    sys.modules["hermes_plugins"] = _pkg
    sys.modules["hermes_plugins.feishu"] = _feishu
    sys.modules["hermes_plugins.feishu.adapter"] = _adapter

from hermes_lark_streaming.adapter import FeishuStreamingAdapter
from hermes_lark_streaming.feishu import FeishuClient
from gateway.platforms.base import SendResult  # type: ignore[import-not-found]


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    # adapter.__init__ 里是 Platform(PLATFORM)；本地没有网关，枚举里没有 'feishu'
    # （插件正是注册它的那一方），所以放行这个查表：测试不关心平台枚举本身。
    import hermes_lark_streaming.adapter as adapter_mod

    monkeypatch.setattr(adapter_mod, "Platform", lambda value: value)
    # __init__ 需要的是 Hermes 的 PlatformConfig（它读 config.extra），
    # 不是插件自己的 Config —— 后者没有 extra 字段。
    inst = FeishuStreamingAdapter(SimpleNamespace(extra={}))
    client = MagicMock(spec=FeishuClient)
    client.send_card_to_chat = AsyncMock(return_value="om_card")
    inst.cards._client = client
    return inst


@pytest.mark.asyncio
async def test_interim_send_without_session_message_id_uses_a_card(adapter, monkeypatch):
    """没有 source_id（goal/后台轮次）时，interim 消息仍以卡片发出，而不是官方纯文本."""
    monkeypatch.setattr("hermes_lark_streaming.adapter.get_session_env", lambda _k: "")

    result = await adapter.send(
        "oc_chat", "这轮固定同一批信号，只比较三种入场方式。", metadata={"_interim_send": True},
    )

    assert result.success, result
    adapter.cards._client.send_card_to_chat.assert_awaited_once()
    card = adapter.cards._client.send_card_to_chat.call_args.args[1]
    assert card["schema"] == "2.0"
    assert "三种入场方式" in str(card)


@pytest.mark.asyncio
async def test_status_update_uses_a_card(adapter):
    """状态心跳（⏳ Working — N min）也走插件渲染，不退回官方纯文本."""
    result = await adapter.send_or_update_status("oc_chat", "heartbeat", "⏳ Working — 6 min")

    assert result.success, result
    adapter.cards._client.send_card_to_chat.assert_awaited_once()
    card = adapter.cards._client.send_card_to_chat.call_args.args[1]
    assert "Working" in str(card)


@pytest.mark.asyncio
async def test_empty_content_still_goes_to_the_plain_path(adapter):
    """空内容仍然走官方路径：没有内容可渲染，发一张空卡没有意义."""
    result = await adapter.send("oc_chat", "   ", metadata={})

    assert isinstance(result, SendResult)
    adapter.cards._client.send_card_to_chat.assert_not_awaited()


@pytest.mark.asyncio
async def test_status_update_merges_into_the_thinking_panel(adapter, monkeypatch):
    """有可关联轮次时，状态心跳并入思考面板，而不是另发一张卡片.

    实测现象：心跳与 Provider 重试提示各自独立成卡，"溢出"在思考面板外面，
    看起来像思考内容漏了。
    """
    monkeypatch.setattr("hermes_lark_streaming.adapter.get_session_env", lambda _k: "om_source")
    adapter.cards.interim = AsyncMock(return_value="om_card")

    result = await adapter.send_or_update_status("oc_chat", "heartbeat", "⏳ Working — 6 min")

    assert result.success, result
    adapter.cards.interim.assert_awaited_once()
    adapter.cards._client.send_card_to_chat.assert_not_awaited()


@pytest.mark.asyncio
async def test_status_update_falls_back_to_a_card_without_a_turn(adapter, monkeypatch):
    """没有可关联轮次（goal/后台）时退回静态卡片，而不是官方纯文本."""
    monkeypatch.setattr("hermes_lark_streaming.adapter.get_session_env", lambda _k: "")
    adapter.cards.interim = AsyncMock(return_value=None)

    result = await adapter.send_or_update_status("oc_chat", "heartbeat", "⏳ Working — 6 min")

    assert result.success, result
    adapter.cards.interim.assert_not_awaited()
    adapter.cards._client.send_card_to_chat.assert_awaited_once()
