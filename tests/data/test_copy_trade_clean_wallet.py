"""Clean-wallet coverage, bucketing and the read-only runner.

Synthetic frames only: no ``var/`` read, no network, no clock.  The clamp's
three-wallet fixture is A (bought before selling), B (sold more than it bought)
and C (sold with no buy at all).
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade import clean_wallet

HORIZONS = ("5s", "15s", "30s", "300s")


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_clean_wallet.py"
    spec = importlib.util.spec_from_file_location(
        "htf_copy_trade_clean_wallet", path
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


def _event(
    *,
    wallet: str,
    timestamp: int,
    signed_tokens: float,
    price: float = 0.5,
    log_index: int = 0,
    condition: str = "cond-1",
    token: str = "YES",
) -> dict[str, Any]:
    return {
        "wallet": wallet,
        "condition_id": condition,
        "token_symbol": token,
        "timestamp": timestamp,
        "log_index": log_index,
        "signed_tokens": signed_tokens,
        "exec_price": price,
    }


def _three_wallet_events() -> pl.DataFrame:
    return pl.DataFrame(
        [
            _event(wallet="a", timestamp=1, signed_tokens=10.0, price=0.5),
            _event(
                wallet="a",
                timestamp=2,
                signed_tokens=-10.0,
                price=0.6,
                log_index=1,
            ),
            _event(wallet="b", timestamp=1, signed_tokens=5.0, price=0.4),
            _event(
                wallet="b",
                timestamp=2,
                signed_tokens=-10.0,
                price=0.5,
                log_index=1,
            ),
            _event(wallet="c", timestamp=1, signed_tokens=-10.0, price=0.3),
        ]
    )


def _panel_row(
    *,
    wallet: str,
    timestamp: int = 1,
    role: str = "taker",
    cost: float = 10.0,
    markout: float | None = 100.0,
    condition: str = "cond-1",
    token: str = "YES",
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "wallet": wallet,
        "condition_id": condition,
        "token_symbol": token,
        "timestamp": timestamp,
        "role": role,
        "exec_price": 0.5,
        "shares": 20.0,
        "cost_usd": cost,
    }
    for horizon in HORIZONS:
        row[f"markout_bp_{horizon}"] = markout
    return row


# ---------------------------------------------------------------------------
# Coverage
# ---------------------------------------------------------------------------


def test_inventory_coverage_clamps_and_shares() -> None:
    events = _three_wallet_events()
    coverage = clean_wallet.inventory_coverage(events)

    assert coverage.columns == list(clean_wallet.COVERAGE_COLUMNS)
    assert coverage["wallet"].to_list() == ["a", "b", "c"]

    by_wallet = {row["wallet"]: row for row in coverage.to_dicts()}
    assert by_wallet["a"]["buy_tokens"] == pytest.approx(10.0)
    assert by_wallet["a"]["sell_tokens"] == pytest.approx(10.0)
    assert by_wallet["a"]["naked_tokens"] == pytest.approx(0.0)
    assert by_wallet["a"]["naked_notional_usd"] == pytest.approx(0.0)
    assert by_wallet["a"]["sell_notional_usd"] == pytest.approx(6.0)
    assert by_wallet["a"]["naked_share"] == pytest.approx(0.0)
    assert by_wallet["a"]["n_fills"] == 2

    assert by_wallet["b"]["naked_tokens"] == pytest.approx(5.0)
    assert by_wallet["b"]["naked_notional_usd"] == pytest.approx(2.5)
    assert by_wallet["b"]["sell_notional_usd"] == pytest.approx(5.0)
    assert by_wallet["b"]["naked_share"] == pytest.approx(0.5)

    assert by_wallet["c"]["buy_tokens"] == pytest.approx(0.0)
    assert by_wallet["c"]["naked_tokens"] == pytest.approx(10.0)
    assert by_wallet["c"]["naked_share"] == pytest.approx(1.0)

    assert [
        clean_wallet.bucket_label(row["naked_share"])
        for row in coverage.to_dicts()
    ] == ["zero", "gt_20pct", "gt_20pct"]


def test_inventory_coverage_null_share_without_priced_sell() -> None:
    events = pl.DataFrame(
        [_event(wallet="d", timestamp=1, signed_tokens=7.0, price=0.4)]
    )
    coverage = clean_wallet.inventory_coverage(events)

    assert coverage.height == 1
    row = coverage.to_dicts()[0]
    assert row["sell_notional_usd"] == pytest.approx(0.0)
    assert row["naked_share"] is None
    # A buy-only wallet has no naked sell, but the null share is not zeroed.
    assert row["naked_notional_usd"] == pytest.approx(0.0)


def test_inventory_coverage_restricts_to_requested_wallets() -> None:
    events = _three_wallet_events()
    coverage = clean_wallet.inventory_coverage(events, wallets={"A"})

    assert coverage["wallet"].to_list() == ["a"]
    assert coverage["n_fills"].to_list() == [2]


def test_bucket_label_boundaries() -> None:
    assert clean_wallet.bucket_label(None) == "zero"
    assert clean_wallet.bucket_label(0.0) == "zero"
    assert clean_wallet.bucket_label(-1e-15) == "zero"
    assert clean_wallet.bucket_label(0.00203) == "le_5pct"
    assert clean_wallet.bucket_label(0.05) == "le_5pct"
    assert clean_wallet.bucket_label(0.0500001) == "le_20pct"
    assert clean_wallet.bucket_label(0.2) == "le_20pct"
    assert clean_wallet.bucket_label(0.2000001) == "gt_20pct"
    assert clean_wallet.bucket_label(1.0) == "gt_20pct"
    assert clean_wallet.bucket_label(float("inf")) == "unknown"
    assert clean_wallet.bucket_label(float("nan")) == "unknown"


# ---------------------------------------------------------------------------
# Per-fill coverage
# ---------------------------------------------------------------------------


def test_fill_coverage_is_causal_and_monotone() -> None:
    events = _three_wallet_events()
    fills = clean_wallet.fill_coverage(events)

    assert fills.columns == list(clean_wallet.FILL_COVERAGE_COLUMNS)
    assert fills.height == events.height
    assert fills["wallet"].to_list() == ["a", "a", "b", "b", "c"]

    b_rows = fills.filter(pl.col("wallet") == "b").to_dicts()
    assert [row["naked_tokens"] for row in b_rows] == pytest.approx([0.0, 5.0])
    assert [row["naked_usd"] for row in b_rows] == pytest.approx([0.0, 2.5])
    assert [row["cum_naked_usd"] for row in b_rows] == pytest.approx([0.0, 2.5])

    c_row = fills.filter(pl.col("wallet") == "c").to_dicts()[0]
    assert c_row["naked_usd"] == pytest.approx(3.0)
    assert c_row["cum_naked_usd"] == pytest.approx(3.0)

    for wallet in fills["wallet"].unique().to_list():
        cumulative = fills.filter(pl.col("wallet") == wallet)[
            "cum_naked_usd"
        ].to_list()
        assert cumulative == sorted(cumulative)
        assert cumulative[-1] == pytest.approx(
            sum(
                row["naked_usd"]
                for row in fills.filter(pl.col("wallet") == wallet).to_dicts()
            )
        )


def test_fill_coverage_restriction_keeps_other_wallets_out() -> None:
    events = _three_wallet_events()
    fills = clean_wallet.fill_coverage(events, wallets={"b"})

    assert fills["wallet"].unique().to_list() == ["b"]
    assert fills.height == 2


# ---------------------------------------------------------------------------
# Attaching buckets
# ---------------------------------------------------------------------------


def test_attach_buckets_preserves_rows_and_marks_covered() -> None:
    events = _three_wallet_events()
    coverage = clean_wallet.inventory_coverage(events)
    panel = pl.DataFrame(
        [
            _panel_row(wallet="a", timestamp=1),
            _panel_row(wallet="b", timestamp=2),
            _panel_row(wallet="c", timestamp=3),
            _panel_row(wallet="missing", timestamp=4),
        ]
    )

    attached = clean_wallet.attach_buckets(panel, coverage)

    assert attached.height == panel.height
    assert attached["wallet"].to_list() == panel["wallet"].to_list()
    rows = {row["wallet"]: row for row in attached.to_dicts()}
    assert rows["a"]["covered"] is True
    assert rows["a"]["bucket"] == "zero"
    assert rows["a"]["naked_share"] == pytest.approx(0.0)
    assert rows["b"]["covered"] is False
    assert rows["b"]["bucket"] == "gt_20pct"
    assert rows["c"]["covered"] is False
    assert rows["c"]["bucket"] == "gt_20pct"
    # A wallet with no coverage row is missing, not clean.
    assert rows["missing"]["covered"] is False
    assert rows["missing"]["bucket"] == "unknown"
    assert rows["missing"]["naked_share"] is None


def test_attach_buckets_rejects_duplicate_coverage() -> None:
    coverage = pl.DataFrame(
        {"wallet": ["a", "a"], "naked_share": [0.0, 0.0]}
    )
    panel = pl.DataFrame([_panel_row(wallet="a")])

    with pytest.raises(ValueError, match="more than one row per wallet"):
        clean_wallet.attach_buckets(panel, coverage)


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


def test_bucket_summary_is_notional_weighted_and_never_imputes() -> None:
    panel = pl.DataFrame(
        [
            {
                "bucket": "zero",
                "role": "taker",
                "wallet": "a",
                "cost_usd": 10.0,
                "markout_bp_30s": 100.0,
            },
            {
                "bucket": "zero",
                "role": "taker",
                "wallet": "b",
                "cost_usd": 30.0,
                "markout_bp_30s": 0.0,
            },
            {
                "bucket": "zero",
                "role": "taker",
                "wallet": "c",
                "cost_usd": 50.0,
                "markout_bp_30s": None,
            },
        ]
    )
    # The other horizons are not needed for this hand-computed check.
    summary = clean_wallet.bucket_summary(panel, horizons=("30s",))

    assert [row["bucket"] for row in summary.to_dicts()] == list(
        clean_wallet.BUCKET_LABELS
    )
    zero = summary.filter(pl.col("bucket") == "zero").to_dicts()[0]
    assert zero["n_fills"] == 3
    assert zero["n_wallets"] == 3
    assert zero["notional_usd"] == pytest.approx(90.0)
    assert zero["n_markout_bp_30s"] == 2
    assert zero["n_null_markout_bp_30s"] == 1
    # (10 * 100 + 30 * 0) / (10 + 30); the null fill carries no weight.
    assert zero["mean_markout_bp_30s"] == pytest.approx(25.0)

    empty = summary.filter(pl.col("bucket") == "le_5pct").to_dicts()[0]
    assert empty["n_fills"] == 0
    assert empty["n_wallets"] == 0
    assert empty["mean_markout_bp_30s"] is None
    assert empty["notional_usd"] == pytest.approx(0.0)


def test_bucket_summary_keeps_zero_row_when_clean_set_is_empty() -> None:
    events = pl.DataFrame(
        [
            _event(wallet="b", timestamp=1, signed_tokens=5.0, price=0.4),
            _event(
                wallet="b",
                timestamp=2,
                signed_tokens=-10.0,
                price=0.5,
                log_index=1,
            ),
            _event(wallet="c", timestamp=1, signed_tokens=-10.0, price=0.3),
        ]
    )
    coverage = clean_wallet.inventory_coverage(events)
    panel = pl.DataFrame(
        [
            _panel_row(wallet="b", cost=20.0, markout=10.0),
            _panel_row(wallet="c", cost=30.0, markout=-10.0),
        ]
    )
    attached = clean_wallet.attach_buckets(panel, coverage)
    summary = clean_wallet.bucket_summary(attached, horizons=("30s",))

    zero = summary.filter(pl.col("bucket") == "zero").to_dicts()[0]
    assert zero["n_fills"] == 0
    assert zero["mean_markout_bp_30s"] is None
    assert zero["n_wallets"] == 0


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _write_inputs(
    tmp_path: Path,
    *,
    panel: pl.DataFrame | None = None,
    events: pl.DataFrame | None = None,
) -> tuple[Path, Path]:
    panel_path = tmp_path / "panel.parquet"
    events_path = tmp_path / "events.parquet"
    panel_frame = panel if panel is not None else pl.DataFrame(
        [_panel_row(wallet="a")]
    )
    events_frame = events if events is not None else _three_wallet_events()
    panel_frame.write_parquet(panel_path)
    events_frame.write_parquet(events_path)
    return panel_path, events_path


def _runner_panel() -> pl.DataFrame:
    return pl.DataFrame(
        [
            _panel_row(wallet="a", timestamp=1, cost=10.0, markout=100.0),
            _panel_row(wallet="b", timestamp=2, cost=20.0, markout=0.0),
            _panel_row(wallet="c", timestamp=3, cost=30.0, markout=-50.0),
        ]
    )


def test_runner_artifact_and_note_are_deterministic(
    script, tmp_path: Path
) -> None:
    panel_path, events_path = _write_inputs(
        tmp_path, panel=_runner_panel()
    )

    first = script.build_artifact(
        panel_path=panel_path, events_path=events_path, draws=25, seed=7
    )
    second = script.build_artifact(
        panel_path=panel_path, events_path=events_path, draws=25, seed=7
    )

    assert json.dumps(first, sort_keys=True) == json.dumps(
        second, sort_keys=True
    )
    assert script.render_note(first) == script.render_note(second)

    counts = first["counts"]
    assert counts["panel_fills"] == 3
    assert counts["panel_wallets"] == 3
    assert counts["strict_zero_wallets"] == 1
    assert counts["covered_fill_count"] == 1
    assert first["clean_set_empty"] is False

    difference = first["bootstrap"]["zero_vs_gt_20pct_30s_taker"]
    # Clean a = 100.  Naked (20 * 0 + 30 * -50) / 50 = -30; 100 - (-30).
    assert difference["estimate_bp"] == pytest.approx(130.0)
    assert difference["n_zero_fills"] == 1
    assert difference["n_gt_20pct_fills"] == 2

    covered = first["bootstrap"]["covered_30s_taker"]
    assert covered["estimate_bp"] == pytest.approx(100.0)
    assert covered["n_fills"] == 1

    note = script.render_note(first)
    assert "clean set empty: **no**" in note
    # Every bucket row is rendered, including the empty middle buckets.
    for bucket in clean_wallet.BUCKET_LABELS:
        assert f"| {bucket} | taker |" in note


def test_runner_marks_clean_set_empty(script, tmp_path: Path) -> None:
    events = pl.DataFrame(
        [
            _event(wallet="b", timestamp=1, signed_tokens=5.0, price=0.4),
            _event(
                wallet="b",
                timestamp=2,
                signed_tokens=-10.0,
                price=0.5,
                log_index=1,
            ),
            _event(wallet="c", timestamp=1, signed_tokens=-10.0, price=0.3),
        ]
    )
    panel = pl.DataFrame(
        [
            _panel_row(wallet="b", cost=20.0, markout=10.0),
            _panel_row(wallet="c", cost=30.0, markout=-10.0),
        ]
    )
    panel_path, events_path = _write_inputs(
        tmp_path, panel=panel, events=events
    )

    artifact = script.build_artifact(
        panel_path=panel_path, events_path=events_path, draws=10, seed=7
    )

    assert artifact["clean_set_empty"] is True
    assert artifact["counts"]["strict_zero_wallets"] == 0
    # b's early buy is covered at fill level even though b's wallet share is
    # 0.5; the clean *bucket* is still empty, so the clean set is empty.
    assert artifact["counts"]["covered_fill_count"] == 1
    assert artifact["bootstrap"]["covered_30s_taker"]["n_fills"] == 1
    zero = [
        row for row in artifact["buckets"] if row["bucket"] == "zero"
    ]
    assert len(zero) == 1
    assert zero[0]["n_fills"] == 0
    assert "clean set empty: **yes**" in script.render_note(artifact)


def test_runner_covers_fills_not_wallets(script, tmp_path: Path) -> None:
    """A wallet with naked_share > 0 still has covered fills before its first
    naked sell; only those fills count and feed the covered bootstrap."""

    events = pl.DataFrame(
        [
            _event(wallet="d", timestamp=1, signed_tokens=10.0, price=0.5),
            _event(
                wallet="d",
                timestamp=2,
                signed_tokens=-10.0,
                price=0.6,
                log_index=1,
            ),
            _event(
                wallet="d",
                timestamp=3,
                signed_tokens=-5.0,
                price=0.55,
                log_index=2,
            ),
        ]
    )
    panel = pl.DataFrame(
        [
            _panel_row(wallet="d", timestamp=2, cost=6.0, markout=120.0),
            _panel_row(wallet="d", timestamp=3, cost=2.75, markout=-80.0),
            # No tape fill at this key: unmatched must stay uncovered.
            _panel_row(wallet="d", timestamp=99, cost=1.0, markout=-500.0),
        ]
    )

    coverage = clean_wallet.inventory_coverage(events)
    assert coverage["naked_share"].to_list()[0] > 0.2
    wallet_level = clean_wallet.attach_buckets(panel, coverage)
    # The wallet-level flag would call every row of d uncovered.
    assert wallet_level["covered"].to_list() == [False, False, False]

    fills = clean_wallet.fill_coverage(events)
    flagged, unmatched = script.attach_fill_covered(wallet_level, fills)
    assert flagged.height == panel.height
    # Early sell at ts=2 has cumulative naked 0; ts=3 is after the naked sell.
    assert flagged["covered"].to_list() == [True, False, False]
    assert unmatched == 1

    panel_path, events_path = _write_inputs(
        tmp_path, panel=panel, events=events
    )
    artifact = script.build_artifact(
        panel_path=panel_path, events_path=events_path, draws=10, seed=7
    )

    counts = artifact["counts"]
    assert counts["covered_fill_count"] == 1
    assert counts["unmatched_fill_coverage"] == 1
    assert artifact["clean_set_empty"] is True
    covered = artifact["bootstrap"]["covered_30s_taker"]
    assert covered["n_fills"] == 1
    assert covered["estimate_bp"] == pytest.approx(120.0)


def test_runner_missing_column_exits_two_with_one_line(
    script, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    panel = _runner_panel().drop("markout_bp_300s")
    panel_path, events_path = _write_inputs(tmp_path, panel=panel)
    output = tmp_path / "out.json"
    note = tmp_path / "note.md"

    code = script.main(
        [
            "--panel",
            str(panel_path),
            "--events",
            str(events_path),
            "--output",
            str(output),
            "--note",
            str(note),
            "--bootstrap",
            "10",
        ]
    )

    assert code == 2
    captured = capsys.readouterr()
    assert captured.err.count("\n") == 1
    assert "markout_bp_300s" in captured.err
    assert not output.exists()
    assert not note.exists()


def test_runner_writes_artifact_and_note(
    script, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    panel_path, events_path = _write_inputs(
        tmp_path, panel=_runner_panel()
    )
    output = tmp_path / "out.json"
    note = tmp_path / "note.md"

    code = script.main(
        [
            "--panel",
            str(panel_path),
            "--events",
            str(events_path),
            "--output",
            str(output),
            "--note",
            str(note),
            "--bootstrap",
            "10",
        ]
    )

    assert code == 0
    artifact = json.loads(output.read_text(encoding="utf-8"))
    assert artifact["schema"] == "copy_trade_clean_wallet_v1"
    assert artifact["bootstrap"]["draws"] == 10
    assert artifact["bootstrap"]["seed"] == 20261209
    assert note.read_text(encoding="utf-8") == script.render_note(artifact)
    assert f"data version `{artifact['data_version']}`" in note.read_text(
        encoding="utf-8"
    )
    captured = capsys.readouterr()
    assert "clean_set_empty=False" in captured.out
