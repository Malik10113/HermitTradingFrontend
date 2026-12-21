import type {
  BacktestConfig,
  EvaluationSection,
  ExecutionProfile,
  ExecutionSection,
  IndicatorInstance,
  RiskSection,
  Sizing,
  StrategySection,
} from "../api/types";
import { defaultExecution } from "./execution";

export type SizingMode = "fixed_stake" | "risk_pct" | "balance_pct";

export const SIZING_MODES: readonly SizingMode[] = ["fixed_stake", "risk_pct", "balance_pct"];

export interface SizingState {
  mode: SizingMode;
  value: number;
  bankroll: number;
  /** Optional; undefined means "not set" and is omitted from the payload. */
  minStakeUsd?: number;
  /** Optional; undefined means "not set" and is omitted from the payload. */
  maxStakePct?: number;
}

function finiteOrUndefined(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

/** Whether a sizing mode sends a bankroll (risk % and balance % both need a base). */
export function sizingUsesBankroll(mode: SizingMode): boolean {
  return mode === "risk_pct" || mode === "balance_pct";
}

/**
 * The `risk.sizing` payload for a rail state. Caps are optional and omitted
 * when unset: no null or zero placeholders are ever sent.
 */
export function sizingToPayload(state: SizingState): Sizing {
  const payload: Sizing = { mode: state.mode, value: state.value };
  if (sizingUsesBankroll(state.mode)) payload.bankroll_usd = state.bankroll;
  const minStake = finiteOrUndefined(state.minStakeUsd);
  if (minStake !== undefined) payload.min_stake_usd = minStake;
  const maxPct = finiteOrUndefined(state.maxStakePct);
  if (maxPct !== undefined) payload.max_stake_pct = maxPct;
  return payload;
}

/**
 * Reads a `risk.sizing` payload (preset, shared URL or advanced JSON) back into
 * rail state. Returns null when there is no usable numeric value.
 */
export function sizingFromPayload(raw: unknown): SizingState | null {
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) return null;
  const record = raw as Record<string, unknown>;
  const value = finiteOrUndefined(record.value);
  if (value === undefined) return null;
  const mode: SizingMode =
    record.mode === "risk_pct" || record.mode === "balance_pct" ? record.mode : "fixed_stake";
  return {
    mode,
    value,
    bankroll: finiteOrUndefined(record.bankroll_usd) ?? 1000,
    minStakeUsd: finiteOrUndefined(record.min_stake_usd),
    maxStakePct: finiteOrUndefined(record.max_stake_pct),
  };
}

/** Reads the rail's remembered sizing (the SizingState shape) from storage. */
export function sizingFromStored(raw: unknown): SizingState | null {
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) return null;
  const record = raw as Record<string, unknown>;
  const value = finiteOrUndefined(record.value);
  if (value === undefined) return null;
  const mode: SizingMode =
    record.mode === "risk_pct" || record.mode === "balance_pct" ? record.mode : "fixed_stake";
  return {
    mode,
    value,
    bankroll: finiteOrUndefined(record.bankroll) ?? 1000,
    minStakeUsd: finiteOrUndefined(record.minStakeUsd),
    maxStakePct: finiteOrUndefined(record.maxStakePct),
  };
}

/**
 * Validation message for the rail's sizing controls, or null when valid. Mirrors
 * the backend bounds: risk % and balance % in (0, 100], minimum stake > 0,
 * maximum stake % in (0, 100]. Unset caps (undefined) are valid.
 */
export function sizingControlError(state: SizingState): string | null {
  if (!Number.isFinite(state.value) || state.value <= 0) {
    return "Sizing value must be greater than zero.";
  }
  if (state.mode === "balance_pct" && state.value > 100) {
    return "Balance % must be at most 100.";
  }
  if (state.mode === "risk_pct" && state.value > 100) {
    return "Risk % must be at most 100.";
  }
  if (state.minStakeUsd !== undefined && !(state.minStakeUsd > 0)) {
    return "Minimum stake must be greater than zero.";
  }
  if (
    state.maxStakePct !== undefined &&
    !(state.maxStakePct > 0 && state.maxStakePct <= 100)
  ) {
    return "Maximum stake % must be greater than 0 and at most 100.";
  }
  return null;
}

/**
 * The strategy rail's remembered defaults. A preset whose sizing, fee and cost
 * overrides match these needs no extra URL state to reopen faithfully.
 */
export const RAIL_DEFAULT_FEE_BPS = 0;
export const RAIL_DEFAULT_MAX_TRADES = 100;
export const RAIL_DEFAULT_SIZING: SizingState = {
  mode: "fixed_stake",
  value: 100,
  bankroll: 1000,
};

export interface BuildConfigArgs {
  instrumentId: string;
  barType: string;
  indicators: IndicatorInstance[];
  authoring: "quick" | "advanced";
  builtinId: string;
  builtinParams: Record<string, number | boolean | string>;
  direction: "long" | "short" | "both";
  advancedConfig: unknown | null;
  profile: ExecutionProfile;
  feeBps: number;
  slippageBps?: number;
  minAbsSlippage?: number;
  sizing: SizingState;
  maxTrades: number;
  from: string;
  to: string;
  split?: EvaluationSection["split"];
  acknowledgedWarnings?: string[];
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

export function buildBacktestConfig(args: BuildConfigArgs): BacktestConfig {
  const advanced = asRecord(args.advancedConfig);
  const advancedStrategy = asRecord(advanced?.strategy) ?? {};
  const advancedExecution = asRecord(advanced?.execution) ?? {};
  const advancedRisk = asRecord(advanced?.risk) ?? {};
  const advancedEvaluation = asRecord(advanced?.evaluation) ?? {};

  const advancedIndicators = Array.isArray(advancedStrategy.indicators)
    ? (advancedStrategy.indicators as IndicatorInstance[])
    : [];
  const indicatorMap = new Map<string, IndicatorInstance>();
  for (const indicator of advancedIndicators) {
    indicatorMap.set(indicator.instance_id, indicator);
  }
  for (const indicator of args.indicators) {
    indicatorMap.set(indicator.instance_id, indicator);
  }

  const strategyIndicators = Array.from(indicatorMap.values()).map((indicator) => ({
    instance_id: indicator.instance_id,
    type: indicator.type,
    params: indicator.params,
  }));

  const advancedDirection = advancedStrategy.direction;
  const keepAdvancedDirection =
    args.authoring === "advanced" &&
    (advancedDirection === "long" ||
      advancedDirection === "short" ||
      advancedDirection === "both");
  // In advanced mode the Direction control is hidden, so the JSON owns it; a
  // config without an explicit direction falls back to the rail's value.
  const direction = keepAdvancedDirection
    ? (advancedDirection as StrategySection["direction"])
    : args.direction;

  const strategy: StrategySection = {
    ...(advancedStrategy as Partial<StrategySection>),
    instrument_id: args.instrumentId,
    bar_type: args.barType,
    indicators: strategyIndicators,
    direction,
  };

  if (args.authoring === "quick") {
    delete strategy.long_entry;
    delete strategy.long_exit;
    delete strategy.short_entry;
    delete strategy.short_exit;
    strategy.builtin_id = args.builtinId;
    strategy.builtin_params = args.builtinParams;
    strategy.settlement = strategy.settlement ?? "hold_to_expiry";
  }
  // Advanced mode keeps whatever the JSON declares, including a builtin_id
  // with no rule tree; it never strips the authoring path into an empty config.

  const baseExecution = defaultExecution(args.profile, args.feeBps);
  const execution: ExecutionSection =
    args.authoring === "advanced"
      ? {
          // Advanced JSON owns the cost fields (slippage, minimum absolute
          // slippage, book staleness/depth, fill timing); the rail still owns
          // the profile and the fee override so its visible controls stay
          // truthful. Quick mode re-derives the costs from the profile.
          ...baseExecution,
          ...(advancedExecution as Partial<ExecutionSection>),
          profile: args.profile,
          fee_bps: args.profile === "frictionless" ? 0 : args.feeBps,
        }
      : {
          ...(advancedExecution as Partial<ExecutionSection>),
          ...baseExecution,
          profile: args.profile,
          fee_bps: args.profile === "frictionless" ? 0 : args.feeBps,
        };
  if (args.slippageBps !== undefined) execution.slippage_bps = args.slippageBps;
  if (args.minAbsSlippage !== undefined) execution.min_abs_slippage = args.minAbsSlippage;

  const risk: RiskSection = {
    ...(advancedRisk as Partial<RiskSection>),
    sizing: sizingToPayload(args.sizing),
    max_trades: args.maxTrades,
  };

  const evaluation: EvaluationSection = {
    ...(advancedEvaluation as Partial<EvaluationSection>),
    date_range: {
      ...(asRecord(advancedEvaluation.date_range) ?? {}),
      from: args.from || undefined,
      to: args.to || undefined,
    },
    ...(args.split ? { split: args.split } : {}),
  };

  return {
    strategy,
    execution,
    risk,
    evaluation,
    acknowledged_warnings: args.acknowledgedWarnings ?? [],
  };
}

export function prettyConfig(config: unknown): string {
  return JSON.stringify(config, null, 2);
}

export function makeInstanceId(type: string, existing: IndicatorInstance[]): string {
  const base = type.toLowerCase().replace(/[^a-z0-9]+/g, "");
  const used = new Set(existing.map((indicator) => indicator.instance_id));
  if (!used.has(base)) return base;
  let index = 2;
  while (used.has(`${base}${index}`)) index += 1;
  return `${base}${index}`;
}

/** Default parameters for a newly added indicator, from the registry spec. */
export function defaultParams(
  spec: { parameters?: Array<{ name: string; default: number | boolean }> },
): Record<string, number | boolean> {
  const params: Record<string, number | boolean> = {};
  for (const parameter of spec.parameters ?? []) {
    params[parameter.name] = parameter.default;
  }
  return params;
}
