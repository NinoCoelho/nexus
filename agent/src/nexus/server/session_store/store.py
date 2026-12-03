"""SessionStore — Nexus-side composition layer over ``loom.store.session.SessionStore``.

Loom owns all persistence (sessions + messages tables). Nexus adds:

* FTS5 full-text search with BM25 ranking and snippet highlighting
  (loom's built-in search uses LIKE — insufficient for the UI's search UX).
* The HITL event pub/sub bus (``publish`` / ``subscribe``) for the out-of-band
  SSE channel at ``GET /chat/{sid}/events``.
* Pending-future registry (``register_pending`` / ``resolve_pending`` /
  ``cancel_pending``) used by ``ask_user`` to park until the UI responds.
* A one-shot migration from the pre-loom Nexus schema (integer timestamps,
  no WAL, no ``pending_question`` column) run at first init. The old file is
  backed up as ``sessions.sqlite.pre-loom-migration.bak`` before any write.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from loom.store.session import SessionStore as LoomSessionStore

from ...agent.llm import ChatMessage, Role, ToolCall
from .models import Session, SessionSummary, _from_loom_msg, _to_loom_msg, _ts_to_int
from .pubsub import PubSubMixin
from .query import QueryMixin
from .schema import init_fts, migrate_legacy_schema

log = logging.getLogger(__name__)

_DB_PATH = Path("~/.nexus/sessions.sqlite").expanduser()


class SessionStore(PubSubMixin, QueryMixin):
    """Nexus's session store — persists via loom, adds HITL + FTS5 search.

    All storage-level operations delegate to ``self._loom``
    (a ``loom.store.session.SessionStore``). Nexus owns only:

    - FTS5 virtual table + triggers for snippet-rich full-text search.
    - HITL pub/sub bus (``publish`` / ``subscribe`` / ``register_pending``
      / ``resolve_pending`` / ``cancel_pending``).
    - The ``Session`` + ``SessionSummary`` dataclasses used by FastAPI handlers.
    - A one-shot migration from the pre-loom integer-timestamp schema.
    """

    def __init__(self, db_path: Path = _DB_PATH) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)

        # One-shot migration from the pre-loom schema — runs before loom
        # touches the file so the backup is pristine.
        if self._db_path.exists():
            migrate_legacy_schema(self._db_path)

        # Loom handles all schema creation and persistence.
        self._loom = LoomSessionStore(self._db_path)

        # Add FTS5 on top of loom's messages table so search has snippets.
        init_fts(self._loom)

        # Initialise pub/sub + HITL broker (from PubSubMixin).
        self._init_pubsub()

    def _connect(self) -> sqlite3.Connection:
        """Open a read-only-ish connection for ad-hoc queries."""
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        return conn

    # ── persistence — delegate to loom ───────────────────────────────────────

    def create(self, context: str | None = None, project_id: str | None = None,
               origin: dict[str, Any] | None = None) -> Session:
        sid = uuid.uuid4().hex
        d = self._loom.get_or_create(sid, title="New session", context=context)
        if project_id or origin:
            origin_json = json.dumps(origin) if origin else None
            self._loom._db.execute(
                "UPDATE sessions SET project_id = ?, origin = ? WHERE id = ?",
                (project_id, origin_json, sid),
            )
            self._loom._db.commit()
        return Session(id=d["id"], title=d["title"] or "New session", context=context, project_id=project_id)

    def mark_archived(self, session_id: str, archived: bool = True) -> None:
        """Toggle the ``archived`` flag — soft-hide, restorable.

        Archived sessions are excluded from every default listing (``list``,
        ``count``, the sidebar) but survive in full and can be restored.
        """
        self._loom._db.execute(
            "UPDATE sessions SET archived = ? WHERE id = ?",
            (1 if archived else 0, session_id),
        )
        self._loom._db.commit()

    def set_origin(self, session_id: str, origin: dict[str, Any]) -> None:
        """Tag a session with structured origin metadata (JSON)."""
        self._loom._db.execute(
            "UPDATE sessions SET origin = ? WHERE id = ?",
            (json.dumps(origin), session_id),
        )
        self._loom._db.commit()

    def set_team(self, session_id: str, team: dict[str, Any] | None) -> None:
        """Set or clear the group-chat team on a session (JSON blob)."""
        self._loom._db.execute(
            "UPDATE sessions SET team = ? WHERE id = ?",
            (json.dumps(team) if team else None, session_id),
        )
        self._loom._db.commit()

    def get_team(self, session_id: str) -> dict[str, Any] | None:
        row = self._loom._db.execute(
            "SELECT team FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if not row or not row[0]:
            return None
        try:
            parsed = json.loads(row[0])
            return parsed if isinstance(parsed, dict) else None
        except (TypeError, json.JSONDecodeError):
            return None

    def get_origin(self, session_id: str) -> dict[str, Any] | None:
        row = self._loom._db.execute(
            "SELECT origin FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if not row or not row[0]:
            return None
        try:
            parsed = json.loads(row[0])
            return parsed if isinstance(parsed, dict) else None
        except (TypeError, json.JSONDecodeError):
            return None

    def mark_hidden(self, session_id: str, hidden: bool = True) -> None:
        """Toggle the ``hidden`` flag on a session.

        Used by the chat-hidden vault dispatch so database-bubble sessions
        don't surface in the main sidebar — the bubble is the only intended
        entrypoint.
        """
        self._loom._db.execute(
            "UPDATE sessions SET hidden = ? WHERE id = ?",
            (1 if hidden else 0, session_id),
        )
        self._loom._db.commit()

    def create_child(
        self,
        *,
        parent_session_id: str,
        title: str | None = None,
        hidden: bool = True,
        context: str | None = None,
        project_id: str | None = None,
    ) -> Session:
        """Create a new session linked to ``parent_session_id``.

        Used by the spawn_subagents tool: the child runs a fresh agent loop
        in isolation and its transcript is persisted under a real session
        id. Hidden child sessions are excluded from ``list()`` by default.

        ``context`` and ``project_id`` support the ``fork_session`` tool, where
        the child is user-visible and must stay inside the parent's project
        (otherwise a forked chat vanishes from the Projects view).
        """
        sid = uuid.uuid4().hex
        d = self._loom.get_or_create(sid, title=title or "Sub-agent", context=context)
        self._loom._db.execute(
            "UPDATE sessions SET parent_session_id = ?, hidden = ? WHERE id = ?",
            (parent_session_id, 1 if hidden else 0, sid),
        )
        if project_id:
            self._loom._db.execute(
                "UPDATE sessions SET project_id = ? WHERE id = ?",
                (project_id, sid),
            )
        self._loom._db.commit()
        return Session(
            id=d["id"],
            title=d["title"] or "Sub-agent",
            context=context,
            project_id=project_id,
        )

    def main_session_for_bot(self, project_id: str, *, context: str | None = None) -> Session:
        """Resolve a bot's single endless thread, self-healing.

        Order: the stored pointer → adopt the most recently updated visible,
        non-archived, non-team chat → create one. Self-healing matters because
        ``delete(session_id)`` is user-reachable, so a dangling pointer is a
        normal state rather than corruption; without the adopt step a deleted
        thread would permanently brick its bot.

        Team sessions are excluded on purpose. A team chat lives under its lead
        bot's ``project_id`` but is its own visible entity, so it must never
        become the bot's solo thread (that is what makes "one thread per bot"
        and "teams stay visible" coexist).
        """
        from ..project_store import ProjectStore

        # Our own db_path, not `sessions_db()`: projects and sessions live in
        # the same file, and reusing it keeps this correct under a test store
        # or any non-default path.
        projects = ProjectStore(self._db_path)
        project = projects.get(project_id)
        pointer = (project.main_session_id or "") if project else ""

        if pointer:
            row = self._loom._db.execute(
                "SELECT id FROM sessions WHERE id = ?", (pointer,)
            ).fetchone()
            if row:
                return self.get_or_create(pointer, context=context, project_id=project_id)
            log.info(
                "bot %s had a dangling main_session_id (%s) — re-adopting",
                project_id, pointer,
            )

        row = self._loom._db.execute(
            "SELECT id FROM sessions "
            "WHERE project_id = ? "
            "  AND COALESCE(hidden, 0) = 0 "
            "  AND COALESCE(archived, 0) = 0 "
            "  AND team IS NULL "
            "ORDER BY updated_at DESC LIMIT 1",
            (project_id,),
        ).fetchone()
        if row and row[0]:
            adopted = row[0]
            if project:
                projects.set_main_session(project_id, adopted)
            return self.get_or_create(adopted, context=context, project_id=project_id)

        created = self.create(context=context, project_id=project_id)
        if project:
            projects.set_main_session(project_id, created.id)
        return created

    def get_or_create(self, session_id: str | None, context: str | None = None, project_id: str | None = None) -> Session:
        if session_id is None:
            # No explicit session and a bot in scope: one endless thread per
            # bot, so route to it instead of minting a sibling. Unprojected
            # chats and the coordinator master keep the old behaviour.
            if project_id:
                return self.main_session_for_bot(project_id, context=context)
            return self.create(context=context, project_id=project_id)
        d = self._loom.get_or_create(session_id, title="New session", context=context)
        # If context wasn't set but we have one now, propagate it.
        if d.get("context") is None and context is not None:
            self._loom.set_context(session_id, context)
            d["context"] = context
        if project_id:
            row_pid = self._loom._db.execute(
                "SELECT project_id FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if row_pid and row_pid[0] != project_id:
                self._loom._db.execute(
                    "UPDATE sessions SET project_id = ? WHERE id = ?",
                    (project_id, session_id),
                )
                self._loom._db.commit()
                d["project_id"] = project_id
            elif not row_pid or not row_pid[0]:
                self._loom._db.execute(
                    "UPDATE sessions SET project_id = ? WHERE id = ?",
                    (project_id, session_id),
                )
                self._loom._db.commit()
                d["project_id"] = project_id
        if "project_id" not in d:
            row_pid = self._loom._db.execute(
                "SELECT project_id FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
            d["project_id"] = row_pid[0] if row_pid else None
        history = [_from_loom_msg(m) for m in self._loom.get_history(session_id)]
        # Re-attach reasoning_content from the Nexus-managed column.
        rc_rows = self._loom._db.execute(
            "SELECT seq, reasoning_content FROM messages "
            "WHERE session_id = ? AND reasoning_content IS NOT NULL",
            (session_id,),
        ).fetchall()
        if rc_rows:
            rc_map: dict[int, str] = {row[0]: row[1] for row in rc_rows}
            history = [
                msg.model_copy(update={"reasoning_content": rc_map[i]})
                if i in rc_map and msg.role == Role.ASSISTANT
                else msg
                for i, msg in enumerate(history)
            ]
        return Session(
            id=d["id"],
            title=d["title"] or "New session",
            history=history,
            context=d.get("context") or context,
            project_id=d.get("project_id"),
            message_origins=self._load_message_origins(session_id),
        )

    def get(self, session_id: str) -> Session | None:
        # Use raw DB to avoid creating the session if it doesn't exist.
        row = self._loom._db.execute(
            "SELECT id, title, context, project_id FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if row is None:
            return None
        msg_rows = self._loom._db.execute(
            "SELECT role, content, tool_calls, tool_call_id, name, created_at, "
            "reasoning_content, origin "
            "FROM messages WHERE session_id = ? ORDER BY seq",
            (session_id,),
        ).fetchall()
        history: list[ChatMessage] = []
        timestamps: list[int] = []
        origins: dict[int, str] = {}
        for r in msg_rows:
            import loom.types as lt
            loom_tcs: list[lt.ToolCall] | None = None
            if r[2]:
                try:
                    raw = json.loads(r[2])
                    loom_tcs = [lt.ToolCall(**tc) for tc in raw]
                except Exception:
                    pass
            # ``content`` is stored as text. For multipart messages loom's
            # _serialize_content emits a JSON-encoded list of parts; we
            # have to reverse that here or loom's pydantic validator
            # rejects the row at construction time. Mirrors
            # loom.store.session.SessionStore._deserialize_content.
            content_raw = r[1]
            content: Any = content_raw
            if isinstance(content_raw, str) and content_raw.startswith("["):
                try:
                    parsed = json.loads(content_raw)
                except json.JSONDecodeError:
                    parsed = None
                if (
                    isinstance(parsed, list)
                    and parsed
                    and isinstance(parsed[0], dict)
                    and "type" in parsed[0]
                ):
                    try:
                        from pydantic import TypeAdapter

                        adapter = TypeAdapter(list[lt.ContentPart])
                        content = adapter.validate_python(parsed)
                    except Exception:  # noqa: BLE001 — fall back to raw text
                        content = content_raw
            loom_msg = lt.ChatMessage(
                role=lt.Role(r[0]),
                content=content,
                tool_calls=loom_tcs,
                tool_call_id=r[3],
                name=r[4],
            )
            nexus_msg = _from_loom_msg(loom_msg)
            # Re-attach reasoning_content from the Nexus-managed column.
            rc_val = r[6] if len(r) > 6 else None
            if rc_val and nexus_msg.role == Role.ASSISTANT:
                nexus_msg = nexus_msg.model_copy(update={"reasoning_content": rc_val})
            if len(r) > 7 and r[7]:
                origins[len(history)] = r[7]
            history.append(nexus_msg)
            timestamps.append(_ts_to_int(r[5]))
        sess = Session(
            id=row[0], title=row[1] or "New session", history=history,
            context=row[2], project_id=row[3], message_origins=origins,
        )
        sess._message_timestamps = timestamps  # type: ignore[attr-defined]
        return sess

    def list(
        self,
        limit: int = 50,
        offset: int = 0,
        *,
        include_hidden: bool = False,
        project_id: str | None = None,
        has_project: bool | None = None,
        archived: bool | None = False,
    ) -> list[SessionSummary]:
        clauses = []
        params: list[Any] = []
        if not include_hidden:
            clauses.append("COALESCE(s.hidden, 0) = 0")
        if archived is True:
            clauses.append("COALESCE(s.archived, 0) = 1")
        elif archived is False:
            clauses.append("COALESCE(s.archived, 0) = 0")
        if has_project is True:
            clauses.append("s.project_id IS NOT NULL")
        elif has_project is False:
            clauses.append("s.project_id IS NULL")
        elif project_id is not None:
            clauses.append("s.project_id = ?" if project_id else "s.project_id IS NULL")
            params.append(project_id)
        where = ""
        if clauses:
            where = "WHERE " + " AND ".join(clauses)
        rows = self._loom._db.execute(
            f"""
            SELECT s.id, s.title, s.created_at, s.updated_at,
                   COUNT(m.seq) AS message_count,
                   s.project_id, s.archived, s.origin, s.team
            FROM sessions s
            LEFT JOIN messages m ON m.session_id = s.id
            {where}
            GROUP BY s.id
            ORDER BY s.updated_at DESC
            LIMIT ? OFFSET ?
            """,
            (*params, limit, offset),
        ).fetchall()
        return [
            SessionSummary(
                id=r[0],
                title=r[1] or "New session",
                created_at=_ts_to_int(r[2]),
                updated_at=_ts_to_int(r[3]),
                message_count=r[4] or 0,
                project_id=r[5],
                archived=r[6] or 0,
                origin=r[7],
                team=r[8],
            )
            for r in rows
        ]

    def count(
        self,
        *,
        include_hidden: bool = False,
        has_project: bool | None = None,
        archived: bool | None = False,
    ) -> int:
        clauses = []
        params: list[Any] = []
        if not include_hidden:
            clauses.append("COALESCE(hidden, 0) = 0")
        if archived is True:
            clauses.append("COALESCE(archived, 0) = 1")
        elif archived is False:
            clauses.append("COALESCE(archived, 0) = 0")
        if has_project is True:
            clauses.append("project_id IS NOT NULL")
        elif has_project is False:
            clauses.append("project_id IS NULL")
        where = ""
        if clauses:
            where = "WHERE " + " AND ".join(clauses)
        row = self._loom._db.execute(
            f"SELECT COUNT(*) FROM sessions {where}",
            params,
        ).fetchone()
        return row[0] if row else 0

    def list_activity(self, project_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
        """Hidden internal sessions belonging to a bot, newest first.

        These are sessions created by workflows / schedulers / dispatched
        operations tagged with the bot's ``project_id`` — never shown in chat
        lists, but monitorable from the bot's activity view.
        """
        rows = self._loom._db.execute(
            """
            SELECT s.id, s.title, s.context, s.origin, s.created_at, s.updated_at,
                   (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) AS message_count
            FROM sessions s
            WHERE COALESCE(s.hidden, 0) = 1 AND s.project_id = ?
            ORDER BY s.updated_at DESC
            LIMIT ?
            """,
            (project_id, limit),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            origin: dict[str, Any] | None = None
            if r[3]:
                try:
                    parsed = json.loads(r[3])
                    origin = parsed if isinstance(parsed, dict) else None
                except (TypeError, json.JSONDecodeError):
                    origin = None
            out.append(
                {
                    "id": r[0],
                    "title": r[1] or "New session",
                    "context": r[2],
                    "origin": origin,
                    "created_at": _ts_to_int(r[4]),
                    "updated_at": _ts_to_int(r[5]),
                    "message_count": r[6] or 0,
                }
            )
        return out

    def list_hidden_by_context_prefix(
        self, prefix: str, *, limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Return hidden sessions whose ``context`` starts with ``prefix``.

        Used by the dashboard run-history feature: ephemeral action runs are
        tagged with ``context = "Dashboard op: <folder>#<op_id>"`` and stay
        hidden so the sidebar doesn't surface them. Querying by context lets
        the dashboard rehydrate per-op last-run state on mount without a
        separate index.

        Returns dicts with ``id``, ``title``, ``context``, ``created_at``,
        ``updated_at`` (timestamps as ISO strings, matching the underlying
        SQLite columns). Ordered newest-first.
        """
        rows = self._loom._db.execute(
            """
            SELECT s.id, s.title, s.context, s.created_at, s.updated_at
            FROM sessions s
            WHERE COALESCE(s.hidden, 0) = 1
              AND s.context LIKE ? || '%'
            ORDER BY s.updated_at DESC
            LIMIT ?
            """,
            (prefix, limit),
        ).fetchall()
        return [
            {
                "id": r[0],
                "title": r[1],
                "context": r[2],
                "created_at": r[3],
                "updated_at": r[4],
            }
            for r in rows
        ]

    def persist_partial_turn(
        self,
        session_id: str,
        *,
        base_history: list[ChatMessage],
        user_message: str,
        assistant_text: str,
        tool_calls: list[dict[str, Any]] | None = None,
        status_note: str | None = None,
        turn_origin: str | None = None,
    ) -> None:
        """Persist the current turn state when the stream didn't reach ``done``.

        Writes ``base_history`` + user + a best-effort assistant message (content
        prefixed with an ``[interrupted: reason]`` note so the UI can render it
        as partial). Synthesised ``ToolCall`` entries from the live tool events
        go on the assistant message so badges survive reload.

        No-op when there is no assistant material (no text, no tool calls, no
        status note): the user message is already persisted eagerly at turn
        launch, and an empty assistant bubble would just be noise on reload —
        the actual error reached the UI live over SSE. Status-stamped turns
        (``length`` / ``empty_response`` / ``upstream_timeout``) keep their
        banner because that stamp is what drives the Retry UI.
        """
        if not assistant_text and not tool_calls and not status_note:
            return
        tcs: list[ToolCall] = []
        for t in tool_calls or []:
            name = t.get("name") or ""
            if not name:
                continue
            args = t.get("args")
            if isinstance(args, str):
                try:
                    args_dict = json.loads(args) if args else {}
                    if not isinstance(args_dict, dict):
                        args_dict = {"_raw": args}
                except (TypeError, json.JSONDecodeError):
                    args_dict = {"_raw": args}
            elif isinstance(args, dict):
                args_dict = args
            else:
                args_dict = {}
            tcs.append(ToolCall(id=t.get("id") or f"partial-{len(tcs)}", name=name, arguments=args_dict))
        prefix = f"[{status_note}] " if status_note else ""
        assistant = ChatMessage(
            role=Role.ASSISTANT,
            content=(prefix + assistant_text) if (prefix or assistant_text) else "",
            tool_calls=tcs,
        )
        history = list(base_history)
        history.append(ChatMessage(role=Role.USER, content=user_message))
        history.append(assistant)
        for tc in tcs:
            history.append(ChatMessage(
                role=Role.TOOL,
                content=f"[Turn was interrupted before {tc.name} could execute]",
                tool_call_id=tc.id,
                name=tc.name,
            ))
        self.replace_history(
            session_id,
            history,
            origins=[None] * len(base_history) + [turn_origin, turn_origin]
            + [turn_origin] * len(tcs),
        )

    def _load_message_origins(self, session_id: str) -> dict[int, str]:
        """Read the per-message channel tags for a session (seq → origin).

        Defensive against a pre-migration DB (no ``origin`` column yet)
        — returns an empty map, callers render untagged messages.
        """
        try:
            rows = self._loom._db.execute(
                "SELECT seq, origin FROM messages "
                "WHERE session_id = ? AND origin IS NOT NULL",
                (session_id,),
            ).fetchall()
        except sqlite3.OperationalError:
            return {}
        return {r[0]: r[1] for r in rows}

    def replace_history(
        self,
        session_id: str,
        history: list[ChatMessage],
        origins: list[str | None] | None = None,
    ) -> None:
        """Replace the session's whole history (loom DELETE+INSERT model).

        ``origins`` (optional, aligned by index with ``history``) tags
        messages with the channel that produced them — typically
        ``[None] * len(prefix) + [surface]`` for the appended message.
        Untagged positions keep whatever origin the row already carried
        (the prefix is rewritten on every turn, but its channel tags
        must survive the rewrite).
        """
        prior_origins = self._load_message_origins(session_id)
        loom_msgs = [_to_loom_msg(m) for m in history]
        self._loom.replace_history(session_id, loom_msgs)

        # Persist reasoning_content + origin for messages that carry
        # them. Loom's replace_history writes all messages with
        # seq = 0..N, so we can match by sequence index.
        db = self._loom._db
        for seq, msg in enumerate(history):
            if msg.role == Role.ASSISTANT and msg.reasoning_content:
                db.execute(
                    "UPDATE messages SET reasoning_content = ? "
                    "WHERE session_id = ? AND seq = ?",
                    (msg.reasoning_content, session_id, seq),
                )
            origin_val: str | None = None
            if origins is not None and seq < len(origins) and origins[seq]:
                origin_val = origins[seq]
            elif seq in prior_origins:
                origin_val = prior_origins[seq]
            if origin_val:
                db.execute(
                    "UPDATE messages SET origin = ? WHERE session_id = ? AND seq = ?",
                    (origin_val, session_id, seq),
                )
        db.commit()

        # Auto-title: if the session is still "New session", set title from
        # the first user message (loom's replace_history doesn't do this).
        # Also self-heal titles that were derived from a raw side-panel
        # <context> preamble or a team-pass marker — re-derive clean.
        from ..message_display import display_user_text as _display_user_text

        row = self._loom._db.execute(
            "SELECT title FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        _existing_title = (row[0] or "") if row else ""
        if row and (
            _existing_title in ("", "New session")
            or _existing_title.lstrip().startswith(("<context", "<!--"))
        ):
            for msg in history:
                if msg.role != Role.USER or not msg.content:
                    continue
                # Multipart content (image/audio/document attachments) is a
                # list of ``ContentPart`` — pull the first text part for the
                # title rather than calling .strip() on the list.
                text_for_title = ""
                if isinstance(msg.content, str):
                    text_for_title = msg.content
                elif isinstance(msg.content, list):
                    for part in msg.content:
                        if getattr(part, "kind", None) == "text" and part.text:
                            text_for_title = part.text
                            break
                title = _display_user_text(text_for_title).strip()[:40]
                if title:
                    self._loom.set_title(session_id, title)
                break

    def reset(self, session_id: str) -> None:
        self._loom.reset(session_id)
        self._cancel_all_pending(session_id)

    def delete(self, session_id: str) -> None:
        self._loom._db.execute(
            "DELETE FROM messages WHERE session_id = ?", (session_id,)
        )
        self._loom.delete_session(session_id)
        self._loom._db.execute(
            "DELETE FROM message_feedback WHERE session_id = ?", (session_id,)
        )
        self._loom._db.execute(
            "DELETE FROM hitl_events WHERE session_id = ?", (session_id,)
        )
        self._loom._db.execute(
            "DELETE FROM hitl_pending WHERE session_id = ?", (session_id,)
        )
        self._loom._db.execute(
            "DELETE FROM llm_errors WHERE session_id = ?", (session_id,)
        )
        self._loom._db.execute(
            "DELETE FROM paused_turns WHERE session_id = ?", (session_id,)
        )
        self._loom._db.commit()
        self._cancel_all_pending(session_id)
        # Context artifacts live on the filesystem, inside the (Syncthing-
        # replicated) vault, so deleting the rows alone left this session's
        # rolling summary and the verbatim archive of its collapsed messages
        # behind forever.
        try:
            from ...context_artifacts import purge_session_artifacts

            purge_session_artifacts(session_id)
        except Exception:  # noqa: BLE001 — tidying must not fail a delete
            log.debug("delete: context artifact purge failed", exc_info=True)

    def cleanup_old_llm_errors(self, *, keep_days: int = 90) -> int:
        """Delete retained LLM error rows older than ``keep_days``.

        llm_errors accumulates one row per error with no retention, so over
        months of use it bloats the sessions DB and slows error-log views.
        """
        cur = self._loom._db.execute(
            "DELETE FROM llm_errors WHERE datetime(created_at) < datetime('now', ?)",
            (f"-{int(keep_days)} days",),
        )
        self._loom._db.commit()
        return cur.rowcount or 0

    def expire_stale_parks(self, *, max_age_hours: int = 24) -> int:
        """Drop rate-limit parks whose retry window is long past.

        A park schedules an in-process resume timer (``retry_after`` + a
        minute or so); daemon restarts kill that timer, so 429 parks from a
        long-reset limit window would sit in ``paused_turns`` forever. The
        sweep that parked re-runs on its own schedule anyway — there is no
        value in resuming an ancient digest. Called at startup next to the
        other retention trims.
        """
        cur = self._loom._db.execute(
            "DELETE FROM paused_turns WHERE status = 'paused' "
            "AND datetime(retry_after) < datetime('now', ?)",
            (f"-{int(max_age_hours)} hours",),
        )
        self._loom._db.commit()
        return cur.rowcount or 0

    # ── feedback ─────────────────────────────────────────────────────────────

    def set_feedback(self, session_id: str, seq: int, value: str | None) -> None:
        """Set or clear thumbs feedback for a message in a session.

        ``value`` must be ``"up"``, ``"down"``, or ``None`` (clears the rating
        but preserves any pin on the same row).
        """
        if value is not None and value not in ("up", "down"):
            raise ValueError(f"invalid feedback value: {value!r}")
        self._loom._db.execute(
            "INSERT INTO message_feedback (session_id, seq, value) VALUES (?, ?, ?) "
            "ON CONFLICT(session_id, seq) DO UPDATE SET value = excluded.value, "
            "created_at = CURRENT_TIMESTAMP",
            (session_id, seq, value),
        )
        # Drop fully-empty rows (no rating, no pin) to keep the table tidy.
        self._loom._db.execute(
            "DELETE FROM message_feedback "
            "WHERE session_id = ? AND seq = ? AND value IS NULL AND pinned = 0",
            (session_id, seq),
        )
        self._loom._db.commit()

    def set_pinned(self, session_id: str, seq: int, pinned: bool) -> None:
        """Set or clear the pinned flag for a message in a session."""
        self._loom._db.execute(
            "INSERT INTO message_feedback (session_id, seq, pinned) VALUES (?, ?, ?) "
            "ON CONFLICT(session_id, seq) DO UPDATE SET pinned = excluded.pinned",
            (session_id, seq, 1 if pinned else 0),
        )
        self._loom._db.execute(
            "DELETE FROM message_feedback "
            "WHERE session_id = ? AND seq = ? AND value IS NULL AND pinned = 0",
            (session_id, seq),
        )
        self._loom._db.commit()

    def get_feedback_map(self, session_id: str) -> dict[int, str]:
        """Return ``{seq: value}`` for all feedback rows of a session."""
        rows = self._loom._db.execute(
            "SELECT seq, value FROM message_feedback "
            "WHERE session_id = ? AND value IS NOT NULL",
            (session_id,),
        ).fetchall()
        return {int(r[0]): str(r[1]) for r in rows}

    def get_pinned_set(self, session_id: str) -> set[int]:
        """Return the set of seq numbers that are pinned in this session."""
        rows = self._loom._db.execute(
            "SELECT seq FROM message_feedback WHERE session_id = ? AND pinned = 1",
            (session_id,),
        ).fetchall()
        return {int(r[0]) for r in rows}

    def list_pinned_across_sessions(self, limit: int = 50) -> list[dict]:
        """Return recent pinned messages across all sessions, newest first."""
        rows = self._loom._db.execute(
            """
            SELECT mf.session_id, mf.seq, m.role, m.content, m.created_at,
                   s.title
            FROM message_feedback mf
            JOIN messages m ON m.session_id = mf.session_id AND m.seq = mf.seq
            LEFT JOIN sessions s ON s.id = mf.session_id
            WHERE mf.pinned = 1
            ORDER BY datetime(m.created_at) DESC
            LIMIT ?
            """,
            (max(1, min(limit, 500)),),
        ).fetchall()
        return [
            {
                "session_id": r[0],
                "seq": int(r[1]),
                "role": r[2],
                "content": r[3] or "",
                "created_at": r[4],
                "session_title": r[5] or "New session",
            }
            for r in rows
        ]

    def log_error(
        self,
        session_id: str,
        error_type: str,
        *,
        status_code: int | None = None,
        provider: str | None = None,
        model: str | None = None,
        message: str | None = None,
        retryable: bool = False,
        retry_attempt: int | None = None,
        tokens_in: int | None = None,
        context_window: int | None = None,
    ) -> None:
        self._loom._db.execute(
            "INSERT INTO llm_errors "
            "(session_id, error_type, status_code, provider, model, message, "
            "retryable, retry_attempt, tokens_in, context_window) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                session_id,
                error_type,
                status_code,
                provider,
                model,
                (message or "")[:4000],
                1 if retryable else 0,
                retry_attempt,
                tokens_in,
                context_window,
            ),
        )
        self._loom._db.commit()

    def rename(self, session_id: str, title: str) -> None:
        self._loom.set_title(session_id, title)
        # Also bump updated_at.
        self._loom._db.execute(
            "UPDATE sessions SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (session_id,),
        )
        self._loom._db.commit()

    def bump_usage(
        self,
        session_id: str,
        *,
        model: str | None = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
        tool_calls: int = 0,
    ) -> None:
        self._loom.bump_usage(session_id, input_tokens, output_tokens, tool_calls)
        if model:
            self._loom._db.execute(
                "UPDATE sessions SET model = ? WHERE id = ? AND (model IS NULL OR model = '')",
                (model, session_id),
            )
            self._loom._db.commit()

    def bump_usage_with_cost(
        self,
        session_id: str,
        *,
        model: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        tool_calls: int = 0,
    ) -> tuple[float, float]:
        """Update token usage and calculate/store costs for this turn.

        This is the preferred method for updating usage after a turn completes.
        It wraps ``bump_usage`` and additionally calculates and stores the
        incremental cost based on the model's pricing.

        Args:
            session_id: The session being updated.
            model: Model name (required for cost calculation).
            input_tokens: Input tokens for this turn.
            output_tokens: Output tokens for this turn.
            tool_calls: Number of tool calls for this turn.

        Returns:
            Tuple of (input_cost, output_cost) in USD that were added.
            Returns (0.0, 0.0) if pricing is unknown or tokens are zero.
        """
        # Update token counts via the existing method
        self.bump_usage(
            session_id,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            tool_calls=tool_calls,
        )

        # Calculate and store costs
        try:
            from ...cost_tracker import CostTracker

            tracker = CostTracker(self._db_path)
            return tracker.update_session_cost(
                session_id,
                model=model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )
        except Exception:
            log.exception(
                "cost tracking failed for session %s; usage counts were still updated",
                session_id,
            )
            return 0.0, 0.0

    def pause_turn(
        self,
        session_id: str,
        *,
        user_message: str,
        working_messages_json: str,
        retry_after_iso: str,
        model_id: str | None = None,
        error_detail: str | None = None,
    ) -> None:
        self._loom._db.execute(
            "INSERT OR REPLACE INTO paused_turns "
            "(session_id, user_message, working_messages, retry_after, model_id, error_detail, status, resume_count) "
            "VALUES (?, ?, ?, ?, ?, ?, 'paused', COALESCE("
            "  (SELECT resume_count FROM paused_turns WHERE session_id = ?), 0"
            "))",
            (session_id, user_message, working_messages_json, retry_after_iso,
             model_id, error_detail, session_id),
        )
        self._loom._db.commit()

    def load_paused(self, session_id: str) -> dict[str, Any] | None:
        row = self._loom._db.execute(
            "SELECT session_id, user_message, working_messages, paused_at, "
            "retry_after, status, model_id, error_detail, resume_count "
            "FROM paused_turns WHERE session_id = ? AND status = 'paused'",
            (session_id,),
        ).fetchone()
        if not row:
            return None
        return {
            "session_id": row[0],
            "user_message": row[1],
            "working_messages_json": row[2],
            "paused_at": row[3],
            "retry_after": row[4],
            "status": row[5],
            "model_id": row[6],
            "error_detail": row[7],
            "resume_count": row[8],
        }

    def resume_paused(self, session_id: str) -> dict[str, Any] | None:
        paused = self.load_paused(session_id)
        if not paused:
            return None
        self._loom._db.execute(
            "UPDATE paused_turns SET status = 'resumed', resume_count = resume_count + 1 "
            "WHERE session_id = ?",
            (session_id,),
        )
        self._loom._db.commit()
        paused["resume_count"] += 1
        return paused
