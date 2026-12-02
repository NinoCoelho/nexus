"""ProjectStore — CRUD data access for the Projects feature.

Projects are named workspaces that group related chat sessions with
project-scoped instructions and an auto-created vault subfolder.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .session_store.models import _ts_to_int

log = logging.getLogger(__name__)


@dataclass
class Project:
    id: str
    name: str
    description: str
    instructions: str
    vault_path: str
    color: str
    icon: str
    created_at: int
    updated_at: int
    persona: str = ""
    handle: str = ""
    # Per-bot model override (a [[models]] entry id or provider model id).
    # Empty = use [agent].default_model. Respected at LLM-call time in
    # loop/_builder._choose_model (per-bot > default).
    model: str = ""
    # The bot's one endless thread. Empty = not adopted yet; resolve through
    # SessionStore.main_session_for_bot, which is self-healing. Never read
    # this directly to open a chat.
    main_session_id: str = ""


@dataclass
class ProjectSummary:
    id: str
    name: str
    description: str
    color: str
    icon: str
    session_count: int
    created_at: int
    updated_at: int
    persona: str = ""
    handle: str = ""
    model: str = ""
    vault_path: str = ""
    # The bot's one endless thread (see Project.main_session_id). Carried on
    # the summary so ``GET /bots`` can tell a client *which* session is the
    # bot's thread; without it every caller had to list sessions and guess
    # "the most recently updated one with this project_id".
    main_session_id: str = ""


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    slug = re.sub(r"-+", "-", slug)
    return slug[:60] or "project"


def bot_handle_from_name(name: str) -> str:
    """Mention handle for a bot — short slug of its name."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    slug = re.sub(r"-+", "-", slug)
    return slug[:32] or "bot"


def _reserved_handles() -> set[str]:
    """Handles no project bot may take: the coordinator id and the slug of
    the coordinator's configured name (mentions like @nico must always reach
    the coordinator). Best-effort — config load failure just reserves "main".
    """
    reserved = {"main"}
    try:
        from ..config_file import load_cached

        coord = getattr(load_cached(), "coordinator", None)
        if coord is not None and (coord.name or "").strip():
            reserved.add(bot_handle_from_name(coord.name))
    except Exception:
        pass
    return reserved


class ProjectStore:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path

    def _connect(self) -> Any:
        import sqlite3

        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _unique_vault_path(self, conn: Any, name: str) -> str:
        base = _slugify(name)
        vault_path = f"projects/{base}"
        n = 1
        while conn.execute(
            "SELECT 1 FROM projects WHERE vault_path = ?", (vault_path,)
        ).fetchone():
            n += 1
            vault_path = f"projects/{base}-{n}"
        return vault_path

    def _unique_handle(self, conn: Any, name: str, *, exclude_id: str | None = None) -> str:
        base = bot_handle_from_name(name)
        reserved = _reserved_handles()
        if base in reserved:
            base = f"{base}-bot"  # coordinator id/name-slug is reserved
        handle = base
        n = 1
        while conn.execute(
            "SELECT 1 FROM projects WHERE handle = ? AND id != COALESCE(?, '')",
            (handle, exclude_id),
        ).fetchone():
            n += 1
            handle = f"{base}-{n}"
        return handle

    def create(
        self,
        *,
        name: str,
        description: str = "",
        instructions: str = "",
        color: str = "",
        icon: str = "",
        persona: str = "",
        model: str = "",
    ) -> Project:
        pid = uuid.uuid4().hex
        conn = self._connect()
        try:
            vault_path = self._unique_vault_path(conn, name)
            handle = self._unique_handle(conn, name)
            conn.execute(
                "INSERT INTO projects (id, name, description, instructions, persona, handle, "
                "vault_path, color, icon, model) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (pid, name, description, instructions, persona, handle, vault_path, color, icon, model),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM projects WHERE id = ?", (pid,)
            ).fetchone()
        finally:
            conn.close()

        from ..home import vault_root

        folder = vault_root() / vault_path
        folder.mkdir(parents=True, exist_ok=True)
        readme = folder / "README.md"
        if not readme.exists():
            readme.write_text(f"# {name}\n\n{description}\n", encoding="utf-8")

        return self._row_to_project(row)

    def get(self, project_id: str) -> Project | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM projects WHERE id = ?", (project_id,)
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return self._row_to_project(row)

    # ``main_session_id`` is added by the boot migration, so naming it in a
    # SELECT fails at execute time (not at row-read time) on a database that
    # hasn't migrated yet — the guarded-read pattern in ``_row_to_project``
    # cannot rescue that. Hence two query shapes and one fallback.
    _LIST_SQL = """
        SELECT p.id, p.name, p.description, p.color, p.icon, p.persona, p.handle,
               p.vault_path, {main_session}, p.created_at, p.updated_at,
               (SELECT COUNT(*) FROM sessions s
                WHERE s.project_id = p.id AND COALESCE(s.hidden, 0) = 0
                  AND COALESCE(s.archived, 0) = 0) AS session_count
        FROM projects p
        ORDER BY p.updated_at DESC
        LIMIT ?
    """

    def list(self, limit: int = 50) -> list[ProjectSummary]:
        conn = self._connect()
        try:
            try:
                rows = conn.execute(
                    self._LIST_SQL.format(main_session="p.main_session_id"), (limit,)
                ).fetchall()
            except sqlite3.OperationalError:
                rows = conn.execute(
                    self._LIST_SQL.format(main_session="'' AS main_session_id"), (limit,)
                ).fetchall()
        finally:
            conn.close()
        return [
            ProjectSummary(
                id=r["id"],
                name=r["name"],
                description=r["description"] or "",
                color=r["color"] or "",
                icon=r["icon"] or "",
                session_count=r["session_count"] or 0,
                created_at=_ts_to_int(r["created_at"]),
                updated_at=_ts_to_int(r["updated_at"]),
                persona=r["persona"] or "",
                handle=r["handle"] or "",
                vault_path=r["vault_path"] or "",
                main_session_id=r["main_session_id"] or "",
            )
            for r in rows
        ]

    def update(self, project_id: str, **fields: Any) -> None:
        allowed = {
            "name", "description", "instructions", "color", "icon",
            "persona", "model",
        }
        updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not updates:
            return
        conn = self._connect()
        try:
            if "name" in updates:
                updates["handle"] = self._unique_handle(conn, updates["name"], exclude_id=project_id)
            sets = ", ".join(f"{k} = ?" for k in updates)
            values = list(updates.values()) + [project_id]
            conn.execute(
                f"UPDATE projects SET {sets}, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                values,
            )
            conn.commit()
        finally:
            conn.close()

    def set_main_session(self, project_id: str, session_id: str) -> None:
        """Point a bot at its endless thread.

        Deliberately not routed through ``update``: that one re-derives the
        handle whenever ``name`` is present and bumps ``updated_at``, and the
        bots list is sorted by ``updated_at``. Adopting a thread is bookkeeping,
        not activity — it must not reorder the sidebar.
        """
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE projects SET main_session_id = ? WHERE id = ?",
                (session_id or "", project_id),
            )
            conn.commit()
        finally:
            conn.close()

    def delete(self, project_id: str) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE sessions SET project_id = NULL WHERE project_id = ?",
                (project_id,),
            )
            conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            conn.commit()
        finally:
            conn.close()

    def move_session(self, session_id: str, project_id: str | None) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE sessions SET project_id = ? WHERE id = ?",
                (project_id, session_id),
            )
            conn.commit()
        finally:
            conn.close()

    def get_by_handle(self, handle: str) -> Project | None:
        """Resolve a bot by its @mention handle."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM projects WHERE handle = ?", (handle.lstrip("@").lower(),)
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return self._row_to_project(row)

    def get_project_for_session(self, session_id: str) -> Project | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT p.* FROM projects p "
                "JOIN sessions s ON s.project_id = p.id "
                "WHERE s.id = ?",
                (session_id,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return self._row_to_project(row)

    def _row_to_project(self, row: Any) -> Project:
        # Guarded reads: these columns are added by the boot migration, so a
        # row fetched before it ran (or by an older cached statement) may not
        # carry them. Same pattern the `model` column already uses.
        try:
            model = row["model"] or ""
        except (KeyError, IndexError):
            model = ""
        try:
            main_session_id = row["main_session_id"] or ""
        except (KeyError, IndexError):
            main_session_id = ""
        return Project(
            main_session_id=main_session_id,
            id=row["id"],
            name=row["name"],
            description=row["description"] or "",
            instructions=row["instructions"] or "",
            vault_path=row["vault_path"],
            color=row["color"] or "",
            icon=row["icon"] or "",
            created_at=_ts_to_int(row["created_at"]),
            updated_at=_ts_to_int(row["updated_at"]),
            persona=row["persona"] or "",
            handle=row["handle"] or "",
            model=model,
        )
