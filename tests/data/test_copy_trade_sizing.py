"""Unit tests for point-in-time copy-trade sizing.

Plain arithmetic on synthetic inputs: no ``var/``, no sibling repository, no
network. Each test pins one rule from the frozen registration or the handoff
note (§4.2): the three modes, the six caps, the ``invalid_risk`` cases and the
"never open a zero or negative position" floor.
"""

from __future__ import annotations

import math

import pytest

from backend.data.copy_trade import sizing
from backend.data.copy_trade.sltp_contracts import (
    SizingDecision,
    SizingSpec,
    load_registration,
)

BANKROLL = 100_000.0
SIGNAL = 100_000.0
ENTRY = 0.5
STOP = 0.4


def decide(
    *,
    entry: float = ENTRY,
    stop: float | None = STOP,
    signal: float = SIGNAL,
    bankroll: float = BANKROLL,
    open_cost: float = 0.0,
    token_used: float = 0.0,
    market_used: float = 0.0,
    cash: float = BANKROLL,
    spec: SizingSpec | None = None,
) -> SizingDecision:
    return sizing.size_position(
        entry_price=entry,
        stop_price=stop,
        signal_notional_usd=signal,
        bankroll_usd=bankroll,
        open_cost_usd=open_cost,
        token_used_usd=token_used,
        market_used_usd=market_used,
        cash_usd=cash,
        spec=spec or SizingSpec(mode="fixed_stake"),
    )


# --- modes ---------------------------------------------------------------


def test_fixed_stake_arithmetic() -> None:
    decision = decide()
    assert decision.size_usd == pytest.approx(1_000.0)
    assert decision.shares == pytest.approx(2_000.0)
    assert decision.reason == "ok"
    assert decision.risk_usd is None


def test_fixed_fraction_is_fraction_of_bankroll() -> None:
    spec = SizingSpec(mode="fixed_fraction", fraction=0.01)
    decision = decide(bankroll=50_000.0, spec=spec)
    # 1% of 50k = 500, below every cap.
    assert decision.size_usd == pytest.approx(500.0)
    assert decision.shares == pytest.approx(1_000.0)
    assert decision.reason == "ok"
    assert decision.risk_usd is None


def test_risk_to_stop_arithmetic() -> None:
    spec = SizingSpec(mode="risk_to_stop", risk_fraction=0.005)
    decision = decide(entry=0.5, stop=0.4, spec=spec)
    # budget 500 / 0.1 = 5,000 shares, notional 2,500, below every cap.
    assert decision.size_usd == pytest.approx(2_500.0)
    assert decision.shares == pytest.approx(5_000.0)
    assert decision.risk_usd == pytest.approx(500.0)
    assert decision.risk_usd == pytest.approx(
        decision.shares * (0.5 - 0.4)
    )
    assert decision.reason == "ok"


def test_risk_usd_recomputed_on_capped_shares() -> None:
    spec = SizingSpec(mode="risk_to_stop", risk_fraction=0.005)
    decision = decide(entry=0.5, stop=0.4, cash=1_000.0, spec=spec)
    assert decision.reason == "capped"
    assert decision.size_usd == pytest.approx(1_000.0)
    assert decision.risk_usd == pytest.approx(1_000.0 / 0.5 * 0.1)


# --- invalid risk --------------------------------------------------------


@pytest.mark.parametrize(
    "entry,stop",
    [
        (ENTRY, None),
        (ENTRY, ENTRY),
        (ENTRY, 0.6),
        (0.0, -0.1),
        (-0.2, -0.3),
        (math.nan, 0.4),
        (math.inf, 0.4),
        (ENTRY, math.nan),
        (ENTRY, math.inf),
    ],
)
def test_invalid_risk_returns_zero(entry: float, stop: float | None) -> None:
    spec = SizingSpec(mode="risk_to_stop")
    decision = decide(entry=entry, stop=stop, spec=spec)
    if math.isfinite(entry) and entry <= 0:
        # A bad entry price is invalid in every mode.
        assert decision == SizingDecision(0.0, 0.0, "invalid_risk", None)
    else:
        assert decision.reason == "invalid_risk"
        assert decision.size_usd == 0.0
        assert decision.shares == 0.0
        assert decision.risk_usd is None


@pytest.mark.parametrize("bad_entry", [0.0, -0.1, math.nan, math.inf])
def test_bad_entry_is_invalid_for_every_mode(bad_entry: float) -> None:
    for mode in ("fixed_stake", "fixed_fraction", "risk_to_stop"):
        decision = decide(entry=bad_entry, spec=SizingSpec(mode=mode))
        assert decision == SizingDecision(0.0, 0.0, "invalid_risk", None)


# --- caps ----------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs,bound",
    [
        # Max position: 5% of a 10k bankroll = 500 against a 1k stake.
        ({"bankroll": 10_000.0, "cash": 100_000.0}, 500.0),
        # Signal notional: 5% of a 5k wallet fill = 250.
        ({"signal": 5_000.0}, 250.0),
        # Per token: 5,000 - 4,900 remaining.
        ({"token_used": 4_900.0}, 100.0),
        # Per market: 10,000 - 9,800 remaining.
        ({"market_used": 9_800.0}, 200.0),
        # Total open cost: 50,000 - 49,900 remaining.
        ({"open_cost": 49_900.0}, 100.0),
        # Cash: 50 available.
        ({"cash": 50.0}, 50.0),
    ],
)
def test_each_cap_binds_independently(
    kwargs: dict[str, float], bound: float
) -> None:
    decision = decide(**kwargs)
    assert decision.size_usd == pytest.approx(bound)
    assert decision.shares == pytest.approx(bound / ENTRY)
    assert decision.reason == "capped"


def test_position_fraction_cap_uses_default_five_percent() -> None:
    decision = decide(bankroll=200_000.0, spec=SizingSpec(mode="fixed_stake"))
    # 5% of 200k = 10,000 > 1,000 stake, so the stake is not capped here.
    assert decision.size_usd == pytest.approx(1_000.0)
    assert decision.reason == "ok"


def test_zero_or_negative_room_never_opens_a_position() -> None:
    for kwargs in (
        {"token_used": sizing.TOKEN_CAP_USD},
        {"token_used": sizing.TOKEN_CAP_USD + 1_000.0},
        {"market_used": sizing.MARKET_CAP_USD + 1_000.0},
        {"open_cost": sizing.TOTAL_OPEN_COST_CAP_USD},
        {"cash": 0.0},
        {"cash": -500.0},
    ):
        decision = decide(**kwargs)
        assert decision.size_usd == 0.0
        assert decision.shares == 0.0
        assert decision.reason == "capped"
        assert decision.size_usd >= 0.0


def test_tiny_positive_size_is_floored_to_zero() -> None:
    decision = decide(cash=0.01)
    assert decision == SizingDecision(0.0, 0.0, "capped", None)


def test_negative_bankroll_never_opens_a_position() -> None:
    decision = decide(
        bankroll=-1_000.0, spec=SizingSpec(mode="fixed_fraction")
    )
    assert decision.size_usd == 0.0
    assert decision.shares == 0.0
    assert decision.reason == "capped"


# --- mode validation -----------------------------------------------------


@pytest.mark.parametrize("mode", ["vol_scaled", "", "FIXED_STAKE", "bogus"])
def test_unknown_mode_raises(mode: str) -> None:
    with pytest.raises(ValueError):
        decide(spec=SizingSpec(mode=mode))


def test_vol_scaled_is_not_a_frozen_v1_mode() -> None:
    with pytest.raises(ValueError):
        decide(spec=SizingSpec(mode="vol_scaled"))


# --- registration parity -------------------------------------------------


def test_absolute_caps_match_registration() -> None:
    caps = load_registration()["sizing"]["caps"]
    assert sizing.TOKEN_CAP_USD == caps["token_usd"] == 5_000.0
    assert sizing.MARKET_CAP_USD == caps["market_usd"] == 10_000.0
    assert (
        sizing.TOTAL_OPEN_COST_CAP_USD
        == caps["total_open_cost_usd"]
        == 50_000.0
    )


def test_default_spec_matches_registration() -> None:
    spec = SizingSpec(mode="risk_to_stop")
    sizing_json = load_registration()["sizing"]
    assert spec.fixed_stake_usd == sizing_json["fixed_stake_usd"]
    assert spec.fraction == sizing_json["fraction"]
    assert spec.risk_fraction == sizing_json["risk_fraction"]
    assert (
        spec.max_position_fraction
        == sizing_json["caps"]["max_position_fraction"]
    )
    assert (
        spec.signal_notional_fraction
        == sizing_json["caps"]["signal_notional_fraction"]
    )


def test_signal_notional_cap_can_be_removed_for_a_registered_study() -> None:
    spec = SizingSpec(
        mode="fixed_fraction", fraction=0.02, signal_notional_fraction=None
    )
    decision = sizing.size_position(
        entry_price=ENTRY,
        stop_price=None,
        signal_notional_usd=1.0,
        bankroll_usd=BANKROLL,
        open_cost_usd=0.0,
        token_used_usd=0.0,
        market_used_usd=0.0,
        cash_usd=BANKROLL,
        spec=spec,
    )
    assert decision.size_usd == pytest.approx(2_000.0)


def test_fraction_override_sets_the_size_before_the_remaining_caps() -> None:
    spec = SizingSpec(
        mode="fixed_fraction", fraction=0.02, signal_notional_fraction=None
    )
    decision = sizing.size_position(
        entry_price=ENTRY,
        stop_price=None,
        signal_notional_usd=1.0,
        bankroll_usd=BANKROLL,
        open_cost_usd=0.0,
        token_used_usd=0.0,
        market_used_usd=0.0,
        cash_usd=BANKROLL,
        spec=spec,
        fraction_override=0.03,
    )
    assert decision.size_usd == pytest.approx(3_000.0)
    capped = sizing.size_position(
        entry_price=ENTRY,
        stop_price=None,
        signal_notional_usd=1.0,
        bankroll_usd=BANKROLL,
        open_cost_usd=0.0,
        token_used_usd=0.0,
        market_used_usd=0.0,
        cash_usd=BANKROLL,
        spec=spec,
        fraction_override=0.10,
    )
    assert capped.size_usd == pytest.approx(5_000.0)
    assert capped.reason == "capped"
