"""Known-answer tests for the decision grid (atom A8, plan §8.1).

All inputs are synthetic and inline, or come from the frozen fixture
``tests.data.fixtures.edge.synthetic`` (no var/, no sibling repo, no network).
Expected instants are derived by hand in the comments; the brute-force oracle is
an independent per-instant reference used for the randomised cross-checks.
"""

from __future__ import annotations

import pytest
import polars as pl

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import grid
from tests.data.fixtures.edge import synthetic as S

M = "m-a"
OTHER = "m-b"


def _matches(rows: list[dict]) -> pl.DataFrame:
    return pl.DataFrame(
        rows,
        schema={
            "match_key": pl.Utf8,
            "league": pl.Utf8,
            "kickoff_s": pl.Int64,
            "end_s": pl.Int64,
            "lifecycle_status": pl.Utf8,
            "month": pl.Utf8,
        },
    )


def _match(key: str = M, kickoff: int | None = 10_000, end: int | None = 13_000, status: str = "observed") -> dict:
    return {"match_key": key, "league": "epl", "kickoff_s": kickoff, "end_s": end, "lifecycle_status": status, "month": "2026-02"}


def _tokens(pairs: list[tuple[str, str]]) -> pl.DataFrame:
    return pl.DataFrame({"token_key": [t for t, _ in pairs], "match_key": [m for _, m in pairs]})


def _triggers(rows: list[tuple[str, int, str]]) -> pl.DataFrame:
    return pl.DataFrame(
        {"match_key": [m for m, _, _ in rows], "trigger_ts_s": [t for _, t, _ in rows], "kind": [k for _, _, k in rows]},
        schema=C.TRIGGER_SCHEMA,
    )


def _rows_for(out: pl.DataFrame, token: str) -> list[tuple[int, int, str | None]]:
    sub = out.filter(pl.col("token_key") == token).sort("ts_s")
    return list(zip(sub["ts_s"].to_list(), sub["step_s"].to_list(), sub["trigger_kind"].to_list()))


def _oracle(t0: int, end: int, trig: list[tuple[int, str]], dense: bool = True) -> list[tuple[int, int, str | None]]:
    """Brute-force reference: per-instant scan of every trigger, no shared code with grid.py."""

    out: list[tuple[int, int, str | None]] = []
    t = t0
    while t < end:
        fine = any(t - 60 <= ts < t for ts, _ in trig)
        coarse = any(t - 300 <= ts < t - 60 for ts, _ in trig)
        if dense and fine:
            step = 1
        elif dense and coarse:
            step = 5
        else:
            step = 60
        kind = None
        if dense and step < 60:
            kind = max((ts, k) for ts, k in trig if ts < t)[1]
        out.append((t, step, kind))
        t += step
    return out


# ---------------------------------------------------------------------------
# kickoff_triggers
# ---------------------------------------------------------------------------


def test_kickoff_triggers_one_per_non_null_kickoff():
    matches = _matches([_match(M, 10_000, 13_000), _match(OTHER, None, None, "unknown")])
    out = grid.kickoff_triggers(matches)
    C.check_schema(out, C.TRIGGER_SCHEMA)
    assert out.rows() == [(M, 10_000, "kickoff")]


# ---------------------------------------------------------------------------
# price_move_triggers
# ---------------------------------------------------------------------------


def _spine(rows: list[tuple[str, str, str, int, int, float]]) -> pl.DataFrame:
    """rows: (role, token_key, match_key, ts_s, log_index, price)."""

    return pl.DataFrame(
        {
            "role": [r[0] for r in rows],
            "token_key": [r[1] for r in rows],
            "match_key": [r[2] for r in rows],
            "ts_s": [r[3] for r in rows],
            "log_index": [r[4] for r in rows],
            "price": [r[5] for r in rows],
        },
        schema={
            "role": pl.Utf8,
            "token_key": pl.Utf8,
            "match_key": pl.Utf8,
            "ts_s": pl.Int64,
            "log_index": pl.Int32,
            "price": pl.Float64,
        },
    )


def test_price_move_on_fixture_fires_on_the_jump_only():
    # Fixture M1 / c_home YES taker prints: K1-3000 0.50, K1-1800 0.51, K1-1700 0.52,
    # K1+1100 0.55, K1+1210 0.70, K1+1260 0.71 (window 60 s, threshold 0.03).
    # Hand-computed reference for each print:
    #   K1-1800 (0.51): ref <= K1-1860 is 0.50 -> 0.01, no.
    #   K1-1700 (0.52): ref <= K1-1760 is 0.50 -> 0.02, no.
    #   K1+1100 (0.55): ref <= K1+1040 is 0.52 -> 0.03 == threshold, fires under >=.
    #   K1+1210 (0.70): ref <= K1+1150 is 0.55 -> 0.15, fires (the goal move).
    #   K1+1260 (0.71): ref <= K1+1200 is 0.55 -> 0.16, fires.
    K1 = S.K1
    spine = pl.DataFrame(
        {
            "role": ["taker"] * 6 + ["maker"],
            "token_key": [C.token_key("c_home", "YES")] * 7,
            "match_key": [S.M1] * 7,
            "ts_s": [K1 - 3000, K1 - 1800, K1 - 1700, K1 + 1100, K1 + 1210, K1 + 1260, K1 + 1210],
            "log_index": [0, 1, 2, 3, 4, 5, 4],
            "price": [0.50, 0.51, 0.52, 0.55, 0.70, 0.71, 0.70],
        },
        schema={"role": pl.Utf8, "token_key": pl.Utf8, "match_key": pl.Utf8, "ts_s": pl.Int64, "log_index": pl.Int32, "price": pl.Float64},
    )
    out = grid.price_move_triggers(spine)
    C.check_schema(out, C.TRIGGER_SCHEMA)
    assert out.rows() == [
        (S.M1, K1 + 1100, "price_move"),
        (S.M1, K1 + 1210, "price_move"),
        (S.M1, K1 + 1260, "price_move"),
    ]


def test_price_move_on_real_fixture_tape_excludes_observed_small_moves_and_m2():
    tape = S.tape_events()
    spine = pl.DataFrame(
        {
            "role": tape["role"],
            "token_key": [C.token_key(c, s) for c, s in zip(tape["condition_id"].to_list(), tape["token_symbol"].to_list())],
            "match_key": tape["match_key"],
            "ts_s": tape["timestamp"],
            "log_index": tape["log_index"],
            "price": tape["exec_price"],
        }
    )
    out = grid.price_move_triggers(spine)
    assert set(out["match_key"].to_list()) == {S.M1}
    assert [t for t in out["trigger_ts_s"].to_list()] == [S.K1 + 1100, S.K1 + 1210, S.K1 + 1260]


def test_price_move_threshold_argument_is_respected():
    K1 = S.K1
    # 0.50@K1, 0.55@K1+1100, 0.70@K1+1210, 0.71@K1+1260 (window 60).
    # Moves: 1100 -> 0.05 vs K1 (no), 1210 -> 0.15 vs 0.55 (yes), 1260 -> 0.16 vs 0.55 (yes).
    spine = _spine(
        [
            ("taker", "tk", M, K1, 0, 0.50),
            ("taker", "tk", M, K1 + 1100, 1, 0.55),
            ("taker", "tk", M, K1 + 1210, 2, 0.70),
            ("taker", "tk", M, K1 + 1260, 3, 0.71),
        ]
    )
    out = grid.price_move_triggers(spine, threshold=0.15, window_s=60)
    assert out["trigger_ts_s"].to_list() == [K1 + 1210, K1 + 1260]


def test_price_move_reference_is_as_of_ts_minus_window_and_last_same_ts_print():
    # Token "tn": 0.50@100 (log 1), 0.56@100 (log 2) -> the reference for 160 is the
    # last print at 100 (0.56), so the move is 0.02 and nothing fires.  Taking the
    # first print at 100 would give 0.08 and fire, so this pins the tie order.
    # Token "td": 0.50@100, 0.60@159, 0.70@160 -> at 159 the reference is <= 99 (none);
    # at 160 the reference is <= 100 (0.50): 0.20 fires once.
    spine = _spine(
        [
            ("taker", "tn", "m-n", 100, 1, 0.50),
            ("taker", "tn", "m-n", 100, 2, 0.56),
            ("taker", "tn", "m-n", 160, 3, 0.58),
            ("taker", "td", "m-d", 100, 1, 0.50),
            ("taker", "td", "m-d", 159, 2, 0.60),
            ("taker", "td", "m-d", 160, 3, 0.70),
        ]
    )
    out = grid.price_move_triggers(spine, threshold=0.03, window_s=60)
    assert out.rows() == [("m-d", 160, "price_move")]


def test_price_move_boundary_and_maker_and_dedupe():
    # tb (match m-b): 0.50@100 -> 0.53@160 is exactly 0.03 -> fires.
    # tb2 (match m-b): 0.50@100 -> 0.54@160 fires at the same (match, ts): one row after dedupe.
    # tc (match m-c): 0.50@100 -> 0.529@160 is 0.029 -> no.
    # te (match m-e): maker rows only, big move -> no (one print per fill = taker rows only).
    spine = _spine(
        [
            ("taker", "tb", "m-b", 100, 1, 0.50),
            ("taker", "tb", "m-b", 160, 2, 0.53),
            ("taker", "tb2", "m-b", 100, 3, 0.50),
            ("taker", "tb2", "m-b", 160, 4, 0.54),
            ("taker", "tc", "m-c", 100, 5, 0.50),
            ("taker", "tc", "m-c", 160, 6, 0.529),
            ("maker", "te", "m-e", 100, 7, 0.50),
            ("maker", "te", "m-e", 160, 8, 0.90),
        ]
    )
    out = grid.price_move_triggers(spine, threshold=0.03, window_s=60)
    assert out.rows() == [("m-b", 160, "price_move")]


def test_price_move_no_reference_no_trigger_and_empty_input():
    spine = _spine([("taker", "tf", "m-f", 100, 1, 0.10), ("taker", "tf", "m-f", 110, 2, 0.90)])
    out = grid.price_move_triggers(spine)
    assert out.height == 0
    C.check_schema(out, C.TRIGGER_SCHEMA)
    empty = grid.price_move_triggers(_spine([]))
    C.check_schema(empty, C.TRIGGER_SCHEMA)
    assert empty.height == 0


# ---------------------------------------------------------------------------
# build_grid
# ---------------------------------------------------------------------------


def test_no_triggers_base_grid_is_60s_and_weight_one():
    # kickoff 10000, end 13000, start_before 600 -> instants 9400 + 60k, k = 0..59.
    out = grid.build_grid(_tokens([("tA", M)]), _matches([_match()]), _triggers([]), start_before_s=600)
    C.check_schema(out, C.GRID_SCHEMA)
    expected = list(range(9_400, 13_000, 60))
    assert len(expected) == 60
    rows = out.sort("ts_s")
    assert rows["ts_s"].to_list() == expected
    assert set(rows["step_s"].to_list()) == {60}
    assert set(rows["weight"].to_list()) == {1.0}
    assert not any(rows["dense"].to_list())
    assert set(rows["trigger_kind"].to_list()) == {None}
    assert rows["phase"].to_list() == ["pre_match"] * 10 + ["in_play"] * 50
    assert set(rows["month"].to_list()) == {"2026-02"}
    assert rows["match_key"].to_list() == [M] * 60


def test_single_trigger_hand_computed_steps():
    # Trigger at 10030 (price_move).
    #  * 10000 and earlier: no trigger in [t-60,t) or [t-300,t-60) -> 60 s steps:
    #    9400 ... 10000 (11 instants); 10000 + 60 = 10060.
    #  * 10060 .. 10090: fine window [t-60,t) contains 10030 -> 1 s steps (31 instants).
    #  * 10091: fine window [10031,10091) is empty; coarse [9791,10031) holds 10030 -> 5 s
    #    steps from 10091 while t-60 > 10030 and t-300 <= 10030, i.e. t in [10091, 10330]:
    #    10091, 10096, ..., 10326 (48 instants); 10331 is past the coarse window.
    #  * 10331 onward: 60 s steps (45 instants up to 12971); last step ends at 13031.
    trig = _triggers([(M, 10_030, "price_move")])
    out = grid.build_grid(_tokens([("tA", M)]), _matches([_match()]), trig, start_before_s=600)
    C.check_schema(out, C.GRID_SCHEMA)
    got = _rows_for(out, "tA")
    expected_ts = list(range(9_400, 10_001, 60)) + list(range(10_060, 10_091)) + list(range(10_091, 10_327, 5)) + list(range(10_331, 13_000, 60))
    expected_steps = [60] * 11 + [1] * 31 + [5] * 48 + [60] * 45
    assert [r[0] for r in got] == expected_ts
    assert [r[1] for r in got] == expected_steps
    # trigger_kind: null on 60-s rows; latest trigger kind on dense rows.
    for ts, step, kind in got:
        if step == 60:
            assert kind is None
        else:
            assert kind == "price_move"
    dense_rows = out.filter(pl.col("step_s") < 60)
    assert dense_rows.height == 79
    assert set(dense_rows["dense"].to_list()) == {True}
    # weight conservation: sum of step/60 = (13031 - 9400)/60, i.e. within one base step of (end - t0)/60.
    total = out.filter(pl.col("token_key") == "tA")["weight"].sum()
    assert total == pytest.approx(3_631 / 60)
    assert abs(total - (13_000 - 9_400) / 60) < 1.0


def test_no_trigger_weight_conservation_exact():
    out = grid.build_grid(_tokens([("tA", M)]), _matches([_match()]), _triggers([]), start_before_s=600)
    assert out["weight"].sum() == pytest.approx((13_000 - 9_400) / 60)


def test_overlapping_triggers_match_oracle_and_do_not_duplicate_instants():
    trig_rows = [
        (M, 10_030, "price_move"),
        (M, 10_040, "goal"),
        (M, 10_040, "price_move"),   # same ts, second kind: governed by the later (ts, kind) pair
        (M, 10_200, "price_move"),
        (M, 10_205, "red_card"),
        (M, 10_900, "price_move"),
        (M, 11_500, "goal"),
    ]
    out = grid.build_grid(_tokens([("tA", M)]), _matches([_match()]), _triggers(trig_rows), start_before_s=600)
    C.check_schema(out, C.GRID_SCHEMA)
    got = _rows_for(out, "tA")
    ts = [r[0] for r in got]
    assert all(b > a for a, b in zip(ts, ts[1:])), "instants must be strictly increasing (no duplicates)"
    oracle = _oracle(9_400, 13_000, [(t, k) for _, t, k in trig_rows])
    assert got == oracle


def test_trigger_kind_is_latest_trigger_before_instant():
    # Kickoff trigger at 10000 (kind kickoff): instant 10060 has the trigger inside its fine window.
    matches = _matches([_match()])
    trig = grid.kickoff_triggers(matches)
    out = grid.build_grid(_tokens([("tA", M)]), matches, trig, start_before_s=600)
    rows = {r[0]: r for r in _rows_for(out, "tA")}
    assert rows[10_000] == (10_000, 60, None)
    assert rows[10_060] == (10_060, 1, "kickoff")
    assert rows[10_061] == (10_061, 5, "kickoff")
    assert rows[10_061][1] == 5
    phases = out.filter(pl.col("token_key") == "tA").sort("ts_s")
    assert phases.filter(pl.col("ts_s") == 9_940)["phase"].to_list() == ["pre_match"]
    assert phases.filter(pl.col("ts_s") == 10_000)["phase"].to_list() == ["in_play"]


def test_triggers_of_another_match_do_not_affect_this_match():
    other = _match(OTHER, 50_000, 53_000)
    matches = _matches([_match(), other])
    tokens = _tokens([("tA", M), ("tO", OTHER)])
    base = grid.build_grid(_tokens([("tA", M)]), _matches([_match()]), _triggers([]), start_before_s=600)
    with_other = grid.build_grid(tokens, matches, _triggers([(OTHER, 50_030, "price_move")]), start_before_s=600)
    m_rows = with_other.filter(pl.col("match_key") == M).select(base.columns)
    assert m_rows.equals(base)
    # the other match is affected only by its own trigger
    o_steps = with_other.filter(pl.col("token_key") == "tO")["step_s"].to_list()
    assert 1 in o_steps and 5 in o_steps


def test_dense_false_ignores_triggers():
    trig = _triggers([(M, 10_030, "price_move")])
    out = grid.build_grid(_tokens([("tA", M)]), _matches([_match()]), trig, dense=False, start_before_s=600)
    assert _rows_for(out, "tA") == [(t, 60, None) for t in range(9_400, 13_000, 60)]
    assert not any(out["dense"].to_list())
    assert out["weight"].sum() == pytest.approx((13_000 - 9_400) / 60)


def test_every_token_of_a_match_gets_identical_instants():
    tokens = _tokens([("tA", M), ("tB", M), ("tC", M)])
    trig = _triggers([(M, 10_030, "price_move"), (M, 11_000, "goal")])
    out = grid.build_grid(tokens, _matches([_match()]), trig, start_before_s=600)
    a = _rows_for(out, "tA")
    assert a == _rows_for(out, "tB") == _rows_for(out, "tC")
    assert a == _oracle(9_400, 13_000, [(10_030, "price_move"), (11_000, "goal")])


def test_matches_without_observed_lifecycle_are_excluded():
    matches = _matches(
        [
            _match(M, 10_000, 13_000, "observed"),
            _match("m-unknown", None, None, "unknown"),
            _match("m-noend", 20_000, None, "observed"),
            _match("m-status", 30_000, 33_000, "unknown"),
        ]
    )
    tokens = _tokens([(f"t-{k}", k) for k in ("m-a", "m-unknown", "m-noend", "m-status")])
    out = grid.build_grid(tokens, matches, _triggers([]), start_before_s=600)
    C.check_schema(out, C.GRID_SCHEMA)
    assert set(out["match_key"].to_list()) == {M}


def test_no_observed_matches_gives_empty_schema_frame():
    matches = _matches([_match("m-unknown", None, None, "unknown")])
    out = grid.build_grid(_tokens([("t", "m-unknown")]), matches, _triggers([]))
    C.check_schema(out, C.GRID_SCHEMA)
    assert out.height == 0


def test_price_move_trigger_feeds_grid_on_fixture_match():
    # End-to-end on the fixture's c_home YES: the 0.15 jump at K1+1210 must open a
    # 1-s window for the instants that follow it, and the kind must be price_move.
    K1 = S.K1
    tape = S.tape_events()
    spine = pl.DataFrame(
        {
            "role": tape["role"],
            "token_key": [C.token_key(c, s) for c, s in zip(tape["condition_id"].to_list(), tape["token_symbol"].to_list())],
            "match_key": tape["match_key"],
            "ts_s": tape["timestamp"],
            "log_index": tape["log_index"],
            "price": tape["exec_price"],
        }
    )
    trig = grid.price_move_triggers(spine)
    assert trig["trigger_ts_s"].to_list() == [K1 + 1_100, K1 + 1_210, K1 + 1_260]
    token = C.token_key("c_home", "YES")
    matches = _matches([_match(S.M1, K1, K1 + 6300)])
    out = grid.build_grid(_tokens([(token, S.M1)]), matches, trig, start_before_s=600)
    got = _rows_for(out, token)
    trig_pairs = [(K1 + 1_100, "price_move"), (K1 + 1_210, "price_move"), (K1 + 1_260, "price_move")]
    assert got == _oracle(K1 - 600, K1 + 6300, trig_pairs)
    # Dense rows are all governed by a price_move trigger; 1-s steps exist after the jump.
    assert {kind for _, step, kind in got if step < 60} == {"price_move"}
    assert any(step == 1 and K1 + 1_210 < ts <= K1 + 1_270 for ts, step, _ in got)


def test_brute_force_oracle_multi_match_random_triggers():
    # Deterministic literal trigger set over two matches, compared instant by instant.
    m1_trig = [(10_010, "goal"), (10_010, "price_move"), (10_400, "var"), (10_455, "price_move"), (11_200, "red_card")]
    m2_trig = [(20_300, "price_move"), (20_301, "goal"), (20_900, "kickoff")]
    matches = _matches([_match(M, 10_000, 12_000), _match(OTHER, 20_000, 22_000)])
    tokens = _tokens([("tA", M), ("tO", OTHER)])
    trig = _triggers([(M, t, k) for t, k in m1_trig] + [(OTHER, t, k) for t, k in m2_trig])
    out = grid.build_grid(tokens, matches, trig, start_before_s=600)
    C.check_schema(out, C.GRID_SCHEMA)
    assert _rows_for(out, "tA") == _oracle(9_400, 12_000, m1_trig)
    assert _rows_for(out, "tO") == _oracle(19_400, 22_000, m2_trig)


def test_grid_output_sorted_and_unique_per_token_instant():
    trig = _triggers([(M, 10_030, "price_move")])
    out = grid.build_grid(_tokens([("tB", M), ("tA", M)]), _matches([_match()]), trig, start_before_s=600)
    keys = list(zip(out["match_key"].to_list(), out["token_key"].to_list(), out["ts_s"].to_list()))
    assert keys == sorted(keys)
    assert len(set(keys)) == len(keys)
