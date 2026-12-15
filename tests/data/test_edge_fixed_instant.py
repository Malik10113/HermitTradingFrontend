"""Fixed-instant state strategy (roadmap §7.2): instants, null rules, exec source, edge arithmetic.

Synthetic frames only (inline).  The spine, last-print and executable-ask code and the fee
regime are the real functions; the orderbook store is injected through the keyword-only
``book_quotes`` / ``book_fills`` arguments because it reads the external book data.
"""

from __future__ import annotations

import importlib.util
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from backend.data.copy_trade import fee_regime, model
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import fixed_instant as FI
from backend.data.copy_trade.edge import target

ROOT = Path(__file__).resolve().parents[2]

MONTH = "2026-05"
KICKOFF = int(datetime(2026, 5, 28, 15, 0, tzinfo=timezone.utc).timestamp())
HALF = KICKOFF + 2700
YES = "c1:YES"
NO = "c1:NO"
RIVAL_YES = "c2:YES"  # unresolved market, must not appear in the output


def _instants(name: str, ko: int | None = KICKOFF) -> int | None:
    return FI.instants_for_match(ko, None)[name]


def _spine(prints: list[tuple[str, int, float]]) -> pl.DataFrame:
    rows = []
    for i, (token_key, ts_s, price) in enumerate(prints):
        cid, sym = token_key.split(":")
        rows.append(
            {
                "wallet": "0xa",
                "role": "taker",
                "side": "BUY",
                "condition_id": cid,
                "token_symbol": sym,
                "token_key": token_key,
                "match_key": "m1",
                "leg": "home",
                "league": "epl",
                "ts_s": ts_s,
                "log_index": i,
                "tx_fingerprint": i + 1,
                "price": price,
                "shares": 10.0,
                "usd": price * 10.0,
                "y": None,
                "month": MONTH,
            }
        )
    return C.conform(pl.DataFrame(rows), C.SPINE_SCHEMA)


def _matches(kickoff: int | None) -> pl.DataFrame:
    row = {
        "match_key": "m1",
        "league": "epl",
        "kickoff_s": kickoff,
        "end_s": None if kickoff is None else kickoff + 6000,
        "lifecycle_status": "unknown" if kickoff is None else "observed",
        "month": MONTH,
    }
    return C.conform(pl.DataFrame([row]), C.MATCHES_SCHEMA)


def _tokens() -> pl.DataFrame:
    rows = [
        {"token_key": YES, "condition_id": "c1", "token_symbol": "YES", "match_key": "m1", "leg": "home",
         "league": "epl", "y": 1.0, "resolved": True, "resolved_ts_s": KICKOFF + 9000},
        {"token_key": NO, "condition_id": "c1", "token_symbol": "NO", "match_key": "m1", "leg": "home",
         "league": "epl", "y": 0.0, "resolved": True, "resolved_ts_s": KICKOFF + 9000},
        {"token_key": RIVAL_YES, "condition_id": "c2", "token_symbol": "YES", "match_key": "m1", "leg": "away",
         "league": "epl", "y": None, "resolved": False, "resolved_ts_s": None},
    ]
    return C.conform(pl.DataFrame(rows), C.TOKENS_SCHEMA)


def _book(snap: dict[tuple[str, int], dict]):
    """Injected orderbook store keyed by (token_key, ts_s).  Missing key -> no_snapshot.

    ``snap`` value: {"age": float, "ask": float | None, "mid": float | None}.
    """

    def quotes(queries: pl.DataFrame) -> pl.DataFrame:
        rows = []
        for tk, ts in queries.select("token_key", "ts_s").iter_rows():
            s = snap.get((tk, ts))
            base = {c: None for c in C.BOOK_QUOTE_SCHEMA}
            base.update({"token_key": tk, "ts_s": ts})
            if s is None:
                base["book_null_reason"] = "no_snapshot"
            else:
                base.update({"book_age_s": s["age"], "mid": s["mid"], "book_null_reason": None})
            rows.append(base)
        return C.conform(pl.DataFrame(rows, schema=C.BOOK_QUOTE_SCHEMA), C.BOOK_QUOTE_SCHEMA)

    def fills(queries: pl.DataFrame) -> pl.DataFrame:
        rows = []
        for tk, ts in queries.select("token_key", "ts_s").iter_rows():
            s = snap.get((tk, ts))
            base = {c: None for c in C.BOOK_FILL_SCHEMA}
            base.update({"token_key": tk, "ts_s": ts})
            if s is None:
                base["book_null_reason"] = "no_snapshot"
            elif s["ask"] is None:
                base.update({"book_age_s": s["age"], "book_null_reason": "empty_side"})
            else:
                base.update({"vwap_ask": s["ask"], "fill_frac": 1.0, "filled_usd": 10.0,
                             "filled_shares": 10.0 / s["ask"], "levels_used": 1,
                             "book_age_s": s["age"], "book_null_reason": None})
            rows.append(base)
        return C.conform(pl.DataFrame(rows, schema=C.BOOK_FILL_SCHEMA), C.BOOK_FILL_SCHEMA)

    return quotes, fills


def _prints() -> list[tuple[str, int, float]]:
    before = KICKOFF - 7200
    return [(YES, before, 0.40), (NO, before, 0.60), (RIVAL_YES, before, 0.30)]


def _snap() -> dict[tuple[str, int], dict]:
    t_m1 = _instants("ko_minus_1h") + C.DELAY_PRIMARY_S
    t_ko = _instants("kickoff") + C.DELAY_PRIMARY_S
    t_p15 = _instants("ko_plus_15m") + C.DELAY_PRIMARY_S
    return {
        # fresh (30 s): book used
        (YES, t_m1): {"age": 30.0, "ask": 0.41, "mid": 0.405},
        # stale (90 s): not a live book, falls back to Conservative on the last print
        (YES, t_ko): {"age": 90.0, "ask": 0.50, "mid": 0.49},
        # exactly FRESH_BOOK_S: still fresh
        (YES, t_p15): {"age": float(C.FRESH_BOOK_S), "ask": 0.55, "mid": 0.545},
    }


def _build(*, kickoff: int | None = KICKOFF, half_time: pl.DataFrame | None = None,
           snap: dict | None = None, prints: list[tuple[str, int, float]] | None = None) -> pl.DataFrame:
    quotes, fills = _book(_snap() if snap is None else snap)
    return FI.build_fixed_instant_month(
        MONTH,
        spine_frame=_spine(_prints() if prints is None else prints),
        matches=_matches(kickoff),
        tokens=_tokens(),
        half_time=half_time,
        book_quotes=quotes,
        book_fills=fills,
    )


def _row(frame: pl.DataFrame, token_key: str, instant: str) -> dict:
    hits = frame.filter((pl.col("token_key") == token_key) & (pl.col("instant") == instant))
    assert hits.height == 1, f"expected one row for {token_key}/{instant}, got {hits.height}"
    return hits.row(0, named=True)


# ---------------------------------------------------------------------------
# instants
# ---------------------------------------------------------------------------


def test_instants_arithmetic_and_order():
    got = FI.instants_for_match(KICKOFF, HALF)
    assert list(got) == list(C.FIXED_INSTANTS)
    assert got["ko_minus_1h"] == KICKOFF - 3600
    assert got["kickoff"] == KICKOFF
    assert got["ko_plus_15m"] == KICKOFF + 900
    assert got["half_time"] == HALF
    assert all(isinstance(v, int) for v in got.values())


def test_missing_half_time_is_null_and_kickoff_instants_still_computed():
    got = FI.instants_for_match(KICKOFF, None)
    assert got["half_time"] is None
    assert got["kickoff"] == KICKOFF


def test_none_kickoff_makes_every_instant_null_including_half_time():
    assert FI.instants_for_match(None, HALF) == {name: None for name in C.FIXED_INSTANTS}
    assert FI.instants_for_match(None, None) == {name: None for name in C.FIXED_INSTANTS}


def test_no_lifecycle_match_rows_are_all_null_with_reason():
    frame = _build(kickoff=None)
    C.check_schema(frame, C.FIXED_INSTANT_SCHEMA)
    assert frame.height == 2 * len(C.FIXED_INSTANTS)  # YES and NO, four instants each
    assert frame["t_s"].null_count() == frame.height
    assert frame["ask"].null_count() == frame.height
    assert frame["edge_settle"].null_count() == frame.height
    assert set(frame["null_reason"].to_list()) == {"no_lifecycle"}
    assert frame["exec_source"].null_count() == frame.height


def test_missing_half_time_row_is_null_with_no_lifecycle_reason():
    frame = _build()
    for tk in (YES, NO):
        half = _row(frame, tk, "half_time")
        assert half["t_s"] is None
        assert half["ask"] is None
        assert half["edge_settle"] is None
        assert half["null_reason"] == "no_lifecycle"
        assert _row(frame, tk, "kickoff")["t_s"] == KICKOFF


def test_present_half_time_is_used_at_its_wallclock():
    half_frame = pl.DataFrame({"match_key": ["m1"], "half_time_s": [HALF]}, schema={"match_key": pl.Utf8, "half_time_s": pl.Int64})
    frame = _build(half_time=half_frame)
    half = _row(frame, YES, "half_time")
    assert half["t_s"] == HALF
    assert half["exec_source"] == "conservative_fallback"  # no snapshot at the half-time instant
    assert half["ask"] == pytest.approx(0.401)
    assert half["null_reason"] is None


# ---------------------------------------------------------------------------
# exec source, freshness and null reasons
# ---------------------------------------------------------------------------


def test_fresh_book_is_exec_source_book_at_the_instant():
    frame = _build()
    row = _row(frame, YES, "ko_minus_1h")
    assert row["exec_source"] == "book"
    assert row["ask"] == pytest.approx(0.41)
    assert row["mid"] == pytest.approx(0.405)
    assert row["book_age_s"] == pytest.approx(30.0)


def test_snapshot_at_exactly_fresh_threshold_is_still_book():
    row = _row(_build(), YES, "ko_plus_15m")
    assert row["exec_source"] == "book"
    assert row["ask"] == pytest.approx(0.55)


def test_quiet_book_is_priced_from_the_snapshot_and_labelled_book_quiet():
    # Snapshot 90 s old (> FRESH_BOOK_S) with no taker print on YES after it: still the live book.
    row = _row(_build(), YES, "kickoff")
    assert row["exec_source"] == "book_quiet"
    assert row["ask"] == pytest.approx(0.50)
    assert row["mid"] == pytest.approx(0.49)  # a quiet book's mid is usable, as for a fresh one
    assert row["book_age_s"] == pytest.approx(90.0)
    assert row["edge_settle"] == pytest.approx(1.0 - 0.50 - row["fee"])
    assert row["null_reason"] is None


def test_stale_book_with_a_print_after_the_snapshot_falls_back_and_is_flagged():
    # A YES print at kickoff - 30 s lies after the 90 s-old snapshot (kickoff - 85 s): not quiet.
    prints = _prints() + [(YES, KICKOFF - 30, 0.45)]
    row = _row(_build(prints=prints), YES, "kickoff")
    assert row["exec_source"] == "conservative_fallback"
    # Last print strictly before the execution instant is 0.45; Conservative slippage is 10 bps
    # with a 0.001 floor, so the fallback ask is 0.451 (never the stale 0.50 book ask).
    expected = model.profiled_price(0.45, is_buy=True,
                                    slippage_bps=C.CONSERVATIVE_SLIPPAGE_BPS,
                                    min_abs_slippage=C.CONSERVATIVE_MIN_ABS)
    assert row["ask"] == pytest.approx(expected)
    assert row["ask"] == pytest.approx(0.451)
    assert row["mid"] is None  # the stale snapshot's mid is not used
    assert row["book_age_s"] == pytest.approx(90.0)
    assert row["null_reason"] is None  # fallback rows are emitted, not dropped


def test_snapshot_older_than_the_quiet_cap_is_stale_even_without_a_later_print():
    # Earlier prints only, so no print follows the snapshot; the age is beyond BOOK_QUIET_MAX_S.
    old_prints = [(YES, KICKOFF - 30_000, 0.40), (NO, KICKOFF - 30_000, 0.60), (RIVAL_YES, KICKOFF - 30_000, 0.30)]
    t_p15 = _instants("ko_plus_15m") + C.DELAY_PRIMARY_S
    snap = {(YES, t_p15): {"age": float(C.BOOK_QUIET_MAX_S + 1), "ask": 0.55, "mid": 0.545}}
    row = _row(_build(prints=old_prints, snap=snap), YES, "ko_plus_15m")
    assert row["exec_source"] == "conservative_fallback"
    assert row["ask"] == pytest.approx(0.401)
    assert row["mid"] is None


def test_quiet_row_is_counted_in_the_executable_verdict_and_not_in_the_fresh_only_one():
    driver = _load_driver()
    summary = driver.summarise(_build())
    kick = summary["instants"]["kickoff"]
    assert kick["by_exec_source"]["book_quiet"]["n"] == 1
    assert kick["t0"]["n_rows"] == 1  # executable: book + book_quiet
    assert kick["t0"]["n_clusters"] == 1
    assert kick["t0"]["verdict"] == "underpowered"
    assert kick["t0_fresh_only"]["verdict"] == "not_available"  # sensitivity sees no fresh row


def test_missing_snapshot_is_fallback_not_zero():
    row = _row(_build(), NO, "kickoff")
    assert row["exec_source"] == "conservative_fallback"
    assert row["ask"] == pytest.approx(0.601)
    assert row["book_age_s"] is None
    assert row["mid"] is None


# ---------------------------------------------------------------------------
# edge_settle arithmetic and fee
# ---------------------------------------------------------------------------


def test_edge_settle_is_y_minus_ask_minus_fee_from_the_fee_regime():
    row = _row(_build(), YES, "ko_minus_1h")
    exec_ts = _instants("ko_minus_1h") + C.DELAY_PRIMARY_S
    rate = fee_regime.historical_sports_rate(exec_ts, "epl")
    assert row["fee"] == pytest.approx(target.fee_per_share(row["ask"], rate))
    assert row["fee"] == pytest.approx(rate * 0.41 * (1.0 - 0.41))
    assert row["edge_settle"] == pytest.approx(1.0 - row["ask"] - row["fee"])


def test_no_prior_print_gives_null_edge_with_reason_not_zero():
    quotes, fills = _book({})
    frame = FI.build_fixed_instant_month(
        MONTH,
        spine_frame=_spine([(NO, KICKOFF + 10_000, 0.60)]),  # no print before any instant
        matches=_matches(KICKOFF),
        tokens=_tokens(),
        book_quotes=quotes,
        book_fills=fills,
    )
    row = _row(frame, YES, "kickoff")
    assert row["ask"] is None
    assert row["exec_source"] == "unfilled"
    assert row["edge_settle"] is None
    assert row["null_reason"] == "no_prior_print"


# ---------------------------------------------------------------------------
# universe and shape
# ---------------------------------------------------------------------------


def test_one_row_per_token_and_instant_and_only_resolved_tokens():
    frame = _build()
    C.check_schema(frame, C.FIXED_INSTANT_SCHEMA)
    assert frame.height == 2 * len(C.FIXED_INSTANTS)
    assert not frame.select(["token_key", "instant"]).is_duplicated().any()
    assert set(frame["token_key"].to_list()) == {YES, NO}
    assert set(frame["instant"].to_list()) == set(C.FIXED_INSTANTS)
    assert set(frame["month"].to_list()) == {MONTH}


def test_other_month_matches_are_excluded():
    quotes, fills = _book(_snap())
    frame = FI.build_fixed_instant_month(
        "2026-06",
        spine_frame=_spine(_prints()),
        matches=_matches(KICKOFF),  # month is 2026-05
        tokens=_tokens(),
        book_quotes=quotes,
        book_fills=fills,
    )
    assert frame.height == 0
    C.check_schema(frame, C.FIXED_INSTANT_SCHEMA)


def test_invalid_month_is_rejected():
    with pytest.raises(ValueError):
        FI.build_fixed_instant_month("2026-13")


# ---------------------------------------------------------------------------
# driver
# ---------------------------------------------------------------------------


def _load_driver():
    spec = importlib.util.spec_from_file_location("edge_fixed_instant", ROOT / "scripts" / "edge_fixed_instant.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_driver_help_smoke_exits_zero(capsys):
    driver = _load_driver()
    with pytest.raises(SystemExit) as exc:
        driver.main(["--help"])
    assert exc.value.code == 0
    assert "--months" in capsys.readouterr().out


def test_driver_summary_separates_fresh_book_rows_from_fallback():
    driver = _load_driver()
    frame = _build()
    summary = driver.summarise(frame)
    inst = summary["instants"]
    # kickoff: YES book is quiet (90 s, no later print) -> book_quiet; NO has no snapshot -> fallback.
    # Both are kept in by_exec_source; only the quiet row enters the executable verdict.
    assert inst["kickoff"]["by_exec_source"]["book_quiet"]["n"] == 1
    assert inst["kickoff"]["by_exec_source"]["conservative_fallback"]["n"] == 1
    assert "book" not in inst["kickoff"]["by_exec_source"]
    # ko_minus_1h: one fresh book row, one match -> one cluster, no CI, underpowered.
    assert inst["ko_minus_1h"]["by_exec_source"]["book"]["n"] == 1
    assert inst["ko_minus_1h"]["by_exec_source"]["book"]["n_clusters"] == 1
    assert inst["ko_minus_1h"]["t0"]["verdict"] == "underpowered"
    assert inst["ko_minus_1h"]["t0_fresh_only"]["verdict"] == "underpowered"
    # kickoff has no fresh-book row -> the fresh-only sensitivity is not available; fallback is never pooled.
    assert inst["kickoff"]["t0_fresh_only"]["verdict"] == "not_available"
    assert inst["kickoff"]["t0"]["n_rows"] == 1
    assert inst["half_time"]["null_reasons"] == {"no_lifecycle": 2}
    for block in inst.values():
        assert block["t0"]["verdict"] in C.VERDICTS
