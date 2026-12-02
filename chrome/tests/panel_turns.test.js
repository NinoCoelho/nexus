/**
 * Behavioural test for the Chrome panel's turn/bubble sequencing.
 *
 * The functions under test are pulled verbatim out of chrome/panel.js and run
 * in a vm sandbox with the DOM-facing helpers stubbed, so this exercises the
 * shipped source rather than a copy that can drift from it.
 *
 * What it pins down is message ORDER across a stream carrying more than one
 * turn -- the thing that was broken. The server holds /chat/stream open past
 * `done` and closes it on `turn_settled`, so a queued message chains a
 * follow-up turn onto the same connection.
 *
 * There is no build step or test runner for the extension (it is deliberately
 * no-build MV3), so this is a plain node script with no dependencies:
 *
 *     node chrome/tests/panel_turns.test.js chrome
 *
 * Exits non-zero on failure, so it works as a pre-commit or CI gate. The
 * installer excludes this directory from what it copies into the browser.
 */

const fs = require("fs");
const vm = require("vm");
const path = require("path");
const assert = require("assert");

const SRC = fs.readFileSync(path.join(process.argv[2], "panel.js"), "utf8");

/** Pull a top-level `function name(...) {...}` out by brace matching. */
function extract(name) {
  const start = SRC.indexOf("function " + name + "(");
  assert.ok(start >= 0, "function " + name + " not found in panel.js");
  let depth = 0;
  for (let k = SRC.indexOf("{", start); k < SRC.length; k++) {
    if (SRC[k] === "{") depth++;
    else if (SRC[k] === "}") {
      depth--;
      if (depth === 0) return SRC.slice(start, k + 1);
    }
  }
  throw new Error("unbalanced " + name);
}

function makeSandbox() {
  const calls = { setBusy: [], renderAll: 0 };
  const sb = {
    chat: { messages: [], streaming: false, settled: false, queue: [], refs: {} },
    TEAM_MARKER: "<!-- nx:team -->",
    renderAll: function () { calls.renderAll++; },
    renderQueue: function () {},
    setBusy: function (b) { calls.setBusy.push(b); },
    liveUpdate: function () {},
    status: function () {},
    attachToken: 0,
    calls: calls,
  };
  vm.createContext(sb);
  ["turnSink", "applyTurnStarted", "handleEvent", "onQueueEvent"].forEach(function (fn) {
    vm.runInContext(extract(fn), sb);
  });
  return sb;
}

/** Compact transcript view: role:text, with a live assistant marked by *. */
function shape(msgs) {
  return msgs.map(function (m) {
    return m.role === "assistant"
      ? "asst(" + m.text + ")" + (m.streaming ? "*" : "")
      : m.role + ":" + m.text;
  });
}

/** Start a sandbox mid-send: the local user+assistant pair already pushed. */
function sending(sb, text) {
  sb.chat.messages.push({ role: "user", text: text });
  const asst = { role: "assistant", text: "", thinking: "", tools: [], streaming: true };
  sb.chat.messages.push(asst);
  sb.chat.streaming = true;
  return sb.turnSink(asst);
}

let failures = 0;
function check(name, got, want) {
  const g = JSON.stringify(got);
  const w = JSON.stringify(want);
  if (g === w) {
    console.log("  PASS  " + name);
    return;
  }
  failures++;
  console.log("  FAIL  " + name + "\n          got  " + g + "\n          want " + w);
}

// 1 - a single plain turn
{
  const sb = makeSandbox();
  const sink = sending(sb, "hello");
  sb.handleEvent(sink, "turn_started", { message: "hello", origin: "web" });
  check("1a single turn: turn_started does not duplicate our echoed message",
    shape(sb.chat.messages), ["user:hello", "asst()*"]);
  sb.handleEvent(sink, "delta", { text: "hi there" });
  sb.handleEvent(sink, "done", { reply: "hi there" });
  check("1b single turn: done settles the bubble",
    shape(sb.chat.messages), ["user:hello", "asst(hi there)"]);
  sb.handleEvent(sink, "turn_settled", {});
  check("1c single turn: turn_settled stops the chain poll", sb.chat.settled, true);
}

// 2 - a queued message that CHAINS a follow-up turn (the regression)
{
  const sb = makeSandbox();
  const sink = sending(sb, "first");
  sb.handleEvent(sink, "turn_started", { message: "first", origin: "web" });
  sb.handleEvent(sink, "delta", { text: "reply one" });
  sb.onQueueEvent("user_enqueued", { qid: "q1", text: "second" });
  // Turn 1 finishes. The stream stays OPEN.
  sb.handleEvent(sink, "done", { reply: "reply one" });
  // Runner chains: injection notice on the events channel, turn_started on
  // the stream we are still reading.
  sb.onQueueEvent("user_injected", { qid: "q1", text: "second" });
  sb.handleEvent(sink, "turn_started", { message: "second", origin: "web" });
  check("2a chained turn: queued message lands AFTER the first reply",
    shape(sb.chat.messages),
    ["user:first", "asst(reply one)", "user:second", "asst()*"]);
  sb.handleEvent(sink, "delta", { text: "reply two" });
  check("2b chained turn: second reply goes to the NEW bubble, not the first",
    shape(sb.chat.messages),
    ["user:first", "asst(reply one)", "user:second", "asst(reply two)*"]);
  sb.handleEvent(sink, "done", { reply: "reply two" });
  sb.handleEvent(sink, "turn_settled", {});
  check("2c chained turn: 4 messages, no empty bubble left behind",
    sb.chat.messages.length, 4);
  check("2d chained turn: queue chip was consumed", sb.chat.queue.length, 0);
}

// 3 - mid-turn injection at a tool boundary (no new turn)
{
  const sb = makeSandbox();
  const sink = sending(sb, "first");
  sb.handleEvent(sink, "turn_started", { message: "first", origin: "web" });
  sb.handleEvent(sink, "delta", { text: "working" });
  // Injected mid-turn: no `done`, so the bubble is still live.
  sb.onQueueEvent("user_injected", { qid: "q1", text: "also this" });
  check("3a mid-turn injection: slots BEFORE the still-streaming reply",
    shape(sb.chat.messages),
    ["user:first", "user:also this", "asst(working)*"]);
  check("3b mid-turn injection: no second assistant bubble",
    sb.chat.messages.filter(function (m) { return m.role === "assistant"; }).length, 1);
}

// 4 - a turn this panel did not start (Telegram / a schedule / coordinator)
{
  const sb = makeSandbox();
  const sink = sb.turnSink(null);
  sb.handleEvent(sink, "turn_started", { message: "from phone", origin: "telegram" });
  check("4a foreign turn: renders the user message and a fresh bubble",
    shape(sb.chat.messages), ["user:from phone", "asst()*"]);
  check("4b foreign turn: tagged with its origin",
    sb.chat.messages[0].origin, "telegram");
  sb.handleEvent(sink, "delta", { text: "answer" });
  check("4c foreign turn: deltas reach the new bubble",
    sb.chat.messages[1].text, "answer");
  check("4d foreign turn: busy state is armed", sb.calls.setBusy, [true]);
}

// 5 - team round pass, which arrives on both channels
{
  const sb = makeSandbox();
  const sink = sending(sb, "team q");
  sb.handleEvent(sink, "turn_started", { message: "team q" });
  sb.handleEvent(sink, "done", { reply: "lead says" });
  sb.onQueueEvent("user_injected", { qid: "q2", text: "<!-- nx:team -->@bob" });
  sb.handleEvent(sink, "turn_started", { message: "@bob", team_pass: "@bob" });
  check("5a team pass: one chip, not two, plus a bubble for the next bot",
    shape(sb.chat.messages),
    ["user:team q", "asst(lead says)", "pass:@bob", "asst()*"]);
  sb.handleEvent(sink, "team_cascade_capped", { max: 6 });
  check("5b cascade cap is surfaced instead of swallowed",
    shape(sb.chat.messages).slice(-1),
    ["info:team cascade stopped at the 6-pass cap"]);
}

// 6 - guards
{
  const sb = makeSandbox();
  const sink = sb.turnSink(null);
  sb.handleEvent(sink, "delta", { text: "orphan" });
  check("6a delta with no bubble is ignored, not fatal", sb.chat.messages.length, 0);
  sb.handleEvent(sink, "turn_started", { message: "" });
  check("6b empty turn_started is ignored", sb.chat.messages.length, 0);
}

console.log(failures === 0 ? "\nALL PASS" : "\n" + failures + " FAILURE(S)");
process.exit(failures === 0 ? 0 : 1);
