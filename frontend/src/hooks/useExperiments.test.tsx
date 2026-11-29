import { afterEach, describe, expect, it, vi } from "vitest";
import { renderHook, waitFor } from "@testing-library/react";
import { useExperiments } from "./useExperiments";

function jsonResponse(body: unknown): Response {
  return {
    ok: true,
    status: 200,
    statusText: "OK",
    text: async () => JSON.stringify(body),
  } as unknown as Response;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("useExperiments", () => {
  it("polls while a sweep is active and stops once every child is terminal", async () => {
    let calls = 0;
    const fetchMock = vi.fn(async () => {
      calls += 1;
      const complete = calls > 1;
      return jsonResponse({
        experiments: [
          {
            id: "exp_1",
            name: "live sweep",
            status: complete ? "complete" : "running",
            completed: complete ? 2 : 1,
            total: 2,
            updated_at: complete ? "2026-11-29T18:00:02Z" : "2026-11-29T18:00:01Z",
          },
        ],
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    const { result } = renderHook(() => useExperiments(200));

    await waitFor(() => expect(result.current.experiments[0]?.status).toBe("running"));
    await waitFor(() => expect(result.current.experiments[0]?.status).toBe("complete"));

    const settled = calls;
    await new Promise((resolve) => setTimeout(resolve, 350));
    expect(calls).toBe(settled);
    expect(result.current.experiments[0]?.completed).toBe(2);
  });

  it("reloads immediately when a surface dispatches an experiment change", async () => {
    let calls = 0;
    const fetchMock = vi.fn(async () => {
      calls += 1;
      return jsonResponse({ experiments: [] });
    });
    vi.stubGlobal("fetch", fetchMock);

    const { result } = renderHook(() => useExperiments(60_000));
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(calls).toBe(1);

    window.dispatchEvent(new Event("htf:experiments-changed"));
    await waitFor(() => expect(calls).toBe(2));
  });
});
