"""Tool registry builder — registers Nexus tool handlers into a loom ToolRegistry."""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any, Callable

from loom.tools.base import ToolHandler, ToolResult
from loom.tools.registry import ToolRegistry

from nexus.agent.llm import ToolSpec

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from loom.home import AgentHome
    from loom.permissions import AgentPermissions


class _SimpleToolHandler(ToolHandler):
    """Adapts a sync or async callable(args: dict) -> str into loom ToolHandler."""

    def __init__(self, spec: ToolSpec, fn: Any) -> None:
        self._spec = spec
        self._fn = fn

    @property
    def tool(self) -> ToolSpec:
        return self._spec

    async def invoke(self, args: dict) -> ToolResult:
        import inspect

        result = self._fn(args)
        if inspect.isawaitable(result):
            result = await result
        text = result if isinstance(result, str) else json.dumps(result)
        return ToolResult(text=text)


class AgentHandlers:
    """Mutable holder for late-bound HITL handlers.

    Built once and shared between the tool registry closures and the
    Agent façade.  When ``app.py`` sets ``agent._ask_user_handler``,
    the corresponding attribute here is updated so all registry
    closures see the new value without a registry rebuild.
    """

    def __init__(
        self,
        ask_user: Any | None = None,
        terminal: Any | None = None,
        dispatcher: Any | None = None,
        subagent_runner: Any | None = None,
        delegate_job_tracker: Any | None = None,
        delegate_publish: Any | None = None,
        delegate_on_complete: Any | None = None,
        notify_user: Any | None = None,
        hb_manager_getter: Any | None = None,
        page: Any | None = None,
        site_credentials: Any | None = None,
        coordinator_getter: Any | None = None,
        browser: Any | None = None,
    ) -> None:
        self.ask_user = ask_user
        self.terminal = terminal
        self.notify_user = notify_user
        self.dispatcher = dispatcher
        self.subagent_runner = subagent_runner
        self.delegate_job_tracker = delegate_job_tracker
        self.delegate_publish = delegate_publish
        self.delegate_on_complete = delegate_on_complete
        self.hb_manager_getter = hb_manager_getter
        self.page = page
        self.site_credentials = site_credentials
        self.coordinator_getter = coordinator_getter
        self.browser = browser


def build_tool_registry(
    *,
    skill_registry: Any,
    handlers: AgentHandlers,
    search_cfg: Any | None = None,
    scrape_cfg: Any | None = None,
    browser_cfg: Any | None = None,
    home: "AgentHome | None" = None,
    permissions: "AgentPermissions | None" = None,
    tool_allowlist: set[str] | None = None,
) -> ToolRegistry:
    """Build a loom ToolRegistry populated with all Nexus tools.

    HITL handler closures read from ``handlers`` at dispatch time, so
    late-binding by the server (setting ``handlers.ask_user`` after
    registry construction) takes effect on the next tool call.

    ``tool_allowlist`` restricts the result to those tool names (``None`` =
    everything). Used by the coordinator sweep, whose read-only digest needs
    inspection and vault reads but was paying for all ~15K tokens of tool
    schemas on every one of its iterations.
    """
    from nexus.agent.ask_user_tool import ASK_USER_TOOL, parse_parked_sentinel
    from nexus.agent.loop import SKILL_MANAGE_TOOL
    from nexus.agent.notify_user_tool import NOTIFY_USER_TOOL
    from nexus.agent.page_tool import PAGE_TOOL
    from nexus.agent.site_credentials_tool import SITE_CREDENTIALS_TOOL
    from nexus.skills.manager import SkillManager
    from nexus.tools.acp_call import ACP_CALL_TOOL, acp_call, acp_is_configured
    from nexus.tools.calendar_tool import CALENDAR_MANAGE_TOOL, handle_calendar_tool
    from nexus.tools.context_tool import (
        CONTEXT_STATUS_TOOL,
        FORK_SESSION_TOOL,
        handle_context_status,
        handle_fork_session,
    )
    from nexus.tools.csv_tool import CSV_TOOL, handle_csv_tool
    from nexus.tools.dashboard_tool import DASHBOARD_MANAGE_TOOL, handle_dashboard_tool
    from nexus.tools.datatable_tool import DATATABLE_MANAGE_TOOL, handle_datatable_tool
    from nexus.tools.dispatch_card_tool import DISPATCH_CARD_TOOL, handle_dispatch_card_tool
    from nexus.tools.heartbeat_tool import HEARTBEAT_MANAGE_TOOL, handle_heartbeat_manage_tool
    from nexus.tools.history_recall_tool import HISTORY_RECALL_TOOL, handle_history_recall
    from nexus.tools.http_call import HTTP_CALL_TOOL, HttpCallHandler
    from nexus.tools.trigger_tool import (
        DELETE_TRIGGER_TOOL,
        TRIGGER_INFO_TOOL,
        TRIGGER_TOOL,
        get_engine_getter,
        # The three handlers were missing here while the wrappers below called
        # them, so trigger / trigger_info / delete_trigger raised NameError on
        # every call and had never worked. Every neighbouring import pulls in
        # both spec and handler; this line was the lone exception.
        handle_delete_trigger,
        handle_trigger,
        handle_trigger_info,
    )
    from nexus.tools.team_package import TEAM_PACKAGE_TOOL, handle_team_package
    from nexus.tools.kanban_query_tool import KANBAN_QUERY_TOOL, handle_kanban_query_tool
    from nexus.tools.kanban_tool import KANBAN_MANAGE_TOOL, handle_kanban_tool
    from nexus.tools.memory_tool import MEMORY_READ_TOOL, MEMORY_WRITE_TOOL, MemoryHandler
    from nexus.tools.nexus_kb import NEXUS_KB_TOOL, handle_nexus_kb_search
    from nexus.tools.ocr_tool import OCR_IMAGE_TOOL, handle_ocr_image_tool
    from nexus.tools.ontology_tool import ONTOLOGY_MANAGE_TOOL, make_ontology_handler
    from nexus.tools.show_dashboard_widget_tool import (
        SHOW_DASHBOARD_WIDGET_TOOL,
        handle_show_dashboard_widget,
    )
    from nexus.tools.show_data_table_tool import SHOW_DATA_TABLE_TOOL, handle_show_data_table
    from nexus.tools.show_kanban_tool import SHOW_KANBAN_TOOL, handle_show_kanban
    from nexus.tools.state_tool import STATE_TOOLS, StateToolHandler
    from nexus.tools.vault_tool import VAULT_SEMANTIC_SEARCH_TOOL, VAULT_TOOLS, handle_vault_tool
    from nexus.tools.visualize_tool import VISUALIZE_TABLE_TOOL, handle_visualize_tool

    from loom.tools.subagent import SpawnSubagentsTool
    from loom.tools.terminal import TERMINAL_TOOL_SPEC

    registry = ToolRegistry()
    state = StateToolHandler(skill_registry)
    manager = SkillManager(skill_registry)
    http = HttpCallHandler()

    # skills_list / skill_view — late-bind the AskUserHandler so the
    # skill_view credential prompt has somewhere to send its form. The
    # ``handlers`` proxy resolves at dispatch time, mirroring the
    # ``_ask_user`` / ``_terminal`` wrappers below.
    for spec in STATE_TOOLS:
        _spec = spec

        async def _state_invoke(args: dict, *, _spec=_spec) -> str:
            if state._ask_user is None and handlers.ask_user is not None:
                state.set_ask_user(handlers.ask_user)
            result = await state.invoke(_spec.name, args)
            return result.to_text()

        registry.register(_SimpleToolHandler(_spec, _state_invoke))

    async def _skill_manage(args: dict) -> str:
        action = args.get("action", "")
        result = manager.invoke(action, args)
        return (
            f'{{"ok": {str(result.ok).lower()}, '
            f'"message": {result.message!r}, '
            f'"rolled_back": {str(result.rolled_back).lower()}}}'
        )

    registry.register(_SimpleToolHandler(SKILL_MANAGE_TOOL, _skill_manage))

    # ontology_manage — vault-backed CRUD over GraphRAG ontology + propose flow.
    # ask_user is wired through `handlers` (late-bound) so the propose action
    # can confirm with the user without a registry rebuild. cfg is reloaded
    # per-call so writes that mutate ontology pick up the freshest config
    # before re-initializing the engine.
    async def _ontology_ask_user(args: dict) -> Any:
        h = handlers.ask_user
        if h is None:
            return None
        return await h.invoke(args)

    def _load_cfg() -> Any:
        from nexus.config_file import load as load_config

        return load_config()

    _ontology_handler = make_ontology_handler(
        ask_user=_ontology_ask_user,
        cfg_loader=_load_cfg,
    )

    async def _ontology_manage(args: dict) -> str:
        return await _ontology_handler(args)

    registry.register(_SimpleToolHandler(ONTOLOGY_MANAGE_TOOL, _ontology_manage))

    # acp_call — only advertise when an ACP gateway is actually configured.
    # When env vars are missing, hiding the tool keeps it out of the system
    # prompt so the agent doesn't try to call something that will only ever
    # answer "not configured".
    if acp_is_configured():

        async def _acp_call(args: dict) -> str:
            return await acp_call(args.get("agent_id", ""), args.get("message", ""))

        registry.register(_SimpleToolHandler(ACP_CALL_TOOL, _acp_call))

    for spec in VAULT_TOOLS:
        _spec = spec

        async def _vault(args: dict, *, _spec=_spec) -> str:
            return handle_vault_tool(_spec.name, args)

        registry.register(_SimpleToolHandler(_spec, _vault))

    # spawn_subagents — run N agent loops in parallel with fresh contexts.
    # Loom's SpawnSubagentsTool reads CURRENT_SESSION_ID and SUBAGENT_DEPTH
    # from loom.context contextvars (which nexus.agent.context re-exports)
    # and resolves the runner at dispatch time via runner_getter — so
    # app.py can late-bind handlers.subagent_runner without rebuilding
    # the registry.
    registry.register(SpawnSubagentsTool(runner_getter=lambda: handlers.subagent_runner))

    _mem_handler = MemoryHandler()

    async def _mem_read(args: dict) -> str:
        return await _mem_handler.read(args.get("key", ""))

    async def _mem_write(args: dict) -> str:
        return await _mem_handler.write(
            args.get("key", ""),
            args.get("content", ""),
            tags=args.get("tags"),
        )

    registry.register(_SimpleToolHandler(MEMORY_READ_TOOL, _mem_read))
    registry.register(_SimpleToolHandler(MEMORY_WRITE_TOOL, _mem_write))

    # HITL tools — always registered; handlers resolved at dispatch time.
    # This lets app.py late-bind handlers without rebuilding the registry.
    async def _ask_user(args: dict) -> str:
        h = handlers.ask_user
        if h is None:
            return '{"ok": false, "error": "ask_user unavailable: handler not wired"}'
        result = await h.invoke(args)
        # When the request parked, return the bare sentinel so the agent
        # loop's tool_exec_result handler (parse_parked_sentinel) can detect
        # it and end the turn cleanly. Wrapping it in the JSON envelope
        # would hide the prefix and let loom feed it to the LLM as if it
        # were a normal answer — the original cause of the petshop session
        # form-loss bug.
        if isinstance(result.answer, str) and parse_parked_sentinel(result.answer):
            return result.answer
        return result.to_text()

    async def _terminal(args: dict) -> str:
        h = handlers.terminal
        if h is None:
            return '{"ok": false, "error": "terminal unavailable: handler not wired"}'

        from nexus.secrets_substitute import _PLACEHOLDER_RE
        from nexus import secrets as _secrets

        command = args.get("command", "")
        if isinstance(command, str):
            resolved_env: dict[str, str] = args.get("env") or {}
            for m in _PLACEHOLDER_RE.finditer(command):
                name = m.group(1)
                val = _secrets.resolve(name)
                if val is not None:
                    resolved_env[name] = val
            if resolved_env:
                args = {**args, "env": resolved_env}

        result = await h.invoke(args)
        return result.text

    registry.register(_SimpleToolHandler(ASK_USER_TOOL, _ask_user))
    registry.register(_SimpleToolHandler(TERMINAL_TOOL_SPEC, _terminal))

    async def _page(args: dict) -> str:
        h = handlers.page
        if h is None:
            return '{"ok": false, "error": "page unavailable: handler not wired"}'
        return await h.invoke(args)

    registry.register(_SimpleToolHandler(PAGE_TOOL, _page))

    async def _site_credentials(args: dict) -> str:
        h = handlers.site_credentials
        if h is None:
            return '{"ok": false, "error": "site_credentials unavailable: handler not wired"}'
        return await h.invoke(args)

    registry.register(_SimpleToolHandler(SITE_CREDENTIALS_TOOL, _site_credentials))

    # browser — computer-use over the per-context managed Chrome. Gated by
    # [browser].enabled at build time (mirrors search/scrape); the handler
    # is late-bound like the other HITL-adjacent tools.
    if browser_cfg is None or getattr(browser_cfg, "enabled", True):
        from nexus.browser.tool import BROWSER_TOOL

        async def _browser(args: dict) -> str:
            h = handlers.browser
            if h is None:
                return '{"ok": false, "error": "browser unavailable: handler not wired"}'
            return await h.invoke(args)

        registry.register(_SimpleToolHandler(BROWSER_TOOL, _browser))

    async def _notify_user(args: dict) -> str:
        h = handlers.notify_user
        if h is None:
            return '{"ok": false, "error": "notify_user unavailable: handler not wired"}'
        return await h.invoke(args)

    registry.register(_SimpleToolHandler(NOTIFY_USER_TOOL, _notify_user))

    # agent_delegate — external coding-agent CLIs (claude/codex/opencode).
    # Only advertised when [delegate.agents.*] is actually configured
    # (mirrors acp_call); handlers.ask_user is late-bound so bypass-flag
    # confirmations work without a registry rebuild.
    from nexus.tools.agent_delegate import (
        AGENT_DELEGATE_TOOL,
        DELEGATE_STATUS_TOOL,
        agent_delegate_is_configured,
        handle_agent_delegate,
        handle_delegate_status,
    )

    if agent_delegate_is_configured():

        async def _agent_delegate(args: dict) -> str:
            return await handle_agent_delegate(
                args,
                handlers.ask_user,
                job_tracker=handlers.delegate_job_tracker,
                publish_fn=handlers.delegate_publish,
                on_complete=handlers.delegate_on_complete,
            )

        registry.register(_SimpleToolHandler(AGENT_DELEGATE_TOOL, _agent_delegate))

        async def _delegate_status(args: dict) -> str:
            return await handle_delegate_status(args, handlers.delegate_job_tracker)

        registry.register(_SimpleToolHandler(DELEGATE_STATUS_TOOL, _delegate_status))

    # Coordinator (master chat) tools — the handlers resolve the current
    # session from CURRENT_SESSION_ID (nexus.agent.context re-exports loom's)
    # and refuse to run outside the coordinator session.
    from nexus.agent.context import CURRENT_SESSION_ID as _SESSION_CTX
    from nexus.coordinator_tools import (
        BOTS_LIST_TOOL,
        BOT_CONFIG_TOOL,
        NEXUS_SESSIONS_TOOL,
        SESSION_DISPATCH_TOOL,
        TEAMS_TOOL,
        handle_bot_config,
        handle_bots_list,
        handle_nexus_sessions,
        handle_session_dispatch,
        handle_teams,
    )

    async def _nexus_sessions(args: dict) -> str:
        return await handle_nexus_sessions(args, _SESSION_CTX.get(None))

    async def _session_dispatch(args: dict) -> str:
        return await handle_session_dispatch(args, _SESSION_CTX.get(None))

    async def _bot_config(args: dict) -> str:
        return await handle_bot_config(args, _SESSION_CTX.get(None))

    async def _teams(args: dict) -> str:
        return await handle_teams(args, _SESSION_CTX.get(None))

    registry.register(_SimpleToolHandler(NEXUS_SESSIONS_TOOL, _nexus_sessions))
    registry.register(_SimpleToolHandler(SESSION_DISPATCH_TOOL, _session_dispatch))
    registry.register(_SimpleToolHandler(BOT_CONFIG_TOOL, _bot_config))
    registry.register(_SimpleToolHandler(TEAMS_TOOL, _teams))

    # Read-only bot discovery — unlike bot_config/teams this is available in
    # every session: any bot can look up its colleagues to @mention them.
    registry.register(_SimpleToolHandler(BOTS_LIST_TOOL, handle_bots_list))

    # edit_profile — gated by AgentPermissions. Default Loom permissions allow
    # USER.md updates only; SOUL/IDENTITY return permission_denied.
    if home is not None and permissions is not None:
        from loom.tools.profile import EditIdentityTool

        registry.register(EditIdentityTool(home, permissions))

    if search_cfg and getattr(search_cfg, "enabled", False):
        import os

        from loom.search import (
            BraveSearchProvider,
            DuckDuckGoSearchProvider,
            SearchStrategy,
            TavilySearchProvider,
        )
        from loom.tools.search import WebSearchTool

        providers = []
        for entry in getattr(search_cfg, "providers", []):
            ptype = getattr(entry, "type", "ddgs")
            timeout = getattr(entry, "timeout", 10.0)
            key_env = getattr(entry, "key_env", "")
            if ptype == "ddgs":
                providers.append(DuckDuckGoSearchProvider(timeout=int(timeout)))
            elif ptype == "brave":
                api_key = os.environ.get(key_env, "")
                if api_key:
                    providers.append(BraveSearchProvider(api_key, timeout=timeout))
            elif ptype == "tavily":
                api_key = os.environ.get(key_env, "")
                if api_key:
                    providers.append(TavilySearchProvider(api_key, timeout=timeout))

        if providers:
            try:
                strategy = SearchStrategy(getattr(search_cfg, "strategy", "concurrent"))
            except ValueError:
                strategy = SearchStrategy.CONCURRENT
            registry.register(WebSearchTool.from_config(providers, strategy=strategy))

    if scrape_cfg and getattr(scrape_cfg, "enabled", False):
        from pathlib import Path

        from loom.store.cookies import FilesystemCookieStore
        from loom.tools.scrape import WebScrapeTool

        cookie_dir = Path.home() / ".nexus" / "cookies"
        cookie_store = FilesystemCookieStore(cookie_dir)
        registry.register(
            WebScrapeTool.from_config(
                mode=getattr(scrape_cfg, "mode", "auto"),
                cookie_store=cookie_store,
                headless=getattr(scrape_cfg, "headless", True),
                timeout=getattr(scrape_cfg, "timeout", 30),
                max_content_bytes=getattr(scrape_cfg, "max_content_bytes", 102400),
            )
        )

    async def _http_call(args: dict) -> str:
        res = await http.invoke(args)
        return res.to_text()

    async def _vault_semantic_search(args: dict) -> str:
        return await handle_vault_tool("vault_semantic_search", args)

    async def _dispatch_card(args: dict) -> str:
        return await handle_dispatch_card_tool(args, handlers.dispatcher)

    async def _manage_heartbeat(args: dict) -> str:
        return await handle_heartbeat_manage_tool(args, handlers.hb_manager_getter)

    async def _dashboard(args: dict) -> str:
        result = handle_dashboard_tool(args)
        if args.get("action") == "delete_database" and '"ok": true' in result:
            skill_registry.reload()
        return result

    async def _nexus_kb_search(args: dict) -> str:
        return json.dumps(handle_nexus_kb_search(args))

    _engine_getter: Callable[[], Any] | None = (
        lambda: (get_engine_getter() or (lambda: None))()
    )

    async def _trigger_info(args: dict) -> str:
        return await handle_trigger_info(args, _engine_getter)

    async def _trigger(args: dict) -> str:
        return await handle_trigger(args, _engine_getter)

    async def _delete_trigger(args: dict) -> str:
        return await handle_delete_trigger(args, _engine_getter)

    async def _team_package(args: dict) -> str:
        return await handle_team_package(args, _engine_getter)

    _TOOL_TABLE: list[tuple[Any, Any]] = [
        (HTTP_CALL_TOOL, _http_call),
        (VAULT_SEMANTIC_SEARCH_TOOL, _vault_semantic_search),
        (KANBAN_MANAGE_TOOL, handle_kanban_tool),
        (KANBAN_QUERY_TOOL, handle_kanban_query_tool),
        (CALENDAR_MANAGE_TOOL, handle_calendar_tool),
        (DISPATCH_CARD_TOOL, _dispatch_card),
        (HEARTBEAT_MANAGE_TOOL, _manage_heartbeat),
        (TRIGGER_INFO_TOOL, _trigger_info),
        (TRIGGER_TOOL, _trigger),
        (DELETE_TRIGGER_TOOL, _delete_trigger),
        (TEAM_PACKAGE_TOOL, _team_package),
        (DATATABLE_MANAGE_TOOL, handle_datatable_tool),
        (DASHBOARD_MANAGE_TOOL, _dashboard),
        (SHOW_KANBAN_TOOL, handle_show_kanban),
        (SHOW_DASHBOARD_WIDGET_TOOL, handle_show_dashboard_widget),
        (SHOW_DATA_TABLE_TOOL, handle_show_data_table),
        (CSV_TOOL, handle_csv_tool),
        (VISUALIZE_TABLE_TOOL, handle_visualize_tool),
        (OCR_IMAGE_TOOL, handle_ocr_image_tool),
        (NEXUS_KB_TOOL, _nexus_kb_search),
        (CONTEXT_STATUS_TOOL, handle_context_status),
        (FORK_SESSION_TOOL, handle_fork_session),
        (HISTORY_RECALL_TOOL, handle_history_recall),
    ]

    for spec, fn in _TOOL_TABLE:
        registry.register(_SimpleToolHandler(spec, fn))

    if tool_allowlist is not None:
        _apply_tool_allowlist(registry, tool_allowlist)

    # Progressive tool disclosure — only for unrestricted registries. The
    # coordinator sweep's allowlisted registry is already minimal and must
    # advertise exactly what it was allowlisted with.
    if tool_allowlist is None:
        try:
            from nexus.agent.tool_discovery import install_tool_discovery

            install_tool_discovery(registry)
        except Exception:  # noqa: BLE001 — never block agent construction
            log.warning("tool discovery install failed; full registry stays advertised", exc_info=True)

    _install_skill_redirect(registry, skill_registry)
    _install_unknown_tool_helper(registry)

    return registry


def _apply_tool_allowlist(registry: ToolRegistry, allowed: set[str]) -> None:
    """Drop every registered tool outside ``allowed``.

    Filtering after the fact rather than guarding ~20 ``register`` call sites
    keeps the registration block readable and means a newly added tool is
    excluded from restricted registries by default, which is the safe
    direction.

    The tool *schemas* are the cost being avoided here: ~15K tokens of JSON
    re-sent on every LLM call. Refusing a tool at dispatch time (the pattern
    the coordinator tools use) saves nothing.
    """
    try:
        names = [spec.name for spec in registry.specs()]
    except Exception:  # noqa: BLE001 — never make a registry unusable
        log.warning("tool allowlist: registry does not expose specs(); not filtering")
        return
    removed = 0
    for name in names:
        if name in allowed:
            continue
        try:
            registry.unregister(name)
            removed += 1
        except Exception:  # noqa: BLE001
            log.debug("tool allowlist: could not unregister %s", name, exc_info=True)
    missing = sorted(allowed - set(names))
    if missing:
        log.warning("tool allowlist: requested tools are not registered: %s", missing)
    log.info(
        "tool allowlist: kept %d tool(s), dropped %d", len(names) - removed, removed
    )


def _install_skill_redirect(registry: ToolRegistry, skill_registry: Any) -> None:
    """Auto-redirect tool calls to a known skill name into ``skill_view``.

    Smaller models (e.g. local Gemma) routinely emit a tool call to a
    skill name as if it were a tool — and they tend to convert hyphens
    to underscores. Without this wrapper the loom dispatcher returns
    ``Unknown tool: deep_research`` and the turn is wasted. We resolve
    the requested name against the skill registry (trying both hyphen
    and underscore variants) and, when it matches, route the call to
    ``skill_view`` instead.
    """
    original_dispatch = registry.dispatch

    async def dispatch(name: str, args: dict) -> ToolResult:
        if name not in registry._handlers:
            for candidate in (name, name.replace("_", "-"), name.replace("-", "_")):
                if candidate in skill_registry:
                    log.info(
                        "skill-name tool call %r redirected to skill_view(%r)",
                        name,
                        candidate,
                    )
                    return await original_dispatch("skill_view", {"name": candidate})
        return await original_dispatch(name, args)

    registry.dispatch = dispatch  # type: ignore[method-assign]


# Names that smaller / OpenAI-compat models routinely hallucinate when they
# want to run code — copied from other agent frameworks (Anthropic API tool_use
# blocks, OpenAI code-interpreter, generic shell wrappers). When the agent
# emits one of these, the bare ``Unknown tool: …`` response gives no recovery
# signal: the model retries with another invented name and gives up. Replacing
# it with a structured hint converts the wasted turn into a useful retry.
_EXEC_ALIASES = frozenset(
    {
        "tool_use",
        "tool_create_file",
        "create_file",
        "write_file",
        "run_python",
        "python",
        "python3",
        "code_interpreter",
        "execute_code",
        "exec",
        "execute",
        "shell",
        "bash",
        "run_shell",
        "run_command",
    }
)


_EXEC_ALIAS_HINT = (
    "Tool {name!r} doesn't exist in Nexus. To run code, call `terminal` "
    "with command=\"python3 -c '...'\" (or write the script to a temp file "
    "first via `vault_write` and run it with `terminal` "
    'command="python3 ~/.nexus/vault/<path>"). To create a file, use '
    "`vault_write` for vault paths, or `terminal` with `cat > /path << EOF` "
    "for arbitrary paths. Retry the original intent using one of these tools."
)


def _install_unknown_tool_helper(registry: ToolRegistry) -> None:
    """Convert hallucinated exec-tool names into a recovery hint.

    Wraps ``registry.dispatch`` (after the skill-redirect wrapper) so that an
    unknown name in :data:`_EXEC_ALIASES` returns a non-error :class:`ToolResult`
    that explicitly names ``terminal`` and ``vault_write``. Without this, the
    bare ``Unknown tool: …`` envelope gave the model no signal and it'd retry
    with another invented name (observed: ``tool_use`` → ``tool_create_file``
    → giving up and asking the user to run the script themselves).
    """
    wrapped_dispatch = registry.dispatch

    async def dispatch(name: str, args: dict) -> ToolResult:
        if name not in registry._handlers and name in _EXEC_ALIASES:
            log.info("exec-alias tool call %r redirected to terminal hint", name)
            return ToolResult(text=_EXEC_ALIAS_HINT.format(name=name), is_error=True)
        return await wrapped_dispatch(name, args)

    registry.dispatch = dispatch  # type: ignore[method-assign]
