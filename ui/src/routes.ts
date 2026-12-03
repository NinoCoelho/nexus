/**
 * routes — URL-based navigation model for the app shell.
 *
 * Hash routes (`#/…`) are the single source of truth for which top-level
 * view is active. `useAppRoute` keeps React state in sync with the URL:
 *  - `navigate()` pushes history entries (so Back/Forward work),
 *  - `popstate`/`hashchange` listeners re-parse on external navigation.
 *
 * Legacy routes (`#/chat`, `#/projects[/<id>]`, `#/data`, `#/graph`,
 * `#/heartbeat`, `#/dream` — plus the first-load `?view=…&path=…` query)
 * are redirected/mapped on parse so old links keep working.
 */

import { useCallback, useEffect, useMemo, useState } from "react";

/**
 * Addressable top-level views. `bots` replaces the old chat/projects pair —
 * every conversation lives on a bot (the coordinator "main" bot owns
 * unprojected chats). The legacy `chat`/`projects` ids still resolve via
 * LEGACY_MAP so old links keep working.
 *
 * Not all of these are *nav entries*: `kanban` and `calendar` are listings of
 * the same markdown store as `vault` (files carrying `kanban-plugin:` /
 * `calendar-plugin:` frontmatter), so the nav shows one "Vault" entry and the
 * sidebar's chip row picks between the three. They stay separate routes
 * because `#/kanban/<path>` and `#/calendar/<path>` are shared links, and
 * because the vault editor hands calendars off to the Calendar editor by
 * navigating to one.
 */
export type View = "bots" | "apps" | "vault" | "calendar" | "kanban";

/** Advanced area views — reachable via `#/advanced/<area>` and the
 * Settings drawer, not from the main nav. */
export type AdvancedArea = "graph" | "heartbeat" | "dream";

export type AnyView = View | AdvancedArea;

export interface AppRoute {
  view: AnyView;
  /** Optional deep-link payload: vault file path, app folder, bot id. */
  path?: string | null;
}

/** Tabs of a bot's workspace. Addressable, so "show me this bot's browser"
 * is a link rather than cross-component prop plumbing — which is what lets
 * the header's browser chip hand off to the one real live view. */
export type BotTab = "thread" | "activity" | "browser";

const BOT_TABS: ReadonlySet<string> = new Set(["thread", "activity", "browser"]);

/**
 * Split `#/bots/<id>[/<tab>]` into its parts.
 *
 * Needed because the bots route's payload is the whole remainder of the hash:
 * without this, `#/bots/main/browser` would set the selected-bot state to the
 * string "main/browser" and match no bot. A lone segment is always an id
 * (`#/bots/browser` selects a bot called "browser", not a tab).
 */
export function parseBotsPath(path: string | null | undefined): {
  id: string | null;
  tab: BotTab;
} {
  const seg = (path ?? "").split("/").filter(Boolean);
  const last = seg[seg.length - 1];
  if (seg.length > 1 && last && BOT_TABS.has(last)) {
    return { id: seg.slice(0, -1).join("/") || null, tab: last as BotTab };
  }
  return { id: seg.join("/") || null, tab: "thread" };
}

/** Inverse of `parseBotsPath`. "thread" is the default, so it stays implicit
 * and `#/bots/<id>` keeps its existing shape. */
export function botsPath(id: string, tab: BotTab = "thread"): string {
  return tab === "thread" ? id : `${id}/${tab}`;
}

const MAIN_VIEWS: ReadonlySet<string> = new Set(["bots", "apps", "vault", "calendar", "kanban"]);
const ADVANCED_AREAS: ReadonlySet<string> = new Set(["graph", "heartbeat", "dream"]);

/** Old view ids → new routes (kept so shared/bookmarked links survive).
 * `#/chat` lands on the main bot; `#/projects[/<id>]` maps onto `#/bots/<id>`. */
const LEGACY_MAP: Record<string, { view: AnyView; path?: string | null }> = {
  chat: { view: "bots", path: "main" },
  projects: { view: "bots" },
  database: { view: "apps" },
  data: { view: "apps" },
  workflows: { view: "vault" },
  graph: { view: "graph" },
  heartbeat: { view: "heartbeat" },
  dream: { view: "dream" },
};

export function serializeRoute(view: AnyView, path?: string | null): string {
  if (view === "graph" || view === "heartbeat" || view === "dream") {
    return `#/advanced/${view}`;
  }
  if (path) return `#/${view}/${path.replace(/^\/+/, "")}`;
  return `#/${view}`;
}

/** Parse a location into a route. Returns null when nothing recognizable. */
export function parseLocation(hash: string, search: string): AppRoute | null {
  // 1) Hash routes — the modern path.
  const h = hash.replace(/^#\/?/, "");
  if (h) {
    const seg = h.split("/").filter(Boolean);
    const head = decodeURIComponent(seg[0] ?? "");
    if (head === "advanced") {
      const area = seg[1];
      if (area && ADVANCED_AREAS.has(area)) return { view: area as AdvancedArea };
      return null;
    }
    if (MAIN_VIEWS.has(head)) {
      const rest = seg.slice(1).map(decodeURIComponent).join("/");
      return { view: head as View, path: rest || null };
    }
    if (LEGACY_MAP[head]) {
      // `#/projects/<id>` keeps its payload; `#/chat` carries none.
      const rest = seg.slice(1).map(decodeURIComponent).join("/");
      return { ...LEGACY_MAP[head], path: rest || LEGACY_MAP[head].path || null };
    }
    return null;
  }

  // 2) Legacy `?view=…&path=…` deep link (only honored on first load,
  //    when there is no hash yet).
  const qs = new URLSearchParams(search);
  const v = qs.get("view");
  if (!v) return null;
  const path = qs.get("path");
  if (MAIN_VIEWS.has(v)) return { view: v as View, path };
  if (LEGACY_MAP[v]) {
    return { ...LEGACY_MAP[v], path: v === "data" || v === "database" ? null : (path ?? LEGACY_MAP[v].path ?? null) };
  }
  return null;
}

const DEFAULT_ROUTE: AppRoute = { view: "bots", path: null };

function readCurrent(): AppRoute {
  return (
    parseLocation(window.location.hash, window.location.search) ?? DEFAULT_ROUTE
  );
}

/** Redirect legacy hash URLs in place so the address bar heals itself.
 * Handles both bare (`#/chat`) and deep (`#/projects/<id>`) legacy links. */
function maybeRedirectLegacy(): void {
  const h = window.location.hash;
  const m = h.match(/^#\/(chat|projects|database|data|graph|heartbeat|dream)(?:\/([^/].*))?\/?$/);
  if (!m) return;
  const rest = m[2] ? decodeURIComponent(m[2]) : null;
  const target = LEGACY_MAP[m[1]];
  if (target) {
    const path = rest ?? target.path ?? null;
    window.history.replaceState(null, "", serializeRoute(target.view, path));
  }
}

export function useAppRoute(): {
  route: AppRoute;
  navigate: (view: AnyView, path?: string | null) => void;
} {
  const [route, setRoute] = useState<AppRoute>(() => {
    maybeRedirectLegacy();
    return readCurrent();
  });

  useEffect(() => {
    const sync = () => setRoute(readCurrent());
    window.addEventListener("popstate", sync);
    window.addEventListener("hashchange", sync);
    return () => {
      window.removeEventListener("popstate", sync);
      window.removeEventListener("hashchange", sync);
    };
  }, []);

  // Keep the URL bar in sync when the route came from the legacy
  // `?view=` query (replace the ugly query with a clean hash).
  useEffect(() => {
    const target = serializeRoute(route.view, route.path);
    if (window.location.hash !== target) {
      window.history.replaceState(null, "", target);
    }
  }, [route]);

  const navigate = useCallback((view: AnyView, path?: string | null) => {
    const next: AppRoute = { view, path: path ?? null };
    setRoute((prev) => {
      if (prev.view === next.view && (prev.path ?? null) === (next.path ?? null)) return prev;
      return next;
    });
    const target = serializeRoute(view, path);
    if (window.location.hash !== target) {
      window.history.pushState(null, "", target);
    }
  }, []);

  return useMemo(() => ({ route, navigate }), [route, navigate]);
}
