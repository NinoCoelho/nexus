"""Routes for session management: list/search/get/rename/delete/truncate/export.

Vault-save and import endpoints live in sessions_vault.py to keep this file
under 300 lines.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse

from ...agent.loop.overflow import known_context_window as _known_context_window
from ...i18n import t
from ..deps import get_agent, get_locale, get_sessions
from ..schemas import CompactRequest, TruncateRequest
from ..session_store import SessionStore

log = logging.getLogger(__name__)

router = APIRouter()

_PARTIAL_PREFIXES = (
    "[context_overflow]",
    "[message_too_large]",
    "[empty_response]",
    "[llm_error]",
    "[crashed]",
    "[upstream_timeout]",
    "[interrupted]",
    "[cancelled]",
    "[rate_limited]",
    "[iteration_limit]",
    "[budget_exceeded]",
)


def _clear_partial_prefixes(history: list[Any]) -> list[Any]:
    from ...agent.llm import ChatMessage, Role

    out: list[Any] = []
    for msg in history:
        if (
            isinstance(msg, ChatMessage)
            and msg.role == Role.ASSISTANT
            and msg.content
        ):
            stripped = msg.content.strip()
            for prefix in _PARTIAL_PREFIXES:
                if stripped == prefix or stripped.startswith(prefix + " "):
                    new_content = stripped[len(prefix):].strip()
                    out.append(
                        ChatMessage(
                            role=msg.role,
                            content=new_content,
                            tool_calls=msg.tool_calls,
                            tool_call_id=msg.tool_call_id,
                            name=msg.name,
                        )
                    )
                    break
            else:
                out.append(msg)
        else:
            out.append(msg)
    return out


def _session_markdown(session: Any, sessions: SessionStore, include_frontmatter: bool = True) -> str:
    """Render a session as markdown. Shared between export and to-vault."""
    from datetime import datetime, timezone
    created_at_ts, updated_at_ts = sessions.get_session_timestamps(session.id)

    def _iso(ts: int) -> str:
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()

    lines: list[str] = []
    if include_frontmatter:
        context_yaml = "null" if session.context is None else json.dumps(session.context)
        lines += [
            "---",
            f"nexus_session_id: {session.id}",
            f"title: {json.dumps(session.title)}",
            f"created_at: {_iso(created_at_ts)}",
            f"updated_at: {_iso(updated_at_ts)}",
            f"context: {context_yaml}",
            "---",
            "",
        ]

    ts_list: list[int] = getattr(session, "_message_timestamps", []) or []
    for i, msg in enumerate(session.history):
        role = str(msg.role.value if hasattr(msg.role, "value") else msg.role)
        if role not in ("user", "assistant"):
            continue
        content = (msg.content or "").strip()
        if not content:
            continue
        msg_ts = ts_list[i] if i < len(ts_list) else created_at_ts
        label = "You" if role == "user" else "Nexus"
        lines.append(f"## {label} · {_iso(msg_ts)}")
        lines.append("")
        lines.append(content)
        lines.append("")
    return "\n".join(lines)


@router.get("/sessions")
async def list_sessions(
    limit: int = 50,
    offset: int = 0,
    include_hidden: bool = False,
    archived: bool | None = False,
    store: SessionStore = Depends(get_sessions),
    response: Response = None,
) -> list[dict]:
    response.headers["Cache-Control"] = "no-cache"
    # Project-owned sessions were fetched with a hardcoded 9999, so the
    # response was unbounded in bots × chats no matter what `limit` a client
    # sent — iOS asked for 100 and got however many thousand existed. Under one
    # endless thread per bot the real number is ~one per bot plus group chats,
    # so a generous cap tied to `limit` is both bounded and never truncating in
    # practice. Raise `limit` if you genuinely have more bots than this.
    project_cap = max(limit, 50) * 20
    project_sessions = await asyncio.to_thread(
        store.list,
        project_cap, 0,
        include_hidden=include_hidden, archived=archived, has_project=True,
    )
    ungrouped_sessions = await asyncio.to_thread(
        store.list, limit, offset, include_hidden=include_hidden, archived=archived, has_project=False
    )
    total_ungrouped = await asyncio.to_thread(
        store.count, include_hidden=include_hidden, archived=archived, has_project=False
    )
    response.headers["X-Total-Count"] = str(total_ungrouped)
    seen: set[str] = set()
    merged: list[Any] = []
    for s in project_sessions + ungrouped_sessions:
        if s.id not in seen:
            seen.add(s.id)
            merged.append(s)
    merged.sort(key=lambda s: s.updated_at, reverse=True)
    return [
        {
            "id": s.id,
            "title": s.title,
            "created_at": s.created_at,
            "updated_at": s.updated_at,
            "message_count": s.message_count,
            "project_id": s.project_id,
            "archived": s.archived,
            "origin": s.origin,
            "team": s.team,
        }
        for s in merged
    ]


@router.get("/sessions/search")
async def search_sessions(
    q: str = "",
    limit: int = 20,
    sessions: str = "",
    store: SessionStore = Depends(get_sessions),
) -> list[dict]:
    """Full-text search over session message content.

    Returns ``[]`` for a blank ``q``. Results are ordered by BM25 relevance
    and include ``session_id``, ``title``, ``snippet`` (matching terms wrapped
    in ``**``) and ``seq`` (the message's index, usable as a
    ``before_seq`` cursor).

    ``sessions`` is an optional comma-separated id list. Without it you get one
    hit per session — "which conversation mentions this". With it you get every
    matching message in those sessions — "where in this thread did we say
    this", which is the only useful shape once a bot has a single endless
    thread.
    """
    if not q.strip():
        return []
    ids = [s for s in (p.strip() for p in sessions.split(",")) if s]
    return await asyncio.to_thread(
        store.search,
        q.strip(),
        limit=max(1, min(limit, 100)),
        session_ids=ids or None,
    )


@router.get("/sessions/{session_id}")
async def get_session(
    session_id: str,
    include_tools: bool = False,
    limit: int = 200,
    before_seq: int | None = None,
    store: SessionStore = Depends(get_sessions),
    locale: str = Depends(get_locale),
) -> dict:
    """Return a session with a **bounded** window of its transcript.

    One endless thread per bot means this endpoint can no longer return
    everything: a months-old thread would be a multi-megabyte response on every
    chat open, and unusable from a phone. So it returns the newest ``limit``
    messages by default and pages backwards via ``before_seq``.

    ``seq`` is the message's index in the session history and is already the key
    that feedback, pins and origins are stored against, so it works as a cursor
    with no schema change. Pass ``limit=0`` for the whole transcript — kept for
    the export path and for tests that assert on full history.

    Note the *response* is bounded, not the read: ``store.get`` still loads the
    full history because the per-message enrichment is keyed on the history
    index. Pushing the window down into SQL is a worthwhile follow-up, but the
    payload is what breaks clients.
    """
    session = await asyncio.to_thread(store.get, session_id)
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=t("errors.sessions.not_found_named", locale, session_id=session_id),
        )
    ts_list = getattr(session, "_message_timestamps", []) or []
    from datetime import datetime, timezone
    def _iso(ts: int | None) -> str | None:
        if ts is None:
            return None
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
    feedback_map = await asyncio.to_thread(store.get_feedback_map, session_id)
    pinned_set = await asyncio.to_thread(store.get_pinned_set, session_id)
    origins = getattr(session, "message_origins", None) or {}
    from ..message_display import (
        context_preamble_meta,
        strip_context_preamble,
        strip_team_pass_marker,
    )

    messages = []
    for i, m in enumerate(session.history):
        role_val = getattr(m.role, "value", m.role)
        # Tool rows are LLM plumbing, not conversation. The web UI opts
        # in (?include_tools=1) to build the per-assistant timeline;
        # every other surface (iOS, panel history) gets a clean
        # transcript without reinstalling anything.
        if role_val == "tool" and not include_tools:
            continue
        content = m.content
        page_meta = None
        team_pass = None
        # Display-only clean: side-panel messages carry a <context>
        # pointer the LLM needs but transcripts must not show raw. In
        # team sessions a pass marker precedes it — strip both, in
        # order, and surface the handle as a structured field.
        if isinstance(content, str) and content and role_val == "user":
            content, team_pass = strip_team_pass_marker(content)
            page_meta = context_preamble_meta(content)
            content = strip_context_preamble(content)
            if not content and team_pass:
                content = team_pass
        messages.append(
            {
                "seq": i,
                "role": m.role,
                "content": content,
                "tool_calls": [tc.model_dump() for tc in m.tool_calls] if m.tool_calls else None,
                "tool_call_id": m.tool_call_id,
                "created_at": _iso(ts_list[i] if i < len(ts_list) else None),
                "feedback": feedback_map.get(i),
                "pinned": i in pinned_set,
                # Channel that produced this message ("web" | "chrome-extension"
                # | "ios" | …). Absent = untagged (legacy/internal).
                **({"origin": origins[i]} if i in origins else {}),
                **({"page": page_meta} if page_meta else {}),
                **({"team_pass": team_pass} if team_pass else {}),
            }
        )
    from ...agent.bots import attribute_bot_replies

    is_master = False
    try:
        from ...coordinator import get_service as _coord_svc

        _svc = _coord_svc()
        is_master = _svc is not None and _svc.is_coordinator(session_id)
    except Exception:
        pass
    messages = attribute_bot_replies(
        messages, own_project_id=session.project_id, is_master=is_master
    )

    # Windowing happens after enrichment and attribution so a paged response is
    # byte-identical to the corresponding slice of a full one — attribution in
    # particular looks backwards for the speaking bot, so slicing first would
    # change what the first visible message says.
    total_messages = len(messages)
    if before_seq is not None:
        messages = [m for m in messages if m.get("seq", 0) < before_seq]
    has_more = False
    if limit and limit > 0 and len(messages) > limit:
        messages = messages[-limit:]
        has_more = True
    oldest_seq = messages[0].get("seq") if messages else None

    team = await asyncio.to_thread(store.get_team, session_id)
    # Pending HITL prompts — a surface that opens the session mid-prompt
    # (or after a dead SSE channel dropped the live ``user_request``
    # event) can render the question instead of leaving the turn
    # "spinning" with an invisible blocker.
    try:
        pending_rows = await asyncio.to_thread(store.list_pending_for_session, session.id)
    except Exception:  # noqa: BLE001 — pending is best-effort enrichment
        pending_rows = []
    pending = [
        {
            "request_id": p.get("request_id"),
            "kind": p.get("kind"),
            "prompt": p.get("prompt"),
            "choices": p.get("choices"),
            "default": p.get("default"),
            "timeout_seconds": p.get("timeout_seconds"),
            "deadline_at": p.get("deadline_at"),
            "created_at": p.get("created_at"),
            **({"fields": p.get("fields")} if p.get("fields") else {}),
            **({"form_title": p.get("form_title")} if p.get("form_title") else {}),
            **(
                {"form_description": p.get("form_description")}
                if p.get("form_description")
                else {}
            ),
        }
        for p in pending_rows
    ]
    return {
        "id": session.id,
        "title": session.title,
        "context": session.context,
        "project_id": session.project_id,
        "team": team,
        "messages": messages,
        "pending": pending,
        # Pagination metadata. `has_more` means older messages exist above the
        # window; page backwards with `?before_seq=<oldest_seq>`.
        "has_more": has_more,
        "oldest_seq": oldest_seq,
        "total_messages": total_messages,
    }


@router.patch("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def rename_session(
    session_id: str,
    body: dict,
    store: SessionStore = Depends(get_sessions),
) -> None:
    title = body.get("title")
    if title is not None:
        await asyncio.to_thread(store.rename, session_id, title)


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(
    session_id: str,
    store: SessionStore = Depends(get_sessions),
) -> None:
    await asyncio.to_thread(store.delete, session_id)


@router.patch("/sessions/{session_id}/archive", status_code=status.HTTP_204_NO_CONTENT)
async def archive_session(
    session_id: str,
    body: dict,
    store: SessionStore = Depends(get_sessions),
) -> None:
    """Set or clear the archived flag. Body: ``{"archived": bool}``."""
    if body.get("archived", True):
        if await asyncio.to_thread(_is_coordinator_master, session_id):
            raise HTTPException(
                status_code=422, detail="the coordinator master chat cannot be archived"
            )
    await asyncio.to_thread(store.mark_archived, session_id, bool(body.get("archived", True)))


@router.post("/sessions/archive-bulk", status_code=status.HTTP_200_OK)
async def archive_sessions_bulk(
    body: dict,
    store: SessionStore = Depends(get_sessions),
) -> dict:
    """Bulk-archive sessions by id list. Body: ``{"session_ids": [...]}``.

    Returns ``{"archived": n}`` (missing ids are ignored).
    """
    ids = body.get("session_ids") or []
    if not isinstance(ids, list):
        raise HTTPException(status_code=422, detail="session_ids must be a list")
    masters = {
        sid for sid in map(str, ids[:500]) if await asyncio.to_thread(_is_coordinator_master, sid)
    }
    for sid in ids[:500]:
        if str(sid) in masters:
            continue
        await asyncio.to_thread(store.mark_archived, str(sid), True)
    return {"archived": len(ids) - len(masters)}


def _is_coordinator_master(session_id: str) -> bool:
    try:
        from ...coordinator import get_service

        svc = get_service()
        return svc is not None and svc.is_coordinator(session_id)
    except Exception:
        return False


@router.post("/sessions/{session_id}/clear-context")
async def clear_session_context(
    session_id: str,
    request: Request,
    store: SessionStore = Depends(get_sessions),
    locale: str = Depends(get_locale),
) -> dict:
    """Change the subject: archive this conversation, start a fresh thread.

    The user's "let's talk about another thing". The single-thread-per-bot
    model is preserved by *rotating* rather than branching: the old transcript
    is summarized into a session-memory note that seeds the successor session
    (``persist_session_summary`` → re-injected as ``[Session Memory`` on its
    first turn), the old session is soft-archived (restorable via
    ``PATCH /bots/{id}/thread``, still recallable verbatim through
    history_recall), and ``main_session_id`` — or the coordinator's configured
    master session — is re-pointed at the new session.

    Degrades gracefully: a summarizer failure rotates anyway with a minimal
    note; an empty conversation is a polite no-op. A session with a turn in
    flight cannot rotate.
    """
    from ..services.chat_turn_runner import get_running_turn

    if get_running_turn(session_id) is not None:
        raise HTTPException(
            status_code=409, detail="a turn is running in this session — stop it first"
        )

    session = await asyncio.to_thread(store.get, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=t("errors.sessions.not_found", locale))

    def _turn_count() -> int:
        from ...agent.llm import Role

        return sum(
            1
            for m in session.history
            if m.role in (Role.USER, Role.ASSISTANT) and (m.content or "").strip()
        )

    if await asyncio.to_thread(_turn_count) == 0:
        return {"session_id": session_id, "archived": "", "rotated": False}

    # ── summarize the outgoing conversation into an archival note ─────────
    summarized = False
    summary = ""
    try:
        from ...agent.loop.summarize import summarize_for_archival

        agent = get_agent(request)
        cfg = request.app.state.mutable_state.get("cfg")
        model_id = (
            getattr(getattr(cfg, "agent", None), "default_model", None) or None
        )
        provider, upstream_model = agent._resolve_provider(model_id)
        summary = await summarize_for_archival(
            session.history, provider, upstream_model or model_id
        )
    except Exception:
        log.warning("clear-context summarization failed for %s", session_id, exc_info=True)
    if summary.strip():
        summarized = True
    else:
        from datetime import datetime, timezone

        summary = (
            "## Session Memory\n\n"
            f"- **Previous conversation:** archived on "
            f"{datetime.now(timezone.utc).date().isoformat()} without a summary "
            "(summarization unavailable). Its full transcript is still "
            "searchable — use the history_recall tool to retrieve it verbatim."
        )

    # ── create the successor BEFORE any pointer moves ─────────────────────
    # The invariant this ordering preserves: a bot (and the coordinator's
    # configured master session) always has a live, visible thread.
    new = await asyncio.to_thread(
        store.create,
        context=session.context,
        project_id=session.project_id,
        origin={"kind": "context-clear", "from": session_id},
    )
    if session.title:
        await asyncio.to_thread(store.rename, new.id, session.title)
    from ...agent.loop.summarize import persist_session_summary

    await asyncio.to_thread(persist_session_summary, new.id, summary)

    # ── rotate the owner's pointer, then archive the outgoing session ──────
    if _is_coordinator_master(session_id):
        # `PATCH /bots/{id}/thread` refuses the coordinator and the archive
        # route protects its master chat — both guards exist so the master
        # never *disappears*. Rotation keeps one alive: re-point the config
        # exactly the way `CoordinatorService.ensure_session` provisions it,
        # only after the successor exists.
        from ...config_file import load_cached
        from ...config_file import save as save_config

        cfg = load_cached()
        cfg.coordinator.session_id = new.id
        try:
            save_config(cfg)
        except Exception:
            log.exception(
                "clear-context: could not persist coordinator session_id %s", new.id
            )
            await asyncio.to_thread(store.delete, new.id)
            raise HTTPException(
                status_code=500,
                detail="could not re-point the coordinator master session",
            )
    elif session.project_id:
        from ...home import sessions_db
        from ..project_store import ProjectStore

        await asyncio.to_thread(
            ProjectStore(sessions_db()).set_main_session, session.project_id, new.id
        )
    # else: an unprojected chat — nothing to re-point. The sidebar adopts the
    # most recent visible unprojected chat, which the successor now is.
    await asyncio.to_thread(store.mark_archived, session_id, True)

    log.info(
        "clear-context: session %s -> %s (bot=%s summarized=%s)",
        session_id, new.id, session.project_id or "-", summarized,
    )
    return {
        "session_id": new.id,
        "archived": session_id,
        "rotated": True,
        "summarized": summarized,
    }


@router.patch("/sessions/{session_id}/messages/{seq}/pin", status_code=status.HTTP_204_NO_CONTENT)
async def set_message_pin(
    session_id: str,
    seq: int,
    body: dict,
    store: SessionStore = Depends(get_sessions),
    locale: str = Depends(get_locale),
) -> None:
    """Set or clear the pinned flag for a message. Body: ``{"pinned": bool}``."""
    if await asyncio.to_thread(store.get, session_id) is None:
        raise HTTPException(status_code=404, detail=t("errors.sessions.not_found", locale))
    pinned = bool(body.get("pinned", False))
    await asyncio.to_thread(store.set_pinned, session_id, seq, pinned)


@router.get("/pins")
async def list_pins(
    limit: int = 50,
    store: SessionStore = Depends(get_sessions),
) -> list[dict]:
    """Return pinned messages across all sessions, newest first."""
    return await asyncio.to_thread(store.list_pinned_across_sessions, limit=limit)


@router.get("/sessions/{session_id}/trajectories")
async def get_session_trajectories(
    session_id: str,
    limit: int = 50,
    store: SessionStore = Depends(get_sessions),
    locale: str = Depends(get_locale),
) -> dict:
    """Return Atropos trajectory records for this session.

    ``enabled`` reflects whether the trajectory logger is wired up
    (controlled by ``NEXUS_TRAJECTORIES=1``). When disabled, ``records``
    is always empty — the UI uses this to decide whether to surface
    the "view trajectory" affordance.
    """
    from .chat import _trajectory_logger

    if await asyncio.to_thread(store.get, session_id) is None:
        raise HTTPException(status_code=404, detail=t("errors.sessions.not_found", locale))
    if _trajectory_logger is None:
        return {"enabled": False, "records": []}
    records = _trajectory_logger.find_for_session(session_id, limit=max(1, min(limit, 200)))
    return {"enabled": True, "records": records}



# Context-size estimate cache: session_id -> (updated_at, tokens). Keyed on
# the row's ``updated_at`` so any history write invalidates it naturally.
# Bounded; the UI only ever polls the session the user is looking at.
_CTX_ESTIMATE_CACHE: dict[str, tuple[str, int]] = {}
_CTX_ESTIMATE_CACHE_MAX = 128


async def _cached_context_estimate(
    store: SessionStore,
    session_id: str,
    updated_at: str,
    estimate_tokens: Any,
) -> int:
    """Estimated context tokens for a session, memoized on ``updated_at``."""
    cached = _CTX_ESTIMATE_CACHE.get(session_id)
    if cached is not None and cached[0] == updated_at:
        return cached[1]
    session_obj = await asyncio.to_thread(store.get, session_id)
    tokens = (
        estimate_tokens(session_obj.history)
        if session_obj and session_obj.history
        else 0
    )
    if len(_CTX_ESTIMATE_CACHE) >= _CTX_ESTIMATE_CACHE_MAX:
        for stale in list(_CTX_ESTIMATE_CACHE)[: _CTX_ESTIMATE_CACHE_MAX // 4]:
            _CTX_ESTIMATE_CACHE.pop(stale, None)
    _CTX_ESTIMATE_CACHE[session_id] = (updated_at, tokens)
    return tokens


@router.get("/sessions/{session_id}/usage")
async def get_session_usage(
    session_id: str,
    store: SessionStore = Depends(get_sessions),
    locale: str = Depends(get_locale),
) -> dict:
    """Return token/tool/cost totals for a single session.

    Powers the live "agent status bar" in the UI. Pricing is best-effort:
    ``estimated_cost_usd`` is ``null`` when the model has no entry in the
    pricing table.
    """
    row = await asyncio.to_thread(
        store._loom._db.execute,
        "SELECT model, input_tokens, output_tokens, tool_call_count, updated_at "
        "FROM sessions WHERE id = ?",
        (session_id,),
    )
    row = row.fetchone()
    # loom's connection wrapper can hand back an empty tuple on no-row; only
    # a genuinely missing session is a 404.
    if not row:
        raise HTTPException(status_code=404, detail=t("errors.sessions.not_found", locale))

    from ...usage_pricing import estimate_cost

    model = row[0] or ""
    in_tok = int(row[1] or 0)
    out_tok = int(row[2] or 0)
    tool_calls = int(row[3] or 0)
    updated_at = row[4] or ""
    cost, cost_status = (None, "unknown")
    if model:
        cost, cost_status = estimate_cost(model, input_tokens=in_tok, output_tokens=out_tok)

    context_window_tokens = 0
    estimated_context_tokens = 0
    context_pct = 0.0
    context_zone = "unknown"
    try:
        from ...config_file import load as load_config
        from ...agent.loop.overflow import (
            effective_context_window,
            estimate_tokens,
        )
        from ...agent.loop.zones import classify_zone

        cfg = load_config()
        for entry in cfg.models:
            if entry.id == model or entry.model_name == model:
                context_window_tokens = int(entry.context_window or 0)
                break
        if context_window_tokens == 0:
            context_window_tokens = _known_context_window(model)
        effective_window = effective_context_window(model, context_window_tokens)

        # The UI polls this endpoint every 8s. Loading and re-scanning the
        # whole transcript on each poll is the single most expensive thing a
        # long session does while idle, so memoize on the session's
        # ``updated_at`` — which changes on every history write.
        estimated_context_tokens = await _cached_context_estimate(
            store, session_id, updated_at, estimate_tokens
        )
        if estimated_context_tokens:
            context_pct = round(
                min(estimated_context_tokens / effective_window, 1.0), 4
            )
            context_zone = classify_zone(estimated_context_tokens, effective_window)
    except Exception:
        log.debug("context-zone enrichment failed", exc_info=True)

    return {
        "model": model or None,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "tool_call_count": tool_calls,
        "estimated_cost_usd": cost,
        "cost_status": cost_status,
        "context_window_tokens": context_window_tokens,
        "estimated_context_tokens": estimated_context_tokens,
        "context_pct": context_pct,
        "context_zone": context_zone,
    }


@router.get("/sessions/{session_id}/context-stats")
async def get_context_stats(
    session_id: str,
    store: SessionStore = Depends(get_sessions),
    locale: str = Depends(get_locale),
) -> dict:
    """Return detailed context usage breakdown for the context dropdown.

    Includes per-role token estimates, per-tool stats, and a hint about
    which compaction strategy would help most.
    """
    session = await asyncio.to_thread(store.get, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=t("errors.sessions.not_found", locale))

    history = session.history or []

    # Use the shared estimator, not a local re-implementation. This endpoint
    # used to count tokens its own way against a 128K fallback window, so the
    # percentage the user saw in the meter was not the percentage that
    # triggered compaction, and attachments were counted as their vault path.
    from ...agent.loop.overflow import (
        effective_context_window,
        estimate_tokens,
        output_headroom_for,
        profile_for_window,
        tools_and_system_overhead,
    )
    from ...agent.loop.zones import classify_zone
    from ...config_file import load as load_config

    model = ""
    row = await asyncio.to_thread(
        store._loom._db.execute,
        "SELECT model FROM sessions WHERE id = ?",
        (session_id,),
    )
    row = row.fetchone()
    if row:
        model = row[0] or ""

    context_window_tokens = 0
    cfg = load_config()
    for entry in cfg.models:
        if entry.id == model or entry.model_name == model:
            context_window_tokens = int(entry.context_window or 0)
            break
    if context_window_tokens == 0:
        context_window_tokens = _known_context_window(model)
    effective_window = effective_context_window(model, context_window_tokens)

    role_tokens: dict[str, int] = {"user": 0, "assistant": 0, "tool": 0, "system": 0}
    role_counts: dict[str, int] = {"user": 0, "assistant": 0, "tool": 0, "system": 0}
    tool_stats: dict[str, dict] = {}

    for msg in history:
        role_val = msg.role.value if hasattr(msg.role, "value") else str(msg.role)
        role_key = role_val.lower()
        if role_key not in role_tokens:
            role_key = "system"

        msg_tokens = estimate_tokens([msg])

        role_tokens[role_key] += msg_tokens
        role_counts[role_key] += 1

        if role_key == "tool" and getattr(msg, "name", None):
            tool_name = msg.name
            if tool_name not in tool_stats:
                tool_stats[tool_name] = {"name": tool_name, "call_count": 0, "estimated_tokens": 0}
            tool_stats[tool_name]["call_count"] += 1
            tool_stats[tool_name]["estimated_tokens"] += msg_tokens

    total_tokens = sum(role_tokens.values())
    zone = classify_zone(total_tokens, effective_window)

    tool_token_total = role_tokens.get("tool", 0)
    if total_tokens > 0 and tool_token_total / total_tokens > 0.4:
        compaction_hint = "tools_only"
    elif total_tokens > 0 and (role_tokens.get("user", 0) + role_tokens.get("assistant", 0)) / total_tokens > 0.5:
        compaction_hint = "summarize"
    elif zone != "green":
        compaction_hint = "full"
    else:
        compaction_hint = "none_needed"

    # Describe the same window the engine budgets against: the reply
    # reservation scales with the window and the overhead depends on the
    # prompt profile that window selects. Reading the flat constant here made
    # the meter claim less usable room than the model actually had on a
    # short-context model — the exact disagreement this endpoint exists to
    # avoid.
    tools_overhead = tools_and_system_overhead(profile_for_window(effective_window))
    headroom = output_headroom_for(effective_window)

    # Context-optimization telemetry: progressive tool disclosure state and
    # archive-recall readiness, so the UI can explain what is advertising
    # what and whether cross-session recall is armed for this session.
    try:
        from ...agent.tool_discovery import discovery_stats

        discovery = discovery_stats()
    except Exception:  # noqa: BLE001 — telemetry must never break the endpoint
        discovery = {"installed": False}
    try:
        from ...tools.history_recall_tool import _STORE_REF as _recall_store

        history_recall = {"enabled": _recall_store is not None}
    except Exception:  # noqa: BLE001
        history_recall = {"enabled": False}

    return {
        "context_window_tokens": context_window_tokens,
        "estimated_context_tokens": total_tokens,
        "context_pct": round(min(total_tokens / effective_window, 1.0), 4) if effective_window else 0,
        "context_zone": zone,
        "token_breakdown": role_tokens,
        "message_counts": role_counts,
        "tool_stats": sorted(tool_stats.values(), key=lambda x: x["estimated_tokens"], reverse=True),
        "compaction_hint": compaction_hint,
        # What the engine actually budgets against, so the dropdown can
        # explain why compaction fires before the bar looks full. Uses the
        # measured per-call overhead when one exists, not the static floor.
        "usable_context_tokens": max(0, effective_window - headroom - tools_overhead),
        "reserved_tokens": headroom + tools_overhead,
        "tool_discovery": discovery,
        "history_recall": history_recall,
    }


@router.patch("/sessions/{session_id}/messages/{seq}/feedback", status_code=status.HTTP_204_NO_CONTENT)
async def set_message_feedback(
    session_id: str,
    seq: int,
    body: dict,
    store: SessionStore = Depends(get_sessions),
    locale: str = Depends(get_locale),
) -> None:
    """Set or clear thumbs feedback for a single assistant message.

    Body: ``{"value": "up" | "down" | null}``. ``null`` clears the entry.
    """
    if await asyncio.to_thread(store.get, session_id) is None:
        raise HTTPException(status_code=404, detail=t("errors.sessions.not_found", locale))
    raw_value = body.get("value")
    if raw_value is not None and raw_value not in ("up", "down"):
        raise HTTPException(status_code=422, detail=t("errors.sessions.bad_feedback", locale))
    try:
        await asyncio.to_thread(store.set_feedback, session_id, seq, raw_value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.patch("/sessions/{session_id}/truncate", status_code=status.HTTP_204_NO_CONTENT)
async def truncate_session(
    session_id: str,
    body: TruncateRequest,
    store: SessionStore = Depends(get_sessions),
    locale: str = Depends(get_locale),
) -> None:
    session = await asyncio.to_thread(store.get, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=t("errors.sessions.not_found", locale))
    truncated = session.history[: body.before_seq]
    await asyncio.to_thread(store.replace_history, session_id, truncated)


@router.delete("/sessions/{session_id}/messages/last")
async def rollback_last_message(
    session_id: str,
    store: SessionStore = Depends(get_sessions),
    locale: str = Depends(get_locale),
) -> dict:
    """Remove the last user message (and any trailing assistant) from history.

    Recovery path for sessions stuck due to oversized messages that triggered
    ``context_overflow`` or ``message_too_large`` — without this, the session
    is permanently broken because every turn immediately fails the pre-flight
    overflow check.
    """
    session = await asyncio.to_thread(store.get, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=t("errors.sessions.not_found", locale))
    history = list(session.history)
    if not history:
        raise HTTPException(status_code=422, detail="Session history is empty")
    removed = 0
    while history and history[-1].role.value != "user":
        history.pop()
        removed += 1
    user_content: str | None = None
    if history:
        last_user = history.pop()
        removed += 1
        if isinstance(last_user.content, str):
            user_content = last_user.content
        elif isinstance(last_user.content, list):
            parts = [p.text for p in last_user.content if getattr(p, "kind", None) == "text" and p.text]
            user_content = " ".join(parts) if parts else None
    await asyncio.to_thread(store.replace_history, session_id, history)
    return {"removed_count": removed, "remaining_messages": len(history), "removed_user_content": user_content}


@router.post("/sessions/{session_id}/compact")
async def compact_session(
    session_id: str,
    request: Request,
    body: CompactRequest | None = None,
    store: SessionStore = Depends(get_sessions),
    locale: str = Depends(get_locale),
) -> dict:
    """Compact oversized tool results and/or summarize older turns.

    Strategy controlled by ``body.strategy``:
      - ``auto`` (default): tools + summarize when zone >= yellow.
      - ``tools_only``: only compress oversized tool results.
      - ``summarize_only``: only LLM summarization of older turns.
      - ``aggressive``: lower thresholds + summarization.

    Also clears partial-turn banners (``[context_overflow]`` etc.) so the
    UI doesn't re-show them after reload.
    """
    from ...agent.loop.compact import compact_and_summarize
    from ...agent.loop import Agent

    agent: Agent = get_agent(request)
    session = await asyncio.to_thread(store.get, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=t("errors.sessions.not_found", locale))

    strategy = body.strategy if body else "auto"
    force_summarize = body.force_summarize if body else False
    model_id = body.model if body and body.model else None
    if not model_id:
        cfg = getattr(request.app.state, "mutable_state", {}).get("cfg")
        model_id = getattr(getattr(cfg, "agent", None), "default_model", None) or None
    provider, upstream_model = agent._resolve_provider(model_id)
    from ...agent.loop.overflow import effective_context_window

    # Never budget against 0 — resolve configured → registry → family →
    # conservative fallback, the same ladder every other gate uses.
    context_window = effective_context_window(
        upstream_model or model_id or "",
        agent._context_window_for(upstream_model or model_id),
    )

    new_history, report = await compact_and_summarize(
        session.history,
        context_window=context_window,
        session_id=session_id,
        model_id=upstream_model or model_id,
        provider=provider,
        strategy=strategy,
        force_summarize=force_summarize,
    )

    log.info(
        "compact session=%s: model=%s ctx_window=%d "
        "compacted=%d summarized=%s tokens=%d->%d zone=%s still_overflowed=%s",
        session_id, upstream_model or model_id, context_window,
        report.compact_report.compacted, report.summarized,
        report.tokens_before, report.tokens_after,
        report.zone_after, report.still_overflowed,
    )

    if report.compact_report.compacted > 0 or report.summarized or report.hard_trimmed:
        new_history = _clear_partial_prefixes(new_history)
        await asyncio.to_thread(store.replace_history, session_id, new_history)
        # The cached meter estimate is keyed on ``updated_at``, which the
        # write above bumps, so no explicit invalidation is needed.

    return {
        "inspected_tool_messages": report.compact_report.inspected,
        "compacted": report.compact_report.compacted,
        "skipped_already_compacted": report.compact_report.skipped_already_compacted,
        "bytes_before": report.compact_report.bytes_before,
        "bytes_after": report.compact_report.bytes_after,
        "saved_bytes": report.compact_report.saved_bytes,
        "summarized": report.summarized,
        "summarized_messages": report.summarized_messages,
        "messages_before": report.messages_before,
        "messages_after": report.messages_after,
        "tokens_before": report.tokens_before,
        "tokens_after": report.tokens_after,
        "zone_after": report.zone_after,
        "still_overflowed": report.still_overflowed,
        "budget_exceeded": report.budget_exceeded,
        "hard_trimmed": report.hard_trimmed,
    }


@router.get("/sessions/{session_id}/export")
async def export_session(
    session_id: str,
    store: SessionStore = Depends(get_sessions),
    locale: str = Depends(get_locale),
) -> StreamingResponse:
    from datetime import datetime, timezone
    import re

    session = await asyncio.to_thread(store.get, session_id)
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=t("errors.sessions.not_found_named", locale, session_id=session_id),
        )

    # Gather session-level timestamps from the store.
    created_at_ts, updated_at_ts = await asyncio.to_thread(store.get_session_timestamps, session_id)

    def _iso(ts: int) -> str:
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()

    # Build frontmatter (hand-rolled, no nested objects).
    context_val = session.context
    if context_val is None:
        context_yaml = "null"
    else:
        context_yaml = json.dumps(context_val)

    title_yaml = json.dumps(session.title)
    lines: list[str] = [
        "---",
        f"nexus_session_id: {session.id}",
        f"title: {title_yaml}",
        f"created_at: {_iso(created_at_ts)}",
        f"updated_at: {_iso(updated_at_ts)}",
        f"context: {context_yaml}",
        "---",
        "",
    ]

    ts_list: list[int] = getattr(session, "_message_timestamps", []) or []

    for i, msg in enumerate(session.history):
        role = str(msg.role.value if hasattr(msg.role, "value") else msg.role)
        # Skip tool/system messages and empty content.
        if role not in ("user", "assistant"):
            continue
        content = (msg.content or "").strip()
        if not content:
            continue
        msg_ts = ts_list[i] if i < len(ts_list) else created_at_ts
        label = "You" if role == "user" else "Nexus"
        lines.append(f"## {label} · {_iso(msg_ts)}")
        lines.append("")
        lines.append(content)
        lines.append("")

    markdown = "\n".join(lines)

    # Build a safe filename slug from the title.
    slug = re.sub(r"[^a-z0-9]+", "-", session.title.lower()).strip("-")[:40]
    id8 = session.id[:8]
    filename = f"session-{slug}-{id8}.md"

    return StreamingResponse(
        iter([markdown]),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/sessions/{session_id}/paused")
async def get_paused_turn(
    session_id: str,
    store: SessionStore = Depends(get_sessions),
) -> dict:
    paused = await asyncio.to_thread(store.load_paused, session_id)
    if not paused:
        return {"ok": True, "paused": False}
    from datetime import datetime, timezone
    try:
        retry_after = datetime.fromisoformat(paused["retry_after"])
        now = datetime.now(timezone.utc)
        remaining = max(0, int((retry_after - now).total_seconds()))
    except (ValueError, TypeError):
        remaining = 0
    return {
        "ok": True,
        "paused": True,
        "retry_after": paused["retry_after"],
        "remaining_seconds": remaining,
        "error_detail": paused.get("error_detail"),
        "model_id": paused.get("model_id"),
        "resume_count": paused.get("resume_count", 0),
    }


@router.post("/sessions/{session_id}/resume-paused")
async def resume_paused_turn(
    session_id: str,
    store: SessionStore = Depends(get_sessions),
) -> dict:
    paused = await asyncio.to_thread(store.resume_paused, session_id)
    if not paused:
        raise HTTPException(status_code=404, detail="No paused turn for this session")
    from datetime import datetime, timezone
    try:
        retry_after = datetime.fromisoformat(paused["retry_after"])
        now = datetime.now(timezone.utc)
        remaining = (retry_after - now).total_seconds()
    except (ValueError, TypeError):
        remaining = 0
    if remaining > 0:
        raise HTTPException(
            status_code=425,
            detail=f"Cooldown not elapsed. Wait {int(remaining)} more seconds.",
            headers={"Retry-After": str(int(remaining))},
        )
    return {
        "ok": True,
        "working_messages_json": paused["working_messages_json"],
        "user_message": paused["user_message"],
        "model_id": paused.get("model_id"),
    }
