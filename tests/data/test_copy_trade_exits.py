"""Copy-trade stop/take trigger scan: pure decisions and frozen priority.

The scan never consumes liquidity: ``shares_sold`` is always 0.0 and the
engine owns the walk.  Every test uses in-memory lists; no ``var/``, no I/O.
"""

from __future__ import annotations

import copy
import math

import pytest

from backend.data.copy_trade.exits import scan_exit, select_reduction_trigger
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
