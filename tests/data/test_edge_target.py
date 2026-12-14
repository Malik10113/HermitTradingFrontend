"""Known-answer tests for the edge target atom (A6).  Synthetic inline frames only."""

from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import target as T


def _ts(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp())


APR_1 = _ts("2026-04-01T12:00:00Z")
MAR_29 = _ts("2026-03-29T23:59:59Z")
JUL_10 = _ts("2026-07-10T00:00:00Z")


def _queries(rows):
    return pl.DataFrame(rows, schema={"token_key": pl.Utf8, "ts_s": pl.Int64, "exec_ts_s": pl.Int64}, orient="row")


def _book(rows):
    return pl.DataFrame(
        rows,
        schema={
            "token_key": pl.Utf8,
            "ts_s": pl.Int64,
            "vwap_ask": pl.Float64,
            "filled_usd": pl.Float64,
            "filled_shares": pl.Float64,
            "fill_frac": pl.Float64,
            "levels_used": pl.Int32,
            "tick_size": pl.Float64,
            "book_age_s": pl.Float64,
            "book_null_reason": pl.Utf8,
        },
        orient="row",
    )


def _prints(rows):
    return pl.DataFrame(
        rows,
        schema={
            "token_key": pl.Utf8,
            "ts_s": pl.Int64,
            "last_price": pl.Float64,
            "last_print_ts_s": pl.Int64,
            "print_null_reason": pl.Utf8,
        },
        orient="row",
    )


def _empty_book():
    return _book([])


def _empty_prints():
    return _prints([])


def _one_ask(book_rows=(), print_rows=(), ts=100, exec_ts=105):
    out = T.executable_ask(
        _queries([("t1", ts, exec_ts)]),
        book_fills=_book(list(book_rows)),
        last_prints=_prints(list(print_rows)),
    )
    C.check_schema(out, {"token_key": pl.Utf8, "ts_s": pl.Int64, "a": pl.Float64, "exec_source": pl.Utf8, "fill_frac": pl.Float64})
    return out.row(0, named=True)


def _book_row(*, ts=105, vwap=0.44, frac=1.0, reason=None, token="t1"):
    filled = 10.0 * frac
    return (token, ts, vwap, filled, filled / vwap if vwap else None, frac, 1, 0.001, 1.0, reason)


# ---------------------------------------------------------------------------
# executable_ask
# ---------------------------------------------------------------------------


def test_conservative_fallback_on_last_print():
    got = _one_ask(print_rows=[("t1", 105, 0.50, 104, None)])
    assert got["exec_source"] == "conservative_fallback"
    assert got["a"] == pytest.approx(0.501, abs=1e-12)  # max(0.5 * 10/1e4, 0.001) = 0.001
    assert got["fill_frac"] == 1.0


def test_fallback_price_is_not_frictionless():
    got = _one_ask(print_rows=[("t1", 105, 0.30, 104, None)])
    # slip = max(0.3 * 10/1e4, 0.001) = 0.001 -> 0.301
    assert got["a"] == pytest.approx(0.301, abs=1e-12)
    assert got["a"] != 0.30


def test_book_fill_preferred_over_last_print():
    got = _one_ask(book_rows=[_book_row(vwap=0.44, frac=1.0)], print_rows=[("t1", 105, 0.50, 104, None)])
    assert got["exec_source"] == "book"
    assert got["a"] == pytest.approx(0.44)
    assert got["fill_frac"] == 1.0


def test_partial_book_fill():
    got = _one_ask(book_rows=[_book_row(vwap=0.44, frac=0.6)])
    assert got["exec_source"] == "book_partial"
    assert got["a"] == pytest.approx(0.44)
    assert got["fill_frac"] == pytest.approx(0.6)


def test_book_with_null_reason_falls_back_to_last_print():
    got = _one_ask(
        book_rows=[_book_row(vwap=None, frac=0.0, reason="stale")],
        print_rows=[("t1", 105, 0.50, 104, None)],
    )
    assert got["exec_source"] == "conservative_fallback"
    assert got["a"] == pytest.approx(0.501, abs=1e-12)


def test_no_data_is_unfilled():
    out = T.executable_ask(_queries([("t1", 100, 105)]), book_fills=_empty_book(), last_prints=_empty_prints())
    row = out.row(0, named=True)
    assert row["a"] is None
    assert row["exec_source"] == "unfilled"
    assert row["fill_frac"] == 0.0


def test_last_print_is_keyed_at_exec_time_not_decision_time():
    # A print at the decision instant (100) must not price an ask executed at 105.
    got = _one_ask(print_rows=[("t1", 100, 0.50, 99, None)])
    assert got["exec_source"] == "unfilled"
    assert got["a"] is None


def test_book_keyed_at_exec_time_only():
    got = _one_ask(book_rows=[_book_row(ts=100, vwap=0.44)])
    assert got["exec_source"] == "unfilled"


def test_query_order_preserved():
    queries = _queries([("t2", 100, 105), ("t1", 100, 105), ("t3", 100, 105)])
    prints = _prints([("t1", 105, 0.20, 104, None), ("t3", 105, 0.70, 104, None)])
    out = T.executable_ask(queries, book_fills=_empty_book(), last_prints=prints)
    assert out.get_column("token_key").to_list() == ["t2", "t1", "t3"]
    assert out.get_column("exec_source").to_list() == ["unfilled", "conservative_fallback", "conservative_fallback"]


def test_duplicate_book_key_raises():
    with pytest.raises(ValueError, match="book_fills"):
        T.executable_ask(
            _queries([("t1", 100, 105)]),
            book_fills=_book([_book_row(), _book_row()]),
            last_prints=_empty_prints(),
        )


# ---------------------------------------------------------------------------
# fees
# ---------------------------------------------------------------------------


def test_fee_per_share_known_answer():
    assert T.fee_per_share(0.6, 0.03) == pytest.approx(0.0072)
    assert T.fee_per_share(None, 0.03) is None
    assert T.fee_per_share(0.6, None) is None


def test_attach_fees_regimes():
    frame = pl.DataFrame(
        {
            "exec_ts_s": [APR_1, MAR_29, JUL_10],
            "a": [0.6, 0.6, 0.6],
            "league": ["epl", "epl", "epl"],
        },
        schema={"exec_ts_s": pl.Int64, "a": pl.Float64, "league": pl.Utf8},
    )
    out = T.attach_fees(frame)
    assert out.get_column("fee_rate").to_list() == [0.03, 0.0, 0.05]
    fees = out.get_column("fee").to_list()
    assert fees[0] == pytest.approx(0.0072)
    assert fees[1] == 0.0  # rate 0 is a real zero, not missing
    assert fees[2] == pytest.approx(0.012)


def test_attach_fees_null_time_is_unavailable():
    frame = pl.DataFrame(
        {"exec_ts_s": [None], "a": [0.6], "league": ["epl"]},
        schema={"exec_ts_s": pl.Int64, "a": pl.Float64, "league": pl.Utf8},
    )
    out = T.attach_fees(frame)
    assert out.get_column("fee_rate").to_list() == [None]
    assert out.get_column("fee").to_list() == [None]


# ---------------------------------------------------------------------------
# build_edge_rows
# ---------------------------------------------------------------------------

KICKOFF = _ts("2026-04-01T15:00:00Z")
DECISION = _ts("2026-04-01T12:00:00Z")  # pre-match, 3 h before kickoff
DELAY = 5


def _tokens(y=1.0):
    return pl.DataFrame(
        {
            "token_key": ["t1"],
            "condition_id": ["c1"],
            "token_symbol": ["YES"],
            "match_key": ["m1"],
            "leg": ["home"],
            "league": ["epl"],
            "y": [y],
            "resolved": [y is not None],
            "resolved_ts_s": [KICKOFF + 7200 if y is not None else None],
        },
        schema=C.TOKENS_SCHEMA,
    )


def _matches():
    return pl.DataFrame(
        {
            "match_key": ["m1"],
            "league": ["epl"],
            "kickoff_s": [KICKOFF],
            "end_s": [KICKOFF + 6300],
            "lifecycle_status": ["observed"],
            "month": ["2026-04"],
        },
        schema=C.MATCHES_SCHEMA,
    )


def _decisions(ts=DECISION):
    return pl.DataFrame({"token_key": ["t1"], "match_key": ["m1"], "ts_s": [ts], "extra": ["ignored"]})


def _lp(ts_s, price):
    return _prints([("t1", ts_s, price, ts_s - 1, None)])


def _build(decisions=None, tokens=None, book=(), exec_price=None, p15=0.60, pk=0.70, kickoff_ts=None):
    decisions = _decisions() if decisions is None else decisions
    return T.build_edge_rows(
        decisions,
        tokens=_tokens() if tokens is None else tokens,
        matches=_matches(),
        book_fills=_book(list(book)),
        last_prints_exec=_lp(DECISION, exec_price) if exec_price is not None else _empty_prints(),
        last_prints_15m=_lp(DECISION, p15) if p15 is not None else _empty_prints(),
        last_prints_kickoff=_lp(DECISION, pk) if pk is not None else _empty_prints(),
        delay_s=DELAY,
    )


def test_edge_settle_hand_calculation():
    out = _build(book=[_book_row(ts=DECISION + DELAY, vwap=0.40, frac=1.0)], exec_price=0.39)
    C.check_schema(out, C.EDGE_ROW_SCHEMA)
    row = out.row(0, named=True)
    assert row["exec_ts_s"] == DECISION + DELAY
    assert row["delay_s"] == DELAY
    assert row["exec_source"] == "book"
    assert row["a"] == pytest.approx(0.40)
    assert row["fee_rate"] == pytest.approx(0.03)
    assert row["fee"] == pytest.approx(0.0072)  # 0.03 * 0.40 * 0.60
    assert row["y"] == 1.0
    assert row["edge_settle"] == pytest.approx(1.0 - 0.40 - 0.0072)  # 0.5928
    assert row["m_15m"] == pytest.approx(0.60)
    assert row["edge_15m"] == pytest.approx(0.60 - 0.40 - 0.0072)  # 0.1928
    assert row["m_kickoff"] == pytest.approx(0.70)
    assert row["edge_kickoff"] == pytest.approx(0.70 - 0.40 - 0.0072)  # 0.2928
    assert row["null_reason"] is None


def test_edge_uses_conservative_fallback_when_no_book():
    out = _build(exec_price=0.50)
    row = out.row(0, named=True)
    assert row["exec_source"] == "conservative_fallback"
    assert row["a"] == pytest.approx(0.501, abs=1e-12)
    assert row["fill_frac"] == 1.0
    fee = 0.03 * 0.501 * (1 - 0.501)
    assert row["edge_settle"] == pytest.approx(1.0 - 0.501 - fee)


def test_unresolved_row_is_kept_with_null_edge():
    out = _build(tokens=_tokens(y=None), book=[_book_row(ts=DECISION + DELAY, vwap=0.40)])
    assert out.height == 1
    row = out.row(0, named=True)
    assert row["y"] is None
    assert row["edge_settle"] is None
    assert row["null_reason"] == "unresolved"
    assert row["a"] == pytest.approx(0.40)


def test_no_prior_print_gives_null_edges():
    out = _build(exec_price=None, p15=None, pk=None)
    row = out.row(0, named=True)
    assert row["a"] is None
    assert row["exec_source"] == "unfilled"
    assert row["fee"] is None
    assert row["edge_settle"] is None
    assert row["edge_15m"] is None
    assert row["null_reason"] == "no_prior_print"


def test_unresolved_takes_priority_over_no_prior_print():
    out = _build(tokens=_tokens(y=None), exec_price=None)
    assert out.row(0, named=True)["null_reason"] == "unresolved"


def test_kickoff_edge_null_for_in_play_decision():
    in_play = _decisions(ts=KICKOFF + 600)
    # Prints keyed at the in-play decision time.
    out = T.build_edge_rows(
        in_play,
        tokens=_tokens(),
        matches=_matches(),
        book_fills=_book([_book_row(ts=KICKOFF + 600 + DELAY, vwap=0.40)]),
        last_prints_exec=_prints([("t1", KICKOFF + 600, 0.40, KICKOFF + 599, None)]),
        last_prints_15m=_prints([("t1", KICKOFF + 600, 0.55, KICKOFF + 599, None)]),
        last_prints_kickoff=_prints([("t1", KICKOFF + 600, 0.70, KICKOFF + 599, None)]),
        delay_s=DELAY,
    )
    row = out.row(0, named=True)
    assert row["m_kickoff"] is None
    assert row["edge_kickoff"] is None
    assert row["edge_settle"] is not None
    assert row["m_15m"] == pytest.approx(0.55)


def test_fee_is_taken_at_execution_time():
    # Decision just before 2026-03-30 with delay across the boundary: fee rate is the exec-time rate.
    boundary = _ts("2026-03-30T00:00:00Z")
    decision_ts = boundary - 2
    out = T.build_edge_rows(
        _decisions(ts=decision_ts),
        tokens=_tokens(),
        matches=_matches(),
        book_fills=_book([_book_row(ts=decision_ts + DELAY, vwap=0.40)]),
        last_prints_exec=_empty_prints(),
        last_prints_15m=_empty_prints(),
        last_prints_kickoff=_empty_prints(),
        delay_s=DELAY,
    )
    assert out.row(0, named=True)["fee_rate"] == pytest.approx(0.03)


def test_build_output_has_schema_and_order():
    decisions = pl.DataFrame(
        {"token_key": ["t1", "t1"], "match_key": ["m1", "m1"], "ts_s": [DECISION + 100, DECISION]}
    )
    out = T.build_edge_rows(
        decisions,
        tokens=_tokens(),
        matches=_matches(),
        book_fills=_empty_book(),
        last_prints_exec=_prints([("t1", DECISION + 100, 0.5, DECISION + 99, None), ("t1", DECISION, 0.5, DECISION - 1, None)]),
        last_prints_15m=_empty_prints(),
        last_prints_kickoff=_empty_prints(),
        delay_s=DELAY,
    )
    C.check_schema(out, C.EDGE_ROW_SCHEMA)
    assert out.get_column("ts_s").to_list() == [DECISION + 100, DECISION]


# ---------------------------------------------------------------------------
# calibration_test
# ---------------------------------------------------------------------------


def _frame(p, y, clusters):
    return pl.DataFrame(
        {"price": p, "y": y, "match_key": clusters},
        schema={"price": pl.Float64, "y": pl.Float64, "match_key": pl.Utf8},
    )


def _clusters(n, n_clusters, seed):
    rng = np.random.default_rng(seed)
    return [f"m{k}" for k in rng.integers(0, n_clusters, size=n)]


def test_calibration_fractional_identity_recovers_slope_one_exactly():
    # y = price exactly lies on the calibration line: IRLS must return slope 1, intercept 0.
    rng = np.random.default_rng(1)
    p = rng.uniform(0.05, 0.95, size=2000)
    res = T.calibration_test(_frame(p, p, _clusters(2000, 200, 2)), price_col="price", n_boot=200)
    assert res["slope"] == pytest.approx(1.0, abs=1e-6)
    assert res["intercept"] == pytest.approx(0.0, abs=1e-6)
    assert res["mean_gap"] == pytest.approx(0.0, abs=1e-12)
    assert res["calibrated"] is True


def test_calibration_recovers_known_logistic_slope():
    # y = sigmoid(2 * logit(p)) exactly -> intercept 0, slope 2.
    rng = np.random.default_rng(3)
    p = rng.uniform(0.05, 0.95, size=3000)
    logit = np.log(p / (1 - p))
    y = 1 / (1 + np.exp(-2 * logit))
    res = T.calibration_test(_frame(p, y, _clusters(3000, 300, 4)), price_col="price", n_boot=200)
    assert res["slope"] == pytest.approx(2.0, abs=1e-6)
    assert res["intercept"] == pytest.approx(0.0, abs=1e-6)


def test_calibration_perfect_bernoulli_is_calibrated():
    rng = np.random.default_rng(10)
    n = 20000
    p = rng.uniform(0.05, 0.95, size=n)
    y = (rng.uniform(size=n) < p).astype(float)
    res = T.calibration_test(_frame(p, y, _clusters(n, 2000, 11)), price_col="price", n_boot=500)
    assert res["slope"] == pytest.approx(1.0, abs=0.08)
    assert res["calibrated"] is True
    assert res["mean_gap_lo"] <= 0.0 <= res["mean_gap_hi"]


def test_calibration_miscalibrated_is_flagged():
    rng = np.random.default_rng(20)
    n = 20000
    p = rng.uniform(0.2, 0.9, size=n)
    y = (rng.uniform(size=n) < 0.5 * p).astype(float)  # market overprices by about 0.25 on average
    res = T.calibration_test(_frame(p, y, _clusters(n, 2000, 21)), price_col="price", n_boot=500)
    assert res["mean_gap"] < -0.2
    assert res["mean_gap_hi"] < 0.0
    assert res["calibrated"] is False


def test_calibration_drops_nulls_and_bins_sum_to_n():
    frame = pl.DataFrame(
        {
            "price": [0.05, 0.05, 0.95, None, 0.5],
            "y": [0.0, 0.0, 1.0, 1.0, None],
            "match_key": ["a", "b", "c", "d", "e"],
        },
        schema={"price": pl.Float64, "y": pl.Float64, "match_key": pl.Utf8},
    )
    res = T.calibration_test(frame, price_col="price", n_boot=50)
    assert res["n_rows"] == 3
    assert res["n_dropped"] == 2
    assert sum(b["n"] for b in res["bins"]) == 3
    first = res["bins"][0]
    assert first["n"] == 2
    assert first["mean_price"] == pytest.approx(0.05)
    assert first["mean_y"] == pytest.approx(0.0)
    assert res["bins"][9]["mean_y"] == pytest.approx(1.0)
    assert res["bins"][4]["n"] == 0 and res["bins"][4]["mean_price"] is None


def test_calibration_empty_input_is_not_invented():
    frame = _frame([None], [0.0], ["a"])
    res = T.calibration_test(frame, price_col="price", n_boot=10)
    assert res["n_rows"] == 0
    assert res["calibrated"] is None
    assert res["mean_gap"] is None
