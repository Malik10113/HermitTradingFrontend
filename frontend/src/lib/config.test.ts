import { describe, expect, it } from "vitest";
import {
  buildBacktestConfig,
  sizingControlError,
  sizingFromPayload,
  sizingFromStored,
  sizingToPayload,
  type SizingState,
  type BuildConfigArgs,
} from "../lib/config";
import { validateConfigJson } from "./strategyValidation";

const sizing: SizingState = { mode: "fixed_stake", value: 100, bankroll: 1000 };

function args(overrides: Partial<BuildConfigArgs> = {}): BuildConfigArgs {
  return {
    instrumentId: "x-YES.POLYMARKET",
    barType: "1m",
    indicators: [],
    authoring: "quick",
    builtinId: "nautilus_ema_cross",
    builtinParams: { fast_period: 12, slow_period: 26 },
    direction: "both",
    advancedConfig: null,
    profile: "conservative",
    feeBps: 0,
    sizing,
    maxTrades: 100,
    from: "2024-10-01",
    to: "2024-11-01",
    ...overrides,
  };
}

describe("backtest config builder", () => {
  it("uses builtin_id and params in quick mode", () => {
    const config = buildBacktestConfig(args());
    expect(config.strategy.builtin_id).toBe("nautilus_ema_cross");
    expect(config.strategy.builtin_params).toEqual({ fast_period: 12, slow_period: 26 });
    expect(config.strategy.long_entry).toBeUndefined();
    expect(config.execution.profile).toBe("conservative");
    expect(config.execution.slippage_bps).toBe(10);
    expect(config.evaluation.date_range).toEqual({ from: "2024-10-01", to: "2024-11-01" });
  });

  it("keeps a builtin_id written in advanced JSON instead of stripping it", () => {
    const config = buildBacktestConfig(
      args({
        authoring: "advanced",
        advancedConfig: {
          strategy: {
            instrument_id: "ignored",
            bar_type: "ignored",
            builtin_id: "sma_trend",
            builtin_params: { trend_period: 50 },
          },
        },
      }),
    );
    expect(config.strategy.builtin_id).toBe("sma_trend");
    expect(config.strategy.builtin_params).toEqual({ trend_period: 50 });
    expect(config.strategy.instrument_id).toBe("x-YES.POLYMARKET");
  });

  it("merges advanced indicators with chart instances without dropping rule references", () => {
    const config = buildBacktestConfig(
      args({
        authoring: "advanced",
        indicators: [{ instance_id: "ema20", type: "ema", params: { period: 20 } }],
        advancedConfig: {
          strategy: {
            instrument_id: "ignored",
            bar_type: "1m",
            indicators: [
              { instance_id: "ema50", type: "ema", params: { period: 50 } },
              { instance_id: "ema20", type: "ema", params: { period: 21 } },
            ],
            long_entry: { crosses_above: ["indicator:ema20:value", "indicator:ema50:value"] },
          },
        },
      }),
    );
    expect(config.strategy.indicators).toEqual([
      { instance_id: "ema50", type: "ema", params: { period: 50 } },
      { instance_id: "ema20", type: "ema", params: { period: 20 } },
    ]);
  });

  it("sends risk-pct sizing with a USD bankroll", () => {
    const config = buildBacktestConfig(
      args({ sizing: { mode: "risk_pct", value: 2, bankroll: 5000 } }),
    );
    expect(config.risk.sizing).toEqual({ mode: "risk_pct", value: 2, bankroll_usd: 5000 });
  });

  it("sends balance-pct sizing with a bankroll base and no stake caps when unset", () => {
    const config = buildBacktestConfig(
      args({ sizing: { mode: "balance_pct", value: 2, bankroll: 1000 } }),
    );
    expect(config.risk.sizing).toEqual({ mode: "balance_pct", value: 2, bankroll_usd: 1000 });
    expect(Object.keys(config.risk.sizing)).not.toContain("min_stake_usd");
    expect(Object.keys(config.risk.sizing)).not.toContain("max_stake_pct");
  });

  it("round-trips balance-pct sizing with caps through payload and rail state", () => {
    const state: SizingState = {
      mode: "balance_pct",
      value: 2,
      bankroll: 1000,
      minStakeUsd: 1,
      maxStakePct: 5,
    };
    const config = buildBacktestConfig(args({ sizing: state }));
    expect(config.risk.sizing).toEqual({
      mode: "balance_pct",
      value: 2,
      bankroll_usd: 1000,
      min_stake_usd: 1,
      max_stake_pct: 5,
    });
    // Reopening the payload (preset or shared URL) restores the same rail state...
    const restored = sizingFromPayload(JSON.parse(JSON.stringify(config.risk.sizing)));
    expect(restored).toEqual(state);
    // ...and rebuilding the config reproduces the identical payload.
    const rebuilt = buildBacktestConfig(args({ sizing: restored ?? state }));
    expect(rebuilt.risk.sizing).toEqual(config.risk.sizing);
  });

  it("round-trips capless sizing without inventing cap fields", () => {
    const state: SizingState = { mode: "risk_pct", value: 2, bankroll: 5000 };
    const payload = sizingToPayload(state);
    expect(payload).toEqual({ mode: "risk_pct", value: 2, bankroll_usd: 5000 });
    const restored = sizingFromPayload(JSON.parse(JSON.stringify(payload)));
    expect(restored).toEqual(state);
    expect(restored?.minStakeUsd).toBeUndefined();
    expect(restored?.maxStakePct).toBeUndefined();
  });

  it("omits unset or empty caps and never sends null or zero placeholders", () => {
    const payload = sizingToPayload({
      mode: "fixed_stake",
      value: 100,
      bankroll: 1000,
      minStakeUsd: undefined,
      maxStakePct: undefined,
    });
    expect(payload).toEqual({ mode: "fixed_stake", value: 100 });
    expect(Object.keys(payload)).toEqual(["mode", "value"]);
    const stored = sizingFromStored(
      JSON.parse(JSON.stringify({ mode: "fixed_stake", value: 100, bankroll: 1000 })),
    );
    expect(stored).toEqual({ mode: "fixed_stake", value: 100, bankroll: 1000 });
    expect(sizingToPayload(stored as SizingState)).not.toHaveProperty("max_stake_pct");
  });

  it("rejects out-of-range sizing values and caps in the rail", () => {
    const base: SizingState = { mode: "balance_pct", value: 2, bankroll: 1000 };
    expect(sizingControlError(base)).toBeNull();
    expect(sizingControlError({ ...base, value: 100 })).toBeNull();
    expect(sizingControlError({ ...base, value: 0 })).not.toBeNull();
    expect(sizingControlError({ ...base, value: 100.5 })).not.toBeNull();
    expect(sizingControlError({ ...base, value: Number.NaN })).not.toBeNull();
    expect(sizingControlError({ ...base, minStakeUsd: 0 })).not.toBeNull();
    expect(sizingControlError({ ...base, minStakeUsd: -1 })).not.toBeNull();
    expect(sizingControlError({ ...base, maxStakePct: 0 })).not.toBeNull();
    expect(sizingControlError({ ...base, maxStakePct: 101 })).not.toBeNull();
    expect(sizingControlError({ ...base, maxStakePct: 5, minStakeUsd: 1 })).toBeNull();
    // Caps apply to every mode, not only balance %.
    expect(
      sizingControlError({ mode: "fixed_stake", value: 100, bankroll: 1000, maxStakePct: 150 }),
    ).not.toBeNull();
  });

  it("bounds risk % to (0, 100] in the rail and the advanced JSON validator", () => {
    const risk: SizingState = { mode: "risk_pct", value: 2, bankroll: 1000 };
    expect(sizingControlError(risk)).toBeNull();
    expect(sizingControlError({ ...risk, value: 100 })).toBeNull();
    expect(sizingControlError({ ...risk, value: 150 })).not.toBeNull();
    expect(sizingControlError({ ...risk, value: 0 })).not.toBeNull();

    const base = buildBacktestConfig(args());
    const issues = validateConfigJson(
      JSON.stringify({ ...base, risk: { ...base.risk, sizing: { mode: "risk_pct", value: 150 } } }),
      [],
    ).issues;
    expect(issues.map((i) => i.path)).toContain("risk.sizing.value");
    const ok = validateConfigJson(
      JSON.stringify({ ...base, risk: { ...base.risk, sizing: { mode: "risk_pct", value: 100 } } }),
      [],
    ).issues;
    expect(ok.map((i) => i.path)).not.toContain("risk.sizing.value");
  });

  it("validates advanced JSON balance-pct sizing and caps with field paths", () => {
    const base = buildBacktestConfig(args());
    const issuePaths = (sizing: unknown) =>
      validateConfigJson(
        JSON.stringify({ ...base, risk: { ...base.risk, sizing } }),
        [],
      ).issues.map((i) => i.path);
    // Baseline: the builder's own output validates cleanly, so any issue below is the sizing.
    expect(issuePaths({ mode: "fixed_stake", value: 100 })).toEqual([]);
    expect(issuePaths({ mode: "balance_pct", value: 150 })).toContain("risk.sizing.value");
    expect(issuePaths({ mode: "balance_pct", value: 2, min_stake_usd: 0 })).toContain(
      "risk.sizing.min_stake_usd",
    );
    expect(issuePaths({ mode: "balance_pct", value: 2, max_stake_pct: 101 })).toContain(
      "risk.sizing.max_stake_pct",
    );
    expect(issuePaths({ mode: "balance_pct", value: 2, max_stake_pct: null })).toContain(
      "risk.sizing.max_stake_pct",
    );
    expect(
      issuePaths({ mode: "balance_pct", value: 2, bankroll_usd: 1000, min_stake_usd: 1, max_stake_pct: 5 }),
    ).not.toContain("risk.sizing.value");
  });

  it("forces zero fees for the Frictionless profile", () => {
    const config = buildBacktestConfig(args({ profile: "frictionless", feeBps: 25 }));
    expect(config.execution.fee_bps).toBe(0);
    expect(config.execution.slippage_bps).toBe(0);
    expect(config.execution.min_abs_slippage).toBe(0);
  });

  it("strips chart-only indicator fields from the run payload", () => {
    const config = buildBacktestConfig(
      args({
        indicators: [
          {
            instance_id: "ema20",
            type: "ema",
            params: { period: 20 },
            color: "#56B4E9",
            visible: true,
          },
        ],
      }),
    );
    expect(config.strategy.indicators).toEqual([
      { instance_id: "ema20", type: "ema", params: { period: 20 } },
    ]);
  });

  it("keeps the direction declared in advanced JSON", () => {
    const config = buildBacktestConfig(
      args({
        authoring: "advanced",
        direction: "long",
        advancedConfig: {
          strategy: {
            instrument_id: "ignored",
            bar_type: "ignored",
            direction: "short",
            builtin_id: "sma_trend",
          },
        },
      }),
    );
    expect(config.strategy.direction).toBe("short");
  });

  it("falls back to the rail direction in advanced mode without one", () => {
    const config = buildBacktestConfig(
      args({
        authoring: "advanced",
        direction: "both",
        advancedConfig: {
          strategy: { instrument_id: "ignored", bar_type: "ignored", builtin_id: "sma_trend" },
        },
      }),
    );
    expect(config.strategy.direction).toBe("both");
  });

  it("preserves advanced execution overrides for slippage, book and fill timing", () => {
    const config = buildBacktestConfig(
      args({
        authoring: "advanced",
        profile: "book",
        feeBps: 3,
        advancedConfig: {
          execution: {
            slippage_bps: 42,
            min_abs_slippage: 0.004,
            book_staleness_s: 15,
            max_depth_levels: 4,
            fill_timing: "same_bar_close",
          },
        },
      }),
    );
    expect(config.execution.slippage_bps).toBe(42);
    expect(config.execution.min_abs_slippage).toBe(0.004);
    expect(config.execution.book_staleness_s).toBe(15);
    expect(config.execution.max_depth_levels).toBe(4);
    expect(config.execution.fill_timing).toBe("same_bar_close");
    expect(config.execution.profile).toBe("book");
    expect(config.execution.fee_bps).toBe(3);
  });
});
