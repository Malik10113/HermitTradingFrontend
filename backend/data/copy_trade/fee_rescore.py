"""Post-hoc fee re-score of the frozen copy-trade trades and panel.

The study's gross layer sets ``fees_usd = null`` everywhere.  This module
applies the :mod:`backend.data.copy_trade.fee_regime` schedules to the *fixed*
trades and fills the panel markouts with a cost, without re-simulating
anything: gross PnL, slippage and the one-position rule are read from the
existing artifact and left untouched.

Two surfaces are re-scored:

* the copied-trade surface (``copy_trade_entry_attribution_trades.parquet``),
  one row per copied trade with an entry leg and a settlement / wallet-sell /
  unresolved exit leg;
* the event panel (``copy_trade_panel.parquet``), where the forward markout is
  a price move and the entry fee is expressed in basis points of notional.

Accounting rules, all from
``docs/COPY_TRADE_FEE_REGIME_PREREGISTRATION_2026-12-09.md``:

* entry fee ``shares * rate * p * (1 - p)`` at ``copy_entry_vwap``;
* wallet-sell exit fee on ``shares_sold`` at the derived exit token price
  ``copy_entry_vwap + wallet_leg_gross_usd / shares_sold``;
* settlement is fee-free in the base case (``settlement_fee_rate = 0``, an
  assumption, not a published certainty); a positive rate is charged on the
  par redemption notional ``shares_settled * 1.0``;
* a missing or invalid price/share makes the whole row's fee ``None`` and
  names the reason in ``fee_status`` -- a null fee is never a zero fee;
* ``net_pnl_after_fees_usd = net_pnl_excl_fees_usd - fees_usd``; gross and
  slippage are never recomputed.

Every function is a pure function of its arguments: no file I/O, no clock, no
randomness.  The historical schedule is resolved per row from the row's own
timestamp and league; ``REGIMES["historical"].rate`` is a documentation
placeholder and is never read here.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Final

import polars as pl

from backend.data.copy_trade.fee_regime import (
    FeeRegime,
    historical_regime,
    regime_by_id,
    taker_fee_bps,
    taker_fee_usd,
)

__all__ = [
    "DEFAULT_TRADE_GROUP_COLS",
    "PANEL_HORIZONS",
    "RESCORE_SCHEMA",
    "aggregate_panel",
    "aggregate_trades",
    "regime_badges",
    "rescore_panel",
    "rescore_trades",
]

#: Schema label of the re-score contract.
RESCORE_SCHEMA: Final[str] = "copy_trade_fee_rescore_v1"

#: Default grouping for :func:`aggregate_trades`.
DEFAULT_TRADE_GROUP_COLS: Final[tuple[str, ...]] = (
    "regime",
    "cohort",
    "delay_seconds",
    "decision_month",
)

#: Markout horizons carried by the panel.
PANEL_HORIZONS: Final[tuple[str, ...]] = ("5s", "15s", "30s", "300s")

#: Reason labels attached to a re-scored row.  ``priced`` means every charged
#: leg had a usable price and share count; every other label names why the
#: row's fee is ``None`` and therefore excluded from net sums.
STATUS_PRICED: Final[str] = "priced"
STATUS_UNRESOLVED: Final[str] = "unresolved"
STATUS_UNRESOLVED_EXIT: Final[str] = "unresolved_exit"
STATUS_ENTRY_UNPRICED: Final[str] = "entry_unpriced"
STATUS_ENTRY_INVALID: Final[str] = "entry_invalid"
STATUS_EXIT_UNPRICED: Final[str] = "exit_unpriced"
STATUS_EXIT_INVALID: Final[str] = "exit_invalid"
STATUS_BOTH_UNPRICED: Final[str] = "entry_and_exit_unpriced"

_TRADE_REQUIRED: Final[tuple[str, ...]] = (
    "shares",
    "entry_cost_usd",
    "net_pnl_excl_fees_usd",
    "exit_kind",
    "shares_sold",
    "shares_settled",
    "wallet_leg_gross_usd",
)

_PANEL_REQUIRED: Final[tuple[str, ...]] = (
    "shares",
    "exec_price",
    "cost_usd",
    "role",
)


# ---------------------------------------------------------------------------
# Regime resolution
# ---------------------------------------------------------------------------


def _resolve_regime(regime: FeeRegime | str) -> FeeRegime:
    if isinstance(regime, FeeRegime):
        return regime
    if isinstance(regime, str):
        return regime_by_id(regime)
    raise TypeError(f"regime must be a FeeRegime or a regime id string, got {type(regime)!r}")


def _optional_float(value: Any) -> float | None:
    """Return ``value`` as a finite float, or ``None`` for a missing value."""

    if value is None:
        return None
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _optional_ts(value: Any) -> Any:
    """Return a timestamp usable by the fee schedule, or ``None``."""

    if isinstance(value, datetime):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


def _historical_rate(ts: Any, league: Any) -> float | None:
    if ts is None:
        return None
    resolved = historical_regime(ts, league if isinstance(league, str) else None)
    return resolved.rate


def _entry_price(copy_entry_vwap: Any, entry_cost_usd: Any, shares: Any) -> float | None:
    """Entry token price from the VWAP, falling back to cost / shares."""

    price = _optional_float(copy_entry_vwap)
    if price is not None:
        return price
    cost = _optional_float(entry_cost_usd)
    size = _optional_float(shares)
    if cost is None or size is None or size == 0.0:
        return None
    return cost / size


def _fee_or_none(
    shares: float | None, price: float | None, rate: float | None
) -> tuple[float | None, bool]:
    """``(fee_usd, invalid)``; ``invalid`` marks an out-of-range price."""

    try:
        return taker_fee_usd(shares, price, rate), False
    except ValueError:
        return None, True


# ---------------------------------------------------------------------------
# Trades
# ---------------------------------------------------------------------------


def _require_columns(frame: pl.DataFrame, columns: Sequence[str], label: str) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise KeyError(f"{label} missing required column(s): {', '.join(missing)}")


def rescore_trades(
    trades: pl.DataFrame,
    regime: FeeRegime | str,
    *,
    settlement_fee_rate: float = 0.0,
) -> pl.DataFrame:
    """Attach per-leg taker fees and net-after-fee PnL to fixed trades.

    Adds ``regime``, ``fee_rate``, ``fee_entry_usd``, ``fee_exit_usd``,
    ``fees_usd``, ``net_pnl_after_fees_usd``, ``fee_bps_entry``,
    ``fee_bps_exit`` and ``fee_status``.  Input columns are preserved and the
    input frame is never mutated.
    """

    if settlement_fee_rate < 0.0:
        raise ValueError(f"settlement_fee_rate must be non-negative, got {settlement_fee_rate!r}")
    _require_columns(trades, _TRADE_REQUIRED, "trades")
    resolved = _resolve_regime(regime)

    historical = resolved.id == "historical"
    if historical:
        ts_values = trades["entry_ts"].to_list() if "entry_ts" in trades.columns else [None] * trades.height
        if "signal_ts" in trades.columns:
            signal_values = trades["signal_ts"].to_list()
        else:
            signal_values = [None] * trades.height
        league_values = trades["league"].to_list() if "league" in trades.columns else [None] * trades.height
        ts_values = [
            _optional_ts(entry) if _optional_ts(entry) is not None else _optional_ts(signal)
            for entry, signal in zip(ts_values, signal_values)
        ]
    else:
        ts_values = [None] * trades.height
        league_values = [None] * trades.height

    shares_values = trades["shares"].to_list()
    sold_values = trades["shares_sold"].to_list()
    settled_values = trades["shares_settled"].to_list()
    vwap_values = (
        trades["copy_entry_vwap"].to_list()
        if "copy_entry_vwap" in trades.columns
        else [None] * trades.height
    )
    cost_values = trades["entry_cost_usd"].to_list()
    net_values = trades["net_pnl_excl_fees_usd"].to_list()
    exit_kind_values = trades["exit_kind"].to_list()
    wallet_leg_values = trades["wallet_leg_gross_usd"].to_list()

    regime_ids: list[str] = []
    rates: list[float | None] = []
    entry_fees: list[float | None] = []
    exit_fees: list[float | None] = []
    fees: list[float | None] = []
    nets: list[float | None] = []
    entry_bps: list[float | None] = []
    exit_bps: list[float | None] = []
    statuses: list[str] = []

    for index in range(trades.height):
        rate = (
            _historical_rate(ts_values[index], league_values[index])
            if historical
            else resolved.rate
        )
        shares = _optional_float(shares_values[index])
        sold = _optional_float(sold_values[index])
        settled = _optional_float(settled_values[index])
        exit_kind = exit_kind_values[index]
        exit_kind = exit_kind if isinstance(exit_kind, str) else "unresolved"
        price = _entry_price(vwap_values[index], cost_values[index], shares)

        regime_ids.append(resolved.id)
        rates.append(rate)

        entry_fee, entry_invalid = _fee_or_none(shares, price, rate)

        exit_fee: float | None = None
        exit_invalid = False
        exit_unpriced = False
        if exit_kind == "unresolved":
            has_exit = (sold is not None and sold > 0.0) or (
                settled is not None and settled > 0.0
            )
            exit_fee = None if has_exit else 0.0
            exit_unpriced = has_exit
        else:
            sell_fee: float | None = 0.0
            if sold is not None and sold > 0.0:
                exit_price = _derive_exit_price(price, wallet_leg_values[index], sold)
                sell_fee, exit_invalid = _fee_or_none(sold, exit_price, rate)
                if sell_fee is None and not exit_invalid:
                    exit_unpriced = True
            settle_fee: float | None = 0.0
            if settlement_fee_rate > 0.0:
                if settled is not None and settled >= 0.0:
                    settle_fee = abs(settled) * settlement_fee_rate
                else:
                    settle_fee = None
                    exit_unpriced = True
            if sell_fee is None or settle_fee is None:
                exit_fee = None
            else:
                exit_fee = sell_fee + settle_fee

        if entry_fee is None and exit_fee is None:
            status = STATUS_BOTH_UNPRICED if exit_kind != "unresolved" else (
                STATUS_ENTRY_INVALID if entry_invalid else STATUS_ENTRY_UNPRICED
            )
        elif entry_fee is None:
            status = STATUS_ENTRY_INVALID if entry_invalid else STATUS_ENTRY_UNPRICED
        elif exit_fee is None:
            if exit_kind == "unresolved":
                status = STATUS_UNRESOLVED_EXIT
            else:
                status = STATUS_EXIT_INVALID if exit_invalid else STATUS_EXIT_UNPRICED
        elif exit_kind == "unresolved":
            status = STATUS_UNRESOLVED
        else:
            status = STATUS_PRICED

        total_fee = (
            None if entry_fee is None or exit_fee is None else entry_fee + exit_fee
        )
        net = (
            None
            if total_fee is None or net_values[index] is None
            else float(net_values[index]) - total_fee
        )

        entry_notional = None if shares is None or price is None else shares * price
        entry_bps_value = (
            None
            if entry_fee is None or entry_notional is None or entry_notional == 0.0
            else 10_000.0 * entry_fee / entry_notional
        )

        exit_notional = 0.0
        if sold is not None and sold > 0.0 and price is not None:
            derived = _derive_exit_price(price, wallet_leg_values[index], sold)
            if derived is not None:
                exit_notional += sold * derived
        if settled is not None and settled > 0.0:
            exit_notional += settled * 1.0
        exit_bps_value = (
            None
            if exit_fee is None or exit_notional <= 0.0
            else 10_000.0 * exit_fee / exit_notional
        )

        entry_fees.append(entry_fee)
        exit_fees.append(exit_fee)
        fees.append(total_fee)
        nets.append(net)
        entry_bps.append(entry_bps_value)
        exit_bps.append(exit_bps_value)
        statuses.append(status)

    return trades.with_columns(
        pl.Series("regime", regime_ids, dtype=pl.String),
        pl.Series("fee_rate", rates, dtype=pl.Float64),
        pl.Series("fee_entry_usd", entry_fees, dtype=pl.Float64),
        pl.Series("fee_exit_usd", exit_fees, dtype=pl.Float64),
        pl.Series("fees_usd", fees, dtype=pl.Float64),
        pl.Series("net_pnl_after_fees_usd", nets, dtype=pl.Float64),
        pl.Series("fee_bps_entry", entry_bps, dtype=pl.Float64),
        pl.Series("fee_bps_exit", exit_bps, dtype=pl.Float64),
        pl.Series("fee_status", statuses, dtype=pl.String),
    )


def _derive_exit_price(
    entry_price: float | None, wallet_leg_gross_usd: Any, shares_sold: float
) -> float | None:
    """Exit token price implied by the wallet-sell leg, or ``None``.

    ``wallet_leg_gross_usd`` is the followed wallet's proceeds on the sold
    shares, so the traded token's exit print is
    ``entry_price + proceeds / shares_sold``.  The implied price must be a
    probability; anything else is left unpriced rather than clamped.
    """

    if entry_price is None or shares_sold <= 0.0:
        return None
    proceeds = _optional_float(wallet_leg_gross_usd)
    if proceeds is None:
        return None
    price = entry_price + proceeds / shares_sold
    if not 0.0 < price <= 1.0:
        return None
    return price


# ---------------------------------------------------------------------------
# Panel
# ---------------------------------------------------------------------------


def rescore_panel(
    panel: pl.DataFrame,
    regime: FeeRegime | str,
    *,
    horizons: tuple[str, ...] = PANEL_HORIZONS,
) -> pl.DataFrame:
    """Attach the entry fee and fee-adjusted markouts to the event panel.

    Adds ``regime``, ``fee_rate``, ``fee_entry_usd``, ``fee_bps_entry``,
    ``fee_status``, ``net_markout_bp_<h>`` and the labelled round-trip upper
    bound ``net_markout_roundtrip_bp_<h>`` for each horizon.  A null markout
    stays null.
    """

    _require_columns(panel, _PANEL_REQUIRED, "panel")
    resolved = _resolve_regime(regime)
    historical = resolved.id == "historical"

    shares_values = panel["shares"].to_list()
    price_values = panel["exec_price"].to_list()
    if historical:
        ts_values = panel["timestamp"].to_list() if "timestamp" in panel.columns else [None] * panel.height
        league_values = panel["league"].to_list() if "league" in panel.columns else [None] * panel.height
    else:
        ts_values = [None] * panel.height
        league_values = [None] * panel.height

    regime_ids: list[str] = []
    rates: list[float | None] = []
    fees: list[float | None] = []
    fee_bps: list[float | None] = []
    statuses: list[str] = []
    net_columns: dict[str, list[float | None]] = {}
    roundtrip_columns: dict[str, list[float | None]] = {}
    markout_values: dict[str, list[Any]] = {}
    for horizon in horizons:
        column = f"markout_bp_{horizon}"
        markout_values[horizon] = (
            panel[column].to_list() if column in panel.columns else [None] * panel.height
        )
        net_columns[horizon] = []

    for index in range(panel.height):
        rate = (
            _historical_rate(ts_values[index], league_values[index])
            if historical
            else resolved.rate
        )
        shares = _optional_float(shares_values[index])
        price = _optional_float(price_values[index])
        fee, invalid = _fee_or_none(shares, price, rate)
        try:
            bps = taker_fee_bps(price, rate)
        except ValueError:
            bps = None
        if price is None:
            status = "price_missing"
        elif rate is None:
            status = "rate_unpriced"
        elif invalid or bps is None:
            status = "price_invalid"
        elif shares is None:
            status = "shares_missing"
        else:
            status = STATUS_PRICED
        regime_ids.append(resolved.id)
        rates.append(rate)
        fees.append(fee)
        fee_bps.append(bps)
        statuses.append(status)
        for horizon in horizons:
            markout = _optional_float(markout_values[horizon][index])
            net = None if markout is None or bps is None else markout - bps
            net_columns[horizon].append(net)

    columns: list[pl.Series] = [
        pl.Series("regime", regime_ids, dtype=pl.String),
        pl.Series("fee_rate", rates, dtype=pl.Float64),
        pl.Series("fee_entry_usd", fees, dtype=pl.Float64),
        pl.Series("fee_bps_entry", fee_bps, dtype=pl.Float64),
        pl.Series("fee_status", statuses, dtype=pl.String),
    ]
    for horizon in horizons:
        columns.append(
            pl.Series(
                f"net_markout_bp_{horizon}", net_columns[horizon], dtype=pl.Float64
            )
        )
        roundtrip_columns[horizon] = [
            None if value is None else value - fee_bps[index]
            for index, value in enumerate(net_columns[horizon])
        ]
    for horizon in horizons:
        columns.append(
            pl.Series(
                f"net_markout_roundtrip_bp_{horizon}",
                roundtrip_columns[horizon],
                dtype=pl.Float64,
            )
        )
    return panel.with_columns(columns)


# ---------------------------------------------------------------------------
# Aggregates
# ---------------------------------------------------------------------------


def _group_key(values: Sequence[Any], index: int) -> tuple[Any, ...]:
    key = []
    for column in values:
        value = column[index]
        key.append(value)
    return tuple(key)


def aggregate_trades(
    rescored: pl.DataFrame,
    *,
    group_cols: tuple[str, ...] = DEFAULT_TRADE_GROUP_COLS,
) -> pl.DataFrame:
    """Per-group trade aggregates from a :func:`rescore_trades` frame.

    Sums are computed with :func:`math.fsum` over the rows of the group, so
    the aggregate is the stable sum of the row values rather than a mean of
    means.  Ratio denominators use only rows whose fee is present, so a null
    fee never silently enters a net figure.
    """

    _require_columns(
        rescored,
        (*group_cols, "fees_usd", "net_pnl_after_fees_usd", "gross_pnl_usd", "entry_cost_usd"),
        "rescored trades",
    )

    group_values = [rescored[column].to_list() for column in group_cols]
    fees = rescored["fees_usd"].to_list()
    nets = rescored["net_pnl_after_fees_usd"].to_list()
    grosses = rescored["gross_pnl_usd"].to_list()
    notionals = rescored["entry_cost_usd"].to_list()
    regimes = rescored["regime"].to_list()

    buckets: dict[tuple[Any, ...], dict[str, list[float]]] = {}
    counts: dict[tuple[Any, ...], list[int]] = {}
    badges: dict[tuple[Any, ...], set[str]] = {}

    for index in range(rescored.height):
        key = _group_key(group_values, index)
        bucket = buckets.setdefault(
            key,
            {"gross": [], "fees": [], "net": [], "notional": [], "net_priced": []},
        )
        counts.setdefault(key, [0, 0, 0])
        badges.setdefault(key, set()).add(str(regimes[index]))

        counts[key][0] += 1
        gross = _optional_float(grosses[index])
        if gross is not None:
            bucket["gross"].append(gross)
        fee = _optional_float(fees[index])
        if fee is None:
            counts[key][2] += 1
        else:
            counts[key][1] += 1
            bucket["fees"].append(fee)
            notional = _optional_float(notionals[index])
            if notional is not None:
                bucket["notional"].append(abs(notional))
            net = _optional_float(nets[index])
            if net is not None:
                bucket["net_priced"].append(net)

    rows: list[dict[str, Any]] = []
    for key, bucket in buckets.items():
        fees_sum = math.fsum(bucket["fees"])
        notional_sum = math.fsum(bucket["notional"])
        net_sum = math.fsum(bucket["net_priced"])
        gross_sum = math.fsum(bucket["gross"])
        row: dict[str, Any] = dict(zip(group_cols, key))
        row.update(
            {
                "n_trades": counts[key][0],
                "n_fees_present": counts[key][1],
                "n_fees_null": counts[key][2],
                "gross_pnl_usd": gross_sum,
                "fees_usd": fees_sum,
                "net_pnl_after_fees_usd": net_sum,
                "fee_bps_of_notional": (
                    None if notional_sum <= 0.0 else 10_000.0 * fees_sum / notional_sum
                ),
                "net_roi_on_notional": (
                    None if notional_sum <= 0.0 else net_sum / notional_sum
                ),
                "regime_badge": (
                    next(iter(badges[key])) if len(badges[key]) == 1 else "mixed"
                ),
            }
        )
        rows.append(row)

    rows.sort(key=lambda row: tuple(_sortable(row[column]) for column in group_cols))
    return pl.DataFrame(rows)


def _sortable(value: Any) -> tuple[int, str]:
    return (0, "") if value is None else (1, str(value))


def aggregate_panel(rescored: pl.DataFrame) -> pl.DataFrame:
    """Per regime x role panel aggregates with notional-weighted markouts.

    ``markout_bp_<h>``, ``fee_bps_entry`` and the net columns are weighted by
    the fill's absolute notional (``abs(cost_usd)``, falling back to
    ``abs(shares * exec_price)``).  A fill with no weight or a null markout is
    counted in the null column and never imputed.
    """

    _require_columns(rescored, ("regime", "role", "cost_usd"), "rescored panel")

    horizons = [
        horizon
        for horizon in PANEL_HORIZONS
        if f"markout_bp_{horizon}" in rescored.columns
    ]
    regimes = rescored["regime"].to_list()
    roles = rescored["role"].to_list()
    costs = rescored["cost_usd"].to_list()
    shares_values = rescored["shares"].to_list() if "shares" in rescored.columns else [None] * rescored.height
    price_values = rescored["exec_price"].to_list() if "exec_price" in rescored.columns else [None] * rescored.height
    fee_bps_values = (
        rescored["fee_bps_entry"].to_list()
        if "fee_bps_entry" in rescored.columns
        else [None] * rescored.height
    )
    markout_columns = {
        horizon: rescored[f"markout_bp_{horizon}"].to_list() for horizon in horizons
    }
    roundtrip_columns = {
        horizon: (
            rescored[f"net_markout_roundtrip_bp_{horizon}"].to_list()
            if f"net_markout_roundtrip_bp_{horizon}" in rescored.columns
            else [
                (
                    None
                    if _optional_float(markout_columns[horizon][index]) is None
                    or fee_bps_values[index] is None
                    else _optional_float(markout_columns[horizon][index])
                    - 2.0 * fee_bps_values[index]
                )
                for index in range(rescored.height)
            ]
        )
        for horizon in horizons
    }

    buckets: dict[tuple[str, str], dict[str, Any]] = {}
    for index in range(rescored.height):
        key = (str(regimes[index]), str(roles[index]))
        bucket = buckets.setdefault(
            key,
            {
                "n_fills": 0,
                "weights": [],
                "fee_weights": [],
                "fee_mass": [],
                "null_fee": 0,
                "markout": {horizon: [] for horizon in horizons},
                "null_markout": {horizon: 0 for horizon in horizons},
                "roundtrip": {horizon: [] for horizon in horizons},
            },
        )
        bucket["n_fills"] += 1
        weight = _fill_weight(costs[index], shares_values[index], price_values[index])
        bucket["weights"].append(weight)

        bps = _optional_float(fee_bps_values[index])
        if bps is None:
            bucket["null_fee"] += 1
        else:
            bucket["fee_weights"].append(weight)
            bucket["fee_mass"].append(weight * bps)

        for horizon in horizons:
            markout = _optional_float(markout_columns[horizon][index])
            if markout is None:
                bucket["null_markout"][horizon] += 1
                continue
            bucket["markout"][horizon].append((weight, markout))
            roundtrip = _optional_float(roundtrip_columns[horizon][index])
            if roundtrip is not None:
                bucket["roundtrip"][horizon].append((weight, roundtrip))

    rows: list[dict[str, Any]] = []
    for (regime, role), bucket in sorted(buckets.items()):
        notional = math.fsum(bucket["weights"])
        row: dict[str, Any] = {
            "regime": regime,
            "role": role,
            "n_fills": bucket["n_fills"],
            "notional_usd": notional,
            "n_null_fee_bps_entry": bucket["null_fee"],
        }
        fee_weight = math.fsum(bucket["fee_weights"])
        fee_bps = None if fee_weight <= 0.0 else math.fsum(bucket["fee_mass"]) / fee_weight
        row["fee_bps_entry"] = fee_bps
        for horizon in horizons:
            pairs = bucket["markout"][horizon]
            weight_sum = math.fsum(weight for weight, _ in pairs)
            markout_bp = (
                None
                if weight_sum <= 0.0
                else math.fsum(weight * value for weight, value in pairs) / weight_sum
            )
            row[f"markout_bp_{horizon}"] = markout_bp
            row[f"n_null_markout_bp_{horizon}"] = bucket["null_markout"][horizon]
            row[f"net_markout_bp_{horizon}"] = (
                None if markout_bp is None or fee_bps is None else markout_bp - fee_bps
            )
            pairs_roundtrip = bucket["roundtrip"][horizon]
            weight_rt = math.fsum(weight for weight, _ in pairs_roundtrip)
            row[f"net_markout_roundtrip_bp_{horizon}"] = (
                None
                if weight_rt <= 0.0
                else math.fsum(weight * value for weight, value in pairs_roundtrip)
                / weight_rt
            )
        rows.append(row)
    return pl.DataFrame(rows)


def _fill_weight(cost: Any, shares: Any, price: Any) -> float:
    """Absolute notional weight of a panel fill; zero when unpriceable."""

    cost_value = _optional_float(cost)
    if cost_value is not None:
        return abs(cost_value)
    share_value = _optional_float(shares)
    price_value = _optional_float(price)
    if share_value is None or price_value is None:
        return 0.0
    return abs(share_value * price_value)


def regime_badges(frame: Mapping[str, Any] | pl.DataFrame) -> list[str]:
    """Sorted regime labels carried by a rescored frame or an aggregate row."""

    if isinstance(frame, pl.DataFrame):
        if "regime" not in frame.columns:
            return []
        values = frame["regime"].to_list()
    else:
        values = [frame.get("regime")] if "regime" in frame else []
    return sorted({str(value) for value in values if value is not None})
