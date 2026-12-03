"""Test routing configuration parsing and serialization."""

from __future__ import annotations

from pathlib import Path

import pytest

from nexus import config_file
from nexus.config_schema import RoutingRule, RoutingFallback


def _write_config(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "config.toml"
    p.write_text(body)
    return p


def _load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str):
    p = _write_config(tmp_path, body)
    monkeypatch.setattr(config_file, "CONFIG_PATH", p)
    return config_file.load()


def test_routing_config_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Config without [routing] section loads with default values."""
    cfg = _load(
        tmp_path,
        monkeypatch,
        body="""\
[agent]
default_model = "test-model"
""",
    )
    assert cfg.routing.mode == "manual"
    assert cfg.routing.rules == []
    assert cfg.routing.fallback.model == ""
    # Auto strategy defaults: full auto, guard off.
    assert cfg.routing.auto.rules_first is False
    assert cfg.routing.auto.exclude == []
    assert cfg.routing.auto.budget_usd == 0.0
    assert cfg.routing.auto.long_input_tokens == 8000


def test_routing_config_with_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Config with routing rules parses correctly."""
    cfg = _load(
        tmp_path,
        monkeypatch,
        body="""\
[agent]
default_model = "test-model"

[routing]
mode = "user-defined"

[[routing.rules]]
name = "vision-router"
model = "gpt-4o"
priority = 10
enabled = true

[routing.rules.match]
has_image = true

[[routing.rules]]
name = "fast-router"
model = "gpt-4o-mini"
priority = 5
enabled = true

[routing.rules.match]
short = true

[routing.fallback]
model = "default-fallback"
""",
    )
    assert cfg.routing.mode == "user-defined"
    assert len(cfg.routing.rules) == 2

    rule1 = cfg.routing.rules[0]
    assert rule1.name == "vision-router"
    assert rule1.model == "gpt-4o"
    assert rule1.priority == 10
    assert rule1.enabled is True
    assert rule1.match == {"has_image": True}

    rule2 = cfg.routing.rules[1]
    assert rule2.name == "fast-router"
    assert rule2.model == "gpt-4o-mini"
    assert rule2.priority == 5
    assert rule2.enabled is True
    assert rule2.match == {"short": True}

    assert cfg.routing.fallback.model == "default-fallback"


def test_routing_config_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Routing config survives save+load cycle."""
    cfg = _load(
        tmp_path,
        monkeypatch,
        body="""\
[agent]
default_model = "test-model"
""",
    )

    # Add routing rules
    cfg.routing.mode = "user-defined"
    cfg.routing.rules = [
        RoutingRule(
            name="test-rule",
            model="test-model",
            match={"key": "value"},
            priority=100,
            enabled=True,
        )
    ]
    cfg.routing.fallback = RoutingFallback(model="fallback-model")

    # Save and reload
    config_file.save(cfg)
    cfg2 = config_file.load()

    assert cfg2.routing.mode == "user-defined"
    assert len(cfg2.routing.rules) == 1
    assert cfg2.routing.rules[0].name == "test-rule"
    assert cfg2.routing.rules[0].model == "test-model"
    assert cfg2.routing.rules[0].match == {"key": "value"}
    assert cfg2.routing.rules[0].priority == 100
    assert cfg2.routing.rules[0].enabled is True
    assert cfg2.routing.fallback.model == "fallback-model"


def test_auto_routing_config_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[routing.auto] survives save+load — a settings save must never wipe
    the auto strategy (the [delegate] round-trip lesson)."""
    cfg = _load(
        tmp_path,
        monkeypatch,
        body="""\
[agent]
default_model = "test-model"
""",
    )
    cfg.routing.mode = "auto"
    cfg.routing.auto.rules_first = True
    cfg.routing.auto.exclude = ["premium-m"]
    cfg.routing.auto.budget_usd = 12.5
    cfg.routing.auto.long_input_tokens = 4000

    config_file.save(cfg)
    cfg2 = config_file.load()

    assert cfg2.routing.mode == "auto"
    assert cfg2.routing.auto.rules_first is True
    assert cfg2.routing.auto.exclude == ["premium-m"]
    assert cfg2.routing.auto.budget_usd == 12.5
    assert cfg2.routing.auto.long_input_tokens == 4000


def test_auto_routing_config_parses_from_toml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hand-written [routing.auto] table parses into AutoRoutingConfig."""
    cfg = _load(
        tmp_path,
        monkeypatch,
        body="""\
[routing]
mode = "auto"

[routing.auto]
rules_first = true
exclude = ["m1", "m2"]
budget_usd = 5.0
long_input_tokens = 12000
""",
    )
    assert cfg.routing.mode == "auto"
    assert cfg.routing.auto.rules_first is True
    assert cfg.routing.auto.exclude == ["m1", "m2"]
    assert cfg.routing.auto.budget_usd == 5.0
    assert cfg.routing.auto.long_input_tokens == 12000


def test_routing_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """All routing modes are accepted."""
    for mode in ["user-defined", "auto", "manual"]:
        cfg = _load(
            tmp_path,
            monkeypatch,
            body=f"""\
[routing]
mode = "{mode}"
""",
        )
        assert cfg.routing.mode == mode


def test_empty_routing_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Empty [routing] section uses defaults."""
    cfg = _load(
        tmp_path,
        monkeypatch,
        body="""\
[routing]
""",
    )
    assert cfg.routing.mode == "manual"
    assert cfg.routing.rules == []
    assert cfg.routing.fallback.model == ""


def test_disabled_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Disabled routing rule parses correctly."""
    cfg = _load(
        tmp_path,
        monkeypatch,
        body="""\
[routing]
mode = "user-defined"

[[routing.rules]]
name = "disabled-rule"
model = "test-model"
enabled = false
""",
    )
    assert len(cfg.routing.rules) == 1
    assert cfg.routing.rules[0].enabled is False
