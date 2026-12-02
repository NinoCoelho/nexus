/**
 * port-capture — runs on Nexus-served pages (localhost/127.0.0.1) and copies
 * the few things the side panel cannot read for itself into extension storage.
 *
 * The panel is an extension page, so it has its own origin and cannot see the
 * app's localStorage. Anything the panel needs to agree with the app on has to
 * cross that boundary here.
 *
 *  - nexusPort  — which port the server is on (match patterns ignore ports).
 *  - nexusTheme / nexusDark — the app's chosen theme, so the panel matches it
 *    instead of being pinned to the value hardcoded in panel.html. Without
 *    this the panel always rendered mermaidcore while the app's own default is
 *    neutrals, so the two disagreed out of the box.
 *
 * Keys mirror ThemeContext.tsx (LS_THEME / LS_DARK). Writes are conditional so
 * we don't wake storage.onChanged listeners on every page load.
 */
(function () {
  const meta = document.querySelector('meta[name="nexus-server"]');
  if (!meta) return;

  const next = {};

  const port = String(location.port || "");
  if (port) next.nexusPort = port;

  try {
    const theme = localStorage.getItem("nexus-theme");
    if (theme) next.nexusTheme = theme;
    const dark = localStorage.getItem("nexus-dark-mode");
    if (dark != null) next.nexusDark = dark === "true";
  } catch (_) {
    // localStorage can be blocked; the panel keeps its current look.
  }

  const keys = Object.keys(next);
  if (keys.length === 0) return;

  chrome.storage.local.get(keys, (data) => {
    const changed = {};
    for (const k of keys) {
      if (data[k] !== next[k]) changed[k] = next[k];
    }
    if (Object.keys(changed).length > 0) chrome.storage.local.set(changed);
  });
})();
