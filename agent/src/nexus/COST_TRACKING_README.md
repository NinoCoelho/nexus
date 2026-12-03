# Cost Tracking

This module provides comprehensive cost tracking for LLM usage across Nexus sessions, bots, and time periods.

## Overview

The cost tracking system consists of three main components:

1. **`cost_tracker.py`** - Core `CostTracker` class with queries and aggregations
2. **Database migration** - Adds `input_cost` and `output_cost` columns to the `sessions` table
3. **`SessionStore.bump_usage_with_cost()`** - Integration point that updates both usage and costs

## Architecture

### Database Schema

The migration adds two columns to the `sessions` table:

```sql
ALTER TABLE sessions ADD COLUMN input_cost REAL DEFAULT 0.0;
ALTER TABLE sessions ADD COLUMN output_cost REAL DEFAULT 0.0;
```

These columns store the **cumulative USD cost** for each session based on:
- Input/output token counts
- Model pricing from `usage_pricing.py`

### Cost Calculation

Costs are calculated using the existing `usage_pricing.py` module:

```python
from nexus.usage_pricing import lookup_pricing

pricing = lookup_pricing("gpt-4o")
# PricingEntry(input_per_million=2.50, output_per_million=10.00)

input_cost = (input_tokens * pricing.input_per_million) / 1_000_000
output_cost = (output_tokens * pricing.output_per_million) / 1_000_000
```

## Usage

### Updating Costs After a Turn

Replace calls to `store.bump_usage()` with `store.bump_usage_with_cost()`:

```python
# Old way (tokens only)
store.bump_usage(
    session_id,
    model="gpt-4o",
    input_tokens=1000,
    output_tokens=500,
    tool_calls=1,
)

# New way (tokens + costs)
input_cost, output_cost = store.bump_usage_with_cost(
    session_id,
    model="gpt-4o",
    input_tokens=1000,
    output_tokens=500,
    tool_calls=1,
)
# Returns: (0.0025, 0.005) in USD
```

### Querying Costs

```python
from nexus.cost_tracker import CostTracker

tracker = CostTracker(db_path)

# Get cost for a single session
cost = tracker.get_session_cost(session_id)
print(f"Session cost: ${cost.total_cost:.4f}")
print(f"  Input: ${cost.input_cost:.4f} ({cost.input_tokens} tokens)")
print(f"  Output: ${cost.output_cost:.4f} ({cost.output_tokens} tokens)")

# Get aggregated cost for a bot
bot_cost = tracker.get_bot_cost(project_id)
print(f"Bot total: ${bot_cost.total_cost:.4f} ({bot_cost.session_count} sessions)")

# Get daily breakdown
daily = tracker.get_daily_cost(days=30)
for day in daily:
    print(f"{day.period}: ${day.total_cost:.4f}")

# Get monthly breakdown
monthly = tracker.get_monthly_cost(months=12)
for month in monthly:
    print(f"{month.period}: ${month.total_cost:.4f}")

# Get total cumulative cost
total = tracker.get_total_cost()
print(f"Total lifetime cost: ${total:.2f}")

# Get most expensive sessions
top = tracker.get_top_sessions_by_cost(limit=10)
for session in top:
    print(f"{session.session_id}: ${session.total_cost:.4f}")

# Get cost breakdown for all bots
bots = tracker.get_all_bots_cost()
for bot in bots:
    print(f"{bot.project_id}: ${bot.total_cost:.4f}")
```

## REST API

The `routes/costs.py` module provides HTTP endpoints for cost queries:

```bash
# Get session cost
GET /costs/session/{session_id}

# Get bot cost
GET /costs/bot/{project_id}

# Get all bots costs
GET /costs/bots

# Get daily breakdown
GET /costs/daily?days=30

# Get monthly breakdown
GET /costs/monthly?months=12

# Get total cost
GET /costs/total

# Get top sessions
GET /costs/top-sessions?limit=10&project_id=optional
```

## Integration Points

### Where to Update Existing Code

Replace `bump_usage()` calls in these locations:

1. **`server/routes/chat.py`** - After non-streaming turns complete
2. **`server/routes/chat_stream.py`** - After streaming turns complete
3. **`server/services/chat_turn_runner.py`** - In the turn finalization
4. **`server/services/background_turn.py`** - After background turns
5. **`server/services/hitl_resume.py`** - After resumed turns
6. **`heartbeat_drivers/coordinator_sweep/driver.py`** - After coordinator sweeps

Example replacement:

```python
# Before
store.bump_usage(
    session_id,
    model=resolved_model_id,
    input_tokens=usage.get("input_tokens", 0),
    output_tokens=usage.get("output_tokens", 0),
    tool_calls=usage.get("tool_calls", 0),
)

# After
store.bump_usage_with_cost(
    session_id,
    model=resolved_model_id,
    input_tokens=usage.get("input_tokens", 0),
    output_tokens=usage.get("output_tokens", 0),
    tool_calls=usage.get("tool_calls", 0),
)
```

### Registering the Costs Router

Add to `server/app.py`:

```python
from .routes import costs

app.include_router(costs.router, tags=["costs"])
```

## Testing

Run the test suite:

```bash
uv run pytest tests/test_cost_tracker.py -v
```

Tests cover:
- Database migration
- Cost calculation accuracy
- Cumulative cost tracking
- Unknown model handling
- Aggregations (bot/daily/monthly)
- Top sessions ranking

## Migration Notes

The migration is **safe and idempotent**:
- Runs automatically on first `CostTracker` or `SessionStore` initialization
- Uses `DEFAULT 0.0` so existing sessions show $0 cost initially
- Costs are updated incrementally on the next turn for each session
- No data loss or service interruption

## Pricing Updates

Model pricing is defined in `usage_pricing.py`. To add a new model:

```python
_PRICING: dict[str, PricingEntry] = {
    # ... existing entries ...
    "new-model-name": PricingEntry(input_per_million=1.50, output_per_million=5.00),
}
```

The pricing table uses canonical model names (provider prefix stripped).

## Limitations

1. **Historical costs**: Sessions created before migration show $0 cost until their next turn
2. **Pricing accuracy**: Costs are based on hardcoded per-1M rates from public docs
3. **Cache costs**: Prompt caching costs (read/write tokens) are not yet tracked
4. **Model switching**: If a session switches models mid-history, only the latest model's pricing applies

## Future Enhancements

Potential additions:
- Cache read/write token costs (Anthropic, Bedrock)
- Per-turn cost tracking (requires new `turns` table)
- Budget alerts and limits
- Cost forecasting based on usage trends
- Export to CSV/JSON for external analytics
