"""One-shot, idempotent adoption of one endless thread per bot.

For each bot with no ``main_session_id`` yet: pick its most recently updated
visible chat as the thread and **archive** every other visible chat it owns.

Archive, never merge. ``messages.seq`` is a per-session sequence that at least
eight other things key on (feedback, pins, ``reasoning_content``, ``origin``,
``paused_turns``, ``parts_meta``, ``parts_fts``, dashboard session links), and
``messages_fts`` is an external-content FTS5 table kept in sync by triggers.
Renumbering rows across sessions would corrupt both. Archiving costs nothing in
reachability: ``archived`` is excluded from the default listings but
``history_recall``'s search has no ``archived`` filter, so the agent can still
find and quote every archived turn.

Four exclusions are load-bearing and must not be relaxed:

* **team sessions** — a group chat lives under its lead bot's ``project_id``
  but is its own visible entity;
* **already-archived sessions** — nothing to do, and re-archiving would churn;
* **hidden sessions** — subagent runs, workflow steps, calendar fires and
  kanban lane runs; they were never in a chat list;
* **``project_id IS NULL``** — the unprojected chats and the coordinator
  master, which do not belong to a bot at all.

Run with ``dry_run=True`` first. There is no ``~/.nexus`` on a dev box, so the
real blast radius is unknown until it runs against a live store.
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)

# Candidate thread for a bot: visible, not archived, not a group chat, and it
# has actually been used. A bot whose only chats are empty gets no pointer and
# falls through to ``main_session_for_bot``, which creates one on demand.
# ``s.rowid DESC`` is the tiebreak, and it is load-bearing: SQLite's
# CURRENT_TIMESTAMP has one-second granularity, so several chats touched in the
# same second compare equal on ``updated_at`` and the winner would otherwise be
# whatever order the b-tree happened to return. That makes the migration
# non-reproducible — it archives real user chats, so which one survives must
# not depend on scan order. rowid ascends with insertion, so "newest created"
# breaks the tie the way a human would expect.
_CANDIDATES_SQL = """
SELECT s.id, s.updated_at
  FROM sessions s
 WHERE s.project_id = ?
   AND COALESCE(s.hidden, 0) = 0
   AND COALESCE(s.archived, 0) = 0
   AND s.team IS NULL
   AND EXISTS (SELECT 1 FROM messages m WHERE m.session_id = s.id)
 ORDER BY s.updated_at DESC, s.rowid DESC
"""


def adopt_main_threads(db: Any, *, dry_run: bool = False) -> dict[str, Any]:
    """Adopt one thread per bot and archive the rest. Idempotent.

    ``db`` is loom's connection: **no ``row_factory``**, so every row is a
    plain tuple and must be read positionally. A ``row["col"]`` access here
    once left a half-migrated database — columns added but never backfilled.

    Returns a report: ``{"adopted": n, "archived": n, "skipped": n,
    "details": [...]}``. With ``dry_run=True`` nothing is written and the
    report describes what would happen.
    """
    report: dict[str, Any] = {"adopted": 0, "archived": 0, "skipped": 0, "details": []}

    cols = {r[1] for r in db.execute("PRAGMA table_info(projects)").fetchall()}
    if "main_session_id" not in cols:
        # Migration hasn't added the column yet; nothing to adopt.
        return report

    bots = db.execute(
        "SELECT id, name, main_session_id FROM projects ORDER BY created_at"
    ).fetchall()

    for bot_row in bots:
        bot_id, bot_name, pointer = bot_row[0], bot_row[1], (bot_row[2] or "")
        if pointer:
            report["skipped"] += 1
            continue

        candidates = db.execute(_CANDIDATES_SQL, (bot_id,)).fetchall()
        if not candidates:
            report["skipped"] += 1
            continue

        keep = candidates[0][0]
        to_archive = [r[0] for r in candidates[1:]]

        report["adopted"] += 1
        report["archived"] += len(to_archive)
        report["details"].append(
            {
                "bot_id": bot_id,
                "bot_name": bot_name,
                "keep": keep,
                "archive": to_archive,
            }
        )

        if dry_run:
            continue

        db.execute(
            "UPDATE projects SET main_session_id = ? WHERE id = ?", (keep, bot_id)
        )
        for sid in to_archive:
            db.execute("UPDATE sessions SET archived = 1 WHERE id = ?", (sid,))

    if not dry_run and (report["adopted"] or report["archived"]):
        db.commit()
        log.info(
            "single-thread migration: adopted %d bot threads, archived %d "
            "sibling chats (archived chats stay searchable via history_recall)",
            report["adopted"],
            report["archived"],
        )

    return report
