import { Link } from "react-router-dom";
import { useExperiments } from "../hooks/useExperiments";
import { fmtInteger } from "../lib/format";
import { StatusPill } from "./ui";

export interface ExperimentStatusProps {
  /** How many recent experiments the rail shows; the Runs page shows all. */
  limit?: number;
}

/**
 * Compact live experiment status for the workspace rail. It shares the Runs
 * page's hook, so both surfaces poll only while a sweep is queued/running and
 * stop once every child is terminal.
 */
export function ExperimentStatus({ limit = 5 }: ExperimentStatusProps) {
  const { experiments, loading, error, reload } = useExperiments();
  const items = experiments.slice(0, limit);

  return (
    <section className="space-y-2 border-t border-line pt-2" aria-label="Experiment status">
      <div className="flex items-center justify-between gap-2">
        <span className="label">Experiments</span>
        <button type="button" className="btn-ghost text-[10px]" onClick={reload}>
          Refresh
        </button>
      </div>
      {loading && items.length === 0 ? (
        <p className="text-[10px] text-ink-faint">Loading experiments…</p>
      ) : error && items.length === 0 ? (
        <p className="text-[10px] text-warn" role="status">
          Experiments unavailable. The last known status is not shown as fresh.
        </p>
      ) : items.length === 0 ? (
        <p className="text-[10px] text-ink-faint">
          No experiments yet. Create a sweep above to queue its variants.
        </p>
      ) : (
        <ul className="space-y-1.5">
          {items.map((experiment) => {
            const total = experiment.total ?? null;
            const completed = experiment.completed ?? 0;
            const pct = total && total > 0 ? Math.min(100, (completed / total) * 100) : null;
            return (
              <li
                key={experiment.id}
                className="rounded border border-line bg-surface-raised px-2 py-1.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate text-[11px] text-ink" title={experiment.name ?? experiment.id}>
                    {experiment.name ?? experiment.id}
                  </span>
                  <StatusPill status={experiment.status} />
                </div>
                <div className="mt-1 flex items-center justify-between text-[10px] text-ink-faint">
                  <span className="numeric">
                    {fmtInteger(completed)} / {total == null ? "unknown" : fmtInteger(total)} complete
                  </span>
                  <span className="numeric">{pct == null ? "not available" : `${pct.toFixed(0)}%`}</span>
                </div>
                <div
                  className="mt-1 h-1 overflow-hidden rounded bg-surface-sunken"
                  role="progressbar"
                  aria-label={`${experiment.name ?? experiment.id} progress`}
                  aria-valuemin={0}
                  aria-valuemax={total ?? 0}
                  aria-valuenow={completed}
                >
                  <div
                    className="h-full bg-accent"
                    style={{ width: pct == null ? "0%" : `${pct}%` }}
                  />
                </div>
              </li>
            );
          })}
        </ul>
      )}
      <div className="flex items-center justify-between text-[9px] text-ink-faint">
        <span>Updates live while a sweep is queued or running.</span>
        <Link className="underline" to="/runs">
          All experiments
        </Link>
      </div>
    </section>
  );
}
