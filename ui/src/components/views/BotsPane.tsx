/**
 * BotsPane — the "Bots" main-area surface.
 *
 * **One thread per bot.** A bot *is* a conversation, so this workspace is
 * about the bot (who it is, what it's doing, its browser), not about choosing
 * between its chats. There is no chat list, no "+ New chat" and no
 * "archive all but the latest" — a bot has exactly one endless thread, whose
 * context is managed automatically (summarized, archived, and searchable via
 * `history_recall`).
 *
 * What replaced the list: a single Thread card (last activity + a direct
 * "Open thread"), and a search box that looks *inside* the thread and jumps to
 * what it finds. Archived threads stay reachable but collapsed — they only
 * exist because the single-thread migration archived pre-existing siblings,
 * and because deleting a thread is user-reachable.
 *
 * Without a bot selected: the bot card grid, each card showing live state.
 * The coordinator ("main") renders a read-only info panel — its name and
 * persona are config, edited in Settings → Features → Coordinator.
 *
 * Selection is lifted to App (the sidebar BotsListPanel shares it).
 */

import { useEffect, useMemo, useState } from "react";
import { ArrowLeft, MessageSquare, Search } from "lucide-react";
import {
  archiveSession,
  deleteSession,
  getBotActivity,
  getBots,
  getConfig,
  getProject,
  getSessions,
  searchSessions,
  setBotThread,
  type Bot,
  type BotActivity,
  type Project,
  type SessionSearchResult,
  type SessionSummary,
} from "../../api";
import ProjectEditModal from "../Sidebar/ProjectEditModal";
import DeleteBotModal from "../Sidebar/DeleteBotModal";
import BotBrowserPanel from "../BotBrowserPanel";
import { botActivityLabel, type BotActivityState } from "../../hooks/useBotActivity";
import type { BotTab } from "../../routes";
import { useToast } from "../../toast/ToastProvider";
import "./BotsPane.css";
import "./views.css";

const SESSIONS_BATCH = 200;
const ARCHIVED_BATCH = 100;

interface Props {
  activeSessionId: string | null;
  /** Selected bot id ("main" = coordinator) — controlled by App. */
  selectedId: string | null;
  onSelectId: (id: string | null) => void;
  /** Opens a chat; callers pass the owning bot so App routes correctly. */
  onSessionSelect: (id: string, projectId?: string | null) => void;
  /** Opens the bot's thread when it has none yet (null = main/unprojected). */
  onNewChatInBot: (botId: string | null) => void;
  /** Opens a hidden internal run session read-only in the chat view. */
  onOpenActivitySession: (sessionId: string) => void;
  onOpenInVault: (path: string) => void;
  /** Live per-bot state (thinking/browsing/working) from useBotActivity. */
  activity?: Map<string, BotActivityState>;
  /** Active workspace tab — controlled by App so it is addressable as
   * `#/bots/<id>/<tab>` and the header's browser chip can link straight here. */
  tab: BotTab;
  onTabChange: (tab: BotTab) => void;
  /** Bumped when sessions/bots change so the pane refreshes. */
  refreshKey: number;
  /** Bump after mutations so the rest of the app refreshes too. */
  onRefresh: () => void;
}

function formatDate(raw: string | number): string {
  const d = typeof raw === "number" ? new Date(raw * 1000) : new Date(raw);
  if (isNaN(d.getTime())) return "";
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function updatedSec(s: SessionSummary): number {
  return typeof s.updated_at === "number" ? s.updated_at : Date.parse(s.updated_at) / 1000;
}

/**
 * An FTS snippet, with the server's `**match**` markers bolded.
 *
 * Built as React nodes rather than `dangerouslySetInnerHTML`. The snippet is
 * raw message content, so injecting it as HTML would execute anything a
 * message happened to contain — including text a web page or a tool result
 * put there, which is untrusted by definition.
 */
function Snippet({ text }: { text: string }) {
  return (
    <>
      {text.split(/\*\*(.*?)\*\*/g).map((part, i) =>
        // Odd indices are the capture groups, i.e. the matched terms.
        i % 2 === 1 ? <strong key={i}>{part}</strong> : part,
      )}
    </>
  );
}

/** Live-state chip — the workspace echo of the sidebar's pulsing dots. */
function ActivityChip({ state }: { state: BotActivityState }) {
  return (
    <span className={`bots-activity-chip bots-activity-chip--${state.kind}`}>
      <span className="bots-activity-chip-dot" />
      {botActivityLabel(state.kind)}
    </span>
  );
}

export default function BotsPane({
  activeSessionId,
  selectedId,
  onSelectId,
  onSessionSelect,
  onNewChatInBot,
  onOpenActivitySession,
  onOpenInVault,
  activity,
  tab,
  onTabChange,
  refreshKey,
  onRefresh,
}: Props) {
  const toast = useToast();
  const [bots, setBots] = useState<Bot[]>([]);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [archived, setArchived] = useState<SessionSummary[]>([]);
  const [selectedFull, setSelectedFull] = useState<Project | null>(null);
  const [coordinatorPersona, setCoordinatorPersona] = useState<{ name: string; persona: string } | null>(null);
  const [editId, setEditId] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [messageHits, setMessageHits] = useState<SessionSearchResult[]>([]);
  const [botRuns, setBotRuns] = useState<BotActivity[] | null>(null);
  const [archiveBusy, setArchiveBusy] = useState<Set<string>>(new Set());
  const [deleteTarget, setDeleteTarget] = useState<Bot | null>(null);

  useEffect(() => {
    getBots().then(setBots).catch(() => {});
  }, [refreshKey]);

  useEffect(() => {
    getSessions(SESSIONS_BATCH, 0)
      .then(({ sessions: s }) => setSessions(s))
      .catch(() => {});
    getSessions(ARCHIVED_BATCH, 0, { archived: true })
      .then(({ sessions: s }) => setArchived(s))
      .catch(() => {});
  }, [refreshKey]);

  const isMain = selectedId === "main";
  const selected = bots.find((b) => b.id === selectedId) ?? null;

  // No tab reset here any more: the tab lives in the URL, so App already set
  // it for this selection. Resetting would fight a deep link — arriving on
  // `#/bots/<id>/browser` would flip straight back to Thread.
  useEffect(() => {
    setSelectedFull(null);
    setQuery("");
    setMessageHits([]);
    setBotRuns(null);
    if (!selectedId) return;
    if (selectedId === "main") {
      getConfig()
        .then((cfg) => setCoordinatorPersona({
          name: cfg.coordinator?.name || "Main",
          persona: cfg.coordinator?.persona || "",
        }))
        .catch(() => setCoordinatorPersona(null));
      return;
    }
    let cancelled = false;
    getProject(selectedId)
      .then((p) => { if (!cancelled) setSelectedFull(p); })
      .catch(() => { if (!cancelled) setSelectedFull(null); });
    return () => { cancelled = true; };
  }, [selectedId]);

  useEffect(() => {
    if (!selectedId || selectedId === "main") { setBotRuns(null); return; }
    let cancelled = false;
    getBotActivity(selectedId)
      .then((rows) => { if (!cancelled) setBotRuns(rows); })
      .catch(() => { if (!cancelled) setBotRuns(null); });
    return () => { cancelled = true; };
  }, [selectedId, refreshKey]);

  /**
   * The bot's one thread.
   *
   * Its *identity* is authoritative — `GET /bots` carries `session_id`
   * (`projects.main_session_id`), so there is no guessing. The session list
   * is only consulted to decorate it with a last-active date, and for the
   * coordinator, whose thread is a config value and whose unprojected chats
   * are still plural. Team sessions share the lead bot's `project_id` but are
   * their own conversation, so they never stand in for the thread.
   */
  const threadId = useMemo<string | null>(() => {
    if (!selectedId) return null;
    const pinned = selected?.session_id;
    if (pinned) return pinned;
    if (!isMain) return null;
    // The coordinator with no configured master session: fall back to its
    // most recent unprojected chat.
    const own = sessions.filter((s) => !s.project_id && !s.team);
    if (own.length === 0) return null;
    return own.slice().sort((a, b) => updatedSec(b) - updatedSec(a))[0].id;
  }, [sessions, selectedId, selected?.session_id, isMain]);

  /** The thread's row, when the session list happens to carry it. */
  const threadRow = useMemo(
    () => (threadId ? sessions.find((s) => s.id === threadId) ?? null : null),
    [sessions, threadId],
  );

  const botArchived = useMemo(() => {
    if (!selectedId) return [];
    return isMain
      ? archived.filter((s) => !s.project_id)
      : archived.filter((s) => s.project_id === selectedId);
  }, [archived, selectedId, isMain]);

  /**
   * Search inside this bot's thread (and its archived ones) by message
   * content — FTS, the same index `history_recall` uses. With one thread per
   * bot, filtering a list of chats by title is meaningless; finding the
   * message you remember is the thing you actually want.
   */
  const searchScope = useMemo(() => {
    const ids = threadId ? [threadId] : [];
    return [...ids, ...botArchived.map((s) => s.id)];
  }, [threadId, botArchived]);

  useEffect(() => {
    if (!query.trim() || searchScope.length === 0) { setMessageHits([]); return; }
    const timer = setTimeout(() => {
      searchSessions(query, 40, { sessionIds: searchScope })
        .then(setMessageHits)
        .catch(() => setMessageHits([]));
    }, 300);
    return () => clearTimeout(timer);
  }, [query, searchScope]);

  const markBusy = (id: string, busy: boolean) => {
    setArchiveBusy((prev) => {
      const next = new Set(prev);
      if (busy) next.add(id);
      else next.delete(id);
      return next;
    });
  };

  /**
   * Switch the bot back to an archived thread.
   *
   * Not `archiveSession(id, false)` — un-archiving alone leaves
   * `main_session_id` pointing at the current thread, so the restored one
   * would come back invisible. `setBotThread` does the swap: the outgoing
   * thread is archived (never deleted), so this is reversible.
   *
   * The coordinator is excluded: its thread is a config value, not a column,
   * and it keeps plural unprojected chats — un-archiving is the right verb
   * there.
   */
  const handleRestore = async (s: SessionSummary) => {
    markBusy(s.id, true);
    try {
      if (isMain || !selectedId) {
        await archiveSession(s.id, false);
        toast.success("Chat restored", { detail: s.title || "Untitled" });
      } else {
        await setBotThread(selectedId, s.id);
        toast.success("Switched to this thread", {
          detail: `${s.title || "Untitled"} — the previous thread was archived, not deleted.`,
        });
      }
      onRefresh();
    } catch (e) {
      toast.error("Couldn't restore the thread", { detail: (e as Error).message });
    } finally {
      markBusy(s.id, false);
    }
  };

  const handleDeleteArchived = async (s: SessionSummary) => {
    markBusy(s.id, true);
    try {
      await deleteSession(s.id);
      toast.success("Thread deleted", { detail: s.title || "Untitled" });
      onRefresh();
    } catch {
      toast.error("Couldn't delete the thread");
    } finally {
      markBusy(s.id, false);
    }
  };

  const reloadBots = () => {
    getBots().then(setBots).catch(() => {});
  };

  const editModal = (
    <ProjectEditModal
      open={editId !== null}
      projectId={editId}
      onClose={() => setEditId(null)}
      onSaved={() => { reloadBots(); onRefresh(); }}
    />
  );

  /** Open the bot's thread, creating it on first use. */
  const openThread = () => {
    const projectId = isMain ? null : selectedId;
    if (threadId) onSessionSelect(threadId, projectId);
    else onNewChatInBot(projectId);
  };

  // No selection: the card grid.
  if (!selectedId) {
    return (
      <div className="view-pane-col">
        <div className="view-head">
          <h2 className="view-title">Bots</h2>
          <p className="view-sub">
            Each bot is one ongoing conversation with its own persona, instructions and browser —
            @mention them from any chat
          </p>
        </div>
        <div className="view-body">
          {bots.length === 0 ? (
            <div className="view-empty">
              <p>No bots yet</p>
              <p className="view-empty-hint">Create one from the sidebar — Bots → New bot</p>
            </div>
          ) : (
            <div className="view-grid">
              {bots.map((b) => {
                const busy = activity?.get(b.id);
                return (
                  <button
                    key={b.id}
                    className={`view-card${busy ? " view-card--busy" : ""}`}
                    onClick={() => onSelectId(b.id)}
                  >
                    <span className="view-card-dot" style={{ background: b.color || "var(--accent)" }} />
                    <span className="view-card-title">{b.name}</span>
                    <span className="bots-card-desc">@{b.handle || b.id}{b.description ? ` — ${b.description}` : ""}</span>
                    <span className="view-card-meta">
                      {busy ? <ActivityChip state={busy} /> : "Idle"}
                    </span>
                  </button>
                );
              })}
            </div>
          )}
        </div>
        {editModal}
      </div>
    );
  }

  const handleLabel = selected?.handle || (isMain ? "main" : selectedId);
  const displayName = isMain ? coordinatorPersona?.name ?? selected?.name ?? "Main" : selected?.name ?? selectedFull?.name ?? selectedId;
  const persona = isMain ? coordinatorPersona?.persona ?? selected?.persona ?? "" : selected?.persona ?? selectedFull?.persona ?? "";
  const busy = activity?.get(selectedId);

  /**
   * Archived threads. Collapsed by default and phrased as leftovers, because
   * with one thread per bot these are either pre-migration siblings or the
   * result of a deletion — not a place you go to pick a conversation.
   */
  const archivedSection = botArchived.length > 0 && (
    <details className="bots-archived">
      <summary>Archived threads ({botArchived.length})</summary>
      <div className="bots-archived-note">
        {isMain
          ? "Chats you archived. Restoring brings one back to the list."
          : "Left over from before this bot became a single thread, or from an earlier switch. Restoring makes it the bot's thread again and archives the current one — nothing is deleted."}
      </div>
      <div className="bots-archived-rows">
        {botArchived.map((s) => (
          <div key={s.id} className="bots-archived-row">
            <span className="bots-session-main">
              <span className="bots-session-title">{s.title || "Untitled"}</span>
              <span className="bots-session-date">{formatDate(s.updated_at)}</span>
            </span>
            <span className="bots-session-actions">
              <button
                className="bots-session-action"
                disabled={archiveBusy.has(s.id)}
                title={isMain ? "Bring this chat back" : "Make this the bot's thread again"}
                onClick={() => void handleRestore(s)}
              >
                {isMain ? "Restore" : "Make current"}
              </button>
              <button
                className="bots-session-action bots-session-action--danger"
                disabled={archiveBusy.has(s.id)}
                onClick={() => void handleDeleteArchived(s)}
              >
                Delete
              </button>
            </span>
          </div>
        ))}
      </div>
    </details>
  );

  /** The one thread, plus search into it. Shared by both branches. */
  const threadSection = (
    <>
      <div className="bots-thread-card">
        <div className="bots-thread-main">
          <span className="bots-thread-label">
            <MessageSquare size={13} /> Thread
          </span>
          <span className="bots-thread-meta">
            {threadRow
              ? `Last active ${formatDate(threadRow.updated_at)} · ${threadRow.message_count} ${threadRow.message_count === 1 ? "message" : "messages"}`
              : threadId
                ? "Ongoing"
                : "Not started yet — opening it begins the conversation"}
          </span>
        </div>
        <button
          className={`bots-open-thread-btn${threadId && threadId === activeSessionId ? " bots-open-thread-btn--current" : ""}`}
          onClick={openThread}
        >
          {threadId ? "Open thread" : "Start thread"}
        </button>
      </div>

      {(threadId || botArchived.length > 0) && (
        <>
          <div className="bots-workspace-search">
            <Search size={13} />
            <input
              type="search"
              placeholder="Search inside this bot's history…"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>
          {query.trim() && (
            <div className="bots-session-list">
              {messageHits.length === 0 ? (
                <div className="bots-workspace-empty">No messages match</div>
              ) : (
                messageHits.map((r) => (
                  <button
                    key={`${r.session_id}-${r.seq}`}
                    className="bots-session-row"
                    title={
                      r.session_id === threadId
                        ? "Open the thread"
                        : `Open the archived thread "${r.title}"`
                    }
                    onClick={() => onSessionSelect(r.session_id, isMain ? null : selectedId)}
                  >
                    <span className="bots-session-hit">
                      <MessageSquare size={11} />
                      <span className="bots-activity-sub">
                        <Snippet text={r.snippet} />
                      </span>
                    </span>
                  </button>
                ))
              )}
            </div>
          )}
        </>
      )}
    </>
  );

  // The coordinator "main" bot: read-only info + its thread.
  if (isMain) {
    return (
      <div className="view-pane-col">
        <div className="view-toolbar">
          <button className="view-back-btn" onClick={() => onSelectId(null)}>
            <ArrowLeft size={13} /> All bots
          </button>
        </div>
        <div className="bots-workspace">
          <div className="bots-workspace-header">
            <span className="view-card-dot" style={{ background: "var(--accent)" }} />
            <div className="bots-workspace-title">
              <strong>{displayName}</strong>
              <span className="bots-card-desc">Your main chat — unprojected conversations and the coordinator</span>
            </div>
            {busy && <ActivityChip state={busy} />}
            <span className="bots-handle-chip">@{handleLabel}</span>
          </div>
          {threadSection}
          {persona && (
            <details className="bots-persona" open>
              <summary>Persona</summary>
              <pre>{persona}</pre>
            </details>
          )}
          {coordinatorPersona && (
            <div className="bots-persona-note">The coordinator&apos;s name and persona are edited in Settings → Features → Coordinator.</div>
          )}
          {archivedSection}
        </div>
        {editModal}
      </div>
    );
  }

  // A project-backed bot: the editable workspace.
  return (
    <div className="view-pane-col">
      <div className="view-toolbar">
        <button className="view-back-btn" onClick={() => onSelectId(null)}>
          <ArrowLeft size={13} /> All bots
        </button>
      </div>
      <div className="bots-workspace">
        <div className="bots-workspace-header">
          <span className="view-card-dot" style={{ background: selected?.color || "var(--accent)" }} />
          <div className="bots-workspace-title">
            <strong>{displayName}</strong>
            {(selected?.description || selectedFull?.description) && (
              <span className="bots-card-desc">{selected?.description ?? selectedFull?.description}</span>
            )}
          </div>
          {busy && <ActivityChip state={busy} />}
          <span className="bots-handle-chip">@{handleLabel}</span>
          <button className="bots-icon-btn" title="Edit bot" onClick={() => setEditId(selectedId)}>
            <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
              <path d="M11.5 2.5l2 2-7.5 7.5-2.5.5.5-2.5z" />
              <path d="M10 4l2 2" />
            </svg>
          </button>
        </div>

        <div className="bots-workspace-meta">
          {selectedFull?.vault_path && (
            <button
              className="bots-meta-chip"
              title={`Open ${selectedFull.vault_path} in the Vault`}
              onClick={() => onOpenInVault(selectedFull.vault_path)}
            >
              Vault folder
            </button>
          )}
        </div>

        {persona && (
          <details className="bots-persona">
            <summary>Persona — how this bot behaves</summary>
            <pre>{persona}</pre>
          </details>
        )}
        {selectedFull?.instructions && (
          <details className="bots-instructions">
            <summary>Instructions</summary>
            <pre>{selectedFull.instructions}</pre>
          </details>
        )}

        <div className="bots-tabs">
          <button
            className={`bots-tab${tab === "thread" ? " bots-tab--active" : ""}`}
            onClick={() => onTabChange("thread")}
            title="This bot's conversation"
          >
            Thread
          </button>
          <button
            className={`bots-tab${tab === "activity" ? " bots-tab--active" : ""}`}
            onClick={() => onTabChange("activity")}
            title="Workflow and scheduled runs this bot owns"
          >
            Activity
          </button>
          <button
            className={`bots-tab${tab === "browser" ? " bots-tab--active" : ""}`}
            onClick={() => onTabChange("browser")}
            title="This bot's own Chrome, with its own logins"
          >
            Browser
          </button>
        </div>

        {tab === "thread" ? (
          <>
            {threadSection}
            {archivedSection}
          </>
        ) : tab === "activity" ? (
          <div className="bots-session-list">
            {botRuns == null && <div className="bots-workspace-empty">Loading activity…</div>}
            {botRuns != null && botRuns.length === 0 && (
              <div className="bots-workspace-empty">
                No internal runs
                <div className="bots-hint">
                  Workflow and scheduled runs for this bot appear here.
                </div>
              </div>
            )}
            {botRuns?.map((a) => (
              <button
                key={a.id}
                className="bots-activity-row"
                title="Open read-only"
                onClick={() => onOpenActivitySession(a.id)}
              >
                <span className="bots-activity-main">
                  <span className="bots-activity-title">{a.title || "Untitled run"}</span>
                  <span className="bots-activity-sub">
                    {a.context || "internal run"} · {a.message_count} {a.message_count === 1 ? "message" : "messages"}
                  </span>
                </span>
                {a.origin && <span className="bots-origin-badge">{a.origin.kind}</span>}
                <span className="bots-session-date">{formatDate(a.updated_at)}</span>
              </button>
            ))}
          </div>
        ) : (
          <BotBrowserPanel contextKey={isMain ? "main" : `project:${selectedId}`} />
        )}

        <div className="bots-danger-zone">
          <button
            className="bots-delete-bot-btn"
            onClick={() => setDeleteTarget(selected ?? null)}
            disabled={!selected}
          >
            Delete bot…
          </button>
          <span className="bots-danger-hint">
            Removes the bot and its persona — you choose what happens to its thread.
          </span>
        </div>
      </div>
      {editModal}
      <DeleteBotModal
        bot={deleteTarget}
        onClose={() => setDeleteTarget(null)}
        onDeleted={() => { onSelectId(null); onRefresh(); }}
      />
    </div>
  );
}
