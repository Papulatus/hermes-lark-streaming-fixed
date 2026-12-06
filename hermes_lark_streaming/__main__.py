"""只读诊断入口，安装和启停交给 Hermes 插件管理器."""

from __future__ import annotations

import sys
from pathlib import Path

from . import __version__


def legacy_files() -> list[str]:
    """只读检测旧注入，不解析 AST 或恢复历史备份."""
    import hermes_cli

    root = Path(hermes_cli.__file__).resolve().parent.parent
    names = [
        "gateway/run.py",
        "gateway/run_inbound.py",
        "gateway/run_turn.py",
        "gateway/run_turn_runner.py",
        "gateway/run_busy.py",
        "gateway/run_notifications.py",
        "cron/scheduler.py",
        "cron/scheduler_delivery.py",
    ]
    hits: list[str] = []
    for name in names:
        path = root / name
        if not path.is_file():
            continue
        # 只读文件头部：旧注入必然触及 import 区或模块级代码，而这条检查跑在每次
        # 启动的 register() 里。Windows Defender 会对每个被读的文件逐字节扫描，
        # 整文件读 8 个核心模块足以把插件加载顶破 plugins.load_timeout_seconds。
        try:
            with path.open("r", encoding="utf-8", errors="ignore") as handle:
                head = handle.read(64 * 1024)
        except OSError:
            continue
        if "HERMES_LARK_" in head:
            hits.append(name)
    return hits


def main() -> int:
    command = sys.argv[1] if len(sys.argv) > 1 else "help"
    if command == "help":
        print("hermes-lark-streaming verify | status | version")
        print("Install/enable/disable with `hermes plugins`; legacy patch commands were removed.")
        return 0
    if command == "version":
        print(__version__)
        return 0
    if command not in {"verify", "status"}:
        print("Unsupported command. Remove old injections with the OLD release before upgrading.")
        return 2
    try:
        from .plugin import check_host

        check_host()
    except (ImportError, RuntimeError) as exc:
        print(f"Verification failed: {exc}")
        return 1
    print(f"hermes-lark-streaming {__version__}: native platform interfaces available; no old injections found")
    print("This verifies local interfaces only; it does not send a Feishu message.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
