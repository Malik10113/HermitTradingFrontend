"""Copy-trade feasibility simulation.

Pure functions only: no I/O, no clock, no randomness.  The runner feeds these
functions a wallet-event frame built from the current tape, the frozen
Experiment C membership artifact and the frozen preregistration.

The simulation is deliberately conservative and simple to audit:

* a signal is one BUY leg of a copied wallet;
* a copy fill is the first eligible market print after the frozen delay,
  walking at most a bounded number of further prints inside the frozen search
  window;
* caps, cash and one-position-per-token are applied in signal-time order;
* a copied SELL closes the copy position; a sell with no copy position is a
  missed close, never a short;
* no fee is invented: the tape has no fee column, so fee fields stay null.

Nothing here reads a venue, places an order or evaluates arbitrary code.
"""

from __future__ import annotations

import heapq
import math
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, Final, NamedTuple

import numpy as np
import polars as pl

# ---------------------------------------------------------------------------
# Frozen defaults (mirrored by docs/copy_trade_feasibility_preregistration_v2_2026-12-03.json)
# ---------------------------------------------------------------------------

SCHEMA: Final[str] = "copy_trade_feasibility_v1"
PREREGISTRATION_SCHEMA: Final[str] = "copy_trade_feasibility_preregistration_v1"

#: Delay ladder, in seconds.  ``None`` is the next 1-minute bar open.
DELAYS: Final[tuple[int | None, ...]] = (0, 30, 300, 3600, None)
DELAY_LABELS: Final[dict[int | None, str]] = {
    0: "0s",
    30: "30s",
    300: "5min",
    3600: "1h",
    None: "next_bar",
}
BAND_DELAYS: Final[tuple[int, ...]] = (0, 1, 5, 10, 15, 20, 30)
BAND_DELAY_LABELS: Final[dict[int, str]] = {
    0: "0s",
    1: "1s",
    5: "5s",
    10: "10s",
    15: "15s",
    20: "20s",
    30: "30s",
}
#: Absolute probability bands, in price units.  ``None`` is the no-filter baseline.
PRICE_BANDS: Final[tuple[float | None, ...]] = (None, 0.0025, 0.005, 0.01, 0.02, 0.05, 0.10)
PRIMARY_DELAY_SECONDS: Final[int] = 300
SEARCH_WINDOW_SECONDS: Final[int] = 3600
MAX_WALK_PRINTS: Final[int] = 10

TICK: Final[float] = 0.001

PAPER_BANKROLL_USD: Final[float] = 100_000.0
FIXED_STAKE_USD: Final[float] = 1_000.0
CAP_FRACTION: Final[float] = 0.05
TOKEN_CAP_USD: Final[float] = 5_000.0
MARKET_CAP_USD: Final[float] = 10_000.0
TOTAL_OPEN_COST_CAP_USD: Final[float] = 50_000.0
MAX_CONCURRENT_POSITIONS: Final[int] = 100

GAP_OVERRIDES: Final[dict[str, tuple[str, str]]] = {
    "2025-05": ("2025-08", "2025-09"),
    "2026-05": ("2026-08", "2026-09"),
}
FORWARD_HORIZON_MONTHS: Final[int] = 2
DECISION_DELAY_DAYS: Final[int] = 7

COHORT_B_WALLETS: Final[tuple[str, ...]] = (
    "0xdc876e6873772d38716fda7f2452a78d426d7ab6",
    "0x37e053beabee77acc15e641dfe8e395b2b2d024e",
    "0x8b3234f9027f4e994e949df4b48b90ab79015950",
    "0x2c335066fe58fe9237c3d3dc7b275c2a034a0563",
    "0x71cd52a9bf9121cf8376ba13999468f5d659912d",
)
COHORT_B_START_UTC: Final[str] = "2025-04-01T00:00:00Z"
COHORT_B_END_UTC: Final[str] = "2026-09-01T00:00:00Z"

#: The five user-facing profiles copied verbatim from backend/engine/execution.py.
#: ``fee_bps=None`` means "venue fee", which the tape cannot supply; fees stay
#: null rather than becoming zero.
PROFILE_TABLE: Final[dict[str, dict[str, Any]]] = {
    "Frictionless": {"slippage_bps": 0.0, "min_abs_slippage": 0.0},
    "Optimistic": {"slippage_bps": 0.0, "min_abs_slippage": 0.0},
    "Conservative": {"slippage_bps": 10.0, "min_abs_slippage": 0.001},
    "Stress": {"slippage_bps": 25.0, "min_abs_slippage": 0.002},
    "Book": {"slippage_bps": 10.0, "min_abs_slippage": 0.001, "fallback": "Conservative", "reason": "no_book_coverage"},
}
PROFILES: Final[tuple[str, ...]] = tuple(PROFILE_TABLE)

GATE_MIN_MONTHS: Final[int] = 6
GATE_MIN_SIGNALS: Final[int] = 30
GATE_MAX_CAPACITY_FRACTION: Final[float] = 0.25
GATE_MAX_CONCENTRATION: Final[float] = 0.50
GATE_ALPHA: Final[float] = 0.05


# ---------------------------------------------------------------------------
# Calendar helpers
# ---------------------------------------------------------------------------


def month_end_epoch(month: str) -> int:
    """First instant of the following UTC month, as epoch seconds."""

    year, number = (int(part) for part in month.split("-"))
    if number == 12:
        year, number = year + 1, 1
    else:
        number += 1
    return int(datetime(year, number, 1, tzinfo=timezone.utc).timestamp())


def month_label(epoch_seconds: int) -> str:
    """UTC calendar month of an epoch-second timestamp."""

    return datetime.fromtimestamp(int(epoch_seconds), tz=timezone.utc).strftime("%Y-%m")


def decision_windows(
    decision_months: Iterable[str],
    *,
    gap_overrides: Mapping[str, Sequence[str]] = GAP_OVERRIDES,
    horizon_months: int = FORWARD_HORIZON_MONTHS,
    delay_days: int = DECISION_DELAY_DAYS,
) -> dict[str, tuple[int, int]]:
    """Decision month -> ``[start, end)`` epoch-second window.

    Same rule as Experiment C: start at the decision month end plus the frozen
    delay, end at the month end of the *last* outcome month.  A gap override
    names the exact outcome months; an absent decision month is irrelevant.
    """

    windows: dict[str, tuple[int, int]] = {}
    for month in decision_months:
        outcomes = gap_overrides.get(month)
        if outcomes is None:
            outcomes = tuple(
                _shift_month(month, step) for step in range(1, horizon_months + 1)
            )
        else:
            outcomes = tuple(str(item) for item in outcomes)
        if not outcomes:
            raise ValueError(f"no outcome months for {month!r}")
        windows[month] = (
            month_end_epoch(month) + int(delay_days) * 86_400,
            month_end_epoch(outcomes[-1]),
        )
    return windows


def _shift_month(month: str, step: int) -> str:
    year, number = (int(part) for part in month.split("-"))
    index = year * 12 + (number - 1) + step
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


# ---------------------------------------------------------------------------
# Event-frame preparation
# ---------------------------------------------------------------------------


EVENT_COLUMNS: Final[tuple[str, ...]] = (
    "wallet",
    "condition_id",
    "token_symbol",
    "side",
    "timestamp",
    "exec_price",
    "cost_usd",
    "yes_settlement",
    "token_settlement",
    "settlement_known",
    "resolved_ts",
)


def prepare_events(events: pl.DataFrame) -> pl.DataFrame:
    """Validate and normalise the event frame used by the simulator.

    Only BUY and SELL legs with a positive notional and a price strictly inside
    ``(0, 1)`` are admitted.  A fill with no usable price is not a zero-price
    fill: it is dropped and counted by the runner as unusable.
    """

    required = set(EVENT_COLUMNS)
    missing = sorted(required - set(events.columns))
    if missing:
        raise ValueError(f"event frame is missing columns: {missing}")

    frame = events.select(list(EVENT_COLUMNS)).with_columns(
        pl.col("timestamp").cast(pl.Int64),
        pl.col("exec_price").cast(pl.Float64),
        pl.col("cost_usd").cast(pl.Float64),
        pl.col("token_symbol").cast(pl.String),
        pl.col("side").cast(pl.String),
        pl.col("wallet").cast(pl.String),
        pl.col("condition_id").cast(pl.String),
    ).with_row_index("fill_uid")
    return frame.filter(
        (pl.col("side").is_in(["BUY", "SELL"]))
        & (pl.col("token_symbol").is_in(["YES", "NO"]))
        & (pl.col("cost_usd").abs() > 0)
        & (pl.col("exec_price") > 0)
        & (pl.col("exec_price") < 1)
    )


def add_token_ids(
    frame: pl.DataFrame, *, condition_ids: Sequence[str]
) -> pl.DataFrame:
    """Append an integer ``token_id`` and ``condition_code`` to a frame.

    ``token_id = condition_code * 2 + (token_symbol == "NO")``.  Integer keys
    keep the print index compact; the mapping is returned by the caller when it
    needs to report a condition id.
    """

    ordered = sorted(set(str(item) for item in condition_ids))
    mapping = {value: index for index, value in enumerate(ordered)}
    return frame.with_columns(
        pl.col("condition_id")
        .replace_strict(mapping, default=-1, return_dtype=pl.Int32)
        .alias("condition_code"),
        pl.when(pl.col("token_symbol") == "NO").then(1).otherwise(0).cast(pl.Int32).alias("token_side"),
    ).with_columns(
        (pl.col("condition_code") * 2 + pl.col("token_side")).cast(pl.Int32).alias("token_id")
    )


# ---------------------------------------------------------------------------
# Signal construction
# ---------------------------------------------------------------------------


def build_cohort_a_signals(
    events: pl.DataFrame,
    *,
    memberships: Mapping[str, Sequence[str]],
    windows: Mapping[str, tuple[int, int]],
) -> pl.DataFrame:
    """Point-in-time consistency-cohort signals.

    A fill that appears in two overlapping decision windows is copied once and
    attributed to the earliest decision month.  The returned frame is sorted
    by ``(timestamp, wallet, condition_id, token_symbol)``.
    """

    buys = events.filter(pl.col("side") == "BUY")
    if buys.height == 0:
        return _empty_signals()

    rows: list[tuple[str, str]] = []
    for month in sorted(memberships):
        if month not in windows:
            continue
        for wallet in sorted(set(str(item) for item in memberships[month])):
            rows.append((month, wallet))
    if not rows:
        return _empty_signals()

    membership = pl.DataFrame(
        {"decision_month": [row[0] for row in rows], "wallet": [row[1] for row in rows]},
        schema={"decision_month": pl.String, "wallet": pl.String},
    ).with_columns(
        pl.col("decision_month")
        .replace_strict(
            {month: start for month, (start, _end) in windows.items()},
            default=-1,
            return_dtype=pl.Int64,
        )
        .alias("window_start"),
        pl.col("decision_month")
        .replace_strict(
            {month: end for month, (_start, end) in windows.items()},
            default=-1,
            return_dtype=pl.Int64,
        )
        .alias("window_end"),
    )

    joined = (
        buys.join(membership, on="wallet", how="inner")
        .filter(
            (pl.col("timestamp") >= pl.col("window_start"))
            & (pl.col("timestamp") < pl.col("window_end"))
        )
        .sort(["decision_month", "timestamp", "wallet", "condition_id", "token_symbol", "fill_uid"])
        .unique(subset=["fill_uid"], keep="first")
    )
    return _finalise_signals(joined)


def build_cohort_b_signals(
    events: pl.DataFrame,
    *,
    wallets: Sequence[str] = COHORT_B_WALLETS,
    start_utc: str = COHORT_B_START_UTC,
    end_utc: str = COHORT_B_END_UTC,
) -> pl.DataFrame:
    """Fixed hindsight-set signals over the declared entry window."""

    start = _epoch(start_utc)
    end = _epoch(end_utc)
    buys = events.filter(
        (pl.col("side") == "BUY")
        & pl.col("wallet").is_in(list(wallets))
        & (pl.col("timestamp") >= start)
        & (pl.col("timestamp") < end)
    ).with_columns(
        pl.lit("all").alias("decision_month"),
        pl.lit(end, dtype=pl.Int64).alias("window_end"),
    )
    return _finalise_signals(buys)


def _finalise_signals(frame: pl.DataFrame) -> pl.DataFrame:
    if frame.height == 0:
        return _empty_signals()
    return (
        frame.select(
            "decision_month",
            "wallet",
            "condition_id",
            "token_symbol",
            "condition_code",
            "token_id",
            "timestamp",
            "exec_price",
            "cost_usd",
            "yes_settlement",
            "token_settlement",
            "settlement_known",
            "resolved_ts",
            "window_end",
        )
        .rename({"cost_usd": "signal_cost_usd", "exec_price": "signal_price"})
        .sort(
            [
                "timestamp",
                "wallet",
                "condition_id",
                "token_symbol",
                "decision_month",
                "signal_price",
                "signal_cost_usd",
                "window_end",
            ]
        )
    )


def _empty_signals() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "decision_month": pl.String,
            "wallet": pl.String,
            "condition_id": pl.String,
            "token_symbol": pl.String,
            "condition_code": pl.Int32,
            "token_id": pl.Int32,
            "timestamp": pl.Int64,
            "signal_price": pl.Float64,
            "signal_cost_usd": pl.Float64,
            "yes_settlement": pl.Float64,
            "token_settlement": pl.Float64,
            "settlement_known": pl.Boolean,
            "resolved_ts": pl.Int64,
            "window_end": pl.Int64,
        }
    )


def _epoch(value: str) -> int:
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())


# ---------------------------------------------------------------------------
# Print and exit indexes
# ---------------------------------------------------------------------------


class PrintIndex:
    """Sorted market prints keyed by integer token id.

    Each print is a BUY leg, so every market fill appears exactly once with a
    positive notional and the buyer's token price.
    """

    def __init__(self, prints: pl.DataFrame):
        required = {"token_id", "timestamp", "exec_price", "cost_usd"}
        missing = sorted(required - set(prints.columns))
        if missing:
            raise ValueError(f"prints are missing columns: {missing}")
        ordered = prints.sort(["token_id", "timestamp", "exec_price", "cost_usd"])
        token_ids = ordered["token_id"].to_numpy()
        self.times = ordered["timestamp"].to_numpy().astype(np.int64)
        self.prices = ordered["exec_price"].to_numpy().astype(np.float64)
        self.notionals = ordered["cost_usd"].to_numpy().astype(np.float64)
        if len(token_ids):
            boundaries = np.flatnonzero(np.diff(token_ids)) + 1
            starts = np.r_[0, boundaries]
            ends = np.r_[boundaries, len(token_ids)]
        else:
            starts = ends = np.array([], dtype=np.int64)
        self._slices: dict[int, tuple[int, int]] = {
            int(token_id): (int(start), int(end))
            for token_id, start, end in zip(token_ids[starts], starts, ends)
        }
        self.remaining = self.notionals.copy()

    def reset(self) -> None:
        """Restore every print's full notional before a new delay run."""

        np.copyto(self.remaining, self.notionals)

    def walk(
        self,
        token_id: int,
        *,
        start_ts: int,
        target_usd: float,
        signal_ts: int,
        price_band: float | None = None,
        reference_price: float | None = None,
        window_end_ts: int | None = None,
        resolved_ts: int | None = None,
    ) -> tuple[float, float, float, int, float, int, int] | None:
        """Consume prints until ``target_usd`` is filled.

        Returns ``(raw_vwap, filled_usd, shares, prints_used, first_price,
        first_ts, last_ts)`` or ``None`` when no eligible print exists inside
        the search window.  Prints are a shared pool: every consumed dollar is
        removed from ``remaining`` so a later signal cannot reuse it.

        The walk stops at the earliest of ``start_ts + SEARCH_WINDOW_SECONDS``
        (inclusive) and ``window_end_ts`` (exclusive, when given), so an entry
        uses only prints inside the half-open evaluation window ``[start, end)``.
        It never uses a print at or after ``resolved_ts`` (exclusive, when
        given): a market that has resolved is not tradeable.  ``None`` leaves
        that bound unchanged.
        """

        span = self._slices.get(int(token_id))
        if span is None or target_usd <= 0:
            return None
        start, end = span
        times = self.times
        prices = self.prices
        search_end = start_ts + SEARCH_WINDOW_SECONDS
        index = int(np.searchsorted(times[start:end], start_ts, side="left")) + start
        consumed = 0.0
        shares = 0.0
        used = 0
        first_price = float("nan")
        first_ts = 0
        last_ts = 0
        while index < end and used < MAX_WALK_PRINTS and consumed < target_usd - 1e-9:
            stamp = int(times[index])
            if stamp > search_end:
                break
            if window_end_ts is not None and stamp >= int(window_end_ts):
                break
            if resolved_ts is not None and stamp >= int(resolved_ts):
                break
            if stamp <= signal_ts:
                index += 1
                continue
            price = float(prices[index])
            if (
                price_band is not None
                and reference_price is not None
                and abs(price - reference_price) > price_band
            ):
                index += 1
                continue
            available = float(self.remaining[index])
            if available <= 0:
                index += 1
                continue
            take = min(available, target_usd - consumed)
            self.remaining[index] -= take
            if used == 0:
                first_price = price
                first_ts = stamp
            last_ts = stamp
            consumed += take
            shares += take / price
            used += 1
            index += 1
        if used == 0 or shares <= 0 or consumed <= 0:
            return None
        return consumed / shares, consumed, shares, used, first_price, first_ts, last_ts

    def window_before(
        self,
        token_id: int,
        *,
        since_ts: int,
        until_ts: int,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Return (times, prices, notionals) for prints with since_ts <= t < until_ts.

        Read-only and independent of the shared ``remaining`` pool: the caller may
        hold the returned views while other configurations consume prints.  Unknown
        tokens and empty windows return three empty arrays.
        """

        span = self._slices.get(int(token_id))
        if span is None:
            empty = np.empty(0, dtype=np.int64)
            return empty, np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64)
        start, end = span
        token_times = self.times[start:end]
        left = int(np.searchsorted(token_times, since_ts, side="left")) + start
        right = int(np.searchsorted(token_times, until_ts, side="left")) + start
        return (
            self.times[left:right],
            self.prices[left:right],
            self.notionals[left:right],
        )

    def walk_shares(
        self,
        token_id: int,
        *,
        start_ts: int,
        shares: float,
        signal_ts: int,
        price_band: float | None = None,
        reference_price: float | None = None,
        consumed: list[tuple[int, float]] | None = None,
    ) -> tuple[float, float, int, int, int] | None:
        """Sell ``shares`` by consuming prints.

        Returns ``(vwap, shares_sold, prints_used, first_ts, last_ts)``.
        Consumption reduces the shared pool exactly like an entry.  When
        ``consumed`` is a list, each consumption appends ``(index, notional)``
        so a caller that rejects the fill can hand it back via :meth:`restore`.
        """

        span = self._slices.get(int(token_id))
        if span is None or shares <= 0:
            return None
        start, end = span
        window_end = start_ts + SEARCH_WINDOW_SECONDS
        index = int(np.searchsorted(self.times[start:end], start_ts, side="left")) + start
        remaining = float(shares)
        proceeds = 0.0
        used = 0
        first_ts = 0
        last_ts = 0
        while index < end and used < MAX_WALK_PRINTS and remaining > 1e-9:
            stamp = int(self.times[index])
            if stamp > window_end:
                break
            if stamp <= signal_ts:
                index += 1
                continue
            price = float(self.prices[index])
            if (
                price_band is not None
                and reference_price is not None
                and abs(price - reference_price) > price_band
            ):
                index += 1
                continue
            available_shares = float(self.remaining[index]) / price
            if available_shares <= 0:
                index += 1
                continue
            take = min(available_shares, remaining)
            self.remaining[index] -= take * price
            if consumed is not None:
                consumed.append((index, take * price))
            if used == 0:
                first_ts = stamp
            last_ts = stamp
            proceeds += take * price
            remaining -= take
            used += 1
            index += 1
        sold = float(shares) - remaining
        if used == 0 or sold <= 0:
            return None
        return proceeds / sold, sold, used, first_ts, last_ts

    def restore(self, consumed: Sequence[tuple[int, float]]) -> None:
        """Give back liquidity taken by a walk whose fill was rejected."""
        for index, notional in consumed:
            self.remaining[index] += notional


class SellIndex:
    """First sell by a copied wallet after an entry, keyed by (wallet, token)."""

    def __init__(self, sells: pl.DataFrame):
        # One dict entry per (wallet, token) group, pointing at a half-open
        # ``[start, end)`` slice of the shared, sorted arrays below.
        self._groups: dict[tuple[str, int], tuple[int, int]] = {}
        self._times = np.empty(0, dtype=np.int64)
        self._prices = np.empty(0, dtype=np.float64)
        self._shares = np.empty(0, dtype=np.float64)
        if sells.height == 0:
            return
        ordered = sells.sort(["wallet", "token_id", "timestamp", "exec_price", "cost_usd"])
        # Group starts where the (wallet, token) pair changes.  ``ne_missing``
        # keeps a null wallet as its own group, as the tuple comparison did.
        changed = (
            pl.col("wallet").ne_missing(pl.col("wallet").shift(1))
            | pl.col("token_id").ne_missing(pl.col("token_id").shift(1))
        )
        new_group = np.array(ordered.select(changed.alias("new")).to_series().to_numpy(), dtype=bool)
        new_group[0] = True
        starts = np.flatnonzero(new_group)
        ends = np.r_[starts[1:], len(ordered)]
        self._groups = {
            (str(wallet), int(token)): (int(start), int(end))
            for wallet, token, start, end in zip(
                ordered["wallet"].gather(starts).to_list(),
                ordered["token_id"].gather(starts).to_list(),
                starts.tolist(),
                ends.tolist(),
            )
        }
        self._times = ordered["timestamp"].to_numpy().astype(np.int64)
        self._prices = ordered["exec_price"].to_numpy().astype(np.float64)
        # A sell print's share quantity is its notional at the execution price.
        # An unusable price yields a non-finite share count that
        # :meth:`sells_between` filters out; ``first_after`` keeps its exact
        # time/price behaviour and never reads this array.
        costs = ordered["cost_usd"].to_numpy().astype(np.float64)
        with np.errstate(divide="ignore", invalid="ignore"):
            self._shares = np.abs(costs) / self._prices

    def _slice(self, group: tuple[int, int]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        start, end = group
        return (
            self._times[start:end],
            self._prices[start:end],
            self._shares[start:end],
        )

    def first_after(
        self, wallet: str, token_id: int, *, after_ts: int, before_ts: int
    ) -> tuple[int, float] | None:
        span = self._groups.get((str(wallet), int(token_id)))
        if span is None:
            return None
        times, prices, _shares = self._slice(span)
        position = int(np.searchsorted(times, after_ts, side="right"))
        if position >= len(times):
            return None
        stamp = int(times[position])
        if stamp >= before_ts:
            return None
        return stamp, float(prices[position])

    def sells_between(
        self, wallet: str, token_id: int, *, after_ts: int, before_ts: int
    ) -> tuple[tuple[int, float, float], ...]:
        """Eligible sell prints as ``(ts, price, shares)`` (frozen signature).

        ``shares`` is the print's share quantity, derived from the tape's
        notional and execution price.  Order is the index order: timestamp,
        execution price, then notional.

        Unlike :meth:`first_after`, the upper bound is inclusive:
        ``after_ts < ts <= before_ts``.  Prints with a non-finite or
        non-positive price or share quantity are skipped.  Read-only.
        """

        span = self._groups.get((str(wallet), int(token_id)))
        if span is None:
            return ()
        times, prices, shares = self._slice(span)
        left = int(np.searchsorted(times, int(after_ts), side="right"))
        right = int(np.searchsorted(times, int(before_ts), side="right"))
        eligible: list[tuple[int, float, float]] = []
        for position in range(left, right):
            print_ts = int(times[position])
            price = float(prices[position])
            quantity = float(shares[position])
            if not math.isfinite(price) or price <= 0.0:
                continue
            if not math.isfinite(quantity) or quantity <= 0.0:
                continue
            eligible.append((print_ts, price, quantity))
        return tuple(eligible)

    def missed_close_count(
        self,
        seen: set[tuple[str, int]],
        signal_keys: set[tuple[str, int]] | None = None,
    ) -> int:
        """Sells in tokens the copy signalled but never held: missed closes."""

        return sum(
            end - start
            for key, (start, end) in self._groups.items()
            if key not in seen and (signal_keys is None or key in signal_keys)
        )


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------


def profiled_price(
    reference: float, *, is_buy: bool, slippage_bps: float, min_abs_slippage: float
) -> float:
    """The frozen profile formula: slip, then clamp to ``[tick, 1 - tick]``."""

    if not (0.0 < reference < 1.0):
        raise ValueError(f"reference price must be inside (0, 1): {reference!r}")
    slip = max(reference * float(slippage_bps) / 10_000.0, float(min_abs_slippage))
    value = reference + slip if is_buy else reference - slip
    return max(TICK, min(1.0 - TICK, value))


def delay_deadline(signal_ts: int, delay: int | None) -> int:
    """Epoch second at which the copy may first trade."""

    if delay is None:
        return (int(signal_ts) // 60) * 60 + 60
    return int(signal_ts) + int(delay)


def simulate_fills(
    signals: pl.DataFrame,
    *,
    prints: PrintIndex,
    sells: SellIndex,
    delay: int | None,
    price_band: float | None = None,
) -> list[dict[str, Any]]:
    """Run one delay level, returns one row per opened copy position.

    The simulation carries the raw (unslipped) entry and exit prices.  Profiles
    are applied afterwards, so one fill simulation serves every profile.
    """

    # The entry bound and the resolution bound come from these columns.  A
    # missing column must not read as a null value (no bound at all), so the
    # caller is refused.  A null value in a present column keeps its meaning.
    missing_columns = [
        name for name in ("window_end", "resolved_ts") if name not in signals.columns
    ]
    if missing_columns:
        raise ValueError(
            f"simulate_fills signals are missing required columns: {missing_columns}"
        )
    if signals.height == 0:
        return []
    signal_keys = set(
        zip(signals["wallet"].to_list(), signals["token_id"].to_list())
    )
    rows = signals.iter_rows(named=True)
    seen: set[tuple[str, int]] = set()
    trades: list[dict[str, Any]] = []
    open_heap: list[tuple[int, float, int]] = []
    open_cost = 0.0
    open_positions = 0
    cash = PAPER_BANKROLL_USD
    market_used: dict[int, float] = {}
    token_used: dict[tuple[str, int], float] = {}
    counters: dict[str, int] = {
        "signals": 0,
        "filled": 0,
        "missed": 0,
        "duplicate_position": 0,
        "token_cap": 0,
        "market_cap": 0,
        "total_exposure_cap": 0,
        "cash": 0,
        "unresolved": 0,
        "capacity_capped": 0,
        "partial": 0,
        "exit_missed": 0,
        "exit_partial": 0,
        "exit_partial_settled": 0,
        "max_positions": 0,
        "below_minimum": 0,
        "missed_close": 0,
    }

    for row in rows:
        timestamp = int(row["timestamp"])
        while open_heap and open_heap[0][0] <= timestamp:
            _exit_ts, cost, index = heapq.heappop(open_heap)
            open_cost -= cost
            open_positions -= 1
            if index < len(trades):
                cash += float(trades[index]["_proceeds"])
        counters["signals"] += 1
        key = (str(row["wallet"]), int(row["token_id"]))
        if key in seen:
            counters["duplicate_position"] += 1
            continue
        if open_positions >= MAX_CONCURRENT_POSITIONS:
            counters["max_positions"] += 1
            continue

        target = min(
            FIXED_STAKE_USD,
            CAP_FRACTION * float(row["signal_cost_usd"]),
        )
        remaining_token = TOKEN_CAP_USD - token_used.get(key, 0.0)
        remaining_market = MARKET_CAP_USD - market_used.get(int(row["condition_code"]), 0.0)
        remaining_total = TOTAL_OPEN_COST_CAP_USD - open_cost
        if cash <= 0.01:
            counters["cash"] += 1
            continue
        target = min(target, remaining_token, remaining_market, remaining_total, cash)
        if target <= 0.01:
            if remaining_token <= 0.01:
                counters["token_cap"] += 1
            elif remaining_market <= 0.01:
                counters["market_cap"] += 1
            elif remaining_total <= 0.01:
                counters["total_exposure_cap"] += 1
            else:
                counters["below_minimum"] += 1
            continue

        deadline = delay_deadline(timestamp, delay)
        walked = prints.walk(
            int(row["token_id"]),
            start_ts=deadline,
            target_usd=target,
            signal_ts=timestamp,
            price_band=price_band,
            reference_price=float(row["signal_price"]),
            window_end_ts=(
                None if row.get("window_end") is None else int(row["window_end"])
            ),
            resolved_ts=(
                None if row.get("resolved_ts") is None else int(row["resolved_ts"])
            ),
        )
        if walked is None:
            counters["missed"] += 1
            continue
        raw_entry, filled_usd, shares, used, first_price, _first_ts, last_ts = walked
        entry_fill_ts = int(last_ts)
        entry_cost = filled_usd
        partial = filled_usd < target - 0.01
        if partial:
            counters["partial"] += 1
            counters["capacity_capped"] += 1

        (
            _exit_ts,
            _exit_kind,
            raw_exit,
            exit_ts,
            exit_fill_used,
            sell_missed,
        ) = _resolve_exit(
            row,
            shares=shares,
            entry_fill_ts=entry_fill_ts,
            sells=sells,
            prints=prints,
            delay=delay,
            price_band=price_band,
        )
        if sell_missed:
            counters["exit_missed"] += 1
        # Share split of the position, mirroring sltp's trade shape: the sold
        # leg, the leg settled at the market's known price, and the leg with no
        # price at all.  Exactly one of the three carries the whole position.
        sold_shares = 0.0
        settled_shares = 0.0
        unresolved_shares = 0.0
        remainder_kind: str | None = None
        settlement_price: float | None = None
        known_settlement = _known_settlement(row)
        if _exit_kind == "unresolved":
            counters["unresolved"] += 1
            unresolved_shares = float(shares)
        elif _exit_kind == "sell" and exit_fill_used < shares - 1e-9:
            counters["exit_partial"] += 1
            sold_shares = float(exit_fill_used)
            remainder = float(shares) - sold_shares
            if known_settlement is not None:
                # The sold leg books at its walked price; the unsold remainder
                # settles at the market's known 0/1 price, so the trade stays.
                # Cash is released only once the remainder settles.
                counters["exit_partial_settled"] += 1
                remainder_kind = "settlement"
                settled_shares = remainder
                settlement_price = known_settlement
                exit_ts = max(
                    int(exit_ts), _settlement_stamp(row, entry_fill_ts)
                )
            else:
                # Settlement unknown: the unsold remainder cannot be priced
                # honestly, so the whole trade is excluded rather than blended.
                # This rule is pending the owner's decision.
                remainder_kind = "unresolved"
                unresolved_shares = remainder
                _exit_kind = "unresolved"
                raw_exit = float("nan")
                counters["unresolved"] += 1
        elif _exit_kind == "sell":
            sold_shares = float(shares)
        else:
            # A settlement exit (no wallet sell): the whole position settles.
            settled_shares = float(shares)
            settlement_price = float(raw_exit)

        delay_bps = None
        if math.isfinite(float(first_price)) and float(row["signal_price"]) > 0:
            delay_bps = 10_000.0 * (first_price - float(row["signal_price"])) / float(row["signal_price"])

        trade = {
            "wallet": str(row["wallet"]),
            "condition_id": str(row["condition_id"]),
            "condition_code": int(row["condition_code"]),
            "token_symbol": str(row["token_symbol"]),
            "token_id": int(row["token_id"]),
            "decision_month": str(row["decision_month"]),
            "signal_ts": timestamp,
            "signal_month": month_label(timestamp),
            "entry_ts": entry_fill_ts,
            "raw_entry": float(raw_entry),
            "shares": float(shares),
            "entry_cost_usd": float(entry_cost),
            "exit_kind": _exit_kind,
            "exit_ts": int(exit_ts),
            "raw_exit": float(raw_exit),
            "shares_sold": float(sold_shares),
            "shares_settled": float(settled_shares),
            "shares_unresolved": float(unresolved_shares),
            "remainder_kind": remainder_kind,
            "settlement_price": settlement_price,
            "partial_exit": remainder_kind is not None and sold_shares > 0.0,
            "capacity_capped": partial,
            "walk_prints": int(used),
            "delay_move_bps": delay_bps,
        }
        if _exit_kind == "unresolved":
            # No proceeds and no net, but the stake is returned to cash when the
            # slot is released: ``_proceeds`` carries the cash returned.
            trade["_proceeds"] = float(entry_cost)
            trade["_net"] = 0.0
        elif remainder_kind == "settlement":
            # Partially settled: the sold leg at its walked price plus the
            # settled remainder at the known price.  Raw (unslipped) prices, as
            # for every other exit; profiles apply slippage to the sold leg only.
            trade["_proceeds"] = (
                sold_shares * float(raw_exit) + settled_shares * float(settlement_price)
            )
            trade["_net"] = trade["_proceeds"] - entry_cost
        elif _exit_kind == "settlement":
            trade["_proceeds"] = float(shares) * float(raw_exit)
            trade["_net"] = trade["_proceeds"] - entry_cost
        else:
            trade["_proceeds"] = float(shares) * float(raw_exit)
            trade["_net"] = trade["_proceeds"] - entry_cost
        trade["_index"] = len(trades)
        trades.append(trade)
        seen.add(key)
        counters["filled"] += 1
        market_used[int(row["condition_code"])] = (
            market_used.get(int(row["condition_code"]), 0.0) + entry_cost
        )
        token_used[key] = token_used.get(key, 0.0) + entry_cost
        open_cost += entry_cost
        open_positions += 1
        cash -= entry_cost
        heapq.heappush(open_heap, (int(exit_ts), entry_cost, len(trades) - 1))

    for trade in trades:
        trade.pop("_index", None)
        trade.pop("_proceeds", None)
        trade.pop("_net", None)
    counters["missed_close"] = sells.missed_close_count(seen, signal_keys)
    trades.append({"__counters__": counters})  # type: ignore[arg-type]
    return trades


def _window_end(row: Mapping[str, Any], entry_fill_ts: int) -> int:
    """The signal's window end, always after the copy's own entry."""

    window_end = int(row["window_end"]) if row.get("window_end") is not None else entry_fill_ts
    if window_end <= entry_fill_ts:
        window_end = entry_fill_ts + 1
    return window_end


def _known_settlement(row: Mapping[str, Any]) -> float | None:
    """The market's settlement price when it is known and finite, else ``None``."""

    settlement = row.get("token_settlement")
    if not bool(row.get("settlement_known")) or settlement is None:
        return None
    if not math.isfinite(float(settlement)):
        return None
    return float(settlement)


def _settlement_stamp(row: Mapping[str, Any], entry_fill_ts: int) -> int:
    """Epoch second at which the token settles: resolution, else window end."""

    resolution = row.get("resolved_ts")
    stamp = int(resolution) if resolution is not None else _window_end(row, entry_fill_ts)
    return max(stamp, int(entry_fill_ts))


def _resolve_exit(
    row: Mapping[str, Any],
    *,
    shares: float,
    entry_fill_ts: int,
    sells: SellIndex,
    prints: PrintIndex,
    delay: int | None,
    price_band: float | None = None,
) -> tuple[int, str, float, int, float, bool]:
    """Return ``(exit_ts, kind, raw_exit_price, exit_ts_epoch, shares_sold,
    sell_missed)``.

    A wallet sell before the copy's own delayed entry is not an exit: the copy
    did not hold the token yet.  The first eligible sell is strictly after
    ``entry_fill_ts``.
    """

    wallet = str(row["wallet"])
    token_id = int(row["token_id"])
    resolution = row.get("resolved_ts")
    window_end = _window_end(row, entry_fill_ts)
    # A wallet sell at or after the market's resolution is not an exit: the
    # token was already settled.  Bound the search by the earlier of the two.
    effective_end = (
        window_end if resolution is None else min(window_end, int(resolution))
    )

    sell_missed = False
    sell = sells.first_after(
        wallet, token_id, after_ts=entry_fill_ts, before_ts=effective_end
    )
    if sell is not None:
        sell_ts, sell_price = sell
        deadline = delay_deadline(sell_ts, delay)
        consumed: list[tuple[int, float]] = []
        walked = prints.walk_shares(
            token_id,
            start_ts=deadline,
            shares=float(shares),
            signal_ts=sell_ts,
            price_band=price_band,
            reference_price=float(sell_price),
            consumed=consumed,
        )
        if walked is not None:
            raw_exit, sold_shares, _used, _first_ts, last_ts = walked
            # Only bound the fill when the market actually resolved: without a
            # resolution stamp the historical window semantics are unchanged,
            # so a print after ``window_end`` is still accepted there.
            #
            # The two bounds differ on purpose.  ``window_end`` (the end of the
            # evaluation window) is inclusive for a print: a fill stamped
            # exactly at it is inside the window.  The resolution second is
            # exclusive: a print at or after it is not tradeable.  Conflating
            # them via ``min(...)`` rejected fills landing on ``window_end``
            # whenever the market resolved later.
            if resolution is None:
                outside = False
            else:
                outside = int(last_ts) > int(window_end) or int(last_ts) >= int(
                    resolution
                )
            if not outside:
                return (
                    int(last_ts),
                    "sell",
                    float(raw_exit),
                    int(last_ts),
                    float(sold_shares),
                    False,
                )
            if outside:
                # The rejected fill is not a trade: its prints stay available.
                prints.restore(consumed)
        # A sell that cannot be filled inside the evaluation window is recorded
        # as a missed exit and the position is held to settlement, never priced
        # at a fabricated print.
        sell_missed = True
    settled = _known_settlement(row)
    if settled is not None:
        stamp = _settlement_stamp(row, entry_fill_ts)
        return stamp, "settlement", settled, stamp, float(shares), sell_missed
    stamp = _settlement_stamp(row, entry_fill_ts)
    return stamp, "unresolved", float("nan"), stamp, 0.0, sell_missed


class ProfileValues(NamedTuple):
    """One raw fill row's profiled numbers, computed without a row dict."""

    fill_entry: float
    entry_cost_usd: float
    fill_exit: float | None
    proceeds_usd: float | None
    gross_pnl_usd: float | None
    slippage_cost_usd: float | None
    net_pnl_excl_fees_usd: float | None
    closed: bool


def profile_values(
    trade: Mapping[str, Any], profile: str
) -> ProfileValues | None:
    """The nine numbers ``apply_profile`` derives, computed once, without a row dict.

    Returns ``None`` for a ``"__counters__"`` row.  Raises ``ValueError`` for an
    unknown profile, exactly as ``apply_profile`` does.
    """

    if profile not in PROFILE_TABLE:
        raise ValueError(f"unknown profile: {profile!r}")
    if "__counters__" in trade:
        return None
    spec = PROFILE_TABLE[profile]
    slippage_bps = float(spec["slippage_bps"])
    min_abs = float(spec["min_abs_slippage"])
    raw_entry = float(trade["raw_entry"])
    shares = float(trade["shares"])
    fill_entry = profiled_price(
        raw_entry, is_buy=True, slippage_bps=slippage_bps, min_abs_slippage=min_abs
    )
    entry_cost = shares * fill_entry
    entry_slip = shares * (fill_entry - raw_entry)
    kind = str(trade["exit_kind"])
    if kind == "unresolved":
        return ProfileValues(
            fill_entry=fill_entry,
            entry_cost_usd=entry_cost,
            fill_exit=None,
            proceeds_usd=None,
            gross_pnl_usd=None,
            slippage_cost_usd=None,
            net_pnl_excl_fees_usd=None,
            closed=False,
        )
    raw_exit = float(trade["raw_exit"])
    if kind == "sell":
        # A partial exit with a settled remainder: the sold leg is the walked
        # shares at the profiled sell price; the settled leg is at the known
        # price with no slippage.  Trades without the field (sltp legs, full
        # sells) have no settled shares and take the exact original arithmetic.
        settled_shares = float(trade.get("shares_settled") or 0.0)
        sold_shares = shares - settled_shares
        fill_exit = profiled_price(
            raw_exit, is_buy=False, slippage_bps=slippage_bps, min_abs_slippage=min_abs
        )
        exit_slip = sold_shares * (raw_exit - fill_exit)
        gross = sold_shares * (raw_exit - raw_entry)
        proceeds = sold_shares * fill_exit
        if settled_shares > 0.0:
            settle = float(trade["settlement_price"])
            gross += settled_shares * (settle - raw_entry)
            proceeds += settled_shares * settle
    else:
        fill_exit = raw_exit
        exit_slip = 0.0
        gross = shares * (raw_exit - raw_entry)
        proceeds = shares * raw_exit
    slip = entry_slip + exit_slip
    return ProfileValues(
        fill_entry=fill_entry,
        entry_cost_usd=entry_cost,
        fill_exit=fill_exit,
        proceeds_usd=proceeds,
        gross_pnl_usd=gross,
        slippage_cost_usd=slip,
        net_pnl_excl_fees_usd=gross - slip,
        closed=True,
    )


def _execution_source(profile: str) -> str:
    """Per-fill execution source.

    The tape carries no L2 book data, so a Book fill is always priced by its
    Conservative fallback and is counted as one.
    """

    return "conservative_fallback" if profile == "Book" else profile


def apply_profile(
    trades: Sequence[Mapping[str, Any]], profile: str
) -> tuple[list[dict[str, Any]], float, float]:
    """Apply one execution profile to raw fill rows.

    Returns ``(rows, total_slippage_usd, total_entry_cost_usd)``.  Fees are
    null: the tape has no fee column.
    """

    if profile not in PROFILE_TABLE:
        raise ValueError(f"unknown profile: {profile!r}")
    execution_source = _execution_source(profile)
    rows: list[dict[str, Any]] = []
    total_slip = 0.0
    total_entry = 0.0
    for trade in trades:
        values = profile_values(trade, profile)
        if values is None:
            continue
        if not values.closed:
            rows.append(
                {
                    **{k: v for k, v in trade.items() if not k.startswith("_")},
                    "profile": profile,
                    "execution_source": execution_source,
                    "fill_entry": values.fill_entry,
                    "entry_cost_usd_profiled": values.entry_cost_usd,
                    "gross_pnl_usd": None,
                    "slippage_cost_usd": None,
                    "net_pnl_excl_fees_usd": None,
                    "fees_usd": None,
                    "exit_fill": None,
                    "proceeds_usd": None,
                }
            )
            continue
        rows.append(
            {
                **{k: v for k, v in trade.items() if not k.startswith("_")},
                "profile": profile,
                "execution_source": execution_source,
                "fill_entry": values.fill_entry,
                "entry_cost_usd_profiled": values.entry_cost_usd,
                "exit_fill": values.fill_exit,
                "proceeds_usd": values.proceeds_usd,
                "gross_pnl_usd": values.gross_pnl_usd,
                "slippage_cost_usd": values.slippage_cost_usd,
                "net_pnl_excl_fees_usd": values.net_pnl_excl_fees_usd,
                "fees_usd": None,
            }
        )
        slip = values.slippage_cost_usd
        assert slip is not None  # a closed row always carries a slippage cost
        total_slip += slip
        total_entry += values.entry_cost_usd
    return rows, total_slip, total_entry


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


def monthly_table(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Net PnL by exit month; unresolved rows are excluded, not zeroed."""

    buckets: dict[str, dict[str, float]] = {}
    for row in rows:
        net = row.get("net_pnl_excl_fees_usd")
        if net is None:
            continue
        month = month_label(int(row["exit_ts"]))
        bucket = buckets.setdefault(
            month,
            {"gross_pnl_usd": 0.0, "slippage_cost_usd": 0.0, "net_pnl_excl_fees_usd": 0.0, "trades_closed": 0.0},
        )
        bucket["gross_pnl_usd"] += float(row["gross_pnl_usd"])
        bucket["slippage_cost_usd"] += float(row["slippage_cost_usd"])
        bucket["net_pnl_excl_fees_usd"] += float(net)
        bucket["trades_closed"] += 1.0
    result: list[dict[str, Any]] = []
    for month in sorted(buckets):
        bucket = buckets[month]
        result.append(
            {
                "month": month,
                "trades_closed": int(bucket["trades_closed"]),
                "gross_pnl_usd": _round(bucket["gross_pnl_usd"]),
                "slippage_cost_usd": _round(bucket["slippage_cost_usd"]),
                "net_pnl_excl_fees_usd": _round(bucket["net_pnl_excl_fees_usd"]),
                "net_roi_on_bankroll": _round(bucket["net_pnl_excl_fees_usd"] / PAPER_BANKROLL_USD),
            }
        )
    return result


def concentration(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Top-wallet and top-month share of total absolute net PnL."""

    wallets: dict[str, float] = {}
    signed: dict[str, float] = {}
    months: dict[str, float] = {}
    for row in rows:
        net = row.get("net_pnl_excl_fees_usd")
        if net is None:
            continue
        value = abs(float(net))
        wallet = str(row["wallet"])
        wallets[wallet] = wallets.get(wallet, 0.0) + value
        signed[wallet] = signed.get(wallet, 0.0) + float(net)
        month = month_label(int(row["exit_ts"]))
        months[month] = months.get(month, 0.0) + value
    total_wallet = math.fsum(wallets.values())
    total_month = math.fsum(months.values())
    return {
        "total_abs_pnl_usd": _round(total_wallet),
        "top_wallet_abs_share": None if total_wallet <= 0 else _round(max(wallets.values()) / total_wallet),
        "top_month_abs_share": None if total_month <= 0 else _round(max(months.values()) / total_month),
        "wallet_contributions": [
            {
                "wallet": wallet,
                "net_pnl_excl_fees_usd": _round(signed.get(wallet, 0.0)),
                "abs_pnl_usd": _round(value),
                "abs_share": None if total_wallet <= 0 else _round(value / total_wallet),
            }
            for wallet, value in sorted(wallets.items(), key=lambda item: (-item[1], item[0]))
        ],
        "month_contributions": [
            {"month": month, "abs_net_pnl_usd": _round(value), "abs_share": None if total_month <= 0 else _round(value / total_month)}
            for month, value in sorted(months.items())
        ],
    }


def drawdown(rows: Sequence[Mapping[str, Any]]) -> dict[str, float | None]:
    """Max drawdown of the cumulative net PnL curve, ordered by exit time."""

    closed = [row for row in rows if row.get("net_pnl_excl_fees_usd") is not None]
    closed.sort(key=lambda row: (int(row["exit_ts"]), str(row["wallet"])))
    cumulative = 0.0
    peak = 0.0
    worst = 0.0
    for row in closed:
        cumulative += float(row["net_pnl_excl_fees_usd"])
        peak = max(peak, cumulative)
        worst = min(worst, cumulative - peak)
    return {
        "max_drawdown_usd": _round(worst),
        "max_drawdown_pct_bankroll": _round(worst / PAPER_BANKROLL_USD),
    }


def summarise_run(
    rows: Sequence[Mapping[str, Any]],
    counters: Mapping[str, int],
    *,
    delay: int | None,
    profile: str,
    total_slippage_usd: float,
    total_entry_cost_usd: float,
) -> dict[str, Any]:
    """One cohort x delay x profile summary."""

    filled = int(counters.get("filled", 0))
    capacity_capped = int(counters.get("capacity_capped", 0))
    net_values = [float(row["net_pnl_excl_fees_usd"]) for row in rows if row.get("net_pnl_excl_fees_usd") is not None]
    gross_values = [float(row["gross_pnl_usd"]) for row in rows if row.get("gross_pnl_usd") is not None]
    net = math.fsum(net_values)
    gross = math.fsum(gross_values)
    delay_moves = [float(row["delay_move_bps"]) for row in rows if row.get("delay_move_bps") is not None]
    monthly = monthly_table(rows)
    conc = concentration(rows)
    dd = drawdown(rows)
    # Counted from the priced fills, never asserted: a fill with no
    # execution_source was not priced here and is not counted.
    priced_sources = [row["execution_source"] for row in rows if row.get("execution_source") is not None]
    fallback_fills = sum(1 for source in priced_sources if source == "conservative_fallback")
    fallback_rate = None if not priced_sources else _round(fallback_fills / len(priced_sources))
    if profile == "Book":
        # Run-level: the tape has no book coverage, so with no priced fills the
        # run still reports the Conservative fallback (no fill-level rate exists).
        all_fallback = fallback_rate is None or fallback_rate == 1.0
        effective = "Conservative" if all_fallback else "Book"
        reason = "no_book_coverage" if all_fallback else None
    else:
        effective = profile
        reason = None
    return {
        "delay": DELAY_LABELS.get(delay, str(delay)),
        "delay_seconds": delay,
        "profile": profile,
        "effective_profile": effective,
        "fallback_reason": reason,
        "fallback_rate": fallback_rate,
        "book_coverage_window": None,
        "fee_status": "not available",
        "signals": int(counters.get("signals", 0)),
        "filled_signals": filled,
        "missed_signals": int(counters.get("missed", 0)),
        "filled_fraction": None if counters.get("signals", 0) == 0 else _round(filled / counters["signals"]),
        "partial_fills": int(counters.get("partial", 0)),
        "capacity_capped_signals": capacity_capped,
        "capacity_capped_fraction": None if filled == 0 else _round(capacity_capped / filled),
        "duplicate_position_skips": int(counters.get("duplicate_position", 0)),
        "token_cap_skips": int(counters.get("token_cap", 0)),
        "market_cap_skips": int(counters.get("market_cap", 0)),
        "total_exposure_cap_skips": int(counters.get("total_exposure_cap", 0)),
        "cash_skips": int(counters.get("cash", 0)),
        "max_position_skips": int(counters.get("max_positions", 0)),
        "below_minimum_skips": int(counters.get("below_minimum", 0)),
        "missed_closes": int(counters.get("missed_close", 0)),
        "unresolved_positions": int(counters.get("unresolved", 0)),
        "exit_partial_settled": int(counters.get("exit_partial_settled", 0)),
        "exit_missed": int(counters.get("exit_missed", 0)),
        "exit_partial": int(counters.get("exit_partial", 0)),
        "gross_pnl_usd": _round(gross),
        "slippage_cost_usd": _round(total_slippage_usd),
        "net_pnl_excl_fees_usd": _round(net),
        "fees_usd": None,
        "net_roi_on_bankroll": _round(net / PAPER_BANKROLL_USD),
        "cost_bps": None if total_entry_cost_usd <= 0 else _round(10_000.0 * total_slippage_usd / total_entry_cost_usd),
        "turnover_x": _round(total_entry_cost_usd / PAPER_BANKROLL_USD),
        "trades_closed": len(net_values),
        "max_drawdown_usd": dd["max_drawdown_usd"],
        "max_drawdown_pct_bankroll": dd["max_drawdown_pct_bankroll"],
        "top_wallet_abs_share": conc["top_wallet_abs_share"],
        "top_month_abs_share": conc["top_month_abs_share"],
        "mean_delay_move_bps": None if not delay_moves else _round(math.fsum(delay_moves) / len(delay_moves)),
        "median_delay_move_bps": None if not delay_moves else _round(float(np.median(delay_moves))),
        "monthly": monthly,
        "wallet_contributions": conc["wallet_contributions"],
        "month_contributions": conc["month_contributions"],
    }


def aggregate_monthly(monthly: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Mean/sd/NW t/power/MDE of the monthly net ROI series.

    Reuses the Experiment C aggregate so the arithmetic is identical.  Values
    are ROI fractions; the helper reports percentage points.
    """

    from backend.data.factors.adaptive import summarise_adaptive

    values = [
        float(row["net_pnl_excl_fees_usd"]) / PAPER_BANKROLL_USD
        for row in monthly
        if row.get("net_pnl_excl_fees_usd") is not None
    ]
    return summarise_adaptive(values, alpha=GATE_ALPHA)


def robustness_cuts(monthly: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Drop-largest and two pre-declared exclusion cuts on the monthly path."""

    def mean_without(predicate) -> float | None:
        values = [
            float(row["net_roi_on_bankroll"])
            for row in monthly
            if row.get("net_roi_on_bankroll") is not None and predicate(row)
        ]
        if not values:
            return None
        return _round(math.fsum(values) / len(values))

    largest = None
    if monthly:
        largest = max(monthly, key=lambda row: abs(float(row.get("net_pnl_excl_fees_usd") or 0.0)))
    return {
        "drop_largest_month": None if largest is None else mean_without(lambda row: row is not largest),
        "exclude_2026_01": mean_without(lambda row: row["month"] != "2026-01"),
        "exclude_2026_08": mean_without(lambda row: row["month"] != "2026-08"),
        "largest_month": None if largest is None else largest["month"],
    }


def gate_for(
    *,
    conservative: Mapping[str, Any],
    stress: Mapping[str, Any],
    primary_delay_seconds: int = PRIMARY_DELAY_SECONDS,
) -> dict[str, Any]:
    """The pre-declared scoping gate.  Not a verdict."""

    checks = {
        "net_positive_conservative": float(conservative.get("net_pnl_excl_fees_usd") or 0.0) > 0,
        "net_positive_stress": float(stress.get("net_pnl_excl_fees_usd") or 0.0) > 0,
        "capacity": _at_most(conservative.get("capacity_capped_fraction"), GATE_MAX_CAPACITY_FRACTION),
        "wallet_concentration": _at_most(conservative.get("top_wallet_abs_share"), GATE_MAX_CONCENTRATION),
        "month_concentration": _at_most(conservative.get("top_month_abs_share"), GATE_MAX_CONCENTRATION),
        "enough_months": len(conservative.get("monthly") or []) >= GATE_MIN_MONTHS,
        "enough_signals": int(conservative.get("filled_signals") or 0) >= GATE_MIN_SIGNALS,
    }
    if not checks["enough_signals"]:
        label = "inconclusive_insufficient_signals"
    elif not checks["net_positive_conservative"]:
        label = "not_feasible_under_assumptions"
    elif all(checks.values()):
        label = "feasible_under_assumptions"
    else:
        label = "inconclusive"
    return {
        "primary_delay_seconds": primary_delay_seconds,
        "checks": checks,
        "result": label,
        "scope": "scoping gate, not a verdict",
    }


def _round(value: float) -> float:
    if not math.isfinite(float(value)):
        return value  # type: ignore[return-value]
    rounded = round(float(value), 6)
    return 0.0 if rounded == 0 else rounded


def _at_most(value: Any, threshold: float) -> bool:
    if value is None:
        return False
    return float(value) <= float(threshold)
