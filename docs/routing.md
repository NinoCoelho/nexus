# Model Routing System

Comprehensive guide to Nexus's intelligent model routing system that automatically selects the best model for each turn based on configurable rules, context, costs, and time.

## Table of Contents

- [Quick Start](#quick-start)
- [Core Concepts](#core-concepts)
- [Configuration](#configuration)
- [Match Conditions](#match-conditions)
- [Built-in Patterns](#built-in-patterns)
- [Cost Tracking](#cost-tracking)
- [Rule Priority](#rule-priority)
- [Factory Methods](#factory-methods)
- [Best Practices](#best-practices)
- [Troubleshooting](#troubleshooting)
- [Integration](#integration)

## Quick Start

### Basic Setup

Enable routing in `~/.nexus/config.toml`:

```toml
[agent]
default_model = "anthropic/claude-sonnet-4"

[routing]
mode = "user-defined"  # Options: "manual" (default), "user-defined", "auto"

# Route vision tasks to GPT-4o
[[routing.rules]]
name = "vision-tasks"
model = "openai/gpt-4o"
priority = 100
enabled = true

[routing.rules.match]
has_image = true

# Route simple queries to a fast, cheap model
[[routing.rules]]
name = "simple-queries"
model = "openai/gpt-4o-mini"
priority = 50
enabled = true

[routing.rules.match]
short = true

# Fallback when no rules match
[routing.fallback]
model = "anthropic/claude-sonnet-4"
```

### Routing Modes

- **`manual`** (default): Always use `agent.default_model`, ignoring all rules
- **`user-defined`**: Evaluate routing rules in priority order, fall back to `routing.fallback.model` or `default_model`
- **`auto`**: Automatic per-turn routing based on model capabilities. Nexus classifies each message (vision / long-doc / code / reasoning / quick / general) and picks the best available model by capability gate + tier ranking. `[routing.auto].rules_first` (default off) evaluates user rules first — the engine only runs when no rule matches. See `agent/src/nexus/routing/auto.py`.

### Python API

```python
from nexus.routing import ModelRouter, RoutingRule, RuleCondition, MatchType

# Create a router with rules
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
        )
    ],
    default_model="gpt-4o"
)

# Route a turn
model = router.route(
    user_message="Summarize this document",
    history_length=5
)
```

## Core Concepts

### ModelRouter

The `ModelRouter` class evaluates routing rules in priority order and returns the first matching model. If no rules match, it falls back to a default model or uses built-in task detection heuristics.

**Key Methods:**

- `route(user_message, history_length, has_attachments, current_time)`: Select a model based on rules
- `select_model(context, default_model)`: Select using config-based rules (from `config.toml`)
- `add_rule(rule)`: Add a new rule and re-sort by priority
- `remove_rule(name)`: Remove a rule by name
- `disable_rule(name)`: Disable a rule without removing it
- `get_rule(name)`: Retrieve a rule by name

**Factory Methods:**

- `ModelRouter.create_cost_optimized(...)`: Create a cost-conscious router
- `ModelRouter.create_time_optimized(...)`: Create a time-based router (work hours vs. off-hours)

### RoutingRule

A routing rule specifies:

- **name**: Human-readable identifier for logging and debugging
- **model**: Model ID to use when this rule matches
- **condition**: A `RuleCondition` that must be satisfied
- **priority**: Evaluation order (higher priority = evaluated first)
- **enabled**: Whether this rule participates in routing

**Example:**

```python
from nexus.routing import RoutingRule, RuleCondition, MatchType

rule = RoutingRule(
    name="coding-tasks",
    model="anthropic/claude-sonnet-4",
    condition=RuleCondition(
        task_patterns=[(MatchType.CONTAINS, "write code")],
        min_history_length=3  # Only after some conversation
    ),
    priority=20,
    enabled=True
)
```

### RuleCondition

A `RuleCondition` combines multiple criteria. **All** specified criteria must match for the rule to apply.

**Available Conditions:**

```python
from datetime import time
from nexus.routing import RuleCondition, MatchType

condition = RuleCondition(
    # Time-based
    time_range=(time(9, 0), time(17, 0)),  # 9 AM to 5 PM UTC
    days_of_week=[0, 1, 2, 3, 4],  # Monday-Friday (0=Monday, 6=Sunday)
    
    # Cost-based
    max_cost=5.0,  # Max $5 spent
    cost_window="day",  # Within the last 24 hours
    cost_model="gpt-4o",  # For this specific model (None = any model)
    
    # Task-based
    task_patterns=[
        (MatchType.CONTAINS, "summarize"),
        (MatchType.REGEX, r"\bfunction\b")
    ],
    exclude_patterns=[
        (MatchType.CONTAINS, "complex analysis")
    ],
    
    # Context-based
    min_history_length=5,  # At least 5 messages in conversation
    max_history_length=100,  # No more than 100 messages
    has_attachments=True  # Requires attachments
)
```

### RoutingContext

The `RoutingContext` dataclass carries information about the current turn:

```python
from nexus.routing import RoutingContext

context = RoutingContext(
    message="Explain this code",
    session_id="s_123",
    project_id="bot-456",  # Optional bot/project ID
    has_attachments=False,
    attachment_types=["image", "audio"],  # Types of attachments
    message_length=1500,  # Character count (auto-calculated if 0)
    history_length=5,  # Number of messages in conversation
    surface="web",  # Where the message came from
    metadata={"custom_field": "value"}  # Additional custom fields
)

# Access fields
value = context.get_field("project_id")  # Checks attributes and metadata
```

### MatchType

The `MatchType` enum defines how patterns match against user input:

```python
from nexus.routing import MatchType

# Case-insensitive matching options
MatchType.EXACT      # Exact string match: "summarize" == "summarize"
MatchType.CONTAINS   # Substring match: "summarize" in "please summarize this"
MatchType.PREFIX     # Starts with: "translate" at start of message
MatchType.SUFFIX     # Ends with: message ends with "please"
MatchType.REGEX      # Regular expression: r"\bfunction\b" matches "write a function"
```

## Configuration

### Config File Structure

The routing configuration lives in `~/.nexus/config.toml`:

```toml
[routing]
mode = "user-defined"  # or "manual"

# Multiple rules (evaluated in priority order)
[[routing.rules]]
name = "rule-name"
model = "model-id"
priority = 100  # Higher = evaluated first
enabled = true

[routing.rules.match]
# Match conditions (all must be satisfied)
field_name = "expected_value"

# Fallback model when no rules match
[routing.fallback]
model = "fallback-model-id"
```

### Match Field Syntax

The `match` dictionary supports several value formats:

**Boolean fields:**

```toml
[routing.rules.match]
has_attachments = true
short = true
```

**String matching (inferred from pattern):**

```toml
[routing.rules.match]
# Exact match
surface = "web"

# Contains (wildcards)
message = "*summarize*"

# Prefix
message = "translate*"

# Suffix
message = "*please"

# Regex (detected by special chars)
message = "\\bfunction\\b"
```

**Numeric comparisons:**

```toml
[routing.rules.match]
message_length = "< 100"
history_length = ">= 5"
cost = "<= 2.50"
```

**List membership:**

```toml
[routing.rules.match]
attachment_types = "image"  # Must contain "image"
```

### Complete Configuration Example

```toml
[agent]
default_model = "anthropic/claude-sonnet-4"

[routing]
mode = "user-defined"

# High priority: Vision tasks always use GPT-4o
[[routing.rules]]
name = "vision-tasks"
model = "openai/gpt-4o"
priority = 100
enabled = true

[routing.rules.match]
has_attachments = true
attachment_types = "image"

# Medium priority: Long conversations use cheaper model
[[routing.rules]]
name = "long-conversations"
model = "openai/gpt-4o-mini"
priority = 50
enabled = true

[routing.rules.match]
history_length = ">= 20"

# Medium priority: Coding tasks use Sonnet
[[routing.rules]]
name = "coding-tasks"
model = "anthropic/claude-sonnet-4"
priority = 50
enabled = true

[routing.rules.match]
message = "*write code*"

# Low priority: Simple queries use fast model
[[routing.rules]]
name = "simple-queries"
model = "openai/gpt-4o-mini"
priority = 10
enabled = true

[routing.rules.match]
message_length = "< 50"
short = true

# Disabled rule (kept for reference)
[[routing.rules]]
name = "experimental"
model = "test/experimental-model"
priority = 25
enabled = false

[routing.rules.match]
experimental = true

# Fallback when no rules match
[routing.fallback]
model = "anthropic/claude-sonnet-4"
```

## Match Conditions

### Time-Based Conditions

Route based on the current time (UTC):

```python
from datetime import time
from nexus.routing import RuleCondition

# Work hours (9 AM - 5 PM)
condition = RuleCondition(
    time_range=(time(9, 0), time(17, 0))
)

# Night hours (crossing midnight: 10 PM - 6 AM)
condition = RuleCondition(
    time_range=(time(22, 0), time(6, 0))
)

# Weekdays only (Monday=0, Sunday=6)
condition = RuleCondition(
    days_of_week=[0, 1, 2, 3, 4]  # Mon-Fri
)

# Weekend only
condition = RuleCondition(
    days_of_week=[5, 6]  # Sat-Sun
)

# Combine time and day
condition = RuleCondition(
    time_range=(time(9, 0), time(17, 0)),
    days_of_week=[0, 1, 2, 3, 4]  # Weekdays 9-5
)
```

### Cost-Based Conditions

Route based on spending (requires a `CostTracker`):

```python
from nexus.routing import RuleCondition

# Max $5 spent today across all models
condition = RuleCondition(
    max_cost=5.0,
    cost_window="day"  # Options: "hour", "day", "month", "session"
)

# Max $2 spent on GPT-4o specifically
condition = RuleCondition(
    max_cost=2.0,
    cost_window="day",
    cost_model="gpt-4o"
)

# Different windows
condition = RuleCondition(
    max_cost=50.0,
    cost_window="month"  # Last 30 days
)

condition = RuleCondition(
    max_cost=0.50,
    cost_window="hour"  # Last 60 minutes
)
```

**Cost windows:**

- `"hour"`: Last 60 minutes
- `"day"`: Last 24 hours
- `"month"`: Last 30 days
- `"session"`: Entire session (all time)

### Task-Based Conditions

Route based on message content patterns:

```python
from nexus.routing import RuleCondition, MatchType

# Simple pattern matching
condition = RuleCondition(
    task_patterns=[
        (MatchType.CONTAINS, "summarize"),
        (MatchType.CONTAINS, "list")
    ]
)

# Regex patterns for precise matching
condition = RuleCondition(
    task_patterns=[
        (MatchType.REGEX, r"\bfunction\b"),  # Word boundary
        (MatchType.REGEX, r"write (a|an) [\w\s]+ function")
    ]
)

# Prefix/suffix matching
condition = RuleCondition(
    task_patterns=[
        (MatchType.PREFIX, "translate"),  # Starts with "translate"
        (MatchType.SUFFIX, "please")  # Ends with "please"
    ]
)

# Exact matching (case-insensitive)
condition = RuleCondition(
    task_patterns=[
        (MatchType.EXACT, "help")
    ]
)

# Exclusion patterns (anti-patterns)
condition = RuleCondition(
    task_patterns=[
        (MatchType.CONTAINS, "simple")
    ],
    exclude_patterns=[
        (MatchType.CONTAINS, "complex"),
        (MatchType.CONTAINS, "detailed analysis")
    ]
)
```

**Pattern Evaluation:**

- **task_patterns**: ANY pattern must match (OR logic)
- **exclude_patterns**: NO pattern must match (if any matches, rule fails)
- Both lists together: At least one task pattern matches AND no exclusion patterns match

### Context-Based Conditions

Route based on conversation state:

```python
from nexus.routing import RuleCondition

# Conversation length filters
condition = RuleCondition(
    min_history_length=5  # At least 5 messages in history
)

condition = RuleCondition(
    max_history_length=100  # No more than 100 messages
)

condition = RuleCondition(
    min_history_length=3,
    max_history_length=50  # Between 3 and 50 messages
)

# Attachment requirements
condition = RuleCondition(
    has_attachments=True  # Must have attachments
)

condition = RuleCondition(
    has_attachments=False  # Must NOT have attachments
)

# Combine multiple conditions
condition = RuleCondition(
    min_history_length=10,
    has_attachments=False,
    max_cost=5.0,
    cost_window="day"
)
```

## Built-in Patterns

The `ModelRouter` class provides pre-defined pattern sets for common tasks:

### CODING_PATTERNS

```python
ModelRouter.CODING_PATTERNS = [
    (MatchType.CONTAINS, "write code"),
    (MatchType.CONTAINS, "implement"),
    (MatchType.CONTAINS, "debug"),
    (MatchType.CONTAINS, "refactor"),
    (MatchType.REGEX, r"\bfunction\b"),
    (MatchType.REGEX, r"\bclass\b"),
    (MatchType.CONTAINS, "fix the bug"),
]
```

**Usage:**

```python
from nexus.routing import ModelRouter, RoutingRule, RuleCondition

rule = RoutingRule(
    name="coding-tasks",
    model="anthropic/claude-sonnet-4",
    condition=RuleCondition(
        task_patterns=ModelRouter.CODING_PATTERNS
    ),
    priority=20
)
```

### ANALYSIS_PATTERNS

```python
ModelRouter.ANALYSIS_PATTERNS = [
    (MatchType.CONTAINS, "analyze"),
    (MatchType.CONTAINS, "explain"),
    (MatchType.CONTAINS, "what does"),
    (MatchType.CONTAINS, "how does"),
    (MatchType.CONTAINS, "why does"),
]
```

### CREATIVE_PATTERNS

```python
ModelRouter.CREATIVE_PATTERNS = [
    (MatchType.CONTAINS, "write a story"),
    (MatchType.CONTAINS, "creative"),
    (MatchType.CONTAINS, "brainstorm"),
    (MatchType.CONTAINS, "generate ideas"),
]
```

### SIMPLE_PATTERNS

```python
ModelRouter.SIMPLE_PATTERNS = [
    (MatchType.CONTAINS, "summarize"),
    (MatchType.CONTAINS, "list"),
    (MatchType.CONTAINS, "what is"),
    (MatchType.PREFIX, "translate"),
    (MatchType.REGEX, r"^(yes|no|ok|thanks|thank you)\.?$"),
]
```

### Combining Patterns

```python
# Use multiple pattern sets
condition = RuleCondition(
    task_patterns=ModelRouter.CODING_PATTERNS + ModelRouter.ANALYSIS_PATTERNS
)

# Add custom patterns to built-ins
custom_patterns = [
    (MatchType.CONTAINS, "my custom keyword")
]
condition = RuleCondition(
    task_patterns=ModelRouter.SIMPLE_PATTERNS + custom_patterns
)
```

## Cost Tracking

The `CostTracker` class tracks token usage and costs to enable cost-based routing decisions.

### Setup

```python
from pathlib import Path
from nexus.routing import CostTracker

# Initialize tracker with database path
tracker = CostTracker(db_path="~/.nexus/routing_costs.db")
```

### Recording Usage

```python
# Record token usage after a turn
cost = tracker.record_usage(
    session_id="s_123",
    model="gpt-4o",
    input_tokens=1000,
    output_tokens=500
)

# Returns estimated cost in USD (or None if pricing unknown)
print(f"Turn cost: ${cost:.4f}")
```

### Querying Costs

```python
# Total cost for a model today
daily_cost = tracker.get_cost(model="gpt-4o", window="day")

# Total cost across all models today
total_daily = tracker.get_cost(window="day")

# Cost for a specific session
session_cost = tracker.get_session_cost(session_id="s_123")

# Cost in different windows
hourly_cost = tracker.get_cost(model="gpt-4o", window="hour")
monthly_cost = tracker.get_cost(model="gpt-4o", window="month")
```

### Token Counts

```python
# Get token counts (input, output)
in_tokens, out_tokens = tracker.get_tokens(
    model="gpt-4o",
    window="day"
)

print(f"Used {in_tokens:,} input tokens, {out_tokens:,} output tokens today")
```

### Top Models

```python
# Get most expensive models in the last month
top_models = tracker.get_top_models(window="month", limit=5)

for model, cost in top_models:
    print(f"{model}: ${cost:.2f}")
```

### Maintenance

```python
# Clear entries older than 90 days
deleted = tracker.clear_old_entries(days=90)
print(f"Deleted {deleted} old entries")
```

### Integration with Router

```python
from nexus.routing import ModelRouter, RoutingRule, RuleCondition, CostTracker

# Create tracker
tracker = CostTracker(db_path="~/.nexus/routing_costs.db")

# Create router with cost tracking
router = ModelRouter(
    rules=[
        RoutingRule(
            name="budget-protection",
            model="gpt-4o-mini",
            condition=RuleCondition(
                max_cost=5.0,
                cost_window="day"
            ),
            priority=10
        )
    ],
    default_model="gpt-4o",
    cost_tracker=tracker  # Enable cost-based routing
)

# After each turn, record usage
cost = tracker.record_usage(
    session_id="s_123",
    model="gpt-4o",
    input_tokens=1000,
    output_tokens=500
)
```

## Rule Priority

Rules are evaluated in **priority order** (higher priority first). The **first rule** whose conditions **all match** determines the selected model.

### Priority Values

- Higher numbers = higher priority
- Default priority: `0`
- Typical range: `0-100`
- Ties are broken by order in the config file

### Priority Strategy

**High Priority (80-100):**
- Vision tasks (require specific models)
- Safety/budget limits (must override other rules)
- Critical business rules

```python
RoutingRule(
    name="vision-required",
    model="gpt-4o",
    condition=RuleCondition(has_attachments=True),
    priority=100  # Always use vision model for images
)
```

**Medium Priority (40-70):**
- Task-type routing (coding, analysis, creative)
- Time-based routing (work hours vs. off-hours)
- Cost optimization (before hitting limits)

```python
RoutingRule(
    name="coding-tasks",
    model="claude-sonnet-4",
    condition=RuleCondition(task_patterns=ModelRouter.CODING_PATTERNS),
    priority=50
)
```

**Low Priority (0-30):**
- Fallback rules (simple queries, short messages)
- General optimizations
- Catch-all rules

```python
RoutingRule(
    name="simple-queries",
    model="gpt-4o-mini",
    condition=RuleCondition(task_patterns=ModelRouter.SIMPLE_PATTERNS),
    priority=10
)
```

### Example Priority Ordering

```python
rules = [
    # 1st: Vision always wins (highest priority)
    RoutingRule(
        name="vision",
        model="gpt-4o",
        condition=RuleCondition(has_attachments=True),
        priority=100
    ),
    
    # 2nd: Budget protection (high priority)
    RoutingRule(
        name="budget-limit",
        model="gpt-4o-mini",
        condition=RuleCondition(max_cost=10.0, cost_window="day"),
        priority=80
    ),
    
    # 3rd: Coding tasks (medium priority)
    RoutingRule(
        name="coding",
        model="claude-sonnet-4",
        condition=RuleCondition(task_patterns=ModelRouter.CODING_PATTERNS),
        priority=50
    ),
    
    # 4th: Simple queries (low priority)
    RoutingRule(
        name="simple",
        model="gpt-4o-mini",
        condition=RuleCondition(task_patterns=ModelRouter.SIMPLE_PATTERNS),
        priority=10
    )
]

router = ModelRouter(rules=rules, default_model="gpt-4o")
```

**Evaluation Flow:**

1. Check vision rule (priority 100)
2. Check budget limit (priority 80)
3. Check coding rule (priority 50)
4. Check simple rule (priority 10)
5. If none match, use `default_model`

## Factory Methods

The `ModelRouter` class provides factory methods for common routing patterns.

### create_cost_optimized

Create a router optimized for cost savings. Uses a cheap model for simple tasks and when approaching budget limits, and a more expensive model for complex tasks when budget allows.

```python
from nexus.routing import ModelRouter

router = ModelRouter.create_cost_optimized(
    cheap_model="gpt-4o-mini",
    expensive_model="gpt-4o",
    daily_budget=5.0,  # $5/day
    cost_db_path="~/.nexus/routing_costs.db"
)
```

**Generated Rules:**

1. **Simple tasks** (priority 20): Always use cheap model for simple queries
2. **Budget protection** (priority 15): Use cheap model when at 80% of daily budget
3. **Complex tasks** (priority 10): Use expensive model for coding/analysis if under 50% of budget

**Equivalent Manual Config:**

```python
rules = [
    RoutingRule(
        name="simple-tasks",
        model="gpt-4o-mini",
        condition=RuleCondition(
            task_patterns=ModelRouter.SIMPLE_PATTERNS
        ),
        priority=20
    ),
    RoutingRule(
        name="budget-protection",
        model="gpt-4o-mini",
        condition=RuleCondition(
            max_cost=4.0,  # 80% of $5
            cost_window="day"
        ),
        priority=15
    ),
    RoutingRule(
        name="complex-tasks",
        model="gpt-4o",
        condition=RuleCondition(
            task_patterns=ModelRouter.CODING_PATTERNS + ModelRouter.ANALYSIS_PATTERNS,
            max_cost=2.5,  # 50% of $5
            cost_window="day"
        ),
        priority=10
    )
]
```

### create_time_optimized

Create a router optimized for work hours vs. off-hours. Uses a faster model during work hours and a higher-quality model during off-hours when response time is less critical.

```python
from datetime import time
from nexus.routing import ModelRouter

router = ModelRouter.create_time_optimized(
    fast_model="gpt-4o",
    quality_model="claude-opus-4",
    work_hours_start=time(9, 0),   # 9 AM UTC
    work_hours_end=time(17, 0)     # 5 PM UTC
)
```

**Generated Rules:**

1. **Work hours** (priority 10): Use fast model on weekdays 9-5
2. **Off-hours** (default): Use quality model at all other times

**Equivalent Manual Config:**

```python
rules = [
    RoutingRule(
        name="work-hours",
        model="gpt-4o",
        condition=RuleCondition(
            time_range=(time(9, 0), time(17, 0)),
            days_of_week=[0, 1, 2, 3, 4]  # Mon-Fri
        ),
        priority=10
    )
]
router = ModelRouter(rules=rules, default_model="claude-opus-4")
```

## Best Practices

### 1. Start Simple

Begin with a few high-priority rules and add complexity as needed:

```python
# Start with just vision routing
rules = [
    RoutingRule(
        name="vision",
        model="gpt-4o",
        condition=RuleCondition(has_attachments=True),
        priority=100
    )
]
```

### 2. Use Descriptive Rule Names

Names appear in logs and help with debugging:

```python
# Good names
"vision-tasks", "budget-protection", "off-hours-quality"

# Bad names
"rule1", "test", "misc"
```

### 3. Set Clear Priorities

Leave gaps between priorities for future rules:

```python
# Good (room to add rules between)
priority=100  # Critical rules
priority=80   # High priority
priority=50   # Medium priority
priority=20   # Low priority

# Bad (no room to insert)
priority=5
priority=4
priority=3
priority=2
```

### 4. Test Rules Individually

Temporarily disable other rules to test one in isolation:

```python
rules = [
    RoutingRule(
        name="test-rule",
        model="test-model",
        condition=RuleCondition(...),
        priority=100,
        enabled=True  # Test this one
    ),
    RoutingRule(
        name="other-rule",
        model="other-model",
        condition=RuleCondition(...),
        priority=50,
        enabled=False  # Disable others
    )
]
```

### 5. Monitor Costs

If using cost-based routing, monitor your spending:

```python
tracker = CostTracker(db_path)

# Daily cost check
daily = tracker.get_cost(window="day")
if daily and daily > 10.0:
    print("Warning: Daily spending exceeds $10")

# Monthly breakdown
monthly = tracker.get_top_models(window="month")
for model, cost in monthly:
    print(f"{model}: ${cost:.2f}")
```

### 6. Use Built-in Patterns

Leverage pre-defined patterns instead of reinventing them:

```python
# Good (uses built-in)
condition = RuleCondition(
    task_patterns=ModelRouter.SIMPLE_PATTERNS
)

# Less good (duplicates built-in logic)
condition = RuleCondition(
    task_patterns=[
        (MatchType.CONTAINS, "summarize"),
        (MatchType.CONTAINS, "list"),
        # ...
    ]
)
```

### 7. Fail Safe to a Reliable Default

Always set a solid `default_model` that works for any task:

```python
router = ModelRouter(
    rules=rules,
    default_model="anthropic/claude-sonnet-4"  # Reliable all-rounder
)
```

### 8. Log Rule Matches

Enable logging to understand routing decisions:

```python
import logging

logging.getLogger("nexus.routing").setLevel(logging.INFO)

# Logs like:
# INFO: Routing rule 'vision-tasks' matched for session s_123, selecting model: gpt-4o
# INFO: No routing rules matched for session s_456, using fallback: claude-sonnet-4
```

### 9. Combine Conditions Carefully

Remember that **all** conditions in a rule must match:

```python
# This requires BOTH conditions
condition = RuleCondition(
    task_patterns=[(MatchType.CONTAINS, "code")],
    has_attachments=True  # AND must have attachments
)

# If you want OR logic, create separate rules
```

### 10. Version Your Config

Track changes to your routing config:

```bash
# Add routing config to git
git add ~/.nexus/config.toml
git commit -m "Add vision routing rule"
```

## Troubleshooting

### Rules Not Matching

**Problem:** Rules aren't triggering when you expect them to.

**Solutions:**

1. **Check priority order**: Higher priority rules may be matching first.

```python
# Add logging to see which rule matched
import logging
logging.getLogger("nexus.routing").setLevel(logging.DEBUG)
```

2. **Verify all conditions**: ALL conditions in a rule must match.

```python
# This rule requires BOTH conditions
condition = RuleCondition(
    task_patterns=[(MatchType.CONTAINS, "code")],
    max_cost=5.0  # AND must be under budget
)

# If budget is exceeded, rule won't match even if pattern matches
```

3. **Test conditions independently**:

```python
# Test pattern matching alone
condition = RuleCondition(
    task_patterns=[(MatchType.CONTAINS, "summarize")]
)
result = condition.matches(
    user_message="Please summarize this",
    history_length=0
)
print(f"Pattern matches: {result}")
```

### Cost Tracking Not Working

**Problem:** Cost-based rules aren't activating.

**Solutions:**

1. **Verify tracker is connected**:

```python
router = ModelRouter(
    rules=rules,
    default_model="gpt-4o",
    cost_tracker=tracker  # Must be provided!
)
```

2. **Check database permissions**:

```bash
ls -la ~/.nexus/routing_costs.db
# Should be readable/writable
```

3. **Verify usage is being recorded**:

```python
tracker = CostTracker(db_path)

# Record a test entry
cost = tracker.record_usage(
    session_id="test",
    model="gpt-4o",
    input_tokens=100,
    output_tokens=50
)
print(f"Recorded cost: ${cost}")

# Check if it's retrievable
retrieved = tracker.get_cost(window="day")
print(f"Daily cost: ${retrieved}")
```

4. **Check model pricing**:

```python
from nexus.usage_pricing import lookup_pricing

pricing = lookup_pricing("gpt-4o")
if pricing:
    print(f"Input: ${pricing.input_per_million}/M tokens")
    print(f"Output: ${pricing.output_per_million}/M tokens")
else:
    print("No pricing data for this model")
```

### Wrong Model Selected

**Problem:** The router picks an unexpected model.

**Solutions:**

1. **Check rule priority**: The first matching rule wins.

```python
# Higher priority rules are evaluated first
rules = [
    RoutingRule(name="rule-a", priority=100, ...),  # Checked first
    RoutingRule(name="rule-b", priority=50, ...),   # Checked second
    RoutingRule(name="rule-c", priority=10, ...)    # Checked last
]
```

2. **Verify fallback model**:

```python
# In config.toml
[routing.fallback]
model = "expected-fallback-model"

# Or in code
router = ModelRouter(
    rules=rules,
    default_model="expected-default-model"
)
```

3. **Check enabled status**:

```python
# Disabled rules don't participate
RoutingRule(
    name="my-rule",
    model="gpt-4o",
    condition=condition,
    priority=100,
    enabled=False  # <-- Rule won't match!
)
```

### Regex Patterns Not Matching

**Problem:** Regex patterns don't work as expected.

**Solutions:**

1. **Escape backslashes** in TOML config:

```toml
# Wrong (TOML interprets \b as escape sequence)
message = "\bfunction\b"

# Correct (double backslash in TOML)
message = "\\bfunction\\b"
```

2. **Test regex patterns** in Python:

```python
import re

pattern = r"\bfunction\b"
text = "write a function"

if re.search(pattern, text, re.IGNORECASE):
    print("Pattern matches!")
```

3. **Check for regex errors**:

```python
# Invalid regex is silently ignored
pattern = "[invalid(regex"  # Won't match anything

# Test regex validity
try:
    re.compile(pattern)
    print("Valid regex")
except re.error as e:
    print(f"Invalid regex: {e}")
```

### Time-Based Rules Not Working

**Problem:** Time-based routing isn't activating at the expected times.

**Solutions:**

1. **Verify timezone**: All times are in **UTC**, not local time.

```python
from datetime import datetime

# Check current UTC time
print(f"Current UTC time: {datetime.utcnow()}")

# Your rule uses UTC hours
time_range=(time(9, 0), time(17, 0))  # 9 AM - 5 PM UTC
```

2. **Test time ranges crossing midnight**:

```python
# Night hours: 10 PM - 6 AM
condition = RuleCondition(
    time_range=(time(22, 0), time(6, 0))
)

# This matches if current_time >= 22:00 OR current_time <= 06:00
```

3. **Check day of week** (0=Monday, 6=Sunday):

```python
# Weekdays
condition = RuleCondition(
    days_of_week=[0, 1, 2, 3, 4]  # Mon-Fri
)

# Weekend
condition = RuleCondition(
    days_of_week=[5, 6]  # Sat-Sun
)
```

## Integration

### Integration with Nexus

The routing system integrates with Nexus at the turn-launch level:

**Server-side routing** (`server/services/turn_launcher.py`):

```python
from nexus.routing import ModelRouter, RoutingContext

# Create routing context from turn request
context = RoutingContext(
    message=user_message,
    session_id=session_id,
    project_id=project_id,
    has_attachments=bool(attachments),
    attachment_types=[a.kind for a in attachments],
    history_length=len(history),
    surface=surface  # "web", "chrome", etc.
)

# Select model using config-based rules
router = ModelRouter(rules=[], default_model=default_model)
model, matched_rule = router.select_model(context, default_model)

# Log the decision
if matched_rule:
    log.info(f"Routing rule '{matched_rule}' selected: {model}")
else:
    log.info(f"No routing rule matched, using default: {model}")

# Use selected model for the turn
turn_runner = ChatTurnRunner(model=model, ...)
```

**Config loading** (`config_file.py`):

```python
# Routing config is loaded from ~/.nexus/config.toml
cfg = load_cached()

# Access routing settings
mode = cfg.routing.mode  # "manual" or "user-defined"
rules = cfg.routing.rules  # List of routing rules
fallback = cfg.routing.fallback.model  # Fallback model
```

**Cost tracking** (`session_store.py`):

```python
from nexus.routing import CostTracker

# Initialize tracker with sessions database
tracker = CostTracker(db_path=nexus_home / "routing_costs.db")

# Record usage after each turn
cost = tracker.record_usage(
    session_id=session_id,
    model=model,
    input_tokens=input_tokens,
    output_tokens=output_tokens
)
```

### API Endpoints

**POST /routing/test**

Preview the routing decision for a message without executing a turn. Runs the real pipeline (rules + auto engine), so the preview can never drift from what turns actually do:

```bash
curl -X POST http://localhost:18989/routing/test \
  -H "Content-Type: application/json" \
  -d '{"message": "Summarize this document"}'

# Response:
{
  "mode": "auto",
  "model": "gpt-4o-mini",
  "matched_rule": null,
  "signal": "quick",
  "reason": "quick turn → gpt-4o-mini",
  "routed": true
}
```

**GET /routing/rules**

List all configured routing rules:

```bash
curl http://localhost:18989/routing/rules

# Response:
{
  "mode": "user-defined",
  "rules": [
    {
      "name": "vision-tasks",
      "model": "openai/gpt-4o",
      "priority": 100,
      "enabled": true,
      "match": {"has_attachments": true}
    }
  ],
  "fallback": {
    "model": "anthropic/claude-sonnet-4"
  }
}
```

**PATCH /routing/rules/{name}**

Update a routing rule:

```bash
curl -X PATCH http://localhost:18989/routing/rules/vision-tasks \
  -H "Content-Type: application/json" \
  -d '{
    "enabled": false
  }'
```

### Database Schema

The `CostTracker` maintains a SQLite database with the following schema:

```sql
CREATE TABLE cost_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model TEXT NOT NULL,
    session_id TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cost_usd REAL,
    timestamp TEXT NOT NULL
);

CREATE INDEX idx_model_timestamp ON cost_entries(model, timestamp);
CREATE INDEX idx_session_timestamp ON cost_entries(session_id, timestamp);
```

**Fields:**

- `model`: Model identifier (e.g., "gpt-4o", "claude-sonnet-4")
- `session_id`: Session ID this usage belongs to
- `input_tokens`: Number of input tokens consumed
- `output_tokens`: Number of output tokens generated
- `cost_usd`: Estimated cost in USD (NULL if pricing unknown)
- `timestamp`: ISO 8601 timestamp of the usage

### Custom Routing Logic

You can extend the routing system with custom logic:

```python
from nexus.routing import ModelRouter, RoutingRule, RuleCondition, MatchType

class CustomRouter(ModelRouter):
    """Extended router with custom business logic."""
    
    def route(self, *, user_message: str, **kwargs) -> str:
        """Route with custom pre-processing."""
        
        # Custom logic: Check user tier
        user_tier = kwargs.get("metadata", {}).get("user_tier")
        if user_tier == "premium":
            return "claude-opus-4"  # Premium users get best model
        
        # Fall back to standard routing
        return super().route(user_message=user_message, **kwargs)
    
    def select_model(self, context, default_model=""):
        """Route with custom post-processing."""
        
        # Standard routing
        model, rule = super().select_model(context, default_model)
        
        # Custom override: Force specific model for a bot
        if context.project_id == "special-bot":
            return "custom-model", "special-bot-override"
        
        return model, rule
```

---

## Examples

### Example 1: Cost-Optimized Routing

Minimize costs while maintaining quality for complex tasks:

```python
from nexus.routing import ModelRouter

router = ModelRouter.create_cost_optimized(
    cheap_model="gpt-4o-mini",
    expensive_model="gpt-4o",
    daily_budget=10.0,
    cost_db_path="~/.nexus/routing_costs.db"
)

# Simple query -> gpt-4o-mini
model = router.route(user_message="What is Python?")

# Complex task (under budget) -> gpt-4o
model = router.route(user_message="Implement a binary search tree in Python")

# Complex task (over 50% budget) -> gpt-4o-mini (budget protection)
model = router.route(user_message="Debug this async code")
```

### Example 2: Time-Based Routing

Fast model during work hours, quality model off-hours:

```python
from datetime import time
from nexus.routing import ModelRouter

router = ModelRouter.create_time_optimized(
    fast_model="gpt-4o",
    quality_model="claude-opus-4",
    work_hours_start=time(9, 0),
    work_hours_end=time(17, 0)
)

# Weekday at 10 AM -> gpt-4o (work hours)
model = router.route(user_message="Explain this code")

# Weekday at 8 PM -> claude-opus-4 (off-hours)
model = router.route(user_message="Write a detailed analysis")

# Saturday -> claude-opus-4 (weekend, off-hours)
model = router.route(user_message="Help me plan this feature")
```

### Example 3: Multi-Tier Routing

Combine vision, cost, task, and time routing:

```python
from datetime import time
from nexus.routing import ModelRouter, RoutingRule, RuleCondition, MatchType

rules = [
    # Tier 1: Vision always uses GPT-4o (highest priority)
    RoutingRule(
        name="vision-tasks",
        model="gpt-4o",
        condition=RuleCondition(has_attachments=True),
        priority=100
    ),
    
    # Tier 2: Budget protection (high priority)
    RoutingRule(
        name="budget-limit",
        model="gpt-4o-mini",
        condition=RuleCondition(
            max_cost=8.0,
            cost_window="day"
        ),
        priority=80
    ),
    
    # Tier 3: Work hours fast model (medium priority)
    RoutingRule(
        name="work-hours",
        model="gpt-4o",
        condition=RuleCondition(
            time_range=(time(9, 0), time(17, 0)),
            days_of_week=[0, 1, 2, 3, 4]
        ),
        priority=50
    ),
    
    # Tier 4: Coding tasks (medium priority)
    RoutingRule(
        name="coding-tasks",
        model="claude-sonnet-4",
        condition=RuleCondition(
            task_patterns=ModelRouter.CODING_PATTERNS
        ),
        priority=40
    ),
    
    # Tier 5: Simple queries (low priority)
    RoutingRule(
        name="simple-queries",
        model="gpt-4o-mini",
        condition=RuleCondition(
            task_patterns=ModelRouter.SIMPLE_PATTERNS
        ),
        priority=10
    )
]

router = ModelRouter(
    rules=rules,
    default_model="claude-opus-4",  # Off-hours quality default
    cost_tracker=tracker
)
```

### Example 4: Bot-Specific Routing

Different routing for different bots:

```toml
# In config.toml

[[routing.rules]]
name = "research-bot-quality"
model = "claude-opus-4"
priority = 100
enabled = true

[routing.rules.match]
project_id = "research-bot"

[[routing.rules]]
name = "support-bot-fast"
model = "gpt-4o-mini"
priority = 100
enabled = true

[routing.rules.match]
project_id = "support-bot"
```

---

## Summary

The Nexus model routing system provides flexible, intelligent model selection based on:

- **Rules**: Priority-ordered conditions that route to specific models
- **Context**: Message content, attachments, conversation state, time, and costs
- **Patterns**: Pre-defined and custom text patterns for task detection
- **Cost tracking**: SQLite-backed usage and cost aggregation
- **Factory methods**: Pre-built routers for common patterns (cost-optimized, time-optimized)
- **Fallback**: Always has a safe default when no rules match

The system integrates seamlessly with Nexus's turn execution pipeline and can be configured via `config.toml` or the Python API.

For more examples, see [docs/routing-config-examples.md](routing-config-examples.md).
