"""流式卡片的异步 API 编排 — 创建、刷新、拆卡、完成."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, cast

from ..cardkit.builder import build_complete_card, build_streaming_card_v2
from ..cardkit.markdown import (
    _downgrade_tables,
    optimize_markdown_style,
)
from ..feishu import (
    CARDKIT_CONTENT_FAILED,
    CARDKIT_ELEMENT_LIMIT,
    CARDKIT_RATE_LIMITED,
    CARDKIT_SEQUENCE_CONFLICT,
    CARDKIT_STREAMING_CLOSED,
    FeishuAPIError,
    is_card_too_large_error,
)
from .diagnostics import compact_ids, extract_missing_element_id, segment_state_for_log, summarize_actions
from .flush import CARDKIT_MS
from .image import ImageResolver
from .segment_helper import (
    ELEMENT_THRESHOLD,
    FOOTER_RESERVE,
    build_add_segment_action,
    build_panel_collapse_action,
    build_reasoning_finalized_action,
    build_tool_update_action,
    estimate_segment_elements,
    estimate_tool_elements,
    find_tool_split_offset,
    tool_segment_end,
)
from .segments import Segment, SegmentState, SegmentType
from .session import SessionState
from .text import split_reasoning_text

if TYPE_CHECKING:
    from ..config import Config
    from ..feishu import FeishuClient
    from .session import CardSession
    from .tooluse import ToolDisplayStep

_logger = logging.getLogger("hermes_lark_streaming")

# 卡片写满换卡后允许的最大连续重跑次数。正常情况下新卡是空的、一次就够；
# 设上限是为了防御「新卡立刻又被撑满」这类异常（例如单条消息体积本身超限）。
_MAX_ROTATE_ATTEMPTS = 4


def _compact_tool_steps(steps: list["ToolDisplayStep"]) -> list["ToolDisplayStep"]:
    """丢掉工具步骤的展开明细（detail / 输出块），只保留步骤名与状态。

    完成态超限时用它给页脚腾元素预算：面板仍逐条列出步骤，只是不再摊开每一步的
    参数与输出。另一个选择是连页脚一起丢掉——而页脚正是这个插件要提供的东西。
    """
    return cast(
        "list[ToolDisplayStep]",
        [
            {key: value for key, value in step.items() if key not in ("detail", "result_block", "error_block")}
            for step in steps
        ],
    )


async def _resolve_answer_images(
    segments: list[Segment],
    resolver: ImageResolver,
    *,
    log_prefix: str,
) -> None:
    """解析 answer segment 中的 markdown 图片，并原地更新文本."""
    for seg in segments:
        if seg.type != SegmentType.ANSWER or not seg.text:
            continue
        try:
            seg.text = await resolver.resolve_await(seg.text)
        except Exception:
            _logger.debug("%s image resolve failed: el=%s", log_prefix, seg.el_id, exc_info=True)


class StreamingController:
    """流式卡片专用方法 — 由 StreamCardController 继承."""

    _client: FeishuClient | None
    _cfg: Config
    _cleanup_session: Callable[[CardSession], None]

    async def _cardkit_call(
        self, session: CardSession, operation: Callable[..., Awaitable[None]], *args: Any,
    ) -> None:
        """同一操作重用幂等 ID；仅序号冲突时递增重试，保持会话后续序号同步."""
        request_id = uuid.uuid4().hex
        for attempt in range(3):
            session.sequence += 1
            try:
                await operation(*args, sequence=session.sequence, request_id=request_id)
                return
            except FeishuAPIError as exc:
                if exc.code != CARDKIT_SEQUENCE_CONFLICT or attempt == 2:
                    raise
                _logger.warning("CardKit sequence conflict: seq=%d; retrying", session.sequence)

    def _schedule_flush(self, session: CardSession) -> None:
        if session.state == SessionState.IDLE or session.state.is_terminal:
            return
        if session.guard.should_skip("_schedule_flush"):
            return
        session.flush.schedule_update(lambda: self._do_flush(session))

    def _on_thinking_segment(self, session: CardSession, text: str) -> bool:
        segment_state = session.segment_state
        split = split_reasoning_text(text)
        reasoning = split.get("reasoning_text")
        answer = split.get("answer_text")

        show_reasoning = bool(reasoning) and self._cfg.show_reasoning
        if reasoning and show_reasoning:
            segment_state.on_reasoning_delta(reasoning)
        if answer:
            segment_state.on_answer_delta(answer)
        if not show_reasoning and not answer:
            return False
        self._schedule_flush(session)
        return True

    async def _do_create_card(self, session: CardSession) -> None:
        """创建只有 loading 的流式占位卡片."""
        if session.state != SessionState.IDLE:
            return
        session.state = SessionState.CREATING

        try:
            assert self._client is not None

            card = build_streaming_card_v2(
                header_enabled=self._cfg.header_enabled,
                width_mode=self._cfg.width_mode,
            )
            card_id = await self._client.cardkit_create(card)
            try:
                card_msg_id = await self._send_card_reference(session, card_id)
            except FeishuAPIError as error:
                if error.code != CARDKIT_CONTENT_FAILED:
                    raise
                card_id = await self._client.cardkit_create(card)
                try:
                    card_msg_id = await self._send_card_reference(session, card_id)
                except FeishuAPIError:
                    card_msg_id = await self._client.send_card_to_chat(
                        chat_id=session.chat_id, card={"type": "card", "data": {"card_id": card_id}},
                    )
            session.set_card(card_id=card_id, card_msg_id=card_msg_id)
            session.element_count = 1  # loading element
            session.flush.set_throttle(CARDKIT_MS)

            if session.image_resolver is None:
                def image_resolved() -> None:
                    for seg in session.active_segments():
                        if seg.type == SegmentType.ANSWER:
                            seg.dirty = True
                    self._schedule_flush(session)

                session.image_resolver = ImageResolver(client=self._client, on_image_resolved=image_resolved)

            session.flush.set_card_message_ready(True)
            if session.state == SessionState.CREATING:
                session.state = SessionState.STREAMING
            if session.segment_state.has_dirty:
                self._schedule_flush(session)
            _logger.info(
                "CardKit card created: msg=%s card_id=%s",
                session.message_id[:12],
                (session.card_id or "")[:12],
            )
        except FeishuAPIError:
            _logger.info("CardKit create failed, yielding to gateway", exc_info=True)
            session.mark_failed()
        except Exception:
            _logger.exception("_do_create_card failed")
            session.mark_failed()

    async def _do_flush(self, session: CardSession, *, rotate_attempt: int = 0) -> None:
        """幂等 flush：按 segment 顺序处理结构性变更，超阈值时拆卡.

        ``rotate_attempt`` 用于「卡片写满后换卡」的重跑：换卡会新建一张空卡，本轮未写入的
        segment 需要重新构建 actions 再写一次。带上限是为了防止新卡立刻又被撑满时无限重跑。
        """
        if session.state.is_terminal or not session.card_id:
            return
        segment_state = session.segment_state

        assert self._client is not None
        segments = segment_state.segments
        all_steps = session.tool_use.build_display_steps()
        show_tool_use = self._cfg.show_tool_use

        # ── 步骤 1: batch_update — 按 segment 顺序处理结构性变更 ──
        actions: list[dict[str, Any]] = []
        new_el_ids: set[str] = set()
        new_el_estimates: dict[str, int] = {}
        updated_tool_segs: list[Segment] = []
        new_el_total = 0  # 同一 flush 内新 segment 估计 + dirty segment 增量的累计

        for i, seg in enumerate(segments):
            if i < session.split_index:
                continue

            # show_tool_use=False: 流式态跳过所有 TOOL segment 处理
            # （新建与 dirty 更新两条路径），只保留 reasoning/answer
            if seg.type == SegmentType.TOOL and not show_tool_use:
                if not seg.created:
                    seg.created = True  # 防止 next flush 再次进入 not created 分支
                seg.dirty = False
                continue

            if not seg.created:
                estimated = estimate_segment_elements(seg, all_steps)
                if (
                    seg.type == SegmentType.TOOL
                    and session.element_count + new_el_total + estimated + FOOTER_RESERVE > ELEMENT_THRESHOLD
                    and not session.split_disabled
                ):
                    split_offset = find_tool_split_offset(
                        base_count=session.element_count + new_el_total,
                        seg=seg,
                        all_steps=all_steps,
                    )
                    if split_offset is not None:
                        segment_state.split_tool_segment(i, split_offset)
                        estimated = estimate_segment_elements(seg, all_steps)
                if (
                    session.element_count + new_el_total + estimated + FOOTER_RESERVE > ELEMENT_THRESHOLD
                    and session.element_count + new_el_total > 1
                    and not session.split_disabled
                ):
                    split_ok = await self._do_split_card(
                        session, i, actions, new_el_ids, new_el_estimates, updated_tool_segs,
                    )
                    if not split_ok:
                        return
                    actions = []
                    new_el_ids = set()
                    new_el_estimates = {}
                    updated_tool_segs = []
                    new_el_total = 0

                if seg.type == SegmentType.TOOL:
                    updated_tool_segs.append(seg)
                new_el_ids.add(seg.el_id)
                new_el_estimates[seg.el_id] = estimated
                new_el_total += estimated
                actions.append(build_add_segment_action(seg, all_steps, text_size=self._cfg.body_text_size))
                if (
                    self._cfg.collapse_previous_panel
                    and seg.type in (SegmentType.REASONING, SegmentType.TOOL)
                ):
                    # 只展开最新的那个面板：把紧邻的上一个收起来。
                    # 更早的面板在上一次新面板出现时就已经收起，这里重复下发只会白占
                    # 飞书 10 次/秒 的卡片操作配额。
                    # 不按 created 过滤：同一批 flush 里刚 add 的面板也会出现在 segments[:i]，
                    # 而它的 add 动作排在本次 collapse 之前，先加后收正是想要的效果。
                    for prev in reversed(segments[:i]):
                        if prev.type in (SegmentType.REASONING, SegmentType.TOOL):
                            actions.append(build_panel_collapse_action(prev.el_id))
                            break
                if (
                    seg.type == SegmentType.TOOL
                    and i + 1 < len(segments)
                    and segments[i + 1].type == SegmentType.TOOL
                    and segments[i + 1].tool_offset == seg.tool_end_offset
                    and not session.split_disabled
                ):
                    split_ok = await self._do_split_card(
                        session, i + 1, actions, new_el_ids, new_el_estimates, updated_tool_segs,
                    )
                    if not split_ok:
                        return
                    actions = []
                    new_el_ids = set()
                    new_el_estimates = {}
                    updated_tool_segs = []
                    new_el_total = 0
            elif seg.type == SegmentType.REASONING and seg.elapsed_ms > 0 and not seg.reasoning_finalized:
                _logger.info(
                    "CardKit reasoning finalized: msg=%s el=%s elapsed=%.0fms seq=%d",
                    session.message_id[:12],
                    seg.el_id,
                    seg.elapsed_ms,
                    session.sequence + 1,
                )
                actions.append(build_reasoning_finalized_action(seg))
            elif seg.type == SegmentType.TOOL and seg.dirty:
                if seg.tool_end_offset > 0:
                    start, end = seg.tool_offset, seg.tool_end_offset
                else:
                    start, end = seg.tool_offset, len(all_steps)
                rollover = await self._maybe_rollover_tool_segment(
                    session=session,
                    segment_state=segment_state,
                    index=i,
                    seg=seg,
                    all_steps=all_steps,
                    actions=actions,
                    new_el_ids=new_el_ids,
                    new_el_estimates=new_el_estimates,
                    updated_tool_segs=updated_tool_segs,
                    pending_delta=new_el_total,
                )
                if rollover == "failed":
                    return
                if rollover == "split":
                    actions = []
                    new_el_ids = set()
                    new_el_estimates = {}
                    updated_tool_segs = []
                    new_el_total = 0
                    continue
                estimate = estimate_tool_elements(start, end, all_steps)
                actions.append(
                    build_tool_update_action(element_id=seg.el_id, steps=all_steps[start:end])
                )
                updated_tool_segs.append(seg)
                new_el_estimates[seg.el_id] = estimate
                new_el_total += estimate - seg.element_estimate

        if actions:
            prev_split_index = session.split_index
            if not await self._do_batch_update(
                session, segments, actions, new_el_ids, new_el_estimates, updated_tool_segs,
            ):
                # 卡片写满时 _do_batch_update 已经换过卡（split_index 前移）：在新卡上重跑本轮，
                # 把还没写进去的内容重建过去。没换卡就是普通失败，直接结束本轮。
                if session.split_index != prev_split_index and rotate_attempt < _MAX_ROTATE_ATTEMPTS:
                    await self._do_flush(session, rotate_attempt=rotate_attempt + 1)
                return

        # ── 步骤 2: stream_element 刷脏文本 ──
        for seg in segments[session.split_index:]:
            if not seg.created or not seg.dirty:
                continue
            try:
                if seg.type == SegmentType.REASONING:
                    content = optimize_markdown_style(seg.text) or " "
                    # 请求期间仍可能收到增量或图片回调，不能在返回后清掉它们的 dirty。
                    seg.dirty = False
                    _logger.info(
                        "CardKit stream element: msg=%s seq=%d type=reasoning len=%d",
                        session.message_id[:12],
                        session.sequence + 1,
                        len(content),
                    )
                    await self._cardkit_call(
                        session, self._client.cardkit_stream_element, session.card_id,
                        seg.text_el_id,
                        content,
                    )
                elif seg.type == SegmentType.ANSWER:
                    content = seg.text
                    if session.image_resolver:
                        content = session.image_resolver.resolve_images(content)
                    content = _downgrade_tables(optimize_markdown_style(content)) or " "
                    seg.dirty = False
                    _logger.info(
                        "CardKit stream element: msg=%s seq=%d type=answer len=%d",
                        session.message_id[:12],
                        session.sequence + 1,
                        len(content),
                    )
                    await self._cardkit_call(
                        session, self._client.cardkit_stream_element, session.card_id,
                        seg.el_id,
                        content,
                    )
            except Exception as e:
                seg.dirty = True
                if session.guard.terminate("stream_element", e):
                    return
                _logger.debug("CardKit stream element failed: %s el=%s", e, seg.el_id, exc_info=True)

    async def _do_batch_update(
        self,
        session: CardSession,
        segments: list[Segment],
        actions: list[dict[str, Any]],
        new_el_ids: set[str],
        new_el_estimates: dict[str, int],
        updated_tool_segs: list[Segment],
    ) -> bool:
        """执行 batch_update 并处理快照/标记。返回 False 表示失败."""
        assert self._client is not None
        assert session.card_id is not None
        _logger.info(
            "CardKit batch update: msg=%s card=%s seq=%d actions=%d split=%d elements=%d",
            session.message_id[:12],
            session.card_id[:12],
            session.sequence + 1,
            len(actions),
            session.split_index,
            session.element_count,
        )
        pre_flush_reasoning_elapsed = {
            seg.el_id: seg.elapsed_ms for seg in segments if seg.type == SegmentType.REASONING
        }
        pre_flush_tool_offsets = {
            seg.el_id: seg.tool_end_offset for seg in updated_tool_segs
        }
        pre_flush_tool_steps = session.tool_use.build_display_steps()
        pre_flush_tool_slices = {
            seg.el_id: pre_flush_tool_steps[seg.tool_offset:tool_segment_end(seg, pre_flush_tool_steps)]
            for seg in updated_tool_segs
        }
        try:
            await self._cardkit_call(
                session, self._client.cardkit_batch_update, session.card_id,
                actions,
            )
            for seg in segments:
                if seg.el_id in new_el_ids:
                    seg.created = True
                    estimate = new_el_estimates.get(seg.el_id, 0)
                    seg.element_estimate = estimate
                    session.element_count += estimate
            for seg in segments:
                if seg.type == SegmentType.REASONING and pre_flush_reasoning_elapsed.get(seg.el_id, 0) > 0:
                    seg.reasoning_finalized = True
            current_tool_steps = session.tool_use.build_display_steps()
            for seg in updated_tool_segs:
                offset_ok = pre_flush_tool_offsets.get(seg.el_id, -1) == seg.tool_end_offset
                current_tool_slice = current_tool_steps[
                    seg.tool_offset:tool_segment_end(seg, current_tool_steps)
                ]
                tool_slice_ok = pre_flush_tool_slices.get(seg.el_id) == current_tool_slice
                if seg.el_id in new_el_estimates:
                    estimate = new_el_estimates[seg.el_id]
                    session.element_count += estimate - seg.element_estimate
                    seg.element_estimate = estimate
                if seg.created and offset_ok and tool_slice_ok:
                    seg.dirty = False
        except FeishuAPIError as e:
            missing_el_id = extract_missing_element_id(e)
            action_summary = summarize_actions(actions)
            _logger.warning(
                "CardKit batch update failed: %s card=%s seq=%d split=%d elements=%d "
                "missing=%s missing_state=%s new=[%s] tool_updates=[%s] %s",
                e,
                session.card_id[:12],
                session.sequence,
                session.split_index,
                session.element_count,
                missing_el_id or "-",
                segment_state_for_log(segments, missing_el_id),
                compact_ids(new_el_ids),
                compact_ids([seg.el_id for seg in updated_tool_segs]),
                action_summary,
                exc_info=True,
            )
            # 缺失元素（300313）时回滚 stale segment：本地 created=True 但卡片上不存在，
            # 下一轮 flush 会用 add_elements 重建该元素，避免反复 partial_update 死循环。
            if missing_el_id:
                for seg in segments[session.split_index:]:
                    if seg.el_id == missing_el_id and seg.created:
                        seg.created = False
                        seg.dirty = True
                        # 同步扣减元素计数：该 segment 当初 add 成功时已累加进 element_count，
                        # 回滚为未创建后下一轮会重新 add 并再次累加，这里先扣除避免重复计数。
                        session.element_count -= seg.element_estimate
                        if session.element_count < 0:
                            session.element_count = 0
                        _logger.info(
                            "CardKit recovered stale segment %s -> will re-add on next flush",
                            seg.el_id,
                        )
                        break
            # 卡片写满（元素数量或体积超限）：换卡续写，而不是继续往同一张卡重试。
            # 长任务常常元素数远低于 ELEMENT_THRESHOLD 就先撞到体积上限（200860），
            # 主动拆卡的事前预判不会触发，所以必须在这里兜底接管。
            if is_card_too_large_error(e):
                if await self._rotate_oversize_card(session, segments):
                    _logger.info(
                        "CardKit card full, rotated to a new card: msg=%s card=%s code=%s seq=%d",
                        session.message_id[:12],
                        (session.card_id or "")[:12],
                        getattr(e, "code", "-"),
                        session.sequence,
                    )
                    return False
                _logger.warning(
                    "CardKit card full and rotation unavailable; giving up this flush: msg=%s code=%s",
                    session.message_id[:12],
                    getattr(e, "code", "-"),
                )
            if not session.guard.terminate("batch_update", e):
                self._handle_flush_error(e)
            return False
        return True

    async def _maybe_rollover_tool_segment(
        self,
        *,
        session: CardSession,
        segment_state: SegmentState,
        index: int,
        seg: Segment,
        all_steps: list[ToolDisplayStep],
        actions: list[dict[str, Any]],
        new_el_ids: set[str],
        new_el_estimates: dict[str, int],
        updated_tool_segs: list[Segment],
        pending_delta: int = 0,
    ) -> str | None:
        """按 tool step 边界拆分过大的 dirty tool segment."""
        start = seg.tool_offset
        end = tool_segment_end(seg, all_steps)
        estimate = estimate_tool_elements(start, end, all_steps)
        delta = estimate - seg.element_estimate
        if (
            delta <= 0
            or session.element_count + pending_delta + delta + FOOTER_RESERVE <= ELEMENT_THRESHOLD
            or session.split_disabled
        ):
            return None

        split_offset = find_tool_split_offset(
            base_count=session.element_count + pending_delta - seg.element_estimate,
            seg=seg,
            all_steps=all_steps,
        )
        if split_offset is None:
            return None

        old_estimate = estimate_tool_elements(seg.tool_offset, split_offset, all_steps)
        actions.append(
            build_tool_update_action(
                element_id=seg.el_id,
                steps=all_steps[seg.tool_offset:split_offset],
            )
        )
        updated_tool_segs.append(seg)
        new_el_estimates[seg.el_id] = old_estimate
        segment_state.split_tool_segment(index, split_offset)
        split_ok = await self._do_split_card(
            session, index + 1, actions, new_el_ids, new_el_estimates, updated_tool_segs,
        )
        if not split_ok:
            return "failed"
        return "split"

    async def _seal_current_card(
        self,
        session: CardSession,
        seal_segments: list[Segment],
    ) -> None:
        """关闭当前卡的流式模式并封存内容，拆卡后继续使用新卡."""
        assert self._client is not None
        old_card_id = session.card_id
        if not old_card_id:
            return
        if session.image_resolver:
            await _resolve_answer_images(
                seal_segments,
                session.image_resolver,
                log_prefix="CardKit seal",
            )
        all_steps = session.tool_use.build_display_steps()
        seal_card = build_complete_card(
            segments=seal_segments,
            all_tool_steps=all_steps,
            footer_fields=[],
            footer_show_label=False,
            footer_enabled=False,
            panel_expanded=self._cfg.panel_expanded,
            header_enabled=False,
            body_text_size=self._cfg.body_text_size,
            show_tool_use=self._cfg.show_tool_use,
            width_mode=self._cfg.width_mode,
        )
        try:
            await self._cardkit_call(session, self._client.cardkit_close_streaming, old_card_id)
            await self._cardkit_call(session, self._client.cardkit_update, old_card_id, seal_card)
        except Exception:
            _logger.warning(
                "CardKit seal failed for old card %s, continuing",
                old_card_id[:12],
                exc_info=True,
            )

    async def _send_card_reference(self, session: CardSession, card_id: str) -> str:
        assert self._client is not None
        if session.anchor_id:
            return await self._client.reply_card_by_id(session.anchor_id, card_id)
        return await self._client.send_card_to_chat(
            chat_id=session.chat_id, card={"type": "card", "data": {"card_id": card_id}},
        )

    async def _create_streaming_card(self, session: CardSession) -> tuple[str, str] | None:
        """创建空白流式卡并挂到 anchor，返回 (card_id, msg_id)。失败返回 None。

        不修改 session.card_id —— 调用方负责 set_card。
        """
        assert self._client is not None
        try:
            card = build_streaming_card_v2(
                header_enabled=self._cfg.header_enabled,
                width_mode=self._cfg.width_mode,
            )
            new_card_id = await self._client.cardkit_create(card)
            new_msg_id = await self._send_card_reference(session, new_card_id)
        except Exception:
            _logger.warning(
                "CardKit create streaming card failed for msg=%s",
                session.message_id[:12],
                exc_info=True,
            )
            return None
        return new_card_id, new_msg_id

    async def _do_split_card(
        self,
        session: CardSession,
        split_idx: int,
        actions: list[dict[str, Any]],
        new_el_ids: set[str],
        new_el_estimates: dict[str, int],
        updated_tool_segs: list[Segment],
    ) -> bool:
        """拆卡：先 flush pending actions，封旧卡，创建新卡。返回 False 表示失败需中断 flush."""
        assert self._client is not None
        old_card_id = session.card_id
        assert old_card_id is not None
        segment_state = session.segment_state
        segments = segment_state.segments
        seal_start_idx = session.split_index

        if actions and not await self._do_batch_update(
            session, segments, actions, new_el_ids, new_el_estimates, updated_tool_segs,
        ):
            return False

        seal_segments = [s for s in segments[seal_start_idx:split_idx] if s.created]

        # create → seal → set_card（顺序与原实现一致）
        new_card = await self._create_streaming_card(session)
        if new_card is None:
            session.split_disabled = True  # 降级：继续写当前卡
            return True

        await self._seal_current_card(session, seal_segments)

        new_card_id, new_msg_id = new_card
        session.set_card(card_id=new_card_id, card_msg_id=new_msg_id)
        session.element_count = 1  # loading element
        session.sequence = 1  # 新卡从 1 重新计数
        session.split_disabled = False
        session.split_index = split_idx
        for seg in segments[split_idx:]:
            seg.created = False
        _logger.info(
            "CardKit split: msg=%s old_card=%s sealed=%d split_idx=%d new_card=%s",
            session.message_id[:12],
            old_card_id[:12],
            len(seal_segments),
            split_idx,
            new_card_id[:12],
        )
        return True

    async def _rotate_oversize_card(self, session: CardSession, segments: list[Segment]) -> bool:
        """卡片写满后的换卡兜底：封旧卡，把尚未写入的 segment 交给新卡重建。

        与按 ``ELEMENT_THRESHOLD`` 事前预判的拆卡不同，这里是**事后**接管：飞书的体积
        上限与元素数量无关，长任务可能在元素数很低时就把卡片撑满，事前预判不会触发。

        返回 True 表示已换卡，调用方应重新 flush，让待建 segment 写进新卡。
        """
        if session.split_disabled:
            # _create_streaming_card 连续失败时会置位；此时再换卡只会更糟。
            return False

        # 当前卡里第一个尚未写入的 segment —— 它及其之后的都归新卡。
        split_idx = len(segments)
        for i in range(session.split_index, len(segments)):
            if not segments[i].created:
                split_idx = i
                break

        # split_idx 允许等于 session.split_index —— 当前卡的内容一个都还没写进去就写满是很
        # 常见的（卡片刚建好就装不下），此时新卡正好从头重建。真正的无限换卡风险由调用方
        # 的 _MAX_ROTATE_ATTEMPTS 兜底，这里不能拦，否则正常场景会被误杀。
        return await self._do_split_card(session, split_idx, [], set(), {}, [])

    def _handle_flush_error(self, e: FeishuAPIError) -> None:
        if e.code == CARDKIT_RATE_LIMITED:
            return
        if e.code == CARDKIT_STREAMING_CLOSED:
            return
        if e.code == CARDKIT_CONTENT_FAILED:
            sub_code = e.extract_sub_code()
            if sub_code == CARDKIT_ELEMENT_LIMIT:
                _logger.warning("CardKit card element limit exceeded")

    async def _do_complete_card(self, session: CardSession) -> bool:
        """完成流式卡片：close streaming + 全量重建卡片（保持 segments 顺序）."""
        try:
            return await self._do_complete_card_inner(session)
        finally:
            self._cleanup_session(session)

    async def _do_complete_card_inner(self, session: CardSession) -> bool:
        if session.guard.should_skip("_do_complete_card"):
            return False

        await session.flush.wait_for_flush()
        session.flush.mark_completed()

        segment_state = session.segment_state
        is_error = session.state == SessionState.FAILED
        is_aborted = session.state == SessionState.ABORTED
        all_tool_steps = session.tool_use.build_display_steps()

        segment_state.finalize_segments(len(all_tool_steps))

        active_segments = session.active_segments()

        if session.image_resolver:
            await _resolve_answer_images(
                active_segments,
                session.image_resolver,
                log_prefix="CardKit",
            )

        card = build_complete_card(
            segments=active_segments,
            all_tool_steps=all_tool_steps,
            footer_data=session.footer,
            is_error=is_error,
            is_aborted=is_aborted,
            footer_fields=self._cfg.footer_fields,
            footer_show_label=self._cfg.footer_show_label,
            footer_enabled=self._cfg.footer_enabled,
            footer_text_size=self._cfg.footer_text_size,
            panel_expanded=self._cfg.panel_expanded,
            header_enabled=self._cfg.header_enabled,
            body_text_size=self._cfg.body_text_size,
            show_tool_use=self._cfg.show_tool_use,
            width_mode=self._cfg.width_mode,
        )

        streaming_closed = session.state == SessionState.COMPLETED
        compacted = False
        for attempt in range(4):
            try:
                assert self._client is not None
                if session.card_id:
                    if not streaming_closed:
                        await self._cardkit_call(session, self._client.cardkit_close_streaming, session.card_id)
                        streaming_closed = True
                    await self._cardkit_call(
                        session, self._client.cardkit_update, session.card_id,
                        card,
                    )
                session.state = SessionState.COMPLETED
                return True
            except FeishuAPIError as e:
                _logger.warning(
                    "CardKit complete attempt %d failed: code=%s msg=%s card_id=%s seq=%d",
                    attempt,
                    e.code,
                    e,
                    session.card_id,
                    session.sequence,
                    exc_info=True,
                )
                if e.code == CARDKIT_SEQUENCE_CONFLICT or session.guard.terminate("_do_complete_card", e):
                    return False
                # 完成态是**唯一**渲染页脚的一步，超限失败就等于页脚凭空消失——
                # 流式阶段写满卡片有换卡兜底，完成态此前没有，只能连试三次然后放弃。
                # 这里丢掉工具步骤的展开明细（detail / 输出块）重试：页脚、面板标题和
                # 正文都留着，牺牲的是展开后的细节，而不是整个页脚。
                if is_card_too_large_error(e) and not compacted:
                    compacted = True
                    slim_steps = _compact_tool_steps(all_tool_steps)
                    if slim_steps != all_tool_steps:
                        _logger.warning(
                            "CardKit complete over limit (%s); retrying with tool details stripped "
                            "to keep the footer (card_id=%s)",
                            e.code, session.card_id,
                        )
                        card = build_complete_card(
                            segments=active_segments,
                            all_tool_steps=slim_steps,
                            footer_data=session.footer,
                            is_error=is_error,
                            is_aborted=is_aborted,
                            footer_fields=self._cfg.footer_fields,
                            footer_show_label=self._cfg.footer_show_label,
                            footer_enabled=self._cfg.footer_enabled,
                            footer_text_size=self._cfg.footer_text_size,
                            panel_expanded=self._cfg.panel_expanded,
                            header_enabled=self._cfg.header_enabled,
                            body_text_size=self._cfg.body_text_size,
                            show_tool_use=self._cfg.show_tool_use,
                            width_mode=self._cfg.width_mode,
                        )
                        continue
                if attempt < 3:
                    await asyncio.sleep(2**min(attempt, 2))
                continue
            except Exception as e:
                _logger.warning(
                    "CardKit complete attempt %d failed: %s: %s card_id=%s seq=%d",
                    attempt,
                    type(e).__name__,
                    e,
                    session.card_id,
                    session.sequence,
                    exc_info=True,
                )
                if attempt < 3:
                    await asyncio.sleep(2**min(attempt, 2))
                continue

        _logger.error(
            "CardKit complete failed after 4 attempts: card_id=%s seq=%d",
            session.card_id,
            session.sequence,
        )
        session.mark_failed()
        return False
