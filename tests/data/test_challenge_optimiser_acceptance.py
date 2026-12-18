"""Frozen acceptance harness for the challenge policy search (C4).

Executors and reviewers must not edit this file. Oracles: the zero-edge ceiling
L/(T+L) on a fee-free lattice, monotonicity in edge, and a hand-built results
table whose worst-case ranking is known.
"""

from __future__ import annotations

import polars as pl
import pytest

from backend.data.challenge.closed_forms import gamblers_ruin_pass, zero_edge_ceiling
from backend.data.challenge.optimiser import (
    CANDIDATE_COLUMNS,
    ROBUST_COLUMNS,
    Candidate,
    SearchSpace,
    candidates,
    robust_choice,
    search,
)
from backend.data.challenge.policies import FixedSharesPolicy, TargetCappedPolicy
from backend.data.challenge.rules import Conventions, FirmRules

N = 4_000
SEED = 20261218
GRID = (Conventions(breach="inclusive"), Conventions(breach="strict"))


def _rules(**kw) -> FirmRules:
    base = dict(
        firm="synthetic",
        plan="lattice",
        start_balance_usd=10_000.0,
        target_usd=600.0,
        max_drawdown_usd=400.0,
        drawdown_kind="static",
        drawdown_lock_at_start=False,
        fee_rate=0.0,
    )
    base.update(kw)
    return FirmRules(**base)


def test_candidate_policy_and_label():
    c = Candidate("fixed", 0.5, 100.0, 2, half_spread=0.01, edge=0.02)
    p = c.policy()
    assert isinstance(p, FixedSharesPolicy)
    assert p.shares == pytest.approx(100.0 / 0.51)
    assert p.max_risk_usd == pytest.approx(100.0)
    assert p.win_prob == pytest.approx(0.52)
    assert p.bets_per_day == 2 and p.half_spread == pytest.approx(0.01)
    assert c.label == "fixed_p0.5000_r100.00_b2_s0.0100_e+0.0200"
    assert isinstance(Candidate("capped", 0.84, 200.0, 1).policy(), TargetCappedPolicy)


@pytest.mark.parametrize(
    "bad",
    [
        Candidate("fixed", 0.5, 100.0, 1, edge=0.6),  # win_prob >= 1
        Candidate("fixed", 0.0, 100.0, 1),
        Candidate("fixed", 0.5, 0.0, 1),
        Candidate("fixed", 0.5, 100.0, 0),
        Candidate("fixed", 0.99, 100.0, 1, half_spread=0.01),
        Candidate("other", 0.5, 100.0, 1),  # type: ignore[arg-type]
    ],
)
def test_candidate_validation(bad):
    with pytest.raises(ValueError):
        bad.policy()


def test_candidates_order_and_entry_band():
    space = SearchSpace(kinds=("fixed", "capped"), prices=(0.3, 0.9, 0.84), risks_usd=(100.0,), bets_per_day=(1, 2))
    out = candidates(space, _rules(entry_cap=0.85))
    assert [(c.kind, c.price, c.bets_per_day) for c in out] == [
        ("fixed", 0.3, 1), ("fixed", 0.3, 2), ("fixed", 0.84, 1), ("fixed", 0.84, 2),
        ("capped", 0.3, 1), ("capped", 0.3, 2), ("capped", 0.84, 1), ("capped", 0.84, 2),
    ]
    with pytest.raises(ValueError):
        candidates(SearchSpace(kinds=("fixed",), prices=(0.9,), risks_usd=(100.0,), bets_per_day=(1,)), _rules(entry_cap=0.85))
    with pytest.raises(ValueError):
        candidates(SearchSpace(kinds=(), prices=(0.5,), risks_usd=(100.0,), bets_per_day=(1,)), _rules())


def test_zero_edge_search_respects_ceiling():
    space = SearchSpace(kinds=("fixed",), prices=(0.5,), risks_usd=(100.0, 200.0), bets_per_day=(1,))
    df = search(_rules(), GRID, space, N, SEED)
    assert df.height == 2 * len(GRID)
    for col in ("policy", "p_pass", "p_pass_se", *CANDIDATE_COLUMNS):
        assert col in df.columns
    # L/(T+L) holds for inclusive breach; strict breach moves the floor one lattice
    # step (risk 100: 5 of 11 steps; risk 200: 3 of 6), as in the C2 harness.
    ceiling = zero_edge_ceiling(600.0, 400.0)
    strict = {100.0: gamblers_ruin_pass(5, 11, 0.5), 200.0: gamblers_ruin_pass(3, 6, 0.5)}
    for row in df.iter_rows(named=True):
        assert row["edge"] == 0.0
        expected = ceiling if row["breach"] == "inclusive" else strict[row["risk_usd"]]
        assert abs(row["p_pass"] - expected) <= 4 * row["p_pass_se"]


def test_positive_edge_raises_pass_rate():
    space = SearchSpace(kinds=("fixed",), prices=(0.5,), risks_usd=(100.0,), bets_per_day=(1,), edges=(0.0, 0.05))
    df = search(_rules(), GRID[:1], space, N, SEED).sort("edge")
    lo, hi = df["p_pass"].to_list()
    assert hi > lo


def _row(policy: str, p: float, risk: float = 100.0, edge: float = 0.0) -> dict:
    return dict(policy=policy, kind="fixed", price=0.5, risk_usd=risk, bets_per_day=1,
                half_spread=0.0, edge=edge, p_pass=p, p_pass_se=0.01)


def test_robust_choice_maximises_worst_case():
    df = pl.DataFrame([
        _row("A", 0.30), _row("A", 0.10),
        _row("B", 0.20), _row("B", 0.19),
        _row("C", 0.20, risk=50.0), _row("C", 0.19, risk=50.0),
        _row("A", 0.50, edge=0.05), _row("A", 0.45, edge=0.05),
    ])
    out = robust_choice(df)
    assert tuple(out.columns) == ROBUST_COLUMNS
    zero = out.filter(pl.col("edge") == 0.0)
    assert zero["policy"].to_list() == ["C", "B", "A"]  # tie on min and mean: lower risk wins
    assert zero["rank"].to_list() == [1, 2, 3]
    a = zero.filter(pl.col("policy") == "A").row(0, named=True)
    assert a["p_pass_min"] == pytest.approx(0.10) and a["p_pass_max"] == pytest.approx(0.30)
    assert a["p_pass_mean"] == pytest.approx(0.20) and a["n_cells"] == 2
    assert out.filter(pl.col("edge") == 0.05)["rank"].to_list() == [1]
    with pytest.raises(ValueError):
        robust_choice(df.clear())
