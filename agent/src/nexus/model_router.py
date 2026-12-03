"""Model router engine for intelligent model selection based on routing rules.

Routes chat turns to appropriate models based on configurable rules and built-in
heuristics. Evaluates conditions on message characteristics (length, content type,
keywords, regex patterns), context (time of day, day of week), and usage metrics
(session cost, turn count).

Rule evaluation is priority-ordered: rules with lower priority values evaluate
first, and the first matching rule wins. When no rule matches, the router falls
back to built-in task detection heuristics that map request patterns to model
capabilities (fast models for short queries, code models for programming tasks,
thinking models for complex reasoning, multimodal models for vision).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from .agent.llm import ChatMessage, ContentPart, Role
from .agent.loop.overflow import estimate_tokens
from .providers.catalog import capabilities_for_model_name

log = logging.getLogger(__name__)

# ── Condition types ──────────────────────────────────────────────────────────

ConditionType = Literal[
    "message_length",    # Total tokens in the current message
    "has_code",          # Message contains code blocks or code-like patterns
    "has_images",        # Message contains image attachments
    "has_audio",         # Message contains audio attachments
    "has_documents",     # Message contains document attachments
    "keywords",          # Message contains any of the specified keywords
    "regex",             # Message matches a regex pattern
    "time_of_day",       # Current hour falls within a range
    "day_of_week",       # Current day matches one of the specified days
    "bot_id",            # Request is from a specific bot (project_id)
    "session_cost",      # Session's total cost exceeds a threshold
    "monthly_cost",      # User's monthly cost exceeds a threshold
    "turn_count",        # Session has exceeded N turns
]


@dataclass(frozen=True)
class RoutingCondition:
    """Single routing condition that must match for a rule to apply.

    Attributes:
        type: The condition type to evaluate.
        value: Type-specific value or threshold (int, str, list, dict).
        operator: Comparison operator for numeric thresholds ("gt", "lt", "gte", "lte", "eq").
    """

    type: ConditionType
    value: Any
    operator: Literal["gt", "lt", "gte", "lte", "eq"] | None = None


@dataclass(frozen=True)
class RoutingRule:
    """Model routing rule with priority-based evaluation.

    Rules are evaluated in ascending priority order (lower numbers first). The
    first rule whose conditions ALL match determines the model for the turn.

    Attributes:
        name: Human-readable identifier for logging and debugging.
        priority: Evaluation order (lower = earlier). Defaults to 100.
        conditions: List of conditions that must ALL match (AND logic).
        target_model: Model ID to use when this rule matches.
        enabled: Whether this rule participates in routing. Defaults to True.
    """

    name: str
    priority: int
    conditions: list[RoutingCondition]
    target_model: str
    enabled: bool = True


@dataclass
class RoutingContext:
    """Context for evaluating routing rules against a turn.

    Attributes:
        message: The user's incoming message to route.
        history: Full conversation history (optional, for context-aware rules).
        bot_id: Project ID of the bot handling this request (None = unprojected).
        session_cost: Total cost of the session so far in USD (None = unknown).
        monthly_cost: User's total cost this month in USD (None = unknown).
        turn_count: Number of completed turns in this session.
        now: Current datetime for time-based conditions. Defaults to now.
    """

    message: ChatMessage
    history: list[ChatMessage] = field(default_factory=list)
    bot_id: str | None = None
    session_cost: float | None = None
    monthly_cost: float | None = None
    turn_count: int = 0
    now: datetime = field(default_factory=datetime.now)


@dataclass(frozen=True)
class RoutingDecision:
    """Result of model routing evaluation.

    Attributes:
        model: Selected model ID.
        matched_rule: Name of the rule that matched (None for fallback).
        fallback_reason: Why fallback detection was used (None for rule match).
        evaluation_ms: Time spent evaluating rules, in milliseconds.
    """

    model: str
    matched_rule: str | None
    fallback_reason: str | None
    evaluation_ms: float


# ── Condition evaluators ─────────────────────────────────────────────────────


def _extract_text(content: str | list[ContentPart] | None) -> str:
    """Extract plain text from message content, handling multipart messages."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    # Multipart: concatenate all text parts
    parts: list[str] = []
    for part in content:
        if isinstance(part, ContentPart) and part.kind == "text" and part.text:
            parts.append(part.text)
        elif isinstance(part, dict) and part.get("kind") == "text":
            text = part.get("text")
            if text:
                parts.append(text)
    return "\n".join(parts)


def _has_attachments(content: str | list[ContentPart] | None, kind: str) -> bool:
    """Check if content contains attachments of a specific kind."""
    if not isinstance(content, list):
        return False
    for part in content:
        part_kind = part.kind if isinstance(part, ContentPart) else part.get("kind")
        if part_kind == kind:
            return True
    return False


def _contains_code(text: str) -> bool:
    """Detect if text contains code blocks or code-like patterns."""
    # Markdown code fences
    if "```" in text or "`" in text:
        return True
    # Common programming patterns (conservative heuristic)
    code_patterns = [
        r"\bdef\s+\w+\s*\(",       # Python function
        r"\bfunction\s+\w+\s*\(",  # JavaScript function
        r"\bclass\s+\w+\s*[:{]",   # Class definition
        r"import\s+[\w.]+",        # Import statement
        r"from\s+\w+\s+import",    # Python from import
        r"=>\s*[{[]",              # Arrow function
        r"\w+\s*=\s*function",     # Function expression
    ]
    for pattern in code_patterns:
        if re.search(pattern, text):
            return True
    return False


def _evaluate_condition(condition: RoutingCondition, ctx: RoutingContext) -> bool:
    """Evaluate a single routing condition against the context.

    Returns True if the condition matches, False otherwise. Any exception
    during evaluation is caught and logged, returning False (fail-open).
    """
    try:
        if condition.type == "message_length":
            # Estimate tokens in the current message
            tokens = estimate_tokens([ctx.message])
            threshold = int(condition.value or 0)
            op = condition.operator or "gt"
            if op == "gt":
                return tokens > threshold
            elif op == "gte":
                return tokens >= threshold
            elif op == "lt":
                return tokens < threshold
            elif op == "lte":
                return tokens <= threshold
            elif op == "eq":
                return tokens == threshold
            return False

        elif condition.type == "has_code":
            text = _extract_text(ctx.message.content)
            return _contains_code(text)

        elif condition.type == "has_images":
            return _has_attachments(ctx.message.content, "image")

        elif condition.type == "has_audio":
            return _has_attachments(ctx.message.content, "audio")

        elif condition.type == "has_documents":
            return _has_attachments(ctx.message.content, "document")

        elif condition.type == "keywords":
            # value is a list of keywords (case-insensitive)
            if not isinstance(condition.value, list):
                return False
            text = _extract_text(ctx.message.content).lower()
            return any(kw.lower() in text for kw in condition.value)

        elif condition.type == "regex":
            # value is a regex pattern string
            if not isinstance(condition.value, str):
                return False
            text = _extract_text(ctx.message.content)
            pattern = re.compile(condition.value, re.IGNORECASE)
            return bool(pattern.search(text))

        elif condition.type == "time_of_day":
            # value is a dict like {"start": 9, "end": 17} (hours in 24h format)
            if not isinstance(condition.value, dict):
                return False
            hour = ctx.now.hour
            start = int(condition.value.get("start", 0))
            end = int(condition.value.get("end", 23))
            if start <= end:
                return start <= hour <= end
            else:
                # Wrap around midnight (e.g. 22:00 to 06:00)
                return hour >= start or hour <= end

        elif condition.type == "day_of_week":
            # value is a list of day names or numbers (0=Monday, 6=Sunday)
            if not isinstance(condition.value, list):
                return False
            weekday = ctx.now.weekday()  # 0=Monday, 6=Sunday
            day_name = ctx.now.strftime("%A").lower()
            day_abbr = ctx.now.strftime("%a").lower()
            for allowed in condition.value:
                if isinstance(allowed, int) and allowed == weekday:
                    return True
                if isinstance(allowed, str):
                    allowed_lower = allowed.lower()
                    if allowed_lower in (day_name, day_abbr):
                        return True
            return False

        elif condition.type == "bot_id":
            # value is a bot project_id string or list of IDs
            if isinstance(condition.value, str):
                return ctx.bot_id == condition.value
            elif isinstance(condition.value, list):
                return ctx.bot_id in condition.value
            return False

        elif condition.type == "session_cost":
            if ctx.session_cost is None:
                return False
            threshold = float(condition.value or 0.0)
            op = condition.operator or "gt"
            if op == "gt":
                return ctx.session_cost > threshold
            elif op == "gte":
                return ctx.session_cost >= threshold
            elif op == "lt":
                return ctx.session_cost < threshold
            elif op == "lte":
                return ctx.session_cost <= threshold
            elif op == "eq":
                return ctx.session_cost == threshold
            return False

        elif condition.type == "monthly_cost":
            if ctx.monthly_cost is None:
                return False
            threshold = float(condition.value or 0.0)
            op = condition.operator or "gt"
            if op == "gt":
                return ctx.monthly_cost > threshold
            elif op == "gte":
                return ctx.monthly_cost >= threshold
            elif op == "lt":
                return ctx.monthly_cost < threshold
            elif op == "lte":
                return ctx.monthly_cost <= threshold
            elif op == "eq":
                return ctx.monthly_cost == threshold
            return False

        elif condition.type == "turn_count":
            threshold = int(condition.value or 0)
            op = condition.operator or "gt"
            if op == "gt":
                return ctx.turn_count > threshold
            elif op == "gte":
                return ctx.turn_count >= threshold
            elif op == "lt":
                return ctx.turn_count < threshold
            elif op == "lte":
                return ctx.turn_count <= threshold
            elif op == "eq":
                return ctx.turn_count == threshold
            return False

        else:
            log.warning("Unknown condition type: %s", condition.type)
            return False

    except Exception:
        log.debug("Condition evaluation failed for %s", condition.type, exc_info=True)
        return False


# ── Built-in task detection ──────────────────────────────────────────────────


def _detect_task_type(ctx: RoutingContext) -> str | None:
    """Heuristic task detection from message characteristics.

    Returns a task-type hint ("short_query", "code", "reasoning", "vision",
    "long_doc") or None if no strong signal is detected.
    """
    text = _extract_text(ctx.message.content)

    # Vision: explicit image attachment
    if _has_attachments(ctx.message.content, "image"):
        return "vision"

    # Long document: very long input (>8K tokens)
    tokens = estimate_tokens([ctx.message])
    if tokens > 8000:
        return "long_doc"

    # Code: contains code blocks or programming patterns
    if _contains_code(text):
        return "code"

    # Reasoning: keywords suggesting complex analysis
    reasoning_keywords = [
        "explain", "analyze", "reasoning", "step by step", "think through",
        "break down", "complex", "proof", "derive", "solve", "calculate",
        "compare", "evaluate", "justify", "argue", "critique",
    ]
    text_lower = text.lower()
    if any(kw in text_lower for kw in reasoning_keywords) and tokens > 100:
        return "reasoning"

    # Short query: very brief input (<50 tokens)
    if tokens < 50:
        return "short_query"

    return None


def _fallback_model_for_task(
    task_type: str | None,
    available_models: dict[str, dict[str, Any]],
    default_model: str,
) -> tuple[str, str]:
    """Select a model based on detected task type.

    Args:
        task_type: Detected task hint from _detect_task_type.
        available_models: Dict of {model_id: {capabilities, ...}}.
        default_model: Fallback when no better match is found.

    Returns:
        (model_id, reason) tuple explaining the selection.
    """
    if not task_type:
        return default_model, "no strong task signal"

    # Build reverse index: capability -> models
    by_capability: dict[str, list[str]] = {}
    for model_id, info in available_models.items():
        caps = set(capabilities_for_model_name(model_id))
        for cap in caps:
            by_capability.setdefault(cap, []).append(model_id)

    if task_type == "short_query":
        # Prefer a fast model (heuristic: "mini" or "haiku" in name)
        candidates = [
            m for m in available_models
            if "mini" in m.lower() or "haiku" in m.lower() or "flash" in m.lower()
        ]
        if candidates:
            return candidates[0], "short query → fast model"

    elif task_type == "code":
        # Prefer models tagged with strong tool/function-calling support
        # (most chat models have tools, so this is a soft signal)
        return default_model, "code task → default model"

    elif task_type == "reasoning":
        # Prefer thinking models (heuristic: "o1", "o3", "thinking", "r1" in name)
        candidates = [
            m for m in available_models
            if any(hint in m.lower() for hint in ("o1", "o3", "o4", "thinking", "r1", "reasoning"))
        ]
        if candidates:
            return candidates[0], "reasoning task → thinking model"

    elif task_type == "vision":
        # Prefer vision-capable models
        vision_models = by_capability.get("vision", [])
        if vision_models:
            return vision_models[0], "image attachment → vision model"

    elif task_type == "long_doc":
        # Prefer models with large context windows (heuristic: gemini, gpt-4.1)
        candidates = [
            m for m in available_models
            if any(hint in m.lower() for hint in ("gemini", "gpt-4.1", "gpt-5"))
        ]
        if candidates:
            return candidates[0], "long document → large context model"

    return default_model, f"task={task_type} → default"


# ── Router ───────────────────────────────────────────────────────────────────


class ModelRouter:
    """Model routing engine with rule evaluation and fallback detection.

    Evaluates routing rules in priority order (ascending priority value).
    The first rule whose conditions all match determines the model. When no
    rule matches, falls back to built-in task detection heuristics.

    Usage:
        >>> router = ModelRouter(rules=[...])
        >>> ctx = RoutingContext(message=msg, bot_id="project-123")
        >>> decision = router.route(ctx, available_models={...}, default_model="claude-sonnet-4")
        >>> print(decision.model, decision.matched_rule)
    """

    def __init__(self, rules: list[RoutingRule] | None = None) -> None:
        """Initialize the router with an optional list of rules.

        Args:
            rules: Routing rules to evaluate. Defaults to an empty list.
        """
        self._rules = sorted(
            (r for r in (rules or []) if r.enabled),
            key=lambda r: r.priority,
        )
        log.info("ModelRouter initialized with %d active rules", len(self._rules))

    def route(
        self,
        ctx: RoutingContext,
        *,
        available_models: dict[str, dict[str, Any]] | None = None,
        default_model: str,
    ) -> RoutingDecision:
        """Route a turn to a model based on rules and context.

        Args:
            ctx: Routing context with message and metadata.
            available_models: Dict of {model_id: info} for fallback selection.
                Defaults to {default_model: {}}.
            default_model: Fallback model when no rule matches and task
                detection finds no better option.

        Returns:
            RoutingDecision with the selected model and routing metadata.
        """
        import time

        start = time.monotonic()

        if available_models is None:
            available_models = {default_model: {}}

        # Evaluate rules in priority order
        for rule in self._rules:
            try:
                # All conditions must match (AND logic)
                if all(_evaluate_condition(cond, ctx) for cond in rule.conditions):
                    elapsed_ms = (time.monotonic() - start) * 1000
                    log.info(
                        "Routing rule matched: %s → %s (%.1fms)",
                        rule.name, rule.target_model, elapsed_ms,
                    )
                    return RoutingDecision(
                        model=rule.target_model,
                        matched_rule=rule.name,
                        fallback_reason=None,
                        evaluation_ms=elapsed_ms,
                    )
            except Exception:
                log.warning("Rule evaluation failed: %s", rule.name, exc_info=True)
                continue

        # No rule matched: fall back to task detection
        task_type = _detect_task_type(ctx)
        selected, reason = _fallback_model_for_task(
            task_type, available_models, default_model
        )

        elapsed_ms = (time.monotonic() - start) * 1000
        log.info(
            "No rule matched, fallback: %s (%s, %.1fms)",
            selected, reason, elapsed_ms,
        )

        return RoutingDecision(
            model=selected,
            matched_rule=None,
            fallback_reason=reason,
            evaluation_ms=elapsed_ms,
        )

    def add_rule(self, rule: RoutingRule) -> None:
        """Add a new routing rule and re-sort by priority.

        Args:
            rule: The rule to add. Only added if enabled.
        """
        if rule.enabled:
            self._rules.append(rule)
            self._rules.sort(key=lambda r: r.priority)
            log.info("Added routing rule: %s (priority %d)", rule.name, rule.priority)

    def remove_rule(self, name: str) -> bool:
        """Remove a routing rule by name.

        Args:
            name: The rule's name identifier.

        Returns:
            True if a rule was removed, False if not found.
        """
        original_len = len(self._rules)
        self._rules = [r for r in self._rules if r.name != name]
        removed = len(self._rules) < original_len
        if removed:
            log.info("Removed routing rule: %s", name)
        return removed

    def get_rules(self) -> list[RoutingRule]:
        """Return a copy of the current active rules in priority order."""
        return list(self._rules)
