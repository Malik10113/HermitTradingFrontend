"""Decision grid (atom A8, plan §8.1): base 60 s grid plus dense windows.

Frozen signatures; see ``contracts.py``.

Design notes
------------
* Triggers are match-level (``TRIGGER_SCHEMA``); the grid applies them only to
  their own match.
* The step at instant ``t`` depends only on triggers with ``trigger_ts_s < t``
  (fine window ``[t-60, t)``, coarse window ``[t-300, t-60)``), so the walk is
  causal and deterministic.
* Per match the walk is a plain loop over *instants* (never over seconds).  The
  per-second step table over ``[t0, end)`` is built with numpy cumulative sums,
  so a trigger costs O(1) regardless of how many triggers a match has.
* Price-move prints are compared after rounding the absolute difference to 9
  decimals.  Prices live on a 0.001-0.01 tick grid, so a move of exactly the
  threshold (e.g. 0.52 -> 0.55) fires under ``>=`` instead of depending on binary
  floating-point noise.
"""

from __future__ import annotations

import numpy as np
import polars as pl

from backend.data.copy_trade.edge import contracts as C

BUILDER_VERSION = "edge.grid.v1"

_PRICE_MOVE_DECIMALS = 9


def kickoff_triggers(matches: pl.DataFrame) -> pl.DataFrame:
    """TRIGGER rows at observed kickoff_s."""

    out = (
        matches.filter(pl.col("kickoff_s").is_not_null())
        .select(
            pl.col("match_key"),
            pl.col("kickoff_s").cast(pl.Int64).alias("trigger_ts_s"),
            pl.lit("kickoff", dtype=pl.Utf8).alias("kind"),
        )
        .sort(["match_key", "trigger_ts_s"])
    )
    return C.conform(out, C.TRIGGER_SCHEMA)


def price_move_triggers(spine: pl.DataFrame, *, threshold: float = C.PRICE_MOVE_TRIGGER_ABS, window_s: int = C.PRICE_MOVE_WINDOW_S) -> pl.DataFrame:
    """TRIGGER rows (kind 'price_move', match level) at the print ts where the token's last taker print
    differs by >= threshold from the last print at or before ts - window_s.  Data <= trigger ts only."""

    if threshold < 0:
        raise ValueError(f"threshold must be >= 0: {threshold}")
    if window_s < 0:
        raise ValueError(f"window_s must be >= 0: {window_s}")

    # One print per fill: taker rows only.  Both the print and its reference come
    # from taker prints, so the maker mirror of each fill never contributes.
    prints = (
        spine.filter(
            (pl.col("role") == "taker") & pl.col("price").is_not_null() & pl.col("ts_s").is_not_null()
        )
        .select(
            pl.col("token_key"),
            pl.col("match_key"),
            pl.col("ts_s").cast(pl.Int64),
            pl.col("log_index").cast(pl.Int64),
            pl.col("price").cast(pl.Float64),
        )
        .sort(["ts_s", "log_index"])
    )
    reference = prints.select(
        pl.col("token_key"),
        pl.col("ts_s").alias("_ref_ts"),
        pl.col("price").alias("_ref_price"),
    )
    # Backward as-of on the key ts - window_s: the latest reference print with
    # ts' <= ts - window_s (exact matches allowed).  Ties at one timestamp resolve
    # to the last print in (ts_s, log_index) order, since the right side is sorted
    # the same way.
    left = prints.with_columns((pl.col("ts_s") - window_s).alias("_q")).sort("_q")
    joined = left.join_asof(
        reference,
        left_on="_q",
        right_on="_ref_ts",
        by="token_key",
        strategy="backward",
        # Both sides are sorted explicitly above; polars cannot verify sortedness with `by`.
        check_sortedness=False,
    )
    moved = (
        joined.filter(pl.col("_ref_price").is_not_null())
        .filter(
            (pl.col("price") - pl.col("_ref_price")).abs().round(_PRICE_MOVE_DECIMALS)
            >= round(float(threshold), _PRICE_MOVE_DECIMALS)
        )
        .select(
            pl.col("match_key"),
            pl.col("ts_s").alias("trigger_ts_s"),
            pl.lit("price_move", dtype=pl.Utf8).alias("kind"),
        )
        .unique(subset=["match_key", "trigger_ts_s"], keep="any", maintain_order=True)
        .sort(["match_key", "trigger_ts_s"])
    )
    return C.conform(moved, C.TRIGGER_SCHEMA)


def _instants(t0: int, end: int, trig_ts: np.ndarray, dense: bool) -> tuple[np.ndarray, np.ndarray]:
    """Instants ``t`` in ``[t0, end)`` and the step taken at each, per §8.1.

    ``trig_ts`` must be sorted ascending (one match's triggers).  Returns
    ``(instants, steps)`` as int64 arrays.
    """

    base_step = C.GRID_BASE_STEP_S
    if t0 >= end:
        empty = np.zeros(0, dtype=np.int64)
        return empty, empty
    if not dense or trig_ts.size == 0:
        inst = np.arange(t0, end, base_step, dtype=np.int64)
        return inst, np.full(inst.size, base_step, dtype=np.int64)

    fine = C.DENSE_FINE_SPAN_S
    coarse = C.DENSE_COARSE_SPAN_S
    # Only triggers in [t0 - fine - coarse, end) can influence an instant in [t0, end).
    offset = t0 - (fine + coarse)
    span = end - offset
    relevant = trig_ts[(trig_ts >= offset) & (trig_ts < end)]
    # cum[k] = number of triggers with ts < offset + k.
    counts = np.bincount(relevant - offset + 1, minlength=span + 1).astype(np.int64)
    cum = np.cumsum(counts)

    grid_t = np.arange(t0, end, dtype=np.int64)
    idx = grid_t - offset
    n_fine = cum[idx] - cum[idx - fine]                 # triggers in [t-60, t)
    n_coarse = cum[idx - fine] - cum[idx - fine - coarse]  # triggers in [t-300, t-60)
    step_table = np.where(
        n_fine > 0,
        C.DENSE_FINE_STEP_S,
        np.where(n_coarse > 0, C.DENSE_COARSE_STEP_S, base_step),
    ).astype(np.int64)

    # Causal walk over instants only: next = t + step(t).
    steps_list = step_table.tolist()
    visited: list[int] = []
    append = visited.append
    t = t0
    while t < end:
        append(t)
        t += steps_list[t - t0]
    inst = np.asarray(visited, dtype=np.int64)
    return inst, step_table[inst - t0]


def build_grid(tokens: pl.DataFrame, matches: pl.DataFrame, triggers: pl.DataFrame, *, dense: bool = True, start_before_s: int = C.PREMATCH_GRID_START_S) -> pl.DataFrame:
    """GRID_SCHEMA.  Per match with observed kickoff: instants from kickoff_s - start_before_s while
    ts < end_s.  Step at instant t = 1 if a trigger lies in [t-60, t), else 5 if one lies in
    [t-300, t-60), else 60 (when dense; otherwise always 60); next = t + step.  Every token of the
    match gets the same instants; weight = step/60; trigger_kind = kind of the latest trigger
    governing a dense step.  Matches without lifecycle are excluded."""

    if start_before_s < 0:
        raise ValueError(f"start_before_s must be >= 0: {start_before_s}")

    obs = (
        matches.filter(
            (pl.col("lifecycle_status") == "observed")
            & pl.col("kickoff_s").is_not_null()
            & pl.col("end_s").is_not_null()
        )
        .select(
            pl.col("match_key"),
            pl.col("kickoff_s").cast(pl.Int64),
            pl.col("end_s").cast(pl.Int64),
            pl.col("month"),
        )
        .sort("match_key")
    )
    if obs["match_key"].is_duplicated().any():
        raise ValueError("matches must be unique per match_key")
    if obs.height == 0:
        return C.empty_frame(C.GRID_SCHEMA)

    observed_keys = set(obs["match_key"].to_list())
    trig = (
        triggers.select(
            pl.col("match_key"),
            pl.col("trigger_ts_s").cast(pl.Int64),
            pl.col("kind").cast(pl.Utf8),
        )
        .filter(pl.col("match_key").is_in(list(observed_keys)) & pl.col("trigger_ts_s").is_not_null())
        .sort(["match_key", "trigger_ts_s", "kind"])
    )
    grouped = trig.group_by("match_key", maintain_order=True).agg(
        pl.col("trigger_ts_s").alias("_ts"), pl.col("kind").alias("_kind")
    )
    trig_map: dict[str, tuple[np.ndarray, np.ndarray]] = {
        mk: (np.asarray(ts, dtype=np.int64), np.asarray(kd, dtype=object))
        for mk, ts, kd in grouped.iter_rows()
    }
    empty_ts = np.zeros(0, dtype=np.int64)
    empty_kind = np.zeros(0, dtype=object)

    mk_parts: list[str] = []
    kick_parts: list[int] = []
    month_parts: list[str] = []
    ts_parts: list[np.ndarray] = []
    step_parts: list[np.ndarray] = []
    kind_parts: list[np.ndarray] = []

    for mk, kickoff, end, month in obs.iter_rows():
        ts_arr, kind_arr = trig_map.get(mk, (empty_ts, empty_kind))
        use_dense = dense and ts_arr.size > 0
        inst, steps = _instants(int(kickoff) - start_before_s, int(end), ts_arr if use_dense else empty_ts, use_dense)
        if inst.size == 0:
            continue
        kinds = np.full(inst.size, None, dtype=object)
        if use_dense:
            dense_rows = steps < C.GRID_BASE_STEP_S
            # Latest trigger strictly before t.  For a dense step this trigger is the
            # governing one: a step of 1 or 5 means no trigger lies in the later window.
            pos = np.searchsorted(ts_arr, inst, side="left") - 1
            picked = kind_arr[np.clip(pos, 0, None)]
            kinds = np.where(dense_rows, picked, None).astype(object)
        mk_parts.append(mk)
        kick_parts.append(int(kickoff))
        month_parts.append(month)
        ts_parts.append(inst)
        step_parts.append(steps)
        kind_parts.append(kinds)

    if not ts_parts:
        return C.empty_frame(C.GRID_SCHEMA)

    counts = [part.size for part in ts_parts]
    inst_frame = pl.DataFrame(
        {
            "match_key": np.repeat(np.asarray(mk_parts, dtype=object), counts).tolist(),
            "kickoff_s": np.repeat(np.asarray(kick_parts, dtype=np.int64), counts),
            "month": np.repeat(np.asarray(month_parts, dtype=object), counts).tolist(),
            "ts_s": np.concatenate(ts_parts),
            "step_s": np.concatenate(step_parts),
            "trigger_kind": np.concatenate(kind_parts).tolist(),
        },
        schema={
            "match_key": pl.Utf8,
            "kickoff_s": pl.Int64,
            "month": pl.Utf8,
            "ts_s": pl.Int64,
            "step_s": pl.Int64,
            "trigger_kind": pl.Utf8,
        },
    )

    token_rows = tokens.select(pl.col("token_key"), pl.col("match_key")).unique()
    out = (
        token_rows.join(inst_frame, on="match_key", how="inner")
        .with_columns(
            pl.col("step_s").cast(pl.Int32),
            (pl.col("step_s").cast(pl.Float64) / C.GRID_BASE_STEP_S).alias("weight"),
            (pl.col("step_s") < C.GRID_BASE_STEP_S).alias("dense"),
            pl.when(pl.col("ts_s") < pl.col("kickoff_s"))
            .then(pl.lit("pre_match", dtype=pl.Utf8))
            .otherwise(pl.lit("in_play", dtype=pl.Utf8))
            .alias("phase"),
        )
        .sort(["match_key", "token_key", "ts_s"])
    )
    return C.conform(out, C.GRID_SCHEMA)
