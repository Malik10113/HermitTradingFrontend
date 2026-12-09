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
from backend.data.factors import tape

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
    price: float | None = 0.5,
    log_index: int = 0,
    condition: str = "cond-1",
    token: str = "YES",
    **extra: Any,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "wallet": wallet,
        "condition_id": condition,
        "token_symbol": token,
        "timestamp": timestamp,
        "log_index": log_index,
        "signed_tokens": signed_tokens,
        "exec_price": price,
    }
    row.update(extra)
    return row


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
    league: str = "epl",
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "wallet": wallet,
        "condition_id": condition,
        "token_symbol": token,
        "league": league,
        "timestamp": timestamp,
        "role": role,
        "exec_price": 0.5,
        "shares": 20.0,
        "cost_usd": cost,
        "vwap_0s": 0.5,
        "vwap_5s": 0.505,
        "vwap_15s": 0.51,
        "mark_30s": 0.52,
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
    assert by_wallet["a"]["unpriced_sell_fills"] == 0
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
    ] == ["clean", "naked", "naked"]


def test_inventory_coverage_null_share_without_priced_sell() -> None:
    events = pl.DataFrame(
        [_event(wallet="d", timestamp=1, signed_tokens=7.0, price=0.4)]
    )
    coverage = clean_wallet.inventory_coverage(events)

    assert coverage.height == 1
    row = coverage.to_dicts()[0]
    assert row["sell_notional_usd"] == pytest.approx(0.0)
    assert row["naked_share"] is None
    assert row["unpriced_sell_fills"] == 0
    # A buy-only wallet has no naked sell, but the null share is not zeroed.
    assert row["naked_notional_usd"] == pytest.approx(0.0)
    assert clean_wallet.bucket_label(row["naked_share"]) == "not_applicable"


def test_inventory_coverage_restricts_to_requested_wallets() -> None:
    events = _three_wallet_events()
    coverage = clean_wallet.inventory_coverage(events, wallets={"A"})

    assert coverage["wallet"].to_list() == ["a"]
    assert coverage["n_fills"].to_list() == [2]


def test_bucket_label_boundaries() -> None:
    assert clean_wallet.bucket_label(None) == "not_applicable"
    assert clean_wallet.bucket_label(0.0) == "clean"
    assert clean_wallet.bucket_label(-1e-15) == "clean"
    assert clean_wallet.bucket_label(0.00203) == "near_clean"
    assert clean_wallet.bucket_label(0.05) == "near_clean"
    assert clean_wallet.bucket_label(0.0500001) == "partial"
    assert clean_wallet.bucket_label(0.2) == "partial"
    assert clean_wallet.bucket_label(0.2000001) == "naked"
    assert clean_wallet.bucket_label(1.0) == "naked"
    assert clean_wallet.bucket_label(1.5) == "naked"
    assert clean_wallet.bucket_label(float("inf")) == "unknown"
    assert clean_wallet.bucket_label(float("nan")) == "unknown"
    assert clean_wallet.BUCKET_LABELS == (
        "clean",
        "near_clean",
        "partial",
        "naked",
    )
    assert clean_wallet.BUCKET_EDGES == (0.0, 0.05, 0.2)


# ---------------------------------------------------------------------------
# Per-fill coverage
# ---------------------------------------------------------------------------


def test_fill_coverage_is_causal_and_monotone_per_group() -> None:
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


def test_fill_coverage_does_not_leak_across_markets() -> None:
    """A naked sell in market A must not mark market B's own fills uncovered."""

    events = pl.DataFrame(
        [
            # Market A: bought 1 then sells 5 -> 4 naked.
            _event(
                wallet="x",
                timestamp=1,
                signed_tokens=1.0,
                price=0.5,
                condition="A",
            ),
            _event(
                wallet="x",
                timestamp=2,
                signed_tokens=-5.0,
                price=0.5,
                log_index=1,
                condition="A",
            ),
            # Market B is fully covered on its own inventory.
            _event(
                wallet="x",
                timestamp=1,
                signed_tokens=10.0,
                price=0.5,
                condition="B",
            ),
            _event(
                wallet="x",
                timestamp=10,
                signed_tokens=-10.0,
                price=0.6,
                log_index=1,
                condition="B",
            ),
        ]
    )

    fills = clean_wallet.fill_coverage(events)
    b_rows = (
        fills.filter(pl.col("condition_id") == "B")
        .sort("timestamp")
        .to_dicts()
    )
    # Both B rows stay at a zero running naked total: market A's naked sell is
    # a different (wallet, condition, token) group.
    assert [row["cum_naked_usd"] for row in b_rows] == pytest.approx([0.0, 0.0])
    assert b_rows[-1]["naked_usd"] == pytest.approx(0.0)

    a_rows = fills.filter(pl.col("condition_id") == "A").to_dicts()
    assert max(row["cum_naked_usd"] for row in a_rows) == pytest.approx(2.0)


def test_fill_coverage_keeps_null_price_unknown_not_zero() -> None:
    events = pl.DataFrame(
        [
            _event(wallet="x", timestamp=1, signed_tokens=5.0, price=0.5),
            _event(
                wallet="x",
                timestamp=2,
                signed_tokens=-5.0,
                price=0.6,
                log_index=1,
            ),
            # Unpriced naked sell: 10 tokens beyond the position.
            _event(
                wallet="x",
                timestamp=3,
                signed_tokens=-10.0,
                price=None,
                log_index=2,
            ),
        ]
    )

    fills = clean_wallet.fill_coverage(events).sort("timestamp")
    rows = fills.to_dicts()
    assert rows[0]["cum_naked_usd"] == pytest.approx(0.0)
    assert rows[1]["cum_naked_usd"] == pytest.approx(0.0)
    assert rows[2]["naked_tokens"] == pytest.approx(10.0)
    assert rows[2]["naked_usd"] is None
    assert rows[2]["cum_naked_usd"] is None


def test_inventory_coverage_null_share_when_any_sell_is_unpriced() -> None:
    """One unpriced naked sell plus one priced covered sell: no fake zero."""

    events = pl.DataFrame(
        [
            _event(wallet="x", timestamp=1, signed_tokens=5.0, price=0.5),
            _event(
                wallet="x",
                timestamp=2,
                signed_tokens=-5.0,
                price=0.6,
                log_index=1,
            ),
            _event(
                wallet="x",
                timestamp=3,
                signed_tokens=-10.0,
                price=None,
                log_index=2,
            ),
        ]
    )

    coverage = clean_wallet.inventory_coverage(events)
    row = coverage.to_dicts()[0]
    assert row["unpriced_sell_fills"] == 1
    # The priced denominator (3.0) is incomplete, so the share is null rather
    # than 0/3 = 0 (which would label the wallet clean).
    assert row["sell_notional_usd"] == pytest.approx(3.0)
    assert row["naked_share"] is None
    assert clean_wallet.bucket_label(row["naked_share"]) == "not_applicable"


def test_fill_coverage_restriction_keeps_other_wallets_out() -> None:
    events = _three_wallet_events()
    fills = clean_wallet.fill_coverage(events, wallets={"b"})

    assert fills["wallet"].unique().to_list() == ["b"]
    assert fills.height == 2


def test_fill_coverage_tie_break_matches_tape_clamp() -> None:
    """Tied (timestamp, log_index) fills must use the registered tie-break."""

    events = pl.DataFrame(
        [
            # Sell is first in the input frame but has the higher fingerprint.
            _event(
                wallet="t",
                timestamp=1,
                signed_tokens=-10.0,
                price=0.6,
                tx_fingerprint=2,
            ),
            _event(
                wallet="t",
                timestamp=1,
                signed_tokens=10.0,
                price=0.5,
                tx_fingerprint=1,
            ),
        ]
    )

    ours = clean_wallet.inventory_coverage(events).to_dicts()[0]
    tape_view = tape.wallet_inventory_completeness(events).to_dicts()[0]
    assert clean_wallet.tie_break_column(events.columns) == "tx_fingerprint"
    assert ours["naked_tokens"] == pytest.approx(0.0)
    assert ours["naked_tokens"] == pytest.approx(tape_view["naked_tokens"])
    assert ours["naked_share"] == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Attaching buckets
# ---------------------------------------------------------------------------


def test_attach_buckets_preserves_rows_and_keeps_splits_apart() -> None:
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
    assert "covered" not in attached.columns
    assert "row_covered" not in attached.columns
    rows = {row["wallet"]: row for row in attached.to_dicts()}
    assert rows["a"]["wallet_covered"] is True
    assert rows["a"]["wallet_bucket"] == "clean"
    assert rows["a"]["naked_share"] == pytest.approx(0.0)
    assert rows["b"]["wallet_covered"] is False
    assert rows["b"]["wallet_bucket"] == "naked"
    assert rows["c"]["wallet_covered"] is False
    assert rows["c"]["wallet_bucket"] == "naked"
    # A wallet with no coverage row is missing, not clean and not applicable.
    assert rows["missing"]["wallet_covered"] is False
    assert rows["missing"]["wallet_bucket"] == "unknown"
    assert rows["missing"]["naked_share"] is None


def test_attach_buckets_marks_null_share_not_applicable() -> None:
    events = pl.DataFrame(
        [_event(wallet="buyer", timestamp=1, signed_tokens=7.0, price=0.4)]
    )
    coverage = clean_wallet.inventory_coverage(events)
    panel = pl.DataFrame([_panel_row(wallet="buyer")])

    attached = clean_wallet.attach_buckets(panel, coverage)
    row = attached.to_dicts()[0]
    assert row["naked_share"] is None
    assert row["wallet_bucket"] == "not_applicable"
    assert row["wallet_covered"] is False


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
                "wallet_bucket": "clean",
                "role": "taker",
                "wallet": "a",
                "cost_usd": 10.0,
                "markout_bp_30s": 100.0,
            },
            {
                "wallet_bucket": "clean",
                "role": "taker",
                "wallet": "b",
                "cost_usd": 30.0,
                "markout_bp_30s": 0.0,
            },
            {
                "wallet_bucket": "clean",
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
    clean = summary.filter(pl.col("bucket") == "clean").to_dicts()[0]
    assert clean["n_fills"] == 3
    assert clean["n_wallets"] == 3
    assert clean["notional_usd"] == pytest.approx(90.0)
    assert clean["n_markout_bp_30s"] == 2
    assert clean["n_null_markout_bp_30s"] == 1
    # (10 * 100 + 30 * 0) / (10 + 30); the null fill carries no weight.
    assert clean["mean_markout_bp_30s"] == pytest.approx(25.0)

    empty = summary.filter(pl.col("bucket") == "near_clean").to_dicts()[0]
    assert empty["n_fills"] == 0
    assert empty["n_wallets"] == 0
    assert empty["mean_markout_bp_30s"] is None
    assert empty["notional_usd"] == pytest.approx(0.0)


def test_wallet_bucket_counts_include_not_applicable() -> None:
    panel = pl.DataFrame(
        [
            {
                "wallet_bucket": "clean",
                "wallet": "a",
                "markout_bp_30s": 1.0,
            },
            {
                "wallet_bucket": "not_applicable",
                "wallet": "buyer",
                "markout_bp_30s": None,
            },
            {
                "wallet_bucket": "not_applicable",
                "wallet": "buyer",
                "markout_bp_30s": 2.0,
            },
        ]
    )
    counts = clean_wallet.wallet_bucket_counts(panel)
    by_bucket = {row["bucket"]: row for row in counts.to_dicts()}
    assert by_bucket["not_applicable"]["n_wallets"] == 1
    assert by_bucket["not_applicable"]["n_fills"] == 2
    assert by_bucket["not_applicable"]["n_markout_bp_30s"] == 1
    assert by_bucket["clean"]["n_fills"] == 1


def test_bucket_summary_keeps_clean_row_when_clean_set_is_empty() -> None:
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

    clean = summary.filter(pl.col("bucket") == "clean").to_dicts()[0]
    assert clean["n_fills"] == 0
    assert clean["mean_markout_bp_30s"] is None
    assert clean["n_wallets"] == 0


# ---------------------------------------------------------------------------
# Interval and contrast
# ---------------------------------------------------------------------------


def test_interval_is_the_registered_5_95_percentile(script) -> None:
    samples = [float(value) for value in range(101)]
    low, high = script._interval(samples, 100)
    # 0.05 and 0.95 quantiles of 0..100 (linear interpolation).
    assert low == pytest.approx(5.0)
    assert high == pytest.approx(95.0)
    assert script.CI_LEVEL == pytest.approx(0.90)
    assert script.INTERVAL_LABEL == "5-95"


def test_difference_bootstrap_is_naked_minus_clean(script) -> None:
    panel = pl.DataFrame(
        [
            {
                "wallet_bucket": "clean",
                "role": "taker",
                "wallet": "c1",
                "cost_usd": 10.0,
                "markout_bp_30s": -10.0,
            },
            {
                "wallet_bucket": "naked",
                "role": "taker",
                "wallet": "n1",
                "cost_usd": 10.0,
                "markout_bp_30s": 50.0,
            },
        ]
    )
    result = script.difference_bootstrap(panel, draws=10, seed=7)
    # Naked is higher, so the registered contrast is positive.
    assert result["estimate_bp"] == pytest.approx(60.0)
    assert "naked minus clean" in result["statistic"]
    assert result["ci_level"] == pytest.approx(0.90)


# ---------------------------------------------------------------------------
# Capture
# ---------------------------------------------------------------------------


def test_capture_ratio_is_ratio_of_means_and_respects_min_cell(script) -> None:
    def row(wallet: str) -> dict[str, Any]:
        return {
            "wallet": wallet,
            "role": "taker",
            "wallet_bucket": "clean",
            "vwap_0s": 0.5,
            "vwap_5s": 0.55,
            "vwap_15s": 0.52,
            "mark_30s": 0.6,
        }

    enough = pl.DataFrame([row(f"w{index}") for index in range(250)])
    result = script.capture_ratios(enough)
    cell = result["cells"]["clean"]["capture_5s"]
    assert cell["n"] == 250
    assert cell["mean_raw_bp"] == pytest.approx(2000.0)
    assert cell["mean_capture_bp"] == pytest.approx(1000.0)
    assert cell["ratio"] == pytest.approx(0.5)
    fifteen = result["cells"]["clean"]["capture_15s"]
    assert fifteen["ratio"] == pytest.approx(0.8)
    assert result["cells"]["naked"]["capture_5s"]["n"] == 0

    sparse = pl.DataFrame([row(f"w{index}") for index in range(10)])
    sparse_result = script.capture_ratios(sparse)
    sparse_cell = sparse_result["cells"]["clean"]["capture_5s"]
    assert sparse_cell["n"] == 10
    assert sparse_cell["ratio"] is None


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

    difference = first["bootstrap"]["naked_minus_clean_30s_taker"]
    # Clean a = 100.  Naked b/c = (20 * 0 + 30 * -50) / 50 = -30;
    # registered contrast is naked - clean = -130.
    assert difference["estimate_bp"] == pytest.approx(-130.0)
    assert difference["n_clean_fills"] == 1
    assert difference["n_naked_fills"] == 2

    covered = first["bootstrap"]["covered_30s_taker"]
    assert covered["estimate_bp"] == pytest.approx(100.0)
    assert covered["n_fills"] == 1

    assert first["reference"]["estimate_bp"] == pytest.approx(
        (10 * 100 + 20 * 0 + 30 * -50) / 60.0
    )
    labels = {row["bucket"] for row in first["wallet_buckets"]}
    assert {"clean", "naked", "near_clean", "partial"}.issubset(labels)
    assert "not_applicable" in labels

    note = script.render_note(first)
    assert "clean set empty (wallet level): **no**" in note
    assert "`naked` minus `clean`" in note
    assert "5-95% CI" in note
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
            _panel_row(wallet="b", timestamp=1, cost=20.0, markout=10.0),
            _panel_row(wallet="c", timestamp=1, cost=30.0, markout=-10.0),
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
    assert artifact["counts"]["covered_subset_empty"] is False
    assert artifact["bootstrap"]["covered_30s_taker"]["n_fills"] == 1
    clean = [
        row for row in artifact["buckets"] if row["bucket"] == "clean"
    ]
    assert len(clean) == 1
    assert clean[0]["n_fills"] == 0
    assert "clean set empty (wallet level): **yes**" in script.render_note(
        artifact
    )


def test_clean_set_empty_is_wallet_level_not_row_level(
    script, tmp_path: Path
) -> None:
    """A clean wallet whose only panel fills are maker still makes the set."""

    events = pl.DataFrame(
        [
            _event(wallet="e", timestamp=1, signed_tokens=10.0, price=0.5),
            _event(
                wallet="e",
                timestamp=2,
                signed_tokens=-10.0,
                price=0.6,
                log_index=1,
            ),
        ]
    )
    panel = pl.DataFrame(
        [
            _panel_row(
                wallet="e", timestamp=2, role="maker", cost=6.0, markout=20.0
            )
        ]
    )
    panel_path, events_path = _write_inputs(
        tmp_path, panel=panel, events=events
    )

    artifact = script.build_artifact(
        panel_path=panel_path, events_path=events_path, draws=10, seed=7
    )
    assert artifact["counts"]["strict_zero_wallets"] == 1
    # No covered *taker* fill exists, but that is the row-level sensitivity.
    assert artifact["counts"]["covered_fill_count"] == 0
    assert artifact["counts"]["covered_subset_empty"] is True
    assert artifact["clean_set_empty"] is False
    assert "clean set empty (wallet level): **no**" in script.render_note(
        artifact
    )


def test_runner_reports_not_applicable_and_unpriced(script, tmp_path: Path) -> None:
    events = pl.DataFrame(
        [
            _event(wallet="buyer", timestamp=1, signed_tokens=7.0, price=0.4),
            _event(wallet="x", timestamp=1, signed_tokens=5.0, price=0.5),
            _event(
                wallet="x",
                timestamp=2,
                signed_tokens=-5.0,
                price=0.6,
                log_index=1,
            ),
            _event(
                wallet="x",
                timestamp=3,
                signed_tokens=-10.0,
                price=None,
                log_index=2,
            ),
        ]
    )
    panel = pl.DataFrame(
        [
            _panel_row(wallet="buyer", timestamp=1),
            _panel_row(wallet="x", timestamp=2),
            _panel_row(wallet="x", timestamp=3),
        ]
    )
    panel_path, events_path = _write_inputs(
        tmp_path, panel=panel, events=events
    )

    artifact = script.build_artifact(
        panel_path=panel_path, events_path=events_path, draws=10, seed=7
    )
    counts = artifact["counts"]
    assert counts["not_applicable_wallets"] == 2  # buyer and the unpriced x
    assert counts["unpriced_sell_wallets"] == 1
    assert counts["unpriced_sell_fills"] == 1
    assert counts["priced_sell_wallets"] == 0
    rows = {row["bucket"]: row for row in artifact["wallet_buckets"]}
    assert rows["not_applicable"]["n_fills"] == 3
    # No priced-sell wallet exists, so the wallet-level clean set is empty.
    assert artifact["clean_set_empty"] is True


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
            # No tape fill at this key: unmatched must stay null.
            _panel_row(wallet="d", timestamp=99, cost=1.0, markout=-500.0),
        ]
    )

    coverage = clean_wallet.inventory_coverage(events)
    assert coverage["naked_share"].to_list()[0] > 0.2
    wallet_level = clean_wallet.attach_buckets(panel, coverage)
    # The wallet-level flag would call every row of d uncovered.
    assert wallet_level["wallet_covered"].to_list() == [False, False, False]

    fills = clean_wallet.fill_coverage(events)
    flagged, unmatched, null_covered = script.attach_fill_covered(
        wallet_level, fills
    )
    assert flagged.height == panel.height
    # Early sell at ts=2 has cumulative naked 0; ts=3 is after the naked sell;
    # ts=99 has no tape key at all.
    assert flagged["row_covered"].to_list() == [True, False, None]
    assert unmatched == 1
    assert null_covered == 0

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


def test_runner_trades_parquet_keeps_both_splits(script, tmp_path: Path) -> None:
    panel_path, events_path = _write_inputs(
        tmp_path, panel=_runner_panel()
    )
    output = tmp_path / "out.json"
    trades = tmp_path / "trades.parquet"
    note = tmp_path / "note.md"

    code = script.main(
        [
            "--panel",
            str(panel_path),
            "--events",
            str(events_path),
            "--output",
            str(output),
            "--trades",
            str(trades),
            "--note",
            str(note),
            "--bootstrap",
            "10",
        ]
    )
    assert code == 0
    frame = pl.read_parquet(trades)
    assert frame.columns == list(script.TRADES_COLUMNS)
    assert frame.height == 3
    assert frame["wallet_bucket"].to_list() == ["clean", "naked", "naked"]
    assert frame["row_covered"].dtype == pl.Boolean
    assert frame["capture_5s"].is_not_null().all()
    artifact = json.loads(output.read_text(encoding="utf-8"))
    assert artifact["trades_path"] == str(trades)
    assert artifact["provenance"]["code_version"]
    assert artifact["provenance"]["git_sha"]


def test_data_version_distinguishes_code_versions(
    script, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel_path, events_path = _write_inputs(
        tmp_path, panel=_runner_panel()
    )
    monkeypatch.setenv("HTF_CODE_VERSION", "aaaa1111")
    first = script.build_artifact(
        panel_path=panel_path, events_path=events_path, draws=5, seed=7
    )
    monkeypatch.setenv("HTF_CODE_VERSION", "bbbb2222")
    second = script.build_artifact(
        panel_path=panel_path, events_path=events_path, draws=5, seed=7
    )
    assert first["provenance"]["code_version"] == "aaaa1111"
    assert second["provenance"]["code_version"] == "bbbb2222"
    assert first["data_version"] != second["data_version"]


def test_runner_fails_on_wholesale_join_mismatch(script, tmp_path: Path) -> None:
    panel = pl.DataFrame(
        [_panel_row(wallet="a", timestamp=999, condition="other-cond")]
    )
    panel_path, events_path = _write_inputs(
        tmp_path, panel=panel, events=_three_wallet_events()
    )
    with pytest.raises(ValueError, match="wholesale fill-coverage join"):
        script.build_artifact(
            panel_path=panel_path, events_path=events_path, draws=5, seed=7
        )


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
    trades = tmp_path / "trades.parquet"
    note = tmp_path / "note.md"

    code = script.main(
        [
            "--panel",
            str(panel_path),
            "--events",
            str(events_path),
            "--output",
            str(output),
            "--trades",
            str(trades),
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
    assert artifact["bootstrap"]["ci_level"] == pytest.approx(0.90)
    assert artifact["bootstrap"]["interval"] == "5-95"
    assert artifact["provenance"]["bucket_edges"] == [0.0, 0.05, 0.2]
    assert note.read_text(encoding="utf-8") == script.render_note(artifact)
    assert f"data version `{artifact['data_version']}`" in note.read_text(
        encoding="utf-8"
    )
    assert artifact["artifact_path"] in note.read_text(encoding="utf-8")
    captured = capsys.readouterr()
    assert "clean_set_empty=False" in captured.out
