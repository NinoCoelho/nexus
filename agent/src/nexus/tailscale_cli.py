"""Tailscale CLI discovery — the client the tailnet bind and pairing shell out to.

``[server].bind = "tailscale"`` resolves the machine's Tailscale IPv4 by
running ``tailscale ip -4`` (see :mod:`nexus.server.bind`), and pairing /
status surfaces talk to the same binary. This module owns the discovery of
*which* ``tailscale`` executable to use and how to read daemon status from it.

macOS quirk worth preserving: the GUI install (Tailscale.app) does not
always symlink the CLI into /usr/local/bin, so PATH alone is not enough —
``_candidates`` also probes the well-known .app-bundle location. And
"first found" is not necessarily "usable": the GUI-bundled CLI prints a
human-readable error to stdout with rc=0 when invoked outside a GUI
session context, so :func:`_tailnet_status` probes every candidate with
``status --json`` and caches whichever one actually answers JSON.

No tunnel/funnel/serve publishing lives here — Nexus is loopback /
tailnet-bind only. This module only discovers the CLI and reads status.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess

log = logging.getLogger(__name__)


class TailscaleError(RuntimeError):
    """Raised when the tailscale CLI / daemon is unusable."""


# macOS GUI install doesn't always symlink the CLI into /usr/local/bin.
# Order matters least — _tailnet_status() probes every candidate and caches
# whichever one actually answers `status --json` (the GUI-bundled CLI prints
# a human-readable error to stdout with rc=0 when invoked outside a GUI
# session context, e.g. from a packaged .app, so "first found" isn't
# necessarily "usable").
_EXTRA_BINARY_PATHS = (
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    "/usr/local/bin/tailscale",
    "/opt/homebrew/bin/tailscale",
)

# CLI that successfully answered `status --json` in this process. All later
# commands go through it — mixed CLIs against one daemon work, but sticking
# to the probed one avoids version-skew surprises.
_resolved_cli: str | None = None


def _candidates() -> list[str]:
    """Every tailscale CLI we could find, PATH first, deduped, ordered."""
    out: list[str] = []
    found = shutil.which("tailscale")
    if found:
        out.append(found)
    for candidate in _EXTRA_BINARY_PATHS:
        if candidate not in out and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            out.append(candidate)
    return out


def find_binary() -> str | None:
    """Locate a tailscale CLI, or None if not installed."""
    cands = _candidates()
    return cands[0] if cands else None


def cli_available() -> bool:
    """True when a tailscale CLI can be found."""
    return bool(_candidates())


def _run(cmd: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess[bytes]:
    """Run the probed (or first-found) tailscale CLI. Fixed argv, never shell."""
    binary = _resolved_cli or find_binary()
    if binary is None:
        raise TailscaleError(
            "tailscale CLI not found. Install Tailscale (e.g. `brew install tailscale` "
            "or https://tailscale.com/download) and make sure `tailscale` is on PATH.",
        )
    full = [binary, *cmd]
    log.info("running: %s", " ".join(full))
    return subprocess.run(  # noqa: S603 — fixed argv, tailscale binary from disk
        full,
        capture_output=True,
        timeout=timeout,
    )


def _parse_status_json(raw: str) -> dict | None:
    """Parse `status --json` output, tolerating leading junk lines."""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        brace = raw.find("{")
        if brace < 0:
            return None
        try:
            parsed = json.loads(raw[brace:])
        except json.JSONDecodeError:
            return None
    return parsed if isinstance(parsed, dict) else None


def _tailnet_status() -> dict:
    """Parse `tailscale status --json`; raise readable errors when unusable.

    Probes every candidate CLI and caches the first one that answers with
    JSON — a CLI that prints diagnostics to stdout (rc=0) is skipped, and if
    none work, the per-CLI failures are included in the error.
    """
    global _resolved_cli
    problems: list[str] = []
    for binary in _candidates():
        try:
            proc = subprocess.run(  # noqa: S603 — fixed argv
                [binary, "status", "--json"],
                capture_output=True,
                timeout=15,
            )
        except subprocess.TimeoutExpired:
            problems.append(f"{binary}: timed out")
            continue
        stdout = proc.stdout.decode("utf-8", errors="replace")
        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", errors="replace").strip()
            problems.append(f"{binary}: {stderr.splitlines()[0] if stderr else f'exit {proc.returncode}'}")
            continue
        data = _parse_status_json(stdout)
        if data is None:
            first = stdout.strip().splitlines()[0] if stdout.strip() else "no output"
            problems.append(f"{binary}: {first}")
            continue
        if _resolved_cli != binary:
            log.info("tailscale CLI resolved to %s", binary)
        _resolved_cli = binary
        return data
    detail = "; ".join(problems) or "no tailscale CLI found"
    raise TailscaleError(
        "Could not talk to the Tailscale daemon. Is Tailscale running and logged in? "
        f"Tried: {detail}",
    )
