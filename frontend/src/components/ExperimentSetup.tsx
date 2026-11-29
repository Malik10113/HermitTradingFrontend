import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { instrumentLabel } from "../api/normalise";
import type { BuiltinStrategy, Instrument } from "../api/types";
import { useApiResource } from "../hooks/useApi";
import { isoDateOnly } from "../lib/date";
import {
  buildExperimentRequest,
  defaultSweepValues,
  MAX_SWEEP_VARIANTS,
  parseAxisValues,
  variantCount,
} from "../lib/experiment";
import { fmtInteger } from "../lib/format";
import { ErrorState } from "./ui";

export interface ExperimentSetupProps {
  /** Catalogue already loaded by the parent; when absent the form fetches it. */
  builtins?: BuiltinStrategy[];
  defaultBuiltinId?: string;
  /** Fixed instrument (the workspace selection); hides the instrument picker. */
  instrumentId?: string;
  defaultFrom?: string;
  defaultTo?: string;
  /** Bar type the workspace chart is showing; experiments default to 1m. */
  barType?: string;
  compact?: boolean;
  onCreated?: (result: { experimentId: string; variants: number }) => void;
}

function defaultNameFor(builtin: BuiltinStrategy | null): string {
  return builtin ? `${builtin.label} parameter sweep` : "Parameter sweep";
}

/**
 * The one- or two-axis experiment setup shared by the Runs page and the
 * workspace rail. It creates standard child runs and never promotes a winner.
 */
export function ExperimentSetup({
  builtins: builtinsProp,
  defaultBuiltinId,
  instrumentId: fixedInstrumentId,
  defaultFrom,
  defaultTo,
  barType,
  compact = false,
  onCreated,
}: ExperimentSetupProps) {
  const strategies = useApiResource(
    (signal) => api.strategies(signal),
    [],
    builtinsProp === undefined,
  );
  const instruments = useApiResource(
    (signal) => api.instruments({ limit: 500 }, signal),
    [],
    !fixedInstrumentId,
  );

  const [name, setName] = useState("EMA parameter sweep");
  const [builtinId, setBuiltinId] = useState(defaultBuiltinId ?? "nautilus_ema_cross");
  const [instrumentId, setInstrumentId] = useState("");
  const [axisOneParam, setAxisOneParam] = useState("");
  const [axisOneValues, setAxisOneValues] = useState("");
  const [secondAxis, setSecondAxis] = useState(false);
  const [axisTwoParam, setAxisTwoParam] = useState("");
  const [axisTwoValues, setAxisTwoValues] = useState("");
  const [fromText, setFromText] = useState("");
  const [toText, setToText] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown | null>(null);
  const [created, setCreated] = useState<{ experimentId: string; variants: number } | null>(null);
  const seeded = useRef(false);

  const builtins: BuiltinStrategy[] = builtinsProp ?? strategies.data?.builtins ?? [];
  const builtin = builtins.find((item) => item.id === builtinId) ?? builtins[0] ?? null;
  const parameters = builtin?.parameters ?? [];
  const items: Instrument[] = fixedInstrumentId
    ? []
    : (instruments.data?.instruments ?? []);

  const defaultInstrument = useMemo(
    () =>
      items.reduce<Instrument | null>(
        (best, item) => ((item.trade_count ?? 0) > (best?.trade_count ?? 0) ? item : best),
        null,
      ),
    [items],
  );
  const chosenInstrument =
    items.find((item) => item.instrument_id === instrumentId) ?? defaultInstrument;
  const effectiveInstrument = fixedInstrumentId || instrumentId || chosenInstrument?.instrument_id || "";

  // Dates default to the instrument's recorded coverage. Nothing is inferred.
  const coverageFrom = fixedInstrumentId
    ? ""
    : isoDateOnly(chosenInstrument?.coverage?.from ?? chosenInstrument?.first_ts);
  const coverageTo = fixedInstrumentId
    ? ""
    : isoDateOnly(chosenInstrument?.coverage?.to ?? chosenInstrument?.last_ts);
  const from = fromText || defaultFrom || coverageFrom;
  const to = toText || defaultTo || coverageTo;

  // Seed the axes once the catalogue resolves; a later built-in switch re-seeds
  // explicitly in `selectBuiltin`.
  useEffect(() => {
    if (seeded.current || !builtin) return;
    seeded.current = true;
    const first = parameters[0] ?? null;
    const second = parameters[1] ?? null;
    setAxisOneParam(first?.name ?? "");
    setAxisOneValues(defaultSweepValues(first).join(", "));
    setAxisTwoParam(second?.name ?? "");
    setAxisTwoValues(defaultSweepValues(second).join(", "));
    setName(defaultNameFor(builtin));
  }, [builtin, parameters]);

  const effectiveAxisOneParam = parameters.some((parameter) => parameter.name === axisOneParam)
    ? axisOneParam
    : parameters[0]?.name ?? "";
  const effectiveAxisTwoParam = parameters.some((parameter) => parameter.name === axisTwoParam)
    ? axisTwoParam
    : parameters[1]?.name ?? parameters[0]?.name ?? "";

  const firstAxis = useMemo(() => {
    const parsed = parseAxisValues(axisOneValues);
    return {
      path: effectiveAxisOneParam ? `strategy.builtin_params.${effectiveAxisOneParam}` : "",
      values: parsed.values,
      invalid: parsed.invalid,
    };
  }, [effectiveAxisOneParam, axisOneValues]);

  const second = useMemo(() => {
    if (!secondAxis) return null;
    const parsed = parseAxisValues(axisTwoValues);
    return {
      path: effectiveAxisTwoParam ? `strategy.builtin_params.${effectiveAxisTwoParam}` : "",
      values: parsed.values,
      invalid: parsed.invalid,
    };
  }, [secondAxis, effectiveAxisTwoParam, axisTwoValues]);

  const duplicateAxis = !!second && second.path !== "" && second.path === firstAxis.path;
  const axes = [firstAxis, second].filter(
    (axis): axis is NonNullable<typeof axis> => !!axis && axis.path !== "" && !duplicateAxis,
  );
  const variants = variantCount(axes);
  const overCap = variants > MAX_SWEEP_VARIANTS;
  const invalidTokens = [...firstAxis.invalid, ...(second?.invalid ?? [])];

  const canSubmit =
    !!builtin &&
    !!firstAxis.path &&
    firstAxis.values.length > 0 &&
    !duplicateAxis &&
    (!second || (second.path !== "" && second.values.length > 0)) &&
    !!effectiveInstrument &&
    !!from &&
    !!to &&
    from <= to &&
    variants > 0 &&
    !overCap &&
    !submitting;

  const selectBuiltin = (id: string) => {
    setBuiltinId(id);
    const next = builtins.find((item) => item.id === id) ?? null;
    const nextParameters = next?.parameters ?? [];
    const first = nextParameters[0] ?? null;
    const secondParameter = nextParameters[1] ?? null;
    setAxisOneParam(first?.name ?? "");
    setAxisOneValues(defaultSweepValues(first).join(", "));
    setAxisTwoParam(secondParameter?.name ?? "");
    setAxisTwoValues(defaultSweepValues(secondParameter).join(", "));
    setName(defaultNameFor(next));
  };

  const submit = async () => {
    if (!builtin || !canSubmit) return;
    setSubmitting(true);
    setError(null);
    setCreated(null);
    try {
      const builtinDefaults: Record<string, number | boolean | string> = {
        ...(builtin.defaults ?? {}),
      };
      for (const parameter of parameters) {
        if (!(parameter.name in builtinDefaults) && typeof parameter.default !== "undefined") {
          builtinDefaults[parameter.name] = parameter.default;
        }
      }
      const payload = buildExperimentRequest({
        name,
        builtinId: builtin.id,
        builtinDefaults,
        instrumentId: effectiveInstrument,
        from,
        to,
        barType,
        axes: axes.map((axis) => ({ path: axis.path, values: axis.values })),
      });
      const response = await api.createExperiment(payload);
      const experimentId = response.experiment_id;
      setCreated({ experimentId, variants: variantCount(axes) });
      // Every mounted experiment list (Runs and the workspace rail) refreshes
      // immediately instead of waiting for its next poll or a manual refresh.
      window.dispatchEvent(new Event("htf:experiments-changed"));
      onCreated?.({ experimentId, variants: variantCount(axes) });
    } catch (caught) {
      setError(caught);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className={compact ? "grid gap-2" : "grid gap-2 sm:grid-cols-2"}>
      <label>
        <span className="label">Name</span>
        <input className="input mt-1" value={name} onChange={(event) => setName(event.target.value)} />
      </label>
      <label>
        <span className="label">Built-in</span>
        <select
          className="input mt-1"
          value={builtin?.id ?? ""}
          onChange={(event) => selectBuiltin(event.target.value)}
        >
          {builtins.map((item) => (
            <option key={item.id} value={item.id}>
              {item.label}
            </option>
          ))}
        </select>
      </label>
      {!fixedInstrumentId ? (
        <label className="sm:col-span-2">
          <span className="label">Instrument</span>
          <select
            className="input mt-1"
            value={effectiveInstrument}
            onChange={(event) => setInstrumentId(event.target.value)}
            aria-label="Sweep instrument"
          >
            {items.slice(0, 200).map((item) => (
              <option key={item.instrument_id} value={item.instrument_id}>
                {instrumentLabel(item)} ({fmtInteger(item.trade_count)} fills)
              </option>
            ))}
          </select>
          <span className="mt-0.5 block text-[9px] text-ink-faint">
            Defaults to the instrument with the most recorded fills.
          </span>
        </label>
      ) : null}

      <label>
        <span className="label">Axis 1 parameter</span>
        <select
          className="input mt-1"
          value={effectiveAxisOneParam}
          onChange={(event) => setAxisOneParam(event.target.value)}
          disabled={parameters.length === 0}
          aria-label="First axis parameter"
        >
          {parameters.map((parameter) => (
            <option key={parameter.name} value={parameter.name}>
              {parameter.label ?? parameter.name}
            </option>
          ))}
        </select>
      </label>
      <label>
        <span className="label">Axis 1 values (comma separated)</span>
        <input
          className="input mt-1"
          value={axisOneValues}
          onChange={(event) => setAxisOneValues(event.target.value)}
          aria-label="First axis values"
        />
      </label>

      <div className="sm:col-span-2 flex items-center gap-2">
        <input
          id={compact ? "workspace-sweep-second-axis" : "sweep-second-axis"}
          type="checkbox"
          checked={secondAxis}
          onChange={(event) => setSecondAxis(event.target.checked)}
        />
        <label
          htmlFor={compact ? "workspace-sweep-second-axis" : "sweep-second-axis"}
          className="text-[11px] text-ink"
        >
          Add a second axis (2-D heatmap)
        </label>
      </div>

      {secondAxis ? (
        <>
          <label>
            <span className="label">Axis 2 parameter</span>
            <select
              className="input mt-1"
              value={effectiveAxisTwoParam}
              onChange={(event) => setAxisTwoParam(event.target.value)}
              disabled={parameters.length < 2}
              aria-label="Second axis parameter"
            >
              {parameters.map((parameter) => (
                <option key={parameter.name} value={parameter.name}>
                  {parameter.label ?? parameter.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            <span className="label">Axis 2 values (comma separated)</span>
            <input
              className="input mt-1"
              value={axisTwoValues}
              onChange={(event) => setAxisTwoValues(event.target.value)}
              aria-label="Second axis values"
            />
          </label>
        </>
      ) : null}

      <label>
        <span className="label">From</span>
        <input
          type="date"
          className="input mt-1"
          value={from}
          onChange={(event) => setFromText(event.target.value)}
          aria-label="Sweep from date"
        />
      </label>
      <label>
        <span className="label">To</span>
        <input
          type="date"
          className="input mt-1"
          value={to}
          onChange={(event) => setToText(event.target.value)}
          aria-label="Sweep to date"
        />
      </label>
      <p className="sm:col-span-2 text-[9px] text-ink-faint">
        Dates default to the instrument's recorded coverage
        {coverageFrom && coverageTo ? ` (${coverageFrom} → ${coverageTo})` : ""}. Edit either
        field to override; a missing range is not inferred.
      </p>

      <div className="sm:col-span-2 flex flex-wrap items-center gap-2">
        <button type="button" className="btn-primary" disabled={!canSubmit} onClick={() => void submit()}>
          {submitting ? "Creating…" : `Create sweep (${variants} variants)`}
        </button>
        <span
          className={overCap ? "badge-danger" : variants > 0 ? "badge" : "badge-warn"}
          role="status"
        >
          {variants} / {MAX_SWEEP_VARIANTS} variants
        </span>
        <span className="text-[10px] text-ink-faint">
          One parent, standard child runs. Every variant is retained.
        </span>
      </div>
      {duplicateAxis ? (
        <p className="sm:col-span-2 text-[10px] text-negative" role="alert">
          The two axes must name different parameters.
        </p>
      ) : null}
      {overCap ? (
        <p className="sm:col-span-2 text-[10px] text-negative" role="alert">
          {variants} variants exceeds the {MAX_SWEEP_VARIANTS}-variant cap. Remove values or a whole
          axis.
        </p>
      ) : null}
      {from && to && from > to ? (
        <p className="sm:col-span-2 text-[10px] text-negative" role="alert">
          The from date must be on or before the to date.
        </p>
      ) : null}
      {invalidTokens.length > 0 ? (
        <p className="sm:col-span-2 text-[10px] text-warn" role="status">
          Ignored non-numeric value(s): {invalidTokens.join(", ")}.
        </p>
      ) : null}
      {error ? (
        <div className="sm:col-span-2">
          <ErrorState error={error} title="Sweep could not be created" />
        </div>
      ) : null}
      {created ? (
        <p className="sm:col-span-2 text-[10px] text-positive" role="status">
          {created.variants} variant(s) queued. Every variant is retained; the weakest evidence
          governs.{" "}
          <Link className="underline" to="/runs">
            Open Runs
          </Link>
        </p>
      ) : null}
    </div>
  );
}
