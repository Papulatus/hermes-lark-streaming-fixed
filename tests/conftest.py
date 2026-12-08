"""Hermes 集成测试使用独立临时配置，不读取用户的运行配置."""

import pytest


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    from hermes_lark_streaming.streaming import unavailable_guard

    monkeypatch.setattr(unavailable_guard, "_unavailable_cache", {})
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("FEISHU_APP_ID", "test-app")
    monkeypatch.setenv("FEISHU_APP_SECRET", "test-secret")


@pytest.fixture(autouse=True, scope="session")
def _official_feishu_stub():
    """给 adapter.py 的顶层 import 提供官方 feishu 模块的最小替身。

    Hermes >= 0.23.6 把飞书移出内核，插件按 `hermes_plugins.feishu` 导入它；测试环境里
    没有这个包，于是所有 import adapter 的测试都会在收集阶段就失败。替身只保证
    `super().__init__(config)` 与几个被引用的符号存在，行为由各测试自己 mock。
    """
    import sys
    import types

    if "hermes_plugins" not in sys.modules:
        pkg = types.ModuleType("hermes_plugins")
        feishu = types.ModuleType("hermes_plugins.feishu")
        adapter = types.ModuleType("hermes_plugins.feishu.adapter")

        class _StubFeishuAdapter:
            def __init__(self, config) -> None:
                self.config = config
                # 真实基类的 __init__ 会解出这些；adapter 在 super() 之后读它们。
                self._app_id = "stub-app"
                self._app_secret = "stub-secret"
                self._domain_name = "feishu"

            async def send(self, *args, **kwargs):
                from gateway.platforms.base import SendResult

                return SendResult(success=True, message_id="om_plain")

        adapter.FeishuAdapter = _StubFeishuAdapter
        adapter.feishu_deps_present = lambda: True
        adapter.check_feishu_requirements = lambda: True
        adapter.interactive_setup = lambda *a, **k: None
        adapter._apply_yaml_config = lambda cfg: cfg
        feishu.adapter = adapter
        pkg.feishu = feishu
        sys.modules["hermes_plugins"] = pkg
        sys.modules["hermes_plugins.feishu"] = feishu
        sys.modules["hermes_plugins.feishu.adapter"] = adapter
    yield
