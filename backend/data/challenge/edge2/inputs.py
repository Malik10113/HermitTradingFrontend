"""Build edge2 ``Inputs`` from the derived trader tape (read-only) and the optional events /
outside-close artifacts. Months are kickoff months and must pass ``common.check_months``.

Prices are token prices: a YES row carries ``price_yes`` and a NO row ``1 - price_yes``. Reference
and snapshot prices come from the condition's taker prints (``price_yes``), so both tokens of one
condition share them. Nothing is interpolated: a missing reference or snapshot is null or has no
row.

``lifecycle_path`` is required and read. Phase is read from the tape, which is derived from
``match_lifecycle``, but a match whose lifecycle fails :func:`lifecycle_plausibility` (duration
outside [LIFECYCLE_MIN_DURATION_MIN, LIFECYCLE_MAX_DURATION_MIN] minutes, or a kickoff date not
within KICKOFF_DATE_TOLERANCE_DAYS of the date in its match_key) is dropped from every frame, and so
is a match absent from the lifecycle. ``outside_history`` is deliberately not cut here: the runner
restricts it per test month with ``Inputs.history_before``."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from pathlib import Path
from typing import Any, Sequence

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

LIFECYCLE_MIN_DURATION_MIN = 100
LIFECYCLE_MAX_DURATION_MIN = 180
KICKOFF_DATE_TOLERANCE_DAYS = 1
LIFECYCLE_COLS = ["match_key", "actual_kickoff_utc", "actual_end_utc"]
# A big-4 match-winner YES price at kickoff >= 0.97 means the tape holds post-result prices
# labelled pre-match (measured 2026-12-19: 73 of 694 gated 2025 matches, all on the eventual
# winner, mostly 2025-09/10). Such matches are excluded as hindsight-contaminated.
DECIDED_KICKOFF_PRICE = 0.97
# Tape timestamps lag the public Polymarket clock by up to ~17 h in 2024-10..2025-10. With a clock
# (``clock_path``) the rule is: a match needs at least CLOCK_MIN_COVERAGE (0.98) of its taker rows
# in GATE_PHASES (tape phase pre_match or in_play; post-end rows sit outside the gate) re-timed by an
# observed API timestamp, joined on ``tx_fingerprint``. A match below the gate is dropped whole, so
# no unmatched row is re-timed by guesswork. Per-match coverage is recorded in build stats
# (coverage_min, coverage_p01, coverage_median). Measured read-only on the 2024-10..2025-12 build
# (2026-12-19): 1,654,310 of 1,654,449 taker rows matched; 695 matches, all with gate-phase rows;
# coverage min 0.9830, p01 0.9960, median 1.0. Kept matches: 695 at 0.95, 0.97 and 0.98; 693 at
# 0.99. So 0.98 drops no match on this build. The sensitivity figures are not yet in
# docs/DATA_REGISTER.md (open, DATA-003).
CLOCK_MIN_COVERAGE = 0.98
GATE_PHASES = ("pre_match", "in_play")
CLOCK_COLS = ("tx_fingerprint", "api_ts", "n_api_rows", "conflict")
# Round-3 order flow (both sides of the condition's taker prints, seconds are integer epoch s):
FLOW_WINDOW_S = 1800  # ofi_30 window (ts - 1800, ts): own row and same-second prints excluded
TREND_LOOKBACK_S = 3600  # trend_60: last print at or before ts - 3600 s
USD_MICRO = 1_000_000  # flow is summed in integer micro-USD so window differences are exact
_LAST_STATS: dict[str, Any] = {}
_KEY_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})$")

_TAPE_COLS = [
    "condition_id", "match_key", "leg", "league", "timestamp", "log_index", "role", "side",
    "token_symbol", "exec_price", "price_yes", "phase", "actual_kickoff_utc", "actual_end_utc",
    "close_price_yes", "token_settlement", "yes_settlement", "settlement_known",
]


def _float_or_none(value: Any) -> float | None:
    return None if value is None else float(value)


def _require(path: Path | None, label: str) -> None:
    if path is not None and not Path(path).exists():
        raise FileNotFoundError(
            f"edge2 inputs: {label} not found at {path} (see docs/DATA_REGISTER.md)")


def lifecycle_plausibility(lifecycle: pl.DataFrame) -> pl.DataFrame:
    """One row per match_key: ``lifecycle_ok`` (bool) and ``lifecycle_reason`` (null when ok).

    A lifecycle row is plausible when its actual end minus actual kickoff lies within
    [LIFECYCLE_MIN_DURATION_MIN, LIFECYCLE_MAX_DURATION_MIN] minutes and its UTC kickoff date is
    within KICKOFF_DATE_TOLERANCE_DAYS of the date that ends the match_key. A null kickoff or end
    cannot be shown plausible and fails. Reasons: ``duration_out_of_range`` (checked first) and
    ``kickoff_date_mismatch``. A match_key with no trailing YYYY-MM-DD, or a duplicate match_key,
    raises. Observed in the master artifact: 170 of 874 matches with kickoff year <= 2025 had a
    0-minute duration at impossible clock times, and a few lasted up to 72,006 minutes."""
    missing = [c for c in LIFECYCLE_COLS if c not in lifecycle.columns]
    if missing:
        raise ValueError(f"edge2 inputs: lifecycle is missing columns {missing}")
    if lifecycle["match_key"].n_unique() != lifecycle.height:
        raise ValueError("edge2 inputs: duplicate match_key in lifecycle")
    key_days = []
    for mk in lifecycle["match_key"].to_list():
        m = _KEY_DATE.search(str(mk))
        if m is None:
            raise ValueError(f"edge2 inputs: match_key {mk!r} does not end with YYYY-MM-DD")
        key_days.append(dt.date.fromisoformat(m.group(1)))
    frame = lifecycle.select(
        pl.col("match_key").cast(pl.Utf8),
        pl.col("actual_kickoff_utc").alias("kick"),
        pl.col("actual_end_utc").alias("end"),
    ).with_columns(pl.Series("key_day", key_days, dtype=pl.Date))
    duration = (pl.col("end") - pl.col("kick")).dt.total_seconds() / 60.0
    duration_ok = ((duration >= LIFECYCLE_MIN_DURATION_MIN)
                   & (duration <= LIFECYCLE_MAX_DURATION_MIN)).fill_null(False)
    day_gap = (pl.col("kick").dt.date() - pl.col("key_day")).dt.total_days().abs()
    date_ok = (day_gap <= KICKOFF_DATE_TOLERANCE_DAYS).fill_null(False)
    return frame.select(
        "match_key",
        (duration_ok & date_ok).alias("lifecycle_ok"),
        pl.when(~duration_ok).then(pl.lit("duration_out_of_range"))
        .when(~date_ok).then(pl.lit("kickoff_date_mismatch"))
        .otherwise(pl.lit(None, pl.Utf8)).alias("lifecycle_reason"),
    )


def lifecycle_exclusions(lifecycle_path: Path) -> pl.DataFrame:
    """Rows of the lifecycle parquet (read-only) that fail :func:`lifecycle_plausibility`."""
    frame = pl.read_parquet(Path(lifecycle_path), columns=LIFECYCLE_COLS)
    return lifecycle_plausibility(frame).filter(~pl.col("lifecycle_ok"))


def load_clock(clock_path: Path) -> pl.DataFrame:
    """Polymarket API clock (read-only): ``tx_fingerprint`` (UInt64) and ``api_ts`` (epoch s), one
    row per fingerprint. The artifact must carry every :data:`CLOCK_COLS` column."""
    path = Path(clock_path)
    missing = [c for c in CLOCK_COLS if c not in pl.read_parquet_schema(path)]
    if missing:
        raise ValueError(f"edge2 inputs: clock {path} is missing columns {missing}")
    clock = pl.read_parquet(path, columns=["tx_fingerprint", "api_ts"]).select(
        pl.col("tx_fingerprint").cast(pl.UInt64), pl.col("api_ts").cast(pl.Int64))
    if clock["tx_fingerprint"].drop_nulls().is_duplicated().any():
        raise ValueError(f"edge2 inputs: clock {path} has duplicate tx_fingerprint rows")
    return clock


def _clock_identity(clock_path: Path) -> dict[str, Any]:
    """Identity of the clock artifact read by this run: path, size, mtime and a SHA-256 of the file
    (streamed in 1 MiB chunks). Recorded so a rebuilt clock with different timestamps is visible."""
    path = Path(clock_path)
    st = path.stat()
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return {"clock_path": str(path), "clock_size_bytes": st.st_size,
            "clock_mtime_ns": st.st_mtime_ns, "clock_sha256": digest.hexdigest()}


def _apply_clock(kept: pl.DataFrame, clock_path: Path, stats: dict[str, Any]) -> pl.DataFrame:
    """Re-time kept taker rows with the API clock and recompute phase and kickoff prices.

    Rows whose ``tx_fingerprint`` has no clock row are dropped. Coverage is matched / kept rows per
    match over the rows in :data:`GATE_PHASES` (tape phase pre_match or in_play); post-end and
    unknown-phase rows are excluded from numerator and denominator. The gate is therefore a
    data-quality test over the match's pre-match and in-play taker rows, not a pre-kickoff
    observable. A match below :data:`CLOCK_MIN_COVERAGE`, or with no gate-phase rows, is dropped
    whole. Surviving rows take ``api_ts`` as ``timestamp``; ``phase`` is recomputed from the
    corrected time (pre_match before kickoff, in_play before the actual end, else post);
    ``close_price_yes`` becomes the YES price of the last corrected taker print at or before
    kickoff for the condition (null if none). Stats record the coverage distribution over matches
    (``coverage_min``, ``coverage_p01``, ``coverage_median``), the matched and unmatched row counts,
    and ``clock_missing_conditions``: conditions of kept rows with no clock row at all."""
    clock = load_clock(clock_path)
    flagged = kept.join(clock, on="tx_fingerprint", how="left", maintain_order="left").with_columns(
        pl.col("api_ts").is_not_null().alias("_matched"))
    in_gate = pl.col("phase").is_in(list(GATE_PHASES)).fill_null(False)
    cov = flagged.filter(in_gate).group_by("match_key").agg(
        pl.len().alias("_n"), pl.col("_matched").sum().alias("_m"),
    ).with_columns((pl.col("_m") / pl.col("_n")).alias("coverage"))
    ok_keys = cov.filter(pl.col("coverage") >= CLOCK_MIN_COVERAGE)["match_key"].to_list()
    matched_rows = int(flagged["_matched"].sum())
    n_matches = flagged["match_key"].n_unique()
    cov_vals = cov["coverage"]
    missing_conditions = (
        flagged.group_by("condition_id").agg(pl.col("_matched").any().alias("_any"))
        .filter(~pl.col("_any"))["condition_id"].sort().to_list()
    )
    stats.update({
        "clock_min_coverage": CLOCK_MIN_COVERAGE,
        "rows_matched": matched_rows,
        "rows_unmatched": kept.height - matched_rows,
        "matches_in": n_matches,
        "matches_dropped_low_coverage": n_matches - len(ok_keys),
        "coverage_min": _float_or_none(cov_vals.min()),
        "coverage_p01": _float_or_none(cov_vals.quantile(0.01, interpolation="linear")),
        "coverage_median": _float_or_none(cov_vals.median()),
        "clock_missing_conditions": missing_conditions,
    })

    out = flagged.filter(pl.col("_matched") & pl.col("match_key").is_in(ok_keys)).with_columns(
        pl.col("api_ts").alias("timestamp"),
    ).drop("api_ts", "_matched", "tx_fingerprint")
    out = out.with_columns(
        pl.when(pl.col("timestamp") < pl.col("kick_s")).then(pl.lit("pre_match"))
        .when(pl.col("timestamp") < pl.col("end_s")).then(pl.lit("in_play"))
        .otherwise(pl.lit("post")).alias("phase"),
    )

    trades = (
        out.select("condition_id", pl.col("timestamp").alias("t_ref"),
                   pl.col("price_yes").alias("py"), "log_index")
        .sort(["t_ref", "log_index"])
    )
    kick_ref = (
        out.group_by("condition_id").agg(pl.col("kick_s").first().alias("k_ref")).sort("k_ref")
    )
    kickoff = kick_ref.join_asof(
        trades, left_on="k_ref", right_on="t_ref", by="condition_id", strategy="backward",
    ).select("condition_id", pl.col("py").alias("kickoff_yes"))
    return out.join(kickoff, on="condition_id", how="left", maintain_order="left").with_columns(
        pl.col("kickoff_yes").alias("close_price_yes"),
    ).drop("kickoff_yes")


def last_build_stats() -> dict[str, Any]:
    """Counts recorded by the most recent :func:`build_inputs` call (a copy; empty before any).

    With a clock, ``clock_path``, ``clock_size_bytes``, ``clock_mtime_ns`` and ``clock_sha256``
    identify the artifact read; without one they are null, as is ``clock_missing_conditions``."""
    return {k: (list(v) if isinstance(v, list) else v) for k, v in _LAST_STATS.items()}


def _kept_taker_rows(tape: Path, months: list[str], keys: list[str],
                     extra: Sequence[str] = (), role: str = "taker") -> pl.DataFrame:
    """Rows of ``role`` ("taker" by default; "maker" for the passive-fill study) with a known
    settlement and a kickoff, whose kickoff month is in ``months`` and whose match_key is in
    ``keys`` (the lifecycle-plausible matches)."""
    kick_month = pl.col("actual_kickoff_utc").dt.strftime("%Y-%m")
    return (
        pl.scan_parquet(tape)
        .select([*_TAPE_COLS, *extra])
        .filter(
            pl.col("role") == role,
            pl.col("settlement_known").fill_null(False),
            pl.col("actual_kickoff_utc").is_not_null(),
            kick_month.is_in(months),
            pl.col("match_key").is_in(keys),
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


def _retime_maker(rows: pl.DataFrame, clock_path: Path) -> pl.DataFrame:
    """Maker rows re-timed with the API clock, as the taker rows are in :func:`_apply_clock`:
    ``timestamp`` becomes ``api_ts`` and ``phase`` is recomputed. Maker rows without a clock row are
    dropped (the match-level coverage gate is applied on the taker price path, not here)."""
    clock = load_clock(clock_path)
    out = rows.join(clock, on="tx_fingerprint", how="inner", maintain_order="left").with_columns(
        pl.col("api_ts").alias("timestamp")).drop("api_ts", "tx_fingerprint")
    return out.with_columns(
        pl.when(pl.col("timestamp") < pl.col("kick_s")).then(pl.lit("pre_match"))
        .when(pl.col("timestamp") < pl.col("end_s")).then(pl.lit("in_play"))
        .otherwise(pl.lit("post")).alias("phase"),
    )


def _entries(kept: pl.DataFrame, tokens: pl.DataFrame, trades: pl.DataFrame,
             *, maker: bool = False) -> pl.DataFrame:
    """BUYs in pre-match or in-play, with fee and reference prices (no scores yet). Taker rows
    carry the 1x taker fee. ``maker=True`` marks passive buys: Polymarket charges takers only, so
    their fee is 0.0 (the reference prices are still read from the taker price path)."""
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
        (pl.lit(0.0) if maker
         else FEE_RATE * pl.col("price") * (1.0 - pl.col("price"))).alias("fee"),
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


def market_decided_keys(cond: pl.DataFrame) -> list[str]:
    """Match keys with any condition whose YES kickoff price (``close_price_yes``) is
    >= DECIDED_KICKOFF_PRICE: the market looks decided before the recorded kickoff."""
    if cond.height == 0:
        return []
    bad = cond.filter(pl.col("close_price_yes") >= DECIDED_KICKOFF_PRICE)["match_key"]
    return sorted(set(bad.drop_nulls().to_list()))


def _flow_table(kept: pl.DataFrame) -> pl.DataFrame:
    """Signed taker USD flow of every kept print, per (condition_id, ts), both sides of the market.

    Sign is the flow into YES: BUY YES and SELL NO are +1, SELL YES and BUY NO are -1. USD is
    ``usd_amount`` in integer micro-USD. Output is sorted by ``ts`` (globally, as the as-of join
    needs) with the running sums ``cs`` (signed) and ``cu`` (USD) per condition in time order.
    Rows with an unexpected side or token, or a null USD amount, are not counted."""
    yes = pl.col("token_symbol") == "YES"
    no = pl.col("token_symbol") == "NO"
    side_sign = pl.when(pl.col("side") == "BUY").then(1).when(pl.col("side") == "SELL").then(-1)
    token_sign = pl.when(yes).then(1).when(no).then(-1)
    sign = side_sign * token_sign
    usd = (pl.col("usd_amount") * USD_MICRO).round(0).cast(pl.Int64)
    return (
        kept.filter(sign.is_not_null() & pl.col("usd_amount").is_not_null())
        .select("condition_id", pl.col("timestamp").cast(pl.Int64).alias("ts"),
                (sign.cast(pl.Int64) * usd).alias("sgn"), usd.alias("usd"))
        .group_by("condition_id", "ts")
        .agg(pl.col("sgn").sum(), pl.col("usd").sum())
        .sort("ts")
        .with_columns(
            pl.col("sgn").cum_sum().over("condition_id").alias("cs"),
            pl.col("usd").cum_sum().over("condition_id").alias("cu"),
        )
        .select("condition_id", "ts", "cs", "cu")
    )


def _cum_at(queries: pl.DataFrame, flow: pl.DataFrame) -> pl.DataFrame:
    """For ``queries`` (``rid``, ``condition_id``, Int64 ``q``): running (cs, cu) of the last flow
    second <= q in the same condition; 0 when the condition has no flow up to q."""
    left = queries.sort("q")
    right = flow.select("condition_id", pl.col("ts").alias("q"), "cs", "cu").sort("q")
    j = left.join_asof(right, on="q", by="condition_id", strategy="backward")
    return j.select("rid", pl.col("cs").fill_null(0), pl.col("cu").fill_null(0))


def _last_price(queries: pl.DataFrame, trades: pl.DataFrame) -> pl.DataFrame:
    """For ``queries`` (``rid``, ``condition_id``, Int64 ``q``): YES price of the last taker print
    at or before q; null when none. Prints at the same second are ordered by ``log_index`` (the
    total order ``(q, log_index)``), so the highest ``log_index`` among them is the last print."""
    right = trades.select("condition_id", pl.col("t_ref").alias("q"), "price_yes",
                          "log_index").sort(["q", "log_index"])
    j = queries.sort("q").join_asof(right, on="q", by="condition_id", strategy="backward")
    return j.select("rid", pl.col("price_yes").alias("py"))


def _add_flow(entries: pl.DataFrame, kept: pl.DataFrame, trades: pl.DataFrame,
              *, has_usd: bool) -> pl.DataFrame:
    """Attach ``ofi_30`` and ``trend_60`` (see contracts.ENTRY_SCHEMA) to every entry row.

    ``kept`` and ``trades`` are the taker prints of the condition (both sides), after clock
    re-timing and the decided-market filter, so maker entries read the same price path. Windows are
    integer seconds: strictly before ``ts`` is ``<= ts - 1``. Without a ``usd_amount`` column the
    tape cannot give USD weights, so ``ofi_30`` is null for every row (recorded in build stats)."""
    if entries.height == 0:
        return entries.with_columns(pl.lit(None, pl.Float64).alias("ofi_30"),
                                    pl.lit(None, pl.Float64).alias("trend_60"))
    base = entries.with_row_index("rid").select(
        "rid", "condition_id", "token", pl.col("ts_s").cast(pl.Int64).alias("ts_s"))
    sign_no = pl.col("token") == "NO"

    def q(offset: int) -> pl.DataFrame:
        return base.select("rid", "condition_id", (pl.col("ts_s") + offset).alias("q"))

    if has_usd:
        flow = _flow_table(kept)
        hi = _cum_at(q(-1), flow)
        lo = _cum_at(q(-FLOW_WINDOW_S), flow)
        win = hi.join(lo, on="rid", suffix="_lo").select(
            "rid",
            (pl.col("cs") - pl.col("cs_lo")).alias("s"),
            (pl.col("cu") - pl.col("cu_lo")).alias("u"),
        )
        ofi = (
            base.select("rid", "token").join(win, on="rid", how="left", maintain_order="left")
            .with_columns(
                pl.when(pl.col("u") > 0)
                .then(pl.col("s").cast(pl.Float64) / pl.col("u").cast(pl.Float64))
                .otherwise(pl.lit(None, pl.Float64)).alias("_ofi"))
            .with_columns(pl.when(sign_no).then(-pl.col("_ofi")).otherwise(pl.col("_ofi"))
                          .alias("ofi_30"))
            .select("rid", "ofi_30")
        )
    else:
        ofi = base.select("rid", pl.lit(None, pl.Float64).alias("ofi_30"))

    now = _last_price(q(-1), trades).rename({"py": "py_now"})
    then = _last_price(q(-TREND_LOOKBACK_S), trades).rename({"py": "py_then"})
    trend = (
        now.join(then, on="rid", how="left", maintain_order="left")
        .join(base.select("rid", "token"), on="rid", how="left", maintain_order="left")
        .with_columns(
            pl.when(pl.col("token") == "NO")
            .then(-(pl.col("py_now") - pl.col("py_then")))
            .otherwise(pl.col("py_now") - pl.col("py_then")).alias("trend_60"))
        .select("rid", "trend_60")
    )
    feats = ofi.join(trend, on="rid", how="left", maintain_order="left")
    return (
        entries.with_row_index("rid")
        .join(feats, on="rid", how="left", maintain_order="left")
        .drop("rid")
    )


def build_inputs(tape_path: Path, months: Sequence[str], *, lifecycle_path: Path | None,
                 events_path: Path | None = None, outside_path: Path | None = None,
                 outside_history_path: Path | None = None,
                 clock_path: Path | None = None, role: str = "taker") -> Inputs:
    """Inputs for the kickoff ``months``. A match whose lifecycle is implausible or absent, or
    whose market looks decided at kickoff (:func:`market_decided_keys`), is dropped from entries, tokens, snapshots, events and outside. ``outside_history`` is returned
    whole (not cut to the test month): the runner cuts it with ``Inputs.history_before``.

    With ``clock_path`` the tape timestamps are replaced by the API clock before anything is
    derived (see :func:`_apply_clock`); without it the output is exactly the tape-clock output.
    Counts of the run are kept for :func:`last_build_stats`.

    ``role="taker"`` (default, unchanged): entries are taker BUYs, fee = 1x taker fee.
    ``role="maker"``: entries are the maker BUYs (the maker bought the token passively) on the
    same matches and conditions, fee = 0.0 because Polymarket charges takers only. Tokens,
    snapshots, reference prices, scores, clock re-timing and gates are still built from the taker
    rows (the price path); a maker row whose condition has no taker row on that path is dropped.
    Any other ``role`` raises ValueError.

    Maker entries are fill-conditioned. A maker row is a passive fill observed only when a taker
    trades against that resting order; the order's placement time, its queue position and any
    unfilled orders are not in the tape. So a realised maker edge is conditional on being filled:
    adverse selection is included, the fill probability is not. Any maker result must report the
    fill rate and the post-fill drift per entry, and must not be labelled an executable edge."""
    if role not in ("taker", "maker"):
        raise ValueError(f"edge2 inputs: role must be 'taker' or 'maker', got {role!r}")
    _LAST_STATS.clear()
    months = common.check_months(months)
    if lifecycle_path is None:
        raise ValueError("lifecycle_path is required")
    _require(tape_path, "trader tape (dataset trader_tape_events)")
    _require(lifecycle_path, "match lifecycle")
    _require(events_path, "match events")
    _require(outside_path, "outside closes")
    _require(outside_history_path, "outside history")
    _require(clock_path, "polymarket clock (var/external/polymarket_clock)")

    lifecycle = pl.read_parquet(Path(lifecycle_path), columns=LIFECYCLE_COLS)
    plausible = lifecycle_plausibility(lifecycle).filter(pl.col("lifecycle_ok"))["match_key"]

    has_usd = "usd_amount" in pl.read_parquet_schema(Path(tape_path))
    extra = (("tx_fingerprint",) if clock_path is not None else ()) + (
        ("usd_amount",) if has_usd else ())
    kept = _kept_taker_rows(Path(tape_path), months, plausible.to_list(), extra)
    stats: dict[str, Any] = {
        "clock_used": clock_path is not None, "rows_in": kept.height,
        "flow_usd_column": has_usd, "clock_path": None, "clock_size_bytes": None,
        "clock_mtime_ns": None, "clock_sha256": None, "clock_missing_conditions": None,
    }
    if clock_path is not None:
        stats.update(_clock_identity(Path(clock_path)))
        kept = _apply_clock(kept, Path(clock_path), stats)
    stats["matches_after_clock"] = kept["match_key"].n_unique()
    # Sorted: polars group_by order is not stable across runs, and tokens must be deterministic.
    cond = kept.group_by("condition_id").agg(
        pl.col("match_key").first(), pl.col("leg").first(), pl.col("league").first(),
        pl.col("month").first(), pl.col("kick_s").first(), pl.col("end_s").first(),
        pl.col("close_price_yes").first(), pl.col("yes_settlement").first(),
    ).sort("condition_id")
    decided = market_decided_keys(cond)
    stats["matches_decided_dropped"] = len(decided)
    if decided:
        kept = kept.filter(~pl.col("match_key").is_in(decided))
        cond = cond.filter(~pl.col("match_key").is_in(decided))
    tokens = _tokens(cond)
    keys = sorted(set(tokens["match_key"].to_list()))

    trades = (
        kept.select("condition_id", pl.col("timestamp").alias("t_ref"), "price_yes", "log_index")
        .sort(["t_ref", "log_index"])
    )

    if role == "maker":
        maker_raw = _kept_taker_rows(Path(tape_path), months, plausible.to_list(), extra,
                                     role="maker")
        maker = maker_raw.filter(pl.col("match_key").is_in(keys)
                                 & pl.col("condition_id").is_in(cond["condition_id"].to_list()))
        if clock_path is not None:
            maker = _retime_maker(maker, Path(clock_path))  # also drops tx_fingerprint
        stats.update({"role": role, "maker_rows_in": maker_raw.height,
                      "maker_rows_kept": maker.height})
        entries = _entries(maker, tokens, trades, maker=True)
    else:
        entries = _entries(kept, tokens, trades)
    # Order flow reads the taker prints of both sides, so maker entries get the same features.
    entries = _add_flow(entries, kept, trades, has_usd=has_usd)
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

    _LAST_STATS.update(stats)
    return Inputs(
        entries=entries,
        tokens=tokens.cast(TOKEN_SCHEMA),
        snapshots=snapshots,
        events=events_out.cast(EVENT_SCHEMA) if events_out is not None else None,
        outside=outside_out,
        outside_history=history_out,
    )
