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
  the run's trade list, marking the exact signal row that filled, see
  ``scripts/copy_trade_duplicate_audit.py``);
* or, when that column is absent, the documented assumption that the first
  not-yet-seen signal of each key fills.  That assumption is exact only when no
  signal is capped or missed by the print walk; ``engine_counters`` is the check
  that makes a wrong assumption loud instead of silent.

Pure functions only: no I/O, no clock, no randomness, no order placement.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, Final

import numpy as np
import polars as pl

SCHEMA: Final[str] = "copy_trade_duplicate_audit_v1"

#: Artifact schema label written by the runner.
AUDIT_SCHEMA: Final[str] = SCHEMA

#: Frozen column order of one audit row.  Markout and quality columns are
#: appended by :func:`attach_markouts`.
#:
#: ``exec_price``/``shares``/``cost_usd`` are always the **signal's** print
#: (price, derived shares, notional) so both cohorts join the panel on the same
#: key.  ``fill_exec_price``/``fill_shares``/``fill_cost_usd`` carry the engine's
#: observed fill for a first buy and stay null on a skip and on a signal with no
#: engine fill marks.
SKIP_COLUMNS: Final[tuple[str, ...]] = (
    "wallet",
    "token_id",
    "condition_id",
    "timestamp",
    "exec_price",
    "shares",
    "cost_usd",
    "fill_exec_price",
    "fill_shares",
    "fill_cost_usd",
    "cohort",
    "delay_seconds",
    "outcome",
    "position_state_at_skip",
    "opposite_token_open",
    "is_true_duplicate",
    "is_reentry",
    "skip_reason",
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

#: Exact join key between an audit row and the panel.  Every value is the
#: wallet's own print — the signal's price and notional, never the engine's copy
#: fill — because the panel row is that print and the two are independent by
#: construction (the engine sizes its entry and walks the book on a delay).
JOIN_KEYS: Final[tuple[str, ...]] = (
    "wallet",
    "token_id",
    "timestamp",
    "exec_price",
    "cost_usd",
)


def horizon_seconds(horizon: str) -> int:
    """Numeric order key for a horizon label or markout column name."""

    label = str(horizon)
    if label.startswith("markout_bp_"):
        label = label[len("markout_bp_"):]
    return int(label.removesuffix("s"))


def _numeric(horizons: Sequence[str]) -> tuple[str, ...]:
    return tuple(sorted(horizons, key=horizon_seconds))


def panel_horizons(panel: pl.DataFrame) -> tuple[str, ...]:
    """Every ``markout_bp_*`` horizon the panel carries, numerically ordered."""

    prefix = "markout_bp_"
    return _numeric(
        [
            column[len(prefix):]
            for column in panel.columns
            if column.startswith(prefix)
        ]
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
    "fill_exec_price": pl.Float64,
    "fill_shares": pl.Float64,
    "fill_cost_usd": pl.Float64,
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


def _split_exit(value: Any) -> tuple[int, str | None]:
    """Normalise an exit map value to ``(exit_ts, exit_kind)``.

    Callers may pass a bare timestamp (no exit kind) or an
    ``(exit_ts, exit_kind)`` pair, where ``exit_kind`` is the engine's
    ``exit_kind`` column (``"settlement"``, ``"sell"``, ``"unresolved"``...).
    """

    if isinstance(value, (tuple, list)):
        if len(value) != 2:
            raise ValueError(f"exit map values must be (exit_ts, kind), got {value!r}")
        return int(value[0]), str(value[1])
    return int(value), None


def _position_state(
    exit_by_key: Mapping[tuple[str, int], Any] | None,
    key: tuple[str, int],
    signal_ts: int,
) -> str:
    """State of the colliding position when the skipped signal arrived.

    ``exit_by_key`` absent means the caller has no exit information, which is
    reported as ``unknown`` rather than guessed.  A key with no recorded exit is
    still open, so it is ``open``.  An ``unresolved`` exit is the engine's
    settlement/window stamp, not a close: the engine never sold the position, so
    it is ``held_unresolved`` and never ``closed``.  A re-entry after that stamp
    is therefore not counted as a re-entry.
    """

    if exit_by_key is None:
        return "unknown"
    value = exit_by_key.get(key)
    if value is None:
        return "open"
    exit_ts, kind = _split_exit(value)
    if int(exit_ts) > int(signal_ts):
        return "open"
    if kind == "unresolved":
        return "held_unresolved"
    return "closed"


def classify_signals(
    signals: pl.DataFrame,
    *,
    engine_counters: Mapping[str, int] | None = None,
    exit_by_key: Mapping[tuple[str, int], Any] | None = None,
) -> pl.DataFrame:
    """Split engine signals into filled first buys and duplicate skips.

    One row is emitted per duplicate skip and per filled first buy; capped,
    missed and otherwise unopened signals produce no row.

    Rows are consumed in the frame's own order, which must be the engine's
    signal order (``build_cohort_b_signals`` output).  There is deliberately no
    re-sort: a stable re-sort can still move a capacity-capped signal ahead of
    the fill it shares a ticket with, and the engine's ``seen`` set is added at
    the fill row, so replaying in any other order changes the duplicate count.

    When ``engine_counters`` is supplied the replay must agree with the engine's
    ``duplicate_position`` and ``filled`` counters, otherwise ``ValueError`` is
    raised: a disagreement is a failed audit, never a silent pass.

    ``exec_price``/``cost_usd``/``shares`` on every emitted row are the signal's
    own print (the panel's join key).  Engine fill values, when the signal frame
    carries them, are copied to ``fill_exec_price``/``fill_shares``/
    ``fill_cost_usd`` only; they never replace the join key.
    """

    _require(signals, SIGNAL_REQUIRED_COLUMNS, what="signal frame")
    if signals.height == 0:
        frame = pl.DataFrame(schema=AUDIT_DTYPE)
        if engine_counters is not None:
            _assert_counters(frame, engine_counters)
        return frame

    ordered = signals
    has_filled = "filled" in ordered.columns
    has_cohort = "cohort" in ordered.columns
    has_delay = "delay_seconds" in ordered.columns
    has_month = "decision_month" in ordered.columns
    has_fill_prices = all(
        column in ordered.columns
        for column in ("fill_exec_price", "fill_shares", "fill_cost_usd")
    )
    if has_filled and ordered["filled"].null_count() > 0:
        raise ValueError("signal frame 'filled' column must not contain nulls")

    seen: set[tuple[str, int]] = set()
    filled_ts: dict[tuple[str, int], int] = {}
    rows: list[dict[str, Any]] = []
    duplicate_count = 0
    filled_count = 0

    def opposite_token_open(
        wallet: str, token_id: int, signal_ts: int
    ) -> bool | None:
        """Whether the opposite token is open, or ``None`` without exits.

        With no exit map the opposite fill is known to be earlier but whether it
        is still open is not, so the answer is ``unknown`` (null), never a
        guessed ``True``.
        """

        opposite = (wallet, int(token_id) ^ 1)
        opened_at = filled_ts.get(opposite)
        if opened_at is None or opened_at > signal_ts:
            return False
        if exit_by_key is None:
            return None
        opposite_exit = exit_by_key.get(opposite)
        if opposite_exit is None:
            return True
        exit_ts, kind = _split_exit(opposite_exit)
        if kind == "unresolved":
            # Never sold by the engine: still held at every later timestamp.
            return True
        return int(exit_ts) > signal_ts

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
                    # shown, and shares stay null rather than invented.  Engine
                    # fill values stay null too.
                    "exec_price": signal_price,
                    "shares": None,
                    "cost_usd": signal_cost,
                    "fill_exec_price": None,
                    "fill_shares": None,
                    "fill_cost_usd": None,
                    "cohort": cohort,
                    "delay_seconds": delay_seconds,
                    "outcome": OUTCOME_SKIPPED,
                    "position_state_at_skip": state,
                    "opposite_token_open": opposite_token_open(
                        wallet, token_id, signal_ts
                    ),
                    "is_true_duplicate": state in ("open", "held_unresolved"),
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
            fill_exec_price = float(row["fill_exec_price"])
            fill_shares = float(row["fill_shares"])
            fill_cost_usd = float(row["fill_cost_usd"])
        else:
            fill_exec_price = None
            fill_shares = None
            fill_cost_usd = None
        rows.append(
            {
                "wallet": wallet,
                "token_id": token_id,
                "condition_id": str(row["condition_id"]),
                "timestamp": signal_ts,
                # The signal's own print is the panel join key, not the engine's
                # delayed entry cost.  The fill is reported beside it.
                "exec_price": signal_price,
                "shares": signal_cost / signal_price if signal_price > 0 else None,
                "cost_usd": signal_cost,
                "fill_exec_price": fill_exec_price,
                "fill_shares": fill_shares,
                "fill_cost_usd": fill_cost_usd,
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
    horizons: tuple[str, ...] | None = None,
) -> pl.DataFrame:
    """Left-join forward markouts from the event panel onto audit rows.

    The join key is the exact five-column print identity
    ``(wallet, token_id, timestamp, exec_price, cost_usd)``: the wallet, token,
    second, traded price and notional of its own print.  ``exec_price`` and
    ``cost_usd`` are both required because the panel row *is* the print, and the
    engine's copy fill is a different price and size by construction.

    The panel key is not unique, so a row can match zero, one or many panel rows.
    Those cases are reported as ``match_quality`` ``null`` / ``exact`` /
    ``ambiguous``; an ambiguous or missing markout stays null and is never
    imputed.  ``horizons=None`` uses every ``markout_bp_*`` horizon the panel
    carries, numerically ordered.
    """

    if horizons is None:
        horizons = panel_horizons(panel)
    if not horizons:
        raise ValueError("horizons must not be empty")
    horizons = _numeric(horizons)
    markout_columns = tuple(f"markout_bp_{horizon}" for horizon in horizons)
    _require(skips, JOIN_KEYS, what="audit frame")
    _require(panel, JOIN_KEYS + markout_columns, what="panel frame")

    key_frame = list(JOIN_KEYS)
    # One group-by pass: the first panel row of each key carries the markouts (in
    # first-appearance order, as the old unique(keep="first") kept them), and a
    # key with more than one panel row has its markouts nulled.
    matches = (
        panel.group_by(key_frame, maintain_order=True)
        .agg(
            [pl.len().alias("_panel_matches")]
            + [pl.col(column).first().alias(column) for column in markout_columns]
        )
        .with_columns(
            [
                pl.when(pl.col("_panel_matches") == 1)
                .then(pl.col(column))
                .otherwise(None)
                .alias(column)
                for column in markout_columns
            ]
        )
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
    for optional in ("fill_exec_price", "fill_shares", "fill_cost_usd"):
        if optional not in joined.columns:
            joined = joined.with_columns(pl.lit(None, dtype=pl.Float64).alias(optional))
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
            "n_unresolved_state": 0,
            "n_opposite_token_open": 0,
            "n_opposite_unknown": 0,
            "by_outcome": {},
            "by_position_state": {},
            "match_quality": {},
            "n_ambiguous_keys": 0,
            "notional_usd": {},
            "markouts": {},
        }

    markout_columns = sorted(
        (
            column[len("markout_bp_"):]
            for column in frame.columns
            if column.startswith("markout_bp_")
        ),
        key=horizon_seconds,
    )
    markout_columns = [f"markout_bp_{horizon}" for horizon in markout_columns]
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

    # One columnar pass per outcome: the group key is str(outcome) (a null
    # outcome keys as "None", as the row-wise grouping always did).  NaN and null
    # costs compare False against ``> 0`` and NaN markouts fail ``isfinite``, so
    # the numpy mask is exactly the row-wise filter.  ``math.fsum`` is correctly
    # rounded and order-independent, so the sums match the row-wise loop.
    outcome_keys = ordered["outcome"].cast(pl.String).fill_null("None")
    cost_all = ordered["cost_usd"].cast(pl.Float64)
    cost_np = cost_all.to_numpy()
    cost_present = cost_all.is_not_null().to_numpy()
    mark_np = {
        column: ordered[column].cast(pl.Float64).to_numpy()
        for column in markout_columns
    }
    key_np = outcome_keys.to_numpy()

    def weighted_mean_np(in_group: Any, column: str) -> dict[str, Any]:
        mark = mark_np[column][in_group]
        cost = cost_np[in_group]
        mask = np.isfinite(mark) & (cost > 0)
        weights = cost[mask]
        marks = mark[mask]
        n_pairs = int(mask.sum())
        total = math.fsum(weights.tolist())
        if n_pairs == 0 or total <= 0:
            return {"mean_bp": None, "notional_usd": _round(total), "n": n_pairs}
        value = math.fsum((weights * marks).tolist()) / total
        return {
            "mean_bp": _round(value),
            "notional_usd": _round(total),
            "n": n_pairs,
        }

    markouts: dict[str, dict[str, dict[str, Any]]] = {}
    notional: dict[str, float | None] = {}
    for outcome in sorted(set(key_np.tolist())):
        in_group = key_np == outcome
        markouts[outcome] = {
            column: weighted_mean_np(in_group, column) for column in markout_columns
        }
        notional[outcome] = _round(
            math.fsum(cost_np[in_group & cost_present].tolist())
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
        "n_unresolved_state": int(state.get("held_unresolved", 0)),
        "n_opposite_token_open": int(ordered["opposite_token_open"].sum()),
        "n_opposite_unknown": int(
            ordered["opposite_token_open"].null_count()
        ),
        "by_outcome": counts("outcome"),
        "by_position_state": state,
        "match_quality": counts("match_quality"),
        "n_ambiguous_keys": int(ambiguous_keys),
        "notional_usd": notional,
        "markouts": markouts,
    }
