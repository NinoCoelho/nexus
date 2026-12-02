"""Netscape cookie jar → CDP cookie params, and the action gating.

The round-trip is the point: ``routes.cookies._write_netscape`` writes the jar
and ``browser.cookies.parse_netscape`` reads it back, so anything the writer
emits must survive the reader. Two details carry real consequences:

* HttpOnly cookies are written with a ``#HttpOnly_`` line prefix, which is
  also the comment character. A "skip lines starting with #" reader drops
  exactly the session cookies that make a login work.
* ``expirationDate`` 0 means "session cookie". CDP expresses that by omitting
  ``expires``; sending 0 backdates the cookie to the epoch and Chrome discards
  it on arrival — the login would silently not apply.
"""

from __future__ import annotations

import pytest

from nexus.browser import cookies as cookie_jar
from nexus.browser.manager import ACTIONS, CONTROL_ACTIONS
from nexus.server.routes.cookies import CookieEntry, _write_netscape


@pytest.fixture
def jar_home(tmp_path, monkeypatch):
    """Point nexus home at a tmp dir so jars never touch the real ~/.nexus."""
    monkeypatch.setattr("nexus.home._ROOT", tmp_path)
    return tmp_path


def _entry(**kw):
    base = dict(
        name="sid",
        value="abc123",
        domain=".example.com",
        path="/",
        secure=True,
        httpOnly=False,
        expirationDate=0,
    )
    base.update(kw)
    return CookieEntry(**base)


def test_round_trip_preserves_every_field(jar_home):
    _write_netscape(
        "example.com",
        [_entry(name="sid", value="v1", secure=True, httpOnly=False, expirationDate=1800000000)],
    )
    got = cookie_jar.load_domains(["example.com"])[0]
    assert len(got) == 1
    c = got[0]
    assert c["name"] == "sid"
    assert c["value"] == "v1"
    assert c["domain"] == ".example.com"
    assert c["path"] == "/"
    assert c["secure"] is True
    assert c["httpOnly"] is False
    assert c["expires"] == 1800000000


def test_httponly_prefix_round_trips_and_is_not_a_comment(jar_home):
    """The regression that would silently break logins."""
    _write_netscape("example.com", [_entry(name="auth", httpOnly=True)])
    cookies, missing = cookie_jar.load_domains(["example.com"])
    assert missing == []
    assert len(cookies) == 1, "HttpOnly line was dropped as a comment"
    assert cookies[0]["name"] == "auth"
    assert cookies[0]["httpOnly"] is True
    assert cookies[0]["domain"] == ".example.com", "the #HttpOnly_ prefix leaked into the domain"


def test_session_cookie_omits_expires_rather_than_sending_zero(jar_home):
    _write_netscape("example.com", [_entry(expirationDate=0)])
    cookies, _ = cookie_jar.load_domains(["example.com"])
    assert "expires" not in cookies[0], "expires=0 would backdate the cookie to the epoch"


def test_real_comments_and_malformed_rows_are_skipped(jar_home):
    path = cookie_jar.cookie_file("example.com")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# Netscape HTTP Cookie File\n"
        "\n"
        "not\tenough\tcolumns\n"
        ".example.com\tTRUE\t/\tFALSE\t0\tgood\tvalue\n",
        encoding="utf-8",
    )
    cookies, missing = cookie_jar.load_domains(["example.com"])
    assert missing == []
    assert [c["name"] for c in cookies] == ["good"], "one bad row must not cost the whole jar"


def test_tab_in_value_is_not_silently_truncated(jar_home):
    """Netscape is tab-delimited, so a tab in the value splits the row.

    The writer does not escape it, so the reader must at least not corrupt
    neighbouring fields. Documents the real behaviour rather than asserting a
    guarantee the format cannot make.
    """
    path = cookie_jar.cookie_file("example.com")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        ".example.com\tTRUE\t/\tFALSE\t0\tname\tval\twith-tab\n", encoding="utf-8"
    )
    cookies, _ = cookie_jar.load_domains(["example.com"])
    assert cookies[0]["name"] == "name"
    assert cookies[0]["value"] == "val"


def test_missing_domain_is_reported_not_swallowed(jar_home):
    cookies, missing = cookie_jar.load_domains(["never-exported.com"])
    assert cookies == []
    assert missing == ["never-exported.com"], "callers must be able to tell the user"


def test_empty_jar_counts_as_missing(jar_home):
    path = cookie_jar.cookie_file("empty.com")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Netscape HTTP Cookie File\n\n", encoding="utf-8")
    cookies, missing = cookie_jar.load_domains(["empty.com"])
    assert cookies == []
    assert missing == ["empty.com"]


def test_available_domains_lists_exported_jars(jar_home):
    _write_netscape("b.com", [_entry(domain="b.com")])
    _write_netscape("a.com", [_entry(domain="a.com")])
    assert cookie_jar.available_domains() == ["a.com", "b.com"]


def test_available_domains_empty_when_nothing_exported(jar_home):
    assert cookie_jar.available_domains() == []


def test_leading_dot_does_not_double_up_in_the_filename(jar_home):
    """``.example.com`` and ``example.com`` must address one jar."""
    _write_netscape(".example.com", [_entry()])
    assert cookie_jar.cookie_file("example.com").is_file()
    assert cookie_jar.load_domains(["example.com"])[0]


def test_load_cookies_is_a_gated_control_action():
    """Moving credentials into a profile must never be remote-reachable
    without the explicit [browser].remote_control opt-in."""
    assert "load_cookies" in ACTIONS, "must be dispatchable"
    assert "load_cookies" in CONTROL_ACTIONS, "must be remote-gated"
