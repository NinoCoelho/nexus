"""Detached chat-turn runner.

Decouples the agent loop from the SSE request lifetime so a chat turn
survives client disconnects (machine sleep, tab close, network blip).

The runner is spawned as a detached ``asyncio.Task`` by ``POST /chat/stream``.
It drives ``Agent.run_turn_stream``, publishes every event to the session
pub-sub bus, and persists the final/partial result. The HTTP handler
(and the resume endpoint ``GET /chat/{sid}/turn/stream``) merely subscribe
to the bus — they forward events to the SSE response without driving the loop.

When the SSE subscriber dies (client disconnect), only the subscriber task
is cancelled; the runner keeps going. A reconnecting client calls
``GET /chat/{sid}/turn/stream``, which subscribes with replay and picks up
the full turn from the beginning.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from ...agent.context import CURRENT_SESSION_ID
from ..events import SessionEvent
from ..routes._streaming import TurnAccumulator

if TYPE_CHECKING:
    from ...agent.loop import Agent
    from ..job_tracker import JobTracker
    from ..session_store import SessionStore

log = logging.getLogger(__name__)


@dataclass
class QueuedInput:
    """A user message received while a turn was already running."""

    qid: str
    text: str
    # Surface the message came from ("web" | "telegram" | "coordinator") —
    # keeps its own identity through mid-turn injection and chained turns.
    origin: str = "web"
    # Team/cascade passes must run as **chained turns**, never mid-turn
    # injections: injected at a tool-batch boundary they collapse into the
    # running turn and the last-mentioned persona wins, so the fan-out
    # silently breaks (and a bot→bot cascade would loop inside one turn).
    chain_only: bool = False


@dataclass
class ChatTurnRunner:
    """Drives one agent turn as a detached task.

    Attributes are set by the caller (chat_stream route) before ``start()``.
    """

    agent: Agent
    store: SessionStore
    session_id: str
    message: str
    context: str
    model_id: str
    pre_turn_history: list[Any]
    attachment_parts: list[Any] | None
    resume_working_messages: list[Any] | None
    tracker: JobTracker
    turn_job_id: str
    publish_job_event: Any  # callable
    is_voice: bool = False
    # Surface that launched this turn ("web" | "telegram" | "coordinator").
    # Subscribers (e.g. the Telegram reply streamer) use it to tell web
    # turns from gateway turns. Default "web" matches the /chat/stream path.
    origin: str = "web"
    acc: TurnAccumulator = field(default_factory=TurnAccumulator)
    task: asyncio.Task[Any] | None = None
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    # Follow-up messages sent while this turn is running. Injected at the
    # next tool-batch boundary (``drain_pending``) or chained as follow-up
    # turns when the current turn ends first (``_next_queued``).
    queue: list[QueuedInput] = field(default_factory=list)
    _finalized: bool = False
    # ── Bot→bot cascade state (team sessions only) ─────────────────────
    # Budget of team passes (round fan-out + mention cascade) this runner
    # may still chain; when it hits 0 mid-cascade the cap event fires and
    # the user can grant more rounds via POST /sessions/{sid}/team/continue.
    _cascade_budget: int = 0
    _cascade_capped: bool = False

    # ── Registry ────────────────────────────────────────────────────────

    def start(self) -> asyncio.Task[Any]:
        """Spawn the runner as a detached task and register it."""
        # Announce the turn (and its origin) before the first delta so bus
        # subscribers can prepare per-turn state — the Telegram streamer
        # echoes web-originated user messages from this event. The echoed
        # message is display-cleaned (a side-panel <context> pointer must
        # not be echoed raw into other channels); the runner keeps the
        # full text for the LLM.
        from ..message_display import display_fields

        _display_msg, _team_pass = display_fields(self.message)
        self._publish({
            "type": "turn_started",
            "session_id": self.session_id,
            "origin": self.origin,
            "message": _display_msg,
            **({"team_pass": _team_pass} if _team_pass else {}),
        })
        self.task = asyncio.create_task(self._run(), name=f"chat-turn-{self.session_id}")
        _running_turns[self.session_id] = self
        # Release the slot via done-callback as well: a task cancelled
        # before its first scheduling step throws into the coroutine *before*
        # `_run`'s try/finally engages, so the finally-based pop never runs
        # and the stale entry made every later wait-for-idle check hang
        # (observed as the telegram suite's "turn runners did not finish"
        # cascade). Done-callbacks always run, whatever ended the task.
        self.task.add_done_callback(lambda _t: self._release_registry_slot())
        return self.task

    def _release_registry_slot(self) -> None:
        if _running_turns.get(self.session_id) is self:
            _running_turns.pop(self.session_id, None)

    def cancel(self) -> bool:
        """Cancel the detached task. Returns True if a live task was cancelled."""
        if self.task is not None and not self.task.done():
            self.task.cancel()
            return True
        return False

    # ── Queue (messages sent while this turn runs) ──────────────────────

    def enqueue(self, text: str, origin: str = "web", *, chain_only: bool = False) -> str | None:
        """Queue a follow-up message for mid-turn injection or chaining.

        Returns the queue id, or ``None`` when the runner already
        finalized (the caller should start a normal turn instead).
        Race-free: the runner's final drain check (``_next_queued``) sets
        ``_finalized`` without any await in between, so on the event loop
        an ``enqueue`` either lands before that check (and is chained)
        or sees ``_finalized`` and bails — an acked message is never lost.
        """
        if self._finalized:
            return None
        qid = uuid4().hex[:12]
        self.queue.append(QueuedInput(qid=qid, text=text, origin=origin, chain_only=chain_only))
        return qid

    def remove_queued(self, qid: str) -> bool:
        """Drop a still-queued message (user clicked the chip's × )."""
        for i, item in enumerate(self.queue):
            if item.qid == qid:
                del self.queue[i]
                self._publish({
                    "type": "queue_removed",
                    "qid": qid,
                    "session_id": self.session_id,
                    "reason": "removed",
                })
                return True
        return False

    def drain_pending(self) -> list[dict[str, str]]:
        """Drain the injectable queue for mid-turn injection.

        Called by the agent loop at tool-batch boundaries (via the
        ``drain_pending_inputs`` callback) — the drained messages are
        appended to the working context as user messages. **Chain-only**
        items (team/cascade passes) are deliberately left behind: they are
        delivered by the chained-turn loop in ``_run`` so each pass gets
        its own turn and persona.
        """
        injectable = [q for q in self.queue if not q.chain_only]
        if injectable:
            self.queue = [q for q in self.queue if q.chain_only]
            # The newest speaker's surface steers the remaining iterations:
            # the extension gate (browser tool on/off) and the prompt's
            # surface block read TURN_SURFACE per LLM call, so a panel
            # message injected into a web turn must flip it (and vice-versa).
            from ...agent.context import TURN_SURFACE

            TURN_SURFACE.set(injectable[-1].origin)
        return [{"qid": q.qid, "text": q.text, "origin": q.origin} for q in injectable]

    def _drop_queue(self, reason: str) -> None:
        for item in self.queue:
            self._publish({
                "type": "queue_removed",
                "qid": item.qid,
                "session_id": self.session_id,
                "reason": reason,
            })
        self.queue.clear()

    def _next_queued(self) -> QueuedInput | None:
        """Pop the next queued input, or finalize the runner (see enqueue)."""
        if self.queue:
            return self.queue.pop(0)
        self._finalized = True
        return None

    def _begin_chained_turn(self, nxt: QueuedInput) -> None:
        """Re-arm the runner for a follow-up turn with a queued message."""
        from ...agent.llm import ChatMessage as _CM
        from ...agent.llm import Role as _R

        session = self.store.get(self.session_id)
        fresh_history = list(session.history) if session else []
        try:
            self.store.replace_history(
                self.session_id, fresh_history + [_CM(role=_R.USER, content=nxt.text)]
            )
        except Exception:
            log.exception("queued-turn user message persist failed")
        self.pre_turn_history = fresh_history
        self.message = nxt.text
        if session is not None and session.context:
            self.context = session.context
        self.attachment_parts = None
        self.resume_working_messages = None
        self.acc = TurnAccumulator()
        self.started_at = datetime.now(UTC)
        self.origin = nxt.origin
        # Chained turn speaks with the queued message's surface — keep the
        # gate + prompt surface block in sync (same rationale as drain_pending).
        from ...agent.context import TURN_SURFACE

        TURN_SURFACE.set(self.origin)

    # ── Bot→bot cascade (team sessions) ─────────────────────────────────
    #
    # After every settled turn, the runner scans the reply for @mentions of
    # team colleagues and queues a chained marker turn per new mention —
    # the mentioned bot answers in the same conversation, its reply is
    # scanned in turn, and so on until a reply mentions nobody new, the
    # budget runs out (cap event; the user can grant more rounds), or the
    # user cancels (/cancel and Stop drop the queue including cascade
    # passes).

    def _queue_cascade_passes(self) -> None:
        """Queue chained passes for team members @mentioned in the reply."""
        if self._cascade_capped and self._cascade_budget <= 0:
            return
        try:
            from ...agent.bots import TEAM_MARKER, cascade_mentions, turn_speaker_id

            team = self.store.get_team(self.session_id)
            if not team:
                return
            reply = (self.acc.accumulated_text or "").strip()
            if not reply:
                return
            # Resolve bots against the runner's own sessions DB (the app's
            # store in production, the test's tmp store in tests) — not the
            # home default, which may point elsewhere.
            from ...server.project_store import ProjectStore

            pstore = ProjectStore(self.store._db_path)
            session = self.store.get(self.session_id)
            speaker = turn_speaker_id(
                self.message,
                team=team,
                own_project_id=getattr(session, "project_id", None),
                project_store=pstore,
            )
            targets = cascade_mentions(
                reply, team=team, speaker_id=speaker, project_store=pstore
            )
            if not targets:
                return
            queued_texts = {q.text for q in self.queue}
            for t in targets:
                if self._cascade_budget <= 0:
                    if not self._cascade_capped:
                        self._cascade_capped = True
                        self._publish({
                            "type": "team_cascade_capped",
                            "session_id": self.session_id,
                            "max": self._cascade_max(),
                            "pending": t["bot"]["handle"],
                        })
                    return
                if t["marker"] in queued_texts:
                    continue
                qid = self.enqueue(t["marker"], origin="team", chain_only=True)
                if qid:
                    queued_texts.add(t["marker"])
                    self._publish({
                        "type": "user_enqueued",
                        "qid": qid,
                        "text": t["marker"].replace(TEAM_MARKER, "").strip(),
                        "origin": "team",
                        "session_id": self.session_id,
                    })
        except Exception:
            log.debug("bot cascade scan failed", exc_info=True)

    def _cascade_max(self) -> int:
        try:
            from ...config_file import load_cached as _load_cfg

            return int(_load_cfg().agent.bot_cascade_max)
        except Exception:  # noqa: BLE001
            return 15

    def extend_cascade(self, extra: int | None = None) -> int:
        """Grant more cascade rounds (user asked the team to keep going).
        Returns the new budget. Uncaps so future scans queue again."""
        add = extra if extra is not None else self._cascade_max()
        self._cascade_budget += add
        self._cascade_capped = False
        return self._cascade_budget

    # ── Main loop ───────────────────────────────────────────────────────

    async def _run(self) -> None:
        token = CURRENT_SESSION_ID.set(self.session_id)
        from ...agent.context import TURN_SURFACE

        surface_token = TURN_SURFACE.set(self.origin)
        self.store._trace_suppressed.add(self.session_id)
        # Bot→bot cascade budget — counts every chained team pass (round
        # fan-out + mention cascade), so a team can never run forever.
        try:
            from ...config_file import load_cached as _load_cfg

            self._cascade_budget = int(_load_cfg().agent.bot_cascade_max)
        except Exception:  # noqa: BLE001 — config hiccup shouldn't kill the turn
            self._cascade_budget = 15
        try:
            await self._drive_loop()
            # Chained turns: queued messages that arrived during the turn
            # but were never injected (no tool-batch boundary) run as
            # follow-up turns on the same runner, so the open SSE stream
            # keeps flowing past the first `done`.
            while True:
                # Persist each completed turn BEFORE the next one chains —
                # `_begin_chained_turn` re-reads history from the DB, and
                # the old single-persist-at-the-end dropped every reply
                # but the last (the lead's answer vanished from round
                # fan-outs and bot→bot cascades).
                self._persist()
                # Bot→bot cascade: when the settled reply @mentions team
                # colleagues, queue their turn so the conversation between
                # bots continues until a reply mentions nobody new —
                # bounded by the cascade budget (cap event when it ends).
                self._queue_cascade_passes()
                nxt = self._next_queued()
                if nxt is None:
                    break
                from ..message_display import display_fields as _display_fields

                _inj_text, _inj_pass = _display_fields(nxt.text)
                self._publish({
                    "type": "user_injected",
                    "qid": nxt.qid,
                    "text": _inj_text,
                    "origin": nxt.origin,
                    "session_id": self.session_id,
                    **({"team_pass": _inj_pass} if _inj_pass else {}),
                })
                self._begin_chained_turn(nxt)
                if nxt.origin == "team":
                    self._cascade_budget = max(0, self._cascade_budget - 1)
                await self._drive_loop()
        except asyncio.CancelledError:
            self.acc.partial_status = "cancelled"
            self._drop_queue("cancelled")
            self._publish_terminal_error(
                detail="cancelled by user",
                reason="cancelled",
            )
        except Exception as exc:
            log.exception("chat_turn_runner crashed")
            self.acc.partial_status = "crashed"
            self._drop_queue("turn_error")
            self._publish_terminal_error(
                detail=f"{type(exc).__name__}: {exc}",
            )
        finally:
            # Best-effort cleanup below — the registry pop is delegated to
            # the done-callback (see `_release_registry_slot`) so no raise
            # here can strand a dead runner in `_running_turns`.
            try:
                self._persist()
            except Exception:
                log.exception("turn persist failed")
            try:
                self.tracker.done(self.turn_job_id, publish_fn=self.publish_job_event)
            except Exception:
                log.exception("turn job tracker close failed")
            self.store._trace_suppressed.discard(self.session_id)
            # Terminal marker: subscribers keep the SSE open past `done`
            # (chained turns) and only close on this event.
            try:
                self._publish({
                    "type": "turn_settled",
                    "session_id": self.session_id,
                    "origin": self.origin,
                })
            except Exception:
                log.exception("turn_settled publish failed")
            try:
                CURRENT_SESSION_ID.reset(token)
                TURN_SURFACE.reset(surface_token)
            except ValueError:
                log.debug("CURRENT_SESSION_ID reset across contexts")

    async def _drive_loop(self) -> None:
        from ...agent.llm import LLMTransportError, MalformedOutputError
        from ...config_file import load_cached as load_config
        from ...voice_ack import _AckTrigger, emit_completion_ack, emit_start_ack
        from ..routes._streaming import build_done_sse  # noqa: F401 — not used here but documents format

        cfg = load_config()
        tts_cfg = cfg.tts
        ack_wanted = self.is_voice or tts_cfg.ack_mode == "always"
        ack_active = (
            ack_wanted
            and tts_cfg.enabled
            and tts_cfg.ack_enabled
            and getattr(self.agent, "_provider_registry", None) is not None
        )

        if self.is_voice and ack_active:
            asyncio.create_task(emit_start_ack(
                agent=self.agent, store=self.store,
                trigger=_AckTrigger(
                    user_text=self.message,
                    session_id=self.session_id,
                ),
                cfg=cfg,
            ))

        SPECULATIVE_WORD_THRESHOLD = 80
        completion_task: asyncio.Task[Any] | None = None

        try:
            async for event in self.agent.run_turn_stream(
                self.message,
                history=self.pre_turn_history,
                context=self.context,
                session_id=self.session_id,
                model_id=self.model_id or None,
                attachments=self.attachment_parts or None,
                resume_working_messages=self.resume_working_messages,
                drain_pending_inputs=self.drain_pending,
            ):
                etype = event.get("type")

                if etype == "delta":
                    if (
                        ack_active
                        and completion_task is None
                        and len(self.acc.accumulated_text.split()) >= SPECULATIVE_WORD_THRESHOLD
                    ):
                        snapshot = self.acc.accumulated_text
                        completion_task = asyncio.create_task(emit_completion_ack(
                            agent=self.agent, store=self.store,
                            trigger=_AckTrigger(
                                user_text=self.message,
                                session_id=self.session_id,
                                full_reply=snapshot,
                            ),
                            cfg=cfg,
                        ))
                    self.acc.process_event(event)
                    self._publish(event)

                elif etype == "done":
                    self.acc.final_messages = event.get("messages")
                    usage = event.get("usage") or {}
                    try:
                        self.store.bump_usage(
                            self.session_id,
                            model=usage.get("model"),
                            input_tokens=int(usage.get("input_tokens") or 0),
                            output_tokens=int(usage.get("output_tokens") or 0),
                            tool_calls=int(usage.get("tool_calls") or 0),
                        )
                    except Exception:
                        log.exception("bump_usage failed")

                    # Record cost for model routing analytics
                    try:
                        from ...routing import CostTracker
                        from ...home import home_dir

                        cost_db = home_dir() / "routing_costs.db"
                        tracker = CostTracker(cost_db)
                        tracker.record_usage(
                            session_id=self.session_id,
                            model=usage.get("model") or self.model_id or "",
                            input_tokens=int(usage.get("input_tokens") or 0),
                            output_tokens=int(usage.get("output_tokens") or 0),
                        )
                    except Exception:
                        log.debug("cost tracking failed", exc_info=True)

                    done_event = dict(event)
                    done_event["model"] = usage.get("model") or self.model_id
                    self._publish(done_event)
                    if ack_active and completion_task is None:
                        asyncio.create_task(emit_completion_ack(
                            agent=self.agent, store=self.store,
                            trigger=_AckTrigger(
                                user_text=self.message,
                                session_id=self.session_id,
                                full_reply=event.get("reply", ""),
                            ),
                            cfg=cfg,
                        ))

                elif etype == "error":
                    reason = event.get("reason")
                    if reason and reason not in ("interrupted", "cancelled"):
                        self.acc.partial_status = reason
                    self._publish(event)

                else:
                    self.acc.process_event(event)
                    self._publish(event)

        except (LLMTransportError, MalformedOutputError) as exc:
            self.acc.partial_status = "llm_error"
            detail = str(exc)
            reason: str | None = None
            retryable: bool | None = None
            status_code = getattr(exc, "status_code", None)
            rate_limit_reset: str | None = None
            try:
                from ...error_classifier import (
                    budget_exceeded_detail,
                    classify_with_reset,
                    is_budget_exceeded,
                )
                if is_budget_exceeded(exc):
                    self.acc.partial_status = "budget_exceeded"
                    reason = "budget_exceeded"
                    retryable = False
                    bd = budget_exceeded_detail(exc)
                    if bd:
                        detail = bd
                else:
                    _classified = classify_with_reset(exc)
                    _reason = _classified.reason.value
                    if _reason == "timeout":
                        self.acc.partial_status = "upstream_timeout"
                    # Capture rate limit reset time if available
                    if _reason == "rate_limit":
                        rate_limit_reset = _classified.error_context.get("rate_limit_reset")
            except Exception:
                pass
            if reason is None:
                try:
                    from ...error_classifier import classify_with_reset
                    classified = classify_with_reset(exc)
                    reason = classified.reason.value
                    retryable = classified.retryable
                    if classified.user_facing_summary:
                        detail = f"{classified.user_facing_summary} ({detail})"
                    if reason == "rate_limit":
                        rate_limit_reset = classified.error_context.get("rate_limit_reset")
                except Exception:
                    pass
            try:
                self.store.log_error(
                    self.session_id,
                    reason or "llm_error",
                    message=detail[:2000],
                    status_code=status_code,
                    retryable=retryable or False,
                )
            except Exception:
                pass
            self._publish_terminal_error(
                detail=detail,
                reason=reason,
                retryable=retryable,
                status_code=status_code,
                rate_limit_reset=rate_limit_reset,
            )

    # ── Publishing helpers ──────────────────────────────────────────────

    def _publish(self, event: dict[str, Any]) -> None:
        """Publish a run_turn_stream event to the session bus.

        ``json_safe`` strips live domain objects (``ChatMessage``s ride
        the ``done`` event) — subscribers serialise with ``json.dumps``
        and a raw object crashed the SSE channel mid-turn-completion
        (2026-11 "spinner forever" bug).
        """
        from ..events import json_safe

        self.store.publish(
            self.session_id,
            SessionEvent(kind=event.get("type", "message"), data=json_safe(event)),
        )

    def _publish_terminal_error(
        self,
        *,
        detail: str,
        reason: str | None = None,
        retryable: bool | None = None,
        status_code: int | None = None,
        rate_limit_reset: str | None = None,
    ) -> None:
        """Publish an error event followed by a synthetic done event."""
        payload: dict[str, Any] = {
            "type": "error",
            "detail": detail,
            "reason": reason,
            "retryable": retryable,
            "status_code": status_code,
        }
        if rate_limit_reset:
            payload["rate_limit_reset"] = rate_limit_reset
        self._publish(payload)
        self._publish({
            "type": "done",
            "session_id": self.session_id,
            "reply": "",
            "trace": [],
            "skills_touched": [],
            "iterations": 0,
            "usage": {},
            "messages": None,
            "model": self.model_id,
        })

    def _persist(self) -> None:
        from ..routes.chat_stream_helpers import persist_stream_turn
        persist_stream_turn(
            store=self.store,
            session_id=self.session_id,
            final_messages=self.acc.final_messages,
            pre_turn_history=self.pre_turn_history,
            user_message=self.message,
            accumulated_text=self.acc.accumulated_text,
            accumulated_tools=self.acc.accumulated_tools,
            partial_status=self.acc.partial_status,
            turn_origin=self.origin,
        )


# ── Module-level registry ──────────────────────────────────────────────

_running_turns: dict[str, ChatTurnRunner] = {}


def get_running_turn(session_id: str) -> ChatTurnRunner | None:
    """Return the active ChatTurnRunner for a session, if any."""
    runner = _running_turns.get(session_id)
    if runner is not None and runner.task is not None and not runner.task.done():
        return runner
    return None


def cancel_running_turn(session_id: str) -> bool:
    """Cancel the active turn for a session. Returns True if something was cancelled."""
    runner = _running_turns.get(session_id)
    if runner is not None:
        return runner.cancel()
    return False
