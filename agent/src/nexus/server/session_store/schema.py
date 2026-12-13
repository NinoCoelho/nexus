"""SQLite schema helpers — FTS5 DDL and one-shot pre-loom migration.

Exports:
- ``_FTS_SCHEMA`` — DDL string for FTS5 virtual table + sync triggers.
- ``init_fts(loom_store)`` — creates the FTS5 table on an existing loom store.
- ``migrate_legacy_schema(db_path)`` — migrates the old integer-timestamp schema
  to loom's ISO-timestamp schema (runs once at startup if needed).
"""

from __future__ import annotations

import logging
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from loom.store.session import SessionStore as LoomSessionStore

log = logging.getLogger(__name__)

# ── Nexus FTS5 schema (appended to loom's tables) ────────────────────────────

_FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    content,
    content='messages',
    content_rowid='rowid'
);
CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, content) VALUES (new.rowid, new.content);
END;
CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, content)
        VALUES ('delete', old.rowid, old.content);
END;
CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, content)
        VALUES ('delete', old.rowid, old.content);
    INSERT INTO messages_fts(rowid, content) VALUES (new.rowid, new.content);
END;
"""

# Feedback table — Nexus-only, sits alongside loom's messages table.
# Keyed by (session_id, seq) so it survives history rewrites for a given
# turn. ``ON DELETE CASCADE`` would be ideal but loom doesn't enable
# foreign keys; we clean up explicitly when a session is deleted.
_FEEDBACK_SCHEMA = """
CREATE TABLE IF NOT EXISTS message_feedback (
    session_id TEXT NOT NULL,
    seq        INTEGER NOT NULL,
    value      TEXT,
    pinned     INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (session_id, seq),
    CHECK(value IS NULL OR value IN ('up', 'down'))
);
"""

# Durable HITL event log — feeds the bell/notification center so the user can
# see prompts that fired (and possibly timed out) while no UI was attached.
# In-memory ``_pending`` futures live in pubsub.py and are lost on restart;
# this table is the user-visible audit trail.
_HITL_EVENTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS hitl_events (
    request_id   TEXT PRIMARY KEY,
    session_id   TEXT NOT NULL,
    kind         TEXT NOT NULL,
    prompt       TEXT NOT NULL,
    payload_json TEXT,
    status       TEXT NOT NULL,
    answer       TEXT,
    reason       TEXT,
    created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    resolved_at  TEXT,
    CHECK(status IN ('pending','answered','auto_answered','cancelled','timed_out'))
);
CREATE INDEX IF NOT EXISTS hitl_events_created_idx
    ON hitl_events(created_at DESC);
CREATE INDEX IF NOT EXISTS hitl_events_session_idx
    ON hitl_events(session_id);
"""

# Durable parked HITL request state — survives server restart so the agent
# can resume a turn after the user answers (potentially much) later.
# `parked_messages_json` is the snapshot of loom's all_messages up through the
# ASSISTANT message that contains the ask_user tool_call. On resume we append
# a TOOL message with the user's answer and run a fresh `run_turn_stream`
# from that history.
_HITL_PENDING_SCHEMA = """
CREATE TABLE IF NOT EXISTS hitl_pending (
    request_id           TEXT PRIMARY KEY,
    session_id           TEXT NOT NULL,
    tool_call_id         TEXT NOT NULL,
    kind                 TEXT NOT NULL,
    prompt               TEXT NOT NULL,
    choices_json         TEXT,
    fields_json          TEXT,
    form_title           TEXT,
    form_description     TEXT,
    "default"            TEXT,
    timeout_seconds      INTEGER,
    deadline_at          TEXT,
    created_at           TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    parked_messages_json TEXT NOT NULL DEFAULT '[]',
    parked_store_len     INTEGER,
    model_id             TEXT,
    status               TEXT NOT NULL DEFAULT 'parked',
    answered_at          TEXT,
    answer_json          TEXT,
    CHECK(status IN ('parked','answered','expired','cancelled'))
);
CREATE INDEX IF NOT EXISTS hitl_pending_session_idx
    ON hitl_pending(session_id, status);
CREATE INDEX IF NOT EXISTS hitl_pending_deadline_idx
    ON hitl_pending(deadline_at)
    WHERE deadline_at IS NOT NULL;
"""

# Browser Web Push subscriptions. Single-user app, so no user id —
# the endpoint is unique per browser/profile.
_PUSH_SUBS_SCHEMA = """
CREATE TABLE IF NOT EXISTS push_subscriptions (
    endpoint     TEXT PRIMARY KEY,
    p256dh       TEXT NOT NULL,
    auth         TEXT NOT NULL,
    user_agent   TEXT,
    created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

# Native iOS devices (APNs). The device token is issued by Apple and
# rotated by the OS; the app re-registers on every launch, so upsert on
# token is enough. ``bundle_id`` records what the token belongs to (the
# app can be installed under a dev bundle id in sandbox builds).
_APNS_DEVICES_SCHEMA = """
CREATE TABLE IF NOT EXISTS apns_devices (
    token        TEXT PRIMARY KEY,
    bundle_id    TEXT,
    environment  TEXT NOT NULL DEFAULT 'production',
    created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

# LLM error log — tracks rate limits, timeouts, context overflows, empty
# responses, auth failures, etc. per session for observability and the
# future error dashboard.
_LLM_ERRORS_SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_errors (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id      TEXT NOT NULL,
    created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    error_type      TEXT NOT NULL,
    status_code     INTEGER,
    provider        TEXT,
    model           TEXT,
    message         TEXT,
    retryable       INTEGER NOT NULL DEFAULT 0,
    retry_attempt   INTEGER,
    tokens_in       INTEGER,
    context_window  INTEGER
);
CREATE INDEX IF NOT EXISTS llm_errors_session_idx
    ON llm_errors(session_id);
CREATE INDEX IF NOT EXISTS llm_errors_type_time_idx
    ON llm_errors(error_type, created_at DESC);
CREATE INDEX IF NOT EXISTS llm_errors_created_idx
    ON llm_errors(created_at DESC);
"""

_PAUSED_TURNS_SCHEMA = """
CREATE TABLE IF NOT EXISTS paused_turns (
    session_id          TEXT PRIMARY KEY,
    user_message        TEXT NOT NULL,
    working_messages    TEXT NOT NULL,
    paused_at           TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    retry_after         TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'paused',
    model_id            TEXT,
    error_detail        TEXT,
    resume_count        INTEGER NOT NULL DEFAULT 0
);
"""

_PROJECTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    instructions  TEXT NOT NULL DEFAULT '',
    persona       TEXT NOT NULL DEFAULT '',
    handle        TEXT NOT NULL DEFAULT '',
    vault_path    TEXT NOT NULL,
    color         TEXT NOT NULL DEFAULT '',
    icon          TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS projects_updated_idx ON projects(updated_at DESC);
"""


def _ensure_hitl_columns(db) -> None:
    """Add ``parked_store_len`` to ``hitl_pending`` (idempotent).

    Records how many session-history messages the parking turn persisted
    (``history + user + partial assistant``, no tool calls). ``drive_parked_resume``
    compares it against the live history to detect turns that ran between
    the park and the answer, and appends the continuation instead of
    replacing the history with the stale parked snapshot (which would
    silently drop the interleaved turns). ``NULL`` on rows parked by older
    builds — those keep the pre-existing replace behaviour.
    """
    cols = {r[1] for r in db.execute("PRAGMA table_info(hitl_pending)").fetchall()}
    if not cols:
        return
    if "parked_store_len" not in cols:
        db.execute("ALTER TABLE hitl_pending ADD COLUMN parked_store_len INTEGER")
        db.commit()


def _ensure_feedback_pinned_column(db) -> None:
    """Migrate older databases that pre-date the ``pinned`` column."""
    cols = {r[1] for r in db.execute("PRAGMA table_info(message_feedback)").fetchall()}
    if cols and "pinned" not in cols:
        db.execute(
            "ALTER TABLE message_feedback ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0"
        )
        db.commit()


def _ensure_subagent_columns(db) -> None:
    """Migrate older databases that pre-date the spawn_subagents columns.

    Adds ``parent_session_id`` and ``hidden`` to the loom-owned ``sessions``
    table so child sessions spawned by the spawn_subagents tool can be linked
    back to the parent and hidden from the default sidebar listing.
    """
    cols = {r[1] for r in db.execute("PRAGMA table_info(sessions)").fetchall()}
    if not cols:
        return
    if "parent_session_id" not in cols:
        db.execute("ALTER TABLE sessions ADD COLUMN parent_session_id TEXT")
    if "hidden" not in cols:
        db.execute("ALTER TABLE sessions ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0")
    db.commit()


def _ensure_project_column(db) -> None:
    cols = {r[1] for r in db.execute("PRAGMA table_info(sessions)").fetchall()}
    if not cols:
        return
    if "project_id" not in cols:
        db.execute("ALTER TABLE sessions ADD COLUMN project_id TEXT")
        db.commit()


def _ensure_session_archive_columns(db) -> None:
    """Add ``archived``, ``origin`` and ``team`` to the loom-owned ``sessions`` table.

    ``archived`` hides a session from every default listing while keeping it
    restorable (delete is permanent, archive is the soft path). ``origin``
    stores a JSON blob describing what created the session
    (``{"kind": "workflow", "source": ..., "run_id": ...}``) so internal
    sessions can be monitored from the owning bot's activity view. ``team``
    holds a JSON blob (``{"name", "members", "mode"}``) for group chats —
    sessions where several bots take turns answering.
    """
    cols = {r[1] for r in db.execute("PRAGMA table_info(sessions)").fetchall()}
    if not cols:
        return
    if "archived" not in cols:
        db.execute("ALTER TABLE sessions ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
    if "origin" not in cols:
        db.execute("ALTER TABLE sessions ADD COLUMN origin TEXT")
    if "team" not in cols:
        db.execute("ALTER TABLE sessions ADD COLUMN team TEXT")
        db.commit()


def _ensure_bot_columns(db) -> None:
    """Add ``persona``/``handle`` to ``projects`` (projects → bots rename).

    Idempotent and self-healing: on every boot it backfills missing handles
    (from the bot name, unique per store rules) and seeds ``persona`` from
    description + instructions for pre-existing projects that never got one.
    NOTE: ``db`` is loom's connection — no row_factory, so rows are plain
    tuples and must be read positionally.
    """
    cols = {r[1] for r in db.execute("PRAGMA table_info(projects)").fetchall()}
    if not cols:
        return
    if "persona" not in cols:
        db.execute("ALTER TABLE projects ADD COLUMN persona TEXT NOT NULL DEFAULT ''")
    if "handle" not in cols:
        db.execute("ALTER TABLE projects ADD COLUMN handle TEXT NOT NULL DEFAULT ''")
    if "model" not in cols:
        db.execute("ALTER TABLE projects ADD COLUMN model TEXT NOT NULL DEFAULT ''")
    if "main_session_id" not in cols:
        # One endless thread per bot. Empty string means "not adopted yet";
        # ``SessionStore.main_session_for_bot`` is self-healing and adopts the
        # most recent visible chat on first use, so an empty or dangling
        # pointer can never brick a bot (``delete(session_id)`` is
        # user-reachable, so dangling is a normal state, not a corruption).
        db.execute(
            "ALTER TABLE projects ADD COLUMN main_session_id TEXT NOT NULL DEFAULT ''"
        )
    db.commit()

    import re as _re

    def _slug(name: str) -> str:
        slug = _re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
        return _re.sub(r"-+", "-", slug)[:32] or "bot"

    # "main" and the coordinator's name-slug are reserved — @nico must
    # always route to the coordinator, never to a project bot.
    reserved = {"main"}
    try:
        from ...config_file import load_cached

        _coord = getattr(load_cached(), "coordinator", None)
        if _coord is not None and (_coord.name or "").strip():
            _cslug = _re.sub(r"[^a-z0-9]+", "-", _coord.name.lower()).strip("-")
            reserved.add(_re.sub(r"-+", "-", _cslug)[:32])
    except Exception:
        pass

    # Positional: id, name, description, instructions, handle — loom's
    # connection has no row_factory.
    rows = db.execute(
        "SELECT id, name, description, instructions, handle FROM projects"
    ).fetchall()
    taken = {r[4] for r in rows if r[4]}
    for row in rows:
        pid, name = row[0], row[1]
        desc = (row[2] or "").strip()
        instr = (row[3] or "").strip()
        handle = row[4] or ""
        if not handle:
            base = _slug(name)
            if base in reserved:
                base = f"{base}-bot"
            handle, n = base, 1
            while handle in taken:
                n += 1
                handle = f"{base}-{n}"
            taken.add(handle)
            db.execute("UPDATE projects SET handle = ? WHERE id = ?", (handle, pid))
        seed = desc
        if instr:
            seed = f"{seed}\n\n{instr}" if seed else instr
        if seed:
            db.execute(
                "UPDATE projects SET persona = ? WHERE id = ? AND persona = ''",
                (seed, pid),
            )
    db.commit()


def _ensure_reasoning_content_column(db) -> None:
    """Add reasoning_content column to loom's messages table if missing.

    DeepSeek reasoning models require the full chain-of-thought to be
    passed back on every turn.  The column stores it per assistant message
    so subsequent turns can re-encode it in the API payload.
    """
    cols = {r[1] for r in db.execute("PRAGMA table_info(messages)").fetchall()}
    if cols and "reasoning_content" not in cols:
        db.execute("ALTER TABLE messages ADD COLUMN reasoning_content TEXT")
        db.commit()


def _ensure_message_origin_column(db) -> None:
    """Add origin column to loom's messages table if missing.

    Per-message channel tag ("web" | "chrome-extension" | "ios" | …)
    so any surface can show where each message and
    each reply came from. Written by ``SessionStore.replace_history``
    (same seq-index pattern as reasoning_content); NULL = untagged
    (legacy rows), rendered without a badge.
    """
    cols = {r[1] for r in db.execute("PRAGMA table_info(messages)").fetchall()}
    if cols and "origin" not in cols:
        db.execute("ALTER TABLE messages ADD COLUMN origin TEXT")
        db.commit()


def _ensure_cost_columns(db) -> None:
    """Add cost tracking columns to sessions table if missing.

    Adds ``input_cost`` and ``output_cost`` (REAL, default 0.0) to track
    the cumulative USD cost of each session based on token usage and model
    pricing. The ``CostTracker`` class (cost_tracker.py) manages updates
    via ``SessionStore.bump_usage_with_cost``.
    """
    cols = {r[1] for r in db.execute("PRAGMA table_info(sessions)").fetchall()}
    if not cols:
        return
    added = []
    if "input_cost" not in cols:
        db.execute("ALTER TABLE sessions ADD COLUMN input_cost REAL DEFAULT 0.0")
        added.append("input_cost")
    if "output_cost" not in cols:
        db.execute("ALTER TABLE sessions ADD COLUMN output_cost REAL DEFAULT 0.0")
        added.append("output_cost")
    if added:
        db.commit()
        log.info("cost migration: added columns %s to sessions table", added)


_ARCHIVE_PARTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS parts_fts USING fts5(
    content,
    session_id UNINDEXED,
    line_no UNINDEXED,
    msg_idx UNINDEXED,
    role UNINDEXED,
    ts UNINDEXED,
    reason UNINDEXED
);
CREATE TABLE IF NOT EXISTS parts_meta (
    session_id TEXT PRIMARY KEY,
    line_count INTEGER NOT NULL DEFAULT 0
);
"""


def init_fts(loom_store: LoomSessionStore) -> None:
    """Create the FTS5 virtual table + sync triggers if missing."""
    db = loom_store._db
    fts_existed = bool(
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages_fts'"
        ).fetchone()
    )
    db.executescript(_FTS_SCHEMA)
    db.executescript(_FEEDBACK_SCHEMA)
    db.executescript(_HITL_EVENTS_SCHEMA)
    db.executescript(_HITL_PENDING_SCHEMA)
    db.executescript(_PUSH_SUBS_SCHEMA)
    db.executescript(_APNS_DEVICES_SCHEMA)
    db.executescript(_LLM_ERRORS_SCHEMA)
    db.executescript(_PAUSED_TURNS_SCHEMA)
    db.executescript(_PROJECTS_SCHEMA)
    # Compaction-archive search index (nexus.agent.loop.parts_index owns it;
    # created here so sweeps and searches never race its creation).
    db.executescript(_ARCHIVE_PARTS_SCHEMA)
    _ensure_feedback_pinned_column(db)
    _ensure_hitl_columns(db)
    _ensure_subagent_columns(db)
    _ensure_project_column(db)
    _ensure_session_archive_columns(db)
    _ensure_bot_columns(db)
    _ensure_reasoning_content_column(db)
    _ensure_message_origin_column(db)
    _ensure_cost_columns(db)
    # One endless thread per bot. Idempotent: it only touches bots whose
    # main_session_id is still empty, so it runs once and no-ops thereafter.
    # Never fatal — a store that can't be migrated must still boot.
    try:
        from .migrate_single_thread import adopt_main_threads

        adopt_main_threads(db)
    except Exception:  # noqa: BLE001
        log.exception("single-thread adoption failed; chats remain as they were")
    # Backfill FTS for existing messages when the table was just created.
    if not fts_existed:
        msg_count = db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        if msg_count > 0:
            db.execute("INSERT INTO messages_fts(messages_fts) VALUES ('rebuild')")
            db.commit()


# ── Migration from pre-loom schema ───────────────────────────────────────────


def migrate_legacy_schema(db_path: Path) -> None:
    """One-shot migration from Nexus's pre-loom schema to loom's schema.

    Detects the old schema by the presence of an integer ``created_at``
    on the ``sessions`` table (the legacy schema stored epoch seconds as
    NOT NULL INTEGER, while loom stores ISO timestamps via CURRENT_TIMESTAMP).

    Strategy:
    1. Backup the file (idempotent — won't overwrite an existing backup).
    2. Read all session and message rows from the old tables.
    3. DROP the old tables (so loom can re-create them with the correct schema).
    4. Let the caller's ``LoomSessionStore(db_path)`` create fresh tables.
    5. Insert migrated rows into the fresh tables (done in ``__init__`` after
       loom is initialised).

    To avoid a two-step init, the migrated data is written to a temporary
    pickle-style in-memory structure and returned; the caller inserts it.
    Actually — simpler: we do the full migration here by opening loom ourselves
    after dropping the old tables.
    """
    bak = db_path.with_suffix(".sqlite.pre-loom-migration.bak")
    try:
        # --- detect legacy format ---
        conn = sqlite3.connect(str(db_path))
        try:
            cols = {
                row[1]: row[2]  # name -> type
                for row in conn.execute("PRAGMA table_info(sessions)").fetchall()
            }
        finally:
            conn.close()

        if "created_at" not in cols:
            return  # no sessions table — fresh DB

        # Legacy schema used "INTEGER NOT NULL" for created_at.
        # Loom uses "TIMESTAMP" (DEFAULT CURRENT_TIMESTAMP, i.e. an ISO string).
        if "INTEGER" not in cols["created_at"].upper():
            return  # already loom format

        # --- backup (idempotent) ---
        if not bak.exists():
            shutil.copy2(str(db_path), str(bak))
            log.info("session migration: backed up %s → %s", db_path, bak)

        # --- read legacy data ---
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        try:
            # Read sessions — handle old DBs that may lack some columns.
            try:
                sess_rows = conn.execute(
                    "SELECT id, title, context, created_at, updated_at, model, "
                    "input_tokens, output_tokens, tool_call_count FROM sessions"
                ).fetchall()
            except sqlite3.OperationalError:
                sess_rows = conn.execute(
                    "SELECT id, title, context, created_at, updated_at FROM sessions"
                ).fetchall()
            msg_rows = conn.execute(
                "SELECT session_id, seq, role, content, tool_calls, tool_call_id, created_at "
                "FROM messages ORDER BY session_id, seq"
            ).fetchall()
        finally:
            conn.close()

        def _int_to_iso(ts: Any) -> str:
            return datetime.fromtimestamp(int(ts), tz=UTC).strftime("%Y-%m-%d %H:%M:%S")

        def _col(row: sqlite3.Row, name: str, default: Any = None) -> Any:
            try:
                return row[name]
            except (IndexError, KeyError):
                return default

        # --- drop old tables so loom can re-create them with correct schema ---
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("DROP TABLE IF EXISTS messages")
            conn.execute("DROP TABLE IF EXISTS sessions")
            conn.commit()
        finally:
            conn.close()

        # --- let loom create fresh tables ---
        loom = LoomSessionStore(db_path)

        # --- insert migrated data ---
        for s in sess_rows:
            created_iso = _int_to_iso(s["created_at"])
            updated_iso = _int_to_iso(s["updated_at"])
            loom._db.execute(
                "INSERT OR IGNORE INTO sessions "
                "(id, title, context, created_at, updated_at, model, "
                " input_tokens, output_tokens, tool_call_count) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    s["id"],
                    s["title"] or "New session",
                    _col(s, "context"),
                    created_iso,
                    updated_iso,
                    _col(s, "model"),
                    _col(s, "input_tokens", 0),
                    _col(s, "output_tokens", 0),
                    _col(s, "tool_call_count", 0),
                ),
            )
        loom._db.commit()

        for m in msg_rows:
            created_iso = _int_to_iso(m["created_at"])
            loom._db.execute(
                "INSERT OR IGNORE INTO messages "
                "(session_id, seq, role, content, tool_calls, tool_call_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    m["session_id"],
                    m["seq"],
                    m["role"],
                    m["content"],
                    m["tool_calls"],
                    m["tool_call_id"],
                    created_iso,
                ),
            )
        loom._db.commit()
        loom._db.close()

        log.info(
            "session migration: migrated %d sessions, %d messages from legacy schema",
            len(sess_rows),
            len(msg_rows),
        )

    except Exception:
        log.exception(
            "session migration FAILED — legacy data preserved at %s; "
            "new data will go into loom's schema going forward",
            bak,
        )
