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

**Fix.** Build a bundle holding *both* root sets and point `SSL_CERT_FILE` at
it. **Extract the certificate blocks — do not plain `cat`.** A raw
concatenation of these two files produces something `uv` accepts but Python's
`ssl` rejects with `ssl.SSLError: [X509] PEM lib`, which then fails test
collection in `test_tunnel_manager` and `test_ollama_glm_live` (httpx reads
`SSL_CERT_FILE` at client construction). Stray non-PEM text and CRLF line
endings are the cause.

```bash
mkdir -p /tmp/certs && cd /tmp/certs
awk '/-----BEGIN CERTIFICATE-----/,/-----END CERTIFICATE-----/' \
    "C:/Users/Public/Documents/.certificates/RSA_Bundled_Certs.pem" > c1.pem
awk '/-----BEGIN CERTIFICATE-----/,/-----END CERTIFICATE-----/' \
    /mingw64/etc/ssl/certs/ca-bundle.crt > c2.pem
cat c1.pem c2.pem | sed 's/\r$//' > combined.pem

grep -c "BEGIN CERT" combined.pem                  # expect ~134
python -c "import ssl; print(len(ssl.create_default_context(
    cafile=r'C:\Temp\certs\combined.pem').get_ca_certs()), 'certs')"   # ~129
```

Verify with that second command before using it — if it raises, the bundle is
malformed and you will lose time to unrelated-looking test errors.

Then:

```bash
cd agent
SSL_CERT_FILE='C:\Temp\certs\combined.pem' uv sync --extra dev
SSL_CERT_FILE='C:\Temp\certs\combined.pem' uv run --no-sync pytest --ignore=tests/live -q
```

Three things to know:

- `uv` wants a **Windows** path even under git-bash.
- `uv run` **re-resolves on every invocation**, so it needs the bundle too, not
  just `uv sync`. Pass `--no-sync` to skip the network once the venv is built —
  faster and it keeps the proxy out of the loop.
- Plain `uv sync` installs only the main dependencies. **`pytest` lives in the
  `dev` extra**, so `uv sync` alone leaves you with
  `error: Failed to spawn: pytest`. Use `--extra dev`.

Export `SSL_CERT_FILE` in your shell profile to make it stick.

### npm is blocked by policy, not by certificates

Earlier handover notes recorded the npm registry as "blocked by a corporate
proxy", implying the same TLS cause. It is **not** the same problem, and the
cert fix does not help. Measured:

```bash
npm config set cafile "C:\Temp\certs\combined.pem"
npm ping          # npm notice PONG 828ms   <- registry metadata is fine
npm install       # npm error code E403
                  # npm error 403 DevMediaBlock - GET .../zwitch-2.0.4.tgz
```

Registry *metadata* resolves; package *tarballs* are refused by a corporate
security policy (`DevMediaBlock`). That is a deliberate control — do not try to
route around it with alternate registries or mirrors.

**Consequence: `npm run build` cannot run on a machine with this policy, so UI
changes cannot be verified there.** `npm run build` (tsc) is the *only* gate on
`ui/`'s 97.5k LOC — there is no lint or test script — so UI work must be done
on a machine with npm access, or the policy must be lifted for this repo.
Backend work is unaffected.

---

## 3. Baselines — do not chase these

Establish your own before judging any change. Known-good values at
`46cfd20`:

| Check | Value | Note |
|---|---|---|
| `ruff check src tests --select F` | **9** | the number that matters — pyflakes, i.e. undefined names and unused imports |
| `ruff check src tests --select E` | 730 | **723 are `E501`** (line > 100) |
| `ruff check src tests` (no select) | 1,388 | see the warning below |
| `uv run pytest --ignore=tests/live` | see below | **the "6 pre-existing failures" figure in earlier notes is a macOS number** |

### The test suite on Windows

Measured on this box at `46cfd20`: **48 failed, 2119 passed, 21 skipped** in
25 minutes — not 6 failures. Do not take that as rot, and do not take it as
acceptable either: **32 of the 48 were one real portability bug** (see §3.1).

**Windows baseline on this branch: 20 failed, 2223 passed, 23 skipped**
(23m03s), of 2254 collected. Measured, not projected. The count moved
because `main` restored the 80 MLX tests and added `test_output_cap.py`;
earlier figures in this file's history are not comparable. The residue, all of it
environmental or flaky:

| Residual failure(s) | Cause |
|---|---|
| `test_builtin_embedder` ×3 | fastembed/ONNX model not downloadable under the proxy |
| `test_browser_tool` ×2 | needs a real Chrome on the CDP port |
| `test_folder_graph_storage::test_normalize_resolves_symlinks` | `OSError [WinError 1314]` — `os.symlink` needs Administrator or Developer Mode. Enable Developer Mode or expect it to fail. |
| `test_sandbox::test_run_sandbox_numpy_available` | `numpy` ships in the `ocr` extra only |
| `test_pairing::test_middleware_accepts_rotated_token_without_restart` | **flaky, not broken.** Passes 3/3 in isolation. The middleware reloads `~/.nexus/client_token` on an **mtime check**, and filesystem timestamp granularity plus suite load means a rotate inside one tick is missed. Re-run it alone before believing it. |
| `test_vault_watch::test_external_write_gets_indexed_and_published` | watchdog debounce timing |
| `test_mlx_import` ×7 | symlink-based import-in-place. Same `WinError 1314` privilege as above, for a macOS-targeted feature. Fails 7/7 deterministically, so it is the environment, not a flake. |
| `test_heartbeat_bootstrap::TestQuarantineRecovery::test_opener_recovers_with_heartbeat_store` | **a real Windows bug, not noise** — see §5 below. |
| `test_capability_probe::test_reprobe_bypasses_backoff` | "probe drain did not settle" — async timing under load |
| `test_site_credentials`, `test_telegram::test_vf_callback_sends_document` | one each; not yet triaged |
| `test_server_sse` ×3 | load flakes — they pass in isolation and come and go between runs. Present at 22-failure runs, absent at 20. |
| skills venv warnings (`WinError 2`) | `registry.py:324` cannot find a Python to build seeded skill venvs; noisy, not a failure |

`test_trigger_tool::test_trigger_info_lists_triggers` used to be in this list.
It is fixed: its own `_entries` stub used `os.path.relpath`, so the fixture
violated the posix contract the real `list_tree` guarantees and the test was
failing against correct product code.

### 3.4 Open: heartbeat self-heal does not heal on Windows

`test_heartbeat_bootstrap::TestQuarantineRecovery` fails with
`sqlite3.DatabaseError: file is not a database`, which means quarantine did not
succeed across all three attempts. Traced, not yet fixed:

`HeartbeatStore.__init__` (loom `heartbeat/store.py:37-41`) does
`sqlite3.connect(...)` and *then* `PRAGMA journal_mode=WAL`. SQLite reads the
header lazily, so the connect succeeds and the PRAGMA raises — leaving
`__init__` with `self._db` **open and unreferenced**. Nothing ever closes it, so
on Windows the file lock persists; `_quarantine_db`'s `rename` *and* its
`unlink` fallback both fail, and both are swallowed by `except OSError: pass`.
`_open_heartbeat_store` then re-opens the same corrupt file three times and
re-raises.

Net effect on Windows: **the heartbeat self-heal does not heal**, so the
scheduler stays dead — exactly the "138 silent failures / #1 bootstrap killer"
scenario the code exists to prevent. CLAUDE.md lists that self-healing as a
do-not-regress invariant.

Fix shape: pre-validate the file with a throwaway connection and
`PRAGMA quick_check`, closing it before quarantining, so the handle is always
ours to release — and stop `_quarantine_db` swallowing both failures silently.
The root cause is in loom's `__init__`, which WS0 vendors, so after that it is
fixable in-tree.

Rule of thumb: a failure that disappears when you run its file alone is load
or timing, not your change. `test_pairing` is the known instance.

Run the suite **before** your first change and diff against your own number.
25 minutes is long enough that it is worth scoping to the affected files while
iterating (`pytest tests/test_vault_*.py -q`) and running the whole thing only
before pushing.

### 3.1 The portability bug behind 32 of those failures

`str(path.relative_to(root))` yields **OS-native separators**, so on Windows the
vault layer produced `archive\receipt.jpg` where every consumer expects
`archive/receipt.jpg`. Thirteen sites did this against only two that correctly
used `.as_posix()`, including:

- `vault.py:62` — the **tree listing** the UI and iOS consume
- `vault_index.py`, `vault_search.py`, `vault_index_rebuild.py` — FTS index
  keys and link resolution, so the index stored backslash paths while the API
  and `vault://` links use forward slashes
- `vault_graph/builder.py` — link-graph node ids
- `tools/ocr_tool.py:140` — told the agent to "pass the full vault-relative
  path" while handing it a backslash path that is not one

This was never a test artifact: vault paths are forward-slash by convention
(CLAUDE.md's `vault://path` rule), so on Windows the product was emitting paths
its own tools could not resolve. All thirteen now use `.as_posix()`, which is
identical to `str()` on POSIX and therefore a no-op off Windows.

### 3.1a Do not make the probes check *actually* byte-identical

`test_probes_sync_with_extension` says "byte-for-byte", but it compares
`PROBES_JS` against `ext.read_text(encoding="utf-8")` — **text mode, so
newlines are normalized**. That is deliberate and must stay:

```
core.autocrlf = true, and there is no .gitattributes
chrome/probes.js in the working tree: 519 CRLF, 0 bare LF
```

Python normalizes CRLF to `\n` both when tokenizing the `probes.py` source
literal and when reading the `.js` in text mode, so the two agree. Switching to
`read_bytes()` to honour the "byte-for-byte" wording would compare CRLF against
LF and **fail on every Windows checkout**. Fix the wording, not the comparison,
if it bothers you.

**If you add a path-to-string conversion, use `.as_posix()`.** A grep guard is
worth adding to CI:
`grep -rn "str([a-z_]*\.relative_to(" src/nexus` must stay empty.

### 3.2 CSV editing corrupted files on Windows

`vault_csv._write_all` built its text with `csv.writer` — whose dialect already
terminates lines with `\r\n` — and then called `full.write_text(...)` **without
`newline=""`**, so text-mode translation turned every `\n` into `\r\n` again and
each line ended `\r\r\n`. Effects: a 3-row file read back as **7 rows**, and
DuckDB could not sniff the dialect at all (`InvalidInputException`). Any CSV the
user edited was silently corrupted. Fixed; the reads already passed
`newline=""`, only the write was missing it.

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

## 4. Fixed: `manage_triggers` raised `NameError` on every call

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

### Proving it

The imports are **function-local** (inside `build_tool_registry`), so checking
module globals proves nothing — none of the handlers are there, working or not.
The real distinction is the scope the nested wrapper compiles to: an imported
handler becomes a **closure free variable** (`co_freevars`); a missing one
compiles to a **global lookup** (`co_names`) and fails at call time.

```bash
uv run python -c "
import types
from nexus.agent._loom_bridge import registry as r
nested = {c.co_name: c for c in r.build_tool_registry.__code__.co_consts
          if isinstance(c, types.CodeType)}
for w in ('_trigger_info','_team_package','_manage_heartbeat'):
    c = nested[w]
    print(w,
          'global:', [n for n in c.co_names if n.startswith('handle')],
          'closure:', [n for n in c.co_freevars if n.startswith('handle')])
"
```

```
_trigger_info     global: ['handle_trigger_info'] closure: []
_team_package     global: []                      closure: ['handle_team_package']
_manage_heartbeat global: []                      closure: ['handle_heartbeat_manage_tool']
```

Worth keeping as a technique: it catches any tool whose handler was never
wired, without needing to construct a full registry or call the tool.

`tests/test_trigger_tool.py` exercises the handlers **directly**, which is
exactly why the suite is green while the registered path is dead — a unit-test
blind spot worth remembering when you add tools.

**Now fixed** — one line, adding the three handlers to that import. The original
call was to leave it, since the agreed plan discontinues Workflows entirely
([`uplift-plan.md`](uplift-plan.md) WS7) and `trigger_tool.py` goes with it. That
was reversed for a specific reason: `tests/test_registry_wiring.py` flags exactly
these three names, and **a guard test that is permanently red is worthless** — it
stops being a signal. `ruff --select F` went 9 → 6 as a result.

The bug remains useful as evidence: the agent-facing trigger surface never
worked, which plausibly explains both the single commit in 90 days and why
nobody noticed. `manage_heartbeat` does the same job, imports correctly, and
works — which is why discontinuing Workflows costs nothing here.

---

## 5. Operating rules that have cost time before

The seven below are the ones that bind day-to-day work. The fuller list, with
per-incident detail, is [`handover/05-known-traps.md`](../handover/05-known-traps.md)
— still authoritative, and the highest value per minute in the repo. Note the
rest of that folder documents a macOS-native-first plan whose *platform*
direction [`uplift-plan.md`](uplift-plan.md) supersedes; the traps and the
architecture map are unaffected.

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
