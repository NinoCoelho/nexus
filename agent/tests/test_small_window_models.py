"""Short-context models must be able to hold a conversation at all.

The failure this file pins down: every budget gate computed
``usable = window - 8192 - overhead``, with a flat 8,192 reply reservation and
a ~13K measured per-call overhead. Any window at or below ~21K therefore had
*zero* usable tokens and the pre-turn gate refused turn one, before a history
existed — reported to the user as "conversation too long" on a brand-new chat.

Three mechanisms fix it, and each is asserted here:

* the reply reservation scales with the window (``output_headroom_for``);
* the fixed cost itself shrinks on small windows — a shorter system prompt and
  a narrower advertised tool set (``profile_for_window``);
* overflow degrades along a bounded ladder instead of ending the turn
  (``overflow_rescue``), with guards that stop it from being re-climbed.
"""

from __future__ import annotations

from nexus.agent import prompt_builder
from nexus.agent.loop.budget import (
    context_pressure_hint,
    effective_session_tool_budget,
    effective_turn_tool_budget,
    should_soft_compact,
)
from nexus.agent.loop.overflow import (
    MIN_OUTPUT_HEADROOM_TOKENS,
    OUTPUT_HEADROOM_TOKENS,
    PROFILE_COMPACT,
    PROFILE_FULL,
    PROFILE_MINIMAL,
    output_headroom_for,
    profile_for_window,
    recent_k_for_window,
    smart_output_cap,
    usable_tokens,
)
from nexus.agent.loop.overflow_rescue import (
    MAX_RESCUES_PER_TURN,
    RUNG_DEGRADE,
    RUNG_CHECKPOINT,
    RUNG_TRIM,
    RescueLadder,
    record_rescue,
    rescue_budget_exhausted,
)


# ── the reply reservation scales ───────────────────────────────────────────

def test_headroom_unchanged_on_windows_that_can_afford_it() -> None:
    """Hosted models must see exactly the old reservation.

    The crossover is 4 × ``OUTPUT_HEADROOM_TOKENS`` = 32,768: at or above it
    the quarter-window term is no longer the binding one.
    """
    for window in (32_768, 64_000, 128_000, 200_000, 1_000_000):
        assert output_headroom_for(window) == OUTPUT_HEADROOM_TOKENS


def test_headroom_scales_down_on_small_windows() -> None:
    assert output_headroom_for(16_384) == 4_096
    assert output_headroom_for(8_192) == 2_048
    # Never below the floor, however small the window.
    assert output_headroom_for(1_000) == MIN_OUTPUT_HEADROOM_TOKENS
    # Just under the crossover the reservation is a hair smaller, which only
    # ever hands the history more room — never less.
    assert output_headroom_for(32_000) == 8_000
    # An unknown window resolves to the 32K fallback, not to the floor.
    assert output_headroom_for(0) == output_headroom_for(32_000)


def test_small_windows_have_usable_room_at_the_austere_overhead() -> None:
    """The regression that mattered: 8K and 16K were both exactly 0."""
    # Overhead passed explicitly so the assertion doesn't depend on whatever
    # this process happened to measure.
    austere_overhead = 5_000
    assert usable_tokens(8_192, tools_overhead=austere_overhead) > 0
    assert usable_tokens(16_384, tools_overhead=austere_overhead) > 0


def test_output_cap_never_exceeds_the_reservation() -> None:
    """Reserve what we request: ``input + max_tokens <= window`` must hold.

    These disagreed before — an 8K model reserved 8,192 for the reply while
    only ever asking for 4,096, wasting half the window it had left.
    """
    for window in (8_192, 16_384, 32_000, 128_000):
        cap = smart_output_cap("some-local-model", window)
        assert cap <= output_headroom_for(window) + 7_000
        assert cap >= MIN_OUTPUT_HEADROOM_TOKENS


def test_recent_k_keeps_the_comfortable_floor_for_normal_windows() -> None:
    """No regression for the windows that already worked."""
    for window in (32_000, 64_000, 128_000):
        assert recent_k_for_window(window) >= 12


def test_recent_k_degrades_instead_of_demanding_the_impossible() -> None:
    small = recent_k_for_window(8_192)
    assert 0 < small <= 12
    assert small <= recent_k_for_window(128_000)


# ── the fixed cost shrinks ─────────────────────────────────────────────────

def _with_measured_overheads(monkeypatch) -> None:
    """Install representative live-server overheads for the three tiers.

    Without a measurement every tier falls back to the same 7K floor, so tier
    *selection* can only be asserted once the tiers have distinct costs.
    """
    from nexus.agent.loop import overflow

    monkeypatch.setitem(overflow._measured_overhead, PROFILE_FULL, 11_200)
    monkeypatch.setitem(overflow._measured_overhead, PROFILE_COMPACT, 8_640)
    monkeypatch.setitem(overflow._measured_overhead, PROFILE_MINIMAL, 4_000)


def test_hosted_windows_keep_the_full_prompt(monkeypatch) -> None:
    """The tiers must be invisible to the models that already worked."""
    _with_measured_overheads(monkeypatch)
    for window in (32_768, 64_000, 128_000, 200_000, 1_000_000):
        assert profile_for_window(window) == PROFILE_FULL
    # An unknown window resolves to the 32K fallback and must not be
    # austerity-treated by accident.
    assert profile_for_window(0) == PROFILE_FULL


def test_small_windows_get_an_austere_prompt(monkeypatch) -> None:
    _with_measured_overheads(monkeypatch)
    assert profile_for_window(8_192) == PROFILE_MINIMAL
    assert profile_for_window(16_384) == PROFILE_MINIMAL
    # The middle tier stays reachable rather than being dead code.
    assert profile_for_window(20_000) == PROFILE_COMPACT


def test_profile_choice_does_not_invert_usable_room(monkeypatch) -> None:
    """A bigger window must never buy *less* conversation room.

    Fixed window bands did exactly that: 16K landed on the mid tier and came
    out with less usable room than 12K on the cheap tier.
    """
    _with_measured_overheads(monkeypatch)
    for smaller, bigger in ((8_192, 12_288), (12_288, 16_384)):
        assert usable_tokens(bigger) > usable_tokens(smaller)


def test_profile_gate_can_be_turned_off(monkeypatch) -> None:
    import nexus.config_file as config_file

    _with_measured_overheads(monkeypatch)

    class _Agent:
        small_window_prompt = False

    class _Cfg:
        agent = _Agent()

    monkeypatch.setattr(config_file, "load_cached", lambda: _Cfg())
    assert profile_for_window(8_192) == PROFILE_FULL


def test_austere_profiles_really_are_cheaper(tmp_path) -> None:
    from nexus.skills.registry import SkillRegistry

    registry = SkillRegistry(tmp_path)
    full = prompt_builder.build_system_prompt(registry, profile=PROFILE_FULL)
    compact = prompt_builder.build_system_prompt(registry, profile=PROFILE_COMPACT)
    minimal = prompt_builder.build_system_prompt(registry, profile=PROFILE_MINIMAL)
    assert len(minimal) < len(compact) < len(full)


def test_minimal_profile_keeps_the_rules_whose_absence_breaks_things() -> None:
    """Austerity must not drop the recall lifeline or the no-code-theater rule.

    On a small window ``history_recall`` is the only thing that makes elision
    safe, and ``terminal`` being the sole executor is the rule that stops the
    model inventing a `python` tool. Both have to survive the cut.
    """
    body = prompt_builder.IDENTITY_MINIMAL
    assert "history_recall" in body
    assert "terminal" in body
    assert "never stall" in body.lower()
    # And it has to actually be much smaller than the full identity.
    assert len(body) < len(prompt_builder.IDENTITY) / 2


def test_minimal_core_is_a_subset_and_keeps_the_essentials() -> None:
    from nexus.agent import tool_discovery

    assert tool_discovery._MINIMAL_CORE < tool_discovery._DEFAULT_CORE
    for essential in (
        "vault_read", "vault_write", "history_recall", "tool_search",
        "ask_user", "terminal",
    ):
        assert essential in tool_discovery._MINIMAL_CORE


def test_core_narrows_only_on_small_windows(monkeypatch) -> None:
    from nexus.agent import tool_discovery
    from nexus.agent.context import CURRENT_CONTEXT_WINDOW, DEGRADED_CONTEXT

    monkeypatch.setattr(tool_discovery, "_CORE", tool_discovery._DEFAULT_CORE)

    token = CURRENT_CONTEXT_WINDOW.set(128_000)
    try:
        assert tool_discovery._core_for_turn() == tool_discovery._DEFAULT_CORE
    finally:
        CURRENT_CONTEXT_WINDOW.reset(token)

    token = CURRENT_CONTEXT_WINDOW.set(8_192)
    try:
        narrowed = tool_discovery._core_for_turn()
        assert narrowed < tool_discovery._DEFAULT_CORE
    finally:
        CURRENT_CONTEXT_WINDOW.reset(token)

    # A degraded session gets the narrow set regardless of its window.
    token = CURRENT_CONTEXT_WINDOW.set(128_000)
    dtoken = DEGRADED_CONTEXT.set(True)
    try:
        assert tool_discovery._core_for_turn() < tool_discovery._DEFAULT_CORE
    finally:
        DEGRADED_CONTEXT.reset(dtoken)
        CURRENT_CONTEXT_WINDOW.reset(token)


# ── derived knobs follow the window ────────────────────────────────────────

def test_soft_compact_fires_under_maximum_pressure() -> None:
    """``usable == 0`` means maximum pressure, not "check disabled".

    Returning False there switched off the one proactive protection on exactly
    the models that needed it most.
    """
    assert should_soft_compact(
        est_tokens=5_000, usable_tokens=0, threshold_pct=85, watermark=0
    )
    # The growth watermark still applies, so it can't re-fire every turn.
    assert not should_soft_compact(
        est_tokens=5_000, usable_tokens=0, threshold_pct=85, watermark=5_000
    )
    # And an explicit disable is still honoured.
    assert not should_soft_compact(
        est_tokens=5_000, usable_tokens=0, threshold_pct=0, watermark=0
    )


def test_tool_budgets_clamp_to_the_window() -> None:
    # Large window: the configured ceiling is untouched.
    assert effective_turn_tool_budget(15_000, 100_000) == 15_000
    assert effective_session_tool_budget(50_000, 100_000) == 50_000
    # Small window: a 15K per-turn budget exceeded the whole budget, so the
    # "synthesize now" hint could only fire after the overflow.
    assert effective_turn_tool_budget(15_000, 6_000) < 15_000
    assert effective_session_tool_budget(50_000, 6_000) < 50_000
    # Never 0 — that reads as "disabled" to check_tool_budget.
    assert effective_turn_tool_budget(15_000, 10) > 0
    # An explicit disable is passed through.
    assert effective_turn_tool_budget(0, 6_000) == 0


def test_pressure_hint_only_speaks_when_it_matters() -> None:
    assert context_pressure_hint("green", 50_000) == ""
    assert context_pressure_hint("yellow", 20_000) == ""
    orange = context_pressure_hint("orange", 3_000)
    red = context_pressure_hint("red", 500)
    assert "3,000" in orange
    assert "500" in red
    # Red must forbid further tool calls outright; orange only discourages.
    assert "Do NOT call another tool" in red


# ── the rescue ladder, and the guards that bound it ────────────────────────

def test_ladder_climbs_once_then_reports_exhaustion() -> None:
    ladder = RescueLadder()
    assert ladder.next_rung("s") == RUNG_TRIM
    ladder.mark_used("s", RUNG_TRIM)
    assert ladder.next_rung("s") == RUNG_DEGRADE
    ladder.mark_used("s", RUNG_DEGRADE)
    assert ladder.next_rung("s") == RUNG_CHECKPOINT
    ladder.mark_used("s", RUNG_CHECKPOINT)
    # Exhausted — and it must never wrap back round to the first rung.
    assert ladder.next_rung("s") is None
    assert ladder.rungs_used("s") == [RUNG_TRIM, RUNG_DEGRADE, RUNG_CHECKPOINT]


def test_degrade_rung_persists_for_the_session() -> None:
    ladder = RescueLadder()
    assert not ladder.is_degraded("s")
    ladder.mark_used("s", RUNG_DEGRADE)
    assert ladder.is_degraded("s")
    # Other sessions are unaffected.
    assert not ladder.is_degraded("other")


def test_ladder_is_per_session() -> None:
    ladder = RescueLadder()
    ladder.mark_used("a", RUNG_TRIM)
    assert ladder.next_rung("a") == RUNG_DEGRADE
    assert ladder.next_rung("b") == RUNG_TRIM


def test_sessionless_turns_get_a_rung_but_no_memory() -> None:
    """A falsy session id must not share one bucket with every other turn."""
    ladder = RescueLadder()
    assert ladder.next_rung("") == RUNG_TRIM
    ladder.mark_used("", RUNG_TRIM)
    assert ladder.next_rung("") == RUNG_TRIM
    assert ladder.rungs_used("") == []
    assert not ladder.is_degraded("")


def test_explicit_reset_reopens_the_ladder() -> None:
    ladder = RescueLadder()
    for rung in (RUNG_TRIM, RUNG_DEGRADE, RUNG_CHECKPOINT):
        ladder.mark_used("s", rung)
    assert ladder.next_rung("s") is None
    ladder.reset("s")
    assert ladder.next_rung("s") == RUNG_TRIM


def test_ladder_map_is_bounded() -> None:
    """Unbounded-growth-shaped state on a long-lived process."""
    from nexus.agent.loop.overflow_rescue import _MAX_SESSIONS

    ladder = RescueLadder()
    for i in range(_MAX_SESSIONS * 2):
        ladder.mark_used(f"s{i}", RUNG_TRIM)
    assert len(ladder._used) <= _MAX_SESSIONS


def test_per_turn_rescue_budget_is_bounded() -> None:
    from nexus.agent.context import reset_turn_overflow_rescues

    reset_turn_overflow_rescues()
    assert not rescue_budget_exhausted()
    for _ in range(MAX_RESCUES_PER_TURN):
        record_rescue()
    assert rescue_budget_exhausted()
    # A fresh turn gets a fresh budget.
    reset_turn_overflow_rescues()
    assert not rescue_budget_exhausted()
