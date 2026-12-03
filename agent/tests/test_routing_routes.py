"""HTTP-level tests for the routing endpoints.

PATCH /routing/mode (mode + rules_first), GET /routing/rules (auto block),
and POST /routing/test (real pipeline preview — rules + auto engine).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from nexus import config_file
from nexus.agent.llm import ChatMessage, ChatResponse, LLMProvider, StopReason, ToolSpec
from nexus.agent.loop import Agent
from nexus.config_schema import ModelEntry, NexusConfig
from nexus.server.app import create_app
from nexus.server.session_store import SessionStore
from nexus.server.settings import SettingsStore
from nexus.skills.registry import SkillRegistry


class _NoopProvider(LLMProvider):
    async def chat(
        self,
        messages: list[ChatMessage],
        *,
        tools: list[ToolSpec] | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> ChatResponse:
        return ChatResponse(content="", stop_reason=StopReason.STOP)


def _cfg() -> NexusConfig:
    return NexusConfig(
        models=[
            ModelEntry(id="m-fast", provider="p", model_name="gpt-4o-mini", tier="fast"),
            ModelEntry(id="m-bal", provider="p", model_name="some-model", tier="balanced"),
        ]
    )


@pytest_asyncio.fixture
async def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    # Routing routes save config — point CONFIG_PATH at tmp so the dev's
    # real ~/.nexus/config.toml is never touched.
    config_path = tmp_path / "config.toml"
    monkeypatch.setattr(config_file, "CONFIG_PATH", config_path)
    config_file.save(_cfg())

    sessions = SessionStore(db_path=tmp_path / "sessions.sqlite")
    settings = SettingsStore(path=tmp_path / "settings.json")
    registry = SkillRegistry(tmp_path / "skills")
    agent = Agent(provider=_NoopProvider(), registry=registry)
    app = create_app(
        agent=agent,
        registry=registry,
        sessions=sessions,
        settings_store=settings,
        nexus_cfg=config_file.load(),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def test_get_routing_rules_exposes_auto(client: httpx.AsyncClient) -> None:
    res = await client.get("/routing/rules")
    assert res.status_code == 200
    body = res.json()
    assert body["mode"] == "manual"
    assert body["auto"]["rules_first"] is False
    assert body["auto"]["exclude"] == []
    assert body["auto"]["budget_usd"] == 0.0
    assert body["auto"]["long_input_tokens"] == 8000


async def test_set_routing_mode_with_rules_first(client: httpx.AsyncClient) -> None:
    res = await client.patch(
        "/routing/mode", json={"mode": "auto", "rules_first": True}
    )
    assert res.status_code == 200
    body = res.json()
    assert body == {"mode": "auto", "rules_first": True}

    # Survives a reload from disk (config was actually saved).
    cfg = config_file.load()
    assert cfg.routing.mode == "auto"
    assert cfg.routing.auto.rules_first is True


async def test_set_routing_mode_rejects_unknown(client: httpx.AsyncClient) -> None:
    res = await client.patch("/routing/mode", json={"mode": "bogus"})
    assert res.status_code == 400


async def test_routing_test_uses_auto_engine(client: httpx.AsyncClient) -> None:
    await client.patch("/routing/mode", json={"mode": "auto"})
    res = await client.post("/routing/test", json={"message": "hey there"})
    assert res.status_code == 200
    body = res.json()
    assert body["mode"] == "auto"
    assert body["signal"] == "quick"
    assert body["routed"] is True
    # The only fast-tier model is auto-picked for a quick turn.
    assert body["model"] == "m-fast"
    assert body["matched_rule"] is None


async def test_routing_test_runs_rules(client: httpx.AsyncClient) -> None:
    await client.patch("/routing/mode", json={"mode": "auto", "rules_first": True})
    rule = {
        "name": "web-rule",
        "match": {"surface": "web"},
        "model": "m-bal",
        "priority": 100,
        "enabled": True,
    }
    created = await client.post("/routing/rules", json=rule)
    assert created.status_code == 201

    res = await client.post("/routing/test", json={"message": "hey there"})
    body = res.json()
    assert body["matched_rule"] == "web-rule"
    assert body["model"] == "m-bal"
    assert body["signal"] is None


async def test_routing_test_manual_passthrough(client: httpx.AsyncClient) -> None:
    res = await client.post("/routing/test", json={"message": "hey there"})
    body = res.json()
    assert body["mode"] == "manual"
    assert body["routed"] is False
    # No rule/signal: the caller's model passes through unchanged (empty
    # here — the fixture config sets no default_model).
    assert body["model"] == ""
    assert body["matched_rule"] is None
    assert body["signal"] is None
