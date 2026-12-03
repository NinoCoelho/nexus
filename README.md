<p align="center">
  <img src="ui/public/images/nexus_banner_splash.png" alt="Nexus" width="320" />
</p>

<p align="center">
  <strong>A self-evolving single-agent platform — writes its own skills, manages a vault-native knowledge base, and runs entirely on your machine.</strong>
</p>

---

## Why Nexus?

- **Self-evolving skills** — the agent creates, edits, and deletes its own skills at runtime, guarded by a static security scanner that blocks credential exfil and destructive shell patterns.
- **Vault + kanban + graph** — a markdown knowledge base with FTS5 search, Obsidian-compatible kanban boards (with a vault-wide board picker in the sidebar), an iCal calendar, DuckDB datatables with cross-table refs, and a 3D backlink graph, all stored as plain `.md` files.
- **Per-folder knowledge graphs** — right-click any vault folder → "Visualize as graph" defines a folder-local ontology (with an optional LLM wizard) and indexes that subtree into a portable `.nexus-graph/` next to the data, isolated from the global GraphRAG.
- **Git-backed vault history (opt-in)** — flip on in Settings → Features and every vault write/delete/move commits into a private `~/.nexus/.vault-history` work-tree. Right-click any file or folder → "Undo last change" steps that path back one commit at a time.
- **Human-in-the-loop** — `ask_user` and `terminal` tools gate actions behind SSE approval dialogs; YOLO mode for unattended runs. Web Push delivers prompts when the tab is closed.
- **Public tunnel, no account** — `nexus tunnel start` exposes the server through a Cloudflare Quick Tunnel with an 8-character access code. No signup, no secrets in URLs.
- **Native iOS client** — a SwiftUI app that pairs by QR (`nexus pair`), connects over your tailnet (Tailscale), and gives you every bot's chats, human-in-the-loop prompts, the vault, push notifications, and a live view + remote control of each bot's browser.
- **Workflows** — visual flow-based automation with a React-flow graph editor, seven step types, five trigger types (webhook, schedule, fs_watch, event, manual), template autocomplete, and per-step run history.
- **Nexus in Chrome** — a side-panel extension that puts the agent on the page you're actually looking at: per-tab conversations, a color-coded tab group for shared context, and a `page` tool that lets the agent read, click, type, scroll, navigate, and pull YouTube transcripts natively from your real browser tab.
- **MCP integration** — connect to external MCP servers (stdio, HTTP, SSE) and use their tools natively, or expose Nexus tools to external hosts via server mode. One-box paste wizard in the Integrations tab makes setup trivial.
- **Dreaming** — scheduled background agent that consolidates memories, extracts cross-session insights, refines skills, and rehearses scenarios during idle time. Dream journal, manual triggers, and staged skill-suggestion review in the UI.
- **Packaged desktop apps** — ships as `Nexus.app` (macOS) and `Nexus.exe` (Windows) with a bundled CPython, dependencies, web UI, and pre-downloaded embedding/spaCy models so it runs offline on a fresh machine. Optionally rebuild with `--bundle-llm qwen-3b` to ship a Qwen2.5-3B model and skip the API-key requirement entirely.

---

## Quick Start

```bash
curl -fsSL https://raw.githubusercontent.com/NinoCoelho/nexus/main/install.sh | bash
```

Clones into `~/nexus`, installs [uv](https://docs.astral.sh/uv/) if missing, runs `uv sync` + `npm install`, and writes a default `~/.nexus/config.toml`.

Then:

```bash
nexus daemon start          # start the background server on port 18989
nexus chat                  # interactive TUI chat
```

Or open the web UI:

```bash
cd ~/nexus/ui && npm run dev   # http://localhost:1890
```

**API key**: set `OPENAI_API_KEY` (or `ANTHROPIC_API_KEY`, or any OpenAI-compatible key) before starting the daemon.

---

## Nexus in Chrome

A no-build Chrome extension that replicates the Claude-in-Chrome experience against your local Nexus server: click the toolbar icon on any tab to open a side-panel chat **bound to that tab** — one conversation per tab, hidden on every other tab, using the same themes, fonts, and markdown rendering as the main UI.

### Install (one time)

**From the desktop app** (Nexus.app / Nexus.exe — no terminal needed):

1. Launch the app (the server starts automatically), then open **http://localhost:18989/ext**
2. Click **Prepare extension files** — copies the bundled extension to `~/.nexus/chrome-extension`
3. Open `chrome://extensions`, enable **Developer mode**, click **Load unpacked**, and select that folder
4. Pin the Nexus icon. The page shows a live **"Extension connected ✓"** indicator once you're done.

**From a terminal install:**

```bash
nexus chrome install     # copies the extension to ~/.nexus/chrome-extension
                          # and opens the guided install page (http://localhost:18989/ext)
```

The guided page has copy buttons for every step and verifies the connection live. Either path works the same — the desktop app just does it from the browser.

No fixed-port assumption: the extension matches any `localhost` port and learns the actual one automatically the first time you open any Nexus-served page (the main UI or the install page). A manual port field appears in the panel if the server is ever unreachable.

Verify everything with:

```bash
nexus chrome doctor      # ✓ server · ✓ extension files · ✓ extension connected
```

### Using it

- **Click the toolbar icon** on a tab → the panel opens and the tab joins the purple **Nexus tab group**. Drag more tabs into the group to give the agent shared multi-tab context.
- **Click the icon again** (panel open) → the tab is ungrouped, the panel closes, and the conversation is finished. Server-side history is kept; the next click starts fresh.
- **Right-click** anywhere → "Open Nexus chat on this tab"; select text first and "Ask Nexus about this selection" opens the panel with the quote pre-filled in the composer; right-click a link for "Ask Nexus about this link".
- **Navigate within a tab** (new video, new article) → the panel detects the page change and tells the agent; the agent re-reads what it needs.
- The conversation context carries only a *pointer* (URL, title, changed-flag) — the agent fetches page content on demand, treating it as untrusted data.

### The `page` tool

In side-panel sessions the agent can act on your real browser tab:

| Action | What it does |
|--------|--------------|
| `read` | Cleaned main-content text (nav/footer noise stripped); `mode: outline` or `links` for cheap structural reads; `selector` for a raw element; `full: true` up to 40k chars |
| `transcript` | Native captions of the current video page (YouTube player caption tracks, with an automatic DOM transcript-panel fallback) — no yt-dlp needed |
| `click` / `type` | Click by CSS selector or visible text; fill inputs with native value-setters (React-safe) and optional Enter |
| `scroll` / `navigate` | Scroll by pixels; navigate the tab (asks first) |
| `js` | Evaluate JavaScript in the page (asks first) |
| `tab: "<substring>"` | Retarget any action at a *grouped* tab by URL/title substring |

`read`/`click`/`type`/`scroll`/`transcript` auto-execute and log an activity line; `navigate` and `js` show an **Allow/Deny** card. HITL `ask_user` prompts render in the panel like in the main UI.

---

## Desktop Apps

Download the prebuilt bundle for your OS from the [Releases page](https://github.com/NinoCoelho/nexus/releases):

- **macOS** (Apple Silicon) — `Nexus-macos-arm64.zip` → extract → drag `Nexus.app` to `/Applications`. Menu bar app with autostart and prefs.
- **Windows** (x64) — `Nexus-windows-x64.zip` → extract anywhere → double-click `Nexus.exe`. System-tray app with the same controls (Open / Restart / Show Access Token / Logs / Quit).

Both bundles ship a private CPython, all Python deps, the web UI, the bundled skills, and pre-downloaded embedding/spaCy models so the first launch works offline. You'll still need to set an API key (or rebuild from source with `--bundle-llm qwen-3b` to include a local model).

### Building from source

```bash
# macOS (run on macOS arm64)
bash packaging/build.sh                 # → dist/Nexus.app

# Windows (run on Windows in PowerShell 7+)
.\packaging\build.ps1                   # → dist\Nexus\ + dist\Nexus.zip
```

Tagged GitHub Releases are built automatically by `.github/workflows/release.yml`: publishing a release triggers parallel macOS and Windows runners that build their bundle and attach the zip as a release asset.

---

## iOS Client (tailnet)

A native SwiftUI app lives in [`ios/`](ios/README.md) — bots and chats with live streaming + HITL prompts, read-only vault, APNs push, and a live view of each bot's browser (CDP screencast) with optional remote control. It's built for **same-tailnet access**: your phone runs Tailscale, the server binds only its Tailscale IP, and the app authenticates with a QR-delivered pairing token.

```bash
# 1. Bind to the tailnet (once) — ~/.nexus/config.toml:
#    [server]
#    bind = "tailscale"
nexus daemon restart

# 2. Show the pairing QR (terminal or Settings → Native app pairing)
nexus pair

# Revoke paired devices at any time
nexus pair --rotate
```

The listener is unreachable from the LAN or public internet — only authenticated tailnet devices can connect, and they still need the token (fail-closed 401 without it). Transport encryption is WireGuard; the token handles authentication and revocation. Browser remote control is a separate opt-in (`[browser] remote_control = true`) — watching stays open to any paired client.

---

## Docker

Run the whole stack — backend + bundled UI — in a single container, with persistent state on a named volume.

```bash
# Build and start (uses your shell env for API keys, or a .env in this dir)
OPENAI_API_KEY=sk-... docker compose up -d --build

# Open the UI
open http://localhost:18989

# Tail logs
docker compose logs -f

# Stop (data persists)
docker compose down
```

The compose recipe binds the published port to **127.0.0.1 only** — the container is reachable from the host, never the LAN. To share remotely, start the Cloudflare Quick Tunnel from inside the container:

```bash
docker exec -it nexus nexus tunnel start
```

#### How auth works in Docker

Nexus's auth middleware bypasses authentication only for loopback clients. Inside a container, requests reaching the published port have a docker-bridge source IP, not loopback — so the image runs `uvicorn` on `127.0.0.1` inside the container and uses a small `socat` proxy to forward the published port to it. The Python server only ever sees loopback clients, and the existing security model works unchanged. No code modification, no access tokens to juggle.

#### Plain `docker run`

```bash
docker build -t nexus .
docker run -d --name nexus \
  -p 127.0.0.1:18989:18989 \
  -v nexus-data:/home/nexus/.nexus \
  -e OPENAI_API_KEY=sk-... \
  nexus
```

The named volume holds `~/.nexus/` — sessions, vault, skills, secrets, and the auto-downloaded `cloudflared` binary — so upgrading the image (`docker compose up -d --build`) preserves all state.

---

## Table of Contents

- [Overview](#overview)
- [Key Features](#key-features)
- [Nexus in Chrome](#nexus-in-chrome)
- [Architecture](#architecture)
  - [High-Level System Diagram](#high-level-system-diagram)
  - [Loom Integration](#loom-integration)
  - [Agent Loop](#agent-loop)
  - [Progressive Disclosure](#progressive-disclosure)
  - [Tool System](#tool-system)
  - [Vault & Knowledge Graph](#vault--knowledge-graph)
  - [Kanban, Calendar, DataTables, CSV](#kanban-calendar-datatables-csv)
  - [Calendar Triggers (Heartbeat)](#calendar-triggers-heartbeat)
  - [Dreaming (Background Agent)](#dreaming-background-agent)
  - [Workflows](#workflows)
  - [Human-in-the-Loop (HITL)](#human-in-the-loop-hitl)
- [Project Layout](#project-layout)
- [Getting Started](#getting-started)
- [CLI Reference](#cli-reference)
- [API Reference](#api-reference)
- [Configuration Guide](#configuration-guide)
- [License](#license)

---

## Overview

Nexus is a self-evolving agentic platform with a Python FastAPI backend and a React 19 + Vite frontend. The agent can create, edit, and delete its own skills at runtime; manage a markdown knowledge vault with FTS + GraphRAG; operate Obsidian-compatible kanban boards, an iCal-style calendar, and DuckDB-backed datatables; trigger turns from calendar events; interact with users through a human-in-the-loop approval system that streams via SSE and Web Push; and integrate with external tools via the Model Context Protocol (MCP) — both as a client (connecting to MCP servers) and a server (exposing Nexus tools to external hosts).

The agentic loop is powered by **Loom** — a reusable framework that provides the tool-calling iteration engine, LLM provider abstractions, session persistence, HITL broker, heartbeat drivers, GraphRAG memory, and error classification. Nexus layers on domain tools (vault, kanban, calendar, datatables, skill management, ontology), a rich web UI, TOML-based config, optional local LLMs (llama.cpp), public tunneling (Cloudflare Quick Tunnel, no account needed), and self-evolution.

```
┌─────────────────────────────────────────────────────────────────┐
│                         Nexus Platform                          │
│                                                                 │
│   ┌─────────────┐    ┌─────────────┐    ┌──────────────────┐    │
│   │  React UI   │◄──►│  FastAPI    │───►│  Loom Agent Loop │    │
│   │  (Vite)     │SSE │  Server     │    │  (Core Engine)   │    │
│   └─────────────┘    └──────┬──────┘    └───────┬──────────┘    │
│                             │                    │              │
│                    ┌────────▼─────────┐  ┌──────▼───────────┐   │
│                    │  Session Store   │  │  Tool Registry   │   │
│                    │  (SQLite WAL)    │  │  (20+ tools)     │   │
│                    └──────────────────┘  └──────┬───────────┘   │
│                                                 │               │
│      ┌─────────┬─────────┬─────────┬────────────┼──────────┬──────────┐    │
│      │         │         │         │            │          │          │    │
│  ┌───▼───┐ ┌───▼────┐ ┌──▼─────┐ ┌─▼────┐ ┌─────▼────┐ ┌───▼──┐ ┌───▼────┐ │
│  │ Vault │ │Kanban+ │ │Skills+ │ │HITL +│ │Local LLM │ │Tunnel│ │Workflow│ │
│  │GraphRAG│ │Calendar│ │ Guard │ │ Push │ │llama.cpp │ │tunnel│ │ Engine │ │
│  └───────┘ └────────┘ └───────┘ └──────┘ └──────────┘ └──────┘ └────────┘ │
└─────────────────────────────────────────────────────────────────┘
```

## Key Features

| Feature | Description |
|---------|-------------|
| **Self-Evolving Agent** | Creates/edits/patches/deletes its own skills at runtime via `skill_manage`, with regex security guard + rollback |
| **Progressive Disclosure** | System prompt carries only skill names + descriptions; full bodies load on demand to keep tokens lean |
| **Sub-Agent Fan-Out** | `spawn_subagents` runs N agent loops in parallel with fresh contexts; recursion is bounded |
| **Persistent User Identity** | Loom `USER.md` is injected into the system prompt every turn; agent-edited via the `edit_profile` tool (permission-gated) |
| **Chat Slash Commands** | `/compact`, `/clear`, `/title`, `/usage`, `/help` — local-only fast paths handled before the LLM call |
| **Context Management** | Header dropdown showing live context usage (color-coded zone), token breakdown by role, per-tool stats, and three compaction strategies (auto / summarize / aggressive). Mid-turn auto-compaction at 80%+ usage. Cross-turn cumulative budget tracking with per-tool call limits and hard tool stop |
| **Output Token Caps** | Per-model `max_output_tokens` with `[agent].default_max_output_tokens` fallback |
| **Multi-Provider LLMs** | Any OpenAI-compatible endpoint (OpenAI, Together, OpenRouter, Groq, vLLM) plus native Anthropic and local Ollama / llama.cpp |
| **Bundled Local LLM** | Ship-and-run Qwen2.5-3B-Instruct via llama.cpp; UI for searching / downloading / activating Hugging Face GGUFs. Fresh installs (and the macOS `.app`) auto-seed a default demo model so the agent works out of the box |
| **Reasoning Stream** | Streams `thinking` events from reasoning-capable models into a collapsible block above each assistant turn |
| **Vault Knowledge Base** | Markdown files + FTS5 search + tag index + backlinks graph + GraphRAG semantic recall |
| **3D Knowledge Graph** | Force-directed 3D / 2D vault graph with scoped views (file / folder / agent / sessions). Configurable display settings (node size, link distance, particle speed, etc.) persisted in localStorage |
| **Kanban Boards** | Vault-native (`kanban-plugin: basic`) — boards are markdown files; cards can dispatch chat sessions. Top-level **Kanban** view in the sidebar lists every board across the vault for fast switching |
| **Calendar** | Vault-native iCal-style events with RRULE recurrence, MonthGrid + WeekGrid views, RepeatPicker |
| **Calendar Triggers** | Heartbeat driver fires events on schedule into agent turns; supports single-shot and intra-day fire windows |
| **DataTables + CSV** | DuckDB-backed analytics tools and a CSV editor for tabular vault content. Ref columns infer a natural primary key when unset and open a popup preview of the referenced row on click |
| **Ontology Tool** | Agent-managed entity/relation schema for GraphRAG over the vault |
| **Per-Folder Knowledge Graphs** | Right-click a vault folder → "Visualize as graph" to define a folder-local ontology (optional LLM wizard samples files + asks disambiguation questions). Each open folder becomes a sub-tab in Knowledge mode with Reindex / Edit-ontology controls and a stale-files banner; the index lives in a hidden `.nexus-graph/` inside the folder so it travels with the data |
| **Vault History (opt-in)** | When enabled, every vault mutation (write/delete/move) commits into a private git work-tree at `~/.nexus/.vault-history`. Right-click → "Undo last change" steps a single file or whole folder back one commit; a per-path cursor keeps consecutive undos walking backwards |
| **Human-in-the-Loop** | `ask_user` (confirm/choice/text) and `terminal` (shell) gated by SSE approval dialogs; YOLO mode for unattended runs |
| **Nexus in Chrome** | Side-panel extension bound per tab: one conversation per tab, purple tab-group for shared multi-tab context, main-UI look & feel (markdown, thinking blocks, HITL cards), auto port discovery |
| **Page Tool** | Agent acts on the user's real browser tab — cleaned reads, outline/links modes, native YouTube transcripts, click/type/scroll, grouped-tab targeting; `navigate`/`js` behind Allow/Deny cards |
| **Web Push** | Background push notifications for HITL prompts when the tab is closed (VAPID) |
| **Public Tunnel** | One-click Cloudflare Quick Tunnel (no signup) with a login-form flow (URL + 8-char access code) — no secrets in URLs/logs; access code is single-use per activation (burned after first device redeems) |
| **Read-Only Share Links** | Publish a session as a read-only public link with a generated token |
| **Audio Transcription** | Local or remote transcription with live waveform + cancel UI |
| **Backup / Restore** | `nexus backup create` and `restore` for the entire `~/.nexus/` data directory |
| **In-Chat Search + Pins** | Cmd+Shift+F across the active session; pin assistant turns to a sidebar bookmarks list |
| **Edit User Messages** | Pencil-affordance on user turns rewinds + re-runs the conversation from that point |
| **Daemon Mode** | Background process with PID/log management and systemd / launchd / NSSM service installers |
| **Desktop Apps** | Packaged `Nexus.app` (macOS, menu bar) + `Nexus.exe` (Windows, system tray) — same bundled CPython + UI + models, autostart prefs, loopback-only bind; remote access via `nexus tunnel`. Tagged releases are built and attached automatically by `.github/workflows/release.yml`. |
| **Mobile-Friendly** | Capacitor-friendly responsive layout; iOS Xcode project scaffolding included |
| **One-Line Install** | `curl … | bash` clones, installs uv + deps, and writes a default config |
| **Docker Image** | Single multi-stage `Dockerfile` + `docker-compose.yml` — backend + bundled UI on one port, persistent state on a named volume, loopback auth model preserved via an internal `socat` proxy |
| **Skills From Git** | `nexus skills install <git-url-or-path>` |
| **ACP Bridge** | Optional Agent Communication Protocol over WebSocket with Ed25519 device auth |
| **Cookie Import (CDP)** | Cookies are read straight off a managed Chrome over the DevTools Protocol and written to `~/.nexus/cookies/` for authenticated scraping — no separate extension to install |
| **MCP Integration** | Client mode connects to external MCP servers (stdio / HTTP / SSE), discovers tools, and registers them in the live ToolRegistry. Server mode exposes Nexus tools to external hosts via Streamable HTTP bridge. Sampling and elicitation bridges let MCP servers request LLM completions and user input. Integrations Tab with one-box paste wizard for easy setup |
| **MCP Apps** | Sandboxed iframes render interactive HTML from MCP servers inline in chat. Three built-in `ui://nexus/*` resources render kanban boards, dashboard chart widgets, and data tables as self-contained HTML pages inside `McpAppSandbox` |
| **Inline Visual Tools** | `show_kanban`, `show_dashboard_widget`, and `show_data_table` tools return `ui://nexus/*` resource URIs that the UI intercepts and renders as MCP App iframes — rich visuals without bloating the text response |
| **Vault Import Wizard** | Drag-and-drop zip, folder, or individual files onto the vault tree. Auto-detects ChatGPT / Claude / Gemini conversation exports (by JSON structure) and converts to per-conversation markdown. Optional LLM processing per file. CSV → DuckDB data-table app promotion. SSE-streamed progress. Large files (>1 MiB) use byte-safe writes |
| **Skill Wizard** | Multi-step guided wizard for non-technical users: describe a capability → LLM discovers matching skills → configure API keys → plan and refine → agentic synthesis builds the skill. Background tracker shows toast on completion |
| **Running Tasks** | In-memory job tracker for subagents, background jobs, and dreams with `job_started` / `job_done` SSE events. Global UI indicator with kill support (`GET /jobs`, `POST /jobs/{id}/kill`) |
| **LaTeX / KaTeX** | Inline (`$...$`) and display (`$$...$$`) math rendering in MarkdownView via `remark-math` + `rehype-katex` |
| **Per-Skill Venvs** | Skills can declare Python dependencies in `SKILL.toml`; Nexus creates isolated venvs per skill with managed dependencies, so skill installs never pollute the global environment |
| **Dreaming** | Scheduled background agent consolidates memories, extracts insights, refines skills, rehearses scenarios. Four-phase cycle (consolidation → insight → skill refinement → rehearsal) with progressive depth, token budget, and a Dream Journal UI |
| **Workflows** | Visual flow-based automation engine. Define multi-step workflows as vault markdown with `workflow-plugin: basic` frontmatter. Seven step types (tool call, agent session, MCP call, HTTP request, condition, transform, delay), five trigger types (webhook, schedule, fs_watch, event, manual). React-flow graph editor with drag-and-drop, template autocomplete (`{{steps.slug.result}}`), schema-driven parameter fields, interactive step inspector with live execution, and per-step run history |

---

## Architecture

### High-Level System Diagram

```mermaid
graph TB
    subgraph "Frontend"
        UI["Web UI (port 1890)"]
        APP["Nexus.app (macOS bundle)"]
        MOB["Mobile (Capacitor / iOS)"]
        CLI["CLI / TUI"]
    end

    subgraph "Backend (FastAPI :18989)"
        API["FastAPI Server"]
        SSE_T["SSE: /chat/stream (per-turn)"]
        SSE_E["SSE: /chat/{sid}/events (session)"]
        PUSH["Web Push (VAPID)"]
        TUN["Tunnel Manager (cloudflared)"]
    end

    subgraph "Agent Core"
        LOOP["Nexus Agent (façade over Loom)"]
        BRIDGE["Loom Bridge (type adapters)"]
        LOOM["Loom Agent Loop"]
        TOOLS["Tool Registry (20+ tools)"]
        HB["Heartbeat Drivers (calendar)"]
    end

    subgraph "LLM Providers"
        OAI["OpenAI-Compatible"]
        ANT["Anthropic"]
        OLL["Ollama / vLLM"]
        LLAMA["Local llama.cpp"]
    end

    subgraph "Persistence"
        VAULT["Vault ~/.nexus/vault/"]
        SKILLS["Skills ~/.nexus/skills/"]
        SESSIONS["Sessions DB (SQLite WAL)"]
        GRAPHRAG["GraphRAG store"]
        CONFIG["~/.nexus/config.toml"]
    end

    UI -->|"HTTP + SSE"| API
    APP --> UI
    MOB --> API
    CLI --> API
    API --> SSE_T
    API --> SSE_E
    API --> PUSH
    API --> TUN
    API --> LOOP
    LOOP --> BRIDGE --> LOOM --> TOOLS
    HB --> LOOP
    LOOM --> OAI & ANT & OLL & LLAMA
    TOOLS --> VAULT & SKILLS & GRAPHRAG
    API --> SESSIONS
    LOOP --> CONFIG
```

### Loom Integration

Nexus depends on **Loom** as a local editable path:

```toml
# agent/pyproject.toml
[tool.uv.sources]
loom = { path = "../../loom", editable = true }
```

Both repos live side by side:

```
<parent>/
  loom/    # git@github.com:NinoCoelho/loom.git
  nexus/   # this repo
```

Nexus does **not** use Loom's built-in server. It composes Loom via a façade + adapter pattern in `agent/src/nexus/agent/_loom_bridge/`:

| Loom Module | Nexus Usage |
|---|---|
| `loom.loop.Agent, AgentConfig` | Core tool-call loop, retry, streaming |
| `loom.tools.base.ToolHandler, ToolResult` | Base for tool adapters |
| `loom.tools.registry.ToolRegistry` | Tool dispatch |
| `loom.hitl.HitlBroker, HitlEvent` | Session-scoped HITL Future registry + pub/sub |
| `loom.heartbeat.HeartbeatDriver` | Calendar trigger driver |
| `loom.store.session.SessionStore` | SQLite session persistence |
| `loom.store.memory.MemoryStore` | BM25 + salience memory recall |
| `loom.acp.AcpConfig, call_agent` | Agent Communication Protocol |
| `loom.errors.*` | 7-stage error classification |
| `loom.types.*` | `Role`, `ToolSpec`, `Usage`, `ChatMessage`, stream events |
| `loom.search.WebSearchTool` | DDGS / Brave / Tavily web search |

The bridge resolves two type divergences:

| Concern | Nexus | Loom | Bridge Solution |
|---|---|---|---|
| `ToolCall.arguments` | `dict` | JSON `str` | `LoomProviderAdapter` converts at boundary |
| `ChatResponse` shape | flat | wrapped (`message=ChatMessage(...)`) | `LoomProviderAdapter` wraps/unwraps |

### Agent Loop

`agent/src/nexus/agent/loop/` is a façade over `loom.loop.Agent` that preserves the Nexus external API. Each turn:

```mermaid
sequenceDiagram
    participant U as User / UI
    participant S as FastAPI
    participant A as Nexus Agent
    participant L as Loom Agent
    participant P as LLM Provider
    participant T as Tool Registry

    U->>S: POST /chat/stream
    S->>A: run_turn_stream(message, history)
    A->>A: before_llm_call hook (rebuild prompt)
    A->>L: run_turn_stream()

    loop Tool-Calling Loop (max 32)
        L->>P: chat_stream(messages, tools)
        P-->>L: SSE deltas (content, thinking, tool_calls)
        L-->>S: delta + thinking events

        alt Tool calls
            L->>T: dispatch(name, args)
            T-->>L: ToolResult
            L-->>S: tool_exec events
            L->>A: rebuild prompt
        else Stop
            L-->>A: DoneEvent
        end
    end

    A-->>S: done / error
    S-->>U: SSE complete
```

- **`before_llm_call` hook**: Rebuilds the system prompt every iteration so skill list + memory + ontology are always current.
- **Reasoning stream**: `thinking` events from reasoning-capable models render in a collapsible reasoning block on each assistant turn.
- **Max iterations**: 32 by default; configurable.
- **Streaming**: `run_turn_stream()` translates Loom Pydantic stream events into lightweight dict-based SSE events for the UI.

### Progressive Disclosure

```mermaid
graph LR
    subgraph "System Prompt (every turn)"
        ID["Identity Block"]
        CTX["Session Context"]
        SD["Skill Names + Descriptions Only"]
        MEM["Vault Memory Summary"]
        ONTO["Ontology Summary"]
    end

    subgraph "On-Demand"
        SV["skill_view → full SKILL.md"]
    end

    ID --> SD
    CTX --> SD
    MEM --> SD
    ONTO --> SD
    SD -->|"agent decides"| SV
```

The agent only pays the token cost of a full skill body when it actively decides to use the skill.

### Tool System

Tools are registered into Loom's `ToolRegistry` via `_loom_bridge/registry.py`:

```mermaid
graph TB
    REG["Loom ToolRegistry"]

    subgraph "Knowledge"
        VL["vault_list / read / write / search / tags / backlinks"]
        VSEM["vault_semantic_search (GraphRAG)"]
        ONT["ontology_manage"]
    end

    subgraph "Boards & Schedules"
        KM["kanban_manage"]
        KQ["kanban_query"]
        DC["dispatch_card"]
        CAL["calendar_manage"]
    end

    subgraph "Tabular"
        DT["datatable_manage"]
        CSV["csv_tool"]
        VIS["visualize_table"]
    end

    subgraph "Skills & Identity"
        SL["skills_list"]
        SV["skill_view"]
        SM["skill_manage (create/edit/patch/delete)"]
        NKB["nexus_kb_search (BM25 over self-docs)"]
        EP["edit_profile (USER.md, permission-gated)"]
    end

    subgraph "Memory"
        MR["memory_read"]
        MW["memory_write"]
    end

    subgraph "Orchestration"
        SUB["spawn_subagents (parallel fan-out)"]
    end

    subgraph "Visual (MCP Apps)"
        SK["show_kanban"]
        SDW["show_dashboard_widget"]
        SDT["show_data_table"]
    end

    subgraph "External"
        HTTP["http_call"]
        WEB["web_search (DDGS / Brave / Tavily)"]
        SCR["web_scrape (Playwright + cookie store, optional)"]
        ACP["acp_call (optional)"]
    end

    subgraph "HITL"
        ASK["ask_user (confirm/choice/text)"]
        TERM["terminal (shell)"]
    end

    REG --> VL & VSEM & ONT
    REG --> KM & KQ & DC & CAL
    REG --> DT & CSV & VIS
    REG --> SL & SV & SM & NKB & EP
    REG --> MR & MW
    REG --> SUB
    REG --> HTTP & WEB & SCR & ACP
    REG --> SK & SDW & SDT
    REG --> ASK & TERM

    style REG fill:#1a1a2e,color:#fff
```

Each tool is wrapped in a `_SimpleToolHandler` that adapts sync/async callables to Loom's `ToolHandler` ABC. HITL tools use late-binding via a mutable `AgentHandlers` container so the server can wire them after construction. `acp_call` is registered only when an ACP gateway is configured. `web_search` is registered only when at least one provider is enabled in config; `web_scrape` only when `[scrape].enabled` is true. `spawn_subagents` resolves its runner through the same late-binding mechanism, and recursion is bounded by `SUBAGENT_DEPTH` so spawned children cannot themselves spawn.

A small dispatch wrapper auto-redirects tool calls whose name matches a known skill (with hyphen/underscore tolerance) into `skill_view` — smaller models routinely emit a tool call to a skill name as if it were a tool, and this stops the turn from being wasted on `Unknown tool`.

### Vault & Knowledge Graph

The vault (`~/.nexus/vault/`) is a folder of markdown files with rich indexing:

```mermaid
graph TB
    FILES["Markdown Files (.md + YAML frontmatter)"]
    FTS["FTS5 Search Index (vault_index.sqlite)"]
    META["Tag + Backlink Index (vault_meta.sqlite)"]
    GRAG["GraphRAG Store (entities + relations + embeddings)"]
    GRAPH["Backlink Graph (nodes + edges + orphans)"]
    TAGS["Tag Cloud"]
    SEARCH["Full-Text Search (BM25 + snippets)"]
    SEM["Semantic Recall"]

    FILES -->|"index on write"| FTS
    FILES -->|"index on write"| META
    FILES -->|"index on write"| GRAG
    META --> GRAPH
    META --> TAGS
    FTS --> SEARCH
    GRAG --> SEM
```

- Atomic writes (`tempfile.mkstemp` + `os.replace`).
- Path-traversal protection via `_safe_resolve()`.
- 1 MiB file size limit.
- Tag extraction from frontmatter `tags:` and body `#hashtags` (code blocks excluded).
- Backlink extraction from markdown links and bare path mentions.
- 3D / 2D unified graph view with scoped subgraphs (file / folder / agent / session).
- Per-folder graphs live alongside the global GraphRAG: each opened folder gets its own ontology + index inside a hidden `.nexus-graph/` next to the data, so a folder is portable and can be re-indexed in isolation. The Knowledge view exposes one sub-tab per open folder with Reindex / Edit-ontology controls and a stale-files banner driven by mtime drift.

### Kanban, Calendar, DataTables, CSV

The vault is more than markdown — Nexus parses several frontmatter shapes to power richer views, all stored as plain `.md` files:

| View | Frontmatter trigger | Notes |
|---|---|---|
| **Kanban** | `kanban-plugin: basic` | Obsidian-compatible. Lanes = `## H2`, cards = `### H3` with `<!-- nx:id=<uuid> -->`. Cards can dispatch chat sessions and link the session id back. Right-click context menu: Open in chat, View Activity, Cancel/Retry, Move to lane submenu, Delete. |
| **Calendar** | `nx-calendar: true` events under a calendar root | iCal RRULE recurrence; MonthGrid + WeekGrid; EventModal + RepeatPicker UI. |
| **DataTable** | `nx-datatable: true` | DuckDB-backed CRUD with column types, filters, and inline cell editing. |
| **CSV** | file extension `.csv` | First-class editor inside `VaultEditorPanel`. |

The `dispatch_card` and `kanban_query` tools let the agent operate on boards directly. `calendar_manage` reads/writes events. `datatable_manage` and `csv_tool` mutate tabular data; `visualize_table` produces charts.

### Calendar Triggers (Heartbeat)

`agent/src/nexus/heartbeat_drivers/calendar_trigger/` is a Loom `HeartbeatDriver` that scans the vault every minute and dispatches events whose start time has arrived:

- **Single-shot**: `scheduled → triggered → done`. RRULE recurrences re-fire on each occurrence; only `cancelled` opts out. Per-occurrence dedup via a `fired_events` state map.
- **Intra-day fire window**: `all_day=true` + `fire_from` + `fire_to` + `fire_every_min` repeats inside a local time window without flipping status.
- Fired events flow through the same vault-dispatch pipeline as kanban cards, so the spawned session id is stamped back into the markdown atomically.

#### Calendar Alarms

When a calendar event's start time approaches, the system creates a ringing alarm persisted in `alarm_store.py` (SQLite-backed, per-occurrence). The UI receives `calendar_alarm` SSE events and renders a stack of alarm cards (`AlarmNotification.tsx`) with:

- Event title, countdown timer (ticking live), start time, calendar name.
- Overdue styling when countdown hits zero.
- Actions: Snooze 5m / 15m, Open (navigate to calendar file), Dismiss.

API endpoints for alarm management: `GET /vault/calendar/alarms`, `POST …/alarm/ack`, `POST …/alarm/snooze`.

### Dreaming (Background Agent)

A scheduled background agent — the agent's "subconscious" — runs during idle periods to consolidate memories, surface cross-session insights, refine skills, and rehearse scenarios.

```mermaid
graph TB
    subgraph "Dream Cycle"
        SCHED["HeartbeatScheduler (60s tick)"]
        ENGINE["Dream Engine"]
        P1["Phase 1: Consolidation"]
        P2["Phase 2: Insight Extraction"]
        P3["Phase 3: Skill Refinement"]
        P4["Phase 4: Scenario Rehearsal"]
        JOURNAL["Dream Journal (vault/dreams/)"]
    end

    subgraph "Shared State"
        VAULT["Vault + Memory"]
        SKILLS["Skills"]
        SESSIONS["Sessions DB"]
    end

    subgraph "UI"
        DVIEW["Dream View (Status / Journal / Suggestions / History)"]
    end

    SCHED --> ENGINE
    ENGINE --> P1 --> P2 --> P3 --> P4
    P1 & P2 & P3 & P4 --> JOURNAL
    P1 --> VAULT
    P2 --> VAULT
    P3 --> SKILLS
    P4 --> VAULT
    ENGINE --> SESSIONS
    ENGINE --> DVIEW
```

**Four-phase cycle** (progressive depth):

| Phase | Depth | What it does |
|---|---|---|
| **Consolidation** | light (always) | Reads memory notes + recent vault files, deduplicates, resolves contradictions, converts relative dates |
| **Insight Extraction** | medium+ | Analyzes cross-session patterns, recurring themes, user preferences → writes insight notes |
| **Skill Refinement** | deep | Identifies repeated multi-step workflows not covered by existing skills → drafts skill suggestions |
| **Scenario Rehearsal** | deep | Pre-computes context for likely future tasks → caches speculative notes (24h expiry) |

**Key safety mechanisms:**

- **Concurrency lock** — only one dream runs at a time.
- **Token budget** — daily spend limit with graceful degradation (phases skip as budget depletes).
- **Guard rails** — all writes go through existing vault + skill guard infrastructure.
- **Skill suggestions** — staged for user review, not auto-created.
- **Kill switch** — hard timeout via `max_duration_seconds`.

**Dream Journal:** every run writes a structured entry to `vault/dreams/YYYY-MM-DD.md` with phases run, token spend, duration, and results.

**Prompt builder integration:** `_memory_summary()` includes "Recent Dream Insights" so the waking agent naturally references dream output.

### Workflows

`agent/src/nexus/workflows/` implements a visual flow-based automation engine. Workflow definitions are stored as vault markdown files with `workflow-plugin: basic` frontmatter (consistent with kanban/calendar — no separate store).

```mermaid
graph TB
    subgraph "Triggers"
        WH["Webhook"]
        CRON["Schedule (cron)"]
        FSW["FS Watch (watchdog)"]
        EVT["Event Bus"]
        MAN["Manual"]
    end

    subgraph "Step Types"
        TC["tool_call — call a registered tool"]
        AS["agent_session — run an LLM chat"]
        MC["mcp_call — call an MCP server tool"]
        HR["http_request — HTTP with auth"]
        COND["condition — branch (then/else)"]
        XFORM["transform — template / LLM / script"]
        DLY["delay — async sleep"]
    end

    subgraph "Engine"
        ENG["Workflow Engine"]
        TPL["Template Resolver ({{steps.slug...}})"]
        RETRY["Retry Logic"]
        HIST["Run History (SQLite)"]
    end

    subgraph "UI"
        EDITOR["React-flow Graph Editor"]
        INSPECTOR["Step Inspector"]
        PALETTE["Palette (drag-and-drop)"]
        RUNS["Run History Panel"]
    end

    WH & CRON & FSW & EVT & MAN --> ENG
    ENG --> TC & AS & MC & HR & COND & XFORM & DLY
    TC & AS & MC & HR & XFORM --> TPL
    ENG --> RETRY --> HIST
    EDITOR --> PALETTE
    EDITOR --> INSPECTOR
    HIST --> RUNS
```

**Step types:**

| Type | Description |
|---|---|
| `tool_call` | Calls a registered Loom tool by name. Schema-driven parameter fields in the UI. |
| `agent_session` | Creates a real chat session with an LLM. Supports text and JSON output formats with optional schema templates. |
| `mcp_call` | Calls a tool on a connected MCP server via `McpManager`. |
| `http_request` | HTTP call with auth support (API key bearer/header/query, basic auth, OAuth 2.0, custom headers). Credentials resolved at runtime via `secrets.resolve()`. |
| `condition` | Evaluates an expression, branches to `then_step` or `else_step`. |
| `transform` | Three modes: `template` (standard `{{...}}` substitution), `llm` (LLM transform without tools/reasoning), `script` (Python `exec()` with `data` variable). |
| `delay` | Async sleep between steps. |

**Triggers:** Five trigger types, each with its own driver. Webhook triggers generate tokens and receive at `POST /workflow/trigger/{token}`. Schedule triggers use cron-based heartbeat drivers. FS watch uses `watchdog`. Event triggers subscribe to the internal event bus. Manual triggers are user-initiated.

**Template system:** Steps reference outputs from previous steps via `{{steps.mySlug.result}}` syntax. The UI provides a `TemplateInput` component with autocomplete (Tab to accept) for drag-and-drop step output references across all config fields.

**Run history:** Separate SQLite at `~/.nexus/workflow_runs.sqlite` tracks run state and per-step outputs. SSE events (`workflow.run_completed`) published via the global event bus.

### Human-in-the-Loop (HITL)

Two SSE channels per session:

```mermaid
sequenceDiagram
    participant A as Agent
    participant B as HitlBroker
    participant SSE as SSE Channel
    participant UI as UI (or Push)
    participant S as Server

    A->>B: ask_user("Confirm delete?")
    B->>B: Park on asyncio.Future
    B->>SSE: publish(user_request)
    SSE->>UI: ApprovalDialog (or Web Push)

    alt Approves
        UI->>S: POST /chat/{sid}/hitl/{rid}/answer
        S->>B: resolve_pending(answer)
        B->>A: Future resolves
    else Timeout
        B->>A: TIMEOUT_SENTINEL
    else YOLO
        B->>B: auto-approve confirms
        SSE->>UI: user_request_auto
    end
```

1. **Per-turn SSE** (`POST /chat/stream`): `delta`, `thinking`, `tool`, `done`, `limit_reached`, `error`.
2. **Session-scoped SSE** (`GET /chat/{sid}/events`): persistent channel for `user_request`, `user_request_auto`, `user_request_cancelled`. The UI opens this *before* the first POST using a client-generated `pendingSessionId`, so dialogs never miss events.

`/chat/{sid}/pending` lets a reloaded tab recover the in-flight question.

### Web Push Notifications

For mobile and closed-tab scenarios, Nexus also delivers HITL prompts as Web Push:

- Server exposes a VAPID public key via `/vapid-public-key`.
- Client subscribes via `/subscribe` (service worker registers the push manager).
- HITL events publish to the subscription, so the user sees a system notification even when the tab is in the background or the device is locked.

### Skill System & Self-Evolution

```mermaid
graph TB
    subgraph "Lifecycle"
        CREATE["create"]
        EDIT["edit (full replace)"]
        PATCH["patch (find/replace)"]
        DELETE["delete"]
        FILES["write_file (auxiliary)"]
        INSTALL["nexus skills install <git-url>"]
    end

    subgraph "Storage (~/.nexus/skills/)"
        SKDIR["my-skill/<br/>├── SKILL.md<br/>├── .meta.json<br/>├── references/<br/>├── templates/<br/>└── scripts/"]
    end

    subgraph "Trust Tiers"
        BUILTIN["builtin (bundled, seeded on first run)"]
        USER["user (CLI / git install)"]
        AGENT["agent (created by the loop)"]
    end

    CREATE & EDIT & PATCH & DELETE & FILES & INSTALL --> SKDIR
    SKDIR --> BUILTIN & USER & AGENT
```

Skills are markdown with YAML frontmatter:

```markdown
---
name: my-skill
description: Does something useful
---

# Instructions for the agent...
```

Every agent-authored write passes through `skills/guard.py`:

```mermaid
graph LR
    WRITE["Skill Write"] --> SCAN["Guard (regex)"]
    SCAN -->|safe| ALLOW["Allow"]
    SCAN -->|caution| WARN["Allow + log"]
    SCAN -->|dangerous| BLOCK["Block + rollback"]

    style BLOCK fill:#c0392b,color:#fff
    style WARN fill:#f39c12,color:#000
    style ALLOW fill:#27ae60,color:#fff
```

- **Dangerous** (block): credential exfil (`curl $TOKEN`, `.ssh/`, `.aws/`, `base64 + env`), destructive shell (`rm -rf /`, `dd`, `mkfs`), prompt injection.
- **Caution** (allow + log): persistence (`cron`, `launchd`, `systemd`, `.bashrc`).

### Identity & User Profile

Loom owns a per-user `USER.md` (under the Loom data home) that captures stable facts about the user — name, communication preferences, recurring projects, working hours. On every turn the prompt builder injects this profile into the system prompt so the agent doesn't have to relearn it from each conversation.

The agent updates the profile through the `edit_profile` tool. Writes are gated by Loom `AgentPermissions`: by default only `USER.md` is editable from the agent loop; the deeper `SOUL.md` / `IDENTITY.md` files return `permission_denied` unless the user explicitly raises permissions.

### Ontology Management

`ontology_tool` (and the matching `ontology_manage` system prompt) lets the agent maintain an entity/relation schema for GraphRAG:

- Define entity types (e.g. `Person`, `Project`) and relations (`worksOn`, `partOf`).
- The vault indexer enriches GraphRAG with these typed entities/relations.
- Semantic search (`vault_semantic_search`) walks the typed graph to retrieve context.

### Local LLMs

Nexus can run an LLM entirely on the user's machine via llama.cpp:

- Bundled default: **Qwen2.5-3B-Instruct** in the macOS app.
- `/local/*` API to inspect hardware, search Hugging Face, list/download GGUFs, activate / start / stop a local server.
- Sharded GGUFs (`<base>-00001-of-00004.gguf` …) are treated as one model everywhere: one row in the HF browser with a summed size, one download that fetches every part (flattened into `~/.nexus/models/llm/`), one installed tile with Start/Stop/Remove covering the whole set, and a clean `local-<base>` provider slug.
- Integrates as just another OpenAI-compatible provider in the registry.

### Public Tunnel (Sharing)

`agent/src/nexus/tunnel/` wraps a tunnel provider (Cloudflare Quick Tunnel via `cloudflared`) so the local server can be exposed temporarily through a login-form flow. The `cloudflared` binary is auto-downloaded on first activation — no signup or authtoken required.

- `POST /tunnel/start` opens the tunnel and generates two secrets:
  - **long token** (32 bytes) — set as an `HttpOnly Secure SameSite=Strict` cookie after redemption. Never appears in any URL.
  - **short access code** (8 chars from `ABCDEFGHJKMNPQRSTUVWXYZ23456789`, formatted `XXXX-XXXX`) — typed by the user on the phone's login form. Never appears in any URL either; only travels in the POST body of `/tunnel/redeem`.
- `GET /tunnel/status` (loopback only) returns the URL **and** the access code so the desktop UI can display them.
- `POST /tunnel/stop` tears the tunnel down — both secrets are cleared, any in-flight cookies become 401.
- `POST /tunnel/redeem` (reachable through the tunnel without a cookie) takes `{code: ...}`, validates it timing-safely (`hmac.compare_digest`, normalized for case + dashes), and seats the cookie on success. Per-IP rate-limited (8 wrong attempts / 10 min) on top of the 32^8 ≈ 1.1e12 entropy. **The code is single-use per activation** — after the first successful redemption it is burned (subsequent redeem attempts fail and `/tunnel/status` no longer echoes it). To onboard another device, stop and restart the tunnel.
- `GET /tunnel/auth-status` (also reachable through the tunnel) tells the SPA whether to render the login form.

#### Network model

Nexus binds to `127.0.0.1` by default, and there is still deliberately no `0.0.0.0` option from the CLI. Remote access is either a tunnel that runs as a local client connecting *to* the loopback bind, or — for owned devices on the same tailnet — the direct tailnet bind:

- `nexus tunnel start` — managed Cloudflare Quick Tunnel with the auth flow described above (auto-downloads `cloudflared`, no signup).
- Tailscale, ssh `-L`, etc. — same idea, bring-your-own.
- `[server] bind = "tailscale"` (or `nexus serve --bind tailscale`) — listen **only** on the machine's Tailscale IPv4 (100.64.0.0/10). Unreachable from the LAN or public internet; tailnet peers must additionally present the pairing token (`nexus pair`, see the iOS Client section). Fail-closed 401 without it.

The middleware separates **direct loopback** (no proxy headers → bundled UI on the user's own machine, zero-config bypass) from **tunnel-proxied** (proxy headers present → cookie required). Tunnel-public surface is a strict allowlist:

- `/tunnel/redeem` and `/tunnel/auth-status` — the login flow.
- Static SPA shell + `/assets`, `/icons`, `/manifest.json`, `/favicon.ico` — harmless, no secrets baked in.
- Everything else (`/chat`, `/sessions`, `/vault`, …) requires the cookie.

`/tunnel/start|stop|status|install` are loopback-only at the route level; even with a valid cookie, a tunnel-proxied request to those returns 403.

FastAPI's auto-generated `/docs`, `/redoc`, `/openapi.json` are disabled — the API surface isn't part of the public contract. Standard browser-hardening response headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy`) are set by `SecurityHeadersMiddleware`.

State is **in-memory only**; restarting the daemon resets the tunnel to off, which is intentional — activation is always explicit.

### MCP Integration

Nexus supports both sides of the Model Context Protocol:

**Client mode** — connects to external MCP servers at startup, discovers their tools, and registers them in the live `ToolRegistry`. Servers can be stdio (local commands like `npx`/`uvx`/`docker`) or remote (HTTP / SSE). Sampling and elicitation bridges let MCP servers request LLM completions from the agent and prompt the user for input via the existing HITL `ask_user` handler.

```mermaid
graph LR
    subgraph "Nexus"
        REG["ToolRegistry"]
        MGR["McpManager (Loom)"]
        BRIDGE["Sampling / Elicitation Bridge"]
    end

    subgraph "MCP Servers"
        S1["stdio server (npx/uvx)"]
        S2["HTTP / SSE server"]
    end

    MGR --> S1 & S2
    S1 & S2 -->|"discover tools"| REG
    S1 & S2 -->|"sampling request"| BRIDGE
    S1 & S2 -->|"elicitation request"| BRIDGE
```

**Server mode** (`[mcp].server_enabled = true`) exposes Nexus's own agent tools to external hosts via a Streamable HTTP MCP bridge on a background thread (`127.0.0.1:<port>`, default 18990). Tool exposure can be filtered via `server_expose`, and `["read-only"]` expands to a curated preset (vault/board/knowledge reads). HITL-adjacent tools (`terminal`, `ask_user`, `page`, `browser`, `skill_manage`, …) are never advertised in server mode — an external MCP client invoking them would bypass the approval flow.

This makes the loop **bidirectional with coding agents**: point Claude Code, Codex, or OpenCode at the bridge and they can read your vault, boards, and knowledge graph while they work:

```bash
# Claude Code
claude mcp add --transport http nexus http://127.0.0.1:18990/mcp

# Codex (~/.codex/config.toml)
# [mcp_servers.nexus]
# url = "http://127.0.0.1:18990/mcp"

# OpenCode (opencode.json)
# { "mcp": { "nexus": { "type": "http", "url": "http://127.0.0.1:18990/mcp" } } }
```

### External agent delegation (`agent_delegate`)

Nexus can hand self-contained tasks to external coding-agent CLIs running headlessly — Claude Code, Codex, OpenCode, or any other command that accepts a prompt. Configure one agent per `[delegate.agents.<name>]` section:

```toml
[delegate.agents.claude]
command = ["claude", "-p", "{task}", "--output-format", "json"]
# env = { ANTHROPIC_API_KEY = "$ANTHROPIC_API_KEY" }   # $NAME → secrets.resolve (env-first)
timeout_s = 900
# default_model = "claude-sonnet-4-5"                 # fills a {model} placeholder

[delegate.agents.opencode]
command = ["opencode", "run", "{task}"]

[delegate.agents.codex]
command = ["codex", "exec", "{task}"]
```

The tool is registered only when at least one agent is configured (a daemon restart picks up new sections). Both `agent_delegate` and `delegate_status` are core tools (always visible, no `tool_search` needed). Behavior:

- **Async by default** — the call returns immediately with `{job_id, log_ref}`; the delegate runs as a background job (visible in the running-tasks indicator, killable there or via `POST /jobs/{id}/kill`). Output streams **live** into `vault/.tool-cache/delegate-<agent>-<ts>.md` — follow progress with `vault_read`, poll completion with `delegate_status {job_id}` (running / done / failed / killed / timed_out, exit code, log tail). A watchdog (`[delegate].max_run_seconds`, default 1800) kills a run only when it genuinely overruns; the turn is never blocked. Pass `wait: true` (or set `[delegate].default_wait = true`) for the old blocking behavior — only sensible for quick queries.
- **Placeholders** — `{task}` is required in the template and always injected as a *single argv element* (no shell interpolation); `{model}` is replaced from the `model` arg or `default_model`.
- **Token discipline** — transcripts larger than `[delegate].max_inline_chars` (default 8000) are returned as a short excerpt plus a `vault://.tool-cache/...` pointer, matching the microcompaction contract.
- **Bypass flags are gated** — templates containing flags from `[delegate].dangerous_flags` (default: `--dangerously-skip-permissions`, `--yolo`, `--full-auto`, `--auto-accept`) go through a HITL confirm card first; YOLO mode auto-approves for unattended runs.
- **Isolation** — one process per (agent, working directory) at a time, global cap of 3 concurrent delegates.
- **Fallback** — without config, the bundled `coding-agents` skill still teaches the agent to delegate through the `terminal` tool (`claude -p`, `codex exec`, `opencode run`, launched detached with a log file and polled — never synchronously).

### Agent bootstrap (`/bootstrap`) — connect an external coding agent to Nexus

The reverse direction of `agent_delegate`: instead of Nexus calling out to a coding agent, *hand Nexus to the agent*. One URL does it:

```
http://127.0.0.1:18989/bootstrap
```

Paste the URL — or the sentence *"Connect to Nexus: read http://127.0.0.1:18989/bootstrap and follow the instructions."* — into Claude Code, OpenCode, or Codex. The agent fetches the living markdown doc (current version, real bot roster, links to the Nexus skills), picks what its task needs, self-installs each skill in its host's native format (`~/.claude/skills/<name>/SKILL.md` for Claude Code, `AGENTS.md` for OpenCode/Codex), and verifies with `nexus bots list --json`. From then on it orchestrates: `nexus run @handle "task" --json` hands work to a bot, which executes with its own persona, memory, and skills.

Served skills (progressive disclosure — the entry doc stays small; each skill is a self-contained document at `/bootstrap/skills/{name}.md`):

| Skill | Purpose |
|---|---|
| `nexus-delegation` | delegate tasks to bots via `nexus run` / `nexus bots` |
| `nexus-vault` | read/search/write vault notes via `nexus vault` |
| `nexus-kanban` | manage task boards via `nexus kanban` |
| `nexus-tables` | DuckDB SQL over data tables via `nexus table` |

Companion surfaces:

- **Guided page** — `GET /ext/delegate` renders copy buttons for the bootstrap URL, the offline skill block, and per-agent install notes.
- **Offline copy** — `nexus skill print` prints the self-configuring delegation skill for hosts without loopback access to the server.
- **UI** — Settings → Integrations (MCP tab) shows the bootstrap URL with copy buttons ("Connect your coding agent"), so the handoff is two clicks away.
- **Auth** — same loopback-or-token gate as every route: local agents need no token; remote agents go through the tunnel/pairing token.

Implementation: `agent/src/nexus/server/routes/bootstrap.py` (doc + skill routes) and `agent/src/nexus/ext_skill.py` (the skill documents).

**MCP Apps** — sandboxed `<iframe sandbox="allow-scripts">` renders interactive HTML from MCP servers inline in chat. Communication is via `postMessage` using the MCP Apps JSON-RPC protocol. Three built-in `ui://nexus/*` resources render kanban boards, dashboard chart widgets, and data tables as self-contained HTML:

| Resource URI | Tool | Renders |
|---|---|---|
| `ui://nexus/kanban?path=...` | `show_kanban` | Styled kanban board with lanes, cards, badges |
| `ui://nexus/dashboard-widget?folder=...&widget_id=...` | `show_dashboard_widget` | Chart.js bar/line/area/pie/donut/KPI |
| `ui://nexus/data-table?path=...` | `show_data_table` | Structured table with headers and rows |

**Integrations Tab** — settings panel with a one-box paste wizard. Paste any MCP server config (JSON block, bare URL, `npx`/`uvx`/`docker` command), and a smart parser extracts name, transport, command, URL, env vars, and headers. Detects placeholder credentials, prompts the user to fill them, tests the connection via `POST /mcp/test`, saves to config, and triggers a hot-reload. Existing servers show connection status, tool count, and enable/disable/reconnect/remove controls.

### Audio Transcription

`POST /transcribe` accepts audio and returns text. The UI provides a live waveform + timer + cancel during recording. Backed by either a local model or a remote provider, configurable in Settings.

### Voice Acknowledgments (Spoken Acks)

When a voice message arrives, the server generates a short spoken acknowledgment (max 7 words) so the user gets instant audio feedback before the agent loop runs. When the agent finishes, a concise spoken summary (max 15 words) of the result is synthesized. Both are gated by `[tts].ack_enabled`.

Audio is synthesized server-side through the bundled Piper engine; the event carries base64 WAV bytes that the UI decodes and plays. The ack uses a dedicated fast model (`[tts].ack_model`, falls back to the default model) to keep latency low. Language is auto-detected per utterance via `langdetect`, or overridden by `[tts].voice_language`.

Two ack modes via `[tts].ack_mode`:
- `"voice"` (default) — acks only fire on voice-input turns.
- `"always"` — the agent speaks its completion summary on every turn, even keyboard input. Useful for hands-free / accessibility use.

### Cookie Import

Cookies are read off a **managed Chrome over the DevTools Protocol**
(`Network.getAllCookies`) and written in Netscape format to
`~/.nexus/cookies/<domain>.cookies.txt` — the format loom's cookie store and
the Playwright-based scraper already read. Log in once in the managed browser
and the agent inherits the session; there is nothing to install.

`POST /cookies/import` remains as the generic ingestion endpoint for anything
that wants to push cookies in from outside.

The Settings drawer shows a Cookies section with a domain summary and
per-domain remove buttons.

> A separate Manifest V3 extension (`extension/`, plus a `nexus cookies
> setup-chrome` native-messaging host) used to do this. It was retired once the
> CDP path landed: it needed a second unpacked extension and a native host
> installed per machine to accomplish what the managed browser already has
> open. `chrome/` — the side panel — is now the only extension in the repo.

### Session Persistence & Sharing

```mermaid
graph TB
    subgraph "~/.nexus/sessions.sqlite"
        SESS["sessions"]
        MSGS["messages (role, content, tool_calls, thinking)"]
        FTS["messages_fts (FTS5)"]
        FB["feedback (per-message thumbs)"]
        PIN["pins (bookmarked turns)"]
        SHARE["share_tokens (read-only links)"]
    end

    GET["get_or_create()"] --> SESS
    HIST["replace_history()"] --> MSGS
    SRCH["search()"] --> FTS
    EXP["export()"] --> MSGS
    SH["POST /sessions/{sid}/share"] --> SHARE
    PIN_API["POST /sessions/{sid}/messages/{seq}/pin"] --> PIN
    FB_API["POST /sessions/{sid}/messages/{seq}/feedback"] --> FB
```

- **Pins**: Cmd-pin assistant turns; the sidebar shows a bookmarks list across sessions.
- **Per-message feedback**: thumbs up/down stored per turn, surfaced in usage analytics.
- **Read-only share links**: `POST /sessions/{sid}/share` mints a token; `GET /share/{token}` returns the public read-only view.
- **Compact / truncate**: `POST /sessions/{sid}/compact` and `/truncate` to manage long contexts.
- **Vault export**: `POST /sessions/{sid}/to-vault` saves raw or LLM-summarized.

Legacy migration is automatic: pre-Loom integer timestamps are converted to ISO format on first access.

### Daemon & Process Management

```mermaid
graph TB
    START["start() → detached subprocess"]
    STOP["stop() → SIGTERM (5s) → SIGKILL"]
    STATUS["status() → PID / CPU / memory"]
    LOGS["logs() → tail / follow"]

    PID["~/.nexus/nexus-daemon.pid"]
    LOG["~/.nexus/nexus-daemon.log"]

    LINUX["systemd"]
    MAC["launchd + Nexus.app"]
    WIN["NSSM"]

    START --> PID & LOG & LINUX & MAC & WIN
    STOP --> PID
    STATUS --> PID
    LOGS --> LOG
```

Includes orphan-process cleanup on restart and a packaged macOS app bundle (`Nexus.app`) with menu options for autostart, host/port preferences, and access-token management.

### Frontend Architecture

React 19 + Vite SPA. No external state management library — all state lives in `App.tsx` keyed by session id:

```mermaid
graph TB
    MAIN["main.tsx (StrictMode + ToastProvider + SplashScreen)"]
    APP["App.tsx (all global state)"]

    MAIN --> APP

    SIDEBAR["Sidebar (views, sessions, vault tree, kanban boards, pins)"]
    HEADER["Header (model + tokens + cost + YOLO badge)"]
    CONTENT["Content Area"]

    APP --> SIDEBAR & HEADER & CONTENT

    CHAT["ChatView (messages + reasoning + InputBar + search)"]
    VAULT["VaultView → VaultEditorPanel (preview / edit / calendar / csv / datatable)"]
    KANBAN["KanbanListPanel (vault-wide board picker → KanbanBoard)"]
    GRAPH["GraphView (Canvas2D + 3D, vault + per-folder sub-tabs)"]
    AGENTG["AgentGraphView (lazy)"]

    CONTENT --> CHAT & VAULT & KANBAN & GRAPH & AGENTG

    DREAM["DreamView (status / journal / suggestions / history)"]
    WORKFLOW["WorkflowFlow (react-flow editor, palette, inspector)"]
    ALARM["AlarmNotification (calendar alarm stack)"]
    CTXDRP["ContextDropdown (zone gauge + strategies)"]
    MCPAPP["McpAppSandbox (sandboxed iframe for MCP Apps)"]

    CONTENT --> DREAM & ALARM & CTXDRP & MCPAPP & WORKFLOW

    SKILLD["SkillDrawer"]
    SETTD["SettingsDrawer (providers / models / advanced / integrations)"]
    APPROVE["ApprovalDialog (HITL)"]
    SHORT["Shortcuts cheat sheet"]
    JOBS["RunningTasksIndicator (job tracker)"]

    APP --> SKILLD & SETTD & APPROVE & SHORT & JOBS
```

Frontend design decisions:

| Decision | Implementation |
|---|---|
| **State management** | `useState` + `useCallback` + `useRef` only |
| **Per-session state** | `Map<string, ChatState>` keyed by sid, with a `__new__` slot for not-yet-created sessions |
| **View switching** | `display: none/flex` (not conditional rendering) — preserves in-flight streaming |
| **SSE** | Manual `ReadableStream` parsing for POST SSE; native `EventSource` for session events |
| **Mermaid** | Lazy-loaded on first `language-mermaid` block |
| **Math** | `remark-math` + `rehype-katex` for inline/display LaTeX rendering |
| **Workflow editor** | `@xyflow/react` v12 with controlled nodes (`applyNodeChanges`), draggable palette, debounced saves, template autocomplete (`TemplateInput`) |
| **MCP Apps** | Sandboxed `<iframe sandbox="allow-scripts">` with `postMessage` JSON-RPC; `ui://nexus/*` resources rendered inline |
| **3D graph** | force-graph + custom physics; 2D fallback |
| **Mobile** | Capacitor-friendly responsive layout; iOS Xcode project under `ui/ios/` |
| **Splash** | `SplashScreen` + `BrandMark` shown on first load (one chime, sessionStorage-gated) |
| **Theming** | Dark/light mode toggle + named themes (mermaidcore, neutrals, neon, biophilic); tokens in `ui/src/tokens.css` |

---

## Project Layout

```
nexus/
├── agent/                              # Python backend
│   ├── pyproject.toml                  # Loom as local editable
│   └── src/nexus/
│       ├── cli/                        # Typer CLI (sessions, vault, kanban, skills, providers, models, chrome, …)
│       ├── main.py                     # Uvicorn entry
│       ├── daemon/                     # Background process + service installers
│       ├── chrome_install.py           # `nexus chrome install|doctor` implementation
│       ├── config.py / config_file.py / config_schema.py
│       ├── secrets.py                  # 0600 secrets.toml
│       ├── redact.py                   # Secret redaction for logs
│       ├── usage_pricing.py
│       ├── trajectory.py               # RL trajectory logger
│       ├── push/                       # Web Push (VAPID)
│       ├── tunnel/                     # Cloudflare Quick Tunnel manager
│       ├── local_llm/                  # llama.cpp lifecycle, HF search, downloads
│       ├── heartbeat_drivers/
│       │   └── calendar_trigger/       # Vault calendar event firing
│       ├── dream/                      # Dream system (engine, consolidation, insight, skill_refine, rehearse, journal, state)
│       ├── calendar_runtime.py
│       ├── agent/
│       │   ├── loop/                   # Façade over loom.loop.Agent
│       │   ├── page_tool.py            # `page` tool — act on the user's real browser tab (side-panel sessions)
│       │   ├── _loom_bridge/           # Type adapters + tool registry builder
│       │   ├── llm/                    # OpenAI / Anthropic provider adapters
│       │   ├── prompt_builder.py       # Progressive-disclosure system prompt
│       │   ├── registry.py             # Provider registry
│       │   ├── planner.py              # Planner-executor split routing
│       │   ├── ontology_store.py       # Ontology persistence
│       │   ├── graphrag_manager/       # GraphRAG indexing + recall
│       │   ├── builtin_extractor/      # Entity/relation extraction
│       │   ├── builtin_embedder.py
│       │   ├── ask_user_tool.py        # HITL ask_user
│       │   └── terminal_tool.py        # HITL terminal
│       ├── server/
│       │   ├── app.py                  # Route registration
│       │   ├── job_tracker.py          # In-memory running-jobs registry (SSE events)
│       │   └── routes/
│       │       ├── chat.py / chat_stream.py / ext.py     # /ext install page + extension heartbeat
│       │       ├── sessions.py / sessions_vault.py
│       │       ├── vault.py / vault_kanban.py / vault_calendar.py / vault_datatable.py / vault_dispatch.py / vault_import.py
│       │       ├── providers.py / models.py / config.py / settings.py
│       │       ├── local_llm.py / tunnel.py / push.py / share.py / notifications.py
│               │       ├── graph.py / mcp.py / skill_wizard.py
│       │       ├── dream.py                 # Dream status, trigger, journal, suggestions
│       │       ├── workflows.py             # Workflow CRUD, webhook receiver, run history
│       ├── workflows/                    # Visual flow-based automation engine
│       │   ├── models.py                  # StepType, TriggerType, StepConfig, WorkflowConfig
│       │   ├── engine.py                  # Sequential step execution with template resolution
│       │   ├── parser.py                  # Vault markdown ↔ YAML frontmatter read/write
│       │   ├── triggers.py                # Webhook, schedule, fs_watch, event, manual drivers
│       │   └── store.py                   # Run history (SQLite)
│       ├── mcp_resources/              # Internal ui://nexus/* HTML generators (kanban, dashboard, data_table)
│       ├── skills/                     # SkillRegistry + SkillManager + guard
│       ├── tools/                      # vault, kanban, kanban_query, calendar, datatable, csv,
│       │                               # visualize, dispatch_card, ontology, memory, http, acp,
│       │                               # show_kanban, show_dashboard_widget, show_data_table
│       ├── vault.py + vault_*.py       # vault search / index / graph / kanban / calendar / csv / datatable
│       └── tests/
├── chrome/                             # "Nexus in Chrome" side-panel extension (no-build MV3, load unpacked)
├── ui/                                 # React frontend
│   ├── package.json                    # React 19 + Vite 6 + TypeScript 5.7
│   ├── vite.config.ts                  # Dev server :1890
│   ├── public/
│   │   ├── images/nexus_banner_splash.png
│   │   └── icons/
│   ├── ios/                            # Capacitor iOS project
│   └── src/
│       ├── App.tsx
│       ├── api.ts
│       ├── tokens.css
│       ├── toast/
│       └── components/
│           ├── ChatView.tsx
│           ├── AssistantMessage.tsx        # reasoning + structured tool results
│           ├── VaultView.tsx + VaultEditorPanel.tsx
│           ├── KanbanBoard.tsx
│           ├── CalendarView/                # MonthGrid + WeekGrid + RepeatPicker + EventModal
│           ├── GraphView.tsx + AgentGraphView.tsx + SubgraphCanvas3D.tsx
│           ├── DreamView/                     # Dream status, journal, suggestions, run history
│           ├── WorkflowFlow/                  # React-flow graph editor, step config panels, inspector
│           ├── McpAppSandbox/                  # Sandboxed iframe for MCP App rendering
│           ├── SkillWizard/                    # Multi-step guided skill discovery + build
│           ├── MarkdownView.tsx             # react-markdown + remark-gfm + lazy mermaid + KaTeX
│           ├── BrandMark.tsx + SplashScreen.tsx
│           ├── SettingsDrawer.tsx
│           ├── ApprovalDialog.tsx
│           └── …
├── skills/                             # Bundled skills (seeded on first run)
├── packaging/
│   ├── bootstrap.py                    # Shared launcher used by both bundles
│   ├── build.sh                        # macOS .app build script
│   ├── build.ps1                       # Windows .exe build script (PowerShell 7+)
│   ├── macos/                          # Swift menu-bar host (NexusApp.swift, ServerController, …)
│   └── windows/                        # Tray launcher (tray.pyw + Nexus.cmd) frozen into Nexus.exe
├── .github/workflows/release.yml       # GitHub Release → builds macOS + Windows zips in parallel
├── install.sh                          # One-line installer
├── Dockerfile                          # Multi-stage container image (UI + backend)
├── docker-compose.yml                  # Single-service compose recipe
├── docker/entrypoint.sh                # socat → loopback uvicorn launcher
├── .dockerignore
├── CLAUDE.md
└── LICENSE                             # BSL 1.1 (→ Apache 2.0 on 2030-05-04)
```

---

## Getting Started

### One-Line Install

```bash
curl -fsSL https://raw.githubusercontent.com/NinoCoelho/nexus/main/install.sh | bash
```

Clones into `~/nexus` (override with `NEXUS_DIR=…`), installs [uv](https://docs.astral.sh/uv/) if missing, runs `uv sync` + `npm install`, writes a default `~/.nexus/config.toml`, and drops a `nexus` launcher into `~/.local/bin/`.

Env overrides: `NEXUS_DIR`, `NEXUS_REF`, `NEXUS_NO_UI=1`, `NEXUS_NO_INIT=1`.

### Docker Install

Run the whole stack — backend + bundled UI — in a single container, with all state on a named volume.

```bash
git clone git@github.com:NinoCoelho/nexus.git
cd nexus

# .env file or shell exports — at least one LLM key
echo "OPENAI_API_KEY=sk-..." > .env

docker compose up -d --build
open http://localhost:18989
```

Or with plain `docker run`:

```bash
docker build -t nexus .
docker run -d --name nexus \
  -p 127.0.0.1:18989:18989 \
  -v nexus-data:/home/nexus/.nexus \
  -e OPENAI_API_KEY=sk-... \
  nexus
```

#### What's in the image

| Stage          | Base                              | Output                             |
|----------------|-----------------------------------|------------------------------------|
| `ui-builder`   | `node:20-alpine`                  | `npm ci && npm run build` → UI dist |
| `backend-builder` | `python:3.12-slim-bookworm` + `uv` | populated `.venv` from `uv sync`   |
| `runtime`      | `python:3.12-slim-bookworm`       | `socat` + `dumb-init` + the above  |

The runtime stage runs as a non-root `nexus` user (uid 1000), exposes `18989`, and mounts `/home/nexus/.nexus` as a volume — the same directory layout described under [Data Directory Layout](#configuration-guide), persisted across rebuilds.

#### How auth works in the container

Nexus's auth middleware grants automatic bypass only to loopback clients (`127.0.0.1`, `::1`). Inside a container, requests reaching the published port have the docker-bridge source IP, not loopback, so a bare bind to `0.0.0.0` would 401 every request.

The image keeps `uvicorn` on `127.0.0.1:18988` (internal) and runs a small `socat` proxy that forwards the published `0.0.0.0:18989` to it. From the Python server's perspective every request comes from `127.0.0.1` — the existing auth model holds, no application code changes, no access tokens to juggle.

```
host:18989  ──►  container:18989 (socat, 0.0.0.0)  ──►  127.0.0.1:18988 (uvicorn)
                                                              │
                                                              ▼
                                                 LoopbackOrTokenMiddleware
                                                 → bypass (loopback client)
```

The compose file binds the host port to `127.0.0.1:18989` only, so the container is reachable from the host — never the LAN — by default.

#### Sharing publicly from the container

`nexus tunnel start` works inside the container exactly like on the host. The `cloudflared` binary is auto-downloaded into `~/.nexus/bin/` (i.e. on the volume), so the second tunnel start is instant.

```bash
docker exec -it nexus nexus tunnel start
docker exec -it nexus nexus tunnel status      # URL + access code + QR
docker exec -it nexus nexus tunnel stop
```

#### Configuration & runtime env

| Variable                    | Default                | Purpose                                                |
|-----------------------------|------------------------|--------------------------------------------------------|
| `NEXUS_PORT`                | `18989`                | Externally-visible container port (what `socat` binds) |
| `NEXUS_INTERNAL_PORT`       | `18988`                | Loopback port `uvicorn` actually listens on            |
| `NEXUS_UI_DIST`             | `/app/ui/dist`         | Pre-built SPA served bundled by the backend            |
| `NEXUS_BUILTIN_SKILLS_DIR`  | `/app/skills`          | Bundled skills source for first-run seeding            |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `NEXUS_LLM_*` | — | Provider credentials, picked up at startup |
| `NEXUS_UID` / `NEXUS_GID`   | `1000` (build args)    | Non-root user/group inside the image                   |

Persisted state on the `nexus-data` volume:

```
/home/nexus/.nexus/
├── config.toml          (auto-initialized on first boot)
├── secrets.toml
├── sessions.sqlite
├── vault/  vault_index.sqlite  vault_meta.sqlite
├── graphrag/
├── skills/              (bundled skills seeded on first run)
├── local_llm/
├── push/
└── bin/                 (auto-downloaded cloudflared)
```

#### Day-to-day commands

```bash
docker compose logs -f                          # tail logs
docker compose restart nexus                    # restart
docker compose exec nexus nexus chat            # TUI chat inside the container
docker compose exec nexus nexus skills list     # any CLI subcommand works
docker compose down                             # stop (volume keeps data)
docker compose down -v                          # nuke everything (data included)
```

To upgrade: `git pull && docker compose up -d --build` — the named volume keeps your sessions, vault, skills, and tunnel binary across image rebuilds.

### Manual Install

Prerequisites: Python 3.12+, [uv](https://docs.astral.sh/uv/), Node 20+.

```bash
# Clone both repos side by side
git clone git@github.com:NinoCoelho/loom.git ../loom
git clone git@github.com:NinoCoelho/nexus.git
cd nexus/agent

uv sync
uv run nexus config init

export OPENAI_API_KEY=sk-...
export ANTHROPIC_API_KEY=sk-ant-...

uv run nexus config show
uv run nexus providers list
uv run nexus models list
```

#### Optional skill extras

Some bundled skills depend on extra Python packages or system assets. Install only what you need:

```bash
# Enables the `pdf-maker` skill (Pillow + fpdf2)
uv sync --extra pdf

# Enables full browser scraping for the `web-scrape` skill (downloads Playwright browsers, ~500MB)
uv run scrapling install --force
```

`web-scrape` works out-of-the-box for static HTTP requests via `Fetcher.get()` — only the JS-rendered / anti-bot fetchers (`PlayWrightFetcher`, `StealthyFetcher`) require the browser install above.

For best `pdf-maker` output, also drop the Inter and Montserrat font families into `~/.nexus/fonts/`. Without them the renderer falls back to Arial.

### Run

#### Daemon Mode (Recommended)

```bash
uv run nexus daemon start          # background daemon on port 18989
uv run nexus daemon status
uv run nexus daemon logs --follow
uv run nexus daemon stop
```

#### System Service

```bash
uv run nexus daemon install --user    # systemd / launchd auto-start
uv run nexus daemon uninstall --user
```

#### Desktop Apps (macOS / Windows)

Prebuilt bundles for **macOS** (`Nexus.app`, menu bar) and **Windows** (`Nexus.exe`, system tray) are produced by `packaging/build.sh` and `packaging/build.ps1` respectively. Both bundle a private CPython + the UI + pre-downloaded models, always bind to `127.0.0.1`, and expose the same menu actions (Open / Restart / Show Access Token / Logs / Quit). Remote access goes through `nexus tunnel`. See `packaging/windows/README.md` for Windows-specific build notes; releases are produced automatically by `.github/workflows/release.yml`.

#### Manual Server + UI

```bash
uv run nexus serve --port 18989    # foreground

cd ../ui
npm install
npm run dev                        # http://localhost:1890
```

The UI reads its API base from `VITE_NEXUS_API` (default `http://localhost:18989`).

#### CLI Only

```bash
uv run nexus chat
```

Bundled skills from `skills/` are copied into `~/.nexus/skills/` on first run (and on subsequent restarts when new bundled skills appear) and marked `trust="builtin"`. Skills you delete locally stay deleted — the seeder tracks what it has installed in `~/.nexus/skills/.seeded-builtins.json`. The bundled set includes `nexus` (self-docs, queried via `nexus_kb_search`), `markitdown` (doc → markdown ingestion), `pdf-maker`, `web-scrape`, `deep-research`, `parallel-research`, `summarize-file`, `vault-curator`, `ontology-curator`, `code-review-local`, `daily-standup`, `brainstorm`, and more. Skills can declare Python dependencies for isolated venv management.

If no model is configured (fresh install or the macOS `.app`), the local-LLM manager auto-seeds a small bundled demo model and points `[agent].default_model` at it, so the agent answers immediately without requiring an API key.

---

## CLI Reference

### Daemon

```bash
nexus daemon start [--port 18989] [--detach/--no-detach]
nexus daemon stop | restart | status
nexus daemon logs [--lines 50] [--follow]
nexus daemon install [--user|--system]
nexus daemon uninstall [--user|--system]
```

The listener always binds to `127.0.0.1`. To expose remotely, use `nexus tunnel start` (or any local-client tunnel like tailscale / ssh `-L`).

### Tunnel (Public Sharing)

```bash
nexus tunnel start                            # opens tunnel, prints URL + access code + QR
nexus tunnel status
nexus tunnel stop
nexus tunnel install                          # (optional) pre-download cloudflared binary
```

Uses Cloudflare Quick Tunnel (via the `cloudflared` binary, auto-downloaded on first use). No signup, no authtoken, no account.

The phone navigates to the URL, the SPA detects the missing cookie, shows a login form. The user types the 8-character access code → server seats an HttpOnly cookie → app loads. The code is the credential; the URL alone is harmless.

### Chrome (Side Panel Extension)

```bash
nexus chrome install [--port 18989] [--no-browser]   # copy to ~/.nexus/chrome-extension + open guided page
nexus chrome doctor  [--port 18989]                  # server / files / extension-heartbeat checklist
```

Local-only distribution: the user performs the final "Load unpacked" step in Chrome (the guided page at `GET /ext` walks them through it and confirms the connection live).

### Server & Chat

```bash
nexus serve [--port 18989]
nexus chat  [--session <id>] [--model <id>] [--context <str>]
```

### Configuration

```bash
nexus config init | show | path
nexus providers list | add <name> --base-url <url> [--key-env <VAR>] | remove <name>
nexus models    list | add <id> --provider <p> --model <name> [--tags ...] | remove <id> | set-default <id>
nexus skills    list | view <name> | install <git-url-or-path> | remove <name>
nexus version
nexus doctor
```

### Sessions / Vault

```bash
nexus sessions list | show <id> | export <id> | import <path> | edit <id> | stats | query <q>
nexus vault     ls | search <q> | reindex | tags | backlinks <path>
nexus kanban    boards | list [--board default]
nexus backup    create [--out <path>] | restore <path>
```

### Chat Slash Commands

A user message that starts with `/` is intercepted before the LLM call and handled locally — no tokens spent. The registry lives in [agent/src/nexus/server/routes/chat_slash.py](agent/src/nexus/server/routes/chat_slash.py).

| Command | Description |
|---|---|
| `/compact [aggressive]` | LLM-summarize older turns. `aggressive` lowers the per-message threshold to catch medium-sized tool results. |
| `/clear` | Wipe session history (with confirmation prompt). |
| `/title <new title>` | Rename the session. Empty arg echoes the current title. |
| `/usage` | Token + cost breakdown for the session. |
| `/help` | List all available slash commands. |

---

## API Reference

### Chat & HITL

| Route | Method | Description |
|---|---|---|
| `/chat` | POST | Non-streaming turn |
| `/chat/stream` | POST | SSE per-turn (delta, thinking, tool, done) |
| `/chat/{sid}/events` | GET | SSE session-scoped (user_request, cancellations) |
| `/chat/{sid}/pending` | GET | Recover pending HITL after reload |
| `/chat/{sid}/hitl/{rid}/answer` | POST | Resolve pending HITL |
| `/chat/{sid}/cancel` | POST | Cancel in-flight turn |

### Sessions

| Route | Method | Description |
|---|---|---|
| `/sessions` | GET | List |
| `/sessions/search` | GET | FTS5 search |
| `/sessions/{sid}` | GET / PATCH / DELETE | CRUD |
| `/sessions/{sid}/export` | GET | Markdown |
| `/sessions/{sid}/to-vault` | POST | Save (raw or summarized) |
| `/sessions/{sid}/share` | POST | Mint read-only share token |
| `/sessions/{sid}/compact` | POST | LLM-summarize older turns |
| `/sessions/{sid}/truncate` | POST | Drop tail |
| `/sessions/{sid}/usage` | GET | Token / cost breakdown |
| `/sessions/{sid}/trajectories` | GET | RL trajectory log |
| `/sessions/{sid}/messages/{seq}/pin` | POST | Bookmark a turn |
| `/sessions/{sid}/messages/{seq}/feedback` | POST | Thumbs up/down |
| `/sessions/import` | POST | Import markdown |
| `/share/{token}` | GET | Public read-only view |
| `/pins` | GET | All bookmarked turns |

### Vault

| Route | Method | Description |
|---|---|---|
| `/vault/tree` | GET | File tree |
| `/vault/file` | GET / PUT / DELETE | Read / write / delete |
| `/vault/folder` | POST | Create folder |
| `/vault/move` | POST | Move/rename |
| `/vault/search` | GET | FTS5 |
| `/vault/reindex` | POST | Rebuild index |
| `/vault/graph` | GET | Backlink graph |
| `/vault/tags` / `/vault/tags/{tag}` | GET | Tag index |
| `/vault/backlinks` | GET | Backlinks |
| `/vault/dispatch` | POST | Spawn session from file/card |
| `/vault/calendar*` | GET / POST / PATCH / DELETE | Calendar events + RRULE + manual fire |
| `/vault/calendar/alarms` | GET | List ringing alarms |
| `/vault/calendar/events/{id}/alarm/ack` | POST | Acknowledge alarm |
| `/vault/calendar/events/{id}/alarm/snooze` | POST | Snooze alarm (body: `{minutes: N}`) |
| `/vault/csv*` | GET / POST / PATCH / DELETE | CSV editor |
| `/vault/history/status` | GET | Git-backed history enabled? |
| `/vault/history/enable` / `/disable` | POST | Toggle history layer (initializes `~/.nexus/.vault-history`) |
| `/vault/history` | GET | List commits touching a path |
| `/vault/history/undo` | POST | Step a path back one real commit (per-path cursor) |
| `/vault/history/purge` | POST | Drop the history work-tree |
| `/vault/upload/zip-preview` | POST | Upload zip, extract to temp, return tree + stats |
| `/vault/import/zip` | POST | Confirm zip import, SSE progress stream |
| `/vault/import/batch` | POST | Import dropped files, SSE progress stream |
| `/vault/import/zip/{id}` | DELETE | Cancel and clean up temp extraction |
| `/vault/csv-analyze` | POST | Analyze CSV with LLM, return data model proposal |
| `/vault/csv-migrate` | POST | Execute approved CSV migration, SSE progress |
| `/graphrag/reindex` | POST | Rebuild GraphRAG store |
| `/graph/knowledge*` | GET / POST | Vault-wide GraphRAG entities, subgraphs, queries, indexing status |
| `/graph/folder/open` | POST | Open a folder as a knowledge sub-tab |
| `/graph/folder/ontology` | GET / PUT | Read or replace the folder-local ontology |
| `/graph/folder/index` / `/index-cancel` | POST | Index (or cancel) a folder into its `.nexus-graph/` |
| `/graph/folder/stale` | GET | Files whose mtime drifted from the folder index |
| `/graph/folder/subgraph` / `/full-subgraph` | GET | Folder-scoped graph slices |
| `/graph/folder/query` | POST | Folder-scoped GraphRAG query |
| `/graph/folder/ontology-wizard/start` / `/answer` | POST | LLM-driven ontology bootstrap |

### Kanban

| Route | Method | Description |
|---|---|---|
| `/vault/kanban` | GET / POST | Read / create board |
| `/vault/kanban/cards` | POST | Add card |
| `/vault/kanban/cards/{id}` | PATCH / DELETE | Update / move / delete card |
| `/vault/kanban/lanes` | POST | Add lane |
| `/vault/kanban/lanes/{id}` | DELETE | Delete lane |

### Local LLMs

| Route | Method | Description |
|---|---|---|
| `/local/hardware` | GET | CPU / RAM / GPU |
| `/local/hf/search` | GET | Hugging Face search |
| `/local/hf/repo/{owner}/{repo}/files` | GET | Repo file list |
| `/local/installed` | GET / DELETE | Installed GGUFs |
| `/local/download` / `/downloads` | POST / GET | Download mgmt |
| `/local/activate` | POST | Set active model |
| `/local/start` / `/local/stop` | POST | llama.cpp lifecycle |

### Cookies

| Route | Method | Description |
|---|---|---|
| `/cookies/import` | POST | Import cookies from browser extension |
| `/cookies` | GET | List stored cookie domains |
| `/cookies/{domain}` | DELETE | Remove cookies for a domain |

### Tunnel & Notifications

| Route | Method | Description |
|---|---|---|
| `/tunnel/start` / `/stop` / `/status` | POST / GET | Tunnel lifecycle |
| `/tunnel/install` | POST | Pre-download cloudflared binary |
| `/vapid-public-key` | GET | Web Push public key |
| `/subscribe` | POST | Register push subscription |
| `/notifications/events` / `/pending` / `/history` | GET | Push channel state |
| `/transcribe` | POST | Audio → text |

### Config / Models / Settings

| Route | Method | Description |
|---|---|---|
| `/config` | GET / PATCH | View / update config |
| `/providers` | GET | List with key status |
| `/providers/{name}/models` | GET | Upstream model list |
| `/providers/{name}/key` | POST / DELETE | Set / clear API key |
| `/models` / `/models/{id:path}` | GET / POST / DELETE | Model CRUD |
| `/models/roles` / `/models/suggest-tier` | GET | Role mapping helpers |
| `/routing` | GET / PUT | Routing config |
| `/settings` | GET / POST | YOLO mode + preferences |

### Dream

| Route | Method | Description |
|---|---|---|
| `/dream/status` | GET | Enabled state, running flag, last run, budget |
| `/dream/trigger` | POST | Manual dream trigger (`?depth=light\|medium\|deep`) |
| `/dream/journal` | GET | List journal entries |
| `/dream/journal/{date}` | GET | Read journal entry |
| `/dream/suggestions` | GET | List staged skill suggestions |
| `/dream/suggestions/{filename}/accept` | POST | Accept suggestion (creates skill) |
| `/dream/suggestions/{filename}` | DELETE | Dismiss suggestion |
| `/dream/runs` | GET | Run history |

### Workflows

| Route | Method | Description |
|---|---|---|
| `/workflow` | GET | List workflow definitions |
| `/workflow` | POST | Create workflow |
| `/workflow/{path}` | GET / PUT / DELETE | Read / update / delete workflow |
| `/workflow/{path}/trigger` | POST | Manual trigger |
| `/workflow/trigger/{token}` | POST | Webhook trigger (token-based) |
| `/workflow/{path}/runs` | GET | Run history for a workflow |
| `/workflow/{path}/runs/{run_id}` | GET | Single run detail (per-step outputs) |

### Misc

| Route | Method | Description |
|---|---|---|
| `/health` | GET | Liveness |
| `/skills` / `/skills/{name}` | GET | Skill list / body |
| `/graph` | GET | Agent / skill / session graph |

### MCP

| Route | Method | Description |
|---|---|---|
| `/mcp/servers` | GET | List connected MCP servers and their tools |
| `/mcp/servers/{name}/reconnect` | POST | Reconnect a single server |
| `/mcp/refresh` | POST | Re-discover tools from all servers |
| `/mcp/reload` | POST | Hot-reload from config (stop old, start new) |
| `/mcp/resources` | GET | List MCP resources from connected servers |
| `/mcp/resources/{server}?uri=...` | GET | Read an MCP resource |
| `/mcp/prompts` | GET | List MCP prompt templates |
| `/mcp/prompts/{server}/{name}` | POST | Render a prompt template |
| `/mcp/app/{server}?uri=...` | GET | Fetch MCP App HTML |
| `/mcp/tools` | GET | List all MCP + internal tools |
| `/mcp/call-tool` | POST | Call a tool on a server or internal tool |
| `/mcp/internal-resource?uri=...` | GET | Resolve `ui://nexus/*` resource URIs |
| `/mcp/test` | POST | Test a server config without persisting |

### Jobs

| Route | Method | Description |
|---|---|---|
| `/jobs` | GET | List running background jobs |
| `/jobs/{id}/kill` | POST | Kill a running job |

### Skill Wizard

| Route | Method | Description |
|---|---|---|
| `/skills/wizard/discover` | POST | LLM-ranked skill discovery from natural language |
| `/skills/wizard/build` | POST | Agentic skill synthesis (creates hidden session) |

---

## Configuration Guide

The canonical config lives at `~/.nexus/config.toml`:

```toml
[agent]
default_model = "gpt-4o"
max_iterations = 32
# Global per-call output cap. `0` defers to Loom's AgentConfig default.
# Per-model `max_output_tokens` (below) wins when > 0.
default_max_output_tokens = 0

# HTTP server bind + machine identity (see "iOS Client" above).
# "loopback" (default) | "tailscale" (bind only the 100.x Tailscale IP —
# paired native apps connect directly over the tailnet) | an IP literal.
[server]
bind = "loopback"
machine_name = ""          # empty = OS hostname

# Let paired native clients (tailnet) drive bots' browsers through
# /browser/action — click/tap, type, scroll, navigate. Watching the live
# view needs no flag; control does. Loopback is never restricted.
[browser]
remote_control = false

# APNs push for the native iOS app (all four fields required to activate).
# key_path points at the .p8 auth key from your Apple developer account.
# [push.apns]
# key_path = "~/keys/AuthKey_ABC123.p8"
# key_id = "ABC123"
# team_id = "TEAM12345"
# bundle_id = "com.nexus.app"
# environment = "production"   # "sandbox" for Xcode debug builds

[providers.openai]
type = "openai_compat"
base_url = "https://api.openai.com/v1"
api_key_env = "OPENAI_API_KEY"

[providers.anthropic]
type = "anthropic"
base_url = "https://api.anthropic.com"
api_key_env = "ANTHROPIC_API_KEY"

[providers.local]
type = "ollama"
base_url = "http://localhost:11434/v1"

[[models]]
id = "gpt-4o"
provider = "openai"
model_name = "gpt-4o"
tags = ["fast", "capable"]
# Optional: override `[agent].default_max_output_tokens` for this model only.
max_output_tokens = 4096

[[models]]
id = "claude-sonnet"
provider = "anthropic"
model_name = "claude-sonnet-4-20250514"
tags = ["reasoning", "coding"]

# Model routing — intelligent model selection based on rules.
# Automatically switches models based on time, cost, task type, or context.
# See docs/routing.md for detailed configuration guide.
[routing]
enabled = false              # Set true to enable rule-based routing
cost_db_path = "~/.nexus/routing_costs.db"

# Example rule: Use cheap model for simple tasks
[[routing.rules]]
name = "simple-tasks"
model = "gpt-4o-mini"
priority = 20
[routing.rules.condition]
task_patterns = [
    ["contains", "summarize"],
    ["contains", "list"],
    ["contains", "translate"]
]

# Example rule: Use expensive model for coding, but only within budget
[[routing.rules]]
name = "coding-within-budget"
model = "gpt-4o"
priority = 15
[routing.rules.condition]
max_cost = 5.0               # Stay under $5/day
cost_window = "day"
task_patterns = [
    ["contains", "write code"],
    ["contains", "implement"],
    ["regex", "\\bfunction\\b"]
]

# Example rule: Work hours get fast responses
[[routing.rules]]
name = "work-hours"
model = "gpt-4o"
priority = 10
[routing.rules.condition]
time_range = ["09:00", "17:00"]  # 9 AM - 5 PM UTC
days_of_week = [0, 1, 2, 3, 4]   # Monday-Friday

# GraphRAG over the vault. Enabled by default — set `enabled = false` to skip.
[graphrag]enabled = true

# Web search tool. Provider list is iterated in order; DDGS needs no key.
[search]
enabled = true
strategy = "concurrent"  # or "sequential" / "first-success"
[[search.providers]]
type = "ddgs"
[[search.providers]]
type = "brave"
key_env = "BRAVE_API_KEY"
[[search.providers]]
type = "tavily"
key_env = "TAVILY_API_KEY"

# Web scrape tool (Playwright + cookie store at ~/.nexus/cookies/).
# Disabled by default — flip to true and run `uv run scrapling install` for browsers.
[scrape]
enabled = false
mode = "auto"        # "static" | "playwright" | "stealthy" | "auto"
headless = true
timeout = 30
max_content_bytes = 102400

# Git-backed vault history. Disabled by default; can also be toggled from
# Settings → Features. When enabled, every vault write/delete/move commits
# into a private git work-tree at ~/.nexus/.vault-history.
[vault.history]
enabled = false

# Dream system — scheduled background agent for memory consolidation,
# insight extraction, skill refinement, and scenario rehearsal.
# Disabled by default; flip to true to enable.
[dream]
enabled = true
schedule_cron = "0 3 * * *"          # 3 AM daily
model_id = ""                         # blank = use default model
context_budget_tokens = 8000          # max input context per phase
max_output_tokens = 4000              # max dream output per phase
max_duration_seconds = 300            # hard timeout per run
daily_token_budget = 500000           # cumulative token spend limit

# MCP (Model Context Protocol) — connect to external MCP servers and/or
# expose Nexus tools as an MCP server.
[mcp]
server_enabled = false                 # expose Nexus tools to external hosts (loopback only)
server_port = 18990                    # MCP server bind port
# server_expose = ["read-only"]        # or an explicit tool-name list; ["read-only"] = curated preset
                                       # HITL-adjacent tools (terminal, ask_user, …) are never exposed

[mcp.servers.my-server]
transport = "stdio"                    # "stdio" | "sse" | "streamable-http"
command = ["npx", "-y", "@example/mcp-server"]   # for stdio (single argv list)
# url = "http://localhost:3000/mcp"    # for sse / streamable-http
# env = { API_KEY = "$MY_SERVER_KEY" } # $NAME resolved from shell env or secrets store
# headers = { Authorization = "Bearer $TOKEN" }

# External coding-agent delegation (agent_delegate tool). {task} placeholder
# is required; {model} optional. Bypass-permission flags trigger a confirm card.
[delegate.agents.claude]
command = ["claude", "-p", "{task}", "--output-format", "json"]
timeout_s = 900

[delegate.agents.codex]
command = ["codex", "exec", "{task}"]
timeout_s = 900

[delegate.agents.opencode]
command = ["opencode", "run", "{task}"]
timeout_s = 900

# Voice output (TTS via bundled Piper). Acks are spoken confirmations
# for voice-input turns (start + completion).
[tts]
enabled = true                         # master switch; hides TTS buttons when false
ack_enabled = true                     # spoken acks for voice turns
ack_mode = "voice"                     # "voice" = only voice turns | "always" = every turn
ack_model = ""                         # fast model for ack LLM calls (blank = default)
voice_language = ""                    # override auto-detection (e.g. "pt", "en")
```

### Environment Variable Override

When **all three** are set, they override the config file:

```bash
export NEXUS_LLM_BASE_URL="https://api.openai.com/v1"
export NEXUS_LLM_API_KEY="sk-..."
export NEXUS_LLM_MODEL="gpt-4o"
```

### Data Directory Layout

```
~/.nexus/
├── config.toml          # Main configuration
├── secrets.toml         # API keys (0600)
├── settings.json        # UI preferences (YOLO mode, theme)
├── sessions.sqlite      # Sessions + messages + FTS + pins + feedback + share tokens
├── vault/               # Markdown knowledge base
│   └── <folder>/.nexus-graph/   # Per-folder ontology-isolated graph (when opened)
├── vault_index.sqlite   # FTS5 search index
├── vault_meta.sqlite    # Tag + backlink index
├── .vault-history/      # Git work-tree of vault mutations (only if [vault.history] enabled)
├── graphrag/            # Vault-wide GraphRAG store (entities + relations + embeddings)
├── skills/              # Agent skills
├── dream_state.sqlite   # Dream run history, budget tracking, explored territory
├── workflow_runs.sqlite # Workflow execution history, per-step outputs
├── local_llm/           # Downloaded GGUFs
├── push/                # VAPID keys + subscriptions
├── cookies/              # Exported browser cookies (Netscape format, per domain)
├── native-host/          # Chrome native messaging host for cookie extension
├── tts/                  # Downloaded Piper ONNX voice files
├── nexus-daemon.pid
└── nexus-daemon.log
```

API keys are referenced by environment variable name (`api_key_env`), never stored inline. The secrets store at `~/.nexus/secrets.toml` is 0600 permission-guarded.

---

## License

Licensed under the [Business Source License 1.1](LICENSE). The BSL permits non-production use, evaluation, and development. Production use that competes with the Licensor's own managed offering requires a commercial license. On the change date (2030-05-04) the license converts to Apache 2.0.

```
Copyright 2024 Nino Coelho

Business Source License 1.1
See LICENSE for full terms.
```
