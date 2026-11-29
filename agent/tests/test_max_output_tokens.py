"""Tests for the per-model + global ``max_output_tokens`` setting.

Covers:
- ``OpenAIProvider`` conditionally forwards ``max_tokens`` in the JSON payload.
- ``AnthropicProvider`` safe-floor fallback + rejected-cap rescue retry.
- ``LoomProviderAdapter`` resolves per-call max_tokens via the injected callback.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from nexus.agent.llm.auth import StaticBearerAuth
from nexus.agent.llm.openai import OpenAIProvider
from nexus.agent.llm.types import ChatMessage, Role


def _capture_handler(captured: list[dict[str, Any]]):
    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "id": "x",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
        )
    return handler


async def _provider_with_transport(transport: httpx.MockTransport) -> OpenAIProvider:
    p = OpenAIProvider(base_url="http://fake/v1", auth=StaticBearerAuth("k"), model="m")
    p._client = httpx.AsyncClient(transport=transport)  # type: ignore[attr-defined]
    return p


async def test_openai_omits_max_tokens_when_unset() -> None:
    captured: list[dict[str, Any]] = []
    p = await _provider_with_transport(httpx.MockTransport(_capture_handler(captured)))
    await p.chat([ChatMessage(role=Role.USER, content="hi")])
    assert captured, "request did not reach mock transport"
    assert "max_tokens" not in captured[0]


async def test_openai_forwards_max_tokens_when_set() -> None:
    captured: list[dict[str, Any]] = []
    p = await _provider_with_transport(httpx.MockTransport(_capture_handler(captured)))
    await p.chat([ChatMessage(role=Role.USER, content="hi")], max_tokens=8000)
    assert captured[0].get("max_tokens") == 8000


async def test_stream_payload_opts_into_usage_frame() -> None:
    """stream_options.include_usage é o opt-in do frame de usage em
    streams OpenAI-compat — sem ele o done event reporta 0/0 tokens."""
    p = await _provider_with_transport(httpx.MockTransport(_capture_handler([])))
    payload = p._build_payload(
        "m", [ChatMessage(role=Role.USER, content="hi")], None, None, stream=True
    )
    assert payload["stream"] is True
    assert payload["stream_options"] == {"include_usage": True}


async def test_strict_compat_omits_stream_options() -> None:
    p = OpenAIProvider(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        auth=StaticBearerAuth("k"),
        model="m",
    )
    payload = p._build_payload(
        "m", [ChatMessage(role=Role.USER, content="hi")], None, None, stream=True
    )
    assert "stream_options" not in payload


async def test_openai_strict_compat_strips_penalties_for_gemini() -> None:
    """Gemini's OpenAI-compat endpoint is proto-validated and rejects
    unknown fields (frequency_penalty, presence_penalty) with HTTP 400
    INVALID_ARGUMENT. We detect the host and omit those fields.

    Other compat providers silently ignore the fields, so leaving them
    in for openai.com / groq.com / etc. is harmless and keeps the
    nexus.agent anti-degeneration tuning live."""
    captured: list[dict[str, Any]] = []
    transport = httpx.MockTransport(_capture_handler(captured))
    # Gemini's compat endpoint hostname triggers strict mode.
    p = OpenAIProvider(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        auth=StaticBearerAuth("k"),
        model="gemini-2.5-flash",
        frequency_penalty=0.3,
        presence_penalty=0.2,
    )
    p._client = httpx.AsyncClient(transport=transport)  # type: ignore[attr-defined]
    await p.chat([ChatMessage(role=Role.USER, content="hi")])
    sent = captured[0]
    assert "frequency_penalty" not in sent
    assert "presence_penalty" not in sent


async def test_openai_non_strict_keeps_penalties_for_openai() -> None:
    """For openai.com (and most compat providers) the fields are
    forwarded as before — the strict-compat gate must NOT regress them."""
    captured: list[dict[str, Any]] = []
    transport = httpx.MockTransport(_capture_handler(captured))
    p = OpenAIProvider(
        base_url="https://api.openai.com/v1",
        auth=StaticBearerAuth("k"),
        model="gpt-4o-mini",
        frequency_penalty=0.3,
        presence_penalty=0.0,
    )
    p._client = httpx.AsyncClient(transport=transport)  # type: ignore[attr-defined]
    await p.chat([ChatMessage(role=Role.USER, content="hi")])
    sent = captured[0]
    assert sent.get("frequency_penalty") == 0.3
    # presence_penalty stays omitted because it was 0.0 (existing
    # "only emit non-zero" behavior).
    assert "presence_penalty" not in sent


async def test_anthropic_falls_back_to_8192(monkeypatch: pytest.MonkeyPatch) -> None:
    """Anthropic API requires max_tokens — verify the safe-floor fallback when
    unset (8192: valid for every 3.5+/4.x model, unlike the legacy 4096 that
    truncated long replies) and the value forwarded otherwise."""
    from nexus.agent.llm.anthropic import AnthropicProvider

    captured: list[dict[str, Any]] = []

    class FakeMsg:
        def __init__(self) -> None:
            self.content = []
            self.stop_reason = "end_turn"
            self.usage = None

    class FakeMessages:
        async def create(self, **kwargs: Any) -> Any:
            captured.append(kwargs)
            return FakeMsg()

    class FakeClient:
        def __init__(self, **_: Any) -> None:
            self.messages = FakeMessages()

    p = AnthropicProvider(api_key="k", model="claude-x")
    p._client = FakeClient()  # type: ignore[attr-defined]
    await p.chat([ChatMessage(role=Role.USER, content="hi")])
    await p.chat([ChatMessage(role=Role.USER, content="hi")], max_tokens=12000)
    assert captured[0]["max_tokens"] == 8192
    assert captured[1]["max_tokens"] == 12000


async def test_anthropic_rescues_rejected_max_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 400 that states the real ceiling becomes a clamped retry — and the
    learned cap applies to later calls (see llm/max_output.py)."""
    from nexus.agent.llm import max_output as mo
    from nexus.agent.llm.anthropic import AnthropicProvider

    mo._LEARNED.clear()
    captured: list[dict[str, Any]] = []

    class FakeMsg:
        content: list[str] = []
        stop_reason = "end_turn"
        usage = None

    class FakeMessages:
        async def create(self, **kwargs: Any) -> Any:
            captured.append(kwargs)
            if len(captured) == 1:
                err = Exception(
                    "max_tokens: 32768 > 8192, which is the maximum allowed "
                    "number of tokens"
                )
                err.status_code = 400
                raise err
            return FakeMsg()

    class FakeClient:
        def __init__(self, **_: Any) -> None:
            self.messages = FakeMessages()

    p = AnthropicProvider(api_key="k", model="claude-x")
    p._client = FakeClient()  # type: ignore[attr-defined]
    await p.chat([ChatMessage(role=Role.USER, content="hi")], max_tokens=32_768)
    # First call was the rejected request, second the clamped retry.
    assert captured[0]["max_tokens"] == 32_768
    assert captured[1]["max_tokens"] == 8_192
    # The ceiling was remembered and clamps a fresh call without a retry.
    assert captured[1] is captured[-1]
    await p.chat([ChatMessage(role=Role.USER, content="hi")], max_tokens=32_768)
    assert captured[2]["max_tokens"] == 8_192
    assert len(captured) == 3
    mo._LEARNED.clear()


async def test_loom_adapter_resolves_max_tokens_per_call() -> None:
    import loom.types as lt

    from nexus.agent._loom_bridge.adapter import LoomProviderAdapter
    from nexus.agent.llm.types import ChatResponse, StopReason, Usage

    captured: list[dict[str, Any]] = []

    class FakeProvider:
        async def chat(self, messages, *, tools=None, model=None, max_tokens=None) -> ChatResponse:
            captured.append({"model": model, "max_tokens": max_tokens})
            return ChatResponse(
                content="ok",
                tool_calls=[],
                stop_reason=StopReason.STOP,
                usage=Usage(),
            )

    resolved: dict[str, int] = {"fast": 0, "long": 16384}

    adapter = LoomProviderAdapter(
        FakeProvider(),  # type: ignore[arg-type]
        max_tokens_for=lambda m: resolved.get(m or "", 0),
    )
    await adapter.chat([lt.ChatMessage(role=lt.Role.USER, content="hi")], model="fast")
    await adapter.chat([lt.ChatMessage(role=lt.Role.USER, content="hi")], model="long")
    assert captured[0]["max_tokens"] is None  # 0 → None (omit)
    assert captured[1]["max_tokens"] == 16384


def test_modelentry_persists_max_output_tokens(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ModelEntry round-trips max_output_tokens through TOML save/load."""
    from nexus import config_file

    cfg_path = tmp_path / "config.toml"
    monkeypatch.setattr(config_file, "CONFIG_PATH", cfg_path)

    cfg = config_file.default_config()
    cfg.models.append(
        config_file.ModelEntry(
            id="x", provider="anthropic", model_name="claude", max_output_tokens=12000,
        )
    )
    cfg.agent.default_max_output_tokens = 8000
    config_file.save(cfg)

    reloaded = config_file.load()
    assert reloaded.agent.default_max_output_tokens == 8000
    by_id = {m.id: m for m in reloaded.models}
    assert by_id["x"].max_output_tokens == 12000
