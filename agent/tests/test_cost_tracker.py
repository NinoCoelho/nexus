"""Tests for the routing cost tracking system.

Covers cost calculation, monthly/daily aggregation, session cost tracking,
and data retention.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from nexus.routing import CostTracker


# ── Basic cost tracking tests ────────────────────────────────────────────


def test_record_and_retrieve_usage(tmp_path: Path) -> None:
    """Test recording token usage and retrieving costs."""
    tracker = CostTracker(tmp_path / "costs.db")

    cost = tracker.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=1000,
        output_tokens=500,
    )

    # Should return a cost (gpt-4o has known pricing)
    assert cost is not None
    assert cost > 0

    # Retrieve the cost for this session
    session_cost = tracker.get_session_cost("s1")
    assert session_cost == cost


def test_record_unknown_model_pricing(tmp_path: Path) -> None:
    """Test recording usage for a model with unknown pricing."""
    tracker = CostTracker(tmp_path / "costs.db")

    cost = tracker.record_usage(
        session_id="s1",
        model="unknown-model-xyz",
        input_tokens=1000,
        output_tokens=500,
    )

    # Should return None for unknown pricing
    assert cost is None

    # But the entry should still be recorded
    tokens_in, tokens_out = tracker.get_tokens(session_id="s1", window="session")
    assert tokens_in == 1000
    assert tokens_out == 500


def test_multiple_sessions(tmp_path: Path) -> None:
    """Test tracking costs across multiple sessions."""
    tracker = CostTracker(tmp_path / "costs.db")

    # Record usage in different sessions
    cost1 = tracker.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=1000,
        output_tokens=500,
    )

    cost2 = tracker.record_usage(
        session_id="s2",
        model="gpt-4o",
        input_tokens=2000,
        output_tokens=1000,
    )

    # Individual session costs
    assert tracker.get_session_cost("s1") == cost1
    assert tracker.get_session_cost("s2") == cost2

    # Total cost across all sessions
    total = tracker.get_cost(model="gpt-4o", window="day")
    assert total is not None
    assert total == pytest.approx(cost1 + cost2)


def test_different_models(tmp_path: Path) -> None:
    """Test tracking costs for different models."""
    tracker = CostTracker(tmp_path / "costs.db")

    cost_gpt4 = tracker.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=1000,
        output_tokens=500,
    )

    cost_mini = tracker.record_usage(
        session_id="s1",
        model="gpt-4o-mini",
        input_tokens=1000,
        output_tokens=500,
    )

    # Retrieve costs for specific models
    gpt4_total = tracker.get_cost(model="gpt-4o", window="day")
    mini_total = tracker.get_cost(model="gpt-4o-mini", window="day")

    assert gpt4_total == cost_gpt4
    assert mini_total == cost_mini
    assert gpt4_total > mini_total  # GPT-4o is more expensive


# ── Time window aggregation tests ────────────────────────────────────────


def test_hour_window(tmp_path: Path) -> None:
    """Test cost aggregation over an hour window."""
    tracker = CostTracker(tmp_path / "costs.db")

    # Record recent usage
    cost_recent = tracker.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=1000,
        output_tokens=500,
    )

    # Retrieve within hour window
    hour_cost = tracker.get_cost(model="gpt-4o", window="hour")
    assert hour_cost == cost_recent


def test_day_window(tmp_path: Path) -> None:
    """Test cost aggregation over a day window."""
    tracker = CostTracker(tmp_path / "costs.db")

    cost1 = tracker.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=1000,
        output_tokens=500,
    )

    cost2 = tracker.record_usage(
        session_id="s2",
        model="gpt-4o",
        input_tokens=2000,
        output_tokens=1000,
    )

    day_cost = tracker.get_cost(model="gpt-4o", window="day")
    assert day_cost == pytest.approx(cost1 + cost2)


def test_month_window(tmp_path: Path) -> None:
    """Test cost aggregation over a month window."""
    tracker = CostTracker(tmp_path / "costs.db")

    # Record several entries
    total_cost = 0.0
    for i in range(10):
        cost = tracker.record_usage(
            session_id=f"s{i}",
            model="gpt-4o",
            input_tokens=1000,
            output_tokens=500,
        )
        if cost:
            total_cost += cost

    month_cost = tracker.get_cost(model="gpt-4o", window="month")
    assert month_cost == pytest.approx(total_cost)


def test_session_window_ignores_time(tmp_path: Path) -> None:
    """Test that session window includes all entries regardless of time."""
    tracker = CostTracker(tmp_path / "costs.db")

    cost1 = tracker.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=1000,
        output_tokens=500,
    )

    cost2 = tracker.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=2000,
        output_tokens=1000,
    )

    # Session window should include both entries
    session_cost = tracker.get_cost(session_id="s1", window="session")
    assert session_cost == pytest.approx(cost1 + cost2)


# ── Token counting tests ─────────────────────────────────────────────────


def test_get_tokens_single_entry(tmp_path: Path) -> None:
    """Test retrieving token counts for a single entry."""
    tracker = CostTracker(tmp_path / "costs.db")

    tracker.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=1234,
        output_tokens=5678,
    )

    tokens_in, tokens_out = tracker.get_tokens(session_id="s1", window="session")
    assert tokens_in == 1234
    assert tokens_out == 5678


def test_get_tokens_aggregation(tmp_path: Path) -> None:
    """Test token count aggregation across multiple entries."""
    tracker = CostTracker(tmp_path / "costs.db")

    tracker.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=1000,
        output_tokens=500,
    )

    tracker.record_usage(
        session_id="s2",
        model="gpt-4o",
        input_tokens=2000,
        output_tokens=1000,
    )

    tokens_in, tokens_out = tracker.get_tokens(model="gpt-4o", window="day")
    assert tokens_in == 3000
    assert tokens_out == 1500


def test_get_tokens_per_model(tmp_path: Path) -> None:
    """Test token counts filtered by model."""
    tracker = CostTracker(tmp_path / "costs.db")

    tracker.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=1000,
        output_tokens=500,
    )

    tracker.record_usage(
        session_id="s1",
        model="gpt-4o-mini",
        input_tokens=2000,
        output_tokens=1000,
    )

    # Get tokens for specific model
    tokens_in, tokens_out = tracker.get_tokens(model="gpt-4o", window="day")
    assert tokens_in == 1000
    assert tokens_out == 500


def test_get_tokens_empty(tmp_path: Path) -> None:
    """Test token retrieval when no entries exist."""
    tracker = CostTracker(tmp_path / "costs.db")

    tokens_in, tokens_out = tracker.get_tokens(model="gpt-4o", window="day")
    assert tokens_in == 0
    assert tokens_out == 0


# ── Cost aggregation edge cases ──────────────────────────────────────────


def test_get_cost_no_entries_returns_none(tmp_path: Path) -> None:
    """Test that get_cost returns None when no entries exist."""
    tracker = CostTracker(tmp_path / "costs.db")

    cost = tracker.get_cost(model="gpt-4o", window="day")
    assert cost is None


def test_get_cost_all_unknown_pricing_returns_none(tmp_path: Path) -> None:
    """Test that get_cost returns None when all entries have unknown pricing."""
    tracker = CostTracker(tmp_path / "costs.db")

    tracker.record_usage(
        session_id="s1",
        model="unknown-model",
        input_tokens=1000,
        output_tokens=500,
    )

    cost = tracker.get_cost(model="unknown-model", window="day")
    assert cost is None


def test_get_cost_mixed_pricing(tmp_path: Path) -> None:
    """Test cost aggregation with mixed known/unknown pricing."""
    tracker = CostTracker(tmp_path / "costs.db")

    cost1 = tracker.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=1000,
        output_tokens=500,
    )

    tracker.record_usage(
        session_id="s2",
        model="unknown-model",
        input_tokens=1000,
        output_tokens=500,
    )

    # Should only sum entries with known pricing
    total = tracker.get_cost(window="day")
    assert total == cost1


def test_get_cost_across_all_models(tmp_path: Path) -> None:
    """Test cost aggregation across all models when no model filter."""
    tracker = CostTracker(tmp_path / "costs.db")

    cost1 = tracker.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=1000,
        output_tokens=500,
    )

    cost2 = tracker.record_usage(
        session_id="s2",
        model="claude-sonnet-4-20250514",
        input_tokens=1000,
        output_tokens=500,
    )

    # Get total cost across all models
    total = tracker.get_cost(window="day")
    assert total is not None
    assert total == pytest.approx(cost1 + cost2)


# ── Top models ranking ───────────────────────────────────────────────────


def test_get_top_models(tmp_path: Path) -> None:
    """Test retrieving most expensive models."""
    tracker = CostTracker(tmp_path / "costs.db")

    # Record different amounts for different models
    for _ in range(5):
        tracker.record_usage(
            session_id="s1",
            model="gpt-4o",
            input_tokens=10000,
            output_tokens=5000,
        )

    for _ in range(2):
        tracker.record_usage(
            session_id="s2",
            model="gpt-4o-mini",
            input_tokens=10000,
            output_tokens=5000,
        )

    top = tracker.get_top_models(window="day", limit=10)

    # Should have 2 models
    assert len(top) == 2

    # GPT-4o should be most expensive (more usage + higher price)
    assert top[0][0] == "gpt-4o"
    assert top[1][0] == "gpt-4o-mini"

    # Costs should be sorted descending
    assert top[0][1] > top[1][1]


def test_get_top_models_respects_limit(tmp_path: Path) -> None:
    """Test that get_top_models respects the limit parameter."""
    tracker = CostTracker(tmp_path / "costs.db")

    # Record usage for multiple models
    models = ["gpt-4o", "gpt-4o-mini", "claude-sonnet-4-20250514", "claude-3-5-haiku-20241022"]
    for model in models:
        tracker.record_usage(
            session_id="s1",
            model=model,
            input_tokens=1000,
            output_tokens=500,
        )

    top = tracker.get_top_models(window="day", limit=2)
    assert len(top) <= 2


def test_get_top_models_excludes_unknown_pricing(tmp_path: Path) -> None:
    """Test that models with unknown pricing are excluded from top models."""
    tracker = CostTracker(tmp_path / "costs.db")

    tracker.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=1000,
        output_tokens=500,
    )

    tracker.record_usage(
        session_id="s2",
        model="unknown-model",
        input_tokens=10000,
        output_tokens=5000,
    )

    top = tracker.get_top_models(window="day", limit=10)

    # Should only include gpt-4o (unknown-model has no pricing)
    assert len(top) == 1
    assert top[0][0] == "gpt-4o"


def test_get_top_models_empty(tmp_path: Path) -> None:
    """Test get_top_models with no entries."""
    tracker = CostTracker(tmp_path / "costs.db")

    top = tracker.get_top_models(window="day", limit=10)
    assert top == []


# ── Data retention and cleanup ───────────────────────────────────────────


def test_clear_old_entries(tmp_path: Path) -> None:
    """Test clearing entries older than a specified number of days."""
    tracker = CostTracker(tmp_path / "costs.db")

    # Record some entries
    for i in range(5):
        tracker.record_usage(
            session_id=f"s{i}",
            model="gpt-4o",
            input_tokens=1000,
            output_tokens=500,
        )

    # Manually insert an old entry by manipulating the timestamp
    cutoff = datetime.utcnow() - timedelta(days=100)
    with tracker._conn() as conn:
        conn.execute(
            """
            INSERT INTO cost_entries
            (model, session_id, input_tokens, output_tokens, cost_usd, timestamp)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("gpt-4o", "old_session", 1000, 500, 0.01, cutoff.isoformat()),
        )
        conn.commit()

    # Clear entries older than 90 days
    deleted = tracker.clear_old_entries(days=90)
    assert deleted == 1

    # Recent entries should still be there
    cost = tracker.get_cost(model="gpt-4o", window="day")
    assert cost is not None


def test_clear_old_entries_keeps_recent(tmp_path: Path) -> None:
    """Test that clearing old entries preserves recent ones."""
    tracker = CostTracker(tmp_path / "costs.db")

    # Record recent entries
    for i in range(3):
        tracker.record_usage(
            session_id=f"s{i}",
            model="gpt-4o",
            input_tokens=1000,
            output_tokens=500,
        )

    # Clear entries older than 90 days (should delete nothing)
    deleted = tracker.clear_old_entries(days=90)
    assert deleted == 0

    # All entries should still be there
    cost = tracker.get_cost(model="gpt-4o", window="day")
    assert cost is not None


# ── Database persistence and schema ──────────────────────────────────────


def test_database_persistence(tmp_path: Path) -> None:
    """Test that data persists across tracker instances."""
    db_path = tmp_path / "costs.db"

    # Create tracker and record usage
    tracker1 = CostTracker(db_path)
    cost = tracker1.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=1000,
        output_tokens=500,
    )

    # Create a new tracker instance
    tracker2 = CostTracker(db_path)
    retrieved_cost = tracker2.get_session_cost("s1")

    assert retrieved_cost == cost


def test_schema_creation_idempotent(tmp_path: Path) -> None:
    """Test that schema creation is idempotent."""
    db_path = tmp_path / "costs.db"

    # Create multiple tracker instances
    tracker1 = CostTracker(db_path)
    tracker2 = CostTracker(db_path)
    tracker3 = CostTracker(db_path)

    # Should not raise any errors
    tracker3.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=1000,
        output_tokens=500,
    )


# ── Cost calculation accuracy ────────────────────────────────────────────


def test_cost_calculation_matches_pricing_table(tmp_path: Path) -> None:
    """Test that calculated costs match the pricing table."""
    from nexus.usage_pricing import estimate_cost

    tracker = CostTracker(tmp_path / "costs.db")

    input_tokens = 1000000  # 1M tokens
    output_tokens = 1000000  # 1M tokens

    # Record usage
    recorded_cost = tracker.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )

    # Calculate expected cost directly
    expected_cost, _ = estimate_cost(
        "gpt-4o",
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )

    assert recorded_cost == expected_cost


def test_zero_tokens_records_zero_cost(tmp_path: Path) -> None:
    """Test that zero token usage results in zero cost."""
    tracker = CostTracker(tmp_path / "costs.db")

    cost = tracker.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=0,
        output_tokens=0,
    )

    # Zero tokens should result in zero cost
    assert cost == 0.0


# ── Integration tests ────────────────────────────────────────────────────


def test_full_workflow(tmp_path: Path) -> None:
    """Test a complete workflow of recording and querying costs."""
    tracker = CostTracker(tmp_path / "costs.db")

    # Simulate a day of usage across multiple sessions and models
    sessions = ["s1", "s2", "s3"]
    models = ["gpt-4o", "gpt-4o-mini", "claude-sonnet-4-20250514"]

    total_cost = 0.0
    for session in sessions:
        for model in models:
            cost = tracker.record_usage(
                session_id=session,
                model=model,
                input_tokens=1000,
                output_tokens=500,
            )
            if cost:
                total_cost += cost

    # Verify total cost
    day_cost = tracker.get_cost(window="day")
    assert day_cost == pytest.approx(total_cost)

    # Verify per-model costs
    for model in models:
        model_cost = tracker.get_cost(model=model, window="day")
        assert model_cost is not None
        assert model_cost > 0

    # Verify per-session costs
    for session in sessions:
        session_cost = tracker.get_session_cost(session)
        assert session_cost is not None
        assert session_cost > 0

    # Verify top models
    top = tracker.get_top_models(window="day", limit=3)
    assert len(top) == 3
    # Should be sorted by cost descending
    assert top[0][1] >= top[1][1] >= top[2][1]
