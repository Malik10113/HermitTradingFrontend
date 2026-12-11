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
  ``copy_entry_vwap + wallet_leg_gross_usd / shares_sold``, where
  ``wallet_leg_gross_usd`` is the copy's wallet-sell leg **PnL** (gross minus the
  settlement leg), not proceeds;
* settlement is fee-free in the base case (``settlement_fee_rate = 0``, an
  assumption, not a published certainty); a positive rate is charged on the
  par redemption notional ``shares_settled * 1.0``;
* the taker fee is charged to ``role = "taker"`` rows only; a maker fill pays
  zero (``fee_status = "maker_exempt"``) because the venue charges takers;
* a missing or invalid price/share makes the whole row's fee ``None`` and
  names the reason in ``fee_status`` -- a null fee is never a zero fee, except
  under a zero-rate regime, where the fee is zero by definition and needs no
  price;
* ``net_pnl_after_fees_usd = net_pnl_excl_fees_usd - fees_usd``, and
  ``net_pnl_excl_fees_usd = gross_pnl_usd - slippage_cost_usd``; gross is never
  recomputed and the slippage is the artifact's stored ``slippage_cost_usd``
  when that input column is present (``slippage_source = "stored"``); only a
  missing input column is derived as ``gross - net_excl`` and labelled
  ``slippage_source = "derived"``;
* ``price_valid`` is a regime-independent flag: it marks a row whose entry and
  exit prices and share counts can be priced, so the same rows enter the
  published gross/slippage/net-excl sums under every regime. It is computed
  from the stored inputs alone, never from the fee status of a regime.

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
    "NET_BASIS",
    "PANEL_HORIZONS",
    "PANEL_STATUS_VOCABULARY",
    "RESCORE_SCHEMA",
    "RESCORE_SCHEMA_VERSION",
    "ROLE_MAKER",
    "ROLE_TAKER",
    "TRADE_STATUS_VOCABULARY",
    "aggregate_panel",
    "aggregate_trades",
    "assert_trade_identity",
    "regime_badges",
    "rescore_panel",
    "rescore_trades",
    "trade_identity_summary",
]

#: Schema label of the re-score contract.
RESCORE_SCHEMA: Final[str] = "copy_trade_fee_rescore_v1"

#: Additive schema revision of :data:`RESCORE_SCHEMA`.  Revision 4 adds the
#: bounded form of the tolerated stored-slippage departure: the per-group
#: ``max_abs_stored_slippage_departure_usd`` column and the artifact's
#: ``trades_identity_max_abs_residual_usd`` and
#: ``trades_identity_max_abs_stored_slippage_departure_usd`` exports.  A later
#: additive field bumps this number by one; an existing field's meaning is
#: never edited.
RESCORE_SCHEMA_VERSION: Final[int] = 4

#: The accounting basis of every published net column.
NET_BASIS: Final[str] = "gross - slippage - fees"

#: Panel roles; the venue charges a taker fee only.
ROLE_TAKER: Final[str] = "taker"
ROLE_MAKER: Final[str] = "maker"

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
STATUS_MAKER_EXEMPT: Final[str] = "maker_exempt"
STATUS_ROLE_MISSING: Final[str] = "role_missing"

#: The closed status vocabulary published for the trade and panel layers.  A
#: re-score must never emit a label outside these sets; an unpriceable panel
#: input maps onto the trade-layer reason it corresponds to.
TRADE_STATUS_VOCABULARY: Final[frozenset[str]] = frozenset(
    {
        STATUS_PRICED,
        STATUS_UNRESOLVED,
        STATUS_EXIT_UNPRICED,
        STATUS_ENTRY_UNPRICED,
        STATUS_ENTRY_INVALID,
        STATUS_EXIT_INVALID,
        STATUS_BOTH_UNPRICED,
    }
)
PANEL_STATUS_VOCABULARY: Final[frozenset[str]] = (
    TRADE_STATUS_VOCABULARY | {STATUS_MAKER_EXEMPT, STATUS_ROLE_MISSING}
)

#: Absolute tolerance for the published identities, in USD (1e-6 dollars).
IDENTITY_TOLERANCE_USD: Final[float] = 1e-6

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
    if isinstance(regime, str):
        regime = regime_by_id(regime)
    if not isinstance(regime, FeeRegime):
        raise TypeError(f"regime must be a FeeRegime or a regime id string, got {type(regime)!r}")
    if regime.kind == "maker_rebate":
        raise ValueError(
            "maker_rebate is a role-conditional rebate ledger, not a taker fee "
            "regime; it is out of scope for this re-score"
        )
    return regime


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


def _fee_for_leg(
    shares: float | None, price: float | None, rate: float | None
) -> tuple[float | None, bool]:
    """One leg's fee; a zero-rate regime pays zero without needing a price."""

    if rate == 0.0:
        return 0.0, False
    return _fee_or_none(shares, price, rate)


def _is_taker(role: Any) -> bool:
    return isinstance(role, str) and role.strip().lower() == ROLE_TAKER


def _price_readiness(
    *,
    price: float | None,
    shares: float | None,
    exit_kind: str,
    sold: float | None,
    settled: float | None,
    wallet_leg_gross_usd: Any,
    settlement_fee_rate: float,
) -> tuple[bool, bool, bool, bool, bool]:
    """Return ``(price_valid, entry_invalid, entry_unpriced, exit_unpriced,
    has_exit)`` from the stored inputs only.

    The result depends on the row's prices and shares, never on the regime's
    rate, so the same rows are price-valid under every regime.  A zero-rate
    regime still marks an unpriceable row as not price-valid even though its
    fee is zero by definition.

    An out-of-range exit price is never reported here: :func:`_derive_exit_price`
    returns ``None`` for anything outside ``(0, 1]``, so a derived exit price
    is either unpriced (``None``) or already a probability.
    """

    entry_invalid = price is not None and not (0.0 <= price <= 1.0)
    entry_unpriced = price is None or shares is None
    exit_unpriced = False
    has_exit = False
    if exit_kind == "unresolved":
        has_exit = (sold is not None and sold > 0.0) or (
            settled is not None and settled > 0.0
        )
        if has_exit:
            # There is a sold/settled leg but no exit kind to price it with.
            exit_unpriced = True
    else:
        if sold is not None and sold > 0.0:
            derived = _derive_exit_price(price, wallet_leg_gross_usd, sold)
            if derived is None:
                exit_unpriced = True
        if settlement_fee_rate > 0.0 and (settled is None or settled < 0.0):
            exit_unpriced = True
    price_valid = not entry_invalid and not entry_unpriced and not exit_unpriced
    return (
        price_valid,
        entry_invalid,
        entry_unpriced,
        exit_unpriced,
        has_exit,
    )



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
    ``fee_bps_exit``, ``fee_status``, ``price_valid``, ``slippage_source`` and
    ``slippage_mismatch``.  The output ``slippage_cost_usd`` is the input
    artifact's stored column when present (``slippage_source = "stored"``); it
    replaces any incoming column of the same name.  Only when that column is
    absent is it derived as ``gross - net_excl`` and labelled ``derived``.  A
    stored value that disagrees with ``gross - net_excl`` wins and sets
    ``slippage_mismatch``.  Other input columns are preserved and the input
    frame is never mutated.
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
    gross_values = (
        trades["gross_pnl_usd"].to_list()
        if "gross_pnl_usd" in trades.columns
        else [None] * trades.height
    )
    stored_slippage_values = (
        trades["slippage_cost_usd"].to_list()
        if "slippage_cost_usd" in trades.columns
        else [None] * trades.height
    )
    exit_kind_values = trades["exit_kind"].to_list()
    wallet_leg_values = trades["wallet_leg_gross_usd"].to_list()

    regime_ids: list[str] = []
    rates: list[float | None] = []
    entry_fees: list[float | None] = []
    exit_fees: list[float | None] = []
    fees: list[float | None] = []
    nets: list[float | None] = []
    slippages: list[float | None] = []
    slippage_sources: list[str] = []
    slippage_mismatches: list[bool] = []
    entry_bps: list[float | None] = []
    exit_bps: list[float | None] = []
    statuses: list[str] = []
    price_valids: list[bool] = []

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

        (
            price_valid,
            entry_invalid,
            entry_unpriced,
            exit_unpriced,
            has_exit,
        ) = _price_readiness(
            price=price,
            shares=shares,
            exit_kind=exit_kind,
            sold=sold,
            settled=settled,
            wallet_leg_gross_usd=wallet_leg_values[index],
            settlement_fee_rate=settlement_fee_rate,
        )
        # A derived exit price is in (0, 1] by construction, so the readiness
        # check never flags it; an out-of-range exit fee is caught below.
        exit_invalid = False

        regime_ids.append(resolved.id)
        rates.append(rate)

        entry_fee, entry_invalid_fee = _fee_for_leg(shares, price, rate)
        entry_invalid = entry_invalid or entry_invalid_fee

        exit_fee: float | None = None
        if exit_kind == "unresolved":
            exit_fee = None if has_exit else 0.0
        else:
            sell_fee: float | None = 0.0
            if sold is not None and sold > 0.0:
                exit_price = _derive_exit_price(price, wallet_leg_values[index], sold)
                sell_fee, exit_invalid_fee = _fee_for_leg(sold, exit_price, rate)
                exit_invalid = exit_invalid or exit_invalid_fee
            settle_fee: float | None = 0.0
            if settlement_fee_rate > 0.0:
                if settled is not None and settled >= 0.0:
                    settle_fee = abs(settled) * settlement_fee_rate
                else:
                    settle_fee = None
            if sell_fee is None or settle_fee is None:
                exit_fee = None
            else:
                exit_fee = sell_fee + settle_fee

        if rate == 0.0 and settlement_fee_rate == 0.0:
            # A zero-rate regime is fee-free by definition: the fee never needs
            # a price, so a stored net is never nulled by an unpriceable leg.
            # ``price_valid`` still records that the row cannot be priced, so
            # the same rows enter the common priced sums under every regime.
            entry_fee = 0.0
            exit_fee = 0.0

        entry_ready = not entry_invalid and not entry_unpriced
        exit_ready = not exit_invalid and not exit_unpriced
        if not entry_ready and not exit_ready and exit_kind != "unresolved":
            status = STATUS_BOTH_UNPRICED
        elif not entry_ready:
            status = STATUS_ENTRY_INVALID if entry_invalid else STATUS_ENTRY_UNPRICED
        elif not exit_ready:
            # ``unresolved_exit`` is not in the registered trade vocabulary; a
            # sold/settled leg with no exit kind is an unpriced exit.
            status = STATUS_EXIT_INVALID if exit_invalid else STATUS_EXIT_UNPRICED
        elif exit_kind == "unresolved":
            status = STATUS_UNRESOLVED
        else:
            status = STATUS_PRICED

        total_fee = (
            None if entry_fee is None or exit_fee is None else entry_fee + exit_fee
        )
        net_excl = _optional_float(net_values[index])
        net = None if total_fee is None or net_excl is None else net_excl - total_fee

        gross = _optional_float(gross_values[index])
        stored_slippage = _optional_float(stored_slippage_values[index])
        if stored_slippage is not None:
            slippage = stored_slippage
            slippage_source = "stored"
            slippage_mismatch = (
                gross is not None
                and net_excl is not None
                and abs((gross - net_excl) - stored_slippage) > IDENTITY_TOLERANCE_USD
            )
        elif gross is not None and net_excl is not None:
            slippage = gross - net_excl
            slippage_source = "derived"
            slippage_mismatch = False
        else:
            slippage = None
            slippage_source = "missing"
            slippage_mismatch = False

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
        slippages.append(slippage)
        slippage_sources.append(slippage_source)
        slippage_mismatches.append(slippage_mismatch)
        entry_bps.append(entry_bps_value)
        exit_bps.append(exit_bps_value)
        statuses.append(status)
        price_valids.append(price_valid)

    _validate_status_vocabulary(statuses, TRADE_STATUS_VOCABULARY, "trades")
    rescored = trades.with_columns(
        pl.Series("regime", regime_ids, dtype=pl.String),
        pl.Series("fee_rate", rates, dtype=pl.Float64),
        pl.Series("fee_entry_usd", entry_fees, dtype=pl.Float64),
        pl.Series("fee_exit_usd", exit_fees, dtype=pl.Float64),
        pl.Series("fees_usd", fees, dtype=pl.Float64),
        pl.Series("slippage_cost_usd", slippages, dtype=pl.Float64),
        pl.Series("slippage_source", slippage_sources, dtype=pl.String),
        pl.Series("slippage_mismatch", slippage_mismatches, dtype=pl.Boolean),
        pl.Series("net_pnl_after_fees_usd", nets, dtype=pl.Float64),
        pl.Series("fee_bps_entry", entry_bps, dtype=pl.Float64),
        pl.Series("fee_bps_exit", exit_bps, dtype=pl.Float64),
        pl.Series("fee_status", statuses, dtype=pl.String),
        pl.Series("price_valid", price_valids, dtype=pl.Boolean),
    )
    _check_net_identity(rescored)
    return rescored


def _validate_status_vocabulary(
    statuses: Sequence[str], vocabulary: frozenset[str], label: str
) -> None:
    """Refuse to publish a status outside the registered vocabulary."""

    emitted = {str(status) for status in statuses}
    unknown = sorted(emitted - vocabulary)
    if unknown:
        raise ValueError(f"{label} emitted unregistered fee_status label(s): {', '.join(unknown)}")


def _check_net_identity(rescored: pl.DataFrame) -> None:
    """Refuse a frame whose rows break the published money identities.

    Both identities are checked to :data:`IDENTITY_TOLERANCE_USD`.  A missing
    required money column, or a non-finite value in one, raises: an expected
    column is never silently skipped.  A row flagged ``slippage_mismatch`` is
    excluded from the gross identity, because there the stored slippage is
    authoritative and the mismatch is reported, not overwritten.
    """

    required = (
        "gross_pnl_usd",
        "slippage_cost_usd",
        "net_pnl_excl_fees_usd",
        "fees_usd",
        "net_pnl_after_fees_usd",
    )
    missing = [name for name in required if name not in rescored.columns]
    if missing:
        raise KeyError(f"rescored frame missing money column(s): {', '.join(missing)}")
    children = {name: rescored[name].to_list() for name in required}
    mismatch = (
        rescored["slippage_mismatch"].to_list()
        if "slippage_mismatch" in rescored.columns
        else [False] * rescored.height
    )
    for row in range(rescored.height):
        cells = {
            name: _optional_float(children[name][row]) for name in required
        }
        for name, raw in ((name, children[name][row]) for name in required):
            if raw is not None and cells[name] is None:
                raise ValueError(f"{name} is non-finite at row {row}: {raw!r}")
        gross = cells["gross_pnl_usd"]
        slippage = cells["slippage_cost_usd"]
        net_excl = cells["net_pnl_excl_fees_usd"]
        fee = cells["fees_usd"]
        net_after = cells["net_pnl_after_fees_usd"]
        if not mismatch[row] and None not in (gross, slippage, net_excl):
            if abs((gross - slippage) - net_excl) > IDENTITY_TOLERANCE_USD:
                raise ValueError(f"gross - slippage != net_excl at row {row}")
        if None not in (net_excl, fee, net_after):
            if abs((net_excl - fee) - net_after) > IDENTITY_TOLERANCE_USD:
                raise ValueError(f"net_excl - fees != net_after at row {row}")


def _derive_exit_price(
    entry_price: float | None, wallet_leg_gross_usd: Any, shares_sold: float
) -> float | None:
    """Exit token price implied by the wallet-sell leg, or ``None``.

    ``wallet_leg_gross_usd`` is the copy's wallet-sell leg **PnL** -- gross PnL
    minus the settlement leg, per ``copy_trade_entry_attribution.py`` -- not the
    followed wallet's proceeds.  The traded token's exit print is therefore
    ``entry_price + pnl / shares_sold``; using the entry price plus proceeds
    would double-count the entry.  The implied price must be a probability;
    anything else is left unpriced rather than clamped.
    """

    if entry_price is None or shares_sold <= 0.0:
        return None
    pnl = _optional_float(wallet_leg_gross_usd)
    if pnl is None:
        return None
    price = entry_price + pnl / shares_sold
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

    The venue charges takers only: a ``role = "maker"`` fill pays zero, is
    labelled ``maker_exempt`` and keeps its raw markout.  A zero-rate regime
    likewise pays zero without needing a usable price.
    """

    _require_columns(panel, _PANEL_REQUIRED, "panel")
    resolved = _resolve_regime(regime)
    historical = resolved.id == "historical"

    shares_values = panel["shares"].to_list()
    price_values = panel["exec_price"].to_list()
    role_values = panel["role"].to_list()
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
        role = role_values[index]
        if role is not None and not isinstance(role, str):
            role = str(role)
        role_norm = role.strip().lower() if isinstance(role, str) and role.strip() else None
        if role_norm == ROLE_MAKER:
            fee = 0.0
            bps = 0.0
            invalid = False
            status = STATUS_MAKER_EXEMPT
        elif role_norm != ROLE_TAKER:
            # A missing or unrecognised role is never assumed to be a maker.
            fee = None
            bps = None
            invalid = False
            status = STATUS_ROLE_MISSING
        elif rate == 0.0:
            fee = 0.0
            bps = 0.0
            invalid = False
            status = STATUS_PRICED
        else:
            fee, invalid = _fee_or_none(shares, price, rate)
            try:
                bps = taker_fee_bps(price, rate)
            except ValueError:
                bps = None
                invalid = True
            if invalid:
                status = STATUS_ENTRY_INVALID
            elif fee is None or bps is None:
                status = STATUS_ENTRY_UNPRICED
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
    _validate_status_vocabulary(statuses, PANEL_STATUS_VOCABULARY, "panel")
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
    means.

    ``gross_pnl_usd``, ``slippage_cost_usd`` and ``net_pnl_excl_fees_usd`` are
    summed over the *price-valid* row set (``price_valid``), whose membership
    is computed from the stored prices and shares and is therefore identical
    under every fee regime; that is what makes the gross and net-excl sums
    cross-regime comparable.  ``fees_usd`` and ``net_pnl_after_fees_usd`` are
    summed over the rows of that set that also carry a fee and a stored net
    (``net_basis``).  ``n_price_valid`` counts the common priced set and
    ``n_money_priced`` counts its fee-and-net subset; when the two differ the
    row's published sums are taken over different row sets.  Not every
    difference is a defect: a price-valid row with *none* of the four money
    columns (an unresolved trade) sits outside both sets, so
    ``n_membership_split`` counts only the rows that enter one set and not the
    other, and that count is the membership-divergence signal.
    ``identity_delta_usd`` publishes the residual
    ``(gross - slippage - fees) - net`` so a money-complete deletion that
    breaks the published identity is visible on its own row.

    That residual is *not* zero by construction: a price-valid row with a null
    fee or net moves the gross and net-excl sums without moving the fee and net
    sums, and a row whose stored slippage is authoritative moves the gross sum
    away from the published slippage sum by exactly
    ``(gross - net_excl) - stored_slippage``.  The first case is a membership
    divergence; the second is expected and is published per group as
    ``stored_slippage_mismatch_count`` (the price-valid rows whose stored
    slippage is authoritative) and ``expected_stored_slippage_delta_usd`` so
    :func:`trade_identity_summary` can separate it from a real break.  Two
    departures of opposite sign cancel in that signed sum, so the group also
    publishes ``max_abs_stored_slippage_departure_usd``, the largest absolute
    departure on any of its rows, which is what bounds the tolerated class.

    The full-population gross and net-excl sums are published separately as
    ``gross_pnl_all_rows_usd`` and ``net_pnl_excl_all_rows_usd`` so a null-fee
    row stays visible instead of silently entering a net figure; a fee charged
    to a row with no stored net is published as ``fees_without_net_usd`` and
    the total actually charged as ``fees_charged_usd``.
    """

    _require_columns(
        rescored,
        (
            *group_cols,
            "fees_usd",
            "net_pnl_after_fees_usd",
            "gross_pnl_usd",
            "net_pnl_excl_fees_usd",
            "slippage_cost_usd",
            "price_valid",
            "entry_cost_usd",
        ),
        "rescored trades",
    )

    group_values = [rescored[column].to_list() for column in group_cols]
    fees = rescored["fees_usd"].to_list()
    nets = rescored["net_pnl_after_fees_usd"].to_list()
    grosses = rescored["gross_pnl_usd"].to_list()
    net_excls = rescored["net_pnl_excl_fees_usd"].to_list()
    slippages = rescored["slippage_cost_usd"].to_list()
    price_valids = rescored["price_valid"].to_list()
    notionals = rescored["entry_cost_usd"].to_list()
    regimes = rescored["regime"].to_list()
    stored_mismatches = (
        rescored["slippage_mismatch"].to_list()
        if "slippage_mismatch" in rescored.columns
        else [False] * rescored.height
    )

    buckets: dict[tuple[Any, ...], dict[str, list[float]]] = {}
    counts: dict[tuple[Any, ...], list[int]] = {}
    expected_stored_deltas: dict[tuple[Any, ...], list[float]] = {}
    badges: dict[tuple[Any, ...], set[str]] = {}

    for index in range(rescored.height):
        key = _group_key(group_values, index)
        bucket = buckets.setdefault(
            key,
            {
                "gross": [],
                "slippage": [],
                "net_excl": [],
                "fees": [],
                "net": [],
                "notional": [],
                "gross_all": [],
                "net_excl_all": [],
                "fees_void": [],
            },
        )
        # [n_trades, n_fees_present, n_fees_null, n_money_priced, n_price_valid,
        #  n_stored_slippage_mismatch, n_membership_split]
        counts.setdefault(key, [0, 0, 0, 0, 0, 0, 0])
        expected_stored_deltas.setdefault(key, [])
        badges.setdefault(key, set()).add(str(regimes[index]))

        counts[key][0] += 1
        gross = _optional_float(grosses[index])
        net_excl = _optional_float(net_excls[index])
        if gross is not None:
            bucket["gross_all"].append(gross)
        if net_excl is not None:
            bucket["net_excl_all"].append(net_excl)
        fee = _optional_float(fees[index])
        net = _optional_float(nets[index])
        if fee is None:
            counts[key][2] += 1
        else:
            counts[key][1] += 1
            if net is None:
                bucket["fees_void"].append(fee)
        if not bool(price_valids[index]):
            continue
        counts[key][4] += 1
        if gross is not None:
            bucket["gross"].append(gross)
        slippage = _optional_float(slippages[index])
        if slippage is not None:
            bucket["slippage"].append(slippage)
        if net_excl is not None:
            bucket["net_excl"].append(net_excl)
        if stored_mismatches[index]:
            # The stored slippage is authoritative on this row, so the published
            # slippage sum deliberately departs from ``gross - net_excl`` by
            # this exact amount.  Count it and carry the expected departure so
            # the identity check can subtract it instead of failing the run.
            counts[key][5] += 1
            if gross is not None and net_excl is not None and slippage is not None:
                expected_stored_deltas[key].append((gross - net_excl) - slippage)
        # A membership split is a price-valid row that enters one published sum
        # set and not the other: a half gross/net-excl pair, or a row carrying
        # gross/net-excl but no fee-and-net (or the reverse).  A row with none
        # of the four money columns (an unresolved trade) is outside both sets
        # and is not a split.
        in_gross_set = gross is not None or net_excl is not None
        in_fee_net_set = fee is not None and net is not None
        if (gross is not None) != (net_excl is not None) or (
            in_gross_set != in_fee_net_set
        ):
            counts[key][6] += 1
        if fee is None or net is None or gross is None or net_excl is None:
            continue
        # The identity row set: every money column is present, so the published
        # identity holds on this row of the aggregate except for the expected
        # stored-slippage departure recorded above.
        counts[key][3] += 1
        bucket["fees"].append(fee)
        bucket["net"].append(net)
        notional = _optional_float(notionals[index])
        if notional is not None:
            bucket["notional"].append(abs(notional))

    rows: list[dict[str, Any]] = []
    for key, bucket in buckets.items():
        fees_sum = math.fsum(bucket["fees"])
        fees_void_sum = math.fsum(bucket["fees_void"])
        notional_sum = math.fsum(bucket["notional"])
        net_sum = math.fsum(bucket["net"])
        gross_sum = math.fsum(bucket["gross"])
        slippage_sum = math.fsum(bucket["slippage"])
        net_excl_sum = math.fsum(bucket["net_excl"])
        row: dict[str, Any] = dict(zip(group_cols, key))
        row.update(
            {
                "n_trades": counts[key][0],
                "n_fees_present": counts[key][1],
                "n_fees_null": counts[key][2],
                "n_money_priced": counts[key][3],
                "n_price_valid": counts[key][4],
                "stored_slippage_mismatch_count": counts[key][5],
                "n_membership_split": counts[key][6],
                "gross_pnl_usd": gross_sum,
                "slippage_cost_usd": slippage_sum,
                "net_pnl_excl_fees_usd": net_excl_sum,
                "fees_usd": fees_sum,
                "net_pnl_after_fees_usd": net_sum,
                "identity_delta_usd": (
                    (gross_sum - slippage_sum - fees_sum) - net_sum
                ),
                "expected_stored_slippage_delta_usd": math.fsum(
                    expected_stored_deltas[key]
                ),
                "max_abs_stored_slippage_departure_usd": max(
                    (abs(value) for value in expected_stored_deltas[key]),
                    default=0.0,
                ),
                "net_basis": NET_BASIS,
                "gross_pnl_all_rows_usd": math.fsum(bucket["gross_all"]),
                "net_pnl_excl_all_rows_usd": math.fsum(bucket["net_excl_all"]),
                "fees_without_net_usd": fees_void_sum,
                "fees_charged_usd": fees_sum + fees_void_sum,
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


#: Aggregate value columns published by :func:`aggregate_trades`; every other
#: column of an aggregate frame is part of the group key.
_TRADE_AGGREGATE_VALUE_COLUMNS: Final[frozenset[str]] = frozenset(
    {
        "n_trades",
        "n_fees_present",
        "n_fees_null",
        "n_money_priced",
        "n_price_valid",
        "stored_slippage_mismatch_count",
        "n_membership_split",
        "gross_pnl_usd",
        "slippage_cost_usd",
        "net_pnl_excl_fees_usd",
        "fees_usd",
        "net_pnl_after_fees_usd",
        "identity_delta_usd",
        "expected_stored_slippage_delta_usd",
        "max_abs_stored_slippage_departure_usd",
        "net_basis",
        "gross_pnl_all_rows_usd",
        "net_pnl_excl_all_rows_usd",
        "fees_without_net_usd",
        "fees_charged_usd",
        "fee_bps_of_notional",
        "net_roi_on_notional",
        "regime_badge",
    }
)


def _aggregate_key(row: dict[str, Any]) -> str:
    """Stable key of one aggregate row: the repr of its group-column values."""

    return repr(
        tuple(
            value
            for name, value in row.items()
            if name not in _TRADE_AGGREGATE_VALUE_COLUMNS
        )
    )


def _identity_delta(row: dict[str, Any]) -> float | None:
    """The row's published identity delta, or ``None`` when it is non-finite."""

    if "identity_delta_usd" in row:
        return _optional_float(row["identity_delta_usd"])
    gross = _optional_float(row["gross_pnl_usd"])
    slippage = _optional_float(row["slippage_cost_usd"])
    fees = _optional_float(row["fees_usd"])
    net = _optional_float(row["net_pnl_after_fees_usd"])
    if None in (gross, slippage, fees, net):
        return None
    return (gross - slippage - fees) - net


def _expected_stored_slippage_delta(row: dict[str, Any]) -> float | None:
    """The row's published stored-slippage departure, ``0.0`` when absent.

    ``None`` means the published value is non-finite, which is a mismatch just
    like a non-finite identity delta.
    """

    return _optional_float(row.get("expected_stored_slippage_delta_usd", 0.0))


def _max_abs_stored_departure(row: dict[str, Any]) -> float | None:
    """The row's largest absolute stored-slippage departure, or ``None``.

    The per-group column is preferred because the signed group departure can
    cancel two opposite-sign rows; a frame published before that column existed
    falls back to the magnitude of its signed departure.  ``None`` means the
    published value is non-finite, which is a mismatch.
    """

    if "max_abs_stored_slippage_departure_usd" in row:
        return _optional_float(row["max_abs_stored_slippage_departure_usd"])
    expected = _expected_stored_slippage_delta(row)
    return None if expected is None else abs(expected)


def _membership_split(row: dict[str, Any]) -> bool:
    """True when the row's gross/net-excl and fee/net sums cover different rows."""

    split = _optional_float(row.get("n_membership_split"))
    return split is not None and split > 0.0


def _stored_slippage_mismatches(row: dict[str, Any]) -> int:
    """The row's published count of stored-slippage disagreements."""

    count = _optional_float(row.get("stored_slippage_mismatch_count"))
    return 0 if count is None or count <= 0.0 else int(count)


def trade_identity_summary(
    aggregated: pl.DataFrame,
    *,
    tolerance: float = IDENTITY_TOLERANCE_USD,
) -> dict[str, Any]:
    """Report the rows whose aggregate breaks ``gross - slippage - fees = net``.

    Two causes are separated, because only one of them is a defect:

    * a *membership* mismatch, where the gross and net-excl sums and the fee
      and net sums cover different rows (``n_membership_split > 0``): a
      price-valid row that carries some but not all of its four money columns,
      such as a null fee or net beside a present gross and net-excl.  A
      price-valid row with *none* of them (an unresolved trade with an entry
      fee and no exit leg) is outside both sums and is not a divergence, which
      is why the raw ``n_price_valid != n_money_priced`` count is not the test;
    * an *arithmetic* mismatch, where the residual left after removing the
      documented stored-slippage departure still exceeds ``tolerance``:
      ``abs(identity_delta_usd - expected_stored_slippage_delta_usd) >
      tolerance``.  A non-finite delta, or a non-finite departure, is an
      arithmetic mismatch.

    A row whose stored slippage disagrees with ``gross - net_excl`` is *not* a
    mismatch: that departure is published per row as
    ``expected_stored_slippage_delta_usd``, counted in
    ``stored_slippage_mismatch_count`` and subtracted before the comparison.
    The tolerated class is bounded too: ``max_abs_stored_slippage_departure_usd``
    is the largest absolute published departure over the group rows, so the
    artifact states how far the retained stored slippage lets the identity
    move.  A group is counted once in ``mismatch_count``.  A group whose
    membership is split is classified as membership only: its residual cannot
    be attributed to corruption while the two sum sets cover different rows, so
    ``arithmetic_mismatch_count`` counts only groups whose membership is clean.
    ``mismatch_keys`` are the stable ``repr`` of the group-column values,
    sorted.
    """

    if aggregated.height == 0:
        return {
            "mismatch_count": 0,
            "membership_mismatch_count": 0,
            "arithmetic_mismatch_count": 0,
            "stored_slippage_mismatch_count": 0,
            "max_abs_delta_usd": 0.0,
            "max_abs_residual_usd": 0.0,
            "max_abs_stored_slippage_departure_usd": 0.0,
            "tolerance_usd": float(tolerance),
            "mismatch_keys": [],
        }

    mismatch_keys: list[str] = []
    membership_count = 0
    arithmetic_count = 0
    stored_count = 0
    max_abs_delta = 0.0
    max_abs_residual = 0.0
    max_abs_departure = 0.0
    saw_non_finite_delta = False
    saw_non_finite_residual = False
    saw_non_finite_departure = False
    for row in aggregated.to_dicts():
        key = _aggregate_key(row)
        stored_count += _stored_slippage_mismatches(row)
        membership = _membership_split(row)
        delta = _identity_delta(row)
        expected = _expected_stored_slippage_delta(row)
        departure = _max_abs_stored_departure(row)
        if departure is None:
            saw_non_finite_departure = True
        else:
            max_abs_departure = max(max_abs_departure, departure)
        arithmetic = False
        if expected is None:
            saw_non_finite_residual = True
            arithmetic = True
        if delta is None:
            saw_non_finite_delta = True
            saw_non_finite_residual = True
            arithmetic = True
        else:
            max_abs_delta = max(max_abs_delta, abs(delta))
            if expected is not None:
                residual = delta - expected
                max_abs_residual = max(max_abs_residual, abs(residual))
                if abs(residual) > tolerance:
                    arithmetic = True
        if membership:
            # A split group's residual cannot be attributed to corruption while
            # its sums cover different rows, so it is classified as membership
            # only: the operator is told to fix the membership first, and the
            # residual stays published for diagnosis.
            membership_count += 1
            mismatch_keys.append(key)
            continue
        if arithmetic:
            arithmetic_count += 1
            mismatch_keys.append(key)

    if saw_non_finite_delta:
        max_abs_delta = math.inf
    if saw_non_finite_residual:
        max_abs_residual = math.inf
    if saw_non_finite_departure:
        max_abs_departure = math.inf
    return {
        "mismatch_count": len(mismatch_keys),
        "membership_mismatch_count": membership_count,
        "arithmetic_mismatch_count": arithmetic_count,
        "stored_slippage_mismatch_count": stored_count,
        "max_abs_delta_usd": max_abs_delta,
        "max_abs_residual_usd": max_abs_residual,
        "max_abs_stored_slippage_departure_usd": max_abs_departure,
        "tolerance_usd": float(tolerance),
        "mismatch_keys": sorted(mismatch_keys),
    }


def _identity_failure_message(summary: dict[str, Any], regime: str | None) -> str:
    """The operator-facing reason a run refused to publish its artifact."""

    scope = "the aggregate" if regime is None else f"regime {regime!r}"
    causes: list[str] = []
    if summary["membership_mismatch_count"]:
        causes.append(
            f"membership divergence in {summary['membership_mismatch_count']} "
            "group(s) (a price-valid row carries some but not all of its money "
            "columns)"
        )
    if summary["arithmetic_mismatch_count"]:
        causes.append(
            f"arithmetic corruption in {summary['arithmetic_mismatch_count']} "
            "group(s) (residual beyond tolerance)"
        )
    first = ", ".join(summary["mismatch_keys"][:3]) or "none"
    return (
        f"trade identity mismatch in {scope}: "
        f"{summary['mismatch_count']} group(s) break gross - slippage - fees = net; "
        f"cause: {'; '.join(causes)}; "
        f"tolerance {summary['tolerance_usd']:g} USD; "
        f"max abs delta {summary['max_abs_delta_usd']:g} USD; "
        f"max abs residual {summary['max_abs_residual_usd']:g} USD; "
        f"max abs stored-slippage departure "
        f"{summary['max_abs_stored_slippage_departure_usd']:g} USD; "
        f"stored-slippage departures already excluded from "
        f"{summary['stored_slippage_mismatch_count']} row(s); "
        f"first keys: {first}"
    )


def assert_trade_identity(
    aggregated: pl.DataFrame,
    *,
    tolerance: float = IDENTITY_TOLERANCE_USD,
    regime: str | None = None,
) -> dict[str, Any]:
    """Return the identity summary, raising if any aggregate row breaks it.

    The single implementation of the fail-closed gate: the writer calls it and
    reuses the returned summary, so the check and the published counts cannot
    drift.  A stored-slippage mismatch alone does not raise.
    """

    summary = trade_identity_summary(aggregated, tolerance=tolerance)
    if summary["mismatch_count"] == 0:
        return summary
    raise ValueError(_identity_failure_message(summary, regime))


def aggregate_panel(rescored: pl.DataFrame) -> pl.DataFrame:
    """Per regime x role panel aggregates with notional-weighted markouts.

    ``markout_bp_<h>``, ``fee_bps_entry`` and the net columns are weighted by
    the fill's absolute notional (``abs(cost_usd)``, falling back to
    ``abs(shares * exec_price)``).  A fill with no weight or a null markout is
    counted in the null column and never imputed.

    Two fill populations are deliberately different:

    * ``fee_bps_entry`` averages every fill that carries a fee; the fills with
      no fee are counted in ``n_null_fee_bps_entry``.
    * ``net_markout_bp_<h>`` averages only the *paired* fills, those that carry
      both a markout and a fee, so the markout mean and the fee mean it is
      computed from cover the same rows.  ``n_paired_net_markout_bp_<h>`` is
      the number of fills in that paired set.  Because the sets can differ,
      ``net_markout_bp_<h>`` is not in general ``markout_bp_<h> -
      fee_bps_entry``.

    ``net_markout_roundtrip_bp_<h>`` is the labelled upper bound
    ``markout - 2 * fee`` averaged over the fills where it is defined.  A zero
    weight total yields ``None`` rather than ``0``.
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
                "paired": {horizon: [] for horizon in horizons},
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
            if bps is None:
                # A markout without a fee has no net: it must not enter the
                # net figures, or the markout and the fee cover different rows.
                continue
            bucket["paired"][horizon].append((weight, markout, bps))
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
            # Net uses only rows that carry both a markout and a fee, so the
            # markout mean and the fee mean are taken over the same fills.
            paired = bucket["paired"][horizon]
            row[f"n_paired_net_markout_bp_{horizon}"] = len(paired)
            weight_paired = math.fsum(weight for weight, _, _ in paired)
            if weight_paired <= 0.0:
                paired_markout_bp = None
                paired_fee_bps = None
            else:
                paired_markout_bp = (
                    math.fsum(weight * markout for weight, markout, _ in paired)
                    / weight_paired
                )
                paired_fee_bps = (
                    math.fsum(weight * bps for weight, _, bps in paired) / weight_paired
                )
            row[f"net_markout_bp_{horizon}"] = (
                None
                if paired_markout_bp is None or paired_fee_bps is None
                else paired_markout_bp - paired_fee_bps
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
