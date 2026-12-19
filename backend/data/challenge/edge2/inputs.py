"""Build edge2 ``Inputs`` from the derived trader tape (read-only) and the optional events /
outside-close artifacts. Months are kickoff months and must pass ``common.check_months``.

Prices are token prices: a YES row carries ``price_yes`` and a NO row ``1 - price_yes``. Reference
and snapshot prices come from the condition's taker prints (``price_yes``), so both tokens of one
condition share them. Nothing is interpolated: a missing reference or snapshot is null or has no
row. ``lifecycle_path`` is only checked for existence: phase is read from the tape, which is
already derived from ``match_lifecycle``."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

import polars as pl

from backend.data.challenge.edge2 import common
from backend.data.challenge.edge2.contracts import (
    ENTRY_SCHEMA,
    EVENT_SCHEMA,
    FEE_RATE,
    HORIZONS_MIN,
    OUTSIDE_HISTORY_SCHEMA,
    OUTSIDE_SCHEMA,
    REF_WINDOW_S,
    SNAPSHOT_SCHEMA,
    SNAPSHOT_STEP_MIN,
    TOKEN_SCHEMA,
    Inputs,
)

_TAPE_COLS = [
    "condition_id", "match_key", "leg", "league", "timestamp", "log_index", "role", "side",
    "token_symbol", "exec_price", "price_yes", "phase", "actual_kickoff_utc", "actual_end_utc",
    "close_price_yes", "token_settlement", "yes_settlement", "settlement_known",
]


def _require(path: Path | None, label: str) -> None:
    if path is not None and not Path(path).exists():
        raise FileNotFoundError(
            f"edge2 inputs: {label} not found at {path} (see docs/DATA_REGISTER.md)")


def _kept_taker_rows(tape: Path, months: list[str]) -> pl.DataFrame:
    """Taker rows with a known settlement and a kickoff, whose kickoff month is in ``months``."""
    kick_month = pl.col("actual_kickoff_utc").dt.strftime("%Y-%m")
    return (
        pl.scan_parquet(tape)
        .select(_TAPE_COLS)
        .filter(
            pl.col("role") == "taker",
            pl.col("settlement_known").fill_null(False),
            pl.col("actual_kickoff_utc").is_not_null(),
            kick_month.is_in(months),
        )
        .with_columns(
            kick_month.alias("month"),
            pl.col("actual_kickoff_utc").dt.epoch("s").alias("kick_s"),
            pl.col("actual_end_utc").dt.epoch("s").alias("end_s"),
        )
        .collect()
    )


def _tokens(cond: pl.DataFrame) -> pl.DataFrame:
    """One row per (condition, token) for both tokens of every kept condition."""
    yes = cond.select(
        "match_key", "condition_id", pl.lit("YES").alias("token"), "leg", "league", "month",
        pl.col("close_price_yes").alias("kickoff_price"),
        pl.col("yes_settlement").alias("outcome"),
    )
    no = cond.select(
        "match_key", "condition_id", pl.lit("NO").alias("token"), "leg", "league", "month",
        (1.0 - pl.col("close_price_yes")).alias("kickoff_price"),
        (1.0 - pl.col("yes_settlement")).alias("outcome"),
    )
    return pl.concat([yes, no]).select(list(TOKEN_SCHEMA)).cast(TOKEN_SCHEMA)


def _entries(kept: pl.DataFrame, tokens: pl.DataFrame, trades: pl.DataFrame) -> pl.DataFrame:
    """Taker BUYs in pre-match or in-play, with fee and reference prices (no scores yet)."""
    ent = (
        kept.filter(
            pl.col("side") == "BUY",
            pl.col("phase").is_in(["pre_match", "in_play"]),
        )
        .select(
            "match_key", "condition_id", pl.col("token_symbol").alias("token"), "leg", "league",
            "month", "phase", pl.col("timestamp").alias("ts_s"), "kick_s", "end_s",
            pl.col("exec_price").alias("price"), pl.col("token_settlement").alias("outcome"),
        )
        .with_row_index("rid")
    )
    ent = ent.with_columns(
        pl.from_epoch(pl.col("ts_s"), time_unit="s").dt.replace_time_zone("UTC")
        .cast(pl.Datetime("us", "UTC")).alias("ts"),
        ((pl.col("ts_s") - pl.col("kick_s")).cast(pl.Float64) / 60.0).alias("minute"),
        (FEE_RATE * pl.col("price") * (1.0 - pl.col("price"))).alias("fee"),
    ).join(
        tokens.select("condition_id", "token", "kickoff_price"),
        on=["condition_id", "token"], how="left",
    )

    for h in HORIZONS_MIN:
        left = (
            ent.select("rid", "condition_id", "token", "ts_s", "end_s")
            .with_columns((pl.col("ts_s") + 60 * h).alias("tgt"))
            .sort("tgt")
        )
        # Latest taker print at or before the target; the window checks below reject it if it is
        # not strictly after the entry or not inside (target - REF_WINDOW_S, target].
        j = left.join_asof(
            trades, left_on="tgt", right_on="t_ref", by="condition_id", strategy="backward",
        )
        valid = (
            (pl.col("t_ref") > pl.col("ts_s"))
            & (pl.col("t_ref") > pl.col("tgt") - REF_WINDOW_S)
            & (pl.col("tgt") <= pl.col("end_s"))
        )
        py = pl.when(valid).then(pl.col("price_yes")).otherwise(pl.lit(None, pl.Float64))
        ref = pl.when(pl.col("token") == "NO").then(1.0 - py).otherwise(py)
        ent = ent.join(j.select("rid", ref.alias(f"ref_price_{h}")), on="rid", how="left")

    return ent.sort("rid").drop("rid")


def _with_scores(frame: pl.DataFrame, time_col: str, events: pl.DataFrame | None) -> pl.DataFrame:
    """Attach the running score visible at ``time_col`` (epoch s): the last event with
    ``event_ts_s <= time``. ``events`` holds only covered matches, so uncovered rows get null."""
    if events is None:
        return frame.with_columns(
            pl.lit(None, pl.Int64).alias("home_score"),
            pl.lit(None, pl.Int64).alias("away_score"),
        )
    j = frame.sort(time_col).join_asof(
        events.select("match_key", "event_ts_s", "home_score", "away_score"),
        left_on=time_col, right_on="event_ts_s", by="match_key", strategy="backward",
    )
    return j


def _covered_events(events_path: Path, keys: list[str]) -> pl.DataFrame:
    """Events of the kept matches, sorted for the as-of lookup. Ties on one second resolve to the
    row with the highest running score (scores only rise), so the result is deterministic."""
    return (
        pl.scan_parquet(events_path)
        .select(list(EVENT_SCHEMA))
        .filter(pl.col("match_key").is_in(keys))
        .collect()
        .sort(["match_key", "event_ts_s", "home_score", "away_score"])
    )


def _snapshots(cond: pl.DataFrame, trades: pl.DataFrame) -> pl.DataFrame:
    """Per (condition, token) price on a 1-minute grid kickoff + k*step, strictly before the end."""
    step_s = 60 * SNAPSHOT_STEP_MIN
    grid = (
        cond.filter(pl.col("end_s").is_not_null())
        .with_columns(
            ((pl.col("end_s") - pl.col("kick_s") - 1) // step_s).clip(lower_bound=0).alias("n"),
        )
        .with_columns(pl.int_ranges(1, pl.col("n") + 1, dtype=pl.Int64).alias("k"))
        .explode("k")
        .with_columns((pl.col("kick_s") + pl.col("k") * step_s).alias("t_s"))
        .sort("t_s")
    )
    j = grid.join_asof(
        trades, left_on="t_s", right_on="t_ref", by="condition_id", strategy="backward",
    )
    j = j.with_columns(
        pl.when(pl.col("t_ref") > pl.col("t_s") - REF_WINDOW_S)
        .then(pl.col("price_yes")).otherwise(pl.lit(None, pl.Float64)).alias("py"),
        (pl.col("k") * SNAPSHOT_STEP_MIN).cast(pl.Float64).alias("minute"),
    ).filter(pl.col("py").is_not_null())

    yes = j.select(
        "match_key", "condition_id", pl.lit("YES").alias("token"), "leg", "month", "minute", "t_s",
        pl.col("py").alias("price"), pl.col("yes_settlement").alias("outcome"),
    )
    no = j.select(
        "match_key", "condition_id", pl.lit("NO").alias("token"), "leg", "month", "minute", "t_s",
        (1.0 - pl.col("py")).alias("price"), (1.0 - pl.col("yes_settlement")).alias("outcome"),
    )
    return pl.concat([yes, no])


def build_inputs(tape_path: Path, months: Sequence[str], *, lifecycle_path: Path | None = None,
                 events_path: Path | None = None, outside_path: Path | None = None,
                 outside_history_path: Path | None = None) -> Inputs:
    months = common.check_months(months)
    _require(tape_path, "trader tape (dataset trader_tape_events)")
    _require(lifecycle_path, "match lifecycle")
    _require(events_path, "match events")
    _require(outside_path, "outside closes")
    _require(outside_history_path, "outside history")

    kept = _kept_taker_rows(Path(tape_path), months)
    cond = kept.group_by("condition_id").agg(
        pl.col("match_key").first(), pl.col("leg").first(), pl.col("league").first(),
        pl.col("month").first(), pl.col("kick_s").first(), pl.col("end_s").first(),
        pl.col("close_price_yes").first(), pl.col("yes_settlement").first(),
    )
    tokens = _tokens(cond)
    keys = sorted(set(tokens["match_key"].to_list()))

    trades = (
        kept.select("condition_id", pl.col("timestamp").alias("t_ref"), "price_yes", "log_index")
        .sort(["t_ref", "log_index"])
        .drop("log_index")
    )

    entries = _entries(kept, tokens, trades)
    snapshots = _snapshots(cond, trades)

    events_out: pl.DataFrame | None = None
    ev_cov: pl.DataFrame | None = None
    if events_path is not None:
        ev = _covered_events(Path(events_path), keys)
        covered = ev.filter(pl.col("kind") == "kickoff")["match_key"].unique().to_list()
        # Only covered matches feed the as-of lookup; uncovered matches have no event rows.
        ev_cov = ev.filter(pl.col("match_key").is_in(covered))
        events_out = ev

    entries = _with_scores(entries, "ts_s", ev_cov)
    snapshots = _with_scores(snapshots, "t_s", ev_cov)
    entries = common.assign_cells(entries).select(list(ENTRY_SCHEMA)).cast(ENTRY_SCHEMA)
    snapshots = snapshots.select(list(SNAPSHOT_SCHEMA)).cast(SNAPSHOT_SCHEMA)

    outside_out: pl.DataFrame | None = None
    if outside_path is not None:
        outside_out = (
            pl.scan_parquet(Path(outside_path)).select(list(OUTSIDE_SCHEMA))
            .filter(pl.col("match_key").is_in(keys)).collect().cast(OUTSIDE_SCHEMA)
        )
    history_out: pl.DataFrame | None = None
    if outside_history_path is not None:
        history_out = (
            pl.scan_parquet(Path(outside_history_path)).select(list(OUTSIDE_HISTORY_SCHEMA))
            .collect().cast(OUTSIDE_HISTORY_SCHEMA)
        )

    return Inputs(
        entries=entries,
        tokens=tokens.cast(TOKEN_SCHEMA),
        snapshots=snapshots,
        events=events_out.cast(EVENT_SCHEMA) if events_out is not None else None,
        outside=outside_out,
        outside_history=history_out,
    )
