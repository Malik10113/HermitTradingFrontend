"""edge2 inputs tests (atom-owned; extend, do not delete the import smoke test).

Synthetic tapes and event files only: nothing here reads the network, the sibling repo or var/."""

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
END = K + 7200  # actual end, two hours later
MONTH = ["2025-03"]

_TAPE_SCHEMA = {
    "condition_id": pl.Utf8, "match_key": pl.Utf8, "leg": pl.Utf8, "league": pl.Utf8,
    "timestamp": pl.Int64, "log_index": pl.Int32, "role": pl.Utf8, "side": pl.Utf8,
    "token_symbol": pl.Utf8, "exec_price": pl.Float64, "price_yes": pl.Float64, "phase": pl.Utf8,
    "actual_kickoff_utc": pl.Datetime("us", "UTC"), "actual_end_utc": pl.Datetime("us", "UTC"),
    "close_price_yes": pl.Float64, "token_settlement": pl.Float64, "yes_settlement": pl.Float64,
    "settlement_known": pl.Boolean,
}


def _fill(cond: str, match: str, t: int, token: str, side: str, price: float, price_yes: float,
          *, phase: str = "in_play", kick: int = K, end: int = END, close: float = 0.40,
          yes_settle: float = 1.0, role: str = "taker", log: int = 0, known: bool = True) -> dict:
    """One tape row. ``price`` is the row's token price; ``price_yes`` the YES print at ``t``."""
    tok_settle = yes_settle if token == "YES" else 1.0 - yes_settle
    return {
        "condition_id": cond, "match_key": match, "leg": "home", "league": "EPL",
        "timestamp": t, "log_index": log, "role": role, "side": side, "token_symbol": token,
        "exec_price": price, "price_yes": price_yes, "phase": phase,
        "actual_kickoff_utc": kick, "actual_end_utc": end, "close_price_yes": close,
        "token_settlement": tok_settle, "yes_settlement": yes_settle, "settlement_known": known,
    }


def _write_tape(path, rows: list[dict]):
    # Kickoff/end are epoch seconds in the helper rows; convert to UTC datetimes like the real tape.
    raw = {**_TAPE_SCHEMA, "actual_kickoff_utc": pl.Int64, "actual_end_utc": pl.Int64}
    frame = pl.DataFrame({c: [r[c] for r in rows] for c in raw}, schema=raw)
    frame = frame.with_columns(
        pl.from_epoch(pl.col("actual_kickoff_utc"), time_unit="s").dt.replace_time_zone("UTC")
        .cast(pl.Datetime("us", "UTC")),
        pl.from_epoch(pl.col("actual_end_utc"), time_unit="s").dt.replace_time_zone("UTC")
        .cast(pl.Datetime("us", "UTC")),
    )
    frame.write_parquet(path)
    return path


def _ref_rows() -> list[dict]:
    """Condition cR: YES and NO entries at K+1000; prints at K+820 (0.30) and K+1120 (0.60)."""
    return [
        _fill("cR", "mR", K + 1000, "YES", "BUY", 0.50, 0.50, log=0),
        _fill("cR", "mR", K + 1000, "NO", "BUY", 0.50, 0.50, log=1),
        _fill("cR", "mR", K + 820, "YES", "SELL", 0.30, 0.30, log=2),
        _fill("cR", "mR", K + 1120, "YES", "SELL", 0.60, 0.60, log=3),
    ]


@pytest.fixture()
def tape_basic(tmp_path):
    rows = [
        # cA: pre-match and in-play entries, SELL row, maker row, and a NO buy
        _fill("cA", "mA", K - 600, "YES", "BUY", 0.41, 0.40, phase="pre_match", log=0),
        _fill("cA", "mA", K + 60, "NO", "BUY", 0.55, 0.45, phase="in_play", log=1),
        _fill("cA", "mA", K + 90, "YES", "SELL", 0.44, 0.44, phase="in_play", log=2),
        _fill("cA", "mA", K + 100, "YES", "BUY", 0.44, 0.44, phase=None, log=3),
        _fill("cA", "mA", K + 110, "YES", "BUY", 0.44, 0.44, phase="post", log=4),
        _fill("cA", "mA", K + 120, "YES", "BUY", 0.44, 0.44, phase="in_play", role="maker", log=5),
        _fill("cA", "mA", K + 130, "YES", "BUY", 0.44, 0.44, phase="in_play", known=False, log=6),
        # cU: a second match with no events at all
        _fill("cU", "mU", K + 500, "YES", "BUY", 0.30, 0.30, phase="in_play", log=0),
        # cX: a condition whose kickoff falls in 2026 is not in the list of months below
        _fill("cX", "mX", K - 300, "YES", "BUY", 0.30, 0.30, phase="pre_match", log=0),
    ]
    for r in rows:
        if r["condition_id"] == "cX":
            r["actual_kickoff_utc"] = K + 365 * 86400  # 2026-03-01, excluded by the month filter
            r["actual_end_utc"] = K + 365 * 86400 + 7200
    return _write_tape(tmp_path / "tape.parquet", rows)


def test_inputs_imports():
    assert inputs.__doc__


def test_entries_only_taker_buy_pre_or_inplay(tape_basic):
    out = inputs.build_inputs(tape_basic, ["2025-03"])
    e = out.entries.sort("ts")
    assert e.columns == list(ENTRY_SCHEMA)
    # mA: YES pre_match BUY, NO in_play BUY; SELL, phase None, post, maker, and unknown-settle are out.
    # mU: YES in_play BUY kept. mX is outside 2025-03 (kickoff 2026) and is excluded.
    assert e["match_key"].to_list() == ["mA", "mA", "mU"]
    assert e["token"].to_list() == ["YES", "NO", "YES"]
    assert e["phase"].to_list() == ["pre_match", "in_play", "in_play"]
    assert e["minute"].to_list() == pytest.approx([-10.0, 1.0, 500 / 60])
    assert e["month"].unique().to_list() == ["2025-03"]


def test_no_token_price_conversion_and_fee(tape_basic):
    out = inputs.build_inputs(tape_basic, MONTH)
    no = out.entries.filter(pl.col("token") == "NO")
    assert no["price"].to_list() == [0.55]
    assert no["fee"].to_list() == pytest.approx([0.05 * 0.55 * 0.45])
    assert no["outcome"].to_list() == [0.0]  # NO token settles to 1 - yes_settlement (= 0)
    assert no["kickoff_price"].to_list() == pytest.approx([0.60])  # 1 - close_price_yes


def test_tokens_cover_both_tokens_of_kept_conditions(tape_basic):
    out = inputs.build_inputs(tape_basic, MONTH)
    t = out.tokens.sort(["condition_id", "token"])
    assert t.columns == list(TOKEN_SCHEMA)
    assert t["condition_id"].to_list() == ["cA", "cA", "cU", "cU"]
    assert t["token"].to_list() == ["NO", "YES", "NO", "YES"]
    assert t.filter(pl.col("condition_id") == "cA")["kickoff_price"].to_list() == pytest.approx(
        [0.60, 0.40])
    assert t.filter(pl.col("token") == "NO")["outcome"].to_list() == [0.0, 0.0]


def test_ref_price_window(tmp_path):
    rows = _ref_rows()
    # Own-row case: entry at K+2000 whose only print is itself -> no later print, so null.
    rows.append(_fill("cS", "mS", K + 2000, "YES", "BUY", 0.50, 0.50, log=0))
    # After-end case: entry at END-60 with a print at END-30; target END+60 is past the end.
    rows.append(_fill("cE", "mE", END - 60, "YES", "BUY", 0.50, 0.50, log=0))
    rows.append(_fill("cE", "mE", END - 30, "YES", "SELL", 0.20, 0.20, log=1))
    # Boundary case on condition cB: entry at K+1000; its only later print is K+1300 = ts + 300.
    # h=5 target is K+1300, so that print is included (t+h); h=10 target K+1600 has the same print
    # at exactly target - 300, so it is excluded.
    rows.append(_fill("cB", "mB", K + 1000, "YES", "BUY", 0.50, 0.50, log=0))
    rows.append(_fill("cB", "mB", K + 1300, "YES", "SELL", 0.30, 0.30, log=1))
    path = _write_tape(tmp_path / "tape.parquet", rows)
    out = inputs.build_inputs(path, MONTH)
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


def test_snapshot_step_and_stale_drop(tmp_path):
    path = _write_tape(tmp_path / "tape.parquet", _ref_rows())
    out = inputs.build_inputs(path, MONTH)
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


def test_score_asof_with_goal_and_uncovered_null(tmp_path):
    tape = _write_tape(tmp_path / "tape.parquet", _ref_rows() + [
        _fill("cU", "mU", K + 500, "YES", "BUY", 0.30, 0.30, log=0),
        _fill("cU", "mU", K + 1500, "YES", "SELL", 0.35, 0.35, log=1),
    ])
    events = pl.DataFrame({
        "match_key": ["mR", "mR", "mR"],
        "event_ts_s": [K, K + 1200, K + 1800],
        "minute": [0.0, 20.0, 30.0],
        "kind": ["kickoff", "goal", "halftime"],
        "is_home": [None, True, None],
        "home_score": [0, 1, 1],
        "away_score": [0, 0, 0],
    }, schema=EVENT_SCHEMA)
    ev_path = tmp_path / "events.parquet"
    events.write_parquet(ev_path)
    out = inputs.build_inputs(tape, MONTH, events_path=ev_path)
    assert out.events is not None and out.events.columns == list(EVENT_SCHEMA)
    s = out.snapshots
    # Snapshot at K+1140 (k=19) sees the kickoff score; K+1200 (k=20) sees the goal.
    k19 = s.filter((pl.col("match_key") == "mR") & (pl.col("token") == "YES")
                   & (pl.col("minute") == 19.0))
    k20 = s.filter((pl.col("match_key") == "mR") & (pl.col("token") == "YES")
                   & (pl.col("minute") == 20.0))
    assert (k19["home_score"][0], k19["away_score"][0]) == (0, 0)
    assert (k20["home_score"][0], k20["away_score"][0]) == (1, 0)
    # Entry at K+1000 is after kickoff and before the goal -> 0-0.
    e = out.entries.filter(pl.col("match_key") == "mR")
    assert e["home_score"].to_list() == [0, 0]
    # mU has no event rows: uncovered, so scores are null everywhere.
    u = out.entries.filter(pl.col("match_key") == "mU")
    assert u["home_score"].to_list() == [None]
    um = out.snapshots.filter(pl.col("match_key") == "mU")
    assert um.height > 0
    assert um["home_score"].null_count() == um.height


def test_no_events_path_means_null_scores_and_no_events(tape_basic):
    out = inputs.build_inputs(tape_basic, MONTH)
    assert out.events is None
    assert out.entries["home_score"].null_count() == out.entries.height
    assert out.snapshots["away_score"].null_count() == out.snapshots.height


def test_2026_month_raises(tape_basic):
    with pytest.raises(ValueError, match="2026-01"):
        inputs.build_inputs(tape_basic, ["2025-03", "2026-01"])


def test_missing_paths_raise_naming_the_path(tape_basic, tmp_path):
    missing = tmp_path / "nope.parquet"
    with pytest.raises(FileNotFoundError, match="absent_tape.parquet"):
        inputs.build_inputs(tmp_path / "absent_tape.parquet", MONTH)
    with pytest.raises(FileNotFoundError, match="nope.parquet"):
        inputs.build_inputs(tape_basic, MONTH, events_path=missing)


def test_outside_filtered_to_kept_matches_and_history_passthrough(tape_basic, tmp_path):
    outside = pl.DataFrame({
        "match_key": ["mA", "mZ"], "source": ["pinnacle", "pinnacle"],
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
    out = inputs.build_inputs(tape_basic, MONTH, outside_path=op, outside_history_path=hp)
    assert out.outside is not None and out.outside["match_key"].to_list() == ["mA"]
    assert out.outside.columns == list(OUTSIDE_SCHEMA)
    assert out.outside_history is not None and out.outside_history.height == 1
    assert out.outside_history.columns == list(OUTSIDE_HISTORY_SCHEMA)
