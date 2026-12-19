"""edge2 inputs tests (atom-owned; extend, do not delete the import smoke test).

Synthetic tapes, lifecycles and event files only: nothing here reads the network, the sibling repo
or var/. Match keys end with the kickoff date (YYYY-MM-DD) as in the real match_key format."""

from __future__ import annotations

from datetime import UTC, datetime

import polars as pl
import pytest

from backend.data.challenge.edge2 import inputs
from backend.data.challenge.edge2.contracts import (
    ENTRY_SCHEMA,
    EVENT_SCHEMA,
    OUTSIDE_HISTORY_SCHEMA,
    OUTSIDE_SCHEMA,
    SNAPSHOT_SCHEMA,
    TOKEN_SCHEMA,
)

K = int(datetime(2025, 3, 1, 12, 0, tzinfo=UTC).timestamp())  # kickoff, epoch s
END = K + 7200  # actual end, two hours later (120 minutes: plausible)
MONTH = ["2025-03"]

# Match keys (kickoff date 2025-03-01, so the lifecycle date check passes).
MA = "epl-aaa-bbb-2025-03-01"
MU = "epl-uuu-ccc-2025-03-01"
MR = "epl-rrr-ddd-2025-03-01"
MS = "epl-sss-eee-2025-03-01"
ME = "epl-eee-fff-2025-03-01"
MB = "epl-bbb-ggg-2025-03-01"
MX = "epl-xxx-hhh-2026-03-01"  # kickoff in 2026: excluded by the month filter
ALL_KEYS = [MA, MU, MR, MS, ME, MB]

_TAPE_SCHEMA = {
    "condition_id": pl.Utf8, "match_key": pl.Utf8, "leg": pl.Utf8, "league": pl.Utf8,
    "timestamp": pl.Int64, "log_index": pl.Int32, "role": pl.Utf8, "side": pl.Utf8,
    "token_symbol": pl.Utf8, "exec_price": pl.Float64, "price_yes": pl.Float64, "phase": pl.Utf8,
    "usd_amount": pl.Float64,
    "actual_kickoff_utc": pl.Datetime("us", "UTC"), "actual_end_utc": pl.Datetime("us", "UTC"),
    "close_price_yes": pl.Float64, "token_settlement": pl.Float64, "yes_settlement": pl.Float64,
    "settlement_known": pl.Boolean,
}


def _fill(cond: str, match: str, t: int, token: str, side: str, price: float, price_yes: float,
          *, phase: str = "in_play", kick: int = K, end: int = END, close: float = 0.40,
          yes_settle: float = 1.0, role: str = "taker", log: int = 0, known: bool = True,
          usd: float = 1.0) -> dict:
    """One tape row. ``price`` is the row's token price; ``price_yes`` the YES print at ``t``."""
    tok_settle = yes_settle if token == "YES" else 1.0 - yes_settle
    return {
        "condition_id": cond, "match_key": match, "leg": "home", "league": "EPL",
        "timestamp": t, "log_index": log, "role": role, "side": side, "token_symbol": token,
        "exec_price": price, "price_yes": price_yes, "phase": phase, "usd_amount": usd,
        "actual_kickoff_utc": kick, "actual_end_utc": end, "close_price_yes": close,
        "token_settlement": tok_settle, "yes_settlement": yes_settle, "settlement_known": known,
    }


def _epoch_frame(schema: dict[str, pl.DataType], rows: list[dict]) -> pl.DataFrame:
    """Rows whose kickoff/end are epoch seconds, converted to UTC datetimes like the real tapes."""
    raw = {c: (pl.Int64 if c in ("actual_kickoff_utc", "actual_end_utc") else t)
           for c, t in schema.items()}
    frame = pl.DataFrame({c: [r[c] for r in rows] for c in raw}, schema=raw)
    for col in ("actual_kickoff_utc", "actual_end_utc"):
        if col in schema:
            frame = frame.with_columns(
                pl.from_epoch(pl.col(col), time_unit="s").dt.replace_time_zone("UTC")
                .cast(pl.Datetime("us", "UTC")))
    return frame


def _write_tape(path, rows: list[dict]):
    _epoch_frame(_TAPE_SCHEMA, rows).write_parquet(path)
    return path


def _lc_frame(rows: list[tuple[str, int, int]]) -> pl.DataFrame:
    """Lifecycle frame from (match_key, kickoff epoch s, end epoch s)."""
    return pl.DataFrame({
        "match_key": [r[0] for r in rows],
        "actual_kickoff_utc": [r[1] for r in rows],
        "actual_end_utc": [r[2] for r in rows],
    }).with_columns(
        pl.from_epoch(pl.col("actual_kickoff_utc"), time_unit="s").dt.replace_time_zone("UTC")
        .cast(pl.Datetime("us", "UTC")),
        pl.from_epoch(pl.col("actual_end_utc"), time_unit="s").dt.replace_time_zone("UTC")
        .cast(pl.Datetime("us", "UTC")),
    )


def _write_lifecycle(path, rows: list[tuple[str, int, int]]):
    _lc_frame(rows).write_parquet(path)
    return path


def _plausible_lifecycle(path, keys=tuple(ALL_KEYS)):
    return _write_lifecycle(path, [(k, K, END) for k in keys])


def _ref_rows() -> list[dict]:
    """Condition cR: YES and NO entries at K+1000; prints at K+820 (0.30) and K+1120 (0.60)."""
    return [
        _fill("cR", MR, K + 1000, "YES", "BUY", 0.50, 0.50, log=0),
        _fill("cR", MR, K + 1000, "NO", "BUY", 0.50, 0.50, log=1),
        _fill("cR", MR, K + 820, "YES", "SELL", 0.30, 0.30, log=2),
        _fill("cR", MR, K + 1120, "YES", "SELL", 0.60, 0.60, log=3),
    ]


@pytest.fixture()
def tape_basic(tmp_path):
    rows = [
        # cA: pre-match and in-play entries, SELL row, maker row, and a NO buy
        _fill("cA", MA, K - 600, "YES", "BUY", 0.41, 0.40, phase="pre_match", log=0),
        _fill("cA", MA, K + 60, "NO", "BUY", 0.55, 0.45, phase="in_play", log=1),
        _fill("cA", MA, K + 90, "YES", "SELL", 0.44, 0.44, phase="in_play", log=2),
        _fill("cA", MA, K + 100, "YES", "BUY", 0.44, 0.44, phase=None, log=3),
        _fill("cA", MA, K + 110, "YES", "BUY", 0.44, 0.44, phase="post_match", log=4),
        _fill("cA", MA, K + 120, "YES", "BUY", 0.44, 0.44, phase="in_play", role="maker", log=5),
        _fill("cA", MA, K + 130, "YES", "BUY", 0.44, 0.44, phase="in_play", known=False, log=6),
        # cU: a second match with no events at all
        _fill("cU", MU, K + 500, "YES", "BUY", 0.30, 0.30, phase="in_play", log=0),
        # cX: a condition whose kickoff falls in 2026 is not in the list of months below
        _fill("cX", MX, K - 300, "YES", "BUY", 0.30, 0.30, phase="pre_match", log=0),
    ]
    for r in rows:
        if r["condition_id"] == "cX":
            r["actual_kickoff_utc"] = K + 365 * 86400  # 2026-03-01, excluded by the month filter
            r["actual_end_utc"] = K + 365 * 86400 + 7200
    return _write_tape(tmp_path / "tape.parquet", rows)


@pytest.fixture()
def lc(tmp_path):
    return _plausible_lifecycle(tmp_path / "lifecycle.parquet")


def test_inputs_imports():
    assert inputs.__doc__


# --- lifecycle plausibility ---------------------------------------------------------------------

def _verdict(rows: list[tuple[str, int, int]]) -> list[tuple[bool, str | None]]:
    out = inputs.lifecycle_plausibility(_lc_frame(rows))
    assert out.columns == ["match_key", "lifecycle_ok", "lifecycle_reason"]
    return list(zip(out["lifecycle_ok"].to_list(), out["lifecycle_reason"].to_list()))


def test_plausibility_ok_for_a_normal_match():
    assert _verdict([(MA, K, END)]) == [(True, None)]


def test_plausibility_rejects_zero_minute_duration_at_impossible_clock_time():
    # The master artifact's failure mode: end equals kickoff, at an odd clock time
    # (epl-ars-ast-2025-01-18 kicked off 2025-01-19 04:55:54 UTC).
    odd = int(datetime(2025, 3, 2, 4, 55, 54, tzinfo=UTC).timestamp())
    assert _verdict([("epl-ars-ast-2025-03-01", odd, odd)]) == [
        (False, "duration_out_of_range")]


def test_plausibility_rejects_72006_minute_duration():
    assert _verdict([(MA, K, K + 72006 * 60)]) == [(False, "duration_out_of_range")]


def test_plausibility_duration_bounds_are_inclusive_100_to_180():
    assert _verdict([(MA, K, K + 100 * 60), (MU, K, K + 180 * 60)]) == [
        (True, None), (True, None)]
    assert _verdict([(MA, K, K + 99 * 60)]) == [(False, "duration_out_of_range")]
    assert _verdict([(MA, K, K + 181 * 60)]) == [(False, "duration_out_of_range")]


def test_plausibility_rejects_kickoff_date_mismatch():
    five_days_late = K + 4 * 86400
    assert _verdict([(MA, five_days_late, five_days_late + 7200)]) == [
        (False, "kickoff_date_mismatch")]


def test_plausibility_one_day_tolerance_on_the_kickoff_date():
    one_day_later = K + 86400  # 2025-03-02 12:00 UTC against key date 2025-03-01
    two_days_later = K + 2 * 86400
    assert _verdict([(MA, one_day_later, one_day_later + 7200)]) == [(True, None)]
    assert _verdict([(MA, two_days_later, two_days_later + 7200)]) == [
        (False, "kickoff_date_mismatch")]


def test_plausibility_duration_is_checked_before_the_date():
    bad_both = K + 4 * 86400
    assert _verdict([(MA, bad_both, bad_both)]) == [(False, "duration_out_of_range")]


def test_plausibility_rejects_malformed_key_and_duplicates():
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        _verdict([("no-date-here", K, END)])
    with pytest.raises(ValueError, match="duplicate"):
        _verdict([(MA, K, END), (MA, K, END)])


def test_lifecycle_exclusions_reads_parquet_and_keeps_only_failures(tmp_path):
    path = _write_lifecycle(tmp_path / "lc.parquet", [
        (MA, K, END), (MU, K, K), (MR, K, K + 72006 * 60),
    ])
    bad = inputs.lifecycle_exclusions(path)
    assert sorted(bad["match_key"].to_list()) == [MR, MU]
    assert set(bad["lifecycle_reason"].to_list()) == {"duration_out_of_range"}
    assert bad["lifecycle_ok"].to_list() == [False, False]


# --- build_inputs ------------------------------------------------------------------------------

def test_lifecycle_path_is_required(tape_basic):
    with pytest.raises(ValueError, match="lifecycle_path is required"):
        inputs.build_inputs(tape_basic, MONTH, lifecycle_path=None)


def test_entries_only_taker_buy_pre_or_inplay(tape_basic, lc):
    out = inputs.build_inputs(tape_basic, ["2025-03"], lifecycle_path=lc)
    e = out.entries.sort("ts")
    assert e.columns == list(ENTRY_SCHEMA)
    # MA: YES pre_match BUY, NO in_play BUY; SELL, phase None, post_match, maker, and unknown-settle
    # are out. MU: YES in_play BUY kept. MX is outside 2025-03 (kickoff 2026) and is excluded.
    assert e["match_key"].to_list() == [MA, MA, MU]
    assert e["token"].to_list() == ["YES", "NO", "YES"]
    assert e["phase"].to_list() == ["pre_match", "in_play", "in_play"]
    assert e["minute"].to_list() == pytest.approx([-10.0, 1.0, 500 / 60])
    assert e["month"].unique().to_list() == ["2025-03"]


def test_no_token_price_conversion_and_fee(tape_basic, lc):
    out = inputs.build_inputs(tape_basic, MONTH, lifecycle_path=lc)
    no = out.entries.filter(pl.col("token") == "NO")
    assert no["price"].to_list() == [0.55]
    assert no["fee"].to_list() == pytest.approx([0.05 * 0.55 * 0.45])
    assert no["outcome"].to_list() == [0.0]  # NO token settles to 1 - yes_settlement (= 0)
    assert no["kickoff_price"].to_list() == pytest.approx([0.60])  # 1 - close_price_yes


def test_tokens_cover_both_tokens_of_kept_conditions(tape_basic, lc):
    out = inputs.build_inputs(tape_basic, MONTH, lifecycle_path=lc)
    t = out.tokens.sort(["condition_id", "token"])
    assert t.columns == list(TOKEN_SCHEMA)
    assert t["condition_id"].to_list() == ["cA", "cA", "cU", "cU"]
    assert t["token"].to_list() == ["NO", "YES", "NO", "YES"]
    assert t.filter(pl.col("condition_id") == "cA")["kickoff_price"].to_list() == pytest.approx(
        [0.60, 0.40])
    assert t.filter(pl.col("token") == "NO")["outcome"].to_list() == [0.0, 0.0]


def test_ref_price_window(tmp_path, lc):
    rows = _ref_rows()
    # Own-row case: entry at K+2000 whose only print is itself -> no later print, so null.
    rows.append(_fill("cS", MS, K + 2000, "YES", "BUY", 0.50, 0.50, log=0))
    # After-end case: entry at END-60 with a print at END-30; target END+60 is past the end.
    rows.append(_fill("cE", ME, END - 60, "YES", "BUY", 0.50, 0.50, log=0))
    rows.append(_fill("cE", ME, END - 30, "YES", "SELL", 0.20, 0.20, log=1))
    # Boundary case on condition cB: entry at K+1000; its only later print is K+1300 = ts + 300.
    # h=5 target is K+1300, so that print is included (t+h); h=10 target K+1600 has the same print
    # at exactly target - 300, so it is excluded.
    rows.append(_fill("cB", MB, K + 1000, "YES", "BUY", 0.50, 0.50, log=0))
    rows.append(_fill("cB", MB, K + 1300, "YES", "SELL", 0.30, 0.30, log=1))
    path = _write_tape(tmp_path / "tape.parquet", rows)
    out = inputs.build_inputs(path, MONTH, lifecycle_path=lc)
    e = out.entries
    b = e.filter(pl.col("condition_id") == "cB").row(0, named=True)
    assert b["ref_price_5"] == pytest.approx(0.30)
    assert b["ref_price_10"] is None
    yes_r = e.filter((pl.col("condition_id") == "cR") & (pl.col("token") == "YES")
                     & (pl.col("minute") > 0)).row(0, named=True)
    no_r = e.filter((pl.col("condition_id") == "cR") & (pl.col("token") == "NO")).row(0, named=True)
    # h=2: target K+1120; print at K+820 = target-300 is excluded, print at K+1120 = target included.
    assert yes_r["ref_price_2"] == pytest.approx(0.60)
    assert no_r["ref_price_2"] == pytest.approx(0.40)  # NO token = 1 - price_yes
    # h=5: target K+1300, window (K+1000, K+1300]; K+1120 is inside and it is the last print.
    assert yes_r["ref_price_5"] == pytest.approx(0.60)
    # h=10: target K+1600, window (K+1300, K+1600]; the only earlier print K+1120 is outside.
    assert yes_r["ref_price_10"] is None
    # The entry's own print is never its reference.
    own = e.filter(pl.col("condition_id") == "cS")
    assert own["ref_price_2"].to_list() == [None]
    # Target past actual end -> null even though a print exists before the end.
    after = e.filter(pl.col("condition_id") == "cE")
    assert after["ref_price_2"].to_list() == [None]


def test_snapshot_step_and_stale_drop(tmp_path, lc):
    path = _write_tape(tmp_path / "tape.parquet", _ref_rows())
    out = inputs.build_inputs(path, MONTH, lifecycle_path=lc)
    s = out.snapshots
    assert s.columns == list(SNAPSHOT_SCHEMA)
    yes = s.filter(pl.col("token") == "YES").sort("minute")
    # Prints at K+820, K+1000 (taker, price 0.50) and K+1120. A snapshot at K+60k needs a print in
    # (t-300, t]: first valid is K+840 (k=14, print 820 -> 0.30); last valid is K+1380 (k=23).
    assert yes["minute"].to_list() == [float(k) for k in range(14, 24)]
    assert yes["price"][0] == pytest.approx(0.30)
    assert yes["price"][-1] == pytest.approx(0.60)
    assert yes["minute"].max() < (END - K) / 60  # strictly before the end
    no = s.filter(pl.col("token") == "NO").sort("minute")
    assert no["price"][0] == pytest.approx(0.70)
    assert yes["outcome"].unique().to_list() == [1.0]


def test_score_asof_with_goal_and_uncovered_null(tmp_path, lc):
    tape = _write_tape(tmp_path / "tape.parquet", _ref_rows() + [
        _fill("cU", MU, K + 500, "YES", "BUY", 0.30, 0.30, log=0),
        _fill("cU", MU, K + 1500, "YES", "SELL", 0.35, 0.35, log=1),
    ])
    events = pl.DataFrame({
        "match_key": [MR, MR, MR],
        "event_ts_s": [K, K + 1200, K + 1800],
        "minute": [0.0, 20.0, 30.0],
        "kind": ["kickoff", "goal", "halftime"],
        "is_home": [None, True, None],
        "home_score": [0, 1, 1],
        "away_score": [0, 0, 0],
    }, schema=EVENT_SCHEMA)
    ev_path = tmp_path / "events.parquet"
    events.write_parquet(ev_path)
    out = inputs.build_inputs(tape, MONTH, lifecycle_path=lc, events_path=ev_path)
    assert out.events is not None and out.events.columns == list(EVENT_SCHEMA)
    s = out.snapshots
    # Snapshot at K+1140 (k=19) sees the kickoff score; K+1200 (k=20) sees the goal.
    k19 = s.filter((pl.col("match_key") == MR) & (pl.col("token") == "YES")
                   & (pl.col("minute") == 19.0))
    k20 = s.filter((pl.col("match_key") == MR) & (pl.col("token") == "YES")
                   & (pl.col("minute") == 20.0))
    assert (k19["home_score"][0], k19["away_score"][0]) == (0, 0)
    assert (k20["home_score"][0], k20["away_score"][0]) == (1, 0)
    # Entry at K+1000 is after kickoff and before the goal -> 0-0.
    e = out.entries.filter(pl.col("match_key") == MR)
    assert e["home_score"].to_list() == [0, 0]
    # MU has no event rows: uncovered, so scores are null everywhere.
    u = out.entries.filter(pl.col("match_key") == MU)
    assert u["home_score"].to_list() == [None]
    um = out.snapshots.filter(pl.col("match_key") == MU)
    assert um.height > 0
    assert um["home_score"].null_count() == um.height


def test_no_events_path_means_null_scores_and_no_events(tape_basic, lc):
    out = inputs.build_inputs(tape_basic, MONTH, lifecycle_path=lc)
    assert out.events is None
    assert out.entries["home_score"].null_count() == out.entries.height
    assert out.snapshots["away_score"].null_count() == out.snapshots.height


def test_2026_month_raises(tape_basic, lc):
    with pytest.raises(ValueError, match="2026-01"):
        inputs.build_inputs(tape_basic, ["2025-03", "2026-01"], lifecycle_path=lc)


def test_missing_paths_raise_naming_the_path(tape_basic, tmp_path, lc):
    missing = tmp_path / "nope.parquet"
    with pytest.raises(FileNotFoundError, match="absent_tape.parquet"):
        inputs.build_inputs(tmp_path / "absent_tape.parquet", MONTH, lifecycle_path=lc)
    with pytest.raises(FileNotFoundError, match="nope.parquet"):
        inputs.build_inputs(tape_basic, MONTH, lifecycle_path=lc, events_path=missing)


def test_outside_filtered_to_kept_matches_and_history_passthrough(tape_basic, tmp_path, lc):
    outside = pl.DataFrame({
        "match_key": [MA, "epl-zzz-yyy-2025-03-01"], "source": ["pinnacle", "pinnacle"],
        "odds_home": [2.0, 3.0], "odds_draw": [3.5, 3.4], "odds_away": [4.0, 2.5],
        "stale": [False, False], "kickoff_date": [datetime(2025, 3, 1).date()] * 2,
    }, schema=OUTSIDE_SCHEMA)
    hist = pl.DataFrame({
        "league": ["EPL"], "season": ["2024/25"], "kickoff_date": [datetime(2025, 2, 1).date()],
        "source": ["pinnacle"], "odds_home": [2.0], "odds_draw": [3.5], "odds_away": [4.0],
        "result": ["H"], "stale": [False],
    }, schema=OUTSIDE_HISTORY_SCHEMA)
    op, hp = tmp_path / "outside.parquet", tmp_path / "history.parquet"
    outside.write_parquet(op)
    hist.write_parquet(hp)
    out = inputs.build_inputs(tape_basic, MONTH, lifecycle_path=lc, outside_path=op,
                              outside_history_path=hp)
    assert out.outside is not None and out.outside["match_key"].to_list() == [MA]
    assert out.outside.columns == list(OUTSIDE_SCHEMA)
    # F1-006: history is not cut to the kept months here; the runner uses history_before.
    assert out.outside_history is not None and out.outside_history.height == 1
    assert out.outside_history.columns == list(OUTSIDE_HISTORY_SCHEMA)


def test_implausible_lifecycle_drops_match_from_every_frame(tmp_path, tape_basic):
    lifecycle = _write_lifecycle(tmp_path / "lc.parquet", [
        (MA, K, K),                      # 0-minute duration: implausible, dropped
        (MU, K, END),                    # plausible, kept
    ])
    events = pl.DataFrame({
        "match_key": [MA, MA, MU, MU], "event_ts_s": [K, K + 600, K, K + 600],
        "minute": [0.0, 10.0, 0.0, 10.0], "kind": ["kickoff", "goal", "kickoff", "goal"],
        "is_home": [None, True, None, True], "home_score": [0, 1, 0, 1],
        "away_score": [0, 0, 0, 0],
    }, schema=EVENT_SCHEMA)
    ev_path = tmp_path / "events.parquet"
    events.write_parquet(ev_path)
    outside = pl.DataFrame({
        "match_key": [MA, MU], "source": ["pinnacle", "pinnacle"],
        "odds_home": [2.0, 2.0], "odds_draw": [3.5, 3.5], "odds_away": [4.0, 4.0],
        "stale": [False, False], "kickoff_date": [datetime(2025, 3, 1).date()] * 2,
    }, schema=OUTSIDE_SCHEMA)
    op = tmp_path / "outside.parquet"
    outside.write_parquet(op)
    out = inputs.build_inputs(tape_basic, MONTH, lifecycle_path=lifecycle, events_path=ev_path,
                              outside_path=op)
    for frame in (out.entries, out.tokens, out.snapshots, out.events, out.outside):
        assert frame is not None
        assert MA not in frame["match_key"].to_list()
        assert MU in frame["match_key"].to_list()
    assert out.tokens["condition_id"].unique().to_list() == ["cU"]


def test_match_absent_from_lifecycle_is_dropped(tmp_path, tape_basic):
    lifecycle = _plausible_lifecycle(tmp_path / "lc.parquet", keys=[MU])
    out = inputs.build_inputs(tape_basic, MONTH, lifecycle_path=lifecycle)
    assert MA not in out.entries["match_key"].to_list()
    assert MA not in out.snapshots["match_key"].to_list()
    assert out.entries["match_key"].unique().to_list() == [MU]


def test_market_decided_keys_flags_post_result_kickoff_prices():
    import polars as pl
    from backend.data.challenge.edge2 import inputs as I

    cond = pl.DataFrame({"match_key": ["a", "a", "b", "c"], "close_price_yes": [0.999, 0.001, 0.6, None]})
    assert I.market_decided_keys(cond) == ["a"]
    assert I.market_decided_keys(cond.head(0)) == []
    assert I.DECIDED_KICKOFF_PRICE == 0.97


# --- API clock (re-timing with the Polymarket clock) ----------------------------------------------
#
# A clock artifact maps each tape ``tx_fingerprint`` to the Polymarket API timestamp. These tests
# write synthetic clocks and tapes that carry a ``tx_fingerprint`` column; nothing is read from
# var/ or the sibling repo.

MI = "epl-iii-jjj-2025-03-01"  # identity-clock match
M50 = "epl-u50-aaa-2025-03-01"  # 50 matched rows plus one unmatched row
M97 = "epl-c97-aaa-2025-03-01"  # coverage 97 / 100: dropped
M98 = "epl-c98-bbb-2025-03-01"  # coverage 98 / 100: kept


def _tx(rows: list[dict], start: int) -> list[dict]:
    """Attach tx fingerprints ``start``, ``start + 1``, ... to tape rows (as key ``tx``)."""
    return [{**r, "tx": start + i} for i, r in enumerate(rows)]


def _write_tape_fp(path, rows: list[dict]):
    """Tape in the usual schema plus a UInt64 ``tx_fingerprint`` column taken from key ``tx``."""
    frame = _epoch_frame(_TAPE_SCHEMA, rows)
    frame = frame.with_columns(
        pl.Series("tx_fingerprint", [r["tx"] for r in rows], dtype=pl.UInt64))
    frame.write_parquet(path)
    return path


def _write_clock(path, pairs: list[tuple[int, int]]):
    """Clock artifact from (tx_fingerprint, api_ts epoch s) pairs, one row each, no conflicts."""
    pl.DataFrame({
        "tx_fingerprint": pl.Series([t for t, _ in pairs], dtype=pl.UInt64),
        "api_ts": pl.Series([a for _, a in pairs], dtype=pl.Int64),
        "n_api_rows": pl.Series([1] * len(pairs), dtype=pl.Int64),
        "conflict": pl.Series([False] * len(pairs), dtype=pl.Boolean),
    }).write_parquet(path)
    return path


def _block(cond: str, match: str, n_matched: int, n_unmatched: int, tx0: int):
    """BUY YES in-play taker rows at K+60+i. The first ``n_matched`` have clock rows (timestamps
    unchanged); the rest have none. Returns (tape rows with ``tx``, clock pairs)."""
    rows, clock = [], []
    for i in range(n_matched + n_unmatched):
        rows.append(_fill(cond, match, K + 60 + i, "YES", "BUY", 0.30, 0.30, phase="in_play", log=i))
        if i < n_matched:
            clock.append((tx0 + i, K + 60 + i))
    return _tx(rows, tx0), clock


def test_clock_retimes_rows_and_flips_pre_match_to_in_play(tmp_path, lc):
    # Tape stamps the row 10 min before kickoff; the API clock says 1 min after kickoff.
    rows = _tx([
        _fill("cT", MA, K - 600, "YES", "BUY", 0.41, 0.41, phase="pre_match", log=0),
        _fill("cT", MA, K - 500, "YES", "BUY", 0.42, 0.42, phase="pre_match", log=1),
    ], 100)
    tape = _write_tape_fp(tmp_path / "tape.parquet", rows)
    clock = _write_clock(tmp_path / "clock.parquet", [(100, K + 60), (101, K - 500)])

    tape_only = inputs.build_inputs(tape, MONTH, lifecycle_path=lc)
    assert tape_only.entries["phase"].to_list() == ["pre_match", "pre_match"]

    out = inputs.build_inputs(tape, MONTH, lifecycle_path=lc, clock_path=clock)
    e = out.entries.sort("minute")
    assert e["phase"].to_list() == ["pre_match", "in_play"]
    assert e["minute"].to_list() == pytest.approx([-500 / 60, 1.0])
    assert e["ts"].to_list()[1] == datetime.fromtimestamp(K + 60, UTC).replace(tzinfo=UTC)


def test_kickoff_price_is_recomputed_from_corrected_times(tmp_path, lc):
    # The 0.999 print really traded at K+500 (after kickoff), but the tape stamps it K-100, so the
    # tape's close is 0.999 and the match looks decided. With the clock the last print at or before
    # kickoff is the 0.40 trade.
    rows = _tx([
        _fill("cK", MU, K - 300, "YES", "BUY", 0.40, 0.40, phase="pre_match", close=0.999, log=0),
        _fill("cK", MU, K - 100, "YES", "SELL", 0.999, 0.999, phase="pre_match", close=0.999, log=1),
    ], 200)
    tape = _write_tape_fp(tmp_path / "tape.parquet", rows)
    clock = _write_clock(tmp_path / "clock.parquet", [(200, K - 300), (201, K + 500)])

    tape_only = inputs.build_inputs(tape, MONTH, lifecycle_path=lc)
    assert MU not in tape_only.tokens["match_key"].to_list()  # decided on the tape clock

    out = inputs.build_inputs(tape, MONTH, lifecycle_path=lc, clock_path=clock)
    t = out.tokens.filter(pl.col("match_key") == MU).sort("token")
    assert t["token"].to_list() == ["NO", "YES"]
    assert t["kickoff_price"].to_list() == pytest.approx([0.60, 0.40])
    e = out.entries.filter(pl.col("match_key") == MU)
    assert e["kickoff_price"].to_list() == pytest.approx([0.40])
    assert e["phase"].to_list() == ["pre_match"]


def test_unmatched_rows_are_dropped_and_counted(tmp_path):
    lc50 = _plausible_lifecycle(tmp_path / "lc50.parquet", keys=[M50])
    rows, clock_pairs = _block("c50", M50, 50, 1, tx0=5000)
    tape = _write_tape_fp(tmp_path / "tape.parquet", rows)
    clock = _write_clock(tmp_path / "clock.parquet", clock_pairs)

    out = inputs.build_inputs(tape, MONTH, lifecycle_path=lc50, clock_path=clock)
    e = out.entries
    assert e.height == 50
    # The unmatched row would sit at minute 110/60; it must not appear.
    assert max(e["minute"].to_list()) == pytest.approx(109 / 60)
    stats = inputs.last_build_stats()
    assert stats["clock_used"] is True
    assert stats["rows_in"] == 51
    assert stats["rows_matched"] == 50
    assert stats["rows_unmatched"] == 1
    assert stats["matches_dropped_low_coverage"] == 0


def test_coverage_gate_drops_0_97_and_keeps_0_98(tmp_path):
    lc = _plausible_lifecycle(tmp_path / "lc.parquet", keys=[M97, M98])
    rows97, clock97 = _block("c97", M97, 97, 3, tx0=1000)
    rows98, clock98 = _block("c98", M98, 98, 2, tx0=2000)
    tape = _write_tape_fp(tmp_path / "tape.parquet", rows97 + rows98)
    clock = _write_clock(tmp_path / "clock.parquet", clock97 + clock98)

    out = inputs.build_inputs(tape, MONTH, lifecycle_path=lc, clock_path=clock)
    assert set(out.entries["match_key"].to_list()) == {M98}
    assert out.entries.height == 98
    assert M97 not in out.tokens["match_key"].to_list()
    assert M97 not in out.snapshots["match_key"].to_list()
    stats = inputs.last_build_stats()
    assert stats["matches_in"] == 2
    assert stats["matches_dropped_low_coverage"] == 1
    assert stats["clock_min_coverage"] == inputs.CLOCK_MIN_COVERAGE == 0.98
    # Coverage distribution over the two matches (0.97 and 0.98) is recorded in the stats.
    assert stats["coverage_min"] == pytest.approx(0.97)
    assert stats["coverage_median"] == pytest.approx(0.975)
    assert stats["coverage_p01"] == pytest.approx(0.9701)


def test_identity_clock_reproduces_the_tape_clock_output(tmp_path):
    # A tape whose phases and kickoff close are already consistent: an identity clock must not
    # change any frame, and no clock must equal the default call.
    rows = _tx([
        _fill("cI", MI, K - 600, "YES", "BUY", 0.42, 0.42, phase="pre_match", close=0.42, log=0),
        _fill("cI", MI, K + 60, "YES", "BUY", 0.44, 0.44, phase="in_play", close=0.42, log=1),
        _fill("cI", MI, K + 300, "NO", "BUY", 0.56, 0.44, phase="in_play", close=0.42, log=2),
        _fill("cI", MI, K + 900, "YES", "SELL", 0.46, 0.46, phase="in_play", close=0.42, log=3),
    ], 300)
    lci = _plausible_lifecycle(tmp_path / "lci.parquet", keys=[MI])
    tape = _write_tape_fp(tmp_path / "tape.parquet", rows)
    clock = _write_clock(tmp_path / "clock.parquet", [(r["tx"], r["timestamp"]) for r in rows])

    base = inputs.build_inputs(tape, MONTH, lifecycle_path=lci)
    none = inputs.build_inputs(tape, MONTH, lifecycle_path=lci, clock_path=None)
    timed = inputs.build_inputs(tape, MONTH, lifecycle_path=lci, clock_path=clock)
    for name in ("entries", "tokens", "snapshots"):
        assert getattr(none, name).equals(getattr(base, name)), name
        assert getattr(timed, name).equals(getattr(base, name)), name
    assert inputs.last_build_stats()["clock_used"] is True
    # Every tape row joins to the identity clock, so the clock path really ran over all of them.
    assert inputs.last_build_stats()["rows_matched"] == inputs.last_build_stats()["rows_in"] == 4
    # A clock that moves one print across kickoff (K+60 stamped at K-60) must change the output,
    # so a run that ignored clock_path could not pass this test.
    shifted_pairs = [(r["tx"], r["timestamp"]) for r in rows]
    shifted_pairs[1] = (rows[1]["tx"], K - 60)
    shifted = _write_clock(tmp_path / "shifted.parquet", shifted_pairs)
    moved = inputs.build_inputs(tape, MONTH, lifecycle_path=lci, clock_path=shifted)
    assert moved.entries.sort("ts")["phase"].to_list() == ["pre_match", "pre_match", "in_play"]
    assert base.entries.sort("ts")["phase"].to_list() == ["pre_match", "in_play", "in_play"]
    assert not moved.entries.equals(base.entries)
    inputs.build_inputs(tape, MONTH, lifecycle_path=lci)
    assert inputs.last_build_stats()["clock_used"] is False


def test_missing_clock_file_and_bad_clock_are_rejected(tmp_path, lc):
    tape = _write_tape_fp(tmp_path / "tape.parquet", _tx([
        _fill("cM", MA, K + 60, "YES", "BUY", 0.3, 0.3, phase="in_play", log=0)], 1))
    with pytest.raises(FileNotFoundError, match="absent_clock.parquet"):
        inputs.build_inputs(tape, MONTH, lifecycle_path=lc,
                            clock_path=tmp_path / "absent_clock.parquet")
    bad = tmp_path / "bad_clock.parquet"
    pl.DataFrame({"tx_fingerprint": pl.Series([1], dtype=pl.UInt64)}).write_parquet(bad)
    with pytest.raises(ValueError, match="missing columns"):
        inputs.load_clock(bad)
    dup = _write_clock(tmp_path / "dup_clock.parquet", [(7, K), (7, K + 1)])
    with pytest.raises(ValueError, match="duplicate"):
        inputs.load_clock(dup)


def test_kickoff_price_ties_on_one_second_take_the_last_log_index(tmp_path):
    rows = _tx([
        _fill("cS1", MU, K - 100, "YES", "BUY", 0.30, 0.30, phase="pre_match", log=0),
        _fill("cS1", MU, K - 100, "YES", "SELL", 0.35, 0.35, phase="pre_match", log=1),
        _fill("cS1", MU, K + 60, "YES", "BUY", 0.36, 0.36, phase="in_play", log=2),
    ], 400)
    tape = _write_tape_fp(tmp_path / "tape.parquet", rows)
    clock = _write_clock(tmp_path / "clock.parquet", [(400, K - 100), (401, K - 100), (402, K + 60)])
    lcu = _plausible_lifecycle(tmp_path / "lcu.parquet", keys=[MU])
    out = inputs.build_inputs(tape, MONTH, lifecycle_path=lcu, clock_path=clock)
    yes = out.tokens.filter(pl.col("token") == "YES")
    assert yes["kickoff_price"].to_list() == pytest.approx([0.35])


# --- round 3: ofi_30 and trend_60 --------------------------------------------------------------

MZ = "epl-zzz-yyy-2025-03-01"  # not in ALL_KEYS: _flow_build adds it to the lifecycle


def _at(frame: pl.DataFrame, t: int, token: str) -> pl.DataFrame:
    return frame.filter((pl.col("ts").dt.epoch("s") == t) & (pl.col("token") == token))


def _one(frame: pl.DataFrame, t: int, token: str, col: str):
    rows = _at(frame, t, token)
    assert rows.height == 1, (t, token, rows.height)
    return rows[col][0]


def _flow_build(tmp_path, rows: list[dict], *, drop_usd: bool = False):
    tape = _epoch_frame(_TAPE_SCHEMA, rows)
    if drop_usd:
        tape = tape.drop("usd_amount")
    tape.write_parquet(tmp_path / "tape.parquet")
    lc = _plausible_lifecycle(tmp_path / "lifecycle.parquet", keys=[*ALL_KEYS, MZ])
    return inputs.build_inputs(tmp_path / "tape.parquet", MONTH, lifecycle_path=lc).entries


def test_ofi_sign_conventions_own_row_and_same_second_exclusion(tmp_path):
    rows = [
        _fill("cF", MA, K + 900, "YES", "BUY", 0.50, 0.50, usd=3.0, log=0),   # +3 into YES
        _fill("cF", MA, K + 910, "NO", "BUY", 0.50, 0.50, usd=1.0, log=1),    # BUY NO: -1
        _fill("cF", MA, K + 920, "YES", "SELL", 0.50, 0.50, usd=2.0, log=2),  # SELL YES: -2
        _fill("cF", MA, K + 930, "NO", "SELL", 0.50, 0.50, usd=4.0, log=3),   # SELL NO: +4
        _fill("cF", MA, K + 1000, "YES", "BUY", 0.50, 0.50, usd=5.0, log=4),  # the entry itself
        _fill("cF", MA, K + 1000, "YES", "SELL", 0.50, 0.50, usd=2.0, log=5),  # same second
    ]
    e = _flow_build(tmp_path, rows)
    # YES entry at K+1000: window holds 3 - 1 - 2 + 4 = 4 over 3 + 1 + 2 + 4 = 10 USD.
    assert _one(e, K + 1000, "YES", "ofi_30") == pytest.approx(0.4)
    # NO entry at K+910 sees only the YES buy at K+900 (+3 of 3 USD) -> flipped to -1 for NO.
    assert _one(e, K + 910, "NO", "ofi_30") == pytest.approx(-1.0)
    # YES entry at K+900 has no flow in (K-900, K+900) -> null, not 0.
    assert _one(e, K + 900, "YES", "ofi_30") is None


def test_ofi_no_token_entry_flips_sign_of_the_same_flow(tmp_path):
    rows = [
        _fill("cG", MA, K + 900, "YES", "BUY", 0.50, 0.50, usd=3.0, log=0),
        _fill("cG", MA, K + 1000, "NO", "BUY", 0.50, 0.50, usd=5.0, log=1),
        _fill("cG", MA, K + 1100, "YES", "BUY", 0.50, 0.50, usd=5.0, log=2),
    ]
    e = _flow_build(tmp_path, rows)
    # NO entry at K+1000: window holds the YES buy at K+900 (+3 of 3 USD, yes-equivalent +1.0);
    # flipped for the NO token -> -1.0.
    assert _one(e, K + 1000, "NO", "ofi_30") == pytest.approx(-1.0)
    # YES entry at K+1100: window holds +3 (YES buy K+900) and -5 (NO buy K+1000, BUY NO = -1);
    # own row excluded. (3 - 5) / (3 + 5) = -0.25.
    assert _one(e, K + 1100, "YES", "ofi_30") == pytest.approx(-0.25)


def test_ofi_window_boundary_is_open_at_1800_seconds(tmp_path):
    rows = [
        _fill("cB", MU, K + 1000, "YES", "BUY", 0.50, 0.50, usd=1.0, log=0),         # the entry
        _fill("cB", MU, K - 800, "YES", "BUY", 0.50, 0.50, usd=1000.0, log=1, phase="pre_match"),
        _fill("cB", MU, K - 799, "YES", "SELL", 0.50, 0.50, usd=1.0, log=2, phase="pre_match"),
    ]
    e = _flow_build(tmp_path, rows)
    # t - 1800 = K - 800 is excluded (open), K - 799 is in: -1 of 1 USD -> -1.0, not 0.998.
    assert _one(e, K + 1000, "YES", "ofi_30") == pytest.approx(-1.0)


def test_ofi_null_when_no_usd_in_window(tmp_path):
    rows = [
        _fill("cZ", MZ, K + 1000, "YES", "BUY", 0.50, 0.50, usd=1.0, log=0),         # alone
        _fill("cY", MR, K + 500, "YES", "BUY", 0.50, 0.50, usd=0.0, log=0),          # zero USD
        _fill("cY", MR, K + 1000, "YES", "BUY", 0.50, 0.50, usd=1.0, log=1),
    ]
    e = _flow_build(tmp_path, rows)
    # No other print in cZ: the only row is the entry itself, so there is no window flow.
    assert e.filter(pl.col("condition_id") == "cZ")["ofi_30"].to_list() == [None]
    # cY: a zero-USD print in the window gives total USD 0 -> null, not a division by zero.
    assert e.filter((pl.col("condition_id") == "cY") & (pl.col("ts").dt.epoch("s") == K + 1000))[
        "ofi_30"].to_list() == [None]


def test_trend_uses_last_print_before_t_and_last_print_at_or_before_t_minus_hour(tmp_path):
    rows = [
        _fill("cT", MR, K - 3000, "YES", "SELL", 0.20, 0.20, log=0, phase="pre_match"),
        _fill("cT", MR, K - 2600, "YES", "SELL", 0.30, 0.30, log=1, phase="pre_match"),  # boundary
        _fill("cT", MR, K - 2599, "YES", "SELL", 0.35, 0.35, log=2, phase="pre_match"),  # after
        _fill("cT", MR, K + 950, "YES", "SELL", 0.50, 0.50, log=3),
        _fill("cT", MR, K + 1000, "YES", "BUY", 0.50, 0.50, log=4),                  # the entry
        _fill("cT", MR, K + 1000, "YES", "SELL", 0.90, 0.90, log=5),                 # same second
        _fill("cT", MR, K + 1000, "NO", "BUY", 0.50, 0.50, log=6),                   # NO entry
    ]
    e = _flow_build(tmp_path, rows)
    # YES: last print before K+1000 is 0.50 (K+950); last at or before K-2600 is 0.30 -> +0.20.
    assert _one(e, K + 1000, "YES", "trend_60") == pytest.approx(0.20)
    # NO token: price 1 - py, so the trend is the negative of the YES trend.
    assert _one(e, K + 1000, "NO", "trend_60") == pytest.approx(-0.20)


def test_trend_is_null_without_a_print_at_or_before_the_hour_mark(tmp_path):
    rows = [
        _fill("cN", MZ, K - 2000, "YES", "SELL", 0.30, 0.30, log=0, phase="pre_match"),  # too late
        _fill("cN", MZ, K + 1000, "YES", "BUY", 0.50, 0.50, log=1),
    ]
    e = _flow_build(tmp_path, rows)
    assert _one(e, K + 1000, "YES", "trend_60") is None


def test_order_flow_columns_exist_without_a_usd_column(tmp_path):
    rows = [
        _fill("cT", MR, K - 3000, "YES", "SELL", 0.20, 0.20, log=0, phase="pre_match"),
        _fill("cT", MR, K + 950, "YES", "SELL", 0.50, 0.50, log=1),
        _fill("cT", MR, K + 1000, "YES", "BUY", 0.50, 0.50, log=2),
    ]
    e = _flow_build(tmp_path, rows, drop_usd=True)
    assert e.columns == list(ENTRY_SCHEMA)
    assert _one(e, K + 1000, "YES", "ofi_30") is None  # no USD weights on the tape
    assert _one(e, K + 1000, "YES", "trend_60") == pytest.approx(0.30)
    assert inputs.last_build_stats()["flow_usd_column"] is False


# --- review fixes (DATA-001..004, 008, 010) ----------------------------------------------------

MK = "epl-mkr-aaa-2025-03-01"  # maker test match
MD = "epl-mkd-bbb-2025-03-01"  # maker test match whose kickoff price looks decided
MP = "epl-p0s-ttt-2025-03-01"  # coverage test with a post-end row


def test_maker_rows_pay_no_fee_and_taker_rows_pay_the_taker_fee(tmp_path):
    lcm = _plausible_lifecycle(tmp_path / "lcm.parquet", keys=[MK])
    # A taker buy and a maker buy on the same print (K+60, 0.40), plus a later taker sell.
    rows = [
        _fill("cMK", MK, K + 60, "YES", "BUY", 0.40, 0.40, phase="in_play", log=0),
        _fill("cMK", MK, K + 60, "YES", "BUY", 0.40, 0.40, phase="in_play", role="maker", log=1),
        _fill("cMK", MK, K + 300, "YES", "SELL", 0.45, 0.45, phase="in_play", log=2),
    ]
    tape = _write_tape(tmp_path / "tape.parquet", rows)
    taker = inputs.build_inputs(tape, MONTH, lifecycle_path=lcm)
    maker = inputs.build_inputs(tape, MONTH, lifecycle_path=lcm, role="maker")
    assert taker.entries["fee"].to_list() == pytest.approx([0.05 * 0.40 * 0.60])
    assert maker.entries.columns == list(ENTRY_SCHEMA)
    assert maker.entries["fee"].to_list() == [0.0]
    assert maker.entries["token"].to_list() == ["YES"]
    assert maker.entries["price"].to_list() == pytest.approx([0.40])
    # Tokens and snapshots are built from the taker price path, so they do not change with role.
    assert maker.tokens.equals(taker.tokens)
    assert maker.snapshots.equals(taker.snapshots)


def test_maker_rows_are_retimed_by_the_clock_and_unclocked_maker_rows_are_dropped(tmp_path):
    lcm = _plausible_lifecycle(tmp_path / "lcm.parquet", keys=[MK])
    rows = _tx([
        _fill("cMK", MK, K + 60, "YES", "BUY", 0.40, 0.40, phase="in_play", log=0),       # tx 700
        _fill("cMK", MK, K + 300, "YES", "SELL", 0.45, 0.45, phase="in_play", log=1),     # tx 701
        # tx 702: the tape stamps this maker fill before kickoff; the API clock says in-play.
        _fill("cMK", MK, K - 200, "YES", "BUY", 0.44, 0.44, phase="pre_match", role="maker", log=2),
        # tx 703: a maker fill with no clock row is dropped.
        _fill("cMK", MK, K + 400, "NO", "BUY", 0.58, 0.42, phase="in_play", role="maker", log=3),
    ], 700)
    tape = _write_tape_fp(tmp_path / "tape.parquet", rows)
    clock = _write_clock(tmp_path / "clock.parquet", [(700, K + 60), (701, K + 300), (702, K + 200)])
    out = inputs.build_inputs(tape, MONTH, lifecycle_path=lcm, role="maker", clock_path=clock)
    e = out.entries
    assert e.height == 1
    assert e["token"].to_list() == ["YES"]
    assert e["phase"].to_list() == ["in_play"]
    assert e["ts"].to_list()[0] == datetime.fromtimestamp(K + 200, UTC)
    assert e["fee"].to_list() == [0.0]
    stats = inputs.last_build_stats()
    assert stats["role"] == "maker"
    assert stats["maker_rows_in"] == 2
    assert stats["maker_rows_kept"] == 1


def test_maker_rows_of_a_market_decided_at_kickoff_are_absent(tmp_path):
    lcd = _plausible_lifecycle(tmp_path / "lcd.parquet", keys=[MK, MD])
    rows = [
        _fill("cMK", MK, K + 60, "YES", "BUY", 0.40, 0.40, phase="in_play", log=0),
        _fill("cMK", MK, K + 120, "YES", "BUY", 0.44, 0.44, phase="in_play", role="maker", log=1),
        _fill("cMD", MD, K + 60, "YES", "BUY", 0.99, 0.99, phase="in_play", close=0.99, log=0),
        _fill("cMD", MD, K + 120, "YES", "BUY", 0.99, 0.99, phase="in_play", role="maker",
              close=0.99, log=1),
    ]
    tape = _write_tape(tmp_path / "tape.parquet", rows)
    out = inputs.build_inputs(tape, MONTH, lifecycle_path=lcd, role="maker")
    assert out.entries["match_key"].to_list() == [MK]
    assert MD not in out.tokens["match_key"].to_list()


def test_unknown_role_raises(tape_basic, lc):
    with pytest.raises(ValueError, match="role must be"):
        inputs.build_inputs(tape_basic, MONTH, lifecycle_path=lc, role="bogus")


def test_clock_identity_is_recorded_in_build_stats(tmp_path):
    import hashlib

    lcs = _plausible_lifecycle(tmp_path / "lcs.parquet", keys=[M98, M50])
    rows98, clock98 = _block("cH", M98, 98, 2, tx0=3000)
    rows50, clock50 = _block("cN", M50, 0, 3, tx0=4000)  # no clock rows at all for cN
    tape = _write_tape_fp(tmp_path / "tape.parquet", rows98 + rows50)
    clock = _write_clock(tmp_path / "clock.parquet", clock98 + clock50)

    inputs.build_inputs(tape, MONTH, lifecycle_path=lcs, clock_path=clock)
    stats = inputs.last_build_stats()
    assert stats["clock_path"] == str(clock)
    assert stats["clock_size_bytes"] == clock.stat().st_size
    assert stats["clock_mtime_ns"] == clock.stat().st_mtime_ns
    assert stats["clock_sha256"] == hashlib.sha256(clock.read_bytes()).hexdigest()
    assert stats["clock_missing_conditions"] == ["cN"]

    inputs.build_inputs(tape, MONTH, lifecycle_path=lcs)
    stats = inputs.last_build_stats()
    assert stats["clock_used"] is False
    assert stats["clock_path"] is None
    assert stats["clock_size_bytes"] is None
    assert stats["clock_mtime_ns"] is None
    assert stats["clock_sha256"] is None
    assert stats["clock_missing_conditions"] is None


def test_post_end_rows_are_outside_the_coverage_gate(tmp_path):
    lcp = _plausible_lifecycle(tmp_path / "lcp.parquet", keys=[MP])
    rows, pairs = _block("cP", MP, 3, 0, tx0=6000)  # three gate-phase rows, all matched
    # One post-end row with no clock row: outside the gate, so coverage stays 3 / 3, not 3 / 4.
    rows += _tx([_fill("cP", MP, END + 300, "YES", "SELL", 0.90, 0.90, phase="post", log=9)], 6003)
    tape = _write_tape_fp(tmp_path / "tape.parquet", rows)
    clock = _write_clock(tmp_path / "clock.parquet", pairs)
    out = inputs.build_inputs(tape, MONTH, lifecycle_path=lcp, clock_path=clock)
    stats = inputs.last_build_stats()
    assert stats["matches_dropped_low_coverage"] == 0
    assert stats["coverage_min"] == pytest.approx(1.0)
    assert stats["rows_unmatched"] == 1  # the dropped post-end print is still counted
    assert MP in out.tokens["match_key"].to_list()


def test_last_price_same_second_prints_take_the_highest_log_index(tmp_path):
    # Two prints in the same second at ts - 3600 = K - 2600 (log 0: 0.30, log 1: 0.33). The trend
    # reads the last print at or before that second, which is the log_index-last one (0.33).
    rows = [
        _fill("cD", MR, K - 2600, "YES", "SELL", 0.30, 0.30, log=0, phase="pre_match"),
        _fill("cD", MR, K - 2600, "YES", "SELL", 0.33, 0.33, log=1, phase="pre_match"),
        _fill("cD", MR, K + 950, "YES", "SELL", 0.50, 0.50, log=2),
        _fill("cD", MR, K + 1000, "YES", "BUY", 0.50, 0.50, log=3),
    ]
    e = _flow_build(tmp_path, rows)
    assert _one(e, K + 1000, "YES", "trend_60") == pytest.approx(0.50 - 0.33)
