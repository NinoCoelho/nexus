"""Output-cap resolution + truncation auto-continue.

Covers the three layers that make ``stop_reason=length`` invisible to the
user:

* the registry + computed cap (``loop/overflow.py``) — every request carries
  an explicit, as-large-as-safe ``max_tokens`` instead of letting the server
  pick a silent 1-4K default;
* the learned-cap correction loop (``llm/max_output.py``) — a strict server's
  "max_tokens too large, at most N" 400 becomes a clamped retry, not a dead
  turn;
* the agent loop's auto-continue — a genuine truncation resumes the model and
  stitches the rounds into one reply, only surfacing when the budget is
  exhausted.
"""

from types import SimpleNamespace

import loom.types as lt
import pytest

from nexus.agent.llm import max_output as mo
from nexus.agent.loop.agent import (
    _CONTINUE_INSTRUCTION,
    Agent,
    _stitch_continuations,
    _StreamTurnState,
)
from nexus.agent.loop.overflow import (
    OUTPUT_HEADROOM_TOKENS,
    TOOLS_AND_SYSTEM_OVERHEAD,
    invalidate_measured_overhead,
    known_max_output,
    resolved_output_cap,
    set_measured_overhead,
    smart_output_cap,
)


@pytest.fixture(autouse=True)
def _clean_state():
    """Isolate the module-level learned-cap cache and the measured overhead."""
    mo._LEARNED.clear()
    invalidate_measured_overhead()
    yield
    mo._LEARNED.clear()
    invalidate_measured_overhead()


# ── registry + computed cap ──────────────────────────────────────────────


def test_known_max_output_exact_and_family():
    assert known_max_output("claude-sonnet-4-5") == 64_000
    assert known_max_output("gpt-4o") == 16_384
    # Family prefixes catch ids the exact table doesn't list.
    assert known_max_output("qwen3.6-35b-a3b-mlx-4bit") == 16_384
    assert known_max_output("provider/qwen3.6-35b") == 16_384  # path stripped
    assert known_max_output("some-future-claude-model") == 32_000
    assert known_max_output("claude-3.5-haiku") == 8_192  # 3-5 beats plain claude-3
    assert known_max_output("totally-unknown-model") == 0
    assert known_max_output("") == 0


def test_smart_output_cap_clamps_to_window_bound():
    cap = smart_output_cap("qwen3.6-35b-a3b-mlx-4bit")
    # Family says 16_384, but the bound (headroom + measured-floor overhead)
    # is what a near-full window can still accept — and it wins here.
    assert cap == OUTPUT_HEADROOM_TOKENS + TOOLS_AND_SYSTEM_OVERHEAD
    # A tiny family cap wins over the bound: strict APIs must never see an
    # over-ceiling request.
    assert smart_output_cap("claude-3-5-haiku") == 8_192
    # Tiny configured windows clamp to half the window.
    assert smart_output_cap("qwen3.6-35b", configured_window=8_192) == 4_096


def test_smart_output_cap_measured_overhead_raises_bound():
    # A real measurement (~13K on a default install) raises the bound above
    # the 7K floor — the cap tracks it instead of the constant (family cap
    # 128K for gpt-5 stays above the bound, so the bound wins).
    set_measured_overhead(13_000)
    cap = smart_output_cap("gpt-5")
    assert cap == OUTPUT_HEADROOM_TOKENS + 13_000
    # And the unknown model still uses its conservative 8K default.
    assert smart_output_cap("totally-unknown-model") == 8_192


def test_resolved_output_cap_order():
    per_model = SimpleNamespace(
        id="m1",
        model_name="glm-5.3",
        max_output_tokens=4_096,
        context_window=0,
    )
    cfg = SimpleNamespace(
        models=[per_model],
        agent=SimpleNamespace(default_max_output_tokens=32_768),
    )
    # Per-model explicit wins over the global.
    assert resolved_output_cap(cfg, "m1") == 4_096
    assert resolved_output_cap(cfg, "glm-5.3") == 4_096
    # Global explicit wins over the computed fallback.
    assert resolved_output_cap(cfg, "other-model") == 32_768
    # Nothing configured anywhere → computed.
    cfg2 = SimpleNamespace(
        models=[], agent=SimpleNamespace(default_max_output_tokens=0)
    )
    assert (
        resolved_output_cap(cfg2, "qwen3.6-35b")
        == smart_output_cap("qwen3.6-35b")
    )
    # No cfg at all still never returns 0.
    assert resolved_output_cap(None, "qwen3.6-35b") > 0


# ── learned caps ─────────────────────────────────────────────────────────────


def test_parse_rejected_max_tokens():
    assert mo.parse_rejected_max_tokens(
        400,
        'max_tokens is too large: 30000. This model supports at most 8192.',
    ) == 8_192
    assert mo.parse_rejected_max_tokens(
        400, "max_tokens: 16384 > 8192, which is the maximum allowed "
        "number of tokens"
    ) == 8_192
    # Non-400s, unrelated bodies, and implausible numbers are ignored.
    assert mo.parse_rejected_max_tokens(429, "at most 8192") is None
    assert mo.parse_rejected_max_tokens(400, "invalid model name") is None
    assert mo.parse_rejected_max_tokens(400, "max_tokens port 8080 bad") is None


def test_learned_cap_remember_and_clamp():
    mo.remember_learned_cap("glm-5.3", 8_192)
    mo.remember_learned_cap("glm-5.3", 16_384)  # higher: ignored, lowest wins
    assert mo.learned_cap("glm-5.3") == 8_192
    assert mo.clamp_with_learned("glm-5.3", 32_768) == 8_192
    assert mo.clamp_with_learned("glm-5.3", 4_096) == 4_096  # already below
    assert mo.clamp_with_learned("unknown", 32_768) == 32_768
    assert mo.clamp_with_learned("unknown", None) is None


# ── transcript stitching ─────────────────────────────────────────────────────


def test_stitch_merges_rounds_and_drops_marker():
    working = [
        lt.ChatMessage(role=lt.Role.USER, content="write me a long essay"),
        lt.ChatMessage(role=lt.Role.ASSISTANT, content="part one"),
        lt.ChatMessage(role=lt.Role.USER, content=_CONTINUE_INSTRUCTION),
        lt.ChatMessage(role=lt.Role.ASSISTANT, content="part two"),
    ]
    _stitch_continuations(working)
    assert [(m.role, m.content) for m in working] == [
        (lt.Role.USER, "write me a long essay"),
        (lt.Role.ASSISTANT, "part onepart two"),
    ]


def test_stitch_keeps_tool_calls_from_later_round():
    tcs = [lt.ToolCall(id="tc1", name="vault_read", arguments="{}")]
    working = [
        lt.ChatMessage(role=lt.Role.USER, content="q"),
        lt.ChatMessage(role=lt.Role.ASSISTANT, content="part one"),
        lt.ChatMessage(role=lt.Role.USER, content=_CONTINUE_INSTRUCTION),
        lt.ChatMessage(
            role=lt.Role.ASSISTANT, content="part two", tool_calls=tcs
        ),
        lt.ChatMessage(role=lt.Role.TOOL, content="result", tool_call_id="tc1"),
    ]
    _stitch_continuations(working)
    assert len(working) == 3
    merged = working[1]
    assert merged.content == "part onepart two"
    assert merged.tool_calls == tcs
    # The tool message must still directly follow its assistant message.
    assert working[2].tool_call_id == "tc1"


def test_stitch_leaves_normal_history_untouched():
    working = [
        lt.ChatMessage(role=lt.Role.USER, content="q"),
        lt.ChatMessage(role=lt.Role.ASSISTANT, content="a"),
        lt.ChatMessage(role=lt.Role.USER, content="another question"),
    ]
    snapshot = [(m.role, m.content) for m in working]
    _stitch_continuations(working)
    assert [(m.role, m.content) for m in working] == snapshot


# ── auto-continue decision ───────────────────────────────────────────────────


def _make_state(full_text: str, pending_tcs: bool = False) -> _StreamTurnState:
    from nexus.agent.loop.reasoning import ReasoningTracker
    from nexus.agent.loop.stream_translator import StreamTranslator

    tr = StreamTranslator(
        on_event=lambda *a, **k: None,
        reasoning=ReasoningTracker(),
        adapter=None,
        history_snapshot=[],
        user_msg_content="write a long essay",
    )
    if full_text:
        for ev in ({"type": "content_delta", "delta": full_text},):
            tr.translate(ev, "content_delta")
    if pending_tcs:
        tr.pending_tcs[0] = {"id": "tc1", "name": "t", "arguments": "{}"}
    return _StreamTurnState(
        session_id="s",
        model_id="qwen3.6-35b",
        ctx_window=128_000,
        user_msg_content="write a long essay",
        adapter=None,
        reasoning=ReasoningTracker(),
        tr=tr,
        retry_mgr=SimpleNamespace(delta_emitted=False),
        history_snapshot=[],
        loom_messages=[],
        _tool_budget=0,
    )


class _StubAgent:
    """Just the surface ``_maybe_auto_continue`` touches — avoids building a
    full Agent (which wires the whole loom stack). The budget method is the
    real one, bound against the stub's ``_nexus_cfg``."""

    _auto_continue_budget = Agent._auto_continue_budget

    def __init__(self, nexus_cfg=None):
        self._nexus_cfg = nexus_cfg
        self.restarts: list[object] = []

    def _restart_loom_stream(self, st):
        self.restarts.append(st)


def test_auto_continue_happy_path():
    stub = _StubAgent()
    st = _make_state("partial reply")
    assert Agent._maybe_auto_continue(stub, st) is True
    assert st.auto_continue_used == 1
    assert len(stub.restarts) == 1
    roles = [m.role for m in st.tr.working_messages]
    assert roles == [lt.Role.ASSISTANT, lt.Role.USER]
    assert st.tr.working_messages[0].content == "partial reply"
    assert st.tr.working_messages[1].content == _CONTINUE_INSTRUCTION


def test_auto_continue_budget_and_disable():
    cfg = SimpleNamespace(agent=SimpleNamespace(auto_continue_max=0))
    stub = _StubAgent(cfg)
    st = _make_state("partial")
    assert Agent._maybe_auto_continue(stub, st) is False  # feature disabled
    assert stub.restarts == []

    stub2 = _StubAgent()
    st2 = _make_state("partial")
    st2.auto_continue_used = 2  # default budget exhausted
    assert Agent._maybe_auto_continue(stub2, st2) is False


def test_auto_continue_refuses_mid_tool_call_and_empty_reply():
    stub = _StubAgent()
    st = _make_state("partial", pending_tcs=True)
    assert Agent._maybe_auto_continue(stub, st) is False
    st2 = _make_state("")
    assert Agent._maybe_auto_continue(stub, st2) is False
    assert stub.restarts == []


def test_default_budget_read():
    agent_like = _StubAgent(SimpleNamespace(agent=SimpleNamespace(auto_continue_max=5)))
    assert Agent._auto_continue_budget(agent_like) == 5
    assert Agent._auto_continue_budget(_StubAgent()) == 2  # schema default
