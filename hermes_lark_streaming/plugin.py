"""Hermes >= 0.22.0 的正式平台注册入口."""

from __future__ import annotations

import logging
import re
from typing import Any

from .config import PLATFORM

_LOGGER = logging.getLogger(__name__)

# 官方 Feishu 适配器模块（它的导入链里有 lark_oapi）。
# 刻意延迟到首次真正需要时才 import —— 原因见 _load_builtin()。
_BUILTIN: Any = None


def _load_builtin() -> Any:
    """按需加载官方 Feishu 适配器模块并缓存。

    Hermes 给每个插件的 ``import + register()`` 只有 ``plugins.load_timeout_seconds``
    的预算（默认 10s）。官方 feishu 插件是 bundled 来源、适配器惰性加载，不占这份预算；
    本插件是 git 来源，全部代码都在预算内跑。而 ``lark_oapi`` 在 Windows 上首次 import
    就要 10-14 秒（10728 个 .py 文件逐个过 Defender 实时扫描），于是插件加载必然超时。

    超时的后果不是"慢"，而是**静默失效**：Hermes 会把随后的 register_platform() 与所有
    register_hook() 当作无效调用丢弃，日志只留一行
    ``called register_platform() after its load timed out; ignored``，
    平台照旧由官方适配器接管 —— 看起来插件已启用，实际一条消息都不走卡片。

    所以 register() 只登记工厂与包装函数，真正的 import 推迟到首次校验/连接时发生，
    那时已经不在加载超时窗口内。
    """
    global _BUILTIN
    if _BUILTIN is None:
        try:
            # Hermes >= 0.23.6：飞书移出内核，按插件导入。
            from hermes_plugins.feishu import adapter as builtin
        except ImportError:  # Hermes < 0.23.6：仍在内核里。
            from plugins.platforms.feishu import adapter as builtin
        _BUILTIN = builtin
    return _BUILTIN


def _make_adapter(config: Any) -> Any:
    """adapter_factory：首次建连时才导入适配器类（它同样会拉起 lark_oapi）。"""
    from .adapter import FeishuStreamingAdapter

    return FeishuStreamingAdapter(config)


def _deps_present() -> bool:
    """check_fn：官方插件报告的依赖探测（惰性）。"""
    return bool(_load_builtin().feishu_deps_present())


def _ensure_deps() -> bool:
    """ensure_deps_fn：按需安装依赖（惰性）。"""
    return bool(_load_builtin().check_feishu_requirements())


def _setup(*args: Any, **kwargs: Any) -> Any:
    """setup_fn：交互式配置（惰性）。"""
    return _load_builtin().interactive_setup(*args, **kwargs)


def _apply_yaml(config: Any) -> Any:
    """apply_yaml_config_fn（惰性）。"""
    return _load_builtin()._apply_yaml_config(config)


def check_host() -> None:
    from hermes_cli import plugins
    from hermes_cli.version_info import get_version_info

    from .__main__ import legacy_files

    legacy = legacy_files()
    if legacy:
        raise RuntimeError(
            f"Old injections detected in {', '.join(legacy)}; uninstall them with the OLD plugin release first"
        )
    version = get_version_info().base_version
    match = re.match(r"v?(\d+)\.(\d+)\.(\d+)", version)
    if match and tuple(map(int, match.groups())) < (0, 22, 0):
        raise RuntimeError("hermes-lark-streaming requires Hermes >= 0.22.0")
    required = {
        "on_stream_start", "on_stream_delta", "pre_tool_call", "post_tool_call", "post_api_request", "on_session_end",
    }
    if not required <= plugins.VALID_HOOKS or not hasattr(plugins.PluginContext, "register_platform"):
        raise RuntimeError("Hermes native platform/stream hooks unavailable; Hermes >= 0.22.0 required")


def register(ctx: Any) -> None:
    check_host()

    from .hooks import (
        observe_end,
        observe_reasoning,
        observe_start,
        observe_tool_end,
        observe_tool_start,
        observe_usage,
    )
    from .sender import standalone_send

    def configured(config: Any) -> bool:
        settings = _load_builtin().FeishuAdapter._load_settings(config.extra or {})
        return bool(settings.app_id and settings.app_secret)

    # 证据日志：同名注册靠 last-writer-wins，是否真的覆盖了官方适配器，
    # 只能从 agent.log 的这行确认。别删——排查"消息没走卡片"时它是第一手证据。
    # 注意别在这里碰 FeishuStreamingAdapter.__name__，那会把 lark_oapi 拉进加载窗口。
    _LOGGER.info(
        "register(): platform=%r adapter=FeishuStreamingAdapter — same-name registration overrides the "
        "official feishu adapter (our plugin loads after 'feishu', so we win)",
        PLATFORM,
    )
    ctx.register_platform(
        name=PLATFORM,
        label="Feishu / Lark Streaming Cards",
        adapter_factory=_make_adapter,
        check_fn=_deps_present,
        ensure_deps_fn=_ensure_deps,
        validate_config=configured,
        is_connected=configured,
        required_env=["FEISHU_APP_ID", "FEISHU_APP_SECRET"],
        allowed_users_env="FEISHU_ALLOWED_USERS",
        allow_all_env="FEISHU_ALLOW_ALL_USERS",
        setup_fn=_setup,
        apply_yaml_config_fn=_apply_yaml,
        cron_deliver_env_var="FEISHU_HOME_CHANNEL",
        standalone_sender_fn=standalone_send,
        max_message_length=8000,
        emoji="🪽",
    )
    # Hermes 1.0 把「工具开始」从 `pre_tool_call` 里拆了出来：`pre_tool_call` 退回成策略门
    # （只在审批/守卫环节触发），普通工具调用改由新增的 `on_tool_start` 通知，且它是 fail-open
    # 观察者（`tools/calls.py::_emit_on_tool_start_hook`）。只订阅旧名会让工具面板彻底收不到事件——
    # 实测 1.0 上一整轮工具调用产生 0 个 tool 面板，用户看到的就是「工具和思考没被收进面板」。
    # 两个都订阅：旧名兼容 0.23.x，新名覆盖 1.0+，注册不存在的钩子是无害的空操作。
    for name, callback in (
        ("on_stream_start", observe_start),
        ("on_stream_delta", observe_reasoning),
        ("on_tool_start", observe_tool_start),   # Hermes >= 1.0
        ("pre_tool_call", observe_tool_start),   # Hermes <= 0.23.x
        ("post_tool_call", observe_tool_end),
        ("post_api_request", observe_usage),
        ("on_session_end", observe_end),
    ):
        ctx.register_hook(name, callback)
