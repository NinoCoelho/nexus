"""Context-overflow rescue ladder: degrade the turn instead of ending it.

``context_overflow`` used to be terminal. It arrives on its own event branch in
``Agent._stream_turn``, which bypasses ``RetryManager`` entirely, and it was
emitted with ``retryable: False`` — so a turn that outgrew the window died and
the user had to compact by hand or start a new chat. On a short-context local
model that is most turns.

This module owns the decision of what to do instead. The ladder is ordered by
how much capability it gives up:

1. ``trim``    — ``hard_trim`` the history to fit and run the turn again. Costs
                 nothing but old detail, which ``history_recall`` can still
                 reach.
2. ``degrade`` — mark the session degraded: the prompt drops to the minimal
                 austerity tier and the advertised tool set narrows with it, so
                 the *fixed* per-call cost shrinks. This is the rung that
                 actually helps when the window is small enough that no amount
                 of history trimming leaves usable room.
3. ``checkpoint``
               — fold the conversation into a summary and continue from it,
                 i.e. deliberately start the window over without losing the
                 thread. Named for what it does; it does not create a session,
                 so don't confuse it with the ``fork_session`` tool.

Then it stops. Rung exhaustion is reported, not retried.

**Two independent guards, because they fail differently.**

*Per turn* (``context.turn_overflow_rescues``): at most
:data:`MAX_RESCUES_PER_TURN` rescues inside one turn. Bounds the "trim, regrow,
trim again" cycle a tool-happy model can drive in a single turn. Task-local, so
it cannot be reset by forward progress the way ``RetryManager`` is.

*Per session* (:class:`RescueLadder`): each rung is used at most once per
session and the ladder never descends. Without this, every turn would re-climb
from rung 1 — paying the same trim, hitting the same wall, and looking to the
user exactly like the loop they asked to be protected from. The ladder is the
"I already tried this and it did not work" memory the loop otherwise lacks.
"""

from __future__ import annotations

from collections import OrderedDict

# Rungs, in the order they are attempted.
RUNG_TRIM = "trim"
RUNG_DEGRADE = "degrade"
RUNG_CHECKPOINT = "checkpoint"
_LADDER: tuple[str, ...] = (RUNG_TRIM, RUNG_DEGRADE, RUNG_CHECKPOINT)

# Two rescues per turn. One is not enough in the case that matters: when the
# *fixed* cost is what overflowed the window, ``trim`` dutifully shrinks the
# history and the turn overflows again anyway, so a single-rescue budget would
# spend the whole turn discovering that and still fail. Two lets the ladder
# reach ``degrade`` — the rung that actually addresses a fixed-cost
# overflow — within the same turn. Beyond two, the session ladder (three rungs,
# each once) is the binding limit, so the worst case is bounded at both ends.
MAX_RESCUES_PER_TURN = 2

# Bound on the per-session ladder, matching ``Agent._soft_compact_watermark``'s
# discipline: this is unbounded-growth-shaped state on a long-lived process.
_MAX_SESSIONS = 256
_EVICT_FRACTION = 8


class RescueLadder:
    """Per-session memory of which rescue rungs have already been spent.

    Lives on the ``Agent`` beside ``_soft_compact_watermark`` and
    ``_token_calibration``, and follows the same rules: a falsy session id is
    not recorded (sessionless turns must not share one bucket), and the map is
    capped with oldest-first eviction.
    """

    def __init__(self) -> None:
        self._used: OrderedDict[str, set[str]] = OrderedDict()

    def _bucket(self, session_id: str) -> set[str]:
        used = self._used.get(session_id)
        if used is None:
            used = set()
            self._used[session_id] = used
            if len(self._used) > _MAX_SESSIONS:
                for _ in range(max(1, _MAX_SESSIONS // _EVICT_FRACTION)):
                    if not self._used:
                        break
                    self._used.popitem(last=False)
        return used

    def next_rung(self, session_id: str) -> str | None:
        """The next unused rung for this session, or ``None`` when exhausted.

        A sessionless turn gets the first rung and no memory: trimming to fit
        is always safe, and there is no session to carry a ladder for.
        """
        if not session_id:
            return RUNG_TRIM
        used = self._bucket(session_id)
        for rung in _LADDER:
            if rung not in used:
                return rung
        return None

    def mark_used(self, session_id: str, rung: str) -> None:
        if session_id:
            self._bucket(session_id).add(rung)

    def rungs_used(self, session_id: str) -> list[str]:
        """Rungs already spent on this session, in ladder order."""
        if not session_id:
            return []
        used = self._used.get(session_id, set())
        return [r for r in _LADDER if r in used]

    def is_degraded(self, session_id: str) -> bool:
        """True once the degrade rung has been spent on this session.

        Read per turn to decide whether to force the minimal prompt/tool tier,
        which is what makes the degradation persist past the rescue that
        triggered it.
        """
        if not session_id:
            return False
        return RUNG_DEGRADE in self._used.get(session_id, ())

    def reset(self, session_id: str) -> None:
        """Forget a session's ladder — on an explicit compact or model change.

        The user doing something that genuinely changes the budget is the one
        signal that makes re-climbing the ladder sensible rather than a loop.
        """
        self._used.pop(session_id, None)


def rescue_budget_exhausted() -> bool:
    """True when this turn has already used its rescue allowance."""
    from ..context import turn_overflow_rescues

    return turn_overflow_rescues()[0] >= MAX_RESCUES_PER_TURN


def record_rescue() -> int:
    """Count one rescue against this turn; returns the new count."""
    from ..context import turn_overflow_rescues

    counter = turn_overflow_rescues()
    counter[0] += 1
    return counter[0]


def exhausted_detail(estimated: int, window: int, rungs_tried: list[str]) -> str:
    """User-facing message for an overflow no rung could rescue."""
    tried = ", ".join(rungs_tried) if rungs_tried else "none"
    return (
        f"This conversation no longer fits the model's context window "
        f"(~{estimated:,} tokens vs {window:,}) and automatic recovery is "
        f"exhausted (tried: {tried}). The history is archived and searchable, "
        f"so nothing is lost — switch to a model with a larger window, or "
        f"start a new chat to continue."
    )
