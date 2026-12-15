"""Phase C market picture per event and delay (roadmap §4.2–4.3).

One PICTURE_SCHEMA row per event x delay (``C.PICTURE_DELAYS_S``) plus a ``kickoff`` row for
pre-match events.  Everything is expressed on the event token's own scale: a YES token is priced
by its leg's YES price; a NO token is priced by ``1 − YES price`` of the same leg (its YES-equivalent).

Identity (nulls propagate, never 0 for a missing input):

    price_at − price_before = clock_drift + news_jump + footprint + residual

    clock_drift = fair_at_noevent − fair_before     (rates decay with play time; no goal)
    news_jump   = fair_at − fair_at_noevent         (goals visible in (t0, t_s] under lag_s)
    footprint   = the event's own fill footprint, capped to the move (sign-matched, 0 if signs differ)
    residual    = the remainder

Inputs are injected by keyword for tests; the defaults read the real month lazily.
"""

from __future__ import annotations

import math
from functools import lru_cache
from typing import Any

import polars as pl

from backend.data.copy_trade.edge import book as B
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import fair_value as FV
from backend.data.copy_trade.edge import match_events as ME
from backend.data.copy_trade.edge import spine as S

_LEGS = ("home", "draw", "away")
_DELAY_ORDER = tuple((str(d), int(d)) for d in C.PICTURE_DELAYS_S)
_KICKOFF_ORDER = len(_DELAY_ORDER)

_YES_PRICE_SCHEMA: C.Schema = {
    "yes_token_key": pl.Utf8,
    "qts": pl.Int64,
    "pts": pl.Int64,
    "yes_price": pl.Float64,
    "yes_source": pl.Utf8,
    "yes_book_age_s": pl.Float64,
}


def moment_type(n_news_events: int, intensity_ratio: float | None) -> str:
    """"news" if any news event; else "crowd" if intensity_ratio >= CROWD_INTENSITY_RATIO; else "quiet".

    A null (or non-finite) intensity_ratio never yields "crowd".  Result is one of C.MOMENT_TYPES.
    """

    if n_news_events is None:
        raise ValueError("n_news_events is missing; moment_type is not defined without it")
    if int(n_news_events) > 0:
        return "news"
    if intensity_ratio is not None and math.isfinite(float(intensity_ratio)):
        if float(intensity_ratio) >= C.CROWD_INTENSITY_RATIO:
            return "crowd"
    return "quiet"


# ---------------------------------------------------------------------------
# Fair-value helpers (pure, cached: the same (rates, goal diff, clock) recurs across delays)
# ---------------------------------------------------------------------------


@lru_cache(maxsize=262_144)
def _roll(lam_h: float, lam_a: float, goal_diff: int, remaining_s: int, dt_s: int, goals: tuple) -> tuple:
    return FV.roll_forward(lam_h, lam_a, goal_diff, remaining_s, dt_s, goals)


def _fit(p_home: Any, p_draw: Any, p_away: Any, goal_diff: Any) -> tuple[float, float] | None:
    """(lam_home, lam_away) at t0, or None when a leg price or the score is missing or unusable."""

    if any(v is None or (isinstance(v, float) and math.isnan(v)) for v in (p_home, p_draw, p_away, goal_diff)):
        return None
    try:
        return FV.fit_rates(float(p_home), float(p_draw), float(p_away), int(goal_diff))
    except ValueError:
        return None  # a price at 0 or 1 cannot be inverted: no fair value, never a guessed one


def _token_leg_value(lam_h: float, lam_a: float, goal_diff: int, remaining_s: int, dt_s: int, goals: tuple,
                     leg: str, token_symbol: str) -> float:
    value = FV.fair_token_price(_roll(lam_h, lam_a, goal_diff, remaining_s, dt_s, goals), leg)
    return value if token_symbol == "YES" else 1.0 - value


def _fair_row(
    fit: tuple[float, float] | None,
    gd_t0: Any,
    gd_ts: Any,
    t0_s: int,
    t_s: int,
    kickoff_s: Any,
    leg: Any,
    token_symbol: Any,
) -> tuple[float | None, float | None, float | None, float | None]:
    """(fair_before, fair_at, clock_drift, news_jump) on the token scale; None where any input is missing.

    The play clock is ``FV.play_remaining_s``.  ``dt`` is the play time elapsed between t0 and t_s
    (zero before kickoff and during the half-time break), so the rates scale by ``rem_ts / rem_t0``
    exactly.  Goals visible in (t0, t_s] enter as ``goals`` at offset ``dt``; when ``dt`` is 0 the
    net score change is applied to the goal difference directly (same probabilities, no offset).
    """

    nulls = (None, None, None, None)
    if fit is None or gd_t0 is None or gd_ts is None or leg not in _LEGS or token_symbol not in C.TOKEN_SYMBOLS:
        return nulls
    if kickoff_s is None:
        return nulls
    rem_t0 = FV.play_remaining_s(int(t0_s), int(kickoff_s))
    rem_ts = FV.play_remaining_s(int(t_s), int(kickoff_s))
    if rem_t0 is None or rem_ts is None or rem_ts > rem_t0:
        return nulls
    dt = int(rem_t0 - rem_ts)
    lam_h, lam_a = fit
    g0, g_ts = int(gd_t0), int(gd_ts)
    delta = g_ts - g0

    fair_before = _token_leg_value(lam_h, lam_a, g0, rem_t0, 0, (), leg, token_symbol)
    fair_noevent = _token_leg_value(lam_h, lam_a, g0, rem_t0, dt, (), leg, token_symbol)
    if dt >= 1:
        goals = tuple([(dt, "home")] * max(delta, 0) + [(dt, "away")] * max(-delta, 0))
        fair_at = _token_leg_value(lam_h, lam_a, g0, rem_t0, dt, goals, leg, token_symbol)
    else:
        fair_at = _token_leg_value(lam_h, lam_a, g_ts, rem_t0, dt, (), leg, token_symbol)
    return fair_before, fair_at, fair_noevent - fair_before, fair_at - fair_noevent


# ---------------------------------------------------------------------------
# Batched lookups
# ---------------------------------------------------------------------------


def _yes_prices(keys: pl.DataFrame, *, quotes_fn: Any, prints: pl.DataFrame) -> pl.DataFrame:
    """Per unique (yes_token_key, qts, pts): the YES price under the quiet-book rule.

    The book state is evaluated at ``qts`` (snapshot age, and the last taker print strictly before
    ``pts``, which is the decision time).  A ``fresh`` or ``quiet`` state with a mid prices the token
    as ``book_mid`` or ``book_mid_quiet``; otherwise the last print strictly before ``pts`` gives
    ``last_print``; otherwise ``none``.  ``yes_book_age_s`` is the snapshot age whenever a snapshot
    resolved, whatever the state.  Nothing is interpolated.  Returns _YES_PRICE_SCHEMA.
    """

    uk = keys.select("yes_token_key", "qts", "pts").unique(maintain_order=True).filter(
        pl.col("yes_token_key").is_not_null()
    )
    if uk.height == 0:
        return pl.DataFrame(schema=_YES_PRICE_SCHEMA)
    qq = uk.select(pl.col("yes_token_key").alias("token_key"), pl.col("qts").alias("ts_s"))
    bq = quotes_fn(qq)
    C.check_schema(bq, C.BOOK_QUOTE_SCHEMA)
    if bq.height != qq.height or not (bq["token_key"] == qq["token_key"]).all() or not (
        bq["ts_s"] == qq["ts_s"]
    ).all():
        raise ValueError("quotes_fn must return one BOOK_QUOTE_SCHEMA row per query, in query order")
    lp = S.last_print_asof(prints, uk.select(pl.col("yes_token_key").alias("token_key"), pl.col("pts").alias("ts_s")))
    part = uk.with_columns(
        bq["mid"].alias("_mid"),
        bq["book_age_s"].cast(pl.Float64).alias("_age"),
        (bq["book_ts_ms"].cast(pl.Float64) / 1000.0).alias("_book_ts_s"),
        lp["last_price"].alias("_last"),
        lp["last_print_ts_s"].alias("_last_ts"),
    ).with_columns(
        B.book_state_expr("qts", "_book_ts_s", "_last_ts").alias("_state"),
    )
    has_mid = pl.col("_mid").is_not_null()
    is_fresh = ((pl.col("_state") == "fresh") & has_mid).fill_null(False)
    is_quiet = ((pl.col("_state") == "quiet") & has_mid).fill_null(False)
    has_print = pl.col("_last").is_not_null()
    return part.select(
        "yes_token_key",
        "qts",
        "pts",
        pl.when(is_fresh | is_quiet).then(pl.col("_mid")).when(has_print).then(pl.col("_last"))
        .otherwise(None).cast(pl.Float64).alias("yes_price"),
        pl.when(is_fresh).then(pl.lit("book_mid"))
        .when(is_quiet).then(pl.lit("book_mid_quiet"))
        .when(has_print).then(pl.lit("last_print"))
        .otherwise(pl.lit("none")).alias("yes_source"),
        pl.col("_age").alias("yes_book_age_s"),
    )


def _attach(rows: pl.DataFrame, keyed: pl.DataFrame, keys: list[str], values: list[str]) -> pl.DataFrame:
    """Join ``keyed`` (unique on ``keys``) back onto ``rows`` (unique ``_r``) by key; adds ``values``."""

    sub = rows.select("_r", *keys)
    matched = sub.join(keyed.select(*keys, *values), on=keys, how="left").select("_r", *values)
    return rows.join(matched, on="_r", how="left")


def _goal_diffs(keys: pl.DataFrame, *, events: pl.DataFrame, covered: pl.DataFrame) -> pl.DataFrame:
    """Home-perspective goal difference visible strictly before ts_s (events_state_asof, leg home, YES)."""

    if keys.height == 0:
        return pl.DataFrame(schema={"match_key": pl.Utf8, "ts_s": pl.Int64, "goal_diff": pl.Int64})
    # The placeholder token is the match itself (events_state_asof passes token_key through).
    q = keys.select(
        pl.col("match_key").alias("token_key"),
        pl.col("ts_s"),
        pl.col("match_key"),
        pl.lit("home").alias("leg"),
        pl.lit("YES").alias("token_symbol"),
    )
    st = ME.events_state_asof(q, events, covered)
    return st.select(pl.col("token_key").alias("match_key"), "ts_s", "goal_diff")


def _news_counts(rows: pl.DataFrame, *, match_events: pl.DataFrame, covered: pl.DataFrame) -> pl.DataFrame:
    """Per _r: ESPN events visible in (t0, t_s]; null when the match is not covered by ESPN."""

    cov = covered.select(pl.col("match_key").cast(pl.Utf8)).unique()
    base = rows.select("_r", "match_key", "t0_s", "t_s").join(
        cov.with_columns(pl.lit(True).alias("_cov")), on="match_key", how="left"
    )
    cnt = (
        base.select("_r", "match_key", "t0_s", "t_s")
        .join(match_events.select("match_key", "visible_ts_s"), on="match_key", how="inner")
        .filter((pl.col("visible_ts_s") > pl.col("t0_s")) & (pl.col("visible_ts_s") <= pl.col("t_s")))
        .group_by("_r")
        .agg(pl.len().cast(pl.Int64).alias("n_news_events"))
    )
    out = base.select("_r", "_cov").join(cnt, on="_r", how="left").with_columns(
        pl.when(pl.col("_cov").fill_null(False)).then(pl.col("n_news_events").fill_null(0)).otherwise(None)
        .cast(pl.Int64).alias("n_news_events")
    )
    return out.select("_r", "n_news_events")


def _intensity(rows: pl.DataFrame, *, prints: pl.DataFrame) -> pl.DataFrame:
    """Per _r: prints in [t_s − 60, t_s) over the trailing mean per 60 s (INTENSITY_TRAIL_S); null if none."""

    import numpy as np

    # Integer codes per token; keys = code * 2**33 + (ts_s + 2**31) keep each token's seconds contiguous.
    tokens = rows.select("token_key").unique(maintain_order=True).filter(pl.col("token_key").is_not_null())
    tokens = tokens.with_row_index("_code")
    offset = 2**31
    span = 2**33
    tp = (
        prints.filter(pl.col("role") == "taker")
        .select("token_key", "ts_s")
        .join(tokens, on="token_key", how="inner")
        .sort(["_code", "ts_s"])
    )
    keys = np.sort(
        tp["_code"].cast(pl.Int64).to_numpy() * span + (tp["ts_s"].cast(pl.Int64).to_numpy() + offset)
    )

    q = rows.select("_r", "token_key", "t_s").join(tokens, on="token_key", how="left")
    valid = q["_code"].is_not_null().to_numpy()
    code = q["_code"].fill_null(0).cast(pl.Int64).to_numpy()
    t_s = q["t_s"].cast(pl.Int64).fill_null(0).to_numpy()
    base = code * span

    def count(width: int) -> np.ndarray:
        hi = base + (t_s - 1 + offset)  # inclusive upper bound: ts <= t_s - 1
        lo = base + (t_s - width + offset)  # inclusive lower bound: ts >= t_s - width
        return np.searchsorted(keys, hi, side="right") - np.searchsorted(keys, lo, side="left")

    n_short = count(60)
    n_trail = count(C.INTENSITY_TRAIL_S)
    have = valid & (n_trail > 0)
    # Null (NaN -> null) when there is no trailing print: "not available", never 0.
    ratio = np.where(have, n_short / (np.maximum(n_trail, 1) / (C.INTENSITY_TRAIL_S / 60)), np.nan)
    return pl.DataFrame(
        {"_r": q["_r"], "intensity_ratio": pl.Series(ratio, dtype=pl.Float64, nan_to_null=True)}
    )


def _condition(rows: pl.DataFrame, *, micro_fn: Any, prints: pl.DataFrame) -> pl.DataFrame:
    """Per _r: spread, ask_depth_usd, ofi, micro_minus_mid of the event token at t_s.

    Non-null only when the event token's book state at t_s is ``fresh`` or ``quiet`` (quiet-book
    rule); the last print used is the last taker print strictly before t_s.  Otherwise null.
    """

    qq = rows.select(pl.col("token_key"), pl.col("t_s").alias("ts_s")).unique(maintain_order=True).filter(
        pl.col("token_key").is_not_null()
    )
    if qq.height == 0:
        return rows.select("_r").with_columns(
            pl.lit(None, dtype=pl.Float64).alias("spread"),
            pl.lit(None, dtype=pl.Float64).alias("ask_depth_usd"),
            pl.lit(None, dtype=pl.Float64).alias("ofi"),
            pl.lit(None, dtype=pl.Float64).alias("micro_minus_mid"),
        )
    mic = micro_fn(qq)
    C.check_schema(mic, B.BOOK_MICRO_SCHEMA)
    if mic.height != qq.height or not (mic["token_key"] == qq["token_key"]).all() or not (
        mic["ts_s"] == qq["ts_s"]
    ).all():
        raise ValueError("micro_fn must return one BOOK_MICRO_SCHEMA row per query, in query order")
    lp = S.last_print_asof(prints, qq.select("token_key", "ts_s"))
    st = mic.select(
        pl.col("token_key"),
        pl.col("ts_s"),
        (pl.col("book_ts_ms").cast(pl.Float64) / 1000.0).alias("_book_ts_s"),
        pl.col("ask"),
        pl.col("bid"),
        pl.col("ask_depth_usd"),
        pl.col("ofi"),
        pl.col("micro_minus_mid"),
        lp["last_print_ts_s"].alias("_last_ts"),
    ).with_columns(B.book_state_expr("ts_s", "_book_ts_s", "_last_ts").alias("_state"))
    usable = pl.col("_state").is_in(["fresh", "quiet"]).fill_null(False)
    part = st.select(
        pl.col("token_key"),
        pl.col("ts_s").alias("t_s"),
        pl.when(usable).then(pl.col("ask") - pl.col("bid")).otherwise(None).cast(pl.Float64).alias("spread"),
        pl.when(usable).then(pl.col("ask_depth_usd")).otherwise(None).cast(pl.Float64).alias("ask_depth_usd"),
        pl.when(usable).then(pl.col("ofi")).otherwise(None).cast(pl.Float64).alias("ofi"),
        pl.when(usable).then(pl.col("micro_minus_mid")).otherwise(None).cast(pl.Float64).alias("micro_minus_mid"),
    )
    return _attach(
        rows.select("_r", "token_key", "t_s"),
        part,
        ["token_key", "t_s"],
        ["spread", "ask_depth_usd", "ofi", "micro_minus_mid"],
    ).select("_r", "spread", "ask_depth_usd", "ofi", "micro_minus_mid")


# ---------------------------------------------------------------------------
# Public facade
# ---------------------------------------------------------------------------


def build_picture_month(
    events: pl.DataFrame,
    month: str,
    *,
    lag_s: int = C.ESPN_OBSERVATION_LAG_S,
    tokens: pl.DataFrame | None = None,
    spine: pl.DataFrame | None = None,
    match_events: pl.DataFrame | None = None,
    covered: pl.DataFrame | None = None,
    quotes_fn: Any = None,
    micro_fn: Any = None,
) -> pl.DataFrame:
    """PICTURE_SCHEMA rows for the events of ``month`` at each of C.PICTURE_DELAYS_S and kickoff.

    Keyword-only seams (defaults read the real data lazily, only when not injected):
    ``tokens`` TOKENS_SCHEMA; ``spine`` SPINE_SCHEMA (taker prints); ``match_events``
    MATCH_EVENTS_SCHEMA (default: ``load_match_events(lag_s=lag_s)``); ``covered`` [match_key];
    ``quotes_fn(queries[token_key, ts_s]) -> BOOK_QUOTE_SCHEMA`` in query order;
    ``micro_fn(queries[token_key, ts_s]) -> BOOK_MICRO_SCHEMA`` in query order.
    """

    ev = C.conform(events, C.SKILL_EVENT_SCHEMA).filter(pl.col("month") == month)
    if ev.height == 0:
        return C.empty_frame(C.PICTURE_SCHEMA)

    if tokens is None or spine is None:
        spine_frame = spine if spine is not None else S.load_spine(months=[month])
        spine = spine_frame
        if tokens is None:
            tokens = S.build_tokens(spine_frame)
    C.check_schema(tokens, C.TOKENS_SCHEMA)
    C.check_schema(spine, C.SPINE_SCHEMA)
    if quotes_fn is None:
        token_map = B.map_tokens(tokens)

        def quotes_fn(qq: pl.DataFrame) -> pl.DataFrame:
            # Quiet-book rule: keep snapshots up to BOOK_QUIET_MAX_S; book_state_expr classifies them.
            return B.quotes_asof(qq, token_map=token_map, max_age_s=C.BOOK_QUIET_MAX_S)

    if micro_fn is None:
        def micro_fn(qq: pl.DataFrame) -> pl.DataFrame:
            return B.book_micro_asof(qq, max_age_s=C.BOOK_QUIET_MAX_S)
    if match_events is None:
        match_events = ME.load_match_events(lag_s=lag_s)
    if covered is None:
        covered = ME.covered_matches()
    prints = spine.filter(pl.col("role") == "taker")

    # ---- events: token leg, YES counterpart, kickoff -------------------------------------
    tok = tokens.select("token_key", "leg", "token_symbol")
    yes = (
        tokens.filter(pl.col("token_symbol") == "YES")
        .select("match_key", "leg", pl.col("token_key").alias("yes_token_key"))
        .unique()
    )
    base = (
        ev.join(tok, on="token_key", how="left")
        .join(yes, on=["match_key", "leg"], how="left")
        .with_columns((pl.col("t0_s") + pl.col("secs_to_kickoff")).cast(pl.Int64).alias("kickoff_s"))
    )

    # ---- rows: event x delay (+ kickoff for pre-match events) -------------------------------
    cols = ["event_id", "match_key", "token_key", "leg", "token_symbol", "yes_token_key", "t0_s", "kickoff_s", "y", "phase"]
    parts = [
        base.select(*cols, pl.lit(label).alias("delay_label"), pl.lit(d, dtype=pl.Int64).alias("delay_s"),
                    pl.lit(order, dtype=pl.Int32).alias("_ord"))
        for order, (label, d) in enumerate(_DELAY_ORDER)
    ]
    kick = base.filter(
        (pl.col("phase") == "pre_match") & pl.col("secs_to_kickoff").is_not_null() & (pl.col("secs_to_kickoff") > 0)
    ).select(
        *cols,
        pl.lit(C.PICTURE_KICKOFF_LABEL).alias("delay_label"),
        pl.col("secs_to_kickoff").cast(pl.Int64).alias("delay_s"),
        pl.lit(_KICKOFF_ORDER, dtype=pl.Int32).alias("_ord"),
    )
    rows = pl.concat([*parts, kick]).with_columns((pl.col("t0_s") + pl.col("delay_s")).cast(pl.Int64).alias("t_s"))
    rows = rows.with_row_index("_r")

    # ---- prices on the YES leg, then the token scale ------------------------------------------
    pb = _yes_prices(
        rows.select("_r", "yes_token_key", (pl.col("t0_s") - 1).alias("qts"), pl.col("t0_s").alias("pts")),
        quotes_fn=quotes_fn,
        prints=spine,
    )
    rows = _attach(
        rows.with_columns((pl.col("t0_s") - 1).alias("qts"), pl.col("t0_s").alias("pts")),
        pb,
        ["yes_token_key", "qts", "pts"],
        ["yes_price", "yes_source", "yes_book_age_s"],
    ).rename({"yes_price": "yes_before", "yes_source": "_src_before", "yes_book_age_s": "_age_before"}).drop(
        "qts", "pts"
    )
    pa = _yes_prices(
        rows.select("_r", "yes_token_key", pl.col("t_s").alias("qts"), pl.col("t_s").alias("pts")),
        quotes_fn=quotes_fn,
        prints=spine,
    )
    rows = _attach(
        rows.with_columns(pl.col("t_s").alias("qts"), pl.col("t_s").alias("pts")),
        pa,
        ["yes_token_key", "qts", "pts"],
        ["yes_price", "yes_source", "yes_book_age_s"],
    ).rename({"yes_price": "yes_at", "yes_source": "price_source", "yes_book_age_s": "book_age_s"}).drop("qts", "pts")

    is_no = pl.col("token_symbol") == "NO"
    rows = rows.with_columns(
        pl.when(is_no).then(1.0 - pl.col("yes_before")).otherwise(pl.col("yes_before")).cast(pl.Float64).alias("price_before"),
        pl.when(is_no).then(1.0 - pl.col("yes_at")).otherwise(pl.col("yes_at")).cast(pl.Float64).alias("price_at"),
        pl.when(pl.col("yes_at").is_null()).then(pl.lit("none")).otherwise(pl.col("price_source"))
        .alias("price_source"),
    )

    # ---- leg prices and score at t0 -> fit (lambda_home, lambda_away) per (match, t0) ----------
    key_t0 = rows.select("match_key", "t0_s").unique(maintain_order=True).filter(pl.col("match_key").is_not_null())
    legs = S.match_leg_prices_asof(
        key_t0.select("match_key", pl.col("t0_s").alias("ts_s")),
        tokens=tokens,
        prints=spine,
        quotes_fn=quotes_fn,
    ).select("match_key", pl.col("ts_s").alias("t0_s"), "p_home", "p_draw", "p_away")
    state_keys = (
        pl.concat(
            [
                rows.select("match_key", (pl.col("t0_s") + 1).alias("ts_s")),
                rows.select("match_key", (pl.col("t_s") + 1).alias("ts_s")),
            ]
        )
        .filter(pl.col("match_key").is_not_null())
        .unique()
    )
    gds = _goal_diffs(state_keys, events=match_events, covered=covered)
    gd_map = {(m, t): g for m, t, g in gds.select("match_key", "ts_s", "goal_diff").iter_rows()}
    leg_map = {(m, t): (ph, pd, pa_) for m, t, ph, pd, pa_ in legs.select(
        "match_key", "t0_s", "p_home", "p_draw", "p_away").iter_rows()}
    fit_map: dict[tuple[str, int], tuple[float, float] | None] = {}
    for m, t0 in key_t0.iter_rows():
        ph, pd, pa_ = leg_map.get((m, t0), (None, None, None))
        fit_map[(m, t0)] = _fit(ph, pd, pa_, gd_map.get((m, t0 + 1)))

    # ---- fair values per row ---------------------------------------------------------------
    fair_cols: dict[str, list[Any]] = {k: [] for k in ("fair_before", "fair_at", "clock_drift", "news_jump")}
    for r in rows.select(
        "_r", "match_key", "t0_s", "t_s", "kickoff_s", "leg", "token_symbol"
    ).iter_rows(named=True):
        m, t0, ts = r["match_key"], r["t0_s"], r["t_s"]
        vals = _fair_row(
            fit_map.get((m, t0)),
            gd_map.get((m, t0 + 1)),
            gd_map.get((m, ts + 1)),
            t0,
            ts,
            r["kickoff_s"],
            r["leg"],
            r["token_symbol"],
        )
        for k, v in zip(fair_cols, vals):
            fair_cols[k].append(v)
    rows = rows.with_columns(
        [pl.Series(k, v, dtype=pl.Float64) for k, v in fair_cols.items()]
    )

    # ---- footprint: first taker print on the own token at or after t0 (inside the window) ------
    own = prints.select("token_key", "ts_s", "log_index", pl.col("price").alias("own_price")).sort(
        ["ts_s", "log_index"]
    )
    left = rows.select("_r", "token_key", "t0_s").sort("t0_s")
    first = left.join_asof(
        own.select("token_key", "ts_s", "own_price"),
        left_on="t0_s",
        right_on="ts_s",
        by="token_key",
        strategy="forward",
        check_sortedness=False,
    ).select("_r", pl.col("own_price"), pl.col("ts_s").alias("own_ts_s"))
    rows = rows.join(first, on="_r", how="left")
    rows = rows.with_columns(
        pl.when(pl.col("own_ts_s").is_not_null() & (pl.col("own_ts_s") <= pl.col("t_s")))
        .then(pl.col("own_price") - pl.col("price_before"))
        .otherwise(None)
        .cast(pl.Float64)
        .alias("_fp_raw")
    )

    move = pl.col("price_at") - pl.col("price_before")
    rows = rows.with_columns(
        move.cast(pl.Float64).alias("_move"),
    ).with_columns(
        pl.when(pl.col("_move").is_null() | pl.col("_fp_raw").is_null())
        .then(None)
        .when((pl.col("_move") == 0) | (pl.col("_fp_raw") * pl.col("_move") <= 0))
        .then(0.0)
        .otherwise(pl.col("_move").sign() * pl.min_horizontal(pl.col("_fp_raw").abs(), pl.col("_move").abs()))
        .cast(pl.Float64)
        .alias("footprint"),
    )
    rows = rows.with_columns(
        pl.when(
            pl.col("_move").is_null() | pl.col("clock_drift").is_null() | pl.col("news_jump").is_null()
            | pl.col("footprint").is_null()
        )
        .then(None)
        .otherwise(pl.col("_move") - pl.col("clock_drift") - pl.col("news_jump") - pl.col("footprint"))
        .cast(pl.Float64)
        .alias("residual")
    )

    # ---- condition at t_s, intensity, news ------------------------------------------------
    cond = _condition(rows, micro_fn=micro_fn, prints=prints)
    rows = rows.join(cond, on="_r", how="left")
    intensity = _intensity(rows, prints=prints)
    rows = rows.join(intensity, on="_r", how="left")
    news = _news_counts(rows, match_events=match_events, covered=covered)
    rows = rows.join(news, on="_r", how="left")
    rows = rows.with_columns(
        pl.when(pl.col("n_news_events").is_null()).then(None)
        .when(pl.col("n_news_events") > 0).then(pl.lit("news"))
        .when(pl.col("intensity_ratio") >= C.CROWD_INTENSITY_RATIO).then(pl.lit("crowd"))
        .otherwise(pl.lit("quiet")).alias("moment_type"),
    )

    out = rows.with_columns(
        (pl.col("y") - pl.col("price_at")).cast(pl.Float64).alias("gap_left"),
        (pl.col("fair_at") - pl.col("price_at")).cast(pl.Float64).alias("fair_gap"),
        pl.col("book_age_s").cast(pl.Float64),
    ).sort(["event_id", "_ord"])
    out = out.select(
        "event_id",
        "delay_label",
        "delay_s",
        "t_s",
        "price_before",
        "price_at",
        pl.col("price_source").fill_null("none"),
        "book_age_s",
        "fair_before",
        "fair_at",
        "clock_drift",
        "news_jump",
        "footprint",
        "residual",
        "gap_left",
        "fair_gap",
        "spread",
        "ask_depth_usd",
        "ofi",
        "micro_minus_mid",
        "intensity_ratio",
        "moment_type",
        "n_news_events",
    )
    return C.conform(out, C.PICTURE_SCHEMA)
