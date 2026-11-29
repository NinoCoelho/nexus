"""Nexus-specific context-overflow helpers.

The chars/token selector (``_chars_per_token``) is re-exported from
:mod:`loom.overflow`. This module keeps what's nexus-specific:

* ``KNOWN_WINDOWS`` + ``known_context_window`` — the per-model context-window
  registry with family-prefix fallback matching (loom is model-agnostic).
* ``estimate_tokens`` — loom's estimator wrapped so **multipart content is
  counted**. A ``ContentPart`` carries a vault path, not bytes (the provider
  base64-encodes at request time), so the raw estimator sees a ~40-char path
  where the wire payload is ~1.6K tokens of image. Undercounting attachments
  was a silent-overflow source: the meter read green while the request
  blew the window.
* ``check_overflow`` — like loom's, but applies a fallback window when the
  model's window is unknown, so detection still runs for unconfigured models.
* The single source of truth for the budget constants
  (``OUTPUT_HEADROOM_TOKENS``, ``TOOLS_AND_SYSTEM_OVERHEAD``,
  ``DEFAULT_FALLBACK_WINDOW``) plus ``usable_tokens`` /
  ``check_message_count``.

**Do not re-declare these constants at a call site.** They used to be
duplicated across ``turn_launcher``, ``_builder``, ``compact`` and the
``sessions`` route with three different fallback windows and two different
headrooms, so the user-visible meter, the soft auto-compact trigger and the
hard overflow limit all described different windows. Import them from here.

See :mod:`loom.overflow` for the estimator rationale (chars/token heuristic,
dense ratio for non-ASCII / JSON).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

# ``_chars_per_token`` is both used here (multipart scoring) and re-exported
# for the historical call sites that import it from this module.
from loom.overflow import _chars_per_token
from loom.overflow import estimate_input_tokens as _loom_estimate_input_tokens

# ── budget constants (single source of truth) ──────────────────────────────
# Headroom reserved for the model's own reply. Matches the value handed to
# loom's AgentConfig (``overflow_output_headroom``) so nexus's soft
# auto-compact trigger and loom's hard overflow detection agree on how much
# of the window is actually usable.
OUTPUT_HEADROOM_TOKENS = 8192
# Conservative window for a model with no configured/known context window.
# Deliberately low: under-estimating the window makes us compact too eagerly
# (harmless), over-estimating it loses the user's turn (not harmless).
DEFAULT_FALLBACK_WINDOW = 32_000
# Hard cap on message count regardless of the token estimate — a long tail of
# small messages still costs per-message overhead and degrades recall.
DEFAULT_MAX_MESSAGES = 240
# Approximate token cost of system prompt + all tool JSON Schema definitions
# sent with every request. Floor used only before the first measurement
# (``_builder._measure_call_overhead`` replaces it once the real prompt and
# registry exist). With progressive tool disclosure the advertised set is
# ~16 tools + the hidden-tools catalog, so ~7K covers tools + prompt; without
# disclosure, measurement corrects it upward within one process.
TOOLS_AND_SYSTEM_OVERHEAD = 7_000

# Historical private aliases — kept so existing imports keep working.
_OUTPUT_HEADROOM_TOKENS = OUTPUT_HEADROOM_TOKENS
_DEFAULT_FALLBACK_WINDOW = DEFAULT_FALLBACK_WINDOW
_DEFAULT_MAX_MESSAGES = DEFAULT_MAX_MESSAGES
_TOOLS_AND_SYSTEM_OVERHEAD = TOOLS_AND_SYSTEM_OVERHEAD

# Measured replacement for the constant above, set once the tool registry and
# system prompt exist (see ``_builder.build_loom_agent``). The constant is a
# guess that under-counted reality by ~10K on a default install; budgeting
# against a guess means the remaining window is wrong in whichever direction
# the guess errs.
_measured_overhead: int | None = None


def set_measured_overhead(tokens: int) -> None:
    """Record the real system-prompt + tool-schema cost, in tokens."""
    global _measured_overhead
    if tokens and tokens > 0:
        _measured_overhead = int(tokens)


def invalidate_measured_overhead() -> None:
    """Forget the measurement — call when the tool set or skills change."""
    global _measured_overhead
    _measured_overhead = None


def tools_and_system_overhead() -> int:
    """Per-call overhead to budget against: measured if known, else the floor.

    Prefer this over reading ``TOOLS_AND_SYSTEM_OVERHEAD`` directly.
    """
    return _measured_overhead if _measured_overhead else TOOLS_AND_SYSTEM_OVERHEAD


# ── attachment accounting ──────────────────────────────────────────────────
# Per-attachment token surcharge, by ContentPart kind. These are deliberate
# over-estimates: a 1024px image lands ~1.1-1.6K tokens on Claude/GPT, and
# the cost of over-counting is an earlier compaction, while the cost of
# under-counting is a dead turn.
ATTACHMENT_TOKEN_COST: dict[str, int] = {
    "image": 1_600,
    "audio": 2_000,
    "document": 3_000,
}
_DEFAULT_ATTACHMENT_COST = 1_600


def _flatten_multipart(content: Any) -> tuple[Any, int]:
    """Return ``(text_only_content, attachment_token_surcharge)``.

    Non-list content passes through untouched with no surcharge. A
    ``list[ContentPart]`` collapses to its concatenated text parts, and each
    non-text part contributes its per-kind token cost.
    """
    if not isinstance(content, list):
        return content, 0
    texts: list[str] = []
    surcharge = 0
    for part in content:
        kind = getattr(part, "kind", None)
        if kind is None and isinstance(part, dict):
            kind = part.get("kind")
        if kind == "text":
            text = getattr(part, "text", None)
            if text is None and isinstance(part, dict):
                text = part.get("text")
            if text:
                texts.append(str(text))
            continue
        surcharge += ATTACHMENT_TOKEN_COST.get(
            str(kind), _DEFAULT_ATTACHMENT_COST
        )
    return ("\n".join(texts) if texts else ""), surcharge


def estimate_attachment_tokens(messages: Iterable[Any]) -> int:
    """Total attachment-only token surcharge across ``messages``."""
    total = 0
    for msg in messages:
        _, surcharge = _flatten_multipart(getattr(msg, "content", None))
        total += surcharge
    return total


# Loom's estimator adds a small fixed per-message overhead on top of the
# chars/token division; mirrored here for the messages we score ourselves so
# the two paths stay comparable.
_PER_MESSAGE_OVERHEAD = 4


def _estimate_multipart_message(content: list[Any]) -> int:
    """Token estimate for one multipart message, attachments included.

    Scored locally rather than by handing loom a substitute object: loom's
    estimator is free to read any attribute of the messages it is given, and
    a stand-in that merely looks message-shaped would be a latent
    AttributeError. Flattening here keeps the contract to "loom only ever
    sees the real messages".
    """
    flat, surcharge = _flatten_multipart(content)
    text = flat if isinstance(flat, str) else ""
    if text:
        surcharge += len(text) // _chars_per_token(text)
    return surcharge + _PER_MESSAGE_OVERHEAD


def estimate_tokens(messages: Iterable[Any]) -> int:
    """Estimated input tokens for ``messages``, attachments included.

    Single-part (string) bodies go to loom's canonical estimator untouched.
    Multipart bodies are scored here, because their real cost is the
    base64-encoded attachment the provider builds at request time, not the
    short vault path stored in history.
    """
    plain: list[Any] = []
    multipart_total = 0
    for msg in messages:
        content = getattr(msg, "content", None)
        if isinstance(content, list):
            multipart_total += _estimate_multipart_message(content)
        else:
            plain.append(msg)
    if not plain:
        return multipart_total
    return _loom_estimate_input_tokens(plain) + multipart_total


KNOWN_WINDOWS: dict[str, int] = {
    # Anthropic
    "claude-opus-4-1": 200_000,
    "claude-opus-4-5": 200_000,
    "claude-opus-4": 200_000,
    "claude-sonnet-4-5": 200_000,
    "claude-sonnet-4-20250514": 200_000,
    "claude-sonnet-4": 200_000,
    "claude-haiku-4-5": 200_000,
    "claude-3.5-sonnet": 200_000,
    "claude-3.7-sonnet": 200_000,
    "claude-3-5-haiku": 200_000,
    # OpenAI
    "gpt-5.1": 400_000,
    "gpt-5-mini": 400_000,
    "gpt-5": 400_000,
    "gpt-4.1-mini": 1_047_576,
    "gpt-4.1-nano": 1_047_576,
    "gpt-4.1": 1_047_576,
    "gpt-4o-mini": 128_000,
    "gpt-4o": 128_000,
    "o4-mini": 200_000,
    "o3-mini": 200_000,
    "o3": 200_000,
    # Google
    "gemini-3-pro": 1_048_576,
    "gemini-3": 1_048_576,
    "gemini-2.5-flash": 1_048_576,
    "gemini-2.5-pro": 1_048_576,
    "gemini-2.0-flash": 1_048_576,
    # Others
    "glm-4.7": 128_000,
    "glm-5.1": 200_000,
    "glm-5": 200_000,
    "deepseek-r1": 128_000,
    "deepseek-chat": 128_000,
    "qwen3": 128_000,
    "kimi-k2": 128_000,
    "mistral-large": 128_000,
    "llama-4": 128_000,
    "nexus": 200_000,
}

# Family fallbacks, applied only when no KNOWN_WINDOWS entry matches. Keyed by
# a tuple of substrings that must ALL appear in the model name. Ordered
# most-specific first. This is what stops a model released after this file was
# written from silently collapsing to the 32K fallback — the registry can't
# know every id, but it can recognize a family.
_FAMILY_WINDOWS: tuple[tuple[tuple[str, ...], int], ...] = (
    (("claude", "opus"), 200_000),
    (("claude", "sonnet"), 200_000),
    (("claude", "haiku"), 200_000),
    (("claude",), 200_000),
    (("gemini",), 1_048_576),
    (("gpt-5",), 400_000),
    (("gpt-4.1",), 1_047_576),
    (("gpt-4",), 128_000),
    (("deepseek",), 128_000),
    (("qwen",), 128_000),
    (("glm",), 128_000),
    (("llama",), 128_000),
    (("mistral",), 128_000),
    (("mixtral",), 32_000),
)


def known_context_window(model: str) -> int:
    """Best-known context window for ``model``, or 0 when unrecognized.

    Resolution order: exact id, longest matching registry key, discovered
    live values from local servers (LM Studio, see
    :mod:`nexus.agent.discovered_windows`), then family prefix. Callers
    should treat 0 as "apply ``DEFAULT_FALLBACK_WINDOW``" rather than "skip
    the check" — skipping is how an unknown model ended up with no
    protection at all.
    """
    if not model:
        return 0
    name = model.split("/")[-1].strip().lower()
    exact = KNOWN_WINDOWS.get(name, 0)
    if exact:
        return exact
    # Longest key first so "gpt-4.1-mini" doesn't match the shorter "gpt-4.1".
    for key in sorted(KNOWN_WINDOWS, key=len, reverse=True):
        if key in name:
            return KNOWN_WINDOWS[key]
    # A live local server's reported window beats a family guess (LM Studio
    # knows the model is 256K; the family table only guesses 128K for
    # unknown families).
    from ..discovered_windows import lookup as _discovered_lookup

    discovered = _discovered_lookup(name)
    if discovered:
        return discovered
    for needles, window in _FAMILY_WINDOWS:
        if all(n in name for n in needles):
            return window
    return 0


def effective_context_window(model: str, configured: int = 0) -> int:
    """Window to budget against: configured value, else known, else fallback.

    Never returns 0 — the caller always gets a usable number, which is what
    lets every gate run instead of silently disabling itself.
    """
    if configured and configured > 0:
        return int(configured)
    known = known_context_window(model)
    return known if known > 0 else DEFAULT_FALLBACK_WINDOW


# ── output-cap registry (output-side twin of the window registry) ──────────
# When nothing is configured, the request previously carried no ``max_tokens``
# at all and the *server* picked the cap — 4096 hardcoded in the MLX/Anthropic
# providers, or the OpenAI-compat host's own default (LM Studio: ~1024). Long
# replies then died with ``stop_reason=length`` and the user saw a technical
# truncation banner. The fix is to always send an explicit, as-large-as-safe
# cap: the model family's real output ceiling, clamped to what the window
# actually reserves for a reply (see ``smart_output_cap``).
#
# Conservative floors: an over-cap request is a hard 400 on strict APIs, an
# under-cap request is merely a shorter reply (and auto-continue now recovers
# those invisibly). Learned ceilings from "max_tokens too large" 400s
# (``llm/max_output.py``) correct wrong guesses over time.
KNOWN_MAX_OUTPUT: dict[str, int] = {
    # Anthropic
    "claude-opus-4-1": 32_000,
    "claude-opus-4-5": 64_000,
    "claude-opus-4": 32_000,
    "claude-sonnet-4-5": 64_000,
    "claude-sonnet-4": 64_000,
    "claude-haiku-4-5": 64_000,
    "claude-3.7-sonnet": 64_000,
    "claude-3.5-sonnet": 8_192,
    "claude-3-5-haiku": 8_192,
    # OpenAI
    "gpt-5.1": 128_000,
    "gpt-5-mini": 128_000,
    "gpt-5": 128_000,
    "gpt-4.1-mini": 32_768,
    "gpt-4.1-nano": 32_768,
    "gpt-4.1": 32_768,
    "gpt-4o-mini": 16_384,
    "gpt-4o": 16_384,
    "o4-mini": 100_000,
    "o3-mini": 100_000,
    "o3": 100_000,
    # Google
    "gemini-3-pro": 64_000,
    "gemini-3": 64_000,
    "gemini-2.5-flash": 65_536,
    "gemini-2.5-pro": 65_536,
    "gemini-2.0-flash": 8_192,
    # Others
    "glm-4.7": 16_384,
    "glm-5.1": 32_768,
    "glm-5": 32_768,
    "deepseek-r1": 8_192,
    "deepseek-chat": 8_192,
    "qwen3": 16_384,
    "kimi-k2": 8_192,
    "mistral-large": 8_192,
    "llama-4": 8_192,
    "nexus": 16_384,
}

# Family fallbacks, same discipline as ``_FAMILY_WINDOWS``: ordered
# most-specific first, needles must ALL appear in the (lowercased) name.
_FAMILY_MAX_OUTPUT: tuple[tuple[tuple[str, ...], int], ...] = (
    (("claude", "3-7"), 64_000),
    (("claude", "3.7"), 64_000),
    (("claude", "3-5"), 8_192),
    (("claude", "3.5"), 8_192),
    (("claude", "3"), 4_096),  # 3.0 haiku/opus cap at 4096
    (("claude",), 32_000),  # 4.x floor (3.7/4.x go higher; floor is safe)
    (("gemini", "3"), 64_000),
    (("gemini",), 8_192),
    (("gpt-5",), 128_000),
    (("gpt-4.1",), 32_768),
    (("gpt-4o",), 16_384),
    (("gpt-4",), 8_192),
    (("gpt",), 16_384),
    (("o3",), 100_000),
    (("o4",), 100_000),
    (("deepseek",), 8_192),
    (("qwen",), 16_384),
    (("glm",), 16_384),
    (("kimi",), 8_192),
    (("llama",), 8_192),
    (("mistral",), 8_192),
    (("mixtral",), 8_192),
)

# Cap assumed for a model the registry doesn't recognize at all. Covers most
# server-side defaults (the failure mode this registry exists for) without
# risking a "max_tokens too large" 400 on unknown strict APIs.
DEFAULT_MAX_OUTPUT_TOKENS = 8_192


def known_max_output(model: str) -> int:
    """Best-known output-token ceiling for ``model``, or 0 when unrecognized.

    Same resolution shape as :func:`known_context_window`: exact id first,
    then longest matching registry key, then family prefix.
    """
    if not model:
        return 0
    name = model.split("/")[-1].strip().lower()
    exact = KNOWN_MAX_OUTPUT.get(name, 0)
    if exact:
        return exact
    for key in sorted(KNOWN_MAX_OUTPUT, key=len, reverse=True):
        if key in name:
            return KNOWN_MAX_OUTPUT[key]
    for needles, cap in _FAMILY_MAX_OUTPUT:
        if all(n in name for n in needles):
            return cap
    return 0


def smart_output_cap(model: str, configured_window: int = 0) -> int:
    """Computed output cap for a model with nothing explicitly configured.

    ``min(family ceiling, window-derived bound)``. The bound is the room the
    overflow budget already reserves for a reply (headroom + tool overhead):
    compaction and ``hard_trim`` guarantee input ≤ window − bound, so
    ``input + cap ≤ window`` holds for *any* conversation state — the strict
    server-side check (``max_tokens + prompt ≤ context``) can never fire.
    Local servers don't run that check, and for them the bound is simply a
    generous reply size. Never returns below 1024.
    """
    family = known_max_output(model)
    cap = family if family > 0 else DEFAULT_MAX_OUTPUT_TOKENS
    # The bound is the room the overflow budget already reserves for a reply
    # (headroom + tool overhead): compaction and ``hard_trim`` guarantee
    # input ≤ window − bound for normal windows, so the strict server-side
    # check (``max_tokens + prompt ≤ context``) can never fire. Tiny
    # configured windows (small local GGUFs) additionally clamp to half the
    # window — generous enough to write, small enough not to swallow the
    # prompt. Local servers tolerate over-asks either way; strict APIs are
    # protected by the family caps and the learned ceilings.
    bound = OUTPUT_HEADROOM_TOKENS + tools_and_system_overhead()
    window = effective_context_window(model, configured_window)
    return max(1_024, min(cap, bound, max(window // 2, 1_024)))


def resolved_output_cap(cfg: Any | None, model_id: str | None) -> int:
    """Full resolution order for the per-call ``max_tokens``.

    Explicit per-model entry > explicit ``[agent].default_max_output_tokens``
    > computed :func:`smart_output_cap`. The one place that knows the order —
    the agent builder and the truncation telemetry both call this.
    """
    agent_cfg = getattr(cfg, "agent", None) if cfg else None
    configured_window = 0
    if model_id:
        for entry in getattr(cfg, "models", None) or []:
            if getattr(entry, "id", None) == model_id or getattr(entry, "model_name", None) == model_id:
                v = int(getattr(entry, "max_output_tokens", 0) or 0)
                if v > 0:
                    return v
                configured_window = int(getattr(entry, "context_window", 0) or 0)
                break
    g = int(getattr(agent_cfg, "default_max_output_tokens", 0) or 0)
    if g > 0:
        return g
    return smart_output_cap(model_id or "", configured_window)


def usable_tokens(
    context_window: int,
    *,
    output_headroom: int = OUTPUT_HEADROOM_TOKENS,
    tools_overhead: int | None = None,
) -> int:
    """Tokens available for conversation history, after reply + tool overhead.

    ``tools_overhead`` defaults to the measured value when one is available
    (see :func:`tools_and_system_overhead`).
    """
    window = context_window if context_window > 0 else DEFAULT_FALLBACK_WINDOW
    overhead = (
        tools_and_system_overhead() if tools_overhead is None else tools_overhead
    )
    return max(0, window - output_headroom - overhead)


@dataclass
class OverflowCheck:
    overflowed: bool
    estimated_input_tokens: int
    context_window: int
    headroom: int
    detail: str | None = None


def check_overflow(
    messages: Iterable[Any],
    *,
    context_window: int,
    output_headroom: int = OUTPUT_HEADROOM_TOKENS,
    tools_overhead: int | None = None,
) -> OverflowCheck:
    est = estimate_tokens(messages)
    effective_window = context_window if context_window > 0 else DEFAULT_FALLBACK_WINDOW
    budget = usable_tokens(
        effective_window, output_headroom=output_headroom, tools_overhead=tools_overhead
    )
    if est <= budget:
        return OverflowCheck(False, est, context_window, output_headroom)
    pct = est * 100 // max(1, effective_window)
    window_label = (
        f"{context_window:,}" if context_window > 0 else f"{DEFAULT_FALLBACK_WINDOW:,} (fallback)"
    )
    detail = (
        f"Conversation is too large for this model: ~{est:,} input tokens "
        f"vs. {window_label} window ({pct}% of capacity, no room for a "
        f"reply). Compact the history or start a new session."
    )
    return OverflowCheck(True, est, context_window, output_headroom, detail)


def check_message_count(
    messages: Iterable[Any],
    limit: int = DEFAULT_MAX_MESSAGES,
) -> bool:
    """True when ``messages`` exceeds ``limit`` entries.

    Used as an extra compaction *trigger* (not an error): a history of many
    small messages can stay under the token budget while still carrying
    hundreds of stale turns that degrade recall.
    """
    if limit <= 0:
        return False
    n = 0
    for _ in messages:
        n += 1
        if n > limit:
            return True
    return False


def recent_k_for_window(context_window: int) -> int:
    """Verbatim working-set size to keep, scaled to the model's window.

    A fixed 20 messages is simultaneously too many for a 32K model and
    needlessly few for a 1M one. Roughly one message per 4K of usable window,
    clamped to a sane band.
    """
    usable = usable_tokens(context_window)
    return max(12, min(60, usable // 4_000))
