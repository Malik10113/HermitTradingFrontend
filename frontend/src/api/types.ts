/**
 * Wire types for the v1 API contract (docs/IMPLEMENTATION.md §"API contract").
 *
 * Units are part of every field name: `_usd` is USD notional
 * capital, `_bps` is basis points, `_pct` is a percentage (0–100), `_ns` is
 * UTC nanoseconds. Probabilities are 0–1. Timestamps are ISO-8601 UTC strings.
 *
 * Optional fields are optional because an artifact may be absent. The UI must
 * render "not available" rather than infer a value.
 */

export type ExecutionProfile =
  | "frictionless"
  | "optimistic"
  | "conservative"
  | "stress"
  | "book";

export const EXECUTION_PROFILES: ExecutionProfile[] = [
  "frictionless",
  "optimistic",
  "conservative",
  "stress",
  "book",
];

export type RunStatus =
  | "queued"
  | "running"
  | "complete"
  | "failed"
  | "cancelled"
  | "orphaned";

export type LifecyclePhase =
  | "pre_match"
  | "in_play"
  | "post_match"
  | "settled"
  | "unknown";

export type BarAlias =
  | "1m"
  | "5m"
  | "15m"
  | "1h"
  | "1d"
  | "tick_100"
  | "volume_1000"
  | "value_10000"
  | "renko_0.01";

export interface ApiErrorBody {
  code: string;
  message: string;
  details?: unknown;
}

export interface MetaResponse {
  data_version?: string | null;
  lifecycle_version?: string | null;
  code_version?: string | null;
  nautilus_version?: string | null;
  generated_at?: string | null;
  catalog?: {
    instruments?: number | null;
    coverage_from?: string | null;
    coverage_to?: string | null;
    bars?: number | null;
    [key: string]: unknown;
  } | null;
  [key: string]: unknown;
}

export interface CoverageWindow {
  from?: string | null;
  to?: string | null;
  first_month?: string | null;
  last_month?: string | null;
  has_coverage?: boolean | null;
  snapshots?: number | null;
  reason?: string | null;
}

export interface Instrument {
  instrument_id: string;
  venue?: string | null;
  league?: string | null;
  market_slug?: string | null;
  match_key?: string | null;
  question?: string | null;
  selection?: "YES" | "NO" | string | null;
  outcome?: string | null;
  /** The sibling outcome token's instrument id, when the API supplies it. */
  complement_instrument_id?: string | null;
  condition_id?: string | null;
  end_date?: string | null;
  price_tick?: number | null;
  price_precision?: number | null;
  coverage?: CoverageWindow | null;
  first_ts?: string | null;
  last_ts?: string | null;
  event_date?: string | null;
  home_name?: string | null;
  away_name?: string | null;
  token_index?: number | null;
  trade_count?: number | null;
  bar_count?: number | null;
  quality_grade?: string | null;
  settlement_value?: 0 | 1 | null;
  settlement_known?: boolean | null;
  settled_ts?: string | null;
  settlement?: {
    yes_settlement?: 0 | 1 | null;
    no_settlement?: 0 | 1 | null;
    settled_ts_utc?: string | null;
    source?: string | null;
  } | null;
  lifecycle?: LifecycleMeta | null;
}

export interface InstrumentListResponse {
  instruments: Instrument[];
  total?: number | null;
  has_more?: boolean;
}

export interface InstrumentQuality {
  instrument_id: string;
  from?: string | null;
  to?: string | null;
  available_from?: string | null;
  available_to?: string | null;
  trade_count?: number | null;
  bar_count?: number | null;
  active_minutes?: number | null;
  active_minute_pct?: number | null;
  longest_gap_s?: number | null;
  median_trade_usd?: number | null;
  quality_grade?: string | null;
  warnings?: string[];
  gaps?: Array<{ from: string; to: string; duration_s?: number | null }> | null;
  settlement_known?: boolean | null;
  settlement_value?: 0 | 1 | null;
  data_version?: string | null;
}

export interface SearchHit {
  instrument_id: string;
  label?: string | null;
  league?: string | null;
  match_key?: string | null;
  selection?: string | null;
  score?: number | null;
  coverage?: CoverageWindow | null;
}

export interface SearchResponse {
  results: SearchHit[];
  total?: number | null;
}

export interface Bar {
  ts_event: string;
  ts_event_ns?: number | null;
  ts_init?: string | null;
  open: number;
  high: number;
  low: number;
  close: number;
  volume_usd?: number | null;
  trade_count?: number | null;
  is_stale?: boolean;
  source?: string | null;
  data_version?: string | null;
}

export interface BarsResponse {
  instrument_id: string;
  bar_type: string;
  data_version?: string | null;
  bars: Bar[];
  has_more?: boolean;
}

export type ParameterType = "int" | "integer" | "float" | "number" | "bool" | "boolean";

export interface IndicatorParameter {
  name: string;
  label?: string;
  type: ParameterType | string;
  min?: number | null;
  max?: number | null;
  default: number | boolean;
  step?: number | null;
}

export interface IndicatorOutput {
  key: string;
  label?: string;
}

export interface IndicatorSpec {
  id: string;
  label: string;
  pane: "overlay" | "separate";
  inputs?: string[];
  parameters?: IndicatorParameter[];
  outputs?: Array<string | IndicatorOutput>;
  warmup?: number | null;
  description?: string | null;
}

export interface IndicatorInstance {
  instance_id: string;
  type: string;
  params: Record<string, number | boolean | string>;
  color?: string;
  visible?: boolean;
}

export interface IndicatorPreviewRequest {
  instrument_id: string;
  bar_type: string;
  from?: string;
  to?: string;
  indicators: Array<Pick<IndicatorInstance, "instance_id" | "type" | "params">>;
}

export type IndicatorSeries = Record<string, Record<string, Array<number | null>>>;

export interface IndicatorPreviewResponse {
  series: IndicatorSeries;
  warmup?: Record<string, number | null>;
  data_version?: string | null;
  bars?: number | null;
  ts_event?: string[];
  timestamps?: string[];
}

export interface ExecutionSection {
  profile: ExecutionProfile;
  fill_timing?: "next_bar_open" | string;
  fee_bps?: number;
  slippage_bps?: number;
  min_abs_slippage?: number;
  book_staleness_s?: number;
  max_depth_levels?: number;
  fallback?: "conservative";
}

export interface CostEstimate {
  fee_bps?: number | null;
  slippage_bps?: number | null;
  min_abs_slippage?: number | null;
  per_side_bps?: number | null;
  per_side_price_points?: number | null;
  note?: string | null;
}

export interface EffectiveExecution {
  requested: ExecutionProfile;
  effective: ExecutionProfile;
  fallback_reason?: string | null;
  cost_source?: "none" | "fixed" | "dynamic" | string | null;
  fee_bps?: number | null;
  slippage_bps?: number | null;
  min_abs_slippage?: number | null;
  book_coverage?: CoverageWindow | null;
  cost_estimate?: CostEstimate | null;
}

export interface PreflightSizing {
  reference_price?: number | null;
  stake_usd?: number | null;
  contracts?: number | null;
  notional_usd?: number | null;
  max_loss_usd?: number | null;
  max_payout_usd?: number | null;
  max_profit_usd?: number | null;
}

export interface PreflightRequest {
  instrument_id: string;
  bar_type?: string;
  from?: string;
  to?: string;
  execution: ExecutionSection;
  risk?: RiskSection;
  indicators?: IndicatorInstance[];
  warmup_bars?: number;
}

export interface PreflightResponse extends EffectiveExecution {
  warnings?: Array<string | { code?: string; message?: string }>;
  sizing?: PreflightSizing | null;
}

export type Comparator =
  | "gt"
  | "gte"
  | "lt"
  | "lte"
  | "crosses_above"
  | "crosses_below";

export type Operand = string | number | boolean | null;

export type RuleNode =
  | { all: RuleNode[] }
  | { any: RuleNode[] }
  | { not: RuleNode }
  | { [comparator in Comparator]?: [Operand, Operand] };

export interface Sizing {
  /** balance_pct: value is a % of current equity (bankroll + realised PnL), 0 < value <= 100. */
  mode: "fixed_stake" | "risk_pct" | "balance_pct";
  value: number;
  bankroll_usd?: number;
  /** Optional absolute minimum stake per bet, USD. Omitted when unset. */
  min_stake_usd?: number;
  /** Optional maximum stake per bet, % of the sizing basis, in (0, 100]. Omitted when unset. */
  max_stake_pct?: number;
}

export interface RiskSection {
  sizing: Sizing;
  max_position?: number;
  max_trades?: number;
}

export interface EvaluationSplit {
  train_end: string;
  test_start: string;
  embargo_days?: number;
}

export interface EvaluationSection {
  date_range: { from?: string; to?: string };
  split?: EvaluationSplit;
}

export interface StrategySection {
  instrument_id: string;
  bar_type: string;
  /** Quick mode: the selected built-in, with its primary parameters. */
  builtin_id?: string;
  builtin_params?: Record<string, number | boolean | string>;
  indicators?: IndicatorInstance[];
  direction?: "long" | "short" | "both";
  long_entry?: RuleNode | null;
  long_exit?: RuleNode | null;
  short_entry?: RuleNode | null;
  short_exit?: RuleNode | null;
  settlement?: "hold_to_expiry" | "exit_on_signal" | string;
}

export interface BacktestConfig {
  strategy: StrategySection;
  execution: ExecutionSection;
  risk: RiskSection;
  evaluation: EvaluationSection;
  acknowledged_warnings?: string[];
}

export interface BuiltinStrategy {
  id: string;
  label: string;
  description?: string | null;
  provenance?: string | null;
  direction?: "long" | "short" | "both" | null;
  parameters?: IndicatorParameter[];
  indicators?: IndicatorInstance[];
  defaults?: Record<string, number | boolean | string>;
  settlement?: string;
}

export interface SavedStrategy {
  id: string;
  label: string;
  strategy: StrategySection;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface StrategiesResponse {
  builtins: BuiltinStrategy[];
  saved: SavedStrategy[];
}

/**
 * P&L basis, echoed by the API per run.
 *
 * `gross_pnl_usd` uses executed fill prices: spread and slippage are already
 * inside it and fees are excluded. `net_pnl_usd` is gross less `fees_usd`;
 * slippage is not subtracted twice.
 */
export interface MetricSemantics {
  gross_pnl_usd?: string;
  net_pnl_usd?: string;
  gross_return_pct?: string;
  net_return_pct?: string;
  fees_usd?: string;
  slippage_usd?: string;
  cost_bps_of_notional?: string;
  settlement_pnl_usd?: string;
  trading_pnl_usd?: string;
  [key: string]: string | undefined;
}

export interface MetricSet {
  /** Executed fill prices, spread/slippage embedded, fees excluded. */
  gross_pnl_usd?: number | null;
  /** Gross less fees; slippage remains embedded in the fills. */
  net_pnl_usd?: number | null;
  gross_return_pct?: number | null;
  net_return_pct?: number | null;
  return_pct?: number | null;
  sharpe?: number | null;
  gross_sharpe?: number | null;
  max_drawdown_pct?: number | null;
  trade_count?: number | null;
  win_rate?: number | null;
  avg_win_usd?: number | null;
  avg_loss_usd?: number | null;
  profit_factor?: number | null;
  expectancy_usd?: number | null;
  avg_holding_period_s?: number | null;
  exposure_pct?: number | null;
  fees_usd?: number | null;
  slippage_usd?: number | null;
  avg_entry_probability?: number | null;
  avg_exit_probability?: number | null;
  avg_probability_move_pts?: number | null;
  return_per_capital_deployed_pct?: number | null;
  return_per_notional_pct?: number | null;
  avg_contracts?: number | null;
  settlement_pnl_usd?: number | null;
  trading_pnl_usd?: number | null;
  held_to_settlement_count?: number | null;
  early_exit_count?: number | null;
  /* Aliases used by the backend summary artifact. */
  avg_entry_prob?: number | null;
  avg_exit_prob?: number | null;
  avg_yes_points_captured?: number | null;
  avg_holding_minutes?: number | null;
  cost_bps_of_notional?: number | null;
  starting_cash_usd?: number | null;
  final_equity_usd?: number | null;
  signal_count?: number | null;
  fill_count?: number | null;
  reject_count?: number | null;
}

export interface Metrics extends MetricSet {
  gross?: MetricSet;
  net?: MetricSet;
}

export interface Diagnostics {
  signals_generated?: number | null;
  orders_submitted?: number | null;
  fills?: number | null;
  rejects?: number | null;
  trades_completed?: number | null;
  held_to_settlement?: number | null;
  early_exits?: number | null;
  avg_time_between_signals_s?: number | null;
  avg_holding_time_s?: number | null;
  avg_holding_minutes?: number | null;
  avg_minutes_between_signals?: number | null;
  equity_points?: number | null;
  time_in_market_pct?: number | null;
  avg_entry_price?: number | null;
  avg_exit_price?: number | null;
  leaf_truth_counts?: Record<string, number> | null;
  warnings?: Array<string | { code: string; message: string }>;
}

export interface CostBreakdown {
  fees_usd?: number | null;
  spread_usd?: number | null;
  impact_usd?: number | null;
  slippage_usd?: number | null;
  total_cost_usd?: number | null;
  total_cost_bps?: number | null;
  fee_bps?: number | null;
  slippage_bps?: number | null;
  fallback_fill_count?: number | null;
  fallback_rate?: number | null;
  requested_profile?: ExecutionProfile | null;
  effective_profile?: ExecutionProfile | null;
  fallback_reason?: string | null;
}

export interface PhaseMetric {
  phase: LifecyclePhase;
  trades?: number | null;
  pnl_usd?: number | null;
  return_pct?: number | null;
  sharpe?: number | null;
}

export interface HoldoutState {
  revealed: boolean;
  reveal_count: number;
  split?: EvaluationSplit | null;
  revealed_at?: string | null;
  warning?: string | null;
}

export interface Trade {
  trade_id: string;
  instrument_id?: string;
  /** Actual entry order side; the intent lives in `direction`/`intent`. */
  side: "BUY" | "SELL";
  close_side?: "BUY" | "SELL" | null;
  order_side?: string | null;
  /** Artifact intent direction, preserved alongside the order side. */
  direction?: "long" | "short" | null;
  token: "YES" | "NO";
  intent?: "open_long" | "close_long" | "open_short" | "close_short" | string | null;
  entry_ts: string;
  exit_ts?: string | null;
  /** Null when the artifact omits it; never substituted with a price. */
  entry_price: number | null;
  exit_price?: number | null;
  contracts?: number | null;
  quantity?: number | null;
  entry_notional_usd?: number | null;
  max_loss_usd?: number | null;
  max_payout_usd?: number | null;
  max_profit_usd?: number | null;
  gross_pnl_usd?: number | null;
  net_pnl_usd?: number | null;
  fees_usd?: number | null;
  slippage_usd?: number | null;
  execution_source?: string | null;
  fallback_reason?: string | null;
  entry_execution_source?: string | null;
  exit_execution_source?: string | null;
  entry_fallback_reason?: string | null;
  exit_fallback_reason?: string | null;
  held_to_settlement?: boolean | null;
  exit_reason?: string | null;
  holding_minutes?: number | null;
  phase?: LifecyclePhase | null;
  entry_phase?: string | null;
  exit_phase?: string | null;
  entry_context?: Record<string, unknown> | null;
}

export interface EquityPoint {
  ts: string;
  equity_usd: number;
  drawdown_pct?: number | null;
}

export interface SignalPoint {
  ts: string;
  kind: "signal" | "order" | "fill" | "exit" | "settlement" | string;
  side?: "BUY" | "SELL" | string | null;
  token?: string | null;
  price?: number | null;
  reason?: string | null;
}

export interface PositionWindow {
  position_id?: string | null;
  entry_ts: string;
  exit_ts?: string | null;
  instrument_id?: string | null;
  token?: string | null;
  side?: "long" | "short" | string | null;
  intent?: string | null;
  quantity?: number | null;
  entry_price?: number | null;
  exit_price?: number | null;
  settlement?: boolean | null;
  exit_reason?: string | null;
  status?: "closed" | "settled" | "open" | string | null;
  entry_execution_source?: string | null;
  entry_fallback_reason?: string | null;
  exit_execution_source?: string | null;
  exit_fallback_reason?: string | null;
}

/** One observed in-play event, as served by the lifecycle endpoint. */
export interface LifecycleEvent {
  ts: string;
  type: "goal" | "halftime";
  label: string;
  team?: string | null;
  detail?: string | null;
  /** ESPN match-clock minute and stoppage-time addition for goals. */
  minute?: number | null;
  added_minute?: number | null;
  /** ESPN display clock, e.g. "32'" or "90'+2'"; authoritative when present. */
  clock?: string | null;
  /** Scoring side from the source; `null` when the source did not record it. */
  is_home?: boolean | null;
}

/** One cumulative score after a goal, in wallclock order. */
export interface ScoreEvent {
  ts: string;
  home: number;
  away: number;
}

/** Live goal, score and corner state; `null` means the source does not cover it. */
export interface MatchState {
  goals: LifecycleEvent[] | null;
  score: ScoreEvent[] | null;
  corners: Array<{ ts: string; team?: string | null }> | null;
}

export interface LifecycleMeta {
  match_key?: string | null;
  actual_kickoff_utc?: string | null;
  actual_end_utc?: string | null;
  settlement_ts?: string | null;
  source?: string | null;
  precision?: string | null;
  phase?: LifecyclePhase | null;
  /** Observed halftime/goal events, sorted by ts; absent data is an empty list. */
  events?: LifecycleEvent[] | null;
  /** Live goals and corners; absent when the API did not return a match state. */
  match_state?: MatchState | null;
}

export interface RunSummary {
  run_id: string;
  status: RunStatus;
  run_hash?: string | null;
  strategy_hash?: string | null;
  data_version?: string | null;
  lifecycle_version?: string | null;
  created_at?: string | null;
  started_at?: string | null;
  completed_at?: string | null;
  updated_at?: string | null;
  progress?: number | null;
  error?: ApiErrorBody | string | null;
  requested_profile?: ExecutionProfile | null;
  effective_profile?: ExecutionProfile | null;
  fallback_reason?: string | null;
  fallback_rate?: number | null;
  execution?: EffectiveExecution | null;
  config?: BacktestConfig | null;
  metrics?: Metrics | null;
  summary?: Metrics | null;
  /** Definitions of gross, net, fees and slippage for this run's numbers. */
  metric_semantics?: MetricSemantics | null;
  /** "in_sample" when an unrevealed holdout keeps out-of-sample metrics hidden. */
  metrics_scope?: "in_sample" | "all" | string | null;
  oos_hidden?: boolean | null;
  manifest?: Record<string, unknown> | null;
  diagnostics?: Diagnostics | null;
  costs?: CostBreakdown | null;
  phases?: PhaseMetric[] | null;
  phase_breakdown?: Record<string, MetricSet> | null;
  holdout?: HoldoutState | null;
  artifact_hashes?: Record<string, string> | null;
  artifacts?: Array<{ name: string; sha256?: string | null }> | null;
  warnings?: Array<string | { code: string; message: string }> | null;
  label?: string | null;
}

export interface RunDetail extends RunSummary {
  equity?: EquityPoint[] | null;
  equity_index?: Array<{ ts: string; equity_index: number | null }> | null;
  drawdown?: Array<{ ts: string; drawdown_pct: number }> | null;
  trades?: Trade[] | null;
  signals?: SignalPoint[] | null;
  positions?: PositionWindow[] | null;
  open_positions?: PositionWindow[] | null;
  lifecycle?: LifecycleMeta | null;
  phase?: LifecyclePhase | null;
  settlement_value?: 0 | 1 | null;
  /** Axis values that produced this experiment child, keyed by config path. */
  variant?: Record<string, number | string> | null;
}

export interface RunListResponse {
  runs: RunSummary[];
  total?: number | null;
}

export interface CreateBacktestResponse {
  run_id: string;
  status: RunStatus;
  run_hash?: string | null;
  strategy_hash?: string | null;
}

export interface CompareResponse {
  runs: RunDetail[];
}

export type PortfolioMethod =
  | "equal"
  | "inverse_volatility"
  | "risk_parity"
  | "exponential"
  | "shrunk_mean_variance"
  | "three_stage";

export interface PortfolioOptimizeRequest {
  run_ids: string[];
  method?: PortfolioMethod;
  max_weight?: number;
  vol_window?: number;
  min_periods?: number;
  correlation_penalty?: number;
  max_pair_correlation?: number;
  kelly_fraction?: number;
  lcb_z?: number;
  bankroll_usd?: number;
}

export interface PortfolioMemberResult {
  run_id: string;
  instrument_id?: string | null;
  strategy_hash?: string | null;
  requested_profile?: string | null;
  effective_profile?: string | null;
  weight: number;
  kelly_fraction: number;
  annualised_vol?: number | null;
  sharpe?: number | null;
  net_pnl_usd?: number | null;
  dropped?: boolean;
  drop_reason?: string | null;
}

export interface PortfolioOptimizeResponse {
  method: PortfolioMethod;
  provenance: string;
  effective_n: number;
  max_pair_correlation: number;
  portfolio_kelly_fraction: number;
  recommended_daily_stake_usd: number;
  reallocated_weight: number;
  members: PortfolioMemberResult[];
  weights: Record<string, number>;
  kelly_fractions: Record<string, number>;
  correlation_matrix: Record<string, Record<string, number>>;
  metrics: {
    starting_cash_usd: number;
    final_equity_usd: number;
    net_pnl_usd: number;
    return_pct: number | null;
    sharpe: number | null;
    max_drawdown_pct: number;
    days: number;
  };
  equity_index: Array<{ ts: string; equity_index: number }>;
  warnings: string[];
}

export interface Preset {
  id: string;
  name: string;
  config: BacktestConfig;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface PresetListResponse {
  presets: Preset[];
}

export interface Experiment {
  id: string;
  name?: string | null;
  status: RunStatus;
  completed?: number | null;
  total?: number | null;
  created_at?: string | null;
  updated_at?: string | null;
  config?: Record<string, unknown> | null;
}

export interface ExperimentListResponse {
  experiments: Experiment[];
}

export interface CreateExperimentResponse {
  experiment_id: string;
  run_ids: string[];
  total: number;
}

export interface CancelExperimentResponse {
  experiment_id: string;
  cancelled: string[];
}

/* ------------------------------------------------------------------------- *
 * Top-trader factor model (GET /api/factors/*)
 *
 * A `TopTraderRow` is a wallet's as-of snapshot; every metric is nullable
 * because the ranking calls return a wallet that has too few resolved markets
 * to evaluate. Null means "not available", never zero.
 * ------------------------------------------------------------------------- */

export type TraderRankingMetric = "shrunk_roi" | "net_pnl_usd" | "shrunk_clv";

export const TRADER_RANKING_METRICS: TraderRankingMetric[] = [
  "shrunk_roi",
  "net_pnl_usd",
  "shrunk_clv",
];

export type FactorGroup =
  | "skill"
  | "timing"
  | "sizing"
  | "specialisation"
  | "crowd"
  | "risk"
  | "execution";

export const FACTOR_GROUPS: FactorGroup[] = [
  "skill",
  "timing",
  "sizing",
  "specialisation",
  "crowd",
  "risk",
  "execution",
];

export interface FactorDefinition {
  id: string;
  label: string;
  group: FactorGroup;
  /** Stored unit: `pts` (price points), `ratio`, `score`, `pct`, `count`. */
  unit: string;
  higher_is_better: boolean;
  description: string;
}

export interface TopTraderRow {
  rank: number;
  wallet: string;
  metric: TraderRankingMetric;
  metric_value: number | null;
  shrunk_roi: number | null;
  raw_roi: number | null;
  net_pnl_usd: number | null;
  shrunk_clv: number | null;
  raw_clv: number | null;
  resolved_markets_count: number;
  total_fills_count: number;
  total_notional_usd: number;
  win_rate: number | null;
  maker_share: number | null;
  predicted_alpha: number | null;
  confidence_score: number | null;
  composite_skill_score: number | null;
  normalized_weight: number | null;
  best_league: string | null;
  best_leg: string | null;
  best_price_bucket: string | null;
  first_trade_ts_utc: string | null;
  last_trade_ts_utc: string | null;
  factors: Record<string, number | null>;
  factor_z_scores: Record<string, number | null>;
  factor_completeness: number | null;
}

export interface TopTradersResponse {
  data_version: string;
  as_of_utc: string;
  metric: TraderRankingMetric;
  top_k: number;
  min_resolved_markets: number;
  min_notional_usd: number;
  shrinkage_lambda: number;
  league: string | null;
  available_snapshots: string[];
  factor_definitions: FactorDefinition[];
  traders: TopTraderRow[];
}

/**
 * The v2 sharp-cohort presets. `all` is the unfiltered stored top-50; the other
 * two narrow it to wallets classified by the backend, never recomputed here.
 */
export type MonthlyLeaderboardCohort = "all" | "a2_scalable_sharp" | "a3_whale_sharp";

/**
 * One wallet on a cumulative month-end leaderboard. Unlike `TopTraderRow` this
 * row is ranking-only: it carries no factor decomposition or model weights, so
 * the monthly view cannot imply a score the artifact did not compute.
 */
export interface MonthlyTopTraderRow {
  rank: number;
  wallet: string;
  metric: TraderRankingMetric;
  metric_value: number | null;
  resolved_markets_count: number;
  total_fills_count: number;
  total_notional_usd: number | null;
  all_notional_usd: number | null;
  net_pnl_usd: number | null;
  raw_roi: number | null;
  population_mean_roi: number | null;
  shrunk_roi: number | null;
  /** Notional-aware EB shrinkage; null when the v1 artifact lacks it. */
  notional_shrunk_roi: number | null;
  raw_clv: number | null;
  shrunk_clv: number | null;
  clv_trades_count: number;
  population_mean_clv: number | null;
  win_rate: number | null;
  maker_share: number | null;
  first_trade_ts_utc: string | null;
  last_trade_ts_utc: string | null;
  days_since_last_trade: number | null;
  active_within_31d: boolean;
  active_in_month: boolean;
  pre_kickoff_roi: number | null;
  in_play_roi: number | null;
  no_buy_notional_share: number;
  mid_band_notional_share: number;
  clv_coverage_ratio: number;
  is_a2_scalable_sharp: boolean;
  is_a3_whale_sharp: boolean;
}

export interface MonthlyTopTraderPeriod {
  month: string;
  month_start_utc: string;
  month_end_utc: string;
  as_of_utc: string;
  window_start_utc: string;
  traders: MonthlyTopTraderRow[];
}

export interface MonthlyTopTradersResponse {
  data_version: string;
  source: string;
  window_start_utc: string;
  window_end_utc: string;
  metric: TraderRankingMetric;
  top_k: number;
  min_resolved_markets: number;
  min_notional_usd: number;
  shrinkage_lambda: number;
  active_only: boolean;
  cohort: MonthlyLeaderboardCohort;
  months: MonthlyTopTraderPeriod[];
}

export interface TraderFactorContribution {
  factor_id: string;
  label: string;
  group: FactorGroup;
  raw_value: number | null;
  z_score: number | null;
  beta: number | null;
  contribution: number | null;
  unit: string;
  higher_is_better: boolean;
}

export interface TraderLeagueBreakdown {
  league: string;
  resolved_markets: number;
  notional_usd: number;
  raw_roi: number | null;
  shrunk_roi: number | null;
  net_pnl_usd: number;
}

export interface TraderRecentMarket {
  condition_id: string;
  instrument_id: string | null;
  match_key: string | null;
  league: string | null;
  leg: string | null;
  token_symbol: string;
  phase: string;
  net_tokens: number;
  notional_usd: number;
  avg_exec_price: number | null;
  clv: number | null;
  realized_pnl_usd: number | null;
  settled: boolean;
  last_trade_ts_utc: string | null;
}

export interface TraderProfileResponse {
  data_version: string;
  as_of_utc: string;
  wallet: string;
  summary: TopTraderRow;
  factor_breakdown: TraderFactorContribution[];
  league_breakdown: TraderLeagueBreakdown[];
  recent_markets: TraderRecentMarket[];
}

export interface FactorRegressionCoefficient {
  factor_id: string;
  label: string;
  group: FactorGroup;
  beta: number;
  se: number | null;
  t_stat: number | null;
  p_value_approx: number | null;
  normalized_weight_pct: number;
}

export interface RegressionEvalMetrics {
  n_obs: number;
  n_traders: number;
  n_markets: number;
  r2: number | null;
  ic_spearman: number | null;
  top_decile_spread: number | null;
  hit_rate: number | null;
}

export interface FactorModelSummaryResponse {
  data_version: string;
  estimator: string;
  target: string;
  l2_alpha: number;
  l1_ratio: number;
  split_mode: string;
  train_window: { start_utc: string | null; end_utc: string };
  holdout_window: { start_utc: string; end_utc: string };
  right_censored_excluded_count: number;
  train_metrics: RegressionEvalMetrics;
  holdout_metrics: RegressionEvalMetrics;
  coefficients: FactorRegressionCoefficient[];
  fixed_effects: Record<string, number>;
}

export interface MarketConsensusRow {
  condition_id: string;
  instrument_id: string | null;
  slug: string | null;
  question: string | null;
  match_key: string | null;
  league: string | null;
  leg: string | null;
  event_date_utc: string | null;
  phase: string;
  market_price_yes: number | null;
  raw_crowd_prob: number | null;
  skill_weighted_prob: number | null;
  consensus_edge: number | null;
  disagreement_index: number | null;
  participating_top_traders: number;
  settlement_value: number | null;
}

export interface MarketConsensusResponse {
  data_version: string;
  as_of_utc: string;
  league: string | null;
  markets: MarketConsensusRow[];
}
