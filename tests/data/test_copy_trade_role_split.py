"""Offline tests for the maker/taker markout split.

Hand-built frames and ``tmp_path`` parquet fixtures only: no real tape, no
``var/`` access, no network, no wall clock.
"""

from __future__ import annotations

import importlib.util
import json
import math
import sys
from pathlib import Path

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade import roles

TOKEN = {"condition_id": "condition-1", "token_symbol": "YES"}


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_role_split.py"
    spec = importlib.util.spec_from_file_location("htf_role_split", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


def _row(
    timestamp: int,
    price: float,
    *,
    role: str = "maker",
    wallet: str = "0x" + "11" * 20,
    cost: float = 10.0,
    side: str = "BUY",
    league: str = "epl",
    log_index: int = 1,
) -> dict[str, object]:
    return {
        "wallet": wallet,
        "role": role,
        "side": side,
        "condition_id": TOKEN["condition_id"],
        "token_symbol": TOKEN["token_symbol"],
        "league": league,
        "timestamp": timestamp,
        "log_index": log_index,
        "tx_fingerprint": 1,
        "exec_price": price,
        "cost_usd": cost,
    }


def _frame(rows: list[dict[str, object]]) -> pl.DataFrame:
    return pl.DataFrame(rows, infer_schema_length=None)


def _bps(move: float, price: float) -> float:
    return 10_000.0 * move / price


# ---------------------------------------------------------------------------
# Markouts
# ---------------------------------------------------------------------------


def test_markout_is_not_measured_from_the_fill_print():
    # The print at the fill's own second (0.40) is the fill, not m(t); the
    # first print strictly after it is 0.45 at t+5.
    frame = _frame(
        [
            _row(100, 0.40, cost=10.0),
            _row(105, 0.45, cost=10.0),
            _row(110, 0.50, cost=10.0),
        ]
    )
    marked = roles.markout_table(frame)
    assert marked.height == 3
    first = marked.row(0, named=True)

    # m(t) = 0.45, m(t+5) = 0.45, so the 5 s markout is exactly zero.  Using
    # the fill's own print would have produced +1250 bp here.
    assert first["mark_5"] == pytest.approx(0.0)
    assert first["markout_bp_5"] == pytest.approx(0.0)
    # m(t+15) = 0.50 -> +0.05 measured against m(t)=0.45, in bps of 0.40.
    assert first["mark_15"] == pytest.approx(0.05)
    assert first["markout_bp_15"] == pytest.approx(_bps(0.05, 0.40))
    assert first["markout_bp_30"] == pytest.approx(_bps(0.05, 0.40))

    # The last fill has no print after it, so every markout is null rather
    # than a carried-forward zero.
    last = marked.row(2, named=True)
    assert last["mark_5"] is None
    assert last["markout_bp_300"] is None


def test_markout_is_null_when_no_print_exists_before_the_horizon():
    frame = _frame(
        [
            _row(100, 0.40),
            _row(200, 0.30),
            _row(300, 0.35),
        ]
    )
    marked = roles.markout_table(frame)
    first = marked.row(0, named=True)
    # The next print is at 200, so 5 s and 30 s have nothing at or before
    # them; at 300 s the move is measured from 0.30, the first print after
    # the fill, not from the fill's own 0.40.
    assert first["mark_5"] is None
    assert first["markout_bp_30"] is None
    assert first["markout_bp_300"] == pytest.approx(_bps(0.05, 0.40))
    # The last fill has no print after it at all.
    last = marked.row(2, named=True)
    assert last["mark_5"] is None


def test_markout_follows_the_trade_direction():
    frame = _frame(
        [
            _row(100, 0.40, side="SELL"),
            _row(105, 0.45),
            _row(110, 0.50),
        ]
    )
    marked = roles.markout_table(frame)
    first = marked.row(0, named=True)
    # A sell earns when the token falls; this one rose 0.45 -> 0.50.
    assert first["markout_bp_30"] == pytest.approx(-_bps(0.05, 0.40))


def test_markout_is_per_token():
    frame = _frame(
        [
            _row(100, 0.40),
            {**_row(105, 0.90), "token_symbol": "NO"},
            _row(110, 0.50),
        ]
    )
    marked = roles.markout_table(frame)
    first = marked.row(0, named=True)
    # The NO print at 105 must not feed the YES series: there is no YES print
    # at or before 105 after the fill, so the 5 s markout is null.
    assert first["mark_5"] is None
    assert first["mark_15"] == pytest.approx(0.0)


def test_empty_frame_keeps_the_schema():
    schema = {
        "wallet": pl.String,
        "role": pl.String,
        "side": pl.String,
        "condition_id": pl.String,
        "token_symbol": pl.String,
        "league": pl.String,
        "timestamp": pl.Int64,
        "log_index": pl.Int32,
        "tx_fingerprint": pl.UInt64,
        "exec_price": pl.Float64,
        "cost_usd": pl.Float64,
    }
    marked = roles.markout_table(pl.DataFrame(schema=schema))
    assert marked.height == 0
    for horizon in roles.HORIZONS:
        assert marked.schema[f"markout_bp_{horizon}"] == pl.Float64
        assert marked.schema[f"mark_{horizon}"] == pl.Float64


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------


def test_weighted_mean_and_median_with_known_weights():
    mean, median, n = roles.weighted_stats([10.0, 20.0, 30.0, 40.0], [1, 1, 1, 7])
    assert n == 4
    assert mean == pytest.approx(34.0)
    assert median == pytest.approx(40.0)


def test_weighted_stats_drops_unusable_rows():
    mean, median, n = roles.weighted_stats(
        [10.0, math.nan, 30.0, 40.0], [1.0, 1.0, 0.0, float("nan")]
    )
    assert n == 1
    assert mean == pytest.approx(10.0)
    assert median == pytest.approx(10.0)


def _role_frame(role: str, count: int, bps: float, weight: float) -> pl.DataFrame:
    frame = _frame([_row(100 + index, 0.5, role=role, cost=weight) for index in range(count)])
    for horizon in roles.HORIZONS:
        frame = frame.with_columns(
            pl.lit(bps, dtype=pl.Float64).alias(f"markout_bp_{horizon}")
        )
    return frame


def test_minimum_cell_reports_null_below_two_hundred_fills():
    below = roles.role_summary(_role_frame("maker", 199, 50.0, 10.0), cohort="A")
    cell = below["markout_by_role"]["maker"]["30"]
    assert cell["n"] == 199
    assert cell["weighted_mean_bp"] is None
    assert cell["median_bp"] is None
    assert cell["reported"] is False
    assert cell["ci_lo"] is None

    at = roles.role_summary(_role_frame("maker", 200, 50.0, 10.0), cohort="A")
    cell = at["markout_by_role"]["maker"]["30"]
    assert cell["n"] == 200
    assert cell["weighted_mean_bp"] == pytest.approx(50.0)
    assert cell["reported"] is True


def test_role_summary_counts_roles_and_notional_weights():
    frame = _role_frame("maker", 250, 20.0, 1.0)
    taker = _role_frame("taker", 250, 60.0, 3.0).with_columns(
        pl.col("timestamp") + 10_000
    )
    summary = roles.role_summary(pl.concat([frame, taker]), cohort="B")
    assert summary["cohort"] == "B"
    assert summary["fills"] == 500
    assert summary["maker_fills"] == 250
    assert summary["taker_fills"] == 250
    assert summary["maker_share"] == pytest.approx(0.5)
    assert summary["markout_by_role"]["taker"]["30"]["weighted_mean_bp"] == pytest.approx(60.0)


def test_weighted_interval_brackets_the_weighted_mean():
    values = [40.0 + (index % 7) - 3 for index in range(400)]
    weights = [1.0 + (index % 5) for index in range(400)]
    frame = _role_frame("maker", 400, 0.0, 1.0)
    replaced = frame.with_columns(
        pl.Series("cost_usd", weights, dtype=pl.Float64),
    )
    for horizon in roles.HORIZONS:
        replaced = replaced.with_columns(
            pl.Series(f"markout_bp_{horizon}", values, dtype=pl.Float64)
        )
    summary = roles.role_summary(replaced, cohort="A")
    cell = summary["markout_by_role"]["maker"]["30"]
    assert cell["ci_lo"] is not None and cell["ci_hi"] is not None
    assert cell["ci_lo"] <= cell["weighted_mean_bp"] <= cell["ci_hi"]


# ---------------------------------------------------------------------------
# Bootstrap
# ---------------------------------------------------------------------------


def test_bootstrap_is_seeded_and_brackets_the_mean():
    values = [float(index % 11) - 5.0 for index in range(300)]
    first = roles.bootstrap_interval(values, resamples=400, seed=7)
    second = roles.bootstrap_interval(values, resamples=400, seed=7)
    assert first == second
    assert first != roles.bootstrap_interval(values, resamples=400, seed=8)
    mean = sum(values) / len(values)
    assert first[0] < mean < first[1]
    assert first[1] - first[0] > 0.0


def test_bootstrap_refuses_fewer_values_than_a_block():
    with pytest.raises(ValueError):
        roles.bootstrap_interval([1.0] * 19, block=20)


# ---------------------------------------------------------------------------
# Verdict
# ---------------------------------------------------------------------------


def _summary(*, maker: tuple[float, float] | None, taker: tuple[float, float] | None) -> dict:
    def cell(pair: tuple[float, float] | None) -> dict:
        if pair is None:
            return {
                "n": 0,
                "weighted_mean_bp": None,
                "median_bp": None,
                "ci_lo": None,
                "ci_hi": None,
                "reported": False,
            }
        mean, low = pair
        return {
            "n": 1_000,
            "weighted_mean_bp": mean,
            "median_bp": mean,
            "ci_lo": low,
            "ci_hi": mean + 10.0,
            "reported": True,
        }

    return {"markout_by_role": {"maker": {"30": cell(maker)}, "taker": {"30": cell(taker)}}}


def test_branch_verdict_rule_and_tie_break():
    # Taker qualifies and is at least half the maker -> taker.
    assert roles.branch_verdict(_summary(maker=(60.0, 40.0), taker=(40.0, 10.0))) == "taker"
    # Taker qualifies but is less than half the maker -> maker.
    assert roles.branch_verdict(_summary(maker=(100.0, 80.0), taker=(10.0, 2.0))) == "maker"
    # Maker qualifies, taker's interval includes zero -> maker.
    assert roles.branch_verdict(_summary(maker=(50.0, 20.0), taker=(5.0, -2.0))) == "maker"
    # Taker's interval includes zero and the maker is not positive -> neither.
    assert roles.branch_verdict(_summary(maker=(-5.0, -20.0), taker=(5.0, -2.0))) == "neither"
    # Both intervals include zero -> neither.
    assert roles.branch_verdict(_summary(maker=(5.0, -1.0), taker=(5.0, -1.0))) == "neither"
    # Tie (identical qualifying cells) resolves to taker.
    assert roles.branch_verdict(_summary(maker=(30.0, 10.0), taker=(30.0, 10.0))) == "taker"
    # A cell too small to report cannot qualify; a qualifying taker wins.
    assert roles.branch_verdict(_summary(maker=None, taker=(20.0, 5.0))) == "taker"


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


@pytest.fixture()
def inputs(tmp_path: Path):
    rows = []
    for index in range(6):
        base = 1_000 + index * 10
        rows.append(_row(base, 0.40, cost=10.0))
        rows.append(_row(base + 5, 0.45, cost=10.0, log_index=2))
        rows.append(_row(base + 10, 0.50, cost=10.0, log_index=3))
        rows.append(_row(base + 11, 0.48, role="taker", cost=5.0, log_index=4))
    events = tmp_path / "events.parquet"
    _frame(rows).write_parquet(events)
    membership = tmp_path / "membership.json"
    membership.write_text(
        json.dumps(
            {
                "memberships": {
                    "consistency_primary": {
                        # Window [1969-12-08, 1970-02-01) covers the fixture's
                        # fills at 1000-1110 s after the epoch.
                        "1969-11": ["0x" + "11" * 20],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return events, membership


def test_runner_writes_artifact_and_note(script, tmp_path, inputs, capsys):
    events, membership = inputs
    out = tmp_path / "artifact.json"
    note = tmp_path / "note.md"
    code = script.main(
        [
            "--events",
            str(events),
            "--membership",
            str(membership),
            "--out",
            str(out),
            "--note",
            str(note),
        ]
    )
    assert code == 0
    artifact = json.loads(out.read_text(encoding="utf-8"))
    assert artifact["schema"] == "copy_trade_role_split_v1"
    assert artifact["verdict"] in {"taker", "maker", "neither"}
    assert set(artifact["cohorts"]) == {"A", "B"}
    assert artifact["cohorts"]["A"]["fills"] > 0
    cell = artifact["cohorts"]["A"]["markout_by_role"]["maker"]["30"]
    assert set(cell) == {"n", "weighted_mean_bp", "median_bp", "ci_lo", "ci_hi", "reported"}
    assert any(row["segment_kind"] == "month" for row in artifact["cells"])
    assert len(artifact["preregistration"]["sha256"]) == 64
    assert len(artifact["data"]["events_sha256_16"]) == 16
    text = note.read_text(encoding="utf-8")
    assert artifact["verdict"] in text
    assert "hindsight" in text
    assert artifact["preregistration"]["sha256"] in text
    capsys.readouterr()


def test_runner_is_byte_identical_on_a_rerun(script, tmp_path, inputs):
    events, membership = inputs
    first = (tmp_path / "a.json", tmp_path / "a.md")
    second = (tmp_path / "b.json", tmp_path / "b.md")
    for out, note in (first, second):
        assert (
            script.main(
                [
                    "--events",
                    str(events),
                    "--membership",
                    str(membership),
                    "--out",
                    str(out),
                    "--note",
                    str(note),
                ]
            )
            == 0
        )
    assert first[0].read_bytes() == second[0].read_bytes()
    assert first[1].read_bytes() == second[1].read_bytes()


def test_missing_events_file_exits_two_with_one_line(script, tmp_path, inputs, capsys):
    _, membership = inputs
    code = script.main(
        [
            "--events",
            str(tmp_path / "absent.parquet"),
            "--membership",
            str(membership),
            "--out",
            str(tmp_path / "out.json"),
            "--note",
            str(tmp_path / "out.md"),
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    lines = captured.err.strip().splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("copy_trade_role_split:")
    assert captured.out == ""
    assert not (tmp_path / "out.json").exists()


# ---------------------------------------------------------------------------
# Cohort A tagging by decision window (runner entry point)
# ---------------------------------------------------------------------------

DECISION_WALLET = "0x" + "aa" * 20
OTHER_VARIANT_WALLET = "0x" + "bb" * 20
# Decision month 2025-05 -> window [2025-06-08, 2025-10-01) UTC.
MAY_20 = 1_747_699_200  # 2025-05-20T00:00:00Z, before the window
JUN_20 = 1_750_377_600  # 2025-06-20T00:00:00Z, inside the window
OCT_02 = 1_759_363_200  # 2025-10-02T00:00:00Z, after the window


def test_cohort_a_fills_tag_only_fills_inside_the_decision_window(script, tmp_path):
    membership_path = tmp_path / "membership.json"
    membership_path.write_text(
        json.dumps(
            {
                "memberships": {
                    "consistency_primary": {"2025-05": [DECISION_WALLET]},
                    "consistency_secondary": {"2025-05": [OTHER_VARIANT_WALLET]},
                }
            }
        ),
        encoding="utf-8",
    )
    memberships = script.cohort_windows.load_cohort_a_memberships(membership_path)
    fills = _frame(
        [
            _row(MAY_20, 0.5, wallet=DECISION_WALLET),
            _row(JUN_20, 0.5, wallet=DECISION_WALLET),
            _row(OCT_02, 0.5, wallet=DECISION_WALLET),
            _row(JUN_20, 0.5, wallet=OTHER_VARIANT_WALLET),
        ]
    )
    tagged = script.cohort_a_fills(fills, memberships)
    assert tagged.select(["wallet", "timestamp"]).rows() == [
        (DECISION_WALLET, JUN_20)
    ]
