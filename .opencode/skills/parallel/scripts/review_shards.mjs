#!/usr/bin/env node
// review_shards.mjs — partition a diff into review shards and route findings.
//
// Usage:
//   node review_shards.mjs plan --plan <plan.tsv> [--max-files N]
//                               [--semantics <substring>]... [--include-docs] [--json]
//   node review_shards.mjs findings <findings.jsonl> [--json]
//
// `plan` reads the /parallel plan.tsv (id, wave, kind, imports, write_set) and emits
// review shards: one semantics shard for registrations/contracts, one docs shard
// (unless --include-docs), and one shard per feature, split at --max-files.
//
// `findings` validates the reviewer's JSONL (one object per line), rejects a
// blocker/major without an acceptance check, dedupes by path:line, and prints the
// per-shard routing the master uses to spawn fix atoms immediately.
//
// Exit: 0 success, 2 usage or malformed input. Zero dependencies.

import { readFileSync } from "node:fs";

const SEVERITIES = new Set(["blocker", "major", "minor", "nit"]);
const DEFAULT_MAX_FILES = 8;
const GLOB_DOC = /\.(md|mdx|rst|txt)$/i;
const DEFAULT_SEMANTICS = /(preregistration|contracts?).*\.(json|py)$/i;

function usage() {
  return `review_shards — shard a review and route its findings

Usage:
  node review_shards.mjs plan --plan <plan.tsv> [--max-files N]
                              [--semantics <substring>]... [--include-docs] [--json]
  node review_shards.mjs findings <findings.jsonl> [--json]

plan shards: semantics registrations/contracts, docs, then one shard per feature.
findings validates, dedupes by path:line, and prints per-shard routing.`;
}

function fail(message) {
  process.stderr.write(`review_shards: ${message}\n`);
  process.exitCode = 2;
}

export function isDoc(path) {
  return GLOB_DOC.test(String(path).trim().replace(/\\/g, "/"));
}

export function featureOf(taskId) {
  const index = String(taskId).indexOf("-");
  return index > 0 ? String(taskId).slice(0, index) : String(taskId);
}

export function readPlan(text) {
  const tasks = [];
  for (const raw of String(text).replace(/^\uFEFF/, "").split(/\r?\n/)) {
    if (!raw.trim() || raw.trim().startsWith("#")) continue;
    const fields = raw.split("\t").map((field) => field.trim());
    if (fields.length < 5) throw new Error(`plan line needs 5 fields: ${raw}`);
    const [id, wave, kind, imports, writeRaw] = fields;
    if (!id) throw new Error(`plan line has an empty id: ${raw}`);
    const files = writeRaw
      .split(/\s+/)
      .filter(Boolean)
      .map((path) => path.split("#")[0])
      .filter(Boolean);
    tasks.push({ id, wave: Number(wave), kind, imports, files });
  }
  if (tasks.length === 0) throw new Error("plan has no tasks");
  return tasks;
}

function chunk(values, size) {
  const out = [];
  for (let index = 0; index < values.length; index += size) out.push(values.slice(index, index + size));
  return out;
}

export function buildShards(tasks, options = {}) {
  const maxFiles = options.maxFiles ?? DEFAULT_MAX_FILES;
  const includeDocs = options.includeDocs ?? false;
  const semanticsNeedles = options.semantics ?? [];
  if (!Number.isInteger(maxFiles) || maxFiles < 1) throw new Error("--max-files must be an integer >= 1");

  const semantics = [];
  const docs = [];
  const byFeature = new Map();
  const owners = new Map(); // file -> task ids
  for (const task of tasks) {
    for (const file of task.files) {
      const list = owners.get(file) ?? [];
      list.push(task.id);
      owners.set(file, list);
      const isSemantics =
        DEFAULT_SEMANTICS.test(file) || semanticsNeedles.some((needle) => file.includes(needle));
      if (isSemantics) semantics.push(file);
      else if (!includeDocs && isDoc(file)) docs.push(file);
      else {
        const feature = featureOf(task.id);
        const listForFeature = byFeature.get(feature) ?? [];
        listForFeature.push(file);
        byFeature.set(feature, listForFeature);
      }
    }
  }

  const shards = [];
  const push = (id, kind, files) => {
    const unique = [...new Set(files)].sort();
    if (unique.length === 0) return;
    const taskIds = [...new Set(unique.flatMap((file) => owners.get(file) ?? []))].sort();
    shards.push({ id, kind, files: unique, tasks: taskIds });
  };
  push("semantics", "semantics", semantics);
  push("docs", "docs", docs);
  for (const [feature, files] of [...byFeature.entries()].sort(([a], [b]) => a.localeCompare(b))) {
    const groups = chunk([...new Set(files)].sort(), maxFiles);
    groups.forEach((group, index) => push(index === 0 ? feature : `${feature}-${index + 1}`, "feature", group));
  }
  return shards;
}

export function renderShards(shards) {
  const lines = ["# shard\tkind\tfiles\ttasks"];
  for (const shard of shards) {
    lines.push(`${shard.id}\t${shard.kind}\t${shard.files.join(" ")}\t${shard.tasks.join(",")}`);
  }
  return `${lines.join("\n")}\n`;
}

export function parseFindings(text) {
  const findings = [];
  const seen = new Set();
  const byLocation = new Map();
  for (const [index, raw] of String(text).replace(/^\uFEFF/, "").split(/\r?\n/).entries()) {
    if (!raw.trim()) continue;
    let item;
    try {
      item = JSON.parse(raw);
    } catch (error) {
      throw new Error(`line ${index + 1}: not valid JSON: ${error.message}`);
    }
    if (!item || typeof item !== "object" || Array.isArray(item)) {
      throw new Error(`line ${index + 1}: finding must be an object`);
    }
    const id = String(item.id ?? "").trim();
    if (!id) throw new Error(`line ${index + 1}: missing id`);
    if (seen.has(id)) throw new Error(`line ${index + 1}: duplicate id ${id}`);
    seen.add(id);
    const severity = String(item.severity ?? "").trim();
    if (!SEVERITIES.has(severity)) {
      throw new Error(`line ${index + 1}: severity must be blocker|major|minor|nit`);
    }
    const path = String(item.path ?? "").trim();
    if (!path) throw new Error(`line ${index + 1}: missing path`);
    const line = item.line === undefined || item.line === null ? "" : String(item.line).trim();
    if (!line) throw new Error(`line ${index + 1}: missing line`);
    const summary = String(item.summary ?? "").trim();
    if (!summary) throw new Error(`line ${index + 1}: missing summary`);
    const acceptance = String(item.acceptance ?? "").trim();
    if ((severity === "blocker" || severity === "major") && !acceptance) {
      throw new Error(`line ${index + 1}: ${severity} needs an acceptance check`);
    }
    const shard = String(item.shard ?? "").trim();
    if (!shard) throw new Error(`line ${index + 1}: missing shard`);

    const location = `${path}:${line}`;
    const duplicate = byLocation.get(location);
    if (duplicate) {
      duplicate.duplicates = [...(duplicate.duplicates ?? []), id];
      continue;
    }
    const finding = {
      id,
      shard,
      severity,
      path,
      line,
      summary,
      acceptance,
      duplicates: [],
    };
    byLocation.set(location, finding);
    findings.push(finding);
  }
  return findings;
}

export function routeFindings(findings) {
  const routes = new Map();
  for (const finding of findings) {
    const bucket = routes.get(finding.shard) ?? { shard: finding.shard, blocker: [], major: [], minor: [], nit: [] };
    bucket[finding.severity].push(finding.id);
    routes.set(finding.shard, bucket);
  }
  return [...routes.values()].sort((a, b) => a.shard.localeCompare(b.shard));
}

export function renderFindings(findings, routes) {
  const count = (severity) => findings.filter((finding) => finding.severity === severity).length;
  const duplicates = findings.reduce((total, finding) => total + finding.duplicates.length, 0);
  const lines = [
    `ok: ${findings.length} finding(s), ${count("blocker")} blocker, ${count("major")} major, ` +
      `${count("minor")} minor, ${count("nit")} nit, ${duplicates} duplicate(s)`,
  ];
  for (const route of routes) {
    const auto = [...route.blocker, ...route.major];
    const later = [...route.minor, ...route.nit];
    if (auto.length) lines.push(`ROUTE ${route.shard} fix-now: ${auto.join(" ")}`);
    if (later.length) lines.push(`ROUTE ${route.shard} batch: ${later.join(" ")}`);
  }
  return `${lines.join("\n")}\n`;
}

function parseArgs(argv) {
  if (argv.length === 0) return { error: "a subcommand is required" };
  const command = argv[0];
  if (!["plan", "findings"].includes(command)) return { error: `unknown subcommand ${command}` };
  const options = { command, file: null, json: false, maxFiles: DEFAULT_MAX_FILES, semantics: [], includeDocs: false, positional: [] };
  for (let index = 1; index < argv.length; index += 1) {
    const arg = argv[index];
    if (arg === "-h" || arg === "--help") return { help: true };
    if (arg === "--json") options.json = true;
    else if (arg === "--include-docs") options.includeDocs = true;
    else if (arg === "--plan" || arg === "--max-files" || arg === "--semantics") {
      const value = argv[index + 1];
      if (value === undefined) return { error: `${arg} needs a value` };
      index += 1;
      if (arg === "--plan") options.file = value;
      else if (arg === "--max-files") options.maxFiles = Number(value);
      else options.semantics.push(value);
    } else if (arg.startsWith("-")) return { error: `unknown option ${arg}` };
    else options.positional.push(arg);
  }
  if (command === "plan" && !options.file && options.positional.length === 1) options.file = options.positional[0];
  if (command === "findings" && !options.file && options.positional.length === 1) options.file = options.positional[0];
  if (!options.file) return { error: "an input file is required" };
  return options;
}

export function main(argv) {
  const options = parseArgs(argv);
  if (options.help) {
    process.stdout.write(`${usage()}\n`);
    return 0;
  }
  if (options.error) {
    fail(options.error);
    return 2;
  }
  let text;
  try {
    text = readFileSync(options.file, "utf8");
  } catch (error) {
    fail(`cannot read ${options.file}: ${error.message}`);
    return 2;
  }
  try {
    if (options.command === "plan") {
      const shards = buildShards(readPlan(text), options);
      if (shards.length === 0) throw new Error("no review shards: the plan has no write sets");
      process.stdout.write(options.json ? `${JSON.stringify({ schema: "review_shards_v1", shards }, null, 2)}\n` : renderShards(shards));
    } else {
      const findings = parseFindings(text);
      const routes = routeFindings(findings);
      process.stdout.write(options.json ? `${JSON.stringify({ schema: "review_findings_v1", findings, routes }, null, 2)}\n` : renderFindings(findings, routes));
    }
  } catch (error) {
    fail(error.message);
    return 2;
  }
  return 0;
}

if (import.meta.url === `file://${process.argv[1]}`) {
  process.exitCode = main(process.argv.slice(2));
}
