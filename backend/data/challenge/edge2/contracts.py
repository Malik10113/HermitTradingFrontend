"""Frozen contracts for the C3 v2 edge-power study ("edge2").

Owner decisions (2026-12-19): 2025 kickoff months only (training may start 2024-10), no holdout
reveal; expanding window with >= 3 training months; BH q = 0.10, >= 10 matches per cell, stable
= >= 3 qualifying months with >= 2/3 the same sign; fees 1x only (0.05 * p * (1 - p)).

Sign convention: every edge is per share, net of the 1x fee, from the buyer's side:
``edge = outcome - price - fee``. Positive means the buyer gained in simulation. Nothing here is a
profit claim. Frames are polars; timestamps are tz-aware UTC.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

import numpy as np
import polars as pl

VERSION = "challenge.edge2.v1"
MIN_MONTH = "2024-08"
MAX_MONTH = "2025-12"  # owner: no 2026 month may be loaded or scored by this study
FEE_RATE = 0.05
PRICE_EDGES: tuple[float, ...] = (0.05, 0.15, 0.25, 0.35, 0.5, 0.65, 0.75, 0.85, 0.95)
PRE_MINUTES_EDGES: tuple[float, ...] = (0.0, 15.0, 60.0, 360.0, 1440.0, math.inf)
INPLAY_MINUTES_EDGES: tuple[float, ...] = (0.0, 30.0, 60.0, math.inf)
HORIZONS_MIN: tuple[int, ...] = (2, 5, 10)
REF_WINDOW_S = 300  # a reference trade must lie in (t + h - 300 s, t + h]
SNAPSHOT_STEP_MIN = 1
FDR_Q = 0.10
MIN_MATCHES = 10
STABLE_MIN_MONTHS = 3
STABLE_SHARE = 2.0 / 3.0
MIN_TRAIN_MONTHS = 3
SEED = 20261219

_TS = pl.Datetime("us", "UTC")

ENTRY_SCHEMA: dict[str, pl.DataType] = {
    "match_key": pl.Utf8, "condition_id": pl.Utf8, "token": pl.Utf8, "leg": pl.Utf8, "league": pl.Utf8,
    "ts": _TS, "month": pl.Utf8,  # month = KICKOFF month, "YYYY-MM"
    "phase": pl.Utf8,  # "pre_match" | "in_play"
    "minute": pl.Float64,  # (ts - actual kickoff) in minutes; negative pre-match
    "price": pl.Float64, "outcome": pl.Float64, "fee": pl.Float64,
    "kickoff_price": pl.Float64,  # token price of the last trade <= kickoff; null if none
    "ref_price_2": pl.Float64, "ref_price_5": pl.Float64, "ref_price_10": pl.Float64,  # see REF_WINDOW_S
    "home_score": pl.Int64, "away_score": pl.Int64,  # score visible at ts; null without events
    "price_band": pl.Utf8, "timing": pl.Utf8,  # from common.assign_cells
    # Round 3 (order flow). Both use taker prints of the same condition, both tokens, kept rows only.
    # ofi_30: (signed USD flow over (ts - 1800 s, ts), positive = into the entry's token) / (total USD
    #   over that window); null when that USD total is 0. Own row and same-second prints are excluded.
    # trend_60: entry-token price at the last print strictly before ts, minus the entry-token price at
    #   the last print at or before ts - 3600 s; null if either is missing.
    "ofi_30": pl.Float64, "trend_60": pl.Float64,
}
TOKEN_SCHEMA: dict[str, pl.DataType] = {
    "match_key": pl.Utf8, "condition_id": pl.Utf8, "token": pl.Utf8, "leg": pl.Utf8, "league": pl.Utf8,
    "month": pl.Utf8, "kickoff_price": pl.Float64, "outcome": pl.Float64,
}
SNAPSHOT_SCHEMA: dict[str, pl.DataType] = {
    "match_key": pl.Utf8, "condition_id": pl.Utf8, "token": pl.Utf8, "leg": pl.Utf8, "month": pl.Utf8,
    "minute": pl.Float64,  # kickoff + k * SNAPSHOT_STEP_MIN, strictly before actual end
    "price": pl.Float64,  # last trade in the prior REF_WINDOW_S; rows without one are dropped
    "outcome": pl.Float64, "home_score": pl.Int64, "away_score": pl.Int64,
}
EVENT_SCHEMA: dict[str, pl.DataType] = {
    "match_key": pl.Utf8, "event_ts_s": pl.Int64,
    "minute": pl.Float64,  # (wallclock - actual kickoff) / 60
    # "goal" | "red_card" | "penalty" | "var" | "kickoff" | "halftime" | "second_half".
    # Every covered match has exactly one "kickoff" row (minute 0, score 0-0, is_home null); a match
    # with no rows is uncovered (scores stay null). "halftime"/"second_half" carry the running score.
    "kind": pl.Utf8,
    "is_home": pl.Boolean, "home_score": pl.Int64, "away_score": pl.Int64,  # running score after the event
}
OUTSIDE_SCHEMA: dict[str, pl.DataType] = {  # outside closes mapped to Polymarket matches
    "match_key": pl.Utf8, "source": pl.Utf8,  # "pinnacle" | "betfair_exchange"
    "odds_home": pl.Float64, "odds_draw": pl.Float64, "odds_away": pl.Float64,  # decimal closing odds
    "stale": pl.Boolean,  # pinnacle rows dated >= 2025-07-23 are stale (football-data warning)
    "kickoff_date": pl.Date,
}
OUTSIDE_HISTORY_SCHEMA: dict[str, pl.DataType] = {  # every outside row, mapped or not
    "league": pl.Utf8, "season": pl.Utf8, "kickoff_date": pl.Date, "source": pl.Utf8,
    "odds_home": pl.Float64, "odds_draw": pl.Float64, "odds_away": pl.Float64,
    "result": pl.Utf8,  # "H" | "D" | "A"
    "stale": pl.Boolean,
}
ESTIMATE_SCHEMA: dict[str, pl.DataType] = {
    "method": pl.Utf8, "estimand": pl.Utf8, "price_band": pl.Utf8, "timing": pl.Utf8,
    "n_entries": pl.Int64, "n_matches": pl.Int64,
    "edge": pl.Float64, "se": pl.Float64, "ci_lo": pl.Float64, "ci_hi": pl.Float64,
    "p_value": pl.Float64,  # one-sided, H0: edge <= 0
    "clv": pl.Float64, "calib": pl.Float64,  # decomposition parts when the method has them, else null
    "note": pl.Utf8,
}


class Calibrator(Protocol):
    """A fitted map from a market price to an outcome probability."""

    kind: str

    def predict(self, p: np.ndarray) -> np.ndarray: ...

    def bias(self, p: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """(predict(p) - p, standard error of that difference; match-clustered)."""
        ...


# (prices, outcomes, cluster keys) -> fitted Calibrator
CalibratorFactory = Callable[[np.ndarray, np.ndarray, np.ndarray], Calibrator]


def _months_of(frame: pl.DataFrame | None) -> set[str]:
    if frame is None or "month" not in frame.columns:
        return set()
    return set(frame["month"].drop_nulls().unique().to_list())


@dataclass(frozen=True)
class Inputs:
    entries: pl.DataFrame
    tokens: pl.DataFrame
    snapshots: pl.DataFrame
    events: pl.DataFrame | None = None
    outside: pl.DataFrame | None = None
    outside_history: pl.DataFrame | None = None

    def months(self) -> list[str]:
        return sorted(_months_of(self.entries) | _months_of(self.tokens) | _months_of(self.snapshots))

    def restrict(self, months: set[str] | frozenset[str]) -> "Inputs":
        """Rows whose kickoff month is in ``months``; events/outside follow their match keys.
        ``outside_history`` is not cut here; use :meth:`history_before`."""
        months = set(months)
        tok = self.tokens.filter(pl.col("month").is_in(sorted(months)))
        keys = sorted(set(tok["match_key"].to_list()))

        def by_key(frame: pl.DataFrame | None) -> pl.DataFrame | None:
            return None if frame is None else frame.filter(pl.col("match_key").is_in(keys))

        return Inputs(
            entries=self.entries.filter(pl.col("month").is_in(sorted(months))),
            tokens=tok,
            snapshots=self.snapshots.filter(pl.col("month").is_in(sorted(months))),
            events=by_key(self.events),
            outside=by_key(self.outside),
            outside_history=self.outside_history,
        )

    def history_before(self, month: str) -> pl.DataFrame | None:
        """Outside history with kickoff strictly before the first day of ``month``."""
        if self.outside_history is None:
            return None
        y, m = (int(x) for x in month.split("-"))
        import datetime as _dt

        return self.outside_history.filter(pl.col("kickoff_date") < _dt.date(y, m, 1))


@dataclass(frozen=True)
class MethodSpec:
    """One estimator. ``fit`` sees training months only; ``estimate`` returns ESTIMATE_SCHEMA rows
    for the test months. ``cfg`` keys used across methods: ``calibrator`` (CalibratorFactory),
    ``horizon_min`` (int), ``outside_source`` (str), ``weight`` ("match" | "fill", default
    "match"). The runner always sets ``test_month`` ("YYYY-MM") before calling ``fit``."""

    name: str
    phase: str  # "pre_match" | "in_play" | "both"
    fit: Callable[[Inputs, dict[str, Any]], Any]
    estimate: Callable[[Any, Inputs, dict[str, Any]], pl.DataFrame]
    needs: tuple[str, ...] = field(default=())  # subset of ("events", "outside", "outside_history")
