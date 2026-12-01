"""Wallet-month returns, correlation and allocation weights.

Every fixture is inline and hand-computed: no network, no ``var/`` and no
sibling repository is touched.  The accounting convention under test is the one
in :mod:`backend.data.factors.returns` -- a condition's notional and its
realised PnL are booked together in the month the outcome became knowable (the
later of ``resolved_ts`` and the last fill, the ``leaderboards._aggregate``
convention), the fills of an unsettled condition stay with their fill month, and
no value is invented for a month that has not settled.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

import polars as pl
import pytest

from backend.data.factors.returns import (
    allocation_weights,
    concentration_hhi,
    portfolio_month_returns,
    wallet_correlation,
    wallet_month_returns,
)

MONTHS = ("2024-01", "2024-02", "2024-03", "2024-04")


def ts(month: int, day: int = 1) -> int:
    """Epoch seconds of a UTC instant inside 2024-<month>."""
    return int(datetime(2024, month, day, 12, tzinfo=timezone.utc).timestamp())


def event(
    wallet: str,
    condition: str,
    *,
    month: int,
    day: int = 3,
    usd: float = 100.0,
    tokens: float = 200.0,
    settlement: float | None = 1.0,
    resolved_month: int | None = None,
    resolved_day: int = 25,
    token_symbol: str = "YES",
) -> dict[str, object]:
    """One fill with a flat cost basis: ``usd`` paid for ``tokens``."""
    return {
        "wallet": wallet,
        "condition_id": condition,
        "token_symbol": token_symbol,
        "timestamp": ts(month, day),
        "usd_amount": usd,
        "signed_tokens": tokens,
        "cost_usd": usd,
        "token_settlement": settlement,
        "resolved_ts": (
            None if resolved_month is None else ts(resolved_month, resolved_day)
        ),
    }


def returns_frame(rows: list[tuple[str, str, float | None, float | None]]) -> pl.DataFrame:
    """A ``wallet_month_returns`` shaped frame from (wallet, month, pnl, roi)."""
    return pl.DataFrame(
        {
            "wallet": [row[0] for row in rows],
            "month": [row[1] for row in rows],
            "notional_usd": [100.0 if row[3] is not None else 0.0 for row in rows],
            "pnl_usd": [row[2] for row in rows],
            "roi": [row[3] for row in rows],
            "n_conditions": [1] * len(rows),
        },
        schema={
            "wallet": pl.Utf8,
            "month": pl.Utf8,
            "notional_usd": pl.Float64,
            "pnl_usd": pl.Float64,
            "roi": pl.Float64,
            "n_conditions": pl.Int64,
        },
    )


# ---------------------------------------------------------------------------
# wallet_month_returns
# ---------------------------------------------------------------------------


EVENTS = pl.DataFrame(
    [
        # Settles inside January: 200 YES tokens at 0.60, paid 120, worth 200.
        event("w1", "c-jan", month=1, day=10, usd=120.0, tokens=200.0,
              settlement=1.0, resolved_month=1, resolved_day=20),
        # Filled in January, settles in February: 50 is booked in February only.
        event("w1", "c-late", month=1, day=25, usd=50.0, tokens=100.0,
              settlement=1.0, resolved_month=2, resolved_day=5),
        # Loses everything: -60 in January.
        event("w2", "c-jan", month=1, day=11, usd=60.0, tokens=100.0,
              settlement=0.0, resolved_month=1, resolved_day=15),
        # Still open: notional in February, no PnL.
        event("w2", "c-open", month=2, day=2, usd=40.0, tokens=80.0,
              settlement=None, resolved_month=None),
    ]
)


def test_wallet_month_returns_matches_hand_computation() -> None:
    result = wallet_month_returns(EVENTS)

    rows = {
        (row["wallet"], row["month"]): row
        for row in result.to_dicts()
    }
    assert set(rows) == {
        ("w1", "2024-01"),
        ("w1", "2024-02"),
        ("w2", "2024-01"),
        ("w2", "2024-02"),
    }

    january = rows[("w1", "2024-01")]
    # c-jan is booked in January, so its notional is here; c-late's notional
    # travels with its PnL to February.
    assert january["notional_usd"] == pytest.approx(120.0)
    assert january["pnl_usd"] == pytest.approx(80.0)  # 200 * 1.0 - 120
    assert january["roi"] == pytest.approx(80.0 / 120.0)
    assert january["n_conditions"] == 2

    # The condition resolving on 2024-02-05 is excluded from January ...
    assert rows[("w2", "2024-01")]["pnl_usd"] == pytest.approx(-60.0)
    assert rows[("w2", "2024-01")]["roi"] == pytest.approx(-1.0)

    # ... and booked once, in February, where its notional joins its PnL: 50
    # paid for 100 YES worth 100.  Neither month is left with a lone half.
    february = rows[("w1", "2024-02")]
    assert february["notional_usd"] == pytest.approx(50.0)
    assert february["pnl_usd"] == pytest.approx(50.0)  # 100 * 1.0 - 50
    assert february["roi"] == pytest.approx(1.0)
    assert february["n_conditions"] == 1

    # An unsettled condition contributes notional only: null PnL, never zero.
    open_month = rows[("w2", "2024-02")]
    assert open_month["notional_usd"] == pytest.approx(40.0)
    assert open_month["pnl_usd"] is None
    assert open_month["roi"] is None

    assert result.columns == [
        "wallet",
        "month",
        "notional_usd",
        "pnl_usd",
        "roi",
        "n_conditions",
    ]
    assert result["wallet"].to_list() == ["w1", "w1", "w2", "w2"]
    assert list(zip(result["wallet"], result["month"])) == sorted(
        zip(result["wallet"], result["month"])
    )


def test_wallet_month_returns_min_notional_filter() -> None:
    filtered = wallet_month_returns(EVENTS, min_notional_usd=100.0)

    keys = {(row["wallet"], row["month"]) for row in filtered.to_dicts()}
    # w1 January (120) survives; w2 January (60), w1 February (50) and w2
    # February (40) all fall below the threshold.
    assert keys == {("w1", "2024-01")}


def test_wallet_month_returns_accepts_tz_aware_datetimes_and_rejects_naive() -> None:
    naive = EVENTS.with_columns(
        pl.from_epoch(pl.col("timestamp"), time_unit="s").alias("timestamp"),
        pl.from_epoch(pl.col("resolved_ts"), time_unit="s").alias("resolved_ts"),
    )
    aware = naive.with_columns(
        pl.col("timestamp").dt.replace_time_zone("UTC"),
        pl.col("resolved_ts").dt.replace_time_zone("UTC"),
    )
    # A naive datetime is a bug: it is never silently reinterpreted as UTC.
    with pytest.raises(ValueError, match="timestamp is naive"):
        wallet_month_returns(naive)
    with pytest.raises(ValueError, match="resolved_ts is naive"):
        wallet_month_returns(
            EVENTS.with_columns(
                pl.from_epoch(pl.col("resolved_ts"), time_unit="s").alias("resolved_ts")
            )
        )
    assert wallet_month_returns(aware).equals(wallet_month_returns(EVENTS))


def test_wallet_month_returns_sequential_clamp_rejects_naked_short() -> None:
    # Buying 100 YES then selling 300: the extra 200 tokens never existed, so
    # the position settles at zero rather than paying a fabricated short.
    frame = pl.DataFrame(
        [
            event("w3", "c-short", month=1, day=2, usd=60.0, tokens=100.0,
                  settlement=0.0, resolved_month=1),
            {
                "wallet": "w3",
                "condition_id": "c-short",
                "token_symbol": "YES",
                "timestamp": ts(1, 3),
                "usd_amount": 90.0,
                "signed_tokens": -300.0,
                "cost_usd": -90.0,
                "token_settlement": 0.0,
                "resolved_ts": ts(1, 20),
            },
        ]
    )
    result = wallet_month_returns(frame)
    # Clamped: the 100 tokens actually held were sold for 30 (a third of the
    # 90 proceeds) and settled worthless, so the loss is 60 - 30 = 30. No
    # proceeds are credited for tokens the wallet never owned.
    assert result["pnl_usd"].to_list() == pytest.approx([-30.0])
    assert result["notional_usd"].to_list() == pytest.approx([150.0])


def test_wallet_month_returns_empty_input_keeps_schema() -> None:
    empty = EVENTS.clear()
    result = wallet_month_returns(empty)
    assert result.height == 0
    assert result.columns == [
        "wallet",
        "month",
        "notional_usd",
        "pnl_usd",
        "roi",
        "n_conditions",
    ]


def test_wallet_month_returns_requires_event_columns() -> None:
    with pytest.raises(ValueError, match="missing required columns"):
        wallet_month_returns(EVENTS.drop("signed_tokens"))


def test_unresolved_settlement_guard_books_no_wallet_month_pnl() -> None:
    """A finished match without a published outcome realises nothing.

    ``resolved_ts`` may already lie in the past while ``token_settlement`` is
    still null.  The condition's notional stays with its fill month, its PnL is
    never booked (nor imputed to zero), and the month it resolved in is not
    created.
    """
    frame = pl.DataFrame(
        [
            # Settled inside January: 200 YES at 0.60, paid 120, worth 200.
            event("w1", "c-done", month=1, day=10, usd=120.0, tokens=200.0,
                  settlement=1.0, resolved_month=1, resolved_day=20),
            # Filled in January, "finished" in February, outcome still null.
            event("w1", "c-finished", month=1, day=12, usd=70.0, tokens=100.0,
                  settlement=None, resolved_month=2, resolved_day=25),
            # A wallet whose only condition is finished but unsettled.
            event("w2", "c-finished", month=1, day=12, usd=70.0, tokens=100.0,
                  settlement=None, resolved_month=2, resolved_day=25),
        ]
    )

    result = wallet_month_returns(frame)
    rows = {(row["wallet"], row["month"]): row for row in result.to_dicts()}
    # Neither wallet has a February row: a finished-but-unsettled condition is
    # never booked, so the month its resolved_ts falls in is not created.
    assert set(rows) == {("w1", "2024-01"), ("w2", "2024-01")}
    assert result.filter(pl.col("month") == "2024-02").height == 0

    january = rows[("w1", "2024-01")]
    assert january["notional_usd"] == pytest.approx(190.0)
    # Only the settled condition realises its 80 USD; the unresolved leg books
    # no PnL at all rather than a fabricated zero.
    assert january["pnl_usd"] == pytest.approx(80.0)
    assert january["roi"] == pytest.approx(80.0 / 190.0)
    assert january["n_conditions"] == 2

    # A wallet holding only the still-open condition keeps its notional and a
    # null PnL: no row invents a zero for it.
    open_only = rows[("w2", "2024-01")]
    assert open_only["notional_usd"] == pytest.approx(70.0)
    assert open_only["pnl_usd"] is None
    assert open_only["roi"] is None


def test_unresolved_settlement_guard_alone_leaves_the_month_unrealised() -> None:
    frame = pl.DataFrame(
        [
            event("solo", "c-open", month=1, day=10, usd=40.0, tokens=80.0,
                  settlement=None, resolved_month=1, resolved_day=20),
        ]
    )
    result = wallet_month_returns(frame)
    assert result.height == 1
    row = result.to_dicts()[0]
    assert (row["wallet"], row["month"]) == ("solo", "2024-01")
    assert row["notional_usd"] == pytest.approx(40.0)
    assert row["pnl_usd"] is None
    assert row["roi"] is None


# ---------------------------------------------------------------------------
# wallet_correlation
# ---------------------------------------------------------------------------


def correlation_fixture() -> pl.DataFrame:
    rows: list[tuple[str, str, float | None, float | None]] = []
    series = {
        "a": [0.10, 0.20, 0.30, 0.40],
        "b": [0.20, 0.40, 0.60, 0.80],  # exactly 2 * a -> +1
        "c": [0.40, 0.30, 0.20, 0.10],  # 0.5 - a -> -1
        "d": [0.05],  # one month only -> insufficient overlap
    }
    for wallet, values in series.items():
        for month, value in zip(MONTHS, values):
            rows.append((wallet, month, value, value))
    return returns_frame(rows)


def test_wallet_correlation_known_values_and_null_overlap() -> None:
    result = wallet_correlation(correlation_fixture())
    pairs = {(row["wallet_a"], row["wallet_b"]): row for row in result.to_dicts()}

    # One row per unordered pair, a < b.
    assert set(pairs) == {
        ("a", "b"),
        ("a", "c"),
        ("a", "d"),
        ("b", "c"),
        ("b", "d"),
        ("c", "d"),
    }
    assert pairs[("a", "b")]["corr"] == pytest.approx(1.0, abs=1e-12)
    assert pairs[("a", "b")]["n_overlap_months"] == 4
    assert pairs[("a", "c")]["corr"] == pytest.approx(-1.0, abs=1e-12)
    assert pairs[("b", "c")]["corr"] == pytest.approx(-1.0, abs=1e-12)

    # One shared month is below the default of three: null, but counted.
    assert pairs[("a", "d")]["corr"] is None
    assert pairs[("a", "d")]["n_overlap_months"] == 1


def test_wallet_correlation_min_overlap_is_configurable() -> None:
    result = wallet_correlation(correlation_fixture(), min_overlap_months=1)
    pairs = {(row["wallet_a"], row["wallet_b"]): row for row in result.to_dicts()}
    # With a single pair of points one wallet is constant at 0.05 and the other
    # is not, so the correlation is still undefined (zero variance).
    assert pairs[("a", "d")]["corr"] is None
    assert pairs[("a", "d")]["n_overlap_months"] == 1


def test_wallet_correlation_null_roi_months_are_skipped() -> None:
    frame = returns_frame(
        [
            ("a", MONTHS[0], 1.0, 0.10),
            ("a", MONTHS[1], 1.0, 0.20),
            ("a", MONTHS[2], 1.0, 0.30),
            ("a", MONTHS[3], 1.0, 0.40),
            ("b", MONTHS[0], 1.0, 0.10),
            ("b", MONTHS[1], 1.0, 0.20),
            ("b", MONTHS[2], None, None),  # null ROI months do not count
            ("b", MONTHS[3], 1.0, 0.40),
        ]
    )
    result = wallet_correlation(frame)
    row = result.to_dicts()[0]
    assert row["n_overlap_months"] == 3
    assert row["corr"] == pytest.approx(1.0, abs=1e-12)


def test_wallet_correlation_duplicate_rows_reject() -> None:
    frame = pl.concat([correlation_fixture(), correlation_fixture().head(1)])
    with pytest.raises(ValueError, match="one row per"):
        wallet_correlation(frame)


# ---------------------------------------------------------------------------
# concentration_hhi
# ---------------------------------------------------------------------------


def hhi_fixture() -> pl.DataFrame:
    return returns_frame(
        [
            ("w1", MONTHS[0], 60.0, 0.6),
            ("w2", MONTHS[0], 30.0, 0.3),
            ("w3", MONTHS[1], 10.0, 0.1),
            ("w4", MONTHS[1], None, None),  # unsettled: not a contribution
        ]
    )


def test_concentration_hhi_hand_computed_by_wallet() -> None:
    result = concentration_hhi(hhi_fixture(), by="wallet")
    # Shares 0.6, 0.3, 0.1 -> 0.36 + 0.09 + 0.01.
    assert result["hhi"] == pytest.approx(0.46)
    assert result["top_share"] == pytest.approx(0.6)
    assert result["n_groups"] == 3


def test_concentration_hhi_hand_computed_by_month() -> None:
    result = concentration_hhi(hhi_fixture(), by="month")
    # January 90, February 10 -> shares 0.9 and 0.1.
    assert result["hhi"] == pytest.approx(0.82)
    assert result["top_share"] == pytest.approx(0.9)
    assert result["n_groups"] == 2


def test_concentration_hhi_uses_pnl_magnitude() -> None:
    frame = returns_frame(
        [("winner", MONTHS[0], 80.0, 0.8), ("loser", MONTHS[0], -20.0, -0.2)]
    )
    result = concentration_hhi(frame)
    # Signed shares (1.0, -0.0) would read as perfect concentration; magnitude
    # shares (0.8, 0.2) describe the two-sided contribution honestly.
    assert result["hhi"] == pytest.approx(0.68)
    assert result["top_share"] == pytest.approx(0.8)


def test_concentration_hhi_never_invents_zero() -> None:
    with pytest.raises(ValueError):
        concentration_hhi(returns_frame([]))
    with pytest.raises(ValueError, match="concentration is undefined"):
        concentration_hhi(returns_frame([("w1", MONTHS[0], None, None)]))
    with pytest.raises(ValueError, match="magnitude is zero"):
        concentration_hhi(
            returns_frame(
                [("w1", MONTHS[0], 0.0, 0.0), ("w2", MONTHS[0], 0.0, 0.0)]
            )
        )
    with pytest.raises(ValueError, match="by must be one of"):
        concentration_hhi(hhi_fixture(), by="wallet-and-month")


# ---------------------------------------------------------------------------
# allocation_weights
# ---------------------------------------------------------------------------


def alloc_fixture() -> pl.DataFrame:
    """Four wallets with controlled cumulative PnL and ROI volatility."""
    rows = [
        ("high-pnl", MONTHS[0], 400.0, 0.10),
        ("high-pnl", MONTHS[1], 0.0, 0.30),
        ("mid-pnl", MONTHS[0], 200.0, 0.20),
        ("mid-pnl", MONTHS[1], 0.0, 0.20),  # zero volatility
        ("low-pnl", MONTHS[0], 100.0, 0.00),
        ("low-pnl", MONTHS[1], 0.0, 0.20),
        ("bottom-pnl", MONTHS[0], 50.0, -0.20),
        ("bottom-pnl", MONTHS[1], 0.0, 0.40),
    ]
    return returns_frame(rows)


def as_weights(frame: pl.DataFrame) -> dict[str, float]:
    return dict(zip(frame["wallet"].to_list(), frame["weight"].to_list()))


def test_allocation_weights_equal_ignores_volatility() -> None:
    weights = as_weights(allocation_weights(alloc_fixture(), scheme="equal"))
    assert weights == pytest.approx(
        {name: 0.25 for name in ("high-pnl", "mid-pnl", "low-pnl", "bottom-pnl")}
    )


def test_allocation_weights_equal_honours_top_n() -> None:
    frame = allocation_weights(alloc_fixture(), scheme="equal", top_n=2)
    # Ranked by cumulative PnL: high-pnl (400) then mid-pnl (200).
    assert frame["wallet"].to_list() == ["high-pnl", "mid-pnl"]
    assert frame["weight"].to_list() == pytest.approx([0.5, 0.5])


def test_allocation_weights_inverse_vol_hand_computed() -> None:
    weights = as_weights(allocation_weights(alloc_fixture(), scheme="inverse_vol"))
    # sigma(roi): high-pnl (0.10, 0.30) and low-pnl (0.00, 0.20) share
    # sqrt(0.02); bottom-pnl (-0.20, 0.40) has sqrt(0.18); mid-pnl is constant
    # and takes the median score of the defined wallets.
    sigma_low = math.sqrt(0.02)
    sigma_high = math.sqrt(0.18)
    scores = {
        "high-pnl": 1.0 / sigma_low,
        "low-pnl": 1.0 / sigma_low,
        "bottom-pnl": 1.0 / sigma_high,
        "mid-pnl": 1.0 / sigma_low,  # median of the three defined scores
    }
    total = sum(scores.values())
    for wallet, score in scores.items():
        assert weights[wallet] == pytest.approx(score / total, abs=1e-12)
    assert weights["mid-pnl"] == pytest.approx(0.3, abs=1e-12)
    assert weights["bottom-pnl"] == pytest.approx(0.1, abs=1e-12)


def test_allocation_weights_capped_rank_respects_cap_and_sums_to_one() -> None:
    rows: list[tuple[str, str, float | None, float | None]] = []
    for index in range(1, 11):
        rows.append((f"w{index:02d}", MONTHS[0], float(100 - index), 0.1))
    frame = allocation_weights(
        returns_frame(rows), scheme="capped_rank", max_weight=0.15
    )

    weights = as_weights(frame)
    assert len(weights) == 10
    assert math.fsum(weights.values()) == pytest.approx(1.0, abs=1e-9)
    assert max(weights.values()) <= 0.15 + 1e-12
    # The best-ranked wallet is the one the cap binds on.
    assert weights["w01"] == pytest.approx(0.15, abs=1e-12)
    # Without the cap 1/sqrt(1) would take 1/22.47 of the mass; the clipped
    # excess is redistributed, so the ordering still follows the rank.
    ordered = frame["weight"].to_list()
    assert ordered == sorted(ordered, reverse=True)
    assert frame["wallet"].to_list()[0] == "w01"


def test_allocation_weights_capped_rank_without_binding_cap() -> None:
    rows = [
        (f"w{index}", MONTHS[0], float(10 - index), 0.1) for index in range(1, 4)
    ]
    frame = allocation_weights(
        returns_frame(rows), scheme="capped_rank", max_weight=0.5
    )
    raw = [1.0 / math.sqrt(rank) for rank in range(1, 4)]
    total = sum(raw)
    assert frame["weight"].to_list() == pytest.approx([value / total for value in raw])


def test_allocation_weights_capped_rank_top_n_and_infeasible_cap() -> None:
    rows = [
        (f"w{index}", MONTHS[0], float(100 - index), 0.1) for index in range(1, 11)
    ]
    frame = allocation_weights(
        returns_frame(rows), scheme="capped_rank", top_n=8, max_weight=0.15
    )
    assert frame.height == 8
    assert frame["weight"].sum() == pytest.approx(1.0, abs=1e-9)
    assert frame["weight"].max() <= 0.15 + 1e-12

    with pytest.raises(ValueError, match="infeasible"):
        allocation_weights(
            returns_frame(rows), scheme="capped_rank", top_n=3, max_weight=0.15
        )


def test_allocation_weights_reject_bad_scheme_or_empty_universe() -> None:
    with pytest.raises(ValueError, match="scheme must be one of"):
        allocation_weights(alloc_fixture(), scheme="kelly")
    with pytest.raises(ValueError, match="no universe"):
        allocation_weights(returns_frame([]), scheme="equal")
    with pytest.raises(ValueError, match="max_weight"):
        allocation_weights(alloc_fixture(), scheme="capped_rank", max_weight=0.0)


# ---------------------------------------------------------------------------
# portfolio_month_returns
# ---------------------------------------------------------------------------


def portfolio_fixture() -> tuple[pl.DataFrame, pl.DataFrame]:
    returns = returns_frame(
        [
            ("a", MONTHS[0], 10.0, 0.10),
            ("a", MONTHS[1], 20.0, 0.20),
            ("a", MONTHS[2], -10.0, -0.10),
            ("a", MONTHS[3], None, None),
            ("b", MONTHS[0], 5.0, 0.05),
            # b has no February observation at all.
            ("b", MONTHS[2], 15.0, 0.15),
            ("b", MONTHS[3], None, None),
            ("c", MONTHS[0], None, None),
            ("c", MONTHS[1], 30.0, 0.30),
            ("c", MONTHS[2], None, None),
            ("c", MONTHS[3], None, None),
            ("ignored", MONTHS[0], 999.0, 0.99),  # outside the portfolio
        ]
    )
    weights = pl.DataFrame(
        {"wallet": ["a", "b", "c"], "weight": [0.5, 0.3, 0.2]},
        schema={"wallet": pl.Utf8, "weight": pl.Float64},
    )
    return returns, weights


def test_portfolio_month_returns_hand_computed() -> None:
    returns, weights = portfolio_fixture()
    result = portfolio_month_returns(returns, weights)
    rows = {row["month"]: row for row in result.to_dicts()}

    january = rows["2024-01"]
    # 0.5 * 0.10 + 0.3 * 0.05; c contributes nothing but keeps its weight.
    assert january["portfolio_roi"] == pytest.approx(0.065)
    assert january["missing_weight"] == pytest.approx(0.2)
    assert january["n_wallets_active"] == 2

    february = rows["2024-02"]
    # 0.5 * 0.20 + 0.2 * 0.30; b is absent, so its 0.3 is parked.
    assert february["portfolio_roi"] == pytest.approx(0.16)
    assert february["missing_weight"] == pytest.approx(0.3)
    assert february["n_wallets_active"] == 2

    march = rows["2024-03"]
    # 0.5 * -0.10 + 0.3 * 0.15.
    assert march["portfolio_roi"] == pytest.approx(-0.005)
    assert march["missing_weight"] == pytest.approx(0.2)
    assert march["n_wallets_active"] == 2

    april = rows["2024-04"]
    # Nothing settled anywhere: a null portfolio return, not a flat one.
    assert april["portfolio_roi"] is None
    assert april["missing_weight"] == pytest.approx(1.0)
    assert april["n_wallets_active"] == 0

    assert result["month"].to_list() == list(MONTHS)


def test_portfolio_month_returns_empty_returns_keeps_schema() -> None:
    _, weights = portfolio_fixture()
    result = portfolio_month_returns(returns_frame([]), weights)
    assert result.height == 0
    assert result.columns == [
        "month",
        "portfolio_roi",
        "missing_weight",
        "n_wallets_active",
    ]


def test_portfolio_month_returns_validates_weights() -> None:
    returns, _ = portfolio_fixture()
    bad_sum = pl.DataFrame(
        {"wallet": ["a", "b"], "weight": [0.5, 0.4]},
        schema={"wallet": pl.Utf8, "weight": pl.Float64},
    )
    negative = pl.DataFrame(
        {"wallet": ["a", "b"], "weight": [1.2, -0.2]},
        schema={"wallet": pl.Utf8, "weight": pl.Float64},
    )
    duplicate = pl.DataFrame(
        {"wallet": ["a", "a"], "weight": [0.5, 0.5]},
        schema={"wallet": pl.Utf8, "weight": pl.Float64},
    )
    with pytest.raises(ValueError, match="not 1"):
        portfolio_month_returns(returns, bad_sum)
    with pytest.raises(ValueError, match="non-negative"):
        portfolio_month_returns(returns, negative)
    with pytest.raises(ValueError, match="duplicated"):
        portfolio_month_returns(returns, duplicate)
    with pytest.raises(ValueError, match="needs at least one wallet"):
        portfolio_month_returns(
            returns,
            pl.DataFrame(schema={"wallet": pl.Utf8, "weight": pl.Float64}),
        )
