"""Automatic model routing — the ``[routing] mode = "auto"`` strategy.

Deterministic, no LLM call, zero added latency: classify the turn from
cheap signals (image attachments, estimated input size, code / reasoning
patterns, brevity), then pick the best available model from the user's
configured list by capability gate + tier ranking.

Fail-open contract: :func:`select_auto_model` never raises — any error
degrades to the caller's default model. An empty candidate pool, an
unknown-window model and unresolvable signals all fall back the same way.

Heuristics ported from the retired ``nexus/model_router.py`` prototype
(``_detect_task_type`` / ``_fallback_model_for_task``), which was dead code
with zero importers. Model capabilities come from
:func:`providers.catalog.capabilities_for_model_name` (catalog + family
patterns + user tags + probe cache, union semantics) so manual ``tags``
keep winning, mirroring the vision-probe contract.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from ..agent.loop.overflow import usable_tokens
from ..providers.catalog import capabilities_for_model_name
from ..usage_pricing import estimate_cost

if TYPE_CHECKING:  # pragma: no cover - type-only, avoids import cycles
    from ..config_schema import ModelEntry
    from .cost_tracker import CostTracker

log = logging.getLogger(__name__)

AutoSignal = Literal["vision", "long_doc", "code", "reasoning", "quick", "general"]

# Rough average for history messages when estimating the total input size.
# Deliberately coarse — classification and the window gate only need
# magnitudes; the authoritative budget lives in loop/overflow.py.
_AVG_HISTORY_TOKENS = 600

# Preferred tier per signal. quick → fast; thinking work → heavy;
# everything else → balanced.
_TIER_FOR_SIGNAL: dict[str, str] = {
    "quick": "fast",
    "vision": "balanced",
    "general": "balanced",
    "code": "heavy",
    "reasoning": "heavy",
    "long_doc": "heavy",
}
_TIER_ORDER = {"fast": 0, "balanced": 1, "heavy": 2}

_CODE_RE = re.compile(
    r"```"  # fenced block
    r"|\bdef\s+\w|\bclass\s+\w"  # python
    r"|\bfunction\b|\b(?:debug|refactor|implement)\b"  # code nouns/verbs
    r"|=>|\bconst\s+\w|\blet\s+\w|\bimport\s+\w"  # js-ish
    r"|\bSELECT\b.+\bFROM\b"  # sql
    r"|</?(?:html|div|script|p)\b",  # html
    re.IGNORECASE,
)

_REASONING_RE = re.compile(
    r"\b(explain|analyz\w*|reason(ing)?|step[- ]by[- ]step|think through|"
    r"break down|derive|proof|evaluate|compare|critique|argue|justify|"
    r"why does|how does|design|architect|trade[- ]?offs?)\b",
    re.IGNORECASE,
)

_QUICK_RE = re.compile(
    r"^(hi|hey|hello|yo|thanks|thank you|thx|ok|okay|yes|no|yep|nope|"
    r"great|cool|nice|perfect|go ahead|sounds good)\b[!.? ]*$",
    re.IGNORECASE,
)


def estimate_input_tokens(message: str, history_length: int = 0) -> int:
    """Coarse input-size estimate: chars/4 for the message + a flat
    per-message estimate for history. Never returns 0."""
    return max(1, len(message) // 4) + max(0, history_length) * _AVG_HISTORY_TOKENS


def classify_turn(
    *,
    message: str,
    has_attachments: bool = False,
    attachment_types: list[str] | None = None,
    history_length: int = 0,
    long_input_tokens: int = 8000,
) -> AutoSignal:
    """Classify the turn into a routing signal.

    Precedence: vision > long_doc > code > reasoning > quick > general —
    the strongest signal wins, mirroring the retired prototype's order.
    """
    types = attachment_types or []
    if has_attachments and "image" in types:
        return "vision"

    tokens = estimate_input_tokens(message, history_length)
    if tokens > max(1, long_input_tokens):
        return "long_doc"

    if _CODE_RE.search(message):
        return "code"

    if _REASONING_RE.search(message) and tokens > 100:
        return "reasoning"

    if tokens < 50 or _QUICK_RE.match(message.strip()):
        return "quick"

    return "general"


@dataclass(frozen=True)
class AutoCandidate:
    """One configured model as an auto-routing candidate."""

    model_id: str
    model_name: str  # upstream name — capability lookup key
    tier: str  # fast | balanced | heavy
    context_window: int  # total tokens; 0 = unknown


def candidates_from_models(models: list["ModelEntry"]) -> list[AutoCandidate]:
    """Build candidates from ``[[models]]`` entries (no availability filter —
    callers narrow the list by registry availability and role exclusions)."""
    return [
        AutoCandidate(
            model_id=m.id,
            model_name=m.model_name,
            tier=m.tier,
            context_window=m.context_window,
        )
        for m in models
    ]


def _nominal_cost(model_id: str) -> float | None:
    """Nominal cost for tie-breaking (1k in / 500 out), or None if unknown."""
    cost, status = estimate_cost(model_id, input_tokens=1000, output_tokens=500)
    if status != "ok" or cost is None:
        return None
    return cost


def select_auto_model(
    *,
    signal: AutoSignal,
    candidates: list[AutoCandidate],
    default_model: str,
    exclude: list[str] | None = None,
    estimated_input_tokens: int = 0,
    budget_usd: float = 0.0,
    cost_tracker: "CostTracker | None" = None,
) -> tuple[str, str]:
    """Pick the best model for ``signal`` from ``candidates``.

    Returns ``(model_id, reason)``. Never raises; with no viable candidate
    the ``default_model`` is returned with an explanatory reason.
    """
    try:
        return _select(
            signal=signal,
            candidates=candidates,
            default_model=default_model,
            exclude=exclude,
            estimated_input_tokens=estimated_input_tokens,
            budget_usd=budget_usd,
            cost_tracker=cost_tracker,
        )
    except Exception:
        log.debug("auto routing failed", exc_info=True)
        return default_model, "auto routing error — using default model"


def _select(
    *,
    signal: AutoSignal,
    candidates: list[AutoCandidate],
    default_model: str,
    exclude: list[str] | None,
    estimated_input_tokens: int,
    budget_usd: float,
    cost_tracker: "CostTracker | None",
) -> tuple[str, str]:
    if not candidates:
        return default_model, "no candidates configured — using default model"

    excluded = {e for e in (exclude or []) if e}
    pool = [c for c in candidates if c.model_id not in excluded]
    if not pool:
        return default_model, "every candidate is excluded — using default model"

    # Capability gate: a vision turn needs a vision-capable model. Manual
    # tags and the probe cache win through capabilities_for_model_name.
    if signal == "vision":
        capable = [
            c for c in pool if "vision" in capabilities_for_model_name(c.model_name)
        ]
        if not capable:
            return default_model, "no vision-capable model available — using default model"
        pool = capable

    # Context-window gate: the estimated input must fit the room the engine
    # actually budgets against — reply reservation *and* the per-call prompt +
    # tool-schema overhead, both of which scale with the candidate's own
    # window. Comparing against the bare window plus a flat headroom both
    # over-rated small models (ignoring ~13K of fixed cost) and under-rated
    # them (reserving 8,192 for a reply on a 16K window).
    # Unknown windows (0) pass — an unknown window must not disqualify.
    fitting = [
        c
        for c in pool
        if c.context_window == 0
        or usable_tokens(c.context_window) >= estimated_input_tokens
    ]
    if fitting:
        pool = fitting
    else:
        widest = max(pool, key=lambda c: c.context_window)
        log.debug(
            "auto routing: no candidate has room for %d input tokens; using widest (%s)",
            estimated_input_tokens,
            widest.model_id,
        )
        return (
            widest.model_id,
            f"no candidate has room for ~{estimated_input_tokens} input tokens "
            f"— using widest ({widest.model_id})",
        )

    # Budget guard: at/over the daily budget, demote to the cheapest capable
    # model (tier ascending, then nominal cost).
    if budget_usd > 0 and cost_tracker is not None:
        day_spend = cost_tracker.get_cost(window="day") or 0.0
        if day_spend >= budget_usd:

            def _cheap_key(c: AutoCandidate) -> tuple[int, float]:
                cost = _nominal_cost(c.model_id)
                return (
                    _TIER_ORDER.get(c.tier, 1),
                    cost if cost is not None else float("inf"),
                )

            cheapest = min(pool, key=_cheap_key)
            return (
                cheapest.model_id,
                f"daily spend ${day_spend:.2f} ≥ budget ${budget_usd:.2f} — cheapest capable model",
            )

    # Rank: tier closest to the signal's preference first, then nominal cost
    # (known pricing wins ties, cheapest first), then config order.
    preferred = _TIER_FOR_SIGNAL.get(signal, "balanced")

    def _rank_key(pair: tuple[int, AutoCandidate]) -> tuple[int, float, int]:
        idx, c = pair
        cost = _nominal_cost(c.model_id)
        return (
            abs(_TIER_ORDER.get(c.tier, 1) - _TIER_ORDER.get(preferred, 1)),
            cost if cost is not None else float("inf"),
            idx,
        )

    ranked = sorted(enumerate(pool), key=_rank_key)
    picked = ranked[0][1]

    tier_note = ""
    if picked.tier != preferred:
        tier_note = f" (no {preferred}-tier candidate — tier {picked.tier})"
    return picked.model_id, f"{signal} turn → {picked.model_id}{tier_note}"
