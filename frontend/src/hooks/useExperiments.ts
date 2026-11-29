import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import type { Experiment } from "../api/types";

const ACTIVE_STATUSES = new Set<string>(["queued", "running"]);
/** Slow poll while a sweep has work left; none once every child is terminal. */
const POLL_MS = 3000;

function hasActive(experiments: Experiment[]): boolean {
  return experiments.some((experiment) => ACTIVE_STATUSES.has(experiment.status));
}

export interface ExperimentsState {
  experiments: Experiment[];
  loading: boolean;
  error: unknown | null;
  reload: () => void;
}

/**
 * Fetch the experiment list and keep it live while any sweep is queued or
 * running. `POST /api/experiments` returns the parent id; both the Runs page
 * and the workspace rail use this hook so status and progress advance without
 * a manual refresh. Polling stops as soon as every experiment is terminal.
 */
export function useExperiments(pollMs: number = POLL_MS): ExperimentsState {
  const [experiments, setExperiments] = useState<Experiment[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown | null>(null);
  const [nonce, setNonce] = useState(0);
  const activeRef = useRef(false);
  const inFlight = useRef(false);
  const pendingReload = useRef(false);

  const reload = useCallback(() => setNonce((value) => value + 1), []);

  useEffect(() => {
    let cancelled = false;
    let timer: number | undefined;
    const controller = new AbortController();

    const load = async (silent: boolean) => {
      if (inFlight.current) {
        // A creation or a visibility change during a request must not be
        // dropped; queue one more fetch after the current one settles.
        pendingReload.current = true;
        return;
      }
      inFlight.current = true;
      if (!silent) setLoading(true);
      try {
        const response = await api.experiments(controller.signal);
        if (cancelled) return;
        setExperiments(response.experiments);
        setError(null);
        activeRef.current = hasActive(response.experiments);
      } catch (caught) {
        if (cancelled || controller.signal.aborted) return;
        setError(caught);
        // A transient failure keeps the last list on screen and retries on the
        // next poll tick rather than replacing status with an error.
      } finally {
        inFlight.current = false;
        if (!cancelled) setLoading(false);
        if (pendingReload.current && !cancelled) {
          pendingReload.current = false;
          void load(true).then(schedule);
        }
      }
    };

    const schedule = () => {
      if (cancelled || !activeRef.current) return;
      if (timer) window.clearTimeout(timer);
      timer = window.setTimeout(async () => {
        await load(true);
        schedule();
      }, pollMs);
    };

    void load(false).then(schedule);

    // A tab that was hidden may have missed several transitions; refresh once
    // it becomes visible instead of waiting for the next tick.
    const onVisible = () => {
      if (document.visibilityState === "visible") {
        void load(true).then(schedule);
      }
    };
    document.addEventListener("visibilitychange", onVisible);

    // A surface that just created a sweep dispatches this so every mounted
    // status list picks it up immediately, then resumes polling while active.
    const onChange = () => {
      void load(true).then(schedule);
    };
    window.addEventListener("htf:experiments-changed", onChange);

    return () => {
      cancelled = true;
      if (timer) window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("htf:experiments-changed", onChange);
      controller.abort();
    };
  }, [nonce, pollMs]);

  return { experiments, loading, error, reload };
}
