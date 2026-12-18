"""Unit tests for the challenge policy search (C4), beyond the frozen acceptance file.

Self-contained: synthetic rules and a small grid, n_paths <= 2000, no data reads.
"""

from __future__ import annotations

import math

import polars as pl
import pytest

from backend.data.challenge.optimiser import (
    CANDIDATE_COLUMNS,
    ROBUST_COLUMNS,
    Candidate,
    SearchSpace,
    candidates,
    robust_choice,
    search,
)
from backend.data.challenge.policies import TargetCappedPolicy
from backend.data.challenge.rules import Conventions, FirmRules

N = 300
SEED = 7
GRID = (Conventions(breach="inclusive"), Conventions(breach="strict"))


def _rules(**kw) -> FirmRules:
    base = dict(
        firm="synthetic",
        plan="unit",
        start_balance_usd=10_000.0,
        target_usd=600.0,
        max_drawdown_usd=400.0,
        drawdown_kind="static",
        drawdown_lock_at_start=False,
        fee_rate=0.0,
    )
    base.update(kw)
    return FirmRules(**base)


def _row(policy: str, p: float | None, se: float | None = 0.01, risk: float = 100.0) -> dict:
    return dict(
        policy=policy, kind="fixed", price=0.5, risk_usd=risk, bets_per_day=1,
        half_spread=0.0, edge=0.0, p_pass=p, p_pass_se=se,
    )


def test_entry_band_drops_below_floor_and_keeps_cap_boundary():
    space = SearchSpace(kinds=("fixed",), prices=(0.3, 0.4, 0.8, 0.85), risks_usd=(100.0,), bets_per_day=(1,))
    out = candidates(space, _rules(entry_floor=0.4, entry_cap=0.8))
    assert [c.price for c in out] == [0.4, 0.8]  # floor and cap are inclusive


def test_labels_unique_across_a_space():
    space = SearchSpace(
        kinds=("fixed", "capped"),
        prices=(0.3, 0.5, 0.7),
        risks_usd=(50.0, 100.0),
        bets_per_day=(1, 2),
        edges=(-0.01, 0.0, 0.01),
    )
    out = candidates(space, _rules())
    labels = [c.label for c in out]
    assert len(out) == 2 * 3 * 2 * 2 * 3
    assert len(set(labels)) == len(labels)
    assert labels[0] == "fixed_p0.3000_r50.00_b1_s0.0000_e-0.0100"


@pytest.mark.parametrize(
    "bad",
    [
        Candidate("fixed", float("nan"), 100.0, 1),
        Candidate("fixed", 0.5, float("inf"), 1),
        Candidate("fixed", 0.5, 100.0, 1, half_spread=float("nan")),
        Candidate("fixed", 0.5, 100.0, 1, edge=float("nan")),
        Candidate("capped", 0.5, 100.0, 1, edge=float("-inf")),
        Candidate("fixed", 0.5, 100.0, 1, half_spread=-0.01),
    ],
)
def test_non_finite_or_negative_inputs_raise(bad):
    with pytest.raises(ValueError):
        bad.policy()


def test_non_finite_price_in_space_is_rejected_by_candidates():
    space = SearchSpace(kinds=("fixed",), prices=(float("nan"),), risks_usd=(100.0,), bets_per_day=(1,))
    with pytest.raises(ValueError):
        candidates(space, _rules())


def test_search_rows_equal_candidates_times_cells_and_is_deterministic():
    space = SearchSpace(
        kinds=("fixed", "capped"), prices=(0.5,), risks_usd=(100.0,), bets_per_day=(1,), edges=(0.0, 0.02)
    )
    first = search(_rules(), GRID, space, N, SEED)
    again = search(_rules(), GRID, space, N, SEED)
    assert first.height == 4 * len(GRID)
    assert first.columns[-len(CANDIDATE_COLUMNS):] == list(CANDIDATE_COLUMNS)
    assert first.schema["bets_per_day"] == pl.Int64
    assert first.schema["price"] == pl.Float64 and first.schema["kind"] == pl.Utf8
    assert first.equals(again)


def test_capped_kind_runs_and_reports_probabilities():
    space = SearchSpace(kinds=("capped",), prices=(0.84,), risks_usd=(100.0,), bets_per_day=(1,))
    df = search(_rules(), GRID, space, N, SEED)
    assert df.height == len(GRID)
    assert set(df["kind"].to_list()) == {"capped"}
    assert all(name.startswith("capped_") for name in df["policy"].to_list())
    assert df["p_pass"].null_count() == 0
    assert all(0.0 <= p <= 1.0 for p in df["p_pass"].to_list())
    policy = candidates(space, _rules())[0].policy()
    assert isinstance(policy, TargetCappedPolicy)


def test_duplicate_label_in_search_raises_instead_of_overwriting():
    # 0.50001 and 0.5 format to the same 4-dp label: search must not silently merge them.
    space = SearchSpace(kinds=("fixed",), prices=(0.5, 0.50001), risks_usd=(100.0,), bets_per_day=(1,))
    assert len(candidates(space, _rules())) == 2
    with pytest.raises(ValueError):
        search(_rules(), GRID, space, N, SEED)


def test_robust_choice_null_p_pass_raises():
    df = pl.DataFrame([_row("A", 0.3), _row("A", None)], schema_overrides={"p_pass": pl.Float64})
    with pytest.raises(ValueError):
        robust_choice(df)


def test_p_pass_se_max_ignores_nulls_and_is_null_when_all_null():
    df = pl.DataFrame([
        _row("A", 0.30, se=0.01),
        _row("A", 0.20, se=None),
        _row("A", 0.10, se=0.03),
        _row("B", 0.25, se=None),
        _row("B", 0.24, se=None),
    ], schema_overrides={"p_pass_se": pl.Float64})
    out = robust_choice(df)
    assert tuple(out.columns) == ROBUST_COLUMNS
    a = out.filter(pl.col("policy") == "A").row(0, named=True)
    b = out.filter(pl.col("policy") == "B").row(0, named=True)
    assert a["p_pass_se_max"] == pytest.approx(0.03)
    assert a["n_cells"] == 3 and out.schema["n_cells"] == pl.Int64
    assert b["p_pass_se_max"] is None
    assert b["p_pass_min"] == pytest.approx(0.24) and b["p_pass_max"] == pytest.approx(0.25)


def test_robust_choice_is_independent_of_input_row_order():
    rows = [_row("A", 0.30), _row("A", 0.10), _row("B", 0.20), _row("B", 0.19, risk=50.0),
            _row("C", 0.20, risk=50.0), _row("C", 0.19, risk=50.0)]
    forward = robust_choice(pl.DataFrame(rows))
    backward = robust_choice(pl.DataFrame(list(reversed(rows))))
    assert forward.equals(backward)
    assert forward.schema["rank"] == pl.Int64
    assert not any(math.isnan(v) for v in forward["p_pass_mean"].to_list())
