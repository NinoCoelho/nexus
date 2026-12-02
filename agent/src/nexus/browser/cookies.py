"""Netscape cookie jars → CDP cookie params, for the managed browsers.

Cookies exported from the user's real Chrome land in
``~/.nexus/cookies/<domain>.cookies.txt`` (Netscape HTTP Cookie File format,
written by ``POST /cookies/import``). Until this module existed they were read
by exactly one consumer — loom's ``FilesystemCookieStore``, feeding the
web-scrape tool, and only when ``[scrape].enabled``. The per-bot managed Chrome
never saw them, so a user could export a login and the bot still got a
logged-out page.

Injection persists: every context launches with its own ``--user-data-dir``
(see ``BrowserManager.profile_dir``), so cookies written over CDP land in that
bot's own profile and survive restarts. Sharing a login is therefore a one-time
act per (site, bot) — not something to replay on every launch — and one bot's
logins never leak into another's.

Format note (the round-trip that matters): ``_write_netscape`` marks HttpOnly
cookies with a ``#HttpOnly_`` line prefix, which is *also* the comment
character. A naive "skip lines starting with #" parser silently drops exactly
the session cookies that make a login work, so the prefix is stripped and
honoured here rather than treated as a comment.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from .. import home

log = logging.getLogger(__name__)

_HTTP_ONLY_PREFIX = "#HttpOnly_"

# Netscape columns, in order.
_FIELDS = 7


def cookie_file(domain: str) -> Path:
    """Path of the jar for *domain*. The single source of truth for the
    naming convention — ``routes.cookies`` writes and deletes through it."""
    return home.cookies_dir() / f"{domain.lstrip('.')}.cookies.txt"


def available_domains() -> list[str]:
    """Domains that have an exported jar, sorted."""
    d = home.cookies_dir()
    if not d.is_dir():
        return []
    return sorted(f.name[: -len(".cookies.txt")] for f in d.glob("*.cookies.txt"))


def parse_netscape(text: str) -> list[dict[str, Any]]:
    """Parse a Netscape cookie jar into CDP ``Network.CookieParam`` dicts.

    Malformed lines are skipped rather than raising: a jar is user-supplied
    data, and one bad row must not cost the user every other login in the file.
    """
    out: list[dict[str, Any]] = []
    for raw in text.splitlines():
        line = raw.rstrip("\n")
        http_only = False
        if line.startswith(_HTTP_ONLY_PREFIX):
            # Not a comment — an HttpOnly marker (see module docstring).
            line = line[len(_HTTP_ONLY_PREFIX) :]
            http_only = True
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < _FIELDS:
            continue
        domain, _flag, path, secure, expiry, name, value = parts[:_FIELDS]
        if not name:
            continue
        cookie: dict[str, Any] = {
            "name": name,
            "value": value,
            "domain": domain,
            "path": path or "/",
            "secure": secure.strip().upper() == "TRUE",
            "httpOnly": http_only,
        }
        # 0 / absent means "session cookie". CDP expresses that by *omitting*
        # `expires`; sending 0 would backdate it to the epoch and Chrome would
        # drop the cookie on arrival.
        try:
            exp = int(float(expiry))
        except (TypeError, ValueError):
            exp = 0
        if exp > 0:
            cookie["expires"] = exp
        out.append(cookie)
    return out


def load_domains(domains: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
    """Read the jars for *domains*.

    Returns ``(cookies, missing)`` so the caller can tell the user which sites
    had nothing exported instead of silently reporting success.
    """
    cookies: list[dict[str, Any]] = []
    missing: list[str] = []
    for domain in domains:
        path = cookie_file(domain)
        if not path.is_file():
            missing.append(domain)
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            log.warning("cookies: could not read %s", path.name, exc_info=True)
            missing.append(domain)
            continue
        found = parse_netscape(text)
        if not found:
            missing.append(domain)
            continue
        cookies.extend(found)
    return cookies, missing
