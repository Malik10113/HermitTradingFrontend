"""Phase B event table: one row per taker BUY, with skill and placebo tags (roadmap §3).

Contract (DESIGN_V2 §2): SKILL_EVENT_SCHEMA.  is_skilled uses the skill state as of month
start: ``skill_v2`` rows of month m are computed at the start of m, so the join is
point-in-time by construction.

Conventions
-----------
* ``phase`` is derived from the observed lifecycle (``matches``): pre_match before kickoff,
  in_play before end of regular time, post_match after, unknown when the match has no
  observed kickoff (or no observed end).  SPINE_SCHEMA carries no tape phase column.
* ``price_band`` is a cents label such as ``"15c-20c"`` (width 0.05 via ``baselines.price_band``).
* ``goal_diff`` is ``match_events.events_state_asof`` at t0, from the token's side; null when the
  match has no ESPN events coverage.
* Placebo strata are (month, phase, price_band, size quartile); quartiles are computed over the
  events of each month.  Placebo candidates are the non-skilled events (``is_skilled`` False),
  including wallets absent from ``skill_v2``.
* Deterministic: a fixed seed gives identical output; no wall clock.
"""

from __future__ import annotations

import hashlib
import re
from typing import Callable

import numpy as np
import polars as pl

from backend.data.copy_trade.edge import baselines as B
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import match_events as ME
from backend.data.copy_trade.edge import skill_select as SS
from backend.data.copy_trade.edge import spine as S

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_BAND_WIDTH = 0.05
_BAND_CENTS = 5  # cents per band; must equal round(_BAND_WIDTH * 100)
_ID_NULL_COLUMNS = ("wallet", "token_key", "ts_s", "log_index")


def _check_month(month: str) -> None:
    if not isinstance(month, str) or _MONTH_RE.match(month) is None:
        raise ValueError(f"month must be 'YYYY-MM': {month!r}")


def _price_band_label(price: pl.Expr) -> pl.Expr:
    """``"15c-20c"`` style label of the band ``baselines.price_band`` assigns; null for null price."""

    band = B.price_band(price, _BAND_WIDTH)
    lo = (band * _BAND_CENTS).cast(pl.Utf8).str.zfill(2)
    hi = ((band + 1) * _BAND_CENTS).cast(pl.Utf8).str.zfill(2)
    return pl.concat_str([lo, pl.lit("c-"), hi, pl.lit("c")])


def _phase_expr() -> pl.Expr:
    """Observed-lifecycle phase of ``ts_s`` (kickoff/end from the matches frame)."""

    ts, kick, end = pl.col("ts_s"), pl.col("kickoff_s"), pl.col("end_s")
    return (
        pl.when(kick.is_null()).then(pl.lit("unknown"))
        .when(ts < kick).then(pl.lit("pre_match"))
        .when(end.is_null()).then(pl.lit("unknown"))
        .when(ts < end).then(pl.lit("in_play"))
        .otherwise(pl.lit("post_match"))
    )


def _event_ids(frame: pl.DataFrame) -> list[str]:
    """sha256(wallet|token_key|ts_s|log_index)[:16], row by row."""

    return [
        hashlib.sha256(f"{w}|{k}|{t}|{i}".encode()).hexdigest()[:16]
        for w, k, t, i in zip(
            frame["wallet"].to_list(),
            frame["token_key"].to_list(),
            frame["ts_s"].to_list(),
            frame["log_index"].to_list(),
        )
    ]


def build_events_month(
    month: str,
    skill_v2: pl.DataFrame,
    *,
    floor: float = C.P_SKILLED_FLOOR,
    selection: str = "floor",
    q: float = C.SKILL_BFDR_Q,
    spine: pl.DataFrame | None = None,
    tokens: pl.DataFrame | None = None,
    matches: pl.DataFrame | None = None,
    match_events: pl.DataFrame | None = None,
    covered: pl.DataFrame | None = None,
    events_state: Callable[..., pl.DataFrame] | None = None,
) -> pl.DataFrame:
    """All taker BUYs of ``month`` as SKILL_EVENT_SCHEMA; is_skilled per wallet from ``selection``
    (``floor``: p_skilled >= floor, the default; ``bfdr``: Bayesian-FDR set at ``q``, see skill_select).

    Keyword-only inputs default to the production loaders (``spine.load_spine`` for the month,
    ``spine.build_tokens``, ``spine.build_matches`` with the lifecycle, ``match_events``
    loaders); tests inject frames.  Wallets absent from ``skill_v2`` get null p_skilled and
    own_edge_shrunk and ``is_skilled`` False.  Nothing is interpolated: missing values stay null.
    """

    _check_month(month)
    if not 0.0 <= floor <= 1.0:
        raise ValueError(f"floor must be in [0, 1]: {floor}")

    skill = C.conform(skill_v2, C.SKILL_V2_SCHEMA).filter(pl.col("month") == month)
    if skill["wallet"].is_duplicated().any():
        raise ValueError(f"skill_v2 has duplicate wallets for month {month}")
    skill = skill.select("wallet", "p_skilled", "own_edge_shrunk")
    skill = skill.with_columns(
        SS.select_skilled(skill, selection=selection, floor=floor, q=q).alias("is_skilled")
    )

    all_rows = C.conform(spine if spine is not None else S.load_spine(months=[month]), C.SPINE_SCHEMA)
    all_rows = all_rows.filter(pl.col("month") == month)

    tok = C.conform(tokens if tokens is not None else S.build_tokens(all_rows), C.TOKENS_SCHEMA)
    tok = tok.select("token_key", "y")
    if tok["token_key"].is_duplicated().any():
        raise ValueError("tokens frame has duplicate token_key")

    if matches is None:
        matches = S.build_matches(all_rows, S.load_lifecycle_frame())
    mat = C.conform(matches, C.MATCHES_SCHEMA).select("match_key", "kickoff_s", "end_s")
    if mat["match_key"].is_duplicated().any():
        raise ValueError("matches frame has duplicate match_key")

    buys = all_rows.filter((pl.col("role") == "taker") & (pl.col("side") == "BUY")).select(
        "wallet", "token_key", "token_symbol", "match_key", "league", "leg",
        "ts_s", "log_index", "price", "usd",
    )
    if buys.height == 0:
        return C.empty_frame(C.SKILL_EVENT_SCHEMA)
    if sum(buys[c].null_count() for c in _ID_NULL_COLUMNS):
        raise ValueError(f"taker BUY rows with null {_ID_NULL_COLUMNS} in month {month}")

    df = (
        buys.join(tok, on="token_key", how="left")
        .join(skill, on="wallet", how="left")
        .join(mat, on="match_key", how="left")
        .with_columns(
            pl.col("is_skilled").fill_null(False).alias("is_skilled"),
            (pl.col("kickoff_s") - pl.col("ts_s")).alias("secs_to_kickoff"),
            _phase_expr().alias("phase"),
            _price_band_label(pl.col("price")).alias("price_band"),
        )
    )

    if match_events is None:
        match_events = ME.load_match_events()
    if covered is None:
        covered = ME.covered_matches()
    state_fn = events_state if events_state is not None else ME.events_state_asof
    queries = df.select("token_key", "ts_s", "match_key", "leg", "token_symbol")
    state = state_fn(queries, match_events, covered)
    if (
        state.height != df.height
        or not (state["token_key"] == df["token_key"]).all()
        or not (state["ts_s"] == df["ts_s"]).all()
    ):
        raise RuntimeError("events_state changed row order or length; goal_diff cannot be aligned")
    df = df.with_columns(state["goal_diff"].cast(pl.Int64).alias("goal_diff"))

    df = df.sort(["ts_s", "log_index", "wallet", "token_key"])
    df = df.with_columns(
        pl.Series("event_id", _event_ids(df), dtype=pl.Utf8),
        pl.lit(month).alias("month"),
        pl.col("ts_s").alias("t0_s"),
        pl.col("price").alias("entry_price"),
        pl.col("usd").alias("size_usd"),
        pl.lit(False).alias("is_placebo"),
    )
    out = C.conform(df, C.SKILL_EVENT_SCHEMA)
    if out["event_id"].is_duplicated().any():
        raise ValueError(f"event_id collision in month {month}")
    return out


def match_placebos(events: pl.DataFrame, *, seed: int = C.SEED) -> pl.DataFrame:
    """Set is_placebo on a matched sample of non-skilled events (same phase, price band, size quartile),
    1:1 per skilled event where possible.  Deterministic for a fixed seed.

    Per month, size quartiles are cut at the 25/50/75% quantiles of ``size_usd``.  Within each
    stratum (month, phase, price_band, size quartile) with both skilled and non-skilled events,
    ``min(#skilled, #candidates)`` non-skilled events are drawn without replacement (numpy
    ``default_rng(seed)``); the pairing is counted, not stored.  Skilled events with no candidate
    stay ``is_placebo`` False; the caller can compare the placebo and skilled counts per stratum.
    Null phase, price_band or size_usd events are never matched.  Output keeps input order.
    """

    C.check_schema(events, C.SKILL_EVENT_SCHEMA)
    if events["event_id"].is_duplicated().any():
        raise ValueError("events frame has duplicate event_id")
    if events.height == 0:
        return events

    quartiles = events.group_by("month").agg(
        pl.col("size_usd").quantile(0.25).alias("_q1"),
        pl.col("size_usd").quantile(0.50).alias("_q2"),
        pl.col("size_usd").quantile(0.75).alias("_q3"),
    )
    ev = (
        events.select("event_id", "month", "is_skilled", "phase", "price_band", "size_usd")
        .join(quartiles, on="month", how="left")
        .with_columns(
            pl.when(pl.col("size_usd").is_null())
            .then(pl.lit(None, dtype=pl.Int32))
            .otherwise(
                (pl.col("size_usd") > pl.col("_q1")).cast(pl.Int32)
                + (pl.col("size_usd") > pl.col("_q2")).cast(pl.Int32)
                + (pl.col("size_usd") > pl.col("_q3")).cast(pl.Int32)
            )
            .alias("size_q")
        )
        .filter(pl.col("phase").is_not_null() & pl.col("price_band").is_not_null() & pl.col("size_q").is_not_null())
    )

    skilled_pool: dict[tuple, list[str]] = {}
    candidate_pool: dict[tuple, list[str]] = {}
    for event_id, month, is_skilled, phase, band, size_q in ev.select(
        "event_id", "month", "is_skilled", "phase", "price_band", "size_q"
    ).iter_rows():
        key = (month, phase, band, int(size_q))
        pool = skilled_pool if is_skilled else candidate_pool
        pool.setdefault(key, []).append(event_id)

    rng = np.random.default_rng(seed)
    chosen: list[str] = []
    for key in sorted(skilled_pool.keys() & candidate_pool.keys()):
        skilled_ids = sorted(skilled_pool[key])
        candidate_ids = sorted(candidate_pool[key])
        k = min(len(skilled_ids), len(candidate_ids))
        picks = rng.permutation(len(candidate_ids))[:k]
        chosen.extend(candidate_ids[i] for i in picks)

    chosen_set = set(chosen)
    picked = pl.Series("_picked", [eid in chosen_set for eid in events["event_id"].to_list()], dtype=pl.Boolean)
    return (
        events.with_columns(picked)
        .with_columns((pl.col("_picked") & ~pl.col("is_skilled")).alias("is_placebo"))
        .select(events.columns)
    )
