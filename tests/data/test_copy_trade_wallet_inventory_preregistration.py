"""Pins the frozen wallet-inventory registration and its document hash.

Offline only: reads the two checked-in study files and the repository's
canonical-JSON hash helper.  Nothing here touches the network, ``var/``, the
clock or ``random``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from backend.data.factors.preregistration import preregistration_hash

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC_PATH = (
    REPO_ROOT
    / "docs"
    / "copy_trade_wallet_inventory_preregistration_2026-12-05.json"
)
NOTE_PATH = (
    REPO_ROOT
    / "docs"
    / "COPY_TRADE_WALLET_INVENTORY_PREREGISTRATION_2026-12-05.md"
)

HASH_TOKEN = re.compile(r"sha256:[0-9a-f]{64}")
EXPECTED_WALLETS = [
    "0xdc876e6873772d38716fda7f2452a78d426d7ab6",
    "0x37e053beabee77acc15e641dfe8e395b2b2d024e",
    "0x8b3234f9027f4e994e949df4b48b90ab79015950",
    "0x2c335066fe58fe9237c3d3dc7b275c2a034a0563",
    "0x71cd52a9bf9121cf8376ba13999468f5d659912d",
]


def _spec() -> dict:
    return json.loads(SPEC_PATH.read_text(encoding="utf-8"))


def test_schema_and_created_at():
    spec = _spec()
    assert spec["schema"] == "copy_trade_wallet_inventory_preregistration_v1"
    assert spec["created_utc"] == "2026-12-05T00:00:00Z"


def test_delays_are_frozen():
    assert _spec()["delays_seconds"] == [0, 1, 5, 10, 15, 20, 30]


def test_cohort_a_is_experiment_c_primary():
    cohort = _spec()["cohorts"]["A"]
    assert cohort["definition"] == "frozen Experiment C consistency_primary per decision month"
    assert cohort["decision_delay_days"] == 7
    assert cohort["forward_horizon_months"] == 2
    assert cohort["gap_overrides"] == {
        "2025-05": ["2025-08", "2025-09"],
        "2026-05": ["2026-08", "2026-09"],
    }


def test_cohort_b_is_labelled_hindsight():
    cohort = _spec()["cohorts"]["B"]
    assert cohort["definition"] == "five fixed wallets, same window"
    assert cohort["label"] == "hindsight set, not a tradeable selector"
    assert cohort["wallets"] == EXPECTED_WALLETS


def test_execution_profile_and_fill_model():
    execution = _spec()["execution"]
    assert execution["profile"] == "conservative"
    assert execution["fill_model"] == "wallet_only"
    assert execution["sizing"] == "fixed_stake"
    assert execution["position_policy"] == "permanent"
    assert execution["fees"] == "null"
    assert "no fee column" in execution["fees_reason"]


def test_inventory_share_source_and_ordering():
    inventory = _spec()["inventory"]
    assert inventory["unit"] == "shares per token side"
    assert inventory["share_source"] == (
        "abs(signed_tokens) when > 0, else token_amount, else abs(cost_usd)/exec_price"
    )
    assert inventory["price"] == "exec_price"
    assert inventory["notional"] == "abs(cost_usd)"
    assert inventory["average_cost"] == (
        "running weighted average per side; sells reduce at the running average"
    )
    assert inventory["unmatched_sell"] == (
        "if a side holds fewer shares than the sale, sell the held shares and add "
        "the excess to unmatched_sell_shares; never create negative share balances"
    )
    assert inventory["ordering"] == [
        "timestamp",
        "log_index",
        "tx_fingerprint",
        "token_symbol",
        "side",
        "shares",
        "exec_price",
    ]


def test_complement_purchase_is_a_hedge_not_an_exit():
    inventory = _spec()["inventory"]
    assert inventory["complement_policy"] == "a complement purchase is a hedge and never an exit"


def test_same_second_policy():
    same_second = _spec()["inventory"]["same_second"]
    assert "timestamp <= signal_ts" in same_second
    assert "signal_ts < timestamp <= window_end" in same_second


def test_behaviour_classes_and_priority():
    behaviours = _spec()["behaviours"]
    assert behaviours["classes"] == [
        "reversed",
        "closed",
        "reduced",
        "hedged",
        "added",
        "no_action",
    ]
    assert behaviours["primary_priority"] == behaviours["classes"]
    assert set(behaviours["definitions"]) == set(behaviours["classes"])
    assert behaviours["reduction_fraction"] == (
        "min(same-side shares sold, same-side shares at the signal) / "
        "same-side shares at the signal, capped at 1; the raw sold amount is "
        "retained in same_side_sold"
    )


def test_reduction_bucket_labels_and_edges():
    buckets = _spec()["reduction_buckets"]
    assert buckets["edges"] == [0.0, 0.000001, 0.25, 0.5, 0.99, 1000000.0]
    assert buckets["labels"] == [
        "no_reduction",
        "0-25pct",
        "25-50pct",
        "50-99pct",
        "100pct_or_more",
    ]
    assert buckets["unavailable"] == "no_signal_side_holding"


def test_signal_features_have_no_future_leakage():
    features = _spec()["signal_features"]
    assert features["no_future_leakage"] is True
    assert features["post_signal_behaviour"] == (
        "diagnostic label only; never an entry filter in this study"
    )


def test_tables_are_frozen():
    assert _spec()["tables"] == [
        "behaviour_mix",
        "pnl_by_behaviour",
        "reduction_buckets",
        "inventory_at_signal",
        "hedge_effect",
        "by_delay",
        "feature_availability",
        "unmatched_sells",
    ]


def test_artifact_paths_and_schema():
    artifact = _spec()["artifact"]
    assert artifact["schema"] == "copy_trade_wallet_inventory_v1"
    assert artifact["json"] == "var/factors/copy_trade_wallet_inventory.json"
    assert (
        artifact["trades_parquet"]
        == "var/factors/copy_trade_wallet_inventory_trades.parquet"
    )
    assert artifact["note"] == "var/factors/copy_trade_wallet_inventory_note.md"


def test_no_profitability_or_ml_claim():
    claims = _spec()["claims"]
    assert claims["profitability_claim"] is False
    assert claims["ml_model"] is False
    assert claims["diagnostic_only"] is True


def test_note_has_exactly_one_hash_matching_canonical_json():
    note = NOTE_PATH.read_text(encoding="utf-8")
    matches = HASH_TOKEN.findall(note)
    assert len(matches) == 1
    assert matches[0] == "sha256:" + preregistration_hash(_spec())


def test_determinism_has_no_wall_clock_or_random_inputs():
    determinism = _spec()["determinism"]
    assert determinism["wall_clock_inputs"] == "none except the git SHA"
    assert determinism["atomic_write"] is True
    serialised = json.dumps(_spec(), sort_keys=True).lower()
    for forbidden in ("time.time", "datetime.now", "utcnow", "random", "seed"):
        assert forbidden not in serialised
