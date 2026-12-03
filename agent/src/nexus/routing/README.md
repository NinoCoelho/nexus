# Model Routing System

The model routing system automatically selects the most appropriate model for each turn based on configurable rules.

## Configuration

Routing is configured in `~/.nexus/config.toml`:

```toml
[routing]
mode = "user-defined"  # "user-defined", "auto", or "manual"

# Rules are evaluated in priority order (higher first)
[[routing.rules]]
name = "vision-tasks"
model = "gpt-4o"
priority = 100
[routing.rules.match]
has_attachments = true
attachment_types = "image"

[[routing.rules]]
name = "quick-questions"
model = "gpt-4o-mini"
priority = 50
[routing.rules.match]
message_length = "< 100"

[[routing.rules]]
name = "coding-tasks"
model = "claude-sonnet-4"
priority = 75
[routing.rules.match]
message = "*write code*"  # Wildcard pattern

[routing.fallback]
model = "gpt-4o"  # Used when no rules match
```

## Routing Modes

- **`manual`**: Always use `agent.default_model`, ignore all routing rules
- **`user-defined`**: Evaluate routing rules; fall back to `fallback.model` or `agent.default_model`
- **`auto`**: Reserved for future automatic routing based on model capabilities

## Match Patterns

Rules match against the routing context using various patterns:

### Boolean Fields
```toml
[routing.rules.match]
has_attachments = true  # Requires attachments
```

### String Patterns
```toml
[routing.rules.match]
message = "translate*"           # Prefix match (starts with)
message = "*summary*"            # Contains match
message = "*report"              # Suffix match (ends with)
message = "^(summarize|explain)" # Regex match
```

### Numeric Comparisons
```toml
[routing.rules.match]
message_length = "< 100"    # Less than 100 characters
history_length = ">= 10"    # At least 10 messages
message_length = "!= 0"     # Not empty
```

### List Membership
```toml
[routing.rules.match]
attachment_types = "image"      # Has at least one image attachment
surface = "telegram"            # Message from Telegram
```

## Available Context Fields

- `message`: The user's message text
- `session_id`: Session ID
- `project_id`: Bot/project ID (if any)
- `has_attachments`: Whether attachments are present
- `attachment_types`: List of attachment types ("image", "audio", "document")
- `message_length`: Character count of the message
- `history_length`: Number of messages in conversation
- `surface`: Where the message came from ("web", "telegram", "chrome")

## Cost Tracking

Usage costs are automatically tracked in `~/.nexus/routing_costs.db` for analytics.

## Examples

### Cost-Optimized Routing
```toml
[[routing.rules]]
name = "quick-tasks"
model = "gpt-4o-mini"
priority = 100
[routing.rules.match]
message = "*summarize*"

[[routing.rules]]
name = "complex-analysis"
model = "gpt-4o"
priority = 50
[routing.rules.match]
message = "*analyze*"
history_length = "> 5"
```

### Surface-Based Routing
```toml
[[routing.rules]]
name = "mobile-fast"
model = "gpt-4o-mini"
priority = 100
[routing.rules.match]
surface = "ios"

[[routing.rules]]
name = "desktop-quality"
model = "claude-sonnet-4"
priority = 50
[routing.rules.match]
surface = "web"
```

### Attachment-Aware Routing
```toml
[[routing.rules]]
name = "vision-analysis"
model = "gpt-4o"
priority = 100
[routing.rules.match]
has_attachments = true
attachment_types = "image"

[[routing.rules]]
name = "audio-transcription"
model = "whisper-1"
priority = 90
[routing.rules.match]
has_attachments = true
attachment_types = "audio"
```

## Implementation

The routing system integrates into the turn execution pipeline:

1. **Context Building**: A `RoutingContext` is built from the incoming message and session
2. **Rule Evaluation**: Rules are evaluated in priority order
3. **Model Selection**: The first matching rule selects the model
4. **Cost Tracking**: After turn completion, usage is recorded for analytics

See `agent/src/nexus/routing/model_router.py` for implementation details.
