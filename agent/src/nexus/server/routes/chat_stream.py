"""Streaming chat endpoint: POST /chat/stream.

The event_generator coroutine and all its error-handling/persistence logic
live here to keep chat.py under 300 lines.
Imports the shared in-flight tracking dicts from chat.py so chat_cancel
can cancel a stream task from chat.py's endpoint.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

# Team auto-router (mode="auto"): local fastembed routing, zero new deps.
from ...agent.bots import TEAM_MARKER, team_followup_messages
from ...agent.context import CURRENT_SESSION_ID
from ...agent.loop import Agent
from ...agent.team_router import RECENT_LINES, route_team_decision
from ...redact import redact_sensitive_text
from ..deps import get_agent, get_job_tracker, get_sessions
from ..hitl_routing import CHROME_PANEL_CONTEXT as _CHROME_PANEL_CONTEXT
from ..job_tracker import JobTracker
from ..project_store import ProjectStore
from ..schemas import ChatRequest
from ..session_store import SessionStore
from ._sse import keepalive
from ._streaming import TurnAccumulator

# Shared with chat.py — the cancel endpoint in chat.py mutates these same dicts
# at runtime (imported once at module load; Python module objects are singletons).
from .chat import _inflight_turns

log = logging.getLogger(__name__)

router = APIRouter()


def _maybe_sync_telegram(request: Request, session_id: str) -> None:
    """Web→Telegram sync: ensure the reply streamer for a bound session.

    When Telegram is active and this session is a binding's active
    session (DM master chat or topic), the turn's reply — preceded by an
    echo of the user's message — must reach the bound chat even if no
    Telegram activity ever spawned a streamer. Best-effort; never raises.
    """
    try:
        poller = getattr(request.app.state, "telegram_poller", None)
        tg_router = getattr(poller, "router", None) if poller is not None else None
        if tg_router is not None:
            tg_router.ensure_session_streamer(session_id)
    except Exception:
        log.debug("telegram web-sync hook failed", exc_info=True)


@router.post("/chat/stream")
async def chat_stream_route(
    req: ChatRequest,
    request: Request,
    a: Agent = Depends(get_agent),
    store: SessionStore = Depends(get_sessions),
    tracker: JobTracker = Depends(get_job_tracker),
) -> StreamingResponse:
    from fastapi import HTTPException
    from fastapi import status as _status

    def _publish_job_event(kind: str, data: dict[str, Any]) -> None:
        from ..events import SessionEvent
        store.publish("__jobs__", SessionEvent(kind=kind, data=data))

    # Server-side secret backstop. The UI's pre-send modal is the primary
    # control; this catches messages that bypass the UI (curl, scripts) or
    # API-key-shaped strings the UI's narrower regex set missed. We never
    # 422 — false positives are real, and refusing the message would lose
    # the user's intent. Instead we mask, log, and continue. The UI sets
    # `X-Bypass-Secret-Guard: 1` when the user explicitly chose "Send anyway".
    bypass = request.headers.get("x-bypass-secret-guard") == "1"
    if not bypass:
        original = req.message
        redacted = redact_sensitive_text(original)
        if redacted != original:
            log.warning(
                "secret-shaped string detected in chat input "
                "(session=%s); persisting redacted form",
                req.session_id or "<new>",
            )
            req.message = redacted

    # ── Surface tag ────────────────────────────────────────────────────────
    # Which client sent this message ("web" | "chrome-extension" | "ios").
    # Drives the turn origin (bus events + per-message persisted origin),
    # the context prefix stamped on brand-new sessions (any channel can
    # then tell where the chat started), and the browser-tool gate.
    _SURFACE_CONTEXTS = {
        # Shared constant — server/hitl_routing gates chrome prompts by
        # this exact sessions.context prefix (single source of truth).
        "chrome-extension": _CHROME_PANEL_CONTEXT,
        "ios": "iOS app",
    }
    _surface = req.surface if req.surface in ("web", "chrome-extension", "ios") else "web"

    # The surface context is an *ownership* stamp, not a label: hitl_routing
    # reads the "Chrome side panel" prefix to decide that the panel — and not
    # the web UI's global popup or push — owns a session's prompts. So it may
    # only describe a session this request creates. Now that the Chrome panel
    # opens a bot's one shared thread instead of minting a session per tab, a
    # panel turn on a thread the web UI and Telegram also use must not restamp
    # it. (`get_or_create` only ever propagated this onto a row whose context
    # was NULL, so for every already-labelled session the guard is inert.)
    _surface_context = _SURFACE_CONTEXTS.get(_surface) if req.session_id is None else None

    session = store.get_or_create(
        req.session_id,
        context=req.context or _surface_context,
        project_id=req.project_id,
    )

    # Block if a form is parked on this session — the agent's previous turn
    # is waiting for an async answer, and starting a new turn now would
    # orphan the parked tool_call. Confirm/text/choice timeouts don't
    # park, so this only fires when a long-running form is outstanding.
    parked_forms = store.list_pending_for_session(session.id, kind="form")
    if parked_forms:
        raise HTTPException(
            status_code=_status.HTTP_409_CONFLICT,
            detail={
                "reason": "parked_form",
                "request_id": parked_forms[0]["request_id"],
                "session_id": session.id,
                "message": (
                    "answer the parked form first via "
                    f"/chat/{session.id}/hitl/{parked_forms[0]['request_id']}/answer"
                ),
            },
        )

    # ── Active-turn queueing ──────────────────────────────────────────────
    # A message that arrives while this session's turn is still running is
    # queued on the runner instead of starting a parallel loop (which would
    # corrupt history — two loops racing to replace_history). The runner
    # injects it at the next tool-batch boundary mid-turn, or chains it as
    # a follow-up turn when the current turn ends first. The response here
    # is a short SSE carrying a single ``queued`` ack; the running turn's
    # own stream delivers ``user_injected`` / chained-turn events.
    from ..services.chat_turn_runner import get_running_turn as _get_running_turn
    from .chat_slash import is_slash_command as _is_slash_command
    _active_runner = _get_running_turn(session.id)
    if _active_runner is not None:
        if _is_slash_command(req.message) or req.attachments:
            raise HTTPException(
                status_code=_status.HTTP_409_CONFLICT,
                detail={
                    "reason": "turn_active",
                    "session_id": session.id,
                    "message": (
                        "a turn is still processing; wait for it to finish "
                        "before running slash commands or sending attachments"
                    ),
                },
            )
        _qid = _active_runner.enqueue(req.message, origin=_surface)
        if _qid is not None:
            from ..events import SessionEvent as _SessionEvent
            from ..message_display import display_user_text as _display_text

            store.publish(session.id, _SessionEvent(
                kind="user_enqueued",
                data={
                    "type": "user_enqueued",
                    "qid": _qid,
                    "text": _display_text(req.message),
                    "session_id": session.id,
                },
            ))
            # The injection (``user_injected``, origin=web) may land after a
            # turn that never had a streamer (e.g. coordinator dispatch) —
            # make sure the echo + reply reach the bound chat.
            _maybe_sync_telegram(request, session.id)

            async def _queued_ack() -> AsyncIterator[str]:
                yield (
                    "event: queued\ndata: "
                    + json.dumps({"qid": _qid, "session_id": session.id})
                    + "\n\n"
                )

            return StreamingResponse(
                _queued_ack(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        # Runner finalized between the check and enqueue — fall through
        # and start a normal turn.

    # Always fixed routing — auto mode was removed. Legacy callers passing
    # ``model: "auto"`` are coerced to "use the configured default".
    resolved_model_id = req.model if req.model and req.model != "auto" else ""

    # Per-bot model pin: ``projects.model`` beats the composer's passive
    # seed (default/last-used) but loses to an explicit different pick —
    # see ``resolve_model_with_bot_pin``. The pre-turn gate, the runner's
    # chosen model and the runtime all budget/run on this one id.
    if session.project_id:
        try:
            from ...agent.bots import resolve_model_with_bot_pin
            from ...config_file import load_cached

            _project = await asyncio.to_thread(
                ProjectStore(store._db_path).get, session.project_id
            )
            if _project is not None:
                _cfg = load_cached()
                resolved_model_id = resolve_model_with_bot_pin(
                    resolved_model_id,
                    getattr(_project, "model", ""),
                    default_model=getattr(_cfg.agent, "default_model", ""),
                    last_used_model=getattr(_cfg.agent, "last_used_model", ""),
                )
        except Exception:  # noqa: BLE001 — override resolution is best-effort
            log.debug("per-bot model pin lookup failed", exc_info=True)

    _resume_loom_msgs: list | None = None
    if req.resume_working_messages_json:
        from ...agent.llm import ChatMessage as _LCM
        from ...agent.llm import Role as _LR
        _resume_loom_msgs = []
        for _rm in json.loads(req.resume_working_messages_json):
            _tcs = None
            if _rm.get("tool_calls"):
                from loom.types import ToolCall as _TC
                _tcs = [_TC(id=tc["id"], name=tc["name"], arguments=tc["arguments"]) for tc in _rm["tool_calls"]]
            _resume_loom_msgs.append(_LCM(
                role=_LR(_rm["role"]),
                content=_rm["content"],
                tool_calls=_tcs,
                tool_call_id=_rm.get("tool_call_id"),
                name=_rm.get("name"),
            ))

    async def event_generator() -> AsyncIterator[str]:
        # If the user is retrying (hidden-seed marker), roll back the last
        # failed assistant turn from the loaded history so the retry starts
        # from a clean state instead of replaying broken tool_calls.
        _HIDDEN_SEED = "<!-- nx:hidden-seed -->"
        if req.message.startswith(_HIDDEN_SEED) and session.history:
            from ...agent.llm import Role as _R
            while session.history and session.history[-1].role == _R.TOOL:
                session.history.pop()
            if session.history and session.history[-1].role == _R.ASSISTANT:
                session.history.pop()

        # Snapshot the pre-turn history so partial-persistence on
        # abnormal exit can rebuild "history + user + partial assistant"
        # without double-appending.
        pre_turn_history = list(session.history)
        # Bind session context for the duration of the stream so
        # any ask_user call inside the turn knows which session to
        # publish on. The contextvar is local to this coroutine
        # (generators carry their own context) so concurrent
        # streams don't stomp on each other.
        token = CURRENT_SESSION_ID.set(session.id)
        from ...agent.context import ALLOWED_TOOLS
        _allowed_token = ALLOWED_TOOLS.set(None)

        turn_job_id = tracker.start(
            type="chat_turn",
            label=req.message[:80] if req.message else "Turn",
            session_id=session.id,
            publish_fn=_publish_job_event,
        )

        # Slash-command fast path: handle /compact, /clear, /title, /usage,
        # /help (and any future commands in the SLASH_COMMANDS registry)
        # without spinning up the agent loop. The handler streams its own
        # delta + done events and replaces the session history.
        from .chat_slash import dispatch as _slash_dispatch
        from .chat_slash import is_slash_command
        slash = is_slash_command(req.message)
        handler = _slash_dispatch(slash) if slash else None
        if handler is not None:
            current = asyncio.current_task()
            if current is not None:
                _inflight_turns[session.id] = current
            try:
                async for chunk in handler(
                    store=store,
                    session_id=session.id,
                    pre_turn_history=pre_turn_history,
                    user_message=req.message,
                ):
                    yield chunk
            finally:
                CURRENT_SESSION_ID.reset(token)
                ALLOWED_TOOLS.reset(_allowed_token)
                tracker.done(turn_job_id, publish_fn=_publish_job_event)
                if _inflight_turns.get(session.id) is current:
                    _inflight_turns.pop(session.id, None)
            return

        # Pre-send size guard: reject oversized messages BEFORE persisting
        # them. Without this, a huge paste gets saved, and every subsequent
        # turn immediately fails the pre-flight overflow check — the session
        # becomes permanently stuck with no UI recovery path.
        _MAX_MESSAGE_CHARS = 50_000
        msg_len = len(req.message or "")
        if msg_len > _MAX_MESSAGE_CHARS:
            yield json.dumps({
                "type": "error",
                "detail": (
                    f"Message too long ({msg_len:,} characters). "
                    f"Maximum is {_MAX_MESSAGE_CHARS:,} characters."
                ),
                "reason": "message_too_large",
                "retryable": False,
                "status_code": None,
                "actions": ["compact_history", "new_session"],
            }) + "\n"
            yield json.dumps({
                "type": "done",
                "session_id": session.id,
                "reply": "",
                "trace": [],
                "skills_touched": [],
                "iterations": 0,
                "messages": None,
                "usage": {"input_tokens": 0, "output_tokens": 0, "tool_calls": 0, "model": resolved_model_id},
            }) + "\n"
            return

        # Resolve attachments BEFORE the context pre-check so their token
        # cost is part of the budget. A ContentPart holds a vault path, not
        # bytes — the provider base64-encodes at request time — so an image
        # that costs ~1.6K tokens on the wire looks like a 40-char string
        # here unless it is accounted for explicitly.
        attachment_parts: list[Any] = []
        try:
            from ...agent.llm import ContentPart as _CP
            from ...multimodal import sniff_mime as _sniff_mime

            def _classify_kind(mime: str) -> str:
                if mime.startswith("image/"):
                    return "image"
                if mime.startswith("audio/"):
                    return "audio"
                return "document"

            for att in (req.attachments or []):
                mime = att.mime_type or _sniff_mime(att.vault_path)
                attachment_parts.append(
                    _CP(
                        kind=_classify_kind(mime),
                        vault_path=att.vault_path,
                        mime_type=mime,
                    )
                )
        except Exception:
            log.exception("attachment resolution failed")

        # Context-window pre-check: make room for the incoming turn by
        # compacting (and, as a last resort, trimming) the history. It only
        # errors when the message itself cannot fit, so conversation length
        # alone can no longer block a turn.
        # Shared with the Telegram gateway via services/turn_launcher.
        from ..services.turn_launcher import precheck_context_window

        idle_seconds: float | None = None
        try:
            import time as _time

            _created, _updated = store.get_session_timestamps(session.id)
            if _updated:
                idle_seconds = max(0.0, _time.time() - _updated)
        except Exception:  # noqa: BLE001 — idle checkpoint is best-effort
            pass
        pre_turn_history, _ctx_err = await precheck_context_window(
            pre_turn_history,
            req.message,
            resolved_model_id,
            provider=getattr(a, "_nexus_provider", None),
            session_id=session.id,
            attachment_parts=attachment_parts,
            idle_seconds=idle_seconds,
        )
        if _ctx_err is not None:
            yield json.dumps({"type": "error", **_ctx_err}) + "\n"
            yield json.dumps({
                "type": "done",
                "session_id": session.id,
                "reply": "",
                "trace": [],
                "skills_touched": [],
                "iterations": 0,
                "messages": None,
                "usage": {"input_tokens": 0, "output_tokens": 0, "tool_calls": 0, "model": resolved_model_id},
            }) + "\n"
            return

        # ── Team auto-router (mode="auto") ──────────────────────────────
        # Routes a no-mention message to the most relevant member via
        # fastembed cosine similarity (local CPU, ~15-30 ms). Fails open:
        # on any error / low confidence / timeout → lead answers as today.
        # Runs before persistence so the modified message lands in history.
        _auto_prefix = ""
        _auto_extra_passes: list[str] = []
        try:
            _team = store.get_team(session.id)
            if _team and _team.get("mode") == "auto":
                _recent: list[str] = []
                for _m in reversed(pre_turn_history[-RECENT_LINES * 2 :]):
                    _c = getattr(_m, "content", _m) if not isinstance(_m, str) else _m
                    if isinstance(_c, str) and _c.strip():
                        _recent.append(_c.strip())
                    if len(_recent) >= RECENT_LINES:
                        break
                _recent = list(reversed(_recent))

                _decision, _handles = await route_team_decision(
                    team=_team,
                    message=req.message,
                    recent_lines=_recent,
                    project_store=ProjectStore(store._db_path),
                )
                if _decision.mode == "single" and _decision.chosen:
                    _handle = _handles.get(_decision.chosen, "")
                    if _handle and _decision.chosen != session.project_id:
                        _auto_prefix = f"{TEAM_MARKER}@{_handle}\n"
                elif _decision.mode == "several" and _decision.several:
                    _second = _handles.get(_decision.several[1], "")
                    if _second:
                        _auto_extra_passes = [f"{TEAM_MARKER}@{_second}"]
        except Exception:
            log.debug("team auto-router failed", exc_info=True)

        _effective_message = _auto_prefix + req.message

        # Eagerly persist the user message so a crash between POST
        # and the first delta doesn't lose the prompt the user typed.
        # When the request carries attachments, persist a multipart
        # ``content`` list so reload-from-DB still shows the image/audio/
        # document refs alongside the text.
        try:
            from ...agent.llm import ChatMessage as _CM
            from ...agent.llm import ContentPart as _CP
            from ...agent.llm import Role as _R

            if attachment_parts:
                user_content: Any = (
                    [_CP(kind="text", text=req.message)] if req.message else []
                ) + attachment_parts
                user_msg = _CM(role=_R.USER, content=user_content)
            else:
                user_msg = _CM(role=_R.USER, content=_effective_message)
            store.replace_history(
                session.id,
                pre_turn_history + [user_msg],
                origins=[None] * len(pre_turn_history) + [_surface],
            )
        except Exception:
            log.exception("pre-turn user message persist failed")

        # Schedule LLM autotitle **concurrent** with the agent loop on the
        # first user turn. Real provider calls have independent state, so
        # this doesn't disturb the agent's own LLM session — by the time the
        # agent emits `done` (typically 2–10 s) the small ≤32-token title
        # call has usually completed and the renamed title is in the DB,
        # ready for the UI's post-`done` sidebar refresh. We gate on
        # `provider_registry` so test stubs (FakeProvider with a scripted
        # queue and no registry) skip the call and aren't disrupted.
        if not pre_turn_history and getattr(a, "_provider_registry", None) is not None:
            from .chat_stream_helpers import maybe_autotitle_via_llm
            asyncio.create_task(
                maybe_autotitle_via_llm(
                    store=store,
                    agent=a,
                    session_id=session.id,
                    user_message=req.message,
                )
            )

        # ── Input mode tracking ──────────────────────────────────────────────
        # Stash the input mode so the notify_user tool handler knows whether
        # to TTS the message. Voice ack logic (start ack, speculative
        # completion ack) lives in the ChatTurnRunner.
        store._latest_input_mode = getattr(store, "_latest_input_mode", {})  # type: ignore[attr-defined]
        store._latest_input_mode[session.id] = req.input_mode  # type: ignore[attr-defined]
        store._last_global_input_mode = req.input_mode  # type: ignore[attr-defined]
        is_voice = req.input_mode == "voice"

        # ── Detached turn runner ─────────────────────────────────────────────
        # The agent loop runs as a detached asyncio.Task that survives client
        # disconnects (machine sleep, tab close). This handler subscribes to
        # the session bus and forwards events to the SSE response. When the
        # client disconnects, only the subscriber dies — the runner keeps
        # going. A reconnecting client can resume via GET /chat/{sid}/turn/stream.
        store.clear_replay(session.id)

        # Lazy capability probe (providers/probe.py) — same fire-and-forget
        # enqueue as launch_turn. The web route builds its own ChatTurnRunner
        # (it doesn't go through launch_turn), so without this the primary
        # chat surface would never trigger a probe for non-default models.
        try:
            from ...providers.probe import get_probe_service

            has_media = any(
                getattr(p, "kind", "") in ("image", "audio", "document")
                for p in (attachment_parts or [])
            )
            get_probe_service().enqueue_if_uncached(
                resolved_model_id, has_media=has_media,
            )
        except Exception:  # noqa: BLE001, S110 — probing must never break a turn
            pass

        # ── Model routing ────────────────────────────────────────────────────
        # Apply routing rules to select the model for this turn.
        # Only active when routing mode is not "manual".
        matched_rule_name: str | None = None
        try:
            from ...routing import ModelRouter, RoutingContext

            routing_ctx = RoutingContext(
                message=req.message,
                session_id=session.id,
                project_id=session.project_id,
                has_attachments=bool(attachment_parts),
                attachment_types=[
                    getattr(p, "kind", "")
                    for p in (attachment_parts or [])
                    if hasattr(p, "kind")
                ],
                history_length=len(pre_turn_history),
                surface=_surface,
            )

            router = ModelRouter(
                rules=[],  # Rules come from config, not passed here
                default_model=resolved_model_id or "",
            )

            routed_model, matched_rule_name = router.select_model(
                routing_ctx, default_model=resolved_model_id or ""
            )

            # Use routed model if one was selected
            if routed_model:
                if matched_rule_name:
                    log.info(
                        f"Model routing: rule '{matched_rule_name}' selected {routed_model} "
                        f"for session {session.id}"
                    )
                resolved_model_id = routed_model
        except Exception:
            log.debug("Model routing failed, using default model", exc_info=True)
            # On error, keep using the original resolved_model_id

        from ..services.chat_turn_runner import ChatTurnRunner
        runner = ChatTurnRunner(
            agent=a,
            store=store,
            session_id=session.id,
            message=_effective_message,
            context=session.context or "",
            model_id=resolved_model_id,
            pre_turn_history=pre_turn_history,
            attachment_parts=attachment_parts or None,
            resume_working_messages=_resume_loom_msgs,
            tracker=tracker,
            turn_job_id=turn_job_id,
            publish_job_event=_publish_job_event,
            is_voice=is_voice,
            origin=_surface,
        )
        runner.start()
        # turn_started is already on the bus (replay buffer) — spawning the
        # Telegram streamer now replays it first, so the user-message echo
        # lands before the streamed reply quotes it.
        _maybe_sync_telegram(request, session.id)

        # Mention routing marker: when this message @mentions another bot
        # (or the coordinator by name), its persona answers. Published on the
        # bus (replay-ordered after turn_started) so the UI can label the
        # assistant bubble before the first delta arrives. The actual routing
        # happens at LLM-call time in the prompt builder — this is only the
        # UI hint.
        try:
            from ...agent.bots import resolve_mention_target

            _target = resolve_mention_target(
                _effective_message, own_project_id=session.project_id
            )
            _bot_info = None
            if _target is not None:
                _kind, _val = _target
                if _kind == "bot":
                    _bot_info = {"id": _val.id, "handle": _val.handle, "name": _val.name}
                else:
                    from ...coordinator import get_service as _get_coord_svc

                    _svc = _get_coord_svc()
                    if not (_svc and _svc.is_coordinator(session.id)):
                        _bot_info = dict(_val)  # self-mention in master → no marker
            if _bot_info is not None:
                from ..events import SessionEvent as _SE

                store.publish(session.id, _SE(kind="turn_bot", data={
                    "type": "turn_bot",
                    "session_id": session.id,
                    "bot": _bot_info,
                }))
        except Exception:
            log.debug("turn_bot marker publish failed", exc_info=True)

        # Team (group chat) round passes: in round mode, every other member
        # answers after the lead — queued **chain-only** on the runner so
        # each pass runs as its own turn (persona switch per member) and is
        # never collapsed into the lead's turn by a mid-turn injection.
        try:
            _team = store.get_team(session.id)
            for _follow in team_followup_messages(
                _team, req.message, project_store=ProjectStore(store._db_path)
            ):
                _fqid = runner.enqueue(_follow, origin="team", chain_only=True)
                if _fqid:
                    from ..events import SessionEvent as _SE2

                    store.publish(session.id, _SE2(kind="user_enqueued", data={
                        "type": "user_enqueued",
                        "qid": _fqid,
                        "text": _follow.replace(TEAM_MARKER, "").strip(),
                        "session_id": session.id,
                    }))

            # Team auto-router extra passes: mode="auto" + several → pass to
            # the second chosen member after the lead answers (chain-only,
            # same machinery as round mode, subset of members).
            for _follow in _auto_extra_passes:
                _fqid = runner.enqueue(_follow, origin="team", chain_only=True)
                if _fqid:
                    from ..events import SessionEvent as _SE3

                    store.publish(session.id, _SE3(kind="user_enqueued", data={
                        "type": "user_enqueued",
                        "qid": _fqid,
                        "text": _follow.replace(TEAM_MARKER, "").strip(),
                        "session_id": session.id,
                    }))
        except Exception:
            log.debug("team followup enqueue failed", exc_info=True)

        # ── Subscribe to bus and forward events to SSE ───────────────────────
        acc_sub = TurnAccumulator()
        try:
            async for sevent in keepalive(
                store.subscribe_with_replay(session.id),
                interval=15.0,
            ):
                if sevent is None:
                    yield ": ping\n\n"
                    continue
                for frame in acc_sub.process_event(sevent.data):
                    yield frame
                # `done` no longer closes the stream — a queued follow-up
                # may chain into another turn on the same runner. The
                # runner's terminal `turn_settled` marker is the closer.
                if sevent.data.get("type") == "turn_settled":
                    break
        except asyncio.CancelledError:
            # Client disconnected. The subscriber coroutine dies here;
            # the ChatTurnRunner keeps running in the background.
            pass
        finally:
            try:
                CURRENT_SESSION_ID.reset(token)
                ALLOWED_TOOLS.reset(_allowed_token)
            except ValueError:
                log.debug("CURRENT_SESSION_ID reset across contexts")

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
