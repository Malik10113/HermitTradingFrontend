"""Point-in-time stop-loss / take-profit parameter selection for copy trades.

Pure functions only.  This module answers one question: given the monthly net
P&L and closed-trade count of every ``(stop_bps, take_bps)`` pair, which pair
would have been chosen for month ``M`` using **only** information available
before ``M`` began?

The three methods mirror the price-band study in :mod:`backend.data.copy_trade.bands`:

* ``rolling_1m``: month ``M`` reuses the single best pair of the immediately
  preceding entry in ``months``;
* ``expanding``: month ``M`` uses the best cumulative pair over every month
  strictly before ``M``;
* ``full_sample``: one pair chosen over the whole sample and returned for every
  month.  This is an in-sample upper bound, never a headline result; the caller
  labels it.

Ties are resolved deterministically and exactly as the frozen design states:
highest net first, then the **wider** stop, then the **wider** take, then the
no-SL/TP fallback.  A pair whose stop and take are both ``None`` *is* the
fallback and is reported as ``None``.

No future data can enter a decision: a month's history is always a prefix of
``months`` that stops strictly before the month itself, so a result that
arrives late (or a month appended later) cannot change an earlier choice.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence

from backend.data.copy_trade.sltp_contracts import (
    MIN_SELECTION_TRADES,
    SELECTION_METHODS,
    Pair,
    PairMonthly,
)

__all__ = [
    "MIN_SELECTION_TRADES",
    "SELECTION_METHODS",
    "select_pairs",
]

_MONTH_PATTERN = re.compile(r"^(\d{4})-(\d{2})$")
_NO_SLTP = (None, None)


def _month_index(month: object) -> int:
    """Return a sortable integer for a ``"YYYY-MM"`` label."""

    if not isinstance(month, str):
        raise ValueError(f"month must be a 'YYYY-MM' string, got {month!r}")
    match = _MONTH_PATTERN.match(month)
    if match is None:
        raise ValueError(f"month must be a 'YYYY-MM' string, got {month!r}")
    year, number = int(match.group(1)), int(match.group(2))
    if not 1 <= number <= 12:
        raise ValueError(f"month has an out-of-range month number: {month!r}")
    return year * 12 + (number - 1)


def _validate_months(months: Sequence[str]) -> list[str]:
    ordered = list(months)
    if not ordered:
        return ordered
    indices = [_month_index(month) for month in ordered]
    for index in range(1, len(ordered)):
        if indices[index] <= indices[index - 1]:
            raise ValueError(
                "months must be strictly ascending and unique; "
                f"{ordered[index]!r} follows {ordered[index - 1]!r}"
            )
    return ordered


def _pair_rank(pair: Pair) -> tuple[float, float]:
    """Sort key: wider stop first, then wider take; no level counts as widest."""

    stop = math.inf if pair.stop_bps is None else float(pair.stop_bps)
    take = math.inf if pair.take_bps is None else float(pair.take_bps)
    return (-stop, -take)


def _selection(pair: Pair) -> Pair | None:
    """Report the canonical no-SL/TP pair as the ``None`` fallback."""

    if (pair.stop_bps, pair.take_bps) == _NO_SLTP:
        return None
    return pair


def _is_unresolved_net(value: object) -> bool:
    """A null, NaN or infinite net is unresolved: it adds to neither sum nor count.

    Owner decision 2026-12-11: NaN is treated exactly like None; ±inf is handled
    the same way so one non-finite row cannot dominate a pair's net.
    """

    if value is None:
        return True
    return isinstance(value, float) and not math.isfinite(value)


def _aggregate(
    results: Iterable[PairMonthly], months: Sequence[str]
) -> tuple[
    dict[Pair, dict[str, list[float]]],
    dict[Pair, dict[str, int]],
]:
    """Per-pair per-month net values and closed-trade counts.

    Months outside ``months`` are ignored rather than invented: this function
    only ever answers for the months it was asked about.  Rows with an
    unresolved net are skipped entirely, so their trades do not count either.
    """

    known = set(months)
    nets: dict[Pair, dict[str, list[float]]] = {}
    counts: dict[Pair, dict[str, int]] = {}
    for row in results:
        month = row.month
        if month not in known:
            continue
        if _is_unresolved_net(row.net_usd):
            continue
        nets.setdefault(row.pair, {}).setdefault(month, []).append(
            float(row.net_usd)
        )
        counts.setdefault(row.pair, {})
        counts[row.pair][month] = (
            counts[row.pair].get(month, 0) + int(row.closed_trades)
        )
    return nets, counts


def _window_totals(
    pair: Pair,
    window: Sequence[str],
    nets: dict[Pair, dict[str, list[float]]],
    counts: dict[Pair, dict[str, int]],
) -> tuple[float, int] | None:
    """Sum ``(net_usd, closed_trades)`` over ``window``; ``None`` when absent.

    A pair with no observation in the window has no result at all -- it is not
    treated as a zero-net, zero-trade candidate.
    """

    pair_nets = nets.get(pair)
    if not pair_nets:
        return None
    present = [month for month in window if month in pair_nets]
    if not present:
        return None
    net = math.fsum(value for month in present for value in pair_nets[month])
    trades = sum(counts[pair].get(month, 0) for month in present)
    return net, trades


def select_pairs(
    *,
    months: Sequence[str],
    results: Iterable[PairMonthly],
    method: str,
    min_closed_trades: int = MIN_SELECTION_TRADES,
) -> dict[str, Pair | None]:
    """Map every month in ``months`` to the pair chosen for that month.

    ``months`` are ``"YYYY-MM"`` labels in strictly ascending order.  ``results``
    carries one row per ``(pair, month)``; a month/pair that appears more than
    once is summed.  ``None`` means the no-SL/TP fallback (wallet-mirror /
    settlement exits only).

    The chosen pair for ``M`` uses only months strictly before ``M``, so the
    return value for a month never depends on that month or any later one.
    """

    if method not in SELECTION_METHODS:
        raise ValueError(f"unknown selection method: {method!r}")
    if not isinstance(min_closed_trades, int) or min_closed_trades < 0:
        raise ValueError(
            f"min_closed_trades must be a non-negative int, got {min_closed_trades!r}"
        )
    ordered_months = _validate_months(months)
    if not ordered_months:
        return {}

    nets, counts = _aggregate(results, ordered_months)
    ordered_pairs = sorted(nets, key=_pair_rank)

    def best(window: Sequence[str]) -> Pair | None:
        chosen: Pair | None = None
        chosen_net: float | None = None
        for pair in ordered_pairs:
            totals = _window_totals(pair, window, nets, counts)
            if totals is None:
                continue
            net, trades = totals
            if trades < min_closed_trades:
                continue
            # ``ordered_pairs`` is widest-stop/take first, so a strict ``>``
            # keeps the wider pair on a net tie.
            if chosen_net is None or net > chosen_net:
                chosen, chosen_net = pair, net
        return None if chosen is None else _selection(chosen)

    if method == "full_sample":
        pair = best(ordered_months)
        return {month: pair for month in ordered_months}

    selection: dict[str, Pair | None] = {}
    for index, month in enumerate(ordered_months):
        if method == "rolling_1m":
            window = ordered_months[index - 1 : index] if index else []
        else:  # expanding
            window = ordered_months[:index]
        selection[month] = best(window)
    return selection
