#!/usr/bin/env node
// watch_run.mjs — decide whether an in-flight /parallel executor needs intervention.
//
// Usage: node watch_run.mjs <run-dir|ledger.json> [options]
//
//   --plan <plan.tsv>   optional; per-task budget_s (6th field) overrides the ledger value
//   --now <epoch_s>     evaluate as of this instant (default: current time); for tests
//   --stale-s <n>       report-file silence that counts as stalled (default 300)
//   --budget-s <n>      default per-task budget when neither plan nor ledger sets one (default 900)
//   --json              machine-readable output
//
// It reads ONLY the ledger and the mtime/size of each task's report file. It never opens a
// subagent transcript, which is the point: the master decides to steer from bounded state on
// disk, not by absorbing a child's context.
//
// Verdict per dispatched/reported task:
//   OVERDUE  elapsed > budget
//   STALE    elapsed > stale_s and the report file has not changed for stale_s
//   MISSING  no report file exists yet and elapsed > stale_s
//   OK       none of the above
//
// Run verdict: INTERVENE when any task is OVERDUE, or STALE/MISSING after today's steer, else
// HOLD. Exit 0 for either verdict; 2 for usage/read errors.

import { readFileSync, statSync } from "node:fs";
import { basename, dirname, isAbsolute, join, resolve } from "node:path";

const DEFAULT_STALE_S = 300;
const DEFAULT_BUDGET_S = 900;
const LIVE = new Set(["dispatched", "reported", "steered"]);

function usage() {
  return `watch_run — flag slow or stalled /parallel executors

Usage: node watch_run.mjs <run-dir|ledger.json> [--plan <plan.tsv>] [--now <epoch_s>]
                            [--stale-s <n>] [--budget-s <n>] [--json]

Reads the ledger and report-file mtimes only; never a subagent transcript.`;
}

export function parseArgs(argv) {
  const opts = { plan: null, now: null, staleS: DEFAULT_STALE_S, budgetS: DEFAULT_BUDGET_S, json: false };
  const rest = [];
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "-h" || arg === "--help") return { help: true };
    if (arg === "--json") {
      opts.json = true;
    } else if (arg === "--plan" || arg === "--now" || arg === "--stale-s" || arg === "--budget-s") {
      const value = argv[i + 1];
      if (value === undefined) return { error: `${arg} needs a value` };
      i += 1;
      if (arg === "--plan") opts.plan = value;
      else if (arg === "--now") opts.now = Number(value);
      else if (arg === "--stale-s") opts.staleS = Number(value);
      else opts.budgetS = Number(value);
    } else if (arg.startsWith("-")) {
      return { error: `unknown option ${arg}` };
    } else {
      rest.push(arg);
    }
  }
  if (rest.length !== 1) return { error: "exactly one run directory or ledger.json is required" };
  if (opts.now !== null && !Number.isFinite(opts.now)) return { error: "--now must be epoch seconds" };
  if (!Number.isFinite(opts.staleS) || opts.staleS <= 0) return { error: "--stale-s must be > 0" };
  if (!Number.isInteger(opts.budgetS) || opts.budgetS < 60) return { error: "--budget-s must be an integer >= 60" };
  opts.target = rest[0];
  return opts;
}

export function resolveLedger(target) {
  const absolute = resolve(target);
  const looksDir = !absolute.endsWith(".json");
  const ledgerPath = looksDir ? join(absolute, "ledger.json") : absolute;
  const runDir = looksDir ? absolute : dirname(absolute);
  return { ledgerPath, runDir };
}

// plan.tsv: id <TAB> wave <TAB> kind <TAB> imports <TAB> write_set [<TAB> budget_s]
export function readPlanBudgets(path) {
  const budgets = new Map();
  const text = readFileSync(path, "utf8").replace(/^\uFEFF/, "");
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    const fields = line.split("\t").map((field) => field.trim());
    if (fields.length < 5) continue;
    const budget = Number(fields[5] ?? "");
    if (fields[0] && Number.isInteger(budget) && budget >= 60) budgets.set(fields[0], budget);
  }
  return budgets;
}

function reportState(path, now, staleS) {
  try {
    const stat = statSync(path);
    const ageS = Math.max(0, now - stat.mtimeMs / 1000);
    return { exists: true, mtime_age_s: Math.floor(ageS), bytes: stat.size, silent: ageS > staleS };
  } catch {
    return { exists: false, mtime_age_s: null, bytes: 0, silent: true };
  }
}

export function evaluate(ledger, { now, staleS, budgetS, planBudgets = new Map(), runDir }) {
  const tasks = [];
  for (const feature of ledger.features ?? []) {
    for (const task of feature.tasks ?? []) {
      if (!LIVE.has(task.status)) continue;
      const started = Number(task.started ?? 0);
      const elapsedS = started > 0 ? Math.max(0, Math.floor(now - started)) : 0;
      const budget = Number(planBudgets.get(task.id) ?? task.budget_s ?? budgetS);
      const declared = task.report_file ?? join("reports", `${task.id}.md`);
      const reportPath = isAbsolute(declared) ? declared : join(runDir, declared);
      const report = reportState(reportPath, now, staleS);
      const flags = [];
      if (started > 0 && elapsedS > budget) flags.push("OVERDUE");
      if (elapsedS > staleS) {
        if (!report.exists) flags.push("MISSING");
        else if (report.silent) flags.push("STALE");
      }
      const steeredSinceStall =
        Array.isArray(task.steers) && report.mtime_age_s !== null
          ? task.steers.some((steer) => Number(steer.at ?? 0) > now - report.mtime_age_s)
          : false;
      let verdict = flags.length === 0 ? "OK" : flags.join("+");
      if (steeredSinceStall && !flags.includes("OVERDUE")) verdict = "STEERED";
      tasks.push({
        id: task.id,
        feature: feature.id,
        status: task.status,
        model: task.model ?? null,
        attempt: task.attempt ?? 1,
        steers: Array.isArray(task.steers) ? task.steers.length : 0,
        elapsed_s: elapsedS,
        budget_s: budget,
        overdue_by_s: Math.max(0, elapsedS - budget),
        report_file: reportPath,
        report_exists: report.exists,
        report_age_s: report.mtime_age_s,
        verdict,
      });
    }
  }
  const intervene = tasks.some((task) => task.verdict !== "OK" && task.verdict !== "STEERED");
  return { run: ledger.run ?? null, base: ledger.base ?? null, now, verdict: intervene ? "INTERVENE" : "HOLD", tasks };
}

export function render(result) {
  const lines = [`WATCH ${result.run ?? "?"} ${result.verdict}`];
  for (const task of result.tasks) {
    lines.push(
      `${task.id} ${task.status} elapsed=${task.elapsed_s}s budget=${task.budget_s}s ` +
        `report=${task.report_exists ? `${task.report_age_s}s` : "missing"} verdict=${task.verdict}`
    );
  }
  const overdue = result.tasks.filter((task) => task.verdict.includes("OVERDUE")).length;
  const stalled = result.tasks.filter((task) => /STALE|MISSING/.test(task.verdict)).length;
  lines.push(`summary: live=${result.tasks.length} overdue=${overdue} stalled=${stalled}`);
  return `${lines.join("\n")}\n`;
}

export function main(argv) {
  const opts = parseArgs(argv);
  if (opts.help) {
    process.stdout.write(`${usage()}\n`);
    return 0;
  }
  if (opts.error) {
    process.stderr.write(`watch_run: ${opts.error}\n`);
    return 2;
  }
  const { ledgerPath, runDir } = resolveLedger(opts.target);
  let ledger;
  try {
    ledger = JSON.parse(readFileSync(ledgerPath, "utf8"));
  } catch (error) {
    process.stderr.write(`watch_run: cannot read ${ledgerPath}: ${error.message}\n`);
    return 2;
  }
  let planBudgets = new Map();
  if (opts.plan) {
    try {
      planBudgets = readPlanBudgets(opts.plan);
    } catch (error) {
      process.stderr.write(`watch_run: cannot read ${opts.plan}: ${error.message}\n`);
      return 2;
    }
  }
  const now = opts.now ?? Date.now() / 1000;
  const result = evaluate(ledger, { now, staleS: opts.staleS, budgetS: opts.budgetS, planBudgets, runDir });
  process.stdout.write(opts.json ? `${JSON.stringify(result, null, 2)}\n` : render(result));
  return 0;
}

const invokedDirectly =
  process.argv[1] && basename(process.argv[1]) === "watch_run.mjs";
if (invokedDirectly) {
  process.exitCode = main(process.argv.slice(2));
}
