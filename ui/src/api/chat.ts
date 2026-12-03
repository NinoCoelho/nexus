/**
 * @file API client for the chat flow: SSE streaming, HITL, and session events.
 *
 * Exports three groups of functionality:
 * - `chatStream` / `postChat` — sending messages to the agent.
 * - `subscribeSessionEvents` — per-session SSE channel for HITL and trace events.
 * - `respondToUserRequest` / `fetchPendingRequest` — responding to HITL approvals.
 */
import { BASE, IS_CAPACITOR } from "./base";
import type { RoutingInfo } from "../types/chat";

export type { RoutingInfo };

export interface TraceEvent {
  iter: number;
  tool?: string;
  args?: unknown;
  result?: unknown;
  status?: "pending" | "done" | "error";
}

export interface ChatResponse {
  session_id: string;
  reply: string;
  trace: TraceEvent[];
  skills_touched: string[];
}

export type StreamEvent =
  | { type: "delta"; text: string }
  | { type: "thinking"; text: string }
  | { type: "tool"; name: string; args?: unknown; result_preview?: string; result?: string; call_id?: string }
  | { type: "done"; session_id: string; reply: string; trace: TraceEvent[]; skills_touched: string[]; model?: string }
  | { type: "limit_reached"; iterations: number }
  | { type: "reconnecting"; attempt: number; maxAttempts: number; delaySeconds: number; reason: string; notice?: string; failedModel?: string; fallbackModel?: string }
  | { type: "paused_for_cooldown"; retry_after: string; estimated_seconds: number; reason: string }
  | { type: "error"; detail: string; reason?: string; retryable?: boolean; status_code?: number | null; actions?: string[]; rate_limit_reset?: string }
  | { type: "queued"; qid: string; session_id: string }
  | { type: "user_enqueued"; qid: string; text: string; session_id: string; origin?: string }
  | { type: "user_injected"; qid: string; text: string; session_id: string; origin?: string; team_pass?: string }
  | { type: "queue_removed"; qid: string; reason?: string; session_id?: string }
  | { type: "turn_started"; session_id: string; origin?: string; message?: string; team_pass?: string; routing?: RoutingInfo }
  | { type: "team_cascade_capped"; session_id: string; max: number; pending?: string }
  | { type: "turn_settled"; session_id: string }
  | { type: "turn_bot"; session_id: string; bot: { id: string; handle: string; name: string } | null }
  | { type: "subagent_start"; name: string; index: number; total: number; child_session_id: string }
  | { type: "subagent_delta"; child_session_id: string; text: string }
  | { type: "subagent_tool"; child_session_id: string; name: string; status: string; args_preview?: string; result_preview?: string; call_id?: string }
  | { type: "subagent_done"; child_session_id: string; result_preview?: string; error?: string };

/**
 * One file attached to a chat message. The UI uploads the file to the vault
 * first (via `POST /vault/upload`) and then references it here by path.
 * The backend resolves each attachment into a multipart `ContentPart` so
 * vision-capable models receive the bytes natively.
 */
export interface ChatAttachment {
  vault_path: string;
  /** Optional explicit mime type. The backend sniffs from the path when absent. */
  mime_type?: string;
}

/**
 * Send a message to the agent via `POST /chat/stream` and process the SSE response.
 *
 * The response body is consumed as a text stream; each SSE frame
 * (`event: <type>\ndata: <json>`) is parsed and dispatched to `onEvent`.
 * The Promise resolves only when the stream closes or is aborted via `signal`.
 *
 * @param message - The user's message text.
 * @param session_id - Existing session ID, or `undefined` to create a new session.
 * @param onEvent - Callback invoked for each received SSE event.
 * @param signal - `AbortSignal` to cancel the request (e.g. the Stop button).
 * @param model - Model identifier to use; omitting uses the server default.
 * @param options - Extra knobs: `attachments` for multimodal input (image,
 *   audio, document); `bypassSecretGuard` for the secret-guard escape hatch.
 * @throws {Error} If the server returns a non-2xx status.
 */
export async function chatStream(
  message: string,
  session_id: string | undefined,
  onEvent: (e: StreamEvent) => void,
  signal?: AbortSignal,
  model?: string,
  options?: {
    bypassSecretGuard?: boolean;
    attachments?: ChatAttachment[];
    inputMode?: "voice" | "text";
    projectId?: string | null;
    resumeWorkingMessagesJson?: string;
  },
): Promise<void> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (options?.bypassSecretGuard) {
    headers["X-Bypass-Secret-Guard"] = "1";
  }
  // `surface` tells the backend which client sent the turn — it rides the
  // message origin so other surfaces (and this UI) can badge cross-channel
  // messages. The web app is always "web".
  const body: Record<string, unknown> = { message, session_id, model, surface: "web" };
  if (options?.attachments && options.attachments.length > 0) {
    body.attachments = options.attachments;
  }
  if (options?.inputMode) {
    body.input_mode = options.inputMode;
  }
  if (options?.projectId) {
    body.project_id = options.projectId;
  }
  if (options?.resumeWorkingMessagesJson) {
    body.resume_working_messages_json = options.resumeWorkingMessagesJson;
  }
  const res = await fetch(`${BASE}/chat/stream`, {
    method: "POST",
    headers,
    body: JSON.stringify(body),
    signal,
  });

  if (!res.ok || !res.body) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      if (body && typeof body === "object" && "detail" in body) {
        detail = String((body as { detail: unknown }).detail);
      }
    } catch { /* ignore */ }
    throw new Error(detail);
  }

  await consumeSSEFrames(res.body, onEvent);
}

/**
 * Parse an SSE byte stream and dispatch ``StreamEvent``s to ``onEvent``.
 *
 * Shared between ``chatStream`` (POST /chat/stream) and ``resumeTurnStream``
 * (GET /chat/{sid}/turn/stream). Splits on ``\n\n`` frame boundaries, extracts
 * ``event:`` / ``data:`` lines, and maps the SSE event type to the
 * ``StreamEvent`` union.
 */
async function consumeSSEFrames(
  body: ReadableStream<Uint8Array>,
  onEvent: (e: StreamEvent) => void,
): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buf = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });

    const frames = buf.split("\n\n");
    buf = frames.pop() ?? "";

    for (const frame of frames) {
      if (!frame.trim()) continue;
      let eventName = "message";
      let dataLine = "";
      for (const line of frame.split("\n")) {
        if (line.startsWith("event:")) {
          eventName = line.slice(6).trim();
        } else if (line.startsWith("data:")) {
          dataLine = line.slice(5).trim();
        }
      }
      if (!dataLine) continue;
      try {
        const parsed = JSON.parse(dataLine) as Record<string, unknown>;
        if (eventName === "delta") {
          onEvent({ type: "delta", text: parsed.text as string });
        } else if (eventName === "thinking") {
          onEvent({ type: "thinking", text: (parsed.text as string) ?? "" });
        } else if (eventName === "tool") {
          onEvent({
            type: "tool",
            name: parsed.name as string,
            args: parsed.args,
            result_preview: parsed.result_preview as string | undefined,
            result: parsed.result as string | undefined,
            call_id: parsed.call_id as string | undefined,
          });
        } else if (eventName === "done") {
          const usage = parsed.usage as Record<string, unknown> | undefined;
          onEvent({
            type: "done",
            session_id: parsed.session_id as string,
            reply: parsed.reply as string,
            trace: (parsed.trace ?? []) as TraceEvent[],
            skills_touched: (parsed.skills_touched ?? []) as string[],
            model: (usage?.model ?? parsed.model) as string | undefined,
          });
        } else if (eventName === "limit_reached") {
          onEvent({ type: "limit_reached", iterations: (parsed.iterations as number) ?? 0 });
        } else if (eventName === "reconnecting") {
          onEvent({
            type: "reconnecting",
            attempt: (parsed.attempt as number) ?? 1,
            maxAttempts: (parsed.max_attempts as number) ?? 1,
            delaySeconds: (parsed.delay_seconds as number) ?? 0,
            reason: (parsed.reason as string) ?? "",
            notice: (parsed.notice as string) || undefined,
            failedModel: (parsed.failed_model as string) || undefined,
            fallbackModel: (parsed.fallback_model as string) || undefined,
          });
        } else if (eventName === "paused_for_cooldown") {
          onEvent({
            type: "paused_for_cooldown",
            retry_after: (parsed.retry_after as string) ?? "",
            estimated_seconds: (parsed.estimated_seconds as number) ?? 60,
            reason: (parsed.reason as string) ?? "",
          });
        } else if (eventName === "error") {
          onEvent({
            type: "error",
            detail: parsed.detail as string,
            reason: parsed.reason as string | undefined,
            retryable: parsed.retryable as boolean | undefined,
            status_code: parsed.status_code as number | null | undefined,
            actions: parsed.actions as string[] | undefined,
          });
        } else if (eventName === "queued") {
          onEvent({
            type: "queued",
            qid: (parsed.qid as string) ?? "",
            session_id: (parsed.session_id as string) ?? "",
          });
        } else if (eventName === "user_enqueued") {
          onEvent({
            type: "user_enqueued",
            qid: (parsed.qid as string) ?? "",
            text: (parsed.text as string) ?? "",
            session_id: (parsed.session_id as string) ?? "",
            origin: parsed.origin as string | undefined,
          });
        } else if (eventName === "user_injected") {
          onEvent({
            type: "user_injected",
            qid: (parsed.qid as string) ?? "",
            text: (parsed.text as string) ?? "",
            session_id: (parsed.session_id as string) ?? "",
            origin: parsed.origin as string | undefined,
            team_pass: parsed.team_pass as string | undefined,
          });
        } else if (eventName === "queue_removed") {
          onEvent({
            type: "queue_removed",
            qid: (parsed.qid as string) ?? "",
            reason: parsed.reason as string | undefined,
            session_id: parsed.session_id as string | undefined,
          });
        } else if (eventName === "turn_started") {
          onEvent({
            type: "turn_started",
            session_id: (parsed.session_id as string) ?? "",
            origin: parsed.origin as string | undefined,
            message: (parsed.message as string) ?? "",
            team_pass: parsed.team_pass as string | undefined,
            routing: parsed.routing as RoutingInfo | undefined,
          });
        } else if (eventName === "turn_settled") {
          onEvent({ type: "turn_settled", session_id: (parsed.session_id as string) ?? "" });
        } else if (eventName === "team_cascade_capped") {
          onEvent({
            type: "team_cascade_capped",
            session_id: (parsed.session_id as string) ?? "",
            max: (parsed.max as number) ?? 0,
            pending: (parsed.pending as string) ?? "",
          });
        } else if (eventName === "turn_bot") {
          onEvent({
            type: "turn_bot",
            session_id: (parsed.session_id as string) ?? "",
            bot: (parsed.bot as { id: string; handle: string; name: string } | null) ?? null,
          });
        }
      } catch { /* malformed frame — skip */ }
    }
  }
}

/**
 * Check whether a background chat turn is still running for a session.
 *
 * Called after a stream drop to decide whether to attempt a reconnect
 * (``resumeTurnStream``) or fall back to history reload.
 */
export async function checkTurnActive(
  session_id: string,
): Promise<{ running: boolean; started_at?: string }> {
  try {
    const res = await fetch(
      `${BASE}/chat/${encodeURIComponent(session_id)}/turn/active`,
    );
    if (!res.ok) return { running: false };
    return res.json();
  } catch {
    return { running: false };
  }
}

/**
 * Reconnect to a running background turn via ``GET /chat/{sid}/turn/stream``.
 *
 * The server replays all buffered events from the start of the turn, then
 * continues with live events. The caller should reset its assistant message
 * state before calling this, since replayed deltas will re-accumulate from
 * the beginning.
 */
export async function resumeTurnStream(
  session_id: string,
  onEvent: (e: StreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch(
    `${BASE}/chat/${encodeURIComponent(session_id)}/turn/stream`,
    { signal },
  );
  if (!res.ok || !res.body) {
    throw new Error(`HTTP ${res.status}`);
  }
  await consumeSSEFrames(res.body, onEvent);
}

export async function cancelChatTurn(session_id: string): Promise<void> {
  await fetch(`${BASE}/chat/${encodeURIComponent(session_id)}/cancel`, { method: "POST" });
}

/**
 * Remove a queued (not yet injected) message from the running turn.
 * 404 is tolerated — the message may have been injected in the meantime.
 */
export async function deleteQueuedMessage(session_id: string, qid: string): Promise<void> {
  try {
    await fetch(
      `${BASE}/chat/${encodeURIComponent(session_id)}/queue/${encodeURIComponent(qid)}`,
      { method: "DELETE" },
    );
  } catch {
    /* best-effort — server-side queue_removed event is the source of truth */
  }
}

/**
 * Send a message to the agent via `POST /chat` (synchronous, non-streaming mode).
 *
 * Suitable for non-UI integrations where waiting for the full response is acceptable.
 * For the interactive UI, prefer `chatStream`.
 *
 * @param message - The user's message text.
 * @param session_id - Existing session ID; omitting creates a new session.
 * @param context - Additional context prepended to the prompt server-side.
 * @returns Full response including `session_id`, `reply`, and `trace`.
 * @throws {Error} If the server returns a non-2xx status.
 */
export async function postChat(
  message: string,
  session_id?: string,
  context?: string,
): Promise<ChatResponse> {
  const res = await fetch(`${BASE}/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, session_id, context }),
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      if (body && typeof body === "object" && "detail" in body) {
        detail = String((body as { detail: unknown }).detail);
      }
    } catch {
      // body was not JSON; keep the status
    }
    throw new Error(detail);
  }
  return res.json();
}

// ── HITL (human-in-the-loop) ──────────────────────────────────────────────

export interface UserRequestPayload {
  request_id: string;
  prompt: string;
  kind: "confirm" | "choice" | "text" | "form";
  choices: string[] | null;
  default: string | null;
  timeout_seconds: number;
  fields?: import("../types/form").FieldSchema[];
  form_title?: string;
  form_description?: string;
}

/**
 * One event from the session-scoped SSE channel. Separate from the
 * existing `/chat/stream` events, which are per-turn content deltas.
 * Opened once per session on mount; carries every trace + HITL event
 * until the EventSource is closed.
 */
export type CalendarAlertPayload = {
  path: string;
  event_id: string;
  title: string;
  body?: string | null;
  start: string;
  end?: string | null;
  calendar_title?: string;
  all_day?: boolean;
};

export interface VoiceAckPayload {
  /** Which moment in the turn this announcement covers.
   * - "start" / "progress" — programmatic acks (legacy; not currently emitted)
   * - "complete" — completion summary spoken at end of turn
   * - "notify" — agent-initiated status update via the `notify_user` tool */
  kind: "start" | "progress" | "complete" | "notify";
  /** What the agent decided to say, plain text (no markdown). */
  transcript: string;
  /** Backend-rendered audio bytes, base64-encoded. Null when engine=webspeech. */
  audio_b64: string | null;
  /** MIME of the bytes when audio_b64 is present. */
  audio_mime: string;
  engine: string;
  voice: string;
  language: string;
  speed: number;
}

export type CalendarAlarmPayload = {
  type: "calendar_alarm";
  event_id: string;
  title: string;
  body?: string | null;
  start: string;
  calendar_title?: string;
  path: string;
  countdown_seconds: number;
  is_overdue: boolean;
  occurrence_start: string;
};

/** One browser_event from the managed-Chrome computer-use subsystem. */
export type BrowserEventPayload = {
  /** Context key: "main" | "project:<id>". */
  key: string;
  action: string;
  url?: string | null;
  title?: string | null;
  screenshot?: string;
  x?: number;
  y?: number;
  error?: string;
};

export type SessionEvent =
  | { kind: "iter"; data: { n: number } }
  | { kind: "delta"; data: { text: string } }
  | { kind: "tool_call"; data: { name: string; args: unknown } }
  | { kind: "tool_result"; data: { name: string; preview?: string; result_preview?: string; result?: string } }
  | { kind: "reply"; data: { text: string } }
  | { kind: "terminal_output"; data: { stdout: string; stderr: string; call_id: string } }
  | { kind: "user_request"; data: UserRequestPayload }
  | { kind: "user_request_auto"; data: { prompt: string; answer: string; reason: string } }
  | { kind: "user_request_cancelled"; data: { request_id: string; reason: string } }
  | { kind: "calendar_alert"; data: CalendarAlertPayload }
  | { kind: "calendar_alarm"; data: CalendarAlarmPayload }
  | { kind: "voice_ack"; data: VoiceAckPayload }
  | { kind: "subagent_start"; data: { name: string; index: number; total: number; child_session_id: string } }
  | { kind: "subagent_delta"; data: { child_session_id: string; text: string } }
  | { kind: "subagent_tool"; data: { child_session_id: string; name: string; status: string; args_preview?: string; result_preview?: string; call_id?: string } }
  | { kind: "subagent_done"; data: { child_session_id: string; result_preview?: string; error?: string } }
  | { kind: "job_started"; data: { id: string; type: string; label: string; session_id?: string; started_at?: number; extra?: Record<string, unknown> } }
  | { kind: "job_done"; data: { job_id: string; type: string } }
  | { kind: "turn_started"; data: { session_id?: string; origin?: string; message?: string; routing?: RoutingInfo } }
  | { kind: "team_cascade_capped"; data: { session_id?: string; max?: number; pending?: string } }
  | { kind: "turn_settled"; data: { session_id?: string } }
  | { kind: "settings_changed"; data: { yolo_mode?: boolean; auto_accept_members?: boolean; ui_mode?: string } }
  | { kind: "browser_event"; data: BrowserEventPayload }
  | { kind: "op_done"; data: { status: "done" | "failed"; error?: string | null } }
  | { kind: "delegate_done"; data: { session_id?: string; job_id: string; agent: string; status: string; exit_code?: number | null; duration_s?: number; error?: string | null; log_ref?: string; task?: string } };

/** Returned from subscribeSessionEvents; close() ends the subscription. */
export interface SessionSubscription {
  close: () => void;
}

/**
 * Subscribe to a session's HITL/event stream.
 *
 * Uses EventSource on the web; falls back to polling /pending on
 * Capacitor (iOS WebView's EventSource over capacitor:// is unreliable)
 * or environments without EventSource. Polling only surfaces
 * `user_request` and `user_request_cancelled` — sufficient for HITL,
 * which is the only consumer at the moment.
 */
export function subscribeSessionEvents(
  session_id: string,
  onEvent: (event: SessionEvent) => void,
): SessionSubscription {
  if (IS_CAPACITOR || typeof EventSource === "undefined") {
    return pollSessionEvents(session_id, onEvent);
  }
  const url = `${BASE}/chat/${encodeURIComponent(session_id)}/events`;
  const es = new EventSource(url);

  const kinds: SessionEvent["kind"][] = [
    "iter",
    "delta",
    "tool_call",
    "tool_result",
    "reply",
    "terminal_output",
    "user_request",
    "user_request_auto",
    "user_request_cancelled",
    "voice_ack",
    "op_done",
    "turn_started",
    "team_cascade_capped",
    "turn_settled",
    "subagent_start",
    "subagent_delta",
    "subagent_tool",
    "subagent_done",
    "delegate_done",
  ];
  for (const kind of kinds) {
    es.addEventListener(kind, (evt) => {
      try {
        const data = JSON.parse((evt as MessageEvent).data);
        onEvent({ kind, data } as SessionEvent);
      } catch {
        // Malformed server event — skip rather than crashing the UI.
      }
    });
  }

  return { close: () => es.close() };
}

function pollSessionEvents(
  session_id: string,
  onEvent: (event: SessionEvent) => void,
): SessionSubscription {
  let cancelled = false;
  let lastRequestId: string | null = null;
  const tick = async () => {
    if (cancelled) return;
    try {
      const req = await fetchPendingRequest(session_id);
      if (cancelled) return;
      if (req && req.request_id !== lastRequestId) {
        lastRequestId = req.request_id;
        onEvent({ kind: "user_request", data: req });
      } else if (!req && lastRequestId) {
        const prev = lastRequestId;
        lastRequestId = null;
        onEvent({
          kind: "user_request_cancelled",
          data: { request_id: prev, reason: "resolved" },
        });
      }
    } catch {
      // Network blip — try again next tick.
    }
  };
  void tick();
  const id = setInterval(tick, 2000);
  return {
    close: () => {
      cancelled = true;
      clearInterval(id);
    },
  };
}

/**
 * Poll `GET /chat/{session_id}/pending` to check for a waiting HITL approval.
 *
 * Used by the polling mechanism in environments without EventSource support (Capacitor/iOS).
 *
 * @param session_id - Session ID to query.
 * @returns The pending request payload, or `null` if there is none.
 */
export async function fetchPendingRequest(
  session_id: string,
): Promise<UserRequestPayload | null> {
  const res = await fetch(
    `${BASE}/chat/${encodeURIComponent(session_id)}/pending`,
  );
  if (!res.ok) return null;
  const body = (await res.json()) as { pending: UserRequestPayload | null };
  return body.pending ?? null;
}

/**
 * Submit the user's answer to a HITL request via `POST /chat/{session_id}/respond`.
 *
 * Objects (form responses of `kind: "form"`) are JSON-encoded before sending,
 * as expected by the backend. A 404 status is silently ignored — it means the
 * request expired or was cancelled before the answer arrived.
 *
 * @param session_id - Session ID where the request originated.
 * @param request_id - Unique HITL request ID from `UserRequestPayload.request_id`.
 * @param answer - User's answer: a string for simple kinds, an object for `kind: "form"`.
 * @throws {Error} If the server returns an error status other than 404.
 */
// ── Global HITL notifications ───────────────────────────────────────────
//
// /notifications/events fans out user_request* events from any session
// so the UI can pop a single approval dialog regardless of the active
// view. /notifications/pending is the reload-recovery snapshot.

/** Pending HITL request augmented with the originating session id. */
export type PendingNotification = UserRequestPayload & { session_id: string };

/**
 * Subscribe to the cross-session HITL notifications channel.
 *
 * Only ``user_request`` / ``user_request_auto`` /
 * ``user_request_cancelled`` events flow on this channel — non-HITL
 * activity (delta, tool_call, …) stays scoped to per-session
 * ``/chat/{sid}/events``. Capacitor environments fall back to polling
 * ``/notifications/pending`` every 2s.
 *
 * All callers share a single EventSource (refcounted) so multiple hooks
 * mounting in parallel don't burn through the browser's per-host
 * connection budget.
 */
type GlobalNotifListener = (sessionId: string, event: SessionEvent) => void;
const globalNotifListeners = new Set<GlobalNotifListener>();
let globalNotifSource: EventSource | null = null;

function openGlobalNotifSource(): void {
  if (globalNotifSource) return;
  const es = new EventSource(`${BASE}/notifications/events`);
  const kinds: SessionEvent["kind"][] = [
    "user_request",
    "user_request_auto",
    "user_request_cancelled",
    "calendar_alert",
    "calendar_alarm",
    "voice_ack",
    "settings_changed",
    "job_started",
    "job_done",
    "browser_event",
  ];
  for (const kind of kinds) {
    es.addEventListener(kind, (evt) => {
      let session_id: string;
      let rest: Record<string, unknown>;
      try {
        const raw = JSON.parse((evt as MessageEvent).data) as Record<
          string,
          unknown
        > & { session_id: string };
        ({ session_id, ...rest } = raw);
      } catch {
        return;
      }
      const event = { kind, data: rest } as SessionEvent;
      for (const fn of globalNotifListeners) {
        try { fn(session_id, event); } catch { /* shield other listeners */ }
      }
    });
  }
  globalNotifSource = es;
}

export function subscribeGlobalNotifications(
  onEvent: GlobalNotifListener,
): SessionSubscription {
  if (IS_CAPACITOR || typeof EventSource === "undefined") {
    return pollGlobalNotifications(onEvent);
  }
  globalNotifListeners.add(onEvent);
  openGlobalNotifSource();
  return {
    close: () => {
      globalNotifListeners.delete(onEvent);
      if (globalNotifListeners.size === 0) {
        globalNotifSource?.close();
        globalNotifSource = null;
      }
    },
  };
}

function pollGlobalNotifications(
  onEvent: (sessionId: string, event: SessionEvent) => void,
): SessionSubscription {
  let cancelled = false;
  let lastSeen = new Set<string>();
  const tick = async () => {
    if (cancelled) return;
    try {
      const items = await fetchPendingNotifications();
      if (cancelled) return;
      const seen = new Set<string>();
      for (const it of items) {
        seen.add(it.request_id);
        if (!lastSeen.has(it.request_id)) {
          const { session_id, ...rest } = it;
          onEvent(session_id, {
            kind: "user_request",
            data: rest as UserRequestPayload,
          });
        }
      }
      for (const prev of lastSeen) {
        if (!seen.has(prev)) {
          // Original session is unknown post-resolution — scope-mismatch
          // is acceptable since the dialog only needs request_id to clear.
          onEvent("", {
            kind: "user_request_cancelled",
            data: { request_id: prev, reason: "resolved" },
          });
        }
      }
      lastSeen = seen;
    } catch {
      // Network blip — try again.
    }
  };
  void tick();
  const id = setInterval(tick, 2000);
  return {
    close: () => {
      cancelled = true;
      clearInterval(id);
    },
  };
}

/**
 * Snapshot every pending HITL request across all sessions.
 *
 * Used at app mount to recover any popup that fired while no global
 * subscriber was connected (cold tab / hard reload).
 */
export async function fetchPendingNotifications(): Promise<PendingNotification[]> {
  const res = await fetch(`${BASE}/notifications/pending`);
  if (!res.ok) return [];
  const body = (await res.json()) as { pending: PendingNotification[] };
  return body.pending ?? [];
}

export async function respondToUserRequest(
  session_id: string,
  request_id: string,
  answer: string | Record<string, unknown>,
): Promise<void> {
  // For form kind, answer is a dict; the backend's /respond expects a string
  // so we JSON-encode it. For all other kinds, answer is already a string.
  const encoded = typeof answer === "string" ? answer : JSON.stringify(answer);
  const body = JSON.stringify({ request_id, answer: encoded });
  const res = await fetch(
    `${BASE}/chat/${encodeURIComponent(session_id)}/respond`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body,
    },
  );
  if (res.ok || res.status === 404) {
    // 404 is expected on a stale request (timed out, session reset) —
    // the UI treats it as a no-op and the dialog is already closed.
    return;
  }
  if (res.status === 409) {
    // Request has parked: /respond is the wrong endpoint. The agent's turn
    // ended waiting for the answer; resume via /hitl/{rid}/answer, which
    // streams the agent's continuation back as SSE. The chat view's own
    // /chat/{sid}/events subscription picks up the resumed turn — so here
    // we just need to confirm the POST was accepted, then drop the body.
    const resume = await fetch(
      `${BASE}/chat/${encodeURIComponent(session_id)}/hitl/${encodeURIComponent(request_id)}/answer`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body,
      },
    );
    if (!resume.ok && resume.status !== 404) {
      throw new Error(`Respond (parked resume) error: ${resume.status}`);
    }
    // Drain the SSE body so the connection closes cleanly without surfacing
    // it to the caller — the chat view's own subscription is the consumer.
    if (resume.body) {
      void resume.body.cancel().catch(() => {});
    }
    return;
  }
  throw new Error(`Respond error: ${res.status}`);
}

/**
 * Variant of `respondToUserRequest` for callers that own the chat state and
 * want to *stream* the parked continuation into their own message pipeline
 * (the coordinator bubble). Behavior:
 *
 * - non-parked: POST /respond only. The turn continues on the caller's
 *   original /chat/stream fetch — returns "answered".
 * - parked (409): fires `onParkedResume`, then POST /hitl/{rid}/answer and
 *   consumes its SSE replay through `onEvent` — returns "parked".
 * - 404 (stale): returns "stale" without throwing.
 */
export async function respondToUserRequestStream(
  session_id: string,
  request_id: string,
  answer: string | Record<string, unknown>,
  onEvent?: (e: StreamEvent) => void,
  options?: { onParkedResume?: () => void; signal?: AbortSignal },
): Promise<"answered" | "parked" | "stale"> {
  const encoded = typeof answer === "string" ? answer : JSON.stringify(answer);
  const body = JSON.stringify({ request_id, answer: encoded });
  const res = await fetch(
    `${BASE}/chat/${encodeURIComponent(session_id)}/respond`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body,
      signal: options?.signal,
    },
  );
  if (res.status === 404) return "stale";
  if (res.ok) return "answered";
  if (res.status !== 409) throw new Error(`Respond error: ${res.status}`);

  options?.onParkedResume?.();
  const resume = await fetch(
    `${BASE}/chat/${encodeURIComponent(session_id)}/hitl/${encodeURIComponent(request_id)}/answer`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body,
      signal: options?.signal,
    },
  );
  if (resume.status === 404) return "stale";
  if (!resume.ok || !resume.body) throw new Error(`Respond (parked resume) error: ${resume.status}`);
  if (onEvent) await consumeSSEFrames(resume.body, onEvent);
  else if (resume.body) void resume.body.cancel().catch(() => {});
  return "parked";
}

export async function killTerminalProc(
  session_id: string,
  call_id: string,
): Promise<{ ok: boolean; error?: string }> {
  const res = await fetch(
    `${BASE}/chat/${encodeURIComponent(session_id)}/terminal/${encodeURIComponent(call_id)}/kill`,
    { method: "POST" },
  );
  return res.json();
}
