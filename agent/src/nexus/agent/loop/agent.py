"""Agent façade — wraps loom.Agent with Nexus-specific hooks."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC
from typing import TYPE_CHECKING, Any

import loom.types as lt

from ...skills.registry import SkillRegistry
from ..ask_user_tool import AskUserHandler, parse_parked_sentinel
from ..context import (
    current_chosen_model,
    reset_turn_compaction_rounds,
    set_chosen_model,
)
from ..llm import ChatMessage, ContentPart, LLMProvider, Role, StreamEvent
from ._builder import build_loom_agent
from .budget import check_tool_budget
from .helpers import (
    AgentTurn,
    _annotate_short_reply,
    _build_user_message,
    _from_loom_message,
    _to_loom_message,
    tool_result_fields,
)
from .overflow import (
    _DEFAULT_FALLBACK_WINDOW,
    check_overflow,
    known_context_window,
    resolved_output_cap,
)
from .overflow_rescue import RescueLadder
from .reasoning import ReasoningTracker
from .retry import RetryManager
from .stream_translator import StreamTranslator

# Injected user message that drives an auto-continue round. Matches
# `_CONTINUE_INSTRUCTION` exactly; `_stitch_continuations` drops it from the
# transcript before persistence so the synthetic marker never reaches history.
_CONTINUE_INSTRUCTION = (
    "Continue your previous response exactly from where it stopped. "
    "Do not repeat any earlier text and do not add preamble or commentary — "
    "resume mid-sentence if that is where it stopped."
)


def _stitch_continuations(working: list[lt.ChatMessage]) -> None:
    """Fold auto-continue rounds into one clean transcript, in place.

    Continuation rounds leave ``[assistant(part1), user(marker),
    assistant(part2), …]`` in the working set. History wants the semantic
    truth — one assistant message — because some providers reject consecutive
    same-role messages and the marker would otherwise surface as a bubble.
    Drops the marker and merges assistant runs (text concatenated; tool calls
    and reasoning kept from the later round, which is the one that produced
    them).
    """
    merged: list[lt.ChatMessage] = []
    for msg in working:
        if msg.role == lt.Role.USER and msg.content == _CONTINUE_INSTRUCTION:
            continue
        prev = merged[-1] if merged else None
        if (
            prev is not None
            and prev.role == lt.Role.ASSISTANT
            and msg.role == lt.Role.ASSISTANT
        ):
            text = "".join(x for x in (prev.content, msg.content) if x) or None
            rc = (
                getattr(msg, "_reasoning_content", None)
                or getattr(prev, "_reasoning_content", None)
            )
            out = lt.ChatMessage(
                role=lt.Role.ASSISTANT,
                content=text,
                tool_calls=msg.tool_calls or prev.tool_calls,
            )
            if rc:
                out._reasoning_content = rc  # type: ignore[attr-defined]
            merged[-1] = out
            continue
        merged.append(msg)
    working[:] = merged

if TYPE_CHECKING:
    from loom.home import AgentHome
    from loom.permissions import AgentPermissions

log = logging.getLogger(__name__)

TraceCallback = Callable[[str, dict[str, Any]], None]

_DROP_ASSISTANT_PLACEHOLDERS = (
    "[empty_response]",
    "[llm_error]",
    "[upstream_timeout]",
    "[crashed]",
    "[interrupted]",
    "[cancelled]",
    "[rate_limited]",
    "[budget_exceeded]",
)


def _has_dead_placeholder_prefix(msg: ChatMessage) -> bool:
    if msg.role != Role.ASSISTANT:
        return False
    text = (msg.content or "").strip()
    if not text:
        return False
    for prefix in _DROP_ASSISTANT_PLACEHOLDERS:
        if text == prefix or text.startswith(prefix + " "):
            return True
    return False


def _strip_dead_placeholders(history: list[ChatMessage]) -> list[ChatMessage]:
    orphan_tc_ids: set[str] = set()
    for m in history:
        if _has_dead_placeholder_prefix(m) and m.tool_calls:
            for tc in m.tool_calls:
                if tc.id:
                    orphan_tc_ids.add(tc.id)
    out: list[ChatMessage] = []
    for m in history:
        if _has_dead_placeholder_prefix(m):
            continue
        if (
            m.role == Role.TOOL
            and m.tool_call_id
            and m.tool_call_id in orphan_tc_ids
        ):
            continue
        out.append(m)
    return out


def _sanitize_tool_pairs(history: list[ChatMessage]) -> list[ChatMessage]:
    """Ensure every assistant(tool_calls) is immediately followed by tool results.

    For each assistant message with tool_calls, checks that the very next
    messages in the list are tool results covering every tool_call_id.
    Inserts synthetic results for any missing ones.  Also drops tool messages
    that appear without a preceding assistant that owns their tool_call_id.
    """
    out: list[ChatMessage] = []
    needs_repair = False
    for i, m in enumerate(history):
        if m.role == Role.ASSISTANT and m.tool_calls:
            pending = {tc.id for tc in m.tool_calls if tc.id}
            if not pending:
                out.append(m)
                continue
            answered_here: set[str] = set()
            j = i + 1
            while j < len(history) and history[j].role == Role.TOOL:
                answered_here.add(history[j].tool_call_id or "")
                j += 1
            unanswered = pending - answered_here
            if unanswered:
                needs_repair = True
            out.append(m)
            for tc in m.tool_calls:
                if tc.id in unanswered:
                    out.append(ChatMessage(
                        role=Role.TOOL,
                        content="[Tool result unavailable — interrupted before execution]",
                        tool_call_id=tc.id,
                        name=tc.name or "tool",
                    ))
        elif m.role == Role.TOOL and m.tool_call_id:
            has_parent = False
            for prev in reversed(out):
                if prev.role == Role.ASSISTANT and prev.tool_calls:
                    if any(tc.id == m.tool_call_id for tc in prev.tool_calls):
                        has_parent = True
                    break
                if prev.role not in (Role.TOOL,):
                    break
            if not has_parent:
                needs_repair = True
                continue
            out.append(m)
        else:
            out.append(m)

    return out if needs_repair else history


def _sanitize_loom_tool_pairs(msgs: list[lt.ChatMessage]) -> list[lt.ChatMessage]:
    """Loom-message variant of _sanitize_tool_pairs.

    Ensures every assistant(tool_calls) in *msgs* is followed by matching
    tool responses before the list is sent to a new loom iteration or retry.
    Inserts synthetic tool results for unanswered tool_call_ids and drops
    orphaned tool messages.  Returns the original list when no repair is
    needed, otherwise returns a repaired copy.
    """
    out: list[lt.ChatMessage] = []
    needs_repair = False
    for i, m in enumerate(msgs):
        if m.role == lt.Role.ASSISTANT and m.tool_calls:
            pending = {tc.id for tc in m.tool_calls if tc.id}
            if not pending:
                out.append(m)
                continue
            answered: set[str] = set()
            j = i + 1
            while j < len(msgs) and msgs[j].role == lt.Role.TOOL:
                answered.add(msgs[j].tool_call_id or "")
                j += 1
            unanswered = pending - answered
            if unanswered:
                needs_repair = True
            out.append(m)
            for tc in m.tool_calls:
                if tc.id in unanswered:
                    out.append(lt.ChatMessage(
                        role=lt.Role.TOOL,
                        content="[Tool result unavailable — interrupted before execution]",
                        tool_call_id=tc.id,
                        name=tc.name or "tool",
                    ))
        elif m.role == lt.Role.TOOL and m.tool_call_id:
            has_parent = False
            for prev in reversed(out):
                if prev.role == lt.Role.ASSISTANT and prev.tool_calls:
                    if any(tc.id == m.tool_call_id for tc in prev.tool_calls):
                        has_parent = True
                    break
                if prev.role != lt.Role.TOOL:
                    break
            if not has_parent:
                needs_repair = True
                continue
            out.append(m)
        else:
            out.append(m)
    return out if needs_repair else msgs


def _log_loom_event(etype: str | None, ev: dict[str, Any]) -> None:
    if etype == "error":
        log.warning(
            "loom event: type=error reason=%r status=%r retryable=%r message=%r",
            ev.get("reason"),
            ev.get("status_code"),
            ev.get("retryable"),
            (ev.get("message") or "")[:300],
        )
    elif etype == "done":
        log.warning(
            "loom event: type=done iters=%s model=%s in_tokens=%s out_tokens=%s stop_reason=%s",
            ev.get("iterations"),
            ev.get("model"),
            ev.get("input_tokens"),
            ev.get("output_tokens"),
            ev.get("stop_reason"),
        )
    else:
        log.debug(
            "loom event: type=%s keys=%s",
            etype,
            sorted(ev.keys())[:8] if isinstance(ev, dict) else "?",
        )


@dataclass
class _StreamTurnState:
    session_id: str | None
    model_id: str | None
    ctx_window: int
    user_msg_content: Any
    adapter: Any
    reasoning: ReasoningTracker
    tr: StreamTranslator
    retry_mgr: RetryManager
    history_snapshot: list[ChatMessage]
    loom_messages: list[lt.ChatMessage]
    _tool_budget: int
    _cumulative_tool_tokens: int = 0
    _budget_hint_injected: bool = False
    _tool_call_counts: dict[str, int] = field(default_factory=dict)
    _call_limits: dict[str, int] = field(default_factory=dict)
    _saw_loom_error: bool = False
    restart: bool = False
    finished: bool = False
    _fallback_attempted: bool = False
    thinking_q: asyncio.Queue[str] = field(default_factory=asyncio.Queue)
    q_task: asyncio.Task[str] | None = None
    had_sink_attr: bool = False
    loom_iter: Any = None
    loom_task: asyncio.Task[Any] | None = None
    # Drains queued user messages at tool-batch boundaries for mid-turn
    # injection (queue-then-inject). Items are ``{"qid": str, "text": str}``.
    drain_pending_inputs: Callable[[], list[dict[str, str]]] | None = None
    # Auto-continue rounds consumed this turn (stop_reason=length recovery).
    auto_continue_used: int = 0


class Agent:
    """Nexus façade over loom.Agent.

    Manages the LLM provider lifecycle, tool registry, HITL handlers
    (ask_user, terminal), and per-session trace logic. Exposes two execution
    modes — blocking (``run_turn``) and streaming (``run_turn_stream``) —
    translating internal loom events into the format expected by FastAPI routes.
    """

    def __init__(
        self,
        *,
        provider: LLMProvider,
        registry: SkillRegistry,
        trace: TraceCallback | None = None,
        provider_registry: Any | None = None,
        nexus_cfg: Any | None = None,
        ask_user_handler: AskUserHandler | None = None,
        home: AgentHome | None = None,
        permissions: AgentPermissions | None = None,
        tool_allowlist: set[str] | None = None,
    ) -> None:
        from .._loom_bridge import AgentHandlers

        self._nexus_provider = provider
        self._registry = registry
        self._trace = trace
        self._provider_registry = provider_registry
        self._nexus_cfg = nexus_cfg
        self._home = home
        self._permissions = permissions
        self._handlers = AgentHandlers(ask_user=ask_user_handler)
        self._turn_trace: list[dict[str, Any]] = []
        self._skills_touched: list[str] = []
        self._chosen_model: str | None = None
        # Soft auto-compact hysteresis: session_id → estimated input tokens at
        # the last soft-threshold compaction. Re-trigger only after ~15%
        # growth so a history sitting near the threshold isn't re-summarized
        # every turn.
        self._soft_compact_watermark: dict[str, int] = {}
        # Per-session estimator correction factor, learned from the provider's
        # reported input_tokens. See ``_record_token_calibration``.
        self._token_calibration: dict[str, float] = {}
        # Which context-overflow rescue rungs each session has already spent.
        # Bounded and evicted like the two maps above. This is what keeps the
        # rescue ladder from being re-climbed from the bottom every turn.
        self._rescue_ladder = RescueLadder()

        self._loom = build_loom_agent(
            nexus_provider=self._nexus_provider,
            registry=self._registry,
            handlers=self._handlers,
            provider_registry=self._provider_registry,
            get_nexus_cfg=lambda: self._nexus_cfg,
            # Turn-scoped, not instance-scoped: concurrent turns on this
            # shared Agent each see their own model (see context.CHOSEN_MODEL).
            get_chosen_model=lambda: current_chosen_model(self._chosen_model),
            get_turn_trace=lambda: self._turn_trace,
            on_trace_event=self._on_event,
            home=self._home,
            permissions=self._permissions,
            tool_allowlist=tool_allowlist,
        )
        self._loom._build_tools = self._filtered_tools
        self._sessions: Any | None = None

    def _on_event(self, kind: str, payload: dict[str, Any]) -> None:
        entry = {"event": kind, **payload}
        self._turn_trace.append(entry)
        if self._trace:
            self._trace(kind, payload)

    def _filtered_tools(self) -> list:
        from ..context import ALLOWED_TOOLS
        all_tools = self._loom._tools.specs()
        allowed = ALLOWED_TOOLS.get(None)
        if allowed is None:
            return all_tools
        return [t for t in all_tools if t.name in allowed]

    @property
    def _ask_user_handler(self) -> AskUserHandler | None:
        return self._handlers.ask_user

    @_ask_user_handler.setter
    def _ask_user_handler(self, value: AskUserHandler | None) -> None:
        self._handlers.ask_user = value

    @property
    def _terminal_handler(self) -> Any:
        return self._handlers.terminal

    @_terminal_handler.setter
    def _terminal_handler(self, value: Any) -> None:
        self._handlers.terminal = value

    @property
    def _dispatcher(self) -> Any:
        return self._handlers.dispatcher

    @_dispatcher.setter
    def _dispatcher(self, value: Any) -> None:
        self._handlers.dispatcher = value

    @property
    def _notify_user_handler(self) -> Any:
        return self._handlers.notify_user

    @_notify_user_handler.setter
    def _notify_user_handler(self, value: Any) -> None:
        self._handlers.notify_user = value

    @property
    def _page_handler(self) -> Any:
        return self._handlers.page

    @_page_handler.setter
    def _page_handler(self, value: Any) -> None:
        self._handlers.page = value

    @property
    def _site_credentials_handler(self) -> Any:
        return self._handlers.site_credentials

    @_site_credentials_handler.setter
    def _site_credentials_handler(self, value: Any) -> None:
        self._handlers.site_credentials = value

    @property
    def _browser_handler(self) -> Any:
        return self._handlers.browser

    @_browser_handler.setter
    def _browser_handler(self, value: Any) -> None:
        self._handlers.browser = value

    def _context_window_for(self, model_id: str | None) -> int:
        cfg = self._nexus_cfg
        resolved = model_id or getattr(getattr(cfg, "agent", None), "default_model", None)
        if cfg and resolved:
            for m in getattr(cfg, "models", []) or []:
                # Match on either key — every other call site (the precheck,
                # the usage/context-stats routes) matches both, so matching
                # only on ``id`` here meant a configured context_window was
                # ignored whenever the turn carried the upstream model_name.
                if resolved in (getattr(m, "id", None), getattr(m, "model_name", None)):
                    cw = int(getattr(m, "context_window", 0) or 0)
                    if cw > 0:
                        return cw
            fallback = known_context_window(resolved)
            if fallback > 0:
                return fallback
        return 0

    def _select_fallback_model(self, current_model: str | None, error_msg: str) -> str | None:
        """Select a fallback model when the current one is unavailable.

        Preference order: the configured ``agent.default_model`` (when it
        isn't the model that just failed and is actually available), else
        the first available model from the provider registry. Returns a
        different model ID from the registry, or None if no fallback is
        available.
        """
        if not self._provider_registry:
            return None

        available = self._provider_registry.available_model_ids()
        if not available:
            return None

        # The effective model of this turn: an empty model_id means the
        # default was used, so the default IS the model that failed —
        # falling back to it again would just retry the dead model.
        default_model = getattr(getattr(self._nexus_cfg, "agent", None), "default_model", None)
        current = current_model or default_model

        if default_model and default_model != current and default_model in available:
            return default_model

        # Otherwise the first available model other than the failed one.
        for m in available:
            if m != current:
                return m
        return None

    # Reasons that are transient by definition (loom's taxonomy): the turn
    # must keep the existing retry/cooldown behaviour instead of switching
    # models. ``server_error`` is deliberately absent — some providers
    # answer a dead model with a 500 whose body carries the unavailable
    # markers below, and that case should still fall back.
    _TRANSIENT_NO_FALLBACK_REASONS = frozenset({"rate_limit", "overloaded", "timeout"})

    def _is_model_unavailable_error(self, error_msg: str, reason: str) -> bool:
        """Check if the error indicates the model itself is unavailable (not just rate limited)."""
        # Never switch models on transient errors — the retry manager and
        # the rate-limit cooldown own those.
        if reason in self._TRANSIENT_NO_FALLBACK_REASONS:
            return False
        # Loom's own classification: 404s (and 400s carrying a model-name
        # pattern) classify as ``model_not_found`` (retryable=False). Trust
        # it before string-matching — the message alone misses variants
        # like "model 'x' does not exist" / "unknown model".
        if reason == "model_not_found":
            return True
        if not error_msg:
            return False
        msg = error_msg.lower()
        # z.ai "No deployments available", plus loom's _MODEL_NOT_FOUND_
        # PATTERNS — a stale model id (removed from the catalog, or the
        # provider renamed it) must fall back instead of blocking the turn.
        unavailable_indicators = [
            "no deployments available",
            "model not found",
            "model_not_found",
            "model unavailable",
            "deployment not found",
            "no capacity",
            "insufficient capacity",
            "model not deployed",
            "not available for this model",
            "is not a valid model",
            "invalid model",
            "does not exist",
            "no such model",
            "unknown model",
            "unsupported model",
        ]
        return any(indicator in msg for indicator in unavailable_indicators)

    def _log_llm_error(
        self,
        *,
        session_id: str | None,
        error_type: str,
        message: str | None = None,
        retryable: bool = False,
        retry_attempt: int | None = None,
        model_id: str | None = None,
        tokens_est: int | None = None,
        ctx_window: int | None = None,
    ) -> None:
        if self._sessions is None or not session_id:
            return
        try:
            self._sessions.log_error(
                session_id,
                error_type,
                message=message,
                model=model_id,
                retryable=retryable,
                retry_attempt=retry_attempt,
                tokens_in=tokens_est,
                context_window=ctx_window,
            )
        except Exception:  # noqa: BLE001
            pass

    def _resolve_provider(self, model_id: str | None) -> tuple[LLMProvider, str | None]:
        """Return (nexus_provider, upstream_model_name). Kept for app.py compat."""
        if self._provider_registry and model_id:
            try:
                provider, upstream = self._provider_registry.get_for_model(model_id)
                return provider, upstream
            except KeyError:
                pass
        return self._nexus_provider, None

    @staticmethod
    def _rebuild_loom_messages(
        nexus_msgs: list[ChatMessage],
        orig_loom_msgs: list[lt.ChatMessage],
    ) -> list[lt.ChatMessage]:
        from .._loom_bridge.message import _nexus_to_loom_message
        out: list[lt.ChatMessage] = []
        for nm, orig_lm in zip(nexus_msgs, orig_loom_msgs):
            lm = _nexus_to_loom_message(nm)
            rc = getattr(orig_lm, '_reasoning_content', None)
            if rc:
                lm._reasoning_content = rc  # type: ignore[attr-defined]
            out.append(lm)
        if len(nexus_msgs) > len(orig_loom_msgs):
            from .._loom_bridge.message import _nexus_to_loom_message as _conv
            for nm in nexus_msgs[len(orig_loom_msgs):]:
                out.append(_conv(nm))
        return out

    async def run_turn(
        self,
        user_message: str,
        *,
        history: list[ChatMessage] | None = None,
        context: str | None = None,
        model_id: str | None = None,
        attachments: list[ContentPart] | None = None,
    ) -> AgentTurn:
        self._turn_trace = []
        self._skills_touched = []
        self._chosen_model = model_id
        set_chosen_model(model_id)
        reset_turn_compaction_rounds()

        loom_messages: list[lt.ChatMessage] = []
        stripped: list[ChatMessage] = []
        if history:
            stripped = _strip_dead_placeholders(history)
            loom_messages = [_to_loom_message(m) for m in stripped]
            for nm, lm in zip(stripped, loom_messages):
                if nm.role == Role.ASSISTANT and nm.reasoning_content:
                    lm._reasoning_content = nm.reasoning_content  # type: ignore[attr-defined]

        pending = self._loom._pending_question
        annotated = _annotate_short_reply(user_message, pending)
        user_msg = _build_user_message(annotated or user_message, attachments)
        loom_messages.append(_to_loom_message(user_msg))

        loom_turn = await self._loom.run_turn(loom_messages, model_id=model_id)

        nexus_messages = [_from_loom_message(m) for m in loom_turn.messages]

        return AgentTurn(
            reply=loom_turn.reply,
            skills_touched=loom_turn.skills_touched,
            iterations=loom_turn.iterations,
            trace=list(self._turn_trace),
            messages=nexus_messages,
            input_tokens=loom_turn.input_tokens,
            output_tokens=loom_turn.output_tokens,
            tool_calls=loom_turn.tool_calls,
            model=loom_turn.model or self._chosen_model,
        )

    async def run_turn_stream(
        self,
        user_message: str,
        *,
        history: list[ChatMessage] | None = None,
        context: str | None = None,
        session_id: str | None = None,
        model_id: str | None = None,
        attachments: list[ContentPart] | None = None,
        resume_working_messages: list[lt.ChatMessage] | None = None,
        drain_pending_inputs: Callable[[], list[dict[str, str]]] | None = None,
    ) -> AsyncIterator[StreamEvent]:
        st = await self._prepare_stream_turn(
            user_message,
            history=history,
            session_id=session_id,
            model_id=model_id,
            attachments=attachments,
            resume_working_messages=resume_working_messages,
            drain_pending_inputs=drain_pending_inputs,
        )
        try:
            while st.loom_task is not None:
                done, _pending = await asyncio.wait(
                    {st.loom_task, st.q_task}, return_when=asyncio.FIRST_COMPLETED
                )
                if st.q_task in done:
                    text = st.q_task.result()
                    if text:
                        yield {"type": "thinking", "text": text}
                    st.q_task = asyncio.ensure_future(st.thinking_q.get())
                if st.loom_task not in done:
                    continue
                try:
                    raw = st.loom_task.result()
                except StopAsyncIteration:
                    st.loom_task = None
                    break
                st.loom_task = asyncio.ensure_future(st.loom_iter.__anext__())

                etype = raw.get("type") if isinstance(raw, dict) else getattr(raw, "type", None)
                ev = raw if isinstance(raw, dict) else raw.model_dump()
                _log_loom_event(etype, ev)

                if etype == "content_delta":
                    for sse_ev in st.tr.translate(ev, etype):
                        yield sse_ev
                    st.retry_mgr.delta_emitted = True

                elif etype in ("tool_call_delta", "tool_exec_start"):
                    for sse_ev in st.tr.translate(ev, etype):
                        yield sse_ev

                elif etype == "tool_exec_result":
                    async for sse_ev in self._handle_tool_exec_result(st, ev):
                        yield sse_ev
                    if st.finished:
                        return
                    if st.restart:
                        st.restart = False
                        continue

                elif etype == "limit_reached":
                    yield {"type": "limit_reached", "iterations": ev.get("iterations", 0)}

                elif etype == "context_overflow":
                    async for sse_ev in self._handle_context_overflow(st, ev):
                        yield sse_ev
                    # A rescued overflow restarts the loom stream on the
                    # rebuilt history; without this the turn would fall
                    # through and end despite the rescue having succeeded.
                    if st.restart:
                        st.restart = False
                        continue

                elif etype == "error":
                    async for sse_ev in self._handle_error_event(st, ev):
                        yield sse_ev
                    if st.restart:
                        st.restart = False
                        continue

                elif etype == "done":
                    async for sse_ev in self._handle_done_event(st, ev):
                        yield sse_ev
        finally:
            if st.had_sink_attr:
                st.adapter._thinking_sink = None  # type: ignore[attr-defined]
            st.reasoning.clear_adapter_map(st.adapter)
            for t in (st.loom_task, st.q_task):
                if t is not None and not t.done():
                    t.cancel()
            while not st.thinking_q.empty():
                try:
                    text = st.thinking_q.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if text:
                    yield {"type": "thinking", "text": text}

    # Soft-compact hysteresis state. Bounded so a long-lived daemon that has
    # seen thousands of sessions doesn't accumulate one entry per session
    # forever, and keyed only on real session ids — every sessionless turn
    # used to share the "" key, so unrelated turns suppressed each other's
    # compaction.
    _WATERMARK_MAX_ENTRIES = 256

    def _watermark_for(self, session_id: str | None) -> int:
        if not session_id:
            return 0
        return self._soft_compact_watermark.get(session_id, 0)

    def _remember_watermark(self, session_id: str | None, tokens: int) -> None:
        if not session_id:
            return
        wm = self._soft_compact_watermark
        if (
            session_id not in wm
            and len(wm) >= self._WATERMARK_MAX_ENTRIES
        ):
            # Insertion-ordered: drop the oldest tracked sessions.
            for stale in list(wm)[: max(1, self._WATERMARK_MAX_ENTRIES // 8)]:
                wm.pop(stale, None)
        wm[session_id] = max(tokens, wm.get(session_id, 0))

    # ── estimator calibration ──────────────────────────────────────────────
    # The token estimate is a chars/token heuristic, but the provider reports
    # the *actual* input size with every turn. That number used to be read
    # only for an empty-response diagnostic and then discarded, so estimator
    # drift (dense languages, unusual tokenizers, tool-schema overhead above
    # the flat 12K assumption) silently ate the safety margin.
    #
    # The correction is clamped to never go below 1.0: it can only make us
    # compact *earlier*, never later. Under-compacting is the failure mode
    # that costs a turn; over-compacting costs a summary.
    _CALIBRATION_MIN = 1.0
    _CALIBRATION_MAX = 2.0
    # Exponential moving average weight for a new observation.
    _CALIBRATION_ALPHA = 0.3

    def _calibration_for(self, session_id: str | None) -> float:
        if not session_id:
            return 1.0
        return self._token_calibration.get(session_id, 1.0)

    def _record_token_calibration(
        self, session_id: str | None, actual_input_tokens: int, working_messages: Any
    ) -> None:
        """Fold this turn's real input size into the session's correction factor."""
        if not session_id or not actual_input_tokens or actual_input_tokens <= 0:
            return
        try:
            from .overflow import TOOLS_AND_SYSTEM_OVERHEAD, estimate_tokens

            # What our model *thought* the last call would cost: the working
            # set plus the system-prompt/tool-schema overhead the provider
            # also counts but our message estimate excludes.
            modelled = estimate_tokens(working_messages or []) + TOOLS_AND_SYSTEM_OVERHEAD
            if modelled <= 0:
                return
            observed = actual_input_tokens / modelled
            ratio = max(self._CALIBRATION_MIN, min(self._CALIBRATION_MAX, observed))
            prev = self._token_calibration.get(session_id)
            new = (
                ratio
                if prev is None
                else prev * (1 - self._CALIBRATION_ALPHA) + ratio * self._CALIBRATION_ALPHA
            )
            # Re-clamp: float rounding in the moving average can land a hair
            # outside the band even when every input was inside it.
            new = max(self._CALIBRATION_MIN, min(self._CALIBRATION_MAX, new))
            cal = self._token_calibration
            if session_id not in cal and len(cal) >= self._WATERMARK_MAX_ENTRIES:
                for stale in list(cal)[: max(1, self._WATERMARK_MAX_ENTRIES // 8)]:
                    cal.pop(stale, None)
            cal[session_id] = new
            if new > 1.05:
                log.debug(
                    "token calibration for %s: observed=%.2f factor=%.2f "
                    "(actual=%d vs modelled=%d)",
                    session_id, observed, new, actual_input_tokens, modelled,
                )
        except Exception:
            log.debug("token calibration failed", exc_info=True)

    def _seed_session_notes(
        self, history: list[ChatMessage], session_id: str
    ) -> list[ChatMessage]:
        """Prepend the persisted session-memory summary when the live history
        carries none.

        Covers resumes after external history truncation and fork children:
        the note is the point-in-time snapshot from the last compaction
        (``persist_session_summary``), so reseeding is LLM-free and instant.
        """
        from .summarize import _SUMMARY_PREFIX, load_session_summary
        if any(
            m.role == Role.SYSTEM and (m.content or "").startswith(_SUMMARY_PREFIX)
            for m in history
        ):
            return history
        notes = load_session_summary(session_id)
        if not notes:
            return history
        log.info("Seeding session %s from persisted session notes", session_id)
        return [
            ChatMessage(
                role=Role.SYSTEM,
                content=f"{_SUMMARY_PREFIX} — auto-generated summary]\n{notes}",
            )
        ] + history

    async def _prepare_stream_turn(
        self,
        user_message: str,
        *,
        history: list[ChatMessage] | None,
        session_id: str | None,
        model_id: str | None,
        attachments: list[ContentPart] | None,
        resume_working_messages: list[lt.ChatMessage] | None,
        drain_pending_inputs: Callable[[], list[dict[str, str]]] | None = None,
    ) -> _StreamTurnState:
        self._turn_trace = []
        self._skills_touched = []
        self._chosen_model = model_id
        set_chosen_model(model_id)
        reset_turn_compaction_rounds()

        loom_messages: list[lt.ChatMessage] = []
        stripped_history: list[ChatMessage] = []
        if resume_working_messages is not None:
            loom_messages = list(resume_working_messages)
            stripped_history = [_from_loom_message(m) for m in resume_working_messages]
        elif history:
            stripped_history = _sanitize_tool_pairs(_strip_dead_placeholders(history))
            if session_id:
                stripped_history = self._seed_session_notes(stripped_history, session_id)

        ctx_window = self._context_window_for(model_id or self._chosen_model)
        effective_window = ctx_window if ctx_window > 0 else _DEFAULT_FALLBACK_WINDOW

        loom_messages = [_to_loom_message(m) for m in stripped_history]
        for nm, lm in zip(stripped_history, loom_messages):
            if nm.role == Role.ASSISTANT and nm.reasoning_content:
                lm._reasoning_content = nm.reasoning_content  # type: ignore[attr-defined]

        from ..context import (
            CONTEXT_PRESSURE,
            CURRENT_CONTEXT_WINDOW,
            CURRENT_HISTORY,
            DEGRADED_CONTEXT,
            TOOL_BUDGET_EXCEEDED,
            reset_turn_overflow_rescues,
        )
        CURRENT_HISTORY.set(stripped_history)
        CURRENT_CONTEXT_WINDOW.set(effective_window)
        TOOL_BUDGET_EXCEEDED.set(False)
        CONTEXT_PRESSURE.set("")
        # A session the rescue ladder has already degraded stays degraded:
        # re-advertising the full prompt and tool set would walk straight back
        # into the overflow that triggered it.
        DEGRADED_CONTEXT.set(self._rescue_ladder.is_degraded(session_id or ""))
        reset_turn_overflow_rescues()
        _tool_budget = 0
        _scrape_call_limit = 0
        _session_tool_budget = 0
        if self._nexus_cfg:
            agent_cfg = getattr(self._nexus_cfg, "agent", None)
            if agent_cfg:
                from .budget import (
                    effective_session_tool_budget,
                    effective_turn_tool_budget,
                )
                from .overflow import usable_tokens as _usable_tokens

                # The configured values are ceilings for a window that can
                # afford them. On a short-context model 15K of tool results is
                # more than the whole budget, so the "synthesize now" hint
                # would only fire after the overflow it exists to prevent.
                _budget_room = _usable_tokens(effective_window)
                _tool_budget = effective_turn_tool_budget(
                    int(getattr(agent_cfg, "tool_budget_tokens", 0) or 0), _budget_room
                )
                _session_tool_budget = effective_session_tool_budget(
                    int(getattr(agent_cfg, "session_tool_budget_tokens", 0) or 0),
                    _budget_room,
                )
            scrape_cfg = getattr(self._nexus_cfg, "scrape", None)
            if scrape_cfg:
                _scrape_call_limit = int(getattr(scrape_cfg, "max_scrape_calls", 0) or 0)

        pending = self._loom._pending_question
        annotated = _annotate_short_reply(user_message, pending)
        user_msg_text = annotated or user_message
        user_msg = _build_user_message(user_msg_text, attachments)
        user_msg_content = user_msg.content
        if resume_working_messages is None:
            loom_messages.append(_to_loom_message(user_msg))

        _auto_compacted_history: list[ChatMessage] | None = None

        # Pre-turn compaction triggers:
        #   (a) cross-turn cumulative tool-result budget exceeded (the
        #       death-spiral guard), or
        #   (b) soft full-context threshold crossed — estimated input for the
        #       upcoming turn is at/above ``agent.auto_compact_threshold_pct``
        #       percent of the usable window. Counters context rot before the
        #       hard overflow; gated by a 15% growth watermark so it doesn't
        #       re-fire every turn once near the line.
        _trigger_reason = ""
        _force_summarize = False
        if stripped_history:
            if _session_tool_budget > 0:
                from .budget import estimate_session_tool_tokens
                _session_tool_tok = estimate_session_tool_tokens(stripped_history)
                if _session_tool_tok > _session_tool_budget:
                    _trigger_reason = (
                        f"cross-turn tool budget exceeded: "
                        f"{_session_tool_tok // 1024}K > {_session_tool_budget // 1024}K tokens"
                    )
            if not _trigger_reason:
                _agent_cfg = getattr(self._nexus_cfg, "agent", None) if self._nexus_cfg else None
                _pct = int(getattr(_agent_cfg, "auto_compact_threshold_pct", 0) or 0)
                if _pct > 0:
                    from .budget import should_soft_compact
                    from .overflow import usable_tokens
                    _usable = max(1, usable_tokens(effective_window))
                    _est = check_overflow(loom_messages, context_window=effective_window).estimated_input_tokens
                    # Correct the heuristic by what this session's provider
                    # actually charged last turn (>= 1.0, so this can only
                    # pull the trigger earlier).
                    _cal = self._calibration_for(session_id)
                    _est = int(_est * _cal)
                    if should_soft_compact(
                        _est, _usable, _pct, self._watermark_for(session_id)
                    ):
                        _trigger_reason = (
                            f"soft threshold {_pct}% crossed: ~{_est // 1024}K / "
                            f"{_usable // 1024}K usable tokens (calibration {_cal:.2f})"
                        )
            if not _trigger_reason:
                #   (c) message-count ceiling — hundreds of small turns stay
                #       under the token budget while still degrading recall.
                #       Forces the summary, since the zone is green and
                #       nothing else would act; collapsing those turns is
                #       what brings the count back down.
                from .overflow import check_message_count
                if check_message_count(stripped_history):
                    _trigger_reason = (
                        f"message-count ceiling reached: {len(stripped_history)} messages"
                    )
                    _force_summarize = True
        if _trigger_reason:
            log.info(
                "Pre-turn compaction (%s) — triggering compact_and_summarize",
                _trigger_reason,
            )
            from .compact import compact_and_summarize
            # provider.chat wants the *upstream* model name, not the registry
            # id ("lmstudio/deepseek-…"), and the provider that serves it —
            # same resolution every other compact_and_summarize caller uses.
            _cp_model = model_id or self._chosen_model
            _cp_provider, _cp_upstream = self._resolve_provider(_cp_model)
            compacted, _cs_report = await compact_and_summarize(
                stripped_history,
                context_window=effective_window,
                session_id=session_id,
                model_id=_cp_upstream or _cp_model,
                provider=_cp_provider,
                strategy="auto",
                force_summarize=_force_summarize,
            )
            if _cs_report.compact_report.compacted > 0 or _cs_report.summarized:
                log.info(
                    "Cross-turn compaction: compacted=%d summarized=%s tokens %dK→%dK",
                    _cs_report.compact_report.compacted,
                    _cs_report.summarized,
                    _cs_report.tokens_before // 1024,
                    _cs_report.tokens_after // 1024,
                )
                stripped_history = compacted
                _auto_compacted_history = compacted
                loom_messages = [_to_loom_message(m) for m in compacted]
                for nm, lm in zip(compacted, loom_messages):
                    if nm.role == Role.ASSISTANT and nm.reasoning_content:
                        lm._reasoning_content = nm.reasoning_content  # type: ignore[attr-defined]
                loom_messages.append(_to_loom_message(user_msg))
            self._remember_watermark(session_id, _cs_report.tokens_after)

        ctx_window = self._context_window_for(model_id or self._chosen_model)
        check = check_overflow(loom_messages, context_window=ctx_window)
        if check.estimated_input_tokens > 100_000:
            log.warning(
                "High token usage: ~%dK estimated input tokens for session %s, model %s",
                check.estimated_input_tokens // 1024, session_id, model_id,
            )
        # Overflow rescue is now delegated to loom's per-iteration
        # ``resolve_overflow`` (wired in _builder via NexusCompactor), so the
        # turn is handed to loom regardless of the pre-flight estimate. If the
        # compactor can't bring it under budget, loom emits OverflowEvent,
        # which the in-loop ``context_overflow`` branch below surfaces as the
        # SSE error (with the same actions payload this block used to emit).

        _history_snapshot = list(_auto_compacted_history if _auto_compacted_history is not None else (history or []))

        adapter = getattr(self._loom, "_provider", None)
        reasoning = ReasoningTracker()
        reasoning.hydrate_adapter_map(adapter, stripped_history)

        retry_mgr = RetryManager()
        _tool_call_counts: dict[str, int] = {}
        _call_limits: dict[str, int] = {}
        if _scrape_call_limit > 0:
            _call_limits["web_scrape"] = _scrape_call_limit

        tr = StreamTranslator(
            on_event=self._on_event,
            reasoning=reasoning,
            adapter=adapter,
            history_snapshot=_history_snapshot,
            user_msg_content=user_msg_content,
            sessions=self._sessions,
            session_id=session_id,
            trace_getter=lambda: list(self._turn_trace),
            skills_touched_getter=lambda: list(self._skills_touched),
            chosen_model=model_id or self._chosen_model,
            handlers=self._handlers,
        )
        tr.working_messages = list(loom_messages)

        thinking_q: asyncio.Queue[str] = asyncio.Queue()
        had_sink_attr = adapter is not None and hasattr(adapter, "_thinking_sink")
        if had_sink_attr:
            adapter._thinking_sink = thinking_q.put_nowait  # type: ignore[attr-defined]

        log.warning(
            "Agent.run_turn_stream → loom: model_id=%s msgs=%d (system=%d, user=%d, assistant=%d, tool=%d) ctx_window=%d",
            model_id, len(loom_messages),
            sum(1 for m in loom_messages if m.role == lt.Role.SYSTEM),
            sum(1 for m in loom_messages if m.role == lt.Role.USER),
            sum(1 for m in loom_messages if m.role == lt.Role.ASSISTANT),
            sum(1 for m in loom_messages if m.role == lt.Role.TOOL),
            ctx_window,
        )
        loom_iter = self._loom.run_turn_stream(loom_messages, model_id=model_id).__aiter__()
        loom_task: asyncio.Task[Any] | None = asyncio.ensure_future(loom_iter.__anext__())
        q_task: asyncio.Task[str] = asyncio.ensure_future(thinking_q.get())

        return _StreamTurnState(
            session_id=session_id,
            model_id=model_id,
            ctx_window=ctx_window,
            user_msg_content=user_msg_content,
            adapter=adapter,
            reasoning=reasoning,
            tr=tr,
            retry_mgr=retry_mgr,
            history_snapshot=_history_snapshot,
            loom_messages=loom_messages,
            _tool_budget=_tool_budget,
            _tool_call_counts=_tool_call_counts,
            _call_limits=_call_limits,
            thinking_q=thinking_q,
            q_task=q_task,
            had_sink_attr=had_sink_attr,
            loom_iter=loom_iter,
            loom_task=loom_task,
            drain_pending_inputs=drain_pending_inputs,
        )
    def _restart_loom_stream(self, st: _StreamTurnState) -> None:
        # The main loop schedules the next ``__anext__`` before dispatching
        # an event, so an in-flight LLM call from the abandoned iterator may
        # still be running — cancel it or every restart wastes a call.
        if st.loom_task is not None and not st.loom_task.done():
            st.loom_task.cancel()
        st.tr.working_messages = _sanitize_loom_tool_pairs(st.tr.working_messages)
        st.tr.reset_iteration()
        st.loom_iter = self._loom.run_turn_stream(
            st.tr.working_messages, model_id=st.model_id
        ).__aiter__()
        st.loom_task = asyncio.ensure_future(st.loom_iter.__anext__())

    @staticmethod
    def _tool_batch_complete(working: list[lt.ChatMessage]) -> bool:
        """True when every tool call of the current assistant batch has its
        tool message appended — the safe boundary to inject a user message
        without breaking the assistant(tool_calls) → tool pairing."""
        last_tcs: list[Any] = []
        answered: set[str] = set()
        saw_batch = False
        for m in working:
            if m.role == lt.Role.ASSISTANT:
                last_tcs = list(getattr(m, "tool_calls", None) or [])
                answered = set()
                saw_batch = bool(last_tcs)
            elif m.role == lt.Role.TOOL and m.tool_call_id:
                answered.add(m.tool_call_id)
        if not saw_batch:
            return False
        return all(tc.id in answered for tc in last_tcs)

    async def _handle_tool_exec_result(
        self, st: _StreamTurnState, ev: dict[str, Any],
    ) -> AsyncIterator[StreamEvent]:
        result_text = ev.get("text") or ""
        tool_name = ev.get("name", "")

        parked_request_id = parse_parked_sentinel(result_text)
        if parked_request_id:
            for sse_ev in st.tr.translate(ev, "tool_exec_result"):
                yield sse_ev
            st.finished = True
            return

        tcid = ev.get("tool_call_id") or st.tr.last_tool_exec_id or ""
        tc_name = ev.get("name") or st.tr.last_tool_exec_name or tool_name
        st.tr.working_messages.append(
            lt.ChatMessage(
                role=lt.Role.TOOL,
                content=result_text,
                tool_call_id=tcid,
                name=tc_name,
            )
        )

        # Queue-then-inject: drain queued user messages at the first safe
        # boundary (whole tool batch answered) and restart the loom stream
        # so the model sees them on its next call — same rails as the
        # mid-turn compaction restart.
        if st.drain_pending_inputs is not None and self._tool_batch_complete(
            st.tr.working_messages
        ):
            pending = st.drain_pending_inputs()
            if pending:
                yield {
                    "type": "tool_exec_result",
                    "name": tool_name,
                    **tool_result_fields(result_text),
                }
                for item in pending:
                    st.tr.working_messages.append(
                        lt.ChatMessage(role=lt.Role.USER, content=item["text"])
                    )
                for item in pending:
                    yield {
                        "type": "user_injected",
                        "qid": item["qid"],
                        "text": item["text"],
                        "origin": item.get("origin", "web"),
                        "session_id": st.session_id,
                    }
                log.info(
                    "mid-turn: injected %d queued user message(s), restarting loom stream",
                    len(pending),
                )
                self._restart_loom_stream(st)
                st.restart = True
                return

        bc = check_tool_budget(
            st._cumulative_tool_tokens, result_text,
            budget=st._tool_budget,
            call_counts=st._tool_call_counts,
            tool_name=tool_name,
            call_limits=st._call_limits,
        )
        st._cumulative_tool_tokens = bc.cumulative_tool_tokens
        if bc.exceeded and not st._budget_hint_injected:
            st._budget_hint_injected = True
            from ..context import TOOL_BUDGET_EXCEEDED
            TOOL_BUDGET_EXCEEDED.set(True)
            if bc.call_limit_exceeded:
                lim_tool, lim_count = bc.call_limit_exceeded
                log.warning(
                    "Tool call limit exceeded: %d %s calls in turn",
                    lim_count, lim_tool,
                )
            else:
                log.warning(
                    "Tool budget exceeded: %d/%d tokens after %s",
                    bc.cumulative_tool_tokens, st._tool_budget, tool_name,
                )

        if st.ctx_window > 0 and len(st.tr.working_messages) > 6:
            from .compact import auto_compact, compact_failed_scrapes
            from .overflow import (
                estimate_tokens,
                profile_for_window,
                tools_and_system_overhead,
                usable_tokens,
            )
            from .zones import classify_zone

            # Profile-aware, not the bare floor constant: classifying a 13K
            # overhead as 7K puts the zone two steps too optimistic, so the
            # mid-turn rescue fired late (or never) on exactly the windows
            # that needed it earliest.
            _overhead = tools_and_system_overhead(profile_for_window(st.ctx_window))
            class _WM:
                pass
            _wm_compat = []
            for _wm in st.tr.working_messages:
                _o = _WM()
                _o.content = _wm.content
                _o.role = _wm.role
                _o.tool_calls = getattr(_wm, "tool_calls", None)
                _wm_compat.append(_o)
            _est_tok = estimate_tokens(_wm_compat) if _wm_compat else 0
            _zone = classify_zone(_est_tok, st.ctx_window, tools_overhead=_overhead)
            # Push the pressure at the model instead of waiting for it to ask.
            # Nothing used to tell it: compaction silently shrank the history
            # under it, so it kept calling tools and re-reading what had just
            # been trimmed — the loop the compaction round guard exists to
            # break. A remaining-token number it can act on turns that into a
            # decision to wrap up.
            from ..context import CONTEXT_PRESSURE
            from .budget import context_pressure_hint

            CONTEXT_PRESSURE.set(
                context_pressure_hint(
                    _zone, max(0, usable_tokens(st.ctx_window) - _est_tok)
                )
            )
            _need_loom_restart = False
            if _zone in ("yellow", "orange", "red"):
                from .._loom_bridge.message import _loom_to_nexus_message
                _nexus_wm = [_loom_to_nexus_message(m) for m in st.tr.working_messages]
                _nexus_wm, _n_cleaned = compact_failed_scrapes(_nexus_wm)
                if _n_cleaned > 0:
                    log.info(
                        "Mid-turn: cleaned %d failed scrape results (zone=%s, %dK tokens)",
                        _n_cleaned, _zone, _est_tok // 1024,
                    )
                    _need_loom_restart = True
                    st.tr.working_messages = self._rebuild_loom_messages(_nexus_wm, st.tr.working_messages)
            if _zone in ("orange", "red"):
                if not _need_loom_restart:
                    from .._loom_bridge.message import _loom_to_nexus_message
                    _nexus_wm = [_loom_to_nexus_message(m) for m in st.tr.working_messages]
                _nexus_wm, _mid_report = auto_compact(_nexus_wm)
                if _mid_report.compacted > 0:
                    log.info(
                        "Mid-turn: auto_compact compacted=%d saved=%d bytes (zone=%s)",
                        _mid_report.compacted, _mid_report.saved_bytes, _zone,
                    )
                    _need_loom_restart = True
                    st.tr.working_messages = self._rebuild_loom_messages(_nexus_wm, st.tr.working_messages)
            if _need_loom_restart:
                self._restart_loom_stream(st)
                st.restart = True
                return

        st.tr.reset_iteration()
        st.retry_mgr.delta_emitted = False
        st.retry_mgr.reset_all()
        fields = tool_result_fields(result_text)
        # ``preview`` kept for legacy trace consumers (AssistantMessage,
        # SkillWizard); new clients read ``result_preview``/``result``.
        self._on_event("tool_result", {"name": tool_name, "preview": fields["result_preview"], **fields})
        yield {
            "type": "tool_exec_result",
            "name": tool_name,
            **fields,
        }

    async def _handle_context_overflow(
        self, st: _StreamTurnState, ev: dict[str, Any],
    ) -> AsyncIterator[StreamEvent]:
        self._log_llm_error(
            session_id=st.session_id,
            error_type="context_overflow",
            message=ev.get("message", "context overflow"),
            model_id=st.model_id,
            tokens_est=ev.get("estimated_input_tokens", 0),
            ctx_window=ev.get("context_window", 0),
        )

        # Overflow is a condition to recover from, not a verdict. Climb the
        # rescue ladder (trim → degrade → checkpoint) instead of ending the turn;
        # both guards live in overflow_rescue, which is also what stops the
        # ladder from being re-climbed every turn.
        from .overflow_rescue import (
            exhausted_detail,
            record_rescue,
            rescue_budget_exhausted,
        )

        rescue_enabled = bool(
            getattr(
                getattr(self._nexus_cfg, "agent", None), "context_rescue", True
            )
        )
        rung = (
            None
            if (not rescue_enabled or rescue_budget_exhausted())
            else self._rescue_ladder.next_rung(st.session_id)
        )
        if rung is not None:
            record_rescue()
            self._rescue_ladder.mark_used(st.session_id, rung)
            async for sse_ev in self._rescue_context_overflow(st, ev, rung):
                yield sse_ev
            if st.restart:
                return

        est = int(ev.get("estimated_input_tokens", 0) or 0)
        window = int(ev.get("context_window", 0) or 0) or st.ctx_window
        tried = self._rescue_ladder.rungs_used(st.session_id)
        yield {
            "type": "error",
            "detail": exhausted_detail(est, window, tried) if tried
            else ev.get("message", "context overflow"),
            "reason": "context_overflow",
            "retryable": False,
            "status_code": None,
            "estimated_input_tokens": est,
            "context_window": window,
            "actions": ["compact_history", "new_session", "switch_model"],
            "rescues_tried": tried,
        }

    async def _rescue_context_overflow(
        self, st: _StreamTurnState, ev: dict[str, Any], rung: str,
    ) -> AsyncIterator[StreamEvent]:
        """Apply one rescue rung and restart the turn's loom stream.

        Sets ``st.restart`` on success, which tells the caller the turn is
        continuing. Leaves it unset when the rung could not shrink anything, so
        the caller falls through to the error — a rung that silently did
        nothing must not consume the turn.
        """
        from ..context import DEGRADED_CONTEXT
        from .._loom_bridge.message import _loom_to_nexus_message
        from .compact import compact_and_summarize, hard_trim
        from .overflow import usable_tokens
        from .overflow_rescue import RUNG_DEGRADE, RUNG_CHECKPOINT

        est = int(ev.get("estimated_input_tokens", 0) or 0)
        window = int(ev.get("context_window", 0) or 0) or st.ctx_window

        if rung == RUNG_DEGRADE:
            # Shrink the *fixed* per-call cost for the rest of the session:
            # minimal prompt tier + narrowed core tool set. This is the rung
            # that matters when the window is small enough that no amount of
            # history trimming leaves usable room, because the prompt and tool
            # schemas were the thing filling it.
            DEGRADED_CONTEXT.set(True)
            log.warning(
                "Context rescue [degrade]: session %s dropped to the minimal "
                "prompt and tool tier for the rest of the session",
                st.session_id,
            )

        nexus_wm = [_loom_to_nexus_message(m) for m in st.tr.working_messages]
        if rung == RUNG_CHECKPOINT:
            # Checkpoint into a summary and carry on from it — the window
            # starts over without losing the thread.
            try:
                nexus_wm, report = await compact_and_summarize(
                    nexus_wm,
                    context_window=window,
                    provider=self._nexus_provider,
                    session_id=st.session_id,
                    model_id=st.model_id,
                    strategy="aggressive",
                )
                log.warning(
                    "Context rescue [checkpoint]: summarized %d→%d tokens (session %s)",
                    report.tokens_before, report.tokens_after, st.session_id,
                )
            except Exception:
                log.warning("Context rescue [checkpoint]: summarization failed", exc_info=True)

        # Every rung ends with a guaranteed fit. The budget is recomputed here
        # because ``degrade`` has just changed what the fixed cost will be.
        target = max(0, usable_tokens(window))
        trimmed, elided = (nexus_wm, 0)
        if target > 0:
            trimmed, elided = hard_trim(
                list(nexus_wm), target_tokens=target, session_id=st.session_id
            )

        before = len(st.tr.working_messages)
        if rung != RUNG_DEGRADE and len(trimmed) >= before and not elided:
            # Nothing to give: let the caller report exhaustion rather than
            # restarting into the identical overflow.
            log.warning(
                "Context rescue [%s]: nothing left to shrink (%d messages, "
                "~%d tokens vs %d usable)",
                rung, before, est, target,
            )
            return

        try:
            await st.loom_task
        except StopAsyncIteration:
            pass
        except Exception:  # noqa: BLE001
            pass

        log.warning(
            "Context rescue [%s]: %d→%d messages (%d elided), restarting turn "
            "(session %s, ~%d tokens vs %d usable)",
            rung, before, len(trimmed), elided, st.session_id, est, target,
        )
        yield {
            "type": "reconnecting",
            "attempt": 1,
            "max_attempts": 1,
            "delay_seconds": 0.0,
            "reason": f"context_rescue_{rung}",
        }
        st.tr.working_messages = self._rebuild_loom_messages(
            trimmed, st.tr.working_messages
        )
        st.retry_mgr.delta_emitted = False
        st.retry_mgr.reset_all()
        self._restart_loom_stream(st)
        st.restart = True

    async def _handle_error_event(
        self, st: _StreamTurnState, ev: dict[str, Any],
    ) -> AsyncIterator[StreamEvent]:
        retryable = bool(ev.get("retryable", False))

        if st.retry_mgr.should_clean_retry(ev):
            try:
                await st.loom_task
            except StopAsyncIteration:
                pass
            except Exception:  # noqa: BLE001
                pass
            delay = st.retry_mgr.get_backoff()
            log.warning(
                "loom auto-retry: attempt=%d/%d delay=%.1fs reason=%r "
                "(message=%r)",
                st.retry_mgr.attempts + 1, RetryManager.MAX_RETRIES,
                delay, ev.get("reason"),
                (ev.get("message") or "")[:200],
            )
            yield {
                "type": "reconnecting",
                "attempt": st.retry_mgr.attempts + 1,
                "max_attempts": RetryManager.MAX_RETRIES,
                "delay_seconds": delay,
                "reason": ev.get("reason") or "",
            }
            await asyncio.sleep(delay)
            st.retry_mgr.increment()
            st.retry_mgr.delta_emitted = False
            self._restart_loom_stream(st)
            st.restart = True
            return

        if st.retry_mgr.should_mid_stream_retry(ev):
            try:
                await st.loom_task
            except StopAsyncIteration:
                pass
            except Exception:  # noqa: BLE001
                pass
            st.tr.materialise_assistant_if_needed()
            last_asst = st.tr.working_messages[-1] if st.tr.working_messages else None
            if (
                last_asst
                and last_asst.role == lt.Role.ASSISTANT
                and last_asst.tool_calls
            ):
                for _tc in last_asst.tool_calls:
                    st.tr.working_messages.append(lt.ChatMessage(
                        role=lt.Role.TOOL,
                        content=f"[Connection interrupted before {_tc.name} could execute]",
                        tool_call_id=_tc.id,
                        name=_tc.name,
                    ))
            st.tr.working_messages.append(lt.ChatMessage(
                role=lt.Role.USER,
                content="[Connection was interrupted. Continue your response from where you left off.]",
            ))
            delay = st.retry_mgr.get_backoff()
            log.warning(
                "loom mid-stream retry: attempt=%d/%d delay=%.1fs reason=%r "
                "partial_len=%d",
                st.retry_mgr.attempts + 1, RetryManager.MAX_RETRIES,
                delay, ev.get("reason"),
                len(st.tr.full_text),
            )
            yield {
                "type": "reconnecting",
                "attempt": st.retry_mgr.attempts + 1,
                "max_attempts": RetryManager.MAX_RETRIES,
                "delay_seconds": delay,
                "reason": "mid_stream_disconnect",
            }
            await asyncio.sleep(delay)
            st.retry_mgr.increment()
            st.retry_mgr.delta_emitted = False
            self._restart_loom_stream(st)
            st.restart = True
            return

        if st.retry_mgr.should_post_retry_compaction(ev):
            from .._loom_bridge.message import _loom_to_nexus_message
            from .compact import auto_compact

            _nexus_wm = [_loom_to_nexus_message(m) for m in st.tr.working_messages]
            compacted_wm, compact_report = auto_compact(_nexus_wm)
            if compact_report.compacted > 0:
                try:
                    await st.loom_task
                except StopAsyncIteration:
                    pass
                except Exception:  # noqa: BLE001
                    pass
                st.retry_mgr.mark_post_compaction()
                log.warning(
                    "Post-retry compaction: compacted=%d saved=%d bytes, "
                    "retrying with %d→%d messages",
                    compact_report.compacted, compact_report.saved_bytes,
                    len(st.tr.working_messages), len(compacted_wm),
                )
                yield {
                    "type": "reconnecting",
                    "attempt": RetryManager.MAX_RETRIES + 1,
                    "max_attempts": RetryManager.MAX_RETRIES + 1,
                    "delay_seconds": 2.0,
                    "reason": "post_retry_compaction",
                }
                await asyncio.sleep(2.0)
                st.retry_mgr.reset_all()
                st.tr.working_messages = self._rebuild_loom_messages(
                    compacted_wm, st.tr.working_messages
                )
                st.retry_mgr.delta_emitted = False
                self._restart_loom_stream(st)
                st.restart = True
                return

        # Model fallback: if the error indicates the model itself is unavailable
        # (not just rate limited), and we haven't tried a fallback yet, switch
        # models and let the turn continue on the fallback model. One attempt
        # only — if the fallback ALSO fails, the error below surfaces as usual
        # (partial-turn banner) instead of looping.
        error_msg = ev.get("message") or ""
        error_reason = ev.get("reason") or ""
        if (not st._fallback_attempted
                and self._is_model_unavailable_error(error_msg, error_reason)
                and self._provider_registry):
            fallback_model = self._select_fallback_model(st.model_id, error_msg)
            if fallback_model and fallback_model != st.model_id:
                failed_model = (
                    st.model_id
                    or getattr(getattr(self._nexus_cfg, "agent", None), "default_model", None)
                    or ""
                )
                st._fallback_attempted = True
                log.warning(
                    "Model unavailable (%s), falling back from %s to %s",
                    error_reason, st.model_id, fallback_model,
                )
                # Record the ORIGINAL failure before switching — the fallback
                # must not silence it; llm_errors is the audit trail.
                self._log_llm_error(
                    session_id=st.session_id,
                    error_type=error_reason or "model_not_found",
                    message=(error_msg or "")[:2000],
                    retryable=False,
                    model_id=failed_model,
                    ctx_window=st.ctx_window,
                )
                st.model_id = fallback_model
                # Update context window for new model
                st.ctx_window = self._context_window_for(fallback_model) or st.ctx_window
                st.retry_mgr.reset_all()
                st.retry_mgr.delta_emitted = False
                self._restart_loom_stream(st)
                st.restart = True
                yield {
                    "type": "reconnecting",
                    "attempt": 1,
                    "max_attempts": 1,
                    "delay_seconds": 0,
                    "reason": f"model_fallback:{fallback_model}",
                    "failed_model": failed_model,
                    "fallback_model": fallback_model,
                    # Human-readable non-blocking notice; the UI shows it on
                    # the reconnecting status line instead of blocking with
                    # a HITL prompt.
                    "notice": f"⚠️ model {failed_model} unavailable — using {fallback_model}",
                }
                return

        st._saw_loom_error = True
        self._log_llm_error(
            session_id=st.session_id,
            error_type=ev.get("reason") or "llm_error",
            message=(ev.get("message") or "")[:2000],
            retryable=retryable,
            retry_attempt=st.retry_mgr.attempts if st.retry_mgr.attempts > 0 else None,
            model_id=st.model_id,
            tokens_est=check_overflow(st.loom_messages, context_window=st.ctx_window or 0).estimated_input_tokens if st.ctx_window > 0 else None,
            ctx_window=st.ctx_window,
        )
        error_reason = ev.get("reason") or ""
        if error_reason == "rate_limit" and st.session_id and self._sessions is not None:
            try:
                from datetime import datetime, timedelta

                # Use provider's reset time if available, otherwise default to 60s
                rate_limit_reset = ev.get("rate_limit_reset")
                if rate_limit_reset:
                    retry_after = datetime.fromisoformat(rate_limit_reset)
                    cooldown = max(1, int((retry_after - datetime.now(UTC)).total_seconds()))
                else:
                    cooldown = 60
                    retry_after = datetime.now(UTC) + timedelta(seconds=cooldown)

                wm_json = json.dumps(
                    [{"role": m.role.value if hasattr(m.role, "value") else str(m.role),
                      "content": m.content if isinstance(m.content, str) else json.dumps(m.content, default=str),
                      "tool_calls": [{"id": tc.id, "name": tc.name, "arguments": tc.arguments} for tc in (m.tool_calls or [])] if m.tool_calls else None,
                      "tool_call_id": m.tool_call_id, "name": m.name}
                     for m in st.tr.working_messages],
                    default=str,
                )
                self._sessions.pause_turn(
                    st.session_id,
                    user_message=st.user_msg_content,
                    working_messages_json=wm_json,
                    retry_after_iso=retry_after.isoformat(),
                    model_id=st.model_id,
                    error_detail=(ev.get("message") or "")[:500],
                )
                yield {
                    "type": "paused_for_cooldown",
                    "retry_after": retry_after.isoformat(),
                    "estimated_seconds": cooldown,
                    "reason": error_reason,
                }
            except Exception:
                log.debug("failed to persist paused turn", exc_info=True)
        yield st.tr.format_error(ev)

    async def _handle_done_event(
        self, st: _StreamTurnState, ev: dict[str, Any],
    ) -> AsyncIterator[StreamEvent]:
        model_used = ev.get("model") or self._chosen_model
        reply_text = st.tr.full_text
        stop_reason = ev.get("stop_reason")
        if stop_reason == "length":
            cap = resolved_output_cap(self._nexus_cfg, st.model_id)
            log.warning(
                "turn ended truncated (model=%s, stop_reason=length, reply_len=%d, "
                "output_cap=%s, auto_continue=%d)",
                model_used, len(reply_text), cap or "provider-default",
                st.auto_continue_used,
            )
            # Recovery first: resume the model invisibly and stitch the text.
            # Only when the auto-continue budget is exhausted (or the
            # truncation is mid-tool-call, which can't be safely resumed) does
            # the banner reach the user.
            if self._maybe_auto_continue(st):
                return
            yield {
                "type": "error",
                "detail": "The response got longer than the model can write in one go.",
                "reason": "length",
                "retryable": True,
                "status_code": None,
                "output_cap": cap or None,
            }
        elif not reply_text and stop_reason not in ("tool_use",) and not st._saw_loom_error:
            usage_in = ev.get("input_tokens") or 0
            usage_out = ev.get("output_tokens") or 0
            log.warning(
                "turn ended with empty reply "
                "(model=%s, stop_reason=%s, iters=%s, in_tokens=%s, out_tokens=%s)",
                model_used, stop_reason, ev.get("iterations"),
                usage_in, usage_out,
            )
            self._log_llm_error(
                session_id=st.session_id,
                error_type="empty_response",
                message=f"stop_reason={stop_reason} iters={ev.get('iterations')} in={usage_in} out={usage_out}",
                model_id=st.model_id,
                tokens_est=usage_in,
                ctx_window=st.ctx_window,
            )
            est_in = check_overflow(
                st.loom_messages, context_window=st.ctx_window or 0
            ).estimated_input_tokens
            likely_overflow = st.ctx_window > 0 and est_in > st.ctx_window * 70 // 100
            err: dict[str, Any] = {
                "type": "error",
                "detail": "The model returned an empty response.",
                "reason": "empty_response",
                "retryable": True,
                "status_code": None,
            }
            if likely_overflow:
                err["detail"] += (
                    f" Likely cause: history is at ~{est_in:,}/{st.ctx_window:,} "
                    f"tokens — compact the session and try again."
                )
                err["likely_cause"] = "context_overflow"
                err["estimated_input_tokens"] = est_in
                err["context_window"] = st.ctx_window
                err["actions"] = ["compact_history", "new_session"]
            yield err
        if not st.tr.materialised_for_iter:
            st.reasoning.capture(st.adapter)

        # Auto-continue rounds are a transport detail — fold them into one
        # assistant message before anything downstream (calibration estimate,
        # persistence, next-turn history) sees the synthetic marker.
        if st.auto_continue_used:
            _stitch_continuations(st.tr.working_messages)

        # Close the estimator loop: the provider just told us the real input
        # size for this turn. Feed it back so the next turn's soft-compact
        # decision is corrected for this model's actual tokenization instead
        # of trusting the chars/token heuristic outright.
        self._record_token_calibration(
            st.session_id, ev.get("input_tokens") or 0, st.tr.working_messages
        )

        persisted_messages = st.tr.build_persisted_messages(ev)
        st.reasoning.stamp_onto(persisted_messages, st.history_snapshot)

        yield {
            "type": "done",
            "session_id": st.session_id,
            "reply": reply_text,
            "trace": list(self._turn_trace),
            "skills_touched": ev.get("skills_touched") or list(self._skills_touched),
            "iterations": ev.get("iterations", 0),
            "messages": persisted_messages,
            "usage": {
                "input_tokens": ev.get("input_tokens", 0),
                "output_tokens": ev.get("output_tokens", 0),
                "tool_calls": ev.get("tool_calls", 0),
                "model": model_used,
                # Prompt-cache accounting. The nexus providers and the loom
                # adapter both already parse these; nothing surfaced them, so
                # there was no way to tell whether caching was working.
                # Absent from the turn event = 0, which reads as "no cache".
                "cache_read_tokens": ev.get("cache_read_tokens", 0),
                "cache_write_tokens": ev.get("cache_write_tokens", 0),
            },
        }

    def _auto_continue_budget(self) -> int:
        """``[agent].auto_continue_max`` — rounds of silent truncation
        recovery. Read per turn so config edits apply without a restart."""
        agent_cfg = getattr(self._nexus_cfg, "agent", None)
        try:
            return int(getattr(agent_cfg, "auto_continue_max", 2) or 0)
        except (TypeError, ValueError):
            return 2

    def _maybe_auto_continue(self, st: _StreamTurnState) -> bool:
        """Resume the model after an output-cap truncation, invisibly.

        Appends the partial reply plus a synthetic continuation message to the
        working set and restarts the loom stream on the mid-turn rails (same
        mechanism as queued-message injection). Deltas keep flowing into the
        same reply; ``_stitch_continuations`` folds the rounds into one clean
        transcript when the turn finally settles. False when the feature is
        off, the budget is spent, or the truncation is mid-tool-call — a cut
        JSON argument can't be safely resumed, so that case still surfaces.
        """
        budget = self._auto_continue_budget()
        if budget <= 0 or st.auto_continue_used >= budget:
            return False
        # A tool call cut mid-JSON would replay as broken arguments; and an
        # empty reply has nothing to continue from (the empty_response path
        # owns that case).
        if st.tr.pending_tcs or not st.tr.full_text.strip():
            return False
        st.tr.materialise_assistant_if_needed()
        st.tr.working_messages.append(
            lt.ChatMessage(role=lt.Role.USER, content=_CONTINUE_INSTRUCTION)
        )
        st.auto_continue_used += 1
        self._restart_loom_stream(st)
        return True

    async def continue_after_hitl(
        self,
        *,
        session_id: str,
        request_id: str,
        answer: Any,
    ) -> AsyncIterator[StreamEvent]:
        """Resume a parked turn after the user answers via the bell or push."""
        if self._sessions is None:
            raise RuntimeError("continue_after_hitl: session_store not wired")
        row = self._sessions.get_hitl_pending(request_id)
        if row is None:
            raise LookupError(f"no parked request: {request_id!r}")

        try:
            raw_snapshot = json.loads(row.get("parked_messages_json") or "[]")
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"corrupt parked snapshot for {request_id!r}"
            ) from exc

        if not raw_snapshot:
            raise RuntimeError(
                f"parked snapshot for {request_id!r} is empty — cannot resume"
            )

        # Secret form fields (e.g. passwords) are redacted before the
        # answer is replayed into the LLM context — the resumed turn sees
        # the same "[redacted]" shape the live (non-parked) path produces
        # via AskUserResult.to_text.
        from ..form_schema import redact_secret_fields

        answer = redact_secret_fields(row.get("fields"), answer)

        loom_messages: list[lt.ChatMessage] = []
        for m in raw_snapshot:
            try:
                loom_messages.append(lt.ChatMessage(**m))
            except Exception:  # noqa: BLE001
                loom_messages.append(
                    lt.ChatMessage(
                        role=lt.Role(m.get("role", "user")),
                        content=m.get("content"),
                    )
                )

        if isinstance(answer, str):
            tool_content = answer
        else:
            try:
                tool_content = json.dumps(answer, ensure_ascii=False)
            except (TypeError, ValueError):
                tool_content = str(answer)
        loom_messages.append(
            lt.ChatMessage(
                role=lt.Role.TOOL,
                content=tool_content,
                tool_call_id=row["tool_call_id"],
                name="ask_user",
            )
        )

        last_assistant = next(
            (m for m in reversed(loom_messages) if m.role == lt.Role.ASSISTANT),
            None,
        )
        if last_assistant and last_assistant.content:
            from .helpers import _extract_pending_question
            self._loom._pending_question = _extract_pending_question(
                last_assistant.content
            )
        else:
            self._loom._pending_question = None

        self._turn_trace = []
        self._skills_touched = []
        self._chosen_model = row.get("model_id") or self._chosen_model
        set_chosen_model(self._chosen_model)
        reset_turn_compaction_rounds()

        history_snapshot = [_from_loom_message(m) for m in loom_messages[:-1]]
        adapter = getattr(self._loom, "_provider", None)

        reasoning = ReasoningTracker()
        reasoning.hydrate_adapter_map(adapter, history_snapshot)

        tr = StreamTranslator(
            on_event=self._on_event,
            reasoning=reasoning,
            adapter=adapter,
            history_snapshot=history_snapshot,
            user_msg_content="",
            sessions=self._sessions,
            session_id=session_id,
            trace_getter=lambda: list(self._turn_trace),
            skills_touched_getter=lambda: list(self._skills_touched),
            chosen_model=self._chosen_model,
        )
        tr.working_messages = list(loom_messages)

        async for raw in self._loom.run_turn_stream(
            loom_messages, model_id=self._chosen_model,
        ):
            etype = raw.get("type") if isinstance(raw, dict) else getattr(raw, "type", None)
            ev = raw if isinstance(raw, dict) else raw.model_dump()

            if etype == "done":
                if not tr.materialised_for_iter:
                    reasoning.capture(adapter)
                persisted_messages = tr.build_persisted_messages(ev)
                reasoning.stamp_onto_prefix_only(persisted_messages, history_snapshot)
                model_used = ev.get("model") or self._chosen_model
                yield {
                    "type": "done",
                    "session_id": session_id,
                    "reply": tr.full_text,
                    "trace": list(self._turn_trace),
                    "skills_touched": ev.get("skills_touched") or list(self._skills_touched),
                    "iterations": ev.get("iterations", 0),
                    "messages": persisted_messages,
                    "usage": {
                        "input_tokens": ev.get("input_tokens", 0),
                        "output_tokens": ev.get("output_tokens", 0),
                        "tool_calls": ev.get("tool_calls", 0),
                        "model": model_used,
                    },
                }
            else:
                for sse_ev in tr.translate(ev, etype):
                    yield sse_ev

    async def aclose(self) -> None:
        """Shut down the LLM provider and provider registry, releasing HTTP connections."""
        await self._nexus_provider.aclose()
        if self._provider_registry:
            await self._provider_registry.aclose()
