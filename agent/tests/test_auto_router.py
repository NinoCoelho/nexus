"""Tests for automatic model routing.

Covers the auto engine (``nexus/routing/auto.py``): turn classification
signals, capability + context-window gates, tier ranking, cost tie-break,
budget guard and fail-open behavior — plus the pipeline mode dispatch
(``nexus/routing/pipeline.py``): manual / user-defined / auto with and
without ``rules_first``, registry narrowing, role exclusions, and the
fail-open contract.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from nexus.config_schema import (
    AgentConfig,
    AutoRoutingConfig,
    ModelEntry,
    NexusConfig,
    RoutingConfig,
    RoutingFallback,
    RoutingRule,
)
from nexus.routing import CostTracker
from nexus.routing.auto import (
    AutoCandidate,
    classify_turn,
    estimate_input_tokens,
    select_auto_model,
)
from nexus.routing.pipeline import TurnRoutingResult, select_turn_model

import nexus.routing.model_router as _model_router_module
import nexus.routing.pipeline as _pipeline_module


# ── helpers ──────────────────────────────────────────────────────────────


def _cands(*specs: tuple[str, str, str, int]) -> list[AutoCandidate]:
    """(model_id, model_name, tier, context_window) tuples → candidates."""
    return [AutoCandidate(*s) for s in specs]


def _cfg(
    *,
    mode: str = "auto",
    rules: list[RoutingRule] | None = None,
    fallback: str = "",
    auto: AutoRoutingConfig | None = None,
    models: list[ModelEntry] | None = None,
    default_model: str = "orig-m",
    vision_model: str = "",
) -> NexusConfig:
    return NexusConfig(
        agent=AgentConfig(default_model=default_model, vision_model=vision_model),
        models=models or [],
        routing=RoutingConfig(
            mode=mode,  # type: ignore[arg-type]
            rules=rules or [],
            fallback=RoutingFallback(model=fallback),
            auto=auto or AutoRoutingConfig(),
        ),
    )


def _entry(mid: str, name: str, tier: str = "balanced") -> ModelEntry:
    return ModelEntry(id=mid, provider="p", model_name=name, tier=tier)  # type: ignore[arg-type]


def _patch_cfg(monkeypatch: pytest.MonkeyPatch, cfg: NexusConfig) -> None:
    """Point both config readers (pipeline + ModelRouter) at the stub."""
    monkeypatch.setattr(_pipeline_module, "load_config", lambda: cfg)
    monkeypatch.setattr(_model_router_module, "load_config", lambda: cfg)


# ── classification ───────────────────────────────────────────────────────


def test_classify_quick() -> None:
    assert classify_turn(message="hey") == "quick"
    assert classify_turn(message="ok thanks!") == "quick"
    assert classify_turn(message="") == "quick"


def test_classify_vision_wins_over_everything() -> None:
    long_code = "```python\ndef f(): pass\n``` " + "x " * 3000
    assert (
        classify_turn(
            message=long_code,
            has_attachments=True,
            attachment_types=["image"],
        )
        == "vision"
    )


def test_classify_long_doc() -> None:
    # ~40k chars → ~10k estimated tokens, above the 8k default threshold.
    assert classify_turn(message="word " * 8000) == "long_doc"


def test_classify_code() -> None:
    assert classify_turn(message="write a function that parses json") == "code"
    assert classify_turn(message="here:\n```py\nprint(1)\n```") == "code"
    assert classify_turn(message="define a class Foo in python") == "code"


def test_classify_reasoning() -> None:
    # Reasoning keywords only count with substance (>100 estimated tokens).
    assert (
        classify_turn(message="explain the trade-offs " + "and analyze this " * 40)
        == "reasoning"
    )
    assert classify_turn(message="explain") == "quick"


def test_classify_general() -> None:
    # Medium-length neutral message (>50 estimated tokens, no signals).
    assert (
        classify_turn(
            message=(
                "Please give me a detailed overview of the city with "
                "recommendations for places to visit, food to try, and "
                "neighborhoods worth exploring during a three day trip next "
                "spring, including practical tips about transport options."
            )
        )
        == "general"
    )


def test_estimate_input_tokens() -> None:
    assert estimate_input_tokens("", 0) == 1
    assert estimate_input_tokens("x" * 400, 0) == 100
    # Empty message still contributes its floor of 1 (never 0).
    assert estimate_input_tokens("", 10) == 6001


# ── engine: ranking + gates ──────────────────────────────────────────────


def test_select_quick_prefers_fast_tier() -> None:
    pool = _cands(
        ("m-bal", "some-model", "balanced", 0),
        ("m-fast", "some-fast-model", "fast", 0),
        ("m-heavy", "some-heavy-model", "heavy", 0),
    )
    model, reason = select_auto_model(
        signal="quick", candidates=pool, default_model="m-bal"
    )
    assert model == "m-fast"
    assert "quick" in reason


def test_select_code_prefers_heavy_tier() -> None:
    pool = _cands(
        ("m-bal", "some-model", "balanced", 0),
        ("m-fast", "some-fast-model", "fast", 0),
        ("m-heavy", "some-heavy-model", "heavy", 0),
    )
    model, _ = select_auto_model(signal="code", candidates=pool, default_model="m-bal")
    assert model == "m-heavy"


def test_select_cost_tiebreak_within_tier() -> None:
    # Both fast-tier; the one with known (cheaper) pricing wins.
    pool = _cands(
        ("gpt-4o", "gpt-4o", "fast", 0),
        ("gpt-4o-mini", "gpt-4o-mini", "fast", 0),
    )
    model, _ = select_auto_model(signal="quick", candidates=pool, default_model="gpt-4o")
    assert model == "gpt-4o-mini"


def test_select_vision_gate_filters_and_refuses() -> None:
    # gpt-4o is vision-capable via the bundled catalog/family patterns;
    # the made-up name resolves to no capabilities.
    pool = _cands(
        ("m-fast", "some-fast-model", "fast", 0),
        ("m-vis", "gpt-4o", "fast", 0),
    )
    model, _ = select_auto_model(signal="vision", candidates=pool, default_model="d")
    assert model == "m-vis"

    model, reason = select_auto_model(
        signal="vision",
        candidates=_cands(("m-fast", "some-fast-model", "fast", 0)),
        default_model="d",
    )
    assert model == "d"
    assert "no vision-capable" in reason


def test_select_exclude_list() -> None:
    pool = _cands(
        ("m-fast", "some-fast-model", "fast", 0),
        ("m-bal", "some-model", "balanced", 0),
    )
    model, _ = select_auto_model(
        signal="quick",
        candidates=pool,
        default_model="m-bal",
        exclude=["m-fast"],
    )
    assert model == "m-bal"


def test_select_window_gate_filters_then_widest_fallback() -> None:
    # One candidate's window fits, one doesn't → only the fitting one is
    # ranked.
    pool = _cands(
        ("m-small", "some-model", "fast", 1000),
        ("m-big", "some-big-model", "fast", 1_000_000),
    )
    model, _ = select_auto_model(
        signal="quick", candidates=pool, default_model="d", estimated_input_tokens=5000
    )
    assert model == "m-big"

    # Nothing fits → widest window wins (fail-open, never an error).
    pool = _cands(("m-tiny", "some-model", "fast", 100),)
    model, reason = select_auto_model(
        signal="quick", candidates=pool, default_model="d", estimated_input_tokens=5000
    )
    assert model == "m-tiny"
    assert "widest" in reason


def test_select_empty_pool_returns_default() -> None:
    model, reason = select_auto_model(
        signal="quick", candidates=[], default_model="d"
    )
    assert model == "d"
    assert "no candidates" in reason


def test_select_budget_guard_demotes_to_cheapest_capable() -> None:
    # Even for a heavy-signal turn, over-budget demotes to the fast tier.
    pool = _cands(
        ("m-fast", "some-fast-model", "fast", 0),
        ("m-heavy", "some-heavy-model", "heavy", 0),
    )
    tracker = CostTracker(Path("/tmp/nx-test-budget-guard.db"))
    tracker.record_usage(
        session_id="s", model="gpt-4o", input_tokens=2_000_000, output_tokens=0
    )
    over = select_auto_model(
        signal="code",
        candidates=pool,
        default_model="d",
        budget_usd=1.0,
        cost_tracker=tracker,
    )
    assert over[0] == "m-fast"
    assert "budget" in over[1]

    # Under budget → normal tier preference (heavy for code).
    under = select_auto_model(
        signal="code",
        candidates=pool,
        default_model="d",
        budget_usd=1.0,
        cost_tracker=CostTracker(Path("/tmp/nx-test-budget-guard-empty.db")),
    )
    assert under[0] == "m-heavy"


def test_select_never_raises_on_garbage() -> None:
    # A non-candidate object in the pool must degrade to the default.
    model, _ = select_auto_model(
        signal="quick", candidates=[42], default_model="d"  # type: ignore[list-item]
    )
    assert model == "d"


# ── pipeline: mode dispatch ──────────────────────────────────────────────


def test_pipeline_manual_passthrough(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_cfg(monkeypatch, _cfg(mode="manual"))
    res = select_turn_model(message="hey", session_id="s", model_id="orig-m")
    assert res.model_id == "orig-m"
    assert not res.routed


def test_pipeline_user_defined_rule_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    rule = RoutingRule(
        name="web-rule", match={"surface": "web"}, model="rule-m", priority=100
    )
    _patch_cfg(
        monkeypatch,
        _cfg(mode="user-defined", rules=[rule], models=[_entry("m-fast", "gpt-4o-mini", "fast")]),
    )
    res = select_turn_model(message="hey", session_id="s", model_id="orig-m", surface="web")
    assert res.model_id == "rule-m"
    assert res.matched_rule == "web-rule"
    assert res.signal is None


def test_pipeline_user_defined_fallback_model(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_cfg(monkeypatch, _cfg(mode="user-defined", fallback="fb-m"))
    res = select_turn_model(message="hey", session_id="s", model_id="orig-m")
    assert res.model_id == "fb-m"
    assert res.matched_rule is None
    assert not res.routed


def test_pipeline_auto_full_ignores_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    rule = RoutingRule(
        name="would-match", match={"surface": "web"}, model="rule-m", priority=100
    )
    _patch_cfg(
        monkeypatch,
        _cfg(
            mode="auto",
            rules=[rule],
            models=[
                _entry("m-fast", "gpt-4o-mini", "fast"),
                _entry("m-bal", "some-model", "balanced"),
            ],
        ),
    )
    res = select_turn_model(message="hey", session_id="s", model_id="orig-m", surface="web")
    assert res.matched_rule is None  # rules ignored
    assert res.signal == "quick"
    assert res.model_id == "m-fast"


def test_pipeline_auto_rules_first_lets_rules_win(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule = RoutingRule(
        name="web-rule", match={"surface": "web"}, model="rule-m", priority=100
    )
    _patch_cfg(
        monkeypatch,
        _cfg(
            mode="auto",
            rules=[rule],
            auto=AutoRoutingConfig(rules_first=True),
            models=[_entry("m-fast", "gpt-4o-mini", "fast")],
        ),
    )
    res = select_turn_model(message="hey", session_id="s", model_id="orig-m", surface="web")
    assert res.model_id == "rule-m"
    assert res.matched_rule == "web-rule"
    assert res.signal is None


def test_pipeline_auto_rules_first_engine_when_no_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule = RoutingRule(
        name="never", match={"surface": "mobile-app"}, model="rule-m", priority=100
    )
    _patch_cfg(
        monkeypatch,
        _cfg(
            mode="auto",
            rules=[rule],
            auto=AutoRoutingConfig(rules_first=True),
            models=[
                _entry("m-fast", "gpt-4o-mini", "fast"),
                _entry("m-bal", "some-model", "balanced"),
            ],
        ),
    )
    res = select_turn_model(message="hey", session_id="s", model_id="orig-m", surface="web")
    assert res.matched_rule is None
    assert res.signal == "quick"
    assert res.model_id == "m-fast"


def test_pipeline_registry_narrows_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_cfg(
        monkeypatch,
        _cfg(
            mode="auto",
            models=[
                _entry("m-fast", "gpt-4o-mini", "fast"),
                _entry("m-bal", "some-model", "balanced"),
            ],
        ),
    )

    class _Reg:
        def available_model_ids(self) -> list[str]:
            return ["m-bal"]  # m-fast not registered/available

    res = select_turn_model(
        message="hey", session_id="s", model_id="orig-m", registry=_Reg()
    )
    assert res.model_id == "m-bal"


def test_pipeline_excludes_vision_role_and_embedding_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    models = [
        _entry("m-vision", "gpt-4o", "fast"),
        _entry("m-embed", "text-embedding-3", "fast"),
        _entry("m-bal", "some-model", "balanced"),
    ]
    models[1].is_embedding_capable = True
    _patch_cfg(
        monkeypatch,
        _cfg(mode="auto", models=models, vision_model="m-vision"),
    )
    res = select_turn_model(message="hey", session_id="s", model_id="orig-m")
    # Only m-bal survives the exclusions.
    assert res.model_id == "m-bal"


def test_pipeline_fail_open_on_config_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom() -> NexusConfig:
        raise RuntimeError("config unreadable")

    monkeypatch.setattr(_pipeline_module, "load_config", _boom)
    res = select_turn_model(message="hey", session_id="s", model_id="orig-m")
    assert res.model_id == "orig-m"
    assert not res.routed


def test_turn_routing_result_event_payload() -> None:
    assert TurnRoutingResult(model_id="x").as_event_payload() is None
    payload = TurnRoutingResult(
        model_id="m", matched_rule=None, signal="quick", reason="r"
    ).as_event_payload()
    assert payload == {"model": "m", "signal": "quick", "reason": "r"}
    payload = TurnRoutingResult(model_id="m", matched_rule="rule").as_event_payload()
    assert payload == {"model": "m", "rule": "rule"}
