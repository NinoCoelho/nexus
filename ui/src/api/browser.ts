/**
 * browser — HTTP surface for the managed-Chrome computer-use subsystem.
 *
 * One Chrome per context: "main" (coordinator + unprojected chats) and
 * "project:<id>".
 *
 * Pointer input goes through `browserTap` (normalized 0..1 fractions), never
 * raw pixel `click {x, y}`. The server scales normalized coordinates through
 * the *true* CSS viewport (`BrowserInstance.viewport()` — innerWidth/Height),
 * which differs from both the 1440×900 window and the downscaled screencast
 * frames. Dividing by the window size instead — as this UI used to — lands
 * every click low by roughly the height of Chrome's own toolbar.
 */

import { BASE } from "./base";

export interface BrowserStatus {
  key: string;
  connected: boolean;
  running: boolean;
  port?: number;
  url?: string | null;
  title?: string | null;
}

export interface BrowserActionResult {
  ok: boolean;
  key: string;
  error?: string;
  url?: string | null;
  title?: string | null;
  screenshot?: string;
  value?: unknown;
  text?: string;
}

export async function getBrowserStatus(key: string): Promise<BrowserStatus> {
  const res = await fetch(`${BASE}/browser/status?key=${encodeURIComponent(key)}`);
  if (!res.ok) throw new Error("Failed to get browser status");
  return res.json();
}

export async function listBrowserInstances(): Promise<BrowserStatus[]> {
  const res = await fetch(`${BASE}/browser/instances`);
  if (!res.ok) throw new Error("Failed to list browser instances");
  return res.json();
}

export async function browserAction(
  key: string,
  action: string,
  args: Record<string, unknown> = {},
): Promise<BrowserActionResult> {
  const res = await fetch(`${BASE}/browser/action`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ key, action, ...args }),
  });
  if (!res.ok) throw new Error(`Browser action ${action} failed`);
  return res.json();
}

export async function stopBrowser(key: string): Promise<{ key: string; stopped: boolean }> {
  const res = await fetch(`${BASE}/browser/stop`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ key }),
  });
  if (!res.ok) throw new Error("Failed to stop browser");
  return res.json();
}

/**
 * Tap a point given as fractions of the rendered image (0..1).
 *
 * Pass the click offset divided by the *rendered* element size — never by a
 * hardcoded viewport. The server owns the pixel math, so the caller stays
 * correct no matter how the frame is scaled or letterboxed.
 */
export async function browserTap(
  key: string,
  xNorm: number,
  yNorm: number,
): Promise<BrowserActionResult> {
  const clamp = (n: number) => Math.min(1, Math.max(0, n));
  return browserAction(key, "tap", { x_norm: clamp(xNorm), y_norm: clamp(yNorm) });
}

/** Scroll the page. Positive `deltaY` scrolls down. */
export async function browserScroll(key: string, deltaY: number): Promise<BrowserActionResult> {
  return browserAction(key, "scroll", { delta_y: deltaY });
}

/** Insert text at the focus (IME-safe single insert, not per-keystroke). */
export async function browserType(key: string, text: string): Promise<BrowserActionResult> {
  return browserAction(key, "type", { text });
}

/**
 * Press a special key (enter/backspace/tab/arrowup/…).
 *
 * Wire name is `key_name`: the body's `key` field is the browser *context*,
 * so sending `key` here would silently retarget the action.
 */
export async function browserKey(key: string, keyName: string): Promise<BrowserActionResult> {
  return browserAction(key, "key", { key_name: keyName });
}

/** Navigate the managed tab. Bare hosts get https:// server-side. */
export async function browserNavigate(key: string, url: string): Promise<BrowserActionResult> {
  return browserAction(key, "navigate", { url });
}

export interface LoadCookiesResult {
  ok: boolean;
  key: string;
  error?: string;
  loaded?: number;
  domains?: string[];
  missing?: string[];
}

/**
 * Share exported browser logins with one context's Chrome.
 *
 * The cookies are written into that context's own profile, so they persist
 * across restarts and never reach another bot. Confirm with the user before
 * calling — this hands a bot the ability to act as them on those sites.
 */
export async function loadBrowserCookies(
  key: string,
  domains: string[],
): Promise<LoadCookiesResult> {
  const res = await fetch(`${BASE}/browser/cookies`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ key, domains }),
  });
  if (!res.ok) {
    let detail = "";
    try {
      detail = (await res.json())?.detail ?? "";
    } catch {
      /* non-JSON error body */
    }
    throw new Error(detail || `HTTP ${res.status}`);
  }
  return res.json();
}

/* `browserScreenshotUrl` lived here: a cache-busted poll of
 * /browser/screenshot, whose only consumer was BrowserIndicator's popup. The
 * screencast below replaces it — live, versus a frame up to 10s stale.
 *
 * GET /browser/screenshot is therefore left with no caller in the web UI, the
 * Chrome panel or the iOS app. The route itself is deliberately kept: it is a
 * one-shot capture that needs no SSE, which is the right primitive for a
 * script or an external client, and retiring a server route is not this
 * change's business. */

/** SSE live-view stream URL (screencast frames; watch-only). */
export function browserStreamUrl(key: string): string {
  return `${BASE}/browser/stream?key=${encodeURIComponent(key)}`;
}
