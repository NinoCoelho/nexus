/**
 * Pure state-updater factories for chatStream event types.
 * Each function returns a React state updater for setChatStates.
 * Extracted to keep useChatSession.ts under 300 LOC.
 */
import type { Message } from "../components/ChatView";
import type { TraceEvent } from "../api";
import { emptyState, prettifyStreamError, NEW_KEY, type ChatState, type RoutingInfo } from "../types/chat";
import { sounds } from "./useSounds";

type SetChatStates = React.Dispatch<React.SetStateAction<Map<string, ChatState>>>;

// ── Queue-then-inject lifecycle ────────────────────────────────────────────
//
// While a turn runs, the user can queue additional instructions. The chip
// list lives on ChatState.queued; `user_injected` promotes a chip into a
// real user bubble (inserted before the streaming assistant so deltas keep
// appending to it) and flips thinking back on for chained turns.

export function applyQueuedAckEvent(
  setChatStates: SetChatStates,
  key: string,
  qid: string,
) {
  setChatStates((prev) => {
    const next = new Map(prev);
    const cur = next.get(key) ?? emptyState();
    const idx = (cur.queued ?? []).findIndex((q) => !q.qid);
    if (idx === -1) return prev;
    const queued = [...(cur.queued ?? [])];
    queued[idx] = { ...queued[idx], qid };
    next.set(key, { ...cur, queued });
    return next;
  });
}

export function applyUserEnqueuedEvent(
  setChatStates: SetChatStates,
  key: string,
  qid: string,
  text: string,
  origin?: string,
) {
  setChatStates((prev) => {
    const next = new Map(prev);
    const cur = next.get(key) ?? emptyState();
    if ((cur.queued ?? []).some((q) => q.qid === qid)) return prev;
    // Cross-surface queue entries keep their origin so the promoted bubble
    // can badge it even if the inject event arrives without one.
    const originPatch = origin && origin !== "web" ? { origin } : {};
    // The sender's optimistic chip (no qid yet) matches by text.
    const idx = (cur.queued ?? []).findIndex((q) => !q.qid && q.text === text);
    const queued = [...(cur.queued ?? [])];
    if (idx >= 0) queued[idx] = { ...queued[idx], qid, ...originPatch };
    else queued.push({ qid, text, ...originPatch });
    next.set(key, { ...cur, queued });
    return next;
  });
}

export function applyUserInjectedEvent(
  setChatStates: SetChatStates,
  key: string,
  qid: string,
  text: string,
  origin?: string,
  teamPass?: string,
) {
  setChatStates((prev) => {
    const next = new Map(prev);
    const cur = next.get(key) ?? emptyState();
    const injected = (cur.queued ?? []).find((q) => q.qid === qid);
    const queued = (cur.queued ?? []).filter(
      (q) => q.qid !== qid && !(q.qid == null && q.text === text),
    );
    // Origin badge: the inject event's origin wins; fall back to the one
    // captured when the message was enqueued. Only non-web surfaces badge.
    const badgeOrigin = origin === "web" ? undefined : (origin ?? injected?.origin);
    const msgs = [...cur.messages];
    const lastIdx = msgs.length - 1;
    const lastIsStreamingAsst =
      lastIdx >= 0 && msgs[lastIdx].role === "assistant" && msgs[lastIdx].streaming;
    // Idempotency guard: a replayed event (stream reconnect) must not
    // duplicate the bubble — skip when the same content already sits
    // right before the assistant it precedes.
    const insertBefore = lastIsStreamingAsst ? lastIdx : msgs.length;
    const neighbor = lastIsStreamingAsst ? msgs[lastIdx - 1] : undefined;
    const alreadyInserted =
      neighbor != null && neighbor.role === "user" && neighbor.content === text;
    if (!alreadyInserted) {
      msgs.splice(insertBefore, 0, {
        role: "user",
        content: text,
        timestamp: new Date(),
        ...(badgeOrigin ? { origin: badgeOrigin } : {}),
        ...(teamPass ? { teamPass } : {}),
      });
    }
    if (!lastIsStreamingAsst) {
      // Chained turn: the runner already started it server-side — seed
      // the assistant placeholder the deltas will stream into.
      msgs.push({ role: "assistant", content: "", trace: [], timeline: [], timestamp: new Date(), streaming: true });
    }
    next.set(key, { ...cur, messages: msgs, queued, thinking: true });
    return next;
  });
}

export function applyQueueRemovedEvent(
  setChatStates: SetChatStates,
  key: string,
  qid: string,
) {
  setChatStates((prev) => {
    const next = new Map(prev);
    const cur = next.get(key) ?? emptyState();
    if (!(cur.queued ?? []).some((q) => q.qid === qid)) return prev;
    next.set(key, { ...cur, queued: (cur.queued ?? []).filter((q) => q.qid !== qid) });
    return next;
  });
}

/** Turn-start marker on a *replayed* stream (reattach to a turn launched by
 * another surface). Seeds the turn's user bubble + streaming assistant
 * placeholder when they're missing — the history load may have raced the
 * eager persist and show no trace of the running turn. Idempotent: skip
 * whenever the turn's user message is already represented, i.e. a user
 * message sits after the last settled assistant bubble (optimistic send,
 * replayed injection, HITL-answer continuation). */
export function applyTurnStartedEvent(
  setChatStates: SetChatStates,
  key: string,
  text: string,
  origin?: string,
  teamPass?: string,
  routing?: RoutingInfo,
) {
  if (!text) return;
  setChatStates((prev) => {
    const next = new Map(prev);
    const cur = next.get(key) ?? emptyState();
    const msgs = [...cur.messages];
    // The trailing streaming assistant belongs to this turn — the user
    // message must come after the last *settled* bubble to count.
    let lastSettledAsst = -1;
    for (let i = msgs.length - 1; i >= 0; i--) {
      if (msgs[i].role === "assistant" && !msgs[i].streaming) { lastSettledAsst = i; break; }
    }
    const hasTurnUserMsg = msgs.some(
      (m, i) => m.role === "user" && m.content === text && i > lastSettledAsst,
    );
    if (hasTurnUserMsg) return prev;
    const lastIdx = msgs.length - 1;
    const lastIsStreamingAsst =
      lastIdx >= 0 && msgs[lastIdx].role === "assistant" && msgs[lastIdx].streaming;
    const insertBefore = lastIsStreamingAsst ? lastIdx : msgs.length;
    msgs.splice(insertBefore, 0, {
      role: "user",
      content: text,
      timestamp: new Date(),
      ...(origin && origin !== "web" ? { origin } : {}),
      ...(teamPass ? { teamPass } : {}),
    });
    if (!lastIsStreamingAsst) {
      msgs.push({ role: "assistant", content: "", trace: [], timeline: [], timestamp: new Date(), streaming: true });
    }
    if (routing) {
      const li = msgs.length - 1;
      if (msgs[li].role === "assistant") {
        msgs[li] = { ...msgs[li], routing };
      }
    }
    next.set(key, { ...cur, messages: msgs, thinking: true });
    return next;
  });
}

/** Stamp the model-routing decision onto the trailing streaming assistant
 * bubble (from `turn_started`'s `routing` payload on own streams, where the
 * bubble already exists optimistically). No-op without a streaming bubble. */
export function applyRoutingEvent(
  setChatStates: SetChatStates,
  key: string,
  routing: RoutingInfo,
) {
  setChatStates((prev) => {
    const next = new Map(prev);
    const cur = next.get(key) ?? emptyState();
    const msgs = [...cur.messages];
    const lastIdx = msgs.length - 1;
    if (lastIdx >= 0 && msgs[lastIdx].role === "assistant" && msgs[lastIdx].streaming) {
      msgs[lastIdx] = { ...msgs[lastIdx], routing };
      next.set(key, { ...cur, messages: msgs });
      return next;
    }
    return prev;
  });
}

/** Team cascade hit its round cap — show the "keep the team talking"
 * banner. Cleared when the user continues (banner button / web
 * "continuar") or sends a new message. */
export function applyCascadeCappedEvent(
  setChatStates: SetChatStates,
  key: string,
  max: number,
) {
  setChatStates((prev) => {
    const next = new Map(prev);
    const cur = next.get(key) ?? emptyState();
    next.set(key, { ...cur, cascadeCapped: { max } });
    return next;
  });
}

export function applyDeltaEvent(
  setChatStates: SetChatStates,
  key: string,
  text: string,
) {
  setChatStates((prev) => {
    const next = new Map(prev);
    const cur = next.get(key) ?? emptyState();
    const msgs = [...cur.messages];
    const lastIdx = msgs.length - 1;
    if (lastIdx >= 0 && msgs[lastIdx].role === "assistant") {
      const last = msgs[lastIdx];
      const tl = [...(last.timeline ?? [])];
      if (tl.length > 0 && tl[tl.length - 1].type === "text") {
        tl[tl.length - 1] = { ...tl[tl.length - 1], text: (tl[tl.length - 1].text ?? "") + text };
      } else {
        tl.push({ id: `t${tl.length}`, type: "text", text });
      }
      // Recovery succeeded — clear any "Reconnecting…" hint.
      msgs[lastIdx] = { ...last, content: last.content + text, timeline: tl, reconnecting: undefined };
    }
    next.set(key, { ...cur, messages: msgs });
    return next;
  });
}

export function applyReconnectingEvent(
  setChatStates: SetChatStates,
  key: string,
  info: { attempt: number; maxAttempts: number; delaySeconds: number; reason: string },
) {
  setChatStates((prev) => {
    const next = new Map(prev);
    const cur = next.get(key) ?? emptyState();
    const msgs = [...cur.messages];
    const lastIdx = msgs.length - 1;
    if (lastIdx >= 0 && msgs[lastIdx].role === "assistant") {
      msgs[lastIdx] = { ...msgs[lastIdx], reconnecting: info };
    }
    next.set(key, { ...cur, messages: msgs });
    return next;
  });
}

export function applyThinkingEvent(
  setChatStates: SetChatStates,
  key: string,
  text: string,
) {
  setChatStates((prev) => {
    const next = new Map(prev);
    const cur = next.get(key) ?? emptyState();
    const msgs = [...cur.messages];
    const lastIdx = msgs.length - 1;
    if (lastIdx >= 0 && msgs[lastIdx].role === "assistant") {
      const last = msgs[lastIdx];
      msgs[lastIdx] = { ...last, thinking: (last.thinking ?? "") + text };
    }
    next.set(key, { ...cur, messages: msgs });
    return next;
  });
}

export function applyToolEvent(
  setChatStates: SetChatStates,
  key: string,
  event: { name: string; args?: unknown; result_preview?: string | null; result?: string | null; call_id?: string },
) {
  // Full result (bounded server-side) for detail modals; the short preview
  // only feeds compact surfaces (circle subtitle). Fall back gracefully
  // when an older server sends previews only.
  const full = event.result ?? event.result_preview;
  const hasResult = full != null;
  const shortPreview =
    event.result_preview != null
      ? event.result_preview
      : typeof full === "string"
        ? full.slice(0, 200)
        : undefined;
  setChatStates((prev) => {
    const next = new Map(prev);
    const cur = next.get(key) ?? emptyState();
    const msgs = [...cur.messages];
    const lastIdx = msgs.length - 1;
    if (lastIdx < 0 || msgs[lastIdx].role !== "assistant") {
      next.set(key, { ...cur, messages: msgs });
      return next;
    }
    const prevMsg = msgs[lastIdx];
    const prevTrace = prevMsg.trace ?? [];
    let newTrace: TraceEvent[];
    if (hasResult) {
      const matchIdx = [...prevTrace].reverse().findIndex(
        (e) => e.tool === event.name && e.result == null,
      );
      if (matchIdx !== -1) {
        const realIdx = prevTrace.length - 1 - matchIdx;
        newTrace = prevTrace.map((e, i) => i === realIdx ? { ...e, result: full } : e);
      } else {
        newTrace = [...prevTrace, { iter: 0, tool: event.name, args: event.args, result: full } as TraceEvent];
      }
    } else {
      newTrace = [...prevTrace, { iter: 0, tool: event.name, args: event.args } as TraceEvent];
    }
    const tl = [...(prevMsg.timeline ?? [])];
    if (hasResult) {
      const toolIdx = [...tl].reverse().findIndex(
        (s) => s.type === "tool" && s.tool === event.name && s.status === "pending",
      );
      if (toolIdx !== -1) {
        const realIdx = tl.length - 1 - toolIdx;
        tl[realIdx] = { ...tl[realIdx], result: full, result_preview: shortPreview, status: "done" as const };
      } else {
        tl.push({ id: `t${tl.length}`, type: "tool", tool: event.name, args: event.args, result: full, result_preview: shortPreview, status: "done" });
      }
    } else {
      tl.push({ id: `t${tl.length}`, type: "tool", tool: event.name, args: event.args, status: "pending", call_id: event.call_id });
      sounds.agentStep();
    }
    // A tool event means a fresh LLM iteration produced output — clear
    // any active reconnect hint left over from a prior retry burst.
    msgs[lastIdx] = { ...prevMsg, trace: newTrace, timeline: tl, reconnecting: undefined };
    next.set(key, { ...cur, messages: msgs });
    return next;
  });
}

/** Mention-routing marker: the in-flight assistant bubble is answered by a
 * different bot than the chat's owner — stamp it so the transcript renders
 * the `@handle · Name` attribution chip. */
export function applyTurnBotEvent(
  setChatStates: SetChatStates,
  key: string,
  bot: { id: string; handle: string; name: string } | null,
) {
  if (!bot) return;
  setChatStates((prev) => {
    const next = new Map(prev);
    const cur = next.get(key) ?? emptyState();
    const msgs = [...cur.messages];
    const lastIdx = msgs.length - 1;
    if (lastIdx >= 0 && msgs[lastIdx].role === "assistant") {
      msgs[lastIdx] = { ...msgs[lastIdx], bot };
      next.set(key, { ...cur, messages: msgs });
      return next;
    }
    return prev;
  });
}

export function applyDoneEvent(
  setChatStates: SetChatStates,
  setActiveSession: (id: string) => void,
  setSessionsRevision: React.Dispatch<React.SetStateAction<number>>,
  persistUsedModel: (model: string) => void,
  key: string,
  activeSession: string | null,
  selectedModel: string | undefined,
  event: { session_id: string; reply: string; model?: string; trace?: TraceEvent[] },
) {
  const routedModel = event.model;
  const usedModel = (routedModel && routedModel !== "auto")
    ? routedModel
    : (selectedModel && selectedModel !== "auto" ? selectedModel : "");
  if (usedModel) persistUsedModel(usedModel);
  sounds.finalResponse();

  if (!activeSession) {
    // Fallback migration of __new__ → real session id. The send() path now
    // promotes on the FIRST SSE frame, so this branch is only reached when
    // a stream resumed after dying before any frame (zero events) finally
    // delivers `done`.
    // First message — migrate __new__ to the real session id.
    setChatStates((prev) => {
      const next = new Map(prev);
      const fresh = next.get(NEW_KEY) ?? emptyState();
      const lastMsg = fresh.messages[fresh.messages.length - 1];
      const preservedTimeline = lastMsg?.timeline?.map((s) =>
        s.type === "tool" && s.status === "pending" ? { ...s, status: "done" as const } : s,
      );
      // Preserve any partial banner the preceding ``error`` SSE event
      // installed. SSE order on a failed turn is: error → done; before
      // this preservation, the done event wiped the partial and the
      // user saw the banner flash for one frame.
      const preservedPartial = lastMsg?.partial;
      const finalAsst: Message = {
        role: "assistant",
        content: event.reply || lastMsg?.content || "",
        trace: event.trace?.length ? event.trace : undefined,
        timeline: preservedTimeline,
        timestamp: new Date(),
        streaming: false,
        model: routedModel,
        ...(lastMsg?.bot ? { bot: lastMsg.bot } : {}),
        ...(lastMsg?.routing ? { routing: lastMsg.routing } : {}),
        ...(preservedPartial ? { partial: preservedPartial } : {}),
      };
      const msgs = fresh.messages.slice(0, -1).concat(finalAsst);
      // Carry the project binding over to the real session id — the
      // projects-view chat gate reads chatStates[sid].projectId.
      next.set(event.session_id, { messages: msgs, thinking: false, input: "", historyLoaded: true, attachments: [], selectedModel: fresh.selectedModel, projectId: fresh.projectId ?? null });
      next.set(NEW_KEY, { ...emptyState(), selectedModel: fresh.selectedModel });
      return next;
    });
    setActiveSession(event.session_id);
  } else {
    // Replace last assistant message with authoritative reply.
    setChatStates((prev) => {
      const next = new Map(prev);
      const cur = next.get(key) ?? emptyState();
      const msgs = [...cur.messages];
      const lastIdx = msgs.length - 1;
      if (lastIdx >= 0 && msgs[lastIdx].role === "assistant") {
        const lastMsg = msgs[lastIdx];
        const preservedTimeline = lastMsg?.timeline?.map((s) =>
          s.type === "tool" && s.status === "pending" ? { ...s, status: "done" as const } : s,
        );
        // Preserve the partial banner installed by the preceding error
        // SSE event. Also keep the streamed content when reply is empty
        // (the error path emits done with reply="" so an empty reply
        // means "no successful turn", not "user wanted empty assistant").
        const preservedPartial = lastMsg?.partial;
        msgs[lastIdx] = {
          role: "assistant",
          content: event.reply || lastMsg.content || "",
          trace: event.trace?.length ? event.trace : undefined,
          timeline: preservedTimeline,
          timestamp: new Date(),
          streaming: false,
          model: routedModel,
          ...(lastMsg.bot ? { bot: lastMsg.bot } : {}),
          ...(lastMsg.routing ? { routing: lastMsg.routing } : {}),
          ...(preservedPartial ? { partial: preservedPartial } : {}),
        };
      }
      next.set(key, { ...cur, messages: msgs, thinking: false });
      return next;
    });
  }
  setSessionsRevision((r) => r + 1);
}

export function applyLimitReachedEvent(
  setChatStates: SetChatStates,
  key: string,
  _iterations: number,
) {
  setChatStates((prev) => {
    const next = new Map(prev);
    const cur = next.get(key) ?? emptyState();
    const msgs = [...cur.messages];
    const lastIdx = msgs.length - 1;
    if (lastIdx >= 0 && msgs[lastIdx].role === "assistant") {
      msgs[lastIdx] = {
        ...msgs[lastIdx],
        streaming: false,
        partial: { status: "iteration_limit" },
      };
    } else {
      msgs.push({
        role: "assistant",
        content: "",
        timestamp: new Date(),
        partial: { status: "iteration_limit" },
      });
    }
    next.set(key, { ...cur, messages: msgs, thinking: false });
    return next;
  });
}

interface StreamErrorEvent {
  reason?: string;
  detail: string;
  actions?: string[];
  rate_limit_reset?: string;
}

/** Friendly, local-timezone rate-limit message from a reset timestamp. */
export function rateLimitDetail(retryAfter: string): string | null {
  try {
    const resetDate = new Date(retryAfter);
    if (isNaN(resetDate.getTime())) return null;
    const localTime = resetDate.toLocaleTimeString(undefined, {
      hour: "2-digit",
      minute: "2-digit",
      timeZoneName: "short",
    });
    const localDate = resetDate.toLocaleDateString(undefined, {
      month: "short",
      day: "numeric",
    });
    return `Rate limit reached — resets ${localDate} at ${localTime} (your local time).`;
  } catch {
    return null;
  }
}

export function applyErrorEvent(
  setChatStates: SetChatStates,
  key: string,
  event: StreamErrorEvent,
) {
  const { reason, detail, actions, rate_limit_reset } = event;
  const knownStatuses: NonNullable<Message["partial"]>["status"][] = [
    "interrupted", "cancelled", "iteration_limit",
    "empty_response", "llm_error", "crashed",
    "length", "upstream_timeout", "rate_limited",
    "context_overflow", "message_too_large", "budget_exceeded",
  ];
  // Backend sends "rate_limit" but frontend status key is "rate_limited"
  const normalizedReason = reason === "rate_limit" ? "rate_limited" : reason;
  const mapped = normalizedReason && (knownStatuses as string[]).includes(normalizedReason)
    ? (normalizedReason as NonNullable<Message["partial"]>["status"])
    : "llm_error";

  // For rate_limit errors with a reset time, create a friendly message with local time
  let friendlyDetail: string;
  if (mapped === "rate_limited" && rate_limit_reset) {
    friendlyDetail = rateLimitDetail(rate_limit_reset) ?? prettifyStreamError(detail, reason);
  } else {
    friendlyDetail = prettifyStreamError(detail, reason);
  }

  setChatStates((prev) => {
    const next = new Map(prev);
    const cur = next.get(key) ?? emptyState();
    const msgs = [...cur.messages];
    const lastIdx = msgs.length - 1;
    const partial: NonNullable<Message["partial"]> = { status: mapped, detail: friendlyDetail };
    if (actions) partial.actions = actions;
    if (rate_limit_reset) partial.retryAfter = rate_limit_reset;
    if (lastIdx >= 0 && msgs[lastIdx].role === "assistant") {
      msgs[lastIdx] = { ...msgs[lastIdx], streaming: false, reconnecting: undefined, partial };
    } else {
      msgs.push({ role: "assistant", content: "", timestamp: new Date(), partial });
    }
    next.set(key, { ...cur, messages: msgs, thinking: false });
    return next;
  });
}

export function applyPausedForCooldownEvent(
  setChatStates: SetChatStates,
  key: string,
  retryAfter: string,
  estimatedSeconds: number,
) {
  const friendly = rateLimitDetail(retryAfter);
  setChatStates((prev) => {
    const next = new Map(prev);
    const cur = next.get(key) ?? emptyState();
    const msgs = [...cur.messages];
    const lastIdx = msgs.length - 1;
    const partial: NonNullable<Message["partial"]> = {
      status: "rate_limited",
      detail: friendly ?? "Rate limit hit — the turn has been paused. Resume after the cooldown.",
      retryAfter,
      estimatedSeconds,
    };
    if (lastIdx >= 0 && msgs[lastIdx].role === "assistant") {
      msgs[lastIdx] = { ...msgs[lastIdx], streaming: false, reconnecting: undefined, partial };
    } else {
      msgs.push({ role: "assistant", content: "", timestamp: new Date(), partial });
    }
    next.set(key, { ...cur, messages: msgs, thinking: false });
    return next;
  });
}
