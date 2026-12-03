// API client for session management.
import { BASE } from "./base";

export interface SessionSummary {
  id: string;
  title: string;
  // Backend sends unix seconds as integers. Declared as number|string to keep
  // callers defensive against an older backend that emitted ISO strings.
  created_at: number | string;
  updated_at: number | string;
  message_count: number;
  project_id?: string | null;
  archived?: 0 | 1;
  origin?: string | null;
  /** Group-chat membership (JSON string from the list endpoint). */
  team?: string | null;
}

export interface SessionMessage {
  seq?: number;
  role: "user" | "assistant" | "tool";
  /** Plain text in the common case. The server may also serialize a list of
   * ContentPart-shaped dicts for user turns that carried image/audio/
   * document attachments — consumers that need attachments should read the
   * raw value (``content as unknown``) and detect ``Array.isArray``. */
  content: string;
  tool_calls?: unknown;
  tool_call_id?: string;
  created_at: string;
  feedback?: "up" | "down" | null;
  pinned?: boolean;
  /** Mention-routing attribution — set when this assistant reply came from a
   * bot other than the chat's owner; null on the owner's own replies. */
  bot?: { id: string; handle: string; name: string } | null;
  /** Originating surface of this message ("web" | "chrome-extension" |
   * "ios" | …) — absent on older backends. */
  origin?: string | null;
  /** Team-pass handle ("@handle") when this user row was a synthetic
   * group-chat pass — the raw `<!-- nx:team -->` marker is stripped
   * from content server-side. Absent on older backends. */
  team_pass?: string | null;
  /** Side-panel page pointer ({url, title}) extracted from the stripped
   * `<context>` preamble. Absent on older backends. */
  page?: { url?: string; title?: string } | null;
}

export interface PinnedMessage {
  session_id: string;
  seq: number;
  role: string;
  content: string;
  created_at: string | null;
  session_title: string;
}

export async function setMessagePin(
  sessionId: string,
  seq: number,
  pinned: boolean,
): Promise<void> {
  const res = await fetch(
    `${BASE}/sessions/${encodeURIComponent(sessionId)}/messages/${seq}/pin`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pinned }),
    },
  );
  if (!res.ok) throw new Error(`Pin error: ${res.status}`);
}

export async function listPins(limit = 50): Promise<PinnedMessage[]> {
  const res = await fetch(`${BASE}/pins?limit=${limit}`);
  if (!res.ok) throw new Error(`Pins error: ${res.status}`);
  return res.json();
}

export interface SessionDetail {
  id: string;
  title: string;
  context?: string;
  project_id?: string | null;
  /** Group-chat membership (parsed object from the detail endpoint). */
  team?: { name: string; members: string[]; mode: "lead" | "round" } | null;
  messages: SessionMessage[];
  /** Pending HITL prompts waiting on the user (same shape as the live
   * `user_request` SSE event data) — lets a freshly opened session surface
   * a question whose live event was lost to a dead SSE channel. */
  pending?: import("./chat").UserRequestPayload[];
  /** Older messages exist above this window — page with `before_seq`. */
  has_more?: boolean;
  /** `seq` of the oldest message returned; the cursor for the next page. */
  oldest_seq?: number | null;
  /** Total messages in the thread, for the "N earlier messages" affordance. */
  total_messages?: number;
}

export interface SessionSearchResult {
  session_id: string;
  title: string;
  snippet: string;
  /** The matching message's index — a `beforeSeq` cursor for getSession. */
  seq: number;
}

export interface SessionToVaultResult {
  mode: "raw" | "summary";
  path: string;
  bytes?: number;
  length?: number;
}

/**
 * Ping the backend /health endpoint. Resolves true on a fast 200, false on
 * any failure (connection refused, 5xx, timeout). Used by the reachability
 * pill in the UI.
 */
export async function pingHealth(timeoutMs = 3000): Promise<boolean> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetch(`${BASE}/health`, { signal: ctrl.signal });
    // 401/403 from the tunnel auth gate still proves the backend is alive —
    // only network errors, timeouts, and 5xx mean "down".
    return res.ok || res.status === 401 || res.status === 403;
  } catch {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

export async function getHealth(): Promise<{ ok: boolean }> {
  const res = await fetch(`${BASE}/health`);
  return res.json();
}

export interface SessionsResponse {
  sessions: SessionSummary[];
  total: number;
}

export async function getSessions(
  limit = 50,
  offset = 0,
  opts?: { archived?: boolean },
): Promise<SessionsResponse> {
  const archived = opts?.archived === true ? "&archived=true" : "";
  const res = await fetch(`${BASE}/sessions?limit=${limit}&offset=${offset}${archived}`, { cache: "no-store" });
  if (!res.ok) throw new Error(`Sessions error: ${res.status}`);
  const sessions: SessionSummary[] = await res.json();
  const total = parseInt(res.headers.get("X-Total-Count") ?? "0", 10);
  return { sessions, total };
}

/**
 * Full-text search over message content.
 *
 * Without `opts.sessionIds` you get one hit per session — "which conversation
 * mentions this". With it you get every matching message in those sessions —
 * "where in this thread did we say this". Filtering unscoped results
 * client-side is not equivalent: the server dedupes per session first, so a
 * single-session filter would yield at most one hit, and anything past `limit`
 * would be invisible.
 */
export async function searchSessions(
  q: string,
  limit = 20,
  opts?: { sessionIds?: string[] },
): Promise<SessionSearchResult[]> {
  if (!q.trim()) return [];
  const ids = opts?.sessionIds;
  if (ids && ids.length === 0) return [];
  const scope = ids ? `&sessions=${encodeURIComponent(ids.join(","))}` : "";
  const res = await fetch(
    `${BASE}/sessions/search?q=${encodeURIComponent(q)}&limit=${limit}${scope}`,
  );
  if (!res.ok) throw new Error(`Search error: ${res.status}`);
  return res.json();
}

/**
 * Fetch a bounded window of a session's transcript.
 *
 * One endless thread per bot means the full transcript is no longer a sane
 * default — a months-old thread would be megabytes on every chat open. The
 * server returns the newest `limit` messages plus `has_more` / `oldest_seq`;
 * page backwards by passing `beforeSeq: oldest_seq`.
 */
export async function getSession(
  id: string,
  opts: { limit?: number; beforeSeq?: number } = {},
): Promise<SessionDetail> {
  // include_tools=1: the timeline pairs tool-result rows with their
  // assistant message. The server omits them by default (clean
  // transcript for clients that only render conversation messages).
  const params = new URLSearchParams({ include_tools: "1" });
  if (opts.limit != null) params.set("limit", String(opts.limit));
  if (opts.beforeSeq != null) params.set("before_seq", String(opts.beforeSeq));
  const res = await fetch(
    `${BASE}/sessions/${encodeURIComponent(id)}?${params.toString()}`,
  );
  if (!res.ok) throw new Error(`Session error: ${res.status}`);
  return res.json();
}

export async function sessionToVault(
  id: string,
  mode: "raw" | "summary",
  path?: string,
): Promise<SessionToVaultResult> {
  const res = await fetch(`${BASE}/sessions/${encodeURIComponent(id)}/to-vault`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode, ...(path ? { path } : {}) }),
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error((body as { detail?: string }).detail ?? `to-vault error: ${res.status}`);
  }
  return res.json();
}

export async function patchSession(id: string, patch: { title?: string }): Promise<void> {
  const res = await fetch(`${BASE}/sessions/${encodeURIComponent(id)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(`Session patch error: ${res.status}`);
}

/** Set or clear the archived flag — archived chats vanish from active lists. */
export async function archiveSession(sessionId: string, archived: boolean): Promise<void> {
  const res = await fetch(`${BASE}/sessions/${encodeURIComponent(sessionId)}/archive`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ archived }),
  });
  if (!res.ok) throw new Error(`Archive error: ${res.status}`);
}

export interface ClearContextResult {
  /** The successor session to switch to (same thread when nothing rotated). */
  session_id: string;
  /** The archived conversation id, empty when this was a no-op. */
  archived: string;
  rotated: boolean;
  summarized: boolean;
}

/** Change the subject: archive this conversation, start a fresh thread for
 * the same bot. The bot keeps a summary memory; the old transcript stays
 * searchable. Single-thread-per-bot is preserved (the pointer rotates). */
export async function clearContext(sessionId: string): Promise<ClearContextResult> {
  const res = await fetch(`${BASE}/sessions/${encodeURIComponent(sessionId)}/clear-context`, {
    method: "POST",
  });
  if (!res.ok) {
    const detail = await res.json().catch(() => null);
    throw new Error(detail?.detail || `Clear context error: ${res.status}`);
  }
  return res.json();
}

export interface SessionUsage {
  model: string | null;
  input_tokens: number;
  output_tokens: number;
  tool_call_count: number;
  estimated_cost_usd: number | null;
  cost_status: "ok" | "unknown" | "zero";
  context_window_tokens: number;
  estimated_context_tokens: number;
  context_pct: number;
  context_zone: "green" | "yellow" | "orange" | "red" | "unknown";
}

export async function getSessionUsage(sessionId: string): Promise<SessionUsage> {
  const res = await fetch(`${BASE}/sessions/${encodeURIComponent(sessionId)}/usage`);
  if (!res.ok) throw new Error(`Usage error: ${res.status}`);
  return res.json();
}

export async function setMessageFeedback(
  sessionId: string,
  seq: number,
  value: "up" | "down" | null,
): Promise<void> {
  const res = await fetch(
    `${BASE}/sessions/${encodeURIComponent(sessionId)}/messages/${seq}/feedback`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ value }),
    },
  );
  if (!res.ok) throw new Error(`Feedback error: ${res.status}`);
}

export async function truncateSession(sessionId: string, beforeSeq: number): Promise<void> {
  const res = await fetch(`${BASE}/sessions/${encodeURIComponent(sessionId)}/truncate`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ before_seq: beforeSeq }),
  });
  if (!res.ok) throw new Error(`Truncate error: ${res.status}`);
}

export interface CompactResult {
  compacted: number;
  saved_bytes: number;
  summarized: boolean;
  summarized_messages: number;
  messages_before: number;
  messages_after: number;
  tokens_before: number;
  tokens_after: number;
  zone_after: string;
  still_overflowed: boolean;
  budget_exceeded: boolean;
}

export async function compactSession(
  sessionId: string,
  options?: { model?: string; strategy?: string; force_summarize?: boolean },
): Promise<CompactResult> {
  const res = await fetch(`${BASE}/sessions/${encodeURIComponent(sessionId)}/compact`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(options ?? {}),
  });
  if (!res.ok) throw new Error(`Compact error: ${res.status}`);
  return res.json();
}

export interface ContextStats {
  context_window_tokens: number;
  estimated_context_tokens: number;
  context_pct: number;
  context_zone: "green" | "yellow" | "orange" | "red" | "unknown";
  token_breakdown: { user: number; assistant: number; tool: number; system: number };
  message_counts: { user: number; assistant: number; tool: number; system: number };
  tool_stats: { name: string; call_count: number; estimated_tokens: number }[];
  compaction_hint: "none_needed" | "tools_only" | "summarize" | "full";
}

export async function getContextStats(sessionId: string): Promise<ContextStats> {
  const res = await fetch(`${BASE}/sessions/${encodeURIComponent(sessionId)}/context-stats`);
  if (!res.ok) throw new Error(`Context stats error: ${res.status}`);
  return res.json();
}

export async function rollbackLastMessage(sessionId: string): Promise<{ removed_count: number; remaining_messages: number; removed_user_content: string | null }> {
  const res = await fetch(`${BASE}/sessions/${encodeURIComponent(sessionId)}/messages/last`, {
    method: "DELETE",
  });
  if (!res.ok) throw new Error(`Rollback error: ${res.status}`);
  return res.json();
}

export async function deleteSession(id: string): Promise<void> {
  const res = await fetch(`${BASE}/sessions/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
  if (!res.ok) throw new Error(`Delete error: ${res.status}`);
}

export async function exportSession(id: string): Promise<{ markdown: string; filename: string }> {
  const res = await fetch(`${BASE}/sessions/${encodeURIComponent(id)}/export`);
  if (!res.ok) throw new Error(`Export error: ${res.status}`);
  const markdown = await res.text();
  const disposition = res.headers.get("Content-Disposition") ?? "";
  const match = disposition.match(/filename="([^"]+)"/);
  const filename = match ? match[1] : `session-${id.slice(0, 8)}.md`;
  return { markdown, filename };
}

export async function importSession(markdown: string): Promise<{ id: string; title: string; imported_message_count: number }> {
  const res = await fetch(`${BASE}/sessions/import`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ markdown }),
  });
  if (!res.ok) throw new Error(`Import error: ${res.status}`);
  return res.json();
}

export interface PausedTurnInfo {
  ok: boolean;
  paused: boolean;
  retry_after: string;
  remaining_seconds: number;
  error_detail?: string;
  model_id?: string;
  resume_count: number;
}

export async function getPausedTurn(sessionId: string): Promise<PausedTurnInfo> {
  const res = await fetch(`${BASE}/sessions/${encodeURIComponent(sessionId)}/paused`);
  if (!res.ok) throw new Error(`Paused turn error: ${res.status}`);
  return res.json();
}

export interface ResumedTurnData {
  ok: boolean;
  working_messages_json: string;
  user_message: string;
  model_id?: string;
}

export async function resumePausedTurn(sessionId: string): Promise<ResumedTurnData> {
  const res = await fetch(`${BASE}/sessions/${encodeURIComponent(sessionId)}/resume-paused`, {
    method: "POST",
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error((body as { detail?: string }).detail ?? `Resume error: ${res.status}`);
  }
  return res.json();
}
