/**
 * @file Base API URL configuration and Capacitor environment detection.
 *
 * The base URL is resolved in the following priority order:
 *  1. `VITE_NEXUS_API` (Vite build variable) — wins if defined.
 *  2. `window.__NEXUS_API__` — runtime override injected by Capacitor.
 *  3. Same origin when served by the backend (single-port deploy).
 *  4. `http://localhost:18989` as a fallback for the Vite dev server (port 1890).
 *
 * For Capacitor device builds, set `VITE_NEXUS_API` to point at the development
 * machine's IP — `localhost` on a device refers to itself, not the host machine.
 */
declare global {
  interface Window {
    __NEXUS_API__?: string;
  }
}

const runtime = typeof window !== "undefined" ? window.__NEXUS_API__ : undefined;
// When served from the backend (single-port deploy), default to same-origin so
// LAN IPs / custom hosts work. Fall back to localhost:18989 only for the Vite
// dev server (different port) and SSR.
const sameOrigin =
  typeof window !== "undefined" && window.location.protocol.startsWith("http")
    ? window.location.origin
    : "http://localhost:18989";
const devFallback =
  typeof window !== "undefined" && window.location.port === "1890"
    ? "http://localhost:18989"
    : sameOrigin;
/**
 * Base URL for all API calls. Never ends with a trailing slash.
 * Use this constant in all API modules instead of hard-coding the host.
 */
export const BASE = (import.meta.env.VITE_NEXUS_API as string | undefined)
  ?? runtime
  ?? devFallback;

/**
 * `true` when the app is running inside a native Capacitor shell.
 *
 * Used by API modules to choose between EventSource (web) and periodic polling:
 * `EventSource` over `capacitor://` is unreliable on iOS.
 */
export const IS_CAPACITOR =
  typeof window !== "undefined" &&
  // @ts-expect-error — Capacitor injects this global
  (typeof window.Capacitor !== "undefined") &&
  // @ts-expect-error — same
  window.Capacitor?.isNativePlatform?.() === true;

/**
 * One-time global fetch interceptor: injects X-Locale on every request that
 * targets our API base URL so the backend can localize HTTP error messages
 * without touching each call site. Source-of-truth for the active language
 * is i18next (which itself reads ~/.nexus/config.toml via /config and the
 * localStorage cache).
 */
if (typeof window !== "undefined" && !(window as any).__nexusLocalePatched) {
  (window as any).__nexusLocalePatched = true;
  const original = window.fetch.bind(window);
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.href
          : (input as Request).url;
    let nextInit = init;
    if (url.startsWith(BASE)) {
      const lang =
        (typeof window !== "undefined" && (window as any).__nexusLanguage) ||
        (typeof localStorage !== "undefined" ? localStorage.getItem("nexus-language") : null);
      if (lang) {
        const headers = new Headers(init?.headers ?? (input instanceof Request ? input.headers : undefined));
        if (!headers.has("X-Locale")) headers.set("X-Locale", String(lang));
        nextInit = { ...(init ?? {}), headers };
      }
    }
    return original(input as any, nextInit);
  };
}
