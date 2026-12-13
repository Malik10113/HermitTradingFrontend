"""Expanding-window wallet history for the copy-trade entry study.

Every metric for a wallet at signal time ``t`` uses only lots whose outcome was
available by ``t``: ``resolved_ts <= t`` (inclusive at the boundary).  The
window is expanding from the wallet's first resolved lot (no fixed lookback) and
there is no full-sample fit.  Settlement ROI marks buy lots to settlement; the
sell edge is reported separately so a wallet's exits are never silently blended
into a hold-to-settlement number.

The tape index ``resolved_ts`` is future information for the trade it labels.
It is allowed here only as a label-availability gate: a lot whose outcome was
not yet available at ``t`` never contributes to any metric at ``t``, even when
its trade timestamp is earlier.  No metric value is derived from ``resolved_ts``:
``holding_seconds`` is ``first_sell_ts - buy_ts`` only when that sell print is
at or before the lot's own ``resolved_ts``, and is ``None`` otherwise.  The
``sell_ts <= resolved_ts`` guard keeps the exit print inside the lot's realised
window, so the ``resolved_ts <= t`` gate also proves the sell happened by ``t``.
``avg_holding_seconds`` is therefore the mean first-sell holding over closed
lots and ``None`` when no lot was sold.

Research only: no orders, no venue credentials, no profitability claim.
"""

from __future__ import annotations

import collections.abc
import math
from bisect import bisect_right
from dataclasses import dataclass
from typing import Any, Sequence

#: Pre-registered calibration/performance buckets for wallet entry prices.
HISTORY_PRICE_BUCKETS: tuple[float, ...] = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)

_MISSING = object()


@dataclass(frozen=True)
class HistorySpec:
    """Frozen expanding-window parameters."""

    min_settled_lots: int = 20
    shrink_lots: float = 20.0
    price_buckets: tuple[float, ...] = HISTORY_PRICE_BUCKETS
    #: ``None`` is an expanding window from the first resolved lot.
    window_seconds: int | None = None


@dataclass(frozen=True)
class WalletLot:
    """One wallet BUY lot, marked to settlement."""

    wallet: str
    resolved_ts: int
    cost_usd: float
    price: float
    outcome: float
    league: str
    condition_id: str
    token_id: int
    holding_seconds: int | None


@dataclass(frozen=True)
class WalletSell:
    """One wallet SELL observation, marked against the token's settlement value."""

    wallet: str
    resolved_ts: int
    shares: float
    price: float
    outcome: float
    condition_id: str


@dataclass(frozen=True)
class WalletHistory:
    """Point-in-time wallet score.  ``None`` means "not available", never zero."""

    settled_lots: int
    settlement_roi: float | None
    settlement_roi_shrunk: float | None
    brier: float | None
    calibration_error: float | None
    avg_holding_seconds: float | None
    sell_count: int
    sell_edge_per_share: float | None
    insufficient_history: bool


def _is_pandas_frame(frame: object) -> bool:
    """True for a pandas ``DataFrame``; duck-typed when pandas is not importable."""

    try:
        import pandas as pd  # type: ignore[import-untyped]
    except ImportError:
        pd = None
    if pd is not None:
        return isinstance(frame, pd.DataFrame)
    return (
        callable(getattr(frame, "to_dict", None))
        and getattr(frame, "columns", None) is not None
    )


def _rows(frame: object) -> list[object]:
    """Return frame rows as mapping/attribute objects.

    Accepts a Polars ``DataFrame`` (``iter_rows(named=True)``), a pandas
    ``DataFrame`` (converted with ``to_dict('records')``) and any sequence of
    mapping-like rows.  Any other type raises ``ValueError`` rather than being
    read as an empty or partial frame.
    """

    iter_rows = getattr(frame, "iter_rows", None)
    if callable(iter_rows):
        return list(iter_rows(named=True))
    if _is_pandas_frame(frame):
        return list(frame.to_dict("records"))  # type: ignore[attr-defined]
    if isinstance(frame, collections.abc.Sequence) and not isinstance(
        frame, (str, bytes, bytearray)
    ):
        return list(frame)
    raise ValueError(
        f"unsupported frame type {type(frame).__name__}: expected a Polars or "
        "pandas DataFrame or a sequence of row mappings"
    )


def _field(row: object, name: str) -> object:
    if isinstance(row, dict):
        return row[name] if name in row else _MISSING
    getter = getattr(row, "get", None)
    if callable(getter):
        try:
            return getter(name, _MISSING)
        except TypeError:
            pass
    return getattr(row, name, _MISSING)


def _int(value: object) -> int | None:
    if value is _MISSING or value is None or isinstance(value, bool):
        return None
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result


def _float(value: object) -> float | None:
    if value is _MISSING or value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _settlement_known(row: object) -> bool:
    value = _field(row, "settlement_known")
    if value is _MISSING or value is None:
        return False
    return bool(value)


def _text(value: object) -> str | None:
    if value is _MISSING or value is None:
        return None
    return str(value)


def _buy_record(row: object) -> tuple[object, ...] | None:
    """Normalise one BUY row, or ``None`` when the row must be dropped."""

    if not _settlement_known(row):
        return None
    wallet = _text(_field(row, "wallet"))
    condition_id = _text(_field(row, "condition_id"))
    league = _text(_field(row, "league"))
    token_id = _int(_field(row, "token_id"))
    timestamp = _int(_field(row, "timestamp"))
    resolved_ts = _int(_field(row, "resolved_ts"))
    price = _float(_field(row, "exec_price"))
    cost = _float(_field(row, "cost_usd"))
    outcome = _float(_field(row, "token_settlement"))
    if (
        wallet is None
        or condition_id is None
        or league is None
        or token_id is None
        or timestamp is None
        or resolved_ts is None
        or price is None
        or cost is None
        or outcome is None
    ):
        return None
    if not (0.0 < price < 1.0) or not (cost > 0.0):
        return None
    if outcome not in (0.0, 1.0):
        return None
    return (
        wallet,
        int(resolved_ts),
        float(cost),
        float(price),
        float(outcome),
        league,
        condition_id,
        int(token_id),
        int(timestamp),
    )


def _sell_record(row: object) -> tuple[object, ...] | None:
    """Normalise one SELL row, or ``None`` when the row must be dropped.

    The tape records a SELL as a negative cash flow, so ``cost_usd`` is
    typically negative while ``usd_amount`` is positive.  Shares are therefore
    ``abs(cost_usd) / exec_price``; only a zero (or unavailable) cost is
    unusable.
    """

    if not _settlement_known(row):
        return None
    wallet = _text(_field(row, "wallet"))
    condition_id = _text(_field(row, "condition_id"))
    token_id = _int(_field(row, "token_id"))
    timestamp = _int(_field(row, "timestamp"))
    resolved_ts = _int(_field(row, "resolved_ts"))
    price = _float(_field(row, "exec_price"))
    cost = _float(_field(row, "cost_usd"))
    outcome = _float(_field(row, "token_settlement"))
    if (
        wallet is None
        or condition_id is None
        or timestamp is None
        or resolved_ts is None
        or price is None
        or cost is None
        or outcome is None
    ):
        return None
    if not (0.0 < price < 1.0) or not (abs(cost) > 0.0):
        return None
    if outcome not in (0.0, 1.0):
        return None
    return (
        wallet,
        int(resolved_ts),
        abs(float(cost)) / float(price),
        float(price),
        float(outcome),
        condition_id,
        token_id,
        int(timestamp),
    )


def _require_column(frame: object, name: str, *, label: str) -> None:
    """Refuse a frame that lacks ``name`` entirely.

    A missing column is not a null value: reading it as null would silently
    make every holding ``None``.  Null values inside an existing column keep
    their own meaning (see :func:`build_lots`).
    """

    columns = getattr(frame, "columns", None)
    if columns is not None:
        if name not in list(columns):
            raise ValueError(
                f"{label} frame has no '{name}' column; a {label} without it "
                "cannot define a holding, so the frame is refused"
            )
        return
    for row in _rows(frame):
        if _field(row, name) is _MISSING:
            raise ValueError(
                f"{label} rows have no '{name}' key; the rows are refused"
            )


def build_lots(*, buys: Any, sells: Any) -> tuple[list[WalletLot], list[WalletSell]]:
    """Normalise event frames into realised buy lots and sell observations.

    ``buys`` must carry ``wallet, token_id, condition_id, league, timestamp,
    exec_price, cost_usd, token_settlement, settlement_known, resolved_ts``.
    ``sells`` must carry ``wallet, condition_id, timestamp, exec_price,
    cost_usd, token_settlement, settlement_known, resolved_ts``; a
    ``token_id`` column is required for a sell to define a holding: it must
    equal the lot's token, and a token-less sell (null value) never times a
    lot.

    ``token_id`` is refused, not read as null, when it is absent.  Input
    contract, applied to both ``buys`` and ``sells``:

    * a frame (anything with ``.columns``, e.g. Polars or pandas) lacking
      ``token_id`` raises ``ValueError`` naming the frame (``buys`` or
      ``sells``);
    * a sequence of row mappings: every row must contain the key
      ``token_id`` or ``ValueError`` is raised.  The value may be null: for a
      sell a null value means a token-less sell; for a buy a null value keeps
      the row-level drop below;
    * an empty sequence is accepted and yields no lots and no sells, since
      nothing can be dropped.

    Rows without a known settlement, a usable price/cost or a binary outcome
    are dropped: no value is invented for them.
    """

    _require_column(buys, "token_id", label="buys")
    _require_column(sells, "token_id", label="sells")
    buy_records = [record for record in map(_buy_record, _rows(buys)) if record]
    sell_records = [record for record in map(_sell_record, _rows(sells)) if record]

    # Stable ordering: ties keep input order.  ``timestamp`` is dropped from the
    # dataclasses but keeps the ordering deterministic across equal outcomes.
    buy_records.sort(key=lambda r: (r[1], r[6], r[8], r[0]))
    sell_records.sort(key=lambda r: (r[1], r[5], r[7], r[0]))

    # Strictly-later sell timestamps per (wallet, token_id).  A sell without a
    # token_id never defines a holding: a condition-level fallback could take
    # the complement token's exit as this lot's exit.
    sell_ts_by_token: dict[tuple[str, int], list[int]] = {}
    for record in sell_records:
        wallet, _resolved, _shares, _price, _outcome, _condition_id, token_id, ts = record
        if token_id is not None:
            sell_ts_by_token.setdefault((wallet, token_id), []).append(ts)
    for timestamps in sell_ts_by_token.values():
        timestamps.sort()

    lots: list[WalletLot] = []
    for record in buy_records:
        (
            wallet,
            resolved_ts,
            cost,
            price,
            outcome,
            league,
            condition_id,
            token_id,
            buy_ts,
        ) = record
        candidate = sell_ts_by_token.get((wallet, token_id))
        sell_ts = None
        if candidate:
            position = bisect_right(candidate, buy_ts)
            if position < len(candidate):
                found = int(candidate[position])
                # A sell printed after the lot resolved is future information
                # for a lot labelled at ``resolved_ts``: it never defines the
                # holding, and no resolution-derived proxy is substituted.
                if found <= int(resolved_ts):
                    sell_ts = found
        # Only a strictly later sell printed by the lot's resolution defines a
        # holding time.  An unsold lot has no observed exit, so its holding
        # stays None: resolution is a label, never a feature value.
        holding: int | None = (
            int(sell_ts) - int(buy_ts) if sell_ts is not None else None
        )
        lots.append(
            WalletLot(
                wallet=wallet,
                resolved_ts=int(resolved_ts),
                cost_usd=float(cost),
                price=float(price),
                outcome=float(outcome),
                league=league,
                condition_id=condition_id,
                token_id=int(token_id),
                holding_seconds=holding,
            )
        )

    sells_out: list[WalletSell] = []
    for record in sell_records:
        wallet, resolved_ts, shares, price, outcome, condition_id, _token_id, _ts = record
        sells_out.append(
            WalletSell(
                wallet=wallet,
                resolved_ts=int(resolved_ts),
                shares=float(shares),
                price=float(price),
                outcome=float(outcome),
                condition_id=condition_id,
            )
        )

    return lots, sells_out


class _WalletSeries:
    """Per-wallet sorted arrays plus prefix sums for point-in-time queries."""

    __slots__ = (
        "resolved",
        "cost",
        "price",
        "outcome",
        "holding",
        "bucket",
        "prefix_cost",
        "prefix_cost_outcome",
        "prefix_sq_error",
        "prefix_holding",
        "holding_count",
        "sell_resolved",
        "sell_prefix_shares",
        "sell_prefix_weighted_edge",
        "_bucket_count",
        "_bucket_price",
        "_bucket_outcome",
    )

    def __init__(self, lots: Sequence[WalletLot], sells: Sequence[WalletSell], spec: HistorySpec) -> None:
        edges = tuple(spec.price_buckets)

        def bucket_of(price: float) -> int:
            for index in range(len(edges) - 1):
                lo, hi = edges[index], edges[index + 1]
                if index == len(edges) - 2:
                    if lo <= price <= hi:
                        return index
                elif lo <= price < hi:
                    return index
            return -1

        ordered_lots = sorted(
            lots, key=lambda lot: (lot.resolved_ts, lot.condition_id, lot.wallet)
        )
        self.resolved = [lot.resolved_ts for lot in ordered_lots]
        self.cost = [lot.cost_usd for lot in ordered_lots]
        self.price = [lot.price for lot in ordered_lots]
        self.outcome = [lot.outcome for lot in ordered_lots]
        self.holding = [lot.holding_seconds for lot in ordered_lots]
        self.bucket = [bucket_of(lot.price) for lot in ordered_lots]

        self.prefix_cost = [0.0]
        self.prefix_cost_outcome = [0.0]
        self.prefix_sq_error = [0.0]
        self.prefix_holding = [0.0]
        self.holding_count = [0]
        for lot in ordered_lots:
            self.prefix_cost.append(self.prefix_cost[-1] + lot.cost_usd)
            self.prefix_cost_outcome.append(
                self.prefix_cost_outcome[-1] + lot.cost_usd * lot.outcome / lot.price
            )
            self.prefix_sq_error.append(
                self.prefix_sq_error[-1] + (lot.price - lot.outcome) ** 2
            )
            if lot.holding_seconds is not None:
                self.prefix_holding.append(
                    self.prefix_holding[-1] + float(lot.holding_seconds)
                )
                self.holding_count.append(self.holding_count[-1] + 1)
            else:
                self.prefix_holding.append(self.prefix_holding[-1])
                self.holding_count.append(self.holding_count[-1])

        # Per-bucket prefix sums over the same resolved order so the
        # calibration error can be sliced at any as-of timestamp.
        buckets = max(len(edges) - 1, 0)
        self._bucket_count = [[0] for _ in range(buckets)]
        self._bucket_price = [[0.0] for _ in range(buckets)]
        self._bucket_outcome = [[0.0] for _ in range(buckets)]
        for lot, index in zip(ordered_lots, self.bucket):
            for bucket in range(buckets):
                hit = 1 if bucket == index else 0
                self._bucket_count[bucket].append(
                    self._bucket_count[bucket][-1] + hit
                )
                self._bucket_price[bucket].append(
                    self._bucket_price[bucket][-1] + (lot.price if hit else 0.0)
                )
                self._bucket_outcome[bucket].append(
                    self._bucket_outcome[bucket][-1] + (lot.outcome if hit else 0.0)
                )

        ordered_sells = sorted(
            sells, key=lambda sell: (sell.resolved_ts, sell.condition_id, sell.wallet)
        )
        self.sell_resolved = [sell.resolved_ts for sell in ordered_sells]
        self.sell_prefix_shares = [0.0]
        self.sell_prefix_weighted_edge = [0.0]
        for sell in ordered_sells:
            self.sell_prefix_shares.append(self.sell_prefix_shares[-1] + sell.shares)
            self.sell_prefix_weighted_edge.append(
                self.sell_prefix_weighted_edge[-1]
                + sell.shares * (sell.price - sell.outcome)
            )

    def slice_bounds(self, as_of_ts: int, window_seconds: int | None) -> tuple[int, int]:
        end = bisect_right(self.resolved, as_of_ts)
        start = 0
        if window_seconds is not None:
            start = bisect_right(self.resolved, as_of_ts - window_seconds)
        return start, end

    def sell_bounds(self, as_of_ts: int, window_seconds: int | None) -> tuple[int, int]:
        end = bisect_right(self.sell_resolved, as_of_ts)
        start = 0
        if window_seconds is not None:
            start = bisect_right(self.sell_resolved, as_of_ts - window_seconds)
        return start, end

    def history(self, as_of_ts: int, spec: HistorySpec) -> WalletHistory:
        start, end = self.slice_bounds(as_of_ts, spec.window_seconds)
        n = end - start

        if n == 0:
            return WalletHistory(
                settled_lots=0,
                settlement_roi=None,
                settlement_roi_shrunk=None,
                brier=None,
                calibration_error=None,
                avg_holding_seconds=None,
                sell_count=_sell_count(self, as_of_ts, spec),
                sell_edge_per_share=_sell_edge(self, as_of_ts, spec),
                insufficient_history=True,
            )

        cost = self.prefix_cost[end] - self.prefix_cost[start]
        cost_outcome = self.prefix_cost_outcome[end] - self.prefix_cost_outcome[start]
        sq_error = self.prefix_sq_error[end] - self.prefix_sq_error[start]
        roi = (cost_outcome / cost) - 1.0 if cost > 0.0 else None
        shrunk = (
            n * roi / (n + spec.shrink_lots)
            if roi is not None and (n + spec.shrink_lots) > 0.0
            else None
        )

        bucket_abs = 0.0
        for bucket in range(len(self._bucket_count)):
            count = self._bucket_count[bucket][end] - self._bucket_count[bucket][start]
            if count == 0:
                continue
            price_sum = self._bucket_price[bucket][end] - self._bucket_price[bucket][start]
            outcome_sum = (
                self._bucket_outcome[bucket][end] - self._bucket_outcome[bucket][start]
            )
            bucket_abs += abs(price_sum - outcome_sum)

        holding_count = self.holding_count[end] - self.holding_count[start]
        holding_total = self.prefix_holding[end] - self.prefix_holding[start]
        avg_holding = holding_total / holding_count if holding_count > 0 else None

        return WalletHistory(
            settled_lots=n,
            settlement_roi=roi,
            settlement_roi_shrunk=shrunk,
            brier=sq_error / n,
            calibration_error=bucket_abs / n,
            avg_holding_seconds=avg_holding,
            sell_count=_sell_count(self, as_of_ts, spec),
            sell_edge_per_share=_sell_edge(self, as_of_ts, spec),
            insufficient_history=n < spec.min_settled_lots,
        )


def _sell_count(series: _WalletSeries, as_of_ts: int, spec: HistorySpec) -> int:
    start, end = series.sell_bounds(as_of_ts, spec.window_seconds)
    return end - start


def _sell_edge(
    series: _WalletSeries, as_of_ts: int, spec: HistorySpec
) -> float | None:
    start, end = series.sell_bounds(as_of_ts, spec.window_seconds)
    if end == start:
        return None
    shares = series.sell_prefix_shares[end] - series.sell_prefix_shares[start]
    weighted = (
        series.sell_prefix_weighted_edge[end] - series.sell_prefix_weighted_edge[start]
    )
    if shares <= 0.0:
        return None
    return weighted / shares


class ExpandingWalletLedger:
    """Cumulative per-wallet ledger queried at an as-of timestamp."""

    def __init__(
        self,
        *,
        lots: Sequence[WalletLot],
        sells: Sequence[WalletSell],
        spec: HistorySpec = HistorySpec(),
    ) -> None:
        self._spec = spec
        grouped_lots: dict[str, list[WalletLot]] = {}
        for lot in lots:
            grouped_lots.setdefault(lot.wallet, []).append(lot)
        grouped_sells: dict[str, list[WalletSell]] = {}
        for sell in sells:
            grouped_sells.setdefault(sell.wallet, []).append(sell)

        self._series: dict[str, _WalletSeries] = {}
        for wallet, wallet_lots in grouped_lots.items():
            self._series[wallet] = _WalletSeries(
                wallet_lots, grouped_sells.get(wallet, []), spec
            )
        # Wallets with only sell observations still report their sell edge.
        for wallet, wallet_sells in grouped_sells.items():
            if wallet not in self._series:
                self._series[wallet] = _WalletSeries([], wallet_sells, spec)

    def history(self, wallet: str, as_of_ts: int) -> WalletHistory:
        """Wallet history from lots with ``resolved_ts <= as_of_ts``."""

        series = self._series.get(wallet)
        if series is None:
            return WalletHistory(
                settled_lots=0,
                settlement_roi=None,
                settlement_roi_shrunk=None,
                brier=None,
                calibration_error=None,
                avg_holding_seconds=None,
                sell_count=0,
                sell_edge_per_share=None,
                insufficient_history=True,
            )
        return series.history(int(as_of_ts), self._spec)
