"""Cookie import API for the Chrome cookie export extension.

Stores cookies in Netscape HTTP Cookie File format at
``~/.nexus/cookies/<domain>.cookies.txt`` — the same format and
directory already read by Loom's ``FilesystemCookieStore``.

Two consumers read what this writes: the web-scrape tool (via loom's
``FilesystemCookieStore``, only when ``[scrape].enabled``) and
``browser.cookies``, which injects a jar into a bot's managed Chrome so the
bot can reuse a login the user already has.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from ... import home
from ...browser.cookies import cookie_file, parse_netscape

router = APIRouter()


def _cookie_dir() -> Path:
    """Resolved per call, not at import.

    ``home.cookies_dir()`` honours the multi-user subtree and the test
    override; the module-level ``Path.home()`` constant this replaces froze
    one directory at import time, so every user shared one jar.
    """
    return home.cookies_dir()


class CookieEntry(BaseModel):
    name: str
    value: str
    domain: str
    path: str = "/"
    secure: bool = False
    httpOnly: bool = False
    expirationDate: float = 0


class DomainCookies(BaseModel):
    domain: str
    cookies: list[CookieEntry]


class ImportRequest(BaseModel):
    domains: list[DomainCookies]


def _write_netscape(domain: str, cookies: list[CookieEntry]) -> int:
    _cookie_dir().mkdir(parents=True, exist_ok=True)
    path = cookie_file(domain)
    lines: list[str] = ["# Netscape HTTP Cookie File", ""]
    for c in cookies:
        domain_val = c.domain
        flag = "TRUE" if domain_val.startswith(".") else "FALSE"
        secure = "TRUE" if c.secure else "FALSE"
        expiry = str(int(c.expirationDate)) if c.expirationDate else "0"
        http_only = "#HttpOnly_" if c.httpOnly else ""
        lines.append(
            f"{http_only}{domain_val}\t{flag}\t{c.path}\t{secure}\t{expiry}\t{c.name}\t{c.value}"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(cookies)


@router.post("/cookies/import")
async def import_cookies(body: ImportRequest) -> dict[str, Any]:
    total = 0
    imported_domains: list[str] = []
    for dc in body.domains:
        if not dc.cookies:
            continue
        count = _write_netscape(dc.domain, dc.cookies)
        total += count
        imported_domains.append(dc.domain)
    return {"imported": total, "domains": imported_domains}


@router.get("/cookies")
async def list_cookies() -> list[dict[str, Any]]:
    cookie_dir = _cookie_dir()
    if not cookie_dir.exists():
        return []
    results: list[dict[str, Any]] = []
    for f in sorted(cookie_dir.glob("*.cookies.txt")):
        domain = f.stem.rsplit(".cookies", 1)[0]
        # Count through the real parser: an HttpOnly cookie's line starts with
        # "#HttpOnly_", so a "skip lines beginning with #" count silently
        # undercounts exactly the session cookies that make a login work.
        cookies = parse_netscape(f.read_text(encoding="utf-8", errors="replace"))
        results.append({"domain": domain, "count": len(cookies), "file": str(f)})
    return results


@router.delete("/cookies/{domain:path}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_cookies(domain: str) -> None:
    path = cookie_file(domain)
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"No cookies for {domain}")
    path.unlink()
