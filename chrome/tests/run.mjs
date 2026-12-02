#!/usr/bin/env node
/**
 * Runs every test in this directory, plus `node --check` over each shipped
 * script.
 *
 * The extension is deliberately no-build MV3 -- no bundler, no package.json,
 * no test runner -- so there was no single command to check it and the tests
 * were three things you had to remember to invoke. From the repo root:
 *
 *     node chrome/tests/run.mjs
 *
 * Exits non-zero if anything fails, so it works as a pre-commit or CI gate.
 * `chrome_install.py` excludes this directory from what it copies into the
 * browser, so none of it ships.
 */

import { readdirSync } from "node:fs";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CHROME = path.dirname(HERE);

function run(label, args) {
  const r = spawnSync(process.execPath, args, { stdio: "inherit" });
  const ok = r.status === 0;
  console.log(ok ? `\n--- PASS ${label}\n` : `\n--- FAIL ${label}\n`);
  return ok;
}

let ok = true;

// 1. Every shipped script parses. Cheap, and it catches the edit that a
//    behavioural test would never reach because the file no longer loads.
const scripts = readdirSync(CHROME).filter((f) => f.endsWith(".js"));
for (const f of scripts) {
  const r = spawnSync(process.execPath, ["--check", path.join(CHROME, f)], {
    encoding: "utf8",
  });
  if (r.status !== 0) {
    console.log(`syntax: FAIL ${f}\n${r.stderr}`);
    ok = false;
  }
}
console.log(`syntax: checked ${scripts.length} scripts${ok ? " -- all parse" : ""}`);

// 2. The behavioural tests. Each takes the chrome/ directory as argv[2] so it
//    reads the shipped source rather than a copy.
const tests = readdirSync(HERE)
  .filter((f) => /\.test\.(js|mjs)$/.test(f))
  .sort();
for (const f of tests) {
  if (!run(f, [path.join(HERE, f), CHROME])) ok = false;
}
console.log(`${tests.length} test files, ${ok ? "all passed" : "FAILURES ABOVE"}`);

process.exit(ok ? 0 : 1);
