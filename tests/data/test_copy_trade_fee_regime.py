"""Tests for the copy-trade fee and rebate regime math."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.data.copy_trade.fee_regime import (
    HISTORICAL_MAKER_REBATE_AFTER,
    HISTORICAL_MAKER_REBATE_BEFORE,
    MAKER_REBATE_TIERS,
    REGIMES,
    FeeRegime,
    historical_regime,
    historical_sports_rate,
    league_category,
    maker_rebate_share,
    maker_rebate_usd,
    regime_by_id,
    taker_fee_bps,
    taker_fee_usd,
)

UTC = timezone.utc


def _utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


# --- taker fee -------------------------------------------------------------


@pytest.mark.parametrize(
    ("price", "expected_usd", "expected_bps"),
    [(0.50, 1.25, 250.0), (0.30, 1.05, 350.0), (0.10, 0.45, 450.0)],
)
def test_taker_fee_five_percent(
    price: float, expected_usd: float, expected_bps: float
) -> None:
    assert taker_fee_usd(100.0, price, 0.05) == pytest.approx(expected_usd)
    assert taker_fee_bps(price, 0.05) == pytest.approx(expected_bps)


def test_taker_fee_three_percent() -> None:
    assert taker_fee_usd(100.0, 0.50, 0.03) == pytest.approx(0.75)
    assert taker_fee_bps(0.50, 0.03) == pytest.approx(150.0)


def test_taker_fee_gross_is_zero() -> None:
    assert REGIMES["gross"].rate == 0.0
    assert taker_fee_usd(100.0, 0.50, REGIMES["gross"].rate) == 0.0
    assert taker_fee_bps(0.50, REGIMES["gross"].rate) == 0.0


def test_taker_fee_uses_absolute_shares() -> None:
    assert taker_fee_usd(-100.0, 0.50, 0.05) == pytest.approx(1.25)


@pytest.mark.parametrize(
    "call",
    [
        lambda: taker_fee_usd(None, 0.5, 0.05),
        lambda: taker_fee_usd(100.0, None, 0.05),
        lambda: taker_fee_usd(100.0, 0.5, None),
        lambda: taker_fee_bps(None, 0.05),
        lambda: taker_fee_bps(0.5, None),
        lambda: maker_rebate_usd(None, 0.5, 0.05, 0.15),
        lambda: maker_rebate_usd(100.0, None, 0.05, 0.15),
        lambda: maker_rebate_usd(100.0, 0.5, None, 0.15),
        lambda: maker_rebate_usd(100.0, 0.5, 0.05, None),
        lambda: maker_rebate_share(None),
        lambda: historical_sports_rate(None, "epl"),
    ],
)
def test_none_inputs_return_none(call) -> None:
    assert call() is None


@pytest.mark.parametrize("price", [-0.01, 1.01, 2.0, -1.0])
def test_invalid_price_raises(price: float) -> None:
    with pytest.raises(ValueError):
        taker_fee_usd(100.0, price, 0.05)
    with pytest.raises(ValueError):
        taker_fee_bps(price, 0.05)
    with pytest.raises(ValueError):
        maker_rebate_usd(100.0, price, 0.05, 0.15)


def test_negative_rate_raises() -> None:
    with pytest.raises(ValueError):
        taker_fee_usd(100.0, 0.5, -0.01)
    with pytest.raises(ValueError):
        taker_fee_bps(0.5, -0.01)


@pytest.mark.parametrize("share", [-0.1, 1.5])
def test_invalid_rebate_share_raises(share: float) -> None:
    with pytest.raises(ValueError):
        maker_rebate_usd(100.0, 0.5, 0.05, share)


def test_naive_datetime_raises() -> None:
    naive = datetime(2026, 3, 30)
    with pytest.raises(ValueError):
        historical_sports_rate(naive, "epl")
    with pytest.raises(ValueError):
        maker_rebate_share(naive)
    with pytest.raises(ValueError):
        historical_regime(naive, "epl")


# --- historical schedule ---------------------------------------------------


@pytest.mark.parametrize(
    ("ts", "league", "expected"),
    [
        (_utc(2026, 2, 17, 23, 59, 59), "EPL", 0.0),
        (_utc(2026, 2, 18, 0, 0, 0), "Serie A", 0.03),
        (_utc(2026, 2, 18, 0, 0, 0), "EPL", 0.0),
        (_utc(2026, 3, 29, 12, 0, 0), "EPL", 0.0),
        (_utc(2026, 3, 30, 0, 0, 0), "EPL", 0.03),
        (_utc(2026, 7, 9, 23, 59, 59), "EPL", 0.03),
        (_utc(2026, 7, 10, 0, 0, 0), "EPL", 0.05),
        (_utc(2027, 1, 1, 0, 0, 0), "EPL", 0.05),
    ],
)
def test_historical_sports_rate_boundaries(
    ts: datetime, league: str, expected: float
) -> None:
    assert historical_sports_rate(ts, league) == pytest.approx(expected)


def test_historical_serie_a_matches_case_insensitively() -> None:
    assert historical_sports_rate(_utc(2026, 3, 1), "SERIE A") == pytest.approx(0.03)
    assert historical_sports_rate(_utc(2026, 3, 1), "serie a") == pytest.approx(0.03)


@pytest.mark.parametrize(
    ("league", "expected"),
    [
        ("ita1", "serie_a"),
        ("ITA1", "serie_a"),
        ("seriea", "serie_a"),
        ("Serie A", "serie_a"),
        ("serie_a", "serie_a"),
        ("ncaab", "ncaab"),
        ("NCAAB", "ncaab"),
        ("epl", None),
        ("fl1", None),
        (None, None),
        ("", None),
    ],
)
def test_league_category_resolves_artifact_codes(
    league: str | None, expected: str | None
) -> None:
    assert league_category(league) == expected


@pytest.mark.parametrize("league", ["ita1", "seriea", "ncaab"])
def test_league_codes_use_the_february_eighteenth_exception(league: str) -> None:
    assert historical_sports_rate(_utc(2026, 2, 18), league) == pytest.approx(0.03)
    assert historical_sports_rate(
        datetime(2026, 2, 17, 23, 59, 59, tzinfo=UTC), league
    ) == pytest.approx(0.0)


@pytest.mark.parametrize("league", ["epl", "lal", "bun", "fl1"])
def test_real_tape_codes_are_not_an_exception(league: str) -> None:
    assert historical_sports_rate(_utc(2026, 3, 1), league) == pytest.approx(0.0)
    assert historical_sports_rate(_utc(2026, 3, 30), league) == pytest.approx(0.03)


def test_serie_a_moves_to_five_percent_on_july_tenth() -> None:
    assert historical_sports_rate(_utc(2026, 7, 10), "Serie A") == pytest.approx(0.05)


def test_unknown_league_follows_all_sports_schedule() -> None:
    assert historical_sports_rate(_utc(2026, 3, 30), None) == pytest.approx(0.03)
    assert historical_sports_rate(_utc(2026, 3, 30), "") == pytest.approx(0.03)


def test_epoch_seconds_accepted() -> None:
    epoch = int(_utc(2026, 3, 30).timestamp())
    assert historical_sports_rate(epoch, "EPL") == pytest.approx(0.03)
    assert maker_rebate_share(epoch) == pytest.approx(HISTORICAL_MAKER_REBATE_BEFORE)


def test_historical_regime_shape() -> None:
    regime = historical_regime(_utc(2026, 3, 30), "EPL")
    assert isinstance(regime, FeeRegime)
    assert regime.id == "historical"
    assert regime.kind == "historical"
    assert regime.rate == pytest.approx(0.03)
    assert "changelog" in regime.source
    assert regime.description


# --- maker rebate ----------------------------------------------------------


def test_maker_rebate_usd_product() -> None:
    assert maker_rebate_usd(100.0, 0.50, 0.05, 0.15) == pytest.approx(0.1875)
    assert maker_rebate_usd(100.0, 0.50, 0.05, 0.25) == pytest.approx(0.3125)


@pytest.mark.parametrize("share", MAKER_REBATE_TIERS)
def test_each_current_tier_returns_product(share: float) -> None:
    fee = taker_fee_usd(100.0, 0.50, 0.05)
    assert fee is not None
    assert maker_rebate_usd(100.0, 0.50, 0.05, share) == pytest.approx(fee * share)


def test_maker_rebate_share_boundary() -> None:
    assert maker_rebate_share(_utc(2026, 7, 9, 23, 59, 59)) == pytest.approx(
        HISTORICAL_MAKER_REBATE_BEFORE
    )
    assert maker_rebate_share(_utc(2026, 7, 10)) == pytest.approx(
        HISTORICAL_MAKER_REBATE_AFTER
    )
    assert HISTORICAL_MAKER_REBATE_BEFORE == 0.25
    assert HISTORICAL_MAKER_REBATE_AFTER == 0.15


def test_maker_rebate_share_is_tz_normalised() -> None:
    plus_two = datetime(2026, 7, 10, 2, 0, tzinfo=timezone(timedelta(hours=2)))
    assert maker_rebate_share(plus_two) == pytest.approx(HISTORICAL_MAKER_REBATE_AFTER)


# --- registry --------------------------------------------------------------


def test_regimes_ids_are_exact() -> None:
    assert set(REGIMES) == {
        "gross",
        "cost_5pct",
        "cost_3pct",
        "historical",
        "maker_rebate",
    }
    for key, regime in REGIMES.items():
        assert regime.id == key
        assert isinstance(regime, FeeRegime)
        assert regime.description
        assert regime.source


def test_regime_by_id_returns_each_regime() -> None:
    for regime_id in REGIMES:
        assert regime_by_id(regime_id) is REGIMES[regime_id]


def test_regime_by_id_unknown_raises() -> None:
    with pytest.raises(KeyError):
        regime_by_id("nope")
