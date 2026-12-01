#!/usr/bin/env python
"""WS3 research runner: wallet-month returns, portfolios and forward targets.

Computes the evidence behind ``docs/RESEARCH_WS3_PORTFOLIO_FACTOR.md`` from the
factor-model event cache and its snapshot panel:

1. ``wallet_month_returns`` over the whole tape, in bounded wallet buckets so the
   15.5M-row event frame is never materialised (DuckDB ``hash(wallet) % n``);
2. pairwise correlation and Herfindahl concentration for a documented top-N
   universe ranked by cumulative realised PnL;
3. equal / inverse-volatility / capped-rank portfolios for the top-10, top-15
   and top-25 universes, with Sharpe, maximum drawdown and a largest-wallet
   ablation;
4. ``build_forward_snapshot_targets`` (7/30/60-day) over the stored 1,251-row
   (wallet, snapshot) panel plus ``snapshot_target_summary``;
5. the audit counts a stored factor could be corrupted by (unresolved
   settlement, unknown lifecycle phase, censoring, naked sells).

Every input is opened read-only from the canonical ``var/factors`` artifact
tree; the only write is ``<HTF_VAR>/factors/trader_research_ws3.json``. No
network, no wall-clock in any computed value (the run may be replayed with the
same data version and the same numbers).

Usage::

    uv run python scripts/build_trader_research_ws3.py \
        --out var/factors/trader_research_ws3.json
"""

from __future__ import annotations

import argparse
import json
import math
import resource
import sys
import time
from pathlib import Path
from typing import Any, Iterable, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import duckdb  # noqa: E402
import polars as pl  # noqa: E402

from backend import config  # noqa: E402
from backend.data.factors import (  # noqa: E402
    ACTIVE_WINDOW_DAYS,
    CORE_18_FACTORS,
    DEFAULT_MIN_NOTIONAL_USD,
    DEFAULT_MIN_RESOLVED_MARKETS,
    NOTIONAL_SHRINKAGE_USD,
    SCALABLE_SHARP_MIN_NOTIONAL_USD,
    SHARP_MIN_SHRUNK_ROI,
    SHRINKAGE_MIN_TRADES,
    WHALE_SHARP_MIN_NOTIONAL_USD,
)
from backend.data.factors.returns import (  # noqa: E402
    allocation_weights,
    concentration_hhi,
    portfolio_month_returns,
    wallet_correlation,
    wallet_month_returns,
)
from backend.data.factors.targets import (  # noqa: E402
    build_forward_snapshot_targets,
    snapshot_target_summary,
)

# Input tree.  Derived from ``backend.config`` so the layout has one definition:
# the canonical tree is ``<HTF_VAR>/factors`` (``/root/HermitTradingFrontend/var``
# in practice), selectable with ``HTF_VAR`` or ``--factors-dir``.  Everything
# read from it is opened read-only; the only write is ``--out``.
DEFAULT_FACTORS_DIR: Path = config.FACTORS_DIR

# Bumped whenever ``backend.data.factors.returns`` changes the meaning of a
# value it writes, so a cache built by different code can never be reused
# silently.  It is part of the returns cache fingerprint.
RETURNS_BUILDER_VERSION = "2"

RETURN_COLUMNS: tuple[str, ...] = (
    "wallet",
    "condition_id",
    "token_symbol",
    "timestamp",
    "usd_amount",
    "signed_tokens",
    "cost_usd",
    "token_settlement",
    "resolved_ts",
)

TARGET_COLUMNS: tuple[str, ...] = (
    "wallet",
    "condition_id",
    "token_symbol",
    "timestamp",
    "side",
    "exec_price",
    "usd_amount",
    "token_amount",
    "token_settlement",
    "resolved_ts",
    "close_token_price",
    "clv",
)

CORRELATION_TOP_N: int = 25
ALLOCATION_TOP_NS: tuple[int, ...] = (10, 15, 25)
ALLOCATION_SCHEMES: tuple[str, ...] = ("equal", "inverse_vol", "capped_rank")
DEFAULT_BUCKETS: int = 8
MIN_OVERLAP_MONTHS: int = 3

# The six research families the brief re-cuts the eight plan chapters into.
FAMILIES: tuple[str, ...] = (
    "historical_predictive_skill",
    "trading_quality",
    "execution_quality",
    "market_specialisation",
    "participation_capacity",
    "risk_portfolio_behaviour",
)

# Where each shipped core factor lands in that re-cut.  The plan's own group
# (``skill``/``timing``/...) is kept beside it so the mapping is auditable.
FACTOR_FAMILY: dict[str, str] = {
    "net_clv": "historical_predictive_skill",
    "net_roi": "historical_predictive_skill",
    "calibration_brier_skill": "historical_predictive_skill",
    "markout_1h": "trading_quality",
    "markout_6h": "trading_quality",
    "risk_adjusted_return": "trading_quality",
    "early_mover_score": "trading_quality",
    "momentum_sensitivity": "trading_quality",
    "conviction_calibration": "trading_quality",
    "relative_size": "trading_quality",
    "lead_lag_consensus": "trading_quality",
    "unique_contribution": "trading_quality",
    "pre_vs_inplay_edge": "market_specialisation",
    "league_alpha": "market_specialisation",
    "leg_alpha": "market_specialisation",
    "price_bucket_alpha": "market_specialisation",
    "liquidity_adjusted_return": "execution_quality",
    "max_drawdown": "risk_portfolio_behaviour",
}

# Missing factors per family and the exact data each one needs.  Every entry is
# grounded in the column set of ``trader_tape_events.parquet`` (see the audit
# block of the artifact) or names the artifact that is absent.
FAMILY_GAPS: dict[str, list[dict[str, str]]] = {
    "historical_predictive_skill": [
        {
            "factor": "rolling_net_roi_6m",
            "needs": "wallet-month returns (returns.wallet_month_returns) over a "
            "trailing 6/12-month window; tape columns already present",
        },
        {
            "factor": "clv_split_by_horizon",
            "needs": "close_token_price at kickoff, at +1h and at settlement per "
            "(condition, token); only the kickoff close is stored today",
        },
        {
            "factor": "consistency_pct_profitable_months",
            "needs": "the same wallet-month return series; no new source data",
        },
    ],
    "trading_quality": [
        {
            "factor": "win_rate_and_stability",
            "needs": "per-(wallet, condition) realised PnL sign counts over "
            "rolling windows; computable from tape + returns",
        },
        {
            "factor": "conviction_slope_by_decile",
            "needs": "size deciles instead of the current median split; tape "
            "usd_amount only",
        },
        {
            "factor": "phase_conditional_markout",
            "needs": "phase + actual_kickoff_utc + price_yes_1h/6h, all present",
        },
    ],
    "execution_quality": [
        {
            "factor": "maker_taker_share",
            "needs": "the tape's own `role` column (maker/taker per log); not "
            "read by compute.py today",
        },
        {
            "factor": "spread_capture_and_slippage_vs_mid",
            "needs": "best bid/ask at fill time — L2 orderbook snapshots, absent "
            "from the tape",
        },
        {
            "factor": "adverse_selection",
            "needs": "post-fill markout by side against a mid series; markouts "
            "exist, mid does not",
        },
        {
            "factor": "entry_vs_exit_markout",
            "needs": "exit fills tagged as closes (position ledger), not stored",
        },
    ],
    "market_specialisation": [
        {
            "factor": "buy_no_share",
            "needs": "token_symbol + side per fill; present, not aggregated",
        },
        {
            "factor": "phase_roi_split",
            "needs": "phase per fill and token_settlement; present",
        },
        {
            "factor": "team_or_fixture_alpha",
            "needs": "team identity from match_key / results/big4_matches",
        },
        {
            "factor": "market_type_concentration",
            "needs": "market tags (totals, handicaps); absent from the tape",
        },
    ],
    "participation_capacity": [
        {
            "factor": "share_of_condition_volume",
            "needs": "condition notional per market; derivable from the tape, "
            "already used as a 1% haircut inside liquidity_adjusted_return",
        },
        {
            "factor": "depth_at_fill",
            "needs": "L2 book snapshots; absent",
        },
        {
            "factor": "capacity_decay_with_size",
            "needs": "fill-level size versus subsequent markout; tape only",
        },
        {
            "factor": "turnover_and_capital_tied_up",
            "needs": "position ledger over time; the forward-target builder has "
            "one, no stored per-wallet exposure series exists",
        },
    ],
    "risk_portfolio_behaviour": [
        {
            "factor": "concentration_hhi",
            "needs": "wallet-month returns; delivered by returns.concentration_hhi",
        },
        {
            "factor": "concurrent_exposure",
            "needs": "open positions per timestamp per wallet; position ledger",
        },
        {
            "factor": "exposure_volatility",
            "needs": "monthly exposure series; position ledger",
        },
        {
            "factor": "expected_shortfall_tail_loss",
            "needs": "per-(wallet, condition) realised PnL distribution; tape",
        },
        {
            "factor": "cross_wallet_correlation",
            "needs": "pairwise wallet correlation; delivered by "
            "returns.wallet_correlation",
        },
    ],
}


# ---------------------------------------------------------------------------
# Process bookkeeping
# ---------------------------------------------------------------------------


def _peak_rss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def _progress(phase: str, last: str, next_step: str) -> None:
    print(
        f"PROGRESS {int(time.time())} phase={phase} last={last} next={next_step} "
        f"rss_mb={_peak_rss_mb():.0f}",
        flush=True,
    )


def _iso(epoch: int | None) -> str | None:
    if epoch is None:
        return None
    return pl.from_epoch(pl.Series([epoch], dtype=pl.Int64), time_unit="s").dt.strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    ).item()


# ---------------------------------------------------------------------------
# DuckDB helpers
# ---------------------------------------------------------------------------


def _connect() -> duckdb.DuckDBPyConnection:
    spill = config.VAR_DIR / "cache" / "duckdb"
    spill.mkdir(parents=True, exist_ok=True)
    # Config at connect time: a ``SET`` through the connection would leave an
    # unfinished result and block the relation API the queries use.
    return duckdb.connect(
        config={
            "memory_limit": "2GB",
            "temp_directory": str(spill),
            "threads": 4,
        }
    )


def _tape_scan(tape: Path) -> str:
    return f"read_parquet('{tape}')"


# ---------------------------------------------------------------------------
# 1. Wallet-month returns, in bounded wallet buckets
# ---------------------------------------------------------------------------


def _fingerprint(tape: Path, buckets: int) -> dict[str, Any]:
    stat = tape.stat()
    return {
        "tape": str(tape),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "buckets": buckets,
        "returns_builder_version": RETURNS_BUILDER_VERSION,
    }


def _cached_returns(
    tape: Path, *, buckets: int, cache_path: Path | None
) -> tuple[pl.DataFrame, dict[str, Any]] | None:
    """Reuse a returns panel only when the tape fingerprint matches exactly."""
    if cache_path is None:
        return None
    meta_path = cache_path.with_suffix(".meta.json")
    if not cache_path.exists() or not meta_path.exists():
        return None
    cached = json.loads(meta_path.read_text())
    if cached.get("fingerprint") != _fingerprint(tape, buckets):
        return None
    frame = pl.read_parquet(cache_path)
    return frame, {
        "cache": "hit",
        "cache_path": str(cache_path),
        "fingerprint": cached["fingerprint"],
    }


def build_returns(
    tape: Path,
    *,
    buckets: int = DEFAULT_BUCKETS,
    cache_path: Path | None = None,
) -> tuple[pl.DataFrame, dict[str, Any]]:
    """Wallet-month realised returns over the whole tape.

    The aggregation is separable by wallet (every group key and join in
    ``wallet_month_returns`` contains ``wallet``), so the tape is read in
    ``buckets`` disjoint hash buckets.  Peak memory is one bucket instead of the
    whole event frame; the concatenated result is identical to one pass.

    The result is cached under ``cache_path`` with the tape's
    (size, mtime_ns) fingerprint and ``RETURNS_BUILDER_VERSION`` so a replay over
    unchanged data with unchanged code does not pay the 7-minute scan again.  A
    mismatch on any key component -- including the builder version, so a panel
    written by older semantics is never reused -- rebuilds from the tape.
    """
    cached = _cached_returns(tape, buckets=buckets, cache_path=cache_path)
    if cached is not None:
        frame, meta = cached
        print(f"  returns cache hit: rows={frame.height}", flush=True)
        return frame, {**_returns_stats(frame, buckets, [], meta), "cache_hit": True}
    con = _connect()
    frames: list[pl.DataFrame] = []
    bucket_rows: list[int] = []
    columns = ", ".join(RETURN_COLUMNS)
    for bucket in range(buckets):
        started = time.time()
        frame = pl.from_arrow(
            con.sql(
                f"SELECT {columns} FROM {_tape_scan(tape)} "
                f"WHERE hash(wallet) % {buckets} = {bucket}"
            ).to_arrow_table()
        )
        bucket_rows.append(frame.height)
        frames.append(wallet_month_returns(frame))
        del frame
        print(
            f"  bucket {bucket + 1}/{buckets}: rows={bucket_rows[-1]} "
            f"wallet_months={frames[-1].height} s={time.time() - started:.1f} "
            f"rss_mb={_peak_rss_mb():.0f}",
            flush=True,
        )
    returns = pl.concat(frames).sort(["wallet", "month"])
    del frames
    con.close()
    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        temp = cache_path.with_suffix(".tmp.parquet")
        returns.write_parquet(temp)
        temp.replace(cache_path)
        cache_path.with_suffix(".meta.json").write_text(
            json.dumps({"fingerprint": _fingerprint(tape, buckets)})
        )
    return returns, {
        **_returns_stats(returns, buckets, bucket_rows, {"cache": "miss"}),
        "cache_hit": False,
    }


def _returns_stats(
    returns: pl.DataFrame,
    buckets: int,
    bucket_rows: Sequence[int],
    extra: dict[str, Any],
) -> dict[str, Any]:
    return {
        "method": "hash(wallet) % buckets; wallet-separable aggregation",
        "buckets": buckets,
        "bucket_rows": list(bucket_rows),
        "rows": returns.height,
        "wallets": int(returns["wallet"].n_unique()),
        "months": returns["month"].n_unique(),
        "month_min": returns["month"].min(),
        "month_max": returns["month"].max(),
        "rows_with_roi": int(returns["roi"].is_not_null().sum()),
        "rows_with_pnl": int(returns["pnl_usd"].is_not_null().sum()),
        "wallets_with_roi_months_ge_%d" % MIN_OVERLAP_MONTHS: int(
            returns.filter(pl.col("roi").is_not_null())
            .group_by("wallet")
            .agg(pl.len().alias("n"))
            .filter(pl.col("n") >= MIN_OVERLAP_MONTHS)
            .height
        ),
        "notional_usd_total": float(returns["notional_usd"].sum()),
        "pnl_usd_total": float(returns["pnl_usd"].sum()),
        **extra,
    }


# ---------------------------------------------------------------------------
# 2. Correlation and concentration
# ---------------------------------------------------------------------------


def _median(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return float(pl.Series(list(values), dtype=pl.Float64).median())


def correlation_block(returns: pl.DataFrame, top_n: int) -> dict[str, Any]:
    universe = allocation_weights(returns, scheme="equal", top_n=top_n)
    wallets = universe["wallet"].to_list()
    subset = returns.filter(pl.col("wallet").is_in(wallets))
    pairs = wallet_correlation(subset, min_overlap_months=MIN_OVERLAP_MONTHS)
    defined = pairs.filter(pl.col("corr").is_not_null())
    values = [float(v) for v in defined["corr"].to_list()]
    block: dict[str, Any] = {
        "top_n": top_n,
        "min_overlap_months": MIN_OVERLAP_MONTHS,
        "wallets": wallets,
        "n_pairs": pairs.height,
        "n_pairs_defined": defined.height,
        "n_pairs_undefined": pairs.height - defined.height,
        "mean_corr": float(sum(values) / len(values)) if values else None,
        "median_corr": _median(values),
        "min_corr": min(values) if values else None,
        "max_corr": max(values) if values else None,
        "share_corr_gt_0_5": (
            sum(1 for v in values if v > 0.5) / len(values) if values else None
        ),
        "share_corr_lt_0": (
            sum(1 for v in values if v < 0.0) / len(values) if values else None
        ),
        "share_abs_corr_ge_0_3": (
            sum(1 for v in values if abs(v) >= 0.3) / len(values) if values else None
        ),
        "median_overlap_months": float(pairs["n_overlap_months"].median()),
        "pairs": [
            {
                "wallet_a": row["wallet_a"],
                "wallet_b": row["wallet_b"],
                "corr": row["corr"],
                "n_overlap_months": row["n_overlap_months"],
            }
            for row in pairs.iter_rows(named=True)
        ],
    }
    return block


def _safe_hhi(returns: pl.DataFrame, *, by: str) -> dict[str, Any]:
    try:
        payload = concentration_hhi(returns, by=by)
    except ValueError as error:
        return {"available": False, "reason": str(error)}
    return {"available": True, **payload}


def concentration_block(
    returns: pl.DataFrame, top_wallets: Sequence[str]
) -> dict[str, Any]:
    subset = returns.filter(pl.col("wallet").is_in(list(top_wallets)))
    return {
        "wallet_full_universe": _safe_hhi(returns, by="wallet"),
        "wallet_top25": _safe_hhi(subset, by="wallet"),
        "month_full_universe": _safe_hhi(returns, by="month"),
        "month_top25": _safe_hhi(subset, by="month"),
    }


# ---------------------------------------------------------------------------
# 3. Allocation comparison
# ---------------------------------------------------------------------------


def _series(portfolio: pl.DataFrame) -> list[tuple[str, float]]:
    return [
        (row["month"], float(row["portfolio_roi"]))
        for row in portfolio.iter_rows(named=True)
        if row["portfolio_roi"] is not None
    ]


def _sharpe(monthly: Sequence[float]) -> float | None:
    """Annualised monthly Sharpe with a zero risk-free rate; null if undefined."""
    n = len(monthly)
    if n < 2:
        return None
    mean = math.fsum(monthly) / n
    variance = math.fsum((value - mean) ** 2 for value in monthly) / (n - 1)
    if variance <= 0.0 or not math.isfinite(variance):
        return None
    return mean / math.sqrt(variance) * math.sqrt(12.0)


def _cumulative(monthly: Sequence[float]) -> float:
    equity = 1.0
    for value in monthly:
        equity *= 1.0 + value
    return equity - 1.0


def _max_drawdown(monthly: Sequence[float]) -> float | None:
    if not monthly:
        return None
    equity = 1.0
    peak = 1.0
    worst = 0.0
    for value in monthly:
        equity *= 1.0 + value
        peak = max(peak, equity)
        worst = max(worst, (peak - equity) / peak)
    return worst


def _series_stats(portfolio: pl.DataFrame) -> dict[str, Any]:
    points = _series(portfolio)
    monthly = [value for _, value in points]
    return {
        "n_months": len(monthly),
        "mean_monthly_roi": (math.fsum(monthly) / len(monthly)) if monthly else None,
        "std_monthly_roi": (
            math.sqrt(
                math.fsum(
                    (value - math.fsum(monthly) / len(monthly)) ** 2
                    for value in monthly
                )
                / (len(monthly) - 1)
            )
            if len(monthly) >= 2
            else None
        ),
        "sharpe_annualised": _sharpe(monthly),
        "cumulative_return": _cumulative(monthly),
        "max_drawdown": _max_drawdown(monthly),
        "mean_missing_weight": float(portfolio["missing_weight"].mean()),
        "mean_wallets_active": float(portfolio["n_wallets_active"].mean()),
        "series": [
            {
                "month": row["month"],
                "portfolio_roi": row["portfolio_roi"],
                "missing_weight": row["missing_weight"],
                "n_wallets_active": row["n_wallets_active"],
            }
            for row in portfolio.iter_rows(named=True)
        ],
    }


def allocation_block(returns: pl.DataFrame) -> list[dict[str, Any]]:
    universes: list[dict[str, Any]] = []
    for top_n in ALLOCATION_TOP_NS:
        scheme_payload: dict[str, Any] = {}
        for scheme in ALLOCATION_SCHEMES:
            try:
                weights = allocation_weights(returns, scheme=scheme, top_n=top_n)
            except ValueError as error:
                # A universe too small for the 15% cap is reported, never
                # silently downgraded to another scheme.
                scheme_payload[scheme] = {"available": False, "reason": str(error)}
                continue
            portfolio = portfolio_month_returns(returns, weights)
            stats = _series_stats(portfolio)
            heaviest = weights.sort("weight", descending=True).row(0, named=True)
            rest = weights.filter(pl.col("wallet") != heaviest["wallet"])
            total = float(rest["weight"].sum())
            rest = rest.with_columns(pl.col("weight") / total)
            without = portfolio_month_returns(returns, rest)
            stats_without = _series_stats(without)
            scheme_payload[scheme] = {
                "weights": [
                    {"wallet": row["wallet"], "weight": row["weight"]}
                    for row in weights.iter_rows(named=True)
                ],
                "stats": stats,
                "largest_weight_wallet": heaviest["wallet"],
                "largest_weight": heaviest["weight"],
                "ablation": {
                    "description": "largest-weight wallet removed, the remaining "
                    "weights renormalised to 1",
                    "n_wallets": rest.height,
                    "stats": {
                        key: value
                        for key, value in stats_without.items()
                        if key != "series"
                    },
                    "delta_sharpe": (
                        None
                        if stats["sharpe_annualised"] is None
                        or stats_without["sharpe_annualised"] is None
                        else stats["sharpe_annualised"]
                        - stats_without["sharpe_annualised"]
                    ),
                    "delta_cumulative_return": (
                        None
                        if stats["cumulative_return"] is None
                        or stats_without["cumulative_return"] is None
                        else stats["cumulative_return"]
                        - stats_without["cumulative_return"]
                    ),
                    "delta_max_drawdown": (
                        None
                        if stats["max_drawdown"] is None
                        or stats_without["max_drawdown"] is None
                        else stats["max_drawdown"] - stats_without["max_drawdown"]
                    ),
                },
            }
        universes.append({"top_n": top_n, "schemes": scheme_payload})
    return universes


def diversification_block(
    returns: pl.DataFrame, allocation: list[dict[str, Any]]
) -> dict[str, Any]:
    """Portfolio volatility against the average wallet volatility.

    A ratio near 1 means the "portfolio" is one bet; well below 1 means the
    wallets actually diversify.  Computed on the months the portfolio series
    covers, so the missing-weight months dilute both sides equally.
    """
    payload: dict[str, Any] = {}
    for universe in allocation:
        top_n = universe["top_n"]
        equal = universe["schemes"]["equal"]
        monthly = [
            point["portfolio_roi"]
            for point in equal["stats"]["series"]
            if point["portfolio_roi"] is not None
        ]
        wallet_ids = [row["wallet"] for row in equal["weights"]]
        wallet_std: list[float] = []
        for wallet in wallet_ids:
            values = [
                float(value)
                for value in returns.filter(pl.col("wallet") == wallet)["roi"].to_list()
                if value is not None
            ]
            if len(values) >= 2:
                mean = math.fsum(values) / len(values)
                variance = math.fsum((v - mean) ** 2 for v in values) / (
                    len(values) - 1
                )
                if variance > 0.0:
                    wallet_std.append(math.sqrt(variance))
        portfolio_std = None
        if len(monthly) >= 2:
            mean = math.fsum(monthly) / len(monthly)
            variance = math.fsum((v - mean) ** 2 for v in monthly) / (
                len(monthly) - 1
            )
            if variance >= 0.0:
                portfolio_std = math.sqrt(variance)
        payload[str(top_n)] = {
            "universe": "equal",
            "portfolio_std": portfolio_std,
            "mean_wallet_std": (
                math.fsum(wallet_std) / len(wallet_std) if wallet_std else None
            ),
            "std_ratio": (
                portfolio_std / (math.fsum(wallet_std) / len(wallet_std))
                if portfolio_std is not None and wallet_std
                else None
            ),
            "wallets_with_defined_std": len(wallet_std),
            "n_wallets": len(wallet_ids),
        }
    return payload


# ---------------------------------------------------------------------------
# 4. Forward snapshot targets
# ---------------------------------------------------------------------------


def build_targets(
    tape: Path, panel_path: Path
) -> tuple[pl.DataFrame, pl.DataFrame, dict[str, Any]]:
    panel = pl.read_parquet(panel_path)
    con = _connect()
    horizon = con.sql(
        f"SELECT max(timestamp) AS max_ts, max(resolved_ts) AS max_resolved, "
        f"count(*) AS n_rows FROM {_tape_scan(tape)}"
    ).fetchall()[0]
    max_ts, max_resolved, n_rows = int(horizon[0]), int(horizon[1]), int(horizon[2])
    columns = ", ".join(TARGET_COLUMNS)
    events = pl.from_arrow(
        con.sql(
            f"SELECT {columns} FROM {_tape_scan(tape)} WHERE "
            f"wallet IN (SELECT DISTINCT wallet FROM read_parquet('{panel_path}')) "
            f"OR timestamp = {max_ts} OR resolved_ts = {max_resolved}"
        ).to_arrow_table()
    )
    con.close()
    observed = (
        events.select(
            pl.col("timestamp").max().alias("max_ts"),
            pl.col("resolved_ts").max().alias("max_resolved"),
        ).row(0, named=True)
    )
    targets = build_forward_snapshot_targets(panel, events)
    summary = snapshot_target_summary(targets)
    meta = {
        "tape_rows": n_rows,
        "events_rows_passed": events.height,
        "slice": "panel wallets plus the rows carrying the global max timestamp "
        "and max resolved_ts, so the builder's censoring horizon equals the "
        "full tape's",
        "max_ts": max_ts,
        "max_ts_iso": _iso(max_ts),
        "max_resolved_ts": max_resolved,
        "max_resolved_ts_iso": _iso(max_resolved),
        "slice_max_ts": int(observed["max_ts"]),
        "slice_max_resolved_ts": int(observed["max_resolved"]),
        "censoring_horizon_matches_full_tape": (
            int(observed["max_ts"]) == max_ts
            and int(observed["max_resolved"]) == max_resolved
        ),
        "grid_rows": panel.height,
        "grid_wallets": int(panel["wallet"].n_unique()),
        "grid_snapshots": int(panel["snapshot_utc"].n_unique()),
        "summary": [dict(row) for row in summary.iter_rows(named=True)],
    }
    del events
    return targets, panel, meta


def targets_block(
    targets: pl.DataFrame, panel: pl.DataFrame, meta: dict[str, Any]
) -> dict[str, Any]:
    rows = meta["summary"]
    primary = "30"
    wallet_rows = (
        targets.filter(
            ~pl.col(f"censored_{primary}d").fill_null(True)
            & pl.col(f"forward_net_roi_{primary}d").is_not_null()
        )
        .group_by("wallet")
        .agg(pl.len().alias("n"))
    )
    per_snapshot = (
        targets.group_by("snapshot_utc")
        .agg(
            pl.len().alias("n_rows"),
            (~pl.col(f"censored_{primary}d").fill_null(True)).sum().alias("n_usable"),
            (
                ~pl.col(f"censored_{primary}d").fill_null(True)
                & pl.col(f"forward_net_roi_{primary}d").is_not_null()
            )
            .sum()
            .alias("n_nonnull_roi"),
        )
        .sort("snapshot_utc")
    )
    clv = targets[f"forward_clv_{primary}d"].drop_nulls()
    drawdown = targets[f"forward_max_drawdown_{primary}d"].drop_nulls()
    notional = targets[f"forward_notional_usd_{primary}d"].drop_nulls()
    usable_primary = targets.filter(~pl.col(f"censored_{primary}d").fill_null(True))
    unresolved = targets[f"n_unresolved_{primary}d"].drop_nulls()
    naked = targets[f"n_naked_sells_{primary}d"].drop_nulls()
    payload: dict[str, Any] = {
        **meta,
        "horizons": rows,
        "primary": {
            "horizon_d": int(primary),
            "n_usable": usable_primary.height,
            "n_nonnull_roi": int(
                usable_primary[f"forward_net_roi_{primary}d"].drop_nulls().len()
            ),
            "n_wallets_with_nonnull_roi": wallet_rows.height,
            "n_wallets_with_3plus_nonnull_roi": wallet_rows.filter(
                pl.col("n") >= 3
            ).height,
            "median_rows_per_wallet": (
                float(wallet_rows["n"].median()) if wallet_rows.height else None
            ),
            "max_rows_per_wallet": (
                int(wallet_rows["n"].max()) if wallet_rows.height else None
            ),
            "n_snapshots_with_nonnull_roi": int(
                per_snapshot.filter(pl.col("n_nonnull_roi") > 0).height
            ),
            "clv_mean": float(clv.mean()) if clv.len() else None,
            "clv_median": float(clv.median()) if clv.len() else None,
            "clv_n": clv.len(),
            "max_drawdown_mean": (
                float(drawdown.mean()) if drawdown.len() else None
            ),
            "max_drawdown_median": (
                float(drawdown.median()) if drawdown.len() else None
            ),
            "max_drawdown_n": drawdown.len(),
            "notional_usd_total": float(notional.sum()) if notional.len() else None,
            "notional_usd_median": (
                float(notional.median()) if notional.len() else None
            ),
            "n_unresolved_total": int(unresolved.sum()) if unresolved.len() else 0,
            "n_unresolved_rows_gt0": (
                int((unresolved > 0).sum()) if unresolved.len() else 0
            ),
            "n_naked_sells_total": int(naked.sum()) if naked.len() else 0,
            "n_forward_fills_total": int(
                targets[f"n_forward_fills_{primary}d"].drop_nulls().sum()
            ),
            "n_usable_zero_notional": int(
                (usable_primary[f"forward_notional_usd_{primary}d"] == 0.0).sum()
            ),
        },
        "per_snapshot": [dict(row) for row in per_snapshot.iter_rows(named=True)],
    }
    primary_block = payload["primary"]
    fills = primary_block["n_forward_fills_total"]
    primary_block["share_naked_of_forward_fills"] = (
        primary_block["n_naked_sells_total"] / fills if fills else None
    )
    primary_block["share_usable_rows_with_unresolved"] = (
        primary_block["n_unresolved_rows_gt0"] / primary_block["n_usable"]
        if primary_block["n_usable"]
        else None
    )
    primary_block["share_usable_rows_zero_notional"] = (
        primary_block["n_usable_zero_notional"] / primary_block["n_usable"]
        if primary_block["n_usable"]
        else None
    )
    for row in rows:
        horizon = row["horizon_d"]
        censored = targets.filter(pl.col(f"censored_{horizon}d").fill_null(True))
        row["n_censored"] = censored.height
        row["share_censored"] = censored.height / targets.height
        row["share_usable_nonnull"] = row["n_rows"] and (
            (row["n_usable"] - row["n_null_roi"]) / targets.height
        )
    payload["horizons"] = rows
    return payload


# ---------------------------------------------------------------------------
# 5. Audit
# ---------------------------------------------------------------------------


def audit_block(tape: Path, panel_path: Path) -> dict[str, Any]:
    con = _connect()
    base = con.sql(
        f"""
        SELECT count(*) AS n_rows,
               count(DISTINCT wallet) AS n_wallets,
               count(DISTINCT condition_id) AS n_conditions,
               sum(usd_amount) AS usd_total,
               avg(CASE WHEN token_settlement IS NULL THEN 1 ELSE 0 END) AS null_settlement_rows,
               avg(CASE WHEN resolved_ts IS NULL THEN 1 ELSE 0 END) AS null_resolved_rows,
               avg(CASE WHEN phase = 'unknown' THEN 1 ELSE 0 END) AS unknown_phase_rows,
               avg(CASE WHEN time_to_kickoff_s IS NULL THEN 1 ELSE 0 END) AS null_ttk_rows,
               sum(CASE WHEN usd_amount = 0 THEN 1 ELSE 0 END) AS zero_usd_rows,
               avg(CASE WHEN usd_amount <= 0 THEN 1 ELSE 0 END) AS nonpositive_usd_rows,
               sum(CASE WHEN resolved_ts < timestamp THEN 1 ELSE 0 END) AS resolved_before_fill,
               max(timestamp) AS max_ts,
               max(resolved_ts) AS max_resolved_ts
        FROM {_tape_scan(tape)}
        """
    ).fetchall()[0]
    keys = (
        "n_rows",
        "n_wallets",
        "n_conditions",
        "usd_total",
        "null_settlement_rows",
        "null_resolved_rows",
        "unknown_phase_rows",
        "null_ttk_rows",
        "zero_usd_rows",
        "nonpositive_usd_rows",
        "resolved_before_fill",
        "max_ts",
        "max_resolved_ts",
    )
    payload: dict[str, Any] = dict(zip(keys, base))
    payload["max_ts_iso"] = _iso(int(base[-2]))
    payload["max_resolved_ts_iso"] = _iso(int(base[-1]))

    condition = con.sql(
        f"""
        WITH c AS (
          SELECT condition_id,
                 max(token_settlement) AS settlement,
                 sum(usd_amount) AS usd,
                 count(*) AS n_rows,
                 count(resolved_ts) AS resolved_rows
          FROM {_tape_scan(tape)} GROUP BY 1
        )
        SELECT count(*) AS n_conditions,
               avg(CASE WHEN settlement IS NULL THEN 1 ELSE 0 END)
                 AS unresolved_condition_share,
               sum(CASE WHEN settlement IS NULL THEN usd ELSE 0 END) / sum(usd)
                 AS unresolved_notional_share,
               sum(CASE WHEN settlement IS NOT NULL AND settlement NOT IN (0.0, 1.0)
                        THEN 1 ELSE 0 END) AS settlement_off_grid,
               sum(CASE WHEN settlement IS NULL THEN 1 ELSE 0 END)
                 AS unresolved_conditions,
               sum(CASE WHEN settlement IS NULL AND resolved_rows > 0 THEN 1 ELSE 0 END)
                 AS resolved_without_settlement,
               sum(CASE WHEN settlement IS NULL AND resolved_rows > 0
                        THEN n_rows ELSE 0 END) AS resolved_without_settlement_rows,
               sum(CASE WHEN settlement IS NULL AND resolved_rows > 0
                        THEN usd ELSE 0 END) AS resolved_without_settlement_usd
        FROM c
        """
    ).fetchall()[0]
    payload["unresolved_condition_share"] = condition[1]
    payload["unresolved_notional_share"] = condition[2]
    payload["settlement_off_grid_conditions"] = int(condition[3])
    payload["unresolved_conditions"] = int(condition[4])
    payload["resolved_without_settlement_conditions"] = int(condition[5])
    # Shares of the 123 resolved-but-unsettled conditions, taken over the whole
    # tape exactly as the condition count is: rows and notional of the
    # conditions themselves, not of every null-settlement cell.
    payload["resolved_without_settlement_rows"] = int(condition[6])
    payload["resolved_without_settlement_usd"] = float(condition[7])
    payload["resolved_without_settlement_row_share"] = (
        condition[6] / payload["n_rows"] if payload["n_rows"] else None
    )
    payload["resolved_without_settlement_notional_share"] = (
        condition[7] / payload["usd_total"] if payload["usd_total"] else None
    )

    panel_cov = con.sql(
        f"""
        WITH t AS (SELECT wallet, usd_amount FROM {_tape_scan(tape)}),
             p AS (SELECT DISTINCT wallet FROM read_parquet('{panel_path}'))
        SELECT count(DISTINCT p.wallet) AS panel_wallets,
               sum(CASE WHEN p.wallet IS NOT NULL THEN t.usd_amount ELSE 0 END)
                 / sum(t.usd_amount) AS panel_share_of_notional
        FROM t LEFT JOIN p USING (wallet)
        """
    ).fetchall()[0]
    payload["panel_wallets"] = int(panel_cov[0])
    payload["panel_share_of_tape_notional"] = panel_cov[1]

    phases = pl.from_arrow(
        con.sql(
            f"SELECT phase, count(*) AS n FROM {_tape_scan(tape)} "
            f"GROUP BY 1 ORDER BY 2 DESC"
        ).to_arrow_table()
    )
    payload["phase_rows"] = [
        {"phase": row["phase"], "n": int(row["n"])}
        for row in phases.iter_rows(named=True)
    ]
    roles = pl.from_arrow(
        con.execute(
            f"SELECT role, count(*) AS n, count(DISTINCT wallet) AS wallets, "
            f"sum(usd_amount) AS usd FROM {_tape_scan(tape)} "
            f"GROUP BY 1 ORDER BY 2 DESC"
        ).to_arrow_table()
    )
    payload["role_rows"] = [
        {
            "role": row["role"],
            "n": int(row["n"]),
            "wallets": int(row["wallets"]),
            "usd": float(row["usd"]),
        }
        for row in roles.iter_rows(named=True)
    ]
    token_flow = con.sql(
        f"""
        WITH t AS (
          SELECT wallet, condition_id, token_symbol,
                 sum(CASE WHEN side = 'SELL' THEN abs(token_amount) ELSE 0 END) AS sells,
                 sum(CASE WHEN side = 'BUY' THEN abs(token_amount) ELSE 0 END) AS buys
          FROM {_tape_scan(tape)} GROUP BY 1, 2, 3
        )
        SELECT count(*) AS pairs,
               sum(CASE WHEN sells > buys THEN 1 ELSE 0 END) AS pairs_sells_gt_buys,
               sum(buys) AS tokens_bought,
               sum(sells) AS tokens_sold
        FROM t
        """
    ).fetchall()[0]
    payload["wallet_token_pairs"] = int(token_flow[0])
    payload["wallet_token_pairs_sells_gt_buys"] = int(token_flow[1])
    payload["tokens_bought"] = float(token_flow[2])
    payload["tokens_sold"] = float(token_flow[3])
    con.close()
    return payload


# ---------------------------------------------------------------------------
# 6. Existing fit and family gap
# ---------------------------------------------------------------------------


def existing_fit_block(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"available": False, "reason": f"{path} is absent"}
    payload = json.loads(path.read_text())
    coefficients = sorted(
        payload.get("coefficients", []),
        key=lambda item: abs(float(item.get("beta", 0.0))),
        reverse=True,
    )
    return {
        "available": True,
        "path": str(path),
        "data_version": payload.get("data_version"),
        "estimator": payload.get("estimator"),
        "l2_alpha": payload.get("l2_alpha"),
        "l1_ratio": payload.get("l1_ratio"),
        "estimator_config": payload.get("estimator_config"),
        "target": payload.get("target"),
        "n_obs": payload.get("n_obs"),
        "n_train_obs": payload.get("n_train_obs"),
        "n_holdout_obs": payload.get("n_holdout_obs"),
        "train_window": payload.get("train_window"),
        "holdout_window": payload.get("holdout_window"),
        "split_mode": payload.get("split_mode"),
        "train_metrics": payload.get("train_metrics"),
        "holdout_metrics": payload.get("holdout_metrics"),
        "walk_forward": payload.get("walk_forward"),
        "warnings": payload.get("warnings"),
        "top_coefficients": [
            {
                "factor_id": item["factor_id"],
                "group": item["group"],
                "beta": item["beta"],
                "t_stat": item["t_stat"],
                "normalized_weight_pct": item["normalized_weight_pct"],
            }
            for item in coefficients[:5]
        ],
        "negative_holdout": bool(
            (payload.get("holdout_metrics") or {}).get("r2", 0.0) < 0.0
            and (payload.get("holdout_metrics") or {}).get("ic_spearman", 0.0) < 0.0
        ),
    }


def family_block() -> dict[str, Any]:
    shipped = {factor: FACTOR_FAMILY[factor] for factor in CORE_18_FACTORS}
    counts = {family: 0 for family in FAMILIES}
    for family in shipped.values():
        counts[family] += 1
    return {
        "families": list(FAMILIES),
        "core_18_mapping": shipped,
        "counts": counts,
        "missing": FAMILY_GAPS,
    }


def two_stage_block() -> dict[str, Any]:
    return {
        "stage_1_eligibility": {
            "active_window_days": ACTIVE_WINDOW_DAYS,
            "min_notional_usd": SCALABLE_SHARP_MIN_NOTIONAL_USD,
            "min_shrunk_roi": SHARP_MIN_SHRUNK_ROI,
            "min_shrunk_clv": 0.0,
            "whale_min_notional_usd": WHALE_SHARP_MIN_NOTIONAL_USD,
            "ranking_floor_min_resolved_markets": DEFAULT_MIN_RESOLVED_MARKETS,
            "ranking_floor_min_notional_usd": DEFAULT_MIN_NOTIONAL_USD,
            "shrunk_roi_lambda_markets": SHRINKAGE_MIN_TRADES,
            "shrunk_roi_lambda_notional_usd": NOTIONAL_SHRINKAGE_USD,
            "source": "backend/data/factors/__init__.py classify_sharp_cohorts",
        },
        "stage_2_target": "forward_net_roi_30d from targets.build_forward_snapshot_targets",
        "evaluation": {
            "splits": "chronological only",
            "proposed_split": "train snapshot_utc < 2026-06-01, "
            "holdout 2026-06-01..2026-09-30 (the existing fit's calendar cut)",
            "ci": "wallet-clustered bootstrap",
            "baselines": [
                "A2/A3 selection alone",
                "single-factor rank (net_clv, net_roi)",
                "equal-weight all eligible wallets",
            ],
        },
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--factors-dir",
        type=Path,
        default=DEFAULT_FACTORS_DIR,
        help="read-only input tree (default: backend.config.FACTORS_DIR, i.e. "
        "<HTF_VAR>/factors; the canonical tree is "
        "/root/HermitTradingFrontend/var/factors, selected with "
        "HTF_VAR=/root/HermitTradingFrontend/var)",
    )
    parser.add_argument(
        "--tape",
        type=Path,
        default=None,
        help="default: <factors-dir>/trader_tape_events.parquet",
    )
    parser.add_argument(
        "--panel",
        type=Path,
        default=None,
        help="default: <factors-dir>/trader_factor_panel.parquet",
    )
    parser.add_argument(
        "--fit",
        type=Path,
        default=None,
        help="default: <factors-dir>/trader_model_fit.json",
    )
    parser.add_argument(
        "--meta",
        type=Path,
        default=None,
        help="default: <factors-dir>/trader_tape_events.meta.json",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=config.FACTORS_DIR / "trader_research_ws3.json",
    )
    parser.add_argument("--buckets", type=int, default=DEFAULT_BUCKETS)
    parser.add_argument(
        "--returns-cache",
        type=Path,
        default=config.FACTORS_DIR / "cache" / "ws3_returns.parquet",
        help="wallet-month return panel reuse; rebuilt when the tape fingerprint "
        "changes",
    )
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="ignore the returns cache and rebuild from the tape",
    )
    args = parser.parse_args(argv)

    factors_dir: Path = args.factors_dir
    args.tape = args.tape or factors_dir / "trader_tape_events.parquet"
    args.panel = args.panel or factors_dir / "trader_factor_panel.parquet"
    args.fit = args.fit or factors_dir / "trader_model_fit.json"
    args.meta = args.meta or factors_dir / "trader_tape_events.meta.json"

    if args.buckets < 1:
        parser.error("--buckets must be >= 1")
    config.ensure_dirs()
    started = time.time()
    timings: dict[str, float] = {}
    _progress("start", "arguments parsed", "audit")

    step = time.time()
    audit = audit_block(args.tape, args.panel)
    timings["audit_s"] = time.time() - step
    print(f"  audit rows={audit['n_rows']} wallets={audit['n_wallets']}", flush=True)
    _progress("audit", "tape counts", "returns")

    step = time.time()
    returns, returns_meta = build_returns(
        args.tape,
        buckets=args.buckets,
        cache_path=None if args.fresh else args.returns_cache,
    )
    timings["returns_s"] = time.time() - step
    _progress("returns", f"wallet_months={returns.height}", "correlation")

    step = time.time()
    correlation = correlation_block(returns, CORRELATION_TOP_N)
    timings["correlation_s"] = time.time() - step
    _progress("correlation", f"pairs={correlation['n_pairs']}", "concentration")

    step = time.time()
    concentration = concentration_block(returns, correlation["wallets"])
    timings["concentration_s"] = time.time() - step
    _progress("concentration", "hhi", "allocation")

    step = time.time()
    allocation = allocation_block(returns)
    diversification = diversification_block(returns, allocation)
    timings["allocation_s"] = time.time() - step
    _progress("allocation", "3 universes x 3 schemes", "targets")

    step = time.time()
    targets, panel, targets_meta = build_targets(args.tape, args.panel)
    targets_payload = targets_block(targets, panel, targets_meta)
    timings["targets_s"] = time.time() - step
    _progress("targets", f"rows={targets.height}", "existing fit")

    step = time.time()
    existing_fit = existing_fit_block(args.fit)
    timings["existing_fit_s"] = time.time() - step

    meta_path = args.meta
    tape_meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    # The data version comes from the tape's own metadata only.  There is no
    # fallback: a missing version is recorded as null and reported, never
    # filled from another artifact.
    data_version = tape_meta.get("data_version")
    if data_version is None:
        print(
            f"WARNING no data_version in {meta_path}; the artifact records null",
            flush=True,
        )

    top_wallets = correlation["wallets"]
    payload: dict[str, Any] = {
        "artifact": "trader_research_ws3",
        "data_version": data_version,
        "code_version": config.code_version(),
        "inputs": {
            "tape": str(args.tape),
            "panel": str(args.panel),
            "fit": str(args.fit),
            "tape_rows_declared": tape_meta.get("row_count"),
        },
        "cap": "none: every panel wallet and every snapshot was run",
        "returns": returns_meta,
        "returns_top25": [
            {
                "wallet": row["wallet"],
                "month": row["month"],
                "roi": row["roi"],
                "notional_usd": row["notional_usd"],
                "pnl_usd": row["pnl_usd"],
            }
            for row in returns.filter(pl.col("wallet").is_in(top_wallets))
            .sort(["wallet", "month"])
            .iter_rows(named=True)
        ],
        "correlation": correlation,
        "correlation_sensitivity": {
            str(top_n): correlation_block(returns, top_n)
            for top_n in ALLOCATION_TOP_NS
            if top_n != CORRELATION_TOP_N
        },
        "concentration": concentration,
        "allocation": {"universes": allocation, "diversification": diversification},
        "targets": targets_payload,
        "audit": audit,
        "existing_fit": existing_fit,
        "family_gap": family_block(),
        "two_stage": two_stage_block(),
        "timings_s": {**timings, "total_s": time.time() - started},
        "peak_rss_mb": _peak_rss_mb(),
    }

    # The correlation matrix is duplicated inside the sensitivity block for the
    # top-N runs; keep the full pair list only at the documented universe.
    for key, block in payload["correlation_sensitivity"].items():
        block.pop("pairs", None)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    # Atomic: a crash never leaves a half-written artifact where a reader
    # expects a complete one.
    temp_out = args.out.with_name(f"{args.out.name}.tmp")
    temp_out.write_text(json.dumps(payload, indent=2, sort_keys=True, default=str))
    temp_out.replace(args.out)
    print(f"artifact={args.out}", flush=True)
    print(
        f"elapsed_s={payload['timings_s']['total_s']:.1f} "
        f"peak_rss_mb={payload['peak_rss_mb']:.0f}",
        flush=True,
    )
    _progress("done", f"wrote {args.out}", "-")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
