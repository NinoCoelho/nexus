/**
 * Behavioural test for `threadIdFor` -- how the Chrome panel resolves a bot's
 * one endless thread.
 *
 * This is the load-bearing function of the single-thread alignment. Before it,
 * the panel minted a client-side session id per browser tab, so one bot
 * accumulated a sibling chat for every tab the panel was ever opened on. Now
 * the id comes from the server: `GET /bots` carries `session_id` for a bot
 * that has a thread, and `GET /bots/{id}/thread` resolves-or-creates for one
 * that doesn't.
 *
 * What it pins down:
 *   - the listing is preferred, so the common path costs no extra request;
 *   - a bot with no thread yet falls back to the endpoint;
 *   - a missing/odd bot id means the coordinator ("main");
 *   - every failure mode returns null rather than throwing, because the
 *     caller's contract is "no thread -> say so in the status bar", never a
 *     rejected promise inside a click handler.
 *
 * The function is pulled verbatim out of chrome/panel.js and run in a vm
 * sandbox, so this exercises the shipped source rather than a copy of it.
 * No build step, no test runner, no dependencies:
 *
 *     node chrome/tests/panel_thread.test.js chrome
 */

const fs = require("fs");
const vm = require("vm");
const path = require("path");
const assert = require("assert");

const SRC = fs.readFileSync(path.join(process.argv[2], "panel.js"), "utf8");

/** Pull a top-level `[async] function name(...) {...}` out by brace matching. */
function extract(name) {
  const at = SRC.indexOf("function " + name + "(");
  assert.ok(at >= 0, "function " + name + " not found in panel.js");
  // Keep an `async` prefix: the body awaits, so dropping it would not parse.
  const start = SRC.startsWith("async ", at - 6) ? at - 6 : at;
  let depth = 0;
  for (let k = SRC.indexOf("{", at); k < SRC.length; k++) {
    if (SRC[k] === "{") depth++;
    else if (SRC[k] === "}") {
      depth--;
      if (depth === 0) return SRC.slice(start, k + 1);
    }
  }
  throw new Error("unbalanced " + name);
}

/**
 * @param bots    what `GET /bots` is cached as
 * @param fetchFn stands in for window.fetch; `urls` records what was asked for
 */
function makeSandbox(bots, fetchFn) {
  const urls = [];
  const sb = {
    MAIN_BOT_ID: "main",
    botsCache: bots,
    apiBase: function () { return "http://localhost:18989"; },
    fetch: function (url) { urls.push(url); return fetchFn(url); },
    encodeURIComponent: encodeURIComponent,
    urls: urls,
  };
  vm.createContext(sb);
  vm.runInContext(extract("threadIdFor"), sb);
  return sb;
}

const ok = (body) => () => Promise.resolve({ ok: true, json: () => Promise.resolve(body) });
const httpErr = (status) => () => Promise.resolve({ ok: false, status, json: () => Promise.resolve({}) });
const boom = () => () => Promise.reject(new Error("offline"));

const BOTS = [
  { id: "main", kind: "coordinator", handle: "nico", session_id: "coord-sid" },
  { id: "bot-a", kind: "bot", handle: "ada", session_id: "a-sid" },
  { id: "bot-fresh", kind: "bot", handle: "new", session_id: "" },
];

let failures = 0;
async function check(name, fn) {
  try {
    await fn();
    console.log("  ok   " + name);
  } catch (err) {
    failures++;
    console.log("  FAIL " + name + "\n       " + (err && err.message));
  }
}

(async function run() {
  console.log("threadIdFor");

  await check("uses the listing's session_id and makes no request", async () => {
    const sb = makeSandbox(BOTS, ok({ session_id: "should-not-be-used" }));
    assert.strictEqual(await sb.threadIdFor("bot-a"), "a-sid");
    assert.deepStrictEqual(sb.urls, []);
  });

  await check("a null bot id means the coordinator", async () => {
    const sb = makeSandbox(BOTS, ok({}));
    assert.strictEqual(await sb.threadIdFor(null), "coord-sid");
    assert.deepStrictEqual(sb.urls, []);
  });

  await check("a bot with no thread yet asks the server", async () => {
    const sb = makeSandbox(BOTS, ok({ session_id: "resolved-sid", project_id: "bot-fresh" }));
    assert.strictEqual(await sb.threadIdFor("bot-fresh"), "resolved-sid");
    assert.deepStrictEqual(sb.urls, ["http://localhost:18989/bots/bot-fresh/thread"]);
  });

  await check("an unknown bot id asks the server for it", async () => {
    const sb = makeSandbox(BOTS, ok({ session_id: "x-sid" }));
    assert.strictEqual(await sb.threadIdFor("bot-zzz"), "x-sid");
    assert.deepStrictEqual(sb.urls, ["http://localhost:18989/bots/bot-zzz/thread"]);
  });

  await check("an empty bots cache still resolves via the endpoint", async () => {
    const sb = makeSandbox([], ok({ session_id: "coord-sid" }));
    assert.strictEqual(await sb.threadIdFor(null), "coord-sid");
    assert.deepStrictEqual(sb.urls, ["http://localhost:18989/bots/main/thread"]);
  });

  await check("a bot id is URL-encoded", async () => {
    const sb = makeSandbox([], ok({ session_id: "s" }));
    await sb.threadIdFor("a b/c");
    assert.deepStrictEqual(sb.urls, ["http://localhost:18989/bots/a%20b%2Fc/thread"]);
  });

  await check("a 404 yields null, not a throw", async () => {
    const sb = makeSandbox(BOTS, httpErr(404));
    assert.strictEqual(await sb.threadIdFor("bot-fresh"), null);
  });

  await check("an unreachable server yields null, not a rejection", async () => {
    const sb = makeSandbox(BOTS, boom());
    assert.strictEqual(await sb.threadIdFor("bot-fresh"), null);
  });

  await check("a 200 with no session_id yields null", async () => {
    const sb = makeSandbox(BOTS, ok({ project_id: "bot-fresh" }));
    assert.strictEqual(await sb.threadIdFor("bot-fresh"), null);
  });

  console.log(failures === 0 ? "\nall passed" : "\n" + failures + " failed");
  process.exit(failures === 0 ? 0 : 1);
})();
