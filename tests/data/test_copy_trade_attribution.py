"""Behaviour tests for the copy-trade entry-attribution helpers.

Synthetic, offline, no fixtures: these pin the pure math and aggregation
contracts frozen in ``test_copy_trade_entry_attribution_contract.py``.
"""

from __future__ import annotations

import math

import pytest

from backend.data.copy_trade.attribution import (
    PRICE_BUCKET_EDGES,
    group_by,
    logit,
    logit_change,
    price_bucket,
    price_deterioration_bps,
    rank_deciles,
    summarise_rows,
)


# --- logit -----------------------------------------------------------------


def test_logit_of_half_is_zero() -> None:
    assert logit(0.5) == 0.0


def test_logit_is_monotonic() -> None:
    prices = [0.01, 0.05, 0.1, 0.25, 0.5, 0.75, 0.9, 0.95, 0.99]
    values = [logit(price) for price in prices]
    assert all(later > earlier for earlier, later in zip(values, values[1:]))


def test_logit_clamps_zero_and_one() -> None:
    assert math.isfinite(logit(0.0))
    assert math.isfinite(logit(1.0))
    assert logit(0.0) == logit(1e-9)
    assert logit(1.0) == logit(1.0 - 1e-9)
    assert logit(0.0) < 0.0 < logit(1.0)


def test_logit_rejects_non_finite() -> None:
    for bad in (math.nan, math.inf, -math.inf):
        with pytest.raises(ValueError):
            logit(bad)


def test_logit_rejects_out_of_range_clamp() -> None:
    with pytest.raises(ValueError):
        logit(0.5, clamp=0.0)
    with pytest.raises(ValueError):
        logit(0.5, clamp=0.6)


# --- logit_change ----------------------------------------------------------


def test_logit_change_positive_when_copy_pays_more() -> None:
    assert logit_change(0.55, 0.50) > 0.0
    assert logit_change(0.50, 0.55) < 0.0


def test_logit_change_equal_prices_is_zero() -> None:
    assert logit_change(0.3, 0.3) == 0.0


def test_logit_change_differs_across_probability_levels() -> None:
    low = logit_change(0.55, 0.50)
    high = logit_change(0.99, 0.95)
    assert low > 0.0 and high > 0.0
    assert low != high
    # A move near certainty is a much larger log-odds change than the same
    # five-point move near the middle of the price range.
    assert high > low


def test_logit_change_none_outside_open_unit_interval() -> None:
    assert logit_change(0.0, 0.5) is None
    assert logit_change(1.0, 0.5) is None
    assert logit_change(0.5, 0.0) is None
    assert logit_change(0.5, 1.0) is None
    assert logit_change(-0.1, 0.5) is None


def test_logit_change_none_for_non_finite() -> None:
    assert logit_change(math.nan, 0.5) is None
    assert logit_change(0.5, math.inf) is None


# --- price_deterioration_bps -----------------------------------------------


def test_deterioration_sign_and_scale() -> None:
    assert price_deterioration_bps(0.55, 0.50) == pytest.approx(1_000.0)
    assert price_deterioration_bps(0.45, 0.50) == pytest.approx(-1_000.0)
    assert price_deterioration_bps(0.50, 0.50) == 0.0


def test_deterioration_none_for_bad_signal() -> None:
    assert price_deterioration_bps(0.5, 0.0) is None
    assert price_deterioration_bps(0.5, -0.1) is None
    assert price_deterioration_bps(0.5, math.nan) is None
    assert price_deterioration_bps(math.inf, 0.5) is None


# --- price_bucket ----------------------------------------------------------


def test_bucket_edges_are_half_open() -> None:
    assert price_bucket(0.0) == "0.00-0.10"
    assert price_bucket(0.0999) == "0.00-0.10"
    assert price_bucket(0.10) == "0.10-0.25"
    assert price_bucket(0.25) == "0.25-0.50"
    assert price_bucket(0.5) == "0.50-0.75"
    assert price_bucket(0.75) == "0.75-0.90"
    assert price_bucket(0.90) == "0.90-1.00"


def test_bucket_last_bucket_is_inclusive() -> None:
    assert price_bucket(1.0) == "0.90-1.00"
    assert price_bucket(0.999999) == "0.90-1.00"


def test_bucket_unknown_cases() -> None:
    assert price_bucket(-0.01) == "unknown"
    assert price_bucket(1.01) == "unknown"
    assert price_bucket(math.nan) == "unknown"
    assert price_bucket(math.inf) == "unknown"
    assert price_bucket(0.5, edges=()) == "unknown"
    assert price_bucket(0.5, edges=(0.5,)) == "unknown"


def test_bucket_custom_edges() -> None:
    assert price_bucket(0.5, edges=(0.0, 0.5, 1.0)) == "0.50-1.00"
    assert price_bucket(0.5, edges=(0.0, 0.4, 0.8, 1.0)) == "0.40-0.80"
    assert price_bucket(1.0, edges=(0.0, 0.4, 0.8, 1.0)) == "0.80-1.00"


def test_default_edges_constant_is_frozen() -> None:
    assert PRICE_BUCKET_EDGES == (0.0, 0.1, 0.25, 0.5, 0.75, 0.9, 1.0)


# --- rank_deciles ----------------------------------------------------------


def test_deciles_empty() -> None:
    assert rank_deciles([]) == []


def test_deciles_small_n_uses_lowest_buckets() -> None:
    # ranks 0, 1, 2 map to deciles 1, 4, 7 for n=3.
    assert rank_deciles([0.9, 0.1, 0.5]) == [7, 1, 4]
    assert rank_deciles([0.1]) == [1]


def test_deciles_range_and_ordering() -> None:
    values = [index / 20 for index in range(20)]
    deciles = rank_deciles(values)
    assert len(deciles) == 20
    assert deciles[0] == 1
    assert deciles[-1] == 10
    assert all(1 <= decile <= 10 for decile in deciles)
    assert deciles == sorted(deciles)


def test_deciles_ties_are_deterministic() -> None:
    values = [0.5, 0.5, 0.5, 0.5]
    first = rank_deciles(values)
    second = rank_deciles(list(values))
    # Ties break on original position, so each gets its own ordinal decile.
    assert first == second == [1, 3, 6, 8]


def test_deciles_do_not_mutate_input() -> None:
    values = [0.3, 0.1, 0.2]
    snapshot = list(values)
    rank_deciles(values)
    assert values == snapshot


def test_deciles_reject_non_finite() -> None:
    with pytest.raises(ValueError):
        rank_deciles([0.1, math.nan])
    with pytest.raises(ValueError):
        rank_deciles([math.inf])


# --- summarise_rows --------------------------------------------------------


def _row(
    exit_kind: str,
    net: float | None,
    holding: float | None = None,
) -> dict[str, object]:
    return {
        "exit_kind": exit_kind,
        "net_pnl_excl_fees_usd": net,
        "holding_seconds": holding,
    }


def test_summarise_empty() -> None:
    summary = summarise_rows([])
    assert summary == {
        "n": 0,
        "settlement_n": 0,
        "settlement_net_usd": 0.0,
        "wallet_sell_n": 0,
        "wallet_sell_net_usd": 0.0,
        "unresolved_n": 0,
        "total_net_usd": 0.0,
        "win_rate": None,
        "mean_holding_seconds": None,
    }


def test_summarise_mixed_kinds() -> None:
    rows = [
        _row("settlement", 4.0, 100.0),
        _row("settlement", -2.0, 200.0),
        _row("wallet_sell", 3.0, 50.0),
        _row("unresolved", None, None),
    ]
    summary = summarise_rows(rows)
    assert summary["n"] == 4
    assert summary["settlement_n"] == 2
    assert summary["settlement_net_usd"] == 2.0
    assert summary["wallet_sell_n"] == 1
    assert summary["wallet_sell_net_usd"] == 3.0
    assert summary["unresolved_n"] == 1
    assert summary["total_net_usd"] == 5.0
    assert summary["win_rate"] == pytest.approx(2 / 3)
    assert summary["mean_holding_seconds"] == pytest.approx(350.0 / 3.0)


def test_unresolved_is_counted_but_never_zeroed_into_pnl() -> None:
    rows = [_row("settlement", 1.0), _row("unresolved", None), _row("unresolved", None)]
    summary = summarise_rows(rows)
    assert summary["unresolved_n"] == 2
    assert summary["total_net_usd"] == 1.0
    assert summary["win_rate"] == 1.0


def test_unresolved_with_numeric_net_still_excluded() -> None:
    summary = summarise_rows([_row("settlement", 1.0), _row("unresolved", 99.0)])
    assert summary["unresolved_n"] == 1
    assert summary["total_net_usd"] == 1.0


def test_win_rate_none_when_nothing_resolved() -> None:
    summary = summarise_rows([_row("unresolved", None)])
    assert summary["win_rate"] is None
    assert summary["mean_holding_seconds"] is None


def test_resolved_row_requires_numeric_net() -> None:
    with pytest.raises(ValueError):
        summarise_rows([_row("settlement", None)])
    with pytest.raises(ValueError):
        summarise_rows([_row("wallet_sell", math.nan)])


def test_unknown_exit_kind_rejected() -> None:
    with pytest.raises(ValueError):
        summarise_rows([_row("mystery", 1.0)])


def test_summary_key_set_is_exact() -> None:
    assert set(summarise_rows([])) == {
        "n",
        "settlement_n",
        "settlement_net_usd",
        "wallet_sell_n",
        "wallet_sell_net_usd",
        "unresolved_n",
        "total_net_usd",
        "win_rate",
        "mean_holding_seconds",
    }


# --- group_by --------------------------------------------------------------


def test_group_by_empty() -> None:
    assert group_by([], key="league") == []


def test_group_by_sorts_lexicographically() -> None:
    rows = [
        {**_row("settlement", 1.0), "league": "epl"},
        {**_row("settlement", 2.0), "league": "bundesliga"},
        {**_row("settlement", 3.0), "league": "epl"},
    ]
    grouped = group_by(rows, key="league")
    assert [entry["league"] for entry in grouped] == ["bundesliga", "epl"]
    assert grouped[0]["n"] == 1
    assert grouped[0]["settlement_net_usd"] == 2.0
    assert grouped[1]["n"] == 2
    assert grouped[1]["settlement_net_usd"] == 4.0


def test_group_by_explicit_order_then_unknown_sorted() -> None:
    rows = [
        {**_row("settlement", 1.0), "band": "c"},
        {**_row("settlement", 1.0), "band": "a"},
        {**_row("settlement", 1.0), "band": "b"},
        {**_row("settlement", 1.0), "band": "z"},
    ]
    grouped = group_by(rows, key="band", order=["z", "a"])
    assert [entry["band"] for entry in grouped] == ["z", "a", "b", "c"]


def test_group_by_missing_key_is_unknown() -> None:
    rows = [
        {**_row("settlement", 1.0), "league": "epl"},
        _row("settlement", 2.0),
        {**_row("settlement", 3.0), "league": None},
    ]
    grouped = group_by(rows, key="league")
    assert [entry["league"] for entry in grouped] == ["epl", "unknown"]
    assert grouped[1]["n"] == 2


def test_group_by_attaches_summary_and_keeps_key() -> None:
    rows = [{**_row("wallet_sell", 2.0), "league": "epl"}]
    (entry,) = group_by(rows, key="league")
    assert entry["league"] == "epl"
    assert entry["wallet_sell_n"] == 1
    assert entry["total_net_usd"] == 2.0
