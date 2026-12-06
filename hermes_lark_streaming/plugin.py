"""Hermes >= 0.22.0 的正式平台注册入口."""

from __future__ import annotations

import re
from typing import Any

from .config import PLATFORM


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


def _load_builtin_feishu() -> tuple[Any, Any]:
    """Locate the official Feishu platform and return ``(adapter_module, platform_kwargs_fn)``.

    Hermes 0.23.6 moved Feishu out of core into the ``feishu`` plugin, which the loader
    imports as ``hermes_plugins.feishu``. Two things changed for us:

    * the old module path ``plugins.platforms.feishu`` is gone, so importing it raised
      ``ModuleNotFoundError: No module named 'plugins.platforms.feishu'`` and the plugin
      silently failed to load;
    * the old ``adapter.register(ctx)`` hook that let a caller inject its own
      ``register_platform`` is gone too — registration now lives in ``register.register()``
      and builds its payload via ``platform_kwargs()``.

    Older Hermes still ships Feishu in core, so keep that path working: return
    ``platform_kwargs_fn=None`` there and let the caller use the injected-register flow.
    """
    try:
        from hermes_plugins.feishu import adapter as builtin_adapter

        try:
            from hermes_plugins.feishu.register import platform_kwargs

            return builtin_adapter, platform_kwargs
        except ImportError:
            # New module layout but no platform_kwargs(): fall back to the old
            # injected-register flow if the adapter still offers one.
            return builtin_adapter, None
    except ImportError:
        from plugins.platforms.feishu import adapter as builtin_adapter

        return builtin_adapter, None


def register(ctx: Any) -> None:
    check_host()
    builtin, platform_kwargs_fn = _load_builtin_feishu()

    from .adapter import FeishuStreamingAdapter
    from .hooks import (
        observe_end,
        observe_reasoning,
        observe_start,
        observe_tool_end,
        observe_tool_start,
        observe_usage,
    )
    from .sender import standalone_send

    if platform_kwargs_fn is not None:
        # Hermes >= 0.23.6: Feishu moved out of core into the official plugin,
        # which now exposes its registration payload through
        # ``register.platform_kwargs()``. Reuse every field it computes (setup,
        # deps check, env bridging, target validation, cron env var) and swap
        # only the two we exist to replace: presentation and offline send.
        kwargs = dict(platform_kwargs_fn())
        kwargs["name"] = PLATFORM
        kwargs["adapter_factory"] = FeishuStreamingAdapter
        kwargs["standalone_sender_fn"] = standalone_send
        ctx.register_platform(**kwargs)
    else:
        # Hermes < 0.23.6: core still shipped Feishu, and the built-in
        # ``register()`` accepted an injected ``register_platform``.
        def register_adapter(**entry: Any) -> None:
            entry.update(name=PLATFORM, adapter_factory=FeishuStreamingAdapter,
                         standalone_sender_fn=standalone_send)
            ctx.register_platform(**entry)

        from types import SimpleNamespace

        builtin.register(SimpleNamespace(register_platform=register_adapter))

    for name, callback in (
        ("on_stream_start", observe_start),
        ("on_stream_delta", observe_reasoning),
        ("pre_tool_call", observe_tool_start),
        ("post_tool_call", observe_tool_end),
        ("post_api_request", observe_usage),
        ("on_session_end", observe_end),
    ):
        ctx.register_hook(name, callback)
