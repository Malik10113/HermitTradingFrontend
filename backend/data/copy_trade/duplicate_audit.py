"""Duplicate-position skip audit for the copy-trade feasibility engine.

The feasibility run reports duplicate-position skips as a single counter.  This
module is a read-only companion: it replays the engine's signal order and its
permanent ``(wallet, token_id)`` ``seen`` set, then splits that counter into

* the *first* fill for a key (the rows the engine actually opened), and
* every later signal the engine skipped as a duplicate.

Each skip is labelled with the state of the position it collided with, and the
skips are joined to the event panel so their forward markout can be compared
with the filled first buys.  The one-position-per-token rule is **not** changed
here: this module only describes what the rule does.

The engine adds a key to ``seen`` only when a position actually opens
(``backend/data/copy_trade/model.py:871``), and it never removes a key, so a
key can fill at most once.  Deciding *which* signal filled needs the print walk,
which this module must not re-implement.  Callers therefore pass the engine's
fill decisions two ways:

* a boolean ``filled`` column on the signal frame (the runner derives it from
  ``model.simulate_fills`` trades, see ``scripts/copy_trade_duplicate_audit.py``);
* or, when that column is absent, the documented assumption that the first
  signal of each key fills.  That assumption is exact only when no signal is
  capped or missed by the print walk; ``engine_counters`` is the check that
  makes a wrong assumption loud instead of silent.

Pure functions only: no I/O, no clock, no randomness, no order placement.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, Final

import polars as pl

SCHEMA: Final[str] = "copy_trade_duplicate_audit_v1"

#: Artifact schema label written by the runner.
AUDIT_SCHEMA: Final[str] = SCHEMA

#: Frozen column order of one audit row.  Markout and quality columns are
#: appended by :func:`attach_markouts`.
SKIP_COLUMNS: Final[tuple[str, ...]] = (
    "wallet",
    "token_id",
    "condition_id",
    "timestamp",
    "exec_price",
    "shares",
    "cost_usd",
    "cohort",
    "delay_seconds",
    "outcome",
    "position_state_at_skip",
    "opposite_token_open",
    "is_true_duplicate",
    "is_reentry",
    "skip_reason",
)

#: The engine's ``_finalise_signals`` sort key (model.py:350-361), reused so the
#: replay walks signals in exactly the engine's order.
SIGNAL_SORT_KEYS: Final[tuple[str, ...]] = (
    "timestamp",
    "wallet",
    "condition_id",
    "token_symbol",
    "decision_month",
    "signal_price",
    "signal_cost_usd",
    "window_end",
)

#: Columns a signal frame must carry.
SIGNAL_REQUIRED_COLUMNS: Final[tuple[str, ...]] = (
    "wallet",
    "token_id",
    "condition_id",
    "timestamp",
    "signal_price",
    "signal_cost_usd",
)

#: Columns the panel must carry for :func:`attach_markouts`.
PANEL_MARKOUT_COLUMNS: Final[tuple[str, ...]] = (
    "wallet",
    "token_id",
    "timestamp",
    "exec_price",
    "cost_usd",
)

JOIN_KEYS: Final[tuple[str, ...]] = (
    "wallet",
    "token_id",
    "timestamp",
    "exec_price",
    "cost_usd",
)

OUTCOME_FILLED: Final[str] = "filled_first"
OUTCOME_SKIPPED: Final[str] = "skipped_duplicate"

AUDIT_DTYPE: Final[dict[str, Any]] = {
    "wallet": pl.String,
    "token_id": pl.Int32,
    "condition_id": pl.String,
    "timestamp": pl.Int64,
    "exec_price": pl.Float64,
    "shares": pl.Float64,
    "cost_usd": pl.Float64,
    "cohort": pl.String,
    "delay_seconds": pl.Int64,
    "outcome": pl.String,
    "position_state_at_skip": pl.String,
    "opposite_token_open": pl.Boolean,
    "is_true_duplicate": pl.Boolean,
    "is_reentry": pl.Boolean,
    "skip_reason": pl.String,
}


def _require(frame: pl.DataFrame, columns: Sequence[str], *, what: str) -> None:
    missing = sorted(set(columns) - set(frame.columns))
    if missing:
        raise ValueError(f"{what} is missing columns: {missing}")


def _round(value: float | None, digits: int = 6) -> float | None:
    return None if value is None else round(float(value), digits)


def _position_state(
    exit_by_key: Mapping[tuple[str, int], int] | None,
    key: tuple[str, int],
    signal_ts: int,
) -> str:
    """State of the colliding position when the skipped signal arrived.

    ``exit_by_key`` absent means the caller has no exit information, which is
    reported as ``unknown`` rather than guessed.  A key with no recorded exit is
    still open, so it is ``open``.
    """

    if exit_by_key is None:
        return "unknown"
    exit_ts = exit_by_key.get(key)
    if exit_ts is None:
        return "open"
    return "closed" if int(exit_ts) <= int(signal_ts) else "open"


def classify_signals(
    signals: pl.DataFrame,
    *,
    engine_counters: Mapping[str, int] | None = None,
    exit_by_key: Mapping[tuple[str, int], int] | None = None,
) -> pl.DataFrame:
    """Split engine signals into filled first buys and duplicate skips.

    One row is emitted per duplicate skip and per filled first buy; capped,
    missed and otherwise unopened signals produce no row.  When
    ``engine_counters`` is supplied the replay must agree with the engine's
    ``duplicate_position`` and ``filled`` counters, otherwise ``ValueError`` is
    raised: a disagreement is a failed audit, never a silent pass.
    """

    _require(signals, SIGNAL_REQUIRED_COLUMNS, what="signal frame")
    if signals.height == 0:
        frame = pl.DataFrame(schema=AUDIT_DTYPE)
        if engine_counters is not None:
            _assert_counters(frame, engine_counters)
        return frame

    ordered = signals.sort(
        [key for key in SIGNAL_SORT_KEYS if key in signals.columns],
        maintain_order=True,
    )
    has_filled = "filled" in ordered.columns
    has_cohort = "cohort" in ordered.columns
    has_delay = "delay_seconds" in ordered.columns
    has_month = "decision_month" in ordered.columns
    has_fill_prices = all(
        column in ordered.columns for column in ("exec_price", "shares", "cost_usd")
    )
    if has_filled and ordered["filled"].null_count() > 0:
        raise ValueError("signal frame 'filled' column must not contain nulls")

    seen: set[tuple[str, int]] = set()
    filled_ts: dict[tuple[str, int], int] = {}
    rows: list[dict[str, Any]] = []
    duplicate_count = 0
    filled_count = 0

    def opposite_token_open(wallet: str, token_id: int, signal_ts: int) -> bool:
        opposite = (wallet, int(token_id) ^ 1)
        opened_at = filled_ts.get(opposite)
        if opened_at is None or opened_at > signal_ts:
            return False
        if exit_by_key is None:
            return True
        opposite_exit = exit_by_key.get(opposite)
        return opposite_exit is None or int(opposite_exit) > signal_ts

    for row in ordered.iter_rows(named=True):
        wallet = str(row["wallet"])
        token_id = int(row["token_id"])
        key = (wallet, token_id)
        signal_ts = int(row["timestamp"])
        signal_price = float(row["signal_price"])
        signal_cost = float(row["signal_cost_usd"])
        if has_cohort:
            cohort = str(row["cohort"])
        elif has_month:
            cohort = "B" if str(row["decision_month"]) == "all" else "A"
        else:
            cohort = "unknown"
        delay_seconds = int(row["delay_seconds"]) if has_delay else None

        is_fill = bool(row["filled"]) if has_filled else key not in seen

        if key in seen:
            duplicate_count += 1
            state = _position_state(exit_by_key, key, signal_ts)
            rows.append(
                {
                    "wallet": wallet,
                    "token_id": token_id,
                    "condition_id": str(row["condition_id"]),
                    "timestamp": signal_ts,
                    # A skip has no fill: the signal's own price and notional are
                    # shown, and shares stay null rather than invented.
                    "exec_price": signal_price,
                    "shares": None,
                    "cost_usd": signal_cost,
                    "cohort": cohort,
                    "delay_seconds": delay_seconds,
                    "outcome": OUTCOME_SKIPPED,
                    "position_state_at_skip": state,
                    "opposite_token_open": opposite_token_open(
                        wallet, token_id, signal_ts
                    ),
                    "is_true_duplicate": state == "open",
                    "is_reentry": state == "closed",
                    "skip_reason": "duplicate_position",
                }
            )
            continue

        if not is_fill:
            # Capped, missed or otherwise unopened: it never entered ``seen``.
            continue

        filled_count += 1
        seen.add(key)
        filled_ts[key] = signal_ts
        if has_fill_prices:
            exec_price = float(row["exec_price"])
            shares = float(row["shares"])
            cost_usd = float(row["cost_usd"])
        else:
            exec_price = signal_price
            shares = signal_cost / signal_price if signal_price > 0 else None
            cost_usd = signal_cost
        rows.append(
            {
                "wallet": wallet,
                "token_id": token_id,
                "condition_id": str(row["condition_id"]),
                "timestamp": signal_ts,
                "exec_price": exec_price,
                "shares": shares,
                "cost_usd": cost_usd,
                "cohort": cohort,
                "delay_seconds": delay_seconds,
                "outcome": OUTCOME_FILLED,
                "position_state_at_skip": None,
                "opposite_token_open": opposite_token_open(
                    wallet, token_id, signal_ts
                ),
                "is_true_duplicate": False,
                "is_reentry": False,
                "skip_reason": "first_fill",
            }
        )

    frame = pl.DataFrame(rows, schema=AUDIT_DTYPE)
    if engine_counters is not None:
        _assert_counters(frame, engine_counters, duplicate_count, filled_count)
    return frame


def _assert_counters(
    frame: pl.DataFrame,
    counters: Mapping[str, int],
    duplicate_count: int | None = None,
    filled_count: int | None = None,
) -> None:
    if duplicate_count is None:
        duplicate_count = frame.filter(pl.col("outcome") == OUTCOME_SKIPPED).height
    if filled_count is None:
        filled_count = frame.filter(pl.col("outcome") == OUTCOME_FILLED).height
    expected = {
        "duplicate_position": int(counters.get("duplicate_position", 0)),
        "filled": int(counters.get("filled", 0)),
    }
    actual = {
        "duplicate_position": int(duplicate_count),
        "filled": int(filled_count),
    }
    if actual != expected:
        raise ValueError(
            "duplicate audit disagrees with the engine counters: "
            f"replay={actual} engine={expected}"
        )


def attach_markouts(
    skips: pl.DataFrame,
    panel: pl.DataFrame,
    *,
    horizons: tuple[str, ...] = ("5s", "15s", "30s", "300s"),
) -> pl.DataFrame:
    """Left-join forward markouts from the event panel onto audit rows.

    The panel key ``(wallet, token_id, timestamp)`` is not unique, so a row can
    match zero, one or many panel rows.  Those cases are reported as
    ``match_quality`` ``null`` / ``exact`` / ``ambiguous``; an ambiguous or
    missing markout stays null and is never imputed.
    """

    if not horizons:
        raise ValueError("horizons must not be empty")
    markout_columns = tuple(f"markout_bp_{horizon}" for horizon in horizons)
    _require(skips, JOIN_KEYS, what="audit frame")
    _require(panel, JOIN_KEYS + markout_columns, what="panel frame")

    key_frame = list(JOIN_KEYS)
    matches = (
        panel.select([*key_frame, *markout_columns])
        .with_columns(pl.len().over(key_frame).alias("_panel_matches"))
        .with_columns(
            [
                pl.when(pl.col("_panel_matches") == 1)
                .then(pl.col(column))
                .otherwise(None)
                .alias(column)
                for column in markout_columns
            ]
        )
        .unique(subset=key_frame, keep="first", maintain_order=True)
    )

    joined = skips.join(matches, on=key_frame, how="left").with_columns(
        pl.col("_panel_matches").fill_null(0).cast(pl.Int64).alias("panel_matches")
    )
    joined = joined.with_columns(
        pl.when(pl.col("panel_matches") == 0)
        .then(pl.lit("null"))
        .when(pl.col("panel_matches") == 1)
        .then(pl.lit("exact"))
        .otherwise(pl.lit("ambiguous"))
        .alias("match_quality")
    )
    return joined.select(
        [
            *SKIP_COLUMNS,
            *markout_columns,
            "panel_matches",
            "match_quality",
        ]
    )


def audit_summary(skips_with_markouts: pl.DataFrame) -> dict[str, object]:
    """Counts by outcome/state and notional-weighted markouts, filled vs skipped.

    Weighted means use ``cost_usd`` as the weight and ``math.fsum`` over a
    deterministically sorted frame, so equal inputs give byte-equal outputs.
    Rows with a null markout are excluded from that horizon's mean and their
    count is reported; nothing is imputed.
    """

    frame = skips_with_markouts
    if frame.height == 0:
        return {
            "n_rows": 0,
            "n_filled_first": 0,
            "n_skipped": 0,
            "n_true_duplicate": 0,
            "n_reentry": 0,
            "n_unknown_state": 0,
            "n_opposite_token_open": 0,
            "by_outcome": {},
            "by_position_state": {},
            "match_quality": {},
            "n_ambiguous_keys": 0,
            "notional_usd": {},
            "markouts": {},
        }

    markout_columns = sorted(
        column
        for column in frame.columns
        if column.startswith("markout_bp_")
    )
    ordered = frame.sort(
        ["timestamp", "wallet", "token_id", "outcome"], maintain_order=True
    )

    def counts(column: str) -> dict[str, int]:
        grouped = ordered.group_by(column).len(name="n").sort(column)
        return {
            str(row[column]): int(row["n"])
            for row in grouped.iter_rows(named=True)
            if row[column] is not None
        }

    def weighted_mean(rows: Sequence[Mapping[str, Any]], column: str) -> dict[str, Any]:
        pairs = [
            (float(row["cost_usd"]), float(row[column]))
            for row in rows
            if row[column] is not None
            and row["cost_usd"] is not None
            and math.isfinite(float(row[column]))
            and float(row["cost_usd"]) > 0
        ]
        total = math.fsum(weight for weight, _ in pairs)
        if not pairs or total <= 0:
            return {"mean_bp": None, "notional_usd": _round(total), "n": len(pairs)}
        value = math.fsum(weight * mark for weight, mark in pairs) / total
        return {
            "mean_bp": _round(value),
            "notional_usd": _round(total),
            "n": len(pairs),
        }

    rows = list(ordered.iter_rows(named=True))
    by_outcome: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_outcome.setdefault(str(row["outcome"]), []).append(row)

    markouts: dict[str, dict[str, dict[str, Any]]] = {}
    notional: dict[str, float | None] = {}
    for outcome in sorted(by_outcome):
        cohort_rows = by_outcome[outcome]
        markouts[outcome] = {
            column: weighted_mean(cohort_rows, column) for column in markout_columns
        }
        notional[outcome] = _round(
            math.fsum(
                float(row["cost_usd"])
                for row in cohort_rows
                if row["cost_usd"] is not None
            )
        )

    ambiguous = ordered.filter(pl.col("match_quality") == "ambiguous")
    ambiguous_keys = (
        ambiguous.select(["wallet", "token_id", "timestamp"]).unique().height
        if ambiguous.height
        else 0
    )

    state = counts("position_state_at_skip")
    return {
        "n_rows": ordered.height,
        "n_filled_first": int(
            ordered.filter(pl.col("outcome") == OUTCOME_FILLED).height
        ),
        "n_skipped": int(
            ordered.filter(pl.col("outcome") == OUTCOME_SKIPPED).height
        ),
        "n_true_duplicate": int(ordered["is_true_duplicate"].sum()),
        "n_reentry": int(ordered["is_reentry"].sum()),
        "n_unknown_state": int(state.get("unknown", 0)),
        "n_opposite_token_open": int(ordered["opposite_token_open"].sum()),
        "by_outcome": counts("outcome"),
        "by_position_state": state,
        "match_quality": counts("match_quality"),
        "n_ambiguous_keys": int(ambiguous_keys),
        "notional_usd": notional,
        "markouts": markouts,
    }
