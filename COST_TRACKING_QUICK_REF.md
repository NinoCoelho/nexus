# Cost Tracking Quick Reference

## At a Glance

**Purpose**: Track LLM usage costs across sessions, bots, and time periods.

**Storage**: Two new columns in the `sessions` table:
- `input_cost REAL DEFAULT 0.0`
- `output_cost REAL DEFAULT 0.0`

**Migration**: Automatic, idempotent, safe (runs on first initialization).

## Quick Start

### 1. Update a Turn to Track Costs

```python
# Replace this:
store.bump_usage(session_id, model=model, input_tokens=1000, output_tokens=500)

# With this:
store.bump_usage_with_cost(session_id, model=model, input_tokens=1000, output_tokens=500)
# Returns: (input_cost, output_cost) in USD
```

### 2. Query Session Cost

```python
from nexus.cost_tracker import CostTracker

tracker = CostTracker(store._db_path)
cost = tracker.get_session_cost(session_id)

print(f"Total: ${cost.total_cost:.4f}")
print(f"Input: ${cost.input_cost:.4f} ({cost.input_tokens} tokens)")
print(f"Output: ${cost.output_cost:.4f} ({cost.output_tokens} tokens)")
```

### 3. Get Bot Costs

```python
bot_cost = tracker.get_bot_cost(project_id)
print(f"{bot_cost.project_id}: ${bot_cost.total_cost:.2f} ({bot_cost.session_count} sessions)")
```

### 4. Time-Based Breakdown

```python
# Daily
for day in tracker.get_daily_cost(days=30):
    print(f"{day.period}: ${day.total_cost:.4f}")

# Monthly
for month in tracker.get_monthly_cost(months=12):
    print(f"{month.period}: ${month.total_cost:.2f}")
```

### 5. Top Spenders

```python
for session in tracker.get_top_sessions_by_cost(limit=10):
    print(f"{session.session_id}: ${session.total_cost:.4f}")
```

## REST API Endpoints

```bash
GET /costs/session/{id}        # Single session cost
GET /costs/bot/{id}            # Bot total cost
GET /costs/bots                # All bots costs
GET /costs/daily?days=30       # Daily breakdown
GET /costs/monthly?months=12   # Monthly breakdown
GET /costs/total               # Grand total
GET /costs/top-sessions?limit=10  # Most expensive
```

## Pricing Examples

| Model | Input ($/1M tokens) | Output ($/1M tokens) | Example Cost |
|-------|---------------------|----------------------|--------------|
| gpt-4o | $2.50 | $10.00 | 1K in + 500 out = $0.0075 |
| gpt-4o-mini | $0.15 | $0.60 | 1K in + 500 out = $0.00045 |
| claude-sonnet-4 | $3.00 | $15.00 | 1K in + 500 out = $0.0105 |
| claude-haiku-4 | $0.80 | $4.00 | 1K in + 500 out = $0.0028 |

Full pricing table: `agent/src/nexus/usage_pricing.py`

## Files Changed

| File | Change |
|------|--------|
| `cost_tracker.py` | ✨ New - Core tracking class |
| `routes/costs.py` | ✨ New - REST API |
| `test_cost_tracker.py` | ✨ New - Test suite |
| `session_store/schema.py` | ➕ Added `_ensure_cost_columns()` |
| `session_store/store.py` | ➕ Added `bump_usage_with_cost()` |

## Common Patterns

### Backward Compatible Update
```python
# Old code still works
store.bump_usage(session_id, model=model, input_tokens=100, output_tokens=50)

# New code tracks costs
input_cost, output_cost = store.bump_usage_with_cost(
    session_id, model=model, input_tokens=100, output_tokens=50
)
```

### Handle Unknown Models
```python
# Unknown models return $0 but still track tokens
input_cost, output_cost = store.bump_usage_with_cost(
    session_id, model="my-custom-model", input_tokens=1000, output_tokens=500
)
# Returns: (0.0, 0.0) - no pricing data, but tokens are tracked
```

### Filter by Bot
```python
# Get top sessions for a specific bot
top_for_bot = tracker.get_top_sessions_by_cost(limit=5, project_id="bot-123")
```

## Testing

```bash
# Run cost tracker tests
cd agent
uv run pytest tests/test_cost_tracker.py -v

# Run all tests
uv run pytest
```

## Troubleshooting

**Q: Existing sessions show $0 cost**
- A: Normal! Costs accumulate from the next turn onward.

**Q: Unknown model - what happens?**
- A: Returns $0 cost but tokens are still tracked. Add pricing to `usage_pricing.py`.

**Q: Migration failed**
- A: Check logs. Migration is non-fatal - system continues with $0 costs.

**Q: Different cost than expected**
- A: Verify model name matches pricing table (use canonical name without provider prefix).

## Need More?

- **Full docs**: `agent/src/nexus/COST_TRACKING_README.md`
- **Implementation notes**: `IMPLEMENTATION_SUMMARY.md`
- **Pricing table**: `agent/src/nexus/usage_pricing.py`
- **Tests**: `agent/tests/test_cost_tracker.py`
