"""streaming.segment_helper 测试 — CardKit 元素容量估算与 tool 拆分点."""

from __future__ import annotations

from hermes_lark_streaming.streaming.segment_helper import (
    build_reasoning_finalized_action,
    build_panel_collapse_action,
    ELEMENT_THRESHOLD,
    FOOTER_RESERVE,
    estimate_segment_elements,
    estimate_tool_elements,
    find_tool_split_offset,
    tool_segment_end,
)
from hermes_lark_streaming.streaming.segments import Segment, SegmentType
from hermes_lark_streaming.streaming.tooluse import ToolDisplayStep


def _step(*, detail: str = "", result: bool = False, error: bool = False) -> ToolDisplayStep:
    return {
        "name": "read",
        "title": "Read",
        "status": "running",
        "detail": detail,
        "output": "",
        "error": "",
        "icon": "tool",
        "elapsed_ms": 0,
        "result_block": {"language": "text", "content": "ok", "fenced": "ok"} if result else None,
        "error_block": {"language": "text", "content": "boom", "fenced": "boom"} if error else None,
    }


def test_estimate_segment_elements_for_basic_types() -> None:
    reasoning = Segment(SegmentType.REASONING, "reasoning")
    answer = Segment(SegmentType.ANSWER, "answer")
    tool = Segment(SegmentType.TOOL, "tool")
    steps = [_step()]

    assert estimate_segment_elements(reasoning, steps) == 4
    assert estimate_segment_elements(answer, steps) == 1
    assert estimate_segment_elements(tool, steps) == 6


def test_estimate_tool_elements_counts_optional_detail_and_output_blocks() -> None:
    steps = [
        _step(),
        _step(detail="path"),
        _step(result=True),
        _step(error=True),
    ]

    assert estimate_tool_elements(0, len(steps), steps) == 21


def test_tool_segment_end_uses_open_segment_step_count() -> None:
    seg = Segment(SegmentType.TOOL, "tool")
    steps = [_step(), _step()]

    assert tool_segment_end(seg, steps) == 2

    seg.tool_end_offset = 1
    assert tool_segment_end(seg, steps) == 1


def test_find_tool_split_offset_keeps_largest_fitting_prefix() -> None:
    seg = Segment(SegmentType.TOOL, "tool")
    steps = [_step() for _ in range(4)]

    split_offset = find_tool_split_offset(
        base_count=ELEMENT_THRESHOLD - FOOTER_RESERVE - 7,
        seg=seg,
        all_steps=steps,
    )

    assert split_offset == 1


def test_find_tool_split_offset_returns_none_for_single_step() -> None:
    seg = Segment(SegmentType.TOOL, "tool")

    assert find_tool_split_offset(base_count=1, seg=seg, all_steps=[_step()]) is None


def test_build_panel_collapse_action_only_carries_expanded():
    """收起动作只下发 expanded=False，不重复携带面板内容."""
    action = build_panel_collapse_action("reasoning_0_panel")
    assert action["action"] == "partial_update_element"
    assert action["params"]["element_id"] == "reasoning_0_panel"
    assert action["params"]["partial_element"] == {"expanded": False}


def test_reasoning_finalized_action_keeps_the_collapse_icon():
    """终结耗时的那次局部更新必须带上完整 header，否则收起箭头会消失.

    partial update 的 header 是整段替换：只传 title 会把 icon / icon_position /
    icon_expanded_angle 一起抹掉。实测表现是"流式期间思考面板右边没有收起图标，
    说完了才出现"（完成态走全量重建，图标那时才回来）。
    """
    seg = Segment(SegmentType.REASONING, "reasoning_0_panel")
    seg.elapsed_ms = 3000.0

    action = build_reasoning_finalized_action(seg)
    header = action["params"]["partial_element"]["header"]

    assert header["icon"]["token"], "图标不能丢"
    assert header["icon_position"] == "right"
    assert header["icon_expanded_angle"] == -180
    assert "title" in header
