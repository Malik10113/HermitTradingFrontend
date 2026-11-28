import { useCallback, useEffect, useRef, useState } from "react";
import { api, isApiError } from "../api/client";
import type { RunDetail, RunStatus } from "../api/types";

const TERMINAL: RunStatus[] = ["complete", "failed", "cancelled", "orphaned"];

export function isTerminal(status: string | null | undefined): boolean {
  return !!status && (TERMINAL as string[]).includes(status);
}

/**
 * A missing run (404) or any other 4xx will never succeed by retrying, so the
 * poll must stop and the error is surfaced instead of looping forever. Only
 * transient failures — network down, rate limiting, a 5xx — keep polling.
 */
function isRetryableError(error: unknown): boolean {
  if (!isApiError(error)) return false;
  if (error.status === 0 || error.status === 429) return true;
  return error.status >= 500;
}

export interface RunState {
  run: RunDetail | null;
  loading: boolean;
  error: unknown | null;
  refresh: () => Promise<void>;
  reveal: () => Promise<void>;
  revealing: boolean;
  revealError: unknown | null;
}

/**
 * Fetch a run, then follow its progress over SSE when available. A slow poll
 * remains as the fallback so the UI never spins in a tight loop.
 */
export function useRun(runId: string | null): RunState {
  const [run, setRun] = useState<RunDetail | null>(null);
  const [loading, setLoading] = useState(!!runId);
  const [error, setError] = useState<unknown | null>(null);
  const [revealing, setRevealing] = useState(false);
  const [revealError, setRevealError] = useState<unknown | null>(null);
  const statusRef = useRef<string | null>(null);
  statusRef.current = run?.status ?? null;

  const load = useCallback(
    async (signal?: AbortSignal): Promise<RunDetail | null> => {
      if (!runId) return null;
      const next = await api.run(runId, signal);
      // Keep the ref in step synchronously: schedule() runs in the same tick as
      // the initial load's finally and must not read the pre-render status.
      statusRef.current = next.status ?? null;
      setRun((previous) => ({ ...(previous ?? {}), ...next }) as RunDetail);
      setError(null);
      return next;
    },
    [runId],
  );

  useEffect(() => {
    setRun(null);
    setError(null);
    if (!runId) {
      setLoading(false);
      return;
    }
    setLoading(true);
    let cancelled = false;
    let stopped = false;
    let timer: number | undefined;
    let pollPending = false;
    let source: EventSource | null = null;
    const controller = new AbortController();

    const onLoadError = (caught: unknown) => {
      if (cancelled) return;
      setError(caught);
      // A 404 (deleted or never-existent run) must not poll forever: stop and
      // let the drawer show the error. Transient errors keep the slow poll.
      if (!isRetryableError(caught)) stopped = true;
    };

    const schedule = () => {
      if (cancelled || stopped) return;
      if (isTerminal(statusRef.current)) {
        setLoading(false);
        return;
      }
      if (pollPending) return;
      pollPending = true;
      const delay = statusRef.current === "queued" ? 5000 : 2500;
      timer = window.setTimeout(() => {
        pollPending = false;
        timer = undefined;
        load(controller.signal)
          .catch(onLoadError)
          .finally(() => {
            if (cancelled) return;
            setLoading(false);
            if (!stopped) schedule();
          });
      }, delay);
    };

    load(controller.signal)
      .catch(onLoadError)
      .finally(() => {
        if (cancelled) return;
        setLoading(false);
        if (!stopped) schedule();
      });

    if (typeof EventSource !== "undefined") {
      try {
        source = new EventSource(api.eventsUrl(runId));
        source.onmessage = (message) => {
          try {
            const payload = JSON.parse(message.data) as Record<string, unknown>;
            const raw = (payload.run ?? payload) as Partial<RunDetail>;
            setRun((previous) => ({ ...(previous ?? {}), ...raw }) as RunDetail);
            if (isTerminal(raw.status)) {
              source?.close();
              if (timer) window.clearTimeout(timer);
              timer = undefined;
              pollPending = false;
              // The status frame is small; fetch the detail that carries
              // metrics, equity and trades once the run is terminal.
              void load();
            }
          } catch {
            // Ignore keep-alives and malformed frames; polling still applies.
          }
        };
        source.onerror = () => {
          source?.close();
          source = null;
          // SSE dropped: keep the slow poll alive instead of freezing the view.
          if (!pollPending) schedule();
        };
      } catch {
        source = null;
      }
    }

    return () => {
      cancelled = true;
      controller.abort();
      if (timer) window.clearTimeout(timer);
      source?.close();
    };
  }, [runId, load]);

  const refresh = useCallback(async () => {
    try {
      await load();
    } catch (caught) {
      setError(caught);
    }
  }, [load]);

  const reveal = useCallback(async () => {
    if (!runId) return;
    setRevealing(true);
    setRevealError(null);
    try {
      const result = await api.revealHoldout(runId);
      setRun((previous) =>
        previous
          ? {
              ...previous,
              holdout: {
                revealed: true,
                reveal_count: result.reveal_count,
                split: previous.holdout?.split ?? null,
                revealed_at: result.revealed_at ?? previous.holdout?.revealed_at ?? null,
                warning: result.warning
                  ? result.message ?? "This window has already been revealed; it is no longer clean."
                  : previous.holdout?.warning ?? null,
              },
            }
          : previous,
      );
      await load().catch(() => {
        // The reveal itself succeeded; a failed refresh must not mark it as an
        // error. The next poll or manual refresh will pick the detail up.
      });
    } catch (caught) {
      setRevealError(caught);
    } finally {
      setRevealing(false);
    }
  }, [runId, load]);

  return { run, loading, error, refresh, reveal, revealing, revealError };
}
