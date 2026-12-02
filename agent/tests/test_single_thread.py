"""One endless thread per bot: adoption, self-healing, and the invariants.

The migration test is the highest-value one here — it archives real user chats
on every boot, and the four exclusions it honours (team / archived / hidden /
unprojected) are the difference between "hides some clutter" and "loses the
user's data".
"""

from __future__ import annotations

import pytest

from nexus.agent.llm import ChatMessage, Role
from nexus.server.session_store.migrate_single_thread import adopt_main_threads


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """A SessionStore + ProjectStore on a throwaway DB.

    Both stores must point at the same file: the migration reads `projects`
    and writes `sessions`, so splitting them would silently test nothing.
    """
    import nexus.home as home

    monkeypatch.setattr(home, "nexus_home", lambda: tmp_path, raising=False)

    from nexus.server import project_store as ps_mod
    from nexus.server.session_store import store as st_mod

    db_path = tmp_path / "sessions.sqlite"
    monkeypatch.setattr(st_mod, "_DB_PATH", db_path, raising=False)
    monkeypatch.setattr(ps_mod, "_DB_PATH", db_path, raising=False)

    store = st_mod.SessionStore(db_path=db_path)
    projects = ps_mod.ProjectStore(db_path)
    return store, projects, db_path


def _bot(projects, name: str):
    return projects.create(name=name, description="", instructions="")


def _say(store, sid: str, text: str) -> None:
    """Give a session one real message so the migration considers it."""
    store.replace_history(sid, [ChatMessage(role=Role.USER, content=text)])


def test_adopt_picks_most_recent_and_archives_siblings(env):
    store, projects, _ = env
    bot = _bot(projects, "Scribe")

    old = store.create(project_id=bot.id)
    _say(store, old.id, "first")
    mid = store.create(project_id=bot.id)
    _say(store, mid.id, "second")
    newest = store.create(project_id=bot.id)
    _say(store, newest.id, "third")

    report = adopt_main_threads(store._loom._db)

    assert report["adopted"] == 1
    assert report["archived"] == 2
    # All three were created in the same second, so updated_at ties. The
    # migration tiebreaks on rowid DESC precisely so this is deterministic
    # rather than b-tree scan order — it archives real chats, so which one
    # survives must be reproducible.
    assert projects.get(bot.id).main_session_id == newest.id
    # The two older chats are archived, never deleted.
    for sid in (old.id, mid.id):
        row = store._loom._db.execute(
            "SELECT archived FROM sessions WHERE id = ?", (sid,)
        ).fetchone()
        assert row[0] == 1
        assert store.get(sid) is not None, "archived must stay readable"


def test_adopt_is_idempotent(env):
    store, projects, _ = env
    bot = _bot(projects, "Scribe")
    a = store.create(project_id=bot.id)
    _say(store, a.id, "x")
    b = store.create(project_id=bot.id)
    _say(store, b.id, "y")

    first = adopt_main_threads(store._loom._db)
    second = adopt_main_threads(store._loom._db)

    assert first["adopted"] == 1
    # Runs on every boot — the second pass must do nothing at all.
    assert second["adopted"] == 0
    assert second["archived"] == 0
    assert projects.get(bot.id).main_session_id == first["details"][0]["keep"]


def test_dry_run_writes_nothing(env):
    store, projects, _ = env
    bot = _bot(projects, "Scribe")
    a = store.create(project_id=bot.id)
    _say(store, a.id, "x")
    b = store.create(project_id=bot.id)
    _say(store, b.id, "y")

    report = adopt_main_threads(store._loom._db, dry_run=True)

    assert report["adopted"] == 1 and report["archived"] == 1
    assert projects.get(bot.id).main_session_id == ""
    archived = store._loom._db.execute(
        "SELECT COUNT(*) FROM sessions WHERE COALESCE(archived, 0) = 1"
    ).fetchone()[0]
    assert archived == 0


def test_team_sessions_are_never_adopted_or_archived(env):
    """A group chat lives under its lead bot but is its own conversation.

    This is the invariant that lets "one thread per bot" and "teams stay
    visible" coexist. If a team session were adopted, opening the bot would
    drop the user into the group chat.
    """
    store, projects, _ = env
    bot = _bot(projects, "Lead")

    solo = store.create(project_id=bot.id)
    _say(store, solo.id, "solo")
    team = store.create(project_id=bot.id)
    _say(store, team.id, "group")
    store.set_team(team.id, {"name": "Squad", "members": [bot.id], "mode": "round"})

    adopt_main_threads(store._loom._db)

    assert projects.get(bot.id).main_session_id == solo.id
    row = store._loom._db.execute(
        "SELECT COALESCE(archived, 0) FROM sessions WHERE id = ?", (team.id,)
    ).fetchone()
    assert row[0] == 0, "team chat must not be archived"


def test_unprojected_and_hidden_sessions_are_untouched(env):
    store, projects, _ = env
    bot = _bot(projects, "Scribe")

    loose = store.create()  # project_id IS NULL — coordinator / unprojected
    _say(store, loose.id, "loose")
    hidden = store.create_child(parent_session_id=None, hidden=True)
    store._loom._db.execute(
        "UPDATE sessions SET project_id = ? WHERE id = ?", (bot.id, hidden.id)
    )
    store._loom._db.commit()
    _say(store, hidden.id, "subagent run")
    visible = store.create(project_id=bot.id)
    _say(store, visible.id, "real chat")

    adopt_main_threads(store._loom._db)

    assert projects.get(bot.id).main_session_id == visible.id
    for sid in (loose.id, hidden.id):
        row = store._loom._db.execute(
            "SELECT COALESCE(archived, 0) FROM sessions WHERE id = ?", (sid,)
        ).fetchone()
        assert row[0] == 0


def test_empty_chats_do_not_become_the_thread(env):
    """A bot whose only chat has no messages gets no pointer.

    ``main_session_for_bot`` then creates one on demand, so an abandoned empty
    chat never becomes the permanent thread.
    """
    store, projects, _ = env
    bot = _bot(projects, "Scribe")
    store.create(project_id=bot.id)  # no messages

    report = adopt_main_threads(store._loom._db)

    assert report["adopted"] == 0
    assert projects.get(bot.id).main_session_id == ""


def test_main_session_for_bot_creates_then_reuses(env):
    store, projects, _ = env
    bot = _bot(projects, "Scribe")

    first = store.main_session_for_bot(bot.id)
    second = store.main_session_for_bot(bot.id)

    assert first.id == second.id
    assert projects.get(bot.id).main_session_id == first.id


def test_main_session_for_bot_self_heals_a_dangling_pointer(env):
    """``delete(session_id)`` is user-reachable, so dangling is normal.

    Without the adopt step a deleted thread would permanently brick its bot.
    """
    store, projects, _ = env
    bot = _bot(projects, "Scribe")

    survivor = store.create(project_id=bot.id)
    _say(store, survivor.id, "keep me")
    projects.set_main_session(bot.id, "does-not-exist")

    resolved = store.main_session_for_bot(bot.id)

    assert resolved.id == survivor.id
    assert projects.get(bot.id).main_session_id == survivor.id


def test_get_or_create_routes_a_bot_to_its_thread(env):
    """The chokepoint: no session id + a bot in scope must not mint a sibling.

    This single routing rule covers the web route, the streaming route and the
    Telegram launcher, all of which call ``get_or_create(None, project_id=…)``.
    """
    store, projects, _ = env
    bot = _bot(projects, "Scribe")

    a = store.get_or_create(None, project_id=bot.id)
    _say(store, a.id, "hello")
    b = store.get_or_create(None, project_id=bot.id)

    assert a.id == b.id
    visible = store._loom._db.execute(
        "SELECT COUNT(*) FROM sessions WHERE project_id = ? "
        "AND COALESCE(hidden, 0) = 0 AND team IS NULL",
        (bot.id,),
    ).fetchone()[0]
    assert visible == 1


def test_get_or_create_without_a_bot_still_creates_siblings(env):
    """Unprojected chats and the coordinator master keep the old behaviour."""
    store, _projects, _ = env

    a = store.get_or_create(None)
    b = store.get_or_create(None)

    assert a.id != b.id


# ── ProjectSummary carries the thread id ────────────────────────────────────
#
# `GET /bots` serves these summaries. Before the thread id rode along, every
# client had to list sessions and guess "the most recently updated one with a
# matching project_id" — which is exactly the multi-chat assumption the single
# thread removed.


def test_list_summary_carries_the_thread_id_and_vault_path(env):
    store, projects, _ = env
    bot = _bot(projects, "Scribe")
    thread = store.main_session_for_bot(bot.id)

    summary = next(s for s in projects.list(limit=50) if s.id == bot.id)

    assert summary.main_session_id == thread.id
    assert summary.vault_path == projects.get(bot.id).vault_path


def test_list_summary_thread_id_is_empty_before_adoption(env):
    """A brand-new bot has no thread yet — clients must read that as "start
    one", not as a missing field."""
    _store, projects, _ = env
    bot = _bot(projects, "Fresh")

    summary = next(s for s in projects.list(limit=50) if s.id == bot.id)

    assert summary.main_session_id == ""


def test_list_survives_a_database_without_the_migration_column(env):
    """``main_session_id`` is added by the boot migration, so naming it in a
    SELECT raises at *execute* time on an unmigrated database — a failure the
    guarded row-reads elsewhere in the store cannot catch. The fallback query
    is what keeps the whole bot list from 500ing.

    The column is really dropped rather than mocked, so this exercises the
    same sqlite error path a pre-migration database would take.
    """
    import sqlite3

    _store, projects, db_path = env
    bot = _bot(projects, "Scribe")

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("ALTER TABLE projects DROP COLUMN main_session_id")
        conn.commit()
    finally:
        conn.close()

    summaries = projects.list(limit=50)

    assert [s.id for s in summaries if s.id == bot.id] == [bot.id]
    assert next(s for s in summaries if s.id == bot.id).main_session_id == ""


# ── switching back to an archived thread ────────────────────────────────────
#
# Un-archiving alone is not a restore here: `main_session_id` would still name
# the current thread, so the restored one comes back invisible. The route does
# the swap.


@pytest.fixture()
def thread_route(env, monkeypatch):
    """`PATCH /bots/{id}/thread` bound to the throwaway database."""
    from nexus.server.routes import bots as bots_routes

    _store, _projects, db_path = env
    monkeypatch.setattr(bots_routes, "_DB_PATH", db_path, raising=False)
    return bots_routes.set_bot_thread


async def test_switch_swaps_the_thread_and_archives_the_old_one(env, thread_route):
    store, projects, _ = env
    bot = _bot(projects, "Scribe")
    current = store.main_session_for_bot(bot.id)
    _say(store, current.id, "now")
    older = store.create(project_id=bot.id)
    _say(store, older.id, "then")
    store.mark_archived(older.id, True)

    result = await thread_route(bot.id, {"session_id": older.id}, store)

    assert result["session_id"] == older.id
    assert result["archived"] == current.id
    assert projects.get(bot.id).main_session_id == older.id
    # The outgoing thread is archived, never deleted — the switch is reversible.
    assert {s.id for s in store.list(limit=50, archived=True)} == {current.id}
    assert older.id in {s.id for s in store.list(limit=50)}


async def test_switch_is_reversible(env, thread_route):
    store, projects, _ = env
    bot = _bot(projects, "Scribe")
    first = store.main_session_for_bot(bot.id)
    _say(store, first.id, "one")
    second = store.create(project_id=bot.id)
    _say(store, second.id, "two")

    await thread_route(bot.id, {"session_id": second.id}, store)
    await thread_route(bot.id, {"session_id": first.id}, store)

    assert projects.get(bot.id).main_session_id == first.id
    assert {s.id for s in store.list(limit=50, archived=True)} == {second.id}


async def test_switch_refuses_a_session_from_another_bot(env, thread_route):
    """Otherwise a bot could adopt another's conversation — and with it that
    bot's history, persona-shaped as its own."""
    from fastapi import HTTPException

    store, projects, _ = env
    mine = _bot(projects, "Scribe")
    theirs = _bot(projects, "Archivist")
    store.main_session_for_bot(mine.id)
    other = store.main_session_for_bot(theirs.id)

    with pytest.raises(HTTPException) as exc:
        await thread_route(mine.id, {"session_id": other.id}, store)

    assert exc.value.status_code == 422
    assert projects.get(theirs.id).main_session_id == other.id


async def test_switch_rejects_the_coordinator_and_bad_input(env, thread_route):
    from fastapi import HTTPException

    store, projects, _ = env
    bot = _bot(projects, "Scribe")
    thread = store.main_session_for_bot(bot.id)

    for bot_id, body, code in (
        ("main", {"session_id": thread.id}, 422),
        (bot.id, {}, 422),
        (bot.id, {"session_id": "   "}, 422),
        ("no-such-bot", {"session_id": thread.id}, 404),
        (bot.id, {"session_id": "no-such-session"}, 404),
    ):
        with pytest.raises(HTTPException) as exc:
            await thread_route(bot_id, body, store)
        assert exc.value.status_code == code, (bot_id, body)


# ── GET /bots/{id}/thread ────────────────────────────────────────────────
#
# The read counterpart of the PATCH above, added for clients that need the
# thread id *before* the first turn. The Chrome side panel is the one that
# does: it opens GET /chat/{sid}/events up front so a HITL prompt raised on
# the very first turn is not missed. Before this route it minted a session id
# of its own per browser tab, which is exactly how one bot ended up with a
# sibling chat for every tab the panel had ever been opened on.


@pytest.fixture()
def get_thread_route(env, monkeypatch):
    """`GET /bots/{id}/thread` bound to the throwaway database."""
    from nexus.server.routes import bots as bots_routes

    _store, _projects, db_path = env
    monkeypatch.setattr(bots_routes, "_DB_PATH", db_path, raising=False)
    return bots_routes.get_bot_thread


def _request(coordinator=None):
    """A Request stand-in exposing only what `_coordinator_cfg` reads."""
    from types import SimpleNamespace

    cfg = SimpleNamespace(coordinator=coordinator)
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(mutable_state={"cfg": cfg}))
    )


async def test_get_thread_creates_once_then_reuses(env, get_thread_route):
    store, projects, _ = env
    bot = _bot(projects, "Scribe")
    assert projects.get(bot.id).main_session_id == ""

    first = await get_thread_route(bot.id, _request(), store)
    second = await get_thread_route(bot.id, _request(), store)

    assert first["session_id"] == second["session_id"]
    assert first["project_id"] == bot.id
    # Recorded, so GET /bots reports it and the next caller needs no request.
    assert projects.get(bot.id).main_session_id == first["session_id"]


async def test_get_thread_returns_the_existing_thread(env, get_thread_route):
    store, projects, _ = env
    bot = _bot(projects, "Scribe")
    thread = store.main_session_for_bot(bot.id)
    _say(store, thread.id, "hello")

    result = await get_thread_route(bot.id, _request(), store)

    assert result["session_id"] == thread.id
    assert store.get(thread.id).history  # resolving must not wipe the history


async def test_get_thread_never_adopts_a_team_chat(env, get_thread_route):
    """The invariant that lets one-thread-per-bot and visible teams coexist."""
    store, projects, _ = env
    bot = _bot(projects, "Scribe")
    team = store.create(project_id=bot.id)
    _say(store, team.id, "group chat")
    store.set_team(team.id, {"name": "Squad", "members": [bot.id], "mode": "lead"})

    result = await get_thread_route(bot.id, _request(), store)

    assert result["session_id"] != team.id


async def test_get_thread_404s_for_an_unknown_bot(env, get_thread_route):
    from fastapi import HTTPException

    store, _projects, _ = env
    with pytest.raises(HTTPException) as exc:
        await get_thread_route("no-such-bot", _request(), store)
    assert exc.value.status_code == 404


async def test_get_thread_for_main_adopts_the_recent_unprojected_chat(
    env, get_thread_route
):
    """Coordinator disabled: unprojected chats have no single owner.

    Mirrors the web sidebar's `threadIdOf` fallback for its synthesized
    "main" row, so the panel and the sidebar land in the same conversation.
    """
    store, projects, db_path = env
    bot = _bot(projects, "Scribe")
    store.main_session_for_bot(bot.id)  # a bot thread must not be picked
    older = store.create()
    _say(store, older.id, "then")
    newest = store.create()
    _say(store, newest.id, "now")
    # Both were created inside the same second, and `updated_at` has
    # second resolution — so order the two explicitly rather than asserting
    # on a tie whose winner the ORDER BY does not define.
    import sqlite3

    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE sessions SET updated_at = 1000 WHERE id = ?", (older.id,))
    conn.execute("UPDATE sessions SET updated_at = 2000 WHERE id = ?", (newest.id,))
    conn.commit()
    conn.close()

    result = await get_thread_route("main", _request(), store)

    assert result == {"session_id": newest.id, "project_id": None}


async def test_get_thread_for_main_creates_when_there_is_nothing(
    env, get_thread_route
):
    store, _projects, _ = env
    result = await get_thread_route("main", _request(), store)
    assert result["project_id"] is None
    assert store.get(result["session_id"]) is not None
