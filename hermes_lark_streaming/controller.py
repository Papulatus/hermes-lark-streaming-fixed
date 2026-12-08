"""实例作用域的卡片生命周期，与 Hermes 源码及投递内部变量无关."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from agent.i18n import get_language, t

from .cardkit.i18n import _t
from .config import Config
from .feishu import FeishuClient
from .streaming.controller import StreamingController
from .streaming.segments import Segment, SegmentType
from .streaming.session import CardSession, SessionState
from .streaming.tooluse import ToolStatus, ToolStep, redact_inline_secrets

_logger = logging.getLogger(__name__)


@dataclass
class Turn:
    session: CardSession
    source_id: str
    text: str = ""
    closing: bool = False
    finishing: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    tools: dict[str, ToolStep] = field(default_factory=dict)
    observer_turn_id: str = ""
    usage_ids: set[str] = field(default_factory=set)
    clarify_prompt: Segment | None = None


class StreamCardController(StreamingController):
    """一个适配器持有一个控制器，所有状态只能在所属事件循环访问."""

    def __init__(self, config: Config, client: FeishuClient) -> None:
        self._cfg = config
        self._client = client
        self.turns: dict[str, Turn] = {}
        self._finished: OrderedDict[str, tuple[bool, bool]] = OrderedDict()
        self._pending_tools: OrderedDict[int, Turn] = OrderedDict()
        self._grace_tasks: set[asyncio.Task] = set()

    def _cleanup_session(self, session: CardSession) -> None:
        session.flush.mark_completed()
        if session.image_resolver:
            session.image_resolver.cancel_pending()

    async def frame(
        self,
        key: str,
        chat_id: str,
        text: str,
        *,
        reply_to: str | None,
        source_id: str,
        finalize: bool = False,
        session_key: str = "",
        session_id: str = "",
    ) -> bool:
        """消费累计正文；只有成功落地才向宿主确认投递."""
        if key in self._finished:
            if not text and not finalize and self._finished[key][1]:
                del self._finished[key]  # 宿主在审批边界后显式重新开流
            else:
                return self._finished[key][0]
        turn = self.turns.get(key)
        if turn is None:
            session = CardSession(source_id, chat_id, asyncio.get_running_loop())
            session.session_key = session_key
            session.session_id = session_id
            session.anchor_id = reply_to
            turn = self.turns[key] = Turn(session, source_id)
        async with turn.lock:
            if turn.closing:
                # 收尾中：卡片已建好就向宿主确认成功，避免它判定投递失败后
                # 把整条回复退回原生发送，造成“卡片 + 重复文本”。
                return bool(turn.session.has_card and turn.session.state != SessionState.FAILED)
            session = turn.session
            if session.state == SessionState.IDLE:
                await self._do_create_card(session)
            if session.guard.should_skip("frame"):
                self._retire(key, True)
                return True
            if not session.has_card or session.state == SessionState.FAILED:
                self._retire(key, False)
                return False
            if text != turn.text:
                is_clarify_prompt = (
                    finalize and not turn.text
                    and text == t("gateway.clarify.native_stream_placeholder")
                    and any(s.name == "clarify" and s.status == ToolStatus.RUNNING for s in turn.tools.values())
                )
                self._replace_text(turn, text)
                if is_clarify_prompt:
                    # 仅绑定宿主在空正文边界补入的提示，不替换模型正文
                    turn.clarify_prompt = session.segment_state.segments[-1]
                self._schedule_flush(session)
            if not finalize:
                return True
            return await self._finish_locked(key, turn)

    async def interim(self, source_id: str, text: str) -> str | None:
        matches = self.find_source(source_id)
        if len(matches) != 1:
            return None
        _, turn = matches[0]
        async with turn.lock:
            if turn.closing or turn.session.guard.should_skip("interim"):
                return None
            # 完整 commentary 可能是刚流过的同一段前奏，不重复追加
            if not text.strip() or not turn.text.rstrip().endswith(text.strip()):
                self._on_thinking_segment(turn.session, "\n\n" + text + "\n\n")
            await turn.session.flush.flush_now(lambda: self._do_flush(turn.session))
            if turn.session.state.is_terminal or turn.session.segment_state.has_dirty:
                return None
            return turn.session.card_msg_id

    def _replace_text(self, turn: Turn, text: str) -> None:
        session = turn.session
        if text.startswith(turn.text):
            session.segment_state.on_answer_delta(text[len(turn.text) :])
        else:
            # 改写已存在的元素；删除本地对象会让远端旧元素残留并重复展示
            for seg in session.active_segments():
                if seg.type == SegmentType.ANSWER:
                    seg.text = ""
                    seg.dirty = True
            if text:
                session.segment_state.on_answer_delta(text)
        turn.text = text

    async def _finish_after_grace(self, key: str, turn: Turn, delay: float = 1.0) -> None:
        """成功回合的兜底收尾：给 finalize 帧一秒先到，没到就自己封卡."""
        try:
            await asyncio.sleep(delay)
            async with turn.lock:
                if turn.closing or key not in self.turns:
                    return
                await self._finish_locked(key, turn)
        except asyncio.CancelledError:
            raise
        except Exception:
            _logger.exception("Delayed card completion failed")

    async def _finish_locked(self, key: str, turn: Turn, *, aborted: bool = False, failed: bool = False) -> bool:
        if turn.finishing:
            return False
        turn.finishing = True
        turn.closing = True
        session = turn.session
        session.footer.setdefault("duration", time.time() - session.created_at)
        if aborted or failed:
            session.state = SessionState.ABORTED if aborted else SessionState.FAILED
        try:
            success = await self._do_complete_card(session)
        except Exception:
            _logger.exception("Card completion failed")
            success = False
        if success and not (aborted or failed) and any(s.status == ToolStatus.RUNNING for s in turn.tools.values()):
            # clarify / 审批先封卡，工具结果稍后才到；仍需更新原卡片
            self._pending_tools[id(turn)] = turn
            while len(self._pending_tools) > 256:
                self._pending_tools.popitem(last=False)
        self._retire(key, success, allow_reopen=not (aborted or failed))
        return success

    def _retire(self, key: str, success: bool, *, allow_reopen: bool = False) -> None:
        turn = self.turns.pop(key, None)
        if turn:
            self._cleanup_session(turn.session)
        self._finished[key] = (success, allow_reopen)
        while len(self._finished) > 256:
            self._finished.popitem(last=False)

    def find_source(self, source_id: str) -> list[tuple[str, Turn]]:
        """按入站身份定位回合。

        首选精确匹配 source_id（建卡用的是 ``message_id or reply_to or turn_id``）。

        bounded hook（``post_api_request`` / ``post_tool_call`` 等，见 Hermes 的
        ``plugins_dispatch._HOOK_TIMEOUT_BOUNDED_HOOKS``）跑在超时保护的工作线程上，那里读不到
        会话 contextvars，hook 取到的 source_id 会退化成 payload 的 ``turn_id``，与建卡时用的
        message id 不是同一个值。同步钩子（``on_stream_start`` / ``pre_tool_call``）先跑并记下
        ``observer_turn_id``，这里据此回连同一回合——否则 bounded hook 的事件全部定位失败，
        表现为完成态卡片页脚整块缺数据（实测 model / context / tokens 三个字段全空，
        只剩本地计算的 status 与 elapsed）。
        """
        matches = [
            (key, turn)
            for key, turn in self.turns.items()
            if turn.source_id == source_id and not turn.closing
        ]
        if matches or not source_id:
            return matches
        return [
            (key, turn)
            for key, turn in self.turns.items()
            if turn.observer_turn_id and turn.observer_turn_id == source_id and not turn.closing
        ]

    def lookup_by_session(self, session_id: str) -> str:
        """用 Hermes 的 session_id 反查在建回合的 source_id。

        Hermes 1.0 里三套 ID 互不相干：
        * hook payload 的 ``turn_id`` = ``<session_id>:<iteration>``（agent 侧）
        * stream consumer 建卡用的 ``turn_id`` = ``uuid4()``（gateway 侧，见
          ``gateway/stream_consumer.py``）
        * hook payload 的 ``session_id`` = ``20261119_020809_71ef0126`` 这种裸会话号

        没有入站消息的轮次（goal 自动继续、后台任务）里 ``HERMES_SESSION_MESSAGE_ID`` 为空，
        唯一稳定的共同标识就是 ``session_id``——前提是建卡时把它记下来
        （``CardSession.session_id``，见 ``adapter.send_stream_frame``）。
        """
        if not session_id:
            return ""
        for key, turn in self.turns.items():
            if turn.closing:
                continue
            if turn.session.session_id and turn.session.session_id == session_id:
                return turn.source_id
        return ""

    async def observe(self, source_id: str, kind: str, payload: dict[str, Any]) -> None:
        """官方 Hook 补充内容；缺少精确入站身份时不猜测当前聊天回合."""
        # source_id 不是 message id / turn uuid 时，它是 session_id（hooks.py 的兜底）。
        # 用建卡时记下的 session_key 反查真正的回合——这是 1.0 上唯一能连上的桥。
        if not self.find_source(source_id):
            bridged = self.lookup_by_session(source_id)
            if bridged:
                source_id = bridged
        if kind == "tool_end":
            call_id = str(payload.get("tool_call_id") or payload.get("call_id") or "")
            observer_id = str(payload.get("turn_id") or "")
            for pending_id, pending in list(self._pending_tools.items()):
                if pending.source_id != source_id or call_id not in pending.tools:
                    continue
                if observer_id and pending.observer_turn_id and observer_id != pending.observer_turn_id:
                    return
                async with pending.lock:
                    if pending.tools[call_id].status == ToolStatus.RUNNING:
                        self._tool_event(pending, kind, payload)
                        await self._do_complete_card(pending.session)
                    if all(s.status != ToolStatus.RUNNING for s in pending.tools.values()):
                        self._pending_tools.pop(pending_id, None)
                return
        matches = self.find_source(source_id)
        if len(matches) != 1:
            # 定位失败时留痕。goal / 后台轮次的 source_id 来自 `turn_id` 兜底（hooks.py），
            # 若它与建卡时用的值不一致，现象就是"卡片在、面板全无"——没有这行只能干瞪眼。
            # turns 里的实际 source_id 一并打出来做对照。
            if not matches:
                _logger.info(
                    "CardKit observe: no turn for source_id=%r kind=%s turns=%s",
                    source_id[:28],
                    kind,
                    [turn.source_id[:28] for turn in list(self.turns.values())[:4]],
                )
            return
        key, turn = matches[0]
        async with turn.lock:
            if turn.closing:
                return
            session = turn.session
            observer_id = str(payload.get("turn_id") or "")
            if observer_id:
                if turn.observer_turn_id and turn.observer_turn_id != observer_id:
                    return
                turn.observer_turn_id = observer_id
            if kind == "end":
                if payload.get("interrupted") or payload.get("failed") or not payload.get("completed", True):
                    await self._finish_locked(
                        key,
                        turn,
                        aborted=bool(payload.get("interrupted")),
                        failed=not payload.get("interrupted"),
                    )
                else:
                    # 成功回合：先给 finalize 帧一秒，没到就兜底收尾。
                    # 只依赖 finalize 帧会让卡片停在流式态（#120）。
                    task = asyncio.create_task(self._finish_after_grace(key, turn))
                    self._grace_tasks.add(task)
                    task.add_done_callback(self._grace_tasks.discard)
                return
            if session.state.is_terminal:
                return
            if kind == "reasoning" and self._cfg.show_reasoning:
                session.segment_state.on_reasoning_delta(str(payload.get("delta", "")))
            elif kind in {"tool_start", "tool_end"}:
                self._tool_event(turn, kind, payload)
            elif kind == "usage":
                session.footer["model"] = str(payload.get("response_model") or payload.get("model") or "")
                request_id = str(payload.get("api_request_id") or "")
                if not request_id or request_id in turn.usage_ids:
                    return
                turn.usage_ids.add(request_id)
                usage = payload.get("usage") or {}
                # 上下文取最近一次完整输入（含缓存），不能使用整回合累计用量
                for name, value in {
                    "prompt_tokens": usage.get("prompt_tokens"),
                    "context_length": payload.get("context_length"),
                }.items():
                    session.footer.pop(name, None)
                    if type(value) is int and value >= 0:
                        session.footer[name] = value
                for target, candidates in {
                    "input_tokens": ("input_tokens", "prompt_tokens"),
                    "output_tokens": ("output_tokens", "completion_tokens"),
                }.items():
                    value = next((usage[k] for k in candidates if isinstance(usage.get(k), (int, float))), None)
                    if value is not None:
                        session.footer[target] = session.footer.get(target, 0) + value
            self._schedule_flush(session)

    def _tool_event(self, turn: Turn, kind: str, payload: dict[str, Any]) -> None:
        name = str(payload.get("tool_name", ""))
        call_id = str(payload.get("tool_call_id") or payload.get("call_id") or "")
        if not call_id:
            return
        tracker = turn.session.tool_use
        step = turn.tools.get(call_id)
        new_step = step is None
        if kind == "tool_start":
            if step is not None:
                return
            args = payload.get("args") or {}
            detail = next((str(args[k]) for k in ("command", "path", "query", "url") if args.get(k)), "")
            detail = " ".join(redact_inline_secrets(detail).split())
            step = tracker.record_start(name, detail[:200] + ("…" if len(detail) > 200 else ""))
            if step is not None:
                turn.tools[call_id] = step
        else:
            if step is None:
                step = tracker.record_start(name)
                if step is None:
                    return
                turn.tools[call_id] = step
            if step.status != ToolStatus.RUNNING:
                return
            error = bool(payload.get("is_error")) or payload.get("status") in {"error", "failed"}
            error_text = ""
            if error:
                error_text = redact_inline_secrets(
                    str(payload.get("error_message") or payload.get("result") or "Tool failed")
                )
                error_text = " ".join(error_text.split())
                if len(error_text) > 200:
                    error_text = error_text[:200] + "…"
            # Hook 的完整 result 属于模型上下文，不在卡片重复展示
            tracker.record_end(name, target=step, error=error_text)
            step.elapsed_ms = float(payload.get("duration_ms") or (time.time() - step.started_at) * 1000)
            if step.name == "clarify" and turn.clarify_prompt is not None:
                result = payload.get("result")
                if isinstance(result, str):
                    try:
                        result = json.loads(result)
                    except ValueError:
                        result = None
                answered = (
                    not error and isinstance(result, dict) and result.get("outcome") == "submitted"
                    and any(isinstance(r, dict) and r.get("status") == "answered"
                            for r in (result.get("responses") or []))
                )
                labels = _t("clarify_answered" if answered else "clarify_ended")
                turn.clarify_prompt.text = labels["zh_cn" if get_language().startswith("zh") else "en_us"]
                turn.clarify_prompt.dirty = True
        if not turn.closing:
            segments = turn.session.segment_state
            if new_step:
                segments.on_tool_event(len(turn.tools))
            else:
                # 工具结果可能晚于下一段正文，只刷新所属面板，不另建重复步骤。
                index = list(turn.tools).index(call_id)
                for seg in segments.segments:
                    if (
                        seg.type == SegmentType.TOOL
                        and seg.tool_offset <= index < (seg.tool_end_offset or len(turn.tools))
                    ):
                        seg.dirty = True

    async def close_source(self, source_id: str) -> None:
        for key, turn in self.find_source(source_id):
            async with turn.lock:
                if not turn.closing:
                    await self._finish_locked(key, turn, aborted=True)

    async def close(self) -> None:
        for source_id in {turn.source_id for turn in self.turns.values()}:
            await self.close_source(source_id)
        self._pending_tools.clear()
