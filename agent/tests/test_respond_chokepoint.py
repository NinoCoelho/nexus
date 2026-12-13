"""``POST /chat/{sid}/respond`` as the single answer chokepoint (fase 0).

Every surface (web bell, Chrome panel, iOS, push handler) answers a
parked ``ask_user`` with one POST and gets 204; the server records the
answer and drives the resume as a detached task — deltas fan out on the
session bus, history is persisted, ``turn_settled`` closes reconnect
streams. Covers the 6-scenario matrix of the multi-user plan §4:

1. late answer (parked row) resumes server-side,
2. resume after a "restart" (durable row, fresh agent/app),
3. interleaved turns survive (append, never replace),
4. corrupt snapshot cancels cleanly + notifies (no swallowed answers),
5. duplicate answers are idempotent,
6. expired/cancelled rows get explicit 409s with the reason.

The live-path regression (turn still waiting on the broker future) is
covered by ``test_server_sse.py``'s end-to-end tests, which keep the
pre-chokepoint contract.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from nexus.agent.llm import ChatMessage, Role
from nexus.server.services.hitl_resume import (
    prepare_parked_resume,
    start_detached_resume,
)
from nexus.server.session_store import SessionStore

SNAPSHOT = [{"role": "user", "content": "hi"}]


def _park(
    store: SessionStore,
    sid: str,
    request_id: str = "req1",
    *,
    backfill: bool = True,
) -> None:
    store.persist_hitl_pending(
        session_id=sid,
        request_id=request_id,
        tool_call_id="tc1",
        kind="text",
        prompt="Proceed?",
        choices=None,
        fields=None,
        form_title=None,
        form_description=None,
        default=None,
        timeout_seconds=300,
    )
    if backfill:
        store.update_hitl_pending_snapshot(request_id, json.dumps(SNAPSHOT))


class FakeAgent:
    """Mirrors the real ``continue_after_hitl`` output contract: the done
    event's message list is snapshot + TOOL(answer) + reply."""

    def __init__(
        self,
        reply: str = "resumed!",
        snapshot: list[dict[str, Any]] | None = None,
        include_tool: bool = True,
    ) -> None:
        self.reply = reply
        self.snapshot = SNAPSHOT if snapshot is None else snapshot
        self.include_tool = include_tool
        self.calls: list[dict[str, Any]] = []

    async def continue_after_hitl(self, *, session_id, request_id, answer):
        self.calls.append(
            {"session_id": session_id, "request_id": request_id, "answer": answer}
        )
        msgs = [ChatMessage(**m) for m in self.snapshot]
        if self.include_tool:
            msgs.append(
                ChatMessage(
                    role=Role.TOOL,
                    content=str(answer),
                    tool_call_id="tc1",
                    name="ask_user",
                )
            )
        msgs.append(ChatMessage(role=Role.ASSISTANT, content=self.reply))
        yield {
            "type": "done",
            "session_id": session_id,
            "reply": self.reply,
            "messages": msgs,
            "usage": {
                "model": "m",
                "input_tokens": 1,
                "output_tokens": 1,
                "tool_calls": 0,
            },
        }


# ── unit: detached resume ────────────────────────────────────────────


async def test_detached_resume_runs_and_persists(tmp_path: Path) -> None:
    store = SessionStore(db_path=tmp_path / "s.sqlite")
    s = store.create()
    _park(store, s.id)
    prepared = await prepare_parked_resume(
        store, session_id=s.id, request_id="req1", raw_answer="ans"
    )
    assert prepared is not None and not prepared.duplicate
    assert prepared.snapshot_len == len(SNAPSHOT)
    assert prepared.prompt == "Proceed?"

    agent = FakeAgent(reply="resumed!")
    registry: dict[str, asyncio.Task] = {}
    task = start_detached_resume(agent, store, prepared, task_registry=registry)
    await asyncio.wait_for(task, timeout=5)

    assert agent.calls == [
        {"session_id": s.id, "request_id": "req1", "answer": "ans"}
    ]
    assert store.get_hitl_pending("req1")["status"] == "answered"
    hist = store.get(s.id).history
    assert hist and hist[-1].content == "resumed!"
    # Terminal bus marker for streamers (reconnect streams finalize on it).
    assert any(ev.kind == "turn_settled" for _, ev in store._replay.get(s.id, []))
    # Registry cleanup ran inside the detached task.
    assert s.id not in registry


async def test_detached_resume_survives_agent_crash(tmp_path: Path) -> None:
    """A crashing resume must not leave the row parked or the task hung."""
    store = SessionStore(db_path=tmp_path / "s.sqlite")
    s = store.create()
    _park(store, s.id)
    prepared = await prepare_parked_resume(
        store, session_id=s.id, request_id="req1", raw_answer="ans"
    )

    class Boom(FakeAgent):
        async def continue_after_hitl(self, **kw):
            self.calls.append(kw)
            raise RuntimeError("boom")
            yield  # pragma: no cover — keeps this an async generator

    task = start_detached_resume(Boom(), store, prepared)
    await asyncio.wait_for(task, timeout=5)
    assert store.get_hitl_pending("req1")["status"] == "answered"
    replay = store._replay.get(s.id, [])
    assert any(ev.kind == "error" and "boom" in str(ev.data) for _, ev in replay)


# ── unit: interleaved turns are appended, never replaced ─────────────


async def test_interleaved_turns_survive_resume(tmp_path: Path) -> None:
    store = SessionStore(db_path=tmp_path / "s.sqlite")
    s = store.create()
    _park(store, s.id)
    # The parking turn persisted 2 store messages (user + empty assistant).
    store.update_hitl_pending_snapshot(
        "req1", json.dumps(SNAPSHOT), parked_store_len=2
    )
    prepared = await prepare_parked_resume(
        store, session_id=s.id, request_id="req1", raw_answer="ans"
    )
    assert prepared is not None and prepared.parked_store_len == 2

    # A full turn ran between the park and the answer.
    interleaved = [
        ChatMessage(role=Role.USER, content="hi"),
        ChatMessage(role=Role.ASSISTANT, content=""),
        ChatMessage(role=Role.USER, content="another question"),
        ChatMessage(role=Role.ASSISTANT, content="interleaved answer"),
    ]
    store.replace_history(s.id, interleaved)

    # FakeAgent final messages = snapshot(1) + TOOL + reply.
    agent = FakeAgent(reply="resumed!")
    task = start_detached_resume(agent, store, prepared)
    await asyncio.wait_for(task, timeout=5)

    hist = store.get(s.id).history
    contents = [m.content or "" for m in hist]
    # The interleaved turn survived the resume.
    assert "another question" in contents
    assert "interleaved answer" in contents
    # The continuation was appended, not swapped in for the history.
    assert contents[-1] == "resumed!"
    assert len(hist) == len(interleaved) + 2  # synthetic user + reply
    synthetic = [
        m for m in hist if m.role.value == "user" and "ans" in (m.content or "")
    ]
    assert synthetic and "Proceed?" in synthetic[0].content


async def test_undiverged_resume_keeps_replace_behaviour(tmp_path: Path) -> None:
    """parked_store_len == live history length → snapshot branch is the
    history (no interleaved turns) — plain persist, no synthetic message."""
    store = SessionStore(db_path=tmp_path / "s.sqlite")
    s = store.create()
    _park(store, s.id)
    store.update_hitl_pending_snapshot(
        "req1", json.dumps(SNAPSHOT), parked_store_len=2
    )
    prepared = await prepare_parked_resume(
        store, session_id=s.id, request_id="req1", raw_answer="ans"
    )
    store.replace_history(
        s.id,
        [ChatMessage(role=Role.USER, content="hi"), ChatMessage(role=Role.ASSISTANT, content="")],
    )
    agent = FakeAgent(reply="resumed!")
    task = start_detached_resume(agent, store, prepared)
    await asyncio.wait_for(task, timeout=5)

    hist = store.get(s.id).history
    contents = [m.content or "" for m in hist]
    # Plain persist = replace with final_messages, which includes the TOOL
    # answer message — the pre-chokepoint contract, unchanged here.
    assert contents == ["hi", "ans", "resumed!"]
    assert not any("pedido pendente" in c for c in contents)


# ── unit: corrupt snapshot cancels cleanly + notifies ────────────────


async def test_empty_snapshot_cancels_and_notifies(tmp_path: Path) -> None:
    store = SessionStore(db_path=tmp_path / "s.sqlite")
    s = store.create()
    _park(store, s.id, backfill=False)
    with pytest.raises(ValueError, match="no resumable snapshot"):
        await prepare_parked_resume(
            store, session_id=s.id, request_id="req1", raw_answer="x"
        )
    row = store.get_hitl_pending("req1")
    assert row is not None and row["status"] == "cancelled"
    replay = store._replay.get(s.id, [])
    assert any(
        ev.kind == "user_request_cancelled"
        and ev.data.get("reason") == "corrupt_snapshot"
        for _, ev in replay
    )


# ── HTTP: the route end-to-end (incl. restart + idempotency) ─────────


async def _serve(tmp_path: Path, db_path: Path) -> tuple[str, Any, Any]:
    """Start uvicorn with a fresh Agent over an EXISTING sessions db —
    the answer arrives in a process that never saw the parking turn."""
    import socket

    import uvicorn

    from nexus.agent.loop import Agent
    from nexus.server.app import create_app
    from nexus.server.settings import SettingsStore
    from nexus.skills.registry import SkillRegistry
    from test_server_sse import FakeProvider, _final_response

    provider = FakeProvider([_final_response("resumed via respond")])
    registry = SkillRegistry(tmp_path / "skills")
    sessions = SessionStore(db_path=db_path)
    agent = Agent(provider=provider, registry=registry)
    app = create_app(
        agent=agent,
        registry=registry,
        sessions=sessions,
        settings_store=SettingsStore(path=tmp_path / "settings.json"),
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", access_log=False)
    )
    task = asyncio.create_task(server.serve())
    for _ in range(1200):
        if server.started:
            break
        await asyncio.sleep(0.025)
    else:  # pragma: no cover — startup guard
        raise RuntimeError("uvicorn did not start")
    return f"http://127.0.0.1:{port}", server, task


async def _wait_for(predicate, timeout: float = 5.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.05)
    return False


async def test_respond_parked_204_then_resume_after_restart(tmp_path: Path) -> None:
    """Park in a store, then answer from a fresh app/agent (restart).
    One POST → 204; the resumed turn lands in the history server-side."""
    db_path = tmp_path / "sessions.sqlite"
    store = SessionStore(db_path=db_path)
    s = store.create()
    _park(store, s.id, "reqR")

    base, server, task = await _serve(tmp_path, db_path)
    try:
        async with httpx.AsyncClient(timeout=10.0) as c:
            resp = await c.post(
                f"{base}/chat/{s.id}/respond",
                json={"request_id": "reqR", "answer": "my answer"},
            )
        assert resp.status_code == 204

        # The detached resume drives the real Agent against the durable row.
        assert await _wait_for(
            lambda: (store.get_hitl_pending("reqR") or {}).get("status") == "answered"
        )
        assert await _wait_for(
            lambda: bool(store.get(s.id).history)
            and store.get(s.id).history[-1].content == "resumed via respond"
        )

        # Duplicate from another surface → idempotent 204, no second turn.
        async with httpx.AsyncClient(timeout=10.0) as c:
            dup = await c.post(
                f"{base}/chat/{s.id}/respond",
                json={"request_id": "reqR", "answer": "other answer"},
            )
        assert dup.status_code == 204
        hist = store.get(s.id).history
        assert hist and hist[-1].content == "resumed via respond"
    finally:
        server.should_exit = True
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5.0)


async def test_respond_error_cases(tmp_path: Path) -> None:
    """Unknown → 404; expired/cancelled → 409 with reason; corrupt
    snapshot → 409, row cancelled, bell notified."""
    db_path = tmp_path / "sessions.sqlite"
    store = SessionStore(db_path=db_path)
    s = store.create()
    _park(store, s.id, "reqExp", backfill=True)
    store.cancel_hitl_pending("reqExp", reason="expired")
    _park(store, s.id, "reqCan", backfill=True)
    store.cancel_hitl_pending("reqCan", reason="cancelled")
    _park(store, s.id, "reqDead", backfill=False)
    # ask_user published the prompt before parking — that's what creates
    # the hitl_events row the cancellation mirrors into.
    from nexus.server.events import SessionEvent

    store.publish(
        s.id,
        SessionEvent(
            kind="user_request",
            data={"request_id": "reqDead", "prompt": "Proceed?", "kind": "text"},
        ),
    )

    base, server, task = await _serve(tmp_path, db_path)
    try:
        async with httpx.AsyncClient(timeout=10.0) as c:
            unknown = await c.post(
                f"{base}/chat/{s.id}/respond",
                json={"request_id": "nope", "answer": "x"},
            )
            assert unknown.status_code == 404

            expired = await c.post(
                f"{base}/chat/{s.id}/respond",
                json={"request_id": "reqExp", "answer": "x"},
            )
            assert expired.status_code == 409
            assert expired.json()["detail"]["reason"] == "expired"

            cancelled = await c.post(
                f"{base}/chat/{s.id}/respond",
                json={"request_id": "reqCan", "answer": "x"},
            )
            assert cancelled.status_code == 409
            assert cancelled.json()["detail"]["reason"] == "cancelled"

            dead = await c.post(
                f"{base}/chat/{s.id}/respond",
                json={"request_id": "reqDead", "answer": "x"},
            )
            assert dead.status_code == 409
            row = store.get_hitl_pending("reqDead")
            assert row is not None and row["status"] == "cancelled"
            # Bell history mirrored (persisted in hitl_events — observable
            # across instances, unlike the in-memory replay).
            assert any(
                ev.get("status") == "cancelled"
                and ev.get("reason") == "corrupt_snapshot"
                for ev in store.list_hitl_events(limit=50)
            )
    finally:
        server.should_exit = True
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5.0)
