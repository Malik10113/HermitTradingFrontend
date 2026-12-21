"""balance_pct sizing, min_stake_usd and max_stake_pct caps, and hash stability.

Research simulation only: these tests check stake arithmetic and bookkeeping,
not whether any strategy is profitable.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.engine.rule_strategy import (
    compute_sizing,
    position_sizing,
    stake_below_minimum,
    stake_for,
)
from backend.rules.schema import RunConfig, SizingConfig, run_hash, strategy_hash

from .conftest import PRIMARY_ID, make_bar, make_quote
from .test_rule_strategy import BAR, TS0, fill_event, make_config, make_strategy

# Captured from the base commit (7a72a24) with dv "dv1" and cv "cv1". A legacy
# config that does not set the new sizing fields must keep these exact hashes.
LEGACY_RUN_HASH = "sha256:761c13af9d34a238471d74208037ec85862b49d921b4ea92b67489eaa3486b45"
LEGACY_STRATEGY_HASH = "sha256:6668159281dc4af6c8034396eb2ab99aab45ceca3b8e3f226e2aacff13f52af0"


def legacy_payload() -> dict:
    return {
        "strategy": {
            "instrument_id": "X.POLYMARKET",
            "bar_type": "X.POLYMARKET-1-MINUTE-LAST-EXTERNAL",
            "indicators": [],
            "long_entry": {"gt": ["close", 0]},
            "direction": "long",
            "settlement": "rule_exit",
        },
        "risk": {
            "sizing": {"mode": "risk_pct", "value": 2.0, "bankroll_usd": 1000.0},
            "max_trades": 25,
        },
        "evaluation": {"date_range": {"start": "2024-10-01", "end": "2026-10-01"}},
    }


# ---------------------------------------------------------------------------
# Stake arithmetic


def test_balance_pct_defaults_to_the_bankroll_before_any_trade():
    sizing = SizingConfig(mode="balance_pct", value=10.0, bankroll_usd=1000.0)
    assert stake_for(sizing, 0.5) == pytest.approx(100.0)


def test_balance_pct_follows_the_supplied_equity():
    sizing = SizingConfig(mode="balance_pct", value=10.0, bankroll_usd=1000.0)
    assert stake_for(sizing, 0.5, equity_usd=1020.0) == pytest.approx(102.0)
    assert stake_for(sizing, 0.5, equity_usd=800.0) == pytest.approx(80.0)


def test_risk_pct_stays_on_the_fixed_starting_bankroll():
    sizing = SizingConfig(mode="risk_pct", value=2.0, bankroll_usd=1000.0)
    assert stake_for(sizing, 0.5, equity_usd=5000.0) == pytest.approx(20.0)


def test_max_stake_pct_caps_fixed_stake_against_current_equity():
    sizing = SizingConfig(mode="fixed_stake", value=500.0, max_stake_pct=10.0)
    assert stake_for(sizing, 0.5) == pytest.approx(100.0)  # 10% of 1000
    assert stake_for(sizing, 0.5, equity_usd=2000.0) == pytest.approx(200.0)
    assert stake_for(sizing, 0.5, equity_usd=300.0) == pytest.approx(30.0)


def test_max_stake_pct_caps_balance_pct():
    sizing = SizingConfig(mode="balance_pct", value=50.0, max_stake_pct=5.0, bankroll_usd=1000.0)
    assert stake_for(sizing, 0.5) == pytest.approx(50.0)  # min(50% , 5%) of 1000


def test_negative_equity_gives_no_stake(primary):
    sizing = SizingConfig(mode="balance_pct", value=10.0)
    assert stake_for(sizing, 0.5, equity_usd=-50.0) == 0.0
    assert compute_sizing(sizing, 0.5, primary, equity_usd=-50.0) is None


def test_min_stake_is_a_skip_threshold_not_a_floor(primary):
    small = SizingConfig(mode="fixed_stake", value=5.0, min_stake_usd=10.0)
    assert stake_below_minimum(small, stake_for(small, 0.5))
    assert compute_sizing(small, 0.5, primary) is None

    enough = SizingConfig(mode="fixed_stake", value=10.0, min_stake_usd=10.0)
    assert not stake_below_minimum(enough, stake_for(enough, 0.5))
    assert float(compute_sizing(enough, 0.5, primary)) == pytest.approx(20.0)


def test_capped_stake_below_one_increment_is_not_upsized(primary):
    # 0.0001 % of 1000 USD = 0.001 USD = 0.002 contracts at 0.50: below one
    # 0.01 increment, so a capped stake must not be rounded up to 0.01.
    tiny = SizingConfig(mode="balance_pct", value=0.0001, bankroll_usd=1000.0)
    assert stake_for(tiny, 0.5) == pytest.approx(0.001)
    assert compute_sizing(tiny, 0.5, primary) is None

    # Legacy uncapped fixed stakes still floor up to one increment, unchanged.
    legacy = SizingConfig(mode="fixed_stake", value=0.0001)
    assert float(compute_sizing(legacy, 0.99, primary)) == pytest.approx(0.01)


def test_min_stake_executed(primary):
    # 10 USD at 0.30 floors to 33.33 contracts = 9.999 USD executed: below the
    # 10 USD minimum, so the entry is skipped. Flooring never rounds up.
    floored_below = SizingConfig(mode="fixed_stake", value=10.0, min_stake_usd=10.0)
    assert compute_sizing(floored_below, 0.3, primary) is None
    assert position_sizing(floored_below, 0.3, primary)["contracts"] is None

    # 10.01 USD at 0.30 floors to 33.36 contracts = 10.008 USD: still allowed.
    cleared = SizingConfig(mode="fixed_stake", value=10.01, min_stake_usd=10.0)
    quantity = compute_sizing(cleared, 0.3, primary)
    assert float(quantity) == pytest.approx(33.36)
    assert float(quantity) * 0.3 >= 10.0


def test_position_sizing_reports_no_order_below_the_minimum(primary):
    summary = position_sizing(SizingConfig(value=5.0, min_stake_usd=10.0), 0.5, primary)
    assert summary["contracts"] is None
    assert summary["stake_usd"] == pytest.approx(5.0)


# ---------------------------------------------------------------------------
# Validation (pydantic raises ValidationError, a ValueError, which the API maps to 422)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_stake_usd": 0.0},
        {"min_stake_usd": -1.0},
        {"max_stake_pct": 0.0},
        {"max_stake_pct": -5.0},
        {"max_stake_pct": 100.5},
        {"mode": "balance_pct", "value": 150.0},
        {"mode": "kelly"},
    ],
)
def test_bad_sizing_values_are_rejected(kwargs):
    with pytest.raises(ValidationError):
        SizingConfig(**kwargs)


def test_boundary_sizing_values_are_accepted():
    SizingConfig(mode="balance_pct", value=100.0)
    SizingConfig(max_stake_pct=100.0)
    SizingConfig(min_stake_usd=0.01)


# ---------------------------------------------------------------------------
# Hash stability


def test_legacy_config_hashes_are_unchanged():
    config = RunConfig.model_validate(legacy_payload())
    assert run_hash(config, "dv1", "cv1") == LEGACY_RUN_HASH
    assert strategy_hash(config) == LEGACY_STRATEGY_HASH


def test_unset_new_fields_are_absent_from_the_canonical_json():
    sizing = RunConfig.model_validate(legacy_payload()).canonical()["risk"]["sizing"]
    assert "min_stake_usd" not in sizing
    assert "max_stake_pct" not in sizing


def test_setting_a_new_field_changes_the_run_hash_but_not_the_strategy_hash():
    payload = legacy_payload()
    payload["risk"]["sizing"]["min_stake_usd"] = 1.0
    config = RunConfig.model_validate(payload)
    assert run_hash(config, "dv1", "cv1") != LEGACY_RUN_HASH
    assert strategy_hash(config) == LEGACY_STRATEGY_HASH


# ---------------------------------------------------------------------------
# Strategy bookkeeping: compounding, skips


def _round_trip(strategy, ts: int, *, ask: float, exit_bid: float) -> dict:
    """One long entry filled at ``ask`` and one exit filled at ``exit_bid``."""
    strategy.on_bar(make_bar(ts, 0.5))
    strategy.on_quote(make_quote(ts + BAR, bid=ask - 0.002, ask=ask))
    buy = strategy.submitted[-1]
    qty = f"{buy['quantity']:.2f}"
    strategy.on_order_filled(
        fill_event(instrument_id=PRIMARY_ID, is_buy=True, quantity=qty, price=f"{ask:.3f}", ts=ts + BAR)
    )
    strategy.on_bar(make_bar(ts + 2 * BAR, 0.5))
    strategy.on_quote(make_quote(ts + 3 * BAR, bid=exit_bid, ask=exit_bid + 0.002))
    strategy.on_order_filled(
        fill_event(
            instrument_id=PRIMARY_ID, is_buy=False, quantity=qty, price=f"{exit_bid:.3f}", ts=ts + 3 * BAR
        )
    )
    return buy


def test_balance_pct_compounds_after_a_win_and_a_loss(primary, complement):
    config = make_config(
        long_entry={"gt": ["close", 0]},
        long_exit={"gt": ["close", 0]},
        direction="long",
        sizing=SizingConfig(mode="balance_pct", value=10.0, bankroll_usd=1000.0),
    )
    strategy = make_strategy(config, primary, complement)

    first = _round_trip(strategy, TS0, ask=0.50, exit_bid=0.60)  # winning trade
    assert first["quantity"] == pytest.approx(200.0)  # 10% of 1000 / 0.50
    assert strategy.trades[0]["pnl_usd"] == pytest.approx(20.0)

    second = _round_trip(strategy, TS0 + 4 * BAR, ask=0.50, exit_bid=0.40)  # losing trade
    assert second["quantity"] == pytest.approx(204.0)  # 10% of 1020 / 0.50
    assert strategy.trades[1]["pnl_usd"] == pytest.approx(-20.4)

    third = _round_trip(strategy, TS0 + 8 * BAR, ask=0.50, exit_bid=0.50)
    assert third["quantity"] == pytest.approx(199.92)  # 10% of 999.6 / 0.50
    assert strategy.diagnostics()["stake_below_min"] == 0


def test_stake_below_min_is_skipped_and_counted(primary, complement):
    config = make_config(
        long_entry={"gt": ["close", 0]},
        direction="long",
        sizing=SizingConfig(mode="fixed_stake", value=5.0, min_stake_usd=10.0),
    )
    strategy = make_strategy(config, primary, complement)
    strategy.on_bar(make_bar(TS0, 0.5))
    strategy.on_quote(make_quote(TS0 + BAR, bid=0.499, ask=0.501))

    assert strategy.submitted == []
    assert strategy.diagnostics()["stake_below_min"] == 1
    assert strategy.diagnostics()["insufficient_stake"] == 0


def test_executed_notional_below_min_is_skipped_and_counted(primary, complement):
    # The pre-floor stake (10 USD) clears the minimum, but 33.33 contracts at 0.30
    # execute 9.999 USD. The strategy must place no order and count the skip.
    config = make_config(
        long_entry={"gt": ["close", 0]},
        direction="long",
        sizing=SizingConfig(mode="fixed_stake", value=10.0, min_stake_usd=10.0),
    )
    strategy = make_strategy(config, primary, complement)
    strategy.on_bar(make_bar(TS0, 0.3))
    strategy.on_quote(make_quote(TS0 + BAR, bid=0.299, ask=0.301))

    assert strategy.submitted == []
    assert strategy.diagnostics()["stake_below_min"] == 1
    assert strategy.diagnostics()["insufficient_stake"] == 0


def test_hold_to_expiry_balance_pct_first_entry_is_value_pct_of_bankroll(primary, complement):
    # Under hold_to_expiry the position is never closed in-strategy, so there is
    # no compounding: the only entry is value% of bankroll_usd (200 contracts
    # = 100 USD at 0.50), and no second entry follows while it is held.
    config = make_config(
        long_entry={"gt": ["close", 0]},
        direction="long",
        settlement="hold_to_expiry",
        sizing=SizingConfig(mode="balance_pct", value=10.0, bankroll_usd=1000.0),
    )
    strategy = make_strategy(config, primary, complement)
    strategy.on_bar(make_bar(TS0, 0.5))
    strategy.on_quote(make_quote(TS0 + BAR, bid=0.498, ask=0.50))
    buy = strategy.submitted[-1]
    assert buy["quantity"] == pytest.approx(200.0)  # 10% of 1000 / 0.50
    strategy.on_order_filled(
        fill_event(instrument_id=PRIMARY_ID, is_buy=True, quantity="200.00", price="0.500", ts=TS0 + 2 * BAR)
    )
    for step in range(3, 7):
        strategy.on_bar(make_bar(TS0 + step * BAR, 0.6))
        strategy.on_quote(make_quote(TS0 + (step + 1) * BAR, bid=0.598, ask=0.60))
    assert len(strategy.submitted) == 1
    assert strategy.trades == []


def test_max_stake_pct_limits_the_strategy_order_to_current_equity(primary, complement):
    config = make_config(
        long_entry={"gt": ["close", 0]},
        long_exit={"gt": ["close", 0]},
        direction="long",
        sizing=SizingConfig(mode="fixed_stake", value=500.0, max_stake_pct=10.0, bankroll_usd=1000.0),
    )
    strategy = make_strategy(config, primary, complement)
    buy = _round_trip(strategy, TS0, ask=0.50, exit_bid=0.60)
    assert buy["quantity"] == pytest.approx(200.0)  # first entry: 10% of 1000 = 100 USD
    # After a +20 USD win, equity is 1020; the cap moves to 102 USD (204 contracts).
    buy = _round_trip(strategy, TS0 + 4 * BAR, ask=0.50, exit_bid=0.50)
    assert buy["quantity"] == pytest.approx(204.0)
