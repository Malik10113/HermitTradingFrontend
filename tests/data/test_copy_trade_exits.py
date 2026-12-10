"""Copy-trade stop/take trigger scan: pure decisions and frozen priority.

The scan never consumes liquidity: ``shares_sold`` is always 0.0 and the
engine owns the walk.  Every test uses in-memory lists; no ``var/``, no I/O.
"""

from __future__ import annotations

import copy
import math

import pytest

from backend.data.copy_trade.exits import (
    classify_exposure_change,
    scan_exit,
    select_net_reduction_trigger,
    select_reduction_trigger,
)
from backend.data.copy_trade.sltp_contracts import ExitSpec, PricePath


def _path(
    times: list[int],
    prices: list[float],
    *,
    start: int = 0,
) -> PricePath:
    return PricePath(
        times=times,
        prices=prices,
        notionals=[1.0] * len(times),
        start=start,
    )


def _scan(
    path: PricePath,
    *,
    entry: int = 100,
    stop: float | None = None,
    take: float | None = None,
    wallet: tuple[int, float] | None = None,
    settlement: float | None = None,
    known: bool = False,
    end: int = 1_000,
    model: str = "trigger_limit",
):
    return scan_exit(
        price_path=path,
        entry_fill_ts=entry,
        stop_price=stop,
        take_price=take,
        wallet_sell=wallet,
        settlement_price=settlement,
        settlement_known=known,
        evaluation_end=end,
        spec=ExitSpec(
            stop_bps=1_000 if stop is not None else None,
            take_bps=1_000 if take is not None else None,
            fill_model=model,
        ),
    )


# ---------------------------------------------------------------------------
# Entry boundary and purity
# ---------------------------------------------------------------------------


def test_entry_print_and_prints_at_or_before_entry_are_never_triggers() -> None:
    # The first two prints are at the entry second and would hit the stop if
    # they were eligible; ``start=0`` must still skip them.
    path = _path([90, 100, 100, 110, 120], [0.10, 0.10, 0.20, 0.60, 0.70])
    decision = _scan(path, entry=100, stop=0.50)
    assert decision.kind == "unresolved"
    assert decision.fill_ts is None


def test_start_index_is_respected() -> None:
    # A print after entry but before ``start`` is outside the supplied path
    # window and must not be used.
    path = _path([110, 120, 130], [0.40, 0.60, 0.70], start=1)
    decision = _scan(path, entry=100, stop=0.50)
    assert decision.kind == "unresolved"


def test_scan_is_pure_and_does_not_mutate_inputs() -> None:
    times = [110, 120]
    prices = [0.40, 0.35]
    path = _path(times, prices)
    before = (copy.deepcopy(times), copy.deepcopy(prices), path)

    first = _scan(path, entry=100, stop=0.50)
    second = _scan(path, entry=100, stop=0.50)

    assert first == second
    assert times == before[0]
    assert prices == before[1]
    assert path == before[2]
    assert first.shares_sold == 0.0


# ---------------------------------------------------------------------------
# Stop and take directions, YES-like and NO-like tokens
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entry_price", "stop", "take"),
    [
        (0.60, 0.54, 0.66),  # YES-like: mid probability
        (0.35, 0.315, 0.385),  # NO-like: also held long, stop below, take above
    ],
)
def test_stop_below_and_take_above_for_both_token_shapes(
    entry_price: float, stop: float, take: float
) -> None:
    down = _path([110, 120, 130], [entry_price - 0.005, stop - 0.02, stop - 0.03])
    stop_decision = _scan(down, entry=100, stop=stop, model="first_fill_past")
    assert stop_decision.kind == "stop_loss"
    assert stop_decision.trigger_ts == 120
    assert stop_decision.trigger_price == stop
    assert stop_decision.fill_price == stop - 0.02

    up = _path([110, 120, 130], [entry_price + 0.005, take + 0.02, take + 0.03])
    take_decision = _scan(up, entry=100, take=take, model="first_fill_past")
    assert take_decision.kind == "take_profit"
    assert take_decision.trigger_ts == 120
    assert take_decision.trigger_price == take
    assert take_decision.fill_price == take + 0.02


def test_earliest_trigger_wins_across_stop_and_take() -> None:
    path = _path([110, 120, 130], [0.70, 0.40, 0.30])
    decision = _scan(path, entry=100, stop=0.50, take=0.65)
    assert decision.kind == "take_profit"
    assert decision.trigger_ts == 110


def test_same_print_stop_wins_over_take() -> None:
    # Degenerate but legal levels: the stop check runs first on the print.
    path = _path([110], [0.55])
    decision = _scan(
        path, entry=100, stop=0.60, take=0.50, model="first_fill_past"
    )
    assert decision.kind == "stop_loss"
    assert decision.trigger_price == 0.60
    assert decision.fill_price == 0.55


# ---------------------------------------------------------------------------
# Wallet-sell priority
# ---------------------------------------------------------------------------


def test_same_second_wallet_sell_loses_to_protective_exit() -> None:
    path = _path([110, 120], [0.55, 0.70])
    decision = _scan(
        path,
        entry=100,
        take=0.50,
        wallet=(110, 0.56),
        settlement=0.0,
        known=True,
    )
    assert decision.kind == "take_profit"
    assert decision.trigger_ts == 110
    assert decision.fill_ts == 110


def test_wallet_sell_strictly_earlier_wins() -> None:
    path = _path([110, 120], [0.55, 0.70])
    decision = _scan(
        path,
        entry=100,
        take=0.50,
        wallet=(105, 0.45),
        settlement=0.0,
        known=True,
    )
    assert decision.kind == "wallet_sell"
    assert decision.trigger_ts == 105
    assert decision.trigger_price == 0.45
    assert decision.fill_ts is None
    assert decision.fill_price is None
    assert decision.shares_sold == 0.0


def test_wallet_sell_at_or_before_entry_is_not_an_exit() -> None:
    path = _path([110, 120], [0.55, 0.70])
    for stamp in (100, 90):
        decision = _scan(
            path,
            entry=100,
            take=0.50,
            wallet=(stamp, 0.40),
            settlement=0.0,
            known=True,
        )
        assert decision.kind == "take_profit"
        assert decision.trigger_ts == 110


def test_wallet_sell_after_evaluation_end_is_not_an_exit() -> None:
    path = _path([110], [0.60])
    decision = _scan(
        path,
        entry=100,
        wallet=(1_001, 0.60),
        settlement=1.0,
        known=True,
        end=1_000,
    )
    assert decision.kind == "settlement"


# ---------------------------------------------------------------------------
# trigger_limit fills
# ---------------------------------------------------------------------------


def test_trigger_limit_stop_gap_never_recovering_is_limit_unfilled() -> None:
    path = _path([110, 120, 130], [0.48, 0.45, 0.49])
    decision = _scan(path, entry=100, stop=0.50, settlement=0.0, known=True)
    assert decision.kind == "limit_unfilled"
    assert decision.trigger_ts == 110
    assert decision.trigger_price == 0.50
    assert decision.fill_ts is None
    assert decision.fill_price is None
    assert decision.shares_sold == 0.0


def test_limit_unfilled_holds_through_a_later_wallet_sell() -> None:
    # Pre-registered (sizing/SL-TP and stop-policy registrations): a
    # trigger_limit stop that gaps through is limit_unfilled and holds to
    # settlement. A copied-wallet sell after the trigger does not close it;
    # audit item A4 confirmed this is intended, not a defect.
    path = _path([110, 120, 130], [0.48, 0.45, 0.49])
    decision = _scan(
        path,
        entry=100,
        stop=0.50,
        wallet=(120, 0.45),
        settlement=0.0,
        known=True,
    )
    assert decision.kind == "limit_unfilled"
    assert decision.trigger_ts == 110


def test_trigger_limit_stop_fills_when_the_price_recovers_to_the_stop() -> None:
    path = _path([110, 120, 130, 140], [0.48, 0.45, 0.49, 0.52])
    decision = _scan(path, entry=100, stop=0.50)
    assert decision.kind == "stop_loss"
    assert decision.trigger_ts == 110
    assert decision.fill_ts == 140
    assert decision.fill_price == 0.50


def test_trigger_limit_stop_fills_on_the_trigger_print_at_the_stop() -> None:
    path = _path([110, 120], [0.50, 0.55])
    decision = _scan(path, entry=100, stop=0.50)
    assert decision.kind == "stop_loss"
    assert decision.trigger_ts == 110
    assert decision.fill_ts == 110
    assert decision.fill_price == 0.50


def test_trigger_limit_take_fills_at_the_take_not_a_gapped_better_print() -> None:
    path = _path([110], [0.80])
    decision = _scan(path, entry=100, take=0.50)
    assert decision.kind == "take_profit"
    assert decision.trigger_ts == 110
    assert decision.fill_ts == 110
    assert decision.fill_price == 0.50
    assert decision.trigger_price == 0.50


# ---------------------------------------------------------------------------
# first_fill_past fills
# ---------------------------------------------------------------------------


def test_first_fill_past_stop_fills_at_the_worse_trigger_print() -> None:
    path = _path([110, 120], [0.48, 0.40])
    decision = _scan(path, entry=100, stop=0.50, model="first_fill_past")
    assert decision.kind == "stop_loss"
    assert decision.trigger_ts == 110
    assert decision.trigger_price == 0.50
    assert decision.fill_ts == 110
    assert decision.fill_price == 0.48


def test_first_fill_past_take_fills_at_the_better_trigger_print() -> None:
    path = _path([110, 120], [0.62, 0.70])
    decision = _scan(path, entry=100, take=0.60, model="first_fill_past")
    assert decision.kind == "take_profit"
    assert decision.trigger_ts == 110
    assert decision.trigger_price == 0.60
    assert decision.fill_ts == 110
    assert decision.fill_price == 0.62


# ---------------------------------------------------------------------------
# Terminal states and wallet_only
# ---------------------------------------------------------------------------


def test_settlement_known_sets_the_evaluation_end_and_the_settlement_price() -> None:
    path = _path([110, 120], [0.60, 0.60])
    decision = _scan(path, entry=100, settlement=1.0, known=True, end=900)
    assert decision.kind == "settlement"
    assert decision.trigger_ts is None
    assert decision.fill_ts == 900
    assert decision.fill_price == 1.0
    assert decision.shares_sold == 0.0


def test_settlement_unknown_is_unresolved_and_invents_nothing() -> None:
    path = _path([110, 120], [0.60, 0.60])
    decision = _scan(path, entry=100, settlement=None, known=False)
    assert decision.kind == "unresolved"
    assert decision.trigger_ts is None
    assert decision.trigger_price is None
    assert decision.fill_ts is None
    assert decision.fill_price is None


def test_wallet_only_ignores_levels() -> None:
    path = _path([110, 120], [0.40, 0.80])
    decision = _scan(
        path,
        entry=100,
        stop=0.50,
        take=0.60,
        settlement=0.0,
        known=True,
        model="wallet_only",
    )
    assert decision.kind == "settlement"
    assert decision.fill_ts == 1_000


def test_wallet_only_mirrors_the_wallet_sell_inside_the_window() -> None:
    path = _path([110], [0.60])
    decision = _scan(
        path,
        entry=100,
        stop=0.50,
        take=0.70,
        wallet=(150, 0.61),
        model="wallet_only",
    )
    assert decision.kind == "wallet_sell"
    assert decision.trigger_ts == 150
    assert decision.trigger_price == 0.61
    assert decision.fill_ts is None


def test_both_levels_absent_behaves_like_wallet_only() -> None:
    path = _path([110], [0.60])
    decision = _scan(path, entry=100, settlement=1.0, known=True)
    assert decision.kind == "settlement"


def test_unknown_fill_model_and_priority_are_rejected() -> None:
    path = _path([110], [0.60])
    with pytest.raises(ValueError):
        _scan(path, entry=100, stop=0.50, model="native_stop")
    with pytest.raises(ValueError):
        scan_exit(
            price_path=path,
            entry_fill_ts=100,
            stop_price=0.50,
            take_price=None,
            wallet_sell=None,
            settlement_price=None,
            settlement_known=False,
            evaluation_end=1_000,
            spec=ExitSpec(
                stop_bps=1_000,
                take_bps=None,
                fill_model="first_fill_past",
                priority="take_then_stop_then_wallet",
            ),
        )


# ---------------------------------------------------------------------------
# Stage 4 cumulative wallet-reduction trigger
# ---------------------------------------------------------------------------


def _reduce(
    times: list[int],
    prices: list[float],
    shares: list[float],
    *,
    at_signal: float | None = 100.0,
    threshold: float = 0.5,
    after: int = 100,
    before: int = 1_000,
):
    return select_reduction_trigger(
        times=times,
        prices=prices,
        shares=shares,
        at_signal_shares=at_signal,
        threshold=threshold,
        after_ts=after,
        before_ts=before,
    )


def test_reduction_trigger_crosses_half_then_full_cumulatively() -> None:
    times = [110, 120, 130]
    prices = [0.60, 0.55, 0.50]
    shares = [30.0, 40.0, 30.0]
    # 30 % does not reach half; 70 % does, at the second print.
    half = _reduce(times, prices, shares, threshold=0.5)
    assert half is not None
    assert half[0] == 120
    assert half[1] == pytest.approx(0.55)
    assert half[2] == pytest.approx(0.7)
    # 70 % is short of a full reduction; 100 % crosses at the third print.
    full = _reduce(times, prices, shares, threshold=1.0)
    assert full is not None
    assert full[0] == 130
    assert full[1] == pytest.approx(0.50)
    assert full[2] == pytest.approx(1.0)


def test_reduction_trigger_caps_the_fraction_at_one() -> None:
    trigger = _reduce(
        [110, 120], [0.60, 0.55], [60.0, 60.0], at_signal=100.0, threshold=1.0
    )
    assert trigger == (120, pytest.approx(0.55), pytest.approx(1.0))


def test_reduction_trigger_triggers_on_a_fraction_of_exactly_half() -> None:
    trigger = _reduce([110, 120], [0.60, 0.55], [25.0, 25.0], threshold=0.5)
    assert trigger is not None
    assert trigger[0] == 120
    assert trigger[2] == pytest.approx(0.5)


def test_reduction_trigger_one_ulp_below_the_tolerance_does_not_trigger() -> None:
    # ``fraction >= threshold - 1e-12`` keeps a band under the threshold for
    # share-addition error.  The band's edge triggers; one ulp below it does
    # not, so the boundary is pinned rather than left to float luck.
    edge = 0.5 - 1e-12
    at_edge = _reduce([110], [0.60], [edge], at_signal=1.0, threshold=0.5)
    assert at_edge is not None
    assert at_edge[2] == pytest.approx(edge)

    below = math.nextafter(edge, 0.0)
    assert below < edge
    assert _reduce([110], [0.60], [below], at_signal=1.0, threshold=0.5) is None


def test_reduction_trigger_at_one_when_prints_sum_to_the_signal_holding() -> None:
    trigger = _reduce([110, 120], [0.60, 0.55], [30.0, 70.0], threshold=1.0)
    assert trigger is not None
    assert trigger[0] == 120
    assert trigger[2] == pytest.approx(1.0)


def test_reduction_trigger_needs_a_positive_denominator() -> None:
    args = ([110], [0.60], [100.0])
    assert _reduce(*args, at_signal=None, threshold=0.5) is None
    assert _reduce(*args, at_signal=0.0, threshold=0.5) is None
    assert _reduce(*args, at_signal=-5.0, threshold=0.5) is None
    assert _reduce(*args, at_signal=1e-13, threshold=0.5) is None


def test_reduction_trigger_not_reached_returns_none() -> None:
    assert _reduce([110, 120], [0.60, 0.55], [10.0, 10.0], threshold=0.5) is None


def test_reduction_trigger_window_bounds() -> None:
    # The lower bound is exclusive: a print at the entry second is not a sell.
    assert _reduce([100], [0.60], [100.0], after=100, before=200) is None
    # The upper bound is inclusive: a print exactly at ``before_ts`` counts.
    assert _reduce([200], [0.60], [100.0], after=100, before=200) == (
        200,
        pytest.approx(0.60),
        pytest.approx(1.0),
    )
    # A print after ``before_ts`` never counts, even from an ordered list.
    assert _reduce([201], [0.60], [100.0], after=100, before=200) is None


def test_reduction_trigger_is_repeatable_and_does_not_mutate_inputs() -> None:
    times = [110, 120, 130]
    prices = [0.60, 0.55, 0.50]
    shares = [30.0, 40.0, 30.0]
    before = (
        copy.deepcopy(times),
        copy.deepcopy(prices),
        copy.deepcopy(shares),
    )
    first = _reduce(times, prices, shares, threshold=0.5)
    second = _reduce(times, prices, shares, threshold=0.5)
    assert first == second
    assert (times, prices, shares) == before
    assert times == before[0]
    assert prices == before[1]
    assert shares == before[2]


# ---------------------------------------------------------------------------
# The sell index's share quantities feed the reduction selector
# ---------------------------------------------------------------------------


def _sell_frame(rows: list[tuple[str, int, int, float, float]]):
    import polars as pl

    return pl.DataFrame(
        {
            "wallet": [row[0] for row in rows],
            "token_id": [row[1] for row in rows],
            "timestamp": [row[2] for row in rows],
            "exec_price": [row[3] for row in rows],
            "cost_usd": [row[4] for row in rows],
        }
    )


def test_sell_index_returns_shares_and_an_inclusive_upper_bound() -> None:
    from backend.data.copy_trade.model import SellIndex

    index = SellIndex(
        _sell_frame(
            [
                ("w", 0, 100, 0.50, -600.0),  # 1,200 shares
                ("w", 0, 200, 0.25, -100.0),  # 400 shares, at ``before_ts``
                ("w", 0, 201, 0.50, -100.0),  # outside the window
            ]
        )
    )
    rows = index.sells_between("w", 0, after_ts=100, before_ts=200)
    assert rows == (
        (200, pytest.approx(0.25), pytest.approx(400.0)),
    )
    # ``first_after`` keeps its strict upper bound and ignores share counts.
    assert index.first_after("w", 0, after_ts=0, before_ts=200) == (100, 0.50)
    assert index.first_after("w", 0, after_ts=0, before_ts=1_000) == (100, 0.50)


def test_sell_index_skips_unusable_prices_and_shares() -> None:
    import math

    from backend.data.copy_trade.model import SellIndex

    index = SellIndex(
        _sell_frame(
            [
                ("w", 0, 100, 0.0, -10.0),  # zero price: shares are infinite
                ("w", 0, 110, math.nan, -10.0),
                ("w", 0, 120, 0.40, 0.0),  # zero notional: zero shares
                ("w", 0, 130, 0.40, -4.0),  # the only usable print
            ]
        )
    )
    assert index.sells_between("w", 0, after_ts=0, before_ts=1_000) == (
        (130, pytest.approx(0.40), pytest.approx(10.0)),
    )


# ---------------------------------------------------------------------------
# Vectorised trigger scan: identical answers to the one-print-at-a-time loop
# ---------------------------------------------------------------------------


def _reference_trigger(
    times,
    prices,
    *,
    start: int,
    entry: int,
    stop: float | None,
    take: float | None,
    model: str,
) -> tuple[str | None, int | None]:
    """An independent restatement of the frozen scan semantics."""

    for index in range(max(0, start), len(times)):
        if int(times[index]) <= entry:
            continue
        price = float(prices[index])
        if not math.isfinite(price):
            continue
        if stop is not None:
            hit = price <= stop if model == "trigger_limit" else price < stop
            if hit:
                return "stop_loss", index
        if take is not None:
            hit = price >= take if model == "trigger_limit" else price > take
            if hit:
                return "take_profit", index
    return None, None


def _raw_trigger(
    times,
    prices,
    *,
    start: int,
    entry: int,
    stop: float | None,
    take: float | None,
    model: str,
) -> tuple[str | None, int | None]:
    from backend.data.copy_trade.exits import _first_trigger

    return _first_trigger(
        times=times,
        prices=prices,
        start=start,
        entry_fill_ts=entry,
        stop=stop,
        take=take,
        fill_model=model,
    )


def test_vectorised_scan_matches_reference_on_seeded_random_paths() -> None:
    import numpy as np

    rng = np.random.default_rng(0)
    models = ("trigger_limit", "first_fill_past", "wallet_only")
    early_stop_cases = 0
    for case in range(20_000):
        model = models[case % len(models)]
        length = int(rng.integers(0, 40))
        # Ascending integer stamps around the entry second, plus duplicate
        # seconds; ``int`` stamps are the ``PricePath`` case.
        times = 95 + np.cumsum(rng.integers(0, 4, size=length, dtype=np.int64))
        base = rng.uniform(0.0, 1.0, size=length)
        if length:
            poison = rng.integers(0, 12, size=length)
            base[poison == 0] = np.nan
            base[poison == 1] = np.inf
            base[poison == 2] = -np.inf
        prices = base
        stop = None if case % 4 == 1 else float(rng.uniform(0.05, 0.95))
        take = None if case % 4 == 2 else float(rng.uniform(0.05, 0.95))
        start = int(rng.integers(-3, 6))
        entry = 100
        # Roughly a third of the cases cross the stop on the very first print
        # the scan is allowed to look at, with a take level that only trips
        # later: the take pass must stop at the stop index and still agree
        # with the reference loop.
        if stop is not None and length and float(rng.random()) < 1.0 / 3.0:
            eligible = np.flatnonzero(times > entry)
            if eligible.size:
                first_eligible = max(int(eligible[0]), start, 0)
                if first_eligible < length:
                    prices[first_eligible] = stop * 0.5
                    if take is not None:
                        later = prices[first_eligible + 1 :]
                        np.maximum(later, min(1.0, take + 0.05), out=later)
                    early_stop_cases += 1
        expected = _reference_trigger(
            times,
            prices,
            start=start,
            entry=entry,
            stop=stop,
            take=take,
            model=model,
        )
        assert (
            _raw_trigger(
                times,
                prices,
                start=start,
                entry=entry,
                stop=stop,
                take=take,
                model=model,
            )
            == expected
        ), (case, model, times, prices, stop, take, start)

    # The generator really did produce the case the take bound is about.
    assert early_stop_cases > 1_000


def test_vector_scan_keeps_parity_when_the_stop_trips_early() -> None:
    import numpy as np

    from backend.data.copy_trade.exits import _first_trigger_scan, _first_trigger_vector

    length = 20_000
    stamps = np.arange(1_000, 1_000 + length, dtype=np.int64)
    values = np.full(length, 0.60)
    values[0] = 0.10  # the first eligible print trips the stop
    values[10_000:] = 0.95  # the take only trips far after the stop

    expected = ("stop_loss", 0)
    loop = _first_trigger_scan(
        times=stamps,
        prices=values,
        start=0,
        entry_fill_ts=999,
        stop=0.50,
        take=0.90,
        fill_model="trigger_limit",
    )
    vector = _first_trigger_vector(
        stamps=stamps,
        values=values,
        start=0,
        entry_fill_ts=999,
        stop=0.50,
        take=0.90,
        fill_model="trigger_limit",
    )
    assert vector == loop == expected
    # The scan also stops at the first eligible print: no masking after it.
    assert _raw_trigger(
        stamps,
        values,
        start=0,
        entry=999,
        stop=0.50,
        take=0.90,
        model="trigger_limit",
    ) == expected
    # A take with no stop level still needs the whole slice, and finds it.
    assert _raw_trigger(
        stamps,
        values,
        start=0,
        entry=999,
        stop=None,
        take=0.90,
        model="trigger_limit",
    ) == ("take_profit", 10_000)


def test_vector_scan_sees_a_take_inside_the_stop_prefix() -> None:
    import numpy as np

    from backend.data.copy_trade.exits import _first_trigger_scan, _first_trigger_vector

    length = 20_000
    stamps = np.arange(1_000, 1_000 + length, dtype=np.int64)
    values = np.full(length, 0.60)
    values[7] = 0.95  # take trips before the stop
    values[5_000:] = 0.10  # stop trips much later

    expected = ("take_profit", 7)
    assert (
        _first_trigger_vector(
            stamps=stamps,
            values=values,
            start=0,
            entry_fill_ts=999,
            stop=0.50,
            take=0.90,
            fill_model="trigger_limit",
        )
        == _first_trigger_scan(
            times=stamps,
            prices=values,
            start=0,
            entry_fill_ts=999,
            stop=0.50,
            take=0.90,
            fill_model="trigger_limit",
        )
        == expected
    )
    # A take on the print *after* the stop index must not win.
    values[7] = 0.60
    values[5_001] = 0.95
    assert _raw_trigger(
        stamps,
        values,
        start=0,
        entry=999,
        stop=0.50,
        take=0.90,
        model="trigger_limit",
    ) == ("stop_loss", 5_000)
    # A take on the print immediately *before* the stop index still wins: the
    # bound is the stop index, so nothing inside the prefix is masked out.
    values[5_001] = 0.60
    values[4_999] = 0.95
    assert _raw_trigger(
        stamps,
        values,
        start=0,
        entry=999,
        stop=0.50,
        take=0.90,
        model="trigger_limit",
    ) == ("take_profit", 4_999)


def test_vector_scan_tie_still_prefers_the_stop() -> None:
    import numpy as np

    from backend.data.copy_trade.exits import _first_trigger_scan, _first_trigger_vector

    length = 20_000
    stamps = np.arange(1_000, 1_000 + length, dtype=np.int64)
    values = np.full(length, 0.55)
    # Equal to both levels under ``trigger_limit``.  With ``stop == take`` every
    # other price is either above the take or below the stop, so the tie is
    # necessarily at the first eligible print.
    values[0] = 0.50

    expected = ("stop_loss", 0)
    assert (
        _first_trigger_vector(
            stamps=stamps,
            values=values,
            start=0,
            entry_fill_ts=999,
            stop=0.50,
            take=0.50,
            fill_model="trigger_limit",
        )
        == _first_trigger_scan(
            times=stamps,
            prices=values,
            start=0,
            entry_fill_ts=999,
            stop=0.50,
            take=0.50,
            fill_model="trigger_limit",
        )
        == expected
    )
    # Same print, strict model: 0.50 < 0.60 is a stop and 0.50 > 0.40 is a
    # take, so the stop still wins the tie.
    single = np.array([1_100], dtype=np.int64)
    assert (
        _first_trigger_vector(
            stamps=single,
            values=np.array([0.50]),
            start=0,
            entry_fill_ts=999,
            stop=0.60,
            take=0.40,
            fill_model="first_fill_past",
        )
        == _first_trigger_scan(
            times=single,
            prices=np.array([0.50]),
            start=0,
            entry_fill_ts=999,
            stop=0.60,
            take=0.40,
            fill_model="first_fill_past",
        )
        == ("stop_loss", 0)
    )


def test_stop_wins_when_one_print_satisfies_both_levels() -> None:
    # Equality hits both levels under ``trigger_limit``; the stop must win.
    times = [110, 120]
    prices = [0.50, 0.10]
    assert _raw_trigger(
        times,
        prices,
        start=0,
        entry=100,
        stop=0.50,
        take=0.50,
        model="trigger_limit",
    ) == ("stop_loss", 0)
    # Strict model: 0.50 < 0.60 is a stop and 0.50 > 0.40 is a take.
    assert _raw_trigger(
        times,
        prices,
        start=0,
        entry=100,
        stop=0.60,
        take=0.40,
        model="first_fill_past",
    ) == ("stop_loss", 0)
    # Earlier take only wins when the stop is not hit at that print.
    assert _raw_trigger(
        [110, 120],
        [0.90, 0.10],
        start=0,
        entry=100,
        stop=0.50,
        take=0.80,
        model="trigger_limit",
    ) == ("take_profit", 0)


def test_print_exactly_at_entry_is_skipped() -> None:
    times = [95, 100, 100, 101, 102]
    prices = [0.10, 0.10, 0.10, 0.40, 0.10]
    # Prints at or before the entry second never trigger; ``start=0`` too.
    assert _raw_trigger(
        times,
        prices,
        start=0,
        entry=100,
        stop=0.50,
        take=None,
        model="trigger_limit",
    ) == ("stop_loss", 3)
    # Duplicate second at the trigger is not skipped: 101 > 100.
    assert _raw_trigger(
        [100, 101, 101],
        [0.10, 0.10, 0.10],
        start=0,
        entry=100,
        stop=0.50,
        take=None,
        model="trigger_limit",
    ) == ("stop_loss", 1)
    # Negative ``start`` clamps to the first element.
    assert _raw_trigger(
        times,
        prices,
        start=-2,
        entry=100,
        stop=0.50,
        take=None,
        model="trigger_limit",
    ) == ("stop_loss", 3)


def test_non_finite_prices_are_skipped_not_hits() -> None:
    times = [110, 120, 130, 140]
    prices = [math.nan, math.inf, -math.inf, 0.10]
    assert _raw_trigger(
        times,
        prices,
        start=0,
        entry=100,
        stop=0.50,
        take=None,
        model="trigger_limit",
    ) == ("stop_loss", 3)
    # A non-finite print cannot satisfy a take either.
    assert _raw_trigger(
        [110, 120],
        [math.nan, math.inf],
        start=0,
        entry=100,
        stop=None,
        take=0.50,
        model="trigger_limit",
    ) == (None, None)


def test_unsorted_times_keep_the_reference_answer() -> None:
    times = [130, 110, 120]
    prices = [0.10, 0.90, 0.95]
    expected = _reference_trigger(
        times,
        prices,
        start=0,
        entry=100,
        stop=0.50,
        take=0.80,
        model="trigger_limit",
    )
    assert expected == ("stop_loss", 0)  # first print in stored order wins
    assert (
        _raw_trigger(
            times,
            prices,
            start=0,
            entry=100,
            stop=0.50,
            take=0.80,
            model="trigger_limit",
        )
        == expected
    )
    # A descending path indexed from ``start=1`` also agrees with the loop.
    assert (
        _raw_trigger(
            [200, 150, 140],
            [0.55, 0.10, 0.60],
            start=1,
            entry=100,
            stop=0.50,
            take=0.50,
            model="trigger_limit",
        )
        == ("stop_loss", 1)
    )


def test_vectorised_and_loop_helpers_agree_on_edges() -> None:
    import numpy as np

    from backend.data.copy_trade.exits import _first_trigger_scan, _first_trigger_vector

    cases = [
        (np.array([], dtype=np.int64), np.array([], dtype=float)),
        (np.array([100], dtype=np.int64), np.array([0.10])),
        (np.array([100, 101], dtype=np.int64), np.array([0.90, 0.90])),
        (np.array([101, 102, 103], dtype=np.int64), np.array([0.10, 0.60, 0.10])),
    ]
    for stamps, values in cases:
        loop = _first_trigger_scan(
            times=stamps,
            prices=values,
            start=0,
            entry_fill_ts=100,
            stop=0.50,
            take=0.80,
            fill_model="trigger_limit",
        )
        vector = _first_trigger_vector(
            stamps=stamps,
            values=values,
            start=0,
            entry_fill_ts=100,
            stop=0.50,
            take=0.80,
            fill_model="trigger_limit",
        )
        assert vector == loop, (stamps, values)


def test_vectorised_and_loop_helpers_agree_on_float_stamps() -> None:
    import numpy as np

    from backend.data.copy_trade.exits import _first_trigger_scan, _first_trigger_vector

    # Non-integral float stamps: the scan truncates with ``int(times[i])``, so
    # the vector path must use the same truncation for its entry bound.  The
    # 100.9 print is a crossing price, which makes a missing truncation visible.
    cases = [
        (np.array([100.0, 100.9, 101.0, 101.5]), np.array([0.10, 0.90, 0.10, 0.95])),
        (np.array([100.0, 100.4, 100.9]), np.array([0.10, 0.60, 0.55])),
        (
            np.array([100.0, 100.25, 101.75, 102.5, 103.125]),
            np.array([0.90, 0.95, 0.10, 0.60, 0.20]),
        ),
        (np.array([100.5, 100.99]), np.array([0.90, 0.95])),
        (np.array([101.5]), np.array([0.60])),
    ]
    for stamps, values in cases:
        loop = _first_trigger_scan(
            times=stamps,
            prices=values,
            start=0,
            entry_fill_ts=100,
            stop=0.50,
            take=0.80,
            fill_model="trigger_limit",
        )
        vector = _first_trigger_vector(
            stamps=stamps,
            values=values,
            start=0,
            entry_fill_ts=100,
            stop=0.50,
            take=0.80,
            fill_model="trigger_limit",
        )
        reference = _reference_trigger(
            stamps,
            values,
            start=0,
            entry=100,
            stop=0.50,
            take=0.80,
            model="trigger_limit",
        )
        assert vector == loop == reference, (stamps, values)

    # A sub-second print after the entry second is not eligible even when it
    # crosses the take: 100.9 truncates to the entry second.
    assert _raw_trigger(
        [100.0, 100.9, 101.0],
        [0.10, 0.95, 0.90],
        start=0,
        entry=100,
        stop=None,
        take=0.80,
        model="trigger_limit",
    ) == ("take_profit", 2)


# ---------------------------------------------------------------------------
# Stage 4 net-exposure reduction trigger (experimental, beside the gross one)
# ---------------------------------------------------------------------------


def _net(
    times: list[int],
    prices: list[float],
    deltas: list[float],
    *,
    at_signal: float | None = 1000.0,
    threshold: float = 0.5,
    after: int = 100,
    before: int = 1_000,
):
    return select_net_reduction_trigger(
        times=times,
        prices=prices,
        deltas=deltas,
        at_signal_position=at_signal,
        threshold=threshold,
        after_ts=after,
        before_ts=before,
    )


def test_net_reduction_matches_the_review_worked_example() -> None:
    # Q0 = 1000: buy 400, sell 500, sell 100.  Gross sells sum to 600 (60 %) so
    # the gross baseline fires on the final sell at threshold 0.6; net exposure
    # only falls 1000 -> 1400 -> 900 -> 800, so the net trigger does not fire at
    # 0.6 and fires at 0.2 with fraction 0.2 on that same final sell.
    times = [110, 120, 130]
    prices = [0.60, 0.55, 0.50]
    deltas = [400.0, -500.0, -100.0]

    gross = select_reduction_trigger(
        times=[120, 130],
        prices=[0.55, 0.50],
        shares=[500.0, 100.0],
        at_signal_shares=1000.0,
        threshold=0.6,
        after_ts=100,
        before_ts=1_000,
    )
    assert gross is not None
    assert gross[0] == 130
    assert gross[2] == pytest.approx(0.6)

    assert _net(times, prices, deltas, threshold=0.6) is None
    net = _net(times, prices, deltas, threshold=0.2)
    assert net is not None
    assert net[0] == 130
    assert net[1] == pytest.approx(0.50)
    assert net[2] == pytest.approx(0.2)


def test_net_reduction_triggers_on_the_first_print_that_crosses() -> None:
    # Same prints in sell-first order: the first sell already cuts exposure by
    # half, so a 0.2 threshold fires there, at fraction 0.5.  Pins the
    # first-crossing rule from the frozen contract, buys included.
    trigger = _net(
        [110, 120, 130],
        [0.60, 0.55, 0.50],
        [-500.0, 400.0, -100.0],
        threshold=0.2,
    )
    assert trigger == (110, pytest.approx(0.60), pytest.approx(0.5))
    assert (
        _net(
            [110, 120, 130],
            [0.60, 0.55, 0.50],
            [-500.0, 400.0, -100.0],
            threshold=0.6,
        )
        is None
    )


def test_net_reduction_agrees_with_gross_on_a_pure_sell_path() -> None:
    # No post-signal buys: both triggers fire on the same print with the same
    # fraction, because cumulative sold equals the fall in net exposure.
    times = [110, 120, 130]
    prices = [0.60, 0.55, 0.50]
    deltas = [-300.0, -300.0, -400.0]
    net = _net(times, prices, deltas, threshold=0.6)
    gross = _reduce(
        times, prices, [300.0, 300.0, 400.0], at_signal=1000.0, threshold=0.6
    )
    assert net is not None and gross is not None
    assert net == gross
    assert net[0] == 120
    assert net[2] == pytest.approx(0.6)


def test_net_reduction_window_bounds() -> None:
    # The lower bound is exclusive: a print at ``after_ts`` is not a change.
    assert _net([100], [0.60], [-1000.0], after=100, before=200) is None
    # The upper bound is inclusive.
    assert _net([200], [0.60], [-1000.0], after=100, before=200) == (
        200,
        pytest.approx(0.60),
        pytest.approx(1.0),
    )
    # A print after ``before_ts`` never counts, even from an ordered list.
    assert _net([201], [0.60], [-1000.0], after=100, before=200) is None


def test_net_reduction_skips_unusable_prints_without_moving_exposure() -> None:
    # The +250 buy print carries a non-finite price, so it must not be counted:
    # net exposure goes 1000 -> 700 -> (skipped) -> 400, a 60 % reduction.  If
    # the skipped buy had been applied the reduction would be 35 %.
    times = [110, 120, 130]
    prices = [0.60, math.nan, 0.50]
    deltas = [-300.0, 250.0, -300.0]
    trigger = _net(times, prices, deltas, threshold=0.5)
    assert trigger is not None
    assert trigger[0] == 130
    assert trigger[1] == pytest.approx(0.50)
    assert trigger[2] == pytest.approx(0.6)

    # A zero delta is skipped as well and does not disturb the running position.
    zero = _net([110, 120], [0.60, 0.55], [0.0, -1000.0], threshold=1.0)
    assert zero == (120, pytest.approx(0.55), pytest.approx(1.0))


def test_net_reduction_caps_the_fraction_when_exposure_goes_negative() -> None:
    # Sells overshoot the signal holding after a buy: Q0 = 100, then -60 and
    # -80 leave -40, a raw 140 % reduction that is reported as 100 %.
    trigger = _net(
        [110, 120], [0.60, 0.55], [-60.0, -80.0], at_signal=100.0, threshold=1.0
    )
    assert trigger == (120, pytest.approx(0.55), pytest.approx(1.0))


def test_net_reduction_needs_a_positive_denominator() -> None:
    args = ([110], [0.60], [-1000.0])
    assert _net(*args, at_signal=None, threshold=0.5) is None
    assert _net(*args, at_signal=0.0, threshold=0.5) is None
    assert _net(*args, at_signal=-5.0, threshold=0.5) is None
    assert _net(*args, at_signal=math.nan, threshold=0.5) is None
    assert _net(*args, at_signal=1e-13, threshold=0.5) is None


def test_net_reduction_not_reached_returns_none() -> None:
    # A buy first, then a small sell: exposure never drops below 90 % of Q0.
    assert _net([110, 120], [0.60, 0.55], [500.0, -100.0], threshold=0.5) is None
    assert _net([], [], [], threshold=0.5) is None


def test_net_reduction_rejects_a_non_positive_threshold() -> None:
    for bad in (0.0, -0.1, math.nan):
        with pytest.raises(ValueError):
            _net([110], [0.60], [-1000.0], threshold=bad)
    # Validation runs before the ``Q0`` guard, so a missing or invalid baseline
    # cannot mask a malformed threshold.
    for missing in (None, 0.0, -5.0, math.nan):
        with pytest.raises(ValueError):
            _net([110], [0.60], [-1000.0], at_signal=missing, threshold=0.0)
    # The caller validates the upper bound; above 1.0 the capped fraction can
    # never reach it, so the function simply does not trigger.
    assert _net([110], [0.60], [-1000.0], threshold=1.5) is None


def test_net_reduction_rejects_misaligned_lengths() -> None:
    with pytest.raises(ValueError, match="3 times, 2 prices, 2 deltas"):
        _net([110, 120, 130], [0.60, 0.55], [-10.0, -10.0], threshold=0.5)
    # Length validation also precedes the ``Q0`` guard.
    with pytest.raises(ValueError, match="3 times, 2 prices, 2 deltas"):
        _net(
            [110, 120, 130],
            [0.60, 0.55],
            [-10.0, -10.0],
            at_signal=None,
            threshold=0.5,
        )


def test_net_reduction_is_repeatable_and_does_not_mutate_inputs() -> None:
    times = [110, 120, 130]
    prices = [0.60, 0.55, 0.50]
    deltas = [400.0, -500.0, -100.0]
    before = (
        copy.deepcopy(times),
        copy.deepcopy(prices),
        copy.deepcopy(deltas),
    )
    first = _net(times, prices, deltas, threshold=0.2)
    second = _net(times, prices, deltas, threshold=0.2)
    assert first == second == (130, pytest.approx(0.50), pytest.approx(0.2))
    assert (times, prices, deltas) == before


@pytest.mark.parametrize(
    ("previous", "delta", "kind"),
    [
        (0.0, 5.0, "open"),
        (0.0, -5.0, "reverse"),
        (0.0, 0.0, "hold"),
        (10.0, 5.0, "increase"),
        (10.0, 0.0, "hold"),
        (10.0, -4.0, "reduce"),
        (10.0, -10.0, "close"),
        (10.0, -11.0, "reverse"),
        (-10.0, -5.0, "increase"),
        (-10.0, 0.0, "hold"),
        (-10.0, 4.0, "reduce"),
        (-10.0, 10.0, "close"),
        (-10.0, 11.0, "reverse"),
    ],
)
def test_classify_exposure_change_table(
    previous: float, delta: float, kind: str
) -> None:
    assert classify_exposure_change(previous, delta) == kind


def test_classify_exposure_change_tolerance_boundaries() -> None:
    # Within 1e-12 of zero the move is a hold / close; one step beyond it is a
    # real increase / reverse.
    assert classify_exposure_change(0.0, 5e-13) == "hold"
    assert classify_exposure_change(0.0, -5e-13) == "hold"
    assert classify_exposure_change(0.0, 2e-12) == "open"
    assert classify_exposure_change(10.0, -10.0 - 5e-13) == "close"
    assert classify_exposure_change(-10.0, 10.0 + 5e-13) == "close"
    assert classify_exposure_change(10.0, -10.0 - 2e-12) == "reverse"
    assert classify_exposure_change(10.0, 5e-13) == "hold"

    with pytest.raises(ValueError):
        classify_exposure_change(math.nan, 1.0)
    with pytest.raises(ValueError):
        classify_exposure_change(1.0, math.inf)

