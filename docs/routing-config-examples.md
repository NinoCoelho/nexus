# Routing Configuration Examples

This document provides examples of how to configure model routing in `~/.nexus/config.toml`.

## Routing Modes

The routing system supports three modes:

- **`manual`** (default): Always use `agent.default_model`; routing rules are ignored
- **`user-defined`**: Evaluate routing rules in priority order; fall back to default or specified fallback model
- **`auto`**: Automatic routing based on model capabilities (future feature)

## Basic Configuration

### Manual Mode (Default)

```toml
[routing]
mode = "manual"
```

In manual mode, the system always uses `agent.default_model` regardless of any defined rules.

### User-Defined Mode with Rules

```toml
[routing]
mode = "user-defined"

# Vision-capable requests route to GPT-4o
[[routing.rules]]
name = "vision-router"
model = "openai/gpt-4o"
priority = 100
enabled = true

[routing.rules.match]
has_image = true

# Short, simple queries route to a fast model
[[routing.rules]]
name = "fast-router"
model = "openai/gpt-4o-mini"
priority = 50
enabled = true

[routing.rules.match]
short = true
simple = true

# Fallback for when no rules match
[routing.fallback]
model = "anthropic/claude-3-5-sonnet"
```

## Rule Evaluation

Rules are evaluated in **priority order** (highest first). The first rule whose `match` criteria are **all** satisfied selects the model for that turn.

### Priority

- Higher priority values are evaluated first
- Ties are broken by definition order in the config file
- Default priority is 0

### Match Criteria

The `match` field is a dictionary of key-value pairs. All specified criteria must be satisfied for the rule to match. An empty `match = {}` matches all requests.

**Note**: The specific match keys supported depend on the routing implementation. Common keys might include:

- `has_image`: Boolean indicating if the turn includes an image attachment
- `short`: Boolean for short queries
- `language`: String for detected language
- `tool_required`: Boolean if specific tools are needed

### Enabled Flag

Disabled rules (`enabled = false`) are skipped during evaluation but remain in the config for easy toggling.

## Complete Example

```toml
[agent]
default_model = "anthropic/claude-3-5-sonnet"

[routing]
mode = "user-defined"

# High priority: Vision tasks
[[routing.rules]]
name = "vision-tasks"
model = "openai/gpt-4o"
priority = 100
enabled = true

[routing.rules.match]
has_image = true

# Medium priority: Code generation
[[routing.rules]]
name = "code-tasks"
model = "anthropic/claude-3-5-sonnet"
priority = 50
enabled = true

[routing.rules.match]
code_generation = true

# Low priority: Simple queries
[[routing.rules]]
name = "simple-queries"
model = "openai/gpt-4o-mini"
priority = 10
enabled = true

[routing.rules.match]
short = true

# Disabled rule (kept for reference)
[[routing.rules]]
name = "experimental-router"
model = "test/experimental-model"
priority = 25
enabled = false

[routing.rules.match]
experimental = true

# Fallback when no rules match
[routing.fallback]
model = "anthropic/claude-3-5-sonnet"
```

## Migration from Old Config

If you have an older config without a `[routing]` section, it will automatically use `mode = "manual"` with no rules, maintaining the existing behavior where `agent.default_model` is always used.

## Round-Trip Compatibility

The routing configuration fully supports round-trip serialization:

1. Load config from `~/.nexus/config.toml`
2. Modify routing settings in memory or via API
3. Save config back to disk
4. Load again - all routing settings are preserved

Empty or default values are serialized to maintain explicit configuration state.
