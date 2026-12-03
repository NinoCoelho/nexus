"""Nexus config Pydantic schema models and default config.

Extracted from config_file.py to keep that module under 300 LOC.
All symbols are re-exported from config_file for backward compatibility.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Tier = Literal["fast", "balanced", "heavy"]


class ModelEntry(BaseModel):
    id: str
    provider: str
    model_name: str
    tags: list[str] = Field(default_factory=list)
    # Capability-probe cache (see providers/probe.py): tag -> confirmed?
    # Written by the lazy background probe; manual ``tags`` always win over
    # a probe result because resolution unions both sources.
    probed: dict[str, bool] = Field(default_factory=dict)
    probed_at: str = ""
    tier: Tier = "balanced"
    notes: str = ""
    # Total context window in tokens (input + output). Used for pre-flight
    # overflow detection so the agent can refuse a turn whose history won't
    # fit instead of letting the upstream return an empty 200. For local
    # GGUF models also passed to llama-server as ``--ctx-size`` at start
    # (Stop/Start to apply changes). 0 = unknown / use server default.
    context_window: int = 0
    # Per-model output cap forwarded as ``max_tokens`` on the LLM request.
    # 0 = fall through to ``AgentConfig.default_max_output_tokens``.
    max_output_tokens: int = 0
    # User-asserted: this model serves embeddings (e.g. all-MiniLM, bge).
    # Gates which models the UI offers for the embedding role; chat-only
    # models (gpt-4o, glm-4.7, etc.) should leave this false.
    is_embedding_capable: bool = False
    # Speculative decoding type for local GGUF models. When set (e.g.
    # ``"draft-mtp"``), passed to llama-server as ``--spec-type``.
    # Auto-detected from GGUF metadata on first start; user can override.
    spec_type: str = ""
    # Number of draft tokens for speculative decoding. Passed to
    # llama-server as ``--spec-draft-n-max``. Auto-detected from the
    # GGUF ``nextn_predict_layers`` metadata.
    spec_draft_n_max: int = 0


AuthKind = Literal["api", "oauth", "iam", "anonymous"]


class ProviderConfig(BaseModel):
    base_url: str = ""
    api_key_env: str = ""
    use_inline_key: bool = False
    # Name of an entry in the credential store (~/.nexus/secrets.toml) to use
    # for this provider's API key. When set, takes precedence over the legacy
    # ``use_inline_key`` and ``api_key_env`` paths — the resolver consults
    # ``secrets.resolve(credential_ref)`` (env-first, store fallback). Older
    # configs without this field keep working unchanged.
    credential_ref: str | None = None
    type: str = "openai_compat"  # legacy free-form; superseded by ``runtime_kind``

    # Provider-wizard fields (PR 1 of the wizard refactor). These are
    # populated by the wizard or by the lazy migration in
    # ``config_file._parse``; older configs load with safe defaults so
    # behavior is unchanged until the user re-saves.
    catalog_id: str | None = None
    # Picks the LLM client class. Falls back to ``type`` when empty.
    runtime_kind: str = ""
    auth_kind: AuthKind = "api"
    # Points into ``secrets.toml`` at a JSON-encoded OAuth bundle written
    # by ``secrets.set_oauth``. Only used when ``auth_kind == "oauth"``.
    oauth_token_ref: str | None = None
    # IAM-flavored config (auth_kind == "iam"). Reused across AWS / GCP /
    # Azure with vendor-specific keys in ``iam_extra``.
    iam_profile: str = ""
    iam_region: str = ""
    iam_extra: dict[str, str] = Field(default_factory=dict)

    # Filesystem path to a locally installed model, for runtimes that load
    # weights in-process instead of talking to an endpoint
    # (``runtime_kind == "mlx"``). Mutually exclusive with ``base_url`` in
    # practice: an in-process provider has no URL.
    model_path: str = ""


class AgentConfig(BaseModel):
    default_model: str = ""
    last_used_model: str = ""
    max_iterations: int = 16
    # Sampling temperature. 0.0 keeps tool-calling deterministic — bumping it
    # introduces creativity at the cost of brittle JSON args, so most users
    # should leave it at 0.
    temperature: float = 0.0
    # OpenAI-compat sampling. Frequency penalty mitigates token-degeneracy
    # loops (e.g. deepseek-coder spitting "@@@@@…" with temp=0). Sent only
    # when non-zero so strict gateways aren't tripped by no-op fields.
    frequency_penalty: float = 0.3
    presence_penalty: float = 0.0
    # Streaming runaway-repetition guard. If the tail of the assistant's
    # generation is a single short pattern (≤8 chars) repeated for at least
    # this many characters, abort the stream with finish_reason=stop. Set 0
    # to disable.
    anti_repeat_threshold: int = 200
    # Global per-call output cap forwarded as ``max_tokens`` to the LLM.
    # 0 = unset (computed fallback: see ``overflow.smart_output_cap`` — the
    # model family's ceiling bounded by the window's reply room). Per-model
    # overrides on ``ModelEntry.max_output_tokens`` win when > 0.
    default_max_output_tokens: int = 0
    # Auto-continue rounds when a reply is truncated by the output cap
    # (``stop_reason=length``). The loop silently resumes the model and
    # stitches the text into one reply, so the user never sees a truncation
    # banner. 0 disables; 2 recovers ~98% of truncations without risking the
    # runaway loop a repetitive model could otherwise produce.
    auto_continue_max: int = 2
    # Model id (matches a [[models]] entry) designated as the OCR / vision
    # worker. Empty = no model is wired up; nexus.ocr falls back to whatever
    # else is in [ocr] or returns no-op. Set via the "Vision" toggle in the
    # models settings table.
    vision_model: str = ""
    # Per-turn cumulative token budget for tool results. When the total
    # tool-result text in a single turn exceeds this threshold (estimated
    # tokens), the agent receives a system hint to synthesize with what it
    # has instead of calling more tools. 0 = disabled (no budget).
    tool_budget_tokens: int = 15_000
    # Cross-turn cumulative token budget. When total tool-result tokens
    # across the entire session history exceed this threshold, the agent
    # triggers compact_and_summarize before starting the next turn.
    # Prevents the death spiral where scraped content accumulates across
    # turns without cleanup. 0 = disabled.
    session_tool_budget_tokens: int = 50_000
    # Soft full-context auto-compact threshold (percent of the usable
    # window). When the estimated input for the next turn crosses this,
    # compact_and_summarize runs before the turn starts — countering
    # context rot (degraded recall well before the hard overflow) the way
    # Claude Code's auto-compact does. A 15% token-growth hysteresis
    # prevents re-triggering every turn once near the line. 0 = disabled.
    auto_compact_threshold_pct: int = 85
    # Bot→bot cascade budget for team (group) chats: how many chained team
    # passes (round fan-out + mention cascade) one runner may chain. When a
    # bot's reply @mentions a colleague, the colleague answers in turn —
    # this cap keeps bots from conversing forever; when it's reached the
    # chat shows a cap note and the user can grant more rounds
    # (POST /sessions/{sid}/team/continue, or replying "continuar" on
    # Telegram). 0 disables the cascade entirely.
    bot_cascade_max: int = 15
    # Model id (matches a [[models]] entry) used for context summarization.
    # Summarization runs on the critical path of a user turn and only needs
    # ~1024 structured output tokens, so a small fast model is a better fit
    # than the main reasoning model. Empty = reuse the turn's own model.
    # Falls back to the turn's model automatically if this one errors or
    # returns nothing, so a misconfigured value can't lose a summary.
    compact_model: str = ""
    # Request provider-side prompt caching for the stable prefix of the
    # system prompt and the tool schemas (the advertised tool set + stable
    # prompt prefix that is otherwise re-billed in full on every LLM call,
    # including every iteration of a single turn). Anthropic and Bedrock take
    # explicit cache breakpoints; OpenAI-compatible providers cache
    # automatically and ignore this. Turn off if a gateway rejects the cache
    # fields.
    prompt_cache: bool = True
    # Agent-facing recall over conversation history (history_recall tool):
    # full-text search across ALL sessions plus the compaction archive, with
    # verbatim fetch by ref. This is what makes summarization/elision safe —
    # removed detail stays reachable. 0-risk toggle: off = tool not
    # registered.
    history_recall: bool = True
    # Progressive tool disclosure: advertise only a core tool set to the LLM
    # and serve everything else through a single tool_search tool (RAG-MCP /
    # ScaleMCP pattern — cuts the ~15K-token per-call tool-schema block to a
    # fraction and improves selection accuracy at scale). Hidden tools remain
    # fully dispatchable; their schemas arrive as tool_search result text.
    tool_discovery: bool = True
    # How discovered tools become callable. ADVANCED.
    #   "sticky" — discovered tools are appended to the advertised set for
    #       the rest of the session. Works on every provider (including ones
    #       that constrain generation to declared tool names). Costs ~300
    #       tokens per discovered tool and one prompt-cache re-write each.
    #   "pure" — the advertised set never changes after session start: zero
    #       overhead, byte-identical cached prefix. Relies on the provider
    #       passing through tool calls to names that were not declared
    #       (Anthropic does; some OpenAI-compat servers do not).
    tool_advertisement: Literal["sticky", "pure"] = "sticky"
    # Cap on total advertised tools in sticky mode (core + discovered).
    # Beyond the cap, further discoveries are served result-only.
    tool_discovery_sticky_max: int = 28
    # Override the always-advertised core tool set. Empty = built-in default
    # (ask_user, notify_user, page, terminal, vault_read/write/list/search,
    # skills_list, skill_view, spawn_subagents, context_status, fork_session,
    # history_recall, tool_search). Unknown names are warned and dropped.
    core_tools: list[str] = Field(default_factory=list)
    # Idle checkpoint: when a session resumes after this many idle hours AND
    # its history is at least in the yellow zone, compact_and_summarize runs
    # before the turn so days-old chats resume in a fresh, cheap window
    # (Claude Code's idle compaction). 0 = disabled.
    idle_compact_hours: float = 12.0

    # Team (group-chat) auto-router: when a team session has mode="auto" and
    # a message @mentions nobody, an embedding router (fastembed, local CPU,
    # ~15-30 ms) picks the most relevant member — single, several, or fail-open
    # to the lead. Off = teams behave as today (lead / round only).
    team_router: bool = True
    # Minimum cosine for a member to be considered (calibrated from eval
    # fixtures; MiniLM cosseno gira ~0.42 para "relevante").
    team_router_threshold: float = 0.42
    # Min gap between top-1 and top-2 for a single pick; below it → several
    # members answer (top-2 both above threshold). Calibrated on ~90 real
    # labelled messages: 0 wrong routings at 0.06-0.08.
    team_router_margin: float = 0.08


class GraphRAGEmbeddingConfig(BaseModel):
    provider: str = "builtin"
    model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    base_url: str = ""
    key_env: str = ""
    dimensions: int = 384


class GraphRAGExtractionConfig(BaseModel):
    model: str | None = None
    provider: str = "ollama"
    base_url: str = "http://localhost:11434/v1"
    key_env: str = ""
    max_gleanings: int = 1


class GraphRAGOntologyConfig(BaseModel):
    # Source of truth for the ontology lives at
    # ``~/.nexus/vault/_system/ontology/`` (entity_types.csv,
    # relations.csv, INSTRUCTIONS.md, meta.json) and is editable by the
    # user and the agent (via the ``ontology_manage`` tool). The fields
    # below are kept ONLY as the seed used the first time the vault
    # ontology folder is created. After seeding, ``OntologyStore`` is
    # the authoritative reader during ``graphrag_manager.initialize``.
    entity_types: list[str] = Field(default_factory=lambda: [
        "person", "organization", "project", "note", "concept",
        "technology", "decision", "event", "source", "task",
    ])
    core_relations: list[str] = Field(default_factory=lambda: [
        "mentions", "about", "uses", "depends_on", "part_of",
        "belongs_to", "authored_by", "cites", "derived_from",
        "supports", "contradicts", "decided_in", "related_to",
    ])
    allow_custom_relations: bool = True


class GraphRAGResolutionConfig(BaseModel):
    """Staged entity resolution: exact alias → prototype embedding → LLM."""

    enabled: bool = True
    auto_merge_threshold: float = 0.86
    llm_threshold: float = 0.75


class GraphRAGConflictConfig(BaseModel):
    """Write-time fact-conflict detection with a human review queue."""

    enabled: bool = True


class GraphRAGConfig(BaseModel):
    # Default to on: the .app bundle ships fastembed + spaCy pre-cached and
    # `uv sync` pulls them in for dev, so the builtin embedder + extractor
    # work offline with zero config. Keeping this False meant fresh installs
    # showed "GraphRAG not ready" on first launch even though everything
    # needed was already on disk.
    enabled: bool = True
    embedding_model_id: str = ""
    extraction_model_id: str = ""
    embeddings: GraphRAGEmbeddingConfig = Field(default_factory=GraphRAGEmbeddingConfig)
    extraction: GraphRAGExtractionConfig = Field(default_factory=GraphRAGExtractionConfig)
    ontology: GraphRAGOntologyConfig = Field(default_factory=GraphRAGOntologyConfig)
    resolution: GraphRAGResolutionConfig = Field(default_factory=GraphRAGResolutionConfig)
    conflicts: GraphRAGConflictConfig = Field(default_factory=GraphRAGConflictConfig)
    max_hops: int = 2
    context_budget: int = 3000
    top_k: int = 10
    chunk_size: int = 1000


class SearchProviderEntry(BaseModel):
    type: str = "ddgs"
    key_env: str = ""
    timeout: float = 10.0


class SearchConfig(BaseModel):
    enabled: bool = True
    strategy: str = "concurrent"
    providers: list[SearchProviderEntry] = Field(
        default_factory=lambda: [SearchProviderEntry()]
    )


class ScrapeConfig(BaseModel):
    enabled: bool = True
    mode: str = "auto"
    headless: bool = True
    timeout: int = 30
    max_content_bytes: int = 8192
    max_scrape_calls: int = 3


class RemoteTranscriptionConfig(BaseModel):
    base_url: str = ""
    api_key_env: str = ""
    model: str = "whisper-1"


class TranscriptionConfig(BaseModel):
    mode: Literal["local", "remote"] = "local"
    model: str = "base"  # faster-whisper size: tiny/base/small/medium/large-v3
    language: str | None = None
    device: Literal["cpu", "cuda", "auto"] = "auto"
    compute_type: str = "int8"
    remote: RemoteTranscriptionConfig = Field(default_factory=RemoteTranscriptionConfig)


class TTSConfig(BaseModel):
    """Voice output settings — intentionally minimal.

    The engine is fixed (bundled Piper). The two default voices
    (en_GB-northern_english_male-medium, pt_BR-faber-medium) auto-download
    on first daemon start. Language is auto-detected per utterance via
    ``langdetect``.
    """
    # Master switch. When False, click-to-listen buttons hide and no
    # spoken acknowledgments fire.
    enabled: bool = True
    # Speak short feedback when a turn was started from a *voice* message
    # (start + completion). Always-on when enabled — no per-kind toggles.
    ack_enabled: bool = True
    # When "voice", acks only fire on voice-input turns (classic behaviour).
    # When "always", the agent speaks its completion summary on every turn,
    # even when the user typed — useful for hands-free / accessibility use.
    ack_mode: Literal["voice", "always"] = "voice"
    # Model used for voice ack LLM calls (start + completion). Empty string
    # falls back to the agent's default_model. Setting a fast/cheap model
    # (e.g. gpt-4o-mini, claude-3-5-haiku) keeps ack latency low.
    ack_model: str = ""
    # Override language for spoken acks. Empty → auto-detect via langdetect.
    # Set to a 2-letter code (e.g. "pt") to skip detection and always use
    # that language — useful when langdetect misidentifies short utterances.
    voice_language: str = ""
    # Where the downloaded ONNX voice files live. Empty → ~/.nexus/tts/piper/.
    voices_dir: str = ""


class VaultHistoryConfig(BaseModel):
    # When enabled, every vault mutation (write/delete/move) produces a git
    # commit in a separate work-tree at ~/.nexus/.vault-history. Disabled by
    # default — most users won't need it. See vault_history.py.
    enabled: bool = False


class VaultConfig(BaseModel):
    history: VaultHistoryConfig = Field(default_factory=VaultHistoryConfig)
    # Watch the vault tree for external changes (Syncthing/rsync/Obsidian)
    # and auto-reindex FTS/tags/graph shortly after writes settle. Disable
    # only to troubleshoot watcher-related issues. See vault_watch.py.
    watch: bool = True


class UIConfig(BaseModel):
    # Preferred display language for UI labels, HTTP error messages, and the
    # LLM's user-facing replies. The agent receives this via the system prompt
    # so chat replies and ask_user form labels come back in the right language
    # without us having to translate model output. Defaults to English.
    language: Literal["en", "pt-BR"] = "en"


class LocationConfig(BaseModel):
    city: str = ""
    region: str = ""
    country: str = ""
    timezone: str = ""
    lat: float = 0.0
    lon: float = 0.0
    disabled: bool = False


class DreamConfig(BaseModel):
    enabled: bool = True
    schedule_cron: str = "0 3 * * *"
    min_sessions_since_last: int = 5
    model_id: str = ""
    context_budget_tokens: int = 8000
    max_output_tokens: int = 4000
    max_duration_seconds: int = 300
    daily_token_budget: int = 500000
    write_mode: Literal["direct", "stage"] = "direct"


class DelegateAgentConfig(BaseModel):
    """Headless command template for one external coding agent CLI.

    ``command`` supports ``{task}`` (required) and ``{model}`` placeholders,
    replaced at dispatch. Values in ``env`` are ``$NAME``-resolved through
    ``secrets.resolve`` (env-first) at the subprocess boundary — never
    inlined into the command string.
    """

    command: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    timeout_s: int = 900
    default_model: str = ""


class DelegateConfig(BaseModel):
    """External agent delegation (``[delegate]`` config section).

    Agents are configured under ``[delegate.agents.<name>]``. Empty by
    default — the ``agent_delegate`` tool is only registered when at least
    one agent is configured (same pattern as ``acp_call``).
    """

    agents: dict[str, DelegateAgentConfig] = Field(default_factory=dict)
    # Async-by-default: agent_delegate returns immediately with a job id and
    # a live log reference; completion is polled via delegate_status. Set
    # true to restore the old blocking-turn behavior.
    default_wait: bool = False
    # Watchdog for async (wait=false) delegations — kills the subprocess only
    # when a run genuinely exceeds this many seconds; the turn is never
    # blocked. Per-call `timeout_s` overrides it.
    max_run_seconds: int = 1800
    # What happens when an async delegate job finishes: "report" publishes a
    # delegate_done event on the originating session and chains a follow-up
    # turn so the agent reads the result and reports in chat (queued if a
    # turn is already running). "silent" keeps the poll-only behavior.
    on_complete: Literal["report", "silent"] = "report"
    # Inline-output cap. Full transcripts larger than this are written to
    # ``vault/.tool-cache/delegate-<agent>-<ts>.md`` and returned as a
    # ``vault://`` pointer, matching the microcompaction contract.
    max_inline_chars: int = 8000
    # Substrings that mark a bypass-permissions invocation; such calls go
    # through HITL confirm first (YOLO mode auto-approves).
    dangerous_flags: list[str] = Field(
        default_factory=lambda: [
            "--dangerously-skip-permissions",
            "--yolo",
            "--full-auto",
            "--auto-accept",
        ]
    )


class McpServerEntry(BaseModel):
    transport: Literal["stdio", "sse", "streamable-http"] = "stdio"
    command: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True


class McpConfig(BaseModel):
    servers: dict[str, McpServerEntry] = Field(default_factory=dict)
    server_enabled: bool = False
    server_port: int = 18990
    server_expose: list[str] = Field(default_factory=list)
    server_auth_token: str = ""


class BrokerConfig(BaseModel):
    url: str = "https://nexus-broker.dev"
    poll_interval_seconds: int = 30


class TelegramConfig(BaseModel):
    enabled: bool = False
    # Env var (or ~/.nexus/secrets.toml key) holding the bot token — never inline.
    bot_token_env: str = "TELEGRAM_BOT_TOKEN"
    allowed_user_ids: list[int] = Field(default_factory=list)
    poll_timeout_seconds: int = 25
    # Progressively edit the reply message as the agent streams.
    stream_edits: bool = True
    # Optional httpx proxy for regions where api.telegram.org is unreachable.
    proxy_url: str = ""
    # Reply "not authorized" to ignored users (off = silently ignore).
    deny_message: bool = True
    # Reaction placed on each accepted message (👀) while its turn runs;
    # must be one of Telegram's bot-allowed reaction emojis. Empty = no ack.
    ack_reaction: str = "👀"
    # Voice notes are transcribed into the turn; when true, the reply is
    # also synthesized (TTS) and sent back as a voice note.
    voice_replies: bool = True
    # LLM rewrite of voice replies for natural speech: "auto" only when
    # the reply is messy (markdown/emoji/units), "always" every reply,
    # "off" never. Uses [tts].ack_model.
    voice_speechify: Literal["auto", "always", "off"] = "auto"
    # Voice-note content: "answer" condenses the reply into a question-
    # aware spoken answer via the ack model (the chat already shows the
    # full text); "read" speaks the reply as-is.
    voice_reply_mode: Literal["answer", "read"] = "answer"
    # Mirror web-UI turns to the bound chat: the user's message is echoed
    # and the streamed reply quotes it. Applies to a binding's active
    # session (DM master chat or topic).
    web_sync: bool = True


class CoordinatorConfig(BaseModel):
    """The coordinator ("master chat") — one designated session that can
    inspect projects/sessions, dispatch turns into them, and sweep
    proactively. Bound to the owner's Telegram DM when Telegram is on."""

    enabled: bool = False
    # Session id of the master chat; auto-provisioned (and persisted here)
    # on first use when empty.
    session_id: str = ""
    # Display name for the master chat (session title + UI badge + prompt).
    name: str = "Master"
    # Free-text personality: tone, how it addresses you, focus areas.
    # Injected into the coordinator's system prompt verbatim.
    persona: str = ""
    # Periodic read-only sweep that digests activity and messages you on
    # Telegram. 0 disables sweeps regardless of the driver schedule.
    sweep_interval_minutes: int = 120
    # Local-time window during which sweeps stay silent ("23:00-08:00").
    quiet_hours: str = ""
    # session_dispatch tool names that run without asking (HITL) — empty
    # means every dispatch with side effects asks first.
    auto_approve: list[str] = Field(default_factory=list)
    # Model id (matches a [[models]] entry) used for the periodic sweep.
    # A sweep reads state and writes a <150-word digest, so it does not need
    # the main reasoning model; it is also the most frequent LLM work in the
    # app. Empty = use agent.default_model. Same pattern as
    # [agent].compact_model and [tts].ack_model.
    sweep_model: str = ""


class BrowserConfig(BaseModel):
    """The managed-Chrome computer-use subsystem (``browser`` tool).

    One Chrome process per context: ``main`` (coordinator master chat +
    unprojected sessions, on ``cdp_port`` with the legacy
    ``~/.nexus/chrome-profile`` profile) and one per project (dedicated
    profiles under ``~/.nexus/browser-profiles/``, ports allocated above
    ``cdp_port``)."""

    enabled: bool = True
    # CDP port of the *main* instance. 9223 = the historical
    # chrome-devtools port (see cdp_fill.DEFAULT_CDP_PORT) so saved
    # logins and the site-credentials CDP fill keep working; project
    # instances scan upward from here.
    cdp_port: int = 9223
    # Stop an idle Chrome process after this many minutes so N projects
    # don't leave N Chromes running forever. 0 = keep alive (spec
    # default; the profile persists so relaunch is cheap either way).
    idle_shutdown_minutes: int = 30
    # Let *non-loopback* authenticated clients (paired native app over
    # the tailnet) drive browsers through POST /browser/action — click,
    # type, scroll, navigate. The live stream stays watch-only either
    # way; this gates the control channel. Loopback clients are never
    # restricted.
    remote_control: bool = False
    # Policy for the managed `browser` tool when the current turn was
    # launched from the Chrome side-panel extension. The side panel
    # already lives in the user's real browser (the `page` tool works
    # on the actual tab); spinning up the separate CDP Chrome there is
    # almost never what the user wants. "refuse" (default) blocks it
    # outright with an explanatory error, "ask" lets the model retry
    # with approved=true after an explicit user confirmation, "allow"
    # disables the gate.
    extension_policy: str = "refuse"


class ApnsSettings(BaseModel):
    """APNs credentials for the native iOS app (token-based .p8 auth).

    All four fields are required for the channel to activate; any missing
    field means "not configured" and the app falls back to foreground-only
    notifications. The .p8 key never leaves the machine.
    """

    # Path to the APNs auth key downloaded from apple.com (e.g. ~/keys/AuthKey_ABC123.p8).
    key_path: str = ""
    # Key ID from the developer account (10 chars, printed on the .p8 page).
    key_id: str = ""
    # Apple Developer Team ID (10 chars).
    team_id: str = ""
    # The app's bundle identifier — becomes the apns-topic header.
    bundle_id: str = ""
    # "production" (App Store/TestFlight) or "sandbox" (Xcode debug builds).
    environment: str = "production"


class PushConfig(BaseModel):
    """Push notification delivery channels.

    Web Push (VAPID) needs no config — keys are auto-generated at
    ``~/.nexus/push.json``. APNs (native iOS) is configured here.
    """

    apns: ApnsSettings = Field(default_factory=ApnsSettings)


class ServerConfig(BaseModel):
    """HTTP server bind + machine identity.

    ``bind`` selects where uvicorn listens:

    * ``"loopback"`` (default) — 127.0.0.1 only; remote access via tunnels,
      exactly the pre-existing security model.
    * ``"tailscale"`` — the machine's Tailscale IPv4 (100.64.0.0/10) only.
      Unreachable from the LAN/public internet; tailnet devices must still
      present the pairing token (``~/.nexus/client_token``, see pairing.py).
    * an IP/hostname literal — power users; the token gate still applies.

    Resolution lives in ``nexus.server.bind`` (tailscale CLI + interface
    scan). Takes effect on the next serve/daemon start.
    """

    bind: str = "loopback"
    # Friendly machine name surfaced in the pairing QR and /status (empty =
    # OS hostname).
    machine_name: str = ""


class RoutingRule(BaseModel):
    """A single routing rule that matches requests to a model.

    Rules are evaluated in priority order (higher first). The first rule
    whose match criteria are satisfied selects the model for that turn.
    """

    name: str = ""
    # Match criteria: dict of key-value pairs to match against turn context.
    # Empty dict matches everything. Supported keys depend on routing implementation.
    match: dict[str, Any] = Field(default_factory=dict)
    # Model id (matches a [[models]] entry) to route to when this rule matches.
    model: str = ""
    # Higher priority rules are evaluated first. Ties are broken by definition order.
    priority: int = 0
    # Disabled rules are skipped during evaluation.
    enabled: bool = True


class RoutingFallback(BaseModel):
    """Fallback model selection when no routing rules match."""

    # Model id to use when no rules match. Empty = use agent.default_model.
    model: str = ""


class RoutingConfig(BaseModel):
    """Model routing configuration.

    Three modes:
    * ``"user-defined"`` — evaluate routing rules; fall back to default_model.
    * ``"auto"`` — automatic routing based on model capabilities (future).
    * ``"manual"`` — always use agent.default_model; ignore rules.
    """

    mode: Literal["user-defined", "auto", "manual"] = "manual"
    rules: list[RoutingRule] = Field(default_factory=list)
    fallback: RoutingFallback = Field(default_factory=RoutingFallback)


class NexusConfig(BaseModel):
    agent: AgentConfig = Field(default_factory=AgentConfig)
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    models: list[ModelEntry] = Field(default_factory=list)
    graphrag: GraphRAGConfig = Field(default_factory=GraphRAGConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    scrape: ScrapeConfig = Field(default_factory=ScrapeConfig)
    transcription: TranscriptionConfig = Field(default_factory=TranscriptionConfig)
    tts: TTSConfig = Field(default_factory=TTSConfig)
    vault: VaultConfig = Field(default_factory=VaultConfig)
    ui: UIConfig = Field(default_factory=UIConfig)
    location: LocationConfig = Field(default_factory=LocationConfig)
    dream: DreamConfig = Field(default_factory=DreamConfig)
    mcp: McpConfig = Field(default_factory=McpConfig)
    delegate: DelegateConfig = Field(default_factory=DelegateConfig)
    broker: BrokerConfig = Field(default_factory=BrokerConfig)
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)
    coordinator: CoordinatorConfig = Field(default_factory=CoordinatorConfig)
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    push: PushConfig = Field(default_factory=PushConfig)
    routing: RoutingConfig = Field(default_factory=RoutingConfig)


# Fresh install starts with providers configured but NO models.
# Users discover and add models through the UI (or CLI).
_DEFAULT_CONFIG = NexusConfig(
    agent=AgentConfig(
        default_model="",
        last_used_model="",
        max_iterations=16,
    ),
    providers={
        "openai": ProviderConfig(
            base_url="https://api.openai.com/v1",
            api_key_env="OPENAI_API_KEY",
            type="openai_compat",
        ),
        "anthropic": ProviderConfig(
            api_key_env="ANTHROPIC_API_KEY",
            type="anthropic",
        ),
        "ollama": ProviderConfig(
            base_url="http://localhost:11434",
            api_key_env="",
            type="ollama",
        ),
    },
    models=[],
)


def default_config() -> NexusConfig:
    return _DEFAULT_CONFIG.model_copy(deep=True)
