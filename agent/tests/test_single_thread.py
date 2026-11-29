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
