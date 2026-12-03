"""Cost tracking for LLM usage across sessions, bots, and time periods.

This module provides the ``CostTracker`` class for tracking and aggregating
LLM costs based on token usage. It integrates with the existing session store
and pricing infrastructure (``usage_pricing.py``) to provide:

* Per-session cost tracking with input/output breakdown
* Bot-level cost aggregation (all sessions for a project)
* Daily and monthly cost summaries
* Safe migration that adds cost columns to the sessions table

The cost columns are updated via ``SessionStore.bump_usage_with_cost`` (a new
wrapper around the existing ``bump_usage``) so cost calculation happens
automatically after each turn.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Optional

from .usage_pricing import estimate_cost, lookup_pricing

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class SessionCost:
    """Cost breakdown for a single session."""

    session_id: str
    input_cost: float
    output_cost: float
    total_cost: float
    input_tokens: int
    output_tokens: int
    model: str


@dataclass(frozen=True)
class BotCost:
    """Aggregated cost for all sessions belonging to a bot/project."""

    project_id: str
    total_cost: float
    session_count: int
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True)
class PeriodCost:
    """Cost summary for a time period (day/month)."""

    period: str  # YYYY-MM-DD or YYYY-MM
    total_cost: float
    session_count: int
    input_tokens: int
    output_tokens: int


class CostTracker:
    """Tracks and aggregates LLM usage costs at the session and bot level.

    This class provides read-only cost queries. Cost updates happen via
    ``SessionStore.bump_usage_with_cost`` which calls ``update_session_cost``
    internally after each turn.
    """

    def __init__(self, db_path: Path) -> None:
        """Initialize the cost tracker.

        Args:
            db_path: Path to the sessions.sqlite database.
        """
        self._db_path = db_path
        # Ensure cost columns exist (safe idempotent migration)
        self._ensure_cost_columns()

    def _connect(self) -> sqlite3.Connection:
        """Open a connection to the sessions database."""
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_cost_columns(self) -> None:
        """Add cost columns to sessions table if they don't exist.

        This is an idempotent migration that runs on every CostTracker init.
        It adds:
        * input_cost REAL DEFAULT 0.0
        * output_cost REAL DEFAULT 0.0

        Both columns default to 0.0 so the migration is safe and non-breaking.
        Existing sessions will show $0 cost until their next turn.
        """
        conn = self._connect()
        try:
            # Check which columns exist
            cols = {
                r[1]
                for r in conn.execute("PRAGMA table_info(sessions)").fetchall()
            }
            if not cols:
                log.warning("sessions table doesn't exist yet; skipping cost migration")
                return

            added = []
            if "input_cost" not in cols:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN input_cost REAL DEFAULT 0.0"
                )
                added.append("input_cost")
            if "output_cost" not in cols:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN output_cost REAL DEFAULT 0.0"
                )
                added.append("output_cost")

            if added:
                conn.commit()
                log.info("cost migration: added columns %s to sessions table", added)
        except Exception:
            log.exception("cost migration failed; costs will not be tracked")
        finally:
            conn.close()

    def update_session_cost(
        self,
        session_id: str,
        *,
        model: str,
        input_tokens: int,
        output_tokens: int,
    ) -> tuple[float, float]:
        """Calculate and store cost for the given token usage.

        This method is called by ``SessionStore.bump_usage_with_cost`` after
        each turn to update the cumulative cost for a session.

        Args:
            session_id: The session being updated.
            model: Model name (used for pricing lookup).
            input_tokens: Tokens to add to input cost.
            output_tokens: Tokens to add to output cost.

        Returns:
            Tuple of (input_cost, output_cost) in USD that were added.
            Returns (0.0, 0.0) if pricing is unknown or tokens are zero.
        """
        # Lookup pricing for this model
        pricing = lookup_pricing(model)
        if pricing is None:
            log.debug(
                "cost tracking: no pricing for model %s (session %s)",
                model,
                session_id,
            )
            return 0.0, 0.0

        # Calculate incremental cost for this turn
        input_cost = (input_tokens * pricing.input_per_million) / 1_000_000.0
        output_cost = (output_tokens * pricing.output_per_million) / 1_000_000.0

        if input_cost == 0.0 and output_cost == 0.0:
            return 0.0, 0.0

        # Update cumulative costs in database
        conn = self._connect()
        try:
            conn.execute(
                """
                UPDATE sessions
                SET input_cost = COALESCE(input_cost, 0.0) + ?,
                    output_cost = COALESCE(output_cost, 0.0) + ?
                WHERE id = ?
                """,
                (input_cost, output_cost, session_id),
            )
            conn.commit()
            log.debug(
                "cost tracking: session %s += $%.6f (in) + $%.6f (out)",
                session_id,
                input_cost,
                output_cost,
            )
        finally:
            conn.close()

        return input_cost, output_cost

    def get_session_cost(self, session_id: str) -> Optional[SessionCost]:
        """Get the cumulative cost for a single session.

        Args:
            session_id: The session to query.

        Returns:
            SessionCost with breakdown, or None if session doesn't exist.
        """
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT
                    id,
                    model,
                    COALESCE(input_tokens, 0) as input_tokens,
                    COALESCE(output_tokens, 0) as output_tokens,
                    COALESCE(input_cost, 0.0) as input_cost,
                    COALESCE(output_cost, 0.0) as output_cost
                FROM sessions
                WHERE id = ?
                """,
                (session_id,),
            ).fetchone()

            if not row:
                return None

            return SessionCost(
                session_id=row["id"],
                input_cost=row["input_cost"],
                output_cost=row["output_cost"],
                total_cost=row["input_cost"] + row["output_cost"],
                input_tokens=row["input_tokens"],
                output_tokens=row["output_tokens"],
                model=row["model"] or "unknown",
            )
        finally:
            conn.close()

    def get_bot_cost(self, project_id: str) -> BotCost:
        """Get aggregated cost for all sessions belonging to a bot/project.

        Args:
            project_id: The bot/project ID to aggregate.

        Returns:
            BotCost with total cost and session count.
        """
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) as session_count,
                    SUM(COALESCE(input_tokens, 0)) as input_tokens,
                    SUM(COALESCE(output_tokens, 0)) as output_tokens,
                    SUM(COALESCE(input_cost, 0.0)) as input_cost,
                    SUM(COALESCE(output_cost, 0.0)) as output_cost
                FROM sessions
                WHERE project_id = ?
                """,
                (project_id,),
            ).fetchone()

            return BotCost(
                project_id=project_id,
                total_cost=(row["input_cost"] or 0.0) + (row["output_cost"] or 0.0),
                session_count=row["session_count"] or 0,
                input_tokens=row["input_tokens"] or 0,
                output_tokens=row["output_tokens"] or 0,
            )
        finally:
            conn.close()

    def get_daily_cost(self, days: int = 30) -> list[PeriodCost]:
        """Get daily cost breakdown for the last N days.

        Args:
            days: Number of days to include (default 30).

        Returns:
            List of PeriodCost, one per day, newest first.
        """
        cutoff = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%d")

        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT
                    DATE(updated_at) as day,
                    COUNT(*) as session_count,
                    SUM(COALESCE(input_tokens, 0)) as input_tokens,
                    SUM(COALESCE(output_tokens, 0)) as output_tokens,
                    SUM(COALESCE(input_cost, 0.0)) as input_cost,
                    SUM(COALESCE(output_cost, 0.0)) as output_cost
                FROM sessions
                WHERE DATE(updated_at) >= ?
                GROUP BY DATE(updated_at)
                ORDER BY DATE(updated_at) DESC
                """,
                (cutoff,),
            ).fetchall()

            return [
                PeriodCost(
                    period=row["day"],
                    total_cost=(row["input_cost"] or 0.0)
                    + (row["output_cost"] or 0.0),
                    session_count=row["session_count"] or 0,
                    input_tokens=row["input_tokens"] or 0,
                    output_tokens=row["output_tokens"] or 0,
                )
                for row in rows
            ]
        finally:
            conn.close()

    def get_monthly_cost(self, months: int = 12) -> list[PeriodCost]:
        """Get monthly cost breakdown for the last N months.

        Args:
            months: Number of months to include (default 12).

        Returns:
            List of PeriodCost, one per month (YYYY-MM), newest first.
        """
        cutoff_date = datetime.now(UTC) - timedelta(days=months * 31)
        cutoff = cutoff_date.strftime("%Y-%m")

        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT
                    STRFTIME('%Y-%m', updated_at) as month,
                    COUNT(*) as session_count,
                    SUM(COALESCE(input_tokens, 0)) as input_tokens,
                    SUM(COALESCE(output_tokens, 0)) as output_tokens,
                    SUM(COALESCE(input_cost, 0.0)) as input_cost,
                    SUM(COALESCE(output_cost, 0.0)) as output_cost
                FROM sessions
                WHERE STRFTIME('%Y-%m', updated_at) >= ?
                GROUP BY STRFTIME('%Y-%m', updated_at)
                ORDER BY STRFTIME('%Y-%m', updated_at) DESC
                """,
                (cutoff,),
            ).fetchall()

            return [
                PeriodCost(
                    period=row["month"],
                    total_cost=(row["input_cost"] or 0.0)
                    + (row["output_cost"] or 0.0),
                    session_count=row["session_count"] or 0,
                    input_tokens=row["input_tokens"] or 0,
                    output_tokens=row["output_tokens"] or 0,
                )
                for row in rows
            ]
        finally:
            conn.close()

    def get_total_cost(self) -> float:
        """Get the total cumulative cost across all sessions.

        Returns:
            Total cost in USD.
        """
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT
                    SUM(COALESCE(input_cost, 0.0)) as input_cost,
                    SUM(COALESCE(output_cost, 0.0)) as output_cost
                FROM sessions
                """
            ).fetchone()

            return (row["input_cost"] or 0.0) + (row["output_cost"] or 0.0)
        finally:
            conn.close()

    def get_top_sessions_by_cost(
        self, limit: int = 10, project_id: Optional[str] = None
    ) -> list[SessionCost]:
        """Get the most expensive sessions.

        Args:
            limit: Maximum number of sessions to return (default 10).
            project_id: Optional filter to only sessions for a specific bot.

        Returns:
            List of SessionCost ordered by total cost descending.
        """
        conn = self._connect()
        try:
            query = """
                SELECT
                    id,
                    model,
                    COALESCE(input_tokens, 0) as input_tokens,
                    COALESCE(output_tokens, 0) as output_tokens,
                    COALESCE(input_cost, 0.0) as input_cost,
                    COALESCE(output_cost, 0.0) as output_cost
                FROM sessions
                WHERE (input_cost > 0 OR output_cost > 0)
            """
            params: tuple = ()

            if project_id:
                query += " AND project_id = ?"
                params = (project_id,)

            query += """
                ORDER BY (input_cost + output_cost) DESC
                LIMIT ?
            """
            params = params + (limit,)

            rows = conn.execute(query, params).fetchall()

            return [
                SessionCost(
                    session_id=row["id"],
                    input_cost=row["input_cost"],
                    output_cost=row["output_cost"],
                    total_cost=row["input_cost"] + row["output_cost"],
                    input_tokens=row["input_tokens"],
                    output_tokens=row["output_tokens"],
                    model=row["model"] or "unknown",
                )
                for row in rows
            ]
        finally:
            conn.close()

    def get_all_bots_cost(self) -> list[BotCost]:
        """Get cost breakdown for all bots/projects.

        Returns:
            List of BotCost ordered by total cost descending.
        """
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT
                    project_id,
                    COUNT(*) as session_count,
                    SUM(COALESCE(input_tokens, 0)) as input_tokens,
                    SUM(COALESCE(output_tokens, 0)) as output_tokens,
                    SUM(COALESCE(input_cost, 0.0)) as input_cost,
                    SUM(COALESCE(output_cost, 0.0)) as output_cost
                FROM sessions
                WHERE project_id IS NOT NULL
                GROUP BY project_id
                ORDER BY (input_cost + output_cost) DESC
                """
            ).fetchall()

            return [
                BotCost(
                    project_id=row["project_id"],
                    total_cost=(row["input_cost"] or 0.0)
                    + (row["output_cost"] or 0.0),
                    session_count=row["session_count"] or 0,
                    input_tokens=row["input_tokens"] or 0,
                    output_tokens=row["output_tokens"] or 0,
                )
                for row in rows
            ]
        finally:
            conn.close()
