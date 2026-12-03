"""Turn-level model routing — the single chokepoint.

Both chat-turn entry points (``server/services/turn_launcher.py`` for the
web/chrome surfaces and the web ``/chat/stream`` route) call
:func:`select_turn_model` instead of driving the router themselves, so
selection logic lives in exactly one place.

Mode dispatch:

* ``manual`` — no-op, the caller's model passes through untouched.
* ``user-defined`` — config rules are evaluated (first match wins), then
  ``[routing.fallback].model`` when nothing matched.
* ``auto`` — the capability-based engine (:mod:`nexus.routing.auto`).
  ``[routing.auto].rules_first`` toggles whether user rules are evaluated
  first (checked → rules win, engine only when no rule matches; unchecked —
  the default — → full auto, rules table ignored).

Fail-open contract: any error returns the caller's model unchanged —
routing must never break or delay a turn.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from ..config_file import load_cached as load_config
from .auto import (
    AutoSignal,
    candidates_from_models,
    classify_turn,
    estimate_input_tokens,
    select_auto_model,
)
from .cost_tracker import CostTracker
from .model_router import ModelRouter, RoutingContext

log = logging.getLogger(__name__)


@dataclass
class TurnRoutingResult:
    """Outcome of turn-level routing.

    ``matched_rule`` is set when a user rule picked the model, ``signal``
    when the auto engine did — exactly one of them (or neither, when the
    caller's model passed through).
    """

    model_id: str
    matched_rule: str | None = None
    signal: AutoSignal | None = None
    reason: str | None = None

    @property
    def routed(self) -> bool:
        return bool(self.matched_rule or self.signal)

    def as_event_payload(self) -> dict[str, Any] | None:
        """Compact dict for SSE turn events; None when nothing was routed."""
        if not self.routed:
            return None
        payload: dict[str, Any] = {"model": self.model_id}
        if self.matched_rule:
            payload["rule"] = self.matched_rule
        if self.signal:
            payload["signal"] = self.signal
        if self.reason:
            payload["reason"] = self.reason
        return payload


def select_turn_model(
    *,
    message: str,
    session_id: str,
    project_id: str | None = None,
    attachment_parts: Any = None,
    history_length: int = 0,
    surface: str = "web",
    model_id: str = "",
    agent: Any = None,
    registry: Any = None,
) -> TurnRoutingResult:
    """Route one chat turn. Never raises — failures return the input model.

    ``registry`` (a ProviderRegistry) narrows candidates to available
    models; when omitted it is derived from ``agent._provider_registry``.
    """
    try:
        return _select(
            message=message,
            session_id=session_id,
            project_id=project_id,
            attachment_parts=attachment_parts,
            history_length=history_length,
            surface=surface,
            model_id=model_id,
            agent=agent,
            registry=registry,
        )
    except Exception:
        log.debug("Model routing failed, using default model", exc_info=True)
        return TurnRoutingResult(model_id=model_id)


def _select(
    *,
    message: str,
    session_id: str,
    project_id: str | None,
    attachment_parts: Any,
    history_length: int,
    surface: str,
    model_id: str,
    agent: Any,
    registry: Any = None,
) -> TurnRoutingResult:
    default = TurnRoutingResult(model_id=model_id)
    cfg = load_config()
    mode = cfg.routing.mode

    if mode == "manual":
        return default

    attachment_types = [
        getattr(p, "kind", "")
        for p in (attachment_parts or [])
        if hasattr(p, "kind")
    ]
    ctx = RoutingContext(
        message=message,
        session_id=session_id,
        project_id=project_id,
        has_attachments=bool(attachment_parts),
        attachment_types=attachment_types,
        history_length=history_length,
        surface=surface,
    )

    # ── User-defined rules ──────────────────────────────────────────────
    # Active in "user-defined" always; in "auto" only when rules_first.
    rules_active = mode == "user-defined" or (
        mode == "auto" and cfg.routing.auto.rules_first
    )
    if rules_active:
        router = ModelRouter(rules=[], default_model=model_id or "")
        routed_model, rule_name = router.select_model(
            ctx, default_model=model_id or ""
        )
        if rule_name:
            log.info(
                "Model routing: rule %r selected %s for session %s",
                rule_name,
                routed_model,
                session_id,
            )
            return TurnRoutingResult(
                model_id=routed_model, matched_rule=rule_name
            )
        if mode == "user-defined" and routed_model and routed_model != (model_id or ""):
            # No rule matched but [routing.fallback].model is set —
            # select_model returned it; preserve that behaviour.
            return TurnRoutingResult(
                model_id=routed_model,
                reason="no rule matched — routing.fallback",
            )

    if mode != "auto":
        return default

    # ── Auto engine ─────────────────────────────────────────────────────
    if registry is None and agent:
        registry = getattr(agent, "_provider_registry", None)
    available: set[str] | None = None
    if registry is not None:
        try:
            available = set(registry.available_model_ids())
        except Exception:
            available = None

    # Never auto-pick the vision-role model (chat-picker exclusion
    # precedent) or embedding-only models.
    vision_model = (getattr(cfg.agent, "vision_model", "") or "").strip()
    entries = [
        m
        for m in cfg.models
        if m.id != vision_model and not m.is_embedding_capable
    ]
    if available is not None:
        entries = [m for m in entries if m.id in available]
    candidates = candidates_from_models(entries)

    signal = classify_turn(
        message=message,
        has_attachments=bool(attachment_parts),
        attachment_types=attachment_types,
        history_length=history_length,
        long_input_tokens=cfg.routing.auto.long_input_tokens,
    )

    tracker: CostTracker | None = None
    if cfg.routing.auto.budget_usd > 0:
        try:
            from ..home import home_dir

            tracker = CostTracker(home_dir() / "routing_costs.db")
        except Exception:
            tracker = None

    model, reason = select_auto_model(
        signal=signal,
        candidates=candidates,
        default_model=model_id or "",
        exclude=cfg.routing.auto.exclude,
        estimated_input_tokens=estimate_input_tokens(message, history_length),
        budget_usd=cfg.routing.auto.budget_usd,
        cost_tracker=tracker,
    )
    if model != (model_id or "") or reason:
        log.info(
            "Model routing: auto (%s) selected %s for session %s — %s",
            signal,
            model,
            session_id,
            reason,
        )
    return TurnRoutingResult(model_id=model, signal=signal, reason=reason)
