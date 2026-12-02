/**
 * Vite middleware that serves the recorded dashboard snapshot from
 * `<repo>/var/dev/snapshots/` at `/dev-snapshot/<file>`.
 *
 * The recording is generated state: it lives under the repo's gitignored
 * `var/`, never under `frontend/`. Both `vite` (dev) and `vite preview` install
 * the middleware; production is FastAPI and never sees these paths.
 *
 * `resolveSnapshotFile` is pure so the safety rules (only `/dev-snapshot/`,
 * one plain file name, no traversal) are unit-testable without a server.
 */

import { existsSync, readFileSync, statSync } from "node:fs";
import { join, resolve } from "node:path";
import type { IncomingMessage, ServerResponse } from "node:http";
import type { Plugin } from "vite";

export const SNAPSHOT_PREFIX = "/dev-snapshot/";

export interface SnapshotFileResolution {
  status: 200 | 404;
  /** Absolute path of the file to serve when `status === 200`. */
  filePath?: string;
  /** JSON-safe reason when `status === 404`. */
  message?: string;
}

/**
 * Map a request URL to a file under `snapshotsRoot`.
 *
 * Rejects anything that is not a single plain file name below the prefix
 * (`..`, encoded separators, nested paths, another prefix), and reports a
 * missing recording as 404 with a message naming the recorder command.
 */
export function resolveSnapshotFile(
  requestUrl: string,
  snapshotsRoot: string,
): SnapshotFileResolution {
  const rawPath = requestUrl.split(/[?#]/, 1)[0] ?? "";
  if (!rawPath.startsWith(SNAPSHOT_PREFIX)) {
    return { status: 404, message: `not a snapshot path: ${rawPath}` };
  }
  let name: string;
  try {
    name = decodeURIComponent(rawPath.slice(SNAPSHOT_PREFIX.length));
  } catch {
    return { status: 404, message: `malformed snapshot path: ${rawPath}` };
  }
  if (!name || name.includes("/") || name.includes("\\") || name === "." || name === "..") {
    return {
      status: 404,
      message: `snapshot file name must be a single plain name: ${rawPath}`,
    };
  }
  const root = resolve(snapshotsRoot);
  const filePath = join(root, name);
  if (resolve(filePath) !== join(root, name) || !filePath.startsWith(`${root}/`)) {
    return { status: 404, message: `snapshot path escapes its directory: ${rawPath}` };
  }
  if (!existsSync(filePath) || !statSync(filePath).isFile()) {
    return {
      status: 404,
      message:
        `snapshot file not found: ${name} under ${root}; ` +
        "record one with scripts/build_dev_artifacts.sh --record",
    };
  }
  return { status: 200, filePath };
}

function handleSnapshotRequest(
  requestUrl: string,
  snapshotsRoot: string,
): { status: number; body: string; contentType: string } {
  const resolution = resolveSnapshotFile(requestUrl, snapshotsRoot);
  if (resolution.status !== 200 || !resolution.filePath) {
    return {
      status: 404,
      body: JSON.stringify({ error: resolution.message ?? "snapshot not found" }),
      contentType: "application/json; charset=utf-8",
    };
  }
  return {
    status: 200,
    body: readFileSync(resolution.filePath, "utf8"),
    contentType: "application/json; charset=utf-8",
  };
}

/** The installed middleware handler, shared by dev and preview. */
export function snapshotMiddleware(snapshotsRoot: string) {
  return (req: IncomingMessage, res: ServerResponse, next: () => void): void => {
    const url = req.url ?? "";
    if (!url.startsWith(SNAPSHOT_PREFIX)) {
      next();
      return;
    }
    const answer = handleSnapshotRequest(url, snapshotsRoot);
    res.statusCode = answer.status;
    res.setHeader("Content-Type", answer.contentType);
    res.setHeader("Cache-Control", "no-store");
    res.end(answer.body);
  };
}

export interface SnapshotServerPluginOptions {
  /** Absolute path to the recording; defaults to `<repo>/var/dev/snapshots`. */
  snapshotsRoot?: string;
}

export function snapshotServerPlugin(options: SnapshotServerPluginOptions = {}): Plugin {
  let snapshotsRoot = options.snapshotsRoot ?? "";
  return {
    name: "htf-dev-snapshot",
    configResolved(config) {
      if (!snapshotsRoot) {
        // `config.root` is the Vite workspace (`frontend/`); the recording is
        // generated at the repo root.
        snapshotsRoot = resolve(config.root, "..", "var", "dev", "snapshots");
      }
    },
    configureServer(server) {
      server.middlewares.use(snapshotMiddleware(snapshotsRoot));
    },
    configurePreviewServer(server) {
      server.middlewares.use(snapshotMiddleware(snapshotsRoot));
    },
  };
}
