"""Known-answer and point-in-time tests for the B2 skill model (``edge/skill.py``).

All data is built inline and synthetic; nothing touches var/ or the sibling repository.
"""

from __future__ import annotations

from datetime import datetime, timezone

import polars as pl
from polars.testing import assert_frame_equal
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import harness as H
from backend.data.copy_trade.edge import skill as S

START_MAR = int(datetime(2026, 3, 1, tzinfo=timezone.utc).timestamp())
START_FEB = int(datetime(2026, 2, 1, tzinfo=timezone.utc).timestamp())
START_APR = int(datetime(2026, 4, 1, tzinfo=timezone.utc).timestamp())


# ---------------------------------------------------------------------------
# frame builders
# ---------------------------------------------------------------------------


def _spine(rows: list[dict]) -> pl.DataFrame:
    recs = []
    for i, r in enumerate(rows):
        recs.append(
            {
                "wallet": r["wallet"],
                "role": r.get("role", "taker"),
                "side": r["side"],
                "condition_id": r["condition_id"],
                "token_symbol": r["token_symbol"],
                "token_key": C.token_key(r["condition_id"], r["token_symbol"]),
                "match_key": r.get("match_key", "m0"),
                "leg": "home",
                "league": "epl",
                "ts_s": r["ts_s"],
                "log_index": i,
                "tx_fingerprint": i,
                "price": r.get("price", 0.5),
                "shares": r.get("shares", 10.0),
                "usd": r.get("usd", 5.0),
                "y": None,
                "month": "2026-02",
            }
        )
    return pl.DataFrame(recs, schema=C.SPINE_SCHEMA)


def _tokens(rows: list[dict]) -> pl.DataFrame:
    recs = []
    for r in rows:
        recs.append(
            {
                "token_key": C.token_key(r["condition_id"], r["token_symbol"]),
                "condition_id": r["condition_id"],
                "token_symbol": r["token_symbol"],
                "match_key": r.get("match_key", "m0"),
                "leg": "home",
                "league": "epl",
                "y": r["y"],
                "resolved": r["y"] is not None,
                "resolved_ts_s": r.get("resolved_ts_s"),
            }
        )
    return pl.DataFrame(recs, schema=C.TOKENS_SCHEMA)


def _lots(rows: list[dict]) -> pl.DataFrame:
    """LOTS_SCHEMA frame; each dict: wallet, match_key, fe, resolved, ts (opt), y (opt)."""

    recs = []
    for i, r in enumerate(rows):
        y = r.get("y", 1.0)
        price = r.get("price", 0.5)
        recs.append(
            {
                "wallet": r["wallet"],
                "token_key": r.get("token_key", "c:YES"),
                "match_key": r["match_key"],
                "ts_s": r.get("ts", START_MAR - 10_000 + i),
                "price": price,
                "usd": 5.0,
                "y": y,
                "resolved_ts_s": r.get("resolved"),
                "edge": None if y is None else y - price,
                "follower_edge": r.get("fe"),
            }
        )
    return pl.DataFrame(recs, schema=C.LOTS_SCHEMA)


def _series_lots(wallet: str, fes: list[float], *, prefix: str, resolved: int) -> list[dict]:
    return [
        {"wallet": wallet, "match_key": f"{prefix}{i}", "fe": fe, "resolved": resolved}
        for i, fe in enumerate(fes)
    ]


def _skill_rows(frame: pl.DataFrame) -> dict[str, dict]:
    return {row["wallet"]: row for row in frame.iter_rows(named=True)}


# ---------------------------------------------------------------------------
# lots
# ---------------------------------------------------------------------------


def test_wallet_lots_taker_buys_joined_to_settlement():
    spine = _spine(
        [
            {"wallet": "w", "side": "BUY", "condition_id": "c1", "token_symbol": "YES", "ts_s": 100, "price": 0.4, "match_key": "m1"},
            {"wallet": "w", "side": "SELL", "condition_id": "c1", "token_symbol": "YES", "ts_s": 110, "price": 0.45, "match_key": "m1"},
            {"wallet": "w", "role": "maker", "side": "BUY", "condition_id": "c1", "token_symbol": "YES", "ts_s": 120, "price": 0.41, "match_key": "m1"},
            {"wallet": "w", "side": "BUY", "condition_id": "c2", "token_symbol": "NO", "ts_s": 130, "price": 0.3, "match_key": "m2"},
        ]
    )
    tokens = _tokens(
        [
            {"condition_id": "c1", "token_symbol": "YES", "y": 1.0, "resolved_ts_s": 500, "match_key": "m1"},
            {"condition_id": "c2", "token_symbol": "NO", "y": None, "match_key": "m2"},
        ]
    )
    lots = S.wallet_lots(spine, tokens)
    C.check_schema(lots, C.LOTS_SCHEMA)
    assert lots.height == 2
    rows = lots.sort("ts_s").to_dicts()
    assert rows[0]["ts_s"] == 100 and rows[0]["y"] == 1.0
    assert rows[0]["edge"] == pytest.approx(0.6)               # 1.0 - 0.4
    assert rows[0]["resolved_ts_s"] == 500
    assert rows[0]["follower_edge"] is None
    assert rows[1]["ts_s"] == 130 and rows[1]["y"] is None
    assert rows[1]["edge"] is None and rows[1]["resolved_ts_s"] is None


def test_attach_follower_edge_uses_primary_delay_and_rejects_duplicates():
    spine = _spine(
        [
            {"wallet": "w", "side": "BUY", "condition_id": "c1", "token_symbol": "YES", "ts_s": 100, "price": 0.4, "match_key": "m1"},
            {"wallet": "w", "side": "BUY", "condition_id": "c2", "token_symbol": "NO", "ts_s": 130, "price": 0.3, "match_key": "m2"},
        ]
    )
    tokens = _tokens(
        [
            {"condition_id": "c1", "token_symbol": "YES", "y": 1.0, "resolved_ts_s": 500, "match_key": "m1"},
            {"condition_id": "c2", "token_symbol": "NO", "y": 0.0, "resolved_ts_s": 600, "match_key": "m2"},
        ]
    )
    lots = S.wallet_lots(spine, tokens)

    def edge(token_key, ts, delay, value):
        return {
            "token_key": token_key, "match_key": "m", "ts_s": ts, "delay_s": delay,
            "exec_ts_s": ts + delay, "a": 0.4, "exec_source": "book", "fill_frac": 1.0,
            "fee_rate": 0.0, "fee": 0.0, "y": 1.0, "edge_settle": value, "m_15m": None,
            "edge_15m": None, "m_kickoff": None, "edge_kickoff": None, "null_reason": None,
        }

    edge_rows = pl.DataFrame(
        [
            edge("c1:YES", 100, C.DELAY_PRIMARY_S, 0.55),
            edge("c1:YES", 100, C.DELAY_SENSITIVITY_S[0], 0.9),   # sensitivity delay: ignored
            edge("c2:NO", 130, C.DELAY_PRIMARY_S, None),          # not executable -> null
        ],
        schema=C.EDGE_ROW_SCHEMA,
    )
    out = S.attach_follower_edge(lots, edge_rows)
    C.check_schema(out, C.LOTS_SCHEMA)
    got = {r["ts_s"]: r["follower_edge"] for r in out.to_dicts()}
    assert got[100] == pytest.approx(0.55)
    assert got[130] is None

    dup = pl.concat([edge_rows.filter(pl.col("ts_s") == 100), edge_rows.filter(pl.col("ts_s") == 100)])
    with pytest.raises(ValueError, match="not unique"):
        S.attach_follower_edge(lots, dup)


# ---------------------------------------------------------------------------
# bidirectionality
# ---------------------------------------------------------------------------


def test_bidir_shares_known_answer_and_cutoff():
    before = 1_000
    spine = _spine(
        [
            # c1: BUY and SELL of YES -> bidirectional, 10 + 10 = 20 USD
            {"wallet": "W", "side": "BUY", "condition_id": "c1", "token_symbol": "YES", "ts_s": 100, "usd": 10.0},
            {"wallet": "W", "side": "SELL", "condition_id": "c1", "token_symbol": "YES", "ts_s": 200, "usd": 10.0},
            # c2: one-directional, 30 USD
            {"wallet": "W", "side": "BUY", "condition_id": "c2", "token_symbol": "YES", "ts_s": 300, "usd": 30.0},
            # c3: BUYs of both YES and NO -> bidirectional, 5 + 5 = 10 USD
            {"wallet": "W", "side": "BUY", "condition_id": "c3", "token_symbol": "YES", "ts_s": 400, "usd": 5.0},
            {"wallet": "W", "side": "BUY", "condition_id": "c3", "token_symbol": "NO", "ts_s": 410, "usd": 5.0},
            # after the cutoff: ignored
            {"wallet": "W", "side": "SELL", "condition_id": "c2", "token_symbol": "YES", "ts_s": 5_000, "usd": 100.0},
            # one-directional wallet
            {"wallet": "V", "side": "BUY", "condition_id": "c2", "token_symbol": "YES", "ts_s": 50, "usd": 10.0},
            # wallet whose only fills are after the cutoff: absent
            {"wallet": "U", "side": "BUY", "condition_id": "c1", "token_symbol": "YES", "ts_s": 2_000, "usd": 10.0},
        ]
    )
    out = S.bidir_shares(spine, before_ts_s=before)
    assert out.schema == {"wallet": pl.Utf8, "bidir_share": pl.Float64}
    shares = {r["wallet"]: r["bidir_share"] for r in out.to_dicts()}
    assert set(shares) == {"W", "V"}
    assert shares["W"] == pytest.approx(30.0 / 60.0)   # (20 + 10) / (20 + 30 + 10)
    assert shares["V"] == pytest.approx(0.0)


def test_bidir_share_is_null_when_no_usd():
    spine = _spine([{"wallet": "Z", "side": "BUY", "condition_id": "c1", "token_symbol": "YES", "ts_s": 1, "usd": 0.0}])
    out = S.bidir_shares(spine, before_ts_s=10)
    assert out.to_dicts() == [{"wallet": "Z", "bidir_share": None}]


# ---------------------------------------------------------------------------
# monthly skill set
# ---------------------------------------------------------------------------


def test_skill_month_point_in_time_uses_strictly_earlier_resolution():
    lots = _lots(
        _series_lots("P", [0.1, 0.1, 0.1], prefix="a", resolved=START_MAR - 60)
        + [
            {"wallet": "P", "match_key": "edge_eq", "fe": 0.1, "resolved": START_MAR},       # not strictly before
            {"wallet": "P", "match_key": "later", "fe": 5.0, "resolved": START_MAR + 3600},   # future
            {"wallet": "P", "match_key": "unres", "fe": 5.0, "resolved": None, "y": None},    # unresolved
        ]
    )
    out = S.skill_month("2026-03", lots, _empty_bidir(), cut=0.25)
    C.check_schema(out, C.SKILL_SCHEMA)
    row = _skill_rows(out)["P"]
    assert row["n_lots"] == 3
    assert row["follower_edge"] == pytest.approx(0.1)
    assert row["mean_edge"] == pytest.approx(0.5)  # y=1, price 0.5 -> edge 0.5 on every lot


def test_skill_month_consistent_winner_skilled_noise_not():
    win = [0.25 if i % 2 else 0.15 for i in range(30)]    # mean 0.2, all positive
    noise = [0.3 if i % 2 else -0.3 for i in range(30)]   # mean 0
    lots = _lots(
        _series_lots("W", win, prefix="w", resolved=START_MAR - 60)
        + _series_lots("N", noise, prefix="n", resolved=START_MAR - 60)
    )
    bidir = pl.DataFrame({"wallet": ["W", "N"], "bidir_share": [0.0, 0.0]}, schema=_bidir_schema())
    out = S.skill_month("2026-03", lots, bidir, cut=0.25)
    C.check_schema(out, C.SKILL_SCHEMA)
    rows = _skill_rows(out)
    w, n = rows["W"], rows["N"]
    assert w["follower_edge"] == pytest.approx(0.2)
    assert w["p_value"] < 0.01
    assert w["q_value"] <= C.FDR_LEVEL
    assert w["skilled"] is True
    assert 0.0 < w["follower_edge_shrunk"] <= 0.2
    assert w["weight"] == pytest.approx(w["follower_edge_shrunk"])
    assert n["follower_edge"] == pytest.approx(0.0, abs=1e-12)
    assert n["skilled"] is False
    assert n["weight"] == 0.0
    assert n["p_value"] > 0.2


def test_bidirectional_wallet_excluded_and_missing_share_is_not_excluded():
    win = [0.25 if i % 2 else 0.15 for i in range(30)]
    lots = _lots(
        _series_lots("B", win, prefix="b", resolved=START_MAR - 60)
        + _series_lots("M", win, prefix="m", resolved=START_MAR - 60)   # absent from bidir
    )
    bidir = pl.DataFrame({"wallet": ["B"], "bidir_share": [1.0]}, schema=_bidir_schema())
    out = S.skill_month("2026-03", lots, bidir, cut=0.25)
    rows = _skill_rows(out)
    b = rows["B"]
    assert b["bidir_share"] == pytest.approx(1.0)
    assert b["excluded_bidir"] is True
    assert b["skilled"] is False
    assert b["weight"] == 0.0
    assert b["p_value"] is None and b["q_value"] is None and b["follower_edge_shrunk"] is None
    m = rows["M"]
    assert m["bidir_share"] is None           # missing stays null in the output ...
    assert m["excluded_bidir"] is False       # ... and is treated as 0 for the exclusion
    assert m["skilled"] is True


def test_excluded_at_exactly_cut_is_kept():
    win = [0.25 if i % 2 else 0.15 for i in range(10)]
    lots = _lots(_series_lots("E", win, prefix="e", resolved=START_MAR - 60))
    bidir = pl.DataFrame({"wallet": ["E"], "bidir_share": [0.25]}, schema=_bidir_schema())
    row = _skill_rows(S.skill_month("2026-03", lots, bidir, cut=0.25))["E"]
    assert row["excluded_bidir"] is False     # rule is share > cut


def test_empty_lots_give_empty_skill_frame():
    lots = _lots([{"wallet": "X", "match_key": "x", "fe": 0.1, "resolved": START_MAR + 1}])
    out = S.skill_month("2026-03", lots, _empty_bidir(), cut=0.25)
    assert out.height == 0
    C.check_schema(out, C.SKILL_SCHEMA)


def test_shrinkage_pulls_two_lot_wallet_closer_to_zero_than_long_history():
    small = _series_lots("A", [0.0, 0.2], prefix="a", resolved=START_MAR - 60)          # mean 0.1, var 0.02
    big_fes = [0.0 if i % 2 else 0.2 for i in range(200)]                               # mean 0.1
    big = _series_lots("B", big_fes, prefix="b", resolved=START_MAR - 60)
    out = S.skill_month("2026-03", _lots(small + big), _empty_bidir(), cut=0.25)
    rows = _skill_rows(out)
    a, b = rows["A"], rows["B"]
    assert a["n_lots"] == 2 and b["n_lots"] == 200
    assert a["follower_edge"] == pytest.approx(0.1) and b["follower_edge"] == pytest.approx(0.1)
    # Method of moments: s2_A = 0.02/2 = 0.01, s2_B = (2/199)/200; tau2 = (0 + (0.01 - s2_B)) / 2.
    s2_b = (2.0 / 199.0) / 200.0
    tau2 = (0.0 + (0.01 - s2_b)) / 2.0
    assert a["follower_edge_shrunk"] == pytest.approx(0.1 * tau2 / (tau2 + 0.01), rel=1e-9)
    assert b["follower_edge_shrunk"] == pytest.approx(0.1 * tau2 / (tau2 + s2_b), rel=1e-9)
    assert 0.0 < a["follower_edge_shrunk"] < b["follower_edge_shrunk"] < 0.1


def test_bh_known_answer():
    # m = 4; sorted p = .01, .03, .04, .20 -> raw q = .04, .04, .0533.., .20
    # step-up minimum from the top: q = [.04, .0533.., .0533.., .20] in original order
    q = H.bh_fdr([0.01, 0.04, 0.03, 0.2])["q_values"]
    assert q == pytest.approx([0.04, 0.16 / 3.0, 0.16 / 3.0, 0.2])


def test_skill_q_values_are_bh_of_reported_p_values():
    lots = _lots(
        _series_lots("W", [0.25 if i % 2 else 0.15 for i in range(30)], prefix="w", resolved=START_MAR - 60)
        + _series_lots("N", [0.3 if i % 2 else -0.3 for i in range(30)], prefix="n", resolved=START_MAR - 60)
        + _series_lots("K", [0.1, 0.1], prefix="k", resolved=START_MAR - 60)
    )
    out = S.skill_month("2026-03", lots, _empty_bidir(), cut=0.25)
    p = [r["p_value"] for r in out.sort("wallet").to_dicts()]
    q = [r["q_value"] for r in out.sort("wallet").to_dicts()]
    assert all(x is not None for x in p)
    assert q == pytest.approx(H.bh_fdr(p)["q_values"])


def test_results_independent_of_input_row_order():
    lots = _lots(
        _series_lots("W", [0.25 if i % 2 else 0.15 for i in range(30)], prefix="w", resolved=START_MAR - 60)
        + _series_lots("N", [0.3 if i % 2 else -0.3 for i in range(30)], prefix="n", resolved=START_MAR - 60)
        + _series_lots("K", [0.05, 0.1, 0.2], prefix="k", resolved=START_MAR - 60)
    )
    bidir = pl.DataFrame({"wallet": ["W", "K"], "bidir_share": [0.1, 0.3]}, schema=_bidir_schema())
    a = S.skill_month("2026-03", lots, bidir, cut=0.25)
    b = S.skill_month(
        "2026-03",
        lots.sample(fraction=1.0, shuffle=True, seed=7),
        bidir.sample(fraction=1.0, shuffle=True, seed=3),
        cut=0.25,
    )
    assert_frame_equal(a, b)


# ---------------------------------------------------------------------------
# cut choice
# ---------------------------------------------------------------------------


def _history(picks: dict[str, float], *, extra: list[tuple[str, float, float]] | None = None) -> pl.DataFrame:
    """One row per (month, grid cut); the picked cut has oos 0.1, the others 0.0."""

    rows = []
    for month, pick in picks.items():
        for g in C.BIDIR_CUT_GRID:
            rows.append((month, float(g), 0.1 if float(g) == pick else 0.0))
    rows.extend(extra or [])
    return pl.DataFrame(rows, schema={"month": pl.Utf8, "cut": pl.Float64, "oos_follower_edge": pl.Float64}, orient="row")


def test_choose_cut_default_before_burnin():
    hist = _history({"2026-01": 0.10, "2026-02": 0.50})   # only two months
    assert S.choose_cut("2026-03", hist) == C.BIDIR_CUT_DEFAULT
    assert S.choose_cut("2026-01", hist) == C.BIDIR_CUT_DEFAULT


def test_choose_cut_mode_of_last_three_and_ignores_later_rows():
    hist = _history({"2026-01": 0.25, "2026-02": 0.25, "2026-03": 0.25, "2026-04": 0.10, "2026-05": 0.50, "2026-06": 0.50})
    # last three picks before 2026-07: 0.10, 0.50, 0.50 -> mode 0.50 (full-history mode would be 0.25)
    assert S.choose_cut("2026-07", hist) == pytest.approx(0.50)
    # for 2026-04 only three months (01-03) are in scope, all 0.25
    assert S.choose_cut("2026-04", hist) == pytest.approx(0.25)
    # later rows must not change an earlier decision
    assert S.choose_cut("2026-03", hist) == C.BIDIR_CUT_DEFAULT


def test_choose_cut_ties_go_to_most_recent_pick():
    hist = _history({"2026-01": 0.10, "2026-02": 0.25, "2026-03": 0.50})
    assert S.choose_cut("2026-04", hist) == pytest.approx(0.50)


def test_choose_cut_tie_within_month_prefers_default_then_smaller():
    # default 0.25 tied with 0.50 -> default
    tied_default = pl.DataFrame(
        [("2026-01", 0.10, 0.0), ("2026-01", 0.25, 0.2), ("2026-01", 0.50, 0.2)],
        schema={"month": pl.Utf8, "cut": pl.Float64, "oos_follower_edge": pl.Float64}, orient="row",
    )
    assert S.choose_cut("2026-02", tied_default, burnin_months=1) == pytest.approx(0.25)
    # 0.10 tied with 0.50, default not tied -> smaller cut
    tied_small = pl.DataFrame(
        [("2026-01", 0.10, 0.2), ("2026-01", 0.25, 0.0), ("2026-01", 0.50, 0.2)],
        schema={"month": pl.Utf8, "cut": pl.Float64, "oos_follower_edge": pl.Float64}, orient="row",
    )
    assert S.choose_cut("2026-02", tied_small, burnin_months=1) == pytest.approx(0.10)


def test_choose_cut_null_oos_is_not_a_pick():
    hist = pl.DataFrame(
        [("2026-01", 0.10, None), ("2026-01", 0.25, None), ("2026-01", 0.50, None)],
        schema={"month": pl.Utf8, "cut": pl.Float64, "oos_follower_edge": pl.Float64}, orient="row",
    )
    assert S.choose_cut("2026-02", hist, burnin_months=1) == C.BIDIR_CUT_DEFAULT


# ---------------------------------------------------------------------------
# full build
# ---------------------------------------------------------------------------


def test_build_skill_default_cut_before_burnin_and_point_in_time():
    lots = _lots(
        _series_lots("W", [0.25 if i % 2 else 0.15 for i in range(30)], prefix="w", resolved=START_FEB - 60)
        + _series_lots("N", [0.3 if i % 2 else -0.3 for i in range(30)], prefix="n", resolved=START_FEB - 60)
    )
    spine = _spine([{"wallet": "W", "side": "BUY", "condition_id": "c1", "token_symbol": "YES", "ts_s": 10}])
    months = ["2026-01", "2026-02", "2026-03", "2026-04"]
    out = S.build_skill(lots, spine, months)
    C.check_schema(out, C.SKILL_SCHEMA)
    # first three months are before burn-in -> default cut
    for month in ("2026-01", "2026-02", "2026-03"):
        cuts = set(out.filter(pl.col("month") == month)["bidir_cut"].to_list())
        assert cuts <= {C.BIDIR_CUT_DEFAULT}
    assert set(out["bidir_cut"].to_list()) <= set(C.BIDIR_CUT_GRID)
    # 2026-02 uses only lots resolved before 2026-02 start
    feb = _skill_rows(out.filter(pl.col("month") == "2026-02"))
    assert feb["W"]["n_lots"] == 30 and feb["W"]["skilled"] is True


def test_build_skill_ignores_lots_resolved_after_the_month_start():
    base = _series_lots("W", [0.25 if i % 2 else 0.15 for i in range(30)], prefix="w", resolved=START_FEB - 60)
    late = [{"wallet": "W", "match_key": "late", "fe": 9.0, "resolved": START_FEB + 3600}]
    spine = _spine([{"wallet": "Q", "side": "BUY", "condition_id": "c1", "token_symbol": "YES", "ts_s": 10}])
    months = ["2026-01", "2026-02"]
    a = S.build_skill(_lots(base), spine, months)
    b = S.build_skill(_lots(base + late), spine, months)
    assert_frame_equal(
        a.filter(pl.col("month") == "2026-02"), b.filter(pl.col("month") == "2026-02")
    )


def test_build_skill_empty_months_gives_empty_frame():
    out = S.build_skill(_lots([]), _spine([]), [])
    assert out.height == 0
    C.check_schema(out, C.SKILL_SCHEMA)


def _bidir_schema() -> dict:
    return {"wallet": pl.Utf8, "bidir_share": pl.Float64}


def _empty_bidir() -> pl.DataFrame:
    return pl.DataFrame(schema=_bidir_schema())
