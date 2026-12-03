/**
 * @file Central chat session management hook for Nexus.
 *
 * Owns all chat state (`chatStates` keyed by session key), SSE event routing,
 * abort controller management, lazy history loading, message rollback, and
 * the auto-send logic for hidden seeds.
 *
 * The special key `NEW_KEY` represents the not-yet-created session (empty input
 * before the first message). The server adopts the client-minted id verbatim,
 * so on the first SSE frame of any kind the session is promoted to its final
 * `session_id` via `setActiveSession` — a reload mid-first-turn can then
 * re-attach through the normal session-select path instead of losing the chat.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import type { Message } from "../components/ChatView";
import { chatStream, truncateSession, compactSession, rollbackLastMessage, resumePausedTurn, HIDDEN_SEED_MARKER, checkTurnActive, resumeTurnStream, cancelChatTurn, deleteQueuedMessage, respondToUserRequestStream, subscribeSessionEvents, continueTeamCascade, type SessionSummary, type StreamEvent, type UserRequestPayload } from "../api";
import { NEW_KEY, emptyState, type ChatState, type UseChatSessionResult } from "../types/chat";
import { applyDeltaEvent, applyThinkingEvent, applyToolEvent, applyDoneEvent, applyLimitReachedEvent, applyErrorEvent, applyPausedForCooldownEvent, applyReconnectingEvent, applyQueuedAckEvent, applyUserEnqueuedEvent, applyUserInjectedEvent, applyQueueRemovedEvent, applyTurnBotEvent, applyTurnStartedEvent, applyRoutingEvent, applyCascadeCappedEvent } from "./streamEventHandlers";
import { loadSessionHistory as loadHistory } from "./loadSessionHistory";
import { tryRecoverSession, appendConnectionErrorBanner } from "./sendHelpers";

export type { UseChatSessionResult };

/**
 * Cap on how many sessions keep their full message history pinned in React
 * state. Each ChatState holds the complete message list (with tool timelines
 * and traces) for its session, so without a cap, a user who clicks through
 * dozens of sessions accumulates megabytes of JSON in JS heap for the tab's
 * lifetime — growing GC pressure and slowing every keystroke. Evicted sessions
 * are re-fetched on next select via the existing lazy-load path. NEW_KEY, the
 * active session, and any session with an in-flight turn (thinking) are never
 * evicted.
 */
const MAX_CACHED_SESSIONS = 8;

/**
 * Hook for managing multiple concurrent chat sessions with SSE streaming.
 *
 * Maintains a `Map<sessionKey, ChatState>` to preserve the state of all open
 * sessions simultaneously — switching sessions or views never interrupts an
 * in-progress stream or loses typed text.
 *
 * @param deps.availableModels - List of models available for selection.
 * @param deps.lastUsedModel - Last model used by the user (persisted).
 * @param deps.defaultModel - Default model from the server configuration.
 * @param deps.persistUsedModel - Persists the chosen model for future sessions.
 * @param deps.onPendingHitl - Optional sink for pending HITL prompts found on
 *   a loaded session detail (session-open recovery of lost SSE prompts).
 * @param freshSessionId - Factory that generates a UUID for new pending sessions;
 *   needed to open the event SSE channel before the first send.
 * @returns Full set of state and handlers for the chat views.
 */
export function useChatSession(
  deps: { availableModels: string[]; lastUsedModel: string; defaultModel: string; persistUsedModel: (model: string) => void; onPendingHitl?: (sessionId: string, pending: UserRequestPayload[]) => void },
  freshSessionId: () => string,
): UseChatSessionResult {
  const { availableModels, lastUsedModel, defaultModel, persistUsedModel, onPendingHitl } = deps;

  const [chatStates, setChatStates] = useState<Map<string, ChatState>>(() => {
    const m = new Map<string, ChatState>();
    m.set(NEW_KEY, emptyState());
    return m;
  });
  const [activeSession, setActiveSession] = useState<string | null>(null);
  const [sessionsRevision, setSessionsRevision] = useState(0);
  const [pendingSessionId, setPendingSessionId] = useState<string>(() => freshSessionId());
  // Optimistic placeholder for the session being created on first send.
  // Cleared once the backend's session list confirms it (or on a fresh /new).
  const [pendingNewSession, setPendingNewSession] = useState<SessionSummary | null>(null);

  // AbortController for the in-flight /chat/stream fetch, per session key.
  // Used by the Stop button to tear down the request client-side; the
  // backend-side cancel is a separate POST to /chat/{sid}/cancel.
  const abortControllersRef = useRef<Map<string, AbortController>>(new Map());

  // Auto-send queue: when handleOpenInChat navigates to a fresh session
  // with a hidden-seed, we stash {sid, seed} here and let a useEffect
  // fire the send() call after activeSession has propagated through state.
  const pendingAutoSend = useRef<{ sid: string; seed: string } | null>(null);

  const activeKey = activeSession ?? NEW_KEY;
  const activeState = chatStates.get(activeKey) ?? emptyState();

  const isRealModel = useCallback(
    (s: string) => !!s && s !== "auto" && availableModels.includes(s),
    [availableModels],
  );

  const computeSeedModel = useCallback((preferred?: string): string => {
    if (preferred && isRealModel(preferred)) return preferred;
    if (isRealModel(lastUsedModel)) return lastUsedModel;
    if (isRealModel(defaultModel)) return defaultModel;
    return availableModels[0] ?? "";
  }, [isRealModel, lastUsedModel, defaultModel, availableModels]);

  const patchState = useCallback((key: string, patch: Partial<ChatState>) => {
    setChatStates((prev) => {
      const next = new Map(prev);
      const cur = next.get(key) ?? emptyState();
      next.set(key, { ...cur, ...patch });
      return next;
    });
  }, []);

  // LRU tracking + eviction for the chatStates Map (see MAX_CACHED_SESSIONS).
  // accessOrderRef holds session keys least-recently-used first; the active
  // session is bumped to the end whenever it changes.
  const accessOrderRef = useRef<string[]>([]);
  useEffect(() => {
    const order = accessOrderRef.current;
    const i = order.indexOf(activeKey);
    if (i >= 0) order.splice(i, 1);
    order.push(activeKey);
  }, [activeKey]);

  useEffect(() => {
    if (chatStates.size <= MAX_CACHED_SESSIONS) return;
    setChatStates((prev) => {
      if (prev.size <= MAX_CACHED_SESSIONS) return prev;
      const order = accessOrderRef.current;
      let victim: string | null = null;
      for (const key of order) {
        if (key === NEW_KEY || key === activeKey) continue;
        const st = prev.get(key);
        if (!st || st.thinking) continue; // never drop an in-flight turn
        victim = key;
        break;
      }
      if (!victim) return prev; // nothing evictable right now
      const next = new Map(prev);
      next.delete(victim);
      // Prune the access order to surviving keys so it can't grow unbounded.
      accessOrderRef.current = order.filter((k) => next.has(k));
      return next;
    });
  }, [chatStates, activeKey, setChatStates]);

  const loadSessionHistory = useCallback(
    async (id: string) => {
      const detail = await loadHistory(id, setChatStates, computeSeedModel, patchState);
      // Session-open HITL recovery: a prompt whose live `user_request` event
      // was lost (dead SSE channel / reload) still rides the session detail.
      // The approval queue dedupes by request_id against live events.
      if (detail?.pending?.length && onPendingHitl) onPendingHitl(id, detail.pending);
    },
    [computeSeedModel, patchState, onPendingHitl],
  );

  // Mirror of chatStates for event subscriptions — the effects below must
  // not resubscribe on every state mutation, so they read through this ref.
  const chatStatesRef = useRef(chatStates);
  chatStatesRef.current = chatStates;

  const handleNewChat = useCallback((projectId?: string | null) => {
    setActiveSession(null);
    setChatStates((prev) => { const next = new Map(prev); next.set(NEW_KEY, { ...emptyState(), selectedModel: computeSeedModel(), projectId: projectId ?? null }); return next; });
    setPendingSessionId(freshSessionId());
    setPendingNewSession(null);
  }, [computeSeedModel, freshSessionId]);

  const handleInputChange = useCallback((v: string) => patchState(activeKey, { input: v }), [activeKey, patchState]);

  const handleAttachmentsChange = useCallback(
    (files: { name: string; vaultPath: string }[]) => patchState(activeKey, { attachments: files }),
    [activeKey, patchState],
  );

  const handleModelChange = useCallback((model: string) => {
    patchState(activeKey, { selectedModel: model });
    persistUsedModel(model);
  }, [activeKey, patchState, persistUsedModel]);

  const handleRollback = useCallback(async (visibleIdx: number) => {
    const key = activeKey;
    const state = chatStates.get(key) ?? emptyState();
    if (state.thinking) return;
    const visible = state.messages.filter((m) => (m.content ?? "").trim().length > 0 || m.partial != null || (m.timeline ?? []).length > 0);
    const targetMsg = visible[visibleIdx];
    if (!targetMsg || targetMsg.role !== "user") return;
    const fullIdx = state.messages.indexOf(targetMsg);
    if (fullIdx === -1) return;
    patchState(key, { messages: state.messages.slice(0, fullIdx), input: targetMsg.content });
    if (activeSession) try { await truncateSession(activeSession, fullIdx); } catch { /* best-effort */ }
  }, [activeKey, activeSession, chatStates, patchState]);

  const send = useCallback(async (override?: unknown) => {
    const key = activeKey;
    const state = chatStates.get(key) ?? emptyState();
    // Hidden internal run sessions (bot activity view) are read-only.
    if (state.readOnly) return;
    // ``override`` can be a plain string OR ``{ text, inPlace, bypassSecretGuard }``.
    // ``inPlace`` resumes a partial assistant: no new user bubble,
    // no new placeholder — deltas stream into the existing last assistant.
    // ``bypassSecretGuard`` is set by the input bar when the user explicitly
    // chose "Send anyway" on the secret-detected modal.
    let overrideText: string | undefined;
    let inPlace = false;
    let bypassSecretGuard = false;
    let inputMode: "voice" | "text" | undefined;
    // ``extraAttachments`` rides through ``onSend`` from the input bar's voice
    // flow: the recording is uploaded to the vault and we want it to land on
    // the same turn as the (possibly empty) typed text without a state-update
    // round-trip through ``state.attachments``. The optional ``mimeType``
    // forces the backend to treat the file as audio — webm sniffs to
    // ``video/webm`` by default, which would otherwise route through the
    // document branch and skip transcription.
    type ExtraAtt = { name: string; vaultPath: string; mimeType?: string };
    let extraAttachments: ExtraAtt[] = [];
    if (typeof override === "string") { overrideText = override; }
    else if (override && typeof override === "object") {
      const o = override as {
        text?: unknown;
        inPlace?: unknown;
        bypassSecretGuard?: unknown;
        extraAttachments?: unknown;
        inputMode?: unknown;
      };
      if (typeof o.text === "string") overrideText = o.text;
      if (typeof o.inPlace === "boolean") inPlace = o.inPlace;
      if (typeof o.bypassSecretGuard === "boolean") bypassSecretGuard = o.bypassSecretGuard;
      if (o.inputMode === "voice" || o.inputMode === "text") inputMode = o.inputMode;
      if (Array.isArray(o.extraAttachments)) {
        extraAttachments = o.extraAttachments.flatMap((a): ExtraAtt[] => {
          if (!a || typeof a !== "object") return [];
          const r = a as { name?: unknown; vaultPath?: unknown; mimeType?: unknown };
          if (typeof r.vaultPath !== "string" || typeof r.name !== "string") return [];
          return [{
            name: r.name,
            vaultPath: r.vaultPath,
            ...(typeof r.mimeType === "string" ? { mimeType: r.mimeType } : {}),
          }];
        });
      }
    }
    const rawText = (overrideText ?? state.input).trim();
    const allAttachments: ExtraAtt[] = extraAttachments.length > 0
      ? [...state.attachments, ...extraAttachments]
      : state.attachments;
    const hasAttachments = allAttachments.length > 0;
    if (!rawText && !hasAttachments) return;

    // ── Queue-then-inject ────────────────────────────────────────────────
    // A send while the agent is processing enqueues server-side instead of
    // starting a parallel turn. The runner injects it at the next tool
    // boundary or chains it as a follow-up turn; the chip lives in
    // ChatState.queued until `user_injected` promotes it to a bubble.
    if (state.thinking) {
      const isHiddenSeed = rawText.startsWith(HIDDEN_SEED_MARKER);
      // Never queue hidden seeds, in-place resumes, attachments (v1 is
      // text-only) or slash commands — they can't run mid-turn.
      if (isHiddenSeed || inPlace || hasAttachments || rawText.startsWith("/")) return;
      const sidForQueue = activeSession ?? pendingSessionId;
      patchState(key, { input: "", queued: [...(state.queued ?? []), { text: rawText }] });
      try {
        await chatStream(rawText, sidForQueue, (event) => {
          const k = activeKey;
          if (event.type === "queued") {
            applyQueuedAckEvent(setChatStates, k, event.qid);
          } else if (event.type === "user_enqueued") {
            applyUserEnqueuedEvent(setChatStates, k, event.qid, event.text, event.origin);
          }
          // Injection/chaining events arrive on the running turn's own
          // stream (the dispatcher below), not on this short ack stream.
        });
      } catch {
        // Enqueue failed (network / 409) — restore the text.
        setChatStates((prev) => {
          const next = new Map(prev);
          const cur = next.get(key) ?? emptyState();
          next.set(key, { ...cur, queued: (cur.queued ?? []).slice(0, -1), input: cur.input || rawText });
          return next;
        });
      }
      return;
    }

    // Attachments now ride a structured `attachments` field on the request
    // body; the backend translates each entry into a multipart `ContentPart`
    // so vision-capable models receive the image/audio/document bytes
    // natively. We no longer splice `[name](vault://path)` markdown links
    // into the user message text — the chat bubble renders the attachment
    // chips from `userMsg.attachments` directly.
    const text = rawText;
    const attachmentsForRequest = hasAttachments
      ? allAttachments.map((a) => ({
          vault_path: a.vaultPath,
          ...(a.mimeType ? { mime_type: a.mimeType } : {}),
        }))
      : undefined;
    const isHidden = text.startsWith(HIDDEN_SEED_MARKER);
    const userMsg: Message = { role: "user", content: text, timestamp: new Date(), attachments: hasAttachments ? [...allAttachments] : undefined };
    const placeholderAsst: Message = { role: "assistant", content: "", trace: [], timeline: [], timestamp: new Date(), streaming: true };
    // In-place resume: keep the trailing assistant, clear its partial flag,
    // mark it streaming, let delta/tool events append to it. No user bubble.
    const lastIsAssistant = state.messages.length > 0 && state.messages[state.messages.length - 1].role === "assistant";
    const resumeInPlace = inPlace && lastIsAssistant;
    patchState(key, {
      input: "", thinking: true, attachments: [],
      // A fresh user message supersedes a cap banner (if the bots keep
      // mentioning each other, a new cap event re-fires).
      cascadeCapped: null,
      messages: resumeInPlace
        ? state.messages.map((m, i) => i === state.messages.length - 1 ? { ...m, partial: undefined, streaming: true } : m)
        : isHidden ? [...state.messages, placeholderAsst] : [...state.messages, userMsg, placeholderAsst],
    });

    // For a new chat, send our client-side session id so the HITL
    // EventSource (opened on that id) and the backend's session agree.
    const sidForPost = activeSession ?? pendingSessionId;
    const abortController = new AbortController();
    abortControllersRef.current.set(key, abortController);
    const sendModel = state.selectedModel && state.selectedModel !== "auto" ? state.selectedModel : "";
    let sawDone = false;

    // First-message optimistic UX: show the new chat in the sidebar
    // immediately, without waiting for the round-trip / `done` event.
    // The hidden-seed turn (vault dispatch / kanban) is intentionally
    // excluded — those flows already manage their own session listing.
    // The sidebar treats `pendingSessionId` as the highlighted row via the
    // placeholder until the backend's session list takes over.
    if (!activeSession && !isHidden) {
      const visibleText = (rawText || "Untitled").trim();
      const titleSnippet = visibleText.length > 60
        ? `${visibleText.slice(0, 57).trimEnd()}…`
        : visibleText || "New session";
      const nowSec = Math.floor(Date.now() / 1000);
      setPendingNewSession({
        id: sidForPost,
        title: titleSnippet,
        created_at: nowSec,
        updated_at: nowSec,
        message_count: 1,
        project_id: state.projectId ?? null,
      });
    }

    // Mutable routing for this stream. A fresh session is promoted on the
    // FIRST SSE frame of any kind (see `promote` below); a queued follow-up
    // then chains into another turn on the SAME stream, and its events must
    // target the promoted key (and skip the migration path in applyDoneEvent).
    let streamKey = key;
    let streamActiveSession = activeSession;

    // Early session promotion: the server adopts the client-minted
    // `pendingSessionId` verbatim, so the id is final the moment the POST
    // is accepted. On the first frame (queued ack, turn_started, first
    // delta — anything) migrate NEW_KEY → pendingSessionId so a reload
    // mid-first-turn lands on a real session id and re-attaches via the
    // normal session-select path. Network/HTTP errors before any frame
    // never get here and keep the legacy `__new__` behavior.
    const promotable = !activeSession && key === NEW_KEY && !!sidForPost && sidForPost !== NEW_KEY;
    let promoted = false;
    const promote = () => {
      if (promoted || !promotable) return;
      promoted = true;
      streamKey = sidForPost;
      streamActiveSession = sidForPost;
      setChatStates((prev) => {
        const next = new Map(prev);
        const fresh = next.get(NEW_KEY) ?? emptyState();
        // Move the live turn state wholesale — messages, thinking, queued
        // chips, projectId, selectedModel all carry over. input/attachments
        // were already cleared by the optimistic send patch. historyLoaded
        // guards the lazy loader against clobbering the streaming state.
        next.set(sidForPost, { ...fresh, historyLoaded: true, projectId: fresh.projectId ?? null });
        next.set(NEW_KEY, { ...emptyState(), selectedModel: fresh.selectedModel });
        return next;
      });
      setActiveSession(sidForPost);
      // Re-key the abort controller so Stop (which resolves the controller
      // through activeKey) still finds the in-flight stream after promotion.
      const ac = abortControllersRef.current.get(key);
      if (ac) {
        abortControllersRef.current.delete(key);
        abortControllersRef.current.set(sidForPost, ac);
      }
    };

    try {
      await chatStream(text, sidForPost, (event) => {
        promote();
        if (event.type === "delta") {
          applyDeltaEvent(setChatStates, streamKey, event.text);
        } else if (event.type === "thinking") {
          applyThinkingEvent(setChatStates, streamKey, event.text);
        } else if (event.type === "tool") {
          applyToolEvent(setChatStates, streamKey, { name: event.name, args: event.args, result_preview: event.result_preview, result: event.result });
        } else if (event.type === "done") {
          sawDone = true;
          applyDoneEvent(setChatStates, (id) => setActiveSession(id), setSessionsRevision, persistUsedModel, streamKey, streamActiveSession, state.selectedModel, event);
          if (!streamActiveSession) {
            streamActiveSession = event.session_id;
            streamKey = event.session_id;
          }
        } else if (event.type === "limit_reached") {
          applyLimitReachedEvent(setChatStates, streamKey, event.iterations);
        } else if (event.type === "reconnecting") {
          applyReconnectingEvent(setChatStates, streamKey, {
            attempt: event.attempt,
            maxAttempts: event.maxAttempts,
            delaySeconds: event.delaySeconds,
            reason: event.reason,
          });
        } else if (event.type === "paused_for_cooldown") {
          applyPausedForCooldownEvent(setChatStates, streamKey, event.retry_after, event.estimated_seconds);
        } else if (event.type === "error") {
          applyErrorEvent(setChatStates, streamKey, event);
        } else if (event.type === "queued") {
          applyQueuedAckEvent(setChatStates, streamKey, event.qid);
        } else if (event.type === "user_enqueued") {
          applyUserEnqueuedEvent(setChatStates, streamKey, event.qid, event.text, event.origin);
        } else if (event.type === "user_injected") {
          applyUserInjectedEvent(setChatStates, streamKey, event.qid, event.text, event.origin, event.team_pass);
        } else if (event.type === "queue_removed") {
          applyQueueRemovedEvent(setChatStates, streamKey, event.qid);
        } else if (event.type === "team_cascade_capped") {
          applyCascadeCappedEvent(setChatStates, streamKey, event.max);
        } else if (event.type === "turn_bot") {
          applyTurnBotEvent(setChatStates, streamKey, event.bot);
        } else if (event.type === "turn_started") {
          // Own POST stream: the bubble exists optimistically; only the
          // routing decision is new information here.
          if (event.routing) applyRoutingEvent(setChatStates, streamKey, event.routing);
        }
      }, abortController.signal, sendModel, { bypassSecretGuard, attachments: attachmentsForRequest, inputMode, projectId: state.projectId });

      if (!sawDone && !abortController.signal.aborted) {
        // Server closed the stream without a terminal `done`. Check if the
        // backend turn is still running (machine sleep, network blip). If so,
        // reconnect to the live turn via the resume endpoint. If not, fall
        // back to reloading persisted history.
        const recoverSid = activeSession ?? sidForPost;
        if (recoverSid) {
          const turnStatus = await checkTurnActive(recoverSid).catch(() => ({ running: false }));
          if (turnStatus.running) {
            // Reset the trailing assistant message so replayed deltas
            // re-accumulate from scratch (the server replays from turn start).
            // `streamKey` follows early promotion (NEW_KEY → session id).
            setChatStates((prev) => {
              const next = new Map(prev);
              const cur = next.get(streamKey) ?? emptyState();
              const msgs = cur.messages.slice();
              const lastIdx = msgs.length - 1;
              if (lastIdx >= 0 && msgs[lastIdx].role === "assistant") {
                msgs[lastIdx] = { ...msgs[lastIdx], content: "", trace: [], timeline: [], streaming: true };
              }
              next.set(streamKey, { ...cur, messages: msgs, thinking: true });
              return next;
            });
            const resumeAbort = new AbortController();
            abortControllersRef.current.set(streamKey, resumeAbort);
            let resumeDone = false;
            try {
              await resumeTurnStream(recoverSid, (event) => {
                if (event.type === "delta") {
                  applyDeltaEvent(setChatStates, streamKey, event.text);
                } else if (event.type === "thinking") {
                  applyThinkingEvent(setChatStates, streamKey, event.text);
                } else if (event.type === "tool") {
                  applyToolEvent(setChatStates, streamKey, { name: event.name, args: event.args, result_preview: event.result_preview, result: event.result });
                } else if (event.type === "done") {
                  resumeDone = true;
                  applyDoneEvent(setChatStates, (id) => setActiveSession(id), setSessionsRevision, persistUsedModel, streamKey, streamActiveSession, state.selectedModel, event);
                } else if (event.type === "limit_reached") {
                  applyLimitReachedEvent(setChatStates, streamKey, event.iterations);
                } else if (event.type === "reconnecting") {
                  applyReconnectingEvent(setChatStates, streamKey, { attempt: event.attempt, maxAttempts: event.maxAttempts, delaySeconds: event.delaySeconds, reason: event.reason });
                } else if (event.type === "paused_for_cooldown") {
                  applyPausedForCooldownEvent(setChatStates, streamKey, event.retry_after, event.estimated_seconds);
                } else if (event.type === "error") {
                  applyErrorEvent(setChatStates, streamKey, event);
                } else if (event.type === "turn_bot") {
                  applyTurnBotEvent(setChatStates, streamKey, event.bot);
                } else if (event.type === "turn_started") {
                  if (event.routing) applyRoutingEvent(setChatStates, streamKey, event.routing);
                }
              }, resumeAbort.signal);
              if (!resumeDone && !resumeAbort.signal.aborted) {
                // Resume stream also died — fall back to history reload.
                setChatStates((prev) => { const next = new Map(prev); const cur = next.get(streamKey) ?? emptyState(); next.set(streamKey, { ...cur, historyLoaded: false, thinking: false }); return next; });
                void loadSessionHistory(recoverSid);
              }
            } catch (err) {
              if (!(err instanceof DOMException && err.name === "AbortError")) {
                const recovered = await tryRecoverSession(recoverSid, streamKey, streamActiveSession, setChatStates, setActiveSession, loadSessionHistory);
                if (!recovered) appendConnectionErrorBanner(err, streamKey, setChatStates);
              }
            } finally {
              if (abortControllersRef.current.get(streamKey) === resumeAbort) abortControllersRef.current.delete(streamKey);
            }
          } else {
            // Turn is not running — reload persisted history for partial progress.
            setChatStates((prev) => { const next = new Map(prev); const cur = next.get(streamKey) ?? emptyState(); next.set(streamKey, { ...cur, historyLoaded: false, thinking: false }); return next; });
            if (!activeSession) setActiveSession(recoverSid);
            void loadSessionHistory(recoverSid);
          }
        } else {
          patchState(streamKey, { thinking: false });
        }
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        // User clicked Stop; the UI was already updated by handleStop.
      } else {
        // Network/fetch error — try to recover persisted partial progress.
        const recoverSid = activeSession ?? sidForPost;
        const recovered = recoverSid
          ? await tryRecoverSession(recoverSid, streamKey, streamActiveSession, setChatStates, setActiveSession, loadSessionHistory)
          : false;
        if (!recovered) appendConnectionErrorBanner(err, streamKey, setChatStates);
      }
    } finally {
      if (abortControllersRef.current.get(streamKey) === abortController) abortControllersRef.current.delete(streamKey);
    }
  }, [activeKey, activeSession, chatStates, patchState, pendingSessionId, loadSessionHistory, persistUsedModel]);

  // Fire off the queued auto-send once activeSession has propagated. This
  // is how the Kanban "Open in chat" icon kicks off a hidden-seed turn
  // immediately, without the user seeing the seed in the input.
  useEffect(() => {
    const pending = pendingAutoSend.current;
    if (!pending || pending.sid !== activeSession) return;
    pendingAutoSend.current = null;
    void send(pending.seed);
  }, [activeSession, send]);

  // Drop the optimistic placeholder once the session is live AND its first
  // turn is no longer streaming — the backend's session list owns the row
  // from then on. (Early promotion makes activeSession match the
  // placeholder id on the first SSE frame; dropping there would blank the
  // sidebar row mid-turn because the list only refetches on revision bumps.)
  // Also kick off a delayed second sidebar refresh: the LLM autotitle
  // task runs concurrently with the agent and *usually* finishes first,
  // but on a very short turn it may land just after `done`, so we
  // re-fetch ~2.5s later to pick up the LLM-generated title.
  useEffect(() => {
    if (!pendingNewSession || activeSession !== pendingNewSession.id) return;
    if (chatStates.get(pendingNewSession.id)?.thinking) return;
    setPendingNewSession(null);
    const t = setTimeout(() => setSessionsRevision((r) => r + 1), 2500);
    return () => clearTimeout(t);
  }, [activeSession, pendingNewSession, chatStates]);

  const handleStop = useCallback(() => {
    const key = activeKey;
    const sidForCancel = activeSession ?? pendingSessionId;
    // Best-effort server cancel (unblocks HITL waits + cancels the turn task).
    cancelChatTurn(sidForCancel).catch(() => {});
    abortControllersRef.current.get(key)?.abort();
    // Flip thinking off and mark the placeholder as stopped. The server
    // drops the queue on cancel — clear chips locally too, since the
    // aborted stream may die before the `queue_removed` events arrive.
    setChatStates((prev) => {
      const next = new Map(prev);
      const cur = next.get(key);
      if (!cur) return prev;
      const msgs = cur.messages.slice();
      const lastIdx = msgs.length - 1;
      if (lastIdx >= 0 && msgs[lastIdx].role === "assistant") {
        const existing = msgs[lastIdx].content;
        msgs[lastIdx] = { ...msgs[lastIdx], content: existing ? `${existing}\n\n_[stopped by user]_` : "_[stopped by user]_", streaming: false };
      }
      next.set(key, { ...cur, messages: msgs, thinking: false, queued: [] });
      return next;
    });
  }, [activeKey, activeSession, pendingSessionId]);

  /** Remove a queued (not yet injected) message — the chip's × button.
   * Optimistic locally; the server publishes `queue_removed` for every
   * other subscribed client. */
  const handleRemoveQueued = useCallback((qid: string) => {
    setChatStates((prev) => {
      const next = new Map(prev);
      const cur = next.get(activeKey);
      if (!cur || !(cur.queued ?? []).some((q) => q.qid === qid)) return prev;
      next.set(activeKey, { ...cur, queued: (cur.queued ?? []).filter((q) => q.qid !== qid) });
      return next;
    });
    const sid = activeSession;
    if (sid) void deleteQueuedMessage(sid, qid);
  }, [activeKey, activeSession]);

  // ── Fixed-session operations (coordinator bubble) ─────────────────────
  //
  // The bubble drives the master session while the user may be anywhere
  // else in the app. These variants target an explicit session id instead
  // of `activeKey`: no NEW_KEY migration, no optimistic sidebar row — the
  // session already exists server-side.

  /** Event handler for a stream bound to a fixed session key. Mirrors the
   * switch inside `send`, minus the fresh-session migration. */
  const makeFixedSessionHandler = useCallback(
    (key: string, selectedModel: string | undefined) => (event: StreamEvent) => {
      if (event.type === "delta") {
        applyDeltaEvent(setChatStates, key, event.text);
      } else if (event.type === "thinking") {
        applyThinkingEvent(setChatStates, key, event.text);
      } else if (event.type === "tool") {
        applyToolEvent(setChatStates, key, { name: event.name, args: event.args, result_preview: event.result_preview });
      } else if (event.type === "done") {
        applyDoneEvent(setChatStates, setActiveSession, setSessionsRevision, persistUsedModel, key, key, selectedModel, event);
      } else if (event.type === "limit_reached") {
        applyLimitReachedEvent(setChatStates, key, event.iterations);
      } else if (event.type === "reconnecting") {
        applyReconnectingEvent(setChatStates, key, {
          attempt: event.attempt, maxAttempts: event.maxAttempts, delaySeconds: event.delaySeconds, reason: event.reason,
        });
      } else if (event.type === "paused_for_cooldown") {
        applyPausedForCooldownEvent(setChatStates, key, event.retry_after, event.estimated_seconds);
      } else if (event.type === "error") {
        applyErrorEvent(setChatStates, key, event);
      } else if (event.type === "queued") {
        applyQueuedAckEvent(setChatStates, key, event.qid);
      } else if (event.type === "user_enqueued") {
        applyUserEnqueuedEvent(setChatStates, key, event.qid, event.text, event.origin);
      } else if (event.type === "user_injected") {
        applyUserInjectedEvent(setChatStates, key, event.qid, event.text, event.origin, event.team_pass);
      } else if (event.type === "queue_removed") {
        applyQueueRemovedEvent(setChatStates, key, event.qid);
      } else if (event.type === "turn_started") {
        applyTurnStartedEvent(setChatStates, key, event.message ?? "", event.origin, event.team_pass, event.routing);
        // The optimistic user bubble may already exist (sendToSession) —
        // in that case applyTurnStartedEvent no-ops without stamping.
        if (event.routing) applyRoutingEvent(setChatStates, key, event.routing);
      } else if (event.type === "team_cascade_capped") {
        applyCascadeCappedEvent(setChatStates, key, event.max);
      } else if (event.type === "turn_bot") {
        applyTurnBotEvent(setChatStates, key, event.bot);
      }
    },
    [persistUsedModel],
  );

  /** Attach to a running turn via the replay endpoint. Resets/creates the
   * trailing assistant bubble first — the server replays from turn start. */
  const reattachRunningTurn = useCallback(async (sid: string, key: string, selectedModel: string | undefined) => {
    setChatStates((prev) => {
      const next = new Map(prev);
      const cur = next.get(key) ?? emptyState();
      const msgs = cur.messages.slice();
      const lastIdx = msgs.length - 1;
      if (lastIdx >= 0 && msgs[lastIdx].role === "assistant") {
        msgs[lastIdx] = { ...msgs[lastIdx], content: "", trace: [], timeline: [], streaming: true, partial: undefined };
      } else {
        msgs.push({ role: "assistant", content: "", trace: [], timeline: [], timestamp: new Date(), streaming: true });
      }
      next.set(key, { ...cur, messages: msgs, thinking: true });
      return next;
    });
    const resumeAbort = new AbortController();
    abortControllersRef.current.set(key, resumeAbort);
    const handler = makeFixedSessionHandler(key, selectedModel);
    let sawDone = false;
    try {
      await resumeTurnStream(sid, (event) => {
        if (event.type === "done") sawDone = true;
        handler(event);
      }, resumeAbort.signal);
      if (!sawDone && !resumeAbort.signal.aborted) {
        patchState(key, { historyLoaded: false, thinking: false });
        void loadSessionHistory(sid);
      }
    } catch (err) {
      if (!(err instanceof DOMException && err.name === "AbortError")) {
        patchState(key, { historyLoaded: false, thinking: false });
        void loadSessionHistory(sid);
      }
    } finally {
      if (abortControllersRef.current.get(key) === resumeAbort) abortControllersRef.current.delete(key);
    }
  }, [makeFixedSessionHandler, patchState, loadSessionHistory]);

  /** Guard against concurrent attaches for the same session (bubble mount +
   * popup open racing a user send). */
  const attachingRef = useRef<Set<string>>(new Set());

  /** Load history for a session without selecting it, then attach to its
   * running turn if one exists (started from another surface / before a
   * reload). No-op when our own stream is already live. */
  const attachToSession = useCallback(async (sessionId: string) => {
    if (attachingRef.current.has(sessionId)) return;
    attachingRef.current.add(sessionId);
    try {
      const st = chatStates.get(sessionId);
      if (!st || !st.historyLoaded) await loadSessionHistory(sessionId);
      const after = chatStates.get(sessionId);
      if (after?.thinking || abortControllersRef.current.has(sessionId)) return;
      const turnStatus = await checkTurnActive(sessionId).catch(() => ({ running: false }));
      if (turnStatus.running) {
        const st2 = chatStates.get(sessionId);
        await reattachRunningTurn(sessionId, sessionId, st2?.selectedModel);
      }
    } finally {
      attachingRef.current.delete(sessionId);
    }
  }, [chatStates, loadSessionHistory, reattachRunningTurn]);

  const handleSessionSelect = useCallback((id: string) => {
    setActiveSession(id);
    // Loads history when needed AND attaches to a running turn (started by
    // another tab / a coordinator dispatch) so an opened chat
    // never sits empty while its turn streams on another surface.
    void attachToSession(id);
  }, [attachToSession]);

  // ── Live follow of the active session ─────────────────────────────────
  //
  // A turn can be launched into the open chat from a surface whose SSE
  // response this page never sees (second tab, coordinator
  // dispatch). Without this, the chat sits frozen on stale history while
  // the global voice-ack plays the completion sound — "the reply sound
  // played but the chat stayed empty". The session events channel carries
  // the turn lifecycle; use it to attach to the live stream (replayed
  // from turn start) or to pull the persisted result once it settles.
  useEffect(() => {
    const sid = activeSession;
    if (!sid) return;
    const sub = subscribeSessionEvents(sid, (event) => {
      const st = chatStatesRef.current.get(sid);
      const ownStream = abortControllersRef.current.has(sid) || st?.thinking;
      if (event.kind === "turn_started") {
        if (ownStream) return; // our POST's own response is the stream
        if (attachingRef.current.has(sid)) return;
        attachingRef.current.add(sid);
        void reattachRunningTurn(sid, sid, st?.selectedModel)
          .catch(() => {})
          .finally(() => attachingRef.current.delete(sid));
      } else if (event.kind === "team_cascade_capped") {
        applyCascadeCappedEvent(setChatStates, sid, event.data.max ?? 0);
      } else if (event.kind === "turn_settled") {
        if (ownStream) return; // done already applied the reply
        if (!st?.historyLoaded) return;
        patchState(sid, { historyLoaded: false });
        void loadSessionHistory(sid);
      }
    });
    return () => sub.close();
  }, [activeSession, reattachRunningTurn, loadSessionHistory, patchState]);

  /** Send a message into a fixed session (coordinator bubble). Enqueues on
   * the server when a turn is already running — same queue-then-inject
   * semantics as the main composer. */
  const sendToSession = useCallback(async (sessionId: string, text: string) => {
    const key = sessionId;
    const rawText = text.trim();
    if (!rawText) return;
    const state = chatStates.get(key) ?? emptyState();

    if (state.thinking) {
      // Slash commands and hidden seeds can't run mid-turn.
      if (rawText.startsWith("/") || rawText.startsWith(HIDDEN_SEED_MARKER)) return;
      patchState(key, { queued: [...(state.queued ?? []), { text: rawText }] });
      try {
        await chatStream(rawText, sessionId, (event) => {
          if (event.type === "queued") applyQueuedAckEvent(setChatStates, key, event.qid);
          else if (event.type === "user_enqueued") applyUserEnqueuedEvent(setChatStates, key, event.qid, event.text, event.origin);
        });
      } catch {
        setChatStates((prev) => {
          const next = new Map(prev);
          const cur = next.get(key) ?? emptyState();
          next.set(key, { ...cur, queued: (cur.queued ?? []).slice(0, -1), input: cur.input || rawText });
          return next;
        });
      }
      return;
    }

    const userMsg: Message = { role: "user", content: rawText, timestamp: new Date() };
    const placeholderAsst: Message = { role: "assistant", content: "", trace: [], timeline: [], timestamp: new Date(), streaming: true };
    patchState(key, { input: "", thinking: true, messages: [...state.messages, userMsg, placeholderAsst] });

    const abortController = new AbortController();
    abortControllersRef.current.set(key, abortController);
    const sendModel = state.selectedModel && state.selectedModel !== "auto" ? state.selectedModel : "";
    const handler = makeFixedSessionHandler(key, state.selectedModel);
    let sawDone = false;
    try {
      await chatStream(rawText, sessionId, (event) => {
        if (event.type === "done") sawDone = true;
        handler(event);
      }, abortController.signal, sendModel);
      if (!sawDone && !abortController.signal.aborted) {
        const turnStatus = await checkTurnActive(sessionId).catch(() => ({ running: false }));
        if (turnStatus.running) {
          await reattachRunningTurn(sessionId, key, state.selectedModel);
        } else {
          patchState(key, { historyLoaded: false, thinking: false });
          void loadSessionHistory(sessionId);
        }
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        // stopSession already updated the UI.
      } else {
        patchState(key, { historyLoaded: false, thinking: false });
        void loadSessionHistory(sessionId);
      }
    } finally {
      if (abortControllersRef.current.get(key) === abortController) abortControllersRef.current.delete(key);
    }
  }, [chatStates, patchState, makeFixedSessionHandler, reattachRunningTurn, loadSessionHistory]);

  /** Stop button for a fixed session — mirrors handleStop. */
  const stopSession = useCallback((sessionId: string) => {
    cancelChatTurn(sessionId).catch(() => {});
    abortControllersRef.current.get(sessionId)?.abort();
    setChatStates((prev) => {
      const next = new Map(prev);
      const cur = next.get(sessionId);
      if (!cur) return prev;
      const msgs = cur.messages.slice();
      const lastIdx = msgs.length - 1;
      if (lastIdx >= 0 && msgs[lastIdx].role === "assistant") {
        const existing = msgs[lastIdx].content;
        msgs[lastIdx] = { ...msgs[lastIdx], content: existing ? `${existing}\n\n_[stopped by user]_` : "_[stopped by user]_", streaming: false };
      }
      next.set(sessionId, { ...cur, messages: msgs, thinking: false, queued: [] });
      return next;
    });
  }, []);

  /** Answer a HITL request on a fixed session. Non-parked answers unblock
   * the waiting tool call on the caller's original stream; parked ones
   * (409) stream the continuation back through the replay pipeline. */
  const respondForSession = useCallback(async (sessionId: string, requestId: string, answer: string | Record<string, unknown>) => {
    const key = sessionId;
    const state = chatStates.get(key) ?? emptyState();
    const handler = makeFixedSessionHandler(key, state.selectedModel);
    let sawDone = false;
    try {
      const outcome = await respondToUserRequestStream(sessionId, requestId, answer, (event) => {
        if (event.type === "done") sawDone = true;
        handler(event);
      }, {
        onParkedResume: () => {
          // The parked turn's original stream is long gone — mark the
          // trailing assistant streaming again so the continuation
          // (deltas + tool events) appends to it.
          setChatStates((prev) => {
            const next = new Map(prev);
            const cur = next.get(key) ?? emptyState();
            const msgs = cur.messages.slice();
            const lastIdx = msgs.length - 1;
            if (lastIdx >= 0 && msgs[lastIdx].role === "assistant") {
              msgs[lastIdx] = { ...msgs[lastIdx], streaming: true, partial: undefined };
            } else {
              msgs.push({ role: "assistant", content: "", trace: [], timeline: [], timestamp: new Date(), streaming: true });
            }
            next.set(key, { ...cur, messages: msgs, thinking: true });
            return next;
          });
        },
      });
      if (outcome === "parked" && !sawDone) {
        patchState(key, { historyLoaded: false, thinking: false });
        void loadSessionHistory(sessionId);
      }
    } catch {
      patchState(key, { historyLoaded: false, thinking: false });
      void loadSessionHistory(sessionId);
    }
  }, [chatStates, makeFixedSessionHandler, patchState, loadSessionHistory]);

  /** Queue-chip removal for a fixed session. */
  const removeQueuedForSession = useCallback((sessionId: string, qid: string) => {
    setChatStates((prev) => {
      const next = new Map(prev);
      const cur = prev.get(sessionId);
      if (!cur || !(cur.queued ?? []).some((q) => q.qid === qid)) return prev;
      next.set(sessionId, { ...cur, queued: (cur.queued ?? []).filter((q) => q.qid !== qid) });
      return next;
    });
    void deleteQueuedMessage(sessionId, qid);
  }, []);

  /** Grant a capped team cascade more rounds (banner button). Best-effort:
   * a 422 ("nothing to continue") just drops the banner. */
  const handleContinueTeam = useCallback(async (sessionId: string) => {
    try {
      await continueTeamCascade(sessionId);
    } catch { /* nothing to continue */ }
    patchState(sessionId, { cascadeCapped: null });
  }, [patchState]);

  const handleContinuePartial = useCallback((_visibleIdx: number) => {
    // Continue **in place** — no "continue" user bubble. The existing
    // partial assistant keeps its content and timeline; its ``partial``
    // flag is cleared and ``streaming`` set to true inside ``send`` so
    // delta/tool events append to the same bubble.
    void send({ text: `${HIDDEN_SEED_MARKER}continue`, inPlace: true });
  }, [send]);

  const handleRetryPartial = useCallback(async (visibleIdx: number) => {
    const state = chatStates.get(activeKey) ?? emptyState();
    if (state.thinking) return;
    const visible = state.messages.filter(
      (m) => (m.content ?? "").trim().length > 0 || (m.timeline ?? []).length > 0 || m.partial != null,
    );
    // Walk back from the clicked assistant to find its preceding user message.
    let userVisibleIdx = -1;
    for (let i = visibleIdx - 1; i >= 0; i--) {
      if (visible[i].role === "user") { userVisibleIdx = i; break; }
    }
    if (userVisibleIdx === -1) return;
    const targetUser = visible[userVisibleIdx];
    const targetAsst = visible[visibleIdx];
    // Drop the partial assistant from the UI so the retry's placeholder replaces it.
    const fullAsstIdx = state.messages.indexOf(targetAsst);
    if (fullAsstIdx === -1) return;
    setChatStates((prev) => {
      const next = new Map(prev);
      const cur = next.get(activeKey) ?? emptyState();
      next.set(activeKey, { ...cur, messages: cur.messages.slice(0, fullAsstIdx) });
      return next;
    });
    // Fire the retry with a hidden seed: no duplicate user bubble.
    void send(`${HIDDEN_SEED_MARKER}retry: ${targetUser.content}`);
  }, [activeKey, chatStates, send]);

  const compactingRef = useRef(false);

  const handleCompact = useCallback(async (options?: { strategy?: string; force_summarize?: boolean }) => {
    const sid = activeSession;
    if (!sid || compactingRef.current) return;
    compactingRef.current = true;
    try {
      const state = chatStates.get(activeKey) ?? emptyState();
      const model = state.selectedModel || undefined;
      const result = await compactSession(sid, { model, ...options });
      if (state.thinking) return result;
      await loadHistory(sid, setChatStates, computeSeedModel, patchState, true);
      return result;
    } finally {
      compactingRef.current = false;
    }
  }, [activeSession, activeKey, chatStates, setChatStates, computeSeedModel, patchState]);

  const handleRemoveLast = useCallback(async () => {
    const sid = activeSession;
    if (!sid) return;
    const state = chatStates.get(activeKey) ?? emptyState();
    if (state.thinking) return;
    try {
      const result = await rollbackLastMessage(sid);
      await loadHistory(sid, setChatStates, computeSeedModel, patchState, true);
      if (result.removed_user_content) {
        patchState(activeKey, { input: result.removed_user_content });
      }
    } catch {
      /* best-effort */
    }
  }, [activeSession, activeKey, chatStates, setChatStates, computeSeedModel, patchState]);

  const handleResumePaused = useCallback(async () => {
    const sid = activeSession;
    if (!sid) return;
    const state = chatStates.get(activeKey) ?? emptyState();
    if (state.thinking) return;
    try {
      const data = await resumePausedTurn(sid);
      const lastIdx = state.messages.length - 1;
      patchState(activeKey, {
        messages: state.messages.map((m, i) =>
          i === lastIdx && m.role === "assistant"
            ? { ...m, partial: undefined, streaming: true }
            : m,
        ),
        thinking: true,
      });
      const abortController = new AbortController();
      abortControllersRef.current.set(activeKey, abortController);
      const sendModel = state.selectedModel && state.selectedModel !== "auto" ? state.selectedModel : "";
      let sawDone = false;
      try {
        await chatStream(
          data.user_message || "resume",
          sid,
          (event) => {
            if (event.type === "delta") {
              applyDeltaEvent(setChatStates, activeKey, event.text);
            } else if (event.type === "thinking") {
              applyThinkingEvent(setChatStates, activeKey, event.text);
            } else if (event.type === "tool") {
              applyToolEvent(setChatStates, activeKey, { name: event.name, args: event.args, result_preview: event.result_preview });
            } else if (event.type === "done") {
              sawDone = true;
              applyDoneEvent(setChatStates, (id) => setActiveSession(id), setSessionsRevision, persistUsedModel, activeKey, sid, state.selectedModel, event);
            } else if (event.type === "limit_reached") {
              applyLimitReachedEvent(setChatStates, activeKey, event.iterations);
            } else if (event.type === "reconnecting") {
              applyReconnectingEvent(setChatStates, activeKey, {
                attempt: event.attempt,
                maxAttempts: event.maxAttempts,
                delaySeconds: event.delaySeconds,
                reason: event.reason,
              });
            } else if (event.type === "paused_for_cooldown") {
              applyPausedForCooldownEvent(setChatStates, activeKey, event.retry_after, event.estimated_seconds);
            } else if (event.type === "error") {
              applyErrorEvent(setChatStates, activeKey, event);
            } else if (event.type === "queued") {
              applyQueuedAckEvent(setChatStates, activeKey, event.qid);
            } else if (event.type === "user_enqueued") {
              applyUserEnqueuedEvent(setChatStates, activeKey, event.qid, event.text, event.origin);
            } else if (event.type === "user_injected") {
              applyUserInjectedEvent(setChatStates, activeKey, event.qid, event.text, event.origin, event.team_pass);
            } else if (event.type === "queue_removed") {
              applyQueueRemovedEvent(setChatStates, activeKey, event.qid);
            } else if (event.type === "turn_bot") {
              applyTurnBotEvent(setChatStates, activeKey, event.bot);
            } else if (event.type === "turn_started") {
              if (event.routing) applyRoutingEvent(setChatStates, activeKey, event.routing);
            }
          },
          abortController.signal,
          sendModel,
          { bypassSecretGuard: false, attachments: undefined, resumeWorkingMessagesJson: data.working_messages_json },
        );
        if (!sawDone && !abortController.signal.aborted) {
          setChatStates((prev) => { const next = new Map(prev); const cur = next.get(activeKey) ?? emptyState(); next.set(activeKey, { ...cur, historyLoaded: false, thinking: false }); return next; });
          void loadSessionHistory(sid);
        }
      } catch (err) {
        if (!(err instanceof DOMException && err.name === "AbortError")) {
          const recovered = await tryRecoverSession(sid, activeKey, sid, setChatStates, setActiveSession, loadSessionHistory);
          if (!recovered) appendConnectionErrorBanner(err, activeKey, setChatStates);
        }
      } finally {
        if (abortControllersRef.current.get(activeKey) === abortController) abortControllersRef.current.delete(activeKey);
      }
    } catch {
      /* resume-paused endpoint returned error (e.g. cooldown not elapsed) */
    }
  }, [activeSession, activeKey, chatStates, patchState, setChatStates, setActiveSession, setSessionsRevision, persistUsedModel, loadSessionHistory, computeSeedModel]);

  return {
    chatStates, setChatStates, activeKey, activeState, activeSession, setActiveSession,
    pendingSessionId, setPendingSessionId, sessionsRevision, setSessionsRevision,
    pendingNewSession,
    pendingAutoSend, send, handleStop, handleRemoveQueued, handleRollback,
    handleContinuePartial, handleRetryPartial, handleInputChange,
    handleAttachmentsChange, handleModelChange, handleSessionSelect,
    handleNewChat, loadSessionHistory, patchState, computeSeedModel,
    handleCompact, handleRemoveLast, handleResumePaused,
    sendToSession, stopSession, attachToSession, respondForSession, removeQueuedForSession,
    handleContinueTeam,
  };
}
