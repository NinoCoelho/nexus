/**
 * BrowserIndicator — header *status chip* for the managed-Chrome
 * computer-use subsystem.
 *
 * It answers one question ("is a browser running, and is the agent driving it
 * right now?") and hands off to the one real live view: the selected bot's
 * Browser tab (`#/bots/<id>/browser`), where BotBrowserPanel renders the same
 * Chrome over a CDP screencast at ~4fps with full interaction.
 *
 * It used to render a second live view of its own — a hover thumbnail and a
 * popup with a click-to-takeover screenshot, a context switcher and an
 * activity log — polling a PNG every 10s per open tab. Two implementations of
 * one feature, the weaker one costing a poll: the screencast is live where the
 * poll was 10s stale, and the panel's interaction surface is a superset.
 *
 * Chip states: dim (nothing anywhere) → amber (a browser runs in ANOTHER
 * context, so cross-context activity is never hidden) → green (the open
 * chat's own) → green BLINKING while the agent is acting (each browser_event
 * re-arms a 10s window).
 *
 * Status comes from `browser_event` on the shared notifications SSE, which is
 * exactly when it changes (start / action / stop), plus a slow backstop poll
 * for state this tab never saw happen — a Chrome left running by an earlier
 * daemon, say. No dedicated channel, and no screenshot traffic at all.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import "./BrowserIndicator.css";
import { listBrowserInstances, type BrowserStatus } from "../api/browser";
import { subscribeGlobalNotifications } from "../api/chat";
import type { BrowserEventPayload } from "../api/chat";
import { IconBrowser } from "./Sidebar/icons";

/** How long the chip keeps blinking after the last browser_event. */
const ACTIVE_WINDOW_MS = 10_000;
/** Backstop only — browser_event drives the real refreshes, so this exists
 * for state that changed without this tab hearing about it. */
const POLL_MS = 60_000;

interface Props {
  /** Browser context of the currently open chat ("main" | "project:<id>") —
   * computed by App from the active session's project. The chip follows it,
   * so the steady green reflects THIS context's Chrome. */
  contextKey?: string;
  /** Opens the owning bot's Browser tab — the live view this chip defers to. */
  onOpen?: () => void;
}

export default function BrowserIndicator({ contextKey = "main", onOpen }: Props) {
  const [instances, setInstances] = useState<BrowserStatus[]>([]);
  const [active, setActive] = useState(false);
  const activeTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  /** Mirrors `instances` for the SSE handler, which must not re-subscribe
   * every time status changes. */
  const knownRef = useRef<BrowserStatus[]>([]);

  const refresh = useCallback(async () => {
    try {
      const next = await listBrowserInstances();
      knownRef.current = next;
      setInstances(next);
    } catch {
      knownRef.current = [];
      setInstances([]);
    }
  }, []);

  useEffect(() => {
    refresh();
    const id = setInterval(refresh, POLL_MS);
    return () => clearInterval(id);
  }, [refresh]);

  // Blink on every browser_event, whatever the context — the chip answers
  // "is the agent browsing right now?", wherever that browsing happens. Each
  // event is also the cue to re-read status, since starts and stops are
  // precisely what the events report.
  useEffect(() => {
    const sub = subscribeGlobalNotifications((_sid, event) => {
      if (event.kind !== "browser_event") return;
      const data = event.data as BrowserEventPayload;
      setActive(true);
      if (activeTimer.current) clearTimeout(activeTimer.current);
      activeTimer.current = setTimeout(() => setActive(false), ACTIVE_WINDOW_MS);
      // Re-read status only on the two transitions that change it: a stop,
      // and the first event from a context we have no instance for (a start
      // this tab did not trigger). Refreshing on every event would fire a
      // request per agent keystroke during a `type` action.
      const known = knownRef.current.some(
        (i) => i.key === data.key && (i.connected || i.running),
      );
      if (data.action === "stopped" || !known) refresh();
    });
    return () => {
      sub.close();
      if (activeTimer.current) clearTimeout(activeTimer.current);
    };
  }, [refresh]);

  const status = instances.find((i) => i.key === contextKey) ?? null;
  const running = !!status && (status.connected || status.running);
  const otherRunning = instances.some(
    (i) => i.key !== contextKey && (i.connected || i.running),
  );

  // Rendered in every state, including idle. The dim chip is the only entry
  // point to the Browser tab from the chat header, and that tab is where
  // Chrome gets started — hiding it when nothing runs would make starting a
  // browser undiscoverable from here.
  const cls = active
    ? "header-btn nxb-btn nxb-btn--active"
    : running
      ? "header-btn nxb-btn nxb-btn--running"
      : otherRunning
        ? "header-btn nxb-btn nxb-btn--other"
        : "header-btn nxb-btn";
  const where = contextKey === "main" ? "main" : contextKey.replace(/^project:/, "");
  const title = active
    ? `Browser activity (${where}) — open the live view`
    : running
      ? `Managed Chrome running (${where}) — open the live view`
      : otherRunning
        ? `Another bot's Chrome is running (viewing ${where})`
        : `Managed Chrome idle (${where}) — open the live view`;

  return (
    <button
      type="button"
      aria-label="Browser"
      title={title}
      className={cls}
      onClick={onOpen}
    >
      <IconBrowser />
    </button>
  );
}
