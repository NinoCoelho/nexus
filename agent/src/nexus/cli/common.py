"""Loopback HTTP helpers shared by the Nexus CLI subcommands.

``nexus pair``, ``nexus browser``, ``nexus run`` and friends talk to the
*running server* over loopback HTTP rather than mutating in-process state —
the state lives in the daemon process. These three helpers are that
transport: resolve the API base (``NEXUS_PORT`` env, default 18989), issue
a JSON request with readable error output, and render a QR code to stdout
when ``qrcode`` happens to be installed.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

import typer


def _api_base() -> str:
    port = os.environ.get("NEXUS_PORT", "18989")
    return f"http://127.0.0.1:{port}"


def _request(method: str, path: str, body: dict | None = None) -> dict:
    url = f"{_api_base()}{path}"
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url=url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = json.loads(e.read().decode("utf-8")).get("detail", "")
        except Exception:
            pass
        typer.echo(f"error: {e.code} {detail}", err=True)
        raise typer.Exit(code=1)
    except urllib.error.URLError:
        typer.echo(
            "error: could not reach the Nexus server. Is the daemon running? "
            "(`uv run nexus daemon start`)",
            err=True,
        )
        raise typer.Exit(code=1)


def _print_qr(text: str) -> None:
    """Render a QR code to stdout. Skips silently if `qrcode` isn't installed."""
    try:
        import qrcode  # type: ignore[import-untyped]
    except ImportError:
        return
    qr = qrcode.QRCode(border=1)
    qr.add_data(text)
    qr.make(fit=True)
    qr.print_ascii(out=sys.stdout, invert=True)
