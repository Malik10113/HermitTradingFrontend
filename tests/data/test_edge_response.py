"""Phase D response policy (roadmap §5): costs, placebo-calibrated theta, decisions, actions.

Synthetic inline frames only: no network, no sibling repo, no var/.  The as-of lookups are
injected fakes that answer from a dict keyed by (token_key, ts_s); the code under test (cost
walk, fee, decision and action arithmetic) is the real implementation.
"""

from __future__ import annotations

import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import response as R

T0 = 1785542400  # 2026-08-01T00:00:00Z; every sports league is at the 0.05 taker rate from 2026-07-10
LEAGUE = "epl"
FEE_RATE = 0.05
X, Y_TOK, V, Z = "c1:YES", "c2:YES", "c3:YES", "c4:YES"


def _fake_asof(schema: C.Schema, table: dict, defaults: dict):
    """As-of stub: rows for queries (token_key, ts_s) from ``table``; missing keys get ``defaults``."""

    def fn(queries: pl.DataFrame) -> pl.DataFrame:
        rows = []
        for tk, ts in queries.select("token_key", "ts_s").iter_rows():
            row = dict(defaults)
            row.update(table.get((tk, ts), {}))
            row["token_key"] = tk
            row["ts_s"] = ts
            rows.append(row)
        return pl.from_dicts(rows, schema=schema) if rows else pl.DataFrame(schema=schema)

    return fn


QUOTE_DEFAULTS = {
    "book_ts_ms": None, "book_age_s": None, "best_bid": None, "best_ask": None, "mid": None,
    "spread": None, "bid_depth_usd": None, "ask_depth_usd": None, "tick_size": None,
    "book_null_reason": "no_snapshot",
}
FILL_DEFAULTS = {
    "vwap_ask": None, "filled_usd": None, "filled_shares": None, "fill_frac": None,
    "levels_used": None, "tick_size": None, "book_age_s": None, "book_null_reason": "no_snapshot",
}
PRINT_DEFAULTS = {"last_price": None, "last_print_ts_s": None, "print_null_reason": "no_prior_print"}


def _cost_inputs():
    """Four events, one per pricing situation, all at T0 with delay 1."""

    rows = [
        ("e_fresh", X, 1),
        ("e_stale", Y_TOK, 1),
        ("e_none", V, 1),
        ("e_edge", Z, 1),
    ]
    return pl.DataFrame(
        {
            "event_id": [r[0] for r in rows],
            "token_key": [r[1] for r in rows],
            "delay_s": [r[2] for r in rows],
            "t_s": [T0] * len(rows),
            "league": [LEAGUE] * len(rows),
            "match_key": ["m1"] * len(rows),
            "is_placebo": [False] * len(rows),
        }
    )


def _cost_fns():
    quotes = _fake_asof(
        C.BOOK_QUOTE_SCHEMA,
        {
            (X, T0): {"book_age_s": 10.0, "mid": 0.48, "best_bid": 0.47, "best_ask": 0.49, "book_null_reason": None},
            (Y_TOK, T0): {"book_age_s": 61.0, "book_null_reason": "stale"},
            (Z, T0): {"book_age_s": 60.0, "mid": 0.29, "best_bid": 0.28, "best_ask": 0.30, "book_null_reason": None},
        },
        QUOTE_DEFAULTS,
    )
    fills = _fake_asof(
        C.BOOK_FILL_SCHEMA,
        {
            (X, T0): {"vwap_ask": 0.5, "fill_frac": 1.0, "book_age_s": 10.0, "book_null_reason": None},
            (Y_TOK, T0): {"book_age_s": 61.0, "book_null_reason": "stale"},
            (Z, T0): {"vwap_ask": 0.3, "fill_frac": 1.0, "book_age_s": 60.0, "book_null_reason": None},
        },
        FILL_DEFAULTS,
    )
    prints = _fake_asof(
        C.LAST_PRINT_SCHEMA,
        {(Y_TOK, T0): {"last_price": 0.4, "last_print_ts_s": T0 - 30, "print_null_reason": None}},
        PRINT_DEFAULTS,
    )
    return {"fills_fn": fills, "quotes_fn": quotes, "prints_fn": prints}


def test_calibrate_theta_is_the_placebo_quantile():
    stats = pl.Series("stat", list(range(1, 101)) + [None], dtype=pl.Float64)
    # linear quantile of 1..100 at 0.95: position 0.95 * 99 = 94.05 -> 95 + 0.05
    assert R.calibrate_theta(stats) == pytest.approx(95.05)
    assert R.calibrate_theta(stats, q=0.5) == pytest.approx(50.5)


def test_calibrate_theta_rejects_empty_placebo_null():
    with pytest.raises(ValueError):
        R.calibrate_theta(pl.Series("stat", [None, None], dtype=pl.Float64))


def test_cost_at_fresh_book_walk_minus_mid_plus_fee():
    out = R.cost_at(_cost_inputs(), **_cost_fns()).sort("event_id")
    row = out.filter(pl.col("event_id") == "e_fresh").row(0, named=True)
    assert row["exec_source"] == "book"
    assert row["fresh"] is True
    assert row["fill_price"] == pytest.approx(0.5)
    assert row["ref_price"] == pytest.approx(0.48)
    assert row["fee_rate"] == pytest.approx(FEE_RATE)
    assert row["fee"] == pytest.approx(FEE_RATE * 0.5 * 0.5)
    assert row["cost"] == pytest.approx(0.5 - 0.48 + FEE_RATE * 0.25)


def test_cost_at_stale_book_is_never_walked_and_is_flagged_as_fallback():
    out = R.cost_at(_cost_inputs(), **_cost_fns()).sort("event_id")
    row = out.filter(pl.col("event_id") == "e_stale").row(0, named=True)
    assert row["fresh"] is False
    assert row["exec_source"] == "conservative_fallback"
    # Conservative on last print 0.40: slip = max(0.40 * 10 bps, 0.001) = 0.001
    assert row["fill_price"] == pytest.approx(0.401)
    assert row["ref_price"] == pytest.approx(0.40)
    fee = FEE_RATE * 0.401 * 0.599
    assert row["fee"] == pytest.approx(fee)
    assert row["cost"] == pytest.approx(0.001 + fee)


def test_cost_at_missing_data_is_null_never_zero():
    out = R.cost_at(_cost_inputs(), **_cost_fns()).sort("event_id")
    row = out.filter(pl.col("event_id") == "e_none").row(0, named=True)
    assert row["exec_source"] == "unfilled"
    assert row["fresh"] is False
    assert row["fill_price"] is None
    assert row["fee"] is None
    assert row["cost"] is None


def test_cost_at_book_at_exactly_fresh_limit_is_fresh():
    out = R.cost_at(_cost_inputs(), **_cost_fns()).sort("event_id")
    row = out.filter(pl.col("event_id") == "e_edge").row(0, named=True)
    assert row["fresh"] is True
    assert row["exec_source"] == "book"
    assert row["cost"] == pytest.approx(0.3 - 0.29 + FEE_RATE * 0.3 * 0.7)


def _decision_inputs():
    pred = pl.DataFrame(
        {
            "event_id": ["ea", "ea", "eb", "eb", "ec", "ec", "ed", "ed", "ee", "ee"],
            "delay_label": ["1", "5", "1", "5", "1", "5", "1", "5", "1", "5"],
            "pred_gap_mean": [0.10, 0.10, 0.20, None, 0.50, 0.50, None, None, 0.3125, 0.3125],
        }
    )

    def row(event_id, token, t, delay, cost, fresh):
        return {
            "event_id": event_id, "delay_s": delay, "token_key": token, "match_key": "m1",
            "is_placebo": False, "league": LEAGUE, "t_s": t, "fill_price": 0.5, "fee": 0.01,
            "cost": cost, "exec_source": "book" if fresh else "conservative_fallback", "fresh": fresh,
        }

    costs = pl.from_dicts(
        [
            row("ea", X, T0 + 10, 1, 0.02, True),
            row("ea", X, T0 + 10, 5, 0.02, True),
            row("eb", X, T0 + 20, 1, 0.02, True),
            row("eb", X, T0 + 20, 5, 0.02, True),
            row("ec", Y_TOK, T0 + 30, 1, 0.01, False),  # stale: fallback priced, never acted
            row("ec", Y_TOK, T0 + 30, 5, 0.01, False),
            row("ed", Z, T0 + 40, 1, 0.01, True),       # no prediction at all
            row("ed", Z, T0 + 40, 5, 0.01, True),
            row("ee", V, T0 + 50, 1, 0.25, True),       # stat == theta is not > theta
            row("ee", V, T0 + 50, 5, 0.25, True),
        ]
    )
    return pred, costs


def test_decide_one_position_per_token_and_earliest_delay_on_ties():
    pred, costs = _decision_inputs()
    theta = 0.0625  # exact binary value so that ee's stat (0.3125 - 0.25) equals theta exactly
    dec = R.decide(pred, costs, theta=theta).sort("event_id")
    got = {r["event_id"]: r for r in dec.iter_rows(named=True)}

    # ea: stat 0.08 at delay 1 and at delay 5 (tie) -> earliest delay 1, first on token X -> acts
    assert got["ea"]["delay_s"] == 1
    assert got["ea"]["decision_stat"] == pytest.approx(0.08)
    assert got["ea"]["acted"] is True
    # eb: later on the same token X, stat 0.18 > theta but position already taken
    assert got["eb"]["decision_stat"] == pytest.approx(0.18)
    assert got["eb"]["acted"] is False
    # ec: stale book -> statistic kept for reporting, never acted
    assert got["ec"]["decision_stat"] == pytest.approx(0.49)
    assert got["ec"]["acted"] is False
    # ed: no prediction -> null decision, not zero
    assert got["ed"]["decision_stat"] is None
    assert got["ed"]["delay_s"] is None
    assert got["ed"]["acted"] is False
    # ee: stat exactly theta -> not acted
    assert got["ee"]["decision_stat"] == pytest.approx(0.0625)
    assert got["ee"]["acted"] is False

    acted_per_token = dec.filter(pl.col("acted")).group_by("token_key").len()
    assert acted_per_token.get_column("len").max() == 1


def test_decide_rejects_non_finite_theta():
    pred, costs = _decision_inputs()
    with pytest.raises(ValueError):
        R.decide(pred, costs, theta=float("nan"))


def _actions_inputs():
    decisions = pl.DataFrame(
        {
            "event_id": ["ea", "eb", "ed", "ef"],
            "token_key": [X, X, Z, V],
            "match_key": ["m1", "m1", "m2", "m3"],
            "is_placebo": [False, False, True, False],
            "league": [LEAGUE] * 4,
            "delay_s": [1, 1, None, 1],
            "t_s": [T0 + 10, T0 + 20, T0 + 30, T0 + 10],
            "decision_stat": [0.08, 0.18, None, 0.2],
            "theta": [0.05] * 4,
            "acted": [True, False, False, True],
            "fill_price": [0.5, 0.5, None, 0.5],
            "fee": [0.0125, 0.0125, None, 0.0125],
            "cost": [0.0325, 0.0325, None, 0.0325],
            "exec_source": ["book", "book", None, "book"],
            "fresh": [True, True, None, True],
        }
    )
    events = pl.DataFrame(
        {
            "event_id": ["ea", "eb", "ed", "ef"],
            "month": ["2026-08"] * 4,
            "y": [1.0, 0.0, None, 1.0],
            "entry_price": [0.45, 0.6, 0.3, 0.3],
        }
    )
    prints = pl.DataFrame(
        {
            "token_key": [X, Z, V, V],
            "ts_s": [T0 + 100, T0 + 50, T0 + 100, T0 + 400],
            "role": ["taker", "maker", "taker", "taker"],
            "side": ["SELL", "SELL", "SELL", "SELL"],
            "price": [0.44, 0.2, 0.31, 0.1],
        }
    )
    # Exit bid at t_s + RESPONSE_EXIT_S: ea on X is fresh; ef on V is stale (no bid priced).
    quotes = _fake_asof(
        C.BOOK_QUOTE_SCHEMA,
        {
            (X, T0 + 10 + C.RESPONSE_EXIT_S): {"book_age_s": 5.0, "best_bid": 0.6, "mid": 0.62,
                                              "book_null_reason": None},
            (V, T0 + 10 + C.RESPONSE_EXIT_S): {"book_age_s": 120.0, "best_bid": None,
                                              "book_null_reason": "stale"},
        },
        QUOTE_DEFAULTS,
    )
    return decisions, events, prints, quotes


def test_simulate_actions_realised_arithmetic_and_maker_fill():
    decisions, events, prints, quotes = _actions_inputs()
    out = R.simulate_actions(decisions, "2026-08", events=events, prints=prints, quotes_fn=quotes, fold="f1")
    C.check_schema(out, C.RESPONSE_SCHEMA)
    assert set(out.get_column("action").unique().to_list()) <= set(C.RESPONSE_ACTIONS)
    assert set(out.get_column("fold").unique().to_list()) == {"f1"}

    def get(event_id, action):
        hits = out.filter((pl.col("event_id") == event_id) & (pl.col("action") == action)).to_dicts()
        assert len(hits) == 1, (event_id, action)
        return hits[0]

    hold = get("ea", "take_hold")
    assert hold["filled"] is True
    assert hold["realised_edge"] == pytest.approx(1.0 - 0.5 - 0.0125)

    exit_row = get("ea", "take_exit")
    sell_fee = FEE_RATE * 0.6 * 0.4
    assert exit_row["exit_price"] == pytest.approx(0.6)
    assert exit_row["exec_source"] == "book"
    assert exit_row["fee"] == pytest.approx(0.0125 + sell_fee)
    assert exit_row["realised_edge"] == pytest.approx(0.6 - 0.5 - (0.0125 + sell_fee))

    # Maker: resting bid 0.45 filled by a taker SELL at 0.44 inside (t_s, t_s + 300]
    maker = get("ea", "maker_bid")
    assert maker["filled"] is True
    assert maker["fee"] == pytest.approx(0.0)
    assert maker["realised_edge"] == pytest.approx(1.0 - 0.45)
    assert maker["delay_s"] is None

    # Non-acted event: 'none' with null realised; its maker bid fills at 0.44 <= 0.6 -> y - entry
    assert get("eb", "none")["realised_edge"] is None
    assert get("eb", "none")["acted"] is False
    eb_maker = get("eb", "maker_bid")
    assert eb_maker["filled"] is True
    assert eb_maker["realised_edge"] == pytest.approx(0.0 - 0.6)


def test_simulate_actions_stale_exit_and_unfilled_maker_stay_null():
    decisions, events, prints, quotes = _actions_inputs()
    out = R.simulate_actions(decisions, "2026-08", events=events, prints=prints, quotes_fn=quotes)

    exit_row = out.filter((pl.col("event_id") == "ef") & (pl.col("action") == "take_exit")).row(0, named=True)
    assert exit_row["exit_price"] is None
    assert exit_row["filled"] is False
    assert exit_row["realised_edge"] is None
    assert exit_row["exec_source"] == "conservative_fallback"

    # ef maker bid 0.30: taker SELL 0.31 is above the bid; taker SELL 0.10 is at +390 s, outside
    # the 300 s window -> unfilled and null
    ef_maker = out.filter((pl.col("event_id") == "ef") & (pl.col("action") == "maker_bid")).row(0, named=True)
    assert ef_maker["filled"] is False
    assert ef_maker["realised_edge"] is None
    # ed: maker SELL print is not a taker fill, y unknown -> unfilled and null
    ed_maker = out.filter((pl.col("event_id") == "ed") & (pl.col("action") == "maker_bid")).row(0, named=True)
    assert ed_maker["filled"] is False
    assert ed_maker["realised_edge"] is None


def test_simulate_actions_rejects_bad_month():
    decisions, events, prints, quotes = _actions_inputs()
    with pytest.raises(ValueError):
        R.simulate_actions(decisions, "2026-13", events=events, prints=prints, quotes_fn=quotes)


def test_decide_output_feeds_simulate_without_column_loss():
    pred, costs = _decision_inputs()
    dec = R.decide(pred, costs, theta=0.05)
    assert set(R._DECISION_COLS) <= set(dec.columns)
    assert dec.height == costs.get_column("event_id").n_unique()


# --- Quiet-book rule (owner 2026-12-15): a snapshot older than FRESH_BOOK_S is the live book while
# no taker print on the token came after it, capped at C.BOOK_QUIET_MAX_S.  Fakes return the
# snapshot values unmasked (no 'stale' reason), as a reader that keeps old snapshots would.

Q_TOK, S_TOK = "c5:YES", "c6:YES"
OLD_S = 300.0  # snapshot age: well past FRESH_BOOK_S, well inside BOOK_QUIET_MAX_S


def _quiet_inputs():
    rows = [("e_quiet", Q_TOK, 1), ("e_moved", S_TOK, 1)]
    return pl.DataFrame(
        {
            "event_id": [r[0] for r in rows],
            "token_key": [r[1] for r in rows],
            "delay_s": [r[2] for r in rows],
            "t_s": [T0] * len(rows),
            "league": [LEAGUE] * len(rows),
            "match_key": ["m1"] * len(rows),
            "is_placebo": [False] * len(rows),
        }
    )


def _quiet_fns():
    quotes = _fake_asof(
        C.BOOK_QUOTE_SCHEMA,
        {
            (Q_TOK, T0): {"book_age_s": OLD_S, "mid": 0.48, "best_bid": 0.47, "best_ask": 0.49, "book_null_reason": None},
            (S_TOK, T0): {"book_age_s": OLD_S, "mid": 0.30, "best_bid": 0.29, "best_ask": 0.31, "book_null_reason": None},
        },
        QUOTE_DEFAULTS,
    )
    fills = _fake_asof(
        C.BOOK_FILL_SCHEMA,
        {
            (Q_TOK, T0): {"vwap_ask": 0.5, "fill_frac": 1.0, "book_age_s": OLD_S, "book_null_reason": None},
            (S_TOK, T0): {"vwap_ask": 0.32, "fill_frac": 1.0, "book_age_s": OLD_S, "book_null_reason": None},
        },
        FILL_DEFAULTS,
    )
    prints = _fake_asof(
        C.LAST_PRINT_SCHEMA,
        {
            # last print before the snapshot (T0 - 300): no later print -> quiet
            (Q_TOK, T0): {"last_price": 0.44, "last_print_ts_s": T0 - 400, "print_null_reason": None},
            # print after the snapshot (T0 - 100 > T0 - 300): the book has moved -> stale
            (S_TOK, T0): {"last_price": 0.31, "last_print_ts_s": T0 - 100, "print_null_reason": None},
        },
        PRINT_DEFAULTS,
    )
    return {"fills_fn": fills, "quotes_fn": quotes, "prints_fn": prints}


def test_cost_at_quiet_book_is_walked_and_flagged_book_quiet():
    out = R.cost_at(_quiet_inputs(), **_quiet_fns()).sort("event_id")
    row = out.filter(pl.col("event_id") == "e_quiet").row(0, named=True)
    assert row["book_state"] == "quiet"
    assert row["fresh"] is False
    assert row["exec_source"] == "book_quiet"
    assert row["fill_price"] == pytest.approx(0.5)
    assert row["ref_price"] == pytest.approx(0.48)
    assert row["cost"] == pytest.approx(0.5 - 0.48 + FEE_RATE * 0.25)


def test_cost_at_old_snapshot_with_later_print_falls_back_not_walked():
    out = R.cost_at(_quiet_inputs(), **_quiet_fns()).sort("event_id")
    row = out.filter(pl.col("event_id") == "e_moved").row(0, named=True)
    assert row["book_state"] == "stale"
    assert row["fresh"] is False
    assert row["exec_source"] == "conservative_fallback"
    # Conservative on last print 0.31: slip = max(0.31 * 10 bps, 0.001) = 0.001
    assert row["fill_price"] == pytest.approx(0.311)
    assert row["ref_price"] == pytest.approx(0.31)


def test_cost_at_quiet_book_expires_at_the_six_hour_cap():
    fns = _quiet_fns()
    fns["prints_fn"] = _fake_asof(C.LAST_PRINT_SCHEMA, {}, PRINT_DEFAULTS)  # no print at all
    at_cap = C.BOOK_QUIET_MAX_S
    past_cap = C.BOOK_QUIET_MAX_S + 1.0
    # past the cap there is no usable book and no print to fall back on -> unfilled, null price
    for age, state, source in ((at_cap, "quiet", "book_quiet"), (past_cap, "stale", "unfilled")):
        fns["quotes_fn"] = _fake_asof(
            C.BOOK_QUOTE_SCHEMA,
            {(Q_TOK, T0): {"book_age_s": age, "mid": 0.48, "best_bid": 0.47, "best_ask": 0.49, "book_null_reason": None}},
            QUOTE_DEFAULTS,
        )
        fns["fills_fn"] = _fake_asof(
            C.BOOK_FILL_SCHEMA,
            {(Q_TOK, T0): {"vwap_ask": 0.5, "fill_frac": 1.0, "book_age_s": age, "book_null_reason": None}},
            FILL_DEFAULTS,
        )
        row = R.cost_at(_quiet_inputs().filter(pl.col("event_id") == "e_quiet"), **fns).row(0, named=True)
        assert row["book_state"] == state
        assert row["exec_source"] == source


def test_decide_acts_on_quiet_book_and_never_on_moved_book():
    costs = R.cost_at(_quiet_inputs(), **_quiet_fns())
    pred = pl.DataFrame(
        {"event_id": ["e_quiet", "e_moved"], "delay_label": ["1", "1"], "pred_gap_mean": [0.5, 0.5]}
    )
    dec = R.decide(pred, costs, theta=0.05).sort("event_id")
    got = {r["event_id"]: r for r in dec.iter_rows(named=True)}
    assert got["e_quiet"]["exec_source"] == "book_quiet"
    assert got["e_quiet"]["acted"] is True
    # fallback-priced statistic is kept for reporting but never acted
    assert got["e_moved"]["decision_stat"] > 0.05
    assert got["e_moved"]["acted"] is False


def test_decide_does_not_act_on_a_partial_walk():
    fns = _cost_fns()
    fns["fills_fn"] = _fake_asof(
        C.BOOK_FILL_SCHEMA,
        {(X, T0): {"vwap_ask": 0.5, "fill_frac": 0.4, "book_age_s": 10.0, "book_null_reason": None}},
        FILL_DEFAULTS,
    )
    costs = R.cost_at(_cost_inputs().filter(pl.col("event_id") == "e_fresh"), **fns)
    assert costs.row(0, named=True)["exec_source"] == "book_partial"
    pred = pl.DataFrame({"event_id": ["e_fresh"], "delay_label": ["1"], "pred_gap_mean": [0.5]})
    got = R.decide(pred, costs, theta=0.05).row(0, named=True)
    assert got["decision_stat"] > 0.05
    assert got["acted"] is False


def _quiet_exit_inputs(later_print: bool):
    decisions = pl.DataFrame(
        {
            "event_id": ["eq"],
            "token_key": [Q_TOK],
            "match_key": ["m1"],
            "is_placebo": [False],
            "league": [LEAGUE],
            "delay_s": [1],
            "t_s": [T0 + 10],
            "decision_stat": [0.4],
            "theta": [0.05],
            "acted": [True],
            "fill_price": [0.5],
            "fee": [0.0125],
            "cost": [0.0325],
            "exec_source": ["book_quiet"],
            "fresh": [False],
        }
    )
    events = pl.DataFrame({"event_id": ["eq"], "month": ["2026-08"], "y": [1.0], "entry_price": [0.45]})
    # exit at T0 + 10 + RESPONSE_EXIT_S = T0 + 910; the snapshot is OLD_S old at the exit: T0 + 610
    ts = [T0 + 100]
    tokens = [X]
    if later_print:
        ts.append(T0 + 700)  # after the snapshot at T0 + 610
        tokens.append(Q_TOK)
    prints = pl.DataFrame(
        {
            "token_key": tokens,
            "ts_s": ts,
            "role": ["taker"] * len(ts),
            "side": ["SELL"] * len(ts),
            "price": [0.44] * len(ts),
        }
    )
    quotes = _fake_asof(
        C.BOOK_QUOTE_SCHEMA,
        {(Q_TOK, T0 + 10 + C.RESPONSE_EXIT_S): {"book_age_s": OLD_S, "best_bid": 0.6, "mid": 0.62,
                                                 "book_null_reason": None}},
        QUOTE_DEFAULTS,
    )
    return decisions, events, prints, quotes


def test_take_exit_sells_into_a_quiet_book_flagged_book_quiet():
    decisions, events, prints, quotes = _quiet_exit_inputs(later_print=False)
    out = R.simulate_actions(decisions, "2026-08", events=events, prints=prints, quotes_fn=quotes)
    C.check_schema(out, C.RESPONSE_SCHEMA)
    ex = out.filter((pl.col("event_id") == "eq") & (pl.col("action") == "take_exit")).row(0, named=True)
    assert ex["exec_source"] == "book_quiet"
    assert ex["fresh"] is False
    assert ex["exit_price"] == pytest.approx(0.6)
    assert ex["filled"] is True
    sell_fee = FEE_RATE * 0.6 * 0.4
    assert ex["realised_edge"] == pytest.approx(0.6 - 0.5 - (0.0125 + sell_fee))


def test_take_exit_after_a_later_print_has_no_bid():
    decisions, events, prints, quotes = _quiet_exit_inputs(later_print=True)
    out = R.simulate_actions(decisions, "2026-08", events=events, prints=prints, quotes_fn=quotes)
    ex = out.filter((pl.col("event_id") == "eq") & (pl.col("action") == "take_exit")).row(0, named=True)
    assert ex["exit_price"] is None
    assert ex["exec_source"] == "conservative_fallback"
    assert ex["fresh"] is False
    assert ex["filled"] is False
    assert ex["realised_edge"] is None
