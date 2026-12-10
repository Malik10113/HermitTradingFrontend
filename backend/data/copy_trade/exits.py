"""Stop-loss / take-profit trigger scan for copy trades.

Pure trigger and priority decision only.  :func:`scan_exit` never consumes
liquidity, never walks the book and never sets the sold quantity: it returns
``shares_sold = 0.0`` and the engine records the realized quantity when it
walks the prints.  There is no clock, no global state and no mutation of the
inputs.

Frozen priority (handoff §4.4): stop-loss, then take-profit, then the copied
wallet's sell, then settlement.  On the same print the stop wins.  A wallet
sell at or before the entry fill is not an exit; a wallet sell strictly before
a protective trigger closes the position under the existing mirrored-sell rule.

Fill models (handoff §4.5):

* ``wallet_only`` - no protective level; mirror the wallet or hold.
* ``trigger_limit`` - rest a limit at the level.  A take fills at the take, a
  gapped better print is not claimed.  A stop limit at ``stop_price`` fills
  only when a print at or above the stop appears at or after the trigger; if
  the market gaps through and never recovers the result is ``limit_unfilled``
  and the engine holds to settlement.
* ``first_fill_past`` - marketable order; fills at the trigger print itself,
  worse than the level for a stop and better for a take.

Levels are supplied by the caller (fixed at the entry fill); this module never
derives them and never sees the settlement outcome before it is known.
"""

from __future__ import annotations

import math
from typing import Sequence

import numpy as np

from backend.data.copy_trade.sltp_contracts import (
    FILL_MODELS,
    ExitDecision,
    ExitSpec,
    PricePath,
)

__all__ = [
    "ExposureKind",
    "classify_exposure_change",
    "scan_exit",
    "select_net_reduction_trigger",
    "select_reduction_trigger",
]

PROTECTIVE_PRIORITY = "stop_then_take_then_wallet"


def scan_exit(
    *,
    price_path: PricePath,
    entry_fill_ts: int,
    stop_price: float | None,
    take_price: float | None,
    wallet_sell: tuple[int, float] | None,
    settlement_price: float | None,
    settlement_known: bool,
    evaluation_end: int,
    spec: ExitSpec,
) -> ExitDecision:
    """Decide the first exit after ``entry_fill_ts`` from immutable prints.

    ``price_path.times`` are epoch seconds and must ascend; ``price_path.start``
    is the first candidate index.  Indices whose timestamp is at or before
    ``entry_fill_ts`` are skipped even when ``start`` is too small.

    ``wallet_sell`` is ``(ts, price)`` of the first copied-wallet sell after the
    entry fill, or ``None``.  A sell outside ``(entry_fill_ts, evaluation_end]``
    is ignored.  ``shares_sold`` is always ``0.0``: the engine owns the walk.
    """

    if spec.fill_model not in FILL_MODELS:
        raise ValueError(f"unknown fill model: {spec.fill_model!r}")
    if spec.priority != PROTECTIVE_PRIORITY:
        raise ValueError(f"unsupported exit priority: {spec.priority!r}")

    times = price_path.times
    prices = price_path.prices
    if len(times) != len(prices):
        raise ValueError(
            f"price path length mismatch: {len(times)} times, {len(prices)} prices"
        )

    wallet = _eligible_wallet(wallet_sell, entry_fill_ts, evaluation_end)
    stop = _level(stop_price)
    take = _level(take_price)
    protective = spec.fill_model != "wallet_only" and (stop is not None or take is not None)

    if not protective:
        return _terminal(wallet, settlement_price, settlement_known, evaluation_end)

    trigger_kind, trigger_index = _first_trigger(
        times=times,
        prices=prices,
        start=price_path.start,
        entry_fill_ts=entry_fill_ts,
        stop=stop,
        take=take,
        fill_model=spec.fill_model,
    )
    if trigger_index is None:
        return _terminal(wallet, settlement_price, settlement_known, evaluation_end)

    kind = trigger_kind
    trigger_ts = int(times[trigger_index])
    assert kind is not None
    level = stop if kind == "stop_loss" else take
    assert level is not None

    # A wallet sell strictly before the protective trigger wins; at the same
    # second the protective exit wins (handoff §4.4).
    if wallet is not None and int(wallet[0]) < trigger_ts:
        return _wallet_decision(wallet)

    if spec.fill_model == "first_fill_past":
        fill_price = float(prices[trigger_index])
        return ExitDecision(
            kind=kind,
            trigger_ts=trigger_ts,
            trigger_price=level,
            fill_ts=trigger_ts,
            fill_price=fill_price,
            shares_sold=0.0,
            reason=spec.fill_model,
        )

    if kind == "take_profit":
        # A resting take limit fills at the take; a gapped better print is not
        # claimed as a better fill.
        return ExitDecision(
            kind=kind,
            trigger_ts=trigger_ts,
            trigger_price=level,
            fill_ts=trigger_ts,
            fill_price=level,
            shares_sold=0.0,
            reason=spec.fill_model,
        )

    # trigger_limit stop: the limit sits at the stop.  Equality on the trigger
    # print may fill there; otherwise wait for a print at or above the stop.
    fill_index = _limit_stop_fill_index(
        prices=prices,
        trigger_index=trigger_index,
        stop=level,
    )
    if fill_index is None:
        # Pre-registered: an unfilled stop limit holds to settlement, and a
        # copied-wallet sell after the trigger does not close it (audit A4).
        return ExitDecision(
            kind="limit_unfilled",
            trigger_ts=trigger_ts,
            trigger_price=level,
            fill_ts=None,
            fill_price=None,
            shares_sold=0.0,
            reason="limit_unfilled",
        )
    return ExitDecision(
        kind=kind,
        trigger_ts=trigger_ts,
        trigger_price=level,
        fill_ts=int(times[fill_index]),
        fill_price=level,
        shares_sold=0.0,
        reason=spec.fill_model,
    )


# ---------------------------------------------------------------------------
# Stage 4 wallet-reduction trigger
# ---------------------------------------------------------------------------


def select_reduction_trigger(
    *,
    times: Sequence[int],
    prices: Sequence[float],
    shares: Sequence[float],
    at_signal_shares: float | None,
    threshold: float,
    after_ts: int,
    before_ts: int,
) -> tuple[int, float, float] | None:
    """First same-side wallet sell that reaches ``threshold`` of the position.

    ``times``, ``prices`` and ``shares`` are the wallet's sell prints on the
    traded token in deterministic order.  A print is eligible when
    ``after_ts < ts <= before_ts``.  ``at_signal_shares`` is the wallet's
    same-side holding at the signal, and is the frozen denominator; a missing or
    non-positive denominator means the threshold is never reached.

    Returns ``(trigger_ts, trigger_price, cumulative_fraction)`` at the first
    eligible print whose cumulative sold share reaches the threshold, with the
    fraction capped at ``1.0``.  Pure: no clock, no mutation, no walk.
    """

    if at_signal_shares is None:
        return None
    denominator = float(at_signal_shares)
    if not math.isfinite(denominator) or denominator <= 1e-12:
        return None
    if not (len(times) == len(prices) == len(shares)):
        raise ValueError(
            "reduction trigger inputs must align: "
            f"{len(times)} times, {len(prices)} prices, {len(shares)} shares"
        )

    limit = float(threshold)
    sold = 0.0
    for index in range(len(times)):
        stamp = int(times[index])
        if stamp <= int(after_ts) or stamp > int(before_ts):
            continue
        price = float(prices[index])
        quantity = float(shares[index])
        if not math.isfinite(price) or price <= 0.0:
            continue
        if not math.isfinite(quantity) or quantity <= 0.0:
            continue
        sold += quantity
        fraction = min(max(sold, 0.0), denominator) / denominator
        if fraction > 1.0:
            fraction = 1.0
        # The tolerance absorbs share addition error: summing prints that are
        # meant to hold exactly the signal-time quantity can land one ulp below
        # the threshold (0.5) and must still trigger.
        if fraction >= limit - 1e-12:
            return stamp, price, float(fraction)
    return None


# ---------------------------------------------------------------------------
# Stage 4 net-exposure reduction trigger (experimental, beside the gross one)
# ---------------------------------------------------------------------------

ExposureKind = str
"""``"open" | "increase" | "hold" | "reduce" | "close" | "reverse"``."""

_EXPOSURE_EPS = 1e-12
"""Absolute tolerance for every zero / close / hold boundary below.

Probability positions are floats assembled from signed share deltas, so an
exposure that is meant to be flat can land a few ulp away from ``0.0``.  The
band is deliberately tiny: it separates float noise from a real share change.
"""


def classify_exposure_change(previous: float, delta: float) -> ExposureKind:
    """Classify one signed delta against the position before it.

    ``previous`` is the position before the print and ``delta`` its signed share
    change.  ``open`` starts a flat book, ``increase`` adds to the current side,
    ``hold`` is a no-op, ``reduce`` trims without crossing zero, ``close`` lands
    exactly on zero and ``reverse`` flips (or opens against) the side.  The
    magnitude decides ``increase``/``reduce``, so the rules mirror for a short
    position.  Zero, close and hold boundaries use ``_EXPOSURE_EPS``.  A
    non-finite input is a contract violation for the caller, not a position, and
    raises ``ValueError``.  Pure: no clock, no mutation, no I/O.
    """

    before = float(previous)
    change = float(delta)
    if not math.isfinite(before) or not math.isfinite(change):
        raise ValueError(
            "exposure change must be finite: "
            f"previous={previous!r}, delta={delta!r}"
        )
    after = before + change

    if math.isclose(change, 0.0, rel_tol=0.0, abs_tol=_EXPOSURE_EPS):
        return "hold"
    if math.isclose(before, 0.0, rel_tol=0.0, abs_tol=_EXPOSURE_EPS):
        return "open" if change > 0.0 else "reverse"
    if math.isclose(after, 0.0, rel_tol=0.0, abs_tol=_EXPOSURE_EPS):
        return "close"
    if (before > 0.0) == (after > 0.0):
        return "increase" if abs(after) > abs(before) else "reduce"
    return "reverse"


def select_net_reduction_trigger(
    *,
    times: Sequence[int],
    prices: Sequence[float],
    deltas: Sequence[float],
    at_signal_position: float | None,
    threshold: float,
    after_ts: int,
    before_ts: int,
) -> tuple[int, float, float] | None:
    """First print at which net exposure has fallen ``threshold`` of ``Q0``.

    ``deltas`` are signed share changes on the traded token in the same order as
    ``times``: positive for BUY, negative for SELL, and may also carry transfer or
    conversion legs.  ``at_signal_position`` is ``Q0``.  Returns
    ``(ts, price, reduction_fraction)`` with the fraction capped at ``1.0``.

    A print is eligible when ``after_ts < ts <= before_ts``; a print with a
    non-finite or non-positive price, or a non-finite or zero delta, is skipped
    without moving the running position.  ``Q0`` is frozen at the signal, so a
    post-signal BUY pulls the reduction back rather than being ignored.  A
    missing, non-finite or non-positive ``Q0`` means the threshold is never
    reached.  ``threshold <= 0`` (or non-finite) is invalid input and raises
    ``ValueError``; a threshold above ``1.0`` is left to the caller's validation
    and simply never triggers because the fraction is capped.  Input validation
    (lengths, then ``threshold``) runs before the ``Q0`` guard, so a missing
    baseline never masks a malformed call.  Pure: no clock, no mutation of the
    inputs, no I/O.
    """

    if not (len(times) == len(prices) == len(deltas)):
        raise ValueError(
            "net reduction trigger inputs must align: "
            f"{len(times)} times, {len(prices)} prices, {len(deltas)} deltas"
        )

    limit = float(threshold)
    if not math.isfinite(limit) or limit <= 0.0:
        raise ValueError(
            f"net reduction threshold must be greater than 0, got {threshold!r}"
        )

    if at_signal_position is None:
        return None
    baseline = float(at_signal_position)
    if not math.isfinite(baseline) or baseline <= _EXPOSURE_EPS:
        return None

    position = baseline
    for index in range(len(times)):
        stamp = int(times[index])
        if stamp <= int(after_ts) or stamp > int(before_ts):
            continue
        price = float(prices[index])
        change = float(deltas[index])
        if not math.isfinite(price) or price <= 0.0:
            continue
        if not math.isfinite(change) or change == 0.0:
            continue
        position += change
        reduction = max(0.0, baseline - position) / baseline
        if reduction > 1.0:
            reduction = 1.0
        # Same tolerance as the gross trigger: accumulated float error just
        # under the threshold must still fire.
        if reduction >= limit - 1e-12:
            return stamp, price, float(reduction)
    return None


def _level(value: float | None) -> float | None:
    """A usable probability level, or ``None`` when absent/non-finite."""

    if value is None:
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return number


def _eligible_wallet(
    wallet_sell: tuple[int, float] | None,
    entry_fill_ts: int,
    evaluation_end: int,
) -> tuple[int, float] | None:
    """The wallet sell only counts strictly after entry and inside the window."""

    if wallet_sell is None:
        return None
    ts = int(wallet_sell[0])
    price = float(wallet_sell[1])
    if not math.isfinite(price):
        return None
    if entry_fill_ts < ts <= int(evaluation_end):
        return (ts, price)
    return None


def _hits_stop(price: float, stop: float, fill_model: str) -> bool:
    if fill_model == "trigger_limit":
        return price <= stop
    return price < stop


def _hits_take(price: float, take: float, fill_model: str) -> bool:
    if fill_model == "trigger_limit":
        return price >= take
    return price > take


def _first_trigger(
    *,
    times,
    prices,
    start: int,
    entry_fill_ts: int,
    stop: float | None,
    take: float | None,
    fill_model: str,
) -> tuple[str | None, int | None]:
    """First stop/take print strictly after the entry fill; stop wins a tie.

    Ascending ``times`` (the ``PricePath`` case) take a vectorised scan; any
    other sequence falls back to the one-print-at-a-time loop so unsorted input
    keeps its historical answer.  Both paths use the exact comparison operators
    of :func:`_hits_stop` / :func:`_hits_take`, so the chosen index and kind are
    identical.
    """

    stamps = np.asarray(times)
    if stamps.size == 0:
        return None, None
    if not bool(np.all(stamps[1:] >= stamps[:-1])):
        return _first_trigger_scan(
            times=times,
            prices=prices,
            start=start,
            entry_fill_ts=entry_fill_ts,
            stop=stop,
            take=take,
            fill_model=fill_model,
        )
    return _first_trigger_vector(
        stamps=stamps,
        values=np.asarray(prices, dtype=float),
        start=start,
        entry_fill_ts=entry_fill_ts,
        stop=stop,
        take=take,
        fill_model=fill_model,
    )


def _first_trigger_scan(
    *,
    times,
    prices,
    start: int,
    entry_fill_ts: int,
    stop: float | None,
    take: float | None,
    fill_model: str,
) -> tuple[str | None, int | None]:
    """Reference loop: the historical scan, kept for unsorted sequences."""

    first = max(0, int(start))
    for index in range(first, len(times)):
        stamp = int(times[index])
        if stamp <= entry_fill_ts:
            continue
        price = float(prices[index])
        if not math.isfinite(price):
            continue
        if stop is not None and _hits_stop(price, stop, fill_model):
            return "stop_loss", index
        if take is not None and _hits_take(price, take, fill_model):
            return "take_profit", index
    return None, None


def _stamp_keys(stamps):
    """Comparison keys with the same truncation as ``int(times[index])``."""

    if np.issubdtype(stamps.dtype, np.integer):
        return stamps
    return np.trunc(stamps)


def _first_trigger_vector(
    *,
    stamps,
    values,
    start: int,
    entry_fill_ts: int,
    stop: float | None,
    take: float | None,
    fill_model: str,
) -> tuple[str | None, int | None]:
    """Vectorised scan over ascending ``stamps``; stop still wins a tie."""

    first = int(np.searchsorted(_stamp_keys(stamps), int(entry_fill_ts), side="right"))
    first = max(first, int(start), 0)
    window = values[first:]

    stop_index: int | None = None
    stop_finite = None
    if stop is not None:
        stop_finite = np.isfinite(window)
        if fill_model == "trigger_limit":
            mask = stop_finite & (window <= stop)
        else:
            mask = stop_finite & (window < stop)
        if bool(mask.any()):
            stop_index = first + int(mask.argmax())

    take_index: int | None = None
    if take is not None:
        # A take can only win while its index is strictly below ``stop_index``.
        # The stop print itself stays inside the slice: it has to be seen so
        # the stop-wins-a-tie rule is decided by the comparison below, but no
        # print after a triggered stop is ever masked.
        end = window.size if stop_index is None else stop_index + 1 - first
        take_window = window[:end]
        if stop_finite is not None:
            # The stop pass already masked the whole window; a view keeps the
            # take pass free of a second finiteness scan.
            take_finite = stop_finite[:end]
        else:
            take_finite = np.isfinite(take_window)
        if fill_model == "trigger_limit":
            mask = take_finite & (take_window >= take)
        else:
            mask = take_finite & (take_window > take)
        if bool(mask.any()):
            take_index = first + int(mask.argmax())

    if stop_index is None and take_index is None:
        return None, None
    if take_index is None or (stop_index is not None and stop_index <= take_index):
        return "stop_loss", stop_index
    return "take_profit", take_index


def _limit_stop_fill_index(
    *,
    prices,
    trigger_index: int,
    stop: float,
) -> int | None:
    """First print at or above the stop limit at/after the trigger, if any."""

    for index in range(trigger_index, len(prices)):
        price = float(prices[index])
        if math.isfinite(price) and price >= stop:
            return index
    return None


def _wallet_decision(wallet: tuple[int, float]) -> ExitDecision:
    return ExitDecision(
        kind="wallet_sell",
        trigger_ts=int(wallet[0]),
        trigger_price=float(wallet[1]),
        fill_ts=None,
        fill_price=None,
        shares_sold=0.0,
        reason="wallet_mirror",
    )


def _terminal(
    wallet: tuple[int, float] | None,
    settlement_price: float | None,
    settlement_known: bool,
    evaluation_end: int,
) -> ExitDecision:
    """Wallet sell, else settlement, else unresolved."""

    if wallet is not None:
        return _wallet_decision(wallet)
    if settlement_known and settlement_price is not None:
        price = float(settlement_price)
        if math.isfinite(price):
            return ExitDecision(
                kind="settlement",
                trigger_ts=None,
                trigger_price=None,
                fill_ts=int(evaluation_end),
                fill_price=price,
                shares_sold=0.0,
                reason="settlement",
            )
    return ExitDecision(
        kind="unresolved",
        trigger_ts=None,
        trigger_price=None,
        fill_ts=None,
        fill_price=None,
        shares_sold=0.0,
        reason="no_settlement",
    )
