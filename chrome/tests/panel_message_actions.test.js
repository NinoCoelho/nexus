/**
 * Behavioural tests for the panel's message-action features:
 *   - undoLastTurn  — DELETE /sessions/{id}/messages/last, draft restore
 *   - renderUndoRow — two-step inline confirm before the destructive call
 *   - renderMsgActions — Copy/Select footer on assistant messages
 *
 * The functions are pulled verbatim out of chrome/panel.js and run in a vm
 * sandbox, so this exercises the shipped source rather than a copy of it.
 * No build step, no test runner, no dependencies:
 *
 *     node chrome/tests/panel_message_actions.test.js chrome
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

/** Minimal element stub — just what these functions touch. */
function fakeEl(tag, cls, text) {
  return {
    tagName: (tag || "div").toUpperCase(),
    className: cls || "",
    textContent: text || "",
    title: "",
    type: "",
    dataset: {},
    children: [],
    classList: {
      add(...names) { for (const n of names) this._set.add(n); },
      remove(...names) { for (const n of names) this._set.delete(n); },
      contains(n) { return this._set.has(n); },
      _set: new Set(),
    },
    isConnected: true,
    appendChild(child) { this.children.push(child); return child; },
    setAttribute(k, v) { this["attr_" + k] = v; },
  };
}

/**
 * @param chatState  what the panel's `chat` object holds
 * @param stateVars  what `state` holds (sessionId etc.)
 * @param fetchFn    stands in for window.fetch; `urls` records what was asked
 */
function makeSandbox(chatState, stateVars, fetchFn) {
  const urls = [];
  const timers = [];
  const copied = [];
  const statusMsgs = [];
  const historyLoads = [];
  const sb = {
    apiBase: function () { return "http://localhost:18989"; },
    fetch: function (url, opts) { urls.push([url, (opts && opts.method) || "GET"]); return fetchFn(url, opts); },
    status: function (m) { statusMsgs.push(m); },
    els: {
      input: { value: "", focus() {}, setSelectionRange() {} },
    },
    chat: chatState,
    state: stateVars,
    loadHistory: async function () { historyLoads.push(true); },
    undoLastTurn: undefined, // set below per-test when renderUndoRow needs it
    openTextSelect: function (t) { sb.selectedText = t; },
    navigator: {
      clipboard: {
        writeText: async function (t) { copied.push(t); },
      },
    },
    setTimeout: function (fn) { timers.push(fn); return timers.length; },
    clearTimeout: function () {},
    el: function (tag, cls, text) {
      const node = fakeEl(tag, cls, text);
      sb._nodes.push(node);
      return node;
    },
    _nodes: [],
    urls,
    timers,
    copied,
    statusMsgs,
    historyLoads,
  };
  vm.createContext(sb);
  for (const name of ["undoLastTurn", "renderUndoRow", "renderMsgActions"]) {
    vm.runInContext(extract(name), sb);
  }
  return sb;
}

const okJson = (body) => () => Promise.resolve({ ok: true, json: () => Promise.resolve(body) });
const httpErr = (code) => () => Promise.resolve({ ok: false, status: code, json: () => Promise.resolve({}) });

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
  console.log("undoLastTurn / renderUndoRow / renderMsgActions");

  await check("refuses to undo while a turn is streaming", async () => {
    const sb = makeSandbox({ streaming: true, messages: [{ role: "assistant", text: "x" }] }, { sessionId: "s1" }, okJson({}));
    await sb.undoLastTurn();
    assert.deepStrictEqual(sb.urls, []);
    assert.deepStrictEqual(sb.historyLoads, []);
  });

  await check("refuses to undo without a session", async () => {
    const sb = makeSandbox({ streaming: false, messages: [{ role: "assistant", text: "x" }] }, { sessionId: null }, okJson({}));
    await sb.undoLastTurn();
    assert.deepStrictEqual(sb.urls, []);
  });

  await check("DELETEs the last message and restores the draft", async () => {
    const sb = makeSandbox({ streaming: false, messages: [{ role: "assistant", text: "x" }] }, { sessionId: "s1" }, okJson({ removed_user_content: "my draft" }));
    await sb.undoLastTurn();
    assert.deepStrictEqual(sb.urls, [["http://localhost:18989/sessions/s1/messages/last", "DELETE"]]);
    assert.strictEqual(sb.els.input.value, "my draft");
    assert.deepStrictEqual(sb.historyLoads, [true]);
  });

  await check("an HTTP failure surfaces in the status bar, no reload", async () => {
    const sb = makeSandbox({ streaming: false, messages: [] }, { sessionId: "s1" }, httpErr(422));
    await sb.undoLastTurn();
    assert.ok(sb.statusMsgs.some((m) => m.includes("422")), "status mentions the code");
    assert.deepStrictEqual(sb.historyLoads, []);
  });

  await check("undo row needs two clicks — first arms, second fires", async () => {
    const sb = makeSandbox({ streaming: false, messages: [{ role: "assistant", text: "x" }] }, { sessionId: "s1" }, okJson({ removed_user_content: null }));
    sb.undoLastTurn = async function () { sb.undoCalls = (sb.undoCalls || 0) + 1; };
    const row = sb.renderUndoRow();
    const btn = row.children[0];
    btn.onclick();
    assert.strictEqual(btn.dataset.confirming, "1", "first click arms the confirm");
    assert.strictEqual(sb.undoCalls, undefined, "no undo on the first click");
    btn.onclick();
    assert.strictEqual(sb.undoCalls, 1, "second click fires the undo");
  });

  await check("message footer wires Copy and Select", async () => {
    const sb = makeSandbox({}, {}, okJson({}));
    const footer = sb.renderMsgActions({ role: "assistant", text: "the reply" });
    assert.strictEqual(footer.className, "asst-footer");
    assert.strictEqual(footer.children.length, 2, "Select + Copy");
    const [select, copy] = footer.children;
    assert.strictEqual(select.textContent, "Selecionar");
    assert.strictEqual(copy.textContent, "Copiar");
    select.onclick();
    assert.strictEqual(sb.selectedText, "the reply", "select opens the picker with the raw text");
    copy.onclick();
    await new Promise((r) => setTimeout(r, 0));
    assert.deepStrictEqual(sb.copied, ["the reply"], "copy writes the raw text");
  });

  process.exitCode = failures ? 1 : 0;
  if (failures) console.log(`\n${failures} failure(s)`);
})();
