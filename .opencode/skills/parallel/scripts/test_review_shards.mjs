// test_review_shards.mjs — tests for review_shards.mjs. Zero dependencies: node:test + node:assert.
//
// Usage: node test_review_shards.mjs
// Exit: 0 all pass, non-zero on failure.

import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

import {
  buildShards,
  parseFindings,
  readPlan,
  renderFindings,
  renderShards,
  routeFindings,
} from "./review_shards.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const TOOL = join(HERE, "review_shards.mjs");

const PLAN = [
  "# id\twave\tkind\timports\twrite_set\tbudget_s",
  "F1-REG\t1\tatom\t-\tbackend/a.py tests/a_test.py\t600",
  "F1-LIB\t2\tatom\tF1-REG\tbackend/b.py tests/b_test.py\t600",
  "F2-E1\t1\tatom\t-\tbackend/c.py docs/copy_trade_preregistration.json\t600",
  "F2-DOC\t1\tdocs\t-\tdocs/readme.md\t600",
].join("\n");

const FINDINGS = [
  {
    id: "F1-001",
    shard: "F1",
    severity: "blocker",
    path: "backend/a.py",
    line: "10-12",
    summary: "expanding p uses all months",
    acceptance: "mutating an unselected month leaves p unchanged",
  },
  {
    id: "F1-002",
    shard: "F1",
    severity: "major",
    path: "backend/b.py",
    line: 5,
    summary: "zero resolved prints 0.0",
    acceptance: "net is null when n_resolved == 0",
  },
  {
    id: "F1-003",
    shard: "F1",
    severity: "minor",
    path: "backend/b.py",
    line: 9,
    summary: "comment stale",
    acceptance: "",
  },
  {
    id: "F2-001",
    shard: "F2",
    severity: "nit",
    path: "backend/c.py",
    line: 1,
    summary: "naming",
    acceptance: "",
  },
];

function tempFile(name, text) {
  const dir = mkdtempSync(join(tmpdir(), "review-shards-"));
  const path = join(dir, name);
  writeFileSync(path, text);
  return { dir, path };
}

function run(args) {
  const result = spawnSync(process.execPath, [TOOL, ...args], { encoding: "utf8" });
  return { code: result.status, out: `${result.stdout}${result.stderr}` };
}

test("readPlan parses five or six fields and skips comments", () => {
  const tasks = readPlan(PLAN);
  assert.equal(tasks.length, 4);
  assert.deepEqual(tasks[0].files, ["backend/a.py", "tests/a_test.py"]);
  assert.equal(tasks[2].files[1], "docs/copy_trade_preregistration.json");
});

test("buildShards separates semantics, docs and features", () => {
  const shards = buildShards(readPlan(PLAN));
  assert.deepEqual(
    shards.map((shard) => [shard.id, shard.kind]),
    [
      ["semantics", "semantics"],
      ["docs", "docs"],
      ["F1", "feature"],
      ["F2", "feature"],
    ]
  );
  assert.deepEqual(shards[0].files, ["docs/copy_trade_preregistration.json"]);
  assert.deepEqual(shards[2].files, ["backend/a.py", "backend/b.py", "tests/a_test.py", "tests/b_test.py"]);
  assert.deepEqual(shards[2].tasks, ["F1-LIB", "F1-REG"]);
});

test("buildShards splits a wide feature deterministically", () => {
  const shards = buildShards(readPlan(PLAN), { maxFiles: 2 });
  const feature = shards.filter((shard) => shard.kind === "feature");
  assert.deepEqual(feature.map((shard) => shard.id), ["F1", "F1-2", "F2"]);
  assert.deepEqual(feature[0].files, ["backend/a.py", "backend/b.py"]);
  assert.deepEqual(feature[1].files, ["tests/a_test.py", "tests/b_test.py"]);
});

test("include-docs folds docs into the feature shard", () => {
  const shards = buildShards(readPlan(PLAN), { includeDocs: true });
  assert.equal(shards.some((shard) => shard.kind === "docs"), false);
  const f2 = shards.find((shard) => shard.id === "F2");
  assert.ok(f2.files.includes("docs/readme.md"));
});

test("custom semantics substring moves a file out of its feature", () => {
  const shards = buildShards(readPlan(PLAN), { semantics: ["backend/c.py"] });
  assert.deepEqual(shards.find((shard) => shard.id === "semantics").files, [
    "backend/c.py",
    "docs/copy_trade_preregistration.json",
  ]);
  assert.equal(shards.find((shard) => shard.id === "F2"), undefined);
});

test("default semantics matches dated registrations but not their prose notes", () => {
  const plan = [
    "# id\twave\tkind\timports\twrite_set\tbudget_s",
    "F1-E1\t1\tatom\t-\tdocs/copy_trade_preregistration_2026-12-06.json docs/COPY_TRADE_PREREGISTRATION_2026-12-06.md backend/x.py\t600",
  ].join("\n");
  const shards = buildShards(readPlan(plan));
  assert.deepEqual(shards.find((shard) => shard.id === "semantics").files, [
    "docs/copy_trade_preregistration_2026-12-06.json",
  ]);
  assert.deepEqual(shards.find((shard) => shard.id === "docs").files, [
    "docs/COPY_TRADE_PREREGISTRATION_2026-12-06.md",
  ]);
});

test("renderShards emits a stable TSV", () => {
  const text = renderShards(buildShards(readPlan(PLAN)));
  assert.match(text, /^# shard\tkind\tfiles\ttasks\n/);
  assert.match(text, /^F1\tfeature\tbackend\/a\.py backend\/b\.py/m);
});

test("parseFindings accepts all severities and dedupes by path:line", () => {
  const lines = [...FINDINGS, { ...FINDINGS[0], id: "F1-004" }].map((item) => JSON.stringify(item)).join("\n");
  const findings = parseFindings(lines);
  assert.equal(findings.length, 4);
  const duplicate = findings.find((finding) => finding.id === "F1-001");
  assert.deepEqual(duplicate.duplicates, ["F1-004"]);
});

test("parseFindings rejects a blocker without an acceptance check", () => {
  const bad = { ...FINDINGS[0], acceptance: "" };
  assert.throws(() => parseFindings(JSON.stringify(bad)), /needs an acceptance check/);
});

test("parseFindings rejects a bad severity and a duplicate id", () => {
  assert.throws(() => parseFindings(JSON.stringify({ ...FINDINGS[0], severity: "huge" })), /severity must be/);
  const twice = [FINDINGS[0], FINDINGS[0]].map((item) => JSON.stringify(item)).join("\n");
  assert.throws(() => parseFindings(twice), /duplicate id/);
});

test("routeFindings splits fix-now from batch", () => {
  const findings = parseFindings(FINDINGS.map((item) => JSON.stringify(item)).join("\n"));
  const routes = routeFindings(findings);
  const text = renderFindings(findings, routes);
  assert.match(text, /ok: 4 finding\(s\), 1 blocker, 1 major, 1 minor, 1 nit/);
  assert.match(text, /ROUTE F1 fix-now: F1-001 F1-002/);
  assert.match(text, /ROUTE F1 batch: F1-003/);
  assert.match(text, /ROUTE F2 batch: F2-001/);
});

test("CLI exits 2 on a malformed plan and 0 on valid input", () => {
  const bad = tempFile("plan.tsv", "F1-E1\t1\tatom\n");
  try {
    const result = run(["plan", "--plan", bad.path]);
    assert.equal(result.code, 2);
    assert.match(result.out, /plan line needs 5 fields/);
  } finally {
    rmSync(bad.dir, { recursive: true, force: true });
  }

  const plan = tempFile("plan.tsv", PLAN);
  try {
    const result = run(["plan", "--plan", plan.path, "--json"]);
    assert.equal(result.code, 0);
    assert.match(result.out, /"schema": "review_shards_v1"/);
    assert.match(result.out, /"id": "semantics"/);
  } finally {
    rmSync(plan.dir, { recursive: true, force: true });
  }
});

test("CLI exits 2 on a missing findings file", () => {
  const result = run(["findings", "/tmp/definitely-not-a-findings-file.jsonl"]);
  assert.equal(result.code, 2);
  assert.match(result.out, /cannot read/);
});
