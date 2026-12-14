"""Known-answer tests for play labels (atom B4, plan §3.2).

All frames are synthetic and built inline (no var/, no sibling repo, no network).
Expected labels are derived by hand in the comments.  The sampling hash has a
known answer: ``sha256("7:tokA:1000")[:8] / 2**64 = 0.5124538196209913``.
"""

from __future__ import annotations

import numpy as np
import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import plays

M = "m-a"
MONTH = "2026-02"


def _grid(rows: list[tuple[str, int, float]], extra: dict[str, list] | None = None) -> pl.DataFrame:
    """GRID rows from ``(token_key, ts_s, weight)``; match and month are fixed."""

    n = len(rows)
    frame = pl.DataFrame(
        {
            "token_key": [r[0] for r in rows],
            "match_key": [M] * n,
            "ts_s": [r[1] for r in rows],
            "step_s": [60] * n,
            "weight": [r[2] for r in rows],
            "dense": [False] * n,
            "trigger_kind": [None] * n,
            "phase": ["in_play"] * n,
            "month": [MONTH] * n,
        },
        schema=C.GRID_SCHEMA,
    )
    if extra:
        frame = frame.with_columns([pl.Series(k, v) for k, v in extra.items()])
    return frame


def _skilled(rows: list[tuple[str, int]]) -> pl.DataFrame:
    """SKILLED_BUYS rows from ``(token_key, ts_s)``; only token and ts matter here."""

    n = len(rows)
    return pl.DataFrame(
        {
            "wallet": ["w_skill"] * n,
            "token_key": [r[0] for r in rows],
            "match_key": [M] * n,
            "ts_s": [r[1] for r in rows],
            "price": [0.5] * n,
            "usd": [10.0] * n,
            "weight": [0.1] * n,
            "month": [MONTH] * n,
        },
        schema=C.SKILLED_BUYS_SCHEMA,
    )


def _labels(out: pl.DataFrame) -> dict[tuple[str, int], int]:
    return {(r["token_key"], r["ts_s"]): r["label"] for r in out.iter_rows(named=True)}


# ---------------------------------------------------------------------------
# Window boundaries: (t, t + 60]
# ---------------------------------------------------------------------------


def test_window_boundaries_are_left_open_right_closed():
    # Skilled buy of tokA at 1000.  Window for decision t is (t, t+60].
    #   t=939  -> (939, 999]   buy at 1000 is outside           -> 0  (t+61)
    #   t=940  -> (940, 1000]  buy at 1000 is inside (t+60)     -> 1
    #   t=999  -> (999, 1059]  buy at 1000 is inside            -> 1
    #   t=1000 -> (1000, 1060] buy at t is NOT counted          -> 0
    #   t=1001 -> buy strictly before t                         -> 0
    grid = _grid([("tokA", 939, 1.0), ("tokA", 940, 1.0), ("tokA", 999, 1.0), ("tokA", 1000, 1.0), ("tokA", 1001, 1.0)])
    out = plays.play_labels(grid, _skilled([("tokA", 1000)]), window_s=60, neg_rate=1.0)
    assert _labels(out) == {
        ("tokA", 939): 0,
        ("tokA", 940): 1,
        ("tokA", 999): 1,
        ("tokA", 1000): 0,
        ("tokA", 1001): 0,
    }


def test_window_is_parameter_not_constant():
    # With window_s=0 nothing can be inside (t, t]; with window_s=1 only t=999 hits.
    grid = _grid([("tokA", 998, 1.0), ("tokA", 999, 1.0)])
    skilled = _skilled([("tokA", 1000)])
    assert _labels(plays.play_labels(grid, skilled, window_s=0)) == {("tokA", 998): 0, ("tokA", 999): 0}
    assert _labels(plays.play_labels(grid, skilled, window_s=1)) == {("tokA", 998): 0, ("tokA", 999): 1}


def test_default_window_is_contract_play_window():
    grid = _grid([("tokA", 940, 1.0), ("tokA", 939, 1.0)])
    out = plays.play_labels(grid, _skilled([("tokA", 1000)]))  # defaults: window C.PLAY_WINDOW_S=60
    assert C.PLAY_WINDOW_S == 60
    assert _labels(out) == {("tokA", 940): 1, ("tokA", 939): 0}


def test_multiple_buys_in_window_still_label_one_and_are_counted_once_per_row():
    # Two buys inside (t, t+60] -> label is 1 (not 2).
    grid = _grid([("tokA", 1000, 1.0)])
    out = plays.play_labels(grid, _skilled([("tokA", 1010), ("tokA", 1050)]), window_s=60)
    assert out["label"].to_list() == [1]
    assert out["label"].dtype == pl.Int8


# ---------------------------------------------------------------------------
# Token isolation
# ---------------------------------------------------------------------------


def test_other_tokens_are_ignored():
    # Buy on tokB at 1000 must not label tokA rows; tokA has no buys.
    grid = _grid([("tokA", 990, 1.0), ("tokB", 990, 1.0)])
    out = plays.play_labels(grid, _skilled([("tokB", 1000)]), window_s=60)
    assert _labels(out) == {("tokA", 990): 0, ("tokB", 990): 1}


def test_grid_rows_of_token_without_skilled_buys_are_zero():
    grid = _grid([("tokC", 500, 2.0)])
    out = plays.play_labels(grid, _skilled([("tokA", 510)]), window_s=60)
    assert out.select("label", "weight").rows() == [(0, 2.0)]


def test_empty_skilled_gives_all_negatives_with_grid_weight():
    grid = _grid([("tokA", 100, 1.0), ("tokA", 200, 0.5)])
    out = plays.play_labels(grid, _skilled([]), window_s=60)
    assert out["label"].to_list() == [0, 0]
    assert out["weight"].to_list() == [1.0, 0.5]


# ---------------------------------------------------------------------------
# Output contract
# ---------------------------------------------------------------------------


def test_output_schema_and_columns():
    grid = _grid([("tokA", 940, 1.0)])
    out = plays.play_labels(grid, _skilled([("tokA", 1000)]))
    C.check_schema(out, C.PLAY_LABEL_SCHEMA)
    assert out.columns == ["token_key", "match_key", "ts_s", "label", "weight", "month"]
    assert out.row(0) == ("tokA", M, 940, 1, 1.0, MONTH)


def test_empty_grid_returns_empty_schema_frame():
    grid = C.empty_frame(C.GRID_SCHEMA)
    out = plays.play_labels(grid, _skilled([("tokA", 1000)]))
    C.check_schema(out, C.PLAY_LABEL_SCHEMA)
    assert out.height == 0


def test_null_grid_timestamp_is_rejected():
    grid = _grid([("tokA", 940, 1.0)]).with_columns(pl.lit(None, dtype=pl.Int64).alias("ts_s"))
    with pytest.raises(ValueError):
        plays.play_labels(grid, _skilled([("tokA", 1000)]))


@pytest.mark.parametrize("bad", [0.0, -0.1, 1.5])
def test_invalid_neg_rate_is_rejected(bad):
    with pytest.raises(ValueError):
        plays.play_labels(_grid([("tokA", 1, 1.0)]), _skilled([]), neg_rate=bad)


# ---------------------------------------------------------------------------
# Sampling
# ---------------------------------------------------------------------------


def test_neg_rate_one_is_identity():
    grid = _grid(
        [("tokA", 939, 1.0), ("tokA", 940, 0.25), ("tokB", 10, 2.0), ("tokA", 1000, 1.0)],
    )
    skilled = _skilled([("tokA", 1000)])
    out = plays.play_labels(grid, skilled, window_s=60, neg_rate=1.0)
    # Every row kept, original order, grid weight untouched, labels as in the window test.
    assert out["token_key"].to_list() == ["tokA", "tokA", "tokB", "tokA"]
    assert out["ts_s"].to_list() == [939, 940, 10, 1000]
    assert out["label"].to_list() == [0, 1, 0, 0]
    assert out["weight"].to_list() == [1.0, 0.25, 2.0, 1.0]


def test_known_answer_sampling_threshold():
    # u(seed=7, tokA, 1000) = 0.5124538196209913 (sha256 of "7:tokA:1000", first 8 bytes).
    grid = _grid([("tokA", 1000, 1.0)])
    kept = plays.play_labels(grid, _skilled([]), neg_rate=0.5125, seed=7)
    dropped = plays.play_labels(grid, _skilled([]), neg_rate=0.5124, seed=7)
    assert kept.height == 1
    assert kept["weight"].to_list() == [pytest.approx(1.0 / 0.5125)]
    assert dropped.height == 0


def test_positives_always_kept_with_grid_weight_under_sampling():
    # neg_rate tiny: the positive survives and keeps its grid weight (not divided).
    grid = _grid([("tokA", 940, 0.5)])
    out = plays.play_labels(grid, _skilled([("tokA", 1000)]), neg_rate=1e-9, seed=7)
    assert out.height == 1
    assert out["label"].to_list() == [1]
    assert out["weight"].to_list() == [0.5]


def _big_grid(n: int) -> pl.DataFrame:
    # 1000 tokens, distinct ts per token; weights cycle 1.0, 1.25, 1.5, 1.75.
    rows = []
    for i in range(n):
        rows.append((f"tok{i % 1000:04d}", 1_000_000 + (i // 1000) * 60, 1.0 + 0.25 * (i % 4)))
    return _grid(rows)


def test_sampling_deterministic_and_weight_corrected_on_100k_rows():
    n = 100_000
    grid = _big_grid(n)
    # Positives: every token has a skilled buy 30 s after the row of the 1st ts-slot per token.
    sk_rows = [(f"tok{k:04d}", 1_000_000 + 30) for k in range(0, 1000, 10)]  # 100 tokens
    skilled = _skilled(sk_rows)
    p = 0.2

    a = plays.play_labels(grid, skilled, window_s=60, neg_rate=p, seed=C.SEED)
    b = plays.play_labels(grid, skilled, window_s=60, neg_rate=p, seed=C.SEED)
    assert a.equals(b)  # deterministic

    full = plays.play_labels(grid, skilled, window_s=60, neg_rate=1.0, seed=C.SEED)
    neg_full = full.filter(pl.col("label") == 0)
    pos_full = full.filter(pl.col("label") == 1)
    neg_kept = a.filter(pl.col("label") == 0)
    pos_kept = a.filter(pl.col("label") == 1)

    # Positives: all kept, weight unchanged.
    assert pos_kept.height == pos_full.height
    assert pos_kept["weight"].sum() == pytest.approx(pos_full["weight"].sum())

    # Kept negatives: weight is grid weight / p; the kept fraction is about p.
    assert neg_kept.height / neg_full.height == pytest.approx(p, abs=0.01)
    total_neg_w = neg_full["weight"].sum()
    kept_neg_w = neg_kept["weight"].sum()
    assert kept_neg_w == pytest.approx(total_neg_w, rel=0.03)

    # Weight per kept negative is exactly the grid weight / p (spot-check all).
    grid_w = {(r["token_key"], r["ts_s"]): r["weight"] for r in grid.iter_rows(named=True)}
    for r in neg_kept.head(500).iter_rows(named=True):
        assert r["weight"] == pytest.approx(grid_w[(r["token_key"], r["ts_s"])] / p)


def test_sampling_independent_of_row_order_and_extra_features():
    grid = _big_grid(2000)
    skilled = _skilled([(f"tok{k:04d}", 1_000_000 + 30) for k in range(0, 1000, 7)])
    p = 0.3
    base = plays.play_labels(grid, skilled, neg_rate=p, seed=C.SEED)

    # Same rows, reversed order, plus an unrelated feature column: same kept set.
    reordered = grid.reverse().with_columns(pl.Series("mid", [0.5] * grid.height))
    alt = plays.play_labels(reordered, skilled, neg_rate=p, seed=C.SEED)
    assert set(zip(base["token_key"], base["ts_s"])) == set(zip(alt["token_key"], alt["ts_s"]))

    # Different seed changes the kept negatives (the hash is seeded).
    other = plays.play_labels(grid, skilled, neg_rate=p, seed=C.SEED + 1)
    assert set(zip(base["token_key"], base["ts_s"])) != set(zip(other["token_key"], other["ts_s"]))


def test_kept_set_is_subset_of_grid_order_preserved():
    grid = _big_grid(3000)
    out = plays.play_labels(grid, _skilled([]), neg_rate=0.5, seed=C.SEED)
    order = {(t, s): i for i, (t, s) in enumerate(zip(grid["token_key"], grid["ts_s"]))}
    idx = [order[(t, s)] for t, s in zip(out["token_key"], out["ts_s"])]
    assert idx == sorted(idx)
    assert np.all(np.diff(idx) > 0)
