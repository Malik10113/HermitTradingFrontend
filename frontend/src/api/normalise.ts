/**
 * The backend emits the wire contract plus a few compact aliases (`items`,
 * `summary`, `first_ts`, `available_from_utc`, …). Normalise once here so the
 * rest of the UI sees one canonical shape; never infer a value that is absent.
 */
import type {
  BarsResponse,
  BuiltinStrategy,
  CompareResponse,
  CostBreakdown,
  Diagnostics,
  EffectiveExecution,
  EquityPoint,
  Experiment,
  ExperimentListResponse,
  FactorDefinition,
  FactorGroup,
  FactorModelSummaryResponse,
  FactorRegressionCoefficient,
  HoldoutState,
  IndicatorParameter,
  IndicatorSpec,
  Instrument,
  InstrumentListResponse,
  InstrumentQuality,
  LifecycleMeta,
  LifecyclePhase,
  MarketConsensusResponse,
  MarketConsensusRow,
  Metrics,
  MonthlyLeaderboardCohort,
  MonthlyTopTraderPeriod,
  MonthlyTopTraderRow,
  MonthlyTopTradersResponse,
  PhaseMetric,
  Preset,
  PresetListResponse,
  PositionWindow,
  RegressionEvalMetrics,
  RunDetail,
  RunListResponse,
  SignalPoint,
  SavedStrategy,
  SearchResponse,
  StrategiesResponse,
  TopTraderRow,
  TopTradersResponse,
  Trade,
  TraderFactorContribution,
  TraderLeagueBreakdown,
  TraderProfileResponse,
  TraderRankingMetric,
  TraderRecentMarket,
} from "./types";

function record(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function array(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function str(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function bool(value: unknown): boolean | null {
  return typeof value === "boolean" ? value : null;
}

export function tokenOf(instrument: Partial<Instrument> | null | undefined): "YES" | "NO" | null {
  if (!instrument) return null;
  if (instrument.token_index === 0) return "YES";
  if (instrument.token_index === 1) return "NO";
  if (instrument.selection === "YES" || instrument.selection === "NO") return instrument.selection;
  if (instrument.instrument_id?.endsWith("-YES.POLYMARKET")) return "YES";
  if (instrument.instrument_id?.endsWith("-NO.POLYMARKET")) return "NO";
  return null;
}

/**
 * A Polymarket token names one leg of a match, not just the market question.
 * Build the match context only from the fields the wire record already carries;
 * when any part is missing the caller falls back to the question unchanged.
 */
function matchContextLabel(instrument: Partial<Instrument>): string | null {
  const home = instrument.home_name;
  const away = instrument.away_name;
  if (!home || !away) return null;
  const leg = instrument.outcome ?? instrument.selection;
  if (leg === "home") return `${home} vs ${away} — ${home} wins`;
  if (leg === "away") return `${home} vs ${away} — ${away} wins`;
  if (leg === "draw") return `${home} vs ${away} — Draw`;
  return null;
}

export function instrumentLabel(instrument: Partial<Instrument> | null | undefined): string {
  if (!instrument) return "No instrument";
  const base =
    matchContextLabel(instrument) ??
    (instrument.home_name && instrument.away_name
      ? `${instrument.home_name} vs ${instrument.away_name}`
      : null) ??
    instrument.question ??
    instrument.market_slug ??
    instrument.instrument_id ??
    "Instrument";
  const token = tokenOf(instrument);
  return token ? `${base} · ${token}` : base;
}

export function normaliseInstrument(raw: unknown): Instrument {
  const source = record(raw);
  const token = tokenOf(source as Partial<Instrument>);
  const leg = str(source.outcome) ?? str(source.selection);
  const settlement = record(source.settlement);
  const settlementValue =
    num(source.settlement_value) ??
    num(token === "NO" ? settlement.no_settlement : settlement.yes_settlement);
  const precision = num(source.price_precision);
  const coverage = record(source.coverage);
  const from = str(coverage.from) ?? str(source.first_ts);
  const to = str(coverage.to) ?? str(source.last_ts);

  return {
    ...(source as unknown as Instrument),
    selection: token ?? (str(source.selection) as Instrument["selection"]),
    outcome: leg,
    token_index: num(source.token_index),
    price_precision: precision,
    price_tick:
      num(source.price_tick) ?? (precision != null ? Number(`1e-${precision}`) : null),
    first_ts: str(source.first_ts),
    last_ts: str(source.last_ts),
    coverage: from || to ? { from, to } : null,
    settlement: Object.keys(settlement).length > 0 ? (settlement as Instrument["settlement"]) : null,
    settlement_value: settlementValue as 0 | 1 | null,
    settlement_known:
      bool(source.settlement_known) ?? (settlementValue != null ? true : null),
    settled_ts: str(source.settled_ts) ?? str(settlement.settled_ts_utc),
    lifecycle: Object.keys(record(source.lifecycle)).length > 0
      ? (record(source.lifecycle) as unknown as LifecycleMeta)
      : null,
  };
}

export function normaliseInstrumentList(raw: unknown): InstrumentListResponse {
  const source = record(raw);
  const items = Array.isArray(raw)
    ? raw
    : array(source.items ?? source.instruments);
  return {
    instruments: items.map(normaliseInstrument),
    total: num(source.total) ?? items.length,
    has_more: bool(source.has_more) ?? false,
  };
}

export function normaliseSearch(raw: unknown): SearchResponse {
  const source = record(raw);
  const items = array(source.items ?? source.instruments ?? source.results);
  return {
    results: items.map((item) => {
      const hit = normaliseInstrument(item);
      return {
        instrument_id: hit.instrument_id,
        label: instrumentLabel(hit),
        league: hit.league ?? null,
        match_key: hit.match_key ?? null,
        selection: tokenOf(hit),
        score: num(record(item).score),
        coverage: hit.coverage ?? null,
      };
    }),
    total: num(source.total) ?? items.length,
  };
}

export function normaliseQuality(raw: unknown): InstrumentQuality {
  const source = record(raw);
  const warnings = array(source.warnings).map((warning) =>
    typeof warning === "string"
      ? warning
      : str(record(warning).message) ?? str(record(warning).code) ?? "data warning",
  );
  const gaps = Array.isArray(source.gaps)
    ? array(source.gaps).map((gap) => {
        const entry = record(gap);
        return {
          from: str(entry.from) ?? "",
          to: str(entry.to) ?? "",
          duration_s: num(entry.duration_s),
        };
      })
    : null;
  const longestGapMinutes = num(source.longest_gap_minutes);
  return {
    instrument_id: str(source.instrument_id) ?? "",
    available_from: str(source.available_from) ?? str(source.available_from_utc),
    available_to: str(source.available_to) ?? str(source.available_to_utc),
    trade_count: num(source.trade_count),
    bar_count: num(source.bar_count),
    active_minutes: num(source.active_minutes),
    active_minute_pct: num(source.active_minute_pct) ?? num(source.active_minutes_pct),
    longest_gap_s:
      num(source.longest_gap_s) ?? (longestGapMinutes != null ? longestGapMinutes * 60 : null),
    median_trade_usd:
      num(source.median_trade_usd) ?? num(source.median_trade_size_usd),
    quality_grade: str(source.quality_grade),
    warnings,
    gaps,
    settlement_known: bool(source.settlement_known),
    settlement_value: num(source.settlement_value) as 0 | 1 | null,
    data_version: str(source.data_version),
  };
}

export function normaliseParameter(raw: unknown): IndicatorParameter {
  const source = record(raw);
  return {
    ...(source as unknown as IndicatorParameter),
    name: str(source.name) ?? str(source.key) ?? "parameter",
  };
}

export function normaliseIndicatorSpecs(raw: unknown): IndicatorSpec[] {
  const source = record(raw);
  const items = Array.isArray(raw) ? raw : array(source.indicators);
  return items.map((item) => {
    const spec = record(item);
    return {
      ...(spec as unknown as IndicatorSpec),
      id: str(spec.id) ?? "",
      label: str(spec.label) ?? str(spec.id) ?? "Indicator",
      pane: spec.pane === "separate" ? "separate" : "overlay",
      parameters: array(spec.parameters ?? spec.params).map(normaliseParameter),
      outputs: (spec.outputs as IndicatorSpec["outputs"]) ?? ["value"],
      warmup: num(spec.warmup),
      description: str(spec.description),
    };
  });
}

export function normaliseBuiltin(raw: unknown): BuiltinStrategy {
  const source = record(raw);
  const parameters = array(source.parameters ?? source.params).map(normaliseParameter);
  return {
    ...(source as unknown as BuiltinStrategy),
    id: str(source.id) ?? "",
    label: str(source.label) ?? str(source.id) ?? "Built-in",
    parameters,
    params: parameters,
  } as BuiltinStrategy;
}

export function normaliseStrategies(raw: unknown): StrategiesResponse {
  if (Array.isArray(raw)) {
    const builtins = raw
      .filter((item) => {
        const entry = record(item);
        return !!entry.id && !("strategy" in entry) && !("config" in entry);
      })
      .map(normaliseBuiltin);
    const saved = raw
      .filter((item) => {
        const entry = record(item);
        return !!("strategy" in entry || "config" in entry);
      })
      .map(normaliseSavedStrategy);
    return { builtins, saved };
  }
  const source = record(raw);
  return {
    builtins: array(source.builtins ?? source.strategies).map(normaliseBuiltin),
    saved: array(source.saved).map(normaliseSavedStrategy),
  };
}

function normaliseSavedStrategy(raw: unknown): SavedStrategy {
  const source = record(raw);
  return {
    id: str(source.id) ?? "",
    label: str(source.label) ?? str(source.name) ?? "Saved strategy",
    strategy: (source.strategy ?? source.config) as SavedStrategy["strategy"],
    created_at: str(source.created_at),
    updated_at: str(source.updated_at),
  };
}

export function normaliseMetrics(raw: unknown): Metrics | null {
  const source = record(raw);
  if (Object.keys(source).length === 0) return null;
  const grossSource = record(source.gross);
  const netSource = record(source.net);
  const metrics: Metrics = {
    ...(source as Metrics),
    gross: Object.keys(grossSource).length > 0 ? (grossSource as Metrics) : undefined,
    net: Object.keys(netSource).length > 0 ? (netSource as Metrics) : undefined,
  };
  const minutes = num(source.avg_holding_minutes);
  metrics.avg_entry_probability =
    num(source.avg_entry_probability) ?? num(source.avg_entry_prob);
  metrics.avg_exit_probability =
    num(source.avg_exit_probability) ?? num(source.avg_exit_prob);
  metrics.avg_probability_move_pts =
    num(source.avg_probability_move_pts) ?? num(source.avg_yes_points_captured);
  metrics.avg_holding_period_s =
    num(source.avg_holding_period_s) ?? (minutes != null ? minutes * 60 : null);
  metrics.net_return_pct = num(source.net_return_pct) ?? num(source.return_pct);
  metrics.gross_return_pct = num(source.gross_return_pct);
  metrics.sharpe = num(source.sharpe);
  metrics.max_drawdown_pct = num(source.max_drawdown_pct);
  metrics.trade_count = num(source.trade_count);
  metrics.win_rate = num(source.win_rate);
  metrics.profit_factor = num(source.profit_factor);
  metrics.expectancy_usd = num(source.expectancy_usd);
  metrics.fees_usd = num(source.fees_usd);
  metrics.slippage_usd = num(source.slippage_usd);
  metrics.held_to_settlement_count = num(source.held_to_settlement_count);
  metrics.early_exit_count = num(source.early_exit_count);
  return metrics;
}

export function normaliseDiagnostics(raw: unknown): Diagnostics | null {
  const source = record(raw);
  if (Object.keys(source).length === 0) return null;
  const holdingMinutes = num(source.avg_holding_minutes);
  const signalMinutes = num(source.avg_minutes_between_signals);
  const warnings = array(source.warnings).map((warning) =>
    typeof warning === "string"
      ? warning
      : {
          code: str(record(warning).code) ?? "warning",
          message: str(record(warning).message) ?? "data warning",
        },
  );
  return {
    ...(source as Diagnostics),
    avg_holding_time_s:
      num(source.avg_holding_time_s) ??
      (holdingMinutes != null ? holdingMinutes * 60 : null),
    avg_time_between_signals_s:
      num(source.avg_time_between_signals_s) ??
      (signalMinutes != null ? signalMinutes * 60 : null),
    warnings,
  };
}

function normaliseTrade(raw: unknown, index: number): Trade {
  const source = record(raw);
  const token: "YES" | "NO" = source.token === "NO" ? "NO" : "YES";
  const payloadSide = source.side === "SELL" ? "SELL" : "BUY";
  const rawDirection = str(source.direction);
  const rawSide = str(source.side);
  const direction: Trade["direction"] =
    rawDirection === "long" || rawDirection === "short"
      ? rawDirection
      : rawSide === "long" || rawSide === "short"
        ? rawSide
        : null;
  const intent =
    str(source.intent) ??
    (direction === "short"
      ? "open_short"
      : direction === "long"
        ? "open_long"
        : null);
  let entryContext: Record<string, unknown> | null = null;
  if (typeof source.entry_context === "string") {
    try {
      entryContext = record(JSON.parse(source.entry_context));
    } catch {
      entryContext = null;
    }
  } else if (source.entry_context && typeof source.entry_context === "object") {
    entryContext = record(source.entry_context);
  }
  return {
    ...(source as unknown as Trade),
    trade_id: str(source.trade_id) ?? `T-${String(index + 1).padStart(4, "0")}`,
    side: payloadSide,
    // The artifact may omit the closing order side; an absent field stays
    // absent so the trade table shows "not available" rather than guessing.
    close_side:
      source.close_side === "BUY" || source.close_side === "SELL"
        ? source.close_side
        : null,
    direction,
    token,
    intent,
    entry_ts: str(source.entry_ts) ?? "",
    exit_ts: str(source.exit_ts),
    entry_price: num(source.entry_price),
    exit_price: num(source.exit_price),
    contracts: num(source.contracts) ?? num(source.quantity),
    fees_usd: num(source.fees_usd),
    gross_pnl_usd: num(source.gross_pnl_usd),
    net_pnl_usd: num(source.net_pnl_usd),
    slippage_usd: num(source.slippage_usd),
    held_to_settlement:
      bool(source.held_to_settlement) ?? source.exit_reason === "settlement",
    phase:
      (str(source.phase) as LifecyclePhase | null) ??
      (str(source.entry_phase) as LifecyclePhase | null),
    entry_context: entryContext,
  };
}

export function normaliseTrades(raw: unknown): Trade[] {
  return array(raw).map(normaliseTrade);
}

/**
 * Position windows come from the API artifact-derived list. An absent exit
 * timestamp stays null: an open window is never closed with an inferred time.
 */
export function normalisePositions(raw: unknown): PositionWindow[] | null {
  if (raw == null) return null;
  return array(raw).map((item) => {
    const source = record(item);
    const side = str(source.side);
    return {
      ...(source as unknown as PositionWindow),
      position_id: str(source.position_id),
      entry_ts: str(source.entry_ts) ?? "",
      exit_ts: str(source.exit_ts),
      instrument_id: str(source.instrument_id),
      token: str(source.token),
      side: side === "long" || side === "short" ? side : null,
      intent: str(source.intent),
      quantity: num(source.quantity),
      entry_price: num(source.entry_price),
      exit_price: num(source.exit_price),
      settlement: bool(source.settlement),
      exit_reason: str(source.exit_reason),
      status: str(source.status),
      entry_execution_source: str(source.entry_execution_source),
      entry_fallback_reason: str(source.entry_fallback_reason),
      exit_execution_source: str(source.exit_execution_source),
      exit_fallback_reason: str(source.exit_fallback_reason),
    };
  });
}

/**
 * Signals carry `reference_price` in the artifact; the chart contract names the
 * field `price`. Map the alias and leave a genuinely absent price null.
 */
export function normaliseSignals(raw: unknown): SignalPoint[] | null {
  if (!Array.isArray(raw)) return null;
  const points: SignalPoint[] = [];
  for (const item of raw) {
    const source = record(item);
    const tsNs = num(source.ts_ns);
    const ts =
      str(source.ts) ??
      (tsNs != null ? new Date(tsNs / 1e6).toISOString() : null);
    if (!ts) continue;
    points.push({
      ...(source as unknown as SignalPoint),
      ts,
      kind: str(source.kind) ?? str(source.action) ?? "signal",
      side: str(source.side),
      token: str(source.token),
      price: num(source.price) ?? num(source.reference_price),
      reason: str(source.reason) ?? str(source.action),
    });
  }
  return points;
}

export function normaliseEquity(raw: unknown): EquityPoint[] {
  return array(raw)
    .map((item) => {
      const source = record(item);
      const value = num(source.equity_usd) ?? num(source.equity_index);
      const ts = str(source.ts) ?? (num(source.ts_ns) != null
        ? new Date((source.ts_ns as number) / 1e6).toISOString()
        : null);
      return {
        ts: ts ?? "",
        equity_usd: value ?? Number.NaN,
        drawdown_pct: num(source.drawdown_pct),
      };
    })
    .filter((point) => point.ts && Number.isFinite(point.equity_usd));
}

export function normaliseCosts(raw: unknown): CostBreakdown | null {
  const source = record(raw);
  if (Object.keys(source).length === 0) return null;
  return {
    ...(source as CostBreakdown),
    fees_usd: num(source.fees_usd),
    spread_usd: num(source.spread_usd),
    impact_usd: num(source.impact_usd),
    slippage_usd: num(source.slippage_usd),
    total_cost_usd: num(source.total_cost_usd),
    total_cost_bps: num(source.total_cost_bps),
    fallback_rate: num(source.fallback_rate),
    requested_profile: str(source.requested_profile) as CostBreakdown["requested_profile"],
    effective_profile: str(source.effective_profile) as CostBreakdown["effective_profile"],
    fallback_reason: str(source.fallback_reason),
  };
}

export function normalisePhases(raw: unknown): PhaseMetric[] | null {
  if (Array.isArray(raw)) {
    return raw.map((item) => {
      const phase = record(item);
      return {
        phase: (str(phase.phase) ?? "unknown") as LifecyclePhase,
        trades: num(phase.trades),
        pnl_usd: num(phase.pnl_usd),
        return_pct: num(phase.return_pct),
        sharpe: num(phase.sharpe),
      };
    });
  }
  const source = record(raw);
  const entries = Object.entries(source);
  if (entries.length === 0) return null;
  return entries.map(([phase, value]) => {
    const metrics = record(value);
    return {
      phase: phase as LifecyclePhase,
      trades: num(metrics.trade_count) ?? num(metrics.trades),
      pnl_usd: num(metrics.net_pnl_usd) ?? num(metrics.pnl_usd),
      return_pct: num(metrics.return_pct),
      sharpe: num(metrics.sharpe),
    };
  });
}

export function normaliseHoldout(raw: unknown, split: unknown): HoldoutState | null {
  const source = record(raw);
  if (Object.keys(source).length === 0) return null;
  const revealCount = num(source.reveal_count) ?? 0;
  const warning = str(source.warning);
  const clean = bool(source.clean);
  return {
    revealed: bool(source.revealed) ?? revealCount > 0,
    reveal_count: revealCount,
    split: (source.split ?? split) as HoldoutState["split"],
    revealed_at: str(source.revealed_at),
    warning:
      warning ??
      (clean === false
        ? "This out-of-sample window has already been revealed; it is no longer clean."
        : null),
  };
}

export function normaliseExecution(raw: unknown, top: unknown = {}): EffectiveExecution | null {
  const source = record(raw);
  const summary = record(top);
  if (Object.keys(source).length === 0) {
    const requested = str(summary.requested_profile);
    const effective = str(summary.effective_profile);
    if (!requested && !effective) return null;
    return {
      requested: (requested ?? effective ?? "conservative") as EffectiveExecution["requested"],
      effective: (effective ?? requested ?? "conservative") as EffectiveExecution["effective"],
      fallback_reason: str(summary.fallback_reason),
    };
  }
  const coverage = record(source.book_coverage);
  const window = record(coverage.window);
  const startNs = num(window.start_ns);
  const endNs = num(window.end_ns);
  const costEstimate = record(source.cost_estimate);
  return {
    requested: (str(source.requested) ?? str(summary.requested_profile) ?? "conservative") as EffectiveExecution["requested"],
    effective: (str(source.effective) ?? str(summary.effective_profile) ?? "conservative") as EffectiveExecution["effective"],
    fallback_reason: str(source.fallback_reason) ?? str(summary.fallback_reason),
    cost_source: str(source.cost_source),
    fee_bps: num(source.fee_bps),
    slippage_bps: num(source.slippage_bps),
    min_abs_slippage: num(source.min_abs_slippage),
    book_coverage:
      Object.keys(coverage).length > 0
        ? {
            from:
              str(coverage.from) ??
              str(window.first_month) ??
              (startNs != null ? new Date(startNs / 1e6).toISOString() : null),
            to:
              str(coverage.to) ??
              str(window.last_month) ??
              (endNs != null ? new Date(endNs / 1e6).toISOString() : null),
            first_month: str(window.first_month),
            last_month: str(window.last_month),
            has_coverage: bool(coverage.has_coverage),
            snapshots: num(window.snapshots),
            reason: str(coverage.reason),
          }
        : null,
    cost_estimate:
      Object.keys(costEstimate).length > 0
        ? {
            fee_bps: num(costEstimate.fee_bps),
            slippage_bps: num(costEstimate.slippage_bps),
            min_abs_slippage: num(costEstimate.min_abs_slippage),
            per_side_bps:
              num(costEstimate.per_side_bps) ?? num(costEstimate.total_cost_bps),
            per_side_price_points:
              num(costEstimate.per_side_price_points) ?? num(costEstimate.slip_price_points),
            note: str(costEstimate.note),
          }
        : null,
  };
}

const TERMINAL = new Set(["complete", "failed", "cancelled", "orphaned"]);

export function normaliseRun(raw: unknown): RunDetail {
  const source = record(raw);
  const metricsSource = source.summary ?? source.metrics;
  const metrics = normaliseMetrics(metricsSource);
  const manifest = record(source.manifest);
  const execution = normaliseExecution(source.execution ?? manifest.execution, source);
  const config = record(source.config);
  const evaluation = record(config.evaluation);
  const status = (str(source.status) ?? "queued") as RunDetail["status"];
  const trades = source.trades != null ? normaliseTrades(source.trades) : null;
  const positions = normalisePositions(source.positions);
  const openPositions = normalisePositions(source.open_positions);
  const equitySource = source.equity ?? source.equity_index;
  const phasesSource = source.phases ?? source.phase_breakdown ?? manifest.phase_breakdown;
  const lifecycle = source.lifecycle ? (record(source.lifecycle) as unknown as LifecycleMeta) : null;
  const diagnostics = normaliseDiagnostics(source.diagnostics);

  return {
    ...(source as unknown as RunDetail),
    run_id: str(source.run_id) ?? "",
    status,
    created_at: str(source.created_at),
    started_at: str(source.started_at),
    completed_at:
      str(source.completed_at) ?? (TERMINAL.has(status) ? str(source.updated_at) : null),
    updated_at: str(source.updated_at),
    requested_profile: str(source.requested_profile) as RunDetail["requested_profile"],
    effective_profile: str(source.effective_profile) as RunDetail["effective_profile"],
    fallback_reason: str(source.fallback_reason),
    fallback_rate: num(source.fallback_rate),
    execution,
    metrics,
    metrics_scope: str(source.metrics_scope) ?? null,
    oos_hidden: bool(source.oos_hidden),
    diagnostics,
    costs: normaliseCosts(source.costs),
    phases: normalisePhases(phasesSource),
    holdout: normaliseHoldout(source.holdout, evaluation.split),
    lifecycle_version: str(source.lifecycle_version) ?? str(manifest.lifecycle_version),
    lifecycle,
    equity: equitySource != null ? normaliseEquity(equitySource) : null,
    trades,
    positions,
    open_positions: openPositions,
    signals: normaliseSignals(source.signals),
    config: Object.keys(config).length > 0 ? (config as unknown as RunDetail["config"]) : null,
    warnings:
      (source.warnings as RunDetail["warnings"]) ??
      (diagnostics?.warnings ?? null),
    phase: (str(source.phase) as RunDetail["phase"]) ?? null,
  };
}

export function normaliseRunList(raw: unknown): RunListResponse {
  const source = record(raw);
  const items = array(source.runs ?? source.items);
  return { runs: items.map(normaliseRun), total: num(source.total) ?? items.length };
}

export function normaliseCompare(raw: unknown): CompareResponse {
  const source = record(raw);
  return { runs: array(source.runs).map(normaliseRun) };
}

export function normalisePresets(raw: unknown): PresetListResponse {  const source = record(raw);
  const items = Array.isArray(raw) ? raw : array(source.items ?? source.presets);
  return {
    presets: items.map((item) => {
      const preset = record(item);
      return {
        id: str(preset.id) ?? "",
        name: str(preset.name) ?? "Preset",
        config: preset.config as Preset["config"],
        created_at: str(preset.created_at),
        updated_at: str(preset.updated_at),
      };
    }),
  };
}

export function normaliseExperiments(raw: unknown): ExperimentListResponse {
  const source = record(raw);
  const items = Array.isArray(raw) ? raw : array(source.items ?? source.experiments);
  return {
    experiments: items.map((item) => {
      const experiment = record(item);
      return {
        id: str(experiment.id) ?? str(experiment.experiment_id) ?? "",
        name: str(experiment.name),
        status: (str(experiment.status) ?? "queued") as Experiment["status"],
        completed: num(experiment.completed),
        total: num(experiment.total),
        created_at: str(experiment.created_at),
        config: (experiment.config ?? null) as Experiment["config"],
      };
    }),
  };
}

export function normaliseBars(raw: unknown): BarsResponse {
  const source = record(raw);
  return {
    instrument_id: str(source.instrument_id) ?? "",
    bar_type: str(source.bar_type) ?? "",
    data_version: str(source.data_version),
    bars: array(source.bars) as BarsResponse["bars"],
    has_more: bool(source.has_more) ?? false,
  };
}

/* ------------------------------------------------------------------------- *
 * Top-trader factor model (`/api/factors/*`)
 *
 * Every skill metric is nullable on the wire: a wallet below the
 * `min_resolved_markets` / `min_notional_usd` floors is still listed but not
 * ranked, so it has no score. Those stay `null` so the UI renders
 * "not available" instead of a zero that would read as a real result.
 *
 * Fields the wire type declares non-nullable (counts, ranking echoes, model
 * hyper-parameters) fall back to `0` / the documented server default only when
 * a malformed payload omits them; nothing here estimates a value.
 * ------------------------------------------------------------------------- */

const RANKING_METRICS: readonly TraderRankingMetric[] = [
  "shrunk_roi",
  "net_pnl_usd",
  "shrunk_clv",
];

/** Default ranking metric of the factor panel (`RANKING_METRICS[0]` upstream). */
const DEFAULT_RANKING_METRIC: TraderRankingMetric = "shrunk_roi";

function rankingMetric(value: unknown, fallback: TraderRankingMetric): TraderRankingMetric {
  const text = str(value);
  return text && (RANKING_METRICS as readonly string[]).includes(text)
    ? (text as TraderRankingMetric)
    : fallback;
}

/**
 * The catalogue's group is preserved verbatim, including a group this build
 * does not know yet: coercing it into a group it does not belong to would
 * mislabel the factor. `FACTOR_GROUPS` in `types.ts` is the display order.
 */
function factorGroup(value: unknown): FactorGroup {
  return (str(value) ?? "") as FactorGroup;
}

/** Per-factor maps: numeric values survive, absent ones stay explicit `null`. */
function numMap(value: unknown): Record<string, number | null> {
  const source = record(value);
  const out: Record<string, number | null> = {};
  for (const [key, raw] of Object.entries(source)) out[key] = num(raw);
  return out;
}

function numStringMap(value: unknown): Record<string, number> {
  const source = record(value);
  const out: Record<string, number> = {};
  for (const [key, raw] of Object.entries(source)) {
    const parsed = num(raw);
    if (parsed != null) out[key] = parsed;
  }
  return out;
}

export function normaliseFactorDefinitions(raw: unknown): FactorDefinition[] {
  return array(raw).map((item) => {
    const source = record(item);
    return {
      id: str(source.id) ?? "",
      label: str(source.label) ?? str(source.id) ?? "Factor",
      group: factorGroup(source.group),
      unit: str(source.unit) ?? "",
      // The upstream catalogue is majority `higher_is_better`; an absent flag
      // keeps the catalogued orientation rather than inverting the arrow.
      higher_is_better: bool(source.higher_is_better) ?? true,
      description: str(source.description) ?? "",
    };
  });
}

function normaliseTopTraderRow(raw: unknown, index: number, metric: TraderRankingMetric): TopTraderRow {
  const source = record(raw);
  return {
    // A row omitted from an ordered ranking still has an ordinal; deriving it
    // from the array position is the position the server returned, not a guess.
    rank: num(source.rank) ?? index + 1,
    wallet: str(source.wallet) ?? str(source.proxy_wallet) ?? str(source.trader) ?? "",
    metric: rankingMetric(source.metric, metric),
    metric_value: num(source.metric_value),
    shrunk_roi: num(source.shrunk_roi),
    raw_roi: num(source.raw_roi),
    net_pnl_usd: num(source.net_pnl_usd),
    shrunk_clv: num(source.shrunk_clv),
    raw_clv: num(source.raw_clv),
    resolved_markets_count:
      num(source.resolved_markets_count) ?? num(source.resolved_markets) ?? 0,
    total_fills_count: num(source.total_fills_count) ?? num(source.fills_count) ?? 0,
    total_notional_usd: num(source.total_notional_usd) ?? num(source.notional_usd) ?? 0,
    win_rate: num(source.win_rate),
    maker_share: num(source.maker_share),
    predicted_alpha: num(source.predicted_alpha),
    confidence_score: num(source.confidence_score),
    composite_skill_score: num(source.composite_skill_score),
    normalized_weight: num(source.normalized_weight),
    best_league: str(source.best_league),
    best_leg: str(source.best_leg),
    best_price_bucket: str(source.best_price_bucket),
    first_trade_ts_utc: str(source.first_trade_ts_utc),
    last_trade_ts_utc: str(source.last_trade_ts_utc),
    factors: numMap(source.factors),
    factor_z_scores: numMap(source.factor_z_scores),
    factor_completeness: num(source.factor_completeness),
  };
}

export function normaliseTopTraders(raw: unknown): TopTradersResponse {
  const source = record(raw);
  const items = Array.isArray(raw) ? raw : array(source.traders ?? source.items ?? source.rows);
  const metric = rankingMetric(source.metric, DEFAULT_RANKING_METRIC);
  return {
    data_version: str(source.data_version) ?? "",
    as_of_utc: str(source.as_of_utc) ?? str(source.as_of) ?? "",
    metric,
    top_k: num(source.top_k) ?? items.length,
    min_resolved_markets: num(source.min_resolved_markets) ?? 0,
    min_notional_usd: num(source.min_notional_usd) ?? 0,
    shrinkage_lambda: num(source.shrinkage_lambda) ?? 0,
    league: str(source.league),
    available_snapshots: array(source.available_snapshots)
      .map((snapshot) => str(snapshot))
      .filter((snapshot): snapshot is string => snapshot != null),
    factor_definitions: normaliseFactorDefinitions(
      source.factor_definitions ?? source.definitions ?? source.factor_catalogue,
    ),
    traders: items.map((item, index) => normaliseTopTraderRow(item, index, metric)),
  };
}

function normaliseMonthlyLeaderboardCohort(value: unknown): MonthlyLeaderboardCohort {
  return value === "a2_scalable_sharp" || value === "a3_whale_sharp" ? value : "all";
}

function normaliseMonthlyTopTraderRow(
  raw: unknown,
  index: number,
  metric: TraderRankingMetric,
): MonthlyTopTraderRow {
  const source = record(raw);
  return {
    rank: num(source.rank) ?? index + 1,
    wallet: str(source.wallet) ?? "",
    metric: rankingMetric(source.metric, metric),
    metric_value: num(source.metric_value),
    resolved_markets_count: num(source.resolved_markets_count) ?? 0,
    total_fills_count: num(source.total_fills_count) ?? 0,
    total_notional_usd: num(source.total_notional_usd),
    all_notional_usd: num(source.all_notional_usd),
    net_pnl_usd: num(source.net_pnl_usd),
    raw_roi: num(source.raw_roi),
    population_mean_roi: num(source.population_mean_roi),
    shrunk_roi: num(source.shrunk_roi),
    // v1 artifacts predate the notional-aware shrinkage; a missing value stays
    // null rather than being proxied from the count-based `shrunk_roi`.
    notional_shrunk_roi: num(source.notional_shrunk_roi),
    raw_clv: num(source.raw_clv),
    shrunk_clv: num(source.shrunk_clv),
    clv_trades_count: num(source.clv_trades_count) ?? 0,
    population_mean_clv: num(source.population_mean_clv),
    win_rate: num(source.win_rate),
    maker_share: num(source.maker_share),
    first_trade_ts_utc: str(source.first_trade_ts_utc),
    last_trade_ts_utc: str(source.last_trade_ts_utc),
    days_since_last_trade: num(source.days_since_last_trade),
    active_within_31d: bool(source.active_within_31d) ?? false,
    active_in_month: bool(source.active_in_month) ?? false,
    pre_kickoff_roi: num(source.pre_kickoff_roi),
    in_play_roi: num(source.in_play_roi),
    no_buy_notional_share: num(source.no_buy_notional_share) ?? 0,
    mid_band_notional_share: num(source.mid_band_notional_share) ?? 0,
    clv_coverage_ratio: num(source.clv_coverage_ratio) ?? 0,
    is_a2_scalable_sharp: bool(source.is_a2_scalable_sharp) ?? false,
    is_a3_whale_sharp: bool(source.is_a3_whale_sharp) ?? false,
  };
}

export function normaliseMonthlyTopTraders(raw: unknown): MonthlyTopTradersResponse {
  const source = record(raw);
  const metric = rankingMetric(source.metric, DEFAULT_RANKING_METRIC);
  const months: MonthlyTopTraderPeriod[] = array(source.months).map((item) => {
    const period = record(item);
    return {
      month: str(period.month) ?? "",
      month_start_utc: str(period.month_start_utc) ?? "",
      month_end_utc: str(period.month_end_utc) ?? str(period.as_of_utc) ?? "",
      as_of_utc: str(period.as_of_utc) ?? str(period.month_end_utc) ?? "",
      window_start_utc: str(period.window_start_utc) ?? "",
      traders: array(period.traders).map((row, index) =>
        normaliseMonthlyTopTraderRow(row, index, metric),
      ),
    };
  });
  return {
    data_version: str(source.data_version) ?? "",
    source: str(source.source) ?? "",
    window_start_utc: str(source.window_start_utc) ?? "",
    window_end_utc: str(source.window_end_utc) ?? "",
    metric,
    top_k: num(source.top_k) ?? 0,
    min_resolved_markets: num(source.min_resolved_markets) ?? 0,
    min_notional_usd: num(source.min_notional_usd) ?? 0,
    shrinkage_lambda: num(source.shrinkage_lambda) ?? 0,
    active_only: bool(source.active_only) ?? false,
    cohort: normaliseMonthlyLeaderboardCohort(source.cohort),
    months,
  };
}

function normaliseFactorContribution(raw: unknown): TraderFactorContribution {
  const source = record(raw);
  return {
    factor_id: str(source.factor_id) ?? str(source.id) ?? "",
    label: str(source.label) ?? str(source.factor_id) ?? str(source.id) ?? "Factor",
    group: factorGroup(source.group),
    raw_value: num(source.raw_value) ?? num(source.value),
    z_score: num(source.z_score),
    beta: num(source.beta),
    contribution: num(source.contribution),
    unit: str(source.unit) ?? "",
    higher_is_better: bool(source.higher_is_better) ?? true,
  };
}

function normaliseLeagueBreakdown(raw: unknown): TraderLeagueBreakdown {
  const source = record(raw);
  return {
    league: str(source.league) ?? "",
    resolved_markets: num(source.resolved_markets) ?? num(source.resolved_markets_count) ?? 0,
    notional_usd: num(source.notional_usd) ?? num(source.total_notional_usd) ?? 0,
    raw_roi: num(source.raw_roi),
    shrunk_roi: num(source.shrunk_roi),
    net_pnl_usd: num(source.net_pnl_usd) ?? 0,
  };
}

function normaliseRecentMarket(raw: unknown): TraderRecentMarket {
  const source = record(raw);
  return {
    condition_id: str(source.condition_id) ?? str(source.market_id) ?? "",
    instrument_id: str(source.instrument_id),
    match_key: str(source.match_key),
    league: str(source.league),
    leg: str(source.leg) ?? str(source.outcome),
    token_symbol: str(source.token_symbol) ?? str(source.token) ?? "",
    phase: str(source.phase) ?? "unknown",
    net_tokens: num(source.net_tokens) ?? 0,
    notional_usd: num(source.notional_usd) ?? 0,
    avg_exec_price: num(source.avg_exec_price) ?? num(source.avg_price),
    clv: num(source.clv),
    realized_pnl_usd: num(source.realized_pnl_usd),
    settled: bool(source.settled) ?? false,
    last_trade_ts_utc: str(source.last_trade_ts_utc) ?? str(source.last_trade_ts),
  };
}

export function normaliseTraderProfile(raw: unknown): TraderProfileResponse {
  const source = record(raw);
  const metric = rankingMetric(source.metric, DEFAULT_RANKING_METRIC);
  // The profile envelope may carry the ranked row under `summary`/`row`; when
  // it does not, the top-level fields are the row (the server merges them).
  const summary = source.summary ?? source.row ?? source.trader ?? null;
  return {
    data_version: str(source.data_version) ?? "",
    as_of_utc: str(source.as_of_utc) ?? str(source.as_of) ?? "",
    wallet: str(source.wallet) ?? str(record(summary).wallet) ?? "",
    summary: normaliseTopTraderRow(summary ?? raw, 0, metric),
    factor_breakdown: array(source.factor_breakdown ?? source.factors).map(
      normaliseFactorContribution,
    ),
    league_breakdown: array(source.league_breakdown ?? source.leagues).map(
      normaliseLeagueBreakdown,
    ),
    recent_markets: array(source.recent_markets ?? source.markets).map(normaliseRecentMarket),
  };
}

function normaliseEvalMetrics(raw: unknown): RegressionEvalMetrics {
  const source = record(raw);
  return {
    n_obs: num(source.n_obs) ?? num(source.n) ?? 0,
    n_traders: num(source.n_traders) ?? 0,
    n_markets: num(source.n_markets) ?? 0,
    r2: num(source.r2),
    ic_spearman: num(source.ic_spearman) ?? num(source.ic),
    top_decile_spread: num(source.top_decile_spread),
    hit_rate: num(source.hit_rate),
  };
}

function normaliseCoefficient(raw: unknown): FactorRegressionCoefficient {
  const source = record(raw);
  return {
    factor_id: str(source.factor_id) ?? str(source.id) ?? "",
    label: str(source.label) ?? str(source.factor_id) ?? str(source.id) ?? "Factor",
    group: factorGroup(source.group),
    beta: num(source.beta) ?? num(source.coefficient) ?? 0,
    se: num(source.se) ?? num(source.std_error),
    t_stat: num(source.t_stat),
    p_value_approx: num(source.p_value_approx) ?? num(source.p_value),
    normalized_weight_pct: num(source.normalized_weight_pct) ?? num(source.weight_pct) ?? 0,
  };
}

export function normaliseFactorModelSummary(raw: unknown): FactorModelSummaryResponse {
  const source = record(raw);
  const train = record(source.train_window);
  const holdout = record(source.holdout_window ?? source.test_window);
  return {
    data_version: str(source.data_version) ?? "",
    estimator: str(source.estimator) ?? "",
    target: str(source.target) ?? "",
    l2_alpha: num(source.l2_alpha) ?? 0,
    l1_ratio: num(source.l1_ratio) ?? 0,
    split_mode: str(source.split_mode) ?? "",
    train_window: { start_utc: str(train.start_utc), end_utc: str(train.end_utc) ?? "" },
    holdout_window: {
      start_utc: str(holdout.start_utc) ?? "",
      end_utc: str(holdout.end_utc) ?? "",
    },
    right_censored_excluded_count: num(source.right_censored_excluded_count) ?? 0,
    train_metrics: normaliseEvalMetrics(source.train_metrics),
    holdout_metrics: normaliseEvalMetrics(
      source.holdout_metrics ?? source.test_metrics ?? source.oos_metrics,
    ),
    coefficients: array(source.coefficients).map(normaliseCoefficient),
    fixed_effects: numStringMap(source.fixed_effects),
  };
}

function normaliseMarketConsensusRow(raw: unknown): MarketConsensusRow {
  const source = record(raw);
  return {
    condition_id: str(source.condition_id) ?? str(source.market_id) ?? "",
    instrument_id: str(source.instrument_id),
    slug: str(source.slug),
    question: str(source.question),
    match_key: str(source.match_key),
    league: str(source.league),
    leg: str(source.leg) ?? str(source.outcome),
    event_date_utc: str(source.event_date_utc) ?? str(source.event_date),
    phase: str(source.phase) ?? "unknown",
    market_price_yes: num(source.market_price_yes) ?? num(source.market_price),
    raw_crowd_prob: num(source.raw_crowd_prob),
    skill_weighted_prob: num(source.skill_weighted_prob),
    consensus_edge: num(source.consensus_edge),
    disagreement_index: num(source.disagreement_index),
    participating_top_traders: num(source.participating_top_traders) ?? 0,
    settlement_value: num(source.settlement_value),
  };
}

export function normaliseMarketConsensus(raw: unknown): MarketConsensusResponse {
  const source = record(raw);
  const items = Array.isArray(raw) ? raw : array(source.markets ?? source.items ?? source.rows);
  return {
    data_version: str(source.data_version) ?? "",
    as_of_utc: str(source.as_of_utc) ?? str(source.as_of) ?? "",
    league: str(source.league),
    markets: items.map(normaliseMarketConsensusRow),
  };
}

export type { RunSummary, StrategySection } from "./types";
