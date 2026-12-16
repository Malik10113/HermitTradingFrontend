"""Skilled-set selection (skill_select.py) and build_events_month(selection=...).

Synthetic inline frames only: no network, no sibling repo, no var/.  Randomised fixtures use a
fixed ``np.random.default_rng`` seed.
"""

from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import events as E
from backend.data.copy_trade.edge import skill_select as SS

MONTH = "2026-02"
M1 = "epl-ars-che-2026-02-07"
K = int(datetime(2026, 2, 7, 15, tzinfo=timezone.utc).timestamp())  # M1 kickoff
END = K + 6300                                                       # M1 end of regular time


def _frame(wallets: list[str], probs: list[float | None]) -> pl.DataFrame:
    return pl.DataFrame(
        {"wallet": wallets, "p_skilled": probs},
        schema={"wallet": pl.Utf8, "p_skilled": pl.Float64},
    )


def _flags(frame: pl.DataFrame, flags: pl.Series) -> dict[str, bool]:
    return dict(zip(frame["wallet"].to_list(), flags.to_list()))


# ---------------------------------------------------------------------------
# bayes_fdr_select
# ---------------------------------------------------------------------------


def test_bfdr_hand_computed_example():
    # sorted: 0.95, 0.90, 0.60, 0.30 -> 1-p = 0.05, 0.10, 0.40, 0.70
    # running means: 0.05, 0.075, 0.1833, 0.3125 -> largest prefix with mean <= 0.2 is 3
    frame = _frame(["a", "b", "c", "d", "e"], [0.95, 0.9, 0.6, 0.3, None])
    flags = SS.bayes_fdr_select(frame, q=0.2)
    assert flags.name == "is_skilled"
    assert flags.dtype == pl.Boolean
    assert flags.to_list() == [True, True, True, False, False]


def test_bfdr_k_zero_when_first_prefix_already_exceeds_q():
    # the single best wallet has mean(1-p) = 0.5 > 0.2 -> nothing is selected
    frame = _frame(["a", "b"], [0.5, 0.4])
    assert SS.bayes_fdr_select(frame, q=0.2).to_list() == [False, False]


def test_bfdr_all_null_and_empty_frames_select_nothing():
    assert SS.bayes_fdr_select(_frame(["a", "b"], [None, None]), q=0.2).to_list() == [False, False]
    empty = _frame([], [])
    out = SS.bayes_fdr_select(empty, q=0.2)
    assert out.name == "is_skilled" and out.len() == 0


def test_bfdr_ties_are_broken_by_wallet_ascending():
    # sorted: c(0.9) then a(0.6), b(0.6): means 0.1, 0.25, 0.3 -> q=0.26 cuts after a.
    # b must lose the tie-break against a even though it appears first in the input.
    frame = _frame(["b", "c", "a"], [0.6, 0.9, 0.6])
    assert _flags(frame, SS.bayes_fdr_select(frame, q=0.26)) == {"b": False, "c": True, "a": True}


def test_bfdr_null_is_never_selected_and_does_not_enter_the_mean():
    with_null = _frame(["a", "n", "b", "c"], [0.95, None, 0.9, 0.3])
    without = _frame(["a", "b", "c"], [0.95, 0.9, 0.3])
    flags_with = _flags(with_null, SS.bayes_fdr_select(with_null, q=0.2))
    flags_without = _flags(without, SS.bayes_fdr_select(without, q=0.2))
    assert flags_with["n"] is False
    assert {k: flags_with[k] for k in ("a", "b", "c")} == flags_without


def test_bfdr_row_alignment_survives_shuffled_input():
    base = _frame(
        ["w0", "w1", "w2", "w3", "w4", "w5", "w6"],
        [0.97, 0.93, 0.88, 0.55, 0.40, None, 0.15],
    )
    expected = _flags(base, SS.bayes_fdr_select(base, q=0.2))
    rng = np.random.default_rng(20261216)
    for _ in range(5):
        perm = rng.permutation(base.height).tolist()
        shuffled = base[perm]
        out = SS.bayes_fdr_select(shuffled, q=0.2)
        assert out.len() == shuffled.height
        assert _flags(shuffled, out) == expected


def test_bfdr_custom_prob_col_and_q_moves_the_cut():
    frame = _frame(["a", "b", "c"], [0.95, 0.9, 0.6]).rename({"p_skilled": "p_alt"})
    assert SS.bayes_fdr_select(frame, q=0.2, prob_col="p_alt").to_list() == [True, True, True]
    assert SS.bayes_fdr_select(frame, q=0.06, prob_col="p_alt").to_list() == [True, False, False]


def test_bfdr_validation_errors():
    frame = _frame(["a", "b"], [0.9, 0.5])
    for bad_q in (0.0, 1.0, -0.1, 1.5, float("nan")):
        with pytest.raises(ValueError, match="0 < q < 1"):
            SS.bayes_fdr_select(frame, q=bad_q)
    with pytest.raises(ValueError, match=r"\[0, 1\]"):
        SS.bayes_fdr_select(_frame(["a", "b"], [1.2, 0.5]), q=0.2)
    with pytest.raises(ValueError, match=r"\[0, 1\]"):
        SS.bayes_fdr_select(_frame(["a", "b"], [-0.01, 0.5]), q=0.2)
    with pytest.raises(ValueError, match=r"\[0, 1\]"):
        SS.bayes_fdr_select(_frame(["a", "b"], [float("nan"), 0.5]), q=0.2)
    with pytest.raises(ValueError, match="duplicate wallet"):
        SS.bayes_fdr_select(_frame(["a", "a"], [0.9, 0.8]), q=0.2)
    with pytest.raises(KeyError, match="wallet"):
        SS.bayes_fdr_select(pl.DataFrame({"p_skilled": [0.9]}), q=0.2)
    with pytest.raises(KeyError, match="p_alt"):
        SS.bayes_fdr_select(_frame(["a"], [0.9]), q=0.2, prob_col="p_alt")
    with pytest.raises(ValueError, match="numeric"):
        SS.bayes_fdr_select(pl.DataFrame({"wallet": ["a"], "p_skilled": ["x"]}), q=0.2)


# ---------------------------------------------------------------------------
# select_skilled
# ---------------------------------------------------------------------------


def test_floor_matches_the_old_rule_on_a_seeded_fixture():
    rng = np.random.default_rng(7)
    probs = rng.uniform(0.0, 1.0, size=200).round(3).tolist()
    for i in range(0, 200, 17):
        probs[i] = None
    frame = _frame([f"w{i:03d}" for i in range(200)], probs)
    for floor in (0.0, 0.25, 0.5, 0.95, 1.0):
        new = SS.select_skilled(frame, selection="floor", floor=floor)
        old = (frame["p_skilled"] >= floor).fill_null(False)
        assert new.name == "is_skilled"
        assert new.to_list() == old.to_list()


def test_floor_default_and_boundary_and_null():
    frame = _frame(["a", "b", "c"], [0.5, 0.4999, None])
    assert SS.select_skilled(frame).to_list() == [True, False, False]  # default floor 0.5, >= inclusive


def test_select_skilled_dispatch_and_errors():
    frame = _frame(["a", "b"], [0.9, 0.3])
    assert SS.select_skilled(frame, selection="bfdr", q=0.2).to_list() == SS.bayes_fdr_select(frame, q=0.2).to_list()
    with pytest.raises(ValueError, match="selection must be one of"):
        SS.select_skilled(frame, selection="kelly")
    with pytest.raises(ValueError, match="floor must be in"):
        SS.select_skilled(frame, selection="floor", floor=1.01)
    with pytest.raises(ValueError, match="floor must be in"):
        SS.select_skilled(frame, selection="floor", floor=float("nan"))


# ---------------------------------------------------------------------------
# build_events_month(selection=...)
# ---------------------------------------------------------------------------


def _taker(wallet: str, ts: int, log: int, price: float, usd: float) -> dict:
    return {
        "wallet": wallet, "role": "taker", "side": "BUY", "condition_id": "c_home", "token_symbol": "YES",
        "token_key": "c_home:YES", "match_key": M1, "leg": "home", "league": "epl", "ts_s": ts,
        "log_index": log, "tx_fingerprint": 1000 + log, "price": price, "shares": usd / price, "usd": usd,
        "y": None, "month": MONTH,
    }


def _skill_row(wallet: str, p: float | None) -> dict:
    return {
        "month": MONTH, "wallet": wallet, "n_lots": 40, "n_matches": 12, "own_edge_mean": 0.05,
        "own_edge_se": 0.02, "own_edge_shrunk": 0.04, "p_skilled": p, "maker_share": 0.0, "wash_share": 0.0,
    }


def _bfdr_world() -> dict:
    """wA 0.95 (two buys), wB 0.90, wC 0.60, wD 0.55, wE 0.30; wZ has no skill row.

    bfdr (q=0.2): wA, wB, wC.  floor (0.5): wA, wB, wC, wD.
    """
    spine_rows = [
        _taker("wA", K - 600, 0, 0.40, 4.0),
        _taker("wA", K - 500, 1, 0.41, 5.0),
        _taker("wB", K - 600, 2, 0.42, 6.0),
        _taker("wC", K - 600, 3, 0.43, 7.0),
        _taker("wD", K - 600, 4, 0.44, 8.0),
        _taker("wE", K - 600, 5, 0.45, 9.0),
        _taker("wZ", K - 600, 6, 0.46, 10.0),
    ]
    spine = C.conform(pl.DataFrame(spine_rows, schema=C.SPINE_SCHEMA), C.SPINE_SCHEMA)
    tokens = C.conform(
        pl.DataFrame(
            [{"token_key": "c_home:YES", "condition_id": "c_home", "token_symbol": "YES", "match_key": M1,
              "leg": "home", "league": "epl", "y": 1.0, "resolved": True, "resolved_ts_s": END + 3600}],
            schema=C.TOKENS_SCHEMA,
        ),
        C.TOKENS_SCHEMA,
    )
    matches = C.conform(
        pl.DataFrame(
            [{"match_key": M1, "league": "epl", "kickoff_s": K, "end_s": END,
              "lifecycle_status": "observed", "month": MONTH}],
            schema=C.MATCHES_SCHEMA,
        ),
        C.MATCHES_SCHEMA,
    )
    skill = C.conform(
        pl.DataFrame(
            [_skill_row("wA", 0.95), _skill_row("wB", 0.90), _skill_row("wC", 0.60),
             _skill_row("wD", 0.55), _skill_row("wE", 0.30)],
            schema=C.SKILL_V2_SCHEMA,
        ),
        C.SKILL_V2_SCHEMA,
    )
    match_events = C.conform(
        pl.DataFrame(
            [{"match_key": M1, "event_ts_s": K + 1200, "visible_ts_s": K + 1200, "kind": "goal",
              "is_home": True, "home_score": 1, "away_score": 0}],
            schema=C.MATCH_EVENTS_SCHEMA,
        ),
        C.MATCH_EVENTS_SCHEMA,
    )
    covered = pl.DataFrame({"match_key": [M1]})
    return dict(spine=spine, tokens=tokens, matches=matches, match_events=match_events, covered=covered), skill


def _skilled_wallets(out: pl.DataFrame) -> set[str]:
    return set(out.filter(pl.col("is_skilled"))["wallet"].to_list())


def test_build_events_bfdr_flags_exactly_the_bfdr_wallets():
    world, skill = _bfdr_world()
    out = E.build_events_month(MONTH, skill, selection="bfdr", **world)
    C.check_schema(out, C.SKILL_EVENT_SCHEMA)
    assert _skilled_wallets(out) == {"wA", "wB", "wC"}
    # wallet-level flag: both wA buys share it; wZ (absent from skill_v2) is False with null p
    assert out.filter(pl.col("wallet") == "wA")["is_skilled"].to_list() == [True, True]
    wz = out.filter(pl.col("wallet") == "wZ")
    assert wz["is_skilled"].to_list() == [False]
    assert wz["p_skilled"].to_list() == [None]


def test_build_events_default_is_floor_and_byte_identical_to_explicit_floor():
    world, skill = _bfdr_world()
    default = E.build_events_month(MONTH, skill, **world)
    explicit = E.build_events_month(MONTH, skill, selection="floor", **world)
    assert _skilled_wallets(default) == {"wA", "wB", "wC", "wD"}
    assert default.equals(explicit)


def test_build_events_floor_argument_still_moves_the_cut():
    world, skill = _bfdr_world()
    out = E.build_events_month(MONTH, skill, floor=0.92, **world)
    assert _skilled_wallets(out) == {"wA"}  # wB 0.90 is below 0.92


def test_build_events_rejects_unknown_selection_and_bad_q():
    world, skill = _bfdr_world()
    with pytest.raises(ValueError, match="selection must be one of"):
        E.build_events_month(MONTH, skill, selection="kelly", **world)
    with pytest.raises(ValueError, match="0 < q < 1"):
        E.build_events_month(MONTH, skill, selection="bfdr", q=1.0, **world)
