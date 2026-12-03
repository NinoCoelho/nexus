"""Cost tracking for model usage across sessions and time windows.

Tracks token usage and costs to enable cost-based routing decisions.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal, Optional

from ..usage_pricing import estimate_cost

CostWindow = Literal["hour", "day", "month", "session"]


@dataclass(frozen=True)
class CostEntry:
    """A single cost entry for a model."""

    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: Optional[float]
    timestamp: datetime
    session_id: str


class CostTracker:
    """Tracks and aggregates model usage costs over time.

    Maintains a SQLite database of token usage and costs, enabling
    queries like "how much have I spent on GPT-4 today?" or "which
    sessions consumed the most tokens this month?"

    Example:
        tracker = CostTracker(db_path)
        tracker.record_usage(
            session_id="s_123",
            model="gpt-4o",
            input_tokens=1000,
            output_tokens=500
        )
        daily_cost = tracker.get_cost(model="gpt-4o", window="day")
    """

    def __init__(self, db_path: Path | str) -> None:
        """Initialize the cost tracker.

        Args:
            db_path: Path to the SQLite database file. Will be created
                    if it doesn't exist.
        """
        self.db_path = Path(db_path)
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        """Create the cost tracking table if it doesn't exist."""
        with self._conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cost_entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    model TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    input_tokens INTEGER NOT NULL,
                    output_tokens INTEGER NOT NULL,
                    cost_usd REAL,
                    timestamp TEXT NOT NULL
                )
                """
            )
            # Indexes for common query patterns
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_model_timestamp "
                "ON cost_entries(model, timestamp)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_session_timestamp "
                "ON cost_entries(session_id, timestamp)"
            )
            conn.commit()

    def _conn(self) -> sqlite3.Connection:
        """Get a database connection."""
        return sqlite3.connect(str(self.db_path))

    def record_usage(
        self,
        *,
        session_id: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
    ) -> Optional[float]:
        """Record token usage for a model.

        Args:
            session_id: Session ID this usage belongs to
            model: Model identifier (e.g., "gpt-4o", "claude-sonnet-4")
            input_tokens: Number of input tokens consumed
            output_tokens: Number of output tokens generated

        Returns:
            The estimated cost in USD, or None if pricing unknown
        """
        cost, status = estimate_cost(
            model, input_tokens=input_tokens, output_tokens=output_tokens
        )

        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO cost_entries
                (model, session_id, input_tokens, output_tokens, cost_usd, timestamp)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    model,
                    session_id,
                    input_tokens,
                    output_tokens,
                    cost if status != "unknown" else None,
                    datetime.utcnow().isoformat(),
                ),
            )
            conn.commit()

        # "zero" means known pricing with nothing to charge — that is a real
        # $0.00, not unknown pricing. Only "unknown" yields None.
        return cost if status != "unknown" else None

    def get_cost(
        self,
        *,
        model: Optional[str] = None,
        session_id: Optional[str] = None,
        window: CostWindow = "day",
    ) -> Optional[float]:
        """Get the total cost for a model and/or session within a time window.

        Args:
            model: Optional model filter. If None, aggregates across all models.
            session_id: Optional session filter. If None, aggregates across all sessions.
            window: Time window to aggregate over: "hour", "day", "month", or "session".
                   "session" ignores the time window and sums all entries for the session.

        Returns:
            Total cost in USD, or None if no entries have known pricing.

        Example:
            # Cost for GPT-4o today
            cost = tracker.get_cost(model="gpt-4o", window="day")

            # Total cost for a specific session
            cost = tracker.get_cost(session_id="s_123", window="session")
        """
        conditions = []
        params: list[str | datetime] = []

        if model is not None:
            conditions.append("model = ?")
            params.append(model)

        if session_id is not None:
            conditions.append("session_id = ?")
            params.append(session_id)

        # Time window filter (except for "session" mode)
        if window != "session":
            cutoff = self._window_cutoff(window)
            conditions.append("timestamp >= ?")
            params.append(cutoff.isoformat())

        where_clause = " AND ".join(conditions) if conditions else "1=1"

        with self._conn() as conn:
            cursor = conn.execute(
                f"SELECT SUM(cost_usd) FROM cost_entries WHERE {where_clause}",
                params,
            )
            result = cursor.fetchone()[0]

        return result if result is not None else None

    def get_tokens(
        self,
        *,
        model: Optional[str] = None,
        session_id: Optional[str] = None,
        window: CostWindow = "day",
    ) -> tuple[int, int]:
        """Get total token counts (input, output) for a model/session/window.

        Args:
            model: Optional model filter
            session_id: Optional session filter
            window: Time window ("hour", "day", "month", "session")

        Returns:
            Tuple of (input_tokens, output_tokens)

        Example:
            in_tok, out_tok = tracker.get_tokens(model="gpt-4o", window="day")
        """
        conditions = []
        params: list[str | datetime] = []

        if model is not None:
            conditions.append("model = ?")
            params.append(model)

        if session_id is not None:
            conditions.append("session_id = ?")
            params.append(session_id)

        if window != "session":
            cutoff = self._window_cutoff(window)
            conditions.append("timestamp >= ?")
            params.append(cutoff.isoformat())

        where_clause = " AND ".join(conditions) if conditions else "1=1"

        with self._conn() as conn:
            cursor = conn.execute(
                f"""
                SELECT SUM(input_tokens), SUM(output_tokens)
                FROM cost_entries
                WHERE {where_clause}
                """,
                params,
            )
            result = cursor.fetchone()

        input_tokens = result[0] or 0
        output_tokens = result[1] or 0
        return input_tokens, output_tokens

    def get_session_cost(self, session_id: str) -> Optional[float]:
        """Get the total cost for a specific session.

        Args:
            session_id: The session ID to query

        Returns:
            Total cost in USD for all turns in this session, or None if
            no entries have known pricing.
        """
        return self.get_cost(session_id=session_id, window="session")

    def _window_cutoff(self, window: CostWindow) -> datetime:
        """Calculate the datetime cutoff for a given window.

        Args:
            window: The time window type

        Returns:
            The datetime to filter by (entries >= this time)
        """
        now = datetime.utcnow()

        if window == "hour":
            return now - timedelta(hours=1)
        elif window == "day":
            return now - timedelta(days=1)
        elif window == "month":
            return now - timedelta(days=30)
        else:  # "session" - no cutoff
            return datetime.min

    def get_top_models(
        self, *, window: CostWindow = "day", limit: int = 10
    ) -> list[tuple[str, float]]:
        """Get the most expensive models in a time window.

        Args:
            window: Time window to aggregate over
            limit: Maximum number of models to return

        Returns:
            List of (model, cost_usd) tuples, sorted by cost descending.
            Models with unknown pricing are excluded.

        Example:
            top = tracker.get_top_models(window="month", limit=5)
            for model, cost in top:
                print(f"{model}: ${cost:.4f}")
        """
        cutoff = self._window_cutoff(window)

        with self._conn() as conn:
            cursor = conn.execute(
                """
                SELECT model, SUM(cost_usd) as total_cost
                FROM cost_entries
                WHERE timestamp >= ? AND cost_usd IS NOT NULL
                GROUP BY model
                ORDER BY total_cost DESC
                LIMIT ?
                """,
                (cutoff.isoformat(), limit),
            )
            return [(row[0], row[1]) for row in cursor.fetchall()]

    def clear_old_entries(self, days: int = 90) -> int:
        """Remove entries older than the specified number of days.

        Args:
            days: Delete entries older than this many days

        Returns:
            Number of entries deleted
        """
        cutoff = datetime.utcnow() - timedelta(days=days)

        with self._conn() as conn:
            cursor = conn.execute(
                "DELETE FROM cost_entries WHERE timestamp < ?",
                (cutoff.isoformat(),),
            )
            conn.commit()
            return cursor.rowcount
