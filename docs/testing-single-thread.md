# Test spec — one thread per bot

Written for: whoever runs this on a workstation with a full toolchain.

**Why this document exists.** The backend changes here were compiled and
exercised against the Python suite. The **UI changes were not built or run at
all** — npm is blocked by corporate policy on this machine (`403 DevMediaBlock`
on package tarballs, while `npm ping` succeeds), and `npm run build` is the only
gate on `ui/`'s 93k LOC. So treat every §3 item as *unverified code review*, not
as tested work. Run §0 first; if `tsc` fails, fix it before judging behaviour.

Related: [`development-setup.md`](development-setup.md) for the environment and
the known-failing baseline, [`uplift-plan.md`](uplift-plan.md) for why.

---

## 0. Gates — run these before anything else

```bash
cd agent
uv sync --extra dev
uv run pytest --ignore=tests/live -q          # compare to YOUR baseline
uv run ruff check src tests --select F        # expect 7, no new entries

cd ../ui
npm install
npm run build                                 # tsc — THIS HAS NEVER RUN
```

**Measured Windows baseline with these changes: 20 failed / 2223 passed / 23
skipped** (23m03s), against 22 failed / 2210 passed before them. The delta
reconciles exactly: the three `test_server_sse` load flakes happened to pass
this run, the `test_pairing` mtime flake happened to fail, and +13 passed is 11
new tests plus those three minus that one. No regressions. All 22 are environmental or flaky — fastembed/ONNX blocked
by the proxy (3), real Chrome needed (2), `os.symlink` privilege (8: 1 in
`test_folder_graph_storage` + 7 in `test_mlx_import`), `numpy` in the `ocr`
extra (1), watchdog timing (1), `test_server_sse` load flakes (3, they pass in
isolation), plus 4 untriaged singletons. On macOS/Linux expect far fewer.

**Tests that SHOULD now fail and need updating, not fixing.** These assert the
old multi-chat behaviour, so a failure is the change working:

| Test | Why it changes |
|---|---|
| `test_dispatch_visibility.py::test_chat_dispatch_stays_visible` | A chat-originated dispatch with a `project_id` and no `session_id` now lands in the bot's existing thread instead of minting a sibling. New expectation: "appears as the bot's thread". |
| `test_telegram_web_sync.py` | Almost certainly asserts a specific `active_session_id` after `/new`. |
| `test_fork_session.py` (6 tests) | Should still pass — the handler is kept as unregistered code. If it fails, I broke more than the registration. |
| `test_history_recall.py` | `test_scope_session_filters_other_sessions` passes via the `session`→`thread` alias. Ordering tests may reorder now the cap exempts the current session — **assert membership, not order**. |
| `test_coordinator_inspect` | May assert session *counts*, which change after migration. Fix the fixture, not the behaviour. |

---

## 1. The migration — do this first, and read the output

There is no `~/.nexus` on the machine this was written on, so **the real blast
radius is unknown until it runs against your store.** Back up first:

```bash
cp ~/.nexus/sessions.sqlite ~/.nexus/sessions.sqlite.bak-$(date +%s)
```

Dry run it before letting the daemon do it. The boot path calls
`adopt_main_threads(db)` from `init_fts`, so a plain `nexus daemon start` will
migrate — do the dry run *before* starting the daemon:

```bash
cd agent
uv run python - <<'PY'
import sqlite3, json, pathlib
from nexus.server.session_store.migrate_single_thread import adopt_main_threads
db = sqlite3.connect(pathlib.Path.home() / ".nexus" / "sessions.sqlite")
print(json.dumps(adopt_main_threads(db, dry_run=True), indent=2))
PY
```

**Read the `details` array.** For each bot it shows `keep` (the chat that
becomes the thread) and `archive` (the siblings). Check that `keep` is the chat
you would have picked — it is the most recently updated visible non-team chat
with at least one message.

Then:

- [ ] Start the daemon; the log shows `single-thread migration: adopted N bot threads, archived M sibling chats`.
- [ ] Run it a second time: the report must be all-zeros except `skipped`. **Idempotence is the property that matters** — it runs on every boot.
- [ ] `SELECT id, name, main_session_id FROM projects;` — every bot that had a chat has a non-empty pointer.
- [ ] No session with `team IS NOT NULL` was archived.
- [ ] No session with `project_id IS NULL` was touched (unprojected chats + the coordinator master).
- [ ] No *hidden* session was archived (`SELECT COUNT(*) FROM sessions WHERE hidden=1 AND archived=1` should not have grown).

### Self-healing — the case that would otherwise brick a bot

`delete(session_id)` is user-reachable, so a dangling pointer is normal.

- [ ] Note a bot's `main_session_id`, delete that session from the UI, then open the bot. It must adopt its next most recent chat (or create a fresh thread) — **not** error. The log says `had a dangling main_session_id … re-adopting`.
- [ ] Manually `UPDATE projects SET main_session_id='' WHERE id=…`, then open the bot. It re-adopts silently.

---

## 2. Backend behaviour

### One thread per bot

- [ ] Create a fresh bot. Send three messages. `SELECT COUNT(*) FROM sessions WHERE project_id=<bot> AND team IS NULL AND COALESCE(hidden,0)=0` → **exactly 1**.
- [ ] Send from the **web UI**, then **Telegram**, then the **Chrome panel**, all to the same bot. All three land in the same session id, with per-message `origin` badges.
- [ ] `POST /chat/stream` with `project_id` and **no** `session_id` → routes to the existing thread (not a new one).
- [ ] Unprojected chat still works: `POST /chat/stream` with neither → creates a standalone session as before.
- [ ] Coordinator master chat unaffected: still its own session, still archive-protected (`PATCH /sessions/{id}/archive` → 422).

### Teams must stay separate

This is the invariant that lets "one thread per bot" and "keep teams" coexist.

- [ ] Create a team with 2+ members. It appears under **Times**, not inside a bot.
- [ ] Open the lead bot: you get the bot's **solo** thread, not the team chat.
- [ ] `main_session_for_bot` never returns a session with a non-null `team`.
- [ ] A `mode=round` team still fans out one pass per member.

### History pagination

- [ ] `GET /sessions/{id}` → at most 200 messages, plus `has_more`, `oldest_seq`, `total_messages`.
- [ ] `GET /sessions/{id}?before_seq=<oldest_seq>` → the previous page; no overlap, no gap.
- [ ] `GET /sessions/{id}?limit=0` → full transcript (export path, and old tests).
- [ ] On a thread with >200 messages, a paged response is **byte-identical** to the matching slice of `limit=0`. Windowing happens *after* bot attribution on purpose — attribution looks backwards for the speaking bot, so slicing first would change what the first visible message says.
- [ ] `GET /sessions?limit=100` no longer returns thousands of project sessions (the hardcoded 9999 is gone).

### history_recall

- [ ] `action=search, scope=all` finds a message from an **archived** pre-migration chat, and `action=get` with its `part:`/`live:` ref returns it verbatim. **This is what makes "archive, don't delete" honest.**
- [ ] `scope=thread` returns only the current session. `scope=session` behaves identically (kept as an alias because the model was trained on it).
- [ ] `scope=bot` includes hidden sessions — run a workflow or let a calendar event fire for the bot, then search for something only that run said.
- [ ] **The cap fix:** in a thread with >8 matching messages, `search` with default `limit=8` returns **8 hits from the current thread**, not 4 plus 4 from elsewhere.
- [ ] `action=pinned`: pin 3 messages in the UI, then ask the agent what you pinned. It must list them.

### fork_session is gone

- [ ] `fork_session` is absent from the advertised tool schemas and from `tool_search` results.
- [ ] Ask the agent to fork — it should offer subagents or vault persistence instead, and must **not** claim to have created a chat.
- [ ] Drive context to the orange/red zone: `context_status` recommendations no longer mention `fork_session` and no longer suggest starting a new chat.

---

## 3. UI — all of this is UNVERIFIED

`npm run build` has never run against these changes. Expect to fix type errors.

### Build-risk checklist (look here first if `tsc` fails)

`tsconfig.json` sets `noUnusedLocals` **and** `noUnusedParameters`, so a prop
left behind after a removal is a hard error. I removed nine props from
`BotsListPanel` (`renamingId`, `renameValue`, `toVaultBusy`, `onContextMenu`,
`onMenuBtnClick`, `onTitleDoubleClick`, `onRenameChange`, `onRenameCommit`,
`onRenameCancel`) and the matching block from its caller in
`Sidebar/index.tsx`, and I deleted 14 modules. I checked by grep that every
remaining destructured prop is used and that nothing imports a deleted module,
but grep is not a compiler.

- [ ] `npm run build` passes.
- [ ] Deleted modules leave no dangling import: `CoordinatorBubble/`, `FlowStepper/`, `ProvidersSection/`, `DatabaseListPanel/`, `useCoordinatorBubbleStatus.ts`, `InsightsView.css`, `WorkflowViz.*`, `LiveActivityStrip.*`, `DataTableView/useDataTable.ts`, `WorkflowFlow/DebugPanel.tsx`, `WorkflowFlow/AddNode.tsx`, `SkillChipRow.*`, `ContextBar.*`, `AgentGraphView.css` — **4,930 LOC**. Note `DataTableView/useDataTableActions.ts` is a *different*, live file.

### Single chat, visually

- [ ] Sidebar bot rows have **no chevron**, **no chat count badge**, and cannot expand. One row = one conversation.
- [ ] There is no global **"New chat"** button in the sidebar. Import still works.
- [ ] Bot workspace: the tab is **"Thread"**, and the header button says **"Open thread"**.
- [ ] "Open thread" opens the existing transcript **immediately** — it must not flash an empty composer first. (That was the bug: falling through to the new-chat slot showed a blank chat until the first message revealed the real thread.)
- [ ] **Times** section still lists team chats with member handles and the `round` badge.
- [ ] Clicking a bot highlights that row; the chat takes over the main pane and the back strip returns to the workspace.

### Flows worth walking end to end

- [ ] Reload mid-turn → re-attach via `/turn/active` + `/turn/stream`, no duplicate rendering.
- [ ] Queue a message while a turn runs → chip appears, then injects at the next tool boundary.
- [ ] Answer a HITL **form** prompt → the turn resumes. (On iOS this is broken for a different reason — see `uplift-plan.md` WS6.)
- [ ] Switch all 4 themes × dark/light. Known issue: **672 hardcoded colors across 44 of 81 stylesheets** do not respond to the theme. Unchanged by this work; it is WS5.
- [ ] Mobile: the tab bar now has **Boards** (kanban was missing, so a main-nav view was unreachable except via the drawer).
- [ ] Apps → ER diagram renders **styled** (`DatabaseSchemaView.css` had no import).

### Known cosmetic debt left behind

Not worth the churn before WS5/WS7 delete the surrounding code:

- Orphaned CSS in `Sidebar.css` for `.sidebar-bot-chevron-btn`, `.sidebar-bot-sessions`, `.sidebar-bot-count`, `.sidebar-new-chat`.
- 47 orphaned `wf-debug-*` / `wf-add-menu-*` selectors in `WorkflowFlow.css` whose only consumers were the two deleted files.
- The `sidebar:newChat` i18n key is now unused in both locales.

---

## 4. Rollback

The migration only ever **sets a pointer** and **sets `archived = 1`**. It never
deletes a message, a session, or a row. To undo:

```sql
UPDATE sessions SET archived = 0 WHERE archived = 1;  -- or scope to one bot
UPDATE projects SET main_session_id = '';
```

Then revert the commit. Nothing in the data model is lost, which is exactly why
this archives instead of merging: `messages.seq` is a per-session key that at
least eight other things join on, and `messages_fts` is external-content FTS5
kept in sync by triggers — renumbering across sessions would corrupt both.
