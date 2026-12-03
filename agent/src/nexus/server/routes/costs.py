"""Cost tracking routes - view session and bot costs.

These routes expose the ``CostTracker`` functionality via REST endpoints
for dashboards and analytics.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException

from ...cost_tracker import CostTracker
from ..deps import get_sessions
from ..session_store import SessionStore

log = logging.getLogger(__name__)

router = APIRouter()


@router.get("/costs/session/{session_id}")
async def get_session_cost(
    session_id: str,
    store: SessionStore = Depends(get_sessions),
):
    """Get detailed cost breakdown for a single session.

    Returns:
        {
            "session_id": str,
            "input_cost": float,
            "output_cost": float,
            "total_cost": float,
            "input_tokens": int,
            "output_tokens": int,
            "model": str
        }
    """
    tracker = CostTracker(store._db_path)
    cost = tracker.get_session_cost(session_id)

    if cost is None:
        raise HTTPException(status_code=404, detail="Session not found")

    return {
        "session_id": cost.session_id,
        "input_cost": cost.input_cost,
        "output_cost": cost.output_cost,
        "total_cost": cost.total_cost,
        "input_tokens": cost.input_tokens,
        "output_tokens": cost.output_tokens,
        "model": cost.model,
    }


@router.get("/costs/bot/{project_id}")
async def get_bot_cost(
    project_id: str,
    store: SessionStore = Depends(get_sessions),
):
    """Get aggregated cost for all sessions belonging to a bot/project.

    Returns:
        {
            "project_id": str,
            "total_cost": float,
            "session_count": int,
            "input_tokens": int,
            "output_tokens": int
        }
    """
    tracker = CostTracker(store._db_path)
    cost = tracker.get_bot_cost(project_id)

    return {
        "project_id": cost.project_id,
        "total_cost": cost.total_cost,
        "session_count": cost.session_count,
        "input_tokens": cost.input_tokens,
        "output_tokens": cost.output_tokens,
    }


@router.get("/costs/bots")
async def get_all_bots_cost(
    store: SessionStore = Depends(get_sessions),
):
    """Get cost breakdown for all bots/projects.

    Returns:
        {
            "bots": [
                {
                    "project_id": str,
                    "total_cost": float,
                    "session_count": int,
                    "input_tokens": int,
                    "output_tokens": int
                },
                ...
            ]
        }
    """
    tracker = CostTracker(store._db_path)
    bots = tracker.get_all_bots_cost()

    return {
        "bots": [
            {
                "project_id": b.project_id,
                "total_cost": b.total_cost,
                "session_count": b.session_count,
                "input_tokens": b.input_tokens,
                "output_tokens": b.output_tokens,
            }
            for b in bots
        ]
    }


@router.get("/costs/daily")
async def get_daily_cost(
    days: int = 30,
    store: SessionStore = Depends(get_sessions),
):
    """Get daily cost breakdown for the last N days.

    Args:
        days: Number of days to include (default 30).

    Returns:
        {
            "periods": [
                {
                    "period": "YYYY-MM-DD",
                    "total_cost": float,
                    "session_count": int,
                    "input_tokens": int,
                    "output_tokens": int
                },
                ...
            ]
        }
    """
    if days < 1 or days > 365:
        raise HTTPException(
            status_code=400, detail="days must be between 1 and 365"
        )

    tracker = CostTracker(store._db_path)
    periods = tracker.get_daily_cost(days)

    return {
        "periods": [
            {
                "period": p.period,
                "total_cost": p.total_cost,
                "session_count": p.session_count,
                "input_tokens": p.input_tokens,
                "output_tokens": p.output_tokens,
            }
            for p in periods
        ]
    }


@router.get("/costs/monthly")
async def get_monthly_cost(
    months: int = 12,
    store: SessionStore = Depends(get_sessions),
):
    """Get monthly cost breakdown for the last N months.

    Args:
        months: Number of months to include (default 12).

    Returns:
        {
            "periods": [
                {
                    "period": "YYYY-MM",
                    "total_cost": float,
                    "session_count": int,
                    "input_tokens": int,
                    "output_tokens": int
                },
                ...
            ]
        }
    """
    if months < 1 or months > 24:
        raise HTTPException(
            status_code=400, detail="months must be between 1 and 24"
        )

    tracker = CostTracker(store._db_path)
    periods = tracker.get_monthly_cost(months)

    return {
        "periods": [
            {
                "period": p.period,
                "total_cost": p.total_cost,
                "session_count": p.session_count,
                "input_tokens": p.input_tokens,
                "output_tokens": p.output_tokens,
            }
            for p in periods
        ]
    }


@router.get("/costs/total")
async def get_total_cost(
    store: SessionStore = Depends(get_sessions),
):
    """Get the total cumulative cost across all sessions.

    Returns:
        {
            "total_cost": float
        }
    """
    tracker = CostTracker(store._db_path)
    total = tracker.get_total_cost()

    return {"total_cost": total}


@router.get("/costs/top-sessions")
async def get_top_sessions(
    limit: int = 10,
    project_id: str | None = None,
    store: SessionStore = Depends(get_sessions),
):
    """Get the most expensive sessions.

    Args:
        limit: Maximum number of sessions to return (default 10).
        project_id: Optional filter to only sessions for a specific bot.

    Returns:
        {
            "sessions": [
                {
                    "session_id": str,
                    "input_cost": float,
                    "output_cost": float,
                    "total_cost": float,
                    "input_tokens": int,
                    "output_tokens": int,
                    "model": str
                },
                ...
            ]
        }
    """
    if limit < 1 or limit > 100:
        raise HTTPException(status_code=400, detail="limit must be between 1 and 100")

    tracker = CostTracker(store._db_path)
    sessions = tracker.get_top_sessions_by_cost(limit=limit, project_id=project_id)

    return {
        "sessions": [
            {
                "session_id": s.session_id,
                "input_cost": s.input_cost,
                "output_cost": s.output_cost,
                "total_cost": s.total_cost,
                "input_tokens": s.input_tokens,
                "output_tokens": s.output_tokens,
                "model": s.model,
            }
            for s in sessions
        ]
    }
