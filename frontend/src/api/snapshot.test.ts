import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  maybeSnapshot,
  resetSnapshotCache,
  snapshotEnabled,
  snapshotKey,
} from "./snapshot";

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as unknown as Response;
}

interface Recording {
  paths: Record<string, string>;
  files: Record<string, unknown>;
  meta?: Record<string, unknown>;
}

/**
 * Stub `fetch` with the recorded index plus bodies only. Any other URL rejects,
 * so an accidental `/api/...` request fails the test instead of the guard.
 */
function stubRecording(recording: Recording) {
  const calls: string[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    calls.push(url);
    if (url === "/dev-snapshot/index.json") {
      return jsonResponse({
        generated_at_utc: "2026-12-02T10:20:00Z",
        data_version: "dv-dev-snapshot",
        paths: recording.paths,
        ...recording.meta,
      });
    }
    const name = url.startsWith("/dev-snapshot/") ? url.slice("/dev-snapshot/".length) : null;
    if (name && Object.hasOwn(recording.files, name)) {
      return jsonResponse(recording.files[name]);
    }
    throw new Error(`Unexpected request in snapshot test: ${url}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, calls };
}

beforeEach(() => {
  resetSnapshotCache();
  window.history.replaceState({}, "", "/");
});

afterEach(() => {
  resetSnapshotCache();
  window.history.replaceState({}, "", "/");
});

describe("snapshotEnabled", () => {
  it("parses the flag from an explicit search string", () => {
    expect(snapshotEnabled("?snapshot=1")).toBe(true);
    expect(snapshotEnabled("?foo=1&snapshot=1")).toBe(true);
    expect(snapshotEnabled("?snapshot=0")).toBe(false);
    expect(snapshotEnabled("?snapshot")).toBe(false);
    expect(snapshotEnabled("")).toBe(false);
  });

  it("reads window.location.search at call time", () => {
    expect(snapshotEnabled()).toBe(false);
    window.history.replaceState({}, "", "/factors?snapshot=1");
    expect(snapshotEnabled()).toBe(true);
    window.history.replaceState({}, "", "/factors");
    expect(snapshotEnabled()).toBe(false);
  });
});

describe("snapshotKey", () => {
  it("prefixes the API base and strips the query and hash", () => {
    expect(snapshotKey("/meta")).toBe("/api/meta");
    expect(snapshotKey("/factors/top-traders?as_of=2026-05-31&metric=shrunk_roi")).toBe(
      "/api/factors/top-traders",
    );
    expect(snapshotKey("/factors/model#x")).toBe("/api/factors/model");
  });
});

describe("maybeSnapshot", () => {
  it("returns null and never fetches when the flag is absent", async () => {
    const { fetchMock } = stubRecording({ paths: {}, files: {} });

    await expect(maybeSnapshot("/meta", "")).resolves.toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("resolves the query-stripped path against the recorded index", async () => {
    const body = { data_version: "dv-dev-snapshot", traders: [{ wallet: "0xabc" }] };
    const { calls } = stubRecording({
      paths: { "/api/factors/top-traders": "top-traders.json" },
      files: { "top-traders.json": body },
    });

    const parsed = await maybeSnapshot<typeof body>(
      "/factors/top-traders?as_of=2026-05-31T23:59:59Z&metric=shrunk_roi",
      "?snapshot=1",
    );

    expect(parsed).toEqual(body);
    expect(calls).toEqual(["/dev-snapshot/index.json", "/dev-snapshot/top-traders.json"]);
    expect(calls.every((url) => url.startsWith("/dev-snapshot/"))).toBe(true);
    expect(calls.some((url) => url.startsWith("/api/"))).toBe(false);
  });

  it("reuses the cached index and body for a repeated read", async () => {
    const { calls } = stubRecording({
      paths: { "/api/meta": "meta.json" },
      files: { "meta.json": { data_version: "dv-dev-snapshot" } },
    });

    await maybeSnapshot("/meta", "?snapshot=1");
    await maybeSnapshot("/meta", "?snapshot=1");

    expect(calls).toEqual(["/dev-snapshot/index.json", "/dev-snapshot/meta.json"]);
  });

  it("throws 'snapshot missing for ' instead of falling back to the network", async () => {
    const { calls } = stubRecording({
      paths: { "/api/meta": "meta.json" },
      files: { "meta.json": { data_version: "dv-dev-snapshot" } },
    });

    await expect(maybeSnapshot("/factors/model", "?snapshot=1")).rejects.toThrow(
      /^snapshot missing for \/api\/factors\/model$/,
    );
    // The index was consulted; no body and no `/api/` fallback was attempted.
    expect(calls).toEqual(["/dev-snapshot/index.json"]);
  });

  it("reports an unavailable index and does not cache the failure", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ error: "missing" }, 404));
    vi.stubGlobal("fetch", fetchMock);

    await expect(maybeSnapshot("/meta", "?snapshot=1")).rejects.toThrow(
      /snapshot index unavailable/,
    );

    fetchMock.mockImplementationOnce(async () =>
      jsonResponse({
        generated_at_utc: "2026-12-02T10:20:00Z",
        data_version: "dv-dev-snapshot",
        paths: { "/api/meta": "meta.json" },
      }),
    );
    fetchMock.mockImplementationOnce(async () => jsonResponse({ data_version: "dv-dev-snapshot" }));

    await expect(maybeSnapshot("/meta", "?snapshot=1")).resolves.toEqual({
      data_version: "dv-dev-snapshot",
    });
  });

  it("rejects an index entry that is not a plain file name", async () => {
    stubRecording({
      paths: { "/api/meta": "../meta.json" },
      files: {},
    });

    await expect(maybeSnapshot("/meta", "?snapshot=1")).rejects.toThrow(
      /not a plain file name/,
    );
  });
});
