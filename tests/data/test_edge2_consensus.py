"""edge2 consensus tests (round 2; extend, do not delete the import smoke test).

Synthetic frames only: no network, no sibling repo, no var/. Consensus odds (2.0, 4.0, 4.0) devig
to exactly (0.5, 0.25, 0.25) under the multiplicative method, so expected values are closed-form.
"""

from __future__ import annotations

import datetime as dt

import polars as pl
import pytest

from backend.data.challenge.edge2 import consensus
from backend.data.challenge.edge2.common import empty_estimates
from backend.data.challenge.edge2.contracts import (
    ENTRY_SCHEMA,
    ESTIMATE_SCHEMA,
    OUTSIDE_SCHEMA,
    SNAPSHOT_SCHEMA,
    TOKEN_SCHEMA,
    Inputs,
)


def test_consensus_imports():
    assert consensus.__doc__


def _fee(p: float) -> float:
    return 0.05 * p * (1.0 - p)


def _entry(mk: str, *, token: str = "YES", leg: str = "home", price: float = 0.40,
           outcome: float = 1.0, minute: float = -30.0, phase: str = "pre_match") -> dict:
    return {
        "match_key": mk, "condition_id": f"c-{mk}", "token": token, "leg": leg, "league": "epl",
        "ts": None, "month": "2025-03", "phase": phase, "minute": minute, "price": price,
        "outcome": outcome, "fee": _fee(price), "kickoff_price": None,
        "ref_price_2": None, "ref_price_5": None, "ref_price_10": None,
        "home_score": None, "away_score": None, "price_band": None, "timing": None,
    }


def _entries(rows: list[dict]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=ENTRY_SCHEMA)


def _quote(mk: str, source: str = "avg_preclose", odds=(2.0, 4.0, 4.0), stale: bool = False) -> dict:
    return {"match_key": mk, "source": source, "odds_home": odds[0], "odds_draw": odds[1],
            "odds_away": odds[2], "stale": stale, "kickoff_date": dt.date(2025, 3, 16)}


def _outside(rows: list[dict]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=OUTSIDE_SCHEMA)


def _run(entries: list[dict], outside: list[dict], cfg: dict | None = None) -> pl.DataFrame:
    inputs = Inputs(
        entries=_entries(entries),
        tokens=pl.DataFrame(schema=TOKEN_SCHEMA),
        snapshots=pl.DataFrame(schema=SNAPSHOT_SCHEMA),
        outside=_outside(outside) if outside else None,
    )
    cfg = {"test_month": "2025-03", **(cfg or {})}
    method = consensus.METHODS[0]
    state = method.fit(inputs, cfg)
    return method.estimate(state, inputs, cfg)


def _row(out: pl.DataFrame, estimand: str) -> dict:
    sub = out.filter(pl.col("estimand") == estimand)
    assert sub.height == 1, f"{estimand}: {sub.height} rows"
    return sub.row(0, named=True)


def test_method_spec_and_fit_contract():
    assert len(consensus.METHODS) == 1
    spec = consensus.METHODS[0]
    assert (spec.name, spec.phase, spec.needs) == ("consensus_select", "pre_match", ("outside",))
    assert spec.fit(Inputs(entries=_entries([]), tokens=pl.DataFrame(schema=TOKEN_SCHEMA),
                           snapshots=pl.DataFrame(schema=SNAPSHOT_SCHEMA)), {}) is None


def test_selection_threshold_per_alpha_and_realised_mean():
    # m1: pred = 0.5 - 0.40 - fee(0.40) = 0.088 -> selected at 0.02 and 0.05.
    # m2: pred = 0.5 - 0.46 - fee(0.46) = 0.0276 -> selected at 0.02 only.
    out = _run([_entry("m1", price=0.40, outcome=1.0), _entry("m2", price=0.46, outcome=0.0)],
               [_quote("m1"), _quote("m2")])
    a02 = _row(out, "consensus_a02_realised")
    assert a02["n_entries"] == 2 and a02["n_matches"] == 2
    expected_mean = ((1.0 - 0.40 - _fee(0.40)) + (0.0 - 0.46 - _fee(0.46))) / 2
    assert a02["edge"] == pytest.approx(expected_mean)
    a05 = _row(out, "consensus_a05_realised")
    assert a05["n_entries"] == 1
    assert a05["edge"] == pytest.approx(1.0 - 0.40 - _fee(0.40))
    assert a02["price_band"] == "0.35-0.50" and a02["timing"] == "pre:15-60"


def test_entry_just_below_threshold_is_not_selected():
    # price 0.47: pred = 0.5 - 0.47 - fee = 0.0175 < 0.02, so no row at either alpha.
    out = _run([_entry("m1", price=0.47)], [_quote("m1")])
    assert out.height == 0


def test_window_constant_is_two_hours_and_stated_in_the_note():
    assert consensus.CONSENSUS_WINDOW_MIN == 120
    out = _run([_entry("m1", price=0.40, minute=-30.0)], [_quote("m1")])
    assert "window_min>=-120" in _row(out, "consensus_a02_realised")["note"]


def test_two_hour_window_includes_minus_119_and_excludes_minus_121():
    # Snapshot is collected on the afternoon of the fixture's collection day, so an entry more than
    # 2 h before kickoff may predate it: minus 121 min is out, minus 119 min is in.
    out = _run([_entry("m1", price=0.40, minute=-119.0), _entry("m2", price=0.40, minute=-121.0)],
               [_quote("m1"), _quote("m2")])
    row = _row(out, "consensus_a02_realised")
    assert row["n_entries"] == 1 and row["n_matches"] == 1
    assert row["timing"] == "pre:60-360"
    assert row["edge"] == pytest.approx(1.0 - 0.40 - _fee(0.40))  # the minus-119 entry, outcome 1


def test_minus_120_is_inside_the_window_and_only_that_entry_counts():
    out = _run([_entry("m1", price=0.40, minute=-120.0)], [_quote("m1")])
    assert _row(out, "consensus_a02_realised")["n_entries"] == 1
    assert _row(out, "consensus_a02_realised")["timing"] == "pre:60-360"


def test_entries_earlier_than_the_window_are_not_selected_at_any_alpha():
    out = _run([_entry("m1", price=0.40, minute=-500.0)], [_quote("m1")])
    assert out.height == 0


def test_no_token_inverts_the_consensus():
    # NO on the away leg: q_away = 0.25, so q_NO = 0.75. pred = 0.75 - 0.50 - fee(0.50) = 0.2375.
    out = _run([_entry("m1", token="NO", leg="away", price=0.50, outcome=1.0)], [_quote("m1")])
    pred = _row(out, "consensus_a05_predicted")
    assert pred["edge"] == pytest.approx(0.75 - 0.50 - _fee(0.50))
    assert _row(out, "consensus_a05_realised")["edge"] == pytest.approx(1.0 - 0.50 - _fee(0.50))


def test_yes_token_on_the_same_leg_is_not_selected_at_that_price():
    # YES on the away leg at 0.50: q = 0.25, pred = 0.25 - 0.50 - fee < 0. Not selected.
    out = _run([_entry("m1", token="YES", leg="away", price=0.50)], [_quote("m1")])
    assert out.height == 0


def test_predicted_rows_have_no_p_value_and_realised_rows_do():
    out = _run([_entry("m1", price=0.40, outcome=1.0), _entry("m2", price=0.46, outcome=0.0)],
               [_quote("m1"), _quote("m2")])
    realised = _row(out, "consensus_a02_realised")
    predicted = _row(out, "consensus_a02_predicted")
    assert realised["p_value"] is not None and 0.0 <= realised["p_value"] <= 1.0
    assert predicted["p_value"] is None
    assert predicted["edge"] == pytest.approx(
        ((0.5 - 0.40 - _fee(0.40)) + (0.5 - 0.46 - _fee(0.46))) / 2)
    assert realised["clv"] is None and predicted["clv"] is None


def test_no_avg_preclose_quote_means_no_fallback_and_no_rows():
    out = _run([_entry("m1", price=0.40)],
               [_quote("m1", source="pinnacle_preclose"), _quote("m1", source="pinnacle")])
    assert out.height == 0
    assert _run([_entry("m1", price=0.40)], []).height == 0
    assert _run([_entry("m1", price=0.40)], [_quote("m1", stale=True)]).height == 0


def test_in_play_entries_are_never_selected():
    out = _run([_entry("m1", price=0.40, minute=30.0, phase="in_play")], [_quote("m1")])
    assert out.height == 0


def test_null_outcome_entries_are_dropped_not_counted_as_zero():
    rows = [_entry("m1", price=0.40, outcome=1.0), _entry("m2", price=0.40)]
    rows[1]["outcome"] = None
    out = _run(rows, [_quote("m1"), _quote("m2")])
    assert _row(out, "consensus_a02_realised")["n_entries"] == 1


def test_estimates_use_the_frozen_schema_and_method_name():
    out = _run([_entry("m1", price=0.40, outcome=1.0), _entry("m2", price=0.40, outcome=0.0)],
               [_quote("m1"), _quote("m2")])
    assert out.schema == ESTIMATE_SCHEMA
    assert set(out["method"].to_list()) == {"consensus_select"}
    assert set(out["estimand"].to_list()) == {
        "consensus_a02_realised", "consensus_a02_predicted",
        "consensus_a05_realised", "consensus_a05_predicted"}
    assert out.schema == empty_estimates().schema


def test_invalid_alphas_are_rejected():
    with pytest.raises(ValueError):
        _run([_entry("m1")], [_quote("m1")], {"alphas": (-0.1,)})
