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
    conversion_plan,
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
    stamped = [{"wallet": WALLET, "timestamp": 150, **row} for row in rows]
    return pl.DataFrame(
        stamped,
        schema_overrides={
            "wallet": pl.Utf8,
            "token_id": pl.Utf8,
            "shares": pl.Float64,
            "timestamp": pl.Int64,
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


@pytest.mark.parametrize("side", [None, "", "HOLD"])
def test_applied_delta_trade_with_unknown_side_is_not_applied(side: str | None) -> None:
    from backend.data.copy_trade.conversions import _applied_delta

    activity = normalise_activity([activity_row(side=side, size=5.0)])

    assert _applied_delta(activity.row(0, named=True)) is None


def test_applied_delta_trade_sides_sign_buy_and_sell_unchanged() -> None:
    from backend.data.copy_trade.conversions import _applied_delta

    buy = normalise_activity([activity_row(side="BUY", size=5.0)])
    sell = normalise_activity([activity_row(side="sell", size=5.0, transaction_hash="0x2")])

    assert _applied_delta(buy.row(0, named=True)) == (NO_A, 5.0)
    assert _applied_delta(sell.row(0, named=True)) == (NO_A, -5.0)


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
# Event precedence
# ---------------------------------------------------------------------------

CONDITION_D = "0x" + "d1" * 32
YES_D, NO_D = "1004", "2004"
EVENT_ID_Z = "999"
EVENT_SLUG_Z = "epl-che-abc-2025-04-01"


def two_event_markets() -> pl.DataFrame:
    """``CONDITION_A`` is listed under two events; ``CONDITION_D`` by one."""

    return pl.DataFrame(
        {
            "condition_id": [CONDITION_A, CONDITION_B, CONDITION_A, CONDITION_C, CONDITION_D],
            "token1": [YES_A, YES_B, YES_A, YES_C, YES_D],
            "token2": [NO_A, NO_B, NO_A, NO_C, NO_D],
            "event_id": [EVENT_ID, EVENT_ID, EVENT_ID_Z, EVENT_ID_Z, EVENT_ID_Z],
            "event_slug": [EVENT_SLUG, EVENT_SLUG, EVENT_SLUG_Z, EVENT_SLUG_Z, EVENT_SLUG_Z],
            "neg_risk": [1, 1, 1, 1, 1],
        }
    )


def test_duplicated_condition_resolves_by_slug() -> None:
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=5.0, timestamp=100),
            conversion_row(
                size=5.0,
                timestamp=200,
                condition_id=CONDITION_A,
                event_slug=EVENT_SLUG_Z,
            ),
        ]
    )

    legs = conversion_legs(activity, build_event_map(two_event_markets()))

    attributed = legs.filter(pl.col("status") == "attributed")
    assert attributed.height == 3
    # The shared condition names both events, so the slug decides: event Z.
    assert set(attributed["event_id"].to_list()) == {EVENT_ID_Z}
    assert set(attributed["event_slug"].to_list()) == {EVENT_SLUG_Z}


def test_disagreeing_slug_and_condition_is_unattributed() -> None:
    markets = markets_frame().vstack(
        pl.DataFrame(
            {
                "condition_id": [CONDITION_D],
                "token1": [YES_D],
                "token2": [NO_D],
                "event_id": [EVENT_ID_Z],
                "event_slug": [EVENT_SLUG_Z],
                "neg_risk": [1],
            }
        )
    )
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=5.0, timestamp=100),
            # The row's condition belongs to EVENT_ID, its slug to EVENT_ID_Z.
            conversion_row(
                size=5.0,
                timestamp=200,
                condition_id=CONDITION_A,
                event_slug=EVENT_SLUG_Z,
            ),
        ]
    )

    legs = conversion_legs(activity, build_event_map(markets))

    row = legs.row(0, named=True)
    assert row["status"] == "unattributed"
    assert row["reason"] == "event_slug_condition_conflict"
    assert row["event_id"] == ""
    assert row["event_slug"] == ""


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
    row = legs.row(0, named=True)
    assert row["status"] == "unattributed"
    assert row["reason"] == "ambiguous_no_balance"


def test_unknown_event_is_unattributed() -> None:
    activity = normalise_activity(
        [conversion_row(size=5.0, event_slug="not-an-event")]
    )
    legs = conversion_legs(activity, build_event_map(markets_frame()))

    row = legs.row(0, named=True)
    assert row["status"] == "unattributed"
    assert row["reason"] == "event_unresolved"


def test_partial_balance_is_unattributed() -> None:
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=2.0, timestamp=100),
            conversion_row(size=5.0, timestamp=200),
        ]
    )
    legs = conversion_legs(activity, build_event_map(markets_frame()))

    row = legs.row(0, named=True)
    assert row["status"] == "unattributed"
    assert row["reason"] == "insufficient_no_balance"


def test_usdc_nonzero_without_holdings_is_not_expanded() -> None:
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=5.0, timestamp=100),
            conversion_row(size=5.0, usdc_size=2.0, timestamp=200),
        ]
    )
    legs = conversion_legs(activity, build_event_map(markets_frame()))

    row = legs.row(0, named=True)
    assert row["status"] == "unattributed"
    assert row["reason"] == "usdc_nonzero_no_holdings"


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

    row = legs.row(0, named=True)
    assert row["status"] == "unattributed"
    assert row["reason"] == "usdc_nonzero_not_exact"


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


def test_holdings_after_the_conversion_cannot_supply_the_burn() -> None:
    activity = normalise_activity([conversion_row(size=5.0, timestamp=200)])
    holdings = holdings_frame(
        [{"token_id": NO_A, "shares": 5.0, "timestamp": 300}]
    )

    legs = conversion_legs(
        activity, build_event_map(markets_frame()), holdings=holdings
    )

    row = legs.row(0, named=True)
    assert row["status"] == "unattributed"
    assert row["reason"] == "no_no_balance"


def test_holdings_use_only_rows_at_or_before_the_conversion() -> None:
    activity = normalise_activity([conversion_row(size=5.0, timestamp=200)])
    holdings = holdings_frame(
        [
            # Acquired after the conversion: not eligible.
            {"token_id": NO_A, "shares": 5.0, "timestamp": 300},
            # Same timestamp counts as prior, matching the replay's `<=`.
            {"token_id": NO_B, "shares": 5.0, "timestamp": 200},
        ]
    )

    legs = conversion_legs(
        activity, build_event_map(markets_frame()), holdings=holdings
    )

    burn = legs.filter(pl.col("leg_role") == "burn_no").row(0, named=True)
    assert burn["token_id"] == NO_B


def test_unscoped_holdings_frame_is_rejected() -> None:
    activity = normalise_activity([conversion_row(size=5.0, timestamp=200)])
    holdings = pl.DataFrame(
        {"wallet": [WALLET], "token_id": [NO_A], "shares": [5.0]},
        schema_overrides={"wallet": pl.Utf8, "token_id": pl.Utf8, "shares": pl.Float64},
    )

    with pytest.raises(ValueError, match="missing column"):
        conversion_legs(
            activity, build_event_map(markets_frame()), holdings=holdings
        )


def test_unattributed_keeps_the_event_and_the_lone_candidate() -> None:
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=2.0, timestamp=100),
            conversion_row(size=5.0, timestamp=200),
        ]
    )

    row = conversion_legs(activity, build_event_map(markets_frame())).row(0, named=True)

    assert row["status"] == "unattributed"
    assert row["reason"] == "insufficient_no_balance"
    assert row["event_id"] == EVENT_ID
    assert row["event_slug"] == EVENT_SLUG
    assert row["burned_condition_id"] == CONDITION_A
    assert row["burned_token_id"] == NO_A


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
    assert summary["duplicate_conversion_rows"] == 0
    assert set(legs.columns) == set(CONVERSION_LEG_COLUMNS)


def test_duplicate_conversion_rows_book_one_leg_set() -> None:
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=5.0, timestamp=100),
            conversion_row(size=5.0, timestamp=200, title="Arsenal Fulham"),
            conversion_row(size=5.0, timestamp=200, title="Arsenal v Fulham"),
        ]
    )
    assert activity.filter(pl.col("type") == "CONVERSION").height == 2

    plan = conversion_plan(activity, build_event_map(markets_frame()))
    summary = attribution_summary(
        plan.legs,
        duplicate_conversion_rows=plan.duplicate_conversion_rows,
    )

    assert plan.legs.filter(pl.col("status") == "attributed").height == 3
    assert plan.expanded.filter(pl.col("type") == "TRADE").height == 4
    assert plan.expanded.filter(pl.col("type") == "CONVERSION").height == 0
    assert summary["n_conversions"] == 1
    assert summary["n_attributed"] == 1
    assert summary["n_unattributed"] == 0
    assert summary["n_mint_legs"] == 2
    assert summary["shares_attributed"] == 5.0
    assert summary["duplicate_conversion_rows"] == 1


def test_replay_burn_is_debited_before_a_second_conversion() -> None:
    # Replay mode (holdings=None): the first conversion burns all 5 NO shares,
    # so a second conversion of the same NO token must not be attributed.
    activity = normalise_activity(
        [
            activity_row(token_id=NO_A, size=5.0, timestamp=100),
            conversion_row(size=5.0, timestamp=200, transaction_hash="0xconv1"),
            conversion_row(size=5.0, timestamp=300, transaction_hash="0xconv2"),
        ]
    )
    legs = conversion_legs(activity, build_event_map(markets_frame()))

    attributed = legs.filter(pl.col("status") == "attributed")
    assert set(attributed["transaction_hash"].to_list()) == {"0xconv1"}
    assert attributed.height == 3

    unattributed = legs.filter(pl.col("status") == "unattributed")
    assert unattributed.height == 1
    row = unattributed.row(0, named=True)
    assert row["transaction_hash"] == "0xconv2"
    assert row["reason"] == "no_no_balance"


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


def test_runner_exits_two_on_a_missing_activity_file(script, tmp_path: Path) -> None:
    paths = _write_runner_inputs(tmp_path)
    paths["activity"].unlink()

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


def test_runner_exits_two_on_a_zero_row_snapshots_frame(
    script, tmp_path: Path
) -> None:
    paths = _write_runner_inputs(tmp_path)
    normalise_snapshots([], date=DAY).write_parquet(paths["snapshots"])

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


# ---------------------------------------------------------------------------
# Pin: conversion resolution and expansion on a larger deterministic fixture.
#
# Written before the C3 speed-up.  The digests cover values, dtypes, row order
# and column order of the expanded activity, the legs and the summary, both
# without holdings (replay mode) and with a timestamped holdings frame.
# ---------------------------------------------------------------------------

import hashlib
import json
import random

_PIN_CONV_WALLETS = (WALLET, "0x" + "cd" * 20, "0x" + "ef" * 20)
_PIN_CONV_TOKENS = (YES_A, NO_A, YES_B, NO_B, YES_C, NO_C, YES_D, NO_D)


def _pin_conversion_activity(seed: int = 20261213, n: int = 220):
    rng = random.Random(seed)
    rows: list[dict[str, object]] = []
    for _ in range(n):
        wallet = rng.choice(_PIN_CONV_WALLETS)
        timestamp = None if rng.random() < 0.02 else 60 * rng.randint(0, 40)
        if rng.random() < 0.25:
            rows.append(
                conversion_row(
                    proxy_wallet=wallet,
                    timestamp=timestamp,
                    condition_id=rng.choice((CONVERSION_CONDITION, CONDITION_A, CONDITION_D, "")),
                    event_slug=rng.choice((EVENT_SLUG, EVENT_SLUG_Z, "", "unknown-slug")),
                    size=rng.choice((5.0, 2.25, 1.0, 0.0, None, 3.5)),
                    usdc_size=rng.choice((0.0, 0.0, 1.0)),
                    transaction_hash=f"0xc{rng.randint(0, 3):x}",
                    title=rng.choice(("Arsenal Fulham", "relabelled")),
                )
            )
        else:
            rows.append(
                activity_row(
                    proxy_wallet=wallet,
                    timestamp=timestamp,
                    type=rng.choice(("TRADE", "TRADE", "TRADE", "SPLIT", "MERGE", "REDEEM")),
                    condition_id=rng.choice((CONDITION_A, CONDITION_B, CONDITION_C, CONDITION_D)),
                    token_id=rng.choice(_PIN_CONV_TOKENS),
                    side=rng.choice(("BUY", "SELL", "buy", "", "HOLD")),
                    size=rng.choice((5.0, 2.25, 1.0, 4.0, 0.5, None)),
                    usdc_size=rng.choice((0.0, 2.5)),
                    transaction_hash=f"0x{rng.randint(0, 25):x}",
                    event_slug=rng.choice((EVENT_SLUG, EVENT_SLUG_Z)),
                )
            )
    return normalise_activity(rows)


def _pin_holdings(seed: int = 20261214) -> pl.DataFrame:
    rng = random.Random(seed)
    rows = []
    for wallet in _PIN_CONV_WALLETS:
        for token in _PIN_CONV_TOKENS:
            for timestamp in rng.sample(range(0, 2400, 60), 6):
                rows.append(
                    {
                        "wallet": wallet,
                        "token_id": token,
                        "shares": rng.choice((0.0, 1.0, 2.5, 5.0, 4.25)),
                        "timestamp": timestamp,
                    }
                )
    return pl.DataFrame(
        rows,
        schema_overrides={
            "wallet": pl.Utf8,
            "token_id": pl.Utf8,
            "shares": pl.Float64,
            "timestamp": pl.Int64,
        },
    )


def _pin_canonical(value: object) -> object:
    if isinstance(value, pl.DataFrame):
        return {
            "columns": value.columns,
            "dtypes": [str(dtype) for dtype in value.dtypes],
            "rows": [[_pin_canonical(cell) for cell in row] for row in value.rows()],
        }
    if isinstance(value, dict):
        return [[str(key), _pin_canonical(item)] for key, item in value.items()]
    if isinstance(value, (list, tuple)):
        return [_pin_canonical(item) for item in value]
    if isinstance(value, float):
        return ["float", value.hex()]
    return [type(value).__name__, repr(value)]


def _pin_digest(value: object) -> str:
    text = json.dumps(_pin_canonical(value), separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("ascii")).hexdigest()


_PIN_CONVERSION_DIGESTS: dict[str, str] = {
    "replay_expanded": "8ed52afb11bf30da602a6d67d2f934695391dcc866490f1b6b4cac62fdebb81b",
    "replay_legs": "e5dcd823fc6a3403be65eaf88aae476934346bd69c36405b84183304f9b1c2a1",
    "replay_duplicates": "56376f4f540760eb3a9150b40c7fcdacc98ebe0601c5d22d25432cb059ec7c47",
    "replay_summary": "60a0b9d69f7fab951142f2ffcc7ae5e4ab9d707cc98e81a6bb94a2e5186d40e0",
    "held_expanded": "905bf487863329280ff20b0fb8d58161651341b3f759fb44ae361d364db26448",
    "held_legs": "7a8ca8586231220c95a4bf0566644490d1a9124c109ffaa7827fc458153179d4",
    "held_summary": "ffe4b9ad176e32cf646b8cfdf5731eaeac0e1b427c09fe48c7b11cef3b45f629",
}


def _pin_conversion_observed() -> dict[str, object]:
    event_map = build_event_map(two_event_markets())
    activity = _pin_conversion_activity()
    replay = conversion_plan(activity, event_map)
    held = conversion_plan(activity, event_map, holdings=_pin_holdings())
    return {
        "replay_expanded": replay.expanded,
        "replay_legs": replay.legs,
        "replay_duplicates": replay.duplicate_conversion_rows,
        "replay_summary": attribution_summary(
            replay.legs, duplicate_conversion_rows=replay.duplicate_conversion_rows
        ),
        "held_expanded": held.expanded,
        "held_legs": held.legs,
        "held_summary": attribution_summary(
            held.legs, duplicate_conversion_rows=held.duplicate_conversion_rows
        ),
    }


def test_pin_conversion_fixture_exercises_every_branch() -> None:
    observed = _pin_conversion_observed()
    legs = observed["replay_legs"]
    assert set(legs["status"].to_list()) == {"attributed", "unattributed"}
    assert observed["replay_duplicates"] > 0
    assert len(set(observed["replay_legs"]["reason"].to_list())) > 2
    assert observed["held_legs"].height != observed["replay_legs"].height


def test_pin_conversion_outputs_are_unchanged() -> None:
    observed = {name: _pin_digest(value) for name, value in _pin_conversion_observed().items()}
    assert observed == _PIN_CONVERSION_DIGESTS
