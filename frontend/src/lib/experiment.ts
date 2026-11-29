import type { IndicatorParameter } from "../api/types";

/** The backend's default grid cap; the hard cap is 200 but the UI stays at 50. */
export const MAX_SWEEP_VARIANTS = 50;

export interface SweepAxis {
  path: string;
  values: number[];
}

export interface SweepRequestInput {
  name: string;
  builtinId: string;
  builtinDefaults: Record<string, number | boolean | string>;
  instrumentId: string;
  from: string;
  to: string;
  barType?: string;
  axes: SweepAxis[];
}

/** Parse a comma-separated axis, de-duplicating values and reporting junk. */
export function parseAxisValues(text: string): { values: number[]; invalid: string[] } {
  const values: number[] = [];
  const invalid: string[] = [];
  for (const token of text.split(",")) {
    const trimmed = token.trim();
    if (!trimmed) continue;
    const value = Number(trimmed);
    if (!Number.isFinite(value)) {
      invalid.push(trimmed);
      continue;
    }
    if (!values.includes(value)) values.push(value);
  }
  return { values, invalid };
}

/** Cartesian product size for one or two axes; zero when an axis is empty. */
export function variantCount(axes: SweepAxis[]): number {
  if (axes.length === 0) return 0;
  return axes.reduce((total, axis) => total * (axis.values.length || 0), 1);
}

/**
 * Build the POST /api/experiments body. It mirrors the backend contract exactly:
 * a base RunConfig plus 1–2 axes whose values are written into the base config.
 */
export function buildExperimentRequest(input: SweepRequestInput) {
  const axes = input.axes
    .filter((axis) => axis.path && axis.values.length > 0)
    .map((axis) => ({ path: axis.path, values: [...axis.values] }));
  return {
    name: input.name.trim() || "Parameter sweep",
    base: {
      strategy: {
        instrument_id: input.instrumentId,
        bar_type: input.barType ?? "1m",
        builtin_id: input.builtinId,
        builtin_params: { ...input.builtinDefaults },
      },
      execution: { profile: "conservative" },
      risk: { sizing: { mode: "fixed_stake", value: 100, bankroll_usd: 1000 } },
      evaluation: { date_range: { from: input.from, to: input.to } },
    },
    axes,
  };
}

/** Default sweep values come from the parameter's own default/bounds. */
export function defaultSweepValues(parameter: IndicatorParameter | null): number[] {
  if (!parameter || typeof parameter.default !== "number" || !Number.isFinite(parameter.default)) {
    return [];
  }
  const base = parameter.default;
  const step =
    typeof parameter.step === "number" && Number.isFinite(parameter.step) && parameter.step > 0
      ? parameter.step
      : 1;
  const candidates = [base, base + step, base + 2 * step];
  const min = typeof parameter.min === "number" ? parameter.min : -Infinity;
  const max = typeof parameter.max === "number" ? parameter.max : Infinity;
  return candidates.filter(
    (value, index) => value >= min && value <= max && candidates.indexOf(value) === index,
  );
}
