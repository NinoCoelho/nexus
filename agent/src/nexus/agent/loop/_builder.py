"""Factory for the loom.Agent instance used by Nexus's Agent façade.

Isolated here to keep agent.py under 300 LOC.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import loom.types as lt
from loom.loop import Agent as LoomAgent
from loom.loop import AgentConfig

from ...skills.registry import SkillRegistry
from ..prompt_builder import build_system_prompt
from .compactor import NexusCompactor
from .helpers import _AFFIRMATIVES, _NEGATIVES, DEFAULT_MAX_TOOL_ITERATIONS
from .overflow import (
    MIN_OUTPUT_HEADROOM_TOKENS,
)
from .overflow import (
    TOOLS_AND_SYSTEM_OVERHEAD as _OVERFLOW_TOOLS_OVERHEAD,
)
from .overflow import (
    resolved_output_cap,
)

if TYPE_CHECKING:
    from loom.home import AgentHome
    from loom.permissions import AgentPermissions

log = logging.getLogger(__name__)


def _measure_call_overhead(tool_reg: Any, skill_registry: Any, home: Any) -> None:
    """Measure the real per-call system-prompt + tool-schema cost.

    Every budget calculation (``usable_tokens``, overflow detection, the soft
    auto-compact trigger, the pre-turn gate) subtracts this from the model's
    window. It was a hardcoded 12,000 that under-counted a default install by
    roughly 10,000 tokens, so every one of those calculations believed there
    was more room than there was.

    Deliberately measured with no project and no coordinator block: the result
    is a floor, which is how the constant was already documented. Per-session
    extras land in the history estimate instead. Best-effort — on any failure
    the constant stays in force.
    """
    import json

    from ..context import CURRENT_CONTEXT_WINDOW
    from .overflow import (
        PROFILE_COMPACT,
        PROFILE_FULL,
        PROFILE_MINIMAL,
        TOOLS_AND_SYSTEM_OVERHEAD,
        estimate_tokens,
        set_measured_overhead,
        tools_and_system_overhead,
    )

    # Representative window per tier, used only so the advertised-set read
    # resolves to that tier's core. Any value inside the tier's band works.
    _FULL_PROFILE_PROBE_WINDOW = 128_000
    _COMPACT_PROFILE_PROBE_WINDOW = 16_384
    _MINIMAL_PROFILE_PROBE_WINDOW = 8_192

    # Measure once per process. Every sub-agent and the sweep agent construct
    # their own Agent, and re-walking the prompt files on each one is pure
    # waste; ``invalidate_measured_overhead`` (called when MCP tools change)
    # is what re-opens the measurement.
    if tools_and_system_overhead() != TOOLS_AND_SYSTEM_OVERHEAD:
        return

    try:
        specs = tool_reg.specs()
    except Exception:
        log.debug("overhead measurement: registry exposes no specs()", exc_info=True)
        return
    # Budget against the schemas the provider actually sees — the advertised
    # set — even when the specs() patch inside build_tool_registry didn't
    # install (a transient config-read failure at build time silently skips
    # it). Measuring the full ~52-tool block (~24K) once left 0 usable tokens
    # on a 32K-window model and refused every turn for the whole process:
    # the measure-once guard below makes a bad measurement sticky.
    def _schema_text(window: int) -> str:
        """Advertised tool schemas as the provider would see them at ``window``.

        The advertised set is window-dependent (the minimal tier narrows the
        core), and it is read from a ContextVar, so the measurement has to
        adopt the window it is measuring for. Budget against the advertised
        set — not the full ~52-tool block, whose ~24K once left 0 usable tokens
        on a 32K model and refused every turn for the whole process, since the
        measure-once guard above makes a bad measurement sticky.
        """
        shown = specs
        token = CURRENT_CONTEXT_WINDOW.set(window)
        try:
            from ..tool_discovery import advertised_spec_names

            advertised = advertised_spec_names()
            if advertised:
                shown = [s for s in specs if s.name in advertised]
        except Exception:
            log.debug("overhead measurement: advertised-set filter failed", exc_info=True)
        finally:
            CURRENT_CONTEXT_WINDOW.reset(token)
        return json.dumps(
            [
                {
                    "name": s.name,
                    "description": getattr(s, "description", "") or "",
                    "parameters": getattr(s, "parameters", {}) or {},
                }
                for s in shown
            ],
            ensure_ascii=False,
            default=str,
        )

    try:
        # One measurement per austerity tier. A short-context model renders a
        # much cheaper prompt and advertises fewer tools; budgeting it at the
        # full tier's price would re-create the zero-usable-tokens failure the
        # tiers exist to fix.
        measured: dict[str, int] = {}
        for profile, probe_window in (
            (PROFILE_FULL, _FULL_PROFILE_PROBE_WINDOW),
            (PROFILE_COMPACT, _COMPACT_PROFILE_PROBE_WINDOW),
            (PROFILE_MINIMAL, _MINIMAL_PROFILE_PROBE_WINDOW),
        ):
            prompt = build_system_prompt(skill_registry, home=home, profile=profile)
            total = estimate_tokens(
                [
                    _OverheadProbe(_schema_text(probe_window)),
                    _OverheadProbe(prompt),
                ]
            )
            set_measured_overhead(total, profile)
            measured[profile] = total
        log.info(
            "per-call overhead measured: %s tokens by prompt profile",
            ", ".join(f"{k}=~{v}" for k, v in measured.items()),
        )
    except Exception:
        log.debug("overhead measurement failed; keeping the default", exc_info=True)


class _OverheadProbe:
    """Minimal message-shaped object for the token estimator."""

    __slots__ = ("content", "role", "tool_calls")

    def __init__(self, content: str) -> None:
        self.content = content
        self.tool_calls = None
        self.role = None


def build_loom_agent(
    *,
    nexus_provider: Any,
    registry: SkillRegistry,
    handlers: Any,
    provider_registry: Any | None,
    get_nexus_cfg: Any,
    get_chosen_model: Any,
    get_turn_trace: Any,
    on_trace_event: Any,
    home: AgentHome | None = None,
    permissions: AgentPermissions | None = None,
    tool_allowlist: set[str] | None = None,
) -> LoomAgent:
    """Build and return the configured loom.Agent.

    Parameters are callbacks/closures provided by the owning Agent so this
    factory stays free of circular references to Agent itself.

    ``get_nexus_cfg`` is a zero-arg callable that returns the *current* config
    object.  All closures below call it on every access so they always see the
    latest values — no stale references after a config hot-reload.
    """
    from .._loom_bridge import LoomProviderAdapter, build_tool_registry

    # Per-call output cap: per-model override > AgentConfig.default_max_output_tokens
    # > computed fallback (family ceiling bounded by the window's reply room).
    # Resolution lives in overflow.resolved_output_cap (single home — the
    # truncation telemetry reads the same value). Re-read at call time so
    # config edits don't require a registry rebuild.
    def _model_max_output_tokens(model_id: str | None) -> int:
        return resolved_output_cap(get_nexus_cfg(), model_id)

    _init_cfg = get_nexus_cfg()
    adapter = LoomProviderAdapter(
        nexus_provider,
        provider_registry=provider_registry,
        default_model=getattr(getattr(_init_cfg, "agent", None), "default_model", None)
        if _init_cfg
        else None,
        max_tokens_for=_model_max_output_tokens,
    )
    tool_reg = build_tool_registry(
        skill_registry=registry,
        handlers=handlers,
        search_cfg=_init_cfg.search if _init_cfg else None,
        scrape_cfg=_init_cfg.scrape if _init_cfg else None,
        browser_cfg=_init_cfg.browser if _init_cfg else None,
        home=home,
        permissions=permissions,
        tool_allowlist=tool_allowlist,
    )

    # Only the unrestricted registry describes what a normal call costs. The
    # sweep agent's allowlisted registry is a fraction of the size, and this
    # value is process-global — measuring from it would tell every other
    # session it had ~10K more room than it really has.
    if tool_allowlist is None:
        _measure_call_overhead(tool_reg, registry, home)

    max_iter = (
        getattr(_init_cfg.agent, "max_iterations", None) if _init_cfg else None
    ) or DEFAULT_MAX_TOOL_ITERATIONS

    def _choose_model(messages: list[lt.ChatMessage]) -> str | None:
        nexus_cfg = get_nexus_cfg()
        if not nexus_cfg:
            return None
        chosen = get_chosen_model()
        if chosen:
            return chosen
        # Per-bot model override: the bot whose persona drives this turn
        # (chat owner or @mentioned bot) may pin its own model. Resolved in
        # _before_llm_call, which runs before the first LLM call of every
        # iteration. Empty/None falls through to the configured default.
        project = _current_project[0]
        if project is not None:
            bot_model = (getattr(project, "model", "") or "").strip()
            if bot_model:
                return bot_model
        default = getattr(nexus_cfg.agent, "default_model", None)
        return default

    # The project (bot) whose persona drives the current turn — set by
    # _before_llm_call after mention routing, read by _choose_model.
    _current_project: list[Any] = [None]

    _iter_counter: list[int] = [0]

    def _before_llm_call(messages: list[lt.ChatMessage]) -> list[lt.ChatMessage]:
        _iter_counter[0] += 1
        on_trace_event("iter", {"n": _iter_counter[0]})
        nexus_cfg = get_nexus_cfg()
        language = getattr(getattr(nexus_cfg, "ui", None), "language", None) if nexus_cfg else None
        project = None
        coordinator = False
        try:
            from ...home import sessions_db
            from ...server.project_store import ProjectStore
            from ..context import CURRENT_SESSION_ID

            session_id = CURRENT_SESSION_ID.get()
            if session_id:
                ps = ProjectStore(sessions_db())
                project = ps.get_project_for_session(session_id)
                from ...coordinator import get_service

                svc = get_service()
                coordinator = bool(svc is not None and svc.is_coordinator(session_id))
        except Exception:
            pass
        # Mention routing: when the trailing user message @mentions another
        # bot, that bot's persona drives this reply — any chat can become a
        # group conversation. A mentioned bot overrides the chat's own bot
        # (and the coordinator identity) for every iteration of the turn,
        # because the trailing user message is stable across tool loops.
        # @<coordinator-name> (e.g. @nico) pulls the coordinator's persona
        # into any chat — except the master chat itself, where it is a
        # self-mention.
        coordinator_guest = False
        try:
            last_user = next(
                (m for m in reversed(messages) if m.role == lt.Role.USER), None
            )
            if last_user is not None and isinstance(last_user.content, str) and last_user.content:
                from ..bots import resolve_mention_target

                target = resolve_mention_target(
                    last_user.content, own_project_id=project.id if project else None
                )
                if target is not None:
                    kind, val = target
                    if kind == "coordinator" and not coordinator:
                        project = None
                        coordinator = True
                        coordinator_guest = True
                    elif kind == "bot":
                        project = val
                        coordinator = False
        except Exception:
            pass
        # Publish the resolved project for _choose_model: a bot with its own
        # ``model`` pinned gets that model for every iteration of this turn.
        _current_project[0] = project
        # Austerity tier for *this* turn's model. Read from the turn-scoped
        # ContextVar rather than a build-time value: one Agent serves every
        # session, and concurrent turns can run different models with very
        # different windows.
        from ..context import CURRENT_CONTEXT_WINDOW, DEGRADED_CONTEXT
        from .overflow import PROFILE_MINIMAL, profile_for_window

        _profile = (
            PROFILE_MINIMAL
            if DEGRADED_CONTEXT.get(False)
            else profile_for_window(CURRENT_CONTEXT_WINDOW.get(0))
        )
        sys_prompt = build_system_prompt(
            registry, home=home, language=language, project=project,
            coordinator=coordinator, coordinator_guest=coordinator_guest,
            profile=_profile,
        )
        from ..context import CONTEXT_PRESSURE, TOOL_BUDGET_EXCEEDED
        from .budget import BUDGET_EXCEEDED_HINT

        if TOOL_BUDGET_EXCEEDED.get(False):
            sys_prompt += BUDGET_EXCEEDED_HINT
        # Live window pressure, refreshed at every tool-result boundary.
        sys_prompt += CONTEXT_PRESSURE.get("")

        # History SYSTEM messages are dropped so stale prompts from earlier
        # turns don't stack — but compaction stores its session-memory summary
        # (and the hard-trim elision marker) as SYSTEM messages, and those are
        # *carried context*, not prompts. Stripping them meant summarization
        # shrank the history while the model never received the summary: from
        # the model's side, compaction was silent truncation.
        #
        # They are folded into the single built prompt rather than passed
        # through as extra SYSTEM messages, because the providers disagree on
        # how to handle more than one (the Anthropic encoder keeps only the
        # last, so a second SYSTEM message would replace the whole prompt).
        from .compact import is_carried_context

        carried = [
            m.content
            for m in messages
            if m.role == lt.Role.SYSTEM and is_carried_context(m.content)
        ]
        if carried:
            sys_prompt = sys_prompt + "\n\n" + "\n\n".join(carried)

        return [
            lt.ChatMessage(role=lt.Role.SYSTEM, content=sys_prompt),
            *[m for m in messages if m.role != lt.Role.SYSTEM],
        ]

    def _limit_msg(n: int) -> str:
        return ""

    def _on_after_turn(turn: Any) -> None:
        on_trace_event("reply", {"text": (turn.reply or "")[:200]})
        _iter_counter[0] = 0

    def _model_context_window(model_id: str) -> int:
        nexus_cfg = get_nexus_cfg()
        if nexus_cfg and getattr(nexus_cfg, "models", None):
            for entry in nexus_cfg.models:
                if entry.id == model_id or entry.model_name == model_id:
                    cw = int(getattr(entry, "context_window", 0) or 0)
                    if cw > 0:
                        return cw
        from .overflow import effective_context_window

        # Never 0: loom's overflow detection must run for models without an
        # explicit window. ``effective_context_window`` resolves the registry
        # and the family-prefix fallbacks, then the conservative default.
        return effective_context_window(model_id)

    loom_cfg = AgentConfig(
        max_iterations=max_iter,
        model=getattr(getattr(_init_cfg, "agent", None), "default_model", None)
        if _init_cfg
        else None,
        choose_model=_choose_model if _init_cfg else None,
        before_llm_call=_before_llm_call,
        on_event=on_trace_event,
        on_after_turn=_on_after_turn,
        serialize_event=lambda ev: ev.model_dump(),
        limit_message_builder=_limit_msg,
        affirmatives=_AFFIRMATIVES,
        negatives=_NEGATIVES,
        context_window=_model_context_window,
        # These two are plain ints on loom's AgentConfig, read once per process,
        # while nexus's budget is per-turn: the reply reservation scales with
        # the turn model's window and the overhead varies by prompt profile.
        # So loom gets the *floor* of each — the most permissive view — and
        # nexus's own window-aware gates do the deciding: the pre-turn
        # ``precheck_context_window``, the per-tool-result pass in
        # ``_handle_tool_exec_result``, and ``NexusCompactor``.
        #
        # The floor must not be raised back to the flat 8,192: loom subtracts
        # it from the turn's window, which on a 16K model reserved half the
        # window and made loom refuse turns nexus had already fitted.
        overflow_output_headroom=MIN_OUTPUT_HEADROOM_TOKENS,
        overflow_tools_overhead=_OVERFLOW_TOOLS_OVERHEAD,
        # Resolve the model at compaction time — the turn's own model (see
        # NexusCompactor.model_resolver). A bare ``model_id`` frozen at build
        # time goes stale across per-session model picks. ``_choose_model``
        # takes the outbound messages and ignores them; the compactor's
        # resolver is zero-arg.
        compactor=NexusCompactor(
            nexus_provider, model_resolver=lambda: _choose_model([]),
        ),
        max_compaction_attempts=3,
    )
    graphrag_engine = None
    if _init_cfg:
        from ..graphrag_manager import build_graphrag_for_agent

        graphrag_engine = build_graphrag_for_agent(_init_cfg)
    return LoomAgent(
        provider=adapter,
        tool_registry=tool_reg,
        config=loom_cfg,
        graphrag=graphrag_engine,
    )
