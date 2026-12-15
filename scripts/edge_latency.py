#!/usr/bin/env python
"""Market reaction to ESPN goals: tape jump vs ESPN event wallclock (roadmap §0).

Goals come from ``load_match_events`` (ESPN ``wallclock_utc``, goal kind, 2026 events only).
Prints come from the trader tape (``price_yes`` per leg, ``timestamp`` in epoch seconds),
read per month with projection and a timestamp predicate.  Writes::

    <out>/lags.parquet     LATENCY_SCHEMA rows
    <out>/summary.json     per source x league quantiles plus the measurement statement

The summary states that this measures market reaction relative to the ESPN event wallclock,
NOT source publication delay.  Read-only on both inputs.

Usage::

    uv run python scripts/edge_latency.py [--tape <parquet>] [--match-events <parquet>] [--out <dir>]
                                          [--jump-abs 0.03] [--window-s 120]

Exit status 2 with a message naming the missing input.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config  # noqa: E402
from backend.data.copy_trade.edge import contracts as C  # noqa: E402
from backend.data.copy_trade.edge import latency as L  # noqa: E402
from backend.data.copy_trade.edge import match_events as ME  # noqa: E402

MEASURES = "market reaction relative to ESPN event wallclock; NOT source publication delay"
SEASON = 2026


def _epoch(year: int, month: int, day: int = 1) -> int:
    return int(datetime(year, month, day, tzinfo=timezone.utc).timestamp())


def goals_for_season(match_events_path: Path | None) -> pl.DataFrame:
    """goals[match_key, league, event_kind, wallclock_s, team_leg] for the season's ESPN goals."""

    events = ME.load_match_events(match_events_path)
    lo, hi = _epoch(SEASON, 1), _epoch(SEASON + 1, 1)
    goals = events.filter(
        pl.col("kind") == "goal",
        pl.col("event_ts_s").is_between(lo, hi - 1),
    ).select(
        pl.col("match_key"),
        pl.col("match_key").str.split("-").list.first().alias("league"),
        pl.lit("goal").alias("event_kind"),
        pl.col("event_ts_s").alias("wallclock_s"),
        pl.when(pl.col("is_home")).then(pl.lit("home")).otherwise(pl.lit("away")).alias("team_leg"),
    )
    unknown = sorted(set(goals.get_column("league").to_list()) - set(C.LEAGUES))
    if unknown:
        raise ValueError(f"goal match_keys with unknown league prefix: {unknown}; expected {list(C.LEAGUES)}")
    return goals


def prints_for_window(tape: Path, match_keys: list[str], start_s: int, end_s: int) -> pl.DataFrame:
    """YES prints for ``match_keys`` with timestamp in [start_s, end_s], one scan per call."""

    lf = (
        pl.scan_parquet(tape)
        .select(
            pl.col("match_key"),
            pl.col("leg"),
            pl.col("timestamp").cast(pl.Int64).alias("ts_s"),
            pl.col("price_yes").cast(pl.Float64),
        )
        .filter(
            pl.col("ts_s").is_between(start_s, end_s),
            pl.col("match_key").is_in(match_keys),
        )
    )
    return lf.unique(["match_key", "leg", "ts_s", "price_yes"]).collect()


def compute_lags(goals: pl.DataFrame, tape: Path, *, jump_abs: float, window_s: int) -> pl.DataFrame:
    """Per calendar month of the season: read that month's prints, then compute lags."""

    parts: list[pl.DataFrame] = []
    for month in range(1, 13):
        next_year, next_month = (SEASON + 1, 1) if month == 12 else (SEASON, month + 1)
        start, end = _epoch(SEASON, month), _epoch(next_year, next_month)
        goals_m = goals.filter(pl.col("wallclock_s").is_between(start, end - 1))
        if goals_m.height == 0:
            continue
        keys = goals_m.get_column("match_key").unique().to_list()
        prints_m = prints_for_window(tape, keys, start - window_s, end - 1 + window_s)
        parts.append(L.market_jump_lags(goals_m, prints_m, jump_abs=jump_abs, window_s=window_s))
        print(f"month={SEASON}-{month:02d} goals={goals_m.height} prints={prints_m.height}", flush=True)
    if not parts:
        return C.empty_frame(C.LATENCY_SCHEMA)  # no goals in the season
    return pl.concat(parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Tape jump vs ESPN wallclock for season goals.")
    parser.add_argument("--tape", type=Path, default=config.TRADER_TAPE_EVENTS_PATH)
    parser.add_argument("--match-events", type=Path, default=None, help="default: backend config MATCH_EVENTS")
    parser.add_argument("--out", type=Path, default=config.VAR_DIR / "edge" / "latency")
    parser.add_argument("--jump-abs", type=float, default=0.03)
    parser.add_argument("--window-s", type=int, default=120)
    args = parser.parse_args(argv)

    tape = Path(args.tape)
    if not tape.exists():
        print(f"edge_latency: trader tape not found: {tape}", file=sys.stderr)
        return 2
    match_path = Path(args.match_events) if args.match_events else Path(config.MATCH_EVENTS)
    if not match_path.exists():
        print(f"edge_latency: ESPN match events not found: {match_path} (dataset espn_match_events)", file=sys.stderr)
        return 2

    goals = goals_for_season(match_path)
    lags = compute_lags(goals, tape, jump_abs=args.jump_abs, window_s=args.window_s)
    lags = C.conform(lags, C.LATENCY_SCHEMA)
    summary = L.summarise_lags(lags)

    args.out.mkdir(parents=True, exist_ok=True)
    lags.write_parquet(args.out / "lags.parquet")
    stat = tape.stat()
    payload = {
        "measures": MEASURES,
        "method": L.METHOD,
        "source": L.SOURCE,
        "season": SEASON,
        "jump_abs": args.jump_abs,
        "window_s": args.window_s,
        "contracts_version": C.CONTRACTS_V2_VERSION,
        "tape": {"path": str(tape), "size_bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns},
        "match_events": str(match_path),
        "n_goals": goals.height,
        "n_lags": lags.height,
        "n_null": int(lags.get_column("lag_s").is_null().sum()),
        "summary": summary.to_dicts(),
    }
    (args.out / "summary.json").write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {args.out / 'lags.parquet'} rows={lags.height} null={payload['n_null']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
