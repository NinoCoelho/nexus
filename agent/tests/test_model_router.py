"""Tests for the model routing system.

Covers rule matching, priority ordering, fallback behavior, task detection,
time-based conditions, and cost-based conditions.
"""

from __future__ import annotations

from datetime import datetime, time
from pathlib import Path
from unittest.mock import Mock

import pytest

from nexus.routing import (
    CostTracker,
    MatchType,
    ModelRouter,
    RoutingRule,
    RuleCondition,
)


# ── Rule matching tests ──────────────────────────────────────────────────


def test_exact_match() -> None:
    """Test exact string matching (case-insensitive)."""
    condition = RuleCondition(
        task_patterns=[(MatchType.EXACT, "summarize this")]
    )

    assert condition.matches(user_message="summarize this", history_length=0)
    assert condition.matches(user_message="SUMMARIZE THIS", history_length=0)
    assert not condition.matches(user_message="summarize this document", history_length=0)
    assert not condition.matches(user_message="please summarize this", history_length=0)


def test_contains_match() -> None:
    """Test substring matching (case-insensitive)."""
    condition = RuleCondition(
        task_patterns=[(MatchType.CONTAINS, "summarize")]
    )

    assert condition.matches(user_message="summarize this", history_length=0)
    assert condition.matches(user_message="please summarize the document", history_length=0)
    assert condition.matches(user_message="SUMMARIZE", history_length=0)
    assert not condition.matches(user_message="summary", history_length=0)


def test_prefix_match() -> None:
    """Test prefix matching (case-insensitive)."""
    condition = RuleCondition(
        task_patterns=[(MatchType.PREFIX, "translate")]
    )

    assert condition.matches(user_message="translate this", history_length=0)
    assert condition.matches(user_message="TRANSLATE to French", history_length=0)
    assert not condition.matches(user_message="please translate", history_length=0)
    assert not condition.matches(user_message="translation", history_length=0)


def test_regex_match() -> None:
    """Test regular expression matching."""
    condition = RuleCondition(
        task_patterns=[(MatchType.REGEX, r"\bfunction\b")]
    )

    assert condition.matches(user_message="write a function", history_length=0)
    assert condition.matches(user_message="FUNCTION call", history_length=0)
    assert not condition.matches(user_message="functional programming", history_length=0)


def test_regex_invalid_pattern() -> None:
    """Test that invalid regex patterns don't crash, they just don't match."""
    condition = RuleCondition(
        task_patterns=[(MatchType.REGEX, "[invalid(regex")]
    )

    # Should not raise, should just not match
    assert not condition.matches(user_message="anything", history_length=0)


def test_multiple_task_patterns_any_match() -> None:
    """Test that any matching pattern triggers the rule."""
    condition = RuleCondition(
        task_patterns=[
            (MatchType.CONTAINS, "summarize"),
            (MatchType.CONTAINS, "list"),
            (MatchType.CONTAINS, "translate"),
        ]
    )

    assert condition.matches(user_message="summarize this", history_length=0)
    assert condition.matches(user_message="list the items", history_length=0)
    assert condition.matches(user_message="translate to French", history_length=0)
    assert not condition.matches(user_message="analyze the data", history_length=0)


def test_exclusion_patterns() -> None:
    """Test that exclusion patterns prevent matching."""
    condition = RuleCondition(
        task_patterns=[(MatchType.CONTAINS, "code")],
        exclude_patterns=[(MatchType.CONTAINS, "review")],
    )

    assert condition.matches(user_message="write code", history_length=0)
    assert not condition.matches(user_message="review the code", history_length=0)
    assert not condition.matches(user_message="code review", history_length=0)


# ── Time-based condition tests ───────────────────────────────────────────


def test_time_range_within_day() -> None:
    """Test time range matching within a single day."""
    condition = RuleCondition(
        time_range=(time(9, 0), time(17, 0))
    )

    # Within range
    assert condition.matches(
        user_message="test",
        current_time=datetime(2024, 1, 15, 12, 0),  # 12:00 PM
        history_length=0,
    )

    # At boundaries
    assert condition.matches(
        user_message="test",
        current_time=datetime(2024, 1, 15, 9, 0),  # Exactly 9:00 AM
        history_length=0,
    )
    assert condition.matches(
        user_message="test",
        current_time=datetime(2024, 1, 15, 17, 0),  # Exactly 5:00 PM
        history_length=0,
    )

    # Outside range
    assert not condition.matches(
        user_message="test",
        current_time=datetime(2024, 1, 15, 8, 59),  # Before 9:00 AM
        history_length=0,
    )
    assert not condition.matches(
        user_message="test",
        current_time=datetime(2024, 1, 15, 17, 1),  # After 5:00 PM
        history_length=0,
    )


def test_time_range_crossing_midnight() -> None:
    """Test time range that crosses midnight (e.g., 22:00 - 06:00)."""
    condition = RuleCondition(
        time_range=(time(22, 0), time(6, 0))
    )

    # Within range (late night)
    assert condition.matches(
        user_message="test",
        current_time=datetime(2024, 1, 15, 23, 30),  # 11:30 PM
        history_length=0,
    )

    # Within range (early morning)
    assert condition.matches(
        user_message="test",
        current_time=datetime(2024, 1, 15, 3, 0),  # 3:00 AM
        history_length=0,
    )

    # Outside range (daytime)
    assert not condition.matches(
        user_message="test",
        current_time=datetime(2024, 1, 15, 12, 0),  # Noon
        history_length=0,
    )


def test_days_of_week() -> None:
    """Test day-of-week filtering."""
    condition = RuleCondition(
        days_of_week=[0, 1, 2, 3, 4]  # Monday-Friday
    )

    # Monday (2024-01-15 was a Monday)
    assert condition.matches(
        user_message="test",
        current_time=datetime(2024, 1, 15, 12, 0),
        history_length=0,
    )

    # Friday
    assert condition.matches(
        user_message="test",
        current_time=datetime(2024, 1, 19, 12, 0),
        history_length=0,
    )

    # Saturday (should not match)
    assert not condition.matches(
        user_message="test",
        current_time=datetime(2024, 1, 20, 12, 0),
        history_length=0,
    )

    # Sunday (should not match)
    assert not condition.matches(
        user_message="test",
        current_time=datetime(2024, 1, 21, 12, 0),
        history_length=0,
    )


def test_combined_time_conditions() -> None:
    """Test combination of time range and day-of-week."""
    condition = RuleCondition(
        time_range=(time(9, 0), time(17, 0)),
        days_of_week=[0, 1, 2, 3, 4],  # Monday-Friday
    )

    # Monday, 12:00 PM - should match
    assert condition.matches(
        user_message="test",
        current_time=datetime(2024, 1, 15, 12, 0),
        history_length=0,
    )

    # Monday, 8:00 AM - wrong time
    assert not condition.matches(
        user_message="test",
        current_time=datetime(2024, 1, 15, 8, 0),
        history_length=0,
    )

    # Saturday, 12:00 PM - wrong day
    assert not condition.matches(
        user_message="test",
        current_time=datetime(2024, 1, 20, 12, 0),
        history_length=0,
    )


# ── Cost-based condition tests ───────────────────────────────────────────


def test_cost_threshold_under_limit(tmp_path: Path) -> None:
    """Test cost threshold when under the limit."""
    tracker = CostTracker(tmp_path / "costs.db")
    tracker.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=1000,
        output_tokens=500,
    )

    condition = RuleCondition(
        max_cost=10.0,  # Well above actual cost
        cost_window="day",
    )

    assert condition.matches(
        user_message="test",
        cost_tracker=tracker,
        history_length=0,
    )


def test_cost_threshold_over_limit(tmp_path: Path) -> None:
    """Test cost threshold when over the limit."""
    tracker = CostTracker(tmp_path / "costs.db")

    # Record expensive usage
    for _ in range(100):
        tracker.record_usage(
            session_id="s1",
            model="gpt-4o",
            input_tokens=10000,
            output_tokens=5000,
        )

    condition = RuleCondition(
        max_cost=0.10,  # Very low limit
        cost_window="day",
    )

    assert not condition.matches(
        user_message="test",
        cost_tracker=tracker,
        history_length=0,
    )


def test_cost_threshold_no_tracker_fails_closed() -> None:
    """Test that cost conditions fail closed when no tracker is available."""
    condition = RuleCondition(
        max_cost=10.0,
        cost_window="day",
    )

    # No tracker provided - should not match (fail closed)
    assert not condition.matches(
        user_message="test",
        cost_tracker=None,
        history_length=0,
    )


def test_cost_threshold_specific_model(tmp_path: Path) -> None:
    """Test cost threshold for a specific model."""
    tracker = CostTracker(tmp_path / "costs.db")

    # Record usage for two different models
    tracker.record_usage(
        session_id="s1",
        model="gpt-4o",
        input_tokens=10000,
        output_tokens=5000,
    )
    tracker.record_usage(
        session_id="s1",
        model="gpt-4o-mini",
        input_tokens=10000,
        output_tokens=5000,
    )

    # Condition checking only gpt-4o-mini (cheaper model)
    condition = RuleCondition(
        max_cost=0.05,  # Low limit
        cost_window="day",
        cost_model="gpt-4o-mini",
    )

    # Should match because gpt-4o-mini usage is under limit
    # (even though total usage would be over)
    assert condition.matches(
        user_message="test",
        cost_tracker=tracker,
        history_length=0,
    )


# ── History length conditions ────────────────────────────────────────────


def test_min_history_length() -> None:
    """Test minimum history length requirement."""
    condition = RuleCondition(min_history_length=5)

    assert not condition.matches(user_message="test", history_length=3)
    assert condition.matches(user_message="test", history_length=5)
    assert condition.matches(user_message="test", history_length=10)


def test_max_history_length() -> None:
    """Test maximum history length constraint."""
    condition = RuleCondition(max_history_length=10)

    assert condition.matches(user_message="test", history_length=5)
    assert condition.matches(user_message="test", history_length=10)
    assert not condition.matches(user_message="test", history_length=15)


def test_history_length_range() -> None:
    """Test both min and max history length."""
    condition = RuleCondition(
        min_history_length=5,
        max_history_length=20,
    )

    assert not condition.matches(user_message="test", history_length=3)
    assert condition.matches(user_message="test", history_length=10)
    assert not condition.matches(user_message="test", history_length=25)


# ── Attachment conditions ────────────────────────────────────────────────


def test_requires_attachments() -> None:
    """Test condition requiring attachments."""
    condition = RuleCondition(has_attachments=True)

    assert condition.matches(user_message="test", has_attachments=True, history_length=0)
    assert not condition.matches(user_message="test", has_attachments=False, history_length=0)


def test_forbids_attachments() -> None:
    """Test condition forbidding attachments."""
    condition = RuleCondition(has_attachments=False)

    assert condition.matches(user_message="test", has_attachments=False, history_length=0)
    assert not condition.matches(user_message="test", has_attachments=True, history_length=0)


# ── Router priority and fallback tests ───────────────────────────────────


def test_priority_ordering() -> None:
    """Test that rules are evaluated in priority order."""
    rules = [
        RoutingRule(
            name="low-priority",
            model="gpt-4o-mini",
            condition=RuleCondition(task_patterns=[(MatchType.CONTAINS, "test")]),
            priority=1,
        ),
        RoutingRule(
            name="high-priority",
            model="gpt-4o",
            condition=RuleCondition(task_patterns=[(MatchType.CONTAINS, "test")]),
            priority=10,
        ),
    ]

    router = ModelRouter(rules=rules, default_model="claude-sonnet-4")

    # Both rules match, but high-priority should win
    model = router.route(user_message="test message", history_length=0)
    assert model == "gpt-4o"


def test_fallback_when_no_rules_match() -> None:
    """Test fallback to default model when no rules match."""
    rules = [
        RoutingRule(
            name="specific",
            model="gpt-4o-mini",
            condition=RuleCondition(task_patterns=[(MatchType.EXACT, "summarize")]),
            priority=10,
        ),
    ]

    router = ModelRouter(rules=rules, default_model="claude-sonnet-4")

    # No rule matches
    model = router.route(user_message="analyze this", history_length=0)
    assert model == "claude-sonnet-4"


def test_disabled_rules_are_skipped() -> None:
    """Test that disabled rules are not evaluated."""
    rules = [
        RoutingRule(
            name="disabled",
            model="gpt-4o-mini",
            condition=RuleCondition(task_patterns=[(MatchType.CONTAINS, "test")]),
            priority=10,
            enabled=False,
        ),
    ]

    router = ModelRouter(rules=rules, default_model="claude-sonnet-4")

    # Rule matches but is disabled - should use default
    model = router.route(user_message="test message", history_length=0)
    assert model == "claude-sonnet-4"


# ── Built-in task detection tests ────────────────────────────────────────


def test_coding_patterns() -> None:
    """Test built-in coding task patterns."""
    condition = RuleCondition(task_patterns=ModelRouter.CODING_PATTERNS)

    assert condition.matches(user_message="write code for parsing JSON", history_length=0)
    assert condition.matches(user_message="implement a function", history_length=0)
    assert condition.matches(user_message="debug this error", history_length=0)
    assert condition.matches(user_message="refactor the class", history_length=0)
    assert not condition.matches(user_message="summarize the document", history_length=0)


def test_analysis_patterns() -> None:
    """Test built-in analysis task patterns."""
    condition = RuleCondition(task_patterns=ModelRouter.ANALYSIS_PATTERNS)

    assert condition.matches(user_message="analyze this data", history_length=0)
    assert condition.matches(user_message="explain how this works", history_length=0)
    assert condition.matches(user_message="what does this do", history_length=0)
    assert not condition.matches(user_message="summarize", history_length=0)


def test_simple_patterns() -> None:
    """Test built-in simple task patterns."""
    condition = RuleCondition(task_patterns=ModelRouter.SIMPLE_PATTERNS)

    assert condition.matches(user_message="summarize this", history_length=0)
    assert condition.matches(user_message="list the items", history_length=0)
    assert condition.matches(user_message="what is Python", history_length=0)
    assert condition.matches(user_message="translate to French", history_length=0)
    assert not condition.matches(user_message="analyze in depth", history_length=0)


# ── Router management methods ────────────────────────────────────────────


def test_add_rule() -> None:
    """Test adding a rule dynamically."""
    router = ModelRouter(rules=[], default_model="claude-sonnet-4")

    router.add_rule(
        RoutingRule(
            name="test",
            model="gpt-4o",
            condition=RuleCondition(task_patterns=[(MatchType.CONTAINS, "test")]),
            priority=10,
        )
    )

    model = router.route(user_message="test message", history_length=0)
    assert model == "gpt-4o"


def test_remove_rule() -> None:
    """Test removing a rule by name."""
    rules = [
        RoutingRule(
            name="test",
            model="gpt-4o",
            condition=RuleCondition(task_patterns=[(MatchType.CONTAINS, "test")]),
            priority=10,
        ),
    ]

    router = ModelRouter(rules=rules, default_model="claude-sonnet-4")

    # Rule should match initially
    model = router.route(user_message="test message", history_length=0)
    assert model == "gpt-4o"

    # Remove the rule
    removed = router.remove_rule("test")
    assert removed

    # Now should fall back to default
    model = router.route(user_message="test message", history_length=0)
    assert model == "claude-sonnet-4"

    # Removing non-existent rule returns False
    removed = router.remove_rule("nonexistent")
    assert not removed


def test_disable_rule() -> None:
    """Test disabling a rule without removing it."""
    rules = [
        RoutingRule(
            name="test",
            model="gpt-4o",
            condition=RuleCondition(task_patterns=[(MatchType.CONTAINS, "test")]),
            priority=10,
        ),
    ]

    router = ModelRouter(rules=rules, default_model="claude-sonnet-4")

    disabled = router.disable_rule("test")
    assert disabled

    # Should now use default
    model = router.route(user_message="test message", history_length=0)
    assert model == "claude-sonnet-4"


def test_get_rule() -> None:
    """Test retrieving a rule by name."""
    rule = RoutingRule(
        name="test",
        model="gpt-4o",
        condition=RuleCondition(task_patterns=[(MatchType.CONTAINS, "test")]),
        priority=10,
    )

    router = ModelRouter(rules=[rule], default_model="claude-sonnet-4")

    retrieved = router.get_rule("test")
    assert retrieved is not None
    assert retrieved.name == "test"
    assert retrieved.model == "gpt-4o"

    not_found = router.get_rule("nonexistent")
    assert not_found is None


# ── Factory method tests ─────────────────────────────────────────────────


def test_create_cost_optimized(tmp_path: Path) -> None:
    """Test the cost-optimized factory method."""
    router = ModelRouter.create_cost_optimized(
        cheap_model="gpt-4o-mini",
        expensive_model="gpt-4o",
        daily_budget=5.0,
        cost_db_path=tmp_path / "costs.db",
    )

    # Simple task should use cheap model
    model = router.route(user_message="summarize this", history_length=0)
    assert model == "gpt-4o-mini"

    # Coding task with low usage should use expensive model
    model = router.route(user_message="write a function", history_length=0)
    assert model == "gpt-4o"

    # After heavy usage, should switch to cheap model
    if router.cost_tracker:
        for _ in range(50):
            router.cost_tracker.record_usage(
                session_id="s1",
                model="gpt-4o",
                input_tokens=10000,
                output_tokens=5000,
            )

    model = router.route(user_message="write a function", history_length=0)
    assert model == "gpt-4o-mini"


def test_create_time_optimized() -> None:
    """Test the time-optimized factory method."""
    router = ModelRouter.create_time_optimized(
        fast_model="gpt-4o",
        quality_model="claude-opus-4",
        work_hours_start=time(9, 0),
        work_hours_end=time(17, 0),
    )

    # During work hours (Monday 12 PM)
    model = router.route(
        user_message="test",
        current_time=datetime(2024, 1, 15, 12, 0),  # Monday noon
        history_length=0,
    )
    assert model == "gpt-4o"

    # Off-hours (Monday 8 AM)
    model = router.route(
        user_message="test",
        current_time=datetime(2024, 1, 15, 8, 0),  # Before work hours
        history_length=0,
    )
    assert model == "claude-opus-4"

    # Weekend (Saturday noon)
    model = router.route(
        user_message="test",
        current_time=datetime(2024, 1, 20, 12, 0),  # Saturday
        history_length=0,
    )
    assert model == "claude-opus-4"


# ── Edge cases and error handling ────────────────────────────────────────


def test_empty_rules_list() -> None:
    """Test router with no rules always uses default."""
    router = ModelRouter(rules=[], default_model="claude-sonnet-4")

    model = router.route(user_message="anything", history_length=0)
    assert model == "claude-sonnet-4"


def test_all_conditions_must_match() -> None:
    """Test that all conditions in a rule must be satisfied."""
    condition = RuleCondition(
        task_patterns=[(MatchType.CONTAINS, "code")],
        min_history_length=5,
    )

    # Task matches but history too short
    assert not condition.matches(user_message="write code", history_length=3)

    # History long enough but task doesn't match
    assert not condition.matches(user_message="summarize", history_length=10)

    # Both conditions met
    assert condition.matches(user_message="write code", history_length=10)


def test_router_with_cost_tracker_integration(tmp_path: Path) -> None:
    """Test full integration of router with cost tracker."""
    tracker = CostTracker(tmp_path / "costs.db")

    rules = [
        RoutingRule(
            name="budget-conscious",
            model="gpt-4o-mini",
            condition=RuleCondition(
                max_cost=1.0,
                cost_window="day",
            ),
            priority=10,
        ),
    ]

    router = ModelRouter(
        rules=rules,
        default_model="gpt-4o",
        cost_tracker=tracker,
    )

    # Initially under budget - rule should match
    model = router.route(user_message="test", history_length=0)
    assert model == "gpt-4o-mini"

    # Record expensive usage to exceed budget
    for _ in range(100):
        tracker.record_usage(
            session_id="s1",
            model="gpt-4o",
            input_tokens=10000,
            output_tokens=5000,
        )

    # Now over budget - rule doesn't match, use default
    model = router.route(user_message="test", history_length=0)
    assert model == "gpt-4o"
