"""Model router for intelligent model selection based on rules.

The router evaluates user-defined rules against turn context to select
the most appropriate model for each request. Rules match on message
content, session properties, and other contextual signals.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, time
from enum import Enum
from pathlib import Path
from typing import Any, Optional

from ..config_file import load_cached as load_config
from .cost_tracker import CostTracker, CostWindow

log = logging.getLogger(__name__)


class MatchType(str, Enum):
    """How to match a text pattern against user input."""

    EXACT = "exact"  # Exact string match (case-insensitive)
    CONTAINS = "contains"  # Substring match (case-insensitive)
    REGEX = "regex"  # Regular expression match
    PREFIX = "prefix"  # Input starts with pattern
    SUFFIX = "suffix"  # Input ends with pattern


@dataclass
class RoutingContext:
    """Context information for routing decisions.

    This is built from the incoming turn request and contains all signals
    the router can use to select a model.

    Attributes:
        message: The user's message text
        session_id: Session ID for this turn
        project_id: Optional project/bot ID
        has_attachments: Whether the message includes attachments
        attachment_types: Types of attachments if any (e.g., ["image", "audio"])
        message_length: Character length of the message
        history_length: Number of messages in the conversation history
        surface: Where the message came from (e.g., "web", "chrome")
        metadata: Additional metadata for custom matching
    """

    message: str
    session_id: str
    project_id: Optional[str] = None
    has_attachments: bool = False
    attachment_types: list[str] = field(default_factory=list)
    message_length: int = 0
    history_length: int = 0
    surface: str = "web"
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Calculate derived fields."""
        if self.message_length == 0 and self.message:
            self.message_length = len(self.message)

    def get_field(self, field_name: str) -> Any:
        """Get a context field by name.

        Args:
            field_name: Name of the field to retrieve

        Returns:
            The field value, or None if not found
        """
        # Try direct attribute access
        if hasattr(self, field_name):
            return getattr(self, field_name)

        # Try metadata
        return self.metadata.get(field_name)


@dataclass
class RuleCondition:
    """A condition that must be satisfied for a routing rule to apply.

    Conditions can be combined within a rule (all must match for the rule
    to trigger).
    """

    # Time-based conditions
    time_range: Optional[tuple[time, time]] = None  # (start_time, end_time) in UTC
    days_of_week: Optional[list[int]] = None  # 0=Monday, 6=Sunday

    # Cost-based conditions
    max_cost: Optional[float] = None  # Max cost threshold in USD (spend must be at or below this)
    min_cost: Optional[float] = None  # Min cost threshold in USD (spend must be at or above this)
    cost_window: CostWindow = "day"  # Time window for cost aggregation
    cost_model: Optional[str] = None  # Model to check cost for (None = any model)

    # Task-based conditions
    task_patterns: Optional[list[tuple[MatchType, str]]] = None  # Task detection patterns
    exclude_patterns: Optional[list[tuple[MatchType, str]]] = None  # Anti-patterns

    # Context-based conditions
    min_history_length: Optional[int] = None  # Minimum conversation length (messages)
    max_history_length: Optional[int] = None  # Maximum conversation length
    has_attachments: Optional[bool] = None  # Requires or forbids attachments

    def matches(
        self,
        *,
        user_message: str,
        current_time: Optional[datetime] = None,
        cost_tracker: Optional[CostTracker] = None,
        history_length: int = 0,
        has_attachments: bool = False,
    ) -> bool:
        """Check if this condition matches the current context.

        Args:
            user_message: The user's message text
            current_time: Current datetime (defaults to now in UTC)
            cost_tracker: Cost tracker instance for cost-based conditions
            history_length: Number of messages in conversation history
            has_attachments: Whether the message has attachments

        Returns:
            True if all condition criteria are satisfied
        """
        if current_time is None:
            current_time = datetime.utcnow()

        # Time-based checks
        if self.time_range is not None:
            start_time, end_time = self.time_range
            current_time_only = current_time.time()

            # Handle time ranges that cross midnight
            if start_time <= end_time:
                if not (start_time <= current_time_only <= end_time):
                    return False
            else:  # Crosses midnight (e.g., 22:00 - 06:00)
                if not (current_time_only >= start_time or current_time_only <= end_time):
                    return False

        if self.days_of_week is not None:
            weekday = current_time.weekday()  # 0=Monday, 6=Sunday
            if weekday not in self.days_of_week:
                return False

        # Cost-based checks (either bound requires a tracker; fail closed
        # without one — an absent tracker must never read as "infinite budget")
        if self.max_cost is not None or self.min_cost is not None:
            if cost_tracker is None:
                # No tracker available - fail closed (don't match)
                return False

            current_cost = cost_tracker.get_cost(
                model=self.cost_model,
                window=self.cost_window,
            )

            # If we have no cost data yet, treat as 0 cost
            if current_cost is None:
                current_cost = 0.0

            if self.max_cost is not None and current_cost > self.max_cost:
                return False
            if self.min_cost is not None and current_cost < self.min_cost:
                return False

        # Task pattern matching
        if self.task_patterns:
            matched = False
            for match_type, pattern in self.task_patterns:
                if self._pattern_matches(user_message, pattern, match_type):
                    matched = True
                    break
            if not matched:
                return False

        # Exclusion patterns
        if self.exclude_patterns:
            for match_type, pattern in self.exclude_patterns:
                if self._pattern_matches(user_message, pattern, match_type):
                    return False

        # History length checks
        if self.min_history_length is not None:
            if history_length < self.min_history_length:
                return False

        if self.max_history_length is not None:
            if history_length > self.max_history_length:
                return False

        # Attachment requirement
        if self.has_attachments is not None:
            if has_attachments != self.has_attachments:
                return False

        return True

    @staticmethod
    def _pattern_matches(text: str, pattern: str, match_type: MatchType) -> bool:
        """Check if a pattern matches the given text.

        Args:
            text: The text to match against
            pattern: The pattern to match
            match_type: How to perform the match

        Returns:
            True if the pattern matches according to match_type
        """
        text_lower = text.lower()
        pattern_lower = pattern.lower()

        if match_type == MatchType.EXACT:
            return text_lower == pattern_lower
        elif match_type == MatchType.CONTAINS:
            return pattern_lower in text_lower
        elif match_type == MatchType.PREFIX:
            return text_lower.startswith(pattern_lower)
        elif match_type == MatchType.REGEX:
            try:
                return bool(re.search(pattern, text, re.IGNORECASE))
            except re.error:
                # Invalid regex - fail to match
                return False
        return False


@dataclass
class RoutingRule:
    """A routing rule that selects a model when conditions are met.

    Rules are evaluated in priority order. The first rule whose conditions
    all match determines the selected model.
    """

    name: str  # Human-readable rule name
    model: str  # Model ID to use when this rule matches
    condition: RuleCondition
    priority: int = 0  # Higher priority rules are evaluated first
    enabled: bool = True


class ModelRouter:
    """Routes model selection based on configurable rules.

    The router evaluates rules in priority order and returns the first
    matching model. If no rules match, it falls back to a default model.

    Example:
        router = ModelRouter(
            rules=[
                RoutingRule(
                    name="cheap-simple-tasks",
                    model="gpt-4o-mini",
                    condition=RuleCondition(
                        task_patterns=[(MatchType.CONTAINS, "summarize")],
                        max_cost=5.0,
                        cost_window="day"
                    ),
                    priority=10
                ),
                RoutingRule(
                    name="off-hours-fast",
                    model="claude-sonnet-4",
                    condition=RuleCondition(
                        time_range=(time(22, 0), time(6, 0))
                    ),
                    priority=5
                )
            ],
            default_model="gpt-4o",
            cost_tracker=tracker
        )

        model = router.route(
            user_message="Summarize this document",
            history_length=5
        )
    """

    # Built-in task patterns for common use cases
    CODING_PATTERNS = [
        (MatchType.CONTAINS, "write code"),
        (MatchType.CONTAINS, "implement"),
        (MatchType.CONTAINS, "debug"),
        (MatchType.CONTAINS, "refactor"),
        (MatchType.REGEX, r"\bfunction\b"),
        (MatchType.REGEX, r"\bclass\b"),
        (MatchType.CONTAINS, "fix the bug"),
    ]

    ANALYSIS_PATTERNS = [
        (MatchType.CONTAINS, "analyze"),
        (MatchType.CONTAINS, "explain"),
        (MatchType.CONTAINS, "what does"),
        (MatchType.CONTAINS, "how does"),
        (MatchType.CONTAINS, "why does"),
    ]

    CREATIVE_PATTERNS = [
        (MatchType.CONTAINS, "write a story"),
        (MatchType.CONTAINS, "creative"),
        (MatchType.CONTAINS, "brainstorm"),
        (MatchType.CONTAINS, "generate ideas"),
    ]

    SIMPLE_PATTERNS = [
        (MatchType.CONTAINS, "summarize"),
        (MatchType.CONTAINS, "list"),
        (MatchType.CONTAINS, "what is"),
        (MatchType.PREFIX, "translate"),
        (MatchType.REGEX, r"^(yes|no|ok|thanks|thank you)\.?$"),
    ]

    def __init__(
        self,
        *,
        rules: list[RoutingRule],
        default_model: str,
        cost_tracker: Optional[CostTracker] = None,
        cost_db_path: Optional[Path | str] = None,
    ) -> None:
        """Initialize the model router.

        Args:
            rules: List of routing rules to evaluate
            default_model: Fallback model when no rules match
            cost_tracker: Optional cost tracker instance
            cost_db_path: Optional path to cost database (creates tracker if not provided)
        """
        self.rules = sorted(
            [r for r in rules if r.enabled],
            key=lambda r: r.priority,
            reverse=True,  # Higher priority first
        )
        self.default_model = default_model

        # Initialize cost tracker if path provided but no tracker
        if cost_tracker is None and cost_db_path is not None:
            cost_tracker = CostTracker(cost_db_path)

        self.cost_tracker = cost_tracker

    def route(
        self,
        *,
        user_message: str,
        history_length: int = 0,
        has_attachments: bool = False,
        current_time: Optional[datetime] = None,
    ) -> str:
        """Select a model based on the routing rules.

        Args:
            user_message: The user's message text
            history_length: Number of messages in the conversation
            has_attachments: Whether the message has attachments
            current_time: Current datetime (defaults to now in UTC)

        Returns:
            The selected model ID

        Example:
            model = router.route(
                user_message="Write a Python function to parse JSON",
                history_length=3
            )
        """
        if current_time is None:
            current_time = datetime.utcnow()

        # Evaluate rules in priority order
        for rule in self.rules:
            if rule.condition.matches(
                user_message=user_message,
                current_time=current_time,
                cost_tracker=self.cost_tracker,
                history_length=history_length,
                has_attachments=has_attachments,
            ):
                return rule.model

        # No rules matched - use default
        return self.default_model

    def select_model(
        self, context: RoutingContext, default_model: str = ""
    ) -> tuple[str, Optional[str]]:
        """Select a model for the given context using config-based rules.

        This method works with the routing rules defined in config.toml
        and evaluates them against the provided routing context.

        Args:
            context: Turn context information
            default_model: Default model to use if routing disabled or no rules match

        Returns:
            Tuple of (model_id, matched_rule_name or None)
            The model_id will be default_model if routing is disabled

        Example:
            context = RoutingContext(
                message="Explain this code",
                session_id="s_123",
                has_attachments=False,
                history_length=5
            )
            model, rule = router.select_model(context, "gpt-4o")
        """
        cfg = load_config()

        # Manual mode: always use the default model
        if cfg.routing.mode == "manual":
            log.debug("Routing mode is 'manual', using default model")
            return default_model, None

        # Full auto (rules_first off): the rule table is ignored entirely.
        # The capability-based engine lives in routing/auto.py and needs
        # the provider registry, which this method doesn't hold — the
        # caller (routing.pipeline.select_turn_model) drives it.
        if cfg.routing.mode == "auto" and not cfg.routing.auto.rules_first:
            return default_model, None

        # Get and sort rules from config
        sorted_rules = sorted(
            cfg.routing.rules, key=lambda r: r.priority, reverse=True
        )

        # Evaluate rules in priority order
        for rule in sorted_rules:
            if self._config_rule_matches(rule, context):
                log.info(
                    f"Routing rule '{rule.name}' matched for session {context.session_id}, "
                    f"selecting model: {rule.model}"
                )
                return rule.model, rule.name

        # No rules matched, use fallback
        fallback_model = cfg.routing.fallback.model or default_model
        log.debug(
            f"No routing rules matched for session {context.session_id}, "
            f"using fallback: {fallback_model}"
        )
        return fallback_model, None

    def _config_rule_matches(self, rule: Any, context: RoutingContext) -> bool:
        """Check if a config-based routing rule matches the given context.

        Args:
            rule: RoutingRule from config
            context: Turn context

        Returns:
            True if all conditions in the rule match
        """
        if not rule.match:
            # Empty match dict matches everything
            return True

        # All conditions must match for the rule to match
        for field_name, expected_value in rule.match.items():
            context_value = context.get_field(field_name)

            # Handle boolean fields
            if isinstance(expected_value, bool):
                if bool(context_value) != expected_value:
                    return False
                continue

            # Handle list membership (e.g., attachment_types contains "image")
            if isinstance(context_value, list) and not isinstance(expected_value, list):
                if expected_value not in context_value:
                    return False
                continue

            # Handle numeric comparisons
            if isinstance(expected_value, str) and any(
                op in expected_value for op in ["<", ">", "<=", ">=", "==", "!="]
            ):
                if not self._eval_comparison(context_value, expected_value):
                    return False
                continue

            # Handle string matching
            if not self._string_matches(context_value, expected_value):
                return False

        return True

    def _string_matches(self, actual: Any, expected: Any) -> bool:
        """Check if actual matches expected using pattern matching.

        Args:
            actual: Actual value from context
            expected: Expected value or pattern

        Returns:
            True if matches
        """
        if actual is None:
            return False

        actual_str = str(actual)
        expected_str = str(expected)

        # Infer match type from pattern
        match_type = self._infer_match_type(expected_str)

        try:
            if match_type == MatchType.EXACT:
                return actual_str.lower() == expected_str.lower()
            elif match_type == MatchType.CONTAINS:
                # Remove wildcards for contains check
                pattern = expected_str.strip("*")
                return pattern.lower() in actual_str.lower()
            elif match_type == MatchType.PREFIX:
                # Remove trailing wildcard
                pattern = expected_str.rstrip("*")
                return actual_str.lower().startswith(pattern.lower())
            elif match_type == MatchType.SUFFIX:
                # Remove leading wildcard
                pattern = expected_str.lstrip("*")
                return actual_str.lower().endswith(pattern.lower())
            elif match_type == MatchType.REGEX:
                return bool(re.search(expected_str, actual_str, re.IGNORECASE))
            else:
                return actual_str.lower() == expected_str.lower()
        except Exception as exc:
            log.debug(f"String match failed: {exc}")
            return False

    def _infer_match_type(self, pattern: str) -> MatchType:
        """Infer the match type from the pattern format.

        Args:
            pattern: The pattern string

        Returns:
            Inferred match type
        """
        # Check for regex patterns (contains special regex chars)
        if any(char in pattern for char in ["^", "$", ".*", ".+", "[", "]", "(", ")"]):
            return MatchType.REGEX

        # Check for wildcard patterns
        if pattern.startswith("*") and pattern.endswith("*"):
            return MatchType.CONTAINS
        elif pattern.endswith("*"):
            return MatchType.PREFIX
        elif pattern.startswith("*"):
            return MatchType.SUFFIX

        return MatchType.EXACT

    def _eval_comparison(self, actual: Any, comparison: str) -> bool:
        """Evaluate a numeric comparison expression.

        Args:
            actual: Actual value from context
            comparison: Comparison string like "< 100" or ">= 50"

        Returns:
            True if the comparison holds
        """
        try:
            # Extract operator and value
            comparison = comparison.strip()

            for op in ["<=", ">=", "==", "!=", "<", ">"]:
                if op in comparison:
                    _, expected_str = comparison.split(op, 1)
                    expected = float(expected_str.strip())
                    actual_num = float(actual) if actual is not None else 0

                    if op == "<":
                        return actual_num < expected
                    elif op == "<=":
                        return actual_num <= expected
                    elif op == ">":
                        return actual_num > expected
                    elif op == ">=":
                        return actual_num >= expected
                    elif op == "==":
                        return actual_num == expected
                    elif op == "!=":
                        return actual_num != expected

            return False
        except (ValueError, TypeError):
            log.debug(f"Failed to evaluate comparison: {comparison}")
            return False

    def add_rule(self, rule: RoutingRule) -> None:
        """Add a new routing rule and re-sort by priority.

        Args:
            rule: The routing rule to add
        """
        if rule.enabled:
            self.rules.append(rule)
            self.rules.sort(key=lambda r: r.priority, reverse=True)

    def remove_rule(self, name: str) -> bool:
        """Remove a routing rule by name.

        Args:
            name: The rule name to remove

        Returns:
            True if a rule was removed, False if not found
        """
        initial_length = len(self.rules)
        self.rules = [r for r in self.rules if r.name != name]
        return len(self.rules) < initial_length

    def disable_rule(self, name: str) -> bool:
        """Disable a routing rule without removing it.

        Args:
            name: The rule name to disable

        Returns:
            True if a rule was disabled, False if not found
        """
        for rule in self.rules:
            if rule.name == name:
                rule.enabled = False
                # Remove from active rules list
                self.rules = [r for r in self.rules if r.enabled]
                return True
        return False

    def get_rule(self, name: str) -> Optional[RoutingRule]:
        """Get a routing rule by name.

        Args:
            name: The rule name to find

        Returns:
            The routing rule, or None if not found
        """
        for rule in self.rules:
            if rule.name == name:
                return rule
        return None

    @classmethod
    def create_cost_optimized(
        cls,
        *,
        cheap_model: str,
        expensive_model: str,
        daily_budget: float,
        cost_tracker: Optional[CostTracker] = None,
        cost_db_path: Optional[Path | str] = None,
    ) -> ModelRouter:
        """Create a router optimized for cost savings.

        Uses a cheap model for simple tasks and when approaching budget limits,
        and a more expensive model for complex tasks when budget allows.

        Args:
            cheap_model: Model ID for simple/budget-conscious tasks
            expensive_model: Model ID for complex tasks
            daily_budget: Daily spending limit in USD
            cost_tracker: Optional cost tracker instance
            cost_db_path: Optional path to cost database

        Returns:
            A configured ModelRouter instance

        Example:
            router = ModelRouter.create_cost_optimized(
                cheap_model="gpt-4o-mini",
                expensive_model="gpt-4o",
                daily_budget=5.0,
                cost_db_path="~/.nexus/routing_costs.db"
            )
        """
        rules = [
            # Always use cheap model for simple tasks
            RoutingRule(
                name="simple-tasks",
                model=cheap_model,
                condition=RuleCondition(task_patterns=cls.SIMPLE_PATTERNS),
                priority=20,
            ),
            # Use cheap model once 80% of the daily budget is spent
            # (``min_cost`` = spend is at/above this; ``max_cost`` would be
            # the inverse cap and would match at zero spend, routing
            # everything — including complex tasks — to the cheap model)
            RoutingRule(
                name="budget-protection",
                model=cheap_model,
                condition=RuleCondition(
                    min_cost=daily_budget * 0.8,
                    cost_window="day",
                ),
                priority=15,
            ),
            # Use expensive model for complex tasks if budget allows
            RoutingRule(
                name="complex-tasks",
                model=expensive_model,
                condition=RuleCondition(
                    task_patterns=cls.CODING_PATTERNS + cls.ANALYSIS_PATTERNS,
                    max_cost=daily_budget * 0.5,  # Only if under 50% budget
                    cost_window="day",
                ),
                priority=10,
            ),
        ]

        return cls(
            rules=rules,
            default_model=cheap_model,  # Fail safe to cheap model
            cost_tracker=cost_tracker,
            cost_db_path=cost_db_path,
        )

    @classmethod
    def create_time_optimized(
        cls,
        *,
        fast_model: str,
        quality_model: str,
        work_hours_start: time = time(9, 0),
        work_hours_end: time = time(17, 0),
    ) -> ModelRouter:
        """Create a router optimized for work hours vs. off-hours.

        Uses a faster model during work hours and a higher-quality model
        during off-hours when response time is less critical.

        Args:
            fast_model: Model ID for quick responses (work hours)
            quality_model: Model ID for quality responses (off-hours)
            work_hours_start: Start of work hours (UTC)
            work_hours_end: End of work hours (UTC)

        Returns:
            A configured ModelRouter instance

        Example:
            router = ModelRouter.create_time_optimized(
                fast_model="gpt-4o",
                quality_model="claude-opus-4",
                work_hours_start=time(9, 0),
                work_hours_end=time(17, 0)
            )
        """
        rules = [
            RoutingRule(
                name="work-hours",
                model=fast_model,
                condition=RuleCondition(
                    time_range=(work_hours_start, work_hours_end),
                    days_of_week=[0, 1, 2, 3, 4],  # Monday-Friday
                ),
                priority=10,
            ),
        ]

        return cls(
            rules=rules,
            default_model=quality_model,  # Off-hours default
        )
