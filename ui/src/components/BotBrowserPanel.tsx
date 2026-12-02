/**
 * BotBrowserPanel — live, interactive view of a bot's managed Chrome.
 *
 * Each bot's browser is a dedicated-profile Chrome window on the desktop
 * (isolated cookies/logins). This panel streams that window over CDP
 * screencast (SSE) and drives it back through `POST /browser/action`.
 *
 * Why it can be interactive: `_require_remote_control` on the server returns
 * early for loopback — "the desktop UI and CLI are never restricted" — so
 * navigate/tap/type/key/scroll have always been available here. The panel was
 * watch-only by omission, which left the desktop UI strictly less capable than
 * the iOS client. Remote clients still need `[browser].remote_control`.
 *
 * Pointer input is normalized (0..1 of the rendered image) and the server
 * scales it through the true CSS viewport. Never send raw pixel `click {x,y}`
 * computed against the window size: the window is 1440×900 *including* Chrome's
 * own toolbar, so that math lands every click low.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
  browserAction,
  browserKey,
  browserNavigate,
  browserScroll,
  browserStreamUrl,
  browserTap,
  browserType,
  getBrowserStatus,
  listCookies,
  loadBrowserCookies,
  stopBrowser,
  type BrowserStatus,
  type CookieDomain,
} from "../api";
import Modal, { type ModalProps } from "./Modal";
import { useToast } from "../toast/ToastProvider";

interface Props {
  /** Context key: "project:<id>" (or "main"). */
  contextKey: string;
}

/** Keys worth forwarding as key events rather than inserted text. */
const SPECIAL_KEYS: Record<string, string> = {
  Enter: "enter",
  Backspace: "backspace",
  Tab: "tab",
  Escape: "escape",
  ArrowUp: "arrowup",
  ArrowDown: "arrowdown",
  ArrowLeft: "arrowleft",
  ArrowRight: "arrowright",
  Delete: "delete",
  Home: "home",
  End: "end",
  PageUp: "pageup",
  PageDown: "pagedown",
};

export default function BotBrowserPanel({ contextKey }: Props) {
  const toast = useToast();
  const [status, setStatus] = useState<BrowserStatus | null>(null);
  const [frame, setFrame] = useState<string | null>(null);
  const [info, setInfo] = useState<{ url?: string | null; title?: string | null }>({});
  const [streamError, setStreamError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [attempt, setAttempt] = useState(0);
  /** True while the view has pointer/keyboard focus — drives key capture. */
  const [interactive, setInteractive] = useState(false);
  const [urlDraft, setUrlDraft] = useState("");
  const [cookieDomains, setCookieDomains] = useState<CookieDomain[] | null>(null);
  const [cookiePickerOpen, setCookiePickerOpen] = useState(false);
  const [chosenDomains, setChosenDomains] = useState<Set<string>>(new Set());
  const [confirm, setConfirm] = useState<ModalProps | null>(null);
  const esRef = useRef<EventSource | null>(null);
  const viewRef = useRef<HTMLDivElement>(null);

  const running = status?.running === true;

  // Status poll (drives Start/Stop + stream lifecycle).
  useEffect(() => {
    let cancelled = false;
    const poll = () => {
      getBrowserStatus(contextKey)
        .then((s) => {
          if (!cancelled) setStatus(s);
        })
        .catch(() => {});
    };
    poll();
    const timer = window.setInterval(poll, 8000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [contextKey]);

  // Stream while running. Server-sent `error` events (e.g. Chrome still
  // booting) close the stream and retry after a short delay; transient
  // drops are handled by EventSource's native auto-reconnect.
  useEffect(() => {
    if (!running) return;
    const es = new EventSource(browserStreamUrl(contextKey));
    esRef.current = es;
    let retry: number | null = null;
    es.onmessage = (e) => {
      try {
        const ev = JSON.parse(e.data) as {
          type: string;
          data?: string;
          url?: string | null;
          title?: string | null;
          error?: string;
        };
        if (ev.type === "frame" && ev.data) {
          setFrame(ev.data);
          setStreamError(null);
        } else if (ev.type === "info") {
          setInfo({ url: ev.url ?? null, title: ev.title ?? null });
        } else if (ev.type === "error") {
          setStreamError(ev.error || "stream error");
          es.close();
          retry = window.setTimeout(() => {
            setStreamError(null);
            setAttempt((a) => a + 1);
          }, 3000);
        }
      } catch {
        /* ignore malformed frames */
      }
    };
    return () => {
      if (retry !== null) window.clearTimeout(retry);
      es.close();
      if (esRef.current === es) esRef.current = null;
    };
  }, [contextKey, running, attempt]);

  // Drop the stale frame when the browser stops.
  useEffect(() => {
    if (!running) {
      setFrame(null);
      setInteractive(false);
    }
  }, [running]);

  // Keep the URL bar in step with the page, except while being edited.
  const urlFocusedRef = useRef(false);
  useEffect(() => {
    if (!urlFocusedRef.current) setUrlDraft(info.url ?? "");
  }, [info.url]);

  const refresh = useCallback(() => {
    getBrowserStatus(contextKey)
      .then(setStatus)
      .catch(() => {});
  }, [contextKey]);

  const start = async () => {
    setBusy(true);
    try {
      const res = await browserAction(contextKey, "info");
      if (!res.ok) setStreamError(res.error || "failed to start browser");
    } catch {
      setStreamError("failed to start browser");
    } finally {
      setBusy(false);
      refresh();
    }
  };

  const stop = async () => {
    setBusy(true);
    try {
      await stopBrowser(contextKey);
    } catch {
      /* best-effort */
    } finally {
      setBusy(false);
      refresh();
    }
  };

  /** Run a control action, surfacing its error rather than swallowing it. */
  const control = useCallback(
    async (label: string, fn: () => Promise<{ ok: boolean; error?: string }>) => {
      try {
        const res = await fn();
        if (!res.ok && res.error) setStreamError(res.error);
      } catch (e) {
        setStreamError(e instanceof Error ? e.message : `${label} failed`);
      }
    },
    [],
  );

  const onViewClick = useCallback(
    (e: React.MouseEvent<HTMLImageElement>) => {
      const rect = e.currentTarget.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      setInteractive(true);
      void control("tap", () =>
        browserTap(
          contextKey,
          (e.clientX - rect.left) / rect.width,
          (e.clientY - rect.top) / rect.height,
        ),
      );
    },
    [contextKey, control],
  );

  // Wheel → page scroll. Registered natively with { passive: false } because
  // React attaches `wheel` at the root as passive, which makes
  // preventDefault() inside an onWheel handler a no-op (and logs a warning) —
  // the panel would scroll along with the page. Throttled: one scroll call per
  // frame at most, or a trackpad fling floods the server with CDP calls.
  useEffect(() => {
    const el = viewRef.current;
    if (!el || !running) return;
    let pending = 0;
    let raf = 0;
    const flush = () => {
      raf = 0;
      const delta = pending;
      pending = 0;
      if (delta) void control("scroll", () => browserScroll(contextKey, delta));
    };
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      pending += e.deltaY;
      if (!raf) raf = requestAnimationFrame(flush);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      el.removeEventListener("wheel", onWheel);
      if (raf) cancelAnimationFrame(raf);
    };
  }, [contextKey, running, control]);

  const onViewKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLDivElement>) => {
      if (!running || !interactive) return;
      const special = SPECIAL_KEYS[e.key];
      if (special) {
        e.preventDefault();
        void control("key", () => browserKey(contextKey, special));
        return;
      }
      // Printable single characters go through `type` (one insert per press —
      // IME-safe and the same call the agent uses).
      if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault();
        void control("type", () => browserType(contextKey, e.key));
      }
    },
    [contextKey, running, interactive, control],
  );

  const submitUrl = useCallback(
    (e: React.FormEvent) => {
      e.preventDefault();
      const url = urlDraft.trim();
      if (!url) return;
      void control("navigate", () => browserNavigate(contextKey, url));
    },
    [contextKey, urlDraft, control],
  );

  // ── Cookie sharing ─────────────────────────────────────────────────────
  //
  // Reuses logins the user exported from their own Chrome. The cookies are
  // written into THIS bot's profile only, so they persist here and never
  // reach another bot. Confirmed explicitly: it hands the bot the ability to
  // act as the user on those sites.

  const openCookiePicker = useCallback(async () => {
    try {
      const domains = await listCookies();
      setCookieDomains(domains);
      setChosenDomains(new Set());
      setCookiePickerOpen(true);
    } catch (e) {
      toast.error("Couldn't list exported logins", {
        detail: e instanceof Error ? e.message : undefined,
      });
    }
  }, [toast]);

  const shareCookies = useCallback(() => {
    const domains = [...chosenDomains];
    setCookiePickerOpen(false);
    // Nothing picked (or nothing exported yet): just dismiss rather than
    // leaving the dialog open doing nothing.
    if (domains.length === 0) return;
    setConfirm({
      kind: "confirm",
      title: "Share logins with this browser?",
      message:
        `${domains.join(", ")} — the cookies are copied into this bot's own browser profile, ` +
        "so it can act as you on those sites until you sign out or they expire.",
      confirmLabel: "Share",
      onCancel: () => setConfirm(null),
      onSubmit: () => {
        setConfirm(null);
        void (async () => {
          setBusy(true);
          try {
            const res = await loadBrowserCookies(contextKey, domains);
            if (!res.ok) {
              toast.error("Couldn't share the logins", { detail: res.error });
              return;
            }
            const missing = res.missing ?? [];
            toast.success(`Shared ${res.loaded ?? 0} cookies`, {
              detail: missing.length
                ? `No exported cookies for ${missing.join(", ")}`
                : "Reload the page in the browser to pick them up.",
            });
          } catch (e) {
            toast.error("Couldn't share the logins", {
              detail: e instanceof Error ? e.message : undefined,
            });
          } finally {
            setBusy(false);
          }
        })();
      },
    });
  }, [chosenDomains, contextKey, toast]);

  const toggleDomain = (domain: string) => {
    setChosenDomains((prev) => {
      const next = new Set(prev);
      if (next.has(domain)) next.delete(domain);
      else next.add(domain);
      return next;
    });
  };

  const domains: CookieDomain[] = cookieDomains ?? [];

  return (
    <div className="bot-browser">
      <div className="bots-chats-toolbar">
        <span className="bots-chats-toolbar-label">
          Browser ·{" "}
          {running ? (frame ? "live" : status?.connected ? "starting…" : "running") : "stopped"}
        </span>
        <span className="bot-browser-actions">
          <button
            className="bots-session-action"
            disabled={busy}
            onClick={() => void openCookiePicker()}
            title="Reuse a login you exported from your own Chrome"
          >
            Share a login…
          </button>
          {running ? (
            <button className="bots-cleanup-btn" disabled={busy} onClick={() => void stop()}>
              Stop browser
            </button>
          ) : (
            <button className="bots-new-chat-btn" disabled={busy} onClick={() => void start()}>
              Start browser
            </button>
          )}
        </span>
      </div>

      {running && (
        <form className="bot-browser-urlbar" onSubmit={submitUrl}>
          <input
            type="text"
            value={urlDraft}
            placeholder="Go to a URL…"
            onFocus={() => { urlFocusedRef.current = true; }}
            onBlur={() => { urlFocusedRef.current = false; setUrlDraft(info.url ?? ""); }}
            onChange={(e) => setUrlDraft(e.target.value)}
            aria-label="Address"
          />
          <button type="submit" disabled={!urlDraft.trim()}>Go</button>
        </form>
      )}

      {!running && (info.url || info.title) && (
        <div className="bot-browser-url" title={info.url ?? undefined}>
          {info.title || info.url}
        </div>
      )}

      <div
        className={`bot-browser-view${interactive ? " bot-browser-view--interactive" : ""}`}
        ref={viewRef}
        tabIndex={running ? 0 : -1}
        role={running ? "application" : undefined}
        aria-label={running ? "Live browser view — click to interact" : undefined}
        onKeyDown={onViewKeyDown}
        onFocus={() => running && setInteractive(true)}
        onBlur={() => setInteractive(false)}
      >
        {frame ? (
          <img
            src={`data:image/jpeg;base64,${frame}`}
            alt="Live view of this bot's browser"
            onClick={onViewClick}
            draggable={false}
          />
        ) : running ? (
          <div className="bots-workspace-empty">
            Connecting…
            <div className="bot-browser-sub">The browser window is opening on the desktop.</div>
          </div>
        ) : (
          <div className="bots-workspace-empty">
            This bot has no browser running.
            <div className="bot-browser-sub">
              Start it to open a dedicated Chrome window with its own isolated profile —
              cookies and logins stay separate from every other bot.
            </div>
          </div>
        )}
        {streamError && <div className="bot-browser-error">{streamError}</div>}
      </div>

      <div className="bot-browser-note">
        {running
          ? interactive
            ? "Interactive — clicks, typing and scrolling go to the page. Click away to release the keyboard."
            : "Click the view to interact, or use the Chrome window on your desktop."
          : "Start the browser to watch and drive it from here."}
      </div>

      {cookiePickerOpen && (
        <Modal
          kind="confirm"
          title="Share a login with this bot"
          confirmLabel={chosenDomains.size > 0 ? `Share ${chosenDomains.size}` : "Share"}
          onCancel={() => setCookiePickerOpen(false)}
          onSubmit={shareCookies}
        >
          {domains.length === 0 ? (
            <div className="bots-archived-empty">
              No exported logins yet. Export them from the Nexus Chrome extension — open the
              side panel on a site you're signed in to and use “Share a login”.
            </div>
          ) : (
            <div className="bot-browser-cookie-list">
              {domains.map((d) => (
                <label key={d.domain} className="bot-browser-cookie-row">
                  <input
                    type="checkbox"
                    checked={chosenDomains.has(d.domain)}
                    onChange={() => toggleDomain(d.domain)}
                  />
                  <span className="bot-browser-cookie-domain">{d.domain}</span>
                  <span className="bot-browser-cookie-count">
                    {d.count} {d.count === 1 ? "cookie" : "cookies"}
                  </span>
                </label>
              ))}
            </div>
          )}
        </Modal>
      )}

      {confirm && <Modal {...confirm} />}
    </div>
  );
}
