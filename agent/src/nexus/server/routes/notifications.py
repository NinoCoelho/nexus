"""Cross-session notifications channel.

Two endpoints:

* ``GET /notifications/events`` — SSE stream of HITL ``user_request``
  events from any session, so the UI can surface a single popup
  regardless of which view is active.
* ``GET /notifications/pending`` — authoritative snapshot of every
  pending HITL request across all sessions, used to recover popups
  on page reload (mirrors ``/chat/{sid}/pending`` but global).

The channel carries the HITL kinds (``user_request``, ``user_request_auto``,
``user_request_cancelled``) plus a few coarse cross-session activity kinds
(``job_started``/``job_done``, ``browser_event``, ``voice_ack``,
``settings_changed``, ``turn_started``/``turn_settled``) — see the whitelist in
``session_store.pubsub``. Per-token/per-iteration events (delta, tool_call,
tool_result, iter, reply) stay scoped to ``/chat/{sid}/events``.

Prompts for sessions owned by another surface are suppressed here (SSE
and pending): Telegram-bound chats (the forwarder delivers there and the
user answers inline) and Chrome side-panel sessions (the panel owns its
prompts). See ``server/hitl_routing.suppress_web_prompt`` — duplicating
them in the UI dialog would race with the owning channel. The bell
history keeps every prompt (audit trail).

That suppression is **prompt-only** (``hitl_routing.PROMPT_KINDS``).
Surface ownership moves a question, not a session's visibility: a
Telegram-driven turn still belongs in the web UI's running-task list and
still lights up its bot, so the activity kinds are never suppressed.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from ..deps import get_sessions
from ..session_store import SessionStore
from ._sse import keepalive

log = logging.getLogger(__name__)

router = APIRouter()


def _prompt_owned_elsewhere(session_id: str) -> bool:
    """For listings that are prompts by construction (pending requests)."""
    from ..hitl_routing import suppress_web_prompt

    return suppress_web_prompt(session_id)


def _suppress_web_prompt(kind: str, session_id: str) -> bool:
    """Only *prompts* can be owned by another surface.

    Activity kinds (job_started/job_done, browser_event, voice_ack,
    settings_changed, turn_started/turn_settled) must reach the web UI for
    every session: a Telegram-driven turn still belongs in the running-tasks
    list and still lights up its bot. Gating on the kind also keeps the two
    SQLite lookups off traffic that never needed them.
    """
    from ..hitl_routing import PROMPT_KINDS, suppress_web_prompt

    if kind not in PROMPT_KINDS:
        return False
    return suppress_web_prompt(session_id)


@router.get("/notifications/events")
async def notifications_events(
    store: SessionStore = Depends(get_sessions),
) -> StreamingResponse:
    """SSE stream of cross-session HITL events.

    Each event is emitted with its original ``kind`` and a payload
    containing the request data plus a ``session_id`` field so the
    UI can route the answer back via ``/chat/{session_id}/respond``.
    """

    async def stream() -> AsyncIterator[bytes]:
        yield b": subscribed\n\n"
        async for item in keepalive(store.subscribe_global(), interval=20.0):
            if item is None:
                yield b": ping\n\n"
                continue
            session_id, event = item
            if _suppress_web_prompt(event.kind, session_id):
                continue  # another surface owns these prompts — no UI dialog
            payload = {"session_id": session_id, **event.data}
            yield f"event: {event.kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/notifications/history")
async def notifications_history(
    limit: int = 50,
    store: SessionStore = Depends(get_sessions),
) -> dict[str, Any]:
    """Recent HITL events with status, for the bell dropdown.

    Survives daemon restart (rows are persisted), so a prompt that
    timed out while the user was AFK is still visible. Pruned to the
    last 200 rows / last 7 days on each insert burst (see
    ``trim_hitl_events``); the UI's ``limit`` is just a page size on
    top of that retention.
    """
    return {"history": store.list_hitl_events(limit=limit)}


@router.get("/notifications/pending")
async def notifications_pending(
    request: Request,
    store: SessionStore = Depends(get_sessions),
) -> dict[str, Any]:
    ask_user_handler = request.app.state.ask_user_handler
    items: list[dict[str, Any]] = []

    _collect_pending_local(store, ask_user_handler, items)
    return {"pending": items}


def _collect_pending_local(
    store: SessionStore,
    ask_user_handler: Any,
    items: list[dict[str, Any]],
) -> None:
    seen: set[str] = set()
    for (sid, _rid), r in store.broker._requests.items():
        if _prompt_owned_elsewhere(sid):
            continue
        seen.add(r.request_id)
        payload: dict[str, Any] = {
            "session_id": sid,
            "request_id": r.request_id,
            "prompt": r.prompt,
            "kind": r.kind,
            "choices": r.choices,
            "default": r.default,
            "timeout_seconds": r.timeout_seconds,
            "status": "live",
        }
        extras = ask_user_handler._form_extras.get(r.request_id)
        if extras:
            payload.update(extras)
        items.append(payload)

    for row in store.list_all_pending():
        rid = row["request_id"]
        if rid in seen:
            continue
        if _prompt_owned_elsewhere(row["session_id"]):
            continue
        items.append({
            "session_id": row["session_id"],
            "request_id": rid,
            "prompt": row["prompt"],
            "kind": row["kind"],
            "choices": row.get("choices"),
            "default": row.get("default"),
            "timeout_seconds": row.get("timeout_seconds"),
            "fields": row.get("fields"),
            "form_title": row.get("form_title"),
            "form_description": row.get("form_description"),
            "status": "parked",
            "created_at": row.get("created_at"),
        })
