/**
 * useBotActivity — live "what is each bot doing right now" state.
 *
 * Feeds the animated state on bot rows and bot cards. Derived entirely from
 * the cross-session notifications channel, so it is correct for turns the user
 * did not start: a Telegram message, a scheduled run, a coordinator dispatch.
 *
 * Sources (all already on the global channel — see
 * `session_store/pubsub._GLOBAL_HITL_KINDS`):
 *
 *   turn_started / turn_settled  → thinking      (keyed by session_id)
 *   browser_event                → browsing      (keyed by context key)
 *   job_started / job_done       → working       (keyed by session_id)
 *
 * `browser_event` carries the browser context key ("main" | "project:<id>"),
 * which maps straight onto a bot id with no lookup. The turn/job kinds carry a
 * session id, so the owning bot is resolved once per session and cached;
 * unprojected sessions belong to "main", matching the rest of the app.
 *
 * Deliberately NOT derived from `delta`/`tool_call`: those are per-token and
 * per-iteration and stay scoped to `/chat/{sid}/events`. The point here is a
 * coarse, cheap "is it working" signal, not a tool trace — the chat transcript
 * is where per-step detail belongs.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { subscribeGlobalNotifications } from "../api/chat";
import { getSession } from "../api";

/** Coarsest-first: a browsing bot is also thinking, and we show the specific. */
export type BotActivityKind = "thinking" | "browsing" | "working";

export interface BotActivityState {
  kind: BotActivityKind;
  /** Epoch ms the state began — for "12s" style elapsed labels. */
  since: number;
}

/** Bot id used for chats with no project, matching the rest of the app. */
const MAIN = "main";

/**
 * A browsing flash is cleared on a timer because CDP emits one event per
 * action with no "stopped browsing" counterpart. Mirrors BrowserIndicator's
 * 10s re-arming window.
 */
const BROWSE_WINDOW_MS = 10_000;

function botIdFromContextKey(key: string): string {
  return key === MAIN ? MAIN : key.replace(/^project:/, "");
}

export function useBotActivity(): {
  activity: Map<string, BotActivityState>;
  /** True when the given bot is doing anything at all. */
  isBusy: (botId: string | null | undefined) => boolean;
} {
  const [activity, setActivity] = useState<Map<string, BotActivityState>>(new Map());

  // session id → owning bot id. Resolved on demand and kept for the session's
  // life; a session never changes owner.
  const sessionBot = useRef<Map<string, string>>(new Map());
  const resolving = useRef<Set<string>>(new Set());
  // Per-bot browse-flash timers.
  const browseTimers = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());
  // Bots with a turn in flight, so clearing a browse flash doesn't also clear
  // a still-running turn (and vice versa).
  const turning = useRef<Set<string>>(new Set());
  const working = useRef<Set<string>>(new Set());

  const recompute = useCallback((botId: string, browsing: boolean) => {
    setActivity((prev) => {
      const next = new Map(prev);
      const existing = prev.get(botId);
      let kind: BotActivityKind | null = null;
      // Most specific wins: browsing is the visible thing the bot is doing.
      if (browsing) kind = "browsing";
      else if (turning.current.has(botId)) kind = "thinking";
      else if (working.current.has(botId)) kind = "working";

      if (kind === null) {
        if (!existing) return prev;
        next.delete(botId);
        return next;
      }
      // Keep `since` stable while the kind is unchanged so elapsed labels
      // don't restart on every event.
      if (existing && existing.kind === kind) return prev;
      next.set(botId, { kind, since: Date.now() });
      return next;
    });
  }, []);

  const markBrowsing = useCallback(
    (botId: string) => {
      const timers = browseTimers.current;
      const prior = timers.get(botId);
      if (prior) clearTimeout(prior);
      timers.set(
        botId,
        setTimeout(() => {
          timers.delete(botId);
          recompute(botId, false);
        }, BROWSE_WINDOW_MS),
      );
      recompute(botId, true);
    },
    [recompute],
  );

  /** Resolve a session's bot, then apply `apply` with the id. */
  const withBot = useCallback((sessionId: string, apply: (botId: string) => void) => {
    const known = sessionBot.current.get(sessionId);
    if (known) {
      apply(known);
      return;
    }
    if (resolving.current.has(sessionId)) return;
    resolving.current.add(sessionId);
    // limit: 1 — we only want the row's project_id. Without it this would
    // fetch the session's entire transcript (include_tools=1) on every first
    // event for a session, which is a lot of bytes for one field.
    getSession(sessionId, { limit: 1 })
      .then((d) => {
        const botId = d.project_id ?? MAIN;
        sessionBot.current.set(sessionId, botId);
        apply(botId);
      })
      .catch(() => {
        // Unknown session (hidden/internal run, or already deleted) — treat as
        // main rather than dropping the signal entirely.
        sessionBot.current.set(sessionId, MAIN);
        apply(MAIN);
      })
      .finally(() => resolving.current.delete(sessionId));
  }, []);

  useEffect(() => {
    const sub = subscribeGlobalNotifications((sid, event) => {
      switch (event.kind) {
        case "turn_started": {
          const target = event.data.session_id || sid;
          if (!target) return;
          withBot(target, (botId) => {
            turning.current.add(botId);
            recompute(botId, browseTimers.current.has(botId));
          });
          return;
        }
        case "turn_settled": {
          const target = event.data.session_id || sid;
          if (!target) return;
          withBot(target, (botId) => {
            turning.current.delete(botId);
            recompute(botId, browseTimers.current.has(botId));
          });
          return;
        }
        case "browser_event": {
          const key = event.data.key;
          if (!key) return;
          // "stopped" is the end of a browser, not an action on a page.
          if (event.data.action === "stopped") {
            const botId = botIdFromContextKey(key);
            const t = browseTimers.current.get(botId);
            if (t) clearTimeout(t);
            browseTimers.current.delete(botId);
            recompute(botId, false);
            return;
          }
          markBrowsing(botIdFromContextKey(key));
          return;
        }
        case "job_started": {
          const target = event.data.session_id;
          if (!target) return;
          withBot(target, (botId) => {
            working.current.add(botId);
            recompute(botId, browseTimers.current.has(botId));
          });
          return;
        }
        case "job_done": {
          // job_done carries no session_id — only job_id — so the cheapest
          // correct response is to clear "working" everywhere and let any
          // still-running turn keep its own `thinking` state. Jobs are few and
          // short-lived, so a brief flicker is better than tracking job ids.
          working.current.clear();
          setActivity((prev) => {
            if (prev.size === 0) return prev;
            const next = new Map<string, BotActivityState>();
            for (const [botId, st] of prev) {
              if (st.kind !== "working") next.set(botId, st);
            }
            return next.size === prev.size ? prev : next;
          });
          return;
        }
        default:
          return;
      }
    });
    return () => {
      sub.close();
      for (const t of browseTimers.current.values()) clearTimeout(t);
      browseTimers.current.clear();
    };
  }, [withBot, recompute, markBrowsing]);

  const isBusy = useCallback(
    (botId: string | null | undefined) => (botId ? activity.has(botId) : false),
    [activity],
  );

  return { activity, isBusy };
}

/** Short human label for a state — used in tooltips and the activity chip. */
export function botActivityLabel(kind: BotActivityKind): string {
  switch (kind) {
    case "browsing":
      return "Browsing";
    case "working":
      return "Running a task";
    case "thinking":
    default:
      return "Thinking";
  }
}
