import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { snapshotEnabled } from "../api/snapshot";
import {
  FACTOR_GROUPS,
  TRADER_RANKING_METRICS,
  type MonthlyLeaderboardCohort,
  type RegressionEvalMetrics,
  type TraderFactorContribution,
  type TraderRankingMetric,
} from "../api/types";
import { useApiResource } from "../hooks/useApi";
import {
  fmtDate,
  fmtInteger,
  fmtNumber,
  fmtPct,
  fmtProbability,
  fmtProbabilityPoints,
  fmtRate,
  fmtTimestamp,
  fmtUsd,
  isNumber,
  NOT_AVAILABLE,
} from "../lib/format";
import { DEFAULT_WORKSPACE_STATE, workspaceSearchString } from "../lib/urlState";
import {
  CopyButton,
  EmptyState,
  ErrorState,
  KeyValue,
  LoadingState,
  Panel,
  SourceNote,
  VersionChip,
} from "../components/ui";

/** The v1 Big-4 league filter; the empty value asks for the whole universe. */
const LEAGUE_OPTIONS = [
  { value: "", label: "All Big-4" },
  { value: "epl", label: "EPL" },
  { value: "lal", label: "La Liga" },
  { value: "bun", label: "Bundesliga" },
  { value: "fl1", label: "Ligue 1" },
] as const;

/** v2 monthly sharp-cohort presets; the backend owns the classification. */
const COHORT_OPTIONS: ReadonlyArray<{ value: MonthlyLeaderboardCohort; label: string }> = [
  { value: "all", label: "All" },
  { value: "a2_scalable_sharp", label: "A2 Scalable Sharp (≥$10k)" },
  { value: "a3_whale_sharp", label: "A3 Whale Sharp (≥$50k)" },
];

const METRIC_LABELS: Record<TraderRankingMetric, string> = {
  shrunk_roi: "Shrunk Net ROI (EB λ)",
  net_pnl_usd: "Realized Net PnL (USD)",
  shrunk_clv: "Shrunk Closing Line Value",
};

const GROUP_LABELS: Record<string, string> = {
  skill: "Skill",
  timing: "Timing",
  sizing: "Sizing",
  specialisation: "Specialisation",
  crowd: "Crowd",
  risk: "Risk",
  execution: "Execution",
  other: "Other",
};

/** The shrinkage strength belongs to the payload; a label never invents one. */
function metricLabel(metric: TraderRankingMetric, lambda: number | null | undefined): string {
  if (metric === "shrunk_roi") {
    return isNumber(lambda) ? `Shrunk Net ROI (EB λ=${lambda})` : METRIC_LABELS.shrunk_roi;
  }
  return METRIC_LABELS[metric];
}

function formatPoints(value: unknown, digits = 4): string {
  return isNumber(value) ? `${fmtNumber(value, digits)} pts` : NOT_AVAILABLE;
}

/** A stored ratio (0–1) rendered as a percentage. A null stays "not available". */
function fmtRatio(value: unknown, digits = 1): string {
  return fmtRate(value, digits);
}

function formatMetricValue(metric: TraderRankingMetric, value: number | null): string {
  if (metric === "net_pnl_usd") return fmtUsd(value);
  if (metric === "shrunk_clv") return formatPoints(value);
  return fmtRatio(value, 2);
}

/** A factor value rendered in the unit the catalogue stored, never rescaled silently. */
function formatFactorValue(value: number | null, unit: string): string {
  if (unit === "ratio") return fmtRatio(value, 2);
  // A legacy ``pct`` payload carries max_drawdown's 0–1 fraction, while
  // ``fmtPct`` expects an already-scaled percent.  Route fractions through
  // ``fmtRate`` so 0.23 still renders as 23.00%, not 0.23%.
  if (unit === "pct") {
    return value !== null && Math.abs(value) <= 1.0
      ? fmtRate(value, 2)
      : fmtPct(value, 2);
  }
  if (unit === "pts") return formatPoints(value);
  if (unit === "count") return fmtInteger(value);
  return fmtNumber(value, 3);
}

function shortWallet(wallet: string): string {
  return wallet.length > 14 ? `${wallet.slice(0, 6)}…${wallet.slice(-4)}` : wallet;
}

function workspaceInstrumentHref(instrumentId: string): string {
  return `/?${workspaceSearchString({
    ...DEFAULT_WORKSPACE_STATE,
    instrument: instrumentId,
    barType: "1m",
  }).replace(/^\?/, "")}`;
}

function groupContributions(
  items: TraderFactorContribution[],
): Array<{ group: string; rows: TraderFactorContribution[] }> {
  const known = FACTOR_GROUPS.map((group) => ({
    group: group as string,
    rows: items.filter((item) => item.group === group),
  }));
  // A group this build has not catalogued is still shown verbatim; moving it
  // into a known family would mislabel the factor.
  const unknown = items.filter(
    (item) => !(FACTOR_GROUPS as readonly string[]).includes(item.group),
  );
  const groups = unknown.length
    ? [...known, { group: "other", rows: unknown }]
    : known;
  return groups.filter((entry) => entry.rows.length > 0);
}

/** One small bar for a cohort z-score, clamped at ±3 standard deviations. */
function ZScoreBar({ value }: { value: number | null }) {
  if (!isNumber(value)) {
    return <span className="text-ink-faint">{NOT_AVAILABLE}</span>;
  }
  const width = Math.min(100, (Math.abs(value) / 3) * 100);
  return (
    <span className="inline-flex items-center gap-1" title="Cohort z-score, bar clamped at ±3">
      <span
        aria-hidden="true"
        className="h-1.5 w-14 overflow-hidden rounded bg-surface-sunken"
      >
        <span
          className={`block h-full ${value >= 0 ? "bg-accent" : "bg-warn"}`}
          style={{ width: `${width}%` }}
        />
      </span>
      <span className="numeric">{fmtNumber(value, 2)}</span>
    </span>
  );
}

function EvalMetrics({ metrics }: { metrics: RegressionEvalMetrics }) {
  return (
    <KeyValue
      columns={2}
      items={[
        { label: "Observations", value: fmtInteger(metrics.n_obs) },
        { label: "Traders", value: fmtInteger(metrics.n_traders) },
        { label: "Markets", value: fmtInteger(metrics.n_markets) },
        { label: "R²", value: fmtNumber(metrics.r2, 3) },
        { label: "Spearman IC", value: fmtNumber(metrics.ic_spearman, 3) },
        { label: "Top-decile spread", value: fmtNumber(metrics.top_decile_spread, 3) },
        { label: "Hit rate", value: fmtRatio(metrics.hit_rate) },
      ]}
    />
  );
}

export function FactorsPage() {
  const [metric, setMetric] = useState<TraderRankingMetric>("shrunk_roi");
  const [league, setLeague] = useState("");
  const [asOf, setAsOf] = useState("");
  // Runtime-only recorded-snapshot mode (`?snapshot=1`): every read comes from
  // the recording, so the filters that would re-query are frozen and labelled.
  const snapshotMode = snapshotEnabled();
  const [customAsOf, setCustomAsOf] = useState("");
  const [asOfError, setAsOfError] = useState<string | null>(null);
  const [selectedWallet, setSelectedWallet] = useState<string | null>(null);
  const [selectedMonth, setSelectedMonth] = useState("");
  const [monthlyActiveOnly, setMonthlyActiveOnly] = useState(false);
  const [monthlyCohort, setMonthlyCohort] = useState<MonthlyLeaderboardCohort>("all");

  const topTraders = useApiResource(
    (signal) =>
      api.topTraders(
        {
          as_of: asOf || undefined,
          metric,
          league: league || undefined,
          top_k: 50,
        },
        signal,
      ),
    [asOf, metric, league],
  );

  // The monthly series is cumulative from the first month of the tape through
  // each month end. It is part of the same factor contract, so it follows the
  // metric toggle but deliberately ignores the single-snapshot and league
  // filters (the artifact is built for the whole Big-4 universe).
  const monthly = useApiResource(
    (signal) =>
      api.topTradersMonthly(
        {
          metric,
          top_k: 50,
          active_only: monthlyActiveOnly || undefined,
          cohort: monthlyCohort === "all" ? undefined : monthlyCohort,
        },
        signal,
      ),
    [metric, monthlyActiveOnly, monthlyCohort],
  );

  const traders = topTraders.data?.traders ?? [];
  const snapshots = topTraders.data?.available_snapshots ?? [];

  // The leaderboard's first row is the default inspection target. A wallet that
  // dropped out of the new ranking (a metric or league change) falls back to
  // the new #1 instead of presenting another snapshot's trader.
  const activeWallet =
    selectedWallet && traders.some((trader) => trader.wallet === selectedWallet)
      ? selectedWallet
      : (traders[0]?.wallet ?? null);

  const profile = useApiResource(
    (signal) =>
      api.traderProfile(
        activeWallet as string,
        { as_of: asOf || undefined, metric },
        signal,
      ),
    [activeWallet, asOf, metric],
    !!activeWallet,
  );

  const model = useApiResource(
    (signal) => api.factorModel({ as_of: asOf || undefined }, signal),
    [asOf],
  );

  const consensus = useApiResource(
    (signal) =>
      api.factorConsensus(
        {
          as_of: asOf || undefined,
          league: league || undefined,
          limit: 100,
        },
        signal,
      ),
    [asOf, league],
  );

  // A custom snapshot that is not in the server's list still needs a visible
  // selected option; it is prepended rather than silently reset to Latest.
  const snapshotOptions = useMemo(() => {
    if (!asOf || snapshots.includes(asOf)) return snapshots;
    return [asOf, ...snapshots];
  }, [asOf, snapshots]);

  const monthlyPeriods = monthly.data?.months ?? [];
  const activeMonth =
    monthlyPeriods.find((period) => period.month === selectedMonth) ??
    monthlyPeriods[monthlyPeriods.length - 1] ??
    null;
  const monthlyTraders = activeMonth?.traders ?? [];

  const applyCustomAsOf = () => {
    const trimmed = customAsOf.trim();
    if (!trimmed) {
      setAsOf("");
      setAsOfError(null);
      return;
    }
    // UTC only (AGENTS.md §2): a bare ``2026-05-31T12:00:00`` is parsed as
    // local time, so require an explicit ``Z`` or ``±HH:MM`` designator.
    const hasUtcDesignator = /(?:[zZ]|[+-]\d{2}:\d{2})$/.test(trimmed);
    const parsed = new Date(trimmed);
    if (!hasUtcDesignator || Number.isNaN(parsed.getTime())) {
      setAsOfError(
        "Enter an ISO-8601 UTC timestamp with an explicit Z or ±HH:MM offset, for example 2026-05-31T23:59:59Z.",
      );
      return;
    }
    setAsOf(parsed.toISOString());
    setAsOfError(null);
  };

  const data = topTraders.data;
  const profileData = profile.data;
  const modelData = model.data;
  const consensusData = consensus.data;

  return (
    <div className="mx-auto flex max-w-[1300px] flex-col gap-3 p-3">
      <header className="flex flex-wrap items-end gap-3">
        <div className="min-w-0">
          <h1 className="text-[15px] font-semibold text-ink">Top-Trader Factor Model</h1>
          <p className="max-w-3xl text-[11px] leading-relaxed text-ink-muted">
            Point-in-time causal decomposition of Polymarket Big-4 football traders across 18
            factors: walk-forward Ridge/ElasticNet weights, cohort z-scores and a skill-weighted
            smart-money consensus. Every value is an empirical snapshot at the selected instant;
            nothing here is a forecast or a profitability claim.
          </p>
        </div>
        <div className="ml-auto flex flex-wrap items-end gap-3">
          <VersionChip
            label="factor data"
            value={data?.data_version}
            title={data?.data_version ?? undefined}
          />
          {snapshotMode ? (
            <span
              className="badge"
              data-testid="snapshot-badge"
              title="Recorded snapshot: every value comes from the checked-in development recording. The filters below are frozen because changing them cannot re-query."
            >
              Recorded snapshot
            </span>
          ) : null}
          <span className="numeric text-[10px] text-ink-muted" data-testid="as-of-utc">
            as of {fmtTimestamp(data?.as_of_utc)}
          </span>
          <label>
            <span className="label">As-of snapshot</span>
            <select
              className="input mt-1 w-auto"
              value={asOf}
              disabled={snapshotMode}
              onChange={(event) => {
                setAsOf(event.target.value);
                setAsOfError(null);
              }}
              aria-label="As-of snapshot"
              title={
                snapshotMode
                  ? "Frozen: this page is showing one recorded snapshot"
                  : "Inspect top traders, factors and consensus as they stood at this instant; only trades at or before it enter the decomposition"
              }
            >
              <option value="">Latest</option>
              {snapshotOptions.map((snapshot) => (
                <option key={snapshot} value={snapshot}>
                  {fmtTimestamp(snapshot)}
                </option>
              ))}
            </select>
          </label>
          <div>
            <label>
              <span className="label">Custom as-of (ISO UTC)</span>
              <input
                className="input mt-1 w-[190px]"
                value={customAsOf}
                disabled={snapshotMode}
                onChange={(event) => setCustomAsOf(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter") applyCustomAsOf();
                }}
                placeholder="2026-05-31T23:59:59Z"
                aria-label="Custom as-of snapshot"
                aria-invalid={asOfError ? true : undefined}
                title={
                  snapshotMode
                    ? "Frozen: this page is showing one recorded snapshot"
                    : "Apply an arbitrary ISO-8601 UTC instant, not only the stored snapshots"
                }
              />
            </label>
            {asOfError ? (
              <p className="mt-0.5 max-w-[220px] text-[10px] text-negative" role="alert">
                {asOfError}
              </p>
            ) : null}
          </div>
          <button type="button" className="btn" onClick={applyCustomAsOf} disabled={snapshotMode}>
            Apply as-of
          </button>
          <div>
            <span className="label">Ranking metric</span>
            <div
              className="mt-1 flex flex-wrap gap-1"
              role="group"
              aria-label="Ranking metric"
            >
              {TRADER_RANKING_METRICS.map((option) => (
                <button
                  key={option}
                  type="button"
                  className={metric === option ? "btn-primary" : "btn"}
                  aria-pressed={metric === option}
                  disabled={snapshotMode}
                  title={
                    snapshotMode
                      ? "Frozen: this page is showing one recorded snapshot"
                      : undefined
                  }
                  onClick={() => setMetric(option)}
                >
                  {metricLabel(option, data?.shrinkage_lambda)}
                </button>
              ))}
            </div>
          </div>
          <label>
            <span className="label">League</span>
            <select
              className="input mt-1 w-auto"
              value={league}
              disabled={snapshotMode}
              onChange={(event) => setLeague(event.target.value)}
              aria-label="Filter by league"
              title={
                snapshotMode
                  ? "Frozen: this page is showing one recorded snapshot"
                  : "Restrict the ranking and consensus to one competition"
              }
            >
              {LEAGUE_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <button type="button" className="btn" onClick={topTraders.reload} disabled={snapshotMode}>
            Refresh
          </button>
        </div>
      </header>

      {/* Panel A — leaderboard ------------------------------------------------ */}
      <Panel
        title="Leaderboard at snapshot"
        actions={
          <span className="badge normal-case tracking-normal">
            {fmtInteger(traders.length)} ranked
            {data ? ` · top_k ${fmtInteger(data.top_k)}` : ""}
          </span>
        }
        bodyClassName=""
      >
        {topTraders.loading ? (
          <LoadingState rows={7} label="Loading top traders" />
        ) : topTraders.error ? (
          <ErrorState
            error={topTraders.error}
            title="Top-trader ranking unavailable"
            onRetry={topTraders.reload}
          />
        ) : traders.length === 0 ? (
          <EmptyState
            title="No ranked traders at this snapshot"
            message="No wallet clears the minimum resolved-market and notional thresholds at the selected instant, metric and league. Choose another snapshot or widen the league filter."
          />
        ) : (
          <div className="max-h-[58vh] overflow-auto">
            <table className="w-full border-collapse text-[11px]">
              <caption className="sr-only">
                Top traders ranked by the selected metric at {fmtTimestamp(data?.as_of_utc)}
              </caption>
              <thead className="sticky top-0 bg-surface-raised">
                <tr className="border-b border-line">
                  <th scope="col" className="table-head px-2 py-1 text-right">Rank</th>
                  <th scope="col" className="table-head px-2 py-1">Wallet</th>
                  <th scope="col" className="table-head px-2 py-1 text-right">
                    {metricLabel(metric, data?.shrinkage_lambda)}
                  </th>
                  <th scope="col" className="table-head px-2 py-1 text-right">Shrunk ROI</th>
                  <th scope="col" className="table-head px-2 py-1 text-right">
                    Realized Net PnL (USD)
                  </th>
                  <th scope="col" className="table-head px-2 py-1 text-right">
                    Shrunk CLV
                  </th>
                  <th scope="col" className="table-head px-2 py-1 text-right">
                    Resolved markets
                  </th>
                  <th scope="col" className="table-head px-2 py-1 text-right">
                    Notional (USD)
                  </th>
                  <th scope="col" className="table-head px-2 py-1 text-right">Win rate</th>
                  <th scope="col" className="table-head px-2 py-1 text-right">
                    Composite skill
                  </th>
                  <th scope="col" className="table-head px-2 py-1 text-right">
                    Consensus weight
                  </th>
                  <th scope="col" className="table-head px-2 py-1">Best league / leg</th>
                </tr>
              </thead>
              <tbody>
                {traders.map((trader) => {
                  const isActive = trader.wallet === activeWallet;
                  return (
                    <tr
                      key={trader.wallet}
                      className={`border-b border-line/60 ${
                        isActive ? "bg-surface-sunken" : "hover:bg-surface-sunken/60"
                      }`}
                    >
                      <td className="numeric px-2 py-1 text-right">{trader.rank}</td>
                      <td className="px-2 py-1">
                        <span className="flex items-center gap-1">
                          <button
                            type="button"
                            className="numeric truncate text-left text-ink hover:underline"
                            aria-label={`Inspect trader ${trader.wallet}`}
                            aria-pressed={isActive}
                            title={trader.wallet}
                            onClick={() => setSelectedWallet(trader.wallet)}
                          >
                            {shortWallet(trader.wallet)}
                          </button>
                          <CopyButton value={trader.wallet} />
                        </span>
                      </td>
                      <td className="numeric px-2 py-1 text-right">
                        {formatMetricValue(metric, trader.metric_value)}
                      </td>
                      <td className="numeric px-2 py-1 text-right">
                        {fmtRatio(trader.shrunk_roi, 2)}
                      </td>
                      <td className="numeric px-2 py-1 text-right">
                        {fmtUsd(trader.net_pnl_usd)}
                      </td>
                      <td className="numeric px-2 py-1 text-right">
                        {formatPoints(trader.shrunk_clv)}
                      </td>
                      <td className="numeric px-2 py-1 text-right">
                        {fmtInteger(trader.resolved_markets_count)}
                      </td>
                      <td className="numeric px-2 py-1 text-right">
                        {fmtUsd(trader.total_notional_usd, { digits: 0 })}
                      </td>
                      <td className="numeric px-2 py-1 text-right">
                        {fmtRatio(trader.win_rate)}
                      </td>
                      <td className="numeric px-2 py-1 text-right">
                        {fmtNumber(trader.composite_skill_score, 2)}
                      </td>
                      <td className="numeric px-2 py-1 text-right">
                        {fmtRatio(trader.normalized_weight)}
                      </td>
                      <td className="px-2 py-1 text-[10px] text-ink-muted">
                        {trader.best_league || trader.best_leg
                          ? `${trader.best_league ?? NOT_AVAILABLE} · ${
                              trader.best_leg ?? NOT_AVAILABLE
                            }`
                          : NOT_AVAILABLE}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        <div className="border-t border-line px-2 py-1">
          <SourceNote>
            Rankings use only resolved markets and trades at or before the snapshot instant.
            Thresholds: {fmtInteger(data?.min_resolved_markets)} resolved markets,{" "}
            {fmtUsd(data?.min_notional_usd, { digits: 0 })} notional; empirical-Bayes shrinkage
            λ = {fmtNumber(data?.shrinkage_lambda, 0)}.
          </SourceNote>
        </div>
      </Panel>

      {/* Panel B — monthly cumulative leaderboards --------------------------- */}
      <Panel
        title="Monthly top-50 — cumulative from data start"
        actions={
          <span className="badge normal-case tracking-normal">
            {fmtInteger(monthlyTraders.length)} ranked ·{" "}
            {fmtInteger(monthlyPeriods.length)} month ends
          </span>
        }
        bodyClassName=""
      >
        {monthly.loading ? (
          <LoadingState rows={5} label="Loading monthly leaderboards" />
        ) : monthly.error ? (
          <ErrorState
            error={monthly.error}
            title="Monthly leaderboards unavailable"
            onRetry={monthly.reload}
          />
        ) : !activeMonth ? (
          <EmptyState
            title="No monthly leaderboards yet"
            message="The monthly artifact has no month ends. Build it with scripts/build_trader_leaderboards.py, then refresh."
          />
        ) : (
          <>
            <div className="flex flex-wrap items-end gap-3 border-b border-line px-2 py-2">
              <label>
                <span className="label">Month end</span>
                <select
                  className="input mt-1 w-auto"
                  value={activeMonth.month}
                  onChange={(event) => setSelectedMonth(event.target.value)}
                  aria-label="Monthly leaderboard month end"
                  title="Cumulative ranking from the start of the tape through this month end"
                >
                  {monthlyPeriods.map((period) => (
                    <option key={period.month} value={period.month}>
                      {period.month} · {fmtTimestamp(period.as_of_utc)}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex items-center gap-2 pb-1">
                <input
                  type="checkbox"
                  className="h-3.5 w-3.5 accent-current"
                  checked={monthlyActiveOnly}
                  disabled={snapshotMode}
                  onChange={(event) => setMonthlyActiveOnly(event.target.checked)}
                  aria-label="Show only traders active in the last 31 days"
                  title={
                    snapshotMode
                      ? "Frozen: this page is showing one recorded snapshot"
                      : "Keep only wallets with a fill in the last 31 days"
                  }
                />
                <span className="label">Active ≤31d</span>
              </label>
              <label>
                <span className="label">Cohort</span>
                <select
                  className="input mt-1 w-auto"
                  value={monthlyCohort}
                  disabled={snapshotMode}
                  onChange={(event) =>
                    setMonthlyCohort(event.target.value as MonthlyLeaderboardCohort)
                  }
                  aria-label="Monthly leaderboard cohort preset"
                  title={
                    snapshotMode
                      ? "Frozen: this page is showing one recorded snapshot"
                      : "Apply a stored sharp-cohort preset to the top-50 rows"
                  }
                >
                  {COHORT_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                </select>
              </label>
              <span className="numeric text-[10px] text-ink-muted">
                window {fmtTimestamp(activeMonth.window_start_utc)} →{" "}
                {fmtTimestamp(activeMonth.as_of_utc)}
              </span>
              <span className="badge normal-case tracking-normal">
                {metricLabel(metric, monthly.data?.shrinkage_lambda)}
              </span>
              <span className="numeric text-[10px] text-ink-faint">
                {monthly.data?.source === "rebuilt"
                  ? "rebuilt from the current data version"
                  : "stored artifact"}
              </span>
            </div>
            {monthlyTraders.length === 0 ? (
              <EmptyState
                title="No ranked traders at this month end"
                message="No wallet clears the resolved-market and notional floors by this month end. Choose a later month."
              />
            ) : (
              <div className="max-h-[48vh] overflow-auto">
                <table className="w-full border-collapse text-[11px]">
                  <caption className="sr-only">
                    Cumulative top traders from {fmtTimestamp(activeMonth.window_start_utc)} to{" "}
                    {fmtTimestamp(activeMonth.as_of_utc)}
                  </caption>
                  <thead className="sticky top-0 bg-surface-raised">
                    <tr className="border-b border-line">
                      <th scope="col" className="table-head px-2 py-1 text-right">Rank</th>
                      <th scope="col" className="table-head px-2 py-1">Wallet</th>
                      <th scope="col" className="table-head px-2 py-1">Sharp</th>
                      <th scope="col" className="table-head px-2 py-1 text-right">
                        {metricLabel(metric, monthly.data?.shrinkage_lambda)}
                      </th>
                      <th scope="col" className="table-head px-2 py-1 text-right">Shrunk ROI</th>
                      <th
                        scope="col"
                        className="table-head px-2 py-1 text-right"
                        title="Empirical-Bayes ROI shrunk on the weaker of market count and notional"
                      >
                        Notional-Shrunk ROI
                      </th>
                      <th scope="col" className="table-head px-2 py-1 text-right">
                        Realized Net PnL (USD)
                      </th>
                      <th
                        scope="col"
                        className="table-head px-2 py-1"
                        title="Active within 31 days, with days since the last fill"
                      >
                        Activity
                      </th>
                      <th
                        scope="col"
                        className="table-head px-2 py-1 text-right"
                        title="ROI on fills placed before kickoff"
                      >
                        Pre-Kickoff ROI
                      </th>
                      <th
                        scope="col"
                        className="table-head px-2 py-1 text-right"
                        title="ROI on fills placed after a known kickoff (unknown lifecycle excluded)"
                      >
                        In-Play ROI
                      </th>
                      <th
                        scope="col"
                        className="table-head px-2 py-1 text-right"
                        title="Share of notional buying the NO token"
                      >
                        NO-Buy %
                      </th>
                      <th
                        scope="col"
                        className="table-head px-2 py-1 text-right"
                        title="Share of notional traded at entry probabilities 0.30–0.65"
                      >
                        Mid-Band 0.30–0.65 %
                      </th>
                      <th
                        scope="col"
                        className="table-head px-2 py-1 text-right"
                        title="CLV trade coverage (CLV-eligible fills / total fills)"
                      >
                        CLV coverage
                      </th>
                      <th scope="col" className="table-head px-2 py-1 text-right">
                        Shrunk CLV
                      </th>
                      <th scope="col" className="table-head px-2 py-1 text-right">
                        Resolved markets
                      </th>
                      <th scope="col" className="table-head px-2 py-1 text-right">
                        Notional (USD)
                      </th>
                      <th scope="col" className="table-head px-2 py-1 text-right">Win rate</th>
                      <th scope="col" className="table-head px-2 py-1">Last trade</th>
                    </tr>
                  </thead>
                  <tbody>
                    {monthlyTraders.map((trader) => (
                      <tr
                        key={`${activeMonth.month}-${trader.wallet}`}
                        className="border-b border-line/60 hover:bg-surface-sunken/60"
                      >
                        <td className="numeric px-2 py-1 text-right">{trader.rank}</td>
                        <td className="px-2 py-1">
                          <span className="flex items-center gap-1">
                            <button
                              type="button"
                              className="numeric truncate text-left text-ink hover:underline"
                              aria-label={`Inspect monthly trader ${trader.wallet}`}
                              title={`Inspect ${trader.wallet} as of ${fmtTimestamp(activeMonth.as_of_utc)}`}
                              onClick={() => {
                                setSelectedWallet(trader.wallet);
                                setAsOf(activeMonth.as_of_utc);
                              }}
                            >
                              {shortWallet(trader.wallet)}
                            </button>
                            <CopyButton value={trader.wallet} />
                          </span>
                        </td>
                        <td className="px-2 py-1">
                          {trader.is_a3_whale_sharp ? (
                            <span
                              className="badge-positive"
                              title="A3 Whale Sharp: active, ≥$50k notional, positive shrunk ROI and CLV"
                            >
                              A3
                            </span>
                          ) : trader.is_a2_scalable_sharp ? (
                            <span
                              className="badge-positive"
                              title="A2 Scalable Sharp: active, ≥$10k notional, positive shrunk ROI and CLV"
                            >
                              A2
                            </span>
                          ) : null}
                        </td>
                        <td className="numeric px-2 py-1 text-right">
                          {formatMetricValue(metric, trader.metric_value)}
                        </td>
                        <td className="numeric px-2 py-1 text-right">
                          {fmtRatio(trader.shrunk_roi, 2)}
                        </td>
                        <td className="numeric px-2 py-1 text-right">
                          {fmtRatio(trader.notional_shrunk_roi, 2)}
                        </td>
                        <td className="numeric px-2 py-1 text-right">
                          {fmtUsd(trader.net_pnl_usd)}
                        </td>
                        <td className="px-2 py-1">
                          <span
                            className={trader.active_within_31d ? "badge-positive" : "badge"}
                            title={
                              trader.active_within_31d
                                ? "Filled within the last 31 days"
                                : "No fill in the last 31 days"
                            }
                          >
                            {trader.active_within_31d ? "Active" : "Dormant"}
                          </span>
                          {trader.days_since_last_trade !== null ? (
                            <span className="numeric ml-1 text-[10px] text-ink-muted">
                              {fmtInteger(trader.days_since_last_trade)}d
                            </span>
                          ) : null}
                        </td>
                        <td className="numeric px-2 py-1 text-right">
                          {fmtRatio(trader.pre_kickoff_roi, 2)}
                        </td>
                        <td className="numeric px-2 py-1 text-right">
                          {fmtRatio(trader.in_play_roi, 2)}
                        </td>
                        <td className="numeric px-2 py-1 text-right">
                          {fmtRatio(trader.no_buy_notional_share)}
                        </td>
                        <td className="numeric px-2 py-1 text-right">
                          {fmtRatio(trader.mid_band_notional_share)}
                        </td>
                        <td className="numeric px-2 py-1 text-right">
                          {fmtRatio(trader.clv_coverage_ratio, 0)}
                        </td>
                        <td className="numeric px-2 py-1 text-right">
                          {formatPoints(trader.shrunk_clv)}
                        </td>
                        <td className="numeric px-2 py-1 text-right">
                          {fmtInteger(trader.resolved_markets_count)}
                        </td>
                        <td className="numeric px-2 py-1 text-right">
                          {fmtUsd(trader.total_notional_usd, { digits: 0 })}
                        </td>
                        <td className="numeric px-2 py-1 text-right">
                          {fmtRatio(trader.win_rate)}
                        </td>
                        <td className="numeric px-2 py-1 text-[10px] text-ink-muted">
                          {fmtTimestamp(trader.last_trade_ts_utc)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <div className="border-t border-line px-2 py-1">
              <SourceNote>
                Each month is reranked from the start of the tape through that month end, using
                only resolved markets and fills at or before it. Select a wallet to inspect its
                factor profile at the same instant. The monthly artifact covers the whole Big-4
                universe; the league filter applies to the snapshot table above. The cohort and
                Active ≤31d filters narrow the stored top-50 rows for the selected month end;
                they do not rebuild the ranking. Floors:{" "}
                {fmtInteger(monthly.data?.min_resolved_markets)} resolved markets,{" "}
                {fmtUsd(monthly.data?.min_notional_usd, { digits: 0 })} notional.
              </SourceNote>
            </div>
          </>
        )}
      </Panel>

      {/* Panel C — selected trader ------------------------------------------- */}
      <Panel
        title="Selected trader — 18-factor decomposition"
        actions={
          activeWallet ? (
            <span className="numeric normal-case tracking-normal text-[10px] text-ink-faint">
              {shortWallet(activeWallet)}
            </span>
          ) : null
        }
        bodyClassName=""
      >
        {!activeWallet ? (
          <EmptyState
            title="Select a trader"
            message="Choose a leaderboard row to inspect that wallet's factor decomposition, league history and recent markets."
          />
        ) : profile.loading ? (
          <LoadingState rows={6} label="Loading trader profile" />
        ) : profile.error ? (
          <ErrorState
            error={profile.error}
            title="Trader profile unavailable"
            onRetry={profile.reload}
          />
        ) : profileData ? (
          <div className="space-y-3 p-3">
            <KeyValue
              columns={3}
              items={[
                { label: "Wallet", value: profileData.wallet, title: profileData.wallet },
                { label: "Rank", value: fmtInteger(profileData.summary.rank) },
                {
                  label: "Dataset",
                  value: (
                    <VersionChip
                      label="data"
                      value={profileData.data_version}
                      title={profileData.data_version || undefined}
                    />
                  ),
                },
                {
                  label: "Resolved markets",
                  value: fmtInteger(profileData.summary.resolved_markets_count),
                },
                {
                  label: "Notional (USD)",
                  value: fmtUsd(profileData.summary.total_notional_usd, { digits: 0 }),
                },
                { label: "Win rate", value: fmtRatio(profileData.summary.win_rate) },
                { label: "Shrunk ROI", value: fmtRatio(profileData.summary.shrunk_roi, 2) },
                { label: "Realized Net PnL", value: fmtUsd(profileData.summary.net_pnl_usd) },
                { label: "Shrunk CLV", value: formatPoints(profileData.summary.shrunk_clv) },
                {
                  label: "Predicted alpha",
                  value: fmtNumber(profileData.summary.predicted_alpha, 3),
                },
                {
                  label: "Factor completeness",
                  value: fmtRatio(profileData.summary.factor_completeness),
                },
                {
                  label: "Snapshot",
                  value: fmtTimestamp(profileData.as_of_utc),
                },
              ]}
            />

            <div>
              <h3 className="label mb-1">Factor families</h3>
              {groupContributions(profileData.factor_breakdown).length === 0 ? (
                <p className="text-[11px] text-ink-faint">
                  The factor breakdown is not available in this profile record.
                </p>
              ) : (
                <div className="space-y-2">
                  {groupContributions(profileData.factor_breakdown).map((entry) => (
                    <section
                      key={entry.group}
                      aria-label={`${GROUP_LABELS[entry.group] ?? entry.group} factors`}
                    >
                      <h4 className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint">
                        {GROUP_LABELS[entry.group] ?? entry.group}
                      </h4>
                      <table className="w-full border-collapse text-[11px]">
                        <thead>
                          <tr className="border-b border-line">
                            <th scope="col" className="table-head px-2 py-1">Factor</th>
                            <th scope="col" className="table-head px-2 py-1 text-right">
                              Raw value
                            </th>
                            <th scope="col" className="table-head px-2 py-1">Cohort z</th>
                            <th scope="col" className="table-head px-2 py-1 text-right">Beta</th>
                            <th scope="col" className="table-head px-2 py-1 text-right">
                              Contribution
                            </th>
                          </tr>
                        </thead>
                        <tbody>
                          {entry.rows.map((item) => (
                            <tr
                              key={item.factor_id}
                              className="border-b border-line/60"
                              title={
                                item.higher_is_better
                                  ? "Catalogue records higher as better"
                                  : "Catalogue records lower as better"
                              }
                            >
                              <td className="px-2 py-1 text-ink">
                                {item.label}
                                <span className="ml-1 text-[9px] text-ink-faint">
                                  {item.higher_is_better ? "↑" : "↓"}
                                </span>
                              </td>
                              <td className="numeric px-2 py-1 text-right">
                                {formatFactorValue(item.raw_value, item.unit)}
                              </td>
                              <td className="px-2 py-1">
                                <ZScoreBar value={item.z_score} />
                              </td>
                              <td className="numeric px-2 py-1 text-right">
                                {fmtNumber(item.beta, 4)}
                              </td>
                              <td className="numeric px-2 py-1 text-right">
                                {fmtNumber(item.contribution, 4)}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </section>
                  ))}
                </div>
              )}
            </div>

            <div>
              <h3 className="label mb-1">League breakdown</h3>
              {profileData.league_breakdown.length === 0 ? (
                <p className="text-[11px] text-ink-faint">
                  No resolved league history is stored for this wallet.
                </p>
              ) : (
                <table className="w-full border-collapse text-[11px]">
                  <caption className="sr-only">League breakdown</caption>
                  <thead>
                    <tr className="border-b border-line">
                      <th scope="col" className="table-head px-2 py-1">League</th>
                      <th scope="col" className="table-head px-2 py-1 text-right">
                        Resolved markets
                      </th>
                      <th scope="col" className="table-head px-2 py-1 text-right">Notional (USD)</th>
                      <th scope="col" className="table-head px-2 py-1 text-right">Raw ROI</th>
                      <th scope="col" className="table-head px-2 py-1 text-right">Shrunk ROI</th>
                      <th scope="col" className="table-head px-2 py-1 text-right">
                        Realized Net PnL (USD)
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {profileData.league_breakdown.map((row) => (
                      <tr key={row.league} className="border-b border-line/60">
                        <td className="px-2 py-1 text-ink">{row.league || NOT_AVAILABLE}</td>
                        <td className="numeric px-2 py-1 text-right">
                          {fmtInteger(row.resolved_markets)}
                        </td>
                        <td className="numeric px-2 py-1 text-right">
                          {fmtUsd(row.notional_usd, { digits: 0 })}
                        </td>
                        <td className="numeric px-2 py-1 text-right">{fmtRatio(row.raw_roi, 2)}</td>
                        <td className="numeric px-2 py-1 text-right">
                          {fmtRatio(row.shrunk_roi, 2)}
                        </td>
                        <td className="numeric px-2 py-1 text-right">
                          {fmtUsd(row.net_pnl_usd)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>

            <div>
              <h3 className="label mb-1">Recent markets</h3>
              {profileData.recent_markets.length === 0 ? (
                <p className="text-[11px] text-ink-faint">
                  No recent markets are stored for this wallet.
                </p>
              ) : (
                <div className="max-h-72 overflow-auto">
                  <table className="w-full border-collapse text-[11px]">
                    <caption className="sr-only">Recent markets</caption>
                    <thead className="sticky top-0 bg-surface-raised">
                      <tr className="border-b border-line">
                        <th scope="col" className="table-head px-2 py-1">Match</th>
                        <th scope="col" className="table-head px-2 py-1">League</th>
                        <th scope="col" className="table-head px-2 py-1">Leg</th>
                        <th scope="col" className="table-head px-2 py-1">Token</th>
                        <th scope="col" className="table-head px-2 py-1">Phase</th>
                        <th scope="col" className="table-head px-2 py-1 text-right">Notional (USD)</th>
                        <th scope="col" className="table-head px-2 py-1 text-right">
                          Avg exec price
                        </th>
                        <th scope="col" className="table-head px-2 py-1 text-right">CLV</th>
                        <th scope="col" className="table-head px-2 py-1 text-right">
                          Realized PnL (USD)
                        </th>
                        <th scope="col" className="table-head px-2 py-1">Settled</th>
                      </tr>
                    </thead>
                    <tbody>
                      {profileData.recent_markets.map((market) => (
                        <tr
                          key={`${market.condition_id}:${market.token_symbol}`}
                          className="border-b border-line/60"
                        >
                          <td className="px-2 py-1 text-ink">
                            {market.instrument_id ? (
                              <Link
                                className="text-accent hover:underline"
                                to={workspaceInstrumentHref(market.instrument_id)}
                                title={`Open ${market.instrument_id} on the Research Workspace chart`}
                              >
                                {market.match_key ?? market.condition_id}
                              </Link>
                            ) : (
                              (market.match_key ?? market.condition_id)
                            )}
                          </td>
                          <td className="px-2 py-1 text-ink-muted">
                            {market.league ?? NOT_AVAILABLE}
                          </td>
                          <td className="px-2 py-1 text-ink-muted">
                            {market.leg ?? NOT_AVAILABLE}
                          </td>
                          <td className="px-2 py-1 text-ink-muted">
                            {market.token_symbol || NOT_AVAILABLE}
                          </td>
                          <td className="px-2 py-1 text-ink-muted">{market.phase}</td>
                          <td className="numeric px-2 py-1 text-right">
                            {fmtUsd(market.notional_usd, { digits: 0 })}
                          </td>
                          <td className="numeric px-2 py-1 text-right">
                            {fmtProbability(market.avg_exec_price)}
                          </td>
                          <td className="numeric px-2 py-1 text-right">
                            {formatPoints(market.clv, 4)}
                          </td>
                          <td className="numeric px-2 py-1 text-right">
                            {fmtUsd(market.realized_pnl_usd)}
                          </td>
                          <td className="px-2 py-1">
                            <span className={market.settled ? "badge-positive" : "badge-warn"}>
                              {market.settled ? "settled" : "open"}
                            </span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
            <SourceNote>
              Contributions are the regression beta applied to this trader's stored factor value;
              a null factor or weight is shown as not available. Recent markets are the stored
              positions behind the profile, not a trade recommendation.
            </SourceNote>
          </div>
        ) : null}
      </Panel>

      {/* Panel C — regression and consensus ----------------------------------- */}
      <Panel title="Point-in-time factor regression" bodyClassName="">
        {modelData ? (
          <div className="flex flex-wrap items-center gap-3 border-b border-line px-3 py-1.5">
            <span className="badge normal-case tracking-normal">
              estimator {modelData.estimator || NOT_AVAILABLE}
            </span>
            <span className="badge normal-case tracking-normal">
              target {modelData.target || NOT_AVAILABLE}
            </span>
            <span className="badge normal-case tracking-normal">
              L2 α {fmtNumber(modelData.l2_alpha, 4)} · L1 ratio{" "}
              {fmtNumber(modelData.l1_ratio, 2)}
            </span>
            <span className="badge normal-case tracking-normal">
              split {modelData.split_mode || NOT_AVAILABLE}
            </span>
            <span className="text-[10px] text-ink-faint">
              right-censored excluded{" "}
              {fmtInteger(modelData.right_censored_excluded_count)}
            </span>
          </div>
        ) : null}
        {model.loading ? (
          <LoadingState rows={5} label="Loading factor regression" />
        ) : model.error ? (
          <ErrorState
            error={model.error}
            title="Factor regression unavailable"
            onRetry={model.reload}
          />
        ) : modelData ? (
          <div className="space-y-3 p-3">
            <div className="grid gap-3 md:grid-cols-2">
              <section aria-label="Walk-forward train metrics" className="panel">
                <header className="panel-title">
                  <span>Walk-forward train</span>
                  <span className="normal-case tracking-normal text-[10px] text-ink-faint">
                    {fmtDate(modelData.train_window.start_utc)} →{" "}
                    {fmtDate(modelData.train_window.end_utc)}
                  </span>
                </header>
                <div className="p-3">
                  <EvalMetrics metrics={modelData.train_metrics} />
                </div>
              </section>
              <section aria-label="Out-of-sample holdout metrics" className="panel">
                <header className="panel-title">
                  <span>Out-of-sample holdout</span>
                  <span className="normal-case tracking-normal text-[10px] text-ink-faint">
                    {fmtDate(modelData.holdout_window.start_utc)} →{" "}
                    {fmtDate(modelData.holdout_window.end_utc)}
                  </span>
                </header>
                <div className="p-3">
                  <EvalMetrics metrics={modelData.holdout_metrics} />
                </div>
              </section>
            </div>

            <div>
              <h3 className="label mb-1">Factor coefficients</h3>
              {modelData.coefficients.length === 0 ? (
                <p className="text-[11px] text-ink-faint">
                  No fitted coefficients are stored for this snapshot.
                </p>
              ) : (
                <div className="max-h-80 overflow-auto">
                  <table className="w-full border-collapse text-[11px]">
                    <caption className="sr-only">
                      Ridge/ElasticNet coefficients over the 18 factors
                    </caption>
                    <thead className="sticky top-0 bg-surface-raised">
                      <tr className="border-b border-line">
                        <th scope="col" className="table-head px-2 py-1">Factor</th>
                        <th scope="col" className="table-head px-2 py-1">Family</th>
                        <th scope="col" className="table-head px-2 py-1 text-right">Beta</th>
                        <th scope="col" className="table-head px-2 py-1 text-right">t-stat</th>
                        <th scope="col" className="table-head px-2 py-1 text-right">
                          Normalized weight (%)
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {modelData.coefficients.map((coefficient) => (
                        <tr
                          key={coefficient.factor_id}
                          className="border-b border-line/60"
                        >
                          <td className="px-2 py-1 text-ink">{coefficient.label}</td>
                          <td className="px-2 py-1 text-[10px] text-ink-muted">
                            {GROUP_LABELS[coefficient.group] ?? coefficient.group}
                          </td>
                          <td className="numeric px-2 py-1 text-right">
                            {fmtNumber(coefficient.beta, 4)}
                          </td>
                          <td className="numeric px-2 py-1 text-right">
                            {fmtNumber(coefficient.t_stat, 2)}
                          </td>
                          <td className="numeric px-2 py-1 text-right">
                            {fmtPct(coefficient.normalized_weight_pct, 2)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
              {Object.keys(modelData.fixed_effects).length > 0 ? (
                <p className="mt-1 text-[10px] text-ink-muted">
                  Fixed effects:{" "}
                  {Object.entries(modelData.fixed_effects)
                    .map(([key, value]) => `${key} ${fmtNumber(value, 4)}`)
                    .join(" · ")}
                </p>
              ) : (
                <p className="mt-1 text-[10px] text-ink-faint">
                  Fixed effects: {NOT_AVAILABLE}
                </p>
              )}
            </div>
            <SourceNote>
              Metrics are the stored regression evaluation: in-sample walk-forward folds and the
              untouched holdout window. R², Spearman IC and the top-decile spread are reported in
              the target's stored unit and are never rescaled or rounded up.
            </SourceNote>
          </div>
        ) : null}
      </Panel>

      <Panel
        title="Smart-money market consensus"
        actions={
          <span className="badge normal-case tracking-normal">
            {fmtInteger(consensusData?.markets.length ?? 0)} markets
          </span>
        }
        bodyClassName=""
      >
        {consensus.loading ? (
          <LoadingState rows={5} label="Loading market consensus" />
        ) : consensus.error ? (
          <ErrorState
            error={consensus.error}
            title="Market consensus unavailable"
            onRetry={consensus.reload}
          />
        ) : (consensusData?.markets.length ?? 0) === 0 ? (
          <EmptyState
            title="No consensus markets at this snapshot"
            message="No market at the selected instant has a top-trader position in the chosen league. Choose another snapshot or league."
          />
        ) : (
          <div className="max-h-80 overflow-auto">
            <table className="w-full border-collapse text-[11px]">
              <caption className="sr-only">
                Skill-weighted smart-money consensus against the market price
              </caption>
              <thead className="sticky top-0 bg-surface-raised">
                <tr className="border-b border-line">
                  <th scope="col" className="table-head px-2 py-1">Market</th>
                  <th scope="col" className="table-head px-2 py-1">League</th>
                  <th scope="col" className="table-head px-2 py-1">Leg</th>
                  <th scope="col" className="table-head px-2 py-1">Phase</th>
                  <th scope="col" className="table-head px-2 py-1 text-right">
                    Market price YES
                  </th>
                  <th scope="col" className="table-head px-2 py-1 text-right">
                    Raw crowd prob
                  </th>
                  <th scope="col" className="table-head px-2 py-1 text-right">
                    Skill-weighted prob
                  </th>
                  <th scope="col" className="table-head px-2 py-1 text-right">
                    Consensus edge
                  </th>
                  <th scope="col" className="table-head px-2 py-1 text-right">
                    Disagreement
                  </th>
                  <th scope="col" className="table-head px-2 py-1 text-right">
                    Top traders
                  </th>
                </tr>
              </thead>
              <tbody>
                {(consensusData?.markets ?? []).map((market) => (
                  <tr
                    key={`${market.condition_id}:${market.phase}`}
                    className="border-b border-line/60"
                  >
                    <td className="max-w-[280px] px-2 py-1 text-ink">
                      {market.instrument_id ? (
                        <Link
                          className="block truncate text-accent hover:underline"
                          to={workspaceInstrumentHref(market.instrument_id)}
                          title={`Open ${market.instrument_id} on the Research Workspace chart`}
                        >
                          {market.question ??
                            market.match_key ??
                            market.slug ??
                            market.condition_id}
                        </Link>
                      ) : (
                        <span className="block truncate">
                          {market.question ??
                            market.match_key ??
                            market.slug ??
                            market.condition_id ??
                            NOT_AVAILABLE}
                        </span>
                      )}
                    </td>
                    <td className="px-2 py-1 text-ink-muted">
                      {market.league ?? NOT_AVAILABLE}
                    </td>
                    <td className="px-2 py-1 text-ink-muted">{market.leg ?? NOT_AVAILABLE}</td>
                    <td className="px-2 py-1 text-ink-muted">{market.phase}</td>
                    <td className="numeric px-2 py-1 text-right">
                      {fmtProbability(market.market_price_yes)}
                    </td>
                    <td className="numeric px-2 py-1 text-right">
                      {fmtProbability(market.raw_crowd_prob)}
                    </td>
                    <td className="numeric px-2 py-1 text-right">
                      {fmtProbability(market.skill_weighted_prob)}
                    </td>
                    <td className="numeric px-2 py-1 text-right">
                      {fmtProbabilityPoints(market.consensus_edge)}
                    </td>
                    <td className="numeric px-2 py-1 text-right">
                      {fmtNumber(market.disagreement_index, 3)}
                    </td>
                    <td className="numeric px-2 py-1 text-right">
                      {fmtInteger(market.participating_top_traders)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <div className="border-t border-line px-2 py-1">
          <SourceNote>
            Crowd probability is the notional-weighted top-trader position; the skill-weighted
            probability applies the walk-forward consensus weights. Edge is skill-weighted minus
            market price, in YES probability points. Historical decomposition only — no
            profitability claim.
          </SourceNote>
        </div>
      </Panel>
    </div>
  );
}
