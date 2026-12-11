"""Duplicate-position skip audit: pure-model tests on synthetic frames.

Every frame here is hand-built.  No test reads the tape, the panel artifact or
the sibling data repository; the one engine parity test runs
``model.simulate_fills`` on a tiny synthetic print set only.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import random
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade import duplicate_audit, model

WALLET = model.COHORT_B_WALLETS[0]
OTHER = "0x" + "11" * 20
CONDITION = "cond-1"


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_duplicate_audit.py"
    spec = importlib.util.spec_from_file_location(
        "htf_copy_trade_duplicate_audit", path
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


def _signal(
    *,
    timestamp: int,
    token_id: int = 0,
    token_symbol: str = "YES",
    price: float = 0.4,
    cost: float = 1_000.0,
    filled: bool = False,
    wallet: str = WALLET,
    decision_month: str = "all",
    cohort: str | None = None,
    delay: int | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "wallet": wallet,
        "condition_id": CONDITION,
        "token_symbol": token_symbol,
        "token_id": token_id,
        "timestamp": timestamp,
        "signal_price": price,
        "signal_cost_usd": cost,
        "decision_month": decision_month,
        "window_end": timestamp + 10_000,
        "filled": filled,
    }
    if cohort is not None:
        row["cohort"] = cohort
    if delay is not None:
        row["delay_seconds"] = delay
    return row


def _signals(rows: list[dict[str, Any]]) -> pl.DataFrame:
    frame = pl.DataFrame(rows)
    schema = {
        "wallet": pl.String,
        "condition_id": pl.String,
        "token_symbol": pl.String,
        "token_id": pl.Int32,
        "timestamp": pl.Int64,
        "signal_price": pl.Float64,
        "signal_cost_usd": pl.Float64,
        "decision_month": pl.String,
        "window_end": pl.Int64,
        "filled": pl.Boolean,
    }
    frame = frame.with_columns(
        pl.col("token_id").cast(pl.Int32),
        pl.col("timestamp").cast(pl.Int64),
        pl.col("signal_price").cast(pl.Float64),
        pl.col("signal_cost_usd").cast(pl.Float64),
        pl.col("window_end").cast(pl.Int64),
        pl.col("filled").cast(pl.Boolean),
    )
    for column, dtype in schema.items():
        if column not in frame.columns:
            frame = frame.with_columns(pl.lit(None, dtype=dtype).alias(column))
    return frame


#: Five-signal fixture: one first fill on YES, an add-while-open, a second skip
#: at the same timestamp (a true duplicate), a re-entry after the exit, and an
#: opposite-token (NO) fill while the YES position is still open.
def _five_signal_fixture() -> pl.DataFrame:
    return _signals(
        [
            _signal(timestamp=1_000, token_id=0, token_symbol="YES", price=0.40, cost=1_000.0, filled=True),
            _signal(timestamp=1_060, token_id=0, token_symbol="YES", price=0.45, cost=500.0),
            _signal(timestamp=1_060, token_id=0, token_symbol="YES", price=0.46, cost=400.0),
            _signal(timestamp=1_500, token_id=1, token_symbol="NO", price=0.60, cost=300.0, filled=True),
            _signal(timestamp=2_500, token_id=0, token_symbol="YES", price=0.50, cost=450.0),
        ]
    )


EXITS = {(WALLET, 0): 2_000, (WALLET, 1): 3_000}


def test_five_signal_labels() -> None:
    audit = duplicate_audit.classify_signals(_five_signal_fixture(), exit_by_key=EXITS)
    assert audit.height == 5
    assert audit.columns == list(duplicate_audit.SKIP_COLUMNS)
    ordered = audit.sort("timestamp", maintain_order=True)

    first, add, dup, opposite, reentry = ordered.iter_rows(named=True)

    assert (first["outcome"], first["position_state_at_skip"]) == ("filled_first", None)
    assert first["is_true_duplicate"] is False and first["is_reentry"] is False
    assert first["opposite_token_open"] is False
    assert first["skip_reason"] == "first_fill"
    assert first["exec_price"] == pytest.approx(0.40)
    # No engine fill values supplied: shares are derived from the signal notional.
    assert first["shares"] == pytest.approx(1_000.0 / 0.40)

    assert add["outcome"] == "skipped_duplicate"
    assert add["position_state_at_skip"] == "open"
    assert add["is_true_duplicate"] is True and add["is_reentry"] is False
    assert add["skip_reason"] == "duplicate_position"
    # A skip has no fill: price/notional are the signal's, shares stay null.
    assert add["exec_price"] == pytest.approx(0.45)
    assert add["cost_usd"] == pytest.approx(500.0)
    assert add["shares"] is None

    assert dup["outcome"] == "skipped_duplicate"
    assert dup["position_state_at_skip"] == "open"
    assert dup["is_true_duplicate"] is True

    assert opposite["outcome"] == "filled_first"
    assert opposite["opposite_token_open"] is True
    assert opposite["token_id"] == 1

    assert reentry["outcome"] == "skipped_duplicate"
    assert reentry["position_state_at_skip"] == "closed"
    assert reentry["is_reentry"] is True and reentry["is_true_duplicate"] is False
    # The NO position (token_id 1) is still open at 2_500.
    assert reentry["opposite_token_open"] is True


def test_cohort_and_delay_defaults_and_overrides() -> None:
    derived = duplicate_audit.classify_signals(_five_signal_fixture(), exit_by_key=EXITS)
    assert set(derived["cohort"].to_list()) == {"B"}
    assert derived["delay_seconds"].to_list() == [None] * 5

    explicit = duplicate_audit.classify_signals(
        _signals(
            [
                _signal(
                    timestamp=1_000,
                    filled=True,
                    cohort="A",
                    delay=300,
                    decision_month="2025-06",
                )
            ]
        )
    )
    assert explicit["cohort"].to_list() == ["A"]
    assert explicit["delay_seconds"].to_list() == [300]


def test_missing_exit_map_reports_unknown_state() -> None:
    audit = duplicate_audit.classify_signals(_five_signal_fixture())
    skips = audit.filter(pl.col("outcome") == "skipped_duplicate")
    assert set(skips["position_state_at_skip"].to_list()) == {"unknown"}
    assert skips["is_true_duplicate"].sum() == 0
    assert skips["is_reentry"].sum() == 0


def test_key_without_recorded_exit_is_open() -> None:
    audit = duplicate_audit.classify_signals(
        _five_signal_fixture(), exit_by_key={(WALLET, 1): 3_000}
    )
    yes_skips = audit.filter(
        (pl.col("outcome") == "skipped_duplicate") & (pl.col("token_id") == 0)
    )
    assert set(yes_skips["position_state_at_skip"].to_list()) == {"open"}


def test_engine_counter_parity_and_mismatch() -> None:
    frame = _five_signal_fixture()
    matching = {"duplicate_position": 3, "filled": 2}
    audit = duplicate_audit.classify_signals(
        frame, engine_counters=matching, exit_by_key=EXITS
    )
    assert audit.filter(pl.col("outcome") == "filled_first").height == 2
    assert audit.filter(pl.col("outcome") == "skipped_duplicate").height == 3

    with pytest.raises(ValueError, match="disagrees with the engine counters"):
        duplicate_audit.classify_signals(
            frame,
            engine_counters={"duplicate_position": 2, "filled": 2},
            exit_by_key=EXITS,
        )


def _panel(rows: list[dict[str, Any]]) -> pl.DataFrame:
    return pl.DataFrame(
        rows,
        schema={
            "wallet": pl.String,
            "token_id": pl.Int32,
            "timestamp": pl.Int64,
            "exec_price": pl.Float64,
            "shares": pl.Float64,
            "cost_usd": pl.Float64,
            "markout_bp_5s": pl.Float64,
            "markout_bp_15s": pl.Float64,
            "markout_bp_30s": pl.Float64,
            "markout_bp_60s": pl.Float64,
            "markout_bp_300s": pl.Float64,
        },
    )


def test_attach_markouts_exact_ambiguous_and_null() -> None:
    skips = pl.DataFrame(
        {
            "wallet": [WALLET, WALLET, WALLET],
            "token_id": [0, 1, 2],
            "condition_id": [CONDITION] * 3,
            "timestamp": [1_000, 1_060, 1_500],
            "exec_price": [0.40, 0.45, 0.60],
            "shares": [None, None, None],
            "cost_usd": [1_000.0, 500.0, 300.0],
            "cohort": ["B"] * 3,
            "delay_seconds": [None] * 3,
            "outcome": ["filled_first", "skipped_duplicate", "skipped_duplicate"],
            "position_state_at_skip": [None, "open", "closed"],
            "opposite_token_open": [False, False, True],
            "is_true_duplicate": [False, True, False],
            "is_reentry": [False, False, True],
            "skip_reason": ["first_fill", "duplicate_position", "duplicate_position"],
        },
        schema_overrides={
            "wallet": pl.String,
            "token_id": pl.Int32,
            "timestamp": pl.Int64,
            "exec_price": pl.Float64,
            "shares": pl.Float64,
            "cost_usd": pl.Float64,
        },
    )
    panel = _panel(
        [
            # exact: one panel row for the key
            {
                "wallet": WALLET,
                "token_id": 0,
                "timestamp": 1_000,
                "exec_price": 0.40,
                "shares": 2_500.0,
                "cost_usd": 1_000.0,
                "markout_bp_5s": 12.0,
                "markout_bp_15s": 20.0,
                "markout_bp_30s": None,
                "markout_bp_60s": 30.0,
                "markout_bp_300s": 40.0,
            },
            # ambiguous: two identical panel keys
            {
                "wallet": WALLET,
                "token_id": 1,
                "timestamp": 1_060,
                "exec_price": 0.45,
                "shares": 1_111.0,
                "cost_usd": 500.0,
                "markout_bp_5s": 99.0,
                "markout_bp_15s": 99.0,
                "markout_bp_30s": 99.0,
                "markout_bp_60s": 99.0,
                "markout_bp_300s": 99.0,
            },
            {
                "wallet": WALLET,
                "token_id": 1,
                "timestamp": 1_060,
                "exec_price": 0.45,
                "shares": 1_111.0,
                "cost_usd": 500.0,
                "markout_bp_5s": -99.0,
                "markout_bp_15s": -99.0,
                "markout_bp_30s": -99.0,
                "markout_bp_60s": -99.0,
                "markout_bp_300s": -99.0,
            },
        ]
    )

    joined = duplicate_audit.attach_markouts(skips, panel)
    assert joined.columns == [
        *duplicate_audit.SKIP_COLUMNS,
        "markout_bp_5s",
        "markout_bp_15s",
        "markout_bp_30s",
        "markout_bp_60s",
        "markout_bp_300s",
        "panel_matches",
        "match_quality",
    ]
    rows = joined.sort("timestamp").iter_rows(named=True)
    exact, ambiguous, missing = rows
    assert exact["match_quality"] == "exact"
    assert exact["markout_bp_5s"] == pytest.approx(12.0)
    assert exact["markout_bp_60s"] == pytest.approx(30.0)
    assert exact["markout_bp_30s"] is None  # null in the panel stays null

    assert ambiguous["match_quality"] == "ambiguous"
    assert ambiguous["panel_matches"] == 2
    assert ambiguous["markout_bp_5s"] is None
    assert ambiguous["markout_bp_300s"] is None

    assert missing["match_quality"] == "null"
    assert missing["panel_matches"] == 0
    assert missing["markout_bp_5s"] is None


def _summary_frame() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "wallet": [WALLET] * 4,
            "token_id": [0, 0, 1, 1],
            "condition_id": [CONDITION] * 4,
            "timestamp": [1_000, 1_060, 1_500, 1_600],
            "exec_price": [0.40, 0.45, 0.60, 0.65],
            "shares": [None] * 4,
            "cost_usd": [100.0, 50.0, 100.0, 50.0],
            "cohort": ["B"] * 4,
            "delay_seconds": [None] * 4,
            "outcome": [
                "filled_first",
                "skipped_duplicate",
                "filled_first",
                "skipped_duplicate",
            ],
            "position_state_at_skip": [None, "open", None, "closed"],
            "opposite_token_open": [False, False, True, True],
            "is_true_duplicate": [False, True, False, False],
            "is_reentry": [False, False, False, True],
            "skip_reason": ["first_fill", "duplicate_position", "first_fill", "duplicate_position"],
            "markout_bp_5s": [10.0, 30.0, 20.0, None],
            "markout_bp_15s": [10.0, None, 20.0, None],
            "markout_bp_30s": [None, None, None, None],
            "markout_bp_300s": [None, None, None, None],
            "panel_matches": [1, 1, 2, 0],
            "match_quality": ["exact", "exact", "ambiguous", "null"],
        },
        schema_overrides={
            "wallet": pl.String,
            "token_id": pl.Int32,
            "timestamp": pl.Int64,
            "exec_price": pl.Float64,
            "shares": pl.Float64,
            "cost_usd": pl.Float64,
        },
    )


def test_audit_summary_counts_and_weighted_means() -> None:
    summary = duplicate_audit.audit_summary(_summary_frame())

    assert summary["n_rows"] == 4
    assert summary["n_filled_first"] == 2
    assert summary["n_skipped"] == 2
    assert summary["n_true_duplicate"] == 1
    assert summary["n_reentry"] == 1
    assert summary["n_unknown_state"] == 0
    assert summary["n_opposite_token_open"] == 2
    assert summary["by_outcome"] == {"filled_first": 2, "skipped_duplicate": 2}
    assert summary["match_quality"] == {"ambiguous": 1, "exact": 2, "null": 1}
    assert summary["n_ambiguous_keys"] == 1

    # Filled: (100 * 10 + 100 * 20) / 200 = 15.0 bp
    filled_5s = summary["markouts"]["filled_first"]["markout_bp_5s"]
    assert filled_5s["mean_bp"] == pytest.approx(15.0)
    assert filled_5s["notional_usd"] == pytest.approx(200.0)
    # Skipped: only the 30.0-bp row has a markout; (50 * 30) / 50 = 30.0
    skipped_5s = summary["markouts"]["skipped_duplicate"]["markout_bp_5s"]
    assert skipped_5s["mean_bp"] == pytest.approx(30.0)
    assert skipped_5s["n"] == 1
    # The skipped 15s cohort has no usable markout at all.
    assert summary["markouts"]["skipped_duplicate"]["markout_bp_15s"]["mean_bp"] is None
    assert summary["markouts"]["filled_first"]["markout_bp_30s"]["mean_bp"] is None
    assert summary["notional_usd"] == {
        "filled_first": 200.0,
        "skipped_duplicate": 100.0,
    }


def test_audit_summary_of_empty_frame_is_explicit() -> None:
    empty = duplicate_audit.attach_markouts(
        pl.DataFrame(schema=duplicate_audit.AUDIT_DTYPE), _panel([])
    )
    summary = duplicate_audit.audit_summary(empty)
    assert summary["n_rows"] == 0
    assert summary["markouts"] == {}
    assert summary["match_quality"] == {}


# ---------------------------------------------------------------------------
# Engine parity
# ---------------------------------------------------------------------------


def _event(
    *,
    wallet: str,
    timestamp: int,
    price: float = 0.5,
    cost: float = 50_000.0,
    token: str = "YES",
    side: str = "BUY",
) -> dict[str, Any]:
    return {
        "wallet": wallet,
        "condition_id": CONDITION,
        "token_symbol": token,
        "side": side,
        "timestamp": timestamp,
        "exec_price": price,
        "cost_usd": cost if side == "BUY" else -cost,
        "yes_settlement": 1.0,
        "token_settlement": 1.0,
        "settlement_known": True,
        "resolved_ts": None,
    }


def _build_buys(rows: list[dict[str, Any]]) -> pl.DataFrame:
    frame = pl.DataFrame(
        rows,
        schema={
            "wallet": pl.String,
            "condition_id": pl.String,
            "token_symbol": pl.String,
            "side": pl.String,
            "timestamp": pl.Int64,
            "exec_price": pl.Float64,
            "cost_usd": pl.Float64,
            "yes_settlement": pl.Float64,
            "token_settlement": pl.Float64,
            "settlement_known": pl.Boolean,
            "resolved_ts": pl.Int64,
        },
    )
    return model.add_token_ids(model.prepare_events(frame), condition_ids=[CONDITION])


def _engine_run(
    rows: list[dict[str, Any]], *, delay: int | None = 0
) -> tuple[pl.DataFrame, list[dict[str, Any]], dict[str, int]]:
    buys = _build_buys(rows)
    signals = model.build_cohort_b_signals(buys)
    result = model.simulate_fills(
        signals,
        prints=model.PrintIndex(buys),
        sells=model.SellIndex(pl.DataFrame(schema=buys.schema)),
        delay=delay,
    )
    counters = result.pop()["__counters__"] if result else {}
    return signals, result, counters


def test_engine_parity_on_a_tiny_print_set(script) -> None:
    signal_ts = 1_747_000_000
    rows = [
        _event(wallet=WALLET, timestamp=signal_ts, cost=50_000.0),
        _event(wallet=OTHER, timestamp=signal_ts + 1, price=0.5, cost=2_000.0),
        _event(wallet=WALLET, timestamp=signal_ts + 2, cost=50_000.0),
        _event(wallet=OTHER, timestamp=signal_ts + 3, price=0.5, cost=2_000.0),
    ]
    signals, trades, counters = _engine_run(rows)

    assert counters["filled"] == 1
    assert counters["duplicate_position"] == 1
    assert len(trades) == 1

    annotated = script.annotate_engine_fills(signals, trades)
    audit = duplicate_audit.classify_signals(
        annotated, engine_counters=counters, exit_by_key=None
    )
    assert audit.filter(pl.col("outcome") == "filled_first").height == counters["filled"]
    assert (
        audit.filter(pl.col("outcome") == "skipped_duplicate").height
        == counters["duplicate_position"]
    )
    filled = audit.filter(pl.col("outcome") == "filled_first")
    assert filled["exec_price"].to_list() == pytest.approx(
        [signals[0, "signal_price"]]
    )
    assert filled["fill_exec_price"].to_list() == pytest.approx(
        [trades[0]["raw_entry"]]
    )
    assert filled["fill_shares"].to_list() == pytest.approx([trades[0]["shares"]])
    assert filled["fill_cost_usd"].to_list() == pytest.approx(
        [trades[0]["entry_cost_usd"]]
    )


def test_ticket_tie_recovers_the_exact_filling_row(script) -> None:
    """A capped first row of a tie must not be credited with the later fill.

    The two leading events share ``(wallet, token_id, timestamp,
    decision_month)``; the first costs under a cent of stake, so the engine
    skips it below the minimum target and fills the second.  Crediting the
    first row (ticket matching) adds ``seen`` one row early and over-counts the
    later duplicate, which is the 2-signal real-cohort mismatch.
    """

    signal_ts = 1_747_000_000
    rows = [
        _event(wallet=WALLET, timestamp=signal_ts, cost=0.10),
        _event(wallet=WALLET, timestamp=signal_ts, cost=1_000.0),
        _event(wallet=OTHER, timestamp=signal_ts + 1, cost=2_000.0),
        _event(wallet=WALLET, timestamp=signal_ts + 60, cost=1_000.0),
    ]
    buys = _build_buys(rows)
    signals = model.build_cohort_b_signals(buys)
    assert signals.height == 3
    trades, counters, fill_rows = script.simulate_with_fill_rows(
        signals,
        prints=model.PrintIndex(buys),
        sells=model.SellIndex(pl.DataFrame(schema=buys.schema)),
        delay=0,
    )
    assert counters["filled"] == 1
    assert counters["duplicate_position"] == 1
    assert counters["below_minimum"] == 1
    # The second tie row filled, not the first.
    assert list(fill_rows) == [1]

    annotated = script.annotate_engine_fills(signals, trades, fill_rows=fill_rows)
    audit = duplicate_audit.classify_signals(annotated, engine_counters=counters)
    assert audit.filter(pl.col("outcome") == "filled_first").height == 1
    assert audit.filter(pl.col("outcome") == "skipped_duplicate").height == 1

    # Ticket-only attribution is refused for a tied fill: never silently off by one.
    with pytest.raises(ValueError, match="shared by several signals"):
        script.annotate_engine_fills(signals, trades)


def test_first_per_key_assumption_is_loud_when_it_is_wrong(script) -> None:
    """Without engine fill marks the replay must fail, not pass silently.

    The first signal's 3 600 s search window closes before the only other
    print, so the engine misses it and opens the position on the later signal.
    The unmarked replay would credit the first signal instead, which the engine
    counters catch.
    """

    signal_ts = 1_747_000_000
    rows = [
        _event(wallet=WALLET, timestamp=signal_ts, cost=50_000.0),
        _event(wallet=WALLET, timestamp=signal_ts + 3_601, cost=50_000.0),
        _event(
            wallet=OTHER,
            timestamp=signal_ts + 3_602,
            price=0.5,
            cost=2_000.0,
        ),
    ]
    signals, _trades, counters = _engine_run(rows)
    assert counters["missed"] == 1
    assert counters["filled"] == 1
    assert counters["duplicate_position"] == 0

    unmarked = signals  # no 'filled' column: the documented fallback applies
    assert "filled" not in unmarked.columns

    with pytest.raises(ValueError, match="disagrees with the engine counters"):
        duplicate_audit.classify_signals(unmarked, engine_counters=counters)


def test_annotate_engine_fills_refuses_unattributed_trades(script) -> None:
    signals = _signals(
        [_signal(timestamp=1_000, token_id=0, filled=False, price=0.4, cost=100.0)]
    )
    with pytest.raises(ValueError, match="could not be attributed"):
        script.annotate_engine_fills(
            signals,
            [
                {
                    "wallet": WALLET,
                    "token_id": 0,
                    "signal_ts": 9_999,
                    "decision_month": "all",
                    "raw_entry": 0.4,
                    "shares": 250.0,
                    "entry_cost_usd": 100.0,
                }
            ],
        )


# ---------------------------------------------------------------------------
# Parser: --signals is optional only for the feasibility replay
# ---------------------------------------------------------------------------


def test_parser_feasibility_defaults_the_signals_path(script) -> None:
    """The documented real run passes --from-feasibility without --signals."""

    args = script.parse_args(["--from-feasibility"])
    assert args.from_feasibility is True
    assert args.signals == script.DEFAULT_SIGNALS
    assert script.DEFAULT_SIGNALS.name == (
        "copy_trade_duplicate_audit_signals.parquet"
    )


def test_parser_feasibility_keeps_a_supplied_signals_path(script) -> None:
    supplied = Path("/tmp/x.parquet")
    args = script.parse_args(["--from-feasibility", "--signals", str(supplied)])
    assert args.signals == supplied


def test_parser_requires_signals_without_feasibility(script) -> None:
    with pytest.raises(SystemExit) as excinfo:
        script.parse_args([])
    assert excinfo.value.code == 2


# ---------------------------------------------------------------------------
# Runner smoke test (synthetic parquet inputs; no tape, no var/)
# ---------------------------------------------------------------------------


def test_runner_writes_artifact_and_note(script, tmp_path, capsys) -> None:
    signals_path = tmp_path / "signals.parquet"
    _five_signal_fixture().write_parquet(signals_path)
    panel_path = tmp_path / "panel.parquet"
    panel = _panel(
        [
            {
                "wallet": WALLET,
                "token_id": 0,
                "timestamp": 1_000,
                "exec_price": 0.40,
                "shares": 2_500.0,
                "cost_usd": 1_000.0,
                "markout_bp_5s": 12.0,
                "markout_bp_15s": 20.0,
                "markout_bp_30s": 25.0,
                "markout_bp_60s": 30.0,
                "markout_bp_300s": 40.0,
            }
        ]
    )
    panel.write_parquet(panel_path)
    output = tmp_path / "audit.json"
    note = tmp_path / "audit.md"
    skips = tmp_path / "skips.parquet"

    code = script.main(
        [
            "--signals",
            str(signals_path),
            "--panel",
            str(panel_path),
            "--output",
            str(output),
            "--note",
            str(note),
            "--skips",
            str(skips),
        ]
    )
    assert code == 0
    stdout = capsys.readouterr().out
    assert "filled_first=2" in stdout
    assert "skipped=3" in stdout

    artifact = json.loads(output.read_text(encoding="utf-8"))
    assert artifact["schema"] == duplicate_audit.SCHEMA
    # The signal frame carries fill marks but no engine counters, so no parity
    # assertion can have run: the source must not claim one did.
    assert artifact["counters"]["source"] == "signals_filled_column"
    assert artifact["counters"]["parity_checked"] is False
    assert artifact["inputs"]["signals"]["hash_source"] == "input_file"
    assert artifact["counters"]["replay_filled_first"] == 2
    assert artifact["counters"]["replay_skipped"] == 3
    assert artifact["inputs"]["signals"]["rows"] == 5
    assert artifact["inputs"]["panel"]["rows"] == 1
    assert artifact["inputs"]["signals"]["sha256"].startswith("sha256:")
    # No exit map is available from a bare signals parquet: states are unknown.
    assert artifact["counters"]["exit_map"] == "absent"
    assert artifact["counters"]["exit_keys"] == 0
    assert artifact["summary"]["n_unknown_state"] == 3
    assert artifact["summary"]["n_true_duplicate"] == 0
    assert artifact["summary"]["n_reentry"] == 0
    assert artifact["match_quality"] == {"exact": 1, "null": 4}
    assert any("one-position-per-token rule is unchanged" in line for line in artifact["limitations"])

    text = note.read_text(encoding="utf-8")
    assert "Copy-trade duplicate-position skip audit" in text
    assert "filled_first" in text
    assert "One-position-per-token" in text or "one-position-per-token rule is unchanged" in text
    assert skips.exists()
    written = pl.read_parquet(skips)
    assert written.height == 5
    assert "match_quality" in written.columns


def test_runner_missing_panel_exits_2(script, tmp_path, capsys) -> None:
    signals_path = tmp_path / "signals.parquet"
    _five_signal_fixture().write_parquet(signals_path)
    code = script.main(
        [
            "--signals",
            str(signals_path),
            "--panel",
            str(tmp_path / "absent.parquet"),
            "--output",
            str(tmp_path / "audit.json"),
            "--note",
            str(tmp_path / "audit.md"),
            "--skips",
            str(tmp_path / "skips.parquet"),
        ]
    )
    assert code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert len(captured.err.strip().splitlines()) == 1
    assert "panel not found" in captured.err


# ---------------------------------------------------------------------------
# Fill/signal separation, join order, tri-state and zero-row behaviour
# ---------------------------------------------------------------------------


def test_filled_row_joins_panel_on_signal_values() -> None:
    """The engine's copy fill must never become the panel join key.

    The panel row is the wallet's own print (0.40 / 1 000 USD); the engine's
    delayed book walk buys at 0.55 for 1 818 shares.  Annotating with the fill
    values used to overwrite the key and lose the markout; the signal values
    now stay on ``exec_price``/``cost_usd`` and the fill lands beside them.
    """

    signals = _signals(
        [_signal(timestamp=1_000, price=0.40, cost=1_000.0, filled=True)]
    ).with_columns(
        pl.lit(0.55, dtype=pl.Float64).alias("fill_exec_price"),
        pl.lit(1_818.0, dtype=pl.Float64).alias("fill_shares"),
        pl.lit(1_000.0, dtype=pl.Float64).alias("fill_cost_usd"),
    )
    audit = duplicate_audit.classify_signals(
        signals, engine_counters={"filled": 1, "duplicate_position": 0}
    )
    row = audit.row(0, named=True)
    assert row["exec_price"] == pytest.approx(0.40)
    assert row["cost_usd"] == pytest.approx(1_000.0)
    assert row["fill_exec_price"] == pytest.approx(0.55)
    assert row["fill_shares"] == pytest.approx(1_818.0)
    assert row["fill_cost_usd"] == pytest.approx(1_000.0)

    panel = _panel(
        [
            {
                "wallet": WALLET,
                "token_id": 0,
                "timestamp": 1_000,
                "exec_price": 0.40,
                "shares": 2_500.0,
                "cost_usd": 1_000.0,
                "markout_bp_5s": 12.0,
                "markout_bp_15s": 20.0,
                "markout_bp_30s": 25.0,
                "markout_bp_60s": 30.0,
                "markout_bp_300s": 40.0,
            },
            # A decoy at the engine's fill price must not capture the join.
            {
                "wallet": WALLET,
                "token_id": 0,
                "timestamp": 1_000,
                "exec_price": 0.55,
                "shares": 1_818.0,
                "cost_usd": 1_000.0,
                "markout_bp_5s": -99.0,
                "markout_bp_15s": -99.0,
                "markout_bp_30s": -99.0,
                "markout_bp_60s": -99.0,
                "markout_bp_300s": -99.0,
            },
        ]
    )
    joined = duplicate_audit.attach_markouts(audit, panel)
    joined_row = joined.row(0, named=True)
    assert joined_row["match_quality"] == "exact"
    assert joined_row["panel_matches"] == 1
    assert joined_row["markout_bp_5s"] == pytest.approx(12.0)
    assert joined_row["markout_bp_300s"] == pytest.approx(40.0)


def test_unresolved_exit_is_held_not_closed() -> None:
    audit = duplicate_audit.classify_signals(
        _five_signal_fixture(),
        exit_by_key={(WALLET, 0): (2_000, "unresolved"), (WALLET, 1): (3_000, "sell")},
    )
    reentry = audit.filter(
        (pl.col("outcome") == "skipped_duplicate") & (pl.col("timestamp") == 2_500)
    ).row(0, named=True)
    assert reentry["position_state_at_skip"] == "held_unresolved"
    assert reentry["is_reentry"] is False
    assert reentry["is_true_duplicate"] is True

    summary = duplicate_audit.audit_summary(
        duplicate_audit.attach_markouts(audit, _panel([]))
    )
    assert summary["by_position_state"]["held_unresolved"] == 1
    assert summary["n_unresolved_state"] == 1
    assert summary["n_reentry"] == 0


def test_missing_exit_map_makes_opposite_token_unknown() -> None:
    audit = duplicate_audit.classify_signals(_five_signal_fixture())
    rows = {row["timestamp"]: row for row in audit.iter_rows(named=True)}
    assert rows[1_000]["opposite_token_open"] is False  # nothing earlier
    assert rows[1_500]["opposite_token_open"] is None  # YES open? unknown
    assert rows[2_500]["opposite_token_open"] is None  # NO open? unknown

    summary = duplicate_audit.audit_summary(
        duplicate_audit.attach_markouts(audit, _panel([]))
    )
    assert summary["n_opposite_token_open"] == 0
    assert summary["n_opposite_unknown"] == 2


def test_horizon_order_is_numeric() -> None:
    frame = pl.DataFrame(
        {
            "markout_bp_5s": [1.0],
            "markout_bp_300s": [1.0],
            "markout_bp_15s": [1.0],
        }
    ).select(["markout_bp_5s", "markout_bp_300s", "markout_bp_15s"])
    base = pl.DataFrame(
        {
            "wallet": [WALLET],
            "token_id": [0],
            "condition_id": [CONDITION],
            "timestamp": [1_000],
            "exec_price": [0.40],
            "shares": [None],
            "cost_usd": [100.0],
            "cohort": ["B"],
            "delay_seconds": [None],
            "outcome": ["filled_first"],
            "position_state_at_skip": [None],
            "opposite_token_open": [False],
            "is_true_duplicate": [False],
            "is_reentry": [False],
            "skip_reason": ["first_fill"],
            "panel_matches": [1],
            "match_quality": ["exact"],
        },
        schema_overrides={
            "wallet": pl.String,
            "token_id": pl.Int32,
            "timestamp": pl.Int64,
            "exec_price": pl.Float64,
            "shares": pl.Float64,
            "cost_usd": pl.Float64,
        },
    ).hstack(frame)
    summary = duplicate_audit.audit_summary(base)
    assert list(summary["markouts"]["filled_first"]) == [
        "markout_bp_5s",
        "markout_bp_15s",
        "markout_bp_300s",
    ]


def test_annotate_engine_fills_preserves_order_and_checks_map(script) -> None:
    signals = _signals(
        [
            _signal(timestamp=3_000, filled=False),
            _signal(timestamp=1_000, filled=False),
            _signal(timestamp=2_000, filled=False),
        ]
    )
    annotated = script.annotate_engine_fills(signals, [], fill_rows={})
    assert annotated["timestamp"].to_list() == [3_000, 1_000, 2_000]
    assert annotated["filled"].to_list() == [False, False, False]
    assert {"fill_exec_price", "fill_shares", "fill_cost_usd"} <= set(
        annotated.columns
    )

    trade = {
        "wallet": WALLET,
        "token_id": 0,
        "signal_ts": 1_000,
        "decision_month": "all",
        "raw_entry": 0.4,
        "shares": 250.0,
        "entry_cost_usd": 100.0,
    }
    with pytest.raises(ValueError, match="fill_rows and trades disagree"):
        script.annotate_engine_fills(signals, [trade], fill_rows={})


def test_panel_token_mapping_must_match(script) -> None:
    signals = pl.DataFrame(
        {
            "condition_id": ["c1", "c1", "c2", "c2"],
            "token_symbol": ["YES", "NO", "YES", "NO"],
            "token_id": [0, 1, 2, 3],
        }
    )
    same = signals.clone()
    script.assert_panel_token_mapping(signals, same)

    shifted = pl.DataFrame(
        {
            "condition_id": ["c1", "c1", "c2", "c2"],
            "token_symbol": ["YES", "NO", "YES", "NO"],
            "token_id": [2, 3, 4, 5],
        }
    )
    with pytest.raises(ValueError, match="token-id mapping disagrees"):
        script.assert_panel_token_mapping(signals, shifted)

    absent = pl.DataFrame(
        {
            "condition_id": ["c3"],
            "token_symbol": ["YES"],
            "token_id": [6],
        }
    )
    with pytest.raises(ValueError, match="token-id mapping disagrees"):
        script.assert_panel_token_mapping(signals, absent)


def _empty_panel_with_mapping() -> pl.DataFrame:
    """An empty panel that still carries the panel's mapping columns."""

    return _panel([]).with_columns(
        pl.lit(None, dtype=pl.String).alias("condition_id"),
        pl.lit(None, dtype=pl.String).alias("token_symbol"),
    )


def _membership_wallets(extra: tuple[str, ...] = ("w1", "w2")) -> list[str]:
    """The panel builder's union: the named wallets plus Cohort B."""

    return sorted({*extra, *model.COHORT_B_WALLETS})


def _write_membership(tmp_path: Path, extra: tuple[str, ...] = ("w1", "w2")) -> None:
    """A membership artifact with a narrower consistency_primary variant."""

    document = {
        "memberships": {
            "consistency_primary": {"2026-01": list(extra)},
            "another_variant": {"2026-01": ["0x" + "22" * 20]},
        }
    }
    (tmp_path / "membership.json").write_text(json.dumps(document), encoding="utf-8")


def _feasibility_args(tmp_path: Path, signals_path: Path) -> list[str]:
    return [
        "--from-feasibility",
        "--membership",
        str(tmp_path / "membership.json"),
        "--signals",
        str(signals_path),
        "--panel",
        str(tmp_path / "panel.parquet"),
        "--output",
        str(tmp_path / "audit.json"),
        "--note",
        str(tmp_path / "audit.md"),
        "--skips",
        str(tmp_path / "skips.parquet"),
    ]


def test_stale_signals_file_is_rewritten_and_hashed(
    script, tmp_path, monkeypatch, capsys
) -> None:
    stale = _signals([_signal(timestamp=1_000, filled=True)])
    signals_path = tmp_path / "signals.parquet"
    stale.write_parquet(signals_path)
    stale_hash = script._sha256(signals_path)

    fresh = _five_signal_fixture()
    events = tmp_path / "events.parquet"
    events.write_bytes(b"events placeholder")
    _write_membership(tmp_path)
    _empty_panel_with_mapping().write_parquet(tmp_path / "panel.parquet")

    monkeypatch.setattr(
        script.config, "TRADER_TAPE_EVENTS_PATH", str(events)
    )
    monkeypatch.setattr(script, "universe_wallets", lambda path: _membership_wallets())
    monkeypatch.setattr(
        script,
        "replay_from_feasibility",
        lambda delay, event_frame, membership: (
            fresh,
            fresh,
            {"filled": 2, "duplicate_position": 3},
            {},
            0,
        ),
    )

    code = script.main(_feasibility_args(tmp_path, signals_path))
    assert code == 0
    assert "match_quality" in capsys.readouterr().out

    artifact = json.loads((tmp_path / "audit.json").read_text(encoding="utf-8"))
    assert artifact["inputs"]["signals"]["rows"] == 5
    assert artifact["inputs"]["signals"]["hash_source"] == "written_frame"
    fresh_hash = script._frame_sha256(fresh)
    assert artifact["inputs"]["signals"]["sha256"] == fresh_hash
    assert script._sha256(signals_path) == fresh_hash
    assert fresh_hash != stale_hash
    assert artifact["counters"]["source"] == "engine_parity"
    assert artifact["counters"]["parity_checked"] is True
    assert artifact["counters"]["wallets_replayed"] == len(_membership_wallets())
    assert artifact["counters"]["token_mapping_checked"] is True
    assert pl.read_parquet(signals_path).equals(fresh)


def test_signals_hash_changes_with_the_audited_frame(
    script, tmp_path, monkeypatch
) -> None:
    events = tmp_path / "events.parquet"
    events.write_bytes(b"events placeholder")
    _write_membership(tmp_path, ("w1",))
    _empty_panel_with_mapping().write_parquet(tmp_path / "panel.parquet")
    signals_path = tmp_path / "signals.parquet"
    first_frame = _five_signal_fixture()
    second_frame = _five_signal_fixture().with_columns(
        pl.when(pl.col("timestamp") == 2_500)
        .then(pl.col("signal_price") + 0.01)
        .otherwise(pl.col("signal_price"))
        .alias("signal_price")
    )
    frames = iter([first_frame, second_frame])
    fresh_for_mapping = _five_signal_fixture()

    monkeypatch.setattr(
        script.config, "TRADER_TAPE_EVENTS_PATH", str(events)
    )
    monkeypatch.setattr(
        script, "universe_wallets", lambda path: _membership_wallets(("w1",))
    )
    monkeypatch.setattr(
        script,
        "replay_from_feasibility",
        lambda delay, event_frame, membership: (
            next(frames),
            fresh_for_mapping,
            {"filled": 2, "duplicate_position": 3},
            {},
            0,
        ),
    )

    assert script.main(_feasibility_args(tmp_path, signals_path)) == 0
    first = json.loads((tmp_path / "audit.json").read_text(encoding="utf-8"))
    assert script.main(_feasibility_args(tmp_path, signals_path)) == 0
    second = json.loads((tmp_path / "audit.json").read_text(encoding="utf-8"))
    assert first["inputs"]["signals"]["rows"] == 5
    assert second["inputs"]["signals"]["rows"] == 5
    assert first["inputs"]["signals"]["sha256"] != second["inputs"]["signals"]["sha256"]


def test_zero_row_audit_is_a_valid_artifact(script, tmp_path, capsys) -> None:
    signals_path = tmp_path / "signals.parquet"
    _signals([_signal(timestamp=1_000, filled=False)]).write_parquet(signals_path)
    _empty_panel_with_mapping().write_parquet(tmp_path / "panel.parquet")

    code = script.main(
        [
            "--signals",
            str(signals_path),
            "--panel",
            str(tmp_path / "panel.parquet"),
            "--output",
            str(tmp_path / "audit.json"),
            "--note",
            str(tmp_path / "audit.md"),
            "--skips",
            str(tmp_path / "skips.parquet"),
        ]
    )
    assert code == 0
    assert "filled_first=0" in capsys.readouterr().out
    artifact = json.loads((tmp_path / "audit.json").read_text(encoding="utf-8"))
    assert artifact["summary"]["n_rows"] == 0
    assert artifact["match_quality"] == {}
    assert pl.read_parquet(tmp_path / "skips.parquet").height == 0
    note = (tmp_path / "audit.md").read_text(encoding="utf-8")
    assert "No audit rows" in note


def test_empty_signal_frame_annotates_and_classifies_to_typed_zero_rows(
    script,
) -> None:
    """A zero-signal cohort-B frame is data, not a reason to crash the join."""

    signals = model._empty_signals()
    assert signals.height == 0

    annotated = script.annotate_engine_fills(signals, [], fill_rows={})
    assert annotated.height == 0
    assert annotated.schema["filled"] == pl.Boolean
    for column in ("fill_exec_price", "fill_shares", "fill_cost_usd"):
        assert annotated.schema[column] == pl.Float64
    assert set(signals.columns) <= set(annotated.columns)

    audit = duplicate_audit.classify_signals(
        annotated, engine_counters={"filled": 0, "duplicate_position": 0}
    )
    assert audit.height == 0
    assert audit.columns == list(duplicate_audit.SKIP_COLUMNS)
    assert audit.schema == pl.Schema(duplicate_audit.AUDIT_DTYPE)

    # The engine bridge short-circuits before touching the print indexes.
    trades, counters, fill_rows = script.simulate_with_fill_rows(
        signals, prints=None, sells=None, delay=60
    )
    assert trades == [] and fill_rows == {}
    assert counters == {"filled": 0, "duplicate_position": 0}


class _EmptyFeasibility:
    """The feasibility loader's surface, over an event frame with no fills."""

    @staticmethod
    def load_events(*, event_frame: Path, wallets: list[str]):
        empty = pl.DataFrame(
            schema={
                "side": pl.String,
                "wallet": pl.String,
                "condition_id": pl.String,
                "token_symbol": pl.String,
                "token_id": pl.Int32,
                "timestamp": pl.Int64,
                "exec_price": pl.Float64,
                "cost_usd": pl.Float64,
            }
        )
        return empty, empty, 0, 0, 0


def test_from_feasibility_with_no_signals_exits_zero_with_a_zero_artifact(
    script, tmp_path, monkeypatch, capsys
) -> None:
    events = tmp_path / "events.parquet"
    events.write_bytes(b"events placeholder")
    _write_membership(tmp_path)
    _empty_panel_with_mapping().write_parquet(tmp_path / "panel.parquet")
    signals_path = tmp_path / "signals.parquet"

    monkeypatch.setattr(script.config, "TRADER_TAPE_EVENTS_PATH", str(events))
    monkeypatch.setattr(script, "universe_wallets", lambda path: _membership_wallets())
    monkeypatch.setattr(script, "_load_feasibility", lambda: _EmptyFeasibility)

    code = script.main(_feasibility_args(tmp_path, signals_path))
    assert code == 0
    assert "filled_first=0" in capsys.readouterr().out

    artifact = json.loads((tmp_path / "audit.json").read_text(encoding="utf-8"))
    counters = artifact["counters"]
    assert counters["source"] == "empty_signals_zero"
    assert counters["parity_checked"] is False
    assert counters["engine_filled"] == 0
    assert counters["engine_duplicate_position"] == 0
    assert counters["wallets_source"] == "panel_builder_union"
    assert artifact["inputs"]["signals"]["rows"] == 0
    assert artifact["inputs"]["signals"]["hash_source"] == "written_frame"
    assert artifact["summary"]["n_rows"] == 0
    assert artifact["summary"]["match_quality"] == {}

    written = pl.read_parquet(signals_path)
    assert written.height == 0
    assert written.columns == [
        *model._empty_signals().columns,
        "filled",
        "fill_exec_price",
        "fill_shares",
        "fill_cost_usd",
    ]
    assert written.schema["filled"] == pl.Boolean
    assert written.schema["fill_exec_price"] == pl.Float64
    assert pl.read_parquet(tmp_path / "skips.parquet").height == 0
    note = (tmp_path / "audit.md").read_text(encoding="utf-8")
    assert "The signal frame is empty" in note
    assert "not an engine parity result" in note


def test_primary_wallets_must_be_inside_the_replayed_union(
    script, tmp_path
) -> None:
    _write_membership(tmp_path, ("w1", "w2"))
    covered = _membership_wallets()
    script.assert_primary_wallets_covered(covered, tmp_path / "membership.json")

    with pytest.raises(ValueError, match="does not cover"):
        script.assert_primary_wallets_covered(["w1"], tmp_path / "membership.json")


# --- Pin: attach_markouts / audit_summary outputs on a larger varied fixture ----
#
# The fixture is seeded inside this file (no data read).  It has heavy timestamp
# ties, zero-price and zero-notional signals, mixed exit kinds, bare and paired
# exit values, several wallets and markets, duplicate panel keys (ambiguous),
# non-matching prints (null), null and NaN markouts, and a horizon that is null
# for every panel row (an empty weighting group).  The digest covers exact values,
# dtypes, column order, row order and dict key order of both outputs.

PIN_WALLETS = (WALLET, OTHER, "0x" + "22" * 20, "0x" + "33" * 20)
PIN_HORIZON_ORDER = ("1800s", "300s", "60s", "30s", "15s", "5s")
PIN_SHA256 = "e86a3f680cbb7235a2c1ccedf33f30d2b32344139e9daa7cfa18c9db29387580"


def _pin_fixture() -> tuple[pl.DataFrame, pl.DataFrame]:
    rng = random.Random(1211)
    signal_rows: list[dict[str, Any]] = []
    for _ in range(240):
        token = rng.randrange(6)
        signal_rows.append(
            {
                "wallet": rng.choice(PIN_WALLETS),
                "token_id": token,
                "condition_id": f"cond-{token // 2}",
                "timestamp": 1_000 + rng.randrange(60),
                "signal_price": rng.choice([0.0, 0.2, 0.35, 0.5, 0.5, 0.65, 0.8]),
                "signal_cost_usd": rng.choice([0.0, 0.0001, 50.0, 120.5, 300.0, 1000.0]),
                "cohort": rng.choice(["A", "B"]),
                "delay_seconds": rng.choice([5, 15]),
            }
        )
    signals = pl.DataFrame(signal_rows)

    exit_rng = random.Random(1212)
    exit_by_key: dict[tuple[str, int], Any] = {}
    for wallet in PIN_WALLETS:
        for token in range(6):
            if exit_rng.random() < 0.3:
                continue
            kind = exit_rng.choice(["sell", "settlement", "unresolved"])
            exit_by_key[(wallet, token)] = (1_000 + exit_rng.randrange(70), kind)
    exit_by_key[(PIN_WALLETS[0], 0)] = 1_030  # bare timestamp, no exit kind

    panel_rng = random.Random(1213)
    markout_columns = [f"markout_bp_{h}" for h in ("5s", "15s", "30s", "60s", "300s", "1800s")]

    def _markout() -> float | None:
        roll = panel_rng.random()
        if roll < 0.15:
            return None
        if roll < 0.2:
            return float("nan")
        return round(panel_rng.uniform(-400.0, 400.0), 3)

    panel_rows: list[dict[str, Any]] = []
    for row in signal_rows:
        exact = {
            "wallet": row["wallet"],
            "token_id": row["token_id"],
            "timestamp": row["timestamp"],
            "exec_price": row["signal_price"],
            "shares": None,
            "cost_usd": row["signal_cost_usd"],
        }
        roll = panel_rng.random()
        copies: list[dict[str, Any]] = []
        if roll < 0.6:
            copies.append(exact)
        if 0.6 <= roll < 0.7:
            copies.extend([exact, dict(exact)])  # ambiguous print
        if 0.7 <= roll < 0.8:
            copies.append({**exact, "cost_usd": row["signal_cost_usd"] + 1.0})  # non-match
        for copy in copies:
            for column in markout_columns:
                copy[column] = None if column == "markout_bp_1800s" else _markout()
            panel_rows.append(copy)

    panel = pl.DataFrame(
        panel_rows,
        schema={
            "wallet": pl.String,
            "token_id": pl.Int32,
            "timestamp": pl.Int64,
            "exec_price": pl.Float64,
            "shares": pl.Float64,
            "cost_usd": pl.Float64,
            **{column: pl.Float64 for column in markout_columns},
        },
    )
    skips = duplicate_audit.classify_signals(signals, exit_by_key=exit_by_key)
    return skips, panel


def _canonical(frame: pl.DataFrame) -> str:
    return repr(
        (
            tuple(frame.columns),
            tuple(str(dtype) for dtype in frame.dtypes),
            tuple(frame.rows()),
        )
    )


def test_pin_attach_markouts_and_audit_summary_outputs() -> None:
    skips, panel = _pin_fixture()
    assert skips.height > 100
    assert set(skips["outcome"].to_list()) == {
        duplicate_audit.OUTCOME_FILLED,
        duplicate_audit.OUTCOME_SKIPPED,
    }

    joined = duplicate_audit.attach_markouts(skips, panel)
    reordered = duplicate_audit.attach_markouts(
        skips, panel, horizons=PIN_HORIZON_ORDER
    )
    assert _canonical(joined) == _canonical(reordered)
    assert joined.columns == [
        *duplicate_audit.SKIP_COLUMNS,
        *(f"markout_bp_{h}" for h in ("5s", "15s", "30s", "60s", "300s", "1800s")),
        "panel_matches",
        "match_quality",
    ]
    assert set(joined["match_quality"].to_list()) == {"null", "exact", "ambiguous"}

    summary = duplicate_audit.audit_summary(joined)
    assert list(summary["markouts"]) == sorted(summary["markouts"])
    for outcome_block in summary["markouts"].values():
        assert list(outcome_block) == [f"markout_bp_{h}" for h in ("5s", "15s", "30s", "60s", "300s", "1800s")]
        assert outcome_block["markout_bp_1800s"]["mean_bp"] is None
        assert outcome_block["markout_bp_1800s"]["n"] == 0

    digest = hashlib.sha256(
        (_canonical(joined) + "\n" + repr(summary)).encode("utf-8")
    ).hexdigest()
    assert digest == PIN_SHA256, digest

