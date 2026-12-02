/**
 * Runtime-only "recorded snapshot" mode for the dashboard.
 *
 * With `?snapshot=1` in the address bar, every API read is answered from a
 * JSON index recorded by `scripts/build_dev_artifacts.sh --record` and served
 * by the Vite middleware at `/dev-snapshot/`. The backend does not have to be
 * running, and no request ever reaches `/api` in this mode: a path that was not
 * recorded fails loudly instead of falling back to the network.
 *
 * This is deliberately not a `VITE_*` flag. Vite inlines those into the public
 * bundle, and the same bundle is served in production; `window.location.search`
 * is read at call time so the normal fetch path is untouched when the flag is
 * absent.
 */

/** Same origin prefix as `client.ts`; all recorded keys start with it. */
export const API_BASE = "/api";

/** Where the Vite middleware serves the recording (see `frontend/dev/`). */
export const SNAPSHOT_ROOT = "/dev-snapshot";

/** The index shared by the recorder and the player. */
export const SNAPSHOT_INDEX_PATH = `${SNAPSHOT_ROOT}/index.json`;

export interface SnapshotIndex {
  generated_at_utc: string;
  data_version: string;
  /** Full request path (query stripped) -> file name under `/dev-snapshot/`. */
  paths: Record<string, string>;
}

let indexPromise: Promise<SnapshotIndex> | null = null;
const bodyCache = new Map<string, Promise<unknown>>();

/** True when the current URL (or `search`) asks for recorded-snapshot mode. */
export function snapshotEnabled(search?: string): boolean {
  const query = search ?? (typeof window === "undefined" ? "" : window.location.search);
  return new URLSearchParams(query).get("snapshot") === "1";
}

/** Drop the cached index and bodies; the next read re-fetches the recording. */
export function resetSnapshotCache(): void {
  indexPromise = null;
  bodyCache.clear();
}

/**
 * The index key for a request path: `API_BASE` plus the path with any query
 * string stripped. The recorder writes the same key, so the two cannot drift.
 */
export function snapshotKey(path: string): string {
  const raw = `${API_BASE}${path}`;
  const cut = raw.search(/[?#]/);
  return cut === -1 ? raw : raw.slice(0, cut);
}

function isPlainFileName(file: string): boolean {
  return file !== "." && file !== ".." && /^[A-Za-z0-9._-]+$/.test(file);
}

async function loadIndex(): Promise<SnapshotIndex> {
  if (indexPromise) return indexPromise;
  indexPromise = (async () => {
    const response = await fetch(SNAPSHOT_INDEX_PATH, {
      headers: { Accept: "application/json" },
      cache: "no-cache",
    });
    if (!response.ok) {
      throw new Error(
        `snapshot index unavailable: ${SNAPSHOT_INDEX_PATH} returned ${response.status}; ` +
          "record one with scripts/build_dev_artifacts.sh --record",
      );
    }
    const parsed = (await response.json()) as Partial<SnapshotIndex>;
    if (!parsed || typeof parsed !== "object" || typeof parsed.paths !== "object") {
      throw new Error(`snapshot index is malformed: ${SNAPSHOT_INDEX_PATH} has no paths map`);
    }
    return {
      generated_at_utc: String(parsed.generated_at_utc ?? ""),
      data_version: String(parsed.data_version ?? ""),
      paths: parsed.paths,
    };
  })().catch((error: unknown) => {
    // A failed index read must not be cached as a permanent failure.
    indexPromise = null;
    throw error;
  });
  return indexPromise;
}

async function loadBody<T>(key: string, file: string): Promise<T> {
  const cached = bodyCache.get(file);
  if (cached) return (await cached) as T;
  const url = `${SNAPSHOT_ROOT}/${file}`;
  const pending = (async () => {
    const response = await fetch(url, {
      headers: { Accept: "application/json" },
      cache: "no-cache",
    });
    if (!response.ok) {
      throw new Error(`snapshot body unavailable for ${key}: ${url} returned ${response.status}`);
    }
    return (await response.json()) as unknown;
  })().catch((error: unknown) => {
    bodyCache.delete(file);
    throw error;
  });
  bodyCache.set(file, pending);
  return (await pending) as T;
}

/**
 * Answer `path` from the recording, or `null` when snapshot mode is off.
 *
 * A path that the index does not know throws `snapshot missing for <key>`:
 * showing another snapshot's data would be an invented result.
 */
export async function maybeSnapshot<T>(path: string, search?: string): Promise<T | null> {
  if (!snapshotEnabled(search)) return null;
  const key = snapshotKey(path);
  const index = await loadIndex();
  const file = index.paths[key];
  if (!file) throw new Error(`snapshot missing for ${key}`);
  if (!isPlainFileName(file)) {
    throw new Error(`snapshot index entry for ${key} is not a plain file name: ${file}`);
  }
  return loadBody<T>(key, file);
}
