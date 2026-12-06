
import asyncio
from unittest.mock import create_autospec
from hermes_lark_streaming.config import Config
from hermes_lark_streaming.controller import StreamCardController
from hermes_lark_streaming.feishu import FeishuClient
from hermes_lark_streaming.streaming.segments import SegmentType

async def main():
    import tempfile, pathlib
    tmp = pathlib.Path(tempfile.mkdtemp())
    (tmp / "config.yaml").write_text("display:\n  show_reasoning: true\n")
    cfg = Config(tmp, extra={})
    print("  cfg.collapse_previous_panel =", cfg.collapse_previous_panel)
    print("  cfg.show_reasoning          =", cfg.show_reasoning)
    print("  cfg.show_tool_use           =", cfg.show_tool_use)

    client = create_autospec(FeishuClient, instance=True)
    client.cardkit_create.return_value = "card"
    client.reply_card_by_id.return_value = "message"
    client.send_card_to_chat.return_value = "message"
    ctl = StreamCardController(cfg, client)

    await ctl.frame("t", "chat", "", reply_to="in", source_id="in")
    await ctl.observe("in", "reasoning", {"delta": "第一段"})
    await ctl.frame("t", "chat", "中间", reply_to="in", source_id="in")
    await ctl.observe("in", "reasoning", {"delta": "第二段"})
    await ctl.frame("t", "chat", "中间二", reply_to="in", source_id="in")

    segs = ctl.turns["t"].session.segment_state.segments
    print("  segments:", [(s.type.value, s.el_id, s.created) for s in segs])
    print("  batch_update calls:", client.cardkit_batch_update.call_count)
    for i, call in enumerate(client.cardkit_batch_update.call_args_list):
        acts = call.args[1] if len(call.args) > 1 else None
        print(f"   call{i}: {[a.get('action') for a in (acts or [])]}")
        for a in (acts or []):
            if a.get("action") == "partial_update_element":
                print("      partial:", a.get("params"))
    await ctl.close()

asyncio.run(main())
