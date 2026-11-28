import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { useRun } from "./useRun";

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("useRun", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("stops polling when the run is not found", async () => {
    const fetchMock = vi.fn(async () =>
      jsonResponse(404, { code: "not_found", message: "run not found" }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const { result } = renderHook(() => useRun("run_missing"));

    // Flush the initial fetch without firing the 2.5s poll timer.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(result.current.error).not.toBeNull();

    // Many poll intervals later it must still be a single request: a deleted
    // run must never keep the UI in a permanent 404 poll loop.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("keeps polling through a transient network error", async () => {
    const fetchMock = vi.fn(async () => {
      throw new TypeError("network down");
    });
    vi.stubGlobal("fetch", fetchMock);

    const { result } = renderHook(() => useRun("run_transient"));

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(result.current.error).not.toBeNull();

    // A network blip is retryable, so the slow poll must stay alive.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3_000);
    });
    expect(fetchMock.mock.calls.length).toBeGreaterThan(1);
  });
});
