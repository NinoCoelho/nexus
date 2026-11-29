# Development setup — and the traps that cost time

Written for: a developer picking up the uplift work on a fresh machine,
especially behind a corporate proxy.

Read [`uplift-plan.md`](uplift-plan.md) for *what* we are building. This file is
only about getting a working environment and knowing which numbers are normal.

---

## 1. Toolchain

```bash
# Backend (from agent/)
uv sync
uv run pytest --ignore=tests/live     # the regression net
uv run ruff check src tests

# Frontend (from ui/)
npm install
npm run build                         # tsc + vite; type errors fail the build
```

### If `uv` and `ruff` "aren't installed"

Check before installing anything. On Windows they are commonly already present
as Python user-scripts but **not on `PATH`**:

```bash
ls ~/AppData/Roaming/Python/Python313/Scripts/   # uv.exe, uvx.exe, ruff.exe
python -m uv --version                            # works without PATH
```

Either add that `Scripts` directory to `PATH` or drive them through
`python -m uv`. Do not `pip install` a second copy.

---

## 2. The corporate-TLS trap

**Symptom.** `uv sync` fails on exactly one or two packages — the two spaCy
models — with:

```
error: Failed to download `en-core-web-sm @ https://github.com/explosion/...whl`
  cause: invalid peer certificate: UnknownIssuer
```

Everything from PyPI resolves fine, so it looks like a GitHub outage or a bad
pin. It is neither.

**Cause.** The machine sets

```
SSL_CERT_FILE=C:\Users\Public\Documents\.certificates\RSA_Bundled_Certs.pem
```

That bundle holds ~13 corporate certificates, and `SSL_CERT_FILE`
**replaces** the trust root set rather than adding to it. So:

- hosts the proxy *intercepts* (PyPI) present a corporate-signed cert → trusted,
- hosts it passes through (`github.com`, real DigiCert chain) → issuer missing
  → `UnknownIssuer`.

That asymmetry is why only the GitHub-hosted wheels fail. `curl` is unaffected
because the MinGW build uses Schannel (the Windows store), not `SSL_CERT_FILE` —
so "curl works, uv doesn't" is expected and not a clue that uv is broken.

`UV_NATIVE_TLS=1` / `UV_SYSTEM_CERTS=1` do **not** fix it.

**Fix.** Concatenate the corporate bundle with a public root bundle and point
`SSL_CERT_FILE` at the result:

```bash
mkdir -p /tmp/certs
cat "C:/Users/Public/Documents/.certificates/RSA_Bundled_Certs.pem" \
    /mingw64/etc/ssl/certs/ca-bundle.crt > /tmp/certs/combined.pem
grep -c "BEGIN CERT" /tmp/certs/combined.pem    # expect ~134

cd agent
SSL_CERT_FILE='C:\Temp\certs\combined.pem' uv sync
```

Export `SSL_CERT_FILE` in your shell profile to make it stick. Note `uv` wants a
**Windows** path even under git-bash.

The same asymmetry is the likely cause of the blocked npm registry reported in
earlier handover notes — try `npm config set cafile` with the combined bundle
before concluding `npm install` is impossible.

---

## 3. Baselines — do not chase these

Establish your own before judging any change. Known-good values at
`46cfd20`:

| Check | Value | Note |
|---|---|---|
| `ruff check src tests --select F` | **9** | the number that matters — pyflakes, i.e. undefined names and unused imports |
| `ruff check src tests --select E` | 730 | **723 are `E501`** (line > 100) |
| `ruff check src tests` (no select) | 1,388 | see the warning below |
| `uv run pytest --ignore=tests/live` | ~1,983 pass / 6 fail | the 6 are pre-existing; `test_server_sse` yolo and `test_anthropic_oauth_headers` are known |

**The 1,388 figure is a version artifact, not rot.** `agent/pyproject.toml`
configures only `line-length = 100` under `[tool.ruff]` — there is no
`[tool.ruff.lint] select` — and `ruff` is **unpinned** in dev dependencies
(`"ruff"`). Ruff 0.16's default rule set is far broader than older versions', so
it reports `BLE001` (303), `I001` (226), `B008` (148), `S110` (142) and friends
that no one ever opted into. Gate on `--select F` and on not adding new `E501`s.

If you want the broad set to mean something, pin ruff and add an explicit
`[tool.ruff.lint] select` in the same commit. Until then, treat it as noise.

### The 9 `F` findings

Three are a real bug, six are cosmetic:

```
src/nexus/agent/_loom_bridge/registry.py:484  F821 Undefined name `handle_trigger_info`
src/nexus/agent/_loom_bridge/registry.py:487  F821 Undefined name `handle_trigger`
src/nexus/agent/_loom_bridge/registry.py:490  F821 Undefined name `handle_delete_trigger`
src/nexus/cli/__init__.py:19                  F401 `.run_cmd.run_app` unused
src/nexus/cli/run_cmd.py:16                   F401 `sys` unused
tests/test_browser_tool.py:1151               F541 f-string without placeholders
tests/test_cli_run.py:11                      F401 `typer` unused
tests/test_team_package.py:154,155            F841 unused locals
```

See §4 for the first three. `cli/__init__.py:19` may be a deliberate re-export —
verify `nexus run` still works before "fixing" it.

---

## 4. Known live bug: `manage_triggers` raises `NameError` on every call

Found while establishing the lint baseline; recorded here because it changes how
you read the Workflows subsystem.

`_loom_bridge/registry.py:125-130` imports from `nexus.tools.trigger_tool` only
the three **ToolSpecs** plus `get_engine_getter`:

```python
from nexus.tools.trigger_tool import (
    DELETE_TRIGGER_TOOL,
    TRIGGER_INFO_TOOL,
    TRIGGER_TOOL,
    get_engine_getter,
)
```

It does **not** import the handler functions. Lines 483-490 then define wrappers
that call `handle_trigger_info` / `handle_trigger` / `handle_delete_trigger`,
which are not in scope, and those wrappers are registered in `_TOOL_TABLE` at
`:503-505`. Every call therefore raises `NameError`.

Every sibling import on the surrounding lines pulls in both the spec *and* the
handler — e.g. `HEARTBEAT_MANAGE_TOOL, handle_heartbeat_manage_tool` on `:122`,
and `TEAM_PACKAGE_TOOL, handle_team_package` on `:131`. The trigger import is
the lone exception, so this is an oversight, not a design.

`tests/test_trigger_tool.py` exercises the handlers **directly**, which is
exactly why the suite is green while the registered path is dead — a unit-test
blind spot worth remembering when you add tools.

**Do not fix it.** The agreed plan discontinues Workflows entirely
([`uplift-plan.md`](uplift-plan.md) WS7), and `trigger_tool.py` goes with it.
The bug is useful as evidence: the agent-facing trigger surface never worked,
which plausibly explains both the single commit in 90 days and why nobody
noticed. `manage_heartbeat` does the same job, imports correctly, and works.

---

## 5. Operating rules that have cost time before

Condensed from `handover/05-known-traps.md`, which has the full list with
incident detail.

1. **Restart the daemon after any change under `agent/src`** before treating a
   live report as a code bug: `uv run nexus daemon stop && uv run nexus daemon
   start`. A stale daemon has sent people after the wrong code twice. Probe that
   the new code is live with a known-new endpoint.
2. **Diagnose from runtime state, not by re-reading source.** Logs are local
   time; SQLite `CURRENT_TIMESTAMP` is UTC — a "no rows" query on the wrong
   window looks like absence of evidence.
3. **Every `config.save()` rewrites the whole TOML.** A field missing from
   `config_file._cfg_to_dict` / `_provider_to_dict` is silently wiped. Add the
   serializer and a round-trip test in the same commit as any new config field.
4. **Never let a test touch the real config.** `local_llm/manager._load_config`
   builds its path from `Path.home()` inline; a delete-model test once replaced
   a user's real model list. Patch `nexus.config_file.CONFIG_PATH`.
5. **Migrations read rows positionally** — loom's connection has no
   `row_factory`, and a `row["col"]` access once left a half-migrated database.
   They run on every boot, so they must be idempotent and self-healing.
6. **Test the Portuguese path.** The owner's vault is largely pt-BR and an
   English-only verification silently broke the `pt` spaCy pipeline (different
   entity labels). Never index model-produced labels with a bare `MAP[label]`.
7. **Two daemons double all background work**, and two processes polling the
   same Telegram token get a 409. Daemon plus a foreground `serve` is the usual
   cause.
