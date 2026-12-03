"""POST /sessions/{id}/clear-context — "let's talk about another thing".

The rotation must never abandon the single-thread-per-bot model: the pointer
moves, the old chat is soft-archived (restorable, still recallable), and the
successor carries an archival summary note. The coordinator's rotation is the
config-level special case: its master session id lives in ``[coordinator]``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from nexus.agent.llm import ChatMessage, ChatResponse, LLMProvider, Role, StopReason, ToolSpec
from nexus.agent.loop import Agent
from nexus.agent.loop.summarize import load_session_summary
from nexus.server.app import create_app
from nexus.server.session_store import SessionStore
from nexus.server.settings import SettingsStore
from nexus.skills.registry import SkillRegistry

_ARCHIVE_NOTE = "## Session Memory\n\n- **Topics:** quarterly planning"


class _ArchiveProvider(LLMProvider):
    """Summarizer stub: always returns a small archival note."""

    async def chat(
        self,
        messages: list[ChatMessage],
        *,
        tools: list[ToolSpec] | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> ChatResponse:
        return ChatResponse(content=_ARCHIVE_NOTE, stop_reason=StopReason.STOP)


class _BrokenProvider(LLMProvider):
    """Summarizer stub: the LLM call always fails (no model, quota, ...)."""

    async def chat(
        self,
        messages: list[ChatMessage],
        *,
        tools: list[ToolSpec] | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> ChatResponse:
        raise RuntimeError("summarizer unavailable")


def _history() -> list[ChatMessage]:
    return [
        ChatMessage(role=Role.USER, content="lets plan the Q1 roadmap"),
        ChatMessage(role=Role.ASSISTANT, content="Sure — here is a draft roadmap."),
        ChatMessage(role=Role.USER, content="great, lets talk about something else"),
    ]


@pytest_asyncio.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[dict]:
    """App + stores on a throwaway home.

    ``home.set_user_home`` must cover the *same* file the SessionStore uses:
    the endpoint resolves ProjectStore through ``home.sessions_db()``, and a
    split would rotate a pointer nobody reads.
    """
    import nexus.config_file as config_file
    import nexus.home as home

    home.set_user_home(tmp_path)
    monkeypatch.setattr(config_file, "CONFIG_PATH", tmp_path / "config.toml")
    config_file._config_cache.clear()

    db_path = tmp_path / "sessions.sqlite"
    sessions = SessionStore(db_path=db_path)
    settings = SettingsStore(path=tmp_path / "settings.json")
    registry = SkillRegistry(tmp_path / "skills")

    def _build(provider: LLMProvider) -> httpx.AsyncClient:
        agent = Agent(provider=provider, registry=registry)
        app = create_app(agent=agent, registry=registry, sessions=sessions, settings_store=settings)
        transport = httpx.ASGITransport(app=app)
        return httpx.AsyncClient(transport=transport, base_url="http://test")

    async with _build(_ArchiveProvider()) as ac:
        yield {"ac": ac, "sessions": sessions, "db_path": db_path, "build": _build}


def _bot(projects, name: str):
    return projects.create(name=name, description="", instructions="")


async def test_clear_context_rotates_bot_thread(env) -> None:
    from nexus.home import sessions_db
    from nexus.server.project_store import ProjectStore

    ac, sessions = env["ac"], env["sessions"]
    projects = ProjectStore(sessions_db())
    bot = _bot(projects, "Scribe")

    old = sessions.create(project_id=bot.id, origin={"kind": "user"})
    sessions.replace_history(old.id, _history())
    sessions.rename(old.id, "Scribe")
    projects.set_main_session(bot.id, old.id)

    res = await ac.post(f"/sessions/{old.id}/clear-context")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["rotated"] is True
    assert body["archived"] == old.id
    assert body["summarized"] is True
    new_sid = body["session_id"]
    assert new_sid != old.id

    # The pointer rotated; the outgoing chat is archived but fully readable.
    assert projects.get(bot.id).main_session_id == new_sid
    row = sessions._loom._db.execute(
        "SELECT archived, project_id, origin FROM sessions WHERE id = ?", (old.id,)
    ).fetchone()
    assert row[0] == 1
    assert sessions.get(old.id) is not None
    assert len(sessions.get(old.id).history) == 3

    # The successor stays inside the bot, is visible, and is tagged.
    new_row = sessions._loom._db.execute(
        "SELECT archived, project_id, origin, title FROM sessions WHERE id = ?", (new_sid,)
    ).fetchone()
    assert new_row[0] == 0
    assert new_row[1] == bot.id
    assert '"context-clear"' in (new_row[2] or "")
    assert new_row[3] == "Scribe"

    # The archival note seeds the successor's memory (first turn re-injects it).
    note = load_session_summary(new_sid)
    assert note is not None and _ARCHIVE_NOTE in note
    assert load_session_summary(old.id) is None


async def test_clear_context_empty_history_is_a_noop(env) -> None:
    from nexus.home import sessions_db
    from nexus.server.project_store import ProjectStore

    ac, sessions = env["ac"], env["sessions"]
    projects = ProjectStore(sessions_db())
    bot = _bot(projects, "Quiet")
    empty = sessions.create(project_id=bot.id)
    projects.set_main_session(bot.id, empty.id)

    res = await ac.post(f"/sessions/{empty.id}/clear-context")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["rotated"] is False
    assert body["session_id"] == empty.id
    assert projects.get(bot.id).main_session_id == empty.id


async def test_clear_context_404_missing_session(env) -> None:
    ac = env["ac"]
    res = await ac.post("/sessions/does-not-exist/clear-context")
    assert res.status_code == 404


async def test_clear_context_survives_summarizer_failure(env) -> None:
    """A dead summarizer must never block the change of subject."""
    from nexus.home import sessions_db
    from nexus.server.project_store import ProjectStore

    projects = ProjectStore(sessions_db())
    bot = _bot(projects, "Scribe")
    old = env["sessions"].create(project_id=bot.id)
    env["sessions"].replace_history(old.id, _history())
    projects.set_main_session(bot.id, old.id)

    async with env["build"](_BrokenProvider()) as ac:
        res = await ac.post(f"/sessions/{old.id}/clear-context")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["rotated"] is True
    assert body["summarized"] is False

    note = load_session_summary(body["session_id"])
    assert note is not None and "history_recall" in note
    assert projects.get(bot.id).main_session_id == body["session_id"]


async def test_clear_context_refuses_active_turn(env, monkeypatch) -> None:
    import nexus.server.services.chat_turn_runner as ctr

    ac, sessions = env["ac"], env["sessions"]
    busy = sessions.create()
    sessions.replace_history(busy.id, _history())

    class _PendingTask:
        def done(self) -> bool:
            return False

    class _FakeRunner:
        task = _PendingTask()

    # The endpoint imports the symbol at call time from the module.
    monkeypatch.setattr(ctr, "get_running_turn", lambda _sid: _FakeRunner(), raising=False)
    res = await ac.post(f"/sessions/{busy.id}/clear-context")
    assert res.status_code == 409
    # Nothing moved.
    row = sessions._loom._db.execute(
        "SELECT archived FROM sessions WHERE id = ?", (busy.id,)
    ).fetchone()
    assert row[0] == 0


async def test_clear_context_coordinator_rotates_config(env, monkeypatch) -> None:
    """The master chat can't be archived away — rotation re-points the config."""
    import nexus.config_file as config_file
    import nexus.server.routes.sessions as sessions_mod
    from nexus.config_file import load_cached

    ac, sessions = env["ac"], env["sessions"]
    master = sessions.create()
    sessions.replace_history(master.id, _history())
    monkeypatch.setattr(sessions_mod, "_is_coordinator_master", lambda sid: sid == master.id)

    res = await ac.post(f"/sessions/{master.id}/clear-context")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["rotated"] is True

    cfg = load_cached()
    assert cfg.coordinator.session_id == body["session_id"]
    row = sessions._loom._db.execute(
        "SELECT archived FROM sessions WHERE id = ?", (master.id,)
    ).fetchone()
    assert row[0] == 1


async def test_main_session_for_bot_resolves_the_successor(env) -> None:
    """After rotation the self-healing resolver must land on the new thread."""
    from nexus.home import sessions_db
    from nexus.server.project_store import ProjectStore

    ac, sessions = env["ac"], env["sessions"]
    projects = ProjectStore(sessions_db())
    bot = _bot(projects, "Scribe")
    old = sessions.create(project_id=bot.id)
    sessions.replace_history(old.id, _history())
    projects.set_main_session(bot.id, old.id)

    res = await ac.post(f"/sessions/{old.id}/clear-context")
    new_sid = res.json()["session_id"]

    resolved = sessions.main_session_for_bot(bot.id)
    assert resolved.id == new_sid
