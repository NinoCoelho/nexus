"""Unit tests for tailscale CLI discovery (``nexus.tailscale_cli``).

Extracted verbatim from the retired tunnel package's provider when tunnel
sharing was removed — :mod:`nexus.server.bind` consumes ``find_binary()``
for the ``tailscale ip -4`` resolution behind ``[server].bind =
"tailscale"``. The probe behavior below is why the macOS GUI install
works at all.
"""

from __future__ import annotations

import os
import subprocess

import pytest

from nexus import tailscale_cli as tc


def test_parse_status_json_tolerates_leading_junk() -> None:
    raw = 'Warning: client version mismatch\n{"BackendState": "Running"}'
    assert tc._parse_status_json(raw) == {"BackendState": "Running"}
    assert tc._parse_status_json("") is None
    assert tc._parse_status_json("The Tailscale GUI failed to start: CLIError 3.") is None


def test_status_probe_skips_cli_that_prints_junk_to_stdout(
    monkeypatch,
) -> None:
    """Regression (.app on macOS): the GUI-bundled CLI prints a human error to
    stdout with rc=0 outside a GUI session — the probe must fall through to
    the next candidate instead of failing the JSON parse."""
    junk = subprocess.CompletedProcess(
        [], 0, stdout=b"The Tailscale GUI failed to start: (Tailscale.CLIError error 3.)", stderr=b"",
    )
    good = subprocess.CompletedProcess(
        [], 0, stdout=b'{"BackendState": "Running", "Self": {"DNSName": "m.ts.net."}}', stderr=b"",
    )
    monkeypatch.setattr(tc, "_resolved_cli", tc._resolved_cli)  # restore after test
    monkeypatch.setattr(tc, "_candidates", lambda: ["/fake/gui-tailscale", "/fake/brew-tailscale"])
    runs = iter([junk, good])
    monkeypatch.setattr(tc.subprocess, "run", lambda *a, **k: next(runs))
    status = tc._tailnet_status()
    assert status["BackendState"] == "Running"
    assert tc._resolved_cli == "/fake/brew-tailscale"


def test_status_probe_all_candidates_fail_surfaces_real_output(monkeypatch) -> None:
    junk = subprocess.CompletedProcess(
        [], 0, stdout=b"The Tailscale GUI failed to start: (Tailscale.CLIError error 3.)", stderr=b"",
    )
    monkeypatch.setattr(tc, "_resolved_cli", tc._resolved_cli)  # restore after test
    monkeypatch.setattr(tc, "_candidates", lambda: ["/fake/only-cli"])
    monkeypatch.setattr(tc.subprocess, "run", lambda *a, **k: junk)
    with pytest.raises(tc.TailscaleError, match="GUI failed to start"):
        tc._tailnet_status()


def test_find_binary_returns_none_when_no_cli(monkeypatch) -> None:
    """No PATH hit and no .app-bundle binary → None (bind.py then raises its
    readable BindError instead of shelling out to a missing binary)."""
    monkeypatch.setattr(tc.shutil, "which", lambda _: None)
    monkeypatch.setattr(os.path, "isfile", lambda _: False)
    assert tc.find_binary() is None
    assert tc.cli_available() is False


def test_candidates_include_app_bundle_before_homebrew(monkeypatch) -> None:
    """PATH first, then the macOS GUI bundle, then the common symlinks."""
    monkeypatch.setattr(tc.shutil, "which", lambda _: None)
    monkeypatch.setattr(os.path, "isfile", lambda _: True)
    monkeypatch.setattr(os, "access", lambda _, __: True)
    cands = tc._candidates()
    assert cands[0] == "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    assert cands == list(dict.fromkeys(cands))  # deduped
