# Nexus Uplift — ground-up assessment and rebuild program

## Summary

Seven workstreams in seven milestones. The assessment sections below are the
evidence; skip to [Workstreams](#workstreams) for the work.

Net effect on size: roughly **−22,000 LOC removed** (Workflows ~15,600, dead UI
~4,930, broker ~1,200, paid skills ~4,600, loom dead/duplicated ~7,900 not
vendored, planner ~200, cookie extension ~630) against perhaps 4–6k added
(router, pagination, primitives, CDP cookie export, thread journal). The product
gets materially smaller and does more.

| WS | What | Headline |
|---|---|---|
| **WS0** | Absorb loom | Vendor the ~11k load-bearing LOC, drop ~5.6k dead + ~2.3k duplicated, delete the adapter seam and the 9 private reach-ins it hides |
| **WS1** | One thread per bot | 4 chokepoints + a migration that archives rather than merges; **cursor pagination is a precondition**; memory the agent can actually search |
| **WS2** | Model router | Consolidate 9 ad-hoc model slots into one capability-aware router with fallback chains; effort profiles, **no modes** |
| **WS3** | Skills + factory | Close a **guard bypass**, unify two contradictory contracts, make shipped fixes reachable, prune ~4,600 LOC of paid-API dead ends |
| **WS4** | Browser surfaces | Screenshots become **images, not paths**; unify the two surfaces' diverging vocabularies; fix `tap`/`key` |
| **WS5** | Web UX | Build the 6 missing primitives, replace **672 hardcoded colors**, dismantle `App.tsx` as a global store |
| **WS6** | Native contract | One documented SSE vocabulary, SSE resume cursor, typed responses + OpenAPI, per-device tokens; fix 3 iOS defects |
| **WS7** | Prune | **Workflows in full (~15,600 LOC)** + the broker (~1,200) + ~4,930 LOC dead UI + the cookie extension (replaced by CDP export); rework Dreaming |

**Five findings that changed the plan:**

1. **A parked form prompt answered on iOS bricks the session permanently.** iOS
   has zero handling for the 409-parked path, clears the prompt before the call,
   and `try?`-discards the error — so the turn stays parked and every subsequent
   message in that chat fails. The worst defect found.
2. **`GET /sessions/{id}` has no pagination at all.** This is the hard
   precondition for *both* headline goals — one endless thread and a mobile
   client.
3. **Cross-session reasoning-content leakage**: a process-global, never-reset
   positional list hands one session's reasoning text to another's messages on
   resume, then sends it upstream.
4. **The skill guard can be bypassed** by writing the payload to `scripts/`
   instead of `SKILL.md` — `_write_file` never scans.
5. **The multimodal tool-result channel is fully built and entirely unused** —
   no Nexus tool sets `ToolResult.content_parts`, which is why computer-use
   reads filenames instead of seeing pages. Far cheaper to fix than assumed.

Two claims from the earlier `handover/` plan are **wrong** and corrected below:
the skill wizard is alive (not dead), and the `chrome-devtools` skill does not
over-promise network/console actions.

## Context

Nexus is a self-hosted personal agent platform: a Python/FastAPI backend
(~94k LOC, 383 modules, 195 test files / ~42.7k LOC of tests, ~1,983 passing)
plus a React 19 + Vite web UI (~97k LOC, 451 files, 82 stylesheets). It stores
everything the user owns as markdown in a vault (`~/.nexus/vault/`) with FTS5
search, a backlinks graph and a knowledge graph on top. The agent writes its own
skills, drives a real Chrome over CDP, runs scheduled background work, and is
reachable from the web UI, a Chrome side panel and an iOS app.

It depends on **loom** (`github.com/NinoCoelho/loom`, ~20k LOC / 157 modules /
49 test files), pulled from GitHub by `agent/pyproject.toml:89`.

The product works but has accreted. The owner's ask, in their words: a
ground-up uplift that makes it *bigger and more useful* — bots become **single
chat bots** with real session persistence and history search so context is
compacted automatically while the agent can still review old memories; the
browser plugin and the skill factory get the same treatment; loom gets assessed
too; anything unused or useless gets proposed for removal; the UX is lifted and
the backend is prepared to also serve a **native iOS app**.

A previous planning pass produced a *macOS-native-first* program, kept in
`handover/` (3,400 lines across 15 files). **Its platform direction is
superseded** by the decisions below — macOS-native-first is shelved in favour of
web-UI-as-the-product — but its verified findings and trap list are reused
heavily and cited throughout, and its MLX workstream has since been **built and
verified on real hardware** by another developer (see the MLX note under
[Verification](#verification)). So treat `handover/` as: trap list and
architecture map still authoritative, `plan/` subfolder superseded except for
MLX, which shipped.

### Decisions taken (owner, this session)

| Decision | Choice |
|---|---|
| Platform | **Web UI is the product.** Uplift React; harden the HTTP/SSE API as a clean native-client contract; iOS is client #2. macOS-native-first is shelved. |
| Loom | **Absorb into Nexus.** Vendor what is used, delete the GitHub dependency and the `_loom_bridge` adapter seam. |
| Chat model | **One endless thread per bot.** Existing extra chats archived (never deleted), fully searchable via `history_recall`. |
| Keep | Teams / group chats. |
| Discontinued | **Hosted webhook broker** (`nexus/broker/`) and **Workflows in full — engine, triggers, routes and editor** (~15,600 LOC). Recurring agent work survives via `manage_heartbeat` and calendar events. |
| Model routing | **Consolidate the 9 existing ad-hoc model slots into one capability-aware `ModelRouter` with explicit fallback chains.** Cheap/local models do maintenance work; the chat model stays premium. |
| Plan/execute modes | **No user-facing modes**, and the dead `PlannerAgent` is **deleted**. The only user-facing controls are a per-bot *effort profile* and, optionally, a *read-only* toggle (consequence-based, not strategy-based). |
| Cookie extension | **Replaced by CDP export.** Keep `~/.nexus/cookies/` as the format; read cookies off the managed Chrome via `Network.getAllCookies`; delete `extension/` and its native-messaging host. |
| Paid skills | **Delete the no-free-tier cluster** (HeyGen: `heygen-skills` + `hyperframes`; EnsembleData: both Instagram skills) — ~4,600 LOC. Free-tier ones (Tavily, NewsAPI, AlphaVantage, Finnhub) stay. |
| Still open | Nothing blocking. |
| Next milestone | **WS0 (absorb loom)**, chosen over a baseline-cleanup milestone. |
| Branch | Rebase onto `main` and stay there. **Overtaken by events:** the first 4 uplift commits were merged to `main` (`6343aa6`) while another developer shipped the whole MLX workstream and verified it on hardware, so `handover/` and MLX are back — and keeping them is now right, not a compromise. |
| npm / UI | **Not unblockable.** `403 DevMediaBlock` stands, so `npm run build` cannot run here. WS5 is deferred and every UI item becomes handoff-only. |

---

# Already landed

Everything below is on this branch and verified. None of it starts a
workstream; most of it is bugs found while making the environment and the
baseline trustworthy. See [`development-setup.md`](development-setup.md) for the
measurements.

**Data-integrity and portability (Windows was never a working target):**

| Fix | Why it mattered |
|---|---|
| `.as_posix()` at 13 vault-layer sites | `str(path.relative_to(root))` emits native separators; the vault produced `archive\note.md` where the API, FTS index, `vault://` links and UI tree all expect `/`. **Resolved 32 of 48 test failures.** |
| `vault_search._norm_path`, `vault_index._norm_path` | The systemic survivor, missed by the first grep because `relative_to` and `str()` sat on different lines — and unconditional, since callers pass already-relative paths. These write `vault_fts.path` / `file_meta.path` while the *rebuild* paths write the same tables with `.as_posix()`: duplicate rows per file, deletes removing one spelling only (**removed files stayed searchable**), and `[[notes/foo]]` links that never resolved. |
| `markdown_links.py:92,112` | Relative-link resolution built `notes\sub\target.md` candidates that never matched — silent backlink degradation with no error. |
| `vault.write_file` + `vault_csv._write_all` → `newline=""` | `csv.writer` already emits `\r\n`; text-mode translation made it `\r\r\n`. A 3-row CSV read back as **7**, DuckDB could not sniff the dialect. Hit any CSV the user edited, and `ontology_store`'s `entity-types.csv` / `relations.csv` — GraphRAG's extraction quality knob. |
| `daemon/manager.py` → paths via `argv` | **`nexus daemon start` could not work on any Windows box.** `Path("{self.pid_file}")` baked into generated source makes `C:\Users\…` an invalid `\U` escape → child died with `SyntaxError`, parent reported only "PID file not created". |
| `encoding="utf-8"` at 11 sites | Platform default is cp1252 and the vault is largely Portuguese. Worst was `browser/flows.py`, where `ensure_ascii=False` *guarantees* non-ASCII reaches the encoder, on scraped form labels. |

**Correctness:**

| Fix | Why it mattered |
|---|---|
| `registry.py` trigger-handler import | `trigger` / `trigger_info` / `delete_trigger` raised `NameError` on **every** call and had never worked — the specs were imported, the handlers were not. I had planned to leave this (WS7 deletes Workflows), but a guard test that is permanently red is worthless, so the one-line import went in. |
| `tests/test_probes.py` → `encoding="utf-8"` | The probe byte-identity guarantee keeping CDP and the side panel perceiving identically was *unenforced* on every non-UTF-8 machine, not merely unverified. |
| `tests/test_trigger_tool.py` stub fidelity | The test's own `_entries` helper used `os.path.relpath`, so the stub violated the posix contract the real `list_tree` guarantees and failed against correct product code. A stub that does not honour its subject's contract. |
| `import "./DatabaseSchemaView.css"` | ER-diagram view rendered unstyled. **Unverified by `tsc`** — npm is policy-blocked. |

**Guardrails — worth more than the fixes, because they close the classes:**

- `tests/test_portability_guards.py` — bans `str(x.relative_to(y))`, bans bare
  `read_text`/`write_text` outside an explicit ASCII-safe allowlist, and pins
  `newline=""` on the two CSV writers. Source-level greps **on purpose**: these
  bugs are invisible on POSIX, so a behavioural test would pass on CI and on
  every maintainer's machine while the defect shipped. Found 6 sites beyond the
  ones I had already identified.
- `tests/test_registry_wiring.py` — walks the **bytecode** of every nested
  wrapper in `build_tool_registry` and asserts each `LOAD_GLOBAL` resolves. An
  imported handler compiles to a closure load and is invisible; a missing one
  compiles to a global load and is caught. Static by necessity: invoking every
  registered tool would launch Chrome, shell out, write to the vault and block
  on HITL. This is the check that would have caught the trigger bug, and it is
  cheap insurance for WS0's 585 import rewrites.
- `CLAUDE.md` conventions for `.as_posix()` and `encoding=`, plus the removal of
  its instruction to edit `features.py` — a file deleted in `b4f6779`.

**Docs:** `docs/features.md` rewritten (dead feature-flag section → removal
banner; iOS chat-UX section kept, its "not implemented" roadmap corrected since
both items ship). `docs/development-setup.md` and this plan added.

**Not started: WS0's 585-import rewrite.** The codemod is committed at
[`agent/scripts/ws0_vendor_loom.sh`](../agent/scripts/ws0_vendor_loom.sh) with
the keep/drop lists encoded in it, so the vendoring is reproducible rather than
living in someone's temp directory.

---

# Next steps

Ordered, with the reasoning for the order. Items 1–2 are hours-to-days; item 3
is the milestone.

### 1. Rebase onto `main` — **done, then redone**

First pass dropped the inherited `handover/` folder and the then-unexecuted MLX
provider by rebasing `--onto main dev-handover`. That turned out to be the wrong
basis within the hour: `main` had moved 25 commits, the first 4 uplift commits
had already been merged into it (`6343aa6`), and another developer had built out
the entire MLX workstream *and verified it on real hardware*. So the branch was
rebased again onto the updated `origin/main` — git correctly skipped the 4
already-merged commits by patch-id and replayed only the Tier-1 one. `handover/`
and MLX are back, and that is now the right state.

Two lessons worth keeping, both of which cost time here:

**Dropping a commit drops its fixes, not just its direction.** Dropping
`06bb5fc` ("macOS port plan … fix stale feature-flag docs") also dropped the
*fix* bundled with the plan: on the first rebase, `docs/features.md` reverted to
documenting the deleted `features.py` gating as live, and `CLAUDE.md` went back
to telling contributors to edit it. Both had to be re-fixed, and both then
conflicted on the second rebase.

**Check `origin` before rebasing, not after.** `main` had gained 25 commits
while this work was in flight, including a merge of this very branch. A
`git fetch` first would have made the first rebase unnecessary and avoided both
conflicts.

### 2. Land the Tier-1 data-integrity fixes as **their own commit, before WS0** — **done**

All six landed, plus three things the work turned up that were not in the plan:
six further `encoding=` sites surfaced by the new guard, a test stub that
violated the contract of the function it replaced, and the trigger-handler
import (fixed after all — a permanently-red guard test is worthless). The
original scoping below stands as the rationale.

This is the one place I'd push back on "straight to WS0", and the reason is
WS0's own verifiability rather than the bugs' urgency: **WS0's diff must be
purely mechanical** — 585 import rewrites, zero behaviour change, so that
"baseline unchanged" is a meaningful assertion. Mixing bug fixes into that diff
destroys the only property that makes a 585-line refactor reviewable. So these
land first, separately, and they are a day's work:

| # | Fix | Why it can't wait |
|---|---|---|
| 1 | `vault_search._norm_path` (`:55-63`) and `vault_index._norm_path` (`:72-79`) → `.as_posix()` | **Persisted bad state.** Both end `return str(p)` on an *already-relative* path, so Windows writes `archive\receipt.md` into `vault_fts.path` and `file_meta.path` — while `vault_search.py:203` and `vault_index_rebuild.py:61` write the **same tables** with `.as_posix()`. Two writers, two spellings: duplicate rows per file, and the stale-row reaper (`vault_search.py:225`) deletes the backslash rows each rebuild and re-adds them on the next write. Also `vault.py:284/290` delete only one spelling, so **removed vault files stay searchable**, and `vault_index.py:135-138` feeds backslash keys into `resolve_targets`, so **every multi-segment `[[notes/foo]]` link silently fails to resolve.** Needs a code fix *plus* a one-time forced reindex, because shipped installs already hold mixed keys. |
| 2 | `markdown_links.py:92,112-113` → `.as_posix()` | Independently breaks relative-link resolution: builds `notes\sub\target.md` candidates that never match. Degrades backlink quality with no error anywhere. |
| 3 | `vault.py:205` → add `newline=""` | The same bug I fixed in `vault_csv`, sitting in **`vault.write_file`, the vault's primary write path**. Live victim: `agent/ontology_store.py:355-363` writes `entity-types.csv` / `relations.csv` through it via `csv.DictWriter`, and reads back with `newline=""` — so it sees the `\r\r\n` garbage. The ontology is the quality knob for GraphRAG extraction. |
| 4 | `daemon/manager.py:186-213` → pass paths via `argv` | **`nexus daemon start` cannot work on any Windows box.** `:194` and `:197` interpolate `Path("{self.pid_file}")` into *generated Python source*, so `C:\Users\…` makes `\U` a Unicode escape → child dies with `SyntaxError: 'unicodeescape'`. The parent reports only "PID file not created" (`:251`), hiding it. A home dir starting `\n…` additionally injects a newline. The correct pattern is already in-tree at `tools/_sandbox.py:190`. |
| 5 | ~9 genuinely risky `encoding=` omissions | `browser/flows.py:95-121` is the worst: `write_text(json.dumps(..., ensure_ascii=False))` — `ensure_ascii=False` *guarantees* non-ASCII reaches the platform encoder, on scraped web form labels. Then `browser/site_notes.py:51,127` (agent-written prose), `vault_dashboard_skill.py:228,231` (writes cp1252, read back as utf-8 at `skills/registry.py:193` → mojibake or `UnicodeDecodeError`), and `skills/registry.py:311` (bare `read_text()` while its sibling at `:193` passes `encoding`). |

Then the two guardrails, which are worth more than the sweep itself because they
would have caught **all** of the above plus both bugs already fixed:

- A lint rule banning bare `read_text` / `write_text` / `open` without
  `encoding=`, and the grep guard already in the docs
  (`grep -rn "str([a-z_]*\.relative_to(" src/nexus` must stay empty).
- A test asserting every path returned by a vault API satisfies
  `"\\" not in path`.

Deliberately **not** in scope: the ~59 cosmetic encoding sites (PIDs, ports, hex
digests, `json.dumps` with default `ensure_ascii=True` — all ASCII-guaranteed),
`os.chmod(0o600)` being a no-op on Windows (needs ACLs, or an accepted-risk
note — it is a security gap, not corruption), and the POSIX-only
browser-binary discovery (`browser/manager.py:93-115`, no Windows arm, so the
whole browser toolchain returns `None` there — real, but it belongs in WS4).

### 3. WS0 — absorb loom

As chosen. Ready: the environment works, the baseline is measured (14 failed /
2153 passed on Windows), the codemod is staged, and the keep/drop lists are
settled. Add to WS0's test additions the **two registry guardrails** from the
wiring audit (see WS0 step 7) — they protect exactly the kind of silent
unwiring a 585-import rewrite could introduce.

### What the npm decision changes

With `npm run build` unavailable, **WS5 (web UX uplift) is deferred and every UI
item is handoff-only.** Concretely: the 672 hardcoded colors, the 6 missing
primitives, the `App.tsx` teardown, and WS7's ~4,930 LOC of dead-UI deletion all
need a machine that can build. The one UI change already shipped
(`DatabaseSchemaView.css` import) is flagged unverified in its commit.

This also means the plan's **M5-before-M6 argument no longer binds**: it existed
so WS5 wouldn't restyle `WorkflowFlow/` before deleting it. With WS5 deferred,
the Workflows *backend* removal can proceed on its own schedule, and only the
`ui/` half of that deletion waits. Backend workstreams — WS0, WS1, WS2, WS3, and
the `browser/` half of WS4 — are unaffected and are where the effort should go.

---

## Verified current state

Backend subsystems by size and 120-day commit activity (`git log --since`):

| Subsystem | LOC | files | commits/120d |
|---|---|---|---|
| `server/` | 26,231 | 84 | 63 |
| `agent/` | 18,357 | 69 | 51 |
| `tools/` | 7,012 | 27 | 7 |
| `telegram/` | 4,279 | 10 | 24 |
| `workflows/` | 3,976 | 26 | **1** |
| `browser/` | 3,168 | 7 | 16 |
| `cli/` | 3,119 | 23 | 12 |
| `local_llm/` | 3,074 | 11 | 3 |
| `dream/` | 1,842 | 9 | **1** |
| `skills/` | 1,527 | 7 | **1** |
| `broker/` | 1,194 | 8 | **0** |
| `vault_calendar/` | 1,145 | 7 | 1 |
| `heartbeat_drivers/` | 1,104 | 8 | 4 |
| `tts/` | 961 | 6 | 2 |
| `vault_kanban/` | 936 | 7 | 1 |
| `tunnel/` | 837 | 4 | 2 |
| flat `nexus/*.py` | 14,908 | 45 | — |

Inside `agent/`: `loop/` 5,674 · `llm/` 3,370 · `folder_graph/` 1,298 ·
`_loom_bridge/` 1,191 · `graphrag_manager/` 1,021 · `builtin_extractor/` 668 ·
`prompt_builder.py` 910 · `page_tool.py` 607 · `tool_discovery.py` 428 ·
`team_router.py` 295 · `bots.py` 280.

### Dead code confirmed by me this session

- **`agent/src/nexus/server/session.py`** (in-memory session store, superseded
  by `session_store/`) — **zero importers** anywhere in `agent/src` or
  `agent/tests`. Pure dead weight.
- **`docs/features.md`** was stale in **two** directions — **now fixed on this
  branch.** Its first 85 lines documented the `features.py` subscription gating
  as *live* (deleted in `b4f6779`), while its last 56 lines are substantive iOS
  chat-UX documentation whose *"Roadmap (planned, not implemented)"* listed
  rich content-part rendering and voice — **both of which ship**
  (`ios/Nexus/Features/PartViews.swift` 723 LOC, `Voice.swift` 503 LOC). It
  over-claimed a dead subsystem and under-claimed the client at once. An
  earlier draft of this plan said "delete it", which would have discarded the
  only written record of the iOS transcript/search/composer behaviour; instead
  the dead section is now a removal banner and the iOS section is kept and
  corrected. `CLAUDE.md` separately instructed contributors to *edit*
  `features.py` — also fixed here.
- `nexus/broker/` is reachable (`app_lifespan.py:646` `_startup_broker_poller`,
  `routes/broker.py`) but inert without `[broker].api_key`, and points at an
  external SaaS (`config_schema.py:463` → `https://nexus-broker.dev`).
- `extension/` (cookie-export + nativeMessaging) is referenced by
  `cli/cookies_cmd.py`, `packaging/bootstrap.py`, `packaging/build.sh`, README
  and CLAUDE.md — deleting it is a 5-file change, not a directory removal.
- `trajectory.py` + `cli/trajectories_cmd.py` + the trajectory route surface
  have **no UI consumer** (`grep` over `ui/src` is empty).
- **The planner-executor split is unreachable.** `agent/planner.py:37`
  (`PlannerAgent`, 172 LOC), `agent/planner_prompt.py` (22) and
  `server/routes/chat_helpers.py:18` (`run_planner_turn`) are complete and
  tested (`tests/test_planner.py`) but have **zero callers** — `chat.py:390`
  imports only `log_trajectory` from that module. `SubTask.model_hint`
  (`planner.py:27`) is declared and never read. Built, tested, never wired.

### Existing model-role slots (measured — the basis for the router)

Nine slots across five config sections, each with bespoke resolution:
`[agent].default_model` (`config_schema.py:91`) and the per-bot override
`projects.model`; `[agent].vision_model` (`:117`); `[agent].compact_model`
(`:150`); `[coordinator].sweep_model` (`:526`); `[tts].ack_model` (`:338`);
`[graphrag].extraction_model_id` / `embedding_model_id` (`:266-267`);
`[graphrag].embeddings.model` (`:211`); `[transcription].model` (`:310`).
Plus `[agent].last_used_model` (`:92`) as state, not a role.

### Session / context machinery as it stands (the thing being uplifted)

This is the strongest part of the codebase and must be **extended, not
replaced**. Verified entry points:

- `agent/loop/compact.py` (840) — `auto_compact` (microcompaction: stub old TOOL
  results to a one-liner + `vault://.tool-cache` ref), `compact_and_summarize`
  (604), `hard_trim` (480, LLM-free guaranteed-fit backstop),
  `is_carried_context` (63).
- `agent/loop/summarize.py` (580) — `summarize_older_turns`,
  `persist_session_summary` (485, **full overwrite** of
  `vault/.session-memory/{sid}.md`), `load_session_summary`,
  `persist_summary_part`.
- `agent/loop/parts_index.py` (328) — FTS5 index over the `.parts/*.jsonl`
  archive: `index_record`, `search`, `fetch`, `backfill`, `remove_session`.
- `agent/loop/retention.py` (183), `relevance.py` (197), `overflow.py` (384,
  sole home of every budget constant), `budget.py` (153).
- `tools/history_recall_tool.py` (401) — `search` / `get` / `recent`. **Scope is
  only `all | session`** (`:225`) and the per-session dedupe cap is
  `max(2, limit // 2)` (`:239`) — with the default `limit=8` that is 4 hits per
  session, which actively fights a single-thread model.
- `tools/memory_tool.py` (108) — delegates to loom's `MemoryStore`;
  `memory_write` **overwrites**, with no append/merge/patch.

**There are already six disconnected memory surfaces.** This fragmentation — not
a lack of machinery — is why "the agent can review old memories" doesn't work
today:

| # | Surface | Written by | Readable by the agent? |
|---|---|---|---|
| 1 | `vault/.session-memory/{sid}.md` | `persist_session_summary` (**full overwrite**, `summarize.py:485`) | only re-injected automatically; hidden dotfile the user can never see or correct |
| 2 | `vault/.session-memory/.parts/*.jsonl` + `parts_fts` | compaction | yes, via `history_recall` — but scope is `all\|session` only |
| 3 | `messages_fts` (live history) | every turn | yes, via `history_recall` |
| 4 | `vault/memory/*.md` | `memory_write` (**overwrite, no append/patch**) | yes, `memory_read` + `vault_search` |
| 5 | GraphRAG triple store | vault indexing | yes, `vault_semantic_search` |
| 6 | **Pinned messages** (`messages.pinned`) | the **user**, in the UI | **no.** `retention.py:137-142` protects pins from compaction, but `list_pinned_across_sessions` (`store.py:760`) has no consumer outside `routes/sessions.py` and no tool exposes it. A user-curated "this matters" set that the agent cannot read. |

Session creation chokepoints (for the single-thread change) — **four**, not
three as the earlier plan said:

| Site | Call |
|---|---|
| `server/routes/chat.py:333` | `store.get_or_create(req.session_id, …, project_id=…)` |
| `server/routes/chat_stream.py:107` | same |
| `tools/context_tool.py:242` | `create_child(hidden=False)` (`fork_session`) |
| `telegram/router.py:428` | `store.get_or_create(...)` (`/new`) |

`projects` has `persona`, `handle`, `model` added by `_ensure_bot_columns`
(`session_store/schema.py:296-300`) — **no `main_session_id` column exists yet**.
`sessions` has `archived`, `origin`, `team` (`schema.py:261-279`).

Teams are sessions carrying a `team` JSON column, routed by an embedding-based
`agent/team_router.py::route_team_message` (cosine similarity against persona
text) plus `bots.py::team_followup_messages`. Since Teams are being kept, the
clean reconciliation is **one thread per bot *and* one thread per team** — a
team thread is its own visible entity, not one of a bot's chats.

### Loom's actual usage surface (measured)

Every `from loom…` import site across `agent/src/nexus` resolves to just these
modules: `types`, `heartbeat` (+`heartbeat.cron`), `home`, `permissions`,
`context`, `errors`, `overflow`, `hitl`, `loop` (+`loop.compaction`),
`llm.base`, `search`, `acp`, `mcp` (client/config/handler/manager), `store`
(session, memory, graphrag, embeddings, cookies), `tools` (base, registry,
terminal, subagent, search, scrape, profile).

**Never imported:** `loom/auth`, `loom/config`, `loom/runtime`, `loom/security`,
`loom/server` (+`server/routes`), `loom/skills`, `loom/store/graph`,
`loom/tools/ssh_session`, and loom's own `llm` providers (only `llm.base`).
That is roughly half of loom. Absorption is therefore a bounded job.

Dependency wiring: `agent/pyproject.toml:32` requests
`loom-framework[anthropic,acp,mcp,tui,graphrag,search,scrape]`; `:89` pins it to
the GitHub `main` branch. Loom's extras are all thin
(`loom/pyproject.toml:38-50`).

### Loom assessed (verified)

20,172 LOC src / 10,630 LOC tests / 157 modules, in a **single squashed commit**
(`458b7be`) — there is no history to reason about. Version is already
inconsistent (`pyproject.toml:7` says `0.4.0b2`, `src/loom/__init__.py:167` says
`0.4.0b1`). Loom is ~17% the size of its one consumer.

**Breakdown for Nexus's purposes:**

| Band | LOC | Modules |
|---|---|---|
| **Load-bearing** (absorb) | ~11,000 | `types` (237, the lingua franca), `loop` (1,313) + `loop/compaction` (116), `errors` (1,079 — a genuinely good 7-stage classifier that `nexus/error_classifier.py` is an explicit shim over), `heartbeat` (1,240), `hitl/broker`, `mcp` client (726), `store/graphrag` (1,340), `store/graph` (1,088), `store/memory` (1,312), `store/session`, `store/embeddings`, `store/cookies`, `search` (691), `scrape` (682), 5 of 15 `tools`, `permissions`, `home`, `context`, `llm/base` |
| **Duplicated** (drop loom's copy) | ~2,300 | `llm/{anthropic,openai_compat,registry,_convert,redact}` + `media.py` (~1,000 — **zero** support for thinking, reasoning_content or prompt caching, all of which Nexus's providers have), all of `skills/` (647), `tools/{http,memory,vault,hitl,delegate}`, `store/vault` impl, `hitl/tool`, `retry`, `prompt` (173, runs only to emit an empty string) |
| **Dead weight** (delete) | ~5,600 (28%) | `auth/` (**716 LOC with 1,400 LOC of tests and zero consumers** — and it is the README's flagship claim), `config/` (0 referrers anywhere), `server/` + `server/routes/` (demo-grade: `server/routes/chat.py:103` persists only concatenated content deltas and never persists tool messages), `runtime/` (215, vestigial), `http.py` (complete orphan), `security/`, `store/{secrets,keychain}`, `tools/{ssh,ssh_session,backup,download}` (`ssh_session` = 619 LOC + 331 LOC of tests + zero consumers), `mcp/server_bridge` |

**Loom documents a model router it never built.** `ARCHITECTURE.md:237-250`
§8 "Model Routing (`loom.routing`)" and `docs/API.md:830-846` give full
signatures for `classify_message`, `choose_model` and `ModelStrengths`. There is
no `src/loom/routing*`. This is independent confirmation that role-based model
routing is the missing piece both codebases reached for — see WS3.

**Real defects found in loom, several of which bite Nexus today:**

1. **Cross-session reasoning-content leakage (confirmed by me, highest
   severity).** `lt.ChatMessage` has no reasoning field, so Nexus smuggles it on
   a private attribute (`agent.py:526,556,818,930`; `compactor.py:85`) and the
   adapter keeps a positional fallback list (`adapter.py:62`,
   `_restore_reasoning` `:105-129`). `_reasoning_content_list.append(...)` at
   `adapter.py:371` is **never cleared**, and the adapter is a process-global
   singleton on `app.state.agent` — so the list accumulates reasoning text from
   *every session and every turn* the daemon has served, while `_asst_idx`
   (`:114`) restarts at 0 for each request. The attribute path (`:116-120`) is
   preferred and masks this for in-memory turns, but **assistant messages
   rehydrated from SQLite on session resume carry no private attribute**, so
   they take the positional branch (`:121-124`) and receive another session's
   reasoning text — which is then sent upstream. Correctness *and* privacy bug.
   Single-thread + long-lived threads make resume the normal path, so this gets
   worse, not better.
2. **Loom's streaming retry is dead code.** `_executor.py:401-405` wraps an
   async-generator *factory* in `with_retry`; calling an async-gen function
   returns the generator without executing it, so no stream exception can ever
   surface inside the retry. Nexus reimplements it (`agent/loop/retry.py`, 3
   paths).
3. **Nexus's per-turn tool filtering never takes effect.** `agent.py:311`
   monkeypatches `loom.Agent._build_tools`, but that method
   (`_loop.py:95`) is **called nowhere in loom** — `TurnExecutor.prepare` uses
   `self._deps.tools.specs()` directly (`_executor.py:239`). Harmless today only
   because `chat_stream.py:235` always passes `None`.
4. **The multimodal tool-result channel is fully built and entirely unused**
   (verified by me). `ToolResult.content_parts` exists
   (`loom/tools/base.py:22`) and `build_tool_message` puts those parts into the
   `ChatMessage` history (`_executor.py:434-437`) — so a tool *can already*
   hand an image to the model. But `ToolExecResultEvent` carries only
   `text`/`is_error` (`loom/types.py:145-152`), so the SSE consumer never
   learns parts exist; and **no Nexus tool sets `content_parts` anywhere** (grep
   over `agent/src/nexus` returns only unrelated local variables). Consequence:
   `browser screenshot`, `page screenshot`, `ocr_image` and vault image reads
   all hand the model a *path or a caption* instead of the pixels. Fixing this
   is one field per tool plus one event field — not the rework the earlier plan
   implied — and it is the difference between a computer-use loop that sees and
   one that reads filenames.
5. **`McpServerBridge` is broken at the first call**: `server_bridge.py:64`
   calls `list_handlers()`, which returns `list[str]`
   (`tools/registry.py:47-48`), then `:67` does `handler.tool` on a `str`.
   Confirms CLAUDE.md's "incompatible with every released `mcp` version".
6. **`loom.context.CURRENT_USER_ID` does not exist** (`context.py:32` exports
   only `CURRENT_SESSION_ID`, `SUBAGENT_DEPTH`), so Nexus's
   `try/except` fallback (`nexus/agent/context.py:30-35`) **always** takes the
   except branch.
7. `loom/retry.py:46-47` uses a process-global counter `% 3` as the backoff
   *exponent*, so delays depend on unrelated concurrent calls.
8. `VideoPart` from loom silently becomes a `document` (`message.py:58-60`);
   Nexus has no video kind. `ToolCall.arguments` JSON-decode failures silently
   substitute `{}` (`message.py:99-100`).
9. `log.warning` on the hot path (`adapter.py:141,188,244,379`) — every chat
   call and the first three stream events of every stream.

**The coupling is not an API.** `nexus/server/session_store/` executes raw SQL
against loom's **private** `self._loom._db` ~40 times across `store.py`,
`query.py`, `schema.py`, `pubsub.py:311`, `sessions.py:450,552`,
`chat_slash.py:328`, `cli/sessions_cmd.py:169-192`, with `# type: ignore`
scattered through `query.py`. Nexus also reaches into `broker._register`,
`broker._pending`, `broker._requests` (`pubsub.py:789,805-806`) and
`Agent._pending_question` (`agent.py:558,836,1590,1594`), and reassigns
`registry.dispatch` **twice** (`_loom_bridge/registry.py:603,661`) because
`ToolRegistry` has no middleware hook. Nine distinct private-attribute or
monkeypatch accesses, two of which target code loom never executes.

**Loom's skills system is 100% dead for Nexus**, decisively: `_builder.py:351-356`
constructs `LoomAgent(...)` **without** `skill_registry`, so loom's
`activate_skill` branch (`_executor.py:413`) and `load_skills_section`
(`_executor.py:101-104`) can never fire. Nexus redirects skill-named tool calls
to its own `skill_view` via a dispatch wrapper (`registry.py:589-603`).

**Quality signals**: type hints are excellent (851/881 defs annotated, 97%);
module docstrings are unusually good and explain *why* (e.g.
`overflow.py:1-18`, `heartbeat/scheduler.py:1-20`); **zero** TODO/FIXME/HACK in
157 modules. But the tests are inverted against value — `auth/` and
`ssh_session/` (both zero-consumer) carry ~1,700 LOC of tests while
`tests/test_loop.py` is 118 LOC of constructor assertions that **never run a
turn**; the real loop coverage is `test_loop_enhancements.py`, whose own
docstring says its purpose is "the extension points that let Nexus … fully drive
the loop without forking". **No test catches defects 2 or 3 above.** And the
compaction contract — the most load-bearing seam — is documented nowhere (0 hits
for "compaction" in `ARCHITECTURE.md`, `README.md` and `docs/API.md`).

**Conclusion supporting the absorb decision:** loom is not a framework Nexus
uses; it is a 20k-LOC fork point that Nexus has already half-replaced, reaches
into privately in nine places, and whose documentation describes a different
program than the code. Absorbing the ~11k load-bearing LOC, deleting the ~5.6k
dead and ~2.3k duplicated, and promoting the nine private accesses to real
internal APIs removes the entire class of defect above.

---

## Skills and the skill factory (verified)

50 bundled skills: **7,278 lines of prose, 1,502 lines of script — only 4 of 50
ship executable scripts.** The catalog in the prompt costs **~1.8K tokens**, not
the 3.4K the stale comment at `prompt_builder.py:617-618` claims (that figure
predates the `_SKILL_BLURB_CHARS = 160` cap at `:619`).

**The factory is alive, contradicting the earlier plan.** `handover` listed the
"skill wizard (927-LOC UI)" as dead. It is fully wired end to end:
`routes/skill_wizard.py` (392, mounted `app.py:695`) + `skills/discovery.py`
(574) + `ui/.../SkillWizard.tsx` (927, mounted
`ui/src/components/UnifiedGraph/modes/agent.tsx:122`) +
`hooks/useBackgroundSkillBuilds.ts` (170, used `App.tsx:50,137`) +
`skills/skill-builder/SKILL.md`. Provenance round-trips properly
(`derived_from` → `manager.py:76-83` → `SkillDrawer.tsx:149-155`). The
`feat/skill-wizard` branch is already an ancestor of HEAD — the remote ref is
just stale. **Do not delete it.**

### Defects in the skills system

1. **SECURITY: the guard can be bypassed by writing a script.**
   `skills/guard.py:92` accepts a `scripts` list, but `manager._write_file`
   (`:146-163`) **never calls `scan()`**. Guard runs only on create/edit/patch
   of `SKILL.md` (`manager.py:64-70,99-105,122-128`). An agent blocked from
   putting `curl $API_KEY …` in `SKILL.md` writes the identical line to
   `scripts/exfil.sh` unimpeded. This defeats the stated purpose of the trust
   model.
2. **The `caution` verdict is computed and never acted on** in the agent path
   (`guard.py:84-89,107-112`) — only the CLI confirms on it.
   `credential-exfil-ssh` also matches the bare substring `.ssh` in **prose**
   (`guard.py:54`), so any skill that mentions `~/.ssh` in a gotcha is
   hard-blocked. Both directions are wrong.
3. **Two contradictory skill contracts.** `SKILL_FORMAT.md:16-27,37-50` mandates
   `## Procedure` / `## Constraints` and six metadata fields; the
   `skill_manage` tool description — *what the model actually reads when
   authoring* — mandates `## When to use` / `## Steps` / `## Gotchas` and a
   different frontmatter set (`agent/loop/helpers.py:44-57`). `requires_keys` is
   documented only in `helpers.py:59-64` and **absent from `SKILL_FORMAT.md`**
   despite 7 bundled skills using it. The `_ALLOWED_SUBDIRS` allowlist
   (`manager.py:19`) is documented nowhere.
4. **`ensure_venv` is documented, dispatchable, and unreachable.**
   `SKILL_FORMAT.md:119-123` presents it as *the* venv re-sync path and
   `manager.py:44` dispatches it, but the tool's `action` enum
   (`helpers.py:82`) omits it. Same for `trust` and `derived_from`: read at
   `manager.py:76-77` and mandated by `skill-builder/SKILL.md:71-74`, but
   undeclared in `properties` (`helpers.py:79-97`). Strict-enum providers reject
   all three. And `skill-builder/SKILL.md:56` instructs the agent to call
   `skill_manage action="view"` — **an action that never existed**.
5. **A fixed bundled `SKILL.md` can never reach an existing install.**
   `registry._sync_builtins` (`:95-145`) deliberately re-syncs **only**
   `requirements.txt`; `SKILL.md` and `scripts/` are never overwritten
   (`:100-102`). The documented workaround is hand-editing the `seeded` array
   (`SKILL_FORMAT.md:79-84`). Every skill-content fix we ship in this program is
   invisible to the owner's machine unless this changes.
6. **Every agent-authored skill busts the system-prompt cache for all
   sessions** — `skill_manage` mutations call `registry.reload()`
   (`manager.py:85,107,130,143`) and the catalog lives in the *stable* cache
   zone (`prompt_builder.py:656-661,681-705`).
7. **Nine skills carry only `name` + `description`, and six ship a committed
   `.meta.json` with `"trust": "agent"` + `authored_at`** (`chrome-devtools`,
   `hyperframes`, `linkedin-article-drafter`, `linkedin-news-extractor`,
   `material-takeoff`, `video-editor`) — runtime agent-authored skills copied
   back into the repo verbatim, sidecar and all. Harmless at runtime
   (`registry.py:82-86` restamps `builtin`) but a hygiene leak.
8. **`heygen-skills` is a vendored foreign repo, not a Nexus skill.** It
   declares `allowed-tools: … mcp__heygen__*` (`SKILL.md:29`) — a Claude-Code
   frontmatter field Nexus's loader ignores — and ships `CHANGELOG.md`,
   `CONTRIBUTING.md`, `INSTALL.md`, its own `CLAUDE.md`,
   `release-please-config.json`, plus **three nested `SKILL.md` files the
   registry can never load** (`registry.py:166-168` scans one level only),
   including one for a different host platform (`platforms/nanoclaw/heygen/`).
   3,394 LOC of satellite files seeded into `~/.nexus/skills/` and never read.
9. **4 of 9 binary-dependent skills violate the mandatory pre-flight guard**
   (`SKILL_FORMAT.md:86-92`). Worst: `hyperframes` (633 LOC, the largest skill)
   and `video-editor` — both Node/npm skills with **no `requirements.txt`, no
   `package.json`, and zero `command -v` guards**, so they fail opaquely
   mid-procedure on a host without Node.
10. **Eager multi-GB venvs at seed time** (`registry.py:88` → `_seed_venv`):
    `image-generator` pulls torch+diffusers (and is Apple-Silicon-only by its
    own description), `voice-isolate` pulls demucs, `video-editor` and
    `video-caption-writer` pull faster-whisper, `material-takeoff` pulls
    ifcopenshell. And `chrome-devtools/requirements.txt` is **vestigial** — its
    only `websockets` consumer is a legacy `vault://scripts/cdp_helper.py` that
    **is not in this repo** (`chrome-devtools/SKILL.md:63-72` documents a
    9-method API for a missing file), costing a needless venv *and* a false
    `[venv]` tag in every system prompt.
11. **Paid-API dead ends**: EnsembleData has no free tier, hard-blocking
    `instagram-scraper` + `instagram-competitive-analysis` (290 LOC);
    HeyGen is credit-metered and gates `heygen-skills` + `hyperframes` — **the
    single largest token investment in the directory**. `skill_view` *blocks* on
    a masked HITL prompt when a `requires_keys` entry is missing
    (`tools/state_tool.py:93-97`), so a keyless skill stalls the turn.
12. **`linkedin-news-extractor` is dead**: oldest `authored_at` (2026-04-21), a
    description with no trigger phrase, and it reads a hand-exported
    `~/Downloads/www.linkedin.com_cookies.txt` (`SKILL.md:27,34,40,68`) while
    Nexus has a working pipeline writing `~/.nexus/cookies/<domain>.cookies.txt`
    (`routes/cookies.py:18,42`) that `web-scrape/SKILL.md:410-414` consumes
    correctly.
13. **Redundancy**: the two coordinators (`iterative-carousel-coordinator`,
    `iterative-editorial-coordinator`) are near-clones — identical phase
    machinery across 456 combined lines, 0.39 text similarity; one parameterized
    coordinator halves it. `parallel-research` (58) is **subsumed** by
    `deep-research` (350), whose description states `parallel-research`'s entire
    reason to exist verbatim. `social-media-caption` (70) and
    `video-caption-writer` (89) independently own "write a social caption" at
    0.096 similarity. Three orphans with zero cross-references:
    `linkedin-article-drafter`, `linkedin-news-extractor`, the Instagram pair.
14. **The discovery corpus is one repo.** `skills/external_sources.json` has
    exactly one entry (`anthropics/skills`) feeding 574 LOC of multi-source
    machinery.

**What is genuinely well-engineered and must be preserved:** the carousel and
editorial clusters are two coherent, non-overlapping DAGs that correctly enforce
a single entry point by putting *"Called by … — do not call directly"* in the
**description** — exactly where the routing signal belongs. And
`_loom_bridge/registry.py:579-600` auto-redirects a tool call made against a
skill *name* into `skill_view(name)`, a nice belt-and-braces for the prompt's
"never call a skill name as a tool".

## Browser surfaces (verified)

### `chrome/` — the side panel: 5,931 LOC, no build step, **no dead files**

`panel.js` 2,368 · `panel.css` 1,349 · `service-worker.js` 1,036 ·
`probes.js` 519 · `bots-ui.js` 358 (ES-imported at `panel.js:1`, *not* dead) ·
`tokens.css` 187 · `panel.html` 53 · `manifest.json` 50 (v0.17.13) ·
`port-capture.js` 11. All 7 manifest permissions are used.

It is far more complete than its reputation: full HITL for all four kinds
including **masked secret fields** (`panel.js:1411-1416`), queue chips, turn
re-attach with chained-turn following (`:1962-2011`), a real port of the 4-theme
token system, markdown through a DOM-allowlist sanitizer (`sanitizeMd`, `:361`),
vault/kanban/datatable previews, `@`-mention picker, per-site auto-allow with
`fill_login` permanently manual (`:1183-1190`).

**Missing versus the web chat** (measured by grep, all zero hits): file
attachments/uploads, voice/dictation, mermaid, charts, the schema-driven
`FormRenderer`, edit/regenerate/fork message actions, and the `browser_event`
live view. The last is *intentional* — the managed browser is policy-blocked on
panel turns. The first two are the real UX gaps.

### `extension/` — frozen, not orphaned

491 LOC, `"Nexus Cookie Export"` v1.0.0, MV3 with `nativeMessaging` and a pinned
extension `key`. **Exactly one commit ever touched it** — `f741a5a`
(2026-05-11, a *dreaming* commit) — versus `chrome/` at v0.17.13 with recent
work. Zero tests. `cli/cookies_cmd.py:23` hardcodes
`~/Library/Application Support/.../NativeMessagingHosts`, so the installer is
**macOS-only and broken on Linux/Windows**.

But it has **five referrers and one real downstream consumer**:
`cli/cookies_cmd.py`, `packaging/bootstrap.py:451-493`, `packaging/build.sh`,
`ui/.../settings/CookiesSection.tsx`, README/CLAUDE.md — and
`skills/web-scrape/SKILL.md:410-414` reads the cookie files it produces. Cutting
it means replacing the cookie-acquisition path, not just deleting a directory.

### `browser/` — 3,168 LOC: `manager.py` 1,758 · `probes.py` 574 · `tool.py` 483 · `flows.py` 132 · `site_notes.py` 128 · `extract.py` 64

**Probe byte-identity confirmed empirically** (not just by the assertion):
`PROBES_JS == chrome/probes.js`, 18,055 bytes, exact. The drift test is
`tests/test_probes.py:17-22` and it goes further than identity — it shells out
to Node to actually execute the probes and verify dispatch, snake/camel
aliasing, and dialog-first ordering. **One fragility: `ext.read_text()` is
called with no `encoding=`**, so it inherits the platform default (cp1252 here)
and is newline-sensitive under a CRLF checkout — weaker than it looks.

**The two surfaces' parameter vocabularies diverge for identical operations** —
a genuine trap for a model that switches surfaces:

| Operation | `browser` (CDP) | `page` (real tab) |
|---|---|---|
| insert text | `text` | **`value`** |
| run JS | `expression` | **`code`** |
| scroll | `delta_y` | **`dy`** |
| click by label | n/a | **`text`** |

Note `text` means *the string to type* on one surface and *the label to search
for* on the other. Action counts: `browser` 25, `page` 17 advertised — 9
CDP-only (`dom_text`, `tap`, `key`, `wait_for`, `info`, `ax_tree`,
`element_screenshot`, `list_tabs`, `switch_tab`), 2 page-only (`transcript`,
`fill_login`).

**The five claimed gaps, adjudicated:**

| Claim | Verdict |
|---|---|
| (a) `screenshot` returns a path | **Confirmed.** `manager.py:796-806` base64-decodes CDP's bytes straight to disk and returns `str(path)`. The spec concedes it as a "v1 limitation" (`browser-computer-use-spec.md:290-293`) and prescribes the exact fix. |
| (b) `main` pinned to 9223 without probing | **Confirmed with nuance.** `manager.py:1403-1412` — project keys go through `_alloc_port` (which reserves registry ports and probes); `main` takes `self.base_port` unconditionally and skips the pre-launch registry persist. But the port *is* probed at connect (`ensure()` `:242-282`), and adoption-by-collision is **deliberate and tested** (`tests/test_browser_tool.py:267-281`). The unhandled case is a squatter that is *not* a Nexus Chrome. |
| (c) NBIE telemetry dies with the process | **Confirmed**, and the spec says it is intended (`:148-155`, "a live dashboard, not an audit log"). `deque(maxlen=2000)` at `manager.py:1333-1338`. Additional flaw: panel-surface telemetry is **silently dropped** when the CDP manager was never constructed — `page_tool.py:257-269` swallows it in a bare `except`. |
| (d) Flows are surface-locked | **Confirmed symmetrically** (`tool.py:396-402`, `page_tool.py:355-359`) — and the lock is *correct* given the vocabulary divergence above. But they share **one flat namespace** (`flows.py:94`, `<name>.json`, no surface segment), so a flow saved as `"login"` on one surface **silently overwrites** the other's. That is the real bug, and neither tool description mentions the restriction. |
| (e) `network`/`console` actions missing | **Capability gap is real** (zero `Network.`/`Log.`/`consoleAPI` references in the subsystem). **But the premise was wrong**: `skills/chrome-devtools/SKILL.md` does *not* advertise them — grep returns no matches and its action list mirrors the real tool exactly. The earlier plan conflated it with Claude Code's own `chrome-cdp` skill. |

**New bug found: `tap` and `key` are advertised to the model but impossible to
call.** Both are in `ACTIONS` (`manager.py:1140,1142`) and therefore in the
tool's `action` enum via `_ALL_ACTIONS` (`tool.py:32,93`), but `tool.py` declares
**no** `x_norm`/`y_norm`/`key` properties (`:90-183`) and never mentions either
action in its 60-line description. The handlers hard-require those params
(`manager.py:742-744,773-778`), so any model that picks them always fails. They
exist for `POST /browser/action` (iOS remote control, `CONTROL_ACTIONS`
`:1278-1280`). The spec declares them correctly (`:98-99`); the schema didn't
follow. Fix: declare the params or drop them from the LLM enum.

**`browser-computer-use-spec.md` is mostly a description of working code** — I
can map ~30 of its claims to live implementations — but it is **branded for a
different product**: "Qorvi" and `~/.qorvi/*` paths throughout (`:3,31,228,247`).
Its §6 UI section is obsolete (prescribes client-side `px/imgWidth*1440`
scaling against a pinned 1440×900 window; the implementation moved to
normalized 0..1 `tap` with server-side scaling through the true CSS viewport
precisely because that assumption broke), it never mentions
`[browser].remote_control`, it omits the entire `page`-tool surface and
`extension_policy` gate, and its "~350 LOC of host code" claim is off by ~9×.

## The blocker that gates both headline goals

**`GET /sessions/{session_id}` returns the entire transcript with no
pagination.** `routes/sessions.py:172-178` takes only `session_id` and
`include_tools` — no `limit`, `offset`, or cursor — then `store.get()` loads the
full history and the handler iterates **every** message (`:200-201`).

This is tolerable today only because the product encourages many short chats.
It is the direct obstacle to both things being asked for:

- **One endless thread per bot** makes every chat-open a full-history fetch that
  grows without bound for the life of the bot.
- **A native iOS client** cannot stream a months-long thread over a phone
  connection on view load.

So cursor pagination on message history is not a nice-to-have in a later
milestone — it is a **precondition** for the single-thread model, and it must
land in the same workstream. Note `/sessions/{id}/usage` is already memoized on
the row's `updated_at`, so the pattern for cheap session metadata exists; the
transcript is the gap.

## Web UI and UX debt (verified)

`ui/src` = 369 TS/TSX files (70,590 LOC) + 82 CSS files (26,918 LOC).
Biggest: `WorkflowFlow/` **10,147** (3,049 of it one stylesheet) ·
`settings/` 5,874 · `DataDashboardView/` 4,623 · `UnifiedGraph/` 3,744 ·
`DataTableView/` 2,873 · `Sidebar/` 2,670 · `CalendarView/` 2,607. Plus a flat
130-file bag of 22,478 LOC in `components/` root, mixed with 35 directories —
three views keep their CSS in the root while their TSX lives in a directory.

**The token system is genuinely good; almost nothing uses it properly.**
`tokens.css` is 458 LOC, 255 custom properties, **zero hex literals** (pure
`hsl()`), 4 themes × dark/light interpolated through a single
`@property --brightness` with `color-mix()`. But:

- **672 hardcoded color values** (420 hex + 252 numeric `rgb()/hsl()`) live in
  **44 of the 81** component stylesheets, against 4,344 `var(--…)` usages.
  Those 44 files **do not respond to the theme or brightness switch at all**.
  Worst: `ImportModal/styles.css` (61 hex), `ActivityTimeline.css` (40),
  `WorkflowFlow.css` (33), `CalendarView.css` (27), `CsvEditorView.css` (25),
  `KanbanBoard.css` (22).
- `tokens.css:33-78` exists **only** to alias renamed legacy token names,
  because without the aliases they resolved to `initial` (transparent) — the
  file itself names this as the source of the "dark-on-dark / black-on-black"
  reports. A papered-over regression class.

**There is no component library.** The only primitives are
`components/Modal.tsx` (165 LOC — and it is *not* a generic dialog, it is a
discriminated union of exactly `kind: "prompt" | "confirm"`) and
`toast/ToastProvider.tsx`. **No `Button`, `Card`, `EmptyState`, `Drawer` or
`Dialog` exists anywhere.** Measured consequences: **32** CSS files declare
their own `position: fixed` layer; **~20** hand-rolled overlay/backdrop class
families each with its own z-index and escape handling; **169** distinct
`*btn*` class families; **59** distinct empty-state class families, while the
one canonical `.view-empty` from `views.css` is used by **3** panes. This —
not the feature set — is why the UI reads as incoherent.

**`App.tsx` is a 1,060-LOC de-facto global store**: 23 `useState`, 8
`useEffect`, 37 `useMemo`/`useCallback`, 18 custom hooks. It holds ten lifted
per-view selection states, each seeded from `route.path` in a `useState`
initializer *and* re-synced in a 20-line `useEffect` with a `lastRoutePathRef`
guard (`:161-181`) — route→state duplication maintained by hand across 5
branches. Worse, it reaches **into** `useChatSession`'s private
`Map<string, ChatState>` with raw `new Map(prev)` spreads in **12 separate
places**, so `App.tsx` mutates another hook's store directly instead of going
through an API. And `handleFeedbackChange` / `handlePinChange` (`:683-727`)
re-derive the visible-message filter inline and index **by visual position**,
duplicating logic `ChatView` also applies — an index/identity coupling that
breaks the moment either filter changes. Every main view is permanently mounted
and toggled with `display: none`.

**No lint, no test.** `ui/package.json` has only `dev`/`build`/`preview`. No
eslint, prettier, stylelint or biome config. `vitest@^4.1.7` is in
`devDependencies`, **one** test file exists (497 LOC), and there is **no script
to run it**. Against 196 Python test files plus ruff.

**Dead UI code: ≈3,886 LOC** — double the ~1,940 the handover claimed. Each
verified by searching all of `ui/src` for the identifier, excluding the module's
own directory:

| Item | LOC |
|---|---|
| `components/CoordinatorBubble/` | 1,413 |
| `components/FlowStepper/` | 495 |
| `components/InsightsView.css` | 401 |
| `components/DatabaseListPanel/` | 383 |
| `components/WorkflowViz.tsx` + `.css` | 374 |
| `components/LiveActivityStrip.tsx` + `.css` | 293 |
| `components/SkillChipRow.tsx` + `.css` | 200 |
| `hooks/useCoordinatorBubbleStatus.ts` | 126 |
| `components/ContextBar.tsx` + `.css` | 101 |
| `components/AgentGraphView.css` | 100 |

Plus **83 of 268** live class selectors in `WorkflowFlow.css` (~31%) have no
consumer — the `wf-debug-*` and `wf-add-menu-*` families because their only
importers (`DebugPanel.tsx`, `AddNode.tsx`) are themselves dead, and the
`wf-inspector-tab*` / `wf-rh-*` families because they are removed features.

**Two live UI bugs found:**

1. **The ER-diagram view renders unstyled.**
   `components/DatabaseSchemaView/DatabaseSchemaView.css` is **never imported**,
   yet `index.tsx:82-108` renders `className="db-schema-view"` and friends. The
   component is live (`views/AppsPane.tsx:16,61`).
2. **Kanban is unreachable on mobile.** `MobileTabBar.tsx:17-23` exposes only
   bots/apps/vault/calendar/flows, omitting a main-nav view.

**The no-native-dialogs rule is actually being followed.** The only
`window.alert/confirm/prompt` call in `ui/src` is at
`WorkflowFlow/DebugPanel.tsx:44` — and `DebugPanel.tsx` is itself unreachable,
so there are **zero reachable** violations. It is a fossil, not a bug.

**The skill wizard is reachable but effectively hidden** — four hops:
`App.tsx:952` → `AdvancedPane` → `UnifiedGraphView` → `UnifiedGraph/modes/
agent.tsx:122`, i.e. a "+" button inside the *agent mode* of a graph that lives
on `#/advanced/graph`, which is not in the main nav. 1,679 LOC behind a door
nobody opens.

## The API as a native-client contract (verified)

**52 route modules, 17,843 LOC, 370 route decorators.** Vault alone is ~100
endpoints; `workflows.py` 34; `graph.py` 32.

**It is not yet a contract — it is a Python surface.**

- **11 of 370 endpoints declare a `response_model`**, and all 11 are in
  `chat.py`. `server/schemas.py` is **131 LOC / 13 classes** for a ~370-endpoint
  API. Request bodies are frequently untyped `dict` (`graph.py:325,403`).
- **No OpenAPI**: `app.py:562-564` sets `docs_url=None, redoc_url=None,
  openapi_url=None`. With 11/370 typed responses the generated schema would be
  near-useless anyway. The only machine-readable description of ~350 endpoints
  is the Python source — which is why `ios/Nexus/Core/Models.swift` is 707 LOC
  of hand-written `CodingKeys` mirrors and `Lenient.swift` exists purely to
  swallow shape drift.
- **No versioning.** Zero `prefix=` on 47 `include_router` calls; no `/v1`, no
  header negotiation, no deprecation path. A rename breaks every pinned client
  build at once.
- **No cursor pagination anywhere.** 23 endpoints take `limit`, only 7 take
  `offset`. The one total-count header (`X-Total-Count` on `GET /sessions`)
  counts only *ungrouped* sessions, so it does not describe the response it
  accompanies.
- **`GET /sessions` ignores `limit` for project sessions** — it hardcodes
  `store.list(9999, 0, …, has_project=True)` and merges that with the paginated
  ungrouped page (`sessions.py:122-124`). iOS asks for 100 and gets however many
  thousand exist.
- Other unbounded payloads: `GET /vault/tree` (whole vault, flat, no
  depth/prefix), `GET /vault/folders` (recursive walk), `GET /graph`,
  `GET /skills/export/archive` (builds the entire ZIP in a `BytesIO` with a
  `Content-Length`, no streaming), `POST /skills/import/archive`
  (`await upload.read()`, **no size cap**), `POST /vault/upload`
  (`await upload.read()`, no route-level cap — the real 1 MiB/32 MiB limits are
  enforced downstream *after* full buffering).

**The SSE surface has two unreconciled vocabularies**, which is the single
biggest hazard for a second client:

- The **turn stream** (`POST /chat/stream`, `GET /chat/{sid}/turn/stream`, and
  the HITL resume route) emits 15 names via `routes/_streaming.py:27-160`:
  `delta`, `thinking`, `tool`, `limit_reached`, `reconnecting`,
  `paused_for_cooldown`, `done`, `error`, `user_enqueued`, `user_injected`,
  `queue_removed`, `turn_settled`, `turn_bot`, `team_cascade_capped`, plus
  `queued` on the one-frame enqueue ack.
- The **session bus** (`GET /chat/{sid}/events`) carries a *different, larger*
  set of 25 `kind`s, enumerated only in `ui/src/api/chat.ts:455-479`, of which
  the web client subscribes 19.
- Nothing documents or reconciles the two. `turn_started` exists **only** on the
  bus. The `tool` event **collapses `tool_exec_start` and `tool_exec_result`
  onto one name**, so a client must infer the phase from which fields happen to
  be present. `reconnecting` carries four fields the web client reads
  (`notice`, `failed_model`, `fallback_model`) that are not in the server's
  declared payload.
- **No SSE `id:` field is emitted anywhere** (`_streaming.py:203-205`), so there
  is no `Last-Event-ID` and no resume cursor. `GET /chat/{sid}/turn/stream`
  replays the turn **from the beginning** and the client must dedupe. On a
  mobile radio, a 5-second dropout is the common case, not the edge case.
- `GET /chat/{sid}/turn/active` is keyed purely on an **in-process** registry,
  so after a restart it reports `running: false` indistinguishably from
  "finished".
- `GET /chat/{sid}/pending` returns only `requests[0]` and reaches into
  `ask_user_handler._form_extras`, a private attribute.

**Auth is one global static bearer token.** `LoopbackOrTokenMiddleware`
(`app.py:149-277`): loopback with no proxy headers passes unconditionally;
loopback traffic carrying proxy headers (`x-forwarded-*` / `cf-*`) is 401,
always (tripwire against a hand-typed `tailscale funnel` pointed at the
loopback port); otherwise a static token from `NEXUS_ACCESS_TOKEN` or
`~/.nexus/client_token`, compared with `hmac.compare_digest`, with a legacy
`?token=` query fallback. `pairing.rotate_token()`
**revokes every paired device at once** — there is no device identity, no
selective revocation, no expiry, no refresh, no scopes. A paired phone holds
full admin rights over the vault, credentials, site logins, terminal kill,
provider keys and config, and `CLAUDE.md` confirms there is no per-feature route
gating.

## iOS coverage and gaps (verified)

6,420 LOC / 20 Swift files. `Core/` 1,908 (`Models.swift` 707,
`NexusClient.swift` 471, `ServerStore.swift` 116, `SSE.swift` 108) ·
`Features/` 4,299 (`ChatView.swift` 1,514, `PartViews.swift` 723,
`Voice.swift` 503, `BrowserView.swift` 387). Four tabs: Bots, Browser, Vault,
Settings.

**Three defects, one of them severe:**

1. **A parked form prompt answered on iOS bricks the session.** There are
   **zero** occurrences of `409`, `parked` or `conflict` anywhere in `ios/`.
   `ChatView.respond` (`:1121-1127`) clears `pendingRequest` **before** the call
   and discards the result with `try?`. So: the user answers → the prompt
   disappears → `POST /respond` returns 409 telling the client to retry at
   `/chat/{sid}/hitl/{rid}/answer` → iOS throws it away → the turn stays parked
   forever → and `chat_stream.py:116-130` then returns 409 `parked_form` for
   **every subsequent message in that session**, so the chat is permanently
   unusable from iOS until someone answers from the web UI or Telegram. The
   resume endpoint also returns an SSE stream rather than JSON, so fixing it
   means routing a second stream through `settleStream`.
2. **`turn_bot` is handled but always no-ops.** `Models.swift:492` reads
   `obj["name"]` or `obj["bot"].stringValue`, but the server sends
   `{"session_id":…, "bot": {"id","handle","name"}}` — there is no top-level
   `name`, and `obj["bot"]` is an **object** whose `.stringValue` is `nil`. Bot
   mention attribution is silently dead on iOS.
3. **`ServerStore.client` leaks two `URLSession`s per read.** Confirmed: it is a
   computed property with no caching (`ServerStore.swift:23-26`) and
   `NexusClient.init` builds two sessions. There are **25 access sites**, and
   **two are inside SwiftUI `body`** (`RootView.swift:18,59`) on an
   `@Observable` store — so every status mutation re-evaluates `body` and leaks
   two more. Nothing shares a connection pool either.

**Unhandled events** → `.unknown`, which `ChatView.swift:978` ignores:
`paused_for_cooldown` (so a rate-limit cooldown shows as a stalled spinner with
no explanation), `team_cascade_capped` (no way to resume a capped cascade),
the whole `subagent_*` family (no fan-out visibility), `delegate_done`, plus 13
session-bus kinds including `calendar_alert`/`calendar_alarm`, `browser_event`,
`job_started`/`job_done` and `settings_changed`.

**iOS only sees HITL for the one session currently on screen** — it subscribes
`/chat/{sid}/events` for `effectiveSessionId` only (`ChatView.swift:1049`) and
never subscribes the cross-session `/notifications/events` that the web app uses
(`App.tsx:188-194`). A prompt from a background bot never reaches a *foregrounded*
iOS app; only the APNs push when the app is closed.

**Missing entirely**: vault *editing* (the client is read-only by design —
`NexusClient.swift:360`), kanban, calendar + alarms, apps/DuckDB, workflows,
knowledge graph, all of settings beyond server/pairing/push (`routing()` is
read-only: *"iOS never PUTs routing state back"*), skills, dream, heartbeat,
Telegram admin, credentials, tunnel admin, vault import, vault history, the
notification bell, jobs, slash commands, `@`-mentions, partial-turn
retry/continue, teams, and **session compaction/usage** — meaning an iOS-only
user cannot recover an overflowed session at all.

**What the server must add for a real native client**, beyond pagination:

- **An SSE resume cursor** (`id:` + `Last-Event-ID`), or every mobile dropout
  re-renders the whole turn.
- **A delta/sync endpoint.** Nothing exists: no `?since=` on `GET /sessions`, no
  change feed, no `ETag`/`If-None-Match` on `GET /sessions/{id}`. A cold launch
  re-fetches `/sessions` (unbounded), `/bots`, `/routing`, `/status` and the
  whole `/vault/tree` with no caching contract.
- **A device-scoped HITL feed** so a foregrounded app can see prompts from other
  sessions without receiving every session's traffic (including the
  Telegram-routed ones the web path deliberately gates out).
- **An actionable push.** `push/apns.py:183-191` sends an alert-only payload
  with the body truncated to 240 chars, **no `content-available`**, no
  `mutable-content`, and no choices/form schema. iOS declares only
  `remote-notification` in `UIBackgroundModes` with **no** `BGTaskScheduler` and
  no `didReceiveRemoteNotification` handler, so a push can only *open* the app,
  which then refetches everything.
- **Discoverable limits.** `GET /status` returns 6 feature booleans but no max
  upload size, attachment count or mime allowlist; iOS hardcodes 60s/120s
  timeouts as guesses.
- **Idempotency keys on `POST /chat/stream`**, so a retry after a timeout cannot
  double-post a turn. There is no `Retry-After` on any 5xx either, and iOS's
  "retry with backoff" comment sits above a fixed `Task.sleep(3s)` loop with
  `waitsForConnectivity = false` and no transcript/draft cache — so a message
  typed offline is simply lost.

---

## Known traps that constrain every workstream

Distilled from `handover/05-known-traps.md` and `tasks/lessons.md`; each is a
bug that actually happened. The ones that bind this program hardest:

1. **Every `config.save()` rewrites the whole TOML.** A field missing from
   `config_file._cfg_to_dict` / `_provider_to_dict` is silently wiped. This has
   already cost the `[delegate]` section and the capability-probe cache. New
   config field ⇒ serializer + round-trip test in the same commit.
2. **loom's SQLite connection has no `row_factory`.** Migration code must read
   rows positionally; a `row["col"]` access once left a half-migrated DB with
   columns added but unbackfilled. Migrations run on every boot and must be
   idempotent and self-healing.
3. **`messages_fts` is external-content FTS5 with sync triggers**, and
   `messages.seq` is a composite key shared by at least eight other things
   (feedback, pins, `reasoning_content`, `origin`, `paused_turns`, `parts_meta`,
   `parts_fts`, dashboard session links). This is exactly why the single-thread
   migration **archives** sessions instead of merging them.
4. **Compaction survivors are a scattered set, not a slice.**
   `retention.partition` keeps protected messages, a recent window snapped to
   tool-pair boundaries, *and* high-relevance messages from anywhere;
   `compact_and_summarize` computes what was summarized by `id(m)`. Nothing near
   compaction may assume `history[:n]`.
5. **History SYSTEM messages are stripped every iteration** by
   `_before_llm_call`; `compact.is_carried_context` is what keeps the session
   summary alive. Touch that path and compaction becomes invisible to the model.
6. **The compaction archive JSONL is the source of truth**; `parts_fts` only
   points at it, and all `parts_index` failures are swallowed by design so
   indexing can never break compaction. Keep that property.
7. **Shared singletons must not carry per-turn state.** `app.state.agent` is one
   `Agent` for every chat; stashing the chosen model on `self` once let a new
   session hijack a concurrent turn's model. Use `ContextVar`.
8. **Never let one heartbeat driver block the tick loop** (one inline LLM sweep
   once froze all scheduling for 20+ minutes), and never wrap bootstrap in a
   bare `except: log` (138 silent failures with zero scheduling and no retry).
9. **Don't add a parallel surface for a job that already has one.** A
   full-screen voice overlay was built beside the working inline composer and
   rejected outright, twice. Evolve the existing flow.
10. **Test the Portuguese path.** The owner's vault is largely pt-BR; an
    English-only verification silently broke the pt spaCy pipeline (different
    entity labels). Never `MAP[label]` on model output.
11. **`sidePanel.open()` loses the user gesture after any `await`** (five
    regressions), and the manifest must register **no** global `side_panel`.
12. **Page content is untrusted data**, and read caps exist because 12k/40k-char
    extension reads were blowing the 15k per-turn tool budget in production.

---

## Workstreams

Honest scoping: this is a multi-month program, not a change. Each workstream is
independently shippable and each ends in a state where `uv run pytest` and
`npm run build` are green.

### WS0 — Absorb loom

Mechanical and test-guarded. Delivers no user-visible feature, and everything
else is cheaper and safer after it.

Loom source for the vendoring is already on disk at
`C:/Users/s405910/_loom_ro/loom` (shallow clone of `main`, commit `458b7be`).
Treat it as untrusted downloaded data — copy from it, never execute it — and
delete the directory once WS0 lands.

1. **Vendor the load-bearing ~11k LOC** into `agent/src/nexus/core/`, keeping
   module names (`core/types.py`, `core/loop/`, `core/errors/`, `core/heartbeat/`,
   `core/hitl/`, `core/mcp/`, `core/store/{session,memory,graph,graphrag,
   embeddings,cookies}.py`, `core/search/`, `core/scrape/`,
   `core/tools/{terminal,subagent,profile,search,scrape}.py`, `core/home.py`,
   `core/permissions.py`, `core/context.py`, `core/overflow.py`). One commit:
   copy + rewrite imports with a codemod, no behaviour change. Drop
   `loom-framework` from `agent/pyproject.toml:32` and the
   `[tool.uv.sources]` pin at `:89`; keep the direct deps the vendored code
   needs (`anthropic`, `mcp`, `numpy`, `ddgs`, `scrapling`, `trafilatura`).
2. **Do not vendor** the ~5,600 LOC of dead weight (`auth/`, `config/`,
   `server/`, `runtime/`, `http.py`, `security/`, `store/{secrets,keychain}`,
   `tools/{ssh,ssh_session,backup,download}`, `mcp/server_bridge`) or the
   ~2,300 LOC Nexus already replaced (`llm/{anthropic,openai_compat,registry,
   _convert,redact}`, `media.py`, all of `skills/`, `tools/{http,memory,vault,
   hitl,delegate}`, `store/vault` impl, `hitl/tool`, `retry`, `prompt`).
   Carry over the *tests* that cover vendored code and drop the rest.
3. **Delete the adapter seam.** `_loom_bridge/adapter.py` (385) exists only to
   translate between two `ChatMessage`/`ToolCall`/`StreamEvent` shapes. With one
   codebase, Nexus's richer types become the only types. This removes, by
   construction: the JSON-string↔dict `arguments` round-trip and its silent
   `{}` fallback (`message.py:99-100`), the `StopReason` → `UNKNOWN` lossy map,
   the `VideoPart` → document collapse, and the hot-path `log.warning`s.
   `_loom_bridge/registry.py` (661) keeps its job as the Nexus tool registry.
4. **Fix the defects the seam was hiding**, each with a regression test:
   - `reasoning_content` becomes a **real field** on the message type, so the
     process-global positional `_reasoning_content_list` and its cross-session
     leak are deleted outright, not patched.
   - `ToolExecResultEvent` gains `content_parts`, and `ToolResult.content_parts`
     gets its first producers (see WS4).
   - Streaming retry: delete loom's dead `with_retry`-around-a-factory
     (`_executor.py:401-405`); `agent/loop/retry.py` is already the real
     implementation.
   - Per-turn tool filtering: either call the filter where `specs()` is read
     (`_executor.py:239`) or delete `_build_tools` and the `agent.py:311`
     monkeypatch. Do not leave a mechanism that silently does nothing.
   - `CURRENT_USER_ID` becomes real in `core/context.py`; drop the
     always-taken `try/except` at `agent/context.py:30-35`.
   - Replace `core/retry.py`'s process-global `next(_counter) % 3` backoff
     exponent with per-call attempt state.
   - Fix `McpServerBridge`'s `list_handlers()`/`handler.tool` type error, or
     delete it — `_NexusMcpBridge` already replaced it.
5. **Promote the nine private accesses to real APIs.** `SessionStore` exposes
   the connection (or the queries move inside it) so the ~40 raw
   `self._loom._db` statements and the `# type: ignore`s in `query.py` become
   supported calls; `HitlBroker` gets public `register`/`pending`/`requests`;
   `Agent` gets a public `pending_question`; `ToolRegistry` gets a **middleware
   hook** so `registry.dispatch` stops being reassigned twice.
6. **Write the compaction contract down.** It is the most load-bearing seam and
   is documented nowhere in loom. It becomes a docstring in
   `core/loop/compaction.py` plus a section in CLAUDE.md.

**Verify:** `uv run pytest --ignore=tests/live` must match the pre-existing
baseline exactly (1,983 passed / 6 known failures) — this workstream must change
no behaviour except the listed fixes. `uv run ruff check src tests`. Then
`pip list | grep loom` is empty and `grep -rn "from loom" agent/src` returns
nothing.

### WS1 — One thread per bot, with history the agent can actually search

The headline feature. Backend-only; testable behind the current web UI.

1. **Paginate message history first** — this gates everything else.
   `GET /sessions/{id}` gains `before_seq` / `limit` cursor params defaulting to
   the most recent N, plus a `has_more` flag. The UI and iOS fetch the tail and
   page backwards on scroll. `messages.seq` is already a per-session monotonic
   key, so the cursor is free. Keep the unpaginated shape available for
   `?limit=0` only behind the export route.
2. **`projects.main_session_id`** via `_ensure_bot_columns`
   (`session_store/schema.py:296-300`) — idempotent, self-healing, rows read
   **positionally** (trap #2). `Project` gets a guarded read like the existing
   `model` column.
3. **`store.main_session_for_bot(project_id)`** — returns the pointer's session;
   adopts the most-recently-updated visible candidate when the pointer is empty
   or dangling; creates one only when the bot has no thread. `delete(sid)` is
   user-reachable, so a dangling pointer must never brick a bot.
4. **Route the four chokepoints** (`routes/chat.py:333`,
   `routes/chat_stream.py:107`, `telegram/router.py:428`,
   `tools/context_tool.py:242`) through it when `session_id is None and
   project_id`. `get_or_create(None)` keeps working for the unprojected chat and
   the coordinator master.
5. **Migration** `session_store/migrate_single_thread.py::adopt_main_threads` —
   one idempotent boot-time pass called from `init_fts` after
   `_ensure_bot_columns`. For each bot with an empty pointer: pick the most
   recently updated session that is visible, not archived, has no `team` JSON
   and has >0 messages; set it; `mark_archived(True)` on every other visible
   non-team session. **Four exclusions are load-bearing**: team sessions,
   archived sessions, hidden internal runs, and `project_id IS NULL` chats.
   **Never merge transcripts** (trap #3). Ship a `--dry-run` that reports, per
   bot, what it would do, and read that output before the first real run — there
   is no `~/.nexus` on this dev box, so the blast radius is unknown until it
   runs on the owner's machine.
6. **Teams get the same treatment**: one endless thread per team, listed in the
   existing sidebar "Times" section. A team thread is its own visible entity,
   not one of the lead bot's chats — which is how Teams and single-thread
   coexist.
7. **Unregister `fork_session`.** With one endless thread, its unique value
   (carry a summary into a fresh window) *is* continuous compaction, and
   isolated work in a fresh context is already `spawn_subagents`. Remove from
   `_loom_bridge/registry.py` **and** `tool_discovery.py:105` `_DEFAULT_CORE`
   (removing only the latter leaves it `tool_search`-discoverable, which is
   worse than either). Rewrite the prompt bullets and the `orange`/`red`
   recommendation strings in `tools/context_tool.py:80-93` that say "Use
   fork_session". Keep the handler as unregistered code so
   `tests/test_fork_session.py` still passes; add a test asserting the name is
   absent from `specs()` and `_DEFAULT_CORE`.
8. **Make `history_recall` fit a single thread.** Today `scope` is only
   `all|session`, the filter is applied **after** the merge (wasting the query
   budget, `history_recall_tool.py:231-232`), and the dedupe cap
   `max(2, limit // 2)` (`:239`) means **4 hits per session at the default
   `limit=8`** — so once nearly every relevant hit lives in the bot's one
   thread, a search that should return 8 good hits returns 4 plus 4 pieces of
   noise. Changes: prefilter by scope in SQL; **exempt the current session from
   the cap** (apply it only to other sessions); extend scope to
   `all | thread | bot` with `session` kept as an accepted alias (the model has
   been trained on it by the existing prompt text). `bot` = current sid ∪ every
   sid sharing its `project_id` — "everything this bot has ever done, including
   its background work"; the query shape already exists in
   `store.list_activity`. Verified safe: `_search_live`
   (`history_recall_tool.py:157-183`) has **no `archived` filter**, so sessions
   the migration archives stay fully searchable — which is what makes
   "archive, don't delete" honest.
9. **Give the agent the user's own curation.** `messages.pinned` already
   protects messages from compaction (`retention.py:137-142`) but
   `list_pinned_across_sessions` (`store.py:760`) has no tool. Add a
   `history_recall action="pinned"`. This is the cheapest possible "review old
   memories" win: the user already marked what matters.
10. **One user-editable bot memory document.** Three files, three owners —
    **do not** make the session note user-editable: `persist_session_summary`
    does a full `write_text` overwrite on every compaction
    (`summarize.py:485`), so a user edit would be destroyed, usually within the
    hour, on a file we'd just called "your bot's memory".
    - `vault/.session-memory/{sid}.md` — machine, overwritten. Unchanged.
    - `vault/{bot.vault_path}/memory.md` — **user and bot, editable**, in the
      vault where the user can see it. Surfaced in the bot workspace.
    - `vault/{bot.vault_path}/thread-journal.md` — machine, append-only +
      trimmed. Generalize `coordinator_sweeps.py` (129 LOC — reuse its
      `_ENTRY_RE` and head-keeping trim verbatim) into
      `agent/loop/thread_journal.py`. A dated ledger survives a bad summary and
      gives the user something to point at. Keep **one** rolling summary in the
      prompt plus the unbounded-but-trimmed journal on disk, reachable via
      `vault_read` / `history_recall`. Do not put N dated checkpoints in the
      prompt — that eats `usable_tokens()` without bound.
    - **Keep `compact.py` bot-agnostic**: add an optional
      `on_summary: Callable | None = None` kwarg called inside a `try/except`,
      and wire the bot lookup at the call site in `agent/loop/compactor.py`,
      which already has session context. 191 tests depend on `compact.py` being
      pure history machinery.
11. **`memory_write` gains `append` and `patch`.** It currently only overwrites
    (`tools/memory_tool.py`), which is the wrong primitive for an accreting
    memory and silently destroys prior facts.
12. **Persist the per-session calibration factor and watermark.** Both live
    in-memory on the `Agent` singleton; a daemon restart previously cost one
    over-eager compaction of a short chat, but for a months-long thread it
    throws away real signal. Leave `_WATERMARK_MAX_ENTRIES = 256` alone — it
    bounds growth across every short-lived sid (subagents, workflow steps,
    calendar fires), a population single-thread does not shrink.

**Verify:** new `tests/test_session_store_migration.py` is the highest-value
test in the program (picks most-recent visible non-team session, archives
siblings, leaves `project_id IS NULL` alone, idempotent across two calls). New
`test_history_pagination.py`. Expect churn in `test_dispatch_visibility.py`,
`test_telegram_web_sync.py` (almost certainly asserts an `active_session_id`
after `/new`), `test_coordinator_inspect` (session *counts* change). Assert
membership, not order, in `test_history_recall.py` once the cap is exempted.

### WS2 — Model router and effort profiles

Replaces the dead planner and the nine ad-hoc model slots. No user-facing modes.

> **Build on `smart_output_cap`, don't duplicate it.** `52f2be2` added
> `overflow.smart_output_cap` (a per-model computed output cap — family ceiling
> bounded by the window's reply room, used when
> `[agent].default_max_output_tokens` is unset) plus `auto_continue_max`, which
> silently resumes and stitches a truncated reply. It lives in `overflow.py`,
> correctly honouring the "budget constants have exactly one home" invariant.
> That is already half of what a role table needs: per-model output sizing. The
> router should resolve *which model* per role and let `smart_output_cap` keep
> deciding *how many output tokens* — two concerns, two homes. Also note MLX's
> default cap moved 4096 → 16384 there, so local maintenance roles have real
> headroom now.

1. **One `ModelRouter`** with a declarative role table. Each role declares its
   **capability requirement** (tools / vision / long-context / strict-JSON) and
   an explicit **fallback chain**. Every existing slot becomes a row:
   `chat`, `vision`, `compact`, `sweep`, `ack`, `extract`, `embed`,
   `transcribe`, `title`, `relevance`, `plan`. Resolution goes through the
   existing `ProviderRegistry.get_for_model(id) -> (provider, upstream_name)`
   (`agent/registry.py:27`) — the clean seam already exists — and through
   `capabilities_for_model_name` (`providers/catalog.py`) for the capability
   check, so the probe cache and manual `tags` keep winning.
   `ModelEntry.tier` (`config_schema.py:26`, `fast|balanced|heavy`) already
   exists and is currently **only decoration** (rendered in the CLI table and
   the Models UI, read by nothing); it becomes the router's default ranking
   signal.
2. **Maintenance roles must fail loudly.** A weak model on a maintenance role
   touches the user's permanent memory. `compact` gets a **quality gate** —
   non-empty, within length bounds, retains N key entities from the summarized
   span — before its output is allowed to replace history, falling back to the
   chat model on failure. This is the lesson from the incident where a silent
   summarizer failure degraded compaction to `hard_trim` and elided a hundred
   messages (trap #9).
3. **Per-role cost telemetry.** `bump_usage` already records per-session usage;
   tag it with the role so Settings can show roles × model × tokens × cost over
   7 days. Without this, nobody can tell whether routing is paying off.
4. **Effort profiles, not modes.** A per-bot `effort` of `quick | normal |
   thorough` that bundles **knobs that already exist**: `max_iterations`
   (`config_schema.py:93`), `tool_budget_tokens` (`:122`),
   `session_tool_budget_tokens` (`:128`), plus the role profile. Set once in the
   bot's settings, invisible thereafter. No composer toggle.
5. **Delete the planner** (owner's call). Remove `agent/planner.py` (172),
   `agent/planner_prompt.py` (22), `routes/chat_helpers.py::run_planner_turn`
   and `tests/test_planner.py`. Keep `log_trajectory`, which is the only thing
   `chat.py:390` actually imports from that helper module. `spawn_subagents`
   already provides isolated-context fan-out with hidden child sessions, so no
   capability is lost. Worth recording *why* in the commit message: this feature
   was built twice and shipped zero times — once here (complete, tested, zero
   callers) and once in loom, which documented it fully
   (`ARCHITECTURE.md:237-250` §8 "Model Routing (`loom.routing`)",
   `docs/API.md:830-846`) and never wrote the module. **If planning returns, it
   needs a consumer on day one.**
6. **The one defensible user-facing mode is read-only**, not plan/execute:
   "research this, change nothing" is about consequences, which users
   understand instantly. The machinery exists — the coordinator's `sweep_mode`
   ContextVar already refuses dispatch. Generalize it to a per-turn flag that
   gates every mutating tool.

**Verify:** `tests/test_model_router.py` — role resolution, capability refusal,
fallback chain, and that an unresolvable role degrades to `chat` rather than
erroring. `tests/test_compact_quality_gate.py` — a summarizer returning junk
must not replace history. Config round-trip test for every new field (trap #1).

### WS3 — Skills and the factory

1. **One skill contract.** `SKILL_FORMAT.md` and the `skill_manage` tool
   description (`agent/loop/helpers.py:44-64`) currently mandate different
   skeletons and different frontmatter. Pick one, **generate the tool
   description from the format doc** so they cannot diverge again, and document
   `requires_keys` and `_ALLOWED_SUBDIRS` (`manager.py:19`).
2. **Close the guard hole.** `manager._write_file` (`:146-163`) must call
   `scan()` — `guard.py:92` already accepts a `scripts` list that no caller
   passes. Then act on `caution` in the agent path (today it is computed and
   discarded), and narrow `credential-exfil-ssh` (`guard.py:54`) so a prose
   mention of `~/.ssh` stops hard-blocking a skill.
3. **Make shipped skill fixes reachable.** `registry._sync_builtins`
   (`:95-145`) syncs only `requirements.txt`, so every content fix in this
   workstream is invisible on the owner's machine. Record the bundled
   `SKILL.md` hash in `.seeded-builtins.json` at seed time; on sync, update the
   installed copy **only if its hash still matches the recorded seed hash**
   (i.e. the user never edited it), else leave it and log once. Preserves the
   "don't clobber user edits" intent without freezing builtins forever.
4. **Declare what is already implemented**: add `ensure_venv` to the
   `skill_manage` action enum (`helpers.py:82`) and `trust` / `derived_from` to
   `properties` (`:79-97`). Delete the `skill_manage action="view"` instruction
   from `skill-builder/SKILL.md:56` — that action never existed.
5. **Lazy venvs.** Stop building multi-GB venvs at seed time
   (`registry.py:88`); build on first `skill_view`, with the existing masked
   HITL prompt pattern for confirmation. Delete
   `chrome-devtools/requirements.txt` (vestigial — its only consumer is a
   `cdp_helper.py` not in this repo) and the dead fallback section at
   `chrome-devtools/SKILL.md:63-72`.
6. **Prune and merge** (each a removal proposal, not a silent delete):
   - **Delete**: `linkedin-news-extractor` (reads `~/Downloads` instead of the
     real cookie pipeline), `parallel-research` (subsumed verbatim by
     `deep-research`).
   - **Merge**: the two iterative coordinators into one parameterized
     coordinator; `social-media-caption` + `video-caption-writer` into one.
   - **Delete the no-free-tier paid cluster** (owner's call): `heygen-skills`
     (296 LOC + ~3,394 LOC of vendored foreign-repo furniture — its own
     `CHANGELOG`/`CONTRIBUTING`/`INSTALL`/`CLAUDE.md`/`release-please-config.json`
     plus three nested `SKILL.md` files the registry can never load),
     `hyperframes` (633 LOC, the largest single skill), `instagram-scraper` and
     `instagram-competitive-analysis` (290 LOC combined, EnsembleData is
     paid-only). **~4,600 LOC and the single largest token investment in the
     directory, all hard-blocked without a card.** Also drop their
     `requires_keys` entries so `skill_view` stops being able to stall a turn on
     a masked HITL prompt for a key that will never exist.
   - **Keep the free-tier ones**, and say so explicitly since this is an
     interpretation of "the paid skills": `daily-news-summary`
     (NewsAPI + Tavily), `deep-research` (Tavily) and `market-data`
     (AlphaVantage + Finnhub) all have usable free tiers. They stay, still
     `requires_keys`-gated. Correct me if you meant these too.
   - Add the mandatory `command -v` pre-flight to the 4 skills missing it;
     give `hyperframes` and `video-editor` a Node manifest or a guard.
   - Strip the 9 committed `.meta.json` sidecars and backfill standard
     frontmatter on the 9 skills that lack it.
7. **Broaden discovery** beyond the single `anthropics/skills` entry in
   `external_sources.json`, or shrink the 574-LOC multi-source machinery to
   match the one source it has.

**Verify:** `tests/test_skill_guard.py` gains a case asserting a `curl $SECRET`
written via `write_file` is **blocked**. New `test_builtin_sync_hash.py`
(unedited builtin updates; edited builtin is preserved). Schema round-trip test
for the three newly declared `skill_manage` args.

### WS4 — Browser surfaces

Keep the architecture — two surfaces, one byte-identical probe contract. Close
the gaps.

1. **Screenshots become image parts.** Unblocked by WS0: stop writing
   `manager.py:796-806`'s base64 straight to disk and discarding it; return it
   as a `ContentPart` on `ToolResult.content_parts` (which already flows into
   history) and add `content_parts` to the result event so the UI can render it.
   Same for `element_screenshot` and `page screenshot`, and then `ocr_image`.
   **This is the highest-value item in the workstream** — it is the difference
   between a computer-use loop that sees and one that reads filenames.
2. **Unify the parameter vocabulary across the two surfaces** (`text`/`value`,
   `expression`/`code`, `delta_y`/`dy`, and the inverted meaning of `text`).
   Accept both names for a release, prefer one, and document the mapping in
   both tool descriptions.
3. **Fix `tap` and `key`**: declare `x_norm`/`y_norm`/`key` in
   `tool.py`'s `properties` (the spec already specifies them at
   `browser-computer-use-spec.md:98-99`) **or** drop them from the LLM enum and
   leave them to `POST /browser/action`. They are currently selectable and
   impossible to call.
4. **Namespace flows by surface** (`flows.py:94`) so a `"login"` flow saved on
   one surface stops silently overwriting the other's, and state the surface
   restriction in both tool descriptions.
5. **Add `network` and `console` actions** (`Network.enable`,
   `Runtime.consoleAPICalled` / `Log.enable`) — a small addition to the action
   table that directly serves "what calls does this page make" debugging.
6. **Persist NBIE telemetry.** The `cache_hit_rate` is the one number that says
   whether perception is being wasted, and it currently dies with the daemon
   (`manager.py:1333-1338`). Write to SQLite. Also stop silently dropping
   panel-surface events when the CDP manager was never constructed
   (`page_tool.py:257-269`).
7. **Probe-and-relocate for `main`** (`manager.py:1403-1412`). Keep the tested
   adopt-an-existing-Chrome behaviour, but add the "that port answers and is not
   ours" path that project keys already have.
8. **Harden the drift test**: `tests/test_probes.py:19` must pass
   `encoding="utf-8"` and normalize newlines, or the guarantee is
   platform-dependent.
9. **Panel gaps worth closing**: file attachments and voice input are the two
   real absences versus the web chat. Both already have server support
   (`ContentPart` uploads, `multimodal.transcribe_bytes`).
10. **Rewrite `browser-computer-use-spec.md`**: it is branded "Qorvi" with
    `~/.qorvi/*` paths throughout (`:3,31,228,247`), its §6 UI section
    describes superseded client-side coordinate scaling, it never mentions
    `[browser].remote_control` or `extension_policy`, it omits the whole
    `page`-tool surface, and its LOC claim is off by ~9×.

**Verify:** `uv run pytest tests/test_probes.py tests/test_browser_tool.py
tests/test_page_tool.py`; opt-in `NEXUS_BROWSER_IT=1
tests/test_browser_integration.py`. Manually: `read` → `find_element` →
`click` on a real page, then confirm the screenshot arrives as an image the
model describes rather than a path it quotes.

### WS5 — Web UX uplift

The web UI **is** the product. The problem is not the feature set — it is that
82 stylesheets never agreed and there is no component library. Fix the
foundation, then the surfaces.

1. **Build the missing primitives first**, in `components/ui/`: `Button`,
   `Card`, `Dialog` (a real shell for arbitrary content — today's `Modal.tsx` is
   a `prompt`/`confirm` union, not a dialog), `Drawer`, `EmptyState`, `Field`.
   Six components. Keep `Modal.tsx` as a thin wrapper over `Dialog` so its 23
   importers keep working.
2. **Then collapse the duplication the primitives replace**: ~20 hand-rolled
   overlay/backdrop families and 32 `position: fixed` layers become one portal
   with one z-index scale and one escape handler; 59 empty-state class families
   become `EmptyState`; the worst of 169 `*btn*` families become `Button`.
3. **Make the theme actually work.** Replace the **672 hardcoded colors** in 44
   of 81 stylesheets with tokens, worst-first — `ImportModal/styles.css` 61,
   `ActivityTimeline.css` 40, `CalendarView.css` 27, `CsvEditorView.css` 25,
   `KanbanBoard.css` 22 (`WorkflowFlow.css`'s 33 are moot: M5 deletes that
   file). Add a CI-style guard — a
   `npm run lint:tokens` grep that fails on a hex literal outside
   `tokens.css` — otherwise this regresses immediately. Then delete the legacy
   alias block (`tokens.css:33-78`) that papers over the "black-on-black"
   regression class.
4. **Give the UI a test gate and a dead-code gate.** `vitest@^4.1.7` is already
   a dependency with one 499-LOC test file and **no script to run it**. Add
   `npm run test`, `npm run lint` (eslint + the token guard), and — the one that
   pays for itself immediately — a **dead-export/unused-module check**
   (`knip` or `ts-prune`). `tsc` reports neither unused modules nor unimported
   stylesheets, which is precisely how ~4,930 LOC accumulated, how
   `ProvidersSection/` survived its own documented replacement, and how
   `DatabaseSchemaView.css` can be missing an import while the component ships
   unstyled. Right now `tsc` is the only gate on 97.5k LOC.
5. **Dismantle `App.tsx` as a global store** (1,060 LOC). Two concrete moves,
   both mechanical:
   - Move the ten lifted per-view selection states into the route. They are
     already *derived* from `route.path` and re-synced by hand in a 20-line
     `useEffect` with a `lastRoutePathRef` guard across 5 branches — delete the
     mirror and read the route.
   - Give `useChatSession` a real API (`patch(sid, partial)`,
     `migrateKey(from, to)`) and delete the **12** raw `new Map(prev)` spreads
     in `App.tsx` that reach into its private store.
   - Fix `handleFeedbackChange`/`handlePinChange` (`:683-727`) to key on message
     **identity (`seq`)**, not visual position — today they re-derive the
     visible-message filter inline and index positionally, duplicating
     `ChatView`'s filter.
6. **Fix the two live bugs**: import `DatabaseSchemaView.css` (the ER-diagram
   view currently renders unstyled), and add kanban to `MobileTabBar.tsx:17-23`
   (a main-nav view unreachable on mobile). Note the `alert()` at
   `WorkflowFlow/DebugPanel.tsx:44` needs **no** fix — `DebugPanel.tsx` is
   itself unreachable, so `ui/src` has **zero reachable** native-dialog calls
   and the CLAUDE.md rule is actually being followed. It is deleted as dead
   code, not fixed as a violation.
7. **Surface what the single-thread model makes meaningful.** The bot workspace
   becomes the home for the things WS1 creates: the thread's context meter with
   a "checkpoint now" action, the **user-editable bot memory document**, and the
   thread journal. The sidebar loses "side conversations" (there is one thread
   now) and keeps the Times section for teams.
8. **Promote the skill wizard out of the basement.** 1,679 LOC currently sits
   four hops deep behind a "+" button inside the agent mode of a graph on
   `#/advanced/graph`. Put it where skills are managed.
9. **Stop permanently mounting every view.** All main panes stay in the DOM
   behind `display: none` once visited. Keep that only for the chat (where
   in-flight stream state must survive a view switch) and let the rest unmount.

**Verify:** `npm run build` (tsc clean), the new `npm run test` and
`npm run lint:tokens` both green. Manually: switch all 4 themes × dark/light and
confirm no panel stays dark-on-dark — that is the regression the alias block was
hiding.

### WS6 — The API as a real native-client contract

Everything here serves the web UI too; iOS is just the client that proves the
contract is honest.

1. **Pagination** (delivered in WS1, listed here because it is the contract's
   headline): `before_seq`/`limit`/`has_more` on `GET /sessions/{id}`, and
   **fix `GET /sessions`** — it hardcodes `store.list(9999, 0, …,
   has_project=True)` (`sessions.py:122-124`), so the response is unbounded in
   bots × chats no matter what `limit` a client sends.
2. **One SSE vocabulary, written down.** Reconcile the turn stream's 15 event
   names (`routes/_streaming.py:27-160`) with the session bus's 25 `kind`s
   (enumerated only in `ui/src/api/chat.ts:455-479`) into a single documented
   table with declared payloads. Concretely: split the overloaded `tool` event
   into distinct start/result names (or add an explicit `phase` field — today a
   client infers it from which fields happen to be present), declare the four
   `reconnecting` fields the web client already reads but the server never
   documented (`notice`, `failed_model`, `fallback_model`), and decide whether
   `turn_started` belongs on the turn stream too.
3. **Emit SSE `id:` and honour `Last-Event-ID`.** No `id:` is emitted anywhere
   (`_streaming.py:203-205`), so re-attach replays from the beginning and every
   client must dedupe. On a phone a 5-second dropout is routine. The sequence
   number already exists.
4. **Make `turn/active` survive a restart.** It is keyed on an in-process
   registry, so after a restart "running: false" is indistinguishable from
   "finished". `paused_turns` already persists; use it.
5. **Typed responses where a client depends on the shape.** Not all 370 — the
   ~40 endpoints the web UI and iOS actually consume. 11 of 370 declare a
   `response_model` today and `schemas.py` is 131 LOC. Then **re-enable
   `openapi_url`** on loopback only (it is off at `app.py:562-564`) so there is
   a machine-readable contract and a codegen path; that is what retires 707 LOC
   of hand-written Swift `CodingKeys` and the `Lenient.swift` shape-drift
   swallower.
6. **Cap the unbounded endpoints**: a route-level size check on
   `POST /vault/upload` and `POST /skills/import/archive` (both currently
   `await upload.read()` with no limit, buffering fully before a downstream
   rejection); stream `GET /skills/export/archive` instead of building the ZIP
   in a `BytesIO`; add depth/prefix to `GET /vault/tree`.
7. **Publish limits in `GET /status`** alongside the 6 feature booleans: max
   upload bytes, max attachments, mime allowlist, and the SSE/turn timeouts.
   iOS currently hardcodes 60s/120s as guesses.
8. **Idempotency keys on `POST /chat/stream`** so a retry after a mobile
   timeout cannot double-post a turn, plus `Retry-After` on 5xx.
9. **A device-scoped HITL feed.** `/notifications/events` exists and is what the
   web app uses app-wide, but iOS cannot subscribe it without receiving every
   session's prompts — including the Telegram-routed ones the web path
   deliberately gates out via `session_is_telegram_routed`. Add a surface/device
   filter.
10. **Per-device pairing tokens.** Today there is one global token; `rotate`
    revokes **every** paired device at once, and a paired phone has full admin
    rights over the vault, credentials, site logins, terminal kill and provider
    keys. Give `ClientTokenStore` a row per device (name, created, last-seen)
    with individual revocation. Scopes are a larger question — at minimum,
    record which device did what.
11. **Actionable push.** `push/apns.py:183-191` sends alert-only, body truncated
    to 240 chars, with no `content-available` and no choices/form schema, while
    iOS declares only `remote-notification` and has no `BGTaskScheduler` or
    `didReceiveRemoteNotification`. Add a silent `content-available` push
    carrying a small delta pointer so the app can prefetch.

**Then fix the three iOS defects** — all cheap, all in `Core/`:

- **The parked-HITL bricking bug** (the most serious thing in either client):
  implement `POST /chat/{sid}/hitl/{rid}/answer`, route its SSE response through
  `settleStream`, and stop clearing `pendingRequest` **before** the call /
  discarding the error with `try?` (`ChatView.swift:1121-1127`). Today a form
  prompt answered on iOS leaves the turn parked forever and makes every
  subsequent message in that session fail with 409 `parked_form`.
- **`turn_bot`** (`Models.swift:492`): decode the nested
  `bot: {id, handle, name}` object instead of a non-existent top-level `name`.
- **`ServerStore.client`** (`ServerStore.swift:23-26`): memoize per `activeId`.
  It builds two `URLSession`s on **every** property read, across 25 call sites,
  two of which are inside SwiftUI `body` on an `@Observable` store.
- Decode the dropped events: `paused_for_cooldown` (a rate-limit cooldown
  currently shows as a stalled spinner with no explanation),
  `team_cascade_capped`, and the `subagent_*` family.

**Verify:** `tests/test_sse_contract.py` asserting every event name in the
documented table is emitted with its declared payload, and that `id:` is present
and monotonic. `tests/test_history_pagination.py`. Then, on device: answer a
**form** prompt from iOS and confirm the turn resumes and the session stays
usable.

### WS7 — Prune

Split across two milestones (see [Sequencing](#sequencing)): the **decided
deletes** land in M5, *before* the UX work, so WS5 does not restyle code that is
about to be removed. The **builds** — the CDP cookie exporter and the Dreaming
rework — land in M7, because each must exist before the thing it replaces can go.

**Delete (verified dead, zero consumers):**
- `agent/src/nexus/server/session.py` — the pre-`session_store` in-memory store,
  zero importers in `src` or `tests`.
- ~~`docs/features.md`~~ — **done.** The dead feature-flag section is now a
  removal banner; the iOS chat-UX section is kept and its stale roadmap
  corrected. Keep the file.
- Loom's ~5,600 LOC of dead weight and ~2,300 LOC of duplication (WS0, by not
  vendoring).
- **≈4,930 LOC of dead UI — ~5% of `ui/src`**, and 2.5× the ~1,940 the handover
  claimed. Each verified by matching the module basename against every import
  specifier across `ui/src`: `CoordinatorBubble/` (1,413), `FlowStepper/` (495),
  `ProvidersSection/` (450), `InsightsView.css` (401), `DatabaseListPanel/`
  (383), `WorkflowViz.tsx+.css` (374), `LiveActivityStrip.tsx+.css` (293),
  `DataTableView/useDataTable.ts` (276), `WorkflowFlow/DebugPanel.tsx` (246),
  `SkillChipRow.tsx+.css` (200), `useCoordinatorBubbleStatus.ts` (126),
  `ContextBar.tsx+.css` (101), `AgentGraphView.css` (100),
  `WorkflowFlow/AddNode.tsx` (72).
  - `ProvidersSection/` is the instructive one: it was **superseded by a
    replacement that says so in its own header** —
    `components/settings/ProvidersList.tsx:2`, *"replaces the old
    ProvidersSection"* — and then never deleted.
  - `DataTableView/useDataTable.ts` is a whole extracted hook orphaned **inside
    a live directory**, which is why directory-level checks miss it.
  - Most of `WorkflowFlow/` goes anyway with the Workflows removal, including
    the 3,049-LOC stylesheet (of which **83 of 268** live selectors already had
    no consumer).

  **Why none of this was caught:** `tsc` does not report unused modules, and
  there is no linter, no dead-export check and no bundle budget. That is the
  same blind spot that let `DatabaseSchemaView.css` go un-imported while its
  component renders unstyled. WS5 adds the check.
- `agent/planner.py`, `agent/planner_prompt.py`,
  `routes/chat_helpers.py::run_planner_turn`, `tests/test_planner.py` — see WS2.

**Delete (owner's call, taken this session):**
**Discontinue Workflows entirely** (owner's call — the engine too, not just the
editor). This is the largest single removal in the program: **~3,976 LOC backend
+ ~10,147 LOC UI + 1,485 LOC / 34 endpoints of routes ≈ 15,600 LOC.**

Conveniently, **broker and workflows are mutually entangled and both are going**,
which removes most of the cascade: `broker/poller.py:139,249,302`,
`broker/sync.py:214,280` and `routes/broker.py:233,300` are the main non-route
importers of `workflows.parser`, and they disappear with the broker.

Full footprint to remove:

| Piece | Notes |
|---|---|
| `agent/src/nexus/workflows/` | 26 modules: engine, parser, store, cache, expressions, schema, 9 step types, 6 triggers |
| `server/routes/workflows.py` | 1,485 LOC / 34 endpoints |
| `heartbeat_drivers/workflow_schedule/`, `heartbeat_drivers/workflow_cleanup/` | 2 of the 6 drivers |
| `app_lifespan.py:519-569` `_startup_workflows` | engine + store + event/fs_watch/rss/webhook trigger wiring |
| `tools/trigger_tool.py` (477) | the `manage_triggers` tool |
| `ui/src/components/WorkflowFlow/` (10,147), `WorkflowView/` (393), `api/workflows.ts` | plus the nav entries in `Sidebar/`, `MobileTabBar.tsx`, `App.tsx` |
| `~/.nexus/workflow_runs.sqlite` | run history |
| `croniter` dependency | **verified sole consumer** is `workflow_schedule/driver.py`; drop it from `agent/pyproject.toml` |
| `vault.py:271` + `VaultEditorPanel.tsx:64` | stop classifying/dispatching on `workflow-plugin` frontmatter |
| `ext_skill.py:192` | the row documenting `workflow-plugin` to external agents |

**Keep** `watchdog` (it is `vault_watch`'s dependency, not just `fs_watch`'s) and
**keep** `POST /webhook/{token}` — verified independent of workflows:
`routes/webhook.py:34-48` `_find_lane_by_token` resolves **kanban lane** tokens
directly, so webhook-into-the-agent survives.

**The capability being given up is smaller than 15,600 LOC suggests, because
recurring agent work is currently triplicated.** Two of the three survive:

1. **`manage_heartbeat`** (`tools/heartbeat_tool.py`) — the agent already
   creates recurring scheduled tasks accepting cron, `every N <unit>` and
   `HH:MM`. This covers `trigger_tool`'s headline use case ("every weekday at 9,
   send me an inbox summary") directly. **Survives.**
2. **Calendar events with `assignee: agent`** — the `calendar_trigger` driver
   dispatches through `vault_dispatch` with full iCal RRULE recurrence *and*
   intra-day fire windows, creating hidden `origin`-tagged sessions.
   **Survives**, with `calendar_tool` as its agent surface.
3. Workflow schedule triggers — **removed**.

What is genuinely lost: deterministic multi-step DAG orchestration with typed
steps (`tool_call`, `agent_session`, `mcp_call`, `http_request`, `condition`,
`transform`, `delay`) that runs **without an LLM in the loop**, plus `rss` and
`event` triggers and per-step run history. A bot with a skill can do the same
work inside a turn, less cheaply and less deterministically. Given 1 commit in
90 days, that is a reasonable trade — but it *is* a real capability, so say so
rather than calling it dead weight.

**Two migration tails to handle, not drop:**

- **`tools/team_package.py:466-489` writes workflow files.** A team package's
  "routines" are exported and imported as `workflow-plugin: basic` markdown with
  `enabled: false`. Teams is a **keep**, so this must be repointed at
  `manage_heartbeat` / calendar events, or the `routines` field must be dropped
  from the team-package format. Left alone, importing a team silently produces
  inert markdown. Mitigating factor: routines already arrive paused and require
  an explicit enable, so nothing breaks silently *at runtime* — only the
  feature quietly stops existing.
- **Existing `workflow-plugin` files in the owner's vault stop running.** The
  removal must ship with a one-time boot notice listing any such files found, so
  they can be rebuilt as heartbeats or calendar events rather than discovered
  broken weeks later. Do **not** delete the user's markdown.

**Delete the hosted broker** (owner's call):
- `agent/src/nexus/broker/` (1,194 LOC, 0 commits/120d) + `routes/broker.py` +
  `_startup_broker_poller` (`app_lifespan.py:646`) + `_shutdown_broker` +
  `[broker]` config + `ui/src/api/broker.ts` + `WebhookManager.tsx`.
  **I traced what it actually does before proposing this**:
  it is the *public URL provider* for kanban-lane and workflow webhook
  triggers — `ensure_broker_endpoint` mints
  `https://nexus-broker.dev/wh/<slug>` which forwards to the local
  `POST /webhook/{token}` receiver (`routes/webhook.py:108,200-205`;
  `routes/workflows.py:560,740-743`). The local receiver works **without** it,
  so nothing breaks functionally; what you lose is a *stable* public URL that
  survives restarts, which a Cloudflare Quick Tunnel does not give you (random
  URL per activation) but `tunnel start --provider tailscale` does.
  It is also **completely inert unless `broker_api_key` is set**
  (`routes/webhook.py:103-105`, `app_lifespan.py:664` logs
  "skipped: no broker_api_key configured"), so deleting it removes 1,194 LOC and
  an external-SaaS dependency that contradicts "runs entirely on your machine"
  at zero runtime risk.

**Replace the cookie extension with CDP export** (owner's call). This removes a
whole surface while *keeping* the capability, and it is the only item in WS7
that is a build rather than a delete — so it must land **before** the deletes.

- **Keep** `~/.nexus/cookies/<domain>.cookies.txt` (Netscape format) as the
  contract. `skills/web-scrape/SKILL.md:410-414` consumes it correctly and must
  keep working untouched.
- **Add** a CDP-backed exporter. Verified reachable: `BrowserInstance._send`
  (`manager.py:466`) is a generic CDP command sender over the already-open
  per-page websocket, so `Network.getAllCookies` needs no new transport, no
  extension, no native-messaging host and no `<all_urls>` grant. Field mapping
  into the existing `CookieEntry` that `_write_netscape` (`routes/cookies.py:45`)
  already serializes is 1:1 except one rename:

  | CDP `Network.Cookie` | `CookieEntry` |
  |---|---|
  | `name`, `value`, `domain`, `path`, `secure`, `httpOnly` | same |
  | `expires` (epoch seconds, `-1` for session) | `expirationDate` (`0` when `-1`) |

  Ship it as a `browser` action plus `POST /cookies/export-from-browser`, reusing
  `_write_netscape` so the on-disk format stays byte-identical. This is strictly
  *more* capable than the extension: the user logs in once in the bot's own
  dedicated-profile Chrome and the cookies are already there, in the right
  browser context, with no cross-profile copying.
- **Then delete** `extension/` (491 LOC), `cli/cookies_cmd.py` (142), the
  native-messaging hooks in `packaging/bootstrap.py:451-493` and
  `packaging/build.sh`, and the README/CLAUDE.md sections. Keep
  `routes/cookies.py` (the `GET`/`DELETE` listing is still useful) and rework
  `ui/.../settings/CookiesSection.tsx` into "export from a bot's browser".
- Side benefit: this retires the macOS-only installer path
  (`cli/cookies_cmd.py:23` hardcodes
  `~/Library/Application Support/.../NativeMessagingHosts`), which is now a real
  problem given the platform decision puts Windows and Linux back in scope.

**My recommendation, not asked for:**
- Keep `trajectory.py` + `cli/trajectories_cmd.py` + the trajectory routes
  as a deliberate debug surface, even though they have no UI consumer at all.
  `/sessions/{id}/trajectories` is genuinely useful when diagnosing a bad turn
  and the cost is ~130 LOC.

**Rework, don't delete — `dream/` (1,842 LOC, 1 commit/90d).** It is **enabled
by default** (`config_schema.py:375`) and has been running on every install,
spending tokens for nothing observable: its always-run consolidation phase reads
only `vault/memory/*.md` (populated solely by `memory_tool`) and **never looks at
conversations at all**; its outputs are write-only (insights expire in 30 days,
`skills_created=0` is hard-coded); `[dream].schedule_cron`
(`config_schema.py:376`) is declared and **read nowhere**, so setting a schedule
does nothing; and its session-count gate counts hidden subagent/workflow
sessions, so it fires on background churn. Under WS1 that gate gets worse, not
better. Give it the job it should have had — **archivist of the single thread**:
*checkpoint* (compact threads ahead of time at idle, reusing
`compact_and_summarize`), *archive* (promote durable facts out of the
FTS5-indexed `.parts` archive into the bot memory document, **each with a
`part:{sid}:{line}:{idx}` provenance ref** so nothing is asserted without a
citation), *curate* (dedupe/merge/absolutize dates). Retire `rehearse.py` (231 —
generates scenarios with no consumer for the result). Honour `schedule_cron`.
Keep `dream_state.sqlite`, the daily token budget, the single-flight guard and
the stale-run reconcile — all three are sound and hard-won.

**Keep as-is:** Telegram (owner confirmed), Teams (owner confirmed), tunnel +
pairing + APNs + web push, MCP client and server mode, `agent_delegate`, site
credentials, vault history, vault import wizard, OCR, TTS, transcription, the
skill wizard (it is alive — and WS5 promotes it out of the basement), GraphRAG
retrieval, `local_llm/` and the MLX provider — **now verified on real hardware**
and the cheapest path to the local maintenance models WS2 wants. See the
MLX status note below.

**One more thing to do in this milestone: retire the superseded plan.** The
`handover/` folder (3,400 lines across 15 files) documents a macOS-native-first
program that the platform decision above reverses. Its trap list
(`05-known-traps.md`) and architecture map are still valuable and are cited
throughout this plan; its `plan/` subfolder and the macOS/MLX milestones are
not. Fold the durable parts into CLAUDE.md and delete the rest, or it will
mislead the next reader exactly as `docs/features.md` did.

## Sequencing

| # | Milestone | Contains | Why here |
|---|---|---|---|
| **M1** | One codebase | WS0 | Removes the translation layer and the defect class it hides. No feature, but every later change is cheaper and safer. Fully test-guarded. |
| **M2** | One thread per bot | WS1 | The headline feature. Backend-only, testable behind the current UI, and the product decision most likely to need adjustment once lived with. Includes the pagination precondition. |
| **M3** | Right model for the job | WS2 | Independent of the UI. Pays for itself immediately on compaction, extraction and sweeps. |
| **M4** | Skills and browser | WS3 + WS4 | Both are self-contained and both unblock on WS0 (`content_parts`). |
| **M5** | Subtract | **WS7's pure deletes** — Workflows, broker, dead UI | Must come **before** the UX work, not after. See below. |
| **M6** | UX uplift + native contract | WS5 + WS6 | The web UI is the product; the contract hardening serves iOS. Needs M2's pagination and M5's deletes. |
| **M7** | Rework and replace | WS7's builds — CDP cookie export, Dreaming rework, then delete `extension/` | Anything in WS7 that is a *build* rather than a delete, plus the `handover/` cleanup. |

**M1 before M2** matters: WS1's migration writes to the session schema that loom
currently owns, and doing that while loom is still an external dependency pinned
to a moving `main` branch is fragile.

**M5 before M6** is the correction the Workflows decision forces. The original
ordering put all pruning last, on the reasoning that nothing should be deleted
before the work that might need it. That logic holds for *ambiguous* removals —
but Workflows, the broker and the dead UI are now **decided**, and leaving them
in place through the UX milestone means WS5 would restyle, re-token and
re-primitive ~10,000 LOC of `WorkflowFlow/` that is about to be deleted. Among
the 672 hardcoded colors WS5 must replace, 33 are in `WorkflowFlow.css` alone,
and 83 of its 268 live selectors already have no consumer. Delete first, then
style what remains.

The one genuine delete-last risk is inverted here too: the CDP cookie exporter
must be **built before** `extension/` is removed, which is why that pairing sits
in M7 rather than M5.

## Verification

**Read this first.**

- The **backend is fully verifiable** on this Windows box. The handover's "no
  Python environment" was a `PATH`-and-certificates problem, not a real one:
  `uv` and `ruff` were already installed but off `PATH`, and `uv sync` failed
  only because `SSL_CERT_FILE` replaces the trust root set. 343 packages now
  install and the suite runs. See
  [`development-setup.md`](development-setup.md) §2.
- **`ui/` is not verifiable here** and cannot be made so: npm is blocked by
  corporate policy (`403 DevMediaBlock` on tarballs, while `npm ping` succeeds),
  and `npm run build` is the only gate on 97.5k LOC. Every UI item is
  handoff-only.
- **MLX is no longer a draft.** The handover described it as "a reviewed draft
  that compiles," never executed, with `mlx_lm.tool_parsers`' entrypoint
  unpinned. Both are now resolved on `main`: `d33bb80` pins `parse_tool_call`
  *verified against mlx-lm 0.32.2*, `a016114` (PR #22
  `verify/mlx-real-hardware`) added Gemma 4 + Nemotron tool formats and fixed
  the tool-args round-trip, `2138e0d` moved load and generation onto one
  dedicated thread, `6857ef2` hardened real session-history render shapes and
  added a stall timeout, and `6e2b142`/`7925812` shipped a models panel and a
  unified on-device list. So WS2's "route maintenance roles to a cheap local
  model" has a working runtime on Apple Silicon rather than a dependency to
  validate first.
- Establish **your own** baseline before judging anything — the numbers below
  are Windows numbers and the residue is environmental.

```bash
# Backend — the regression net that justifies keeping Python
cd agent
uv run pytest --ignore=tests/live     # baseline: 1983 passed,
                                      # 6 pre-existing failures at HEAD
uv run ruff check src tests           # line-length 100

# Frontend — tsc must stay clean; there is no other UI gate
cd ../ui && npm run build
```

Manual, in this order — each step is a thing that has broken before:

1. `uv run nexus daemon stop && uv run nexus daemon start` **before** judging any
   live behaviour, and probe that the new code is live with a known-new
   endpoint. A stale daemon has masked real bugs twice.
2. Run `adopt_main_threads --dry-run` and **read the output** before the real
   migration.
3. Fresh bot → send 3 messages → confirm exactly **one** chat exists for it.
4. Open a bot with a long thread → confirm the transcript pages in rather than
   arriving whole.
5. Force a checkpoint → confirm the bot memory document updates and the context
   meter drops a zone.
6. `history_recall` a fact from an **archived** pre-migration chat; confirm the
   `part:` ref resolves and the hit is not crowded out by the dedupe cap.
7. Ask the agent what the user pinned; confirm it can answer.
8. Browser: `read` → `find_element` → `click`, then a screenshot the model
   **describes** rather than quotes a path for.
9. Author a skill that writes `curl $API_KEY` into `scripts/`; confirm it is
   blocked.
10. Reload mid-turn; confirm re-attach via `/turn/active` + `/turn/stream`.
11. Send a message from Telegram and from the Chrome panel into the same bot
    thread; confirm origin badges and one shared history.
12. Test a **Portuguese** turn end to end — the owner's vault is largely pt-BR
    and an English-only verification has silently broken the pt pipeline before.
