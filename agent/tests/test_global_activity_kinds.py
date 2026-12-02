"""The global notifications channel: what it carries, and what it suppresses.

Two invariants, both easy to regress in opposite directions:

1. The whitelist stays narrow. ``turn_started``/``turn_settled`` are global
   because they fire exactly twice per turn; ``delta``/``tool_call`` must stay
   per-session because they fire per token and per iteration, and fanning
   those out to every connected client is the firehose the whitelist exists to
   prevent.

2. Surface ownership suppresses *prompts*, not activity. A Telegram-bound or
   Chrome-panel session hands off its questions, but its turns still belong in
   the web UI's running-task list and still light up its bot — so the activity
   kinds must survive the suppression check.
"""

from __future__ import annotations

from nexus.server.hitl_routing import PROMPT_KINDS
from nexus.server.routes.notifications import _suppress_web_prompt
from nexus.server.session_store.pubsub import _GLOBAL_HITL_KINDS

ACTIVITY_KINDS = (
    "job_started",
    "job_done",
    "browser_event",
    "voice_ack",
    "settings_changed",
    "turn_started",
    "turn_settled",
)


def test_turn_lifecycle_is_global():
    """Per-bot "in action" state needs these cross-session."""
    assert "turn_started" in _GLOBAL_HITL_KINDS
    assert "turn_settled" in _GLOBAL_HITL_KINDS


def test_per_token_kinds_stay_session_scoped():
    """The firehose guard. Widening this is a performance regression."""
    for kind in ("delta", "tool_call", "tool_result", "iter", "reply"):
        assert kind not in _GLOBAL_HITL_KINDS, f"{kind} must not fan out globally"


def test_prompt_kinds_are_a_subset_of_the_global_whitelist():
    assert PROMPT_KINDS <= _GLOBAL_HITL_KINDS


def test_activity_kinds_are_never_suppressed(monkeypatch):
    """Even when another surface owns the session's prompts.

    ``suppress_web_prompt`` is forced True to stand in for a Telegram-bound or
    Chrome-panel session; no DB is touched.
    """
    monkeypatch.setattr(
        "nexus.server.hitl_routing.suppress_web_prompt", lambda _sid: True
    )
    for kind in ACTIVITY_KINDS:
        assert _suppress_web_prompt(kind, "s1") is False, (
            f"{kind} was hidden from the web UI because another surface owns "
            "the session's prompts — activity is not a prompt"
        )


def test_prompt_kinds_are_still_suppressed(monkeypatch):
    monkeypatch.setattr(
        "nexus.server.hitl_routing.suppress_web_prompt", lambda _sid: True
    )
    for kind in sorted(PROMPT_KINDS):
        assert _suppress_web_prompt(kind, "s1") is True, (
            f"{kind} must not be duplicated in the web dialog"
        )


def test_prompt_kinds_pass_when_no_other_surface_owns_them(monkeypatch):
    monkeypatch.setattr(
        "nexus.server.hitl_routing.suppress_web_prompt", lambda _sid: False
    )
    for kind in sorted(PROMPT_KINDS):
        assert _suppress_web_prompt(kind, "s1") is False


def test_activity_kinds_skip_the_lookup_entirely(monkeypatch):
    """Gating on kind also keeps two SQLite queries off activity traffic."""
    calls: list[str] = []

    def _tracked(sid: str) -> bool:
        calls.append(sid)
        return False

    monkeypatch.setattr("nexus.server.hitl_routing.suppress_web_prompt", _tracked)
    for kind in ACTIVITY_KINDS:
        _suppress_web_prompt(kind, "s1")
    assert calls == [], "activity events must not trigger the ownership lookup"
