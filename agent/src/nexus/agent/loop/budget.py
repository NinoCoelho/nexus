"""Per-turn tool-result token budget enforcement.

After each tool result is appended to the agent loop's working_messages,
the loop checks cumulative tool-result tokens against a configurable
threshold. If exceeded, a system hint is injected telling the agent to
synthesize with what it has instead of calling more tools.

This prevents any single tool (or combination of tools) from overpopulating
the context window between LLM iterations.
"""

from __future__ import annotations

from dataclasses import dataclass, field


DEFAULT_TOOL_BUDGET_TOKENS = 15_000
DEFAULT_MAX_SCRAPE_CALLS = 3
DEFAULT_SESSION_TOOL_BUDGET_TOKENS = 50_000

# Share of the usable window a single turn's tool results may claim before the
# "synthesize now" hint fires, and the share the whole session's tool results
# may hold before compaction is forced. The configured values are ceilings for
# a large window; on a short-context model a 15K per-turn budget exceeds the
# entire budget, so the hint could only ever fire *after* the overflow it
# exists to prevent.
_TURN_TOOL_BUDGET_PCT = 40
_SESSION_TOOL_BUDGET_PCT = 80
# Never scale below this: a budget of 0 reads as "disabled" to
# ``check_tool_budget``, which would remove the guard instead of tightening it.
_MIN_SCALED_TOOL_BUDGET = 1_500


def effective_tool_budget(configured: int, usable_tokens: int, pct: int) -> int:
    """Clamp a configured tool budget to what the model's window can hold.

    Returns ``configured`` untouched when it already fits (every hosted model),
    and a window-proportional value when it does not. ``configured <= 0`` means
    the user disabled the check and is passed straight through.
    """
    if configured <= 0 or usable_tokens <= 0:
        return configured
    return min(configured, max(_MIN_SCALED_TOOL_BUDGET, usable_tokens * pct // 100))


def effective_turn_tool_budget(configured: int, usable_tokens: int) -> int:
    """Per-turn tool-result budget, clamped to the window."""
    return effective_tool_budget(configured, usable_tokens, _TURN_TOOL_BUDGET_PCT)


def effective_session_tool_budget(configured: int, usable_tokens: int) -> int:
    """Cross-turn tool-result budget, clamped to the window."""
    return effective_tool_budget(configured, usable_tokens, _SESSION_TOOL_BUDGET_PCT)


@dataclass
class BudgetCheck:
    exceeded: bool
    cumulative_tool_tokens: int
    budget: int
    call_counts: dict[str, int] = field(default_factory=dict)
    call_limit_exceeded: tuple[str, int] | None = None


def estimate_tool_result_tokens(text: str | list) -> int:
    """Estimate tokens in a single tool result.

    Uses the same heuristic as overflow.py: ~4 chars/token for ASCII,
    ~3 chars/token for dense/non-ASCII content. Multipart content
    (``list[ContentPart]`` — a tool result carrying attachments) collapses
    to its text parts plus the shared per-attachment surcharge; the
    char-scanner must never see a raw ContentPart.
    """
    surcharge = 0
    if isinstance(text, list):
        from .overflow import _flatten_multipart

        text, surcharge = _flatten_multipart(text)
    if not text:
        return surcharge
    sample = text[:512]
    non_ascii = sum(1 for c in sample if ord(c) > 127)
    ratio = 3 if (non_ascii / max(1, len(sample)) > 0.05 or sample.lstrip()[:1] in ("[", "{")) else 4
    return len(text) // ratio + surcharge


def check_tool_budget(
    cumulative_tool_tokens: int,
    new_result_text: str,
    budget: int = DEFAULT_TOOL_BUDGET_TOKENS,
    call_counts: dict[str, int] | None = None,
    tool_name: str = "",
    call_limits: dict[str, int] | None = None,
) -> BudgetCheck:
    """Check whether adding a new tool result exceeds the per-turn budget.

    Args:
        cumulative_tool_tokens: Tokens accumulated from previous tool results
            in this turn.
        new_result_text: The tool result text about to be added.
        budget: Maximum cumulative tool-result tokens for a single turn.
        call_counts: Cumulative per-tool call counts so far (modified in-place).
        tool_name: Name of the tool that produced this result.
        call_limits: Per-tool call limits, e.g. {"web_scrape": 3}.

    Returns:
        BudgetCheck with exceeded flag, updated cumulative count, and
        updated call_counts.
    """
    if call_counts is None:
        call_counts = {}
    if call_limits is None:
        call_limits = {}
    if tool_name:
        call_counts[tool_name] = call_counts.get(tool_name, 0) + 1

    new_tokens = estimate_tool_result_tokens(new_result_text)
    total = cumulative_tool_tokens + new_tokens
    token_exceeded = total > budget if budget > 0 else False

    call_limit_hit: tuple[str, int] | None = None
    if tool_name and tool_name in call_limits:
        limit = call_limits[tool_name]
        count = call_counts[tool_name]
        if count >= limit:
            call_limit_hit = (tool_name, count)

    exceeded = token_exceeded or call_limit_hit is not None
    return BudgetCheck(
        exceeded=exceeded,
        cumulative_tool_tokens=total,
        budget=budget,
        call_counts=call_counts,
        call_limit_exceeded=call_limit_hit,
    )


BUDGET_EXCEEDED_HINT = (
    "\n\n[CRITICAL: Tool budget reached — cumulative tool results have consumed "
    "the per-turn token allocation. You MUST NOT call any more tools this turn. "
    "Synthesize your answer immediately using only the information already "
    "available in this conversation. Do not attempt additional searches, "
    "scrapes, or API calls.]"
)


def context_pressure_hint(zone: str, remaining_tokens: int) -> str:
    """One-line directive for the current context zone, or "" when roomy.

    Only orange and red produce a hint: yellow is normal working territory and
    nagging there would spend tokens to make the model timid. The wording is
    deliberately an instruction with a number rather than a status report —
    "you have N tokens" alone tends to produce an apology and another tool
    call, which is the behaviour this is meant to stop.
    """
    if zone == "red":
        return (
            f"\n\n[CONTEXT CRITICAL: ~{remaining_tokens:,} tokens left in this "
            "window. Do NOT call another tool. Write your final answer now from "
            "what you already have. If the task is genuinely unfinished, save "
            "progress with `vault_write` and say in one sentence what remains.]"
        )
    if zone == "orange":
        return (
            f"\n\n[CONTEXT LOW: ~{remaining_tokens:,} tokens left. Stop "
            "gathering and start concluding. At most one more small tool call; "
            "prefer answering from what you have. Older detail has been "
            "compacted — recall it with `history_recall` rather than re-fetching.]"
        )
    return ""


CALL_LIMIT_EXCEEDED_HINT = (
    "\n\n[CRITICAL: Tool call limit reached — {count} {tool} calls in this turn. "
    "You MUST NOT call any more tools this turn. Synthesize your answer "
    "immediately using only the information already available. Do not attempt "
    "additional searches, scrapes, or API calls.]"
)


def estimate_session_tool_tokens(history) -> int:
    """Estimate total tool-result tokens across a session history.

    Scans for TOOL-role messages and sums estimated tokens. Used by the
    cross-turn budget check to decide whether to trigger compaction.
    """
    from ..llm.types import Role

    total = 0
    for msg in history:
        if getattr(msg, "role", None) == Role.TOOL and msg.content:
            total += estimate_tool_result_tokens(msg.content)
    return total


def should_soft_compact(
    est_tokens: int,
    usable_tokens: int,
    threshold_pct: int,
    watermark: int,
) -> bool:
    """Decide whether the soft full-context auto-compact should fire.

    Fires when the estimated input for the upcoming turn crosses
    ``threshold_pct`` percent of the usable window AND has grown ≥15% since
    the last soft compaction (hysteresis — a history parked near the
    threshold must not re-summarize on every turn). ``threshold_pct <= 0``
    disables.

    ``usable_tokens == 0`` means the fixed per-call cost already fills the
    window, i.e. maximum pressure — so it falls through to the growth check
    rather than returning False. It used to disable the trigger outright,
    which switched off the one proactive protection exactly on the
    short-context local models that needed it most (same failure shape as
    ``effective_context_window`` once returning 0 to mean "skip the check").
    """
    if threshold_pct <= 0:
        return False
    if usable_tokens > 0 and est_tokens * 100 < threshold_pct * usable_tokens:
        return False
    return est_tokens > watermark * 115 // 100
