"""The 18 core factors are causal, shrunk and honest about missing data.

Every event table here is synthetic and explicit: nothing reads the sibling
repository, the network or ``var/``.  The wallet-level fixture in
``tests/data/conftest.py`` supplies a realistic fill tape; the smaller tables
below are hand-built so the expected factor value can be written down.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import polars as pl
import pytest

from backend.data.factors import (
    CORE_18_FACTORS,
    DEFAULT_SHRINKAGE_LAMBDA,
    extract_wallet_events,
)
from backend.data.factors.compute import compute_trader_factors_as_of
from backend.data.factors.regression import (
    fit_factor_regression,
    score_traders_and_consensus,
)
LAMBDA = DEFAULT_SHRINKAGE_LAMBDA
KICKOFF = 5_000
RESOLVED = KICKOFF + 7_200
AS_OF = 20_000


def _trade(
    wallet: str,
    condition_id: str,
    *,
    league: str = "epl",
    leg: str = "home",
    timestamp: int = 1_000,
    price_yes: float = 0.5,
    token: str = "YES",
    side: str = "BUY",
    usd: float = 100.0,
    settlement: float | None = None,
    resolved_ts: int | None = RESOLVED,
    kickoff: int | None = KICKOFF,
    clv: float | None = None,
    markout_1h: float | None = None,
    markout_6h: float | None = None,
) -> dict:
    return {
        "wallet": wallet,
        "condition_id": condition_id,
        "match_key": f"match-{condition_id}",
        "league": league,
        "leg": leg,
        "token_symbol": token,
        "role": "taker",
        "side": side,
        "timestamp": timestamp,
        "price_yes": price_yes,
        "usd_amount": usd,
        "actual_kickoff_utc": kickoff,
        "token_settlement": settlement,
        "resolved_ts": resolved_ts,
        "clv": clv,
        "markout_1h": markout_1h,
        "markout_6h": markout_6h,
    }


def _fixture_events(dataset) -> list[dict]:
    """Explode the wallet fixture's fills into the shared event contract.

    Both the maker and the taker side of every fill become wallet events with
    the same token price and settlement, exactly as the tape module will emit.
    """
    matches = {match["condition_id"]: match for match in dataset.matches}
    rows: list[dict] = []
    for fill in dataset.fills:
        match = matches[fill["condition_id"]]
        token = fill["nonusdc_side"]
        settlement = float(match["home_won"])
        if token == "NO":
            settlement = 1.0 - settlement
        sides = (
            (fill["taker"], fill["taker_direction"], "taker"),
            (fill["maker"], fill["maker_direction"], "maker"),
        )
        for wallet, side, role in sides:
            rows.append(
                {
                    "wallet": wallet,
                    "condition_id": fill["condition_id"],
                    "match_key": fill["match_key"],
                    "league": match["league"],
                    "leg": fill["leg"],
                    "token_symbol": token,
                    "role": role,
                    "side": side,
                    "timestamp": fill["timestamp"],
                    "price_yes": fill["price_yes"],
                    "usd_amount": fill["usd_amount"],
                    "actual_kickoff_utc": int(match["kickoff"].timestamp()),
                    "token_settlement": settlement,
                    "resolved_ts": int(
                        (match["kickoff"] + timedelta(hours=2)).timestamp()
                    ),
                }
            )
    return rows


def _row(frame: pl.DataFrame, wallet: str) -> dict:
    return frame.filter(pl.col("wallet") == wallet).row(0, named=True)


# ---------------------------------------------------------------------------
# Contract shape
# ---------------------------------------------------------------------------


def test_output_has_all_18_factors_standardised_columns_and_completeness(
    wallet_factor_fixture,
):
    events = pl.DataFrame(_fixture_events(wallet_factor_fixture))
    result = compute_trader_factors_as_of("2025-03-20T00:00:00Z", events)

    expected = {
        "wallet",
        "as_of_ts",
        "resolved_markets_count",
        "total_fills_count",
        "total_notional_usd",
        "net_pnl_usd",
        "best_league",
        "best_leg",
        "best_price_bucket",
        "factor_completeness",
        *CORE_18_FACTORS,
        *(f"{factor}_z" for factor in CORE_18_FACTORS),
    }
    assert expected.issubset(set(result.columns))

    assert set(result["wallet"].to_list()) == set(wallet_factor_fixture.wallets)
    assert result.height == len(wallet_factor_fixture.wallets)
    assert result["as_of_ts"].to_list() == [result["as_of_ts"][0]] * result.height
    for factor in CORE_18_FACTORS:
        assert result[factor].dtype == pl.Float64
        assert result[f"{factor}_z"].dtype == pl.Float64
    assert result["factor_completeness"].is_between(0.0, 1.0).all()


def test_factors_are_actually_populated_for_the_fixture(wallet_factor_fixture):
    events = pl.DataFrame(_fixture_events(wallet_factor_fixture))
    result = compute_trader_factors_as_of("2025-03-20T00:00:00Z", events)

    # The fixture resolves every market, so realised factors exist for wallets
    # that traded them, and the pre-match/in-play mix produces CLV and markouts.
    assert result["resolved_markets_count"].min() >= 1
    assert result["net_roi"].null_count() == 0
    assert result["net_clv"].null_count() == 0
    # The synthetic fills are sparse, so a 1h markout is often unobservable;
    # the 6h window does reach the next fill for most wallets.
    assert result["markout_6h"].null_count() < result.height
    assert (result["factor_completeness"] > 0.5).all()


def test_wallets_argument_returns_requested_wallets_even_without_events():
    events = pl.DataFrame([_trade("known", "cond-a", settlement=1.0)])
    result = compute_trader_factors_as_of(AS_OF, events, wallets=["known", "absent"])

    assert set(result["wallet"].to_list()) == {"known", "absent"}
    absent = _row(result, "absent")
    assert absent["total_fills_count"] == 0
    assert absent["resolved_markets_count"] == 0
    assert absent["net_roi"] is None
    assert absent["net_clv"] is None
    assert absent["factor_completeness"] == 0.0


def test_empty_events_keep_the_column_schema():
    result = compute_trader_factors_as_of(AS_OF, pl.DataFrame())
    assert result.height == 0
    for factor in CORE_18_FACTORS:
        assert factor in result.columns
        assert f"{factor}_z" in result.columns
    assert "factor_completeness" in result.columns


def test_as_of_accepts_iso_string_unix_seconds_and_aware_datetime():
    events = pl.DataFrame([_trade("w", "cond-a", settlement=1.0)])
    base = compute_trader_factors_as_of(AS_OF, events)
    assert compute_trader_factors_as_of(float(AS_OF), events).equals(base)
    moment = datetime.fromtimestamp(AS_OF, tz=timezone.utc)
    assert compute_trader_factors_as_of(moment, events).equals(base)
    assert compute_trader_factors_as_of(
        "1970-01-01T05:33:20Z", events
    ).equals(base)


# ---------------------------------------------------------------------------
# Strict temporal causality
# ---------------------------------------------------------------------------


def test_events_after_as_of_never_change_earlier_factor_values():
    base = [
        _trade(
            "w",
            "cond-a",
            timestamp=1_000,
            settlement=1.0,
            clv=0.08,
            markout_1h=0.04,
            markout_6h=0.02,
        ),
        _trade("other", "cond-a", timestamp=1_100, settlement=0.0, token="NO"),
    ]
    future = [
        _trade(
            "w",
            "cond-a",
            timestamp=4_000,
            settlement=1.0,
            clv=0.90,
            markout_1h=0.90,
            markout_6h=0.90,
        ),
        _trade("w", "cond-b", timestamp=6_000, settlement=0.0, clv=0.90),
    ]
    as_of = 2_000  # after kick-off, before the 1h markout window and resolution

    early = compute_trader_factors_as_of(as_of, pl.DataFrame(base))
    early_with_future = compute_trader_factors_as_of(
        as_of, pl.DataFrame(base + future)
    )

    for factor in CORE_18_FACTORS:
        assert early[factor].to_list() == early_with_future[factor].to_list(), factor
    assert early["total_fills_count"].to_list() == early_with_future[
        "total_fills_count"
    ].to_list()
    assert early["resolved_markets_count"].to_list() == [0, 0]


def test_forward_markout_needs_its_full_observation_window():
    event = _trade(
        "w",
        "cond-a",
        timestamp=1_000,
        settlement=1.0,
        markout_1h=0.12,
        markout_6h=-0.25,
    )
    events = pl.DataFrame([event])

    # Exactly at the 1h boundary the 1h markout counts, the 6h does not.
    one_hour = compute_trader_factors_as_of(1_000 + 3_600, events)
    row = _row(one_hour, "w")
    assert row["markout_1h"] == pytest.approx(0.12)
    assert row["markout_6h"] is None

    before_one_hour = compute_trader_factors_as_of(1_000 + 3_599, events)
    assert _row(before_one_hour, "w")["markout_1h"] is None

    six_hours = compute_trader_factors_as_of(1_000 + 21_600, events)
    assert _row(six_hours, "w")["markout_6h"] == pytest.approx(-0.25)


def test_settlement_factors_ignore_markets_resolved_after_as_of():
    events = pl.DataFrame(
        [
            _trade(
                "w",
                "cond-a",
                timestamp=1_000,
                settlement=1.0,
                resolved_ts=9_000,
            )
        ]
    )
    before = _row(compute_trader_factors_as_of(8_999, events), "w")
    assert before["resolved_markets_count"] == 0
    assert before["net_roi"] is None
    assert before["net_pnl_usd"] is None
    assert before["risk_adjusted_return"] is None
    assert before["max_drawdown"] is None
    assert before["league_alpha"] is None

    after = _row(compute_trader_factors_as_of(9_000, events), "w")
    assert after["resolved_markets_count"] == 1
    assert after["net_roi"] is not None
    assert after["net_pnl_usd"] == pytest.approx(100.0)


def test_clv_is_null_until_the_kickoff_closing_price_exists():
    events = pl.DataFrame(
        [
            _trade(
                "w",
                "cond-a",
                timestamp=1_000,
                kickoff=5_000,
                settlement=1.0,
                clv=0.10,
            )
        ]
    )
    # The trade itself is in the past, but its closing price is not yet known.
    assert _row(compute_trader_factors_as_of(2_000, events), "w")["net_clv"] is None
    assert _row(compute_trader_factors_as_of(5_000, events), "w")[
        "net_clv"
    ] == pytest.approx(0.10)


def test_settlement_dependent_timing_factor_skips_unresolved_markets():
    events = pl.DataFrame(
        [
            _trade(
                "w",
                "cond-open",
                timestamp=1_000,
                kickoff=5_000,
                settlement=1.0,
                resolved_ts=50_000,
                clv=0.20,
            )
        ]
    )
    open_row = _row(compute_trader_factors_as_of(20_000, events), "w")
    assert open_row["net_clv"] == pytest.approx(0.20)
    assert open_row["pre_vs_inplay_edge"] is None

    resolved_row = _row(compute_trader_factors_as_of(60_000, events), "w")
    assert resolved_row["pre_vs_inplay_edge"] == pytest.approx(0.20)


def test_unresolved_settlement_guard_keeps_a_finished_match_unrealised():
    """``resolved_ts`` is when the match ended, never that the outcome published.

    A condition can carry a resolution timestamp while its settlement is still
    null.  Past ``as_of`` such a fill must stay unrealised: no PnL, no ROI and
    no calibration observation.
    """
    finished_only = pl.DataFrame(
        [
            _trade(
                "w",
                "cond-finished",
                timestamp=1_000,
                settlement=None,
                resolved_ts=9_000,
            )
        ]
    )
    row = _row(compute_trader_factors_as_of(AS_OF, finished_only), "w")
    assert row["total_fills_count"] == 1
    assert row["resolved_markets_count"] == 0
    assert row["net_pnl_usd"] is None
    assert row["net_roi"] is None
    assert row["calibration_brier_skill"] is None

    settled = pl.DataFrame(
        [
            _trade(
                "w",
                "cond-known",
                timestamp=1_200,
                settlement=1.0,
                resolved_ts=9_000,
            )
        ]
    )
    baseline = _row(compute_trader_factors_as_of(AS_OF, settled), "w")
    assert baseline["calibration_brier_skill"] is not None

    combined = pl.DataFrame(
        [
            _trade(
                "w",
                "cond-finished",
                timestamp=1_000,
                settlement=None,
                resolved_ts=9_000,
            ),
            _trade(
                "w",
                "cond-known",
                timestamp=1_200,
                settlement=1.0,
                resolved_ts=9_000,
            ),
        ]
    )
    mixed = _row(compute_trader_factors_as_of(AS_OF, combined), "w")
    assert mixed["total_fills_count"] == 2
    # The finished-but-unsettled condition is not a resolved market ...
    assert mixed["resolved_markets_count"] == 1
    assert mixed["net_pnl_usd"] == pytest.approx(100.0)
    # ... and it contributes no calibration observation of its own.
    assert mixed["calibration_brier_skill"] == pytest.approx(
        baseline["calibration_brier_skill"]
    )


# ---------------------------------------------------------------------------
# Empirical-Bayes shrinkage, numerically
# ---------------------------------------------------------------------------


def _specialisation_events() -> pl.DataFrame:
    """One wallet with three resolved markets, one per league/leg/price bucket.

    Wallet ``w`` earns ROI 4.0 (epl/home/longshot), -1.0 (lal/draw/mid) and
    0.25 (bun/away/favourite).  Wallet ``other`` trades the mirror of each, so
    every population mean is written down in the test.
    """
    rows = [
        _trade("w", "cond-epl", league="epl", leg="home", price_yes=0.20,
               settlement=1.0, timestamp=1_000),
        _trade("w", "cond-lal", league="lal", leg="draw", price_yes=0.50,
               settlement=0.0, timestamp=1_500),
        _trade("w", "cond-bun", league="bun", leg="away", price_yes=0.80,
               settlement=1.0, timestamp=2_000),
        _trade("other", "cond-epl-2", league="epl", leg="home", price_yes=0.20,
               settlement=0.0, timestamp=1_100),
        _trade("other", "cond-lal-2", league="lal", leg="draw", price_yes=0.50,
               settlement=1.0, timestamp=1_600),
        _trade("other", "cond-bun-2", league="bun", leg="away", price_yes=0.80,
               settlement=0.0, timestamp=2_100),
    ]
    return pl.DataFrame(rows)


def test_league_leg_and_price_bucket_alpha_follow_the_shrinkage_formula():
    result = compute_trader_factors_as_of(AS_OF, _specialisation_events())
    row = _row(result, "w")

    overall = (4.0 - 1.0 + 0.25) / 3.0
    population_roi = (4.0 - 1.0 + 0.25 - 1.0 + 1.0 - 1.0) / 6.0
    assert row["net_roi"] == pytest.approx(
        (3 / (3 + LAMBDA)) * overall + (LAMBDA / (3 + LAMBDA)) * population_roi
    )

    def excess(segment_roi: float, population_roi: float) -> float:
        shrunk = (1.0 / (1.0 + LAMBDA)) * segment_roi + (
            LAMBDA / (1.0 + LAMBDA)
        ) * overall
        return shrunk - population_roi

    # Population means: epl (4.0, -1.0) -> 1.5; lal (-1.0, 1.0) -> 0.0;
    # bun (0.25, -1.0) -> -0.375.  Buckets and legs mirror the leagues here.
    assert excess(4.0, 1.5) == pytest.approx(
        (1 / 31) * 4.0 + (30 / 31) * overall - 1.5
    )
    assert excess(0.25, -0.375) == pytest.approx(
        (1 / 31) * 0.25 + (30 / 31) * overall + 0.375
    )
    assert excess(0.25, -0.375) > excess(-1.0, 0.0) > excess(4.0, 1.5)

    assert row["league_alpha"] == pytest.approx(excess(0.25, -0.375))
    assert row["best_league"] == "bun"
    assert row["leg_alpha"] == pytest.approx(excess(0.25, -0.375))
    assert row["best_leg"] == "away"
    assert row["price_bucket_alpha"] == pytest.approx(excess(0.25, -0.375))
    assert row["best_price_bucket"] == "favourite"


def test_shrinkage_pulls_a_thin_segment_towards_the_wallet_mean():
    """A single lucky market is shrunk by ``n/(n+lambda)``, not trusted raw."""
    events = pl.DataFrame(
        [
            _trade("w", "cond-a", league="epl", settlement=1.0,
                   price_yes=0.25, timestamp=1_000),
            _trade("w", "cond-b", league="epl", leg="draw", settlement=0.0,
                   price_yes=0.50, timestamp=1_500),
            _trade("w", "cond-c", league="epl", leg="away", settlement=1.0,
                   price_yes=0.80, timestamp=2_000),
        ]
    )
    row = _row(compute_trader_factors_as_of(AS_OF, events), "w")
    # One market per segment: shrunk = raw/31 + (30/31)*wallet_mean.
    assert row["league_alpha"] is not None
    assert abs(row["league_alpha"]) < 4.0


# ---------------------------------------------------------------------------
# Missing data stays missing
# ---------------------------------------------------------------------------


def test_missing_data_yields_null_not_a_fabricated_number():
    events = pl.DataFrame(
        [
            _trade(
                "solo",
                "cond-a",
                timestamp=1_000,
                settlement=None,
                resolved_ts=None,
                kickoff=None,
                price_yes=0.42,
            )
        ]
    )
    result = compute_trader_factors_as_of(AS_OF, events)
    row = _row(result, "solo")

    for factor in (
        "net_roi",
        "risk_adjusted_return",
        "calibration_brier_skill",
        "max_drawdown",
        "liquidity_adjusted_return",
        "league_alpha",
        "leg_alpha",
        "price_bucket_alpha",
        "markout_1h",
        "markout_6h",
        "net_clv",
        "lead_lag_consensus",
        "unique_contribution",
    ):
        assert row[factor] is None, factor
        assert row[f"{factor}_z"] == 0.0, factor

    assert row["resolved_markets_count"] == 0
    assert row["net_pnl_usd"] is None
    assert row["total_fills_count"] == 1
    assert row["total_notional_usd"] == pytest.approx(100.0)
    assert row["factor_completeness"] < 0.5


def test_drawdown_is_zero_for_a_single_profitable_market_and_positive_when_losing():
    winner = pl.DataFrame([_trade("a", "cond-a", settlement=1.0, price_yes=0.5)])
    assert _row(compute_trader_factors_as_of(AS_OF, winner), "a")[
        "max_drawdown"
    ] == pytest.approx(0.0)

    losers = pl.DataFrame(
        [
            _trade("b", "cond-b", settlement=0.0, price_yes=0.5,
                   resolved_ts=RESOLVED, timestamp=1_000),
            _trade("b", "cond-c", settlement=0.0, price_yes=0.5,
                   resolved_ts=RESOLVED + 100, timestamp=1_100),
        ]
    )
    drawdown = _row(compute_trader_factors_as_of(AS_OF, losers), "b")["max_drawdown"]
    assert drawdown is not None
    assert drawdown > 0.0


def test_settlement_uses_the_traded_token_so_buying_no_is_not_buying_yes():
    # Home did not win: the NO token settles at 1.0 and was bought at 0.4.
    events = pl.DataFrame(
        [
            _trade(
                "no-buyer",
                "cond-a",
                token="NO",
                price_yes=0.60,
                settlement=1.0,
                timestamp=1_000,
            )
        ]
    )
    row = _row(compute_trader_factors_as_of(AS_OF, events), "no-buyer")
    # NO execution price is 1 - 0.60 = 0.40 -> ROI = 1/0.4 - 1 = 1.5.
    assert row["net_roi"] == pytest.approx(1.5)
    assert row["net_pnl_usd"] == pytest.approx(150.0)


def test_side_moves_the_signed_direction_and_the_realised_pnl():
    buys = pl.DataFrame([_trade("a", "cond-a", settlement=0.0, price_yes=0.5)])
    sells = pl.DataFrame(
        [_trade("a", "cond-a", settlement=0.0, price_yes=0.5, side="SELL")]
    )
    assert _row(compute_trader_factors_as_of(AS_OF, buys), "a")[
        "net_pnl_usd"
    ] == pytest.approx(-100.0)
    # Selling a token the wallet never held must not fabricate a naked-short
    # win: the position clamps at zero, so no proceeds are credited (AGENTS.md
    # section 5).  A settlement of 0 would otherwise pay 100 USD of paper PnL.
    naked_short = _row(compute_trader_factors_as_of(AS_OF, sells), "a")
    assert naked_short["net_pnl_usd"] == pytest.approx(0.0)
    assert naked_short["net_roi"] == pytest.approx(0.0)


def test_a_buy_then_a_full_sell_realises_only_the_price_difference():
    # Buy 200 tokens for 100 USD at 0.50, sell all 200 for 120 USD at 0.60.
    events = pl.DataFrame(
        [
            _trade("a", "cond-a", settlement=0.0, price_yes=0.5, timestamp=1_000),
            _trade(
                "a",
                "cond-a",
                settlement=0.0,
                price_yes=0.6,
                side="SELL",
                usd=120.0,
                timestamp=1_100,
            ),
        ]
    )
    row = _row(compute_trader_factors_as_of(AS_OF, events), "a")
    assert row["net_pnl_usd"] == pytest.approx(20.0)
    assert row["net_roi"] == pytest.approx(20.0 / 220.0)


# ---------------------------------------------------------------------------
# Cross-module seams fixed after Wave 1
# ---------------------------------------------------------------------------


def test_tape_events_feed_compute_without_a_resolution_timestamp_seam(
    wallet_factor_fixture,
):
    """``tape`` emits both resolution columns; ``compute`` accepts either."""
    events = extract_wallet_events()

    assert "resolved_ts_utc" in events.columns
    assert "resolved_ts" in events.columns
    assert events["resolved_ts"].null_count() == 0
    mismatched = events.filter(
        pl.col("resolved_ts") != pl.col("resolved_ts_utc").dt.epoch("s")
    )
    assert mismatched.height == 0

    result = compute_trader_factors_as_of("2025-03-20T00:00:00Z", events)
    assert result.height == len(wallet_factor_fixture.wallets)
    assert result["resolved_markets_count"].min() > 0
    for factor in CORE_18_FACTORS:
        assert result[factor].null_count() < result.height, factor


def _drawdown_z_panel(drawdown_z: float, wallet: str, ts: str) -> dict:
    row: dict[str, object] = {
        "wallet": wallet,
        "condition_id": f"cond-{wallet}",
        "resolved_ts": ts,
        "token_settlement": 1.0,
        "league": "epl",
        "leg": "home",
        # The regression prefers ``_z`` columns; ``compute`` stores them raw,
        # so orientation must happen inside the regression, once.
        "future_clv": -1.5 * drawdown_z,
    }
    row.update({f"{fid}_z": 0.0 for fid in CORE_18_FACTORS})
    row["max_drawdown_z"] = drawdown_z
    return row


def test_max_drawdown_z_is_oriented_inside_the_regression_once():
    """Higher *raw* drawdown must lower predicted skill for a positive beta."""
    training = [
        _drawdown_z_panel(
            -2.0 + 4.0 * index / 39.0,
            f"0xtrain{index:02d}",
            f"2025-{(index % 12) + 1:02d}-{(index % 28) + 1:02d}T12:00:00Z",
        )
        for index in range(40)
    ]
    fit = fit_factor_regression(
        training,
        target="clv",
        l2_alpha=0.01,
        covariance="none",
        n_folds=0,
    )
    beta = next(
        item["beta"] for item in fit["factors"] if item["factor_id"] == "max_drawdown"
    )
    assert beta > 1.0

    panel = [
        _drawdown_z_panel(-2.0, "0xcalm", "2025-06-01T12:00:00Z"),
        _drawdown_z_panel(2.0, "0xreckless", "2025-06-01T12:00:00Z"),
    ]
    scored = score_traders_and_consensus(panel, fit, fills=[])
    scores = {item["wallet"]: item for item in scored["trader_scores"]}

    assert scores["0xcalm"]["predicted_alpha"] > 0.0
    assert scores["0xreckless"]["predicted_alpha"] < 0.0
    assert (
        scores["0xreckless"]["predicted_alpha"]
        < scores["0xcalm"]["predicted_alpha"]
    )
