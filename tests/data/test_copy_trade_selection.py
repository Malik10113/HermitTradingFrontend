"""Point-in-time stop/take selection: pure, deterministic, no clock, no data."""

from __future__ import annotations

import hashlib
import json
import random
from datetime import datetime, timezone

import pytest

from backend.data.copy_trade.entry_filter_contracts import (
    FILTER_FIELD,
    SELECTION_MODES,
)
from backend.data.copy_trade.entry_filters import (
    FilterSpec,
    apply_filter,
    monthly_net,
    select_specs,
    specs_for_family,
)
from backend.data.copy_trade.selection import (
    MIN_SELECTION_TRADES,
    SELECTION_METHODS,
    select_pairs,
)
from backend.data.copy_trade.sltp_contracts import Pair, PairMonthly

MONTHS = ("2025-01", "2025-02", "2025-03")


def row(
    stop: int | None,
    take: int | None,
    month: str,
    net: float,
    trades: int,
) -> PairMonthly:
    return PairMonthly(
        pair=Pair(stop_bps=stop, take_bps=take),
        month=month,
        net_usd=net,
        closed_trades=trades,
    )


def test_default_min_trades_matches_contract() -> None:
    assert MIN_SELECTION_TRADES == 10
    assert SELECTION_METHODS == ("rolling_1m", "expanding", "full_sample")


# ---------------------------------------------------------------------------
# rolling_1m
# ---------------------------------------------------------------------------


def test_rolling_1m_uses_only_prior_month() -> None:
    cheap = Pair(1000, 1000)
    pricey = Pair(3000, 3000)
    results = [
        row(1000, 1000, "2025-01", 50.0, 20),
        row(3000, 3000, "2025-01", 10.0, 20),
        # The current month's huge net must not influence its own choice ...
        row(3000, 3000, "2025-02", 10_000.0, 20),
        row(1000, 1000, "2025-02", -10_000.0, 20),
        # ... and neither must a later one.
        row(3000, 3000, "2025-03", 99_999.0, 20),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="rolling_1m")
    assert chosen["2025-02"] == cheap
    assert chosen["2025-03"] == pricey


def test_rolling_1m_first_month_has_no_prior_month() -> None:
    chosen = select_pairs(
        months=MONTHS,
        results=[row(1000, 1000, "2025-01", 500.0, 50)],
        method="rolling_1m",
    )
    assert chosen["2025-01"] is None
    # February sees January; March sees only February, which has no rows, so
    # there is no qualifying pair and the fallback applies.
    assert chosen["2025-02"] == Pair(1000, 1000)
    assert chosen["2025-03"] is None


def test_rolling_1m_single_month_returns_none() -> None:
    assert select_pairs(
        months=["2025-01"],
        results=[row(1000, 1000, "2025-01", 1.0, 50)],
        method="rolling_1m",
    ) == {"2025-01": None}


def test_rolling_1m_uses_preceding_entry_not_calendar_month() -> None:
    # ``months`` skips 2025-02: the preceding entry is 2025-01, which is the
    # only history the brief allows (a calendar gap is not an empty history).
    chosen = select_pairs(
        months=["2025-01", "2025-03"],
        results=[row(2000, 2000, "2025-01", 40.0, 12)],
        method="rolling_1m",
    )
    assert chosen["2025-01"] is None
    assert chosen["2025-03"] == Pair(2000, 2000)


# ---------------------------------------------------------------------------
# expanding
# ---------------------------------------------------------------------------


def test_expanding_uses_only_months_before_current() -> None:
    a = Pair(500, 500)
    b = Pair(2000, 2000)
    results = [
        row(500, 500, "2025-01", 100.0, 20),
        row(2000, 2000, "2025-01", 10.0, 20),
        row(500, 500, "2025-02", -500.0, 20),
        row(2000, 2000, "2025-02", 5.0, 20),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="expanding")
    assert chosen["2025-01"] is None
    assert chosen["2025-02"] == a  # January: 100 beats 10
    # January+February: a = -400, b = 15 -> b wins.
    assert chosen["2025-03"] == b


def test_expanding_is_unchanged_by_future_months() -> None:
    results = [
        row(1000, 1000, "2025-01", 100.0, 20),
        row(3000, 3000, "2025-01", -100.0, 20),
        row(3000, 3000, "2025-02", 50.0, 20),
    ]
    baseline = select_pairs(months=MONTHS, results=results, method="expanding")
    extended = select_pairs(
        months=[*MONTHS, "2025-04"],
        results=[*results, row(1000, 1000, "2025-04", -10_000.0, 20)],
        method="expanding",
    )
    assert {month: extended[month] for month in MONTHS} == baseline
    assert extended["2025-04"] == Pair(1000, 1000)


# ---------------------------------------------------------------------------
# full_sample
# ---------------------------------------------------------------------------


def test_full_sample_uses_every_month_for_one_pair() -> None:
    results = [
        row(1000, 1000, "2025-01", 10.0, 20),
        row(1000, 1000, "2025-02", 10.0, 20),
        row(3000, 5000, "2025-03", 55.0, 20),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="full_sample")
    expected = Pair(3000, 5000)
    assert chosen == {month: expected for month in MONTHS}


def test_full_sample_with_no_eligible_pair_is_all_none() -> None:
    # Three months x 3 closed trades = 9 cumulative, below the 10 minimum.
    results = [
        row(1000, 1000, "2025-01", 999.0, 3),
        row(1000, 1000, "2025-02", 999.0, 3),
        row(1000, 1000, "2025-03", 999.0, 3),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="full_sample")
    assert chosen == {month: None for month in MONTHS}


# ---------------------------------------------------------------------------
# minimum closed trades
# ---------------------------------------------------------------------------


def test_min_trades_boundary() -> None:
    results = [
        # 9 closed trades: ineligible, even with the best net.
        row(500, 500, "2025-01", 1_000.0, 9),
        # 10 closed trades: eligible.
        row(3000, 3000, "2025-01", 1.0, 10),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="rolling_1m")
    assert chosen["2025-02"] == Pair(3000, 3000)


def test_no_eligible_pair_falls_back_to_none() -> None:
    results = [
        row(500, 500, "2025-01", 1_000.0, 5),
        row(1000, 1000, "2025-01", 900.0, 9),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="rolling_1m")
    assert chosen["2025-02"] is None


def test_min_trades_counts_are_summed_across_duplicate_rows() -> None:
    # 5 + 5 closed trades in the same month/pair reaches the 10 minimum.
    results = [
        row(1000, 1000, "2025-01", 10.0, 5),
        row(1000, 1000, "2025-01", 15.0, 5),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="rolling_1m")
    assert chosen["2025-02"] == Pair(1000, 1000)


def test_higher_min_closed_trades_can_exclude_everything() -> None:
    results = [row(1000, 1000, "2025-01", 10.0, 15)]
    chosen = select_pairs(
        months=MONTHS,
        results=results,
        method="rolling_1m",
        min_closed_trades=16,
    )
    assert chosen["2025-02"] is None
    assert (
        select_pairs(
            months=MONTHS,
            results=results,
            method="rolling_1m",
            min_closed_trades=15,
        )["2025-02"]
        == Pair(1000, 1000)
    )


# ---------------------------------------------------------------------------
# tie-breaks
# ---------------------------------------------------------------------------


def test_tie_on_net_prefers_wider_stop() -> None:
    results = [
        row(500, 500, "2025-01", 100.0, 20),
        row(3000, 500, "2025-01", 100.0, 20),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="rolling_1m")
    assert chosen["2025-02"] == Pair(3000, 500)


def test_tie_on_net_and_stop_prefers_wider_take() -> None:
    results = [
        row(2000, 500, "2025-01", 100.0, 20),
        row(2000, 5000, "2025-01", 100.0, 20),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="rolling_1m")
    assert chosen["2025-02"] == Pair(2000, 5000)


def test_complete_tie_prefers_no_sltp_fallback() -> None:
    results = [
        row(3000, 5000, "2025-01", 100.0, 20),
        row(None, None, "2025-01", 100.0, 20),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="rolling_1m")
    assert chosen["2025-02"] is None
    # full_sample must report the same canonical fallback for every month.
    assert select_pairs(
        months=MONTHS, results=results, method="full_sample"
    ) == {month: None for month in MONTHS}


def test_no_sltp_loses_when_a_pair_earns_more() -> None:
    results = [
        row(None, None, "2025-01", 50.0, 20),
        row(1000, 1000, "2025-01", 60.0, 20),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="rolling_1m")
    assert chosen["2025-02"] == Pair(1000, 1000)


# ---------------------------------------------------------------------------
# aggregation and absence
# ---------------------------------------------------------------------------


def test_duplicate_rows_are_summed_not_replaced() -> None:
    results = [
        row(1000, 1000, "2025-01", 10.0, 6),
        row(1000, 1000, "2025-01", 10.0, 6),  # total 20 net, 12 trades
        row(2000, 2000, "2025-01", 19.0, 6),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="rolling_1m")
    assert chosen["2025-02"] == Pair(1000, 1000)


def test_pairs_absent_from_history_are_not_candidates() -> None:
    results = [
        # The only pair observed in January loses money; a pair that exists
        # only in February must not win February's choice as a zero-filled
        # candidate.
        row(1000, 1000, "2025-01", -50.0, 20),
        row(3000, 3000, "2025-02", 1_000.0, 20),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="expanding")
    assert chosen["2025-02"] == Pair(1000, 1000)
    # March legitimately sees both months and picks the profitable pair.
    assert chosen["2025-03"] == Pair(3000, 3000)


def test_nan_net_row_does_not_count_toward_min_trades() -> None:
    # Pair A (the wider, so ordered first) has 6 resolved trades plus a 6-trade
    # row whose net is NaN.  The NaN row is unresolved, so A has 6 trades (< 10)
    # and is not eligible; B is.  If the NaN trades were counted, A would win
    # because a NaN net never displaces the first candidate.
    nan = float("nan")
    results = [
        row(3000, 3000, "2025-01", 10.0, 6),
        row(3000, 3000, "2025-01", nan, 6),
        row(2000, 2000, "2025-01", 1.0, 10),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="rolling_1m")
    assert chosen["2025-02"] == Pair(2000, 2000)


def test_nan_net_row_does_not_contribute_to_net_sum() -> None:
    # Pair A nets 10.0 (the NaN row adds nothing); B nets 9.0.  If the NaN
    # leaked into A's sum, A's net would be NaN and B would win on comparison.
    nan = float("nan")
    results = [
        row(1000, 1000, "2025-01", 10.0, 10),
        row(1000, 1000, "2025-01", nan, 0),
        row(2000, 2000, "2025-01", 9.0, 10),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="rolling_1m")
    assert chosen["2025-02"] == Pair(1000, 1000)


def test_none_net_row_is_excluded_like_nan() -> None:
    # Same shape as the NaN case: the unresolved row's 10 trades must not count.
    results = [
        row(1000, 1000, "2025-01", 10.0, 6),
        row(1000, 1000, "2025-01", None, 10),  # type: ignore[arg-type]
        row(2000, 2000, "2025-01", 1.0, 10),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="rolling_1m")
    assert chosen["2025-02"] == Pair(2000, 2000)


def test_finite_rows_are_unchanged_by_unresolved_filter() -> None:
    # Adding and removing an unresolved row for an unrelated pair must not move
    # the choice made from finite rows.
    nan = float("nan")
    finite = [
        row(1000, 1000, "2025-01", 10.0, 10),
        row(2000, 2000, "2025-01", 9.0, 10),
    ]
    with_unresolved = [*finite, row(3000, 3000, "2025-01", nan, 50)]
    assert select_pairs(
        months=MONTHS, results=finite, method="expanding"
    ) == select_pairs(months=MONTHS, results=with_unresolved, method="expanding")


def test_results_for_unknown_months_are_ignored() -> None:
    results = [
        row(3000, 3000, "2024-12", 1_000.0, 20),
        row(1000, 1000, "2025-01", 1.0, 20),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="expanding")
    assert chosen["2025-02"] == Pair(1000, 1000)


def test_empty_months_returns_empty_mapping() -> None:
    assert select_pairs(months=[], results=[], method="rolling_1m") == {}
    assert select_pairs(months=[], results=[], method="full_sample") == {}


def test_generator_input_is_consumed_once() -> None:
    results = (
        item
        for item in [
            row(1000, 1000, "2025-01", 10.0, 20),
            row(2000, 2000, "2025-01", 1.0, 20),
        ]
    )
    chosen = select_pairs(months=MONTHS, results=results, method="expanding")
    assert chosen["2025-02"] == Pair(1000, 1000)


# ---------------------------------------------------------------------------
# determinism and validation
# ---------------------------------------------------------------------------


def test_rerun_is_identical() -> None:
    results = [
        row(500, 500, "2025-01", 100.0, 20),
        row(3000, 5000, "2025-01", 100.0, 20),
        row(1000, 2000, "2025-02", -20.0, 11),
        row(None, None, "2025-02", 3.0, 30),
    ]
    first = select_pairs(months=MONTHS, results=results, method="expanding")
    second = select_pairs(
        months=MONTHS, results=list(reversed(results)), method="expanding"
    )
    assert first == second
    assert (
        select_pairs(months=MONTHS, results=results, method="expanding") == first
    )


def test_unknown_method_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown selection method"):
        select_pairs(months=MONTHS, results=[], method="best_effort")


def test_months_must_be_strictly_ascending() -> None:
    with pytest.raises(ValueError, match="strictly ascending"):
        select_pairs(
            months=["2025-02", "2025-01"], results=[], method="expanding"
        )


def test_duplicate_months_are_rejected() -> None:
    with pytest.raises(ValueError, match="strictly ascending"):
        select_pairs(
            months=["2025-01", "2025-01"], results=[], method="expanding"
        )


@pytest.mark.parametrize("bad", ["2025-13", "2025-1", "2025/01", "202501"])
def test_malformed_month_labels_are_rejected(bad: str) -> None:
    with pytest.raises(ValueError):
        select_pairs(months=[bad], results=[], method="expanding")


def test_min_closed_trades_must_be_non_negative() -> None:
    with pytest.raises(ValueError, match="min_closed_trades"):
        select_pairs(
            months=MONTHS,
            results=[],
            method="expanding",
            min_closed_trades=-1,
        )


def test_no_month_at_or_after_current_month_is_used() -> None:
    """A later month's result cannot leak into an earlier month's choice."""

    leaky = [
        row(1000, 1000, "2025-01", 1.0, 20),
        row(3000, 3000, "2025-02", 1_000.0, 500),
        row(3000, 3000, "2025-03", 10_000.0, 500),
    ]
    for method in ("rolling_1m", "expanding"):
        chosen = select_pairs(months=MONTHS, results=leaky, method=method)
        assert chosen["2025-01"] is None
        assert chosen["2025-02"] == Pair(1000, 1000)
    # Sanity: the same input under full_sample does use the future months and
    # is therefore labelled in-sample by the caller, not by this function.
    assert select_pairs(months=MONTHS, results=leaky, method="full_sample")[
        "2025-01"
    ] == Pair(3000, 3000)


def test_long_float_sum_is_exact_across_duplicate_rows() -> None:
    # Ten 0.1 rows sum to exactly 1.0 under math.fsum; a naive ``+=`` loop does
    # not, and could flip a tie-break.  Both pairs are eligible, so the wider
    # stop wins only when the nets compare equal.
    results = [row(1000, 1000, "2025-01", 0.1, 2) for _ in range(10)]
    results.append(row(3000, 3000, "2025-01", 1.0, 20))
    chosen = select_pairs(months=MONTHS, results=results, method="rolling_1m")
    assert chosen["2025-02"] == Pair(3000, 3000)


# ---------------------------------------------------------------------------
# entry-filter expanding selection: settlement gate (copy_trade.entry_filters)
# ---------------------------------------------------------------------------


def _utc(day: str) -> int:
    year, month, date = (int(part) for part in day.split("-"))
    return int(datetime(year, month, date, tzinfo=timezone.utc).timestamp())


def _trade(decided: str, exit_ts: int | None, net: float) -> dict:
    return {
        "decision_month": decided,
        "exit_ts": exit_ts,
        "condition_id": f"{decided}-{exit_ts}-{net}",
        "net_pnl_excl_fees_usd": net,
    }


def _entry_selection(rows: list[dict]) -> dict[str, dict]:
    # Months come from the rows, so each month under test gets an unsettled
    # placeholder: no exit_ts, no net, so it can never feed a later prior.
    months = {row["decision_month"] for row in rows}
    rows = [
        *rows,
        *(_trade(month, None, None) for month in ("2026-02", "2026-03") if month not in months),
    ]
    spec = FilterSpec(family="price_band", label="test", low=None, high=None)
    path = select_specs(rows, mode="expanding", spec=spec, min_selection_trades=1)
    return {entry["month"]: entry for entry in path["months"]}


def test_trade_still_open_at_month_start_does_not_count_for_that_month() -> None:
    # Jan trade A is decided in January and exits in February (-10).  Jan trade
    # B settles in January (+1).  February may only see B.
    rows = [
        _trade("2026-01", _utc("2026-02-15"), -10.0),
        _trade("2026-01", _utc("2026-01-20"), 1.0),
    ]
    feb = _entry_selection(rows)["2026-02"]
    assert feb["selected"] is True
    assert feb["reason"] is None


def test_trade_that_exits_in_the_month_counts_from_the_next_month() -> None:
    # A is -10 and exits in February, so March sees A.  February's own trade
    # exits on 2026-02-10 (+5), so March's prior is -10 + 1 + 5 = -4.
    rows = [
        _trade("2026-01", _utc("2026-02-15"), -10.0),
        _trade("2026-01", _utc("2026-01-20"), 1.0),
        _trade("2026-02", _utc("2026-02-10"), 5.0),
    ]
    march = _entry_selection(rows)["2026-03"]
    assert march["selected"] is False
    assert march["reason"] == "prior_net_nonpositive"
    # Without A the same prior is +6 and March would be selected.
    without_a = [row for row in rows if row["exit_ts"] != _utc("2026-02-15")]
    assert _entry_selection(without_a)["2026-03"]["selected"] is True


def test_row_without_exit_ts_is_not_settled_and_does_not_count() -> None:
    rows = [
        _trade("2026-01", _utc("2026-01-20"), 1.0),
        _trade("2026-01", None, 1_000.0),
    ]
    feb = _entry_selection(rows)["2026-02"]
    assert feb["selected"] is True
    march_rows = [*rows, _trade("2026-02", _utc("2026-02-10"), -5.0)]
    march = _entry_selection(march_rows)["2026-03"]
    assert march["selected"] is False
    assert march["reason"] == "prior_net_nonpositive"


def _feb_path(rows: list[dict], min_selection_trades: int) -> dict:
    # Feb is decided on the January rows; the Feb placeholder only makes Feb a
    # month of the path.
    spec = FilterSpec(family="price_band", label="test", low=None, high=None)
    path = select_specs(
        [*rows, _trade("2026-02", None, None)],
        mode="expanding",
        spec=spec,
        min_selection_trades=min_selection_trades,
    )
    return {entry["month"]: entry for entry in path["months"]}["2026-02"]


def test_settled_row_with_null_net_does_not_reach_min_selection_trades() -> None:
    # A January trade settles (exit_ts in January) with an unresolved net.  It
    # is not a resolved trade, so one such row cannot satisfy a minimum of 1.
    feb = _feb_path([_trade("2026-01", _utc("2026-01-20"), None)], 1)
    assert feb["selected"] is False
    assert feb["reason"] == "insufficient_prior"


def test_null_net_rows_do_not_count_toward_minimum_next_to_resolved_row() -> None:
    # One resolved and one unresolved settled trade: the resolved count is 1,
    # below the minimum of 2, so February is not selected.
    rows = [
        _trade("2026-01", _utc("2026-01-20"), None),
        _trade("2026-01", _utc("2026-01-21"), 2.0),
    ]
    feb = _feb_path(rows, 2)
    assert feb["selected"] is False
    assert feb["reason"] == "insufficient_prior"


def test_settled_row_with_real_net_reaches_min_selection_trades() -> None:
    # The same two-trade minimum is met once a second resolved net exists.
    rows = [
        _trade("2026-01", _utc("2026-01-20"), None),
        _trade("2026-01", _utc("2026-01-21"), 2.0),
        _trade("2026-01", _utc("2026-01-22"), 3.0),
    ]
    feb = _feb_path(rows, 2)
    assert feb["selected"] is True
    assert feb["reason"] is None


def test_expanding_selection_refuses_rows_without_exit_ts_key() -> None:
    # A row with no exit_ts key at all is a schema error, not an unsettled trade.
    rows = [
        {"decision_month": "2026-01", "net_pnl_excl_fees_usd": 1.0},
        _trade("2026-01", _utc("2026-01-20"), 1.0),
    ]
    spec = FilterSpec(family="price_band", label="test", low=None, high=None)
    with pytest.raises(ValueError, match="exit_ts"):
        select_specs(rows, mode="expanding", spec=spec, min_selection_trades=1)


def test_expanding_selection_accepts_exit_ts_none_as_unsettled() -> None:
    rows = [
        _trade("2026-01", _utc("2026-01-20"), 1.0),
        _trade("2026-01", None, 1_000.0),
    ]
    feb = _entry_selection(rows)["2026-02"]
    assert feb["selected"] is True


# ---------------------------------------------------------------------------
# pin: select_specs / monthly_net / apply_filter outputs before optimisation
# ---------------------------------------------------------------------------

_PIN_MONTHS = (
    "2025-10",
    "2025-11",
    "2025-12",
    "2026-01",
    "2026-02",
    "2026-03",
    "2026-04",
    "2026-05",
    "2026-06",
)
_PIN_NETS = (1.0, -1.0, 2.5, -2.5, 0.1, 0.2, -0.3, 0.0)
_PIN_SHA256 = "4ded8b0fead73d09b76c30867c10a6e1ca9c44b1b693f4e9b6aba01489de9594"


def _pin_rows() -> list[dict]:
    """480 seeded rows: ties, nulls, a gap month, boundary and float exits."""

    rng = random.Random(20261211)
    rows: list[dict] = []
    for _ in range(480):
        decided: str | None = rng.choice(_PIN_MONTHS)
        if decided == "2026-03":
            decided = "2026-04"  # keeps 2026-03 an empty month of the path
        if rng.random() < 0.03:
            decided = None
        base = _utc(f"{decided or '2025-10'}-01")
        roll = rng.random()
        if roll < 0.12:
            exit_ts: int | float | None = None
        elif roll < 0.20:
            exit_ts = base  # exits exactly at the start of its own month
        elif roll < 0.25:
            exit_ts = _utc(f"{rng.choice(_PIN_MONTHS)}-01")  # exact boundary
        else:
            exit_ts = base + rng.randrange(-20, 120) * 86400 + rng.randrange(86400)
        if exit_ts is not None and rng.random() < 0.05:
            exit_ts = float(exit_ts) + 0.5  # truncated by int() in the selector
        roll = rng.random()
        if roll < 0.18:
            net: float | None = None
        elif roll < 0.45:
            net = rng.choice(_PIN_NETS)
        else:
            net = round(rng.uniform(-40.0, 60.0), 4)
        price = (
            None
            if rng.random() < 0.04
            else rng.choice((0.0, 0.25, 0.33, 0.5, 0.75, 0.9, 1.0))
            if rng.random() < 0.5
            else round(rng.random(), 4)
        )
        wallet_roi = (
            None if rng.random() < 0.04 else round(rng.uniform(-0.5, 1.5), 3)
        )
        rows.append(
            {
                "decision_month": decided,
                "exit_ts": exit_ts,
                "net_pnl_excl_fees_usd": net,
                "condition_id": f"0xc{rng.randrange(40):02d}",
                "wallet": f"0xw{rng.randrange(7)}",
                FILTER_FIELD["price_band"]: price,
                FILTER_FIELD["wallet_roi"]: wallet_roi,
                "wallet_insufficient_history": rng.random() < 0.05,
                "cohort": "pin",
                "delay_seconds": 0,
            }
        )
    return rows


def _pin_outputs() -> dict:
    rows = _pin_rows()
    out: dict = {"monthly_all": monthly_net(rows)}
    for family in ("price_band", "wallet_roi"):
        for spec in specs_for_family(family):
            kept, coverage = apply_filter(rows, spec)
            entry: dict = {
                "coverage": coverage,
                "monthly_kept": monthly_net(kept),
                "selections": {},
            }
            for mode in SELECTION_MODES:
                for min_trades in (1, 3, 10):
                    entry["selections"][f"{mode}/{min_trades}"] = select_specs(
                        kept,
                        mode=mode,
                        spec=spec,
                        min_selection_trades=min_trades,
                    )
            out[f"{family}/{spec.label}"] = entry
    return out


def test_pinned_expanding_path_readable_values() -> None:
    selection = _pin_outputs()["price_band/p090_100"]["selections"]["expanding/10"]
    assert selection["selected_months"] == [
        "2026-01",
        "2026-02",
        "2026-04",
        "2026-05",
        "2026-06",
    ]
    assert selection["selected_n"] == 62
    assert selection["selected_net_pnl_usd"] == 356.0009


def test_select_specs_outputs_are_pinned_before_optimisation() -> None:
    # Key order, value types (int vs float vs None) and list order are all in
    # the canonical JSON; any drift in one of them changes the digest.
    canonical = json.dumps(_pin_outputs(), allow_nan=False)
    assert hashlib.sha256(canonical.encode("utf-8")).hexdigest() == _PIN_SHA256


def test_negative_infinite_net_row_is_unresolved_and_excluded() -> None:
    # Pair A nets 10.0 over 10 trades; its -inf row (0 trades) must not turn A's
    # net into -inf.  Pair B nets 9.0, so A has to win.
    inf = float("inf")
    results = [
        row(1000, 1000, "2025-01", 10.0, 10),
        row(1000, 1000, "2025-01", -inf, 0),
        row(2000, 2000, "2025-01", 9.0, 10),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="rolling_1m")
    assert chosen["2025-02"] == Pair(1000, 1000)


def test_positive_infinite_net_row_does_not_win_or_count() -> None:
    # Pair B's +inf row carries 10 trades; if it counted, B would reach the
    # minimum with an infinite net and beat A.  It is unresolved, so A wins.
    inf = float("inf")
    results = [
        row(1000, 1000, "2025-01", 10.0, 10),
        row(2000, 2000, "2025-01", 9.0, 10),
        row(2000, 2000, "2025-01", inf, 10),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="rolling_1m")
    assert chosen["2025-02"] == Pair(1000, 1000)


def test_infinite_net_row_alone_leaves_pair_ineligible() -> None:
    inf = float("inf")
    results = [
        row(1000, 1000, "2025-01", inf, 10),
        row(2000, 2000, "2025-01", 1.0, 10),
    ]
    chosen = select_pairs(months=MONTHS, results=results, method="rolling_1m")
    assert chosen["2025-02"] == Pair(2000, 2000)
