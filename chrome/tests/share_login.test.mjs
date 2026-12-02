/**
 * Behavioural test for the panel's "Share a login with Nexus" dialog --
 * specifically the filter and the bulk toggle.
 *
 * The real chrome/bots-ui.js module is imported and driven against a minimal
 * DOM stub, so this exercises the shipped source rather than a copy.
 *
 * What it pins down (all of it easy to get subtly wrong):
 *   - selection lives outside the DOM, so filtering the list cannot silently
 *     drop a site the user already ticked -- this dialog moves real cookies,
 *     so sharing a site the user cannot see is the failure that matters;
 *   - "Select all" is scoped to what the filter shows, and its label says so,
 *     so a filtered select-all can never read as global;
 *   - the toggle flips to clear once everything visible is picked;
 *   - the payload is ordered like the list (biggest first, current host
 *     pinned by the caller), not by click order.
 *
 * No build step, no test runner, no dependencies:
 *
 *     node chrome/tests/share_login.test.mjs chrome
 */

import assert from "node:assert";
import path from "node:path";
import { pathToFileURL } from "node:url";

// ── Minimal DOM ──────────────────────────────────────────────────────────
// Only what bots-ui.js touches. Nodes are plain objects with a children
// array; `replaceChildren` and `remove` matter because the dialog re-renders
// its list on every change.

function makeNode(tag) {
  const node = {
    tagName: String(tag).toUpperCase(),
    className: "",
    textContent: "",
    children: [],
    parent: null,
    style: {},
    hidden: false,
    disabled: false,
    checked: false,
    value: "",
    type: "",
    placeholder: "",
    rows: 0,
    listeners: {},
    classList: {
      add(c) { node.className = (node.className + " " + c).trim(); },
    },
    appendChild(child) {
      if (child && child.__frag) {
        for (const c of child.children) node.appendChild(c);
        return child;
      }
      child.parent = node;
      node.children.push(child);
      return child;
    },
    replaceChildren(...next) {
      node.children = [];
      for (const c of next) node.appendChild(c);
    },
    remove() {
      if (node.parent) {
        const i = node.parent.children.indexOf(node);
        if (i >= 0) node.parent.children.splice(i, 1);
        node.parent = null;
      }
    },
    addEventListener(ev, fn) {
      (node.listeners[ev] = node.listeners[ev] || []).push(fn);
    },
    removeEventListener() {},
    focus() {},
    /** Fire both the on<ev> property and any addEventListener handlers. */
    fire(ev, arg) {
      const prop = node["on" + ev];
      if (typeof prop === "function") prop(arg);
      for (const fn of node.listeners[ev] || []) fn(arg);
    },
  };
  return node;
}

const body = makeNode("body");
globalThis.document = {
  body,
  createElement: makeNode,
  createDocumentFragment: () => Object.assign(makeNode("frag"), { __frag: true }),
  addEventListener() {},
  removeEventListener() {},
};

// ── Tree helpers ─────────────────────────────────────────────────────────

function walk(node, out = []) {
  out.push(node);
  for (const c of node.children) walk(c, out);
  return out;
}
const byClass = (root, cls) =>
  walk(root).filter((n) => n.className.split(/\s+/).includes(cls));
const one = (root, cls) => {
  const hits = byClass(root, cls);
  assert.strictEqual(hits.length, 1, `expected exactly one .${cls}, got ${hits.length}`);
  return hits[0];
};

// ── Fixture ──────────────────────────────────────────────────────────────

const DOMAINS = [
  { domain: "github.com", count: 12 },
  { domain: "google.com", count: 40 },
  { domain: "mail.google.com", count: 9 },
  { domain: "example.org", count: 3 },
];

const src = pathToFileURL(path.join(process.argv[2], "bots-ui.js")).href;
const { openShareLoginDialog } = await import(src);

/** Open the dialog and hand back handles onto the live tree. */
function open(opts = {}) {
  body.children = [];
  let shared = null;
  openShareLoginDialog({
    domains: opts.domains === undefined ? DOMAINS : opts.domains,
    currentHost: opts.currentHost === undefined ? "github.com" : opts.currentHost,
    onShare: (chosen) => { shared = chosen; },
  });
  const back = body.children[body.children.length - 1];
  const dlg = back.children[0];
  const api = {
    dlg,
    filter: one(dlg, "nx-menu-search"),
    toggle: one(dlg, "nx-link-btn"),
    count: one(dlg, "nx-dlg-tools").children[1],
    list: one(dlg, "nx-dlg-members"),
    err: one(dlg, "nx-dlg-err"),
    share: walk(dlg).find((n) => n.className === "nx-primary"),
    rows: () => byClass(dlg, "nx-check"),
    /** Visible domains, in render order. */
    shown: () => api.rows().map((r) => one(r, "nx-dlg-domain").textContent),
    /** Domains whose checkbox is ticked, in render order. */
    ticked: () =>
      api.rows()
        .filter((r) => r.children[0].checked)
        .map((r) => one(r, "nx-dlg-domain").textContent),
    type: (q) => { api.filter.value = q; api.filter.fire("input"); },
    tick: (domain) => {
      const row = api.rows().find((r) => one(r, "nx-dlg-domain").textContent === domain);
      assert.ok(row, `no visible row for ${domain}`);
      row.children[0].checked = !row.children[0].checked;
      row.children[0].fire("change");
    },
    shared: () => shared,
  };
  return api;
}

// ── Cases ────────────────────────────────────────────────────────────────

let failures = 0;
function check(name, fn) {
  try {
    fn();
    console.log("  ok   " + name);
  } catch (err) {
    failures++;
    console.log("  FAIL " + name + "\n       " + (err && err.message));
  }
}

console.log("openShareLoginDialog");

check("opens with only the current host picked", () => {
  const d = open();
  assert.deepStrictEqual(d.shown(), DOMAINS.map((x) => x.domain));
  assert.deepStrictEqual(d.ticked(), ["github.com"]);
  assert.strictEqual(d.count.textContent, "1 selected");
  assert.strictEqual(d.toggle.textContent, "Select all 4");
});

check("picks nothing when the current host has no cookies here", () => {
  const d = open({ currentHost: "intranet.local" });
  assert.deepStrictEqual(d.ticked(), []);
  assert.strictEqual(d.count.textContent, "none selected");
});

check("the filter narrows the list and the toggle label names the scope", () => {
  const d = open();
  d.type("google");
  assert.deepStrictEqual(d.shown(), ["google.com", "mail.google.com"]);
  assert.strictEqual(d.toggle.textContent, "Select all 2 matches");
});

check("singular wording for a single match", () => {
  const d = open();
  d.type("example");
  assert.strictEqual(d.toggle.textContent, "Select all 1 match");
});

check("select-all applies to the filtered rows only", () => {
  const d = open();
  d.type("google");
  d.toggle.fire("click");
  assert.deepStrictEqual(d.ticked(), ["google.com", "mail.google.com"]);
  // github.com was already picked and is filtered out -- still counted.
  assert.strictEqual(d.count.textContent, "3 selected");
  assert.strictEqual(d.toggle.textContent, "Clear 2 matches");
});

check("a filtered-out selection survives clearing the filter", () => {
  const d = open();
  d.type("google");
  d.toggle.fire("click");
  d.type("");
  assert.deepStrictEqual(d.ticked(), ["github.com", "google.com", "mail.google.com"]);
  // Not everything is picked, so the toggle still offers select-all.
  assert.strictEqual(d.toggle.textContent, "Select all 4");
});

check("select-all then toggle again clears everything", () => {
  const d = open();
  d.toggle.fire("click");
  assert.strictEqual(d.count.textContent, "4 selected");
  assert.strictEqual(d.toggle.textContent, "Select none");
  d.toggle.fire("click");
  assert.deepStrictEqual(d.ticked(), []);
  assert.strictEqual(d.count.textContent, "none selected");
});

check("ticking a row updates the count and the toggle", () => {
  const d = open();
  d.tick("example.org");
  assert.strictEqual(d.count.textContent, "2 selected");
  d.tick("github.com");
  assert.deepStrictEqual(d.ticked(), ["example.org"]);
  assert.strictEqual(d.count.textContent, "1 selected");
});

check("sharing nothing refuses instead of sending an empty list", () => {
  const d = open();
  d.tick("github.com"); // untick the only pick
  d.share.fire("click");
  assert.strictEqual(d.shared(), null);
  assert.strictEqual(d.err.hidden, false);
  assert.match(d.err.textContent, /at least one/i);
});

check("the payload is ordered like the list, not by click order", () => {
  const d = open();
  d.tick("example.org");    // clicked first, listed last
  d.tick("google.com");
  d.share.fire("click");
  assert.deepStrictEqual(d.shared(), ["github.com", "google.com", "example.org"]);
});

check("an empty filter result says so and disables the toggle", () => {
  const d = open();
  d.type("nope");
  assert.deepStrictEqual(d.shown(), []);
  assert.strictEqual(d.toggle.disabled, true);
  assert.match(d.list.children[0].textContent, /No site matches "nope"/);
});

check("no cookies at all is reported, with the toggle inert", () => {
  const d = open({ domains: [] });
  assert.deepStrictEqual(d.shown(), []);
  assert.strictEqual(d.toggle.disabled, true);
  assert.match(d.list.children[0].textContent, /No cookies found/);
});

console.log(failures === 0 ? "\nall passed" : "\n" + failures + " failed");
process.exit(failures === 0 ? 0 : 1);
