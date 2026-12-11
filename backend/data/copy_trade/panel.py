"""Copy-trade event panel: one row per cohort-wallet BUY fill.

The panel is the event-level fact table every later role, capture and maker
study reads.  Each row is a usable BUY fill of a copied wallet and carries:

* the fill itself (wallet, token, price, shares, notional, lifecycle phase);
* the wallet's **causal** state immediately before the fill (trailing flow,
  fill counts, time since the previous fill, trailing maker share);
* forward marks and markouts at a fixed horizon ladder;
* a stateless single-signal capture walk at several delays;
* placeholders for the order-book join, which lands in a later atom.

Nothing here reads a venue, places an order, evaluates arbitrary code or
invents a number.  Every mark, VWAP and share count is derived from a stored
market print; a missing print yields ``null``, never a zero or a guess.

``token_id`` comes from :func:`backend.data.copy_trade.model.add_token_ids` so
a panel row joins the feasibility simulator's print index without a translation
table.  The caller passes the simulator's full condition set (every BUY
condition in the tape plus the copied wallets' SELL conditions); the panel only
widens that set, never narrows it.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Final

import numpy as np
import polars as pl

from backend.data.copy_trade import model

SCHEMA: Final[str] = "copy_trade_panel.v1"

#: Frozen column order of ``copy_trade_panel.v1``.
PANEL_COLUMNS: Final[tuple[str, ...]] = (
    "wallet",
    "token_id",
    "condition_id",
    "token_symbol",
    "league",
    "timestamp",
    "role",
    "exec_price",
    "shares",
    "cost_usd",
    "phase",
    "time_to_kickoff_s",
    "resolved_ts",
    "token_settlement",
    "settlement_known",
    "flow_60s_usd",
    "flow_300s_usd",
    "fills_60s",
    "fills_300s",
    "secs_since_prev_fill",
    "maker_share_trailing",
    "m0_price",
    "m0_ts",
    "mark_5s",
    "mark_15s",
    "mark_30s",
    "mark_60s",
    "mark_300s",
    "markout_bp_5s",
    "markout_bp_15s",
    "markout_bp_30s",
    "markout_bp_60s",
    "markout_bp_300s",
    "vwap_0s",
    "vwap_5s",
    "vwap_15s",
    "vwap_30s",
    "shares_0s",
    "shares_5s",
    "shares_15s",
    "shares_30s",
    "book_spread",
    "book_depth_ask10",
    "book_depth_bid10",
)

MARK_HORIZONS: Final[tuple[int, ...]] = (5, 15, 30, 60, 300)
WALK_DELAYS: Final[tuple[int, ...]] = (0, 5, 15, 30)
WALK_MAX_PRINTS: Final[int] = model.MAX_WALK_PRINTS
FLOW_WINDOWS: Final[tuple[int, ...]] = (60, 300)
MAKER_WINDOW_SECONDS: Final[int] = 30 * 86_400
MAKER_MIN_PRIOR_FILLS: Final[int] = 10

#: Columns the source tape must provide (input contract of :func:`build_panel`).
EVENT_COLUMNS: Final[tuple[str, ...]] = (
    "wallet",
    "role",
    "condition_id",
    "league",
    "timestamp",
    "log_index",
    "tx_fingerprint",
    "token_symbol",
    "side",
    "exec_price",
    "signed_tokens",
    "cost_usd",
    "phase",
    "time_to_kickoff_s",
    "resolved_ts",
    "token_settlement",
    "settlement_known",
    "yes_settlement",
)

#: A fill is identified by these tape fields, so a repeated source row can be
#: dropped without merging two genuinely distinct fills.
FILL_IDENTITY: Final[tuple[str, ...]] = (
    "wallet",
    "timestamp",
    "token_id",
    "role",
    "log_index",
    "tx_fingerprint",
)

#: Key space used to fold ``(token rank, timestamp)`` into one sortable int64.
#: ``2**40`` seconds is far beyond any recorded timestamp and keeps the product
#: with a token rank (thousands) inside int64.
_STRIDE: Final[int] = 1 << 40


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _require(frame: pl.DataFrame, columns: Collection[str], *, what: str) -> None:
    missing = sorted(set(columns) - set(frame.columns))
    if missing:
        raise ValueError(f"{what} is missing columns: {missing}")


def _require_mapped(frame: pl.DataFrame) -> pl.DataFrame:
    """Refuse a BUY frame that holds a condition outside the token mapping.

    ``add_token_ids`` maps an unmapped (or null) condition to code ``-1``; such
    a row would otherwise carry a bogus ``token_id`` and be kept silently.
    """

    if frame.height and bool((frame["condition_code"] < 0).any()):
        raise ValueError("a panel BUY fill has a condition outside the token mapping")
    return frame


def _masked_float(values: np.ndarray, valid: np.ndarray) -> pl.Series:
    """Float64 series where ``valid`` is false becomes ``null`` (never zero)."""

    return pl.Series(np.where(valid, values, np.nan), dtype=pl.Float64).fill_nan(None)


def _masked_int(values: np.ndarray, valid: np.ndarray) -> pl.Series:
    """Int64 series where ``valid`` is false becomes ``null``."""

    return (
        pl.DataFrame({"_value": values.astype(np.int64), "_keep": valid})
        .select(
            pl.when(pl.col("_keep"))
            .then(pl.col("_value"))
            .otherwise(None)
            .cast(pl.Int64)
            .alias("_masked")
        )
        .to_series()
    )


class _PrintArrays:
    """A token-sorted copy of the print tape, with slice boundaries.

    Prints are sorted by ``(token_id, timestamp, exec_price, cost_usd)``, the
    same order :class:`model.PrintIndex` uses, so a tie on a timestamp resolves
    to the cheapest print first and the dearest print last.
    """

    __slots__ = ("keys", "times", "prices", "costs", "tokens", "starts", "ends")

    def __init__(self, prints: pl.DataFrame):
        _require(
            prints,
            ("token_id", "timestamp", "exec_price", "cost_usd"),
            what="print frame",
        )
        ordered = prints.select(
            ["token_id", "timestamp", "exec_price", "cost_usd"]
        ).sort(["token_id", "timestamp", "exec_price", "cost_usd"])
        token_ids = ordered["token_id"].to_numpy().astype(np.int64)
        self.times = ordered["timestamp"].to_numpy().astype(np.int64)
        self.prices = ordered["exec_price"].to_numpy().astype(np.float64)
        self.costs = ordered["cost_usd"].to_numpy().astype(np.float64)
        if token_ids.size:
            boundaries = np.flatnonzero(np.diff(token_ids)) + 1
            self.starts = np.r_[0, boundaries].astype(np.int64)
            self.ends = np.r_[boundaries, token_ids.size].astype(np.int64)
            self.tokens = token_ids[self.starts]
        else:
            self.starts = self.ends = np.empty(0, dtype=np.int64)
            self.tokens = np.empty(0, dtype=np.int64)
        rank = np.searchsorted(self.tokens, token_ids)
        self.keys = rank.astype(np.int64) * _STRIDE + self.times

    @property
    def has_prints(self) -> bool:
        return self.keys.size > 0

    def ranges(self, rows: pl.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Return ``(rank, start, end)`` of each row's token slice.

        A token with no print gets the rank it would occupy, plus an empty
        ``[0, 0)`` range and a ``found`` flag of false.
        """

        row_tokens = rows["token_id"].to_numpy().astype(np.int64)
        if not self.tokens.size:
            zeros = np.zeros(row_tokens.shape, dtype=np.int64)
            return zeros, zeros, np.zeros(row_tokens.shape, dtype=bool)
        rank = np.searchsorted(self.tokens, row_tokens)
        clipped = np.clip(rank, 0, self.tokens.size - 1)
        found = (rank < self.tokens.size) & (self.tokens[clipped] == row_tokens)
        start = np.where(found, self.starts[clipped], 0)
        end = np.where(found, self.ends[clipped], 0)
        return rank, start, end


# ---------------------------------------------------------------------------
# Forward marks
# ---------------------------------------------------------------------------


def forward_marks(
    prints: pl.DataFrame,
    rows: pl.DataFrame,
    *,
    horizons: Sequence[int] = MARK_HORIZONS,
) -> pl.DataFrame:
    """First post-fill print, forward marks and markouts for each row.

    ``m0`` is the first print with a timestamp **strictly greater** than the
    fill's timestamp.  ``mark_h`` is the last print at or before ``timestamp+h``
    that is still strictly after the fill; a print at exactly ``timestamp`` is
    not a forward mark, while a print at exactly ``timestamp+h`` is.  A token
    with no such print yields ``null`` (an absent price is never filled in).

    ``markout_bp_h = 10_000 * (mark_h - m0_price) / exec_price``.  Panel rows
    are BUY fills only, so the sign is always the buy direction.
    """

    required_rows = ("token_id", "timestamp", "exec_price")
    _require(rows, required_rows, what="mark row frame")
    return _forward_marks_arrays(_PrintArrays(prints), rows, horizons)


def _forward_marks_arrays(
    arrays: _PrintArrays, rows: pl.DataFrame, horizons: Sequence[int]
) -> pl.DataFrame:
    count = rows.height
    timestamps = rows["timestamp"].to_numpy().astype(np.int64)
    exec_price = rows["exec_price"].to_numpy().astype(np.float64)

    if not arrays.has_prints or count == 0:
        empty = np.zeros(count, dtype=bool)
        columns: dict[str, pl.Series] = {
            "m0_price": _masked_float(np.full(count, np.nan), empty),
            "m0_ts": _masked_int(np.zeros(count), empty),
        }
        for horizon in horizons:
            columns[f"mark_{horizon}s"] = _masked_float(np.full(count, np.nan), empty)
            columns[f"markout_bp_{horizon}s"] = _masked_float(
                np.full(count, np.nan), empty
            )
        return pl.DataFrame(columns)

    rank, row_start, row_end = arrays.ranges(rows)
    base = rank.astype(np.int64) * _STRIDE
    m0_index = np.searchsorted(arrays.keys, base + timestamps, side="right")
    m0_valid = (row_end > row_start) & (m0_index < row_end)
    safe = np.clip(m0_index, 0, arrays.times.size - 1)
    m0_price = np.where(m0_valid, arrays.prices[safe], np.nan)
    m0_ts = np.where(m0_valid, arrays.times[safe], 0)

    with np.errstate(divide="ignore", invalid="ignore"):
        columns = {
            "m0_price": _masked_float(m0_price, m0_valid),
            "m0_ts": _masked_int(m0_ts, m0_valid),
        }
        for horizon in horizons:
            probe = np.searchsorted(
                arrays.keys, base + timestamps + int(horizon), side="right"
            ) - 1
            mark_valid = (
                (row_end > row_start)
                & (probe >= row_start)
                & (arrays.times[np.clip(probe, 0, arrays.times.size - 1)] > timestamps)
            )
            picked = np.clip(probe, 0, arrays.prices.size - 1)
            mark = np.where(mark_valid, arrays.prices[picked], np.nan)
            usable = m0_valid & mark_valid & (exec_price > 0)
            markout = np.where(
                usable, 10_000.0 * (mark - m0_price) / exec_price, np.nan
            )
            columns[f"mark_{horizon}s"] = _masked_float(mark, mark_valid)
            columns[f"markout_bp_{horizon}s"] = _masked_float(markout, usable)
    return pl.DataFrame(columns)


# ---------------------------------------------------------------------------
# Stateless capture walk
# ---------------------------------------------------------------------------


def stateless_walk(
    prints: pl.DataFrame,
    rows: pl.DataFrame,
    *,
    delays: Sequence[int] = WALK_DELAYS,
    max_prints: int = WALK_MAX_PRINTS,
) -> pl.DataFrame:
    """Upper-bound capture walk: VWAP and shares bought per delay.

    Starting at ``timestamp + delay`` the walk consumes up to the row's
    ``cost_usd`` across at most ``max_prints`` prints, in
    ``(timestamp, exec_price)`` order.  It is **stateless**: no print is ever
    marked as used, nothing is shared between rows, and two identical calls
    return identical results.  This is a single-signal upper bound, not the
    simulator's shared-pool fill model: it says what one signal could have
    bought if nothing else competed for the same prints.

    Prints at exactly ``timestamp + delay`` are eligible.  A row with no
    eligible print (or a non-positive notional) yields ``null``.
    """

    required_rows = ("token_id", "timestamp", "cost_usd")
    _require(rows, required_rows, what="walk row frame")
    return _stateless_walk_arrays(_PrintArrays(prints), rows, delays, max_prints)


def _stateless_walk_arrays(
    arrays: _PrintArrays,
    rows: pl.DataFrame,
    delays: Sequence[int],
    max_prints: int,
) -> pl.DataFrame:
    count = rows.height
    timestamps = rows["timestamp"].to_numpy().astype(np.int64)
    targets = rows["cost_usd"].to_numpy().astype(np.float64)

    frame_columns: dict[str, pl.Series] = {}
    if not arrays.has_prints or count == 0:
        empty = np.zeros(count, dtype=bool)
        for delay in delays:
            frame_columns[f"vwap_{delay}s"] = _masked_float(np.full(count, np.nan), empty)
        for delay in delays:
            frame_columns[f"shares_{delay}s"] = _masked_float(np.full(count, np.nan), empty)
        return pl.DataFrame(frame_columns)

    rank, row_start, row_end = arrays.ranges(rows)
    base = rank.astype(np.int64) * _STRIDE
    for delay in delays:
        pointer = np.searchsorted(
            arrays.keys, base + timestamps + int(delay), side="left"
        )
        live = (row_end > row_start) & (targets > 0) & (pointer < row_end)
        consumed = np.zeros(count, dtype=np.float64)
        shares = np.zeros(count, dtype=np.float64)
        used = np.zeros(count, dtype=np.int64)
        for _ in range(max(1, int(max_prints))):
            if not live.any():
                break
            index = np.clip(pointer, 0, arrays.times.size - 1)
            price = arrays.prices[index]
            available = arrays.costs[index]
            take = np.where(live, np.minimum(available, targets - consumed), 0.0)
            with np.errstate(divide="ignore", invalid="ignore"):
                bought = np.where(price > 0, take / price, np.nan)
            consumed = consumed + np.where(live, take, 0.0)
            shares = shares + np.where(live, bought, 0.0)
            used = used + live.astype(np.int64)
            pointer = pointer + 1
            live = live & (pointer < row_end) & (targets - consumed > 1e-9)
        valid = used > 0
        with np.errstate(divide="ignore", invalid="ignore"):
            vwap = np.where(valid, consumed / shares, np.nan)
        frame_columns[f"vwap_{delay}s"] = _masked_float(vwap, valid)
        frame_columns[f"shares_{delay}s"] = _masked_float(shares, valid)
    vwaps = {
        name: column
        for name, column in frame_columns.items()
        if name.startswith("vwap_")
    }
    share_columns = {
        name: column
        for name, column in frame_columns.items()
        if name.startswith("shares_")
    }
    merged = {**vwaps, **share_columns}
    return pl.DataFrame(merged)


# ---------------------------------------------------------------------------
# Causal wallet state
# ---------------------------------------------------------------------------


def wallet_state_frame(buys: pl.DataFrame) -> pl.DataFrame:
    """Causal state for every BUY fill, computed over that wallet's history.

    The frame keeps the caller's row order and returns ``fill_uid`` plus the
    state columns.  Every window excludes the row's own timestamp, so a fill
    can never see itself or anything later:

    * ``flow_*_usd``: signed notional (BUY positive) inside ``(ts-window, ts)``;
    * ``fills_*``: count of the wallet's BUY fills in the same window;
    * ``secs_since_prev_fill``: the gap to the previous BUY fill, ``null`` first;
    * ``maker_share_trailing``: maker fraction over the 30 days before ``ts``,
      ``null`` until the wallet has at least
      :data:`MAKER_MIN_PRIOR_FILLS` prior fills in that window.
    """

    _require(
        buys,
        ("fill_uid", "wallet", "timestamp", "cost_usd", "role"),
        what="wallet-state frame",
    )
    schema = {
        "fill_uid": pl.Int64,
        "flow_60s_usd": pl.Float64,
        "flow_300s_usd": pl.Float64,
        "fills_60s": pl.Int64,
        "fills_300s": pl.Int64,
        "secs_since_prev_fill": pl.Int64,
        "maker_share_trailing": pl.Float64,
    }
    if buys.height == 0:
        return pl.DataFrame(schema=schema)

    base = (
        buys.select(
            [
                pl.col("fill_uid").cast(pl.Int64),
                pl.col("wallet").cast(pl.String).alias("_wallet"),
                pl.col("timestamp").cast(pl.Int64),
                pl.col("cost_usd").cast(pl.Float64),
                (pl.col("role") == "maker").cast(pl.Float64).alias("_maker"),
                pl.lit(1, dtype=pl.Int64).alias("_one"),
            ]
        )
        .with_row_index("_order")
        .sort(["_wallet", "timestamp", "_order"])
    )
    window_sizes = {
        60: "60i",
        300: "300i",
    }
    state = base.with_columns(
        *[
            pl.col("cost_usd")
            .rolling_sum_by("timestamp", window_size=window_sizes[window], closed="none")
            .over("_wallet")
            .alias(f"flow_{window}s_usd")
            for window in FLOW_WINDOWS
        ],
        *[
            pl.col("_one")
            .rolling_sum_by("timestamp", window_size=window_sizes[window], closed="none")
            .over("_wallet")
            .cast(pl.Int64)
            .alias(f"fills_{window}s")
            for window in FLOW_WINDOWS
        ],
        (
            pl.col("timestamp") - pl.col("timestamp").shift(1).over("_wallet")
        )
        .cast(pl.Int64)
        .alias("secs_since_prev_fill"),
        pl.col("_maker")
        .rolling_mean_by(
            "timestamp",
            window_size=f"{MAKER_WINDOW_SECONDS}i",
            closed="none",
            min_samples=MAKER_MIN_PRIOR_FILLS,
        )
        .over("_wallet")
        .cast(pl.Float64)
        .alias("maker_share_trailing"),
    ).sort("_order")
    return state.select(list(schema))


# ---------------------------------------------------------------------------
# Panel assembly
# ---------------------------------------------------------------------------


def _empty_panel() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "wallet": pl.String,
            "token_id": pl.Int32,
            "condition_id": pl.String,
            "token_symbol": pl.String,
            "league": pl.String,
            "timestamp": pl.Int64,
            "role": pl.String,
            "exec_price": pl.Float64,
            "shares": pl.Float64,
            "cost_usd": pl.Float64,
            "phase": pl.String,
            "time_to_kickoff_s": pl.Int64,
            "resolved_ts": pl.Int64,
            "token_settlement": pl.Float64,
            "settlement_known": pl.Boolean,
            "flow_60s_usd": pl.Float64,
            "flow_300s_usd": pl.Float64,
            "fills_60s": pl.Int64,
            "fills_300s": pl.Int64,
            "secs_since_prev_fill": pl.Int64,
            "maker_share_trailing": pl.Float64,
            "m0_price": pl.Float64,
            "m0_ts": pl.Int64,
            "mark_5s": pl.Float64,
            "mark_15s": pl.Float64,
            "mark_30s": pl.Float64,
            "mark_60s": pl.Float64,
            "mark_300s": pl.Float64,
            "markout_bp_5s": pl.Float64,
            "markout_bp_15s": pl.Float64,
            "markout_bp_30s": pl.Float64,
            "markout_bp_60s": pl.Float64,
            "markout_bp_300s": pl.Float64,
            "vwap_0s": pl.Float64,
            "vwap_5s": pl.Float64,
            "vwap_15s": pl.Float64,
            "vwap_30s": pl.Float64,
            "shares_0s": pl.Float64,
            "shares_5s": pl.Float64,
            "shares_15s": pl.Float64,
            "shares_30s": pl.Float64,
            "book_spread": pl.Float64,
            "book_depth_ask10": pl.Float64,
            "book_depth_bid10": pl.Float64,
        }
    )


def build_panel(
    events: pl.DataFrame,
    *,
    wallets: Collection[str],
    condition_ids: Sequence[str] | None = None,
) -> pl.DataFrame:
    """Build the cohort event panel from the trade tape.

    ``events`` is the tape (BUY legs and, optionally, SELL legs; only BUY rows
    are read).  ``wallets`` is the cohort wallet set; ``condition_ids`` is the
    simulator's condition universe, so the panel's ``token_id`` matches
    :class:`model.PrintIndex`.  Any BUY condition missing from that sequence is
    appended before the ids are minted, so an incomplete list cannot mint ``-1``
    token ids; a complete list is used unchanged.

    Rows are deduplicated on the fill identity, not on the panel values: two
    distinct tape fills that happen to print the same price, size, second and
    role both stay, because the tape records two fills and dropping one would
    understate the flow a later study measures.
    """

    _require(events, EVENT_COLUMNS, what="event frame")
    wallet_set = {str(wallet).strip().lower() for wallet in wallets if str(wallet).strip()}
    if not wallet_set:
        return _empty_panel()

    buys = events.filter(pl.col("side") == "BUY").with_row_index("fill_uid")
    if buys.height == 0:
        return _empty_panel()

    buy_conditions = (
        buys.select(pl.col("condition_id").drop_nulls().unique()).to_series().to_list()
    )
    conditions = sorted(
        {str(item) for item in (condition_ids or ())}
        | {str(item) for item in buy_conditions}
    )

    # Prints: exactly the rows PrintIndex would hold.
    prints = model.add_token_ids(
        model.prepare_events(buys), condition_ids=conditions
    ).select(["token_id", "timestamp", "exec_price", "cost_usd"])

    cohort = buys.filter(
        pl.col("wallet").str.to_lowercase().is_in(sorted(wallet_set))
        & pl.col("token_symbol").is_in(["YES", "NO"])
        & (pl.col("exec_price") > 0)
        & (pl.col("exec_price") < 1)
    )
    cohort = _require_mapped(model.add_token_ids(cohort, condition_ids=conditions))
    cohort = cohort.unique(subset=list(FILL_IDENTITY), keep="first", maintain_order=True)

    if cohort.height == 0:
        return _empty_panel()

    # Wallet state is built from the same fill identities as the cohort, so a
    # repeated source row cannot inflate flow_*/fills_* for later fills.  State
    # is per wallet, so only cohort wallets are kept; the unmapped-condition
    # refusal then applies to exactly the BUY rows that feed state, the same
    # rows the cohort path checks.  Rows from other wallets never reach state.
    state_source = model.add_token_ids(
        buys.filter(pl.col("wallet").str.to_lowercase().is_in(sorted(wallet_set))),
        condition_ids=conditions,
    )
    state_source = _require_mapped(state_source)
    deduped_buys = state_source.unique(
        subset=list(FILL_IDENTITY), keep="first", maintain_order=True
    )
    state = wallet_state_frame(deduped_buys)

    # The print tape is sorted once and shared by both walks.
    arrays = _PrintArrays(prints)
    marks = _forward_marks_arrays(arrays, cohort, MARK_HORIZONS)
    walks = _stateless_walk_arrays(arrays, cohort, WALK_DELAYS, WALK_MAX_PRINTS)

    panel = (
        pl.concat([cohort, marks, walks], how="horizontal")
        .join(state, on="fill_uid", how="left")
        .with_columns(
            pl.when(pl.col("signed_tokens").is_not_null())
            .then(pl.col("signed_tokens").abs())
            .otherwise(pl.col("cost_usd") / pl.col("exec_price"))
            .cast(pl.Float64)
            .alias("shares"),
            pl.lit(None, dtype=pl.Float64).alias("book_spread"),
            pl.lit(None, dtype=pl.Float64).alias("book_depth_ask10"),
            pl.lit(None, dtype=pl.Float64).alias("book_depth_bid10"),
        )
        .select(
            [
                pl.col("wallet").cast(pl.String),
                pl.col("token_id").cast(pl.Int32),
                pl.col("condition_id").cast(pl.String),
                pl.col("token_symbol").cast(pl.String),
                pl.col("league").cast(pl.String),
                pl.col("timestamp").cast(pl.Int64),
                pl.col("role").cast(pl.String),
                pl.col("exec_price").cast(pl.Float64),
                pl.col("shares").cast(pl.Float64),
                pl.col("cost_usd").cast(pl.Float64),
                pl.col("phase").cast(pl.String),
                pl.col("time_to_kickoff_s").cast(pl.Int64),
                pl.col("resolved_ts").cast(pl.Int64),
                pl.col("token_settlement").cast(pl.Float64),
                pl.col("settlement_known").cast(pl.Boolean),
                pl.col("flow_60s_usd").cast(pl.Float64),
                pl.col("flow_300s_usd").cast(pl.Float64),
                pl.col("fills_60s").cast(pl.Int64),
                pl.col("fills_300s").cast(pl.Int64),
                pl.col("secs_since_prev_fill").cast(pl.Int64),
                pl.col("maker_share_trailing").cast(pl.Float64),
                pl.col("m0_price").cast(pl.Float64),
                pl.col("m0_ts").cast(pl.Int64),
                *[pl.col(f"mark_{horizon}s").cast(pl.Float64) for horizon in MARK_HORIZONS],
                *[
                    pl.col(f"markout_bp_{horizon}s").cast(pl.Float64)
                    for horizon in MARK_HORIZONS
                ],
                *[pl.col(f"vwap_{delay}s").cast(pl.Float64) for delay in WALK_DELAYS],
                *[pl.col(f"shares_{delay}s").cast(pl.Float64) for delay in WALK_DELAYS],
                pl.col("book_spread").cast(pl.Float64),
                pl.col("book_depth_ask10").cast(pl.Float64),
                pl.col("book_depth_bid10").cast(pl.Float64),
            ]
        )
        .sort(["wallet", "timestamp", "token_id", "role"])
    )
    if list(panel.columns) != list(PANEL_COLUMNS):
        raise AssertionError("panel column order drifted from copy_trade_panel.v1")
    return panel
