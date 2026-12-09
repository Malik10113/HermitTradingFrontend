"""Synthetic, offline tests for NegRisk conversion attribution.

Every row is constructed here; nothing reads the network, ``var/`` or the
sibling data repository.  The fixtures pin the contract of
``backend/data/copy_trade/conversions.py`` (one event with three outcomes, one
NO buy, one full-set conversion) and of the runner's deterministic note.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade.conversions import (
    ATTRIBUTION_SCHEMA,
    CONVERSION_LEG_COLUMNS,
    attribution_summary,
    build_event_map,
    conversion_legs,
    expand_conversions,
)
from backend.data.copy_trade.onchain import (
    ACTIVITY_COLUMNS,
    SNAPSHOT_COLUMNS,
    normalise_activity,
    normalise_snapshots,
)

WALLET = "0x" + "ab" * 20
EVENT_ID = "331909"
EVENT_SLUG = "epl-ars-ful-2025-04-01"
CONVERSION_CONDITION = "0x" + "cc" * 32

CONDITION_A = "0x" + "a1" * 32
CONDITION_B = "0x" + "b1" * 32
CONDITION_C = "0x" + "c1" * 32
YES_A, NO_A = "1001", "2001"
YES_B, NO_B = "1002", "2002"
YES_C, NO_C = "1003", "2003"

DAY = "2026-01-01"


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_conversion_attribution.py"
    spec = importlib.util.spec_from_file_location("htf_conversion_attribution", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


def markets_frame() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "condition_id": [CONDITION_A, CONDITION_B, CONDITION_C],
            "token1": [YES_A, YES_B, YES_C],
            "token2": [NO_A, NO_B, NO_C],
            "event_id": [EVENT_ID] * 3,
            "event_slug": [EVENT_SLUG] * 3,
            "neg_risk": [1, 1, 1],
        }
    )


def activity_row(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "proxy_wallet": WALLET,
        "timestamp": 100,
        "type": "TRADE",
        "condition_id": CONDITION_A,
        "token_id": NO_A,
        "side": "BUY",
        "size": 5.0,
        "usdc_size": 2.5,
        "price": 0.5,
        "outcome_index": 1,
        "transaction_hash": "0x1",
        "event_slug": EVENT_SLUG,
        "title": "Arsenal Fulham",
    }
    row.update(overrides)
    return row


def conversion_row(**overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "proxy_wallet": WALLET,
        "timestamp": 200,
        "type": "CONVERSION",
        "condition_id": CONVERSION_CONDITION,
        "token_id": "",
        "side": "",
        "size": 5.0,
        "usdc_size": 0.0,
        "price": None,
        "outcome_index": 999,
        "transaction_hash": "0xconv",
        "event_slug": EVENT_SLUG,
        "title": "Arsenal Fulham",
    }
    row.update(overrides)
    return row


def holdings_frame(rows: list[dict[str, object]]) -> pl.DataFrame:
    return pl.DataFrame(
        rows,
        schema_overrides={
            "wallet": pl.Utf8,
            "token_id": pl.Utf8,
            "shares": pl.Float64,
        },
    )


# ---------------------------------------------------------------------------
# Event map
# ---------------------------------------------------------------------------


def test_build_event_map_uses_token1_as_yes_and_counts_outcomes() -> None:
    markets = markets_frame().vstack(
        pl.DataFrame(
            {
                "condition_id": [CONDITION_A],
                "token1": [YES_A],
                "token2": [NO_A],
                "event_id": [EVENT_ID],
                "event_slug": [EVENT_SLUG],
                "neg_risk": [1],
            }
        )
    )

    event_map = build_event_map(markets)

    assert event_map.columns == [
        "event_id",
        "event_slug",
        "condition_id",
        "yes_token_id",
        "no_token_id",
        "n_outcomes",
    ]
    assert event_map.height == 3
    assert event_map["n_outcomes"].to_list() == [3, 3, 3]
    row = event_map.filter(pl.col("condition_id") == CONDITION_A).row(0, named=True)
    assert row["yes_token_id"] == YES_A
    assert row["no_token_id"] == NO_A
    assert row["event_id"] == EVENT_ID


def test_build_event_map_rejects_a_frame_without_tokens() -> None:
    with pytest.raises(ValueError, match="missing column"):
        build_event_map(pl.DataFrame({"condition_id": [CONDITION_A]}))


# ---------------------------------------------------------------------------
# Full-set expansion
# ---------------------------------------------------------------------------


def test_full_set_conversion_exports_burn_and_mints() -> None:
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=5.0, usdc_size=2.5, timestamp=100),
            conversion_row(size=5.0, usdc_size=0.0, timestamp=200),
        ]
    )
    event_map = build_event_map(markets_frame())

    expanded, legs = expand_conversions(activity, event_map)

    attributed = legs.filter(pl.col("status") == "attributed")
    assert attributed.height == 3
    assert set(attributed["leg_role"].to_list()) == {"burn_no", "mint_yes"}
    burn = attributed.filter(pl.col("leg_role") == "burn_no").row(0, named=True)
    assert burn["token_id"] == NO_A
    assert burn["side"] == "SELL"
    assert burn["shares"] == 5.0
    assert burn["burned_token_id"] == NO_A
    assert burn["burned_condition_id"] == CONDITION_A
    assert burn["transaction_hash"] == "0xconv"
    minted = {
        row["token_id"]: row["side"]
        for row in attributed.filter(pl.col("leg_role") == "mint_yes").iter_rows(
            named=True
        )
    }
    assert minted == {YES_B: "BUY", YES_C: "BUY"}

    # The original CONVERSION row is gone; each leg is an ordinary TRADE.
    assert "CONVERSION" not in expanded["type"].to_list()
    assert expanded.height == 4
    trades = expanded.filter(pl.col("type") == "TRADE")
    assert set(trades["transaction_hash"].to_list()) == {"0x1", "0xconv"}


def test_expansion_preserves_columns_types_and_row_order() -> None:
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=5.0, timestamp=100),
            conversion_row(size=5.0, timestamp=200),
        ]
    )
    expanded, _ = expand_conversions(activity, build_event_map(markets_frame()))

    assert expanded.columns == list(ACTIVITY_COLUMNS)
    assert expanded.schema == activity.schema
    # Original order is kept: the pre-conversion trade, then the burn, then
    # the two mints sorted by condition id.
    assert expanded["token_id"].to_list() == [NO_A, NO_A, YES_B, YES_C]
    assert expanded["side"].to_list() == ["BUY", "SELL", "BUY", "BUY"]
    assert expanded["size"].to_list() == [5.0, 5.0, 5.0, 5.0]
    assert expanded["price"].to_list() == [0.5, None, None, None]


def test_same_timestamp_trade_is_prior_to_the_conversion() -> None:
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=5.0, timestamp=200),
            conversion_row(size=5.0, timestamp=200),
        ]
    )

    legs = conversion_legs(activity, build_event_map(markets_frame()))

    assert legs.filter(pl.col("status") == "attributed").height == 3


# ---------------------------------------------------------------------------
# Never guess
# ---------------------------------------------------------------------------


def test_zero_no_candidates_is_unattributed() -> None:
    activity = normalise_activity([conversion_row(size=5.0)])
    legs = conversion_legs(activity, build_event_map(markets_frame()))

    assert legs.height == 1
    row = legs.row(0, named=True)
    assert row["status"] == "unattributed"
    assert row["reason"] == "no_no_balance"
    assert row["token_id"] == ""
    assert row["side"] == ""


def test_two_no_candidates_is_unattributed() -> None:
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=5.0, timestamp=100, transaction_hash="0x1"),
            activity_row(token_id=NO_B, size=5.0, timestamp=150, transaction_hash="0x2"),
            conversion_row(size=5.0, timestamp=200),
        ]
    )
    legs = conversion_legs(activity, build_event_map(markets_frame()))

    assert legs.height == 1
    assert legs.row(0, named=True)["reason"] == "ambiguous_no_balance"


def test_unknown_event_is_unattributed() -> None:
    activity = normalise_activity(
        [conversion_row(size=5.0, event_slug="not-an-event")]
    )
    legs = conversion_legs(activity, build_event_map(markets_frame()))

    assert legs.row(0, named=True)["reason"] == "event_unresolved"


def test_partial_balance_is_unattributed() -> None:
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=2.0, timestamp=100),
            conversion_row(size=5.0, timestamp=200),
        ]
    )
    legs = conversion_legs(activity, build_event_map(markets_frame()))

    assert legs.row(0, named=True)["reason"] == "insufficient_no_balance"


def test_usdc_nonzero_without_holdings_is_not_expanded() -> None:
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=5.0, timestamp=100),
            conversion_row(size=5.0, usdc_size=2.0, timestamp=200),
        ]
    )
    legs = conversion_legs(activity, build_event_map(markets_frame()))

    assert legs.row(0, named=True)["reason"] == "usdc_nonzero_no_holdings"


def test_usdc_nonzero_is_attributed_on_unique_exact_holdings() -> None:
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=5.0, timestamp=100),
            conversion_row(size=5.0, usdc_size=2.0, timestamp=200),
        ]
    )
    holdings = holdings_frame(
        [{"wallet": WALLET, "token_id": NO_A, "shares": 5.0}]
    )

    legs = conversion_legs(
        activity, build_event_map(markets_frame()), holdings=holdings
    )

    assert legs.filter(pl.col("status") == "attributed").height == 3
    assert set(
        legs.filter(pl.col("status") == "attributed")["reason"].to_list()
    ) == {"usdc_nonzero_unique_exact_holdings"}


def test_usdc_nonzero_with_inexact_holdings_is_not_expanded() -> None:
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=5.0, timestamp=100),
            conversion_row(size=5.0, usdc_size=2.0, timestamp=200),
        ]
    )
    holdings = holdings_frame(
        [{"wallet": WALLET, "token_id": NO_A, "shares": 7.0}]
    )

    legs = conversion_legs(
        activity, build_event_map(markets_frame()), holdings=holdings
    )

    assert legs.row(0, named=True)["reason"] == "usdc_nonzero_not_exact"


def test_holdings_break_a_tie_between_two_no_tokens() -> None:
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=5.0, timestamp=100, transaction_hash="0x1"),
            activity_row(token_id=NO_B, size=5.0, timestamp=100, transaction_hash="0x2"),
            conversion_row(size=5.0, timestamp=200),
        ]
    )
    holdings = holdings_frame(
        [{"wallet": WALLET, "token_id": NO_B, "shares": 6.0}]
    )

    legs = conversion_legs(
        activity, build_event_map(markets_frame()), holdings=holdings
    )

    burn = legs.filter(pl.col("leg_role") == "burn_no").row(0, named=True)
    assert burn["token_id"] == NO_B


# ---------------------------------------------------------------------------
# Untouched rows and summary
# ---------------------------------------------------------------------------


def test_expand_leaves_unattributed_conversions_intact() -> None:
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=5.0, timestamp=100),
            conversion_row(size=5.0, timestamp=200),
            conversion_row(
                size=1.0, timestamp=300, transaction_hash="0xother", event_slug=""
            ),
        ]
    )
    expanded, legs = expand_conversions(activity, build_event_map(markets_frame()))

    assert expanded.height == 5  # trade + 3 legs + the untouched conversion
    assert expanded.schema == activity.schema
    assert expanded.columns == list(ACTIVITY_COLUMNS)
    untouched = expanded.filter(pl.col("type") == "CONVERSION")
    assert untouched.height == 1
    assert untouched.row(0, named=True)["transaction_hash"] == "0xother"
    assert legs.filter(pl.col("status") == "unattributed").height == 1


def test_attribution_summary_counts_match_the_fixture() -> None:
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=5.0, timestamp=100),
            conversion_row(size=5.0, timestamp=200),
            conversion_row(
                size=2.0, timestamp=300, transaction_hash="0xother", event_slug=""
            ),
        ]
    )
    _, legs = expand_conversions(activity, build_event_map(markets_frame()))

    summary = attribution_summary(legs)

    assert summary["n_conversions"] == 2
    assert summary["n_attributed"] == 1
    assert summary["n_unattributed"] == 1
    assert summary["n_mint_legs"] == 2
    assert summary["shares_attributed"] == 5.0
    assert summary["shares_unattributed"] == 2.0
    assert summary["by_status"] == {"attributed": 1, "unattributed": 1}
    assert summary["by_reason"] == {"event_unresolved": 1}
    assert set(legs.columns) == set(CONVERSION_LEG_COLUMNS)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _write_runner_inputs(directory: Path) -> dict[str, Path]:
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=10.0, usdc_size=5.0, timestamp=100),
            conversion_row(size=10.0, usdc_size=0.0, timestamp=200),
        ]
    )
    markets = markets_frame()
    snapshots = normalise_snapshots(
        [
            {
                "wallet": WALLET,
                "asset": YES_B,
                "condition_id": CONDITION_B,
                "outcome": "Yes",
                "size": 10.0,
                "avg_price": 0.5,
                "cost_basis": 5.0,
                "value": 5.0,
            },
            {
                "wallet": WALLET,
                "asset": YES_C,
                "condition_id": CONDITION_C,
                "outcome": "Yes",
                "size": 10.0,
                "avg_price": 0.5,
                "cost_basis": 5.0,
                "value": 5.0,
            },
        ],
        date=DAY,
    )
    assert snapshots.columns == list(SNAPSHOT_COLUMNS)

    paths = {
        "activity": directory / "activity.parquet",
        "markets": directory / "markets.parquet",
        "snapshots": directory / "snapshots.parquet",
        "output": directory / "artifact.json",
        "note": directory / "note.md",
    }
    activity.write_parquet(paths["activity"])
    markets.write_parquet(paths["markets"])
    snapshots.write_parquet(paths["snapshots"])
    return paths


def test_runner_improves_reconciliation_and_renders_a_deterministic_note(
    script, tmp_path: Path
) -> None:
    paths = _write_runner_inputs(tmp_path)
    args = script.build_parser().parse_args(
        [
            "--activity",
            str(paths["activity"]),
            "--markets",
            str(paths["markets"]),
            "--snapshots",
            str(paths["snapshots"]),
            "--output",
            str(paths["output"]),
            "--note",
            str(paths["note"]),
        ]
    )

    artifact = script.run(args)

    assert artifact["schema"] == script.ARTIFACT_SCHEMA
    assert artifact["attribution"]["schema"] == ATTRIBUTION_SCHEMA
    assert artifact["attribution"]["summary"]["n_conversions"] == 1
    assert artifact["attribution"]["summary"]["n_attributed"] == 1
    before = artifact["reconcile_before"]["summary"]["unexplained_fraction"]
    after = artifact["reconcile_after"]["summary"]["unexplained_fraction"]
    assert before is not None and after is not None
    assert before > after
    assert after == pytest.approx(0.0)

    stored = json.loads(paths["output"].read_text(encoding="utf-8"))
    assert stored == artifact
    note = paths["note"].read_text(encoding="utf-8")
    assert script._render_note(artifact) == note
    assert script._render_note(artifact) == script._render_note(artifact)
    assert "Unexplained fraction" in note
    assert "usdc_size" in note


def test_runner_exits_two_on_a_missing_column(script, tmp_path: Path) -> None:
    paths = _write_runner_inputs(tmp_path)
    pl.DataFrame({"condition_id": [CONDITION_A]}).write_parquet(paths["markets"])

    code = script.main(
        [
            "--activity",
            str(paths["activity"]),
            "--markets",
            str(paths["markets"]),
            "--snapshots",
            str(paths["snapshots"]),
            "--output",
            str(paths["output"]),
            "--note",
            str(paths["note"]),
        ]
    )

    assert code == 2
    assert not paths["output"].exists()
