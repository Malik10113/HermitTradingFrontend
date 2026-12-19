"""edge2 maker tests (atom-owned; extend, do not delete the import smoke test).

Synthetic tapes and lifecycles only: nothing here reads the network, the sibling repo or var/.
Match keys end with the kickoff date (YYYY-MM-DD) as in the real match_key format."""

from __future__ import annotations

from datetime import UTC, datetime

import polars as pl
import pytest

from backend.data.challenge.edge2 import inputs, maker
from backend.data.challenge.edge2.contracts import ENTRY_SCHEMA, ESTIMATE_SCHEMA

K1 = int(datetime(2025, 3, 1, 12, 0, tzinfo=UTC).timestamp())  # kickoff of M1, epoch s
K2 = int(datetime(2025, 4, 1, 12, 0, tzinfo=UTC).timestamp())  # kickoff of M2, epoch s
M1 = "epl-m1-aaa-2025-03-01"
M2 = "epl-m2-bbb-2025-04-01"
C1, C2 = "c1", "c2"
MONTHS = ["2025-03", "2025-04"]

_COLS = [
    "condition_id", "match_key", "leg", "league", "timestamp", "log_index", "role", "side",
    "token_symbol", "exec_price", "price_yes", "phase", "actual_kickoff_utc", "actual_end_utc",
    "close_price_yes", "token_settlement", "yes_settlement", "settlement_known",
]


def test_maker_imports():
    assert maker.__doc__


def _row(cond: str, match: str, kick: int, t: int, token: str, side: str, price: float,
         price_yes: float, *, phase: str = "in_play", role: str = "taker", log: int = 0,
         tx: int | None = None) -> dict:
    """One tape row. ``close_price_yes`` is 0.40 (so YES kickoff 0.40, NO kickoff 0.60) and the
    YES condition settles to 1 (so the YES token outcome is 1 and the NO token outcome is 0)."""
    row = {
        "condition_id": cond, "match_key": match, "leg": "home", "league": "EPL",
        "timestamp": t, "log_index": log, "role": role, "side": side, "token_symbol": token,
        "exec_price": price, "price_yes": price_yes, "phase": phase,
        "actual_kickoff_utc": kick, "actual_end_utc": kick + 7200, "close_price_yes": 0.40,
        "token_settlement": 1.0 if token == "YES" else 0.0, "yes_settlement": 1.0,
        "settlement_known": True,
    }
    if tx is not None:
        row["tx"] = tx
    return row


def _write_tape(path, rows: list[dict]):
    """Tape parquet with epoch kickoff/end converted to UTC datetimes; an optional ``tx`` key
    becomes the UInt64 ``tx_fingerprint`` column."""
    plain = [{k: v for k, v in r.items() if k != "tx"} for r in rows]
    frame = pl.DataFrame(plain).select(_COLS).with_columns(
        pl.from_epoch(pl.col("actual_kickoff_utc"), time_unit="s").dt.replace_time_zone("UTC")
        .cast(pl.Datetime("us", "UTC")),
        pl.from_epoch(pl.col("actual_end_utc"), time_unit="s").dt.replace_time_zone("UTC")
        .cast(pl.Datetime("us", "UTC")),
    )
    if any("tx" in r for r in rows):
        frame = frame.with_columns(
            pl.Series("tx_fingerprint", [r["tx"] for r in rows], dtype=pl.UInt64))
    frame.write_parquet(path)
    return path


def _write_lifecycle(path, rows: list[tuple[str, int, int]]):
    pl.DataFrame({
        "match_key": [r[0] for r in rows],
        "actual_kickoff_utc": [r[1] for r in rows],
        "actual_end_utc": [r[2] for r in rows],
    }).with_columns(
        pl.from_epoch(pl.col("actual_kickoff_utc"), time_unit="s").dt.replace_time_zone("UTC")
        .cast(pl.Datetime("us", "UTC")),
        pl.from_epoch(pl.col("actual_end_utc"), time_unit="s").dt.replace_time_zone("UTC")
        .cast(pl.Datetime("us", "UTC")),
    ).write_parquet(path)
    return path


def _write_clock(path, pairs: list[tuple[int, int]]):
    pl.DataFrame({
        "tx_fingerprint": pl.Series([t for t, _ in pairs], dtype=pl.UInt64),
        "api_ts": pl.Series([a for _, a in pairs], dtype=pl.Int64),
        "n_api_rows": pl.Series([1] * len(pairs), dtype=pl.Int64),
        "conflict": pl.Series([False] * len(pairs), dtype=pl.Boolean),
    }).write_parquet(path)
    return path


def _match_rows(cond: str, match: str, kick: int, *, maker_extra: bool = False) -> list[dict]:
    """Per match: a taker YES buy, maker YES pre-match buy (price 0.30), maker NO in-play buy
    (price 0.55), a maker YES sell (excluded), and a taker NO buy (excluded in maker mode)."""
    rows = [
        _row(cond, match, kick, kick + 60, "YES", "BUY", 0.40, 0.40, log=0),
        _row(cond, match, kick, kick - 600, "YES", "BUY", 0.30, 0.30, phase="pre_match",
             role="maker", log=1),
        _row(cond, match, kick, kick + 120, "NO", "BUY", 0.55, 0.45, role="maker", log=2),
        _row(cond, match, kick, kick + 200, "YES", "SELL", 0.42, 0.42, role="maker", log=3),
        _row(cond, match, kick, kick + 300, "NO", "BUY", 0.58, 0.42, log=4),
    ]
    if maker_extra:  # a second maker NO buy, only ever present on the 2025-04 match
        rows.append(_row(cond, match, kick, kick + 500, "NO", "BUY", 0.35, 0.65, role="maker",
                         log=5))
    return rows


@pytest.fixture()
def two_months(tmp_path):
    rows = _match_rows(C1, M1, K1) + _match_rows(C2, M2, K2, maker_extra=True)
    tape = _write_tape(tmp_path / "tape.parquet", rows)
    lc = _write_lifecycle(tmp_path / "lc.parquet", [(M1, K1, K1 + 7200), (M2, K2, K2 + 7200)])
    return tape, lc


def _entries_for(frame: pl.DataFrame, match: str) -> pl.DataFrame:
    return frame.filter(pl.col("match_key") == match).sort(["token", "minute"])


# --- selection: maker vs taker ---------------------------------------------------------------

def test_role_must_be_taker_or_maker(two_months):
    tape, lc = two_months
    with pytest.raises(ValueError, match="role must be 'taker' or 'maker'"):
        inputs.build_inputs(tape, MONTHS, lifecycle_path=lc, role="both")


def test_default_role_is_taker_and_excludes_maker_rows(two_months):
    tape, lc = two_months
    default = inputs.build_inputs(tape, MONTHS, lifecycle_path=lc)
    explicit = inputs.build_inputs(tape, MONTHS, lifecycle_path=lc, role="taker")
    assert default.entries.equals(explicit.entries)
    assert default.tokens.equals(explicit.tokens)
    assert default.snapshots.equals(explicit.snapshots)
    assert "role" not in inputs.last_build_stats()
    # Taker BUYs only: the maker YES pre-match buy at 0.30 is not an entry.
    assert default.entries.filter(pl.col("price") == 0.30).height == 0
    assert default.entries.filter(pl.col("price") == 0.58).height == 2  # one taker NO buy per match


def test_maker_entries_are_maker_buys_with_zero_fee(two_months):
    tape, lc = two_months
    taker = inputs.build_inputs(tape, MONTHS, lifecycle_path=lc)
    maker_in = inputs.build_inputs(tape, MONTHS, lifecycle_path=lc, role="maker")
    e = maker_in.entries
    assert e.columns == list(ENTRY_SCHEMA)
    # Only maker BUYs survive: the maker YES sell and the taker NO buy are out.
    # M1: YES pre 0.30, NO in-play 0.55. M2: the same two plus NO in-play 0.35.
    assert sorted(e["price"].to_list()) == [0.30, 0.30, 0.35, 0.55, 0.55]
    assert e.filter(pl.col("price") == 0.58).height == 0
    assert e["fee"].to_list() == [0.0] * e.height
    m1 = _entries_for(e, M1)  # sorted by token, then minute: NO first
    assert m1["token"].to_list() == ["NO", "YES"]
    assert m1["phase"].to_list() == ["in_play", "pre_match"]
    assert m1["minute"].to_list() == pytest.approx([2.0, -10.0])
    # Edge per share is outcome - price - 0: YES buy at 0.30 settled to 1 gives 0.70.
    yes_pre = m1.filter((pl.col("token") == "YES") & (pl.col("phase") == "pre_match"))
    assert yes_pre["outcome"].to_list() == [1.0]
    assert (yes_pre["outcome"] - yes_pre["price"] - yes_pre["fee"]).to_list() == pytest.approx([0.70])
    # Price path is unchanged by the role: tokens and snapshots are the taker build.
    assert maker_in.tokens.equals(taker.tokens)
    assert maker_in.snapshots.equals(taker.snapshots)


def test_maker_reference_prices_come_from_the_taker_path(tmp_path):
    rows = [
        _row(C1, M1, K1, K1 + 1000, "YES", "BUY", 0.50, 0.50, log=0),
        _row(C1, M1, K1, K1 + 1120, "YES", "SELL", 0.60, 0.60, log=1),
        _row(C1, M1, K1, K1 + 1000, "YES", "BUY", 0.50, 0.50, role="maker", log=2),
    ]
    tape = _write_tape(tmp_path / "tape.parquet", rows)
    lc = _write_lifecycle(tmp_path / "lc.parquet", [(M1, K1, K1 + 7200)])
    e = inputs.build_inputs(tape, ["2025-03"], lifecycle_path=lc, role="maker").entries
    assert e.height == 1
    # The only later taker print at or before entry+2 min is 0.60 at +120 s: it is in the window.
    assert e["ref_price_2"].to_list() == pytest.approx([0.60])
    # The entry's own taker print (same second) is never its reference; +10 min has no print.
    assert e["ref_price_10"].to_list() == [None]
    assert e["fee"].to_list() == [0.0]


def test_maker_role_without_maker_rows_is_empty_and_typed(tmp_path):
    rows = _match_rows(C1, M1, K1)
    rows = [r for r in rows if r["role"] == "taker"]
    tape = _write_tape(tmp_path / "tape.parquet", rows)
    lc = _write_lifecycle(tmp_path / "lc.parquet", [(M1, K1, K1 + 7200)])
    out = inputs.build_inputs(tape, ["2025-03"], lifecycle_path=lc, role="maker")
    assert out.entries.height == 0
    assert out.entries.columns == list(ENTRY_SCHEMA)
    assert out.tokens.height == 2  # the price path still exists


def test_maker_clock_retimes_maker_rows_and_drops_unmatched(tmp_path):
    rows = [
        _row(C1, M1, K1, K1 + 30, "YES", "BUY", 0.40, 0.40, log=0, tx=500),
        # Tape says 10 min before kickoff; the API clock says 1 min after.
        _row(C1, M1, K1, K1 - 600, "YES", "BUY", 0.42, 0.42, phase="pre_match", role="maker",
             log=1, tx=501),
        # No clock row: dropped.
        _row(C1, M1, K1, K1 - 500, "YES", "BUY", 0.43, 0.43, phase="pre_match", role="maker",
             log=2, tx=502),
    ]
    tape = _write_tape(tmp_path / "tape.parquet", rows)
    clock = _write_clock(tmp_path / "clock.parquet", [(500, K1 + 30), (501, K1 + 60)])
    lc = _write_lifecycle(tmp_path / "lc.parquet", [(M1, K1, K1 + 7200)])
    out = inputs.build_inputs(tape, ["2025-03"], lifecycle_path=lc, clock_path=clock, role="maker")
    e = out.entries
    assert e.height == 1
    assert e["phase"].to_list() == ["in_play"]
    assert e["minute"].to_list() == pytest.approx([1.0])
    assert e["price"].to_list() == [0.42]
    assert e["ts"].to_list()[0] == datetime.fromtimestamp(K1 + 60, UTC)
    stats = inputs.last_build_stats()
    assert stats["role"] == "maker"
    assert stats["maker_rows_in"] == 2
    assert stats["maker_rows_kept"] == 1


# --- maker methods ---------------------------------------------------------------------------

def _methods():
    settle, clv = maker.METHODS
    return settle, clv


def test_method_names_and_estimands(two_months):
    tape, lc = two_months
    full = inputs.build_inputs(tape, MONTHS, lifecycle_path=lc, role="maker")
    settle, clv = _methods()
    assert (settle.name, clv.name) == ("maker_settle", "maker_clv")
    assert settle.phase == "both" and clv.phase == "pre_match"
    cfg = {"maker_entries": full.entries}
    s_out = settle.estimate(settle.fit(full, cfg), full, cfg)
    c_out = clv.estimate(clv.fit(full, cfg), full, cfg)
    assert set(s_out["estimand"].to_list()) == {"maker_realised"}
    assert set(c_out["estimand"].to_list()) == {"maker_clv_identity"}
    assert set(s_out["method"].to_list()) == {"maker_settle"}
    assert set(c_out["method"].to_list()) == {"maker_clv"}
    assert s_out.columns == list(ESTIMATE_SCHEMA) and c_out.columns == list(ESTIMATE_SCHEMA)


def test_fit_returns_none(two_months):
    tape, lc = two_months
    full = inputs.build_inputs(tape, MONTHS, lifecycle_path=lc, role="maker")
    settle, clv = _methods()
    for m in (settle, clv):
        assert m.fit(full, {"maker_entries": full.entries}) is None


def test_methods_filter_maker_entries_to_test_months(two_months):
    tape, lc = two_months
    full = inputs.build_inputs(tape, MONTHS, lifecycle_path=lc, role="maker")
    settle, _ = _methods()
    cfg = {"maker_entries": full.entries}
    # Maker entries per match: M1 has 2 (after the zero-fee filter), M2 has 3 (one extra NO buy).
    assert full.entries.filter(pl.col("month") == "2025-03").height == 2
    assert full.entries.filter(pl.col("month") == "2025-04").height == 3

    def total_entries(test: inputs.Inputs) -> int:
        out = settle.estimate(None, test, cfg)
        return int(out["n_entries"].sum()) if out.height else 0

    assert total_entries(full.restrict({"2025-03"})) == 2
    assert total_entries(full.restrict({"2025-04"})) == 3
    assert total_entries(full) == 5


def test_maker_settle_realised_edge_and_clv_identity_values(two_months):
    tape, lc = two_months
    full = inputs.build_inputs(tape, ["2025-03"], lifecycle_path=lc, role="maker")
    settle, clv = _methods()
    cfg = {"maker_entries": full.entries}
    s = settle.estimate(None, full, cfg)
    # Cell (0.25-0.35, pre:0-15): YES buy at 0.30 settled to 1 -> 0.70 per share, 1 match.
    cell = s.filter((pl.col("price_band") == "0.25-0.35") & (pl.col("timing") == "pre:0-15"))
    assert cell["edge"].to_list() == pytest.approx([0.70])
    assert cell["n_matches"].to_list() == [1]
    # Cell (0.50-0.65, inplay:0-30): NO buy at 0.55 settled to 0 -> -0.55.
    cell_in = s.filter((pl.col("price_band") == "0.50-0.65") & (pl.col("timing") == "inplay:0-30"))
    assert cell_in["edge"].to_list() == pytest.approx([-0.55])
    # CLV identity, pre-match only: kickoff YES 0.40 - maker buy 0.30 - fee 0 = 0.10.
    c = clv.estimate(None, full, cfg)
    assert c["price_band"].to_list() == ["0.25-0.35"]
    assert c["timing"].to_list() == ["pre:0-15"]
    assert c["edge"].to_list() == pytest.approx([0.10])
    assert c["n_matches"].to_list() == [1]


def test_every_maker_row_states_the_fill_and_bounce_caveat(two_months):
    # RES-004 / DATA-004: passive fills only, and maker CLV includes bid-ask bounce.
    tape, lc = two_months
    full = inputs.build_inputs(tape, MONTHS, lifecycle_path=lc, role="maker")
    settle, clv = _methods()
    cfg = {"maker_entries": full.entries}
    s = settle.estimate(None, full, cfg)
    c = clv.estimate(None, full, cfg)
    assert s.height > 0 and c.height > 0  # the check below must not pass on empty frames
    assert maker.MAKER_NOTE == ("passive fills only (conditional on being filled; queue position "
                                "and unfilled orders unobserved); maker CLV includes bid-ask bounce")
    for frame in (s, c):
        assert all(maker.MAKER_NOTE in note for note in frame["note"].to_list())
        assert all(note.startswith("maker;fee=0;") for note in frame["note"].to_list())


def test_empty_test_months_give_empty_estimates(two_months):
    tape, lc = two_months
    full = inputs.build_inputs(tape, MONTHS, lifecycle_path=lc, role="maker")
    settle, clv = _methods()
    cfg = {"maker_entries": full.entries}
    no_month = inputs.Inputs(entries=full.entries.head(0), tokens=full.tokens.head(0),
                             snapshots=full.snapshots.head(0))
    assert no_month.months() == []
    assert settle.estimate(None, no_month, cfg).height == 0
    assert clv.estimate(None, no_month, cfg).height == 0


def test_missing_maker_entries_raise_keyerror(two_months):
    tape, lc = two_months
    full = inputs.build_inputs(tape, MONTHS, lifecycle_path=lc, role="maker")
    settle, clv = _methods()
    for m in (settle, clv):
        with pytest.raises(KeyError, match="maker_entries"):
            m.fit(full, {})
        with pytest.raises(KeyError, match="maker_entries"):
            m.estimate(None, full, {})
