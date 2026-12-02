"""FTS5 search and import helpers for SessionStore.

Extracted as a mixin to keep ``store.py`` under 300 LOC.
Concrete class must have ``self._loom`` and ``self._lock`` already set up.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

from ...agent.llm import ChatMessage
from .models import _ts_to_int


class QueryMixin:
    """Mixin providing FTS5 full-text search, timestamp lookup, and session import."""

    def search(
        self, q: str, *, limit: int = 20, session_ids: Sequence[str] | None = None
    ) -> list[dict]:
        """Full-text search with BM25 ranking and snippet highlighting.

        Returns ``[{"session_id", "title", "snippet", "seq"}]``, ranked by
        relevance. Blank queries return ``[]``.

        Two modes, because "which conversation mentions X" and "where in this
        conversation did we say X" are different questions:

        - **Unscoped** (``session_ids=None``) — one hit per session, the
          conversation picker. This is the historical behaviour.
        - **Scoped** — every matching message in the given sessions, because
          one endless thread per bot makes the thread the unit of search. With
          dedup, scoping to a single session could only ever return one
          result, which is useless for finding a message you remember.

        ``seq`` is the message's index in the session history — the same cursor
        ``get_session(before_seq=…)`` pages with, so a caller can open the
        thread at the hit.
        """
        if not q.strip():
            return []
        scoped = session_ids is not None
        ids = list(dict.fromkeys(session_ids or ()))
        if scoped and not ids:
            return []
        where = "WHERE messages_fts MATCH ?"
        params: list[object] = [q]
        if scoped:
            where += f" AND m.session_id IN ({','.join('?' * len(ids))})"
            params.extend(ids)
        params.append(limit)
        try:
            rows = self._loom._db.execute(  # type: ignore[attr-defined]
                f"""
                SELECT s.id, s.title,
                       snippet(messages_fts, 0, '**', '**', '…', 20) AS snippet,
                       m.seq AS seq,
                       bm25(messages_fts) AS score
                FROM messages_fts
                JOIN messages m ON m.rowid = messages_fts.rowid
                JOIN sessions s ON s.id = m.session_id
                {where}
                ORDER BY score
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
        except sqlite3.OperationalError:
            # FTS5 table missing or query malformed — fall back to empty.
            return []

        def _hit(r: Any) -> dict:
            return {
                "session_id": r[0],
                "title": r[1] or "New session",
                "snippet": r[2] or "",
                "seq": r[3],
            }

        if scoped:
            return [_hit(r) for r in rows]
        seen: dict[str, dict] = {}
        for r in rows:
            if r[0] not in seen:
                seen[r[0]] = _hit(r)
        return list(seen.values())

    def get_session_timestamps(self, session_id: str) -> tuple[int, int]:
        """Return (created_at, updated_at) as Unix epoch integers for a session."""
        row = self._loom._db.execute(  # type: ignore[attr-defined]
            "SELECT created_at, updated_at FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if row is None:
            return 0, 0
        return _ts_to_int(row[0]), _ts_to_int(row[1])

    def import_session(
        self,
        session_id: str,
        title: str,
        context: str | None,
        messages: list[ChatMessage],
        created_at: int,
    ) -> None:
        """Insert a new session with pre-built history (used by the import endpoint)."""
        created_iso = datetime.fromtimestamp(created_at, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:  # type: ignore[attr-defined]
            self._loom._db.execute(  # type: ignore[attr-defined]
                "INSERT INTO sessions (id, title, context, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (session_id, title, context, created_iso, created_iso),
            )
            for seq, msg in enumerate(messages):
                tc_json: str | None = None
                if msg.tool_calls:
                    tc_json = json.dumps([
                        {
                            "id": tc.id,
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments) if isinstance(tc.arguments, dict) else tc.arguments,
                        }
                        for tc in msg.tool_calls
                    ])
                self._loom._db.execute(  # type: ignore[attr-defined]
                    "INSERT INTO messages (session_id, seq, role, content, tool_calls, tool_call_id, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (session_id, seq, msg.role.value, msg.content or "", tc_json, msg.tool_call_id, created_iso),
                )
            self._loom._db.commit()  # type: ignore[attr-defined]
