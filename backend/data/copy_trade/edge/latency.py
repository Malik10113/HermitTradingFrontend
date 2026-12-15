"""Event-source latency: tape market jump vs wallclock (roadmap §0, first task).

Contract (DESIGN_V2 §2): LATENCY_SCHEMA; method = "tape_jump_vs_wallclock".

Definition, per goal ``g`` at wallclock ``w`` on team leg ``L`` (``home`` or ``away``):

* baseline = last YES print on leg ``L`` with ``ts_s < w - window_s`` (no baseline → null lag);
* jump     = first YES print on leg ``L`` with ``ts_s`` in ``[w - window_s, w + window_s]`` whose
  ``price_yes - baseline >= jump_abs`` (a move in the direction of the goal; the scoring team's
  leg is the only one that should rise);
* ``lag_s = jump_ts - w`` (may be negative: the market moved before the ESPN wallclock);
  null when there is no jump.

This measures market reaction relative to the ESPN event wallclock.  It is not a measure of
when ESPN published the event; see ``scripts/capture_espn_live.py`` for publication lags.
"""

from __future__ import annotations

import math

import polars as pl

from backend.data.copy_trade.edge import contracts as C

METHOD = "tape_jump_vs_wallclock"
SOURCE = "espn_wallclock"
_GOAL_COLUMNS = ("match_key", "league", "event_kind", "wallclock_s", "team_leg")
_PRINT_COLUMNS = ("match_key", "leg", "ts_s", "price_yes")
_SUMMARY_KEYS = ("source", "league")


def _require(frame: pl.DataFrame, names: tuple[str, ...], label: str) -> None:
    missing = [c for c in names if c not in frame.columns]
    if missing:
        raise KeyError(f"{label} missing columns: {missing}")


def market_jump_lags(
    goals: pl.DataFrame,
    prints: pl.DataFrame,
    *,
    jump_abs: float = 0.03,
    window_s: int = 120,
) -> pl.DataFrame:
    """LATENCY_SCHEMA rows: lag_s = first market jump time minus event wallclock_s.

    ``goals`` carries ``match_key, league, event_kind, wallclock_s, team_leg`` (``home``/``away``);
    ``prints`` carries ``match_key, leg, ts_s, price_yes``.  Missing values stay null: a goal
    without a baseline or without a jump gets ``market_jump_s`` and ``lag_s`` null.
    """

    if not isinstance(jump_abs, (int, float)) or isinstance(jump_abs, bool) or not math.isfinite(jump_abs) or jump_abs <= 0:
        raise ValueError(f"jump_abs must be a positive finite number, got {jump_abs!r}")
    if not isinstance(window_s, int) or isinstance(window_s, bool) or window_s < 0:
        raise ValueError(f"window_s must be a non-negative int, got {window_s!r}")
    _require(goals, _GOAL_COLUMNS, "goals")
    _require(prints, _PRINT_COLUMNS, "prints")

    g = goals.select(
        pl.col("match_key").cast(pl.Utf8),
        pl.col("league").cast(pl.Utf8),
        pl.col("event_kind").cast(pl.Utf8),
        pl.col("wallclock_s").cast(pl.Int64),
        pl.col("team_leg").cast(pl.Utf8),
    ).with_row_index("_gid")
    bad_legs = g.filter(~pl.col("team_leg").is_in(["home", "away"])).height
    if bad_legs:
        raise ValueError(f"goals.team_leg must be 'home' or 'away'; {bad_legs} rows are not")
    if g.height and g.select(pl.col("wallclock_s").is_null().any()).item():
        raise ValueError("goals.wallclock_s must not be null")

    p = (
        prints.select(
            pl.col("match_key").cast(pl.Utf8),
            pl.col("leg").cast(pl.Utf8).alias("team_leg"),
            pl.col("ts_s").cast(pl.Int64),
            pl.col("price_yes").cast(pl.Float64),
        )
        .drop_nulls(["ts_s", "price_yes"])
        .sort("ts_s")
    )

    # Baseline: last print strictly before the window opens (ts_s <= w - window_s - 1).
    baseline = (
        g.select("_gid", "match_key", "team_leg", (pl.col("wallclock_s") - window_s - 1).alias("_asof"))
        .sort("_asof")
        .join_asof(
            p.select("match_key", "team_leg", "ts_s", pl.col("price_yes").alias("baseline_price")),
            left_on="_asof",
            right_on="ts_s",
            by=["match_key", "team_leg"],
            strategy="backward",
        )
        .select("_gid", "baseline_price")
        .drop_nulls("baseline_price")
    )

    # First print in the window whose move from the baseline is >= jump_abs.
    jumps = (
        g.select("_gid", "match_key", "team_leg", "wallclock_s")
        .join(p, on=["match_key", "team_leg"], how="inner")
        .filter(pl.col("ts_s").is_between(pl.col("wallclock_s") - window_s, pl.col("wallclock_s") + window_s))
        .join(baseline, on="_gid", how="inner")
        .filter(pl.col("price_yes") - pl.col("baseline_price") >= jump_abs)
        .group_by("_gid")
        .agg(pl.col("ts_s").min().alias("market_jump_s"))
    )

    out = (
        g.join(jumps, on="_gid", how="left")
        .with_columns(
            pl.lit(None, dtype=pl.Int64).alias("received_s"),
            pl.lit(SOURCE).alias("source"),
            pl.lit(METHOD).alias("method"),
            (pl.col("market_jump_s") - pl.col("wallclock_s")).cast(pl.Float64).alias("lag_s"),
        )
    )
    return C.conform(out, C.LATENCY_SCHEMA)


_SUMMARY_SCHEMA = {
    "source": pl.Utf8,
    "league": pl.Utf8,
    "n": pl.Int64,          # all rows, including null lags
    "n_null": pl.Int64,     # rows with no measurable lag
    "median_lag_s": pl.Float64,
    "p90_lag_s": pl.Float64,
    "p95_lag_s": pl.Float64,
}


def _summarise_group(frame: pl.DataFrame, keys: list[str]) -> pl.DataFrame:
    return frame.group_by(keys).agg(
        pl.len().cast(pl.Int64).alias("n"),
        pl.col("lag_s").is_null().sum().cast(pl.Int64).alias("n_null"),
        pl.col("lag_s").median().cast(pl.Float64).alias("median_lag_s"),
        pl.col("lag_s").quantile(0.9, interpolation="linear").cast(pl.Float64).alias("p90_lag_s"),
        pl.col("lag_s").quantile(0.95, interpolation="linear").cast(pl.Float64).alias("p95_lag_s"),
    )


def summarise_lags(lags: pl.DataFrame) -> pl.DataFrame:
    """Per source x league (plus league ``all``): n, n_null, median, p90 and p95 of lag_s.

    Quantiles use linear interpolation over non-null lags; a group with no measurable lag
    reports null quantiles, never 0.
    """

    _require(lags, ("source", "league", "lag_s"), "lags")
    base = lags.select(
        pl.col("source").cast(pl.Utf8),
        pl.col("league").cast(pl.Utf8),
        pl.col("lag_s").cast(pl.Float64),
    )
    per_league = _summarise_group(base, list(_SUMMARY_KEYS))
    overall = _summarise_group(base.with_columns(pl.lit("all").alias("league")), list(_SUMMARY_KEYS))
    out = pl.concat([per_league, overall]).sort(list(_SUMMARY_KEYS))
    return out.select(list(_SUMMARY_SCHEMA)).cast(_SUMMARY_SCHEMA)
