import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { resolveSnapshotFile } from "./snapshotServerPlugin";

const roots: string[] = [];

function snapshotsRoot(files: Record<string, string> = {}): string {
  const root = mkdtempSync(join(tmpdir(), "htf-snapshot-plugin-"));
  roots.push(root);
  for (const [name, body] of Object.entries(files)) {
    writeFileSync(join(root, name), body, "utf8");
  }
  return root;
}

afterEach(() => {
  // Temp dirs are tiny; leave cleanup to the OS rather than add a dependency.
  roots.length = 0;
});

describe("resolveSnapshotFile", () => {
  it("maps /dev-snapshot/<file> to the snapshots directory", () => {
    const root = snapshotsRoot({ "index.json": '{"paths":{}}' });

    const resolution = resolveSnapshotFile("/dev-snapshot/index.json", root);

    expect(resolution.status).toBe(200);
    expect(resolution.filePath).toBe(join(root, "index.json"));
  });

  it("strips a query string before resolving", () => {
    const root = snapshotsRoot({ "top-traders.json": "{}" });

    const resolution = resolveSnapshotFile(
      "/dev-snapshot/top-traders.json?cache=0",
      root,
    );

    expect(resolution.status).toBe(200);
    expect(resolution.filePath).toBe(join(root, "top-traders.json"));
  });

  it("rejects traversal, nested paths and other prefixes", () => {
    const root = snapshotsRoot({ "index.json": "{}" });

    expect(resolveSnapshotFile("/dev-snapshot/../index.json", root).status).toBe(404);
    expect(resolveSnapshotFile("/dev-snapshot/%2e%2e/index.json", root).status).toBe(404);
    expect(resolveSnapshotFile("/dev-snapshot/a/../index.json", root).status).toBe(404);
    expect(resolveSnapshotFile("/dev-snapshot/sub/index.json", root).status).toBe(404);
    expect(resolveSnapshotFile("/other/index.json", root).status).toBe(404);
    for (const url of [
      "/dev-snapshot/../index.json",
      "/dev-snapshot/%2e%2e/index.json",
      "/dev-snapshot/a/../index.json",
      "/dev-snapshot/sub/index.json",
      "/other/index.json",
    ]) {
      expect(resolveSnapshotFile(url, root).filePath).toBeUndefined();
    }
  });

  it("404s a missing file with the recorder command in the message", () => {
    const root = snapshotsRoot();

    const resolution = resolveSnapshotFile("/dev-snapshot/absent.json", root);

    expect(resolution.status).toBe(404);
    expect(resolution.message).toContain("absent.json");
    expect(resolution.message).toContain("build_dev_artifacts.sh --record");
  });

  it("404s a directory-shaped name even when the directory exists", () => {
    const root = snapshotsRoot();

    expect(resolveSnapshotFile("/dev-snapshot/.", root).status).toBe(404);
    expect(resolveSnapshotFile("/dev-snapshot/", root).status).toBe(404);
  });
});
