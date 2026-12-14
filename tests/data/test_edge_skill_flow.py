"""Tests for the L2 skilled-flow module (atom B5).

Known-answer numbers below are hand-computed from the scenario in
``_scenario``.  The randomized test uses an independent brute-force oracle
written here; it does not call the module under test.
"""

from __future__ import annotations

import math
import random
from datetime import datetime, timezone

import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import skill_flow as SF

T = int(datetime(2026, 2, 10, 12, 0, tzinfo=timezone.utc).timestamp())  # reference query time
TOK_A, TOK_B = "c1:YES", "c1:NO"
TOK_X = "c1x:YES"        # token with no fills
TOK_M2 = "c2:YES"        # token of a different match
M, M2, M3 = "m1", "m2", "m3"
W_WINDOWS = (60, 300, 1800)


def _month(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m")


def _frame(rows: list[dict], schema: dict[str, pl.DataType]) -> pl.DataFrame:
    return pl.DataFrame({k: [r.get(k) for r in rows] for k in schema}, schema=schema)


def _spine(rows: list[dict]) -> pl.DataFrame:
    full = []
    for r in rows:
        cid, sym = r["token_key"].split(":")
        d = dict(
            condition_id=cid, token_symbol=sym, leg="home", league="epl",
            log_index=0, tx_fingerprint=0, shares=r["usd"] / r["price"], y=None,
            month=_month(r["ts_s"]),
        )
        d.update(r)
        full.append(d)
    return _frame(full, C.SPINE_SCHEMA)


def _skill(rows: list[dict]) -> pl.DataFrame:
    return _frame(rows, C.SKILL_SCHEMA)


def _sk_row(month: str, wallet: str, skilled: bool, weight: float) -> dict:
    return dict(
        month=month, wallet=wallet, skilled=skilled, weight=weight,
        follower_edge_shrunk=weight if skilled else None,
    )


def _fill(wallet, token, match, ts, usd, *, role="taker", side="BUY", price=0.5) -> dict:
    return dict(
        wallet=wallet, role=role, side=side, token_key=token, match_key=match,
        ts_s=ts, price=price, usd=usd,
    )


def _queries(rows: list[tuple[str, str, int]]) -> pl.DataFrame:
    return pl.DataFrame(
        {"token_key": [r[0] for r in rows], "match_key": [r[1] for r in rows], "ts_s": [r[2] for r in rows]},
        schema={"token_key": pl.Utf8, "match_key": pl.Utf8, "ts_s": pl.Int64},
    )


def _scenario():
    """Hand-built spine, skill set and skilled buys around the reference time T.

    Offsets r below are relative to T.  Skill set for Feb: sA (w .5), sB (w .2),
    sD (w .1) skilled; sC and W not skilled in Feb.  W is skilled in January only.
    """

    f = lambda w, tok, m, r, usd, **kw: _fill(w, tok, m, T + r, usd, **kw)  # noqa: E731
    taker_buys = [
        f("sB", TOK_A, M, -900, 1000.0),   # outside 1800 window
        f("sA", TOK_A, M, -800, 3.0),      # lower boundary of 1800 window
        f("sA", TOK_A, M, 699, 7.0),       # outside 300 window
        f("sA", TOK_A, M, 700, 5.0),       # lower boundary of 300 window
        f("sB", TOK_A, M, 939, 20.0),      # outside 60 window
        f("sA", TOK_A, M, 940, 10.0),      # lower boundary of 60 window
        f("sB", TOK_A, M, 1000, 100.0),    # at t: never visible
        f("sD", TOK_B, M, -900, 2.0),      # outside 1800 window (rival)
        f("sB", TOK_B, M, -100, 8.0),
        f("sB", TOK_B, M, 990, 40.0),
        f("sB", TOK_B, M, 1000, 1000.0),   # at t
        f("sA", TOK_M2, M2, 990, 999.0),   # other match
        f("sC", TOK_A, M, 990, 50.0),      # not skilled in Feb
        f("W", TOK_A, M, 995, 30.0),       # skilled in Jan only
    ]
    spine_extra = [
        f("sA", TOK_A, M, 960, 40.0, side="SELL"),                 # skilled taker SELL: spine only
        f("sB", TOK_A, M, 500, 30.0, role="maker", side="SELL"),   # counted in maker share
        f("sA", TOK_A, M, -800, 10.0, role="maker", side="SELL"),  # lower boundary, counted
        f("sD", TOK_A, M, -801, 1000.0, role="maker", side="SELL"),  # outside window
        f("sB", TOK_A, M, 1000, 999.0, role="maker", side="SELL"),   # at t
        f("w_maker", TOK_A, M, 950, 500.0, role="maker", side="SELL"),  # not skilled
    ]
    spine = _spine(taker_buys + spine_extra)
    skill = _skill(
        [
            _sk_row("2026-02", "sA", True, 0.5),
            _sk_row("2026-02", "sB", True, 0.2),
            _sk_row("2026-02", "sD", True, 0.1),
            _sk_row("2026-02", "sC", False, 0.9),
            _sk_row("2026-02", "W", False, 0.9),
            _sk_row("2026-01", "W", True, 0.3),
        ]
    )
    return spine, skill


def _run(queries: pl.DataFrame, spine, skill) -> pl.DataFrame:
    skilled = SF.skilled_buys(spine, skill)
    return SF.skill_flow_features(queries, spine=spine, skill=skill, skilled=skilled)


def _row(out: pl.DataFrame, i: int = 0) -> dict:
    return out.row(i, named=True)


def _close(a, b, tol=1e-9):
    if b is None:
        assert a is None, f"expected null, got {a}"
    else:
        assert a is not None, f"expected {b}, got null"
        assert math.isclose(a, b, rel_tol=tol, abs_tol=tol), f"{a} != {b}"


# ---------------------------------------------------------------------------
# skilled_buys / triggers
# ---------------------------------------------------------------------------


def test_skilled_buys_keeps_only_skilled_taker_buys_with_month_join():
    spine = _spine(
        [
            _fill("sA", TOK_A, M, T + 1, 10.0),                              # kept
            _fill("sA", TOK_A, M, T + 2, 4.0, side="SELL"),                  # taker SELL: drop
            _fill("sA", TOK_A, M, T + 3, 6.0, role="maker"),                 # maker BUY: drop
            _fill("sC", TOK_A, M, T + 4, 9.0),                               # not skilled: drop
        ]
    )
    skill = _skill([_sk_row("2026-02", "sA", True, 0.5), _sk_row("2026-02", "sC", False, 0.9)])
    out = SF.skilled_buys(spine, skill)
    C.check_schema(out, C.SKILLED_BUYS_SCHEMA)
    assert out.height == 1
    r = _row(out)
    assert (r["wallet"], r["token_key"], r["match_key"], r["ts_s"]) == ("sA", TOK_A, M, T + 1)
    assert r["usd"] == 10.0 and r["weight"] == 0.5 and r["month"] == "2026-02"


def test_skilled_buys_month_specific_skilled_set():
    jan = int(datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc).timestamp())
    spine = _spine(
        [
            _fill("w", TOK_A, M, jan, 5.0),        # Jan fill: w has no Jan skill row
            _fill("w", TOK_A, M, T, 7.0),          # Feb fill: w skilled in Feb
        ]
    )
    skill = _skill([_sk_row("2026-02", "w", True, 0.4)])
    out = SF.skilled_buys(spine, skill)
    assert out.get_column("usd").to_list() == [7.0]


def test_skilled_buys_null_weight_raises():
    spine = _spine([_fill("sA", TOK_A, M, T, 1.0)])
    skill = _skill([_sk_row("2026-02", "sA", True, 0.5)]).with_columns(
        pl.lit(None, dtype=pl.Float64).alias("weight")
    )
    with pytest.raises(ValueError, match="null weight"):
        SF.skilled_buys(spine, skill)


def test_skilled_fill_triggers_dedup_per_match_and_ts():
    sb = _frame(
        [
            dict(wallet="sA", token_key=TOK_A, match_key=M, ts_s=T, price=0.5, usd=1.0, weight=0.5, month="2026-02"),
            dict(wallet="sB", token_key=TOK_B, match_key=M, ts_s=T, price=0.5, usd=2.0, weight=0.2, month="2026-02"),
            dict(wallet="sB", token_key=TOK_M2, match_key=M2, ts_s=T, price=0.5, usd=2.0, weight=0.2, month="2026-02"),
            dict(wallet="sA", token_key=TOK_A, match_key=M, ts_s=T + 5, price=0.5, usd=1.0, weight=0.5, month="2026-02"),
        ],
        C.SKILLED_BUYS_SCHEMA,
    )
    trig = SF.skilled_fill_triggers(sb)
    C.check_schema(trig, C.TRIGGER_SCHEMA)
    got = [tuple(r) for r in trig.rows()]
    assert got == [(M, T, "skilled_fill"), (M, T + 5, "skilled_fill"), (M2, T, "skilled_fill")]


def test_skilled_fill_triggers_empty():
    trig = SF.skilled_fill_triggers(C.empty_frame(C.SKILLED_BUYS_SCHEMA))
    C.check_schema(trig, C.TRIGGER_SCHEMA)
    assert trig.height == 0


# ---------------------------------------------------------------------------
# skill_flow_features: hand-computed known answers
# ---------------------------------------------------------------------------


def test_features_hand_computed_on_token_A_at_T_plus_1000():
    spine, skill = _scenario()
    out = _run(_queries([(TOK_A, M, T + 1000)]), spine, skill)
    C.check_schema(out, C.SKILL_FLOW_SCHEMA)
    r = _row(out)
    # Token A skilled buys in [t-w, t): 60s = 10 ; 300s = 20+5+10 ; 1800s = 3+7+5+20+10
    assert r["sk_buy_usd_60s"] == pytest.approx(10.0)
    assert r["sk_buy_usd_300s"] == pytest.approx(35.0)
    assert r["sk_buy_usd_1800s"] == pytest.approx(45.0)
    # Rivals (token B only, same match): 60s = 40 ; 300s = 40 ; 1800s = 8 + 40 (sD at -900 excluded)
    assert r["sk_rival_buy_usd_60s"] == pytest.approx(40.0)
    assert r["sk_rival_buy_usd_300s"] == pytest.approx(40.0)
    assert r["sk_rival_buy_usd_1800s"] == pytest.approx(48.0)
    # Distinct skilled wallets in match M over [-800, 1000): sA and sB
    assert r["sk_wallets_match_1800s"] == 2
    # Latest skilled buy strictly before t is at 940
    assert r["secs_since_sk_buy"] == pytest.approx(60.0)
    # Skilled-wallet spine rows on A in [-800, 1000): maker 10 + 30 = 40 ; total 3+10+7+5+20+10+30+40 = 125
    assert r["sk_maker_share_1800s"] == pytest.approx(40.0 / 125.0)
    # Weighted 300s: 5*0.5 + 20*0.2 + 10*0.5
    assert r["sk_weighted_buy_usd_300s"] == pytest.approx(11.5)


def test_features_token_B_rivals_exclude_own_token_and_maker_share_zero_is_real():
    spine, skill = _scenario()
    out = _run(_queries([(TOK_B, M, T + 1000)]), spine, skill)
    r = _row(out)
    assert r["sk_buy_usd_60s"] == pytest.approx(40.0)
    assert r["sk_buy_usd_1800s"] == pytest.approx(48.0)
    # Rivals on token A: 10 / 35 / 45
    assert r["sk_rival_buy_usd_60s"] == pytest.approx(10.0)
    assert r["sk_rival_buy_usd_300s"] == pytest.approx(35.0)
    assert r["sk_rival_buy_usd_1800s"] == pytest.approx(45.0)
    assert r["secs_since_sk_buy"] == pytest.approx(10.0)
    assert r["sk_weighted_buy_usd_300s"] == pytest.approx(8.0)
    # Skilled spine rows on B in window exist and are all takers: maker share is 0.0, not null
    assert r["sk_maker_share_1800s"] == 0.0


def test_features_token_with_no_fills_sums_zero_and_nulls_without_basis():
    spine, skill = _scenario()
    out = _run(_queries([(TOK_X, M, T + 1000)]), spine, skill)
    r = _row(out)
    for w in W_WINDOWS:
        assert r[f"sk_buy_usd_{w}s"] == 0.0
    # Rival is the whole match: A + B in each window
    assert r["sk_rival_buy_usd_60s"] == pytest.approx(50.0)
    assert r["sk_rival_buy_usd_300s"] == pytest.approx(75.0)
    assert r["sk_rival_buy_usd_1800s"] == pytest.approx(93.0)
    assert r["sk_wallets_match_1800s"] == 2
    assert r["secs_since_sk_buy"] is None
    assert r["sk_maker_share_1800s"] is None
    assert r["sk_weighted_buy_usd_300s"] == 0.0


def test_strictness_fill_at_query_time_is_invisible():
    spine, skill = _scenario()
    # At t = T+940 the sA buy at 940 must not count.
    out = _run(_queries([(TOK_A, M, T + 940)]), spine, skill)
    r = _row(out)
    assert r["sk_buy_usd_60s"] == pytest.approx(20.0)   # only sB at 939 in [880, 940)
    assert r["secs_since_sk_buy"] == pytest.approx(1.0)  # latest strictly before 940 is 939


def test_distinct_wallets_count_once_and_respect_boundaries():
    spine = _spine(
        [
            _fill("w1", TOK_A, M3, T - 1800, 1.0),   # lower boundary: counted
            _fill("w1", TOK_A, M3, T - 5, 1.0),      # same wallet again: still one
            _fill("w2", TOK_A, M3, T - 1801, 1.0),   # just outside: not counted
            _fill("w3", TOK_B, M3, T - 1, 1.0),      # counted
            _fill("w3", TOK_B, M3, T, 1.0),          # at t: invisible
        ]
    )
    skill = _skill([_sk_row("2026-02", w, True, 0.1) for w in ("w1", "w2", "w3")])
    out = _run(_queries([(TOK_X, M3, T)]), spine, skill)
    assert _row(out)["sk_wallets_match_1800s"] == 2


def test_distinct_wallets_rebuy_after_window_still_counted_once():
    spine = _spine(
        [
            _fill("w1", TOK_A, M3, T - 1900, 1.0),   # outside
            _fill("w1", TOK_A, M3, T - 1000, 1.0),   # inside
            _fill("w1", TOK_A, M3, T - 10, 1.0),     # inside
        ]
    )
    skill = _skill([_sk_row("2026-02", "w1", True, 0.1)])
    out = _run(_queries([(TOK_A, M3, T), (TOK_A, M3, T - 1000 + 1801)]), spine, skill)
    assert out.get_column("sk_wallets_match_1800s").to_list() == [1, 1]


def test_maker_share_null_when_no_skilled_spine_rows():
    spine = _spine([_fill("sC", TOK_A, M, T - 10, 5.0)])  # sC not skilled
    skill = _skill([_sk_row("2026-02", "sC", False, 0.9)])
    out = _run(_queries([(TOK_A, M, T)]), spine, skill)
    assert _row(out)["sk_maker_share_1800s"] is None


def test_month_specific_skilled_sets_in_features():
    """W is skilled in January only; sA is skilled in February only."""

    jan_end = int(datetime(2026, 1, 31, 23, 50, tzinfo=timezone.utc).timestamp())
    feb_start = int(datetime(2026, 2, 1, 0, 0, tzinfo=timezone.utc).timestamp())
    q_t = feb_start + 600  # query 10 min into February; 1800s window spans the month boundary
    spine = _spine(
        [
            _fill("W", TOK_A, M, jan_end, 11.0),     # January fill, W skilled in Jan: counts
            _fill("W", TOK_A, M, feb_start + 100, 13.0),  # February fill, W not skilled in Feb: no
            _fill("sA", TOK_A, M, jan_end + 5, 17.0),     # January fill, sA not skilled in Jan: no
            _fill("sA", TOK_A, M, feb_start + 400, 19.0),  # February fill, sA skilled: counts (inside 300s)
        ]
    )
    skill = _skill(
        [
            _sk_row("2026-01", "W", True, 0.3),
            _sk_row("2026-02", "W", False, 0.9),
            _sk_row("2026-02", "sA", True, 0.5),
        ]
    )
    out = _run(_queries([(TOK_A, M, q_t)]), spine, skill)
    r = _row(out)
    assert r["sk_buy_usd_1800s"] == pytest.approx(11.0 + 19.0)
    assert r["sk_weighted_buy_usd_300s"] == pytest.approx(19.0 * 0.5)
    assert r["sk_wallets_match_1800s"] == 2


def test_order_schema_and_empty_inputs():
    spine, skill = _scenario()
    qs = [(TOK_A, M, T + 1000), (TOK_B, M, T + 1000), (TOK_X, M, T + 1000), (TOK_M2, M2, T + 1000), (TOK_A, M, T + 940)]
    out = _run(_queries(qs), spine, skill)
    C.check_schema(out, C.SKILL_FLOW_SCHEMA)
    assert [(r[0], r[1]) for r in out.select("token_key", "ts_s").rows()] == [(a, t) for a, _, t in qs]

    rev = list(reversed(qs))
    out_rev = _run(_queries(rev), spine, skill)
    assert out_rev.select("token_key", "ts_s").rows() == list(reversed(out.select("token_key", "ts_s").rows()))

    empty_q = _queries([])
    C.check_schema(_run(empty_q, spine, skill), C.SKILL_FLOW_SCHEMA)
    assert _run(empty_q, spine, skill).height == 0

    none_spine = _spine([])
    out0 = SF.skill_flow_features(_queries(qs), spine=none_spine, skill=skill,
                                  skilled=C.empty_frame(C.SKILLED_BUYS_SCHEMA))
    C.check_schema(out0, C.SKILL_FLOW_SCHEMA)
    assert out0.get_column("sk_buy_usd_60s").to_list() == [0.0] * len(qs)
    assert out0.get_column("sk_wallets_match_1800s").to_list() == [0] * len(qs)
    assert out0.get_column("secs_since_sk_buy").null_count() == len(qs)


def test_null_query_rejected():
    spine, skill = _scenario()
    bad = pl.DataFrame({"token_key": [TOK_A], "match_key": [M], "ts_s": [None]},
                       schema={"token_key": pl.Utf8, "match_key": pl.Utf8, "ts_s": pl.Int64})
    with pytest.raises(ValueError, match="nulls"):
        _run(bad, spine, skill)


# ---------------------------------------------------------------------------
# Randomized cross-check against an independent brute-force oracle
# ---------------------------------------------------------------------------


def _oracle(queries, spine_rows, skill_rows):
    skill_set = {(r["month"], r["wallet"]): r["weight"] for r in skill_rows if r["skilled"]}
    buys = [
        dict(r) for r in spine_rows
        if r["role"] == "taker" and r["side"] == "BUY" and (r["month"], r["wallet"]) in skill_set
    ]
    for b in buys:
        b["weight"] = skill_set[(b["month"], b["wallet"])]
    out = []
    for tok, mk, t in queries:
        before = [b for b in buys if b["ts_s"] < t]
        feats = {}
        for w in W_WINDOWS:
            own = [b for b in before if b["token_key"] == tok and b["ts_s"] >= t - w]
            feats[f"sk_buy_usd_{w}s"] = sum(b["usd"] for b in own)
            rival = [b for b in before if b["match_key"] == mk and b["token_key"] != tok and b["ts_s"] >= t - w]
            feats[f"sk_rival_buy_usd_{w}s"] = sum(b["usd"] for b in rival)
        m_wallets = {b["wallet"] for b in before if b["match_key"] == mk and b["ts_s"] >= t - 1800}
        feats["sk_wallets_match_1800s"] = len(m_wallets)
        own_all = [b["ts_s"] for b in before if b["token_key"] == tok]
        feats["secs_since_sk_buy"] = float(t - max(own_all)) if own_all else None
        rows = [
            r for r in spine_rows
            if r["token_key"] == tok and t - 1800 <= r["ts_s"] < t and (r["month"], r["wallet"]) in skill_set
        ]
        tot = sum(r["usd"] for r in rows)
        mk_usd = sum(r["usd"] for r in rows if r["role"] == "maker")
        feats["sk_maker_share_1800s"] = (mk_usd / tot) if rows and tot > 0 else None
        feats["sk_weighted_buy_usd_300s"] = sum(
            b["weight"] * b["usd"] for b in before if b["token_key"] == tok and b["ts_s"] >= t - 300
        )
        out.append(feats)
    return out


def test_random_cross_check_against_bruteforce_oracle():
    rng = random.Random(20261215)
    start = int(datetime(2026, 1, 31, 23, 0, tzinfo=timezone.utc).timestamp())
    span = 4 * 3600  # crosses the Jan/Feb boundary
    tokens = {M: [f"{M}a:YES", f"{M}a:NO"], M2: [f"{M2}a:YES", f"{M2}a:NO"]}
    wallets = [f"w{i}" for i in range(6)]

    skill_rows = []
    for month in ("2026-01", "2026-02"):
        for w in wallets:
            skilled = rng.random() < 0.6
            skill_rows.append(_sk_row(month, w, skilled, round(rng.uniform(0.1, 0.9), 6)))

    spine_rows = []
    for _ in range(400):
        mk = rng.choice([M, M2])
        tok = rng.choice(tokens[mk])
        ts = start + rng.randrange(span)
        usd = round(rng.uniform(1.0, 50.0), 4)
        taker, maker = rng.sample(wallets, 2)
        side = rng.choice(["BUY", "SELL"])
        opp = "SELL" if side == "BUY" else "BUY"
        spine_rows.append(_fill(taker, tok, mk, ts, usd, role="taker", side=side, price=0.5))
        spine_rows.append(_fill(maker, tok, mk, ts, usd, role="maker", side=opp, price=0.5))
    spine_rows = [dict(r, month=_month(r["ts_s"])) for r in spine_rows]
    spine = _spine(spine_rows)
    skill = _skill(skill_rows)

    queries = []
    for _ in range(300):
        mk = rng.choice([M, M2])
        tok = rng.choice(tokens[mk] + [f"{mk}x:YES"])
        queries.append((tok, mk, start + rng.randrange(span)))

    out = _run(_queries(queries), spine, skill)
    C.check_schema(out, C.SKILL_FLOW_SCHEMA)
    expected = _oracle(queries, spine_rows, skill_rows)
    assert out.height == len(queries)
    for i, exp in enumerate(expected):
        got = _row(out, i)
        for k, v in exp.items():
            if k == "sk_wallets_match_1800s":
                assert got[k] == v, (i, k)
            else:
                _close(got[k], v, tol=1e-7)
