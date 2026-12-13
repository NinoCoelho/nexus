"""Regression guard for the ``LoopbackOrTokenMiddleware`` contract (post-tunnel).

Tunnel sharing was removed; the auth middleware policy is now:

1. **Loopback, no proxy headers** → bypass (the bundled UI talking to its
   own server).
2. **Proxy headers (`x-forwarded-for` / `x-forwarded-host` / `cf-ray` /
   `cf-connecting-ip` / `ngrok-trace-id`) → 401, ALWAYS** — even when the
   TCP peer is loopback. This is the tripwire against a hand-typed
   ``tailscale funnel`` (or any reverse proxy) pointed at the loopback
   port: the funnel delivers traffic that arrives on 127.0.0.1 carrying
   those headers, and with the cookie flow gone there is no credential
   such a request can present. Remote access is the direct tailnet bind.
3. **Non-loopback direct** (paired native client over the tailnet bind)
   → requires ``Authorization: Bearer`` matching the pairing client token
   (``~/.nexus/client_token``, timing-safe compares) or the packaged-app
   ``NEXUS_ACCESS_TOKEN`` env, with the legacy ``?token=`` query
   fallback. Wrong / missing token → 401, fail closed.

The e2e tests ride ``TestClient`` against the real app; the env-token
branch is unit-tested against the middleware class directly (rebuilding
the app just to capture a different env var would be disproportionate).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request
from starlette.responses import JSONResponse

import nexus.pairing as pairing
from nexus.server.app import LoopbackOrTokenMiddleware


# ── fixtures ─────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _tmp_token_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Point the pairing token at a tmp dir — never the real ~/.nexus."""
    home = tmp_path / ".nexus"
    monkeypatch.setattr(pairing, "HOME_DIR", home)
    monkeypatch.setattr(pairing, "TOKEN_PATH", home / "client_token")
    yield


def _loopback_client() -> TestClient:
    from nexus.main import app

    # Set the client host explicitly so the middleware's loopback check matches.
    return TestClient(app, client=("127.0.0.1", 12345))


def _tailnet_client() -> TestClient:
    from nexus.main import app

    return TestClient(app, client=("100.64.10.99", 54321))


# ── loopback bypass ──────────────────────────────────────────────────────────


def test_loopback_without_proxy_headers_bypasses_auth() -> None:
    c = _loopback_client()
    assert c.get("/health").status_code == 200
    assert c.get("/sessions").status_code == 200


# ── proxy-header tripwire: 401 ALWAYS (manual-funnel guard) ─────────────────


_PROXY_HEADERS = [
    {"x-forwarded-for": "203.0.113.5"},
    {"x-forwarded-host": "machine.tailnet.ts.net"},
    {"cf-ray": "abcdef1234567890-IAD"},
    {"cf-connecting-ip": "203.0.113.5"},
    {"ngrok-trace-id": "abc123"},
]


@pytest.mark.parametrize("headers", _PROXY_HEADERS)
def test_proxied_request_from_loopback_is_401(headers: dict[str, str]) -> None:
    """A hand-typed ``tailscale funnel`` delivers traffic on 127.0.0.1 with
    proxy headers. With the tunnel cookie flow removed there is nothing
    such a request can present — every proxied request fails closed."""
    c = _loopback_client()
    r = c.get("/sessions", headers=headers)
    assert r.status_code == 401


def test_proxied_tripwire_applies_to_every_path() -> None:
    """No static-UI allowlist anymore: /health, SPA shell and assets fail
    closed under proxy headers just like the API."""
    c = _loopback_client()
    fwd = {"x-forwarded-for": "203.0.113.5"}
    assert c.get("/health", headers=fwd).status_code == 401
    assert c.get("/", headers=fwd).status_code == 401
    assert c.get("/assets/foo.js", headers=fwd).status_code == 401
    # Even the correct pairing Bearer cannot launder proxied traffic.
    token = pairing.get_or_create_token()
    r = c.get("/sessions", headers={**fwd, "Authorization": f"Bearer {token}"})
    assert r.status_code == 401


def test_tunnel_cookie_is_not_a_credential_anymore() -> None:
    """The removed ``nexus_tunnel_token`` cookie grants nothing: proxied
    traffic carrying it is still 401 (a stale browser cookie from the old
    sharing flow must not resurrect access)."""
    c = _loopback_client()
    c.cookies.set("nexus_tunnel_token", "leftover-from-the-old-flow")
    fwd = {"x-forwarded-for": "203.0.113.5"}
    r = c.get("/sessions", headers=fwd)
    c.cookies.clear()
    assert r.status_code == 401


# ── non-loopback (tailnet bind): static-token gate ───────────────────────────


def test_health_stays_auth_free_for_direct_clients() -> None:
    """/health is the reachability probe — open on every direct surface."""
    assert _tailnet_client().get("/health").status_code == 200


def test_tailnet_client_without_any_token_is_401() -> None:
    """Fail closed: no pairing token minted, no env token configured."""
    c = _tailnet_client()
    assert c.get("/sessions").status_code == 401


def test_tailnet_client_with_pairing_bearer_passes() -> None:
    token = pairing.get_or_create_token()
    c = _tailnet_client()
    r = c.get("/sessions", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert c.get("/status", headers={"Authorization": f"Bearer {token}"}).status_code == 200


def test_wrong_bearer_token_is_401() -> None:
    pairing.get_or_create_token()
    c = _tailnet_client()
    r = c.get("/sessions", headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401


def test_legacy_query_token_fallback() -> None:
    """``?token=`` remains for clients that cannot set headers (SSE/EventSource)."""
    token = pairing.get_or_create_token()
    c = _tailnet_client()
    assert c.get(f"/sessions?token={token}").status_code == 200
    assert c.get("/sessions?token=wrong").status_code == 401


# ── env access token (unit — no app rebuild needed) ──────────────────────────


def _mw_request(
    *,
    client: tuple[str, int] = ("127.0.0.1", 1234),
    headers: dict[str, str] | None = None,
    path: str = "/sessions",
    query_string: bytes = b"",
) -> Request:
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": query_string,
        "root_path": "",
        "headers": [
            (k.lower().encode("latin-1"), v.encode("latin-1"))
            for k, v in (headers or {}).items()
        ],
        "client": client,
        "server": ("testserver", 80),
    }
    return Request(scope)


async def _ok_call_next(request: Request) -> JSONResponse:
    return JSONResponse({"ok": True})


async def test_env_access_token_authorizes_non_loopback_only() -> None:
    mw = LoopbackOrTokenMiddleware(None, access_token="env-secret", client_store=None)
    # Correct Bearer on a direct non-loopback client → through.
    ok = await mw.dispatch(
        _mw_request(client=("100.64.0.9", 5), headers={"authorization": "Bearer env-secret"}),
        _ok_call_next,
    )
    assert ok.status_code == 200
    # Wrong Bearer → 401.
    wrong = await mw.dispatch(
        _mw_request(client=("100.64.0.9", 5), headers={"authorization": "Bearer nope"}),
        _ok_call_next,
    )
    assert wrong.status_code == 401
    # Legacy ?token= fallback accepts the env token too.
    qp = await mw.dispatch(
        _mw_request(client=("100.64.0.9", 5), query_string=b"token=env-secret"),
        _ok_call_next,
    )
    assert qp.status_code == 200
    # Loopback stays credential-free (the env token is not required there).
    loop = await mw.dispatch(_mw_request(client=("127.0.0.1", 5)), _ok_call_next)
    assert loop.status_code == 200
    # And the tripwire holds even with the correct env token presented.
    proxied = await mw.dispatch(
        _mw_request(
            client=("127.0.0.1", 5),
            headers={"x-forwarded-for": "1.2.3.4", "authorization": "Bearer env-secret"},
        ),
        _ok_call_next,
    )
    assert proxied.status_code == 401


# ── removed surface stays removed ────────────────────────────────────────────


def test_tunnel_routes_are_gone() -> None:
    """/tunnel/* must not come back: the admin + redeem + probe routes were
    deleted with the sharing feature. GETs fall through to the SPA shell
    catch-all (HTML, never a JSON API body), and POSTs never reach any
    redeem/start flow."""
    c = _loopback_client()
    r = c.get("/tunnel/status")
    assert "application/json" not in r.headers.get("content-type", "")
    r = c.post("/tunnel/redeem", json={"code": "XXXX-XXXX"})
    assert r.status_code not in (200, 400, 401)
    r = c.post("/tunnel/start", json={"provider": "cloudflare"})
    assert r.status_code not in (200, 400)
