
## 2026-09-04 — graphrag reindex failure (user-reported)
- **Pattern:** When refactoring label/type lookup maps consumed by NLP model output, enumerate the FULL label set from every model variant in play (en_core_web_sm AND pt_core_news_sm emit different labels — pt has MISC). Never use bare `MAP[label]` on model-produced labels; always `.get()` with a fallback.
- **Pattern:** Test the non-default language path: a change verified only against en CoreWeb silently broke the pt pipeline (the user's vault is largely Portuguese).
- **Pattern:** Long-running CLI commands must show progress (percent + running totals) from the first minute. Reuse existing streaming generators instead of the silent full-scan variant — "no output" reads as "frozen/failed" to users.

## 2026-09-20 — Chrome extension panel stopped opening after v0.2 (user-reported)
- **Pattern:** `chrome.sidePanel.open()` is user-gesture-gated and loses the gesture after ANY `await` in the same handler — never `await setOptions(...)` before `open(...)` in `action.onClicked`. Prefer `sidePanel.setPanelBehavior({openPanelOnActionClick: true})` and let Chrome open the panel natively; get per-tab instances by enabling tab-specific `setOptions({tabId})` for all tabs instead of calling `open()` yourself.
- **Pattern:** Don't swallow errors in UI-critical paths (`.catch(() => {})` on open made the failure silent). During iteration, log the catch to the SW console.
- **Pattern:** Idempotent-looking Chrome APIs (setOptions) can still disturb live UI — gate one-time sweeps with a `chrome.storage.session` flag instead of re-running them on every service-worker wake.

## 2026-09-20 — v0.3: per-tab panel visibility (user-reported "chat on all tabs")
- **Pattern:** Enabling per-tab side panel options on ALL tabs makes the panel visible everywhere once opened — per-tab `setOptions({tabId, enabled:false})` is what overrides the manifest global and hides the panel on a tab. Scope visibility by enabling only user-activated tabs (cookbook.sidepanel-site-specific is the canonical sample).
- **Pattern:** `sidePanel.open({tabId})` works even before that tab has per-tab options (falls back to the global path) — so the gesture-safe order is: call `open()` first/synchronously in the click handler, then `await setOptions` to convert the tab to its own instance.
- **Pattern:** `action.onClicked` + `openPanelOnActionClick: true` can double-fire (native toggle + own `open()`); track open state via `sidePanel.onOpened/onClosed` (Chrome 141+) and skip your own `open()` when already open, or the icon can never close the panel.
- **Pattern:** Guard optional-event APIs (`if (chrome.sidePanel.onOpened)`) at SW top level — a missing API throws at registration and kills the entire service worker.
- **Pattern:** `chrome.contextMenus.create()` is callback-style in MV3 — it does NOT return a promise, so `.catch()` on it throws ("catch is not a function"). Use the callback form with `() => void chrome.runtime.lastError` to swallow duplicate-id errors.

## 2026-09-20 — v0.4: first click didn't open; global panel leaked after reload (user-reported)
- **Pattern:** `sidePanel.open({tabId})` is REJECTED when the tab's per-panel options say `enabled:false` — you must `setOptions(tabId, enabled:true)` first, then open (retry). Keep a sync-first open() for the already-enabled case, then retry after enabling for fresh tabs.
- **Pattern:** Chrome clears per-tab sidePanel options when the extension is reloaded — a once-per-session flagged sweep goes stale. Heal instead: on every SW boot + `tabs.onActivated`/`onCreated`, compare `getOptions({tabId})` against policy and only write on mismatch (idempotent, no open-panel churn).
- **Pattern:** For "activated tab" state, always re-assert `setOptions` (getOptions can't distinguish tab-specific options from identical global defaults — a lost option would silently fall back to the shared global panel instance).

## 2026-09-20 — v0.5: global panel was the everywhere-leak (user-reported)
- **Pattern:** A manifest `side_panel.default_path` (global panel) follows the user across EVERY tab once opened — per-tab `enabled:false` did not reliably hide it. For tab-scoped panels, register NO global at all; per-tab `setOptions({tabId, enabled, path})` is then the only way a panel can exist, and per-tab panels don't leak across tabs.
- **Pattern:** `openPanelOnActionClick` + no global + no per-tab options = native click is a no-op on fresh tabs; the extension's own `onClicked` (enable → retry open) is the real activation path — gesture survives awaits in current Chrome (confirmed live).

## 2026-09-20 — v0.7: chat stopped opening after v0.6 (user-reported)
- **Pattern:** Making the click handler `async` pushed `sidePanel.open()` behind an `await` — reintroduced the v0.2 gesture bug through refactoring. Keep the open/toggle decision synchronous (in-memory state caches), and only touch storage in the async tail.
- **Pattern:** `storage.session` persists across *extension reloads* (only browser restart clears it) — stale `openTabs` + `activatedTabs` made every click take the invisible finishTab branch. Extension reload closes all panels anyway: clear open-state at SW boot.
- **Pattern:** Log gesture-path failures (`console.warn`) instead of `.catch(() => {})` — silent catches made this failure mode undiagnosable from the SW inspector.

## 2026-09-20 — v0.8: two clicks needed on fresh tabs (user-reported 3-click sequence)
- **Pattern (confirmed):** in `action.onClicked`, the user gesture does NOT survive `await`s — a retry `open()` after async work is rejected while a same-tick `open()` succeeds. 1-click open on un-enabled tabs: fire `setOptions({tabId, enabled:true})` **unawaited in the same synchronous block** right before `open()` — Chrome processes the IPC calls in submission order, so `open()` sees the enabled options without breaking the gesture chain.

## 2026-09-20 — model 400 regression: deleted [[models]] entry left default_model dangling
- **Pattern:** `DELETE /models` didn't clean `default_model`/`last_used_model`/role references — a dangling id then rides the adapter's fallback, which passed the QUALIFIED id (`provider/model`) upstream; gateways reject it. Deletes must clear/reassign references (now fixed), and the adapter fallback now strips a known `provider/` prefix to the bare upstream name.
- **Pattern:** NEVER let a test call `config_file.load()/save()` unmocked — `CONFIG_PATH` is a module constant pointing at the real `~/.nexus/config.toml`; a delete-model test silently replaced the user's models list. Monkeypatch `nexus.config_file.CONFIG_PATH` to tmp_path in any test that saves config.

## 2026-09-20 — v0.10: stale page context after in-tab navigation (user-reported wrong-video summary)
- **Pattern:** A per-tab session whose snapshot is taken only on the first message goes stale the moment the tab navigates (YouTube video → video). Track the snapshotted URL and re-extract on mismatch when sending — normalizing URLs (strip hash + `t`/`time_continue`) so seek-driven URL churn doesn't re-trigger.
- **Pattern:** The agent won't reach for the `page` tool on its own in panel sessions — it defaulted to the chrome-devtools/yt-dlp path via terminal (7 YOLO auto-approvals). Bake a standing instruction into the `<context>` preamble: "prefer the page tool over terminal/scraping for this tab."

## 2026-09-20 — v0.11: pointer-only context + agent-driven perception
- **Pattern (from Claude/Anthropic design):** browser agents perceive pages on demand (agent-driven reads, content scanned as untrusted data) — they don't stuff page text into user turns. Stuffing caused both stale answers (wrong video) and lazy behavior (model answering from history without re-reading). Preamble should carry a POINTER (url/title/excerpt/changed-flag) + tool steering; the model decides to read.
- **Pattern:** Video transcripts: prefer native caption-track extraction in the page (player API → json3 fetch, same-origin) over yt-dlp via terminal — no subprocess, no HITL approvals, works with the user's session.
- **Pattern:** Multi-tab agents need per-action tab targeting (substring match against the tab group), not just the active tab.

## 2026-09-20 — v0.12: read efficiency (cleaned extraction, targeted modes, cache)
- **Pattern:** Raw `innerText` spends the token budget on nav/footer/cookie noise. A DOM-walker cleaner (main-content root + noise-selector skip-list + block-aware line breaks) in the injected function costs nothing extra per read and makes both the excerpt and full reads higher-signal.
- **Pattern:** Give the agent *cheaper perception modes* (outline/links) so it can answer structural questions ("what sections does this page have?", "which links?") without paying for full text.
- **Pattern:** Repeated identical reads within one turn are wasted IPC + tokens — cache per (tabId, url, cap) with a short TTL (15s), invalidated on navigation; selector/mode reads stay uncached (they vary).

## 2026-09-20 — v0.12.1: injected funcs must be hermetic; empty timedtext; mode:"text"
- **Pattern:** `chrome.scripting.executeScript({func})` serializes the function ALONE — outer-scope constants/helpers (NOISE_SELECTOR, BLOCK_TAGS, pageOutline) do NOT travel and throw ReferenceError *in the page*, surfacing only as silent null results. Every injected function must be fully self-contained (constants inlined).
- **Pattern:** LLMs pass enum defaults explicitly — gate on the *semantic* default (`mode === undefined || mode === "text"`), not just absence, or the "explicit default" call takes the wrong branch.
- **Pattern:** YouTube `timedtext` fetches from extensions increasingly return HTTP 4xx with EMPTY body (missing trust/PoT tokens) — "Unexpected end of JSON input" is the signature. Fallback: drive the page's own transcript UI (expand description → click transcript button → poll `ytd-transcript-segment-renderer`) which needs no tokens. Always surface HTTP status + body length in the error.

## Voice mode v1 failure (user report: "doesn't respond")
- The scripted e2e test proved the pipeline, but the USER's first turn hit
  three stacked latency traps: cold whisper load (~33s), ack-LLM 400 +
  retries (thinking-disabled rejected by litellm proxy), and a
  thinking-model + tool-heavy turn that emits no reply text for minutes.
  Silence with no visual feedback = "broken".
- Rules: (1) test first-turn cold paths, not just warm scripted ones;
  (2) voice UX must show live progress (delta text, tool activity) during
  long turns — audio alone is not enough for thinking models; (3) ack-LLM
  calls get hard timeouts and instant-template fallback; (4) warm heavy
  models (whisper) at startup like piper voices.
- StrictMode double-mount poisoned VoiceMode: the unmount cleanup latched
  `closedRef=true`, so the remount's guards bailed and the overlay showed
  "Listening…" with a dead mic — nothing reached the server. Rule: any
  latch-style flag set in an effect cleanup MUST be re-armed at the top of
  the effect; and hooks that own media hardware need supersede/sequence
  guards (orphaned MediaRecorder = hot mic + dueling VAD loops).
- Diagnose "it doesn't work" from the server log BEFORE touching code:
  absence of uploads/POSTs instantly localizes the break to the client.

## Voice mode overlay → rejected by user, rolled back
- The user rejected the full-screen voice-mode overlay ("não tá nada
  bom") and asked to improve the EXISTING inline mic instead. Lesson:
  when a working flow exists, evolve it incrementally — don't introduce a
  parallel surface for the same job. New UI surfaces multiply failure
  modes (StrictMode mic races, autoplay policies, duplicate audio paths)
  before the core loop is even fast.
- Evidence worth carrying into the NEXT attempt (from daemon logs):
  cold whisper load ~33s; ack-LLM 400 (thinking-disabled rejected by the
  litellm proxy) with multi-second stalls; speculative 80-word ack
  diverges from the reply; thinking-model TTFT leaves long silent gaps.

## Daemon stale-code after backend changes (2026-09-21)
User reported the queue-then-inject feature "swallowed" a queued message.
Root cause: `nexus daemon` was still running the pre-change code (started
18:14; changes landed 19:58). New UI (queue path POSTs mid-turn) + old
backend (no enqueue branch) hit the old parallel-turn corruption — the
turn-1 final `replace_history` stomped the second message before it ever
persisted.
**Rule:** after changing anything under `agent/src`, restart
`uv run nexus daemon stop && uv run nexus daemon start` before treating a
live-session report as a code bug. Quick probe that the new code is live:
`curl -X DELETE localhost:18989/chat/x/queue/y` → new build answers
`{"reason":"not_queued"}`, old build answers `{"detail":"Not Found"}`.

## 2026-10-01 — voice mode garbled transcription + ws error
- **Streaming audio pipelines must pair every detector probability with the
  exact samples that produced it.** `SileroVAD` buffers sub-window leftovers
  between calls; the gateway re-sliced each WS message assuming
  window-aligned starts, inserting periodic glitches into utterance audio →
  Whisper hallucinated multilingual gibberish. Rule: the detector returns
  `(prob, window)` tuples; never re-slice the incoming chunk. Client now
  sends 1536-sample batches (3 exact windows) too. Regression test:
  `test_vad_feed_pairs_probs_with_exact_windows`.
- **After adding server routes, the running daemon is stale.** "voice
  websocket error" = handshake rejection from a server build without
  `/voice/stream`. Client error messages now say "restart the Nexus server".
  Mention restart whenever shipping new backend routes.

## 2026-10-01 (2) — garbled voice round 2: client-side resampling removed
- Symptom persisted after the alignment fix; Whisper kept hallucinating
  multilingual text. Proving order mattered: (1) real speech through the
  server chain → perfect transcript; (2) verbatim JS-resampler port → also
  perfect. But the user's browser hit a device/rate path the simulation
  couldn't reproduce (BT headsets can force odd context rates; rate
  mismatches scramble audio into hallucination fuel).
- Lesson: **don't resample audio in the browser when the server can do it.**
  Client now ships native-rate int16 + `?rate=`; the server owns a tested
  `StreamResampler`. Fragile DSP belongs where it's unit-testable.
- Lesson: **AudioWorklet nodes need a destination path to be pulled** —
  connect through a gain-0 sink to guarantee processing without monitoring.
- Verification trick that found the artifact: `say` + `afconvert` gives real
  speech fixtures; feeding them through the exact gateway chain (odd chunk
  sizes) localizes corruption server-vs-client without a live mic.

## 2026-10-01 (4) — voice mode rolled back by user
- After five capture-path iterations (JS resample → native-rate → mic-rate
  lock → WSTP n/a → MediaRecorder) the loop reached "mostly works" but not
  trustworthy-enough for daily use; user rolled the whole feature back.
- If voice mode is retried: MediaRecorder capture was the only path that
  produced clean bilingual audio on this machine; the WebAudio graph's
  track→graph resample is a device-state roulette (1.33x/2x speed, chop,
  digital silence). Start from MR + the dump/`hello` diagnostics, not from
  the worklet.
- Rollback itself: everything was uncommitted — `git checkout --` the
  touched files, delete the new dirs, restore config.toml BY HAND (daemon
  stopped), rebuild ui/dist, restart. Full-file rollback is painless ONLY
  because nothing was committed mid-feature; commit (or branch) earlier
  next time a feature spirals.

## 2026-10-04 — Scheduler reliability overhaul
- **Never let one background driver block a shared tick loop.** The
  heartbeat scheduler awaited every `check()` inline; one LLM sweep froze
  ALL scheduling (email routine, alarms, dream) for its whole duration —
  observed 20+ min live. Rule: drivers isolate (task + timeout +
  skip-if-running), long work detaches (`create_task` + in-flight flag).
- **SQLite must never live in a Syncthing-synced folder.** WAL + two
  machines corrupted heartbeat.db repeatedly (138 silent bootstrap
  failures; `.sync-conflict` copies of *.db everywhere). `.stignore`
  excludes `*.db*`; markdown-only sync is the invariant.
- **A silent `except: log` around bootstrap = scheduled downtime.** The
  heartbeat init failure path left the server running with zero
  scheduling and no retry until the next daemon restart. Bootstrap must
  self-heal (quarantine + recreate + background retry) and expose
  `degraded` status.
- **Driver state is JSON-persisted** — passing live objects (WorkflowStore)
  through heartbeat state is a design error that silently no-ops drivers
  (workflow schedule triggers never fired once in production). Inject
  refs via module-level setters at startup instead.
- Diagnose with runtime state, not just code: `heartbeat_state.last_check`
  frozen + fire log told the whole story in minutes (scheduler wedged at
  21:12, quarantined DB recreated, twins on the port).

## 2026-11-21 — LM Studio "2 requests" investigation (summarizer + model crosstalk)

- **When the user challenges a diagnosis ("verifica outra vez"), re-verify against runtime evidence, not code reading.** The first hypothesis (autotitle) was plausible from the code but wrong for the case: the chat pre-dated the turn and `default_model` wasn't even the LM Studio provider. The daemon log + sessions DB (messages, llm_errors, projects) gave the actual answer. Check the *preconditions* of the hypothesis (first-turn-only? right provider? right model column?) before presenting it as the cause.
- **Timestamps: logs are local time, SQLite `CURRENT_TIMESTAMP` is UTC** — a "no rows" query on the wrong window looks like absence of evidence. Align windows before concluding (EST here: log 00:26 = DB 05:26).
- **Shared singletons must not carry per-turn state**: `app.state.agent` is one Agent for every chat; `self._chosen_model` let a newly launched session hijack a concurrent turn's model at the next `choose_model` evaluation (glm turn silently continued on an LM Studio model → the "2 concurrent requests" the user saw). Fix: task-local ContextVar (`context.CHOSEN_MODEL`) with an UNSET sentinel; set at every turn entry.
- **`provider.chat` needs the upstream model name, not the registry id** — providers are built with `model=""`, so `model=None` raises "No model specified" locally and failures are silent (compaction degraded to hard_trim and elided 159 messages). Resolve ids → (provider, upstream) at call sites (`_resolve_provider`), and keep a suffix-first variant fallback in the summarizer.
- **Signature drift bites at the wiring point**: `model_resolver=_choose_model` passed a 1-arg callable into a zero-arg slot — unit tests (zero-arg fake) passed, the integration test caught it. Test the real wiring shape, not just the contract.
- **The options dialog can swallow the user's answer** — a substantive reply typed into a `question` tool option (or lost between dialogs) never reached the assistant, and the assistant answered a different question without noticing. Lesson: when the user's answer seems missing or off-topic ("vc leu meu texto?"), don't re-litigate the old thread — ask them to restate it in chat, and prefer free-form chat over the options dialog for design discussions with multiple open sub-questions.
- **Diagnóstico desafiado ⇒ reverificar o mecanismo, não o transcript (2ª ocorrência)**: chamei a descrição visual correta do Qwen de "alucinação" porque o transcript mostrava OCR "H" + breadcrumb — mas `prepare_messages`/`materialize_message` roda **a cada chamada de LLM**, não uma vez por turno. O probe disparado pelo próprio turno gravou o cache no meio do tool-loop (13:16:20), e a iteração 2 (13:16:27) re-materializou a história ORIGINAL (o breadcrumb é uma cópia; o `ContentPart` de imagem permanece) → imagem foi nativa e o modelo viu de verdade. Consequência de design: a janela de corrida do capability probe se cura dentro do próprio turno quando a iteração 1 produz ≥1 iteração extra (tool call); só turnos de resposta direta (1 iteração) esperam o turno seguinte.
- **Chat da web não passa por `launch_turn`** — a rota `/chat/stream` constrói o próprio `ChatTurnRunner` (chat_stream.py:469). Qualquer gancho "pré-turno" instrumentado só no `launch_turn` cobre Telegram/dispatches/coordinator mas **não a superfície principal**. Espelhar o gancho nos dois pontos (feito no capability probe).
- **`git stash` é proibido com agentes concorrentes no repo** — durante a remoção de Telegram/sweep, um `git stash`/`git stash pop` de verificação coincidiu com outro agente reescrevendo CLAUDE.md e quase reverteu edits dos dois lados (a janela do stash expôs o arquivo no estado HEAD e o pop dependeu de não haver escrita concorrente no intervalo). Para "testar em estado limpo", use `git worktree` ou compare contra `git show HEAD:<path>`; nunca stash em repo com escrita paralela.
