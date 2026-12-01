// test_watch_run.mjs — tests for watch_run.mjs. Zero dependencies: node:test + node:assert.
//
// Usage: node test_watch_run.mjs
// Exit: 0 all pass, non-zero on failure.

import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, utimesSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

import { evaluate, readPlanBudgets, render } from "./watch_run.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const WATCH = join(HERE, "watch_run.mjs");

const NOW = 1_800_000_000;

function makeRun({ tasks, plan = null }) {
  const dir = mkdtempSync(join(tmpdir(), "watch-run-"));
  mkdirSync(join(dir, "reports"));
  const ledger = { run: "1201-0001", base: "abc1234", features: [{ id: "F1", tasks }] };
  writeFileSync(join(dir, "ledger.json"), JSON.stringify(ledger));
  if (plan !== null) writeFileSync(join(dir, "plan.tsv"), plan);
  return dir;
}

function task(id, overrides = {}) {
  return {
    id,
    status: "dispatched",
    started: NOW - 120,
    report_file: `/tmp/does-not-matter/${id}.md`,
    ...overrides,
  };
}

function run(dir, args = []) {
  const result = spawnSync(process.execPath, [WATCH, dir, "--now", String(NOW), ...args], { encoding: "utf8" });
  return { code: result.status, out: `${result.stdout}${result.stderr}` };
}

test("task inside budget holds", () => {
  const dir = makeRun({ tasks: [task("F1-E1", { started: NOW - 100, budget_s: 600 })] });
  try {
    const { code, out } = run(dir);
    assert.equal(code, 0, out);
    assert.match(out, /WATCH 1201-0001 HOLD/);
    assert.match(out, /F1-E1 dispatched elapsed=100s budget=600s/);
    assert.match(out, /verdict=OK/);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("task over budget intervenes and names the overrun", () => {
  const dir = makeRun({ tasks: [task("F1-E2", { started: NOW - 900, budget_s: 600 })] });
  try {
    const { code, out } = run(dir);
    assert.equal(code, 0, out);
    assert.match(out, /INTERVENE/);
    assert.match(out, /OVERDUE/);
    const result = evaluate(JSON.parse(readFileSync(join(dir, "ledger.json"), "utf8")), {
      now: NOW,
      staleS: 300,
      budgetS: 900,
      runDir: dir,
    });
    assert.equal(result.tasks[0].overdue_by_s, 300);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("silent report file is stale, fresh report is not", () => {
  const dir = makeRun({
    tasks: [
      task("F1-E3", { started: NOW - 900, report_file: join("REPORTS", "F1-E3.md") }),
      task("F1-E4", { started: NOW - 900, report_file: join("REPORTS", "F1-E4.md") }),
    ],
  });
  try {
    writeFileSync(join(dir, "reports", "F1-E3.md"), "PROGRESS phase=test\n");
    utimesSync(join(dir, "reports", "F1-E3.md"), NOW - 600, NOW - 600);
    writeFileSync(join(dir, "reports", "F1-E4.md"), "PROGRESS phase=test\n");
    utimesSync(join(dir, "reports", "F1-E4.md"), NOW - 30, NOW - 30);

    const ledger = JSON.parse(readFileSync(join(dir, "ledger.json"), "utf8"));
    for (const entry of ledger.features[0].tasks) {
      entry.report_file = join(dir, "reports", `${entry.id}.md`);
    }
    const result = evaluate(ledger, { now: NOW, staleS: 300, budgetS: 3600, runDir: dir });
    assert.equal(result.tasks[0].verdict, "STALE");
    assert.equal(result.tasks[0].report_age_s, 600);
    assert.equal(result.tasks[1].verdict, "OK");
    assert.equal(result.verdict, "INTERVENE");
    assert.match(render(result), /summary: live=2 overdue=0 stalled=1/);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("missing report is flagged after the stale window", () => {
  const dir = makeRun({ tasks: [task("F1-E5", { started: NOW - 700 })] });
  try {
    const ledger = JSON.parse(readFileSync(join(dir, "ledger.json"), "utf8"));
    const result = evaluate(ledger, { now: NOW, staleS: 300, budgetS: 3600, runDir: dir });
    assert.equal(result.tasks[0].verdict, "MISSING");
    assert.equal(result.tasks[0].report_exists, false);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("a steer newer than the last report suppresses STALE, not OVERDUE", () => {
  const dir = makeRun({
    tasks: [
      task("F1-E6", { started: NOW - 500, steers: [{ at: NOW - 60, directive: "narrow scope" }] }),
    ],
  });
  try {
    const ledger = JSON.parse(readFileSync(join(dir, "ledger.json"), "utf8"));
    ledger.features[0].tasks[0].report_file = join(dir, "reports", "F1-E6.md");
    writeFileSync(join(dir, "reports", "F1-E6.md"), "PROGRESS\n");
    utimesSync(join(dir, "reports", "F1-E6.md"), NOW - 400, NOW - 400);
    const result = evaluate(ledger, { now: NOW, staleS: 300, budgetS: 3600, runDir: dir });
    assert.equal(result.tasks[0].verdict, "STEERED");
    assert.equal(result.verdict, "HOLD");

    ledger.features[0].tasks[0].budget_s = 200;
    const overdue = evaluate(ledger, { now: NOW, staleS: 300, budgetS: 3600, runDir: dir });
    assert.match(overdue.tasks[0].verdict, /OVERDUE/);
    assert.equal(overdue.verdict, "INTERVENE");
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("plan.tsv budget overrides the ledger budget", () => {
  const dir = makeRun({
    tasks: [task("F1-E7", { started: NOW - 700, budget_s: 3600 })],
    plan: "F1-E7\t1\tatom\t-\tpl/a.py\t600\n",
  });
  try {
    const budgets = readPlanBudgets(join(dir, "plan.tsv"));
    assert.equal(budgets.get("F1-E7"), 600);
    const ledger = JSON.parse(readFileSync(join(dir, "ledger.json"), "utf8"));
    const result = evaluate(ledger, { now: NOW, staleS: 3600, budgetS: 3600, planBudgets: budgets, runDir: dir });
    assert.equal(result.tasks[0].budget_s, 600);
    assert.match(result.tasks[0].verdict, /OVERDUE/);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("merged and blocked tasks are ignored", () => {
  const dir = makeRun({
    tasks: [
      task("F1-E8", { status: "merged", started: NOW - 9000 }),
      task("F1-E9", { status: "blocked", started: NOW - 9000 }),
    ],
  });
  try {
    const { code, out } = run(dir);
    assert.equal(code, 0, out);
    assert.match(out, /HOLD/);
    assert.match(out, /summary: live=0/);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("--json prints the parsed verdict", () => {
  const dir = makeRun({ tasks: [task("F1-EA", { started: NOW - 10, budget_s: 600 })] });
  try {
    const { code, out } = run(dir, ["--json"]);
    assert.equal(code, 0, out);
    const parsed = JSON.parse(out);
    assert.equal(parsed.verdict, "HOLD");
    assert.equal(parsed.tasks[0].id, "F1-EA");
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("usage errors exit 2", () => {
  const none = spawnSync(process.execPath, [WATCH], { encoding: "utf8" });
  assert.equal(none.status, 2);
  assert.match(`${none.stdout}${none.stderr}`, /exactly one run directory/);

  const bad = spawnSync(process.execPath, [WATCH, "/nonexistent-run"], { encoding: "utf8" });
  assert.equal(bad.status, 2);
  assert.match(`${bad.stdout}${bad.stderr}`, /cannot read/);
});

test("--help exits 0", () => {
  const result = spawnSync(process.execPath, [WATCH, "--help"], { encoding: "utf8" });
  assert.equal(result.status, 0);
  assert.match(result.stdout, /never a subagent transcript/);
});
